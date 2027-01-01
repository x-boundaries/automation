"""Monthly marketplace net sales from SiteGiant, compared with AutoCount order by order.

The rules only see `SalesData` (marketplace_sitegiant.py) and AutoCount's lines per order, never a file, so
the source can change without touching them. marketplace_match.py runs them. See docs/marketplace_returns.md.

- The order date decides the month, on both sides. A credit note counts in the month of its order.
- Net sale leaves out platform fees, affiliate commission and shipping. Figures are without GST.
- A month's figure is rounded once, from the exact sum. AutoCount rounds every line, so an order may differ
  by up to ROUNDING cents and still be equal.
- Lazada's payment report decides whether money went back, and how much. What only the return list has stays
  in net sales and is listed as not final. So is Lazada's own share of a refund until Lazada has taken it back.
- Shopee's payment report cannot decide that: it leaves out what was taken back after the payout. So an
  accepted return it does not show is taken off here. When all that was sold came back, that is the whole sale.
  For a part, the return list shows what the buyer got back. Shopee's own voucher and coins were never ours to
  lose, so they are added again in proportion. Without the coins it is an estimate: the price on the AutoCount
  invoice, after the order's discounts.
- A return that is not decided yet changes nothing, but the order is not final. The same goes for a closed one
  on Shopee, because SiteGiant does not show what Shopee took back for it.
- Shopee's own files (marketplace_shopee_files.py) are an extra check, never needed to close a month. What Shopee took
  back after the payout counts once: a return on the list is that same money. What SiteGiant does not show counts too,
  and does not hold its order (INT-AUT520-024). They also settle a closed return.
- An order that came back whole is not a sale. What Lazada's report still holds of it is taken out.
- Old orders settle by a rule, never by their amount (INT-AUT520-012): a finished Shopee order without amounts
  takes AutoCount's net sale, a share Lazada left with us stays, and a late affiliate commission is a fee.
- An amount in the report that nobody has explained keeps the order open, also beside a return.
- A wait counts only as far as the order's own payment report reaches, not a newer report of other orders.
- Amounts that can still move are listed per month (`Compared.not_final`), so that nobody takes them as exact.
- Every order, day and month is Provisional or Confirmed (`ConfirmRule`). Confirmed is kept: a later change is a
  line of its own beside the confirmed figure, never a new figure in its place.

Every order that differs gets one named reason. Two of them fail the run, because then the figure itself may
be wrong: NO_REASON and NOT_IN_REPORT.
"""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import combinations

import marketplace_finance_exports as fe
import marketplace_shopee_files as sf
import marketplace_statements as ms
from csv_safety import coerce_csv_cell
from marketplace_items import OrderMoney, dump_months, load_months
from marketplace_sitegiant import (
    FROM_AUTOCOUNT, HALF_SHOWN, HANDLING_FEE, IN_SHOPEES_FILES, LAZADA, NOT_IN_SITEGIANT, ON_LIST, OTHER, REPORT_COLUMNS, SHOPEE, SHOWN_AS_ADJUSTMENT,
    PaymentReport, ReportError, ReportRow, counts_as)

ROUNDING = 3  # cents without GST
QUIET_DAYS = 3  # each channel has orders almost every day; a longer silence means a part of the month is missing
EARLIER_MONTHS = 2

EQUAL = "equal"
RETURN_NOT_BOOKED = "return not booked"
RETURN_AS_EXPENSE = "return booked as an expense line, not taken off sales"
REBATE = "platform rebate not in AutoCount"
DISCOUNTS = "discounts missing on the AutoCount invoice"
CREDIT_EARLY = "credit note, return not in SiteGiant's report yet"
NOT_CREDITED = "cancelled or lost, invoice not credited"
NO_AMOUNTS = "no amounts in SiteGiant's report yet"
NOTHING_YET = "no amounts in SiteGiant's report and no invoice yet"
NOT_INVOICED = "no invoice in AutoCount"
CREDIT_ALONE = "credit note without an invoice"
NOT_IN_REPORT = "not in SiteGiant's report"
NO_REASON = "no reason found"
SHARE_KEPT = "Lazada never took back its share of a refund: it stays in net sales"
FAILING = (NO_REASON, NOT_IN_REPORT)

# What is not final yet, and where its amount is now. ESTIMATE, UNDECIDED, SECOND and CLOSED_RETURN are never the order's reason, and neither is TAKEN_BACK.
LEFT_OUT = "returned, not all taken back in SiteGiant's report yet: taken out of net sales"
STARTED = "return started in SiteGiant's report, sale not taken back yet: still in net sales"
MORE_ON_LIST = "more came back on the return list than SiteGiant's report shows: still in net sales"
ESTIMATE = "part of an order returned after the payout, valued by estimate: taken out of net sales"
SHARE = "Lazada has not taken back its share of a refund yet: still in net sales"
UNDECIDED = "return not decided yet: still in net sales"
SECOND = "several returns beside one refund, which may not be for all of them: still in net sales"
CLOSED_RETURN = "return closed on the list, which does not prove that Shopee took nothing back: still in net sales"
ADJUSTED = "unknown adjustment in SiteGiant's report, counted as a charge: still in net sales"
TAKEN_BACK = "Shopee's own files do not show clearly what it took back after the payout: still in net sales"
NOT_FINAL = {
    LEFT_OUT: "taken out", STARTED: "still in", MORE_ON_LIST: "still in", SHARE: "still in", ESTIMATE: "taken out", UNDECIDED: "still in",
    SECOND: "still in", CLOSED_RETURN: "still in", TAKEN_BACK: "still in", ADJUSTED: "still in", CREDIT_EARLY: "still in", NO_AMOUNTS: "not in it yet", NOTHING_YET: "not in it yet"}

# Why a rule that settles an old order could not be used on it.
NO_COINS = "the Shopee coins the buyer used are not known"
WITH_REBATE = "the order has a platform rebate too, and no rule is proven for that"
NO_FIT = "the buyer's refund does not fit what the buyer paid"
OLD_REPORT = "the payment report with this order was exported before the return time was over"  # exporting it again helps
NEWEST_LAZADA = "Lazada's reports do not reach the day its share is final: give its newest payment report too"  # exporting this one again does not
MAX_COMMISSION = 20  # percent. Half or all of what the buyer paid is a refund, not an affiliate commission

# What Shopee's own files showed of an order after its payout.
SAME_RETURN = "the return on SiteGiant's list: counted once"
ONLY_SHOPEE = "taken back by Shopee, not shown in SiteGiant: taken off net sales"
NOT_CLEAR = "not clear from Shopee's own files: still in net sales"
GAVE_BACK = "taken back and given back by Shopee: the sale stands"
NOT_TAKEN = "on SiteGiant's list, but Shopee took nothing back: taken off net sales"
KEPT_AT_MOST = 1000  # cents. Shopee takes back the sale less its fees, plus something for the parcel: less than half of this on every return looked at

# What a month waits for when no order of it is open: a payment report that an earlier run had read cannot show what changed since.
NEW_EXPORT = "a new export of SiteGiant's payment report"

ENDED = ("cancelled", "lost or damaged")
COMPLETED = "completed"
PAID = (COMPLETED, "returned")  # SiteGiant's order status once the platform has settled the order
PROVISIONAL, CONFIRMED = "Provisional", "Confirmed"
NET_SALES, CHANGED = "Net sales", "Changed after Confirmed"
REPORTED_FILE = "reported.json"
REPORTED_FORMAT = 2
NET_SALES_FILE = "marketplace_net_sales.json"
NET_SALES_SCHEMA = "xb.marketplace.net_sales"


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
    not_final: dict = field(default_factory=dict)  # one of NOT_FINAL -> cents that can still move, None when not known
    lacks: str = ""  # what is missing before a rule can settle it
    refund_not_listed: bool = False  # the report has a refund that no return on the list explains
    own_files: str = ""  # what Shopee's own files showed after the payout: one of SAME_RETURN to NOT_TAKEN
    where: str = ""  # where a return was found that the report does not show
    still_sold: Counter = field(default_factory=Counter)  # units that came back while the report still has their sale
    from_own_files: Fraction = Fraction(0)  # what the return they show took off, in cents without GST
    estimated: bool = False  # what they show fits no goods, so that part of the sale is an estimate
    confirmed: int = None  # cents this order was Confirmed at, in this run or an earlier one; None while it is Provisional
    still_open: str = ""  # what can still change it, also after it was Confirmed; never empty while it is Provisional

    @property
    def day(self):
        return self.order.day if self.order else self.booked.first_day

    @property
    def status(self):
        return PROVISIONAL if self.confirmed is None else CONFIRMED

    @property
    def autocount(self):
        return self.booked.sales()

    @property
    def difference(self):
        return self.net - self.autocount


@dataclass
class Returns:
    """What the return list adds to an order's report."""

    later: Fraction = Fraction(0)  # cents with GST to take off, because the report does not have them
    not_final: dict = field(default_factory=dict)
    problem: str = ""  # why it cannot be worked out
    lacks: str = ""  # why a part return is only an estimate
    note: str = ""
    refund_not_listed: bool = False
    own_files: str = ""  # see Compared
    closed_settled: bool = False  # Shopee took money back for the closed ones too
    where: str = ON_LIST  # where `later` was found
    estimated: bool = False  # see Compared
    not_refunded: tuple = None  # (given back, not decided): the units that the refund in the report is not for. None: all on the list


@dataclass(frozen=True)
class Refunded:
    """The goods a refund in Lazada's report was for, told by their price."""

    lines: list  # of AutoCount, for what was sold
    left: Fraction  # price of the goods that did not come back
    returned: Counter  # units the list calls given back that the refund does not have
    undecided: Counter  # the same for returns that are not decided
    more: bool  # it has goods that are not on the list, or fits no goods at all


class Comparer:
    """Gives one order its net sale and its reason. Holds settings only."""

    def __init__(self, gst_percent, refund_line_code, bundle_code):
        self._gst_percent, self._refund_line_code, self._bundle_code = Fraction(gst_percent), refund_line_code, bundle_code

    def ex_gst(self, cents):
        return Fraction(cents) * 100 / (100 + self._gst_percent)

    def compare(self, order, booked, rule):
        """`rule` is the ConfirmRule: it knows which times are over."""
        if self._never_loaded(order, booked) and rule.return_time_over(order):
            return Compared(order.platform, order.number, Month.of(order.day), order, booked, Fraction(booked.sales()), Fraction(0), FROM_AUTOCOUNT)
        released = order.payout + order.other  # what Shopee paid out, before anything it booked later
        order, named = self._named_by_shopee(order)
        order, commission, lacks = self._late_commission(order, rule)
        order, fitted = self._fit_refund(order, booked)
        returns = self._returns(order, booked)
        settled = rule.own_files_reach(order)
        if order.platform == SHOPEE and _has_amounts(order):
            self._own_files(order, booked, returns, released, settled)
            if order.maybe_twice:
                self._can_still_be_taken(order, returns, order.maybe_twice * order.net_sale / released if released > 0 else order.net_sale)
                returns.note = _join(returns.note, f"Shopee's files have a deduction of {cash(order.maybe_twice)} with GST on two days, and no file has both: counted once")
        later, not_final, problem = returns.later, returns.not_final, returns.problem
        share_kept = rule.lazada_is_done(order)
        if order.net_sale and (order.returned_whole and not (share_kept and _only_share_left(order)) or order.return_started and not not_final and not problem):
            result = self._half_shown(order, booked)
        else:
            net, refund = self.ex_gst(order.net_sale - later), self.ex_gst(order.refund + later)
            reason, note = (NO_REASON, problem) if problem else self._reason(order, booked, net, later, returns.where)
            not_final.update(self._still_to_come(order, booked, reason, returns))
            if ESTIMATE in not_final:
                note = _join(note, "the return is an estimate")
            elif later and later != order.net_sale and returns.where == ON_LIST:
                note = _join(note, "the return is worked out from the buyer's refund")
            if MORE_ON_LIST in not_final:
                note = _join(f"still in net sales {cash(not_final[MORE_ON_LIST])}", "" if reason == EQUAL else reason, note)
                reason = reason if reason in (*FAILING, NOT_INVOICED) else MORE_ON_LIST
            if SHARE in not_final and share_kept:
                note = _join(note, f"Lazada never took back {cash(not_final.pop(SHARE))} of what it paid, so it stays in net sales")
                reason = SHARE_KEPT if reason == SHARE else reason
            if SHARE in not_final:
                note = _join(note, f"Lazada still has to take back {cash(not_final[SHARE])} of what it paid")
            if UNDECIDED in not_final:
                note = _join(note, f"a return is not decided yet, still in net sales {cash(not_final[UNDECIDED])}")
            elif order.undecided and not _has_amounts(order):
                note = _join(note, "a return is not decided yet")
            if order.unknown_charge:
                what = "it may be the refund of this return" if self._may_be_refund(order, later) else "find out if it is a refund"
                note = _join(note, f"adjustment {cash(-order.unknown_charge)} with GST is not the return handling fee; {what}")
            if SECOND in not_final:
                note = _join(note, f"{len(order.given_back)} returns beside one refund; find out in Shopee if {cash(not_final[SECOND])} was refunded too")
            left = net - sum(cents for what, cents in not_final.items() if NOT_FINAL[what] == "still in")
            if order.closed and left > ROUNDING and not settled and not returns.closed_settled:
                not_final[CLOSED_RETURN] = left
                note = _join(note, f"a return is closed on the list; Shopee can have taken back up to {cash(left)} for it all the same")
            note = _join(note, named, commission, returns.note)
            if ADJUSTED in not_final and reason == EQUAL:
                reason = ADJUSTED
            result = Compared(order.platform, order.number, Month.of(order.day), order, booked, net, refund, reason, note, not_final, _join(returns.lacks, lacks))
        result.refund_not_listed, result.own_files = returns.refund_not_listed, returns.own_files
        result.where = HALF_SHOWN if LEFT_OUT in result.not_final else returns.where
        result.still_sold = self._still_sold(order, booked, returns, result.not_final)
        result.estimated = returns.estimated
        if returns.own_files:
            result.from_own_files = self.ex_gst(returns.later)
        result.note = _join(result.note, fitted, "this refund has no return on the return list" if result.refund_not_listed else "")
        return result

    @staticmethod
    def _still_sold(order, booked, returns, not_final):
        """The units that came back while their sale is still in the report. Of a return that is not decided, only what AutoCount credited."""
        credited = booked.units("CN")
        if STARTED in not_final:
            return order.returned | credited
        returned, undecided = returns.not_refunded or (order.returned, order.undecided)
        too_small = bool(returns.problem and returns.not_refunded)  # Shopee's refund does not cover all that came back
        return (returned if too_small or MORE_ON_LIST in not_final else Counter()) + (undecided & credited if too_small or UNDECIDED in not_final else Counter())

    def _never_loaded(self, order, booked):
        """A finished Shopee order whose amounts are all missing in the report, while nothing on either side hints at a return."""
        return (
            order.platform == SHOPEE and order.status.casefold() == COMPLETED and not order.listed and not _taken_back(order)
            and not any((order.net_sale, order.refund, order.rebate, order.voucher, order.fees, order.affiliate, order.shipping, order.other))
            and booked.sales() > ROUNDING and not booked.of("CN") and not booked.code_cents(self._refund_line_code))

    @staticmethod
    def _named_by_shopee(order):
        """(the order, its note) without an unknown adjustment, when it is exactly what Shopee's own files show line by line.

        A refund among those lines is looked at in _own_files, like any other one.
        """
        lines = order.after_payout
        if order.unknown_charge <= 0 or any(what == sf.UNKNOWN for what, _ in lines) or order.unknown_charge != -sum(cents for _, cents in lines):
            return order, ""
        commission = -sum(cents for what, cents in lines if what == sf.COMMISSION)
        note = f"Shopee's own files name the adjustment of {cash(-order.unknown_charge)} with GST: {', '.join(sorted({what for what, _ in lines}))}"
        return replace(order, affiliate=order.affiliate + commission, other=order.other - commission, unknown_charge=0,
                       refund_in_other=_taken_back(order) > 0), note

    def _late_commission(self, order, rule):
        """(the order, its note, what is missing) with an adjustment that is a late affiliate commission counted as one.

        Shopee charges a whole percent of what the buyer paid, plus GST. An order with a return, or with a commission
        already, keeps its adjustment as unknown.
        """
        charge = order.unknown_charge
        if (order.platform != SHOPEE or charge <= 0 or order.net_sale <= 0 or order.listed or order.affiliate
                or not rule.return_time_over(order)):
            return order, "", ""
        fees = {n: whole(_buyer_paid(order) * n * (100 + self._gst_percent) / 10000) for n in range(1, MAX_COMMISSION + 1)}
        if order.coins is None:  # they only make a commission smaller, so they cannot explain a larger charge
            return order, "", NO_COINS if charge <= fees[MAX_COMMISSION] else ""
        percent = next((n for n, fee in fees.items() if fee == charge), None)
        if percent is None:
            return order, "", ""
        note = f"adjustment {cash(-charge)} with GST is an affiliate commission booked late: {percent}% of what the buyer paid, plus GST"
        return replace(order, affiliate=charge, other=order.other - charge, unknown_charge=0), note, ""

    def _still_to_come(self, order, booked, reason, returns):
        """What is not final about an order apart from its returns."""
        found, charge = {}, order.unknown_charge
        if returns.later and charge > 0:
            if self._may_be_refund(order, returns.later):  # with the handling fee. That is taken out already
                charge = max(0, charge - returns.later + HANDLING_FEE)
            charge = min(charge, order.net_sale - returns.later)
        if charge:
            found[ADJUSTED] = self.ex_gst(charge)
        if not _has_amounts(order) and order.status.casefold() not in ENDED:
            found.update({NO_AMOUNTS: booked.sales()} if booked.of("IV") else {NOTHING_YET: None})
        if reason == CREDIT_EARLY:
            rest = -booked.sales("CN") - sum(returns.not_final.values())  # a return on the list is the same goods, so do not list them twice
            if rest > ROUNDING:
                found[CREDIT_EARLY] = rest
        return found

    @staticmethod
    def _may_be_refund(order, later):
        """Whether the unknown adjustment can be Shopee's refund of the return that is taken out: `later`, cents with GST.

        Shopee takes back our refund less at most the fees on that part of the sale. It mostly adds its handling fee, but
        not always. A smaller amount is something else.
        """
        if later <= 0:
            return False
        return order.unknown_charge >= _least_refund(order, later)

    def _fit_refund(self, order, booked):
        """Take off Shopee's refund what never was a part of the sale, so that refund and net sale make up the sale again.

        The report can show the refund before the seller voucher, and with the shipping the buyer had paid. Only
        what makes the sale equal to the invoice is taken off; otherwise the order stays as it is and finds no reason.
        """
        if not order.refund or order.voucher is None or any(self._sold_lines(order, booked)):
            return order, ""
        for lines in self._invoiced_lines(booked):
            invoiced = -sum(line.cents for line in lines if line.kind == "discount" and line.code != self._bundle_code)
            voucher = whole(invoiced * (100 + self._gst_percent) / 100) - order.voucher  # the part that went back with the goods
            for gone in (0, voucher) if voucher > 0 else (0,):
                for shipping in (0, order.unpaid_shipping):
                    fitted = replace(order, refund=order.refund - gone - shipping)
                    if fitted.refund > 0 and self._is_sale(lines, fitted):
                        return fitted, f"SiteGiant shows the refund before the seller voucher of {cash(self.ex_gst(gone))}" if gone else ""
        return order, ""

    def _half_shown(self, order, booked):
        """A return the report does not show in full. A credit note in AutoCount, or none yet, changes nothing here.

        An order that came back whole is not a sale, so the rest is taken out. Otherwise it stays in, and is named.
        """
        rest, sold = self.ex_gst(order.net_sale), self.ex_gst(order.net_sale + order.refund)
        what = LEFT_OUT if order.returned_whole else STARTED
        reason, booked_sales = what, booked.sales()
        if not booked.of("IV"):
            state = "no invoice in AutoCount"
            reason = CREDIT_ALONE if booked.of("CN") else what
        elif abs(booked_sales) <= ROUNDING:
            state = "credit note booked"
        elif any(abs(booked_sales - sale) <= ROUNDING for sale in (sold, sold - self.ex_gst(order.rebate))):
            state = "no credit note yet"
        else:
            reason, state = NO_REASON, "AutoCount holds neither the whole sale nor nothing"
        net, refund = (Fraction(0), sold) if order.returned_whole else (rest, self.ex_gst(order.refund))
        note = f"{'taken out of' if order.returned_whole else 'still in'} net sales {cash(rest)}; {state}"
        return Compared(order.platform, order.number, Month.of(order.day), order, booked, net, refund, reason, note, {what: rest})

    def money(self, c):
        """What the margin per item needs from the report (marketplace_items.py). None when the report has no amounts yet, or no such order."""
        order, loaded = c.order, c.reason != FROM_AUTOCOUNT
        if order is None or loaded and not _has_amounts(order) and order.status.casefold() not in ENDED:
            return None
        day = min((day for *_, day in order.back_lines), default=order.return_day or order.last_entry or order.day)
        net = self._with_gst(c)
        in_other = _refund_in_other(order, order.net_sale - net)
        returned, still_sold = _split_returned(order, c.still_sold, day)
        return OrderMoney(
            order.platform, order.number, str(order.day), loaded, order.net_sale, order.refund, net,
            order.commission, order.payment, order.programme, order.affiliate, order.shipping - order.return_shipping, order.return_shipping,
            order.other + order.fees - order.commission - order.payment - order.programme, in_other,
            self._price_sold(order, c.booked) if order.platform == SHOPEE else order.list_price, returned, still_sold, str(day), c.where)

    def _with_gst(self, c):
        return whole(c.net * (100 + self._gst_percent) / 100)

    def report_row(self, c):
        """The order as SiteGiant's payment report has it, beside its net sale and why that is another one."""
        order, net, why = c.order, self._with_gst(c), ""
        if net != order.net_sale:
            why = c.reason if c.reason == FROM_AUTOCOUNT else SHOWN_AS_ADJUSTMENT if _refund_in_other(order, order.net_sale - net) else c.where
        # `order.other` is without what the tool has named, but the line of the adjustment is still there.
        adjusted = sum(cents for column, cents in order.lines if counts_as(order.platform, column)[0] == OTHER)
        fee = f"adjustment {cash(HANDLING_FEE)} with GST is the return handling fee" if order.platform == SHOPEE and adjusted == HANDLING_FEE else ""
        return ReportRow(order.number, str(order.day), order.status, order.net_sale, net, why, _join(c.note, fee) if why or adjusted else "", dict(order.lines))

    def _price_sold(self, order, booked):
        """The price of what Shopee's report counts as sold, cents with GST. An item cancelled before delivery is not in it. 0 when nobody can tell."""
        return whole(max(map(_total, self._sold_lines(order, booked)), default=0) * (100 + self._gst_percent) / 100)

    def price_back(self, c):
        """What the goods that the list calls given back were sold for, cents with GST: no refund of them is larger.

        Units that the invoice does not have count as the dearest ones left on it.
        """
        price, missing, left = Fraction(0), 0, []
        goods = goods_of(c.booked.of("IV"))
        for item in {**goods, **c.order.returned}:
            units, value = goods.get(item, (0, 0))
            back = min(units, c.order.returned[item])
            each = Fraction(value, units) if units else 0
            price, missing = price + back * each, missing + c.order.returned[item] - back
            left += [each] * (units - back)
        price += sum(sorted(left, reverse=True)[:missing])
        return whole(price * (100 + self._gst_percent) / 100)

    @staticmethod
    def only_in_autocount(key, booked):
        """AutoCount has the order, SiteGiant's report does not. One that nets to zero was cancelled."""
        zero = Fraction(0)
        reason = NOT_IN_REPORT if booked.of("IV") else CREDIT_ALONE
        if abs(booked.sales()) <= ROUNDING:
            reason = EQUAL
        return Compared(*key, Month.of(booked.first_day), None, booked, zero, zero, reason)

    def _returns(self, order, booked):
        """What the return list has and the report does not."""
        if not _has_amounts(order):
            return Returns()
        listed = order.returned + order.undecided
        if order.platform == LAZADA and listed and not booked.of("IV"):
            return self._without_invoice(order)
        kept = list(self._sold_lines(order, booked)) if listed or order.refund_shown else []
        if order.platform == LAZADA and order.refund_shown:
            return self._after_refund(order, kept or [booked.of("IV")])
        found = self._given_back(order, booked, kept) if order.returned else Returns()
        if not found.problem and order.undecided:
            left = self.ex_gst(order.net_sale - found.later) - found.not_final.get(MORE_ON_LIST, 0)
            worth = self._undecided(order, kept or [booked.of("IV")], left)
            if worth:
                found.not_final[UNDECIDED] = worth
        return found

    def _without_invoice(self, order):
        """Lazada's report decides the net sale, but without an invoice no item has a price: all that is left can still move."""
        found = self._open_share(order)
        left = self.ex_gst(order.net_sale) - found.not_final.get(SHARE, 0)
        if left > ROUNDING and not (order.refund_shown and _one_unit(order)):
            found.not_final[MORE_ON_LIST if order.returned else UNDECIDED] = left
        return found

    def _open_share(self, order):
        share = min(self.ex_gst(order.share_left), self.ex_gst(order.net_sale))
        return Returns(not_final={SHARE: share} if share > ROUNDING else {}, refund_not_listed=order.refund_not_listed)

    def _after_refund(self, order, choices):
        """What is still open on a Lazada order after the refund in the report.

        The refund tells which goods it was for, so the other returns on the list are still to come. A single return
        under an item code the invoice does not have is taken as the refunded goods, when the refund is the price of
        as many units: Lazada refunds the items of one return at different times.
        """
        found = self._open_share(order)
        share = found.not_final.get(SHARE, Fraction(0))
        listed = order.returned + order.undecided
        known = [lines for lines in choices if _price(lines, listed) is not None]
        if not listed or not known and order.returns == 1 and (_one_unit(order) or self._is_all_of(order, listed, choices)):
            return found
        left = max(Fraction(0), self.ex_gst(order.net_sale) - share)
        refund = self._refunded(order, known or choices)
        worth = lambda units: _price(refund.lines, units) * left / refund.left if refund.left > 0 else Fraction(0)  # noqa: E731
        if _price(refund.lines, order.returned) is None:
            if left > ROUNDING:
                why = _no_price(order, [refund.lines])
                if order.returns == 1:  # a part of this return was refunded, and nobody knows which part is still to come
                    found.not_final[MORE_ON_LIST], found.note = left, why
                else:
                    found.problem = why
            return found
        found.refund_not_listed = bool(known) and refund.more
        found.not_refunded = refund.returned, refund.undecided
        returned = worth(refund.returned)
        undecided = worth(refund.undecided) if known else left - returned
        found.not_final.update({what: cents for what, cents in ((MORE_ON_LIST, returned), (UNDECIDED, undecided)) if cents > ROUNDING})
        return found

    def _is_all_of(self, order, listed, choices):
        """Whether the refund is the price of as many units as the list has, with every listed item the invoice knows."""
        back = self.ex_gst(order.items_back)
        for lines in choices:
            goods = goods_of(lines)
            fits = {(0, Fraction(0))}  # units and price
            for item, (units, value) in goods.items():
                least = min(listed[item], units)
                fits = {(n + more, price + Fraction(value * more, units)) for n, price in fits for more in range(least, units + 1)
                        if n + more <= listed.total() and price + Fraction(value * more, units) <= back + ROUNDING}
            if any(n == listed.total() and abs(price - back) <= ROUNDING for n, price in fits):
                return True
        return False

    def _refunded(self, order, choices):
        """Find the goods whose price is what Lazada took back.

        When several fit, the ones with the fewest units that are not on the list count, then the ones with the most
        units given back, then the closest price.
        """
        back, best = self.ex_gst(order.items_back), None
        for lines in choices:
            sums = {Fraction(0): ((0, 0), Counter())}  # price -> the best units with that price, and how they rank
            for item, (units, value) in goods_of(lines).items():
                grown = {}
                for price, (rank, chosen) in sums.items():
                    for n in range(units + 1):
                        total = price + Fraction(value * n, units)
                        if total > back + ROUNDING:
                            break
                        returned = min(n, order.returned[item])
                        undecided = min(n - returned, order.undecided[item])
                        ranked = (rank[0] + n - returned - undecided, rank[1] - returned)
                        if total not in grown or ranked < grown[total][0]:
                            grown[total] = ranked, chosen + Counter({item: n})
                sums = grown
            for price, (rank, chosen) in sums.items():
                if chosen and abs(price - back) <= ROUNDING and (best is None or (rank, abs(price - back)) < best[0]):
                    best = (rank, abs(price - back)), lines, chosen, price
        if best is None:
            return Refunded(choices[0], _total(choices[0]), order.returned, order.undecided, True)
        _, lines, chosen, price = best
        rest = chosen - order.returned
        return Refunded(lines, _total(lines) - price, order.returned - chosen, order.undecided - rest, bool(rest - order.undecided))

    def _given_back(self, order, booked, kept):
        """The returns the list calls given back, where the report has no refund yet or is Shopee's."""
        if not kept and not order.refund_shown:
            return Returns(problem="the sale in the report is neither the invoice nor what a credit note leaves of it, so a return cannot be valued")
        choices = kept or [booked.of("IV")]
        shares = _shares(choices, order.returned)
        if order.refund_shown:
            if not shares and order.returns > 1 and order.net_sale > ROUNDING:
                return Returns(problem=_no_price(order, choices))
            if self._not_refunded(order, max(shares, default=0)) <= ROUNDING:
                return self._second_return(order, choices)
            return Returns(problem="more items came back than the refund in the report covers, so a second refund may be missing",
                           not_refunded=(order.returned - self._covered(order, choices), order.undecided))
        if not shares:
            return Returns(problem=_no_price(order, choices))
        if (max(shares) - min(shares)) * order.net_sale > ROUNDING:
            return Returns(problem="it is not clear which credit note is for a cancelled item, so the return cannot be valued")
        value = shares[0] * order.net_sale
        if order.platform == LAZADA:  # its report decides, and it has no refund yet
            return Returns(not_final={MORE_ON_LIST: self.ex_gst(value)})
        return Returns(value) if shares[0] == 1 else self._part_return(order, value)

    def _covered(self, order, choices):
        """The units given back that Shopee's refund pays for in full: the ones that use up the most of it."""
        lines = max((lines for lines in choices if _share(lines, order.returned) is not None), key=lambda lines: _share(lines, order.returned))
        goods, total, sums = goods_of(lines), _total(lines), {Fraction(0): Counter()}  # price -> units with that price
        for item, back in order.returned.items():
            units, value = goods[item]
            sums = {more: chosen + Counter({item: n}) for price, chosen in sums.items() for n in range(back + 1)
                    if self._not_refunded(order, (more := price + Fraction(value * n, units)) / total) <= ROUNDING}
        return sums[max(sums)]

    def _own_files(self, order, booked, returns, released, settled):
        """Bring what Shopee took back after the payout into `returns`. `released` is what it had paid out, in cents with GST.

        Where Shopee's files show money taken back that SiteGiant does not show, they are right (INT-AUT520-024).
        `settled`: the files go past the return time of the order, so what they do not show did not happen.
        """
        lines = [(what, cents) for what, cents in order.after_payout if what in sf.OF_THE_SALE]
        taken = _taken_back(order)
        known = not any(what == sf.UNKNOWN for what, _ in lines)
        deductions = sum(cents < 0 for _, cents in lines)
        accepted = max(0, len(order.given_back) - bool(order.refund))  # one of them is the refund in the report
        listed = returns.later or order.net_sale  # what the returns that were given back can take off
        if returns.problem:  # the list has returns that nobody can value. Shopee's files can, when they show all of them
            if not known or taken <= 0 or deductions < accepted:
                return
        fits = [known and self._each_was_taken(order, booked, returns, lines, released, closed) for closed in ((), order.closed_units)]
        returns.closed_settled = fits[1]
        all_there = settled or fits[0]  # else the deduction for another return can still come
        if settled:
            returns.not_final.pop(SECOND, None)
        if not lines:
            returns.own_files = NOT_TAKEN if settled and returns.later else ""
            return
        if known and not taken and all_there:
            returns.later, returns.lacks, returns.own_files = Fraction(0), "", GAVE_BACK
            returns.not_final.pop(ESTIMATE, None)
            return
        on_list = returns.later * (order.net_sale - order.fees) / order.net_sale if returns.later else Fraction(0)  # our refund less the fees on it
        more = taken - on_list
        at_most = KEPT_AT_MOST if len(lines) <= len(order.given_back) else ROUNDING  # a small extra line is money of its own
        if returns.later and known and -ROUNDING <= more <= at_most:
            returns.own_files = SAME_RETURN
            return
        if known and more > 0 and not returns.lacks and (found := self._share_taken(order, booked, lines, taken, released)):
            share, certain = found
            returns.estimated = not certain
            returns.later, returns.problem = max(returns.later, share * order.net_sale), ""
            returns.own_files, returns.where = ONLY_SHOPEE, IN_SHOPEES_FILES
            if not certain and settled:  # no later file says more, so the amount itself is the answer (INT-AUT520-024)
                returns.note = "the return is an estimate: what Shopee took back fits no goods, so it counts as the same part of the sale"
            elif not certain:
                returns.not_final[ESTIMATE] = self.ex_gst(returns.later)
            if all_there:
                returns.not_final.pop(SECOND, None)
            if UNDECIDED in returns.not_final:
                left = self.ex_gst(order.net_sale - returns.later)
                returns.not_final[UNDECIDED] = min(returns.not_final[UNDECIDED], left)
                if left <= ROUNDING:
                    del returns.not_final[UNDECIDED]
            if not all_there and SECOND not in returns.not_final:
                self._can_still_be_taken(order, returns, listed)
            return
        left = self.ex_gst(order.net_sale - returns.later) - sum(returns.not_final.get(what, 0) for what in (SECOND, UNDECIDED))
        extra = abs(more) * order.net_sale / released if released > 0 else order.net_sale
        returns.not_final[TAKEN_BACK] = max(Fraction(0), min(left, self.ex_gst(extra)))
        returns.own_files = NOT_CLEAR

    def _can_still_be_taken(self, order, returns, cents):
        """Hold the order for `cents` with GST that Shopee can take back on top of what is out already, up to what is left of the sale."""
        left = self.ex_gst(order.net_sale - returns.later) - sum(returns.not_final.get(what, 0) for what in (SECOND, UNDECIDED, TAKEN_BACK))
        if left > ROUNDING:
            returns.not_final[TAKEN_BACK] = returns.not_final.get(TAKEN_BACK, 0) + min(left, self.ex_gst(cents))

    def _each_was_taken(self, order, booked, returns, lines, released, closed):
        """Whether every return that was given back, and each of `closed`, has deductions of its own that fit its goods.

        One of those given back can be the refund in the report. A return whose goods have no price fits nothing.
        """
        choices = list(self._sold_lines(order, booked)) or [booked.of("IV")]
        sale = order.net_sale + (order.refund - order.rebate if order.refund else 0)
        parts = [{share * sale / order.net_sale for share in _shares(choices, units)} if order.net_sale > 0 else set() for units in (*order.given_back, *closed)]
        if len(order.given_back) == 1 and returns.later and not order.refund:
            parts[0].add(returns.later / order.net_sale)  # what the buyer got back, which can be less than the goods
        paid = {sf.PART_REFUND: released, sf.REFUND: order.net_sale - order.fees}

        def fit(amounts, shares):
            kept = KEPT_AT_MOST if any(what == sf.REFUND for what, _ in amounts) else ROUNDING
            taken = -sum(cents for _, cents in amounts)
            return any(-ROUNDING <= taken - share * paid[what] <= kept for share in shares for what, _ in amounts)

        def each(parts, left, in_report):
            if not parts:
                return True
            for n in range(1, len(left) + 1):
                for chosen in combinations(range(len(left)), n):
                    if fit([left[i] for i in chosen], parts[0]) and each(parts[1:], [line for i, line in enumerate(left) if i not in chosen], in_report):
                        return True
            return in_report and len(parts) > len(closed) and each(parts[1:], left, False)
        return each(parts, [line for line in lines if line[1] < 0], bool(order.refund))

    def _share_taken(self, order, booked, lines, taken, released):
        """(the part of the sale that Shopee took back, whether that is certain), or None when it had paid nothing out.

        For a part quantity Shopee takes back the same part of what it had paid out, to the cent. Otherwise it takes the
        sale less its fees, and something for the parcel. That is told apart only when the rest is the price of some of
        the goods in one way. If not, the money itself is about the part.
        """
        paid = {what: released if what == sf.PART_REFUND else order.net_sale - order.fees for what, _ in lines}
        if min(paid.values()) <= 0:
            return None
        if any(cents > 0 for _, cents in lines):  # Shopee gave some of it back
            return min(Fraction(1), Fraction(taken) / max(paid.values())), False
        shares = {Fraction(1)}
        if not order.refund:  # else nobody knows which goods were left
            shares.update(share for choice in list(self._sold_lines(order, booked)) or [booked.of("IV")] for share in _unit_shares(choice))
        found, certain = Fraction(0), True
        for what, cents in lines:
            fits = [share for share in shares if -1 <= -cents - share * paid[what] <= KEPT_AT_MOST] if what == sf.REFUND else ()
            found += fits[0] if len(fits) == 1 else Fraction(-cents) / paid[what]
            certain = certain and (what == sf.PART_REFUND or len(fits) == 1 and not order.refund)
        return min(Fraction(1), found), certain

    def _part_return(self, order, estimate):
        """Our refund for a part return after the payout: the part of what the buyer paid that went back, of the whole sale."""
        paid = _buyer_paid(order)  # the coins come last, so that nobody looks them up when they cannot settle it
        lacks = WITH_REBATE if order.rebate else NO_FIT if not 0 < order.buyer_refund <= paid else NO_COINS if order.coins is None else ""
        if lacks:
            return Returns(estimate, {ESTIMATE: self.ex_gst(estimate)}, lacks=lacks)
        return Returns(Fraction(order.buyer_refund * order.net_sale, paid))

    def _second_return(self, order, choices):
        """Shopee's refund is often larger than the item's even share, so a small second return can hide behind it.

        The report does not say for which return the refund is. The largest is taken as refunded; the others may be missing.
        """
        if len(order.given_back) < 2 or order.net_sale <= ROUNDING:
            return Returns()
        shares = [max(_shares(choices, units)) for units in order.given_back]
        sale = order.net_sale + order.refund - order.rebate
        rest = min(self.ex_gst((sum(shares) - max(shares)) * sale), self.ex_gst(order.net_sale))
        return Returns(not_final={SECOND: rest})

    def _undecided(self, order, choices, left):
        """What can still go back for the returns that are not decided. `left` is the rest of the sale after the other returns.

        Without a price for them, all that is left can still move. Cents without GST.
        """
        if left <= ROUNDING:
            return 0
        if not _shares(choices, order.returned + order.undecided):
            return left
        sale = order.net_sale + order.refund - order.rebate if order.refund_shown else order.net_sale
        return min(left, self.ex_gst(max(_shares(choices, order.undecided)) * sale))

    @staticmethod
    def _not_refunded(order, share):
        """That share of the sale less the refund in Shopee's report. The refund leaves out the rebate, so the sale does too."""
        return share * (order.net_sale + order.refund - order.rebate) - order.refund

    def _is_sale(self, lines, order):
        """Whether AutoCount's lines are what the report counts as sold, with or without the rebate."""
        sold = order.net_sale + order.refund
        total = sum(line.cents for line in lines if line.kind != "fee")
        return any(abs(total - self.ex_gst(sale)) <= ROUNDING for sale in (sold, sold - order.rebate))

    @staticmethod
    def _invoiced_lines(booked):
        """The invoice, and the invoice with each choice of credit notes: those can be for items cancelled before delivery."""
        if not booked.of("IV"):
            return
        notes = booked.documents("CN")
        for n in range(len(notes) + 1):
            for cancelled in combinations(notes, n):
                yield [line for line in booked.lines if line.doc_type == "IV" or line.doc_no in cancelled]

    def _sold_lines(self, order, booked):
        """AutoCount's lines for what the report counts as sold, before any return.

        The sale in the report tells which. Usually there is one answer; two credit notes of one amount give two.
        """
        return (lines for lines in self._invoiced_lines(booked) if self._is_sale(lines, order))

    def _reason(self, order, booked, net, later, where=ON_LIST):
        nothing = not _has_amounts(order)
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
            "refund": -self.ex_gst(order.refund), where: -self.ex_gst(later), "rebate": self.ex_gst(order.rebate)}
        if not any(line.kind == "discount" for line in booked.of("IV")):
            parts["discounts"] = -self.ex_gst(order.discounts)
        lacks = self._lacks(difference, {name: cents for name, cents in parts.items() if cents})
        if lacks is None and booked.of("CN"):  # AutoCount credits Lazada's part with the goods, and Lazada takes it back later
            share = self.ex_gst(order.share_left - order.rebate_left)
            ahead = {name: cents for name, cents in (("Lazada's open share", share), ("rebate", parts["rebate"])) if cents > ROUNDING}
            ahead = self._lacks(difference, ahead) or ()
            if "Lazada's open share" in ahead:
                return SHARE, "the credit note has it already" + ("; rebate " + str(cash(parts["rebate"])) if "rebate" in ahead else "")
        if lacks is None:
            invoice_only = net - booked.sales("IV")
            if booked.of("CN") and not order.refund and not later and min(abs(invoice_only), abs(invoice_only - parts["rebate"])) <= ROUNDING:
                return CREDIT_EARLY, "SiteGiant's figure drops once its report shows the return"
            return NO_REASON, "the difference is not a return, a rebate or rounding"
        note = "; ".join(f"{name} {cash(parts[name])}" for name in lacks)
        if lacks == ("rebate",):
            return REBATE, note
        if not {"refund", where} & set(lacks):
            return DISCOUNTS, note
        line = booked.code_cents(self._refund_line_code)
        if not line:
            return RETURN_NOT_BOOKED, note
        if abs(line - sum(parts[name] for name in lacks if name in ("refund", where))) > ROUNDING:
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


def _has_amounts(order):
    return bool(order.net_sale or order.refund)


def _taken_back(order):
    """What Shopee's own files show that it took back of the sale after the payout, less what it gave back. Cents with GST."""
    return -sum(cents for what, cents in order.after_payout if what in sf.OF_THE_SALE)


def _least_refund(order, later):
    """The least that Shopee takes back for a return of `later`, in cents with GST: it keeps no more than the fees on that part of the sale."""
    return int((order.net_sale - order.fees - order.affiliate) * Fraction(later) / order.net_sale)


def _refund_in_other(order, later):
    """Whether SiteGiant has the refund of `later`, cents with GST, as an adjustment. Not every one has the handling fee with it, so it does not have to be there."""
    return later > 0 and (order.refund_in_other or 0 < order.unknown_charge >= _least_refund(order, later))


def _split_returned(order, still_sold, day):
    """The returns that were given back as (item, units, day), first the ones whose sale is out, then the ones in `still_sold`, newest first."""
    left, out, still = Counter(still_sold), [], []
    for item, units, back in reversed(order.back_lines):
        kept = min(units, left[item])
        left[item] -= kept
        if kept:
            still.append((item, kept, str(back)))
        if units > kept:
            out.insert(0, (item, units - kept, str(back)))
    return tuple(out), (*still, *((item, units, str(day)) for item, units in left.items() if units))


def _only_share_left(order):
    """Whether all that is left of a Lazada sale is what Lazada paid towards it."""
    return bool(order.share_left) and abs(order.net_sale - order.share_left) <= ROUNDING


def _buyer_paid(order):
    """What the buyer paid for the goods: Shopee's own voucher and coins are not in it. The most it can be when the coins are not known."""
    return order.net_sale - order.rebate - order.platform_voucher - (order.coins or 0)


def _one_unit(order):
    return order.returned.total() + order.undecided.total() == 1


def _shares(choices, returned):
    return [share for lines in choices if (share := _share(lines, returned)) is not None]


def goods_of(lines):
    """{item: (units, price of all of them)}, less what credit notes in the lines took off."""
    units, value = Counter(), Counter()
    for line in lines:
        if line.kind == "product":
            units[line.code] += abs(line.qty) if line.doc_type == "IV" else -abs(line.qty)
            value[line.code] += line.cents
    return {item: (n, value[item]) for item, n in units.items() if n > 0}


def _unit_shares(lines):
    """Every part of the product value that some of the units, but not all, can make."""
    total, sums = _total(lines), {Fraction(0)}
    for units, value in goods_of(lines).values():
        sums = {price + Fraction(value * n, units) for price in sums for n in range(units + 1)}
    return sorted(price / total for price in sums if 0 < price < total) if total > 0 else []


def _total(lines):
    return sum(line.cents for line in lines if line.kind == "product")


def _price(lines, returned):
    """The price of the returned items before the order's discounts, or None when they are not on the lines in that number."""
    goods = goods_of(lines)
    if any(n > goods.get(item, (0, 0))[0] for item, n in returned.items()):
        return None
    return sum((Fraction(goods[item][1] * n, goods[item][0]) for item, n in returned.items() if n), Fraction(0))


def _share(lines, returned):
    """The returned items' part of the product value of the lines, or None when they are not on them in that number."""
    price, total = _price(lines, returned), _total(lines)
    return None if price is None or total <= 0 else price / total


def _no_price(order, choices):
    unknown = [item for item, n in sorted(order.returned.items()) if all(_price(lines, {item: n}) is None for lines in choices)]
    return f"returned item {', '.join(unknown or sorted(order.returned))} is not on the invoice in that number, so its price is not known"


def _join(*notes):
    return "; ".join(note for note in notes if note)


# ---------------------------------------------------------------------------------------------
# Months


@dataclass(frozen=True)
class ConfirmRule:
    """When the figure of an order cannot be expected to change any more (owner decision INT-AUT520-007)."""

    return_days: int  # the usual return time: days from the order to the start of a return
    newest_returns: dict  # platform -> how far the return list goes for it. A platform without a return is not there
    read_on: date  # the day AutoCount was read
    old_files: bool = False  # a payment report of an earlier run was given again, so it cannot show what changed since
    newest_entry: date = None  # how far Lazada's payment report goes
    shopee_files: sf.ShopeeFiles = field(default_factory=sf.ShopeeFiles)

    def return_time_over(self, order):
        """Whether a return of the order would be on the list by now, and what came of it in the order's own payment report."""
        return self._on_the_list(order) and self._passed(order.day, order.exported)

    def own_files_reach(self, order):
        """Whether Shopee's own files would show by now what it took back for the order."""
        return order.platform == SHOPEE and self.own_files_cover(order.day)

    def own_files_cover(self, day):
        """The same for an order of that day."""
        files = self.shopee_files
        return files.first is not None and files.first <= day and self._passed(day, files.last)

    def lazada_is_done(self, order):
        """Whether Lazada has booked nothing for the order for longer than the return time: then it takes nothing back any more."""
        return (order.platform == LAZADA and order.last_entry is not None
                and self._passed(order.last_entry, self.newest_entry) and self._passed(order.last_entry, order.exported))

    def _on_the_list(self, order):
        return self._passed(order.day, self.newest_returns.get(order.platform))

    def _passed(self, day, seen_to):
        """More than the return time, counted to the day the files reach on both sides."""
        return seen_to is not None and (min(seen_to, self.read_on) - day).days > self.return_days

    def open_points(self, c):
        """Everything that can still change the order, or nothing."""
        why = [c.reason] if c.reason in FAILING else []
        if c.order and c.reason != FROM_AUTOCOUNT and not self._is_paid(c.order):
            why.append("not paid out yet")
        why += [what for what in NOT_FINAL if what in c.not_final]
        why += [c.lacks] if c.lacks else []
        if not self._on_the_list(c):
            why.append(f"a return is still usual until {c.day + timedelta(days=self.return_days)}")
        elif c.order and not self.return_time_over(c.order):
            why.append(OLD_REPORT)
        why += [report for report in self._reports_to_give(c) if report not in why]
        return _join(*why)

    def _reports_to_give(self, c):
        """The reports that a share of Lazada waits for, once its time is over by the calendar."""
        order = c.order
        waits = SHARE in c.not_final or LEFT_OUT in c.not_final and order.returned_whole and _only_share_left(order)
        if not waits or order.last_entry is None or not self._passed(order.last_entry, self.read_on):
            return []
        return [report for report, seen_to in ((OLD_REPORT, order.exported), (NEWEST_LAZADA, self.newest_entry))
                if not self._passed(order.last_entry, seen_to)]

    @staticmethod
    def _is_paid(order):
        """A cancelled or lost order has nothing to pay out."""
        status = order.status.casefold()
        return status in PAID and _has_amounts(order) or status in ENDED and not order.net_sale


@dataclass(frozen=True)
class Marked:
    """A figure in cents without GST as it is now, and as it was Confirmed."""

    now: int
    confirmed: int = None

    @property
    def status(self):
        return PROVISIONAL if self.confirmed is None else CONFIRMED

    @property
    def shown(self):
        return self.now if self.confirmed is None else self.confirmed

    @property
    def changed(self):
        return self.now - self.shown

    def lines(self):
        """(line, cents): the figure, and what changed after it was Confirmed as a line of its own."""
        return [(NET_SALES, self.shown), *([(CHANGED, self.changed)] if self.changed else [])]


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

    def __init__(self, data, booked_orders, nothing_booked, comparer, month, reported, platforms, rule, order_export=None):
        """`order_export`: what marketplace_finance_exports.read_order_exports gave, when there is any."""
        self.month, self.platforms, self._reported, self._rule = month, platforms, reported, rule
        wanted = [month]
        for _ in range(EARLIER_MONTHS):
            wanted.append(wanted[-1].before)
        in_files = {Month.of(order.day) for order in data.orders.values()}
        self.months = sorted((m for m in wanted if m in in_files), key=str)
        self.left_out = sorted((m for m in wanted if m not in in_files), key=str)
        self.not_used = sum(Month.of(order.day) not in wanted for order in data.orders.values())
        self._check_complete(data)
        self.repeated = sorted(key for key in data.repeated if Month.of(data.orders[key].day) in self.months)
        self.compared = self._compare(data, booked_orders, nothing_booked, comparer)
        self.not_listed = self._refunds_not_listed()
        self._money = {(m, p): [money for c in self.of(m, p) if (money := comparer.money(c))] for m in self.months for p in platforms}
        self._goods_back = {(m, p): {c.number: comparer.price_back(c) for c in self.of(m, p) if c.order and c.order.returned} for m in self.months for p in platforms}
        self._report_rows = {(m, p): [comparer.report_row(c) for c in self.of(m, p) if c.order] for m in self.months for p in platforms}
        self._repeated = data.repeated
        self.figures = {(m, p): self._figure(m, p) for m in self.months for p in platforms}
        self._accepted, self._closed = data.accepted, data.closed
        self._returns_listed = {key: len(returns) for key, returns in (data.listed or {}).items()}
        self._coins = {order.number: order.typed_coins for order in data.orders.values() if order.typed_coins is not None}
        self.exports_not_used = []  # (month, platform, the days it lacks) of an order export beside a whole one of an earlier run
        self.exports_not_kept = []  # (month, platform) of an order export for a month that no run with this tool ever read
        self._finance_files = self._files_of_finance(data, order_export or {})
        self._confirm()
        self.entries = {(m, p): self._entry(m, p) for m in self.months for p in platforms}

    def _confirm(self):
        """Mark every order. What was Confirmed in an earlier run stays so, at the amount it had then.

        An order that turns up in a day or month that was Confirmed was not in that figure, so it counts there as 0.
        What is open now is kept beside the mark: it holds back a day or month that is not Confirmed yet.
        """
        for c in self.compared:
            if self._reported.day_confirmed(c.month, c.platform, str(c.day)) is not None:
                c.confirmed = 0
            kept = (self._reported.orders(c.month, c.platform) or {}).get(c.number)
            if kept and kept["confirmed"] is not None:
                c.confirmed = kept["confirmed"]
            c.still_open = self._rule.open_points(c)
            if c.confirmed is None:
                if self._rule.old_files and not c.still_open:
                    c.still_open = "a payment report of an earlier run was given again"
                c.confirmed = None if c.still_open else whole(c.net)

    def is_over(self, month):
        """AutoCount was read after the month ended. A month that still runs has only a part of its sales."""
        return self._rule.read_on > month.last

    def waits_for(self, month, entry):
        """What a Provisional month without an open order waits for, or nothing while it still runs. Also for a month of an earlier run:
        its orders were settled, so only old files can have kept it from being Confirmed (see _mark)."""
        return NEW_EXPORT if entry["confirmed"] is None and not entry["open"] and self.is_over(month) else ""

    def _entry(self, month, platform):
        """What is kept of one channel's month: see Reported."""
        rows, before = self.of(month, platform), self._reported.entry(month, platform) or {"confirmed": None, "days": {}, "orders": {}}
        by_day = defaultdict(list)
        for c in rows:
            by_day[str(c.day)].append(c)
        days = {}
        for day in sorted({*by_day, *(day for day, (_, confirmed) in before["days"].items() if confirmed is not None)}):
            days[day] = self._mark(by_day[day], self._reported.day_confirmed(month, platform, day))
        orders = {c.number: {"day": str(c.day), "net": whole(c.net) if c.order else None, "refund": whole(c.refund), "confirmed": c.confirmed,
                             "why": c.still_open, "returns": self._accepted.get((platform, c.number), 0)} for c in rows}
        for number, kept in before["orders"].items():  # a Confirmed order that is gone is still a change to show
            if number not in orders and kept["confirmed"] is not None:
                orders[number] = {**kept, "net": None, "refund": 0, "why": ""}
        figure = self.figures[(month, platform)]
        confirmed = before["confirmed"]
        if confirmed is None and self.is_over(month):
            confirmed = self._mark(rows, None)[1]
        return {
            "net_sales": figure.net_sales, "autocount": figure.autocount, "confirmed": confirmed, "count": len(orders),
            "open": sum(bool(o["why"]) for o in orders.values()), "no_reason": sum(c.reason in FAILING for c in rows),
            "days": days, "orders": orders}

    def _mark(self, rows, confirmed):
        """[cents now, cents as Confirmed or None] of a day or month.

        It becomes Confirmed once nothing in it is open: an order that was Confirmed can have a new return on its way.
        """
        now = whole(sum(c.net for c in rows))
        settled = rows and not self._rule.old_files and not any(c.still_open for c in rows)
        return [now, now if confirmed is None and settled else confirmed]

    def _check_complete(self, data):
        for month in self.left_out:
            if month == self.month or month in self._reported.months:
                raise ms.StatementError(f"no SiteGiant orders for {month}; add its payment reports")
        days, not_listed, refused = defaultdict(set), defaultdict(list), defaultdict(list)  # the last two of Shopee
        for order in data.orders.values():
            month = Month.of(order.day)
            days[(month, order.platform)].add(order.day)
            if order.platform == SHOPEE and order.refund_not_listed:
                (refused if order.refused else not_listed)[month].append(f"..{order.number[-4:]}")
        for month in self.months:
            for platform in self.platforms:
                covered = tuple((day, day) for day in days[(month, platform)])
                last = min(month.last, self._rule.read_on)
                gaps = ms.missing_days(covered, month.first, last, QUIET_DAYS)
                if gaps:
                    text = ", ".join(f"{a} to {b}" for a, b in gaps)
                    raise ms.StatementError(f"{platform}: the payment report has no order for {text}; export the whole month")
            lacks = not_listed[month]
            if lacks:  # then later refunds, which only the list can show, are missing too
                raise ms.StatementError(
                    f"the return list lacks {len(lacks)} Shopee refund{'' if len(lacks) == 1 else 's'} of {month} that the payment report has "
                    f"({', '.join(sorted(lacks))}); press Sync in SiteGiant's return list and export the whole list again")
            if refused[month]:  # a new export has the same status, so a person must look
                raise ms.StatementError(
                    f"the payment report has a refund in {month} for a Shopee order whose return is closed or cancelled on the return list "
                    f"({', '.join(sorted(refused[month]))}); look at the order in Shopee: was money given back, and for which return? "
                    "Exporting the list again does not help")

    def _refunds_not_listed(self):
        """{(month, platform): the orders with a refund that no return on the list explains}"""
        found = defaultdict(list)
        for c in self.compared:
            if c.refund_not_listed:
                found[(c.month, c.platform)].append(f"..{c.number[-4:]}")
        return {key: sorted(orders) for key, orders in found.items()}

    def _compare(self, data, booked_orders, nothing_booked, comparer):
        compared = []
        for key in sorted(set(data.orders) | set(booked_orders)):
            order, booked = data.orders.get(key), booked_orders.get(key, nothing_booked)
            result = comparer.compare(order, booked, self._rule) if order else comparer.only_in_autocount(key, booked)
            if key in data.repeated:
                result.note = _join(result.note, "twice in one payment file, counted once")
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
        """{what can still move: (orders, cents)}, in the order of NOT_FINAL. No cents when none of them is known."""
        found = {}
        for what in NOT_FINAL:
            cents = [c.not_final[what] for c in self.of(month, platform) if what in c.not_final]
            if cents:
                known = [amount for amount in cents if amount is not None]
                found[what] = (len(cents), whole(sum(known)) if known else None)
        return found

    def late_changes(self):
        """Orders whose net sale is not what the last run reported: (order's month, platform, number, before, now, what)."""
        changes = []
        for month in self.months:
            for platform in self.platforms:
                before = self._reported.orders(month, platform)
                if before is None:
                    continue
                before = {number: (o["net"], o["refund"]) for number, o in before.items() if o["net"] is not None}
                now = {c.number: (whole(c.net), whole(c.refund)) for c in self.of(month, platform) if c.order}
                for number in sorted(set(before) | set(now)):
                    old, new = before.get(number), now.get(number)
                    if old is None or new is None or old[0] != new[0]:
                        changes.append((month, platform, number, old and old[0], new and new[0], _what_changed(old, new)))
        return changes

    @property
    def rule(self):
        return self._rule

    def status(self, month, platform):
        return Marked(0, self.entries[(month, platform)]["confirmed"]).status

    def late_returns(self):
        """{(month, platform): orders} with more returns given back on the list than when their month was last read.

        Only months this run does not read again: their figures cannot show the return.
        """
        return self._orders_not_read(lambda key, order: self._accepted.get(key, 0) > order["returns"])

    def returns_taken_back(self):
        """{(month, platform): orders} with fewer returns given back on the list than when their month was last read, so their sale stands again.

        Only orders with nothing open: of the others `left_open` asks for a new run already. And only when every return is still
        on the list: one that is not there at all shows that the list is not whole, and a new run with it would bring the sale back wrongly.
        """
        return self._orders_not_read(lambda key, order: order["net"] is not None and not order["why"]
                                     and self._accepted.get(key, 0) < order["returns"] <= self._returns_listed.get(key, 0))

    def _orders_not_read(self, asked):
        """{(month, platform): how many orders `asked` is true for} of the months reported before that this run does not read again."""
        found = Counter()
        for month, platforms in self._reported.months.items():
            for platform, entry in platforms.items() if month not in self.months else ():
                found[(month, platform)] += sum(asked((platform, number), order) for number, order in entry["orders"].items())
        return {key: found[key] for key in sorted(found, key=str) if found[key]}

    def late_deductions(self):
        """{month: orders} for which Shopee's own files show another sum taken back than when their month was last read.

        Only months this run does not read again: their figures cannot show it.
        """
        files, found = self._rule.shopee_files, Counter()
        for month, platforms in self._reported.months.items():
            for number in platforms.get(SHOPEE, {"orders": ()})["orders"] if month not in self.months else ():
                found[month] += files.can_have_taken_back(number) != files.counted.get(number, 0)
        return {month: found[month] for month in sorted(found, key=str) if found[month]}

    def shopee_check(self, month, platform):
        """One sentence: whether the month was also checked against Shopee's own files, and up to which day."""
        return self._rule.shopee_files.says(month.first) if platform == SHOPEE else ""

    def own_files(self):
        """(order, what Shopee's own files showed) of every order they said something about, in the months of this run."""
        differ = self._rule.shopee_files.differences
        for c in self.compared:
            if c.own_files:
                yield c, c.own_files
            if c.platform == SHOPEE and c.number in differ:
                income, balance = differ[c.number]
                yield c, "Shopee's two files differ: " + (
                    f"{cash(income)} in the income file, {cash(balance)} in the balance report" if income != balance else "the same total, but not the same lines")

    def _files_to_keep(self):
        """Shopee's own files as the next run needs them, with what they took back of the orders this run read."""
        files = self._rule.shopee_files
        read = {c.number: files.can_have_taken_back(c.number) for c in self.compared if c.platform == SHOPEE}
        counted = {number: cents for number, cents in {**files.counted, **read}.items() if cents}
        return replace(files, counted=counted)

    def still_open(self, month, platform):
        """{reason: orders}. An order can have several."""
        return _reasons(c.still_open for c in self.of(month, platform))

    def left_open(self):
        """{(month, platform): (open orders, {reason: orders}, whether a new run can settle any)} of the months before the
        ones this run reads.

        No later run reads such a month by itself, so nothing would settle its orders.
        """
        return {(month, platform): (entry["open"], _reasons(o["why"] for o in entry["orders"].values()),
                                    any(self._new_run_helps(platform, number, o) for number, o in entry["orders"].items()))
                for month, platforms in sorted(self._reported.months.items(), key=lambda pair: str(pair[0])) if month.first < self.months[0].first
                for platform, entry in platforms.items() if entry["open"]}

    def months_to_run_again(self):
        """The months before the ones this run reads that a new run can settle, oldest first: what the CHECK lines name."""
        months = {month for month, _ in (*self.late_returns(), *self.returns_taken_back())} | set(self.late_deductions())
        return sorted(months | {month for (month, _), (_, _, can_settle) in self.left_open().items() if can_settle}, key=str)

    def _new_run_helps(self, platform, number, reported):
        """Whether a new run can settle an order of an earlier run. A closed return stays open in it until Shopee's own files
        go past its return time, and so does a deduction of theirs that fits no goods. But not when the list has changed since: no longer closed, or a return beside it that is new or was taken back.
        """
        key, why = (platform, number), set(filter(None, reported["why"].split("; ")))
        same_list = self._accepted.get(key, 0) == reported["returns"] and (CLOSED_RETURN not in why or key in self._closed)
        waits = why <= {CLOSED_RETURN, ESTIMATE} and same_list and not self._rule.own_files_cover(date.fromisoformat(reported["day"]))
        return bool(why) and not waits

    def changed_after_confirmed(self, month, platform):
        """Orders whose net sale is no longer what it was Confirmed at."""
        return sum(o["confirmed"] is not None and o["confirmed"] != (o["net"] or 0) for o in self.entries[(month, platform)]["orders"].values())

    def moved_after_confirmed(self, month, platform):
        """(whether the month moved, how many of its days did) after they were Confirmed.

        They can move without an order that did: one that came back before its month was Confirmed, and was sold after all.
        """
        entry = self.entries[(month, platform)]
        return bool(Marked(entry["net_sales"], entry["confirmed"]).changed), sum(bool(Marked(*day).changed) for day in entry["days"].values())

    def confirmed_changes(self):
        """What changed after it was Confirmed, one entry per month and channel, over every month reported so far.

        `new` says whether the last run did not show it yet, or showed another amount. So one change is told once.
        Cents without GST. The figure of the month is None while the month is Provisional.
        """
        found = []
        for month, platforms in sorted(self.all_months().items(), key=lambda pair: str(pair[0])):
            for platform, entry in platforms.items():
                now, before = _changed(entry), _changed(self._reported.entry(month, platform))
                if now:
                    orders = [entry["orders"][key] for what, key in now if what == "order"]
                    is_confirmed = entry["confirmed"] is not None
                    found.append({
                        "month": str(month), "channel": platform, "orders": len(orders),
                        "orders_confirmed": sum(o["confirmed"] for o in orders), "orders_now": sum(o["net"] or 0 for o in orders),
                        "month_confirmed": entry["confirmed"], "month_now": entry["net_sales"] if is_confirmed else None,
                        "new": any(before.get(key) != amount for key, amount in now.items())})
        return found

    def reported_before(self, month, platform):
        return self._reported.figure(month, platform)

    def to_report(self, files):
        """What the next run needs. Months this run did not read again are carried over, and so are the checksums (`files`)."""
        return Reported(self.all_months(), {*self._reported.files, *files}, {**self._reported.coins, **self._coins}, self._files_to_keep(), self.order_money(),
                        self.payment_reports(), self.finance_files())

    def order_money(self):
        """{(month, platform): [OrderMoney]} of every month that a run with this tool ever read."""
        return {**self._reported.order_money, **self._money}

    def payment_reports(self):
        """{(month, platform): PaymentReport} of every month that a run with this tool ever read."""
        return {**self._reported.payment_reports, **{(month, platform): self._payment_report(month, platform) for month, platform in self._report_rows}}

    def finance_files(self):
        """{(month, platform): FinanceFiles} of every month that a run with this tool ever read."""
        return {**self._reported.finance_files, **self._finance_files}

    def _files_of_finance(self, data, order_export):
        """The return list by month, for the months this run reads, and the order export, for every month it is given for."""
        found = {}
        for number_of, returns in (data.listed or {}).items():
            platform, number = number_of
            day = str(data.orders[number_of].day) if number_of in data.orders else returns[0][0]
            for month in self.months:
                if not day or str(month) == day[:7]:  # nobody can say in which month a return without a day belongs
                    found.setdefault((month, platform), {})[number] = tuple(fe.ListedReturn(day or r[0], *r[1:]) for r in returns)
        files = {} if data.listed is None else {(m, p): fe.FinanceFiles(found.get((m, p), {}), self._goods_back[(m, p)]) for m in self.months for p in self.platforms}
        exported = defaultdict(dict)
        for (platform, number), order in order_export.items():
            exported[(Month.parse(order.day[:7]), platform)][number] = order
        for key, before in self._reported.finance_files.items():
            files.setdefault(key, before)
        for key, now in files.items():
            before = self._reported.finance_files.get(key)
            orders = before.orders if before else None
            if key in exported:
                given = replace(now, orders=exported[key])
                gap = self.export_gap(key[0], given)
                if orders is None or not gap:
                    orders = exported[key]
                else:
                    self.exports_not_used.append((*key, gap))
            files[key] = replace(now, orders=orders)
        self.exports_not_kept = sorted(exported.keys() - files.keys(), key=str)
        self.finance_months_read = {(m, p) for m in self.months for p in self.platforms} | (exported.keys() & files.keys())
        return files

    def export_gap(self, month, files):
        """The first days that the order export of the month lacks, as text."""
        return files.gap(month.first, min(month.last, self._rule.read_on), QUIET_DAYS)

    def _payment_report(self, month, platform):
        orders = [c.order for c in self.of(month, platform) if c.order]
        twice = [ReportRow(o.number, str(o.day), o.status, o.net_sale, o.net_sale, "", "", dict(o.lines))
                 for key, again in sorted(self._repeated.items()) if key[0] == platform for o in again if Month.of(o.day) == month]
        return PaymentReport(platform, str(min((o.exported for o in orders if o.exported), default=self._rule.read_on)),
                             {column for o in orders for column, _ in o.lines}, self._report_rows[(month, platform)], twice)

    def all_months(self):
        """{month: {platform: entry}} of every month reported so far. One this run did not read stays as it was."""
        return {**self._reported.months, **{month: {p: self.entries[(month, p)] for p in self.platforms} for month in self.months}}


def _reasons(open_points):
    """{reason: orders} of what several orders wait for. A day of the return time is not a reason of its own."""
    found = Counter()
    for why in open_points:
        found.update({re.sub(r" until \d{4}-\d\d-\d\d$", "", reason) for reason in why.split("; ") if reason})
    return dict(found.most_common())


def _changed(entry):
    """{(order, day or month, its name): cents now} of everything in one channel's month that is not what it was Confirmed at."""
    if entry is None:
        return {}
    figures = {("order", number): (o["net"] or 0, o["confirmed"]) for number, o in entry["orders"].items()}
    figures.update({("day", day): tuple(pair) for day, pair in entry["days"].items()})
    figures[("month", "")] = (entry["net_sales"], entry["confirmed"])
    return {key: now for key, (now, confirmed) in figures.items() if confirmed is not None and now != confirmed}


def _what_changed(old, new):
    if old is None:
        return "new in the report"
    if new is None:
        return "no longer in the report"
    if new[1] != old[1]:
        return "return added" if new[1] > old[1] else "return taken back or smaller"
    return "sale or rebate changed"


class Reported:
    """What earlier runs reported, so that a later change to a closed month shows. Cents without GST.

    One entry per month and platform. `confirmed` is the figure when it was Confirmed, and None while it is
    Provisional. `days` has [now, confirmed] for each day. An order that is not in SiteGiant's report, or no longer,
    has no `net`. `count` and `open` count these orders. `returns` is how many returns of the order were given back.
    `coins` has the Shopee coins of every order that a person typed for any run, in cents with GST: without them a part return
    that is Confirmed would turn into an estimate again. `shopee_files` is what Shopee's own files showed so far, so that
    each run needs only the newest ones. `sitegiant` is each order's money in SiteGiant, for the margin per item of the
    months that a later run does not read (marketplace_items.py). `payment_reports` is every line of its payment reports for
    the same months (marketplace_sitegiant.py), and `finance_files` is the return list and the order export for them
    (marketplace_finance_exports.py). A file from before one of them has none.
    """

    _ENTRY = {"net_sales", "autocount", "confirmed", "count", "open", "no_reason", "days", "orders"}
    _ORDER = {"day", "net", "refund", "confirmed", "why", "returns"}

    def __init__(self, months=None, files=(), coins=None, shopee_files=None, order_money=None, payment_reports=None, finance_files=None):
        self.months, self.files = months or {}, frozenset(files)  # files: the SHA-256 of each SiteGiant file any run read
        self.coins, self.shopee_files, self.order_money = coins or {}, shopee_files or sf.ShopeeFiles(), order_money or {}
        self.payment_reports = payment_reports or {}  # {(month, platform): PaymentReport}
        self.finance_files = finance_files or {}  # {(month, platform): FinanceFiles}

    @classmethod
    def load(cls, text):
        try:
            raw = json.loads(text)
            if set(raw) - {"coins", "shopee_files", "sitegiant", "payment_reports", "finance_exports"} != {"format", "months", "files"} or raw["format"] != REPORTED_FORMAT:  # none given, not there
                raise ValueError
            coins = raw.get("coins", {})
            if not all(type(cents) is int and cents >= 0 for cents in coins.values()):
                raise ValueError
            if not all(re.fullmatch("[0-9a-f]{64}", checksum) for checksum in raw["files"]):
                raise ValueError
            months = {}
            for name, platforms in raw["months"].items():
                for entry in platforms.values():
                    cls._check(entry)
                months[Month.parse(name)] = platforms
            order_money = load_months(raw["sitegiant"], Month.parse) if "sitegiant" in raw else {}
            reports = {(Month.parse(month), platform): PaymentReport.load(platform, report)
                       for month, platforms in raw.get("payment_reports", {}).items() for platform, report in platforms.items()}
            finance_files = {(Month.parse(month), platform): fe.FinanceFiles.load(kept)
                             for month, platforms in raw.get("finance_exports", {}).items() for platform, kept in platforms.items()}
            if not all(platform in months.get(month, ()) for month, platform in (*order_money, *reports, *finance_files)):
                raise ValueError
            return cls(months, raw["files"], coins, sf.ShopeeFiles.load(raw["shopee_files"]) if "shopee_files" in raw else None, order_money, reports, finance_files)
        except (AttributeError, KeyError, TypeError, ValueError, ms.StatementError):
            raise ms.StatementError(f"{REPORTED_FILE} of the last run cannot be read") from None

    @classmethod
    def _check(cls, entry):
        orders, days = entry["orders"].values(), entry["days"]
        numbers = [entry[k] for k in ("net_sales", "autocount", "count", "open", "no_reason")]
        numbers += [o[k] for o in orders for k in ("refund", "returns")] + [now for now, _ in days.values()]
        maybe = [entry["confirmed"], *(o[k] for o in orders for k in ("net", "confirmed")), *(confirmed for _, confirmed in days.values())]
        if set(entry) != cls._ENTRY or any(set(o) != cls._ORDER or type(o["why"]) is not str for o in orders):
            raise ValueError
        if not all(type(n) is int for n in numbers) or not all(n is None or type(n) is int for n in maybe):
            raise ValueError
        for day in (*days, *(o["day"] for o in orders)):
            date.fromisoformat(day)

    def dump(self):
        months = {str(month): platforms for month, platforms in self.months.items()}
        reports, finance = defaultdict(dict), defaultdict(dict)
        for by_month, kept in ((reports, self.payment_reports), (finance, self.finance_files)):
            for (month, platform), part in kept.items():
                by_month[str(month)][platform] = part.dump()
        given = {name: kept for name, kept in (
            ("coins", self.coins), ("shopee_files", self.shopee_files.dump()), ("sitegiant", self.order_money and dump_months(self.order_money))) if kept}
        text = json.dumps({"format": REPORTED_FORMAT, "months": months, "files": sorted(self.files), **given}, indent=1, sort_keys=True)
        return with_long_parts(text, payment_reports=reports, finance_exports=finance)

    def entry(self, month, platform):
        return self.months.get(month, {}).get(platform)

    def day_confirmed(self, month, platform, day):
        """What a day was Confirmed at, or None. A day that had no order when its month was Confirmed was in it as 0."""
        entry = self.entry(month, platform)
        if entry is None:
            return None
        if day not in entry["days"]:
            return None if entry["confirmed"] is None else 0
        return entry["days"][day][1]

    def figure(self, month, platform):
        entry = self.entry(month, platform)
        return entry and Figure(entry["net_sales"], entry["autocount"])

    def orders(self, month, platform):
        entry = self.entry(month, platform)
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


def with_long_parts(text, **parts):
    """A JSON file: `text`, an object with an indent of 1, and each of `parts` that is not empty as one more key in one line, because it is long."""
    for key, part in parts.items():
        if part:
            text = f'{text[:-2]},\n "{key}": {json.dumps(part, separators=(",", ":"))}\n}}'
    return text + "\n"


MONTH_COLUMNS = (
    "Month", "Channel", "SiteGiant net sales ex GST", "AutoCount net sales ex GST", "Difference", "Reported last time",
    "Change since then", "Difference last time", "Orders", "Orders that differ", "Orders not final", "Status", "Orders still open",
    "Shopee's own files",
)
REASON_COLUMNS = ("Month", "Channel", "Reason", "Orders", "SiteGiant minus AutoCount ex GST")
ORDER_COLUMNS = (
    "Month", "Channel", "Order number", "Order date", "SiteGiant status", "Invoice", "Credit note", "Reason",
    "SiteGiant net sale ex GST", "AutoCount net sale ex GST", "Difference", "Returns ex GST", "Fees incl GST",
    "Affiliate commission incl GST", "Shipping incl GST", "Other charges incl GST", "Payout incl GST", "Note", "Status", "Still open",
)
NET_SALES_COLUMNS = ("Month", "Channel", "Line", "Amount ex GST", "Status", "Orders", "Orders still open", "Orders without a reason")
DAY_COLUMNS = ("Day", "Channel", "Line", "Amount ex GST", "Status")
CONFIRMED_COLUMNS = ("Month", "Channel", "Order number", "Order date", "Confirmed at ex GST", "Now ex GST", "Changed after Confirmed")
NOT_FINAL_COLUMNS = ("Month", "Channel", "What", "Net sales", "Orders", "Amount ex GST")
OWN_FILES_COLUMNS = ("Month", "Order number", "Order date", "Shopee took back incl GST", "What it is", "Taken off net sales ex GST", "Status")
CHANGE_COLUMNS = ("Month", "Channel", "Order number", "Reported last time ex GST", "Now ex GST", "Change", "What changed")


def tables(sales):
    """{file name: rows with their header}. Same inputs, same rows: no clock and no file paths."""
    return {
        "net_sales.csv": _table(NET_SALES_COLUMNS, _net_sales_rows(sales)),
        "net_sales_by_day.csv": _table(DAY_COLUMNS, _day_rows(sales)),
        "changed_after_confirmed.csv": _table(CONFIRMED_COLUMNS, _confirmed_rows(sales)),
        "monthly_sales.csv": _table(MONTH_COLUMNS, _month_rows(sales)),
        "why_different.csv": _table(REASON_COLUMNS, (
            (str(m), p, reason, orders, cash(cents))
            for m, p in sales.figures for reason, (orders, cents) in sales.reasons(m, p).items())),
        "not_final.csv": _table(NOT_FINAL_COLUMNS, (
            (str(m), p, what, NOT_FINAL[what], orders, cash(cents))
            for m, p in sales.figures for what, (orders, cents) in sales.not_final(m, p).items())),
        "shopee_own_files.csv": _table(OWN_FILES_COLUMNS, (
            (str(c.month), c.number, c.day, *((cash(_taken_back(c.order)), what, cash(c.from_own_files)) if what == c.own_files else ("", what, "")), c.status)
            for c, what in sales.own_files())),
        "sitegiant_orders.csv": _table(ORDER_COLUMNS, map(_order_row, sales.compared)),
        "late_changes.csv": _table(CHANGE_COLUMNS, (
            (str(m), p, number, cash(old), cash(new), cash((new or 0) - (old or 0)), what)
            for m, p, number, old, new, what in sales.late_changes())),
    }


def _table(header, rows):
    return [header, *([coerce_csv_cell(cell) for cell in row] for row in rows)]


def _entries(sales):
    """(month, platform, entry) of every month reported so far, in order."""
    months = sales.all_months()
    return [(month, platform, months[month][platform]) for month in sorted(months, key=str)
            for platform in sales.platforms if platform in months[month]]


def _net_sales_rows(sales):
    """The table for finance: every month reported so far."""
    for month, platform, entry in _entries(sales):
        marked = Marked(entry["net_sales"], entry["confirmed"])
        for line, cents in marked.lines():
            counts = (entry["count"], entry["open"], entry["no_reason"]) if line == NET_SALES else ("", "", "")
            yield (str(month), platform, line, cash(cents), marked.status, *counts)


def _day_rows(sales):
    for _, platform, entry in _entries(sales):
        for day, (now, confirmed) in sorted(entry["days"].items()):
            marked = Marked(now, confirmed)
            for line, cents in marked.lines():
                yield day, platform, line, cash(cents), marked.status


def _confirmed_rows(sales):
    for month, platform, entry in _entries(sales):
        for number, o in sorted(entry["orders"].items()):
            if o["confirmed"] is not None and o["confirmed"] != (o["net"] or 0):
                yield (str(month), platform, number, o["day"], cash(o["confirmed"]), cash(o["net"]), cash((o["net"] or 0) - o["confirmed"]))


def net_sales_json(sales):
    """The same figures and marks for the Performance Hub, in cents without GST. Finance only: it has order numbers.

    A figure is [as shown, status, changed after Confirmed]. `waits_for` is there only for a month that is over and Provisional without an open order.
    """
    rule = sales.rule
    returns_to = min(rule.newest_returns.get(platform, date.min) for platform in sales.platforms)  # for every channel
    checked = [day and str(day) for day in (rule.shopee_files.first, rule.shopee_files.last)]
    return {
        "schema": NET_SALES_SCHEMA, "version": 1, "autocount_read_on": str(rule.read_on),
        "returns_to": None if returns_to == date.min else str(returns_to), "return_days": rule.return_days,
        "shopee_checked_from": checked[0], "shopee_checked_to": checked[1],  # against Shopee's own files; None when never
        "months": [{**month_json(month, platform, entry), **({"waits_for": waits} if (waits := sales.waits_for(month, entry)) else {})}
                   for month, platform, entry in _entries(sales)]}


def month_json(month, platform, entry):
    """One channel's month of that file."""
    def figure(now, confirmed):
        marked = Marked(now, confirmed)
        return [marked.shown, marked.status, marked.changed]
    return {
        "month": str(month), "platform": platform, "figure": figure(entry["net_sales"], entry["confirmed"]),
        "orders_count": entry["count"], "open": entry["open"], "no_reason": entry["no_reason"],
        "days": [[day, *figure(*pair)] for day, pair in sorted(entry["days"].items())],
        "orders": [[number, o["day"], *figure(o["net"] or 0, o["confirmed"]), o["why"]] for number, o in sorted(entry["orders"].items())]}


def payment_reports_json(sales, gst_percent):
    """The key `payment_reports` of the same file: every money line of SiteGiant's payment reports, and the steps from its payout to our net sales."""
    reports = sales.payment_reports()
    return {
        "version": 1, "gst_percent": gst_percent, "not_included": list(NOT_IN_SITEGIANT),
        # in this file, but last read by a tool that did not keep the lines yet
        "months_missing": [{"month": str(month), "platform": platform} for month, platform, _ in _entries(sales) if (month, platform) not in reports],
        "order_columns": list(REPORT_COLUMNS),
        "months": [reports[(month, platform)].block(month, entry["net_sales"], gst_percent)
                   for month, platform, entry in _entries(sales) if (month, platform) in reports]}


def finance_exports_json(sales, gst_percent, reports):
    """The key `finance_exports` of the same file: from finance's two SiteGiant exports to our net sales. `reports`: what payment_reports_json gave.

    A month that does not add up is refused alone, and named with the reason.
    """
    lines, files = sales.payment_reports(), sales.finance_files()
    last_steps = {(m["month"], m["platform"]): m["steps"][-3:] for m in reports["months"]}  # net sales with GST, GST, net sales
    months, missing = [], []
    for month, platform, _ in _entries(sales):
        key = month, platform
        try:
            if key not in lines or key not in files:
                raise ReportError(fe.OLDER_TOOL)
            gap = files[key].orders is not None and sales.export_gap(month, files[key])
            no_export = f"the order export has no order for {gap}, so it is not the whole month" if gap else "" if files[key].orders else "no order export was given"
            months.append(fe.FinanceMonth(platform, files[key], lines[key], no_export).block(month, last_steps[(str(month), platform)]))
        except ReportError as error:
            missing.append({"month": str(month), "platform": platform, "why": str(error)})
    return {"version": 1, "gst_percent": gst_percent, "months_missing": missing, "order_columns": list(fe.ORDER_COLUMNS), "months": months}


def _month_rows(sales):
    for (month, platform), figure in sales.figures.items():
        rows, before = sales.of(month, platform), sales.reported_before(month, platform)
        yield (
            str(month), platform, cash(figure.net_sales), cash(figure.autocount), cash(figure.difference),
            cash(before.net_sales) if before else "not reported before", cash(figure.net_sales - before.net_sales) if before else "",
            cash(before.difference) if before else "", len(rows), sum(c.reason != EQUAL for c in rows),
            sum(bool(c.not_final) for c in rows), sales.status(month, platform), sales.entries[(month, platform)]["open"],
            sales.shopee_check(month, platform))


def _order_row(c):
    o = c.order
    known = (c.net, c.refund, o.fees, o.affiliate, o.shipping, o.other, o.payout) if o else (None,) * 7
    return (
        str(c.month), c.platform, c.number, o.day if o else "", o.status if o else "", ", ".join(c.booked.documents("IV")),
        ", ".join(c.booked.documents("CN")), c.reason, cash(known[0]), cash(c.autocount), cash(c.difference),
        *map(cash, known[1:]), c.note, c.status, c.still_open)
