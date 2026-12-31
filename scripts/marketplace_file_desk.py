"""The file desk: tells the monthly files of Shopee and Lazada by their content, gives them their proper name and files them.

A person puts the files into one upload folder, under any name. `look` says what the desk would do and changes nothing. `run`
does it, and writes the list that the Hub shows. See docs/marketplace_month_files.md, part 4.

    python scripts/marketplace_file_desk.py look --settings C:/private/marketplace_file_desk.json
    python scripts/marketplace_file_desk.py run --settings C:/private/marketplace_file_desk.json

marketplace_month_job.py runs it on a schedule, and sends the reminder email.

What always holds:

- A person's file is moved once, from the upload folder to Shopee or Lazada, or not touched. Nothing is deleted or written over.
- Only a file that is certain is moved (marketplace_file_kinds.py). Every other one stays and is on the list with a reason.
- Nothing is remembered between two looks. Each one tells everything from the folders, so a stop at any moment loses nothing.
- A look works on its own copies of the files that are in, and compares the folders with them again before each move and before
  the list. When one that is in cannot be opened, changed or went away, nothing of its kind is filed or judged in that look.
- A file from the Hub's page comes in parts (`part_name`), a small one as part 1 of 1. The desk joins them, checks the sha256 of the
  whole, files the file, and then moves the parts into the folder "Joined parts" beside the upload folder. The parts of a file that does
  not count, and that nobody needs any more (NOT_KEPT), go there after SHOWN_FOR: until then the page says beside them what was wrong.
- No buyer, order, account number or amount is in the list, the log or on the screen. Google Drive's id of a file is in the list only.

Exit codes: 0 done, 1 a person has to look at a file, 2 stopped, or something went wrong on this PC.
"""

import argparse
import contextlib
import csv
import ctypes
import hashlib
import json
import os
import re
import shutil
import stat as file_modes
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatch
from pathlib import Path

import marketplace_file_kinds as kinds
import marketplace_month_files as month_files
import marketplace_own_files as own_files
import marketplace_statements as ms
from marketplace_file_kinds import PLATFORMS, Refused, Why
from marketplace_sales import Month
from marketplace_weekly import SGT, JobError, RunLock, _patiently, _write_in_place

SETTINGS_SCHEMA, LIST_SCHEMA = "xb.marketplace_file_desk.settings.v1", "xb.marketplace_files.v1"
LIST_FILE, LOG_FILE, AWAY = "marketplace_files.json", "file_desk_log.csv", "Joined parts"
MOST_COPIES = 99
PARTS_WAIT, UNFINISHED_WAIT = timedelta(minutes=15), timedelta(hours=1)
SHOWN_FOR = timedelta(days=7)  # so long the parts of a file that does not count stay in the upload folder
MISSING_FROM = 3  # the day of the next month from which a file counts as missing: Lazada pays for the last day one day later
NOT_OURS = re.compile(r"desktop\.ini|thumbs\.db|\.ds_store|~\$.*|\.~lock\..*", re.I)
UNFINISHED = (".tmp", ".crdownload", ".part", ".partial", ".download", ".opdownload")
GOOGLE = (".gsheet", ".gdoc", ".gslides", ".gform", ".gdraw")
_FIRST_TIME = datetime(1970, 1, 1, tzinfo=timezone.utc)
NO_DATE_BEFORE = 1980  # no file of the list is that old: a time from before it means that the file has none
LONGEST_LOOK = 3600  # seconds: working copies of a look that are older are from one that was ended
NOTHING_TO_DO = {Why.ARRIVING, Why.IN_USE, Why.NOT_SURE, Why.PARTS_ARRIVING, Why.PARTS_LEFT_OVER}  # the next look goes on by itself
WRONG_ON_THE_PC = {Why.PC_PROBLEM, Why.NO_RIGHT}
SAYS_WHAT_IS_IN = {Why.IS_IN, Why.HIDDEN, Why.HAS_LESS, Why.HAS_OTHER, Why.OTHER_TOTAL, Why.IS_OLDER, Why.CONTRADICTS, Why.PARTS_LEFT_OVER}


class Stopped(Exception):
    """Nothing can be judged. The last good list stays as it is."""


# ---------------------------------------------------------------------------------------------
# Names

PART_ENDING = ".xbpart"
PART_KEEPS = 40  # letters of the file's own name in the name of a part: more, and Windows cannot open the path
_PART_TIME = "%Y%m%d-%H%M%S"
_PART = re.compile(rf"(?P<name>.+)\.(?P<sha>[0-9a-f]{{64}})\.(?P<saved>\d{{8}}-\d{{6}})\.(?P<n>\d{{1,2}})-of-(?P<of>\d{{1,2}}){kinds.COPY}{re.escape(PART_ENDING)}", re.S)
_DAY = r"(?<!\d)20\d\d(-?)(?:0[1-9]|1[0-2])\2(?:0[1-9]|[12]\d|3[01])(?!\d)"
_SHOPEE_ORDER = r"(?<![0-9A-Za-z])\d{6}[0-9A-Za-z]{8}(?![0-9A-Za-z])"  # its day, and eight letters and digits
_PRIVATE = re.compile(rf"({_DAY})|[^\s@]+@[^\s@]+|{_SHOPEE_ORDER}|\d(?:[ -]?\d){{6,}}")


def part_name(name, sha256, saved, n, of):
    """The name of part `n` of `of`, as the Hub's page gives it (partName in hub_import.js; a test holds the two together).

    `sha256` is the one of the whole file, in small letters. `saved` is when that file was saved on the person's computer, in
    Singapore time. Both must be in the name: this PC cannot read anything else that the page could give Google Drive with a file.
    """
    return f"{name[:PART_KEEPS]}.{sha256}.{saved:{_PART_TIME}}.{n}-of-{of}{PART_ENDING}"


def _part_of(name):
    """(name of the file, sha256, saved, n, of) that the name of a part says, or None when it is no such name."""
    found = _PART.fullmatch(name)
    if not found or not 1 <= int(found["n"]) <= int(found["of"]):
        return None
    try:
        saved = datetime.strptime(found["saved"], _PART_TIME)
    except ValueError:
        return None
    return found["name"], found["sha"], saved, int(found["n"]), int(found["of"])


def shown(name):
    """A file name without what could be the number of an order, an account or a phone, or an email address. Days stay."""
    return _PRIVATE.sub(lambda found: found[1] or "...", name)


def drive_id(path):
    """Google Drive's own id of a file or folder, or "" while there is none, as for one that is still being sent. Never a guess."""
    try:
        try:
            handle = open(f"{path}:user.drive.id", encoding="ascii")
        except FileNotFoundError:
            handle = open(f"{_at_any_length(path)}:user.drive.id", encoding="ascii")
        with handle:
            found = handle.read().strip()
    except (OSError, ValueError):
        return ""
    return "" if found.startswith("local") else found


def _sha(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _copy(path, to):
    """Copy a file to this PC. Returns the sha256 of what was read, so whatever is said of the copy is true of these bytes."""
    data = path.read_bytes()
    to.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _at_any_length(path):
    """The path in the form in which Windows also finds a very long one."""
    return f"\\\\?\\{path}" if os.name == "nt" else str(path)


def _stat(path):
    """What Windows says of a file, also of one whose path is too long to open it."""
    try:
        return path.stat()
    except FileNotFoundError:
        return os.stat(_at_any_length(path))


def _saved(stat):
    """The time of a file in Singapore. Counted by hand: Windows' own way has no date before 1970, and a file without one says 1601."""
    try:
        return (_FIRST_TIME + timedelta(seconds=stat.st_mtime)).astimezone(SGT).replace(tzinfo=None)
    except OverflowError:
        return datetime.min


def move_to_new_name(source, target):
    """Move a file, and never onto one that is there: then FileExistsError, and both stay."""
    if os.name == "nt":
        os.rename(source, target)  # Windows refuses a name that is taken
    else:
        os.link(source, target)
        os.unlink(source)


# ---------------------------------------------------------------------------------------------
# Errors of the PC

_HELD = (32, 33)  # Windows: another program has the file, or a part of it


def why_of(error):
    """The reason for an error while a file is opened, read or moved. Only a file that another program has gets free by itself."""
    if not isinstance(error, PermissionError):
        return Why.PC_PROBLEM
    return Why.IN_USE if (getattr(error, "winerror", None) or _windows_says(error.filename)) in _HELD else Why.NO_RIGHT


def _windows_says(path):
    """Python's open() does not keep the number of Windows' own error, so ask once more. A file that opens now was held."""
    if os.name != "nt" or not isinstance(path, (str, os.PathLike)):
        return None
    windows = ctypes.WinDLL("kernel32", use_last_error=True)
    windows.CreateFileW.restype = ctypes.c_void_p
    read, share_all, open_existing = 0x80000000, 7, 3
    handle = windows.CreateFileW(str(path), read, share_all, None, open_existing, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        return ctypes.get_last_error()
    windows.CloseHandle(ctypes.c_void_p(handle))
    return _HELD[0]


# ---------------------------------------------------------------------------------------------
# Settings


class Settings:
    KEYS = {"schema", "marketplace_folder", "upload_folder", "hub_file", "work_folder", "shopee_shop", "first_month", "left_out", "folder_link"}
    MAY = {"notes", "reminder"}  # reminder: the email of marketplace_month_job.py, which checks it

    def __init__(self, raw):
        for key in sorted(self.KEYS ^ (set(raw) - self.MAY)):
            self._need(False, key)
        self._need(raw["schema"] == SETTINGS_SCHEMA, "schema")
        self.folder, self.upload, self.hub_file, self.work = (self._path(raw, key) for key in ("marketplace_folder", "upload_folder", "hub_file", "work_folder"))
        self._need(self.upload.parent == self.folder and self.upload.name.casefold() not in {name.casefold() for name in (*PLATFORMS, AWAY)}, "upload_folder")  # in the same shared drive, so a move is only a new place
        self._need(self.hub_file.name == LIST_FILE, "hub_file")
        self._need(self.folder not in (self.work, *self.work.parents), "work_folder")
        self.shop, self.link = raw["shopee_shop"], raw["folder_link"]
        self._need(isinstance(self.shop, str) and self.shop.strip() == self.shop != "" and "REPLACE" not in self.shop, "shopee_shop")
        found = re.fullmatch(r"https://drive\.google\.com/drive/folders/([\w-]+)", self.link) if isinstance(self.link, str) else None
        self._need(found and "REPLACE" not in self.link, "folder_link")
        self.folder_id = found[1]
        try:
            self.first_month = Month.parse(raw["first_month"])
        except ms.StatementError:
            self._need(False, "first_month")
        codes = "|".join(kind.code for kind in kinds.FILES)
        left_out = raw["left_out"]
        self._need(isinstance(left_out, list) and all(isinstance(text, str) and re.fullmatch(rf"\d{{4}}-(?:0[1-9]|1[0-2]) (?:{codes})", text) for text in left_out), "left_out")
        self.left_out = {tuple(text.split(" ")) for text in left_out}
        self.reminder = raw.get("reminder")

    @classmethod
    def load(cls, path):
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raw = None
        if not isinstance(raw, dict):
            raise Stopped("the settings cannot be read")
        return cls(raw)

    def check_first_month(self, today):
        """A list without a month is one that the page refuses."""
        self._need(self.first_month.first <= today, "first_month")

    def _path(self, raw, key):
        text = raw[key]
        self._need(isinstance(text, str) and os.path.isabs(text) and "REPLACE" not in text and ".." not in Path(text).parts, key)
        return Path(text)

    @staticmethod
    def _need(good, key):
        if not good:
            raise Stopped(f"the setting {key} is missing, unknown or not right")


# ---------------------------------------------------------------------------------------------
# What is in the upload folder


class Seen:
    """One file or folder of the upload folder: how the Hub's page finds it, and whether it is still the one that was looked at."""

    def __init__(self, path, stat):
        """`stat` None: its size and time cannot be asked."""
        self.path, self._is_folder = path, stat is not None and file_modes.S_ISDIR(stat.st_mode)
        self.saved, self.id = (_saved(stat), drive_id(path)) if stat else (datetime.min, "")

    def look_again(self):
        """"gone", "changed" (then with its new time) or "same"."""
        try:
            saved = _saved(_stat(self.path))
        except FileNotFoundError:
            return "same" if self.path in _entries(self.path.parent) else "gone"  # one that is listed and not found has a name that this PC cannot use
        except OSError:
            return "same"
        if saved == self.saved or self._is_folder:
            return "same"
        self.saved = saved
        return "changed"


class Entry:
    """Something in the upload folder that can be on the list."""

    parts = None

    def __init__(self, path, stat):
        self.name, self.seen = path.name, [Seen(path, stat)]
        self.saved = self.seen[0].saved


class WholeFile(Entry):
    """A file as a person put it there."""

    def __init__(self, path, stat):
        super().__init__(path, stat)
        self.path = path

    def take(self, scratch, now):
        """Copy it to this PC. What it is, is told from the copy: a program that takes the file in between changes nothing then."""
        self.source = scratch / "as it came"
        self.sha = _copy(self.path, self.source)

    def place(self, target):
        """The one change to a person's file. It must still be the file that was looked at."""
        if _sha(self.path) != self.sha:
            raise Refused(Why.ARRIVING)
        move_to_new_name(self.path, target)

    def after(self):
        """Nothing is left behind."""


class PartSet:
    """The parts of one file. They are read and moved, never changed. `away` is the folder for them once the file is in."""

    def __init__(self, sha, of, away):
        self.sha, self.of, self.name, self._away = sha, of, "", away
        self.seen, self._paths = [], {}  # number -> its files, as (when the file was saved, path): Google Drive can keep two of one name
        self.came = datetime.min  # when the newest part came

    def add(self, path, name, saved, n, stat):
        self.name = self.name or name
        self.seen.append(Seen(path, stat))
        came = self.seen[-1].saved
        self._paths.setdefault(n, []).append((min(saved, came), path))
        self.came = max(self.came, came)

    @property
    def saved(self):
        """When the file was saved on a person's computer, the latest time of all its parts. The same content can come more than once: a
        download of the finished month can have the same bytes as an early one, and it proves that nothing was missing in that. A time after
        the arrival is from a clock that is wrong. The arrival counts then: a file from the future would count as the newest for ever."""
        return max(saved for files in self._paths.values() for saved, _ in files)

    @property
    def parts(self):
        return {"have": len(self._paths), "of": self.of}

    def take(self, scratch, now):
        """Put the whole file into `scratch`, a folder on this PC, or say why that is not possible."""
        if len(self._paths) < self.of:
            raise Refused(Why.PARTS_ARRIVING if now - self.came < PARTS_WAIT else Why.PARTS_MISSING, **self.parts)
        newest = [max(self._paths[n])[1] for n in range(1, self.of + 1)]  # of the download that was saved last: an older one can be damaged
        if sum(path.stat().st_size for path in newest) > kinds.MOST_BYTES:
            raise Refused(Why.TOO_LARGE)
        self.source = scratch / "joined"
        with open(self.source, "wb") as whole:
            for path in newest:
                whole.write(path.read_bytes())
        if _sha(self.source) != self.sha:
            raise Refused(Why.CHECKSUM_WRONG)

    def place(self, target):
        """Write the joined file into the shared folder, read it back, and move it. The parts are still there when this fails."""
        self._away.mkdir(exist_ok=True)
        joined = self._away / f"{self.sha}.tmp"
        with open(joined, "wb") as handle:  # only ever the desk's own file: a half one from a run that stopped
            handle.write(self.source.read_bytes())
            handle.flush()
            os.fsync(handle.fileno())
        os.utime(joined, (self.saved.replace(tzinfo=SGT).timestamp(),) * 2)
        if _sha(joined) != self.sha:
            raise OSError("the joined file is not what was written")
        move_to_new_name(joined, target)

    def after(self):
        """Put the parts away, once the whole file is in its place."""
        self._away.mkdir(exist_ok=True)
        for path in [path for files in self._paths.values() for _, path in files]:
            for n in range(MOST_COPIES + 1):
                try:
                    move_to_new_name(path, self._away / (f"{path.name[:-len(PART_ENDING)]} ({n}){PART_ENDING}" if n else path.name))
                    break
                except FileExistsError:
                    continue


class UploadFolder:
    """The upload folder at one moment. `files` can be judged; `stays` has what needs no reading, as (Entry, Refused)."""

    def __init__(self, folder, away, now, settle):
        self.files, self.stays, self._away, self._now = [], [], away, now
        before = _entries(folder)
        settle()
        after = _entries(folder)
        sets = {}
        for path, stat in sorted(after.items()):
            if isinstance(stat, FileNotFoundError):
                if isinstance(before.get(path), FileNotFoundError):  # else it came or went just now
                    self._stay(path, None, Why.PC_PROBLEM)
            elif isinstance(stat, OSError):
                if not NOT_OURS.fullmatch(path.name):
                    self._stay(path, None, why_of(stat))
            elif file_modes.S_ISDIR(stat.st_mode):
                self._stay(path, stat, Why.FOLDER)
            elif NOT_OURS.fullmatch(path.name):
                continue
            elif self._form(before.get(path)) != self._form(stat):
                self._stay(path, stat, Why.ARRIVING)
            elif not path.exists():
                self._stay(path, stat, Why.LONG_NAME)
            else:
                self._sort(path, stat, sets)
        self.files += sets.values()

    @staticmethod
    def _form(stat):
        return getattr(stat, "st_size", None), getattr(stat, "st_mtime_ns", None)

    def _stay(self, path, stat, why):
        self.stays.append((Entry(path, stat), Refused(why)))

    def _sort(self, path, stat, sets):
        ending = path.suffix.lower()
        if ending == PART_ENDING:
            part = _part_of(path.name)
            if not part:
                self._stay(path, stat, Why.PART_NAME)
                return
            name, sha, saved, n, of = part
            sets.setdefault((sha, of), PartSet(sha, of, self._away)).add(path, name, saved, n, stat)
        elif ending in UNFINISHED:
            self._stay(path, stat, Why.ARRIVING if self._now - _saved(stat) < UNFINISHED_WAIT else Why.NOT_FINISHED)
        elif ending in GOOGLE:
            self._stay(path, stat, Why.GOOGLE_FILE)
        elif stat.st_size > kinds.MOST_BYTES:
            self._stay(path, stat, Why.TOO_LARGE)
        else:
            self.files.append(WholeFile(path, stat))


def _entries(folder):
    """{path: its stat, or the error when that cannot be asked} of what is in a folder now."""
    found = {}
    try:
        for path in folder.iterdir():
            try:
                found[path] = _stat(path)
            except OSError as error:
                found[path] = error
    except OSError:
        raise Stopped(f"the folder {folder.name} is not there or cannot be opened") from None
    return found


# ---------------------------------------------------------------------------------------------
# What is filed already


class FiledFile:
    """A file in Shopee or Lazada that some reader uses. `unsure` is the reason when this look cannot know what is in it."""

    def __init__(self, path, kind, stat, copy):
        """`path` None: it would have been filed in a dry run. `kind` None: only marketplace_own_files.py reads this name."""
        self.name, self.path, self.kind, self.stat, self.copy = copy.name, path, kind, stat, copy
        self.days = kind.days_of(copy.name) if kind else None
        self.unsure = self.content = None
        self.sha = ""

    @property
    def has_its_name(self):
        """Whether it can be read, and its name says the days that are in it. Else the readers do not use it for those days."""
        return self.content is not None and self.kind.named_days(self.content) == self.days

    def is_still(self, stat):
        """Whether it is the file that was read. Google Drive can keep less of a time than Windows does, so a second does not count."""
        return stat.st_size == self.stat.st_size and abs(stat.st_mtime - self.stat.st_mtime) < 1


class Filed:
    """The files in Shopee and Lazada, as copies on this PC. All that a look says of them is said of these copies.

    A file **counts** when it is the newest one of its kind and days, can be read, and has its proper name. Only then "you already
    have this one" is true. In a dry run it also knows what would have been filed, so both commands say the same.
    """

    def __init__(self, folder, scratch):
        self._folder, self.copies = folder, scratch / "filed"
        self._files, self._names = [], {}
        self.not_readable = []  # (platform, name, Why)
        for platform in PLATFORMS:
            (self.copies / platform).mkdir(parents=True)
            for path, stat in sorted(self._now(platform).items()):
                self._files.append(self._take(path, stat, platform))

    # --- reading the folders
    def _now(self, platform):
        """{path: stat or error} of the files that some reader uses, as they are now. It also reads which names are taken."""
        entries = {path: stat for path, stat in _entries(self._folder / platform).items() if not isinstance(stat, FileNotFoundError)}
        self._names[platform] = {path.name.lower() for path in entries}
        return {path: stat for path, stat in entries.items() if (self._kind(platform, path.name) or self._is_income(platform, path.name))
                and not (isinstance(stat, os.stat_result) and file_modes.S_ISDIR(stat.st_mode))}

    @staticmethod
    def _kind(platform, name):
        return next((kind for kind in kinds.FILES if kind.platform == platform and kind.days_of(name)), None)

    @staticmethod
    def _is_income(platform, name):
        return not name.startswith("~$") and any(fnmatch(name, pattern) for pattern in own_files.INCOME_NAMES[platform])

    def _take(self, path, stat, platform):
        file = FiledFile(path, self._kind(platform, path.name), stat, self.copies / platform / path.name)
        try:
            if isinstance(stat, OSError):
                raise stat
            file.sha = _copy(path, file.copy)
            os.utime(file.copy, ns=(stat.st_mtime_ns,) * 2)
        except OSError as error:
            file.unsure = Why.ARRIVING if isinstance(error, FileNotFoundError) else why_of(error)
            return file
        if file.kind and file.kind.look:
            try:
                file.content = file.kind.look.read(file.copy)
            except ms.StatementError as error:
                if isinstance(error, ms.NotTried):
                    file.unsure = Why.PC_PROBLEM
                else:  # it was opened and is not understood: it is damaged, and stops nothing
                    self._name(platform, file.name, kinds.why_not_read(error))
            except Exception:  # nobody planned for this one, so it does not prove that the file is damaged
                file.unsure = Why.PC_PROBLEM
        return file

    def _name(self, platform, name, why):
        if (platform, name) not in {(row[0], row[1]) for row in self.not_readable}:
            self.not_readable.append((platform, name, why))

    def look_again(self):
        """Compare the folders with the copies. What came, changed or went away since is not certain any more in this look."""
        for platform in PLATFORMS:
            now, known = self._now(platform), {file.path: file for file in self._files if file.copy.parent.name == platform and file.path}
            for path, file in known.items():
                stat = now.pop(path, None)
                if not file.unsure and not (isinstance(stat, os.stat_result) and file.is_still(stat)):
                    file.unsure = why_of(stat) if isinstance(stat, OSError) else Why.ARRIVING
            for path, stat in now.items():
                file = FiledFile(path, self._kind(platform, path.name), stat, self.copies / platform / path.name)
                file.unsure = Why.ARRIVING
                self._files.append(file)

    def finish(self):
        """The last step before the list: compare once more, name what is wrong, and take away the copies that nothing may be told from."""
        self.look_again()
        for file in self._files:
            if file.unsure and file.unsure is not Why.ARRIVING:
                self._name(file.copy.parent.name, file.name, file.unsure)
            if file.kind and self.is_unsure(file.kind) and file.path:
                file.copy.unlink(missing_ok=True)
        for platform in PLATFORMS:  # also files with other names, so that a damaged one is named
            for name, error in own_files.read_income_files(self.copies, platform)[1]:
                if error is not None:
                    self._name(platform, name, kinds.why_not_read(error) if name else Why.CONTRADICTS)

    # --- what is certain
    def is_unsure(self, kind=None):
        """Whether a file of this kind, or of any, cannot be judged in this look."""
        return any(file.unsure for file in self._files if file.kind and kind in (None, file.kind))

    def _must_be_sure(self, kind=None):
        self.look_again()
        if self.is_unsure(kind):
            raise Refused(Why.NOT_SURE)

    def shas_of(self, kind, month):
        """The sha256 of every file of a kind and month of which all counts. By it the Hub's page knows a file that need not be sent again."""
        if self.is_unsure(kind):
            return []
        return sorted({file.sha for file in self._of(kind) if file.has_its_name and file.days[0] <= month.last and file.days[1] >= month.first
                       and self._is_in(kind, file.content) and not self._is_hidden(kind, month, month)})

    def last_line(self, kind, month):
        """The last day of the month that a filed file has a line of, or None."""
        days = [day for file in self._newest(kind) if file.has_its_name for day in file.content.days if Month.of(day) == month]
        return max(days, default=None)

    def names_of(self, kind, month):
        """The names of a kind and month, also of files that could not be read."""
        return sorted(file.name for file in self._files if file.kind is kind and file.path and file.days[0] <= month.last and file.days[1] >= month.first)

    def _of(self, kind):
        return [file for file in self._files if file.kind is kind]

    def _newest(self, kind):
        """The files that the readers take: of each days the newest one."""
        here = {}
        for file in self._of(kind):
            here.setdefault(file.days, {})[file.copy] = file
        return [same_days[month_files.by_age(same_days)[-1]] for same_days in here.values()]

    def _is_hidden(self, kind, first, last):
        """Whether the readers cannot use the months from `first` to `last`, because of one file: they take all files of a month together."""
        taken = [file for file in self._newest(kind) if file.days[0] <= last.last and file.days[1] >= first.first]
        try:
            kind.look.read_together([file.copy for file in taken])
        except ms.StatementError:
            return True
        return any(file.content is None for file in taken)

    def _what_counts(self, kind):
        """(lines, days) of the files that count."""
        lines, days = Counter(), set()
        for newest in self._newest(kind):
            if newest.has_its_name:
                lines |= newest.content.lines
                days |= newest.content.days
        return lines, days

    def _is_in(self, kind, content):
        lines, days = self._what_counts(kind)
        return not content.lines - lines and content.days <= days

    def _is_of_use(self, kind, content):
        """Whether all of it counts, and no damaged file keeps the readers from the month."""
        return self._is_in(kind, content) and not self._is_hidden(kind, *kind.months_of(content))

    def has(self, sha):
        """The kind of the filed file with exactly this content, when all that is in it counts and can be read. Else None."""
        for file in self._files:
            if file.sha == sha and file.kind and file.has_its_name:
                self._must_be_sure(file.kind)
                if self._is_of_use(file.kind, file.content):
                    return file.kind
        return None

    def must_know_all(self):
        """Refused when some file could not be read: then nobody can say that something is not in."""
        self._must_be_sure()

    def compare(self, told, saved):
        """Refused when the file brings nothing new, or when it lacks lines that a file of the same days has."""
        kind, new, days = told.kind, told.content, told.kind.named_days(told.content)
        self._must_be_sure(kind)
        here, is_in = self._of(kind), self._is_in(kind, new)
        if is_in and self._is_hidden(kind, *kind.months_of(new)):
            raise Refused(Why.HIDDEN)
        if is_in and kind is kinds.STATEMENT:
            raise Refused(Why.IS_IN)
        lacks = Counter()
        for old in here:
            if old.days == days and old.has_its_name:
                lacks |= old.content.lines - new.lines
        if lacks and kind is kinds.STATEMENT:
            raise Refused(Why.OTHER_TOTAL)
        if lacks:  # what it lacks can also be in a file that does not count: then a full download puts it right
            raise Refused(Why.HAS_LESS if is_in and not lacks - self._what_counts(kind)[0] else Why.HAS_OTHER)
        if is_in:
            raise Refused(Why.IS_IN)
        if any(saved <= _saved(old.stat) for old in here if old.days == days):  # of the same days the readers take the newest
            raise Refused(Why.IS_OLDER)
        try:
            kind.look.read_together([*(old.copy for old in here if old.content), told.path])
        except ms.StatementError:
            raise Refused(Why.CONTRADICTS) from None

    # --- filing
    def free_place(self, told):
        """The path with the first name that nobody has yet, the plain one before all."""
        for copy in range(MOST_COPIES + 1):
            if (name := told.name(copy)).lower() not in self._names[told.kind.platform]:
                return self._folder / told.kind.platform / name
        raise Refused(Why.NO_NAME_LEFT)

    def add(self, told, target, file, is_moved):
        """A file that was filed now, or in a dry run would have been."""
        copy = self.copies / told.kind.platform / target.name if is_moved else told.path.with_name(target.name)
        shutil.copyfile(told.path, copy)
        os.utime(copy, (file.saved.replace(tzinfo=SGT).timestamp(),) * 2)
        added = FiledFile(target if is_moved else None, told.kind, copy.stat(), copy)
        added.content, added.sha = told.content, file.sha
        self._files.append(added)


# ---------------------------------------------------------------------------------------------
# The desk


class Log:
    """What is moved, in the private work folder: enough to put a file back by hand. The row comes first: no row, no move."""

    def __init__(self, folder, now):
        self._path, self._now = folder / LOG_FILE, now

    def write(self, name, place, sha):
        try:
            is_new = not self._path.exists()
            with open(self._path, "a", newline="", encoding="utf-8") as handle:
                rows = csv.writer(handle)
                if is_new:
                    rows.writerow(("at", "name before", "place", "sha256"))
                rows.writerow((f"{self._now:%Y-%m-%d %H:%M:%S}", shown(name), place, sha))
        except OSError:  # not the person's file is in use, but ours
            raise RuntimeError("the log cannot be written") from None


class Desk:
    """One look at the upload folder. With a `log` it moves what fits; without one it only says so."""

    def __init__(self, settings, now, settle, scratch, log=None):
        self._settings, self._now, self._scratch, self._log = settings, now, scratch, log
        self.filed = Filed(settings.folder, scratch)
        self.placed = []  # (name, place)
        self.put_away = []  # names of files that did not count, whose parts left the upload folder
        folder = UploadFolder(settings.upload, settings.folder / AWAY, now, settle)
        self.loose = folder.stays  # (Entry or PartSet, Refused)
        fits = [(file, told) for n, file in enumerate(folder.files) if (told := self._try(file, lambda file=file, n=n: self._tell(file, n)))]
        # The fuller of two files first: then the other one is told as such, whatever their names.
        for file, told in sorted(fits, key=lambda pair: (-pair[1].content.lines.total(), pair[0].name)):
            self._try(file, lambda file=file, told=told: self._file(file, told))
        self.filed.finish()
        self.loose = [row for file, why in self.loose if (row := self._still(file, why)) and not self._leaves(*row)]

    def _still(self, file, why):
        """A reason counts only for the files that were looked at: one that somebody replaced since is on its way again."""
        looks = [(seen, seen.look_again()) for seen in file.seen]
        file.seen = [seen for seen, look in looks if look != "gone"]
        if not file.seen:
            return None
        if any(look == "changed" for _, look in looks):
            return file, Refused(Why.ARRIVING)
        return file, Refused(Why.NOT_SURE) if why.why in SAYS_WHAT_IS_IN and self.filed.is_unsure(why.kind) else why

    def _leaves(self, file, why):
        """Whether the parts of a file that does not count go now. A part that cannot be moved stays, and is on the list as before."""
        if not isinstance(file, PartSet) or why.why not in kinds.NOT_KEPT or self._now - file.came < SHOWN_FOR:
            return False
        if self._log:
            try:
                file.after()
            except OSError:
                return False
        self.put_away.append(file.name)
        return True

    def _try(self, file, action):
        """An error while a file is looked at means that it is not moved, and that it is on the list."""
        try:
            return action()
        except Stopped:
            raise
        except Refused as why:
            self.loose.append((file, why))
        except FileNotFoundError:
            self.loose.append((file, Refused(Why.ARRIVING)))  # mostly a person took it away: then _still() drops it
        except Exception as error:
            self.loose.append((file, Refused(why_of(error))))
        return None

    def _tell(self, file, n):
        scratch = self._scratch / str(n)
        scratch.mkdir()
        if isinstance(file, PartSet) and (kind := self.filed.has(file.sha)):
            return self._put_away(file, kind)
        try:
            file.take(scratch, self._now)
        except Refused as why:
            if why.why is Why.PARTS_MISSING:  # or the file is in, and the others are put away already
                self.filed.must_know_all()
            raise
        told = kinds.tell(file.source, self._settings.shop, scratch)
        self._check_month(told, file.saved)
        return told

    def _check_month(self, told, saved):
        first, last = told.kind.named_days(told.content)
        month = Month.of(last)
        why = None
        if last < self._settings.first_month.first:
            why, month = Why.BEFORE_THE_LIST, self._settings.first_month
        elif min(saved, self._now).date() <= month.last:
            why = Why.NOT_OVER if saved.year >= NO_DATE_BEFORE else Why.NO_DATE
        if why:
            raise Refused(why, told.kind, first, last, month=f"{month.first:%B %Y}")

    def _file(self, file, told):
        if isinstance(file, PartSet) and (kind := self.filed.has(file.sha)):
            return self._put_away(file, kind)
        try:
            self.filed.compare(told, file.saved)
        except Refused as why:
            if why.why is not Why.NOT_SURE:  # that one says nothing about this file, so no row may show it as a wrong one
                why.kind, (why.first, why.last) = told.kind, told.kind.named_days(told.content)
            raise
        target = self.filed.free_place(told)
        place = f"{told.kind.platform}/{target.name}"
        if self._log:
            self._log.write(file.name, place, file.sha)
            try:
                file.place(target)
            except FileExistsError:  # somebody put a file there this moment, and it can be a fuller one. Else the PC refuses for good
                raise Refused(Why.NOT_SURE if os.path.lexists(target) else Why.PC_PROBLEM) from None
        self.placed.append((file.name, place))
        self.filed.add(told, target, file, is_moved=bool(self._log))
        if self._log:
            self._after(file, told.kind)
        return None

    def _put_away(self, file, kind):
        if not self._log:
            raise Refused(Why.PARTS_LEFT_OVER, kind)
        self._after(file, kind)

    @staticmethod
    def _after(file, kind):
        """The file itself is in. Parts that another program has are put away at the next look; anything else is looked into."""
        try:
            file.after()
        except OSError as error:
            why = why_of(error)
            raise Refused(Why.PARTS_LEFT_OVER if why is Why.IN_USE else why, kind) from None

    @property
    def not_known_yet(self):
        """[(code of the kind, day it was saved)] of the files in the upload folder that wait until the job knows their form."""
        return [(why.kind.code, file.saved.date()) for file, why in self.loose if why.why is Why.NOT_KNOWN_YET]

    @property
    def exit_code(self):
        loose, filed = {why.why for _, why in self.loose}, {why for *_, why in self.filed.not_readable}
        return 2 if WRONG_ON_THE_PC & (loose | filed) else 1 if loose - NOTHING_TO_DO or filed else 0


# ---------------------------------------------------------------------------------------------
# The list for the Hub. dashboards/hub/hub_inputs.js reads it: the head of that file is the one home of its form.

NOT_YET, MISSING, LEFT_OUT, WRONG_FILE = "not_yet", "missing", "left_out", "wrong_file"
CHECKED, WAITS, DAYS_MISSING, NEW_LINE, CANNOT_READ, DIFFERS = "checked", "waits", "days_missing", "new_line", "cannot_read", "does_not_add_up"
NOT_CHECKED = "not_checked"
STATUS = {
    NOT_YET: "Not yet, from {day}", MISSING: "Missing", LEFT_OUT: "Left out on purpose", WRONG_FILE: "Wrong file", CHECKED: "In, checked",
    WAITS: "In, waits for {labels}", DAYS_MISSING: "Days missing: {days}", NEW_LINE: "In, not checked: new kind of line", CANNOT_READ: "In, cannot be read",
    DIFFERS: "Does not add up", NOT_CHECKED: "In, not checked"}
# Which files each check of a month compares. A file is "In, checked" only when all of its checks say OK.
USES = {
    month_files.STATEMENT: (kinds.STATEMENT, kinds.BALANCE), month_files.BY_DAY: (kinds.INCOME, kinds.BALANCE), month_files.ORDERS: (kinds.INCOME,),
    month_files.WALLET: (kinds.BALANCE,), month_files.SETTLED: (kinds.REPORT, kinds.MY_BALANCE)}
NEEDS = {month_files.BY_DAY: (kinds.STATEMENT,)}  # the last day of the month counts only when the statement agrees
_DATA = {kinds.STATEMENT.code: "shopee_statement", kinds.INCOME.code: "shopee_income", kinds.BALANCE.code: "shopee_balances",
         kinds.REPORT.code: "lazada_income", kinds.MY_BALANCE.code: "lazada_balances"}


def days_text(first, last):
    """Such as "1 to 31 Dec 2026", as short as it can be."""
    if first == last:
        return f"{last.day} {last:%b %Y}"
    start = f"{first.day}" if (first.year, first.month) == (last.year, last.month) else f"{first.day} {first:%b}" if first.year == last.year else f"{first.day} {first:%b %Y}"
    return f"{start} to {last.day} {last:%b %Y}"


TOGETHER = "Two of these files say different things about an order, so none of them can be used. Leave them there and tell the owner."


def _which(seen):
    """How the page finds a file in Google Drive: its id and the time of its last change. Without an id it says neither."""
    return {"id": seen.id, "changed": f"{seen.saved:%Y-%m-%dT%H:%M:%S}+08:00" if seen.id else ""}


def _words(file, why):
    """The reason for a person. The parts of a file have long names that nobody should look for: they go by themselves."""
    if not file.parts or why.why not in kinds.NOT_KEPT - {Why.PARTS_MISSING, Why.CHECKSUM_WRONG}:  # of those two the file has to be sent again
        return why.words
    said = " ".join(text for text in re.split(r"(?<=\.) ", why.words) if "delete" not in text)
    return f"{said} You need not delete it: it leaves this folder by itself after {SHOWN_FOR.days} days."


class MonthRows:
    """The five files of one month as the Hub shows them. The checks are those of marketplace_month_files.py."""

    def __init__(self, month, settings, today, loose, filed):
        """`loose`: the desk's list. The wrong file that a row names is taken out of it, because the page wants each file once. One in parts
        is many files, so its parts stay in it, and the row says only whose parts they are."""
        self._month, self._settings, self._today, self._loose, self._filed = month, settings, today, loose, filed
        self._folder = month_files.MonthFolder(filed.copies, month)
        self._data = self._folder.read()
        self._checks = {check.name: check.status for check in month_files.MonthCheck(month, self._data).checks}

    def rows(self):
        return [self._row(kind) for kind in kinds.FILES]

    def _row(self, kind):
        names, facts, wrong = self._names(kind), {}, None
        if names and self._filed.is_unsure(kind):
            status = NOT_CHECKED
        elif names:
            status, facts = self._of_filed(kind)
        else:
            due = self._month.last + timedelta(days=MISSING_FROM)
            if (str(self._month), kind.code) in self._settings.left_out:
                status = LEFT_OUT
            elif self._today < due:
                status, facts = NOT_YET, {"day": days_text(due, due)}
            else:
                wrong = self._take_wrong(kind)
                status = WRONG_FILE if wrong else MISSING
        row = {"kind": kind.code, "name": kind.label, "platform": kind.platform, "status": status, "words": STATUS[status].format(**facts), "why": "",
               "choose": days_text(*kind.days_to_choose(self._month)), "address": kind.address, "path": kind.where, "waits": kind.waits, "file": " and ".join(names),
               "sha256": self._filed.shas_of(kind, self._month) if names else []}
        if wrong:
            file, why = wrong
            row.update(file=shown(file.name), why=f"{shown(file.name)}: {_words(file, why)}", **(_whose(file) if file.parts else _which(file.seen[0])))
        elif status == WAITS and kind is kinds.REPORT and (last := self._filed.last_line(kind, self._month)) and last < self._month.last:
            # Nobody can tell an early export that was saved again from a month without a line on its last days, before My Balance is in.
            row["why"] = f"Its last line is of {kinds.text_of(last)}. If Lazada paid something after that day, export the whole month again."
        return row

    def _take_wrong(self, kind):
        """A file of this kind and month in the upload folder that cannot count."""
        for row in self._loose:
            file, why = row
            if why.kind and why.kind.code == kind.code and why.first and why.first <= self._month.last and why.last >= self._month.first:
                if not file.parts:
                    self._loose.remove(row)
                return row
        return None

    def _names(self, kind):
        if self._filed.is_unsure(kind):
            return self._filed.names_of(kind, self._month)
        try:
            return [path.name for path in self._folder.paths(kind)]
        except month_files.NotThere:  # any other error means that nobody can say what is missing: then there is no list
            return []

    def _of(self, kind):
        return getattr(self._data, _DATA[kind.code])

    def _own_fault(self, kind):
        """(status, facts) of what is wrong with this file by itself, or None."""
        if isinstance(self._of(kind), ms.StatementError):
            return CANNOT_READ, {}
        if days := self._days_missing(kind):
            return DAYS_MISSING, {"days": ", ".join(days_text(*stretch) for stretch in days)}
        return (NEW_LINE, {}) if self._has_new_line(kind) else None

    def _of_filed(self, kind):
        """(status, facts for its words). Whatever is not certain is not "In, checked"."""
        if isinstance(self._of(kind), ms.NotTried):
            return NOT_CHECKED, {}
        checks = {name: files for name, files in USES.items() if kind.code in {one.code for one in files}}
        found = {self._checks[name] for name in checks}
        if month_files.DIFFERENT in found:
            return DIFFERS, {}
        if fault := self._own_fault(kind):
            return fault
        if found == {month_files.OK}:
            return CHECKED, {}
        partners = {one.code: one for name, files in checks.items() for one in (*files, *NEEDS.get(name, ())) if one.code != kind.code}
        labels = [one.label for one in partners.values() if self._own_fault(one)]  # a missing file cannot be read either
        return (WAITS, {"labels": " and ".join(labels)}) if labels else (NOT_CHECKED, {})

    def _days_missing(self, kind):
        data, first, last = self._of(kind), self._month.first, self._month.last
        if isinstance(data, ms.Statement):
            return data.missing_days(first, last)
        return ms.missing_days([one.period for one in data], first, last) if isinstance(data, list) else []

    def _has_new_line(self, kind):
        data = self._of(kind)
        if isinstance(data, list):
            return any(line.what == ms.UNKNOWN and Month.of(line.day) == self._month for one in data for line in one.entries)
        if kind.code == kinds.REPORT.code:
            return bool(self._data.lazada_unknown)
        return any(Month.of(line.day) == self._month for line in getattr(data, "unknown", ()))


def _whose(file):
    """The parts of one file: how many are here, and of which file. No id, as each part has its own."""
    return {"id": "", "changed": "", "parts": {**file.parts, "sha256": file.sha}}


def _loose_rows(loose):
    """One line for each file in the upload folder that is on no row of a month, so also for each part."""
    for file, why in loose:
        for seen in file.seen:
            row = {"name": shown(file.name), "code": why.why.state.value, "words": _words(file, why), **(_whose(file) if file.parts else {}), **_which(seen), "reason": why.why.code}
            yield row


def file_list(settings, now, desk):
    """What marketplace_files.json holds."""
    _no_id_twice(desk.loose)
    loose, months, month = sorted(desk.loose, key=lambda row: row[0].name), [], settings.first_month
    while month.first <= now.date():
        months.append({"month": str(month), "files": MonthRows(month, settings, now.date(), loose, desk.filed).rows()})
        month = Month.of(month.last + timedelta(days=1))
    order = lambda row: (PLATFORMS.index(row[0]), row[1])  # noqa: E731
    return {
        "schema": LIST_SCHEMA, "looked_at": f"{now:%Y-%m-%dT%H:%M:%S}+08:00", "folder": {"id": settings.folder_id, "name": settings.upload.name, "link": settings.link},
        "takes": {"endings": sorted({ending for kind in kinds.FILES for ending in kind.endings}), "most_bytes": kinds.MOST_BYTES},
        "months": months, "loose": list(_loose_rows(loose)),
        "not_readable": [{"platform": platform, "name": shown(name), "code": why.state.value, "reason": why.code, "words": why.value[1] if name else TOGETHER} for platform, name, why in sorted(desk.filed.not_readable, key=order)]}


def _no_id_twice(loose):
    """The page refuses a whole list that has one id twice. So an id that does not tell two files apart counts as none."""
    every = [seen for file, _ in loose for seen in file.seen]
    count = Counter(seen.id for seen in every)
    for seen in every:
        if count[seen.id] > 1:
            seen.id = ""


def write_list(path, raw):
    """Write over the list in place, as a rename would leave a second file in Google Drive, and read it back."""
    data = (json.dumps(raw, indent=1) + "\n").encode("utf-8")
    try:
        if path.exists():
            _write_in_place(path, data)
        else:
            with open(path, "xb") as handle:
                handle.write(data)
        same = _patiently(path.read_bytes) == data
    except OSError:
        same = False
    if not same:
        raise Stopped(f"{path.name} could not be written. What was filed stays filed; the next run writes the list again")


# ---------------------------------------------------------------------------------------------
# The command


def _screen(desk, raw, acts):
    for name, place in desk.placed:
        yield f"  {'FILED' if acts else 'WOULD FILE'}  {shown(name)} -> {place}"
    for name in desk.put_away:
        yield f"  {'PUT AWAY' if acts else 'WOULD PUT AWAY'}  {shown(name)}: it did not count, and has been here for {SHOWN_FOR.days} days"
    for file, why in sorted(desk.loose, key=lambda row: row[0].name):
        yield f"  STAYS       {shown(file.name)}: {_words(file, why)}"
    for row in raw["not_readable"]:
        yield f"  NOT READ    {row['platform']}/{row['name'] or 'the income files together'}: {row['words']}"
    for month in raw["months"][::-1]:
        yield month["month"] + ("" if acts else ", as it is now")
        for row in month["files"]:
            yield f"  {row['name']}: {row['words']}"
    if not acts:
        yield "Nothing was changed: this was only a look"


def _say(line, stream):
    """Print a line also where its letters do not exist: a file name can be in any language. A program without a window has no stream."""
    if stream is None:
        return
    encoding = stream.encoding or "utf-8"
    print(line.encode(encoding, "backslashreplace").decode(encoding), file=stream)


@contextlib.contextmanager
def _working_copies(settings, acts):
    """A folder in the temp folder of this PC for the copies that a look works on. They have user names of buyers, so none may stay.

    One that was ended by force cannot clean up. The next one does: a run what a run left, as no other is going then (RunLock), and both
    what a look left more than an hour ago. It is not in the work folder, because that one is in the backup, and these copies must not
    get there.
    """
    home = Path(tempfile.gettempdir()) / f"xb-file-desk-{hashlib.sha256(str(settings.work).lower().encode()).hexdigest()[:12]}"
    home.mkdir(exist_ok=True)
    for old in home.iterdir():
        with contextlib.suppress(OSError):
            if acts if old.name.startswith("run-") else time.time() - old.stat().st_mtime > LONGEST_LOOK:
                shutil.rmtree(old, ignore_errors=True)
    with tempfile.TemporaryDirectory(prefix="run-" if acts else "look-", dir=home, ignore_cleanup_errors=True) as scratch:
        yield Path(scratch)


def one_look(settings, now, settle, acts):
    """(the Desk, the list for the Hub). The caller holds the RunLock when it acts."""
    settings.check_first_month(now.date())
    if not ms._pdf_program():  # else a good statement would be called one that cannot be read
        raise Stopped("the program pdftotext is not on this PC. It comes with Git for Windows")
    with _working_copies(settings, acts) as scratch:
        desk = Desk(settings, now, settle, scratch, Log(settings.work, now) if acts else None)
        raw = file_list(settings, now, desk)
    for line in _screen(desk, raw, acts):
        _say(line, sys.stdout)
    if acts:
        write_list(settings.hub_file, raw)
    return desk, raw


def settle():
    """The time between the two readings of the upload folder that tell a file that still grows."""
    time.sleep(2)


def main(argv=None, now=lambda: datetime.now(SGT).replace(tzinfo=None), settle=settle):
    parser = argparse.ArgumentParser(description="Tell, name and file the monthly files of Shopee and Lazada.")
    parser.add_argument("command", choices=("look", "run"), help="look: only say what would be done; run: do it and write the list for the Hub")
    parser.add_argument("--settings", required=True, help="the private settings file")
    args = parser.parse_args(argv)
    try:
        settings = Settings.load(args.settings)
        if args.command == "look":
            return one_look(settings, now(), settle, acts=False)[0].exit_code
        if not settings.work.is_dir():
            raise Stopped("the work folder is not there")
        with RunLock(settings.work):
            return one_look(settings, now(), settle, acts=True)[0].exit_code
    except (Stopped, ms.StatementError) as error:
        _say(f"Stopped: {error}", sys.stderr)
    except JobError:
        _say("Stopped: another run is still going", sys.stderr)
    except Exception as error:  # its own words can hold a word of a file
        _say(f"Stopped: something went wrong on this PC ({type(error).__name__})", sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
