"""Weekly marketplace net sales, part 1: everything after SiteGiant's files are there (#520 row 89).

One command takes a complete set of files from SiteGiant, last night's AutoCount files, the newest list of goods received
back and any new file that finance saved from Shopee, runs the match for the newest three months (marketplace_match.py)
and puts the result where the Performance Hub reads it. How the files arrived is one setting, `route`. Only `folder` is
built: somebody puts the set into a folder. There is no browser, no sign-in and no schedule here.

    python scripts/marketplace_weekly.py check-settings --config FILE
    python scripts/marketplace_weekly.py check-files    --config FILE [--files FOLDER] [--month YYYY-MM]
    python scripts/marketplace_weekly.py run            --config FILE [--files FOLDER] [--month YYYY-MM] [--no-hub]
    python scripts/marketplace_weekly.py start-from     --config FILE --folder RESULT_OF_A_RUN_BY_HAND --returns ITS_RETURN_LIST
    python scripts/marketplace_weekly.py undo-hub-copy  --config FILE

What always holds:

- A set of files is used whole or not at all, and once.
- A return that was on the list of the last good run is on the new one too, else nothing is used: without it the next
  run could Confirm the order at its full sale.
- Each run goes on from the last good run, which carries the Confirmed marks. A run counts only once its folder has its
  final name. A last run that is missing or damaged stops the job. A result that lacks a Confirmed figure of the last
  run, or of the Hub's file, is refused.
- The Hub's file changes only after that. It is written over in place and read back, and the file before it is kept.
  A copy that was cut short is put right by the next command.
- The screen and the status file have codes, days, counts and names of files only. What the match said, which can hold the end of an
  order number, stays in the private work folder.

Exit codes: 0 done; 1 not done, the reason is on the screen; 2 the settings are not right; 3 a fault in this program.
Standard library only. Docs: docs/marketplace_returns.md, "The weekly job".
"""

import argparse
import contextlib
import csv
import gzip
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import marketplace_items
import marketplace_match
import marketplace_sales
import marketplace_statements as ms
import sales_margin_outputs as nightly

REPO = Path(__file__).resolve().parent.parent
SGT = timezone(timedelta(hours=8))
SETTINGS_SCHEMA = "xb.marketplace_weekly.settings.v1"
RECEIPT_SCHEMA = "xb.sitegiant.pulled_files.v1"
RUN_SCHEMA = "xb.marketplace_weekly.run.v1"
STATUS_SCHEMA = "xb.marketplace_weekly.status.v1"
HUB_COPY_SCHEMA = "xb.marketplace_weekly.hub_copy.v1"
RECEIPT_FILE, RUN_FILE, SCREEN_FILE = "pulled_files.json", "run.json", "screen.txt"
STATUS_FILE, STOP_FILE, HUB_COPY_FILE, NEWEST_FILE = "last_run_status.json", "last_stop.txt", "hub_copy.json", "newest_run.json"
MANIFEST_FILE, MARGIN_FEED_FILE, SALES_FILE = "latest_manifest.json", "sales_margin_feed.json.gz", "sales_lines_{}.csv"  # and the month
REPORTED_FILE, NET_SALES_FILE = marketplace_sales.REPORTED_FILE, marketplace_sales.NET_SALES_FILE

ROUTES = ("folder",)  # an API or a script that pulls the files can come later
SHOPEE_PAYMENTS, LAZADA_PAYMENTS, RETURNS, RECEIVES = "Shopee payments", "Lazada payments", "returns", "stock receives"
PAYMENTS = {SHOPEE_PAYMENTS: "Shopee Order No", LAZADA_PAYMENTS: "Lazada Order No"}  # and the column only that report has
RETURN_NUMBER = "Return SN"
MADE_BY_WINDOWS = ("desktop.ini", "thumbs.db")  # it puts these into a folder by itself
MONTHS = marketplace_sales.EARLIER_MONTHS + 1
MONTH_STARTS_AFTER = timedelta(days=5)  # in the first days of a month its own report is almost empty
FUTURE = timedelta(minutes=10)
PARTIAL = ".partial"

CODES = {
    "done": (0, "The new result is kept, and the Hub's file is written over with it."),
    "no_new_files": (0, "There is no new set of files, so nothing was done."),
    "hub_caught_up": (0, "These files were used already. The Hub still lacked their result and has it now."),
    "tried": (0, "A trial: the result is in the trials folder. The Hub's file and the next run are not touched."),
    "files_ok": (0, "The files are complete and can be used."),
    "settings_ok": (0, "The settings are complete."),
    "started": (0, "The next run goes on from this result."),
    "undone": (0, "The Hub's file is again the one from before the last copy. The result itself is kept."),
    "settings_invalid": (2, "The settings file is not right. The name of the key is given."),
    "internal_error": (3, "A fault in this program. Nothing was finished."),
    "run_in_progress": (1, "Another run is busy. This one changed nothing."),
    "work_folder_error": (1, "A file in the work folder or the raw folder cannot be read or written."),
    "no_chain": (1, "There is no earlier run to go on from. A person gives the first one with start-from."),
    "last_run_damaged": (1, "The last good run is missing or cannot be read. Put its folder back from the backup; do not start again without it."),
    "confirmed_lost": (1, "The new result lacks a figure that was Confirmed before, so it is not used."),
    "not_a_result": (1, "That folder does not hold the result of a monthly run."),
    "wrong_returns": (1, "That is not a return list that the run by hand read."),
    "no_files": (1, "There is no set of files in the folder."),
    "list_missing": (1, "There are files in the folder, but their list pulled_files.json is not there, cannot be opened, or is still the one of an earlier set."),
    "incoming_missing": (1, "The folder for the files from SiteGiant is not there or cannot be opened."),
    "receipt_invalid": (1, "The list of the files is not right."),
    "set_incomplete": (1, "The set must have Shopee's and Lazada's report of the three months and the return list, each once."),
    "file_missing": (1, "A file on the list is not in the folder."),
    "file_incomplete": (1, "A file is not the one on the list. It may be half downloaded."),
    "file_unreadable": (1, "A file cannot be read."),
    "wrong_report": (1, "A file holds another report than the list says."),
    "empty_report": (1, "A report is empty."),
    "wrong_month": (1, "A report has orders of another month than the list says."),
    "rows_differ": (1, "A file does not have the number of rows that SiteGiant showed."),
    "fewer_rows": (1, "A file has fewer rows than last time, so it is not whole."),
    "returns_missing": (1, "The return list lacks a return that the last run had. Its order could be Confirmed at the full sale, so nothing was used."),
    "old_export": (1, "A file was not exported on the day the list says, or too long ago, or before the files of the last run."),
    "already_used": (1, "A file was used by an earlier run. Export again, or later changes are missed."),
    "autocount_missing": (1, "A nightly file of AutoCount is not there."),
    "autocount_failed": (1, "The last nightly run of AutoCount's files failed."),
    "autocount_old": (1, "AutoCount's files are too old, or older than those of the last run."),
    "autocount_incomplete": (1, "A nightly file of AutoCount is not the one in its manifest. It may still be synchronising."),
    "receives_missing": (1, "There is no list of goods received back in its folder. Without it returned goods would count as lost."),
    "receives_wrong_day": (1, "The newest list of goods received back has a day in its name that is no day, or still to come. Give it the day it was made."),
    "match_stopped": (1, "The match stopped. Its own words are in last_stop.txt in the work folder."),
    "hub_missing": (1, "The Hub's file is not there, so the drive or the path is not right."),
    "hub_unreadable": (1, "The file at the Hub's place cannot be read as marketplace net sales."),
    "hub_has_more": (1, "The Hub's file is newer, or has a Confirmed figure that this result lacks. It was left as it is."),
    "hub_copy_failed": (1, "The Hub's file could not be written over. The one from before is there."),
    "hub_restore_failed": (1, "The Hub's file could not be written over, and not put back either. The next command tries again."),
    "nothing_to_undo": (1, "There is no copy to undo."),
    "hub_changed_since": (1, "Somebody changed the Hub's file after the last copy, so it was left as it is."),
}


class JobError(Exception):
    """The run ends here. `where` is safe to show: a report, a month, a settings key or the name of a list. `detail` is private."""

    def __init__(self, code, where="", detail=""):
        super().__init__(code)
        self.code, self.where, self.detail = code, where, detail


# ---------------------------------------------------------------------------------------------
# Files


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json(data):
    """The object in it, or None."""
    try:
        raw = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _patiently(action):
    """Another program (a backup, a virus scan) can hold a new file or folder for a moment."""
    for wait in (0.2, 1, 3, None):
        try:
            return action()
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def _write_whole(path, data):
    """Write a file of our own beside its place and move it there, so that nobody ever reads half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(path.name + ".new")
    with open(new, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _patiently(lambda: os.replace(new, path))


def _write_json(path, raw):
    _write_whole(path, (json.dumps(raw, indent=1, sort_keys=True) + "\n").encode("utf-8"))


def _open_in_place(path):
    return open(path, "r+b")


def _write_in_place(path, data):
    """Write over a file in the shared drive. Never a rename: the drive would keep the old file as a second one."""
    with _patiently(lambda: _open_in_place(path)) as handle:
        handle.write(data)
        handle.truncate()
        handle.flush()
        os.fsync(handle.fileno())


class RunLock:
    """One run at a time. The system drops the lock when the program ends, however it ends."""

    def __init__(self, work_folder):
        self._path, self._handle = Path(work_folder) / "run.lock", None

    def __enter__(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = open(self._path, "a+b")
        try:
            self._handle.seek(0)
            _lock(self._handle.fileno())
        except OSError:
            self._handle.close()
            raise JobError("run_in_progress") from None
        return self

    def __exit__(self, *_):
        self._handle.close()


if os.name == "nt":
    import msvcrt

    def _lock(handle):
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
else:
    import fcntl

    def _lock(handle):
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


# ---------------------------------------------------------------------------------------------
# Settings


@dataclass(frozen=True)
class Settings:
    incoming_folder: Path
    match_settings: Path
    autocount_finance_folder: Path
    autocount_sales_folder: Path
    shopee_folder: Path  # or None: finance's files are an extra
    stock_receives_folder: Path  # or None: then only goods with a credit note count as back
    hub_file: Path
    work_folder: Path  # results and state, in the backup
    raw_folder: Path  # copies of the files that were read, not in the backup
    max_autocount_age_hours: int
    max_files_age_days: int
    first_day: date  # from when AutoCount holds full orders; from the settings of the match

    PATHS = ("incoming_folder", "match_settings", "autocount_finance_folder", "autocount_sales_folder", "shopee_folder",
             "stock_receives_folder", "hub_file", "work_folder", "raw_folder")
    NUMBERS = {"max_autocount_age_hours": 72, "max_files_age_days": 14}  # and the most that makes sense
    OPTIONAL = ("shopee_folder", "stock_receives_folder")
    PRIVATE = ("incoming_folder", "work_folder", "raw_folder")

    @classmethod
    def load(cls, path):
        try:
            raw = _json(Path(path).read_bytes())
        except OSError:
            raw = None
        if raw is None:
            raise JobError("settings_invalid", "the file cannot be read")
        keys = {"schema", "route", *cls.PATHS, *cls.NUMBERS}
        for key in sorted(keys ^ (set(raw) - {"notes", "email"})):  # marketplace_daily.py reads and checks `email`
            raise JobError("settings_invalid", key)
        cls._require(raw["schema"] == SETTINGS_SCHEMA, "schema")
        cls._require(raw["route"] in ROUTES, "route")
        values = {}
        for key in cls.PATHS:
            text = raw[key]
            if key in cls.OPTIONAL and text is None:
                values[key] = None
                continue
            cls._require(isinstance(text, str) and os.path.isabs(text) and "REPLACE" not in text and ".." not in Path(text).parts, key)
            values[key] = Path(text)
        for key, most in cls.NUMBERS.items():
            cls._require(type(raw[key]) is int and 1 <= raw[key] <= most, key)
            values[key] = raw[key]
        for key in cls.PRIVATE:  # real orders: never inside a clone that could be published
            folder = values[key].resolve()
            cls._require(not any((place / ".git").exists() for place in (folder, *folder.parents)), key)
        cls._require(values["hub_file"].name == NET_SALES_FILE, "hub_file")
        work, raw_folder = values["work_folder"].resolve(), values["raw_folder"].resolve()
        cls._require(work != raw_folder and work not in raw_folder.parents, "raw_folder")
        try:
            first_day = marketplace_match.load_settings(_json(values["match_settings"].read_bytes())).created_from
        except (OSError, marketplace_match.MatchError):
            raise JobError("settings_invalid", "match_settings") from None
        return cls(**values, first_day=first_day)

    @staticmethod
    def _require(good, key):
        if not good:
            raise JobError("settings_invalid", key)


# ---------------------------------------------------------------------------------------------
# What a run reads


class AutoCountFiles:
    """The nightly sales files that Google Drive brings, checked against the manifest of the same night."""

    def __init__(self, settings, now):
        self._finance, self._sales = settings.autocount_finance_folder, settings.autocount_sales_folder
        self._now, self._max_age = now, timedelta(hours=settings.max_autocount_age_hours)
        self._names, self._finance_names, self.read_at = self._manifest()
        self.read_on = self.read_at.date()

    def _manifest(self):
        try:
            raw = _json((self._finance / MANIFEST_FILE).read_bytes())
            read_at = datetime.fromisoformat(raw["as_of_local"])
            names, finance_names = raw["outputs"]["sales"], raw["outputs"]["finance"]
            if read_at.tzinfo is not None or not isinstance(names, dict) or not isinstance(finance_names, dict):
                raise ValueError
        except (OSError, KeyError, TypeError, ValueError):
            raise JobError("autocount_missing", "the manifest") from None
        if raw.get("status") != "success":
            raise JobError("autocount_failed")
        if not -FUTURE <= self._now - read_at <= self._max_age:
            raise JobError("autocount_old")
        return names, finance_names, read_at

    @property
    def newest_month(self):
        """The newest month worth reporting."""
        return marketplace_sales.Month.of(self.read_on - MONTH_STARTS_AFTER)

    def copy_to(self, folder, first_day, not_before):
        """Copies of every month from `first_day` on. Each copy must be the file the manifest names.

        `not_before` is the day AutoCount was read for the last run: the job never goes back.
        """
        if self.read_on < not_before:
            raise JobError("autocount_old")
        folder.mkdir(parents=True)
        return [self._keep(folder / SALES_FILE.format(month), data) for month, data in self.sales_lines_from(first_day)]

    def copy_margin_feed_to(self, folder):
        """The cost of every item sold, from the same night."""
        return self._keep(folder / MARGIN_FEED_FILE, self.finance_file(MARGIN_FEED_FILE, "margin feed"))

    def finance_file(self, name, label):
        """The bytes of one file of the finance folder, which are the ones in the manifest."""
        return self._read(self._finance, name, self._finance_names, label)

    def order_lines(self):
        """The documents of the same night, of every channel but the marketplaces. ValueError when it is not that table."""
        raw = json.loads(gzip.decompress(self.finance_file(nightly.ORDER_LINES_NAME, "order lines")))
        if (raw["schema"], raw["version"], raw["as_of_local"]) != (nightly.ORDER_LINES_SCHEMA, nightly.ORDER_LINES_VERSION, self.read_at.isoformat()):
            raise ValueError
        return raw

    def _no_sale_yet(self, month):
        """The nightly job writes the sales lines of a month only when it has a sale. The orders of the same night must say so too."""
        try:
            raw = self.order_lines()
            first_day, day = date.fromisoformat(raw["data_from"]), raw["document_fields"].index("day")
            return all(marketplace_sales.Month.of(first_day + timedelta(days=document[day])) != month for document in raw["documents"])
        except (KeyError, IndexError, TypeError, ValueError, EOFError, OSError):
            raise JobError("autocount_missing", str(month)) from None

    def sales_lines_from(self, first_day):
        """(month, the bytes of its sales lines) for every month from `first_day` on, newest first."""
        month = marketplace_sales.Month.of(self.read_on)
        if SALES_FILE.format(month) not in self._names and self._no_sale_yet(month):
            month = month.before
        while month.last >= first_day:
            yield str(month), self._read(self._sales, SALES_FILE.format(month), self._names, str(month))
            month = month.before

    @staticmethod
    def _read(source, name, names, label):
        if name not in names:
            raise JobError("autocount_missing", label)
        try:
            data = (source / name).read_bytes()
        except OSError:
            raise JobError("autocount_missing", label) from None
        if _sha(data) != names[name]:
            raise JobError("autocount_incomplete", label)
        return data

    @staticmethod
    def _keep(path, data):
        path.write_bytes(data)
        return path


class StockReceives:
    """The list of goods received back at the shop, always the whole one from 1 August 2026. The newest day in a name counts.

    A day after `today` is a typing mistake. That list would stay the newest until then, and hide every right one.
    """

    NAMES = re.compile(r"stock-receives-(?:.*-)?(\d{8})\.csv")

    def __init__(self, folder, today):
        self._folder, self._today = folder, today

    def copy_newest_to(self, folder, last_rows, fewer_ok):
        """(a copy of the newest list, {label: rows}), or (None, {}) when the settings want none. The folder itself is only read."""
        if self._folder is None:
            return None, {}
        try:
            newest = max((p for p in self._folder.iterdir() if self.NAMES.fullmatch(p.name)), key=lambda p: (self.NAMES.fullmatch(p.name)[1], p.name))
            data = newest.read_bytes()
        except (OSError, ValueError):
            raise JobError("receives_missing") from None
        try:
            made = datetime.strptime(self.NAMES.fullmatch(newest.name)[1], "%Y%m%d").date()
        except ValueError:
            made = date.max
        if made > self._today:
            raise JobError("receives_wrong_day", newest.name)
        folder.mkdir()
        (folder / newest.name).write_bytes(data)
        rows = sum(1 for row in csv.reader(io.StringIO(data.decode("utf-8-sig", "replace"))) if row)
        if not fewer_ok and rows < last_rows.get(RECEIVES, 0):
            raise JobError("fewer_rows", RECEIVES)
        return folder / newest.name, {RECEIVES: rows}


@dataclass(frozen=True)
class PulledFile:
    what: str
    month: marketplace_sales.Month  # None for the return list
    name: str
    on_screen: int  # how many rows SiteGiant showed; for the return list how many returns
    checksum: str

    @property
    def label(self):
        return f"{self.what} {self.month}" if self.month else self.what


class PulledFiles:
    """One set of files from SiteGiant with its receipt: what each file is, as whoever pulled it saw it on the screen.

    The set is complete once the receipt is there. Nothing here knows how the files came.
    """

    _FILE = {"what", "name", "on_screen", "sha256"}

    def __init__(self, folder):
        self._folder = Path(folder)
        try:
            data = (self._folder / RECEIPT_FILE).read_bytes()
        except OSError:
            raise JobError(self._why_no_list()) from None
        try:
            self.pulled_on, self.files = self._read(_json(data))
        except (AttributeError, KeyError, TypeError, ValueError, ms.StatementError):
            raise JobError("receipt_invalid") from None

    def _why_no_list(self):
        try:
            return "list_missing" if self._names() else "no_files"
        except OSError:
            return "incoming_missing"

    def _names(self):
        """What is in the folder, in small letters: Windows sees no difference."""
        return {p.name.lower() for p in self._folder.iterdir()}.difference(MADE_BY_WINDOWS)

    def is_used(self, last):
        """Whether the good run `last` knows every file on the list.

        Then the list is an old one. Anything beside it in the folder, or a file that is not the one on it any more,
        is new and has no list yet.
        """
        if any(f.checksum not in last.reported.files for f in self.files):
            return False
        if self._names() - {RECEIPT_FILE, *(f.name.lower() for f in self.files)} or any(map(self._is_changed, self.files)):
            raise JobError("list_missing")
        return True

    def _is_changed(self, f):
        try:
            return _sha((self._folder / f.name).read_bytes()) != f.checksum
        except FileNotFoundError:  # taken away, so nothing new
            return False
        except OSError:
            raise JobError("file_unreadable", f.label) from None

    def _read(self, raw):
        if set(raw) != {"schema", "pulled_on", "files"} or raw["schema"] != RECEIPT_SCHEMA or not raw["files"]:
            raise ValueError
        files = []
        for entry in raw["files"]:
            month = entry.get("month")
            if set(entry) - {"month"} != self._FILE or entry["what"] not in (*PAYMENTS, RETURNS) or (month is None) != (entry["what"] == RETURNS):
                raise ValueError
            if not re.fullmatch(r"[^\\/:*?\"<>|.][^\\/:*?\"<>|]*\.(xlsx|zip)", entry["name"]) or not re.fullmatch("[0-9a-f]{64}", entry["sha256"]):
                raise ValueError
            if type(entry["on_screen"]) is not int or entry["on_screen"] < 0:
                raise ValueError
            files.append(PulledFile(entry["what"], month and marketplace_sales.Month.parse(month), entry["name"], entry["on_screen"], entry["sha256"]))
        if len({f.name for f in files}) != len(files) or len({(f.what, f.month) for f in files}) != len(files):
            raise ValueError
        return date.fromisoformat(raw["pulled_on"]), files

    def copy_to(self, folder):
        """The set as it is now, in a folder of the job. What is checked there is what the match reads."""
        folder.mkdir(parents=True)
        for name in (RECEIPT_FILE, *(f.name for f in self.files)):
            with contextlib.suppress(FileNotFoundError):  # check() names it
                shutil.copyfile(self._folder / name, folder / name)
        return PulledFiles(folder)

    def paths(self, *kinds):
        return [str(self._folder / f.name) for f in self.files if f.what in kinds]

    def check(self, month, today, max_age_days, last, fewer_ok=False):
        """Raise JobError unless the whole set can be used after the good run `last`.

        Returns what the next run needs to know: {label: rows}, the returns on the list, and the time of the newest export.
        """
        self._check_complete(month)
        for f in self.files:
            self._check_checksum(f)
        for f in self.files:
            if f.checksum in last.reported.files:
                raise JobError("already_used", f.label)
        if not 0 <= (today - self.pulled_on).days <= max_age_days:
            raise JobError("old_export")
        rows, returns, times = {}, set(), set()
        for f in self.files:
            found, exported = self._check_content(f)
            if min(exported) <= last.exported:
                raise JobError("old_export", f.label)
            times |= exported
            rows[f.label] = len(found)
            if f.what == RETURNS:
                returns = _returns(found)
            elif f.what == LAZADA_PAYMENTS and not fewer_ok and len(found) < last.record["rows"].get(f.label, 0):
                raise JobError("fewer_rows", f.label)
        gone = sorted(last.returns - returns)
        if gone:
            raise JobError("returns_missing", f"{RETURNS}, {len(gone)} missing", "Not on the new return list:\n" + "\n".join(
                f"order ..{order[-4:]}, return ..{number[-4:]}" for order, number in gone))
        return rows, returns, max(times)

    def _check_complete(self, month):
        wanted = [(RETURNS, None)]
        for _ in range(MONTHS):
            wanted += [(what, month) for what in PAYMENTS]
            month = month.before
        there = {(f.what, f.month): f.label for f in self.files}
        for what, month in wanted:
            if (what, month) not in there:
                raise JobError("set_incomplete", f"{what} {month}" if month else what)
        for key, label in there.items():
            if key not in wanted:
                raise JobError("set_incomplete", f"{label} is not needed")

    def _check_checksum(self, f):
        try:
            data = (self._folder / f.name).read_bytes()
        except OSError:
            raise JobError("file_missing", f.label) from None
        if _sha(data) != f.checksum:
            raise JobError("file_incomplete", f.label)

    def _check_content(self, f):
        """The rows of the file as the screen counts them, and when it was exported."""
        try:
            rows, days, exported = _read_export(self._folder / f.name, f.what, f.label)
        except ms.StatementError as error:
            raise JobError("file_unreadable", f.label, str(error)) from None
        if not rows:
            raise JobError("empty_report", f.label)
        if {time.date() for time in exported} != {self.pulled_on}:
            raise JobError("old_export", f.label)
        if any(marketplace_sales.Month.of(day) != f.month for day in days):
            raise JobError("wrong_month", f.label)
        # Lazada's screen counts cancelled orders too, which its export leaves out. So there the last run is the measure.
        if len(rows) > f.on_screen or len(rows) < f.on_screen and f.what != LAZADA_PAYMENTS:
            raise JobError("rows_differ", f.label)
        return rows, exported


def _read_export(path, what, label):
    """(rows as the screen counts them, the order dates, the times of the export) of one file.

    A return with several items has several rows, and is one on the screen: (return number, channel, order number).
    """
    rows, days, exported = set(), set(), set()
    for name, book, lines in ms.export_tables(path):
        exported.add(ms.export_time(book, name))
        header = None
        for n, cells in enumerate(lines, 1):
            if header is None:
                header = {text.strip(): i for i, text in cells.items()}
                needed = [RETURN_NUMBER, "Channel", "COID"] if what == RETURNS else [PAYMENTS[what], "Order Date"]
                if any(column not in header for column in needed):
                    raise JobError("wrong_report", label)
            elif any(text.strip() for text in cells.values()):
                found = tuple(cells.get(header[column], "").strip() for column in needed)
                rows.add(found if what == RETURNS else (name, n))
                if what != RETURNS:
                    days.add(ms.to_day(found[1], f"{name} row {n}, Order Date"))
    return rows, days, exported


def _returns(rows):
    """{(order number, return number)} of the rows of a return list. Its status and items may change."""
    return {(order, number) for number, _, order in rows}


class ShopeeOwnFiles:
    """New files that finance saved from Shopee. An extra: none of them, or a bad one, never stops a run (INT-AUT520-021)."""

    _COPY = r"( ?\(\d+\))?"
    NAMES = re.compile(rf"(?P<kind>Income\.released\.sg|my_balance_transaction_report\.shopee)\.\d{{8}}_(?P<to>\d{{8}}){_COPY}\.xlsx")
    STATEMENT = re.compile(rf"monthly_report_(?P<month>\d{{4}}(?:0[1-9]|1[0-2]))01{_COPY}\.pdf")

    def __init__(self, folder):
        self._folder = folder
        self.note = "no_new_file"
        self.checksums = []

    def copy_new_to(self, folder, used):
        """Copies of the files that no run has used, each read alone first. The folder itself is only read."""
        try:
            found = sorted(p for p in self._folder.iterdir() if self.NAMES.fullmatch(p.name) or self.STATEMENT.fullmatch(p.name)) if self._folder else None
        except OSError:
            found = None
        if found is None:
            self.note = "no_folder"
            return []
        paths, whole_months = [], self._whole_months(found, used)
        for path in found:
            if self.STATEMENT.fullmatch(path.name) and path not in whole_months:
                continue
            try:
                data = path.read_bytes()
                if _sha(data) in {*(() if path in whole_months else used), *self.checksums}:
                    continue
                folder.mkdir(exist_ok=True)
                (folder / path.name).write_bytes(data)
                self._read_alone(folder / path.name)
            except Exception:  # whatever is wrong with it: it is left out, and the status says so
                self.note = "file_not_readable"
                continue
            self.checksums.append(_sha(data))
            paths.append(folder / path.name)
        return paths

    def _whole_months(self, found, used):
        """The files of each month whose statement lies beside a pair that ends with that month, when one of them is new.

        They are read together, also when some were used before: the statement can come later, and shows that their last day has all its order income.
        """
        def is_new(path):
            try:
                return _sha(path.read_bytes()) not in used
            except OSError:
                return True  # the copy will fail, and say so
        wanted = set()
        for statement in found:
            if month := self.STATEMENT.fullmatch(statement.name):
                last = f"{marketplace_sales.Month(int(month['month'][:4]), int(month['month'][4:])).last:%Y%m%d}"
                pair = {path: name["kind"] for path in found if (name := self.NAMES.fullmatch(path.name)) and name["to"] == last}
                if len(set(pair.values())) == 2 and any(is_new(path) for path in (statement, *pair)):
                    wanted |= {statement, *pair}
        return wanted

    @staticmethod
    def _read_alone(path):
        if path.suffix == ".pdf":
            ms.read_shopee_statement(path)
        elif ms.is_balance_report(path):
            ms.read_shopee_balance(path)
        else:
            ms.read_shopee([path], [])  # an adjustment nobody knows yet is no reason to leave the file out: the match holds its order

    def used(self, check_done):
        """The files count as used once the check with them is done. Else the next run gets them again, beside newer ones."""
        if self.checksums and self.note != "file_not_readable":
            self.note = "used" if check_done else "check_not_done"
        return self.checksums if check_done else []


# ---------------------------------------------------------------------------------------------
# What a run leaves


def _confirmed(months):
    """{(month, channel, day or order, its name): cents} of every Confirmed figure in what the runs kept (Reported)."""
    marks = {}
    for month, platforms in months.items():
        for platform, entry in platforms.items():
            figures = {("month", ""): entry["confirmed"], **{("day", day): pair[1] for day, pair in entry["days"].items()},
                       **{("order", number): o["confirmed"] for number, o in entry["orders"].items()}}
            marks.update({(str(month), platform, *key): cents for key, cents in figures.items() if cents is not None})
    return marks


class NetSales:
    """The content of marketplace_net_sales.json: how far it goes, and what is Confirmed in it.

    A month with a `source` is not of SiteGiant's: it is worked out again in every run and the runs keep nothing of it, so it can also go.
    """

    def __init__(self, data):
        raw = _json(data)
        try:
            if (raw["schema"], raw["version"]) != (marketplace_sales.NET_SALES_SCHEMA, 1):
                raise ValueError
            self.read_on = date.fromisoformat(raw["autocount_read_on"])
            self.confirmed = {}
            for entry in (m for m in raw["months"] if "source" not in m):
                figures = {("month", ""): entry["figure"], **{("day", d[0]): d[1:] for d in entry["days"]},
                           **{("order", o[0]): o[2:5] for o in entry["orders"]}}
                self.confirmed.update({(entry["month"], entry["platform"], *key): shown for key, (shown, status, _) in figures.items()
                                       if status == marketplace_sales.CONFIRMED})
        except (KeyError, IndexError, TypeError, ValueError):
            raise ValueError("not marketplace net sales") from None


def _keeps(new, old):
    """Whether every Confirmed figure of `old` is still in `new`, at the same amount."""
    return all(new.get(key) == cents for key, cents in old.items())


class GoodRun:
    """The folder of one finished run. It is never changed."""

    def __init__(self, folder):
        self.folder, self.id = folder, folder.name
        try:
            self.record = _json((folder / RUN_FILE).read_bytes())
            self.net_sales = self._file(NET_SALES_FILE)
            self.reported = marketplace_sales.Reported.load(self._file(REPORTED_FILE).decode("utf-8"))
            self.returns = {(order, number) for order, number in self.record["returns"]}
            self.exported = datetime.fromisoformat(self.record["exported"])  # the newest file of SiteGiant it is known to have read
            self.made_on = datetime.fromisoformat(self.record["made_at"]).date()
            if self.record["schema"] != RUN_SCHEMA or self.record["run"] != self.id:
                raise ValueError
        except (OSError, KeyError, TypeError, ValueError, ms.StatementError):
            raise JobError("last_run_damaged", self.id) from None

    def _file(self, name):
        data = (self.folder / name).read_bytes()
        if _sha(data) != self.record["files"][name]:
            raise ValueError
        return data


class RunHistory:
    """The chain of good runs, one folder each. A run is good once its folder has its final name; until then it is `.partial`."""

    _ID = re.compile(r"(\d{4,})-\d{8}")

    def __init__(self, work_folder, raw_folder):
        self._runs, self._raw, self._newest = work_folder / "runs", raw_folder, work_folder / NEWEST_FILE

    def last(self):
        """The newest good run, or None when there is none. A damaged or missing one is never passed over for an older one."""
        there = self._runs.iterdir() if self._runs.is_dir() else ()
        runs = {int(match[1]): p for p in there if (match := self._ID.fullmatch(p.name))}
        with contextlib.suppress(FileNotFoundError):
            newest = _json(self._newest.read_bytes()) or {}
            match = self._ID.fullmatch(str(newest.get("run")))
            if not match:
                raise JobError("work_folder_error")
            if int(match[1]) > max(runs, default=0):
                raise JobError("last_run_damaged", newest["run"])
        return GoodRun(runs[max(runs)]) if runs else None

    def begin(self, last, day):
        """(id, folder for the result, folder for the files read) of a new run. What an unfinished run left is cleared."""
        for place in (self._runs, self._raw):
            place.mkdir(parents=True, exist_ok=True)
        self.clear_stopped(last)
        run = f"{self._number(last) + 1:04d}-{day:%Y%m%d}"
        return run, self._runs / (run + PARTIAL), self._raw / (run + PARTIAL)

    def _number(self, run):
        return int(self._ID.fullmatch(run.id)[1]) if run else 0

    def _folders(self, place):
        """[(number, folder)] of the job's own folders there, oldest first."""
        there = place.iterdir() if place.is_dir() else ()
        found = [(int(match[1]), p) for p in there if (match := self._ID.fullmatch(p.name)) and p.is_dir()]
        return sorted(found, key=lambda pair: (pair[0], pair[1].name))

    def clear_stopped(self, last):
        """Delete what a run left that never became good: its `.partial` folders, and its files when it stopped just before the end.

        The next good run takes over its number. So its files have the number of a good run and another day, or a higher one.
        """
        for place in (self._runs, self._raw):
            for left in place.iterdir() if place.is_dir() else ():
                if left.name.endswith(PARTIAL) and self._ID.fullmatch(left.name[:-len(PARTIAL)]):
                    _patiently(lambda left=left: shutil.rmtree(left))
        good = {number: folder.name for number, folder in self._folders(self._runs)}
        for number, folder in self._folders(self._raw) if last else ():
            if number > self._number(last) or good.get(number, folder.name) != folder.name:
                _patiently(lambda folder=folder: shutil.rmtree(folder))

    def delete_old_files(self, now, days):
        """Delete the copies of files that good runs read more than `days` ago. The result of a run stays, and so do the files of the last two."""
        good = {folder.name: folder for _, folder in self._folders(self._runs)}
        for _, folder in self._folders(self._raw):
            if folder.name in list(good)[-2:]:
                continue
            try:
                record = _json((good[folder.name] / RUN_FILE).read_bytes())
                old = record["run"] == folder.name and now - datetime.fromisoformat(record["made_at"]) > timedelta(days=days)
            except (OSError, KeyError, TypeError, ValueError):
                continue  # nobody knows whose files these are
            if old:
                _patiently(lambda folder=folder: shutil.rmtree(folder))  # refuses a link to another folder

    def since(self, run_id):
        """That good run and the ones after it, oldest first. All of them when it is None."""
        return [GoodRun(folder) for _, folder in self._folders(self._runs) if run_id is None or folder.name >= run_id]

    def commit(self, run, result, raw, record):
        """Finish the run. It is good once its folder has the final name. The note of the newest run comes after that, never before."""
        files = {name: _sha((result / name).read_bytes()) for name in (REPORTED_FILE, NET_SALES_FILE)}
        _write_json(result / RUN_FILE, {"schema": RUN_SCHEMA, "run": run, "files": files, **record})
        if raw.exists():
            _patiently(lambda: os.rename(raw, self._raw / run))
        _patiently(lambda: os.rename(result, self._runs / run))
        _write_json(self._newest, {"run": run})
        return GoodRun(self._runs / run)


class HubCopy:
    """The one file the Performance Hub reads. A small note beside the results says how far the last copy came."""

    def __init__(self, hub_file, work_folder):
        self._hub, self._note, self._before = hub_file, work_folder / HUB_COPY_FILE, work_folder / "hub_before"
        self._runs = work_folder / "runs"

    def pending(self, last):
        """Whether the last good run still has to reach the Hub. Not after somebody undid its copy."""
        if last is None or last.record["started_from_hand"]:
            return False
        note = self._heal()
        return note is None or note["run"] != last.id or note["state"] == "failed"

    def copy(self, run):
        """Write the result of a good run over the Hub's file, and read it back."""
        self._heal()
        old, new = self._read(), run.net_sales
        try:
            there, ours = NetSales(old), NetSales(new)
        except ValueError:
            raise JobError("hub_unreadable") from None
        if there.read_on > ours.read_on or not _keeps(ours.confirmed, there.confirmed):
            raise JobError("hub_has_more")
        _write_whole(self._before / f"{run.id}.json", old)
        note = {"schema": HUB_COPY_SCHEMA, "run": run.id, "state": "copying", "before": _sha(old), "after": _sha(new)}
        _write_json(self._note, note)
        if not self._put(new):
            self._put_back(note, old, "failed")
            raise JobError("hub_copy_failed")
        _write_json(self._note, {**note, "state": "copied"})

    def undo(self):
        """The file from before the last copy, byte for byte. Once only."""
        note = self._heal()
        if note is None or note["state"] != "copied":
            raise JobError("nothing_to_undo")
        old = self._kept(note)
        if _sha(self._read()) != note["after"]:
            raise JobError("hub_changed_since")
        note = {**note, "state": "undoing"}
        _write_json(self._note, note)
        self._put_back(note, old, "undone")

    def _heal(self):
        """Put right a copy or an undo that the last command could not finish. Returns the note, or None when there is none."""
        try:
            note = _json(self._note.read_bytes())
        except FileNotFoundError:
            return None
        if note is None or note.get("schema") != HUB_COPY_SCHEMA:
            raise JobError("work_folder_error")
        if note["state"] not in ("copying", "undoing"):
            return note
        there = self._read()
        if _sha(there) == note["after"]:
            state = "copied"
        else:
            state = "failed" if note["state"] == "copying" else "undone"
            if _sha(there) != note["before"] and self._is_cut_short(there, note):  # a whole file of somebody else stays
                self._put_back(note, self._kept(note), state)
        _write_json(self._note, {**note, "state": state})
        return {**note, "state": state}

    def _is_cut_short(self, there, note):
        """Whether the file is broken, or a mix of the new one and the one before it. Such a mix can still read as a whole file."""
        try:
            NetSales(there)
        except ValueError:
            return True
        try:
            new = (self._runs / note["run"] / NET_SALES_FILE).read_bytes()
        except OSError:
            new = b""
        if _sha(new) != note["after"]:
            raise JobError("last_run_damaged", note["run"])
        pairs = list(itertools.zip_longest(self._kept(note), new))
        return len(there) <= len(pairs) and all(byte in pair for byte, pair in zip(there, pairs))

    def _kept(self, note):
        try:
            data = (self._before / f"{note['run']}.json").read_bytes()
        except OSError:
            data = b""
        if _sha(data) != note["before"]:
            raise JobError("work_folder_error")
        return data

    def _read(self):
        try:
            return _patiently(self._hub.read_bytes)
        except FileNotFoundError:
            raise JobError("hub_missing") from None
        except OSError:
            raise JobError("hub_unreadable") from None

    def _put(self, data):
        """Whether the file now holds exactly that."""
        try:
            _write_in_place(self._hub, data)
            return self._hub.read_bytes() == data
        except OSError:
            return False

    def _put_back(self, note, old, state):
        try:
            same = self._hub.read_bytes() == old
        except OSError:
            same = False
        if not same and not self._put(old):
            raise JobError("hub_restore_failed")
        _write_json(self._note, {**note, "state": state})


class RunStatus:
    """The one small file that says how the last run ended: codes, days and counts, for the daily health check."""

    def __init__(self, work_folder):
        self._path, self._stop = work_folder / STATUS_FILE, work_folder / STOP_FILE

    def write(self, now, code, where, hub, last):
        record = last.record if last else {}
        _write_json(self._path, {
            "schema": STATUS_SCHEMA, "finished_at": now.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "route": ROUTES[0],
            "code": code, "exit": CODES[code][0], "where": where, "hub": hub,
            # The last good run, which can be an older one when this one ended early.
            "good_run": last.id if last else None, "good_run_files_of": record.get("pulled_on"), "month": record.get("month"),
            "orders_without_reason": record.get("orders_without_reason"), "run_again": record.get("run_again", []),
            "confirmed_changed": sum(change["new"] for change in record.get("changed_after_confirmed", [])),
            "shopee_checked_to": record.get("shopee_checked_to"), "shopee_note": record.get("shopee_note"),
            **{name: record.get(name) for name in marketplace_items.LIST_FACTS}})

    def keep_words(self, text):
        """The private words of a stop. A run that ends well takes the old ones away."""
        if text:
            _write_whole(self._stop, text.encode("utf-8"))
        else:
            self._stop.unlink(missing_ok=True)


# ---------------------------------------------------------------------------------------------
# The job


@dataclass
class Outcome:
    """What a run came to, before it is said."""

    code: str = "done"
    where: str = ""
    detail: str = ""
    hub: str = "not_tried"
    good: GoodRun = None  # the last good run by then
    trial: dict = None

    def fail(self, error):
        self.code, self.where, self.detail = error.code, error.where, error.detail


class WeeklyJob:
    """Puts the parts together. `now` is Singapore time without a zone, as in AutoCount's manifest."""

    def __init__(self, settings, now):
        self._settings, self._now = settings, now
        self._history = RunHistory(settings.work_folder, settings.raw_folder)
        self._hub = HubCopy(settings.hub_file, settings.work_folder)
        self._status = RunStatus(settings.work_folder)

    def check_files(self, folder, month, fewer_ok):
        last, (_, month, pulled) = self._last(), self._sources(folder, month)
        self._refuse_used(pulled, last)
        self._check(pulled, last, month, fewer_ok)

    def run(self, folder, month, fewer_ok, to_hub):
        """The whole run. Whatever happens after the lock is in the status file, except for a trial."""
        return self._guarded(lambda outcome: self._run(outcome, folder, month, fewer_ok, to_hub), to_hub)

    def without_files(self):
        """A run while there is no new set: only the Hub gets the last good result, when it still lacks it."""
        return self._guarded(self._only_hub, True)

    def _only_hub(self, outcome):
        outcome.good = last = self._last()
        if self._hub.pending(last):
            self._copy(outcome, last)
            outcome.code = "hub_caught_up"
        else:
            outcome.code = "no_new_files"

    def _guarded(self, work, to_hub):
        outcome = Outcome()
        try:
            work(outcome)
        except JobError as error:
            outcome.fail(error)
        except OSError as error:
            outcome.fail(JobError("work_folder_error", detail=repr(error)))
        except Exception as error:  # say that it failed, and keep what failed private
            outcome.fail(JobError("internal_error", detail=repr(error)))
        if to_hub:
            self._status.write(self._now, outcome.code, outcome.where, outcome.hub, outcome.good)
        self._status.keep_words(outcome.detail)
        return outcome

    def _run(self, outcome, folder, month, fewer_ok, to_hub):
        outcome.good = last = self._last()
        caught_up = to_hub and self._catch_up(outcome, last)
        try:
            new, trial = self._new_result(last, folder, month, fewer_ok, to_hub)
        except JobError as error:
            if caught_up and error.code == "already_used" and not error.where:
                outcome.code = "hub_caught_up"
                return
            raise
        if not to_hub:
            outcome.code, outcome.trial = "tried", trial
            return
        outcome.good = new
        self._copy(outcome, new)

    def _last(self):
        last = self._history.last()
        if last is None:
            raise JobError("no_chain")
        return last

    def _catch_up(self, outcome, last):
        """Give the Hub the last good run when an earlier command could not. A failure here does not stop a new run."""
        try:
            if not self._hub.pending(last):
                return False
            self._copy(outcome, last)
        except JobError as error:
            outcome.hub = error.code
            return False
        return True

    def _copy(self, outcome, run):
        try:
            self._hub.copy(run)
        except JobError as error:
            outcome.hub = error.code
            raise
        outcome.hub = "copied"

    def _sources(self, folder, month):
        """(AutoCount's files, the month to report, the set from SiteGiant)"""
        autocount = AutoCountFiles(self._settings, self._now)
        return autocount, month or autocount.newest_month, PulledFiles(folder or self._settings.incoming_folder)

    @staticmethod
    def _refuse_used(pulled, last):
        """Before anything is copied: the copy has only what is on the list."""
        if pulled.is_used(last):
            raise JobError("already_used")

    def _check(self, pulled, last, month, fewer_ok):
        return pulled.check(month, self._now.date(), self._settings.max_files_age_days, last, fewer_ok)

    def _new_result(self, last, folder, month, fewer_ok, keep):
        """(the good run, None), or for a trial (None, its facts)."""
        autocount, month, pulled = self._sources(folder, month)
        self._refuse_used(pulled, last)
        run, result, raw = self._history.begin(last, self._now.date())
        try:
            pulled = pulled.copy_to(raw)
            rows, returns, exported = self._check(pulled, last, month, fewer_ok)
            sales_files = autocount.copy_to(raw / "autocount", self._settings.first_day, NetSales(last.net_sales).read_on)
            feed = autocount.copy_margin_feed_to(raw / "autocount")
            receives, receive_rows = StockReceives(self._settings.stock_receives_folder, self._now.date()).copy_newest_to(
                raw / "receives", last.record["rows"], fewer_ok)
            shopee = ShopeeOwnFiles(self._settings.shopee_folder)
            shopee_files = shopee.copy_new_to(raw / "shopee", last.record["shopee_used"])
            facts = self._match(result, last, month, autocount.read_on, pulled, sales_files, feed, receives, shopee_files)
            used = shopee.used(facts.shopee_check_done)
            self._check_chain(result, last)
            if not keep:
                trials = self._settings.work_folder / "trials"
                trials.mkdir(exist_ok=True)
                name = f"{self._now:%Y%m%d-%H%M%S}"
                _patiently(lambda: os.rename(result, trials / name))
                return None, {"month": str(month), "orders_without_reason": facts.without_reason, "shopee_note": shopee.note, "lines_missing": facts.lines_missing,
                              "returned_items_not_read": facts.returned_items_not_read, **facts.stock_receives}
            good = self._history.commit(run, result, raw, {
                "previous": last.id, "made_at": self._now.isoformat(timespec="seconds"), "started_from_hand": False, "month": str(month),
                "autocount_read_on": str(autocount.read_on), "pulled_on": str(pulled.pulled_on), "rows": {**last.record["rows"], **rows, **receive_rows},
                "returns": sorted(returns), "exported": exported.isoformat(),
                "orders_without_reason": facts.without_reason, "changed_after_confirmed": facts.changed_after_confirmed,
                "run_again": facts.run_again, "lines_missing": facts.lines_missing, "returned_items_not_read": facts.returned_items_not_read,
                "shopee_used": sorted({*last.record["shopee_used"], *used}),
                "shopee_checked_to": facts.shopee_checked[1] and str(facts.shopee_checked[1]), "shopee_note": shopee.note, **facts.stock_receives})
            return good, None
        except (marketplace_match.MatchError, ms.StatementError) as error:
            raise JobError("match_stopped", detail=str(error)) from None
        finally:
            for left in (result, raw):
                shutil.rmtree(left, ignore_errors=True)  # after a good run neither is there any more

    def _match(self, result, last, month, read_on, pulled, sales_files, feed, receives, shopee_files):
        """The same command a person gives, with its screen kept beside the result."""
        screen = io.StringIO()
        no_sale_yet = SALES_FILE.format(marketplace_sales.Month.of(read_on)) not in [path.name for path in sales_files]  # AutoCountFiles has checked that
        args = marketplace_match.read_arguments([
            "--settings", str(self._settings.match_settings), "--out", str(result), "--previous", str(last.folder), "--month", str(month),
            "--autocount-read-on", str(read_on), *(["--no-sale-yet"] if no_sale_yet else []), "--sales-lines", *map(str, sales_files), "--sitegiant-payments", *pulled.paths(*PAYMENTS),
            "--sitegiant-returns", *pulled.paths(RETURNS), "--sales-feed", str(feed), *(["--stock-receives", str(receives)] if receives else []),
            *(["--shopee-files", *map(str, shopee_files)] if shopee_files else [])])
        with contextlib.redirect_stdout(screen):
            facts = marketplace_match.run_sales(args, self._now.date())
        (result / SCREEN_FILE).write_text(screen.getvalue(), encoding="utf-8")
        return facts

    @staticmethod
    def _check_chain(result, last):
        """The match keeps every Confirmed figure. This makes sure of it, whatever is changed there one day."""
        new = marketplace_sales.Reported.load((result / REPORTED_FILE).read_text(encoding="utf-8"))
        before = _confirmed(last.reported.months)
        if not _keeps(_confirmed(new.months), before) or not _keeps(NetSales((result / NET_SALES_FILE).read_bytes()).confirmed, before):
            raise JobError("confirmed_lost")

    def start_from(self, folder, return_list):
        """Take the result of a run by hand as the last good run. The Hub's file is not touched.

        `return_list` is the one that run read. Returns how many returns of the last good run are not on it.
        """
        last = self._history.last()
        try:
            files = {name: (Path(folder) / name).read_bytes() for name in (REPORTED_FILE, NET_SALES_FILE)}
            confirmed = _confirmed(marketplace_sales.Reported.load(files[REPORTED_FILE].decode("utf-8")).months)
            if confirmed != NetSales(files[NET_SALES_FILE]).confirmed:
                raise ValueError
        except (OSError, ValueError, ms.StatementError):
            raise JobError("not_a_result") from None
        if last and not _keeps(confirmed, _confirmed(last.reported.months)):
            raise JobError("confirmed_lost")
        returns, exported = self._returns_by_hand(return_list, files[REPORTED_FILE])
        if last and exported < last.exported:  # the chain never goes back
            raise JobError("old_export", RETURNS)
        run, result, raw = self._history.begin(last, self._now.date())
        result.mkdir()
        for name, data in files.items():
            (result / name).write_bytes(data)
        self._history.commit(run, result, raw, {
            "previous": last.id if last else None, "made_at": self._now.isoformat(timespec="seconds"), "started_from_hand": True, "month": None, "pulled_on": None, "exported": exported.isoformat(),
            "rows": last.record["rows"] if last else {}, "returns": sorted(returns), "shopee_used": last.record["shopee_used"] if last else []})
        return len(last.returns - returns) if last else 0

    @staticmethod
    def _returns_by_hand(path, reported):
        """The returns on that list and when it was exported, when it is one that the run by hand read."""
        try:
            if _sha(Path(path).read_bytes()) not in marketplace_sales.Reported.load(reported.decode("utf-8")).files:
                raise JobError("wrong_returns")
            rows, _, exported = _read_export(path, RETURNS, RETURNS)
            return _returns(rows), max(exported)
        except (JobError, OSError, ms.StatementError):
            raise JobError("wrong_returns") from None

    def undo_hub_copy(self):
        self._hub.undo()


# ---------------------------------------------------------------------------------------------
# Command line


def _said(code, where="", *more):
    """Say how it ended, in one or two plain lines, and return the exit code."""
    number, sentence = CODES[code]
    stream = sys.stderr if number else sys.stdout
    text = "\n".join([f"{sentence} ({code}){': ' + where if where else ''}", *more])
    # A letter that the screen or the file behind it does not have becomes "?": the run is over, and the name of a file must not turn it into an error.
    letters = getattr(stream, "encoding", None) or "utf-8"
    print(text.encode(letters, "replace").decode(letters), file=stream)
    return number


def _run_said(outcome):
    facts = outcome.trial or (outcome.good.record if outcome.good and outcome.code in ("done", "hub_caught_up") else None)
    more = []
    if facts:
        more.append(f"Newest month: {facts['month']}. Orders without a reason: {facts['orders_without_reason']}. Shopee's own files: {facts['shopee_note']}.")
        day, warning = (facts.get(name) for name in marketplace_items.LIST_FACTS)
        more.append(f"Goods received back: {f'list of {day}' if day else 'no list, only goods with a credit note count'}.")
        more += [f"CHECK: {warning}."] if warning else []
        changed = [c for c in facts.get("changed_after_confirmed", []) if c["new"]]
        more += [f"CHECK: {c['channel']} {c['month']} changed after it was Confirmed." for c in changed]
        lacks = facts.get("lines_missing")
        more += [f"CHECK: the payment report lines of {', '.join(lacks)} are not in the file. The runbook says how to bring them in."] if lacks else []
        unread = facts.get("returned_items_not_read")
        more += [f"CHECK: {', '.join(unread)} could not be read, so some returned items can stand as SiteGiant has them. The next run reads it again."] if unread else []
        more += [f"CHECK: {month} can settle now. Export its reports and run it again." for month in facts.get("run_again", [])]
    elif outcome.hub == "copied":
        more.append("The result of the run before reached the Hub.")
    return _said(outcome.code, outcome.where, *more)


def _month(text):
    try:
        return marketplace_sales.Month.parse(text)
    except ms.StatementError:
        raise argparse.ArgumentTypeError("write the month as YYYY-MM") from None


def _arguments(argv):
    parser = argparse.ArgumentParser(description="Weekly marketplace net sales, after SiteGiant's files are there.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("check-settings", "read the settings and stop"), ("check-files", "check a set of files and stop"),
                       ("run", "check the files, run the match, give the Hub the result"),
                       ("start-from", "go on from the result folder of a run by hand"),
                       ("undo-hub-copy", "put the Hub's file from before the last copy back")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--config", required=True, help="private settings file; see config/marketplace_weekly.example.json")
        if name in ("check-files", "run"):
            command.add_argument("--files", help="folder with the set and its pulled_files.json; without it the incoming folder of the settings")
            command.add_argument("--month", type=_month, help="the newest month of the set, when it is not the newest one there is")
            command.add_argument("--fewer-rows-ok", action="store_true", help="a person looked: Lazada's report or the list of goods received back really got shorter")
        if name == "run":
            command.add_argument("--no-hub", action="store_true", help="a trial: keep the result apart and change nothing else")
        if name == "start-from":
            command.add_argument("--folder", required=True, help="the --out folder of the run by hand")
            command.add_argument("--returns", required=True, help="the return list that run read")
    return parser.parse_args(argv)


def main(argv=None, now=None):
    args = _arguments(argv)
    clock = (now or (lambda: datetime.now(SGT)))().replace(tzinfo=None)
    try:
        settings = Settings.load(args.config)
        if args.command == "check-settings":
            return _said("settings_ok")
        with RunLock(settings.work_folder):
            job = WeeklyJob(settings, clock)
            if args.command == "run":
                return _run_said(job.run(args.files, args.month, args.fewer_rows_ok, not args.no_hub))
            if args.command == "check-files":
                job.check_files(args.files, args.month, args.fewer_rows_ok)
                return _said("files_ok")
            if args.command == "start-from":
                gone = job.start_from(args.folder, args.returns)
                return _said("started", "", *([f"CHECK: returns of the last run that are not on this list: {gone}."] if gone else []))
            job.undo_hub_copy()
            return _said("undone")
    except JobError as error:
        return _said(error.code, error.where)
    except OSError:
        return _said("work_folder_error")


if __name__ == "__main__":
    sys.exit(main())
