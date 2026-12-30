"""#268 row 83 (owner INT-AUT268-042, 24 Dec 2026): the one matching rule in the sync and in ``link-pair``.

Made-up people only. Every world here has ``match_rule_enabled`` on unless a test says otherwise; the rule's
own table is tested in ``test_member_match``.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT))

import xb_directlocal as dl  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_sync_alert as sync_alert  # noqa: E402
from tests import test_member_sync as base  # noqa: E402
from tests.test_member_sync import T0, em, gid, local, plus, sg  # noqa: E402

RULE = "match_rule_same_person"
WAITING = ("PENDING", "match_question_waiting")
NO_MEMBER = "sign_up_without_member"
WORD, SECOND_WORD = "INT-AUT268-901", "INT-AUT268-902"
MIN = timedelta(minutes=1)


class MatchRuleTestCase(base.OlderMemberTestCase):
    """The base sign-up and member are the same person: name "Alpha Tester", number ``sg(n)``, email ``em(n)``."""

    def setUp(self):
        super().setUp()
        self.ac2 = base.Bf2Ac2()  # with the read of the whole member list
        self.now = T0 - timedelta(hours=1)
        super().run_sync("ac2_to_shopify", match_rule_enabled=False)  # the ChangeLog watermark
        self.now = T0 + timedelta(minutes=30)
        with self.ledger.tx() as conn:  # the first look at everybody was made by hand (its own tests undo this)
            self.ledger.set_watermark(conn, sync.LOOK_FIRST_MARK, dl.ts(T0 - timedelta(days=30)))
            self.ledger.set_watermark(conn, sync.LOOK_DONE_MARK, dl.ts(T0 - timedelta(hours=4)))  # and this morning's by the run at 06:00

    def settings(self, **overrides) -> dict:
        return {"older_member_link_enabled": False, "match_rule_enabled": True, "member_core_state_root": str(self.core),
                "max_shopify_customers_per_run": 100, **overrides}

    def till(self, member_no: str, name: str | None = "ALPHA TESTER", phone: str | None = None, **fields) -> None:
        """A member keyed at the till now: the next run reads it as new."""

        self.member(member_no, name, phone, at=self.now, log=True, **fields)

    def look_member(self, member_no: str) -> sync.Ac2Member:
        return next(m for m in self.ac2.members if m.member_no == member_no)

    def change(self, n: int, **fields) -> None:
        self.shopify.add(replace(self.shopify.customers[gid(n)], **fields))

    def stranger(self) -> None:
        """A shop member who fits nobody: AutoCount never answers with an empty list."""

        self.member("M000900", "ZULU NOBODY")

    def later(self, wait=2 * 60 * MIN, direction="both", **settings) -> dict:
        self.now += wait
        return self.run_sync(direction, **settings)

    def next_day(self, **settings) -> dict:
        self.now = max(self.now, T0) + timedelta(days=1)
        return self.run_sync("both", **settings)

    def link_code(self, n: int) -> str | None:
        row = self.ledger.reader_link_for(gid=gid(n))
        return None if row is None else row["code"]

    def in_use(self) -> dict[str, str]:
        return {row["customer_gid"]: row["member_no"] for row in self.ledger.reader_links_with_source()}

    def open(self) -> set[tuple[str, str, str]]:
        return {(row["customer_gid"], row["member_no"], row["code"]) for n in range(1, 40) for row in self.ledger.open_cases(gid=gid(n))}

    def question_ref(self, n: int, member_no: str) -> str:
        return self.ledger.ref("c", f"match:{gid(n)}:{sync.member_no_key(member_no)}")

    def not_same(self, n: int, member_no: str) -> None:
        self.assertTrue(self.ledger.dismiss_missed_match(self.question_ref(n, member_no), apply=True)["dismissed"])

    def link_pair(self, n: int, member_no: str, *, apply=False, word=None, reason=None, customer_ref=None, **settings) -> dict:
        refs = {**self.refs(n, member_no), **({"customer_ref": customer_ref} if customer_ref else {})}
        return sync.link_pair(self.ledger, base.make_config(**self.settings(**settings)), shopify=self.shopify, ac2=self.ac2, claims=self.claims(),
                              **refs, apply=apply, owner_word=word, reason=reason)

    def undo_pair(self, n: int, member_no: str) -> None:
        self.assertEqual(sync.undo_link_pair(self.ledger, claims=self.claims(), **self.refs(n, member_no), apply=True)["result"], "undone")

    def ac2_pending(self, member_no: str) -> tuple | None:
        row = self.ledger.conn.execute("SELECT state, code FROM ac2_pending WHERE member_no_key = ?", (sync.member_no_key(member_no),)).fetchone()
        return None if row is None else tuple(row)

    def no_member_cases(self) -> list[tuple[str, str, str]]:
        """The open "has no member" cases of the list the alert wrapper emails: (ref, masked customer, masked member)."""

        report = sync.missed_matches_report(self.temp, base.make_config(**self.settings()))
        self.assert_no_pii(report)
        return [(case["case_ref"], case["customer_masked"], case["member_no_masked"]) for case in report["open"] if case["code"] == NO_MEMBER]

    def no_member(self, n: int, member_no: str) -> tuple[str, str, str]:
        return self.ledger.ref("c", f"no_member:{gid(n)}"), sync.customer_masked(gid(n)), sync.member_no_masked(member_no)

    @staticmethod
    def unkept():
        """The question file cannot be written."""

        return base.mock.patch.object(sync.SyncLedger, "record_missed_match", side_effect=dl.DirectLocalError("missed_matches_unreadable"))

    def assert_nothing_made(self) -> None:
        self.assertEqual((self.ac2.creates, self.shopify.created), ([], []))


class SignUpByRuleTests(MatchRuleTestCase):
    """One sign-up, one member that is in AutoCount already."""

    def test_the_same_person_links_by_itself_however_old_the_member_is(self):
        cases = [("mobile and email", {}, {"email_address": em(1)}),
                 ("mobile, no email in the shop", {}, {}),
                 ("mobile in the box, not in the number", {}, {"member_no": "M000777", "phone": plus(sg(1))}),
                 ("email, no mobile online", {"phone": None}, {"email_address": em(1)}),
                 ("email, one digit missing in the shop", {}, {"member_no": local(1)[:-1], "email_address": em(1)}),
                 ("email and mobile, another name", {"first_name": "Bravo", "last_name": "Other"}, {"email_address": em(1)}),
                 ("email alone online", {"phone": None, "first_name": None, "last_name": None}, {"email_address": em(1)})]
        for label, online, shop in cases:
            for at in ("old", T0 + 10 * MIN):
                with self.subTest(label, at=at):
                    self.tearDown()
                    self.setUp()
                    shop = {**shop}
                    number = shop.pop("member_no", sg(1))
                    self.member(number, at=at, **shop)
                    self.sign_up(1)
                    self.change(1, **online)
                    result = self.run_sync("shopify_to_ac2")
                    self.assertEqual((self.links(), self.link_code(1), self.pending(1)), ({gid(1): number}, RULE, ("DONE", RULE)))
                    self.assertEqual((result["alerts"], self.open()), ([], set()))
                    self.assert_nothing_made()
                    self.assert_no_pii(result)

    def test_a_doubt_is_one_question_and_never_a_link_or_a_second_member(self):
        other = {"first_name": "Bravo", "last_name": "Other"}
        cases = [("same mobile, another name, inside the old one-day window", other, {}, "match_same_mobile_other_name"),
                 ("same mobile, part of the name", {"last_name": "Other"}, {}, "match_same_mobile_other_name"),
                 ("same mobile, another email", {}, {"email_address": "other@example.com"}, "match_same_mobile_other_email"),
                 ("same mobile, another birthday month", {}, {"dob": "1990-06-17"}, "match_other_birthday"),
                 ("same email, part of the name", {"phone": None, "last_name": "Other"}, {"email_address": em(1)}, "match_name_unsure"),
                 ("same email, another mobile", {"phone": plus(sg(30))}, {"email_address": em(1)}, "match_other_mobile"),
                 ("not active in the shop", {}, {"is_active": "F"}, "match_record_not_active")]
        for label, online, shop, code in cases:
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.member(sg(1), at=T0 + 10 * MIN, **shop)
                self.sign_up(1)
                self.change(1, **online)
                result = self.run_sync("shopify_to_ac2")
                self.assertEqual((self.links(), self.pending(1), self.open()), ({}, WAITING, {(gid(1), sg(1), code)}))
                self.assertEqual(result["alerts"], [])  # the question list tells the owner; a run alert would tell it twice
                self.next_day()
                self.next_day()
                self.assertEqual((self.links(), self.pending(1), self.open()), ({}, WAITING, {(gid(1), sg(1), code)}))
                self.assert_nothing_made()
                self.assert_no_pii(result)

    def test_two_members_that_fit_are_both_asked_and_one_answer_leaves_the_other_open(self):
        self.member(sg(1))
        self.member("M000777", phone=plus(sg(1)))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        both = {(gid(1), number, "match_second_candidate") for number in (sg(1), "M000777")}
        self.assertEqual((self.links(), self.open()), ({}, both))
        self.not_same(1, "M000777")
        self.assertEqual(self.open(), {(gid(1), sg(1), "match_second_candidate")})
        self.assertEqual(self.link_pair(1, sg(1), apply=True)["result"], "linked")
        self.assertEqual((self.links(), self.open()), ({gid(1): sg(1)}, set()))

    def test_one_not_same_of_two_leaves_a_match_that_is_sure_and_it_links(self):
        self.member(sg(1))
        self.member("M000777", phone=plus(sg(1)))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.not_same(1, "M000777")
        self.later(15 * MIN)
        self.assertEqual((self.links(), self.link_code(1)), ({gid(1): sg(1)}, RULE))

    def test_after_not_same_a_member_is_made_only_when_the_mobile_is_free(self):
        other = {"first_name": "Bravo", "last_name": "Other"}
        cases = [("the mobile is on the other member", {}, other, ("SKIPPED", "sign_up_mobile_on_other_member"), 0),
                 ("the mobile is in the other member's mobile box", {"member_no": "M000777", "phone": plus(sg(1))}, other,
                  ("SKIPPED", "sign_up_mobile_on_other_member"), 0),
                 ("only the email was the same", {"email_address": em(1), "member_no": "M000777"}, {"last_name": "Other"}, ("DONE", "new_member_phone"), 1)]
        for label, shop, online, wanted, creates in cases:
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                shop = {**shop}
                number = shop.pop("member_no", sg(1))
                self.member(number, **shop)
                self.sign_up(1)
                self.change(1, **online)
                self.run_sync("shopify_to_ac2")
                self.assertEqual(self.pending(1), WAITING)
                self.not_same(1, number)
                result = self.next_day()
                self.assertEqual((self.pending(1), len(self.ac2.creates)), (wanted, creates))
                self.assertEqual(result["alerts"], ["created_after_wait"] if creates else [])
                self.assertEqual(self.no_member_cases(), [] if creates else [self.no_member(1, number)])
                self.assertEqual((self.next_day()["alerts"], len(self.no_member_cases())), ([], 0 if creates else 1))  # one line, kept
                self.assertNotIn(number, self.in_use().values())

    def test_nobody_fits_a_sign_up_waits_for_the_morning_and_gets_its_member(self):
        self.member(sg(2), "BRAVO OTHER", email_address=em(2))
        self.sign_up(1)
        self.assertEqual(self.run_sync("shopify_to_ac2")["alerts"], [])
        self.assertEqual((self.ac2.creates, self.pending(1)[0]), ([], "PENDING"))
        self.next_day()
        self.assertEqual((self.links(), self.link_code(1)), ({gid(1): sg(1)}, "new_member_phone"))

    def test_a_member_with_its_own_customer_stays_with_it_and_the_sign_up_is_kept_as_without_member(self):
        self.member(sg(1))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(5), sg(1), "matched", "test_link")
        self.sign_up(1)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.pending(1), result["alerts"]),
                         (("SKIPPED", "member_linked_to_other_customer"), []))
        self.assertEqual((self.links(), self.open(), self.next_day()["alerts"]), ({gid(5): sg(1)}, set(), []))
        self.assertEqual(self.no_member_cases(), [self.no_member(1, sg(1))])
        self.assert_nothing_made()

    def test_a_waiting_sign_up_is_read_once_an_hour_until_it_is_answered(self):
        self.member(sg(1), "BRAVO OTHER")
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        reads = self.ac2.lookups
        for _ in range(3):
            self.later(15 * MIN, "shopify_to_ac2")
        self.assertEqual(self.ac2.lookups, reads)
        self.later(20 * MIN, "shopify_to_ac2")
        self.assertGreater(self.ac2.lookups, reads)
        reads = self.ac2.lookups
        self.not_same(1, sg(1))
        self.later(5 * MIN, "shopify_to_ac2")
        self.assertGreater(self.ac2.lookups, reads)
        self.assertEqual(self.pending(1), ("SKIPPED", "sign_up_mobile_on_other_member"))

    def test_a_member_corrected_in_autocount_links_at_the_next_look(self):
        self.member(sg(1), "BRAVO OTHER")
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.ac2.members[0] = replace(self.ac2.members[0], name="ALPHA TESTER")
        self.later()
        self.assertEqual((self.links(), self.open()), ({gid(1): sg(1)}, set()))

    def test_nothing_is_decided_while_a_link_could_not_be_undone_or_checked(self):
        for label, spoil, why in (("the undo mark is missing", None, "undo_not_ready"),
                                  ("the member core cannot be read", lambda: (self.core / sync.MEMBER_CORE_LEDGER_FILE).unlink(), "member_core_unreadable")):
            with self.subTest(label):
                self.tearDown()
                self.UNDO_READY = spoil is not None
                self.setUp()
                self.addCleanup(setattr, self, "UNDO_READY", True)
                if spoil is not None:
                    spoil()
                self.member(sg(1))
                self.till(sg(2))
                self.sign_up(1)
                self.sign_up(3)
                result = self.next_day()
                self.assertEqual((self.links(), self.pending(1), self.pending(3)), ({}, *[("PENDING", "match_rule_not_ready")] * 2))
                self.assertEqual(self.ac2_pending(sg(2))[0], "PENDING")
                self.assertIn("match_rule_not_ready", result["alerts"])
                self.assertGreaterEqual(result["counts"][f"match_rule_not_ready_{why}"], 1)
                self.assert_nothing_made()

    def test_an_undo_file_of_an_older_commit_decides_nothing(self):
        self.tearDown()
        self.UNDO_READY = False
        self.setUp()
        old = sync.LINK_UNDOS_SCHEMA.replace("length(link_code) BETWEEN 1 AND 80", "link_code = 'owner_link_after_skip'")
        self.assertNotEqual(old, sync.LINK_UNDOS_SCHEMA)
        with base.mock.patch.object(sync, "LINK_UNDOS_SCHEMA", old):
            self.ledger.mark_undo_readers_ready()
        self.member(sg(1))
        self.sign_up(1)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.pending(1)), ({}, ("PENDING", "match_rule_not_ready")))
        self.assertEqual(result["counts"]["match_rule_not_ready_undo_file_old"], 1)

    def test_an_open_question_holds_the_sign_up_also_when_the_member_no_longer_fits(self):
        self.member("M000777", "BRAVO OTHER", phone=plus(sg(1)))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.ac2.members[0] = replace(self.ac2.members[0], mobile_phone=plus(sg(30)))
        self.next_day()
        self.assertEqual((self.pending(1), self.ac2.creates), (WAITING, []))
        self.not_same(1, "M000777")
        self.next_day()
        self.assertEqual(self.in_use(), {gid(1): sg(1)})

    def test_a_pair_with_an_open_case_of_the_older_kind_is_not_asked_a_second_time(self):
        self.member(sg(1), "BRAVO OTHER")
        self.sign_up(1)
        self.run_sync("shopify_to_ac2", match_rule_enabled=False)
        older = {(gid(1), sg(1), "memberno_exists_outside_window")}
        self.assertEqual(self.open(), older)
        self.ac2.members.clear()
        self.till(sg(1), "BRAVO OTHER")  # the change log shows the member as new
        self.later(15 * MIN)
        self.assertEqual((self.ac2_pending(sg(1)), self.open()), (("SKIPPED", "match_same_mobile_other_name"), older))
        self.assertEqual(self.link_pair(1, sg(1), apply=True)["result"], "linked")  # the older email's LINK still works

    def test_after_not_same_the_near_number_check_does_not_ask_about_that_member_again(self):
        near = {"near_number_check_enabled": True}
        self.sign_up(12)
        self.till(sg(21), email_address=em(12))  # the last two digits swapped, the same email
        self.member("M000777", email_address=em(12))
        self.later(15 * MIN, **near)
        self.assertEqual({row[1:] for row in self.open()}, {(number, "match_second_candidate") for number in (sg(21), "M000777")})
        for number in (sg(21), "M000777"):
            self.not_same(12, number)
        self.next_day(**near)
        self.assertEqual((self.in_use(), self.open()), ({gid(12): sg(12)}, set()))

    def test_a_record_we_made_is_asked_as_such_also_after_its_link_was_undone_or_its_account_deleted(self):
        def undone():
            self.stranger()
            self.sign_up(1)
            self.next_day()
            self.undo_pair(1, sg(1))
            self.change(1, phone=None, email="moved@example.com")

        def deleted():
            self.ledger.mark_readers_ready()
            self.member(sg(1))
            with self.ledger.tx() as conn:
                conn.execute("INSERT INTO lv.link_voids(void_id, customer_gid, member_no, member_no_key, link_origin, link_code, link_source, "
                             "customer_read, created_at) VALUES ('v-1', ?, ?, ?, 'created_in_shopify', 'bf2_created', 'links', 'not_found', ?)",
                             (gid(39), sg(1), sync.member_no_key(sg(1)), dl.ts(T0)))

        for label, made in (("undone", undone), ("deleted", deleted)):
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                made()
                self.sign_up(2)
                self.change(2, phone=plus(sg(1)))
                self.later()
                self.assertEqual((self.in_use(), self.open()), ({}, {(gid(2), sg(1), "match_record_ours")}))

    def test_a_member_claimed_for_someone_else_in_the_member_core_is_no_question(self):
        self.tearDown()
        self.CLAIMS = ((gid(5), sg(1)),)
        self.setUp()
        self.member(sg(1), "BRAVO OTHER")
        self.sign_up(1)
        self.assertEqual(self.run_sync("shopify_to_ac2")["alerts"], [])
        self.assertEqual((self.links(), self.open(), self.no_member_cases()), ({}, set(), [self.no_member(1, sg(1))]))

    def test_a_record_the_till_status_tool_made_for_this_customer_links_whatever_the_name(self):
        for side in ("sign-up", "member"):
            with self.subTest(side):
                self.tearDown()
                self.setUp()
                made = base.mock.patch.object(sync.SyncEngine, "_made_by_xt", lambda _engine, customer, number: (customer, number) == (gid(1), sg(1)))
                with made:
                    if side == "sign-up":
                        self.member(sg(1), "TRAVELLER")
                        self.sign_up(1)
                    else:
                        self.sign_up(1)
                        self.run_sync("shopify_to_ac2")
                        self.till(sg(1), "TRAVELLER", member_type="GUEST")
                    self.later(15 * MIN)
                self.assertEqual((self.in_use(), self.link_code(1), self.open()), ({gid(1): sg(1)}, "xt_created_record", set()))

    def test_a_member_an_unfinished_write_holds_is_decided_once_the_write_is_settled(self):
        self.member(sg(1))
        self.sign_up(1)
        self.open_write(customer_gid=gid(9), member_no=sg(1), direction="shopify_to_ac2")
        self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.pending(1)), ({}, ("PENDING", "member_no_held_by_open_write")))
        with self.ledger.tx() as conn:
            conn.execute("UPDATE writes SET state = 'RESOLVED' WHERE write_id = 'w-open'")
        self.later(15 * MIN, "shopify_to_ac2")
        self.assertEqual(self.links(), {gid(1): sg(1)})

    def test_an_open_write_for_the_customer_stops_the_link(self):
        self.member(sg(1))
        self.sign_up(1)
        self.open_write(customer_gid=gid(1), member_no="M000500", direction="shopify_to_ac2")
        self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.pending(1)), ({}, ("SKIPPED", "customer_held_by_open_write")))

    def test_an_almost_the_same_number_stops_holding_the_sign_up_once_its_member_is_gone(self):
        self.sign_up(12)
        self.till(sg(21))  # the last two digits swapped
        near = {"near_number_check_enabled": True}
        self.later(15 * MIN, **near)
        self.assertEqual(self.pending(12), ("PENDING", "near_number_waiting"))
        self.ac2.members[-1] = replace(self.look_member(sg(21)), is_active="F")
        self.next_day(**near)
        self.assertEqual(self.in_use(), {gid(12): sg(12)})

    def test_two_records_whose_numbers_differ_only_in_capitals_are_told_and_nothing_is_decided(self):
        self.member("Vip01", phone=plus(sg(1)))
        self.member("VIP01", phone=plus(sg(1)), name="BRAVO OTHER")
        self.sign_up(1)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.pending(1)), ({}, ("PENDING", "match_member_number_on_two_records")))
        self.assertEqual(result["alerts"], ["match_member_number_on_two_records"])


    def test_the_other_online_customers_who_fit_the_same_member_are_read_too(self):
        self.member(sg(1), email_address=em(2))
        self.shopify.add(replace(base.customer(2, phone=None, email=em(2), tags=()), created_at=T0))  # an account that never signed up
        self.sign_up(1, email=None)
        self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.open()), ({}, {(gid(1), sg(1), "match_second_candidate")}))

    def test_a_pair_staff_unlinked_in_the_member_core_never_links_by_itself(self):
        self.tearDown()
        self.VOIDED = ((gid(1), sg(1)),)
        self.setUp()
        self.member(sg(1), email_address=em(1))
        self.sign_up(1)
        self.run_sync("both")
        self.next_day()
        self.assertEqual((self.in_use(), self.open()), ({}, set()))
        self.assert_nothing_made()

    def test_a_question_that_cannot_be_kept_is_told_and_asked_again(self):
        self.member(sg(1), "BRAVO OTHER")
        self.sign_up(1)
        with self.unkept():
            result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.pending(1), result["alerts"], self.open()), (WAITING, ["missed_match_unrecorded"], set()))
        self.later(15 * MIN, "shopify_to_ac2")
        self.assertEqual(self.open(), {(gid(1), sg(1), "match_same_mobile_other_name")})


class NoMemberTests(MatchRuleTestCase):
    """A sign-up that got no member, because its mobile is on somebody else's: kept, one line per person, until it is settled."""

    def refused(self, *people: int) -> None:
        for n in people:
            self.member(sg(n), "BRAVO OTHER")
            self.sign_up(n)
        self.run_sync("shopify_to_ac2")
        for n in people:
            self.not_same(n, sg(n))
        self.later(15 * MIN)

    def test_the_line_names_the_member_that_holds_the_number_not_another_that_was_asked_about(self):
        self.member("M000777", "ALPHA OTHER", email_address=em(1))
        self.member(local(1) + " W")  # the number with something typed after it: never "the same" mobile
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        for number in ("M000777", local(1) + " W"):
            self.not_same(1, number)
        for _ in range(2):
            self.next_day()
        self.assertEqual((self.pending(1), self.no_member_cases()), (("SKIPPED", "sign_up_mobile_on_other_member"), [self.no_member(1, local(1) + " W")]))
        self.assert_nothing_made()

    def test_two_people_on_one_day_are_two_lines_and_both_stay_on_the_list(self):
        self.refused(1, 2)
        both = {self.no_member(n, sg(n)) for n in (1, 2)}
        self.assertEqual(set(self.no_member_cases()), both)
        for _ in range(8):
            self.assertEqual(self.next_day()["alerts"], [])
        self.assertEqual(set(self.no_member_cases()), both)

    def test_the_persons_own_member_links_and_closes_the_line(self):
        self.member("M000777", "BRAVO OTHER", phone=plus(sg(1)))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.not_same(1, "M000777")
        self.later(15 * MIN)
        self.assertEqual(self.no_member_cases(), [self.no_member(1, "M000777")])
        self.ac2.members[0] = replace(self.ac2.members[0], mobile_phone=None)  # staff take the number off the wrong member
        self.till(sg(1), email_address=em(1))
        self.later(15 * MIN)
        self.assertEqual((self.in_use(), self.no_member_cases()), ({gid(1): sg(1)}, []))

    def test_not_same_stays_with_the_number_so_the_line_stays_until_the_owners_new_word(self):
        self.refused(1, 2)
        self.ac2.members[0] = replace(self.ac2.members[0], member_no="M000500", mobile_phone=None)
        self.till(sg(1), email_address=em(1))  # the right person now, under the number the owner said NOT SAME about
        self.later(15 * MIN)
        self.assertEqual((self.in_use(), len(self.no_member_cases())), ({}, 2))
        self.assertEqual(self.link_pair(1, sg(1), word=WORD, apply=True)["result"], "linked")
        self.assertEqual((self.in_use(), self.no_member_cases()), ({gid(1): sg(1)}, [self.no_member(2, sg(2))]))

    def test_done_closes_one_line_for_good_and_answers_no_pair(self):
        self.refused(1, 2)
        ref = self.no_member(1, sg(1))[0]
        answers = self.ledger.answered_pairs()
        self.assertEqual(self.ledger.dismiss_missed_match(ref, apply=False)["mode"], "dry_run")
        self.assertEqual(len(self.no_member_cases()), 2)
        self.assertTrue(self.ledger.dismiss_missed_match(ref, apply=True)["dismissed"])
        self.assertEqual((self.no_member_cases(), self.ledger.answered_pairs()), ([self.no_member(2, sg(2))], answers))
        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(ref, apply=True)), "missed_match_already_dismissed")
        self.next_day()
        self.assertEqual(self.no_member_cases(), [self.no_member(2, sg(2))])

    def test_its_ref_is_no_ref_for_link_pair(self):
        self.refused(1)
        self.assertEqual(self.code(lambda: self.link_pair(1, sg(1), customer_ref=self.no_member(1, sg(1))[0], word=WORD)), "link_pair_customer_unknown")

    def test_a_line_that_cannot_be_kept_leaves_the_sign_up_waiting_and_is_tried_again(self):
        self.member(sg(1), "BRAVO OTHER")
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.not_same(1, sg(1))
        with self.unkept():
            result = self.later(15 * MIN, "shopify_to_ac2")
        self.assertEqual((self.pending(1), result["alerts"], self.no_member_cases()), (("PENDING", "missed_match_unrecorded"), ["missed_match_unrecorded"], []))
        self.later(15 * MIN, "shopify_to_ac2")
        self.assertEqual((self.pending(1), self.no_member_cases()), (("SKIPPED", "sign_up_mobile_on_other_member"), [self.no_member(1, sg(1))]))

    def test_a_run_that_stopped_after_the_line_was_kept_does_not_leave_the_sign_up_waiting(self):
        self.refused(1)
        with self.ledger.tx() as conn:
            conn.execute("UPDATE shopify_pending SET state = 'PENDING', code = 'match_question_waiting' WHERE customer_gid = ?", (gid(1),))
        self.later()
        self.assertEqual((self.pending(1), len(self.no_member_cases())), (("SKIPPED", "sign_up_mobile_on_other_member"), 1))

    def test_a_number_whose_linked_member_is_gone_from_autocount_is_kept_too(self):
        self.stranger()
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(5), sg(1), "matched", "test_link")
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        result = self.next_day()
        self.assertEqual((self.pending(1), result["alerts"]), (("SKIPPED", "member_linked_to_other_customer"), []))
        self.assertEqual(self.no_member_cases(), [self.no_member(1, sg(1))])
        self.assert_nothing_made()

    def test_the_lines_are_never_changed_or_deleted(self):
        self.refused(1)
        self.ledger.dismiss_missed_match(self.no_member(1, sg(1))[0], apply=True)
        with closing(sqlite3.connect(self.temp / sync.MISSED_MATCHES_FILE)) as conn:
            for statement in ("UPDATE no_member_cases SET member_no = 'x'", "DELETE FROM no_member_cases",
                              "UPDATE no_member_closures SET closed_at = 'x'", "DELETE FROM no_member_closures"):
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute(statement)


class TillToolRecordTests(MatchRuleTestCase, base.XtLedgerTestCase):
    """A record the XT till status tool made for this very customer, read from that tool's own ledger, where one
    side has a history: never linked by itself, and never a stopped run."""

    def settings(self, **overrides) -> dict:
        return super().settings(**{"xt_state_root": str(self.xt_root), **overrides})

    def linked_and_undone(self, customer: int, number: str) -> None:
        self.member(number, phone=plus(sg(customer)))
        self.sign_up(customer)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.in_use(), {gid(customer): number})
        self.undo_pair(customer, number)
        self.ac2.members.clear()  # the wrong record is gone; only the undone link is left

    def test_the_customer_had_a_link_that_was_undone(self):
        self.linked_and_undone(1, "M000555")
        self.till(sg(1), "TRAVELLER", member_type="GUEST")
        self.xt_period(1)
        self.sign_up(2)
        self.assertEqual(self.later()["alerts"], [])
        self.assertEqual((self.in_use(), {row[:2] for row in self.open()}), ({}, {(gid(1), sg(1))}))
        self.next_day()
        self.assertEqual(self.in_use(), {gid(2): sg(2)})  # the others go on
        self.assertEqual(self.link_pair(1, sg(1), apply=True)["result"], "linked")

    def test_the_record_had_a_link_that_was_undone(self):
        self.member(sg(1))
        self.xt_period(1)
        self.shopify.add(replace(base.customer(2, tags=()), phone=plus(sg(1)), created_at=T0))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(2), sg(1), "matched", "test_link")
        self.undo_pair(2, sg(1))
        self.change(2, phone=None, email="moved@example.com")
        self.sign_up(1)
        self.assertEqual(self.later()["alerts"], [])
        self.assertEqual((self.in_use(), self.open()), ({}, {(gid(1), sg(1), "match_second_candidate")}))

    def test_the_customer_has_a_link(self):
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(1), "M000555", "matched", "test_link")
        self.sign_up(1)
        self.till(sg(1), "TRAVELLER", member_type="GUEST")
        self.xt_period(1)
        self.assertEqual(self.later()["alerts"], ["shopify_customer_linked_to_other_member"])
        self.assertEqual(self.in_use(), {gid(1): "M000555"})

    def test_the_owner_said_not_same_to_this_pair(self):
        self.member(sg(1), "TRAVELLER", member_type="GUEST")
        self.sign_up(1)
        self.run_sync("shopify_to_ac2", xt_state_root=None)  # the till tool's ledger was not read yet
        self.not_same(1, sg(1))
        self.xt_period(1)
        self.later()
        self.next_day()
        self.assertEqual(self.in_use(), {})


class NewMemberByRuleTests(MatchRuleTestCase):
    """The same rule from the other side: a member keyed at the till after the sign-up, or before it was read."""

    def signed_up(self, **fields) -> None:
        self.sign_up(1, **fields)
        self.run_sync("both")
        self.now += 15 * MIN

    def test_a_new_member_links_to_the_online_customer_that_is_the_same_person(self):
        for label, number, shop in (("by the number", sg(1), {}), ("by the email alone", "M000777", {"email_address": em(1)})):
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.signed_up(**({"phone": None} if number != sg(1) else {}))
                self.till(number, **shop)
                self.later(15 * MIN)
                self.assertEqual((self.in_use(), self.link_code(1)), ({gid(1): number}, RULE))
                self.assert_nothing_made()

    def test_another_name_on_the_same_mobile_is_asked_not_linked_by_the_time(self):
        self.signed_up()
        self.till(sg(1), "BRAVO OTHER")
        self.later(15 * MIN)
        self.next_day()
        self.assertEqual((self.in_use(), self.open()), ({}, {(gid(1), sg(1), "match_same_mobile_other_name")}))
        self.assertEqual(self.pending(1), WAITING)
        self.assert_nothing_made()

    def test_the_same_question_from_both_sides_is_asked_once(self):
        self.sign_up(1)
        self.till(sg(1), "BRAVO OTHER")
        self.later(15 * MIN)
        self.later(15 * MIN)
        self.assertEqual(len(sync.missed_matches_report(self.temp, base.make_config())["open"]), 1)
        self.assertEqual(self.ac2_pending(sg(1)), ("SKIPPED", "match_same_mobile_other_name"))

    def test_a_sign_up_the_search_does_not_show_yet_still_counts(self):
        self.signed_up()
        self.shopify.unindexed.add(gid(1))
        self.shopify.email_read_error = False
        self.till(sg(1))
        self.later(15 * MIN, "ac2_to_shopify")
        self.assertEqual(self.in_use(), {gid(1): sg(1)})

    def test_an_open_write_for_the_customer_stops_the_link_from_this_side_too(self):
        self.signed_up()
        self.open_write(customer_gid=gid(1), member_no="M000500", direction="shopify_to_ac2")
        self.till(sg(1))
        self.later(15 * MIN, "ac2_to_shopify")
        self.assertEqual((self.in_use(), self.ac2_pending(sg(1))), ({}, ("SKIPPED", "ac2_customer_held_by_open_write")))

    def test_a_member_is_held_while_not_every_waiting_sign_up_could_be_read(self):
        with base.mock.patch.object(sync.SyncEngine, "_pending_sign_ups_with_phone", return_value=([], False)):
            self.till(sg(1), email_address=em(1))
            result = self.later(15 * MIN, "ac2_to_shopify")
        self.assertEqual((self.ac2_pending(sg(1)), result["alerts"]), (("PENDING", "held_for_sign_up"), ["ac2_member_held_for_sign_up"]))
        self.assert_nothing_made()

    def test_an_email_the_rule_does_not_trust_links_nobody(self):
        self.shopify.add(replace(base.customer(1, birthday="5", email="desk@till.test", tags=()), phone=None, created_at=T0))
        self.till("M000777", email_address="desk@till.test")
        self.later(15 * MIN, "ac2_to_shopify", import_refused_email_domains=["till.test"])
        self.assertEqual((self.in_use(), self.ac2_pending("M000777"), self.open()), ({}, ("SKIPPED", "ac2_email_on_other_customer"), set()))
        self.assert_nothing_made()

    def test_the_online_customer_is_read_in_full_so_another_birthday_month_is_asked(self):
        self.signed_up()
        self.till(sg(1), dob="1990-06-17")
        self.later(15 * MIN, "ac2_to_shopify")
        self.assertEqual((self.in_use(), self.open()), ({}, {(gid(1), sg(1), "match_other_birthday")}))

    def test_every_email_in_a_box_with_several_is_searched(self):
        for box in (f"{em(8)}; {em(1)}", f"{em(1)} {em(8)}"):
            with self.subTest(box=box):
                self.tearDown()
                self.setUp()
                self.signed_up(phone=None)
                self.till("M000777", email_address=box)
                self.later(15 * MIN, "ac2_to_shopify")
                self.assertEqual((self.in_use(), self.open()), ({}, {(gid(1), "M000777", "match_email_unclear")}))

    def test_a_question_that_cannot_be_kept_is_told_and_asked_again_at_the_next_run(self):
        self.shopify.add(replace(base.customer(1, tags=()), created_at=T0))  # no sign-up: only this side can ask
        self.till(sg(1), "BRAVO OTHER")
        with self.unkept():
            result = self.later(15 * MIN, "ac2_to_shopify")
        self.assertEqual((self.ac2_pending(sg(1)), result["alerts"]), (("PENDING", "missed_match_unrecorded"), ["missed_match_unrecorded"]))
        self.later(15 * MIN, "ac2_to_shopify")
        self.assertEqual((self.ac2_pending(sg(1))[0], self.open()), ("SKIPPED", {(gid(1), sg(1), "match_same_mobile_other_name")}))

    def test_a_number_on_two_records_is_decided_once_staff_corrected_one(self):
        self.signed_up()
        self.till("Vip01", phone=plus(sg(1)))
        self.member("VIP01", "BRAVO OTHER", phone=plus(sg(1)))
        result = self.later(15 * MIN, "ac2_to_shopify")
        self.assertEqual((self.ac2_pending("Vip01"), result["alerts"], self.in_use()),
                         (("PENDING", "match_member_number_on_two_records"), ["match_member_number_on_two_records"], {}))
        del self.ac2.members[-1]
        self.later(15 * MIN, "ac2_to_shopify")
        self.assertEqual(self.in_use(), {gid(1): "Vip01"})

    def test_a_member_with_the_mobile_or_email_of_a_linked_customer_makes_no_second_customer(self):
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(1), "M000500", "matched", "test_link")
        self.sign_up(1)
        self.till(sg(1))
        result = self.later(15 * MIN, "ac2_to_shopify")
        self.assertEqual(self.ac2_pending(sg(1)), ("SKIPPED", "shopify_customer_linked_to_other_member"))
        self.assertEqual(result["alerts"], ["shopify_customer_linked_to_other_member"])
        self.assert_nothing_made()

    def test_after_not_same_no_second_customer_takes_the_mobile_or_the_email(self):
        self.signed_up()
        self.till(sg(1), "BRAVO OTHER", email_address=em(9))
        self.later(15 * MIN)
        self.not_same(1, sg(1))
        self.next_day()
        self.assertEqual((self.shopify.created, self.in_use()), ([], {}))

    def test_a_member_nobody_online_fits_gets_its_customer_as_before(self):
        self.till(sg(9), "CHARLIE NEW", email_address=em(9))
        self.next_day()
        self.next_day()
        self.assertEqual(len(self.shopify.created), 1)
        self.assertEqual(list(self.in_use().values()), [sg(9)])


class LinkPairByRuleTests(MatchRuleTestCase):
    """The owner's yes on one pair."""

    def asked(self, n: int = 1, member_no: str | None = None, **online) -> str:
        number = member_no or sg(n)
        self.member(number, "BRAVO OTHER")
        self.sign_up(n, **online)
        self.run_sync("shopify_to_ac2")
        return number

    def by_email(self, n: int = 1, number: str = "M000777", last: str = "Other") -> str:
        """The approved kind: the same email, no mobile in the shop, one name in common. No run has seen either side."""

        self.member(number, f"ALPHA {last.upper()}", email_address=em(n))
        self.sign_up(n)
        return number

    def test_yes_to_the_question_links_once_with_the_ref_of_the_email_or_of_the_customer(self):
        for by_question in (True, False):
            with self.subTest(by_question=by_question):
                self.tearDown()
                self.setUp()
                number = self.asked()
                ref = self.question_ref(1, number) if by_question else None
                dry = self.link_pair(1, number, customer_ref=ref)
                self.assertEqual((dry["mode"], dry["result"], dry["open_questions"], self.links()), ("dry_run", "would_link", ["match_same_mobile_other_name"], {}))
                self.assert_no_pii(dry)
                self.assertNotIn("gid://", json.dumps(dry))
                self.assertEqual(self.link_pair(1, number, customer_ref=ref, apply=True)["result"], "linked")
                self.assertEqual((self.links(), self.pending(1), self.open()), ({gid(1): number}, ("DONE", "owner_link_after_skip"), set()))
                before = self.ledger.conn.total_changes
                self.assertEqual(self.link_pair(1, number, customer_ref=ref, apply=True)["result"], "already_linked")
                self.assertEqual(self.ledger.conn.total_changes, before)

    def test_a_pair_found_by_email_with_the_owners_recorded_word(self):
        number = self.by_email()
        self.assertEqual(self.code(lambda: self.link_pair(1, number, apply=True)), "link_pair_no_question_or_word")
        dry = self.link_pair(1, number, word=WORD)
        self.assertEqual((dry["result"], dry["rule"]["code"], dry["owner_word"], self.links()), ("would_link", "match_name_unsure", WORD, {}))
        self.assertFalse((self.temp / sync.MISSED_MATCHES_FILE).exists())  # a dry run keeps nothing
        self.assertEqual(self.link_pair(1, number, word=WORD, apply=True)["result"], "linked")
        with closing(sqlite3.connect(self.temp / sync.MISSED_MATCHES_FILE)) as conn:
            self.assertEqual(conn.execute("SELECT customer_gid, member_no_key, word FROM owner_words").fetchall(), [(gid(1), number.casefold(), WORD)])
            for statement in ("UPDATE owner_words SET word = 'x'", "DELETE FROM owner_words"):
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute(statement)
        self.assertEqual(self.link_pair(1, number, word=WORD, apply=True)["result"], "already_linked")
        self.next_day()
        self.assertEqual(self.in_use(), {gid(1): number})
        self.assert_nothing_made()

    def test_the_day_the_member_was_made_is_shown_also_for_a_member_no_run_has_seen(self):
        # #268 row 127: such a member comes from the whole member list, which holds no CreatedTime.
        number = self.by_email()
        made = next(m for m in self.ac2.members if m.member_no == number).created_at
        self.assertIsNotNone(made)
        self.assertEqual(self.link_pair(1, number, word=WORD)["member_created_day"], made.astimezone(sync.SGT).strftime("%Y-%m-%d"))
        self.ac2.members = [replace(m, created_at=None) for m in self.ac2.members]
        self.assertIsNone(self.link_pair(1, number, word=WORD)["member_created_day"])  # AutoCount has none

    def test_a_word_does_not_link_two_records_the_rule_keeps_apart(self):
        number = self.by_email()
        self.change(1, first_name="Charlie", last_name="Nobody")
        self.assertEqual(self.code(lambda: self.link_pair(1, number, word=WORD, apply=True)), "link_pair_not_the_same_person")
        self.member("M000778", "ALPHA OTHER", email_address=em(1), is_active="F")
        self.change(1, first_name="Alpha", last_name="Tester")
        self.assertEqual(self.code(lambda: self.link_pair(1, "M000778", word=WORD, apply=True)), "link_pair_record_not_active")

    def test_the_ref_of_a_question_goes_with_its_own_member_only(self):
        ref = self.question_ref(1, self.asked())
        self.member("M000777", phone=plus(sg(1)))
        self.assertEqual(self.code(lambda: self.link_pair(1, "M000777", customer_ref=ref, word=WORD, apply=True)), "link_pair_member_mismatch")

    def test_a_wrong_link_undone_then_the_right_customer_and_the_undone_pair_stays_apart(self):
        self.member(sg(1), email_address=em(1))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.link_code(1), RULE)
        self.undo_pair(1, sg(1))
        self.change(1, email="moved@example.com", phone=None)
        self.sign_up(2)
        self.change(2, email=em(1), phone=plus(sg(1)))
        self.next_day()
        self.assertEqual((self.in_use(), self.open()), ({}, {(gid(2), sg(1), "match_second_candidate")}))  # a side of an undone link is asked
        self.assertEqual(self.link_pair(2, sg(1), apply=True)["result"], "linked")
        for _ in range(2):
            self.next_day()
            self.assertEqual(self.in_use(), {gid(2): sg(1)})
        self.assertEqual(self.ledger.link_for_member(sg(1))["customer_gid"], gid(2))
        self.assertEqual(self.ledger.link_for_gid(gid(2))["member_no"], sg(1))
        self.assertEqual(self.code(lambda: self.link_pair(1, sg(1), word=WORD, apply=True)), "link_pair_member_linked")
        self.assert_nothing_made()

    def test_the_right_customer_named_by_the_owner_after_an_undo_needs_no_question(self):
        self.member(sg(1), email_address=em(1))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.undo_pair(1, sg(1))
        self.change(1, email="moved@example.com", phone=None)
        self.sign_up(2)
        self.change(2, email=em(1), phone=plus(sg(1)))
        self.assertEqual(self.code(lambda: self.link_pair(2, sg(1), apply=True)), "link_pair_no_question_or_word")
        self.assertEqual(self.link_pair(2, sg(1), word=WORD, apply=True)["result"], "linked")
        self.assertEqual(self.in_use(), {gid(2): sg(1)})

    def test_an_undone_or_refused_pair_takes_a_new_word_each_time(self):
        number = self.by_email()
        self.link_pair(1, number, word=WORD, apply=True)
        self.now += MIN
        self.undo_pair(1, number)
        self.now += MIN
        self.assertEqual(self.code(lambda: self.link_pair(1, number, apply=True)), "link_pair_needs_new_owner_word")
        self.assertEqual(self.code(lambda: self.link_pair(1, number, word=WORD, apply=True)), "link_pair_owner_word_used")
        self.assertEqual(self.code(lambda: self.link_pair(1, number, word=WORD)), "link_pair_owner_word_used")
        self.assertEqual(self.link_pair(1, number, word=SECOND_WORD, apply=True)["result"], "linked")
        self.assertEqual(self.in_use(), {gid(1): number})

    def test_not_same_closes_one_pair_and_only_a_new_word_opens_it(self):
        self.member(sg(1))
        self.member("M000777", phone=plus(sg(1)))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.not_same(1, "M000777")
        self.assertEqual(self.code(lambda: self.link_pair(1, "M000777", apply=True)), "link_pair_needs_new_owner_word")
        self.assertEqual(self.link_pair(1, sg(1))["result"], "would_link")  # the other pair is still open
        self.assertEqual(self.link_pair(1, "M000777", word=WORD, apply=True)["result"], "linked")

    def test_a_record_the_sync_made_is_undone_first_and_then_the_owners_pair_links(self):
        self.stranger()
        self.sign_up(1)
        self.next_day()
        made = self.in_use()[gid(1)]
        self.assertEqual(self.link_code(1), "new_member_phone")
        self.member("M000777", "ALPHA TESTER", email_address=em(1))
        self.assertEqual(self.code(lambda: self.link_pair(1, "M000777", word=WORD, apply=True)), "link_pair_customer_linked")
        self.undo_pair(1, made)
        self.assertEqual(self.link_pair(1, "M000777", word=WORD, apply=True)["result"], "linked")
        self.next_day()
        self.assertEqual(self.in_use(), {gid(1): "M000777"})
        self.assertEqual(len(self.ac2.creates), 1)

    def test_yes_to_the_question_about_a_record_we_made_works_once_our_link_is_undone(self):
        self.stranger()
        self.sign_up(1)
        self.next_day()
        made = self.in_use()[gid(1)]
        self.till("M000777", email_address=em(1))
        self.later(15 * MIN)
        self.assertEqual(self.open(), {(gid(1), "M000777", "match_record_ours")})
        ref = self.question_ref(1, "M000777")
        self.assertEqual(self.code(lambda: self.link_pair(1, "M000777", customer_ref=ref, apply=True)), "link_pair_customer_linked")
        self.undo_pair(1, made)
        self.assertEqual(self.link_pair(1, "M000777", customer_ref=ref, apply=True)["result"], "linked")
        self.assertEqual((self.in_use(), self.open()), ({gid(1): "M000777"}, set()))

    def test_a_member_whose_customer_we_made_takes_the_right_customer_after_the_undo(self):
        self.till(sg(9), "CHARLIE NEW", email_address=em(9))
        self.next_day()
        self.next_day()
        (made, _), = self.in_use().items()
        self.sign_up(1)
        self.change(1, first_name="Charlie", last_name="New", email=None, phone=plus(sg(9)))
        self.assertEqual(self.code(lambda: self.link_pair(1, sg(9), word=WORD, apply=True)), "link_pair_member_linked")
        sync.undo_link_pair(self.ledger, claims=self.claims(), customer_ref=self.ledger.ref("c", made),
                            member_ref=self.ledger.ref("m", sg(9)), apply=True)
        self.assertEqual(self.link_pair(1, sg(9), word=WORD, apply=True)["result"], "linked")
        self.assertEqual(self.in_use(), {gid(1): sg(9)})

    def test_undo_takes_a_link_of_the_rule_and_it_never_comes_back_by_itself(self):
        self.member(sg(1))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.undo_pair(1, sg(1))
        for _ in range(3):
            self.next_day()
        self.assertEqual(self.in_use(), {})
        self.assert_nothing_made()

    def test_a_pair_linked_in_the_member_core_only_to_someone_else_is_refused(self):
        self.tearDown()
        self.CLAIMS = ((gid(5), "M000777"),)
        self.setUp()
        number = self.by_email()
        self.assertEqual(self.code(lambda: self.link_pair(1, number, word=WORD, apply=True)), "link_pair_claim_linked")

    def test_refusals_of_the_word_and_the_refs(self):
        number = self.by_email()
        for word in ("", "yes", "INT-AUT268", "int-aut268-042", "INT-AUT268-042 x"):
            self.assertEqual(self.code(lambda word=word: self.link_pair(1, number, word=word)), "link_pair_owner_word_invalid")
        self.assertEqual(self.code(lambda: self.link_pair(1, number, word=WORD, match_rule_enabled=False)), "link_pair_owner_word_needs_match_rule")
        self.assertEqual(self.code(lambda: self.link_pair(1, "M000999", word=WORD)), "link_pair_member_unknown")
        self.assertEqual(self.code(lambda: self.link_pair(7, number, word=WORD)), "link_pair_customer_unknown")

    def test_match_look_gives_the_refs_of_a_pair_no_run_has_seen(self):
        number = self.by_email()
        self.member("X00777", "SOMEBODY ELSE")
        self.member("L00777", "LINKED ALREADY")
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(5), "L00777", "matched", "test_link")
        look = sync.match_look(self.ledger, base.make_config(**self.settings()), shopify=self.shopify, ac2=self.ac2, claims=self.claims(), last3="777")
        self.assertEqual([len(row["customers"]) for row in look["members"]], [1, 0])
        (customer,), refs = look["members"][0]["customers"], self.refs(1, number)
        self.assertEqual((look["members"][0]["member_ref"], customer["customer_ref"], customer["code"]), (*reversed(refs.values()), "match_name_unsure"))
        self.assert_no_pii(look)
        self.assertNotIn(number, json.dumps(look))
        self.assertEqual((self.links(), self.open()), ({gid(5): "L00777"}, set()))


class LinkAgainTests(MatchRuleTestCase):
    """#268 row 155: a person links a pair again on purpose after staff unlinked it in the member core (at ``T0``)."""

    MISTAKE = "taken_apart_by_mistake"
    VOIDED = ((gid(1), sg(1)),)

    def setUp(self):
        super().setUp()
        self.member(sg(1))
        self.sign_up(1)

    def reasons(self) -> list[tuple]:
        with closing(sqlite3.connect(self.temp / sync.MISSED_MATCHES_FILE)) as conn:
            return conn.execute("SELECT customer_gid, member_no_key, word, reason FROM relink_reasons ORDER BY recorded_at").fetchall()

    def test_nothing_links_it_again_without_the_act(self):
        for _ in range(3):
            self.next_day()
        self.assertEqual(self.in_use(), {})
        self.assert_nothing_made()

    def test_a_word_and_a_reason_link_it_again_and_both_are_kept(self):
        for how, code in (({}, "link_pair_needs_new_owner_word"), ({"reason": self.MISTAKE}, "link_pair_needs_new_owner_word"),
                          ({"word": WORD}, "link_pair_reason_needed"), ({"word": WORD, "reason": "because"}, "link_pair_reason_invalid"),
                          ({"word": WORD, "reason": self.MISTAKE, "match_rule_enabled": False}, "link_pair_owner_word_needs_match_rule"),
                          ({"reason": self.MISTAKE, "match_rule_enabled": False}, "link_pair_owner_word_needs_match_rule")):
            with self.subTest(how=how):
                self.assertEqual(self.code(lambda: self.link_pair(1, sg(1), apply=True, **how)), code)
                self.assertEqual(self.in_use(), {})
        dry = self.link_pair(1, sg(1), word=WORD, reason=self.MISTAKE)
        self.assertEqual((dry["result"], dry["answered_before"], dry["owner_word"], dry["reason"]), ("would_link", "unlinked_by_staff", WORD, self.MISTAKE))
        self.assert_no_pii(dry)
        self.assertFalse((self.temp / sync.MISSED_MATCHES_FILE).exists())  # a dry run keeps nothing
        self.assertEqual(self.link_pair(1, sg(1), word=WORD, reason=self.MISTAKE, apply=True)["result"], "linked")
        self.assertEqual((self.in_use(), self.link_code(1)), ({gid(1): sg(1)}, sync.LINK_PAIR_CODE))
        self.assertEqual(self.reasons(), [(gid(1), sg(1), WORD, self.MISTAKE)])
        self.assertEqual(self.link_pair(1, sg(1), word=WORD, reason=self.MISTAKE, apply=True)["result"], "already_linked")
        with closing(sqlite3.connect(self.temp / sync.MISSED_MATCHES_FILE)) as conn:
            for change in ("UPDATE relink_reasons SET reason = 'other'", "DELETE FROM relink_reasons"):
                with self.assertRaises(sqlite3.Error):
                    conn.execute(change)

    def test_it_is_not_asked_or_taken_apart_afterwards_and_an_undo_takes_a_new_word(self):
        self.link_pair(1, sg(1), word=WORD, reason=self.MISTAKE, apply=True)
        self.next_day()
        self.assertEqual((self.in_use(), self.open()), ({gid(1): sg(1)}, set()))
        self.undo_pair(1, sg(1))
        self.now += MIN
        self.assertEqual(self.code(lambda: self.link_pair(1, sg(1), word=WORD, reason=self.MISTAKE, apply=True)), "link_pair_owner_word_used")
        self.assertEqual(self.link_pair(1, sg(1), word=SECOND_WORD, reason="other", apply=True)["result"], "linked")
        self.assertEqual([row[2:] for row in self.reasons()], [(WORD, self.MISTAKE), (SECOND_WORD, "other")])

    def test_a_word_from_before_the_unlink_is_about_the_time_before_it(self):
        self.now = T0 - timedelta(days=1)
        self.ledger.record_owner_word(gid(1), sg(1), WORD, since=None)
        self.now = T0 + timedelta(days=1)
        self.assertEqual(self.code(lambda: self.link_pair(1, sg(1), word=WORD, reason=self.MISTAKE)), "link_pair_owner_word_used")
        self.assertEqual(self.link_pair(1, sg(1), word=SECOND_WORD, reason=self.MISTAKE)["result"], "would_link")

    def test_a_link_of_the_sync_that_the_unlink_left_is_undone_first(self):
        """The member core does not count it, so ``already_linked`` would tell the person that all is well."""

        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(1), sg(1), "matched", sync.MATCH_RULE_LINK_CODE)
        self.now += MIN
        self.assertEqual(self.code(lambda: self.link_pair(1, sg(1), word=WORD, reason=self.MISTAKE, apply=True)), "link_pair_undo_first")
        self.undo_pair(1, sg(1))
        self.now += MIN
        self.assertEqual(self.link_pair(1, sg(1), word=WORD, reason=self.MISTAKE, apply=True)["result"], "linked")

    def test_an_undone_pair_the_member_core_still_claims_can_be_linked_again(self):
        self.tearDown()
        self.VOIDED, self.CLAIMS = (), ((gid(1), sg(1)),)
        self.setUp()
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(1), sg(1), "matched", sync.MATCH_RULE_LINK_CODE)
        self.undo_pair(1, sg(1))
        self.now += MIN
        look = sync.match_look(self.ledger, base.make_config(**self.settings()), shopify=self.shopify, ac2=self.ac2, claims=self.claims(), last3=sg(1)[-3:])
        self.assertEqual([row["member_ref"] for row in look["members"]], [self.refs(1)["member_ref"]])
        self.assertEqual(self.link_pair(1, sg(1), word=WORD, apply=True)["result"], "linked")  # undone here: the reason may be given
        self.assertEqual(self.in_use(), {gid(1): sg(1)})

    def test_a_reason_is_only_for_a_pair_that_was_taken_apart(self):
        self.tearDown()
        self.VOIDED = ()
        self.setUp()
        self.assertEqual(self.code(lambda: self.link_pair(1, sg(1), word=WORD, reason=self.MISTAKE)), "link_pair_reason_not_needed")

    def test_the_two_must_still_be_one_person_by_the_rule(self):
        self.run_sync("shopify_to_ac2")  # the sign-up is known
        self.change(1, phone=None, email="other@example.com")
        self.assertEqual(self.code(lambda: self.link_pair(1, sg(1), word=WORD, reason=self.MISTAKE, apply=True)), "link_pair_not_the_same_person")


class SwitchTests(MatchRuleTestCase):
    def test_what_the_rule_cannot_settle_by_a_question_is_emailed_not_left_to_a_list_nobody_reads(self):
        for code in ("missed_match_unrecorded", sync.MATCH_NOT_READY_CODE, sync.MATCH_UNREADABLE_CODE):
            self.assertFalse(sync_alert.is_staff_or_own(code), code)

    def test_off_by_default_shown_only_when_on_and_needs_the_member_core(self):
        config = base.make_config()
        self.assertFalse(config.match_rule_enabled)
        self.assertNotIn("match_rule_enabled", config.summary())
        self.assertTrue(base.make_config(**self.settings()).summary()["match_rule_enabled"])
        for settings, code in (({"match_rule_enabled": True}, "sync_config_match_rule_member_core_required"),
                               ({"match_rule_enabled": "yes"}, "sync_config_match_rule_enabled_invalid")):
            self.assertEqual(self.code(lambda settings=settings: base.make_config(**settings)), code)

    def test_off_no_question_is_written_and_a_waiting_sign_up_goes_on_as_before(self):
        self.member(sg(1), "BRAVO OTHER")
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.pending(1), WAITING)
        self.later(15 * MIN, "shopify_to_ac2", match_rule_enabled=False)
        self.assertEqual(self.pending(1), ("SKIPPED", "memberno_exists_outside_window"))
        self.assertEqual(self.links(), {})


if __name__ == "__main__":
    unittest.main()
