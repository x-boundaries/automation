"""The checks on Shopee's and Lazada's files: a new fee, a changed rate, a changed file, money that does not fit (#520).

They read the monthly files that a person downloaded (marketplace_month_files.py), SiteGiant's payment reports
(marketplace_sitegiant.py) and a private list of the fee names and rates that a person has looked at. They cover the
month that is asked for and the two before it. Each finding says what is wrong, in which month, on which platform and
how much money it is about, in a file that a page or an email can read.

    python scripts/marketplace_checks.py --month 2026-12 --folder MARKETPLACE_FOLDER --known FILE --sitegiant FILE [...]
                                         [--records PRIVATE_FOLDER] [--out PRIVATE_FILE]

Nothing is repaired: no figure, no list and no downloaded file is changed. What could not be checked is NOT CHECKED with
the reason, never OK. The file of --out has order numbers, so it is private; the screen has none.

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
from marketplace_sales import EARLIER_MONTHS, Month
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
SOURCES_ORDERS, SOURCES_CENTS = 5, 2000
WEEKS_BEFORE, WEEK_ORDERS = 6, 20
SHARES = {"affiliate": ("Affiliate commission", Fraction(3, 100), 30000), "shipping": ("Shipping", Fraction(15, 1000), 20000)}  # points, cents

FEES = {"commission": "commission", "payment": "payment fee", "programme": "programme fee"}
# What a fee is a part of: the price less our own vouchers, with Shopee's rebate, without Lazada's share. [Fits every order tried]
SHOPEE_BASE = (ms.SHOPEE_PRICE, "Rebate Provided by Shopee", "Voucher Sponsored by Seller", "Cofund Voucher Sponsored by Seller")
SHOPEE_FEES = {"commission": "Commission fee (Incl. GST)", "payment": "Transaction Fee (Incl. Gst)", "programme": "Service Fee (incl. GST)"}
LAZADA_BASE = tuple(column for column in sg.LAZADA_SALE if column not in sg.LAZADA_CO_FUND)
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
    """The private list of the fee names and the rates that a person has looked at."""

    BALANCE, PROGRAMMES = "Shopee balance list", "Shopee programme fee"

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
            if set(raw["names"]) != {cls.BALANCE, cls.PROGRAMMES} or not all(isinstance(text, str) for texts in raw["names"].values() for text in texts):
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
    def lazada_unknown(self):
        """The ms.FeeLines with a name that no reader knows."""
        return self._lazada[1]

    @property
    def lazada(self):
        return self._lazada[0]

    @functools.cached_property
    def _lazada(self):
        paths, unknown = self._paths(month_files.LAZADA_INCOME, lambda data: isinstance(data.lazada_income, ms.Statement)), []
        return ms.read_lazada(paths, unknown) if paths else None, unknown

    def income(self, platform):
        return self.shopee if platform == SHOPEE else self.lazada

    def income_of(self, platform, month):
        """The income file of one month, or the StatementError that says why it is not there."""
        data = self.data(month)
        return data.shopee_income if platform == SHOPEE else data.lazada_income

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

    def read_on(self, platform):
        return max((order.exported for order in self._orders[platform]), default=None)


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
    """A charge with a name that is on no list. Month names, dates and numbers in the name do not count."""

    name = NEW_FEE

    def look(self, platform, month):
        findings, gaps, seen = [], [], 0
        for where, read in ((KnownFees.BALANCE, self._balance), (KnownFees.PROGRAMMES, self._programmes)) if platform == SHOPEE else (("Lazada income report", self._lazada),):
            try:
                lines, new, problems = read(month)
            except ms.StatementError as error:
                gaps.append(str(error))
                continue
            gaps += problems
            seen += len({_name(line.name) for line in lines if Month.of(line.day) == month})
            by_name = {}
            for line in lines:
                if line.cents and _name(line.name) in new:
                    by_name.setdefault(_name(line.name), []).append(line)
            findings += [self._new(platform, month, where, name, charged, lines) for name, charged in sorted(by_name.items()) if any(Month.of(line.day) == month for line in charged)]
        if not seen and gaps:
            raise ms.StatementError("; ".join(gaps))
        count = f"{seen} name{'' if seen == 1 else 's'} in the files"
        return Look(f"{count}, {len(findings)} of them not on the list" if findings else f"{count}, all known", findings, gaps)

    def _balance(self, month):
        """(lines, the names nobody has looked at, what could not be read) of the money beside the order income."""
        ledger = self._files.ledger(SHOPEE, month)
        month_files.MonthCheck.need(ledger)
        lines = [ms.FeeLine(line.day, line.text, line.cents, line.number) for line in self._files.shopee_lines if line.what != ms.INCOME]
        starts = [_name(text) for text in ms.BALANCE_ADJUSTMENTS]
        new = {name for name in {_name(line.name) for line in lines} if not self._known.has(KnownFees.BALANCE, name) and not any(name[:len(start)] == start for start in starts)}
        gaps = ms.missing_days(ledger.periods, month.first, month.last)
        return lines, new, [f"the balance list does not cover {_stretches(gaps)}"] if gaps else []

    def _programmes(self, month):
        """The same for the parts of the service fee."""
        income = self._files.income_of(SHOPEE, month)
        month_files.MonthCheck.need(income)
        lines, parts = self._files.shopee.programmes, Counter()
        for line in lines:
            parts[line.number] += line.cents
        unnamed = [order for order in self._files.shopee.orders.values() if Month.of(order.created) == month and sum(line.cents for line in order.named(SHOPEE_FEES["programme"])) != parts[order.number]]
        problems = [f"the sheet {ms.SHOPEE_PROGRAMMES} does not name the whole programme fee of {_orders(len(unnamed))}"] if unnamed else []
        if gaps := income.missing_days(month.first, month.last):
            problems.append(f"the income file does not cover {_stretches(gaps)}")
        return lines, {name for name in (_name(line.name) for line in lines) if not self._known.has(KnownFees.PROGRAMMES, name)}, problems

    def _lazada(self, month):
        income = self._files.income_of(LAZADA, month)
        month_files.MonthCheck.need(income)
        unknown = self._files.lazada_unknown
        lines = [*unknown, *(ms.FeeLine(line.day, line.name, line.cents, order.number)
                             for order in self._files.lazada.orders.values() for line in order.lines if line.kind != ms.UNKNOWN)]
        gaps = income.missing_days(month.first, month.last)
        return lines, {_name(line.name) for line in unknown}, [f"the income report does not cover {_stretches(gaps)}"] if gaps else []

    def _new(self, platform, month, where, name, charged, lines):
        here = [line for line in charged if Month.of(line.day) == month]
        first, cents, orders = min(line.day for line in charged), sum(line.cents for line in here), {line.number for line in here if line.number}
        shown = _words(charged[0].name)
        on = f" on {_orders(len(orders))}" if orders else ""
        saw = [f'{platform} booked "{shown}" for the first time on {_text(first)}. In {_month(month)}: {_money(cents)}{on}']
        old = self._stopped(name, first, lines)
        saw.append(f'"{old[1]}" was there for the last time on {_text(old[0])}, so this is probably its new name' if old
                   else "No other name stopped at the same time, so it is probably new and not renamed")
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


@dataclass(frozen=True)
class Miss:
    """A fee that is at none of the known rates."""

    number: str
    day: date
    percent: Fraction
    nearest: Fraction
    cents: int  # more than the nearest known rate gives; minus when it is less


class Rates(Check):
    """Each fee divided by the price. SiteGiant has the fees too, so a month is checked before the platform's files are there."""

    name = RATE

    def look(self, platform, month):
        own, more, waiting, refunded = self._charged(platform)
        own, more = ([one for one in part if Month.of(one.day) == month] for part in (own, more))
        numbers = {one.number for one in (*own, *more)}
        if not numbers:
            if self._files.income(platform) is None:
                self._sitegiant.need(platform, month)
            raise ms.StatementError("no order of this month has its fees yet")
        parts = [text for text, orders in ((f"in {platform}'s file", own), ("only in SiteGiant", more)) if orders for text in [f"{len({one.number for one in orders})} {text}"]]
        text = f"{_orders(len(numbers))} compared: {', '.join(parts)}"
        for count, why in ((len({n for n, day in refunded if Month.of(day) == month}), "with a refund not compared"), (len({n for n, day in waiting if Month.of(day) == month}), "without fees")):
            text += f"; {count} {why}" if count else ""
        findings, gaps = [], []
        for fee, says in FEES.items():
            missed, unknown = self._missed(platform, fee)
            if none := {one.number for one in unknown if Month.of(one.day) == month}:
                gaps.append(f"no rate is known for the {says} of {_orders(len(none))}")
            here = [miss for miss in missed if Month.of(miss.day) == month]
            if not here:
                continue
            if len({miss.number for miss in missed}) < RATE_ORDERS:
                text += f"; the {says} of {_orders(len({miss.number for miss in here}))} is at no known rate, fewer than the limit of {RATE_ORDERS}"
                continue
            findings += [self._new_rate(platform, month, fee, misses) for higher in (True, False) if (misses := [miss for miss in here if (miss.cents > 0) == higher])]
        if self._sitegiant.problem:
            gaps.append(f"SiteGiant: {self._sitegiant.problem}")
        return Look(text, findings, gaps)

    def _new_rate(self, platform, month, fee, misses):
        seen = Counter(_percent(miss.percent) for miss in misses).most_common(1)[0][0]
        nearest = Counter(_percent(miss.nearest, 2) for miss in misses).most_common(1)[0][0]
        orders, days, cents = {miss.number for miss in misses}, [miss.day for miss in misses], sum(miss.cents for miss in misses)
        more = cents > 0
        saw = [f"{_orders(len(orders))} from {_text(min(days))} to {_text(max(days))} were charged {seen}. The nearest rate we know is {nearest}",
               f"That is {_money(abs(cents))} too much, or a new rate" if more else f"That is {_money(abs(cents))} less than expected: a new rate, or the most that one item can be charged"]
        return self._finding(platform, month, f"{fee}|{'more' if more else 'less'}|{seen}", f"{platform} charges a {FEES[fee]} we do not know: {seen}", saw, abs(cents), days, orders)

    @functools.cache
    def _missed(self, platform, fee):
        """(every Miss of the run, what was charged on days for which no rate is known)."""
        missed, unknown = [], []
        own, more, *_ = self._charged(platform)
        for one in (*own, *more):
            rates, charged = self._known.rates(platform, fee, one.day), one.fees[fee]
            if not rates:
                unknown.append(one)
                continue
            nearest = min(rates, key=lambda rate: abs(charged - rate * one.base))
            if abs(charged - nearest * one.base) > max(RATE_CENTS, RATE_PART * one.base):
                missed.append(Miss(one.number, one.day, Fraction(charged, one.base), nearest, round(charged - nearest * one.base)))
        return missed, unknown

    @functools.cache
    def _charged(self, platform):
        """([Charged from the platform's file], [Charged of the other orders, from SiteGiant], those without fees yet, those with a refund)."""
        statement = self._files.income(platform)
        own, more, waiting, refunded, orders = [], [], set(), set(), statement.orders if statement else {}
        for order in orders.values():
            parts = self._of_shopee(order) if platform == SHOPEE else self._of_lazada(order)
            if parts is None:
                refunded.add((order.number, order.created))
            own += [part for part in parts or () if part.base >= RATE_SMALLEST]
        for order in self._sitegiant.orders(platform):
            if order.number in orders:
                continue
            if order.refund:
                refunded.add((order.number, order.day))
            elif not order.fees:
                waiting.add((order.number, order.day))
            elif (base := self._base(order)) >= RATE_SMALLEST:
                more.append(Charged(order.number, order.day, base, {fee: getattr(order, fee) for fee in FEES}))
        return own, more, waiting, refunded

    @staticmethod
    def _base(order):
        """SiteGiant's net sale of a Shopee order is the price that its fees are taken from."""
        return order.net_sale if order.platform == SHOPEE else sum(cents for column, cents in order.lines if column in LAZADA_BASE)

    @staticmethod
    def _of_shopee(order):
        if order.named(ms.SHOPEE_REFUND):  # Shopee works its fees out again
            return None
        total = lambda *names: sum(line.cents for line in order.named(*names))  # noqa: E731
        return [Charged(order.number, order.created, total(*SHOPEE_BASE), {fee: -total(name) for fee, name in SHOPEE_FEES.items()})]

    @staticmethod
    def _of_lazada(order):
        """One for each item. An item that came back is left out, the others are not."""
        items = {}
        for line in order.lines:
            items.setdefault(line.line_id, []).append(line)
        whole = [lines for lines in items.values() if not any(line.kind == ms.RETURN for line in lines)]
        total = lambda lines, names: sum(line.cents for line in lines if line.name in names)  # noqa: E731
        return [Charged(order.number, order.created, total(lines, LAZADA_BASE), {fee: -total(lines, names) for fee, names in sg.LAZADA_NAMED_FEES.items()}) for lines in whole] or None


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
            elif isinstance(part, ms.StatementError) and not isinstance(part, ms.DoesNotAddUp):
                gaps.append(str(part))
            else:
                read += 1
                changes += getattr(part, "changed", ())
        text, cents = f"{read} file{'' if read == 1 else 's'} as always" if read else "no file could be read", None
        if self._records is None:
            gaps.append("the folder with the earlier readings was not given, so the days are not compared")
        elif not (kept := month_files.kept_records(self._records, month)):
            text += ", no earlier reading of this month to compare with"
        elif days := self._other_days(platform, month, kept):
            changes += [f"{what}, {_text(day)}: {_money(before)} in an earlier reading, {_money(now)} now" for (what, day), (before, now) in sorted(days.items())]
            cents = sum(abs(before - now) for before, now in days.values())
        if not changes:
            return Look(text, gaps=gaps)
        return Look(f"{len(changes)} change{'' if len(changes) == 1 else 's'}", [self._changed(platform, month, changes, cents, [day for _, day in days] if cents else [])], gaps)

    def _sitegiant_files(self, month):
        problem = self._sitegiant.problem
        if isinstance(problem, ms.ChangedFile):
            return Look("1 change", [self._changed(SITEGIANT, month, [str(problem)], None, [])])
        if problem:
            raise problem
        return Look("the payment reports are as always")

    def _changed(self, platform, month, changes, cents, days):
        what = hashlib.sha256("\n".join(changes).encode("utf-8")).hexdigest()[:12]
        return self._finding(platform, month, f"{month}|{what}", f"{platform} changed a file", month_files._first(changes), cents, days)

    def _other_days(self, platform, month, kept):
        """{(what, day): (cents in the newest earlier reading that differs, cents now)}. A day that was not there before is no change."""
        now, found = month_files.Record.of(month_files.MonthCheck(month, self._files.data(month))), {}
        for _, before in sorted(kept.items()):
            if platform in now.platforms() & before.platforms():
                new, old = self._by_day(now, platform), self._by_day(before, platform)
                found.update({key: (cents, new[key]) for key, cents in old.items() if cents != new[key]})
        return found

    @staticmethod
    def _by_day(record, platform):
        days = Counter()
        name = month_files.SHOPEE_DAYS if platform == SHOPEE else month_files.SETTLED_DAYS
        for day, cents in record.days.get(name, {}).items():
            days[name, date.fromisoformat(day)] += cents
        for row, times in record.withdrawals().items():
            if row.platform == platform:
                days[f"{platform} withdrawals", date.fromisoformat(row.day)] += row.cents * times
        return days


class AddsUp(Check):
    """The checks of the month's total, from marketplace_month_files.py."""

    name = ADDS_UP

    def look(self, platform, month):
        checks = [check for check in month_files.MonthCheck(month, self._files.data(month)).checks if check.platform == platform]
        wrong = [check for check in checks if check.status == month_files.DIFFERENT]
        gaps = [f"{check.name}: {check.text}" for check in checks if check.status == NOT_CHECKED]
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
        return month_files.Ledger([which((one for one in lists if one.period[0] <= last <= one.period[1]), key=lambda one: one.period)]).balance_before(at)


class TwoSources(Check):
    """What an order paid out, in the platform's own files and in SiteGiant's report."""

    name = SOURCES

    def look(self, platform, month):
        statement = self._files.income(platform)
        if statement is None:
            raise self._files.income_of(platform, month)
        self._sitegiant.need(platform, month)
        listed, read_on = {order.number: order for order in self._sitegiant.orders(platform)}, self._sitegiant.read_on(platform)
        months = {**{number: order.created for number, order in statement.orders.items()}, **{number: order.day for number, order in listed.items()}}
        missing = self._missing(statement, min(months.values()), read_on)
        same, young, open_, differ, names = 0, 0, 0, {}, Counter()
        for number in sorted(number for number, day in months.items() if Month.of(day) == month):
            own, theirs, day = statement.orders.get(number), listed.get(number), months[number]
            if own is None and not theirs.payout:  # cancelled, or no amounts yet
                continue
            if read_on - day < SETTLED:
                young += 1
                continue
            until = theirs.last_entry if theirs and theirs.last_entry else own.last if own else day + SETTLED
            if any(start <= until and end >= day for start, end in missing) or own and own.last > read_on - SITEGIANT_BEHIND:
                open_ += 1
                continue
            cents, fees = self._difference(platform, own, theirs)
            if cents:
                differ[number] = cents
                names.update(fees)
            else:
                same += 1
        if not same and not differ:
            raise ms.StatementError(f"no order of this month can be compared yet: {young} are newer than {SETTLED.days} days, for {open_} the files do not cover the days")
        gaps = [text for count, text in ((young, f"{_orders(young)} newer than {SETTLED.days} days"), (open_, f"for {_orders(open_)} the files do not cover the days")) if count]
        text, cents = f"{_orders(same)} the same in both", sum(map(abs, differ.values()))
        if not differ:
            return Look(text, gaps=gaps)
        text += f", {_orders(len(differ))} not, {_money(cents)}"
        if len(differ) < SOURCES_ORDERS and cents < SOURCES_CENTS:
            return Look(f"{text}, less than the limit of {SOURCES_ORDERS} orders or {_money(SOURCES_CENTS)}", gaps=gaps)
        total = sum(differ.values())
        saw = [f"{_orders(len(differ))}: {platform} paid out {_money(abs(total))} {'less' if total < 0 else 'more'} than SiteGiant shows"]
        if names:
            saw.append(f"The difference by name: {_some([f'{name} {_money(amount)}' for name, amount in sorted(names.items(), key=lambda one: one[1]) if amount])}")
        return Look(text, [self._finding(platform, month, str(month), f"{platform}, {_month(month)}: SiteGiant and {platform} disagree", saw, cents, [months[number] for number in differ], differ)], gaps)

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
        read_on, weeks, findings, judged, early = self._sitegiant.read_on(platform), self._weeks(platform), [], 0, 0
        for n, (monday, orders) in enumerate(weeks):
            sunday = monday + 6 * _DAY
            if Month.of(sunday) != month:
                continue
            if n < WEEKS_BEFORE:
                early += 1
                continue
            judged += 1
            for cost, (says, points, least) in SHARES.items():
                usual = statistics.median(self._share(before, cost) for _, before in weeks[n - WEEKS_BEFORE:n])
                share = self._share(orders, cost)
                more = round((share - usual) * sum(order.net_sale for order in orders))
                if share - usual >= points and more >= least:
                    saw = [f"{says} was {_percent(share)} of sales from {_text(monday)} to {_text(sunday)}, usually {_percent(usual)}", f"That is {_money(more)} more in one week"]
                    findings.append(self._finding(platform, month, f"{cost}|{monday}", f"{platform}: {says.lower()} jumped", saw, more, [monday, sunday]))
        gaps = [f"{early} week{'' if early == 1 else 's'} without {WEEKS_BEFORE} weeks before"] if early else []
        if read_on <= month.last:
            gaps.append(f"SiteGiant's report was made on {_text(read_on)}, before the month was over")
        if not judged:
            raise ms.StatementError("; ".join(gaps) or f"no whole week with {WEEK_ORDERS} orders")
        return Look(f"{judged} whole week{'' if judged == 1 else 's'} compared", findings, gaps)

    def _weeks(self, platform):
        """[(Monday, its orders)] for every whole week with enough orders, the oldest first."""
        orders, weeks = self._sitegiant.orders(platform), {}
        first, end = Month.of(min(order.day for order in orders)).first, self._sitegiant.read_on(platform)
        for order in orders:
            weeks.setdefault(order.day - order.day.weekday() * _DAY, []).append(order)
        return [(monday, found) for monday, found in sorted(weeks.items())
                if first <= monday and monday + 6 * _DAY < end and len(found) >= WEEK_ORDERS and sum(order.net_sale for order in found) > 0]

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
