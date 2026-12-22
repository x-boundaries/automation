"""#268 not-yet-proven list: the VM proof writer (directlocal/xb_write_proof_status.py).

Each test builds real ledgers from the write tools' own LEDGER_SCHEMA (imported from the tools, so the writer's
pinned queries are proven against the real tables), filled with fake rows only: fake member numbers, fake
Shopify ids and example.com. No AutoCount, Shopify, Drive or network is touched.
"""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))

import xb_member_benefits as core  # noqa: E402
import xb_member_removals as removals  # noqa: E402
import xb_member_tags as tags  # noqa: E402
import xb_write_proof_status as proof  # noqa: E402
import xb_xt_till_status as xt  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "write_proof_status.fake.fixture"
EXAMPLE = ROOT / "config" / "write_proof_status.example.json"
NOW = datetime(2026, 12, 19, 7, 25, 3, tzinfo=timezone.utc)
REF_KEY = "a" * 64
FINGERPRINT = "sha256:" + "b" * 64
# Fake values that must never reach the proof file.
MEMBER_NO = "100000017"  # fake: 9 digits, never a phone
CUSTOMER_GID = "gid://shopify/Customer/7770001234"
ORDER_GID = "gid://shopify/Order/8880001234"
CODE_GID = "gid://shopify/DiscountCodeNode/9990001234"
CODE_NAME = "XT-INV4440001234"
SECRETS = (MEMBER_NO, "0000017", "0001234", CUSTOMER_GID, ORDER_GID, CODE_GID, CODE_NAME, "Customer", "Order", "Discount",
           "XT-INV", "example.com", "fake-store", "ledger-")
MODULES = {"member_core": core, "member_tags": tags, "member_removals": removals, "xt_till": xt}
SWITCHES = {"member_core": {"benefits_write_enabled": True}, "member_tags": {"tags_write_enabled": False},
            "member_removals": {"expire_write_enabled": False, "revoke_write_enabled": False},
            "xt_till": {"shopify_write_enabled": True}}


def utc(text: str) -> str:
    """A ledger time from a Singapore minute, as the tools write it (dl.ts: UTC with Z)."""

    local = datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=proof.SGT)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Ledgers:
    """Fake state roots and configs for the four tools, each ledger made from its tool's own schema."""

    def __init__(self, base: Path, book: str = "AED_XBOUNDARIES") -> None:
        self.base = base
        self.book = book
        self.configs: dict[str, str] = {}
        for tool, module in MODULES.items():
            root = base / ("state-" + tool)
            root.mkdir()
            config = {"state_root": str(root), "autocount_book": book, **SWITCHES[tool]}
            path = base / ("%s.live.json" % tool)
            path.write_text(json.dumps(config), encoding="utf-8")
            self.configs[tool] = str(path)
            self.make(tool, module, root)
        self.status_dir = base / "drive" / "write_proof_status"
        self.status_dir.mkdir(parents=True)

    def ledger(self, tool: str) -> Path:
        return Path(json.loads(Path(self.configs[tool]).read_text())["state_root"]) / proof.TOOLS[tool].ledger_file

    def make(self, tool: str, module, root: Path) -> None:
        conn = sqlite3.connect(root / module.LEDGER_FILE)
        # WAL, as each tool opens its live ledger: a plain read-only open of an idle WAL ledger would leave
        # -wal and -shm files in the state root (G1 finding, 18 Dec 2026).
        self.assert_wal(conn)
        conn.executescript(module.LEDGER_SCHEMA)
        conn.execute("PRAGMA user_version = %d" % module.SCHEMA_VERSION)
        created = utc("2026-12-01T10:00")
        if tool == "member_core":
            conn.execute("INSERT INTO meta VALUES (1, 'xb268_member_benefits', 'ledger-1', ?, 'gid://shopify/Shop/1',"
                         " 'fake-store.example.com', ?, ?, ?)", (self.book, REF_KEY, created, FINGERPRINT))
        elif tool == "member_tags":
            conn.execute("INSERT INTO meta VALUES (1, 'xb268_member_tags', 'ledger-1', ?, 'gid://shopify/Shop/1',"
                         " 'fake-store.example.com', ?, ?, 'member-qualified,member-bday-month')",
                         (self.book, REF_KEY, created))
        elif tool == "member_removals":
            conn.execute("INSERT INTO meta VALUES (1, 'xb268_member_removals', 'ledger-1', ?, ?, ?, ?)",
                         (self.book, REF_KEY, created, FINGERPRINT))
        else:
            conn.execute("INSERT INTO meta VALUES (1, 'xb355_xt_till_status', 'ledger-1', ?, 'gid://shopify/Shop/1',"
                         " 'fake-store.example.com', ?, ?, 3)", (self.book, REF_KEY, created))
        conn.commit()
        conn.close()

    @staticmethod
    def assert_wal(conn: sqlite3.Connection) -> None:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"

    def _conn(self, tool: str) -> sqlite3.Connection:
        return sqlite3.connect(self.ledger(tool))

    def core_write(self, n: int, kind: str, at: str, state: str = "DONE") -> None:
        conn = self._conn("member_core")
        from_type = "GUEST" if kind == "upgrade" else "MEMBER"
        conn.execute("INSERT INTO writes(write_id, run_id, order_gid, kind, member_no, from_type, to_type,"
                     " expected_last_modified_local, expected_expiry_local, new_expiry_local, salt, state, created_at,"
                     " updated_at, deadline_at) VALUES (?, 'run-1', ?, ?, ?, ?, 'MEMBER', '2026-12-01T10:00:00.000',"
                     " NULL, '2027-12-31T00:00:00', 'salt', 'INTENT', ?, ?, ?)",
                     ("w-%d" % n, ORDER_GID + str(n), kind, MEMBER_NO, from_type, utc(at), utc(at), utc(at)))
        if state != "INTENT":
            conn.execute("UPDATE writes SET state = ?, post_last_modified_local = '2026-12-18T23:08:00.000',"
                         " updated_at = ? WHERE write_id = ?", (state, utc(at), "w-%d" % n))
        conn.commit()
        conn.close()

    def tag_write(self, n: int, op: str, at: str, state: str = "DONE") -> None:
        conn = self._conn("member_tags")
        conn.execute("INSERT INTO tag_writes(write_id, run_id, customer_gid, tag, op, reason, member_no, basis, state,"
                     " created_at, updated_at) VALUES (?, 'run-1', ?, 'member-qualified', ?, 'qualified', ?, 'sync155',"
                     " 'INTENT', ?, ?)", ("t-%d" % n, CUSTOMER_GID + str(n), op, MEMBER_NO, utc(at), utc(at)))
        if state != "INTENT":
            conn.execute("UPDATE tag_writes SET state = ?, updated_at = ? WHERE write_id = ?", (state, utc(at), "t-%d" % n))
        conn.commit()
        conn.close()

    def removal(self, n: int, kind: str, at: str, state: str = "DONE") -> None:
        conn = self._conn("member_removals")
        revoke = kind == "revoke"
        conn.execute("INSERT INTO removals(removal_id, run_id, kind, member_no, from_type, to_type,"
                     " expected_last_modified_local, expected_expiry_local, basis_expiry_local, day_local, order_gid,"
                     " core_write_id, salt, state, created_at, updated_at, deadline_at) VALUES (?, 'run-1', ?, ?,"
                     " 'MEMBER', 'GUEST', '2026-12-01T10:00:00.000', '2026-11-30T00:00:00', ?, '2026-12-19', ?, ?,"
                     " 'salt', 'INTENT', ?, ?, ?)",
                     ("rm-%d" % n, kind, MEMBER_NO, "2026-11-30T00:00:00" if revoke else None,
                      ORDER_GID if revoke else None, "w-1" if revoke else None, utc(at), utc(at), utc(at)))
        if state != "INTENT":
            conn.execute("UPDATE removals SET state = ?, post_last_modified_local = '2026-12-19T01:00:00.000',"
                         " updated_at = ? WHERE removal_id = ?", (state, utc(at), "rm-%d" % n))
        conn.commit()
        conn.close()

    def restore(self, n: int, removal_n: int, at: str, state: str = "DONE") -> None:
        conn = self._conn("member_removals")
        conn.execute("INSERT INTO restores(restore_id, removal_id, run_id, member_no, from_type, to_type,"
                     " expected_last_modified_local, expected_expiry_local, salt, state, created_at, updated_at,"
                     " deadline_at) VALUES (?, ?, 'run-2', ?, 'GUEST', 'MEMBER', '2026-12-19T01:00:00.000',"
                     " '2026-11-30T00:00:00', 'salt', 'INTENT', ?, ?, ?)",
                     ("rs-%d" % n, "rm-%d" % removal_n, MEMBER_NO, utc(at), utc(at), utc(at)))
        if state == "DONE":
            conn.execute("UPDATE restores SET state = 'DONE', post_last_modified_local = '2026-12-19T02:00:00.000',"
                         " updated_at = ? WHERE restore_id = ?", (utc(at), "rs-%d" % n))
        elif state != "INTENT":
            conn.execute("UPDATE restores SET state = ?, updated_at = ? WHERE restore_id = ?",
                         (state, utc(at), "rs-%d" % n))
        conn.commit()
        conn.close()

    def code_write(self, n: int, op: str, before, after, at: str, state: str = "DONE", code: int | None = None) -> None:
        """One code write, on fake code ``code`` (default: its own code ``n``)."""
        conn = self._conn("xt_till")
        code = n if code is None else code
        conn.execute("INSERT INTO code_writes(write_id, run_id, code_gid, code_name, op, value_before, value_after,"
                     " in_store, online, state, created_at, updated_at) VALUES (?, 'run-1', ?, ?, ?, ?, ?, 1, 0,"
                     " 'INTENT', ?, ?)", ("c-%d" % n, CODE_GID + str(code), CODE_NAME + str(code), op, before, after,
                                          utc(at), utc(at)))
        if state != "INTENT":
            conn.execute("UPDATE code_writes SET state = ?, updated_at = ? WHERE write_id = ?", (state, utc(at), "c-%d" % n))
        conn.commit()
        conn.close()

    def settings(self, **overrides) -> dict:
        raw = {"schema": proof.SETTINGS_SCHEMA, "status_dir": str(self.status_dir),
               "tool_configs": dict(self.configs)}
        raw["tool_configs"].update(overrides)
        return proof.parse_settings(raw)


class FakeWriter:
    """Stands in for the exporters' publish_verified: writes the bytes in place."""

    def __init__(self) -> None:
        self.calls = 0

    def publish_verified(self, target, data, tag):
        self.calls += 1
        Path(target).write_bytes(data)


def run_proof(ledgers: Ledgers, **overrides) -> tuple[int, dict, dict | None]:
    writer = FakeWriter()
    code, summary = proof.ProofRun(clock=lambda: NOW,
                                   folder_factory=lambda s: proof.StatusFolder(s, writer=lambda: writer)).run(
        ledgers.settings(**overrides))
    target = ledgers.status_dir / proof.STATUS_NAME
    status = json.loads(target.read_text(encoding="utf-8")) if target.exists() else None
    return code, summary, status


def snapshot(folder: Path) -> dict:
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns, p.read_bytes()) for p in sorted(folder.iterdir())}


class ProofFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.ledgers = Ledgers(self.base)

    def tearDown(self):
        self.tmp.cleanup()

    def test_counts_only_done_writes_by_kind_with_singapore_times(self):
        self.ledgers.core_write(1, "upgrade", "2026-12-18T23:07")
        self.ledgers.core_write(2, "extend", "2026-12-19T00:15")
        self.ledgers.core_write(3, "upgrade", "2026-12-19T00:30", state="UNCERTAIN")  # unclear: never proof
        self.ledgers.core_write(4, "upgrade", "2026-12-19T00:45", state="INTENT")
        self.ledgers.core_write(5, "upgrade", "2026-12-19T00:50", state="NOT_WRITTEN")
        self.ledgers.tag_write(1, "add", "2026-12-10T10:00")
        self.ledgers.tag_write(2, "add", "2026-12-10T10:01", state="REJECTED")
        self.ledgers.removal(1, "expire", "2026-12-19T01:00")
        self.ledgers.removal(2, "revoke", "2026-12-19T01:05", state="HELD")
        self.ledgers.restore(1, 1, "2026-12-19T02:00")
        self.ledgers.code_write(1, "limit", 3, 2, "2026-12-18T22:27")
        self.ledgers.code_write(2, "limit", None, 2, "2026-12-18T23:27")  # no earlier value: was 3
        self.ledgers.code_write(3, "limit", 1, 2, "2026-12-19T00:27")
        self.ledgers.code_write(4, "close", 1, None, "2026-12-19T01:27")
        self.ledgers.code_write(5, "undo_limit", 2, 3, "2026-12-19T02:27")
        self.ledgers.code_write(6, "limit", 2, 2, "2026-12-19T03:27")  # same value: no kind
        self.ledgers.code_write(7, "limit", 3, 1, "2026-12-19T04:27", state="UNCERTAIN")
        code, summary, status = run_proof(self.ledgers)
        self.assertEqual(code, 0)
        self.assertEqual(summary["status"], "written")
        proof.check_status(status)
        self.assertEqual(status["written_at"], "2026-12-19T15:25:03+08:00")
        tools = status["tools"]
        self.assertEqual(tools["member_core"]["actions"], {
            "upgrade": {"count": 1, "first_at": "2026-12-18T23:07", "times": ["2026-12-18T23:07"]},
            "extend": {"count": 1, "first_at": "2026-12-19T00:15", "times": ["2026-12-19T00:15"]}})
        self.assertEqual(tools["member_core"]["write_switch"], True)
        self.assertEqual(tools["member_core"]["book"], "live")
        self.assertEqual(tools["member_tags"]["actions"]["add"]["count"], 1)
        self.assertEqual(tools["member_tags"]["actions"]["remove"]["count"], 0)
        self.assertIsNone(tools["member_tags"]["actions"]["remove"]["first_at"])
        self.assertEqual(tools["member_tags"]["write_switch"], False)
        # The one expiry was put back by its restore, so it is not a standing write (see the M1 tests below).
        self.assertEqual({k: v["count"] for k, v in tools["member_removals"]["actions"].items()},
                         {"expire": 0, "revoke": 0, "restore": 1})
        self.assertEqual({k: v["count"] for k, v in tools["xt_till"]["actions"].items()},
                         {"limit_lowered": 2, "limit_raised": 1, "closed": 1, "undo": 1})
        self.assertEqual(tools["xt_till"]["actions"]["limit_lowered"]["times"], ["2026-12-18T23:27", "2026-12-18T22:27"])

    def test_a_removal_put_back_by_restore_is_not_proof(self):
        # G2 M1 (PR 536): an expiry or a revoke that `restore` put back (a DONE restore of that removal, the
        # ledger's own undo_list rule) is not a standing write, so it never counts as proof. A restore that is not
        # DONE puts nothing back. The restore still counts as its own kind.
        self.ledgers.removal(1, "expire", "2026-12-19T01:00")
        self.ledgers.restore(1, 1, "2026-12-19T02:00")
        self.ledgers.removal(2, "revoke", "2026-12-19T01:05")
        self.ledgers.restore(2, 2, "2026-12-19T02:05")
        self.ledgers.removal(3, "expire", "2026-12-19T03:00")  # stands
        self.ledgers.removal(4, "revoke", "2026-12-19T03:05")
        self.ledgers.restore(4, 4, "2026-12-19T04:00", state="UNCERTAIN")  # unclear: puts nothing back
        _, _, status = run_proof(self.ledgers)
        proof.check_status(status)
        actions = status["tools"]["member_removals"]["actions"]
        self.assertEqual({k: v["count"] for k, v in actions.items()}, {"expire": 1, "revoke": 1, "restore": 2})
        self.assertEqual(actions["expire"]["times"], ["2026-12-19T03:00"])
        self.assertEqual(actions["revoke"]["times"], ["2026-12-19T03:05"])

    def test_an_xt_limit_put_back_by_undo_is_not_proof(self):
        # G2 M1 (PR 536): undo-shopify puts a code's limit back to the one the tool first found, so every earlier
        # limit write on that code (lowered or raised) is undone by a later DONE undo_limit. A limit written after
        # the undo, writes on other codes and a close (undo never reopens a code) still stand; an unclear undo
        # puts nothing back.
        self.ledgers.code_write(1, "limit", 3, 1, "2026-12-19T01:00", code=1)
        self.ledgers.code_write(2, "limit", 1, 2, "2026-12-19T01:30", code=1)
        self.ledgers.code_write(3, "undo_limit", 2, 3, "2026-12-19T02:00", code=1)
        self.ledgers.code_write(4, "limit", 3, 2, "2026-12-19T03:00", code=1)  # after the undo: stands
        self.ledgers.code_write(5, "limit", 3, 2, "2026-12-19T01:10", code=2)  # another code: stands
        self.ledgers.code_write(6, "limit", 3, 2, "2026-12-19T01:20", code=3)
        self.ledgers.code_write(7, "undo_limit", 2, 3, "2026-12-19T02:10", code=3, state="UNCERTAIN")
        self.ledgers.code_write(8, "close", 2, None, "2026-12-19T01:40", code=4)
        _, _, status = run_proof(self.ledgers)
        proof.check_status(status)
        actions = status["tools"]["xt_till"]["actions"]
        self.assertEqual({k: v["count"] for k, v in actions.items()},
                         {"limit_lowered": 3, "limit_raised": 0, "closed": 1, "undo": 1})
        self.assertEqual(actions["limit_lowered"]["times"], ["2026-12-19T03:00", "2026-12-19T01:20", "2026-12-19T01:10"])

    def test_a_close_and_an_earlier_undo_on_one_code_still_count_after_a_later_undo(self):
        # #268 row 19 (PR 536 G2r2 L6): a later DONE undo_limit on a code puts back only its limit writes. The
        # close on that code (undo never reopens a code) and the earlier undo still stand and still count.
        self.ledgers.code_write(1, "limit", 3, 2, "2026-12-19T01:00", code=1)
        self.ledgers.code_write(2, "close", 2, None, "2026-12-19T01:30", code=1)
        self.ledgers.code_write(3, "undo_limit", 2, 3, "2026-12-19T02:00", code=1)
        self.ledgers.code_write(4, "undo_limit", 3, 3, "2026-12-19T03:00", code=1)
        _, _, status = run_proof(self.ledgers)
        proof.check_status(status)
        actions = status["tools"]["xt_till"]["actions"]
        self.assertEqual({k: v["count"] for k, v in actions.items()},
                         {"limit_lowered": 0, "limit_raised": 0, "closed": 1, "undo": 2})
        self.assertEqual(actions["closed"]["times"], ["2026-12-19T01:30"])
        self.assertEqual(actions["undo"]["times"], ["2026-12-19T03:00", "2026-12-19T02:00"])

    def test_an_undone_write_alone_leaves_the_tool_on_the_list(self):
        # G2 M1 end to end: the writer's file, judged by the daily health check with the example's proof rules,
        # keeps a tool listed when its only qualifying write was put back.
        sys.path.insert(0, str(ROOT / "scripts"))
        import xb_daily_health as health

        self.ledgers.code_write(1, "limit", 3, 2, "2026-12-19T01:00", code=1)
        self.ledgers.code_write(2, "undo_limit", 2, 3, "2026-12-19T02:00", code=1)
        self.ledgers.removal(1, "expire", "2026-12-19T01:00")
        self.ledgers.restore(1, 1, "2026-12-19T02:00")
        self.ledgers.removal(2, "revoke", "2026-12-19T01:05")
        _, _, status = run_proof(self.ledgers)
        now = NOW.astimezone(health.SGT)
        rules = {"xt_till": {"switched_on": "2026-12-18T00:00", "proof_from": None, "rules": None, "checks_done": []},
                 "member_removals": {"switched_on": "2026-12-18T00:00", "proof_from": None, "rules": None,
                                     "checks_done": []}}
        parsed = health.WriteProof.parse({"folder": str(self.base / "drive"), "stale_hours": 6, "tools": rules}, now)
        listed = {entry["tool"]: entry for entry in health.WriteProof.judge(parsed, status, now)}
        self.assertEqual(listed["xt_till"]["needs"], [{"kinds": ["limit_lowered"], "min": 1, "have": 0}])
        self.assertEqual(listed["member_removals"]["needs"], [{"kinds": ["expire"], "min": 1, "have": 0}])

    def test_no_member_customer_order_or_code_value_reaches_the_file(self):
        self.ledgers.core_write(1, "upgrade", "2026-12-18T23:07")
        self.ledgers.tag_write(1, "add", "2026-12-10T10:00")
        self.ledgers.removal(1, "revoke", "2026-12-19T01:00")
        self.ledgers.code_write(1, "limit", 3, 2, "2026-12-18T22:27")
        _, summary, status = run_proof(self.ledgers)
        text = (self.ledgers.status_dir / proof.STATUS_NAME).read_text(encoding="utf-8") + json.dumps(summary)
        for secret in SECRETS + (str(self.base), self.base.name):
            self.assertNotIn(secret, text)
        # With the date-times taken out, no run of 4 digits is left (part of a member number or an id).
        without_times = re.sub(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}\+08:00)?", "", text)
        self.assertIsNone(re.search(r"\d{4}", without_times))
        self.assertNotIn("gid", text.lower())

    def test_the_ledger_is_opened_read_only_and_refuses_any_write(self):
        for immutable in (True, False):
            conn = proof.open_ledger(self.ledgers.ledger("member_core"), immutable)
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute("UPDATE meta SET ledger_id = 'x'")
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute("CREATE TABLE extra(x)")
                self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            finally:
                conn.close()

    def test_every_connect_is_mode_ro_with_query_only(self):
        calls, pragmas = [], []
        real = sqlite3.connect

        class Spy:
            def __init__(self, conn):
                self.conn = conn

            def execute(self, sql, *args):
                pragmas.append(sql)
                return self.conn.execute(sql, *args)

            def close(self):
                self.conn.close()

        def spy(database, *args, **kwargs):
            calls.append((database, kwargs.get("uri")))
            return Spy(real(database, *args, **kwargs))

        self.ledgers.core_write(1, "upgrade", "2026-12-18T23:07")
        with mock.patch.object(proof.sqlite3, "connect", spy):
            run_proof(self.ledgers)
        # Idle ledgers (no tool has them open): read only and immutable, so SQLite creates no file at all.
        self.assertEqual(len(calls), 4)
        for database, uri in calls:
            self.assertTrue(str(database).startswith("file:") and str(database).endswith("?mode=ro&immutable=1"),
                            database)
            self.assertIs(uri, True)
        self.assertEqual(pragmas.count("PRAGMA query_only=ON"), 4)
        # A ledger a tool has open: read only with SQLite's normal read locks (it sees the tool's committed write).
        calls.clear()
        tool = sqlite3.connect(self.ledgers.ledger("member_core"))
        try:
            tool.execute("SELECT 1 FROM meta").fetchall()  # a tool holds the ledger open: -wal and -shm exist
            self.ledgers.core_write(2, "extend", "2026-12-19T00:07")
            with mock.patch.object(proof.sqlite3, "connect", spy):
                _, _, status = run_proof(self.ledgers)
        finally:
            tool.close()
        core = [database for database, _ in calls if "member_benefits" in str(database)]
        self.assertEqual(len(core), 1)
        self.assertTrue(str(core[0]).endswith("?mode=ro"), core)
        self.assertEqual(status["tools"]["member_core"]["actions"]["extend"]["count"], 1)

    def test_the_state_roots_are_left_exactly_as_they_were(self):
        self.ledgers.core_write(1, "upgrade", "2026-12-18T23:07")
        roots = [self.ledgers.ledger(tool).parent for tool in MODULES]
        before = [snapshot(root) for root in roots]
        run_proof(self.ledgers)
        after = [snapshot(root) for root in roots]
        self.assertEqual(before, after)  # no lock, -wal, -shm or journal file, and no byte changed

    def test_a_ledger_a_tool_has_open_gains_no_file(self):
        root = self.ledgers.ledger("member_tags").parent
        tool = sqlite3.connect(self.ledgers.ledger("member_tags"))
        try:
            tool.execute("SELECT 1 FROM meta").fetchall()  # the tool holds the ledger open: -wal and -shm exist
            before = sorted(path.name for path in root.iterdir())
            self.assertIn(proof.TOOLS["member_tags"].ledger_file + "-wal", before)
            run_proof(self.ledgers)
            self.assertEqual(sorted(path.name for path in root.iterdir()), before)
        finally:
            tool.close()

    def test_a_write_during_an_idle_read_is_read_again(self):
        self.ledgers.core_write(1, "upgrade", "2026-12-18T23:07")
        real = proof._read_open_ledger
        seen = []

        def tool_writes_meanwhile(spec, path, immutable):
            result = real(spec, path, immutable)
            seen.append((spec.ledger_file, immutable))
            if spec.ledger_file == proof.TOOLS["member_core"].ledger_file and len(
                    [name for name, _ in seen if name == spec.ledger_file]) == 1:
                self.ledgers.core_write(2, "upgrade", "2026-12-19T00:07")  # a tool run lands during the read
            return result

        with mock.patch.object(proof, "_read_open_ledger", tool_writes_meanwhile):
            _, _, status = run_proof(self.ledgers)
        self.assertEqual(status["tools"]["member_core"]["actions"]["upgrade"]["count"], 2)
        self.assertEqual([seen_ for seen_ in seen if "benefits" in seen_[0]],
                         [(proof.TOOLS["member_core"].ledger_file, True)] * 2)

    def test_a_ledger_that_keeps_changing_is_unreadable_never_guessed(self):
        real = proof._read_open_ledger
        writes = iter(range(2, 10))

        def tool_writes_every_time(spec, path, immutable):
            result = real(spec, path, immutable)
            if spec.ledger_file == proof.TOOLS["member_core"].ledger_file:
                self.ledgers.core_write(next(writes), "upgrade", "2026-12-19T00:07")
            return result

        with mock.patch.object(proof, "_read_open_ledger", tool_writes_every_time):
            _, _, status = run_proof(self.ledgers)
        self.assertEqual(status["tools"]["member_core"]["read"], "ledger_unreadable")
        self.assertEqual(status["tools"]["member_tags"]["read"], "ok")

    def test_no_lock_file_of_any_tool_is_touched(self):
        type_move = self.base / "type-move"
        type_move.mkdir()
        (type_move / "member_type_move.lock").write_text("held by another program", encoding="utf-8")
        before = snapshot(type_move)
        code, _, _ = run_proof(self.ledgers)
        self.assertEqual(code, 0)
        self.assertEqual(snapshot(type_move), before)
        source = (ROOT / "directlocal" / "xb_write_proof_status.py").read_text(encoding="utf-8")
        self.assertNotIn(".lock", source)
        self.assertNotIn("msvcrt", source)
        self.assertNotIn("_OwnerLock", source)

    def test_imports_none_of_the_write_tools(self):
        source = (ROOT / "directlocal" / "xb_write_proof_status.py").read_text(encoding="utf-8")
        imports = re.findall(r"^\s*(?:import|from)\s+([A-Za-z0-9_.]+)", source, re.M)
        self.assertEqual([name for name in imports if name.startswith("xb_")], [])

    def test_missing_unreadable_unknown_and_unconfigured_ledgers_carry_their_code(self):
        self.ledgers.ledger("member_core").unlink()
        self.ledgers.ledger("member_tags").write_bytes(b"not a database at all, just bytes" * 10)
        conn = sqlite3.connect(self.ledgers.ledger("member_removals"))
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.close()
        code, summary, status = run_proof(self.ledgers, xt_till=None)
        self.assertEqual(code, 0)
        self.assertEqual(summary["tools"], {"member_core": "ledger_missing", "member_tags": "ledger_unreadable",
                                            "member_removals": "ledger_not_recognised", "xt_till": "not_configured"})
        for entry in status["tools"].values():
            self.assertEqual((entry["book"], entry["write_switch"], entry["actions"]), (None, None, None))
        self.assertFalse(self.ledgers.ledger("member_core").exists())  # mode=ro never creates a ledger

    def test_another_tools_ledger_is_not_recognised(self):
        other = self.ledgers.ledger("member_removals")
        target = self.ledgers.ledger("member_core")
        target.write_bytes(other.read_bytes())
        conn = sqlite3.connect(target)
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
        conn.close()
        _, summary, _ = run_proof(self.ledgers)
        self.assertEqual(summary["tools"]["member_core"], "ledger_not_recognised")

    def test_unreadable_config_and_switch_that_is_not_a_bool(self):
        Path(self.ledgers.configs["member_tags"]).write_text("{not json", encoding="utf-8")
        config = json.loads(Path(self.ledgers.configs["xt_till"]).read_text())
        config["shopify_write_enabled"] = "yes"
        Path(self.ledgers.configs["xt_till"]).write_text(json.dumps(config), encoding="utf-8")
        _, summary, status = run_proof(self.ledgers)
        self.assertEqual(summary["tools"]["member_tags"], "config_unreadable")
        self.assertIsNone(status["tools"]["xt_till"]["write_switch"])

    def test_test_book_ledger_is_marked_test(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ledgers = Ledgers(Path(tmp.name), book="AED_TESTINGAPI")
        _, _, status = run_proof(ledgers)
        self.assertEqual({entry["book"] for entry in status["tools"].values()}, {"test"})

    def test_newest_times_only_but_the_whole_count(self):
        for n in range(25):
            self.ledgers.tag_write(n, "add", "2026-12-10T10:%02d" % n)
        _, _, status = run_proof(self.ledgers)
        block = status["tools"]["member_tags"]["actions"]["add"]
        self.assertEqual(block["count"], 25)
        self.assertEqual(len(block["times"]), proof.MAX_TIMES)
        self.assertEqual(block["times"][0], "2026-12-10T10:24")
        self.assertEqual(block["first_at"], "2026-12-10T10:00")

    def test_bad_ledger_time_is_unreadable_not_counted(self):
        self.ledgers.tag_write(1, "add", "2026-12-10T10:00")
        conn = sqlite3.connect(self.ledgers.ledger("member_tags"))
        conn.execute("DROP TRIGGER tag_writes_settled_stay")
        conn.execute("UPDATE tag_writes SET updated_at = 'yesterday'")
        conn.commit()
        conn.close()
        _, summary, _ = run_proof(self.ledgers)
        self.assertEqual(summary["tools"]["member_tags"], "ledger_unreadable")

    def test_status_folder_inside_a_state_root_is_refused_and_nothing_written(self):
        inside = self.ledgers.ledger("member_core").parent / "status"
        inside.mkdir()
        raw = {"schema": proof.SETTINGS_SCHEMA, "status_dir": str(inside), "tool_configs": dict(self.ledgers.configs)}
        writer = FakeWriter()
        code, summary = proof.ProofRun(clock=lambda: NOW, folder_factory=lambda s: proof.StatusFolder(
            s, writer=lambda: writer)).run(proof.parse_settings(raw))
        self.assertEqual((code, summary["code"]), (1, "status_dir_invalid"))
        self.assertEqual(writer.calls, 0)

    def test_a_write_failure_exits_1_with_a_closed_code(self):
        class Broken:
            def publish_verified(self, target, data, tag):
                raise OSError("disk full at C:\\private\\path")

        code, summary = proof.ProofRun(clock=lambda: NOW, folder_factory=lambda s: proof.StatusFolder(
            s, writer=lambda: Broken())).run(self.ledgers.settings())
        self.assertEqual((code, summary["status"], summary["code"]), (1, "not_written", "write_failed"))
        self.assertNotIn("private", json.dumps(summary))

    def test_written_through_the_drive_safe_writer_in_place(self):
        target = self.ledgers.status_dir / proof.STATUS_NAME
        target.write_text("old", encoding="utf-8")
        before = os.stat(target).st_ino
        code, _ = proof.ProofRun(clock=lambda: NOW).run(self.ledgers.settings())
        self.assertEqual(code, 0)
        proof.check_status(json.loads(target.read_text(encoding="utf-8")))
        if os.name != "nt":
            self.assertEqual(os.stat(target).st_ino, before)  # the same file, never renamed over
        self.assertEqual([p.name for p in self.ledgers.status_dir.iterdir()], [proof.STATUS_NAME])


class ContractTests(unittest.TestCase):
    def test_pinned_names_and_versions_match_the_tools(self):
        for tool, module in MODULES.items():
            spec = proof.TOOLS[tool]
            self.assertEqual(spec.ledger_file, module.LEDGER_FILE, tool)
            self.assertIn(module.SCHEMA_VERSION, spec.versions, tool)
            self.assertIn("tool = '%s'" % spec.meta_tool, module.LEDGER_SCHEMA, tool)
            for key in spec.switch_keys:
                self.assertIn('"%s"' % key, Path(module.__file__).read_text(encoding="utf-8"), (tool, key))
        self.assertEqual(proof.TOOLS["xt_till"].versions, xt.LEDGER_VERSIONS)

    def test_fixture_is_the_closed_contract(self):
        status = json.loads(FIXTURE.read_text(encoding="utf-8"))
        proof.check_status(status)

    def test_check_status_refuses_shapes_outside_the_contract(self):
        good = json.loads(FIXTURE.read_text(encoding="utf-8"))
        bad = []
        changed = json.loads(json.dumps(good))
        changed["tools"]["member_core"]["actions"]["upgrade"]["times"].append("2020-01-01T00:00")
        bad.append(changed)
        changed = json.loads(json.dumps(good))
        changed["tools"]["member_core"]["read"] = "proven"
        bad.append(changed)
        changed = json.loads(json.dumps(good))
        changed["tools"]["member_core"]["actions"]["member_no"] = {"count": 0, "first_at": None, "times": []}
        bad.append(changed)
        changed = json.loads(json.dumps(good))
        changed["tools"]["member_removals"]["actions"] = {}
        bad.append(changed)
        changed = json.loads(json.dumps(good))
        changed["extra"] = 1
        bad.append(changed)
        changed = json.loads(json.dumps(good))
        changed["written_at"] = "2026-12-19T07:25:03Z"
        bad.append(changed)
        for status in bad:
            with self.assertRaises(proof.ProofError):
                proof.check_status(status)

    def test_example_settings_parse_with_placeholders_refused(self):
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(set(raw["tool_configs"]), set(proof.TOOL_IDS))
        parsed = proof.parse_settings(raw)
        self.assertEqual(set(parsed["tool_configs"]), set(proof.TOOL_IDS))
        raw["status_dir"] = "C:\\REPLACE_WITH_DRIVE_FOLDER"
        with self.assertRaises(proof.ProofError):
            proof.parse_settings(raw)

    def test_settings_refusals(self):
        for raw in ({}, {"schema": "x", "status_dir": "C:\\a", "tool_configs": {}},
                    {"schema": proof.SETTINGS_SCHEMA, "status_dir": "relative", "tool_configs": {t: None for t in proof.TOOL_IDS}},
                    {"schema": proof.SETTINGS_SCHEMA, "status_dir": "C:\\a", "tool_configs": {"member_core": None}},
                    {"schema": proof.SETTINGS_SCHEMA, "status_dir": "C:\\a",
                     "tool_configs": {**{t: None for t in proof.TOOL_IDS}, "xt_till": "..\\x.json"}}):
            with self.assertRaises(proof.ProofError):
                proof.parse_settings(raw)

    def test_cli_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{}", encoding="utf-8")
            out = io.StringIO()
            self.assertEqual(proof.main(["run", "--config", str(bad)], out=out), 2)
            self.assertEqual(json.loads(out.getvalue()), {"status": "refused", "code": "settings_keys"})
            (Path(tmp) / "x").mkdir()
            ledgers = Ledgers(Path(tmp) / "x")
            good = Path(tmp) / "good.json"
            good.write_text(json.dumps({"schema": proof.SETTINGS_SCHEMA, "status_dir": str(ledgers.status_dir),
                                        "tool_configs": ledgers.configs}), encoding="utf-8")
            out = io.StringIO()
            self.assertEqual(proof.main(["check-config", "--config", str(good)], out=out), 0)
            self.assertEqual(json.loads(out.getvalue())["tool_configs"], {t: "ok" for t in proof.TOOL_IDS})
            self.assertEqual(json.loads(out.getvalue())["status_dir"], "ok")
            # The status folder inside a tool's state root (its private ledger folder) is refused before any run.
            inside = Path(json.loads(Path(ledgers.configs["member_core"]).read_text(encoding="utf-8"))["state_root"])
            bad = Path(tmp) / "inside.json"
            bad.write_text(json.dumps({"schema": proof.SETTINGS_SCHEMA, "status_dir": str(inside),
                                       "tool_configs": ledgers.configs}), encoding="utf-8")
            out = io.StringIO()
            self.assertEqual(proof.main(["check-config", "--config", str(bad)], out=out), 2)
            self.assertEqual(json.loads(out.getvalue()), {"status": "refused", "status_dir": "status_dir_invalid",
                                                          "tool_configs": {t: "ok" for t in proof.TOOL_IDS}})
            out = io.StringIO()
            writer = FakeWriter()
            run = proof.ProofRun(clock=lambda: NOW, folder_factory=lambda s: proof.StatusFolder(s, writer=lambda: writer))
            self.assertEqual(proof.main(["run", "--config", str(good)], out=out, run=run), 0)
            self.assertEqual(json.loads(out.getvalue())["status"], "written")


if __name__ == "__main__":
    unittest.main()
