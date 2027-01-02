"""#268 row 57: the sign-up's email goes into AutoCount when the linked
member's record there has none, and comes back out when the link is undone.

The real path: the real member core run (engine, ledgers, settings and record
files, command line) over a real #155 sync ledger with its undo sidecar, the
real Shopify contact reader over fixture answers, and ``EmailBook``, a model
of ac2_member_email_fill.ps1 (same checks, one save per call, claim file
before the save). ``tests/test_member_email_fill_ps.py`` proves the real
child behaves the same. Fake data only: example.com, numbers built in code.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import shutil
import sqlite3
import sys
import types
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT / "tests"))

import xb_directlocal as dl  # noqa: E402
import xb_member_benefits as bm  # noqa: E402
import xb_member_email_fill as ef  # noqa: E402
import xb_member_removals as mr  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_type_move as tm  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402
import test_member_benefits as core  # noqa: E402
import test_member_removals as removals  # noqa: E402

SHOP_DOMAIN = "shop.example.com"
MONTH_FIELD = {"namespace": "membership", "key": "birthday_month"}  # where Shopify keeps the month: a field name, no one's data
LM = core.LM
NO_CLAIMS = types.SimpleNamespace(by_gid={}, by_key={})  # the member core's claims, as the sync reads them


def email(n: int) -> str:
    return f"signup{n}@example.com"


class EmailShopify(core.FakeShopify):
    """Adds the contact read: the real client method over a fixture answer."""

    def __init__(self):
        super().__init__()
        self.contacts: dict[str, dict] = {}
        self.fail_contact: str | None = None

    def execute(self, query, variables):
        assert query == bm.CONTACT_QUERY and query in bm.READ_QUERIES
        assert (variables["birthdayNamespace"], variables["birthdayKey"]) == (MONTH_FIELD["namespace"], MONTH_FIELD["key"])
        self.calls.append(("contact", variables["id"]))
        if self.fail_contact:
            raise direct.ShopifyDirectError(self.fail_contact)
        return {"customer": self.contacts.get(variables["id"])}

    def contact(self, gid, birthday):
        return bm.BenefitsShopifyClient.contact(self, gid, birthday)


class EmailBook(core.FakeBook):
    """Adds a model of the child's two email operations and the sync's lookup."""

    def __init__(self, members, claims: Path):
        super().__init__(members, claims)
        self.email_mode: str | None = None
        self.before_email_save = None  # called with the member just before the child's own checks
        self.fail_email: str | None = None
        self.fail_lookup: str | None = None
        self.email_saves: list[tuple[str, str]] = []
        self.trace: list[str] = []
        self.lookups: list[int] = []

    def fields(self, m, salt):
        kept = {k: v for k, v in m.items() if k not in ("email", "last_modified")}
        return "sha256:" + hashlib.sha256((salt + ":" + json.dumps(kept, sort_keys=True)).encode()).hexdigest()

    def save(self, payload, **kwargs):
        self.trace.append(payload["kind"])
        return super().save(payload, **kwargs)

    def lookup(self, phone, member_nos, *, email=None):
        if self.fail_lookup:
            raise dl.BridgeError(self.fail_lookup)
        assert phone is None and len(member_nos) <= sync.PENDING_LOOKUP_BATCH and (email is None) == bool(member_nos)
        self.lookups.append(len(member_nos))
        keys = {sync.member_no_key(no) for no in member_nos}
        return [sync.Ac2Member(m["member_no"], m["name"], None, m["email"], m.get("dob"), None, m["type"], m["active"], m["expiry"], False)
                for m in self.members.values() if sync.member_no_key(m["member_no"]) in keys
                or (email is not None and (m["email"] or "").strip().lower() == email.lower())]

    def email_member(self, member_no, salt):
        if self.fail_email:
            raise dl.BridgeError(self.fail_email)
        m = self.members.get(member_no)
        if m is None:
            return ef.EmailRead(False)
        blank = ef.email_blank(m["email"])
        return ef.EmailRead(True, m["type"], m["active"], blank, None if blank else ef.email_fingerprint(salt, m["email"]), m["last_modified"],
                            self.fields(m, salt))

    def email_save(self, payload, *, move_id, deadline, on_started):
        ef.check_save_payload(payload)
        on_started(4242, "fake-created")
        fence = self.claims / ("fence-" + move_id.removeprefix("write-") + ".claim")
        if self.email_mode == "crash_before_claim":
            raise RuntimeError("parent stopped")
        m = self.members.get(payload["member_no"])
        if self.before_email_save is not None:
            hook, self.before_email_save = self.before_email_save, None
            hook(m)
        if m is None:
            return bm.SaveOutcome("SKIPPED", "member_not_found")
        now = m["email"]
        if payload["kind"] == "fill":
            if m["type"] not in ef.MEMBER_TYPES:
                return bm.SaveOutcome("SKIPPED", "type_not_in_scope_now")
            if not ef.email_blank(now):
                return bm.SaveOutcome("SKIPPED", "email_not_blank_now")
        elif ef.email_blank(now) or ef.email_fingerprint(payload["salt"], now) != payload["email_digest"]:
            return bm.SaveOutcome("SKIPPED", "email_not_ours_now")
        if m["last_modified"] != payload["expected_last_modified_local"]:
            return bm.SaveOutcome("SKIPPED", "changed_since_read")
        fence.write_text(json.dumps({"before_digest": self.fields(m, payload["salt"])}), encoding="ascii")
        if self.email_mode == "lost_unsaved":
            return bm.SaveOutcome("UNCERTAIN", "writer_timeout")
        self.trace.append(payload["kind"])
        self.email_saves.append((payload["kind"], payload["member_no"]))
        self.tick += 1
        m["email"] = payload["email"]
        m["last_modified"] = f"2026-11-19T04:00:{self.tick:02d}.007"
        if self.email_mode == "lost_saved":
            return bm.SaveOutcome("UNCERTAIN", "writer_timeout")
        if self.email_mode == "changes_name":
            m["name"] = "changed"
            return bm.SaveOutcome("HELD", "readback_fields_changed", m["last_modified"], ("Name",))
        return bm.SaveOutcome("DONE", None, m["last_modified"])


class Base(core.Base):
    CONFIG = {}

    def setUp(self):
        super().setUp()
        self.shopify = EmailShopify()
        self.book = EmailBook([], self.root / "claims")
        self.sync_ledger = sync.SyncLedger(self.sync_root, clock=lambda: self.now, check_custody=False)
        self.addCleanup(self.close_sync, self.sync_ledger)
        self.sync_ledger.init_meta(autocount_book="AED_TESTINGAPI", store_gid=core.STORE_GID, shop_domain=core.SHOP)
        self.sync_ledger.mark_undo_readers_ready()
        self.printed = io.StringIO()
        self.closed: list = []

    def tearDown(self):
        """E6: no email in any output, or in any file the step or the core keeps."""

        super().tearDown()
        secrets_ = [v["email"] for v in self.book.members.values() if v["email"] and "@" in v["email"]]
        secrets_ += [(c.get("defaultEmailAddress") or {}).get("emailAddress") or "" for c in self.shopify.contacts.values()]
        texts = {"cli": json.dumps(self.emitted) + self.printed.getvalue()}
        for path in self.root.rglob("*"):
            if path.is_file() and path.suffix not in (".lock",):
                with contextlib.suppress(PermissionError):  # the owner lock file of the open ledger
                    texts[path.name] = path.read_bytes().decode("latin-1")
        for secret in secrets_:
            for part in {secret, secret.split("@")[0]}:
                if len(part) > 4:
                    for name, text in texts.items():
                        self.assertNotIn(part, text, name)

    def close_sync(self, ledger) -> None:
        if ledger not in self.closed:
            self.closed.append(ledger)
            ledger.close()

    # -- the world -----------------------------------------------------------------
    def settings(self, mode: str = "on", **changes) -> None:
        value = {"schema": ef.SETTINGS_SCHEMA, "mode": mode, "shop_email_domains": [SHOP_DOMAIN], "birthday_month_metafield": MONTH_FIELD, **changes}
        (self.root / ef.SETTINGS_FILE).write_text(json.dumps(value), encoding="utf-8")

    def signed_up(self, n: int = 1, *, code: str = "older_member_phone_and_name", origin: str = "matched", online: str | None = "default",
                  ac2_email: str | None = None, name: str | None = None, first: str = "Fake", last: str | None = None, month: str | None = None,
                  dob: str | None = None, linked: bool = True, **member) -> str:
        """A member in AutoCount, the online customer, and the sync's link."""

        no = core.sg(n)
        # Letters only: names are compared word by word.
        word = "Abcdefghij"[n % 10] * 4
        self.book.members[no] = {**core.fake_member(no, name=name or f"Fake Member {word}", **member), "email": ac2_email, "dob": dob}
        self.shopify.contacts[core.customer_gid(n)] = {
            "firstName": first, "lastName": last if last is not None else f"Member {word}",
            "defaultEmailAddress": None if online is None else {"emailAddress": email(n) if online == "default" else online},
            "birthday": None if month is None else {"value": month}}
        if linked:
            self.sync_link(n, no, origin=origin, code=code)
        return no

    def sync_link(self, n: int, no: str, *, origin: str = "matched", code: str = "older_member_phone_and_name") -> None:
        with self.sync_ledger.tx() as conn:
            self.sync_ledger.add_link(conn, core.customer_gid(n), no, origin, code)

    def undo_link(self, n: int) -> None:
        sync.undo_link_pair(self.sync_ledger, claims=NO_CLAIMS, customer_ref=self.sync_ledger.ref("c", core.customer_gid(n)),
                            member_ref=self.sync_ledger.ref("m", sync.member_no_key(core.sg(n))), apply=True)

    def link_again(self, n: int) -> None:
        no = core.sg(n)
        with self.sync_ledger.tx() as conn:
            conn.execute(f"INSERT INTO lu.pair_relinks({sync.LINK_COLUMNS}) VALUES (?, ?, ?, 'matched', ?, ?)",
                         (core.customer_gid(n), no, sync.member_no_key(no), sync.LINK_PAIR_CODE, dl.ts(self.now)))

    def right_person(self, n: int) -> int:
        """Customer n + 10 is who member n really is: the owner links them by
        hand after the wrong link of customer n was undone."""

        no, right = core.sg(n), n + 10
        self.shopify.contacts[core.customer_gid(right)] = {
            "firstName": "Fake", "lastName": "Rightful", "defaultEmailAddress": {"emailAddress": email(right)}, "birthday": None}
        with self.sync_ledger.tx() as conn:
            conn.execute(f"INSERT INTO lu.pair_relinks({sync.LINK_COLUMNS}) VALUES (?, ?, ?, 'matched', ?, ?)",
                         (core.customer_gid(right), no, sync.member_no_key(no), sync.LINK_PAIR_CODE, dl.ts(self.now)))
        return right

    def staff_types(self, no: str, value: str | None) -> None:
        self.book.members[no].update(email=value, last_modified="2026-11-25T10:00:00.500")

    def engine(self, **overrides) -> bm.BenefitsEngine:
        super().engine(**overrides)  # opens the ledger once
        return bm.BenefitsEngine(self.cfg(**overrides), self.ledger, shopify=self.shopify, ac2=self.book,
                                 writer_probe=lambda pid, created: self.probe_result)

    def run_apply(self, **overrides) -> dict:
        return self.engine(**overrides).run(apply=True)

    def later(self) -> None:
        """The next day: due again, and any save's time limit long past."""

        self.advance(hours=25)

    def email_of(self, no: str) -> str | None:
        return self.book.members[no]["email"]

    def record(self, sql: str, *values) -> list[tuple]:
        conn = sqlite3.connect((self.root / ef.RECORD_FILE).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            return [tuple(row) for row in conn.execute(sql, values)]
        finally:
            conn.close()

    def pair_state(self, n: int = 1) -> tuple | None:
        return next(iter(self.record("SELECT state, code FROM pairs WHERE customer_gid = ?", core.customer_gid(n))), None)

    def pair(self, n: int = 1) -> dict:
        return {"customer_ref": self.ledger.ref("c", core.customer_gid(n)), "member_last3": core.sg(n)[-3:]}

    def pair_on(self, customer: int, no: str) -> dict:
        self.engine()
        return {"customer_ref": self.ledger.ref("c", core.customer_gid(customer)), "member_last3": no[-3:]}

    def undo_email(self, n: int = 1, *, apply: bool = True) -> dict:
        return self.engine().email_undo(**self.pair(n), everything=False, apply=apply)


# --------------------------------------------------------------------------
# The five journeys (each fails on the code before this change: the email
# stays blank)
# --------------------------------------------------------------------------

class JourneyTests(Base):
    def test_1_a_linked_member_with_no_email_gets_the_signups_and_nothing_else_changes(self):
        no = self.signed_up()
        before = dict(self.book.members[no])
        self.settings()
        result = self.run_apply()
        after = self.book.members[no]
        self.assertEqual(after["email"], email(1))
        self.assertEqual({k for k in after if after[k] != before[k]}, {"email", "last_modified"})
        self.assertEqual((result["counts"]["email_filled"], result["saves"], result["stopped"], result["alerts"]), (1, 0, None, []))
        self.assertEqual(self.pair_state(), ("filled", "email_filled"))
        self.later()
        self.run_apply()
        self.assertEqual(self.book.email_saves, [("fill", no)])

    def test_2_an_undone_link_takes_the_email_back(self):
        no = self.signed_up()
        self.settings()
        self.run_apply()
        self.assertEqual(self.email_of(no), email(1))
        self.undo_link(1)
        result = self.run_apply()
        self.assertIsNone(self.email_of(no))
        self.assertEqual((result["counts"]["email_taken_back"], self.pair_state()[0]), (1, "taken_back"))

    def test_3_an_email_staff_changed_after_the_fill_is_left_when_the_link_is_undone(self):
        no = self.signed_up()
        self.settings()
        self.run_apply()
        self.assertEqual(self.email_of(no), email(1))
        self.staff_types(no, "typed.by.staff@example.com")
        self.undo_link(1)
        result = self.run_apply()
        self.assertEqual(self.email_of(no), "typed.by.staff@example.com")
        self.assertEqual((result["counts"]["email_changed_by_staff"], self.pair_state()[0]), (1, "closed"))
        self.assertEqual(self.book.email_saves, [("fill", no)])

    def test_4_email_and_upgrade_in_one_run_and_member_removals_can_still_undo_the_upgrade(self):
        no = self.signed_up()
        self.shopify.add(core.order_node(1))
        self.settings()
        result = self.run_apply()
        self.assertEqual((self.email_of(no), self.book.members[no]["type"]), (email(1), "MEMBER"))
        self.assertEqual(self.book.trace, ["fill", "upgrade"])  # the upgrade is the record's last change
        self.assertEqual((result["counts"]["email_filled"], result["counts"]["upgraded"]), (1, 1))
        # Two days later the order is refunded in full.
        self.advance(days=2)
        self.shopify.add(core.order_node(1, lines=(("300.00", 1, 0, False, ()),), refunded="300.00", status="REFUNDED", updated="2026-11-20T03:00:00Z"))
        self.run_apply()
        # The real removals tool reads this very ledger and this very member.
        root = self.temp / "removals"
        (root / "claims").mkdir(parents=True)
        value = json.loads((ROOT / "config" / "member_removals.example.json").read_text(encoding="utf-8"))
        value.update(state_root=str(root), member_core_config="core.json", revoke_write_enabled=True)
        config = mr.parse_config(value, core_loader=lambda path: self.cfg())
        member = self.book.members[no]
        book = removals.FakeBook(root / "claims", lambda: self.now)
        book.add(1, member_no=no, expiry=member["expiry"], last_modified=member["last_modified"])
        ledger = mr.RemovalsLedger(root, clock=lambda: self.now)
        self.addCleanup(ledger.close)
        ledger.init_meta(config)
        revoked = mr.RemovalsEngine(config, ledger, ac2=book, writer_probe=lambda pid, created: "exited").run(("revoke",), apply=True, command="revoke")
        self.assertEqual((revoked["counts"].get("revoked"), book.members[no]["MemberType"]), (1, "GUEST"), revoked)

    def test_5_members_linked_long_ago_are_filled_a_few_a_run(self):
        numbers = [self.signed_up(n) for n in range(1, 8)]
        self.settings(max_saves_per_run=2)
        self.now += timedelta(days=200)
        filled = []
        for _ in range(4):
            result = self.run_apply()
            filled.append(sum(self.email_of(no) is not None for no in numbers))
            self.advance(minutes=30)
        self.assertEqual(filled, [2, 4, 6, 7])
        self.assertNotIn("email_save_cap_reached", result["counts"])


# --------------------------------------------------------------------------
# The rule
# --------------------------------------------------------------------------

class CheckTests(Base):
    def outcome(self, **member) -> tuple:
        """One fresh member through one run: its email after, the pair's
        state and the count that says why."""

        no = self.signed_up(**member)
        before = self.email_of(no)
        self.settings()
        result = self.run_apply()
        self.assertEqual(self.email_of(no) != before, "email_filled" in result["counts"])
        return (self.email_of(no), *(self.pair_state() or (None, next(iter(result["counts"]), None))))

    def test_each_check_leaves_the_record_as_it_was(self):
        cases = {
            "an email is there": (dict(ac2_email="staff@example.com"), "staff@example.com", "closed", "email_already_there"),
            "inactive": (dict(active="F"), None, "open", "email_member_inactive"),
            "another type": (dict(member_type="Default"), None, "open", "email_member_type"),
            "no email online": (dict(online=None), None, "open", "email_online_unusable"),
            "email with a gap": (dict(online="two words@example.com"), None, "open", "email_online_unusable"),
            "placeholder": (dict(online="na@example.com"), None, "open", "email_online_placeholder"),
            "the shop's own": (dict(online=f"counter@{SHOP_DOMAIN}"), None, "open", "email_online_placeholder"),
            "another name": (dict(last="Someone Else"), None, "open", "email_name_differs"),
            "only an initial": (dict(first="F", last="", name="F Member"), None, "open", "email_name_initial_only"),
            "another birthday month": (dict(month="4", dob="1990-07-20"), None, "open", "email_birthday_month_differs"),
        }
        for name, (member, *expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.outcome(**member), tuple(expected))
            self.tearDown()
            self.doCleanups()
            self.setUp()

    def test_blank_and_matching_records_are_filled(self):
        for name, member in {"only spaces": dict(ac2_email="  "), "a member": dict(member_type="MEMBER"), "same month": dict(month="7", dob="1990-07-20"),
                             "month unknown": dict(month="7"), "names in another order": dict(name="Member Bbbb Fake")}.items():
            with self.subTest(name):
                self.assertEqual(self.outcome(**member), (email(1), "filled", "email_filled"))
            self.tearDown()
            self.doCleanups()
            self.setUp()

    def test_each_kind_of_link(self):
        filled, blank = (email(1), "filled"), (None, None)
        cases = [("matched", code, filled) for code in sorted(ef.COVERED_LINK_CODES)]
        cases += [("matched", code, blank) for code in sorted(ef.NOT_COVERED_LINK_CODES)]
        cases += [("created_in_ac2", "created_from_shopify", blank), ("created_in_shopify", "bf2_created", blank), ("matched", "made_up_code", blank)]
        for origin, code, expected in cases:
            with self.subTest(origin=origin, code=code):
                self.assertEqual(self.outcome(origin=origin, code=code)[:2], expected)
            self.tearDown()
            self.doCleanups()
            self.setUp()

    def test_an_unknown_kind_of_link_is_counted(self):
        self.assertEqual(self.outcome(code="made_up_code")[2], "email_link_code_unknown")

    def test_every_code_the_sync_links_with_is_decided_here(self):
        """A new kind of link in the sync fails this until someone decides it."""

        source = (ROOT / "directlocal" / "xb_member_sync.py").read_text(encoding="utf-8")
        constants = {name: getattr(sync, name) for name in ("OLDER_MEMBER_LINK_CODE", "MATCH_RULE_LINK_CODE", "LINK_PAIR_CODE", "XT_CREATED_LINK_CODE")}
        found = set(re.findall(r'Decision\("LINK", "([a-z0-9_]+)"', source)) | set(re.findall(r'"matched", "([a-z0-9_]+)"', source))
        found |= {constants[name] for name in re.findall(r'(?:Decision\("LINK", |"matched", |code = |_link_sign_up\([^\n]*, )([A-Z_]+_CODE)\b', source)}
        self.assertGreaterEqual(len(found), 10)
        self.assertEqual(found, ef.COVERED_LINK_CODES | ef.NOT_COVERED_LINK_CODES)
        self.assertFalse(ef.COVERED_LINK_CODES & ef.NOT_COVERED_LINK_CODES)
        self.assertEqual(re.findall(r'add_link\([^\n]*"(created_in_\w+)"', source) and set(re.findall(r'add_link\([^\n]*"(created_in_\w+)"', source))
                         - ef.CREATED_ORIGINS, set())

    def test_the_owners_hand_link_needs_no_name_match(self):
        self.assertEqual(self.outcome(code=sync.LINK_PAIR_CODE, last="Someone Else", month="4", dob="1990-07-20")[:2], (email(1), "filled"))

    def test_name_and_month_checks_are_the_older_member_links_own(self):
        """``person_doubt`` gives the sync's own answer for the same two people."""

        same = {None: None, "name": "email_name_differs", "birthday_month": "email_birthday_month_differs", "one_word": "email_name_initial_only"}
        compared = 0
        people = [("Fake", "Member"), ("Fake", ""), ("F", ""), ("Fake Bin", "Member"), ("Someone", "Else"), ("", "")]
        for first, last in people:
            for name in ("Fake Member", "MEMBER FAKE", "Fake", "F Member", "Fake Member Bin", "", None):
                for month, dob in ((None, None), ("4", "1990-04-02"), ("4", "1990-07-20"), ("4", None)):
                    with self.subTest(first=first, last=last, name=name, month=month, dob=dob):
                        member = sync.Ac2Member(core.sg(1), name, core.sg(1), None, dob, None, "GUEST", "T", None, False)
                        customer = sync.ShopifyCustomer(core.customer_gid(1), first, last, core.sg(1), None, None, None, (), None, None, month)
                        theirs = sync.older_member_doubt(customer, core.sg(1), member, [member])
                        compared += theirs in same
                        if theirs in same:
                            self.assertEqual(ef.person_doubt(ef.Contact(first, last, None, month), member), same[theirs])
        self.assertGreater(compared, 60)

    def test_an_email_another_member_has_is_not_used_twice(self):
        no = self.signed_up()
        self.book.members[core.sg(2)] = {**core.fake_member(core.sg(2)), "email": email(1).upper()}
        self.settings()
        self.assertEqual(self.run_apply()["counts"]["email_on_another_member"], 1)
        self.assertIsNone(self.email_of(no))

    def test_a_customer_linked_to_two_members_is_left(self):
        no = self.signed_up()
        self.engine()
        self.ledger.add_claim(core.customer_gid(1), core.sg(2), "order", "claimed")
        self.settings()
        result = self.run_apply()
        self.assertEqual((self.email_of(no), result["counts"]["email_link_conflict"]), (None, 2))

    def test_the_member_cores_own_link_is_filled_and_its_unlink_takes_the_email_back(self):
        no = self.signed_up(linked=False)
        self.engine()
        self.ledger.add_claim(core.customer_gid(1), no, "order", "claimed")
        self.settings()
        self.run_apply()
        self.assertEqual(self.email_of(no), email(1))
        self.engine().unlink(customer_ref=self.pair()["customer_ref"], member_last3=no[-3:], reason="wrong_person", accept_applied=False, apply=True)
        self.run_apply()
        self.assertEqual((self.email_of(no), self.pair_state()[0]), (None, "taken_back"))

    def test_a_recent_upgrade_by_this_tool_waits_for_the_refund_window(self):
        no = self.signed_up()
        self.shopify.add(core.order_node(1))
        self.run_apply()  # no settings file yet: the upgrade only
        self.assertEqual((self.book.members[no]["type"], self.email_of(no)), ("MEMBER", None))
        self.settings()
        self.assertEqual(self.run_apply()["counts"]["email_waits_for_refund_window"], 1)
        self.advance(days=58)
        self.run_apply()
        self.assertIsNone(self.email_of(no))
        self.advance(days=2)
        self.run_apply()
        self.assertEqual(self.email_of(no), email(1))

    def test_the_wait_is_the_member_cores_own_refund_window(self):
        self.assertEqual(ef.UPGRADE_WAIT, bm.SHOPIFY_ORDER_WINDOW)
        self.assertEqual(ef.MEMBER_TYPES, bm.SCOPE_TYPES)

    def test_an_email_typed_between_the_read_and_the_save_stays(self):
        no = self.signed_up()
        self.settings()
        self.book.before_email_save = lambda m: self.staff_types(no, "typed.by.staff@example.com")
        self.assertEqual(self.run_apply()["counts"]["email_not_blank_now"], 1)
        self.assertEqual(self.email_of(no), "typed.by.staff@example.com")
        self.assertEqual(self.run_apply()["counts"]["email_already_there"], 1)  # looked at again on the next run
        self.assertEqual((self.book.email_saves, self.pair_state()[0]), ([], "closed"))

    def test_another_change_between_the_read_and_the_save_is_tried_again_next_run(self):
        no = self.signed_up()
        self.settings()
        self.book.before_email_save = lambda m: m.update(last_modified="2026-11-18T05:00:00.123")
        self.assertEqual(self.run_apply()["counts"]["changed_since_read"], 1)
        self.assertIsNone(self.email_of(no))
        self.run_apply()
        self.assertEqual(self.email_of(no), email(1))

    def test_a_blank_member_is_looked_at_again_once_a_day_and_a_closed_one_never(self):
        no = self.signed_up(online=None)
        self.signed_up(2, ac2_email="staff@example.com")
        self.settings()
        self.run_apply()
        self.run_apply()
        self.assertEqual(self.book.lookups, [2])
        self.later()
        self.shopify.contacts[core.customer_gid(1)]["defaultEmailAddress"] = {"emailAddress": email(1)}
        self.staff_types(core.sg(2), None)
        self.run_apply()
        self.assertEqual((self.email_of(no), self.email_of(core.sg(2))), (email(1), None))
        self.assertEqual(self.book.lookups, [2, 1, 0])  # one member, then who else has the email

    def test_the_reading_is_bounded(self):
        for n in range(1, 46):
            self.signed_up(n, ac2_email="staff@example.com")
        self.settings()
        result = self.run_apply()
        self.assertEqual((self.book.lookups, result["counts"]["email_already_there"], result["counts"]["email_more_to_look_at"]), ([20, 20], 40, 1))
        self.run_apply()
        self.assertEqual(self.book.lookups, [20, 20, 5])


class SameAnswerTests(Base):
    """#268 row 154: the step asks the member core whether a pair is linked. It reads no link by itself, so a pair that
    only one of the two ledgers undid is not linked here either."""

    APART = ("undone in the sync", "called NOT SAME in the sync", "unlinked in the member core")

    def linked_twice(self, how: str) -> str:
        """The same pair in both ledgers; a pair the sync asks about has only the member core's link."""

        no = self.signed_up(linked=how != "called NOT SAME in the sync")
        self.engine()
        self.ledger.add_claim(core.customer_gid(1), no, "order", "claimed")
        self.settings()
        return no

    def take_apart(self, how: str) -> None:
        if how == "undone in the sync":
            self.undo_link(1)
        elif how == "unlinked in the member core":
            self.engine().unlink(customer_ref=self.pair()["customer_ref"], member_last3=core.sg(1)[-3:], reason="wrong_person", accept_applied=False,
                                 apply=True)
        else:
            self.sync_ledger.record_missed_match(core.customer_gid(1), core.sg(1), "match_same_mobile_other_name", signed_up=self.now,
                                                 member_created=None, names_match=True)
            case, = self.sync_ledger.open_cases(gid=core.customer_gid(1))
            self.sync_ledger.dismiss_missed_match(sync._missed_match_view(case, self.sync_ledger.meta()["ref_key"])["case_ref"], apply=True)

    def each(self, check) -> None:
        for how in self.APART:
            with self.subTest(how):
                check(how, self.linked_twice(how))
            self.tearDown()
            self.doCleanups()
            self.setUp()

    def test_a_pair_that_only_one_ledger_undid_gets_no_email(self):
        def check(how, no):
            self.take_apart(how)
            self.run_apply()
            self.assertEqual((self.email_of(no), self.book.email_saves), (None, []))
            with self.assertRaises(dl.DirectLocalError) as refused:
                self.engine().email_fill(**self.pair(), apply=False, max_members=1)
            self.assertEqual(refused.exception.code, "email_fill_pair_not_linked")

        self.each(check)

    def test_an_email_written_before_only_one_ledger_undid_the_pair_is_taken_back(self):
        def check(how, no):
            self.run_apply()
            self.assertEqual(self.email_of(no), email(1))
            self.later()
            self.take_apart(how)
            self.run_apply()
            self.assertEqual((self.email_of(no), self.pair_state()[0]), (None, "taken_back"))

        self.each(check)

    def test_a_pair_a_person_linked_again_gets_its_email(self):
        def check(how, no):
            self.take_apart(how)
            self.advance(minutes=1)
            if how == "unlinked in the member core":
                self.undo_link(1)  # the sync's own link stands: ``link-pair`` asks for its undo first
            sync._add_hand_link(self.sync_ledger, core.customer_gid(1), no, lambda: None)
            self.run_apply()
            self.assertEqual(self.email_of(no), email(1))

        self.each(check)

    def test_both_linked_is_filled_and_the_step_and_the_core_name_the_same_pairs(self):
        no = self.linked_twice("undone in the sync")
        self.signed_up(2)
        self.signed_up(3)
        self.ledger.add_claim(core.customer_gid(3), core.sg(3), "order", "claimed")
        self.undo_link(3)
        engine = self.engine()
        engine._load_links()
        self.assertEqual({pair for pair in engine._email_links().in_use}, {(gid, sync.member_no_key(number)) for gid, (number, _) in engine.basis.items()})
        self.run_apply()
        self.assertEqual([self.email_of(core.sg(n)) for n in (1, 2, 3)], [email(1), email(2), None])
        self.assertEqual(self.email_of(no), email(1))


# --------------------------------------------------------------------------
# Taking back, and a save whose result is unknown
# --------------------------------------------------------------------------

class TakeBackTests(Base):
    def filled(self, n: int = 1) -> str:
        no = self.signed_up(n)
        self.settings()
        self.run_apply()
        self.assertEqual(self.email_of(no), email(n))
        return no

    def test_a_missing_link_is_no_proof_of_an_undo(self):
        """E2: a new, empty sync ledger in the old one's place takes nothing back."""

        no = self.filled()
        backup = self.root.parent / "backup-of-the-sync"
        self.addCleanup(shutil.rmtree, backup, True)
        self.close_sync(self.sync_ledger)
        shutil.copytree(self.sync_root, backup)
        self.lose_the_sync_ledger()
        self.assert_kept_and_told_once(no)
        # The right file put back: an ordinary pair again, and nothing is counted any more.
        self.close_sync(self.sync_ledger)
        shutil.rmtree(self.sync_root)
        shutil.copytree(backup, self.sync_root)
        self.open_the_sync_ledger()
        self.assertEqual(self.run_apply()["alerts"], [])
        self.assertEqual((self.email_of(no), self.pair_state()), (email(1), ("filled", "email_filled")))

    def lose_the_sync_ledger(self) -> None:
        self.close_sync(self.sync_ledger)
        shutil.rmtree(self.sync_root)
        self.sync_root.mkdir()
        self.open_the_sync_ledger()
        self.sync_ledger.init_meta(autocount_book="AED_TESTINGAPI", store_gid=core.STORE_GID, shop_domain=core.SHOP)
        self.sync_ledger.mark_undo_readers_ready()

    def open_the_sync_ledger(self) -> None:
        self.sync_ledger = sync.SyncLedger(self.sync_root, clock=lambda: self.now, check_custody=False)
        self.addCleanup(self.close_sync, self.sync_ledger)

    def claimed_and_unlinked(self) -> str:
        """This tool's own claim of the pair, voided by hand a day ago."""

        no = self.signed_up(linked=False)
        self.engine()
        self.ledger.add_claim(core.customer_gid(1), no, "order", "claimed")
        self.unlink_claim(no)
        self.later()
        return no

    def unlink_claim(self, no: str) -> None:
        self.engine().unlink(customer_ref=self.pair()["customer_ref"], member_last3=no[-3:], reason="wrong_person", accept_applied=False, apply=True)

    def test_an_undo_from_before_the_email_is_no_proof_either(self):
        """Row 76: unlinked here, linked again by a person, filled; then the sync's file is lost."""

        no = self.claimed_and_unlinked()
        self.sync_link(1, no, code=sync.LINK_PAIR_CODE)
        self.settings()
        self.run_apply()
        self.assertEqual(self.email_of(no), email(1))
        self.lose_the_sync_ledger()
        for _ in range(2):
            self.later()
            self.run_apply()
        self.assertEqual((self.email_of(no), self.pair_state()[0]), (email(1), "filled"))

    # -- #268 row 128: undone after the email, linked again, and that link is lost with the sync's file
    def filled_then_unlinked(self) -> str:
        """Written on this tool's own claim, which a person voids later."""

        no = self.signed_up(linked=False)
        self.engine()
        self.ledger.add_claim(core.customer_gid(1), no, "order", "claimed")
        self.settings()
        self.run_apply()
        self.assertEqual(self.email_of(no), email(1))
        self.later()
        self.unlink_claim(no)
        self.advance(minutes=1)
        return no

    def link_by_hand(self, no: str) -> None:
        sync._add_hand_link(self.sync_ledger, core.customer_gid(1), no, lambda: None)
        self.advance(minutes=1)

    def assert_kept_and_told_once(self, no: str) -> None:
        told = []
        for _ in range(3):
            self.later()
            told.append(self.run_apply()["alerts"])
        self.assertEqual((self.email_of(no), self.pair_state()), (email(1), ("filled", ef.LINK_GONE_CODE)))
        self.assertEqual(told, [[ef.LINK_GONE_CODE], [], []])
        digest = bm.ledger_digest(self.root, hours=1, now=self.now, config=self.cfg())
        self.assertEqual(digest["email_fill"]["link_gone"], 1)  # the daily look still shows it when the alert is old

    def test_a_link_made_after_the_undo_and_lost_with_the_file_takes_nothing_back(self):
        for seen in (True, False):
            with self.subTest(a_run_saw_the_new_link=seen):
                self.tearDown()
                self.doCleanups()
                self.setUp()
                no = self.filled_then_unlinked()
                self.link_by_hand(no)
                if seen:
                    self.assertEqual(self.run_apply()["alerts"], [])
                self.lose_the_sync_ledger()
                self.assert_kept_and_told_once(no)

    def test_an_older_backup_without_the_new_link_takes_nothing_back(self):
        """The ledger that is put back is as old as before: only the last time the pair was seen linked tells."""

        no = self.filled_then_unlinked()
        backup = self.root.parent / "backup-of-the-sync"
        self.addCleanup(shutil.rmtree, backup, True)
        self.close_sync(self.sync_ledger)
        shutil.copytree(self.sync_root, backup)
        self.open_the_sync_ledger()
        self.link_by_hand(no)
        self.assertEqual(self.run_apply()["alerts"], [])
        self.close_sync(self.sync_ledger)
        shutil.rmtree(self.sync_root)
        shutil.copytree(backup, self.sync_root)
        self.open_the_sync_ledger()
        self.assert_kept_and_told_once(no)

    def test_a_kept_email_is_settled_by_a_person(self):
        """Linked again: it is an ordinary pair. Undone after that, or ``email-undo``: the email goes."""

        for how in ("undone again", "email-undo"):
            with self.subTest(how):
                self.tearDown()
                self.doCleanups()
                self.setUp()
                no = self.filled_then_unlinked()
                self.link_by_hand(no)
                self.lose_the_sync_ledger()
                self.assert_kept_and_told_once(no)
                if how == "email-undo":
                    self.undo_email()
                else:
                    self.link_by_hand(no)
                    self.run_apply()
                    self.assertEqual((self.email_of(no), self.pair_state()), (email(1), ("filled", "email_filled")))
                    self.later()
                    self.undo_link(1)
                    self.run_apply()
                self.assertEqual((self.email_of(no), self.pair_state()[0]), (None, "taken_back"))

    def test_an_undo_after_a_run_saw_the_pair_linked_again_takes_the_email_back(self):
        no = self.filled_then_unlinked()
        self.link_by_hand(no)
        self.run_apply()
        self.undo_link(1)  # in the same second as that run began
        self.assertEqual(self.run_apply()["alerts"], [])
        self.assertEqual((self.email_of(no), self.pair_state()[0]), (None, "taken_back"))

    def test_a_new_undo_after_an_old_one_takes_the_email_back(self):
        no = self.claimed_and_unlinked()
        self.sync_link(1, no, code=sync.LINK_PAIR_CODE)
        self.settings()
        self.run_apply()
        self.assertEqual(self.email_of(no), email(1))
        self.later()
        self.undo_link(1)
        self.run_apply()
        self.assertEqual((self.email_of(no), self.pair_state()[0]), (None, "taken_back"))

    def test_a_second_unlink_of_the_same_pair_takes_the_email_back(self):
        """Two undo records of one pair: the last one counts."""

        no = self.signed_up()
        self.undo_link(1)
        self.later()
        self.link_again(1)
        self.settings()
        self.run_apply()
        self.assertEqual(self.email_of(no), email(1))
        self.later()
        self.undo_link(1)
        self.run_apply()
        self.assertEqual((self.email_of(no), self.pair_state()[0]), (None, "taken_back"))

    def test_an_undo_made_while_the_email_was_being_written_takes_it_back(self):
        """Row 76: the run read the links before the undo, so the email still
        lands; the next run takes it back, also for an undo older than the save."""

        def undo(*_):
            self.advance(seconds=5)
            self.undo_link(1)
            self.advance(seconds=5)

        def before_the_save_is_recorded():
            real = self.shopify.contact

            def contact(*args):
                self.shopify.contact = real
                undo()
                return real(*args)
            self.shopify.contact = contact

        for label, arrange in (("before the save is on record", before_the_save_is_recorded), ("during the save", lambda: setattr(self.book, "before_email_save", undo))):
            with self.subTest(label):
                self.tearDown()
                self.doCleanups()
                self.setUp()
                no = self.signed_up()
                self.settings()
                arrange()
                self.run_apply()
                self.assertEqual((self.email_of(no), self.sync_ledger.reader_link_for(gid=core.customer_gid(1))), (email(1), None))
                self.run_apply()
                self.assertEqual((self.email_of(no), self.pair_state()[0]), (None, "taken_back"))

    def test_an_email_of_ours_that_staff_typed_on_another_member_is_not_waited_for(self):
        """Row 78: it was written for member 2, so nothing of ours is on member 1."""

        self.signed_up(2)
        self.settings()
        self.run_apply()
        no = self.signed_up(1, linked=False)
        self.staff_types(no, email(2))
        right = self.right_person(1)
        self.assertEqual(self.run_apply()["counts"].get("email_waits_for_take_back"), None)
        self.assertEqual((self.pair_state(right), self.email_of(no)), (("closed", "email_already_there"), email(2)))

    def test_a_wrong_email_that_came_back_after_the_take_back_is_not_waited_for(self):
        """Row 78: a member's screen left open saved it again; it is staff's now."""

        no = self.filled()
        self.undo_link(1)
        self.run_apply()
        self.assertEqual((self.email_of(no), self.pair_state()[0]), (None, "taken_back"))
        self.staff_types(no, email(1))
        right = self.right_person(1)
        self.assertEqual(self.run_apply()["counts"].get("email_waits_for_take_back"), None)
        self.assertEqual((self.pair_state(right), self.email_of(no)), (("closed", "email_already_there"), email(1)))

    def test_an_unreadable_undo_file_stops_the_step_and_nothing_is_guessed(self):
        no = self.filled()
        self.undo_link(1)
        self.close_sync(self.sync_ledger)
        for path in self.sync_root.glob(sync.LINK_UNDOS_FILE + "*"):
            path.unlink()
        (self.sync_root / sync.LINK_UNDOS_FILE).write_bytes(b"not a database at all")
        with self.assertRaises(dl.DirectLocalError):
            self.run_apply()
        self.assertEqual(self.email_of(no), email(1))

    def test_a_pair_never_gets_a_second_email(self):
        no = self.filled()
        self.undo_link(1)
        self.run_apply()
        self.link_again(1)
        self.later()
        result = self.run_apply()
        self.assertEqual((self.email_of(no), result["counts"]["email_taken_back_before"]), (None, 1))
        self.assertEqual([kind for kind, _ in self.book.email_saves], ["fill", "take_back"])

    def test_five_wrong_links_put_right_at_once_all_get_the_right_email(self):
        """More take-backs than one run may save: the right person's pair
        waits for the wrong email to go, instead of being closed by it."""

        numbers = [self.signed_up(n) for n in range(1, 6)]
        self.settings(max_saves_per_run=10)
        self.run_apply()
        self.assertEqual([self.email_of(no) for no in numbers], [email(n) for n in range(1, 6)])
        for n in range(1, 6):
            self.undo_link(n)
            self.right_person(n)
        self.settings(max_saves_per_run=3)
        first = self.run_apply()
        for _ in range(3):
            self.later()
            self.run_apply()
        self.assertEqual([self.email_of(no) for no in numbers], [email(n + 10) for n in range(1, 6)])
        self.assertEqual({self.pair_state(n + 10) for n in range(1, 6)}, {("filled", "email_filled")})
        self.assertEqual(first["counts"]["email_waits_for_take_back"], 2)
        self.assertEqual(len(self.book.email_saves), 15)  # five wrong, five taken back, five right

    def test_only_our_own_email_on_the_record_is_waited_for(self):
        """Staff typed over the wrong email: theirs closes the right pair,
        though the wrong pair still counts as filled."""

        no = self.filled()
        self.undo_link(1)
        right = self.right_person(1)
        self.staff_types(no, "typed.by.staff@example.com")
        self.settings("attended")
        self.assertEqual(self.engine().email_fill(**self.pair_on(right, no), apply=True, max_members=1)["counts"], {"email_already_there": 1})
        self.assertEqual((self.pair_state(1)[0], self.pair_state(right)[0]), ("filled", "closed"))
        self.assertEqual(self.email_of(no), "typed.by.staff@example.com")

    def test_undone_and_linked_again_before_the_next_run_keeps_the_email(self):
        no = self.filled()
        self.undo_link(1)
        self.link_again(1)
        self.run_apply()
        self.assertEqual((self.email_of(no), self.pair_state()[0]), (email(1), "filled"))

    def test_the_record_allows_one_landed_fill_per_pair(self):
        self.filled()
        conn = sqlite3.connect(self.root / ef.RECORD_FILE)
        self.addCleanup(conn.close)
        columns = "run_id, kind, customer_gid, member_no, member_no_key, expected_last_modified_local, salt, email_digest, created_at, updated_at, deadline_at"
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(f"INSERT INTO writes(write_id, state, {columns}) SELECT 'write-second', 'INTENT', {columns} FROM writes")


class UnknownResultTests(Base):
    def lost(self, mode: str) -> str:
        no = self.signed_up()
        self.book.members[core.sg(2)] = core.fake_member(core.sg(2), name="Fake Member 2")
        self.sync_link(2, core.sg(2), origin="created_in_ac2", code="created_from_shopify")
        self.shopify.add(core.order_node(2))  # another member's upgrade, waiting behind the email
        self.settings()
        self.book.email_mode = mode
        result = self.run_apply()
        self.assertEqual((result["alerts"], result["counts"].get("upgraded")), (["email_write_uncertain"], None))  # the run ends there
        self.book.email_mode = None
        return no

    def test_nothing_else_runs_while_the_writer_may_still_be_live(self):
        self.lost("lost_saved")
        result = self.run_apply()
        self.assertEqual((result["stopped"], result["alerts"], self.book.saves), ("writer_may_be_live", ["email_write_uncertain"], 0))
        self.later()
        self.probe_result = "running"
        self.assertEqual(self.run_apply()["stopped"], "writer_may_be_live")

    def test_each_result_is_settled_by_reading(self):
        no = core.sg(1)
        ours, other = email(1), "typed.by.staff@example.com"

        def outbound():
            claim = next((self.root / "claims").glob("fence-*.claim"))
            claim.with_suffix(".outcome").write_text(json.dumps({"outbound_queue_changed": True}), encoding="ascii")
        cases = {
            # name: (how the save was lost, what happened since, email after the next run, the code, the write's state)
            "saved": ("lost_saved", None, ours, "email_resolved_saved", "DONE"),
            "saved, staff typed another": ("lost_saved", lambda: self.staff_types(no, other), other, "email_resolved_other_email", "CLOSED"),
            "saved, staff cleared it": ("lost_saved", lambda: self.staff_types(no, None), None, "email_resolved_blank_changed_since", "CLOSED"),
            "saved, another column differs": ("lost_saved", lambda: self.book.members[no].update(name="changed"), ours, "email_resolved_fields_changed", "HELD"),
            "saved, something queued to go out": ("lost_saved", outbound, ours, "email_resolved_outbound_queue_changed", "HELD"),
            "member gone": ("lost_saved", lambda: self.book.members.pop(no), "gone", "email_resolved_member_missing", "HELD"),
            "not saved": ("lost_unsaved", None, None, "email_resolved_not_written", "NOT_WRITTEN"),
            "not saved, changed since": ("lost_unsaved", lambda: self.staff_types(no, None), None, "email_resolved_blank_changed_since", "CLOSED"),
            "never reached the save": ("crash_before_claim", None, None, "email_resolved_no_claim", "NOT_WRITTEN"),
        }
        for name, (mode, since, after, code, state) in cases.items():
            with self.subTest(name):
                self.lost(mode)
                if since is not None:
                    since()
                self.later()
                saves = len(self.book.email_saves)
                result = self.run_apply()
                self.assertIn(code, result["counts"])
                self.assertEqual(self.record("SELECT state FROM writes ORDER BY rowid LIMIT 1"), [(state,)])
                self.assertEqual(self.book.members[no]["email"] if no in self.book.members else "gone", after)
                self.assertEqual(len(self.book.email_saves), saves)  # settled by reading only
                if state == "NOT_WRITTEN":  # tried again a day later, so a save that keeps failing cannot hold up every upgrade
                    self.later()
                    self.run_apply()
                    self.assertEqual(self.email_of(no), ours)
                self.assertEqual(result["alerts"], ["email_write_held"] if state == "HELD" else [])
                if state == "HELD":
                    self.assertEqual(self.code(self.run_apply), "email_fill_held_rows_present")
            self.tearDown()
            self.doCleanups()
            self.setUp()

    def test_a_lost_take_back_is_settled_the_same_way(self):
        for mode, code in (("lost_saved", "email_resolved_saved"), ("lost_unsaved", "email_resolved_not_written")):
            with self.subTest(mode):
                no = self.signed_up()
                self.settings()
                self.run_apply()
                self.undo_link(1)
                self.book.email_mode = mode
                self.assertEqual(self.run_apply()["alerts"], ["email_write_uncertain"])
                self.book.email_mode = None
                self.later()
                self.assertIn(code, self.run_apply()["counts"])
                self.assertEqual((self.email_of(no), self.pair_state()[0]), (None, "taken_back"))
            self.tearDown()
            self.doCleanups()
            self.setUp()

    def test_an_unknown_result_is_settled_also_while_the_step_is_off(self):
        self.lost("lost_saved")
        self.settings("off")
        self.later()
        result = self.run_apply()
        self.assertEqual((result["counts"]["email_resolved_saved"], result["counts"]["upgraded"]), (1, 1))

    def test_an_unknown_result_is_settled_also_under_stop(self):
        """The runbook's way back to older code: settle first, ``STOP`` on."""

        for by in ("apply", "email-fill"):
            with self.subTest(by):
                self.lost("lost_saved")
                self.settings("attended")
                (self.root / bm.STOP_FILE).touch()
                self.later()
                saves = list(self.book.email_saves)
                result = self.run_apply() if by == "apply" else self.engine().email_fill(**self.pair(), apply=True, max_members=1)
                self.assertEqual((result["counts"]["email_resolved_saved"], self.pair_state()[0]), (1, "filled"))
                self.assertEqual((self.book.email_saves, self.book.saves), (saves, 0))
            self.tearDown()
            self.doCleanups()
            self.setUp()

    def test_a_held_save_is_released_after_a_look(self):
        no = self.signed_up()
        self.settings()
        self.book.email_mode = "changes_name"
        result = self.run_apply()
        self.assertEqual((result["stopped"], result["alerts"]), ("held:readback_fields_changed", ["email_write_held"]))
        self.assertEqual(self.code(self.run_apply), "email_fill_held_rows_present")
        self.later()

        def release(finding, **changes):
            return self.engine().release_held_email(**{**self.pair(), **changes}, finding=finding, apply=True)
        self.assertEqual(self.code(lambda: release("not_as_intended")), "release_finding_not_proven")
        self.assertEqual(self.code(lambda: release("as_intended", member_last3="zzz")), "release_no_held_write")
        self.assertEqual(release("as_intended")["pair_now"], "filled")
        self.assertEqual(self.run_apply()["alerts"], [])
        self.undo_link(1)
        self.run_apply()
        self.assertIsNone(self.email_of(no))

    def test_a_held_take_back_that_went_wrong_leaves_the_email_to_a_person(self):
        """Row 77, as the runbook says: both pairs end closed and no command takes the email away."""

        no = self.signed_up()
        self.settings()
        self.run_apply()
        self.undo_link(1)
        self.book.email_mode = "changes_name"
        self.assertEqual(self.run_apply()["alerts"], ["email_write_held"])
        self.book.email_mode = None
        self.staff_types(no, email(1))  # a screen left open saved it back
        right = self.right_person(1)
        self.later()
        self.assertEqual(self.engine().release_held_email(**self.pair(), finding="not_as_intended", apply=True)["pair_now"], "closed")
        self.run_apply()
        self.assertEqual((self.pair_state(1)[0], self.pair_state(right)[0]), ("closed", "closed"))
        self.assertEqual(self.code(self.undo_email), "email_undo_not_ours")
        self.assertEqual(self.email_of(no), email(1))

    def test_a_held_save_that_went_wrong_is_closed_by_its_release(self):
        no = self.signed_up()
        self.settings()
        self.book.email_mode = "changes_name"
        self.run_apply()
        self.staff_types(no, None)
        self.later()
        self.assertEqual(self.engine().release_held_email(**self.pair(), finding="not_as_intended", apply=True)["pair_now"], "closed")
        self.later()
        self.run_apply()
        self.assertIsNone(self.email_of(no))


# --------------------------------------------------------------------------
# Closure matrix (accepted plan, section on states)
# --------------------------------------------------------------------------

STAFF = "typed.by.staff@example.com"


class ClosureTests(Base):
    """Each state against each thing that can happen to it: the email after,
    and the pair's state. ``refused``: the command says no and changes nothing."""

    def reach(self, state: str) -> None:
        self.settings()
        if state == "blank":
            self.signed_up()
        elif state == "check fails":
            self.signed_up(last="Someone Else")
            self.run_apply()
        elif state == "staff's own":
            self.signed_up(ac2_email="staff@example.com")
            self.run_apply()
        elif state in ("filled", "taken back", "linked again"):
            self.signed_up()
            self.run_apply()
            if state != "filled":
                self.undo_link(1)
                self.run_apply()
            if state == "linked again":
                self.link_again(1)
        elif state in ("unknown", "held"):
            self.signed_up()
            self.book.email_mode = {"unknown": "lost_saved", "held": "changes_name"}[state]
            self.run_apply()
            self.book.email_mode = None
        self.later()

    def act(self, event: str) -> str:
        try:
            if event == "run":
                self.run_apply()
            elif event == "undone":
                with contextlib.suppress(dl.DirectLocalError):  # a pair with no link left has nothing to undo
                    self.undo_link(1)
                self.run_apply()
            elif event == "email-undo":
                self.undo_email()
            elif event == "staff type":
                self.staff_types(core.sg(1), STAFF)
                self.run_apply()
            elif event == "staff clear":
                self.staff_types(core.sg(1), None)
                self.run_apply()
        except dl.DirectLocalError as exc:
            return exc.code
        return "ok"

    def test_every_state_and_event(self):
        ours, own = email(1), "staff@example.com"
        not_ours, held, unsettled = "email_undo_not_ours", "email_fill_held_rows_present", "email_fill_uncertain_unresolved"
        ok = "ok"
        table = {
            # state: {event: (answer, email after, pair state after)}
            "blank": {"run": (ok, ours, "filled"), "undone": (ok, None, None), "email-undo": (not_ours, None, None), "staff type": (ok, STAFF, "closed")},
            "check fails": {"run": (ok, None, "open"), "undone": (ok, None, "open"), "email-undo": (not_ours, None, "open"),
                            "staff type": (ok, STAFF, "closed")},
            "staff's own": {"run": (ok, own, "closed"), "undone": (ok, own, "closed"), "email-undo": (not_ours, own, "closed"),
                            "staff type": (ok, STAFF, "closed"), "staff clear": (ok, None, "closed")},
            "filled": {"run": (ok, ours, "filled"), "undone": (ok, None, "taken_back"), "email-undo": (ok, None, "taken_back"),
                       "staff type": (ok, STAFF, "filled"), "staff clear": (ok, None, "filled")},
            "unknown": {"run": (ok, ours, "filled"), "undone": (ok, None, "taken_back"), "email-undo": (unsettled, ours, "open"),
                        "staff type": (ok, STAFF, "closed"), "staff clear": (ok, None, "closed")},
            "held": {event: (held, after, "open") for event, after in (("run", ours), ("undone", ours), ("email-undo", ours), ("staff type", STAFF),
                                                                       ("staff clear", None))},
            "taken back": {"run": (ok, None, "taken_back"), "undone": (ok, None, "taken_back"), "email-undo": (not_ours, None, "taken_back"),
                           "staff type": (ok, STAFF, "taken_back"), "staff clear": (ok, None, "taken_back")},
            "linked again": {"run": (ok, None, "taken_back"), "undone": (ok, None, "taken_back"), "email-undo": (not_ours, None, "taken_back"),
                             "staff type": (ok, STAFF, "taken_back"), "staff clear": (ok, None, "taken_back")},
        }
        for state, events in table.items():
            for event, expected in events.items():
                with self.subTest(state=state, event=event):
                    self.reach(state)
                    self.engine()
                    answer = self.act(event)
                    pair = self.pair_state()[0] if (self.root / ef.RECORD_FILE).exists() and self.pair_state() else None
                    self.assertEqual((answer, self.email_of(core.sg(1)), pair), expected)
                self.tearDown()
                self.doCleanups()
                self.setUp()

    def test_off_or_stop_saves_nothing_in_any_state(self):
        for switch in ("off", "attended", "STOP"):
            for state in ("blank", "check fails", "staff's own", "filled", "unknown", "taken back", "linked again"):
                for undone in (False, True):
                    with self.subTest(switch=switch, state=state, undone=undone):
                        self.reach(state)
                        if undone:
                            with contextlib.suppress(dl.DirectLocalError):
                                self.undo_link(1)
                        if switch == "STOP":
                            (self.root / bm.STOP_FILE).touch()
                        else:
                            self.settings(switch)
                        saves, before = list(self.book.email_saves), self.email_of(core.sg(1))
                        self.run_apply()
                        self.assertEqual((self.book.email_saves, self.email_of(core.sg(1))), (saves, before))
                    self.tearDown()
                    self.doCleanups()
                    self.setUp()


# --------------------------------------------------------------------------
# Switches, failures, commands
# --------------------------------------------------------------------------

class SwitchTests(Base):
    def test_no_settings_file_or_off_reads_and_makes_nothing(self):
        traces = []
        for mode in (None, "off", "attended"):
            no = self.signed_up()
            self.shopify.add(core.order_node(1))
            if mode is not None:
                self.settings(mode)
            result = self.run_apply()
            self.assertFalse((self.root / ef.RECORD_FILE).exists())
            result.pop("run_id")
            refs = [{**entry, "ref": entry["ref"][:2]} for entry in result.pop("refs")]
            traces.append((result, refs, self.shopify.calls, self.book.trace, self.book.lookups, self.email_of(no)))
            self.tearDown()
            self.doCleanups()
            self.setUp()
        self.assertEqual(traces[0], traces[1])
        self.assertEqual(traces[0], traces[2])
        self.assertEqual(traces[0][3:], (["upgrade"], [], None))

    def test_observe_never_touches_the_step(self):
        no = self.signed_up()
        self.settings()
        self.engine().run(apply=False)
        self.assertEqual((self.email_of(no), self.book.lookups, (self.root / ef.RECORD_FILE).exists()), (None, [], False))

    def test_stop_stops_both_and_stop_upgrades_only_the_upgrades(self):
        for name, expected in (("STOP", (None, "GUEST")), ("STOP_UPGRADES", (email(1), "GUEST"))):
            with self.subTest(name):
                no = self.signed_up()
                self.shopify.add(core.order_node(1))
                self.settings()
                (self.root / name).touch()
                result = self.run_apply()
                self.assertEqual((self.email_of(no), self.book.members[no]["type"]), expected)
                self.assertEqual((result["stopped"], result["alerts"]), ("stop_file_present", []))  # the daily check says paused for both
                (self.root / name).unlink()
                self.run_apply()
                self.assertEqual((self.email_of(no), self.book.members[no]["type"]), (email(1), "MEMBER"))
            self.tearDown()
            self.doCleanups()
            self.setUp()

    def test_a_stop_file_made_during_the_last_read_stops_the_save(self):
        """``STOP`` appears after every earlier look, for a fill and for a
        take-back: nothing is saved, and no save is put on record."""

        no = self.signed_up()
        self.settings()
        read_member, stop = self.book.email_member, self.root / bm.STOP_FILE

        def read_then_stop(member_no, salt):
            read = read_member(member_no, salt)
            stop.touch()
            return read
        for kind, before, after in (("fill", None, email(1)), ("take_back", email(1), None)):
            with self.subTest(kind):
                saves = list(self.book.email_saves)
                self.book.email_member = read_then_stop
                result = self.run_apply()
                self.book.email_member = read_member
                self.assertEqual((self.email_of(no), self.book.email_saves, result["stopped"]), (before, saves, "stop_file_present"))
                self.assertEqual(self.record("SELECT COUNT(*) FROM writes WHERE kind = ?", kind), [(0,)])
                stop.unlink()
                self.run_apply()
                self.assertEqual((self.email_of(no), self.book.email_saves), (after, [*saves, (kind, no)]))
            if kind == "fill":
                self.undo_link(1)

    def test_a_failed_read_lets_the_upgrades_run_and_ends_the_run_as_failed(self):
        for where, value, code in (("shopify.fail_contact", "shopify_graphql_error", "shopify_graphql_error"),
                                   ("book.fail_lookup", "bridge_read_timeout", "bridge_read_timeout"),
                                   ("book.fail_email", "bridge_read_timeout", "bridge_read_timeout")):
            with self.subTest(where):
                no = self.signed_up()
                self.shopify.add(core.order_node(1))
                self.settings()
                owner, name = where.split(".")
                setattr(getattr(self, owner), name, value)
                self.assertEqual(self.code(self.run_apply), code)
                self.assertEqual((self.book.members[no]["type"], self.email_of(no)), ("MEMBER", None))
                stored = json.loads(self.ledger.conn.execute("SELECT summary FROM runs ORDER BY rowid DESC LIMIT 1").fetchone()[0])
                self.assertEqual((stored["alerts"], stored["counts"]["upgraded"]), (["email_fill_failed"], 1))
            self.tearDown()
            self.doCleanups()
            self.setUp()

    def test_a_read_that_fails_while_a_save_is_unsettled_stops_the_run(self):
        self.signed_up()
        self.shopify.add(core.order_node(1))
        self.settings()
        self.book.email_mode = "lost_saved"
        self.run_apply()
        self.later()
        self.book.fail_email = "bridge_read_timeout"
        self.assertEqual(self.code(self.run_apply), "bridge_read_timeout")
        self.assertEqual(self.book.saves, 0)

    def test_settings_are_refused_never_guessed(self):
        good = {"schema": ef.SETTINGS_SCHEMA, "mode": "on", "shop_email_domains": [SHOP_DOMAIN], "birthday_month_metafield": MONTH_FIELD}
        self.assertEqual(ef.parse_settings(good), ef.Settings("on", (SHOP_DOMAIN,), MONTH_FIELD, 3))
        bad = {
            "keys": [{**good, "extra": 1}, {k: v for k, v in good.items() if k != "birthday_month_metafield"}, [], None],
            "schema": [{**good, "schema": "v0"}],
            "mode": [{**good, "mode": value} for value in ("ON", True, None, ["on"])],
            "shop_email_domains": [{**good, "shop_email_domains": value} for value in ([], None, "example.com", ["Example.com"], [1])],
            "birthday_month_metafield": [{**good, "birthday_month_metafield": value} for value in (None, {}, {**MONTH_FIELD, "type": "x"},
                                                                                               {"namespace": "A b", "key": "x"})],
            "max_saves_per_run": [{**good, "max_saves_per_run": value} for value in (0, 11, "3", True, None)],
        }
        for key, values in bad.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertEqual(self.code(lambda: ef.parse_settings(value)), f"email_fill_settings_{key}_invalid")
        self.signed_up()
        (self.root / ef.SETTINGS_FILE).write_text("{not json", encoding="utf-8")
        self.assertEqual(self.code(self.run_apply), "email_fill_settings_unreadable")
        self.assertEqual(self.shopify.calls, [])

    def test_the_example_settings_are_valid_and_off(self):
        value = json.loads((ROOT / "config" / "member_email_fill.example.json").read_text(encoding="utf-8"))
        self.assertEqual(ef.parse_settings(value), ef.Settings("off", (SHOP_DOMAIN,), {"namespace": "custom", "key": "birthday_month"}, 3))

    def test_a_record_of_another_shop_or_no_record_at_all_is_refused(self):
        self.signed_up()
        self.settings()
        self.run_apply()
        with sqlite3.connect(self.root / ef.RECORD_FILE) as conn:
            conn.execute("DROP TRIGGER meta_immutable")
            conn.execute("UPDATE meta SET shop_domain = 'other.example.com'")
        conn.close()
        self.assertEqual(self.code(self.run_apply), "email_fill_record_binding_mismatch")
        (self.root / ef.RECORD_FILE).write_bytes(b"not a database, long enough to be read as one" * 40)
        self.assertEqual(self.code(self.run_apply), "email_fill_record_unreadable")

    def test_the_contact_read_is_a_pinned_read_and_checks_its_shape(self):
        self.assertIn(bm.CONTACT_QUERY, bm.READ_QUERIES)
        self.assertNotIn("mutation", bm.CONTACT_QUERY)
        self.assertIsNone(self.shopify.contact(core.customer_gid(9), MONTH_FIELD))
        self.shopify.contacts[core.customer_gid(9)] = {"firstName": 1, "lastName": None, "defaultEmailAddress": [], "birthday": None}
        self.assertEqual(self.shopify.contact(core.customer_gid(9), MONTH_FIELD), ef.Contact(None, None, None, None))
        self.shopify.contacts[core.customer_gid(9)] = ["not a customer"]
        with self.assertRaises(direct.ShopifyDirectError):
            self.shopify.contact(core.customer_gid(9), MONTH_FIELD)
        self.shopify.contacts.clear()
        for value in (ef.Contact("Fake", "Member", email(1), None), ef.EmailRead(True, email_digest="x"), sync.MemberLink("gid", "no", "o", "c", "t")):
            self.assertRegex(repr(value), r"^[A-Za-z]+\(\)$")


class CommandTests(Base):
    """The two commands through the real command line."""

    def setUp(self):
        super().setUp()
        self.move_root = self.temp / "move"
        self.move_root.mkdir()
        config = {"schema": tm.CONFIG_SCHEMA, "autocount_book": "AED_TESTINGAPI"}
        with contextlib.closing(tm.MoveLedger(self.move_root)) as ledger:
            ledger.init_meta(config["autocount_book"])
        self.main("init")

    def main(self, *args, write: bool = True) -> tuple[int, dict]:
        path = self.temp / "config.json"
        path.write_text(json.dumps(core.raw_config(self.root, self.sync_root, benefits_write_enabled=write, type_move_state_root=str(self.move_root))),
                        encoding="utf-8")

        def factory(config, ledger):
            return bm.BenefitsEngine(config, ledger, shopify=self.shopify, ac2=self.book, writer_probe=lambda pid, created: self.probe_result)
        with core.private_root_allowed(self.temp / "elsewhere"), contextlib.redirect_stdout(self.printed):
            code = bm.main([args[0], "--config", str(path), *args[1:]], engine_factory=factory, clock=lambda: self.now)
        return code, self.emitted[-1]

    def ref(self, n: int = 1) -> tuple[str, ...]:
        conn = sqlite3.connect(self.root / bm.LEDGER_FILE)
        try:
            key = conn.execute("SELECT ref_key FROM meta").fetchone()[0]
        finally:
            conn.close()
        return ("--customer-ref", bm.keyed_ref(key, "c", core.customer_gid(n)), "--member-last3", core.sg(n)[-3:])

    def test_dry_run_counts_and_writes_nothing(self):
        numbers = [self.signed_up(1), self.signed_up(2, last="Someone Else"), self.signed_up(3, ac2_email="staff@example.com")]
        self.signed_up(4, origin="created_in_ac2", code="created_from_shopify")
        self.settings("attended")
        before = {no: dict(self.book.members[no]) for no in numbers}
        code, out = self.main("email-fill")
        self.assertEqual((code, out["command"]), (0, "email_fill_dry_run"))
        self.assertEqual(out["counts"], {"would_fill_email": 1, "email_name_differs": 1, "email_already_there": 1, "email_link_not_covered": 1})
        self.assertEqual([entry["code"] for entry in out["refs"]], ["would_fill_email"])
        self.assertEqual(out["refs"][0]["ref"], self.ref()[1])  # the ref the next command takes
        self.assertEqual({no: self.book.members[no] for no in numbers}, before)
        self.assertFalse((self.root / ef.RECORD_FILE).exists())

    def test_attended_writes_only_the_one_named_pair(self):
        no, other = self.signed_up(1), self.signed_up(2)
        self.settings("attended")
        self.assertEqual(self.main("email-fill", "--apply"), (2, {"status": "refused", "code": "email_fill_mode_not_allowed"}))
        self.main("apply")
        self.assertIsNone(self.email_of(no))
        code, out = self.main("email-fill", "--apply", *self.ref())
        self.assertEqual((code, out["counts"], self.email_of(no), self.email_of(other)), (0, {"email_filled": 1}, email(1), None))
        self.assertEqual(self.main("email-undo", "--apply", *self.ref())[1]["counts"], {"email_taken_back": 1})
        self.assertIsNone(self.email_of(no))
        self.assertEqual(self.main("email-fill", "--apply", *self.ref())[1]["counts"], {"email_taken_back_before": 1})

    def test_attended_fill_for_the_right_person_before_the_wrong_email_is_taken_back(self):
        no = self.signed_up()
        self.settings("attended")
        self.main("email-fill", "--apply", *self.ref())
        self.assertEqual(self.email_of(no), email(1))
        self.undo_link(1)
        right = (*self.ref(self.right_person(1))[:3], no[-3:])
        early = [self.main("email-fill", *args, *right)[1]["counts"] for args in ((), ("--apply",))]  # the dry run says the same
        self.assertEqual(self.email_of(no), email(1))
        self.assertEqual(self.main("email-undo", "--apply", *self.ref())[1]["counts"], {"email_taken_back": 1})
        self.main("email-fill", "--apply", *right)
        self.assertEqual(self.email_of(no), email(11))
        self.assertEqual(early, [{"email_waits_for_take_back": 1}] * 2)

    def test_undo_all_works_while_off_and_a_dry_run_says_what_it_would_do(self):
        numbers = [self.signed_up(n) for n in (1, 2, 3)]
        self.settings()
        self.main("apply")
        self.staff_types(numbers[2], STAFF)
        self.settings("off")
        self.assertEqual(self.main("email-undo", "--all")[1]["counts"], {"would_take_back_email": 2, "email_changed_by_staff": 1})
        self.assertEqual([self.email_of(no) for no in numbers], [email(1), email(2), STAFF])
        self.assertEqual(self.main("email-undo", "--all", "--apply")[1]["counts"], {"email_taken_back": 2, "email_changed_by_staff": 1})
        self.assertEqual([self.email_of(no) for no in numbers], [None, None, STAFF])

    def test_refusals(self):
        self.signed_up()
        ref = self.ref()
        cases = [
            (("email-fill",), None, "email_fill_settings_missing"),
            (("email-fill", "--apply", *ref), "off", "email_fill_mode_not_allowed"),
            (("email-fill", *ref[:2]), "on", "email_fill_arguments_invalid"),
            (("email-fill", "--customer-ref", "c-1", *ref[2:]), "on", "email_fill_arguments_invalid"),
            (("email-fill", *ref[:2], "--member-last3", "zzz"), "on", "email_fill_pair_not_linked"),
            (("email-fill", "--max", "0"), "on", "email_fill_max_invalid"),
            (("email-undo", *ref), "on", "email_undo_not_ours"),
            (("email-undo",), "on", "email_fill_arguments_invalid"),
            (("email-undo", "--all", *ref), "on", "email_fill_arguments_invalid"),
        ]
        for args, mode, code in cases:
            with self.subTest(args=args[:1], code=code):
                if mode is not None:
                    self.settings(mode)
                self.assertEqual(self.main(*args), (2, {"status": "refused", "code": code}))
        for command in ("email-fill", "email-undo"):
            self.assertEqual(self.main(command, "--apply", *ref, write=False)[1]["code"], "benefits_write_disabled")
        self.assertEqual(self.book.email_saves, [])

    def test_the_commands_hold_the_shared_write_lock(self):
        self.signed_up()
        self.settings()
        with contextlib.closing(tm.MoveLedger(self.move_root)):
            for args in (("email-fill", "--apply", *self.ref()), ("email-undo", "--apply", "--all")):
                self.assertEqual(self.main(*args)[1]["code"], "type_move_running")
        self.assertEqual(self.book.email_saves, [])

    def test_a_command_stops_at_the_stop_file(self):
        no = self.signed_up()
        self.settings()
        (self.root / bm.STOP_FILE).touch()
        self.assertEqual(self.main("email-fill", "--apply", *self.ref())[1]["stopped"], "stop_file_present")
        self.assertIsNone(self.email_of(no))

    def test_status_check_config_and_digest_show_the_step(self):
        self.assertEqual(self.main("check-config")[1]["email_fill"], {"mode": "off", "shop_email_domains": 0, "max_saves_per_run": 3})
        self.assertNotIn("email_fill", self.main("digest")[1])
        self.signed_up()
        self.settings()
        self.book.email_mode = "changes_name"
        self.assertEqual(self.main("apply")[0], 3)
        (self.root / bm.STOP_UPGRADES_FILE).touch()
        status = self.main("status")[1]
        self.assertEqual(status["email_fill"], {"mode": "on", "pairs": {"open": 1}, "link_gone": 0, "uncertain_writes": 0, "held_writes": 1})
        self.assertEqual((status["stop_file_present"], status["stop_upgrades_file_present"]), (False, True))
        digest = self.main("digest")[1]
        self.assertEqual((digest["open"]["held_writes"], digest["open"]["uncertain_writes"]), (1, 0))  # the daily check reads these
        self.assertEqual(digest["alerts"], {"email_write_held": 1})
        self.later()
        code, out = self.main("release-held", *self.ref(), "--finding", "as_intended", "--apply")
        self.assertEqual((code, out["pair_now"], out["held_writes_left"]), (0, "filled", 0))


class WiringTests(Base):
    def test_the_real_engine_reads_members_through_the_syncs_own_lookup_on_the_same_book(self):
        self.engine()
        env = {"XB_SHOPIFY_BENEFITS_CLIENT_ID": "fake_client_id_value_0001", "XB_SHOPIFY_BENEFITS_CLIENT_SECRET": "fake_client_secret_value_0001"}
        engine = bm.build_real_engine(self.cfg(), self.ledger, environ=env)
        self.assertIsInstance(engine.ac2.lookups, sync.SyncBridgeClient)
        self.assertEqual(engine.ac2.lookups.autocount_book, engine.ac2.autocount_book)
        self.assertEqual(engine.ac2.lookups.claims, engine.ac2.claims)
        with self.assertRaises(dl.DirectLocalError):
            bm.BenefitsBridgeClient([], autocount_book=None, claims=self.root).lookup(None, [core.sg(1)])


class SourceTests(unittest.TestCase):
    def test_sources_stay_ascii_and_the_step_has_no_mutation_or_sql_write_to_autocount(self):
        path = ROOT / "directlocal" / "xb_member_email_fill.py"
        for file in (path, Path(__file__)):
            file.read_bytes().decode("ascii")
        self.assertNotIn("mutation", path.read_text(encoding="utf-8"))

    def test_the_record_and_payload_keep_no_plain_email(self):
        self.assertNotRegex(ef.RECORD_SCHEMA, r"\bemail\b(?!_)")
        salt, value = "ab" * 16, email(1)
        good = {"kind": "fill", "member_no": core.sg(1), "email": value, "email_digest": ef.email_fingerprint(salt, value),
                "expected_last_modified_local": LM, "salt": salt}
        ef.check_save_payload(good)
        ef.check_save_payload({**good, "kind": "take_back", "email": None})
        for change in ({"kind": "clear"}, {"email": None}, {"email": email(2)}, {"email": f" {value}"}, {"kind": "take_back"}, {"salt": "x"},
                       {"expected_last_modified_local": None}, {"member_no": "+1"}, {"extra": 1}, {"email": "x" * 200 + "@example.com"}):
            with self.subTest(change=list(change)), self.assertRaises(dl.DirectLocalError):
                ef.check_save_payload({**good, **change})


if __name__ == "__main__":
    unittest.main()
