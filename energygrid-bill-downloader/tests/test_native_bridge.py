"""The native Core of the daily run (#226 V3 G1): filing, recovery and refusal tests, one step at a time.

`StepHost` files bills the way the daily run does: with `native_daily`'s own code, or with the same
calls one by one, so a test can stop the run between two steps or change what Drive holds. n8n, Google
and the clock are the fakes of `fixtures.synthetic_n8n`. Synthetic data only.

Core success is "archived and verified in Drive" (Web #226:6168033136). Email is an
optional owner notification (native_notify): once per processed bill and once per
actionable failure incident, never a gate on Drive work (Web #226:6168238127).
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from energygrid_bill_downloader import n8n_loopback as loopback
from energygrid_bill_downloader import native_bridge as bridge
from energygrid_bill_downloader import native_daily as daily
from energygrid_bill_downloader import native_notify as notify
from energygrid_bill_downloader.errors import ConfigError, OfflineV4Error, SourceTransportError
from energygrid_bill_downloader.native_bridge import NativeRefusal
from energygrid_bill_downloader.state import StateV4Store, migrate_state_database_v4
from fixtures.synthetic_dual_stream import SyntheticAdapter, candidate, create_v3_database, snapshot
from fixtures.synthetic_n8n import EB, FLAT, READER, RECIPIENT, SENDER, TN, FakeClock, FakeN8n

REPO_ROOT = Path(__file__).resolve().parents[2]
EB_SEP = "SEP 2026 - EnergyGrid - EB Bill - EB Invoice 0002.pdf"
TN_SEP = "SEP 2026 - EnergyGrid - Tenant Bill - TN Invoice 0002.pdf"
# The next month on the portal: a newer EB bill, and the Tenant bill that is known already.
NEWER = {EB: [("EB Invoice 0002.pdf", "2026-09-01"), ("EB Invoice 0003.pdf", "2026-10-01")],
         TN: [("TN Invoice 0002.pdf", "2026-09-03")]}


def pdf(label: str) -> bytes:
    return bridge.synthetic_pdf(label)


def other_bytes(data: bytes) -> bytes:
    """Same length, different bytes: a size check alone cannot see it."""
    changed = bytearray(data)
    changed[len(changed) // 2] ^= 0x01
    return bytes(changed)


class FailingAdapter:
    """A portal that cannot list. Used for acquisition-failure notifications."""

    def inventory(self, ceiling: int):
        raise SourceTransportError("EG_SYNTHETIC_PORTAL_DOWN")

    def acquire(self, item, destination: Path):
        raise SourceTransportError("EG_SYNTHETIC_PORTAL_DOWN")


class StepHost:
    """Files bills as the daily run does: `drain` runs its real loop, the rest are its calls one by one."""

    def __init__(self, test: "NativeBridgeBase") -> None:
        self.test = test

    def drain(self) -> list[dict]:
        """The daily run's own loop, from `next` to nothing left to do. Returns the steps it noted."""
        t = self.test
        with StateV4Store(t.db) as state:
            run = daily.DailyRun(t.cfg, state, t.n8n, t.fake_clock)
            run.loop()
        return run.steps

    def listing(self, year: str | None = None) -> str:
        """The nonce of a new Drive Verify listing of the folder of `year` (None: of the parent folder itself),
        recorded by the daily run's own code."""
        t = self.test
        found, _problem = daily.DailyRun(t.cfg, None, t.n8n, t.fake_clock).ask(year)
        t.assertIsNotNone(found, "the fake Drive Verify answers with an acceptable listing")
        return found["nonce"]

    def seal(self, intent_id: str, year: str | None = None) -> dict:
        return self.test.call(bridge.drive_seal, intent_id, {"listing_nonce": self.listing(year)})

    def record(self, intent_id: str, year: str | None = None) -> dict:
        return self.test.call(bridge.drive_record, intent_id, {"outcome": "CREATED", "listing_nonce": self.listing(year)})

    def drive_step(self, step: dict) -> dict:
        t = self.test
        evidence = {"listing_nonce": self.listing()}
        sealed = t.call(bridge.drive_seal, step["intent_id"], evidence)
        if sealed["outcome"] == "RECONCILE":
            return t.call(bridge.drive_adopt, step["intent_id"], evidence)
        if sealed["outcome"] != "SEALED":
            return sealed
        t.n8n.sync()
        return self.record(step["intent_id"])

    def notify_step(self, step: dict, *, crash_after_seal: bool = False) -> dict:
        """One owner email. With `crash_after_seal` the run dies before the POST; returns the request."""
        t = self.test

        def send(store) -> dict:
            request = notify.seal_n8n(store, t.cfg, step["notification_id"], t.now_iso())
            if crash_after_seal:
                return request
            answer = t.n8n.post(loopback.EMAIL_PATH, request, loopback.EMAIL_TIMEOUT_SECONDS)
            return notify.record(store, step["notification_id"], daily.email_evidence(request, answer), t.now_iso())

        return t.notify(send)


class NativeBridgeBase(unittest.TestCase):
    ceilings = (4, 8)
    window, poll, deadline = 20, 60, 75

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.root = root
        self.db = root / "state" / "state.sqlite"
        self.db.parent.mkdir()
        self.sync_dir = root / "sync"
        self.sync_dir.mkdir()
        (root / "token.txt").write_text("t" * 40, encoding="utf-8")
        self.cfg = self.make_config()
        for path in (self.cfg.archive_root, self.cfg.temp_root, self.cfg.outbox_root):
            path.mkdir()
        self.clock = 1_000_000
        self.n8n = FakeN8n(self)
        self.fake_clock = FakeClock(self)
        self.host = StepHost(self)
        self.prepare_database()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def restart(self) -> None:
        """A fresh, empty environment for the next case of one test."""
        self.tearDown()
        self.setUp()

    def make_config(self, **changes) -> bridge.NativeConfig:
        values = dict(
            mode=bridge.MODE_UAT_SYNTHETIC, state_path=self.db, archive_root=self.root / "archive",
            named_archive_root=self.root / "bills", temp_root=self.root / "temp", outbox_root=self.root / "outbox",
            drive=self.drive_settings(),
            gmail=bridge.NativeGmailSettings(account=SENDER, to=(RECIPIENT,), subject_prefix="EnergyGrid UAT"),
            max_drive_uploads=self.ceilings[0], max_gmail_sends=self.ceilings[1], synthetic_root=self.root / "portal",
            daily=bridge.NativeDailySettings(
                runs_root=self.root / "runs", drive_reader_account=READER, n8n_port=5678,
                token_file=self.root / "token.txt", header_name="X-EnergyGrid-Monitor-Key",
                verify_window_minutes=self.window, verify_poll_seconds=self.poll, run_deadline_minutes=self.deadline),
        )
        values.update(changes)
        return bridge.NativeConfig(**values)

    def drive_settings(self, **changes) -> bridge.NativeDriveSettings:
        """As on the server PC: the bills of 2026 lie in the parent folder itself, later ones in the folder of their year."""
        return bridge.NativeDriveSettings(**{"parent_folder_id": FLAT, "year_folder_path": "{YYYY}",
                                             "synced_parent_folder": self.sync_dir, "bills_in_parent_until_year": "2026",
                                             **changes})

    def config_file(self) -> Path:
        """The private settings file (without `daily`) for this test's own state, archive and folders."""
        raw = ConfigTests().raw(self.root)
        for name in ("state_path", "archive_root", "named_archive_root", "temp_root", "outbox_root", "synthetic_root"):
            raw[name] = str(getattr(self.cfg, name))
        raw["effect_ceiling"] = {"drive_uploads": self.cfg.max_drive_uploads, "gmail_sends": self.cfg.max_gmail_sends}
        path = self.root / "native.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        return path

    def prepare_database(self) -> None:
        create_v3_database(self.db)
        migrate_state_database_v4(self.db, apply=True)

    def adapters(self, listing: dict | None = None) -> dict:
        from energygrid_bill_downloader.invoice import Stream

        listing = listing or {EB: [("EB Invoice 0001.pdf", "2026-08-01"), ("EB Invoice 0002.pdf", "2026-09-01")],
                              TN: [("TN Invoice 0001.pdf", "2026-08-03"), ("TN Invoice 0002.pdf", "2026-09-03")]}
        self.portal = {}
        for stream, items in listing.items():
            files = {name: pdf(f"{stream} {name}") for name, _day in items}
            self.portal[stream] = SyntheticAdapter(
                snapshot(Stream(stream), tuple(candidate(Stream(stream), name=name, invoice_date=day) for name, day in items)),
                files,
            )
        return self.portal

    # -- Core calls --------------------------------------------------------
    def tick(self) -> int:
        self.clock += 1000
        return self.clock

    def now_iso(self) -> str:
        return bridge._iso(self.tick())

    def call(self, function, intent_id: str, evidence: dict) -> dict:
        with StateV4Store(self.db) as state:
            return function(state, self.cfg, intent_id, evidence, run_id=bridge.new_run_id(), now_ms=self.tick())

    def notify(self, action):
        with StateV4Store(self.db) as state, bridge._session(state, self.tick(), self.cfg), \
                notify.NotificationStore(notify.store_path(self.cfg)) as store:
            return action(store)

    def acquire(self, adapters=None) -> dict:
        with StateV4Store(self.db) as state:
            return bridge.acquire(state, self.cfg, adapters if adapters is not None else self.adapters(),
                                  run_id=bridge.new_run_id(), now_ms=self.tick())

    def next(self) -> dict:
        with StateV4Store(self.db) as state:
            return bridge.next_step(state, self.cfg, run_id=bridge.new_run_id(), now_ms=self.tick())

    def status(self) -> dict:
        with StateV4Store(self.db) as state:
            return bridge.status(state, self.cfg)

    def intent_state(self, intent_id: str) -> str:
        with StateV4Store(self.db) as state:
            return state.intent(intent_id)["state"]

    def notification_states(self) -> list[tuple[str, str, str]]:
        return [(item["kind"], item["stream"], item["state"]) for item in self.status()["notifications"]["items"]]

    def dispatches(self) -> tuple[int, int]:
        effects = self.status()["effects"]
        return effects["drive_dispatches"], effects["gmail_dispatches"]

    def step_for(self, stream: str) -> dict:
        """The Drive step of `stream`; the other stream's step is filed on the way."""
        step = self.next()
        while step["stream"] != stream:
            self.host.drive_step(step)
            step = self.next()
        return step

    def drive_until_notification(self) -> dict:
        while True:
            step = self.next()
            if step["outcome"] == "NOTIFY_DRAFT":
                return step
            self.host.drive_step(step)

    def assert_refused(self, support_ref: str, action, *args, **kwargs) -> None:
        with self.assertRaises(NativeRefusal) as refused:
            action(*args, **kwargs)
        self.assertEqual(support_ref, refused.exception.support_ref)

    def assert_held(self, stream: str, support_ref: str) -> None:
        row = self.status()["streams"][stream]
        self.assertEqual(("BLOCKED", support_ref), (row["state"], row["support_ref"]))


class CompleteJourneyTests(NativeBridgeBase):
    def test_both_streams_archive_and_verify_in_drive_then_notify_once_each(self) -> None:
        acquired = self.acquire()
        self.assertEqual({EB: "ADMITTED", TN: "ADMITTED"},
                         {stream: row["status"] for stream, row in acquired["acquisition"].items()})
        self.host.drain()
        self.assertEqual({EB_SEP, TN_SEP}, set(self.n8n.names()))
        self.assertEqual(pdf("EB_BILL EB Invoice 0002.pdf"), self.n8n.named(EB_SEP)["bytes"])
        self.assertEqual(pdf("TENANT_BILL TN Invoice 0002.pdf"), self.n8n.named(TN_SEP)["bytes"])
        # Only the latest invoice was fetched; the older one is never a backfill candidate.
        self.assertEqual(["EB Invoice 0002.pdf"], self.portal[EB].acquire_calls)
        self.assertEqual(["TN Invoice 0002.pdf"], self.portal[TN].acquire_calls)
        by_name = {row["name"]: file_id for file_id, row in self.n8n.cloud.items()}
        self.assertEqual(2, len(self.n8n.successes()))
        self.assertEqual([], self.n8n.failures())
        for message in self.n8n.sent:
            self.assertEqual(RECIPIENT, message["to"])
            name = message["subject"].split(" processed - ", 1)[1]
            self.assertIn(f"https://drive.google.com/file/d/{by_name[name]}/view", message["body"])
            self.assertEqual(1, name.count(" 2026 - "))
        status = self.status()
        self.assertEqual("DRAINED", status["outcome"])
        self.assertEqual({"drive_dispatches": 2, "gmail_dispatches": 2}, status["effects"])
        self.assertEqual(2, status["notifications"]["counts"]["SENT"])
        (eb_invoice,) = status["streams"][EB]["invoices"]
        self.assertEqual("VERIFIED", eb_invoice["drive_upload"]["state"])
        self.assertEqual("gdrive:" + by_name[EB_SEP], eb_invoice["drive_upload"]["receipt"])

    def test_immediate_second_run_has_zero_fetches_uploads_and_emails(self) -> None:
        self.acquire()
        self.host.drain()
        synced = sorted(path.name for path in self.sync_dir.iterdir())
        again = self.acquire()
        self.assertEqual({EB: "ALREADY_ADMITTED", TN: "ALREADY_ADMITTED"},
                         {stream: row["status"] for stream, row in again["acquisition"].items()})
        self.assertEqual(0, again["notifications_created"])
        self.assertEqual([], self.portal[EB].acquire_calls + self.portal[TN].acquire_calls)
        self.assertEqual("IDLE", self.next()["outcome"])
        self.assertEqual((2, 2), self.dispatches())
        self.assertEqual(synced, sorted(path.name for path in self.sync_dir.iterdir()))
        self.assertEqual((2, 2), (len(self.n8n.cloud), len(self.n8n.sent)))

    def test_a_newer_invoice_on_a_later_run_is_uploaded_and_notified_alone(self) -> None:
        self.acquire()
        self.host.drain()
        result = self.acquire(self.adapters(NEWER))
        self.assertEqual("ADMITTED", result["acquisition"][EB]["status"])
        self.host.drain()
        self.assertEqual(3, len(self.n8n.cloud))
        self.assertEqual(3, len(self.n8n.successes()))
        self.assertIn("OCT 2026 - EnergyGrid - EB Bill - EB Invoice 0003.pdf", self.n8n.sent[-1]["subject"])


class CoreSuccessIndependenceTests(NativeBridgeBase):
    """Email is optional: it never gates Drive success, other streams or later invoices."""

    def test_drive_success_is_core_success_before_any_email(self) -> None:
        self.acquire()
        self.host.drive_step(self.next())
        self.host.drive_step(self.next())
        self.assertEqual("DRAINED", self.status()["outcome"])
        self.assertEqual([("SUCCESS", EB, "PENDING"), ("SUCCESS", TN, "PENDING")], sorted(self.notification_states()))

    def test_refused_or_uncertain_email_never_blocks_drive_or_resends_or_notifies_itself(self) -> None:
        self.acquire()
        first = self.drive_until_notification()
        self.n8n.prefix = "Another Prefix"  # the workflow would render another text, so it refuses
        self.assertEqual("HOLD", self.host.notify_step(first)["outcome"])
        self.n8n.prefix = "EnergyGrid UAT"
        second = self.next()
        self.assertEqual("NOTIFY_DRAFT", second["outcome"])
        self.host.notify_step(second, crash_after_seal=True)
        recovered = self.next()
        self.assertEqual(1, recovered["recovered_notifications"])
        self.assertEqual("IDLE", recovered["outcome"])
        self.acquire(self.adapters(NEWER))
        self.host.drain()
        self.assertEqual(3, len(self.n8n.cloud))
        self.assertEqual("DRAINED", self.status()["outcome"])
        states = self.notification_states()
        self.assertIn(("SUCCESS", first["stream"], "HOLD"), states)
        self.assertIn(("SUCCESS", second["stream"], "UNKNOWN"), states)
        self.assertEqual([], self.n8n.failures())
        self.assertEqual(3, len(states))
        self.assertIn(("SUCCESS", EB, "SENT"), states)

    def test_an_uncertain_send_is_resolved_only_by_a_late_sent_for_its_own_dispatch(self) -> None:
        self.acquire()
        step = self.drive_until_notification()
        nid = step["notification_id"]
        request = self.host.notify_step(step, crash_after_seal=True)
        self.next()
        self.assert_refused("EG_NATIVE_NOTIFICATION_NOT_PENDING", self.host.notify_step, step)
        late = {"transport": notify.TRANSPORT_N8N, "outcome": "SENT", "draft_id": request["dispatch_id"], "message_id": "MSG1"}

        def record(evidence: dict) -> dict:
            return self.notify(lambda store: notify.record(store, nid, evidence, self.now_iso()))

        self.assert_refused("EG_NATIVE_DRAFT_NOT_BOUND", record, late | {"draft_id": "egd-" + "1" * 32})
        self.assert_refused("EG_NATIVE_GMAIL_EVIDENCE_INVALID", record, late | {"message_id": "not an id"})
        self.assert_refused("EG_NATIVE_OUTCOME_INVALID", record, late | {"outcome": "DELIVERED"})
        self.assertEqual("SENT", record(late)["outcome"])
        self.assertEqual("REPLAY", record(late)["outcome"])
        self.assert_refused("EG_NATIVE_NOTIFICATION_CONFLICT", record, late | {"message_id": "MSG2"})


    def test_an_answer_from_n8n_never_settles_an_old_gmail_draft(self) -> None:
        self.acquire()
        nid = self.drive_until_notification()["notification_id"]
        with notify.NotificationStore(notify.store_path(self.cfg)) as store, store.write() as connection:
            connection.execute("UPDATE notification SET state='UNKNOWN', draft_id='GMAILDRAFT1' WHERE notification_id=?", (nid,))
        answer = {"transport": notify.TRANSPORT_N8N, "outcome": "SENT", "draft_id": "GMAILDRAFT1", "message_id": "MSG1"}
        self.assert_refused("EG_NATIVE_TRANSPORT_MISMATCH", self.notify,
                            lambda store: notify.record(store, nid, answer, self.now_iso()))


class FailureNotificationTests(NativeBridgeBase):
    def test_portal_failure_is_notified_once_per_incident(self) -> None:
        failing = {EB: FailingAdapter(), TN: self.adapters()[TN]}
        self.assertEqual("PORTAL_ACQUISITION_FAILED", self.acquire(failing)["acquisition"][EB]["status"])
        self.host.drain()
        self.assertEqual(1, len(self.n8n.failures()))
        self.assertIn("EB Bill needs attention", self.n8n.failures()[0]["subject"])
        self.acquire({EB: FailingAdapter(), TN: self.portal[TN]})
        self.host.drain()
        self.assertEqual(1, len(self.n8n.failures()))
        self.acquire(self.adapters())
        self.host.drain()
        self.acquire({EB: FailingAdapter(), TN: self.portal[TN]})
        self.host.drain()
        self.assertEqual(2, len(self.n8n.failures()))

    def test_drive_hold_is_notified_once_with_non_sensitive_content(self) -> None:
        self.acquire()
        step = self.next()
        for _ in range(2):
            self.n8n.put(step["display_filename"], b"x")
        held = self.host.drive_step(step)
        self.assertEqual(("HOLD", "EG_NATIVE_DRIVE_NAME_OCCUPIED"), (held["outcome"], held["support_ref"]))
        self.host.drain()
        self.acquire()
        self.host.drain()
        (failure,) = self.n8n.failures()
        self.assertIn("EG_NATIVE_DRIVE_NAME_OCCUPIED", failure["subject"])
        self.assertNotIn(step["display_filename"], failure["subject"] + failure["body"])
        self.assertNotIn("drive.google.com", failure["body"])
        other = TN if step["stream"] == EB else EB
        self.assertEqual("DRAINED", self.status()["streams"][other]["state"])
        self.assertEqual(1, len(self.n8n.successes()))

    def test_an_upload_that_never_arrives_blocks_only_its_stream_and_is_notified(self) -> None:
        self.acquire()
        step = self.next()
        self.n8n.never_synced.add(step["display_filename"])
        self.assertEqual("SEALED", self.host.seal(step["intent_id"])["outcome"])
        self.host.drain()
        self.assertEqual("UNKNOWN", self.intent_state(step["intent_id"]))
        self.assert_held(step["stream"], "EG_V4_DISPATCH_OUTCOME_UNKNOWN")
        self.assertEqual("DRAINED", self.status()["streams"][TN if step["stream"] == EB else EB]["state"])
        (failure,) = self.n8n.failures()
        self.assertIn("DRIVE_UPLOAD_UNKNOWN", failure["body"])


class FlatFolderTests(NativeBridgeBase):
    """Both streams upload directly into one existing folder (Web #226:6168238127)."""

    def test_an_identical_file_already_filed_by_hand_is_adopted_without_a_second_upload(self) -> None:
        manual = self.n8n.file_by_hand(EB_SEP, pdf("EB_BILL EB Invoice 0002.pdf"))
        self.acquire()
        self.host.drain()
        self.assertEqual(2, len(self.n8n.cloud))
        self.assertEqual(f"gdrive:{manual}", self.status()["streams"][EB]["invoices"][0]["drive_upload"]["receipt"])
        eb_success = [m for m in self.n8n.successes() if "EB Bill" in m["subject"]][0]
        self.assertIn(f"https://drive.google.com/file/d/{manual}/view", eb_success["body"])

    def test_a_different_file_with_the_same_name_is_never_overwritten_or_duplicated(self) -> None:
        genuine = pdf("EB_BILL EB Invoice 0002.pdf")
        for label, foreign in (("another bill", pdf("someone else's bill")), ("same size", other_bytes(genuine))):
            with self.subTest(content=label):
                self.restart()
                self.n8n.file_by_hand(EB_SEP, foreign)
                self.acquire()
                self.host.drain()
                self.assertEqual(foreign, self.n8n.named(EB_SEP)["bytes"])
                self.assertEqual(foreign, (self.sync_dir / EB_SEP).read_bytes())
                self.assertEqual({EB_SEP, TN_SEP}, set(self.n8n.names()))
                self.assert_held(EB, "EG_NATIVE_DRIVE_NAME_OCCUPIED")
                self.assertEqual(1, len(self.n8n.failures()))
                self.assertEqual("DRAINED", self.status()["streams"][TN]["state"])

    def test_several_same_name_files_hold_even_if_one_is_identical(self) -> None:
        self.n8n.put(EB_SEP, pdf("EB_BILL EB Invoice 0002.pdf"))
        self.n8n.put(EB_SEP, pdf("another copy"))
        self.acquire()
        self.host.drain()
        self.assert_held(EB, "EG_NATIVE_DRIVE_NAME_OCCUPIED")
        self.assertEqual("HOLD", self.status()["streams"][EB]["invoices"][0]["drive_upload"]["state"])

    def test_the_same_source_name_on_both_streams_gets_two_distinct_names_in_the_flat_folder(self) -> None:
        # The stream label in the display name keeps the two streams apart in one flat folder.
        self.acquire(self.adapters({EB: [("Invoice.pdf", "2026-09-01")], TN: [("Invoice.pdf", "2026-09-03")]}))
        self.host.drain()
        self.assertEqual({"SEP 2026 - EnergyGrid - EB Bill - Invoice.pdf", "SEP 2026 - EnergyGrid - Tenant Bill - Invoice.pdf"},
                         set(self.n8n.names()))
        self.assertEqual("DRAINED", self.status()["outcome"])
        self.assertEqual((2, 0), (len(self.n8n.successes()), len(self.n8n.failures())))

    def test_only_the_same_name_in_any_letter_case_occupies_the_name(self) -> None:
        for name, outcome in ((TN_SEP, "SEALED"), (EB_SEP.lower(), "RECONCILE")):
            with self.subTest(name=name):
                self.restart()
                self.acquire()
                intent = self.step_for(EB)["intent_id"]
                self.n8n.put(name, pdf(name))
                self.assertEqual(outcome, self.host.seal(intent)["outcome"])

    def test_adoption_requires_the_copy_in_the_synced_folder(self) -> None:
        self.n8n.put(EB_SEP, pdf("EB_BILL EB Invoice 0002.pdf"))  # in Drive, not yet shown on this PC
        self.acquire()
        intent = self.step_for(EB)["intent_id"]
        self.assertEqual("RECONCILE", self.host.seal(intent)["outcome"])
        self.assert_refused("EG_NATIVE_DRIVE_READBACK_REQUIRED", self.call, bridge.drive_adopt, intent,
                            {"listing_nonce": self.host.listing()})
        self.assertEqual("PENDING", self.intent_state(intent))

    def test_a_same_name_file_that_is_gone_again_is_not_adopted_and_the_bill_is_filed(self) -> None:
        by_hand = self.n8n.put(EB_SEP, pdf("EB_BILL EB Invoice 0002.pdf"))
        self.acquire()
        intent = self.step_for(EB)["intent_id"]
        self.assertEqual("RECONCILE", self.host.seal(intent)["outcome"])
        del self.n8n.cloud[by_hand]
        self.assert_refused("EG_DRIVE_REMOTE_FILE_NOT_LISTED", self.call, bridge.drive_adopt, intent,
                            {"listing_nonce": self.host.listing()})
        self.assertEqual("PENDING", self.intent_state(intent))
        self.host.drain()
        self.assertEqual({EB_SEP, TN_SEP}, set(self.n8n.names()))


class DriveSafetyTests(NativeBridgeBase):
    def seal_and_sync(self) -> dict:
        """The next bill is written and in Drive, and the run has recorded nothing of it yet."""
        self.acquire()
        step = self.next()
        self.assertEqual("SEALED", self.host.seal(step["intent_id"])["outcome"])
        self.n8n.sync()
        return step

    def test_crash_after_seal_becomes_unknown_is_never_resent_and_a_late_receipt_resolves_it(self) -> None:
        step = self.seal_and_sync()
        intent = step["intent_id"]
        later = self.next()
        self.assertEqual(1, later["recovered_unknown"])
        self.assertEqual("UNKNOWN", self.intent_state(intent))
        self.assertNotEqual(intent, later.get("intent_id"))
        self.assert_refused("EG_NATIVE_INTENT_NOT_PENDING", self.host.seal, intent)
        self.assertEqual("VERIFIED", self.host.record(intent)["outcome"])
        self.host.drive_step(later)
        self.host.drain()
        self.assertEqual(2, len(self.n8n.cloud))
        self.assertEqual("DRAINED", self.status()["outcome"])

    def test_an_upload_that_arrives_late_is_never_rewritten_and_is_recorded_by_a_later_run(self) -> None:
        self.acquire()
        step = self.next()
        self.host.seal(step["intent_id"])
        written = self.sync_dir / step["display_filename"]
        mtime = written.stat().st_mtime_ns
        self.assertEqual(1, self.next()["recovered_unknown"])
        self.host.drain()
        self.assertEqual("VERIFIED", self.intent_state(step["intent_id"]))
        self.assertEqual(mtime, written.stat().st_mtime_ns)
        self.assertEqual({EB_SEP, TN_SEP}, set(self.n8n.names()))
        self.assertEqual(2, self.dispatches()[0])

    def test_other_bytes_of_the_same_size_in_drive_are_held(self) -> None:
        step = self.seal_and_sync()
        row = self.n8n.named(step["display_filename"])
        row["bytes"] = other_bytes(row["bytes"])
        self.assertEqual("HOLD", self.host.record(step["intent_id"])["outcome"])
        self.host.drain()
        self.assertNotIn(step["display_filename"], " ".join(m["subject"] for m in self.n8n.successes()))
        self.assertEqual(1, len(self.n8n.failures()))

    def test_record_without_the_copy_in_the_synced_folder_is_refused_and_writes_nothing(self) -> None:
        step = self.seal_and_sync()
        (self.sync_dir / step["display_filename"]).unlink()
        self.assert_refused("EG_NATIVE_DRIVE_READBACK_REQUIRED", self.host.record, step["intent_id"])
        self.assertEqual("DISPATCHED", self.intent_state(step["intent_id"]))

    def test_any_other_detail_of_the_file_in_drive_is_rejected_and_held(self) -> None:
        for change in ({"parents": [FLAT, "FOLDER_SOMEWHERE_ELSE_01"]}, {"name": EB_SEP.upper()}, {"shortcut": True},
                       {"mimeType": "application/vnd.google-apps.document"}, {"bytes": b"1"}):
            with self.subTest(change=list(change)):
                self.restart()
                step = self.seal_and_sync()
                self.assertEqual(EB_SEP, step["display_filename"])
                self.n8n.named(EB_SEP).update(change)
                result = self.host.record(step["intent_id"])
                self.assertEqual(("HOLD", "EG_DRIVE_REMOTE_MISMATCH"), (result["outcome"], result["support_ref"]))

    def test_two_files_with_the_name_after_the_upload_are_refused_and_nothing_is_recorded(self) -> None:
        step = self.seal_and_sync()
        self.n8n.put(step["display_filename"], pdf("a second one"))
        self.assert_refused("EG_DRIVE_REMOTE_NAME_NOT_UNIQUE", self.host.record, step["intent_id"])
        self.assertEqual("DISPATCHED", self.intent_state(step["intent_id"]))

    def test_a_wrong_file_found_after_a_crash_is_held_and_never_taken_for_the_bill(self) -> None:
        step = self.seal_and_sync()
        self.next()
        self.assertEqual("UNKNOWN", self.intent_state(step["intent_id"]))
        row = self.n8n.named(step["display_filename"])
        row["bytes"] = other_bytes(row["bytes"])
        self.assertEqual("HOLD", self.host.record(step["intent_id"])["outcome"])
        self.assert_held(step["stream"], "EG_V4_LATE_OUTCOME_CONFLICT")
        self.assertEqual(1, self.dispatches()[0])

    def test_a_listing_from_before_the_upload_is_no_proof_of_it(self) -> None:
        self.acquire()
        intent, early = self.next()["intent_id"], self.host.listing()
        self.assertEqual("SEALED", self.host.seal(intent)["outcome"])
        self.n8n.sync()
        self.assert_refused("EG_DRIVE_LISTING_BEFORE_SEAL", self.call, bridge.drive_record, intent,
                            {"outcome": "CREATED", "listing_nonce": early})
        self.assertEqual("DISPATCHED", self.intent_state(intent))

    def test_only_a_created_file_is_recorded(self) -> None:
        """The Core writes the file itself, so there is no refused or lost upload call to report."""
        step = self.seal_and_sync()
        for outcome in ("DENIED", "ERROR", "NO_RESPONSE"):
            with self.subTest(outcome=outcome):
                self.assert_refused("EG_DRIVE_REMOTE_OUTCOME_INVALID", self.call, bridge.drive_record, step["intent_id"],
                                    {"outcome": outcome, "listing_nonce": self.host.listing()})
        self.assertEqual("DISPATCHED", self.intent_state(step["intent_id"]))

    def test_two_runs_racing_the_same_step_seal_once(self) -> None:
        self.acquire()
        intent, evidence = self.next()["intent_id"], {"listing_nonce": self.host.listing()}
        self.assertEqual("SEALED", self.call(bridge.drive_seal, intent, evidence)["outcome"])
        self.assert_refused("EG_NATIVE_INTENT_NOT_PENDING", self.call, bridge.drive_seal, intent, evidence)
        self.assertEqual((1, 0), self.dispatches())

    def test_a_seal_needs_a_fresh_listing_that_this_core_recorded(self) -> None:
        self.acquire()
        step = self.next()
        old = self.host.listing()
        self.clock += bridge.LISTING_FRESH_MS + 1000
        told_by_a_host = {"folder_id": FLAT, "title": step["display_filename"], "query": "q", "complete": True, "matches": []}
        for evidence, support_ref in (
            ({}, "EG_DRIVE_REMOTE_VERIFY_REQUIRED"),
            (told_by_a_host, "EG_DRIVE_REMOTE_VERIFY_REQUIRED"),
            (told_by_a_host | {"listing_nonce": self.host.listing()}, "EG_DRIVE_REMOTE_VERIFY_REQUIRED"),
            ({"listing_nonce": "0" * 32}, "EG_DRIVE_LISTING_UNKNOWN"),
            ({"listing_nonce": None}, "EG_DRIVE_LISTING_UNKNOWN"),
            ({"listing_nonce": old}, "EG_DRIVE_LISTING_STALE"),
        ):
            with self.subTest(support_ref=support_ref, keys=sorted(evidence)):
                self.assert_refused(support_ref, self.call, bridge.drive_seal, step["intent_id"], evidence)
        self.assertEqual((0, 0), self.dispatches())
        self.assertEqual([], list(self.sync_dir.iterdir()))

    def test_tampered_archive_holds_before_any_seal(self) -> None:
        self.acquire()
        with StateV4Store(self.db) as state:
            invoice = state.invoices_for_stream(EB)[0]
        (self.cfg.archive_root / invoice["archive_relpath"]).write_bytes(pdf("tampered"))
        self.host.drain()
        self.assert_held(EB, "EG_V4_ARCHIVE_IDENTITY_CHANGED")
        self.assertEqual("DRAINED", self.status()["streams"][TN]["state"])

    def test_a_different_file_in_the_synced_folder_is_never_overwritten(self) -> None:
        self.acquire()
        step = self.next()
        target = self.sync_dir / step["display_filename"]
        target.write_bytes(b"another bill")
        held = self.host.seal(step["intent_id"])
        self.assertEqual(("HOLD", "EG_NATIVE_DRIVE_NAME_OCCUPIED"), (held["outcome"], held["support_ref"]))
        self.assertEqual(b"another bill", target.read_bytes())


def make_junction(link: Path, target: Path) -> bool:
    """Create a Windows directory junction (no elevation needed). False where unsupported."""
    import os
    import subprocess

    if os.name != "nt":
        return False
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
    return result.returncode == 0


class JunctionSafetyTests(NativeBridgeBase):
    """O1: a reparse point in a private path is refused at config load and HOLDs at send time."""

    def test_config_refuses_a_junction_in_a_private_path(self) -> None:
        target = self.root / "real-outbox"
        target.mkdir()
        if not make_junction(self.root / "junction-outbox", target):
            self.skipTest("directory junctions are unavailable on this host")
        raw = ConfigTests().raw(self.root)
        raw["outbox_root"] = str(self.root / "junction-outbox" / "o")
        with self.assertRaises(ConfigError):
            bridge.load_native_config(raw, checkout_root=REPO_ROOT)

    def test_a_junction_planted_in_the_archive_after_admission_holds_only_that_stream(self) -> None:
        self.acquire()
        with StateV4Store(self.db) as state:
            invoice = state.invoices_for_stream(EB)[0]
        folder = (self.cfg.archive_root / invoice["archive_relpath"]).parent
        moved = self.root / "moved-eb"
        folder.rename(moved)
        if not make_junction(folder, moved):
            self.skipTest("directory junctions are unavailable on this host")
        self.host.drain()
        self.assert_held(EB, "EG_V4_ARCHIVE_UNREADABLE")
        self.assertEqual("DRAINED", self.status()["streams"][TN]["state"])
        self.assertEqual([TN_SEP], self.n8n.names())


class EffectCeilingTests(NativeBridgeBase):
    ceilings = (1, 1)

    def test_drive_ceiling_never_starves_notifications_and_seal_at_ceiling_is_refused(self) -> None:
        self.acquire()
        steps = self.host.drain()
        self.assertEqual(["SEALED", "VERIFIED", "SENT", "CEILING_REACHED"], [row["outcome"] for row in steps])
        self.assertEqual((1, 1), self.dispatches())
        # P-4: a stream held back by the ceiling is reported BLOCKED with the ceiling reference, not PENDING.
        (capped,) = [stream for stream, row in self.status()["streams"].items()
                     if (row["state"], row["support_ref"]) == ("BLOCKED", "EG_NATIVE_EFFECT_CEILING_REACHED")]
        with StateV4Store(self.db) as state:
            invoice = state.invoices_for_stream(capped)[0]
            intent = state.intents_for_invoice(invoice["invoice_key"])["DRIVE_UPLOAD"]
        self.assert_refused("EG_NATIVE_EFFECT_CEILING_REACHED", self.host.seal, intent["intent_id"])


class ZeroCeilingTests(NativeBridgeBase):
    ceilings = (0, 0)

    def test_zero_ceiling_plans_nothing_and_seals_nothing(self) -> None:
        self.acquire()
        step = self.next()
        self.assertEqual(("CEILING_REACHED", 0), (step["outcome"], step["exit_code"]))
        self.assertEqual((0, 0), self.dispatches())


class GmailSealCeilingTests(NativeBridgeBase):
    ceilings = (4, 1)

    def test_a_notification_seal_at_the_email_ceiling_is_refused(self) -> None:
        self.acquire()
        self.host.drain()
        self.assertEqual(1, len(self.n8n.sent))
        (pending,) = self.notify(lambda store: store.rows("state='PENDING'"))
        self.assert_refused("EG_NATIVE_EFFECT_CEILING_REACHED", self.host.notify_step, pending)
        self.assertEqual(1, len(self.n8n.sent))


class GmailCeilingTests(NativeBridgeBase):
    ceilings = (4, 0)

    def test_email_ceiling_never_blocks_drive_success(self) -> None:
        self.acquire()
        steps = self.host.drain()
        self.assertEqual("NOTIFY_CEILING_REACHED", steps[-1]["outcome"])
        self.assertEqual("DRAINED", self.status()["outcome"])
        self.assertEqual((2, 0), self.dispatches())


class ReviewFindingTests(NativeBridgeBase):
    def test_status_shows_no_receipt_for_a_held_intent(self) -> None:
        self.acquire()
        step = self.next()
        self.host.seal(step["intent_id"])
        self.n8n.sync()
        row = self.n8n.named(step["display_filename"])
        genuine, row["bytes"] = row["bytes"], b"%PDF-1.4 something else"
        self.assertEqual("HOLD", self.host.record(step["intent_id"])["outcome"])
        row["bytes"] = genuine
        self.host.record(step["intent_id"])
        self.assertEqual("HOLD", self.intent_state(step["intent_id"]))
        invoice = self.status()["streams"][step["stream"]]["invoices"][0]
        self.assertEqual(("HOLD", None), (invoice["drive_upload"]["state"], invoice["drive_upload"]["receipt"]))

    def test_a_display_name_with_an_apostrophe_runs_end_to_end(self) -> None:
        self.acquire(self.adapters({EB: [("O'Brien EB Invoice.pdf", "2026-09-01")], TN: []}))
        self.host.drain()
        self.assertEqual(["SEP 2026 - EnergyGrid - EB Bill - O'Brien EB Invoice.pdf"], self.n8n.names())
        self.assertEqual("DRAINED", self.status()["outcome"])

    def test_synthetic_fixture_refuses_path_like_filenames(self) -> None:
        for name in ("../escape.pdf", "sub/dir.pdf", "..", ""):
            with self.subTest(name=name), self.assertRaises(ConfigError):
                bridge.write_synthetic_fixture(self.root / "portal-x", {EB: [(name, "2026-09-01")]})


class NamedArchiveTests(NativeBridgeBase):
    """Owner requirement: the user-facing archive and Drive use `MMM YYYY - EnergyGrid - <stream> - <original>.pdf`."""

    def named(self, stream: str, name: str) -> Path:
        return self.cfg.named_archive_root / bridge.STREAM_LABELS[stream] / name

    def test_user_facing_archive_uses_the_display_name_and_internal_identity_stays_date_only(self) -> None:
        acquired = self.acquire()
        self.assertEqual({EB: ["PRESENT"], TN: ["PRESENT"]},
                         {k: [row["named_archive"] for row in v] for k, v in acquired["named_archive"].items()})
        self.host.drain()
        for stream, original, day in ((EB, "EB Invoice 0002.pdf", "2026-09-01"), (TN, "TN Invoice 0002.pdf", "2026-09-03")):
            with self.subTest(stream=stream):
                named = self.named(stream, f"SEP 2026 - EnergyGrid - {bridge.STREAM_LABELS[stream]} - {original}")
                self.assertEqual(pdf(f"{stream} {original}"), named.read_bytes())
                self.assertEqual([named.name], [item.name for item in named.parent.iterdir()])
                internal = self.cfg.archive_root / bridge.STREAM_LABELS[stream] / f"{day}.pdf"
                self.assertEqual(named.read_bytes(), internal.read_bytes())
        self.assertEqual({EB_SEP, TN_SEP}, set(self.n8n.names()))
        self.assertEqual(["PRESENT"], [row["named_archive"] for row in self.status()["streams"][EB]["invoices"]])

    def test_existing_identical_copy_is_kept_and_never_rewritten(self) -> None:
        target = self.named(EB, EB_SEP)
        target.parent.mkdir(parents=True)
        target.write_bytes(pdf("EB_BILL EB Invoice 0002.pdf"))
        before = target.stat().st_mtime_ns
        self.acquire()
        self.host.drain()
        self.assertEqual(before, target.stat().st_mtime_ns)
        self.assertEqual(2, len(self.n8n.cloud))

    def test_a_different_file_at_the_name_holds_that_invoice_and_is_never_overwritten(self) -> None:
        target = self.named(EB, EB_SEP)
        target.parent.mkdir(parents=True)
        target.write_bytes(b"someone else's file")
        acquired = self.acquire()
        self.assertEqual(("HOLD", "EG_NATIVE_NAMED_ARCHIVE_CONFLICT"),
                         (acquired["named_archive"][EB][0]["named_archive"], acquired["named_archive"][EB][0]["support_ref"]))
        self.host.drain()
        self.assertEqual(b"someone else's file", target.read_bytes())
        self.assert_held(EB, "EG_NATIVE_NAMED_ARCHIVE_CONFLICT")
        self.assertEqual("DRAINED", self.status()["streams"][TN]["state"])
        self.assertEqual([TN_SEP], self.n8n.names())

    def test_a_removed_copy_is_republished_before_the_drive_step(self) -> None:
        self.acquire()
        self.named(EB, EB_SEP).unlink()
        self.host.drain()
        self.assertTrue(self.named(EB, EB_SEP).is_file())
        self.assertEqual(2, len(self.n8n.cloud))

    def test_a_transient_publication_failure_is_a_retry_with_no_seal(self) -> None:
        from unittest import mock

        with mock.patch("energygrid_bill_downloader.publication.publish_no_replace", side_effect=OSError("disk")):
            acquired = self.acquire()
            self.assertEqual("UNAVAILABLE", acquired["named_archive"][EB][0]["named_archive"])
            step = self.next()
            self.assertEqual(("RETRY_LATER", 10, "EG_NATIVE_NAMED_ARCHIVE_UNAVAILABLE"),
                             (step["outcome"], step["exit_code"], step["support_ref"]))
            self.assertEqual("PENDING", self.intent_state(step["intent_id"]))
        self.assertEqual((0, 0), self.dispatches())
        self.assertEqual([], list(self.cfg.named_archive_root.rglob("*.tmp")))
        self.host.drain()
        self.assertEqual(2, len(self.n8n.cloud))

    def test_seal_and_adoption_require_the_named_copy(self) -> None:
        from unittest import mock

        for by_hand in (False, True):
            with self.subTest(by_hand=by_hand):
                self.restart()
                self.acquire()
                step = self.next()
                if by_hand:
                    self.n8n.file_by_hand(EB_SEP, pdf("EB_BILL EB Invoice 0002.pdf"))
                self.named(step["stream"], step["display_filename"]).unlink()
                with mock.patch("energygrid_bill_downloader.publication.publish_no_replace", side_effect=OSError("disk")):
                    self.assert_refused("EG_NATIVE_NAMED_ARCHIVE_UNAVAILABLE", self.call,
                                        bridge.drive_adopt if by_hand else bridge.drive_seal, step["intent_id"],
                                        {"listing_nonce": self.host.listing()})
                self.assertEqual(("PENDING", (0, 0)), (self.intent_state(step["intent_id"]), self.dispatches()))


class LeaseTests(NativeBridgeBase):
    def test_a_live_lease_held_by_another_session_refuses_with_no_mutation(self) -> None:
        self.acquire()
        with StateV4Store(self.db) as other:
            other.acquire_lease("another-session", now_ms=self.clock + 5000, ttl_ms=600_000)
            with self.assertRaises(OfflineV4Error) as held:
                self.next()
            self.assertEqual("EG_V4_LEASE_HELD", held.exception.support_ref)
            self.assertEqual(10, held.exception.exit_code)
            other.release_lease("another-session")


class PredecessorCutoverTests(NativeBridgeBase):
    def prepare_database(self) -> None:
        from test_state_v4 import build_predecessor_v3

        build_predecessor_v3(self.db, self.cfg.archive_root, {EB: "ADOPTABLE", TN: "DELIVERED"})
        migrate_state_database_v4(self.db, apply=True)

    def test_v3_archived_undelivered_latest_is_adopted_without_fetch_and_uploaded_once(self) -> None:
        from energygrid_bill_downloader.invoice import Stream
        from test_state_v4 import LATEST_SOURCE, predecessor_pdf

        adapters = {}
        for stream in (EB, TN):
            name, day = LATEST_SOURCE[stream]
            adapters[stream] = SyntheticAdapter(snapshot(Stream(stream), (candidate(Stream(stream), name=name, invoice_date=day),)),
                                                {name: predecessor_pdf(name)})
        result = self.acquire(adapters)
        self.assertEqual("ADOPTED", result["acquisition"][EB]["predecessor"])
        self.assertEqual("PREDECESSOR_DELIVERED", result["acquisition"][TN]["status"])
        self.assertEqual([], adapters[EB].acquire_calls + adapters[TN].acquire_calls)
        self.host.drain()
        filed = "SEP 2026 - EnergyGrid - EB Bill - Invoice EB Sep.pdf"
        self.assertEqual([filed], self.n8n.names())
        self.assertEqual(1, len(self.n8n.successes()))
        named = self.cfg.named_archive_root / "EB Bill" / filed
        self.assertEqual(predecessor_pdf("Invoice EB Sep.pdf"), named.read_bytes())
        self.assertEqual("IDLE", self.next()["outcome"])


class ConfigTests(unittest.TestCase):
    def raw(self, root: Path) -> dict:
        return {
            "schema": bridge.NATIVE_CONFIG_SCHEMA, "mode": bridge.MODE_UAT_SYNTHETIC,
            "state_path": str(root / "s.sqlite"), "archive_root": str(root / "a"),
            "named_archive_root": str(root / "n"), "temp_root": str(root / "t"),
            "outbox_root": str(root / "o"), "synthetic_root": str(root / "p"),
            "drive": {"account": "uat@example.com", "mode": "LOCAL_SYNC", "parent_folder_id": FLAT,
                      "year_folder_path": "{YYYY}", "synced_parent_folder": str(root / "sync"),
                      "bills_in_parent_until_year": "2026"},
            "gmail": {"account": SENDER, "to": [RECIPIENT], "subject_prefix": "EnergyGrid", "attach_pdf": False},
            "effect_ceiling": {"drive_uploads": 2, "gmail_sends": 2},
        }

    def test_valid_flat_config_loads_and_repr_hides_private_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cfg = bridge.load_native_config(self.raw(Path(directory)), checkout_root=REPO_ROOT)
        self.assertEqual((RECIPIENT,), cfg.gmail.to)
        for secret in (RECIPIENT, SENDER, FLAT):
            self.assertNotIn(secret, repr(cfg))

    def test_the_way_down_to_the_year_folder_follows_the_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bill = {"invoice_date": "2027-01-01", "display_filename": "JAN 2027 - x.pdf"}
            for way, until, expected in (
                    ("{YYYY}", "2026", ("sync", "2027")), ("{YYYY}/Made-up Bills", None, ("sync", "2027", "Made-up Bills")),
                    ("Bills {YYYY}/{YYYY}", "2026", ("sync", "Bills 2027", "2027")), ("{YYYY}", "2027", ("sync",)),
                    ("{YYYY}", "2028", ("sync",))):
                raw = self.raw(root)
                raw["drive"].update(year_folder_path=way, bills_in_parent_until_year=until)
                cfg = bridge.load_native_config(raw, checkout_root=REPO_ROOT)
                with self.subTest(way=way, until=until):
                    self.assertEqual(root.joinpath(*expected, bill["display_filename"]), bridge.sync_path(cfg, bill))

    def test_committed_example_config_loads(self) -> None:
        example = REPO_ROOT / "energygrid-bill-downloader" / "config" / "energygrid.native_uat.example.json"
        cfg = bridge.load_native_config(json.loads(example.read_text(encoding="utf-8")), checkout_root=REPO_ROOT)
        self.assertEqual(bridge.MODE_UAT_SYNTHETIC, cfg.mode)

    def test_invalid_configs_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cases = {
                "production mode": lambda r: r.update(mode="PRODUCTION"),
                "extra key": lambda r: r.update(extra=1),
                "missing key": lambda r: r.pop("effect_ceiling"),
                "inside checkout": lambda r: r.update(outbox_root=str(REPO_ROOT / "energygrid-bill-downloader" / "x")),
                "unc path": lambda r: r.update(archive_root="\\\\server\\share\\archive"),
                "relative path": lambda r: r.update(temp_root="temp"),
                "bad recipient": lambda r: r["gmail"].update(to=["not-an-email"]),
                "no recipients": lambda r: r["gmail"].update(to=[]),
                "two recipients": lambda r: r["gmail"].update(to=[RECIPIENT, "other@example.com"]),
                "old template keys": lambda r: r["gmail"].update(subject_template="x"),
                "attach not bool": lambda r: r["gmail"].update(attach_pdf="yes"),
                "attach pdf": lambda r: r["gmail"].update(attach_pdf=True),
                "attach missing": lambda r: r["gmail"].pop("attach_pdf"),
                "bad drive account": lambda r: r["drive"].update(account="nobody"),
                "empty prefix": lambda r: r["gmail"].update(subject_prefix=""),
                "ceiling too high": lambda r: r["effect_ceiling"].update(drive_uploads=21),
                "ceiling not int": lambda r: r["effect_ceiling"].update(gmail_sends=True),
                "portal key in synthetic mode": lambda r: r.update(portal_config_path=str(root / "c.json")),
                "named root missing": lambda r: r.pop("named_archive_root"),
                "drive mode missing": lambda r: r["drive"].pop("mode"),
                "unknown drive mode": lambda r: r["drive"].update(mode="SMTP"),
                "direct upload": lambda r: r["drive"].update(mode="NATIVE_UPLOAD"),
                "the settings before the year folders": lambda r: r.update(drive={
                    "account": "uat@example.com", "mode": "LOCAL_SYNC", "folder_ids": {EB: FLAT, TN: FLAT},
                    "sync_folders": {EB: str(root / "sync"), TN: str(root / "sync")}}),
                "no synced parent folder": lambda r: r["drive"].pop("synced_parent_folder"),
                "no word on the bills in the parent folder": lambda r: r["drive"].pop("bills_in_parent_until_year"),
                "parent folder not an id": lambda r: r["drive"].update(parent_folder_id="My Drive/Bills"),
                "synced parent in the checkout": lambda r: r["drive"].update(synced_parent_folder=str(REPO_ROOT / "x")),
                **{f"bills in the parent folder until {year!r}": lambda r, year=year: r["drive"].update(
                    bills_in_parent_until_year=year) for year in (2026, "", "26", "1999", "2026 ", "2026-12", "null", ["2026"], True)},
                **{f"way down {way!r}": lambda r, way=way: r["drive"].update(year_folder_path=way) for way in (
                    "", None, 2027, "2027", "Bills", "/{YYYY}", "{YYYY}/", "{YYYY}//Bills", "../{YYYY}", "{YYYY}/..",
                    "{YYYY}/.", "{YYYY}\\Bills", "C:/{YYYY}", "{YYYY} ", "{YYYY}.", "{YYYY}/Bills.", "{YYYY}/*",
                    "{YYYY}/a/b/c/d", "{YYYY}/" + "x" * 120, "{yyyy}")},
                "named root equals archive": lambda r: r.update(named_archive_root=r["archive_root"]),
                "named root inside archive": lambda r: r.update(named_archive_root=str(Path(r["archive_root"]) / "x")),
                "archive inside named root": lambda r: r.update(archive_root=str(Path(r["named_archive_root"]) / "x")),
            }
            for name, change in cases.items():
                raw = json.loads(json.dumps(self.raw(root)))
                change(raw)
                with self.subTest(case=name), self.assertRaises(ConfigError):
                    bridge.load_native_config(raw, checkout_root=REPO_ROOT)


def run_cli(*argv: str) -> tuple[int, dict, str]:
    """The program itself: its exit code, its one result line and what it printed."""
    import contextlib
    import io

    from energygrid_bill_downloader import native_cli

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = native_cli.main(list(argv))
    return code, json.loads(out.getvalue()), out.getvalue()


class CliSafetyTests(unittest.TestCase):
    def write_config(self, root: Path) -> Path:
        path = root / "native.json"
        path.write_text(json.dumps(ConfigTests().raw(root)), encoding="utf-8")
        return path

    def test_init_uat_refuses_a_non_empty_outbox(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.write_config(root)
            (root / "o").mkdir()
            (root / "o" / "stale-evidence.json").write_text("{}")
            code, result, _ = run_cli("init-uat", "--config", str(config))
            self.assertEqual((64, "EG_NATIVE_UAT_DIRECTORY_NOT_EMPTY"), (code, result["support_ref"]))
            self.assertFalse((root / "s.sqlite").exists())

    def test_unexpected_failure_is_closed_json_never_a_traceback(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.write_config(root)
            with mock.patch("energygrid_bill_downloader.native_cli._dispatch",
                            side_effect=FileExistsError(str(root / "secret-path.json"))):
                code, result, printed = run_cli("status", "--config", str(config))
        self.assertEqual((20, "FAILED", "EG_NATIVE_UNEXPECTED_FAILURE"), (code, result["outcome"], result["support_ref"]))
        self.assertNotIn("secret-path", printed)

    def test_checkout_roots_include_the_main_checkout_of_a_worktree(self) -> None:
        from energygrid_bill_downloader import native_cli

        with tempfile.TemporaryDirectory() as directory:
            main = Path(directory) / "main"
            worktree = main / ".claude" / "worktrees" / "w1"
            (main / ".git" / "worktrees" / "w1").mkdir(parents=True)
            worktree.mkdir(parents=True)
            (worktree / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'w1'}\n", encoding="utf-8")
            self.assertEqual((worktree, main), native_cli.checkout_roots(worktree))
            raw = ConfigTests().raw(Path(directory) / "outside")
            raw["state_path"] = str(main / "private" / "s.sqlite")
            with self.assertRaises(ConfigError):
                bridge.load_native_config(raw, checkout_root=native_cli.checkout_roots(worktree))


class SingleStreamPortalTests(unittest.TestCase):
    """The installed host's single-stream direct-HTTP config: EB Bill bound, Tenant Bill unbound."""

    def config(self, root: Path) -> bridge.NativeConfig:
        portal = root / "portal.json"
        portal.write_text(json.dumps({
            "source": "direct_http",
            "direct_http": {"list_url": "https://portal.invalid/list", "fetch_url": "https://portal.invalid/fetch",
                            "tenant_id": "SYNTHETIC-TENANT"},
            "archive_root": str(root / "v1" / "archive"), "state_path": str(root / "v1" / "state" / "v1.sqlite"),
            "temp_root": str(root / "v1" / "temp"), "log_root": str(root / "v1" / "logs"),
            "browser_cache_path": str(root / "v1" / "cache"), "timeout_seconds": 30, "max_attempts": 2,
            "inventory_safety_ceiling": 200,
        }), encoding="utf-8")
        raw = ConfigTests().raw(root)
        raw.pop("synthetic_root")
        raw.update(mode=bridge.MODE_UAT_PORTAL, portal_config_path=str(portal))
        return bridge.load_native_config(raw, checkout_root=REPO_ROOT)

    def test_eb_bill_gets_the_reviewed_direct_http_adapter_and_tenant_stays_unbound(self) -> None:
        from energygrid_bill_downloader import native_cli
        from energygrid_bill_downloader.invoice import DirectHttpAdapter

        with tempfile.TemporaryDirectory() as directory:
            cfg = self.config(Path(directory))
            adapters = native_cli._adapters(cfg)
            self.assertEqual(["EB_BILL"], list(adapters))
            self.assertIsInstance(adapters["EB_BILL"], DirectHttpAdapter)
            entries = native_cli._stream_entries(cfg)
            self.assertEqual(("BOUND", "UNBOUND"), (entries["EB_BILL"].admission, entries["TENANT_BILL"].admission))
            self.assertEqual(native_cli.SINGLE_STREAM_NAMESPACE, entries["EB_BILL"].source_namespace)

    def test_init_uat_builds_an_isolated_database_for_the_single_stream_portal(self) -> None:
        from energygrid_bill_downloader import native_cli

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg = self.config(root)
            result = native_cli._init_uat(cfg, None)
            self.assertEqual("INITIALISED", result["outcome"])
            with StateV4Store(cfg.state_path) as state:
                self.assertEqual([], state.invoices_for_stream(EB))


class TenantBindingTests(unittest.TestCase):
    """The optional private Tenant source binds Tenant Bill next to the single-stream EB config."""

    def config(self, root: Path, *, tenant_path: str | None = None) -> bridge.NativeConfig:
        browser = root / "browser.json"
        browser.write_text(json.dumps({
            "portal_url": "https://portal.invalid/", "account_identity": "synthetic",
            "archive_root": str(root / "v1" / "archive"), "state_path": str(root / "v1" / "state" / "v1.sqlite"),
            "temp_root": str(root / "v1" / "temp"), "log_root": str(root / "v1" / "logs"),
            "browser_cache_path": str(root / "v1" / "cache"), "timeout_seconds": 30, "max_attempts": 2,
            "inventory_safety_ceiling": 200,
        }), encoding="utf-8")
        tenant_config = root / "tenant.json"
        tenant_config.write_text(json.dumps({
            "schema": "energygrid.tenant.v1", "login_url": "https://login.invalid/login",
            "list_url": "https://service.invalid/list", "portal_type": "synthetic-portal",
            "list_body": {"svcClaimDto": {"user_id": 1, "username": "synthetic", "role_id": 2},
                          "request": {"item_kind": "bill", "filter_value_info": {"tenant_id": "SYNTHETIC"}}},
            "service_headers": {}, "render_request_path": "/synthetic/bill", "credential_path": str(root / "cred.clixml"), "browser_config_path": str(browser),
        }), encoding="utf-8")
        raw = SingleStreamPortalTests().config(root)
        values = {name: getattr(raw, name) for name in raw.__dataclass_fields__}
        values["tenant_config_path"] = Path(tenant_path or tenant_config)
        return bridge.NativeConfig(**values)

    def test_the_tenant_source_binds_tenant_bill_without_touching_eb(self) -> None:
        from energygrid_bill_downloader import native_cli
        from energygrid_bill_downloader.invoice import DirectHttpAdapter
        from energygrid_bill_downloader.tenant_source import TenantBillAdapter

        with tempfile.TemporaryDirectory() as directory:
            cfg = self.config(Path(directory))
            adapters = native_cli._adapters(cfg)
            self.assertIsInstance(adapters["EB_BILL"], DirectHttpAdapter)
            self.assertIsInstance(adapters["TENANT_BILL"], TenantBillAdapter)
            # The legacy v2 stream table binds only DIRECT_HTTP_V1, so Tenant stays UNBOUND there (as on the
            # production state); the Core binds Tenant through tenant_config_path at acquire.
            entries = native_cli._stream_entries(cfg)
            self.assertEqual(("BOUND", "UNBOUND"), (entries["EB_BILL"].admission, entries["TENANT_BILL"].admission))

    def test_init_uat_builds_an_isolated_database_with_the_tenant_source_bound(self) -> None:
        from energygrid_bill_downloader import native_cli

        with tempfile.TemporaryDirectory() as directory:
            cfg = self.config(Path(directory))
            result = native_cli._init_uat(cfg, None)
            self.assertEqual("INITIALISED", result["outcome"])
            with StateV4Store(cfg.state_path) as state:
                self.assertEqual([], state.invoices_for_stream(EB))
                self.assertEqual([], state.invoices_for_stream(TN))

    def test_the_tenant_key_is_optional_and_private(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = ConfigTests().raw(root)
            raw.pop("synthetic_root")
            raw.update(mode=bridge.MODE_UAT_PORTAL, portal_config_path=str(root / "portal.json"))
            self.assertIsNone(bridge.load_native_config(dict(raw), checkout_root=REPO_ROOT).tenant_config_path)
            loaded = bridge.load_native_config(dict(raw, tenant_config_path=str(root / "t.json")), checkout_root=REPO_ROOT)
            self.assertEqual(root / "t.json", loaded.tenant_config_path)
            inside = str(REPO_ROOT / "tenant.json")
            with self.assertRaises(ConfigError):
                bridge.load_native_config(dict(raw, tenant_config_path=inside), checkout_root=REPO_ROOT)
            synthetic = ConfigTests().raw(root)
            with self.assertRaises(ConfigError):
                bridge.load_native_config(dict(synthetic, tenant_config_path=str(root / "t.json")), checkout_root=REPO_ROOT)


class BoundaryTests(unittest.TestCase):
    def test_bridge_modules_import_no_network_or_process_module(self) -> None:
        import ast

        for module in ("native_bridge.py", "native_notify.py"):
            source = (REPO_ROOT / "energygrid-bill-downloader" / "energygrid_bill_downloader" / module).read_text()
            modules = set()
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Import):
                    modules.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    modules.add(node.module.split(".")[0])
            with self.subTest(module=module):
                self.assertFalse(modules & {"socket", "urllib", "http", "subprocess", "smtplib", "requests", "ssl",
                                            "playwright", "googleapiclient"})

    def test_cli_refusal_output_is_closed_vocabulary(self) -> None:
        import contextlib
        import io

        from energygrid_bill_downloader import native_cli

        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "private-name-should-not-leak.json"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = native_cli.main(["status", "--config", str(missing)])
        self.assertEqual(64, code)
        printed = out.getvalue()
        self.assertNotIn("private-name-should-not-leak", printed)
        self.assertEqual("REFUSED", json.loads(printed)["outcome"])


if __name__ == "__main__":
    unittest.main()
