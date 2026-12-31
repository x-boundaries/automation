"""Offline tests for the month job: the file desk by itself, and one email a day while a monthly file is missing (#520 row 224).

The real command runs over made-up files in folders of its own. A stand-in takes the place of n8n; what the job hands it then goes
through the committed Code nodes of the two workflows, up to the finished email. Nothing is sent, and no task is registered.
"""

import contextlib
import dataclasses
import io
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO, REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_file_desk as desk  # noqa: E402
import marketplace_file_kinds as kinds  # noqa: E402
import marketplace_month_job as job  # noqa: E402
import test_marketplace_file_desk as desk_tests  # noqa: E402
import test_marketplace_month_files as month_tests  # noqa: E402
from tests import ops_alert_chain  # noqa: E402
from tests.email_subjects import alert_subject  # noqa: E402

WORKFLOW = REPO / "n8n-workflows" / "marketplace_net_sales_alert.workflow.json"
INSTALLER = REPO / "scripts" / "install_marketplace_month_task.ps1"
PAGE, SECRET = "https://claude.ai/made-up/hub_page-1", "MADE-UP-SECRET"
REMINDER = {"hub_page": PAGE, "webhook_url": "http://127.0.0.1:5678/webhook/made-up-path", "auth_header_name": "X-XB-Marketplace-Auth",
            "secret_credential_target": "XB-Made-Up", "timeout_seconds": 10}
PDF, INCOME, BALANCE, REPORT = desk_tests.PDF, desk_tests.INCOME, desk_tests.BALANCE, desk_tests.REPORT
MY_BALANCE, FEE = month_tests.LAZADA_BALANCE, desk_tests.base.LAZADA_HEADER.index("Fee Name")
MONDAY = datetime(2027, 1, 4, 10, 0)


def emails(*events):
    """The finished emails, through the nodes of the two workflows."""
    found = ops_alert_chain.send(WORKFLOW, "NET-SALES", [json.loads(json.dumps(event)) for event in events])
    for event, one in zip(events, found):
        if not one.get("mail"):
            raise AssertionError((event, one.get("out"), one.get("sub")))
    return found


class JobCase(desk_tests.DeskCase):
    def setUp(self):
        super().setUp()
        self.settings["reminder"] = dict(REMINDER)
        self.posts, self.answers = [], []  # what n8n got, and what it answers next: a status, or an error. Without one: 200

    def post(self, url, headers, body, timeout):
        self.assertEqual((url, headers["X-XB-Marketplace-Auth"], timeout), (REMINDER["webhook_url"], SECRET, 10))
        self.posts.append(json.loads(body))
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def job(self, now=MONDAY, expect=0, command="run", secret=lambda target: SECRET):
        (self.dir / "desk.json").write_text(json.dumps(self.settings), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = job.main([command, "--settings", str(self.dir / "desk.json")], clock=lambda: now, settle=lambda: None, read_secret=secret, post=self.post)
        self.said = out.getvalue()
        self.assertIn(code, (0, 1) if expect is None else (expect,), self.said)
        return self.status() if command == "run" else None

    def status(self):
        return json.loads((self.dir / "work" / job.STATUS_FILE).read_text(encoding="utf-8"))

    def all_filed(self):
        for name in (PDF, INCOME, BALANCE, REPORT):
            self.filed(name)
        self.settings["left_out"] = ["2026-12 lazada_balance"]


class ByItselfTest(JobCase):
    def test_a_run_files_what_came_and_says_how_it_went(self):
        self.put_parts(self.made[REPORT])
        status = self.job()
        self.assertEqual(self.there()[f"Lazada/{REPORT}"], self.made[REPORT])
        self.assertEqual(self.month()["lazada_income"], "waits")
        self.assertEqual(status, {"schema": "xb.marketplace_month_job.status.v1", "finished_at": "2027-01-04T10:00:00+08:00", "code": "done", "exit": 0,
                                  "files_to_do": 4, "reminder": "sent", "unsent_of": None})

    def test_the_settings_and_the_work_folder_of_the_runs_by_hand_are_taken_over_as_they_are(self):
        """The desk ran by hand before. Its file has no block for the email: then the desk works, and no email goes."""
        del self.settings["reminder"]
        self.put_parts(self.made[REPORT])
        self.desk()
        (self.dir / "work" / "loop.txt").write_text("made up")
        log = (self.dir / "work" / desk.LOG_FILE).read_bytes()
        self.put("export.xlsx", self.made[INCOME])
        status = self.job()
        self.assertEqual((status["reminder"], status["files_to_do"], status["unsent_of"], self.posts), ("off", 3, None, []))
        self.assertTrue((self.dir / "work" / desk.LOG_FILE).read_bytes().startswith(log))
        self.assertIn(f"Shopee/{INCOME}", self.there())
        self.settings["reminder"] = REMINDER
        self.desk()  # by hand once more: the desk knows the block

    def test_a_run_while_another_one_goes_does_nothing(self):
        self.put_parts(self.made[REPORT])
        with job.RunLock(self.dir / "work"):
            pass
        before = self.everything()
        with job.RunLock(self.dir / "work"):
            for command in (job.main, desk.main):
                (self.dir / "desk.json").write_text(json.dumps(self.settings), encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(command(["run", "--settings", str(self.dir / "desk.json")]), 2)
        self.assertEqual((self.everything(), self.posts), (before, []))

    def test_whatever_goes_wrong_the_status_says_so(self):
        self.job()
        broken = mock.patch.object(desk, "Desk", side_effect=RuntimeError("a word of a file"))
        cases = {"stopped": (lambda: os.rename(self.upload, self.dir / "away"), lambda: os.rename(self.dir / "away", self.upload)),
                 "internal_error": (broken.start, broken.stop)}
        for code, (breaks, mends) in cases.items():
            with self.subTest(code):
                breaks()
                status = self.job(expect=2, now=MONDAY + timedelta(minutes=5))
                mends()
                self.assertEqual((status["code"], status["exit"], status["files_to_do"], status["reminder"]), (code, 2, None, "not_yet"))
                self.assertNotIn("a word of a file", self.said + json.dumps(status))
        self.put("statement.pdf", self.made[PDF])
        with desk_tests.cannot_open(self.upload / "statement.pdf", 5):
            self.assertEqual(self.job(expect=2)["code"], "pc_problem")

    def test_without_a_window_there_is_no_screen_and_a_run_ends_as_with_one(self):
        """pythonw.exe has no stdout. What a run says is in the work folder, the last run only, and without private words."""
        self.put("order 12345670.csv", b"no;list")
        (self.dir / "desk.json").write_text(json.dumps(self.settings), encoding="utf-8")
        for now in (MONDAY, MONDAY + timedelta(minutes=5)):
            with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
                self.assertEqual(job.main(["run", "--settings", str(self.dir / "desk.json")], clock=lambda now=now: now, settle=lambda: None, read_secret=lambda t: SECRET, post=self.post), 1)
                self.assertEqual(desk.main(["look", "--settings", str(self.dir / "desk.json")], now=lambda: MONDAY, settle=lambda: None), 1)
        said = (self.dir / "work" / job.SCREEN_FILE).read_text(encoding="utf-8")
        self.assertEqual((said.count("STAYS"), said.count("Reminder: sent")), (1, 1))
        self.assertNotIn("12345670", said)

    def test_the_status_has_no_word_of_a_file(self):
        self.put("a private name.csv", b"no;list")
        self.job(expect=1)
        self.assertNotIn("private name", json.dumps(self.status()) + (self.dir / "work" / job.STATE_FILE).read_text())


class WhenTest(JobCase):
    """Once a day from the third on, at nine or at the first look after it, until everything is in and good."""

    def days(self):
        return [post["day"] for post in self.posts]

    def test_every_day_from_the_third_until_all_five_are_in_and_good(self):
        """A month from its second last day on, with a look every hour."""
        now, end = datetime(2026, 12, 30, 0, 20), datetime(2027, 1, 9)
        while now < end:
            if now == datetime(2027, 1, 7, 15, 20):
                self.all_filed()
            self.job(now)
            now += timedelta(hours=1)
        self.assertEqual(self.days(), [f"2027-01-0{day}" for day in (3, 4, 5, 6, 7)])
        self.assertEqual(self.status()["reminder"], "nothing_missing")

    def test_not_before_nine_and_after_a_night_that_the_pc_was_off_at_the_first_look(self):
        for now, sent in ((datetime(2027, 1, 4, 8, 59), 0), (datetime(2027, 1, 4, 9, 0), 1), (datetime(2027, 1, 4, 9, 5), 1), (datetime(2027, 1, 5, 22, 40), 2), (datetime(2027, 1, 6, 0, 20), 2)):
            self.job(now)
            self.assertEqual(len(self.posts), sent, now)

    def test_a_file_that_is_arriving_gets_time_until_noon(self):
        """Else the email calls a file missing that is in a minute later."""
        self.all_filed()
        (self.folder / "Shopee" / INCOME).unlink()
        parts = self.put_parts(self.made[INCOME], leave_out=(2,), saved=MONDAY - timedelta(minutes=1))
        self.assertEqual(self.job()["reminder"], "not_yet")
        self.put_parts(self.made[INCOME], saved=MONDAY)
        self.assertEqual((self.job(MONDAY + timedelta(minutes=5))["reminder"], self.posts), ("nothing_missing", []))
        self.assertTrue(parts)
        (self.folder / "Shopee" / INCOME).unlink()
        self.put_parts(self.made[INCOME], leave_out=(2,), saved=datetime(2027, 1, 5, 11, 59))
        self.assertEqual([self.job(datetime(2027, 1, 5, 11, 59))["reminder"], self.job(datetime(2027, 1, 5, 12, 0))["reminder"]], ["not_yet", "sent"])

    def test_the_running_month_is_nobodys_business_yet(self):
        """Somebody put the first days of January there. Its other days are not missing before February."""
        self.all_filed()
        early = "Income.released.sg.20270101_20270107.xlsx"
        self.filed(early, self.make(lambda: self.save_shopee(days="20270101_20270107", period=("2027-01-01", "2027-01-07")))[early], datetime(2027, 1, 8, 9, 0))
        self.job(datetime(2027, 1, 8, 10, 0))
        self.assertEqual((self.month("2027-01")["shopee_income"], self.posts), ("days_missing", []))

    def test_a_file_that_is_in_and_not_good_is_asked_for_too(self):
        self.all_filed()
        self.filed(INCOME, b"PK damaged")
        self.assertEqual(self.job(expect=1)["files_to_do"], 1)
        (post,) = self.posts
        self.assertEqual([(f["name"], f["status"]) for f in post["months"][0]["files"]], [("Shopee's income file", "In, cannot be read")])
        self.assertEqual([(o["name"], o["status"]) for o in post["others"]], [(INCOME, "Cannot be read")])

    def test_a_file_that_is_in_and_changes_during_the_look_gets_time_until_noon_too(self):
        """Nobody can say then whether it is good, and the list names no reason but its status."""
        self.all_filed()
        (self.folder / "Shopee" / PDF).unlink()
        finish, minutes = desk.Filed.finish, iter((1, 2))

        def changes(filed):
            self.filed(INCOME, saved=MONDAY + timedelta(minutes=next(minutes)))
            finish(filed)
        with mock.patch.object(desk.Filed, "finish", changes):
            self.assertEqual([self.job(datetime(2027, 1, 4, *at))["reminder"] for at in ((11, 59), (12, 0))], ["not_yet", "sent"])
        self.assertEqual(self.list()["not_readable"], [])
        self.assertEqual([file["status"] for file in self.posts[0]["months"][0]["files"]], ["Missing", "In, not checked"])

    def test_a_file_open_elsewhere_gets_time_until_noon_also_under_a_name_of_its_own(self):
        self.all_filed()
        (self.folder / "Shopee" / PDF).unlink()
        with desk_tests.held(self.filed("Income.released of December.xlsx", self.made[INCOME])):
            self.assertEqual([self.job(datetime(2027, 1, 4, *at), expect=None)["reminder"] for at in ((11, 59), (12, 0))], ["not_yet", "sent"])
        self.assertNotIn("not_checked", self.month().values(), "told by its reason alone")

    def test_a_file_that_stays_open_elsewhere_is_told_once(self):
        """Every file is in, so nothing is asked for. But nobody would find out that it is never checked."""
        self.all_filed()
        with desk_tests.held(self.folder / "Shopee" / INCOME):
            found = [self.job(datetime(2027, 1, day, hour, 0), expect=1)["reminder"] for day, hour in ((4, 11), (4, 13), (5, 13), (6, 13))]
        self.assertEqual((found, len(self.posts), self.posts[0]["once"]), (["not_yet", "sent", "nothing_missing", "nothing_missing"], 1, True))

    def test_a_stray_file_alone_sends_nothing(self):
        self.all_filed()
        self.put("holiday.jpg", b"\xff\xd8")
        self.assertEqual((self.job(expect=1)["reminder"], self.posts), ("nothing_missing", []))


class NothingToAskForTest(JobCase):
    """INT-AUT520-047: an email a day while a file is missing, and none when all are in."""

    def sent(self, days=5, start=MONDAY.replace(hour=13)):
        """How many emails went in so many days. Each run is a new start of the job."""
        before = len(self.posts)
        for n in range(days):
            self.job(start + timedelta(days=n), expect=None)
        return len(self.posts) - before

    def a_new_fee(self):
        line = [*next(row for row in self.lazada if row[2][3:6] == "Dec")]
        line[FEE] = "A Made-up New Fee"
        self.lazada = [*self.lazada, line]
        self.filed(REPORT, self.report())

    def my_balance_of_another_form(self):
        return self.make(lambda: self.save_lazada(header=("Day", "What", "Number", "Sum")))[MY_BALANCE]

    def test_what_is_left_out_is_never_asked_for(self):
        """Whether a file is there or not, and whatever is wrong with it."""
        self.all_filed()
        self.filed(INCOME, b"PK damaged")
        self.settings["left_out"] += ["2026-12 shopee_income"]
        self.assertEqual(self.sent(), 0)
        (self.folder / "Shopee" / BALANCE).unlink()
        self.assertEqual(self.sent(1), 1)
        self.assertEqual(([file["name"] for file in self.posts[0]["months"][0]["files"]], self.posts[0]["others"]), (["Shopee's balance list"], []), "nor beside another one")

    def test_a_damaged_file_of_two_months_is_named_while_one_of_them_needs_it(self):
        both = "Income.released.sg.20261201_20270131.xlsx"
        self.filed(both, b"PK damaged")
        for left_out, named in ((["2027-01 shopee_income"], [both]), (["2026-12 shopee_income", "2027-01 shopee_income"], [])):
            with self.subTest(left_out=left_out):
                self.posts.clear()
                self.settings["left_out"] = left_out
                self.job(datetime(2027, 2, 4 + len(left_out), 13, 0), expect=1)
                self.assertEqual(([row["name"] for row in self.list()["not_readable"]], [other["name"] for other in self.posts[0]["others"]]), ([both], named))

    def test_lazadas_my_balance_that_is_there_is_in_while_its_form_is_not_known(self):
        """A download does not help, and nobody has to change the settings for it."""
        for name, put in {"in its place": lambda: self.filed(MY_BALANCE, self.my_balance_of_another_form()), "by the button": lambda: self.put_parts(self.made[MY_BALANCE], name="tx.xlsx"),
                          "by hand": lambda: self.put("tx.xlsx", self.made[MY_BALANCE])}.items():
            with self.subTest(name):
                self.all_filed()
                self.settings["left_out"] = []
                there = put()
                self.assertEqual((self.sent(), self.status()["files_to_do"], self.status()["reminder"]), (0, 0, "nothing_missing"))
                self.assertEqual(self.month()["lazada_balance"], "cannot_read" if name == "in its place" else "missing", "the page says it as before")
                for path in there if isinstance(there, list) else [there]:
                    path.unlink()
                self.assertEqual(self.sent(1), 1, "without it the email goes")
                self.posts.clear()
                (self.dir / "work" / job.STATE_FILE).unlink()

    def test_my_balance_of_one_month_does_not_stand_for_the_next(self):
        self.all_filed()
        self.settings["left_out"] = [f"2027-01 {kind.code}" for kind in kinds.FILES if kind is not kinds.MY_BALANCE]
        self.put_parts(self.made[MY_BALANCE], name="december.xlsx", says=datetime(2027, 1, 4, 9, 0))
        self.assertEqual(self.sent(2, datetime(2027, 2, 2, 13, 0)), 1)
        self.assertEqual([month["month"] for month in self.posts[0]["months"]], ["2027-01"])
        self.put("january.xlsx", self.make(lambda: self.save_lazada(more=("x",)))[MY_BALANCE], datetime(2027, 2, 4, 9, 0))
        self.assertEqual(self.sent(2, datetime(2027, 2, 4, 13, 0)), 0)

    def test_one_my_balance_counts_for_one_month_that_was_over_when_it_was_saved(self):
        self.all_filed()
        others = [f"2027-01 {kind.code}" for kind in kinds.FILES if kind is not kinds.MY_BALANCE]
        there = self.put("one.xlsx", self.made[MY_BALANCE], datetime(2027, 2, 4, 9, 0))
        for saved, left_out in ((datetime(2027, 2, 4, 9, 0), others), (datetime(2027, 1, 31, 23, 0), [*others, "2026-12 lazada_balance"])):
            with self.subTest(saved=saved):
                os.utime(there, (desk_tests.clock(saved),) * 2)
                self.settings["left_out"] = left_out
                self.assertEqual(self.sent(1, saved.replace(month=2, day=5 + len(left_out), hour=13)), 1)
                self.assertEqual([month["month"] for month in self.posts[-1]["months"]], ["2027-01"])

    def test_a_file_of_a_known_form_that_cannot_be_read_is_asked_for_every_day(self):
        """Downloading it again helps."""
        self.all_filed()
        self.settings["left_out"] = []
        self.filed(MY_BALANCE, self.my_balance_of_another_form())
        known = tuple(dataclasses.replace(kind, look=kinds.LazadaBalance(desk_tests.LAZADA_APP)) if kind is kinds.MY_BALANCE else kind for kind in kinds.FILES)
        with mock.patch.object(kinds, "FILES", known):
            self.assertEqual(self.sent(), 5)

    def test_a_new_kind_of_line_is_told_once(self):
        self.all_filed()
        self.a_new_fee()
        self.assertEqual(self.sent(), 1)
        self.assertEqual((self.month()["lazada_income"], self.status()["files_to_do"], self.status()["reminder"]), ("new_line", 0, "nothing_missing"), "the page goes on showing it")
        self.settings["left_out"] += ["2026-12 lazada_income"]
        (self.dir / "work" / job.STATE_FILE).unlink()
        self.assertEqual(self.sent(), 0, "and not at all when it is left out")

    def test_a_month_that_does_not_add_up_is_told_once(self):
        self.all_filed()
        self.filed(PDF, self.make(lambda: self.save_pdf(total="S$301.00"))[PDF])
        self.assertEqual(self.sent(), 1)
        self.assertIn("Does not add up", {file["status"] for file in self.posts[0]["months"][0]["files"]})

    def test_what_stood_in_an_email_that_went_anyway_is_told(self):
        self.all_filed()
        self.a_new_fee()
        (self.folder / "Shopee" / PDF).unlink()
        self.assertEqual(self.sent(2), 2, "a file is missing")
        self.assertEqual({len(post["months"][0]["files"]) for post in self.posts}, {2})
        self.filed(PDF)
        self.assertEqual(self.sent(3, MONDAY + timedelta(days=2)), 0)

    def test_the_one_email_that_n8n_did_not_take_goes_the_next_day_too(self):
        self.all_filed()
        self.a_new_fee()
        self.answers = [502, 502]
        self.assertEqual([self.job(MONDAY)["reminder"], self.job(MONDAY + timedelta(days=1))["reminder"], self.job(MONDAY + timedelta(days=2))["reminder"], self.job(MONDAY + timedelta(days=3))["reminder"]],
                         ["failed", "failed", "sent", "nothing_missing"])
        self.assertEqual((len(self.posts), self.status()["unsent_of"]), (3, None))


class LostTest(JobCase):
    """A lost email is sent again. Two runs never send twice."""

    def test_an_email_that_n8n_did_not_take_goes_at_the_next_look(self):
        for n, answer in enumerate((502, OSError("no answer"), ValueError("made up"))):
            day = MONDAY + timedelta(days=n)
            self.answers = [answer]
            status = self.job(day)
            self.assertEqual((status["reminder"], status["unsent_of"], status["exit"]), ("failed", str(day.date()), 0))
            status = self.job(day + timedelta(minutes=5))
            self.assertEqual((status["reminder"], status["unsent_of"]), ("sent", None))
            self.job(day + timedelta(minutes=10))
            self.assertEqual(len(self.posts), 2 * (n + 1))
        keys = [found["out"][0]["json"]["key"] for found in emails(*self.posts[:2])]
        self.assertEqual(keys, ["files_missing:2027-01-04"] * 2, "n8n folds the second one when the first did go out")

    def test_the_health_check_of_the_next_morning_still_sees_a_lost_one(self):
        self.answers = [502]
        self.job(datetime(2027, 1, 4, 23, 0))
        self.assertEqual(self.job(datetime(2027, 1, 5, 7, 0))["unsent_of"], "2027-01-04")
        self.assertIsNone(self.job(datetime(2027, 1, 5, 9, 0))["unsent_of"])

    def test_a_lost_one_is_settled_when_everything_is_in(self):
        self.answers = [502]
        self.job()
        self.all_filed()
        self.assertEqual((self.job()["unsent_of"], len(self.posts)), (None, 1))

    def test_no_secret_in_the_credential_manager(self):
        def none(target):
            raise job.daily.health.CredentialUnavailable("made up")
        self.assertEqual((self.job(secret=none)["reminder"], self.posts), ("failed", []))

    def test_the_pc_stops_right_after_the_sending(self):
        self.answers = [desk_tests.PcStops()]
        with self.assertRaises(desk_tests.PcStops):
            self.job()
        self.assertEqual(self.job(MONDAY + timedelta(minutes=5))["reminder"], "sent")
        self.assertEqual({post["day"] for post in self.posts}, {"2027-01-04"}, "the same key, so n8n folds it")

    def test_nothing_is_sent_that_cannot_be_noted(self):
        """Else a full disk would mean an email every five minutes."""
        real = job._write_json

        def no_notes(path, raw):
            if path.name == job.STATE_FILE:
                raise OSError("made up")
            real(path, raw)
        with mock.patch.object(job, "_write_json", no_notes):
            status = self.job()
        self.assertEqual((status["reminder"], status["unsent_of"], self.posts), ("failed", "2027-01-04", []))

    def test_notes_that_cannot_be_understood_send_at_most_one_more(self):
        self.job()
        (self.dir / "work" / job.STATE_FILE).write_bytes(b"\x00half")
        self.job(MONDAY + timedelta(minutes=5))
        self.job(MONDAY + timedelta(minutes=10))
        self.assertEqual(len(self.posts), 2)


class EmailTest(JobCase):
    """What a person reads."""

    def test_names_each_missing_or_refused_file_and_what_to_do(self):
        weekly = self.make(lambda: self.save_pdf(days=("2026-12-07", "2026-12-13")))[PDF]
        self.put_parts(weekly, name="weekly.pdf")
        self.put_parts(self.report(delimiter=","), name="tidied.csv")
        self.filed(INCOME, b"PK damaged")
        self.job(expect=1)
        (found,) = emails(*self.posts)
        mail, report = found["mail"], found["out"][0]["json"]["report"]
        self.assertEqual(mail["subject"], alert_subject("NET-SALES", "5 monthly files to do for Dec 2026"))
        months, others = report["sections"]
        self.assertEqual([row["cells"] for row in months["rows"]], [
            ["Shopee's income statement", "Wrong file", "1 to 31 Dec 2026"], ["Shopee's income file", "In, cannot be read", "25 Nov to 31 Dec 2026"], ["Shopee's balance list", "Missing", "25 Nov to 31 Dec 2026"],
            ["Lazada's income report", "Missing", "1 to 31 Dec 2026"], ["Lazada's My Balance", "Missing", "25 Nov 2026 to 2 Jan 2027"]])
        self.assertEqual([row["sub"] for row in months["rows"]], [kind.where for kind in kinds.FILES])
        self.assertEqual(sorted(row["cells"] for row in others["rows"]), [[INCOME, "Cannot be read"], ["tidied.csv", "Not used"], ["weekly.pdf", "Not used"]], "the parts of one file are one line")
        for text in ("not of a whole month", "opened and saved again", "It cannot be read", PAGE, "Import files", "once a day until all are in"):
            self.assertIn(text, mail["text"])
        self.assertNotIn("inance ", mail["text"].replace("Finance >", ""), "we say accountant")

    def test_a_wrong_file_that_was_put_there_by_hand_is_named_with_its_reason(self):
        self.put("weekly.pdf", self.make(lambda: self.save_pdf(days=("2026-12-07", "2026-12-13")))[PDF])
        self.job(expect=1)
        self.assertEqual(self.posts[0]["others"], [{"name": "weekly.pdf", "status": "Not used", "why": "This is the statement of 7 December 2026 to 13 December 2026, not of a whole month."}])

    def test_a_file_that_somebody_has_already_is_not_in_the_email(self):
        self.filed(INCOME)
        self.put("again.xlsx", self.made[INCOME])
        self.job(expect=1)
        self.assertEqual((self.loose(), len(self.posts), self.posts[0]["others"]), ({"again.xlsx": "is_in"}, 1, []))

    def test_what_is_looked_into_asks_nobody_to_download(self):
        row = {"kind": "shopee_income", "name": "Shopee's income file", "status": "new_line", "words": "In, not checked: new kind of line", "path": "x", "choose": "y", "why": "", "file": "a"}
        differs = {**row, "kind": "shopee_balance", "name": "Shopee's balance list", "status": "does_not_add_up", "words": "Does not add up"}
        event = self.event([{"month": "2026-12", "files": [row]}, {"month": "2027-01", "files": [differs]}], date(2027, 2, 4), loose=[{"name": "a.jpg", "words": "Made up.", "code": "unknown", "reason": "not_on_the_list"}])
        (found,) = emails(event)
        first, second = found["out"][0]["json"]["report"]["sections"]
        self.assertEqual((first["rows"][0]["cells"][2], first["rows"][0]["sub"]), ("", "Nothing to download: it is looked into. If this stays, tell the owner."))
        self.assertEqual((second["rows"][0]["cells"][2], second["rows"][0]["sub"]), ("y", "Download it again: x. If it stays like this, tell the owner."))
        self.assertEqual(found["mail"]["subject"], alert_subject("NET-SALES", "Monthly files to check for 2 months"))
        for text in ("This email comes only once", "Forward this email to Claude", PAGE):
            self.assertIn(text, found["mail"]["text"])
        self.assertNotIn("a.jpg", found["mail"]["text"], "it speaks of nothing else")

    @staticmethod
    def event(months, today, page=PAGE, loose=()):
        reminder = job.Reminder({"months": months, "loose": loose, "not_readable": []}, today)
        return reminder.event(today, page, reminder.months(()))

    def test_what_had_no_room_is_told_the_next_day(self):
        row = {"kind": "shopee_income", "name": "Shopee's income file", "status": "new_line", "words": "New", "path": "x", "choose": "y", "why": "", "file": "a"}
        reminder = job.Reminder({"months": [{"month": f"2026-0{n}", "files": [row]} for n in range(1, 6)], "loose": [], "not_readable": []}, date(2026, 7, 1))
        told, mails = set(), []
        while months := reminder.months(told):
            mails.append([month["month"] for month in reminder.event(date(2026, 7, 1), PAGE, months)["months"]])
            told |= reminder.tells(months)
        self.assertEqual(mails, [["2026-01", "2026-02", "2026-03"], ["2026-04", "2026-05"]])

    def test_the_name_of_a_file_never_stops_the_email_and_gives_nothing_away(self):
        """n8n refuses an email that names another system, and every letter that is not ASCII."""
        sender = next(n for n in json.loads(ops_alert_chain.SENDER.read_text(encoding="utf-8"))["nodes"] if n["name"] == "Validate Alert Request")["parameters"]["jsCode"]
        systems = re.findall(r"'([A-Z0-9-]+)'", re.search(r"const SYSTEMS = \[(.*?)\]", sender)[1])
        self.assertGreater(len(systems), 10)
        names = [*(f"x{system}2 list.csv" for system in systems), "\u6708\u7ed3\u5355.csv", "caf\u00e9 \u2013 list.csv", "x" * 100 + ".csv", "jane@example.com 12345670.csv"]
        events = []
        for name in names:
            path = self.put(name, b"no;list")
            self.posts.clear()
            (self.dir / "work" / job.STATE_FILE).unlink(missing_ok=True)
            self.job(expect=1)
            events += self.posts
            path.unlink()
        shown = [found["out"][0]["json"]["report"]["sections"][1]["rows"][0]["cells"][0] for found in emails(*events)]
        self.assertEqual(shown[0], f"x{systems[0].lower()}2 list.csv")
        self.assertEqual(shown[len(systems):], ["A file whose name cannot be shown here", "cafe  list.csv", "x" * 77 + "...", "A file whose name cannot be shown here"])

    def test_every_reason_has_room(self):
        for why in kinds.Why:
            words = why.value[1].format_map({"have": 9, "of": 99, "month": "September 2026", "days": "30 September 2026 to 30 November 2026", "label": "Lazada's My Balance"}) + " You need not delete it: it leaves this folder by itself after 7 days."
            self.assertRegex(job._reason(words), r"^[\x20-\x7e]{10,200}$")
            self.assertRegex(job._reason(words), r"[^.]\.$", "whole sentences")

    def test_the_largest_email_still_goes_out(self):
        row = {"kind": "lazada_income", "name": "Lazada's income report " + "x" * 90, "status": "days_missing", "words": "Days missing: " + "1 to 2 Dec 2026, " * 20, "path": "Finance > " * 30, "choose": "25 Nov 2026 to 2 Jan 2027", "why": "", "file": "a"}
        months = [{"month": f"2026-{month:02}", "files": [row] * 5} for month in range(1, 13)]
        loose = [{"name": f"{n}" + "x" * 200, "words": "Word. " * 60, "code": "changed", "reason": "cut_off"} for n in range(40)]
        event = self.event(months, date(2027, 2, 1), "https://claude.ai/" + "x" * 100, loose)
        (found,) = emails(event)
        report = found["out"][0]["json"]["report"]
        self.assertEqual((report["title"], len(report["sections"]), report["sections"][-1]["rows"][-1]["cells"][0], report["notes"]), ("Monthly files to do for 12 months", 4, "32 more", ["9 more months on the page."]))
        self.assertTrue(report["next"].endswith("x" * 100), "the address is whole")

    def test_a_test_email_says_so(self):
        self.job(command="send-test")
        (found,) = emails(*self.posts)
        self.assertIn("Test, Nothing to Do", found["mail"]["subject"])
        self.assertIn("made-up values", found["mail"]["text"])
        self.assertEqual(found["out"][0]["json"]["key"], "test:files_missing:2027-01-04")
        self.assertFalse((self.dir / "work" / job.STATE_FILE).exists(), "the real one of today still goes")
        self.answers = [502]
        self.job(command="send-test", expect=1)

    def test_n8n_refuses_anything_else(self):
        self.job()
        good = self.posts[0]
        month, file = good["months"][0], good["months"][0]["files"][0]
        other = {"name": "a.csv", "status": "Not used", "why": "Made up."}
        changed = lambda **new: {**good, **new}  # noqa: E731
        with_file = lambda **new: changed(months=[{**month, "files": [{**file, **new}]}])  # noqa: E731
        bad = {
            "NET_SALES_KEYS": [changed(order="x"), {key: value for key, value in good.items() if key != "page"}],
            "NET_SALES_DAY": [changed(day=day) for day in ("2027-02-30", "today", None)],
            "NET_SALES_MONTHS": [changed(months=months) for months in ([], None, [month] * 4, [{**month, "month": "2026-13"}], [{**month, "files": []}], [{**month, "files": [file] * 6}], [{**month, "x": 1}])]
            + [with_file(name=""), with_file(name="caf\u00e9"), with_file(status="x" * 81), with_file(where=None), with_file(choose="x" * 41), with_file(id="x")],
            "NET_SALES_OTHERS": [changed(others=others) for others in (None, [other] * 9, [{**other, "status": "Good"}], [{**other, "why": ""}], [{**other, "name": "x" * 81}], [{**other, "id": "x"}])],
            "NET_SALES_MORE": [changed(more_months=1), changed(more_others=1), changed(more_months=-1), changed(more_others=None)],
            "NET_SALES_ONCE": [changed(once=None), changed(once=1), changed(once=True, others=[other])],
            "NET_SALES_PAGE": [changed(page=page) for page in ("https://example.com/", "http://claude.ai/x", "https://claude.ai/x?y=1", PAGE + "\n", None)],
        }
        cases = [(reason, body) for reason, bodies in bad.items() for body in bodies]
        for (reason, body), found in zip(cases, ops_alert_chain.send(WORKFLOW, "NET-SALES", [body for _, body in cases])):
            self.assertEqual(found.get("out"), [{"json": {"valid": False, "reason": reason}}], body)


class SettingsTest(JobCase):
    def test_a_wrong_block_stops_before_anything_is_done_and_is_named(self):
        for key, value in (("hub_page", "https://example.com/hub"), ("hub_page", "https://claude.ai/REPLACE-WITH-THE-ADDRESS"), ("hub_page", None), ("webhook_url", "https://example.com/webhook/x"),
                           ("auth_header_name", "Host"), ("secret_credential_target", "REPLACE-WITH-CREDENTIAL-TARGET"), ("timeout_seconds", 600)):
            with self.subTest(key=key, value=value):
                self.settings["reminder"] = {**REMINDER, key: value}
                for command in ("check-settings", "send-test"):
                    self.job(command=command, expect=2)
                    self.assertIn(f"Stopped: the setting reminder.{key}", self.said)
        for block in ({**REMINDER, "to": "someone@example.com"}, "on", [], {}):
            self.settings["reminder"] = block
            self.job(command="check-settings", expect=2)
            self.assertIn("Stopped: the setting reminder", self.said)
        self.assertEqual((self.posts, self.hub.exists()), ([], False))

    def test_the_check_says_whether_an_email_goes(self):
        self.job(command="check-settings")
        self.assertIn("The reminder is on", self.said)
        del self.settings["reminder"]
        self.job(command="check-settings")
        self.assertIn("The reminder is off", self.said)
        self.job(command="send-test", expect=2)
        os.rename(self.dir / "work", self.dir / "gone")
        self.job(command="check-settings", expect=2)

    def test_the_example_has_the_block_and_is_refused_as_it_is(self):
        example = json.loads((REPO / "config" / "marketplace_file_desk.example.json").read_text(encoding="utf-8"))
        self.assertEqual(set(example["reminder"]), set(REMINDER))
        self.settings["reminder"] = example["reminder"]
        self.job(command="check-settings", expect=2)


class InstallerTest(JobCase):
    TASK = "XB monthly files installer test (never registered)"

    def test_disabled_from_a_pinned_clone(self):
        INSTALLER.read_bytes().decode("ascii")
        code = re.sub(r"<#.*?#>", "", INSTALLER.read_text(encoding="utf-8"), flags=re.S)
        for part in ('[string]$TaskName = "XB-MonthlyFiles"', '[string]$TaskPath = "\\XB\\"', "-StartWhenAvailable", "-Disable", "Assert-XbPinnedClone $pinProblem", "-MultipleInstances IgnoreNew",
                     "-LogonType Interactive", "-RunLevel Limited", "Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath", "check-settings", "-Execute $windowless"):
            self.assertIn(part, code)
        for part in ("Enable-ScheduledTask", "Start-ScheduledTask", "-Force"):
            self.assertNotIn(part, code)
        dry = code.index("if ($DryRun)")
        for later in ("Register-ScheduledTask", "Assert-XbPinnedClone"):
            self.assertGreater(code.index(later), dry, later)

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell 5.1 runs only on Windows")
    def test_the_dry_run_says_what_it_would_register(self):
        # A copy, so that the code folder is never a pinned clone, also when the tests run inside one.
        scripts = self.dir / "code" / "scripts"
        shutil.copytree(REPO / "scripts", scripts, ignore=shutil.ignore_patterns("__pycache__"))
        python = Path(sys.base_prefix) / "python.exe"
        self.job(command="check-settings")  # writes the settings file

        def run(program):
            done = subprocess.run([shutil.which("powershell"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(scripts / INSTALLER.name), "-PythonExe", str(program),
                                   "-UserId", "EXAMPLE-PC\\example-user", "-TaskName", self.TASK, "-ConfigPath", str(self.dir / "desk.json"), "-DryRun"], capture_output=True, text=True, timeout=180, cwd=str(self.dir))
            return done.returncode, done.stdout + done.stderr
        code, out = run(python)
        self.assertEqual(code, 0, out)
        for line in (f"Dry run: would register \\XB\\{self.TASK} (disabled)", "from 07:00, every PT5M for PT15H55M", "from 23:00, every PT15M for PT7H50M", f"Program: {python.with_name('pythonw.exe')}",
                     'marketplace_month_job.py" run --settings "', "The reminder is on", "Pinned clone: NO", "Nothing was registered."):
            self.assertIn(line, out)
        alone = self.dir / "python.exe"
        alone.write_bytes(b"made up")
        code, out = run(alone)
        self.assertNotEqual(code, 0)
        self.assertIn("pythonw.exe", out)
        self.settings["reminder"]["hub_page"] = "https://example.com"
        self.job(command="check-settings", expect=2)
        code, out = run(python)
        self.assertNotEqual(code, 0)
        self.assertNotIn("Dry run:", out)


class RunbookTest(unittest.TestCase):
    TEXT = (REPO / "docs" / "marketplace_month_files.md").read_text(encoding="utf-8")

    def test_it_names_what_the_job_uses(self):
        for word in ("XB-MonthlyFiles", INSTALLER.name, "marketplace_month_job.py", job.STATUS_FILE, job.STATE_FILE, job.SCREEN_FILE, "run.lock", *(f"`run_failed` (`{code}`)" for code in (job.STOPPED, job.PC_PROBLEM, job.INTERNAL_ERROR)),
                     "from 07:00 to 22:55", "every 15 minutes at night", f"after {job.REMIND_FROM:%H:%M}", f"until {job.NO_LONGER_WAIT:%H:%M} at most", f"from the {desk.MISSING_FROM}rd of the next month"):
            self.assertIn(word, self.TEXT)

    def test_the_live_steps_are_in_the_order_that_is_safe(self):
        """The page reads before the desk writes, the old runs stop before the new ones start, and the old desk never meets the new block."""
        steps = self.TEXT[self.TEXT.index("### Live steps"):self.TEXT.index("### Undo")]
        rows = [line for line in steps.splitlines() if re.match(r"\| \d \|", line)]
        at = {word: next(n for n, row in enumerate(rows) if word in row) for word in ("The Hub's page first", "-DryRun", "Stop the runs by hand", "Enable-ScheduledTask", "The email in n8n", "Add the block `reminder`", "The health row")}
        self.assertEqual(list(at.values()), sorted(at.values()))
        for row in rows:
            cells = row.strip("| ").split(" | ")
            self.assertEqual(len(cells), 4, row)
            self.assertRegex(cells[2], r"^(No|\*\*Yes\*\*)")


if __name__ == "__main__":
    unittest.main()
