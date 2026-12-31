"""The five monthly files of Shopee and Lazada: the one table of what they are called, where a person gets them and how each is told by its content.

FILES is that table. marketplace_month_files.py takes the names from it, marketplace_file_desk.py everything else, and the list
that the Hub shows is made of it, with the short guide beside its import button. No other place has a second list of names, days or
places to click.

`tell()` says what a file is from its content alone, never from its name. It accepts only what the platform itself made: a copy
that somebody joined, tidied up or saved again is refused, because the readers would believe it. Whatever is not certain is
refused with a reason (Why). A reason holds no word of the file: no buyer, order, account or amount.

A kind that nobody has seen yet has no `look`. Its files are refused as "not known yet" until its row in FILES gets one.

It only reads, and it opens no address (standard library only; Shopee's PDF needs the program pdftotext).
"""

import csv
import enum
import io
import re
import shutil
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import marketplace_statements as ms
from marketplace_sales import Month

SHOPEE, LAZADA = "Shopee", "Lazada"
PLATFORMS = (SHOPEE, LAZADA)
COPY = r"(?: ?\((\d+)\))?"  # what a browser, Windows or Google Drive adds to the name of a second copy
MOST_BYTES = 25 * 1024 * 1024
MOST_UNPACKED = 300 * 1024 * 1024
# The program that a workbook names inside when the platform made it. Excel and LibreOffice put their own name there when they save it.
SHOPEE_MAKES_WITH, LAZADA_MAKES_WITH = "Go XLSX", "Apache POI"
SHOPEE_PDF_MADE_WITH = re.compile(r"wkhtmltopdf [\d.]+, Qt [\d.]+")  # a program that saves a PDF again puts its own name there
FIRST_ROWS = 20  # headings are looked for in so many rows of a sheet
# The Shopee files from before the list end on this day, and their last day is not whole.
STARTS_EARLIER = {Month(2026, 12): date(2026, 11, 25)}
_DAY = timedelta(days=1)


class State(enum.Enum):
    """What becomes of a file that stays in the upload folder. The values are the codes that the Hub's page knows (hub_inputs.js)."""

    ARRIVING, HAVE_IT, LESS, WRONG_DAYS, CHANGED, OTHER_SHOP, UNKNOWN, CANNOT_TELL = (
        "arriving", "have_it", "less", "wrong_days", "changed", "other_shop", "unknown", "cannot_tell")


class Why(enum.Enum):
    """Every reason why a file stays, as (state, words for a person). The code of a reason never changes. The words do not name the file."""

    ARRIVING = State.ARRIVING, "Arrived, being checked."
    IN_USE = State.ARRIVING, "Another program has it open. The next look tries again."
    NOT_SURE = State.ARRIVING, "A file that is in could not be opened, or changed just now. The next look tries again."
    PARTS_ARRIVING = State.ARRIVING, "Arriving: {have} of {of} parts are here."
    NOT_FINISHED = State.ARRIVING, "The download was not finished. Download the file again and delete this one."
    IS_IN = State.HAVE_IT, "You already have this one. You can delete it."
    HAS_LESS = State.LESS, "The one that is in has more. You can delete this one."
    HAS_OTHER = State.LESS, "The one that is in has lines that this one lacks. Choose all days of the month and download it again. When that does not help, leave it here and tell the owner."
    OTHER_TOTAL = State.LESS, "Another statement of this month is in, with another total. Leave both and tell the owner."
    IS_OLDER = State.LESS, "It is older than the one that is in, so it would not count. Export it again: a copy of the old export does not help. When that does not help, leave it here and tell the owner."
    NOT_A_WHOLE_MONTH = State.WRONG_DAYS, "This is the statement of {days}, not of a whole month."
    TWO_MONTHS = State.WRONG_DAYS, "It has the days {days}. Download each month by itself."
    NOT_OVER = State.WRONG_DAYS, "It was saved before {month} was over. Export it again from the 3rd of the next month. A copy of the old export does not help."
    NO_DATE = State.WRONG_DAYS, "It does not say when it was saved, so nobody can tell whether {month} was over by then. Export it again. A copy of the old export does not help."
    BEFORE_THE_LIST = State.WRONG_DAYS, "It has only days from before {month}, the first month of the list. You can delete it."
    GOOGLE_FILE = State.CHANGED, "Google changed this file. Import it on the Hub's page instead, just as it was downloaded."
    ZIPPED = State.CHANGED, "This is a zip file. Import the file that is in it."
    EMPTY = State.CHANGED, "The file is empty. Download it again."
    CUT_OFF = State.CHANGED, "The file is not whole. Download it again."
    SAVED_AGAIN = State.CHANGED, "This file was opened and saved again, so it is not as downloaded. Import the file just as it came."
    JOINED = State.CHANGED, "This is a joined or edited copy, not a file as downloaded. Import the file just as it came."
    NOT_ADDING_UP = State.CHANGED, "Its own amounts do not add up, so something is missing in it. Download it again."
    NOT_READABLE = State.CHANGED, "It cannot be read in full. Download it again. When that does not help, leave it here and tell the owner."
    NEW_FORM = State.CHANGED, "The platform changed this kind of file. Leave it here and tell the owner."
    HIDDEN = State.CANNOT_TELL, "It is in already, but another file of this month is damaged, so nothing of it counts. Leave it here and tell the owner."
    CONTRADICTS = State.CHANGED, "It says something else about an order than a file that is in. Leave it here and tell the owner."
    ANOTHER_SHOP = State.OTHER_SHOP, "This file is from another shop."
    NOT_ON_THE_LIST = State.UNKNOWN, "Not a file from this list. Move it to where it belongs, or delete it."
    FOLDER = State.UNKNOWN, "This is a folder. Put the files themselves here."
    TOO_LARGE = State.UNKNOWN, "It is too large for a file from this list, so it was not opened."
    NOT_KNOWN_YET = State.UNKNOWN, "This may be {label}. The job does not know that kind of file yet. Leave it here and tell the owner."
    LONG_NAME = State.CHANGED, "This PC cannot open it, because its name is too long. Give it a shorter name, or import it on the Hub's page."
    PART_NAME = State.UNKNOWN, "This is a part of an import with a wrong name. Delete it and import the file again."
    NO_NAME_LEFT = State.UNKNOWN, "There are too many copies of this file already. Leave it here and tell the owner."
    PC_PROBLEM = State.CANNOT_TELL, "This file could not be checked. It stays where it is and is looked into."
    NO_RIGHT = State.CANNOT_TELL, "This PC has no right to open or move this file. It stays where it is and is looked into."
    PARTS_MISSING = State.UNKNOWN, "Only {have} of {of} parts have arrived. Import the same file again."
    CHECKSUM_WRONG = State.CHANGED, "The parts do not make the file that was sent. Import the file again."
    PARTS_LEFT_OVER = State.HAVE_IT, "The file is in. Its parts are put away at the next look."

    @property
    def code(self):
        return self.name.lower()

    @property
    def state(self):
        return self.value[0]


# Reasons after which nobody needs the file any more. All others end with "tell the owner" or go away by themselves, so that file stays.
NOT_KEPT = {Why.IS_IN, Why.HAS_LESS, Why.NOT_A_WHOLE_MONTH, Why.TWO_MONTHS, Why.NOT_OVER, Why.NO_DATE, Why.BEFORE_THE_LIST, Why.ZIPPED, Why.EMPTY, Why.CUT_OFF,
            Why.SAVED_AGAIN, Why.JOINED, Why.NOT_ADDING_UP, Why.ANOTHER_SHOP, Why.NOT_ON_THE_LIST, Why.TOO_LARGE, Why.PARTS_MISSING, Why.CHECKSUM_WRONG}


class Refused(Exception):
    """The file stays where it is. `facts` fill the words: only days, counts and our own labels, never a word of the file."""

    def __init__(self, why, kind=None, first=None, last=None, **facts):
        super().__init__(why.code)
        self.why, self.kind, self.first, self.last = why, kind, first, last
        self.words = why.value[1].format(**facts)


@dataclass
class Content:
    """What a platform's file holds, in a form that can be compared with another one."""

    first: date
    last: date
    lines: Counter  # every line, however it is told apart
    days: frozenset  # the days it speaks for
    months: tuple = ()  # the months it has lines of


def why_not_read(error):
    """The reason for an error of the readers. Their own words can hold a word of the file, so they are never passed on."""
    if isinstance(error, ms.ChangedFile):
        return Why.NEW_FORM
    if isinstance(error, ms.DoesNotAddUp):
        return Why.NOT_ADDING_UP
    return Why.NOT_READABLE


def text_of(day):
    return f"{day.day} {day:%B %Y}"


def _span(first, last):
    return frozenset(first + n * _DAY for n in range((last - first).days + 1))


# ---------------------------------------------------------------------------------------------
# How each kind is told and read


class Upload:
    """A file whose kind is not known, opened once. Its name says nothing here. The caller has checked that it is within MOST_BYTES."""

    def __init__(self, path):
        self.path = Path(path)
        if not self.path.stat().st_size:
            raise Refused(Why.EMPTY)
        with open(self.path, "rb") as handle:
            head = handle.read(8)
        self.is_pdf, self.is_book = head.startswith(b"%PDF"), head.startswith(b"PK")
        self.ending = "pdf" if self.is_pdf else "xlsx" if self.is_book else "csv"
        self.sheets, self.made_by = {}, ""  # sheet -> its first rows, each a list of texts
        self.text = ""
        if self.is_pdf:
            self.text = self._pdf()
        elif self.is_book:
            self._open_book()
        else:
            self.text = self._plain()

    def _pdf(self):
        data = self.path.read_bytes()
        if data.count(b"startxref") == 1:  # a change that is added to a PDF gives it a second end
            makers = re.findall(rb"/(?:Creator|Producer)\s*\(([^)]*)\)", data)
            self.made_by = ", ".join(text.decode("utf-16" if text.startswith(b"\xfe\xff") else "latin-1", "replace") for text in makers)
        try:
            return ms._pdf_text(self.path)
        except ms.NotTried:
            raise
        except ms.StatementError:
            raise Refused(Why.CUT_OFF) from None

    def _open_book(self):
        try:
            with zipfile.ZipFile(self.path) as archive:
                if sum(part.file_size for part in archive.infolist()) > MOST_UNPACKED:
                    raise Refused(Why.TOO_LARGE)
                names = archive.namelist()
                if "xl/workbook.xml" not in names:
                    raise Refused(Why.ZIPPED)
                if "docProps/app.xml" in names:
                    found = re.search(rb"<Application>([^<]*)</Application>", archive.read("docProps/app.xml"))
                    self.made_by = found[1].decode("utf-8", "replace").strip() if found else ""
                book = ms._Workbook(archive)
                for sheet in book.sheets:
                    rows = self.sheets[sheet] = []
                    for row in book.rows(sheet):
                        rows.append([row[i].strip() for i in sorted(row) if row[i].strip()])
                        if len(rows) == FIRST_ROWS:
                            break
        except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, KeyError, IndexError, ValueError, EOFError, NotImplementedError, RuntimeError, ms.ET.ParseError):
            raise Refused(Why.CUT_OFF) from None

    def _plain(self):
        try:
            return self.path.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError:
            return ""

    def first_rows(self):
        """The first rows of every sheet, or of a text file."""
        if self.is_pdf:
            return []
        if self.is_book:
            return [row for rows in self.sheets.values() for row in rows]
        return [[text.strip() for text in re.split(r"[;,\t]", line)] for line in self.text.split("\n", FIRST_ROWS)[:FIRST_ROWS]]

    def has_most_of(self, headings):
        """Whether one row has at least half of the headings: then somebody made this from such a file."""
        return any(2 * len(set(row) & set(headings)) >= len(headings) for row in self.first_rows())


class ShopeeStatementPdf:
    """Shopee's own statement of a month."""

    HEADINGS = ()
    _DAYS = re.compile(r"Statement for (\d{4}-\d\d-\d\d) to (\d{4}-\d\d-\d\d)")

    def claims(self, upload):
        return upload.is_pdf and "Income Statement" in upload.text and bool(self._DAYS.search(upload.text))

    def check(self, upload, shop):
        if not SHOPEE_PDF_MADE_WITH.fullmatch(upload.made_by):
            raise Refused(Why.SAVED_AGAIN)
        if not re.search(rf"(?<!\S){re.escape(shop)}(?!\S)", upload.text):
            raise Refused(Why.ANOTHER_SHOP)
        if len(set(self._DAYS.findall(upload.text))) > 1:
            raise Refused(Why.JOINED)

    def read(self, path):
        statement = ms.read_shopee_statement(path)
        return Content(statement.first, statement.last, Counter({(statement.first, statement.last, statement.total): 1}), _span(statement.first, statement.last))

    @staticmethod
    def check_days(content):
        month = Month.of(content.first)
        if (content.first, content.last) != (month.first, month.last):
            raise Refused(Why.NOT_A_WHOLE_MONTH, first=content.first, last=content.last, days=f"{text_of(content.first)} to {text_of(content.last)}")

    @staticmethod
    def read_together(paths):
        """Statements of different months say nothing about each other."""


def _check_shopee_book(upload, sheet, shop):
    """Shopee's two workbooks are made by one program, and name the shop on this sheet."""
    if upload.made_by != SHOPEE_MAKES_WITH:
        raise Refused(Why.SAVED_AGAIN)
    names = {row[1] for row in upload.sheets[sheet] if len(row) > 1 and row[0] == "Username (Seller)"}
    if not names:
        raise Refused(Why.NEW_FORM)
    if names != {shop}:
        raise Refused(Why.ANOTHER_SHOP)


class ShopeeIncome:
    """The workbook "Income released"."""

    HEADINGS = ("View By", "Order ID", "refund id", "Order Creation Date", "Payout Completed Date", ms.SHOPEE_TOTAL, ms.SHOPEE_PRICE, ms.SHOPEE_REFUND)

    def claims(self, upload):
        return {"Income", "Adjustment"} <= upload.sheets.keys()

    def check(self, upload, shop):
        _check_shopee_book(upload, "Adjustment", shop)

    def read(self, path):
        statement = ms.read_shopee([path], [])
        (first, last), = statement.covered
        lines = Counter((number, line) for number, order in statement.orders.items() for line in order.lines)
        return Content(first, last, lines + Counter(statement.unknown), _span(first, last))

    @staticmethod
    def check_days(content):
        """Any days will do: the readers put the files of a month together."""

    @staticmethod
    def read_together(paths):
        ms.read_shopee(paths, [])


class ShopeeBalance:
    """The report "My balance"."""

    HEADINGS = ms.BALANCE_COLUMNS

    def claims(self, upload):
        return ms.BALANCE_SHEET in upload.sheets

    def check(self, upload, shop):
        _check_shopee_book(upload, ms.BALANCE_SHEET, shop)

    def read(self, path):
        balance = ms.read_shopee_balance(path)
        return Content(*balance.period, Counter(balance.entries), _span(*balance.period))

    @staticmethod
    def check_days(content):
        """Any days will do, as with the income file."""

    @staticmethod
    def read_together(paths):
        """Two lists that do not join up are a finding of the check of the month, which names the day."""


class LazadaIncome:
    """Lazada's income report: the CSV file of Order details, or the same rows as a workbook."""

    HEADINGS = (*ms.LAZADA_COLUMNS, ms.LAZADA_AMOUNT[0], *ms.LAZADA_OTHER_COLUMNS)

    def claims(self, upload):
        return any({"Statement Number", "Fee Name"} <= {text.strip('"') for text in row} for row in upload.first_rows())

    def check(self, upload, shop):
        """The report names no shop: one that is not ours does not add up with the balance."""
        if upload.is_book:
            rows, = upload.sheets.values() if len(upload.sheets) == 1 else ([[]],)
            self._check_headings(rows[0] if rows else [])
            if upload.made_by != LAZADA_MAKES_WITH:
                raise Refused(Why.SAVED_AGAIN)
            return
        first = upload.text.split("\n", 1)[0]
        self._check_headings([text.strip().strip('"') for text in re.split("[;,]", first)])
        if ";" not in first or first.endswith("\r"):  # Lazada writes neither a comma nor the line ends of Windows; Excel does
            raise Refused(Why.SAVED_AGAIN)
        rows = list(csv.reader(io.StringIO(upload.text, newline=""), delimiter=";"))
        if not upload.text.endswith("\n") or any(len(row) != len(self.HEADINGS) for row in rows):
            raise Refused(Why.CUT_OFF)

    def _check_headings(self, found):
        if sorted(found) != sorted(self.HEADINGS):
            raise Refused(Why.JOINED)

    def read(self, path):
        lines = ms._lazada_lines([path], any_fee=True)
        if not lines:
            raise ms.StatementError("no lines")
        days = sorted({key[1] for key in lines})
        return Content(days[0], days[-1], lines, frozenset(days), tuple(sorted({Month.of(day) for day in days}, key=lambda month: month.first)))

    @staticmethod
    def check_days(content):
        if len(content.months) > 1:
            raise Refused(Why.TWO_MONTHS, first=content.first, last=content.last, days=f"{text_of(content.first)} to {text_of(content.last)}")

    @staticmethod
    def read_together(paths):
        """The reader counts a line that is in two reports once, so they cannot contradict each other."""


class LazadaBalance:
    """Lazada's My Balance list. Nobody has seen one yet, so no row of FILES uses this. Its headings are those of the reader."""

    HEADINGS = ms.LAZADA_BALANCE_COLUMNS

    def __init__(self, made_by):
        self._made_by = made_by  # the program that the first real file names

    def claims(self, upload):
        return any(set(self.HEADINGS) <= set(row) for row in upload.first_rows())

    def check(self, upload, shop):
        if upload.is_book and upload.made_by != self._made_by:
            raise Refused(Why.SAVED_AGAIN)

    def read(self, path):
        """The list goes from before the month to after it, so its month is the one that it has in full."""
        balance = ms.read_lazada_balance(path)
        first, last = balance.period
        months = [month for month in _months(first, last) if first <= month.first + ms.LAZADA_QUIET_DAYS * _DAY and month.last <= last]
        return Content(first, last, Counter(balance.entries), _span(first, last), tuple(months))

    @staticmethod
    def check_days(content):
        if len(content.months) != 1:
            days = f"{text_of(content.first)} to {text_of(content.last)}"
            raise Refused(Why.TWO_MONTHS if content.months else Why.NOT_A_WHOLE_MONTH, first=content.first, last=content.last, days=days)

    @staticmethod
    def read_together(paths):
        """As with Shopee's lists."""


def _months(first, last):
    month = Month.of(first)
    while month.first <= last:
        yield month
        month = Month.of(month.last + _DAY)


# ---------------------------------------------------------------------------------------------
# The table


@dataclass(frozen=True)
class FileKind:
    code: str  # in the list for the Hub; it never changes
    platform: str
    label: str
    stem: str  # the name without its ending: of a month, or of the days from first to last
    endings: tuple  # the first is the one to ask for
    where: str  # what to click
    address: str
    waits: str  # what cannot be done without it
    look: object  # how it is told and read; None: nobody has seen one yet
    looks_like: tuple = ()  # words that a file has which could be the first one of a kind without `look`
    around: bool = False  # the days to choose go from the 25th of the month before to the 2nd of the month after

    _FIELDS = {"{first:%Y%m%d}": r"(\d{8})", "{last:%Y%m%d}": r"(\d{8})", "{first:%b%Y}": r"([a-z]{3}\d{4})"}

    @property
    def by_period(self):
        """Whether the name has the days. Then a month can have several files, which are read together."""
        return "{last" in self.stem

    def name(self, first, last, ending=None, copy=0):
        stem = self.stem.format(first=first, last=last)
        return f"{stem}{f' ({copy})' if copy else ''}.{ending or self.endings[0]}"

    def days_of(self, name):
        """The (first, last) day that a file name of this kind says, or None when it is no such name."""
        pattern = "".join(self._FIELDS.get(part) or re.escape(part) for part in re.split(r"(\{[^}]*\})", self.stem))
        found = re.fullmatch(rf"{pattern}{COPY}\.(?:{'|'.join(self.endings)})", name, re.I)
        if not found:
            return None
        try:
            days = [datetime.strptime(text, "%Y%m%d" if text.isdigit() else "%b%Y").date() for text in found.groups()[:-1]]
        except ValueError:
            return None
        if self.by_period:
            return tuple(days)
        month = Month.of(days[0])
        return (month.first, month.last) if days[0] == month.first else None

    def named_days(self, content):
        """The days for the name of a file with this content."""
        if self.by_period:
            return content.first, content.last
        month = content.months[0] if content.months else Month.of(content.first)
        return month.first, month.last

    def months_of(self, content):
        """(first, last) month that a file with this content is for. December's file starts in November, and is for December alone."""
        last = Month.of(content.last)
        return last if content.first >= self.days_to_choose(last)[0] else Month.of(content.first), last

    def days_to_choose(self, month):
        if self.around:
            return month.before.first.replace(day=25), month.last + 2 * _DAY
        return STARTS_EARLIER.get(month, month.first) if self.by_period else month.first, month.last


@dataclass(frozen=True)
class Told:
    """A file that is one of the list."""

    kind: FileKind
    content: Content
    path: Path  # a copy on this PC, with the ending that the readers need

    def name(self, copy=0):
        return self.kind.name(*self.kind.named_days(self.content), self.path.suffix[1:], copy)


def tell(path, shop, scratch, files=None):
    """What a file is, when it is one of the list, as the platform made it, and of our shop. Else Refused.

    `scratch` is a folder on this PC for a copy: the readers go by the ending of a name, and a person's file can have any.
    """
    files = FILES if files is None else files
    upload = Upload(path)
    known = [kind for kind in files if kind.look]
    for kind in known:
        if kind.look.claims(upload):
            try:
                kind.look.check(upload, shop)
                copy = Path(shutil.copyfile(path, Path(scratch) / f"file.{upload.ending}"))
                content = kind.look.read(copy)
                kind.look.check_days(content)
            except ms.NotTried:
                raise
            except ms.StatementError as error:
                raise Refused(why_not_read(error), kind) from None
            except Refused as error:
                error.kind = kind
                raise
            return Told(kind, content, copy)
    if any(kind.look.HEADINGS and upload.has_most_of(kind.look.HEADINGS) for kind in known):
        raise Refused(Why.JOINED)
    words = " ".join(text for row in upload.first_rows() for text in row).lower()
    for kind in files:
        if not kind.look and all(word in words for word in kind.looks_like):
            raise Refused(Why.NOT_KNOWN_YET, kind, label=kind.label)
    raise Refused(Why.NOT_ON_THE_LIST)


_SHOPEE_SITE, _LAZADA_SITE = "https://seller.shopee.sg", "https://sellercenter.lazada.sg"
FILES = STATEMENT, INCOME, BALANCE, REPORT, MY_BALANCE = (
    FileKind("shopee_statement", SHOPEE, "Shopee's income statement", "monthly_report_{first:%Y%m%d}", ("pdf",),
             "Finance > My Income > Income Statements > More: the month, then Download", _SHOPEE_SITE,
             "The accountant's statement and the check of the month's total", ShopeeStatementPdf()),
    FileKind("shopee_income", SHOPEE, "Shopee's income file", "Income.released.sg.{first:%Y%m%d}_{last:%Y%m%d}", ("xlsx",),
             "Finance > My Income > Released: the days, then Export", _SHOPEE_SITE,
             "Money Shopee took back after the payout, and Shopee's fees for each order", ShopeeIncome()),
    FileKind("shopee_balance", SHOPEE, "Shopee's balance list", "my_balance_transaction_report.shopee.{first:%Y%m%d}_{last:%Y%m%d}", ("xlsx",),
             "Finance > My Balance > Transactions: the days, then Export", _SHOPEE_SITE,
             "The list of payouts for the bank", ShopeeBalance()),
    FileKind("lazada_income", LAZADA, "Lazada's income report", "Lazada_IncomeReport_{first:%b%Y}", ("csv", "xlsx"),
             "Finance > My Income > Income Overview > Released: the days, then Download > Order details", _LAZADA_SITE,
             "Lazada's fees for each order", LazadaIncome()),
    # The first real file comes on 4 January 2027. Then this row gets look=LazadaBalance(made_by=...), and nothing else here changes.
    FileKind("lazada_balance", LAZADA, "Lazada's My Balance", "Lazada_MyBalance_{first:%b%Y}", ("xlsx", "csv"),
             "Finance > My Balance: the days, then Export > Transactions details", _LAZADA_SITE,
             "The list of payouts for the bank", None, looks_like=("transaction", "amount"), around=True),
)
