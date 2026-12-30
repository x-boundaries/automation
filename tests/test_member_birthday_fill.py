"""#268 slice S2: the birthday month fill ``xb_member_birthday_fill``.

No PowerShell, AutoCount, Shopify or network. The engine runs through the real
Shopify client over ``FakeShop``, a small Shopify that keeps the documented
2026-10 rules of ``metafieldsSet`` (``compareDigest: null`` creates only when
the field does not exist, else ``STALE_OBJECT``; with no ``compareDigest`` it
overwrites, so a tool that forgets it fails here) and ``metafieldsDelete``. The
two link ledgers are made by the real tools' own code. Fake data only:
example names, a synthetic store, numbers built in code.

``StateTableTests`` has one test for each cell of the accepted plan's state
table (section 5, S2). Every test ends with the privacy check: no customer ID,
MemberNo, month name, name, phone or email in any output or stored summary.
"""

from __future__ import annotations

import ast
import contextlib
import http.client
import io
import itertools
import json
import re
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT / "tests"))

import test_member_tags as tmt  # noqa: E402  (the shared fakes; its tests are not collected here)
import xb_directlocal as dl  # noqa: E402
import xb_member_birthday_fill as bf  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_tags as mt  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402

STORE_GID, SHOP = tmt.STORE_GID, tmt.SHOP
customer_gid, sg = tmt.customer_gid, tmt.sg
# Wed 9 Dec 2026, 12:00 Singapore. In the past, so no test depends on the real date.
NOW = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
PHONE = str(80_000_000 + 1)  # made up
RUNBOOK = ROOT / "docs" / "autocount2-automation" / "member_birthday_fill_runbook.md"
FIELD_TYPE = "single_line_text_field"


def raw_config(root: Path, sync_root: Path, core_root: Path, **overrides) -> dict:
    value = {
        "schema": bf.CONFIG_SCHEMA, "state_root": str(root), "autocount_book": "AED_TESTINGAPI",
        "member_sync_state_root": str(sync_root), "member_core_state_root": str(core_root),
        "shopify": {"store_gid": STORE_GID, "shop_domain": SHOP, "api_version": "2026-10",
                    "auth": {"method": "client_credentials", "client_id_env": "XB_SHOPIFY_IMPORT_CLIENT_ID",
                             "client_secret_env": "XB_SHOPIFY_IMPORT_CLIENT_SECRET"}},
        "fill_write_enabled": True, "undo_write_enabled": True, "max_writes_per_call": 50, "max_writes_per_hour": 200,
    }
    value.update(overrides)
    return value


class FakeShop:
    """Shopify's HTTP side. ``fields[gid]`` is the birthday metafield or None;
    a GID that is not a key is a customer that is gone. ``script`` holds one
    mode per coming mutation (default ``ok``)."""

    def __init__(self, clock):
        self.clock = clock
        self.fields: dict[str, dict | None] = {}
        self.scopes = ["read_customers", "write_customers"]
        self.script: list[str] = []
        self.mutations: list[tuple[str, dict]] = []  # every mutation that reached Shopify
        self.reads: list[list[str]] = []
        self.before_mutation = None
        self.after_mutation = None
        self.fail_reads: dict[int, BaseException] = {}  # read number (from 1) -> error

    def put(self, gid: str, value: str, kind: str = FIELD_TYPE) -> dict:
        now = dl.ts(self.clock())
        old = self.fields.get(gid)
        self.fields[gid] = {"value": value, "type": kind, "createdAt": old["createdAt"] if old else now, "updatedAt": now}
        return self.fields[gid]

    def __call__(self, url, body, headers, timeout):
        request = json.loads(body.decode("utf-8"))
        query, variables = request["query"], request["variables"]
        if query == direct.SESSION_QUERY:
            return self.answer({"shop": {"id": STORE_GID, "myshopifyDomain": SHOP},
                                "currentAppInstallation": {"accessScopes": [{"handle": s} for s in self.scopes]}})
        if query.lstrip().startswith("query"):
            self.reads.append(list(variables["ids"]))
            if len(self.reads) in self.fail_reads:
                raise self.fail_reads[len(self.reads)]
            return self.answer({"nodes": [{"id": gid, "birthday": self.fields[gid]} if gid in self.fields else None for gid in variables["ids"]]})
        mode = self.script.pop(0) if self.script else "ok"
        if mode == "throttled":
            return self.raw({"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]})
        if self.before_mutation is not None:
            self.before_mutation()
        (entry,) = variables["metafields"]
        self.mutations.append((query, entry))
        if mode == "user_error":
            field = "metafieldsSet" if "metafieldsSet" in query else "metafieldsDelete"
            errors = [{"field": ["metafields", "0", "value"], "message": "secret text for " + entry["ownerId"]}]
            if field == "metafieldsSet":
                errors[0]["code"] = "INVALID_VALUE"
            return self.answer({field: {"metafields" if field == "metafieldsSet" else "deletedMetafields": None, "userErrors": errors}})
        if mode in ("timeout_unapplied", "server_error_unapplied"):
            if mode == "timeout_unapplied":
                raise direct.ShopifyDirectError("shopify_transport_failed", retryable=True)
            return direct.HttpResponse(500, {}, b"")
        data = self.set(entry) if "metafieldsSet" in query else self.delete(entry)
        if self.after_mutation is not None:
            self.after_mutation()
        if mode == "timeout_applied":
            raise direct.ShopifyDirectError("shopify_transport_failed", retryable=True)
        if mode == "incomplete_applied":
            raise http.client.IncompleteRead(b"")
        if mode == "crash_applied":
            raise KeyboardInterrupt
        if mode == "odd_answer":
            return self.answer({next(iter(data)): {"userErrors": []}})
        assert mode == "ok", mode
        return self.answer(data)

    def set(self, entry: dict) -> dict:
        gid = entry["ownerId"]
        old = self.fields.get(gid)
        if "compareDigest" in entry and entry["compareDigest"] is None and old is not None:
            return {"metafieldsSet": {"metafields": None, "userErrors": [
                {"field": ["metafields", "0"], "message": "stale", "code": "STALE_OBJECT"}]}}
        stored = self.put(gid, entry["value"], entry["type"])
        return {"metafieldsSet": {"metafields": [{"namespace": entry["namespace"], "key": entry["key"], **stored}], "userErrors": []}}

    def delete(self, entry: dict) -> dict:
        old = self.fields.get(entry["ownerId"])
        self.fields[entry["ownerId"]] = None
        return {"metafieldsDelete": {"deletedMetafields": [dict(entry) if old else None], "userErrors": []}}

    def answer(self, data):
        return self.raw({"data": data})

    @staticmethod
    def raw(value):
        return direct.HttpResponse(200, {}, json.dumps(value).encode("utf-8"))


class FakeBook:
    """AutoCount's ``sync-member-scan`` pages (MemberNo order)."""

    def __init__(self):
        self.members: dict[str, sync.Ac2Member] = {}
        self.fail: str | None = None

    def add(self, member_no, dob, member_type="MEMBER", active="T", expiry="2028-06-30"):
        self.members[member_no] = sync.Ac2Member(member_no, name="Alex Tan", mobile_phone=PHONE, email_address="alex@example.com", dob=dob,
                                                 member_type=member_type, is_active=active, expiry_date=expiry, no_shopify=False)

    def member_scan(self, after):
        if self.fail:
            raise dl.BridgeError(self.fail)
        return [self.members[no] for no in sorted(self.members) if no > after][:sync.BF2_SCAN_PAGE]


class Base(tmt.Base):
    """The tags tests' temp roots and link ledger makers, with this tool's
    config, ledger, fakes and its own privacy check."""

    RUN_KEYS = {"status", "command", "mode", "run_id", "counts", "alerts", "refs", "stopped"}
    KEYS = {"run": RUN_KEYS, "undo": RUN_KEYS, "settle": RUN_KEYS,
            "status": {"status", "command", "month_writes", "open_writes", "runs", "stop_file_present"}}
    CHECK_CONFIG_KEYS = {"status", "autocount_book", "api_version", "field", "fill_write_enabled", "undo_write_enabled", "max_writes_per_call",
                         "max_writes_per_hour", "ac2_credential", "ac2_login_mode"}

    def setUp(self):
        super().setUp()
        self.now = NOW
        self.outputs: list[dict] = []
        real = bf._emit

        def tee(value):
            self.outputs.append(json.loads(json.dumps(value)))
            real(value)
        for target in (mock.patch.object(bf, "_emit", tee), contextlib.redirect_stdout(io.StringIO())):
            target.__enter__()
            self.addCleanup(target.__exit__, None, None, None)
        self.shop = FakeShop(lambda: self.now)
        self.book = FakeBook()
        self.ledger = None
        self.make_sync()
        self.make_core()

    # -- privacy, after every test -------------------------------------------
    def assert_outputs_private(self) -> None:
        values = list(self.outputs)
        if (self.root / bf.LEDGER_FILE).is_file():
            values += [json.loads(r["summary"]) for r in self.rows("SELECT summary FROM runs WHERE summary IS NOT NULL")]
        for value in values:
            text = json.dumps(value)
            for word in ("gid://", "Alex", "example.com", PHONE, "secret text", *bf.MONTH_NAMES):
                self.assertNotIn(word, text)
            for secret in self.private:
                self.assert_no_tail(text, secret)
            # Codes, masked numbers and keyed refs only: no other run of 4 digits.
            slim = json.dumps({k: v for k, v in value.items() if k not in ("run_id", "refs", "api_version")})
            self.assertNotRegex(slim, r"[0-9]{4}")
            for entry in value.get("refs") or []:
                self.assertLessEqual(set(entry), {"ref", "code", "member_no_masked"})
                self.assertRegex(entry["ref"], r"^c-[0-9a-f]{20}\Z")
                self.assertRegex(entry.get("member_no_masked", "***123"), r"^\*{3,}[^*]{1,3}\Z")
            if value.get("status") == "refused":
                self.assertEqual(set(value), {"status", "code"})
            elif "command" in value:
                self.assertEqual(set(value), self.KEYS[value["command"]])
            elif set(value) != {"status"}:
                self.assertEqual(set(value), self.CHECK_CONFIG_KEYS)

    # -- fixtures --------------------------------------------------------------
    def cfg(self, **overrides) -> bf.FillConfig:
        return bf.parse_config(raw_config(self.root, self.sync_root, self.core_root, **overrides))

    def write_config(self, **overrides) -> Path:
        path = self.temp / "fill.json"
        path.write_text(json.dumps(raw_config(self.root, self.sync_root, self.core_root, **overrides)), encoding="utf-8")
        return path

    def client(self, *, fill=True, undo=True) -> bf.FillShopifyClient:
        return bf.FillShopifyClient(fill_enabled=fill, undo_enabled=undo, shop_domain=SHOP, api_version="2026-10",
                                    token_provider=direct.StaticTokenProvider("t" * 32), transport=self.shop, sleep=lambda s: None)

    def engine(self, **overrides) -> bf.FillEngine:
        config = self.cfg(**overrides)
        if self.ledger is None:
            self.ledger = bf.FillLedger(self.root, clock=lambda: self.now)
            self.addCleanup(self.ledger.close)
            self.ledger.init_meta(config)
        return bf.FillEngine(config, self.ledger, shopify=self.client(), ac2=self.book)

    def run_tool(self, apply=False, limit=None, **overrides) -> dict:
        return self.engine(**overrides).run(apply=apply, limit=limit)

    def undo(self, apply=False, limit=None, run=None, ref=None, **overrides) -> dict:
        return self.engine(**overrides).undo(apply=apply, limit=limit, run=run, ref=ref)

    def member(self, n: int, dob="1990-05-20", *, field=None, link="sync", customer=True, in_book=True, **book) -> str:
        gid, member_no = customer_gid(n), sg(n)
        self.private |= {gid, member_no}
        if in_book:
            self.book.add(member_no, dob, **book)
        if link == "sync":
            self.make_sync([(n, member_no)])
        elif link == "claim":
            self.make_core([(n, member_no)])
        if customer:
            self.shop.fields[gid] = None
            if field is not None:
                self.shop.put(gid, field)
        return gid

    def value(self, gid):
        field = self.shop.fields.get(gid)
        return None if field is None else field["value"]

    def rows(self, sql="SELECT * FROM month_writes ORDER BY rowid") -> list:
        conn = sqlite3.connect((self.root / bf.LEDGER_FILE).resolve().as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def states(self) -> list[tuple]:
        return [(r["op"], r["state"], r["code"]) for r in self.rows()]

    def filled(self, n=1, dob="1990-05-20") -> str:
        """Customer n, filled by a real apply."""
        gid = self.member(n, dob)
        self.assertEqual(self.run_tool(apply=True)["counts"]["filled"], 1)
        self.shop.mutations.clear()
        self.now += timedelta(minutes=1)
        return gid

    def uncertain(self, mode="timeout_applied", n=1) -> str:
        gid = self.member(n)
        self.shop.script = [mode]
        self.assertEqual(self.run_tool(apply=True)["stopped"], "write_uncertain")
        self.assertEqual(self.states(), [("fill", "UNCERTAIN", "shopify_transport_failed")])
        self.shop.mutations.clear()
        return gid


class TailInABirthdayReferenceTests(tmt.TailInAReference, Base):
    TOOL = bf

    def printed(self) -> list:
        return self.outputs

    def run_with_a_ref(self) -> dict:
        self.member(1)
        return self.run_tool(apply=True)


# --------------------------------------------------------------------------
# The state table, one test per cell
# --------------------------------------------------------------------------

class StateTableTests(Base):
    def only(self, result: dict, code: str) -> None:
        """The one linked customer falls in exactly this class."""
        counts = dict(result["counts"])
        self.assertEqual(counts.pop("linked_customers", 1), 1, result)
        self.assertEqual(counts, {code: 1}, result)

    def nothing_sent(self) -> None:
        self.assertEqual(self.shop.mutations, [])

    # Row 1: field empty, good date.
    def test_empty_field_dry_run_counts(self):
        gid = self.member(1)
        self.only(self.run_tool(), "would_fill")
        self.nothing_sent()
        self.assertIsNone(self.value(gid))
        self.assertEqual(self.states(), [])

    def test_empty_field_apply_writes_and_reads_back(self):
        gid = self.member(1)
        result = self.run_tool(apply=True)
        self.assertEqual(result["counts"], {"linked_customers": 1, "would_fill": 1, "filled": 1})
        self.assertEqual((result["alerts"], result["stopped"]), ([], None))
        self.assertEqual(self.value(gid), "May")
        # Never an overwrite: compareDigest is sent, and it is null.
        self.assertEqual(self.shop.mutations, [(bf.SET_MUTATION, {"ownerId": gid, "namespace": "membership", "key": "birthday_month",
                                                                  "type": FIELD_TYPE, "value": "May", "compareDigest": None})])
        self.assertEqual(self.shop.reads[-1], [gid])  # the read back, after the write
        self.assertEqual(len(self.shop.reads), 2)
        self.assertEqual(self.states(), [("fill", "DONE", None)])

    def test_empty_field_undo_removes_only_our_value(self):
        gid = self.filled()
        result = self.undo(apply=True)
        self.assertEqual(result["counts"], {"would_undo": 1, "undone": 1})
        self.assertIsNone(self.value(gid))
        self.assertEqual(self.shop.mutations, [(bf.DELETE_MUTATION, {"ownerId": gid, "namespace": "membership", "key": "birthday_month"})])
        self.assertEqual(self.states(), [("fill", "DONE", None), ("remove", "DONE", None)])

    # Row 2: field has any value.
    def test_any_value_dry_run_skips(self):
        for n, value in enumerate(("May", "March", "march", "3", "something else"), 1):
            self.member(n, field=value)
        result = self.run_tool()
        self.assertEqual(result["counts"], {"linked_customers": 5, "month_present": 5})

    def test_any_value_apply_skips(self):
        gids = {self.member(n, field=value): value for n, value in enumerate(("May", "March", "march", "3", "something else"), 1)}
        result = self.run_tool(apply=True)
        self.assertEqual(result["counts"], {"linked_customers": 5, "month_present": 5})
        self.nothing_sent()
        self.assertEqual({gid: self.value(gid) for gid in gids}, gids)

    def test_any_value_undo_skips(self):
        gid = self.filled()
        self.shop.put(gid, "June")  # changed by a person after the fill
        self.only(self.undo(apply=True), "undo_value_changed")
        self.nothing_sent()
        self.assertEqual(self.value(gid), "June")

    # Row 3: no date or a placeholder. A date in the future is neither: the
    # year is a typing mistake and only the month matters (owner, 22 Dec 2026).
    BAD_DATES = {"dob_missing": (None, "", "   "), "dob_unreadable": ("1990-02-31", "20/05/1990", "1990-5-2", "1990-05-20T00:00:00"),
                 "dob_placeholder": ("1753-01-01", "1900-01-01", "1900-12-31")}

    def test_no_date_dry_run_counts(self):
        n = 0
        for dobs in self.BAD_DATES.values():
            for dob in dobs:
                n += 1
                self.member(n, dob)
        self.assertEqual(self.run_tool()["counts"], {"linked_customers": n, **{code: len(dobs) for code, dobs in self.BAD_DATES.items()}})

    def test_no_date_apply_skips(self):
        n = 0
        for dobs in self.BAD_DATES.values():
            for dob in dobs:
                n += 1
                self.member(n, dob)
        self.assertNotIn("filled", self.run_tool(apply=True)["counts"])
        self.nothing_sent()

    def test_no_date_undo_skips(self):
        self.member(1, "1900-01-01")
        self.run_tool(apply=True)
        self.assertEqual(self.undo(apply=True)["counts"], {"undo_nothing_to_do": 1})
        self.nothing_sent()

    # Row 4: link conflict, voided or undone.
    def conflicts(self):
        """1 and 2 share a member; 3 has two members; 4's claim was voided in the member core."""
        for n in (1, 2, 3, 4):
            self.shop.fields[customer_gid(n)] = None
        self.book.add(sg(1), "1990-05-20")
        self.make_sync([(1, sg(1))])
        self.make_core([(2, sg(1))])
        self.make_sync([(3, sg(3))])
        self.make_core([(3, sg(33))])
        self.make_core([(4, sg(4))], unlinks=[4])
        for no in (sg(3), sg(33), sg(4)):
            self.book.add(no, "1990-05-20")

    def test_link_not_clean_dry_run_counts(self):
        self.conflicts()
        self.assertEqual(self.run_tool()["counts"], {"linked_customers": 4, "link_conflict_member": 2, "link_conflict_customer": 1,
                                                     "link_voided_or_undone": 1})

    def test_link_not_clean_apply_skips(self):
        self.conflicts()
        self.assertNotIn("would_fill", self.run_tool(apply=True)["counts"])
        self.nothing_sent()

    def test_link_not_clean_undo_skips(self):
        gid = self.member(1, link="claim")
        self.assertEqual(self.run_tool(apply=True)["counts"]["filled"], 1)
        self.shop.mutations.clear()
        self.make_core([], unlinks=[1])  # voided after the fill
        self.only(self.undo(apply=True), "undo_link_not_clean")
        self.nothing_sent()
        self.assertEqual(self.value(gid), "May")

    def test_a_voided_and_an_undone_sync_link_are_counted_and_skipped(self):
        for make in (tmt.make_voided_sync_ledger, tmt.make_undone_sync_ledger):
            with self.subTest(make=make.__name__):
                for path in self.sync_root.iterdir():
                    path.unlink()
                make(self.sync_root, STORE_GID, SHOP)
                for n in (1, 2, 3):
                    self.shop.fields[customer_gid(n)] = None
                    self.private.add(customer_gid(n))
                for n in (1, 2):
                    self.book.add(sg(n), "1990-05-20")
                counts = self.run_tool()["counts"]
                self.assertEqual(counts["link_voided_or_undone"], 1)
                self.assertEqual(counts["would_fill"], counts["linked_customers"] - 1)

    def test_a_claim_of_a_pair_undone_in_the_sync_is_counted_and_skipped(self):
        """#268 row 154: which pairs are linked is the member core's own answer."""

        for path in self.sync_root.iterdir():
            path.unlink()
        tmt.make_undone_sync_ledger(self.sync_root, STORE_GID, SHOP)
        self.make_core([(1, sg(1))])
        for n in (1, 2):
            self.shop.fields[customer_gid(n)] = None
            self.private.add(customer_gid(n))
            self.book.add(sg(n), "1990-05-20")
        counts = self.run_tool()["counts"]
        self.assertEqual((counts["link_voided_or_undone"], counts["would_fill"]), (1, 1))

    # Row 5: not an active, in-date MEMBER.
    NOT_VALID = {"member_not_member": {"member_type": "GUEST"}, "member_inactive": {"active": "F"}, "member_expired": {"expiry": "2026-12-08"},
                 "expiry_unreadable": {"expiry": None}, "member_active_unreadable": {"active": None}, "member_not_found": {"in_book": False}}

    def test_not_valid_member_dry_run_skips(self):
        for n, book in enumerate(self.NOT_VALID.values(), 1):
            self.member(n, **book)
        self.assertEqual(self.run_tool()["counts"], {"linked_customers": len(self.NOT_VALID), **{code: 1 for code in self.NOT_VALID}})

    def test_not_valid_member_apply_skips(self):
        for n, book in enumerate(self.NOT_VALID.values(), 1):
            self.member(n, **book)
        self.assertNotIn("would_fill", self.run_tool(apply=True)["counts"])
        self.nothing_sent()

    def test_not_valid_member_undo_removes_only_if_still_ours(self):
        ours, changed = self.member(1), self.member(2)
        self.run_tool(apply=True)
        for n in (1, 2):
            self.book.add(sg(n), "1990-05-20", member_type="GUEST")
        self.now += timedelta(minutes=1)
        self.shop.put(changed, "June")
        self.assertEqual(self.undo(apply=True)["counts"], {"would_undo": 1, "undo_value_changed": 1, "undone": 1})
        self.assertEqual((self.value(ours), self.value(changed)), (None, "June"))

    # Row 6: the customer is gone.
    def test_customer_gone_dry_run_counts(self):
        self.member(1, customer=False)
        self.only(self.run_tool(), "customer_not_found")

    def test_customer_gone_apply_skips(self):
        self.member(1, customer=False)
        self.only(self.run_tool(apply=True), "customer_not_found")
        self.nothing_sent()

    def test_customer_gone_undo_skips(self):
        gid = self.filled()
        del self.shop.fields[gid]
        self.only(self.undo(apply=True), "customer_not_found")
        self.nothing_sent()

    # Row 7: the answer is unknown.
    def test_unknown_answer_dry_run_counts_and_changes_nothing(self):
        self.uncertain()
        self.now += timedelta(hours=1)
        result = self.run_tool()
        self.only(result, "write_unresolved")
        self.assertEqual(self.states(), [("fill", "UNCERTAIN", "shopify_transport_failed")])

    def test_unknown_answer_apply_never_sends_again_and_settles_by_reading(self):
        self.uncertain("timeout_applied")
        result = self.run_tool(apply=True)
        self.assertEqual(result["counts"], {"write_settled_done": 1, "linked_customers": 1, "month_present": 1})
        self.nothing_sent()
        self.assertEqual(self.states(), [("fill", "DONE", "resolved_by_read")])

    def test_unknown_answer_undo_is_refused_until_settled(self):
        gid = self.uncertain("timeout_applied")
        result = self.undo(apply=True)
        self.only(result, "undo_refused_unsettled")
        self.assertEqual(result["alerts"], ["undo_refused_unsettled"])
        self.nothing_sent()
        self.assertEqual(self.value(gid), "May")
        self.assertEqual(self.engine().settle()["counts"], {"write_settled_done": 1})
        self.assertEqual(self.undo(apply=True)["counts"], {"would_undo": 1, "undone": 1})
        self.assertIsNone(self.value(gid))


# --------------------------------------------------------------------------
# Races, unknown answers, holds
# --------------------------------------------------------------------------

class RaceTests(Base):
    def test_a_value_typed_between_read_and_write_is_kept(self):
        gid = self.member(1)
        self.shop.before_mutation = lambda: self.shop.put(gid, "July")
        result = self.run_tool(apply=True)
        self.assertEqual(result["counts"], {"linked_customers": 1, "would_fill": 1, "month_typed_meanwhile": 1})
        self.assertEqual((self.value(gid), result["alerts"], result["stopped"]), ("July", [], None))
        self.assertEqual(self.states(), [("fill", "NOT_WRITTEN", "month_typed_meanwhile")])
        self.shop.before_mutation = None
        self.assertEqual(self.undo(apply=True)["counts"], {"undo_nothing_to_do": 1})
        self.assertEqual(self.value(gid), "July")

    def test_a_value_changed_right_after_the_write_is_an_alert_and_never_undone(self):
        gid = self.member(1)
        self.member(2)

        def change():
            self.now += timedelta(seconds=2)
            self.shop.put(gid, "July")
        self.shop.after_mutation = change
        result = self.run_tool(apply=True)
        self.assertEqual((result["stopped"], len(self.shop.mutations)), ("read_back_mismatch", 1))
        self.shop.after_mutation = None
        self.shop.mutations.clear()
        self.assertEqual(self.undo(apply=True)["counts"], {"undo_value_changed": 1})
        self.assertEqual((self.value(gid), self.shop.mutations), ("July", []))

    def test_the_same_month_saved_by_a_person_before_our_read_back_is_theirs(self):
        gid = self.member(1)

        def save_again():
            self.now += timedelta(seconds=2)
            self.shop.put(gid, self.value(gid))
        self.shop.after_mutation = save_again
        self.assertEqual(self.run_tool(apply=True)["stopped"], "read_back_mismatch")
        self.shop.after_mutation = None
        month = self.value(gid)
        self.assertEqual(self.undo(apply=True)["counts"], {"undo_value_changed": 1})
        self.assertEqual(self.value(gid), month)

    def test_the_same_month_saved_again_by_a_person_is_no_longer_ours(self):
        gid = self.filled()
        self.shop.put(gid, "May")  # the member confirms the same month on a form
        self.assertEqual(self.undo(apply=True)["counts"], {"undo_value_changed": 1})
        self.assertEqual(self.value(gid), "May")

    def test_a_value_changed_between_the_undo_plan_and_its_delete_is_kept(self):
        gid = self.filled()
        reads = len(self.shop.reads)
        real = self.shop.__class__.__call__

        def call(shop, url, body, headers, timeout):
            answer = real(shop, url, body, headers, timeout)
            if len(shop.reads) == reads + 1 and self.value(gid) == "May":
                shop.put(gid, "July")  # right after the undo's planning read
            return answer
        with mock.patch.object(FakeShop, "__call__", call):
            result = self.undo(apply=True)
        self.assertEqual(result["counts"], {"would_undo": 1, "undo_value_changed": 1})
        self.assertEqual((self.value(gid), self.shop.mutations), ("July", []))

    def test_an_unknown_answer_stops_the_call_at_once(self):
        for mode in ("timeout_applied", "timeout_unapplied", "server_error_unapplied", "incomplete_applied", "odd_answer"):
            with self.subTest(mode=mode):
                n = 1 + len(self.rows()) if self.ledger else 1
                before = len(self.shop.mutations)
                self.member(n)
                self.member(n + 100)
                self.shop.script = [mode]
                result = self.run_tool(apply=True)
                self.assertEqual((result["stopped"], len(self.shop.mutations) - before), ("write_uncertain", 1))
                # leave no open row for the next mode
                self.now += timedelta(minutes=11)
                self.engine().settle()
                for gid in list(self.shop.fields):
                    self.shop.fields[gid] = self.shop.fields[gid] or self.shop.put(gid, "June")

    def test_an_unapplied_write_stays_open_for_ten_minutes_then_may_be_planned_again(self):
        gid = self.uncertain("timeout_unapplied")
        result = self.run_tool(apply=True)  # it may still land
        self.assertEqual(result["counts"], {"linked_customers": 1, "write_unresolved": 1})
        self.assertEqual((result["alerts"], self.shop.mutations), (["write_unresolved"], []))
        self.now += bf.SETTLE_AFTER
        result = self.run_tool(apply=True)
        self.assertEqual(result["counts"], {"write_settled_not_written": 1, "linked_customers": 1, "would_fill": 1, "filled": 1})
        self.assertEqual(self.value(gid), "May")

    def test_the_same_month_typed_later_by_a_person_is_not_claimed_as_ours(self):
        gid = self.uncertain("timeout_unapplied")
        self.now += timedelta(hours=5)
        self.shop.put(gid, "May")
        self.settled_as_theirs(gid)
        self.assertEqual(self.undo(apply=True)["counts"], {"undo_nothing_to_do": 1})
        self.assertEqual(self.value(gid), "May")

    def settled_as_theirs(self, gid: str) -> None:
        """The month is a person's: its own code, with the customer to look at."""
        result = self.engine().settle()
        self.assertEqual((result["counts"], result["alerts"]), ({"write_settled_other_value": 1}, []))
        self.assertEqual([(r["ref"], r["code"]) for r in result["refs"]], [(self.ledger.ref("c", gid), "write_settled_other_value")])
        self.assertEqual(self.states()[-1], ("fill", "NOT_WRITTEN", "other_value_found"))

    def saved_again(self, gid: str, *months: str, after: timedelta) -> None:
        """A person saves the field, later, once per month given."""
        for month in months:
            self.now += after
            self.shop.put(gid, month)
        self.shop.mutations.clear()

    def test_a_month_saved_again_after_an_unknown_answer_is_theirs(self):
        """Our write landed but the answer was lost; then a person saved the
        same month: changed and changed back, or once, minutes later."""
        for n, (months, after) in enumerate(((("June", "May"), timedelta(hours=5)), (("May",), timedelta(minutes=2)),
                                             (("May",), timedelta(seconds=1))), 1):
            with self.subTest(months=months, after=after):
                gid = self.member(n)
                self.shop.script = ["timeout_applied"]
                self.assertEqual(self.run_tool(apply=True)["stopped"], "write_uncertain")
                self.saved_again(gid, *months, after=after)
                self.settled_as_theirs(gid)
                self.assertEqual(self.undo(apply=True)["counts"], {"undo_nothing_to_do": 1})
                self.assertEqual((self.value(gid), self.shop.mutations), ("May", []))

    def test_a_month_saved_again_after_a_failed_read_back_is_theirs(self):
        """Shopify's answer proved our write, so its times are kept, not the later ones."""
        gid = self.member(1)
        self.shop.fail_reads = {2: direct.ShopifyDirectError("shopify_access_denied")}
        self.assertEqual(self.run_tool(apply=True)["stopped"], "write_uncertain")
        self.saved_again(gid, "June", "May", after=timedelta(hours=1))
        self.assertEqual(self.engine().settle()["counts"], {"write_settled_done": 1})
        self.assertEqual(self.undo(apply=True)["counts"], {"undo_value_changed": 1})
        self.assertEqual((self.value(gid), self.shop.mutations), ("May", []))

    def test_a_proven_month_cleared_before_settle_counts_as_filled_and_is_never_put_back(self):
        """Shopify's answer proved the write and only our read back failed."""
        gid = self.member(1)
        self.shop.fail_reads = {2: direct.ShopifyDirectError("shopify_access_denied")}
        self.assertEqual(self.run_tool(apply=True)["stopped"], "write_uncertain")
        self.now += timedelta(hours=1)
        self.shop.fields[gid] = None  # a person clears it
        self.shop.mutations.clear()
        self.assertEqual(self.engine().settle()["counts"], {"write_settled_done": 1})
        self.assertEqual(self.states(), [("fill", "DONE", "proven_by_answer")])
        self.assertEqual(self.run_tool(apply=True)["counts"], {"linked_customers": 1, "held_filled_before": 1})
        self.assertEqual((self.value(gid), self.shop.mutations), (None, []))

    def test_a_month_a_person_took_over_and_cleared_is_never_put_back(self):
        """The write may have been ours, so filling again could fill twice."""
        for n, month in enumerate(("May", "June"), 1):
            with self.subTest(month=month):
                gid = self.member(n)
                self.shop.script = ["timeout_applied"]
                self.run_tool(apply=True)
                self.saved_again(gid, month, after=timedelta(minutes=2))
                self.engine().settle()
                self.shop.fields[gid] = None
                self.assertEqual(self.run_tool(apply=True)["counts"], {"linked_customers": n, "held_filled_before": n})
                self.assertEqual(self.shop.mutations, [])

    def test_another_month_typed_after_an_unapplied_write_is_not_ours(self):
        gid = self.uncertain("timeout_unapplied")
        self.now += timedelta(minutes=2)
        self.shop.put(gid, "June")
        self.settled_as_theirs(gid)
        self.assertEqual((self.undo(apply=True)["counts"], self.value(gid)), ({"undo_nothing_to_do": 1}, "June"))

    def test_a_crash_after_the_send_leaves_an_open_row_that_is_settled_by_reading(self):
        self.member(1)
        self.shop.script = ["crash_applied"]
        with self.assertRaises(KeyboardInterrupt):
            self.run_tool(apply=True)
        self.assertEqual(self.states(), [("fill", "INTENT", None)])
        self.shop.mutations.clear()
        self.assertEqual(self.engine().settle()["counts"], {"write_settled_done": 1})
        self.assertEqual(self.shop.mutations, [])

    def test_a_failed_read_back_is_unknown_not_done(self):
        for error in (direct.ShopifyDirectError("shopify_access_denied"), http.client.IncompleteRead(b"")):
            with self.subTest(error=type(error).__name__):
                n = 1 if self.ledger is None else 2
                self.member(n)
                self.shop.fail_reads = {len(self.shop.reads) + 2: error}
                result = self.run_tool(apply=True)
                self.assertEqual(result["stopped"], "write_uncertain")
                self.assertEqual(self.states()[-1], ("fill", "UNCERTAIN", "read_back_failed"))
                self.engine().settle()
                self.assertEqual(self.states()[-1], ("fill", "DONE", "proven_by_answer"))

    def test_a_delete_answered_as_done_with_our_month_still_there_is_unknown(self):
        gid = self.filled()
        kept = dict(self.shop.fields[gid])
        self.shop.after_mutation = lambda: self.shop.fields.__setitem__(gid, kept)
        result = self.undo(apply=True)
        self.assertEqual((result["stopped"], "undone" in result["counts"]), ("write_uncertain", False))
        self.assertEqual(self.states()[-1], ("remove", "UNCERTAIN", "read_back_failed"))

    def test_an_unknown_undo_is_settled_by_reading(self):
        for mode, minutes, state in (("timeout_applied", 0, "DONE"), ("timeout_unapplied", 10, "NOT_WRITTEN")):
            with self.subTest(mode=mode):
                n = 1 if mode == "timeout_applied" else 2
                gid = self.filled(n)
                self.shop.script = [mode]
                ref = self.ledger.ref("c", gid)
                self.assertEqual(self.undo(apply=True, ref=ref)["stopped"], "write_uncertain")
                self.shop.mutations.clear()
                self.assertEqual(self.undo(apply=True, ref=ref)["counts"], {"undo_refused_unsettled": 1})
                self.assertEqual(self.shop.mutations, [])
                self.now += timedelta(minutes=minutes)
                self.engine().settle()
                self.assertEqual(self.states()[-1][:2], ("remove", state))
        self.assertEqual(self.undo(apply=True, ref=ref)["counts"], {"would_undo": 1, "undone": 1})

    def test_an_unknown_undo_not_applied_stays_open_while_it_may_still_land(self):
        self.filled()
        self.shop.script = ["timeout_unapplied"]
        self.undo(apply=True)
        self.assertEqual(self.engine().settle()["counts"], {"write_unresolved": 1})

    def test_a_filled_customer_is_never_filled_again(self):
        gid = self.filled()
        self.undo(apply=True)
        self.shop.mutations.clear()
        self.assertEqual(self.run_tool(apply=True)["counts"], {"linked_customers": 1, "held_filled_before": 1})  # undone
        other = self.filled(2)
        self.shop.fields[other] = None  # cleared by a person
        self.assertEqual(self.run_tool(apply=True)["counts"], {"linked_customers": 2, "held_filled_before": 2})
        self.assertEqual((self.shop.mutations, self.value(gid), self.value(other)), ([], None, None))

    def test_a_refused_month_stops_the_call_and_is_held(self):
        self.member(1)
        self.member(2)
        self.shop.script = ["user_error"]
        result = self.run_tool(apply=True)
        self.assertEqual((result["stopped"], len(self.shop.mutations)), ("shopify_user_error", 1))
        self.assertEqual(self.states(), [("fill", "REJECTED", "shopify_user_error")])
        result = self.run_tool(apply=True)
        self.assertEqual(result["counts"], {"linked_customers": 2, "held_rejected": 1, "would_fill": 1, "filled": 1})

    def test_a_throttled_answer_is_retried_and_a_spent_budget_is_not_written(self):
        gid = self.member(1)
        self.shop.script = ["throttled", "ok"]
        self.assertEqual(self.run_tool(apply=True)["counts"]["filled"], 1)
        self.assertEqual(self.value(gid), "May")
        self.member(2)
        self.shop.script = ["throttled"] * 4
        result = self.run_tool(apply=True)
        self.assertEqual(result["stopped"], "shopify_retry_budget_exhausted")
        self.assertEqual(self.states()[-1], ("fill", "NOT_WRITTEN", "shopify_retry_budget_exhausted"))


# --------------------------------------------------------------------------
# Switches, caps, stop file, reads
# --------------------------------------------------------------------------

class GuardTests(Base):
    def test_apply_and_undo_need_their_own_switch(self):
        self.member(1)
        self.assertEqual(self.code(lambda: self.run_tool(apply=True, fill_write_enabled=False)), "birthday_fill_write_disabled")
        self.assertEqual(self.code(lambda: self.undo(apply=True, undo_write_enabled=False)), "birthday_undo_write_disabled")
        self.assertEqual((self.shop.reads, self.shop.mutations, self.rows("SELECT * FROM runs")), ([], [], []))
        self.assertEqual(self.run_tool(fill_write_enabled=False)["counts"]["would_fill"], 1)

    def test_caps(self):
        for n in range(1, 8):
            self.member(n)
        result = self.run_tool(apply=True, max_writes_per_call=3, max_writes_per_hour=5)
        self.assertEqual((result["counts"]["filled"], result["counts"]["not_sent_call_cap"]), (3, 4))
        result = self.run_tool(apply=True, max_writes_per_call=3, max_writes_per_hour=5)
        self.assertEqual((result["counts"]["filled"], result["counts"]["not_sent_hour_cap"]), (2, 2))
        result = self.run_tool(apply=True, max_writes_per_call=3, max_writes_per_hour=5)
        self.assertEqual((result["counts"].get("filled"), result["counts"]["not_sent_hour_cap"]), (None, 2))
        self.assertEqual(result["alerts"], [])
        self.now += timedelta(minutes=60, seconds=1)
        self.assertEqual(self.run_tool(apply=True, max_writes_per_call=3, max_writes_per_hour=5)["counts"]["filled"], 2)

    def test_the_hour_cap_covers_the_whole_hour(self):
        caps = {"max_writes_per_call": 2, "max_writes_per_hour": 2}
        for n in range(1, 4):
            self.member(n)
        self.assertEqual(self.run_tool(apply=True, **caps)["counts"]["filled"], 2)
        self.now += timedelta(minutes=59)
        result = self.run_tool(apply=True, **caps)["counts"]
        self.assertEqual((result.get("filled"), result["not_sent_hour_cap"]), (None, 1))
        self.now += timedelta(minutes=2)
        self.assertEqual(self.run_tool(apply=True, **caps)["counts"]["filled"], 1)

    def test_every_send_counts_in_the_hour_cap(self):
        """A removal, a refused fill and an unknown one each use up one send."""
        self.filled(1)
        self.undo(apply=True)  # sends 1 and 2: a fill and its removal
        self.member(2)
        self.shop.script = ["user_error"]
        self.run_tool(apply=True)  # send 3: refused
        self.member(3)
        self.shop.script = ["timeout_unapplied"]
        self.run_tool(apply=True)  # send 4: unknown
        self.assertEqual([state[:2] for state in self.states()],
                         [("fill", "DONE"), ("remove", "DONE"), ("fill", "REJECTED"), ("fill", "UNCERTAIN")])
        self.member(4)
        self.assertEqual(self.run_tool(apply=True, max_writes_per_call=4, max_writes_per_hour=4)["counts"]["not_sent_hour_cap"], 1)
        self.assertEqual(self.run_tool(apply=True, max_writes_per_call=5, max_writes_per_hour=5)["counts"]["filled"], 1)

    def test_undo_shares_the_caps(self):
        for n in range(1, 5):
            self.member(n)
        self.run_tool(apply=True)
        result = self.undo(apply=True, max_writes_per_call=2, max_writes_per_hour=5)
        self.assertEqual((result["counts"].get("undone"), result["counts"]["not_sent_hour_cap"]), (1, 3))

    def test_max_only_lowers_the_call_cap(self):
        for n in range(1, 5):
            self.member(n)
        self.assertEqual(self.run_tool(apply=True, limit=1)["counts"]["filled"], 1)
        self.assertEqual(self.run_tool(apply=True, limit=50, max_writes_per_call=2)["counts"]["filled"], 2)
        self.assertEqual(self.code(lambda: self.run_tool(apply=True, limit=0)), "birthday_max_invalid")

    def test_the_stop_file_stops_every_write(self):
        gid = self.filled()
        self.member(2)
        stop = self.root / bf.STOP_FILE
        stop.write_text("", encoding="utf-8")
        for result in (self.run_tool(apply=True), self.undo(apply=True)):
            self.assertEqual((result["stopped"], result["alerts"]), ("stop_file_present", ["stop_file_present"]))
        self.assertEqual((self.shop.mutations, self.value(gid)), ([], "May"))
        self.assertEqual(self.run_tool()["stopped"], None)  # a dry run still counts

    def test_the_stop_file_is_checked_before_each_write(self):
        self.member(1)
        self.member(2)
        self.shop.after_mutation = lambda: (self.root / bf.STOP_FILE).write_text("", encoding="utf-8")
        result = self.run_tool(apply=True)
        self.assertEqual((result["counts"]["filled"], result["stopped"], len(self.shop.mutations)), (1, "stop_file_present", 1))

    def test_a_failed_scan_or_read_writes_nothing(self):
        self.member(1)
        self.book.fail = "bridge_read_timeout"
        result = self.run_tool(apply=True)
        self.assertEqual((result["stopped"], self.shop.mutations), ("bridge_read_timeout", []))
        self.book.fail = None
        self.shop.fail_reads = {1: direct.ShopifyDirectError("shopify_access_denied")}
        self.assertEqual(self.run_tool(apply=True)["stopped"], "shopify_access_denied")
        self.shop.fail_reads = {2: http.client.IncompleteRead(b"")}
        self.assertEqual(self.run_tool(apply=True)["stopped"], "shopify_transport_unmapped")
        self.assertEqual(self.shop.mutations, [])

    def test_a_full_page_that_does_not_advance_or_too_many_pages_stops(self):
        page = [sync.Ac2Member(f"M{i:05d}") for i in range(sync.BF2_SCAN_PAGE)]
        for scan in (lambda after: page, lambda after: [sync.Ac2Member(f"{after}Z{i:05d}") for i in range(sync.BF2_SCAN_PAGE)]):
            self.book.member_scan = scan
            self.assertEqual(self.run_tool(apply=True)["stopped"], "birthday_scan_incomplete")

    def test_two_members_with_one_number_are_left_alone(self):
        self.member(1)
        self.book.add(sg(1) + " ", "1980-01-01")
        self.assertEqual(self.run_tool()["counts"], {"linked_customers": 1, "member_reads_conflict": 1})

    def test_the_undo_selector(self):
        first = self.filled(1)
        run_id = self.rows()[0]["run_id"]
        second = self.filled(2)
        self.assertEqual(self.undo(run=run_id)["counts"], {"would_undo": 1})
        self.assertEqual(self.shop.mutations, [])
        self.undo(apply=True, run=run_id)
        self.assertEqual((self.value(first), self.value(second)), (None, "May"))
        self.undo(apply=True, ref=self.ledger.ref("c", second))
        self.assertIsNone(self.value(second))
        for selector in ({"run": "run-x"}, {"ref": "c-1"}, {"run": run_id, "ref": self.ledger.ref("c", second)}):
            self.assertEqual(self.code(lambda: self.undo(**selector)), "birthday_undo_selector_invalid")
        self.assertEqual(self.undo(run="run-" + "0" * 32)["counts"], {"undo_nothing_to_do": 1})

    def test_a_customer_linked_to_another_member_since_is_not_undone(self):
        gid = self.member(1, link="claim")
        self.run_tool(apply=True)
        self.shop.mutations.clear()
        self.make_core([], unlinks=[1])
        self.make_core([(1, sg(5))])
        self.private.add(sg(5))
        self.assertEqual(self.undo(apply=True)["counts"], {"undo_link_not_clean": 1})
        self.assertEqual((self.value(gid), self.shop.mutations), ("May", []))

    def test_the_expiry_day_is_the_singapore_day(self):
        """00:30 on 9 Dec in Singapore is still 8 Dec in UTC."""
        self.now = datetime(2026, 12, 8, 16, 30, tzinfo=timezone.utc)
        self.member(1, expiry="2026-12-08")
        self.member(2, expiry="2026-12-09")
        self.assertEqual(self.run_tool()["counts"], {"linked_customers": 2, "member_expired": 1, "would_fill": 1})

    def test_real_months(self):
        expected = {"1990-05-20": "May", "2000-03-01": "March", "2000-01-01": "January", "1901-01-01": "January", "1988-02-29": "February"}
        gids = {self.member(n, dob): month for n, (dob, month) in enumerate(expected.items(), 1)}
        self.run_tool(apply=True)
        self.assertEqual({gid: self.value(gid) for gid in gids}, gids)

    def test_a_birth_date_in_the_future_gives_its_month(self):
        """Staff typed the wrong year; the month is still the member's."""
        expected = {"2026-12-09": "December", "2026-12-10": "December", "2027-03-05": "March", "2062-08-17": "August"}
        gids = {self.member(n, dob): month for n, (dob, month) in enumerate(expected.items(), 1)}
        self.assertEqual(self.run_tool()["counts"], {"linked_customers": 4, "would_fill": 4})
        self.assertEqual(self.run_tool(apply=True)["counts"]["filled"], 4)
        self.assertEqual({gid: self.value(gid) for gid in gids}, gids)

    def test_every_linked_customer_is_in_exactly_one_class(self):
        self.member(1)
        self.member(2, field="May")
        self.member(3, None)
        self.member(4, customer=False)
        self.member(5, member_type="GUEST")
        counts = self.run_tool()["counts"]
        self.assertEqual(counts.pop("linked_customers"), sum(counts.values()))


# --------------------------------------------------------------------------
# Dates, client, bridge, ledger, config, CLI
# --------------------------------------------------------------------------

class DateRuleTests(unittest.TestCase):
    def test_the_shared_rule_decides(self):
        """One rule for every tool: what ``birthday_metafield_value`` gives is
        the month, and what it refuses is a placeholder. No second copy."""
        with mock.patch.object(sync, "birthday_metafield_value", lambda dob, kind: "January"):
            for dob in ("1753-01-01", "1990-05-20", "2062-08-17"):
                self.assertEqual(bf.fill_month(dob), ("January", "ok"))
        with mock.patch.object(sync, "birthday_metafield_value", lambda dob, kind: None):
            self.assertEqual(bf.fill_month("1990-05-20"), (None, "dob_placeholder"))

    def test_the_shared_rule_has_its_placeholder_guard(self):
        """This tool has no guard of its own, so it must never ship without the shared one."""
        self.assertEqual([sync.birthday_metafield_value(dob, FIELD_TYPE) for dob in ("1753-01-01", "1900-01-01", "1900-12-31", "1901-01-01")],
                         [None, None, None, "January"])


class ClientTests(Base):
    def test_only_the_pinned_texts_and_each_mutation_behind_its_switch(self):
        source = (ROOT / "directlocal" / "xb_member_birthday_fill.py").read_text(encoding="utf-8")
        texts = [n.value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        self.assertEqual([t for t in texts if t.lstrip().startswith("mutation")], [bf.SET_MUTATION, bf.DELETE_MUTATION])
        off, fill, undo = self.client(fill=False, undo=False), self.client(undo=False), self.client(fill=False)
        self.assertEqual([[c._query_allowed(q) for q in (direct.SESSION_QUERY, bf.FIELDS_QUERY, bf.SET_MUTATION, bf.DELETE_MUTATION)]
                          for c in (off, fill, undo)],
                         [[True, True, False, False], [True, True, True, False], [True, True, False, True]])
        for other in (sync.CUSTOMER_CREATE_MUTATION, mt.TAGS_ADD_MUTATION, bf.SET_MUTATION + " "):
            self.assertFalse(self.client()._query_allowed(other))
        self.assertEqual(self.code(lambda: off.set_month(customer_gid(1), "May")), "shopify_query_not_pinned")
        self.assertEqual(self.code(lambda: off.delete_month(customer_gid(1))), "shopify_query_not_pinned")
        self.assertEqual(self.code(lambda: self.client().set_month("gid://shopify/Order/1", "May")), "birthday_customer_gid_invalid")
        self.assertEqual(self.code(lambda: self.client().set_month(customer_gid(1), "may")), "birthday_month_invalid")
        self.assertEqual(self.shop.mutations, [])

    def test_the_real_wiring_allows_a_mutation_only_with_its_command_apply_and_switch(self):
        env = {"XB_SHOPIFY_IMPORT_CLIENT_ID": "a" * 32, "XB_SHOPIFY_IMPORT_CLIENT_SECRET": "b" * 32}
        self.engine()
        allowed = {("run", True, True, False): {bf.SET_MUTATION}, ("run", True, True, True): {bf.SET_MUTATION},
                   ("undo", True, False, True): {bf.DELETE_MUTATION}, ("undo", True, True, True): {bf.DELETE_MUTATION}}
        for case in itertools.product(("run", "undo", "settle"), (False, True), (False, True), (False, True)):
            command, apply, fill, undo = case
            with self.subTest(command=command, apply=apply, fill=fill, undo=undo):
                config = self.cfg(fill_write_enabled=fill, undo_write_enabled=undo)
                shopify = bf.build_real_engine(config, self.ledger, environ=env, command=command, apply=apply).shopify
                self.assertEqual({q for q in (bf.SET_MUTATION, bf.DELETE_MUTATION) if shopify._query_allowed(q)}, allowed.get(case, set()))

    def test_the_session_must_be_this_store_with_exactly_the_import_apps_scopes(self):
        self.client().verify_session(store_gid=STORE_GID)
        self.assertEqual(self.code(lambda: self.client().verify_session(store_gid="gid://shopify/Shop/2")), "shopify_store_identity_mismatch")
        for scopes in (["read_customers"], ["write_customers"], ["read_customers", "write_customers", "read_orders"], []):
            self.shop.scopes = scopes
            self.assertEqual(self.code(lambda: self.client().verify_session(store_gid=STORE_GID)), "shopify_token_scope_not_expected")
            self.assertEqual(self.code(lambda: self.run_tool(apply=True)), "shopify_token_scope_not_expected")

    def test_pages_of_customers(self):
        gids = [customer_gid(n) for n in range(1, 252)]
        self.shop.fields = {gid: None for gid in gids}
        self.assertEqual(len(self.client().fields(gids)), 251)
        self.assertEqual([len(ids) for ids in self.shop.reads], [100, 100, 51])


class BridgeTests(Base):
    def bridge(self, *outputs):
        self.started = []
        queue = list(outputs)

        def popen(command, **kwargs):
            self.started.append(command)
            return tmt.FakeProcess(json.dumps(queue.pop(0)).encode("utf-8"))
        return bf.BirthdayReadBridgeClient(["powershell.exe", "-File", "bridge.ps1"], autocount_book="AED_TESTINGAPI",
                                           claims=self.temp / "claims-unused", popen=popen)

    def test_the_real_bridge_row_reaches_the_plan(self):
        self.member(1, in_book=False)
        row = {"member_no": sg(1), "name": "Alex Tan", "mobile_phone": None, "email_address": None, "dob": "1990-05-20", "member_type": "MEMBER",
               "is_active": "T", "expiry_date": "2028-06-30", "no_shopify": 0}
        self.book = self.bridge({"members": [row]})
        self.assertEqual(self.run_tool()["counts"], {"linked_customers": 1, "would_fill": 1})
        self.assertEqual(self.started[0][3:], ["-Operation", "sync-member-scan", "-EnableProductionAdapter", "-TargetBook", "AED_TESTINGAPI"])

    def test_no_other_operation_and_no_write_ever_starts(self):
        client = self.bridge()
        calls = [lambda: client.create_member("A1", {}, write_id="write-1"), lambda: client.lookup(None, ["A1"]), client.next_member_no,
                 lambda: client.changelog_inserts(None, 1, "Content"), client.book_check, lambda: client._read("write-once", {}),
                 lambda: client._start(["-Operation", "sync-member-scan", "-EnableProductionAdapter", "-FenceId", "f"]),
                 lambda: client.write_once(fence_id="f", claim_directory=self.temp, deadline=NOW, stdin_value={}, wait_seconds=1,
                                           on_started=lambda pid, created: None)]
        for call in calls:
            self.assertEqual(self.code(call), "birthday_autocount_operation_refused")
        self.assertEqual(self.started, [])


class LedgerTests(Base):
    def test_rows_are_kept_and_an_open_write_blocks_a_second_one(self):
        gid = self.uncertain("timeout_unapplied")
        conn = self.ledger.conn
        for sql in ("DELETE FROM month_writes", "UPDATE month_writes SET month = 'June'", "UPDATE month_writes SET state = 'INTENT'",
                    "DELETE FROM meta", "UPDATE meta SET ref_key = ref_key", "DELETE FROM runs"):
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                conn.execute(sql)
        with self.assertRaises(sqlite3.IntegrityError):  # the database itself refuses a second send
            self.ledger.add_intent(run_id="run-x", customer_gid=gid, member_no=sg(1), op="fill", month="May", fill_id=None)
        self.now += timedelta(hours=1)
        self.engine().settle()
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("UPDATE month_writes SET state = 'DONE'")

    def test_another_book_or_store_is_refused(self):
        self.engine()
        for change in ({"store_gid": "gid://shopify/Shop/9"},):
            shopify = {**raw_config(self.root, self.sync_root, self.core_root)["shopify"], **change}
            self.assertEqual(self.code(lambda: self.ledger.check_binding(self.cfg(shopify=shopify))), "birthday_ledger_binding_mismatch")

    def test_a_file_that_is_not_this_ledger_is_refused(self):
        with contextlib.closing(sqlite3.connect(self.root / bf.LEDGER_FILE)) as conn:
            conn.execute("CREATE TABLE other(x)")
            conn.commit()
        self.assertEqual(self.code(lambda: bf.FillLedger(self.root)), "birthday_ledger_not_recognised")
        (self.root / bf.LEDGER_FILE).unlink()


class ConfigTests(Base):
    def test_defaults_are_off(self):
        value = raw_config(self.root, self.sync_root, self.core_root)
        for key in ("fill_write_enabled", "undo_write_enabled", "max_writes_per_call", "max_writes_per_hour"):
            del value[key]
        config = bf.parse_config(value)
        self.assertEqual((config.fill_write_enabled, config.undo_write_enabled, config.max_writes_per_call, config.max_writes_per_hour),
                         (False, False, 5, 60))

    def test_refusals(self):
        shopify = raw_config(self.root, self.sync_root, self.core_root)["shopify"]
        cases = [({"max_writes_per_call": bad}, "birthday_config_max_writes_per_call_invalid") for bad in (0, 101, True, "5")]
        cases += [({"max_writes_per_hour": bad}, "birthday_config_max_writes_per_hour_invalid") for bad in (0, 301, None)]
        cases += [
            ({"max_writes_per_call": 50, "max_writes_per_hour": 20}, "birthday_config_max_writes_per_call_invalid"),
            ({"fill_write_enabled": "yes"}, "birthday_config_fill_write_enabled_invalid"),
            ({"undo_write_enabled": 1}, "birthday_config_undo_write_enabled_invalid"),
            ({"tags_write_enabled": True}, "birthday_config_keys_invalid"),
            ({"schema": mt.CONFIG_SCHEMA}, "birthday_config_schema_invalid"),
            ({"shopify": {**shopify, "api_version": "2026-07"}}, "birthday_config_api_version_invalid"),
            ({"shopify": {**shopify, "token_cache": "dpapi_current_user"}}, "birthday_config_token_cache_invalid"),
            ({"shopify": {**shopify, "shop_domain": "example.myshopify.com"}}, "birthday_config_store_not_qualified"),
            ({"member_core_state_root": ""}, "birthday_config_member_core_state_root_invalid"),
            ({"autocount_book": "AED_XBOUNDARIES"}, "birthday_config_ac2_credential_target_live_required"),
        ]
        for overrides, code in cases:
            with self.subTest(overrides=list(overrides), code=code):
                self.assertEqual(self.code(lambda: self.cfg(**overrides)), code)

    def test_the_state_root_is_this_tools_own(self):
        with tmt.private_root_allowed(self.temp / "elsewhere"):
            self.assertEqual(bf.state_root(self.cfg()), self.root.resolve())
            self.assertEqual(self.code(lambda: bf.state_root(self.cfg(member_sync_state_root=str(self.root)))), "birthday_state_root_shared")
            for name in (mt.LEDGER_FILE, sync.LEDGER_FILE):
                (self.root / name).write_bytes(b"")
                self.assertEqual(self.code(lambda: bf.state_root(self.cfg())), "birthday_state_root_shared")
                (self.root / name).unlink()

    def test_the_runbook_settings_file_parses_with_both_switches_off(self):
        (text,) = re.findall(r"```json\n(.*?)```", RUNBOOK.read_text(encoding="utf-8"), re.S)
        value = json.loads(text)
        ((gid, domain),) = dl.QUALIFIED_CONNECTOR_STORES.items()
        value["shopify"].update(store_gid=gid, shop_domain=domain)
        config = bf.parse_config(value)
        self.assertEqual((config.base.autocount_book, config.fill_write_enabled, config.undo_write_enabled, config.max_writes_per_call),
                         ("AED_XBOUNDARIES", False, False, 5))
        self.assertEqual(config.base.shopify.auth_env, {"client_id_env": "XB_SHOPIFY_IMPORT_CLIENT_ID",
                                                        "client_secret_env": "XB_SHOPIFY_IMPORT_CLIENT_SECRET"})


class CliTests(Base):
    def main(self, *argv, **overrides) -> tuple[int, dict]:
        path = self.write_config(**overrides)

        def factory(config, ledger):
            return bf.FillEngine(config, ledger, shopify=self.client(), ac2=self.book)
        with tmt.private_root_allowed(self.temp / "elsewhere"):
            code = bf.main([*argv, "--config", str(path)], engine_factory=factory, clock=lambda: self.now)
        return code, self.outputs[-1]

    def rows(self, sql="SELECT * FROM month_writes ORDER BY rowid") -> list:
        return super().rows(sql)

    def test_the_whole_path(self):
        gid = self.member(1)
        self.member(2, "1900-01-01")
        self.assertEqual(self.main("check-config")[0], 0)
        self.assertEqual(self.main("run"), (2, {"status": "refused", "code": "birthday_ledger_not_initialised"}))
        self.assertEqual(self.main("init"), (0, {"status": "initialised"}))
        self.assertEqual(self.main("init"), (0, {"status": "existing"}))
        code, out = self.main("run")
        self.assertEqual((code, out["mode"], out["counts"]), (0, "dry_run", {"linked_customers": 2, "would_fill": 1, "dob_placeholder": 1}))
        self.assertIsNone(self.value(gid))
        code, out = self.main("run", "--apply", "--max", "1")
        self.assertEqual((code, out["mode"], out["counts"]["filled"]), (0, "apply", 1))
        self.assertEqual(self.main("status")[1]["month_writes"], {"fill:DONE": 1})
        self.assertEqual(self.main("settle")[0], 0)
        code, out = self.main("undo", "--run", out["run_id"])
        self.assertEqual((out["mode"], out["counts"], self.value(gid)), ("dry_run", {"would_undo": 1}, "May"))
        self.assertEqual(self.main("undo", "--all", "--apply")[1]["counts"]["undone"], 1)
        self.assertIsNone(self.value(gid))

    def test_refusals_and_exit_codes(self):
        self.member(1)
        self.main("init")
        off = {"fill_write_enabled": False, "undo_write_enabled": False}
        self.assertEqual(self.main("run", "--apply", **off), (2, {"status": "refused", "code": "birthday_fill_write_disabled"}))
        self.assertEqual(self.main("undo", "--all", "--apply", **off), (2, {"status": "refused", "code": "birthday_undo_write_disabled"}))
        self.assertEqual(self.main("undo"), (2, {"status": "refused", "code": "birthday_undo_selector_invalid"}))
        self.assertEqual(self.main("undo", "--all", "--run", "run-" + "0" * 32)[1]["code"], "birthday_undo_selector_invalid")
        self.assertEqual(self.main("status", "--apply")[1]["code"], "birthday_option_not_for_command")
        self.assertEqual(self.main("run", "--all")[1]["code"], "birthday_option_not_for_command")
        self.assertEqual(self.shop.mutations, [])
        self.shop.script = ["timeout_unapplied"]
        self.assertEqual(self.main("run", "--apply")[0], 3)
        with contextlib.closing(bf.FillLedger(self.root)):
            self.assertEqual(self.main("run")[1]["status"], "refused")  # one owner at a time


if __name__ == "__main__":
    unittest.main()
