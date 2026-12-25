"""Offline tests for the marketplace job by itself (scripts/marketplace_daily.py, #520 rows 90, 100 and 122).

Every order number, item code, price and address here is made up. Each test runs the real command, with the real weekly
job and match behind it, in a temp folder. The one thing replaced is the request to n8n: nothing is sent anywhere.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
for folder in (REPO / "scripts", REPO / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_daily as daily  # noqa: E402
import marketplace_weekly as weekly  # noqa: E402
import test_marketplace_weekly as weekly_tests  # noqa: E402

ORDER = weekly_tests.ORDER
SECRET = "fake-secret-for-tests"
EMAIL = {"webhook_url": "http://127.0.0.1:5678/webhook/fake-private-path", "auth_header_name": "X-XB-Marketplace-Auth",
         "secret_credential_target": "fake-target", "timeout_seconds": 10}


class DueDayTest(unittest.TestCase):
    def test_mondays_the_second_and_the_day_a_month_can_close(self):
        due = [day for day in (date(2026, 12, 20) + timedelta(days=n) for n in range(52)) if daily.newest_due_day(day) == day]
        self.assertEqual([day.strftime("%a %d %b") for day in due], [
            "Mon 21 Dec", "Mon 28 Dec", "Sat 02 Jan", "Mon 04 Jan", "Thu 07 Jan",  # November can close on 7 January
            "Mon 11 Jan", "Mon 18 Jan", "Mon 25 Jan", "Mon 01 Feb", "Tue 02 Feb", "Sun 07 Feb", "Mon 08 Feb"])  # and December on 7 February

    def test_a_missed_day_stays_the_newest_one(self):
        self.assertEqual(daily.newest_due_day(date(2026, 12, 27)), date(2026, 12, 21))
        self.assertEqual(daily.newest_due_day(date(2027, 1, 6)), date(2027, 1, 4))


class DailyCase(weekly_tests.WeeklyCase):
    """n8n answers with `answer`, or not at all when it is None."""

    def setUp(self):
        super().setUp()
        self.raw_settings["email"] = dict(EMAIL)
        self.answer, self.requests = 200, []

    def post(self, url, headers, body, timeout):
        self.requests.append((url, headers, json.loads(body)))
        if self.answer is None:
            raise OSError("no answer")
        return self.answer

    def morning(self, day, expect=None, command="run"):
        """One start of the task. Returns the alerts that n8n was given that morning."""
        self.settings_file.write_text(json.dumps(self.raw_settings), encoding="utf-8")
        (self.dir / "settings.json").write_text(json.dumps(self.settings), encoding="utf-8")
        self.requests, out = [], io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            exit_code = daily.main([command, "--config", str(self.settings_file)], now=lambda: datetime.fromisoformat(f"{day}T06:15:00"),
                                   read_secret=lambda target: SECRET, post=self.post)
        self.said = out.getvalue()
        if expect:
            self.assertIn(f"({expect})", self.said, self.stop_text())
            self.assertEqual(exit_code, self.daily_status()["exit"])
        return [event for _, _, event in self.requests]

    def daily_status(self):
        return json.loads((self.dir / "work" / "daily" / "last_run_status.json").read_text(encoding="utf-8"))

    def state(self):
        return json.loads((self.dir / "work" / "daily" / "state.json").read_text(encoding="utf-8"))

    def broken_set(self):
        """A set whose return list is only half there."""
        path = self.dir / "incoming" / "returns.xlsx"
        path.write_bytes(path.read_bytes()[:-100])


class MorningTest(DailyCase):
    def test_a_month_of_mornings(self):
        """A set is used on a day that is due, or on the next morning. On every other morning nothing is read, written or sent."""
        self.started()
        self.pull("2026-12-14")  # a Monday
        self.assertEqual(self.morning("2026-12-14", "done"), [])
        self.assertEqual(self.runs()[-1], "0002-20261214")
        for day, why, files in (("2026-12-15", "nothing_due", None), ("2026-12-19", "nothing_due", "2026-12-19"), ("2026-12-21", "done", "2026-12-21"),
                                ("2026-12-22", "nothing_due", None), ("2026-12-28", "no_new_files", None), ("2026-12-29", "no_new_files", None),
                                ("2026-12-30", "done", "2026-12-30"), ("2026-12-31", "nothing_due", None), ("2027-01-02", "done", "2027-01-02")):
            with self.subTest(day):
                if files:
                    self.pull(files)
                before = self.kept()
                self.assertEqual(self.morning(day, why), [])
                self.assertEqual(self.kept() == before, why != "done")
                self.assertEqual((self.daily_status()["code"], self.daily_status()["exit"], self.state()["emails"]), (why, 0, []))

    def test_an_old_set_that_was_used_is_no_new_one_in_the_next_month(self):
        """Its months are not the ones of today any more. That is no reason to call it incomplete."""
        self.started()
        self.pull("2027-01-04")
        self.morning("2027-01-04", "done")
        self.read_on = "2027-01-11"
        self.nightly()
        for day in ("2027-01-11", "2027-01-12"):
            self.assertEqual(self.morning(day, "no_new_files"), [])

    def test_a_visit_that_failed_is_made_up_the_next_morning(self):
        self.started()
        self.pull("2026-12-14")
        self.broken_set()
        self.assertEqual(self.morning("2026-12-14", "file_incomplete"), [])
        self.assertEqual((self.daily_status()["exit"], self.daily_status()["failed_mornings"]), (1, 1))
        self.pull("2026-12-15")
        self.assertEqual(self.morning("2026-12-15", "done"), [])
        self.assertEqual((self.daily_status()["exit"], self.daily_status()["failed_mornings"]), (0, 0))

    def test_a_missed_monday_is_made_up(self):
        self.started()
        self.pull("2026-12-14")
        self.morning("2026-12-14", "done")
        self.pull("2026-12-24")  # the PC was off from the 21st
        self.morning("2026-12-24", "done")

    def test_the_hub_gets_a_result_that_it_still_lacks(self):
        self.started()
        self.pull("2026-12-14")
        self.hub.rename(self.dir / "away.json")
        self.morning("2026-12-14", "hub_missing")
        self.morning("2026-12-15", "hub_missing")
        (self.dir / "away.json").rename(self.hub)
        self.morning("2026-12-16", "hub_caught_up")
        self.assertEqual(self.hub.read_bytes(), (self.dir / "work" / "runs" / "0002-20261214" / self.hub.name).read_bytes())
        self.morning("2026-12-17", "nothing_due")

    def test_a_morning_that_only_gave_the_hub_an_earlier_result_is_not_the_visit(self):
        """A person's run on Friday did not reach the Hub. Monday's visit still waits for its own set."""
        self.started()
        self.pull("2026-12-14")
        self.morning("2026-12-14", "done")
        self.pull("2026-12-18")
        self.hub.rename(self.dir / "away.json")
        self.command("run", expect=1)
        (self.dir / "away.json").rename(self.hub)
        self.read_on = "2026-12-21"
        self.nightly()
        self.morning("2026-12-21", "hub_caught_up")
        self.assertEqual(self.state()["visited_on"], "2026-12-18")
        self.pull("2026-12-21")  # put there after the job looked
        self.read_on = "2026-12-22"
        self.nightly()
        self.morning("2026-12-22", "done")
        self.assertEqual(self.runs()[-1], "0004-20261222")

    def test_a_second_run_at_the_same_time_changes_nothing(self):
        self.started()
        self.pull("2026-12-14")
        with weekly.RunLock(self.dir / "work"):
            self.morning("2026-12-14")
        self.assertIn("(run_in_progress)", self.said)
        self.assertFalse((self.dir / "work" / "daily").exists())


class FailureEmailTest(DailyCase):
    def failing(self, *days):
        self.started()
        found = []
        for day in days:
            self.pull(day)
            self.broken_set()
            found.append(self.morning(day, "file_incomplete"))
        return found

    def test_it_is_told_once_on_the_second_morning(self):
        first, second, third = self.failing("2026-12-14", "2026-12-15", "2026-12-16")
        self.assertEqual((first, third), ([], []))
        self.assertEqual(second, [{
            "schema": "xb.marketplace_daily.alert.v1", "kind": "files_not_used", "test": False, "code": "file_incomplete",
            "what": weekly.CODES["file_incomplete"][1], "where": "returns", "since": "2026-12-14"}])

    def test_the_same_morning_twice_is_one_morning(self):
        self.failing("2026-12-14")
        self.assertEqual(self.morning("2026-12-14", "file_incomplete"), [])

    def test_a_new_failure_after_a_good_visit_is_told_again(self):
        self.failing("2026-12-14", "2026-12-15")
        self.pull("2026-12-16")
        self.assertEqual(self.morning("2026-12-16", "done"), [])
        self.pull("2026-12-21")
        self.broken_set()
        self.assertEqual(self.morning("2026-12-21"), [])
        self.assertEqual([event["since"] for event in self.morning("2026-12-22")], ["2026-12-21"])

    def test_a_bad_set_that_somebody_took_away_is_no_failure_any_more(self):
        self.failing("2026-12-14")
        shutil.rmtree(self.dir / "incoming")
        (self.dir / "incoming").mkdir()
        self.assertEqual(self.morning("2026-12-15", "no_new_files"), [])
        self.assertEqual(self.daily_status()["failed_mornings"], 0)

    def test_files_without_their_list_are_a_failure(self):
        """The list was forgotten, or saved as a text file by an editor that hides the ending."""
        self.started()
        told, receipt = [], self.dir / "incoming" / "pulled_files.json"
        for day in ("2026-12-14", "2026-12-15", "2026-12-16"):
            self.pull(day)
            receipt.replace(receipt.with_name("pulled_files.json.txt") if day == "2026-12-15" else self.dir / "away")
            told.append([(e["kind"], e["code"], e["since"]) for e in self.morning(day, "list_missing")])
        self.assertEqual(told, [[], [("files_not_used", "list_missing", "2026-12-14")], []])
        for path in receipt.parent.iterdir():
            path.unlink()
        self.morning("2026-12-17", "no_new_files")

    def test_new_files_beside_a_used_list_are_a_failure(self):
        """Everything on the list was used, but somebody put another file there, or a new one under an old name (#520 row 151)."""
        self.started()
        incoming, told = self.dir / "incoming", []
        self.pull("2026-12-14")
        self.morning("2026-12-14", "done")
        used = (incoming / "returns.xlsx").read_bytes()
        for self.read_on, name, data in (("2026-12-21", "shopee_new.zip", b"new"), ("2026-12-22", "returns.xlsx", used + b"new"), ("2026-12-23", "returns.xlsx", used)):
            self.nightly()
            (incoming / name).write_bytes(data)
            told.append([(e["kind"], e["code"], e["since"]) for e in self.morning(self.read_on, "list_missing")])
        self.assertEqual(told, [[], [("files_not_used", "list_missing", "2026-12-21")], []])
        (incoming / "shopee_new.zip").unlink()
        self.assertEqual(self.morning("2026-12-23", "no_new_files"), [])
        self.assertEqual(self.daily_status()["failed_mornings"], 0)

    def test_what_windows_puts_there_is_no_new_file(self):
        self.started()
        for name in ("Thumbs.db", "Desktop.ini"):
            (self.dir / "incoming" / name).write_bytes(b"x")
        self.morning("2026-12-08", "no_new_files")
        for path in (self.dir / "incoming").iterdir():
            path.unlink()
        (self.dir / "incoming" / "THUMBS.DB").write_bytes(b"x")
        self.morning("2026-12-08", "no_new_files")

    def test_two_starts_on_one_morning_are_one_failure_of_the_second_kind_too(self):
        self.failing("2026-12-14", "2026-12-15")
        self.pull("2026-12-16")
        with mock.patch.object(weekly.marketplace_match, "run_sales", side_effect=weekly.marketplace_match.MatchError("x")):
            for _ in range(2):
                self.assertEqual(self.morning("2026-12-16", "match_stopped"), [])
        self.assertEqual(self.state()["failed_on"]["match_stopped"], ["2026-12-16"])

    def test_a_folder_that_is_not_there_is_a_failure(self):
        """The path or the drive is wrong, so no new export would help."""
        self.started()
        (self.dir / "incoming").rename(self.dir / "away")
        told = []
        for self.read_on in ("2026-12-14", "2026-12-15"):
            self.nightly()
            told.append([(e["kind"], e["code"]) for e in self.morning(self.read_on, "incoming_missing")])
        self.assertEqual(told, [[], [("job_stopped", "incoming_missing")]])

    def test_another_failure_has_its_own_email_on_its_second_morning(self):
        self.failing("2026-12-14", "2026-12-15")
        told = []
        with mock.patch.object(weekly.marketplace_match, "run_sales", side_effect=weekly.marketplace_match.MatchError("x")):
            for day in ("2026-12-16", "2026-12-17", "2026-12-18"):
                self.pull(day)
                told.append([(e["kind"], e["code"], e["since"]) for e in self.morning(day, "match_stopped")])
        self.assertEqual(told, [[], [("job_stopped", "match_stopped", "2026-12-16")], []])
        self.assertEqual(self.daily_status()["failed_mornings"], 5)
        for day in ("2026-12-19", "2026-12-20"):  # the first one comes back: it was told
            self.pull(day)
            self.broken_set()
            self.assertEqual(self.morning(day, "file_incomplete"), [])

    def test_a_set_that_cannot_be_read_is_not_the_same_as_no_set(self):
        self.started()
        self.pull("2026-12-14")
        (self.dir / "incoming" / "pulled_files.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.morning("2026-12-14", "receipt_invalid"), [])
        self.assertEqual([event["code"] for event in self.morning("2026-12-15", "receipt_invalid")], ["receipt_invalid"])

    def test_old_autocount_files_send_nothing(self):
        """The nightly extract sends its own email. But another failure after it is told."""
        self.started()
        self.pull("2026-12-14")
        manifest = self.dir / "finance" / "latest_manifest.json"
        good = manifest.read_text(encoding="utf-8")
        manifest.write_text(good.replace('"success"', '"failed"'), encoding="utf-8")
        for day in ("2026-12-14", "2026-12-15", "2026-12-16"):
            self.assertEqual(self.morning(day, "autocount_failed"), [])
        self.assertEqual(self.daily_status()["failed_mornings"], 3)
        self.pull("2026-12-17")
        self.broken_set()
        self.assertEqual([event["code"] for event in self.morning("2026-12-17")], ["file_incomplete"])

    def test_a_damaged_last_run_is_told_to_whoever_looks_after_the_job(self):
        self.started()
        (self.dir / "work" / "runs" / "0001-20261207" / "reported.json").write_text("{}", encoding="utf-8")
        self.pull("2026-12-14")
        self.assertEqual(self.morning("2026-12-14", "last_run_damaged"), [])
        self.assertEqual([(e["kind"], e["where"]) for e in self.morning("2026-12-15", "last_run_damaged")], [("job_stopped", "0001-20261207")])

    def test_every_code_can_be_told(self):
        for code, (number, sentence) in weekly.CODES.items():
            event = daily.Alerts.failure(code, "Order of Jane <jane@example.com>", date(2026, 12, 14))
            self.assertEqual((event["where"], event["kind"] in ("files_not_used", "goods_list_not_used", "job_stopped")), ("", True))
            self.assertTrue(sentence.isascii() and len(sentence) <= 200, code)
        self.assertLessEqual({*daily.NOT_EMAILED, *daily.ABOUT_THE_FILES, *daily.ABOUT_THE_GOODS_LIST}, set(weekly.CODES))

    def test_the_list_of_goods_received_has_its_own_email(self):
        """It comes from AutoCount, so a new set from SiteGiant would not help."""
        self.started()
        for day in ("2026-12-14", "2026-12-15"):
            self.pull(day)
            self.receives("20291220")
            told = self.morning(day, "receives_wrong_day")
        self.assertEqual([(e["kind"], e["where"]) for e in told], [("goods_list_not_used", "20291220.csv")])
        for code, where, kind in (("receives_missing", "", "goods_list_not_used"), ("fewer_rows", weekly.RECEIVES, "goods_list_not_used"),
                                  ("fewer_rows", "returns", "files_not_used")):
            self.assertEqual(daily.Alerts.failure(code, where, date(2026, 12, 14))["kind"], kind, (code, where))


class ResultEmailTest(DailyCase):
    CHANGE = {"month": "2026-11", "channel": "Shopee", "of": "orders", "orders": 1, "confirmed": 10000, "now": 0}

    def confirmed(self):
        self.started()
        self.pull("2026-12-21")
        self.morning("2026-12-21", "done")
        self.assertEqual(self.on_hub(), [10000, "Confirmed", 0])

    def change(self):
        self.confirmed()
        self.pull("2026-12-28", returned=[ORDER])
        return self.morning("2026-12-28", "done")

    def test_a_confirmed_figure_that_changed_is_told_once(self):
        """Row 20 of the plan's test matrix."""
        self.assertEqual(self.change(), [{
            "schema": "xb.marketplace_daily.alert.v1", "kind": "result_changed", "test": False, "run": "0003-20261228", "changes": [self.CHANGE],
            "more_changes": 0, "without_reason": None}])
        self.pull("2027-01-04")
        self.assertEqual(self.morning("2027-01-04", "done"), [])
        self.assertEqual(self.on_hub(), [10000, "Confirmed", -10000])

    def test_a_confirmed_month_is_told_with_its_own_figure(self):
        self.started()
        self.pull("2027-01-07")
        self.morning("2027-01-07", "done")
        self.pull("2027-01-11", returned=[ORDER])
        self.assertEqual([event["changes"] for event in self.morning("2027-01-11", "done")],
                         [[{"month": "2026-11", "channel": "Shopee", "of": "month", "orders": 1, "confirmed": 20000, "now": 10000}]])

    def test_an_email_that_n8n_did_not_take_is_sent_the_next_morning(self):
        """Row 27: also on a morning when nothing is due, and with the first one first."""
        self.confirmed()
        for self.answer in (None, 502, 400):
            with self.subTest(self.answer):
                if self.answer is None:
                    self.pull("2026-12-28", returned=[ORDER])
                self.assertEqual(len(self.morning("2026-12-28")), 1)
                self.assertEqual((self.daily_status()["emails_waiting"], len(self.state()["emails"])), (1, 1))
        self.answer = 200
        self.assertEqual([event["run"] for event in self.morning("2026-12-29", "nothing_due")], ["0003-20261228"])
        self.assertEqual(self.daily_status()["emails_waiting"], 0)
        self.assertEqual(self.morning("2026-12-30", "nothing_due"), [])

    def test_an_alert_that_n8n_always_refuses_does_not_hold_back_the_next(self):
        take = self.post
        self.post = lambda url, headers, body, timeout: take(url, headers, body, timeout) and (400 if json.loads(body)["kind"] == "result_changed" else 200)
        self.assertEqual(len(self.change()), 1)
        for day, told in (("2027-01-04", ["result_changed"]), ("2027-01-05", ["result_changed", "files_not_used"]), ("2027-01-06", ["result_changed"])):
            self.pull(day)
            self.broken_set()
            self.assertEqual([e["kind"] for e in self.morning(day, "file_incomplete")], told)
            self.assertEqual([e["kind"] for e in self.state()["emails"]], ["result_changed"])

    def test_a_missing_secret_loses_nothing(self):
        self.confirmed()
        self.pull("2026-12-28", returned=[ORDER])
        with mock.patch.dict(globals(), SECRET=None), mock.patch.object(daily.health, "send_event", return_value=("failed", None, "secret_unavailable")):
            self.morning("2026-12-28", "done")
        self.assertEqual(self.daily_status()["emails_waiting"], 1)

    def test_a_pc_that_stops_after_the_run_loses_no_email(self):
        """The run is good, but the note of it was never written."""
        self.confirmed()
        self.pull("2026-12-28", returned=[ORDER])
        with mock.patch.object(daily.DailyJob, "_tell_results", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.morning("2026-12-28")
        self.assertEqual(self.runs()[-1], "0003-20261228")
        self.assertEqual([event["changes"] for event in self.morning("2026-12-29")], [[self.CHANGE]])

    def test_a_run_that_a_person_started_is_told_too(self):
        self.confirmed()
        self.pull("2026-12-28", returned=[ORDER])
        self.command("run")
        self.assertEqual([event["changes"] for event in self.morning("2026-12-28", "no_new_files")], [[self.CHANGE]])

    def test_what_changed_before_the_first_morning_is_not_told(self):
        self.started()
        self.pull("2026-12-21")
        self.command("run")
        self.pull("2026-12-28", returned=[ORDER])
        self.command("run")
        self.assertEqual(self.morning("2026-12-29"), [])

    def test_a_change_is_told_although_the_hub_did_not_get_it(self):
        self.confirmed()
        self.pull("2026-12-28", returned=[ORDER])
        self.hub.unlink()
        self.assertEqual(len(self.morning("2026-12-28", "hub_missing")), 1)

    def test_many_changes_fit_in_one_email(self):
        change = {"month": "2026-11", "channel": "Shopee", "orders": 1, "orders_confirmed": 2, "orders_now": 1, "month_confirmed": None, "month_now": None, "new": True}
        run = mock.Mock(id="0002-20261214", record={"changed_after_confirmed": [change] * 23 + [{**change, "new": False}]})
        event = daily.Alerts.result(run, None)
        self.assertEqual((len(event["changes"]), event["more_changes"]), (20, 3))


class WithoutReasonTest(DailyCase):
    """A report made with a filter on ends as done. Only the orders without a reason show it (#520 row 100)."""

    def drop(self, *numbers):
        """AutoCount has orders that SiteGiant's report lacks."""
        for n in numbers:
            self.invoice("Shopee", f"2612FAKEDROP{n:02d}", f"IV-D{n:02d}", "2026-12-11", [("SKU-A", 1, 1090)])

    def test_a_jump_is_told_once(self):
        self.started()
        self.drop(*range(5))
        self.pull("2026-12-14")
        told = self.morning("2026-12-14", "done")  # the run before was made by hand, so there is nothing to compare with
        self.assertEqual((told, self.record()["orders_without_reason"]), ([], 5))
        self.drop(*range(5, 9))  # the fifth is the shop's own order of 20 December, which SiteGiant lacks too
        self.pull("2026-12-21")
        self.assertEqual([(e["changes"], e["without_reason"]) for e in self.morning("2026-12-21", "done")], [([], {"before": 5, "now": 10})])
        self.pull("2026-12-28")
        self.assertEqual(self.morning("2026-12-28", "done"), [])

    def test_a_few_more_are_no_jump(self):
        run = lambda count: mock.Mock(id="0002-20261214", record={"orders_without_reason": count})  # noqa: E731
        for before, now, told in ((0, 4, False), (0, 5, True), (7, 11, False), (30, 0, False), (None, 90, False)):
            self.assertEqual(daily.Alerts.result(run(now), run(before)) is not None, told, (before, now))


class CleanUpTest(DailyCase):
    """The job's copies of SiteGiant's and Shopee's files go after 90 days (#520 row 122)."""

    def raw(self):
        return sorted(p.name for p in (self.dir / "raw").iterdir())

    def three_runs(self):
        self.started()
        for day in ("2026-12-14", "2026-12-21", "2026-12-28"):
            self.pull(day)
            self.morning(day, "done")
        self.assertEqual(self.raw(), ["0002-20261214", "0003-20261221", "0004-20261228"])

    def test_copies_older_than_90_days_are_deleted_but_never_those_of_the_last_two_good_runs(self):
        self.three_runs()
        results = self.kept()
        self.morning("2027-03-14", "no_new_files")  # 90 days after the first
        self.assertEqual(self.raw(), ["0002-20261214", "0003-20261221", "0004-20261228"])
        self.morning("2027-03-15")
        self.assertEqual(self.raw(), ["0003-20261221", "0004-20261228"])
        self.morning("2028-01-10")
        self.assertEqual(self.raw(), ["0003-20261221", "0004-20261228"])
        self.assertEqual(self.kept(), results)

    def test_copies_whose_run_has_the_record_of_another_run_are_left_alone(self):
        self.three_runs()
        path = self.dir / "work" / "runs" / "0002-20261214" / "run.json"
        path.write_text(path.read_text(encoding="utf-8").replace("0002-20261214", "0001-20261207"), encoding="utf-8")
        self.morning("2027-03-15", "no_new_files")
        self.assertEqual(self.raw(), ["0002-20261214", "0003-20261221", "0004-20261228"])

    def test_what_the_job_did_not_make_is_left_alone(self):
        self.three_runs()
        outside = self.dir / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("x", encoding="utf-8")
        raw = self.dir / "raw"
        for name in ("mine", "0002-20261214 copy", "2026"):
            (raw / name).mkdir()
        (raw / "0001-20261207").write_text("a file", encoding="utf-8")
        shutil.rmtree(raw / "0002-20261214")
        self.link(raw / "0002-20261214", outside)
        self.morning("2028-01-10")
        self.assertEqual(self.raw(), ["0001-20261207", "0002-20261214", "0002-20261214 copy", "0003-20261221", "0004-20261228", "2026", "mine"])
        self.assertTrue((outside / "keep.txt").exists())

    @staticmethod
    def link(place, target):
        if os.name == "nt":  # a junction needs no rights
            subprocess.run(["cmd", "/c", "mklink", "/J", str(place), str(target)], check=True, capture_output=True)
        else:
            place.symlink_to(target, target_is_directory=True)

    def test_what_a_stopped_run_left_goes_the_next_morning(self):
        """Its half-made folders, and its files when it stopped between the last two steps. Also when nothing is due."""
        self.three_runs()
        raw, runs = self.dir / "raw", self.dir / "work" / "runs"
        for left in (raw / "0005-20270104.partial", runs / "0005-20270104.partial", raw / "0005-20270104", raw / "0004-20261227"):
            left.mkdir()
            (left / "file.xlsx").write_text("x", encoding="utf-8")
        before = self.runs()
        self.morning("2026-12-29", "nothing_due")
        self.assertEqual((self.raw(), self.runs()), (["0002-20261214", "0003-20261221", "0004-20261228"], before[:-1]))

    def test_a_copy_that_another_program_holds_is_tried_again_and_shown(self):
        self.three_runs()
        with mock.patch.object(weekly.shutil, "rmtree", side_effect=PermissionError):
            self.morning("2027-03-15", "no_new_files")
        self.assertTrue(self.daily_status()["old_files_left"])
        self.morning("2027-03-16", "no_new_files")
        self.assertEqual((self.raw(), self.daily_status()["old_files_left"]), (["0003-20261221", "0004-20261228"], False))

    def test_nothing_is_deleted_while_the_last_run_is_missing(self):
        self.three_runs()
        (self.dir / "work" / "runs" / "0004-20261228").rename(self.dir / "away")
        self.morning("2028-01-10", "last_run_damaged")
        self.assertEqual(len(self.raw()), 3)


class StatusFileTest(DailyCase):
    def test_it_has_codes_days_and_counts_only(self):
        self.started()
        self.pull("2026-12-14")
        self.morning("2026-12-14", "done")
        self.assertEqual(self.daily_status(), {
            "schema": "xb.marketplace_daily.status.v1", "finished_at": "2026-12-14T06:15:00+08:00", "code": "done", "exit": 0,
            "failed_mornings": 0, "good_set_of": "2026-12-14", "sign_in_needed": False, "emails_waiting": 0, "old_files_left": False})

    def test_a_chain_started_by_hand_has_the_day_of_its_return_list(self):
        self.started()
        self.morning("2026-12-08", "no_new_files")
        self.assertEqual(self.daily_status()["good_set_of"], "2026-12-07")

    def test_a_broken_state_file_stops_the_job_and_says_so(self):
        self.started()
        self.morning("2026-12-08")
        for text in ("", "{}", '{"schema": "xb.marketplace_daily.state.v1"}', "[]"):
            with self.subTest(text):
                (self.dir / "work" / "daily" / "state.json").write_text(text, encoding="utf-8")
                self.pull("2026-12-14")
                self.assertEqual(self.morning("2026-12-14", "work_folder_error"), [])
                self.assertEqual(self.daily_status()["exit"], 1)
                self.assertEqual(len(self.runs()), 1)

    def test_told_codes_that_are_no_list_are_a_broken_state(self):
        """Read as a text, `file` would count as told once `file_missing` was."""
        self.started()
        self.morning("2026-12-08")
        good = self.state()
        for told in ("file_missing", {"file_missing": 1}, None):
            with self.subTest(told):
                (self.dir / "work" / "daily" / "state.json").write_text(json.dumps({**good, "failures_told": told}), encoding="utf-8")
                self.assertEqual(self.morning("2026-12-09", "work_folder_error"), [])

    def test_no_private_word_leaves_the_job(self):
        """Row 28: no order number, name or path on the screen, in the status or in an email."""
        self.started()
        self.pull("2026-12-21")
        said = [self.morning("2026-12-21"), self.said]
        self.pull("2026-12-28", returned=[ORDER])
        said += [self.morning("2026-12-28"), self.said, self.daily_status()]
        with mock.patch.object(weekly.marketplace_match, "run_sales", side_effect=weekly.marketplace_match.MatchError(f"order {ORDER} of Jane")):
            for day in ("2027-01-04", "2027-01-05"):
                self.pull(day)
                said += [self.morning(day, "match_stopped"), self.said, self.daily_status()]
        self.assertEqual(len(said[-3]), 1)
        text = json.dumps(said)
        for private in (ORDER, ORDER[-4:], "Jane", str(self.dir.name), SECRET):
            self.assertNotIn(private, text)


class SettingsAndTestEmailTest(DailyCase):
    def test_the_secret_goes_in_the_header_to_this_pc_only(self):
        self.morning("2026-12-14", command="send-test")
        self.assertEqual([(url, headers["X-XB-Marketplace-Auth"]) for url, headers, _ in self.requests], [(EMAIL["webhook_url"], SECRET)] * 5)
        self.assertEqual([(e["kind"], e["test"]) for _, _, e in self.requests], [(kind, True) for kind in ("files_not_used", "goods_list_not_used", "job_stopped", "sign_in_needed", "result_changed")])
        self.assertIn("n8n took 5 of 5 test emails.", self.said)
        self.assertFalse((self.dir / "work" / "daily").exists())
        self.answer = 502
        self.morning("2026-12-14", command="send-test")
        self.assertIn("n8n took 0 of 5", self.said)

    def test_wrong_settings_stop_every_command(self):
        for change in ({"webhook_url": "https://example.com/webhook/fake-private-path"}, {"webhook_url": "http://127.0.0.1:5678/webhook/REPLACE-WITH-PRIVATE-PATH"},
                       {"auth_header_name": "Host"}, {"secret_credential_target": ""}, {"timeout_seconds": 0}, {"timeout_seconds": True}, {"more": 1}, None):
            with self.subTest(change):
                if change is None:
                    self.raw_settings.pop("email")
                else:
                    self.raw_settings["email"] = {**EMAIL, **change}
                for command in ("check-settings", "run", "send-test"):
                    self.assertEqual(self.morning("2026-12-14", command=command), [])
                    self.assertIn("(settings_invalid): email", self.said)

    def test_good_settings(self):
        self.morning("2026-12-14", command="check-settings")
        self.assertIn("(settings_ok)", self.said)
        self.command("check-settings")  # the weekly job reads the same file

    def test_the_example_has_every_key(self):
        example = json.loads((REPO / "config" / "marketplace_weekly.example.json").read_text(encoding="utf-8"))
        self.assertEqual((set(example) - {"notes"}, set(example["email"])), (set(self.raw_settings), daily.EMAIL_KEYS))


class InstallerTest(DailyCase):
    """The installer with -DryRun only: it stops before Register-ScheduledTask. The user and the task name are made up."""

    INSTALLER = REPO / "scripts" / "install_marketplace_daily_task.ps1"

    def install(self, *extra):
        self.morning("2026-12-14", command="check-settings")  # writes the settings files
        done = subprocess.run([self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.INSTALLER), "-PythonExe", sys.executable,
                               "-UserId", "EXAMPLE-PC\\example-user", "-TaskName", "XB marketplace installer test (never registered)",
                               "-ConfigPath", str(self.settings_file), "-DryRun", *extra], capture_output=True, text=True, timeout=180, cwd=self.dir)
        return done.returncode, done.stdout + done.stderr

    @unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell is not installed")
    def test_dry_run(self):
        self.shell = shutil.which("powershell")
        code, out = self.install()
        self.assertEqual(code, 0, out)
        for line in ("would register \\XB\\XB marketplace installer test (never registered) (disabled)", "every day at 06:15", "(settings_ok)",
                     "Pinned clone: NO", "Nothing was registered."):  # a worktree is no pinned clone
            self.assertIn(line, out)
        self.raw_settings["email"]["webhook_url"] = "https://example.com/webhook/fake-private-path"
        code, out = self.install()
        self.assertNotEqual(code, 0, out)
        self.assertIn("Settings check failed", out)
        self.assertNotIn("Dry run:", out)

    def test_what_it_registers(self):
        """Read from the text: the tests never let it register anything."""
        text = self.INSTALLER.read_text(encoding="ascii")
        for part in ("-Daily -At $startAt", ".AddHours(6).AddMinutes(15)", "-StartWhenAvailable", "-MultipleInstances IgnoreNew", "(New-TimeSpan -Minutes 30)", "    -Disable\n",
                     "-LogonType Interactive", "-RunLevel Limited", '" run --config `"$ConfigPath`"'.replace('" run', '`" run', 1), "Assert-XbPinnedClone $pinProblem"):
            self.assertIn(part, text)
        self.assertLess(text.index("if ($DryRun)"), text.index("Register-ScheduledTask `\n"))
        self.assertEqual(text.count("Register-ScheduledTask `"), 1)


if __name__ == "__main__":
    unittest.main()
