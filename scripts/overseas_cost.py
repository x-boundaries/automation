"""The full cost of goods from overseas suppliers (#520 row 66). Pure: rows in, results out, no database, no files.

AutoCount takes some overseas receipts into stock below the supplier's price. AutoCount keeps one moving average per
item and stock location, so such a receipt lowers the cost of every later sale a little. This module works out the part
that each receipt lacks and follows it through the stock movements to the sales.

It never works out AutoCount's average again. AutoCount's own cost of each movement stays the base, and only the missing
part is added, so goods without an overseas receipt keep exactly the cost AutoCount has. A receipt that holds the full
price lacks nothing, so the added part ends by itself once AutoCount is corrected.

Runbook: docs/autocount2-automation/sales_extract_runbook.md, "Goods from overseas suppliers".
"""

from collections import Counter, defaultdict, namedtuple
from dataclasses import dataclass
from decimal import Decimal

ZERO = Decimal(0)

# One row of AutoCount's stock ledger. qty and value are signed (stock out is negative), cost is per unit.
# order_ref ties a return to its sale. doc_no is only for naming a document.
Movement = namedtuple("Movement", "key doc_type doc_key dtl_key day item location qty cost value order_ref doc_no")
# One line of an overseas goods receipt or supplier invoice: the line amount as keyed, in S$.
Receipt = namedtuple("Receipt", "doc_type dtl_key amount doc_no")
# Units of one delivery order line taken into one invoice (the order moved the stock, the invoice did not). day is the
# invoice's: the sale is reported in its month.
OrderLink = namedtuple("OrderLink", "doc_key item location order_line units day doc_no", defaults=(None,))
Finding = namedtuple("Finding", "kind doc_type doc_key doc_no item day")

LEFT_OUT = "receipt_left_out"
VALUE_ONLY = "value_without_quantity"
UNKNOWN_KIND = "unknown_movement"
IMPOSSIBLE_COST = "impossible_cost"

SALE_KINDS = ("IV", "CN", "OS", "DO")
REPORTED_KINDS = {"IV": "IV", "CN": "CN", "OS": "POS", "POS": "POS"}  # ledger type -> line file type
# Invoice, credit note, till, delivery order, goods received, supplier invoice, adjustment, issue, receive, transfer.
KNOWN_KINDS = SALE_KINDS + ("GR", "PI", "SA", "SI", "SR", "ST")

IMPOSSIBLE_UNIT_COST = Decimal(100000)  # S$ a unit, far above anything sold here
LARGEST_SHARE = Decimal("0.10")  # a receipt lacking more than this share of its stock cost is not of the known kind
CLEARLY_MORE = Decimal("1.25")  # a sale carrying over this many times the largest share its receipts lacked is an estimate
CENT = Decimal("0.01")
LINE_ROUNDING = Decimal("0.02")  # S$ a receipt line: rounding of very cheap goods
FROM_AVERAGE = ("average", "last average", "estimate", IMPOSSIBLE_COST)  # parts worked out from an average
SAME_COST = (Decimal("0.011"), Decimal("0.0001"))  # two unit costs are the same within S$0.011, or this share


def impossible(unit_cost):
    return abs(unit_cost) > IMPOSSIBLE_UNIT_COST


def impossible_line(cost, units):
    """The same for a whole line."""
    return impossible(cost / units if units else cost)


def name_key(text):
    """Item and location codes compare as in the database: no case, no outer spaces."""
    return "" if text is None else str(text).strip().casefold()


def sale_key(doc_type, doc_key, item, location):
    """One row of the line file. A till row has the till's location, not the ledger's, so it goes without."""
    kind = REPORTED_KINDS[doc_type]
    return kind, doc_key, name_key(item), "" if kind == "POS" else name_key(location)


def month_of(day):
    return day.year, day.month


def _same(a, b):
    return a is not None and b is not None and abs(a - b) <= max(SAME_COST[0], abs(b) * SAME_COST[1])


@dataclass
class Sale:
    """What the ledger says about one document, item and location. Amounts in S$, a return negative."""

    doc_no: str = None
    book: Decimal = ZERO  # AutoCount's cost as it stands
    right: Decimal = ZERO  # with the missing part; the average where AutoCount's cost is impossible
    added: Decimal = ZERO  # the missing part
    impossible: bool = False
    estimates: int = 0
    no_history: int = 0
    not_followed: Decimal = ZERO  # cost of units that could not be followed to a receipt, returns counted as well
    could_be_off: Decimal = ZERO  # how much too high or too low their cost could be, at most

    def on_top_of(self, line_cost, units=1):
        """What to add to AutoCount's cost of the line. An impossible cost is replaced this way too."""
        return self.right - line_cost if self.impossible or impossible_line(line_cost, units) else self.added


@dataclass
class Result:
    sales: dict  # sale_key -> Sale
    findings: list
    counts: dict  # sales movements of goods that ever came from overseas: followed, estimates, no_history
    totals: dict  # S$ lacking in receipts, and where it went

    @property
    def estimate_share(self):
        """Share of those sales whose missing part is an estimate."""
        rows = sum(self.counts.values())
        return self.counts["estimates"] / rows if rows else 0.0


class _Pool:
    """AutoCount's average of one item at one location: units, value and the missing part in that value."""

    __slots__ = ("units", "value", "missing", "last", "cut")

    def __init__(self):
        self.units = self.value = self.missing = ZERO
        self.last = (None, None)
        self.cut = {}  # month -> how much of `missing` was already counted as cut from sales reported in it

    def average(self):
        return (self.value / self.units, self.missing / self.units) if self.units > 0 else (None, None)

    def move(self, qty, cost, part):
        """Take one movement in. Returns the missing part of units that were sold before they came in."""
        sold_before = ZERO
        if qty > 0 and self.units <= 0:  # stock was nil or short: what is left carries this movement's cost
            sold_before = self.missing + qty * part
            self.units += qty
            self.value, self.missing = self.units * cost, self.units * part
            sold_before -= self.missing
        else:
            self.units, self.value, self.missing = self.units + qty, self.value + qty * cost, self.missing + qty * part
        if self.units > 0:
            self.last = self.average()
        elif self.units == 0:
            sold_before += self.missing
            self.value = self.missing = ZERO
        if self.cut:  # what has left cannot be cut again
            self.cut = {month: min(cut, abs(self.missing)) for month, cut in self.cut.items()}
        return sold_before

    def cut_from_sale(self, qty, wanted, given, units, month):
        """How much a unit the limit cut from `units` of a movement of `qty`, wanted and given being a unit too. It stays in
        the average, so the next sale has it cut again. One amount can only be wrong once in a month, and never for more
        than is missing. The month is the one that reports the sale: an order's units count in the month of their invoice."""
        if wanted == given or self.units <= 0 or not units:
            return ZERO
        counted, units = self.cut.get(month, ZERO), abs(units)
        cut = min(abs(wanted - given) * units, max(abs(self.missing) - abs(given * qty) - counted, ZERO))
        self.cut[month] = counted + cut
        return cut / units

    def add_value(self, value):
        """A value booked without a quantity fills up what is missing first. Returns what it filled."""
        filled = min(max(value, ZERO), max(self.missing, ZERO))
        self.value, self.missing = self.value + value, self.missing - filled
        self.last = self.average()
        return filled


def _in_order(movements):
    """By date, then movement number. The row in of a transfer always comes after its row out."""
    ordered = sorted(movements, key=lambda m: (m.day, m.key))
    transfer = lambda m: (m.doc_type, m.doc_key, name_key(m.item))  # noqa: E731
    has_out = {transfer(m) for m in ordered if m.doc_type == "ST" and m.qty < 0}
    seen, waiting, rows = set(), defaultdict(list), []
    for m in ordered:
        if m.doc_type == "ST" and m.qty > 0 and transfer(m) in has_out - seen:
            waiting[transfer(m)].append(m)
            continue
        rows.append(m)
        if m.doc_type == "ST" and m.qty < 0:
            seen.add(transfer(m))
            rows.extend(waiting.pop(transfer(m), ()))
    return rows


class _Follower:
    """Walks the ledger once and gives every movement the missing part of its own units."""

    def __init__(self, movements, receipts, item_costs, links):
        self.rows = _in_order(movements)
        self.item_costs = {name_key(item): cost for item, cost in item_costs.items()}
        self.invoiced = defaultdict(Counter)  # delivery order line -> month of the invoice -> its units
        for link in links:
            self.invoiced[link.order_line][month_of(link.day)] += link.units
        self.order_cuts = {}  # (delivery order line, month of the invoice) -> what the limit cut a unit
        self.findings = []
        self.pools = defaultdict(_Pool)
        self.moved = {}  # transfer -> (AutoCount's cost, cost used, missing part)
        self.sold = defaultdict(list)  # order -> the same for each of its parcels
        self.totals = dict.fromkeys(("receipts", "sold", "other", "in_stock", "sold_before", "made_good"), ZERO)
        self.shares = {}  # overseas item -> the largest share a receipt of it lacked
        self.lacked = {}  # the same, from the receipts up to the movement at hand
        self.parts = self._receipt_parts(receipts)  # (doc type, line) -> missing part a unit
        self.coming = defaultdict(list)  # place -> overseas receipts still to come
        self.next_row = {}
        after = {}
        for m in reversed(self.rows):
            if not m.qty:
                self.next_row[m.key] = after.get(self._place(m))
                continue
            after[self._place(m)] = m
            if m.qty > 0 and (m.doc_type, m.dtl_key) in self.parts:
                self.coming[self._place(m)].append(m)

    @staticmethod
    def _place(m):
        return name_key(m.item), name_key(m.location)

    def _find(self, kind, m, doc_no=None):
        self.findings.append(Finding(kind, m.doc_type, m.doc_key, doc_no or m.doc_no, m.item, m.day))

    def _receipt_parts(self, receipts):
        """What each overseas receipt line lacks a unit. A line that moved no stock (a supplier invoice made from a
        goods receipt) lacks nothing itself."""
        moved = defaultdict(list)
        for m in self.rows:
            if m.qty > 0:
                moved[(m.doc_type, m.dtl_key)].append(m)
        parts = {}
        for receipt in receipts:
            rows = moved.get((receipt.doc_type, receipt.dtl_key))
            if not rows:
                continue
            units, cost = sum(m.qty for m in rows), sum(m.qty * m.cost for m in rows)
            lacks, item = receipt.amount - cost, name_key(rows[0].item)
            self.shares.setdefault(item, ZERO)
            if lacks < -LINE_ROUNDING or lacks > LARGEST_SHARE * cost + LINE_ROUNDING:
                self._find(LEFT_OUT, rows[0], receipt.doc_no)
                continue
            self.shares[item] = max(self.shares[item], self._share(lacks, cost))
            parts[(receipt.doc_type, receipt.dtl_key)] = lacks / units
        return parts

    @staticmethod
    def _share(part, cost):
        """The rounding of a line of a few cents can be a large share of it, so the known limit holds here too."""
        return min(max(part / cost, ZERO), LARGEST_SHARE) if cost > 0 else ZERO

    def _within_receipts(self, m, cost, part, how):
        """A part worked out from an average must stay within what the item's receipts lacked. When goods left at another
        cost than the average's, what is left can be close to nil or below it, and dividing by it could give any amount.

        An average is sound while no more of it is missing than a receipt can lack (LARGEST_SHARE), give or take a cent a
        unit. Otherwise, and for every estimate, the part stays between nil and the largest share that the item's receipts
        lacked so far. Later receipts do not count: they would change the estimates of a kept month.

        A sound average can still carry clearly more than any receipt lacked: what other sales, at the item list's cost, did
        not take with them. The amount stays, so that the total is right, but it is an estimate."""
        most = self.lacked.get(name_key(m.item), ZERO) * max(cost, ZERO)
        if how == "estimate" or not -CENT <= part <= LARGEST_SHARE * cost + CENT:
            part = min(max(part, ZERO), most)
        elif part <= CLEARLY_MORE * most + CENT:
            return part, how
        return part, how if how == IMPOSSIBLE_COST else "estimate"

    def _parcel(self, m):
        """The parcel of its order that a return came from: the one with the nearest cost, of equal ones the last."""
        parcels = self.sold.get((m.order_ref, name_key(m.item))) if m.qty > 0 and m.order_ref else None
        return min(reversed(parcels), key=lambda sale: abs(sale[0] - m.cost)) if parcels else None

    def _value_only(self, m):
        """An adjustment of value alone. The next movement out shows whether AutoCount took it into the average."""
        if not m.value:
            return
        self._find(VALUE_ONLY, m)
        pool, following = self.pools[self._place(m)], self.next_row[m.key]
        if pool.units <= 0 or impossible(m.value / pool.units):
            return
        old, new = pool.value / pool.units, (pool.value + m.value) / pool.units
        if following and following.qty < 0 and _same(old, following.cost) and not _same(new, following.cost):
            return
        self.totals["made_good"] += pool.add_value(m.value)

    def _judge(self, m, pool):
        """(cost used, missing part a unit, how) of one movement."""
        average, part = pool.average()
        last, last_part = pool.last
        base, base_part = (average, part) if average is not None else (last, last_part)
        pair = self.moved.get((m.doc_type, m.doc_key, name_key(m.item))) if m.qty > 0 else None
        sale = self._parcel(m)
        listed = self.item_costs.get(name_key(m.item))
        if impossible(m.cost):
            # Its units move at the average, and its own cost counts nowhere.
            own = pair or (sale if sale and sale[0] == m.cost else None)
            if own:
                return own[1], own[2], IMPOSSIBLE_COST
            return (base, base_part, IMPOSSIBLE_COST) if base is not None and base > 0 else (listed or ZERO, ZERO, IMPOSSIBLE_COST)
        if m.qty > 0 and (m.doc_type, m.dtl_key) in self.parts:
            return m.cost, self.parts[(m.doc_type, m.dtl_key)], "receipt"
        if m.qty > 0 and m.doc_type in ("GR", "PI"):
            return m.cost, ZERO, "other receipt"  # local, or left out: it lacks nothing that is known
        if pair:
            return m.cost, pair[2], "transfer in"
        if m.cost == 0:
            return m.cost, ZERO, "no cost"
        if sale and _same(sale[0], m.cost):
            return m.cost, sale[2], "return at the sale's cost"
        if _same(average, m.cost):
            return m.cost, part, "average"
        if _same(last, m.cost):
            return m.cost, last_part, "last average"
        if base is not None and base_part and _same(base + base_part, m.cost):
            return m.cost, ZERO, "already the full cost"
        if _same(listed, m.cost):
            return m.cost, ZERO, "item list's cost"
        if average is None:
            later = next((r for r in reversed(self.coming[self._place(m)]) if _same(r.cost, m.cost)), None)
            if later:
                return m.cost, self.parts[(later.doc_type, later.dtl_key)], "later receipt"
        if base:
            # Between the low and the full average: up to the full one. Else the same share of its own cost. walk() limits it.
            between = base < m.cost < base + base_part
            return m.cost, base + base_part - m.cost if between else base_part * m.cost / base, "estimate"
        return m.cost, ZERO, "no history"

    def walk(self):
        """Yields (movement, cost used, missing part a unit, how, what the limit cut a unit) for every movement with a quantity.
        A delivery order is no sale by itself: what was cut from it is in order_cuts, for each month that invoices it."""
        for m in self.rows:
            if m.doc_type not in KNOWN_KINDS and (m.cost or m.value):
                self._find(UNKNOWN_KIND, m)
            if not m.qty:
                self._value_only(m)
                continue
            place, pool = self._place(m), self.pools[self._place(m)]
            cost, wanted, how = self._judge(m, pool)
            part, cut = wanted, ZERO
            if how in FROM_AVERAGE:
                part, how = self._within_receipts(m, cost, wanted, how)
                if m.doc_type in REPORTED_KINDS:
                    cut = pool.cut_from_sale(m.qty, wanted, part, m.qty, month_of(m.day))
                elif m.doc_type == "DO":
                    for month, units in self.invoiced.get(m.dtl_key, {}).items():
                        self.order_cuts[(m.dtl_key, month)] = pool.cut_from_sale(m.qty, wanted, part, units, month)
            if self.coming[place] and self.coming[place][-1] is m:
                self.coming[place].pop()
            if how == IMPOSSIBLE_COST:
                self._find(IMPOSSIBLE_COST, m)
            if m.qty < 0:
                if m.doc_type == "ST":
                    self.moved[(m.doc_type, m.doc_key, name_key(m.item))] = (m.cost, cost, part)
                if m.order_ref:
                    self.sold[(m.order_ref, name_key(m.item))].append((m.cost, cost, part))
            self.totals["sold_before"] += pool.move(m.qty, cost, part)
            if how == "receipt":
                self.totals["receipts"] += m.qty * part
                self.lacked[name_key(m.item)] = max(self.lacked.get(name_key(m.item), ZERO), self._share(part, cost))
            else:
                self.totals["sold" if m.doc_type in SALE_KINDS else "other"] -= m.qty * part
            yield m, cost, part, how, cut
        self.totals["in_stock"] = sum((p.missing for p in self.pools.values()), ZERO)


def follow(movements, receipts, item_costs, links):
    """Follow what the overseas receipts lack through every stock movement.

    movements: the whole ledger, any order. receipts: overseas receipt lines. item_costs: {item: the item list's
    cost}. links: delivery order lines taken into invoices that are not cancelled, any order."""
    follower = _Follower(movements, receipts, item_costs, links)
    sales, orders = defaultdict(Sale), {}
    counts = dict.fromkeys(("followed", "estimates", "no_history"), 0)

    def add(key, units, row):
        m, cost, part, how, cut = row
        sale = sales[key]
        sale.book += units * m.cost
        sale.right += units * (cost + part)
        sale.added += units * part
        sale.impossible = sale.impossible or how == IMPOSSIBLE_COST
        share = follower.shares.get(name_key(m.item))
        if share is not None and (cut or how in ("estimate", "no history")):
            sale.estimates += how == "estimate"
            sale.no_history += how == "no history"
            given = abs(units * part)
            sale.not_followed += abs(units * cost)
            sale.could_be_off += max(given, abs(units * cost) * share - given, abs(units * cut))
        return sale

    for row in follower.walk():
        m, _, _, how, _ = row
        if m.doc_type in SALE_KINDS and name_key(m.item) in follower.shares:
            counts[{"estimate": "estimates", "no history": "no_history"}.get(how, "followed")] += 1
        if m.doc_type == "DO":
            orders[m.dtl_key] = row
        elif m.doc_type in REPORTED_KINDS:
            add(sale_key(m.doc_type, m.doc_key, m.item, m.location), -m.qty, row).doc_no = m.doc_no
    for link in links:
        if link.order_line in orders:
            row = (*orders[link.order_line][:4], follower.order_cuts.get((link.order_line, month_of(link.day)), ZERO))
            add(sale_key("IV", link.doc_key, link.item, link.location), link.units, row).doc_no = link.doc_no
    return Result(dict(sales), follower.findings, counts, follower.totals)
