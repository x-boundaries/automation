"""Monthly marketplace net sales from SiteGiant, compared with AutoCount order by order.

The rules only see `SalesData` (marketplace_sitegiant.py) and AutoCount's lines per order, never a file, so
the source can change without touching them. marketplace_match.py runs them. See docs/marketplace_returns.md.

- The order date decides the month, on both sides. A credit note counts in the month of its order.
- Net sale leaves out platform fees, affiliate commission and shipping. Figures are without GST.
- A month's figure is rounded once, from the exact sum. AutoCount rounds every line, so an order may differ
  by up to ROUNDING cents and still be equal.
- A return that the payment report does not show was taken back after the payout. It is taken off at the
  price on the AutoCount invoice, after the order's discounts, because the return list only shows what the
  buyer got back. That is exact when all that was sold came back, and an estimate when a part did.
- An order that came back whole is not a sale. What Lazada's report still holds of it is taken out.
- Amounts that can still move are listed per month (`Compared.not_final`), so that nobody takes them as exact.

Every order that differs gets one named reason. Two of them fail the run, because then the figure itself may
be wrong: NO_REASON and NOT_IN_REPORT.
"""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import combinations

import marketplace_statements as ms
from csv_safety import coerce_csv_cell

ROUNDING = 3  # cents without GST
QUIET_DAYS = 3  # each channel has orders almost every day; a longer silence means a part of the month is missing
EARLIER_MONTHS = 2

EQUAL = "equal"
RETURN_NOT_BOOKED = "return not booked"
RETURN_AS_EXPENSE = "return booked as an expense line, not taken off sales"
REBATE = "platform rebate not in AutoCount"
CREDIT_EARLY = "credit note, return not in SiteGiant's report yet"
NOT_CREDITED = "cancelled or lost, invoice not credited"
NO_AMOUNTS = "no amounts in SiteGiant's report yet"
NOTHING_YET = "no amounts in SiteGiant's report and no invoice yet"
NOT_INVOICED = "no invoice in AutoCount"
CREDIT_ALONE = "credit note without an invoice"
NOT_IN_REPORT = "not in SiteGiant's report"
NO_REASON = "no reason found"
FAILING = (NO_REASON, NOT_IN_REPORT)

# What is not final yet. The first three are also the order's reason.
LEFT_OUT = "returned, not all taken back in SiteGiant's report yet: taken out of net sales"
STARTED = "return started in SiteGiant's report, sale not taken back yet: still in net sales"
MORE_ON_LIST = "more came back on the return list than SiteGiant's report shows: still in net sales"
ESTIMATE = "part of an order returned after the payout, valued by estimate: taken out of net sales"
NOT_FINAL = {LEFT_OUT: "taken out", STARTED: "still in", MORE_ON_LIST: "still in", ESTIMATE: "taken out"}

ENDED = ("cancelled", "lost or damaged")
REPORTED_FILE = "reported.json"
REPORTED_FORMAT = 1


@dataclass(frozen=True)
class Month:
    year: int
    month: int

    @classmethod
    def of(cls, day):
        return cls(day.year, day.month)

    @classmethod
    def parse(cls, text):
        try:
            return cls.of(date.fromisoformat(f"{text}-01"))
        except ValueError:
            raise ms.StatementError(f"the month {text!r} is not written as YYYY-MM") from None

    @property
    def first(self):
        return date(self.year, self.month, 1)

    @property
    def last(self):
        return (self.first + timedelta(days=31)).replace(day=1) - timedelta(days=1)

    @property
    def before(self):
        return Month.of(self.first - timedelta(days=1))

    def __str__(self):
        return f"{self.year}-{self.month:02d}"


@dataclass
class Compared:
    """One order on both sides. Cents without GST."""

    platform: str
    number: str
    month: Month
    order: object  # SiteGiantOrder, or None when the report does not have it
    booked: object  # AutoCount's lines for the order
    net: Fraction  # SiteGiant's net sale after every return, not rounded
    refund: Fraction  # what all its returns took off
    reason: str
    note: str = ""
    not_final: dict = field(default_factory=dict)  # one of NOT_FINAL -> cents that can still move

    @property
    def autocount(self):
        return self.booked.sales()

    @property
    def difference(self):
        return self.net - self.autocount


class Comparer:
    """Gives one order its net sale and its reason. Holds settings only."""

    def __init__(self, gst_percent, refund_line_code):
        self._gst_percent, self._refund_line_code = Fraction(gst_percent), refund_line_code

    def _ex(self, cents):
        return Fraction(cents) * 100 / (100 + self._gst_percent)

    def compare(self, order, booked):
        later, not_final, problem = self._returned_later(order, booked)
        if order.net_sale and (order.returned_whole or order.return_started and not later and not problem):
            return self._half_shown(order, booked)
        net, refund = self._ex(order.net_sale - later), self._ex(order.refund + later)
        reason, note = (NO_REASON, problem) if problem else self._reason(order, booked, net, later)
        if ESTIMATE in not_final:
            note = _join(note, "the return is an estimate")
        if MORE_ON_LIST in not_final:
            note = _join(f"still in net sales {cash(not_final[MORE_ON_LIST])}", "" if reason == EQUAL else reason, note)
            reason = reason if reason in FAILING else MORE_ON_LIST
        return Compared(order.platform, order.number, Month.of(order.day), order, booked, net, refund, reason, note, not_final)

    def _half_shown(self, order, booked):
        """A return the report does not show in full. A credit note in AutoCount, or none yet, changes nothing here.

        An order that came back whole is not a sale, so the rest is taken out. Otherwise it stays in, and is named.
        """
        rest, sold = self._ex(order.net_sale), self._ex(order.net_sale + order.refund)
        what = LEFT_OUT if order.returned_whole else STARTED
        reason, booked_sales = what, booked.sales()
        if not booked.of("IV"):
            state = "no invoice in AutoCount"
            reason = CREDIT_ALONE if booked.of("CN") else what
        elif abs(booked_sales) <= ROUNDING:
            state = "credit note booked"
        elif any(abs(booked_sales - sale) <= ROUNDING for sale in (sold, sold - self._ex(order.rebate))):
            state = "no credit note yet"
        else:
            reason, state = NO_REASON, "AutoCount holds neither the whole sale nor nothing"
        net, refund = (Fraction(0), sold) if order.returned_whole else (rest, self._ex(order.refund))
        note = f"{'taken out of' if order.returned_whole else 'still in'} net sales {cash(rest)}; {state}"
        return Compared(order.platform, order.number, Month.of(order.day), order, booked, net, refund, reason, note, {what: rest})

    @staticmethod
    def only_in_autocount(key, booked):
        """AutoCount has the order, SiteGiant's report does not. One that nets to zero was cancelled."""
        zero = Fraction(0)
        reason = NOT_IN_REPORT if booked.of("IV") else CREDIT_ALONE
        if abs(booked.sales()) <= ROUNDING:
            reason = EQUAL
        return Compared(*key, Month.of(booked.first_day), None, booked, zero, zero, reason)

    def _returned_later(self, order, booked):
        """What the return list has and the report does not.

        Returns the cents with GST to take off, what is not final about it, and why it cannot be worked out.
        """
        sold = order.net_sale + order.refund
        if not order.returned or not (order.net_sale or order.refund):
            return 0, {}, ""
        kept = list(self._sold_lines(order, booked))
        if not kept and not order.refund_shown:
            return 0, {}, "the sale in the report is neither the invoice nor what a credit note leaves of it, so a return cannot be valued"
        shares = [share for lines in kept or [booked.of("IV")] if (share := _share(lines, order.returned)) is not None]
        if order.refund_shown:
            # The refund leaves out the rebate, so compare it with the sale without the rebate.
            missing = max(shares, default=0) * (sold - order.rebate) - order.refund
            if missing <= ROUNDING:
                return 0, {}, ""
            if order.platform == "Lazada":  # its report shows every refund in the end
                return 0, {MORE_ON_LIST: self._ex(missing)}, ""
            return 0, {}, "more items came back than the refund in the report covers, so a second refund may be missing"
        if not shares:
            return 0, {}, f"returned item {', '.join(sorted(order.returned))} is not on the invoice in that number, so its price is not known"
        if (max(shares) - min(shares)) * order.net_sale > ROUNDING:
            return 0, {}, "it is not clear which credit note is for a cancelled item, so the return cannot be valued"
        later = shares[0] * order.net_sale
        return later, {} if shares[0] == 1 else {ESTIMATE: self._ex(later)}, ""

    def _sold_lines(self, order, booked):
        """AutoCount's lines for what the report counts as sold, before any return.

        That is the invoice, or the invoice with the credit notes for items that were cancelled before delivery.
        The sale in the report tells which. Usually there is one answer; two credit notes of one amount give two.
        """
        sold = order.net_sale + order.refund
        sales = self._ex(sold), self._ex(sold - order.rebate)
        notes = booked.documents("CN")
        for n in range(len(notes) + 1):
            for cancelled in combinations(notes, n):
                lines = [line for line in booked.lines if line.doc_type == "IV" or line.doc_no in cancelled]
                total = sum(line.cents for line in lines if line.kind != "fee")
                if booked.of("IV") and any(abs(total - sale) <= ROUNDING for sale in sales):
                    yield lines

    def _reason(self, order, booked, net, later):
        nothing = not (order.net_sale or order.refund or later)
        if not booked.of("IV"):
            if booked.of("CN"):
                return CREDIT_ALONE, ""
            if abs(net) > ROUNDING:
                return NOT_INVOICED, ""
            if nothing and order.status.casefold() not in ENDED:
                return NOTHING_YET, f"SiteGiant status: {order.status}"
            return EQUAL, f"no invoice, but the platform paid {cash(order.payout)} with GST" if order.payout > 0 else ""
        difference = net - booked.sales()
        if abs(difference) <= ROUNDING:
            return EQUAL, ""
        if nothing:
            ended = order.status.casefold() in ENDED
            return (NOT_CREDITED if ended else NO_AMOUNTS), f"SiteGiant status: {order.status}"
        parts = {  # what AutoCount's sales may lack
            "refund": -self._ex(order.refund), "refund only on the return list": -self._ex(later), "rebate": self._ex(order.rebate)}
        lacks = self._lacks(difference, {name: cents for name, cents in parts.items() if cents})
        if lacks is None:
            invoice_only = net - booked.sales("IV")
            if booked.of("CN") and not order.refund and not later and min(abs(invoice_only), abs(invoice_only - parts["rebate"])) <= ROUNDING:
                return CREDIT_EARLY, "SiteGiant's figure drops once its report shows the return"
            return NO_REASON, "the difference is not a return, a rebate or rounding"
        note = "; ".join(f"{name} {cash(parts[name])}" for name in lacks)
        if lacks == ("rebate",):
            return REBATE, note
        line = booked.code_cents(self._refund_line_code)
        if not line:
            return RETURN_NOT_BOOKED, note
        if abs(line - sum(parts[name] for name in lacks if name != "rebate")) > ROUNDING:
            note += f"; the expense line is {cash(line)}"
        return RETURN_AS_EXPENSE, note

    @staticmethod
    def _lacks(difference, parts):
        """The parts that explain the difference: the closest fit, and the fewest parts when two fit equally."""
        choices = [()]
        for name in parts:
            choices += [(*chosen, name) for chosen in choices]
        off = lambda chosen: abs(difference - sum(parts[name] for name in chosen))  # noqa: E731
        fitting = [chosen for chosen in choices if chosen and off(chosen) <= ROUNDING]
        return min(fitting, key=lambda chosen: (off(chosen), len(chosen)), default=None)


def _share(lines, returned):
    """The returned items' part of the product value of the lines, or None when they are not on them in that number."""
    units, value = Counter(), Counter()
    for line in lines:
        if line.kind == "product":
            units[line.code] += abs(line.qty) if line.doc_type == "IV" else -abs(line.qty)
            value[line.code] += line.cents
    total = sum(value.values())
    if total <= 0 or any(n > units[item] for item, n in returned.items()):
        return None
    return sum(Fraction(value[item] * n, units[item]) for item, n in returned.items()) / total


def _join(*notes):
    return "; ".join(note for note in notes if note)


# ---------------------------------------------------------------------------------------------
# Months


@dataclass(frozen=True)
class Figure:
    """One channel's month, in cents without GST."""

    net_sales: int
    autocount: int

    @property
    def difference(self):
        return self.net_sales - self.autocount


class MonthlySales:
    """The month asked for and the earlier ones that can still change, against what was reported before."""

    def __init__(self, data, booked_orders, nothing_booked, comparer, month, reported, platforms):
        self.month, self.platforms, self._reported = month, platforms, reported
        wanted = [month]
        for _ in range(EARLIER_MONTHS):
            wanted.append(wanted[-1].before)
        in_files = {Month.of(order.day) for order in data.orders.values()}
        self.months = sorted((m for m in wanted if m in in_files), key=str)
        self.left_out = sorted((m for m in wanted if m not in in_files), key=str)
        self.not_used = sum(Month.of(order.day) not in wanted for order in data.orders.values())
        self._check_complete(data)
        self.compared = self._compare(data, booked_orders, nothing_booked, comparer)
        self.figures = {(m, p): self._figure(m, p) for m in self.months for p in platforms}

    def _check_complete(self, data):
        for month in self.left_out:
            if month == self.month or month in self._reported.months:
                raise ms.StatementError(f"no SiteGiant orders for {month}; add its payment reports")
        days, not_listed = defaultdict(set), defaultdict(list)
        for order in data.orders.values():
            key = (Month.of(order.day), order.platform)
            days[key].add(order.day)
            if order.refund_shown and not order.returned:
                not_listed[key].append(f"..{order.number[-4:]}")
        for month in self.months:
            for platform in self.platforms:
                covered = tuple((day, day) for day in days[(month, platform)])
                gaps = ms.Statement(platform, {}, month.last, covered=covered, quiet_days=QUIET_DAYS).missing_days(month.first, month.last)
                if gaps:
                    text = ", ".join(f"{a} to {b}" for a, b in gaps)
                    raise ms.StatementError(f"{platform}: the payment report has no order for {text}; export the whole month")
            lacks = not_listed[(month, "Shopee")]
            if lacks:  # then later refunds, which only the list can show, are missing too
                raise ms.StatementError(
                    f"the return list lacks {len(lacks)} Shopee refund{'' if len(lacks) == 1 else 's'} of {month} that the payment report has "
                    f"({', '.join(sorted(lacks))}); press Sync in SiteGiant's return list and export the whole month again")
        self.not_listed = {key: len(orders) for key, orders in not_listed.items()}

    def _compare(self, data, booked_orders, nothing_booked, comparer):
        compared = []
        for key in sorted(set(data.orders) | set(booked_orders)):
            order, booked = data.orders.get(key), booked_orders.get(key, nothing_booked)
            result = comparer.compare(order, booked) if order else comparer.only_in_autocount(key, booked)
            if result.month in self.months:
                compared.append(result)
        return compared

    def of(self, month, platform):
        return [c for c in self.compared if (c.month, c.platform) == (month, platform)]

    def _figure(self, month, platform):
        rows = self.of(month, platform)
        return Figure(whole(sum(c.net for c in rows)), sum(c.autocount for c in rows))

    @property
    def failing(self):
        return [c for c in self.compared if c.reason in FAILING]

    def reasons(self, month, platform):
        """{reason: (orders, cents)}. The cents add up to the difference; equal orders carry the rounding."""
        counts, sums = Counter(), Counter()
        for c in self.of(month, platform):
            counts[c.reason] += 1
            sums[c.reason] += c.difference
        cents = {reason: whole(sums[reason]) for reason in counts if reason != EQUAL}
        rounding = self.figures[(month, platform)].difference - sum(cents.values())
        if counts[EQUAL] or rounding:
            cents[EQUAL] = rounding
        return {reason: (counts[reason], cents[reason]) for reason in sorted(cents, key=lambda r: (r == EQUAL, cents[r], r))}

    def not_final(self, month, platform):
        """{what can still move: (orders, cents)}, in the order of NOT_FINAL."""
        found = {}
        for what in NOT_FINAL:
            cents = [c.not_final[what] for c in self.of(month, platform) if what in c.not_final]
            if cents:
                found[what] = (len(cents), whole(sum(cents)))
        return found

    def late_changes(self):
        """Orders whose net sale is not what the last run reported: (order's month, platform, number, before, now, what)."""
        changes = []
        for month in self.months:
            for platform in self.platforms:
                before = self._reported.orders(month, platform)
                if before is None:
                    continue
                now = {c.number: (whole(c.net), whole(c.refund)) for c in self.of(month, platform) if c.order}
                for number in sorted(set(before) | set(now)):
                    old, new = before.get(number), now.get(number)
                    if old is None or new is None or old[0] != new[0]:
                        changes.append((month, platform, number, old and old[0], new and new[0], _what_changed(old, new)))
        return changes

    def reported_before(self, month, platform):
        return self._reported.figure(month, platform)

    def to_report(self, files):
        """What the next run needs. Months this run did not read again are carried over. `files` are checksums."""
        months = dict(self._reported.months)
        for month in self.months:
            months[month] = {
                platform: {
                    "net_sales": self.figures[(month, platform)].net_sales, "autocount": self.figures[(month, platform)].autocount,
                    "orders": {c.number: [whole(c.net), whole(c.refund)] for c in self.of(month, platform) if c.order},
                } for platform in self.platforms}
        return Reported(months, files)


def _what_changed(old, new):
    if old is None:
        return "new in the report"
    if new is None:
        return "no longer in the report"
    if new[1] != old[1]:
        return "return added" if new[1] > old[1] else "return taken back or smaller"
    return "sale or rebate changed"


class Reported:
    """What earlier runs reported, so that a later change to a closed month shows. Cents without GST."""

    def __init__(self, months=None, files=()):
        self.months, self.files = months or {}, frozenset(files)  # files: the SHA-256 of each SiteGiant file that was read

    @classmethod
    def load(cls, text):
        try:
            raw = json.loads(text)
            if set(raw) != {"format", "months", "files"} or raw["format"] != REPORTED_FORMAT:
                raise ValueError
            if not all(re.fullmatch("[0-9a-f]{64}", checksum) for checksum in raw["files"]):
                raise ValueError
            months = {}
            for name, platforms in raw["months"].items():
                for entry in platforms.values():
                    if set(entry) != {"net_sales", "autocount", "orders"}:
                        raise ValueError
                    numbers = [entry["net_sales"], entry["autocount"], *(n for pair in entry["orders"].values() for n in pair)]
                    if not all(type(n) is int for n in numbers) or any(len(pair) != 2 for pair in entry["orders"].values()):
                        raise ValueError
                months[Month.parse(name)] = platforms
            return cls(months, raw["files"])
        except (AttributeError, KeyError, TypeError, ValueError, ms.StatementError):
            raise ms.StatementError(f"{REPORTED_FILE} of the last run cannot be read") from None

    def dump(self):
        months = {str(month): platforms for month, platforms in self.months.items()}
        return json.dumps({"format": REPORTED_FORMAT, "months": months, "files": sorted(self.files)}, indent=1, sort_keys=True) + "\n"

    def figure(self, month, platform):
        entry = self.months.get(month, {}).get(platform)
        return entry and Figure(entry["net_sales"], entry["autocount"])

    def orders(self, month, platform):
        entry = self.months.get(month, {}).get(platform)
        return entry and entry["orders"]


# ---------------------------------------------------------------------------------------------
# Tables


def whole(cents):
    """Round to whole cents, half away from zero, as AutoCount does."""
    cents = Fraction(cents)
    up = (abs(cents) * 2 + 1) // 2
    return int(-up if cents < 0 else up)


def cash(cents):
    """Cents as an amount with two decimals; empty when there is none."""
    return "" if cents is None else Decimal(whole(cents)).scaleb(-2)


MONTH_COLUMNS = (
    "Month", "Channel", "SiteGiant net sales ex GST", "AutoCount net sales ex GST", "Difference", "Reported last time",
    "Change since then", "Difference last time", "Orders", "Orders that differ", "Orders not final",
)
REASON_COLUMNS = ("Month", "Channel", "Reason", "Orders", "SiteGiant minus AutoCount ex GST")
ORDER_COLUMNS = (
    "Month", "Channel", "Order number", "Order date", "SiteGiant status", "Invoice", "Credit note", "Reason",
    "SiteGiant net sale ex GST", "AutoCount net sale ex GST", "Difference", "Returns ex GST", "Fees incl GST",
    "Affiliate commission incl GST", "Shipping incl GST", "Other charges incl GST", "Payout incl GST", "Note",
)
NOT_FINAL_COLUMNS = ("Month", "Channel", "What", "Net sales", "Orders", "Amount ex GST")
CHANGE_COLUMNS = ("Month", "Channel", "Order number", "Reported last time ex GST", "Now ex GST", "Change", "What changed")


def tables(sales):
    """{file name: rows with their header}. Same inputs, same rows: no clock and no file paths."""
    return {
        "monthly_sales.csv": _table(MONTH_COLUMNS, _month_rows(sales)),
        "why_different.csv": _table(REASON_COLUMNS, (
            (str(m), p, reason, orders, cash(cents))
            for m, p in sales.figures for reason, (orders, cents) in sales.reasons(m, p).items())),
        "not_final.csv": _table(NOT_FINAL_COLUMNS, (
            (str(m), p, what, NOT_FINAL[what], orders, cash(cents))
            for m, p in sales.figures for what, (orders, cents) in sales.not_final(m, p).items())),
        "sitegiant_orders.csv": _table(ORDER_COLUMNS, map(_order_row, sales.compared)),
        "late_changes.csv": _table(CHANGE_COLUMNS, (
            (str(m), p, number, cash(old), cash(new), cash((new or 0) - (old or 0)), what)
            for m, p, number, old, new, what in sales.late_changes())),
    }


def _table(header, rows):
    return [header, *([coerce_csv_cell(cell) for cell in row] for row in rows)]


def _month_rows(sales):
    for (month, platform), figure in sales.figures.items():
        rows, before = sales.of(month, platform), sales.reported_before(month, platform)
        yield (
            str(month), platform, cash(figure.net_sales), cash(figure.autocount), cash(figure.difference),
            cash(before.net_sales) if before else "not reported before", cash(figure.net_sales - before.net_sales) if before else "",
            cash(before.difference) if before else "", len(rows), sum(c.reason != EQUAL for c in rows),
            sum(bool(c.not_final) for c in rows))


def _order_row(c):
    o = c.order
    known = (c.net, c.refund, o.fees, o.affiliate, o.shipping, o.other, o.payout) if o else (None,) * 7
    return (
        str(c.month), c.platform, c.number, o.day if o else "", o.status if o else "", ", ".join(c.booked.documents("IV")),
        ", ".join(c.booked.documents("CN")), c.reason, cash(known[0]), cash(c.autocount), cash(c.difference),
        *map(cash, known[1:]), c.note)
