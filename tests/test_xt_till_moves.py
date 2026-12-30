"""#355 slice S2: the traveller type and the customer tag (``xb_xt_till_status``
engine step ``XtTripStep`` and ``xb_xt_till_moves``).

No AutoCount, Shopify, PowerShell or network. The engine runs against the S1
test fakes plus ``FakeAc2`` (the bridge client's ``member`` and ``save``,
over the same fake book the SQL reads) and ``TagShopify`` (the customer read
and the two tag mutations, over the codes' customer tags). The PowerShell
child is tested under real PowerShell in ``test_xt_till_moves_ps.py``. Fake
data only: example.com, built-in-code numbers.

The member core readiness row (slice S3) is faked
through the engine's ``core_traveller`` read: by default it names the
configured type, written now; ``self.core_marker`` overrides it.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
import sys
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT / "tests"))

import xb_directlocal as dl  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_type_move as tm  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402
import xb_xt_till_moves as mv  # noqa: E402
import xb_xt_till_status as xt  # noqa: E402
from test_xt_till_status import (  # noqa: E402
    NOW, SHOP, TODAY, Base, FakeTransport, code_gid, customer_gid, make_code, sg,
)

XT = "TREKKERS"
TAG = "trekkers-trip"
LM = "2026-11-01T09:00:00.000"
DIGEST = "sha256:" + "a" * 64


class FakeAc2:
    """The bridge client surface: ``member`` reads the fake book, ``save``
    applies a DONE save to it (as the child would) unless ``answer`` says
    otherwise."""

    def __init__(self, book):
        self.book = book
        self.saves: list[dict] = []
        self.reads: list[str] = []
        self.answer: mv.SaveOutcome | None = None
        self.read_error: str | None = None
        self.server_now = "2026-12-01T12:00:00"
        self.digest = DIGEST
        self.last_modified = LM

    def member(self, member_no, salt):
        assert mv.SALT_RE.fullmatch(salt)
        self.reads.append(member_no)
        if self.read_error:
            raise dl.BridgeError(self.read_error)
        member_type = self.book.members.get(member_no)
        if member_type is None:
            return mv.MemberRead(False, server_now_local=self.server_now)
        return mv.MemberRead(True, member_type=member_type, last_modified_local=self.last_modified, fields_digest=self.digest,
                             server_now_local=self.server_now)

    def save(self, payload, *, move_id, xt_type, deadline, on_started):
        mv.check_move_payload(payload, xt_type)
        assert mv.MOVE_ID_RE.fullmatch(move_id) and deadline.tzinfo is not None
        on_started(4242, None)
        self.saves.append(dict(payload))
        if self.answer is not None:
            return self.answer
        self.book.members[payload["member_no"]] = payload["to_type"]
        return mv.SaveOutcome("DONE", None, "2026-12-01T12:00:01.007", True)


class TagShopify:
    """Adds the S2 surface to the S1 ``FakeShopify``: the customer read and
    the tag mutations, which change the customer's tags on every code."""

    def __init__(self, base):
        self.base = base
        self.customers: dict[str, mv.Customer] = {}
        self.tag_writes: list[tuple[str, str, str]] = []
        self.tag_answer: tuple[str, str | None] | None = None

    def __getattr__(self, name):
        return getattr(self.base, name)

    def customer(self, gid):
        return self.customers.get(gid)

    def set_tag(self, op, gid, tag):
        mv.check_tag_write(op, gid, tag, TAG)
        self.tag_writes.append((op, gid, tag))
        state, code = self.tag_answer or (xt.DONE, None)
        if state == xt.DONE:
            for key, old in list(self.base.store.items()):
                if old.customer_gid == gid:
                    tags = set(old.customer_tags or ())
                    tags = tags | {tag} if op == "add" else tags - {tag}
                    self.base.store[key] = dataclasses.replace(old, customer_tags=tuple(sorted(tags)))
        return state, code


class TripBase(Base):
    def setUp(self):
        super().setUp()
        self.ac2 = FakeAc2(self.book)
        self.tagshop = TagShopify(self.shopify)
        self.busy = False
        self.now = NOW
        self.core_marker = None  # None: the member core knows the configured type, row written now, by its latest run

    @contextmanager
    def lock(self):
        if self.busy:
            raise dl.DirectLocalError("type_move_running")
        yield

    def core_traveller(self, config):
        def read():
            marker = self.core_marker
            if isinstance(marker, Exception):
                raise marker
            return marker if marker is not None else (config.xt_member_type, dl.ts(self.now), dl.ts(self.now))
        return read

    def trip_engine(self, config) -> xt.XtEngine:
        ledger = self.ledgers[0] if self.ledgers else self.ledger(config)
        return xt.XtEngine(config, ledger, shopify=self.tagshop, book=self.book, ac2=self.ac2, move_lock=self.lock,
                           writer_probe=lambda pid, created: "exited", core_traveller=self.core_traveller(config),
                           inputs=lambda: (list(self.sync_links), list(self.claims), list(self.voided)))

    def run_trip(self, *, apply=True, **overrides) -> dict:
        switches = {"ac2_write_enabled": True} if apply else {}
        switches.update(overrides)
        result = self.trip_engine(self.cfg(**switches)).run(apply=apply)
        self.assert_private(result)
        return result

    def traveller(self, n=1, *, member_type="GUEST", phone=True, link=True, tags=(), **kw) -> tuple[xt.XtCode, str]:
        """A live XT code whose customer's phone is the till MemberNo."""
        member_no = sg(n)
        if member_type is not None:
            self.book.members[member_no] = member_type
        if link and member_type is not None:
            self.sync_links.append((customer_gid(n), member_no))
        code = dataclasses.replace(make_code(n, phone_n=n if phone else None, **kw), customer_tags=tuple(tags))
        self.shopify.add(code)
        return code, member_no

    def use_up(self, code: xt.XtCode) -> None:
        self.shopify.store[code.gid] = dataclasses.replace(self.shopify.store[code.gid], online=3)

    def ledger_rows(self, table: str) -> list[sqlite3.Row]:
        return self.ledgers[0].conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()


# --------------------------------------------------------------------------
# The payload rules (Python's copy of the child's write boundary)
# --------------------------------------------------------------------------

def payload(kind="on", **values) -> dict:
    value = {key: None for key in mv.PAYLOAD_KEYS}
    value.update(kind=kind, member_no=sg(1), xt_member_type=XT, salt="c3" * 16)
    if kind == "on":
        value.update(from_type="GUEST", to_type=XT, expected_last_modified_local=LM)
    elif kind == "off":
        value.update(from_type=XT, to_type="GUEST", period_id="xp-" + "1" * 32)
    else:
        value.update(to_type=XT, alt_member_no=sg(1)[2:], name="Fake Traveller", register_date="2026-12-01")
    value.update(values)
    return value


class PayloadTests(unittest.TestCase):
    def test_each_kind_has_one_shape_and_member_is_never_a_source_or_target(self):
        """r2 2: the profile xt_status_p1 allows exactly three writes."""
        for kind in mv.MOVE_KINDS:
            mv.check_move_payload(payload(kind), XT)
        mv.check_move_payload(payload("on", from_type="Default"), XT)
        mv.check_move_payload(payload("off", to_type="Default"), XT)
        refused = [
            (payload("on", from_type="MEMBER"), "xt_type_not_allowed"), (payload("on", to_type="MEMBER"), "xt_type_not_allowed"),
            (payload("off", to_type="MEMBER"), "xt_type_not_allowed"), (payload("off", from_type="member "), "xt_type_not_allowed"),
            (payload("create", to_type="MEMBER"), "xt_type_not_allowed"), (payload("on", to_type="GUEST"), "xt_type_not_allowed"),
            (payload("off", to_type=XT), "xt_type_not_allowed"), (payload("on", from_type=XT), "xt_type_not_allowed"),
            (payload("on", xt_member_type="OTHER"), "xt_type_not_allowed"), (payload("on", expected_last_modified_local=None), "xt_request_invalid"),
            (payload("on", period_id="xp-" + "1" * 32), "xt_request_invalid"), (payload("off", period_id=None), "xt_request_invalid"),
            (payload("off", period_id="xp-bad"), "xt_request_invalid"), (payload("create", name=None), "xt_request_invalid"),
            (payload("create", name="a\x00b"), "xt_request_invalid"), (payload("create", register_date="1/12/2026"), "xt_request_invalid"),
            (payload("create", alt_member_no=sg(1)), "xt_request_invalid"), (payload("on", salt="xyz"), "xt_request_invalid"),
            (payload("on", member_no="has space"), "xt_request_invalid"), (payload("delete"), "xt_request_invalid"),
            ({**payload("on"), "extra": 1}, "xt_request_invalid"),
        ]
        for value, code in refused:
            with self.subTest(value=value):
                with self.assertRaises(dl.DirectLocalError) as caught:
                    mv.check_move_payload(value, XT)
                self.assertEqual(caught.exception.code, code)
        for bad_type in ("MEMBER", "Guest", "default", "has space"):
            with self.assertRaises(dl.DirectLocalError):
                mv.check_move_payload(payload("on", xt_member_type=bad_type, to_type=bad_type), bad_type)

    def test_create_fields_follow_the_sync_rules(self):
        """r2 3: name = first + last, MobilePhone = the phone MemberNo,
        RegisterDate = today, the sync's text check; no name: no create."""
        fields = mv.create_fields(first_name=" Fake ", last_name="Traveller", email="fake1@example.com", digits=sg(1), xt_type=XT,
                                  today=lambda: "2026-12-01")
        self.assertEqual(fields, {"name": "Fake Traveller", "mobile_phone": sg(1), "email_address": "fake1@example.com", "register_date": "2026-12-01"})
        self.assertEqual(mv.create_fields(first_name="Fake", last_name=None, email=None, digits=sg(1), xt_type=XT, today=lambda: "2026-12-01")["email_address"], None)
        self.assertIsNone(mv.create_fields(first_name=" ", last_name=None, email=None, digits=sg(1), xt_type=XT, today=lambda: "2026-12-01"))

    def test_save_outcomes(self):
        """The claim file is the only proof SaveMember was never reached."""
        ok = {"status": "saved", "save_invocation_count": 1, "readback_found": True, "readback_type_match": True, "fields_unchanged": True,
              "outbound_queue_changed": False, "changed_fields": ["MemberType"], "post_last_modified_local": "2026-12-01T12:00:01.007"}

        def run(**kw):
            return dl.WriteRun(**{"started": True, "exit_code": 0, "stdout": json.dumps(ok), **kw})

        self.assertEqual(mv.classify_save(run(), claim_exists=True, kind="on").state, "DONE")
        self.assertEqual(mv.classify_save(run(), claim_exists=False, kind="on"), mv.SaveOutcome("UNCERTAIN", "writer_outcome_invalid"))
        self.assertEqual(mv.classify_save(dl.WriteRun(started=False), claim_exists=False, kind="on").state, "NOT_WRITTEN")
        self.assertEqual(mv.classify_save(dl.WriteRun(started=False), claim_exists=True, kind="on").state, "UNCERTAIN")
        self.assertEqual(mv.classify_save(dl.WriteRun(started=True, timed_out=True, exited=False), claim_exists=False, kind="on").state, "UNCERTAIN")
        self.assertEqual(mv.classify_save(dl.WriteRun(started=True, timed_out=True, exited=True, exit_code=1), claim_exists=False, kind="on").state,
                         "NOT_WRITTEN")
        self.assertEqual(mv.classify_save(run(exit_code=3, stdout=""), claim_exists=True, kind="on").code, "fence_already_claimed")
        refused = run(exit_code=1, stdout=json.dumps({"error": "member_type_unknown"}))
        self.assertEqual(mv.classify_save(refused, claim_exists=False, kind="on"), mv.SaveOutcome("NOT_WRITTEN", "member_type_unknown"))
        self.assertEqual(mv.classify_save(refused, claim_exists=True, kind="on").state, "UNCERTAIN")
        skipped = run(stdout=json.dumps({"status": "skipped", "code": "member_no_taken"}))
        self.assertEqual(mv.classify_save(skipped, claim_exists=False, kind="create"), mv.SaveOutcome("SKIPPED", "member_no_taken"))
        self.assertEqual(mv.classify_save(skipped, claim_exists=True, kind="create").state, "UNCERTAIN")
        for change, code in ((("readback_type_match", False), "readback_type_mismatch"), (("fields_unchanged", False), "readback_fields_changed"),
                             (("outbound_queue_changed", True), "outbound_queue_changed"), (("post_last_modified_local", None), "readback_last_modified_missing")):
            value = dict(ok, **{change[0]: change[1]})
            outcome = mv.classify_save(run(stdout=json.dumps(value)), claim_exists=True, kind="on")
            self.assertEqual((outcome.state, outcome.code), ("HELD", code))
        self.assertEqual(mv.classify_save(run(stdout=json.dumps(dict(ok, save_invocation_count=2))), claim_exists=True, kind="on").state, "UNCERTAIN")

    def test_tag_write_variables(self):
        mv.check_tag_write("add", customer_gid(1), TAG, TAG)
        for op, gid, tag, code in (("set", customer_gid(1), TAG, "xt_tag_operation_not_offered"), ("add", code_gid(1), TAG, "xt_tag_customer_invalid"),
                                   ("add", customer_gid(1), "member-qualified", "xt_tag_not_allowed"), ("remove", customer_gid(1), TAG.upper(), "xt_tag_not_allowed")):
            with self.assertRaises(dl.DirectLocalError) as caught:
                mv.check_tag_write(op, gid, tag, TAG)
            self.assertEqual(caught.exception.code, code)

    def test_no_type_or_tag_name_in_code(self):
        """r2 2: the names live only in the configs."""
        for name in ("xb_xt_till_moves.py",):
            text = (ROOT / "directlocal" / name).read_text(encoding="utf-8")
            self.assertNotIn(XT, text.upper().replace("X-TREKKERS", ""))
            self.assertNotIn(TAG, text)


# --------------------------------------------------------------------------
# The tag client over Shopify's documented shapes
# --------------------------------------------------------------------------

class TagClientTests(unittest.TestCase):
    def client(self, answers, *, tags=True):
        transport = FakeTransport(answers)
        client = xt.XtShopifyClient(mutations_enabled=False, tag_mutations_enabled=tags, customer_tag=TAG, shop_domain=SHOP, api_version="2026-10",
                                    token_provider=direct.StaticTokenProvider("x" * 32), transport=transport, sleep=lambda s: None)
        return client, transport

    def test_add_and_remove_answers(self):
        added = {"tagsAdd": {"node": {"id": customer_gid(1), "tags": ["other", TAG]}, "userErrors": []}}
        client, transport = self.client([added])
        self.assertEqual(client.set_tag("add", customer_gid(1), TAG), (xt.DONE, None))
        self.assertEqual(transport.bodies[0]["variables"], {"id": customer_gid(1), "tags": [TAG]})
        self.assertIn("XbXtTillTagAdd", transport.bodies[0]["query"])
        removed = {"tagsRemove": {"node": {"id": customer_gid(1), "tags": ["other"]}, "userErrors": []}}
        client, _ = self.client([removed])
        self.assertEqual(client.set_tag("remove", customer_gid(1), TAG), (xt.DONE, None))
        still = {"tagsRemove": {"node": {"id": customer_gid(1), "tags": [TAG]}, "userErrors": []}}
        client, _ = self.client([still])
        self.assertEqual(client.set_tag("remove", customer_gid(1), TAG), (xt.UNCERTAIN, "tag_response_unproven"))
        rejected = {"tagsAdd": {"node": None, "userErrors": [{"field": ["id"], "message": "x"}]}}
        client, _ = self.client([rejected])
        self.assertEqual(client.set_tag("add", customer_gid(1), TAG), (xt.REJECTED, "shopify_user_error"))
        client, _ = self.client([500])
        self.assertEqual(client.set_tag("add", customer_gid(1), TAG)[0], xt.UNCERTAIN)

    def test_refused_before_any_request(self):
        client, transport = self.client([], tags=False)
        with self.assertRaises(direct.ShopifyDirectError):
            client.set_tag("add", customer_gid(1), TAG)
        client, transport = self.client([])
        with self.assertRaises(dl.DirectLocalError):
            client.set_tag("add", customer_gid(1), "member-qualified")
        self.assertEqual(transport.bodies, [])

    def test_customer_read(self):
        answer = {"customer": {"id": customer_gid(1), "firstName": "Fake", "lastName": "Traveller", "email": "fake1@example.com",
                               "defaultPhoneNumber": {"phoneNumber": "+" + sg(1)}}}
        client, transport = self.client([answer, {"customer": None}, {"customer": {"id": customer_gid(2)}}])
        customer = client.customer(customer_gid(1))
        self.assertEqual((customer.first_name, customer.phone), ("Fake", "+" + sg(1)))
        self.assertIsNone(client.customer(customer_gid(1)))
        with self.assertRaises(direct.ShopifyDirectError):
            client.customer(customer_gid(1))
        self.assertEqual(repr(customer), "Customer()")


# --------------------------------------------------------------------------
# The engine step
# --------------------------------------------------------------------------

class MoveTests(TripBase):
    def test_observe_counts_and_writes_nothing(self):
        self.traveller(1)
        result = self.run_trip(apply=False)
        self.assertEqual(result["counts"]["would_type_on"], 1)
        self.assertEqual((self.ac2.reads, self.ac2.saves, self.ledger_rows("type_moves")), ([], [], []))

    def test_observe_with_every_switch_on_reads_and_writes_nothing(self):
        """Layer 1 of 2: the trip step moves only in ``apply``, even with an
        AutoCount client and every write switch on."""
        self.traveller(1)
        result = self.run_trip(apply=False, ac2_write_enabled=True, tag_write_enabled=True)
        self.assertEqual(result["counts"]["would_type_on"], 1)
        self.assertEqual((self.ac2.reads, self.ac2.saves, self.tagshop.tag_writes), ([], [], []))
        self.assertEqual(self.ledger_rows("type_moves"), [])

    def test_real_engine_has_no_autocount_client_in_observe(self):
        """Layer 2 of 2: observe builds no AutoCount child client and a
        Shopify client that refuses every mutation, whatever the switches."""
        config = self.cfg(ac2_write_enabled=True, tag_write_enabled=True, shopify_write_enabled=True)
        ledger = self.ledger(config)
        environ = {name: "fake-" + str(i) * 32 for i, name in enumerate(sorted(config.shopify.auth_env.values()))}
        observe = xt.build_real_engine(config, ledger, environ=environ, apply=False)
        self.assertIsNone(observe.ac2)
        self.assertEqual((observe.shopify.mutations_enabled, observe.shopify.tag_mutations_enabled), (False, False))
        apply = xt.build_real_engine(config, ledger, environ=environ, apply=True)
        self.assertIsInstance(apply.ac2, mv.XtBridgeClient)
        self.assertEqual((apply.shopify.mutations_enabled, apply.shopify.tag_mutations_enabled), (True, True))
        self.assertIsNone(xt.build_real_engine(self.cfg(tag_write_enabled=True), ledger, environ=environ, apply=True).ac2)
        self.assertIsInstance(xt.build_real_engine(self.cfg(), ledger, environ=environ, apply=False, ac2_needed=True).ac2, mv.XtBridgeClient)

    def test_guest_moves_on_then_back_to_guest_when_the_code_is_used_up(self):
        """r2 2-3: GUEST -> type while the code is live; type -> GUEST after."""
        code, member_no = self.traveller(1)
        result = self.run_trip()
        self.assertEqual(result["counts"]["type_on"], 1)
        self.assertEqual(self.ac2.saves[0]["kind"], "on")
        self.assertEqual((self.ac2.saves[0]["from_type"], self.ac2.saves[0]["to_type"], self.ac2.saves[0]["expected_last_modified_local"]), ("GUEST", XT, LM))
        period = self.ledger_rows("periods")[0]
        self.assertEqual((period["origin"], period["original_type"], period["closed_at"]), ("moved", "GUEST", None))
        self.assertEqual(self.book.members[member_no], XT)
        self.assertEqual(self.run_trip()["counts"].get("type_on"), None)  # nothing more while live
        self.use_up(code)
        result = self.run_trip()
        self.assertEqual(result["counts"]["type_off"], 1)
        self.assertEqual((self.ac2.saves[-1]["kind"], self.ac2.saves[-1]["to_type"]), ("off", "GUEST"))
        self.assertEqual(self.ledger_rows("periods")[0]["close_reason"], "moved_off")
        self.assertEqual(self.book.members[member_no], "GUEST")
        self.assertNotIn("MEMBER", [s["to_type"] for s in self.ac2.saves] + [s["from_type"] for s in self.ac2.saves])

    def test_default_record_ends_at_guest_and_an_ended_code_ends_the_trip(self):
        """Owner rule: a trip ends at GUEST (unless MEMBER), whatever it was before."""
        code, member_no = self.traveller(1, member_type="Default")
        self.run_trip()
        self.assertEqual(self.ledger_rows("periods")[0]["original_type"], "Default")
        self.shopify.store[code.gid] = dataclasses.replace(code, ends_day=TODAY - timedelta(days=1))
        self.run_trip()
        self.assertEqual(self.book.members[member_no], "GUEST")

    def test_member_is_never_moved_and_a_period_ends_when_the_person_becomes_member(self):
        self.traveller(1, member_type="MEMBER")
        self.assertEqual((self.run_trip()["counts"].get("would_type_on"), self.ac2.saves), (None, []))
        code, member_no = self.traveller(2)
        self.run_trip()
        self.book.members[member_no] = "MEMBER"
        result = self.run_trip()
        self.assertEqual(result["counts"]["period_became_member"], 1)
        self.assertEqual(self.ledger_rows("periods")[0]["close_reason"], "became_member")
        self.assertEqual(len(self.ac2.saves), 1)  # no write to a MEMBER record

    def test_staff_change_wins_and_is_not_undone(self):
        code, member_no = self.traveller(1)
        self.run_trip()
        self.book.members[member_no] = "GUEST"  # staff took it off at the till
        result = self.run_trip()
        self.assertIn("xt_changed_at_till", result["alerts"])
        self.assertEqual(self.ledger_rows("periods")[0]["close_reason"], "staff_changed")
        result = self.run_trip()
        self.assertEqual(result["counts"]["not_moved_after_staff_changed"], 1)
        self.assertEqual(len(self.ac2.saves), 1)

    def test_staff_made_record_is_adopted_only_when_its_number_is_the_phone(self):
        _, mine = self.traveller(1, member_type=XT)
        self.book.members["FAKE-002"] = XT
        self.sync_links.append((customer_gid(2), "FAKE-002"))
        self.shopify.add(dataclasses.replace(make_code(2, phone_n=2), customer_tags=()))
        result = self.run_trip()
        self.assertEqual(result["counts"]["adopted"], 1)
        self.assertIn("xt_type_not_ours", result["alerts"])
        periods = self.ledger_rows("periods")
        self.assertEqual([(p["member_no"], p["origin"], p["opened_move_id"]) for p in periods], [(mine, "adopted", None)])
        self.assertEqual(self.ac2.saves, [])

    def test_type_with_no_live_code_and_no_period_is_alerted(self):
        code, _ = self.traveller(1, member_type=XT, online=3)
        self.assertIn("xt_type_without_code", self.run_trip()["alerts"])
        self.assertEqual(self.ac2.saves, [])

    def test_xt_type_receipts_count_as_uses(self):
        """The traveller type is not MEMBER: its member-rate receipts are uses."""
        code, member_no = self.traveller(1, member_type=XT)
        self.book.receipt(member_no, date(2026, 11, 20))
        self.assertEqual(self.run_trip(apply=False)["counts"]["in_store_uses"], 1)

    def test_one_save_per_member_per_run_and_caps(self):
        for n in range(1, 5):
            self.traveller(n)
        result = self.run_trip(max_on_per_run=2)
        self.assertEqual((result["counts"]["type_on"], result["counts"]["moves_capped"]), (2, 2))
        self.assertNotIn("moves_capped", result["alerts"])  # INT-AUT355-004: a single capped run is counted, not emailed
        self.assertEqual(len({s["member_no"] for s in self.ac2.saves}), len(self.ac2.saves))

    def test_surge_means_observe_only(self):
        for n in range(1, 5):
            self.traveller(n)
        result = self.run_trip(surge_stop_count=3)
        self.assertIn("xt_move_surge", result["alerts"])
        self.assertEqual(self.ac2.saves, [])

    def test_day_cap_counts_moves_that_may_have_landed(self):
        for n in range(1, 4):
            self.traveller(n)
        self.run_trip(max_moves_per_day=2)
        self.assertEqual(len(self.ac2.saves), 2)
        result = self.run_trip(max_moves_per_day=2)
        self.assertEqual(len(self.ac2.saves), 2)
        self.assertEqual(result["counts"]["moves_capped"], 1)
        self.assertNotIn("moves_capped", result["alerts"])  # the backlog did not grow (1 then 1)

    def test_day_cap_counts_every_move_that_may_have_landed(self):
        """INTENT, UNCERTAIN, HELD and DONE count against the day cap;
        NOT_WRITTEN and SKIPPED do not."""
        ledger = self.ledger(self.cfg())
        run_id = ledger.start_run("apply")
        day = TODAY.isoformat()

        def move(n):
            return ledger.add_move(run_id=run_id, payload=payload(member_no=sg(n)), reason="trip", customer_gid=customer_gid(n),
                                   code_gid=code_gid(n), day_local=day, deadline=NOW)

        held = move(1)
        self.assertEqual(ledger.moves_on_day(day), 1)  # INTENT
        ledger.set_move_outcome(held, "UNCERTAIN", "writer_timeout", None)
        self.assertEqual(ledger.moves_on_day(day), 1)
        ledger.set_move_outcome(held, "HELD", "resolved_unclear", None)
        self.assertEqual(ledger.moves_on_day(day), 1)
        ledger.set_move_outcome(move(2), "DONE", None, LM)
        ledger.set_move_outcome(move(3), "NOT_WRITTEN", "resolved_no_claim", None)
        ledger.set_move_outcome(move(4), "SKIPPED", "changed_since_read", None)
        self.assertEqual(ledger.moves_on_day(day), 2)

    def test_day_cap_also_trims_trip_ends(self):
        codes = [self.traveller(n)[0] for n in range(1, 4)]
        self.run_trip()
        for code in codes:
            self.use_up(code)
        result = self.run_trip(max_moves_per_day=4)
        self.assertEqual((result["counts"]["would_type_off"], result["counts"]["type_off"]), (3, 1))
        self.assertEqual(result["counts"]["moves_capped"], 2)
        self.assertNotIn("moves_capped", result["alerts"])  # one growth (0 then 2), not two in a row

    def test_stale_till_or_clock_or_stop_file_blocks_moves(self):
        self.traveller(1)
        self.book.sync = []
        self.assertEqual((self.run_trip()["writes_allowed"], self.ac2.saves), (False, []))
        self.book.sync = [{"Location": o, "LastSyncTime": datetime(2026, 12, 1, 11, 50)} for o in ("OUT01", "OUT02")]
        self.ac2.server_now = "2026-12-01T13:00:00"
        result = self.run_trip()
        self.assertIn("clock_mismatch", result["alerts"])
        self.assertEqual(self.ac2.saves, [])
        self.ac2.server_now = "2026-12-01T12:00:00"
        (self.root / xt.STOP_FILE).write_text("", encoding="utf-8")
        self.assertIn("stop_file_present", self.run_trip()["alerts"])
        self.assertEqual((self.ac2.saves, self.ledger_rows("type_moves")), ([], []))

    def test_missing_type_move_ledger_stops_moves_and_finishes_the_run(self):
        """#268 S1: the shared type-move ledger gone, never initialised or
        set up for the other book after check-config: the real lock refuses,
        the run records ``type_move_ledger_refused`` (PR 516 G2 L1: its own
        alert, so the email names the ledger, not the AutoCount helper) with
        the exact stop code, writes nothing to AutoCount or the tag, and is
        finished. A busy ledger is ``writer_busy`` (another member tool is
        writing). Then the same for ``undo``."""
        move_root = self.temp / "type move"  # a space in the root
        move_root.mkdir()
        code, member_no = self.traveller(1)
        config = self.cfg(ac2_write_enabled=True, tag_write_enabled=True, type_move_state_root=str(move_root))
        ledger = self.ledger(config)

        def engine():  # the real shared lock (no move_lock stand-in)
            return xt.XtEngine(config, ledger, shopify=self.tagshop, book=self.book, ac2=self.ac2,
                               writer_probe=lambda pid, created: "exited", core_traveller=self.core_traveller(config),
                               inputs=lambda: (list(self.sync_links), list(self.claims), list(self.voided)))

        def unfinished() -> int:
            return ledger.conn.execute("SELECT COUNT(*) FROM runs WHERE finished_at IS NULL").fetchone()[0]

        def init_move_ledger(book: str) -> None:
            for path in move_root.iterdir():
                if path.name.startswith(tm.LEDGER_FILE):
                    path.unlink()
            moving = tm.MoveLedger(move_root)
            try:
                moving.init_meta(book)
            finally:
                moving.close()

        for problem in ("type_move_ledger_missing", "type_move_ledger_not_initialised", "type_move_ledger_binding_mismatch"):
            with self.subTest(problem=problem):
                if problem == "type_move_ledger_not_initialised":
                    tm.MoveLedger(move_root).close()  # the schema without ``init``
                if problem == "type_move_ledger_binding_mismatch":
                    init_move_ledger("AED_XBOUNDARIES")  # the live book's ledger under a test-book config
                result = engine().run(apply=True)
                self.assert_private(result)
                self.assertEqual(result["stopped"], problem)
                self.assertIn("type_move_ledger_refused", result["alerts"])
                self.assertNotIn("move_refused", result["alerts"])
                self.assertEqual((self.ac2.saves, self.tagshop.tag_writes, unfinished()), ([], [], 0))
        init_move_ledger("AED_TESTINGAPI")
        holder = sqlite3.connect(move_root / tm.LEDGER_FILE, isolation_level=None)
        try:  # another connection holds the ledger: the busy code, alerted as writer_busy
            holder.execute("PRAGMA locking_mode=EXCLUSIVE")
            holder.execute("SELECT COUNT(*) FROM meta").fetchone()  # the first read takes the exclusive hold
            result = engine().run(apply=True)
            self.assertEqual((result["stopped"], "writer_busy" in result["alerts"]), ("type_move_ledger_busy", True))
            self.assertNotIn("type_move_ledger_refused", result["alerts"])
            self.assertEqual((self.ac2.saves, self.tagshop.tag_writes, unfinished()), ([], [], 0))
        finally:
            holder.close()
        # Positive control: the ledger initialised, the same run moves and tags.
        result = engine().run(apply=True)
        self.assertEqual((result["counts"]["type_on"], result["stopped"]), (1, None))
        self.assertEqual(len(self.ac2.saves), 1)
        self.assertEqual(self.book.members[member_no], XT)
        self.assertEqual(self.tagshop.tag_writes, [("add", code.customer_gid, TAG)])  # so the empty tag list above means something
        # Undo with the ledger gone again: refused the same way, finished.
        for path in move_root.iterdir():
            if path.name.startswith(tm.LEDGER_FILE):
                path.unlink()
        result = engine().undo(limit=1, apply=True)
        self.assertEqual((result["stopped"], "type_move_ledger_refused" in result["alerts"]), ("type_move_ledger_missing", True))
        self.assertEqual((len(self.ac2.saves), self.book.members[member_no], unfinished()), (1, XT, 0))

    def test_live_book_config_refuses_a_test_book_type_move_ledger(self):
        """PR 519 G2 L1: the other direction, through the real lock. A
        live-book config with the AutoCount switch on whose type-move root
        holds the test book's ledger: the run records
        ``type_move_ledger_refused`` with the exact stop code, writes nothing
        to AutoCount or the tag, and is finished. This fails if the lock
        checks the ledger against a fixed book instead of
        ``config.autocount_book``. Positive control: the live book's ledger
        there, the same run moves and tags."""
        move_root = self.temp / "type move"
        move_root.mkdir()
        _, member_no = self.traveller(1)
        config = self.cfg(ac2_write_enabled=True, tag_write_enabled=True, type_move_state_root=str(move_root), autocount_book=sync.LIVE_BOOK,
                          ac2_credential_target=sync.LIVE_CREDENTIAL_TARGET, ac2_login_mode="owner_shared")
        ledger = self.ledger(config)

        def engine():  # the real shared lock (no move_lock stand-in)
            return xt.XtEngine(config, ledger, shopify=self.tagshop, book=self.book, ac2=self.ac2,
                               writer_probe=lambda pid, created: "exited", core_traveller=self.core_traveller(config),
                               inputs=lambda: (list(self.sync_links), list(self.claims), list(self.voided)))

        def init_move_ledger(book: str) -> None:
            for path in move_root.iterdir():
                path.unlink()
            moving = tm.MoveLedger(move_root)
            try:
                moving.init_meta(book)
            finally:
                moving.close()

        init_move_ledger(sync.TEST_BOOK)
        result = engine().run(apply=True)
        self.assert_private(result)
        self.assertEqual((result["stopped"], "type_move_ledger_refused" in result["alerts"]), ("type_move_ledger_binding_mismatch", True))
        self.assertEqual((self.ac2.saves, self.tagshop.tag_writes, self.book.members[member_no]), ([], [], "GUEST"))
        self.assertEqual(ledger.conn.execute("SELECT COUNT(*) FROM runs WHERE finished_at IS NULL").fetchone()[0], 0)
        init_move_ledger(sync.LIVE_BOOK)
        result = engine().run(apply=True)
        self.assertEqual((result["counts"]["type_on"], result["stopped"]), (1, None))
        self.assertEqual((len(self.ac2.saves), self.book.members[member_no]), (1, XT))

    def test_busy_lock_and_switch_off(self):
        self.traveller(1)
        self.busy = True
        self.assertIn("writer_busy", self.run_trip()["alerts"])
        self.busy = False
        self.assertEqual(self.run_trip(apply=True, ac2_write_enabled=False, shopify_write_enabled=True)["counts"]["would_type_on"], 1)
        self.assertEqual(self.ac2.saves, [])

    def test_moves_wait_until_the_member_core_knows_the_type(self):
        """Slice S3: no AutoCount move unless the member core's ledger row
        names this tool's type and was written within a day; else alert
        member_core_not_ready and write nothing (a traveller's S$300 order
        read by a member core without the type would be settled out of scope
        for good). Observe asks only while the AutoCount switch is on (it
        alerts the same way and moves nobody anyway); undo is never held."""
        code, member_no = self.traveller(1)
        now = dl.ts(self.now)
        stale = dl.ts(self.now - xt.MEMBER_CORE_FRESH - timedelta(minutes=1))
        ahead = dl.ts(self.now + timedelta(hours=1))
        hour_ago, half_hour_ago = dl.ts(self.now - timedelta(hours=1)), dl.ts(self.now - timedelta(minutes=30))
        for marker in ((None, None, None), ("TRAVEL2", now, now), (XT.lower(), now, now), (XT, stale, stale), (XT, ahead, ahead),
                       (XT, "garbage", now),
                       # G2 M1: a later run that did not write the row (the member
                       # core rolled back to older code), no run, an unreadable run time.
                       (XT, hour_ago, half_hour_ago), (XT, now, None), (XT, now, "garbage"),
                       dl.DirectLocalError("member_core_ledger_missing")):
            self.core_marker = marker
            result = self.run_trip()
            self.assertIn("member_core_not_ready", result["alerts"], marker)
            self.assertEqual((self.ac2.saves, self.book.members[member_no], result["counts"].get("type_on")), ([], "GUEST", None), marker)
        self.assertNotIn("member_core_not_ready", self.run_trip(apply=False)["alerts"])
        self.assertIn("member_core_not_ready", self.run_trip(apply=False, ac2_write_enabled=True)["alerts"])
        self.assertNotIn("member_core_not_ready", self.run_trip(ac2_write_enabled=False, shopify_write_enabled=True)["alerts"])
        nearly_stale = dl.ts(self.now - xt.MEMBER_CORE_FRESH + timedelta(minutes=1))
        self.core_marker = (XT, nearly_stale, nearly_stale)
        result = self.run_trip()
        self.assertNotIn("member_core_not_ready", result["alerts"])
        self.assertEqual((result["counts"]["type_on"], self.book.members[member_no]), (1, XT))
        # The way back waits too while the run is held, but undo never does.
        self.core_marker = (None, None, None)
        self.use_up(code)
        self.assertEqual((self.run_trip()["counts"].get("type_off"), self.book.members[member_no]), (None, XT))
        result = self.trip_engine(self.cfg(ac2_write_enabled=True)).undo(limit=5, apply=True)
        self.assertEqual((result["counts"]["type_off"], self.book.members[member_no]), (1, "GUEST"))

    def test_type_name_change_with_open_records_refuses_writes(self):
        code, _ = self.traveller(1)
        self.run_trip()
        self.use_up(code)
        result = self.run_trip(xt_member_type="TRAVEL2")
        self.assertIn("xt_type_changed_open_records", result["alerts"])
        self.assertEqual(len(self.ac2.saves), 1)

    def test_unknown_type_in_autocount_stops_moves(self):
        self.traveller(1)
        self.traveller(2)
        self.ac2.answer = mv.SaveOutcome("NOT_WRITTEN", "member_type_unknown")
        result = self.run_trip()
        self.assertIn("xt_type_missing", result["alerts"])
        self.assertEqual(len(self.ac2.saves), 1)
        self.ac2.answer = None
        self.ac2.read_error = "bridge_read_failed:pos_sync_state_unreadable"
        self.assertIn("move_refused", self.run_trip()["alerts"])

    def test_undo_puts_back_the_original_type_and_is_never_redone(self):
        _, first = self.traveller(1, member_type="Default")
        _, second = self.traveller(2)
        self.run_trip()
        engine = self.trip_engine(self.cfg(ac2_write_enabled=True))
        dry = engine.undo(limit=5, apply=False)
        self.assertEqual((dry["counts"]["would_undo"], len(self.ac2.saves)), (2, 2))
        result = engine.undo(limit=1, apply=True)
        self.assertEqual(result["counts"]["type_off"], 1)
        self.assertEqual((self.book.members[second], self.book.members[first]), ("GUEST", XT))  # latest first
        engine.undo(limit=5, apply=True)
        self.assertEqual(self.book.members[first], "Default")
        self.assertEqual([p["close_reason"] for p in self.ledger_rows("periods")], ["undone", "undone"])
        result = self.run_trip()
        self.assertEqual(result["counts"]["not_moved_after_undone"], 2)
        self.assertEqual(self.code(lambda: self.trip_engine(self.cfg()).undo(limit=1, apply=True)), "xt_ac2_write_disabled")


    def test_undo_leaves_records_staff_set_to_the_traveller_type(self):
        _, staff_made = self.traveller(1, member_type=XT)
        _, moved = self.traveller(2)
        result = self.run_trip()
        self.assertEqual((result["counts"]["adopted"], result["counts"]["type_on"]), (1, 1))
        engine = self.trip_engine(self.cfg(ac2_write_enabled=True))
        result = engine.undo(limit=5, apply=True)
        self.assertEqual((result["counts"]["undo_skipped_adopted"], result["counts"]["type_off"]), (1, 1))
        self.assertEqual((self.book.members[staff_made], self.book.members[moved]), (XT, "GUEST"))
        self.assertEqual([s["member_no"] for s in self.ac2.saves], [moved, moved])

class MembershipEndTests(TripBase):
    """#355 row 21: a membership ends (the record's type goes to GUEST) while
    the trip code is live or after it. Whole runs, with every write switch on."""

    def on(self, n: int, member_type: str | None = None) -> dict:
        """One ``apply`` run at noon Singapore time, ``n`` days after ``TODAY``."""
        if member_type is not None:
            self.book.members[sg(1)] = member_type
        self.now = NOW + timedelta(days=n)
        self.book.clock = (self.now + timedelta(hours=8)).replace(tzinfo=None)
        self.ac2.server_now = self.book.clock.strftime("%Y-%m-%dT%H:%M:%S")
        self.book.sync = [{"Location": o, "LastSyncTime": self.book.clock - timedelta(minutes=10)} for o in ("OUT01", "OUT02")]
        return self.run_trip(shopify_write_enabled=True)

    def sale(self, n: int) -> None:
        self.book.receipt(sg(1), TODAY + timedelta(days=n))

    def test_member_to_guest_to_trekkers_counts_three_uses_then_closes_and_goes_back_to_guest(self):
        code, member_no = self.traveller(1, member_type="MEMBER")
        self.on(0)
        self.sale(2)
        self.assertEqual(self.on(5)["counts"]["in_store_uses"], 0)
        self.assertEqual((self.ac2.saves, self.shopify.writes), ([], []))
        seen = []
        for n, member_type in ((6, "GUEST"), (7, None), (8, None)):  # the removals tool set GUEST before the shops opened on day 6
            self.sale(n)
            result = self.on(n, member_type)
            self.assertEqual(result["alerts"], [])
            seen.append((result["counts"]["in_store_uses"], self.book.members[member_no]))
        self.assertEqual(seen, [(1, XT), (2, XT), (3, "GUEST")])
        self.assertEqual(self.shopify.writes, [("limit", code.gid, 2), ("limit", code.gid, 1), ("close", code.gid, None)])
        self.assertEqual([(s["from_type"], s["to_type"]) for s in self.ac2.saves], [("GUEST", XT), (XT, "GUEST")])
        after = self.on(9)
        self.assertEqual((after["alerts"], len(self.shopify.writes), len(self.ac2.saves)), ([], 3, 2))

    def test_uses_on_the_trip_type_stay_counted_after_the_traveller_becomes_a_member(self):
        """The usual way in: the run put the record on the trip type, so that
        type's days are days seen as no member. Without them, every use since
        the last GUEST sighting would be given back."""
        code, member_no = self.traveller(1)
        self.on(0)
        self.assertEqual(self.book.members[member_no], XT)
        for n, uses in ((1, 1), (2, 2)):
            self.sale(n)
            self.assertEqual(self.on(n)["counts"]["in_store_uses"], uses)
        lowered = [("limit", code.gid, 2), ("limit", code.gid, 1)]
        self.assertEqual(self.shopify.writes, lowered)
        self.sale(3)  # the member rate
        for n in (3, 4):
            self.assertEqual(self.on(n, "MEMBER")["counts"]["in_store_uses"], 2)
        self.assertEqual((self.shopify.writes, self.shopify.store[code.gid].usage_limit), (lowered, 1))

    def test_a_membership_end_after_the_code_closed_or_ended_changes_nothing(self):
        """Closure matrix, "Code reaches 3 uses or ends": the record stays
        MEMBER while it is one, then GUEST; the code is never touched again."""
        for case in ("closed at 3 uses", "past its end day"):
            with self.subTest(case=case):
                self.tearDown()
                self.setUp()
                self.traveller(1, **({"online": 2} if case == "closed at 3 uses" else {"ends": TODAY + timedelta(days=2)}))
                self.sale(0)
                self.on(0)
                self.on(1, "MEMBER")
                self.on(4)
                self.assertEqual(self.book.members[sg(1)], "MEMBER")
                writes, saves = list(self.shopify.writes), len(self.ac2.saves)
                self.sale(5)
                for n in (5, 6):
                    self.assertEqual(self.on(n, "GUEST")["alerts"], [])
                self.assertEqual((self.book.members[sg(1)], self.shopify.writes, len(self.ac2.saves)), ("GUEST", writes, saves))


class QuietCapTests(TripBase):
    """INT-AUT355-004 (#355): ``moves_capped`` is always counted, but alerted
    (emailed) only when the capped backlog is higher than the run before, two
    runs in a row. Only finished ``apply`` runs that did not fail count as
    the runs before; every other alert is unchanged."""

    def add_travellers(self, *numbers: int) -> None:
        for n in numbers:
            self.traveller(n)

    def capped_run(self) -> dict:
        return self.run_trip(max_on_per_run=1)

    def test_single_capped_run_is_counted_not_alerted(self):
        self.add_travellers(1, 2, 3)
        result = self.capped_run()
        self.assertEqual((result["counts"]["type_on"], result["counts"]["moves_capped"]), (1, 2))
        self.assertNotIn("moves_capped", result["alerts"])
        self.assertEqual(result["alerts"], [])

    def test_backlog_growing_two_runs_in_a_row_alerts(self):
        self.add_travellers(1, 2)
        first = self.capped_run()  # 2 waiting, 1 moved: capped 1 (0 -> 1, one growth)
        self.assertEqual((first["counts"]["moves_capped"], first["alerts"]), (1, []))
        self.add_travellers(3, 4)
        second = self.capped_run()  # 3 waiting, 1 moved: capped 2 (1 -> 2, the second growth in a row)
        self.assertEqual(second["counts"]["moves_capped"], 2)
        self.assertIn("moves_capped", second["alerts"])
        self.add_travellers(5, 6)
        third = self.capped_run()  # still growing: still alerted (the email itself goes once a day)
        self.assertEqual(third["counts"]["moves_capped"], 3)
        self.assertIn("moves_capped", third["alerts"])

    def test_shrinking_backlog_does_not_alert(self):
        self.add_travellers(1, 2, 3, 4)
        counts = []
        for _ in range(3):
            result = self.capped_run()
            counts.append(result["counts"]["moves_capped"])
            self.assertNotIn("moves_capped", result["alerts"])
        self.assertEqual(counts, [3, 2, 1])

    def test_growth_must_be_two_runs_in_a_row(self):
        self.add_travellers(1, 2)
        self.assertNotIn("moves_capped", self.capped_run()["alerts"])  # capped 1
        self.add_travellers(3)
        steady = self.capped_run()  # capped 1 again: no growth
        self.assertEqual((steady["counts"]["moves_capped"], steady["alerts"]), (1, []))
        self.add_travellers(4, 5)
        grew = self.capped_run()  # capped 2: one growth after a steady run
        self.assertEqual((grew["counts"]["moves_capped"], grew["alerts"]), (2, []))
        self.add_travellers(6, 7)
        again = self.capped_run()  # capped 3: the second growth in a row
        self.assertIn("moves_capped", again["alerts"])

    def test_observe_and_failed_runs_are_not_runs_before(self):
        self.add_travellers(1, 2)
        first = self.capped_run()
        self.assertEqual((first["counts"]["moves_capped"], first["alerts"]), (1, []))
        self.run_trip(apply=False)  # observe: counts no cap, not a run before
        self.book.fail = RuntimeError("down")
        self.assertEqual(self.capped_run()["status"], "failed")  # a failed run: not a run before
        self.book.fail = None
        self.add_travellers(3, 4)
        result = self.capped_run()  # runs before: 1 then 0 (none) -> 0, 1, 2 grew twice in a row
        self.assertEqual(result["counts"]["moves_capped"], 2)
        self.assertIn("moves_capped", result["alerts"])

    def held_run(self) -> dict:
        """An apply run that holds AutoCount moves (a stale till): it never
        reaches the move stage, so it is not a run before."""
        sync, self.book.sync = self.book.sync, []
        try:
            result = self.capped_run()
        finally:
            self.book.sync = sync
        self.assertEqual((result["status"], result["writes_allowed"]), ("ok", False))
        self.assertNotIn("moves_capped", result["counts"])
        self.assertNotIn("moves_capped", result["alerts"])
        return result

    def test_held_run_does_not_reset_a_shrinking_backlog(self):
        """G2 M1 (a): backlog 4, held, 2, 3. The held run is skipped, so 3
        is above 2 but 2 is below 4: one growth, no alert."""
        self.add_travellers(1, 2, 3, 4, 5)
        self.assertEqual(self.capped_run()["counts"]["moves_capped"], 4)
        self.held_run()
        two = self.run_trip(max_on_per_run=2)
        self.assertEqual((two["counts"]["moves_capped"], two["alerts"]), (2, []))
        self.add_travellers(6, 7)
        three = self.capped_run()
        self.assertEqual(three["counts"]["moves_capped"], 3)
        self.assertNotIn("moves_capped", three["alerts"])

    def test_held_runs_do_not_hide_a_growing_backlog(self):
        """G2 M1 (b): 2, held, 4, held, 6, held, 8 grows every capped run:
        alerted from the second growth on (0, 2, 4)."""
        self.add_travellers(1, 2, 3)
        first = self.capped_run()
        self.assertEqual((first["counts"]["moves_capped"], first["alerts"]), (2, []))
        seen = []
        n = 3
        for _ in range(3):
            self.held_run()
            self.add_travellers(n + 1, n + 2, n + 3)
            n += 3
            result = self.capped_run()
            seen.append((result["counts"]["moves_capped"], "moves_capped" in result["alerts"]))
        self.assertEqual(seen, [(4, True), (6, True), (8, True)])

    def test_run_that_reached_moves_and_capped_nothing_counts_0(self):
        """G2 L1: a clean apply run records moves_capped 0 and counts as a
        run before: 1, 0, 2 is one growth (no alert); 3 then alerts."""
        self.add_travellers(1, 2)
        self.assertEqual(self.capped_run()["counts"]["moves_capped"], 1)
        clean = self.run_trip(max_on_per_run=5)
        self.assertEqual((clean["counts"]["moves_capped"], clean["alerts"]), (0, []))
        self.add_travellers(3, 4, 5)
        two = self.capped_run()
        self.assertEqual((two["counts"]["moves_capped"], two["alerts"]), (2, []))
        self.add_travellers(6, 7)
        three = self.capped_run()
        self.assertEqual(three["counts"]["moves_capped"], 3)
        self.assertIn("moves_capped", three["alerts"])

    def digest_capped(self, **kwargs) -> dict:
        return xt.ledger_digest(self.root, hours=kwargs.get("hours", 24), now=kwargs.get("now", self.now), config=self.cfg())["capped"]

    def test_digest_shows_capped_runs_the_quiet_rule_held_back(self):
        """PR 517 G2 L4 (#355 row 7): the digest counts the runs that left
        moves waiting, how many of them were not alerted (the quiet rule held
        the alert back), and the moves waiting after the latest run that
        reached the moves, so a building backlog shows without an email.
        Held, observe and failed runs record no count and are not counted."""
        self.add_travellers(1, 2)
        self.held_run()
        self.run_trip(apply=False)  # observe
        self.book.fail = RuntimeError("down")
        self.assertEqual(self.capped_run()["status"], "failed")
        self.book.fail = None
        self.assertEqual(self.digest_capped(), {"runs": 0, "quiet": 0, "latest": 0})
        self.assertEqual(self.capped_run()["alerts"], [])  # capped 1, quiet
        self.assertEqual(self.digest_capped(), {"runs": 1, "quiet": 1, "latest": 1})
        self.add_travellers(3)
        self.assertEqual(self.capped_run()["alerts"], [])  # capped 1 again, quiet (steady)
        self.add_travellers(4, 5)
        two = self.capped_run()  # capped 2, quiet (one growth after a steady run)
        self.assertEqual((two["counts"]["moves_capped"], two["alerts"]), (2, []))
        self.assertEqual(self.digest_capped(), {"runs": 3, "quiet": 3, "latest": 2})
        self.add_travellers(6, 7)
        three = self.capped_run()  # capped 3: the second growth in a row is alerted
        self.assertEqual(three["counts"]["moves_capped"], 3)
        self.assertIn("moves_capped", three["alerts"])
        self.assertEqual(self.digest_capped(), {"runs": 4, "quiet": 3, "latest": 3})
        self.held_run()  # measures no backlog: the latest waiting count stays 3
        self.assertEqual(self.digest_capped(), {"runs": 4, "quiet": 3, "latest": 3})
        clean =self.run_trip(max_on_per_run=5)  # reached the moves, capped nothing
        self.assertEqual(clean["counts"]["moves_capped"], 0)
        self.assertEqual(self.digest_capped(), {"runs": 4, "quiet": 3, "latest": 0})
        self.assertEqual(self.digest_capped(hours=1, now=self.now + timedelta(hours=2)), {"runs": 0, "quiet": 0, "latest": 0})

    def test_other_alerts_are_unchanged_in_a_capped_run(self):
        self.add_travellers(1, 2, 3, 4)
        result = self.run_trip(max_on_per_run=1, surge_stop_count=3)
        self.assertIn("xt_move_surge", result["alerts"])
        self.assertEqual(self.ac2.saves, [])


class CreateTests(TripBase):
    def customer(self, n, first="Fake", last="Traveller"):
        self.tagshop.customers[customer_gid(n)] = mv.Customer(customer_gid(n), first, last, f"fake{n}@example.com", "+" + sg(n))

    def test_create_for_a_traveller_with_a_phone_and_no_record(self):
        """r2 3: one create with the sync's field rules, both number forms checked by the child."""
        self.traveller(1, member_type=None)
        self.customer(1)
        self.assertEqual(self.run_trip()["counts"]["would_create"], 1)
        self.assertEqual(self.ac2.saves, [])  # create_enabled off
        result = self.run_trip(create_enabled=True)
        self.assertEqual(result["counts"]["created"], 1)
        save = self.ac2.saves[0]
        self.assertEqual({k: save[k] for k in ("kind", "member_no", "alt_member_no", "from_type", "to_type", "name", "mobile_phone", "register_date")},
                         {"kind": "create", "member_no": sg(1), "alt_member_no": sg(1)[2:], "from_type": None, "to_type": XT,
                          "name": "Fake Traveller", "mobile_phone": sg(1), "register_date": "2026-12-01"})
        period = self.ledger_rows("periods")[0]
        self.assertEqual((period["origin"], period["original_type"]), ("created", "GUEST"))
        # Sign-up sync slice S4: the digest counts the creates of its window
        # (the member daily summary shows them apart from staff's).
        digest = xt.ledger_digest(self.root, hours=24, now=self.now, config=self.cfg())
        self.assertEqual(digest["creates"], 1)
        self.assertEqual(xt.ledger_digest(self.root, hours=1, now=self.now + timedelta(hours=2), config=self.cfg())["creates"], 0)
        row = self.ledger_rows("type_moves")[0]
        self.assertNotIn("name", row.keys())  # the ledger keeps no name or email

    def test_no_phone_no_name_or_taken_number_means_no_create(self):
        self.traveller(1, member_type=None, phone=False)
        self.traveller(2, member_type=None)
        self.customer(2, first=" ", last=None)
        result = self.run_trip(create_enabled=True)
        self.assertIn("create_unstorable", result["alerts"])
        self.assertEqual(self.ac2.saves, [])
        self.traveller(3, member_type=None)
        self.customer(3)
        self.ac2.answer = mv.SaveOutcome("SKIPPED", "member_no_taken")
        result = self.run_trip(create_enabled=True)
        self.assertEqual(result["counts"]["move_skipped:member_no_taken"], 1)
        self.assertEqual(self.ledger_rows("periods"), [])

    def test_create_cap(self):
        for n in range(1, 4):
            self.traveller(n, member_type=None)
            self.customer(n)
        result = self.run_trip(create_enabled=True, max_creates_per_run=1)
        self.assertEqual(result["counts"]["created"], 1)


class PairTakenApartTests(TripBase):
    """#268 row 162: staff took the customer and the member apart, and the customer's mobile is that member's number."""

    def test_the_member_is_not_moved_and_no_second_record_is_made(self):
        self.tagshop.customers[customer_gid(1)] = mv.Customer(customer_gid(1), "Fake", "Traveller", "fake1@example.com", "+" + sg(1))
        self.voided.append((customer_gid(1), sg(1)))
        for member_type in ("GUEST", XT, None):
            with self.subTest(member_type):
                self.shopify.store.clear()
                self.book.members.clear()
                self.traveller(1, member_type=member_type, link=False)
                result = self.run_trip(create_enabled=True, tag_write_enabled=True)
                self.assertEqual((self.ac2.saves, self.ledger_rows("periods"), self.tagshop.tag_writes, result["alerts"]), ([], [], [], []))
                self.assertEqual(result["counts"].get("till_status:pair_taken_apart"), 1)

    def test_taken_apart_during_the_trip_ends_it(self):
        """As when the last code ends: the record goes back to GUEST and the tag comes off."""

        _code, member_no = self.traveller(1)
        self.run_trip(tag_write_enabled=True)
        self.assertEqual((self.book.members[member_no], self.tagshop.tag_writes), (XT, [("add", customer_gid(1), TAG)]))
        self.sync_links.clear()
        self.voided.append((customer_gid(1), member_no))
        self.run_trip(tag_write_enabled=True)
        self.assertEqual((self.book.members[member_no], self.tagshop.tag_writes[1:]), ("GUEST", [("remove", customer_gid(1), TAG)]))
        self.run_trip(tag_write_enabled=True)
        self.assertEqual((self.book.members[member_no], len(self.ac2.saves), len(self.tagshop.tag_writes)), ("GUEST", 2, 2))


class CodePhoneTripTests(TripBase):
    """#355 no-phone slice S2: a traveller found by the phone stored on the
    code gets a record and is adopted exactly as one found by the Shopify
    phone, only with ``code_phone_enabled``."""

    def code_phone_traveller(self, n=1):
        code = dataclasses.replace(make_code(n, code_phone=sg(n)), customer_tags=())
        self.shopify.add(code)
        self.tagshop.customers[customer_gid(n)] = mv.Customer(customer_gid(n), "Fake", "Traveller", f"fake{n}@example.com", None)
        return code

    def test_create_uses_the_code_phone(self):
        """G0 acceptance S2 row 4."""
        self.code_phone_traveller(1)
        result = self.run_trip(create_enabled=True)
        self.assertEqual((result["counts"].get("would_create"), self.ac2.saves), (None, []))
        result = self.run_trip(create_enabled=True, code_phone_enabled=True)
        self.assertEqual(result["counts"]["created"], 1)
        save = self.ac2.saves[0]
        self.assertEqual({k: save[k] for k in ("kind", "member_no", "alt_member_no", "to_type", "mobile_phone")},
                         {"kind": "create", "member_no": sg(1), "alt_member_no": sg(1)[2:], "to_type": XT, "mobile_phone": sg(1)})

    def test_staff_made_record_is_adopted_by_the_code_phone(self):
        self.book.members[sg(1)] = XT
        self.code_phone_traveller(1)
        result = self.run_trip(code_phone_enabled=True)
        self.assertEqual(result["counts"]["adopted"], 1)
        self.assertNotIn("xt_type_not_ours", result["alerts"])
        self.assertEqual(self.ac2.saves, [])


class UnclearWriteTests(TripBase):
    def test_uncertain_stops_and_blocks_until_resolved_by_read_back(self):
        self.traveller(1)
        self.traveller(2)
        self.ac2.answer = mv.SaveOutcome("UNCERTAIN", "writer_timeout")
        result = self.run_trip()
        self.assertIn("move_uncertain", result["alerts"])
        self.assertEqual(len(self.ac2.saves), 1)
        move = self.ledger_rows("type_moves")[0]
        self.assertEqual((move["state"], move["child_pid"]), ("UNCERTAIN", 4242))
        self.ac2.answer = None
        result = self.run_trip()
        self.assertIn("move_unresolved", result["alerts"])
        self.assertEqual(len(self.ac2.saves), 1)
        engine = self.trip_engine(self.cfg(ac2_write_enabled=True))
        with self.assertRaises(dl.DirectLocalHold):
            engine.resolve()  # before the deadline and grace
        self.now = NOW + timedelta(minutes=10)
        claims = self.root / "claims"
        claims.mkdir()
        (claims / ("fence-" + move["move_id"][3:] + ".claim")).write_text(json.dumps({"before_digest": DIGEST}), encoding="ascii")
        self.book.members[move["member_no"]] = XT  # the save had landed
        self.assertEqual(engine.resolve()["resolved"], {"on:DONE:resolved_saved": 1})
        self.assertEqual(len(self.ledger_rows("periods")), 1)

    def test_resolve_without_claim_is_not_written(self):
        self.traveller(1)
        self.ac2.answer = mv.SaveOutcome("UNCERTAIN", "save_call_failed")
        self.run_trip()
        self.now = NOW + timedelta(minutes=10)
        engine = self.trip_engine(self.cfg(ac2_write_enabled=True))
        self.assertEqual(engine.resolve()["resolved"], {"on:NOT_WRITTEN:resolved_no_claim": 1})
        self.assertEqual(self.ledger_rows("periods"), [])

    def unclear_move(self, *, create=False) -> sqlite3.Row:
        """One UNCERTAIN save whose claim exists, after its deadline."""
        self.traveller(1, member_type=None if create else "GUEST")
        if create:
            self.tagshop.customers[customer_gid(1)] = mv.Customer(customer_gid(1), "Fake", "Traveller", "fake1@example.com", "+" + sg(1))
        self.ac2.answer = mv.SaveOutcome("UNCERTAIN", "writer_timeout")
        self.run_trip(create_enabled=create)
        move = self.ledger_rows("type_moves")[0]
        self.now = NOW + timedelta(minutes=10)
        claims = self.root / "claims"
        claims.mkdir()
        (claims / ("fence-" + move["move_id"][3:] + ".claim")).write_text(json.dumps({"before_digest": DIGEST}), encoding="ascii")
        return move

    def test_resolve_holds_a_move_whose_type_landed_with_other_columns_changed(self):
        move = self.unclear_move()
        self.book.members[move["member_no"]] = XT
        self.ac2.digest = "sha256:" + "b" * 64  # another column changed too
        result = self.trip_engine(self.cfg(ac2_write_enabled=True)).resolve()
        self.assertEqual(result["resolved"], {"on:HELD:resolved_unclear": 1})
        self.assertIn("move_held", result["alerts"])
        self.assertEqual(self.ledger_rows("periods"), [])

    def test_resolve_holds_a_create_found_with_another_type(self):
        move = self.unclear_move(create=True)
        self.assertEqual(move["kind"], "create")
        self.book.members[move["member_no"]] = "GUEST"  # someone else made the record
        result = self.trip_engine(self.cfg(ac2_write_enabled=True, create_enabled=True)).resolve()
        self.assertEqual(result["resolved"], {"create:HELD:resolved_unclear": 1})
        self.assertEqual(self.ledger_rows("periods"), [])

    def test_the_digest_counts_a_held_create_the_owner_released(self):
        """Sign-up sync slice S4 (G2 L2): a HELD create released as intended
        opens its period while its move row stays HELD; the digest counts it
        with the DONE creates. Unreleased, it is not a create yet."""

        self.traveller(1, member_type=None)
        self.tagshop.customers[customer_gid(1)] = mv.Customer(customer_gid(1), "Fake", "Traveller", "fake1@example.com", "+" + sg(1))
        self.ac2.answer = mv.SaveOutcome("HELD", "readback_fields_changed", "2026-12-01T12:00:01.007", True, ("Name",))
        result = self.run_trip(create_enabled=True)
        ref = next(r["move_ref"] for r in result["refs"] if r["code"] == "move_held")
        move = self.ledger_rows("type_moves")[0]
        self.assertEqual((move["kind"], move["state"]), ("create", "HELD"))
        digest = lambda: xt.ledger_digest(self.root, hours=24, now=self.now, config=self.cfg())["creates"]
        self.assertEqual(digest(), 0)
        self.ac2.answer = None
        self.book.members[move["member_no"]] = XT
        self.now = NOW + timedelta(minutes=10)
        engine = self.trip_engine(self.cfg(ac2_write_enabled=True, create_enabled=True))
        engine.release_held(move_ref=ref, member_last3=move["member_no"][-3:], finding="as_intended", apply=True)
        self.assertEqual([p["origin"] for p in self.ledger_rows("periods")], ["created"])
        self.assertEqual(self.ledger_rows("type_moves")[0]["state"], "HELD")
        self.assertEqual(digest(), 1)

    def test_held_latches_until_the_owner_release_proves_the_finding(self):
        code, member_no = self.traveller(1)
        self.traveller(2)
        self.ac2.answer = mv.SaveOutcome("HELD", "readback_fields_changed", "2026-12-01T12:00:01.007", True, ("Name",))
        result = self.run_trip()
        self.assertIn("move_held", result["alerts"])
        ref = next(r["move_ref"] for r in result["refs"] if r["code"] == "move_held")
        self.ac2.answer = None
        self.assertIn("move_held", self.run_trip()["alerts"])
        self.assertEqual(len(self.ac2.saves), 1)
        self.book.members[member_no] = XT
        self.now = NOW + timedelta(minutes=10)
        engine = self.trip_engine(self.cfg(ac2_write_enabled=True))
        self.assertEqual(self.code(lambda: engine.release_held(move_ref=ref, member_last3=member_no[-3:], finding="not_as_intended", apply=True)),
                         "release_finding_not_proven")
        self.assertEqual(self.code(lambda: engine.release_held(move_ref=ref, member_last3="000", finding="as_intended", apply=True)),
                         "release_no_held_move")
        dry = engine.release_held(move_ref=ref, member_last3=member_no[-3:], finding="as_intended", apply=False)
        self.assertEqual((dry["command"], self.ledger_rows("move_releases")), ("release-held-dry-run", []))
        engine.release_held(move_ref=ref, member_last3=member_no[-3:], finding="as_intended", apply=True)
        self.assertEqual(len(self.ledger_rows("periods")), 1)
        result = self.run_trip()
        self.assertNotIn("move_held", result["alerts"])
        self.assertEqual(result["counts"]["type_on"], 1)  # the other traveller


class TagTests(TripBase):
    def test_tag_follows_the_period_and_the_live_code(self):
        """r2 4: added after the type is on, removed when the trip ends."""
        code, _ = self.traveller(1)
        result = self.run_trip(tag_write_enabled=True)
        self.assertEqual(result["counts"]["tag_added"], 1)
        self.assertEqual(self.tagshop.tag_writes, [("add", customer_gid(1), TAG)])
        self.assertEqual(self.run_trip(tag_write_enabled=True)["counts"].get("would_tag_add"), None)
        self.use_up(code)
        result = self.run_trip(tag_write_enabled=True)
        self.assertEqual((result["counts"]["type_off"], result["counts"]["tag_removed"]), (1, 1))
        self.assertEqual(self.ledger_rows("tag_writes")[-1]["op"], "remove")

    def test_no_tag_after_an_unclear_move_in_the_same_run(self):
        self.traveller(1)
        self.run_trip()  # trip 1 starts; tag switch off
        self.traveller(2)
        self.ac2.answer = mv.SaveOutcome("UNCERTAIN", "writer_timeout")
        result = self.run_trip(tag_write_enabled=True)
        self.assertIn("move_uncertain", result["alerts"])
        self.assertEqual(result["counts"]["would_tag_add"], 1)
        self.assertEqual(self.tagshop.tag_writes, [])

    def test_no_tag_while_the_till_sync_is_stale(self):
        self.traveller(1)
        self.run_trip()  # trip 1 starts; tag switch off
        self.book.sync = []
        result = self.run_trip(tag_write_enabled=True)
        self.assertFalse(result["writes_allowed"])
        self.assertEqual(result["counts"]["would_tag_add"], 1)
        self.assertEqual(self.tagshop.tag_writes, [])

    def test_hand_set_tag_is_alerted_and_left(self):
        self.traveller(1, member_type="MEMBER", tags=(TAG,))
        result = self.run_trip(tag_write_enabled=True)
        self.assertIn("tag_not_ours", result["alerts"])
        self.assertEqual(self.tagshop.tag_writes, [])

    def test_scope_and_switch(self):
        self.traveller(1)
        self.shopify.scope = "no_customer_write"
        self.assertIn("tag_scope_missing", self.run_trip(tag_write_enabled=True)["alerts"])
        self.assertEqual(self.tagshop.tag_writes, [])
        self.shopify.scope = "customer_write"
        self.assertEqual(self.run_trip()["counts"]["would_tag_add"], 1)  # tag switch off
        self.assertEqual(self.tagshop.tag_writes, [])

    def test_uncertain_tag_write_is_settled_by_the_next_read(self):
        self.traveller(1)
        self.tagshop.tag_answer = (xt.UNCERTAIN, "tag_response_unproven")
        self.assertIn("tag_write_failed", self.run_trip(tag_write_enabled=True)["alerts"])
        self.tagshop.tag_answer = None
        self.run_trip(tag_write_enabled=True)
        states = [row["state"] for row in self.ledger_rows("tag_writes")]
        self.assertEqual(states, ["NOT_WRITTEN", "DONE"])


class LedgerTests(TripBase):
    def test_v1_ledger_is_upgraded_in_place_and_keeps_its_rows(self):
        conn = sqlite3.connect(self.root / xt.LEDGER_FILE)
        for statement in dl._split_sql(xt.LEDGER_SCHEMA):
            conn.execute(statement)
        conn.execute("INSERT INTO runs(run_id, command, started_at) VALUES ('r1', 'observe', '2026-11-30T00:00:00.000000Z')")
        conn.execute("PRAGMA user_version=1")
        conn.commit()
        conn.close()
        ledger = xt.XtLedger(self.root, clock=lambda: self.now)
        self.ledgers.append(ledger)
        self.assertEqual(ledger.conn.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual(ledger.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 1)
        self.assertEqual(ledger.open_periods(), [])

    def test_ledger_refuses_member_moves_and_two_open_periods(self):
        ledger = self.ledger(self.cfg())
        base = dict(run_id="r", reason="trip", customer_gid=customer_gid(1), code_gid=code_gid(1), day_local="2026-12-01",
                    deadline=NOW + timedelta(minutes=2))
        for bad in (payload("on", to_type="MEMBER", xt_member_type="MEMBER"), payload("on", from_type="MEMBER"), payload("off")):
            with self.subTest(bad=bad):
                with self.assertRaises(sqlite3.IntegrityError):
                    ledger.add_move(payload=bad, **base)  # "off" with reason "trip" is the wrong shape
        ledger.open_period(member_no=sg(1), xt_type=XT, origin="adopted", original_type="GUEST", customer_gid=customer_gid(1), code_gid=code_gid(1), move_id=None)
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.open_period(member_no=sg(1), xt_type=XT, origin="adopted", original_type="GUEST", customer_gid=customer_gid(1), code_gid=code_gid(1),
                               move_id=None)
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.open_period(member_no=sg(2), xt_type="MEMBER", origin="adopted", original_type="GUEST", customer_gid=customer_gid(2),
                               code_gid=code_gid(2), move_id=None)
        move_id = ledger.add_move(payload=payload("on"), **base)
        ledger.set_move_outcome(move_id, "DONE", None, LM)
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.set_move_outcome(move_id, "UNCERTAIN", None, None)
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.conn.execute("DELETE FROM type_moves")

    def test_digest_and_status_read_v2(self):
        self.traveller(1)
        self.ac2.answer = mv.SaveOutcome("UNCERTAIN", "writer_timeout")
        self.run_trip()
        status = self.ledgers[0].status(self.cfg())
        self.assertEqual((status["open_moves"], status["type_moves"]), (1, {"on:UNCERTAIN": 1}))
        digest = xt.ledger_digest(self.root, hours=24, now=self.now, config=self.cfg())
        self.assertEqual((digest["open_writes"], digest["creates"]), (1, 0))  # an "on" move is not a create


class CliTests(TripBase):
    def write_config(self, **overrides) -> Path:
        path = self.temp / "xt.json"
        from test_xt_till_status import raw_config
        path.write_text(json.dumps(raw_config(self.root, self.sync_root, self.core_root, **overrides)), encoding="utf-8")
        return path

    def main(self, *argv):
        import os
        from io import StringIO

        out = StringIO()
        factory = lambda config, ledger, apply: xt.XtEngine(config, ledger, shopify=self.tagshop, book=self.book, ac2=self.ac2, move_lock=self.lock,  # noqa: E731
                                                            writer_probe=lambda pid, created: "exited", core_traveller=self.core_traveller(config),
                                                            inputs=lambda: (self.sync_links, self.claims, self.voided))
        with mock.patch.object(sys, "stdout", out), mock.patch.object(xt.dl, "verify_private_state", lambda root: None), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.temp / "elsewhere")}):
            code = xt.main(list(argv), engine_factory=factory, clock=lambda: self.now, environ={})
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_apply_resolve_release_and_undo_commands(self):
        path = str(self.write_config(ac2_write_enabled=True))
        self.main("init", "--config", path)
        self.traveller(1)
        code, out = self.main("apply", "--config", path)
        self.assertEqual((code, out["counts"]["type_on"]), (0, 1))
        self.assertEqual(self.main("resolve", "--config", path)[1]["resolved"], {})
        code, out = self.main("release-held", "--config", path, "--move-ref", "m-" + "0" * 20, "--member-last3", "001", "--finding", "as_intended")
        self.assertEqual((code, out["code"]), (2, "release_no_held_move"))
        code, out = self.main("undo", "--config", path, "--max", "1")
        self.assertEqual(out["counts"]["would_undo"], 1)
        code, out = self.main("undo", "--config", path, "--max", "1", "--apply")
        self.assertEqual(out["counts"]["type_off"], 1)
        self.assertEqual(self.main("undo", "--config", path, "--max", "0")[1]["code"], "undo_max_invalid")
        summary = self.main("check-config", "--config", path)[1]
        self.assertEqual(summary["s2_switches"]["ac2_write_enabled"], True)

    def test_single_capped_run_exits_3_with_the_count_and_no_alert(self):
        """INT-AUT355-004: nothing is hidden: the output and the exit code
        still show a capped run, but no alert (so no email) is raised."""
        path = str(self.write_config(ac2_write_enabled=True, max_on_per_run=1))
        self.main("init", "--config", path)
        for n in (1, 2, 3):
            self.traveller(n)
        code, out = self.main("apply", "--config", path)
        self.assertEqual((code, out["counts"]["moves_capped"], out["alerts"]), (3, 2, []))


if __name__ == "__main__":
    unittest.main()
