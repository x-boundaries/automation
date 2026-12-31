"""The month job: the file desk by itself, and one email a day while a file of a month is missing (#520 row 224).

The Windows task \\XB\\XB-MonthlyFiles starts it every few minutes (install_marketplace_month_task.ps1). Each run is one look of the
file desk (marketplace_file_desk.py), with the same settings file and work folder, and then the reminder.

    python scripts/marketplace_month_job.py check-settings --settings FILE
    python scripts/marketplace_month_job.py run            --settings FILE
    python scripts/marketplace_month_job.py send-test      --settings FILE    a made-up reminder

What always holds:

- Two runs never go at once: they share the lock of the file desk, which a run by hand takes too.
- The reminder goes once a day, from REMIND_FROM on, for every month whose files can be downloaded, until all five are in and good.
  Only what is left out on purpose or waits for another file is not asked for. Then it is silent.
- It goes to the alert workflow of n8n on this PC. The recipients are in n8n only, and nothing of an email is in the log.
- One that n8n did not take is tried again at every look of the day. The day is noted before the first try, so a work folder that cannot
  be written sends nothing, and the key of an email has its day: n8n folds a second one within the hour.
- Without the block `reminder` in the settings no email goes. The file desk works as before.
- The status file for the daily health check has codes, days and counts only.

Exit codes are those of the file desk: 0 done, 1 a person has to look at a file, 2 stopped, or something is wrong on this PC.
"""

import argparse
import contextlib
import re
import sys
import unicodedata
from datetime import datetime, time as day_time, timedelta
from pathlib import Path

import marketplace_daily as daily
import marketplace_file_desk as desk
import marketplace_statements as ms
from marketplace_file_kinds import State, Why
from marketplace_sales import Month
from marketplace_weekly import SGT, JobError, RunLock, _json, _write_json

STATUS_SCHEMA, STATE_SCHEMA = "xb.marketplace_month_job.status.v1", "xb.marketplace_month_job.state.v1"
STATUS_FILE, STATE_FILE, SCREEN_FILE = "last_run_status.json", "reminder_state.json", "last_run.txt"  # all in the work folder

REMIND_FROM = day_time(9)
NO_LONGER_WAIT = day_time(12)  # until then a file that is still arriving gets a few more looks before it is called missing
HUB_PAGE = re.compile(r"https://claude\.ai/[A-Za-z0-9/_-]{1,100}")  # as long as the email has room for
MOST_MONTHS, MOST_OTHERS = 3, 8  # in one email: with the lengths below as much as n8n takes
TO_DO = {desk.MISSING, desk.WRONG_FILE, desk.DAYS_MISSING, desk.CANNOT_READ, desk.DIFFERS, desk.NEW_LINE, desk.NOT_CHECKED}
LOOKED_INTO = {desk.NEW_LINE, desk.NOT_CHECKED}  # a download does not help
NOT_SETTLED = {why.code for why in desk.NOTHING_TO_DO}

DONE, STOPPED, PC_PROBLEM, INTERNAL_ERROR = "done", "stopped", "pc_problem", "internal_error"
OFF, NOTHING_MISSING, NOT_YET, SENT, FAILED = "off", "nothing_missing", "not_yet", "sent", "failed"


# ---------------------------------------------------------------------------------------------
# The reminder


def _plain(text, most):
    """A text for the email, which takes ASCII only. A name in capitals could be the one of another job, and n8n refuses those."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[A-Z][A-Z0-9-]{4,}", lambda found: found[0].lower(), re.sub(r"[^\x20-\x7e]", " ", text)).strip()
    return text if len(text) <= most else text[:most - 3] + "..."


def _name(text):
    name = _plain(text, 80)
    stem = name.rpartition(".")[0] if "." in name else name
    return name if re.search(r"[A-Za-z0-9]", stem) else "A file whose name cannot be shown here"


def _reason(words):
    """As many whole sentences as an email has room for."""
    while len(words) > 200 and ". " in words:
        words = words.rpartition(". ")[0] + "."
    return _plain(words, 200)


class Reminder:
    """What one list of the file desk asks people for."""

    def __init__(self, raw, today):
        self._raw = raw
        self._months = []  # (month, its rows with something to do)
        for entry in raw["months"]:
            rows = [row for row in entry["files"] if row["status"] in TO_DO]
            if rows and today >= Month.parse(entry["month"]).last + timedelta(days=desk.MISSING_FROM):
                self._months.append((entry["month"], rows))

    @property
    def count(self):
        return sum(len(rows) for _, rows in self._months)

    @property
    def can_change_by_itself(self):
        """Whether the next look can say something else without a person: a file is arriving, or another program has one open."""
        return any(row["reason"] in NOT_SETTLED for row in (*self._raw["loose"], *self._raw["not_readable"])) or any(
            row["status"] == desk.NOT_CHECKED for _, rows in self._months for row in rows)

    def event(self, day, page, test=False):
        others = self._others()
        return {
            "schema": daily.ALERT_SCHEMA, "kind": "files_missing", "test": test, "day": str(day), "page": page,
            "months": [{"month": month, "files": [self._file(row) for row in rows]} for month, rows in self._months[:MOST_MONTHS]],
            "more_months": max(0, len(self._months) - MOST_MONTHS), "others": others[:MOST_OTHERS], "more_others": max(0, len(others) - MOST_OTHERS)}

    @staticmethod
    def _file(row):
        help_ = "Nothing to download: it is looked into. If this stays, tell the owner." if row["status"] in LOOKED_INTO else row["path"]
        return {"name": _plain(row["name"], 40), "status": _plain(row["words"], 80), "choose": "" if row["status"] in LOOKED_INTO else _plain(row["choose"], 40),
                "where": _plain(help_, 200)}

    def _others(self):
        """The files that were sent and do not count, and those that are in and cannot be read. The parts of one file are one line."""
        found = {}
        for _, rows in self._months:
            for row in rows:
                if row["status"] == desk.WRONG_FILE:
                    found[row["file"], row["why"].removeprefix(f"{row['file']}: ")] = "Not used"
        for row in self._raw["loose"]:
            if row["code"] != State.HAVE_IT.value and row["reason"] not in NOT_SETTLED:
                found[row["name"], row["words"]] = "Not used"
        for row in self._raw["not_readable"]:
            found[row["name"] or f"{row['platform']}'s income files together", row["words"]] = "Cannot be read"
        return [{"name": _name(name), "status": status, "why": _reason(words)} for (name, words), status in found.items()]


def made_up(today, page):
    """A reminder with nothing real in it."""
    row = {"path": "My Income: the days, then Export", "choose": "1 to 31 Jan 2020", "why": "", "file": ""}
    months = [{"month": "2020-01", "files": [{**row, "name": "Made-up income file", "status": desk.MISSING, "words": "Missing"},
                                             {**row, "name": "Made-up balance list", "status": desk.DAYS_MISSING, "words": "Days missing: 30 to 31 Jan 2020"}]}]
    loose = [{"name": "made-up.xlsx", "code": State.CHANGED.value, "reason": Why.CUT_OFF.code, "words": Why.CUT_OFF.value[1]}]
    return Reminder({"months": months, "loose": loose, "not_readable": []}, today).event(today, page, test=True)


class Settings:
    """The settings of the file desk, with the block `reminder` when there is one."""

    def __init__(self, path, read_secret=None, post=None):
        self.desk = desk.Settings.load(path)
        self.page, self.email, raw = None, None, self.desk.reminder
        if raw is None:
            return
        page = raw.get("hub_page") if isinstance(raw, dict) else None
        if not isinstance(page, str) or not HUB_PAGE.fullmatch(page) or "REPLACE" in page:
            raise desk.Stopped("the setting reminder.hub_page is missing, unknown or not right")
        try:
            self.email = daily.Email({key: value for key, value in raw.items() if key != "hub_page"}, read_secret, post)
        except JobError as error:
            raise desk.Stopped(f"the setting {error.where.replace('email', 'reminder', 1)} is missing, unknown or not right") from None
        self.page = page


# ---------------------------------------------------------------------------------------------
# The job


class Notes:
    """Which day the last reminder went, and which day has one that n8n did not take yet."""

    def __init__(self, folder):
        self._path = folder / STATE_FILE
        try:
            raw = _json(self._path.read_bytes()) or {}
        except FileNotFoundError:
            raw = {}
        self.sent_on, self.unsent_of = raw.get("sent_on"), raw.get("unsent_of")

    def save(self, sent_on, unsent_of):
        if (sent_on, unsent_of) != (self.sent_on, self.unsent_of):
            _write_json(self._path, {"schema": STATE_SCHEMA, "sent_on": sent_on, "unsent_of": unsent_of})
            self.sent_on, self.unsent_of = sent_on, unsent_of


class MonthJob:
    """One run: a look of the file desk, the reminder, the status file. The caller holds the lock."""

    def __init__(self, settings, clock, settle):
        self._settings, self._work, self._clock, self._settle = settings, settings.desk.work, clock, settle

    def run(self):
        """The exit code. Whatever happens, the status file says how the run ended."""
        code, exit_code, reminder = INTERNAL_ERROR, 2, None
        try:
            now = self._clock()
            exit_code, raw = desk.one_look(self._settings.desk, now, self._settle, acts=True)
            code = PC_PROBLEM if exit_code == 2 else DONE
            reminder = Reminder(raw, now.date())
        except (desk.Stopped, ms.StatementError) as error:
            code = STOPPED
            print(f"Stopped: {error}")
        except Exception as error:  # its own words can hold a word of a file
            print(f"Stopped: something went wrong on this PC ({type(error).__name__})")
        email, unsent_of = self._remind(reminder)
        print(f"Reminder: {email.replace('_', ' ')}")
        _write_json(self._work / STATUS_FILE, {
            "schema": STATUS_SCHEMA, "finished_at": f"{self._clock():%Y-%m-%dT%H:%M:%S}+08:00", "code": code, "exit": exit_code,
            "files_to_do": reminder.count if reminder else None, "reminder": email, "unsent_of": unsent_of})
        return exit_code

    def _remind(self, reminder):
        """(what became of the reminder, the day of one that is not sent yet). `reminder` None: this look knows nothing."""
        if self._settings.email is None:
            return OFF, None
        now = self._clock()
        today, notes = str(now.date()), None
        try:
            notes = Notes(self._work)
            return self._decide(reminder, notes, now, today), notes.unsent_of
        except Exception as error:
            print(f"The reminder stopped ({type(error).__name__})")
            return FAILED, (notes and notes.unsent_of) or today

    def _decide(self, reminder, notes, now, today):
        if reminder is None:
            return NOT_YET
        if not reminder.count:
            notes.save(notes.sent_on, None)
            return NOTHING_MISSING
        if notes.sent_on == today:
            return SENT
        if now.time() < REMIND_FROM or now.time() < NO_LONGER_WAIT and reminder.can_change_by_itself:
            return NOT_YET
        notes.save(notes.sent_on, today)
        if not self._settings.email.was_sent(reminder.event(now.date(), self._settings.page)):
            return FAILED
        notes.save(today, None)
        return SENT


@contextlib.contextmanager
def _screen(folder):
    """The task has no window (pythonw.exe), so there what a run says goes into a file of the work folder, each run over the last."""
    if sys.stdout is not None:
        yield
        return
    with open(folder / SCREEN_FILE, "w", encoding="utf-8") as handle, contextlib.redirect_stdout(handle), contextlib.redirect_stderr(handle):
        yield


def main(argv=None, clock=lambda: datetime.now(SGT).replace(tzinfo=None), settle=None, read_secret=None, post=None):
    parser = argparse.ArgumentParser(description="The file desk by itself, and one email a day while a monthly file is missing.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("check-settings", "read the settings and stop"), ("run", "one look, and the reminder when it is due"), ("send-test", "send a made-up reminder")):
        commands.add_parser(name, help=text).add_argument("--settings", required=True, help="the private settings file of the file desk")
    args = parser.parse_args(argv)
    try:
        settings = Settings(args.settings, read_secret, post)
        work = settings.desk.work
        if not work.is_dir():
            raise desk.Stopped("the work folder is not there")
        if args.command == "check-settings":
            print(f"The settings are right. The reminder is {'on' if settings.email else 'off: they have no block for it'}.")
            return 0
        if args.command == "send-test":
            if not settings.email:
                raise desk.Stopped("the settings have no block reminder")
            sent = settings.email.was_sent(made_up(clock().date(), settings.page))
            print("n8n took the test email." if sent else "n8n did not take the test email.")
            return 0 if sent else 1
        with RunLock(work), _screen(work):
            return MonthJob(settings, clock, settle or desk.settle).run()
    except desk.Stopped as error:
        print(f"Stopped: {error}")
    except JobError:
        print("Stopped: another run is still going")
    except OSError as error:
        print(f"Stopped: the work folder cannot be used ({type(error).__name__})")
    return 2


if __name__ == "__main__":
    sys.exit(main())
