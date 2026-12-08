"""Months, names and file validation (pure functions)."""

from __future__ import annotations

from datetime import date, datetime, timezone
import unittest
from unittest import mock

from courier_statement_downloader import files
from courier_statement_downloader.files import (
    FileInvalid,
    alert_due,
    parse_month_text,
    previous_month,
    server_name_months,
    statement_filename,
    today_sgt,
    validate_month_key,
    validate_statement,
)
from tests.fixtures.fake_files import fake_html, fake_pdf, fake_xls, fake_xlsx


class MonthTests(unittest.TestCase):
    def test_parse_month_text(self) -> None:
        cases = {
            "Nov 2026": "2026-11", "November 2026": "2026-11", " nov  2026 ": "2026-11",
            "Sept 2026": "2026-09", "Sep-2026": "2026-09", "2026-11": "2026-11", "2026/1": "2026-01",
            "11/2026": "2026-11", "Nov 2026": "2026-11",
            "": None, "Nov": None, "2026": None, "Foo 2026": None, "13/2026": None,
            "2026-00": None, "Nov 1999": None, "Nov 2026 total $123": None, "x" * 50: None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_month_text(text), expected)

    def test_previous_month_and_alert_day(self) -> None:
        self.assertEqual(previous_month(date(2026, 12, 6)), "2026-11")
        self.assertEqual(previous_month(date(2027, 1, 2)), "2026-12")
        self.assertFalse(alert_due(date(2026, 12, 12)))
        self.assertTrue(alert_due(date(2026, 12, 13)))

    def test_today_is_singapore_time(self) -> None:
        late_utc = datetime(2026, 11, 30, 17, 0, tzinfo=timezone.utc)  # 1 Dec 01:00 SGT
        self.assertEqual(today_sgt(late_utc), date(2026, 12, 1))

    def test_month_key(self) -> None:
        self.assertEqual(validate_month_key("2026-11"), "2026-11")
        for bad in ("2026-13", "26-11", "2026-1", "2026-11x", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_month_key(bad)


class MonthNameAndServerNameTests(unittest.TestCase):
    def test_month_name_takes_the_picker_year(self) -> None:
        self.assertEqual(parse_month_text("NOVEMBER", 2026), "2026-11")
        self.assertEqual(parse_month_text(" September ", 2025), "2025-09")
        self.assertIsNone(parse_month_text("NOVEMBER"))
        self.assertIsNone(parse_month_text("NOVEMBRE", 2026))
        self.assertEqual(parse_month_text("Nov 2025", 2026), "2025-11")  # an explicit year wins

    def test_server_name_months(self) -> None:
        self.assertEqual(server_name_months("Statement_en_00000999_20261101_20261130.pdf"), ("2026-11", "2026-11"))
        self.assertEqual(server_name_months("Statement_en_999_2026-11-01_2026-11-30.xlsx"), ("2026-11", "2026-11"))
        # Both dates are read: a to-date in another month, or a date that is not
        # a real month, can never pass as the asked month.
        self.assertEqual(server_name_months("Statement_en_999_20261101_20261201.pdf"), ("2026-11", "2026-12"))
        self.assertEqual(server_name_months("x_20261301_20261330.pdf"), (None, None))
        for name in ("statement.pdf", "Statement_en_20261101.pdf", "", None):
            with self.subTest(name=name):
                self.assertIsNone(server_name_months(name))


class NameTests(unittest.TestCase):
    def test_names(self) -> None:
        self.assertEqual(statement_filename("2026-11", "summary", "Courier", ".pdf"), "2026-11 Courier statement.pdf")
        self.assertEqual(statement_filename("2026-11", "breakdown", "Courier", ".xlsx"),
                         "2026-11 Courier statement breakdown.xlsx")
        self.assertEqual(statement_filename("2026-11", "breakdown", "Courier", ".xls"),
                         "2026-11 Courier statement breakdown.xls")
        for args in (("2026-11", "summary", "Courier", ".xlsx"), ("2026-11", "breakdown", "Courier", ".pdf"),
                     ("2026-11", "summary", "../x", ".pdf"), ("2026-11", "summary", "", ".pdf"),
                     ("bad", "summary", "Courier", ".pdf")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                statement_filename(*args)


class ValidationTests(unittest.TestCase):
    def test_valid_files(self) -> None:
        self.assertEqual(validate_statement("summary", fake_pdf()), ".pdf")
        self.assertEqual(validate_statement("breakdown", fake_xlsx()), ".xlsx")
        self.assertEqual(validate_statement("breakdown", fake_xls()), ".xls")

    def test_invalid_files(self) -> None:
        cases = [
            ("summary", b""), ("summary", fake_html()), ("summary", fake_pdf()[:-7]),
            ("summary", fake_xlsx()), ("breakdown", fake_pdf()), ("breakdown", fake_html()),
            ("breakdown", fake_xlsx(macros=True)), ("breakdown", b"PK\x03\x04broken"),
            ("breakdown", fake_xls()[:600]), ("breakdown", b"a,b\n1,2\n"), ("other", fake_pdf()),
        ]
        for kind, data in cases:
            with self.subTest(kind=kind, head=data[:8]), self.assertRaises(FileInvalid):
                validate_statement(kind, data)

    def test_zip_that_is_not_a_workbook(self) -> None:
        import io
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("readme.txt", "x")
        with self.assertRaises(FileInvalid):
            validate_statement("breakdown", buffer.getvalue())

    def test_size_cap(self) -> None:
        with mock.patch.object(files, "MAX_FILE_BYTES", 10):
            with self.assertRaises(FileInvalid):
                validate_statement("summary", fake_pdf())


if __name__ == "__main__":
    unittest.main()
