"""Offline tests for the monthly files of Shopee and Lazada, their check and the list of payouts (marketplace_month_files.py).

Every order number and amount here is made up. The Shopee files have the sheets, columns and words of Shopee's real
exports, and so has the Lazada income report. Nobody has seen Lazada's My Balance export yet: its headings are assumed.
"""

import contextlib
import csv
import io
import json
import os
import re
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_month_files as month_files  # noqa: E402
import marketplace_statements as ms  # noqa: E402
import test_marketplace_match as base  # noqa: E402
import test_marketplace_shopee_files as own_tests  # noqa: E402

DAYS = "20261125_20261231"  # what a person downloads for December 2026
PDF, INCOME, BALANCE = "monthly_report_20261201.pdf", f"Income.released.sg.{DAYS}.xlsx", f"my_balance_transaction_report.shopee.{DAYS}.xlsx"
LAZADA_INCOME, LAZADA_BALANCE = "Lazada_IncomeReport_Dec2026.csv", "Lazada_MyBalance_Dec2026.xlsx"
LIST = "2026-12_XB_Marketplace_Payouts_v{}.csv"
STATEMENT, BY_DAY, ORDERS, WALLET, LAZADA = (
    "Monthly statement and balance list", "Income file and balance list, day by day", "Every order", "The balance", "Daily statements and My Balance")


def pdf(*lines):
    """A small real PDF with these lines of text, one below the other."""
    text = "BT /F1 12 Tf 40 780 Td " + " ".join(f"({line}) Tj 0 -20 Td" for line in lines) + " ET"
    parts = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R]/Count 1>>",
             "<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
             f"<</Length {len(text)}>>stream\n{text}\nendstream", "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, places = "%PDF-1.4\n", []
    for n, part in enumerate(parts, 1):
        places.append(len(out))
        out += f"{n} 0 obj{part}endobj\n"
    table = "".join(f"{place:010d} 00000 n \n" for place in places)
    return f"{out}xref\n0 6\n0000000000 65535 f \n{table}trailer<</Size 6/Root 1 0 R>>\nstartxref\n{len(out)}\n%%EOF".encode("ascii")


def text_of(path):
    """What pdftotext gives for a PDF of `pdf`, on a computer that does not have it."""
    return "\n".join(re.findall(r"\((.*?)\) Tj", Path(path).read_text(encoding="latin-1")))


class MonthCase(own_tests.OwnFilesCase):
    """December 2026 with all five files. Shopee paid out 300.00 and withdrew twice, Lazada settled 470.00 and withdrew once."""

    def setUp(self):
        super().setUp()
        self.folder = self.dir / "Marketplace"
        for name in ("Marketplace", "Marketplace/Shopee", "Marketplace/Lazada", "records"):
            (self.dir / name).mkdir()
        self.period = ("2026-11-25", "2026-12-31")
        for order, day, cents in (("2611FAKE000001", "2026-11-26", 5000), ("2612FAKE000001", "2026-12-02", 10000),
                                  ("2612FAKE000002", "2026-12-12", 15000), ("2612FAKE000003", "2026-12-31", 5000)):
            self.released(order, cents, day=day)
        self.adjusted("2612FAKE000001", -2000, day="2026-12-20")
        self.lines_out += [("2026-12-05", "Withdrawals", "Withdrawal", "", -9000), ("2026-12-19", "Withdrawals", "Automated Withdrawal", "", -12000),
                           ("2026-12-21", "Seller Balance Payment", "Top up to Buyer Wallet", "", -1000)]
        self.settled = [("2026-12-01", "Settlement", "FAKE-S", 700), ("2026-12-09", "Withdrawal", "17650896600000001", -8000)]  # 1 December pays for 30 November
        for number in range(1, 32):
            day, cents = date(2026, 12, number), {1: 10000, 30: 6000, 31: 3000}.get(number, 1000)
            self.lazada_day(f"{day:%d %b %Y}", f"{day + timedelta(days=1):%d %b %Y}", cents)
            self.settled.append((str(day + timedelta(days=1)), "Settlement", f"FAKE-S{number}", cents))
        self.save_all()
        self.no_tool = False
        patch = mock.patch.object(ms, "_pdf_text", self.pdf_text)
        patch.start()
        self.addCleanup(patch.stop)

    # --- the five files
    def pdf_text(self, path):
        if self.no_tool:
            raise ms.StatementError("pdftotext is not on this computer")
        return text_of(path)

    def lazada_day(self, day, released, cents):
        """One day's statement: a sale, and a fee of the shop that belongs to no order."""
        for order, fee, amount in ((f"9{len(self.lazada):05d}", "Item Price Credit", cents + 100), ("", "Strategic Seller Program Participation Fee", -100)):
            self.lazada_line(order, fee, amount, line=str(len(self.lazada)), day=day)
            row = self.lazada[-1]
            row[1], row[7] = f"FAKE-{day}", released

    def save_pdf(self, total="S$300.00", days=("2026-12-01", "2026-12-31"), name=PDF, more=("Total Adjustment Amount \\(SGD\\) -S$20.00",)):
        (self.folder / "Shopee" / name).write_bytes(pdf("Income Statement", f"Statement for {days[0]} to {days[1]}", "Total Payout Released", total, *more))

    def save_shopee(self, days=DAYS, period=None, lines=None):
        self.income_file(f"Marketplace/Shopee/Income.released.sg.{days}.xlsx", period=period)
        self.balance_file(f"Marketplace/Shopee/my_balance_transaction_report.shopee.{days}.xlsx", period=period, rows=lines)

    def save_lazada(self, header=ms.LAZADA_BALANCE_COLUMNS, more=()):
        """`more`: what each line of My Balance has behind its four columns."""
        with open(self.folder / "Lazada" / LAZADA_INCOME, "w", newline="", encoding="utf-8-sig") as handle:
            csv.writer(handle, delimiter=";").writerows([base.LAZADA_HEADER, *(row for row in self.lazada if row[2][3:6] == "Dec")])
        base.write_xlsx(self.folder / "Lazada" / LAZADA_BALANCE, {"Sheet1": [list(header), *(
            [day, kind, number, base.money(cents), *more] for day, kind, number, cents in reversed(self.settled))]})

    def save_all(self):
        self.save_pdf()
        self.save_shopee()
        self.save_lazada()

    def drop(self, name):
        next(self.folder.glob(f"*/{name}")).unlink()

    # --- a run and what it says
    def read(self, *more, keep=True, expect=0, month="2026-12"):
        out, err = io.StringIO(), io.StringIO()
        kept = ("--list-to", str(self.folder), "--records", str(self.dir / "records")) if keep else ()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = month_files.main(["--month", month, "--folder", str(self.folder), *kept, *more])
        self.said = out.getvalue() + err.getvalue()
        self.assertEqual(code, expect, self.said)
        return self.said

    def check(self, name):
        """(how it ended, the words) of one check, as on the screen."""
        found = re.search(rf"^  (OK|NOT CHECKED|DOES NOT ADD UP) +{re.escape(name)}: (.*)$", self.said, re.M)
        self.assertIsNotNone(found, self.said)
        return found.groups()

    def lists(self):
        return sorted(p.name for p in self.folder.glob("*Payouts*"))

    def rows(self, version=1):
        with open(self.folder / LIST.format(version), newline="", encoding="utf-8-sig") as handle:
            return list(csv.reader(handle))


class WholeMonthTest(MonthCase):
    PAYOUTS = [["2026-12-05", "Shopee", "Withdrawal 10:00:00", "90.00", "", "", ""], ["2026-12-19", "Shopee", "Automated Withdrawal 10:00:00", "120.00", "", "", ""],
               ["2026-12-09", "Lazada", "Withdrawal 17650896600000001", "80.00", "", "", ""]]

    def test_five_files_that_agree(self):
        self.read()
        self.assertEqual([self.check(name)[0] for name in (STATEMENT, BY_DAY, ORDERS, WALLET, LAZADA)], ["OK"] * 5)
        self.assertEqual(self.check(STATEMENT)[1], "S$300.00 order income in both")
        self.assertEqual(self.check(WALLET)[1], "S$100.00 at the start + S$300.00 order income - S$20.00 other lines - S$10.00 top-ups - S$210.00 withdrawals = S$160.00 at the end")
        self.assertEqual(self.check(LAZADA)[1], "S$470.00 of 31 daily statements reached the balance, each on the day it was paid")
        self.assertEqual(self.rows(), [["Date", "Platform", "Reference", "Amount per platform", "Amount per bank", "Difference", "Matched (Y/N)"], *self.PAYOUTS])

    def test_it_writes_nothing_unless_it_is_told_where(self):
        before = sorted(self.dir.rglob("*"))
        self.read(keep=False)
        self.assertEqual(sorted(self.dir.rglob("*")), before)
        self.assertIn("Nothing was written", self.said)
        self.read("--list-to", str(self.folder), keep=False, expect=2)
        self.assertEqual(sorted(self.dir.rglob("*")), before)

    def test_no_order_number_and_no_word_from_the_accounts_is_on_the_screen(self):
        self.read()
        self.assertNotRegex(self.said, r"FAKE00|fake-buyer")
        self.assertNotRegex(self.said.lower(), "finance")

    def test_the_real_program_reads_the_pdf(self):
        mock.patch.stopall()
        if not ms._pdf_program():
            self.skipTest("pdftotext is not on this computer; it comes with Git for Windows")
        self.read()
        self.assertEqual(self.check(STATEMENT), ("OK", "S$300.00 order income in both"))


class TotalTest(MonthCase):
    """Never OK unless the check really ran and the amounts are equal."""

    def test_the_pdf_shows_another_total(self):
        self.save_pdf("S$300.01")
        self.read(expect=1)
        how, words = self.check(STATEMENT)
        self.assertEqual(how, "DOES NOT ADD UP")
        self.assertIn("S$300.01 on the statement, S$300.00 in the balance list, a difference of S$0.01", words)
        self.assertIn("The two lists agree on every day", words)

    def test_the_day_that_only_one_list_has_in_full_is_named(self):
        """The balance list was made too early, and adds up by itself."""
        self.save_shopee(lines=[line for line in self.lines_out if line[3] != "2612FAKE000003"])
        self.income_file(f"Marketplace/Shopee/{INCOME}")
        self.read(expect=1)
        self.assertIn("S$300.00 on the statement, S$250.00 in the balance list, a difference of S$50.00", self.check(STATEMENT)[1])
        self.assertIn("Day with the difference: 31 December 2026", self.check(STATEMENT)[1])

    def test_a_line_that_was_taken_out_of_the_balance_list(self):
        for line, day, words in ((["2612FAKE000002"], "12 December 2026", "from 2026-12-05 to 2026-12-19"), (["2612FAKE000003"], "31 December 2026", "from 2026-12-21")):
            with self.subTest(day):
                self.save_shopee()
                rows = self.sheet(self.folder / "Shopee" / BALANCE)
                base.write_xlsx(self.folder / "Shopee" / BALANCE, {ms.BALANCE_SHEET: [row for row in rows if row[3:4] != line]})
                self.read(expect=1)
                self.assertIn("NOT IN THIS LIST", [row for row in self.rows() if row[1] == "Shopee"][0][2])
                self.assertEqual([self.check(name)[0] for name in (STATEMENT, WALLET)], ["DOES NOT ADD UP"] * 2)
                self.assertIn(f"Day with the difference: {day}", self.check(STATEMENT)[1])
                self.assertIn(words, self.check(WALLET)[1])

    @staticmethod
    def sheet(path):
        rows = ms._workbook_rows(path, lambda book: ms.BALANCE_SHEET)
        return [[row.get(i, "") for i in range(max(row, default=0) + 1)] for row in rows]

    def test_only_the_first_amount_of_the_pdf_is_its_total(self):
        self.save_pdf("S$999.99", more=("Something else S$300.00",))
        self.read(expect=1)
        self.assertIn("S$999.99 on the statement, S$300.00 in the balance list", self.check(STATEMENT)[1])

    def test_a_balance_list_that_covers_only_a_part_of_the_month(self):
        self.drop(BALANCE)
        lines = [line for line in self.lines_out if line[0] <= "2026-12-20"]
        self.balance_file("Marketplace/Shopee/my_balance_transaction_report.shopee.20261125_20261220.xlsx", period=("2026-11-25", "2026-12-20"), rows=lines)
        self.read(expect=2)
        for name in (STATEMENT, WALLET):
            self.assertEqual(self.check(name), ("NOT CHECKED", "the balance list does not cover 21 December 2026 to 31 December 2026"))

    def test_a_withdrawal_that_is_still_in_process(self):
        rows = self.sheet(self.folder / "Shopee" / BALANCE)
        next(row for row in rows if row[2:3] == ["Automated Withdrawal"])[6] = "Processing"
        base.write_xlsx(self.folder / "Shopee" / BALANCE, {ms.BALANCE_SHEET: rows})
        self.read(expect=2)
        self.assertEqual(self.check(WALLET), ("NOT CHECKED", "a kind of line nobody has seen yet: 'Withdrawals, Processing'"))
        self.assertEqual([row[2] for row in self.rows() if row[1] == "Shopee"],
                         ["Withdrawal 10:00:00", "NOT COMPLETE: a kind of line nobody has seen yet: 'Withdrawals, Processing'"])

    def test_without_the_program_the_pdf_is_not_checked(self):
        self.no_tool = True
        self.read(expect=2)
        self.assertEqual(self.check(STATEMENT), ("NOT CHECKED", "pdftotext is not on this computer"))
        self.assertEqual(self.check(BY_DAY)[0], "NOT CHECKED")
        self.assertIn("31 December 2026 is not proven yet", self.check(BY_DAY)[1])

    def test_each_missing_file_is_named(self):
        for name, checks in ((PDF, (STATEMENT, BY_DAY)), (INCOME, (BY_DAY, ORDERS)), (BALANCE, (STATEMENT, BY_DAY, WALLET)), (LAZADA_INCOME, (LAZADA,)), (LAZADA_BALANCE, (LAZADA,))):
            with self.subTest(name):
                self.save_all()
                self.drop(name)
                self.read(keep=False, expect=2)
                self.assertEqual([self.check(check)[0] for check in checks], ["NOT CHECKED"] * len(checks))
                self.assertIn("is missing", self.check(checks[0])[1] + self.check(checks[-1])[1])

    def test_no_file_at_all(self):
        self.read(expect=2, month="2027-01")
        self.assertEqual(self.check(LAZADA)[1], "Lazada_IncomeReport_Jan2027.csv is missing; Lazada_MyBalance_Jan2027.xlsx is missing")
        self.assertEqual(re.findall(r"^  (OK|DOES)", self.said, re.M), [])
        self.assertEqual(self.lists(), [])

    def test_a_pdf_of_another_month_under_this_name(self):
        self.save_pdf(days=("2026-11-01", "2026-11-30"))
        self.read(expect=2)
        self.assertEqual(self.check(STATEMENT), ("NOT CHECKED", f"{PDF} is the statement of 1 November 2026 to 30 November 2026"))

    def test_a_pdf_whose_total_cannot_be_read(self):
        for total in ("S$30", "300.00"):
            with self.subTest(total):
                self.save_pdf(total)
                self.read(keep=False, expect=2)
                self.assertEqual(self.check(STATEMENT)[0], "NOT CHECKED")

    def test_an_income_file_that_ends_before_the_month_does(self):
        self.drop(INCOME)
        self.shopee = [row for row in self.shopee if row[2] not in ("2612FAKE000002", "2612FAKE000003")]
        self.income_file("Marketplace/Shopee/Income.released.sg.20261125_20261212.xlsx", period=("2026-11-25", "2026-12-12"))
        self.read(expect=2)
        self.assertEqual(self.check(STATEMENT)[0], "OK")
        self.assertEqual(self.check(BY_DAY), ("NOT CHECKED", "equal on 11 days. Not covered in full: 12 December 2026 to 31 December 2026"))
        self.assertEqual(self.check(ORDERS), ("NOT CHECKED", "1 order, each adds up to its payout, but the income file does not cover 13 December 2026 to 31 December 2026"))

    def test_an_order_whose_columns_do_not_add_up(self):
        self.shopee[-1][own_tests.base.SHOPEE_HEADER.index("Product Price")] = 49
        self.save_shopee()
        self.read(expect=1)
        self.assertEqual(self.check(ORDERS)[0], "DOES NOT ADD UP")

    def test_a_kind_of_line_nobody_has_seen(self):
        self.lines_out.append(("2026-12-22", "New Payout Kind", "Paid to the bank", "", -500))
        self.save_shopee()
        self.read(expect=2)
        self.assertEqual(self.check(WALLET)[0], "NOT CHECKED")
        self.assertIn("'New Payout Kind'", self.check(WALLET)[1])
        self.assertIn(["", "Shopee", "NOT COMPLETE: a kind of line nobody has seen yet: 'New Payout Kind'", "", "", "", ""], self.rows())

    def test_files_that_overlap_and_a_second_copy(self):
        """An earlier list ends on 5 December, before that day's withdrawal. An older copy of the same days does not count."""
        earlier = [line for line in self.lines_out if line[0] < "2026-12-05"]
        self.balance_file("Marketplace/Shopee/my_balance_transaction_report.shopee.20261101_20261205.xlsx", period=("2026-11-01", "2026-12-05"), rows=earlier)
        old = self.folder / "Shopee" / BALANCE.replace(".xlsx", " (1).xlsx")
        self.balance_file(f"Marketplace/Shopee/{old.name}", rows=self.lines_out[:2])
        os.utime(old, (1, 1))
        self.read()
        self.assertEqual([self.check(name)[0] for name in (STATEMENT, BY_DAY, WALLET)], ["OK"] * 3)
        self.assertIn(f"Not used, because a newer copy is there: {old.name}", self.said)
        self.assertEqual(self.rows()[1:], WholeMonthTest.PAYOUTS)

    def test_two_balance_files_that_do_not_join(self):
        """Each adds up by itself, but the second does not start where the first ended."""
        self.drop(BALANCE)
        for first, last, start in (("2026-12-01", "2026-12-15", 5000), ("2026-12-16", "2026-12-31", 9999)):
            rows = [line for line in self.lines_out if first <= line[0] <= last]
            name = f"my_balance_transaction_report.shopee.{first.replace('-', '')}_{last.replace('-', '')}.xlsx"
            self.balance_file(f"Marketplace/Shopee/{name}", period=(first, last), rows=rows, start=start)
        self.read(expect=1)
        self.assertEqual(self.check(WALLET)[0], "DOES NOT ADD UP")
        self.assertIn("19 December 2026", self.check(WALLET)[1])


class LazadaMonthTest(MonthCase):
    def test_the_last_statement_is_paid_on_the_first_of_the_next_month(self):
        self.settled.pop()
        self.save_lazada()
        self.read(expect=2)
        self.assertEqual(self.check(LAZADA), ("NOT CHECKED", "equal on 30 days. My Balance ends on 31 December 2026, and the end of the month is paid on 1 January 2027"))

    def cut(self, statements=("", "9"), balance=("", "9")):
        """Both Lazada files with only the days from and to these."""
        rows, settled = self.lazada, self.settled
        self.lazada = [row for row in rows if statements[0] <= str(ms.to_day(row[2], "")) <= statements[1]]
        self.settled = [line for line in settled if balance[0] <= line[0] <= balance[1]]
        self.save_lazada()
        self.lazada, self.settled = rows, settled

    def test_a_month_that_is_cut_off_is_never_ok(self):
        """Up to three days without a statement are normal, so only the other file can tell that days were left out."""
        for name, statements, balance, status, words in (
                ("no last days", ("", "2026-12-28"), ("", "9"), "DOES NOT ADD UP", "30 December 2026: S$0.00 on the statement, S$10.00 in My Balance"),
                ("no first days", ("2026-12-04", "9"), ("", "9"), "DOES NOT ADD UP", "2 December 2026: S$0.00 on the statement, S$100.00 in My Balance"),
                ("saved too early", ("", "2026-12-28"), ("", "2026-12-29"), "NOT CHECKED", "My Balance ends on 29 December 2026"),
                ("My Balance starts late", ("", "9"), ("2026-12-02", "9"), "NOT CHECKED", "My Balance starts on 2 December 2026, after the month began"),
                ("My Balance starts days late", ("", "9"), ("2026-12-05", "9"), "NOT CHECKED", "My Balance starts on 5 December 2026, after the month began")):
            with self.subTest(name):
                self.cut(statements, balance)
                self.read("--list-to", str(self.folder), "--records", str(self.dir / "records"), keep=False, expect=1 if status == "DOES NOT ADD UP" else 2)
                self.assertEqual(self.check(LAZADA)[0], status)
                self.assertIn(words, self.check(LAZADA)[1])
                newest = max(int(re.search(r"_v(\d+)", name)[1]) for name in self.lists())
                self.assertIn(["", "Lazada", f"NOT PROVEN YET: {LAZADA}: {status}", "", "", "", ""], self.rows(newest))
                for old in [*self.folder.glob("*.csv"), *(self.dir / "records").iterdir()]:
                    old.unlink()

    def test_days_without_a_statement_are_fine_when_nothing_was_paid(self):
        self.cut()
        self.lazada = [row for row in self.lazada if row[2] != "08 Dec 2026"]
        self.settled = [line for line in self.settled if line[0] != "2026-12-09" or line[1] == "Withdrawal"]
        self.save_lazada()
        self.read()

    def test_statements_without_a_pay_day(self):
        for row in self.lazada:
            row[7] = "" if row[2] == "05 Dec 2026" else row[7]
        self.save_lazada()
        self.read(expect=2)
        self.assertEqual(self.check(LAZADA), ("NOT CHECKED", "the income report does not say when these statements were paid: 5 December 2026"))

    def test_one_heading_too_many_stops_the_read(self):
        """A failed withdrawal must not get into the list because nobody read the column that says so."""
        self.save_lazada(header=(*ms.LAZADA_BALANCE_COLUMNS, "Status"), more=("Failed",))
        self.read(expect=2)
        self.assertEqual(self.check(LAZADA), ("NOT CHECKED", f"{LAZADA_BALANCE}: nobody has seen these headings yet: Status"))
        self.assertFalse([row for row in self.rows() if row[1] == "Lazada" and row[3]])
        with mock.patch.object(ms, "LAZADA_BALANCE_NOT_NEEDED", ("Status",)):
            self.read()

    def test_a_column_without_a_heading_or_one_heading_twice_stops_the_read(self):
        for header, words in (((*ms.LAZADA_BALANCE_COLUMNS, ""), "a column without a heading"), ((*ms.LAZADA_BALANCE_COLUMNS, "Amount"), "Amount")):
            with self.subTest(words):
                self.save_lazada(header=header, more=("1.00",))
                self.read(keep=False, expect=2)
                self.assertIn(words, self.check(LAZADA)[1])

    def test_a_withdrawal_without_a_minus(self):
        """Nobody knows yet how Lazada writes it. As a payment into the balance it would be wrong in the list."""
        self.settled[1] = (*self.settled[1][:3], 8000)
        self.save_lazada()
        self.read(expect=2)
        self.assertIn("a withdrawal without a minus", self.check(LAZADA)[1])
        self.assertIn("NOT IN THIS LIST", [row for row in self.rows() if row[1] == "Lazada"][0][2])

    def test_a_settlement_that_differs_names_its_day(self):
        self.settled[2] = (*self.settled[2][:3], 9990)
        self.save_lazada()
        self.read(expect=1)
        self.assertEqual(self.check(LAZADA)[0], "DOES NOT ADD UP")
        self.assertIn("2 December 2026: S$100.00 on the statement, S$99.90 in My Balance", self.check(LAZADA)[1])

    def test_headings_nobody_has_seen(self):
        self.save_lazada(header=("Day", "What", "Number", "Sum"))
        self.read(expect=2)
        self.assertEqual(self.check(LAZADA), ("NOT CHECKED", f"{LAZADA_BALANCE}: nobody has seen these headings yet: Day, What, Number, Sum"))
        self.assertIn(["", "Lazada", f"NOT IN THIS LIST: {LAZADA_BALANCE}: nobody has seen these headings yet: Day, What, Number, Sum", "", "", "", ""], self.rows())

    def test_a_row_of_data_is_never_shown_as_headings(self):
        self.save_lazada(header=("2026-12-31", "Bank", "123-456789-0", "60.00"))
        self.read(expect=2)
        self.assertNotIn("456789", self.said)

    def test_a_kind_nobody_has_seen(self):
        self.settled.append(("2027-01-01", "Bank Payout", "FAKE-S5", -100))
        self.settled.append(("2026-12-10", "Bank Payout", "FAKE-S6", -100))
        self.save_lazada()
        self.read(expect=2)
        self.assertIn("'Bank Payout'", self.check(LAZADA)[1])

    def test_a_statement_file_that_ends_early(self):
        self.lazada = [row for row in self.lazada if row[2] == "01 Dec 2026"]
        self.save_lazada()
        self.read(expect=2)
        self.assertIn("No statement for 2 December 2026 to 31 December 2026", self.check(LAZADA)[1])

    def test_a_csv_that_excel_saved_again(self):
        """Excel rounds the long order numbers, so two orders can become one."""
        path = self.folder / "Lazada" / LAZADA_INCOME
        path.write_text(path.read_text(encoding="utf-8-sig").replace(";900000;", ";1.76509E+14;"), encoding="utf-8-sig")
        self.read(expect=2)
        self.assertEqual(self.check(LAZADA)[0], "NOT CHECKED")
        self.assertIn("was opened and saved in Excel", self.check(LAZADA)[1])


class ReadAgainTest(MonthCase):
    """A list is never written over: somebody may have typed in it."""

    def test_the_same_files_make_no_second_list(self):
        self.read()
        path = self.folder / LIST.format(1)
        path.write_text("typed by somebody", encoding="utf-8")
        self.read()
        self.assertEqual((self.lists(), path.read_text(encoding="utf-8")), ([LIST.format(1)], "typed by somebody"))
        self.assertIn("Nothing has changed since the last reading", self.said)

    def test_a_second_set_makes_a_new_list_and_says_what_changed(self):
        self.read()
        first = (self.folder / LIST.format(1)).read_bytes()
        self.lines_out.append(("2026-12-30", "Withdrawals", "Withdrawal", "", -3000))
        self.save_shopee()
        self.read()
        self.assertEqual((self.lists(), (self.folder / LIST.format(1)).read_bytes()), ([LIST.format(1), LIST.format(2)], first))
        self.assertEqual(len(self.rows(2)), len(self.rows(1)) + 1)
        self.assertIn("New in the list: 30 December 2026, Shopee, Withdrawal 10:00:00, S$30.00", self.said)

    def test_a_late_line_of_lazada_is_named_and_needs_no_new_list(self):
        self.read()
        self.lazada_day("30 Dec 2026", "31 Dec 2026", 500)
        self.settled[-2] = (*self.settled[-2][:3], 6500)
        self.save_lazada()
        self.read()
        self.assertIn("Lazada statements, 30 December 2026: S$60.00 before, S$65.00 now", self.said)
        self.assertEqual(self.lists(), [LIST.format(1)])
        self.assertEqual(len(list((self.dir / "records").iterdir())), 2)
        self.read()
        self.assertIn("Nothing has changed since the last reading", self.said)

    def test_a_changed_withdrawal_is_always_on_the_screen(self):
        """Ten changes fit on the screen. Withdrawals come first and are never cut off."""
        self.read()
        for number in range(3, 25):
            self.lazada_day(f"{number:02d} Dec 2026", f"{number + 1:02d} Dec 2026", 100)
        self.settled = [(day, kind, n, cents + 100 if kind == "Settlement" and "2026-12-04" <= day <= "2026-12-25" else cents) for day, kind, n, cents in self.settled]
        self.save_lazada()
        self.lines_out += [("2026-12-29", "Withdrawals", "Withdrawal", "", -100 - number) for number in range(12)]
        self.save_shopee()
        self.read()
        self.assertEqual(self.said.count("New in the list: 29 December 2026, Shopee, Withdrawal"), 12)
        self.assertIn("and 12 more", self.said)

    def test_only_a_changed_withdrawal_makes_a_new_list(self):
        """The PDF comes a day later. The accountant does not have to type everything again."""
        self.drop(PDF)
        self.read(expect=2)
        self.assertIn("NOT PROVEN YET", self.rows()[3][2])
        self.save_pdf()
        self.read()
        self.assertEqual(self.lists(), [LIST.format(1)])
        self.assertIn(f"The withdrawals are the same, so {LIST.format(1)} stays the newest list. The totals of both platforms are OK now", self.said)
        self.save_pdf("S$1.00")
        self.read(expect=1)
        self.assertEqual(self.lists(), [LIST.format(1)])
        self.assertIn("Not sure now: Shopee, NOT PROVEN YET: Monthly statement and balance list: DOES NOT ADD UP", self.said)
        self.read(expect=1)
        self.assertIn("Nothing has changed", self.said)

    def test_a_list_saved_under_another_ending_still_counts(self):
        (self.folder / (LIST.format(3)[:-4] + " typed.xlsx")).write_text("x", encoding="utf-8")
        self.read()
        self.assertTrue((self.folder / LIST.format(4)).is_file())

    def test_a_list_that_appears_at_the_last_moment_is_not_written_over(self):
        path = self.folder / LIST.format(1)
        path.write_text("typed by somebody", encoding="utf-8")
        with mock.patch.object(month_files.Kept, "_newest", return_value=0):
            self.read(expect=2)
        self.assertEqual(path.read_text(encoding="utf-8"), "typed by somebody")
        self.assertIn(f"{path.name} could not be written", self.said)

    def test_a_list_that_is_gone_is_made_again(self):
        self.read()
        (self.folder / LIST.format(1)).unlink()
        self.read()
        self.assertEqual(len(self.lists()), 1)

    def test_a_platform_that_cannot_be_read_any_more_makes_a_new_list_and_so_does_its_return(self):
        """Else the accountant reads the old list as complete. That one stays as it is, with the withdrawals."""
        self.read()
        first = (self.folder / LIST.format(1)).read_bytes()
        self.drop(BALANCE)
        for _ in range(2):
            self.read(expect=2)
            self.assertEqual((self.lists(), (self.folder / LIST.format(1)).read_bytes()), ([LIST.format(1), LIST.format(2)], first))
        self.assertEqual([row[:3] for row in self.rows(2) if row[1] == "Shopee"], [["", "Shopee", f"NOT IN THIS LIST: {BALANCE.replace('20261125', '20261201')} is missing"]])
        self.save_shopee()
        self.read()
        self.assertEqual(self.rows(3), self.rows(1))

    def test_what_the_screen_says_when_a_platform_cannot_be_read_any_more(self):
        """Its withdrawals are not gone, and its days are not zero: nobody knows them now."""
        self.read()
        self.drop(BALANCE)
        self.read(expect=2)
        self.assertIn(f"Shopee was read last time and not now: its withdrawals are only in {LIST.format(1)}", self.said)
        self.assertNotIn("No longer in the list", self.said)
        self.assertNotIn("S$0.00 now", self.said)

    def test_neither_platform_can_be_read(self):
        """Without an earlier list there is nothing to correct."""
        self.drop(BALANCE)
        self.drop(LAZADA_BALANCE)
        self.read(expect=2)
        self.assertEqual(self.lists(), [])
        self.assertIn("No list: the withdrawals of neither platform could be read", self.said)
        self.save_shopee()
        self.read(expect=2)
        self.drop(BALANCE)
        self.read(expect=2)
        self.assertEqual([row[1:3] for row in self.rows(2)[1:]], [["Shopee", f"NOT IN THIS LIST: {BALANCE.replace('20261125', '20261201')} is missing"], ["Lazada", f"NOT IN THIS LIST: {LAZADA_BALANCE} is missing"]])

    def test_a_list_that_is_less_sure_than_before_is_a_new_one_and_so_is_a_sure_one(self):
        """A withdrawal that is still in process is no withdrawal yet, so the amounts are the same (#520 row 226)."""
        self.read()
        self.lines_out.append(("2026-12-30", "Withdrawals, Processing", "Withdrawal", "", -3000))
        self.save_shopee()
        for _ in range(2):
            self.read(expect=2)
            self.assertEqual(self.lists(), [LIST.format(1), LIST.format(2)])
        self.assertEqual([row for row in self.rows(2) if "NOT COMPLETE" not in row[2] and "NOT PROVEN" not in row[2]], self.rows(1))
        self.assertIn("NOT COMPLETE: a kind of line nobody has seen yet: 'Withdrawals, Processing'", [row[2] for row in self.rows(2)])
        self.lines_out.pop()
        self.save_shopee()
        self.read()
        self.assertEqual(self.rows(3), self.rows(1))

    def test_a_missing_file_that_has_no_withdrawal_completes_the_list_too(self):
        self.drop(LAZADA_BALANCE)
        self.read(expect=2)
        self.settled = [line for line in self.settled if line[1] != "Withdrawal"]
        self.save_lazada()
        self.read()
        self.assertEqual(self.lists(), [LIST.format(1), LIST.format(2)])
        self.assertEqual([row for row in self.rows(2) if row[1] == "Lazada"], [])

    def test_a_missing_file_that_arrives_completes_the_list(self):
        self.drop(LAZADA_BALANCE)
        self.read(expect=2)
        self.assertEqual(self.rows()[-1], ["", "Lazada", f"NOT IN THIS LIST: {LAZADA_BALANCE} is missing", "", "", "", ""])
        self.save_lazada()
        self.read()
        self.assertEqual(self.rows(2)[1:], WholeMonthTest.PAYOUTS)

    def out_of_the_list(self, day="2026-12-19"):
        """The same files, and in Shopee's balance list a withdrawal is gone."""
        self.lines_out = [line for line in self.lines_out if (line[0], "Withdrawal" in line[1]) != (day, True)]
        self.save_shopee()

    GONE = "No longer in the list: 19 December 2026, Shopee, Automated Withdrawal 10:00:00, S$120.00"

    def test_a_platform_that_is_back_is_compared_with_the_last_reading_that_had_it(self):
        for missing in (1, 3):
            with self.subTest(readings_without_it=missing):
                self.setUp()
                self.read()
                self.drop(BALANCE)
                for number in range(missing):
                    self.read(expect=2)
                    self.settled.append((f"2026-12-{20 + number}", "Withdrawal", f"1765089660000010{number}", -100))  # so the next reading is kept too
                    self.save_lazada()
                self.out_of_the_list()
                self.read()
                self.assertEqual(len(list((self.dir / "records").iterdir())), missing + 2)
                self.assertIn(self.GONE, self.said)
                self.assertNotIn("New in the list: 5 December", self.said)
                self.assertNotRegex(self.said, r"Shopee order income, \d", "no day has another amount")

    def test_a_platform_that_is_back_unchanged_has_no_change(self):
        self.read()
        self.drop(BALANCE)
        self.read(expect=2)
        self.save_shopee()
        self.read()
        self.assertEqual(self.rows(3), self.rows(1))
        self.assertNotRegex(self.said, "in the list: |S\\$0.00 before")
        self.assertIn("The balance: NOT CHECKED before, OK now", self.said)
        self.assertIn("Not read last time, so compared with the newest reading that had it: Shopee order income, Shopee withdrawals", self.said)
        self.read()
        self.assertIn(f"Nothing has changed since the last reading. The newest list is {LIST.format(3)}", self.said)

    def test_each_platform_has_its_own_last_reading(self):
        """Shopee was last there in the first reading, Lazada in the second. Both lose a withdrawal meanwhile."""
        self.read()
        self.drop(BALANCE)
        self.read(expect=2)
        self.drop(LAZADA_BALANCE)
        self.read(expect=2)
        self.settled = [line for line in self.settled if line[1] != "Withdrawal"]
        self.save_lazada()
        self.out_of_the_list()
        self.read()
        found = [line.strip() for line in self.said.splitlines() if "in the list: " in line]
        self.assertEqual(found, [self.GONE, "No longer in the list: 9 December 2026, Lazada, Withdrawal 17650896600000001, S$80.00"])

    def test_the_newest_reading_that_had_it_counts_and_no_older_one(self):
        """The first list had the withdrawal of 19 December, the second one not any more, and that was told then."""
        self.read()
        self.out_of_the_list()
        self.read()
        self.assertIn(self.GONE, self.said)
        self.drop(BALANCE)
        self.read(expect=2)
        self.save_shopee()
        self.read()
        self.assertNotIn("in the list: ", self.said)

    def test_a_list_that_was_refused_is_no_reading_of_its_days(self):
        """A line is missing in the balance list, so the list is refused. What is left of its days is compared with nothing, before and after."""
        for first in (False, True):
            with self.subTest(good_reading_before=first):
                self.setUp()
                if first:
                    self.read()
                balance = self.folder / "Shopee" / BALANCE
                rows = TotalTest.sheet(balance)
                base.write_xlsx(balance, {ms.BALANCE_SHEET: [row for row in rows if row[3:4] != ["2612FAKE000002"]]})
                self.read(expect=1)
                self.assertNotRegex(self.said, r"Shopee order income, \d")
                self.save_shopee()
                self.read()
                self.assertNotRegex(self.said, r"Shopee order income, \d")

    def test_days_of_lazada_that_were_not_there_are_compared_with_the_reading_before(self):
        """Its daily statements are in the income report, a file of its own."""
        self.read()
        self.drop(LAZADA_INCOME)
        self.read(expect=2)
        self.assertNotIn("Lazada statements", self.said)
        for row in self.lazada:
            if row[2][:6] == "10 Dec" and row[4] == "11.00":
                row[4] = "12.00"
        self.save_lazada()
        self.read(expect=1)
        self.assertEqual([line.strip() for line in self.said.splitlines() if line.startswith("  Lazada statements")], ["Lazada statements, 10 December 2026: S$10.00 before, S$11.00 now"])

    def test_days_that_are_read_for_the_first_time_are_kept(self):
        """Without My Balance no check and no line of the list changes, but the next reading needs these days."""
        self.drop(LAZADA_INCOME)
        self.drop(LAZADA_BALANCE)
        self.read(expect=2)
        self.save_lazada()
        self.drop(LAZADA_BALANCE)
        self.read(expect=2)
        self.assertEqual(len(list((self.dir / "records").iterdir())), 2)
        self.assertIn("Read for the first time, so there is nothing to compare it with: Lazada statements", self.said)
        self.assertNotIn("S$0.00 before", self.said)
        self.read(expect=2)
        self.assertIn("Nothing has changed since the last reading", self.said)

    def test_an_older_record_that_is_needed_and_damaged_stops_before_anything_is_written(self):
        self.read()
        self.drop(BALANCE)
        self.read(expect=2)
        sorted((self.dir / "records").iterdir())[0].write_text("{", encoding="utf-8")
        self.save_shopee()
        self.read(expect=2)
        self.assertEqual(self.lists(), [LIST.format(1), LIST.format(2)])

    def test_the_list_says_that_the_month_is_not_proven(self):
        self.save_pdf("S$299.00")
        self.read(expect=1)
        self.assertIn(["", "Shopee", f"NOT PROVEN YET: {STATEMENT}: DOES NOT ADD UP", "", "", "", ""], self.rows())

    def test_a_damaged_record_stops_before_anything_is_written(self):
        self.read()
        next((self.dir / "records").iterdir()).write_text("{", encoding="utf-8")
        self.read(expect=2)
        self.assertEqual(self.lists(), [LIST.format(1)])

    def test_the_record_holds_no_order_number(self):
        self.read()
        text = next((self.dir / "records").iterdir()).read_text(encoding="utf-8")
        self.assertNotRegex(text, "FAKE00")
        self.assertEqual(json.loads(text)["month"], "2026-12")


if __name__ == "__main__":
    unittest.main()
