"""The emails about the item import (#546 slice sheet-reader), walked as a whole workflow with the committed senders.

The results come from the item poster itself, run over its SQLite book, so a change of its file shows here. No n8n, Google, AutoCount
or email account is touched; every item, price, name and address is invented.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from _item_poster_support import PosterCase, code, refusal, row as poster_row  # noqa: E402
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
    return {"row": 100 + n, "kind": "new", "item_code": code(n), "copy": 1, "description": f"EX_Example Item {n}", "reasons": ["zero:Price"], "message": message, "fields": [], "status": status, **over}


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

    def test_a_changed_code_and_the_same_item_name_the_other_code_and_its_stock(self):
        """Row 108, from the poster's run to the email: a changed code (1 to 11), a second line for item 2, and a mistyped digit."""
        self.start()
        self.book.add(poster_row(1))
        self.book.add(poster_row(2))
        self.book.stock(code(1), 5)
        self.book.stock(code(2), 7)
        self.known = (poster_row(1), poster_row(2))
        self.put()
        self.main("run")
        self.later()
        self.known = (poster_row(2),)
        self.run_twice(poster_row(1, ItemCode=code(11)), poster_row(2, ItemCode=code(12)), poster_row(3, ItemCode="2000000000000"), poster_row(4))
        message = self.import_mail(self.play(at(self.now), results(self.result()), RUN)[0])
        self.assertEqual(str(message["Subject"]), "[ Item Import ] 2 New Items, 2 Held")
        for text in (text_of(message), re.sub(r"<[^>]+>", " ", html_of(message))):
            for words in ("New items: the code was changed in the sheet", f"The sheet had this item as {code(1)} before. AutoCount still has 5 in stock under it.",
                          "Stock under an old code stays there until somebody moves it in AutoCount.",
                          f"Same item as {code(2)} in row 500 of the sheet, 7 in stock.", "The last digit does not fit, so a digit is wrong.",
                          "Same item: keep one line for it, with the right code.", "Then add the item in AutoCount by hand."):
                self.assertIn(words.casefold(), " ".join(text.split()).casefold())
            self.assertEqual((text.count(code(11)) >= 1, text.count(code(4)) >= 1), (True, True))

    def test_every_sentence_about_another_code_fits_the_email_whole(self):
        self.start()
        for item in (poster_row(1), poster_row(2)):
            self.book.add(item, IsActive="F")
            self.book.stock(item["ItemCode"], 1234)
        self.known = (poster_row(1),)
        self.put()
        self.main("run")
        self.later()
        self.known = ()
        self.run_twice(poster_row(1, ItemCode="2000000000000"), poster_row(2, ItemCode=code(12)))
        text = " ".join(text_of(self.import_mail(self.play(at(self.now), results(self.result()), RUN)[0])).split())
        for words in (f"a digit is wrong. The sheet had this item as {code(1)} before.", f"has this item as {code(2)} (inactive), 1234 in stock. Not certain if its code was changed."):
            self.assertIn(words, text)

    def test_the_sentence_about_a_sheet_that_lost_rows_fits_the_email_whole(self):
        self.start()
        lines = [poster_row(n) for n in range(1, 13)]
        for item in lines:
            self.book.add(item, IsActive="F")
        self.book.stock(code(1), 1234)
        self.known = lines
        self.put()
        self.main("run")
        self.later()
        self.known = ()
        self.run_twice(poster_row(1, ItemCode=code(21)))
        text = " ".join(text_of(self.import_mail(self.play(at(self.now), results(self.result()), RUN)[0])).split())
        self.assertIn(f"may have had the code {code(1)} (inactive) before, 1234 in stock. That is not certain.", text)

    def test_both_of_two_old_codes_and_their_stock_are_in_the_email(self):
        """Row 117."""
        self.start()
        old = poster_row(1), {**poster_row(1), "ItemCode": code(2)}
        for item, stock in zip(old, ("0", "1234.5")):
            self.book.add(item, IsActive="F")
            self.book.stock(item["ItemCode"], float(stock))
        self.known = old
        self.put()
        self.main("run")
        self.later()
        self.known = ()
        self.run_twice(poster_row(1, ItemCode=code(11)))
        self.assertEqual(self.status(11)[0], "CREATED")
        text = " ".join(text_of(self.import_mail(self.play(at(self.now), results(self.result()), RUN)[0])).split())
        self.assertRegex(text, rf"The sheet had this item as {code(2)} \(1234.5\d* in stock\) and {code(1)} \(0 in stock\) before\.")
        self.assertNotIn(" more.", text)

    def test_a_new_style_number_is_told_with_its_first_item(self):
        """Row 123, from the poster's run to the email: two items of one new style, and a style whose item AutoCount refused."""
        self.start()
        self.bridge.on = lambda fields: refusal() if fields["ItemCode"] == code(3) else None
        self.run_twice(poster_row(1, ItemClass="EX-2001"), poster_row(2, ItemClass="EX-2001"), poster_row(3, ItemClass="EX-7777"), new_item_class="send")
        self.assertEqual([self.status(n)[0] for n in (1, 2, 3)], ["CREATED", "CREATED", "HELD"])
        first, quiet = self.play(at(self.now), results(self.result()), RUN, RUN)
        message = self.import_mail(first)
        self.assertEqual(str(message["Subject"]), "[ Item Import ] 2 New Items, 2 New Style Numbers, 1 Held")
        for text in (text_of(message), re.sub(r"<[^>]+>", " ", html_of(message))):
            flat = " ".join(text.split())
            for words in ("2 new style numbers were added to AutoCount.", "New style numbers in AutoCount", "The import added them, because AutoCount did not have them.", f"{code(3)}, not in AutoCount yet"):
                self.assertIn(words.casefold(), flat.casefold())
            self.assertEqual((flat.count("EX-2001"), flat.count("EX-7777"), flat.count("not in AutoCount yet")), (1, 1, 2 if "Held: not" in flat else 1))
        self.quiet(quiet)

    def test_a_new_style_number_alone_is_an_email_and_its_item_may_be_in_by_now(self):
        style = {"message": "x.", "reasons": ["class_made:EX-2001", "class_without_item"], "fields": [{"field": "ItemClass", "sheet": "EX-2001", "autocount": None, "before": None}]}
        self.tell("new_class", 1, **style)
        self.assertEqual(self.events_[0]["reasons"], style["reasons"])
        alone = self.import_mail(self.play(at(self.now), self.file(), RUN)[0])
        self.assertEqual(str(alone["Subject"]), "[ Item Import ] 1 New Style Number")
        self.assertIn(code(1) + ", not in AutoCount yet", text_of(alone))
        self.tell("created", 1)
        both = self.import_mail(self.play(at(self.now), self.file(), RUN)[0])
        self.assertEqual(str(both["Subject"]), "[ Item Import ] 1 New Item, 1 New Style Number")
        self.assertNotIn("not in AutoCount yet", text_of(both))

    def test_a_new_style_number_names_the_one_it_is_nearly_the_same_as(self):
        """Row 138."""
        for n, near in ((1, ["class_is_near:EX-2002"]), (2, [])):
            self.tell("new_class", n, reasons=[f"class_made:EX-200{n}", *near], fields=[{"field": "ItemClass", "sheet": f"EX-200{n}", "autocount": None, "before": None}])
        message = self.import_mail(self.play(at(self.now), self.file(), RUN)[0])
        for text in (text_of(message), " ".join(re.sub(r"<[^>]+>", "", html_of(message)).split())):
            self.assertEqual(text.count("EX-2001, nearly the same as EX-2002"), 1)
            self.assertEqual(text.count("nearly the same as EX"), 1)
            self.assertIn("Look at each one", " ".join(text.split()))

    def test_a_held_style_number_is_told_what_to_do(self):
        near, other = ["near_class:EX-2001:EX-2002"], ["not_certain:X"]
        for reasons, words in (((near,), "Style number: correct it on the sheet. Is it right? Then add it in AutoCount by hand, and the line goes in."),
                               ((["class_without_digit:TBC"],), "Style number: correct it on the sheet."), ((other,), "Same item: keep one line for it, with the right code."),
                               ((near, other), "Then add the item or the style number in AutoCount by hand.")):
            with self.subTest(reasons):
                self.setUp()
                for n, one in enumerate(reasons, start=1):
                    self.tell("held", n, reasons=one)
                self.assertIn(words, " ".join(text_of(self.import_mail(self.play(at(self.now), self.file(), RUN)[0])).split()))

    def test_the_words_about_the_same_item_come_only_with_such_a_line(self):
        self.start()
        self.run_twice(poster_row(1), poster_row(2, Price="0"))
        text = text_of(self.import_mail(self.play(at(self.now), results(self.result()), RUN)[0]))
        self.assertNotIn("by hand", text)
        self.assertNotIn("code was changed", text)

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

    def test_a_held_line_that_is_in_autocount_before_the_email_is_not_told(self):
        for status in ("DIFFERS", "EXISTS"):
            with self.subTest(status):
                self.tell("held", 1)
                shot = self.play(at(self.now), self.file(line(1, status, "")), RUN)[0]
                self.quiet(shot)
                self.assertEqual(shot["state"][0]["emailed_no"], self.no)
        # Held first, made later, and the reader leaves it out by now: it is told as made only.
        self.tell("created", 1)
        text = text_of(self.import_mail(self.play(at(self.now), self.file(), RUN)[0]))
        self.assertEqual(text.count(code(1)), 1)
        self.assertNotIn("held", text.lower())

    def test_a_held_line_is_told_whatever_the_last_run_knew(self):
        self.tell("held", 1)
        cases = {"stopped": self.file(result="stopped", read_at=None), "no reading": self.file(result="attention", read_at=None),
                 "another item needs a look": self.file(line(9, "CHECK", "x."), result="attention", read_at=None),
                 "just edited": self.file(line(1, "WAITING", "Not settled yet.")), "just put right": self.file(line(1, "READY", "")), "not in the last reading": self.file(line(2, "WAITING", ""))}
        for name, file in cases.items():
            with self.subTest(name):
                first, then = self.play(at(self.now), file, RUN, self.file(line(1)), RUN)
                self.assertEqual(subjects(first), ["[ Item Import ] 1 Line Held"])
                self.assertIn(f"- {code(1)} [row 101] | Price is 0.", text_of(self.import_mail(first)))
                self.quiet(then)

    def test_a_line_held_right_before_an_outage_is_told_after_it(self):
        """The poster goes on without the reader, so its next results know no rows."""
        self.start()
        self.run_twice(poster_row(1, Price="0"), poster_row(2))
        self.assertEqual((self.status(1)[0], self.status(2)[0]), ("HELD", "CREATED"))
        for _ in range(6):
            self.later()
            self.main("run")
        self.assertEqual((self.result()["result"], self.result()["read_at"], self.result()["rows"]), ("attention", None, []))
        message = self.import_mail(self.play(at(self.now), results(self.result()), RUN)[0])
        self.assertEqual(str(message["Subject"]), "[ Item Import ] 1 New Item, 1 Held")
        self.assertIn(f"- {code(1)} [row 100] | Price is 0.", text_of(message))

    def test_a_code_on_two_rows_is_two_lines(self):
        self.start()
        self.run_twice(poster_row(1), poster_row(1))
        text = text_of(self.import_mail(self.play(at(self.now), results(self.result()), RUN)[0]))
        self.assertEqual(text.count(code(1)), 2)
        self.assertEqual(["row 100" in text, "row 101" in text], [True, True])

    def test_more_than_300_newly_held_lines_are_counted(self):
        self.tell("held", *range(1, 321))
        sent = mails(self.play(at(self.now), self.file(*(line(n) for n in range(1, 321))), RUN)[0])
        self.assertEqual([str(message["Subject"]) for message in sent], [f"[ Item Import ] 320 Lines Held ({n} of 6)" for n in range(1, 7)])
        self.assertEqual(["And 20 more held, not listed here." in text_of(message) for message in sent], [False] * 5 + [True])

    def test_new_style_numbers_take_no_place_of_the_300_held_lines(self):
        self.tell("new_class", *range(1, 6), fields=[{"field": "ItemClass", "sheet": "EX-2001", "autocount": None, "before": None}])
        self.tell("held", *range(11, 316))
        sent = mails(self.play(at(self.now), self.file(*(line(n) for n in range(11, 316))), RUN)[0])
        self.assertEqual(str(sent[0]["Subject"]), f"[ Item Import ] 5 New Style Numbers, 305 Lines Held (1 of {len(sent)})")
        self.assertIn("And 5 more held, not listed here.", text_of(sent[-1]))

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
        shot = self.play(at(self.now), self.file(line(1, "EXISTS", ""), *(line(n) for n in range(2, 90))), RUN)[0]
        self.assertEqual(subjects(shot), ["[ Item Import ] 1 New Item, 88 Held"])
        self.assertIn("And 63 more held, not listed here.", text_of(mails(shot)[0]))

    def test_older_held_lines_fill_only_the_room_of_the_last_part(self):
        self.tell("created", *range(1, 41))
        made = [line(n, "CREATED", "") for n in range(1, 41)]
        (message,) = mails(self.play(at(self.now), self.file(*made, *(line(n) for n in range(100, 130))), RUN)[0])
        self.assertEqual(str(message["Subject"]), "[ Item Import ] 40 New Items, 30 Held")
        self.assertEqual(len(set(re.findall(r"20000000\d{5}", html_of(message)))), 50)
        self.assertIn("And 20 more held, not listed here.", text_of(message))

    def test_the_biggest_emails_keep_their_tables_and_list_every_item(self):
        wide = {"item_code": "W" * 26, "description": "W&" * 50}
        numbers = range(1, 201)
        fields = [{"field": "Price", "sheet": "123456.78", "autocount": "1", "before": None}, {"field": "ItemBrand", "sheet": "&" * 30, "autocount": "1", "before": None}]
        each = {n: {**wide, "item_code": "W" * 26 + str(1000 + n), "fields": fields} for n in range(1, 401)}
        for n in range(1, 101):  # half of them with a changed code, whose table has the longest cells
            each[n].update(reasons=["code_changed:X"], message="&" * 100 + ".")
        for n in numbers:
            self.tell("created", n, **each[n])
        for n in range(201, 401):
            self.tell("held", n, **each[n])
        for n in range(1, 21):  # as many new style numbers as one run can add
            self.tell("new_class", n, item_code="V" * 30, description="V&" * 50, reasons=["class_made:X", "class_is_near:" + "&" * 30], fields=[{"field": h, "sheet": "&" * 30, "autocount": None, "before": None} for h in ("ItemClass", "ItemBrand")])
        rows = [line(n, "CREATED", **{"message": "", **each[n]}) for n in numbers] + [line(n, message="&" * 100 + ".", **each[n]) for n in range(201, 401)]
        shot, again = self.play(at(self.now), self.file(*rows), RUN, RUN)
        sent = mails(shot)
        self.assertGreater(len(sent), 1)
        self.assertEqual(str(sent[0]["Subject"]), f"[ Item Import ] 200 New Items, 20 New Style Numbers, 200 Held (1 of {len(sent)})")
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

    def test_parts_keep_their_lines_when_the_sheet_changes_before_the_second_try(self):
        """The first part went, the second did not, and meanwhile lines of the first part were put right."""
        # EXISTS leaves the email, READY stays in it. The last pair: with EXISTS nothing at all is left of the first part.
        for status, new, corrected in ((status, *pair) for status in ("READY", "EXISTS") for pair in ((20, 5), (20, 30), (0, 50))):
            with self.subTest(status=status, new=new, corrected=corrected):
                self.events_, self.no = [], 0
                items, lines = range(1, new + 1), range(100, 170)
                if new:
                    self.tell("created", *items)
                self.tell("held", *lines)
                made = [line(n, "CREATED", "") for n in items]
                first = self.file(*made, *(line(n) for n in lines))
                second = self.file(*made, *(line(n, status, "") if n < 100 + corrected else line(n) for n in lines))
                shots = self.play(at(self.now), first, ["mail", {"faults": ["", "ECONNREFUSED"], "tries": 0}], RUN, second, ["mail", {"faults": [""], "tries": 0}], RUN, RUN)
                self.assertEqual([len(subjects(shot)) for shot in shots], [1, 1, 0])  # the first part, then the second
                told = [found for shot in shots for message in mails(shot, "Send Item Email") for found in set(re.findall(r"20000000\d{5}", html_of(message)))]
                self.assertEqual(sorted(told), [code(n) for n in (*items, *lines)])

    def test_a_line_held_while_an_email_is_tried_again_is_told_once(self):
        self.tell("created", 1)
        first = self.file(line(1, "CREATED", ""))
        self.later()
        self.tell("held", 2)
        second = self.file(line(1, "CREATED", ""), line(2), line(3))
        shots = self.play(at(self.now), first, ["mail", {"faults": ["503"]}], RUN, second, ["mail", {"faults": [""]}], RUN, RUN, RUN)
        self.assertEqual([subjects(shot) for shot in shots[1:]], [["[ Item Import ] 1 New Item, 1 Held"], ["[ Item Import ] 1 Line Held"], []])
        self.assertEqual([code(2) in text_of(self.import_mail(shot)) for shot in shots[1:3]], [False, True])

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

    def test_two_rows_of_the_state_stop_it(self):
        first, _second = self.events_of_two_runs()
        row = {"name": "item_import", "series": self.series, "emailed_no": 0, "sending_no": 0, "alerted_no": 0, "told_file": ""}
        shot = self.play(at(self.now), first, ["set", {"state": [{"id": 1, **row}, {"id": 2, **row}]}], RUN)[0]
        self.assertEqual((shot["stopped_at"], subjects(shot)), ("End Run As Failed", ["[ Item Import ] Email Not Sent"]))
        self.assertIn("II_STATE_READ", text_of(mails(shot)[0]))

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
                    self.assertIn("II_RESULTS_FIND." if step == "Find Results File" else "II_RESULTS_DOWNLOAD.", text_of(mails(shot)[0]))
                    self.assertNotIn("secret detail", text_of(mails(shot)[0]))


    def test_a_busy_google_is_asked_again(self):
        self.tell("created", 1)
        for step in ("Find Results File", "Download Results File"):
            for status in (429, 503):
                with self.subTest(step, status=status):
                    shot = self.play(at(self.now), self.file(), ["set", {"faults": [{"step": step, "status": status, "times": 2}]}], RUN)[0]
                    self.assertEqual(subjects(shot), ["[ Item Import ] 1 New Item"])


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

    def test_more_than_20_addresses(self):
        message = self.one([NAMES, *(["ITEM_IMPORT", f"person{n}@example.com"] for n in range(1, 26)), ["ITEM_IMPORT", "someone@example.org"]])
        self.assertEqual(str(message["To"]).replace("\n", "").split(", "), [f"person{n}@example.com" for n in range(1, 21)])
        self.assertIn("1 address on the list cannot be used and got nothing. At most 20 addresses get this: the last 5 addresses on the list got nothing.", text_of(message))

    def test_a_busy_google_is_asked_again_for_the_list(self):
        people = [NAMES, ["ITEM_IMPORT", "buyer@example.com"]]
        self.tell("created", 1)
        for faults, to in (([429, 503], "buyer@example.com"), ([503, 503, 503], OWNER)):
            with self.subTest(faults):
                shot = self.play(at(self.now), self.file(), ["mail", {"recipients": people, "listFaults": faults}], RUN, recipient_sheet=LIST_ID)[0]
                self.assertEqual((str(self.import_mail(shot)["To"]), shot["list_reads"]), (to, 3))

    def test_a_setting_that_is_no_sheet_id_is_said_in_the_small_print(self):
        for value in ("https://docs.google.com/spreadsheets/d/" + LIST_ID + "/edit", " " + LIST_ID, " ", "made up"):
            with self.subTest(value):
                message = self.one([NAMES, ["ITEM_IMPORT", "buyer@example.com"]], recipient_sheet=value)
                self.assertEqual((str(message["To"]), self.reads), (OWNER, 0))
                for part in (text_of(message), html_of(message)):
                    self.assertIn("The setting recipient_sheet is no sheet ID: only the owner gets this.", part)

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


class SeenByTheHealthCheck(MailCase):
    """Every run that got as far as its plan leaves the time in the table, so a workflow that stands still shows the next morning."""

    def checked(self, shot) -> str:
        (row,) = shot["state"]
        return row.get("checked_at")

    def test_a_run_with_nothing_to_tell_leaves_its_time_too(self):
        first, second = self.play(at(self.now), self.file(), RUN, at(self.now + timedelta(minutes=15)), RUN)
        self.quiet(first)
        self.quiet(second)
        moments = [datetime.fromisoformat(self.checked(shot)) for shot in (first, second)]
        for moment, minutes in zip(moments, (0, 15)):
            self.assertAlmostEqual((moment - self.now).total_seconds(), minutes * 60, delta=5)

    def test_a_missing_results_file_is_the_posters_trouble_not_this_workflows(self):
        shot = self.play(at(self.now), RUN)[0]
        self.assertAlmostEqual((datetime.fromisoformat(self.checked(shot)) - self.now).total_seconds(), 0, delta=5)

    def test_a_run_that_stops_leaves_the_old_time(self):
        self.tell("created", 1)
        good, stopped = self.play(at(self.now), self.file(), RUN, at(self.now + timedelta(minutes=15)), ["set", {"faults": [{"step": "Find Results File", "status": 503}]}], RUN)
        self.assertEqual(stopped["stopped_at"], "End Run As Failed")
        self.assertEqual(self.checked(stopped), self.checked(good))


class WhenAStepBreaksOff(unittest.TestCase):
    """n8n starts the error workflow for what the two workflows cannot tell themselves: a crash, a time-out, a step without an alert."""

    NAMES = {"Item Import - Read Stock Master Sheet": "[ Item Import ] Reading the Sheet Stopped", "Item Import - Send Emails": "[ Item Import ] Email Not Sent"}

    def alert(self, *errors) -> list[dict]:
        return support.play(support.ERRORS, [["set", {"senderSettings": SENDER}], *(["run", {"item": error}] for error in errors)], {}, "An Item Workflow Broke Off")

    def broke(self, name, step, **over) -> dict:
        return {"execution": {"id": "4711", "url": "https://n8n.example.com/x", "mode": "trigger", "lastNodeExecuted": step,
                              "error": {"message": "secret detail 61.25", "stack": "secret detail"}, **over}, "workflow": {"id": "x", "name": name}}

    def test_both_workflows_are_told_with_their_step(self):
        self.assertEqual(set(self.NAMES), {load(path)["name"] for path in (support.READER, support.MAILER)})
        for name, subject in self.NAMES.items():
            with self.subTest(name):
                shot = self.alert(self.broke(name, "Any Problem To Tell"))[0]
                self.assertIsNone(shot["stopped_at"], shot["message"])
                self.assertEqual(subjects(shot), [subject])
                (message,) = mails(shot)
                self.assertIn("Last step: Any Problem To Tell.", text_of(message))
                self.assertIn("n8n execution 4711.", text_of(message))
                self.assertNotIn("secret detail", text_of(message) + html_of(message) + json.dumps(shot["log"]))

    def test_a_run_that_told_its_own_stop_is_not_told_again(self):
        for path in (support.READER, support.MAILER):
            workflow = load(path)
            (end,) = [n["name"] for n in workflow["nodes"] if n["type"] == "n8n-nodes-base.stopAndError"]
            shot = self.alert(self.broke(workflow["name"], end))[0]
            self.assertEqual((shot["stopped_at"], shot["sent"]), (None, []))

    def test_a_crash_that_names_no_step_and_an_unknown_workflow_are_told_too(self):
        crash, other = self.alert(self.broke("Item Import - Send Emails", None), {"trigger": {"error": {"message": "secret detail"}}, "workflow": {"id": "y", "name": "Renamed"}})
        self.assertEqual((subjects(crash), subjects(other)), (["[ Item Import ] Email Not Sent"], ["[ Item Import ] A Run Broke Off"]))
        self.assertIn("n8n may have stopped", text_of(mails(crash)[0]))

    def test_the_same_step_is_told_once_an_hour(self):
        error = self.broke("Item Import - Send Emails", "List Emails")
        self.assertEqual([len(subjects(shot)) for shot in self.alert(error, error)], [1, 0])

    def test_it_is_switched_off_and_needs_no_code_step(self):
        workflow = load(support.ERRORS)
        self.assertEqual((workflow["active"], workflow["staticData"], workflow["settings"]["saveDataErrorExecution"], workflow["settings"]["availableInMCP"]), (False, None, "none", False))
        self.assertNotIn("errorWorkflow", workflow["settings"])  # it would start itself
        self.assertFalse([n["name"] for n in workflow["nodes"] if "onError" in n])  # an alert that did not go must not look well
        self.assertEqual({n["type"].split(".")[-1] for n in workflow["nodes"]}, {"errorTrigger", "if", "set", "executeWorkflow", "stickyNote"})
        self.assertFalse([n["name"] for n in workflow["nodes"] if "credentials" in n])
        self.assertRegex(next(n for n in workflow["nodes"] if n["name"] == "Send Ops Alert")["parameters"]["workflowId"]["value"], r"^REPLACE_WITH_[A-Z0-9_]+$")
        self.assertIn("Publish it before the other two", next(n for n in workflow["nodes"] if n["name"] == "Start Here")["parameters"]["content"])


class Export(unittest.TestCase):
    def test_it_is_switched_off_with_placeholders_and_keeps_no_runs(self):
        workflow = load(support.MAILER)
        self.assertIs(workflow["active"], False)
        self.assertIsNone(workflow["staticData"])
        settings = workflow["settings"]
        self.assertEqual((settings["saveDataErrorExecution"], settings["saveDataSuccessExecution"], settings["saveManualExecutions"], settings["timezone"]), ("none", "none", False, "Asia/Singapore"))
        self.assertEqual(settings["errorWorkflow"], "REPLACE_WITH_ITEM_IMPORT_ERROR_ALERT_WORKFLOW_ID")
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
