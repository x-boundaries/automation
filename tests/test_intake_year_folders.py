"""Offline contracts for the year folders of the SIMBA and Town Council intakes (#244 row 7).

A bill is filed in the folder of its OWN year, found by name under one parent folder. When that folder is missing,
there twice, or closed to the workflow's Google account, nothing is stored: the email gets a waiting label, one alert
says what to do, and every morning the waiting emails go through the same steps again.

The committed Code steps run the way n8n 3.6.4 runs them (tests/n8n_code_runtime.py), on made-up emails and Google
answers. The alerts go through the real Validate Alert Request of XB Ops Alert Email. Nothing here imports, activates
or executes an n8n workflow, and nothing contacts Gmail or Google Drive.
"""

from __future__ import annotations

import base64
import email
import email.policy
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import test_simba_invoice_intake_workflow as simba  # noqa: E402
from tests import test_town_council_notice_intake_workflow as tc  # noqa: E402
from tests import test_xb_email_subjects as senders  # noqa: E402
from tests.email_alert_samples import joined  # noqa: E402
from tests.n8n_code_runtime import nearest_output, run_code_steps  # noqa: E402
from tests.test_n8n_code_step_runtime import EARLIER_STEP, texts_in  # noqa: E402

EXPORTS = ROOT / "n8n-workflows"
OPS = json.loads((EXPORTS / "ops_alert_email.workflow.json").read_text(encoding="utf-8"))
FOLDER = "application/vnd.google-apps.folder"
LOOP = "One Email At A Time"
STOPPED = "Note Stopped Email"
PARENT = "FOLDER_PARENT"
MAIL = "18f0a1b2c3d4e5f6"


class Intake:
    """One of the two intakes: its export, its test settings and what differs between them."""

    def __init__(self, module, export: str, system: str, waiting_key: str, month_key: str, daily: str, runbook: str) -> None:
        self.workflow = json.loads((EXPORTS / export).read_text(encoding="utf-8"))
        self.nodes = {node["name"]: node for node in self.workflow["nodes"]}
        self.module, self.system, self.waiting_key, self.month_key = module, system, waiting_key, month_key
        self.daily, self.runbook = daily, runbook
        self.settings = dict(module.SETTINGS)
        self.waiting_label = self.settings[waiting_key]

    def run(self, node: str, item: dict, refs: dict | None = None) -> dict:
        """One Code step on one item (or a list of them); refs give the earlier steps' items."""
        items = item if isinstance(item, list) else [item]
        as_items = {name: [{"json": one} for one in (value if isinstance(value, list) else [value])]
                    for name, value in dict({"Intake Settings": self.settings}, **(refs or {})).items()}
        return run_code_steps([{"code": self.nodes[node]["parameters"]["jsCode"],
                                "input": [{"json": one} for one in items], "refs": as_items}])[0]

    def out(self, node: str, item: dict, refs: dict | None = None) -> list[dict]:
        result = self.run(node, item, refs)
        assert result["ok"], result
        return [one["json"] for one in result["output"]]

    def gmail_call(self, node: str, item: dict, refs: dict | None = None) -> tuple[str, dict]:
        """The address and the body one Gmail step really sends, worked out from its two expressions."""
        parameters = self.nodes[node]["parameters"]
        address, body = (parameters[key].removeprefix("={{").removesuffix("}}") if parameters[key].startswith("=")
                         else json.dumps(parameters[key]) for key in ("url", "jsonBody"))
        code = f"return [{{ json: (($json) => ({{ url: {address}, body: JSON.parse({body}) }}))($input.first().json) }}];"
        result = run_code_steps([{"code": code, "input": [{"json": item}],
                                  "refs": {name: [{"json": value}] for name, value in (refs or {}).items()}}])[0]
        assert result["ok"], result
        return result["output"][0]["json"]["url"], result["output"][0]["json"]["body"]

    def links(self, name: str) -> list[list[str]]:
        return [[link["node"] for link in links] for links in self.workflow["connections"].get(name, {}).get("main", [])]

    def plan(self, bill_date: str = "2026-12-15", path: str | None = None) -> dict:
        refs = {"Decide Whether To Store": {"gmail_message_id": MAIL, self.month_key: bill_date}}
        if path is not None:
            refs["Intake Settings"] = dict(self.settings, year_folder_path=path)
        return self.out("Plan Year Folder", {}, refs)[0]

    def pick(self, files: list[dict], plan: dict | None = None, opened: dict | None = None, search: dict | None = None) -> dict:
        opened = opened or answer({"id": PARENT, "mimeType": FOLDER, "trashed": False})
        return self.run("Pick Year Folder", search or answer({"files": files}),
                        {"Plan Year Folder": plan or self.plan(), "Open Parent Folder": opened})


INTAKES = (
    Intake(simba, "simba_invoice_intake.workflow.json", "SIMBA-INV", "waiting_label_name", "issue_date",
           "Daily Mailbox Check", "simba_invoice_intake.md"),
    Intake(tc, "town_council_notice_intake.workflow.json", "TC-NOTICE", "waiting_label", "month",
           "Every Morning", "town_council_notice_intake.md"),
)


def answer(body: dict, status: int = 200) -> dict:
    return {"statusCode": status, "body": body, "headers": {}}


def folder(folder_id: str, name: str, parent: str, can_add: bool = True, **extra) -> dict:
    return dict({"id": folder_id, "name": name, "mimeType": FOLDER, "parents": [parent], "trashed": False,
                 "capabilities": {"canAddChildren": can_add}}, **extra)


def ops_answer(system: str, alert: dict) -> dict:
    code = next(n for n in OPS["nodes"] if n["name"] == "Validate Alert Request")["parameters"]["jsCode"]
    result = run_code_steps([{"code": code, "input": [{"json": dict(alert, system=system)}], "refs": {}}])[0]
    assert result["ok"], result
    return result["output"][0]["json"]


def email_parts(system: str, alert: dict) -> tuple[list[tuple[str, str]], list[str], str]:
    """What a person sees: the What / Detail rows, the Next box and the plain text part.

    The alert goes through every step of XB Ops Alert Email that shapes it.
    """
    (out,) = senders.run([{"fn": "ops", "request": dict(alert, system=system)}])
    raw = out["out"]["raw"]
    message = email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)
    page = joined(message.get_body(("html",)).get_content())
    return (re.findall(r'<tr valign="top"[^>]*><td[^>]*>(.*?)</td><td[^>]*>(.*?)</td></tr>', page),
            re.findall(r"<strong>Next:</strong> (.*?)</div>", page),
            message.get_body(("plain",)).get_content())


class WhichFolderTests(unittest.TestCase):
    def test_the_bills_own_year_gives_the_folder_names_and_one_search(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                plan = intake.plan("2026-12-15")
                self.assertEqual(("2026", "2026-12", ["2026", "Bills"], PARENT),
                                 (plan["year"], plan["month"], plan["names"], plan["parent_id"]))
                self.assertEqual("mimeType = 'application/vnd.google-apps.folder' and trashed = false and "
                                 "(('FOLDER_PARENT' in parents and name = '2026') or name = 'Bills')", plan["query"])
                self.assertEqual(["Accounts 2027"], intake.plan("2027-01-03", "Accounts {YYYY}")["names"])
                self.assertEqual(["FY2027", "2027 Bills"],
                                 intake.plan("2027-01-03", "FY{YYYY}/{YYYY} Bills")["names"])
                self.assertEqual(["2027 Bills 2027"], intake.plan("2027-01-03", "{YYYY} Bills {YYYY}")["names"])

    def test_a_december_bill_that_arrives_in_january_belongs_to_december(self) -> None:
        # Real classifiers on real-looking emails: only the date in the bill counts, not the day it arrives.
        january_ms = "1799197200000"  # 6 Jan 2027, SGT
        bill = simba.direct(issued="31-Dec-2026")
        notice = tc.direct(month="Dec 2026")
        for intake, msg in zip(INTAKES, (bill, notice)):
            with self.subTest(intake.system):
                msg["internalDate"] = january_ms
                decision = intake.module.decision_for(msg)
                self.assertEqual("FILE", decision["route"])
                plan = intake.out("Plan Year Folder", {}, {"Decide Whether To Store": decision})[0]
                self.assertEqual("2026", plan["year"])

    def test_a_bill_without_a_month_never_gets_a_guessed_folder(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                for value in (None, "", "Dec 2026", "2026-13"):
                    result = intake.run("Plan Year Folder", {}, {"Decide Whether To Store": {
                        "gmail_message_id": MAIL, intake.month_key: value}})
                    self.assertFalse(result["ok"], value)
                    self.assertIn("no clear month", result["error"])

    def test_folder_settings_are_checked_before_anything_else(self) -> None:
        bad_paths = ("Bills", "", "/{YYYY}", "{YYYY}/", "{YYYY}//Bills", " {YYYY}", "{YYYY}/ Bills", "{YYYY}'s bills",
                     '{YYYY}/"Bills"', "{YYYY}\\Bills", "{YY}", "{YYYY}/{MM}", "a/b/c/d/{YYYY}", "{YYYY}" + "x" * 120)
        for intake in INTAKES:
            with self.subTest(intake.system):
                emails = intake.module.direct()
                for path in bad_paths:
                    result = intake.module.classify(emails, dict(intake.settings, year_folder_path=path))
                    self.assertFalse(result["ok"], path)
                    self.assertIn("year_folder_path", result["error"])
                for path in ("{YYYY}", "{YYYY}/Bills", "Accounts/{YYYY}/03 Bills & Co (all)", "Year {YYYY}"):
                    self.assertTrue(intake.module.classify(emails, dict(intake.settings, year_folder_path=path))["ok"], path)
                for value in ("short", "abc' or '1'='1", "folder id with spaces"):
                    result = intake.module.classify(emails, dict(intake.settings, bills_parent_folder_id=value))
                    self.assertFalse(result["ok"], value)
                    self.assertIn("bills_parent_folder_id", result["error"])


class PickTests(unittest.TestCase):
    YEAR = folder("Y2026", "2026", PARENT)
    BILLS = folder("B2026", "Bills", "Y2026")

    def test_the_folder_is_found_by_walking_down_from_the_parent(self) -> None:
        elsewhere = [folder("Y2027", "2027", PARENT), folder("B2027", "Bills", "Y2027"), folder("BX", "Bills", "OTHER"),
                     folder("YX", "2026", "OTHER"), folder("GONE", "Bills", "Y2026", trashed=True)]
        for intake in INTAKES:
            with self.subTest(intake.system):
                result = intake.pick(elsewhere + [self.BILLS, self.YEAR])
                self.assertEqual({"folder_ready": True, "folder_id": "B2026", "year": "2026"}, result["output"][0]["json"])

    def test_what_makes_a_bill_wait(self) -> None:
        cases = {
            "no year folder": ([self.BILLS], None, "FOLDER_MISSING", "2026"),
            "name in another case": ([self.YEAR, folder("B", "bills", "Y2026")], None, "FOLDER_MISSING", "2026/Bills"),
            "two year folders": ([self.YEAR, folder("Y2", "2026", PARENT), self.BILLS], None, "FOLDER_TWICE", "2026"),
            "two folders inside": ([self.YEAR, self.BILLS, folder("B2", "Bills", "Y2026")], None, "FOLDER_TWICE", "2026/Bills"),
            "may not add files": ([self.YEAR, folder("B", "Bills", "Y2026", can_add=False)], None, "FOLDER_READ_ONLY", "2026/Bills"),
            "only a file has the name": ([self.YEAR, dict(folder("F", "Bills", "Y2026"), mimeType="application/pdf")],
                                         None, "FOLDER_MISSING", "2026/Bills"),
            "another folder opened": ([self.YEAR, self.BILLS], answer({"id": "OTHER", "mimeType": FOLDER, "trashed": False}),
                                      "PARENT_NOT_OPEN", ""),
            "parent not shared": ([], answer({"error": {"code": 404}}, 404), "PARENT_NOT_OPEN", ""),
            "parent refused": ([], answer({"error": {"code": 403, "errors": [{"reason": "forbidden"}]}}, 403), "PARENT_NOT_OPEN", ""),
            "parent in the bin": ([self.YEAR, self.BILLS], answer({"id": PARENT, "mimeType": FOLDER, "trashed": True}), "PARENT_NOT_OPEN", ""),
            "parent is a file": ([], answer({"id": PARENT, "mimeType": "application/pdf", "trashed": False}), "PARENT_NOT_OPEN", ""),
        }
        for intake in INTAKES:
            with self.subTest(intake.system):
                for label, (files, opened, problem, place) in cases.items():
                    result = intake.pick(files, opened=opened)
                    self.assertTrue(result["ok"], (label, result))
                    self.assertEqual({"folder_ready": False, "problem": problem, "place": place, "year": "2026"},
                                     result["output"][0]["json"], label)

    def test_a_google_fault_stops_the_run_and_is_never_called_a_missing_folder(self) -> None:
        good = answer({"files": [self.YEAR, self.BILLS]})
        busy = answer({"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}, 403)
        cases = [(opened, good) for opened in (answer({}, 401), answer({}, 500), busy, {"error": "ECONNRESET"})]
        cases += [(None, search) for search in (answer({}, 403), answer({}, 500), {"error": "ECONNRESET"},
                                                answer({"files": [], "incompleteSearch": True}),
                                                answer({"files": [], "nextPageToken": "NEXT"}))]
        for intake in INTAKES:
            with self.subTest(intake.system):
                for opened, search in cases:
                    result = intake.pick([], opened=opened, search=search)
                    self.assertFalse(result["ok"], (opened, search))
                    self.assertIn("Nothing was stored", result["error"])
                    if intake.system == "TC-NOTICE":
                        self.assertIn("TC_DRIVE_SEARCH_FAILED:", result["error"])


class WaitingTests(unittest.TestCase):
    LABEL_ID = "Label_77"

    def labels(self, intake: Intake) -> dict:
        return {"labels": [{"id": "INBOX", "name": "INBOX", "type": "system"},
                           {"id": self.LABEL_ID, "name": intake.waiting_label.upper(), "type": "user"}]}

    def alert(self, intake: Intake, problem: str, place: str, mail: str = MAIL, gmail: dict | None = None,
              plan: dict | None = None) -> dict:
        return intake.run("Build Waiting Alert", gmail or {"id": mail, "labelIds": ["INBOX", self.LABEL_ID]}, {
            "Plan Year Folder": dict(plan or intake.plan(), gmail_message_id=mail), "Read Labels For Waiting Bill": self.labels(intake),
            "Pick Year Folder": {"folder_ready": False, "problem": problem, "place": place, "year": "2026"}})

    def test_the_alert_says_what_to_do_and_the_shared_sender_accepts_it(self) -> None:
        # Whichever level is missing first, the alert names the whole path, so every missing folder is made in one go.
        whole = "Next: Make every folder of this path that is not there yet, inside the parent folder, with exactly these names: 2026/Bills"
        cases = {("FOLDER_MISSING", "2026"): whole, ("FOLDER_MISSING", "2026/Bills"): whole,
                 ("FOLDER_TWICE", "2026"): "Next: Keep one folder and rename the other",
                 ("FOLDER_READ_ONLY", "2026/Bills"): "Editor access to this folder in the parent folder: 2026/Bills",
                 ("PARENT_NOT_OPEN", ""): "Next: Share the parent folder"}
        for intake in INTAKES:
            with self.subTest(intake.system):
                for (problem, place), words in cases.items():
                    result = self.alert(intake, problem, place)
                    self.assertTrue(result["ok"], result)
                    alert = result["output"][0]["json"]["alert"]
                    self.assertEqual(("WARN", "year_folder_2026_" + problem.lower()), (alert["severity"], alert["key"]))
                    text = "\n".join(alert["lines"])
                    for phrase in (words, "Nothing was stored", "...5f6", intake.waiting_label, intake.runbook):
                        self.assertIn(phrase, text)
                    self.assertNotIn(MAIL, text)
                    self.assertNotIn(PARENT, text)
                    self.assertIs(True, ops_answer(intake.system, alert)["valid"], ops_answer(intake.system, alert))

    def test_the_folder_name_stands_alone_in_the_email(self) -> None:
        # It is copied by hand into Drive. "2027 Example Bill month 2027-01." makes a folder with the wrong name.
        for intake in INTAKES:
            for path, name in (("{YYYY} Example", "2027 Example"), ("{YYYY}", "2027"), ("{YYYY}/Example Unit", "2027/Example Unit")):
                plan = intake.plan("2027-01-15", path)
                for problem in ("FOLDER_MISSING", "FOLDER_TWICE", "FOLDER_READ_ONLY"):
                    with self.subTest(intake.system, name=name, problem=problem):
                        rows, (todo,), text = email_parts(
                            intake.system, self.alert(intake, problem, name, plan=plan)["output"][0]["json"]["alert"])
                        self.assertTrue(todo.endswith(": " + name), todo)
                        self.assertEqual(["Details"], [what for what, _ in rows])
                        self.assertTrue(rows[0][1].startswith("Bill month 2027-01. "), rows[0][1])
                        self.assertIn(": " + name + "\n\nBill month 2027-01. ", text.replace("\r\n", "\n"))

    def test_the_email_asks_for_one_thing_only(self) -> None:
        # Without a "Next:" line of its own, the shared sender adds "Forward this email to Claude" beside what to do.
        wanted = {"FOLDER_MISSING": "Make every folder", "FOLDER_TWICE": "Keep one folder and rename the other",
                  "FOLDER_READ_ONLY": "Give the Google account", "PARENT_NOT_OPEN": "Share the parent folder"}
        for intake in INTAKES:
            for problem, start in wanted.items():
                with self.subTest(intake.system, problem=problem):
                    rows, (todo,), text = email_parts(
                        intake.system, self.alert(intake, problem, "2026")["output"][0]["json"]["alert"])
                    self.assertTrue(todo.startswith(start), todo)
                    self.assertEqual(1, text.count("Next: " + start), text)
                    seen = " ".join([todo, text] + [cell for row in rows for cell in row])
                    self.assertNotIn("Forward this email to Claude", seen)
                    self.assertNotIn("What to do", seen)

    def test_bills_waiting_for_one_folder_share_one_alert_key(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                keys = {self.alert(intake, "FOLDER_MISSING", "2026", mail)["output"][0]["json"]["alert"]["key"]
                        for mail in (MAIL, "18f0a1b2c3d4e777")}
                self.assertEqual(1, len(keys))

    def test_a_bill_that_could_not_be_marked_as_waiting_stops_the_run(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                for gmail in ({"id": MAIL, "labelIds": ["INBOX"]}, {"id": "other", "labelIds": [self.LABEL_ID]}, {"error": "403"}):
                    result = self.alert(intake, "FOLDER_MISSING", "2026", gmail=gmail)
                    self.assertFalse(result["ok"], gmail)
                    self.assertIn("could not be labelled as waiting", result["error"])
                refs = {"Plan Year Folder": intake.plan()}
                self.assertEqual([{"gmail_message_id": MAIL, "still_waiting": True}],
                                 intake.out("Check Waiting Alert Sent", {"ok": True, "outcome": "folded"}, refs))
                for lost in ({"ok": False, "outcome": "refused"}, {"error": "not found"}, {}):
                    result = intake.run("Check Waiting Alert Sent", lost, refs)
                    self.assertFalse(result["ok"], lost)
                    self.assertIn("alert about it was not sent", result["error"])

    def test_the_waiting_label_goes_on_and_comes_off_the_right_email(self) -> None:
        # Two labels of the same name: Gmail's own one is never used.
        for intake in INTAKES:
            with self.subTest(intake.system):
                labels = self.labels(intake)
                labels["labels"].insert(0, {"id": "SYSTEM_1", "name": intake.waiting_label, "type": "system"})
                url, body = intake.gmail_call("Put On Waiting Label", labels, {"Plan Year Folder": intake.plan()})
                self.assertEqual((f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{MAIL}/modify",
                                  {"addLabelIds": [self.LABEL_ID]}), (url, body))
                url, body = intake.gmail_call("Take Off Waiting Label", {"id": "bb2", "label_id": self.LABEL_ID})
                self.assertEqual(("https://gmail.googleapis.com/gmail/v1/users/me/messages/bb2/modify",
                                  {"removeLabelIds": [self.LABEL_ID]}), (url, body))

    def test_the_waiting_label_is_made_with_the_name_of_the_settings(self) -> None:
        # Another name here, and the email is labelled with a label the daily look never searches for.
        for intake in INTAKES:
            for name in (intake.waiting_label, "Automation/Another waiting name"):
                with self.subTest(intake.system, name=name):
                    (plan,) = intake.out("Plan Year Folder", {}, {
                        "Intake Settings": dict(intake.settings, **{intake.waiting_key: name}),
                        "Decide Whether To Store": {"gmail_message_id": MAIL, intake.month_key: "2026-12-15"}})
                    url, body = intake.gmail_call("Make Waiting Label", {}, {"Plan Year Folder": plan})
                    self.assertEqual("https://gmail.googleapis.com/gmail/v1/users/me/labels", url)
                    self.assertEqual(name, body["name"])

    def test_gmails_own_label_of_the_same_name_never_counts_as_the_waiting_label(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                labels = self.labels(intake)
                labels["labels"].insert(0, {"id": "SYSTEM_1", "name": intake.waiting_label, "type": "system"})
                refs = {"Plan Year Folder": intake.plan(), "Read Labels For Waiting Bill": labels,
                        "Pick Year Folder": {"folder_ready": False, "problem": "FOLDER_MISSING", "place": "2026", "year": "2026"}}
                self.assertTrue(intake.run("Build Waiting Alert", {"id": MAIL, "labelIds": ["INBOX", self.LABEL_ID]}, refs)["ok"])
                wrong = intake.run("Build Waiting Alert", {"id": MAIL, "labelIds": ["INBOX", "SYSTEM_1"]}, refs)
                self.assertFalse(wrong["ok"], wrong)
                self.assertIn("could not be labelled as waiting", wrong["error"])

    def test_a_waiting_label_that_exists_already_is_no_fault(self) -> None:
        # Gmail answers 409 for a label that exists. The step passes any answer on, and the next one reads the list.
        for intake in INTAKES:
            with self.subTest(intake.system):
                make = intake.nodes["Make Waiting Label"]
                self.assertIs(True, make["parameters"]["options"]["response"]["response"]["neverError"])
                self.assertEqual("continueRegularOutput", make["onError"])
                self.assertEqual([["Read Labels For Waiting Bill"]], intake.links("Make Waiting Label"))

    def test_the_daily_look_finds_the_label_or_ends_quietly(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                gmails_own = {"labels": [{"id": "SYSTEM_1", "name": intake.waiting_label, "type": "system"}]}
                self.assertEqual([], intake.out("Find Waiting Label", gmails_own))
                self.assertEqual([{"label_id": self.LABEL_ID}], intake.out("Find Waiting Label", self.labels(intake)))
                self.assertEqual([], intake.out("Find Waiting Label", {"labels": []}))
                for bad in ({"error": "401"}, {}):
                    self.assertFalse(intake.run("Find Waiting Label", bad)["ok"])

    def test_only_emails_that_no_longer_wait_lose_the_label(self) -> None:
        unfinished = {"SIMBA-INV": ("label_failed", "archive_failed"), "TC-NOTICE": ("label_problem",)}
        for intake in INTAKES:
            with self.subTest(intake.system):
                # Still waiting, stopped, or without its labels: the label stays, so the next morning looks again.
                keep = ("still_waiting", "stopped") + unfinished[intake.system]
                handled = [{"gmail_message_id": "AA1", "still_waiting": True}, {"gmail_message_id": "bb2", "trial_problem": True},
                           {"route": "FILE", "store": False}]  # cc3's own result never came back.
                handled += [{"gmail_message_id": "DD%d" % number, flag: True} for number, flag in enumerate(keep)]
                refs = {"Find Waiting Label": {"label_id": self.LABEL_ID},
                        "List Waiting Emails": [{"id": one} for one in ("aa1", "bb2", "cc3", "dd0", "dd1", "dd2", "dd3")[:3 + len(keep)]]}
                # The daily look: no email id on Intake Settings.
                self.assertEqual([{"id": "bb2", "label_id": self.LABEL_ID}],
                                 intake.out("Find Emails No Longer Waiting", handled, refs))
                # A new email: the daily look's steps did not run, and nothing is taken off.
                self.assertEqual([], intake.out("Find Emails No Longer Waiting", handled,
                                                {"Intake Settings": dict(intake.settings, id=MAIL)}))


class NoPlanTests(unittest.TestCase):
    def test_a_folder_lookup_without_a_plan_stops_the_email(self) -> None:
        # "Plan Year Folder" could not run: the lookup must not say that the parent folder is closed.
        for intake in INTAKES:
            with self.subTest(intake.system):
                result = intake.pick([], plan={"store": True})
                self.assertFalse(result["ok"])
                self.assertIn("not planned", result["error"])


class DuplicateTests(unittest.TestCase):
    def test_the_duplicate_check_never_looks_at_folders(self) -> None:
        # So a bill filed before this change (in the old folder), or filed in another year's folder, still counts.
        for intake in INTAKES:
            with self.subTest(intake.system):
                node = intake.nodes["Look For Existing Copy In Drive"]["parameters"]
                values = {item["name"]: item["value"] for item in node["queryParameters"]["parameters"]}
                self.assertIn("properties has", values["q"])
                self.assertNotIn("in parents", values["q"])
                self.assertEqual("user", values["corpora"])
                self.assertNotIn("parents", intake.nodes["Decide Whether To Store"]["parameters"]["jsCode"])

    def test_a_stored_copy_counts_only_when_google_confirms_its_fingerprint(self) -> None:
        # The copy of a run that stopped before its check: the next run decides by Google's own checksum.
        for intake in INTAKES:
            with self.subTest(intake.system):
                fields = {item["name"]: item["value"] for item in
                          intake.nodes["Look For Existing Copy In Drive"]["parameters"]["queryParameters"]["parameters"]}["fields"]
                self.assertIn(",sha256Checksum)", fields)
        bill = simba.decision_for(simba.direct())
        notice = tc.direct(month="Dec 2026")
        key = tc.pipeline(notice)["json"]["upload"]["properties"]["tcNoticeKey"]
        for checksum, stored_again in (("A" * 64, False), ("b" * 64, True), ("", True)):
            with self.subTest(checksum=checksum[:3]):
                result = simba.run_one("Decide Whether To Store", [simba.drive_search([simba.existing("FILED", checksum=checksum)])],
                                       {"Read And Classify Invoice Email": {"json": bill}})
                self.assertIs(stored_again, result["output"][0]["json"]["store"])
                again = tc.pipeline(notice, files=[tc.existing(key, month="2026-12", checksum=checksum)])
                self.assertIs(stored_again, again.get("store", True))
                if stored_again:
                    self.assertNotIn("(2)", again["json"]["upload"]["name"])
        # A review note is a text file without a fingerprint: it always counts.
        note = simba.existing("REVIEW", checksum=None)
        del note["properties"]["simbaSha256"]
        review = simba.decision_for(simba.direct(to="other@example.com"))
        result = simba.run_one("Decide Whether To Store", [simba.drive_search([note])], {"Read And Classify Invoice Email": {"json": review}})
        self.assertIs(False, result["output"][0]["json"]["store"])

    def test_a_bill_already_in_the_old_folder_is_not_filed_again(self) -> None:
        old = dict(simba.existing("FILED", gmail_id=MAIL), parents=["OLD_FOLDER"])
        decision = simba.decision_for(simba.direct(issued="31-Dec-2026"))
        result = simba.run_one("Decide Whether To Store", [simba.drive_search([old])],
                               {"Read And Classify Invoice Email": {"json": decision}})
        self.assertEqual((False, "ALREADY_FILED"),
                         (result["output"][0]["json"]["store"], result["output"][0]["json"]["skip_reason"]))
        notice = tc.direct(month="Dec 2026")
        key = tc.pipeline(notice)["json"]["upload"]["properties"]["tcNoticeKey"]
        self.assertTrue(key.startswith("2026-12-"))
        again = tc.pipeline(notice, files=[dict(tc.existing(key, month="2026-12"), parents=["OLD_FOLDER"])])
        self.assertEqual({"route": "FILE", "store": False, "skip_reason": "ALREADY_FILED"}, again)


class WiringTests(unittest.TestCase):
    def test_the_folder_is_looked_up_after_the_duplicate_check_and_before_any_upload(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                down = intake.module.downstream
                self.assertIn("Plan Year Folder", down(intake.workflow, "Needs Storing", 0))
                self.assertNotIn("Plan Year Folder", down(intake.workflow, "Needs Storing", 1))
                chain = ("Plan Year Folder", "Open Parent Folder", "Look For Year Folder", "Pick Year Folder", "Year Folder Ready")
                for step, following in zip(chain, chain[1:]):
                    self.assertEqual([following], intake.links(step)[0])
                self.assertIn("Start Drive Upload", down(intake.workflow, "Year Folder Ready", 0))
                fields = {i["name"]: i["value"] for i in
                          intake.nodes["Look For Year Folder"]["parameters"]["queryParameters"]["parameters"]}
                self.assertEqual("nextPageToken,incompleteSearch,files(id,name,mimeType,parents,trashed,capabilities(canAddChildren))",
                                 fields["fields"])

    def test_a_waiting_bill_is_stored_nowhere_and_stays_in_the_inbox(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                waiting = intake.module.downstream(intake.workflow, "Year Folder Ready", 1)
                lane = {"Make Waiting Label", "Read Labels For Waiting Bill", "Put On Waiting Label", "Build Waiting Alert",
                        "Send Waiting Alert", "Check Waiting Alert Sent", LOOP}
                self.assertEqual(lane | {STOPPED}, waiting)
                put = intake.nodes["Put On Waiting Label"]["parameters"]["jsonBody"]
                self.assertIn("addLabelIds", put)
                self.assertNotIn("removeLabelIds", put)
                send = intake.nodes["Send Waiting Alert"]["parameters"]
                self.assertEqual({"system": intake.system, "severity": "={{ $json.alert.severity }}", "key": "={{ $json.alert.key }}",
                                  "short": "={{ $json.alert.short }}", "lines": "={{ $json.alert.lines }}"},
                                 send["workflowInputs"]["value"])
                self.assertIs(True, send["options"]["waitForSubWorkflow"])

    def test_every_morning_the_waiting_emails_take_the_same_road_as_a_new_one(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                rule = intake.nodes[intake.daily]["parameters"]["rule"]["interval"]
                self.assertEqual(("days", 1, 8), (rule[0]["field"], rule[0]["daysInterval"], rule[0]["triggerAtHour"]))
                reached = intake.module.downstream(intake.workflow, intake.daily)
                self.assertIn("New Email Or Daily Look", reached)
                gate = intake.nodes["New Email Or Daily Look"]["parameters"]["conditions"]["conditions"][0]
                self.assertEqual("={{ typeof $json.id === 'string' }}", gate["leftValue"])
                self.assertEqual([["Oldest Email First"], ["List Labels For Daily Look"]], intake.links("New Email Or Daily Look"))
                # Town Council's goes on after an error, so a label without an id never reaches the search: Gmail would
                # leave the filter out and list the whole mailbox. In SIMBA's such an error stops the run.
                found = ("Find Waiting Label", "List Waiting Emails")
                if intake.system == "TC-NOTICE":
                    self.assertEqual([["List Waiting Emails"], ["Waiting Emails Not Listed"]], intake.links("Waiting Label Found"))
                    self.assertEqual("={{ typeof $json.label_id === 'string' }}",
                                     intake.nodes["Waiting Label Found"]["parameters"]["conditions"]["conditions"][0]["leftValue"])
                    found = ("Find Waiting Label", "Waiting Label Found")
                else:
                    self.assertNotIn("onError", intake.nodes["Find Waiting Label"])
                for step, following in (("List Labels For Daily Look", "Find Waiting Label"), found,
                                        ("List Waiting Emails", "Oldest Email First"), ("Oldest Email First", LOOP)):
                    self.assertEqual([following], intake.links(step)[0])
                listing = intake.nodes["List Waiting Emails"]["parameters"]
                self.assertEqual({"labelIds": "={{ [$json.label_id] }}"}, listing["filters"])
                self.assertEqual((False, 100), (listing["returnAll"], listing["limit"]))
                # The daily time is Singapore time.
                self.assertEqual("Asia/Singapore", intake.workflow["settings"]["timezone"])

    def test_every_step_that_handles_one_email_lets_the_next_one_go_on(self) -> None:
        # No step between "take the next email" and "back to the loop" may end the run: an error goes to a step that
        # deals with it, and Note Stopped Email is the one that only notes it.
        for intake in INTAKES:
            lane, queue = set(), list(intake.links(LOOP)[1])
            while queue:
                step = queue.pop()
                if step in lane or step == LOOP:
                    continue
                lane.add(step)
                queue += [target for links in intake.links(step) for target in links]
            self.assertGreater(len(lane), 40)
            self.assertFalse(lane & {"Build Failure Alert", "End Run As Failed", "Report Failures"}, intake.system)
            for step in sorted(lane):
                kind = intake.nodes[step]["type"].split(".")[-1]
                if kind in ("if", "noOp", "set") or step.startswith("Note "):
                    continue
                with self.subTest(intake.system, step=step):
                    self.assertIn(intake.nodes[step].get("onError"), ("continueErrorOutput", "continueRegularOutput"))
                    if intake.nodes[step]["onError"] == "continueErrorOutput":
                        self.assertEqual(2, len(intake.links(step)))
                        self.assertTrue(intake.links(step)[1])
            self.assertEqual([[LOOP]], intake.links(STOPPED))

    def test_the_way_back_to_the_loop_never_makes_a_step_read_an_error_output(self) -> None:
        # n8n reads the output of an earlier step that is wired nearest to the asking step. Errors now lead back to the
        # loop too, so every such read must still land on the normal output.
        for intake in INTAKES:
            for node in intake.workflow["nodes"]:
                if node["type"] == "n8n-nodes-base.stickyNote":
                    continue
                for text in texts_in(node["parameters"]):
                    for match in EARLIER_STEP.finditer(text):
                        self.assertEqual(0, nearest_output(intake.workflow, node["name"], match[2]), (intake.system, node["name"], match[2]))

    def test_the_waiting_label_comes_off_before_the_end_of_run_report(self) -> None:
        # n8n runs the higher step first; the report may fail the run, and the labels must be done by then.
        for intake in INTAKES:
            with self.subTest(intake.system):
                targets = intake.links(LOOP)[0]
                self.assertIn("Find Emails No Longer Waiting", targets)
                heights = {name: intake.nodes[name]["position"][1] for name in targets}
                self.assertEqual("Find Emails No Longer Waiting", min(heights, key=heights.get))
                self.assertEqual(["Take Off Waiting Label"], intake.links("Find Emails No Longer Waiting")[0])
                # A label that stays on is only noted: the report reads that this step ran, and names it.
                self.assertEqual("continueErrorOutput", intake.nodes["Take Off Waiting Label"]["onError"])
                self.assertEqual([[], ["Waiting Label Stayed On"]], intake.links("Take Off Waiting Label"))
                self.assertEqual([], intake.links("Waiting Label Stayed On"))
                self.assertEqual("={{ JSON.stringify({ removeLabelIds: [$json.label_id] }) }}",
                                 intake.nodes["Take Off Waiting Label"]["parameters"]["jsonBody"])


class RunbookTests(unittest.TestCase):
    def test_the_runbook_explains_the_year_folders(self) -> None:
        for intake in INTAKES:
            with self.subTest(intake.system):
                text = (ROOT / "docs" / intake.runbook).read_text(encoding="utf-8")
                section = re.search(r"^## Year folders$(.*?)(?=^## |\Z)", text, re.M | re.S)
                self.assertIsNotNone(section)
                for phrase in ("bills_parent_folder_id", "year_folder_path", "`{YYYY}/Bills`", "Editor", intake.waiting_label,
                               "Every January", "year_folder_", "never from the day the email arrives", "Put back"):
                    self.assertIn(phrase, section.group(1), phrase)
                self.assertNotIn("REPLACE_WITH_INVOICE_FOLDER_ID", text)
                self.assertNotIn("REPLACE_WITH_TC_FOLDER_ID", text)


if __name__ == "__main__":
    unittest.main()
