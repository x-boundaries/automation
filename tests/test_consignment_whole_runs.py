"""Whole runs of the consignment invoice check, offline (#197 rows 51, 54, 109 and 110).

tests/intake_whole_run.js walks the committed export from its first step to its last, as n8n 3.6.4 does, against a
made-up mailbox, Google Drive, price list, accounts notice service and approvals Sheet. The tests look at what is left:
the files in Drive, the emails to accounts, the labels, the approval rows and the one alert. Every supplier, address
(example.com), invoice number and amount is invented. Nothing imports, activates or executes an n8n workflow.
"""

from __future__ import annotations

import base64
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

from tests import test_consignment_invoice_check_workflow as consign  # noqa: E402
from tests.n8n_code_runtime import RUNNER_JS  # noqa: E402

WALK = ROOT / "tests" / "intake_whole_run.js"
REVIEW = "Automation/Needs review"
LIST_NAME = "Example Listed"
NAMES = {"plain": "Example Consignor", "listed": LIST_NAME, "doubtful": "Example Third"}
# These run after an email was handled, or after the last one, and have no way on: n8n ends the run there, in red.
ENDS_THE_RUN = {"Note Label Problem", "Note Trial Copy Problem", "Note Approval Row Problem", "Report Problems After Filing"}
UNSOUND = {"size": "10", "sha256Checksum": "0" * 64}


class Mailbox:
    """The month's emails of three suppliers. `plain` and `listed` are a MATCH, `wrong` a MISMATCH, `doubt` a note only,
    and `report` is our own sales report email, which is ignored."""

    def __init__(self) -> None:
        self.mails: dict[str, dict] = {}
        self.pdfs: dict[str, str] = {}
        self.thread("plain", 1, consign.report_rows(), "INV-0101")
        self.thread("listed", 2, consign.vendor_export(), "INV-0202", text=consign.goods_invoice(number="INV-0202"))
        self.thread("wrong", 3, consign.report_rows([(*consign.LINES[0][:2], 9, 100.00), *consign.LINES[1:]]), "INV-0303", name="Example Third")
        self.add("doubt", 4, "Example Fourth", self.invoice("Example Fourth", "INV-0404"), sender="X <x@elsewhere.example.com>")
        self.report("doubt", 4, "Example Fourth", consign.report_rows())

    @staticmethod
    def invoice(_name: str, number: str, text: str | None = None) -> bytes:
        return ("%PDF-1.7\n" + (text or consign.invoice_text(number=number)) + "\n" + " " * 1100 + "\n%%EOF\n").encode("ascii")

    def add(self, key: str, thread: int, name: str, pdf: bytes, day: int = 0, number: int = 2, **kw) -> None:
        mail = consign.invoice_message(**{"message_id": f"51000000000{number}a{thread}{number}", "subject": f"RE: {name} Sales Report Oct 2026",
                                          "attachments": (consign.PDF,), "when_ms": consign.INVOICE_MS + thread * 60_000 + day * consign.DAY_MS, **kw})
        self.keep(key, mail, thread, pdf)

    def keep(self, key: str, mail: dict, thread: int, *files: bytes) -> None:
        mail["threadId"] = f"510000000000f00{thread}"
        self.mails[key] = mail
        for index, data in enumerate(files):
            self.pdfs[f"ATT{mail['id'][-2:]}{index}"] = base64.b64encode(data).decode("ascii")

    def report(self, key: str, thread: int, name: str, rows: list[dict], when_ms: int = consign.REPORT_MS) -> None:
        subject = f"{name} Sales Report Oct 2026"
        mail = consign.report_message(message_id=f"510000000001a{thread}1", subject=subject, when_ms=when_ms,
                                      attachments=(consign.report_named(subject + ".xlsx"),))
        self.keep(key + " report", mail, thread, b"PK\x03\x04" + json.dumps(rows).encode())

    def thread(self, key: str, thread: int, rows: list[dict], number: str, text: str | None = None, name: str | None = None) -> None:
        name = name or NAMES[key]
        self.report(key, thread, name, rows)
        self.add(key, thread, name, self.invoice(name, number, text))

    def tail(self, key: str) -> str:
        return "..." + self.mails[key]["id"][-3:]

    def settings(self, **changes) -> dict:
        suppliers = [consign.supplier_row(name="Example Consignor"),
                     consign.list_supplier(name=LIST_NAME, gmail_label="Automation/Example Listed"),
                     consign.supplier_row(name="Example Third"), consign.supplier_row(name="Example Fourth")]
        return {**consign.settings(suppliers=json.dumps(suppliers)), "price_list_file_id": consign.PRICE_LIST_ID,
                "approval_rows": True, **changes}

    def play_all(self, stories: list[list], **settings) -> list[list[dict]]:
        """Several stories, each with a mailbox and a Drive of its own; one snapshot for each run of the workflow."""
        ops = next(node for node in json.loads(consign.SENDER.read_text(encoding="utf-8"))["nodes"] if node["name"] == "Validate Alert Request")
        prices = ["price list", consign.PRICE_LIST_ID, "2026-11-01T02:00:00.000Z",
                  [consign.PRICE_HEADERS, *consign.price_rows(vendor=LIST_NAME)]]
        plan = {"runner": RUNNER_JS, "ops": ops["parameters"]["jsCode"], "stories": [
            {"workflow": str(consign.WORKFLOW), "settings": self.settings(**settings), "first": "Supplier Settings", "mails": self.mails,
             "pdfs": self.pdfs, "events": [prices, *events]} for events in stories]}
        node = shutil.which("node")
        if node is None:
            raise AssertionError("Node is required: these tests run the committed export and may not be skipped")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "plan.json"
            path.write_text(json.dumps(plan), encoding="utf-8")
            done = subprocess.run([node, str(WALK), str(path)], capture_output=True, encoding="utf-8", timeout=300, check=False)
        if done.returncode != 0:
            raise AssertionError(done.stderr[-2000:])
        return json.loads(done.stdout)

    def play(self, *events: list, **settings) -> list[dict]:
        (shots,) = self.play_all([list(events)], **settings)
        return shots


BOX = Mailbox()
FILED = {"plain": 2, "listed": 2, "wrong": 2, "doubt": 1}  # files in Drive: the invoice PDF and the check note, or the note alone
ALL = (*FILED, "plain report")
NEW = ["new emails", *ALL]


class WholeRunCase(unittest.TestCase):
    def quiet(self, shot: dict) -> None:
        self.assertEqual((None, []), (shot["stopped_at"], shot["alerts"]), shot["message"])

    def alert(self, shot: dict) -> str:
        """The one alert of a failed run, as the shared sender accepts it."""
        self.assertEqual("End Run As Failed", shot["stopped_at"], shot["message"])
        (alert,) = shot["alerts"]
        self.assertTrue(alert["accepted"], alert)
        return "\n".join(alert["lines"])

    def finished(self, shot: dict, key: str, spare_note: bool = False) -> None:
        """Filed, labelled, and out of the inbox when it is a MATCH."""
        files = [path for path, owner in zip(shot["files"], shot["from"]) if owner == key]
        if spare_note:  # the note was stored but its PDF was not: both are stored again, the note under the same name
            self.assertEqual(1, len(files) - len(set(files)), files)
            files = sorted(set(files))
        self.assertEqual(FILED[key], len(files), (key, files))
        source = "Automation/" + (LIST_NAME if key == "listed" else "Example Consignor")
        self.assertEqual([source] if key in ("plain", "listed") else sorted(["INBOX", source, REVIEW]), shot["labels"][key], key)

    def told(self, shots: list[dict]) -> list[str]:
        """The refs of every email that accounts got in these runs; none was asked for without its fields."""
        notices = [notice for shot in shots for notice in shot["notices"]]
        self.assertEqual([], [notice for notice in notices if notice["outcome"] == "rejected"])
        return [notice["ref"] for notice in notices]


REFS = ["consign:Example_Consignor-INV-0101", "consign:Example_Fourth-gmail-" + BOX.mails["doubt"]["id"],
        "consign:Example_Listed-INV-0202", "consign:Example_Third-INV-0303"]
ROWS = ["Example Consignor-INV-0101", "Example Listed-INV-0202"]


class GoodRunTests(WholeRunCase):
    def test_a_batch_is_filed_told_labelled_and_queued_and_the_same_batch_again_changes_nothing(self) -> None:
        first, again = shots = BOX.play(NEW, NEW)
        for shot in shots:
            self.quiet(shot)
            for key in FILED:
                self.finished(shot, key)
            self.assertEqual(["INBOX"], shot["labels"]["plain report"])
            self.assertEqual(ROWS, sorted(shot["approval_rows"]))
        self.assertEqual(REFS, sorted(self.told(shots)))
        self.assertEqual({"MATCH", "MISMATCH", "CANNOT_CHECK"}, {note["short"].rsplit(": ")[-1] for note in first["notices"]})
        self.assertEqual(sorted(first["files"]), sorted(again["files"]))

    def test_a_switched_off_approval_step_adds_no_row(self) -> None:
        (shot,) = BOX.play(NEW, approval_rows=False, trial_copy=False)
        self.quiet(shot)
        self.assertEqual(([], []), (shot["approval_rows"], shot["trials"]))


class OneEmailStopsTests(WholeRunCase):
    """Row 109: one email that fails does not stop the rest of its batch."""

    def faults(self) -> dict[str, tuple[list, tuple[str, ...]]]:
        """name: (what goes wrong once, the emails that stop)."""
        faults = {}
        for step, stops in (("Fetch Email Thread", "plain"), ("Download Invoice Attachment", "plain"), ("Download Report Attachment", "plain"),
                            ("Look For Earlier Copies", "plain"), ("Start Drive Upload", "plain"), ("Upload File Bytes", "plain"),
                            ("Read Back Stored Files", "plain"), ("Read Price List Details", "listed"), ("Read Price List", "listed")):
            faults[step + " answers with an error"] = (["fault", {"step": step, "nth": 1}], (stops,))
            faults[step + " loses the connection"] = (["fault", {"step": step, "nth": 1, "lost": True}], (stops,))
        for step in ("Start Drive Upload", "Upload File Bytes", "Read Back Stored Files"):  # two files at once: only the second one
            faults[step + " loses the second file"] = (["fault", {"step": step, "nth": 2, "lost": True}], ("plain",))
        faults["two emails, two causes"] = (["fault", {"step": "Look For Earlier Copies", "nth": 1}, {"step": "Fetch Email Thread", "nth": 3}], ("plain", "wrong"))
        return faults

    def test_the_emails_behind_a_stopped_one_are_finished(self) -> None:
        faults = self.faults()
        played = BOX.play_all([[fault, NEW, ["fault"], NEW] for fault, _ in faults.values()])
        for (name, (_, stops)), (shot, healed) in zip(faults.items(), played):
            with self.subTest(name):
                text = self.alert(shot)
                for key in FILED:
                    if key in stops:
                        self.assertIn(BOX.tail(key), text)
                        self.assertEqual(["INBOX"], shot["labels"][key])
                    else:
                        self.finished(shot, key)
                        self.assertNotIn(BOX.tail(key), text)
                    self.assertNotIn(BOX.mails[key]["id"], text)
                self.assertNotIn("every invoice in this check was filed", text)
                self.assertEqual(len(stops) > 1, shot["alerts"][0]["key"].startswith("run_failed:several_causes:"))
                self.quiet(healed)
                note_only = name in ("Upload File Bytes answers with an error", "Upload File Bytes loses the connection")
                for key in FILED:
                    self.finished(healed, key, spare_note=note_only and key in stops)
                self.assertEqual(REFS, sorted(self.told([shot, healed])), "one email to accounts for each invoice")
                self.assertEqual(ROWS, sorted(healed["approval_rows"]))

    def test_an_email_that_accounts_were_not_told_about_is_named(self) -> None:
        shot, healed = shots = BOX.play(["notices down", True], NEW, ["notices down", False], NEW)
        text = self.alert(shot)
        self.assertEqual("consign_notice_failed", shot["alerts"][0]["short"])
        for key in FILED:
            self.assertIn(BOX.tail(key), text)
        self.quiet(healed)
        self.assertEqual(REFS, sorted(self.told(shots)))

    def test_two_emails_that_fail_alike_within_an_hour_are_both_named(self) -> None:
        """Row 121: XB Ops Alert Email holds back an alert whose key it sent in the last 60 minutes."""
        fault = ["fault", {"step": "Fetch Email Thread", "nth": 1}]
        shots = BOX.play(fault, ["new emails", "plain"], fault, ["new emails", "wrong"], fault, ["new emails", "wrong"])
        first, second, again = ((alert["key"], alert["short"]) for alert in (shot["alerts"][0] for shot in shots))
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(second, again, "the same email again is one email in an hour")
        self.assertEqual({"consign_gmail_read_failed"}, {first[1], second[1]})
        for shot, key in zip(shots, ("plain", "wrong", "wrong")):
            self.assertIn(BOX.tail(key), self.alert(shot))

    def test_settings_that_are_not_filled_in_name_every_email(self) -> None:
        (shot,) = BOX.play(NEW, suppliers="REPLACE_WITH_SUPPLIER_TABLE_PLACEHOLDER")
        text = self.alert(shot)
        self.assertEqual(("consign_settings_invalid", []), (shot["alerts"][0]["short"], shot["files"]))
        for key in ALL:
            self.assertIn(BOX.tail(key), text)


class HalfStoredTests(WholeRunCase):
    """Row 109: a stored copy counts as filed only when its checksum is the fingerprint kept with it."""

    def test_an_unsound_copy_is_not_taken_for_the_file(self) -> None:
        broken = ["fault", {"step": "Read Back Stored Files"}]
        one = ["new emails", "plain"]
        stories = {"the PDF": (UNSOUND, ".pdf"), "the note": (UNSOUND, ".txt"), "both": (UNSOUND, "")}
        played = BOX.play_all([[broken, one, ["fault"], ["spoil the stored files", *spoil], one, one] for spoil in stories.values()])
        for (name, (_, ending)), (stopped, healed, again) in zip(stories.items(), played):
            with self.subTest(name):
                self.assertIn(BOX.tail("plain"), self.alert(stopped))
                self.assertEqual(2, len(stopped["files"]))
                self.quiet(healed)
                sort = lambda shot: sorted(path.rsplit("/", 1)[-1] for path in shot["files"])
                names = sort(stopped)
                # The good file is stored next to the unsound one, under the same name. A PDF stored again gets its note again.
                extra = [path for path in names if path.endswith(ending)] if ending == ".txt" else names
                self.assertEqual(sorted(names + extra), sort(healed))
                self.quiet(again)
                self.assertEqual(sort(healed), sort(again))
                self.assertEqual(1, len(self.told([stopped, healed, again])))

    def test_sound_copies_count_once_they_can_be_checked(self) -> None:
        one = ["new emails", "plain"]
        stopped, healed = BOX.play(["fault", {"step": "Read Back Stored Files"}], one, ["fault"], one)
        self.alert(stopped)
        self.quiet(healed)
        self.finished(healed, "plain")


class TwoBillsOfOneMonthTests(WholeRunCase):
    def test_a_held_bill_holds_the_next_bill_of_its_month(self) -> None:
        """Row 54: no MATCH, no archiving and no approval row for the second bill; a person is told to look first."""
        box = Mailbox()
        good = consign.invoice_text(number="INV-0305")
        box.add("next", 3, "Example Third", box.invoice("", "INV-0305", good), day=2, number=5)
        # The first bill was wrong by itself; the second one agrees with the report.
        box.pdfs["ATT310"] = base64.b64encode(b"PK\x03\x04" + json.dumps(consign.report_rows()).encode()).decode("ascii")
        dearer = [(*line[:3], line[3] + 1) for line in consign.LINES]
        box.pdfs["ATT320"] = base64.b64encode(box.invoice("", "", consign.invoice_text(dearer, number="INV-0303"))).decode("ascii")
        shot, alone = (shots[-1] for shots in box.play_all([[["new emails", "wrong"], ["new emails", "next"]], [["new emails", "next"]]]))
        self.quiet(shot)
        (notice,) = shot["notices"]
        self.assertEqual("CONSIGN_REVIEW", notice["kind"])
        self.assertIn("(INV-0303) was filed for this sales month and held for a person", "\n".join(notice["lines"]))
        self.assertIn(REVIEW, shot["labels"]["next"])
        self.assertIn("INBOX", shot["labels"]["next"])
        self.assertEqual([], shot["approval_rows"])
        # By itself it is the MATCH it is.
        self.assertEqual((["CONSIGN_MATCH"], ["Example Third-INV-0305"]), ([one["kind"] for one in alone["notices"]], alone["approval_rows"]))

    def test_an_old_match_note_never_wins_over_the_later_held_one(self) -> None:
        """Row 119: the PDF of a MATCH was not stored, another bill of the month came, and the first bill is run twice more."""
        for key, name, make in (("plain", "Example Consignor", consign.invoice_text), ("listed", LIST_NAME, consign.goods_invoice)):
            with self.subTest(key):
                box = Mailbox()
                number = {"plain": "INV-0101", "listed": "INV-0202"}[key]
                box.add("next", {"plain": 1, "listed": 2}[key], name, box.invoice("", "", make(number="INV-0109")), day=2, number=5)
                stopped, other, held, again = shots = box.play(["fault", {"step": "Upload File Bytes", "nth": 1}], ["new emails", key], ["fault"],
                                                               ["new emails", "next"], ["new emails", key], ["new emails", key])
                self.assertEqual(["note"], ["PDF" if path.endswith(".pdf") else "note" for path in stopped["files"]])
                for shot in (other, held, again):
                    self.quiet(shot)
                    self.assertEqual([], shot["approval_rows"])
                ref = "consign:" + name.replace(" ", "_") + "-"
                self.assertEqual([ref + "INV-0109", ref + number + "-r1"], self.told(shots))
                (notice,) = held["notices"]
                self.assertEqual("CONSIGN_REVIEW", notice["kind"])
                self.assertNotIn("could not be checked then", "\n".join(notice["lines"]))
                self.assertEqual(sorted(held["files"]), sorted(again["files"]))
                self.assertIn("INBOX", again["labels"][key])

    def test_an_old_match_note_never_counts_when_the_later_note_was_not_stored(self) -> None:
        """Row 127: as above, and the note of the held check is not stored either: only its PDF says that there was one."""
        for key, name, make in (("plain", "Example Consignor", consign.invoice_text), ("listed", LIST_NAME, consign.goods_invoice)):
            with self.subTest(key):
                box = Mailbox()
                number = {"plain": "INV-0101", "listed": "INV-0202"}[key]
                box.add("next", {"plain": 1, "listed": 2}[key], name, box.invoice("", "", make(number="INV-0109")), day=2, number=5)
                _, other, half, held, again = shots = box.play(
                    ["fault", {"step": "Upload File Bytes", "nth": 1}], ["new emails", key], ["fault"], ["new emails", "next"],
                    ["fault", {"step": "Upload File Bytes", "nth": 2}], ["new emails", key], ["fault"], ["new emails", key], ["new emails", key])
                self.assertIn(box.tail(key), self.alert(half))
                for shot in (other, held, again):
                    self.quiet(shot)
                for shot in shots:
                    self.assertEqual([], shot["approval_rows"])
                ref = "consign:" + name.replace(" ", "_") + "-"
                self.assertEqual([ref + "INV-0109", ref + number + "-r1"], self.told(shots))
                self.assertEqual("CONSIGN_REVIEW", held["notices"][0]["kind"])
                self.assertEqual(sorted(held["files"]), sorted(again["files"]))
                self.assertIn("INBOX", again["labels"][key])

    def test_the_same_pdf_held_before_is_named(self) -> None:
        """Row 120: a PDF could not be read once and went to a person; the supplier sends the same file again."""
        box = Mailbox()
        box.add("again", 1, "Example Consignor", base64.b64decode(box.pdfs["ATT120"]), day=3, number=5)
        unread, able = ["no PDF can be read", True], ["no PDF can be read", False]
        said = " - Note: The same PDF was also filed with its number not read, and held for a person. If it was keyed by hand then, do not key it again."
        for name, events, kind in (("readable now", [unread, ["new emails", "plain"], able, ["new emails", "again"]], "CONSIGN_MATCH"),
                                   ("a scan sent twice", [unread, ["new emails", "plain"], ["new emails", "again"]], "CONSIGN_REVIEW")):
            with self.subTest(name):
                first, second = box.play(*events)
                self.quiet(second)
                self.assertNotIn("same PDF", "\n".join(first["notices"][0]["lines"]))
                (notice,) = second["notices"]
                self.assertEqual(kind, notice["kind"])
                self.assertEqual(1, notice["lines"].count(said), notice["lines"])

    def test_a_forwarded_report_of_an_open_month_is_never_approved(self) -> None:
        """Row 51: the forward came after the month, the report in it was first sent before."""
        for day, kind in (("Wed, 28 Oct 2026 at 10:00", "CONSIGN_REVIEW"), ("Tue, 3 Nov 2026 at 10:00", "CONSIGN_MATCH")):
            with self.subTest(day):
                box = Mailbox()
                subject = "Example Consignor Sales Report Oct 2026"
                body = (f"From: Consignor Accounts <{consign.SUPPLIER_ADDR}>\nDate: Thu, 5 Nov 2026 at 09:00\nSubject: RE: {subject}\n\nHere.\n\n"
                        + consign.QUOTED % day)
                mail = consign.message("510000000009a92", consign.INVOICE_MS, f"Buyer <{consign.FORWARDER}>", "Fwd: RE: " + subject,
                                       attachments=(consign.PDF, consign.report_named(subject + ".xlsx")), plain=body)
                box.keep("forward", mail, 9, box.invoice("", "INV-0901"), b"PK\x03\x04" + json.dumps(consign.report_rows()).encode())
                (shot,) = box.play(["new emails", "forward"])
                self.quiet(shot)
                self.assertEqual([kind], [notice["kind"] for notice in shot["notices"]])
                self.assertEqual(kind == "CONSIGN_MATCH", bool(shot["approval_rows"]))


class RunnerFailsTests(WholeRunCase):
    """Row 110: n8n cannot run a Code step at all (runner busy, too slow, out of memory) and hands the step's input to its
    normal output. No step may take that for a result: each email is finished, or named by a failed run."""
    STORIES = {"a good batch": ([], []),
               "labels refused": ([["refuse", "Label And Archive Email"]], [["refuse"]]),
               "trial copies down": ([["trial copies down", True]], [["trial copies down", False]]),
               "approval rows down": ([["approval rows down", True]], [["approval rows down", False]]),
               "one upload refused": ([["fault", {"step": "Start Drive Upload", "nth": 3}]], [["fault"]])}

    def test_a_code_step_that_cannot_run_loses_no_email(self) -> None:
        steps = {node["name"]: "onError" in node for node in json.loads(consign.WORKFLOW.read_text(encoding="utf-8"))["nodes"]
                 if node["type"] == "n8n-nodes-base.code"}
        self.assertEqual({step for step, goes_on in steps.items() if not goes_on}, ENDS_THE_RUN)
        seen: set[str] = set()
        for story, (before, after) in self.STORIES.items():
            (shot,) = BOX.play(*before, NEW)
            ran = {step: shot["steps"].count(step) for step in steps if step in shot["steps"]}
            seen |= set(ran)
            faults = [(step, nth) for step, times in ran.items() for nth in range(1, min(times, len(ALL)) + 1)]
            played = BOX.play_all([[*before, ["runner fails", {"step": step, "nth": nth}], NEW, ["runner fails"], *after, NEW, NEW]
                                   for step, nth in faults])
            for (step, nth), shots in zip(faults, played):
                with self.subTest(story, step=step, time=nth):
                    self.check(shots[0], step, alone=not before)
                    self.quiet(shots[-1])
                    for key in FILED:
                        self.finished(shots[-1], key)
                    self.assertTrue(shots[-1]["sound"])
                    self.assertEqual(REFS, sorted(self.told(shots)), "one email to accounts for each invoice")
                    self.assertEqual(ROWS, sorted(shots[-1]["approval_rows"]))
        self.assertEqual(set(steps), seen, "a Code step that no story reaches")

    def check(self, shot: dict, step: str, alone: bool) -> None:
        self.assertNotIn("", shot["from"], "a file in Drive that no email accounts for")
        self.assertIsNotNone(shot["stopped_at"], "a step did not run and nobody is told")
        if shot["stopped_at"] == step:
            self.assertIn(step, ENDS_THE_RUN)
            return
        text = self.alert(shot)
        stopped = [line for line in text.splitlines() if line.startswith("Stopped: ")]
        named = [key for key in ALL if BOX.tail(key) in text]
        self.assertTrue(named, text)
        for key in FILED:
            if key not in named:
                self.finished(shot, key)
            elif shot["from"].count(key) < FILED[key]:
                self.assertTrue(any(BOX.tail(key) in line for line in stopped), "not in Drive, and not named as stopped: " + text)
        if alone:
            self.assertEqual(1, len(named), "one failure, but several emails are named: " + text)


if __name__ == "__main__":
    unittest.main()
