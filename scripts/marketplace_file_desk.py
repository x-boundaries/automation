"""The file desk: tells the monthly files of Shopee and Lazada by their content, gives them their proper name and files them.

A person puts the files into one upload folder, under any name. `look` says what the desk would do and changes nothing. `run`
does it, and writes the list that the Hub shows. See docs/marketplace_month_files.md, part 4.

    python scripts/marketplace_file_desk.py look --settings C:/private/marketplace_file_desk.json
    python scripts/marketplace_file_desk.py run --settings C:/private/marketplace_file_desk.json

What always holds:

- A person's file is moved once, from the upload folder to Shopee or Lazada, or not touched. Nothing is deleted or written over.
- Only a file that is certain is moved (marketplace_file_kinds.py). Every other one stays and is on the list with a reason.
- Nothing is remembered between two looks. Each one tells everything from the folders, so a stop at any moment loses nothing.
- A large file comes from the Hub's page in parts (`part_name`). The desk joins them, checks the sha256 of the whole, files the
  file, and then moves the parts into the folder "Joined parts" beside the upload folder.
- No buyer, order, account number or amount is in the list, the log or on the screen. Google Drive's id of a file is in the list only.

Exit codes: 0 done, 1 a person has to look at a file, 2 stopped, or something went wrong on this PC.
"""

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timedelta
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
MISSING_FROM = 3  # the day of the next month from which a file counts as missing: Lazada pays for the last day one day later
NOT_OURS = re.compile(r"desktop\.ini|thumbs\.db|\.ds_store|~\$.*|\.~lock\..*", re.I)
UNFINISHED = (".tmp", ".crdownload", ".part", ".partial", ".download", ".opdownload")
GOOGLE = (".gsheet", ".gdoc", ".gslides", ".gform", ".gdraw")
NOTHING_TO_DO = {Why.ARRIVING, Why.IN_USE, Why.PARTS_ARRIVING, Why.PARTS_LEFT_OVER}  # the next look goes on by itself


class Stopped(Exception):
    """Nothing can be judged. The last good list stays as it is."""


# ---------------------------------------------------------------------------------------------
# Names

PART_ENDING = ".xbpart"
_PART = re.compile(rf"(?P<name>.+)\.(?P<sha>[0-9a-f]{{64}})\.(?P<n>\d{{1,2}})-of-(?P<of>\d{{1,2}}){kinds.COPY}{re.escape(PART_ENDING)}", re.S)
_DAY = r"(?<!\d)20\d\d(-?)(?:0[1-9]|1[0-2])\2(?:0[1-9]|[12]\d|3[01])(?!\d)"
_PRIVATE = re.compile(rf"({_DAY})|[^\s@]+@[^\s@]+|\d(?:[ -]?\d){{6,}}")


def part_name(name, sha256, n, of):
    """The name of part `n` of `of`, as the Hub's page gives it. `sha256` is the one of the whole file, in small letters."""
    return f"{name[:60]}.{sha256}.{n}-of-{of}{PART_ENDING}"


def shown(name):
    """A file name without what could be the number of an order, an account or a phone, or an email address. Days stay."""
    return _PRIVATE.sub(lambda found: found[1] or "...", name)


def drive_id(path):
    """Google Drive's own id of a file or folder, or "" while there is none, as for one that is still being sent. Never a guess."""
    try:
        with open(f"{path}:user.drive.id", encoding="ascii") as handle:
            found = handle.read().strip()
    except (OSError, ValueError):
        return ""
    return "" if found.startswith("local") else found


def _sha(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _saved(stat):
    return datetime.fromtimestamp(stat.st_mtime, SGT).replace(tzinfo=None)


def move_to_new_name(source, target):
    """Move a file, and never onto one that is there: then FileExistsError, and both stay."""
    if os.name == "nt":
        os.rename(source, target)  # Windows refuses a name that is taken
    else:
        os.link(source, target)
        os.unlink(source)


# ---------------------------------------------------------------------------------------------
# Settings


class Settings:
    KEYS = {"schema", "marketplace_folder", "upload_folder", "hub_file", "work_folder", "shopee_shop", "first_month", "left_out", "folder_link"}

    def __init__(self, raw):
        for key in sorted(self.KEYS ^ (set(raw) - {"notes"})):
            self._need(False, key)
        self._need(raw["schema"] == SETTINGS_SCHEMA, "schema")
        self.folder, self.upload, self.hub_file, self.work = (self._path(raw, key) for key in ("marketplace_folder", "upload_folder", "hub_file", "work_folder"))
        self._need(self.upload.parent == self.folder and self.upload.name not in (*PLATFORMS, AWAY), "upload_folder")  # in the same shared drive, so a move is only a new place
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

    @classmethod
    def load(cls, path):
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raw = None
        if not isinstance(raw, dict):
            raise Stopped("the settings cannot be read")
        return cls(raw)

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
        self.path, self.saved, self._is_folder = path, _saved(stat), path.is_dir()
        self.id = drive_id(path)

    def look_again(self):
        """"gone", "changed" (then with its new time) or "same"."""
        try:
            saved = _saved(self.path.stat())
        except OSError:
            return "gone"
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
        self.path = self.source = path
        self.sha = _sha(path)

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
        self.seen, self._paths = [], {}  # number -> its files: Google Drive can keep two of one name
        self.saved = datetime.min

    def add(self, path, name, n, stat):
        self.name = self.name or name
        self.seen.append(Seen(path, stat))
        self._paths.setdefault(n, []).append(path)
        self.saved = max(self.saved, self.seen[-1].saved)

    @property
    def parts(self):
        return {"have": len(self._paths), "of": self.of}

    def join(self, scratch, now):
        """Put the whole file into `scratch`, a folder on this PC, or say why that is not possible."""
        if len(self._paths) < self.of:
            raise Refused(Why.PARTS_ARRIVING if now - self.saved < PARTS_WAIT else Why.PARTS_MISSING, **self.parts)
        first = [self._paths[n][0] for n in range(1, self.of + 1)]
        if sum(path.stat().st_size for path in first) > kinds.MOST_BYTES:
            raise Refused(Why.TOO_LARGE)
        self.source = scratch / "joined"
        with open(self.source, "wb") as whole:
            for path in first:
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
        for path in [path for paths in self._paths.values() for path in paths]:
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
        before = self._list(folder)
        settle()
        after = self._list(folder)
        sets = {}
        for path, stat in sorted(after.items()):
            if path.is_dir():
                self._stay(path, stat, Why.FOLDER)
            elif NOT_OURS.fullmatch(path.name):
                continue
            elif path not in before or (before[path].st_size, before[path].st_mtime_ns) != (stat.st_size, stat.st_mtime_ns):
                self._stay(path, stat, Why.ARRIVING)
            else:
                self._sort(path, stat, sets)
        self.files += sets.values()

    def _stay(self, path, stat, why):
        self.stays.append((Entry(path, stat), Refused(why)))

    def _sort(self, path, stat, sets):
        ending = path.suffix.lower()
        if ending == PART_ENDING:
            part = _PART.fullmatch(path.name)
            if not part or not 1 <= int(part["n"]) <= int(part["of"]):
                self._stay(path, stat, Why.PART_NAME)
                return
            key = part["sha"], int(part["of"])
            sets.setdefault(key, PartSet(*key, self._away)).add(path, part["name"], int(part["n"]), stat)
        elif ending in UNFINISHED:
            self._stay(path, stat, Why.ARRIVING if self._now - _saved(stat) < UNFINISHED_WAIT else Why.NOT_FINISHED)
        elif ending in GOOGLE:
            self._stay(path, stat, Why.GOOGLE_FILE)
        elif stat.st_size > kinds.MOST_BYTES:
            self._stay(path, stat, Why.TOO_LARGE)
        else:
            self._open(path, stat)

    def _open(self, path, stat):
        try:
            self.files.append(WholeFile(path, stat))
        except FileNotFoundError:
            pass  # a person took it away: nothing to say
        except PermissionError:
            self._stay(path, stat, Why.IN_USE)
        except OSError:
            self._stay(path, stat, Why.PC_PROBLEM)

    @staticmethod
    def _list(folder):
        found = {}
        try:
            for path in folder.iterdir():
                try:
                    found[path] = path.stat()
                except FileNotFoundError:
                    continue
        except OSError:
            raise Stopped(f"the folder {folder.name} is not there or cannot be opened") from None
        return found


# ---------------------------------------------------------------------------------------------
# What is filed already


class FiledFile:
    def __init__(self, days, path, saved, content):
        self.days, self.path, self.saved, self.content = days, path, saved, content


class Filed:
    """The files in Shopee and Lazada. In a dry run it also knows what would have been filed, so both commands say the same."""

    def __init__(self, folder):
        self._folder, self._read, self._shas = folder, {}, None
        self._names, self._paths = {}, {}
        for platform in PLATFORMS:
            try:
                self._paths[platform] = sorted(path for path in (folder / platform).iterdir() if path.is_file())
                self._names[platform] = {path.name.lower() for path in (folder / platform).iterdir()}
            except OSError:
                raise Stopped(f"the folder {platform} is not there or cannot be opened") from None
        self.not_readable = []  # (platform, name, Why)

    def of(self, kind):
        """The files whose name says this kind. One that cannot be read has no content."""
        if kind.code not in self._read:
            found = self._read[kind.code] = []
            for path in self._paths[kind.platform]:
                if (days := kind.days_of(path.name)) and kind.look:
                    found.append(FiledFile(days, path, _saved(path.stat()), self._content(kind, path)))
        return self._read[kind.code]

    def _content(self, kind, path):
        try:
            return kind.look.read(path)
        except Exception as error:  # whatever is wrong with it, it is named and stops nothing
            self._name(kind.platform, path.name, kinds.why_not_read(error))
            return None

    def _name(self, platform, name, why):
        if (platform, name) not in {(row[0], row[1]) for row in self.not_readable}:
            self.not_readable.append((platform, name, why))

    def look_at_all(self):
        """Read every file that a reader uses, also those with other names (marketplace_own_files.py), so that a damaged one is named."""
        for kind in kinds.FILES:
            self.of(kind)
        for platform in PLATFORMS:
            for name, error in own_files.read_income_files(self._folder, platform)[1]:
                if error is not None:
                    self._name(platform, name, kinds.why_not_read(error) if name else Why.CONTRADICTS)

    def has(self, sha):
        """Whether a file with exactly this content is in."""
        if self._shas is None:
            self._shas = {_sha(path) for paths in self._paths.values() for path in paths}
        return sha in self._shas

    def compare(self, told, saved):
        """Refused when the file brings nothing new, or when lines of the same days would no longer count."""
        new, days = told.content, told.kind.named_days(told.content)
        here = self.of(told.kind)
        for old in (one for one in here if one.days == days):
            if old.content and old.content.lines - new.lines:
                other = Why.OTHER_TOTAL if told.kind is kinds.STATEMENT else Why.HAS_OTHER
                raise Refused(Why.HAS_LESS if not new.lines - old.content.lines else other)
        lines, covered = Counter(), set()
        for old in (one for one in here if one.content):
            lines |= old.content.lines
            covered |= old.content.days
        if not new.lines - lines and new.days <= covered:
            raise Refused(Why.IS_IN)
        if any(saved <= one.saved for one in here if one.days == days):  # of the same days the readers take the newest
            raise Refused(Why.IS_OLDER)
        try:
            told.kind.look.read_together([*(one.path for one in here if one.content), told.path])
        except ms.StatementError:
            raise Refused(Why.CONTRADICTS) from None

    def free_places(self, told):
        """The path for each name that nobody has yet, the plain one first."""
        for copy in range(MOST_COPIES + 1):
            if (name := told.name(copy)).lower() not in self._names[told.kind.platform]:
                yield self._folder / told.kind.platform / name

    def add(self, told, target, file):
        self.of(told.kind).append(FiledFile(told.kind.named_days(told.content), told.path, file.saved, told.content))
        self._names[told.kind.platform].add(target.name.lower())
        if self._shas is not None:
            self._shas.add(file.sha)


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
        self.filed = Filed(settings.folder)
        self.placed = []  # (name, place)
        folder = UploadFolder(settings.upload, settings.folder / AWAY, now, settle)
        self.loose = folder.stays  # (Entry or PartSet, Refused)
        fits = [(file, told) for n, file in enumerate(folder.files) if (told := self._try(file, lambda file=file, n=n: self._tell(file, n)))]
        # The fuller of two files first: then the other one is told as such, whatever their names.
        for file, told in sorted(fits, key=lambda pair: (-pair[1].content.lines.total(), pair[0].name)):
            self._try(file, lambda file=file, told=told: self._file(file, told))
        self.loose = [row for file, why in self.loose if (row := self._still(file, why))]

    @staticmethod
    def _still(file, why):
        """A reason counts only for the file that was looked at: one that somebody replaced since is on its way again."""
        looks = [(seen, seen.look_again()) for seen in file.seen]
        file.seen = [seen for seen, look in looks if look != "gone"]
        if not file.seen:
            return None
        return file, Refused(Why.ARRIVING) if any(look == "changed" for _, look in looks) else why

    def _try(self, file, action):
        """An error while a file is looked at means that it is not moved, and that it is on the list."""
        try:
            return action()
        except Refused as why:
            self.loose.append((file, why))
        except FileNotFoundError:
            pass  # a person took it away: nothing to say
        except PermissionError:
            self.loose.append((file, Refused(Why.IN_USE)))
        except Exception:
            self.loose.append((file, Refused(Why.PC_PROBLEM)))
        return None

    def _tell(self, file, n):
        scratch = self._scratch / str(n)
        scratch.mkdir()
        if isinstance(file, PartSet):
            if self.filed.has(file.sha):
                return self._put_away(file)
            file.join(scratch, self._now)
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
            why = Why.NOT_OVER
        if why:
            raise Refused(why, told.kind, first, last, month=f"{month.first:%B %Y}")

    def _file(self, file, told):
        if isinstance(file, PartSet) and self.filed.has(file.sha):
            return self._put_away(file)
        try:
            self.filed.compare(told, file.saved)
        except Refused as why:
            why.kind, (why.first, why.last) = told.kind, told.kind.named_days(told.content)
            raise
        for target in self.filed.free_places(told):
            place = f"{told.kind.platform}/{target.name}"
            if self._log:
                try:
                    self._log.write(file.name, place, file.sha)
                    file.place(target)
                except FileExistsError:
                    continue
            self.placed.append((file.name, place))
            self.filed.add(told, target, file)
            if self._log:
                self._after(file)
            return None
        raise Refused(Why.NO_NAME_LEFT)

    def _put_away(self, file):
        if not self._log:
            raise Refused(Why.PARTS_LEFT_OVER)
        self._after(file)

    def _after(self, file):
        try:
            file.after()
        except OSError:  # the file itself is in; the next look puts the rest away
            raise Refused(Why.PARTS_LEFT_OVER) from None

    @property
    def exit_code(self):
        found = {why.why for _, why in self.loose}
        return 2 if Why.PC_PROBLEM in found else 1 if found - NOTHING_TO_DO or self.filed.not_readable else 0


# ---------------------------------------------------------------------------------------------
# The list for the Hub. dashboards/hub/hub_inputs.js reads it: the head of that file is the one home of its form.

NOT_YET, MISSING, LEFT_OUT, WRONG_FILE = "not_yet", "missing", "left_out", "wrong_file"
CHECKED, WAITS, DAYS_MISSING, NEW_LINE, CANNOT_READ, DIFFERS = "checked", "waits", "days_missing", "new_line", "cannot_read", "does_not_add_up"
NOT_CHECKED = "not_checked"  # the page does not know this one, and says "Not known, being looked into"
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


def _which(seen):
    """How the page finds a file in Google Drive: its id and the time of its last change. Without an id it says neither."""
    return {"id": seen.id, "changed": f"{seen.saved:%Y-%m-%dT%H:%M:%S}+08:00" if seen.id else ""}


class MonthRows:
    """The five files of one month as the Hub shows them. The checks are those of marketplace_month_files.py."""

    def __init__(self, month, settings, today, loose):
        """`loose`: the desk's list. The wrong file that a row names is taken out of it, because the page wants each file once."""
        self._month, self._settings, self._today, self._loose = month, settings, today, loose
        self._folder = month_files.MonthFolder(settings.folder, month)
        self._data = self._folder.read()
        self._checks = {check.name: check.status for check in month_files.MonthCheck(month, self._data).checks}

    def rows(self):
        return [self._row(kind) for kind in kinds.FILES]

    def _row(self, kind):
        names, facts, wrong = self._names(kind), {}, None
        if names:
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
               "choose": days_text(*kind.days_to_choose(self._month)), "address": kind.address, "path": kind.where, "waits": kind.waits, "file": " and ".join(names)}
        if wrong:
            file, why = wrong
            row.update(file=shown(file.name), why=f"{shown(file.name)}: {why.words}", **_which(file.seen[0]))
        return row

    def _take_wrong(self, kind):
        """A file of this kind and month in the upload folder that cannot count. One in parts is many files, so it stays in the other list."""
        for row in self._loose:
            file, why = row
            if why.kind and why.kind.code == kind.code and why.first and why.first <= self._month.last and why.last >= self._month.first and not file.parts:
                self._loose.remove(row)
                return row
        return None

    def _names(self, kind):
        try:
            return [path.name for path in self._folder.paths(kind)]
        except ms.StatementError:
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


def _loose_rows(loose):
    """One line for each file in the upload folder that is on no row of a month, so also for each part."""
    for file, why in loose:
        for seen in file.seen:
            row = {"name": shown(file.name), "code": why.why.state.value, "words": why.words, **_which(seen), "reason": why.why.code}
            yield {**row, "parts": file.parts} if file.parts else row


def file_list(settings, now, desk):
    """What marketplace_files.json holds. Three keys are more than the page needs: `reason` and `parts` of a loose file, and `not_readable`."""
    _no_id_twice(desk.loose)
    loose, months, month = sorted(desk.loose, key=lambda row: row[0].name), [], settings.first_month
    while month.first <= now.date():
        months.append({"month": str(month), "files": MonthRows(month, settings, now.date(), loose).rows()})
        month = Month.of(month.last + timedelta(days=1))
    order = lambda row: (PLATFORMS.index(row[0]), row[1])  # noqa: E731
    return {
        "schema": LIST_SCHEMA, "looked_at": f"{now:%Y-%m-%dT%H:%M:%S}+08:00", "folder": {"id": settings.folder_id, "name": settings.upload.name, "link": settings.link},
        "months": months, "loose": list(_loose_rows(loose)),
        "not_readable": [{"platform": platform, "name": shown(name), "reason": why.code, "words": why.value[1]} for platform, name, why in sorted(desk.filed.not_readable, key=order)]}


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
    for file, why in sorted(desk.loose, key=lambda row: row[0].name):
        yield f"  STAYS       {shown(file.name)}: {why.words}"
    for row in raw["not_readable"]:
        yield f"  NOT READ    {row['platform']}/{row['name'] or 'the income files together'}: {row['words']}"
    for month in raw["months"][::-1]:
        yield month["month"] + ("" if acts else ", as it is now")
        for row in month["files"]:
            yield f"  {row['name']}: {row['words']}"
    if not acts:
        yield "Nothing was changed: this was only a look"


def _say(line, stream):
    """Print a line also where its letters do not exist: a file name can be in any language."""
    encoding = stream.encoding or "utf-8"
    print(line.encode(encoding, "backslashreplace").decode(encoding), file=stream)


def _work(settings, now, settle, acts):
    if not ms._pdf_program():  # else a good statement would be called one that cannot be read
        raise Stopped("the program pdftotext is not on this PC. It comes with Git for Windows")
    with tempfile.TemporaryDirectory(prefix="xb-file-desk-") as scratch:
        desk = Desk(settings, now, settle, Path(scratch), Log(settings.work, now) if acts else None)
        desk.filed.look_at_all()
        raw = file_list(settings, now, desk)
    for line in _screen(desk, raw, acts):
        _say(line, sys.stdout)
    if acts:
        write_list(settings.hub_file, raw)
    return desk.exit_code


def main(argv=None, now=lambda: datetime.now(SGT).replace(tzinfo=None), settle=lambda: time.sleep(2)):
    parser = argparse.ArgumentParser(description="Tell, name and file the monthly files of Shopee and Lazada.")
    parser.add_argument("command", choices=("look", "run"), help="look: only say what would be done; run: do it and write the list for the Hub")
    parser.add_argument("--settings", required=True, help="the private settings file")
    args = parser.parse_args(argv)
    try:
        settings = Settings.load(args.settings)
        if args.command == "look":
            return _work(settings, now(), settle, acts=False)
        if not settings.work.is_dir():
            raise Stopped("the work folder is not there")
        with RunLock(settings.work):
            return _work(settings, now(), settle, acts=True)
    except (Stopped, ms.StatementError) as error:
        _say(f"Stopped: {error}", sys.stderr)
    except JobError:
        _say("Stopped: another run is still going", sys.stderr)
    except Exception as error:  # its own words can hold a word of a file
        _say(f"Stopped: something went wrong on this PC ({type(error).__name__})", sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
