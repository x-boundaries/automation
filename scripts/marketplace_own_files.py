"""A month whose Shopee and Lazada figures come from the platforms' own files, because SiteGiant does not have it (#520 row 235).

SiteGiant's figures start in September 2026. August comes from Shopee's income file and Lazada's income report. The private settings of
marketplace_match.py name the month and its files under `own_files`, and that is the one place that decides it: the month goes
into marketplace_net_sales.json beside SiteGiant's months with the name of its file as `source`, and every reader takes both
from there. See "A month from the platforms' own files" in docs/marketplace_returns.md.

- This module only turns the files into orders. What an order's sale is, how a later refund counts and when a figure is
  Confirmed is the rule of SiteGiant's months (Comparer and ConfirmRule in marketplace_sales.py).
- The month is worked out again in every run and never goes into reported.json, so taking the setting away undoes it.
- An order counts once, in the month it was placed, whenever it was paid out. One that SiteGiant's months have stays there.
- Files that do not hold the whole month, or an amount nobody has seen there, stop the run. Nothing is counted as 0 instead.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta

import marketplace_sales as msa
import marketplace_shopee_files as sf
import marketplace_statements as ms
from marketplace_sitegiant import (
    AFFILIATE, FEES, LAZADA, LAZADA_CO_FUND, REBATES, REFUNDED, SALE, SHIPPING, SHOPEE, SiteGiantOrder, lazada_order)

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
        return {SHOPEE: _ShopeeFile(self.month, ms.read_shopee(self.paths[SHOPEE])), LAZADA: _LazadaFile(self.month, ms.read_lazada(self.paths[LAZADA]))}


class _File:
    """One platform's files: the orders of the month, and how far the files go."""

    def __init__(self, month, statement, last):
        self.last = last  # the last full day in the files
        self.orders = {number: self._order(order) for number, order in statement.orders.items() if msa.Month.of(order.created) == month}
        days = tuple((order.day, order.day) for order in self.orders.values())
        self._whole("line", statement.covered, month.first, month.last, statement.quiet_days, f"it does not hold the whole of {month}")
        self._whole("order", days, month.first, month.last, msa.QUIET_DAYS, f"it does not hold the whole of {month}")
        self._whole("line", statement.covered, month.first, self.last, statement.quiet_days, f"a refund of {month} can be missing")

    def _whole(self, what, days, first, last, quiet_days, so):
        gaps = ms.missing_days(days, first, last, quiet_days)
        if gaps:
            raise ms.StatementError(f"{SOURCES[self.platform]} has no {what} for {', '.join(f'{a} to {b}' for a, b in gaps)}, so {so}")


class _ShopeeFile(_File):
    platform = SHOPEE

    def __init__(self, month, statement):
        # A file that was downloaded on its last day lacks what came later that day.
        super().__init__(month, statement, max(end for _, end in statement.covered) - _DAY)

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
        affiliate = steps[AFFILIATE] + sum(cents for what, cents in after if what == sf.COMMISSION)
        other = sum(cents for what, cents in after if what != sf.COMMISSION)
        return SiteGiantOrder(
            SHOPEE, order.number, order.created, msa.COMPLETED, steps[SALE] + steps[REBATES] + steps[REFUNDED], -steps[REFUNDED], steps[REBATES],
            -steps[FEES], -affiliate, -steps[SHIPPING] - steps[_RETURN_SHIPPING], -other,
            **{name: -named[column] for name, column in ms.SHOPEE_FEES.items()}, return_shipping=-steps[_RETURN_SHIPPING],
            refund_in_other=any(what in sf.OF_THE_SALE for what, _ in after), after_payout=after, last_entry=order.last, exported=self.last)


class _LazadaFile(_File):
    platform = LAZADA

    def __init__(self, month, statement):
        super().__init__(month, statement, max(end for _, end in statement.covered))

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
