"""Offline tests for the cost of goods from overseas suppliers (scripts/overseas_cost.py, #520 row 66).

Every item, price and quantity here is made up. `Book` keeps stock the way AutoCount does (one moving average per
item and location); the same events booked at the supplier's full price give the right answer to compare with.
"""

import gzip
import random
import sys
import tempfile
import unittest
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import autocount_sales_extract as ext  # noqa: E402
import overseas_cost as oc  # noqa: E402

D = Decimal
LOW = D("0.96")  # made up: the share of the supplier's price that the made-up book takes into stock
CENT = D("0.01")
START = datetime(2026, 9, 1)


def cents(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


class Book:
    """A made-up stock book. low=True books every overseas receipt below the supplier's price."""

    def __init__(self, low=True, item_costs=None, places=4):
        self.low, self.item_costs, self.places = low, item_costs or {}, places
        self.q, self.v, self.last = defaultdict(D), defaultdict(D), {}
        self.movements, self.receipts, self.links = [], [], []
        self.sold, self.n = {}, 0
        self.invoiced = {}  # invoice of a delivery order -> its day
        self.start = START  # the day of the events that follow

    # -- the average ----------------------------------------------------------------------------
    def average(self, item, loc):
        at = (item, loc)
        if self.q[at] > 0:
            return round(self.v[at] / self.q[at], self.places)
        return self.last.get(at, self.item_costs.get(item, D(0)))

    def _move(self, kind, doc, item, loc, qty, cost, ref=None, day=None):
        at, key = (item, loc), len(self.movements) + 1
        if qty > 0 and self.q[at] <= 0:
            self.q[at] += qty
            self.v[at] = self.q[at] * cost
        else:
            self.q[at] += qty
            self.v[at] += qty * cost
        if self.q[at] > 0:
            self.last[at] = round(self.v[at] / self.q[at], self.places)
        self.movements.append(oc.Movement(
            key=key, doc_type=kind, doc_key=doc, dtl_key=key, day=day or self.start + timedelta(minutes=key), item=item,
            location=loc, qty=D(qty), cost=cost, value=D(qty) * cost, order_ref=ref, doc_no="FAKE-%s-%s" % (kind, doc)))
        return key

    def _doc(self):
        self.n += 1
        return self.n

    # -- documents ------------------------------------------------------------------------------
    def overseas(self, item, qty, price, loc="HQ", kind="GR", low=None):
        """A receipt keyed at `price` a unit in S$; the book takes less than that into stock."""
        price, low = D(price), self.low if low is None else low
        cost = round(price * LOW, 6) if low else price
        doc = self._doc()
        key = self._move(kind, doc, item, loc, qty, cost)
        self.receipts.append(oc.Receipt(kind, key, price * qty, "FAKE-%s-%s" % (kind, doc)))
        return key

    def local(self, item, qty, price, loc="HQ"):
        return self._move("GR", self._doc(), item, loc, qty, D(price))

    def opening(self, item, qty, cost, loc="HQ"):
        return self._move("SA", self._doc(), item, loc, qty, D(cost))

    def sale(self, item, qty=1, loc="HQ", ref=None, kind="IV", doc=None):
        doc, cost = doc or self._doc(), self.average(item, loc)
        self._move(kind, doc, item, loc, -qty, cost, ref)
        if ref:
            self.sold[(ref, item)] = cost
        return doc

    def back(self, item, qty=1, loc="HQ", ref=None, kind="CN"):
        doc = self._doc()
        self._move(kind, doc, item, loc, qty, self.sold[(ref, item)] if ref else self.average(item, loc), ref)
        return doc

    def transfer(self, item, qty, to, loc="HQ"):
        doc, cost = self._doc(), self.average(item, loc)
        self._move("ST", doc, item, loc, -qty, cost)
        self._move("ST", doc, item, to, qty, cost)

    def value_only(self, item, value, loc="HQ"):
        """A stock adjustment with a value and no quantity."""
        self._move("SA", self._doc(), item, loc, 0, D(value))
        self.movements[-1] = self.movements[-1]._replace(value=D(value))

    def order(self, item, qty, loc="HQ"):
        """A delivery order: it moves the stock. Returns its line key for invoice()."""
        self.sale(item, qty, loc, kind="DO")
        return self.movements[-1].dtl_key

    def invoice(self, order_line, item, units, loc="HQ", day=None):
        doc = self._doc()
        self.invoiced[doc] = day or self.start
        self.links.append(oc.OrderLink(doc, item, loc, order_line, D(units), self.invoiced[doc], "FAKE-IV-%s" % doc))
        return doc

    def follow(self, receipts=None):
        return oc.follow(self.movements, self.receipts if receipts is None else receipts, self.item_costs, self.links)


def added(result, doc, item="X", loc="HQ", kind="IV"):
    """What is added to one sale, or None when there is no such sale."""
    sale = result.sales.get(oc.sale_key(kind, doc, item, loc))
    return None if sale is None else sale.added


def pair(events, **kw):
    """The same events in a low and in a right book: (low book, its result, {sale key: right part})."""
    low, right = Book(True, **kw), Book(False, **kw)
    events(low)
    events(right)
    wanted = defaultdict(D)
    for a, b in zip(low.movements, right.movements):
        if a.doc_type in ("IV", "CN", "OS"):
            wanted[oc.sale_key(a.doc_type, a.doc_key, a.item, a.location)] += -a.qty * (b.cost - a.cost)
    return low, low.follow(), wanted


class FollowTests(unittest.TestCase):
    def assert_right(self, result, wanted, off=CENT):
        for key in set(wanted) | set(result.sales):
            got = result.sales[key].added if key in result.sales else D(0)
            self.assertLessEqual(abs(got - wanted.get(key, D(0))), off, key)

    def assert_adds_up(self, result):
        t = result.totals
        self.assertEqual(cents(t["receipts"]), cents(t["sold"] + t["other"] + t["in_stock"] + t["sold_before"] + t["made_good"]))

    def kinds(self, result):
        return Counter(f.kind for f in result.findings)

    # 1
    def test_only_sales_after_the_receipt_change_and_by_the_mixed_share(self):
        book = Book()
        book.opening("X", 6, "30")
        before = book.sale("X", 2)
        book.overseas("X", 4, "50")  # 4 in at 48.00, 2.00 a unit short; 4 old units at 30.00 with nothing missing
        after = book.sale("X", 3)
        result = book.follow()
        self.assertEqual(added(result, before), 0)
        self.assertEqual(added(result, after), D("3.00"))  # 8.00 over 8 units, times 3
        self.assertEqual(result.totals["in_stock"], D("5.00"))
        self.assert_adds_up(result)

    # 2
    def test_a_local_receipt_shares_the_average_and_brings_nothing_itself(self):
        for price in ("20", "48", "49"):  # below the average, exactly on it, above it
            with self.subTest(price=price):
                book = Book()
                book.overseas("X", 5, "50")
                book.local("X", 5, price)
                sale = book.sale("X", 1)
                result = book.follow()
                self.assertEqual(result.totals["receipts"], D("10.00"))
                self.assertEqual(added(result, sale), D("1.00"))  # 10.00 over 10 units
                self.assertEqual(result.totals["in_stock"], D("9.00"))

    # 3
    def test_a_transfer_takes_the_part_to_the_shop(self):
        book = Book()
        book.opening("X", 5, "46", loc="SHOP")
        book.overseas("X", 10, "50")
        book.transfer("X", 5, "SHOP")
        shop, main = book.sale("X", 1, "SHOP", kind="OS"), book.sale("X", 1)
        result = book.follow()
        self.assertEqual(added(result, shop, loc="SHOP", kind="POS"), D("1.00"))  # half of the shop's units
        self.assertEqual(added(result, main), D("2.00"))
        self.assert_adds_up(result)

    def test_a_transfer_in_with_the_lower_key_still_comes_after_its_transfer_out(self):
        book = Book()
        book.overseas("X", 10, "50")
        book.transfer("X", 5, "SHOP")
        out, into = book.movements[-2:]
        book.movements[-2:] = [into._replace(key=out.key, day=out.day), out._replace(key=into.key)]
        shop = book.sale("X", 1, "SHOP")
        self.assertEqual(added(book.follow(), shop, loc="SHOP"), D("2.00"))

    # 4
    def test_a_return_takes_its_sales_part_or_the_averages(self):
        book = Book()
        book.overseas("X", 4, "50")
        sale = book.sale("X", 2, ref="ORDER-1")
        book.local("X", 6, "30")  # the average moves: 2 old units, 6 new, 0.50 a unit
        named, unnamed = book.back("X", 1, ref="ORDER-1"), None
        result = book.follow()
        self.assertEqual((added(result, sale), added(result, named, kind="CN")), (D("4.00"), D("-2.00")))
        unnamed = book.back("X", 1)
        result = book.follow()
        average = (D("4.00") + D("2.00")) / 9
        self.assertAlmostEqual(added(result, unnamed, kind="CN"), -average, places=6)
        self.assert_adds_up(result)

    # 5
    def test_a_sale_in_short_stock_follows_autocounts_own_cost(self):
        for full_after in (True, False):
            with self.subTest(full_after=full_after):
                book = Book(item_costs={"X": D("50")})
                early = book.sale("X", 2)  # nothing in stock: AutoCount takes the item list's cost, already the full one
                book.overseas("X", 5, "50")
                late = book.sale("X", 1)
                result = book.follow()
                self.assertEqual((added(result, early), added(result, late)), (0, D("2.00")))
                self.assertEqual(result.totals["sold_before"], D("4.00"))
                self.assertEqual(result.totals["in_stock"], D("4.00"))
                self.assert_adds_up(result)
        # Costed again by the receipt that came later: the sale is at the receipt's low cost, so it lacks the same part.
        book.movements[0] = book.movements[0]._replace(cost=book.movements[1].cost)
        result = book.follow()
        self.assertEqual(added(result, early), D("4.00"))
        self.assertEqual(result.totals["sold_before"], 0)
        self.assert_adds_up(result)

    # 6
    def test_receipts_that_lack_nothing_add_nothing(self):
        book = Book()
        book.overseas("X", 1, "9.80", low=False)  # the price as keyed is already the stock cost
        book.local("Y", 5, "30")
        sales = [(book.sale("X"), "X"), (book.sale("Y"), "Y")]
        result = book.follow()
        self.assertEqual([added(result, doc, item) for doc, item in sales], [0, 0])
        self.assertEqual((result.totals["receipts"], result.findings), (0, []))

    def test_a_supplier_invoice_that_moved_a_unit_itself_brings_its_own_part(self):
        book = Book()
        book.overseas("X", 1, "25", kind="PI")
        sale = book.sale("X")
        self.assertEqual(added(book.follow(), sale), D("1.00"))

    # 7
    def test_a_receipt_that_does_not_look_right_is_left_out_and_named(self):
        for price, cost, kept in (("50", "40", False), ("50", "52", False), ("50", "45.46", True), ("50", "50.003", True)):
            with self.subTest(price=price, cost=cost):
                book = Book()
                book.overseas("X", 5, price)
                book.movements[0] = book.movements[0]._replace(cost=D(cost))
                book.v[("X", "HQ")], book.last[("X", "HQ")] = 5 * D(cost), D(cost)
                sale = book.sale("X")
                result = book.follow()
                self.assertEqual(added(result, sale), D(price) - D(cost) if kept else 0)
                self.assertEqual(self.kinds(result), {} if kept else {oc.LEFT_OUT: 1})
                if not kept:
                    (finding,) = result.findings
                    self.assertEqual((finding.doc_no, finding.item, finding.doc_type), ("FAKE-GR-1", "X", "GR"))

    def test_the_rounding_of_a_line_of_a_few_cents_is_no_reason_to_leave_it_out(self):
        book = Book()
        book.overseas("X", 2, "0.05")  # keyed 0.10, in stock 0.09 after rounding: over the limit, but by a rounding
        book.movements[0] = book.movements[0]._replace(cost=D("0.0450"))
        book.v[("X", "HQ")], book.last[("X", "HQ")] = D("0.09"), D("0.0450")
        sale = book.sale("X", 2)
        result = book.follow()
        self.assertEqual((added(result, sale), result.findings), (D("0.01"), []))

    def test_a_receipt_line_on_two_stock_rows_is_priced_once(self):
        book = Book()
        first = book.overseas("X", 2, "50")
        second = book.overseas("X", 3, "50")
        book.movements[1] = book.movements[1]._replace(dtl_key=first, doc_key=book.movements[0].doc_key)
        receipts = [book.receipts[0]._replace(amount=D("250"))]
        self.assertNotEqual(first, second)
        sale = book.sale("X")
        result = book.follow(receipts)
        self.assertEqual((added(result, sale), result.findings), (D("2.00"), []))

    # 8
    def test_an_unknown_kind_of_movement_is_named(self):
        book = Book()
        book.overseas("X", 5, "50")
        book.sale("X", 1, kind="ZZ")
        book.sale("Y", 1, kind="YY")  # carries no cost, so it changes none
        self.assertEqual([(f.kind, f.doc_type) for f in book.follow().findings], [(oc.UNKNOWN_KIND, "ZZ")])

    def test_a_value_only_adjustment_is_named_and_never_corrects_twice(self):
        for value, left in (("6", "4"), ("10", "0"), ("25", "0")):  # part of what is missing, all of it, more than it
            with self.subTest(value=value):
                book = Book()
                book.overseas("X", 5, "50")  # 10.00 missing
                book.value_only("X", value)
                book.v[("X", "HQ")] += D(value)
                sale = book.sale("X", 1)
                result = book.follow()
                self.assertEqual(self.kinds(result), {oc.VALUE_ONLY: 1})
                self.assertEqual(added(result, sale), D(left) / 5)
                self.assertEqual(result.totals["made_good"], D(10) - D(left))
                self.assert_adds_up(result)

    def test_a_value_only_adjustment_that_autocount_did_not_average_in_changes_nothing(self):
        book = Book()
        book.overseas("X", 5, "50")
        book.value_only("X", "6")
        sale = book.sale("X", 1)  # still at the old average
        result = book.follow()
        self.assertEqual((added(result, sale), result.totals["made_good"]), (D("2.00"), 0))
        self.assertEqual(self.kinds(result), {oc.VALUE_ONLY: 1})

    def test_a_movement_with_neither_quantity_nor_value_is_not_named(self):
        book = Book()
        book.overseas("X", 5, "50")
        book.value_only("X", "0")
        self.assertEqual(book.follow().findings, [])

    # 9
    def test_a_delivery_orders_part_follows_the_units_to_each_invoice(self):
        book = Book()
        book.overseas("X", 10, "50")
        whole, pieces, never = book.order("X", 2), book.order("X", 5), book.order("X", 1)
        one = book.invoice(whole, "X", 2)
        two, three = book.invoice(pieces, "X", 1), book.invoice(pieces, "X", 4)
        lost = book.invoice(999, "X", 1)  # its order has no stock movement
        result = book.follow()
        self.assertEqual([added(result, doc) for doc in (one, two, three, lost)], [D("4.00"), D("2.00"), D("8.00"), None])
        self.assertEqual(set(result.sales), {oc.sale_key("IV", doc, "X", "HQ") for doc in (one, two, three)})
        self.assertTrue(never)
        self.assertEqual(result.totals["sold"], D("16.00"))  # the order that was never invoiced left the stock too
        self.assert_adds_up(result)

    # 10
    def test_an_impossible_cost_moves_no_other_sale_and_shows_the_average(self):
        wild = D("40000000000.12")  # made up

        def events(book, wrong=True):
            book.opening("X", 5, "30")
            book.overseas("X", 5, "50")
            docs = [book.sale("X", 1)]
            bad = book._doc()
            book._move("OS", bad, "X", "HQ", -1, book.average("X", "HQ"))
            docs += [book.sale("X", 1) for _ in range(3)]
            book._move("SA", book._doc(), "X", "HQ", 1, book.average("X", "HQ"))
            docs.append(book.sale("X", 2))
            if wrong:
                for i, m in enumerate(book.movements):
                    if m.doc_key == bad or (m.doc_type == "SA" and i > 2):
                        book.movements[i] = m._replace(cost=wild, value=m.qty * wild)
            return docs, bad

        wrong, right = Book(), Book()
        (docs, bad), (_, _) = events(wrong), events(right, wrong=False)
        a, b = wrong.follow(), right.follow()
        for doc in docs:
            self.assertAlmostEqual(added(a, doc), added(b, doc), places=4)
        key = oc.sale_key("POS", bad, "X", "HQ")
        self.assertAlmostEqual(a.sales[key].right, b.sales[key].right, places=4)  # the average, with its part
        self.assertTrue(a.sales[key].impossible and not b.sales[key].impossible)
        self.assertAlmostEqual(a.sales[key].on_top_of(wild) + wild, b.sales[key].right, places=4)
        self.assertEqual(self.kinds(a), {oc.IMPOSSIBLE_COST: 2})
        self.assertEqual({(f.doc_no, f.item) for f in a.findings if f.doc_type == "OS"}, {("FAKE-OS-%s" % bad, "X")})
        self.assertLess(abs(a.totals["sold"] + a.totals["other"]), 100)
        self.assert_adds_up(a)

    def test_an_impossible_cost_without_stock_takes_the_item_lists_cost(self):
        book = Book(item_costs={"X": D("44")})
        doc = book.sale("X", 1, kind="OS")
        book.movements[0] = book.movements[0]._replace(cost=D("5000000"))
        self.assertEqual(book.follow().sales[oc.sale_key("POS", doc, "X", "HQ")].right, D("44"))

    # 11, the part that needs no database: AutoCount corrected in full, in part, in another way, undone
    def test_the_right_cost_stays_the_same_whatever_autocount_has_corrected(self):
        def events(book, corrected=()):
            docs = []
            book.opening("X", 5, "30")
            for n in range(4):
                book.overseas("X", 6, "50", low=book.low and n not in corrected)
                docs += [book.sale("X", 2), book.sale("X", 3)]
            return docs

        right = Book(low=False)
        docs = events(right)
        wanted = {m.doc_key: -m.qty * m.cost for m in right.movements if m.doc_type == "IV"}
        for name, corrected in (("today", ()), ("some receipts", (1, 3)), ("new receipts only", (2, 3)), ("all", (0, 1, 2, 3))):
            with self.subTest(name):
                book = Book()
                self.assertEqual(events(book, corrected), docs)
                result = book.follow()
                for m in book.movements:
                    if m.doc_type == "IV":
                        self.assertLessEqual(abs(-m.qty * m.cost + added(result, m.doc_key) - wanted[m.doc_key]), CENT)
                self.assertEqual(any(cents(s.added) for s in result.sales.values()), len(corrected) < 4)
                self.assertEqual((result.counts["estimates"], result.counts["no_history"]), (0, 0))

    def test_sales_already_at_the_full_cost_get_nothing_while_the_receipts_are_still_low(self):
        low, right = Book(), Book(low=False)
        for book in (low, right):
            book.overseas("X", 6, "50")
            book.sale("X", 2)
            book.sale("X", 1)
        mixed = [b if b.doc_type == "IV" else a for a, b in zip(low.movements, right.movements)]
        result = oc.follow(mixed, low.receipts, {}, [])
        self.assertEqual([s.added for s in result.sales.values()], [0, 0])

    def test_receipts_corrected_but_sales_not_worked_out_again_show_as_estimates(self):
        low, right = Book(), Book(low=False)
        for book in (low, right):
            book.opening("X", 5, "30")
            book.overseas("X", 6, "50")
            for _ in range(4):
                book.sale("X", 1)
        mixed = [b if b.doc_type == "GR" else a for a, b in zip(low.movements, right.movements)]
        self.assertEqual(low.follow().estimate_share, 0)
        result = oc.follow(mixed, low.receipts, {}, [])
        self.assertEqual(result.counts["estimates"], 4)
        self.assertEqual(result.estimate_share, 1)

    # A part that is worked out stays between nil and the largest share that the item's receipts lacked so far
    def sold_before_the_receipt(self, listed, sold, received=10, item_costs=True):
        """Goods sell at the item list's cost while the book has no stock. Their receipt is keyed later, with the day the
        goods came, and those sales keep their cost. What is left in the book then has a cost far from the goods'."""
        book = Book(item_costs={"X": D(listed)})
        for _ in range(sold):
            book.sale("X", 1)
        book.overseas("X", received, "50")  # 48.00 a unit, 2.00 short
        book.movements[-1] = book.movements[-1]._replace(day=START - timedelta(days=1))
        return book

    def at_cost(self, book, cost):
        """Give the last movement this cost, as AutoCount might."""
        book.movements[-1] = book.movements[-1]._replace(cost=D(cost))

    def test_an_estimate_never_gets_more_than_the_receipts_lacked_nor_less_than_nothing(self):
        for listed, sold in (("53", 9), ("51", 9), ("49", 9), ("60", 7), ("54", 9)):  # the last one: average below nil
            with self.subTest(listed=listed, sold=sold):
                book = self.sold_before_the_receipt(listed, sold)
                sale = book.sale("X", 1)  # 48.00
                result = book.follow()
                self.assertGreaterEqual(added(result, sale), 0)
                self.assertLessEqual(added(result, sale), D("2.00"))
                self.assertEqual(result.counts["estimates"], 1)
                self.assert_adds_up(result)

    def test_the_amount_of_an_estimate(self):
        book = Book()
        book.opening("X", 5, "30")
        book.overseas("X", 5, "50")  # average 39.00, 1.00 of it missing
        sale = book.sale("X", 1)
        for cost, part in (("19.50", "0.50"), ("39.40", "0.60")):  # the same share; between the low and the full average
            self.at_cost(book, cost)
            self.assertEqual(added(book.follow(), sale), D(part), cost)

    def test_a_later_receipt_does_not_change_an_older_estimate(self):
        book = self.sold_before_the_receipt("53", 9)
        sale = book.sale("X", 1)
        before = added(book.follow(), sale)
        book.overseas("X", 10, "50")
        book.receipts[-1] = book.receipts[-1]._replace(amount=D("510"))  # lacks a larger share than the first one
        self.assertEqual(added(book.follow(), sale), before)
        self.assertEqual(before, D("2.00"))

    def test_a_line_of_a_few_cents_does_not_raise_the_limit_of_dear_goods(self):
        book = Book(item_costs={"X": D("53")})
        book.overseas("X", 1, "0.04", low=False)
        self.at_cost(book, "0.02")  # rounding: half of its price is missing
        book.sale("X", 1)
        self.at_cost(book, "0.02")
        for _ in range(9):
            book.sale("X", 1)
            self.at_cost(book, "53")
        book.overseas("X", 10, "50")
        book.movements[-1] = book.movements[-1]._replace(day=book.movements[1].day)
        sale = book.sale("X", 1)
        self.at_cost(book, "48")
        self.assertLessEqual(added(book.follow(), sale), D("4.80"))

    def test_a_sale_at_an_average_that_is_not_sound_keeps_to_the_limit_too(self):
        """99 of 100 units left at the item list's cost, so the last one carries 8.40 of cost and all 200.00 that the
        receipt lacked. AutoCount's cost matches that average, also for the sales in short stock after it."""
        book = self.sold_before_the_receipt("48.40", 99, received=100)
        sales = []
        for _ in range(3):
            sales.append(book.sale("X", 1))
            self.at_cost(book, "8.40")
        result = book.follow()
        for sale in sales:
            self.assertGreater(added(result, sale), 0)
            self.assertLessEqual(added(result, sale), D("8.40") * 2 / 48 + D("0.0001"))
        self.assertEqual(result.counts["estimates"], 3)  # said, not silent
        self.assert_adds_up(result)

    def test_a_sound_average_keeps_its_part_when_other_goods_left_at_the_item_lists_cost(self):
        """One unit left a little dearer without a part, so the others carry a little more than 2.00 each."""
        book = Book()
        book.overseas("X", 10, "50")
        book.item_costs["X"] = D("48.50")
        book.sale("X", 1)
        self.at_cost(book, "48.50")
        sale = book.sale("X", 9)
        self.at_cost(book, "47.9444")
        result = book.follow()
        self.assertEqual((cents(added(result, sale)), result.counts["estimates"]), (D("20.00"), 0))

    def test_an_impossible_cost_beside_an_average_below_nil_takes_the_item_lists_cost(self):
        book = self.sold_before_the_receipt("60", 9)
        sale = book.sale("X", 1)
        self.at_cost(book, "900000")
        result = book.follow()
        self.assertEqual(result.sales[oc.sale_key("IV", sale, "X", "HQ")].right, D("60"))
        self.assert_adds_up(result)

    # Rules that no other test here would miss
    def test_a_return_at_another_cost_than_its_sale_does_not_take_the_sales_part(self):
        book = Book()
        book.overseas("X", 4, "50")
        book.sale("X", 2, ref="A")  # 2.00 a unit
        book.local("X", 6, "60")
        average = book.average("X", "HQ")
        back = book.back("X", 1, ref="A")
        self.at_cost(book, average)  # AutoCount took the average instead
        result = book.follow()
        self.assertEqual(added(result, back, kind="CN"), D("-0.50"))  # 4.00 left over 8 units
        self.assertEqual(result.counts["estimates"], 0)

    def test_sales_after_the_stock_ran_out_take_the_last_average_and_are_no_estimates(self):
        book = Book()
        book.overseas("X", 2, "50")
        book.sale("X", 2)
        sale = book.sale("X", 1)
        result = book.follow()
        self.assertEqual((added(result, sale), result.counts["estimates"]), (D("2.00"), 0))

    def test_an_impossible_value_adjustment_is_named_and_changes_nothing(self):
        book = Book()
        book.overseas("X", 5, "50")
        book.value_only("X", "9000000")
        book.overseas("X", 5, "50")  # a receipt next, so no sale shows whether AutoCount took the value in
        sale = book.sale("X", 1)
        result = book.follow()
        self.assertEqual(self.kinds(result), {oc.VALUE_ONLY: 1})
        self.assertEqual((added(result, sale), result.totals["made_good"], result.counts["estimates"]), (D("2.00"), 0, 0))

    def test_a_value_taken_off_adds_nothing_to_what_is_missing(self):
        book = Book()
        book.overseas("X", 5, "50")  # 10.00 missing
        book.value_only("X", "-6")
        book.v[("X", "HQ")] -= 6
        sale = book.sale("X", 1)
        result = book.follow()
        self.assertEqual((added(result, sale), result.totals["made_good"]), (D("2.00"), 0))
        self.assert_adds_up(result)

    def test_what_is_left_when_the_stock_is_nil_counts_as_sold_before(self):
        book = Book(item_costs={"X": D("30")})
        book.overseas("X", 2, "50")
        for _ in range(2):
            book.sale("X", 1)
            self.at_cost(book, "30")  # the item list's cost: nothing is added
        result = book.follow()
        self.assertEqual((result.totals["sold"], result.totals["in_stock"], result.totals["sold_before"]), (0, 0, D("4.00")))
        self.assert_adds_up(result)

    # 12
    def test_made_up_ledgers_match_the_same_ledger_keyed_right(self):
        for seed in (7, 11, 23, 42):
            for short in (False, True):
                with self.subTest(seed=seed, short=short):
                    events, item_costs = random_events(seed, short)
                    book, result, wanted = pair(events, item_costs=item_costs)
                    self.assertGreater(sum(m.doc_type == "IV" for m in book.movements), 1300)
                    self.assert_right(result, wanted)
                    total = sum((s.added for s in result.sales.values()), D(0))
                    self.assertGreater(total, 1000)
                    self.assertLessEqual(abs(total - sum(wanted.values())), CENT)
                    self.assert_adds_up(result)

    # -- what could not be followed ---------------------------------------------------------------
    def test_only_rows_of_items_that_ever_came_from_overseas_count_as_doubtful(self):
        book = Book()
        for item in ("X", "Y"):
            book.opening(item, 5, "30")
        book.overseas("X", 5, "50")  # 2.00 on 48.00
        docs = [book.sale(item, 1) for item in ("X", "Y")]
        for i in (-2, -1):
            book.movements[i] = book.movements[i]._replace(cost=D("60"))  # nothing explains this cost
        result = book.follow()
        self.assertEqual(result.counts, {"followed": 0, "estimates": 1, "no_history": 0})
        x, y = (result.sales[oc.sale_key("IV", doc, item, "HQ")] for doc, item in zip(docs, "XY"))
        self.assertEqual((y.not_followed, y.could_be_off), (0, 0))
        self.assertEqual(x.not_followed, D("60"))
        whole = D("60") * 2 / 48  # the share the overseas receipts lack, on this sale's cost
        self.assertAlmostEqual(x.could_be_off, max(x.added, whole - x.added), places=6)

    def test_keys_ignore_case_and_outer_spaces_like_the_database(self):
        book = Book()
        book.overseas("X", 5, "50")
        doc = book.sale("X")
        book.movements[1] = book.movements[1]._replace(item="x ", location="hq")
        self.assertEqual(added(book.follow(), doc, item=" X", loc="Hq"), D("2.00"))


class ParcelTests(unittest.TestCase):
    """An order sent in two parcels at different costs: a return takes the part of its own parcel."""

    def two_parcels(self):
        book = Book()
        book.overseas("X", 2, "50")
        self.first, self.first_cost = book.sale("X", 1, ref="A"), book.average("X", "HQ")  # 48.00, 2.00 short
        book.local("X", 1, "60")
        self.second, self.second_cost = book.sale("X", 1, ref="A"), book.average("X", "HQ")  # 54.00, 1.00 short
        book.local("X", 5, "90")  # the average moves away from both
        return book

    def back_at(self, book, cost):
        doc = book.back("X", 1, ref="A")
        book.movements[-1] = book.movements[-1]._replace(cost=cost)
        return doc

    def test_a_return_takes_the_part_of_its_own_parcel(self):
        for cost, part in ((D(48), "-2.00"), (D(54), "-1.00")):
            with self.subTest(cost=cost):
                book = self.two_parcels()
                self.assertEqual((self.first_cost, self.second_cost), (48, 54))
                back = self.back_at(book, cost)
                result = book.follow()
                self.assertEqual(added(result, back, kind="CN"), D(part))
                self.assertEqual(result.counts["estimates"], 0)

    def test_parcels_of_nearly_the_same_cost_are_told_apart(self):
        """Two costs within a cent count as the same, so the nearest one decides, not the last one."""
        book = Book()
        book.overseas("X", 1, "50")
        book.sale("X", 1, ref="A")  # 48.00, 2.00 short
        book.local("X", 1, "48.01")
        book.sale("X", 1, ref="A")  # 48.01, nothing short
        back = self.back_at(book, D(48))
        self.assertEqual(added(book.follow(), back, kind="CN"), D("-2.00"))

    def test_two_parcels_of_one_cost_go_by_the_last_one(self):
        book = Book()
        book.overseas("X", 1, "50")
        book.sale("X", 1, ref="A")  # 48.00, 2.00 short
        book.local("X", 1, "48")
        book.sale("X", 1, ref="A")  # 48.00, nothing short
        back = self.back_at(book, D(48))
        self.assertEqual(added(book.follow(), back, kind="CN"), 0)

    def test_an_impossible_cost_goes_back_with_its_own_parcel(self):
        book = self.two_parcels()
        wild = D(900000)
        book.movements[1] = book.movements[1]._replace(cost=wild)  # the first parcel; it moves at the average, 48.00
        back = self.back_at(book, wild)
        sale = book.follow().sales[oc.sale_key("CN", back, "X", "HQ")]
        self.assertEqual((sale.right, sale.impossible), (-50, True))


class CouldBeOffTests(unittest.TestCase):
    """What the note's "could be off by up to" counts."""

    def one_left_of(self, early, units=100):
        """`early` units leave at the item list's cost and take no part with them, so all of it stays on what is left."""
        book = Book(item_costs={"X": D("48.40")})
        book.overseas("X", units, "50")  # 2.00 a unit short
        for _ in range(early):
            book.sale("X", 1)
            book.movements[-1] = book.movements[-1]._replace(cost=D("48.40"))
        self.average = (units * 48 - early * D("48.40")) / (units - early)
        return book

    def sell(self, book, n=1, cost=None, day=None):
        cost = round(self.average, 4) if cost is None else D(cost)
        docs = []
        for _ in range(n):
            docs.append(book.sale("X", 1))
            book.movements[-1] = book.movements[-1]._replace(cost=cost, day=day or book.movements[-1].day)
        return docs

    def off(self, result, docs):
        return sum(result.sales[oc.sale_key("IV", doc, "X", "HQ")].could_be_off for doc in docs)

    def test_what_the_limit_cuts_is_counted(self):
        book = self.one_left_of(98)  # 200.00 is missing on the 2 units left: 100.00 each
        docs = self.sell(book)
        result = book.follow()
        given = added(result, docs[0])
        self.assertAlmostEqual(given, self.average * 2 / 48, 4)
        self.assertAlmostEqual(self.off(result, docs), 100 - given, 4)
        self.assertEqual(result.counts["estimates"], 1)

    def test_one_amount_is_not_counted_again_for_every_sale(self):
        """Each sale leaves nearly all of it for the next one, but there is only one 200.00, and 18.50 of it was given."""
        book = self.one_left_of(90)
        docs = self.sell(book, 10)
        result = book.follow()
        self.assertGreaterEqual(self.off(result, docs), 200 - sum(added(result, doc) for doc in docs))
        self.assertLessEqual(self.off(result, docs), 200)

    def test_each_month_counts_all_that_can_be_missing_in_it(self):
        book = self.one_left_of(90)
        first = self.sell(book, 5)
        later = self.sell(book, 5, day=datetime(2026, 10, 5))
        result = book.follow()
        for docs in (first, later):
            self.assertGreater(self.off(result, docs), 100)
            self.assertLessEqual(self.off(result, docs), D("200.0001"))

    def test_goods_that_come_after_the_stock_ran_out_count_anew(self):
        """Three times: 10 units come 20.00 short, 9 leave without a part, and the last one gets its normal share only."""
        book, docs = Book(item_costs={"X": D("48.60")}), []
        for _ in range(3):
            book.overseas("X", 10, "50")
            for _ in range(9):
                book.sale("X", 1)
                book.movements[-1] = book.movements[-1]._replace(cost=D("48.60"))
            docs += self.sell(book, cost="42.60")
        result = book.follow()
        self.assertEqual(result.totals["sold_before"], 60 - sum(added(result, doc) for doc in docs))
        self.assertEqual(cents(self.off(result, docs)), cents(result.totals["sold_before"]))

    def test_a_transfer_does_not_use_up_what_the_sales_after_it_count(self):
        """The limit cuts a transfer too, but that is no sale of the month."""
        def off(transfer):
            book = self.one_left_of(90)
            if transfer:
                book.transfer("X", 5, "SHOP")
                book.movements[-2:] = [m._replace(cost=round(self.average, 4)) for m in book.movements[-2:]]
            docs = self.sell(book, 5)
            return self.off(book.follow(), docs)
        self.assertGreater(off(False), 100)
        self.assertGreater(off(True), 170)  # half of the units carry nearly all of it now

    def test_sales_in_short_stock_have_nothing_more_cut(self):
        book = self.one_left_of(99)
        first = self.sell(book, cost="8.40")
        book.sale("X", 5)
        book.movements[-1] = book.movements[-1]._replace(cost=D("8.40"))
        last = self.sell(book, cost="8.40")
        result = book.follow()
        self.assertGreater(self.off(result, first), 199)
        self.assertEqual(self.off(result, last), added(result, last[0]))

    def test_a_wild_estimate_counts_no_more_than_what_is_missing(self):
        """The average left is 0.40 a unit, so its share on a cost of 48.00 would be thousands of dollars."""
        book = Book(item_costs={"X": D("53.2889")})
        book.overseas("X", 10, "50")
        for _ in range(9):
            book.sale("X", 1)
            book.movements[-1] = book.movements[-1]._replace(cost=D("53.2889"))
        docs = self.sell(book, cost=48)
        result = book.follow()
        self.assertEqual(cents(added(result, docs[0])), D("2.00"))
        self.assertEqual(cents(self.off(result, docs)), D("18.00"))  # the receipt lacked 20.00 in all

    def test_a_limited_impossible_cost_counts_too(self):
        book = self.one_left_of(98)
        docs = self.sell(book, cost=900000)
        self.assertGreater(self.off(book.follow(), docs), 90)

    def test_an_average_below_what_was_there_counts_what_was_cut_off_at_nil(self):
        book = Book()
        book.overseas("X", 10, "50")
        for _ in range(9):
            book.sale("X", 1)
            book.movements[-1] = book.movements[-1]._replace(cost=D(90))  # 3.75 each: 13.75 more than came in
        book.local("X", 10, "50")
        docs = self.sell(book, cost=round(D(170) / 11, 4))
        result = book.follow()
        self.assertEqual(added(result, docs[0]), 0)
        self.assertGreater(self.off(result, docs), 1)

    def test_a_sale_that_carries_clearly_more_than_any_receipt_lacked_is_an_estimate(self):
        """10 units come 2.00 short each; those that left at the item list's cost took nothing, so the others carry more."""
        for at_list, share, estimates in ((1, D(20) / 9, 0), (3, D(20) / 7, 1), (5, D(20) / 5, 1)):
            with self.subTest(at_list=at_list):
                book = self.one_left_of(at_list, units=10)
                docs = self.sell(book)
                result = book.follow()
                self.assertEqual(cents(added(result, docs[0])), cents(share))  # the amount stays
                self.assertEqual(result.counts["estimates"], estimates)
                self.assertEqual(cents(self.off(result, docs)), cents(share) * estimates)

    def test_a_part_of_a_cent_makes_no_estimate(self):
        """Cheap goods: 0.002 a unit is missing, and the last units carry five times that, which is still a cent."""
        book = Book(item_costs={"X": D("0.22")})
        book.overseas("X", 10, "0.202", low=False)
        book.movements[-1] = book.movements[-1]._replace(cost=D("0.20"))
        for _ in range(8):
            book.sale("X", 1)
            book.movements[-1] = book.movements[-1]._replace(cost=D("0.22"))
        docs = self.sell(book, cost="0.12")
        result = book.follow()
        self.assertEqual((added(result, docs[0]), result.counts["estimates"]), (D("0.01"), 0))


class MonthOfTheInvoiceTests(unittest.TestCase):
    """The note reports a sale in the month of its invoice, so "once a month" goes by that month too (#520 rows 82 and 84).

    100 units come 2.00 short each and 90 leave at the item list's cost without a part: 200.00 is on the 10 left."""

    DEC, JAN = datetime(2026, 12, 5), datetime(2027, 1, 5)

    def setUp(self):
        self.book = Book(item_costs={"X": D("48.40")})
        self.book.start = datetime(2026, 11, 2)
        self.book.overseas("X", 100, "50")
        for _ in range(90):
            self.at(self.book.sale("X", 1), "48.40", self.book.movements[-1].day)

    def at(self, made, cost, day):
        self.book.movements[-1] = self.book.movements[-1]._replace(cost=D(cost), day=day)
        return made

    def sale(self, day, units=1):
        return self.at(self.book.sale("X", units), "44.40", day)

    def order(self, day, units=9):
        return self.at(self.book.order("X", units), "44.40", day)

    def off(self, *docs):
        result = self.book.follow()
        return sum(result.sales[oc.sale_key("IV", doc, "X", "HQ")].could_be_off for doc in docs)

    def test_an_order_without_an_invoice_does_not_use_up_what_the_months_sales_count(self):
        self.order(self.DEC)
        self.assertGreater(self.off(self.sale(self.DEC)), 170)  # as after a transfer of 9 units: 181.50

    def test_a_month_never_counts_more_than_is_missing_when_an_order_is_invoiced_in_it(self):
        line = self.order(datetime(2026, 12, 30))
        invoice = self.book.invoice(line, "X", 9, day=self.JAN)
        off = self.off(invoice, self.sale(self.JAN))
        self.assertGreater(off, 170)
        self.assertLessEqual(off, 200)

    def test_an_order_invoiced_in_another_month_leaves_the_months_own_sales_alone(self):
        """December's sale counts all that can be missing in December, and January's invoice the same for January."""
        line = self.order(self.DEC, units=5)
        invoice, sale = self.book.invoice(line, "X", 5, day=self.JAN), self.sale(self.DEC, units=5)
        for doc in (invoice, sale):
            self.assertGreater(self.off(doc), 90)
            self.assertLessEqual(self.off(doc), 200)
        self.assertGreater(self.off(invoice, sale), 200)

    def test_an_order_on_two_invoices_counts_in_each_ones_month(self):
        """20.00 a unit is missing and 1.85 is given."""
        line = self.order(self.DEC, units=9)
        first, second = self.book.invoice(line, "X", 2, day=self.DEC), self.book.invoice(line, "X", 3, day=self.JAN)
        self.assertAlmostEqual(self.off(first), 2 * D("18.15"), 4)
        self.assertAlmostEqual(self.off(second), 3 * D("18.15"), 4)

    def test_the_part_of_an_order_without_an_invoice_uses_up_nothing(self):
        line = self.order(self.DEC)
        invoice, sale = self.book.invoice(line, "X", 2, day=self.JAN), self.sale(self.JAN)
        self.assertGreater(self.off(sale), 140)
        self.assertLessEqual(self.off(invoice, sale), 200)

    def wild_order(self, *units):
        """An order of 2 where one unit is left, at an average of 0.40, so its share on a cost of 48.00 would be thousands
        of dollars. The receipt lacked 20.00 in all, and the order takes 4.00 of it along. units: those of each invoice."""
        self.book = book = Book(item_costs={"X": D("53.2889")})
        book.overseas("X", 10, "50")
        for _ in range(9):
            self.at(book.sale("X", 1), "53.2889", book.movements[-1].day)
        line = self.at(book.order("X", 2), "48", self.DEC)
        return self.off(*[book.invoice(line, "X", n, day=self.JAN) for n in units])

    def test_two_invoices_of_one_order_in_one_month_never_count_more_than_is_missing(self):
        off = self.wild_order(1, 1)
        self.assertGreater(off, 10)
        self.assertLessEqual(off, 20)

    def test_a_part_of_an_order_counts_no_more_than_what_the_whole_order_leaves_behind(self):
        self.assertAlmostEqual(self.wild_order(1), 16, 4)

    def test_what_came_after_the_missing_part_had_left_counts_in_full(self):
        """December's first sale counts 145.20. Then local goods make the average sound, a transfer takes most of the
        missing part along, and new goods come short. What is cut from the last sale is theirs."""
        self.sale(self.DEC, units=8)
        book = self.book
        self.at(book.local("X", 100, "44.40"), "44.40", self.DEC)
        book.transfer("X", 90, "SHOP")
        book.movements[-2:] = [m._replace(cost=D("44.40"), day=self.DEC) for m in book.movements[-2:]]
        self.at(book.overseas("X", 100, "50"), "48", self.DEC)
        for _ in range(110):
            self.at(book.sale("X", 1), "48.40", self.DEC)
        self.assertGreater(self.off(self.at(book.sale("X", 1), "4.40", self.DEC)), 100)

    def test_a_sale_of_several_units_counts_what_was_cut_once(self):
        sale = self.sale(self.DEC, units=4)  # 20.00 a unit wanted, 1.85 given
        self.assertAlmostEqual(self.off(sale), 80 - added(self.book.follow(), sale), 4)

    def test_two_days_of_one_month_count_what_is_missing_once(self):
        first, second = self.sale(datetime(2026, 12, 5), units=5), self.sale(datetime(2026, 12, 20), units=5)
        self.assertGreater(self.off(first, second), 170)
        self.assertLessEqual(self.off(first, second), 200)

    def test_an_order_and_its_invoice_on_other_days_of_the_sales_month_count_once_too(self):
        line = self.order(datetime(2026, 12, 3))
        invoice = self.book.invoice(line, "X", 9, day=datetime(2026, 12, 31))
        off = self.off(invoice, self.sale(datetime(2026, 12, 9)))
        self.assertGreater(off, 170)
        self.assertLessEqual(off, 200)

    def test_the_same_month_a_year_later_counts_again(self):
        self.sale(datetime(2026, 12, 5), units=5)
        self.assertGreater(self.off(self.sale(datetime(2027, 12, 5), units=5)), 170)

    def test_a_till_sale_and_a_return_count_too(self):
        """A till sale counts 18.15 a unit, as an invoice does."""
        till = self.at(self.book.sale("X", 5, kind="OS"), "44.40", self.DEC)
        self.assertAlmostEqual(self.book.follow().sales[oc.sale_key("OS", till, "X", "HQ")].could_be_off, 5 * D("18.15"), 4)
        self.setUp()
        back = self.at(self.book.back("X", 1), "44.40", self.DEC)
        self.assertGreater(self.book.follow().sales[oc.sale_key("CN", back, "X", "HQ")].could_be_off, 15)

    def test_what_is_cut_off_at_nil_counts_once_too(self):
        self.book = book = Book()
        book.overseas("X", 10, "50")
        for _ in range(9):
            self.at(book.sale("X", 1), "90", book.movements[-1].day)  # 3.75 each: 13.75 more than came in
        book.local("X", 10, "50")
        cost = round(D(170) / 11, 4)
        for _ in range(11):
            self.at(book.sale("X", 1), cost, book.movements[-1].day)
        follower = oc._Follower(book.movements, book.receipts, {}, [])
        cut = sum(cut * abs(m.qty) for m, _, _, _, cut in follower.walk())
        self.assertAlmostEqual(cut, D("13.75"), 4)


class LimitRuleTests(unittest.TestCase):
    """The limit of a part that is worked out from an average. Each test fails when one of its rules is undone."""

    SHARE = D(2) / 48  # what the receipts below lack

    def left_over(self, at_list, listed="48.40"):
        """10 units come 2.00 short; `at_list` of them leave at the item list's cost and take no part with them."""
        book = Book(item_costs={"X": D(listed)})
        book.overseas("X", 10, "50")
        for _ in range(at_list):
            book.sale("X", 1)
            book.movements[-1] = book.movements[-1]._replace(cost=D(listed))
        self.average = (480 - at_list * D(listed)) / (10 - at_list)
        return book

    def sell(self, book, cost):
        sale = book.sale("X", 1)
        book.movements[-1] = book.movements[-1]._replace(cost=D(cost))
        return sale, book.follow()

    def test_an_estimate_keeps_to_the_limit_when_the_average_lacks_less_than_a_tenth(self):
        sale, result = self.sell(self.left_over(5), 40)  # the average lacks 4.00 on 47.60
        self.assertAlmostEqual(added(result, sale), 40 * self.SHARE, 6)

    def test_an_average_that_lacks_a_little_over_a_tenth_is_not_sound(self):
        book = self.left_over(7)  # 6.67 on 47.07
        sale, result = self.sell(book, round(self.average, 4))
        self.assertAlmostEqual(added(result, sale), self.average * self.SHARE, 4)
        self.assertEqual(result.counts["estimates"], 1)

    def test_an_exact_match_never_takes_a_part_below_nil(self):
        book = Book()
        book.overseas("X", 10, "50")
        for _ in range(9):
            book.sale("X", 1)
            book.movements[-1] = book.movements[-1]._replace(cost=D(90))  # they take more than came in
        book.local("X", 10, "50")  # value -330 + 500 on 11 units
        sale, result = self.sell(book, round(D(170) / 11, 4))
        self.assertEqual(added(result, sale), 0)

    def test_a_cost_below_nil_gets_nothing(self):
        sale, result = self.sell(self.left_over(9, listed="54"), -6)  # 480 - 486
        self.assertEqual(added(result, sale), 0)

    def test_an_impossible_cost_beside_an_average_that_is_not_sound_is_named_and_limited(self):
        book = self.left_over(7)
        sale, result = self.sell(book, 900000)
        row = result.sales[oc.sale_key("IV", sale, "X", "HQ")]
        self.assertTrue(row.impossible)
        self.assertEqual([f.kind for f in result.findings], [oc.IMPOSSIBLE_COST])
        self.assertAlmostEqual(row.right, self.average * (1 + self.SHARE), 4)

    def test_the_limit_is_the_largest_share_so_far_not_the_last(self):
        book = Book()
        book.overseas("X", 10, "50")
        book.overseas("X", 1, "48", low=False)
        book.receipts[-1] = book.receipts[-1]._replace(amount=D("48.10"))  # lacks 0.10 only
        sale, result = self.sell(book, 40)
        self.assertAlmostEqual(added(result, sale), 40 * D("20.10") / 528, 6)

    def test_a_file_with_a_broken_stream_counts_as_archived(self):
        body = bytearray(gzip.compress(b"doc_type,doc_no\n" * 500, mtime=0))
        body[10] = 0xFF  # no such block type
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "x.csv.gz"
            path.write_bytes(body)
            self.assertTrue(ext.SalesExtractRun._has_added_cost(path))


def random_events(seed, short):
    """About 1,500 sales of 40 made-up items: overseas and local receipts, transfers, returns, opening stock."""
    R = random.Random(seed)
    items = ["I%d" % i for i in range(40)]
    item_costs = {i: D(R.randint(500, 9000)) / 100 for i in items}
    onhand, steps, sales = Counter(), [], []
    for i in items:
        if R.random() < .6:
            n = R.randint(2, 20)
            steps.append(("opening", i, n, item_costs[i]))
            onhand[i, "HQ"] += n
    for n in range(2300 if short else 3600):
        i, x, loc = R.choice(items), R.random(), R.choice(["HQ", "A", "B"])
        if x < .06:
            units = R.randint(10, 50)
            price = (item_costs[i] * R.randint(90, 115) / 100).quantize(D("0.0001"))
            steps.append(("overseas" if R.random() < .7 else "local", i, units, price))
            onhand[i, "HQ"] += units
        elif x < .25:
            units, to = R.randint(1, 8), loc if loc != "HQ" else "A"
            if onhand[i, "HQ"] >= units:
                steps.append(("transfer", i, units, to))
                onhand[i, "HQ"] -= units
                onhand[i, to] += units
        elif x < .32 and sales:
            ref, item, at, units = sales.pop(R.randrange(len(sales)))
            steps.append(("back", item, units, at, ref))
            onhand[item, at] += units
        else:
            units = R.randint(1, 3)
            if short or onhand[i, loc] >= units:
                steps.append(("sale", i, units, loc, "ORDER-%d" % n))
                onhand[i, loc] -= units
                sales.append(("ORDER-%d" % n, i, loc, units))

    def play(book):
        for name, *args in steps:
            getattr(book, name)(*args)
    return play, item_costs


if __name__ == "__main__":
    unittest.main()
