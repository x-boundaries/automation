"""Whole runs of the SIMBA and Town Council intakes, offline (#244 rows 10 to 13, and Code steps that n8n cannot run).

tests/intake_whole_run.js walks each committed export from its first step to its last, as n8n 3.6.4 does, against a
made-up mailbox and Google Drive. Each story is a list of things that happen (a year folder is made, Google fails once,
Gmail refuses label changes, a new email, the next morning); the tests look at what is left in Drive, on the emails and
in the alerts. Nothing imports, activates or executes an n8n workflow, and nothing contacts Gmail or Google Drive.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import test_simba_invoice_intake_workflow as simba  # noqa: E402
from tests import test_town_council_notice_intake_workflow as tc  # noqa: E402
from tests.n8n_code_runtime import RUNNER_JS  # noqa: E402

EXPORTS = ROOT / "n8n-workflows"
WALK = ROOT / "tests" / "intake_whole_run.js"
MORNING = ["every morning"]
UNSOUND = {"size": "10", "sha256Checksum": "0" * 64}


def code_of(export: str, step: str) -> str:
    nodes = json.loads((EXPORTS / export).read_text(encoding="utf-8"))["nodes"]
    return next(node for node in nodes if node["name"] == step)["parameters"]["jsCode"]


class Intake:
    """One intake with three made-up bills, oldest first: `first`, `second` and `third` (all of January 2027)."""

    def __init__(self, system: str, export: str, daily: str, settings: dict, source: str, review: str, waiting: str,
                 label_step: str) -> None:
        self.system, self.export, self.daily, self.settings = system, export, daily, settings
        self.source, self.review, self.waiting, self.label_step = source, review, waiting, label_step
        self.mails: dict[str, dict] = {}
        self.pdfs: dict[str, str] = {}

    def add(self, key: str, mail: dict, pdf_path: str, pdf: bytes) -> None:
        number = len(self.mails) + 1
        mail["id"] = mail["threadId"] = f"51000000000{number}a{number}{number}"
        mail["internalDate"] = str(1799197200000 + number * 60_000)
        self.mails[key] = mail
        self.pdfs[pdf_path] = base64.b64encode(pdf).decode("ascii")

    def tail(self, key: str) -> str:
        return "..." + self.mails[key]["id"][-3:]

    def play(self, *events: list) -> list[dict]:
        """The story's events in order; one snapshot for each run of the workflow."""
        (shots,) = self.play_all([list(events)])
        return shots

    def play_all(self, stories: list[list]) -> list[list[dict]]:
        """Several stories, each with a mailbox and a Drive of its own."""
        plan = {"runner": RUNNER_JS, "ops": code_of("ops_alert_email.workflow.json", "Validate Alert Request"),
                "stories": [{"workflow": str(EXPORTS / self.export), "settings": self.settings, "daily": self.daily,
                             "mails": self.mails, "pdfs": self.pdfs, "events": events} for events in stories]}
        node = shutil.which("node")
        if node is None:
            raise AssertionError("Node is required: these tests run the committed exports and may not be skipped")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "plan.json"
            path.write_text(json.dumps(plan), encoding="utf-8")
            done = subprocess.run([node, str(WALK), str(path)], capture_output=True, encoding="utf-8", timeout=300, check=False)
        if done.returncode != 0:
            raise AssertionError(done.stderr[-2000:])
        return json.loads(done.stdout)

    def alert(self, shot: dict) -> dict:
        """The one ERROR alert of a failed run, as the shared sender gets it."""
        if self.system == "TC-NOTICE":
            (alert,) = [one for one in shot["alerts"] if one.get("severity") == "ERROR"]
            assert alert["accepted"], alert
            return alert
        result = simba.run_one("Build Error Alert", [{"json": {
            "execution": {"id": shot["execution"], "lastNodeExecuted": shot["stopped_at"], "error": {"message": shot["message"]}},
            "workflow": {"name": "SIMBA Invoices - Email To Drive"}}}], workflow=simba.ERROR_WORKFLOW)
        assert result["ok"], result
        alert = result["output"][0]["json"]
        checked = simba.run_one("Validate Alert Request", [{"json": dict(alert, system=self.system)}],
                                workflow=simba.OPS_ALERT_WORKFLOW)
        assert checked["output"][0]["json"]["valid"] is True, (alert, checked)
        return alert


def intakes() -> tuple[Intake, Intake]:
    bills = Intake("SIMBA-INV", "simba_invoice_intake.workflow.json", "Check Mailbox Access", simba.SETTINGS,
                   "Automation/SIMBA", "Automation/Needs review", simba.SETTINGS["waiting_label_name"], "Label SIMBA Email")
    notices = Intake("TC-NOTICE", "town_council_notice_intake.workflow.json", "Intake Settings", tc.SETTINGS,
                     "Automation/Town Council", "Automation/Needs review", tc.SETTINGS["waiting_label"], "Label And Archive Email")
    for number, key in enumerate(("first", "second", "third"), 1):
        invoice, token = f"S000000010{number}", f"TOKEN{number}"
        bills.add(key, simba.direct(invoice=invoice, issued=f"0{number}-Jan-2027",
                                    link=simba.TRACKER.replace("SYNTHETICTOKEN123", token)),
                  f"/v1/invoices/{token}/pdf", b"%PDF-1.7\n" + simba.pdf_text(invoice).encode() + b"%%EOF\n")
        pdf = tc.PDF_BYTES + key.encode()
        notices.add(key, tc.direct(month="Jan 2027", attachments=(
            tc.attachment_part(name=f"notice {key}.pdf", size=len(pdf), attachment_id=f"ATT{number}"),)), f"ATT{number}", pdf)
        if number == 1:
            corrected = b"%PDF-1.7\n" + simba.pdf_text(invoice).encode() + b"corrected %%EOF\n"
    # A bill SIMBA sends again, corrected, with the invoice number of the first one; and two emails that need a person.
    bills.add("corrected", simba.direct(invoice="S0000000101", issued="01-Jan-2027",
                                        link=simba.TRACKER.replace("SYNTHETICTOKEN123", "TOKEN9")), "/v1/invoices/TOKEN9/pdf", corrected)
    for number, key in enumerate(("doubt", "doubt too"), 5):
        unsure = "mx.google.com; dmarc=fail header.from=example.com"
        invoice = f"S000000010{number}"
        bills.add(key, simba.direct(auth=unsure, invoice=invoice, issued="01-Jan-2027",
                                    link=simba.TRACKER.replace("SYNTHETICTOKEN123", f"TOKEN{number}")),
                  f"/v1/invoices/TOKEN{number}/pdf", b"%PDF-1.7\n" + simba.pdf_text(invoice).encode() + b"%%EOF\n")
        notices.add(key, tc.direct(auth=unsure, month="Jan 2027"), f"ATT{number}", tc.PDF_BYTES)
    return bills, notices


INTAKES = intakes()
ALL = ("first", "second", "third")
NEW = ["new emails", *ALL]


class WholeRunCase(unittest.TestCase):
    def done(self, intake: Intake, shot: dict, *keys: str) -> None:
        """These emails are finished: the one source label, out of the inbox, no waiting label."""
        for key in keys:
            self.assertEqual([intake.source], shot["labels"][key], (intake.system, key))

    def quiet(self, shot: dict) -> None:
        self.assertEqual((None, []), (shot["stopped_at"], [one for one in shot["alerts"] if one.get("severity") == "ERROR"]),
                         shot["message"])


class GoodRunTests(WholeRunCase):
    def test_three_bills_are_filed_labelled_and_archived(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                (shot,) = intake.play(["year", 2027], NEW)
                self.quiet(shot)
                self.assertEqual(3, len(shot["files"]))
                self.assertTrue(all(path.startswith("FOLDER_PARENT/2027/Bills/") for path in shot["files"]), shot["files"])
                self.done(intake, shot, *ALL)


class OldestFirstTests(WholeRunCase):
    """Row 10: when a notice and its corrected version both wait, the first one keeps the plain name."""

    def test_waiting_and_new_emails_are_handled_oldest_first(self) -> None:
        stories = {"waiting": ([NEW, ["year", 2027], MORNING], 1),
                   "new, newest given first": ([["year", 2027], ["new emails", "third", "second", "first"]], 0)}
        for intake in INTAKES:
            for label, (events, last) in stories.items():
                with self.subTest(intake.system, story=label):
                    shot = intake.play(*events)[last]
                    self.quiet(shot)
                    ids = [intake.mails[key]["id"] for key in ALL]
                    self.assertEqual(ids, [trial["ref"].split("-")[-1] for trial in shot["trials"]])
                    if intake.system == "TC-NOTICE":
                        names = {key: next(path for path in shot["files"] if f"notice {key}" in path) for key in ALL}
                        self.assertEqual([None, "2", "3"], [
                            name[-6:-5] if name.endswith(").pdf") else None for name in names.values()], names)


class HalfStoredTests(WholeRunCase):
    """Row 11: a copy Google stored but that could not be checked does not count as filed by itself."""

    def stories(self, intake: Intake, spoil: dict) -> dict[str, list[dict]]:
        broken = [["fault", {"step": "Read Back Stored File"}]]
        after = [["fault"], ["spoil the stored files", spoil]]
        return {"new email run again": intake.play(["year", 2027], *broken, ["new emails", "first"], *after, ["new emails", "first"]),
                "waiting email, next morning": intake.play(["new emails", "first"], ["year", 2027], *broken, MORNING, *after, MORNING)[1:]}

    def test_an_unsound_copy_is_not_taken_for_the_bill(self) -> None:
        for intake in INTAKES:
            for label, (stopped, again) in self.stories(intake, UNSOUND).items():
                with self.subTest(intake.system, story=label):
                    self.assertIsNotNone(stopped["stopped_at"])
                    self.assertEqual(1, len(stopped["files"]))
                    self.assertIn("INBOX", stopped["labels"]["first"])
                    self.quiet(again)
                    self.assertEqual(2, len(again["files"]), "the bill itself must be filed next to the unsound copy")
                    self.assertEqual(1, len(set(again["files"])), "an unsound copy gives the bill no (2)")
                    self.done(intake, again, "first")

    def test_a_sound_copy_counts_once_it_was_checked(self) -> None:
        for intake in INTAKES:
            for label, (stopped, again) in self.stories(intake, {}).items():
                with self.subTest(intake.system, story=label):
                    self.assertIsNotNone(stopped["stopped_at"])
                    self.quiet(again)
                    self.assertEqual(1, len(again["files"]))
                    self.done(intake, again, "first")


class OneEmailStopsTests(WholeRunCase):
    """Row 12: one bill that cannot be handled does not stop the bills behind it."""
    STEPS = ("Fetch Full Email", "Look For Existing Copy In Drive", "Open Parent Folder", "Look For Year Folder",
             "Start Drive Upload", "Upload File Bytes", "Read Back Stored File")

    def test_the_bills_behind_a_stopped_one_are_filed(self) -> None:
        for intake in INTAKES:
            for step in self.STEPS:
                fault = ["fault", {"step": step, "nth": 1}]
                with self.subTest(intake.system, step=step, run="new emails"):
                    (shot,) = intake.play(["year", 2027], fault, NEW)
                    self.assertIsNotNone(shot["stopped_at"])
                    self.done(intake, shot, "second", "third")
                    self.assertEqual(["INBOX"], shot["labels"]["first"])
                    text = "\n".join(intake.alert(shot)["lines"])
                    self.assertIn(intake.tail("first"), text)
                    self.assertNotIn(intake.tail("second"), text)
                    self.assertIn("again", text)
                with self.subTest(intake.system, step=step, run="waiting emails"):
                    _, shot, healed = intake.play(NEW, ["year", 2027], fault, MORNING, ["fault"], MORNING)
                    self.assertIsNotNone(shot["stopped_at"])
                    self.done(intake, shot, "second", "third")
                    self.assertEqual(sorted(["INBOX", intake.waiting]), shot["labels"]["first"])
                    text = "\n".join(intake.alert(shot)["lines"])
                    self.assertIn(intake.tail("first"), text)
                    self.assertIn("next morning", text)
                    self.quiet(healed)
                    self.assertEqual(3, len(healed["files"]))
                    self.done(intake, healed, *ALL)

    def test_a_waiting_bill_whose_alert_cannot_be_sent_does_not_hold_up_the_others(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                (shot,) = intake.play(["alerts down", True], NEW)
                self.assertIsNotNone(shot["stopped_at"])
                self.assertEqual({key: sorted(["INBOX", intake.waiting]) for key in ALL}, {key: shot["labels"][key] for key in ALL})

    def test_the_alert_names_every_stopped_email(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                (shot,) = intake.play(["year", 2027], ["fault", {"step": "Start Drive Upload", "nth": 1},
                                                       {"step": "Look For Year Folder", "nth": 3}], NEW)
                self.done(intake, shot, "second")
                text = "\n".join(intake.alert(shot)["lines"])
                self.assertIn(intake.tail("first"), text)
                self.assertIn(intake.tail("third"), text)
                self.assertNotIn(intake.mails["first"]["id"], text)


class LabelsRefusedTests(WholeRunCase):
    """Row 13: when Gmail refuses label changes, the alert says what is left, and the next morning puts it right."""

    def test_the_alert_says_what_is_left_and_the_next_morning_puts_it_right(self) -> None:
        for intake in INTAKES:
            for refused in ([intake.label_step, "Take Off Waiting Label"], [intake.label_step]):
                with self.subTest(intake.system, refused=refused):
                    _, shot, healed = intake.play(NEW, ["year", 2027], ["refuse", *refused], MORNING, ["refuse"], MORNING)
                    self.assertIsNotNone(shot["stopped_at"])
                    self.assertEqual(3, len(shot["files"]))
                    text = "\n".join(intake.alert(shot)["lines"])
                    for key in ALL:
                        self.assertIn(intake.tail(key), text)
                        self.assertIn(intake.waiting, shot["labels"][key], "it must be looked at again the next morning")
                    self.assertIn("label", text)
                    self.quiet(healed)
                    self.assertEqual(shot["files"], healed["files"])
                    self.done(intake, healed, *ALL)

    def test_a_waiting_label_that_stays_on_hides_nothing_else(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                _, shot, healed = intake.play(NEW, ["year", 2027], ["refuse", "Take Off Waiting Label"],
                                              ["fault", {"step": "Start Drive Upload", "nth": 1}], MORNING,
                                              ["refuse"], ["fault"], MORNING)
                self.assertIsNotNone(shot["stopped_at"])
                self.assertEqual(2, len(shot["files"]))
                text = "\n".join(intake.alert(shot)["lines"])
                self.assertIn(intake.tail("first"), text)
                self.assertIn("waiting label could not be taken off", text)
                self.quiet(healed)
                self.assertEqual(3, len(healed["files"]))
                self.done(intake, healed, *ALL)

    def test_a_filed_bill_that_is_run_again_gets_its_missing_labels(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                shot, again = intake.play(["year", 2027], ["refuse", intake.label_step], ["new emails", "first"],
                                          ["refuse"], ["new emails", "first"])
                self.assertEqual(["INBOX"], shot["labels"]["first"])
                self.quiet(again)
                self.assertEqual(shot["files"], again["files"])
                self.done(intake, again, "first")


class SameNumberTests(WholeRunCase):
    """A SIMBA bill that comes again, corrected, with the same invoice number is filed next to the first one."""
    bills = INTAKES[0]

    def test_a_corrected_bill_with_the_same_number_is_filed_too(self) -> None:
        both = ["new emails", "first", "corrected"]
        for label, events in {"both wait": [both, ["year", 2027], MORNING], "both new": [["year", 2027], both]}.items():
            with self.subTest(label):
                shot = self.bills.play(*events)[-1]
                self.quiet(shot)
                self.assertEqual(["first", "corrected"], shot["from"])
                self.assertEqual([".pdf", " (2).pdf"], [path.split("S0000000101")[1] for path in shot["files"]])
                self.done(self.bills, shot, "first", "corrected")

    def test_the_same_bills_again_store_nothing_new(self) -> None:
        both = ["new emails", "first", "corrected"]
        shot, again = self.bills.play(["year", 2027], both, both)
        self.quiet(again)
        self.assertEqual(2, len(again["files"]))
        self.assertEqual(shot["files"], again["files"])

    def test_a_corrected_bill_that_cannot_be_downloaded_is_reported(self) -> None:
        pdfs = dict(self.bills.pdfs)
        self.addCleanup(setattr, self.bills, "pdfs", pdfs)
        self.bills.pdfs = {path: pdf for path, pdf in pdfs.items() if path != "/v1/invoices/TOKEN9/pdf"}
        (shot,) = self.bills.play(["year", 2027], ["new emails", "first", "corrected"])
        self.assertEqual(["first", "corrected"], shot["from"], "the filed bill, and a note in the review folder")
        self.assertIn("SIMBA Needs Review/Needs review - ", shot["files"][1])
        self.assertIn("INBOX", shot["labels"]["corrected"])
        self.assertIn(self.bills.review, shot["labels"]["corrected"])
        self.assertEqual(["needs_review_" + self.bills.tail("corrected")[-3:]], [alert["key"] for alert in shot["alerts"]])

    def test_the_same_pdf_in_another_email_is_not_filed_twice(self) -> None:
        pdfs = dict(self.bills.pdfs)
        self.addCleanup(setattr, self.bills, "pdfs", pdfs)
        self.bills.pdfs = {**pdfs, "/v1/invoices/TOKEN9/pdf": pdfs["/v1/invoices/TOKEN1/pdf"]}
        (shot,) = self.bills.play(["year", 2027], ["new emails", "first", "corrected"])
        self.quiet(shot)
        self.assertEqual(["first"], shot["from"])
        self.done(self.bills, shot, "first", "corrected")


UNNAMED_PDF = {"mimeType": "application/pdf", "filename": "", "body": {"size": 9, "data": "JVBERi0"}}


def with_part(mail: dict, part: dict) -> dict:
    mail["payload"]["parts"].append(part)
    return mail


def boxed(part: dict, levels: int) -> dict:
    """The part inside that many containers."""
    for _ in range(levels):
        part = {"mimeType": "multipart/mixed", "filename": "", "body": {"size": 0}, "parts": [part]}
    return part


def second_emails() -> Intake:
    """SIMBA: one bill, and other emails with its invoice number that cannot be filed by themselves."""
    first = INTAKES[0]
    emails = Intake(first.system, first.export, first.daily, first.settings, first.source, first.review, first.waiting, first.label_step)
    same, corrected, gone, stranger, unsafe, other = (simba.TRACKER.replace("SYNTHETICTOKEN123", token) for token in (
        "TOKEN1", "TOKEN9", "TOKEN8", "TOKEN7", "TOKEN6", "TOKEN5"))
    bill = {"invoice": "S0000000101", "issued": "01-Jan-2027"}
    pdf = b"%PDF-1.7\n" + simba.pdf_text("S0000000101").encode() + b"%%EOF\n"
    for key, mail in {
        "bill": simba.direct(link=same, **bill),
        "forward, same PDF": simba.forwarded(link=same, **bill),
        "forward, corrected": simba.forwarded(link=corrected, **bill),
        "forward, link is dead": simba.forwarded(link=gone, **bill),
        "forward, PDF attached": simba.forwarded(link="https://example.com/x", attachments=("bill.pdf",), **bill),
        "forward, same PDF and one attached": simba.forwarded(link=same, attachments=("bill.pdf",), **bill),
        "SIMBA's own, no date": simba.direct(link=corrected, **dict(bill, issued="soon")),
        "not proven, corrected": simba.direct(auth="mx.google.com; dmarc=fail header.from=example.com", link=corrected, **bill),
        "not proven, same PDF": simba.direct(auth="mx.google.com; dmarc=fail header.from=example.com", link=same, **bill),
        "forward, unnamed PDF": with_part(simba.forwarded(link=same, **bill), UNNAMED_PDF),
        "forward, unnamed email": with_part(simba.forwarded(link=same, **bill), {
            "mimeType": "message/rfc822", "filename": "", "body": {"size": 9}}),
        "forward, file without a type": with_part(simba.forwarded(link=same, **bill), {"filename": "", "body": {"size": 9}}),
        "forward, PDF too deep to read": with_part(simba.forwarded(link=same, **bill), boxed(
            {"mimeType": "application/pdf", "filename": "bill.pdf", "body": {"attachmentId": "A9", "size": 9}}, 12)),
        "SIMBA's own, unnamed PDF": with_part(simba.direct(link=same, **bill), UNNAMED_PDF),
        "forward, unnamed picture": with_part(simba.forwarded(link=same, **bill), boxed(
            {"mimeType": "image/png", "filename": "", "body": {"size": 9, "data": "iVBORw0"}}, 11)),
        "forward, calendar text": with_part(simba.forwarded(link=same, **bill), {
            "mimeType": "text/calendar", "filename": "", "body": {"size": 9, "data": "QkVHSU4"}}),
        # Row 35: nothing is wrong with these emails of SIMBA itself, only with the PDF behind the link.
        "SIMBA's own, same PDF": simba.direct(link=same, **bill),
        "SIMBA's own, corrected": simba.direct(link=corrected, **bill),
        "SIMBA's own, another account": simba.direct(link=stranger, **bill),
        "SIMBA's own, a third account": simba.direct(link=other, **bill),
        "SIMBA's own, link is dead": simba.direct(link=gone, **bill),
        "SIMBA's own, unsafe PDF": simba.direct(link=unsafe, **bill),
    }.items():
        emails.add(key, mail, "/v1/invoices/TOKEN1/pdf", pdf)
    for token, content in {"TOKEN9": pdf + b"corrected", "TOKEN6": pdf + b"<< /S /JavaScript >>",
                           "TOKEN7": b"%PDF-1.7\n" + simba.pdf_text("S0000000101", "ZZ0000000003").encode() + b"%%EOF\n",
                           "TOKEN5": b"%PDF-1.7\n" + simba.pdf_text("S0000000101", "ZZ0000000004").encode() + b"%%EOF\n"}.items():
        emails.pdfs[f"/v1/invoices/{token}/pdf"] = base64.b64encode(content).decode("ascii")
    return emails


FILED_ALREADY = "A bill with this invoice number is filed already, from another email. Compare the two first."


class NotFiledByItselfTests(WholeRunCase):
    """Rows 24 and 35: an email with the number of a bill filed from another email, which cannot be filed by itself (or whose
    PDF fails its check), is archived only when its PDF is that same bill. Anything else goes to review with an alert."""
    emails = second_emails()
    MADE = ["year", 2027]

    def after_the_bill(self, *keys: str) -> list[dict]:
        shots = self.emails.play(self.MADE, ["new emails", "bill"], *(["new emails", key] for key in keys))
        self.assertEqual(["bill"], shots[0]["from"])
        return shots[1:]

    def in_review(self, shot: dict, key: str, reason: str, stored: str | None) -> None:
        self.quiet(shot)
        self.assertEqual(sorted(["INBOX", self.emails.source, self.emails.review]), shot["labels"][key])
        (alert,) = shot["alerts"]
        self.assertTrue(alert["accepted"], alert)
        self.assertEqual("needs_review_" + self.emails.tail(key)[-3:], alert["key"])
        self.assertIn(reason, next(line for line in alert["lines"] if line.startswith("Reason: ")))
        self.assertIn(FILED_ALREADY, alert["lines"])
        if stored:
            self.assertIn("Drive: review copy stored in the review folder", alert["lines"])
            self.assertEqual(["bill", key], shot["from"])
            self.assertIn("SIMBA Needs Review/Needs review - ", shot["files"][1])
            self.assertTrue(shot["files"][1].endswith(stored), shot["files"])
        else:
            self.assertIn("Drive: nothing new stored", alert["lines"])

    def test_the_same_pdf_is_archived_without_a_second_copy(self) -> None:
        # A picture or more text is no other bill.
        for key in ("forward, same PDF", "forward, unnamed picture", "forward, calendar text"):
            with self.subTest(key):
                (shot,) = self.after_the_bill(key)
                self.quiet(shot)
                self.assertEqual((["bill"], []), (shot["from"], shot["alerts"]))
                self.done(self.emails, shot, key)

    def test_another_pdf_or_one_that_cannot_be_compared_goes_to_review(self) -> None:
        for key, reason, stored in (("forward, corrected", "PDF_DIFFERS_FROM_FILED", ".pdf"),
                                    ("SIMBA's own, no date", "PDF_DIFFERS_FROM_FILED", ".pdf"),
                                    ("not proven, corrected", "PDF_DIFFERS_FROM_FILED", ".pdf"),
                                    ("forward, link is dead", "PDF_NOT_COMPARED", ".txt"),
                                    ("forward, PDF attached", "PDF_NOT_COMPARED", ".txt"),
                                    ("forward, same PDF and one attached", "PDF_NOT_COMPARED", ".txt"),
                                    # Row 34: a file without a name or an id, or too deep to read, is another file too.
                                    ("forward, unnamed PDF", "PDF_NOT_COMPARED", ".txt"),
                                    ("forward, unnamed email", "PDF_NOT_COMPARED", ".txt"),
                                    ("forward, file without a type", "PDF_NOT_COMPARED", ".txt"),
                                    ("forward, PDF too deep to read", "PDF_NOT_COMPARED", ".txt"),
                                    ("SIMBA's own, unnamed PDF", "PDF_NOT_COMPARED", ".txt"),
                                    # Never archived: Gmail could not prove that it comes from SIMBA.
                                    ("not proven, same PDF", "SENDER_NOT_VERIFIED", None)):
            with self.subTest(key):
                shot, again = self.after_the_bill(key, key)
                self.in_review(shot, key, reason, stored)
                self.in_review(again, key, reason, None)
                self.assertEqual(shot["files"], again["files"])

    def test_a_filed_bill_sent_again_with_a_bad_pdf_goes_to_review_as_a_forward_does(self) -> None:
        # Row 35: SIMBA sends a filed bill again and the PDF fails its check. A PDF that is safe to keep is kept, because its
        # link may stop working, and the alert and the note say that the bill is filed already.
        for key, problem, compared, stored in (
                ("SIMBA's own, another account", "PDF_ACCOUNT_NOT_OURS", "PDF_DIFFERS_FROM_FILED", ".pdf"),
                ("SIMBA's own, link is dead", "PDF_NOT_AVAILABLE", "PDF_NOT_COMPARED", ".txt"),
                ("SIMBA's own, unsafe PDF", "PDF_ACTIVE_CONTENT", "PDF_NOT_COMPARED", ".txt")):
            with self.subTest(key):
                shot, again = self.after_the_bill(key, key)
                self.in_review(shot, key, f"{problem}, {compared}", stored)
                self.in_review(again, key, f"{problem}, {compared}", None)
                self.assertEqual(shot["files"], again["files"])

    def test_the_alert_about_a_bill_that_is_not_filed_never_says_it_is(self) -> None:
        # Row 71: the same emails as after a filed bill, each also a second time, when only its review copy is in Drive.
        for key in ("not proven, same PDF", "forward, same PDF", "forward, link is dead", "SIMBA's own, another account"):
            with self.subTest(key):
                for shot in self.emails.play(self.MADE, ["new emails", key], ["new emails", key]):
                    self.quiet(shot)
                    self.assertEqual([key], shot["from"])
                    (alert,) = shot["alerts"]
                    self.assertNotIn(FILED_ALREADY, alert["lines"])

    def test_every_bad_pdf_of_a_bill_that_is_not_filed_is_kept_once(self) -> None:
        # Row 73: the link of the second bad PDF may stop working too.
        one, two, dead = "SIMBA's own, another account", "SIMBA's own, a third account", "SIMBA's own, link is dead"
        shots = self.emails.play(self.MADE, *(["new emails", key] for key in (one, two, one, two, dead)))
        self.assertEqual([[one], [one, two], [one, two], [one, two], [one, two]], [shot["from"] for shot in shots])
        self.assertTrue(shots[1]["files"][1].endswith("S0000000101 (2).pdf"), shots[1]["files"])
        for shot, stored in zip(shots, ("review copy stored in the review folder",) * 2 + ("nothing new stored",) * 3):
            self.quiet(shot)
            (alert,) = shot["alerts"]
            self.assertIn("Drive: " + stored, alert["lines"])

    def test_a_filed_bill_sent_again_that_cannot_be_read(self) -> None:
        # The very same PDF is a copy whatever its text says; another one is kept for a person.
        cannot_read = ["no PDF can be read", True]
        _, same = self.emails.play(self.MADE, ["new emails", "bill"], cannot_read, ["new emails", "SIMBA's own, same PDF"])
        self.quiet(same)
        self.assertEqual((["bill"], []), (same["from"], same["alerts"]))
        self.done(self.emails, same, "SIMBA's own, same PDF")
        _, other = self.emails.play(self.MADE, ["new emails", "bill"], cannot_read, ["new emails", "SIMBA's own, corrected"])
        self.in_review(other, "SIMBA's own, corrected", "PDF_TEXT_UNREADABLE, PDF_DIFFERS_FROM_FILED", ".pdf")

    def test_a_download_that_fails_once_never_archives_the_email(self) -> None:
        (_, shot) = self.emails.play(self.MADE, ["new emails", "bill"], ["fault", {"step": "Download Invoice PDF"}],
                                     ["new emails", "forward, same PDF"])
        self.in_review(shot, "forward, same PDF", "PDF_NOT_COMPARED", ".txt")

    def test_a_code_step_that_cannot_run_never_archives_another_pdf(self) -> None:
        nodes = json.loads((EXPORTS / self.emails.export).read_text(encoding="utf-8"))["nodes"]
        code = {node["name"] for node in nodes if node["type"] == "n8n-nodes-base.code"}
        for key in ("forward, corrected", "forward, PDF attached", "SIMBA's own, another account"):
            (shot,) = self.after_the_bill(key)
            steps = sorted(set(shot["steps"]) & code)
            self.assertIn("Prepare Drive File", steps)
            played = self.emails.play_all([[self.MADE, ["new emails", "bill"], ["runner fails", {"step": step}], ["new emails", key]]
                                           for step in steps])
            for step, (_, shot) in zip(steps, played):
                with self.subTest(key, step=step):
                    self.assertIn("INBOX", shot["labels"][key])
                    asked = [alert["key"] for alert in shot["alerts"] if alert["accepted"]]
                    self.assertTrue(shot["stopped_at"] or asked == ["needs_review_" + self.emails.tail(key)[-3:]], shot["labels"][key])

    def test_a_corrected_pdf_is_kept_next_to_an_older_review_copy(self) -> None:
        # The link may stop working, so another PDF is stored even when the review folder holds one of this bill already.
        shots = self.emails.play(self.MADE, ["new emails", "forward, same PDF"], ["new emails", "bill"], ["new emails", "forward, corrected"],
                                 ["new emails", "forward, link is dead"])
        self.assertEqual([1, 2, 3, 3], [len(shot["files"]) for shot in shots])
        self.assertTrue(shots[2]["files"][2].endswith("S0000000101 (2).pdf"), shots[2]["files"])
        self.assertIn(self.emails.review, shots[2]["labels"]["forward, corrected"])
        self.in_review(shots[3], "forward, link is dead", "PDF_NOT_COMPARED", None)

    def test_a_review_copy_never_counts_as_the_filed_bill(self) -> None:
        # Row 25: the bill itself is filed although the review folder holds the same PDF.
        _, shot = self.emails.play(self.MADE, ["new emails", "forward, same PDF"], ["new emails", "bill"])
        self.quiet(shot)
        self.assertEqual(["forward, same PDF", "bill"], shot["from"])
        self.assertTrue(shot["files"][1].startswith("FOLDER_PARENT/2027/Bills/"), shot["files"])
        self.done(self.emails, shot, "bill")

    def test_every_filed_copy_is_compared(self) -> None:
        # Row 25: a bill and its corrected version are filed; a further email with either PDF stores nothing.
        bills = INTAKES[0]
        for token in ("TOKEN1", "TOKEN9"):
            for key, mail in {"SIMBA's own": simba.direct, "forward": simba.forwarded}.items():
                with self.subTest(key, token=token):
                    emails = intakes()[0]
                    emails.add("again", mail(invoice="S0000000101", issued="01-Jan-2027",
                                             link=simba.TRACKER.replace("SYNTHETICTOKEN123", token)),
                               f"/v1/invoices/{token}/pdf", base64.b64decode(bills.pdfs[f"/v1/invoices/{token}/pdf"]))
                    _, shot = emails.play(self.MADE, ["new emails", "first", "corrected"], ["new emails", "again"])
                    self.quiet(shot)
                    self.assertEqual(["first", "corrected"], shot["from"])
                    self.done(emails, shot, "again")


class SameCauseTests(WholeRunCase):
    """Row 21: the shared sender holds back a repeat of the same key for 60 minutes. Two new bills that fail for the same
    cause within that time are both named to a person."""

    def held_back(self, intake: Intake, sent: dict, later: dict) -> bool:
        five_minutes_ago = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        request = dict(later, system=intake.system, valid=True)
        result = simba.run_one("Decide Fold Or Send", [{"json": {"id": 1, "system": intake.system, "key": sent["key"], "severity": "ERROR",
                                                                "outcome": "sent", "sent_at": five_minutes_ago}}],
                               {"Validate Alert Request": {"json": request}}, workflow=simba.OPS_ALERT_WORKFLOW)
        self.assertTrue(result["ok"], result)
        return result["output"][0]["json"]["held_outcome"] is not None

    def test_two_new_bills_with_the_same_cause_are_both_named(self) -> None:
        causes = {"stopped": ["fault", {"step": "Start Drive Upload"}], "no labels": None}
        for intake in INTAKES:
            for cause, event in causes.items():
                with self.subTest(intake.system, cause=cause):
                    shots = intake.play(["year", 2027], event or ["refuse", intake.label_step], ["new emails", "first"], ["new emails", "second"])
                    one, two = (intake.alert(shot) for shot in shots)
                    self.assertIn(intake.tail("second"), "\n".join(two["lines"]))
                    self.assertFalse(self.held_back(intake, one, two), (one["key"], two["key"]))
                    self.assertTrue(self.held_back(intake, one, one), "the same alert again is still held back")

    def test_two_runs_that_stop_before_any_email_is_named_give_two_alerts(self) -> None:
        # Row 32: a step that serves the whole run stops it, so no email is named. The execution number is in the key.
        bills, notices = INTAKES
        code = json.loads((EXPORTS / bills.export).read_text(encoding="utf-8"))["nodes"]
        stops = {node["name"] for node in code if node["type"] == "n8n-nodes-base.code" and "onError" not in node}
        refused = {"Note Label Failure": ["refuse", bills.label_step], "Note Archive Failure": ["refuse", "Archive SIMBA Email"],
                   "Note Stopped Email": ["fault", {"step": "Start Drive Upload"}]}
        stories = [(bills, step, {"step": step}, refused.get(step, ["refuse"])) for step in sorted(stops - {"Find Waiting Label"})]
        self.assertLessEqual({"Oldest Email First", "Report Failures", *refused}, stops)
        stories.append((notices, "Oldest Email First", {"step": "Oldest Email First", "error": True}, ["refuse"]))
        for intake, step, fault, before in stories:
            with self.subTest(intake.system, step=step):
                shots = intake.play(["year", 2027], before, ["runner fails", fault], ["new emails", "first"], ["new emails", "second"])
                one, two = (intake.alert(shot) for shot in shots)
                self.assertFalse(self.held_back(intake, one, two), (one["key"], two["key"]))
                self.assertTrue(self.held_back(intake, one, one), "the same alert again is still held back")
                self.assertTrue(two["key"].endswith(shots[1]["execution"]), two["key"])
                self.assertNotIn(shots[1]["execution"], two["short"])

    def test_the_morning_look_keeps_one_key_for_one_cause(self) -> None:
        # These emails keep their waiting label and are tried again by themselves, so a repeat may be held back.
        for intake in INTAKES:
            with self.subTest(intake.system):
                _, one, two = intake.play(["new emails", "first"], ["year", 2027], ["fault", {"step": "Start Drive Upload"}], MORNING, MORNING)
                self.assertTrue(self.held_back(intake, intake.alert(one), intake.alert(two)))


class RunnerFailsTests(WholeRunCase):
    """n8n cannot run a Code step at all (runner busy, too slow, out of memory) and hands the step's input to its normal
    output. No step may take that for a result: each email is filed, still waiting, or named by a failed run."""

    def stories(self, intake: Intake) -> dict[str, tuple[list, list, tuple[str, ...], list]]:
        """name: (what happened before, the run in which the runner fails once, its emails, what happens afterwards)."""
        some = ("doubt", "first", "second")
        new, later = ["new emails", *some], ["new emails", "doubt too", "first", "second"]
        made = ["year", 2027]
        stories = {
            "new, folder there": ([made, ["new emails", "doubt"]], later, tuple(later[1:]), []),
            "new, folder missing": ([], new, some, [made]),
            "waiting, folder made": ([new, made], MORNING, some, []),
            "waiting, folder still missing": ([new], MORNING, some, [made]),
            "waiting, labels refused": ([new, made, ["refuse", intake.label_step]], MORNING, some, [["refuse"]]),
            "new, one upload refused": ([made, ["fault", {"step": "Start Drive Upload", "nth": 2}]], new, some, [["fault"]]),
            "new, trial copies down": ([made, ["trial copies down", True]], new, some, [["trial copies down", False]]),
        }
        if intake.system == "SIMBA-INV":
            stories["new, archive refused"] = ([made, ["refuse", "Archive SIMBA Email"]], new, some, [["refuse"]])
        return stories

    def code_steps(self, intake: Intake) -> dict[str, bool]:
        """Every Code step of the export; True when it goes on after an error."""
        nodes = json.loads((EXPORTS / intake.export).read_text(encoding="utf-8"))["nodes"]
        return {node["name"]: "onError" in node for node in nodes if node["type"] == "n8n-nodes-base.code"}

    def check(self, intake: Intake, shot: dict, step: str, goes_on: bool, keys: tuple[str, ...]) -> None:
        self.assertNotIn("", shot["from"], "a file in Drive that no email accounts for")
        failed = shot["stopped_at"] is not None
        named = ""
        if failed and shot["stopped_at"] != step:
            named = "\n".join(intake.alert(shot)["lines"])
        elif failed:
            self.assertFalse(goes_on)
        for key in keys:
            labels = shot["labels"][key]
            stored = key in shot["from"]
            told = intake.tail(key) in named or shot["stopped_at"] == step
            self.assertTrue(stored or intake.waiting in labels or told, f"{key} is lost without a word: {labels}")
            if "INBOX" not in labels or intake.review in labels:
                self.assertTrue(stored, f"{key} is labelled as handled, but nothing is in Drive: {labels}")
            if not failed:
                self.assertTrue(stored or intake.waiting in labels, key)
            elif told and not stored and shot["stopped_at"] != step:
                # Named as stopped, never under "nothing needs filing again".
                self.assertTrue(any(intake.tail(key) in line for line in named.splitlines()
                                    if line.startswith(("Stopped: ", "Not handled: "))), named)
        asked = [alert["key"][-3:] for alert in shot["alerts"]
                 if alert["accepted"] and alert["key"].startswith("needs_review_")]
        self.assertTrue({intake.tail(key)[-3:] for key in keys if key in shot["from"]}.issuperset(asked),
                        "a review alert about a bill that is not in Drive")

    def test_a_code_step_that_cannot_run_loses_no_email(self) -> None:
        for intake in INTAKES:
            steps = self.code_steps(intake)
            seen: set[str] = set()
            for story, (before, run, keys, after) in self.stories(intake).items():
                at = sum(event[0] in ("new emails", "every morning") for event in before)
                (shots,) = intake.play_all([[*before, run]])
                for step in sorted(set(shots[at]["steps"]) & set(steps)):
                    seen.add(step)
                again = [*after, MORNING, ["new emails", *keys], ["new emails", *keys]]
                faults = [(step, nth) for step in sorted(set(shots[at]["steps"]) & set(steps))
                          for nth in range(1, min(2, shots[at]["steps"].count(step)) + 1)]
                played = intake.play_all([[*before, ["runner fails", {"step": step, "nth": nth}], run, ["runner fails"], *again]
                                          for step, nth in faults])
                for (step, nth), shots in zip(faults, played):
                    with self.subTest(intake.system, story=story, step=step, time=nth):
                        self.check(intake, shots[at], step, steps[step], keys)
                        healed = shots[-1]
                        self.quiet(healed)
                        self.assertEqual(sorted(set(healed["from"])), sorted(healed["from"]), "one file for each email")
                        self.assertTrue(set(keys) <= set(healed["from"]), healed["from"])
                        self.assertLessEqual(healed["review_folders"], 1)
                        self.done(intake, healed, "first", "second")
            self.assertEqual(set(steps) - {"Plan Monthly Notice Check", "Check Monthly Notice Search", "Build Failure Alert"},
                             seen - {"Build Failure Alert"}, "a Code step that no story reaches")

    def test_the_monthly_check_that_cannot_run_is_reported(self) -> None:
        notices = INTAKES[1]
        for step in ("Plan Monthly Notice Check", "Check Monthly Notice Search"):
            with self.subTest(step):
                (shot,) = notices.play(["runner fails", {"step": step}], ["start at", "Plan Monthly Notice Check"])
                self.assertEqual("run_failed:monthly_check_failed", notices.alert(shot)["key"])

    def test_a_daily_look_that_cannot_read_the_label_touches_no_other_email(self) -> None:
        notices = INTAKES[1]
        _, shot = notices.play(["new emails", "first"], ["year", 2027], ["runner fails", {"step": "Find Waiting Label"}], MORNING)
        self.assertEqual("run_failed:waiting_look_failed", notices.alert(shot)["key"])
        self.assertNotIn("One Email At A Time", shot["steps"])


if __name__ == "__main__":
    unittest.main()
