"""Monthly marketplace net sales from SiteGiant, compared with AutoCount order by order.

The rules only see `SalesData` (marketplace_sitegiant.py) and AutoCount's lines per order, never a file, so
the source can change without touching them. marketplace_match.py runs them. See docs/marketplace_returns.md.

- The order date decides the month, on both sides. A credit note counts in the month of its order.
- Net sale leaves out platform fees, affiliate commission and shipping. Figures are without GST.
- A month's figure is rounded once, from the exact sum. AutoCount rounds every line, so an order may differ
  by up to ROUNDING cents and still be equal.
- A return that the payment report does not show was taken back after the payout. It is taken off at the
  price on the AutoCount invoice, after the order's discounts, because the return list only shows what the
  buyer got back.

Every order that differs gets one named reason. Two of them fail the run, because then the figure itself may
be wrong: NO_REASON and NOT_IN_REPORT.
"""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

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
NOT_INVOICED = "no invoice in AutoCount"
CREDIT_ALONE = "credit note without an invoice"
NOT_IN_REPORT = "not in SiteGiant's report"
NO_REASON = "no reason found"
FAILING = (NO_REASON, NOT_IN_REPORT)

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
        later, problem = self._returned_later(order, booked)
        net, refund = self._ex(order.net_sale - later), self._ex(order.refund + later)
        reason, note = (NO_REASON, problem) if problem else self._reason(order, booked, net, later)
        return Compared(order.platform, order.number, Month.of(order.day), order, booked, net, refund, reason, note)

    @staticmethod
    def only_in_autocount(key, booked):
        """AutoCount has the order, SiteGiant's report does not. One that nets to zero was cancelled."""
        zero = Fraction(0)
        reason = NOT_IN_REPORT if booked.of("IV") else CREDIT_ALONE
        if abs(booked.sales()) <= ROUNDING:
            reason = EQUAL
        return Compared(*key, Month.of(booked.first_day), None, booked, zero, zero, reason)

    @staticmethod
    def _returned_later(order, booked):
        """What a return takes off that the payment report does not show: (cents with GST, why it cannot be worked out)."""
        nothing_sold = not (order.net_sale or order.refund)
        if not order.returned or nothing_sold or order.refund and order.platform == "Lazada":  # Lazada's report shows every refund
            return 0, ""
        units, value = booked.units("IV"), Counter()
        for line in booked.of("IV"):
            if line.kind == "product":
                value[line.code] += line.cents
        unknown = sorted(item for item, n in order.returned.items() if n > units[item])
        if unknown or not sum(value.values()):
            if order.refund:
                return 0, ""  # the report has the refund itself
            return 0, f"returned item {', '.join(unknown) or 'unknown'} is not on the invoice in that number, so its price is not known"
        share = sum(Fraction(value[item] * n, units[item]) for item, n in order.returned.items()) / sum(value.values())
        if not order.refund:
            return share * order.net_sale, ""
        if share * (order.net_sale + order.refund) > order.refund + ROUNDING:
            return 0, "more items came back than the refund in the report covers, so a second refund may be missing"
        return 0, ""

    def _reason(self, order, booked, net, later):
        nothing = not (order.net_sale or order.refund or later)
        if not booked.of("IV"):
            if booked.of("CN"):
                return CREDIT_ALONE, ""
            if abs(net) > ROUNDING:
                return NOT_INVOICED, ""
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
        days, refunds, returns = defaultdict(set), Counter(), Counter()
        for order in data.orders.values():
            key = (Month.of(order.day), order.platform)
            days[key].add(order.day)
            refunds[key] += bool(order.refund)
            returns[key] += bool(order.returned)
        for month in self.months:
            for platform in self.platforms:
                covered = tuple((day, day) for day in days[(month, platform)])
                gaps = ms.Statement(platform, {}, month.last, covered=covered, quiet_days=QUIET_DAYS).missing_days(month.first, month.last)
                if gaps:
                    text = ", ".join(f"{a} to {b}" for a, b in gaps)
                    raise ms.StatementError(f"{platform}: the payment report has no order for {text}; export the whole month")
            if refunds[(month, "Shopee")] and not returns[(month, "Shopee")]:
                raise ms.StatementError(f"the return list has no Shopee return for {month}, but the payment report has refunds; add that month's list")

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

    def to_report(self):
        """What the next run needs. Months this run did not read again are carried over."""
        months = dict(self._reported.months)
        for month in self.months:
            months[month] = {
                platform: {
                    "net_sales": self.figures[(month, platform)].net_sales, "autocount": self.figures[(month, platform)].autocount,
                    "orders": {c.number: [whole(c.net), whole(c.refund)] for c in self.of(month, platform) if c.order},
                } for platform in self.platforms}
        return Reported(months)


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

    def __init__(self, months=None):
        self.months = months or {}

    @classmethod
    def load(cls, text):
        try:
            raw = json.loads(text)
            if set(raw) != {"format", "months"} or raw["format"] != REPORTED_FORMAT:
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
            return cls(months)
        except (AttributeError, KeyError, TypeError, ValueError, ms.StatementError):
            raise ms.StatementError(f"{REPORTED_FILE} of the last run cannot be read") from None

    def dump(self):
        months = {str(month): platforms for month, platforms in self.months.items()}
        return json.dumps({"format": REPORTED_FORMAT, "months": months}, indent=1, sort_keys=True) + "\n"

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
    "Change since then", "Difference last time", "Orders", "Orders that differ",
)
REASON_COLUMNS = ("Month", "Channel", "Reason", "Orders", "SiteGiant minus AutoCount ex GST")
ORDER_COLUMNS = (
    "Month", "Channel", "Order number", "Order date", "SiteGiant status", "Invoice", "Credit note", "Reason",
    "SiteGiant net sale ex GST", "AutoCount net sale ex GST", "Difference", "Returns ex GST", "Fees incl GST",
    "Affiliate commission incl GST", "Shipping incl GST", "Other charges incl GST", "Payout incl GST", "Note",
)
CHANGE_COLUMNS = ("Month", "Channel", "Order number", "Reported last time ex GST", "Now ex GST", "Change", "What changed")


def tables(sales):
    """{file name: rows with their header}. Same inputs, same rows: no clock and no file paths."""
    return {
        "monthly_sales.csv": _table(MONTH_COLUMNS, _month_rows(sales)),
        "why_different.csv": _table(REASON_COLUMNS, (
            (str(m), p, reason, orders, cash(cents))
            for m, p in sales.figures for reason, (orders, cents) in sales.reasons(m, p).items())),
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
            cash(before.difference) if before else "", len(rows), sum(c.reason != EQUAL for c in rows))


def _order_row(c):
    o = c.order
    known = (c.net, c.refund, o.fees, o.affiliate, o.shipping, o.other, o.payout) if o else (None,) * 7
    return (
        str(c.month), c.platform, c.number, o.day if o else "", o.status if o else "", ", ".join(c.booked.documents("IV")),
        ", ".join(c.booked.documents("CN")), c.reason, cash(known[0]), cash(c.autocount), cash(c.difference),
        *map(cash, known[1:]), c.note)
