"""The daily run (#226 V3 G1): offline end-to-end tests through the real Core boundaries.

n8n, Google and the clock are the fakes of `fixtures.synthetic_n8n`. Synthetic data only.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from energygrid_bill_downloader import n8n_loopback as loopback
from energygrid_bill_downloader import native_bridge as bridge
from energygrid_bill_downloader import native_daily as daily
from energygrid_bill_downloader import native_notify as notify
from energygrid_bill_downloader.errors import ConfigError, OfflineV4Error
from energygrid_bill_downloader.native_bridge import NativeRefusal
from energygrid_bill_downloader.state import StateV4Store, switch_hold_recovery_v5

from fixtures.synthetic_n8n import EB, FLAT, READER, TN
from test_native_bridge import REPO_ROOT, FailingAdapter, NativeBridgeBase, run_cli

MONITOR = REPO_ROOT / "n8n-workflows" / "energygrid_local_failure_monitor" / "energygrid_monitor_report.py"


class DailyBase(NativeBridgeBase):
    def setUp(self) -> None:
        super().setUp()
        # Each run is a later wall-clock run (the run folder is named after local time).
        self.clock = int(datetime(2026, 10, 20, 11, 30).timestamp() * 1000)

    def run_daily(self, adapters=None, cfg=None) -> dict:
        self.clock += 86_400_000
        portal = adapters if adapters is not None else self.adapters()
        return daily.run(cfg or self.cfg, lambda: portal, client=self.n8n, clock=self.fake_clock)

    def run_json(self, result: dict, name: str) -> dict:
        return json.loads((Path(result["run_dir"]) / name).read_text(encoding="utf-8"))

    def intents(self, action: str = "DRIVE_UPLOAD") -> list[dict]:
        with StateV4Store(self.db) as state:
            return [state.intents_for_invoice(row["invoice_key"])[action]
                    for stream in (EB, TN) for row in state.invoices_for_stream(stream)]

    def drive_states(self) -> list[str]:
        return [intent["state"] for intent in self.intents()]


class DailyJourneyTests(DailyBase):
    def test_both_streams_filed_verified_by_google_sha256_and_emailed_once(self) -> None:
        result = self.run_daily()
        self.assertEqual(("COMPLETED", 0, daily.SUBMIT), (result["outcome"], result["exit_code"], result["monitor_report"]))
        self.assertEqual(["VERIFIED", "VERIFIED"], self.drive_states())
        names = sorted(row["name"] for row in self.n8n.cloud.values())
        self.assertEqual(["SEP 2026 - EnergyGrid - EB Bill - EB Invoice 0002.pdf",
                          "SEP 2026 - EnergyGrid - Tenant Bill - TN Invoice 0002.pdf"], names)
        # Latest only: the older invoice of each stream is never fetched.
        self.assertEqual(["EB Invoice 0002.pdf"], self.portal[EB].acquire_calls)
        status = self.run_json(result, "status.json")
        for stream in (EB, TN):
            upload = status["streams"][stream]["invoices"][0]["drive_upload"]
            self.assertEqual(("VERIFIED", "LOCAL_MIRROR_SHA256", "GOOGLE_SHA256"),
                             (upload["state"], upload["hash_provenance"], upload["remote_attestation"]))
            file_id = upload["receipt"][len("gdrive:"):]
            self.assertIn(file_id, self.n8n.cloud)
        self.assertTrue(status["remote_verify"]["required"])
        self.assertEqual(2, len(self.n8n.successes()))
        self.assertEqual([], self.n8n.failures())
        for message in self.n8n.successes():
            self.assertIn("https://drive.google.com/file/d/CLOUDFILE", message["body"])
        # Run evidence: acquire, status and the run record, in the monitor's folder convention.
        self.assertEqual({"acquire.json", "status.json", "daily.json"}, {p.name for p in Path(result["run_dir"]).iterdir()})
        self.assertEqual("ACQUIRED", self.run_json(result, "acquire.json")["outcome"])
        self.assertEqual(2, self.run_json(result, "daily.json")["email"]["sent"])

    def test_second_run_makes_zero_effects(self) -> None:
        self.run_daily()
        cloud, sent = dict(self.n8n.cloud), list(self.n8n.sent)
        drive, gmail = self.dispatches()
        result = self.run_daily()
        self.assertEqual(daily.SUBMIT, result["monitor_report"])
        self.assertEqual((cloud, sent, (drive, gmail)), (self.n8n.cloud, self.n8n.sent, self.dispatches()))
        steps = self.run_json(result, "daily.json")["steps"]
        self.assertEqual([{"step": "next", "outcome": "IDLE"}], steps)

    def test_newer_invoice_later_is_filed_once_and_older_never_backfilled(self) -> None:
        self.run_daily()
        listing = {EB: [("EB Invoice 0002.pdf", "2026-09-01"), ("EB Invoice 0003.pdf", "2026-10-01")],
                   TN: [("TN Invoice 0002.pdf", "2026-09-03")]}
        self.run_daily(self.adapters(listing))
        self.assertEqual(["EB Invoice 0003.pdf"], self.portal[EB].acquire_calls)
        self.assertEqual(3, len(self.n8n.successes()))
        self.assertEqual(["VERIFIED"] * 3, self.drive_states())

    def test_no_bill_day_is_idle_and_reports(self) -> None:
        result = self.run_daily(self.adapters({EB: [], TN: []}))
        self.assertEqual(daily.SUBMIT, result["monitor_report"])
        self.assertEqual("DRAINED", result["status_outcome"])
        self.assertEqual((0, 0), self.dispatches())

    def test_v4_gmail_send_intents_are_never_dispatched(self) -> None:
        self.run_daily()
        self.run_daily()
        self.assertEqual(["PENDING", "PENDING"], [intent["state"] for intent in self.intents("GMAIL_SEND")])
        with StateV4Store(self.db) as state:
            self.assertEqual(0, state.dispatch_count("GMAIL_SEND"))

    def test_report_files_are_accepted_by_the_unchanged_monitor_reporter(self) -> None:
        spec = importlib.util.spec_from_file_location("eg_monitor_report", MONITOR)
        reporter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reporter)
        # The reporter compares the folder name with real file times, so this run uses real local time.
        self.fake_clock.local_now = datetime.now
        result = self.run_daily()
        acquire, status = reporter.bind_run_dir(Path(result["run_dir"]), self.root / "runs", now=datetime.now())
        report = reporter.summarise(acquire, status)
        self.assertEqual({EB: "OK", TN: "OK"}, {s: row["result"] for s, row in report["streams"].items()})


class GoogleVerificationTests(DailyBase):
    def test_late_sync_stays_pending_then_verifies_next_run_without_a_reseal(self) -> None:
        self.n8n.sync_enabled = False
        first = self.run_daily()
        self.assertEqual(["DISPATCHED", "DISPATCHED"], self.drive_states())
        steps = self.run_json(first, "daily.json")["steps"]
        self.assertIn("EG_DAILY_DRIVE_SYNC_PENDING", [s.get("support_ref") for s in steps])
        # The poll window is bounded in minutes, well inside the deadline.
        self.assertLessEqual(self.fake_clock.slept, 2 * self.window * 60)
        # In flight is BLOCKED; the next run looks again before it tells the owner anything.
        self.assertEqual("BLOCKED", first["status_outcome"])
        self.n8n.sync_enabled = True
        self.n8n.sync()
        drive_before, _ = self.dispatches()
        second = self.run_daily()
        self.assertEqual(["VERIFIED", "VERIFIED"], self.drive_states())
        self.assertEqual(drive_before, self.dispatches()[0], "nothing is sealed again")
        self.assertEqual(1, sum(1 for row in self.n8n.cloud.values() if " EB Bill " in row["name"]))
        self.assertEqual([], self.n8n.failures(), "both arrived in the meantime: no false alarm")
        self.assertEqual(2, len(self.n8n.successes()))
        self.assertEqual(daily.SUBMIT, second["monitor_report"])

    def test_missing_google_sha256_never_verifies_then_verifies_once_available(self) -> None:
        self.n8n.sha_ready = False
        self.run_daily()
        self.assertNotIn("VERIFIED", self.drive_states())
        self.assertEqual([], self.n8n.successes())
        self.n8n.sha_ready = True
        self.run_daily()
        self.assertEqual(["VERIFIED", "VERIFIED"], self.drive_states())

    def test_md5_and_size_alone_never_verify(self) -> None:
        def strip_sha(body: dict) -> None:
            for item in body["files"]:
                item.pop("sha256Checksum", None)
        self.n8n.tamper = strip_sha
        self.run_daily()
        self.assertNotIn("VERIFIED", self.drive_states())

    def test_google_sha256_mismatch_is_rejected_and_held(self) -> None:
        def wrong_sha(body: dict) -> None:
            for item in body["files"]:
                if "sha256Checksum" in item:
                    item["sha256Checksum"] = "0" * 64
        self.n8n.tamper = wrong_sha
        result = self.run_daily()
        self.assertEqual(["HOLD", "HOLD"], self.drive_states())
        self.assertEqual(2, len(self.n8n.failures()))
        self.assertEqual("BLOCKED", result["status_outcome"])
        # Both FAILURE notices were delivered, so the monitor can stay silent on FAILURE.
        self.assertEqual(daily.SUBMIT, result["monitor_report"])

    def test_duplicate_same_name_in_drive_holds_and_never_overwrites(self) -> None:
        name = "SEP 2026 - EnergyGrid - EB Bill - EB Invoice 0002.pdf"
        self.n8n.put(name, b"%PDF-1.4 other one")
        self.n8n.put(name.upper(), b"%PDF-1.4 other two")
        self.run_daily()
        eb, tn = self.drive_states()
        self.assertEqual(("HOLD", "VERIFIED"), (eb, tn))
        self.assertFalse((self.root / "sync" / name).exists(), "nothing written for a held name")

    def test_identical_hand_filed_file_is_adopted_without_an_upload(self) -> None:
        self.acquire()
        with StateV4Store(self.db) as state:
            invoice = state.invoices_for_stream(EB)[0]
        data = (self.cfg.archive_root / invoice["archive_relpath"]).read_bytes()
        (self.root / "sync" / invoice["display_filename"]).write_bytes(data)
        self.n8n.put(invoice["display_filename"], data)
        self.run_daily()
        self.assertEqual(["VERIFIED", "VERIFIED"], self.drive_states())
        self.assertEqual(1, sum(1 for row in self.n8n.cloud.values() if row["name"] == invoice["display_filename"]))

    def test_same_name_with_different_bytes_is_held(self) -> None:
        self.acquire()
        with StateV4Store(self.db) as state:
            invoice = state.invoices_for_stream(EB)[0]
        (self.root / "sync" / invoice["display_filename"]).write_bytes(b"%PDF-1.4 different")
        self.n8n.put(invoice["display_filename"], b"%PDF-1.4 different")
        self.run_daily()
        self.assertEqual("HOLD", self.drive_states()[0])

    def test_unexpected_mime_type_or_shortcut_occupant_is_held(self) -> None:
        for extra in ({"mimeType": "application/vnd.google-apps.document"}, {"shortcut": True}):
            with self.subTest(extra=extra):
                self.tearDown()
                self.setUp()
                self.acquire()
                with StateV4Store(self.db) as state:
                    invoice = state.invoices_for_stream(EB)[0]
                data = (self.cfg.archive_root / invoice["archive_relpath"]).read_bytes()
                (self.root / "sync" / invoice["display_filename"]).write_bytes(data)
                self.n8n.put(invoice["display_filename"], data, **extra)
                self.run_daily()
                self.assertEqual("HOLD", self.drive_states()[0])

    def test_incomplete_or_foreign_listings_never_count(self) -> None:
        cases = {
            "incomplete": lambda b: b.update(complete=False),
            "next page token": lambda b: b.update(next_page_token_present=True),
            "incomplete search": lambda b: b.update(incomplete_search=True),
            "nonce replay": lambda b: b.update(nonce="0" * 32),
            "other reader": lambda b: b.update(reader_account="someone@example.com"),
            "other folder": lambda b: b.update(folder_id="FOLDER_OTHER_SYNTHETIC_09"),
            "extra key": lambda b: b.update(extra=True),
            "file outside folder": lambda b: [item.update(parents=["FOLDER_OTHER_SYNTHETIC_09"]) for item in b["files"]],
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                self.tearDown()
                self.setUp()
                self.n8n.tamper = change
                result = self.run_daily()
                self.assertNotIn("VERIFIED", self.drive_states())
                self.assertEqual([], self.n8n.sent if name != "file outside folder" else [])
                self.assertIn(result["status_outcome"], ("PENDING", "BLOCKED"))

    def test_verify_unavailable_seals_nothing(self) -> None:
        self.n8n.verify_up = False
        result = self.run_daily()
        self.assertEqual(["PENDING", "PENDING"], self.drive_states())
        self.assertEqual((0, 0), self.dispatches())
        self.assertEqual([], list((self.root / "sync").iterdir()))
        self.assertEqual("PENDING", result["status_outcome"])

    def test_sync_folder_unavailable_is_retry_later(self) -> None:
        shutil.rmtree(self.root / "sync")
        result = self.run_daily()
        self.assertEqual(["PENDING", "PENDING"], self.drive_states())
        steps = self.run_json(result, "daily.json")["steps"]
        self.assertIn("EG_NATIVE_SYNC_FOLDER_UNAVAILABLE", [s.get("support_ref") for s in steps])
        # Not a refusal of the run: it reports, and the monitor tells the owner that both bills still wait.
        self.assertEqual((daily.SUBMIT, "PENDING"), (result["monitor_report"], result["status_outcome"]))

    def test_crash_between_attestation_and_receipt_never_verifies_without_attestation(self) -> None:
        original = StateV4Store.record_receipt
        calls = {"n": 0}

        def crash(self_state, intent_id, **kwargs):
            if kwargs.get("outcome") == "VERIFIED" and calls["n"] == 0:
                calls["n"] += 1
                raise RuntimeError("simulated crash after the attestation")
            return original(self_state, intent_id, **kwargs)

        StateV4Store.record_receipt = crash
        try:
            with self.assertRaises(RuntimeError):
                self.run_daily()
        finally:
            StateV4Store.record_receipt = original
        with contextlib.closing(sqlite3.connect(bridge.provenance_path(self.cfg))) as connection:
            attested = {row[0] for row in connection.execute("SELECT intent_id FROM drive_remote_attestation")}
        verified = {i["intent_id"] for i in self.intents() if i["state"] == "VERIFIED"}
        self.assertTrue(verified <= attested)
        self.assertEqual(1, len(attested))
        self.run_daily()
        self.assertEqual(["VERIFIED", "VERIFIED"], self.drive_states())

    def test_tampered_listing_evidence_is_refused(self) -> None:
        self.acquire()
        listing = daily.DailyRun(self.cfg, None, self.n8n, self.fake_clock).listing()
        path = self.cfg.outbox_root / f"{listing['nonce']}.drive-listing.json"
        path.write_bytes(path.read_bytes().replace(b'"files":[]', b'"files":[ ]'))
        intent = self.intents()[0]["intent_id"]
        with self.assertRaises(NativeRefusal) as caught:
            self.call(bridge.drive_seal, intent, {"listing_nonce": listing["nonce"]})
        self.assertEqual("EG_DRIVE_LISTING_TAMPERED", caught.exception.support_ref)


class WaitingUploadTests(DailyBase):
    """Row #244:54: an upload that is written but not yet recorded waits for Google. It is checked at every run
    beside the other bill type's, and the owner hears once of one that still waits at the next day's run."""

    EB_NAME = "SEP 2026 - EnergyGrid - EB Bill - EB Invoice 0002.pdf"
    TN_NAME = "SEP 2026 - EnergyGrid - Tenant Bill - TN Invoice 0002.pdf"

    def setUp(self) -> None:
        super().setUp()
        self.without_sha: set[str] = set()  # the files Google gives no SHA-256 for

        def strip(body: dict) -> None:
            for item in body["files"]:
                if item["name"] in self.without_sha:
                    item.pop("sha256Checksum", None)
        self.n8n.tamper = strip

    def day(self, adapters=None) -> tuple[dict, list[tuple]]:
        """One run: its result and (step, outcome, stream) of every Drive step in it."""
        result = self.run_daily(adapters)
        steps = self.run_json(result, "daily.json")["steps"]
        return result, [(s["step"], s["outcome"], s["stream"]) for s in steps if "stream" in s and s["step"] != "next"]

    def test_an_upload_that_never_gets_its_sha256_does_not_hide_the_other_one(self) -> None:
        for stuck, other, stuck_name, other_name in ((EB, TN, self.EB_NAME, self.TN_NAME),
                                                     (TN, EB, self.TN_NAME, self.EB_NAME)):
            with self.subTest(stuck=stuck):
                self.restart()
                self.clock = int(datetime(2026, 10, 20, 11, 30).timestamp() * 1000)
                self.without_sha.update((stuck_name, other_name))
                for _ in range(3):
                    self.day()
                for _ in range(3):  # each day both get their look, whichever stands first
                    _result, steps = self.day()
                    self.assertEqual({("drive-await", "SYNC_PENDING", EB), ("drive-await", "SYNC_PENDING", TN)}, set(steps))
                    self.assertEqual(2, len(steps), "one look each")
                self.without_sha.discard(other_name)
                _result, steps = self.day()
                self.assertIn(("drive-record", "VERIFIED", other), steps)
                self.assertIn(("drive-await", "SYNC_PENDING", stuck), steps)
                self.assertEqual([other_name], [m["subject"].split(" - ", 1)[1] for m in self.n8n.successes()])
                self.assertEqual(2, self.dispatches()[0], "each bill was written once")
                self.assertEqual(2, len(self.n8n.cloud))

    def test_an_upload_that_still_waits_the_next_day_is_told_once_and_not_every_day(self) -> None:
        self.without_sha.update((self.EB_NAME, self.TN_NAME))
        told = []
        for _ in range(6):
            before = len(self.n8n.sent)
            result, _steps = self.day()
            self.assertEqual((daily.SUBMIT, []), (result["monitor_report"], result["withheld_reasons"]))
            told.append([m["subject"] for m in self.n8n.sent[before:]])
        notices = [f"EnergyGrid UAT: {label} needs attention - EG_V4_DISPATCH_OUTCOME_UNKNOWN"
                   for label in ("EB Bill", "Tenant Bill")]
        self.assertEqual([[], notices, [], [], [], []], told)

    def test_an_upload_that_arrived_in_the_meantime_is_filed_without_an_alarm(self) -> None:
        self.without_sha.update((self.EB_NAME, self.TN_NAME))
        self.day()
        self.without_sha.discard(self.EB_NAME)
        self.day()
        self.assertEqual((1, 1), (len(self.n8n.successes()), len(self.n8n.failures())))
        self.assertIn("EB Bill processed", self.n8n.successes()[0]["subject"])
        self.assertIn("Tenant Bill needs attention", self.n8n.failures()[0]["subject"])

    def test_a_waiting_upload_is_told_once_even_when_drive_verify_is_down_and_a_new_bill_waits(self) -> None:
        self.without_sha.add(self.TN_NAME)
        self.day(self.adapters({EB: [], TN: [("TN Invoice 0002.pdf", "2026-09-03")]}))
        self.n8n.verify_up = False
        for _ in range(2):
            result, _steps = self.day()
            self.assertEqual((daily.SUBMIT, "BLOCKED"), (result["monitor_report"], result["status_outcome"]))
            self.assertEqual(1, len(self.n8n.failures()))
        self.assertEqual(["PENDING", "UNKNOWN"], self.drive_states())

    def test_an_upload_of_this_run_is_waiting_and_not_a_crash(self) -> None:
        self.without_sha.update((self.EB_NAME, self.TN_NAME))
        self.day()
        self.assertEqual(["DISPATCHED", "DISPATCHED"], self.drive_states())
        self.assertEqual([], self.notification_states())
        self.assertLessEqual(self.fake_clock.slept, 2 * self.window * 60, "one window for each upload")

    def test_a_bill_that_cannot_be_filed_does_not_hide_a_waiting_upload(self) -> None:
        """The Tenant upload waits. Each day the EB bill ends in another way without being filed."""
        def by_hand_without_sha() -> None:
            self.n8n.file_by_hand(self.EB_NAME, bridge.synthetic_pdf("EB_BILL EB Invoice 0002.pdf"))
            self.without_sha.add(self.EB_NAME)

        def no_named_copy() -> None:
            (self.cfg.named_archive_root / "EB Bill").write_text("a file where the folder should be", encoding="utf-8")

        cases = {"filed by hand, no SHA-256 yet": (by_hand_without_sha, ("drive-adopt", "REFUSED", EB)),
                 "no named copy": (no_named_copy, None)}
        for name, (spoil, expected) in cases.items():
            with self.subTest(name):
                self.restart()
                self.clock = int(datetime(2026, 10, 20, 11, 30).timestamp() * 1000)
                self.without_sha.add(self.TN_NAME)
                self.day(self.adapters({EB: [], TN: [("TN Invoice 0002.pdf", "2026-09-03")]}))
                spoil()
                self.day()
                self.without_sha.discard(self.TN_NAME)
                _result, steps = self.day()
                self.assertIn(("drive-record", "VERIFIED", TN), steps)
                if expected is not None:
                    self.assertIn(expected, steps)
                self.assertEqual("PENDING", self.drive_states()[0], "the EB bill stays as it is in this case")

    def test_two_files_with_the_name_of_one_bill_do_not_hide_the_other_waiting_upload(self) -> None:
        self.without_sha.update((self.EB_NAME, self.TN_NAME))
        for _ in range(2):
            self.day()
        self.n8n.put(self.EB_NAME, b"%PDF-1.4 another one")  # an operator decides; nothing is recorded for it
        self.without_sha.discard(self.TN_NAME)
        _result, steps = self.day()
        self.assertEqual({("drive-await", "DUPLICATE_NAME", EB), ("drive-record", "VERIFIED", TN)}, set(steps))

    def test_a_run_stopped_by_another_command_before_its_look_holds_its_report_back(self) -> None:
        """PR 757 G2 L1: the uploads were not looked at and nobody was told, so the day must not count as good."""
        self.without_sha.update((self.EB_NAME, self.TN_NAME))
        self.day()
        real = bridge.next_step

        def while_another_command_is_busy(state, cfg, **kwargs):
            with StateV4Store(self.db) as other:
                other.acquire_lease("native-bridge", now_ms=kwargs["now_ms"], ttl_ms=60_000)
                try:
                    return real(state, cfg, **kwargs)
                finally:
                    other.release_lease("native-bridge")
        with mock.patch.object(bridge, "next_step", while_another_command_is_busy):
            result, steps = self.day()
        self.assertEqual(([], []), (steps, self.n8n.sent), "no look and no email on this day")
        self.assertEqual((daily.WITHHELD, ["EG_DAILY_CORE_REFUSED"]), (result["monitor_report"], result["withheld_reasons"]))
        result, steps = self.day()
        self.assertEqual((daily.SUBMIT, 2, 2), (result["monitor_report"], len(steps), len(self.n8n.failures())))

    def test_a_run_that_cannot_write_the_state_file_at_its_next_step_holds_its_report_back(self) -> None:
        """Row #244:65: something stands where the state file's journal goes, for that one step only."""
        self.without_sha.update((self.EB_NAME, self.TN_NAME))
        self.day()
        journal = self.db.with_name(self.db.name + "-journal")
        real = bridge.next_step

        def while_the_state_file_cannot_be_written(state, cfg, **kwargs):
            journal.mkdir()
            try:
                return real(state, cfg, **kwargs)
            finally:
                journal.rmdir()
        with mock.patch.object(bridge, "next_step", while_the_state_file_cannot_be_written):
            result, steps = self.day()
        self.assertEqual(([], []), (steps, self.n8n.sent), "no look and no email on this day")
        self.assertEqual([("next", "STATE_INCONSISTENT")],
                         [(s["step"], s["outcome"]) for s in self.run_json(result, "daily.json")["steps"]])
        self.assertEqual((daily.WITHHELD, ["EG_DAILY_CORE_REFUSED"], bridge.EXIT_HOLD),
                         (result["monitor_report"], result["withheld_reasons"], result["exit_code"]))
        result, steps = self.day()
        self.assertEqual((daily.SUBMIT, 2, 2), (result["monitor_report"], len(steps), len(self.n8n.failures())))

    def test_every_refusal_of_the_next_step_holds_the_report_back_whatever_its_name(self) -> None:
        """Row #244:65: the exit code decides, so a refusal that nobody thought of is not a good day either."""
        for status in ("STATE_INCONSISTENT", "RUN_IN_PROGRESS", "REFUSED", "A_NEW_NAME"):
            for exit_code in (bridge.EXIT_RETRY, bridge.EXIT_HOLD, bridge.EXIT_REFUSED):
                with self.subTest(status=status, exit_code=exit_code):
                    refusal = OfflineV4Error("EG_V4_STATE_REFUSED", status=status, exit_code=exit_code)
                    with mock.patch.object(bridge, "next_step", side_effect=refusal):
                        result = self.run_daily()
                    self.assertEqual((daily.WITHHELD, ["EG_DAILY_CORE_REFUSED"]),
                                     (result["monitor_report"], result["withheld_reasons"]))


class TurnOrderTests(DailyBase):
    def test_a_bill_that_cannot_be_filed_does_not_keep_the_other_bill_type_back(self) -> None:
        """The EB bill was filed by hand and Drive gives no SHA-256 for it, so every attempt stops."""
        self.acquire()
        with StateV4Store(self.db) as state:
            invoice = state.invoices_for_stream(EB)[0]
        data = (self.cfg.archive_root / invoice["archive_relpath"]).read_bytes()
        (self.root / "sync" / invoice["display_filename"]).write_bytes(data)
        self.n8n.put(invoice["display_filename"], data, no_sha=True)
        seen = []
        for _day in range(3):
            self.run_daily()
            seen.append(tuple(self.drive_states()))
        self.assertNotEqual("VERIFIED", seen[-1][0], "the EB bill stays stuck in this case")
        self.assertEqual("VERIFIED", seen[1][1], "the Tenant bill gets its turn on the next day")

    def test_a_bill_held_at_the_next_step_is_told_by_its_own_email_and_the_run_still_reports(self) -> None:
        """A held bill does not end the run, so holding the report back too would tell the owner twice."""
        real = bridge.next_step

        def after_the_archived_file_was_damaged(state, cfg, **kwargs):
            invoice = state.invoices_for_stream(EB)[0]
            (cfg.archive_root / invoice["archive_relpath"]).write_bytes(b"%PDF-1.4 damaged")
            return real(state, cfg, **kwargs)

        with mock.patch.object(bridge, "next_step", after_the_archived_file_was_damaged):
            result = self.run_daily()
        steps = [(step["step"], step["outcome"]) for step in self.run_json(result, "daily.json")["steps"]]
        self.assertIn(("next", "HOLD"), steps)
        self.assertEqual(["HOLD", "VERIFIED"], self.drive_states(), "the other bill is still filed")
        self.assertEqual((daily.SUBMIT, 1), (result["monitor_report"], len(self.n8n.failures())))

    def test_the_second_look_starts_after_the_bill_type_whose_turn_was_last(self) -> None:
        """Both bills are written, and the run ended before it could record either of them."""
        for last, first in ((TN, EB), (EB, TN)):
            with self.subTest(last_turn=last):
                self.restart()
                if last == EB:  # an EB bill filed earlier: the Tenant bill then goes before the next EB bill
                    self.run_daily(self.adapters({EB: [("EB Invoice 0001.pdf", "2026-08-01")], TN: []}))
                self.acquire()
                sealed = []
                for _ in (EB, TN):
                    step = self.next()
                    self.assertEqual("SEALED", self.host.seal(step["intent_id"])["outcome"])
                    sealed.append(step["stream"])
                self.assertEqual([first, last], sealed)
                self.n8n.sync()
                look = self.next()
                while look["outcome"] == "NOTIFY_DRAFT":
                    self.host.notify_step(look)
                    look = self.next()
                self.assertEqual(("DRIVE_RECONCILE_PENDING", first), (look["outcome"], look["stream"]))


class HeldAgainTests(DailyBase):
    """A bill that an operator released by hand (`hold-release`, the mode for a bill never sent to Drive)."""

    def setUp(self) -> None:
        super().setUp()
        self.conflict = self.cfg.named_archive_root / "EB Bill" / "SEP 2026 - EnergyGrid - EB Bill - EB Invoice 0002.pdf"
        self.conflict.parent.mkdir(parents=True)
        self.conflict.write_bytes(b"another file with the name of this bill")
        self.run_daily()
        self.assertEqual((["HOLD", "VERIFIED"], 1), (self.drive_states(), len(self.told())))
        switch_hold_recovery_v5(self.db, now_ms=self.clock + 1000, history=bridge.switch_history(self.cfg))

    def told(self) -> list[str]:
        return [mail["subject"] for mail in self.n8n.failures() if "needs attention" in mail["subject"]]

    def release(self) -> None:
        with StateV4Store(self.db) as state:
            bridge.hold_release(state, self.cfg, self.intents()[0]["intent_id"], {"mode": "NO_DISPATCH"},
                                reason_code="NAMED_ARCHIVE_CONFLICT_CLEARED", operator="ops-synthetic",
                                run_id=bridge.new_run_id(), now_ms=self.clock + 2000)

    def test_a_released_bill_that_is_held_again_is_told_once_after_each_release(self) -> None:
        for emails in (2, 3):
            self.release()  # the other file is still there, so the next run holds the bill again
            for _day in range(2):
                self.run_daily()
                self.assertEqual(("HOLD", emails), (self.drive_states()[0], len(self.told())))

    def test_the_release_of_one_held_bill_does_not_tell_of_another_one_again(self) -> None:
        """Two EB bills are held, and the operator releases only the older one."""
        listing = {EB: [("EB Invoice 0003.pdf", "2026-10-01")], TN: [("TN Invoice 0002.pdf", "2026-09-03")]}
        (self.conflict.parent / "OCT 2026 - EnergyGrid - EB Bill - EB Invoice 0003.pdf").write_bytes(b"another file")
        self.run_daily(self.adapters(listing))
        self.assertEqual((["HOLD", "HOLD"], 2), (self.drive_states()[:2], len(self.told())))
        self.release()
        for _day in range(2):
            self.run_daily(self.adapters(listing))
            self.assertEqual((["HOLD", "HOLD"], 3), (self.drive_states()[:2], len(self.told())))

    def test_a_released_bill_whose_upload_then_waits_keeps_its_one_email(self) -> None:
        """The record of a waiting upload keeps its name, so an install never tells the owner a second time."""
        self.conflict.unlink()
        self.release()
        self.n8n.sync_enabled = False
        for _day in range(3):
            self.run_daily()
        self.assertEqual(("UNKNOWN", 2), (self.drive_states()[0], len(self.told())))
        with notify.NotificationStore(notify.store_path(self.cfg)) as store:
            keys = [row["dedup_key"] for row in store.rows("status_text='DRIVE_UPLOAD_UNKNOWN'")]
        self.assertEqual([f"INTENT|{self.intents()[0]['intent_id']}|UNKNOWN"], keys)


class RemotePolicyTests(DailyBase):
    def test_a_listing_that_was_not_recorded_by_the_core_is_refused(self) -> None:
        self.acquire()
        intent = self.intents()[0]["intent_id"]
        evidence = {"folder_id": FLAT, "title": "x.pdf", "query": "q", "complete": True, "matches": []}
        with self.assertRaises(NativeRefusal) as caught:
            self.call(bridge.drive_seal, intent, evidence)
        self.assertEqual("EG_DRIVE_REMOTE_VERIFY_REQUIRED", caught.exception.support_ref)


class PostLatchRecoveryTests(DailyBase):
    """Web #226:6235489184: once `daily` has latched a state, a bill found later is recovered only through the
    daily run (an attended one once the cause is fixed). The commands of the old Claude route are unknown and
    change nothing; the latch, Google's SHA-256 requirement and the notification history stay as they are."""

    OLD_COMMANDS = {
        "next": (), "backfill-run": (),
        "drive-seal": ("--intent", "INTENT", "--evidence", "x.json"),
        "drive-record": ("--intent", "INTENT", "--evidence", "x.json"),
        "drive-adopt": ("--intent", "INTENT", "--evidence", "x.json"),
        "drive-readback": ("--intent", "INTENT", "--file-id", "x", "--content", "x.b64"),
        "notify-draft-evidence": ("--notification", "x", "--draft-id", "x", "--raw", "x"),
        "notify-seal": ("--notification", "x", "--draft-id", "x"),
        "notify-record": ("--notification", "x", "--evidence", "x.json"),
        "backfill-record": ("--evidence", "x.json"),
    }

    NEW = {EB: [("EB Invoice 0002.pdf", "2026-09-01"), ("EB Invoice 0003.pdf", "2026-10-01")],
           TN: [("TN Invoice 0002.pdf", "2026-09-03"), ("TN Invoice 0003.pdf", "2026-10-03")]}
    NEW_NAMES = ["OCT 2026 - EnergyGrid - EB Bill - EB Invoice 0003.pdf",
                 "OCT 2026 - EnergyGrid - Tenant Bill - TN Invoice 0003.pdf"]

    def effects(self) -> tuple:
        with notify.NotificationStore(notify.store_path(self.cfg)) as store:
            notices = sorted((row["notification_id"], row["state"], row["draft_id"]) for row in store.rows())
        return (sorted(self.drive_states()), self.dispatches(), sorted(p.name for p in (self.root / "sync").iterdir()),
                sorted(row["name"] for row in self.n8n.cloud.values()), len(self.n8n.sent), notices,
                sorted(p.name for p in self.cfg.outbox_root.iterdir() if not p.name.endswith(".drive-listing.json")))

    def test_new_bills_after_the_latch_wait_unfiled_then_recover_once_through_an_attended_daily_run(self) -> None:
        self.run_daily()
        self.assertTrue(bridge.remote_policy_latched(self.cfg))
        self.assertEqual(2, len(self.n8n.successes()))

        # New EB and Tenant bills arrive while Drive Verify is down: acquired and archived, nothing filed or sent.
        self.n8n.verify_up = False
        outage = self.run_daily(self.adapters(self.NEW))
        self.assertEqual(["EB Invoice 0003.pdf"], self.portal[EB].acquire_calls)
        self.assertEqual(["TN Invoice 0003.pdf"], self.portal[TN].acquire_calls)
        self.assertEqual(["PENDING", "PENDING", "VERIFIED", "VERIFIED"], sorted(self.drive_states()))
        self.assertEqual("PENDING", outage["status_outcome"])  # the unchanged monitor alerts on a PENDING bill
        for name in self.NEW_NAMES:
            self.assertNotIn(name, [p.name for p in (self.root / "sync").iterdir()])
        self.assertEqual(2, len(self.n8n.sent))
        waiting = self.effects()

        # The commands of the old Claude route are unknown to the program and change nothing. The settings file
        # does open this state: `status` reads it and still asks for Google's SHA-256.
        config = str(self.config_file())
        intent = next(row["intent_id"] for row in self.intents() if row["state"] == "PENDING")
        _code, shown, _printed = run_cli("status", "--config", config)
        self.assertEqual(("PENDING", True), (shown["outcome"], shown["remote_verify"]["required"]))
        for command, arguments in self.OLD_COMMANDS.items():
            line = [command, "--config", config, *(intent if part == "INTENT" else part for part in arguments)]
            with self.subTest(command=command), contextlib.redirect_stderr(io.StringIO()) as told, \
                    self.assertRaises(SystemExit) as caught:
                run_cli(*line)
            self.assertEqual(2, caught.exception.code)
            self.assertIn(f"invalid choice: '{command}'", told.getvalue())
        with bridge._provenance(self.cfg, create=False) as connection, self.assertRaises(sqlite3.DatabaseError):
            connection.execute("DELETE FROM remote_verify_policy")
        self.assertTrue(bridge.remote_policy_latched(self.cfg))
        self.assertEqual(waiting, self.effects())

        # Recovery: Drive Verify is back and the owner runs `daily` once by hand (the same entry point the
        # scheduler uses). Each new bill is filed once, VERIFIED by Google's SHA-256, and emailed once.
        self.n8n.verify_up = True
        recovered = self.run_daily(self.adapters(self.NEW))
        self.assertEqual(("COMPLETED", daily.SUBMIT, "DRAINED"),
                         (recovered["outcome"], recovered["monitor_report"], recovered["status_outcome"]))
        self.assertEqual(["VERIFIED"] * 4, self.drive_states())
        status = self.run_json(recovered, "status.json")
        new = [invoice["drive_upload"] for stream in (EB, TN) for invoice in status["streams"][stream]["invoices"]
               if invoice["display_filename"] in self.NEW_NAMES]
        self.assertEqual([("VERIFIED", "GOOGLE_SHA256")] * 2, [(u["state"], u["remote_attestation"]) for u in new])
        self.assertEqual(sorted(self.NEW_NAMES + [
            "SEP 2026 - EnergyGrid - EB Bill - EB Invoice 0002.pdf",
            "SEP 2026 - EnergyGrid - Tenant Bill - TN Invoice 0002.pdf"]), sorted(r["name"] for r in self.n8n.cloud.values()))
        self.assertEqual(4, len(self.n8n.successes()))
        self.assertEqual(sorted(self.NEW_NAMES), sorted(m["subject"].split(" - ", 1)[1] for m in self.n8n.successes()[2:]))
        self.assertEqual([], self.n8n.failures())

        # A further run, scheduled or attended, makes zero effects: nothing is filed or sent twice.
        settled = self.effects()
        again = self.run_daily(self.adapters(self.NEW))
        self.assertEqual(daily.SUBMIT, again["monitor_report"])
        self.assertEqual(settled, self.effects())
        self.assertEqual([{"step": "next", "outcome": "IDLE"}], self.run_json(again, "daily.json")["steps"])

    def test_a_listing_without_googles_sha256_never_verifies_a_new_bill_after_the_latch(self) -> None:
        self.run_daily()
        self.n8n.sha_ready = False
        waiting = self.run_daily(self.adapters(self.NEW))
        # Both new uploads are written and synced but not VERIFIED.
        self.assertEqual(["DISPATCHED", "DISPATCHED", "VERIFIED", "VERIFIED"], sorted(self.drive_states()))
        self.assertEqual(2, len(self.n8n.successes()))
        self.assertIn("EG_DAILY_DRIVE_SYNC_PENDING",
                      [s.get("support_ref") for s in self.run_json(waiting, "daily.json")["steps"]])
        # md5 and size alone never verify; once Google reports its SHA-256 the next run records it, once.
        self.n8n.sha_ready = True
        self.run_daily(self.adapters(self.NEW))
        self.run_daily(self.adapters(self.NEW))
        self.assertEqual(["VERIFIED"] * 4, self.drive_states())
        self.assertEqual(4, len(self.n8n.successes()))


class OwnerEmailTests(DailyBase):
    def test_email_unavailable_never_blocks_drive_and_sends_later_once(self) -> None:
        self.n8n.email_up = False
        first = self.run_daily()
        self.assertEqual(["VERIFIED", "VERIFIED"], self.drive_states())
        self.assertEqual([], self.n8n.sent)
        self.assertEqual("EG_DAILY_N8N_UNHEALTHY" if not self.n8n.healthy else "EG_DAILY_EMAIL_PROBE_FAILED",
                         self.run_json(first, "daily.json")["email"]["probe"])
        # Only SUCCESS notices are waiting, since this run: the report is submitted (the next run sends them).
        self.assertEqual(daily.SUBMIT, first["monitor_report"])
        self.n8n.email_up = True
        self.run_daily()
        self.run_daily()
        self.assertEqual(2, len(self.n8n.successes()))

    def test_a_bill_filed_email_that_still_waits_after_the_next_run_is_told_until_it_is_out(self) -> None:
        """Row #244:49: a sign-in that no longer works keeps the email waiting, and every run looked like a good one."""
        faults = {"n8n is down": ("healthy", False), "the workflow does not answer": ("email_up", False),
                  "another sender signed in": ("sender", "other@example.com")}
        for name, (attribute, value) in faults.items():
            with self.subTest(name):
                self.restart()
                self.clock = int(datetime(2026, 10, 20, 11, 30).timestamp() * 1000)
                working = getattr(self.n8n, attribute)
                setattr(self.n8n, attribute, value)
                first = self.run_daily()  # the first try: the next run may still send it, so nothing is told
                self.assertEqual((daily.SUBMIT, 0, []), (first["monitor_report"], first["exit_code"], first["withheld_reasons"]))
                for _ in range(2):
                    later = self.run_daily()
                    self.assertEqual((daily.WITHHELD, 20, ["EG_DAILY_FILED_NOTICE_UNDELIVERED"], "DRAINED"), (
                        later["monitor_report"], later["exit_code"], later["withheld_reasons"], later["status_outcome"]))
                self.assertEqual({("SUCCESS", EB, "PENDING"), ("SUCCESS", TN, "PENDING")}, set(self.notification_states()))
                setattr(self.n8n, attribute, working)
                for _ in range(2):  # repaired: each email goes out once and the reports are back
                    repaired = self.run_daily()
                    self.assertEqual((daily.SUBMIT, []), (repaired["monitor_report"], repaired["withheld_reasons"]))
                    self.assertEqual(2, len(self.n8n.sent))

    def test_undelivered_failure_notice_withholds_the_monitor_report(self) -> None:
        self.n8n.email_up = False
        portal = self.adapters()
        portal[TN] = FailingAdapter()
        result = self.run_daily(portal)
        self.assertEqual((daily.WITHHELD, 20), (result["monitor_report"], result["exit_code"]))
        self.assertIn("EG_DAILY_FAILURE_NOTICE_UNDELIVERED", result["withheld_reasons"])
        self.n8n.email_up = True
        portal = self.adapters()
        portal[TN] = FailingAdapter()
        healed = self.run_daily(portal)
        self.assertEqual(daily.SUBMIT, healed["monitor_report"])
        self.assertEqual(1, len(self.n8n.failures()), "one incident, delivered once")

    def test_tenant_failure_is_isolated_and_notified_once_per_incident(self) -> None:
        portal = self.adapters()
        portal[TN] = FailingAdapter()
        self.run_daily(portal)
        portal = self.adapters()
        portal[TN] = FailingAdapter()
        self.run_daily(portal)
        self.assertEqual("VERIFIED", self.drive_states()[0])
        self.assertEqual(1, len(self.n8n.successes()))
        self.assertEqual(1, len(self.n8n.failures()))

    def test_uncertain_send_is_never_resent(self) -> None:
        self.n8n.email_mode = "TIMEOUT"
        self.run_daily()
        self.n8n.email_mode = "OK"
        self.run_daily()
        self.run_daily()
        self.assertEqual(2, len(self.n8n.sent), "each notice sent exactly once despite the lost answers")
        self.assertEqual({"UNKNOWN"}, {state for _k, _s, state in self.notification_states()})

    def test_uncertain_failure_notice_withholds_the_report(self) -> None:
        self.n8n.email_mode = "GMAIL_ERROR"
        portal = self.adapters()
        portal[TN] = FailingAdapter()
        result = self.run_daily(portal)
        self.assertEqual(daily.WITHHELD, result["monitor_report"])
        self.assertIn("EG_DAILY_FAILURE_NOTICE_UNCERTAIN", result["withheld_reasons"])
        self.assertEqual([], self.n8n.sent)

    def test_a_lost_bill_filed_email_withholds_the_report_once(self) -> None:
        """Row #244:43: the bill is in Drive but its email is lost, so the 14:00 missed-report email must come."""
        faults = {"no answer": ("email_mode", "TIMEOUT", "UNKNOWN"), "Gmail failed": ("email_mode", "GMAIL_ERROR", "UNKNOWN"),
                  "n8n refused": ("prefix", "Another Prefix", "HOLD")}
        for name, (attribute, value, state) in faults.items():
            with self.subTest(name):
                self.tearDown()
                self.setUp()
                healthy = getattr(self.n8n, attribute)
                setattr(self.n8n, attribute, value)
                lost = self.run_daily()
                self.assertEqual((daily.WITHHELD, 20, ["EG_DAILY_FILED_NOTICE_UNCERTAIN"], "DRAINED"), (
                    lost["monitor_report"], lost["exit_code"], lost["withheld_reasons"], lost["status_outcome"]))
                self.assertEqual({("SUCCESS", EB, state), ("SUCCESS", TN, state)}, set(self.notification_states()))
                setattr(self.n8n, attribute, healthy)
                sent = list(self.n8n.sent)
                for _ in range(2):  # told once: the next days report as usual and send nothing again
                    later = self.run_daily()
                    self.assertEqual((daily.SUBMIT, 0, []), (
                        later["monitor_report"], later["exit_code"], later["withheld_reasons"]))
                self.assertEqual(sent, self.n8n.sent)
                self.assertEqual({state}, {row[2] for row in self.notification_states()}, "no state is changed for it")
                # A lost email of a later bill is told again.
                setattr(self.n8n, attribute, value)
                newer = self.run_daily(self.adapters({EB: [("EB Invoice 0003.pdf", "2026-10-01")], TN: []}))
                self.assertEqual(["EG_DAILY_FILED_NOTICE_UNCERTAIN"], newer["withheld_reasons"])

    def test_a_bill_filed_email_lost_in_a_crash_is_told_by_the_next_run(self) -> None:
        self.n8n.email_mode = "CRASH"
        with self.assertRaises(KeyboardInterrupt):
            self.run_daily()  # no result line, so no report either
        self.n8n.email_mode = "OK"
        reasons = [self.run_daily()["withheld_reasons"] for _ in range(2)]
        self.assertEqual([["EG_DAILY_FILED_NOTICE_UNCERTAIN"], []], reasons)

    def test_a_lost_email_of_each_kind_has_its_own_reason(self) -> None:
        self.n8n.email_mode = "GMAIL_ERROR"
        portal = self.adapters()
        portal[TN] = FailingAdapter()
        self.assertEqual({"EG_DAILY_FAILURE_NOTICE_UNCERTAIN", "EG_DAILY_FILED_NOTICE_UNCERTAIN"},
                         set(self.run_daily(portal)["withheld_reasons"]))

    def test_render_mismatch_is_refused_before_any_send_and_held(self) -> None:
        self.n8n.prefix = "Another Prefix"
        self.run_daily()
        self.assertEqual([], self.n8n.sent)
        self.assertEqual({"HOLD"}, {state for _k, _s, state in self.notification_states()})

    def test_probe_must_bind_the_sender_and_recipient(self) -> None:
        for attribute, value in (("sender", "other@example.com"), ("recipient", "other@example.com")):
            with self.subTest(attribute=attribute):
                self.tearDown()
                self.setUp()
                setattr(self.n8n, attribute, value)
                result = self.run_daily()
                self.assertEqual("EG_DAILY_EMAIL_PROBE_FAILED", self.run_json(result, "daily.json")["email"]["probe"])
                self.assertEqual([], self.n8n.sent)

    def test_crash_after_the_send_is_unknown_and_never_resent(self) -> None:
        self.n8n.email_mode = "CRASH"
        with self.assertRaises(KeyboardInterrupt):
            self.run_daily()
        self.n8n.email_mode = "OK"
        self.run_daily()
        self.run_daily()
        subjects = [m["subject"] for m in self.n8n.sent]
        self.assertEqual(len(subjects), len(set(subjects)), "no message sent twice")
        self.assertIn(("SUCCESS", EB, "UNKNOWN"), self.notification_states())

    def test_restored_notification_store_never_sends_twice(self) -> None:
        store = notify.store_path(self.cfg)
        self.n8n.email_up = False
        self.run_daily()
        backup = store.read_bytes()
        self.n8n.email_up = True
        self.run_daily()
        self.assertEqual(2, len(self.n8n.sent))
        store.write_bytes(backup)  # a stale store: both notices PENDING again
        self.run_daily()
        self.assertEqual(2, len(self.n8n.sent), "the outbox dispatch marker stops a second send")
        self.assertEqual({"HOLD"}, {state for _k, _s, state in self.notification_states()})

    def test_restored_store_and_outbox_are_caught_by_the_workflow_claim(self) -> None:
        store = notify.store_path(self.cfg)
        self.n8n.email_up = False
        self.run_daily()
        backup = store.read_bytes()
        self.n8n.email_up = True
        self.run_daily()
        store.write_bytes(backup)
        for marker in self.cfg.outbox_root.glob("*.n8n-dispatch.json"):
            marker.unlink()
        self.run_daily()
        self.assertEqual(2, len(self.n8n.sent), "the n8n claim refuses a second send (409)")
        self.assertEqual({"UNKNOWN"}, {state for _k, _s, state in self.notification_states()})

    def test_historic_sent_notifications_are_never_resent_after_the_switch(self) -> None:
        # The state as the Claude route left it: both bills filed, both emails sent from a Gmail draft.
        self.acquire()
        for _ in (EB, TN):
            self.host.drive_step(self.next())
        with notify.NotificationStore(notify.store_path(self.cfg)) as store, store.write() as connection:
            connection.execute("UPDATE notification SET state='SENT', draft_id='GMAILDRAFT1', message_id='GMAILMESSAGE1'")
        self.assertEqual({("SUCCESS", EB, "SENT"), ("SUCCESS", TN, "SENT")}, set(self.notification_states()))
        result = self.run_daily()
        self.assertEqual([], self.n8n.sent, "historic SENT notices are never sent again")
        self.assertEqual(daily.SUBMIT, result["monitor_report"])

    def test_n8n_transport_and_gmail_draft_transport_never_mix(self) -> None:
        self.run_daily()
        nid = [r for r in self.status()["notifications"]["items"]][0]
        with StateV4Store(self.db) as state:
            pass
        rows = []
        with notify.NotificationStore(notify.store_path(self.cfg)) as store:
            rows = store.rows()
        row = rows[0]
        self.assertTrue(row["draft_id"].startswith("egd-"))
        with self.assertRaises(NativeRefusal) as caught:
            self.notify(lambda store: notify.record(store, row["notification_id"], {
                "outcome": "SENT", "draft_id": row["draft_id"], "message_id": "MSG1"}, self.now_iso()))
        self.assertEqual("EG_NATIVE_TRANSPORT_MISMATCH", caught.exception.support_ref)
        self.assertTrue(nid)


class EmailEvidenceMappingTests(unittest.TestCase):
    """Every n8n answer maps to exactly one typed record outcome; only an exact SENT echo is SENT."""

    request = {"notification_id": "egn-" + "1" * 32, "dispatch_id": "egd-" + "2" * 32}

    def body(self, **fields) -> dict:
        return {"schema": notify.EMAIL_RESPONSE_SCHEMA, "mode": "SEND", **self.request, **fields}

    def test_mapping(self) -> None:
        A = loopback.Answer
        cases = [
            (A(loopback.OK, 200, self.body(outcome="SENT", message_id="18c0ffee")), "SENT"),
            (A(loopback.OK, 200, self.body(outcome="SENT")), "ERROR"),
            (A(loopback.OK, 200, self.body(outcome="SENT", message_id="bad id")), "ERROR"),
            (A(loopback.OK, 200, {**self.body(outcome="SENT", message_id="18c0ffee"), "dispatch_id": "egd-" + "3" * 32}),
             "ERROR"),
            (A(loopback.HTTP_STATUS, 422, self.body(outcome="REFUSED", reason="EG_EMAIL_RENDER_MISMATCH")), "DENIED"),
            (A(loopback.HTTP_STATUS, 409, self.body(outcome="DUPLICATE")), "ERROR"),
            (A(loopback.HTTP_STATUS, 502, self.body(outcome="SEND_UNCERTAIN")), "ERROR"),
            (A(loopback.HTTP_STATUS, 500, {"outcome": "FAILED"}), "ERROR"),
            (A(loopback.HTTP_STATUS, 401, None), "DENIED"),
            (A(loopback.HTTP_STATUS, 403, None), "DENIED"),
            (A(loopback.HTTP_STATUS, 404, None), "DENIED"),
            (A(loopback.NOT_SENT, support_ref="EG_N8N_UNREACHABLE"), "DENIED"),
            (A(loopback.SENT_UNCERTAIN, support_ref="EG_N8N_TRANSPORT_UNCERTAIN"), "NO_RESPONSE"),
        ]
        for answer, outcome in cases:
            with self.subTest(status=answer.status, outcome=answer.outcome):
                evidence = daily.email_evidence(self.request, answer)
                self.assertEqual((outcome, notify.TRANSPORT_N8N, self.request["dispatch_id"]),
                                 (evidence["outcome"], evidence["transport"], evidence["draft_id"]))


class LeaseAndCeilingTests(DailyBase):
    def test_lease_held_by_another_writer_withholds_and_changes_nothing(self) -> None:
        with StateV4Store(self.db) as other:
            other.acquire_lease("other-writer", now_ms=self.clock + 86_400_000 + 5000, ttl_ms=10 ** 9)
            result = self.run_daily()
        self.assertEqual(daily.WITHHELD, result["monitor_report"])
        self.assertIn("EG_DAILY_ACQUIRE_REFUSED", result["withheld_reasons"])
        self.assertEqual((0, 0), self.dispatches())

    def test_drive_ceiling_is_visible_and_bounded(self) -> None:
        self.ceilings = (1, 8)
        self.cfg = self.make_config(max_drive_uploads=1)
        result = self.run_daily()
        self.assertEqual(1, self.dispatches()[0])
        self.assertEqual("BLOCKED", result["status_outcome"])
        self.assertEqual(1, len(self.n8n.failures()), "one DRIVE_CEILING_REACHED notice")

    def test_a_bill_that_waits_when_the_other_one_takes_the_last_upload_is_told_the_same_day(self) -> None:
        """The EB bill had its attempt and still waits; then the Tenant bill reaches the upload limit."""
        self.cfg = self.make_config(max_drive_uploads=1)
        self.cfg.named_archive_root.mkdir()
        (self.cfg.named_archive_root / "EB Bill").write_text("a file where the folder should be", encoding="utf-8")
        result = self.run_daily()
        self.assertEqual(["PENDING", "VERIFIED"], self.drive_states())
        self.assertEqual((daily.SUBMIT, "BLOCKED"), (result["monitor_report"], result["status_outcome"]))
        for when in ("the same day", "and not again the next day"):
            self.assertEqual(["EnergyGrid UAT: EB Bill needs attention - EG_NATIVE_EFFECT_CEILING_REACHED"],
                             [mail["subject"] for mail in self.n8n.failures()], when)
            self.run_daily()

    def test_deadline_bounds_the_run(self) -> None:
        self.n8n.sync_enabled = False
        self.run_daily()
        self.assertLess(self.fake_clock.slept, self.deadline * 60)


class PreflightTests(DailyBase):
    def test_preflight_passes_after_a_clean_run(self) -> None:
        for _ in range(2):  # it reports that Google's SHA-256 is not locked in yet, and does not lock it in itself
            first = daily.preflight(self.cfg, client=self.n8n, now_ms=self.tick())
            self.assertEqual("NO", first["checks"]["remote_policy_latched"])
        self.run_daily()
        result = daily.preflight(self.cfg, client=self.n8n, now_ms=self.tick())
        self.assertEqual(("PASS", []), (result["outcome"], result["holds"]))
        self.assertEqual("PASS", result["checks"]["google_sha256_EB_BILL"])
        self.assertEqual("YES", result["checks"]["remote_policy_latched"])
        self.assertEqual("2", result["checks"]["legacy_gmail_send_pending"])

    def test_preflight_holds_on_pending_notices_or_unproven_google_hash(self) -> None:
        self.n8n.email_up = False
        self.run_daily()
        self.n8n.sha_ready = False
        result = daily.preflight(self.cfg, client=self.n8n, now_ms=self.tick())
        self.assertEqual("HOLD", result["outcome"])
        self.assertIn("notification_in_flight", result["holds"])
        self.assertIn("owner_email_probe", result["holds"])
        self.assertIn("google_sha256_EB_BILL", result["holds"])

    def test_preflight_holds_when_a_verified_bill_was_never_notified(self) -> None:
        self.run_daily()
        with contextlib.closing(sqlite3.connect(notify.store_path(self.cfg))) as connection, connection:
            connection.execute("DROP TRIGGER IF EXISTS gmail_seal_no_delete")
            connection.execute("DELETE FROM gmail_seal")
            connection.execute("DELETE FROM notification WHERE kind='SUCCESS' AND stream='EB_BILL'")
        result = daily.preflight(self.cfg, client=self.n8n, now_ms=self.tick())
        self.assertIn("notification_success_history", result["holds"])


class DailyConfigTests(unittest.TestCase):
    def raw(self, root: Path) -> dict:
        from test_native_bridge import ConfigTests

        raw = ConfigTests().raw(root)
        raw["daily"] = {
            "schema": bridge.DAILY_SCHEMA, "runs_root": str(root / "runs"), "drive_reader_account": READER,
            "n8n": {"port": 5678, "token_file": str(root / "token.txt"), "header_name": "X-EnergyGrid-Monitor-Key"},
            "verify_window_minutes": 20, "verify_poll_seconds": 60, "run_deadline_minutes": 75,
        }
        return raw

    def test_daily_block_loads(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cfg = bridge.load_native_config(self.raw(Path(directory)), checkout_root=REPO_ROOT)
            self.assertEqual((5678, 20, 60, 75), (cfg.daily.n8n_port, cfg.daily.verify_window_minutes,
                                                  cfg.daily.verify_poll_seconds, cfg.daily.run_deadline_minutes))

    def test_committed_daily_example_loads(self) -> None:
        example = REPO_ROOT / "energygrid-bill-downloader" / "config" / "energygrid.native_daily.example.json"
        cfg = bridge.load_native_config(json.loads(example.read_text(encoding="utf-8")), checkout_root=REPO_ROOT)
        self.assertIsNotNone(cfg.daily)

    def test_invalid_daily_blocks_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cases = {
                "extra key": lambda r: r["daily"].update(extra=1),
                "bad schema": lambda r: r["daily"].update(schema="x"),
                "native upload": lambda r: r.update(drive={"account": "uat@example.com", "mode": "NATIVE_UPLOAD",
                                                           "folder_ids": {EB: FLAT, TN: FLAT}}),
                "two folders": lambda r: r["drive"].update(folder_ids={EB: FLAT, TN: "FOLDER_TN_SYNTHETIC_0002"},
                                                          sync_folders={EB: str(root / "a"), TN: str(root / "b")}),
                "attach pdf": lambda r: r["gmail"].update(attach_pdf=True),
                "window too long": lambda r: r["daily"].update(verify_window_minutes=61),
                "window not inside deadline": lambda r: r["daily"].update(verify_window_minutes=60,
                                                                           run_deadline_minutes=60),
                "poll too fast": lambda r: r["daily"].update(verify_poll_seconds=5),
                "deadline too long": lambda r: r["daily"].update(run_deadline_minutes=151),
                "bad port": lambda r: r["daily"]["n8n"].update(port=0),
                "bad header": lambda r: r["daily"]["n8n"].update(header_name="Authorization"),
                "token in checkout": lambda r: r["daily"]["n8n"].update(token_file=str(REPO_ROOT / "token.txt")),
                "relative runs root": lambda r: r["daily"].update(runs_root="runs"),
                "bad reader": lambda r: r["daily"].update(drive_reader_account="nobody"),
                "missing n8n": lambda r: r["daily"].pop("n8n"),
            }
            for name, change in cases.items():
                raw = json.loads(json.dumps(self.raw(root)))
                change(raw)
                with self.subTest(case=name), self.assertRaises(ConfigError):
                    bridge.load_native_config(raw, checkout_root=REPO_ROOT)


class DailyCliTests(unittest.TestCase):
    def test_daily_without_a_daily_block_is_refused_with_no_change(self) -> None:
        from test_native_bridge import ConfigTests

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "native.json"
            path.write_text(json.dumps(ConfigTests().raw(root)), encoding="utf-8")
            for command in ("daily", "daily-preflight", "drive-verify"):
                code, result, _printed = run_cli(command, "--config", str(path))
                with self.subTest(command=command):
                    self.assertEqual((64, "EG_DAILY_CONFIG_REQUIRED"), (code, result["support_ref"]))
            self.assertFalse((root / "runs").exists())


if __name__ == "__main__":
    unittest.main()
