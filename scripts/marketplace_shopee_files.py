"""Shopee's own two files as an extra check beside SiteGiant: what Shopee took back after the payout.

SiteGiant is the source of the monthly figures. It does not show every deduction Shopee makes after the payout, so
two files that anyone with the shop's login can download are read beside it: the income workbook ("Income
released") and the balance report ("My balance"). marketplace_statements.py reads both; this module compares them,
keeps what earlier runs read, and says how far the check goes. The rules that use it are in marketplace_sales.py.

- The check is done when both files cover the same days without a hole and say the same for every order. Else it is
  "not done", with the reason. Neither stops the month (owner, 24 Dec 2026): a deduction that was read counts anyway.
- The last day of the files does not count: a file downloaded on that day lacks what came later. It does when it is the
  last day of a month and Shopee's own statement of that month, a PDF made afterwards, has the same total. That proves
  the order income of the day, not a deduction later on it.
- A kind of deduction that nobody has classified is kept as `unknown`, which holds its order.
- One deduction can have another day in another file. The same amount on two days that no single file shows counts once,
  and holds its order until one file shows both days.

It reads local files and nothing else (standard library, no network).
"""

import hashlib
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path

import marketplace_statements as ms
from marketplace_sitegiant import SHOPEE

REFUND, PART_REFUND, REFUND_GIVEN_BACK = "refund", "part refund", "refund given back"
FEE, COMMISSION, COMPENSATION, UNKNOWN = "return handling fee", "affiliate commission", "compensation", "unknown"
OTHER_DAY = "maybe a deduction with another day"  # it is counted already, unless Shopee took the same amount twice
WHAT = (REFUND, PART_REFUND, REFUND_GIVEN_BACK, FEE, COMMISSION, COMPENSATION, UNKNOWN, OTHER_DAY)
OF_THE_SALE = (REFUND, PART_REFUND, REFUND_GIVEN_BACK, UNKNOWN)
FEES = (FEE, COMMISSION, COMPENSATION)  # these never change the net sale
_NAMES = {
    ms.SHOPEE_LATER_REFUND: REFUND, ms.SHOPEE_PART_REFUND: PART_REFUND, ms.SHOPEE_REFUND_PAID_BACK: REFUND_GIVEN_BACK}
_KINDS = {ms.HANDLING: FEE, ms.AFFILIATE: COMMISSION, ms.COMPENSATION: COMPENSATION, ms.UNKNOWN: UNKNOWN}
_KNOWN = tuple(what for what in WHAT if what not in (UNKNOWN, OTHER_DAY))
_DAY = timedelta(days=1)
_NEAR = timedelta(days=14)  # between two versions of one deduction. Two real ones of the same amount are held too when they are nearer


@dataclass
class ShopeeFiles:
    """What Shopee's own files showed, in this run and the ones before. Cents with GST, signed as Shopee books them."""

    lines: dict = field(default_factory=dict)  # order number -> Counter of (day, one of WHAT, cents)
    first: date = None  # the check is done from this day to `last`, both in full; None when it never was
    last: date = None
    reasons: tuple = ("none were given",)  # why this run's files are not the check; empty when they are
    differences: dict = field(default_factory=dict)  # order number -> (cents in the income file, in the balance report)
    buyer_paid: dict = field(default_factory=dict)  # order number -> what the buyer paid for the goods, without shipping; kept for later runs
    counted: dict = field(default_factory=dict)  # order number -> `can_have_taken_back` when its month was last read

    def taken_back(self, number):
        """What Shopee took back of the sale after the payout, less what it gave back."""
        return self._sum(number, OF_THE_SALE)

    def can_have_taken_back(self, number):
        """The same, when every deduction with two days is really two. It moves with each new line, so an older month is asked for."""
        return self._sum(number, (*OF_THE_SALE, OTHER_DAY))

    def _sum(self, number, kinds):
        return -sum(cents * times for (_, what, cents), times in self.lines.get(number, {}).items() if what in kinds)

    def with_orders(self, data):
        """The orders with what Shopee's files know about each: its lines after the payout, and the coins the buyer used."""
        orders = {}
        for key, order in data.orders.items():
            if order.platform == SHOPEE:
                lines = tuple((what, cents) for (_, what, cents), times in sorted(self.lines.get(order.number, {}).items()) for _ in range(times))
                in_file = self._coins(order)
                order = replace(order, after_payout=tuple(line for line in lines if line[0] != OTHER_DAY), coins=order.coins if in_file is None else in_file,
                                maybe_twice=sum(abs(cents) for what, cents in lines if what == OTHER_DAY))
            orders[key] = order
        return replace(data, orders=orders)

    def _coins(self, order):
        """What Shopee paid in the buyer's place beside its voucher: coins, and discounts for a way of paying.

        None when that is not known. A buyer can also pay a little more than the goods cost, and nothing says what for.
        """
        paid = self.buyer_paid.get(order.number)
        if paid is None or order.refund or order.net_sale <= 0:
            return None
        coins = order.net_sale - order.rebate - order.platform_voucher - paid
        return coins if coins >= 0 else None

    def says(self, first):
        """One sentence for finance about the month that starts on `first`."""
        done = self.first is not None and self.first <= first <= self.last
        problem = () if self.reasons == ShopeeFiles.reasons else self.reasons
        why = "; ".join(self.reasons)
        if done:
            return f"checked against Shopee's own files up to {_text(self.last)}" + (
                f". The new files are not used for the check: {why}" if problem else "")
        if self.first is not None and not problem:
            why = (f"they start on {_text(self.first)}, after the month began" if self.first > first
                   else f"they end on {_text(self.last)}, before the month began")
        return f"not checked against Shopee's own files: {why}"

    # --- kept in reported.json
    def dump(self):
        """What the next run needs, or None when no file was ever read."""
        if self.first is None and not self.lines and not self.buyer_paid:
            return None
        return {
            "from": self.first and str(self.first), "to": self.last and str(self.last), "counted": self.counted, "paid": self.buyer_paid,
            "lines": {number: [[str(day), what, cents, times] for (day, what, cents), times in sorted(lines.items())] for number, lines in self.lines.items()}}

    @classmethod
    def load(cls, raw):
        """Raise ValueError, TypeError, KeyError or AttributeError when `raw` is not what dump() wrote."""
        if set(raw) != {"from", "to", "counted", "paid", "lines"} or (raw["from"] is None) != (raw["to"] is None):
            raise ValueError
        first, last = (raw[k] and date.fromisoformat(raw[k]) for k in ("from", "to"))
        lines = {}
        for number, kept in raw["lines"].items():
            lines[number] = Counter({(date.fromisoformat(day), what, cents): times for day, what, cents, times in kept})
            if any(what not in WHAT or type(cents) is not int or type(times) is not int for (_, what, cents), times in lines[number].items()):
                raise ValueError
        if not all(type(cents) is int for amounts in (raw["counted"], raw["paid"]) for cents in amounts.values()):
            raise ValueError
        return cls(lines, first, last, counted=raw["counted"], buyer_paid=raw["paid"])


def read(paths, before):
    """Read this run's files beside what the runs `before` kept. Whatever is wrong with a file ends up in `reasons`."""
    if not paths:
        return before
    return _Reader(before).read(paths)


class _Reader:
    """Reads one run's files. Every problem is collected, so that one bad file does not hide the next."""

    def __init__(self, before):
        self._before, self._reasons = before, []

    def read(self, paths):
        incomes, alone, balances, unknown, statements = [], [], [], [], []
        for path in self._once(paths):
            try:
                if Path(path).suffix.lower() == ".pdf":
                    statements.append(ms.read_shopee_statement(path))
                elif ms.is_balance_report(path):
                    balances.append(ms.read_shopee_balance(path))
                else:
                    alone.append(ms.read_shopee([path], unknown))  # so that each still counts when the others cannot be read, or do not go with it
                    incomes.append(path)
            except ms.StatementError as error:
                self._reasons.append(str(error))
        income = self._income(incomes)
        self._reasons += sorted({*unknown, *(text for balance in balances for text in balance.unknown)})
        in_balance = _all_lines(balance.lines for balance in balances)
        in_income = _all_lines({number: order.lines for number, order in file.orders.items()} for file in alone)
        periods = [period for file in alone for period in file.covered], [balance.period for balance in balances]
        both = {number: _both(in_income.get(number, Counter()), in_balance.get(number, Counter()), *periods) for number in in_income.keys() | in_balance.keys()}
        days, differences = self._check(income, balances, statements, in_income, in_balance, {number for number, (_, clear) in both.items() if not clear})
        first, last = self._range_with_before(days) if not self._reasons else (self._before.first, self._before.last)
        lines = dict(self._before.lines)
        if not self._reasons:  # these files are right about their days, whatever was read of them before
            lines = {number: Counter({line: times for line, times in kept.items() if not days[0] <= line[0] <= days[1]}) for number, kept in lines.items()}
        checked = [(self._before.first, self._before.last)] if self._before.first else []
        for number, (found, _) in both.items():
            kept = lines.get(number, Counter())
            lines[number] = _joined(kept, _once_a_deduction(kept, found, checked, [*periods[0], *periods[1]]))
        lines = {number: kept for number, kept in lines.items() if kept}
        paid = {number: order.buyer_paid - sum(line.cents for line in order.named("Shipping Fee Paid by Buyer"))
                for number, order in (income.orders if income else {}).items() if order.buyer_paid is not None}
        return ShopeeFiles(lines, first, last, tuple(self._reasons), differences, {**self._before.buyer_paid, **paid}, self._before.counted)

    def _once(self, paths):
        seen = {}
        for path in paths:
            name = Path(path).name
            try:
                checksum = hashlib.sha256(Path(path).read_bytes()).hexdigest()
            except OSError:
                self._reasons.append(f"{name}: cannot be read")
                continue
            if checksum in seen:
                self._reasons.append(f"{name} is the same file as {seen[checksum]}")
            else:
                seen[checksum] = name
                yield path

    def _income(self, paths):
        try:
            return ms.read_shopee(paths, []) if paths else None
        except ms.StatementError as error:
            self._reasons.append(str(error))
            return None

    def _check(self, income, balances, statements, in_income, in_balance, not_clear):
        """((first day, last day) both files cover in full, {the orders they differ on: the two totals}).

        `not_clear`: orders whose lines contradict each other. They differ, also when the totals are the same.
        """
        if not income or not balances:
            missing = [text for text, there in (("the income file", income), ("the balance report", balances)) if not there]
            if not self._reasons:
                self._reasons.append(f"{missing[0]} is missing")
            return None, {}
        ranges = [self._range(periods, text) for periods, text in ((income.covered, "income file"), ([b.period for b in balances], "balance report"))]
        first, last = max(start for start, _ in ranges), min(end for _, end in ranges)
        if not self._is_whole(last, balances, statements, in_balance):
            last -= _DAY
        if first > last:
            self._reasons.append("the two files have no full day in common")
            return None, {}
        differences = _differences(in_income, in_balance, first, last, not_clear)
        if differences:
            names = ", ".join(f"..{number[-4:]}" for number in sorted(differences))
            self._reasons.append(f"the income file and the balance report differ on {len(differences)} order{'' if len(differences) == 1 else 's'} ({names})")
        before = self._before
        if before.first is not None:
            for end, start in ((before.last, first), (last, before.first)):
                if start > end + _DAY:
                    self._reasons.append(f"no files cover {_text(end + _DAY)} to {_text(start - _DAY)}")
        return (first, last), differences

    def _is_whole(self, last, balances, statements, in_balance):
        """Whether the last day of the files counts: the statement of the month that ends with it has the same total."""
        for statement in statements:
            if statement.last != last or ms.missing_days([balance.period for balance in balances], statement.first, last):
                continue
            paid = sum(cents * times for lines in in_balance.values() for (day, what, cents), times in lines.items() if not what and statement.first <= day <= last)
            if paid == statement.total:
                return True
            self._reasons.append(f"the monthly statement of {last:%B %Y} and the balance report have another total")
        return False

    def _range_with_before(self, days):
        """The checked days grow, and never have a hole."""
        first, last = days
        return (first, last) if self._before.first is None else (min(first, self._before.first), max(last, self._before.last))

    def _range(self, periods, text):
        first, last = min(start for start, _ in periods), max(end for _, end in periods)
        for start, end in ms.missing_days(periods, first, last):
            self._reasons.append(f"no {text} covers {_text(start)} to {_text(end)}")
        return first, last


def _all_lines(files):
    """{order number: Counter of (day, one of WHAT or "" for the payout, cents)}. A line in two files counts once."""
    found = {}
    for lines in files:
        for number, amounts in lines.items():
            one = Counter()
            for line in amounts:
                one[(line.day, what_it_is(line), line.cents)] += 1
            found[number] = found.get(number, Counter()) | one
    return found


def what_it_is(line):
    """One of WHAT, or "" for a part of the payout."""
    return "" if line.name in ms.SHOPEE_COLUMNS else _NAMES.get(line.name) or _KINDS.get(line.kind, "")


def lines_after_payout(lines):
    """SiteGiantOrder.after_payout of one order's lines in an income file: (one of WHAT, cents) of each line after the payout."""
    return tuple((what, line.cents) for line in sorted(lines) if (what := what_it_is(line)))


def _joined(one, other):
    """Both, with a line that is in both counted once. One that was unknown can be known in a later file, or after its kind was added."""
    lines = one | other
    for (day, what, cents), times in list(lines.items()):
        if what not in _KNOWN:
            lines[(day, what, cents)] = times - sum(lines[(day, known, cents)] for known in _KNOWN)
    return +lines


def _once_a_deduction(one, other, one_covers, other_covers):
    """`other`, with each line that can be a line of `one` under another day marked as that.

    The amount is the same, and neither side has the line of the other. That is one deduction with two days when a file
    covers the day it lacks. It can be when the days are near each other: then nobody knows, because no file covers both.
    """
    def covers(periods, day):
        return any(start <= day <= end for start, end in periods)
    alone = Counter({line: times for line, times in one.items() if line[1] in OF_THE_SALE and not _has(other, line)})
    marked = Counter()
    for line, times in sorted(other.items()):
        day, what, cents = line
        if what not in OF_THE_SALE or _has(one, line):
            continue
        for version in sorted(alone):
            if version[2] == cents and (abs(version[0] - day) <= _NEAR or covers(other_covers, version[0]) or covers(one_covers, day)):
                same = min(times - marked[line], alone[version])
                marked[line] += same
                alone[version] -= same
    found = Counter({line: times - marked[line] for line, times in other.items()})
    found.update({(day, OTHER_DAY, cents): times for (day, _, cents), times in marked.items()})
    return +found


def _has(lines, line):
    day, _, cents = line
    return any(lines[(day, what, cents)] for what in OF_THE_SALE)


def _both(income, balance, income_periods, balance_periods):
    """(what the two files show for one order after its payout, whether that is clear).

    A line that only one of them has still counts. When each lacks a line of the other, of a day that it covers, they
    can be two versions of one deduction: nobody knows which is right, so it is unknown, and as large as the larger one.
    Fees are compared on their own: one with two days says nothing about a refund that both files agree on.
    """
    income, balance = (Counter({line: times for line, times in one.items() if line[1]}) for one in (income, balance))
    lines, both, clear = _joined(income, balance), Counter(), True
    counted_once = _joined(income, _once_a_deduction(income, balance, income_periods, balance_periods))
    for of_the_sale in (True, False):
        def part(side, of_the_sale=of_the_sale):
            return Counter({line: times for line, times in side.items() if (line[1] not in FEES) == of_the_sale})
        if not (_lacks(income, part(lines), income_periods) and _lacks(balance, part(lines), balance_periods)):
            both += part(counted_once)
            continue
        clear = False
        larger = min(part(income), part(balance), key=lambda side: sum(cents * times for (_, _, cents), times in side.items()))
        for (day, what, cents), times in larger.items():
            both[(day, UNKNOWN if of_the_sale else what, cents)] += times
    return both, clear


def _lacks(one, lines, periods):
    """Whether a file lacks any of the lines on a day it covers. An unknown line of the same day and amount is that line."""
    return any(times > one[(day, what, cents)] + (one[(day, UNKNOWN, cents)] if what != UNKNOWN else 0)
               for (day, what, cents), times in lines.items() if any(start <= day <= end for start, end in periods))


def _differences(in_income, in_balance, first, last, not_clear):
    """The orders whose money from `first` to `last` is not the same in both files."""
    def total(lines, number):
        return sum(cents * times for (day, _, cents), times in lines.get(number, {}).items() if first <= day <= last)
    totals = {number: (total(in_income, number), total(in_balance, number)) for number in in_income.keys() | in_balance.keys()}
    return {number: pair for number, pair in totals.items() if pair[0] != pair[1] or number in not_clear}


def _text(day):
    return f"{day.day} {day:%B %Y}"
