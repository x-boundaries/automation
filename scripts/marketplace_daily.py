"""The marketplace job by itself: what starts every morning (#520 row 90).

It starts every day and does something only when a visit is due. Then it takes the new set of SiteGiant's files, runs
the weekly job on it (marketplace_weekly.py) and tells somebody by email when a person has to act or a Confirmed figure
changed. The same settings file is used, with its `email` block.

    python scripts/marketplace_daily.py check-settings --config FILE
    python scripts/marketplace_daily.py run            --config FILE
    python scripts/marketplace_daily.py send-test      --config FILE    made-up emails, one of each kind

What always holds:

- A visit is due on Mondays, on the 2nd, and on the 38th day after a month ended, when that month can be Confirmed. It
  stays due until a set was used, so the next morning makes up for a failure or a PC that was off.
- With the route `folder` a morning without a new set is no failure, and nobody is emailed: nobody promised one.
- An email goes to the alert workflow of n8n on this PC, which sends it. One that n8n did not take is kept and sent
  again the next morning. It can come twice when the PC stops right after it was sent. It is never lost.
- A failure is told once, on its second morning: most are over by then. AutoCount's files have an email of their own.
- Whatever the good runs since the last email changed is told, also when a person started them.
- Copies of the files are deleted after 90 days, never those of the last two good runs, and what a stopped run left at once.
- The status file for the daily health check has codes, days and counts only. The email has months, channels and sums.

Exit codes as in marketplace_weekly.py. Standard library only. Docs: docs/marketplace_returns.md, "The job by itself".
"""

import argparse
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import marketplace_weekly as weekly
import xb_daily_health as health

STATE_SCHEMA = "xb.marketplace_daily.state.v1"
STATUS_SCHEMA = "xb.marketplace_daily.status.v1"
ALERT_SCHEMA = "xb.marketplace_daily.alert.v1"
FOLDER, STATE_FILE, STATUS_FILE = "daily", "state.json", "last_run_status.json"  # all in the work folder

KEEP_FILES_DAYS = 90
MONTH_CAN_CLOSE = 38  # days after its end: a return is usual for 35, and SiteGiant's newest Lazada entry can be two days behind
JUMP = 5  # more orders without a reason than the run before. A report made with a filter on lacks many; a normal week has none or a few
MAX_CHANGES = 20  # rows in one email
EMAIL_KEYS = {"webhook_url", "auth_header_name", "secret_credential_target", "timeout_seconds"}

NOTHING_DUE = "nothing_due"
NOT_EMAILED = ("autocount_missing", "autocount_failed", "autocount_old", "autocount_incomplete")  # the nightly extract sends its own
# What a person can put right with a new set of files. Every other failure is for whoever looks after the job.
ABOUT_THE_FILES = ("list_missing", "receipt_invalid", "set_incomplete", "file_missing", "file_incomplete", "file_unreadable", "wrong_report",
                   "empty_report", "wrong_month", "rows_differ", "fewer_rows", "returns_missing", "old_export", "already_used")
ABOUT_THE_GOODS_LIST = ("receives_missing", "receives_wrong_day")  # it comes from AutoCount; `fewer_rows` can be about it too


def newest_due_day(today):
    """The last day up to `today` on which a visit was due."""
    day = today
    while not (day.weekday() == 0 or day.day == 2 or (day - timedelta(days=MONTH_CAN_CLOSE - 1)).day == 1):
        day -= timedelta(days=1)
    return day


# ---------------------------------------------------------------------------------------------
# What the next morning needs


@dataclass
class State:
    visited_on: date = None  # the last day on which a set was used
    failed_on: dict = field(default_factory=dict)  # {code: the mornings that ended with it since then}
    failures_told: list = field(default_factory=list)  # the codes among them that had their email
    told_run: str = None  # everything the good runs up to this one changed is told, or waits below
    emails: list = field(default_factory=list)  # alerts that n8n has not taken yet, oldest first

    @classmethod
    def load(cls, path):
        """An unreadable one stops the job: without it a change could be told never, or for a second time."""
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return cls()
        try:
            raw = weekly._json(data)
            if raw.pop("schema") != STATE_SCHEMA or not all(isinstance(raw[key], list) for key in ("emails", "failures_told")):
                raise ValueError
            raw["visited_on"] = raw["visited_on"] and date.fromisoformat(raw["visited_on"])
            raw["failed_on"] = {code: [date.fromisoformat(day) for day in days] for code, days in raw["failed_on"].items()}
            return cls(**raw)
        except (AttributeError, KeyError, TypeError, ValueError):
            raise weekly.JobError("work_folder_error", "state.json") from None

    def save(self, path):
        weekly._write_json(path, {"schema": STATE_SCHEMA, "visited_on": self.visited_on and str(self.visited_on),
                                  "failed_on": {code: list(map(str, days)) for code, days in self.failed_on.items()},
                                  "failures_told": self.failures_told, "told_run": self.told_run, "emails": self.emails})

    def failed_mornings(self):
        return sorted({day for days in self.failed_on.values() for day in days})

    def fail(self, code, day):
        """Since when, if this failure needs its email now, else None: on the second morning that fails, and again for each other code on its own second."""
        self.failed_on[code] = sorted({*self.failed_on.get(code, []), day})
        mornings = self.failed_on[code] if self.failures_told else self.failed_mornings()
        if len(mornings) < 2 or code in self.failures_told or code in NOT_EMAILED:
            return None
        self.failures_told.append(code)
        return mornings[0]

    def nothing_failed(self):
        self.failed_on, self.failures_told = {}, []


# ---------------------------------------------------------------------------------------------
# The emails


class Alerts:
    """The closed events that n8n-workflows/marketplace_net_sales_alert.workflow.json turns into one email each."""

    @staticmethod
    def failure(code, where, since):
        goods_list = code in ABOUT_THE_GOODS_LIST or (code, where) == ("fewer_rows", weekly.RECEIVES)
        kind = "goods_list_not_used" if goods_list else "files_not_used" if code in ABOUT_THE_FILES else "job_stopped"
        a_list = weekly.StockReceives.NAMES.fullmatch(where)
        if a_list:  # the rest of its name can be anything, and n8n refuses an email that names another system
            where = f"{a_list[1]}.csv"
        where = where if re.fullmatch(r"[A-Za-z0-9 ,._-]{0,60}", where) else ""
        return {"schema": ALERT_SCHEMA, "kind": kind, "test": False, "code": code, "what": weekly.CODES[code][1], "where": where, "since": str(since)}

    @staticmethod
    def sign_in(since):
        """For the route that signs in by itself (#520 row 91). Until then only `send-test` sends it."""
        return {"schema": ALERT_SCHEMA, "kind": "sign_in_needed", "test": False, "since": str(since)}

    @staticmethod
    def result(run, before):
        """What a good run changed that somebody has to look at, or None. `before` is the run it went on from."""
        changes = [Alerts._change(c) for c in run.record.get("changed_after_confirmed", []) if c["new"]]
        now, last = run.record.get("orders_without_reason"), before.record.get("orders_without_reason") if before else None
        jumped = now is not None and last is not None and now - last >= JUMP
        if not changes and not jumped:
            return None
        return {"schema": ALERT_SCHEMA, "kind": "result_changed", "test": False, "run": run.id, "changes": changes[:MAX_CHANGES],
                "more_changes": max(0, len(changes) - MAX_CHANGES), "without_reason": {"before": last, "now": now} if jumped else None}

    @staticmethod
    def _change(c):
        """The month's own figure when that moved, else its orders that did. Cents without GST."""
        of_month = c["month_confirmed"] is not None and c["month_now"] != c["month_confirmed"]
        confirmed, now = (c["month_confirmed"], c["month_now"]) if of_month else (c["orders_confirmed"], c["orders_now"])
        return {"month": c["month"], "channel": c["channel"], "of": "month" if of_month else "orders", "orders": c["orders"], "confirmed": confirmed, "now": now}

    @staticmethod
    def made_up(today):
        """One of each kind, with nothing real in it."""
        change = {"month": "2020-01", "channel": "Shopee", "of": "month", "orders": 2, "confirmed": 123456, "now": 120000}
        return [{**event, "test": True} for event in (
            Alerts.failure("rows_differ", "Lazada payments 2020-01", today), Alerts.failure("receives_missing", "", today),
            Alerts.failure("last_run_damaged", "", today), Alerts.sign_in(today),
            {"schema": ALERT_SCHEMA, "kind": "result_changed", "test": True, "run": f"0000-{today:%Y%m%d}", "changes": [change], "more_changes": 0,
             "without_reason": {"before": 0, "now": JUMP}})]


class Email:
    """Hands one alert to n8n on this PC, the way the daily health check hands over its own."""

    def __init__(self, raw, read_secret=None, post=None):
        self._send = self._checked(raw)
        self._read_secret, self._post = read_secret or health.read_credential_secret, post or health.post_event

    @staticmethod
    def _checked(raw):
        def need(good, key):
            if not good:
                raise weekly.JobError("settings_invalid", key)
        need(isinstance(raw, dict) and set(raw) == EMAIL_KEYS, "email")
        for key, pattern in (("webhook_url", health.WEBHOOK_RE), ("auth_header_name", health.HEADER_RE), ("secret_credential_target", health.CREDENTIAL_TARGET_RE)):
            need(isinstance(raw[key], str) and pattern.fullmatch(raw[key]) and health.PLACEHOLDER not in raw[key], f"email.{key}")
        need(raw["auth_header_name"].lower() not in health.RESERVED_HEADERS, "email.auth_header_name")
        need(type(raw["timeout_seconds"]) is int and 5 <= raw["timeout_seconds"] <= 60, "email.timeout_seconds")
        return raw

    def was_sent(self, event):
        return health.send_event(event, self._send, cred_reader=self._read_secret, poster=self._post)[0] == "posted"


# ---------------------------------------------------------------------------------------------
# The job


class DailyJob:
    def __init__(self, settings, email, now):
        self._settings, self._email, self._now = settings, email, now
        self._folder = settings.work_folder / FOLDER
        self._history = weekly.RunHistory(settings.work_folder, settings.raw_folder)

    def run(self):
        """(code, where). Whatever happens, the status file says how the morning ended."""
        state, code, where, last, cleaned = State(), "internal_error", "", None, True
        try:
            state = State.load(self._folder / STATE_FILE)
            code, where = self._morning(state)
            last = self._history.last()
            cleaned = self._clean_up(last)
        except weekly.JobError as error:
            code, where = error.code, error.where
        except OSError:
            code, where = "work_folder_error", ""
        except Exception:  # the task must leave a status whatever is wrong
            code, where = "internal_error", ""
        self._write_status(code, state, last, cleaned)
        return code, where

    def _morning(self, state):
        path, today = self._folder / STATE_FILE, self._now.date()
        first = state.told_run is None and self._last_id()  # what was there before the first morning, a person has seen on the screen
        state.told_run = state.told_run or first or None
        state.save(path)
        code, where = NOTHING_DUE, ""
        if state.visited_on is None or state.visited_on < newest_due_day(today):
            code, where, visited_on = self._visit()
        try:
            self._tell_results(state)
        except weekly.JobError as error:
            code, where = error.code, error.where
        if code in ("done", "hub_caught_up"):
            state.visited_on = visited_on
            state.nothing_failed()
        elif code == "no_new_files":  # somebody took the bad set away, so nothing is wrong any more
            state.nothing_failed()
        elif code != NOTHING_DUE:
            since = state.fail(code, today)
            if since:
                state.emails.append(Alerts.failure(code, where, since))
        state.save(path)
        for event in list(state.emails):  # one that n8n always refuses does not hold back the next
            if self._email.was_sent(event):
                state.emails.remove(event)
                state.save(path)
        return code, where

    def _last_id(self):
        try:
            return getattr(self._history.last(), "id", None)
        except weekly.JobError:
            return None  # the visit says what is wrong with it

    def _visit(self):
        """(code, where, the day of its good run): how the weekly job ended on the files that are there.

        When only the Hub got an earlier result, that day is not today, and today's visit still waits for its set.
        """
        job = weekly.WeeklyJob(self._settings, self._now)
        outcome = job.run(None, None, False, True) if self._new_files() else job.without_files()
        return outcome.code, outcome.where, outcome.good and outcome.good.made_on

    def _new_files(self):
        """Whether the incoming folder has a set that no good run read whole. One that cannot be read is new: the run says what is wrong."""
        try:
            files = weekly.PulledFiles(self._settings.incoming_folder).files
            last = self._history.last()
        except weekly.JobError as error:
            return error.code != "no_files"
        return last is None or any(f.checksum not in last.reported.files for f in files)

    def _tell_results(self, state):
        """Queue an email for each good run that nobody was told of. It is kept together with the note of the run, so neither goes alone."""
        runs = self._history.since(state.told_run)
        for before, run in zip([None, *runs], runs):
            if state.told_run is None or run.id > state.told_run:
                event = Alerts.result(run, before)
                state.emails += [event] if event else []
                state.told_run = run.id

    def _clean_up(self, last):
        """Whether the copies that are too old are gone. One that another program holds is tried again tomorrow."""
        try:
            self._history.clear_stopped(last)
            self._history.delete_old_files(self._now, KEEP_FILES_DAYS)
        except OSError:
            return False
        return True

    def _write_status(self, code, state, last, cleaned):
        record = last.record if last else {}
        weekly._write_json(self._folder / STATUS_FILE, {
            "schema": STATUS_SCHEMA, "finished_at": self._now.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "code": code, "exit": _exit(code),
            "failed_mornings": len(state.failed_mornings()),
            "good_set_of": record.get("pulled_on") or (last and str(last.exported.date())),
            "sign_in_needed": False,  # for the route that signs in by itself (#520 row 91)
            "emails_waiting": len(state.emails), "old_files_left": not cleaned})


# ---------------------------------------------------------------------------------------------
# Command line


def _exit(code):
    return 0 if code == NOTHING_DUE else weekly.CODES[code][0]


def _said(code, where=""):
    if code == NOTHING_DUE:
        print(f"No visit is due today. ({code})")
        return 0
    return weekly._said(code, where)


def main(argv=None, now=None, read_secret=None, post=None):
    parser = argparse.ArgumentParser(description="The marketplace job by itself: started every morning, busy only when a visit is due.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("check-settings", "read the settings and stop"), ("run", "one morning"), ("send-test", "send one made-up email of each kind")):
        commands.add_parser(name, help=text).add_argument("--config", required=True, help="the private settings file of marketplace_weekly.py")
    args = parser.parse_args(argv)
    clock = (now or (lambda: datetime.now(weekly.SGT)))().replace(tzinfo=None)
    try:
        settings = weekly.Settings.load(args.config)
        email = Email(weekly._json(Path(args.config).read_bytes()).get("email"), read_secret, post)
        if args.command == "check-settings":
            return _said("settings_ok")
        if args.command == "send-test":
            sent = [email.was_sent(event) for event in Alerts.made_up(clock.date())]
            print(f"n8n took {sum(sent)} of {len(sent)} test emails.")
            return 0 if all(sent) else 1
        with weekly.RunLock(settings.work_folder):
            return _said(*DailyJob(settings, email, clock).run())
    except weekly.JobError as error:
        return _said(error.code, error.where)
    except OSError:
        return _said("work_folder_error")


if __name__ == "__main__":
    sys.exit(main())
