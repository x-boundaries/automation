"""The five monthly files of Shopee and Lazada: check that the month's total equals the days, and list the payouts.

Each month a person saves five files from the seller sites in the shared marketplace folder (docs/marketplace_month_files.md).
This module finds them by their names, has marketplace_statements.py read them, and says for each check OK, DOES NOT ADD
UP or NOT CHECKED. A file that is missing or cannot be read is NOT CHECKED, never OK. The list of payouts has one line for
each withdrawal to the bank, for the accountant to compare with the bank statement.

    python scripts/marketplace_month_files.py --month 2026-12 --folder MARKETPLACE_FOLDER
    python scripts/marketplace_month_files.py --month 2026-12 --folder MARKETPLACE_FOLDER --list-to FOLDER --records PRIVATE_FOLDER

The first command only reads. The second also makes the list and keeps what it found, so that the next reading of the same
month can say what changed. Neither is ever written over: a change makes a new version.

Exit codes: 0 everything OK, 1 something does not add up, 2 not everything was checked, or stopped.

A person downloads the files; no program signs in to a seller site. Only MonthFolder knows where they are; their names are in
marketplace_file_kinds.py.
"""

import argparse
import csv
import hashlib
import io
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import marketplace_file_kinds as kinds
import marketplace_statements as ms
from marketplace_file_kinds import LAZADA, PLATFORMS, SHOPEE
from marketplace_sales import Month

OK, DIFFERENT, NOT_CHECKED = "OK", "DOES NOT ADD UP", "NOT CHECKED"
STATEMENT, BY_DAY, ORDERS, WALLET, SETTLED = (
    "Monthly statement and balance list", "Income file and balance list, day by day", "Every order", "The balance", "Daily statements and My Balance")
PROOF = {SHOPEE: STATEMENT, LAZADA: SETTLED}  # the check that shows that a platform's month is whole
LIST_COLUMNS = ("Date", "Platform", "Reference", "Amount per platform", "Amount per bank", "Difference", "Matched (Y/N)")
LIST_NAME, RECORD_NAME = "{}_XB_Marketplace_Payouts_v{}.csv", "{}_marketplace_month_v{}.json"
RECORD_SCHEMA = "xb.marketplace_month.v1"
NOT_IN_LIST, NOT_COMPLETE = "NOT IN THIS LIST", "NOT COMPLETE"  # the start of a line of the list that lacks withdrawals
SHOPEE_DAYS, SETTLED_DAYS = "Shopee order income", "Lazada statements"
SHOPEE_STATEMENT, SHOPEE_INCOME, SHOPEE_BALANCE, LAZADA_INCOME, LAZADA_BALANCE = KINDS = kinds.FILES
SHOWN = 10  # days or changes on one screen
_DAY = timedelta(days=1)


# ---------------------------------------------------------------------------------------------
# The files


@dataclass
class MonthData:
    """The statements and lists of one month. A StatementError in the place of one says why it is not there."""

    shopee_statement: object  # ms.IncomeStatement
    shopee_income: object  # ms.Statement
    shopee_balances: object  # [ms.Balance]
    lazada_income: object  # ms.Statement
    lazada_balances: object  # [ms.Balance]
    lazada_unknown: list = field(default_factory=list)  # the ms.FeeLines of the income report with a name nobody has classified


class NotThere(ms.StatementError):
    """The folder was read, and no file of this kind and month is in it. Any other StatementError of paths() means: cannot know."""


def by_age(paths):
    """The files from old to new. The last one counts: of a kind and its days the readers take the newest."""
    return sorted(sorted(paths), key=lambda path: path.stat().st_mtime)


class MonthFolder:
    """The shared folder with Shopee and Lazada in it. It is only read."""

    def __init__(self, folder, month):
        self._folder, self._month = Path(folder), month
        self.used, self.older = [], []  # paths
        self._found = {}  # kind -> its paths
        if not self._folder.is_dir():
            raise ms.StatementError(f"the folder {self._folder} is not there")

    def read(self):
        unknown = []
        return MonthData(
            self._try(self._monthly_statement),
            self._try(lambda: ms.read_shopee(self.paths(SHOPEE_INCOME), [])),
            self._try(lambda: [ms.read_shopee_balance(path, stop_at_hole=False) for path in self.paths(SHOPEE_BALANCE)]),
            self._try(lambda: ms.read_lazada(self.paths(LAZADA_INCOME), unknown)),
            self._try(lambda: [ms.read_lazada_balance(path) for path in self.paths(LAZADA_BALANCE)]), unknown)

    def paths(self, kind):
        """The files of one of KINDS. A StatementError says which one is missing."""
        if kind not in self._found:
            self._found[kind] = self._find(kind)
        return self._found[kind]

    def _find(self, kind):
        """The newest file of the month, or of each stretch of days when the names of this kind have the days."""
        found = {}
        for path in self._files(kind.platform):
            days = kind.days_of(path.name)
            if days and days[0] <= self._month.last and days[1] >= self._month.first:
                found.setdefault(days, []).append(path)
        if not found:
            raise NotThere(f"{kind.name(self._month.first, self._month.last)} is missing")
        return [self._newest(paths) for _, paths in sorted(found.items())]

    @staticmethod
    def _try(read):
        try:
            return read()
        except ms.StatementError as error:
            return error

    def _monthly_statement(self):
        path, = self.paths(SHOPEE_STATEMENT)
        statement = ms.read_shopee_statement(path)
        if (statement.first, statement.last) != (self._month.first, self._month.last):
            raise ms.StatementError(f"{path.name} is the statement of {_text(statement.first)} to {_text(statement.last)}")
        return statement

    def _files(self, platform):
        try:
            return sorted(path for path in (self._folder / platform).iterdir() if path.is_file())
        except OSError:
            raise ms.StatementError(f"the folder {platform} cannot be opened") from None

    def _newest(self, paths):
        *older, newest = by_age(paths)
        self.older += older
        self.used.append(newest)
        return newest


# ---------------------------------------------------------------------------------------------
# The checks


class Ledger:
    """The balance lists of one platform as one row of lines, the oldest first."""

    def __init__(self, balances):
        self.periods = [balance.period for balance in balances]
        self.lines = []
        self.problem = next((balance.problem for balance in balances if balance.problem), None)  # a DoesNotAddUp
        for balance in sorted(balances, key=lambda one: one.period):  # lists may overlap: the same line in two of them counts once
            known = Counter(self.lines)
            for line in balance.entries:
                if known[line]:
                    known[line] -= 1
                else:
                    self.lines.append(line)
        for before, line in zip(self.lines, self.lines[1:]):
            if None not in (before.after, line.after) and before.after + line.cents != line.after:
                self.problem = self.problem or ms.DoesNotAddUp(f"the balance lists do not join up between {_text(before.day)} and {_text(line.day)}, so a line or a file is missing",
                                                               abs(before.after + line.cents - line.after))

    def of(self, month):
        return [line for line in self.lines if month.first <= line.day <= month.last]

    def balance_before(self, day):
        """The balance as `day` begins. None when the list has no line or does not show the balance after one."""
        earlier = [line for line in self.lines if line.day < day]
        if earlier:
            return earlier[-1].after
        return self._start(self.lines[0]) if self.lines else None

    def balance_from(self, day):
        """The same, told by the first line from `day` on. It differs from the line before only when one between them is missing."""
        later = [line for line in self.lines if line.day >= day]
        return self._start(later[0]) if later else self.balance_before(day)

    @staticmethod
    def _start(line):
        return None if line.after is None else line.after - line.cents


@dataclass(frozen=True)
class Check:
    platform: str
    name: str
    status: str
    text: str
    cents: int = None  # by how much it does not add up, when that is known


@dataclass(frozen=True)
class Payout:
    """A line of the list. Without an amount it says what the list lacks."""

    day: str
    platform: str
    reference: str
    cents: int = None

    def cells(self):
        return [self.day, self.platform, self.reference, "" if self.cents is None else _plain(self.cents), "", "", ""]

    def says(self):
        return ", ".join(text for text in (self.day and _text(date.fromisoformat(self.day)), self.platform, self.reference,
                                           "" if self.cents is None else _money(self.cents)) if text)


class MonthCheck:
    """Every check of one month, the total of each day and the payouts, from a MonthData."""

    def __init__(self, month, data):
        self._month, self._data = month, data
        self._shopee, self._lazada = (self.ledger(balances) for balances in (data.shopee_balances, data.lazada_balances))
        statement = self._check(SHOPEE, STATEMENT, self._shopee_statement)
        self._proven = statement.status == OK
        self.checks = [statement, self._check(SHOPEE, BY_DAY, self._shopee_days), self._check(SHOPEE, ORDERS, self._shopee_orders),
                       self._check(SHOPEE, WALLET, self._shopee_balance), self._check(LAZADA, SETTLED, self._lazada_settled)]
        self.payouts = [row for platform, ledger in zip(PLATFORMS, (self._shopee, self._lazada)) for row in self._payouts(platform, ledger)]
        self.days = {SHOPEE_DAYS: self._income_by_day(self._shopee) if isinstance(self._shopee, Ledger) else {},
                     SETTLED_DAYS: Counter({s.day: s.cents for s in self._statements()}) if isinstance(data.lazada_income, ms.Statement) else {}}

    @property
    def exit_code(self):
        found = {check.status for check in self.checks}
        return 1 if DIFFERENT in found else 2 if NOT_CHECKED in found else 0

    @staticmethod
    def ledger(balances):
        return balances if isinstance(balances, ms.StatementError) else Ledger(balances)

    @staticmethod
    def _check(platform, name, run):
        try:
            return Check(platform, name, OK, run())
        except ms.DoesNotAddUp as error:
            return Check(platform, name, DIFFERENT, str(error), error.cents)
        except ms.StatementError as error:
            return Check(platform, name, NOT_CHECKED, str(error))

    @staticmethod
    def need(*parts):
        """Stop with everything that is missing, so that it can be fetched in one go."""
        if problems := [part for part in parts if isinstance(part, ms.StatementError)]:
            text = "; ".join(map(str, problems))
            if different := [problem for problem in problems if isinstance(problem, ms.DoesNotAddUp)]:
                raise ms.DoesNotAddUp(text, different[0].cents)
            raise ms.StatementError(text)

    def _need_days(self, ledger):
        if gaps := ms.missing_days(ledger.periods, self._month.first, self._month.last):
            raise ms.StatementError(f"the balance list does not cover {_stretches(gaps)}")

    def _income_by_day(self, ledger):
        days = Counter()
        for line in ledger.of(self._month):
            if line.what == ms.INCOME:
                days[line.day] += line.cents
        return days

    # --- Shopee
    def _shopee_statement(self):
        """A hole in the balance list shows here as well, with its day, when it is an order that is missing.

        The PDF is made after the month has ended, so when it agrees the last day has all its order income too. It
        says nothing about a withdrawal or a deduction that came later on that day.
        """
        statement, ledger = self._data.shopee_statement, self._shopee
        self.need(ledger, statement)
        self._need_days(ledger)
        listed = sum(self._income_by_day(ledger).values())
        total = statement.total
        if total == listed:
            return f"{_money(listed)} order income in both"
        text = f"{_money(total)} on the statement, {_money(listed)} in the balance list, a difference of {_money(abs(total - listed))}. "
        if isinstance(self._data.shopee_income, ms.StatementError):
            raise ms.DoesNotAddUp(f"{text}The day is not known without the income file", abs(total - listed))
        differ, _ = self._compare_days(whole=True)
        if not differ:
            raise ms.DoesNotAddUp(f"{text}The two lists agree on every day they share. Download the three files again", abs(total - listed))
        raise ms.DoesNotAddUp(f"{text}Day{'s' if len(differ) > 1 else ''} with the difference: {_some([_text(day) for day in differ])}", abs(total - listed))

    def _compare_days(self, whole):
        """({day: (income file, balance list)} where they differ, the days that both have in full).

        The last day of a file is in full only when `whole`: a file made on that day lacks what came later.
        """
        by_income, by_balance = Counter(), self._income_by_day(self._shopee)
        for order in self._data.shopee_income.orders.values():
            for line in order.lines:
                if line.name in ms.SHOPEE_COLUMNS:  # the others are money after the payout, no order income
                    by_income[line.day] += line.cents
        days = [day for day in _days(self._month) if all(self._has(periods, day, whole) for periods in (self._data.shopee_income.covered, self._shopee.periods))]
        return {day: (by_income[day], by_balance[day]) for day in days if by_income[day] != by_balance[day]}, days

    def _has(self, periods, day, whole):
        return any(first <= day <= last and (day < last or whole and day == self._month.last) for first, last in periods)

    def _shopee_days(self):
        self.need(self._data.shopee_income, self._shopee)
        differ, days = self._compare_days(whole=self._proven)
        if differ:
            raise ms.DoesNotAddUp(_some([f"{_text(day)}: {_money(income)} in the income file, {_money(balance)} in the balance list" for day, (income, balance) in differ.items()]),
                                  sum(abs(income - balance) for income, balance in differ.values()))
        if len(days) == len(_days(self._month)):
            return f"equal on all {len(days)} days"
        equal = f"equal on {len(days)} day{'' if len(days) == 1 else 's'}"
        gaps = ms.missing_days([(day, day) for day in days], self._month.first, self._month.last)
        if gaps == [(self._month.last, self._month.last)] and not self._proven:
            raise ms.StatementError(f"{equal}. {_text(self._month.last)} is not proven yet: the last day of a file counts only when the monthly statement agrees")
        raise ms.StatementError(f"{equal}. Not covered in full: {_stretches(gaps)}")

    def _shopee_orders(self):
        """The reader stops at an order whose amounts do not add up, so it has checked every one."""
        self.need(self._data.shopee_income)
        paid = sum(any(self._month.first <= line.day <= self._month.last for line in order.lines) for order in self._data.shopee_income.orders.values())
        if not paid:
            raise ms.StatementError("the income file has no order of this month")
        text = f"{paid} order{'' if paid == 1 else 's'}, each adds up to its payout"
        if gaps := ms.missing_days(self._data.shopee_income.covered, self._month.first, self._month.last):
            raise ms.StatementError(f"{text}, but the income file does not cover {_stretches(gaps)}")
        return text

    def _shopee_balance(self):
        self.need(self._shopee)
        self.need(self._shopee.problem)
        self._need_days(self._shopee)
        lines = self._shopee.of(self._month)
        if not lines:
            raise ms.StatementError("the balance list has no line in this month")
        self._need_known(lines)
        sums = Counter()
        for line in lines:
            sums[line.what] += line.cents
        parts = ((ms.INCOME, "order income"), (ms.OTHER_LINE, "other lines"), (ms.TOP_UP, "top-ups"), (ms.WITHDRAWAL, "withdrawals"))
        # The ledger has followed the balance from line to line, so this is true whenever it could be made.
        return (f"{_money(lines[0].after - lines[0].cents)} at the start" + "".join(f" {'-' if sums[what] < 0 else '+'} {_money(abs(sums[what]))} {name}" for what, name in parts)
                + f" = {_money(lines[-1].after)} at the end")

    @staticmethod
    def _need_known(lines):
        if unknown := sorted({line.text for line in lines if line.what == ms.UNKNOWN}):
            raise ms.StatementError(f"a kind of line nobody has seen yet: {', '.join(map(repr, unknown))}")

    # --- Lazada
    def _statements(self):
        return [s for s in self._data.lazada_income.daily if self._month.first <= s.day <= self._month.last]

    def _lazada_settled(self):
        """Each day's statement is paid into the balance on the next day, so My Balance is compared from the 2nd to the 1st.

        All of those days are compared, not only the ones the statements name: a few days without a statement are
        normal, and only a payment without its statement shows that the income report was cut off.
        """
        self.need(self._data.lazada_income, self._lazada)
        if unknown := sorted({line.name for line in self._data.lazada_unknown}):
            raise ms.StatementError(f"unknown fee name {', '.join(map(repr, unknown))}; classify it before the next run")
        statements = self._statements()
        if gaps := self._data.lazada_income.missing_days(self._month.first, self._month.last):
            raise ms.StatementError(f"No statement for {_stretches(gaps)}")
        if waiting := [s.day for s in statements if s.released is None]:
            raise ms.StatementError(f"the income report does not say when these statements were paid: {_some([_text(day) for day in waiting])}")
        end = self._month.last + _DAY
        first, last = min(self._month.first + _DAY, *(s.released for s in statements)), max(end, *(s.released for s in statements))
        (starts, ends), = self._lazada.periods
        lines = [line for line in self._lazada.lines if first <= line.day <= last]
        self._need_known([*lines, *self._lazada.of(self._month)])
        expected, settled = Counter(), Counter()
        for statement in statements:
            expected[statement.released] += statement.cents
        for line in lines:
            if line.what == ms.INCOME:
                settled[line.day] += line.cents
        days = sorted(day for day in expected.keys() | settled.keys() if starts <= day <= ends)
        if differ := [day for day in days if expected[day] != settled[day]]:
            raise ms.DoesNotAddUp(_some([f"{_text(day)}: {_money(expected[day])} on the statement, {_money(settled[day])} in My Balance" for day in differ]),
                                  sum(abs(expected[day] - settled[day]) for day in differ))
        cut = [f"My Balance starts on {_text(starts)}, after the month began"] if starts > self._month.first else []
        if ends < last:
            cut.append(f"My Balance ends on {_text(ends)}, and the end of the month is paid on {_text(last)}")
        if cut:
            raise ms.StatementError(f"equal on {len(days)} days. {'; '.join(cut)}")
        return f"{_money(sum(expected.values()))} of {len(statements)} daily statements reached the balance, each on the day it was paid"

    # --- the list
    def _payouts(self, platform, ledger):
        """One row for each withdrawal, and one for each thing that is not sure."""
        if problem := ledger if isinstance(ledger, ms.StatementError) else ledger.problem:
            return [Payout("", platform, f"{NOT_IN_LIST}: {problem}")]
        lines = ledger.of(self._month)
        rows = [Payout(str(line.day), platform, " ".join(filter(None, (line.text, line.number or line.time))), -line.cents) for line in lines if line.what == ms.WITHDRAWAL]
        try:
            self._need_known(lines)
        except ms.StatementError as error:
            rows.append(Payout("", platform, f"{NOT_COMPLETE}: {error}"))
        proof = next(check for check in self.checks if check.name == PROOF[platform])
        return rows if proof.status == OK else [*rows, Payout("", platform, f"NOT PROVEN YET: {proof.name}: {proof.status}")]


# ---------------------------------------------------------------------------------------------
# What is kept, so that a month can be read again


@dataclass
class Record:
    """What one reading found: no order number, only days, sums and withdrawals."""

    checks: list = field(default_factory=list)  # [platform, name, status, text]
    days: dict = field(default_factory=dict)  # name -> {day: cents}
    payouts: list = field(default_factory=list)  # [day, platform, reference, cents]
    list_version: int = 0

    @classmethod
    def of(cls, result):
        return cls([[c.platform, c.name, c.status, c.text] for c in result.checks],
                   {name: {str(day): cents for day, cents in sorted(days.items())} for name, days in result.days.items()},
                   [[p.day, p.platform, p.reference, p.cents] for p in result.payouts])

    def platforms(self):
        """The platforms whose withdrawals could be read."""
        return set(PLATFORMS) - {platform for platform, word in self.lacks() if word == NOT_IN_LIST}

    def lacks(self):
        """{(platform, word)} of the platforms whose withdrawals are not all in the list, or not at all. The reason behind the word can change."""
        return {(row.platform, word) for row in self._rows() if row.cents is None for word in (NOT_IN_LIST, NOT_COMPLETE) if row.reference.startswith(word)}

    def withdrawals(self):
        return Counter(row for row in self._rows() if row.cents is not None)

    def read_lists(self):
        """{name: what it says} of each list that could be read. A list that was refused is not one of them, whatever is left of its days.

        Shopee's order income is in the same file as its withdrawals. Lazada's statements are in a file of their own: no day at all means that it was not there."""
        platforms, rows = self.platforms(), self.withdrawals()
        lists = {f"{platform} withdrawals": Counter({row: times for row, times in rows.items() if row.platform == platform}) for platform in PLATFORMS if platform in platforms}
        return lists | {name: days for name, days in self.days.items() if (SHOPEE in platforms if name == SHOPEE_DAYS else days)}

    def notes(self):
        """What is not sure, one text for each line without an amount."""
        return [row.says() for row in self._rows() if row.cents is None]

    def _rows(self):
        return [Payout(*row) for row in self.payouts]

    def changes(self, before, known):
        """What is not as in the reading `before`, in words. Only the days are cut off, so a withdrawal always shows.

        `known`: {name: what it said} of each list in the newest reading that had it. Of a list that cannot be read now nobody
        knows what changed, so nothing of it is called gone. The days of one that no reading had are not compared."""
        lists = self.read_lists()
        rows, old_rows = self.withdrawals(), sum((known.get(f"{platform} withdrawals", Counter()) for platform in PLATFORMS if f"{platform} withdrawals" in lists), Counter())
        found = [f"New in the list: {row.says()}" for row in (rows - old_rows).elements()]
        found += [f"No longer in the list: {row.says()}" for row in (old_rows - rows).elements()]
        old_checks = {(platform, name): (status, text) for platform, name, status, text in before.checks}
        found += [f"{platform}, {name}: {old_checks.get((platform, name), ('not there',))[0]} before, {status} now"
                  for platform, name, status, _ in self.checks if old_checks.get((platform, name), ("",))[0] != status]
        by_day = []
        for name in [name for name in self.days if name in lists and name in known]:
            days, old = lists[name], known[name]
            by_day += [f"{name}, {_text(date.fromisoformat(day))}: {_money(old.get(day, 0))} before, {_money(days.get(day, 0))} now"
                       for day in sorted(days.keys() | old.keys()) if days.get(day, 0) != old.get(day, 0)]
        return found + _first(by_day)


def kept_records(folder, month):
    """{version: Record} of everything that was kept of a month in the private folder."""
    name = re.compile(re.escape(RECORD_NAME.format(month, "#")).replace(r"\#", r"(\d+)"))
    return {int(found[1]): _record(path, month) for path in Path(folder).iterdir() if (found := name.fullmatch(path.name))}


def _record(path, month):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw["schema"] != RECORD_SCHEMA or raw["month"] != str(month):
            raise ValueError
        return Record(raw["checks"], raw["days"], raw["payouts"], int(raw["list_version"]))
    except (OSError, ValueError, KeyError, TypeError):
        raise ms.StatementError(f"{path.name} cannot be read; nothing was written. Put it back from the backup") from None


class Kept:
    """The versions of the list and of the record of one month. Nothing is ever written over."""

    def __init__(self, month, list_folder, records):
        self._month, self._list_folder, self._records = month, Path(list_folder), Path(records)
        for folder in (self._list_folder, self._records):
            if not folder.is_dir():
                raise ms.StatementError(f"the folder {folder} is not there")
        self._version = self._newest(self._records, RECORD_NAME)
        self._before = _record(self._records / RECORD_NAME.format(month, self._version), month) if self._version else None

    def _newest(self, folder, name):
        """The highest version, also of a list that somebody saved under another ending or with more words in its name."""
        start = re.compile(re.escape(name.format(self._month, "#").split("#")[0]) + r"(\d+)(?!\d)")
        return max((int(found[1]) for path in folder.iterdir() if (found := start.match(path.name))), default=0)

    def _last_known(self, now):
        """({name: what it said} of each list in the newest reading that had it, the lists that are back: read now and not last time)."""
        known = self._before.read_lists()
        if back := now.read_lists().keys() - known.keys():
            for _, older in sorted(kept_records(self._records, self._month).items(), reverse=True):
                known = older.read_lists() | known
        return known, sorted(back)

    def save(self, now, files):
        """Keep the record `now` when it is not as the last one. Returns what was done, in words."""
        before = self._before
        name = lambda version: LIST_NAME.format(self._month, version)  # noqa: E731
        if not before and not now.platforms():
            return ["No list: the withdrawals of neither platform could be read"]
        newest = self._newest(self._list_folder, LIST_NAME)
        # A list that lacks withdrawals says so, and so does one that lacks none any more: nobody reads an older one as complete.
        same_list = before and (before.withdrawals(), before.lacks()) == (now.withdrawals(), now.lacks()) and newest >= before.list_version
        known, back = self._last_known(now) if before else ({}, [])
        changes = now.changes(before, known) if before else []
        notes = now.notes()
        if same_list and not changes and not back and before.notes() == notes:
            return [f"Nothing has changed since the last reading. The newest list is {name(before.list_version)}"]
        said = [f"{platform} was read last time and not now: its withdrawals are only in {name(before.list_version)}"
                for platform in (sorted(before.platforms() - now.platforms()) if before else ())]
        said += [f"{text}: {', '.join(names)}" for text, names in (
            ("Not read last time, so compared with the newest reading that had it", [name for name in back if name in known]),
            ("Read for the first time, so there is nothing to compare it with", [name for name in back if name not in known])) if names]
        said += ["What changed since the last reading:", *(f"  {text}" for text in changes)] if changes else []
        if same_list:
            now.list_version = before.list_version
            said.append(f"The withdrawals are the same, so {name(now.list_version)} stays the newest list. "
                        + (f"Not sure now: {'; '.join(notes)}" if notes else "The totals of both platforms are OK now"))
        else:
            now.list_version = newest + 1
            self._write(self._list_folder / name(now.list_version), _csv([LIST_COLUMNS, *(Payout(*row).cells() for row in now.payouts)]))
            said.append(f"New list of payouts: {name(now.list_version)}")
        raw = {"schema": RECORD_SCHEMA, "month": str(self._month), "read_at": f"{datetime.now():%Y-%m-%d %H:%M}", "files": files,
               "checks": now.checks, "days": now.days, "payouts": now.payouts, "list_version": now.list_version}
        self._write(self._records / RECORD_NAME.format(self._month, self._version + 1), json.dumps(raw, indent=1).encode("utf-8"))
        return said

    @staticmethod
    def _write(path, data):
        try:
            with open(path, "xb") as handle:  # x: never over a file that is there
                handle.write(data)
        except OSError:
            raise ms.StatementError(f"{path.name} could not be written") from None


# ---------------------------------------------------------------------------------------------
# Words and numbers


def _plain(cents):
    return f"{'-' if cents < 0 else ''}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def _money(cents):
    return f"{'-' if cents < 0 else ''}S${abs(cents) // 100:,}.{abs(cents) % 100:02d}"


def _text(day):
    return f"{day.day} {day:%B %Y}"


def _stretches(gaps):
    return ", ".join(_text(first) if first == last else f"{_text(first)} to {_text(last)}" for first, last in gaps)


def _first(texts):
    return texts if len(texts) <= SHOWN else [*texts[:SHOWN], f"and {len(texts) - SHOWN} more"]


def _some(texts):
    return "; ".join(_first(texts))


def _days(month):
    return [month.first + n * _DAY for n in range((month.last - month.first).days + 1)]


def _csv(rows):
    text = io.StringIO(newline="")
    csv.writer(text).writerows(rows)
    return text.getvalue().encode("utf-8-sig")  # Excel needs the mark to read the file as UTF-8


def _screen(month, result, older):
    yield f"{month.first:%B %Y}"
    for platform in PLATFORMS:
        yield platform
        for check in result.checks:
            if check.platform == platform:
                yield f"  {check.status:<16} {check.name}: {check.text}"
    for path in older:
        yield f"Not used, because a newer copy is there: {path.name}"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check the monthly files of Shopee and Lazada, and list the payouts for the bank.")
    parser.add_argument("--month", required=True, help="YYYY-MM")
    parser.add_argument("--folder", required=True, help="the marketplace folder, with Shopee and Lazada in it; it is only read")
    parser.add_argument("--list-to", metavar="FOLDER", help="where the list of payouts goes; without it nothing is written")
    parser.add_argument("--records", metavar="FOLDER", help="private folder for what each reading found; needed with --list-to")
    args = parser.parse_args(argv)
    try:
        if bool(args.list_to) != bool(args.records):
            raise ms.StatementError("--list-to and --records go together")
        month = Month.parse(args.month)
        kept = Kept(month, args.list_to, args.records) if args.list_to else None
        folder = MonthFolder(args.folder, month)
        result = MonthCheck(month, folder.read())
        print("\n".join(_screen(month, result, folder.older)))
        files = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.used} if kept else {}
        print("\n".join(kept.save(Record.of(result), files) if kept else ["Nothing was written: this was only a check"]))
    except (ms.StatementError, OSError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 2
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
