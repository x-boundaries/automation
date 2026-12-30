"""#244 rows 9 and 77: the daily run files each bill in the Google Drive folder of the bill's own year.

As on the server PC, the bills up to 2026 lie in the parent folder itself and every later year has a folder in it,
which a person makes. The program never makes one: a bill whose folder is not ready waits, and the owner is told once.
n8n, Google and the clock are the fakes of `fixtures.synthetic_n8n`. Synthetic data only.
"""

from __future__ import annotations

import importlib.util
import json
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from energygrid_bill_downloader import native_bridge as bridge
from energygrid_bill_downloader import native_daily as daily
from energygrid_bill_downloader.native_bridge import NativeRefusal
from energygrid_bill_downloader.state import StateV4Store, switch_hold_recovery_v5

from fixtures.synthetic_n8n import EB, FLAT, READER, TN
from test_native_bridge import other_bytes, pdf, run_cli
from test_native_daily import MONITOR, DailyBase

TEMPLATE = Path(__file__).resolve().parents[1] / "runtime" / "scheduler" / "egdaily.ps1.template"
EB_DEC, TN_DEC = ("EB Invoice 0012.pdf", "2026-12-01"), ("TN Invoice 0012.pdf", "2026-12-31")
EB_JAN, TN_JAN, TN_FEB = (("EB Invoice 0013.pdf", "2027-01-01"), ("TN Invoice 0013.pdf", "2027-01-31"),
                          ("TN Invoice 0014.pdf", "2027-02-28"))


def name_of(stream: str, bill: tuple[str, str]) -> str:
    month = datetime.fromisoformat(bill[1]).strftime("%b %Y").upper()
    return f"{month} - EnergyGrid - {'EB Bill' if stream == EB else 'Tenant Bill'} - {bill[0]}"


def bytes_of(stream: str, bill: tuple[str, str]) -> bytes:
    return pdf(f"{stream} {bill[0]}")


class YearBase(DailyBase):
    def setUp(self) -> None:
        super().setUp()
        self.clock = int(datetime(2027, 1, 24, 11, 30).timestamp() * 1000)

    def day(self, eb: tuple[str, str], tn: tuple[str, str]) -> dict:
        """One daily run while the portals show these as their latest bills."""
        return self.run_daily(self.adapters({EB: [eb], TN: [tn]}))

    def told(self) -> list[str]:
        """The status line of every needs-attention email so far."""
        return [line.removeprefix("Status: ") for mail in self.n8n.failures() for line in mail["body"].splitlines()
                if line.startswith("Status: ")]

    def filed(self) -> list[str]:
        return [mail["subject"].split(" processed - ", 1)[1] for mail in self.n8n.successes()]

    def on_pc(self) -> list[str]:
        """Every file and folder below the synced parent folder."""
        return sorted(path.relative_to(self.sync_dir).as_posix() for path in self.sync_dir.rglob("*"))

    def outcomes(self, result: dict, step: str) -> list[str]:
        return [row["outcome"] for row in self.run_json(result, "daily.json")["steps"] if row["step"] == step]


class FiledByYearTests(YearBase):
    def test_a_bill_of_2026_and_one_of_2027_in_one_run_each_go_to_their_own_place(self) -> None:
        folder = self.n8n.make_folder("2027")
        result = self.day(EB_JAN, TN_DEC)
        self.assertEqual((daily.SUBMIT, "DRAINED"), (result["monitor_report"], result["status_outcome"]))
        self.assertEqual([name_of(TN, TN_DEC)], self.n8n.inside(FLAT))
        self.assertEqual([name_of(EB, EB_JAN)], self.n8n.inside(folder))
        self.assertEqual(["2027", "2027/" + name_of(EB, EB_JAN), name_of(TN, TN_DEC)], self.on_pc())
        self.assertEqual({"2027", None}, set(self.n8n.asked))
        self.assertEqual(sorted([name_of(EB, EB_JAN), name_of(TN, TN_DEC)]), sorted(self.filed()))
        self.assertEqual([], self.told())
        self.day(EB_JAN, TN_DEC)
        self.assertEqual((2, 2), (len(self.n8n.cloud), len(self.n8n.sent)), "the next day adds nothing")

    def test_the_year_is_the_one_in_the_file_name_and_not_the_day_the_bill_arrives(self) -> None:
        self.n8n.make_folder("2027")
        self.assertEqual(2027, datetime.fromtimestamp(self.clock / 1000).year)
        self.day(EB_DEC, TN_DEC)
        self.assertEqual(sorted([name_of(EB, EB_DEC), name_of(TN, TN_DEC)]), self.n8n.inside(FLAT))
        self.assertEqual({None}, set(self.n8n.asked))

    def test_only_bills_up_to_the_year_in_the_settings_lie_loose_and_a_later_one_never_does(self) -> None:
        self.assertEqual([None, None, "2027", "2028"],
                         [bridge.folder_year(self.cfg, year) for year in ("2025", "2026", "2027", "2028")])
        old = ("EB Invoice 0001.pdf", "2025-12-31")
        self.day(old, TN_DEC)
        loose = sorted([name_of(EB, old), name_of(TN, TN_DEC)])
        self.assertEqual((loose, {None}), (self.n8n.inside(FLAT), set(self.n8n.asked)))
        self.day(EB_JAN, TN_DEC)
        self.assertEqual((loose, loose), (self.n8n.inside(FLAT), self.on_pc()), "no folder for 2027: it waits")
        self.assertEqual(["DRIVE_YEAR_FOLDER_MISSING_2027"], self.told())

    def test_without_loose_years_a_bill_of_2026_needs_its_folder_too(self) -> None:
        self.cfg = self.make_config(drive=self.drive_settings(bills_in_parent_until_year=None))
        self.day(EB_DEC, TN_DEC)
        self.assertEqual((["DRIVE_YEAR_FOLDER_MISSING_2026"] * 2, []), (self.told(), self.on_pc()))
        folder = self.n8n.make_folder("2026")
        self.day(EB_DEC, TN_DEC)
        self.assertEqual(sorted([name_of(EB, EB_DEC), name_of(TN, TN_DEC)]), self.n8n.inside(folder))

    def test_a_way_down_of_more_than_one_folder(self) -> None:
        self.n8n.year_folder_path = "{YYYY}/Made-up Bills {YYYY}"
        self.cfg = self.make_config(drive=self.drive_settings(year_folder_path=self.n8n.year_folder_path))
        year = self.n8n.make_folder("2027")
        self.day(EB_JAN, TN_JAN)
        self.assertEqual((["DRIVE_YEAR_FOLDER_MISSING_2027"] * 2, ["2027"]), (self.told(), self.on_pc()))
        inner = self.n8n.make_folder("Made-up Bills 2027", year)
        self.day(EB_JAN, TN_JAN)
        self.assertEqual(sorted([name_of(EB, EB_JAN), name_of(TN, TN_JAN)]), self.n8n.inside(inner))

    def test_a_bill_filed_by_hand_in_the_folder_of_its_year_is_adopted(self) -> None:
        folder = self.n8n.make_folder("2027")
        self.n8n.file_by_hand(name_of(EB, EB_JAN), bytes_of(EB, EB_JAN), folder)
        result = self.day(EB_JAN, TN_DEC)
        self.assertEqual(["ADOPTED"], self.outcomes(result, "drive-adopt"))
        self.assertEqual([name_of(EB, EB_JAN)], self.n8n.inside(folder), "no second copy")
        self.assertEqual((2, []), (len(self.filed()), self.told()))

    def test_a_bill_of_2026_filed_by_hand_in_the_parent_folder_is_adopted(self) -> None:
        self.n8n.file_by_hand(name_of(TN, TN_DEC), bytes_of(TN, TN_DEC))
        self.n8n.make_folder("2027")
        result = self.day(EB_JAN, TN_DEC)
        self.assertEqual(["ADOPTED"], self.outcomes(result, "drive-adopt"))
        self.assertEqual([name_of(TN, TN_DEC)], self.n8n.inside(FLAT), "no second copy")


class FolderNotReadyTests(YearBase):
    def test_without_the_folder_nothing_is_made_the_owner_is_told_once_and_the_other_bill_is_filed(self) -> None:
        result = self.day(EB_JAN, TN_DEC)
        self.assertEqual((daily.SUBMIT, "BLOCKED"), (result["monitor_report"], result["status_outcome"]))
        self.assertEqual([name_of(TN, TN_DEC)], self.on_pc())
        self.assertEqual([name_of(TN, TN_DEC)], self.n8n.names())
        self.assertEqual(["PENDING", "VERIFIED"], self.drive_states())
        (mail,) = self.n8n.failures()
        self.assertIn("The EB Bill for 2027 waits: its folder for 2027 is not in Google Drive.", mail["body"])
        self.assertIn("Next: Make the folder for 2027 in Google Drive", mail["body"])
        self.assertNotIn("Uncertain", mail["body"])
        for _ in range(3):
            result = self.day(EB_JAN, TN_DEC)
            self.assertEqual((daily.SUBMIT, "BLOCKED"), (result["monitor_report"], result["status_outcome"]))
        self.assertEqual((2, [name_of(TN, TN_DEC)]), (len(self.n8n.sent), self.on_pc()))

    def test_once_the_folder_is_there_the_bill_is_filed_once(self) -> None:
        self.day(EB_JAN, TN_DEC)
        folder = self.n8n.make_folder("2027")
        for _ in range(2):
            result = self.day(EB_JAN, TN_DEC)
            self.assertEqual("DRAINED", result["status_outcome"])
        self.assertEqual([name_of(EB, EB_JAN)], self.n8n.inside(folder))
        self.assertEqual(1, self.filed().count(name_of(EB, EB_JAN)))
        self.assertEqual(["DRIVE_YEAR_FOLDER_MISSING_2027"], self.told())
        self.assertEqual(2, self.dispatches()[0])

    def test_two_waiting_bills_of_one_kind_are_each_told_once_and_filed_oldest_first(self) -> None:
        self.day(EB_DEC, TN_JAN)
        self.day(EB_DEC, TN_FEB)
        self.day(EB_DEC, TN_FEB)
        self.assertEqual(["DRIVE_YEAR_FOLDER_MISSING_2027"] * 2, self.told())
        folder = self.n8n.make_folder("2027")
        self.day(EB_DEC, TN_FEB)
        self.assertEqual([name_of(EB, EB_DEC), name_of(TN, TN_JAN), name_of(TN, TN_FEB)], self.filed())
        self.assertEqual(2, len(self.n8n.inside(folder)))

    def test_every_cause_has_its_email_and_a_new_cause_is_told_again(self) -> None:
        def twice() -> None:  # the PC shows one folder: two of one name cannot stand side by side there
            self.n8n.make_folder("2027")
            self.n8n.make_folder("2027", on_pc=False)

        def read_only() -> None:
            self.n8n.folders.popitem()
            (folder,) = self.n8n.folders.values()
            folder["may_add"] = False

        def parent_closed() -> None:
            self.n8n.parent_open = False

        expected = []
        for cause, change in (("FOLDER_MISSING", lambda: None), ("FOLDER_TWICE", twice), ("FOLDER_READ_ONLY", read_only),
                              ("PARENT_NOT_OPEN", parent_closed)):
            change()
            expected.append(f"DRIVE_YEAR_{cause}_2027")
            for _ in range(2):
                with self.subTest(cause=cause):
                    result = self.day(EB_JAN, TN_DEC)
                    self.assertEqual(expected, self.told())
                    self.assertEqual("EG_DRIVE_YEAR_" + cause, self.run_json(result, "status.json")["streams"][EB]["support_ref"])
        self.assertEqual(["2027", name_of(TN, TN_DEC)], self.on_pc())
        self.assertEqual("PENDING", self.drive_states()[0])

    def test_a_fault_at_google_is_no_missing_folder(self) -> None:
        self.n8n.verify_up = False
        result = self.day(EB_JAN, TN_JAN)
        self.assertEqual(([], "PENDING"), (self.n8n.sent, result["status_outcome"]))
        self.assertEqual({"UNAVAILABLE"}, set(self.outcomes(result, "drive-verify")))
        self.n8n.verify_up = True
        self.n8n.make_folder("2027")
        self.day(EB_JAN, TN_JAN)
        self.assertEqual((2, []), (len(self.filed()), self.told()))

    def test_a_folder_that_is_not_on_the_pc_yet_is_waited_for_and_never_made_there(self) -> None:
        folder = self.n8n.make_folder("2027", on_pc=False)
        result = self.day(EB_JAN, TN_DEC)
        self.assertEqual("PENDING", result["status_outcome"], "so the monitor tells")
        self.assertIn("RETRY_LATER", self.outcomes(result, "drive-seal"))
        self.assertEqual(([name_of(TN, TN_DEC)], []), (self.on_pc(), self.told()))
        self.n8n.local(folder).mkdir()
        self.assertEqual("DRAINED", self.day(EB_JAN, TN_DEC)["status_outcome"])
        self.assertEqual([name_of(EB, EB_JAN)], self.n8n.inside(folder))

    def test_an_email_that_cannot_be_recorded_leaves_the_bill_to_the_monitor(self) -> None:
        with mock.patch.object(bridge, "year_folder_wait", side_effect=NativeRefusal("EG_MADE_UP")):
            result = self.day(EB_JAN, TN_DEC)
        self.assertEqual(("PENDING", []), (result["status_outcome"], self.told()))

    def test_the_existing_monitor_reporter_takes_a_waiting_bill_as_a_failure_with_its_reason(self) -> None:
        spec = importlib.util.spec_from_file_location("eg_monitor_report", MONITOR)
        reporter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reporter)
        self.fake_clock.local_now = datetime.now  # the reporter compares the folder name with real file times
        result = self.day(EB_JAN, TN_DEC)
        report = reporter.summarise(*reporter.bind_run_dir(Path(result["run_dir"]), self.root / "runs", now=datetime.now()))
        self.assertEqual(("FAILURE", "EG_DRIVE_YEAR_FOLDER_MISSING", "OK"), (
            report["streams"][EB]["result"], report["streams"][EB]["support_ref"], report["streams"][TN]["result"]))


class OpenUploadTests(YearBase):
    def test_an_upload_whose_folder_gets_another_name_is_told_once_and_never_written_again(self) -> None:
        folder = self.n8n.make_folder("2027")
        self.n8n.sha_ready = False
        self.day(EB_JAN, TN_JAN)
        self.assertEqual(["DISPATCHED"] * 2, self.drive_states())
        self.n8n.sha_ready = True
        self.n8n.rename_folder(folder, "2027 old")
        self.day(EB_JAN, TN_JAN)
        other = self.n8n.make_folder("2027")
        for _ in range(2):
            self.day(EB_JAN, TN_JAN)
        self.assertEqual(["DRIVE_UPLOAD_UNKNOWN"] * 2, self.told())
        self.assertEqual(([], [], 2), (self.n8n.inside(other), self.filed(), self.dispatches()[0]))
        self.n8n.rename_folder(other, "2027 empty")
        self.n8n.rename_folder(folder, "2027")
        result = self.day(EB_JAN, TN_JAN)
        self.assertEqual(("DRAINED", 2, 2), (result["status_outcome"], len(self.filed()), self.dispatches()[0]))
        self.assertEqual(2, len(self.n8n.cloud))

    def test_an_open_upload_of_2026_is_confirmed_where_it_was_written(self) -> None:
        """The state file as the version before the year folders leaves it: written in the parent folder, not confirmed."""
        self.n8n.sha_ready = False
        self.day(EB_DEC, TN_DEC)
        self.n8n.sha_ready = True
        self.n8n.make_folder("2027")
        result = self.day(EB_DEC, TN_DEC)
        self.assertEqual(("DRAINED", 2, 2), (result["status_outcome"], self.dispatches()[0], len(self.n8n.cloud)))
        self.assertEqual(2, len(self.n8n.inside(FLAT)))

    def test_a_held_upload_is_released_with_the_list_of_its_own_year_only(self) -> None:
        folder = self.n8n.make_folder("2027")
        self.n8n.make_folder("2028")
        self.acquire(self.adapters({EB: [EB_JAN], TN: []}))
        intent_id = self.next()["intent_id"]
        self.host.seal(intent_id, "2027")
        right = bytes_of(EB, EB_JAN)
        file_id = self.n8n.put(name_of(EB, EB_JAN), other_bytes(right), parents=[folder])
        self.assertEqual("HOLD", self.host.record(intent_id, "2027")["outcome"])
        self.n8n.cloud[file_id]["bytes"] = right
        switch_hold_recovery_v5(self.db, now_ms=self.tick(), history=bridge.switch_history(self.cfg))

        def release(year: str | None) -> dict:
            with StateV4Store(self.db) as state:
                return bridge.hold_release(
                    state, self.cfg, intent_id, {"mode": "LATE_EVIDENCE", "listing_nonce": self.host.listing(year)},
                    reason_code="LATE_EVIDENCE_VERIFIED", operator="ops-synthetic", run_id=bridge.new_run_id(),
                    now_ms=self.tick())

        for year in ("2028", None):
            with self.subTest(year=year):
                self.assert_refused("EG_DRIVE_LISTING_FOLDER_MISMATCH", release, year)
        release("2027")
        self.assertEqual("VERIFIED", self.intent_state(intent_id))


class ListOfTheRightFolderTests(YearBase):
    def test_a_list_of_another_folder_proves_nothing(self) -> None:
        for name in ("2027", "2028"):
            self.n8n.make_folder(name)
        self.acquire(self.adapters({EB: [EB_JAN], TN: [TN_DEC]}))
        january, december = self.step_with_year("2027"), self.step_with_year(None)
        for step, wrong in ((january, "2028"), (january, None), (december, "2027")):
            evidence = {"listing_nonce": self.host.listing(wrong)}
            for command in (bridge.drive_seal, bridge.drive_adopt):
                with self.subTest(bill=step["display_filename"], listed=wrong, command=command.__name__):
                    self.assert_refused("EG_DRIVE_LISTING_FOLDER_MISMATCH", self.call, command, step["intent_id"], evidence)
        self.assertEqual(["2027", "2028"], self.on_pc())
        self.host.seal(january["intent_id"], "2027")
        self.n8n.sync()
        for wrong in ("2028", None):
            self.assert_refused("EG_DRIVE_LISTING_FOLDER_MISMATCH", self.host.record, january["intent_id"], wrong)

    def step_with_year(self, year: str | None) -> dict:
        with StateV4Store(self.db) as state:
            for _ in range(2):
                step = bridge.next_step(state, self.cfg, run_id=bridge.new_run_id(), now_ms=self.tick())
                if step["folder_year"] == year:
                    return step
        raise AssertionError(year)

    def test_a_list_recorded_under_other_settings_proves_nothing(self) -> None:
        self.n8n.make_folder("2027")
        self.acquire(self.adapters({EB: [EB_JAN], TN: []}))
        intent_id, evidence = self.next()["intent_id"], {"listing_nonce": self.host.listing("2027")}
        for change in ({"parent_folder_id": "FOLDER_ANOTHER_SYNTHETIC_0009"}, {"year_folder_path": "Bills {YYYY}"}):
            with self.subTest(**change):
                self.cfg = self.make_config(drive=self.drive_settings(**change))
                self.assert_refused("EG_DRIVE_LISTING_FOLDER_MISMATCH", self.call, bridge.drive_seal, intent_id, evidence)

    def test_an_answer_that_does_not_fit_the_question_is_refused(self) -> None:
        self.n8n.make_folder("2027")
        ready = {
            "another year": lambda b: b.update(year="2028"), "another parent": lambda b: b.update(parent_folder_id="X" * 20),
            "another way down": lambda b: b.update(year_folder_path="{YYYY}/x"), "extra key": lambda b: b.update(extra=1),
            "no list": lambda b: b.pop("files"), "bad folder id": lambda b: b.update(folder_id="a/b"),
            "ready as text": lambda b: b.update(folder_ready="true"), "ready with a cause": lambda b: b.update(cause="FOLDER_MISSING"),
            "version 1": lambda b: b.update(schema=bridge.LISTING_RESPONSE_SCHEMA), "another nonce": lambda b: b.update(nonce="0" * 32),
            "another reader": lambda b: b.update(reader_account="other@example.com"),
            "files of another folder": lambda b: b.update(files=[{"id": "X" * 20, "name": "a.pdf", "parents": [FLAT],
                                                                  "mimeType": "application/pdf", "trashed": False}]),
        }
        not_ready = {
            "unknown cause": lambda b: b.update(cause="SOMETHING_ELSE"), "cause not text": lambda b: b.update(cause=["FOLDER_MISSING"]),
            "no cause": lambda b: b.pop("cause"), "with a list": lambda b: b.update(files=[]),
            "not ready, another year": lambda b: b.update(year="2026"),
            "not ready, another reader": lambda b: b.update(reader_account="other@example.com"),
            "not ready, another nonce": lambda b: b.update(nonce="0" * 32),
            "not ready, another parent": lambda b: b.update(parent_folder_id="X" * 20),
        }
        run = daily.DailyRun(self.cfg, None, self.n8n, self.fake_clock)
        for year, cases in (("2027", ready), ("2028", not_ready)):
            for name, tamper in cases.items():
                with self.subTest(case=name):
                    self.n8n.tamper = tamper
                    listing, problem = run.ask(year)
                    self.assertEqual((None, "REFUSED"), (listing, problem.get("outcome")))
        self.n8n.tamper = None
        self.assertEqual("NOT_READY", run.ask("2028")[1]["outcome"])
        self.assertEqual("2027", run.ask("2027")[0]["year"])

    def test_the_parent_folder_itself_is_the_one_in_the_settings(self) -> None:
        self.cfg = self.make_config(drive=self.drive_settings(parent_folder_id="FOLDER_ANOTHER_SYNTHETIC_0009"))
        self.day(EB_JAN, TN_DEC)
        self.assertEqual(([], []), (self.on_pc(), self.told()))


class PreCheckTests(YearBase):
    """`daily-preflight` before the switch: do the new settings name the folders in use?"""

    def check(self) -> dict:
        return daily.preflight(self.cfg, client=self.n8n, now_ms=self.tick())

    def test_it_passes_with_the_december_bills_filed_and_the_folder_of_2027_there(self) -> None:
        self.n8n.make_folder("2027")
        self.day(EB_DEC, TN_DEC)
        self.n8n.asked.clear()
        result = self.check()
        self.assertEqual(("PASS", []), (result["outcome"], result["holds"]))
        for name in ("open_uploads", "drive_verify", "drive_verify_2027", *(f"{check}_{stream}" for stream in (EB, TN)
                                                                             for check in ("google_sha256", "synced_file"))):
            self.assertEqual("PASS", result["checks"][name], name)
        self.assertEqual(["2027", None], self.n8n.asked, "no folder for 2026 is asked for")

    def test_before_the_new_year_it_looks_at_the_first_folder_the_program_will_need(self) -> None:
        self.clock = int(datetime(2026, 12, 20, 11, 30).timestamp() * 1000)
        self.assertEqual(["drive_verify_2027"], [name for name in self.check()["holds"] if name.startswith("drive_verify")])

    def test_the_loose_year_can_be_emptied_once_the_last_bills_of_both_kinds_have_their_folder(self) -> None:
        self.n8n.make_folder("2027")
        filed_by = self.cfg
        emptied = self.make_config(drive=self.drive_settings(bills_in_parent_until_year=None))
        for eb, tn, outcome in ((EB_DEC, TN_DEC, "HOLD"), (EB_JAN, TN_DEC, "HOLD"), (EB_JAN, TN_JAN, "PASS")):
            with self.subTest(eb=eb, tn=tn):
                self.cfg = filed_by
                self.assertEqual("DRAINED", self.day(eb, tn)["status_outcome"])
                self.cfg = emptied
                self.n8n.asked.clear()
                self.assertEqual(outcome, self.check()["outcome"])
                self.assertNotIn(None, self.n8n.asked, "version 1 is no longer asked")

    def test_it_holds_on_everything_that_would_file_in_the_wrong_place(self) -> None:
        def another_file() -> None:
            (file_id,) = [key for key, row in self.n8n.cloud.items() if row["name"] == name_of(EB, EB_DEC)]
            self.n8n.cloud["ANOTHERFILE000001"] = self.n8n.cloud.pop(file_id)

        def not_on_pc() -> None:
            (self.sync_dir / name_of(EB, EB_DEC)).unlink()

        def different_on_pc() -> None:
            (self.sync_dir / name_of(EB, EB_DEC)).write_bytes(b"%PDF-1.4 another")

        def not_in_drive() -> None:
            self.n8n.named(name_of(EB, EB_DEC))["parents"] = ["FOLDER_ANOTHER_SYNTHETIC_0009"]

        def two_in_drive() -> None:
            self.n8n.put(name_of(EB, EB_DEC), bytes_of(EB, EB_DEC))

        def another_way_down() -> None:
            self.cfg = self.make_config(drive=self.drive_settings(year_folder_path="Bills {YYYY}"))

        def another_parent() -> None:
            self.cfg = self.make_config(drive=self.drive_settings(parent_folder_id="FOLDER_ANOTHER_SYNTHETIC_0009"))

        def no_folder() -> None:
            self.n8n.folders.clear()

        for name, change, holds in (
                ("another file with the same bytes", another_file, {"google_sha256_EB_BILL": "HOLD_OTHER_FILE"}),
                ("not on the PC", not_on_pc, {"synced_file_EB_BILL": "HOLD_NOT_THERE"}),
                ("different on the PC", different_on_pc, {"synced_file_EB_BILL": "HOLD_DIFFERENT"}),
                ("not in Drive", not_in_drive, {"google_sha256_EB_BILL": "HOLD_NOT_THERE"}),
                ("two in Drive", two_in_drive, {"google_sha256_EB_BILL": "HOLD_NOT_UNIQUE"}),
                ("another way down", another_way_down, {"drive_verify_2027": "HOLD_EG_DRIVE_LISTING_INVALID"}),
                ("another parent", another_parent, {"drive_verify": "HOLD_EG_DRIVE_LISTING_INVALID",
                                                    "drive_verify_2027": "HOLD_EG_DRIVE_LISTING_INVALID"}),
                ("no folder of the year", no_folder, {"drive_verify_2027": "HOLD_EG_DRIVE_YEAR_FOLDER_MISSING"})):
            with self.subTest(name):
                self.restart()
                self.n8n.make_folder("2027")
                self.day(EB_DEC, TN_DEC)
                change()
                result = self.check()
                self.assertEqual(holds, {key: result["checks"][key] for key in result["holds"]})

    def test_it_holds_while_a_live_part_is_older_than_the_program_needs(self) -> None:
        def old_email() -> None:
            self.n8n.email_names_its_words = False

        def old_verify() -> None:
            self.n8n.verify_knows_years = False

        def other_prefix() -> None:
            self.n8n.prefix = "REPLACE_WITH_SUBJECT_PREFIX"

        for name, change, holds in (
                ("Owner Email without the words for a waiting bill", old_email, {"owner_email_words": "HOLD_OTHER_VERSION"}),
                ("Owner Email with another subject prefix", other_prefix, {"owner_email_words": "HOLD_OTHER_VERSION"}),
                ("Drive Verify without the folder of a year", old_verify, {"drive_verify_2027": "HOLD_EG_DAILY_VERIFY_UNAVAILABLE"})):
            with self.subTest(name):
                self.restart()
                self.n8n.make_folder("2027")
                self.day(EB_DEC, TN_DEC)
                self.assertEqual("PASS", self.check()["outcome"])
                change()
                result = self.check()
                self.assertEqual(holds, {key: result["checks"][key] for key in result["holds"]})

    def test_the_daily_run_never_asks_for_the_words_so_an_older_owner_email_still_sends(self) -> None:
        self.n8n.email_names_its_words = False
        self.day(EB_DEC, TN_DEC)
        self.assertEqual(2, len(self.filed()))

    def test_it_holds_while_the_folder_of_the_year_is_not_on_the_pc(self) -> None:
        folder = self.n8n.make_folder("2027", on_pc=False)
        self.day(EB_DEC, TN_DEC)
        result = self.check()
        self.assertEqual({"synced_folder_2027": "HOLD_EG_NATIVE_SYNC_FOLDER_UNAVAILABLE"},
                         {key: result["checks"][key] for key in result["holds"]})
        self.n8n.local(folder).mkdir()
        self.assertEqual("PASS", self.check()["outcome"])

    def test_a_bill_filed_loose_before_the_install_is_moved_by_hand_and_then_it_passes(self) -> None:
        folder = self.n8n.make_folder("2027")
        new = self.cfg
        self.cfg = self.make_config(drive=self.drive_settings(bills_in_parent_until_year="2027"))  # as the old copy files
        self.day(EB_JAN, TN_DEC)
        self.assertIn(name_of(EB, EB_JAN), self.n8n.inside(FLAT))
        self.cfg = new
        self.assertEqual(["google_sha256_EB_BILL", "synced_file_EB_BILL"], self.check()["holds"])
        self.n8n.named(name_of(EB, EB_JAN))["parents"] = [folder]
        (self.sync_dir / name_of(EB, EB_JAN)).rename(self.sync_dir / "2027" / name_of(EB, EB_JAN))
        self.assertEqual("PASS", self.check()["outcome"])
        self.day(EB_JAN, TN_DEC)
        self.assertEqual((1, []), (self.n8n.names().count(name_of(EB, EB_JAN)), self.told()))

    def runner(self, commit: str, settings: str) -> Path:
        """`egdaily.ps1` as it is rendered for an install."""
        path = self.root / "egdaily.ps1"
        text = TEMPLATE.read_text(encoding="utf-8").replace("{{EG_HOME}}", str(self.root)).replace("{{PINNED_COMMIT}}", commit)
        path.write_text(text.replace("native.daily.year-folders.json", settings), encoding="utf-8")
        return path

    def test_it_holds_while_the_runner_starts_another_copy_or_other_settings(self) -> None:
        self.n8n.make_folder("2027")
        self.day(EB_DEC, TN_DEC)
        code = self.root / "app" / ("a" * 40) / "energygrid-bill-downloader"
        settings = self.root / "runtime" / "config" / "native.daily.year-folders.json"
        with mock.patch.object(daily, "CODE_ROOT", code):
            for name, commit, file, outcome in (
                    ("this copy with its settings", "a" * 40, settings.name, "PASS"),
                    ("the copy before", "b" * 40, "native.daily.json", "HOLD_OTHER_VERSION"),
                    ("this copy with the settings before", "a" * 40, "native.daily.json", "HOLD_OTHER_VERSION"),
                    ("the copy before with these settings", "b" * 40, settings.name, "HOLD_OTHER_VERSION"),
                    ("not filled in", "{{PINNED_COMMIT}}", settings.name, "HOLD_OTHER_VERSION")):
                with self.subTest(name):
                    result = daily.preflight(self.cfg, client=self.n8n, now_ms=self.tick(),
                                             runner=self.runner(commit, file), config_path=settings)
                    self.assertEqual(outcome, result["checks"]["runner"])
                    self.assertEqual([] if outcome == "PASS" else ["runner"], result["holds"])
            result = daily.preflight(self.cfg, client=self.n8n, now_ms=self.tick(), runner=self.root / "none.ps1",
                                     config_path=settings)
            self.assertEqual("HOLD_OTHER_VERSION", result["checks"]["runner"])
        self.assertEqual("NOT_LOOKED_AT", self.check()["checks"]["runner"])

    def test_the_command_refuses_the_settings_of_the_version_before_and_takes_the_runner(self) -> None:
        raw = json.loads(self.config_file().read_text(encoding="utf-8"))
        raw["drive"] = {"account": raw["drive"]["account"], "mode": "LOCAL_SYNC",
                        "folder_ids": {EB: FLAT, TN: FLAT}, "sync_folders": {EB: str(self.sync_dir), TN: str(self.sync_dir)}}
        old = self.root / "native.daily.json"
        old.write_text(json.dumps(raw), encoding="utf-8")
        with mock.patch.object(daily, "preflight", return_value=bridge._result("daily-preflight", "PASS", 0)) as looked:
            code, _result, _printed = run_cli("daily-preflight", "--config", str(old))
            self.assertEqual((64, 0), (code, looked.call_count))
            current = self.config_file()
            code, _result, _printed = run_cli("daily-preflight", "--config", str(current), "--runner", str(self.root / "egdaily.ps1"))
        self.assertEqual(0, code)
        self.assertEqual({"runner": self.root / "egdaily.ps1", "config_path": current}, looked.call_args.kwargs)

    def test_it_holds_while_an_upload_is_open(self) -> None:
        self.n8n.make_folder("2027")
        for ready in ("nothing written yet", "written, not confirmed"):
            with self.subTest(ready):
                self.n8n.sha_ready = False
                self.n8n.verify_up = ready != "nothing written yet"
                self.day(EB_DEC, TN_DEC)
                self.n8n.verify_up = True
                self.assertIn("open_uploads", self.check()["holds"])


class DriveVerifyCommandTests(YearBase):
    """`drive-verify --year`: the operator's list for a late release."""

    def command(self, year: str) -> tuple[int, dict]:
        raw = json.loads(self.config_file().read_text(encoding="utf-8"))
        raw["daily"] = {
            "schema": bridge.DAILY_SCHEMA, "runs_root": str(self.root / "runs"), "drive_reader_account": READER,
            "n8n": {"port": 5678, "token_file": str(self.root / "token.txt"), "header_name": "X-EnergyGrid-Monitor-Key"},
            "verify_window_minutes": 20, "verify_poll_seconds": 60, "run_deadline_minutes": 75}
        path = self.root / "daily.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        with mock.patch.object(daily, "client_for", return_value=self.n8n):
            code, result, _printed = run_cli("drive-verify", "--config", str(path), "--year", year)
        return code, result

    def test_it_lists_the_place_of_the_bills_of_that_year(self) -> None:
        self.n8n.make_folder("2027")
        for year, asked, place in (("2027", "2027", "FOLDER_OF_THE_YEAR"), ("2026", None, "PARENT_FOLDER")):
            with self.subTest(year=year):
                code, result = self.command(year)
                self.assertEqual((0, "RECORDED", year, place, asked), (
                    code, result["outcome"], result["bill_year"], result["place"], self.n8n.asked[-1]))
                self.assertEqual(asked, bridge.load_remote_listing(self.cfg, result["listing_nonce"])["year"])

    def test_a_folder_that_is_not_ready_or_a_bad_year_records_nothing(self) -> None:
        code, result = self.command("2028")
        self.assertEqual((10, "NOT_READY", "EG_DRIVE_YEAR_FOLDER_MISSING"), (code, result["outcome"], result["support_ref"]))
        asked = len(self.n8n.asked)
        for year in ("28", "1999", "20270", "../x"):
            with self.subTest(year=year):
                code, result = self.command(year)
                self.assertEqual((64, "EG_DRIVE_YEAR_INVALID"), (code, result["support_ref"]))
        self.assertEqual((asked, []), (len(self.n8n.asked), list(self.cfg.outbox_root.glob("*.drive-listing.json"))))


if __name__ == "__main__":
    unittest.main()
