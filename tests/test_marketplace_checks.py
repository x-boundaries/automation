"""Offline tests for the checks on Shopee's and Lazada's files (marketplace_checks.py).

Every name, order number, rate and amount here is made up. The files are the ones of test_marketplace_month_files.py and
SiteGiant's exports of test_marketplace_sales.py, and every test runs the real command over them. The list of known fees
is the public example.
"""

import contextlib
import csv
import io
import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_checks as checks  # noqa: E402
import marketplace_month_files as month_files  # noqa: E402
import marketplace_statements as ms  # noqa: E402
import test_marketplace_match as base  # noqa: E402
import test_marketplace_month_files as month_tests  # noqa: E402
import test_marketplace_sales as sales_tests  # noqa: E402

EXAMPLE = REPO / "config" / "marketplace_known_fees.example.json"
PROGRAMME = "Example Programme 5% cap $10"
NEW_FEE, RATE, FILE, ADDS_UP, OPENING, SOURCES, SHARE = (
    "New or renamed fee", "Fee rates", "Changed file", "Adds up", "Balance at the start", "Two sources", "Share of a fee")
OK, LOOK, NOT_CHECKED = "OK", "LOOK AT THIS", "NOT CHECKED"
OTHER_HEADINGS = [c for c in ms.SHOPEE_OTHER_COLUMNS if c not in (*base.SHOPEE_HEADER, "Amount Paid By Buyer")]


class ChecksCase(month_tests.MonthCase):
    """December 2026 with all five files and SiteGiant's reports, read on 20 February 2027. Fees are at the example's rates unless a test says otherwise."""

    def setUp(self):
        self.programmes = []  # (order, name, cents)
        self.shopee_headings = OTHER_HEADINGS
        super().setUp()
        self.read_on = "2027-02-20"
        self.known = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.said = ""

    def only_mine(self):
        """Without the orders of test_marketplace_month_files.py, which have no fees."""
        self.shopee, self.adjustments, self.programmes, self.lazada = [], [], [], []
        self.lines_out = [line for line in self.lines_out if line[1] == "Withdrawals"]
        self.settled = [line for line in self.settled if line[1] == "Withdrawal"]
        for rows in self.payments.values():
            rows.clear()

    # --- the files
    def save_pdf(self, total=None, **options):
        paid = sum(cents for day, kind, *_, cents in self.lines_out if kind == "Order Income" and "2026-12-01" <= day <= "2026-12-31")
        super().save_pdf(total or f"S${paid / 100:,.2f}", **options)

    def income_file(self, name="income.xlsx", period=None, **options):
        names = list(dict.fromkeys(name for _, name, _ in self.programmes))
        rows = [[str(n), order, *(base.money(cents) if name == one else "0" for one in names)] for n, (order, name, cents) in enumerate(self.programmes, 1)]
        path = self.dir / name
        self.income_workbook(path, period=period, income=[[*base.SHOPEE_HEADER, "Amount Paid By Buyer", *self.shopee_headings], *self.shopee],
                             programmes=[["", "", "Service Fee (incl. GST)"], ["Sequence No.", "Order ID", *names], *rows], **options)
        return path

    def month_before(self, start=5000, last="2026-11-30", lines=()):
        """November's two Shopee files, each with nothing but `lines` in the balance list."""
        name = f"my_balance_transaction_report.shopee.20261101_{last.replace('-', '')}.xlsx"
        self.balance_file(f"Marketplace/Shopee/{name}", period=("2026-11-01", last), rows=[("2026-11-03", "Withdrawals", "Withdrawal", "", -100), *lines], start=start + 100)

    def sold(self, order, price=10000, day="2026-12-10", own=True, listed=True, paid=None, voucher=0, rebate=0, programme=PROGRAMME, **fees):
        """A Shopee order in its own files, in SiteGiant's report, or in both. Fees in cents, at the known rates when not given."""
        price_paid = price - voucher + rebate
        commission, service, payment = (fees.get(name, round(price_paid * rate)) for name, rate in (("commission", 0.12 if day >= "2026-12-15" else 0.10), ("service", 0.05), ("transaction", 0.03)))
        payout = price_paid - commission - service - payment
        if own:
            paid = paid or str(date.fromisoformat(day) + timedelta(days=5))
            self.released(order, payout, day=paid, created=day, price=price, voucher=-voucher, rebate=rebate, commission=-commission, service=-service, transaction=-payment)
            if service:
                self.programmes.append((order, programme, -service))
        if listed:
            self.shopee_row(order, price_paid, day, commission=commission, service=service, transaction=payment, rebate=rebate, voucher=voucher)

    def waiting(self, order, day, status="Shipped", total=10000):
        """An order as SiteGiant shows it before its payout: it has its total from the first day, and no payout, fee or refund."""
        row = self.shopee_row(order, 0, day, status=status)
        row["Total Order Amount (SGD)"], row["Customer Paid Shipping (SGD)"] = base.money(total), "1.99"
        return row

    def nobody_knows(self, order, cents=-900, day="2026-12-20", kind="Example Penalty", reason=""):
        """A line of the Adjustment sheet of a kind that no reader knows. The balance list lacks it."""
        self.adjust(order, cents, kind, reason, day=day)

    def item(self, order, price=10000, line="1", day=12, created="10 Dec 2026", listed=False, **fees):
        """One item of a Lazada order in its income report, paid into the balance the day after. More fees by their Lazada name."""
        amounts = {"Item Price Credit": price, "Commission": -price // 10, "Payment Fee": -price * 3 // 100, "SPA program Fee": -price * 4 // 100, **fees}
        for fee, cents in amounts.items():
            self.lazada_line(order, fee, cents, line=line, day=f"{day:02d} Dec 2026", created=created)
            self.lazada[-1][1], self.lazada[-1][7] = f"FAKE-{day:02d} Dec 2026", f"{day + 1:02d} Dec 2026"
        self.settled.append((f"2026-12-{day + 1:02d}", "Settlement", f"FAKE-{len(self.settled)}", sum(amounts.values())))
        if listed:
            row = self.lazada_row(order, "2026-12-10")
            row["Transaction Date"] = f"{day} Dec 2026"
            row.update({fee: base.money(cents) for fee, cents in amounts.items() if fee in row})
            self.headers["Lazada"] = [*sales_tests.LAZADA_TEXT, *sales_tests.LAZADA_FEES, "SPA program Fee"]
            row["SPA program Fee"] = base.money(amounts["SPA program Fee"])
        return amounts

    def sitegiant(self):
        return [self.export(platform.lower(), self.headers[platform], rows) for platform, rows in self.payments.items() if rows]

    def every_lazada_day(self):
        """A line without an order on every day, so that the report covers the month."""
        for n in range(1, 32):
            self.lazada_line("", "Strategic Seller Program Participation Fee", -100, line=f"d{n}", day=f"{n:02d} Dec 2026")

    # --- a run and what it says
    def look(self, month="2026-12", expect=None, save=True, sitegiant=None, more=()):
        """Run the command and read what it wrote."""
        if save:
            self.save_all()
        known, out = self.dir / "known.json", self.dir / "checks.json"
        known.write_text(json.dumps(self.known), encoding="utf-8")
        exports = self.sitegiant() if sitegiant is None else sitegiant
        argv = ["--month", month, "--folder", str(self.folder), "--known", str(known), "--records", str(self.dir / "records"), "--out", str(out), *more]
        code = self.command(argv + (["--sitegiant", *map(str, exports)] if exports else []))
        self.result = json.loads(out.read_text(encoding="utf-8"))
        statuses = {row["status"] for row in self.result["results"]}
        self.assertEqual(code, 1 if LOOK in statuses else 2 if NOT_CHECKED in statuses else 0)
        if expect is not None:
            self.assertEqual(code, expect, self.said)
        for row in self.result["results"]:  # a finding and its mark always go together
            self.assertEqual(row["status"] == LOOK, bool(self.found(row["check"], row["platform"], row["month"])), row)

    def command(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = checks.main(argv)
        self.said = out.getvalue() + err.getvalue()
        return code

    def row(self, check, platform="Shopee", month="2026-12"):
        """(status, text) of one check."""
        (row,) = [r for r in self.result["results"] if (r["check"], r["platform"], r["month"]) == (check, platform, month)]
        return row["status"], row["text"]

    def found(self, check, platform="Shopee", month="2026-12"):
        return [f for f in self.result["findings"] if (f["check"], f["platform"], f["month"]) == (check, platform, month)]

    def one(self, check, platform="Shopee", month="2026-12"):
        found = self.found(check, platform, month)
        self.assertEqual(len(found), 1, self.said)
        self.assertEqual(self.row(check, platform, month)[0], LOOK)
        return found[0]


class NewFeeTest(ChecksCase):
    REWARD = "(MP) Example Reward for {}"

    def booked(self, text, cents=-1200, day="2026-12-14", order=""):
        self.lines_out.append((day, "Adjustment", text, order, cents))

    def test_only_known_names(self):
        self.booked(self.REWARD.format("Dec 27'"), 300)
        self.booked(self.REWARD.format("SEPTEMBER 2026 #77"), 300)
        self.booked(self.REWARD.format("Oct").upper(), 300)
        self.adjusted("2612FAKE000002", -447, own_text := month_tests.own_tests.HANDLING, day="2026-12-20")
        self.assertIn("{}", own_text)
        self.look()
        self.assertEqual(self.row(NEW_FEE), (OK, "7 names with money, all known"))

    def test_a_new_name_is_found_with_its_money_and_first_day(self):
        self.booked("Example Handling Charge 14/12/2026 ref 9917")
        self.booked("Example Handling Charge 15/12/2026 ref 9918", -300, "2026-12-15")
        self.look()
        finding = self.one(NEW_FEE)
        self.assertEqual((finding["title"], finding["cents"], finding["first"], finding["last"]), ("New fee on Shopee: Example Handling Charge ref", 1500, "2026-12-14", "2026-12-15"))
        self.assertEqual(finding["saw"], ['Shopee booked "Example Handling Charge ref" in these files since 14 December 2026. In December 2026: -S$15.00',
                                          "No other name stopped at the same time, so it is probably new and not renamed"])
        self.assertEqual(self.row(NEW_FEE)[1], "6 names with money, 1 of them not on the list")

    def test_a_new_name_without_money_is_no_finding(self):
        self.booked("Example Handling Charge", 0)
        self.look()
        self.assertEqual((self.row(NEW_FEE)[0], self.found(NEW_FEE)), (OK, []))

    def test_a_line_of_an_order_has_the_order_and_not_its_number_in_the_name(self):
        self.booked("(MP) Example Charge for order 2612FAKE000002", order="2612FAKE000002")
        self.look()
        finding = self.one(NEW_FEE)
        self.assertEqual((finding["title"], finding["orders"]), ("New fee on Shopee: MP Example Charge for order", ["2612FAKE000002"]))
        self.assertIn("on 1 order", finding["saw"][0])
        self.assertNotIn("FAKE", self.said)

    def programmes_from(self, day, old=PROGRAMME, new="Example Programme 5% cap $20", keep=False):
        """An order every second day of December. From `day` on the programme has its new name, or both with `keep`."""
        for n in range(1, 29, 2):
            name = new if n >= day else old
            self.sold(f"2612FAKEP{n:05d}", day=f"2026-12-{n:02d}", paid="2026-12-30", programme=name)
            if keep:
                self.sold(f"2612FAKEQ{n:05d}", day=f"2026-12-{n:02d}", paid="2026-12-30", programme=old)

    def test_a_programme_with_a_new_name(self):
        """The rate and the cap are a part of its name. The old one stopped, so it is probably the same fee."""
        self.programmes_from(15)
        self.look()
        finding = self.one(NEW_FEE)
        self.assertEqual((finding["title"], finding["cents"], len(finding["orders"])), ("New fee on Shopee: Example Programme 5% cap $20", 3500, 7))
        self.assertEqual(finding["saw"][1], '"Example Programme 5% cap $10" was there for the last time on 13 December 2026, so this is probably its new name')
        self.known["names"]["Shopee programme fee"].append("Example Programme 5% cap $20")
        self.look()
        self.assertEqual(self.row(NEW_FEE)[0], OK)

    def test_a_programme_that_comes_beside_the_old_one_is_new(self):
        self.programmes_from(15, keep=True)
        self.look()
        self.assertIn("probably new and not renamed", self.one(NEW_FEE)["saw"][1])

    def test_of_two_names_that_stopped_the_most_alike_is_the_old_name(self):
        """Another scheme stopped later, so nearer to the first day of the new name."""
        for n in range(1, 13, 2):
            self.sold(f"2612FAKEP{n:05d}", day=f"2026-12-{n:02d}")
            self.sold(f"2612FAKEQ{n:05d}", day=f"2026-12-{n + 2:02d}", programme="Another Scheme")
        for n in range(15, 29, 2):
            self.sold(f"2612FAKEP{n:05d}", day=f"2026-12-{n:02d}", paid="2026-12-30", programme="Example Programme 5% cap $20")
        self.known["names"]["Shopee programme fee"].append("Another Scheme")
        self.look()
        self.assertIn('"Example Programme 5% cap $10" was there for the last time on 11 December 2026', self.one(NEW_FEE)["saw"][1])

    def test_a_name_that_stopped_long_before_is_not_the_old_name(self):
        for n in range(1, 8):
            self.sold(f"2612FAKEP{n:05d}", day=f"2026-12-{n:02d}")
        self.sold("2612FAKEP00022", day="2026-12-22", programme="Example Programme 5% cap $20")
        self.look()
        self.assertIn("probably new and not renamed", self.one(NEW_FEE)["saw"][1])

    def test_a_service_fee_that_its_sheet_does_not_name(self):
        self.sold("2612FAKEP00001")
        self.programmes.clear()
        self.look()
        self.assertEqual(self.row(NEW_FEE)[0], NOT_CHECKED)
        self.assertIn("the sheet Service Fee Details does not name the whole programme fee of 1 order", self.row(NEW_FEE)[1])

    def test_a_service_fee_without_a_name_of_an_order_from_before_the_run(self):
        """The fee is of the month it was paid in: the month of the order can be one that nobody looks at."""
        self.sold("2609FAKEP00001", day="2026-09-20", paid="2026-12-05")
        self.programmes.clear()
        self.look()
        self.assertEqual(self.row(NEW_FEE)[0], NOT_CHECKED)
        self.assertIn("does not name the whole programme fee of 1 order", self.row(NEW_FEE)[1])

    def test_a_programme_of_an_order_from_before_the_run(self):
        """Its month is one that nobody looks at, so it counts in the month in which Shopee paid it."""
        for number, paid in (("2609FAKEP00001", "2026-12-05"), ("2609FAKEP00002", "2026-11-27")):
            self.sold(number, day="2026-09-20", paid=paid, programme="Another Scheme", listed=False)
            self.adjusted(number, -447, month_tests.own_tests.HANDLING, day="2026-12-20")  # a line after the payout does not move it
        self.look()
        for month, number in (("2026-11", "2609FAKEP00002"), ("2026-12", "2609FAKEP00001")):
            finding = self.one(NEW_FEE, month=month)
            self.assertEqual((finding["title"], finding["cents"], finding["orders"], finding["first"]), ("New fee on Shopee: Another Scheme", 500, [number], "2026-09-20"))
        self.assertIn("since 20 September 2026. In December 2026: -S$5.00 on 1 order", self.one(NEW_FEE)["saw"][0])
        self.assertEqual(self.found(NEW_FEE, month="2026-10"), [])

    def test_an_order_from_before_the_run_with_two_payouts(self):
        """It counts once, in the last month of the run that has a payout. A file can go on after the run."""
        for paid in ("2026-11-27", "2026-12-05"):
            self.sold("2608FAKEP00001", day="2026-08-20", paid=paid, programme="Another Scheme", listed=False)
        for run in ("2026-11", "2026-12"):
            with self.subTest(run):
                self.look(run)
                self.assertEqual([(f["month"], f["cents"]) for f in self.result["findings"] if f["check"] == NEW_FEE], [(run, 1000)])

    def test_a_programme_of_an_order_that_was_paid_before_the_run(self):
        """The income file begins in November. The run of February looks at December and later, and an earlier run had this order."""
        self.sold("2611FAKEP00001", day="2026-11-10", paid="2026-11-27", programme="Another Scheme", listed=False)
        self.look("2027-02")
        self.assertEqual([f for f in self.result["findings"] if f["check"] == NEW_FEE], [])
        self.look("2027-01")
        self.assertEqual(self.one(NEW_FEE, month="2026-11")["orders"], ["2611FAKEP00001"])

    def test_an_order_in_two_income_files_counts_once(self):
        self.sold("2612FAKEP00001", programme="Example Programme 5% cap $20")
        self.save_all()
        self.income_file("Marketplace/Shopee/Income.released.sg.20261120_20261231.xlsx", period=("2026-11-20", "2026-12-31"))
        self.look(save=False)
        self.assertEqual(self.one(NEW_FEE)["cents"], 500)
        self.assertEqual(self.row(NEW_FEE)[1], "9 names with money, 1 of them not on the list")

    def test_a_fee_name_of_lazada_that_no_reader_knows(self):
        self.item("880001", **{"Example Traffic Fee": -250})
        self.item("880002", day=14, **{"Example Traffic Fee": -150})
        self.look()
        finding = self.one(NEW_FEE, "Lazada")
        self.assertEqual((finding["title"], finding["cents"], finding["orders"], finding["first"]), ("New fee on Lazada: Example Traffic Fee", 400, ["880001", "880002"], "2026-12-12"))
        self.assertIn("unknown fee name 'Example Traffic Fee'", self.row(ADDS_UP, "Lazada")[1])
        self.assertEqual(self.row(ADDS_UP, "Lazada")[0], NOT_CHECKED)

    def test_a_line_of_lazada_without_a_fee_name_stops_the_file(self):
        self.lazada_line("880001", "", -250, day="12 Dec 2026", created="10 Dec 2026")
        self.look()
        self.assertEqual((self.row(NEW_FEE, "Lazada")[0], self.found(NEW_FEE, "Lazada")), (NOT_CHECKED, []))

    def test_a_missing_file_is_never_ok(self):
        self.look()
        self.assertEqual(self.row(NEW_FEE)[0], OK)
        self.drop(month_tests.BALANCE)
        self.look(save=False)
        self.assertEqual(self.row(NEW_FEE)[0], NOT_CHECKED)
        self.assertIn(f"{month_tests.BALANCE.replace('20261125', '20261201')} is missing", self.row(NEW_FEE)[1])
        self.save_all()
        self.drop(month_tests.INCOME)
        self.drop(month_tests.LAZADA_INCOME)
        self.look(save=False)
        self.assertEqual([self.row(NEW_FEE, platform)[0] for platform in ("Shopee", "Lazada")], [NOT_CHECKED] * 2)

    def test_files_that_end_before_the_month(self):
        for name in (month_tests.INCOME, month_tests.BALANCE):
            (self.folder / "Shopee" / name).unlink()
        kept, self.shopee, self.lines_out = self.lines_out, self.shopee[:2], [line for line in self.lines_out if line[0] <= "2026-12-10"]
        self.save_shopee("20261125_20261210", ("2026-11-25", "2026-12-10"))
        self.look(save=False)
        self.assertEqual(self.row(NEW_FEE)[0], NOT_CHECKED)
        for text in ("the balance list does not cover 11 December 2026 to 31 December 2026", "the income file does not cover 11 December 2026 to 31 December 2026"):
            self.assertIn(text, self.row(NEW_FEE)[1])
        self.assertTrue(kept)

    def test_a_lazada_report_that_ends_before_the_month(self):
        self.lazada = [row for row in self.lazada if row[7][3:] != "Jan 2027" and int(row[7][:2]) <= 20]
        self.look()
        self.assertEqual(self.row(NEW_FEE, "Lazada")[0], NOT_CHECKED)
        self.assertIn("the income report does not cover", self.row(NEW_FEE, "Lazada")[1])

    def test_the_same_new_name_in_two_months_is_one_case(self):
        self.booked("Example Handling Charge", -500, "2026-12-14")
        self.month_before(lines=[("2026-11-20", "Adjustment", "Example Handling Charge", "", -700)])
        self.look()
        november, december = self.one(NEW_FEE, month="2026-11"), self.one(NEW_FEE)
        self.assertEqual((november["cents"], december["cents"], november["case"]), (700, 500, december["case"]))
        self.assertIn("in these files since 20 November 2026. In December 2026: -S$5.00", december["saw"][0])

    def test_a_column_that_was_always_zero_and_gets_money(self):
        """Shopee starts to charge S$5.00 an order in a column of its Income sheet that the reader knows. SiteGiant shows the same payout."""
        self.only_mine()
        at, total = (base.SHOPEE_HEADER.index(name) for name in ("Shipping Fee Saver Program Fee", "Total Released Amount (S$)"))
        for n in range(6):
            self.sold(f"2612FAKES{n:05d}")
            row, shown = self.shopee[-1], self.payments["Shopee"][-1]
            row[at], row[total] = "-5.00", float(row[total]) - 5
            self.lines_out[-1] = (*self.lines_out[-1][:4], self.lines_out[-1][4] - 500)
            shown["Shopee Shipping Charge (SGD)"] = "-5.00"
            shown["Shopee Payout Amount (SGD)"] = base.money(ms.to_cents(shown["Shopee Payout Amount (SGD)"], "") - 500)
        self.look()
        finding = self.one(NEW_FEE)
        self.assertEqual((finding["title"], finding["cents"], len(finding["orders"])), ("New fee on Shopee: Shipping Fee Saver Program Fee", 3000, 6))
        self.known["names"]["Shopee income file"].append("Shipping Fee Saver Program Fee")
        self.look()
        self.assertEqual(self.row(NEW_FEE)[0], OK)

    def test_a_name_of_lazada_that_the_reader_knows_and_the_list_does_not(self):
        self.item("880001", **{"Campaign Fee": -250})
        self.look()
        self.assertEqual((self.one(NEW_FEE, "Lazada")["title"], self.one(NEW_FEE, "Lazada")["cents"]), ("New fee on Lazada: Campaign Fee", 250))
        self.known["names"]["Lazada income report"].append("Campaign Fee")
        self.look()
        self.assertEqual(self.row(NEW_FEE, "Lazada")[0], OK)

    def test_a_charge_of_lazada_that_belongs_to_no_order(self):
        self.known["names"]["Lazada income report"].remove("Strategic Seller Program Participation Fee")
        self.lazada.append(list(self.lazada[-1]))  # the same charge twice on the 31st
        self.look()
        finding = self.one(NEW_FEE, "Lazada")
        self.assertEqual((finding["title"], finding["cents"], finding["orders"]), ("New fee on Lazada: Strategic Seller Program Participation Fee", 3200, []))

    def test_what_shopee_took_after_the_payout_for_the_first_time(self):
        """The reader knows the line. Its reason and its order are no part of the name."""
        for n, reason in enumerate(("Faulty item", "Wrong item")):
            self.booked(f"(MP) Deduction (Return Refund) for order 2612FAKE00000{n + 1} - {reason}", order=f"2612FAKE00000{n + 1}")
        self.look()
        self.assertEqual((self.one(NEW_FEE)["title"], self.one(NEW_FEE)["cents"]), ("New fee on Shopee: MP Deduction Return Refund for order", 2400))
        self.known["names"]["Shopee balance list"].append("(MP) Deduction (Return Refund) for order")
        self.look()
        self.assertEqual(self.row(NEW_FEE)[0], OK)

    def test_a_name_that_is_there_from_the_first_day_of_the_files(self):
        for day in ("2026-11-25", "2026-12-05", "2026-12-15"):
            self.booked("Example Old Charge", -100, day)
        self.look()
        self.assertEqual(self.one(NEW_FEE)["saw"], ['Shopee booked "Example Old Charge" in these files since 25 November 2026. In December 2026: -S$2.00',
                                                    "The files begin on that day, so the name can be older"])

    def test_the_same_new_charge_twice_on_one_day(self):
        self.item("880001", **{"Example Traffic Fee": -250})
        self.lazada.append(list(self.lazada[-1]))
        self.look()
        self.assertEqual(self.one(NEW_FEE, "Lazada")["cents"], 500)

    def test_two_payouts_of_an_order_with_the_same_part(self):
        self.only_mine()
        self.sold("2612FAKEV00001", programme="Example Programme 5% cap $20")
        self.programmes.append(self.programmes[-1])
        self.look()
        self.assertEqual(self.one(NEW_FEE)["cents"], 1000)

    def test_a_balance_list_with_a_hole(self):
        """The line that is missing can be the new charge."""
        self.booked("Example Handling Charge")
        self.save_all()
        balance = self.folder / "Shopee" / month_tests.BALANCE
        rows = month_tests.TotalTest.sheet(balance)
        base.write_xlsx(balance, {ms.BALANCE_SHEET: [row for row in rows if row[2:3] != ["Example Handling Charge"]]})
        self.look(save=False)
        self.assertEqual((self.row(NEW_FEE)[0], self.found(NEW_FEE)), (NOT_CHECKED, []))
        self.assertIn("so a line is missing or was changed from 2026-12-12 to 2026-12-19", self.row(NEW_FEE)[1])

    def test_files_without_a_single_charge(self):
        self.only_mine()
        self.lines_out = []
        self.sold("2611FAKEV00001", day="2026-11-26", paid="2026-11-27")
        self.look()
        self.assertEqual(self.row(NEW_FEE), (NOT_CHECKED, "0 names with money, all known; not checked: the files have no charge in this month"))


class RateTest(ChecksCase):
    def setUp(self):
        super().setUp()
        self.only_mine()

    def many(self, count, **options):
        for n in range(count):
            self.sold(f"2612FAKER{n:05d}", **options)

    def test_known_rates_of_the_price_less_our_vouchers(self):
        self.many(5)
        self.sold("2612FAKEV00001", voucher=1500, rebate=500)
        self.sold("2612FAKEV00002", service=600)
        self.sold("2612FAKEV00003", day="2026-12-20")
        self.look()
        self.assertEqual(self.row(RATE), (OK, "8 orders compared: 8 from Shopee's file"))

    def test_a_programme_fee_that_is_charged_twice(self):
        self.many(6, service=1000)
        self.sold("2612FAKEV00001")
        self.look()
        finding = self.one(RATE)
        self.assertEqual((finding["title"], finding["cents"], len(finding["orders"])), ("Shopee charges a programme fee we do not know: 10.0%", 2400, 6))
        self.assertEqual(finding["saw"], ["6 orders from 10 December 2026 to 10 December 2026 were charged 10.0%. The nearest rate we know is 6.00%", "That is S$24.00 too much, or a new rate"])

    def test_a_new_rate_after_five_orders_and_none_once_it_is_on_the_list(self):
        self.many(4, commission=1200)
        self.look()
        self.assertEqual((self.row(RATE)[0], self.found(RATE)), (OK, []))
        self.assertIn("the commission of 4 orders is at no known rate, fewer than the limit of 5", self.row(RATE)[1])
        self.sold("2612FAKEV00001", day="2026-12-14", commission=1200)
        self.sold("2612FAKEV00002", day="2026-12-15", commission=1200)  # from this day the example knows 12%
        self.look()
        finding = self.one(RATE)
        self.assertEqual((finding["cents"], len(finding["orders"]), finding["last"]), (1000, 5, "2026-12-14"))
        self.known["rates"]["Shopee"]["commission"].insert(1, {"from": "2026-12-10", "percent": ["12"]})
        self.look()
        self.assertEqual(self.row(RATE)[0], OK)

    def test_five_orders_of_one_run_can_be_in_two_months(self):
        self.many(3, commission=1200)
        for n in range(2):
            self.sold(f"2611FAKER{n:05d}", day="2026-11-28", paid="2026-12-02", commission=1200)
        self.look()
        self.assertEqual([len(self.one(RATE, month=month)["orders"]) for month in ("2026-11", "2026-12")], [2, 3])
        self.assertEqual(self.one(RATE)["case"], self.one(RATE, month="2026-11")["case"])

    def test_a_fee_that_is_lower_says_so(self):
        self.many(5, commission=600)
        self.look()
        self.assertEqual(self.one(RATE)["saw"][1], "That is S$20.00 less than expected: a new rate, or the most that one item can be charged")

    def test_too_much_and_too_little_are_two_findings(self):
        self.many(3, commission=1200)
        for n in range(2):
            self.sold(f"2612FAKEL{n:05d}", commission=600)
        self.look()
        self.assertEqual([(f["cents"], len(f["orders"])) for f in self.found(RATE)], [(600, 3), (800, 2)])
        self.assertEqual(len({f["case"] for f in self.found(RATE)}), 2)

    def test_how_near_is_the_same_rate(self):
        for price, commission, status in ((2000, 210, OK), (2000, 211, LOOK), (10000, 1025, OK), (10000, 1026, LOOK)):
            with self.subTest(price=price, commission=commission):
                self.only_mine()
                self.many(5, price=price, commission=commission)
                self.look()
                self.assertEqual(self.row(RATE)[0], status)

    def test_small_orders_and_refunds_are_not_compared(self):
        self.many(5, price=1999, commission=900)
        self.shopee_order("2612FAKEB00001", created="2026-12-10", paid="2026-12-15", refund_id="R", price=10000, refund=-5000, commission=-900)
        self.lines_out.append(("2026-12-15", "Order Income", "Income", "2612FAKEB00001", 4100))
        for n in range(5):
            self.shopee_row(f"2612FAKEC{n:05d}", 10000, "2026-12-11", refund=-5000, commission=900)
        self.sold("2612FAKEV00001")
        self.look()
        self.assertEqual(self.row(RATE), (OK, "1 order compared: 1 from Shopee's file; 5 under S$20.00 not compared; 6 with a refund not compared"))

    def test_an_order_in_both_counts_once_with_the_platforms_own_amounts(self):
        self.many(5, listed=False, commission=1200)
        for n in range(5):
            self.sold(f"2612FAKER{n:05d}", own=False)
        self.look()
        self.assertEqual(self.row(RATE)[1], "5 orders compared: 5 from Shopee's file")
        self.assertEqual(len(self.one(RATE)["orders"]), 5)

    def test_sitegiant_alone_is_enough(self):
        self.many(5, own=False, service=1000)
        self.shopee_row("2612FAKEW00001", 10000, "2026-12-11", status="Cancelled")
        self.drop(month_tests.INCOME)
        self.look(save=False)
        self.assertEqual(self.row(RATE)[1], "5 orders compared: 5 from SiteGiant; 1 cancelled or lost; not checked: Income.released.sg.20261201_20261231.xlsx is missing")
        self.assertEqual(self.one(RATE)["cents"], 2000)

    def test_without_sitegiant_or_any_source(self):
        self.many(1)
        self.look(sitegiant=[])
        self.assertEqual(self.row(RATE), (NOT_CHECKED, "1 order compared: 1 from Shopee's file; not checked: SiteGiant: SiteGiant's payment reports were not given"))
        self.drop(month_tests.INCOME)
        self.look(save=False, sitegiant=[])
        self.assertEqual(self.row(RATE)[0], NOT_CHECKED)

    def test_a_day_without_a_known_rate(self):
        self.many(1)
        self.known["rates"]["Shopee"]["payment"] = [{"from": "2026-12-11", "percent": ["3"]}]
        self.look()
        self.assertEqual(self.row(RATE), (NOT_CHECKED, "1 order compared: 1 from Shopee's file; not checked: no rate is known for the payment fee of 1 order"))

    def test_orders_from_before_the_run_that_were_paid_in_it(self):
        """Orders of September that Shopee paid in December, with a programme fee that was charged twice."""
        for n in range(6):
            self.sold(f"2609FAKEP{n:05d}", day="2026-09-20", paid="2026-12-05", listed=False, service=1000)
        self.sold("2612FAKEV00001")
        self.look()
        finding = self.one(RATE)
        self.assertEqual((finding["cents"], len(finding["orders"]), finding["first"]), (2400, 6, "2026-09-20"))
        self.assertEqual(self.row(RATE)[1], "7 orders compared: 7 from Shopee's file")
        self.known["rates"]["Shopee"]["programme"][-1]["from"] = "2026-10-01"
        self.look()
        self.assertEqual(self.row(RATE), (NOT_CHECKED, "7 orders compared: 7 from Shopee's file; not checked: no rate is known for the programme fee of 6 orders"))

    def test_a_late_line_of_an_order_from_before_the_run_is_no_order_to_compare(self):
        """An earlier run had the sale. Here is only a handling fee, or what Lazada gave back."""
        self.every_lazada_day()
        self.sold("2612FAKEV00001")
        self.item("880001", listed=True)
        self.adjusted("260920FAKE0001", -447, month_tests.own_tests.HANDLING, day="2026-12-20")
        for fee, cents in (("Reversal Item Price", -10000), ("Reversal Commission", 1000), ("Sponsored Affiliates Refund", 100)):
            self.lazada_line("880002", fee, cents, day="20 Dec 2026", created="20 Sep 2026")
        self.look()
        self.assertEqual(self.row(RATE), (OK, "1 order compared: 1 from Shopee's file"))
        self.assertEqual(self.row(RATE, "Lazada"), (OK, "1 order compared: 1 from Lazada's file"))

    def test_lazada_orders_from_before_the_run(self):
        self.every_lazada_day()
        for n in range(5):
            self.item(f"88001{n}", created="20 Sep 2026", Commission=-1300)
        self.look()
        self.assertEqual((self.one(RATE, "Lazada")["cents"], len(self.one(RATE, "Lazada")["orders"])), (1500, 5))
        self.lazada = [row for row in self.lazada if row[3] != "Item Price Credit"]  # a fee that was charged again, and its price is in an earlier file
        self.look()
        self.assertEqual((self.row(RATE, "Lazada")[0], self.found(RATE, "Lazada")), (NOT_CHECKED, []))
        self.assertIn("no file has the price of 5 orders", self.row(RATE, "Lazada")[1])

    def test_an_order_in_sitegiant_from_before_the_run_counts_once(self):
        """Lazada's file has only a part of the price, so SiteGiant's order is taken. It counts in the month of its payout."""
        self.only_mine()
        self.every_lazada_day()
        self.item("880099", listed=True)
        self.item("880010", price=5000, created="20 Sep 2026")
        row = self.lazada_row("880010", "2026-09-20")
        row["Transaction Date"] = "12 Dec 2026"
        row.update({"Item Price Credit": "100.00", "Commission": "-10.00", "Payment Fee": "-3.00", "SPA program Fee": "-4.00"})
        self.look()
        self.assertEqual(self.row(RATE, "Lazada"), (OK, "2 orders compared: 1 from Lazada's file, 1 from SiteGiant"))

    def test_the_first_day_of_the_run_is_in_the_run(self):
        """Orders of 30 September and 1 October, both paid in December. Only the first is from before the run."""
        days = {"260930FAKER001": "2026-09-30", "261001FAKER001": "2026-10-01"}
        for number, day in days.items():
            self.sold(number, day=day, paid="2026-12-05", listed=False)
        self.save_all()
        files = checks.PlatformFiles(self.folder, [checks.Month.parse(month) for month in ("2026-10", "2026-11", "2026-12")])
        self.assertEqual([str(files.month_of("Shopee", files.shopee.orders[number])) for number in days], ["2026-12", "2026-10"])

    def test_lazada_item_by_item(self):
        """What Lazada adds to the price is no part of it, our own vouchers are taken off, and an item that came back is left out."""
        self.every_lazada_day()
        fine = {"Promotional Charges Vouchers": -1000, "Seller Virtual Credit - Co-fund Voucher": 700, "Commission": -900, "Payment Fee": -270, "SPA program Fee": -450}
        self.item("880001", listed=True, **fine)
        for n in range(5):
            self.item(f"88001{n}", **({"Commission": -1300} if n else {}))
            self.item(f"88001{n}", line="2", Commission=-1300, **{"Reversal Item Price": -10000})
        self.look()
        self.assertEqual(self.row(RATE, "Lazada")[0], OK)
        self.assertIn("the commission of 4 orders is at no known rate", self.row(RATE, "Lazada")[1])
        self.item("880020", Commission=-1300)
        self.look()
        self.assertEqual((self.one(RATE, "Lazada")["cents"], len(self.one(RATE, "Lazada")["orders"])), (1500, 5))

    def test_lazada_in_sitegiant(self):
        self.headers["Lazada"] = [*sales_tests.LAZADA_TEXT, *sales_tests.LAZADA_FEES, "SPA program Fee"]
        self.every_lazada_day()
        self.item("880001")
        for n in range(5):
            row = self.lazada_row(f"88002{n}", "2026-12-10", price=10000, voucher=-1000, cofund=700, commission=-900)
            row["Payment Fee"], row["SPA program Fee"] = "-2.70", "-4.50"
        self.look()
        self.assertEqual(self.row(RATE, "Lazada"), (OK, "6 orders compared: 1 from Lazada's file, 5 from SiteGiant"))
        for row in self.payments["Lazada"]:
            row["SPA program Fee"] = "-9.00"
        self.look()
        self.assertEqual(self.one(RATE, "Lazada")["cents"], 5 * 450)

    def test_both_files_of_the_month_are_missing(self):
        """One order of November was paid in December, so December's file has it."""
        self.sold("2611FAKER00001", day="2026-11-28", paid="2026-12-02", listed=False)
        self.many(1)
        self.save_all()
        self.drop(month_tests.INCOME)
        self.drop(month_tests.BALANCE)
        self.save_shopee("20261201_20261231", ("2026-12-01", "2026-12-31"))
        self.look(save=False)
        self.assertEqual(self.row(RATE, month="2026-11"), (NOT_CHECKED, "1 order compared: 1 from Shopee's file; not checked: Income.released.sg.20261101_20261130.xlsx is missing; "
                                                                        "SiteGiant's payment report of this month was not given"))

    def test_orders_that_have_no_fees_yet(self):
        self.many(1)
        for n in range(50):
            self.waiting(f"2612FAKEW{n:05d}", "2026-12-11")
        self.look()
        self.assertEqual(self.row(RATE), (NOT_CHECKED, "1 order compared: 1 from Shopee's file; not checked: 50 orders have no fees yet"))

    def test_a_report_of_sitegiant_from_before_the_end_of_the_month(self):
        self.many(1)
        for read_on, status in (("2026-12-31", NOT_CHECKED), ("2027-01-01", OK)):
            with self.subTest(read_on):
                self.read_on = read_on
                self.look()
                self.assertEqual(self.row(RATE)[0], status)
        self.read_on = "2026-12-14"
        self.look()
        self.assertIn("SiteGiant's report was made on 14 December 2026, before the month was over", self.row(RATE)[1])

    def lazada_in_sitegiant(self, orders=1):
        """A month of Lazada that both sources have, with orders only SiteGiant has."""
        self.only_mine()
        self.every_lazada_day()
        for n in range(orders):
            self.item(f"88009{n}", listed=True)

    def test_a_report_of_lazada_counts_from_the_fifth_day_after_the_month(self):
        """It has an order only once Lazada booked its price, up to four days later. Shopee's has each from its first day."""
        self.lazada_in_sitegiant()
        self.sold("2612FAKER00001")
        for read_on, lazada in (("2027-01-01", NOT_CHECKED), ("2027-01-04", NOT_CHECKED), ("2027-01-05", OK)):
            with self.subTest(read_on):
                self.read_on = read_on
                self.look()
                self.assertEqual((self.row(RATE, "Lazada")[0], self.row(RATE)[0]), (lazada, OK))
        self.read_on = "2027-01-04"
        self.look()
        self.assertEqual(self.row(RATE, "Lazada")[1], "1 order compared: 1 from Lazada's file; not checked: SiteGiant's report was made on 4 January 2027. "
                                                      "It can lack orders of this month until it is made on 5 January 2027 or later")

    def test_a_late_lazada_report_of_another_month_does_not_count_for_this_one(self):
        """December's own report is from 2 January. The one of January, from March, has no order of December."""
        self.lazada_in_sitegiant()
        self.save_all()
        header, rows = self.headers["Lazada"], list(self.payments["Lazada"])
        self.lazada_row("880199", "2027-01-20")["SPA program Fee"] = "0"
        later = self.payments["Lazada"][-1:]
        self.look("2027-01", save=False, sitegiant=[self.export("dec", header, rows, made="2027-01-02"), self.export("jan", header, later, made="2027-03-01")])
        self.assertEqual(self.row(RATE, "Lazada", "2026-12")[0], NOT_CHECKED)
        self.assertIn("SiteGiant's report was made on 2 January 2027", self.row(RATE, "Lazada", "2026-12")[1])

    def test_an_income_file_that_ends_before_the_month(self):
        self.sold("2612FAKER00001", day="2026-12-02", paid="2026-12-05")
        self.save_all()
        self.drop(month_tests.INCOME)
        self.save_shopee("20261125_20261210", ("2026-11-25", "2026-12-10"))
        self.look(save=False)
        self.assertEqual(self.row(RATE), (NOT_CHECKED, "1 order compared: 1 from Shopee's file; not checked: the income file does not cover 11 December 2026 to 31 December 2026"))

    def test_an_order_with_only_a_late_line_in_the_platforms_file_is_taken_from_sitegiant(self):
        """The file has a handling fee or an affiliate fee of the order, and the sale itself is in another file."""
        self.headers["Lazada"] = [*sales_tests.LAZADA_TEXT, *sales_tests.LAZADA_FEES, "SPA program Fee"]
        for n in range(6):
            self.sold(f"261210FAKE{n:04d}", service=1000, own=False)
            row = self.lazada_row(f"88002{n}", "2026-12-10", price=10000, commission=-1000)
            row["Payment Fee"], row["SPA program Fee"] = "-3.00", "-10.00"
        for late in (False, True):
            with self.subTest(late=late):
                if late:
                    for n in range(6):
                        self.adjusted(f"261210FAKE{n:04d}", -447, month_tests.own_tests.HANDLING, day="2026-12-20")
                        self.lazada_line(f"88002{n}", "Sponsored Affiliates", -100, day="20 Dec 2026", created="10 Dec 2026")
                self.sold("2612FAKEV00001")
                self.look()
                self.assertEqual([(f["cents"], len(f["orders"])) for platform in ("Shopee", "Lazada") for f in self.found(RATE, platform)], [(2400, 6), (3000, 6)])
                self.assertIn("6 from SiteGiant", self.row(RATE)[1])

    def test_a_lazada_order_that_is_only_in_part_in_the_file(self):
        """One of its two items was paid in a month without a file. SiteGiant has both, and the fee of the other one is wrong."""
        self.headers["Lazada"] = [*sales_tests.LAZADA_TEXT, *sales_tests.LAZADA_FEES, "SPA program Fee"]
        for n in range(5):
            self.item(f"88002{n}")
            row = self.lazada_row(f"88002{n}", "2026-12-10", price=20000, commission=-3000)
            row["Payment Fee"], row["SPA program Fee"] = "-6.00", "-8.00"
        self.look()
        self.assertEqual((self.one(RATE, "Lazada")["cents"], len(self.one(RATE, "Lazada")["orders"])), (5000, 5))
        for row in self.payments["Lazada"]:  # the other item came back, so SiteGiant's order cannot be compared
            row["Reversal Item Price"] = "-100.00"
        self.look()
        self.assertIn("5 from Lazada's file", self.row(RATE, "Lazada")[1])

    def test_every_order_of_the_month_is_in_one_count(self):
        self.sold("2612FAKEA00001")
        self.sold("2612FAKEA00002", own=False)
        for n in range(3):
            self.sold(f"2612FAKEL{n:05d}", price=1900, commission=900, own=n == 0)
        self.shopee_row("2612FAKEC00001", 10000, "2026-12-11", refund=-5000, commission=900)
        self.shopee_row("2612FAKEX00001", 0, "2026-12-11", status="Cancelled")
        self.shopee_row("2612FAKEX00002", 0, "2026-12-11", status="Lost Or Damaged")
        self.look()
        fine = "2 orders compared: 1 from Shopee's file, 1 from SiteGiant; 3 under S$20.00 not compared; 1 with a refund not compared; 2 cancelled or lost"
        self.assertEqual(self.row(RATE), (OK, fine))
        self.waiting("2612FAKEW00001", "2026-12-11")
        self.adjusted("261211FAKE0001", -447, month_tests.own_tests.HANDLING, day="2026-12-20")
        self.look()
        self.assertEqual(self.row(RATE), (NOT_CHECKED, f"{fine}; not checked: 1 order has no fees yet; no file has the price of 1 order"))

    def test_a_late_line_of_lazada_is_no_item(self):
        """The first order has a late fee with a line number of its own. The second has only that, and SiteGiant lacks it."""
        self.every_lazada_day()
        self.item("880001", listed=True)
        for order in ("880001", "880002"):
            self.lazada_line(order, "Sponsored Affiliates", -100, line="9", day="20 Dec 2026", created="10 Dec 2026")
        self.look()
        self.assertEqual(self.row(RATE, "Lazada"), (NOT_CHECKED, "1 order compared: 1 from Lazada's file; not checked: no file has the price of 1 order"))

    def test_nothing_that_can_be_compared_is_never_ok(self):
        self.sold("2612FAKEL00001", price=1900)
        self.look()
        self.assertEqual(self.row(RATE), (NOT_CHECKED, "0 orders compared; 1 under S$20.00 not compared; not checked: no order of this month can be compared"))

    def test_five_items_of_one_order_are_one_order(self):
        for line in "12345":
            self.item("880010", line=line, Commission=-1300)
        self.item("880010", line="6", price=1500)
        self.look()
        self.assertEqual(self.found(RATE, "Lazada"), [])
        self.assertIn("the commission of 1 order is at no known rate", self.row(RATE, "Lazada")[1])
        self.assertIn("1 item under S$20.00 not compared", self.row(RATE, "Lazada")[1])


class ChangedFileTest(ChecksCase):
    def keep(self):
        """What marketplace_month_files.py keeps of a reading."""
        self.read()

    def test_the_same_files_again(self):
        self.look()
        self.assertEqual(self.row(FILE), (NOT_CHECKED, "3 files as always; not checked: no earlier reading of this month to compare with"))
        self.keep()
        self.look()
        self.assertEqual((self.row(FILE), self.row(FILE, "Lazada")), ((OK, "3 files as always, 5 days as in an earlier reading"), (OK, "2 files as always, 31 days as in an earlier reading")))

    def test_a_heading_that_is_new_or_gone_and_holds_no_amount_of_ours(self):
        self.shopee_headings = [*OTHER_HEADINGS[1:], "Example New Heading"]
        self.look()
        self.assertEqual(self.one(FILE)["saw"], [f"{month_tests.INCOME}: the column 'Example New Heading' is new", f"{month_tests.INCOME}: the column {OTHER_HEADINGS[0]!r} is gone"])
        self.assertEqual(self.row(ADDS_UP)[0], OK)

    def test_an_amount_that_nobody_knows(self):
        """The reader stops, so everything of this file is not checked, and the reason is a finding."""
        at = base.SHOPEE_HEADER.index("Username (Buyer)")
        header = [*base.SHOPEE_HEADER[:at], "Example New Fee", *base.SHOPEE_HEADER[at:]]
        self.save_all()
        self.income_workbook(self.folder / "Shopee" / month_tests.INCOME, income=[[*header, "Amount Paid By Buyer"], *([*row[:at], 0, *row[at:]] for row in self.shopee)])
        self.look(save=False)
        self.assertIn("unknown amount columns ['Example New Fee']", self.one(FILE)["saw"][0])
        self.assertIsNone(self.one(FILE)["cents"])
        self.assertEqual((self.row(NEW_FEE)[0], self.row(ADDS_UP)[0]), (NOT_CHECKED, NOT_CHECKED))

    def test_a_new_sheet_and_another_heading_of_each_list(self):
        self.save_all()
        self.balance_file(f"Marketplace/Shopee/{month_tests.BALANCE}", more_sheets=("Example Sheet",))
        self.save_lazada(header=("Transaction Date", "Transaction Type", "Example Number", "Amount"))
        self.look(save=False)
        self.assertIn("unknown sheets ['Example Sheet']", self.one(FILE)["saw"][0])
        self.assertIn("nobody has seen these headings yet", self.one(FILE, "Lazada")["saw"][0])

    def test_every_other_shape_of_the_shopee_files(self):
        income, balance = f"Marketplace/Shopee/{month_tests.INCOME}", f"Marketplace/Shopee/{month_tests.BALANCE}"
        for says, change in (
            ("no Income sheet", lambda: self.income_file(income, sheets=("Income",))),
            ("unknown Shopee sheets ['Example Sheet']", lambda: self.income_file(income, sheets=("Example Sheet",))),
            ("missing columns ['Product Price']", lambda: self.income_workbook(self.dir / income, income=[["Example Price" if c == "Product Price" else c for c in base.SHOPEE_HEADER], *self.shopee])),
            ("these are not the columns of a balance report", lambda: self.balance_file(balance, header=[*month_tests.own_tests.BALANCE_HEADER[:-1], "Example Balance"])),
        ):
            with self.subTest(says):
                self.save_all()
                change()
                self.look(save=False)
                self.assertIn(says, self.one(FILE)["saw"][0])

    def test_every_other_shape_of_the_lazada_files(self):
        report = self.folder / "Lazada" / month_tests.LAZADA_INCOME
        for says, change in (
            ("missing columns ['Fee Name']", lambda: report.write_text(report.read_text(encoding="utf-8-sig").replace("Fee Name", "Example Name", 1), encoding="utf-8")),
            ("nobody has seen these headings yet: Example Status", lambda: self.save_lazada(header=(*ms.LAZADA_BALANCE_COLUMNS, "Example Status"), more=("x",))),
            ("a column without a heading", lambda: self.save_lazada(more=("x",))),
        ):
            with self.subTest(says):
                self.save_all()
                change()
                self.look(save=False)
                self.assertIn(says, self.one(FILE, "Lazada")["saw"][0])

    def test_a_new_column_of_lazadas_report(self):
        self.save_all()
        path = self.folder / "Lazada" / month_tests.LAZADA_INCOME
        path.write_text(path.read_text(encoding="utf-8-sig").replace("Short Code", "Example Code", 1), encoding="utf-8")
        self.look(save=False)
        self.assertEqual(self.one(FILE, "Lazada")["saw"], [f"{path.name}: the column 'Example Code' is new", f"{path.name}: the column 'Short Code' is gone"])

    def test_a_programme_fee_of_an_order_that_is_not_there(self):
        self.sold("2612FAKEP00001")
        self.programmes.append(("2612FAKEP00002", PROGRAMME, -500))
        self.look()
        self.assertEqual(self.one(FILE)["saw"], ["Service Fee Details has 1 order(s) that no Income sheet has"])

    def test_a_file_that_is_missing_or_damaged_is_not_a_changed_one(self):
        self.save_all()
        self.drop(month_tests.PDF)
        (self.folder / "Lazada" / month_tests.LAZADA_BALANCE).write_bytes(b"no workbook")
        self.look(save=False)
        self.assertEqual(self.row(FILE)[0], NOT_CHECKED)
        self.assertIn(f"{month_tests.PDF} is missing", self.row(FILE)[1])
        self.assertIn("not a readable workbook", self.row(FILE, "Lazada")[1])
        self.assertEqual((self.found(FILE), self.found(FILE, "Lazada")), ([], []))

    def test_a_new_column_of_sitegiant(self):
        self.sold("2612FAKER00001")
        self.headers["Shopee"].append("Example New Fee (SGD)")
        self.look()
        self.assertIn("unknown columns ['Example New Fee (SGD)']", self.one(FILE, "SiteGiant")["saw"][0])
        for check in (SOURCES, SHARE):
            self.assertEqual(self.row(check)[0], NOT_CHECKED)
        self.headers["Shopee"] = [c for c in self.headers["Shopee"] if c not in ("Example New Fee (SGD)", "AMS Commission Fee (SGD)")]
        self.look()
        self.assertIn("missing columns ['AMS Commission Fee (SGD)']", self.one(FILE, "SiteGiant")["saw"][0])
        self.look(sitegiant=[])
        self.assertEqual(self.row(FILE, "SiteGiant"), (NOT_CHECKED, "not checked: SiteGiant's payment reports were not given"))

    def test_a_day_that_comes_back_different(self):
        self.keep()
        self.released("2612FAKE000009", 700, day="2026-12-12")
        self.lines_out = [(day, kind, text, order, cents - 100 if text == "Withdrawal" else cents) for day, kind, text, order, cents in self.lines_out]
        self.save_pdf("S$307.00")
        self.save_shopee()
        for again in (False, True):  # also when the other program has read the new files first
            with self.subTest(again=again):
                self.look(save=False)
                finding = self.one(FILE)
                self.assertEqual(finding["saw"], ["Shopee order income, 12 December 2026: S$150.00 in an earlier reading, S$157.00 now",
                                                  "Shopee withdrawals, 5 December 2026: S$90.00 in an earlier reading, S$91.00 now"])
                self.assertEqual((finding["cents"], finding["first"], finding["last"]), (800, "2026-12-05", "2026-12-12"))
                self.assertEqual(self.row(FILE)[1], "3 files read, 3 days as in an earlier reading, 2 changes")
                self.keep()

    def test_a_day_of_lazada_that_comes_back_different(self):
        self.keep()
        self.item("880001", day=12)
        self.look()
        self.assertEqual(self.one(FILE, "Lazada")["saw"], ["Lazada statements, 12 December 2026: S$10.00 in an earlier reading, S$93.00 now"])

    def test_a_file_that_is_gone_since_an_earlier_reading_has_no_days_to_compare(self):
        self.keep()
        self.drop(month_tests.INCOME)
        self.drop(month_tests.BALANCE)
        for name in (month_tests.LAZADA_INCOME, month_tests.LAZADA_BALANCE):
            (self.folder / "Lazada" / name).unlink()
        self.look(save=False)
        for platform, what in (("Shopee", "Shopee order income"), ("Lazada", "Lazada statements")):
            self.assertEqual((self.row(FILE, platform)[0], self.found(FILE, platform)), (NOT_CHECKED, []))
            self.assertIn(f"{what} cannot be read now", self.row(FILE, platform)[1])

    def test_an_earlier_reading_that_cannot_be_read(self):
        self.keep()
        kept, = (self.dir / "records").iterdir()
        kept.write_text(kept.read_text(encoding="utf-8").replace(month_files.RECORD_SCHEMA, "another"), encoding="utf-8")
        self.look()
        self.assertEqual(self.row(FILE)[0], NOT_CHECKED)
        self.assertIn(f"{kept.name} cannot be read", self.row(FILE)[1])

    def test_a_day_that_was_not_there_before_is_no_change_and_not_compared(self):
        self.shopee, kept_rows = [row for row in self.shopee if row[7] <= "2026-12-20"], self.shopee
        self.lines_out, kept = [line for line in self.lines_out if line[0] <= "2026-12-20"], self.lines_out
        for name in (month_tests.INCOME, month_tests.BALANCE):
            (self.folder / "Shopee" / name).unlink()
        self.save_shopee("20261125_20261220", ("2026-11-25", "2026-12-20"))
        self.read(expect=2)
        self.shopee, self.lines_out = kept_rows, kept
        self.look()
        self.assertEqual(self.row(FILE), (NOT_CHECKED, "3 files as always, 3 days as in an earlier reading; not checked: no earlier reading has 1 day of Shopee order income, 31 December 2026; "
                                                       "no earlier reading has 1 day of Shopee withdrawals, 19 December 2026"))

    def test_without_the_folder_of_earlier_readings(self):
        self.save_all()
        known, out = self.dir / "known.json", self.dir / "checks.json"
        known.write_text(json.dumps(self.known), encoding="utf-8")
        self.command(["--month", "2026-12", "--folder", str(self.folder), "--known", str(known), "--out", str(out)])
        self.result = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(self.row(FILE), (NOT_CHECKED, "3 files as always; not checked: the folder with the earlier readings was not given, so the days are not compared"))

    def adjustment_sheet(self, change):
        """The files with another Adjustment sheet: `change` gets each of its rows."""
        write = base.write_xlsx
        with mock.patch.object(base, "write_xlsx", lambda path, sheets, **options: write(path, {n: list(map(change, rows)) if n == "Adjustment" else rows for n, rows in sheets.items()}, **options)):
            self.save_all()

    def test_a_column_of_the_adjustment_sheet_that_is_new_gone_or_renamed(self):
        for says, change in (("the column 'Example Tax' of the sheet Adjustment is new", lambda row: [*row, "Example Tax"] if "Adjustment Amount" in row else row),
                             ("the column 'Payout Completed Date' of the sheet Adjustment is gone", lambda row: [cell for cell in row if cell != "Payout Completed Date"]),
                             ("the sheet Adjustment has no column 'Adjustment Reason'", lambda row: ["Example Reason" if cell == "Adjustment Reason" else cell for cell in row]),
                             ("the sheet Adjustment has no row with its columns", lambda row: ["x"] if "Adjustment Amount" in row else row)):
            with self.subTest(says):
                self.adjustment_sheet(change)
                self.look(save=False)
                self.assertIn(says, self.one(FILE)["saw"][0])

    def test_the_sheet_that_splits_the_programme_fee(self):
        """It stops nothing, because no figure comes from it. The change is said, and so is what cannot be named."""
        self.sold("2612FAKEP00001")
        rows = [["Sequence No.", "Order ID", PROGRAMME, "Currency"], ["1", "2612FAKEP00001", "-5.00", "SGD"]]
        for says, sheet, status in (("the column 'Currency' of Service Fee Details holds a word", rows, OK), ("the sheet Service Fee Details has no column 'Order ID'", [["Sequence No.", "Example ID"]], NOT_CHECKED),
                                    ("the sheet Service Fee Details has no column 'Sequence No.'", [row[1:3] for row in rows], OK)):
            with self.subTest(says):
                self.save_all()
                self.income_workbook(self.folder / "Shopee" / month_tests.INCOME, programmes=sheet, income=[[*base.SHOPEE_HEADER, "Amount Paid By Buyer", *OTHER_HEADINGS], *self.shopee])
                self.look(save=False)
                self.assertEqual([says in text for text in self.one(FILE)["saw"]], [True])
                self.assertEqual((self.row(NEW_FEE)[0], self.row(ADDS_UP)[0]), (status, OK))

    def test_a_sheet_that_is_gone_and_a_second_one_of_lazada(self):
        self.save_all()
        for gone in ("Service Fee Details", "Summary"):
            self.income_file(f"Marketplace/Shopee/{month_tests.INCOME}", sheets=(gone,))
            self.look(save=False)
            self.assertEqual(self.one(FILE)["saw"], [f"{month_tests.INCOME}: the sheet {gone!r} is gone"])
        self.drop(month_tests.LAZADA_INCOME)
        base.write_xlsx(self.folder / "Lazada" / "Lazada_IncomeReport_Dec2026.xlsx", {"Sheet1": [base.LAZADA_HEADER, *self.lazada], "Example Sheet": [["x"]]})
        self.look(save=False)
        self.assertEqual(self.one(FILE, "Lazada")["saw"], ["Lazada_IncomeReport_Dec2026.xlsx: the sheet 'Example Sheet' is new"])

    def test_the_accountants_joined_file_is_not_the_report_of_lazada(self):
        self.save_all()
        path = self.folder / "Lazada" / month_tests.LAZADA_INCOME
        path.write_text(path.read_text(encoding="utf-8-sig").replace(*ms.LAZADA_AMOUNT, 1), encoding="utf-8")
        self.look(save=False)
        self.assertIn(f"the column {ms.LAZADA_AMOUNT[0]!r} is gone", " ".join(self.one(FILE, "Lazada")["saw"]))

    def test_an_income_file_that_contradicts_itself_was_not_read_to_the_end(self):
        self.shopee[0][base.SHOPEE_HEADER.index("Product Price")] = 1
        self.look()
        self.assertEqual(self.row(FILE)[0], NOT_CHECKED)
        self.assertIn("2 files as always", self.row(FILE)[1])
        self.assertIn("the amount columns do not add up to the payout", self.row(FILE)[1])

    def test_the_days_of_lazada_are_compared_also_when_its_balance_list_was_not_read(self):
        self.drop(month_tests.LAZADA_BALANCE)
        self.read(expect=2)
        self.item("880001", day=12)
        self.look()
        self.assertEqual(self.one(FILE, "Lazada")["saw"], ["Lazada statements, 12 December 2026: S$10.00 in an earlier reading, S$93.00 now"])
        self.assertIn("no earlier reading has 1 day of Lazada withdrawals, 9 December 2026", self.row(FILE, "Lazada")[1])

    def test_a_withdrawal_after_the_end_of_an_earlier_balance_list(self):
        """Lazada's days come from two files. The report had 20 December, the balance list did not go so far."""
        whole = [*self.settled, ("2026-12-20", "Withdrawal", "17650896600000002", -500)]
        self.settled = [line for line in whole if line[0] <= "2026-12-15"]
        self.save_all()
        self.read(expect=2)
        self.settled = whole
        self.look()
        self.assertEqual((self.row(FILE, "Lazada")[0], self.found(FILE, "Lazada")), (NOT_CHECKED, []))
        self.assertIn("no earlier reading has 2 days of Lazada withdrawals, 9 December 2026 to 20 December 2026", self.row(FILE, "Lazada")[1])

    def test_a_folder_without_a_reading_or_no_folder_at_all(self):
        self.look()
        for platform in ("Shopee", "Lazada"):
            self.assertEqual(self.row(FILE, platform)[0], NOT_CHECKED)
            self.assertIn("no earlier reading of this month to compare with", self.row(FILE, platform)[1])
        argv = ["--month", "2026-12", "--folder", str(self.folder), "--known", str(self.dir / "known.json"), "--records", str(self.dir / "nowhere")]
        self.assertEqual(self.command(argv), 2)
        self.assertRegex(self.said, r"^Stopped: the folder .*nowhere is not there\n$")

    def test_the_last_day_of_an_earlier_file_can_be_half_a_day(self):
        """The files were first saved on the evening of 12 December, before the second payout of that day."""
        self.released("2612FAKE000009", 700, day="2026-12-12")
        rows, lines = self.shopee, self.lines_out
        self.shopee = [row for row in rows if row[7] <= "2026-12-12" and row[2] != "2612FAKE000009"]
        self.lines_out = [line for line in lines if line[0] <= "2026-12-12" and line[3] != "2612FAKE000009"]
        self.drop(month_tests.INCOME)
        self.drop(month_tests.BALANCE)
        self.save_shopee("20261125_20261212", ("2026-11-25", "2026-12-12"))
        self.read(expect=2)
        for kind in ("Income.released.sg", "my_balance_transaction_report.shopee"):
            self.drop(f"{kind}.20261125_20261212.xlsx")
        self.shopee, self.lines_out = rows, lines
        self.look()
        self.assertEqual(self.row(FILE), (NOT_CHECKED, "3 files as always, 2 days as in an earlier reading; not checked: no earlier reading has 2 days of Shopee order income, 12 December 2026 to 31 December 2026; "
                                                       "no earlier reading has 1 day of Shopee withdrawals, 19 December 2026"))
        self.read()
        self.look()
        self.assertEqual(self.row(FILE), (OK, "3 files as always, 5 days as in an earlier reading"))

    def test_a_withdrawal_on_a_day_that_had_none(self):
        self.keep()
        self.lines_out.insert(3, ("2026-12-12", "Withdrawals", "Withdrawal", "", -50))
        self.look()
        self.assertEqual(self.one(FILE)["saw"], ["Shopee withdrawals, 12 December 2026: S$0.00 in an earlier reading, S$0.50 now"])

    def test_a_list_with_a_hole_shows_no_withdrawals(self):
        self.keep()
        balance = self.folder / "Shopee" / month_tests.BALANCE
        rows = month_tests.TotalTest.sheet(balance)
        base.write_xlsx(balance, {ms.BALANCE_SHEET: [row for row in rows if row[3:4] != ["2612FAKE000002"]]})
        self.look(save=False)
        self.assertEqual(self.one(FILE)["saw"], ["Shopee order income, 12 December 2026: S$150.00 in an earlier reading, S$0.00 now"])
        self.assertIn("Shopee withdrawals cannot be read now", self.row(FILE)[1])

    def test_a_list_that_was_refused_is_no_earlier_reading(self):
        """One of two orders of 12 December is missing in the balance list for one reading. Shopee changed nothing."""
        self.released("2612FAKE000009", 4000, day="2026-12-12")
        self.save_pdf("S$340.00")
        self.save_shopee()
        self.keep()
        balance = self.folder / "Shopee" / month_tests.BALANCE
        rows = month_tests.TotalTest.sheet(balance)
        base.write_xlsx(balance, {ms.BALANCE_SHEET: [row for row in rows if row[3:4] != ["2612FAKE000002"]]})
        self.read(expect=1)
        self.assertEqual(len(list((self.dir / "records").iterdir())), 2)
        self.save_shopee()
        self.look(save=False)
        self.assertEqual(self.row(FILE), (OK, "3 files as always, 5 days as in an earlier reading"))

    def test_only_a_list_that_was_refused_is_no_earlier_reading_either(self):
        balance = self.folder / "Shopee" / month_tests.BALANCE
        rows = month_tests.TotalTest.sheet(balance)
        base.write_xlsx(balance, {ms.BALANCE_SHEET: [row for row in rows if row[3:4] != ["2612FAKE000002"]]})
        self.read(expect=1)
        self.save_shopee()
        self.look(save=False)
        self.assertEqual(self.row(FILE)[0], NOT_CHECKED)
        self.assertIn("no earlier reading has 3 days of Shopee order income", self.row(FILE)[1])

    def test_a_report_of_sitegiant_that_was_not_given(self):
        for month in ("2026-10", "2026-11", "2026-12"):
            self.shopee_row(f"FAKE{month}", 0, f"{month}-10", status="Cancelled")
            self.lazada_row(f"99{month[-2:]}", f"{month}-10")
        self.look()
        self.assertEqual(self.row(FILE, "SiteGiant"), (OK, "6 orders in the payment reports, columns as always"))
        self.payments["Lazada"].pop(0)
        self.look()
        self.assertEqual(self.row(FILE, "SiteGiant"), (NOT_CHECKED, "5 orders in the payment reports, columns as always; not checked: no payment report of Lazada for October 2026"))


class AddsUpTest(ChecksCase):
    def test_a_month_that_adds_up(self):
        self.look()
        self.assertEqual((self.row(ADDS_UP), self.row(ADDS_UP, "Lazada")), ((OK, "4 of 4 checks of the month are OK"), (OK, "1 of 1 checks of the month are OK")))

    def test_one_cent_is_one_finding_with_every_reason(self):
        self.save_all()
        self.save_pdf("S$300.01")
        self.look(save=False)
        finding = self.one(ADDS_UP)
        self.assertEqual((finding["title"], finding["cents"]), ("Shopee, December 2026: the files do not add up", 1))
        self.assertIn("Monthly statement and balance list: S$300.01 on the statement", finding["saw"][0])

    def test_each_kind_of_difference_has_its_money(self):
        self.save_all()
        rows = month_tests.TotalTest.sheet(self.folder / "Shopee" / month_tests.BALANCE)
        base.write_xlsx(self.folder / "Shopee" / month_tests.BALANCE, {ms.BALANCE_SHEET: [row for row in rows if row[3:4] != ["2612FAKE000002"]]})
        self.settled = [(day, kind, number, cents + 250 if day == "2026-12-15" else cents) for day, kind, number, cents in self.settled]
        self.save_lazada()
        self.look(save=False)
        shopee, lazada = self.one(ADDS_UP), self.one(ADDS_UP, "Lazada")
        self.assertEqual((shopee["cents"], len(shopee["saw"]), lazada["cents"]), (15000, 3, 250))
        self.assertIn("15 December 2026", lazada["saw"][0])

    def amounts(self, month="2026-12"):
        """{check of the month: by how much it does not add up}."""
        month = month_files.Month.parse(month)
        return {check.name: check.cents for check in month_files.MonthCheck(month, month_files.MonthFolder(self.folder, month).read()).checks if check.status == month_files.DIFFERENT}

    def test_by_how_much_each_check_of_the_month_differs(self):
        balance = self.folder / "Shopee" / month_tests.BALANCE
        self.save_all()
        kept = self.lines_out
        self.lines_out = [(*line[:4], line[4] - 300) if line[3:4] == ("2612FAKE000002",) else line for line in kept]
        self.balance_file(f"Marketplace/Shopee/{balance.name}")
        self.assertEqual(self.amounts(), {month_tests.STATEMENT: 300, month_tests.BY_DAY: 300})
        self.drop(month_tests.INCOME)  # now the day is not known
        self.assertEqual(self.amounts(), {month_tests.STATEMENT: 300})
        self.lines_out = kept
        self.save_all()
        rows = month_tests.TotalTest.sheet(balance)
        at = next(n for n, row in enumerate(rows) if row[0] == "Total Money In")
        rows[at][4] = base.money(ms.to_cents(rows[at][4], "") + 250)
        base.write_xlsx(balance, {ms.BALANCE_SHEET: rows})
        self.assertEqual(self.amounts()[month_tests.WALLET], 250)

    def test_by_how_much_a_hole_and_two_lists_that_do_not_join_differ(self):
        self.save_all()
        balance = self.folder / "Shopee" / month_tests.BALANCE
        rows = month_tests.TotalTest.sheet(balance)
        base.write_xlsx(balance, {ms.BALANCE_SHEET: [row for row in rows if row[3:4] != ["2612FAKE000002"]]})
        self.assertEqual(self.amounts()[month_tests.WALLET], 15000)
        self.save_all()
        self.month_before(start=5320, last="2026-11-20")
        self.assertEqual(self.amounts("2026-11")[month_tests.WALLET], 320)

    def test_the_balance_list_that_lazada_gives_only_from_january(self):
        self.save_all()
        self.drop(month_tests.LAZADA_BALANCE)
        self.look(save=False)
        for check in (ADDS_UP, OPENING):
            self.assertEqual(self.row(check, "Lazada")[0], NOT_CHECKED)
            self.assertIn("Lazada_MyBalance_Dec2026.xlsx is missing", self.row(check, "Lazada")[1])

    def test_the_money_when_the_first_wrong_check_has_none(self):
        """An order row that contradicts itself has no amount. The balance list is wrong by S$2.50."""
        self.shopee[0][base.SHOPEE_HEADER.index("Product Price")] = 1
        self.save_all()
        balance = self.folder / "Shopee" / month_tests.BALANCE
        rows = month_tests.TotalTest.sheet(balance)
        at = next(n for n, row in enumerate(rows) if row[0] == "Total Money In")
        rows[at][4] = base.money(ms.to_cents(rows[at][4], "") + 250)
        base.write_xlsx(balance, {ms.BALANCE_SHEET: rows})
        self.look(save=False)
        self.assertEqual((len(self.one(ADDS_UP)["saw"]), self.one(ADDS_UP)["cents"]), (3, 250))


class OpeningTest(ChecksCase):
    """December starts with S$100.00."""

    def test_the_balance_goes_on(self):
        self.month_before(start=9000, lines=[("2026-11-29", "Seller Balance Payment", "Top up to Buyer Wallet", "", 1000)])
        self.look()
        self.assertEqual(self.row(OPENING), (OK, "S$100.00, as November 2026 ended"))

    def test_another_balance_is_one_finding_with_the_day(self):
        self.month_before(start=10350)
        self.look()
        finding = self.one(OPENING)
        self.assertEqual((finding["title"], finding["cents"], finding["first"]), ("Shopee, December 2026: the balance does not start where November 2026 ended", 350, "2026-12-01"))
        self.assertEqual(finding["saw"][0], "30 November 2026 ended with S$103.50 in the balance list of November 2026. 1 December 2026 starts with S$100.00 in the one of December 2026")

    def test_a_list_of_november_that_goes_on_into_december(self):
        self.month_before(start=10350, last="2026-12-03")
        self.look()
        self.assertEqual(self.one(OPENING)["cents"], 350)

    def test_a_list_that_begins_with_the_month(self):
        for name in (month_tests.INCOME, month_tests.BALANCE):
            (self.folder / "Shopee" / name).unlink()
        lines = [line for line in self.lines_out if line[0] >= "2026-12-01"]
        self.balance_file("Marketplace/Shopee/my_balance_transaction_report.shopee.20261201_20261231.xlsx", period=("2026-12-01", "2026-12-31"), rows=lines, start=7000)
        self.month_before(start=7000)
        self.look(save=False)
        self.assertEqual(self.row(OPENING), (OK, "S$70.00, as November 2026 ended"))
        self.month_before(start=7001)
        self.look(save=False)
        self.assertEqual(self.one(OPENING)["cents"], 1)

    def test_no_list_of_the_month_before_or_one_that_begins_late(self):
        """The list of December begins on 25 November, so November is there but not in full."""
        self.look()
        self.assertEqual(self.row(OPENING), (NOT_CHECKED, "not checked: the balance list does not cover 1 November 2026 to 24 November 2026"))
        self.look("2027-01")
        self.assertEqual(self.row(OPENING, month="2027-01")[0], NOT_CHECKED)
        self.assertIn("20270101_20270131.xlsx is missing", self.row(OPENING, month="2027-01")[1])
        self.balance_file("Marketplace/Shopee/my_balance_transaction_report.shopee.20270102_20270131.xlsx", period=("2027-01-02", "2027-01-31"), rows=[("2027-01-05", "Withdrawals", "Withdrawal", "", -100)], start=15000)
        self.look("2027-01")
        self.assertEqual(self.row(OPENING, month="2027-01"), (NOT_CHECKED, "not checked: the balance list does not cover 1 January 2027"))

    def test_lazadas_list_has_no_balance_after_each_line(self):
        path = self.folder / "Lazada" / "Lazada_MyBalance_Nov2026.xlsx"
        base.write_xlsx(path, {"Sheet1": [list(ms.LAZADA_BALANCE_COLUMNS), ["2026-11-02", "Settlement", "FAKE", "1.00"], ["2026-12-02", "Settlement", "FAKE", "1.00"]]})
        self.look()
        self.assertEqual(self.row(OPENING, "Lazada"), (NOT_CHECKED, "not checked: the balance list does not show the balance after each line"))

    def test_money_on_the_first_of_the_month(self):
        self.month_before(start=10000)
        self.lines_out.append(("2026-12-01", "Seller Balance Payment", "Top up to Buyer Wallet", "", -700))
        self.lines_out.sort(key=lambda line: line[0])
        self.look()
        self.assertEqual(self.row(OPENING), (OK, "S$100.00, as November 2026 ended"))
        self.drop("my_balance_transaction_report.shopee.20261101_20261130.xlsx")
        self.month_before(start=10000, last="2026-12-03", lines=[("2026-12-01", "Seller Balance Payment", "Top up to Buyer Wallet", "", -700)])
        self.look()
        self.assertEqual(self.row(OPENING), (OK, "S$100.00, as November 2026 ended"))

    def test_a_line_that_is_missing_at_the_turn_of_the_month_in_one_list(self):
        """One list has both months, so it is on both sides. The line between them was taken out."""
        self.drop(month_tests.BALANCE)
        name = "my_balance_transaction_report.shopee.20261101_20261231.xlsx"
        lines = [("2026-11-26", "Withdrawals", "Withdrawal", "", -100), ("2026-11-30", "Withdrawals", "Withdrawal", "", -300), ("2026-12-05", "Withdrawals", "Withdrawal", "", -100)]
        self.balance_file(f"Marketplace/Shopee/{name}", period=("2026-11-01", "2026-12-31"), rows=lines, start=10000)
        self.look(save=False)
        self.assertEqual(self.row(OPENING), (OK, "S$96.00, as November 2026 ended"))
        rows = month_tests.TotalTest.sheet(self.folder / "Shopee" / name)
        base.write_xlsx(self.folder / "Shopee" / name, {ms.BALANCE_SHEET: [row for row in rows if row[5:6] != ["-3.00"]]})
        self.look(save=False)
        self.assertEqual(self.one(OPENING)["cents"], 300)


class TwoSourcesTest(ChecksCase):
    def differs(self, count, cents, **options):
        """Orders for which SiteGiant shows a payout of so many cents more than Shopee paid."""
        for n in range(count):
            self.sold(f"2612FAKES{n:05d}", **options)
            row = self.payments["Shopee"][-1]
            row["Shopee Payout Amount (SGD)"] = base.money(ms.to_cents(row["Shopee Payout Amount (SGD)"], "") + cents)

    def test_the_same_in_both(self):
        self.sold("2612FAKEV00001")
        self.shopee_row("2612FAKEV00002", 0, "2026-12-10", status="Cancelled")
        self.look()
        self.assertEqual(self.row(SOURCES), (OK, "1 order the same in both; 1 cancelled or returned without a payout"))

    def test_the_limit_is_five_orders_or_twenty_dollars(self):
        for count, cents, status in ((4, 499, OK), (5, 1, LOOK), (4, 500, LOOK), (1, -2000, LOOK), (1, -1999, OK)):
            with self.subTest(count=count, cents=cents):
                self.only_mine()
                self.sold("2612FAKEV00001")
                self.differs(count, cents)
                self.look()
                self.assertEqual(self.row(SOURCES)[0], status, self.row(SOURCES))
                self.assertIn(f"1 order the same in both, {count} order", self.row(SOURCES)[1])
        self.assertIn("less than the limit of 5 orders or S$20.00", self.row(SOURCES)[1])

    def test_what_the_finding_says(self):
        self.only_mine()
        self.differs(5, 300)
        self.look()
        finding = self.one(SOURCES)
        self.assertEqual((finding["cents"], len(finding["orders"])), (1500, 5))
        self.assertEqual(finding["saw"], ["5 orders: Shopee paid out S$15.00 less than SiteGiant shows"])

    def test_an_order_counts_from_its_fortieth_day(self):
        self.only_mine()
        self.differs(5, 300, day="2026-12-20", paid="2026-12-22")
        for read_on, status in (("2027-01-28", NOT_CHECKED), ("2027-01-29", LOOK)):
            with self.subTest(read_on):
                self.read_on = read_on
                self.look()
                self.assertEqual(self.row(SOURCES)[0], status)
        self.read_on = "2027-01-28"
        self.look()
        self.assertIn("0 orders the same in both; not checked: no order of this month can be compared yet; 5 orders were", self.row(SOURCES)[1])
        self.sold("2612FAKEV00001")
        self.look()
        self.assertEqual(self.row(SOURCES), (NOT_CHECKED, "1 order the same in both; not checked: 5 orders were less than 40 days old in SiteGiant's report"))

    def test_what_shopee_books_after_the_payout_is_a_known_reason(self):
        """SiteGiant shows the handling fee of the first order, only the refund of the second, and nothing of the third."""
        self.only_mine()
        for n, shown in enumerate((-447, -900, 0, 0, 0)):
            order = f"2612FAKEH{n:05d}"
            self.sold(order, listed=False)
            self.sold(order, own=False)
            row = self.payments["Shopee"][-1]
            row["Order Adjustment Amount (SGD)"], row["Shopee Payout Amount (SGD)"] = base.money(shown), base.money(ms.to_cents(row["Shopee Payout Amount (SGD)"], "") + shown)
            self.adjusted(order, -447, month_tests.own_tests.HANDLING, day="2026-12-20")
            self.adjusted(order, -900, day="2026-12-21")
        self.look()
        self.assertEqual(self.row(SOURCES), (OK, "5 orders the same in both"))

    def test_an_order_that_only_one_of_them_has(self):
        self.only_mine()
        self.sold("2612FAKEV00001")
        self.sold("2612FAKEV00002", listed=False)
        self.look()
        self.assertEqual((self.one(SOURCES)["orders"], self.one(SOURCES)["cents"]), (["2612FAKEV00002"], 8200))
        self.assertEqual(self.one(SOURCES)["saw"], ["1 order: Shopee paid out S$82.00 more than SiteGiant shows"])

    def test_an_order_of_sitegiant_that_shopee_can_still_pay(self):
        """The files end on 31 December, so an order of 10 December may be in the next one."""
        self.only_mine()
        self.sold("2612FAKEV00001")
        self.sold("2612FAKEV00002", own=False)
        self.look()
        self.assertEqual(self.row(SOURCES), (NOT_CHECKED, "1 order the same in both; not checked: for 1 order the files do not cover the days"))

    def test_what_shopee_booked_after_sitegiants_report(self):
        """A report can be a day behind, so an order that was paid the day before it is not a difference."""
        self.only_mine()
        self.sold("2612FAKEV00001", paid="2027-01-22", listed=False)
        self.sold("2612FAKEV00002", paid="2027-01-24", listed=False)
        self.shopee_row("2612FAKEV00003", 0, "2026-12-10", status="Cancelled")
        self.save_all()
        for name in (month_tests.INCOME, month_tests.BALANCE):
            self.drop(name)
        self.save_shopee("20261125_20270131", ("2026-11-25", "2027-01-31"))
        for read_on, orders in (("2027-01-25", ["2612FAKEV00001"]), ("2027-01-26", ["2612FAKEV00001", "2612FAKEV00002"])):
            with self.subTest(read_on):
                self.read_on = read_on
                self.look(save=False)
                self.assertEqual(self.one(SOURCES)["orders"], orders)

    def test_a_fee_that_sitegiant_leaves_out_is_named(self):
        for n in range(5):
            self.item(f"88003{n}", listed=True, **{"Sponsored Affiliates": -600})
        self.look()
        self.assertEqual(self.row(SOURCES, "Lazada")[0], OK)
        for row in self.payments["Lazada"]:
            row["Sponsored Affiliates"] = "0"
        self.look()
        finding = self.one(SOURCES, "Lazada")
        self.assertEqual(finding["cents"], 3000)
        self.assertEqual(finding["saw"], ["5 orders: Lazada paid out S$30.00 less than SiteGiant shows", "The difference by name: Sponsored Affiliates -S$30.00"])

    def test_what_lazada_booked_after_the_file_is_not_a_difference(self):
        for n in range(5):
            self.item(f"88003{n}", listed=True)
            self.payments["Lazada"][-1].update({"Transaction Date": "12 Dec 2026, 20 Jan 2027", "Lost Claim": "9.00"})
        self.look()
        self.assertEqual(self.row(SOURCES, "Lazada")[0], NOT_CHECKED)
        self.assertIn("for 5 orders the files do not cover the days", self.row(SOURCES, "Lazada")[1])

    def test_lazada_orders_of_a_month_without_its_report(self):
        """A report may lack three quiet days in a row, and these orders were paid within three days. Their whole month is missing."""
        for n in range(5):
            row = self.lazada_row(f"88004{n}", "2026-11-10", price=10000, commission=-1000)
            row["Transaction Date"] = "12 Nov 2026"
        self.look()
        self.assertEqual(self.found(SOURCES, "Lazada", "2026-11"), [])
        self.assertEqual(self.row(SOURCES, "Lazada", "2026-11")[0], NOT_CHECKED)
        self.assertIn("for 5 orders the files do not cover the days", self.row(SOURCES, "Lazada", "2026-11")[1])

    def test_lazada_orders_just_outside_its_reports(self):
        """The first report starts one day after an order was placed, and the last one ends one day before it was paid."""
        for row in self.lazada:
            row[9] = "05 Dec 2026"
        self.save_all()
        with open(self.folder / "Lazada" / "Lazada_IncomeReport_Jan2027.csv", "w", newline="", encoding="utf-8-sig") as handle:
            self.lazada = []
            for n in range(1, 11):
                self.lazada_day(f"{n:02d} Jan 2027", f"{n + 1:02d} Jan 2027", 1000)
            for row in self.lazada:
                row[9] = "05 Dec 2026"
            csv.writer(handle, delimiter=";").writerows([base.LAZADA_HEADER, *self.lazada])
        self.read_on = "2027-01-12"
        for number, placed, paid in (("880041", "2026-11-30", "02 Dec 2026"), ("880042", "2026-12-02", "11 Jan 2027")):
            with self.subTest(placed):
                self.payments["Lazada"].clear()
                self.lazada_row(number, placed, price=10000, commission=-1000)["Transaction Date"] = paid
                self.look("2027-01", save=False)
                self.assertEqual(self.found(SOURCES, "Lazada", placed[:7]), [])
                self.assertIn("for 1 order the files do not cover the days", self.row(SOURCES, "Lazada", placed[:7])[1])

    def test_without_one_of_the_two(self):
        self.look(sitegiant=[])
        self.assertEqual(self.row(SOURCES), (NOT_CHECKED, "not checked: SiteGiant: SiteGiant's payment reports were not given"))
        self.sold("2612FAKEV00001")
        self.drop(month_tests.INCOME)
        self.look(save=False)
        self.assertEqual(self.row(SOURCES)[0], NOT_CHECKED)
        self.assertIn("is missing", self.row(SOURCES)[1])
        self.assertIn("payment report of this month was not given", self.row(SOURCES, "Lazada")[1])

    def test_each_order_has_the_day_of_its_own_report(self):
        """November's report is from 1 December and December's from 20 February. Five orders of November were paid in between."""
        self.only_mine()
        self.sold("2612FAKEV00001")
        for n in range(5):
            self.sold(f"2611FAKEV{n:05d}", day="2026-11-26", paid="2026-12-03", listed=False)
            self.waiting(f"2611FAKEV{n:05d}", "2026-11-26")
        self.save_all()
        parts = [[row for row in self.payments["Shopee"] if row["Order Date"][:7] == month] for month in ("2026-11", "2026-12")]
        self.look(save=False, sitegiant=[self.export("nov", self.headers["Shopee"], parts[0], made="2026-12-01"), self.export("dec", self.headers["Shopee"], parts[1])])
        self.assertEqual((self.row(SOURCES, month="2026-11")[0], self.found(SOURCES, month="2026-11")), (NOT_CHECKED, []))
        self.assertIn("5 orders were less than 40 days old in SiteGiant's report", self.row(SOURCES, month="2026-11")[1])

    def test_an_order_that_only_sitegiant_shows_as_paid(self):
        """Shopee can pay an order after more than 40 days, so its files must go on to the day of SiteGiant's report."""
        self.only_mine()
        self.sold("2612FAKEV00001")
        self.save_all()
        self.drop(month_tests.INCOME)
        self.drop(month_tests.BALANCE)
        self.save_shopee("20261101_20261231", ("2026-11-01", "2026-12-31"))
        self.sold("2611FAKEV00001", day="2026-11-10", own=False)
        for read_on, status in (("2027-02-20", NOT_CHECKED), ("2027-01-01", NOT_CHECKED), ("2026-12-31", LOOK)):
            with self.subTest(read_on):
                self.read_on = read_on
                self.look(save=False)
                self.assertEqual(self.row(SOURCES, month="2026-11")[0], status)

    def test_a_file_that_ends_before_the_month(self):
        """What it has is the same. An order that Shopee paid later and SiteGiant lacks would not be seen."""
        self.only_mine()
        self.sold("2612FAKEV00001", day="2026-12-01", paid="2026-12-03")
        self.save_all()
        self.drop(month_tests.INCOME)
        self.save_shopee("20261125_20261210", ("2026-11-25", "2026-12-10"))
        self.look(save=False)
        self.assertEqual(self.row(SOURCES), (NOT_CHECKED, "1 order the same in both; not checked: the income file does not cover 11 December 2026 to 31 December 2026"))

    def test_orders_without_a_payout_are_counted(self):
        self.only_mine()
        self.sold("2612FAKEV00001")
        self.waiting("2612FAKEV00002", "2026-12-10", status="Cancelled")
        self.waiting("2612FAKEV00003", "2026-12-10", status="Lost Or Damaged")
        self.shopee_row("2612FAKEV00004", 10000, "2026-12-10", refund=-10000)
        self.look()
        self.assertEqual(self.row(SOURCES), (OK, "1 order the same in both; 3 cancelled or returned without a payout"))
        for number, status in ((5, "Completed"), (6, "Shipped")):  # placed 72 days before the report
            self.waiting(f"2612FAKEV{number:05d}", "2026-12-10", status=status)
        self.look()
        self.assertEqual(self.row(SOURCES), (NOT_CHECKED, "1 order the same in both; 3 cancelled or returned without a payout; not checked: 2 orders have no payout yet"))

    def test_an_order_with_a_charge_and_no_payout_does_not_wait(self):
        """The fee took all of the sale, so there is nothing to pay out."""
        self.only_mine()
        self.sold("2612FAKEV00001")
        self.shopee_row("2612FAKEV00002", 500, "2026-12-10", commission=500)
        self.look()
        self.assertEqual(self.row(SOURCES), (OK, "1 order the same in both; 1 cancelled or returned without a payout"))

    def test_an_affiliate_fee_alone_still_waits(self):
        """SiteGiant shows it before the payout. It is no fee that the payout is made of."""
        self.only_mine()
        self.sold("2612FAKEV00001")
        self.waiting("2612FAKEV00002", "2026-12-10").update({"AMS Commission Fee (SGD)": "3.00"})
        self.look()
        self.assertEqual(self.row(SOURCES), (NOT_CHECKED, "1 order the same in both; not checked: 1 order has no payout yet"))


class ShareTest(ChecksCase):
    """Whole weeks of SiteGiant from Monday 5 October 2026. 25 orders of S$100.00 a week with 4% affiliate commission."""

    def weeks(self, last=("2026-12-14", 400), count=25, charge="ams", usual=400, first="2026-10-05", net=10000):
        monday, end = date.fromisoformat(first), date.fromisoformat(last[0])
        while monday <= end:
            cents = last[1] if monday == end else usual
            for n in range(count if monday == end else 25):
                self.shopee_row(f"FAKE{monday:%m%d}{n:03d}", net, str(monday + timedelta(days=n % 7)), **{charge: -cents if charge == "charge" else cents, "commission": 1000})
            monday += timedelta(days=7)

    def test_a_week_as_always(self):
        self.weeks()
        self.look()
        self.assertEqual(self.row(SHARE), (OK, "3 whole weeks compared; 1 with too few orders not compared"))

    def test_a_jump_of_a_whole_week(self):
        self.weeks(("2026-12-14", 1600))
        self.look()
        finding = self.one(SHARE)
        self.assertEqual((finding["title"], finding["cents"], finding["first"], finding["last"]), ("Shopee: affiliate commission jumped", 30000, "2026-12-14", "2026-12-20"))
        self.assertEqual(finding["saw"], ["Affiliate commission was 16.0% of sales from 14 December 2026 to 20 December 2026, usually 4.0%", "That is S$300.00 more in one week"])

    def test_both_limits_and_only_a_rise(self):
        for charge, usual, last, net, status in (("ams", 400, 1599, 10000, OK), ("ams", 400, 5000, 200000, OK), ("ams", 4000, 100, 10000, OK), ("ams", 400, 6400, 200000, LOOK),
                                                 ("charge", 200, 999, 10000, OK), ("charge", 200, 1000, 10000, LOOK), ("charge", 200, 3000, 200000, OK), ("charge", 200, 3200, 200000, LOOK)):
            with self.subTest(charge=charge, last=last, net=net):
                self.payments["Shopee"] = []
                self.weeks(("2026-12-14", last), charge=charge, usual=usual, net=net)
                self.look()
                self.assertEqual(self.row(SHARE)[0], status, self.row(SHARE))

    def test_one_odd_week_before_does_not_move_what_is_usual(self):
        self.weeks(("2026-12-14", 1700))
        for row in self.payments["Shopee"]:
            if row["Shopee Order No"].startswith("FAKE1109"):
                row["AMS Commission Fee (SGD)"] = "40.00"
                row["Shopee Payout Amount (SGD)"] = "50.00"
        self.look()
        self.assertIn("usually 4.0%", self.one(SHARE)["saw"][0])

    def test_a_week_that_is_not_over_or_has_few_orders(self):
        self.weeks(("2026-12-14", 1600))
        self.read_on = "2026-12-20"
        self.look()
        self.assertEqual(self.row(SHARE)[0], NOT_CHECKED)
        self.assertIn("SiteGiant's report was made on 20 December 2026, before the month was over", self.row(SHARE)[1])
        self.read_on, self.payments["Shopee"] = "2027-02-20", []
        self.weeks(("2026-12-14", 9000), count=19)
        self.look()
        self.assertEqual(self.found(SHARE), [])
        self.payments["Shopee"] = []
        self.weeks(("2026-12-14", 9000), count=20)
        self.look()
        self.assertEqual(self.one(SHARE)["cents"], 20 * 8600)

    def test_a_week_that_the_report_has_only_in_part(self):
        """The report starts with October, a Thursday: those four days are no week."""
        self.weeks()
        for n in range(30):
            self.shopee_row(f"FAKE1001{n:03d}", 10000, "2026-10-01", ams=9000, commission=500)
        self.look()
        self.assertEqual(self.row(SHARE, month="2026-11"), (NOT_CHECKED, "2 whole weeks compared; not checked: 3 weeks without 6 weeks before"))

    def test_a_week_without_six_before(self):
        self.weeks(("2026-12-07", 1600), first="2026-11-02")
        self.look()
        self.assertEqual(self.row(SHARE), (NOT_CHECKED, "0 whole weeks compared; 2 with too few orders not compared; not checked: 2 weeks without 6 weeks before"))

    def test_a_week_of_orders_without_amounts(self):
        self.weeks(("2026-12-07", 400))
        for n in range(25):
            self.waiting(f"FAKEZ{n:04d}", "2026-12-15")
        self.shopee_row("FAKEY0001", 10000, "2026-12-09")  # paid without a fee, so it does not wait
        self.look()
        self.assertEqual(self.row(SHARE), (NOT_CHECKED, "2 whole weeks compared; 1 with too few orders not compared; not checked: 25 orders of these weeks have no payout yet"))
        for row in self.payments["Shopee"][-26:-1]:
            row["SiteGiant Order Status"] = "Cancelled"
        self.look()
        self.assertEqual(self.row(SHARE), (OK, "2 whole weeks compared; 2 with too few orders not compared"))

    def test_a_small_week_that_waits(self):
        """A week with fewer than 20 orders is not compared, so it does not matter that they wait."""
        self.weeks(("2026-12-07", 400))
        for n in range(19):
            self.waiting(f"FAKEZ{n:04d}", "2026-12-15")
        self.look()
        self.assertEqual(self.row(SHARE), (OK, "2 whole weeks compared; 2 with too few orders not compared"))

    def lazada_weeks(self, last="2026-12-27"):
        """25 orders of S$100.00 a week from Monday 5 October 2026 to this day."""
        self.payments["Lazada"] = []
        day, n = date(2026, 10, 5), 0
        while day <= date.fromisoformat(last):
            for _ in range(4 if day.weekday() < 4 else 3):
                self.lazada_row(f"8{n:08d}", str(day), price=10000, commission=-1000, affiliate=-400)
                n += 1
            day += timedelta(days=1)

    def test_the_last_week_of_a_lazada_report_that_was_made_too_early(self):
        """The report of 1 January lacks most orders of the last days, so that week must not count as one with few orders."""
        self.lazada_weeks()
        self.look()
        self.assertEqual(self.row(SHARE, "Lazada"), (OK, "4 whole weeks compared"))
        self.payments["Lazada"] = [row for row in self.payments["Lazada"] if row["Order Date"][:10] < "2026-12-24"]
        for read_on, status in (("2027-01-01", NOT_CHECKED), ("2027-01-04", NOT_CHECKED), ("2027-01-05", OK)):
            with self.subTest(read_on):
                self.read_on = read_on
                self.look()
                self.assertEqual(self.row(SHARE, "Lazada")[0], status, self.row(SHARE, "Lazada"))

    def test_the_first_week_after_a_lazada_report_that_was_made_too_early(self):
        """Its Monday is in November, whose report is from 1 December. December's own report is late enough."""
        self.lazada_weeks()
        self.save_all()
        header, rows = self.headers["Lazada"], self.payments["Lazada"]
        parts = [[row for row in rows if (row["Order Date"][:7] == "2026-12") == later] for later in (False, True)]
        for made, text in (("2026-12-01", "1 week that SiteGiant's reports do not have in full"), ("2026-12-05", None)):
            with self.subTest(made):
                self.look(save=False, sitegiant=[self.export("nov", header, parts[0], made=made), self.export("dec", header, parts[1])])
                status, says = self.row(SHARE, "Lazada")
                self.assertEqual(status, NOT_CHECKED if text else OK, says)
                self.assertIn(text or "4 whole weeks compared", says)

    def test_an_early_report_beside_a_newer_one(self):
        """November's report is from 25 November, so its last weeks are not whole, and December has no six weeks before."""
        self.weeks(("2026-12-14", 1600))
        self.save_all()
        header, rows = self.headers["Shopee"], self.payments["Shopee"]
        early = [row for row in rows if row["Order Date"][:10] <= "2026-11-24"]
        late = [row for row in rows if row["Order Date"][:7] == "2026-12"]
        self.look(save=False, sitegiant=[self.export("early", header, early, made="2026-11-25"), self.export("late", header, late)])
        self.assertEqual((self.found(SHARE), self.found(SHARE, month="2026-11")), ([], []))
        self.assertIn("1 week that SiteGiant's reports do not have in full", self.row(SHARE, month="2026-11")[1])
        self.assertIn("SiteGiant's report was made on 25 November 2026, before the month was over", self.row(SHARE, month="2026-11")[1])
        self.assertEqual(self.row(SHARE)[0], NOT_CHECKED)


class UnknownLineTest(ChecksCase):
    """A line of the sheet Adjustment that no reader knows, and that the balance list lacks."""

    LOOKING = NEW_FEE, RATE, ADDS_UP, SOURCES

    def setUp(self):
        super().setUp()
        self.only_mine()
        self.sold("2612FAKEV00001")
        self.sold("2611FAKEV00001", day="2026-11-26", paid="2026-12-03")

    def test_no_check_is_ok_with_a_line_that_nobody_knows(self):
        self.look()
        self.assertEqual([self.row(check)[0] for check in self.LOOKING], [OK] * 4)
        for order, reason in (("2612FAKEV00001", "for order 2612FAKEV00001"), ("", "")):
            with self.subTest(order=order):
                self.adjustments = []
                self.nobody_knows(order, reason=reason)
                self.look(expect=2)
                for check in self.LOOKING:
                    self.assertEqual(self.row(check)[0], NOT_CHECKED, check)
                    self.assertIn("the sheet Adjustment has 1 line that nobody knows: Example Penalty", self.row(check)[1])
                    self.assertEqual(self.row(check)[1].count("nobody knows"), 1)
                self.assertNotIn("FAKE", self.said)

    def test_a_payment_to_us_that_was_taken_instead(self):
        self.nobody_knows("2612FAKEV00001", kind="Logistics Related Compensation")
        self.look()
        self.assertIn("nobody knows: Logistics Related Compensation", self.row(ADDS_UP)[1])
        self.nobody_knows("", kind="2612")
        self.look()
        self.assertIn("2 lines that nobody knows: Logistics Related Compensation, without a name", self.row(ADDS_UP)[1])

    def test_the_month_of_the_line_and_the_month_of_its_order(self):
        """The line is of December and its order of November: what that order paid and was charged is not sure either."""
        self.nobody_knows("2611FAKEV00001")
        self.look()
        says = {(check, month): "nobody knows" in self.row(check, month=month)[1] for check in self.LOOKING for month in ("2026-10", "2026-11", "2026-12")}
        self.assertEqual({where for where, said in says.items() if not said}, {*((check, "2026-10") for check in self.LOOKING), (ADDS_UP, "2026-11")})

    def test_a_line_in_two_income_files_counts_once_and_two_the_same_in_one_count_twice(self):
        self.nobody_knows("2612FAKEV00001")
        self.save_all()
        self.income_file("Marketplace/Shopee/Income.released.sg.20261120_20261231.xlsx", period=("2026-11-20", "2026-12-31"))
        self.look(save=False)
        self.assertIn("has 1 line that", self.row(ADDS_UP)[1])
        self.nobody_knows("2612FAKEV00001")
        self.look()
        self.assertIn("has 2 lines that nobody knows: Example Penalty", self.row(ADDS_UP)[1])

    def test_lazada_never_has_shopees_line(self):
        self.every_lazada_day()
        self.item("880099", listed=True)
        self.sold("2612FAKEV00001")
        self.nobody_knows("2612FAKEV00001")
        self.look()
        self.assertEqual({row["platform"] for row in self.result["results"] if "nobody knows" in row["text"]}, {"Shopee"})

    def test_a_line_of_nothing_is_not_checked(self):
        self.only_mine()
        self.sold("2612FAKEV00001")
        self.nobody_knows("2612FAKEV00001", 0)
        self.look()
        self.assertEqual([self.row(check)[0] for check in (NEW_FEE, RATE, ADDS_UP, SOURCES)], [NOT_CHECKED] * 4)


class WholeRunTest(ChecksCase):
    def test_nothing_is_changed_and_nothing_private_is_on_the_screen(self):
        self.sold("2612FAKER00001")
        for n in range(6):
            self.sold(f"2612FAKED{n:05d}", service=1000)
        self.look()
        before = {path: path.read_bytes() for path in self.dir.rglob("*") if path.is_file()}
        argv = ["--month", "2026-12", "--folder", str(self.folder), "--known", str(self.dir / "known.json"), "--records", str(self.dir / "records"), "--sitegiant", *map(str, self.sitegiant())]
        self.assertEqual(self.command(argv), 1)
        self.assertEqual({path: path.read_bytes() for path in self.dir.rglob("*") if path.is_file()}, before)
        self.assertIn("Nothing was written", self.said)
        self.assertIn("Shopee charges a programme fee we do not know", self.said)
        self.assertNotRegex(self.said, r"FAKE\w*\d{4}|fake-buyer")
        self.assertNotRegex((self.said + json.dumps(self.result)).lower(), "finance|fake-buyer")

    def test_the_file_has_a_row_for_every_check_month_and_platform(self):
        self.look()
        self.assertEqual((self.result["schema"], self.result["months"]), ("xb.marketplace_checks.v1", ["2026-10", "2026-11", "2026-12"]))
        rows = [(row["month"], row["platform"], row["check"]) for row in self.result["results"]]
        self.assertEqual(sorted(rows), sorted([*((month, platform, check) for month in self.result["months"] for platform in ("Shopee", "Lazada")
                                                 for check in (NEW_FEE, RATE, FILE, ADDS_UP, OPENING, SOURCES, SHARE)), ("2026-12", "SiteGiant", FILE)]))

    def test_no_file_at_all_is_never_ok(self):
        self.look("2027-06", sitegiant=[], expect=2)
        self.assertEqual({row["status"] for row in self.result["results"]}, {NOT_CHECKED})
        self.assertEqual([row["text"] for row in self.result["results"] if row["text"] in ("", "not checked: ")], [])

    def test_a_list_of_known_fees_that_is_not_right_stops_the_run(self):
        good = json.dumps(self.known)
        for old, new in (('"xb.marketplace_known_fees.v1"', '"v2"'), ('"percent": ["3.00"]', '"percent": [3.0]'), ('"percent": ["3.00"]', '"percent": []'), ('"percent": ["3.00"]', '"percent": ["300"]'), ('"percent": ["3.00"]', '"percent": ["3.00"], "to": null'),
                         ('"programme"', '"program"'), ('"Shopee balance list"', '"Shopee list"'), ('"Lazada"', '"Other"'), ('"2026-12-15"', '"15 Dec"'), ('"names"', '"more": 1, "names"'), ("{", "", )):
            with self.subTest(new):
                self.assertIn(old, good)
                known, out = self.dir / "known.json", self.dir / "none.json"
                known.write_text(good.replace(old, new, 1), encoding="utf-8")
                self.assertEqual(self.command(["--month", "2026-12", "--folder", str(self.folder), "--known", str(known), "--out", str(out)]), 2)
                self.assertIn("Stopped: known.json: not a list of known fees", self.said)
                self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
