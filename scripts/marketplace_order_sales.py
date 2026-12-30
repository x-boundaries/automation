"""Shopee and Lazada sales per order, for the weekly and monthly sales emails (#292 row 197).

The Hub counts Shopee and Lazada from SiteGiant's part of `marketplace_net_sales.json`: each order on the day it was
placed, a return taken off its order, and an order the file does not hold yet from AutoCount, on the day of its first
document. This is the same rule in Python, so a month has one figure in the Hub and in the emails. The Hub's own code is
dashboards/hub/hub_marketplace.js; tests/test_marketplace_order_sales.py runs both on the same made-up files and compares
them to the cent. Change both together.

    sales = MarketSales(read(raw), autocount_lines(feed["months"]), data_from, last)
    sales.net("Shopee", first, last)     cents without GST

A file that does not add up is refused as a whole (Unusable), never partly used. Pure: no file, network or clock.
Standard library only.
"""

import math
import re
from collections import defaultdict, namedtuple
from datetime import date

FILE = "marketplace_net_sales.json"
SCHEMA, VERSION = "xb.marketplace.net_sales", 1
PLATFORMS = ("Shopee", "Lazada")
PROVISIONAL, CONFIRMED = "Provisional", "Confirmed"
SITEGIANT, AUTOCOUNT = "SiteGiant", "AutoCount"
FEES = ("commission", "payment", "programme", "shipping", "affiliate", "other")
SALE = ("price", "discounts", "returns")
ORDER_COLUMNS = ("number", "day", "payout", "net_sale", "not_in_payout", "items")
ITEM_COLUMNS = ("code", "units", "back", "back_in_stock") + SALE + FEES + ("cost",)
MONTH_CENTS = 5  # how far SiteGiant's orders may be from the month's net sales before the cents are fitted to it
DAY_RE = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")

Month = namedtuple("Month", "confirmed open source")
Order = namedtuple("Order", "platform number day source items")  # items: [(item code or None, cents without GST)]
Block = namedtuple("Block", "read_on months orders")  # months: {(YYYY-MM, platform): Month}
AutoCountLine = namedtuple("AutoCountLine", "platform number day code cents")  # code None: on no item


class Unusable(Exception):
    """SiteGiant's figures cannot be used. code: "absent" (the file has no part of SiteGiant's) or "refused" (the file does
    not add up, or AutoCount's orders in the feed do not add up to the sales lines)."""

    def __init__(self, code, detail=""):
        super().__init__(detail or code)
        self.code = code


def _need(condition, what):
    if not condition:
        raise Unusable("refused", what)


def _whole(value, what):
    _need(isinstance(value, (int, float)) and not isinstance(value, bool) and value == math.floor(value), what + " is not whole")
    return int(value)


def _day(value, what):
    _need(isinstance(value, str) and DAY_RE.fullmatch(value) is not None, what + " is not a day")
    return date.fromisoformat(value)


def _list(value, what):
    _need(isinstance(value, list), what + " missing")
    return value


def _figure(value, what):
    """[shown, word, changed since] -> (today's cents, confirmed). Only a Confirmed figure can have changed."""
    shown, word, changed = _whole(value[0], what), value[1], _whole(value[2], what)
    _need(word in (PROVISIONAL, CONFIRMED) and (word == CONFIRMED or not changed), what + " has no usable status")
    return shown + changed, word == CONFIRMED


def _net_sales(raw):
    """{(month, platform): (cents, Month, orders)} of the checked monthly figures."""
    _need(isinstance(raw, dict) and raw.get("schema") == SCHEMA and raw.get("version") == VERSION, "another file")
    _day(raw["autocount_read_on"], "autocount_read_on")
    if raw["returns_to"] is not None:
        _day(raw["returns_to"], "returns_to")
    _whole(raw["return_days"], "return_days")
    months = {}
    for m in _list(raw["months"], "months"):
        month, platform = m["month"], m["platform"]
        what = "%s %s" % (month, platform)
        _need(isinstance(month, str) and isinstance(platform, str) and platform and (month, platform) not in months, what)
        _day(month + "-01", what)
        cents, confirmed = _figure(m["figure"], what)
        _whole(m["no_reason"], what)
        days = 0
        for d in _list(m["days"], what):
            _need(_day(d[0], what).isoformat()[:7] == month, what + " has a day of another month")
            days += _figure(d[1:], what)[0]
        # The month is rounded once and each day too, so they may differ by half a cent for each figure.
        _need(abs(days - cents) <= (len(m["days"]) + 1) / 2, what + " days do not add up to the month")
        waiting = 0
        for o in _list(m["orders"], what):
            _need(isinstance(o[0], str) and o[0] and isinstance(o[5], str), what + " order")
            _day(o[1], what)
            _need(_figure(o[2:5], what)[1] or o[5], what + " order without what it waits for")
            waiting += bool(o[5])
        _need((len(m["orders"]), waiting) == (m["orders_count"], m["open"]), what + " orders do not match their count")
        source = m.get("source", SITEGIANT)
        _need(isinstance(source, str) and source not in ("", AUTOCOUNT), what + " source")
        months[month, platform] = (cents, Month(confirmed, waiting, source))
    return months


def _columns(have, need, what):
    at = {name: i for i, name in enumerate(_list(have, what))}
    _need(all(name in at for name in need), what + " incomplete")
    return at


def fit(amounts, den, total):
    """Whole cents of each amount without GST (amount * 100 / den) that add up to total: rounded down, then the largest
    parts left over get a cent. The same floats as the Hub's fit(), or a cent lands on another item."""
    parts = [a * 100 / den for a in amounts]
    out = [math.floor(p) for p in parts]
    left = total - sum(out)
    step = -1 if left < 0 else 1
    order = sorted((i for i, a in enumerate(amounts) if a), key=lambda i: (-step * (parts[i] - out[i]), i))
    _need(order or not left, "cents without an order")
    for n in range(abs(left)):
        out[order[n % len(order)]] += step
    return out


def _item(values, at, what):
    """(code, net with GST, fees with GST) of one item line."""
    code, units, back, in_stock = (values[at[k]] for k in ITEM_COLUMNS[:4])
    _need(isinstance(code, str) and code.strip() and all(isinstance(n, (int, float)) for n in (units, back, in_stock))
          and units >= back >= in_stock >= 0, what + " item without a code or with more back than sold")
    if values[at["cost"]] is not None:
        _whole(values[at["cost"]], what)
    net, fees = (sum(_whole(values[at[k]], what) for k in keys) for keys in (SALE, FEES))
    return code, net, fees


def _block(part, months):
    _need(part["version"] == 1, "a later version")
    gst = part["gst_percent"]
    _need(isinstance(gst, (int, float)) and not isinstance(gst, bool) and 0 <= gst < 100, "no GST rate")
    order_at = _columns(part["order_columns"], ORDER_COLUMNS, "order columns")
    item_at = _columns(part["item_columns"], ITEM_COLUMNS, "item columns")
    held, orders, numbers = {}, [], set()  # a month can name the platform's own file as its source: then its orders are from there
    for m in _list(part["months"], "months"):
        key = month, platform = m["month"], m["platform"]
        what = "SiteGiant's %s %s" % key
        _need(key in months and key not in held, what + " twice or without net sales")
        figure, held[key] = months[key]
        mine, totals = [], defaultdict(int)
        for o in _list(m["orders"], what):
            number, day, payout, net_sale, not_in_payout, items = (o[order_at[k]] for k in ORDER_COLUMNS)
            _need(isinstance(number, str) and number and (platform, number) not in numbers
                  and _day(day, what).isoformat()[:7] == month, what + " has an order twice or of another month")
            numbers.add((platform, number))
            lines = [_item(x, item_at, what) for x in _list(items, what)]
            net, fees = (sum(line[i] for line in lines) for i in (1, 2))
            payout, not_in_payout = _whole(payout, what), _whole(not_in_payout, what)
            _need(net == _whole(net_sale, what), what + " items do not add up to an order")
            _need(not lines or net - fees == payout + not_in_payout, what + " items do not add up to a payout")
            for name, cents in (("payout", payout), ("net_sale", net), ("not_in_payout", not_in_payout),
                                ("no_goods", 0 if lines else payout)):
                totals[name] += cents
            mine.append((number, date.fromisoformat(day), lines))
        _need(all(_whole(m["totals"][name], what) == totals[name] for name in ("payout", "net_sale", "not_in_payout", "no_goods")),
              what + " orders do not add up")
        _need(abs(totals["net_sale"] * 100 / (100 + gst) - figure) <= MONTH_CENTS, what + " is not the month's net sales")
        cents = iter(fit([net for _, _, lines in mine for _, net, _ in lines], 100 + gst, figure))
        orders += [Order(platform, number, day, held[key].source, [(code, next(cents)) for code, _, _ in lines])
                   for number, day, lines in mine]
    return Block(_day(part["reports_read_on"], "reports_read_on"), held, orders)


def read(raw):
    """The Block of the parsed file, every check passed, or Unusable."""
    try:
        months = _net_sales(raw)
        if raw.get("sitegiant") is None:
            raise Unusable("absent")
        return _block(raw["sitegiant"], months)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError):
        raise Unusable("refused", "not in the agreed shape") from None


def autocount_lines(months):
    """The AutoCountLine of every marketplace document in the months of the sales margin feed, the file the Hub reads too.
    An order's number and the items its vouchers come off, also a voucher on a later document, are the feed's
    (_orders in sales_margin_build.py). What a document has on no item is a line of its own, 0 for one with fees only:
    that one still dates its order."""
    def cents(amount):
        return round(amount * 100)

    lines = []
    for order in (o for month in months for o in month["orders"]):
        for document in order["documents"]:
            at = order["platform"], order["mp_order_id"] or order["order_id"], date.fromisoformat(document["date"])
            loose = sum(cents(amount) for _, amount in document["discounts"])
            for code, _, _, gross, _, voucher, *_ in document["products"]:
                lines.append(AutoCountLine(*at, code, cents(gross) + cents(voucher)))
                loose -= cents(voucher)
            lines.append(AutoCountLine(*at, None, loose))
    return lines


class MarketSales:
    """Every Shopee and Lazada order once: SiteGiant's figure where the file holds the order, else AutoCount's.

    autocount: the AutoCountLine of every marketplace document, without its fees. last: the last finished day; an order or a
    document after it waits for the next files, as on the Hub."""

    def __init__(self, block, autocount, data_from, last):
        _need(all(o.day >= data_from for o in block.orders), "an order before the sales files start")
        self.read_on = block.read_on
        self.held = block.months
        known = {(o.platform, o.number) for o in block.orders}
        first, items = {}, defaultdict(list)
        for line in autocount:
            key = line.platform, line.number
            if key in known:
                continue
            first[key] = min(first.get(key, line.day), line.day)
            if line.day <= last:
                items[key].append((line.code, line.cents))
        self.orders = [o for o in block.orders if o.day <= last]
        self.orders += [Order(*key, day, AUTOCOUNT, items[key]) for key, day in first.items() if day <= last]
        self._days = defaultdict(int)
        for o in self.orders:
            self._days[o.platform, o.day] += sum(cents for _, cents in o.items)

    def _between(self, first, last):
        return (o for o in self.orders if first <= o.day <= last)

    def net(self, platform, first, last):
        return sum(cents for (p, day), cents in self._days.items() if p == platform and first <= day <= last)

    def by_item(self, first, last):
        """{item code in capitals, or None for what is on no item: cents}."""
        out = defaultdict(int)
        for o in self._between(first, last):
            for code, cents in o.items:
                out[code and code.strip().upper()] += cents
        return {code: cents for code, cents in out.items() if code or cents}

    def missing(self, first, last):
        """{(month, platform): (orders from AutoCount, does the file hold that month at all)}."""
        out = defaultdict(int)
        for o in self._between(first, last):
            if o.source == AUTOCOUNT:
                out[o.day.strftime("%Y-%m"), o.platform] += 1
        return {key: (n, key in self.held) for key, n in out.items()}

    def own_files(self, first, last):
        """[(month, [the platforms' own files its figures come from])], oldest first: the months that SiteGiant does not have."""
        out = defaultdict(set)
        for o in self._between(first, last):
            if o.source not in (SITEGIANT, AUTOCOUNT):
                out[o.day.strftime("%Y-%m")].add(o.source)
        return [(month, sorted(files, reverse=True)) for month, files in sorted(out.items())]

    def states(self, month, autocount_states):
        """{platform: "final" or "provisional"}, as the Hub says it: a month of SiteGiant's is final once it is Confirmed,
        no order of it can still change and no order is AutoCount's alone. A month without one keeps AutoCount's word."""
        out = dict(autocount_states)
        for platform in PLATFORMS:
            sources = [o.source for o in self.orders if o.platform == platform and o.day.strftime("%Y-%m") == month]
            if set(sources) - {AUTOCOUNT}:
                word = self.held[month, platform]
                out[platform] = "final" if word.confirmed and not word.open and AUTOCOUNT not in sources else "provisional"
        return out
