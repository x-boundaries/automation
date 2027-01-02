"""#268 row 55: an import sitting holds the member sync, the member core and the member tags tool by
itself, and lets them go on every way out (directlocal/xb_member_import_sitting.py).

Offline, fakes only, as tests/test_member_sync.py (whose fakes this file reuses): no Shopify, AutoCount
or network call. The locks are the tools' own, taken through each tool's real ledger class. Fake phone
numbers in the reserved range and example.com emails only.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT / "tests"))

import xb_directlocal as dl  # noqa: E402
import xb_member_benefits as mb  # noqa: E402
import xb_member_import_sitting as sitting  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_tags as tags  # noqa: E402
import test_member_sync as ms  # noqa: E402

BUSY = "ledger_locked_by_another_owner"


class SittingTestCase(ms.GoLiveTestCase):
    """Three real private roots with the three tools' real ledgers, on the live book, and a clock that
    only moves when the sitting waits."""

    def setUp(self):
        super().setUp()
        self.ledger.close()  # each test opens the roots below; tearDown closes a closed ledger safely
        self.ledger = mock.MagicMock()
        self.sync_root, self.core_root, self.tags_root = self.private_root(), self.private_root(), self.private_root()
        with_book = SimpleNamespace(autocount_book=ms.PROD_BOOK, shopify=SimpleNamespace(store_gid=ms.STORE, shop_domain=ms.DOMAIN))
        ledger = sync.SyncLedger(self.sync_root)
        ledger.init_meta(autocount_book=ms.PROD_BOOK, store_gid=ms.STORE, shop_domain=ms.DOMAIN)
        ledger.close()
        ms.make_member_core_ledger(self.core_root, book=ms.PROD_BOOK)
        ledger = tags.TagsLedger(self.tags_root)
        ledger.init_meta(with_book)
        ledger.close()
        self.ac2 = ms.Bf2Ac2()
        self.ac2.add(ms.ac2m("ZZ0001", "Zulu Nobody"))  # neither list is ever empty; no contact, so no account
        self.shopify.add(ms.NOBODY)
        self.elapsed = 0.0
        self.on_sleep = lambda: None
        self.watchdogs: list[float] = []
        self.states: list[tuple] = []  # what each scheduled tool finds during a call or a wait

    def config(self, **overrides) -> dict:
        return ms.config_value(**{
            **ms.LIVE_KEYS, "state_root": str(self.sync_root), "member_core_state_root": str(self.core_root),
            "member_tags_state_root": str(self.tags_root), "backfill_members_enabled": True, "shopify_create_enabled": True,
            "import_refused_email_domains": ["example.org"], "backfill_members_max_per_call": 5, "backfill_members_max_per_hour": 20, **overrides})

    def members(self, count: int) -> None:
        for n in range(1, count + 1):
            self.ac2.add(ms.ac2m(f"IMPS{n:02d}", phone=ms.plus(ms.sg(11 * n)), email=ms.em(n)))

    def tool_answers(self) -> tuple:
        """What the next scheduled run of each tool would get: a refusal code, or None (it runs)."""

        answers = []
        for opener in (lambda: sync.SyncLedger(self.sync_root), lambda: mb.BenefitsLedger(self.core_root), lambda: tags.TagsLedger(self.tags_root)):
            try:
                opener().close()
                answers.append(None)
            except dl.DirectLocalError as exc:
                answers.append(exc.code)
        return tuple(answers)

    def assert_free(self) -> None:
        self.assertEqual(self.tool_answers(), (None, None, None))
        self.assertFalse(self.status()["holding"])

    def status(self) -> dict:
        return sitting.sitting_status(self.sync_root)

    def sleep(self, seconds: float) -> None:
        self.elapsed += seconds
        self.on_sleep()

    def arm(self, seconds: float):
        self.watchdogs.append(seconds)
        return mock.MagicMock()

    def engine_for(self, config, ledger, *, environ):
        self.states.append(self.tool_answers())
        return sync.SyncEngine(ledger, config, shopify=self.shopify, ac2=self.ac2)

    def command(self, *args: str, config: dict | None = None, engine=None) -> tuple[int, list[dict]]:
        path = self.temp / "sitting-config.json"
        path.write_text(json.dumps(config if config is not None else self.config()), encoding="utf-8")
        real_root, real_sitting = dl.validate_state_root, sitting.ImportSitting
        timed = lambda *a, **k: real_sitting(*a, **k, monotonic=lambda: self.elapsed, sleep=self.sleep, arm_watchdog=self.arm)  # noqa: E731
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(dl, "validate_state_root", side_effect=lambda path, environ=None: real_root(path, environ={})), \
                mock.patch.object(sync, "build_real_engine", side_effect=engine or self.engine_for), mock.patch.object(sitting, "ImportSitting", timed):
            code = sync.main([args[0], "--config", str(path), *args[1:]])
        return code, [json.loads(line) for line in out.getvalue().splitlines()]

    def end(self) -> None:
        sitting.request_end(self.sync_root)


class SittingHoldTests(SittingTestCase):
    def test_a_dry_run_holds_all_three_until_the_pass_is_complete_then_lets_go(self):
        self.members(5)
        code, lines = self.command("import-sitting", config=self.config(backfill_members_lookups_per_call=2))
        self.assertEqual(code, 0)
        self.assertEqual([line["status"] for line in lines], ["holding", "completed", "completed", "completed", "released"])
        self.assertEqual([line["stopped"] for line in lines[1:4]], ["backfill_lookup_budget_reached"] * 2 + [None])
        self.assertEqual(self.states, [(BUSY, BUSY, BUSY)] * 3)
        self.assertEqual((lines[-1]["reason"], lines[-1]["calls"], self.shopify.created), ("complete", 3, []))
        self.assert_free()

    def test_an_applied_sitting_holds_until_the_customers_are_checked(self):
        self.members(3)
        seen = []

        def checking():
            seen.append((self.tool_answers(), self.status()["sitting"]["phase"]))
            if len(seen) == 3:
                self.end()
        self.on_sleep = checking
        code, lines = self.command("import-sitting", "--apply", "--max", "5")
        self.assertEqual((code, len(self.shopify.created)), (0, 3))
        self.assertEqual([line["status"] for line in lines], ["holding", "completed", "held_for_checks", "released"])
        self.assertEqual(seen, [((BUSY, BUSY, BUSY), "checks")] * 3)
        self.assertEqual((lines[-1]["reason"], lines[-1]["created"]), ("ended_by_command", 3))
        self.assert_free()
        self.assertFalse((self.sync_root / sitting.SITTING_END_FILE).exists())

    def test_a_check_nobody_ends_lets_go_by_itself(self):
        self.members(1)
        code, lines = self.command("import-sitting", "--apply", "--check-minutes", "7")
        self.assertEqual((code, lines[-1]["reason"]), (0, "check_time_up"))
        self.assertTrue(7 * 60 <= self.elapsed < 8 * 60)
        self.assert_free()

    def test_total_is_the_most_customers_of_the_whole_sitting(self):
        self.members(9)
        self.on_sleep = self.end
        code, lines = self.command("import-sitting", "--apply", "--max", "2", "--total", "5")
        self.assertEqual((code, len(self.shopify.created)), (0, 5))
        self.assertEqual([line["counts"]["bf2_created"] for line in lines if line["status"] == "completed"], [2, 2, 1])
        self.assertEqual(lines[-2]["reason"], "sitting_total_reached")

    def test_the_hour_cap_ends_the_calls(self):
        self.members(9)
        self.on_sleep = self.end
        code, lines = self.command("import-sitting", "--apply", "--max", "3", config=self.config(backfill_members_max_per_hour=6))
        self.assertEqual((code, len(self.shopify.created), lines[-2]["reason"]), (0, 6, "backfill_hour_cap_reached"))

    def test_a_call_that_makes_nothing_at_its_cap_is_not_repeated_for_ever(self):
        self.members(1)
        engine = mock.MagicMock()
        engine.backfill_members.return_value = {"status": "completed", "stopped": "backfill_max_reached", "complete": False, "counts": {}}
        code, lines = self.command("import-sitting", "--apply", engine=lambda *a, **k: engine)
        self.assertEqual((code, engine.backfill_members.call_count, lines[-1]["reason"]), (0, 1, "backfill_max_reached"))


class SittingEndsTests(SittingTestCase):
    """Every way a sitting can end: the tools are free afterwards."""

    def stop_after_first(self, action) -> None:
        real = self.shopify.create_customer

        def create(value):
            made = real(value)
            if len(self.shopify.created) == 1:
                action()
            return made
        self.shopify.create_customer = create

    def test_a_stop_file_half_way_stops_before_the_next_member_and_lets_go(self):
        for name in (sync.BF2_STOP_FILE, sync.STOP_FILE):
            with self.subTest(name=name):
                self.tearDown()
                self.setUp()
                self.members(4)
                self.stop_after_first(lambda: (self.sync_root / name).write_text("", encoding="utf-8"))
                code, lines = self.command("import-sitting", "--apply", "--max", "5")
                self.assertEqual((code, len(self.shopify.created), lines[1]["stopped"]), (0, 1, "stop_file_present"))
                self.assertEqual((lines[-1]["status"], lines[-1]["reason"], self.elapsed), ("released", "stop_file_present", 0.0))
                self.assertTrue((self.sync_root / name).exists())  # a person's file stays
                (self.sync_root / name).unlink()
                self.assert_free()

    def test_the_end_command_half_way_stops_before_the_next_member(self):
        self.members(4)
        self.stop_after_first(self.end)
        code, lines = self.command("import-sitting", "--apply", "--max", "5")
        self.assertEqual((code, len(self.shopify.created), lines[1]["stopped"]), (0, 1, "ended_by_command"))
        self.assert_free()

    def test_the_time_limit_half_way_stops_before_the_next_member(self):
        self.members(4)
        self.stop_after_first(lambda: setattr(self, "elapsed", 31 * 60.0))
        self.on_sleep = self.end
        code, lines = self.command("import-sitting", "--apply", "--max", "5", "--minutes", "30")
        self.assertEqual((code, len(self.shopify.created), lines[1]["stopped"]), (0, 1, "sitting_time_up"))
        self.assert_free()

    def test_an_outcome_a_person_must_see_ends_the_calls_with_exit_3(self):
        for mode, stopped in (("uncertain", "bf2_create_uncertain"), ("rejected", "bf2_create_rejected")):
            with self.subTest(mode=mode):
                self.tearDown()
                self.setUp()
                self.members(3)
                self.shopify.create_mode = mode
                self.on_sleep = self.end
                code, lines = self.command("import-sitting", "--apply", "--max", "5")
                self.assertEqual((code, [line["status"] for line in lines]), (3, ["holding", "completed", "held_for_checks", "released"]))
                self.assertEqual((lines[1]["stopped"], lines[2]["reason"]), (stopped, stopped))
                self.assert_free()

    def test_a_refused_login_lets_go(self):
        def refused(*args, **kwargs):
            raise dl.DirectLocalError("shopify_token_scope_not_expected")
        code, lines = self.command("import-sitting", engine=refused)
        self.assertEqual((code, lines[1], lines[-1]["status"]), (2, {"status": "refused", "code": "shopify_token_scope_not_expected"}, "released"))
        self.assert_free()

    def test_an_applied_call_that_is_refused_holds_for_the_checks_then_lets_go(self):
        # The refused call may have made a customer first, so a person looks before the tools run again.
        def refused(*args, **kwargs):
            raise dl.DirectLocalError("bridge_read_failed")
        code, lines = self.command("import-sitting", "--apply", engine=refused)
        self.assertEqual((code, [line["status"] for line in lines]), (2, ["holding", "refused", "held_for_checks", "released"]))
        self.assertEqual(lines[-1]["reason"], "check_time_up")
        self.assert_free()

    def test_an_error_or_ctrl_c_half_way_lets_go(self):
        for error in (RuntimeError("boom"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                self.tearDown()
                self.setUp()
                self.members(4)

                def fail(error=error):
                    raise error
                self.stop_after_first(fail)
                with self.assertRaises(type(error)):
                    self.command("import-sitting", "--apply", "--max", "5")
                self.assert_free()
                self.assertEqual(self.status()["sitting"]["phase"], "ended")

    def cut_off_after(self, count: int, error: BaseException) -> None:
        """The call dies in the read that follows create number ``count`` (that customer is made)."""

        real = self.shopify.consent_states

        def consent_states(gid):
            if len(self.shopify.created) == count:
                raise error
            return real(gid)
        self.shopify.consent_states = consent_states

    def test_a_call_cut_off_half_way_still_reports_the_customers_it_made(self):
        # PR 596 review L1: counted from the ledger, not from the answer of a call that never came.
        for error in (KeyboardInterrupt(), RuntimeError("boom")):
            with self.subTest(error=type(error).__name__):
                self.tearDown()
                self.setUp()
                self.members(6)
                self.cut_off_after(4, error)
                said = []
                with mock.patch.object(sync, "_emit_now", side_effect=said.append), self.assertRaises(type(error)):
                    self.command("import-sitting", "--apply", "--max", "5")
                self.assertEqual((len(self.shopify.created), said[-1]["status"], said[-1]["created"]), (4, "released", 4))
                self.assertEqual(self.command("import-sitting-status")[1][0]["sitting"]["created"], 4)
                self.assert_free()

    def test_a_call_refused_half_way_still_reports_the_customers_it_made(self):
        self.members(6)
        real = sync.run_backfill_members

        def refused_at_the_end(*args, **kwargs):
            real(*args, **kwargs)
            raise dl.DirectLocalError("ledger_write_failed")
        self.on_sleep = self.end
        with mock.patch.object(sync, "run_backfill_members", side_effect=refused_at_the_end):
            code, lines = self.command("import-sitting", "--apply", "--max", "4")
        self.assertEqual((code, len(self.shopify.created)), (2, 4))
        self.assertEqual([(line["status"], line.get("created")) for line in lines], [("holding", 0), ("refused", None), ("held_for_checks", 4), ("released", 4)])

    def test_the_status_after_a_crash_counts_from_the_ledger(self):
        self.members(6)
        self.cut_off_after(3, KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.command("import-sitting", "--apply", "--max", "5")
        path = self.sync_root / sitting.SITTING_FILE
        record = json.loads(path.read_text(encoding="utf-8"))
        # As a killed process leaves it: still in its first call, nothing counted yet.
        path.write_text(json.dumps({**record, "phase": sitting.PHASE_CALLS, "ended_at": None, "created": 0}), encoding="utf-8")
        status = self.command("import-sitting-status")[1][0]
        self.assertEqual((status["left_behind"], status["sitting"]["created"]), (True, 3))
        # The number is unknown when the ledger cannot be read; that there was a crash is still said (#268 row 62: with the database's own error).
        (self.sync_root / sync.LEDGER_FILE).write_bytes(b"not a database " * 300)
        code, (status,) = self.command("import-sitting-status")
        self.assertEqual((code, status["left_behind"], status["sitting"]["created"]), (0, True, None))

    def test_an_open_create_is_not_counted_until_it_is_found(self):
        """#268 row 62: the shop made the customer, but its answer never came. The count is what the ledger
        knows: nothing while the create is open, one more once a later call has found the customer. A create
        cut off by Ctrl+C stays open for the next run of the sync, so a sitting after it finds nothing."""
        for lost, found in ((ms.direct.ShopifyDirectError("shopify_transport_failed"), 1), (KeyboardInterrupt(), 0)):
            with self.subTest(lost=type(lost).__name__):
                self.tearDown()
                self.setUp()
                self.members(3)
                real = self.shopify.create_customer

                def create(value, lost=lost, real=real):
                    made = real(value)
                    if len(self.shopify.created) == 2:
                        raise lost
                    return made
                self.shopify.create_customer, self.on_sleep = create, self.end
                if isinstance(lost, KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        self.command("import-sitting", "--apply", "--max", "5")
                else:
                    self.assertEqual(self.command("import-sitting", "--apply", "--max", "5")[1][1]["stopped"], "bf2_create_uncertain")
                first = self.status()["sitting"]
                self.assertEqual((len(self.shopify.created), first["created"], sync.sitting_creates(self.sync_root, first["held_from"])), (2, 1, 1))
                time.sleep(1.1)  # the ledger's times are whole seconds
                lines = self.command("import-sitting", "--apply", "--max", "5")[1]
                self.assertEqual(lines[1]["counts"].get("uncertain_write_resolved_linked", 0), found)
                self.assertEqual((len(self.shopify.created), lines[-1]["created"]), (3, 1))  # the next sitting made one itself
                self.assertEqual(sync.sitting_creates(self.sync_root, first["held_from"]), 2 + found)

    def test_only_this_sittings_customers_are_counted(self):
        self.members(4)
        self.on_sleep = self.end
        self.assertEqual(self.command("import-sitting", "--apply", "--max", "2", "--total", "2")[1][-1]["created"], 2)
        time.sleep(1.1)  # the ledger's times are whole seconds
        self.assertEqual(self.command("import-sitting", "--apply", "--max", "1", "--total", "1")[1][-1]["created"], 1)
        self.assertEqual(self.command("import-sitting")[1][-1]["created"], 0)  # a dry run makes none

    def test_a_count_that_cannot_be_read_is_never_shown_as_none_made(self):
        self.members(2)
        self.on_sleep = self.end
        with mock.patch.object(sync, "sitting_creates", side_effect=dl.DirectLocalError("ledger_unreadable")):
            code, lines = self.command("import-sitting", "--apply", "--max", "5")
        self.assertEqual((code, lines[2], lines[-1]["status"], lines[-1]["created"]), (2, {"status": "refused", "code": "ledger_unreadable"}, "released", None))
        self.assert_free()

    def test_a_broken_output_still_lets_go(self):
        self.members(1)
        with mock.patch.object(sync, "_emit_now", side_effect=OSError("closed")), self.assertRaises(OSError):
            self.command("import-sitting")
        self.assert_free()

    def test_one_lock_that_will_not_let_go_does_not_keep_the_others(self):
        real, seen = dl._OwnerLock.release, []

        def release(lock):
            seen.append(lock)
            real(lock)
            raise OSError("release failed")
        take = dl._OwnerLock.__init__

        def remember(lock, path):
            seen.append(lock)  # kept: a lock that nobody holds on to lets go by itself, and would hide one left out (#268 row 62)
            take(lock, path)
        with mock.patch.object(dl._OwnerLock, "release", release), mock.patch.object(dl._OwnerLock, "__init__", remember):
            self.command("import-sitting")
            self.assertGreaterEqual(len(seen), 8)  # four locks, each taken and let go
        self.assert_free()

    def test_a_hung_sitting_is_ended_by_its_watchdog(self):
        self.command("import-sitting", "--minutes", "30", "--check-minutes", "20")
        self.assertEqual(self.watchdogs, [(sitting.WAIT_MINUTES + 30 + 20 + sitting.WATCHDOG_GRACE_MINUTES) * 60])

    def test_no_sitting_can_be_asked_to_hold_for_longer_than_the_limits(self):
        for args in (("--minutes", "241"), ("--minutes", "0"), ("--check-minutes", "121"), ("--check-minutes", "0")):
            with self.subTest(args=args):
                self.assertEqual(self.command("import-sitting", *args), (2, [{"status": "refused", "code": "import_sitting_minutes_invalid"}]))


# A sitting in its own process, stuck inside its first call, as an import that is killed there.
CHILD = """
import sys, time
sys.path.insert(0, sys.argv[1])
import xb_directlocal as dl, xb_member_import_sitting as sitting, xb_member_sync as sync
from pathlib import Path
root, core, tags = (Path(value) for value in sys.argv[2:5])
def call(ledger, remaining, stop):
    print("in the call", flush=True)
    time.sleep(120)
tools = [sitting.HeldTool("member_tags", tags, "member_tags.sqlite3", "xb268_member_tags", "member_tags.lock"),
         sitting.HeldTool("member_core", core, "member_benefits.sqlite3", "xb268_member_benefits", "member_benefits.lock")]
arm = sitting._arm_watchdog if len(sys.argv) < 6 else lambda seconds: sitting._arm_watchdog(float(sys.argv[5]))
sitting.ImportSitting(root, tools, open_ledger=lambda: sync.SyncLedger(root), run_call=call, emit=lambda value: None,
                      stop_requested=lambda: False, operator_stops=(), count_created=lambda since: 0, arm_watchdog=arm).run(mode="apply")
"""


class SittingProcessGoneTests(SittingTestCase):
    def child(self, *extra: str) -> subprocess.Popen:
        process = subprocess.Popen([sys.executable, "-c", CHILD, str(ROOT / "directlocal"), str(self.sync_root), str(self.core_root), str(self.tags_root),
                                    *extra], stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline().strip(), "in the call")
        return process

    def test_a_killed_sitting_leaves_nothing_held_and_says_so(self):
        process = self.child()
        self.assertEqual(self.tool_answers(), (BUSY, BUSY, BUSY))
        self.assertEqual((self.status()["holding"], self.status()["left_behind"]), (True, False))
        process.kill()  # as a crash, a closed window or a power cut
        process.wait()
        self.assertEqual(self.tool_answers(), (None, None, None))
        self.assertEqual((self.status()["running"], self.status()["holding"], self.status()["left_behind"]), (False, False, True))
        self.assertEqual(self.command("import-sitting-end"), (2, [{"status": "refused", "code": "import_sitting_not_running"}]))
        code, lines = self.command("import-sitting")  # and the next sitting just starts
        self.assertEqual((code, lines[-1]["reason"], self.status()["left_behind"]), (0, "complete", False))

    def test_the_watchdog_really_ends_a_stuck_process(self):
        process = self.child("1")
        self.assertEqual(process.wait(timeout=30), sitting.EXIT_WATCHDOG)
        self.assertEqual(self.tool_answers(), (None, None, None))


class SittingPersonStopTests(SittingTestCase):
    def test_a_tool_a_person_stopped_stays_stopped(self):
        for name, stop, key in (("core", self.core_root / mb.STOP_FILE, "member_core_stop_file"), ("tags", self.tags_root / tags.STOP_FILE, "member_tags_stop_file")):
            with self.subTest(tool=name):
                stop.write_text("stopped by a person", encoding="utf-8")
                before = (stop.read_bytes(), stop.stat().st_mtime_ns)
                self.members(2)
                self.on_sleep = self.end
                self.assertEqual(self.command("import-sitting", "--apply", "--max", "5")[0], 0)
                self.assertEqual((stop.read_bytes(), stop.stat().st_mtime_ns), before)
                status = self.command("import-sitting-status")[1][0]
                self.assertEqual({k: v for k, v in status.items() if k.endswith("_stop_file")},
                                 {"import_stop_file": False, "member_core_stop_file": False, "member_tags_stop_file": False, key: True})
                stop.unlink()

    def test_the_status_says_nothing_of_a_tool_whose_folder_is_not_set(self):
        status = self.command("import-sitting-status", config=self.config(member_tags_state_root=None))[1][0]
        self.assertEqual((status["member_core_stop_file"], status["member_tags_stop_file"]), (False, None))

    def test_an_import_stop_file_refuses_a_sitting_before_anything_is_held(self):
        (self.sync_root / sync.BF2_STOP_FILE).write_text("", encoding="utf-8")
        with mock.patch.object(sitting, "ImportSitting", side_effect=AssertionError("held")):
            self.assertEqual(self.command("import-sitting"), (2, [{"status": "refused", "code": "import_stop_file_present"}]))
        self.assertTrue((self.sync_root / sync.BF2_STOP_FILE).exists())


class SittingStartTests(SittingTestCase):
    def test_it_waits_for_a_run_under_way(self):
        for name, opener in (("sync", lambda: sync.SyncLedger(self.sync_root)), ("core", lambda: mb.BenefitsLedger(self.core_root)),
                             ("tags", lambda: tags.TagsLedger(self.tags_root))):
            with self.subTest(tool=name):
                self.elapsed, running = 0.0, opener()
                self.on_sleep = lambda running=running: running.close() if self.elapsed == 60 else None
                code, lines = self.command("import-sitting")
                self.assertEqual((code, lines[0]["status"], self.elapsed), (0, "holding", 60.0))

    def test_a_tool_that_never_ends_refuses_and_frees_the_others(self):
        running = mb.BenefitsLedger(self.core_root)
        self.addCleanup(running.close)
        code, lines = self.command("import-sitting")
        self.assertEqual((code, lines), (2, [{"status": "refused", "code": "import_sitting_member_core_busy"}]))
        self.assertEqual(self.tool_answers(), (None, BUSY, None))
        self.assertFalse(self.status()["running"])

    def test_a_second_sitting_is_refused(self):
        own = dl._OwnerLock(self.sync_root / sitting.SITTING_LOCK_FILE)
        self.addCleanup(own.release)
        self.assertEqual(self.command("import-sitting"), (2, [{"status": "refused", "code": "import_sitting_already_running"}]))

    def test_a_wrong_folder_is_refused_not_locked(self):
        for key, root, code in (("member_core_state_root", self.tags_root, "import_sitting_member_core_ledger_missing"),
                                ("member_tags_state_root", self.core_root, "import_sitting_member_tags_ledger_missing")):
            other = self.private_root()
            with self.subTest(key=key):
                self.assertEqual(self.command("import-sitting", config=self.config(**{key: str(other)})), (2, [{"status": "refused", "code": code}]))
        other = self.private_root()
        ms.make_member_core_ledger(other, book=ms.TEST_BOOK)
        self.assertEqual(self.command("import-sitting", config=self.config(member_core_state_root=str(other))),
                         (2, [{"status": "refused", "code": "import_sitting_member_core_ledger_binding_mismatch"}]))

    def test_the_tool_folders_must_be_set(self):
        for key in ("member_core_state_root", "member_tags_state_root"):
            with self.subTest(key=key):
                self.assertEqual(self.command("import-sitting", config=self.config(**{key: None})),
                                 (2, [{"status": "refused", "code": "import_sitting_tool_roots_unset"}]))

    def test_the_import_switches_are_checked_before_anything_is_held(self):
        for key, value, code in (("backfill_members_enabled", False, "backfill_members_disabled"), ("shopify_create_enabled", False, "shopify_create_disabled"),
                                 ("import_refused_email_domains", None, "import_refused_email_domains_unset")):
            with self.subTest(key=key):
                self.assertEqual(self.command("import-sitting", "--apply", config=self.config(**{key: value})), (2, [{"status": "refused", "code": code}]))

    def test_the_live_book_makes_customers_only_in_a_sitting(self):
        self.members(1)
        self.assertEqual(self.command("backfill-members", "--apply"), (2, [{"status": "refused", "code": "import_sitting_required"}]))
        self.assertEqual(self.shopify.created, [])
        self.assertEqual(self.command("backfill-members")[0], 0)  # a dry run by hand still works

    def test_the_names_are_the_tools_own(self):
        self.assertEqual((sync.MEMBER_CORE_LEDGER_FILE, sync.MEMBER_CORE_LOCK_FILE, sync.MEMBER_CORE_TOOL), (mb.LEDGER_FILE, mb.LOCK_FILE, mb.TOOL))
        self.assertEqual({sync.STOP_FILE, mb.STOP_FILE, tags.STOP_FILE}, {"STOP"})
        self.assertEqual((sync.MEMBER_TAGS_LEDGER_FILE, sync.MEMBER_TAGS_LOCK_FILE, sync.MEMBER_TAGS_TOOL), (tags.LEDGER_FILE, tags.LOCK_FILE, tags.TOOL))


class SittingStatusTests(SittingTestCase):
    def test_no_sitting_yet(self):
        self.assertEqual(self.command("import-sitting-status"), (0, [{
            "status": "ok", "running": False, "holding": False, "left_behind": False, "sitting": None, "import_stop_file": False,
            "member_core_stop_file": False, "member_tags_stop_file": False}]))
        self.assertFalse((self.sync_root / sitting.SITTING_LOCK_FILE).exists())  # looking makes nothing

    def test_a_running_sitting_says_until_when(self):
        self.members(1)
        seen = []
        self.on_sleep = lambda: (seen.append(self.status()), self.end())
        self.command("import-sitting", "--apply", "--check-minutes", "20")
        status = seen[0]
        self.assertEqual((status["running"], status["holding"], status["left_behind"]), (True, True, False))
        until = dl.parse_created_at(status["sitting"]["hold_until"]) - dl.parse_created_at(status["sitting"]["started_at"])
        self.assertTrue(20 * 60 <= until.total_seconds() <= 21 * 60)

    def test_another_sittings_end_request_is_ignored(self):
        (self.sync_root / sitting.SITTING_END_FILE).write_text("sitting-" + "0" * 32, encoding="utf-8")
        self.members(2)
        self.assertEqual(self.command("import-sitting")[1][-1]["reason"], "complete")

    def test_no_output_or_file_names_a_member(self):
        self.members(3)
        self.on_sleep = self.end
        _, lines = self.command("import-sitting", "--apply", "--max", "5")
        text = json.dumps(lines) + (self.sync_root / sitting.SITTING_FILE).read_text(encoding="utf-8")
        for word in ("Alpha", "Tester", "example.com", "IMPS0", "gid://shopify/Customer", *(ms.local(n) for n in range(1, 4))):
            self.assertNotIn(word, text)


class TagsRootConfigTests(unittest.TestCase):
    def test_default_off_and_never_another_root(self):
        self.assertIsNone(ms.make_config().member_tags_state_root)
        self.assertNotIn("member_tags_state_root_set", ms.make_config().summary())
        self.assertTrue(ms.make_config(member_tags_state_root="C:\\XB\\tags").summary()["member_tags_state_root_set"])
        core = {"member_core_state_root": "C:\\XB\\core"}
        for bad in ("", 1, ms.config_value()["state_root"], "C:\\XB\\core"):
            with self.subTest(bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                ms.make_config(**core, member_tags_state_root=bad)
            self.assertEqual(caught.exception.code, "sync_config_member_tags_state_root_invalid")


if __name__ == "__main__":
    unittest.main()
