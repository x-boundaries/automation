"""Pure helpers: statement months, file names and file validation."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import io
import re
import zipfile

SGT = timezone(timedelta(hours=8))
KINDS = ("summary", "breakdown")
MAX_FILE_BYTES = 50 * 1024 * 1024
ALERT_AFTER_DAY = 12

_MONTH_NAMES = {
    name: index
    for index, names in enumerate(
        [
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december"),
        ],
        start=1,
    )
    for name in names
}
_MONTH_KEY = re.compile(r"(\d{4})-(\d{2})\Z")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ]{0,39}\Z")


def month_key(year: int, month: int) -> str:
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        raise ValueError("month out of range")
    return f"{year:04d}-{month:02d}"


def validate_month_key(text: str) -> str:
    match = _MONTH_KEY.match(text or "")
    if not match:
        raise ValueError("month must look like YYYY-MM")
    return month_key(int(match.group(1)), int(match.group(2)))


def parse_month_text(text: str, year: int | None = None) -> str | None:
    """Read the month shown on a statement row. A row showing the month name
    only ("NOVEMBER") takes its year from the page's year picker. Unknown shapes
    return None."""

    cleaned = " ".join((text or "").replace(" ", " ").split()).strip().lower()
    if not cleaned or len(cleaned) > 40:
        return None
    if year is not None and cleaned in _MONTH_NAMES:
        try:
            return month_key(year, _MONTH_NAMES[cleaned])
        except ValueError:
            return None
    patterns = (
        (r"(\d{4})-(\d{1,2})", "ym"),
        (r"(\d{4})/(\d{1,2})", "ym"),
        (r"(\d{1,2})/(\d{4})", "my"),
        (r"([a-z]+)[ -](\d{4})", "ny"),
    )
    for pattern, order in patterns:
        match = re.fullmatch(pattern, cleaned)
        if not match:
            continue
        try:
            if order == "ym":
                return month_key(int(match.group(1)), int(match.group(2)))
            if order == "my":
                return month_key(int(match.group(2)), int(match.group(1)))
            number = _MONTH_NAMES.get(match.group(1))
            return month_key(int(match.group(2)), number) if number else None
        except ValueError:
            return None
    return None


_SERVER_NAME_DATES = re.compile(r"_(\d{4})-?(\d{2})-?\d{2}_(\d{4})-?(\d{2})-?\d{2}\.[A-Za-z0-9]{1,5}\Z")


def server_name_months(name: str) -> tuple[str | None, str | None] | None:
    """The months of the from- and to-dates in a server-named statement file
    such as ``Statement_en_<account>_<from>_<to>.pdf`` (each date YYYYMMDD or
    YYYY-MM-DD); a date that is not a real month gives None in its place.
    None when the name has no such dates."""

    match = _SERVER_NAME_DATES.search(name or "")
    if not match:
        return None
    months: list[str | None] = []
    for year, month in ((match.group(1), match.group(2)), (match.group(3), match.group(4))):
        try:
            months.append(month_key(int(year), int(month)))
        except ValueError:
            months.append(None)
    return months[0], months[1]


def today_sgt(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(SGT).date()


def previous_month(today: date) -> str:
    first = today.replace(day=1)
    last_of_previous = first - timedelta(days=1)
    return month_key(last_of_previous.year, last_of_previous.month)


def alert_due(today: date) -> bool:
    """A missing statement is silent until the 12th, then worth one alert."""

    return today.day > ALERT_AFTER_DAY


def validate_label(label: str) -> str:
    if not isinstance(label, str) or not _LABEL.match(label):
        raise ValueError("file label must be 1-40 letters, digits or spaces")
    return label


def statement_filename(month: str, kind: str, label: str, extension: str) -> str:
    validate_month_key(month)
    validate_label(label)
    if kind == "summary" and extension == ".pdf":
        return f"{month} {label} statement.pdf"
    if kind == "breakdown" and extension in (".xlsx", ".xls"):
        return f"{month} {label} statement breakdown{extension}"
    raise ValueError("unsupported kind or extension")


class FileInvalid(ValueError):
    pass


def validate_statement(kind: str, data: bytes) -> str:
    """Return the file extension for a valid statement file, else raise FileInvalid."""

    if not data or len(data) > MAX_FILE_BYTES:
        raise FileInvalid("empty or too large")
    if kind == "summary":
        if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]:
            raise FileInvalid("summary is not a complete PDF")
        return ".pdf"
    if kind == "breakdown":
        if data.startswith(b"PK\x03\x04"):
            return _validate_xlsx(data)
        if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") and len(data) >= 1536:
            return ".xls"
        raise FileInvalid("breakdown is not an Excel workbook")
    raise FileInvalid("unknown kind")


def _validate_xlsx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
    except (zipfile.BadZipFile, ValueError) as exc:
        raise FileInvalid("breakdown zip is unreadable") from exc
    if len(names) > 2000:
        raise FileInvalid("breakdown zip has too many entries")
    if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
        raise FileInvalid("breakdown zip is not a workbook")
    if any(name.lower().endswith("vbaproject.bin") for name in names):
        raise FileInvalid("breakdown workbook holds macros")
    return ".xlsx"
