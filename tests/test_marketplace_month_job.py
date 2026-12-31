"""Offline tests for the month job: the file desk by itself, and one email a day while a monthly file is missing (#520 row 224).

The real command runs over made-up files in folders of its own. A stand-in takes the place of n8n; what the job hands it then goes
through the committed Code nodes of the two workflows, up to the finished email. Nothing is sent, and no task is registered.
"""

import contextlib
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
from tests import ops_alert_chain  # noqa: E402
from tests.email_subjects import alert_subject  # noqa: E402

WORKFLOW = REPO / "n8n-workflows" / "marketplace_net_sales_alert.workflow.json"
INSTALLER = REPO / "scripts" / "install_marketplace_month_task.ps1"
PAGE, SECRET = "https://claude.ai/made-up/hub_page-1", "MADE-UP-SECRET"
REMINDER = {"hub_page": PAGE, "webhook_url": "http://127.0.0.1:5678/webhook/made-up-path", "auth_header_name": "X-XB-Marketplace-Auth",
            "secret_credential_target": "XB-Made-Up", "timeout_seconds": 10}
PDF, INCOME, BALANCE, REPORT = desk_tests.PDF, desk_tests.INCOME, desk_tests.BALANCE, desk_tests.REPORT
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
        self.assertEqual(code, expect, self.said)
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

    def test_a_stray_file_alone_sends_nothing(self):
        self.all_filed()
        self.put("holiday.jpg", b"\xff\xd8")
        self.assertEqual((self.job(expect=1)["reminder"], self.posts), ("nothing_missing", []))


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
        for text in ("not of a whole month", "opened and saved again", "It cannot be read", PAGE, "Import files", "once a day until all are in and good"):
            self.assertIn(text, mail["text"])
        self.assertNotIn("inance ", mail["text"].replace("Finance >", ""), "we say accountant")

    def test_what_is_looked_into_asks_nobody_to_download(self):
        row = {"name": "Shopee's income file", "status": "new_line", "words": "In, not checked: new kind of line", "path": "x", "choose": "y", "why": "", "file": "a"}
        event = job.Reminder({"months": [{"month": "2026-12", "files": [row]}], "loose": [], "not_readable": []}, MONDAY.date()).event(MONDAY.date(), PAGE)
        (found,) = emails(event)
        (section,) = found["out"][0]["json"]["report"]["sections"]
        self.assertEqual((section["rows"][0]["cells"][2], section["rows"][0]["sub"]), ("", "Nothing to download: it is looked into. If this stays, tell the owner."))
        self.assertEqual(found["mail"]["subject"], alert_subject("NET-SALES", "1 monthly file to do for Dec 2026"))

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
        row = {"name": "Lazada's income report " + "x" * 90, "status": "days_missing", "words": "Days missing: " + "1 to 2 Dec 2026, " * 20, "path": "Finance > " * 30, "choose": "25 Nov 2026 to 2 Jan 2027", "why": "", "file": "a"}
        months = [{"month": f"2026-{month:02}", "files": [row] * 5} for month in range(1, 13)]
        loose = [{"name": f"{n}" + "x" * 200, "words": "Word. " * 60, "code": "changed", "reason": "cut_off"} for n in range(40)]
        event = job.Reminder({"months": months, "loose": loose, "not_readable": []}, date(2027, 2, 1)).event(date(2027, 2, 1), "https://claude.ai/" + "x" * 100)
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
