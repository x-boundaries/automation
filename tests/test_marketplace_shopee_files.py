"""Offline tests for Shopee's own two files as an extra check beside SiteGiant (marketplace_shopee_files.py).

Every order number, item code and price here is made up. The files have the sheets and columns of Shopee's real
exports, and every test runs the real monthly command over them unless it says otherwise.
"""

import sys
import unittest
import zipfile
from datetime import date
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_shopee_files as shopee_files  # noqa: E402
import marketplace_statements as ms  # noqa: E402
import test_marketplace_match as base  # noqa: E402
import test_marketplace_sales as sales_tests  # noqa: E402

CLOSED = sales_tests.ClosedReturnTest.CLOSED
NOT_CLEAR = "Shopee's own files do not show clearly what it took back after the payout: still in net sales"
ROUGH = sales_tests.sales.ESTIMATE
NO_GOODS = "the return is an estimate: what Shopee took back fits no goods, so it counts as the same part of the sale"
WALLET = "Wallet adjustment for order {} due to Return/Refund after escrow release"
PART = "(MP) Deduction (Return Refund) for order {} ; Partial Quantity Return Refund Change of mind"
HANDLING = "(MP) Returns Quality Check Handling Fee for order {}"
COMMISSION = "Deduction of Affiliate Marketing Solution commission fee for Order {}"
GIVEN_BACK = "(MP) Refund (Return & Refund) for order {}"
LOST = "Compensation as Parcel was Lost"
# What the Income workbook's Adjustment sheet calls the same line: (type, reason).
ON_INCOME = {
    WALLET: (base.REFUND_AFTER, ""), PART: (base.COMPENSATION, PART), HANDLING: (base.COMPENSATION, HANDLING),
    COMMISSION: ("BD Marketing", ""), GIVEN_BACK: (base.COMPENSATION, GIVEN_BACK), LOST: (LOST, ""),
}
BALANCE_HEADER = ["Date", "Transaction Type", "Description", "Order ID", "Money Direction", "Amount", "Status", "Balance After Transactions"]


class OwnFilesCase(sales_tests.ConfirmedCase):
    """November, read at the end of January. Shopee's own files go to 30 January, so 29 January is their last full day."""

    THREE = (("SKU-A", 1, 10900), ("SKU-B", 1, 10900), ("SKU-C", 1, 10900))
    CHECKED = "checked against Shopee's own files up to 29 January 2027"

    def setUp(self):
        super().setUp()
        self.period = ("2026-11-01", "2027-01-30")
        self.lines_out = []  # of the balance report: (day, type, description, order, cents)

    # --- Shopee's own files. Cents with GST.
    def released(self, order, payout, paid=None, day="2026-11-20", created="2026-11-10", **amounts):
        """The payout of an order, in both files. `paid` is what the buyer paid."""
        amounts = amounts or {"price": payout}
        row = self.shopee_order(order, created=created, paid=day, **amounts)
        row.append(base.money(payout if paid is None else paid))
        self.lines_out.append((day, "Order Income", f"Income from Order #{order}", order, payout))

    def adjusted(self, order, cents, text=WALLET, day="2026-12-05", files=("income", "balance")):
        """Something Shopee booked for the order after the payout."""
        if "income" in files:
            kind, reason = ON_INCOME[text]
            self.adjust(order, cents, kind, reason, day=day)
        if "balance" in files:
            self.lines_out.append((day, "Adjustment", text.format(order), order, cents))

    def income_file(self, name="income.xlsx", period=None, **options):
        path = self.dir / name
        self.income_workbook(path, period=period, income=[[*base.SHOPEE_HEADER, "Amount Paid By Buyer"], *self.shopee], **options)
        return path

    def balance_file(self, name="balance.xlsx", period=None, rows=None, sheet="Transaction Report", header=BALANCE_HEADER, start=5000, more_sheets=()):
        """Shopee's balance report: newest line first, each with the balance after it."""
        first, last = period or self.period
        lines, balance = [], start
        for day, kind, text, order, cents in sorted(self.lines_out if rows is None else rows, key=lambda line: line[0]):
            balance += cents
            lines.append([f"{day} 10:00:00", kind, text, order or "-", "Money In" if cents > 0 else "Money Out", base.money(cents),
                          "Transaction Completed", base.money(balance)])
        total = lambda wanted: base.money(sum(ms.to_cents(line[5], "") for line in lines if line[4] == wanted))  # noqa: E731
        count = lambda wanted: str(sum(line[4] == wanted for line in lines))  # noqa: E731
        base.write_xlsx(path := self.dir / name, {sheet: [
            ["Report"], [""], ["Account Info"], ["Username (Seller)", "fake"], ["From", first], ["To", last], ["Summary", "", "", "", "$", "Currency", "No. of Transactions"],
            ["Total Money In", "", "", "", total("Money In"), "SGD", count("Money In")], ["Total Money Out", "", "", "", total("Money Out"), "SGD", count("Money Out")],
            ["Transaction Details"], header, *reversed(lines)], **{name: [["x"]] for name in more_sheets}})
        return path

    def run_own(self, *files, out="out", **options):
        """Run with both of Shopee's files, or with `files`."""
        self.run_sales(out, more=("--shopee-files", *map(str, files or (self.income_file(), self.balance_file()))), **options)

    # --- orders
    def three_items(self, listed=None):
        """Three jackets of 109.00. Shopee paid 270.00 of 327.00; the rest are its fees."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, commission=5700)
        self.released(self.ORDER, 27000, paid=32700, price=32700, commission=-5700)
        if listed:
            self.came_back(self.ORDER, "SKU-A", status=listed)

    def sentence(self, month="2026-11"):
        return self.month_row("Shopee", month)["Shopee's own files"]

    def own(self, order=None):
        """The order's line in the table of what Shopee's own files showed: (cents taken back, what it is, taken off net sales)."""
        rows = [r for r in self.table("shopee_own_files.csv", None) if r["Order number"] == (order or self.ORDER)]
        return [(r["Shopee took back incl GST"], r["What it is"], r["Taken off net sales ex GST"]) for r in rows]


class WithoutFilesTest(OwnFilesCase):
    """SiteGiant stays the source: without Shopee's files a month closes by the same rules, and says it was not checked."""

    def test_a_month_is_confirmed_and_says_that_it_was_not_checked(self):
        self.three_items()
        self.run_sales()
        self.assertEqual(self.lines(), [("Net sales", "400.00", "Confirmed")])
        self.assertEqual(self.sentence(), "not checked against Shopee's own files: none were given")
        self.assertIn("2026-11 Shopee: Confirmed\n  not checked against Shopee's own files: none were given\n", self.stdout)
        self.assertEqual(self.month_row("Lazada")["Shopee's own files"], "")

    def test_a_closed_return_holds_its_order_by_name_and_amount(self):
        self.three_items("CLOSED")
        self.run_sales()
        self.assertEqual((self.mark(), self.not_final("Shopee")), (("Provisional", CLOSED), {CLOSED: ("still in", 1, "300.00")}))
        self.assertIn("  1 order waits for Shopee's own files past its return time: ..0001; the amount is in not_final.csv\n", self.stdout)


class ControlTotalTest(OwnFilesCase):
    """Shopee's income file and its balance report must say the same per order."""

    def test_two_files_that_agree_are_the_check(self):
        self.three_items()
        self.run_own()
        self.assertEqual((self.sentence(), self.lines()), (self.CHECKED, [("Net sales", "400.00", "Confirmed")]))
        self.assertIn(f"  {self.CHECKED}\n", self.stdout)

    def test_a_difference_is_named_and_the_check_is_not_done(self):
        self.three_items()
        self.lines_out[0] = (*self.lines_out[0][:4], 26999)
        self.run_own()
        self.assertEqual(self.sentence(), "not checked against Shopee's own files: the income file and the balance report differ on 1 order (..0001)")
        self.assertEqual(self.own(), [("", "Shopee's two files differ: 270.00 in the income file, 269.99 in the balance report", "")])
        self.assertEqual(self.lines()[0][2], "Confirmed")

    def test_two_differences_that_cancel_out_are_still_named(self):
        self.released("2611FAKE000002", 1000)
        self.released("2611FAKE000003", 1000)
        self.lines_out = [(*line[:4], cents) for line, cents in zip(self.lines_out, (999, 1001))]
        self.run_own()
        self.assertIn("differ on 2 orders (..0002, ..0003)", self.sentence())

    def test_a_deduction_that_only_one_file_has_still_counts(self):
        """Also beside another one that both have."""
        for has in ("balance", "income"):
            with self.subTest(has=has):
                self.setUp()
                self.three_items()
                self.adjusted(self.ORDER, -9000, PART, files=("income", "balance"))
                self.adjusted(self.ORDER, -9000, PART, day="2026-12-08", files=(has,))
                self.run_own()
                self.assertEqual((self.own()[0][0], self.result(self.ORDER)[1], self.mark()), ("180.00", "100.00", ("Confirmed", "")))

    def test_a_deduction_means_the_same_from_either_file(self):
        """Every kind there is, and one that nobody has seen yet. The net sale and the mark never depend on which file was given."""
        new = "Brand new deduction for order {}"
        kinds = [(WALLET, -9285), (PART, -16200), (HANDLING, -447), (COMMISSION, -668), (LOST, 5000), (new, -9000), (LOST, -5000), (GIVEN_BACK, -5000)]
        held = {(new, -9000), (LOST, -5000), (GIVEN_BACK, -5000)}
        for text, cents in kinds:
            found = {}
            for files in (("income",), ("balance",), ("income", "balance")):
                self.setUp()
                self.shopee_sold(self.ORDER, 32700, items=self.THREE, commission=5700, ams=2700)
                self.released(self.ORDER, 24300, price=32700, commission=-5700, ams=-2700)
                kind, reason = ON_INCOME.get(text, ("Brand new kind", ""))
                self.adjust(self.ORDER, cents, kind, reason, day="2026-12-05")
                self.lines_out.append(("2026-12-05", "Adjustment", text.format(self.ORDER), self.ORDER, cents))
                self.run_own(*[{"income": self.income_file, "balance": self.balance_file}[file]() for file in files])
                found[files] = self.result(self.ORDER)[1], self.mark(), [row[:2] for row in self.own()]
            with self.subTest(text=text, cents=cents):
                self.assertEqual(len({str(result) for result in found.values()}), 1, found)
                self.assertEqual(self.mark()[0], "Provisional" if (text, cents) in held else "Confirmed")

    def test_one_deduction_with_two_dates_is_not_two(self):
        """The totals agree, so only the lines tell. Which day is right is not known: the order is held, and the check is not done."""
        self.three_items()
        self.adjusted(self.ORDER, -9285, files=("income",))
        self.adjusted(self.ORDER, -9285, day="2026-12-06", files=("balance",))
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("300.00", ("Provisional", NOT_CLEAR)))
        self.assertIn("the income file and the balance report differ on 1 order (..0001)", self.sentence())
        self.assertEqual(self.own()[1], ("", "Shopee's two files differ: the same total, but not the same lines", ""))

    def test_one_deduction_that_the_other_file_has_in_two_lines_is_not_two(self):
        self.three_items()
        self.adjusted(self.ORDER, -18000, PART, files=("income",))
        for _ in range(2):
            self.adjusted(self.ORDER, -9000, PART, files=("balance",))
        self.run_own()
        self.assertEqual((self.own()[0][0], self.mark()), ("180.00", ("Provisional", NOT_CLEAR)))

    def test_a_date_that_moves_over_the_last_day_of_the_files_is_not_two_either(self):
        self.three_items()
        self.adjusted(self.ORDER, -9285, day="2027-01-29", files=("income",))
        self.adjusted(self.ORDER, -9285, day="2027-01-30", files=("balance",))
        self.run_own()
        self.assertEqual((self.own()[0][0], self.mark()), ("92.85", ("Provisional", NOT_CLEAR)))

    def test_a_late_charge_with_two_dates_does_not_hold_its_order(self):
        """The files differ, and the check says so. But a handling fee is no part of the sale, whatever its day."""
        self.three_items()
        self.adjusted(self.ORDER, -447, HANDLING, files=("income",))
        self.adjusted(self.ORDER, -447, HANDLING, day="2026-12-06", files=("balance",))
        self.run_own()
        self.assertNotIn(NOT_CLEAR, self.mark())
        self.assertEqual(self.result(self.ORDER)[1], "300.00")
        self.assertIn("differ on 1 order (..0001)", self.sentence())

    def test_each_file_can_know_a_deduction_that_the_other_does_not(self):
        """An unknown line of the same day and amount is the same line, so nothing contradicts."""
        self.three_items()
        kind, reason = ON_INCOME[PART]
        for day, cents, in_income, in_balance in (("2026-12-05", -9000, (kind, reason), "Brand new for order {}"), ("2026-12-06", -18000, ("Brand new kind", ""), PART)):
            self.adjust(self.ORDER, cents, *in_income, day=day)
            self.lines_out.append((day, "Adjustment", in_balance.format(self.ORDER), self.ORDER, cents))
        self.run_own()
        self.assertEqual(self.result(self.ORDER)[1], "0.00")
        self.assertNotIn(NOT_CLEAR, self.mark())

    def test_each_file_can_have_a_deduction_of_days_that_the_other_does_not_cover(self):
        """That is no contradiction: both count."""
        self.three_items()
        self.adjusted(self.ORDER, -9285, day="2026-11-25", files=("income",))
        self.adjusted(self.ORDER, -9285, day="2026-12-22", files=("balance",))
        self.run_own(self.income_file(period=("2026-11-01", "2026-12-15")), self.balance_file(period=("2026-12-01", "2027-01-30")))
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", ("Confirmed", "")))

    def test_income_files_that_do_not_go_together_lose_no_deduction(self):
        """The same payout has two amounts, so the check is not done. The deduction in one of them was read all the same."""
        self.three_items()
        first = self.income_file("first.xlsx")
        self.shopee.clear()
        self.released(self.ORDER, 26000, price=32700, commission=-6700)
        self.adjusted(self.ORDER, -9000, PART)
        self.run_own(first, self.income_file("second.xlsx"))
        self.assertIn("two different payouts", self.sentence())
        self.assertEqual(self.own()[0][0], "90.00")

    def test_a_line_that_only_one_file_has_is_a_difference(self):
        for lacks in ("income", "balance"):
            with self.subTest(lacks=lacks):
                self.setUp()
                self.three_items()
                self.adjusted(self.ORDER, -447, HANDLING, files={"income", "balance"} - {lacks})
                self.run_own()
                self.assertIn("differ on 1 order", self.sentence())

    def test_a_handling_fee_with_two_dates_does_not_hold_a_refund_that_both_files_agree_on(self):
        self.three_items()
        self.adjusted(self.ORDER, -9285)
        self.adjusted(self.ORDER, -447, HANDLING, files=("income",))
        self.adjusted(self.ORDER, -447, HANDLING, day="2026-12-06", files=("balance",))
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Confirmed", "")))
        self.assertIn("differ on 1 order (..0001)", self.sentence())

    def test_a_refund_with_two_dates_beside_a_fee_that_both_files_agree_on_is_held(self):
        self.three_items()
        self.adjusted(self.ORDER, -447, HANDLING)
        self.adjusted(self.ORDER, -9285, files=("income",))
        self.adjusted(self.ORDER, -9285, day="2026-12-06", files=("balance",))
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("300.00", ("Provisional", NOT_CLEAR)))

    def test_a_fee_that_only_one_file_can_name_is_no_second_line(self):
        self.three_items()
        self.adjusted(self.ORDER, -447, HANDLING, files=("balance",))
        self.adjust(self.ORDER, -447, "Brand new kind", "", day="2026-12-05")
        self.run_own()
        self.assertNotIn(NOT_CLEAR, self.mark())

    def test_the_last_day_of_the_files_does_not_count(self):
        """A file downloaded during its last day lacks what came later that day."""
        self.three_items()
        self.lines_out.append(("2027-01-30", "Order Income", "Income from Order #2701FAKE000001", "2701FAKE000001", 500))
        self.run_own()
        self.assertEqual(self.sentence(), self.CHECKED)

    def test_only_days_that_both_files_cover_count(self):
        self.three_items()
        self.run_own(self.income_file(), self.balance_file(period=("2026-11-12", "2027-01-30")))
        self.assertEqual(self.sentence(), "not checked against Shopee's own files: they start on 12 November 2026, after the month began")

    def test_one_file_alone_is_no_check(self):
        self.three_items()
        for file, lacks in ((self.income_file, "the balance report is missing"), (self.balance_file, "the income file is missing")):
            with self.subTest(lacks):
                self.run_own(file(), out=lacks)
                self.assertEqual(self.sentence(), f"not checked against Shopee's own files: {lacks}")

    def test_lines_without_an_order_belong_to_no_order(self):
        self.three_items()
        self.lines_out += [("2026-12-01", "Withdrawals", "Withdrawal", "", -20000), ("2026-12-02", "Seller Balance Payment", "Top up to Buyer Wallet", "", -100),
                           ("2026-12-03", "Adjustment", "(MP) This is a reimbursement for co-sharing voucher", "", 2500)]
        self.run_own()
        self.assertEqual(self.sentence(), self.CHECKED)


class SheetWithoutFiguresTest(OwnFilesCase):
    def test_what_is_in_the_sheet_that_splits_the_service_fee_never_stops_the_file(self):
        """No figure comes from it. The checks on the files (marketplace_checks.py) say what is odd there."""
        self.three_items()
        header, row = ["Sequence No.", "Order ID", "Example Programme", "Currency"], ["1", self.ORDER, "-1.00", "SGD"]
        for n, options in enumerate(({"programmes": [header, row]}, {"programmes": [header[2:], row[2:]]}, {"sheets": ("Service Fee Details",)})):
            with self.subTest(options):
                self.run_own(self.income_file(**options), self.balance_file(), out=f"out{n}")
                self.assertEqual(self.sentence(), self.CHECKED)

    def test_also_when_it_is_damaged(self):
        self.three_items()
        path, whole = self.income_file(), self.dir / "whole.xlsx"
        path.rename(whole)
        with zipfile.ZipFile(whole) as old, zipfile.ZipFile(path, "w") as new:
            for name in old.namelist():
                new.writestr(name, b"<worksheet>" if name == "xl/worksheets/sheet2.xml" else old.read(name))
        self.assertIn("the sheet Service Fee Details cannot be read", ms.read_shopee([path]).changed[-1])
        self.run_own(path, self.balance_file())
        self.assertEqual(self.sentence(), self.CHECKED)


class WholeMonthTest(OwnFilesCase):
    """The monthly statement, a PDF, is made after the month ended. When its total agrees, the last day of the files is whole."""

    def setUp(self):
        super().setUp()
        self.three_items()
        self.period = ("2026-11-01", "2026-11-30")

    def statement(self, total, days=("2026-11-01", "2026-11-30"), name="monthly_report_20261101.pdf"):
        """What the statement says is read by marketplace_statements.py; test_marketplace_month_files.py has its tests."""
        (self.dir / name).write_bytes(b"%PDF fake " + name.encode("ascii"))
        said = ms.IncomeStatement(*map(date.fromisoformat, days), total) if isinstance(total, int) else total
        patch = mock.patch.object(ms, "read_shopee_statement", side_effect=said if isinstance(said, Exception) else lambda path: said)
        patch.start()
        self.addCleanup(patch.stop)
        return self.dir / name

    def test_the_last_day_counts_and_the_next_month_starts_on_the_first(self):
        self.run_own(self.income_file(), self.balance_file(), self.statement(27000), out="first")
        self.assertEqual(self.sentence(), "checked against Shopee's own files up to 30 November 2026")
        self.export_number += 1
        self.shopee, self.lines_out, self.period = [], [], ("2026-12-01", "2027-01-30")
        self.released("2612FAKE000001", 500, day="2027-01-02")
        self.run_own(out="second", previous="first", fill=False)
        self.assertEqual(self.sentence(), self.CHECKED)

    def test_without_it_the_last_day_does_not_count(self):
        self.run_own()
        self.assertEqual(self.sentence(), "checked against Shopee's own files up to 29 November 2026")

    def test_another_total_is_said_and_the_check_is_not_done(self):
        self.run_own(self.income_file(), self.balance_file(), self.statement(27001))
        self.assertEqual(self.sentence(), "not checked against Shopee's own files: the monthly statement of November 2026 and the balance report have another total")

    def test_a_statement_that_cannot_be_read_is_said(self):
        self.run_own(self.income_file(), self.balance_file(), self.statement(ms.StatementError("no program for the PDF")))
        self.assertEqual(self.sentence(), "not checked against Shopee's own files: no program for the PDF")

    def test_a_statement_of_another_month_closes_nothing(self):
        for name, days, first in (("before", ("2026-10-01", "2026-10-31"), "2026-11-01"), ("not whole", ("2026-11-01", "2026-11-30"), "2026-11-10")):
            with self.subTest(name):
                files = self.income_file(), self.balance_file(period=(first, "2026-11-30")), self.statement(27000, days)
                self.assertEqual(shopee_files.read(files, shopee_files.ShopeeFiles()).last, date(2026, 11, 29))


    def last(self, *statement):
        return shopee_files.read((self.income_file(), self.balance_file(), self.statement(*statement)), shopee_files.ShopeeFiles()).last

    def test_a_statement_of_an_earlier_month_that_the_files_cover_too(self):
        self.period = ("2026-10-01", "2026-11-30")
        self.assertEqual(self.last(0, ("2026-10-01", "2026-10-31")), date(2026, 11, 29))

    def test_the_total_is_the_order_income_of_its_month_only(self):
        self.adjusted(self.ORDER, -700, day="2026-11-25")
        self.released("2610FAKE000009", 900, day="2026-10-20")
        self.period = ("2026-10-01", "2026-11-30")
        self.assertEqual(self.last(27000), date(2026, 11, 30))


class NotDoneTest(OwnFilesCase):
    """Anything unknown or missing makes the check not done, with its reason. It never stops the month."""

    def check(self, reason, *files, net="400.00"):
        self.run_own(*files, out=f"out {len(list(self.dir.iterdir()))}", fill=False)
        self.assertIn("not checked against Shopee's own files: ", self.sentence())
        self.assertIn(reason, self.sentence())
        self.assertEqual(self.lines()[0][1:], (net, "Confirmed"))

    def setUp(self):
        super().setUp()
        self.three_items()
        self.every_day()

    def balance_book(self):
        return [list(cells.values()) for cells in ms._workbook_rows(self.balance_file("full.xlsx"), lambda book: "Transaction Report")]

    def test_missing_days_between_two_files(self):
        for one, two, text in ((self.income_file, self.balance_file, "income file"), (self.balance_file, self.income_file, "balance report")):
            with self.subTest(text):
                parts = [one(f"{text} {n}.xlsx", period=period) for n, period in enumerate((("2026-11-01", "2026-12-04"), ("2026-12-07", "2027-01-30")))]
                self.check(f"no {text} covers 5 December 2026 to 6 December 2026", *parts, two())

    def test_files_that_touch_or_overlap_leave_no_gap(self):
        """A line that is in two files counts once."""
        for one, two in ((self.income_file, self.balance_file), (self.balance_file, self.income_file)):
            for first in ("2026-12-04", "2026-12-05"):
                with self.subTest(one=one.__name__, first=first):
                    parts = [one(f"part {n}.xlsx", period=period) for n, period in enumerate((("2026-11-01", "2026-12-04"), (first, "2027-01-30")))]
                    self.run_own(*parts, two(), out=f"{one.__name__} {first}", fill=False)
                    self.assertEqual(self.sentence(), self.CHECKED)

    def test_the_same_file_twice(self):
        income, copy = self.income_file(), self.dir / "copy.xlsx"
        copy.write_bytes(income.read_bytes())
        self.check("copy.xlsx is the same file as income.xlsx", income, copy, self.balance_file())

    def test_an_unknown_sheet(self):
        self.check("New money", self.income_file(sheets=("New money",)), self.balance_file())
        self.check("More money", self.income_file(), self.balance_file(more_sheets=("More money",)))

    def test_an_unknown_column_in_the_balance_report(self):
        self.check("not the columns of a balance report", self.income_file(), self.balance_file(header=[*BALANCE_HEADER, "Something new"]))

    def test_an_unknown_transaction_type(self):
        self.lines_out.append(("2026-12-01", "New kind", "Something", "", -100))
        self.check("unknown line 'New kind'", self.income_file(), self.balance_file())

    def test_a_transaction_that_is_not_completed(self):
        self.lines_out.append(("2026-11-21", "Withdrawals", "Withdrawal", "", -20000))
        book = self.balance_book()
        next(row for row in book if row[1:2] == ["Withdrawals"])[6] = "Pending"
        base.write_xlsx(path := self.dir / "pending.xlsx", {"Transaction Report": book})
        self.check("unknown line 'Withdrawals', 'Withdrawal' with status 'Pending'", self.income_file(), path)

    def test_a_line_that_was_taken_out_of_the_balance_report(self):
        """In the middle it leaves a jump in the balance. At the start or the end only the report's own totals tell."""
        self.lines_out += [("2026-11-21", "Withdrawals", "Withdrawal", "", -20000), ("2026-11-22", "Withdrawals", "Withdrawal", "", -500)]
        for line, reason in ((1, "the balance after each line does not add up"), (0, "do not add up to the report's own totals")):
            with self.subTest(reason):
                book = self.balance_book()
                del book[next(n for n, row in enumerate(book) if row[:1] == ["Date"]) + 1 + line]
                base.write_xlsx(path := self.dir / f"short {line}.xlsx", {"Transaction Report": book})
                self.check(reason, self.income_file(), path)

    def test_a_file_that_is_no_workbook(self):
        broken = self.dir / "broken.xlsx"
        broken.write_text("not a workbook", encoding="utf-8")
        self.check("broken.xlsx: not a readable workbook", self.income_file(), self.balance_file(), broken)

    def test_an_unknown_adjustment_of_an_order_holds_that_order(self):
        """What it means is not known, so it is named and never guessed."""
        self.lines_out.append(("2026-12-05", "Adjustment", f"Brand new deduction for order {self.ORDER}", self.ORDER, -1090))
        self.run_own(fill=False)
        self.assertIn("unknown line 'Adjustment', 'Brand new deduction for order ..'", self.sentence())
        self.assertNotIn(self.ORDER, self.sentence())
        self.assertEqual(self.mark(), ("Provisional", NOT_CLEAR))
        self.assertEqual((self.sale(self.ORDER)["SiteGiant net sale ex GST"], self.not_final("Shopee")), ("300.00", {NOT_CLEAR: ("still in", 1, "12.11")}))  # with the fees on it

    def test_an_unknown_adjustment_of_the_income_file_is_named(self):
        self.adjust(self.ORDER, -9000, "Brand new kind", "", day="2026-12-05")
        self.run_own()
        self.assertIn("unknown adjustment 'Brand new kind'", self.sentence())

    def test_a_deduction_that_was_read_counts_all_the_same(self):
        self.adjusted(self.ORDER, -18000, PART)
        parts = [self.income_file(f"{n}.xlsx", period=period) for n, period in enumerate((("2026-11-01", "2026-12-14"), ("2026-12-20", "2027-01-30")))]
        self.check("no income file covers", *parts, self.balance_file(), net="200.00")


class DeductionTest(OwnFilesCase):
    """Money Shopee took back after the payout, which SiteGiant does not show."""

    PART_TAKEN = "taken back by Shopee, not shown in SiteGiant: taken off net sales"

    def test_as_much_as_an_earlier_refund_left_is_not_certain(self):
        """It can be all of the rest, or a dear item and something for the parcel: nobody knows which goods were left."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, refund=-30000)
        self.released(self.ORDER, 2700, price=32700, refund=-30000)
        self.adjusted(self.ORDER, -3000)
        self.is_rough_at("0.00")

    def is_rough_at(self, net):
        """It counts, but the amount does not tell for certain how much of the sale it was. Newer files can still say more, so the
        order is held until they go past its return time. Then it settles, and still says why (INT-AUT520-024, #520 row 116)."""
        self.period = ("2026-11-01", "2026-12-10")
        self.run_own(out="early")
        self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.own()[0][1]), (net, ("Provisional", ROUGH), self.PART_TAKEN))
        self.period = ("2026-11-01", "2027-01-30")
        self.settles_at(net)
        self.assertIn(NO_GOODS, self.sale(self.ORDER)["Note"])

    def settles_at(self, net):
        """Where SiteGiant does not show it, Shopee's file is right: it counts, and it does not hold the order (INT-AUT520-024)."""
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.own()[0][1]), (net, ("Confirmed", ""), self.PART_TAKEN))
        self.assertIn("taken back by Shopee, not shown in SiteGiant", self.sale(self.ORDER)["Note"])

    def test_a_part_quantity_return_takes_its_share_out(self):
        """Two of three equal items: Shopee takes back two thirds of what it paid. The list calls the return closed."""
        self.three_items("CLOSED")
        self.adjusted(self.ORDER, -18000, PART)
        self.run_own()
        self.assertEqual((self.result(self.ORDER), self.mark()), (("return not booked", "100.00", "-200.00"), ("Confirmed", "")))
        self.assertEqual(self.own(), [("180.00", self.PART_TAKEN, "200.00")])
        self.assertIn("taken back by Shopee, not shown in SiteGiant -200.00", self.sale(self.ORDER)["Note"])
        step = next(s for s in self.report()["steps"] if s["step"] == "difference")
        self.assertEqual((step["says"], step["cents"], step["orders"]), ("taken back by Shopee, not shown in SiteGiant", -21800, 1))
        self.assertEqual(self.sentence(), self.CHECKED)

    def test_a_share_that_fits_no_goods_counts_as_the_same_part_of_the_sale(self):
        for cents, net in ((-13500, "150.00"), (-9720, "192.00")):  # half of three items; a little more than one
            with self.subTest(cents):
                self.setUp()
                self.three_items()
                self.adjusted(self.ORDER, cents, PART)
                self.settles_at(net)

    def test_everything_that_was_left_after_a_refund_is_taken_out(self):
        """The report has a refund for one item. Later Shopee takes back all it had paid for the rest."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, refund=-10900, commission=3800)
        self.released(self.ORDER, 18000, price=32700, refund=-10900, commission=-3800)
        self.adjusted(self.ORDER, -18000, PART)
        self.run_own()
        self.assertEqual((self.result(self.ORDER), self.mark()), (("return not booked", "0.00", "-300.00"), ("Confirmed", "")))

    def test_a_part_of_what_was_left_after_a_refund_counts_as_that_part(self):
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, refund=-10900, commission=3800)
        self.released(self.ORDER, 18000, price=32700, refund=-10900, commission=-3800)
        self.adjusted(self.ORDER, -4500, PART)  # nobody knows which goods were left, so no price is looked for
        self.settles_at("150.00")

    def test_what_sitegiant_shows_as_an_adjustment_was_paid_out_first(self):
        """SiteGiant's payout is after the handling fee. Shopee's part is of what it paid out before."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, commission=5700, adjustment=-447)
        self.released(self.ORDER, 27000, price=32700, commission=-5700)
        self.adjusted(self.ORDER, -447, HANDLING)
        self.adjusted(self.ORDER, -18000, PART)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", ("Confirmed", "")))

    def test_a_part_of_the_price_of_one_item_counts_as_that_part(self):
        self.shopee_sold(self.ORDER, 10900, commission=1900)
        self.released(self.ORDER, 9000, price=10900, commission=-1900)
        self.adjusted(self.ORDER, -4500)
        self.is_rough_at("50.00")

    def test_a_refund_after_the_payout_of_an_order_with_one_item(self):
        """Shopee takes back the sale less its fees, and keeps something for the parcel."""
        self.shopee_sold(self.ORDER, 10900, commission=1900)
        self.released(self.ORDER, 9000, price=10900, commission=-1900)
        self.adjusted(self.ORDER, -9483)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("0.00", ("Confirmed", "")))

    def test_a_refund_after_the_payout_without_a_return_on_the_list_counts(self):
        """What Shopee keeps for the parcel is no part of the sale when the rest is the price of some of the goods."""
        for cents, net in ((-9285, "200.00"), (-18285, "100.00"), (-27483, "0.00")):
            with self.subTest(cents):
                self.setUp()
                self.three_items()
                self.adjusted(self.ORDER, cents)
                self.settles_at(net)

    def test_two_deductions_count_each(self):
        self.three_items()
        self.adjusted(self.ORDER, -9285)
        self.adjusted(self.ORDER, -9000, PART, day="2026-12-08")
        self.settles_at("100.00")

    def test_goods_that_fit_in_two_ways_are_not_chosen(self):
        """109.00 or 109.00 with a cheap item of 5.45: the amount itself is the part."""
        self.shopee_sold(self.ORDER, 32700, items=[("SKU-A", 1, 10900), ("SKU-B", 1, 545), ("SKU-C", 1, 21255)], commission=5700)
        self.released(self.ORDER, 27000, price=32700, commission=-5700)
        self.adjusted(self.ORDER, -9720)
        self.is_rough_at("192.00")

    def test_the_whole_sale_and_all_but_a_cheap_item_are_two_ways_too(self):
        self.shopee_sold(self.ORDER, 32700, items=[("SKU-A", 1, 10900), ("SKU-B", 1, 545), ("SKU-C", 1, 21255)], commission=5700)
        self.released(self.ORDER, 27000, price=32700, commission=-5700)
        self.adjusted(self.ORDER, -27483)
        self.is_rough_at("0.00")

    def test_a_refund_beside_an_earlier_one_looks_for_no_goods(self):
        """A third of what was left is 60.00, but nobody knows which goods were left."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, refund=-10900, commission=3800)
        self.released(self.ORDER, 18000, price=32700, refund=-10900, commission=-3800)
        self.adjusted(self.ORDER, -6300)
        self.is_rough_at("130.00")

    def test_never_more_than_the_whole_sale(self):
        self.three_items()
        self.adjusted(self.ORDER, -30000)
        self.is_rough_at("0.00")

    def test_a_refund_that_shopee_gave_back_in_part_counts_for_the_rest(self):
        self.three_items()
        self.adjusted(self.ORDER, -9400)
        self.adjusted(self.ORDER, 4000, GIVEN_BACK, day="2026-12-09")
        self.is_rough_at("240.00")

    def test_the_part_is_of_what_shopee_paid_out(self):
        """It had kept an affiliate commission of 27.00 too."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, commission=5700, ams=2700)
        self.released(self.ORDER, 24300, price=32700, commission=-5700, ams=-2700)
        self.adjusted(self.ORDER, -16200, PART)
        self.settles_at("100.00")

    def test_an_order_that_shopee_paid_nothing_for_is_held(self):
        self.shopee_sold(self.ORDER, 10900, commission=10900)
        self.adjusted(self.ORDER, -500)
        self.run_own()
        self.assertEqual(self.mark()[0], "Provisional")

    def test_a_deduction_for_a_return_that_the_list_cannot_value_counts(self):
        """The list names an item that is not on the invoice."""
        self.three_items()
        self.came_back(self.ORDER, "SKU-X")
        self.run_sales("without", expect=1)
        self.assertEqual(self.result(self.ORDER)[0], "no reason found")
        self.adjusted(self.ORDER, -9000, PART)
        self.settles_at("200.00")

    def test_one_deduction_does_not_value_two_returns(self):
        self.three_items()
        self.came_back(self.ORDER, "SKU-X")
        self.came_back(self.ORDER, "SKU-Y", number="R2")
        self.adjusted(self.ORDER, -9000, PART)
        self.run_own(expect=1)
        self.assertEqual((self.result(self.ORDER)[0], self.mark()[0]), ("no reason found", "Provisional"))

    def test_the_expense_line_in_autocount_is_still_seen(self):
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, fees=(("ZF008", -21800),), commission=5700)
        self.released(self.ORDER, 27000, price=32700, commission=-5700)
        self.adjusted(self.ORDER, -18000, PART)
        self.run_own()
        self.assertEqual(self.result(self.ORDER)[0], "return booked as an expense line, not taken off sales")
        self.assertNotIn("the expense line is", self.sale(self.ORDER)["Note"])

    def test_what_can_still_come_back_is_only_what_shopee_did_not_take(self):
        """Another return is not decided yet."""
        undecided = sales_tests.sales.UNDECIDED
        for cents, net, waits in ((-18000, "100.00", {undecided: ("still in", 1, "100.00")}), (-27000, "0.00", {})):
            with self.subTest(cents):
                self.setUp()
                self.three_items("PROCESSING")
                self.came_back(self.ORDER, "SKU-B", status="PROCESSING", number="R2")
                self.came_back(self.ORDER, "SKU-C", status="PROCESSING", number="R3")
                self.adjusted(self.ORDER, cents, PART)
                self.run_own()
                self.assertEqual((self.result(self.ORDER)[1], self.not_final("Shopee")), (net, waits))

    def test_a_deduction_on_a_later_day_than_the_income_file_counts_too(self):
        self.three_items("CLOSED")
        income = self.income_file(period=("2026-11-01", "2026-12-20"))
        self.adjusted(self.ORDER, -18000, PART, day="2026-12-22")
        self.run_own(income, self.balance_file())
        self.assertEqual((self.result(self.ORDER)[1], self.sentence()), ("100.00", "checked against Shopee's own files up to 19 December 2026"))

    def test_a_deduction_on_a_confirmed_order_is_a_change_after_it(self):
        self.three_items()
        self.run_sales("first")
        self.assertEqual(self.mark(), ("Confirmed", ""))
        self.adjusted(self.ORDER, -18000, PART)
        self.export_number += 1
        self.run_own(out="second", previous="first", fill=False)
        self.assertEqual(self.changed(self.ORDER), ("300.00", "100.00", "-200.00"))
        self.assertEqual(self.lines(), [("Net sales", "400.00", "Confirmed"), ("Changed after Confirmed", "-200.00", "Confirmed")])
        self.assertIn("CHECK: 1 order changed after Confirmed", self.stdout)


class SameReturnTest(OwnFilesCase):
    """The return list and Shopee's own files show the same return: it counts once."""

    LISTED = "the return on SiteGiant's list: counted once"

    def one_of_three(self, refund="SGD 109.00", taken=-9285, status="ACCEPTED"):
        """Fees are 57.00 of 327.00, so Shopee takes back 90.00 for one item, and 2.85 for the parcel."""
        self.three_items(status)
        self.returns[-1]["Total Refund Amount"] = refund
        if taken:
            self.adjusted(self.ORDER, taken)

    def test_a_part_return_counts_once_and_needs_no_coins_by_hand(self):
        self.one_of_three()
        self.run_own()
        self.assertEqual((self.result(self.ORDER), self.mark()), (("return not booked", "200.00", "-100.00"), ("Confirmed", "")))
        self.assertEqual(self.own(), [("92.85", self.LISTED, "100.00")])

    def test_a_whole_return_counts_once(self):
        self.shopee_sold(self.ORDER, 10900, commission=1900)
        self.released(self.ORDER, 9000, price=10900, commission=-1900)
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 109.00"
        self.adjusted(self.ORDER, -9483)
        self.adjusted(self.ORDER, -447, HANDLING)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.own()), ("0.00", ("Confirmed", ""), [("94.83", self.LISTED, "100.00")]))

    def test_a_part_quantity_deduction_of_a_listed_return_counts_once(self):
        """A third of the payout of 270.01 is 90.0033, and Shopee rounds it down."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, commission=5699)
        self.released(self.ORDER, 27001, paid=32700, price=32700, commission=-5699)
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 109.00"
        self.adjusted(self.ORDER, -9000, PART)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.own()), ("200.00", ("Confirmed", ""), [("90.00", self.LISTED, "100.00")]))

    def test_what_shopee_took_on_top_of_the_listed_return_counts_too(self):
        for more, net, says_why in ((-9285, "100.00", False), (-1350, "185.00", True)):
            with self.subTest(more):
                self.setUp()
                self.one_of_three()
                self.adjusted(self.ORDER, more, day="2026-12-07")
                self.run_own()
                self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.own()[0][1]), (net, ("Confirmed", ""), DeductionTest.PART_TAKEN))
                self.assertEqual(NO_GOODS in self.sale(self.ORDER)["Note"], says_why)

    def test_every_deduction_must_be_certain_not_only_the_last(self):
        self.three_items()
        self.adjusted(self.ORDER, -5000)
        self.adjusted(self.ORDER, -9285, day="2026-12-07")
        self.period = ("2026-11-01", "2026-12-10")
        self.run_own()
        self.assertEqual(self.mark(), ("Provisional", ROUGH))

    def test_one_return_taken_back_in_two_parts_counts_once(self):
        self.one_of_three(taken=-4000)
        self.adjusted(self.ORDER, -5000, day="2026-12-07")
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.own()), ("200.00", [("90.00", self.LISTED, "100.00")]))

    def test_a_small_second_deduction_counts_too(self):
        """Together they still look like one return and its parcel, but it is more than SiteGiant shows."""
        self.one_of_three()
        self.adjusted(self.ORDER, -540, day="2026-12-07")
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("194.00", ("Confirmed", "")))
        self.assertIn(NO_GOODS, self.sale(self.ORDER)["Note"])

    def test_an_unknown_line_that_makes_up_for_a_deduction_is_not_guessed(self):
        self.one_of_three()
        self.lines_out.append(("2026-12-09", "Adjustment", f"Brand new payment for order {self.ORDER}", self.ORDER, 9285))
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Provisional", NOT_CLEAR)))

    def test_one_deduction_that_is_too_small_for_the_listed_return_holds_the_order(self):
        self.one_of_three(taken=-5000)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Provisional", NOT_CLEAR)))

    def test_one_deduction_that_is_larger_than_the_listed_return_counts_in_full(self):
        self.one_of_three(taken=-18285)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", ("Confirmed", "")))

    def test_an_estimate_is_not_replaced(self):
        """SiteGiant shows this return, but not what the buyer paid. So nobody knows whether Shopee took more than that."""
        self.three_items("ACCEPTED")
        self.shopee[-1][-1] = ""
        self.adjusted(self.ORDER, -18285)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()[0]), ("200.00", "Provisional"))
        self.assertIn(sales_tests.sales.NO_COINS, self.mark()[1])

    def test_an_unknown_deduction_beside_a_listed_return_holds_the_order(self):
        """Also while the listed return itself is only an estimate."""
        self.three_items("ACCEPTED")
        self.shopee[-1][-1] = ""  # the file does not say what the buyer paid
        self.lines_out.append(("2026-12-05", "Adjustment", f"Brand new deduction for order {self.ORDER}", self.ORDER, -9285))
        self.run_own()
        self.assertIn(NOT_CLEAR, self.mark()[1])
        self.assertIn(sales_tests.sales.NO_COINS, self.mark()[1])

    def test_an_accepted_return_that_shopee_took_nothing_back_for_is_named(self):
        """SiteGiant stays the source, so the figure and the mark do not move."""
        self.one_of_three(taken=0)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Confirmed", "")))
        self.assertEqual(self.own(), [("0.00", "on SiteGiant's list, but Shopee took nothing back: taken off net sales", "100.00")])
        self.assertIn("CHECK: 1 return on SiteGiant's list for which Shopee's own files show no deduction: ..0001", self.stdout)

    def test_an_accepted_return_is_not_named_before_the_files_go_far_enough(self):
        self.one_of_three(taken=0)
        self.period = ("2026-11-01", "2026-12-10")
        self.run_own()
        self.assertEqual(self.own(), [])

    def test_a_refund_that_shopee_gave_back_leaves_the_sale(self):
        for status in ("ACCEPTED", "CLOSED", None):
            with self.subTest(status):
                self.setUp()
                self.three_items(status)
                self.adjusted(self.ORDER, -9285)
                self.adjusted(self.ORDER, 9285, GIVEN_BACK, day="2026-12-09")
                self.run_own()
                self.assertEqual((self.result(self.ORDER)[:2], self.mark()), (("equal", "300.00"), ("Confirmed", "")))
                self.assertEqual(self.own(), [("0.00", "taken back and given back by Shopee: the sale stands", "0.00")])

    def test_a_refund_that_shopee_gave_back_in_part_is_not_guessed(self):
        self.one_of_three()
        self.adjusted(self.ORDER, 4000, GIVEN_BACK, day="2026-12-09")
        self.run_own()
        self.assertEqual(self.mark(), ("Provisional", NOT_CLEAR))


class SettledTest(OwnFilesCase):
    """What Shopee's own files settle when they go past the return time of the order."""

    def test_a_closed_return_without_a_deduction_settles(self):
        self.three_items("CLOSED")
        for last, mark in (("2026-12-16", "Provisional"), ("2026-12-17", "Confirmed")):  # 35 and 36 full days after the order
            with self.subTest(last):
                self.period = ("2026-11-01", last)
                self.run_own(out=last, fill=last == "2026-12-16")
                self.assertEqual((self.mark(), self.result(self.ORDER)[1]), ((mark, CLOSED if mark == "Provisional" else ""), "300.00"))

    def test_a_closed_return_does_not_settle_when_the_check_is_not_done(self):
        self.three_items("CLOSED")
        self.lines_out[0] = (*self.lines_out[0][:4], 26999)
        self.run_own()
        self.assertEqual(self.mark(), ("Provisional", CLOSED))

    def test_files_that_start_after_the_order_do_not_settle_it(self):
        self.three_items("CLOSED")
        self.period = ("2026-11-11", "2027-01-30")
        self.run_own()
        self.assertEqual(self.mark(), ("Provisional", CLOSED))
        self.assertEqual(self.sentence(), "not checked against Shopee's own files: they start on 11 November 2026, after the month began")

    def test_a_deduction_settles_the_closed_return_it_is_for(self):
        """Also when the files do not go past the return time yet. A later one would be a change after Confirmed."""
        self.three_items("CLOSED")
        self.adjusted(self.ORDER, -9000, PART)
        self.period = ("2026-11-01", "2026-12-10")
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Confirmed", "")))

    def closed_twice(self, *cents, last="2026-12-10"):
        self.three_items("CLOSED")
        self.came_back(self.ORDER, "SKU-B", status="CLOSED", number="R2")
        for n, amount in enumerate(cents):
            self.adjusted(self.ORDER, amount, PART, day=f"2026-12-0{n + 5}")
        self.period = ("2026-11-01", last)
        self.run_own()

    def test_one_deduction_settles_one_closed_return(self):
        """Until the files go past the return time, the deduction for the other one can still come."""
        for cents, last, net, mark in (((-9000,), "2026-12-10", "200.00", ("Provisional", CLOSED)), ((-9000, -9000), "2026-12-10", "100.00", ("Confirmed", "")),
                                       ((-9000,), "2027-01-30", "200.00", ("Confirmed", ""))):
            with self.subTest(cents=cents, last=last):
                self.setUp()
                self.closed_twice(*cents, last=last)
                self.assertEqual((self.result(self.ORDER)[1], self.mark()), (net, mark))

    def test_the_deduction_of_an_accepted_return_does_not_settle_the_closed_one(self):
        self.three_items("ACCEPTED")
        self.returns[-1]["Total Refund Amount"] = "SGD 109.00"
        self.came_back(self.ORDER, "SKU-B", status="CLOSED", number="R2")
        self.adjusted(self.ORDER, -9285)
        self.period = ("2026-11-01", "2026-12-10")
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Provisional", CLOSED)))

    def test_a_deduction_for_other_goods_settles_no_listed_return(self):
        """Shopee took back B, which is not on the list. The money for A, which is, can still be taken: the files stop too early."""
        for status, why in (("ACCEPTED", NOT_CLEAR), ("CLOSED", CLOSED)):
            for last, mark in (("2026-12-10", ("Provisional", why)), ("2027-01-30", ("Confirmed", ""))):
                with self.subTest(status=status, last=last):
                    self.setUp()
                    self.shopee_sold(self.ORDER, 32700, items=(("SKU-A", 1, 10900), ("SKU-B", 1, 21800)), commission=5700)
                    self.released(self.ORDER, 27000, paid=32700, price=32700, commission=-5700)
                    self.came_back(self.ORDER, "SKU-A", status=status)["Total Refund Amount"] = "SGD 109.00"
                    self.adjusted(self.ORDER, -18000, PART)
                    self.period = ("2026-11-01", last)
                    self.run_own()
                    self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", mark))

    def test_a_listed_return_settles_with_its_own_deduction_beside_one_for_other_goods(self):
        for status in ("ACCEPTED", "CLOSED"):
            with self.subTest(status):
                self.setUp()
                self.three_items(status)
                self.returns[-1]["Total Refund Amount"] = "SGD 109.00"
                self.adjusted(self.ORDER, -9285)
                self.adjusted(self.ORDER, -9285, day="2026-12-07")
                self.period = ("2026-11-01", "2026-12-10")
                self.run_own()
                self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", ("Confirmed", "")))

    def test_one_return_taken_back_in_two_parts_does_not_settle_the_closed_one_beside_it(self):
        self.three_items("ACCEPTED")
        self.returns[-1]["Total Refund Amount"] = "SGD 109.00"
        self.came_back(self.ORDER, "SKU-B", status="CLOSED", number="R2")
        self.adjusted(self.ORDER, -4000)
        self.adjusted(self.ORDER, -5000, day="2026-12-07")
        self.period = ("2026-11-01", "2026-12-10")
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Provisional", CLOSED)))

    def test_a_refund_in_the_report_settles_no_closed_return(self):
        """The one deduction fits the accepted return. The report's refund is for a return that was given back, never for the closed one."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, refund=-10900, commission=3800)
        self.came_back(self.ORDER, "SKU-C", number="R3")
        self.came_back(self.ORDER, "SKU-B", status="CLOSED", number="R2")
        self.released(self.ORDER, 18000, price=32700, refund=-10900, commission=-3800)
        self.adjusted(self.ORDER, -9000, PART)
        self.period = ("2026-11-01", "2026-12-10")
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", ("Provisional", CLOSED)))

    def test_the_deduction_beside_a_refund_in_the_report_settles_the_closed_return(self):
        """The accepted return is the refund in the report, so the deduction is for the closed one."""
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, refund=-10900, commission=3800)
        self.came_back(self.ORDER, "SKU-B", status="CLOSED", number="R2")
        self.released(self.ORDER, 18000, price=32700, refund=-10900, commission=-3800)
        self.adjusted(self.ORDER, -9000, PART)
        self.period = ("2026-11-01", "2026-12-10")
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", ("Confirmed", "")))

    def test_a_refund_given_back_does_not_undo_another_accepted_return(self):
        for last, mark in (("2026-12-10", "Provisional"), ("2027-01-30", "Confirmed")):
            with self.subTest(last):
                self.setUp()
                self.three_items("ACCEPTED")
                self.returns[-1]["Total Refund Amount"] = "SGD 109.00"
                self.came_back(self.ORDER, "SKU-B", number="R2")["Total Refund Amount"] = "SGD 109.00"
                self.adjusted(self.ORDER, -9285)
                self.adjusted(self.ORDER, 9285, GIVEN_BACK, day="2026-12-08")
                self.period = ("2026-11-01", last)
                self.run_own()
                self.assertEqual(self.mark()[0], mark)

    def test_a_third_return_can_still_come_after_a_refund_and_a_deduction(self):
        """Three accepted returns, one refund in the report and one deduction."""
        for last, mark in (("2026-12-10", "Provisional"), ("2027-01-30", "Confirmed")):
            with self.subTest(last):
                self.setUp()
                self.shopee_sold(self.ORDER, 32700, items=[("SKU-A", 1, 27800), ("SKU-B", 1, 600), ("SKU-C", 1, 400), ("SKU-D", 1, 3900)], refund=-30000)
                self.came_back(self.ORDER, "SKU-B", number="R2")
                self.came_back(self.ORDER, "SKU-C", number="R3")
                self.released(self.ORDER, 2700, price=32700, refund=-30000)
                self.adjusted(self.ORDER, -600, PART)
                self.period = ("2026-11-01", last)
                self.run_own()
                self.assertEqual((self.result(self.ORDER)[1], self.mark()[0]), ("19.27", mark))

    def test_compensation_for_a_lost_parcel_is_no_part_of_the_sale(self):
        self.three_items()
        self.adjusted(self.ORDER, 5000, LOST)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.sentence()), ("300.00", ("Confirmed", ""), self.CHECKED))

    def test_an_adjustment_that_shopee_names_is_no_unknown_one(self):
        self.shopee_sold(self.ORDER, 10900, adjustment=-668)
        self.released(self.ORDER, 10900)
        self.adjusted(self.ORDER, -668, COMMISSION)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[:2], self.mark()), (("equal", "100.00"), ("Confirmed", "")))
        self.assertEqual(self.sale(self.ORDER)["Affiliate commission incl GST"], "6.68")

    def test_an_adjustment_of_another_amount_stays_unknown(self):
        self.shopee_sold(self.ORDER, 10900, adjustment=-3000)
        self.released(self.ORDER, 10900)
        self.adjusted(self.ORDER, -668, COMMISSION)
        self.run_own()
        self.assertEqual(self.mark()[0], "Provisional")

    def test_an_unknown_line_does_not_name_an_adjustment(self):
        self.shopee_sold(self.ORDER, 10900, adjustment=-3000)
        self.released(self.ORDER, 10900)
        self.lines_out.append(("2026-12-05", "Adjustment", f"Brand new deduction for order {self.ORDER}", self.ORDER, -3000))
        self.run_own()
        self.assertIn(sales_tests.sales.ADJUSTED, self.mark()[1])

    def test_an_order_without_amounts_and_with_a_deduction_is_not_taken_from_autocount(self):
        self.shopee_sold(self.ORDER, 0, items=[("SKU-A", 1, 10900)])
        self.released(self.ORDER, 9000)
        self.adjusted(self.ORDER, -9000)
        self.run_own()
        self.assertEqual(self.mark()[0], "Provisional")

    def test_two_returns_beside_one_refund_settle_when_nothing_more_was_taken_back(self):
        self.shopee_sold(self.ORDER, 10900, items=[("SKU-A", 1, 8720), ("SKU-B", 1, 1635), ("SKU-C", 1, 545)], refund=-9265)
        self.came_back(self.ORDER, "SKU-C", number="R2")
        self.released(self.ORDER, 1635, price=10900, refund=-9265)
        second = sales_tests.SmallCasesTest.SECOND
        for out, run, mark in (("without", self.run_sales, ("Provisional", second)), ("with", self.run_own, ("Confirmed", ""))):
            with self.subTest(out):
                run(out=out)
                self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("15.00", mark))


class CoinsTest(OwnFilesCase):
    """What the buyer paid is in the income file, so nobody looks the coins up (#520 row 73)."""

    def part_return(self, paid, in_sitegiant=None, **amounts):
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, commission=5700, **in_sitegiant or {})
        self.released(self.ORDER, 27000 + amounts.get("shipping", 0), paid=paid, price=32700, commission=-5700)
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 100.00"

    def test_the_coins_are_what_the_buyer_did_not_pay(self):
        """300.00 of 327.00 was paid, so a refund of 100.00 is a third of the sale."""
        self.part_return(30000)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Confirmed", "")))

    def test_a_buyer_who_paid_more_than_the_goods_leaves_the_coins_unknown(self):
        self.part_return(33000)
        self.run_own()
        self.assertEqual(self.mark(), ("Provisional", f"{sales_tests.sales.ESTIMATE}; {sales_tests.sales.NO_COINS}"))

    def test_two_files_that_do_not_agree_on_the_payment_leave_the_coins_unknown(self):
        self.part_return(30000)
        first = self.income_file("first.xlsx")
        self.shopee[-1][-1] = base.money(29000)
        self.run_own(first, self.income_file("second.xlsx"), self.balance_file())
        self.assertIn(sales_tests.sales.NO_COINS, self.mark()[1])

    def test_a_later_run_still_knows_them(self):
        self.part_return(30000)
        self.run_own(out="first")
        self.export_number += 1
        self.run_sales("second", previous="first", fill=False)
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Confirmed", "")))

    def typed(self, coins, *more, out="out", **options):
        path = self.dir / "coins.csv"
        path.write_text(f"Shopee Order No,Platform Coins (SGD)\n{self.ORDER},{coins}\n", encoding="utf-8")
        self.run_sales(out, more=("--shopee-coins", str(path), *more), **options)

    TOLD = "  1 order has other Shopee coins typed in than Shopee's own file shows. The file counts: ..0001\n"

    def test_shopees_file_wins_over_coins_typed_by_hand(self):
        self.part_return(30000)
        self.typed(0, "--shopee-files", str(self.income_file()), str(self.balance_file()))
        self.assertEqual(self.result(self.ORDER)[1], "200.00")
        self.assertIn(self.TOLD, self.stdout)

    def test_it_wins_over_coins_typed_in_an_earlier_run_and_stays_the_winner(self):
        self.part_return(30000)
        self.typed(0, out="typed")
        self.assertEqual(self.result(self.ORDER)[1], "208.26")
        self.export_number += 1
        self.run_own(out="file", previous="typed", fill=False)
        self.assertEqual(self.result(self.ORDER)[1], "200.00")
        self.assertIn(self.TOLD, self.stdout)
        self.export_number += 1
        self.typed(5, out="again", previous="file", fill=False)  # no files in this run
        self.assertEqual(self.result(self.ORDER)[1], "200.00")
        self.assertIn(self.TOLD, self.stdout)
        self.export_number += 1
        self.run_sales("nothing-typed", previous="again", fill=False)
        self.assertEqual(self.result(self.ORDER)[1], "200.00")
        self.assertIn(self.TOLD, self.stdout)

    def test_the_same_coins_typed_by_hand_are_not_named(self):
        self.part_return(30000)
        self.typed(27, "--shopee-files", str(self.income_file()), str(self.balance_file()))
        self.assertNotIn("typed in", self.stdout)

    def test_coins_typed_by_hand_count_where_the_file_does_not_tell(self):
        self.part_return(33000)
        self.typed(27, "--shopee-files", str(self.income_file()), str(self.balance_file()))
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Confirmed", "")))
        self.assertNotIn("typed in", self.stdout)

    def test_a_return_that_comes_after_the_file_was_read_finds_the_coins(self):
        self.shopee_sold(self.ORDER, 32700, items=self.THREE, commission=5700)
        self.released(self.ORDER, 27000, paid=30000, price=32700, commission=-5700)
        self.run_own(out="first")
        self.shopee, self.lines_out = [], []
        self.released("2611FAKE000002", 5000)
        self.export_number += 1
        self.run_own(out="second", previous="first", fill=False)  # newer files, without that payout
        self.came_back(self.ORDER, "SKU-A")["Total Refund Amount"] = "SGD 100.00"
        self.export_number += 1
        self.run_sales("third", previous="second", fill=False)
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Confirmed", "")))

    def test_the_shipping_the_buyer_paid_is_not_for_the_goods(self):
        self.part_return(30200)
        row = self.shopee[-1]
        for column, cents in (("Shipping Fee Paid by Buyer", 200), ("Total Released Amount (S$)", 27200)):
            row[10 + base.SHOPEE_AMOUNTS.index(column)] = cents / 100
        self.lines_out[-1] = (*self.lines_out[-1][:4], 27200)
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()[0], self.sentence()), ("200.00", "Confirmed", self.CHECKED))

    def test_a_voucher_from_shopee_is_not_coins(self):
        self.part_return(30000, in_sitegiant={"shopee_voucher": 2700})
        self.run_own()
        self.assertEqual((self.result(self.ORDER)[1], self.mark()[0]), ("200.00", "Confirmed"))


class LaterRunTest(OwnFilesCase):
    """What was read before is remembered, so each run needs only the newest files."""

    def first(self, status="CLOSED"):
        self.three_items(status)
        self.adjusted(self.ORDER, -18000, PART)
        self.period = ("2026-11-01", "2026-12-20")
        self.run_own(out="first")
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", ("Confirmed", "")))
        self.export_number += 1
        self.shopee, self.adjustments, self.lines_out = [], [], []

    def test_without_new_files_the_deduction_and_the_check_stay(self):
        self.first()
        self.run_sales("second", previous="first", fill=False)
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", ("Confirmed", "")))
        self.assertEqual(self.sentence(), "checked against Shopee's own files up to 19 December 2026")
        self.assertEqual(self.lines(), [("Net sales", "200.00", "Confirmed")])

    def test_newer_files_carry_the_check_on(self):
        self.first()
        self.period = ("2026-12-20", "2027-01-30")
        self.released("2612FAKE000001", 500, day="2027-01-02")
        self.run_own(out="second", previous="first", fill=False)
        self.assertEqual((self.sentence(), self.result(self.ORDER)[1]), (self.CHECKED, "100.00"))

    def test_newer_files_that_leave_days_out_do_not(self):
        self.first()
        self.period = ("2026-12-23", "2027-01-30")
        self.released("2612FAKE000001", 500, day="2027-01-02")
        self.run_own(out="second", previous="first", fill=False)
        self.assertEqual(self.sentence(), "checked against Shopee's own files up to 19 December 2026. The new files are not used for the check: "
                                          "no files cover 20 December 2026 to 22 December 2026")

    def test_older_files_that_leave_days_out_do_not_carry_the_check_back(self):
        self.first()
        self.period = ("2026-09-01", "2026-10-20")
        self.released("2609FAKE000001", 500, day="2026-09-20")
        self.run_own(out="second", previous="first", fill=False)
        self.assertIn("up to 19 December 2026. The new files are not used for the check: no files cover 20 October 2026 to 31 October 2026", self.sentence())

    def test_newer_files_correct_what_was_read_of_their_days_before(self):
        """The first files do not agree on the amount, so it is not known. The new ones do."""
        self.three_items()
        self.adjusted(self.ORDER, -9000, PART, files=("income",))
        self.adjusted(self.ORDER, -20000, PART, files=("balance",))
        self.run_own(out="first")
        self.assertEqual((self.own()[0][:2], self.mark()), (("200.00", "not clear from Shopee's own files: still in net sales"), ("Provisional", NOT_CLEAR)))
        self.adjustments, self.lines_out = [], self.lines_out[:1]
        self.adjusted(self.ORDER, -18000, PART)
        self.export_number += 1
        self.run_own(out="second", previous="first", fill=False)
        self.assertEqual((self.own(), self.sentence()), ([("180.00", DeductionTest.PART_TAKEN, "200.00")], self.CHECKED))

    def test_a_kind_that_becomes_known_later_counts_once(self):
        """The balance report had a new kind of line. The next income file names it, but the check is still not done."""
        self.three_items()
        self.lines_out.append(("2026-12-05", "Adjustment", f"Brand new deduction for order {self.ORDER}", self.ORDER, -32700))
        self.run_own(out="first")
        self.assertEqual(self.mark(), ("Provisional", NOT_CLEAR))
        self.adjusted(self.ORDER, -32700, files=("income",))
        self.adjusted(self.ORDER, 32700, GIVEN_BACK, files=("income",))
        self.export_number += 1
        self.run_own(self.income_file(), out="second", previous="first", fill=False)
        self.assertEqual((self.own()[0][1], self.mark()), ("taken back and given back by Shopee: the sale stands", ("Confirmed", "")))

    def test_the_same_deduction_in_an_older_and_a_newer_file_counts_once(self):
        self.first()
        self.adjusted(self.ORDER, -18000, PART)
        self.released("2612FAKE000001", 500, day="2027-01-02")
        self.period = ("2026-12-01", "2027-01-30")
        self.run_own(out="second", previous="first", fill=False)
        self.assertEqual((self.own(), self.mark()), ([("180.00", DeductionTest.PART_TAKEN, "200.00")], ("Confirmed", "")))

    def february(self, out, previous, more=()):
        """The run for February. It reads December to February, so not November."""
        if self.read_on != "2027-03-31":
            self.months, self.payments = ["2026-12", "2027-01", "2027-02"], {"Shopee": [], "Lazada": []}
            self.sales = [r for r in self.sales if not r[4].endswith("NEWEST")]
            self.read_on, self.month_end = "2027-03-31", "28"
            self.invoice("Shopee", "2703FAKENEWEST", "IV-K", "2027-03-05", [("SKU-Z", 1, 1090)])
            self.list_goes_to("2027-03-30")
        self.export_number += 1
        self.run_sales(out, previous=previous, more=more)

    def test_no_run_is_asked_for_a_month_whose_deduction_fits_no_goods(self):
        """The order settled with a deduction of a part of an item. Nothing a person can give would say more (#520 row 116)."""
        self.three_items()
        self.adjusted(self.ORDER, -5000)
        self.run_own(out="november")
        self.assertEqual(self.mark(), ("Confirmed", ""))
        self.february("february", "november")
        self.assertNotIn("2026-11", self.stdout)

    def test_a_deduction_that_fits_no_goods_asks_for_its_month_once_the_files_go_far_enough(self):
        self.three_items()
        self.adjusted(self.ORDER, -5000)
        files = self.income_file(period=("2026-11-01", "2026-12-10")), self.balance_file(period=("2026-11-01", "2026-12-10"))
        self.run_own(*files, out="november")
        self.assertEqual(self.mark(), ("Provisional", ROUGH))
        self.february("without", "november")
        self.assertIn("A new run cannot settle it yet", self.stdout)
        self.assertNotIn("Run 2026-11 again", self.stdout)
        self.february("with", "november", more=("--shopee-files", str(self.income_file()), str(self.balance_file())))
        self.assertIn("Run 2026-11 again", self.stdout)

    def two_dates(self, first="2026-12-05", second="2026-12-06"):
        self.three_items()
        self.adjusted(self.ORDER, -9285, day=first, files=("income",))
        self.adjusted(self.ORDER, -9285, day=second, files=("balance",))

    def counted_once(self):
        self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.own()[0][0]), ("200.00", ("Provisional", NOT_CLEAR), "92.85"))
        self.assertIn("Shopee's files have a deduction of 92.85 with GST on two days, and no file has both: counted once", self.sale(self.ORDER)["Note"])

    def test_one_deduction_with_two_dates_in_files_of_two_runs_counts_once(self):
        """Also far apart, when the newer file covers the first day and does not have it there (#520 row 117)."""
        for second in ("2026-12-06", "2027-01-15"):
            with self.subTest(second):
                self.setUp()
                self.two_dates(second=second)
                self.run_own(self.income_file(), out="one")
                self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("200.00", ("Confirmed", "")))
                for out, previous in (("two", "one"), ("three", "two")):  # the second time the same file is read again
                    self.export_number += 1
                    self.run_own(self.balance_file(f"{out}.xlsx"), out=out, previous=previous, fill=False)
                    self.assertEqual((self.result(self.ORDER)[1], self.own()[0][0]), ("200.00", "92.85"))
                    self.assertIn(NOT_CLEAR, self.table("not_final.csv", None)[0]["What"])
                    self.assertIn("and no file has both: counted once", self.sale(self.ORDER)["Note"])

    def test_one_deduction_with_two_dates_in_files_that_only_touch_counts_once(self):
        self.two_dates()
        self.run_own(self.income_file(period=("2026-11-01", "2026-12-05")), self.balance_file(period=("2026-12-06", "2027-01-30")))
        self.counted_once()

    def test_one_deduction_with_a_second_date_that_the_other_file_covers_counts_once(self):
        """The income file covers both days and has one. The balance report starts later, so it cannot have the first."""
        self.two_dates(second="2027-01-15")
        self.run_own(self.income_file(), self.balance_file(period=("2027-01-01", "2027-01-30")))
        self.counted_once()

    def test_two_deductions_of_one_amount_count_twice_once_one_file_has_both(self):
        self.two_dates()
        self.run_own(self.income_file(period=("2026-11-01", "2026-12-05")), self.balance_file(period=("2026-12-06", "2027-01-30")), out="one")
        self.counted_once()
        self.adjusted(self.ORDER, -9285, day="2026-12-06", files=("income",))
        self.export_number += 1
        self.run_own(self.income_file("whole.xlsx"), out="two", previous="one", fill=False)
        self.assertEqual((self.result(self.ORDER)[1], self.mark()), ("100.00", ("Confirmed", "")))

    def test_newer_files_that_both_cover_the_two_days_say_which_it_is(self):
        self.two_dates()
        self.run_own(self.income_file(), out="one")
        self.adjustments, self.lines_out = [], self.lines_out[:1]
        self.adjusted(self.ORDER, -9285, day="2026-12-06")
        self.export_number += 1
        self.run_own(out="two", previous="one", fill=False)
        self.assertEqual((self.result(self.ORDER)[1], self.mark(), self.sentence()), ("200.00", ("Confirmed", ""), self.CHECKED))

    def test_a_second_date_in_a_month_that_is_not_read_asks_for_that_month(self):
        """It can be a second deduction, so it is not passed over."""
        self.two_dates()
        self.run_own(self.income_file(), out="november")
        self.february("february", "november", more=("--shopee-files", str(self.balance_file())))
        self.assertIn("Shopee's own files show a deduction for 1 order of 2026-11, but this run does not read that month", self.stdout)

    def test_a_deduction_in_a_month_that_is_not_read_asks_for_that_month(self):
        told = "CHECK: Shopee's own files show a deduction for 1 order of 2026-11, but this run does not read that month. Run 2026-11 again"
        self.three_items()
        self.run_sales("november")
        november = self.payments
        self.adjusted(self.ORDER, -18000, PART)
        self.february("february", "november", more=("--shopee-files", str(self.income_file()), str(self.balance_file())))
        self.assertIn(told, self.stdout)
        self.february("again", "february")  # it is said until the month is read
        self.assertIn(told, self.stdout)
        february, self.payments = self.payments, november
        self.export_number += 1
        self.run_sales("read", previous="again", month="2026-11", fill=False)
        self.assertEqual(self.changed(self.ORDER), ("300.00", "100.00", "-200.00"))
        self.payments = february
        for out, previous in (("quiet", "read"), ("still quiet", "quiet")):
            self.export_number += 1
            self.run_sales(out, previous=previous, month="2027-02", fill=False)
            self.assertNotIn("does not read that month", self.stdout)

    def test_a_closed_return_of_a_month_that_is_not_read_can_settle_once_the_files_go_far_enough(self):
        self.three_items("CLOSED")
        self.run_sales("november")
        self.february("without", "november")
        self.assertIn("A new run cannot settle it yet", self.stdout)
        self.february("with", "november", more=("--shopee-files", str(self.income_file()), str(self.balance_file())))
        self.assertIn("1 Shopee order of 2026-11 is still open, but this run does not read that month. Run 2026-11 again", self.stdout)

    def test_a_damaged_result_folder_stops_the_run(self):
        self.first()
        kept = self.dir / "first" / "reported.json"
        text = kept.read_text(encoding="utf-8")
        for old, new in (('"to": "2026-12-19"', '"to": "soon"'), ("-18000", '"much"'), ('"part refund"', '"gift"'), (f'"{self.ORDER}": 32700', f'"{self.ORDER}": "all"')):
            with self.subTest(new):
                self.assertIn(old, text)
                kept.write_text(text.replace(old, new, 1), encoding="utf-8")
                self.stops("cannot be read", out=new.strip('"'), previous="first", fill=False)


class OlderCheckTest(unittest.TestCase):
    def test_a_part_refund_is_like_any_refund_after_the_payout(self):
        """Every test of the check against the statements once more, with each such refund written as one for a part quantity."""
        plain = base.Case.adjust

        def adjust(case, order, cents, kind=base.REFUND_AFTER, reason="", day="2026-09-19"):
            kind, reason = ON_INCOME[PART] if kind == base.REFUND_AFTER else (kind, reason)
            return plain(case, order, cents, kind, reason, day)

        result = unittest.TestResult()
        with mock.patch.object(base.Case, "adjust", adjust):
            unittest.defaultTestLoader.loadTestsFromModule(base).run(result)
        self.assertEqual([str(test) for test, _ in result.failures + result.errors], [])
        self.assertGreater(result.testsRun, 0)


class CommandTest(OwnFilesCase):
    def test_the_other_check_does_not_take_these_files(self):
        with self.assertRaises(SystemExit), sales_tests.contextlib.redirect_stderr(sales_tests.io.StringIO()):
            sales_tests.mm.main(["--settings", "s", "--out", "o", "--sales-lines", "x", "--autocount-read-on", "2027-01-31", "--shopee", "a.xlsx",
                                 "--statements-to", "2027-01-30", "--shopee-files", "b.xlsx"])


# The cases above only lend their setup; their own tests run in their own file.
if __name__ == "__main__":
    unittest.main()
