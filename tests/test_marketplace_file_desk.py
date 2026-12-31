"""Offline tests for the file desk: it tells the monthly files of Shopee and Lazada by their content, names them and files them.

Every order number, shop and amount here is made up. The files have the sheets, columns and words of the platforms' real
exports, and the name of the program that makes them. Nobody has seen Lazada's My Balance list yet: its headings are assumed.
The tests run the real command over folders of their own.

The table of section 6.2 of the plan (state x what can happen) is EveryStateTest. The rules I1 to I8 are named in the tests.
"""

import base64
import contextlib
import csv
import ctypes
import dataclasses
import hashlib
import io
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_file_desk as desk  # noqa: E402
import marketplace_file_kinds as kinds  # noqa: E402
import marketplace_statements as ms  # noqa: E402
import test_marketplace_match as base  # noqa: E402
import test_marketplace_month_files as month_tests  # noqa: E402
from tests.test_hub_files import js  # noqa: E402
from tests.test_hub_import import js as send  # noqa: E402

NOW = datetime(2027, 1, 4, 10, 0)
SAVED = datetime(2027, 1, 4, 9, 0)
SHOPEE_APP, LAZADA_APP = "Go XLSX", "Apache POI"
PDF, INCOME, BALANCE, REPORT = month_tests.PDF, month_tests.INCOME, month_tests.BALANCE, month_tests.LAZADA_INCOME
FIVE = {PDF: "statement (3).pdf", INCOME: "export.xlsx", BALANCE: "export (1).xlsx", REPORT: "Order details.txt"}


REAL_PDF_TEXT = ms._pdf_text  # the tests put another one in its place


class PcStops(BaseException):
    """The power goes: nothing in the program can catch it."""


def stamp(path, app):
    """Put the name of the program into a workbook, as every program that writes one does."""
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(zipfile.ZipInfo("docProps/app.xml", (2000, 1, 1, 0, 0, 0)), f"<Properties><Application>{app}</Application></Properties>")
    return path


def made_by_shopee(data, *more):
    """Put the names of its programs into a statement, as in Shopee's own. `more`: what another program that saves it again adds."""
    made = [b"/%s (%s)" % (key, b"\xfe\xff" + name.encode("utf-16-be")) for key, name in ((b"Creator", "wkhtmltopdf 0.12.4"), (b"Producer", "Qt 4.8.7"))]
    return data.replace(b"trailer", b"9 0 obj<<" + b"\n".join([*made, *more]) + b">>endobj\ntrailer")


def windows_error(number):
    """An error as Windows gives it: 32 is "another program has it", 5 is "access is denied"."""
    error = PermissionError(13, "made up")
    error.winerror = number
    return error


@contextlib.contextmanager
def cannot_open(path, number):
    real = desk._copy

    def copy(source, to):
        if source == path:
            raise windows_error(number)
        return real(source, to)
    with mock.patch.object(desk, "_copy", copy):
        yield


@contextlib.contextmanager
def held(path):
    """Another program has the file open for itself alone. On Windows for real; elsewhere a file cannot be held like that."""
    if os.name != "nt":
        with cannot_open(path, 32):
            yield
        return
    windows = ctypes.windll.kernel32
    windows.CreateFileW.restype = ctypes.c_void_p
    handle = windows.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise AssertionError("the file could not be held")
    try:
        yield
    finally:
        windows.CloseHandle(ctypes.c_void_p(handle))


def clock(when):
    """The time of a file, for a time in Singapore."""
    return when.replace(tzinfo=desk.SGT).timestamp()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class DeskCase(month_tests.MonthCase):
    """December 2026, on 4 January 2027. `made` has the files as downloaded; a test puts what it needs into the upload folder."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.lists = []  # (test, list) of every list that a test of this class writes

    @classmethod
    def tearDownClass(cls):
        """The Hub's own page must read every one of them, else it shows nothing."""
        said = js("return x.map((l) => { try { I.read(l); return 'read'; } catch (e) { return String(e); } });", [one for _, one in cls.lists])
        wrong = {test: words for (test, _), words in zip(cls.lists, said) if words != "read"}
        if wrong:
            raise AssertionError(f"the page refuses the list of {wrong}")
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(ms, "_pdf_program", lambda: None if self.no_tool else "pdftotext")
        patch.start()
        self.addCleanup(patch.stop)
        (self.dir / "temp").mkdir()
        patch = mock.patch.object(tempfile, "tempdir", str(self.dir / "temp"))
        patch.start()
        self.addCleanup(patch.stop)
        self.upload, self.hub = self.folder / "Upload here", self.dir / "hub" / "marketplace_files.json"
        for folder in (self.upload, self.hub.parent, self.dir / "work"):
            folder.mkdir()
        self.made = self.take_files()
        self.settings = {
            "schema": "xb.marketplace_file_desk.settings.v1", "marketplace_folder": str(self.folder), "upload_folder": str(self.upload),
            "hub_file": str(self.hub), "work_folder": str(self.dir / "work"), "shopee_shop": "fake", "first_month": "2026-12", "left_out": [],
            "folder_link": "https://drive.google.com/drive/folders/FAKE"}

    # --- files
    def save_pdf(self, total="S$300.00", days=("2026-12-01", "2026-12-31"), name=PDF, more=(), shop="fake"):
        super().save_pdf(total, days, name, ("Username", f": {shop}", *more))

    def make(self, save):
        """What `save` saves, as {proper name: bytes}. It is made in a place of its own, so nothing in the shared folder changes."""
        here = self.dir, self.folder
        self.dir = self.dir / "made"
        self.folder = self.dir / "Marketplace"
        for platform in ("Shopee", "Lazada"):
            (self.folder / platform).mkdir(parents=True, exist_ok=True)
        try:
            save()
            return self.take_files()
        finally:
            self.dir, self.folder = here

    def take_files(self):
        """The files that MonthCase saved, as {proper name: bytes}, taken out of the folders."""
        found = {}
        for path in sorted(self.folder.glob("*/*")):
            if path.suffix == ".xlsx":
                stamp(path, SHOPEE_APP if path.parent.name == "Shopee" else LAZADA_APP)
            data = path.read_bytes()
            found[path.name] = data.replace(b"\r\n", b"\n") if path.suffix == ".csv" else made_by_shopee(data) if path.suffix == ".pdf" else data
            path.unlink()
        return found

    def put(self, name, data, saved=SAVED, folder=None):
        path = (folder or self.upload) / name
        path.write_bytes(data)
        os.utime(path, (clock(saved), clock(saved)))
        return path

    def filed(self, name, data=None, saved=SAVED):
        return self.put(name, self.made[name] if data is None else data, saved, self.folder / ("Lazada" if name.startswith("Lazada") else "Shopee"))

    def book(self, sheets, app=SHOPEE_APP):
        base.write_xlsx(path := self.dir / "book.xlsx", sheets)
        return (stamp(path, app) if app else path).read_bytes()

    def report(self, rows=None, header=base.LAZADA_HEADER, delimiter=";", end="\n"):
        text = io.StringIO(newline="")
        csv.writer(text, delimiter=delimiter, lineterminator=end).writerows([header, *(self.december() if rows is None else rows)])
        return text.getvalue().encode("utf-8-sig")

    def december(self):
        return [row for row in self.lazada if row[2][3:6] == "Dec"]

    def put_parts(self, data, size=700, name="import.csv", leave_out=(), saved=SAVED, whole=None, says=None):
        """A file as the Hub's page sends it. `saved`: when the parts came. `says`: when the file was saved, as their names say it."""
        pieces = [data[n:n + size] for n in range(0, len(data), size)]
        return [self.put(desk.part_name(name, whole or sha(data), says or saved, n, len(pieces)), piece, saved)
                for n, piece in enumerate(pieces, 1) if n not in leave_out]

    # --- a look, and what it says
    def desk(self, command="run", expect=0, now=NOW, settings=None):
        (self.dir / "desk.json").write_text(json.dumps(self.settings if settings is None else settings), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = desk.main([command, "--settings", str(self.dir / "desk.json")], now=lambda: now, settle=lambda: None)
        self.said = out.getvalue() + err.getvalue()
        self.assertEqual(code, expect, self.said)
        if command == "run" and self.hub.is_file() and self.said.startswith(" ") | self.said.startswith("20"):
            self.lists.append((self.id(), self.list()))
        return self.said

    def list(self):
        return json.loads(self.hub.read_text(encoding="utf-8"))

    def loose(self):
        """{name: reason} of what stays and is on no row of a month."""
        return {row["name"]: row["reason"] for row in self.list()["loose"]}

    def month(self, month="2026-12"):
        """{kind: status} of one month."""
        return {row["kind"]: row["status"] for entry in self.list()["months"] if entry["month"] == month for row in entry["files"]}

    def row(self, kind, month="2026-12"):
        return next(row for entry in self.list()["months"] if entry["month"] == month for row in entry["files"] if row["kind"] == kind)

    def there(self):
        """{place: bytes} of every file in the shared folder."""
        return {path.relative_to(self.folder).as_posix(): path.read_bytes() for path in sorted(self.folder.rglob("*")) if path.is_file()}

    def everything(self):
        return {path.relative_to(self.dir).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
                for path in sorted(self.dir.rglob("*")) if path.is_file() and path.name != "desk.json"}


class WholeMonthTest(DeskCase):
    PLACES = {f"Shopee/{PDF}": PDF, f"Shopee/{INCOME}": INCOME, f"Shopee/{BALANCE}": BALANCE, f"Lazada/{REPORT}": REPORT}

    def put_all(self):
        for proper, name in FIVE.items():
            self.put(name, self.made[proper])

    def test_files_under_any_name_get_their_proper_name_and_place(self):
        """I1: the bytes are the same, and nothing is left behind or made beside them."""
        self.put_all()
        self.desk()
        self.assertEqual(self.there(), {place: self.made[name] for place, name in self.PLACES.items()})
        self.assertEqual(self.list()["loose"], [])
        self.assertEqual(self.month(), {"shopee_statement": "checked", "shopee_income": "checked", "shopee_balance": "checked",
                                        "lazada_income": "waits", "lazada_balance": "missing"})

    def test_the_names_are_those_that_every_reader_finds(self):
        self.put_all()
        self.desk()
        import marketplace_own_files as own
        import marketplace_weekly as weekly
        names = [path.name for path in (self.folder / "Shopee").iterdir()]
        self.assertTrue(all(weekly.ShopeeOwnFiles.NAMES.fullmatch(name) or weekly.ShopeeOwnFiles.STATEMENT.fullmatch(name) for name in names), names)
        for platform, expect in (("Shopee", INCOME), ("Lazada", REPORT)):
            file, problems = own.read_income_files(self.folder, platform)
            self.assertEqual((file is not None, problems), (True, []), expect)
        self.read(keep=False, expect=2)
        self.assertEqual([self.check(name)[0] for name in (month_tests.STATEMENT, month_tests.BY_DAY, month_tests.WALLET)], ["OK"] * 3)

    def test_a_dry_run_says_the_same_and_changes_nothing(self):
        self.put_all()
        self.put("holiday.jpg", b"\xff\xd8\xff\xe0 no text")
        before = self.everything()
        self.desk("look", expect=1)
        self.assertEqual(self.everything(), before)
        for proper, name in FIVE.items():
            self.assertRegex(self.said, rf"(?m)^  WOULD FILE  {re.escape(name)} -> (Shopee|Lazada)/{re.escape(proper)}$")
        self.assertIn("  STAYS       holiday.jpg: Not a file from this list", self.said)

    def test_a_second_look_changes_nothing_more(self):
        self.put_all()
        self.desk()
        before = self.there()
        self.desk(now=NOW + timedelta(minutes=10))
        self.assertEqual(self.there(), before)

    def test_the_time_of_the_download_stays_with_the_file(self):
        """Of two files with the same days the readers take the newest, so the time must not become the one of the filing."""
        self.put_all()
        self.desk()
        for place in self.PLACES:
            self.assertEqual((self.folder / place).stat().st_mtime, clock(SAVED))

    def test_the_log_has_both_names_and_the_checksum(self):
        self.put("export.xlsx", self.made[INCOME])
        self.desk()
        log = (self.dir / "work" / "file_desk_log.csv").read_text(encoding="utf-8")
        self.assertRegex(log, rf"2027-01-04 [\d:]+,export\.xlsx,Shopee/{re.escape(INCOME)},{sha(self.made[INCOME])}")


class EveryStateTest(DeskCase):
    """State x what can happen. Whatever does not fit stays, byte for byte, and is named with its own reason (I3, I4)."""

    def cases(self):
        """name -> (code, state, bytes, saved). `saved` None: as the others."""
        made, rows = self.made, self.december()
        week = dict(days=("2026-12-07", "2026-12-13"))
        weekly = self.make(lambda: self.save_pdf(**week))[PDF]
        other_pdf = self.make(lambda: self.save_pdf(shop="other.shop"))[PDF]
        november = self.make(lambda: self.save_pdf(days=("2026-11-01", "2026-11-30")))[PDF]
        two = self.make(lambda: self.save_pdf(more=("Statement for 2026-11-01 to 2026-11-30",)))[PDF]
        november_row = [*rows[0]]
        november_row[2] = "30 Nov 2026"
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w") as archive:
            archive.writestr(INCOME, made[INCOME])
        joined = [text if text != "Amount(Include Tax)" else "Amount incl GST (S$)" for text in base.LAZADA_HEADER]
        excel = self.dir / "excel.xlsx"
        with zipfile.ZipFile(io.BytesIO(made[INCOME])) as old, zipfile.ZipFile(excel, "w") as new:
            for part in old.infolist():
                new.writestr(part, old.read(part).replace(b"Go XLSX", b"Microsoft Excel"))
        balance_rows = self.sheet_of(made[BALANCE])
        hole = [row for row in balance_rows if row[3:4] != ["2612FAKE000002"]]
        missing_cell = made[REPORT].split(b"\n")
        missing_cell[3] = missing_cell[3].rsplit(b";", 1)[0]
        names = [row for row in balance_rows if row[:1] == ["Username (Seller)"]]
        return {
            "printed again.pdf": ("saved_again", "changed", made_by_shopee(made[PDF], b"/Producer (Microsoft: Print To PDF)"), None),
            "no maker.pdf": ("saved_again", "changed", made[PDF].replace(b"/Producer", b"/Other"), None),
            "changed later.pdf": ("saved_again", "changed", made[PDF] + b"\n1 0 obj<<>>endobj\nstartxref\n9\n%%EOF", None),
            "a cell is missing.csv": ("cut_off", "changed", b"\n".join(missing_cell), None),
            "one heading more.csv": ("joined", "changed", self.report([[*row, "x"] for row in rows], [*base.LAZADA_HEADER, "Month"]), None),
            "two shops.xlsx": ("another_shop", "other_shop", self.book({ms.BALANCE_SHEET: [
                row for line in balance_rows for row in ([line, ["Username (Seller)", "other.shop"]] if line in names else [line])]}), None),
            "half.crdownload": ("arriving", "arriving", made[INCOME], NOW - timedelta(minutes=5)),
            "old.crdownload": ("not_finished", "arriving", made[INCOME], NOW - timedelta(hours=2)),
            "x.tmp": ("arriving", "arriving", b"", NOW),
            "weekly.pdf": ("not_a_whole_month", "wrong_days", weekly, None),
            "two months.csv": ("two_months", "wrong_days", self.report([november_row, *rows]), None),
            "too early.xlsx": ("not_over", "wrong_days", made[INCOME], datetime(2026, 12, 31, 23, 0)),
            "november.pdf": ("before_the_list", "wrong_days", november, None),
            "sheet.gsheet": ("google_file", "changed", b'{"doc_id": "FAKE"}', None),
            "packed.zip": ("zipped", "changed", zipped.getvalue(), None),
            "empty.csv": ("empty", "changed", b"", None),
            "cut.csv": ("cut_off", "changed", made[REPORT][:-40], None),
            "cut.xlsx": ("cut_off", "changed", made[INCOME][:len(made[INCOME]) // 2], None),
            "excel.xlsx": ("saved_again", "changed", excel.read_bytes(), None),
            "comma.csv": ("saved_again", "changed", self.report(delimiter=","), None),
            "windows.csv": ("saved_again", "changed", self.report(end="\r\n"), None),
            "joined.csv": ("joined", "changed", self.report(header=joined), None),
            "joined.xlsx": ("joined", "changed", self.book({"Transactions": [joined, *rows]}, "LibreOffice/24"), None),
            "two statements.pdf": ("joined", "changed", two, None),
            "order details.xlsx": ("saved_again", "changed", self.book({"Order details": [base.LAZADA_HEADER, *rows]}, "Microsoft Excel"), None),
            "tidied.xlsx": ("joined", "changed", self.book({"Transactions": [["Month", "Date", "Transaction Type", "Description", "Order ID", "Money Direction"]]}), None),
            "hole.xlsx": ("not_adding_up", "changed", self.book({ms.BALANCE_SHEET: hole}), None),
            "new sheet.xlsx": ("new_form", "changed", self.book({ms.BALANCE_SHEET: balance_rows, "More": [["x"]]}), None),
            "other.pdf": ("another_shop", "other_shop", other_pdf, None),
            "other.xlsx": ("another_shop", "other_shop", self.book({ms.BALANCE_SHEET: [
                ["Username (Seller)", "other.shop"] if row[:1] == ["Username (Seller)"] else row for row in balance_rows]}), None),
            "holiday.jpg": ("not_on_the_list", "unknown", b"\xff\xd8\xff\xe0 no text", None),
            "note.pdf": ("not_on_the_list", "unknown", month_tests.pdf("An invoice"), None),
            "margin.xlsx": ("not_on_the_list", "unknown", self.book({"Summary": [["Margin", "2026"]]}), None),
            "my balance.xlsx": ("not_known_yet", "unknown", made[month_tests.LAZADA_BALANCE], None),
            "bad.xbpart": ("part_name", "unknown", b"part", None),
        }

    @staticmethod
    def sheet_of(data):
        rows = ms._workbook_rows(io.BytesIO(data), lambda book: ms.BALANCE_SHEET, "made up")
        return [[row.get(i, "") for i in range(max(row, default=0) + 1)] for row in rows]

    def put_cases(self):
        """Every case. No month asks for a file, so that each one is on the list of the loose files, with its code."""
        self.settings["left_out"] = [f"2026-12 {kind.code}" for kind in kinds.FILES]
        cases = self.cases()
        for name, (_, _, data, saved) in cases.items():
            self.put(name, data, saved or SAVED)
        (self.upload / "a folder").mkdir()
        return {**{name: (code, state) for name, (code, state, *_) in cases.items()}, "a folder": ("folder", "unknown")}

    def test_each_stays_with_its_own_reason(self):
        expect = self.put_cases()
        before = self.there()
        self.desk(expect=1)
        self.assertEqual({row["name"]: (row["reason"], row["code"]) for row in self.list()["loose"]}, expect)
        self.assertEqual(self.there(), before)
        self.assertTrue(all(row["words"] for row in self.list()["loose"]))
        # look again: the same, and so after the PC stopped in between, because nothing is remembered
        self.desk(expect=1, now=NOW + timedelta(minutes=1))
        self.assertEqual({row["name"]: (row["reason"], row["code"]) for row in self.list()["loose"]}, expect)
        self.assertEqual(self.there(), before)

    def test_each_goes_from_the_list_when_a_person_deletes_it(self):
        for name in self.put_cases():
            path = self.upload / name
            path.rmdir() if path.is_dir() else path.unlink()
        self.desk()
        self.assertEqual(self.list()["loose"], [])

    def test_a_right_file_beside_them_is_filed(self):
        self.put_cases()
        for proper, name in FIVE.items():
            self.put(name, self.made[proper])
        self.desk(expect=1)
        self.assertEqual(set(self.there()) & set(WholeMonthTest.PLACES), set(WholeMonthTest.PLACES))
        self.assertEqual(self.month()["shopee_statement"], "checked")

    def test_what_belongs_to_windows_or_excel_is_not_named(self):
        for name in ("desktop.ini", "Thumbs.db", "~$export.xlsx", ".~lock.export.xlsx#"):
            self.put(name, b"x")
        self.desk()
        self.assertEqual(self.list()["loose"], [])

    def test_an_unfinished_download_is_not_opened_and_then_filed_under_its_real_name(self):
        path = self.put("Unconfirmed 1.crdownload", self.made[INCOME], NOW)
        with mock.patch.object(kinds, "tell", side_effect=AssertionError("it was opened")):
            self.desk()
        os.rename(path, self.upload / "export.xlsx")
        os.utime(self.upload / "export.xlsx", (clock(SAVED),) * 2)
        self.desk()
        self.put("export (1).xlsx", self.made[INCOME])
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"export (1).xlsx": "is_in"})
        self.assertEqual(list(self.there()), [f"Shopee/{INCOME}", "Upload here/export (1).xlsx"])

    def test_a_file_that_still_grows_is_arriving(self):
        path = self.put("export.xlsx", self.made[INCOME][:500])
        (self.dir / "desk.json").write_text(json.dumps(self.settings), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = desk.main(["run", "--settings", str(self.dir / "desk.json")], now=lambda: NOW, settle=lambda: path.write_bytes(self.made[INCOME]))
        self.assertEqual((code, self.loose()), (0, {"export.xlsx": "arriving"}))

    def test_a_file_that_has_its_full_size_from_the_start_is_arriving(self):
        """A copy in progress can have its size at once, and its bytes later. Only the time tells it."""
        path = self.put("export.xlsx", self.made[INCOME])
        (self.dir / "desk.json").write_text(json.dumps(self.settings), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = desk.main(["run", "--settings", str(self.dir / "desk.json")], now=lambda: NOW, settle=lambda: os.utime(path, (clock(NOW),) * 2))
        self.assertEqual((code, self.loose()), (0, {"export.xlsx": "arriving"}))

    def test_too_large_is_not_opened(self):
        self.put("big.csv", self.made[REPORT])
        for limit in ("MOST_BYTES", "MOST_UNPACKED"):
            self.put("big.xlsx", self.made[INCOME])
            with self.subTest(limit), mock.patch.object(kinds, limit, 100):
                self.desk(expect=1)
                self.assertEqual(self.loose()["big.xlsx"], "too_large")
            self.assertEqual(self.there()["Upload here/big.xlsx"], self.made[INCOME])

    def test_not_over_yet_fits_once_it_was_saved_after_the_month(self):
        self.put("export.xlsx", self.made[INCOME], datetime(2026, 12, 31, 23, 59))
        self.desk(expect=1)
        self.assertEqual(self.row("shopee_income")["why"], "export.xlsx: It was saved before December 2026 was over. Export it again from the 3rd of the next month. A copy of the old export does not help.")
        self.put("export.xlsx", self.made[INCOME], datetime(2027, 1, 1, 0, 1))
        self.desk()
        self.assertIn(f"Shopee/{INCOME}", self.there())


class FiledBeforeTest(DeskCase):
    """A second file for the same month."""

    second = INCOME.replace(".xlsx", " (1).xlsx")

    def less(self, days=month_tests.DAYS):
        """The income file without its last order."""
        kept, self.shopee = self.shopee, self.shopee[:-1]
        made = self.make(lambda: self.save_shopee(days=days))
        self.shopee = kept
        return made[f"Income.released.sg.{days}.xlsx"]

    def test_the_same_again(self):
        for name in (PDF, INCOME, BALANCE, REPORT):
            self.filed(name)
            self.put(f"copy of {name}", self.made[name], NOW)
        before = self.there()
        self.desk(expect=1)
        self.assertEqual(set(self.loose().values()), {"is_in"})
        self.assertEqual((len(self.loose()), self.there()), (4, before))

    def test_fewer_lines(self):
        self.filed(INCOME)
        self.put("less.xlsx", self.less(), NOW)
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"less.xlsx": "has_less"})

    def test_a_fuller_one_goes_beside_the_old_one_and_counts(self):
        """I2: the old file keeps its name and its bytes."""
        old = self.less()
        self.filed(INCOME, old, SAVED - timedelta(days=1))
        self.put("more.xlsx", self.made[INCOME])
        second = INCOME.replace(".xlsx", " (1).xlsx")
        self.assertIn(f"WOULD FILE  more.xlsx -> Shopee/{second}\n", self.desk("look"))
        self.desk()
        self.assertEqual(self.there(), {f"Shopee/{INCOME}": old, f"Shopee/{second}": self.made[INCOME]})
        self.assertEqual(self.row("shopee_income")["file"], second)

    def test_a_fuller_one_that_is_older_would_not_count(self):
        self.filed(INCOME, self.less(), NOW)
        self.put("more.xlsx", self.made[INCOME])
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"more.xlsx": "is_older"})

    def test_each_has_lines_that_the_other_lacks(self):
        rows = self.december()
        self.filed(REPORT, self.report(rows[:20]))
        self.put("rest.csv", self.report(rows[20:]), NOW)
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"rest.csv": "has_other"})
        self.put("rest.csv", self.report(rows), NOW)
        self.desk()
        self.assertEqual(self.there()["Lazada/" + REPORT.replace(".csv", " (1).csv")], self.report(rows))

    def test_a_statement_with_another_total(self):
        self.filed(PDF)
        self.put("again.pdf", self.make(lambda: self.save_pdf("S$301.00"))[PDF], NOW)
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"again.pdf": "other_total"})

    def test_a_statement_is_told_by_its_month_and_its_total(self):
        """Row 258. November's has the same total, so by the total alone this one was in. It does not count, so nobody may be told to delete it."""
        self.filed("monthly_report_20261101.pdf", self.make(lambda: self.save_pdf(days=("2026-11-01", "2026-11-30")))[PDF])
        self.filed(PDF, self.make(lambda: self.save_pdf("S$301.00"))[PDF])
        self.put("again.pdf", self.made[PDF], NOW)
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"again.pdf": "other_total"})

    def test_one_that_is_older_than_a_damaged_newer_one(self):
        """Row 263. The readers take the newest of the same days, also when it is damaged. So this one would not count."""
        self.filed(INCOME, b"PK damaged", NOW)
        self.put("export.xlsx", self.made[INCOME])
        self.desk(expect=1)
        self.assertEqual((self.loose(), list(self.there())), ({"export.xlsx": "is_older"}, [f"Shopee/{INCOME}", "Upload here/export.xlsx"]))

    def test_a_file_that_contradicts_one_that_is_in_would_stop_every_reader(self):
        self.filed(INCOME)
        self.shopee[-1][base.SHOPEE_HEADER.index("Product Price")] += 1
        self.shopee[-1][base.SHOPEE_HEADER.index("Total Released Amount (S$)")] += 1
        made = self.make(lambda: self.save_shopee(days="20261201_20261231", period=("2026-12-01", "2026-12-31")))
        self.put("other.xlsx", made["Income.released.sg.20261201_20261231.xlsx"], NOW)
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"other.xlsx": "contradicts"})

    def test_days_that_are_in_as_a_part_of_a_longer_file(self):
        self.filed(BALANCE)
        lines, start = [line for line in self.lines_out if line[0] >= "2026-12-01"], 5000 + sum(line[4] for line in self.lines_out if line[0] < "2026-12-01")
        made = self.make(lambda: self.balance_file("Marketplace/Shopee/part.xlsx", period=("2026-12-01", "2026-12-31"), rows=lines, start=start))
        self.put("december.xlsx", made["part.xlsx"], NOW)
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"december.xlsx": "is_in"})

    def test_two_at_once_the_fuller_one_counts_whatever_their_names(self):
        for less, more in (("a.xlsx", "b.xlsx"), ("b.xlsx", "a.xlsx")):
            with self.subTest(less):
                self.put(less, self.less())
                self.put(more, self.made[INCOME])
                for command in ("look", "run"):
                    self.desk(command, expect=1)
                    self.assertRegex(self.said, rf"FILED?  +{more} -> Shopee/{re.escape(INCOME)}")
                    self.assertRegex(self.said, rf"STAYS +{less}: The one that is in has more")
                self.assertEqual(self.there()[f"Shopee/{INCOME}"], self.made[INCOME])
                (self.folder / "Shopee" / INCOME).unlink()

    def test_a_file_becomes_right_again_when_the_filed_one_is_taken_away(self):
        self.filed(INCOME)
        self.put("export.xlsx", self.made[INCOME])
        self.desk(expect=1)
        (self.folder / "Shopee" / INCOME).unlink()
        self.desk()
        self.assertEqual(list(self.there()), [f"Shopee/{INCOME}"])

    def test_a_damaged_file_in_its_place_is_never_written_over(self):
        self.filed(INCOME, b"damaged", SAVED - timedelta(days=1))
        self.put("export.xlsx", self.made[INCOME])
        self.desk(expect=1)  # the damaged one is named
        self.assertEqual(self.there(), {f"Shopee/{INCOME}": b"damaged", f"Shopee/{INCOME.replace('.xlsx', ' (1).xlsx')}": self.made[INCOME]})

    def test_no_free_name_is_left(self):
        for n in range(100):
            self.filed(INCOME.replace(".xlsx", f" ({n}).xlsx") if n else INCOME, b"damaged")
        self.put("export.xlsx", self.made[INCOME], NOW)
        before = self.there()
        self.desk(expect=1)
        self.assertEqual((self.loose(), self.there()), ({"export.xlsx": "no_name_left"}, before))

    def test_a_name_that_is_taken_at_the_last_moment(self):
        """I2 holds also when the list of names was read too early: the system itself refuses to write over a file."""
        self.put("export.xlsx", self.made[INCOME])
        real = desk.move_to_new_name

        def late(source, target):
            if target.name == INCOME:
                target.write_bytes(b"of somebody else")
            real(source, target)
        with mock.patch.object(desk, "move_to_new_name", late):
            self.desk()
        self.assertEqual(self.there(), {f"Shopee/{INCOME}": b"of somebody else", "Upload here/export.xlsx": self.made[INCOME]})
        self.assertEqual(self.loose(), {"export.xlsx": "not_sure"})  # what came there can be fuller
        os.utime(self.folder / "Shopee" / INCOME, (clock(SAVED - timedelta(days=1)),) * 2)
        self.desk(expect=1)
        self.assertEqual(self.there(), {f"Shopee/{INCOME}": b"of somebody else", f"Shopee/{INCOME.replace('.xlsx', ' (1).xlsx')}": self.made[INCOME]})


class StoppedTest(DeskCase):
    """Something goes wrong in the middle. The next look gives the same end result: one file, nothing lost."""

    def stop(self, after):
        real = desk.move_to_new_name

        def move(source, target):
            if after:
                real(source, target)
            raise PcStops
        with mock.patch.object(desk, "move_to_new_name", move), self.assertRaises(PcStops):
            self.desk()

    def test_the_pc_stops_right_before_and_right_after_the_move(self):
        for after in (False, True):
            with self.subTest(after=after):
                self.put("export.xlsx", self.made[INCOME])
                self.stop(after)
                self.desk()
                self.assertEqual(self.there(), {f"Shopee/{INCOME}": self.made[INCOME]})
                self.assertEqual(self.row("shopee_income")["file"], INCOME)
                (self.folder / "Shopee" / INCOME).unlink()

    def test_a_person_takes_the_file_away_or_changes_it_during_the_look(self):
        for change, code, exit_code in (("gone", None, 0), ("other", "arriving", 0)):
            with self.subTest(change):
                path = self.put("export.xlsx", self.made[INCOME])
                real = kinds.tell

                def tell(*args, **more):
                    told = real(*args, **more)
                    path.unlink() if change == "gone" else path.write_bytes(self.made[BALANCE])
                    return told
                with mock.patch.object(kinds, "tell", tell):
                    self.desk(expect=exit_code)
                self.assertEqual(self.loose(), {"export.xlsx": code} if code else {})
                self.assertNotIn(f"Shopee/{INCOME}", self.there())

    def test_a_reason_is_never_said_of_a_file_that_came_in_place_of_the_one_that_was_looked_at(self):
        real = kinds.tell
        for change, reasons in (("gone", {}), ("other", {"holiday.jpg": "arriving"})):
            with self.subTest(change):
                path = self.put("holiday.jpg", b"\xff\xd8")

                def tell(*args, **more):
                    try:
                        return real(*args, **more)
                    finally:
                        path.unlink() if change == "gone" else self.put("holiday.jpg", self.made[INCOME], NOW)
                with mock.patch.object(kinds, "tell", tell), mock.patch.object(desk, "drive_id", lambda path: "MADE-UP-1"):
                    self.desk()
                self.assertEqual(self.loose(), reasons)
        self.assertEqual(self.list()["loose"][0]["changed"], f"{NOW:%Y-%m-%dT%H:%M:%S}+08:00")

    def test_a_file_that_another_program_holds(self):
        self.put("export.xlsx", self.made[INCOME])
        with mock.patch.object(desk, "move_to_new_name", side_effect=windows_error(32)):
            self.desk()
        self.assertEqual((self.loose(), list(self.there())), ({"export.xlsx": "in_use"}, ["Upload here/export.xlsx"]))

    def test_an_error_nobody_planned_for(self):
        """I3: it is not moved, it is on the list, and the exit code says so."""
        self.put("export.xlsx", self.made[INCOME])
        self.put("statement.pdf", self.made[PDF])
        with mock.patch.object(ms, "read_shopee", side_effect=RuntimeError("2612FAKE000001 fake-buyer")):
            self.desk(expect=2)
        self.assertEqual(self.loose(), {"export.xlsx": "pc_problem"})
        self.assertIn(f"Shopee/{PDF}", self.there())
        self.assertNotIn("2612FAKE000001", self.said + self.hub.read_text(encoding="utf-8"))

    def test_one_file_that_this_pc_cannot_read_does_not_stop_the_others(self):
        self.put("bad.xlsx", self.made[BALANCE])
        self.put("good.xlsx", self.made[INCOME])
        real = desk._copy

        def copy(path, to):
            if path.name == "bad.xlsx":
                raise OSError("fake-buyer")
            return real(path, to)
        with mock.patch.object(desk, "_copy", copy):
            self.desk(expect=2)
        self.assertEqual(self.loose(), {"bad.xlsx": "pc_problem"})
        self.assertIn(f"Shopee/{INCOME}", self.there())

    def test_an_error_outside_the_files_is_no_reason_for_a_person_to_look(self):
        """Python's own exit code for it is 1, which means something else here, and its words can hold a word of a file."""
        with mock.patch.object(desk, "file_list", side_effect=RuntimeError("2612FAKE000001 fake-buyer")):
            self.desk(expect=2)
        self.assertEqual(self.said, "Stopped: something went wrong on this PC (RuntimeError)\n")

    def test_nothing_is_moved_when_the_log_cannot_be_written(self):
        self.put("export.xlsx", self.made[INCOME])
        (self.dir / "work" / "file_desk_log.csv").mkdir()
        self.desk(expect=2)
        self.assertEqual(self.there(), {"Upload here/export.xlsx": self.made[INCOME]})
        self.assertEqual(self.loose(), {"export.xlsx": "pc_problem"})

    def test_without_the_program_for_pdfs_a_statement_is_not_called_wrong(self):
        self.put("statement.pdf", self.made[PDF])
        self.no_tool = True
        self.desk(expect=2)
        self.assertIn("Stopped: the program pdftotext is not on this PC", self.said)
        self.assertEqual((list(self.there()), self.hub.exists()), (["Upload here/statement.pdf"], False))

    def test_a_folder_that_is_not_there_judges_nothing(self):
        self.put("export.xlsx", self.made[INCOME])
        self.desk("look")
        self.hub.write_text("the last good list", encoding="utf-8")
        for name in ("Upload here", "Shopee", "Lazada"):
            with self.subTest(name):
                (self.folder / name).rename(self.folder / "away")
                self.desk(expect=2)
                self.assertIn("Stopped", self.said)
                self.assertEqual(self.hub.read_text(encoding="utf-8"), "the last good list")
                (self.folder / "away").rename(self.folder / name)

    def test_one_run_at_a_time(self):
        self.put("export.xlsx", self.made[INCOME])
        with desk.RunLock(self.dir / "work"):
            self.desk(expect=2)
        self.assertEqual(list(self.there()), ["Upload here/export.xlsx"])

    def test_the_list_cannot_be_written(self):
        self.put("export.xlsx", self.made[INCOME])
        self.hub.parent.joinpath("marketplace_files.json").mkdir()
        self.desk(expect=2)
        self.assertIn(f"Shopee/{INCOME}", self.there())


class PartsTest(DeskCase):
    """A large file comes in parts. The desk joins them, checks the sha256 of the whole, files it, and then puts the parts away."""

    AWAY = "Joined parts/"

    def test_the_form_of_a_name(self):
        whole = "ab" * 32
        self.assertEqual(desk.part_name("Order details.csv", whole, SAVED, 3, 12), f"Order details.csv.{whole}.20270104-090000.3-of-12.xbpart")
        self.assertEqual(desk.part_name("x" * 90 + ".csv", whole, SAVED, 1, 1), f"{'x' * 40}.{whole}.20270104-090000.1-of-1.xbpart")

    def test_the_page_gives_the_same_names(self):
        """Two programs in two languages make this name, and the page also reads it, to send only the parts that are not there yet."""
        cases = [(name, sha(name.encode()), saved, n, of) for (name, saved), (n, of) in itertools.product(
            (("Order details.csv", SAVED), ("x" * 90 + ".csv", datetime(2026, 12, 31, 23, 59, 59)), ("\u6708\u7ed3\u5355 (1).pdf", datetime(1970, 1, 1, 8, 0)),
             ("a.b.xlsx", datetime(2027, 2, 28, 0, 0, 1))), ((1, 1), (3, 12)))]
        said = send("return x.cases.map((c) => { const name = M.partName(...c); return [name, M.partOf(name)]; });", cases=[[name, whole, clock(saved) * 1000, n, of] for name, whole, saved, n, of in cases])
        for case, (name, back) in zip(cases, said):
            self.assertEqual(name, desk.part_name(*case))
            self.assertEqual(back, {"name": case[0][:40], "sha": case[1], "saved": f"{case[2]:%Y%m%d-%H%M%S}", "n": case[3], "of": case[4]})
            self.assertEqual(desk._part_of(name), (case[0][:40], *case[1:]))
        emoji = "x" * 39 + "\U0001f600.csv"  # the 40th letter is two for the page: half of it is no letter
        self.assertEqual(send("return M.partName(x.name, 'ab'.repeat(32), 0, 1, 1);", name=emoji), desk.part_name(emoji, "ab" * 32, datetime(1970, 1, 1, 8, 0), 1, 1))
        no_part = ["Order details.csv", *(f"a.csv.{whole}.20270104-090000.{place}.xbpart" for whole, place in (("ab" * 32, "3-of-2"), ("ab" * 32, "0-of-2"), ("ab" * 32, "0-of-0"), ("AB" * 32, "1-of-2")))]
        self.assertEqual((send("return x.names.map(M.partOf);", names=no_part), [desk._part_of(name) for name in no_part]), ([None] * 5, [None] * 5))

    def test_the_guide_beside_the_button_names_all_five_files(self):
        """Also the ones that are in: where to click and which days are written for every kind, out of one table."""
        self.filed(REPORT)
        self.desk()
        got = js("return I.guide(I.read(x), '2027-01-04T10:01:00+08:00');", self.list())
        self.assertEqual((got["name"], sorted(f["kind"] for f in got["files"])), ("December 2026", sorted(kind.code for kind in kinds.FILES)))
        self.assertTrue(all(f["path"].strip() and f["choose"].strip() and f["address"] for f in got["files"]))

    def test_from_the_button_to_the_list(self):
        """The page's own code sends the bytes and the desk's own code files them. No name, form or sum is said twice here."""
        saved = datetime(2027, 1, 3, 21, 5, 7)
        got = send("""const f = new File([Buffer.from(x.data, "base64")], x.name, { lastModified: x.saved }), b = new File([Buffer.from(x.bad, "base64")], "tidied.csv", { lastModified: x.saved });
            await s.add([f, b]); return { sent: world.sent, sha: [await shaOf(f), await shaOf(b)] };""", name="Order details (3).csv", saved=clock(saved) * 1000,
                   data=base64.b64encode(self.made[REPORT]).decode(), bad=base64.b64encode(self.report(delimiter=",")).decode(), now="2027-01-04T09:30:00+08:00")
        for call in got["sent"]:
            self.put(call["title"], base64.b64decode(call["base64Content"]), datetime(2027, 1, 4, 9, 30))
        self.desk(expect=1)
        self.assertEqual((self.there()[f"Lazada/{REPORT}"], (self.folder / "Lazada" / REPORT).stat().st_mtime), (self.made[REPORT], clock(saved)))
        said = js("const l = I.read(x.list); return x.sha.map((s) => I.told(l, s, '2027-01-04T09:30:00+08:00', '2027-01-04T10:01:00+08:00'));", {"list": self.list(), "sha": got["sha"]})
        self.assertEqual(said[0], {"isIn": True, "tone": "info", "pill": "In, waits for Lazada's My Balance", "words": "It is the December 2026 file of: Lazada's income report."})
        self.assertEqual((said[1]["pill"], said[1]["words"][:42]), ("Not used", "This file was opened and saved again, so i"))

    def test_a_part_with_the_longest_name_can_be_opened(self):
        """Windows opens a path of 259 letters at most, and the folder on the PC has 107 of them. " (1)" and "Joined parts" need some too."""
        longest = desk.part_name("x" * 90, "ab" * 32, SAVED, 99, 99)
        self.assertLess(107 + 1 + len(longest) + len(" (99)"), 260)

    def test_the_time_that_the_file_was_saved_goes_along(self):
        """Row 257. It was downloaded on 3 January and sent on the 4th. Of two files of the same days the readers take the newest."""
        there = datetime(2027, 1, 3, 11, 22, 33)
        self.put_parts(self.made[REPORT], says=there)
        self.desk()
        self.assertEqual((self.folder / "Lazada" / REPORT).stat().st_mtime, clock(there))

    def test_an_old_file_that_is_sent_late_is_judged_by_its_own_time(self):
        """Row 257. It was saved before the month was over, so days are missing in it, whenever it comes. By the time of the parts it was filed."""
        self.put_parts(self.made[INCOME], name="early.xlsx", says=datetime(2026, 12, 31, 12, 0))
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"early.xlsx": "not_over"})

    def test_an_older_file_that_is_sent_later_does_not_count_as_newer(self):
        """Row 257. The filed one of 3 January has fewer lines than this one of the 2nd: it is older, and it would never count."""
        self.filed(REPORT, self.report(self.december()[:-2]), SAVED - timedelta(days=1))
        self.put_parts(self.made[REPORT], says=SAVED - timedelta(days=2))
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"import.csv": "is_older"})

    def test_a_clock_that_is_wrong_makes_no_file_from_the_future(self):
        self.put_parts(self.made[REPORT], says=datetime(2030, 1, 1))
        self.desk()
        self.assertEqual((self.folder / "Lazada" / REPORT).stat().st_mtime, clock(SAVED))

    def test_a_file_that_does_not_say_when_it_was_saved(self):
        """Some programs give none: then a browser says 1 January 1970."""
        self.put_parts(self.made[INCOME], name="no date.xlsx", says=datetime(1970, 1, 1, 8, 0))
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"no date.xlsx": "no_date"})
        self.assertIn("It does not say when it was saved", self.said)

    def test_the_wait_for_the_other_parts_counts_from_their_arrival(self):
        """Not from the time of the file, else every file of yesterday had parts missing at once."""
        self.put_parts(self.made[REPORT], leave_out=(2,), saved=NOW - timedelta(minutes=5), says=SAVED - timedelta(days=1))
        self.desk()
        self.assertEqual(self.loose(), {"import.csv": "parts_arriving"})

    def test_the_wait_for_the_other_parts_counts_from_the_newest_one(self):
        """Row 272. A slow connection: the first part came 40 minutes ago, the newest one now is here for 14 minutes, and then for 15."""
        paths = self.put_parts(self.made[REPORT], leave_out=(4,), saved=NOW - timedelta(minutes=40))
        for path, minutes in ((paths[1], 14), (paths[2], 20)):  # the newest is neither the first nor the last one
            os.utime(path, (clock(NOW - timedelta(minutes=minutes)),) * 2)
        self.desk()
        self.assertEqual(self.loose(), {"import.csv": "parts_arriving"})
        self.desk(expect=1, now=NOW + timedelta(minutes=1))
        self.assertEqual(self.loose(), {"import.csv": "parts_missing"})

    def test_two_people_send_the_same_file(self):
        """The parts of both make one file. It still had this content at the later time, so by that one it is judged and filed."""
        for says, leave_out in ((SAVED - timedelta(hours=1), (1,)), (SAVED - timedelta(hours=2), (2,))):
            self.put_parts(self.made[REPORT], says=says, leave_out=leave_out)
        self.desk()
        self.assertEqual((self.folder / "Lazada" / REPORT).stat().st_mtime, clock(SAVED - timedelta(hours=1)))
        self.assertEqual(list(self.upload.iterdir()), [])

    def test_a_clock_that_is_fast_does_not_hide_the_new_download(self):
        """The first download is refused. The second one says a time a little after its arrival: then it was saved by its arrival, not at the first time."""
        self.put_parts(self.made[INCOME], says=datetime(2026, 12, 31, 18, 0), saved=datetime(2027, 1, 3, 9, 0))
        self.put_parts(self.made[INCOME], says=SAVED + timedelta(minutes=3), saved=SAVED)
        self.desk()
        self.assertEqual((self.folder / "Shopee" / INCOME).stat().st_mtime, clock(SAVED))

    def test_a_damaged_part_does_not_spoil_the_new_download(self):
        """The same file once more, saved later: its own parts are taken before the old ones, whatever the names say first."""
        for first, then in (("a.csv", "b.csv"), ("b.csv", "a.csv")):
            with self.subTest(first):
                old = self.put_parts(self.made[REPORT], name=first, says=SAVED - timedelta(hours=2))
                old[1].write_bytes(b"damaged")
                self.desk(expect=1)
                self.assertEqual(set(self.loose().values()), {"checksum_wrong"})
                self.put_parts(self.made[REPORT], name=then, says=SAVED - timedelta(hours=1))
                self.desk()
                self.assertEqual((self.loose(), self.there()[f"Lazada/{REPORT}"], list(self.upload.iterdir())), ({}, self.made[REPORT], []))
                (self.folder / "Lazada" / REPORT).unlink()

    def test_parts_of_another_size_are_another_set(self):
        """Somebody sent the same file while the page still cut it in another way. The parts of the two ways do not fit together."""
        self.put_parts(self.made[REPORT], size=700)
        self.put_parts(self.made[REPORT], size=len(self.made[REPORT]) // 2 + 1, leave_out=(2,))
        self.desk(expect=1)
        self.assertEqual((self.loose(), self.there()[f"Lazada/{REPORT}"]), ({"import.csv": "parts_missing"}, self.made[REPORT]))
        self.desk()
        self.assertEqual((self.loose(), self.there()[f"Lazada/{REPORT}"], list(self.upload.iterdir())), ({}, self.made[REPORT], []))

    # --- the same content, saved again later
    def by_button(self, data, name, saved, now):
        """One press on the Hub's page, with the page's own code, for this upload folder. How many parts went."""
        got = send("""world.files = x.there.map((title, i) => ({ id: "F" + i, title })); await s.add([new File([Buffer.from(x.data, "base64")], x.name, { lastModified: x.saved })]); return world.sent;""",
                   there=[path.name for path in self.upload.iterdir()], data=base64.b64encode(data).decode(), name=name, saved=clock(saved) * 1000, now=f"{now.isoformat()}+08:00")
        for call in got:
            self.put(call["title"], base64.b64decode(call["base64Content"]), now)
        return len(got)

    def by_hand(self, data, name, saved, now):
        self.put(name, data, saved)
        return 1

    def test_the_same_content_downloaded_again_later_is_taken(self):
        """The person does what the page says: "Download it again". Nothing was added to the month since, so the new file has the same bytes."""
        first, again = datetime(2027, 1, 4, 9, 0), datetime(2027, 1, 5, 9, 0)
        reasons = {"not_over": datetime(2026, 12, 31, 18, 0), "no_date": datetime(1970, 1, 1, 8, 0), "is_older": datetime(2027, 1, 3, 9, 0)}
        ways = self.by_button, self.by_hand
        for proper, (reason, saved), before, after in itertools.product((INCOME, REPORT), reasons.items(), ways, ways):
            with self.subTest(proper, reason=reason, before=before.__name__, after=after.__name__):
                platform, ending = "Lazada" if proper == REPORT else "Shopee", Path(proper).suffix
                kind = platform.lower() + "_income"
                if reason == "is_older":
                    self.filed(proper, b"PK damaged", datetime(2027, 1, 3, 12, 0))
                self.assertEqual(before(self.made[proper], "export" + ending, saved, first), 1)
                self.desk(expect=1, now=first + timedelta(minutes=10))
                self.assertIn(kinds.Why[reason.upper()].value[1].split("{")[0].split(".")[0], json.dumps([self.row(kind), self.list()["loose"]]))
                self.assertEqual(self.row(kind)["sha256"], [])
                self.assertEqual(after(self.made[proper], "export (1)" + ending, again - timedelta(minutes=5), again), 1, "the new download goes, although its content is there")
                left = before == self.by_hand or reason == "is_older"  # a person's own first file and the damaged one stay, and the list says so. Parts go at the look after
                self.desk(expect=0 if before == after == self.by_button and not left else 1, now=again + timedelta(minutes=10))
                self.desk(expect=1 if left else 0, now=again + timedelta(minutes=25))
                new = [path for path in (self.folder / platform).iterdir() if path.read_bytes() == self.made[proper]]
                self.assertEqual([path.stat().st_mtime for path in new], [clock(again - timedelta(minutes=5))])
                self.assertEqual(self.row(kind)["sha256"], [sha(self.made[proper])], "the page calls it in")
                self.assertEqual([path.name for path in self.upload.iterdir()], ["export" + ending] if before == self.by_hand else [])
            for path in self.folder.rglob("*"):
                if path.is_file():
                    path.unlink()

    def test_parts_become_the_file(self):
        parts = {path.name: path.read_bytes() for path in self.put_parts(self.made[REPORT], name="Order details")}
        self.assertGreater(len(parts), 3)
        self.desk()
        self.assertEqual(self.there(), {f"Lazada/{REPORT}": self.made[REPORT], **{self.AWAY + name: data for name, data in parts.items()}})
        self.assertEqual((self.loose(), self.month()["lazada_income"]), ({}, "waits"))
        self.assertEqual((self.folder / "Lazada" / REPORT).stat().st_mtime, clock(SAVED))
        before = self.there()
        self.desk()
        self.assertEqual(self.there(), before)

    def test_a_dry_run_joins_nothing_in_the_shared_folder(self):
        self.put_parts(self.made[REPORT])
        before = self.everything()
        self.desk("look")
        self.assertEqual(self.everything(), before)
        self.assertIn(f"WOULD FILE  import.csv -> Lazada/{REPORT}", self.said)

    def test_parts_missing(self):
        paths = self.put_parts(self.made[REPORT], leave_out=(2,), saved=NOW - timedelta(minutes=5))
        have, of = len(paths), len(paths) + 1
        before = self.there()
        self.desk()
        self.assertEqual(self.loose(), {"import.csv": "parts_arriving"})
        self.desk(expect=1, now=NOW + timedelta(minutes=30))
        rows = self.list()["loose"]
        self.assertEqual(len(rows), have)  # one line for each file in the folder, because the page looks for each
        for row in rows:
            self.assertEqual((row["reason"], row["code"], row["parts"]), ("parts_missing", "unknown", {"have": have, "of": of, "sha256": sha(self.made[REPORT])}))
            self.assertEqual(row["words"], f"Only {have} of {of} parts have arrived. Import the same file again.")
        self.assertEqual(self.there(), before)

    def test_checksum_wrong(self):
        for name, change in (("changed", lambda data: data[:-1] + b"x"), ("cut", lambda data: data[:-1])):
            with self.subTest(name):
                paths = self.put_parts(self.made[REPORT])
                paths[1].write_bytes(change(paths[1].read_bytes()))
                before = self.there()
                self.desk(expect=1)
                self.assertEqual({(row["name"], row["reason"], row["code"]) for row in self.list()["loose"]}, {("import.csv", "checksum_wrong", "changed")})
                self.assertEqual(self.there(), before)

    def test_parts_left_over(self):
        """The file is in, and the parts are still here: all of them, or some after the PC stopped while putting them away."""
        for leave_out in ((), (1, 3)):
            with self.subTest(leave_out):
                self.filed(REPORT)
                self.put_parts(self.made[REPORT], leave_out=leave_out)
                self.desk("look")
                self.assertIn("The file is in. Its parts are put away at the next look", self.said)
                self.desk()
                self.assertEqual((self.loose(), [name for name in self.there() if name.endswith(".xbpart") and not name.startswith(self.AWAY)]), ({}, []))
                self.assertEqual(self.there()[f"Lazada/{REPORT}"], self.made[REPORT])

    def test_parts_that_cannot_be_put_away_yet(self):
        """The file is in, so this is no reason for a person to do anything."""
        self.put_parts(self.made[REPORT])
        real = desk.move_to_new_name

        def move(source, target):
            if source.suffix == ".xbpart":
                raise windows_error(32)
            real(source, target)
        with mock.patch.object(desk, "move_to_new_name", move):
            self.desk()
        self.assertEqual({(row["name"], row["reason"], row["code"]) for row in self.list()["loose"]}, {("import.csv", "parts_left_over", "have_it")})
        self.assertEqual(self.there()[f"Lazada/{REPORT}"], self.made[REPORT])
        self.desk()
        self.assertEqual(self.loose(), {})

    def test_the_pc_stops_at_every_step(self):
        """Before and after each move, and in the middle of writing the joined file. The end is always the same."""
        parts = len(self.put_parts(self.made[REPORT]))
        whole = {f"Lazada/{REPORT}": self.made[REPORT]}
        steps = [(n, after) for n in range(1 + parts) for after in (False, True)]
        for stop_at, after in steps:
            with self.subTest(stop_at=stop_at, after=after):
                for path in self.folder.rglob("*"):
                    if path.is_file():
                        path.unlink()
                self.put_parts(self.made[REPORT])
                real, count = desk.move_to_new_name, iter(range(99))

                def move(source, target):
                    now = next(count)
                    if now == stop_at and not after:
                        raise PcStops
                    real(source, target)
                    if now == stop_at:
                        raise PcStops
                with mock.patch.object(desk, "move_to_new_name", move), self.assertRaises(PcStops):
                    self.desk()
                self.desk()
                there = self.there()
                self.assertEqual({name: data for name, data in there.items() if not name.startswith(self.AWAY)}, whole)
                self.assertEqual(sum(name.startswith(self.AWAY) for name in there), parts)

    def test_a_joined_file_that_was_cut_short_is_written_again(self):
        """The PC stopped while the desk wrote it. It never lies in the upload folder, so nobody has to understand it."""
        self.put_parts(self.made[REPORT])
        half = self.folder / "Joined parts" / f"{sha(self.made[REPORT])}.tmp"
        half.parent.mkdir()
        half.write_bytes(self.made[REPORT][:100])
        self.desk()
        self.assertFalse(half.exists())
        self.assertEqual((self.there()[f"Lazada/{REPORT}"], self.loose()), (self.made[REPORT], {}))

    def test_a_joined_file_that_was_not_written_well_is_not_filed(self):
        """The shared folder can keep something else than what was written: only a file that reads back the same is moved."""
        self.put_parts(self.made[REPORT])
        real, joined = desk._sha, f"{sha(self.made[REPORT])}.tmp"
        with mock.patch.object(desk, "_sha", lambda path: "0" * 64 if path.name == joined else real(path)):
            self.desk(expect=2)
        self.assertEqual(self.loose(), {"import.csv": "pc_problem"})
        self.assertNotIn(f"Lazada/{REPORT}", self.there())
        self.desk()
        self.assertEqual(self.there()[f"Lazada/{REPORT}"], self.made[REPORT])

    def test_parts_of_a_file_that_does_not_fit_stay_with_its_reason(self):
        self.put_parts(self.report(delimiter=","), name="tidied.csv")
        self.put_parts(self.made[INCOME], name="early.xlsx", saved=datetime(2026, 12, 31, 12, 0))
        before = self.there()
        self.desk(expect=1)
        self.assertEqual((self.loose(), self.there()), ({"tidied.csv": "saved_again", "early.xlsx": "not_over"}, before))

    def test_the_parts_of_a_file_that_does_not_count_leave_after_a_week(self):
        """Row 264. Nobody has to look for them: their names have 64 letters and digits. Until then the page can say what was wrong."""
        parts = {path.name: path.read_bytes() for name, data in (("tidied.csv", self.report(delimiter=",")), ("holiday.csv", b"no;list")) for path in self.put_parts(data, name=name)}
        parts |= {path.name: path.read_bytes() for path in self.put_parts(self.made[REPORT], leave_out=(1,))}
        own = self.put("by hand.csv", b"no;list")
        almost, now = SAVED + timedelta(days=7, seconds=-1), SAVED + timedelta(days=7)
        self.desk(expect=1, now=almost)
        self.assertEqual(self.loose(), {"tidied.csv": "saved_again", "holiday.csv": "not_on_the_list", "import.csv": "parts_missing", "by hand.csv": "not_on_the_list"})
        words = {row["name"]: row["words"] for row in self.list()["loose"]}
        goes = "You need not delete it: it leaves this folder by itself after 7 days."
        self.assertEqual((words["holiday.csv"], words["by hand.csv"]), (f"Not a file from this list. {goes}", "Not a file from this list. Move it to where it belongs, or delete it."))
        self.assertTrue(words["tidied.csv"].endswith(f"Import the file just as it came. {goes}"), words)
        self.assertNotIn("delete", words["import.csv"])
        before = self.there()
        self.desk("look", expect=1, now=now)
        self.assertEqual(self.there(), before)
        self.assertIn("WOULD PUT AWAY  tidied.csv", self.said)
        self.desk(expect=1, now=now)
        self.assertEqual(self.there(), {"Upload here/by hand.csv": own.read_bytes(), **{self.AWAY + name: data for name, data in parts.items()}})
        self.assertEqual(self.loose(), {"by hand.csv": "not_on_the_list"}, "a person's own file stays")
        own.unlink()
        self.desk(now=now)

    def test_a_file_that_waits_for_the_owner_stays_also_in_parts(self):
        """Lazada's My Balance, which the desk does not know yet, must still be there when it does."""
        self.put_parts(self.report([["1", "2"]], header=["Transaction Date", "Amount"]), name="balance.csv")
        self.desk(expect=1, now=NOW + timedelta(days=60))
        self.assertEqual(self.loose(), {"balance.csv": "not_known_yet"})
        kept = {why for why in kinds.Why if "tell the owner" in why.value[1]}
        self.assertEqual(kept & kinds.NOT_KEPT, set())
        self.assertEqual(kinds.NOT_KEPT & (desk.NOTHING_TO_DO | desk.WRONG_ON_THE_PC), set())

    def test_parts_that_another_program_has_stay_with_their_reason(self):
        self.put_parts(self.report(delimiter=","), name="tidied.csv")
        with mock.patch.object(desk, "move_to_new_name", side_effect=windows_error(32)):
            self.desk(expect=1, now=NOW + timedelta(days=8))
        self.assertEqual(self.loose(), {"tidied.csv": "saved_again"})
        self.desk(now=NOW + timedelta(days=8))
        self.assertEqual((self.loose(), list(self.upload.iterdir())), ({}, []))

    def test_a_second_copy_of_a_part_and_the_same_file_sent_twice(self):
        first = self.put_parts(self.made[REPORT])[0]
        self.put(first.name.replace(".xbpart", " (1).xbpart"), first.read_bytes())
        self.put_parts(self.made[REPORT], size=900)
        self.desk()
        self.assertEqual([name for name in self.there() if not name.startswith(self.AWAY)], [f"Lazada/{REPORT}"])

    def test_more_than_a_file_may_have(self):
        self.put_parts(self.made[REPORT])
        with mock.patch.object(kinds, "MOST_BYTES", 1000):
            self.desk(expect=1)
        self.assertEqual(self.loose(), {"import.csv": "too_large"})

    def test_numbers_that_make_no_sense(self):
        whole = "ab" * 32
        names = [f"x.csv.{whole}.{number}.xbpart" for number in ("20270104-090000.0-of-2", "20270104-090000.3-of-2", "20270104-090000.1-of-0", "20271301-090000.1-of-2", "1-of-2")]
        for name in names:
            self.put(name, b"x")
        self.desk(expect=1)
        self.assertEqual(set(self.loose().values()), {"part_name"})
        self.assertEqual(len(self.loose()), len(names))


class ListTest(DeskCase):
    """marketplace_files.json: what is in, what is missing for which month, and what was refused and why."""

    less, second, third = FiledBeforeTest.less, FiledBeforeTest.second, INCOME.replace(".xlsx", " (2).xlsx")

    @property
    def made_weekly(self):
        return self.make(lambda: self.save_pdf(days=("2026-12-07", "2026-12-13")))[PDF]

    def all_filed(self):
        for name in (PDF, INCOME, BALANCE, REPORT):
            self.filed(name)

    def test_nothing_is_in(self):
        self.desk()
        self.assertEqual(self.list()["schema"], "xb.marketplace_files.v1")
        self.assertEqual(self.list()["looked_at"], "2027-01-04T10:00:00+08:00")
        self.assertEqual(self.list()["folder"], {"id": "FAKE", "name": "Upload here", "link": "https://drive.google.com/drive/folders/FAKE"})
        self.assertEqual([entry["month"] for entry in self.list()["months"]], ["2026-12", "2027-01"])
        self.assertEqual(set(self.month().values()), {"missing"})
        self.assertEqual(set(self.month("2027-01").values()), {"not_yet"})
        self.assertEqual([[row["choose"] for row in entry["files"]] for entry in self.list()["months"]], [
            ["1 to 31 Dec 2026", "25 Nov to 31 Dec 2026", "25 Nov to 31 Dec 2026", "1 to 31 Dec 2026", "25 Nov 2026 to 2 Jan 2027"],
            ["1 to 31 Jan 2027", "1 to 31 Jan 2027", "1 to 31 Jan 2027", "1 to 31 Jan 2027", "25 Dec 2026 to 2 Feb 2027"]])
        self.assertEqual(self.row("shopee_income"), {
            "kind": "shopee_income", "name": "Shopee's income file", "platform": "Shopee", "status": "missing", "words": "Missing", "why": "", "choose": "25 Nov to 31 Dec 2026",
            "address": "https://seller.shopee.sg", "path": "Finance > My Income > Released: the days, then Export",
            "waits": "Money Shopee took back after the payout, and Shopee's fees for each order", "file": "", "sha256": []})
        self.assertEqual(self.list()["takes"], {"endings": ["csv", "pdf", "xlsx"], "most_bytes": 25 * 1024 * 1024})
        self.assertEqual(self.row("shopee_income", "2027-01")["words"], "Not yet, from 3 Feb 2027")

    def test_not_missing_before_the_third(self):
        for day, status in ((2, "not_yet"), (3, "missing")):
            self.desk(now=datetime(2027, 1, day, 0, 1))
            self.assertEqual(set(self.month().values()), {status})

    def test_the_page_knows_a_file_that_is_in(self):
        """By its sha256, so that nobody sends it again. Only when all of it counts: else the person must be able to send it once more."""
        self.filed(INCOME, self.less(), SAVED - timedelta(days=2))
        self.desk()
        self.assertEqual(self.row("shopee_income")["sha256"], [sha(self.less())])
        full = self.filed(self.second, saved=SAVED - timedelta(days=1), data=self.made[INCOME])
        self.desk()
        self.assertEqual(self.row("shopee_income")["sha256"], sorted([sha(self.less()), sha(self.made[INCOME])]))  # all of the older one counts, in the newer
        self.filed(self.third, b"PK damaged")
        self.desk(expect=1)
        self.assertEqual(self.row("shopee_income")["sha256"], [])
        (self.folder / "Shopee" / self.third).unlink()
        with held(full):
            self.desk(expect=1)
        self.assertEqual((self.row("shopee_income")["status"], self.row("shopee_income")["sha256"]), ("not_checked", []))

    def test_a_file_that_a_damaged_one_of_other_days_hides_is_not_called_in(self):
        """Nothing of it counts, so the page must send a new download, and the desk says why that does not help. Its parts stay until then."""
        self.filed(INCOME)
        bad = self.filed("Income.released.sg.20261201_20261215.xlsx", b"PK damaged")
        self.put_parts(self.made[INCOME], size=10 ** 6, name="again.xlsx")
        for _ in range(2):
            self.desk(expect=1)
            self.assertEqual((self.row("shopee_income")["status"], self.row("shopee_income")["sha256"], self.loose()), ("cannot_read", [], {"again.xlsx": "hidden"}))
        bad.unlink()
        self.desk()
        self.assertEqual((self.row("shopee_income")["sha256"], self.loose(), list(self.upload.iterdir())), ([sha(self.made[INCOME])], {}, []))

    def test_a_damaged_file_of_november_does_not_hide_december(self):
        """Row 270. December's income file starts on 25 November, and it is for December alone. Its row says "In", so the page must know the file."""
        self.filed(INCOME)
        bad = self.filed("Income.released.sg.20261101_20261124.xlsx", b"PK damaged", SAVED - timedelta(days=30))
        self.put_parts(self.made[INCOME], size=10 ** 6, name="again.xlsx")
        self.put("by hand.xlsx", self.made[INCOME])
        self.desk(expect=1)
        self.assertEqual((self.row("shopee_income")["sha256"], self.loose()), ([sha(self.made[INCOME])], {"by hand.xlsx": "is_in"}))
        self.assertEqual([row["name"] for row in self.list()["not_readable"]], [bad.name], "the damaged one is still named")
        self.settings["first_month"] = "2026-11"
        self.desk(expect=1)
        self.assertEqual([self.row("shopee_income", month)["sha256"] for month in ("2026-11", "2026-12")], [[], [sha(self.made[INCOME])]], "of November nothing counts")

    def test_a_file_of_two_months_is_hidden_when_one_of_them_is(self):
        """One that starts before the 25th is for November too."""
        both = "Income.released.sg.20261115_20261231.xlsx"
        self.filed(both, self.make(lambda: self.save_shopee(days="20261115_20261231", period=("2026-11-15", "2026-12-31")))[both])
        self.put("again.xlsx", self.there()[f"Shopee/{both}"])
        for days in ("20261101_20261114", "20261216_20261231"):
            damaged = self.filed(f"Income.released.sg.{days}.xlsx", b"PK damaged", SAVED - timedelta(days=30))
            self.desk(expect=1)
            self.assertEqual(self.loose(), {"again.xlsx": "hidden"}, days)
            damaged.unlink()

    def test_a_file_that_is_in_stands_on_the_row_of_its_own_month_only(self):
        """Else the page tells the wrong month of a file that somebody imports again."""
        self.settings["first_month"] = "2026-11"
        november = self.make(lambda: self.save_pdf(days=("2026-11-01", "2026-11-30")))[PDF]
        self.filed("monthly_report_20261101.pdf", november)
        self.filed(PDF)
        self.desk()
        self.assertEqual([self.row("shopee_statement", month)["sha256"] for month in ("2026-11", "2026-12")], [[sha(november)], [sha(self.made[PDF])]])

    def test_a_file_under_the_name_of_other_days_is_not_called_in(self):
        """The readers do not take it for the days that are in it, so the page may not say that it is in."""
        self.filed(INCOME)
        self.filed("Income.released.sg.20261201_20261215.xlsx", self.less())
        self.desk()
        self.assertEqual(self.row("shopee_income")["sha256"], [sha(self.made[INCOME])])

    def test_left_out_on_purpose(self):
        self.settings["left_out"] = ["2026-12 lazada_balance"]
        self.desk()
        self.assertEqual((self.month()["lazada_balance"], self.month()["lazada_income"]), ("left_out", "missing"))

    def test_checked_only_when_every_check_that_uses_the_file_is_ok(self):
        """I5"""
        self.all_filed()
        self.desk()
        self.assertEqual(self.month(), {"shopee_statement": "checked", "shopee_income": "checked", "shopee_balance": "checked", "lazada_income": "waits", "lazada_balance": "missing"})
        self.assertIn("Lazada's My Balance", self.row("lazada_income")["words"])
        self.filed(month_tests.LAZADA_BALANCE)
        self.desk()
        self.assertEqual(set(self.month().values()), {"checked"})
        (self.folder / "Shopee" / PDF).unlink()
        self.desk()
        self.assertEqual({kind: self.month()[kind] for kind in ("shopee_statement", "shopee_income", "shopee_balance")},
                         {"shopee_statement": "missing", "shopee_income": "waits", "shopee_balance": "waits"})

    def test_does_not_add_up(self):
        self.all_filed()
        self.filed(PDF, self.make(lambda: self.save_pdf("S$300.01"))[PDF])
        self.desk()
        self.assertEqual((self.month()["shopee_statement"], self.month()["shopee_balance"]), ("does_not_add_up", "does_not_add_up"))
        self.settings["left_out"] = ["2026-12 shopee_statement"]  # it never hides a difference
        self.desk()
        self.assertEqual(self.month()["shopee_statement"], "does_not_add_up")

    def test_days_are_missing(self):
        self.all_filed()
        self.filed(REPORT, self.report(self.december()[:-10]))
        self.desk()
        row = self.row("lazada_income")
        self.assertEqual((row["status"], row["words"], row["file"]), ("days_missing", "Days missing: 27 to 31 Dec 2026", REPORT))

    def test_the_partner_of_a_file_with_missing_days_waits_for_it(self):
        self.all_filed()
        (self.folder / "Shopee" / INCOME).unlink()
        self.shopee = [row for row in self.shopee if str(row[base.SHOPEE_HEADER.index("Payout Completed Date")]) <= "2026-12-20"]
        made = self.make(lambda: self.save_shopee(days="20261125_20261220", period=("2026-11-25", "2026-12-20")))
        self.filed("Income.released.sg.20261125_20261220.xlsx", made["Income.released.sg.20261125_20261220.xlsx"])
        self.desk()
        self.assertEqual((self.row("shopee_income")["words"], self.row("shopee_balance")["words"]), ("Days missing: 21 to 31 Dec 2026", "In, waits for Shopee's income file"))

    def test_a_kind_of_line_nobody_knows(self):
        self.lines_out.append(("2026-12-22", "New Payout Kind", "Paid to fake-buyer", "", -500))
        self.made = self.make(self.save_all)
        self.all_filed()
        self.desk()
        self.assertEqual(self.month()["shopee_balance"], "new_line")
        self.assertNotIn("fake-buyer", self.hub.read_text(encoding="utf-8"))

    def test_a_filed_file_that_cannot_be_read_is_named(self):
        """Also one that somebody else put there: until now only the weekly job's own notes named it."""
        self.all_filed()
        self.filed(INCOME, b"PK damaged")
        self.filed(BALANCE, b"PK damaged")
        self.filed("Lazada_IncomeReport_Oct2026.csv", b"damaged")
        self.desk(expect=1)
        self.assertEqual(self.month()["shopee_income"], "cannot_read")
        self.assertEqual([(row["platform"], row["name"], row["reason"]) for row in self.list()["not_readable"]],
                         [("Shopee", INCOME, "not_readable"), ("Shopee", BALANCE, "not_readable"), ("Lazada", "Lazada_IncomeReport_Oct2026.csv", "new_form")])
        self.assertTrue(all(row["words"] for row in self.list()["not_readable"]))

    def test_filed_files_that_contradict_each_other_are_named(self):
        self.all_filed()
        self.shopee[-1][base.SHOPEE_HEADER.index("Product Price")] += 1
        self.shopee[-1][base.SHOPEE_HEADER.index("Total Released Amount (S$)")] += 1
        made = self.make(lambda: self.save_shopee(days="20261201_20261231", period=("2026-12-01", "2026-12-31")))
        self.filed("Income.released.sg.20261201_20261231.xlsx", made["Income.released.sg.20261201_20261231.xlsx"])
        self.desk(expect=1)
        self.assertEqual([(row["platform"], row["name"], row["reason"]) for row in self.list()["not_readable"]], [("Shopee", "", "contradicts")])

    def test_a_wrong_file_shows_on_the_row_of_its_month_until_the_right_one_is_in(self):
        self.put("weekly.pdf", self.made_weekly)
        self.desk(expect=1)
        row = self.row("shopee_statement")
        self.assertEqual((row["status"], row["file"], row["why"]), (
            "wrong_file", "weekly.pdf", "weekly.pdf: This is the statement of 7 December 2026 to 13 December 2026, not of a whole month."))
        self.assertEqual(self.loose(), {})  # each file is named once
        self.put("weekly 2.pdf", self.made_weekly)
        self.desk(expect=1)
        self.assertEqual((self.row("shopee_statement")["file"], self.loose()), ("weekly 2.pdf", {"weekly.pdf": "not_a_whole_month"}))
        self.put("statement.pdf", self.made[PDF])
        self.desk(expect=1)
        self.assertEqual((self.row("shopee_statement")["file"], self.loose()), (PDF, {"weekly.pdf": "not_a_whole_month", "weekly 2.pdf": "not_a_whole_month"}))

    def test_a_wrong_file_of_two_months_is_on_one_row_only(self):
        self.settings["first_month"] = "2026-11"
        rows = self.december()
        november = [*rows[0]]
        november[2] = "30 Nov 2026"
        self.put("both.csv", self.report([november, *rows]))
        self.desk(expect=1)
        self.assertEqual((self.month("2026-11")["lazada_income"], self.month()["lazada_income"], self.loose()), ("wrong_file", "missing", {}))

    def test_a_wrong_file_by_the_button_shows_on_its_own_row_too(self):
        """Row 264. It said "Missing", and the reason stood in another place."""
        parts = self.put_parts(self.made_weekly, name="weekly.pdf")
        self.assertGreater(len(parts), 1)
        self.with_ids(expect=1)
        row, words = self.row("shopee_statement"), "This is the statement of 7 December 2026 to 13 December 2026, not of a whole month. You need not delete it: it leaves this folder by itself after 7 days."
        whose = {"have": len(parts), "of": len(parts), "sha256": sha(self.made_weekly)}
        self.assertEqual((row["status"], row["file"], row["why"], row["id"], row["parts"]), ("wrong_file", "weekly.pdf", f"weekly.pdf: {words}", "", whose))
        self.assertEqual([(one["parts"], one["words"]) for one in self.list()["loose"]], [(whose, words)] * len(parts))
        look = "const v = (here) => { const m = I.model(I.read(x.list), {now: '2027-01-04T10:05:00+08:00', here, mine: x.mine}); return [m.folder.map((l) => l.words), m.rows.map((r) => r.words)]; };"
        here = self.on_drive(parts)
        got = js(look + "return [v(x.here), v(x.here.slice(1)), v([]), v(null)];", {"list": self.list(), "here": here, "mine": []})
        self.assertEqual(got[0], [[], [f"weekly.pdf: {words}"]], "once on the page, on its row")
        changed = "This file has changed since the server PC looked at it, so it is checked again. If this stays, tell the owner."
        gone, unread = "This file is not in the folder any more. It leaves the list at the next look.", "The upload folder has not been read yet, so keep this file."
        self.assertEqual(got[1:], [[[""], [changed]], [[gone], [gone]], [[unread], [unread]]])
        self.assertEqual(js(look + "return v(x.here);", {"list": self.list(), "here": here, "mine": [whose["sha256"]]}), [[], [f"weekly.pdf: {words}"]], "also when its line is beside the button")
        self.put_parts(self.made[PDF], name="right.pdf")
        self.with_ids(expect=1)
        self.assertEqual((self.row("shopee_statement")["file"], set(self.loose())), (PDF, {"weekly.pdf"}))

    def test_one_wrong_file_of_two_months_has_its_reason_on_both_rows(self):
        """Saved too early, so it counts for neither. The page took its line away with the first row, and the second one did not find it."""
        name, now = "Income.released.sg.20261201_20270131.xlsx", datetime(2027, 2, 4, 10, 0)
        data = self.make(lambda: self.save_shopee(days="20261201_20270131", period=("2026-12-01", "2027-01-31")))[name]
        parts = self.put_parts(data, name="two months.xlsx", saved=now - timedelta(hours=1), says=datetime(2027, 1, 20, 9, 0))
        self.with_ids(expect=1, now=now)
        self.assertEqual([self.month(month)["shopee_income"] for month in ("2026-12", "2027-01")], ["wrong_file"] * 2)
        got = js("const m = I.model(I.read(x.list), {now: '2027-02-04T10:05:00+08:00', here: x.here, mine: []}); return [m.folder, m.rows.map((r) => r.words)];", {"list": self.list(), "here": self.on_drive(parts)})
        self.assertEqual(got, [[], [self.row("shopee_income")["why"]] * 2])

    def on_drive(self, paths):
        """The files as Google Drive gives them to the page."""
        return [{"id": f"MADE-UP-{path.name}", "title": path.name, "createdTime": "2027-01-04T01:00:00.000Z", "mimeType": "",
                 "modifiedTime": datetime.fromtimestamp(path.stat().st_mtime + 0.4, timezone.utc).isoformat().replace("+00:00", "Z")} for path in paths]

    def test_an_early_report_of_lazada_that_was_saved_again_is_not_passed_over(self):
        """Row 271. Its bytes are those of an unchanged month, so nobody can tell. Before My Balance is in, the row says up to which day it goes."""
        early = [row for row in self.december() if row[2] < "30 Dec 2026"]  # a gap of several days is told as "Days missing"
        last = max(datetime.strptime(row[2], "%d %b %Y") for row in early)
        self.filed(REPORT, self.report(early))
        self.desk()
        row = self.row("lazada_income")
        self.assertEqual((row["status"], row["why"]), ("waits", f"Its last line is of {last.day} December 2026. If Lazada paid something after that day, export the whole month again."))
        rows = self.december()
        self.filed(REPORT.replace(".csv", " (1).csv"), self.report([*rows, [*rows[0][:2], "31 Dec 2026", *rows[0][3:]]]), SAVED + timedelta(minutes=5))
        self.desk()
        self.assertEqual((self.row("lazada_income")["status"], self.row("lazada_income")["why"]), ("waits", ""))
        for why in (kinds.Why.NOT_OVER, kinds.Why.NO_DATE, kinds.Why.IS_OLDER):
            self.assertRegex(why.value[1], "Export it again.*copy of the old export does not help")

    def test_a_file_that_came_too_early_does_not_ask_for_a_download_before_the_third(self):
        self.put("early.csv", self.made[REPORT], datetime(2026, 12, 31, 12, 0))
        self.desk(expect=1, now=datetime(2027, 1, 2, 9, 0))
        self.assertEqual((self.month()["lazada_income"], self.loose()), ("not_yet", {"early.csv": "not_over"}))

    # --- which file it is: Google Drive's id, for the page
    def with_ids(self, more=None, **options):
        """A look at files that have an id, as in the shared drive: each its own, or what `more` says."""
        with mock.patch.object(desk, "drive_id", lambda path: (more or {}).get(path.name, f"MADE-UP-{path.name}")):
            return self.desk(**options)

    def test_the_page_puts_each_reason_beside_its_file(self):
        self.put("weekly.pdf", self.made_weekly)
        self.put("holiday.jpg", b"\xff\xd8")
        (self.upload / "a folder").mkdir()
        self.put_parts(self.made[REPORT], leave_out=(1,))
        self.with_ids(expect=1)
        here = [{"id": f"MADE-UP-{path.name}", "title": path.name, "createdTime": "2027-01-04T01:00:00.000Z",
                 "modifiedTime": datetime.fromtimestamp(path.stat().st_mtime + (7200 if path.is_dir() else 0.4), timezone.utc).isoformat().replace("+00:00", "Z"),
                 "mimeType": "application/vnd.google-apps.folder" if path.is_dir() else ""} for path in self.upload.iterdir()]
        shown = js("const m = I.model(I.read(x.list), {now: '2027-01-04T10:05:00+08:00', here: x.here}); return [m.folder, m.rows.map((r) => r.words)];", {"list": self.list(), "here": here})
        parts = [path.name for path in self.upload.iterdir() if path.suffix == ".xbpart"]
        self.assertEqual({line["name"]: (line["pill"], line["words"]) for line in shown[0]}, {
            "holiday.jpg": ("Not used", "Not a file from this list. Move it to where it belongs, or delete it."), "a folder": ("Not used", "This is a folder. Put the files themselves here."),
            "import.csv": ("Parts missing", f"Only {len(parts)} of {len(parts) + 1} parts have arrived. Import the same file again.")})
        self.assertEqual((len(parts) > 3, len(shown[0])), (True, 3), "the parts of one file are one line")
        self.assertEqual(shown[1], ["weekly.pdf: This is the statement of 7 December 2026 to 13 December 2026, not of a whole month."])

    def test_the_id_and_the_time_of_a_file(self):
        self.put("holiday.jpg", b"\xff\xd8", datetime(2027, 1, 4, 9, 8, 7))
        self.with_ids(expect=1)
        row, = self.list()["loose"]
        self.assertEqual((row["id"], row["changed"]), ("MADE-UP-holiday.jpg", "2027-01-04T09:08:07+08:00"))
        self.assertNotIn("MADE-UP", self.said)
        self.with_ids({"holiday.jpg": ""}, expect=1)  # still being sent: never a guess, and no time either
        row, = self.list()["loose"]
        self.assertEqual((row["id"], row["changed"]), ("", ""))

    def test_an_id_that_does_not_tell_two_files_apart_is_none(self):
        """The page refuses a whole list that has one id twice."""
        for name in ("a.jpg", "b.jpg", "c.jpg"):
            self.put(name, b"\xff\xd8")
        self.with_ids({"a.jpg": "SAME", "b.jpg": "SAME"}, expect=1)
        self.assertEqual([row["id"] for row in self.list()["loose"]], ["", "", "MADE-UP-c.jpg"])

    def test_the_id_is_not_in_the_log(self):
        self.put("export.xlsx", self.made[INCOME])
        self.with_ids()
        self.assertNotIn("MADE-UP", self.said + (self.dir / "work" / "file_desk_log.csv").read_text(encoding="utf-8") + self.hub.read_text(encoding="utf-8"))

    def test_how_the_id_is_read(self):
        path = self.put("holiday.jpg", b"x")
        self.assertEqual(desk.drive_id(path), "")
        for text, found in (("MADE-UP-1\n", "MADE-UP-1"), ("local-12", ""), ("", "")):
            with open(f"{path}:user.drive.id", "w", encoding="ascii") as handle:  # the way Google Drive gives it on Windows
                handle.write(text)
            self.assertEqual(desk.drive_id(path), found)

    @unittest.skipUnless(os.name == "nt", "only Windows has a longest path")
    def test_the_id_of_a_file_with_a_name_too_long_for_windows(self):
        """By it the page puts the reason beside the file. A Windows with long paths switched on finds it at once, so the limit is imitated."""
        path = self.upload / ("x" * (262 - len(str(self.upload)) - 6) + ".xlsx")
        real = open

        def limited(name, *more, **options):
            if str(name).startswith(str(path)):
                raise FileNotFoundError(2, "made up", str(name))
            return real(name, *more, **options)
        try:
            with open(f"\\\\?\\{path}:user.drive.id", "w", encoding="ascii") as handle:
                handle.write("MADE-UP-LONG")
            with mock.patch.object(desk, "open", limited, create=True):
                self.assertEqual(desk.drive_id(path), "MADE-UP-LONG")
        finally:
            os.remove(f"\\\\?\\{path}")

    def test_no_personal_data(self):
        """I6: not in the list, not in the log, not on the screen."""
        self.lines_out[0] = (*self.lines_out[0][:2], "Income from Order #2611FAKE000001", *self.lines_out[0][3:])
        self.put("00001111 fake.csv", self.made[REPORT][:-40])
        self.put("0000 1111 order 584930211234567.pdf", self.made[PDF])
        self.put("jane.fake@example.com 2026-12-31.txt", b"private words")
        self.put("return_261207AB3CD9EF (1).txt", b"private words")
        self.filed(INCOME)
        self.put("export 20261231.xlsx", self.made[BALANCE])
        self.desk(expect=1)
        said = self.said + self.hub.read_text(encoding="utf-8") + (self.dir / "work" / "file_desk_log.csv").read_text(encoding="utf-8")
        self.assertNotRegex(said, r"FAKE0000|fake-buyer|00001111|0000 1111|584930211234567|261207AB3CD9EF|jane\.fake|private words|300\.00")
        self.assertEqual(set(self.loose()), {"... fake.csv", "... 2026-12-31.txt", "return_... (1).txt"})
        self.assertIn("export 20261231.xlsx", self.said)

    def test_a_name_in_chinese_letters_ends_no_run(self):
        """On a screen or in a file that cannot show them (row 247)."""
        self.put("\u6708\u7ed3\u5355.jpg", b"\xff\xd8\xff")
        (self.dir / "desk.json").write_text(json.dumps(self.settings), encoding="utf-8")
        narrow = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with mock.patch.object(sys, "stdout", narrow):
            code = desk.main(["run", "--settings", str(self.dir / "desk.json")], now=lambda: NOW, settle=lambda: None)
        self.assertEqual((code, self.loose()), (1, {"\u6708\u7ed3\u5355.jpg": "not_on_the_list"}))

    def test_the_list_is_written_in_place(self):
        """A rename would make a second file in Google Drive."""
        self.hub.write_text("x" * 100_000, encoding="utf-8")
        before = self.hub.stat().st_ino
        self.desk()
        self.assertEqual((self.hub.stat().st_ino, self.list()["schema"]), (before, "xb.marketplace_files.v1"))
        self.assertEqual([path.name for path in self.hub.parent.iterdir()], ["marketplace_files.json"])

    def test_i8_nothing_opens_an_address(self):
        source = "".join((REPO / "scripts" / name).read_text(encoding="utf-8") for name in ("marketplace_file_desk.py", "marketplace_file_kinds.py"))
        self.assertNotRegex(source, r"\b(urllib|requests|socket|webbrowser|http\.client|smtplib)\b")


class NotSureTest(DeskCase):
    """A filed file that cannot be read right now: nothing of its kind is filed or judged, and the list does not guess.

    Without this a shorter copy was filed as the newest one, and then counted instead of the full file.
    """

    less, second = FiledBeforeTest.less, FiledBeforeTest.second

    def put_less(self, kind):
        """The full file is in, and a newer copy with fewer lines comes. Returns (the full one, the name of the other)."""
        if kind == "shopee_income":
            self.put("less.xlsx", self.less(), NOW)
            return self.filed(INCOME), "less.xlsx"
        self.put("less.csv", self.report(self.december()[:-2]), NOW)  # its last days: three quiet days are normal, so no check would see it
        return self.filed(REPORT), "less.csv"

    def test_a_filed_file_that_another_program_holds(self):
        for kind in ("shopee_income", "lazada_income"):
            with self.subTest(kind):
                full, less = self.put_less(kind)
                before = self.there()
                for command in ("look", "run"):
                    with held(full):
                        self.desk(command, expect=1)
                    self.assertRegex(self.said, rf"STAYS +{less}: A file that is in could not be opened, or changed just now")
                self.assertEqual((self.there(), self.loose()), (before, {less: "not_sure"}))
                self.assertEqual([(row["name"], row["reason"]) for row in self.list()["not_readable"]], [(full.name, "in_use")])
                self.assertEqual((self.month()[kind], self.row(kind)["file"]), ("not_checked", full.name))
                self.desk(expect=1)  # it is free again
                self.assertEqual((self.there(), self.loose(), self.row(kind)["file"], self.list()["not_readable"]), (before, {less: "has_less"}, full.name, []))
                full.unlink()
                (self.upload / less).unlink()

    def test_a_filed_file_that_changes_or_goes_away_during_the_look(self):
        """At each moment: while the files are told, and right before the move."""
        def gone(path):
            path.unlink()

        def other(path):
            path.write_bytes(self.made[BALANCE])
        for change in (gone, other):
            for moment in ("tell", "compare"):
                with self.subTest(change=change.__name__, moment=moment):
                    damaged = self.filed(self.second, b"PK damaged", SAVED - timedelta(days=9))
                    self.filed(INCOME, saved=SAVED - timedelta(days=2))
                    self.put("a.xlsx", self.made[INCOME], NOW)
                    self.put("b.xlsx", self.less(), NOW)
                    owner = kinds if moment == "tell" else desk.Filed
                    real, done = getattr(owner, moment), []

                    def act(*args, **more):
                        if not done:
                            done.append(change(damaged))
                        return real(*args, **more)
                    with mock.patch.object(owner, moment, act):
                        self.desk(expect=1)
                    self.assertEqual(self.loose(), {"a.xlsx": "not_sure", "b.xlsx": "not_sure"})
                    self.assertEqual(self.there()[f"Shopee/{INCOME}"], self.made[INCOME])
                    damaged.unlink(missing_ok=True)
                    self.desk(expect=1)
                    self.assertEqual(self.loose(), {"a.xlsx": "is_in", "b.xlsx": "has_less"})

    def test_you_can_delete_it_is_never_said_when_the_one_that_was_in_is_gone(self):
        """The person would delete the last copy. The other one goes away after everything was judged."""
        full = self.filed(INCOME)
        self.put("again.xlsx", self.made[INCOME], NOW)
        real = desk.Filed.finish

        def finish(filed):
            full.unlink()
            real(filed)
        with mock.patch.object(desk.Filed, "finish", finish):
            self.desk()
        self.assertEqual((self.loose(), self.month()["shopee_income"]), ({"again.xlsx": "not_sure"}, "not_checked"))
        self.desk()
        self.assertEqual(self.there(), {f"Shopee/{INCOME}": self.made[INCOME]})

    def at_the_end(self, change):
        """What somebody does after everything was judged, right before the list is made."""
        real = desk.Filed.finish

        def finish(filed):
            change()
            real(filed)
        return mock.patch.object(desk.Filed, "finish", finish)

    def test_what_a_filed_file_says_is_worth_nothing_when_it_goes_away_at_the_end(self):
        """Row 263. "The one that is in has more" and "its parts are put away": both only as long as that one is there."""
        for reason, send in (("has_less", lambda: self.put("export.csv", self.report(self.december()[:-2]), NOW)), ("parts_left_over", lambda: self.put_parts(self.made[REPORT]))):
            with self.subTest(reason):
                full = self.filed(REPORT)
                send()
                stuck = mock.patch.object(desk, "move_to_new_name", side_effect=windows_error(32))
                with stuck:
                    self.desk(expect=0 if reason == "parts_left_over" else 1)
                self.assertEqual(set(self.loose().values()), {reason})
                with stuck, self.at_the_end(full.unlink):
                    self.desk()
                self.assertEqual(set(self.loose().values()), {"not_sure"})
                for path in self.upload.iterdir():
                    path.unlink()

    def test_the_same_size_and_another_time_is_another_file(self):
        """Row 263. A list with one amount changed has the same size. Nothing may be said of the file that was there before."""
        full = self.filed(REPORT)
        self.put("export.csv", self.made[REPORT], NOW)
        with self.at_the_end(lambda: self.filed(REPORT, saved=SAVED + timedelta(minutes=1))):
            self.desk()
        self.assertEqual((full.stat().st_size, self.loose()), (len(self.made[REPORT]), {"export.csv": "not_sure"}))

    def test_a_filed_file_that_cannot_be_asked_during_the_look_is_named(self):
        """Row 263. It could be read at the start. Somebody has to look into it, so it is on the list with its reason."""
        full, real, broken = self.filed(REPORT), desk._stat, []

        def stat(path):
            if path == full and broken:
                raise OSError(22, "made up")
            return real(path)
        with mock.patch.object(desk, "_stat", stat), self.at_the_end(lambda: broken.append(True)):
            self.desk(expect=2)
        self.assertEqual([(row["name"], row["reason"]) for row in self.list()["not_readable"]], [(REPORT, "pc_problem")])
        self.assertEqual(self.month()["lazada_income"], "not_checked")

    def test_parts_are_put_away_only_when_the_file_is_there_at_that_moment(self):
        """Row 263. It was in when the look began, and somebody took it away since. Its parts are all that is left of it."""
        full = self.filed(REPORT)
        self.put_parts(self.made[REPORT])
        real = desk.UploadFolder

        def folder(*args):
            full.unlink()
            return real(*args)
        before = [path.name for path in self.upload.iterdir()]
        with mock.patch.object(desk, "UploadFolder", folder):
            self.desk()
        self.assertEqual((set(self.loose().values()), [path.name for path in self.upload.iterdir()]), ({"not_sure"}, before))
        self.desk()
        self.assertEqual(self.there()[f"Lazada/{REPORT}"], self.made[REPORT])

    def test_a_file_that_a_person_puts_there_by_hand_during_the_look(self):
        """The full one, saved straight into the folder. The shorter one from the upload folder must not be filed beside it."""
        self.put("less.xlsx", self.less(), NOW)
        real = kinds.tell

        def tell(*args, **more):
            self.filed(INCOME)
            return real(*args, **more)
        with mock.patch.object(kinds, "tell", tell):
            self.desk()
        self.assertEqual((self.loose(), self.month()["shopee_income"]), ({"less.xlsx": "not_sure"}, "not_checked"))
        self.assertEqual(self.there()[f"Shopee/{INCOME}"], self.made[INCOME])

    def test_an_error_that_does_not_prove_a_damaged_file(self):
        """The PC is too busy for the program that reads PDFs, or something nobody planned for. Another statement must not go beside it."""
        full, other = self.filed(PDF), self.make(lambda: self.save_pdf("S$301.00"))[PDF]
        self.put("order details.csv", self.made[REPORT])
        for error in (ms.NotTried("made up"), RuntimeError("2612FAKE000001")):
            with self.subTest(type(error).__name__):
                self.put("again.pdf", other, NOW)
                real = kinds.STATEMENT.look.read
                with mock.patch.object(kinds.ShopeeStatementPdf, "read", lambda look, path: real(path) if path.name.startswith("file.") else self.fail_with(error)):
                    self.desk(expect=2)
                self.assertEqual((self.loose(), self.month()["shopee_statement"]), ({"again.pdf": "not_sure"}, "not_checked"))
                self.assertEqual([(row["name"], row["reason"]) for row in self.list()["not_readable"]], [(full.name, "pc_problem")])
                self.assertIn(f"Lazada/{REPORT}", self.there())
        with mock.patch.object(ms, "_pdf_text", side_effect=ms.NotTried("made up")):  # of every PDF, also in the upload folder
            self.desk(expect=2)
        self.assertEqual((self.loose(), self.month()["shopee_statement"]), ({"again.pdf": "pc_problem"}, "not_checked"))
        real_read, done = ms.read_shopee_statement, []

        def read(path):
            done.append(path)
            return real_read(path) if len(done) < 3 else self.fail_with(ms.NotTried("made up"))  # only when the month is checked
        with mock.patch.object(ms, "read_shopee_statement", read):
            self.desk(expect=1)
        self.assertEqual((self.loose(), self.month()["shopee_statement"]), ({"again.pdf": "other_total"}, "not_checked"))

    def fail_with(self, error):
        raise error

    def test_when_the_program_for_pdfs_was_not_tried_and_when_it_refuses(self):
        for error, expect in ((OSError("made up"), ms.NotTried), (subprocess.TimeoutExpired("pdftotext", 60), ms.NotTried), (subprocess.CalledProcessError(1, "pdftotext"), ms.StatementError)):
            with mock.patch.object(ms.subprocess, "run", side_effect=error), self.assertRaises(ms.StatementError) as caught:
                REAL_PDF_TEXT(self.dir / "x.pdf")
            self.assertIs(type(caught.exception), expect)

    def test_a_right_file_of_another_month_is_not_called_wrong(self):
        """November's report is held, and December's comes. It waits, but nothing is wrong with it, so its row does not say so."""
        self.settings["first_month"] = "2026-11"
        row = [*self.december()[0]]
        row[2] = "30 Nov 2026"
        full = self.filed("Lazada_IncomeReport_Nov2026.csv", self.report([row]))
        self.put("order details.csv", self.made[REPORT])
        with held(full):
            self.desk(expect=1)
        self.assertEqual((self.loose(), self.month("2026-11")["lazada_income"], self.month()["lazada_income"]), ({"order details.csv": "not_sure"}, "not_checked", "missing"))
        self.desk()
        self.assertIn(f"Lazada/{REPORT}", self.there())

    def test_other_kinds_go_on(self):
        full, less = self.put_less("shopee_income")
        self.put("order details.csv", self.made[REPORT])
        self.put("again.xlsx", self.made[INCOME], NOW)
        with held(full):
            self.desk(expect=1)
        self.assertEqual((self.loose(), self.month()["lazada_income"]), ({less: "not_sure", "again.xlsx": "not_sure"}, "waits"))
        self.assertIn(f"Lazada/{REPORT}", self.there())

    def test_an_older_file_does_not_stand_in_for_the_one_that_is_held(self):
        """Else the check of the month would say "Does not add up" of files that are right."""
        self.filed(INCOME, self.less(), SAVED - timedelta(days=2))
        full = self.filed(self.second, self.made[INCOME])
        self.filed(BALANCE)
        self.filed(PDF)
        with held(full):
            self.desk(expect=1)
        self.assertEqual((self.month()["shopee_income"], self.month()["shopee_balance"], self.month()["shopee_statement"]), ("not_checked", "waits", "checked"))
        self.assertEqual(self.row("shopee_income")["file"], f"{self.second} and {INCOME}")

    def test_parts_that_are_left_while_the_file_is_held(self):
        """Most parts are put away already, so without the filed file it looks as if they never came."""
        self.put_parts(self.made[REPORT], leave_out=(1, 2))
        full = self.filed(REPORT)
        with held(full):
            self.desk(expect=1)
        self.assertEqual({(row["name"], row["reason"]) for row in self.list()["loose"]}, {("import.csv", "not_sure")})
        self.desk()
        self.assertEqual((self.loose(), list(self.upload.iterdir())), ({}, []))

    def test_a_shared_folder_that_goes_away_before_the_list_is_made(self):
        """Files that are in would be called missing, and somebody would download them again."""
        self.filed(REPORT)
        self.desk()
        before = self.hub.read_bytes()
        real = desk.month_files.MonthFolder._files

        def files(folder, platform):
            if platform == "Lazada":
                raise ms.StatementError("the folder Lazada cannot be opened")
            return real(folder, platform)
        with mock.patch.object(desk.month_files.MonthFolder, "_files", files):
            self.desk(expect=2)
        self.assertEqual((self.said, self.hub.read_bytes()), ("Stopped: the folder Lazada cannot be opened\n", before))

        def finish(filed):
            (self.folder / "Lazada").rename(self.folder / "away")
            finish_really(filed)
        finish_really = desk.Filed.finish
        with mock.patch.object(desk.Filed, "finish", finish):
            self.desk(expect=2)
        self.assertEqual((self.said, self.hub.read_bytes()), ("Stopped: the folder Lazada is not there or cannot be opened\n", before))

    def test_a_file_that_is_taken_while_it_is_told_is_not_called_damaged(self):
        """What it is, is told from a copy, so a virus scan in between changes nothing."""
        path = self.put("export.xlsx", self.made[INCOME])
        real = kinds.tell

        def tell(*args, **more):
            with held(path):
                return real(*args, **more)
        with mock.patch.object(kinds, "tell", tell):
            self.desk()
        self.assertEqual(self.there(), {f"Shopee/{INCOME}": self.made[INCOME]})


class DoesNotCountTest(DeskCase):
    """The content is in the folder, but in a file that no reader uses. Then the person does not have it yet, and must get out of it."""

    less, second = FiledBeforeTest.less, FiledBeforeTest.second
    third = INCOME.replace(".xlsx", " (2).xlsx")

    def test_a_damaged_or_shorter_newer_copy_hides_the_right_one(self):
        """The page says "Download it again". The new download must then be filed, and counts."""
        for name, newer in (("damaged", b"PK damaged"), ("shorter", self.less())):
            with self.subTest(name):
                for own in (PDF, BALANCE):
                    self.filed(own)
                self.filed(INCOME, saved=SAVED - timedelta(days=2))
                self.filed(self.second, newer, SAVED - timedelta(days=1))
                self.desk(expect=1 if name == "damaged" else 0)
                self.assertNotEqual(self.month()["shopee_income"], "checked")
                self.put("export.xlsx", self.made[INCOME])
                self.desk(expect=1 if name == "damaged" else 0)
                self.assertEqual((self.loose(), self.month()["shopee_income"], self.row("shopee_income")["file"]), ({}, "checked", self.third))
                (self.folder / "Shopee" / self.third).unlink()

    def test_what_is_shorter_than_a_file_that_does_not_count_is_not_filed(self):
        """The full one is hidden by a damaged one. A shorter copy would count from now on, and nobody would be told."""
        self.filed(INCOME, saved=SAVED - timedelta(days=2))
        self.filed(self.second, b"PK damaged", SAVED - timedelta(days=1))
        self.put("less.xlsx", self.less())
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"less.xlsx": "has_other"})  # it says: download it again with all days
        self.filed(self.second, self.less(), SAVED - timedelta(days=1))
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"less.xlsx": "has_other"})

    def test_the_right_file_under_the_name_of_another_month(self):
        """Somebody filed December by hand as November."""
        self.filed("Lazada_IncomeReport_Nov2026.csv", self.made[REPORT], SAVED - timedelta(days=1))
        for command in ("look", "run"):
            self.put("export.csv", self.made[REPORT])
            self.assertRegex(self.desk(command), rf"FILED?  +export.csv -> Lazada/{REPORT}")
        self.assertEqual((self.loose(), self.row("lazada_income")["file"]), ({}, REPORT))

    def test_another_month_under_the_name_of_this_one(self):
        """The other way round: it has lines that the right file lacks, but they are of November."""
        row = [*self.december()[0]]
        row[2] = "30 Nov 2026"
        self.filed(REPORT, self.report([row]), SAVED - timedelta(days=1))
        self.put("export.csv", self.made[REPORT])
        self.desk()
        self.assertEqual((self.loose(), self.row("lazada_income")["file"]), ({}, REPORT.replace(".csv", " (1).csv")))

    def test_a_statement_under_the_name_of_another_month(self):
        self.filed("monthly_report_20261101.pdf", self.made[PDF], SAVED - timedelta(days=1))
        self.put("statement.pdf", self.made[PDF])
        self.desk()
        self.assertIn(f"Shopee/{PDF}", self.there())

    def test_a_damaged_file_of_other_days_hides_the_whole_month(self):
        """The readers take all files of a month together, so a new download cannot help, and "you have it" would be no answer."""
        self.filed(INCOME)
        bad = self.filed("Income.released.sg.20261201_20261215.xlsx", b"PK damaged")
        self.put("again.xlsx", self.made[INCOME], NOW)
        self.desk(expect=1)
        self.assertEqual((self.loose(), self.month()["shopee_income"]), ({"again.xlsx": "hidden"}, "cannot_read"))
        self.assertEqual([row["name"] for row in self.list()["not_readable"]], [bad.name])
        os.rename(bad, self.folder / "Shopee" / "Income.released.sg.20260901_20260915.xlsx")  # of another month it hides nothing of December
        self.desk(expect=1)
        self.assertEqual((self.loose(), self.month()["shopee_income"]), ({"again.xlsx": "is_in"}, "waits"))

    def test_a_list_with_a_hole_for_other_days_hides_the_whole_month(self):
        """Row 263. The same for the balance list, which is read in another way."""
        self.filed(BALANCE)
        rows = [row for row in EveryStateTest.sheet_of(self.made[BALANCE]) if row[3:4] != ["2612FAKE000002"]]
        self.filed("my_balance_transaction_report.shopee.20261201_20261231.xlsx", self.book({ms.BALANCE_SHEET: rows}))
        self.put("again.xlsx", self.made[BALANCE], NOW)
        self.desk(expect=1)
        self.assertEqual((self.loose(), self.month()["shopee_balance"]), ({"again.xlsx": "hidden"}, "does_not_add_up"))

    def test_two_filed_files_that_contradict_each_other_hide_the_month(self):
        self.filed(INCOME)
        self.shopee[-1][base.SHOPEE_HEADER.index("Product Price")] += 1
        self.shopee[-1][base.SHOPEE_HEADER.index("Total Released Amount (S$)")] += 1
        other = "Income.released.sg.20261201_20261231.xlsx"
        self.filed(other, self.make(lambda: self.save_shopee(days="20261201_20261231", period=("2026-12-01", "2026-12-31")))[other])
        self.put("again.xlsx", self.made[INCOME], NOW)
        self.desk(expect=1)
        self.assertEqual((self.loose(), self.month()["shopee_income"]), ({"again.xlsx": "hidden"}, "cannot_read"))

    def test_parts_of_a_file_that_lies_there_under_a_name_that_nobody_reads(self):
        """The parts were put away, nothing was filed, and no line said why."""
        for name in ("export (4).csv", "Income export.csv", "Lazada_IncomeReport_Nov2026.csv"):
            with self.subTest(name):
                own = self.put(name, self.made[REPORT], SAVED - timedelta(days=1), self.folder / "Lazada")
                self.put_parts(self.made[REPORT])
                self.desk()
                self.assertEqual((self.loose(), self.month()["lazada_income"], self.there()[f"Lazada/{REPORT}"]), ({}, "waits", self.made[REPORT]))
                self.assertEqual(list(self.upload.iterdir()), [])
                own.unlink()
                (self.folder / "Lazada" / REPORT).unlink()

    def test_parts_whose_file_is_hidden_by_a_damaged_one(self):
        self.filed(REPORT, saved=SAVED - timedelta(days=2))
        self.filed(REPORT.replace(".csv", " (1).csv"), b"damaged", SAVED - timedelta(days=1))
        self.put_parts(self.made[REPORT])
        self.desk(expect=1)
        self.assertEqual((self.loose(), self.row("lazada_income")["file"]), ({}, REPORT.replace(".csv", " (2).csv")))

    def test_parts_left_over_from_a_file_that_a_fuller_one_followed(self):
        """All that is in it counts, in the fuller one. So the rest of its parts is put away, and nobody is asked to import it again."""
        old = self.report(self.december()[:-2])
        self.filed(REPORT, old, SAVED - timedelta(days=2))
        self.filed(REPORT.replace(".csv", " (1).csv"), self.made[REPORT], SAVED - timedelta(days=1))
        self.put_parts(old, leave_out=(1,))
        self.desk()
        self.assertEqual((self.loose(), list(self.upload.iterdir())), ({}, []))


class PcTest(DeskCase):
    """Errors of the PC: what gets better by itself is said so, and nothing else is."""

    def test_no_right_on_a_folder_is_not_called_in_use(self):
        self.put("export.xlsx", self.made[INCOME])
        self.put_parts(self.made[REPORT])
        with mock.patch.object(desk, "move_to_new_name", side_effect=windows_error(5)):
            for command in ("look", "run"):
                self.desk(command, expect=2 if command == "run" else 0)
        self.assertEqual({(row["name"], row["reason"], row["code"]) for row in self.list()["loose"]},
                         {("export.xlsx", "no_right", "cannot_tell"), ("import.csv", "no_right", "cannot_tell")})
        self.assertIn("Upload here/export.xlsx", self.there())

    @unittest.skipUnless(os.name == "nt", "only Windows has a longest path")
    def test_a_name_too_long_for_windows_is_named(self):
        """Row 259. The folder lists the file, and Windows does not find it. It lay there without a word.

        A Windows with long paths switched on (GitHub's) finds it, so there the limit is imitated; where it is real, it is tried as it is too."""
        plain = self.upload / ("x" * (262 - len(str(self.upload)) - 6) + ".xlsx")
        place, find, there = f"\\\\?\\{plain}", Path.stat, Path.exists

        def stat(path, **more):
            if path == plain:
                raise FileNotFoundError(2, "made up", str(path))
            return find(path, **more)
        with open(place, "wb") as handle:
            handle.write(self.made[INCOME])
        self.put("order details.csv", self.made[REPORT])
        try:
            if not plain.exists():
                self.assertIn("its name is too long", self.desk("look", expect=1))
            with mock.patch.object(Path, "stat", stat), mock.patch.object(Path, "exists", lambda path, **more: path != plain and there(path, **more)):
                self.desk(expect=1)
            self.assertEqual(list(self.loose().values()), ["long_name"])
            self.assertIn(f"Lazada/{REPORT}", self.there())
        finally:
            os.remove(place)
        self.desk()
        self.assertEqual(self.loose(), {})

    def test_a_file_that_goes_away_during_the_look_has_no_long_name(self):
        """The folder still lists it, and then it is not there. Only one that Windows never finds is said, and it is no question of its name."""
        real = desk._stat
        for finds, said in ((1, {}), (0, {"export.xlsx": "pc_problem"})):
            asked = []

            def stat(path):
                if path.name == "export.xlsx":
                    asked.append(path)
                    if len(asked) > finds:
                        raise FileNotFoundError(2, "made up", str(path))
                return real(path)
            self.put("export.xlsx", self.made[INCOME])
            with mock.patch.object(desk, "_stat", stat):
                self.desk(expect=2 if said else 0)
            self.assertEqual((self.loose(), len(asked) >= 2), (said, True))

    def test_a_file_with_the_name_of_the_folder_for_the_parts(self):
        """Row 260. No look gets past it, so "the next look tries again" would be told for ever."""
        self.put("Joined parts", b"x", folder=self.folder)
        self.put_parts(self.made[REPORT])
        for _ in range(2):
            self.desk(expect=2)
            self.assertEqual(self.loose(), {"import.csv": "pc_problem"})
        (self.folder / "Joined parts").unlink()
        self.desk()
        self.assertEqual((self.loose(), self.there()[f"Lazada/{REPORT}"]), ({}, self.made[REPORT]))

    def test_a_name_that_is_taken_at_the_last_moment_is_not_sure(self):
        self.put("export.xlsx", self.made[INCOME])
        real = desk.move_to_new_name

        def move(source, target):
            target.write_bytes(self.made[INCOME])
            real(source, target)
        with mock.patch.object(desk, "move_to_new_name", move):
            self.desk()
        self.assertEqual(self.loose(), {"export.xlsx": "not_sure"})

    def test_a_file_without_a_date_stops_no_other(self):
        """Row 262. Windows gives 1 January 1601 for one that has none, and Python has no word for that day. The whole look ended."""
        odd = self.put("odd.xlsx", self.made[BALANCE])
        filed = self.filed(PDF)
        for path in (odd, filed):
            os.utime(path, (-11644473600.0 + 86400,) * 2)
        self.put("export.xlsx", self.made[INCOME])
        self.desk(expect=1)
        self.assertEqual((self.loose(), self.month()["shopee_income"], self.row("shopee_statement")["file"]), ({}, "waits", PDF))
        self.assertEqual((self.month()["shopee_balance"], self.row("shopee_balance")["why"][:46]), ("wrong_file", "odd.xlsx: It does not say when it was saved, s"))

    def test_a_time_that_no_calendar_has_stops_no_other(self):
        """Row 262. A broken clock can write a year after 9999, and Python has no word for it."""
        real = desk._stat

        def stat(path):
            found = real(path)
            return os.stat_result((*found[:7], 0, 4 * 10 ** 11, 0)) if path.name == "odd.xlsx" else found
        self.put("odd.xlsx", self.made[BALANCE])
        self.put("export.xlsx", self.made[INCOME])
        with mock.patch.object(desk, "_stat", stat):
            self.desk(expect=1)
        self.assertEqual((self.month()["shopee_income"], self.month()["shopee_balance"], self.row("shopee_balance")["why"][:46]), ("waits", "wrong_file", "odd.xlsx: It does not say when it was saved, s"))

    def test_no_right_to_open_a_filed_file(self):
        full = self.filed(INCOME)
        self.put("again.xlsx", self.made[INCOME], NOW)
        with cannot_open(full, 5):
            self.desk(expect=2)
        self.assertEqual((self.loose(), [(row["name"], row["reason"]) for row in self.list()["not_readable"]]), ({"again.xlsx": "not_sure"}, [(INCOME, "no_right")]))

    def test_parts_that_can_never_be_put_away_are_told(self):
        self.put_parts(self.made[REPORT])
        real = desk.move_to_new_name

        def move(source, target):
            if source.suffix == ".xbpart":
                raise windows_error(5)
            real(source, target)
        with mock.patch.object(desk, "move_to_new_name", move):
            self.desk(expect=2)
        self.assertEqual({row["reason"] for row in self.list()["loose"]}, {"no_right"})
        self.assertIn(f"Lazada/{REPORT}", self.there())

    @unittest.skipUnless(os.name == "nt", "the numbers of Windows' own errors")
    def test_what_windows_says_of_a_real_file(self):
        path = self.put("export.xlsx", b"x")
        with held(path), self.assertRaises(PermissionError) as caught:
            path.read_bytes()
        with held(path):
            self.assertIs(desk.why_of(caught.exception), kinds.Why.IN_USE)
        self.assertIs(desk.why_of(caught.exception), kinds.Why.IN_USE)  # it is free again by now
        with self.assertRaises(PermissionError) as caught:
            self.upload.read_bytes()  # Windows refuses to open a folder as a file: "access is denied", and nobody holds it
        self.assertIs(desk.why_of(caught.exception), kinds.Why.NO_RIGHT)
        self.assertIs(desk.why_of(OSError(22, "made up")), kinds.Why.PC_PROBLEM)

    def test_one_entry_whose_size_cannot_be_asked_stops_nothing(self):
        for folder in (self.upload, self.folder / "Shopee"):
            with self.subTest(folder.name):
                bad = self.put(BALANCE, self.made[BALANCE], folder=folder)
                self.put("export.xlsx", self.made[INCOME])
                real = Path.stat

                def stat(path, **more):
                    if path == bad:
                        raise OSError(22, "made up")
                    return real(path, **more)
                with mock.patch.object(Path, "stat", stat):
                    self.desk(expect=2)
                listed = self.list()["loose"] if folder == self.upload else self.list()["not_readable"]
                self.assertEqual([(row["name"], row["reason"]) for row in listed], [(BALANCE, "pc_problem")])
                self.assertIn(f"Shopee/{INCOME}", self.there())
                bad.unlink()
                (self.folder / "Shopee" / INCOME).unlink()

    def test_a_workbook_with_damaged_bytes_stops_nothing(self):
        """Not cut short, but changed in the middle: the program that unpacks it gives an error of its own for that."""
        packed = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.made[INCOME])) as old, zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as new:
            for part in old.infolist():
                new.writestr(part.filename, old.read(part))
            sheets = [part for part in new.infolist() if part.filename.startswith("xl/worksheets/")]
        data = bytearray(packed.getvalue())
        for sheet in sheets:
            at = sheet.header_offset + 30 + len(sheet.filename)
            data[at:at + 8] = b"\xff" * 8
        with zipfile.ZipFile(io.BytesIO(bytes(data))) as broken, self.assertRaises(zlib.error):
            broken.read(sheets[0].filename)
        self.filed(INCOME, bytes(data), SAVED - timedelta(days=1))
        self.put("broken.xlsx", bytes(data))
        self.desk(expect=1)
        self.assertEqual((self.loose(), self.month()["shopee_income"]), ({"broken.xlsx": "cut_off"}, "cannot_read"))
        self.put("export.xlsx", self.made[INCOME])
        self.desk(expect=1)
        self.assertEqual(self.month()["shopee_income"], "waits")

    def test_no_copy_stays_on_the_pc(self):
        """They have user names of buyers. A run that is ended by force cannot clean up, so the next one does."""
        self.put("export.xlsx", self.made[INCOME])
        temp = self.dir / "temp"
        self.desk("look")
        self.desk()
        home, = temp.iterdir()
        self.assertEqual(list(home.iterdir()), [])
        old, fresh = clock(NOW) - 10**8, time.time()
        for name, at in (("run-ended", fresh), ("look-ended", old), ("look-going-on", fresh)):
            (home / name).mkdir()
            (home / name / "file.xlsx").write_bytes(self.made[INCOME])
            os.utime(home / name, (at, at))
        self.desk("look")
        self.assertEqual({path.name for path in home.iterdir()}, {"run-ended", "look-going-on"})  # a run can be going on, and only a run can tell
        self.desk()
        self.assertEqual([path.name for path in home.iterdir()], ["look-going-on"])
        self.assertEqual(list(temp.iterdir()), [home])


class NewKindTest(DeskCase):
    """Lazada's My Balance: refused until its row in the table gets a `look`, and that one entry is all it takes."""

    def test_not_known_yet_and_then_one_entry(self):
        self.put("transactions.xlsx", self.made[month_tests.LAZADA_BALANCE])
        self.desk(expect=1)
        self.assertEqual(self.loose(), {"transactions.xlsx": "not_known_yet"})
        self.assertIn("Lazada's My Balance", self.list()["loose"][0]["words"])
        self.assertEqual(self.month()["lazada_balance"], "missing")  # nobody can tell which month it is of
        known = tuple(dataclasses.replace(kind, look=kinds.LazadaBalance(LAZADA_APP)) if kind is kinds.MY_BALANCE else kind for kind in kinds.FILES)
        with mock.patch.object(kinds, "FILES", known):
            self.desk()
        self.assertEqual(list(self.there()), [f"Lazada/{month_tests.LAZADA_BALANCE}"])


class SettingsTest(DeskCase):
    def test_each_wrong_setting_stops_and_is_named(self):
        for key, value in (("schema", "other"), ("shopee_shop", ""), ("first_month", "December"), ("left_out", ["2026-12 nothing"]), ("left_out", "x"),
                           ("upload_folder", str(self.folder / "Shopee")), ("upload_folder", str(self.dir)), ("work_folder", "relative"), ("work_folder", str(self.folder / "work")),
                           ("hub_file", str(self.dir / "hub" / "other.json")), ("folder_link", "http://example.com"), ("folder_link", "https://drive.google.com/drive/my-drive"), ("upload_folder", str(self.folder / "Joined parts")),
                           ("upload_folder", str(self.folder / "shopee")), ("upload_folder", str(self.folder / "JOINED PARTS")), ("first_month", "2027-03"), ("extra", 1)):
            with self.subTest(key=key, value=value):
                self.desk(expect=2, settings={**self.settings, key: value})
                self.assertIn(f"Stopped: the setting {key}", self.said)
        self.assertFalse(self.hub.exists())

    def test_the_example_has_every_key_and_is_refused_as_it_is(self):
        example = json.loads((REPO / "config" / "marketplace_file_desk.example.json").read_text(encoding="utf-8"))
        self.assertEqual(set(example) - desk.Settings.MAY, set(self.settings))
        self.desk(expect=2, settings=example)


class TableTest(unittest.TestCase):
    def test_a_name_says_its_days_and_the_other_way_round(self):
        first, last = date(2026, 12, 1), date(2026, 12, 31)
        for kind, name in zip(kinds.FILES, (PDF, "Income.released.sg.20261201_20261231.xlsx", "my_balance_transaction_report.shopee.20261201_20261231.xlsx", REPORT, month_tests.LAZADA_BALANCE)):
            self.assertEqual(kind.name(first, last), name)
            second = kind.name(first, last, copy=7)
            self.assertEqual((kind.days_of(name), kind.days_of(second), kind.days_of(name.upper())), ((first, last),) * 3)
            self.assertEqual([other.code for other in kinds.FILES if other.days_of(name)], [kind.code])
            for wrong in (f"x{name}", f"{name}.xlsx", name.replace("2026", "20a6"), second.replace(" (7)", " (7) copy")):
                self.assertIsNone(kind.days_of(wrong), wrong)
        self.assertIsNone(kinds.STATEMENT.days_of("monthly_report_20261215.pdf"))
        self.assertIsNone(kinds.INCOME.days_of("Income.released.sg.20261301_20261331.xlsx"))

    def test_every_reason_is_proven_and_has_words(self):
        """A new reason without a test here fails. Words that need facts say which."""
        source = Path(__file__).read_text(encoding="utf-8")
        for why in kinds.Why:
            self.assertIn(f'"{why.code}"', source, "no test names this reason")
            self.assertGreater(len(why.value[1]), 10)

    def test_the_page_has_words_for_every_reason_and_status(self):
        """What a person reads in front of the words, for each reason of the desk. None is "Not known"."""
        said = js("return x.map(([reason, code]) => [reason, (I.REASON[reason] || I.LOOSE[code] || ['', 'NONE'])[1]]);", [[why.code, why.state.value] for why in kinds.Why])
        front = {}
        for reason, words in said:
            front.setdefault(words, []).append(reason)
        self.assertEqual(front, {
            "Arrived, being checked": ["arriving", "in_use", "not_sure"], "Arriving": ["parts_arriving"], "Not finished": ["not_finished"], "Parts missing": ["parts_missing"], "Not known yet": ["not_known_yet"],
            "You have this one": ["is_in", "parts_left_over"], "Not used, being looked into": ["hidden", "pc_problem", "no_right"],
            "Not used": ["has_less", "has_other", "other_total", "is_older", "not_a_whole_month", "two_months", "not_over", "no_date", "before_the_list", "google_file", "zipped", "empty", "cut_off", "saved_again", "joined",
                         "not_adding_up", "not_readable", "new_form", "contradicts", "another_shop", "not_on_the_list", "folder", "too_large", "long_name", "part_name", "no_name_left", "checksum_wrong"]})
        self.assertEqual(set(js("return Object.keys(I.STATUS);")) - {"?"}, set(desk.STATUS))

    def test_the_guide_has_every_reason_as_it_is_said(self):
        guide = (REPO / "docs" / "marketplace_month_files.md").read_text(encoding="utf-8")
        listed = re.findall(r"^\| `([a-z_]+)` \| `([a-z_]+)` \| (.+\.) \|$", guide, re.M)
        self.assertEqual(listed, [(why.state.value, why.code, why.value[1]) for why in kinds.Why])

    def test_the_addresses_are_the_two_seller_sites(self):
        self.assertEqual({kind.address for kind in kinds.FILES}, {"https://seller.shopee.sg", "https://sellercenter.lazada.sg"})


if __name__ == "__main__":
    unittest.main()
