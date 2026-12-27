"""What the daily run does with the newest bill of each stream, through the call it really makes.

Every case runs `native_bridge.acquire`, which admits through `reconcile.admit_latest_offline_v4`:
a bill from before the switch is taken over once or held, a bill that cannot be admitted is reported
and never sent, and a session that lost its lease stops. Synthetic data only; no portal, Drive or email.
"""

from __future__ import annotations

from pathlib import Path

from energygrid_bill_downloader import native_bridge as bridge
from energygrid_bill_downloader.errors import OfflineV4Error
from energygrid_bill_downloader.invoice import Stream
from energygrid_bill_downloader.state import StateV4Store, migrate_state_database_v4, predecessor_digest
from fixtures.synthetic_dual_stream import SyntheticAdapter, candidate, snapshot
from test_native_bridge import EB, TN, FailingAdapter, NativeBridgeBase, pdf
from test_state_v4 import LATEST_SOURCE, build_predecessor_v3, predecessor_pdf

SEP_EB = "SEP 2026 - EnergyGrid - EB Bill - Invoice EB Sep.pdf"
SEP_TN = "SEP 2026 - EnergyGrid - Tenant Bill - Invoice TN Sep.pdf"
OCT_EB = "OCT 2026 - EnergyGrid - EB Bill - Invoice EB Oct.pdf"
OCTOBER = ("Invoice EB Oct.pdf", "2026-10-05")


class HookedAdapter(SyntheticAdapter):
    """A portal that runs `during` in the middle of a listing or a download."""

    def __init__(self, inventory, files, *, on_inventory=None, on_acquire=None) -> None:
        super().__init__(inventory, files)
        self._on_inventory, self._on_acquire = on_inventory, on_acquire

    def inventory(self, safety_ceiling: int):
        result = super().inventory(safety_ceiling)
        if self._on_inventory is not None:
            self._on_inventory()
        return result

    def acquire(self, item, destination: Path) -> str:
        result = super().acquire(item, destination)
        if self._on_acquire is not None:
            self._on_acquire()
        return result


class AdmissionBase(NativeBridgeBase):
    def portal_with(self, stream: str, *items: tuple[str, str], payload=pdf, **hooks) -> HookedAdapter:
        """A portal listing `items` as (file name, invoice date), each with its own bytes."""
        source = Stream(stream)
        listed = tuple(candidate(source, name=name, invoice_date=day) for name, day in items)
        files = {name: payload(name.encode("unicode_escape").decode("ascii")) for name, _day in items}
        return HookedAdapter(snapshot(source, listed), files, **hooks)

    def tenant(self) -> HookedAdapter:
        return self.portal_with(TN, ("Invoice TN.pdf", "2026-10-02"))

    def uploaded(self) -> list[str]:
        """File every admitted bill as the daily run would, then name what reached Drive."""
        self.host.drain()
        return self.n8n.names()

    def invoices(self, stream: str) -> list[dict]:
        with StateV4Store(self.db) as state:
            return state.invoices_for_stream(stream)

    def archived(self, day: str, folder: str = "EB Bill") -> Path:
        return self.cfg.archive_root / folder / f"{day}.pdf"

    def steal_lease(self) -> None:
        """Another session takes over after this run's lease has run out."""
        with StateV4Store(self.db) as other:
            other.acquire_lease("other-session", now_ms=self.clock + bridge.LEASE_TTL_MS + 1, ttl_ms=600_000)

    def assert_run_ends_on_the_lost_lease(self, adapters: dict) -> None:
        with self.assertRaises(OfflineV4Error) as caught:
            self.acquire(adapters)
        self.assertEqual("EG_V4_LEASE_LOST", caught.exception.support_ref)


class BillFromBeforeTheSwitchTests(AdmissionBase):
    """The stream's newest bill in the older state file: taken over once, or held; never sent when unsure."""

    scenarios = {EB: "ADOPTABLE", TN: "ADOPTABLE"}

    def prepare_database(self) -> None:
        build_predecessor_v3(self.db, self.cfg.archive_root, self.scenarios)
        migrate_state_database_v4(self.db, apply=True)

    def start_with(self, scenarios: dict) -> None:
        self.tearDown()
        self.scenarios = scenarios
        self.setUp()

    def latest(self, stream: str) -> HookedAdapter:
        return self.portal_with(stream, LATEST_SOURCE[stream], payload=predecessor_pdf)

    def assert_eb_held_unseen_and_tenant_filed(self, support_ref: str) -> None:
        before = predecessor_digest(self.db)
        eb = self.latest(EB)
        result = self.acquire({EB: eb, TN: self.latest(TN)})
        self.assertEqual({"status": "HOLD", "support_ref": support_ref, "predecessor": "HOLD"}, result["acquisition"][EB])
        self.assertEqual((0, []), (eb.inventory_calls, eb.acquire_calls), "a held stream is not even listed")
        self.assertEqual([], self.invoices(EB))
        self.assertEqual([SEP_TN], self.uploaded(), "the other stream goes on")
        self.assertEqual(before, predecessor_digest(self.db), "the older rows are never rewritten")

    def test_a_bill_with_an_unsettled_email_or_drive_filing_holds_its_stream(self) -> None:
        for scenario, support_ref in (
            ("DELIVERY_UNCERTAIN", "EG_V4_PREDECESSOR_DELIVERY_UNCERTAIN"),
            ("DELIVERY_REJECTED", "EG_V4_PREDECESSOR_DELIVERY_REJECTED"),
            ("DELIVERY_DISPATCHED", "EG_V4_PREDECESSOR_DELIVERY_DISPATCHED"),
            ("DRIVE_PARTIAL", "EG_V4_PREDECESSOR_DRIVE_PARTIAL"),
            ("DRIVE_VERIFIED_NOT_SENT", "EG_V4_PREDECESSOR_DRIVE_VERIFIED_NOT_SENT"),
            ("ARCHIVE_NOT_COMMITTED", "EG_V4_PREDECESSOR_ARCHIVE_NOT_COMMITTED"),
        ):
            with self.subTest(scenario=scenario):
                self.start_with({EB: scenario, TN: "ADOPTABLE"})
                self.assert_eb_held_unseen_and_tenant_filed(support_ref)

    def test_a_bill_whose_file_is_missing_or_broken_holds_its_stream(self) -> None:
        for label, damage in (
            ("missing", lambda path: path.unlink()),
            ("no longer a PDF", lambda path: path.write_bytes(b"not a pdf")),
        ):
            with self.subTest(file=label):
                self.start_with({EB: "ADOPTABLE", TN: "ADOPTABLE"})
                damage(self.archived("2026-09-01"))
                self.assert_eb_held_unseen_and_tenant_filed("EG_V4_PREDECESSOR_ARCHIVE_UNREADABLE")

    def test_a_bill_whose_file_was_changed_holds_its_stream(self) -> None:
        for label, content in (("other size", "Invoice EB Sep resaved"), ("same size", "Invoice EB Sep.pdF")):
            with self.subTest(change=label):
                self.start_with({EB: "ADOPTABLE", TN: "ADOPTABLE"})
                self.archived("2026-09-01").write_bytes(predecessor_pdf(content))
                self.assert_eb_held_unseen_and_tenant_filed("EG_V4_PREDECESSOR_ARCHIVE_IDENTITY_MISMATCH")

    def test_a_bill_already_taken_over_is_not_read_or_taken_over_again(self) -> None:
        """Its file may be gone by then: that must not stop the next month's bill."""
        first = self.acquire({EB: self.latest(EB), TN: self.latest(TN)})
        self.assertEqual({"ADOPTED"}, {row["predecessor"] for row in first["acquisition"].values()})
        self.assertEqual([SEP_EB, SEP_TN], sorted(self.uploaded()))
        self.archived("2026-09-01").unlink()
        second = self.acquire({EB: self.portal_with(EB, OCTOBER), TN: self.latest(TN)})
        self.assertEqual({"status": "ADMITTED", "support_ref": None, "predecessor": "ADOPTED_EARLIER"},
                         second["acquisition"][EB])
        self.assertEqual(["2026-09-01", "2026-10-05"], [row["invoice_date"] for row in self.invoices(EB)])
        self.assertEqual(sorted([SEP_EB, SEP_TN, OCT_EB]), sorted(self.uploaded()), "each bill is filed once")

    def test_a_lease_lost_before_the_take_over_ends_the_run_instead_of_holding_the_stream(self) -> None:
        self.start_with({EB: "DELIVERED", TN: "ADOPTABLE"})
        tenant = self.latest(TN)
        self.assert_run_ends_on_the_lost_lease({
            EB: self.portal_with(EB, LATEST_SOURCE[EB], payload=predecessor_pdf, on_inventory=self.steal_lease), TN: tenant,
        })
        self.assertEqual([], self.invoices(TN))
        self.assertEqual(0, tenant.inventory_calls)


class NewestBillTests(AdmissionBase):
    """No bill from before the switch: only the portal's newest bill counts, and doubt is never sent."""

    def assert_eb_reported(self, eb, status: str, support_ref: str, *, tenant: str = "ADMITTED") -> None:
        result = self.acquire({EB: eb, TN: self.tenant()})
        self.assertEqual({"status": status, "support_ref": support_ref, "predecessor": "NONE"}, result["acquisition"][EB])
        self.assertEqual(tenant, result["acquisition"][TN]["status"], "the other stream goes on")

    def test_two_newest_bills_of_one_day_are_refused_and_neither_is_fetched(self) -> None:
        eb = self.portal_with(EB, ("first.pdf", "2026-10-01"), ("second.pdf", "2026-10-01"), ("older.pdf", "2026-09-01"))
        self.assert_eb_reported(eb, "LATEST_AMBIGUOUS", "EG_V4_LATEST_AMBIGUOUS")
        self.assertEqual([], eb.acquire_calls)
        self.assertEqual([], self.invoices(EB))

    def test_a_bad_name_is_a_hold_that_fetches_nothing_and_ends_with_the_next_good_bill(self) -> None:
        for name, support_ref in (
            ("Rechnung \u00f6.pdf", "EG_V4_DISPLAY_SHAPE_UNSUPPORTED"),
            (" lead.pdf", "EG_V4_DISPLAY_NAME_INVALID"),
            ("OCT2026-invoice.pdf", "EG_V4_DISPLAY_PREFIX_CONFLICT"),
        ):
            with self.subTest(name=name):
                self.restart()
                eb = self.portal_with(EB, (name, "2026-10-01"))
                self.assert_eb_reported(eb, "HOLD", support_ref)
                self.assertEqual([], eb.acquire_calls)
                self.assertFalse(self.archived("2026-10-01").exists())
                again = self.acquire({EB: self.portal_with(EB, OCTOBER), TN: self.tenant()})
                self.assertEqual("ADMITTED", again["acquisition"][EB]["status"])

    def test_a_portal_that_goes_back_to_an_older_bill_is_refused_not_held(self) -> None:
        self.acquire({EB: self.portal_with(EB, OCTOBER), TN: self.tenant()})
        for name in ("Invoice EB.pdf", "OCT2026-invoice.pdf"):
            with self.subTest(name=name):
                eb = self.portal_with(EB, (name, "2026-10-01"))
                result = self.acquire({EB: eb, TN: self.tenant()})
                self.assertEqual({"status": "ADMISSION_REFUSED", "support_ref": "EG_V4_SOURCE_REGRESSION", "predecessor": "NONE"},
                                 result["acquisition"][EB])
                self.assertEqual([], eb.acquire_calls)
        self.assertEqual(1, len(self.invoices(EB)))

    def test_the_same_bill_listed_later_under_another_name_is_refused_and_not_fetched_again(self) -> None:
        self.acquire({EB: self.portal_with(EB, OCTOBER), TN: self.tenant()})
        for name, status, support_ref in (
            ("INVOICE EB OCT.pdf", "ADMISSION_REFUSED", "EG_V4_INVOICE_IDENTITY_CONFLICT"),
            ("Resent bill.pdf", "ADMISSION_REFUSED", "EG_V4_ARCHIVE_PATH_COLLISION"),
        ):
            with self.subTest(name=name):
                eb = self.portal_with(EB, (name, OCTOBER[1]))
                self.assert_eb_reported(eb, status, support_ref, tenant="ALREADY_ADMITTED")
                self.assertEqual([], eb.acquire_calls)
        self.assertEqual([OCT_EB], [row["display_filename"] for row in self.invoices(EB)])
        self.assertEqual(1, self.uploaded().count(OCT_EB), "the bill is filed once, under its first name")

    def test_a_missing_portal_part_is_reported_and_the_other_stream_goes_on(self) -> None:
        for missing in (EB, TN):
            with self.subTest(missing=missing):
                self.restart()
                portal = {EB: self.portal_with(EB, OCTOBER), TN: self.tenant()}
                del portal[missing]
                result = self.acquire(portal)["acquisition"]
                self.assertEqual({"status": "ADAPTER_UNAVAILABLE", "support_ref": "EG_V4_ADAPTER_UNAVAILABLE",
                                  "predecessor": "NONE"}, result[missing])
                self.assertEqual("ADMITTED", result[TN if missing == EB else EB]["status"])
                self.assertEqual([], self.invoices(missing))

    def test_a_listing_of_the_wrong_bill_type_is_refused_and_nothing_is_fetched(self) -> None:
        """The Tenant portal's answer must never be filed as an EB bill."""
        wrong = self.portal_with(TN, OCTOBER)
        self.assert_eb_reported(wrong, "INVENTORY_INVALID", "EG_V4_INVENTORY_INVALID")
        self.assertEqual([], wrong.acquire_calls)
        self.assertEqual([], self.invoices(EB))

    def test_a_failed_download_is_reported_with_its_own_reference_and_archives_nothing(self) -> None:
        def broken() -> None:
            raise RuntimeError("a private detail that must not be shown")

        listed = snapshot(Stream.EB_BILL, (candidate(Stream.EB_BILL, name=OCTOBER[0], invoice_date=OCTOBER[1]),))
        for label, eb, support_ref in (
            ("typed", HookedAdapter(listed, {}), "EG_SYNTHETIC_ARTIFACT_MISSING"),
            ("untyped", self.portal_with(EB, OCTOBER, on_acquire=broken), "EG_V4_FETCH_FAILED"),
        ):
            with self.subTest(failure=label):
                self.restart()
                self.assert_eb_reported(eb, "FETCH_FAILED", support_ref)
                self.assertFalse(self.archived(OCTOBER[1]).exists())
                self.assertEqual([], self.invoices(EB))
                self.assertEqual([], list(self.cfg.temp_root.iterdir()), "the working folder is cleaned")

    def test_a_portal_that_cannot_list_is_reported_and_an_earlier_bill_still_goes(self) -> None:
        self.acquire({EB: self.portal_with(EB, OCTOBER), TN: self.tenant()})
        result = self.acquire({EB: FailingAdapter(), TN: self.tenant()})
        self.assertEqual(("PORTAL_ACQUISITION_FAILED", "EG_SYNTHETIC_PORTAL_DOWN"),
                         tuple(result["acquisition"][EB][key] for key in ("status", "support_ref")))
        self.assertIn(OCT_EB, self.uploaded())

    def test_a_different_file_already_in_the_archive_is_a_conflict_and_stays_as_it_is(self) -> None:
        for label, content in (("another PDF", pdf("someone else")), ("not a PDF", b"someone else")):
            with self.subTest(present=label):
                self.restart()
                path = self.archived(OCTOBER[1])
                path.parent.mkdir(parents=True)
                path.write_bytes(content)
                self.assert_eb_reported(self.portal_with(EB, OCTOBER), "ARCHIVE_CONFLICT", "EG_V4_ARCHIVE_CONFLICT")
                self.assertEqual(content, path.read_bytes())
                self.assertEqual([], self.invoices(EB))

    def test_the_same_file_already_in_the_archive_is_used_after_a_crash_before_admission(self) -> None:
        path = self.archived(OCTOBER[1])
        path.parent.mkdir(parents=True)
        path.write_bytes(pdf(OCTOBER[0]))
        result = self.acquire({EB: self.portal_with(EB, OCTOBER), TN: self.tenant()})
        self.assertEqual("ADMITTED", result["acquisition"][EB]["status"])
        self.assertEqual([path], list(path.parent.iterdir()))

    def test_a_lease_lost_while_listing_ends_the_run_before_the_download(self) -> None:
        eb, tenant = self.portal_with(EB, OCTOBER, on_inventory=self.steal_lease), self.tenant()
        self.assert_run_ends_on_the_lost_lease({EB: eb, TN: tenant})
        self.assertEqual([], eb.acquire_calls)
        self.assertEqual(0, tenant.inventory_calls)

    def test_a_lease_lost_while_downloading_ends_the_run_before_the_archive(self) -> None:
        eb, tenant = self.portal_with(EB, OCTOBER, on_acquire=self.steal_lease), self.tenant()
        self.assert_run_ends_on_the_lost_lease({EB: eb, TN: tenant})
        self.assertFalse(self.archived(OCTOBER[1]).exists())
        self.assertEqual([], self.invoices(EB))
        self.assertEqual(0, tenant.inventory_calls)

    def test_a_lease_lost_in_the_last_stream_ends_the_run_too(self) -> None:
        """No later stream is there to notice it: the loss itself must end the run, not become a status."""
        tenant = self.portal_with(TN, ("Invoice TN.pdf", "2026-10-02"), on_acquire=self.steal_lease)
        self.assert_run_ends_on_the_lost_lease({EB: self.portal_with(EB), TN: tenant})
        self.assertFalse(self.archived("2026-10-02", "Tenant Bill").exists())
        self.assertEqual([], self.invoices(TN))

    def test_a_lease_lost_between_the_streams_ends_the_run_before_the_other_portal_is_asked(self) -> None:
        tenant = self.tenant()
        self.assert_run_ends_on_the_lost_lease({EB: self.portal_with(EB, on_inventory=self.steal_lease), TN: tenant})
        self.assertEqual(0, tenant.inventory_calls)


class NameTakenTests(AdmissionBase):
    def test_a_name_already_used_is_held_before_any_download(self) -> None:
        self.acquire({EB: self.portal_with(EB, ("Invoice EB.pdf", "2026-10-01")), TN: self.tenant()})
        portal = self.portal_with(EB, ("OCT 2026 - Invoice EB.pdf", "2026-10-09"))
        result = self.acquire({EB: portal, TN: self.tenant()})
        self.assertIn("EG_V4_DISPLAY_NAME_COLLISION", str(result["acquisition"][EB]))
        self.assertEqual([], portal.acquire_calls)
        self.assertFalse(self.archived("2026-10-09").exists())


class FilingOrderTests(AdmissionBase):
    def test_an_earlier_bill_that_still_waits_is_filed_before_the_newer_one(self) -> None:
        for name, day in (("Invoice A.pdf", "2026-10-01"), ("Invoice B.pdf", "2026-11-01")):
            self.acquire({EB: self.portal_with(EB, (name, day)), TN: self.portal_with(TN)})
        self.assertEqual(["OCT 2026 - EnergyGrid - EB Bill - Invoice A.pdf", "NOV 2026 - EnergyGrid - EB Bill - Invoice B.pdf"],
                         self.uploaded())


if __name__ == "__main__":
    import unittest

    unittest.main()
