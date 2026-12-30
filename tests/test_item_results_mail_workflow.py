"""The emails about the item import (#546 slice sheet-reader), walked as a whole workflow with the committed senders.

The results come from the item poster itself, run over its SQLite book, so a change of its file shows here. No n8n, Google, AutoCount
or email account is touched; every item, price, name and address is invented.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from _item_poster_support import PosterCase, code, row as poster_row  # noqa: E402
from tests import _item_import_support as support  # noqa: E402
from tests._item_import_support import b64, html_of, load, mails, subjects, text_of  # noqa: E402

START, FOLDER = "Every 15 Minutes", "results-folder-0001"
OWNER, OPS = "owner@example.com", "ops-inbox@example.com"
LIST_ID = "made-up-recipient-list-0001"
SENDER = {"test_mode": False, "live_kinds": "ITEM_IMPORT", "test_recipient": OPS, "owner": OWNER, "recipient_sheet": ""}
NAMES = ["notice", "address"]
RUN = ["run", {}]
PAGE_LIMIT = 80_000  # the sender drops the tables of a longer email


def results(value, name="item_results.json") -> list:
    content = value if value is None or isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return ["file", {"name": name, "folder": FOLDER, "content": None if content is None else b64(content.encode("utf-8"))}]


def at(moment) -> list:
    return ["at", moment.isoformat()]


def line(n, status="HELD", message="Price is 0.", **over) -> dict:
    return {"row": 100 + n, "kind": "new", "item_code": code(n), "description": f"EX_Example Item {n}", "reasons": ["zero:Price"], "message": message, "fields": [], "status": status, **over}


class MailCase(PosterCase):
    def setUp(self):
        super().setUp()
        self.series, self.events_, self.no = "made0up0series", [], 0

    def play(self, *events, **sender) -> list[dict]:
        return support.play(support.MAILER, [["set", {"senderSettings": {**SENDER, **sender}}], *events], {"results_folder_id": FOLDER}, START)

    def quiet(self, shot):
        """The run ended well and nobody got an email."""
        self.assertIsNone(shot["stopped_at"], shot["message"])
        self.assertEqual(subjects(shot), [])

    def import_mail(self, shot):
        self.assertIsNone(shot["stopped_at"], shot["message"])
        (message,) = mails(shot, "Send Item Email")
        return message

    # made-up results, for what the poster does not do in a short test -----------------------

    def tell(self, kind, *numbers, dry_run=False, **over) -> None:
        for n in numbers:
            self.no += 1
            event = {"no": self.no, "at": self.now.isoformat(), "dry_run": dry_run, "event": kind, "reasons": ["x"], "message": over.get("message", "")}
            if kind != "problem":
                event.update({k: v for k, v in line(n, **over).items() if k != "status"})
            self.events_.append(event)

    def file(self, *rows, **over) -> list:
        return results({"schema": "xb.item_results.v1", "written_at": self.now.isoformat(), "read_at": self.now.isoformat(), "book": "AED_EXAMPLE", "dry_run": False, "result": "ok",
                        "problems": [], "counts": {}, "rows": list(rows), "series": self.series, "events": list(self.events_), **over})


class AfterAnImport(MailCase):
    def test_new_items_and_held_lines_of_a_real_run(self):
        self.start()
        self.run_twice(poster_row(1), poster_row(2, Description="EX_Caf\u00e9 \u5916\u5957", ItemBrand="", Price="1299.5"), poster_row(3, Price="0"),
                       poster_row(4, ItemGroup="NO-SUCH", Rate="2"), may_be_empty=["ItemBrand"])
        self.assertEqual([self.status(n)[0] for n in (1, 2, 3, 4)], ["CREATED", "CREATED", "HELD", "HELD"])
        first, again = self.play(at(self.now + timedelta(minutes=11)), results(self.result()), RUN, RUN)
        message = self.import_mail(first)
        self.assertEqual((str(message["Subject"]), str(message["To"]), message["Cc"]), ("[ Item Import ] 2 New Items, 2 Held", OWNER, None))
        text, html = text_of(message), html_of(message)
        for word in (code(1), code(2), "BRAND-EX", "S$129.90", "S$1,299.50", "EX_Cafe ?", code(3), "Price is 0.", code(4), "AutoCount does not know this ItemGroup."):
            self.assertIn(word, text)
            self.assertIn(word, re.sub(r"<[^>]+>", "", html))
        # Cost prices stay out: neither the number nor the word.
        for part in (text, html):
            self.assertNotIn("61.25", part)
            self.assertNotRegex(part, r"(?i)\bcost\b")
        self.assertTrue(text.rstrip().endswith("Replies go to the owner."))
        self.quiet(again)

    def test_only_new_items(self):
        self.start()
        self.run_twice(poster_row(1))
        message = self.import_mail(self.play(at(self.now), results(self.result()), RUN)[0])
        self.assertEqual(str(message["Subject"]), "[ Item Import ] 1 New Item")
        self.assertNotIn("Held", text_of(message))

    def test_an_item_that_reads_back_different_needs_a_look(self):
        self.start()
        self.bridge.lose = ("Desc2",)
        self.run_twice(poster_row(1))
        self.assertEqual(self.status(1)[0], "CHECK")
        message = self.import_mail(self.play(at(self.now), results(self.result()), RUN)[0])
        self.assertEqual(str(message["Subject"]), "[ Item Import ] 1 to Check")
        self.assertIn("AutoCount holds another Desc2 than the sheet.", text_of(message))

    def test_a_run_without_an_import_sends_nothing(self):
        self.start()
        self.put(poster_row(1))
        self.main("run")  # first seen: it waits
        self.assertEqual(self.status(1)[0], "WAITING")
        self.quiet(self.play(at(self.now), results(self.result()), RUN)[0])

    def test_a_newly_held_line_is_told_once(self):
        self.tell("held", 1)
        shots = [at(self.now), self.file(line(1)), RUN, RUN]
        self.later()
        self.tell("held", 2, 1, message="Rate is not 1.")
        shots += [at(self.now), self.file(line(1, message="Rate is not 1."), line(2)), RUN, RUN]
        first, same, second, quiet = self.play(*shots)
        self.assertEqual([subjects(shot) for shot in (first, same, second, quiet)], [["[ Item Import ] 1 Line Held"], [], ["[ Item Import ] 2 Lines Held"], []])
        self.assertIn("row 101", text_of(self.import_mail(first)))

    def test_a_held_line_that_was_put_right_meanwhile_is_not_told(self):
        self.tell("held", 1)
        shot = self.play(at(self.now), self.file(line(1, "WAITING", "")), RUN)[0]
        self.quiet(shot)
        self.assertEqual(shot["state"][0]["emailed_no"], 1)

    def test_a_held_line_waits_for_a_run_that_knows_the_rows(self):
        self.tell("held", 1)
        stopped, good = self.play(at(self.now), self.file(result="stopped"), RUN, self.file(line(1)), RUN)
        self.quiet(stopped)
        self.assertEqual(subjects(good), ["[ Item Import ] 1 Line Held"])

    def test_an_item_that_left_the_rows_is_told_from_its_event(self):
        self.tell("created", 1, fields=[{"field": "Price", "sheet": "20", "autocount": "20", "before": None}])
        self.assertIn("S$20.00", text_of(self.import_mail(self.play(at(self.now), self.file(), RUN)[0])))

    def test_three_kinds_of_lines_share_one_email(self):
        self.tell("created", *range(1, 19))
        self.tell("check", 20, 21)
        rows = [line(n, "CREATED", "") for n in range(1, 19)] + [line(n, "CHECK", "AutoCount holds another Desc2 than the sheet.") for n in (20, 21)] + [line(n) for n in range(30, 55)]
        shot = self.play(at(self.now), self.file(*rows), RUN)[0]
        self.assertEqual(subjects(shot), ["[ Item Import ] 18 New Items, 2 to Check, 25 Held"])

    def test_what_an_item_holds_is_read_from_the_rows(self):
        price = lambda value: [{"field": "Price", "sheet": value, "autocount": value, "before": None}]  # noqa: E731
        self.tell("created", 1, fields=price("20"))
        text = text_of(self.import_mail(self.play(at(self.now), self.file(line(1, "CREATED", "", fields=price("25"))), RUN)[0]))
        self.assertIn("S$25.00", text)
        self.assertNotIn("S$20.00", text)

    def test_a_dry_run_is_not_told_and_not_told_later(self):
        self.tell("held", 1, dry_run=True)
        dry = [at(self.now), self.file(line(1), dry_run=True), RUN]
        self.later()
        self.tell("created", 2)
        first, second = self.play(*dry, at(self.now), self.file(line(1), line(2, "CREATED", "")), RUN)
        self.quiet(first)
        self.assertEqual(subjects(second), ["[ Item Import ] 1 New Item, 1 Held"])

    def test_many_reasons_and_many_lines(self):
        long = " ".join(f"{h} shows an error in the sheet." for h in ("ItemGroup", "ItemType", "ItemBrand", "ItemCategory", "ItemClass"))
        self.tell("held", 1, message=long)
        text = text_of(self.import_mail(self.play(at(self.now), self.file(line(1, message=long)), RUN)[0]))
        self.assertIn("ItemType shows an error in the sheet. And 3 more.", text)
        # A long list of older held lines is counted, not listed at every import.
        self.tell("created", 999)
        shot = self.play(at(self.now), self.file(*(line(n) for n in range(2, 90))), RUN)[0]
        self.assertEqual(subjects(shot), ["[ Item Import ] 1 New Item, 88 Held"])
        self.assertIn("And 63 more held, not listed here.", text_of(mails(shot)[0]))

    def test_the_biggest_emails_keep_their_tables_and_list_every_item(self):
        wide = {"item_code": "W" * 26, "description": "W&" * 50}
        numbers = range(1, 201)
        fields = [{"field": "Price", "sheet": "123456.78", "autocount": "1", "before": None}, {"field": "ItemBrand", "sheet": "&" * 30, "autocount": "1", "before": None}]
        each = {n: {**wide, "item_code": "W" * 26 + str(1000 + n), "fields": fields} for n in range(1, 401)}
        for n in numbers:
            self.tell("created", n, **each[n])
        for n in range(201, 401):
            self.tell("held", n, **each[n])
        rows = [line(n, "CREATED", "", **each[n]) for n in numbers] + [line(n, message="&" * 100 + ".", **each[n]) for n in range(201, 401)]
        shot, again = self.play(at(self.now), self.file(*rows), RUN, RUN)
        sent = mails(shot)
        self.assertGreater(len(sent), 1)
        self.assertEqual(str(sent[0]["Subject"]), f"[ Item Import ] 200 New Items, 200 Held (1 of {len(sent)})")
        everything = ""
        for message in sent:
            self.assertLess(len(html_of(message)), PAGE_LIMIT)
            everything += text_of(message)
        for n in range(1, 401):
            self.assertEqual(everything.count("W" * 26 + str(1000 + n)), 1)
        self.quiet(again)


class OnceEach(MailCase):
    def events_of_two_runs(self):
        self.tell("created", 1)
        first = self.file(line(1, "CREATED", ""))
        self.later()
        self.tell("created", 2)
        return first, self.file(line(1, "CREATED", ""), line(2, "CREATED", ""))

    def test_a_failed_send_is_tried_again_with_the_same_items(self):
        first, second = self.events_of_two_runs()
        failed, retried, then = self.play(at(self.now), first, ["mail", {"faults": ["503"]}], RUN, second, ["mail", {"faults": [""]}], RUN, RUN)
        self.assertEqual(failed["stopped_at"], "End Run As Failed")
        self.assertEqual([len(re.findall(r"^- \d", text_of(self.import_mail(shot)), re.M)) for shot in (retried, then)], [1, 1])
        self.assertIn(code(1), text_of(self.import_mail(retried)))
        self.assertIn(code(2), text_of(self.import_mail(then)))

    def test_an_email_that_went_but_was_not_remembered_goes_once(self):
        first, second = self.events_of_two_runs()
        # The table breaks right after the numbers were saved; the email goes, and the note that it went is lost.
        lost, then, last = self.play(at(self.now), first, ["set", {"loseAfter": 1}], RUN, ["set", {"loseAfter": None}], second, RUN, RUN)
        self.assertEqual(lost["stopped_at"], "End Run As Failed")
        self.assertIn("[ Item Import ] 1 New Item", subjects(lost))
        self.quiet(then)  # the same email again: the sender knows it has gone
        self.assertIn(code(2), text_of(self.import_mail(last)))

    def test_nothing_goes_without_the_state(self):
        first, _second = self.events_of_two_runs()
        for operation in ("get", "upsert"):
            for echo in (False, True, "beside"):
                with self.subTest(operation, echo=echo):
                    down, up = self.play(at(self.now), first, ["set", {"tableDown": [operation], "echo": echo}], RUN, ["set", {"tableDown": []}], RUN)
                    self.assertEqual(down["stopped_at"], "End Run As Failed")
                    self.assertEqual(mails(down, "Send Item Email"), [])
                    self.assertEqual(subjects(down), ["[ Item Import ] Email Not Sent"])
                    self.import_mail(up)

    def test_a_new_series_starts_again(self):
        self.tell("created", 1, 2, 3)
        old = self.file()
        self.series, self.events_, self.no = "another0one", [], 0
        self.tell("created", 4)
        first, second, third = self.play(at(self.now), old, RUN, self.file(), RUN, RUN)
        self.assertEqual([subjects(shot) for shot in (first, second, third)], [["[ Item Import ] 3 New Items"], ["[ Item Import ] 1 New Item"], []])

    def test_a_step_n8n_could_not_run_sends_no_second_email_and_loses_none(self):
        steps = [n["name"] for n in load(support.MAILER)["nodes"] if n["type"] == "n8n-nodes-base.code"]
        self.assertEqual(len(steps), 3)
        self.tell("created", 1)
        for step in steps:
            for error in (False, True):
                with self.subTest(step, error=error):
                    broken, then, last = self.play(at(self.now), self.file(), ["set", {"runner": {"step": step, "error": error}}], RUN, ["set", {"runner": None}], RUN, RUN)
                    self.assertEqual((broken["stopped_at"], mails(broken, "Send Item Email")), ("End Run As Failed", []))
                    self.assertEqual(subjects(then), ["[ Item Import ] 1 New Item"])
                    self.quiet(last)

    def test_the_senders_daily_limit_waits_without_an_alert(self):
        events = []
        for n in range(1, 43):
            self.tell("created", n)
            events += [at(self.now), self.file(), RUN]
            self.later(5)
        self.now += timedelta(hours=24)
        shots = self.play(*events, at(self.now), self.file(), RUN, RUN)
        self.assertEqual([len(subjects(shot)) for shot in shots], [1] * 40 + [0, 0] + [1, 1])
        self.assertTrue(all(shot["stopped_at"] is None for shot in shots))
        self.assertEqual([code(41) in text_of(mails(shots[-2])[0]), code(42) in text_of(mails(shots[-1])[0])], [True, True])


class ProblemsForOperations(MailCase):
    def test_a_file_that_is_missing_damaged_or_old_is_told_once_a_day(self):
        good, old = self.file(), self.now
        other = "[ Item Import ] Result File Missing or Not Readable"
        self.tell("held", 5)
        unknown = [{**self.events_[0], "event": "changed"}]
        cases = {"missing": (results(None), other), "damaged": (results("{"), other), "another form": (self.file(schema="xb.item_results.v2"), other),
                 "an event it does not know": (self.file(events=unknown), other), "old": (good, "[ Item Import ] No New Result for 45 Minutes")}
        for name, (file, subject) in cases.items():
            with self.subTest(name):
                times = [old + timedelta(minutes=m) for m in (46, 61, 61 + 24 * 60, 76 + 24 * 60)]
                self.now = times[-1]
                shots = self.play(*(step for moment in times for step in (at(moment), file, RUN)), self.file(events=[]), RUN, file, at(times[-1] + timedelta(hours=1)), RUN)
                self.assertEqual([subjects(shot) for shot in shots], [[subject], [], [subject], [], [], [subject]])
                self.assertTrue(all(shot["stopped_at"] is None for shot in shots))

    def test_a_file_44_minutes_old_is_fine(self):
        self.quiet(self.play(at(self.now + timedelta(minutes=44)), self.file(), RUN)[0])

    def test_an_old_file_still_tells_its_items(self):
        self.tell("created", 1)
        shot = self.play(at(self.now + timedelta(minutes=50)), self.file(), RUN)[0]
        self.assertEqual(subjects(shot), ["[ Item Import ] No New Result for 45 Minutes", "[ Item Import ] 1 New Item"])

    def test_a_problem_of_the_poster_is_told_once(self):
        self.main("run")  # no rows file at all
        value = self.result()
        first, again = self.play(at(self.now), results(value), RUN, RUN)
        self.assertEqual(subjects(first), ["[ Item Import ] The Import Has Problems"])
        self.assertIn(value["problems"][0]["message"], text_of(mails(first)[0]))
        self.quiet(again)

    def test_an_alert_that_did_not_go_is_told_at_the_next_check(self):
        self.tell("problem", 1, message="Example problem.")
        self.tell("created", 1)
        down, up, last = self.play(at(self.now), self.file(), ["set", {"down": ["Send Problem Alert"]}], RUN, ["set", {"down": []}], RUN, RUN)
        self.assertEqual([subjects(shot) for shot in (down, up, last)], [["[ Item Import ] 1 New Item"], ["[ Item Import ] The Import Has Problems"], []])

    def test_google_down_is_an_alert_without_its_words(self):
        for step in ("Find Results File", "Download Results File"):
            for fault in ({"status": 500}, {"lost": True}):
                with self.subTest(step, **fault):
                    shot = self.play(at(self.now), self.file(), ["set", {"faults": [{"step": step, **fault}]}], RUN)[0]
                    self.assertEqual((shot["stopped_at"], subjects(shot)), ("End Run As Failed", ["[ Item Import ] Email Not Sent"]))
                    self.assertNotIn("secret detail", text_of(mails(shot)[0]))


class WhoGetsIt(MailCase):
    def one(self, recipients, **sender):
        self.tell("created", 1)
        shot = self.play(at(self.now), self.file(), ["mail", {"recipients": recipients}], RUN, **{"recipient_sheet": LIST_ID, **sender})[0]
        self.reads = shot["list_reads"]
        return self.import_mail(shot)

    def test_the_addresses_on_the_list(self):
        message = self.one([["address", "note", "notice"], ["Buyer@example.com ", "", "ITEM_IMPORT"], ["other@example.com", "", "RESTOCK_WEEKLY"],
                            ["ck@example.com", "x", "ITEM_IMPORT"], ["buyer@example.com", "", "ITEM_IMPORT"], [], ["", "", "ITEM_IMPORT"]])
        self.assertEqual((str(message["To"]), str(message["Reply-To"])), ("buyer@example.com, ck@example.com", OWNER))
        self.assertNotIn("list", text_of(message))

    def test_an_address_outside_the_house_gets_nothing(self):
        message = self.one([NAMES, ["ITEM_IMPORT", "buyer@example.com"], ["ITEM_IMPORT", "someone@example.org"], ["ITEM_IMPORT", "a@example.com, b@example.org"]])
        self.assertEqual(str(message["To"]), "buyer@example.com")
        self.assertIn("2 addresses on the list cannot be used and got nothing.", text_of(message))

    def test_the_owner_when_the_list_is_no_use(self):
        cases = {"refused": (403, "could not be read"), "lost": ("lost", "could not be read"), "empty": ([], "no clear headings"), "no address": ([NAMES], "no address for this email"),
                 "a heading twice": ([["notice", "address", "address"], ["ITEM_IMPORT", "a@example.com", ""]], "no clear headings"),
                 "only bad ones": ([NAMES, ["ITEM_IMPORT", "someone@example.org"]], "No address on the list can be used")}
        for name, (recipients, words) in cases.items():
            with self.subTest(name):
                message = self.one(recipients)
                self.assertEqual(str(message["To"]), OWNER)
                for part in (text_of(message), html_of(message)):
                    self.assertIn(words, part)
                    self.assertNotIn("secret detail", part)

    def test_the_owner_as_long_as_there_is_no_list(self):
        for value in ("", "REPLACE_WITH_RECIPIENT_LIST_SPREADSHEET_ID"):
            message = self.one([NAMES, ["ITEM_IMPORT", "buyer@example.com"]], recipient_sheet=value)
            self.assertEqual((str(message["To"]), self.reads), (OWNER, 0))
            self.assertNotIn("list", text_of(message))

    def test_the_operations_inbox_in_test_mode(self):
        message = self.one([NAMES, ["ITEM_IMPORT", "buyer@example.com"]], test_mode=True)
        self.assertEqual((str(message["To"]), str(message["Subject"]), self.reads), (OPS, "[ Item Import Test ] 1 New Item", 0))

    def test_the_owner_when_n8n_could_not_run_the_step(self):
        self.tell("created", 1)
        shot = self.play(at(self.now), self.file(), ["mail", {"recipients": [NAMES, ["ITEM_IMPORT", "buyer@example.com"]], "runner": {"step": "Choose Recipients"}}], RUN, recipient_sheet=LIST_ID)[0]
        self.assertEqual(str(self.import_mail(shot)["To"]), OWNER)


class Export(unittest.TestCase):
    def test_it_is_switched_off_with_placeholders_and_keeps_no_runs(self):
        workflow = load(support.MAILER)
        self.assertIs(workflow["active"], False)
        self.assertIsNone(workflow["staticData"])
        settings = workflow["settings"]
        self.assertEqual((settings["saveDataErrorExecution"], settings["saveDataSuccessExecution"], settings["saveManualExecutions"], settings["timezone"]), ("none", "none", False, "Asia/Singapore"))
        self.assertFalse([n["name"] for n in workflow["nodes"] if "credentials" in n])
        text = json.dumps(workflow)
        for node in workflow["nodes"]:
            for ref in (node["parameters"].get(key) for key in ("workflowId", "dataTableId")):
                if ref:
                    self.assertRegex(ref["value"], r"^REPLACE_WITH_[A-Z0-9_]+$")
        self.assertIn("REPLACE_WITH_ITEM_RESULTS_FOLDER_ID", text)
        (rule,) = next(n for n in workflow["nodes"] if n["name"] == START)["parameters"]["rule"]["interval"]
        self.assertEqual(rule["expression"], "8,23,38,53 * * * *")  # the poster runs at :12, :27, :42 and :57

    def test_the_runbook_names_every_column_of_the_table(self):
        runbook = (ROOT / "docs" / "item_sheet_reader.md").read_text(encoding="utf-8")
        for name, kind in support.STATE.items():
            self.assertRegex(runbook, rf"`{name}`[^\n]*{kind}")


if __name__ == "__main__":
    unittest.main()
