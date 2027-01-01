"""#268 row 84 (owner INT-AUT268-042): every morning the matching rule looks at everybody who has no link, and
no member is made before it did. With rows 102, 103 and 106.

Made-up people only; everything goes through the real ``run``, ledger, question file and commands. The rule is on
and the first look was made by hand, unless a test says otherwise.
"""

from __future__ import annotations

import contextlib
import io
import json
import random
import sqlite3
import sys
import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT))

import xb_directlocal as dl  # noqa: E402
import xb_member_match as match  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_sync_alert as sync_alert  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402
from tests import test_member_match_rule as rule  # noqa: E402
from tests import test_member_sync as base  # noqa: E402
from tests.test_member_sync import em, gid, local, plus, sg  # noqa: E402

RULE, WAITING, MIN = rule.RULE, rule.WAITING, rule.MIN
OTHER_NAME = {"first_name": "Bravo", "last_name": "Other"}
NO_PHONE = "M000777"  # a member number that is no phone
LOOK_WAITS = ("PENDING", "match_everybody_waiting")
NUMBER_TAKEN = ("SKIPPED", "sign_up_mobile_on_other_member")
NOT_COMPLETE, TOO_MANY, NO_FIRST = "match_everybody_not_complete", "match_everybody_too_many_links", "match_everybody_first_look_missing"
TWO_RECORDS = "match_member_number_on_two_records"
ODD = f"{local(1)[:4]}*{local(1)[4:]}"  # sign-up 1's number as only the look reads it: AutoCount's search does not find it


class EverybodyTestCase(rule.MatchRuleTestCase):
    def setUp(self):
        super().setUp()
        self.stranger()

    def account(self, n: int, **fields) -> None:
        """An ordinary online account, made long ago and never on the member form."""

        self.shopify.add(replace(base.customer(n, phone=None, email=em(n), tags=()), **{"phone": f"+658000{n:04d}", "registration_at": None, "registration_value": None, "birthday_value": None, **fields}))

    def at(self, hour: int, minute: int = 0, days: int = 1, **settings) -> dict:
        """The run at this Singapore time, ``days`` later."""

        day = self.now.astimezone(sync.SGT) + timedelta(days=days)
        self.now = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return self.run_sync("both", **settings)

    def shop(self, number: str, **fields) -> None:
        old = next(m for m in self.ac2.members if m.member_no == number)
        self.ac2.members[self.ac2.members.index(old)] = replace(old, **fields)  # an update: the ChangeLog read shows inserts only

    def by_hand(self, *, apply=False, max_links=20, timer=None, **settings) -> dict:
        engine = self.engine(**settings)
        if timer is not None:
            engine.everybody.timer = timer
        return engine.everybody.by_hand(apply=apply, max_links=max_links, report=sync.ImportReport(self.temp, check_custody=False))

    def report(self) -> dict:
        return sync.missed_matches_report(self.temp, base.make_config(**self.settings()))

    def signed_up_now(self, n: int, **fields) -> None:
        self.sign_up(n)
        self.change(n, registration_at=self.now, created_at=self.now, registration_value=dl.ts(self.now), **fields)

    @contextlib.contextmanager
    def file_is_read_only(self):
        """The question file can be read, not written."""

        conn = self.ledger._missed_matches(create=False)
        conn.execute("PRAGMA query_only = 1")
        try:
            yield
        finally:
            conn.execute("PRAGMA query_only = 0")

    def no_first_look(self) -> None:
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM watermarks WHERE name IN (?, ?)", (sync.LOOK_FIRST_MARK, sync.LOOK_DONE_MARK))


class EveryMorningTests(EverybodyTestCase):
    """Two records that were there already, or were corrected later: no sign-up and no new member leads to them."""

    def test_two_old_records_of_one_person_link_in_the_morning_and_a_doubt_is_asked(self):
        blank = {"first_name": None, "last_name": None}
        cases = [("all the same", {}, {"email_address": em(1)}, None),
                 ("mobile and email, another name", OTHER_NAME, {"email_address": em(1)}, None),
                 ("mobile and name, no shop email", {}, {}, None),
                 ("email and name, no mobile online", {"phone": None}, {"email_address": em(1)}, None),
                 ("the email is all there is online", {"phone": None, **blank}, {"email_address": em(1)}, None),
                 ("mobile and name, another email", {}, {"email_address": "other@example.com"}, "match_same_mobile_other_email"),
                 ("email and name, another mobile", {"phone": plus(sg(30))}, {"email_address": em(1)}, "match_other_mobile"),
                 ("only the email, another name, no mobile", {"phone": None, **OTHER_NAME}, {"email_address": em(1)}, "")]
        for label, online, shop, question in cases:
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.member(sg(1), **shop)
                self.account(1, **online)
                result = self.at(5)
                self.assertEqual(self.in_use(), {gid(1): sg(1)} if question is None else {})
                self.assertEqual(self.open(), {(gid(1), sg(1), question)} if question else set())
                self.assertEqual((result["counts"]["match_everybody_done"], result["alerts"]), (1, []))
                if question is None:
                    self.assertEqual(self.link_code(1), RULE)
                self.assert_nothing_made()
                self.assert_no_pii(result)

    def test_a_question_shows_the_day_the_member_was_made(self):
        """Row 130: in Singapore time, also in the list made by hand; empty when AutoCount has none."""

        for made, day in ((datetime(2026, 3, 4, 16, 30, tzinfo=timezone.utc), "2026-03-05"), (None, None)):
            with self.subTest(day=day):
                self.tearDown()
                self.setUp()
                self.member(sg(1), email_address="other@example.com", at=made)
                self.account(1)
                listed, = json.loads((self.temp / sync.IMPORT_REPORT_DIR / self.by_hand()["list_file"]).read_text(encoding="utf-8"))["questions"]
                self.assertEqual(listed["member_created_day"], day)
                self.at(5)
                case, = self.report()["open"]
                self.assertEqual((case["code"], case["member_created_day"]), ("match_same_mobile_other_email", day))

    def test_the_day_the_member_was_made_decides_nothing(self):
        """Row 130: the same people with any day, or none: the same links, questions, counts and alerts. The member
        list never fills ``created_at``, the field the rules read."""

        def morning(made) -> tuple:
            self.tearDown()
            self.setUp()
            self.member(sg(1), email_address=em(1), at=made)
            self.account(1)
            self.member(sg(2), email_address="other@example.com", at=made)
            self.account(2)
            self.member(local(3)[:4] + "*" + local(3)[4:], at=made)  # the sign-up's own mobile, as only the whole list shows it
            self.signed_up_now(3)
            result = self.at(5)
            self.assertEqual([m.created_at for m in sync.scan_all_members(self.ac2)], [None] * len(self.ac2.members))
            return self.in_use(), self.open(), result["counts"], result["alerts"]

        none = morning(None)
        self.assertEqual((none[0], {customer for customer, _, _ in none[1]}), ({gid(1): sg(1)}, {gid(2), gid(3)}))
        now = self.now
        for made in (now, now - timedelta(minutes=5), now - timedelta(days=4000), datetime(1900, 1, 1, tzinfo=timezone.utc)):
            with self.subTest(made=made):
                self.assertEqual(morning(made), none)

    def test_a_record_corrected_later_links_the_next_morning(self):
        cases = [("the online mobile was added", {"phone": None, "email": None}, {}, lambda w: w.change(1, phone=plus(sg(1)))),
                 ("the online email was corrected", {"phone": None, "email": "typo@example.com"}, {"email_address": em(1)}, lambda w: w.change(1, email=em(1))),
                 ("the shop email was corrected", {"phone": None}, {"email_address": "typo@example.com"}, lambda w: w.shop(sg(1), email_address=em(1))),
                 ("the shop name was corrected", {"phone": None}, {"email_address": em(1), "name": "BRAVO OTHER"}, lambda w: w.shop(sg(1), name="ALPHA TESTER")),
                 ("the shop mobile was filled in", {}, {"member_no": NO_PHONE}, lambda w: w.shop(NO_PHONE, mobile_phone=plus(sg(1)))),
                 ("the shop record is active again", {}, {"is_active": "F"}, lambda w: w.shop(sg(1), is_active="T"))]
        for label, online, shop, correct in cases:
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                number = shop.pop("member_no", sg(1))
                self.member(number, **shop)
                self.account(1, **online)
                self.at(5)
                self.assertEqual((self.in_use(), self.open()), ({}, set()))
                correct(self)
                self.at(12, days=0)
                self.assertEqual(self.in_use(), {})
                self.at(5)
                self.assertEqual((self.in_use(), self.open()), ({gid(1): number}, set()))

    def test_two_members_share_an_email_until_the_shop_changes_one(self):
        self.member(sg(1), email_address=em(1))
        self.member(sg(2), "BRAVO OTHER", email_address=em(1))
        self.account(1, phone=None)
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({}, {(gid(1), sg(1), "match_second_candidate")}))
        self.shop(sg(2), email_address="other@example.com")
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({gid(1): sg(1)}, set()))

    def test_it_looks_once_a_day_from_five_in_the_morning(self):
        self.member(sg(1), email_address=em(1))
        self.account(1)
        self.at(4, 45)
        self.assertEqual((self.shopify.full_reads, self.in_use()), ([], {}))
        self.at(5, 0, days=0)
        self.assertEqual((len(self.shopify.full_reads), self.in_use()), (1, {gid(1): sg(1)}))
        scans = len(self.ac2.scans)
        for hour in (5, 6, 23):
            self.at(hour, 15, days=0)
        self.at(4, 59)
        self.assertEqual((len(self.shopify.full_reads), len(self.ac2.scans)), (1, scans))
        self.at(9, days=0)  # the PC was off at 05:00: the first run after it looks
        self.assertEqual(len(self.shopify.full_reads), 2)

    def test_a_second_look_finds_nothing_new(self):
        self.member(sg(1), email_address=em(1))
        self.account(1)
        self.member(sg(2), "BRAVO OTHER")
        self.account(2)
        self.at(5)
        before = (self.in_use(), self.open(), list(self.ledger.conn.execute("SELECT * FROM links")))
        result = self.at(5)
        self.assertEqual((self.in_use(), self.open(), list(self.ledger.conn.execute("SELECT * FROM links"))), before)
        self.assertEqual((result["counts"].get(RULE), result["counts"].get("match_same_mobile_other_name"), result["alerts"]), (None, None, []))

    def test_an_answered_or_undone_pair_never_comes_back(self):
        self.member(sg(11), "BRAVO OTHER")
        self.member(sg(22), email_address=em(22))
        self.account(11)
        self.account(22)
        self.at(5)
        self.not_same(11, sg(11))
        self.undo_pair(22, sg(22))
        for _ in range(2):
            self.at(5)
            self.assertEqual((self.in_use(), self.open()), ({}, set()))

    def test_a_side_of_an_undone_link_is_asked_never_linked_to_someone_else(self):
        self.member(sg(1), email_address=em(1))
        self.account(1)
        self.at(5)
        self.undo_pair(1, sg(1))
        self.member(NO_PHONE, phone=plus(sg(1)), email_address=em(1))
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({}, {(gid(1), NO_PHONE, "match_second_candidate")}))

    def test_a_traveller_or_an_inactive_record_is_no_question_for_an_old_account(self):
        self.member(sg(1), is_active="F")
        self.member(sg(2), member_type="TREKKERS")
        self.account(1)
        self.account(2)
        self.member(sg(13), is_active="F")
        self.account(13, tags=("member-mg",), registration_at=base.CUTOVER - MIN)  # on the member form before the sync began
        self.member(sg(24), is_active="F")
        self.account(24, created_at=self.now)  # a new account that never was on the member form
        self.sign_up(3)
        self.change(3, phone=None)
        for hour, days in ((5, 1), (6, 0)):
            self.at(hour, days=days, ac2_create_without_phone=False)
        self.assertEqual(self.pending(3), ("SKIPPED", "no_phone_sign_up_needs_staff"))  # closed: staff key this one by hand
        self.member("M000555", email_address=em(3), is_active="F")
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({}, set()))

    def test_a_pair_the_member_core_gives_to_someone_else_stays_alone(self):
        self.CLAIMS = ((gid(5), sg(1)),)
        self.addCleanup(self.__dict__.pop, "CLAIMS", None)
        self.tearDown()
        self.setUp()
        self.member(sg(1), email_address=em(1))
        self.account(1)
        self.account(5, phone=plus(sg(5)))
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({}, set()))

    def test_an_open_write_holds_the_link_and_the_doubt_beside_it_is_asked(self):
        self.member(sg(1), phone=plus(sg(2)), email_address=em(1))
        self.account(1)
        self.account(2)  # the member's second mobile, another email
        self.open_write(member_no=sg(1))
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({}, {(gid(2), sg(1), "match_same_mobile_other_email")}))

    def test_a_number_on_two_records_is_told_and_the_others_are_still_looked_at(self):
        self.member("m000777", phone=plus(sg(1)))
        self.member("M000777", phone=plus(sg(3)))
        self.member(sg(2), email_address=em(2))
        self.account(1)
        self.account(2)
        result = self.at(5)
        self.assertEqual((self.in_use(), result["alerts"]), ({gid(2): sg(2)}, ["match_member_number_on_two_records"]))
        self.assertEqual(self.open(), set())
        self.assert_no_pii(result)

    def test_a_number_on_two_records_still_counts_as_a_second_candidate(self):
        for number in ("m000777", "M000777", "M000778"):
            self.member(number, phone=plus(sg(1)))
        self.account(1, email=None)
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({}, {(gid(1), "M000778", "match_second_candidate")}))

    def test_a_member_list_of_more_than_one_page_is_read_to_its_end(self):
        for n in (1, 22, 33, 44):  # no two of these numbers are one digit apart
            self.member(sg(n), email_address=em(n))
        self.member("ZZ000001", phone=plus(sg(1)))  # on the last page: a second record that fits person 1
        for n in (1, 33):
            self.account(n, email=None)
        with base.mock.patch.object(sync, "BF2_SCAN_PAGE", 2):
            result = self.at(5)
        self.assertEqual((result["counts"]["match_everybody_members_read"], len(self.ac2.scans)), (6, 4))
        self.assertEqual((self.in_use(), self.open()), ({gid(33): sg(33)}, {(gid(1), number, "match_second_candidate") for number in (sg(1), "ZZ000001")}))

    def test_nothing_is_looked_at_while_the_rule_is_not_ready(self):
        self.member(sg(1), email_address=em(1))
        self.account(1)
        ledger = self.core / sync.MEMBER_CORE_LEDGER_FILE  # says which pairs staff unlinked and whose member is whose
        good = ledger.read_bytes()
        ledger.write_bytes(b"broken" + good[:50])
        result = self.at(5)
        self.assertEqual((self.in_use(), self.shopify.full_reads, result["alerts"]), ({}, [], ["match_rule_not_ready"]))
        ledger.write_bytes(good)
        self.at(5, 15, days=0)
        self.assertEqual(self.in_use(), {gid(1): sg(1)})

    def test_a_person_on_the_no_member_list_is_still_asked_about_that_member(self):
        self.member(sg(1), phone=plus(sg(2)), email_address=em(1))
        self.account(1)
        self.at(5)
        self.sign_up(2)  # the mobile of a member that is somebody else's
        self.later(15 * MIN)
        self.assertEqual(len(self.no_member_cases()), 1)
        self.undo_pair(1, sg(1))
        self.at(5)
        self.assertEqual({row[:2] for row in self.open()}, {(gid(2), sg(1))})


class DeletedMemberTests(EverybodyTestCase):
    """#268 row 151: a member that is linked to an online customer and is gone from AutoCount is named once."""

    GONE = "linked_member_deleted"

    def setUp(self):
        super().setUp()
        for n in (1, 2):
            self.account(n)
            self.member(sg(n), email_address=em(n))
        self.at(5)
        self.assertEqual(self.in_use(), {gid(n): sg(n) for n in (1, 2)})

    def delete(self, number: str) -> None:
        self.ac2.members = [m for m in self.ac2.members if m.member_no != number]

    def gone(self) -> list[tuple[str, str]]:
        report = self.report()
        self.assert_no_pii(report)
        return [(case["customer_masked"], case["member_no_masked"]) for case in report["open"] if case["code"] == self.GONE]

    def named(self, *numbers: int) -> list[tuple[str, str]]:
        return [(sync.customer_masked(gid(n)), sync.member_no_masked(sg(n))) for n in numbers]

    def gone_ref(self, n: int) -> str:
        return self.ledger.ref("c", f"gone:{gid(n)}:{sg(n)}")

    def test_it_is_named_once_by_its_last_three_digits_and_nothing_is_written(self):
        self.assertEqual(self.gone(), [])
        self.delete(sg(1))
        links, before = self.in_use(), self.at(5)
        self.assertEqual((before["counts"].get(self.GONE), self.gone()), (1, self.named(1)))
        self.assertTrue(self.gone()[0][1].endswith(sg(1)[-3:]))
        self.assert_no_pii(before)
        for _ in range(3):
            again = self.at(5)
            self.assertEqual((again["counts"].get(self.GONE), again["alerts"], self.gone()), (None, [], self.named(1)))
        self.assertEqual(self.in_use(), links)
        self.assert_nothing_made()

    def test_an_inactive_record_and_one_on_two_records_are_still_there(self):
        self.shop(sg(1), is_active="F")
        self.member(sg(2) + " ")
        self.at(5)
        self.assertEqual(self.gone(), [])

    def test_a_customer_that_is_gone_too_needs_nothing(self):
        self.delete(sg(1))
        del self.shopify.customers[gid(1)]
        self.at(5)
        self.assertEqual(self.gone(), [])

    def test_a_member_only_the_member_core_links_is_named_too_but_not_one_that_was_taken_apart(self):
        for voided in (False, True):
            with self.subTest(voided=voided):
                self.tearDown()
                self.CLAIMS, self.VOIDED = ((), ((gid(3), sg(3)),)) if voided else (((gid(3), sg(3)),), ())
                self.setUp()
                self.account(3)
                self.at(5)
                self.assertEqual(self.gone(), [] if voided else self.named(3))

    def test_part_of_a_list_names_nobody(self):
        self.delete(sg(1))
        for spoil in ("shopify", "autocount"):
            with self.subTest(spoil):
                self.shopify.full_read_error = direct.ShopifyDirectError("shopify_transport_failed") if spoil == "shopify" else None
                self.ac2.scan_error = spoil == "autocount"
                self.assertIn(NOT_COMPLETE, self.at(5)["alerts"])
                self.assertEqual(self.gone(), [])
        self.ac2.scan_error = False
        self.at(5)
        self.assertEqual(self.gone(), self.named(1))

    @contextlib.contextmanager
    def asked(self, *, missing=(), fails=False):
        """The member list leaves out ``missing``, as one that was cut short; yields what AutoCount was asked by number."""

        asked, scan, lookup = [], self.ac2.member_scan, self.ac2.lookup

        def by_number(phone_digits, member_nos, *, email=None):
            if phone_digits is None and email is None:
                asked.append(sorted(member_nos))
                if fails:
                    raise dl.BridgeError("bridge_read_timeout")
            return lookup(phone_digits, member_nos, email=email)
        with base.mock.patch.object(self.ac2, "member_scan", lambda after: [m for m in scan(after) if m.member_no not in missing]), \
                base.mock.patch.object(self.ac2, "lookup", by_number):
            yield asked

    def test_a_member_that_answers_by_its_number_proves_the_list_short_and_the_look_is_not_complete(self):
        """#268 row 161: nobody is named, linked or asked about on a list that left somebody out, and the next run tries
        again. Customer 3 fits two records and the list has one of them; the record that holds customer 2's email is a
        question only while member 2 is gone; customer 4 is a sure pair on any list."""

        self.delete(sg(1))
        self.account(3, phone=plus(sg(3)))
        self.member(sg(3), email_address=em(3))
        self.member(NO_PHONE, phone=plus(sg(3)), email_address=em(3))
        self.member("M000902", phone=plus(sg(40)), email_address=em(2))
        self.account(4)
        self.member(sg(4), email_address=em(4))
        links = self.in_use()
        for hour, minute, days in ((5, 0, 1), (5, 15, 0)):
            with self.asked(missing=[sg(2), NO_PHONE]) as asked:
                result = self.at(hour, minute, days=days)
            self.assertEqual((asked, result["alerts"]), ([[sg(1), sg(2)]], [NOT_COMPLETE]))
            self.assertEqual((self.gone(), self.in_use(), self.open()), ([], links, set()))
            self.assertEqual((result["counts"]["linked_member_not_in_list"], result["counts"].get("match_everybody_done")), (1, None))
            self.assert_no_pii(result)
        with self.asked(missing=[sg(2)]):
            self.now += MIN
            self.assertEqual(self.code(lambda: self.by_hand(apply=True)), "match_everybody_list_short")
        self.at(5, 30, days=0)
        self.assertEqual((self.gone(), self.in_use()), (self.named(1), {**links, gid(4): sg(4)}))
        self.assertEqual({key for _gid, key, _code in self.open()}, {sg(3), NO_PHONE})
        self.delete(sg(2))  # deleted later: named then
        self.at(5)
        self.assertEqual(sorted(self.gone()), sorted(self.named(1, 2)))

    def test_a_number_that_cannot_be_asked_names_nobody_and_the_look_is_not_complete(self):
        self.delete(sg(1))
        with self.asked(fails=True) as asked:
            result = self.at(5)
        self.assertEqual((len(asked), self.gone(), result["alerts"]), (1, [], [NOT_COMPLETE]))
        self.assertNotIn("match_everybody_done", result["counts"])
        self.at(5, 15, days=0)  # the next run tries again
        self.assertEqual(self.gone(), self.named(1))

    def test_autocount_is_asked_for_twenty_numbers_at_a_time(self):
        with self.asked() as asked:
            self.at(5)
        self.assertEqual(asked, [])  # nobody is missing
        for n in range(30, 50):
            self.account(n)
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, gid(n), sg(n), "matched", "test_link")
        with self.asked() as asked:
            self.at(5)
        self.assertEqual(([len(numbers) for numbers in asked], len(self.gone())), ([20], 20))
        self.delete(sg(1))
        with self.asked() as asked:
            self.assertEqual(self.at(5)["alerts"], ["match_everybody_too_many_members_gone"])
        self.assertEqual([len(numbers) for numbers in asked], [20, 1])

    def test_one_who_is_there_behind_twenty_who_are_gone_proves_the_list_short(self):
        """#268 row 163: every missing number is asked, not the first twenty only. Nobody is linked on such a list."""

        for n in range(30, 51):
            self.account(n)
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, gid(n), sg(n), "matched", "test_link")
        self.member(sg(50))  # the last of them is there; the other twenty are gone
        self.account(4)
        self.member(sg(4), email_address=em(4))
        links = self.in_use()
        with self.asked(missing=[sg(50)]) as asked:
            result = self.at(5)
        self.assertEqual((sorted(len(numbers) for numbers in asked), result["alerts"]), ([1, 20], [NOT_COMPLETE]))
        self.assertEqual((self.gone(), self.in_use(), self.open()), ([], links, set()))
        self.at(5, 15, days=0)  # the whole list again: the twenty are named, and customer 4 links
        self.assertEqual((len(self.gone()), self.in_use()), (20, {**links, gid(4): sg(4)}))

    def test_asking_for_the_missing_numbers_stays_inside_the_time_of_the_look(self):
        for n in range(30, 71):
            self.account(n)
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, gid(n), sg(n), "matched", "test_link")
        clock = [0.0]
        with self.asked() as asked:
            real = self.ac2.lookup

            def slow(*args, **kwargs):
                clock[0] += sync.LOOK_SECONDS / 2 + 1
                return real(*args, **kwargs)
            with base.mock.patch.object(self.ac2, "lookup", slow):
                self.assertEqual(self.code(lambda: self.by_hand(timer=lambda: clock[0])), "match_everybody_time_limit")
        self.assertEqual(len(asked), 2)  # not the third twenty

    def test_a_list_that_left_out_more_than_twenty_who_are_there_decides_nothing(self):
        """#268 row 161: the first twenty are asked, so a list that is far too short links nobody either."""

        for n in range(30, 51):
            self.account(n)
            self.member(sg(n))
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, gid(n), sg(n), "matched", "test_link")
        self.account(4)
        self.member(sg(4), email_address=em(4))
        links = self.in_use()
        with self.asked(missing=[sg(n) for n in range(30, 51)]) as asked:
            result = self.at(5)
        self.assertEqual(([len(numbers) for numbers in asked], result["alerts"]), ([20], [NOT_COMPLETE]))
        self.assertEqual((self.gone(), self.in_use(), self.open()), ([], links, set()))
        self.at(5, 15, days=0)
        self.assertEqual(self.in_use(), {**links, gid(4): sg(4)})

    def test_more_than_twenty_at_once_is_an_alert_and_names_nobody(self):
        """A member list that is short although it was read to its end looks like this."""

        for n in range(30, 51):
            self.account(n)
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, gid(n), sg(n), "matched", "test_link")
        for _ in range(2):
            self.assertEqual(self.at(5)["alerts"], ["match_everybody_too_many_members_gone"])
            self.assertEqual(self.gone(), [])
        self.member(sg(30), "SOMEBODY ELSE")
        self.at(5)
        self.assertEqual(len(self.gone()), 20)

    def test_the_line_closes_when_the_customer_has_the_record_that_was_kept(self):
        self.delete(sg(1))
        self.member(NO_PHONE, email_address=em(1))
        self.at(5)
        self.assertEqual(self.gone(), self.named(1))
        self.now += MIN
        self.undo_pair(1, sg(1))
        self.now += MIN
        self.assertEqual(self.link_pair(1, NO_PHONE, word=rule.WORD, apply=True)["result"], "linked")
        self.at(5)
        self.assertEqual((self.gone(), self.in_use()[gid(1)]), ([], NO_PHONE))

    def test_done_closes_one_line_for_good_and_holds_nothing(self):
        self.delete(sg(1))
        self.delete(sg(2))
        self.at(5)
        self.assertEqual(sorted(self.gone()), sorted(self.named(1, 2)))
        self.assertEqual((self.open(), self.ledger.asked_pairs()), (set(), set()))  # it asks nothing about a pair
        answers = self.ledger.answered_pairs()
        self.assertEqual(self.ledger.dismiss_missed_match(self.gone_ref(1), apply=False)["mode"], "dry_run")
        self.assertTrue(self.ledger.dismiss_missed_match(self.gone_ref(1), apply=True)["dismissed"])
        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(self.gone_ref(1), apply=True)), "missed_match_already_dismissed")
        self.at(5)
        self.assertEqual((self.gone(), self.ledger.answered_pairs()), (self.named(2), answers))

    def test_a_look_by_hand_says_how_many_and_keeps_a_line_only_with_apply(self):
        self.delete(sg(1))
        self.now += MIN
        dry = self.by_hand()
        self.assertEqual((dry["linked_members_gone"], self.gone()), (1, []))
        self.assert_no_pii(dry)
        listed = json.loads((self.temp / sync.IMPORT_REPORT_DIR / dry["list_file"]).read_text(encoding="utf-8"))["linked_members_gone"]
        self.assertEqual(listed, [{"customer_id": gid(1).rsplit("/", 1)[-1], "member_no": sg(1), "customer_ref": self.ledger.ref("c", gid(1)),
                                   "member_ref": self.ledger.ref("m", sg(1))}])
        self.now += MIN
        self.by_hand(apply=True)
        self.assertEqual(self.gone(), self.named(1))

    def test_a_line_that_cannot_be_kept_stops_the_look_and_is_tried_again(self):
        self.delete(sg(1))
        with base.mock.patch.object(sync.SyncLedger, "keep_gone_members", side_effect=dl.DirectLocalError("missed_matches_unreadable")):
            self.assertIn(NOT_COMPLETE, self.at(5)["alerts"])
        self.at(5, 15, days=0)
        self.assertEqual(self.gone(), self.named(1))

    def test_the_lines_are_never_changed_or_deleted(self):
        self.delete(sg(1))
        self.at(5)
        self.ledger.dismiss_missed_match(self.gone_ref(1), apply=True)
        with contextlib.closing(sqlite3.connect(self.temp / sync.MISSED_MATCHES_FILE)) as conn:
            for statement in ("UPDATE gone_member_cases SET member_no = 'x'", "DELETE FROM gone_member_cases",
                              "UPDATE gone_member_closures SET closed_at = 'x'", "DELETE FROM gone_member_closures"):
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute(statement)


class LinkedPairTests(EverybodyTestCase):
    """#268 rows 185 and 91 (owner INT-AUT268-059): the same morning look compares the pairs that are linked."""

    NAME = {"first_name": "Bravo", "last_name": "Other"}

    def linked(self, n: int, *, code="initial_link_member_no", origin="matched", online=None, **shop) -> None:
        """Customer n linked to a member by an older rule; the two are one person but for these fields."""

        self.account(n, **{"phone": plus(sg(n)), **(online or {})})
        number = shop.pop("member_no", sg(n))
        self.member(number, **{"email_address": em(n), **shop})
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(n), number, origin, code)

    def listed(self) -> dict:
        report = sync.linked_pairs_report(self.temp, base.make_config(**self.settings()), claims=self.claims())
        self.assert_no_pii(report)
        return report

    def told(self) -> dict[str, list[str]]:
        """The pairs to look at: the customer's last 3 digits to what differs."""

        return {pair["customer_masked"][-3:]: pair["differs"] for pair in self.listed()["pairs"]}

    def look_at(self, n: int, member_no: str, *, apply=True) -> dict:
        return self.ledger.look_at_pair(**self.refs(n, member_no), apply=apply)

    def test_what_is_told_of_a_linked_pair_and_what_is_not(self):
        import_made = {"code": "bf2_created", "origin": "created_in_shopify"}
        hand, by_rule = {"code": sync.LINK_PAIR_CODE}, {"code": RULE}
        cases = [("all the same", {}, None),
                 ("another mobile", {"online": {"phone": plus(sg(30))}}, ["phone"]),
                 ("one digit of the mobile is wrong", {"online": {"phone": plus(sg(1)[:-1] + "9")}}, ["phone"]),
                 ("another email", {"email_address": "other@example.com"}, ["email"]),
                 ("both", {"online": {"phone": plus(sg(30))}, "email_address": "other@example.com"}, ["phone", "email"]),
                 ("two addresses in the shop's email box", {"email_address": f"{em(1)}; other@example.com"}, ["email"]),
                 ("the mobile is in the box, the number is a code", {"member_no": NO_PHONE, "phone": plus(sg(1))}, None),
                 ("no mobile online", {"online": {"phone": None}}, None),
                 ("no email in the shop", {"email_address": None}, None),
                 ("inactive in the shop", {"is_active": "F"}, None),
                 ("both facts the same, another name", {"online": self.NAME}, None),
                 ("another name on the same mobile only", {"online": self.NAME, "email_address": None}, ["name"]),
                 ("no name on the same email only", {"online": {"phone": None}, "name": None}, ["name"]),
                 ("another birth month on the same mobile only", {"online": {"birthday_value": "05"}, "email_address": None, "dob": "1990-06-17"}, ["birthday"]),
                 ("nothing the same to go by", {"online": {"phone": None}, "email_address": None}, ["nothing_same"]),
                 ("linked by a person, nothing the same to go by", {**hand, "online": {"phone": None}, "email_address": None}, ["nothing_same"]),
                 ("linked by a person, another name", {**hand, "online": self.NAME, "email_address": None}, None),
                 ("linked by a person, another mobile", {**hand, "online": {"phone": plus(sg(30))}}, ["phone"]),
                 ("linked by today's rule, renamed since", {**by_rule, "online": self.NAME, "email_address": None}, None),
                 ("linked by today's rule, another email since", {**by_rule, "email_address": "other@example.com"}, ["email"]),
                 ("made by the import, renamed online", {**import_made, "online": self.NAME, "email_address": None}, None),
                 ("made by the import, another mobile online", {**import_made, "online": {"phone": plus(sg(30))}}, ["phone"])]
        for label, fields, differs in cases:
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.linked(1, **fields)
                links, before = self.in_use(), (dict(self.shopify.customers), list(self.ac2.members))
                result = self.at(5)
                self.assertEqual(self.told(), {gid(1)[-3:]: differs} if differs else {})
                self.assertEqual((self.in_use(), self.open(), result["alerts"], result["counts"]["linked_pairs_compared"]), (links, set(), [], 1))
                self.assertEqual((self.shopify.customers, self.ac2.members), before)  # nothing is changed by itself
                self.assert_nothing_made()

    def test_a_misspelt_email_domain_is_counted_and_not_told(self):
        """INT-AUT268-051: those stay as they are."""

        for shop, online, differs in (("exmaple.com", "example.com", None), ("example.con", "example.com", None), ("example.co", "example.com", None),
                                      ("example.org", "example.com", ["email"]), ("ymail.com", "gmail.com", ["email"]), (None, "example.com", ["email"])):
            shop, online = "alpha@" + shop if shop else "alpah@" + online, "alpha@" + online  # None: the name before the @ is misspelt
            with self.subTest(shop):
                self.tearDown()
                self.setUp()
                self.linked(1, email_address=shop, online={"email": online})
                self.at(5)
                self.assertEqual((self.told(), self.listed()["misspelt_domains"]), ({gid(1)[-3:]: differs} if differs else {}, 0 if differs else 1))

    def test_an_earlier_link_that_another_record_fits_too_is_told(self):
        """Row 91: today's rule asks when two fit. Not about both facts the same beside one doubt."""

        for email, told in ((None, {gid(1)[-3:]: ["second_person"]}), (em(1), {})):
            with self.subTest(email=email):
                self.tearDown()
                self.setUp()
                self.linked(1, email_address=email)
                self.member(NO_PHONE, "BRAVO OTHER", phone=plus(sg(1)))
                self.at(5)
                self.assertEqual(self.told(), told)

    def test_another_record_that_fits_too_is_not_told_of_a_link_that_was_decided(self):
        for label, made in (("by a person", {"code": sync.LINK_PAIR_CODE}), ("by today's rule", {"code": RULE}),
                            ("by the import", {"code": "bf2_created", "origin": "created_in_shopify"})):
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.linked(1, email_address=None, **made)
                self.member(NO_PHONE, "BRAVO OTHER", phone=plus(sg(1)))
                self.assertEqual((self.at(5)["counts"]["linked_pairs_compared"], self.told()), (1, {}))

    def test_a_pair_that_was_looked_at_comes_back_only_with_other_details(self):
        self.linked(1, online={"phone": plus(sg(30))})
        self.linked(2, email_address="other@example.com")
        self.at(5)
        dry = self.look_at(1, sg(1), apply=False)
        self.assertEqual((dry["result"], sorted(self.told())), ("would_leave", [gid(1)[-3:], gid(2)[-3:]]))
        done = self.look_at(1, sg(1))
        self.assertEqual((done["result"], list(self.told()), self.listed()["looked_at"]), ("left", [gid(2)[-3:]], 1))
        self.assert_no_pii(done)
        for _ in range(2):
            self.at(5)
            self.assertEqual(list(self.told()), [gid(2)[-3:]])
        for label, change in (("another mobile online", lambda: self.change(1, phone=plus(sg(31)))), ("a new name in the shop", lambda: self.shop(sg(1), name="CHARLIE")),
                              ("another email online", lambda: self.change(1, email="new@example.com")),
                              ("another birth month online", lambda: self.change(1, birthday_value="05")),
                              ("a birthday in the shop", lambda: self.shop(sg(1), dob="1990-06-17")),
                              ("a second address in the shop's email box", lambda: self.shop(sg(1), email_address=f"{em(1)}; second@example.com")),
                              ("another second address", lambda: self.shop(sg(1), email_address=f"{em(1)}; third@example.com"))):
            with self.subTest(label):
                change()
                self.at(5)
                self.assertIn(gid(1)[-3:], self.told())
                self.look_at(1, sg(1))
                self.assertNotIn(gid(1)[-3:], self.told())
        self.change(1, phone=plus(sg(1)), email=em(1))  # corrected: nothing to tell
        self.shop(sg(1), email_address=em(1))
        self.at(5)
        self.assertEqual((list(self.told()), self.listed()["looked_at"]), ([gid(2)[-3:]], 0))

    def test_a_change_nobody_compares_does_not_bring_it_back(self):
        self.linked(1, online={"phone": plus(sg(30))})
        self.at(5)
        self.look_at(1, sg(1))
        self.shop(sg(1), is_active="F", member_type="MEMBER")
        self.change(1, tags=("vip",), updated_at=self.now)
        self.at(5)
        self.assertEqual(self.told(), {})

    def test_what_cannot_be_looked_at_is_refused(self):
        self.linked(1, online={"phone": plus(sg(30))})
        self.linked(2)
        self.assertEqual(self.code(lambda: self.look_at(1, sg(1))), "linked_pairs_not_compared")
        self.at(5)
        for label, call, code in (("a pair with nothing to tell", lambda: self.look_at(2, sg(2)), "linked_pair_not_listed"),
                                  ("two halves of two pairs", lambda: self.look_at(1, sg(2)), "linked_pair_not_listed"),
                                  ("no ref", lambda: self.ledger.look_at_pair(customer_ref="c-1", member_ref="m-1", apply=True), "linked_pair_ref_invalid")):
            with self.subTest(label):
                self.assertEqual(self.code(call), code)
        self.look_at(1, sg(1))
        self.assertEqual(self.look_at(1, sg(1))["result"], "left_already")
        with self.ledger._missed_matches(create=False) as conn:
            for statement in ("UPDATE looked_at SET looked_at = 'x'", "DELETE FROM looked_at"):
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(statement)

    def test_a_pair_taken_apart_after_the_look_is_not_told(self):
        self.linked(1, online={"phone": plus(sg(30))})
        self.at(5)
        self.undo_pair(1, sg(1))
        self.assertEqual(self.told(), {})
        self.at(5)
        self.assertEqual(self.told(), {})

    def test_a_link_of_the_member_core_is_compared_and_a_pair_in_both_ledgers_once(self):
        self.CLAIMS = ((gid(1), sg(1)), (gid(2), sg(2)))
        self.addCleanup(self.__dict__.pop, "CLAIMS", None)
        self.tearDown()
        self.setUp()
        for n in (1, 2):
            self.account(n, phone=plus(sg(30 + n)))
            self.member(sg(n), email_address=em(n))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(2), sg(2), "matched", "test_link")
        result = self.at(5)
        self.assertEqual((self.told(), result["counts"]["linked_pairs_compared"]), ({gid(1)[-3:]: ["phone"], gid(2)[-3:]: ["phone"]}, 2))

    def test_a_comparison_that_fails_changes_nothing_else_and_leaves_the_old_list(self):
        self.linked(1, online={"phone": plus(sg(30))})
        self.at(5)
        before = self.listed()
        self.account(4, phone=plus(sg(4)))
        self.member(sg(4), email_address=em(4))
        for error in (ValueError("made up"), dl.DirectLocalError("made_up"), sqlite3.OperationalError("made up")):
            with self.subTest(type(error).__name__), base.mock.patch.object(match, "linked_pair_differs", side_effect=error):
                result = self.at(5)
                self.assertEqual((self.in_use().get(gid(4)), result["counts"]["match_everybody_done"], result["counts"]["linked_pairs_comparison_failed"]), (sg(4), 1, 1))
                self.assertEqual((result["alerts"], self.listed()), ([], before))  # its age tells the weekly job
        self.at(5)
        self.assertGreater(self.listed()["compared_at"], before["compared_at"])

    def test_a_ledger_that_refuses_the_list_does_not_stop_the_look(self):
        self.linked(1, online={"phone": plus(sg(30))})
        self.at(5)
        before = self.listed()
        self.account(4, phone=plus(sg(4)))
        self.member(sg(4), email_address=em(4))
        self.ledger.conn.execute("CREATE TEMP TRIGGER refuse_the_list BEFORE INSERT ON main.watermarks "
                                 f"WHEN NEW.name = '{sync.PAIRS_COMPARED_MARK}' BEGIN SELECT RAISE(ABORT, 'made up'); END")
        result = self.at(5)
        self.assertEqual((self.in_use().get(gid(4)), result["counts"]["match_everybody_done"], result["counts"]["linked_pairs_comparison_failed"]), (sg(4), 1, 1))
        self.assertEqual((result["alerts"], self.listed()), ([], before))
        self.ledger.conn.execute("DROP TRIGGER refuse_the_list")
        self.at(5)
        self.assertGreater(self.listed()["compared_at"], before["compared_at"])

    def test_no_comparison_on_part_of_a_list(self):
        self.linked(1, online={"phone": plus(sg(30))})
        self.shopify.full_read_error = direct.ShopifyDirectError("shopify_transport_failed")
        self.at(5)
        self.assertEqual((self.listed()["compared_at"], self.listed()["pairs"]), (None, []))

    def test_the_look_by_hand_counts_them_and_puts_them_on_its_private_list(self):
        self.linked(1, online={"phone": plus(sg(30))})
        dry = self.by_hand()
        self.assertEqual((dry["linked_pairs_to_look_at"], self.listed()["compared_at"]), (1, None))
        listed, = json.loads((self.temp / sync.IMPORT_REPORT_DIR / dry["list_file"]).read_text(encoding="utf-8"))["linked_pairs"]
        self.assertEqual((listed["customer_id"], listed["member_no"], listed["differs"]), (gid(1).rsplit("/", 1)[-1], sg(1), ["phone"]))
        self.now += MIN
        self.by_hand(apply=True)
        self.assertEqual(self.told(), {gid(1)[-3:]: ["phone"]})
        self.look_at(1, sg(1))
        self.now += MIN
        self.assertEqual(self.by_hand()["linked_pairs_to_look_at"], 0)

    def test_the_two_commands(self):
        self.linked(1, online={"phone": plus(sg(30))})
        self.at(5)
        refs = self.refs(1, sg(1))
        path = self.temp / "config.json"
        path.write_text(json.dumps(base.config_value(**self.settings(state_root=str(self.temp)))), encoding="utf-8")
        self.ledger.close()
        real = sync.SyncLedger

        def command(*args):
            out = io.StringIO()
            with base.mock.patch.object(sync, "_state_root", lambda config: self.temp), base.mock.patch.object(dl, "validate_state_root", Path), \
                    base.mock.patch.object(dl, "verify_private_state", lambda root: None), \
                    base.mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("no login")), \
                    base.mock.patch.object(sync, "build_read_only_shopify", side_effect=AssertionError("no login")), \
                    base.mock.patch.object(sync, "SyncLedger", lambda root: real(root, clock=lambda: self.now, check_custody=False)), contextlib.redirect_stdout(out):
                code = sync.main([*args, "--config", str(path)])
            return code, json.loads(out.getvalue())
        try:
            code, listed = command("linked-pairs")
            self.assertEqual((code, listed["to_look_at"], listed["pairs"][0]["customer_ref"], listed["pairs"][0]["member_ref"]), (0, 1, *refs.values()))
            both = ("--customer-ref", refs["customer_ref"], "--member-ref", refs["member_ref"])
            self.assertEqual(command("looked-at", *both)[1]["result"], "would_leave")
            self.assertEqual(command("looked-at", *both, "--apply")[1]["result"], "left")
            self.assertEqual(command("linked-pairs")[1]["to_look_at"], 0)
            self.assertEqual(command("looked-at", "--apply"), (2, {"status": "refused", "code": "linked_pair_ref_invalid"}))
        finally:
            self.ledger = real(self.temp, clock=lambda: self.now, check_custody=False)


class NoSecondMemberTests(EverybodyTestCase):
    """The 06:00 create waits for the look, and for the answer to its question."""

    def test_a_member_only_the_look_can_find_stops_the_create_while_the_question_is_open(self):
        odd = ODD
        for label, fields in (("active", {}), ("inactive", {"is_active": "F"})):
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.member(odd, **fields)
                self.sign_up(1)
                self.run_sync("shopify_to_ac2")
                for _ in range(2):
                    self.at(5)
                    self.at(6, days=0)
                    self.assertEqual((self.pending(1), {row[:2] for row in self.open()}), (WAITING, {(gid(1), odd)}))
                    self.assert_nothing_made()
                self.not_same(1, odd)
                self.at(6)
                # Row 118: another person's, but with this sign-up's mobile: never a second member, staff are asked.
                self.assertEqual((self.pending(1), self.no_member_cases()), (NUMBER_TAKEN, [self.no_member(1, odd)]))
                self.assert_nothing_made()

    def test_no_second_member_with_a_mobile_only_the_look_can_read(self):
        """Row 118: called NOT SAME, or another person's by the rule and never asked."""

        half, rest = local(1)[:4], local(1)[4:]
        for typed in (f"{half}/{rest}", f"{half}\u2014{rest}", f"{half}*{rest}"):
            for box in (True, False):
                for asked in (True, False):
                    with self.subTest(typed=ascii(typed), box=box, asked=asked):
                        self.tearDown()
                        self.setUp()
                        number = NO_PHONE if box else typed
                        self.member(number, "ALPHA TESTER" if asked else "BRAVO OTHER", typed if box else None)
                        self.sign_up(1)
                        self.run_sync("shopify_to_ac2")
                        self.at(5)
                        self.assertEqual({row[:2] for row in self.open()}, {(gid(1), number)} if asked else set())
                        if asked:
                            self.not_same(1, number)
                        for hour, days in ((6, 1 if asked else 0), (6, 1), (7, 0)):
                            self.at(hour, days=days)
                            self.assertEqual((self.pending(1), self.no_member_cases()), (NUMBER_TAKEN, [self.no_member(1, number)]))
                        self.assert_nothing_made()

    def test_an_answer_given_after_the_mornings_look_counts_too(self):
        self.member(NO_PHONE, phone=ODD)
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.at(5)
        self.not_same(1, NO_PHONE)
        self.at(6, days=0)
        self.assert_nothing_made()
        self.at(6)
        self.assertEqual((self.pending(1), self.no_member_cases()), (NUMBER_TAKEN, [self.no_member(1, NO_PHONE)]))
        self.assert_nothing_made()

    def test_the_member_that_has_a_customer_is_named_before_one_that_has_none(self):
        self.member("M000111", "BRAVO OTHER", ODD)
        self.member(NO_PHONE, "BRAVO OTHER", ODD, email_address=em(33))
        self.account(33)
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(33), NO_PHONE, "matched", RULE)
        self.sign_up(1)
        self.at(5)
        self.at(6, days=0)
        self.assertEqual((self.pending(1), self.no_member_cases()), (("SKIPPED", "member_linked_to_other_customer"), [self.no_member(1, NO_PHONE)]))
        self.assert_nothing_made()

    def test_after_not_same_a_member_with_another_mobile_takes_nothing_from_a_sign_up(self):
        self.member(NO_PHONE, "BRAVO OTHER", local(9), email_address=em(1))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.at(5)
        self.assertEqual({row[:2] for row in self.open()}, {(gid(1), NO_PHONE)})
        self.not_same(1, NO_PHONE)
        self.at(6)
        self.assertEqual(self.in_use(), {gid(1): sg(1)})

    def test_a_list_that_was_not_read_to_its_end_decides_nothing_and_makes_nobody(self):
        def slow(engine):
            ticks = iter(range(0, 100_000, sync.LOOK_SECONDS // 2))
            engine.everybody.timer = lambda: next(ticks)

        def shopify_fails(engine):
            self.shopify.full_read_error = direct.ShopifyDirectError("shopify_transport_failed")

        def autocount_fails(engine):
            self.ac2.scan_error = True

        def autocount_is_empty(engine):
            engine.ac2.member_scan = lambda after: []

        def shopify_is_empty(engine):
            self.shopify.all_customers = lambda birthday, *, seconds: []

        cases = [("a page of online customers", shopify_fails, "shopify_transport_failed"), ("a page of members", autocount_fails, "bridge_read_timeout"),
                 ("the time limit", slow, "match_everybody_time_limit"), ("no member at all", autocount_is_empty, "match_everybody_list_empty"),
                 ("no customer at all", shopify_is_empty, "match_everybody_list_empty")]
        for label, spoil, why in cases:
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.member(sg(1), email_address=em(1))
                self.account(1)
                self.member(sg(2), "BRAVO OTHER")
                self.account(2)
                self.sign_up(3)  # nobody fits: a member at 06:00
                self.run_sync("shopify_to_ac2")
                real, alerts = self.engine, []

                def spoiled(**settings):
                    engine = real(**settings)
                    spoil(engine)
                    return engine

                self.engine = spoiled
                for hour, days in ((5, 1), (6, 0), (7, 0)):
                    result = self.at(hour, days=days)
                    alerts += result["alerts"]
                    self.assertEqual(result["counts"]["match_everybody_stopped_by_" + why[:36]], 1)
                self.assertEqual((self.in_use(), self.open(), self.pending(3), alerts), ({}, set(), LOOK_WAITS, [NOT_COMPLETE] * 3))
                self.assert_nothing_made()
                self.engine = real
                self.ac2.scan_error, self.shopify.full_read_error = False, None
                self.ac2.__dict__.pop("member_scan", None)
                self.shopify.__dict__.pop("all_customers", None)
                self.at(7, 15, days=0)  # tried again at the next run
                self.assertEqual((self.in_use(), {row[:2] for row in self.open()}), ({gid(1): sg(1), gid(3): sg(3)}, {(gid(2), sg(2))}))

    def test_a_create_that_would_not_wait_for_the_morning_waits_for_the_look(self):
        settings = {"immediate_create_enabled": True}
        self.sign_up(1)
        self.later(15 * MIN, **settings)
        self.assertEqual(self.pending(1), LOOK_WAITS)
        self.assert_nothing_made()
        self.at(5, **settings)
        self.assertEqual(self.in_use(), {gid(1): sg(1)})

    def test_a_sign_up_made_while_the_lists_are_read_waits_for_the_next_look(self):
        settings, real = {"immediate_create_enabled": True}, self.shopify.all_customers

        def slow(*args, **kwargs):
            customers = real(*args, **kwargs)
            self.now += MIN
            self.member(ODD)
            self.signed_up_now(1)
            self.now += MIN
            return customers

        self.account(88)
        with base.mock.patch.object(self.shopify, "all_customers", slow):
            self.at(5, **settings)
        self.assertEqual(self.pending(1), LOOK_WAITS)
        self.at(12, days=0, **settings)
        self.assertEqual(self.pending(1), LOOK_WAITS)
        self.at(5, **settings)
        self.assertEqual((self.pending(1), {row[:2] for row in self.open()}), (WAITING, {(gid(1), ODD)}))
        self.assert_nothing_made()

    def test_a_sign_up_that_the_looks_own_run_is_the_first_to_see_waits_like_the_others(self):
        def inactive(world):
            world.member(ODD, is_active="F")

        def too_many(world):
            world.member(NO_PHONE, phone=ODD.replace("*", chr(0xA0)))
            for n in range(100, 120):
                world.member(f"65810{n:05d}", email_address=em(n))
                world.account(n, phone=f"+65810{n:05d}")

        def open_write(world):
            world.member(NO_PHONE, phone=ODD.replace("*", chr(0xA0)))
            world.open_write(member_no=NO_PHONE)

        asked = (WAITING, {(gid(1), ODD)})
        for label, records, wanted in (("an inactive record", inactive, asked), ("more links than a day takes", too_many, (LOOK_WAITS, set())),
                                       ("an unfinished write", open_write, (LOOK_WAITS, set()))):
            for when, tag_late in (("the sync was off for days", False), ("signed up at 04:50", False), ("the tag came after the list was read", True), ("the sync was off, no sign-up time", False)):
                with self.subTest(label, when=when):
                    self.tearDown()
                    self.setUp()
                    records(self)
                    real = self.shopify.all_customers
                    if when.startswith("the sync"):
                        self.sign_up(1)
                        if when.endswith("no sign-up time"):
                            self.change(1, registration_at=None, registration_value=None)  # its account's own time counts, after an hour
                        self.now += timedelta(days=2)
                    else:
                        self.now = self.now.astimezone(sync.SGT).replace(hour=4, minute=50) + timedelta(days=1)
                        self.signed_up_now(1)
                    if tag_late:
                        self.shopify.all_customers = lambda *a, **k: [replace(c, tags=()) for c in real(*a, **k)]
                    for hour, minute in ((5, 0), (5, 15), (6, 30)):
                        self.at(hour, minute, days=int(when.startswith("the sync") and (hour, minute) == (5, 0)), immediate_create_enabled=True)
                    self.assertEqual((self.pending(1), {row[:2] for row in self.open()}), wanted)
                    self.assert_nothing_made()

    def test_a_sign_up_the_look_did_not_take_as_one_waits_for_the_next_look(self):
        """Row 114: the tag came after the list was read, and the sign-up time never came."""

        now = {"immediate_create_enabled": True}
        self.account(88)
        real = self.shopify.all_customers
        self.now = self.now.astimezone(sync.SGT).replace(hour=4, minute=50) + timedelta(days=1)
        self.signed_up_now(1)
        self.change(1, registration_at=None, registration_value=None)
        self.signed_up_now(2)  # an ordinary one: covered by this look
        self.shopify.all_customers = lambda *a, **k: [replace(c, tags=()) if c.gid == gid(1) else c for c in real(*a, **k)]
        for hour, minute in ((5, 0), (6, 30)):
            self.at(hour, minute, days=0, **now)
        self.assertEqual((self.pending(1), self.in_use()), (LOOK_WAITS, {gid(2): sg(2)}))
        self.shopify.all_customers = real
        self.at(5, **now)
        self.at(6, 30, days=0, **now)
        self.assertEqual(self.in_use(), {gid(1): sg(1), gid(2): sg(2)})

    def test_a_mobile_on_a_linked_member_that_only_the_look_can_read_gets_no_second_member(self):
        """Row 110: as for a mobile every run can read, whatever the name."""

        half, rest = local(1)[:4], local(1)[4:]
        for typed in (f"{half}/{rest}", f"{half}\u2014{rest}", f"{half}*{rest}"):
            for box in (True, False):
                for name in ("ALPHA TESTER", "BRAVO OTHER"):
                    with self.subTest(typed=ascii(typed), box=box, name=name):
                        self.tearDown()
                        self.setUp()
                        number = NO_PHONE if box else typed
                        self.member(number, name, typed if box else None, email_address=em(33))
                        self.account(33)
                        with self.ledger.tx() as conn:
                            self.ledger.add_link(conn, gid(33), number, "matched", RULE)
                        self.sign_up(1)
                        for _ in range(2):
                            self.at(5)
                            self.at(6, days=0)
                        self.assert_nothing_made()
                        self.assertEqual((self.pending(1), self.no_member_cases()),
                                         (("SKIPPED", "member_linked_to_other_customer"), [self.no_member(1, number)]))

    def test_a_member_this_very_look_links_counts_too(self):
        self.member(NO_PHONE, "BRAVO OTHER", ODD, email_address=em(33))
        self.account(33, phone=None, **OTHER_NAME)
        self.sign_up(1)
        self.at(5)
        self.at(6, days=0)
        self.assertEqual((self.in_use(), self.pending(1)), ({gid(33): NO_PHONE}, ("SKIPPED", "member_linked_to_other_customer")))
        self.assert_nothing_made()

    def test_a_linked_member_with_almost_the_same_number_takes_nothing_from_a_sign_up(self):
        self.member(NO_PHONE, "BRAVO OTHER", local(1)[:-1] + "9", email_address=em(33))
        self.account(33, phone=None, **OTHER_NAME)
        self.sign_up(1)
        self.at(5)
        self.at(6, days=0)
        self.assertEqual(self.in_use(), {gid(33): NO_PHONE, gid(1): sg(1)})

    def test_a_number_on_two_records_that_only_the_look_finds_holds_the_sign_up(self):
        for label, seen_before, name in (("seen by an earlier run", True, "ALPHA TESTER"), ("first seen by this run", False, "ALPHA TESTER"),
                                         ("another name", True, "BRAVO OTHER")):
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                for number in ("m000777", "M000777"):
                    self.member(number, name, phone=ODD)
                self.sign_up(1)
                self.sign_up(33)  # nobody fits
                if seen_before:
                    self.run_sync("shopify_to_ac2")
                result = self.at(5, days=2)
                self.at(6, days=0)
                self.assertEqual((self.pending(1), self.in_use(), result["alerts"].count(TWO_RECORDS)), (LOOK_WAITS, {gid(33): sg(33)}, 1))
                self.shop("m000777", member_no="M000778", mobile_phone=None)  # staff corrected the two
                self.shop("M000777", mobile_phone=None)
                self.at(6)
                self.assertEqual(self.in_use(), {gid(1): sg(1), gid(33): sg(33)})

    def test_the_look_of_an_earlier_morning_is_not_enough(self):
        odd = ODD
        self.member(odd)
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.at(5)
        self.not_same(1, odd)
        self.shopify.full_read_error = direct.ShopifyDirectError("shopify_transport_failed")
        self.at(6)
        self.assertEqual(self.pending(1), LOOK_WAITS)
        self.assert_nothing_made()
        self.shopify.full_read_error = None
        self.at(6, 15, days=0)
        self.assertEqual(self.pending(1), NUMBER_TAKEN)

    def test_a_sign_up_the_look_links_is_closed(self):
        self.sign_up(1)
        self.change(1, phone=None)
        self.run_sync("shopify_to_ac2", ac2_create_without_phone=False)
        self.at(6, ac2_create_without_phone=False)
        self.assertEqual(self.pending(1), ("SKIPPED", "no_phone_sign_up_needs_staff"))
        self.member(sg(1), email_address=em(1))
        self.at(5)
        self.assertEqual((self.in_use(), self.pending(1)), ({gid(1): sg(1)}, ("DONE", RULE)))

    def test_a_sure_pair_that_was_not_linked_yet_makes_no_second_member(self):
        def too_many(world):
            for n in range(100, 120):
                world.member(f"65810{n:05d}", email_address=em(n))
                world.account(n, phone=f"+65810{n:05d}")

        for label, hold in (("an unfinished write", lambda world: world.open_write(member_no=NO_PHONE)), ("more links than a day takes", too_many)):
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.member(NO_PHONE, phone=local(1)[:4] + chr(0xA0) + local(1)[4:])  # AutoCount's search does not find a no-break space
                self.sign_up(1)
                self.run_sync("shopify_to_ac2")
                hold(self)
                for hour, days in ((5, 1), (6, 0), (7, 0)):
                    self.at(hour, days=days)
                self.assertEqual((self.in_use(), self.pending(1)), ({}, LOOK_WAITS))
                self.assert_nothing_made()

    def test_a_look_that_never_came_back_leaves_the_next_runs_their_turn(self):
        self.member(sg(1), email_address=em(1))
        self.account(1)
        with base.mock.patch.object(sync.EverybodyLook, "read", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):  # the wrapper stopped the run
                self.at(5)
        result = self.at(5, 15, days=0)
        self.assertEqual((result["counts"]["match_everybody_rests"], self.shopify.full_reads, self.in_use()), (1, [], {}))
        self.at(6, 0, days=0)
        self.assertEqual(self.in_use(), {gid(1): sg(1)})


class AlertTests(EverybodyTestCase):
    """The alert wrapper sends each code once a day and tries again after a failed post: every run of that day has to say it."""

    def setUp(self):
        super().setUp()
        self.sent: list[str] = []

    def emailed(self, result: dict, *, posted: bool = True) -> list[str]:
        """What the wrapper sends for this run; a failed post marks nothing sent."""

        new = sync_alert.not_yet_sent(sync_alert.judge_run(3 if result["alerts"] else 0, result), self.sent)
        if posted:
            self.sent += [key for code, detail in new.items() for key in sync_alert.dedupe_keys(code, detail)]
        return new.get("alert_unexpected", [])

    def crowd(self) -> None:
        for n in range(100, 121):
            self.member(f"65810{n:05d}", email_address=em(n))
            self.account(n, phone=f"+65810{n:05d}")

    def two_records(self) -> None:
        self.member("m000777")
        self.member("M000777")

    def list_fails(self) -> None:
        self.shopify.full_read_error = direct.ShopifyDirectError("shopify_transport_failed")

    def test_an_alert_whose_email_failed_goes_out_with_a_later_run_of_that_day(self):
        for code, spoil in ((TOO_MANY, self.crowd), (TWO_RECORDS, self.two_records), (NO_FIRST, self.no_first_look), (NOT_COMPLETE, self.list_fails)):
            with self.subTest(code):
                self.tearDown()
                self.setUp()
                self.account(9)
                spoil()
                self.assertEqual(self.emailed(self.at(5), posted=False), [code])
                self.assertEqual(self.emailed(self.at(5, 15, days=0)), [code])
                self.assertEqual(self.emailed(self.at(5, 30, days=0)), [])
                self.sent = []  # a new day; an alert of yesterday's look is not told again before today's
                self.assertEqual(self.emailed(self.at(0, 15)), [] if code in (TOO_MANY, TWO_RECORDS) else [code])

    def test_the_morning_alert_is_said_until_midnight_in_singapore(self):
        self.two_records()
        self.account(9)
        self.assertEqual(self.at(5)["alerts"], [TWO_RECORDS])
        for hour, minute in ((7, 45), (8, 0), (8, 15), (23, 45)):  # at 08:00 a new day begins in UTC, not here
            with self.subTest(f"{hour:02d}:{minute:02d}"):
                self.assertEqual(self.at(hour, minute, days=0)["alerts"], [TWO_RECORDS])

    def test_two_alerts_of_the_look_on_one_day_are_both_told(self):
        self.crowd()
        self.two_records()
        self.list_fails()
        self.assertEqual(self.emailed(self.at(5)), [NOT_COMPLETE])
        self.shopify.full_read_error = None
        self.assertEqual(self.emailed(self.at(5, 15, days=0), posted=False), sorted([TOO_MANY, TWO_RECORDS]))
        self.assertEqual(self.emailed(self.at(5, 30, days=0)), sorted([TOO_MANY, TWO_RECORDS]))

    def test_an_alert_ends_with_the_look_by_hand_that_solved_it(self):
        self.crowd()
        self.assertEqual(self.at(5)["alerts"], [TOO_MANY])
        self.now += MIN
        self.assertEqual(self.by_hand(apply=True, max_links=21)["result"], "done")
        self.assertEqual(self.at(5, 30, days=0)["alerts"], [])


class LimitTests(EverybodyTestCase):
    @staticmethod
    def number(n: int) -> str:
        return f"65810{n:05d}"  # made up; ``sg`` has only 99

    def crowd(self, first: int, count: int) -> None:
        for n in range(first, first + count):
            self.member(self.number(n), f"ALPHA N{n}", email_address=em(n))
            self.account(n, phone=plus(self.number(n)))

    def test_twenty_links_a_day_and_none_of_more(self):
        self.crowd(100, 20)
        self.assertEqual((self.at(5)["counts"][RULE], len(self.in_use())), (20, 20))
        self.crowd(200, 21)
        self.member(sg(1), "BRAVO OTHER")
        self.account(1)
        self.sign_up(2)
        self.run_sync("shopify_to_ac2")
        for _ in range(2):
            result = self.at(5)
            self.assertEqual(len([m for m in self.in_use().values() if m != sg(2)]), 20)
            self.assertIn("match_everybody_too_many_links", result["alerts"])
            self.assertEqual({row[:2] for row in self.open()}, {(gid(1), sg(1))})  # a question is no link
            self.assert_no_pii(result)
        self.assertEqual(self.by_hand(apply=True, max_links=20)["result"], "too_many_links")
        self.now += MIN
        self.assertEqual(self.by_hand(apply=True, max_links=21)["result"], "done")
        self.assertEqual(self.in_use()[gid(220)], self.number(220))

    def test_every_link_of_a_look_or_none(self):
        self.crowd(100, 3)
        real = sync.SyncLedger.add_link

        def stops_at_the_third(ledger, conn, customer, *rest):
            if customer == gid(102):
                raise sync.sqlite3.OperationalError("disk I/O error")
            return real(ledger, conn, customer, *rest)

        with base.mock.patch.object(sync.SyncLedger, "add_link", stops_at_the_third):
            self.assertEqual(self.at(5)["alerts"], [NOT_COMPLETE])
        self.assertEqual(self.in_use(), {})
        self.at(5, 15, days=0)
        self.assertEqual(len(self.in_use()), 3)

    def test_a_question_that_cannot_be_kept_stops_the_links_too(self):
        self.crowd(100, 1)
        self.member(sg(1), "BRAVO OTHER")
        self.account(1)
        with self.unkept():
            self.assertEqual(self.at(5)["alerts"], [NOT_COMPLETE])
        self.assertEqual(self.in_use(), {})
        self.at(5, 15, days=0)
        self.assertEqual((self.in_use(), {row[:2] for row in self.open()}), ({gid(100): self.number(100)}, {(gid(1), sg(1))}))


class LinkedRecordTests(EverybodyTestCase):
    """A link that is there is never touched. When its record is gone, inactive or one we made, a new match is a question."""

    def linked(self, n=1, number=None, origin="matched"):
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(n), number or sg(n), origin, "test_link")

    def test_the_linked_shop_record_is_inactive_or_has_another_number_now(self):
        cases = [("another number", lambda: self.shop(sg(1), member_no=sg(30), mobile_phone=None), sg(30)),
                 ("inactive, a second record", lambda: (self.shop(sg(1), is_active="F"), self.member(NO_PHONE, phone=plus(sg(1)), email_address=em(1))), NO_PHONE)]
        for label, change, number in cases:
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.member(sg(1), email_address=em(1))
                self.account(1)
                self.linked()
                self.at(5)
                self.assertEqual(self.open(), set())
                change()
                for _ in range(2):
                    self.at(5)
                    self.assertEqual((self.in_use(), self.open()), ({gid(1): sg(1)}, {(gid(1), number, "match_linked_record_gone")}))

    def test_an_inactive_linked_record_alone_is_no_question(self):
        self.member(sg(1), email_address=em(1), is_active="F")
        self.account(1)
        self.linked()
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({gid(1): sg(1)}, set()))

    def test_the_online_account_of_a_linked_member_was_deleted(self):
        self.member(sg(1), email_address=em(1))
        self.linked(9, sg(1))
        self.account(1)
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({gid(9): sg(1)}, {(gid(1), sg(1), "match_linked_record_gone")}))

    def test_a_linked_record_whose_number_is_on_two_records_is_not_gone(self):
        self.member("M000777", email_address=em(1))
        self.account(1)
        self.linked(1, "M000777")
        self.member("m000777", "BRAVO OTHER")
        self.member(sg(1))
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({gid(1): "M000777"}, set()))

    def test_the_last_reason_about_the_link_is_the_one_shown(self):
        for code in ("match_second_candidate", "match_linked_record_gone", "match_record_ours"):
            self.now += MIN
            self.ledger.record_missed_match(gid(1), sg(1), code, signed_up=None, member_created=None, names_match=True)
        self.assertEqual({row[2] for row in self.open()}, {"match_record_ours"})

    def test_a_record_we_made_and_the_persons_own(self):
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.at(6)
        self.assertEqual(self.ledger.reader_link_for(gid=gid(1))["origin"], "created_in_ac2")
        self.member("M000124", phone=plus(sg(1)))
        self.at(5)
        self.assertEqual((self.in_use(), self.open()), ({gid(1): sg(1)}, {(gid(1), "M000124", "match_record_ours")}))

    def test_a_pair_asked_before_is_asked_again_when_the_link_that_closed_it_is_to_a_record_that_is_gone(self):
        self.member(sg(1), email_address=em(1))
        self.member(sg(2), email_address=em(1))
        self.account(1, phone=None)
        self.at(5)
        self.assertEqual(self.open(), {(gid(1), number, "match_second_candidate") for number in (sg(1), sg(2))})
        self.assertEqual(self.link_pair(1, sg(1), apply=True)["result"], "linked")
        self.assertEqual((self.at(5)["alerts"], self.open()), ([], set()))
        self.shop(sg(1), is_active="F")
        self.at(5)
        wanted = {(gid(1), sg(2), "match_linked_record_gone")}
        self.assertEqual((self.open(), [case["code"] for case in self.report()["open"]]), (wanted, ["match_linked_record_gone"]))
        self.not_same(1, sg(2))
        self.at(5)
        self.assertEqual(self.open(), set())


class FirstLookTests(EverybodyTestCase):
    """The first look at everybody is made by hand: a dry run, then the questions as a list, not as emails."""

    def world(self) -> None:
        self.no_first_look()
        for n in (11, 22, 33, 44, 55):  # no two of these numbers are one digit apart
            self.member(sg(n), "BRAVO OTHER")
            self.account(n)
        self.member(sg(88), email_address=em(88))
        self.account(88)

    def test_until_then_no_run_looks_and_nobody_is_made_and_every_run_says_so(self):
        self.world()
        self.sign_up(99)
        self.run_sync("shopify_to_ac2")
        told = [self.at(hour, days=days)["alerts"] for hour, days in ((5, 1), (6, 0), (7, 0), (6, 1))]
        self.assertEqual(told, [[NO_FIRST]] * 4)
        self.assertEqual((self.shopify.full_reads, self.in_use(), self.open(), self.pending(99)), ([], {}, set(), LOOK_WAITS))
        self.assert_nothing_made()

    def test_a_dry_run_counts_and_lists_and_writes_nothing_else(self):
        self.world()
        before = list(self.ledger.conn.iterdump())
        ticks = iter((0.0, 1.0, 2.0, 60.0, 61.0, 61.4))
        result = self.by_hand(timer=lambda: next(ticks))
        self.assertEqual((list(self.ledger.conn.iterdump()), (self.temp / sync.MISSED_MATCHES_FILE).exists()), (before, False))
        wanted = {"status": "ok", "mode": "dry_run", "result": "would_do", "members_read": 7, "customers_read": 6, "links": 1, "max_links": 20, "questions": 5,
                  "questions_by_code": {"match_same_mobile_other_name": 5}, "first_look": True, "seconds": 61, "alerts": []}
        self.assertEqual({key: result[key] for key in wanted}, wanted)
        self.assert_no_pii(result)
        listed = json.loads((self.temp / sync.IMPORT_REPORT_DIR / result["list_file"]).read_text(encoding="utf-8"))
        self.assertEqual(([row["member_no"] for row in listed["links"]], len(listed["questions"])), ([sg(88)], 5))
        self.assertEqual({key: listed["links"][0][key] for key in ("customer_ref", "member_ref")}, self.refs(88))
        self.assertNotIn(em(88), json.dumps(listed))
        self.assertNotIn("Alpha", json.dumps(listed))

    def test_a_dry_run_works_before_the_switch_is_on(self):
        self.world()
        self.assertEqual(self.by_hand(match_rule_enabled=False)["links"], 1)

    def test_the_old_questions_are_counted_not_emailed_but_a_waiting_person_is(self):
        self.world()
        self.member(f"{local(66)[:4]}*{local(66)[4:]}")
        self.sign_up(66)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.by_hand(apply=True)["result"], "done")
        report = self.report()
        self.assertEqual((self.in_use(), report.get("backlog", 0), report["open_count"]), ({gid(88): sg(88)}, 5, 1))
        self.assertEqual(report["open"][0]["customer_masked"], sync.customer_masked(gid(66)))
        self.assertEqual(sync_alert.judge_missed_matches(report)["open_count"], 1)
        self.at(5)  # the next mornings neither ask again nor bring them back
        self.assertEqual((self.report().get("backlog", 0), self.report()["open_count"]), (5, 1))
        self.assertEqual(self.link_pair(11, sg(11), apply=True)["result"], "linked")  # an answer takes them as any question
        self.not_same(22, sg(22))
        self.assertEqual(self.report().get("backlog", 0), 3)

    def test_an_old_question_goes_in_the_email_once_the_person_signs_up(self):
        self.world()
        odd = f"{local(66)[:4]}*{local(66)[4:]}"
        self.member(odd)
        self.account(66)
        self.by_hand(apply=True)
        self.assertEqual((self.report().get("backlog", 0), self.report()["open_count"]), (6, 0))
        self.later(15 * MIN)
        self.sign_up(11)
        self.sign_up(66)  # only the look at everybody finds this one's member
        self.later(15 * MIN)
        self.assertEqual({row["customer_masked"] for row in self.report()["open"]}, {sync.customer_masked(gid(n)) for n in (11, 66)})
        self.assertEqual((self.pending(11), self.pending(66), self.report().get("backlog", 0)), (WAITING, WAITING, 4))

    def test_an_old_question_goes_in_the_email_once_its_member_is_keyed_again(self):
        self.world()
        self.member("M000555", "BRAVO OTHER", phone=plus(sg(11)))  # a second question about person 11
        self.by_hand(apply=True)
        self.assertEqual((self.report().get("backlog", 0), self.report()["open_count"]), (6, 0))
        self.ac2.members.remove(self.look_member(sg(11)))
        self.now += MIN
        self.till(sg(11), "BRAVO OTHER")
        self.later(15 * MIN)
        report = self.report()
        self.assertEqual([(case["customer_masked"], case["member_no_masked"]) for case in report["open"]],
                         [(sync.customer_masked(gid(11)), sync.member_no_masked(sg(11)))])
        self.assertEqual(report["backlog"], 5)  # the other member was not keyed again

    def test_an_old_question_that_cannot_be_moved_does_not_stop_the_run(self):
        for label, person in (("a member the sign-up itself leads to", 11), ("one that only the look finds", 66)):
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.world()
                self.member(f"{local(66)[:4]}*{local(66)[4:]}")
                self.account(66)
                self.by_hand(apply=True)
                self.later(15 * MIN)
                self.sign_up(person)
                self.sign_up(99)  # nobody fits; read after the other one
                with self.file_is_read_only():
                    result = self.later(15 * MIN)
                self.assertEqual((result["alerts"], self.pending(person)[0], self.pending(99)), (["missed_match_unrecorded"], "PENDING", ("PENDING", "waiting_for_staff")))
                self.assertEqual(self.report()["open_count"], 0)
                self.later(15 * MIN)  # tried again at the next run
                self.assertEqual((self.pending(person), self.report()["open_count"]), (WAITING, 1))
                self.assert_nothing_made()

    def test_a_sign_up_whose_old_question_cannot_be_written_gets_no_member_at_six(self):
        self.world()
        self.member(f"{local(66)[:4]}*{local(66)[4:]}")  # only the look finds this one
        self.account(66)
        self.by_hand(apply=True)
        self.later(15 * MIN)
        self.sign_up(66)
        self.sign_up(99)  # nobody fits: a member at 06:00
        with self.file_is_read_only():
            self.at(5)
            result = self.at(6, days=0)
        self.assertEqual((result["counts"].get("match_everybody_stopped_by_missed_matches_unreadable"), self.pending(66)), (None, ("PENDING", "missed_match_unrecorded")))
        self.assertEqual(self.in_use(), {gid(88): sg(88), gid(99): sg(99)})
        self.at(6, 15, days=0)  # the file can be written again
        self.assertEqual((self.pending(66), self.report()["open_count"], gid(66) in self.in_use()), (WAITING, 1, False))

    def test_a_person_who_signed_up_after_the_last_run_is_no_old_question(self):
        self.world()
        self.member(ODD)
        self.sign_up(1)
        self.by_hand(apply=True)
        self.assertEqual([case["customer_masked"] for case in self.report()["open"]], [sync.customer_masked(gid(1))])

    def test_a_later_look_by_hand_asks_as_usual(self):
        self.world()
        self.by_hand(apply=True)
        self.now += MIN
        self.member(sg(77), "BRAVO OTHER")
        self.account(77)
        self.assertEqual(self.by_hand(apply=True)["first_look"], False)
        self.assertEqual((self.report().get("backlog", 0), self.report()["open_count"]), (5, 1))

    def test_an_old_question_that_comes_up_for_a_new_reason_goes_in_the_email(self):
        self.no_first_look()
        self.member(sg(1), email_address=em(1))
        self.member(sg(22), email_address=em(1))
        self.account(1, phone=None)
        self.by_hand(apply=True)
        self.link_pair(1, sg(1), apply=True)
        self.assertEqual((self.report().get("backlog", 0), self.report()["open_count"]), (0, 0))
        self.shop(sg(1), is_active="F")
        self.at(5)
        self.assertEqual([case["code"] for case in self.report()["open"]], ["match_linked_record_gone"])

    def test_too_many_sure_pairs_write_nothing(self):
        self.world()
        before = list(self.ledger.conn.iterdump())
        self.assertEqual(self.by_hand(apply=True, max_links=0)["result"], "too_many_links")
        self.assertEqual((list(self.ledger.conn.iterdump()), self.open()), (before, set()))

    def test_refused_when_the_rule_is_not_ready(self):
        (self.core / sync.MEMBER_CORE_LEDGER_FILE).unlink()
        self.assertEqual(self.code(self.by_hand), "match_rule_not_ready_member_core_unreadable")

    def test_refused_before_the_existing_customers_were_linked(self):
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM watermarks WHERE name = ?", (sync.INITIAL_LINK_DONE_MARK,))
        self.assertEqual(self.code(self.by_hand), "initial_link_not_complete")


class SureBesideDoubtTests(EverybodyTestCase):
    """Row 102: a doubt beside a sure pair that nobody links yet is still asked."""

    def test_a_sign_up_with_the_members_second_mobile_is_asked(self):
        self.member(sg(1), phone=plus(sg(2)), email_address=em(1))
        self.account(1)  # an older account of the same person: a sure pair no run has linked
        self.sign_up(2)
        self.run_sync("shopify_to_ac2")
        self.assertEqual((self.pending(2), self.open()), (WAITING, {(gid(2), sg(1), "match_same_mobile_other_email")}))
        self.at(6)
        self.assertEqual(self.in_use(), {gid(1): sg(1)})  # the look made the sure link, which answers the question
        self.assertEqual((self.open(), [case[0] for case in self.no_member_cases()]), (set(), [self.no_member(2, sg(1))[0]]))  # and this person stays on the list
        self.assert_nothing_made()

    def test_a_new_member_beside_a_sure_pair_is_asked(self):
        self.member(sg(1), email_address=em(1))
        self.account(1)
        self.till(NO_PHONE, phone=plus(sg(1)), email_address="other@example.com")
        self.later(15 * MIN)
        self.assertEqual((self.ac2_pending(NO_PHONE), self.open()),
                         (("SKIPPED", "match_same_mobile_other_email"), {(gid(1), NO_PHONE, "match_same_mobile_other_email")}))


class OddNumberTests(EverybodyTestCase):
    """Row 103: a number typed with a letter for a digit, or in two halves, is not an empty box and is found."""

    def test_a_letter_typed_for_a_digit_or_another_script_is_asked(self):
        eight = local(1)
        eastern = "".join(chr(0x0660 + int(ch)) for ch in eight)
        for label, box in (("the letter O", eight.replace("0", "O", 3)), ("a small o", eight.replace("0", "o", 1)), ("the letter l", eight[:-1] + "l"),
                           ("with a gap", eight[:4].replace("0", "O") + " " + eight[4:]), ("Arabic digits", eastern), ("Arabic digits with 65", "+" + chr(0x0666) + chr(0x0665) + " " + eastern)):
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                self.member(NO_PHONE, phone=box)
                self.sign_up(1)
                self.run_sync("shopify_to_ac2")
                self.at(6)
                self.assertEqual((self.pending(1), self.open()), (WAITING, {(gid(1), NO_PHONE, "match_near_mobile")}))
                self.assert_nothing_made()

    def test_words_and_codes_are_still_no_number(self):
        for text in ("ILLOOL", "Lilo Ooi", "HOLLOW 1", "ID 10 lot", "M0O0777", "1O2l"):
            self.assertEqual([group for group in sync._digit_groups(text) if len(group) >= sync.MIN_PHONE_DIGITS], [], text)

    def test_the_search_by_mobile_finds_a_member_number_typed_in_two_halves(self):
        for gap in (" ", "-", ".", ",", "/"):
            with self.subTest(gap):
                self.tearDown()
                self.setUp()
                number = local(1)[:4] + gap + local(1)[4:]
                self.member(number)  # no email in the shop: only the number leads to it
                self.sign_up(1)
                self.run_sync("shopify_to_ac2")  # its own search, before any look at everybody
                linked, asked = ({}, {(gid(1), number, "match_near_mobile")}) if gap in ",/" else ({gid(1): number}, set())
                self.assertEqual((self.in_use(), self.open()), (linked, asked))
                self.assert_nothing_made()

    def test_the_older_rules_search_as_before(self):
        asked = []
        real = self.ac2.lookup
        self.ac2.lookup = lambda digits, numbers, **more: asked.append(list(numbers)) or real(digits, numbers, **more)
        self.sign_up(1)
        self.run_sync("shopify_to_ac2", match_rule_enabled=False)
        self.assertEqual([numbers for numbers in asked if numbers], [])


class SameNumberAgainTests(EverybodyTestCase):
    """Row 106: NOT SAME stays with the number. When staff key the person's own member under that very number, the
    owner's DONE would close the line of a person who has no link."""

    def not_same_and_no_member(self, *, keyed_before: bool) -> str:
        if keyed_before:
            self.till(sg(1), "BRAVO OTHER")
        else:
            self.member(sg(1), "BRAVO OTHER")
        self.sign_up(1)
        self.later(15 * MIN)
        self.not_same(1, sg(1))
        self.later(15 * MIN)
        return self.no_member(1, sg(1))[0]

    def test_done_is_warned_about_after_the_same_number_was_keyed_again(self):
        for keyed_before in (False, True):
            with self.subTest(keyed_before=keyed_before):
                self.tearDown()
                self.setUp()
                ref = self.not_same_and_no_member(keyed_before=keyed_before)
                self.assertNotIn("warning", self.ledger.dismiss_missed_match(ref, apply=False))
                self.ac2.members = [m for m in self.ac2.members if m.member_no != sg(1)]
                self.now += 15 * MIN
                self.till(sg(1))  # the person's own member, the same number
                self.later(15 * MIN)
                self.assertEqual((self.in_use(), len(self.no_member_cases())), ({}, 1))
                for apply in (False, True):
                    self.assertEqual(self.ledger.dismiss_missed_match(ref, apply=apply)["warning"], "member_with_this_number_keyed_after_not_same")

    def test_no_warning_for_another_question_or_another_number(self):
        ref = self.not_same_and_no_member(keyed_before=False)
        self.till(sg(3), "ZULU OTHER")
        self.member(sg(4), "BRAVO OTHER")
        self.account(4)
        self.at(5)
        self.assertNotIn("warning", self.ledger.dismiss_missed_match(ref, apply=False))
        self.assertNotIn("warning", self.ledger.dismiss_missed_match(self.question_ref(4, sg(4)), apply=False))


class ReadEverybodyTests(unittest.TestCase):
    """The one new Shopify read: every customer or an error."""

    BIRTHDAY = {"namespace": "facts", "key": "birth_month"}

    def setUp(self):
        self.now, self.slept, self.sent, self.answers = 0.0, [], [], []

    def client(self, *, cost=500, available=2000):
        def transport(url, body, headers, timeout):
            self.sent.append(json.loads(body)["variables"])
            self.now += 1
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            throttle = {"maximumAvailable": 2000, "currentlyAvailable": available, "restoreRate": 100}
            return direct.HttpResponse(200, {}, json.dumps({"data": {"customers": answer}, "extensions": {"cost": {"requestedQueryCost": cost, "throttleStatus": throttle}}}).encode())

        def sleep(seconds):
            self.slept.append(seconds)
            self.now += seconds

        class Token:
            token = staticmethod(lambda: "fake")
            invalidate = staticmethod(lambda: False)

        return sync.SyncShopifyClient(create_enabled=False, shop_domain=base.DOMAIN, api_version="2026-07", token_provider=Token(), transport=transport,
                                      sleep=sleep, monotonic=lambda: self.now)

    @staticmethod
    def page(numbers, after=None):
        return {"nodes": [{"id": gid(n), "tags": [], "firstName": "Alpha"} for n in numbers], "pageInfo": {"hasNextPage": after is not None, "endCursor": after}}

    def test_every_page_in_id_order(self):
        self.answers = [self.page([1, 2], "c1"), self.page([3], "c2"), self.page([4])]
        self.assertEqual([c.gid for c in self.client().all_customers(self.BIRTHDAY, seconds=60)], [gid(n) for n in (1, 2, 3, 4)])
        self.assertEqual([v["after"] for v in self.sent], [None, "c1", "c2"])
        self.assertIn("sortKey: ID", sync.CUSTOMERS_QUERY)
        objects = 1 + sum(sync._CUSTOMER_FIELDS.count(field) for field in ("defaultEmailAddress {", "defaultPhoneNumber {", "metafield("))
        self.assertLessEqual(sync.CUSTOMERS_PAGE_SIZE * objects + 2, 1000)  # Shopify refuses a dearer query

    def test_the_waits_of_a_long_list_do_not_use_up_the_runs_wait_budget(self):
        pages = 40
        self.answers = [self.page([n], f"c{n}") for n in range(1, pages)] + [self.page([pages])]
        client = self.client(available=0)
        client.stats.wait_seconds = 7
        self.assertEqual(len(client.all_customers(self.BIRTHDAY, seconds=1000)), pages)
        self.assertGreater(sum(self.slept), direct.RETRY_MAX_TOTAL_WAIT_SECONDS)
        self.assertEqual((client.stats.wait_seconds, client._deadline), (7, None))

    def test_every_customer_of_one_tag_also_past_forty_pages(self):
        """#268 row 145: the member import made more than 2,000 customers with one tag, and the count stopped at 40 pages."""

        size, pages = sync.SHOPIFY_PAGE_SIZE, 45
        numbers = [range(p * size + 1, (p + 1) * size + 1) for p in range(pages)]
        self.answers = [self.page(part, f"c{n}") for n, part in enumerate(numbers[:-1])] + [self.page(numbers[-1])]
        client = self.client(cost=100, available=0)
        found = client.every_registration("tag:'member-legacy'", self.BIRTHDAY, seconds=1000)
        self.assertEqual([c.gid for c in found], [gid(n) for part in numbers for n in part])
        self.assertGreater(len(found), 2000)
        self.assertEqual({v["search"] for v in self.sent}, {"tag:'member-legacy'"})
        self.assertGreater(sum(self.slept), 0)
        self.assertEqual((client.stats.wait_seconds, client._deadline), (0, None))
        self.answers = [self.page([1], "c1"), direct.ShopifyDirectError("shopify_access_denied")]
        with self.assertRaises(direct.ShopifyDirectError):
            client.every_registration("tag:'member-legacy'", self.BIRTHDAY, seconds=1000)

    def test_part_of_the_list_is_an_error(self):
        failed = direct.ShopifyDirectError("shopify_access_denied")
        for label, answers, seconds in (("a page fails", [self.page([1], "c1"), failed], 60), ("the time is up", [self.page([n], f"c{n}") for n in range(1, 30)], 5),
                                        ("the same cursor again", [self.page([1], "c1"), self.page([1], "c1")], 60),
                                        ("no word about a next page", [{"nodes": [], "pageInfo": {}}], 60), ("no cursor", [{"nodes": [], "pageInfo": {"hasNextPage": True}}], 60)):
            with self.subTest(label):
                self.setUp()
                self.answers = list(answers)
                client = self.client()
                with self.assertRaises(direct.ShopifyDirectError):
                    client.all_customers(self.BIRTHDAY, seconds=seconds)
                self.assertIsNone(client._deadline)


class WholeListRuleTests(unittest.TestCase):
    """``every_answer`` compares only pairs that share something; it must never miss a pair."""

    @staticmethod
    def people(seed: int, count: int):
        draw = random.Random(seed)
        names, mails = ("Alpha Tester", "Bravo Tester", "Alpha", None), [em(n) for n in range(count)]

        def number():
            digits = f"8000{draw.randrange(count):04d}"
            slip = draw.random()
            if slip < 0.2:
                at = draw.randrange(7)
                digits = (digits[:at] + digits[at + 1:], digits[:at] + digits[at + 1] + digits[at] + digits[at + 2:], digits[:at] + "7" + digits[at + 1:],
                          digits[:at] + "7" + digits[at:])[draw.randrange(4)]
            return draw.choice((digits, "65" + digits, "+65 " + digits, digits[:4] + "," + digits[4:]))

        customers = [sync.match_customer(base.customer(n, first=draw.choice(names), last=None, phone=draw.choice((None, number())), email=draw.choice((None, *mails)))) for n in range(count)]
        members = {}
        for n in range(count):
            m = sync.Ac2Member(draw.choice((number(), f"M{n:06d}")), draw.choice(names), draw.choice((None, number())), draw.choice((None, f"{draw.choice(mails)}; {draw.choice(mails)}", *mails)),
                               None, member_type="MEMBER", is_active=draw.choice("TTTF"))
            members[sync.member_no_key(m.member_no)] = m
        return customers, [sync.match_member(m) for m in members.values()]

    def test_it_answers_as_a_comparison_of_every_pair(self):
        found = 0
        for seed in range(25):
            customers, members = self.people(seed, 30)
            fast = match.every_answer(customers, members)
            with base.mock.patch.object(match, "_may_fit", lambda cs, ms: [(c, m) for c in cs for m in ms]):
                self.assertEqual(fast, match.every_answer(customers, members), seed)
            found += len(fast)
        self.assertGreater(found, 500)

    def test_the_whole_shop_is_compared_in_seconds(self):
        customers, members = self.people(1, 5000)
        begun = time.monotonic()
        match.every_answer(customers, members)
        self.assertLess(time.monotonic() - begun, 30)


class SwitchAndCommandTests(EverybodyTestCase):
    def test_with_the_switch_off_nothing_is_read_or_kept_and_the_member_is_made_as_before(self):
        self.no_first_look()
        self.member(sg(1), email_address=em(1))
        self.account(1)
        self.sign_up(2)
        off = {"match_rule_enabled": False}
        self.run_sync("shopify_to_ac2", **off)
        self.at(5, **off)
        result = self.at(6, days=0, **off)
        self.assertEqual((self.shopify.full_reads, self.ac2.scans, self.in_use()), ([], [], {gid(2): sg(2)}))
        self.assertEqual([code for code in result["counts"] if code.startswith("match_")], [])
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM watermarks WHERE name LIKE 'match_%' OR name LIKE 'member_keyed%'").fetchone()[0], 0)

    def test_every_alert_of_the_look_is_emailed(self):
        for code in (NOT_COMPLETE, TOO_MANY, NO_FIRST, TWO_RECORDS):
            self.assertFalse(sync_alert.is_staff_or_own(code), code)
            self.assertRegex(code, sync._DIGEST_CODE_RE)

    def command(self, *args, **settings):
        path = self.temp / "config.json"
        path.write_text(json.dumps(base.config_value(**self.settings(**settings))), encoding="utf-8")
        self.ledger.close()
        out = io.StringIO()
        real = sync.SyncLedger
        with base.mock.patch.object(sync, "_state_root", lambda config: self.temp), \
                base.mock.patch.object(sync, "SyncLedger", lambda root: real(root, clock=lambda: self.now, check_custody=False)), \
                base.mock.patch.object(sync, "ImportReport", lambda root, real_report=sync.ImportReport: real_report(root, check_custody=False)), \
                base.mock.patch.object(sync, "build_real_engine", lambda config, ledger, *, environ: sync.SyncEngine(ledger, config, shopify=self.shopify, ac2=self.ac2)), \
                contextlib.redirect_stdout(out):
            code = sync.main(["match-everybody", "--config", str(path), *args])
        self.ledger = real(self.temp, clock=lambda: self.now, check_custody=False)
        return code, json.loads(out.getvalue())

    def test_the_command(self):
        self.no_first_look()
        self.member(sg(1), email_address=em(1))
        self.account(1)
        for args, settings, wanted in ((("--apply",), {"match_rule_enabled": False}, "match_rule_disabled"), (("--max-links", "0"), {}, "match_everybody_max_invalid"),
                                       (("--max-links", "1001"), {}, "match_everybody_max_invalid")):
            self.assertEqual(self.command(*args, **settings), (2, {"status": "refused", "code": wanted}))
        code, result = self.command()
        self.assertEqual((code, result["result"], result["links"], self.in_use()), (0, "would_do", 1, {}))
        self.now += MIN
        code, result = self.command("--apply", "--max-links", "1")
        self.assertEqual((code, result["result"], self.in_use(), self.shopify.create_enabled), (0, "done", {gid(1): sg(1)}, False))
        self.assert_no_pii(result)

    def test_the_command_ends_with_three_when_there_is_something_to_look_at(self):
        for n in (1, 22):
            self.member(sg(n), email_address=em(n))
            self.account(n)
        code, result = self.command("--max-links", "1")
        self.assertEqual((code, result["result"], result["alerts"]), (3, "too_many_links", []))
        self.member("m000777")
        self.member("M000777")
        self.now += MIN
        code, result = self.command("--max-links", "2")
        self.assertEqual((code, result["result"], result["alerts"]), (3, "would_do", [TWO_RECORDS]))


if __name__ == "__main__":
    unittest.main()
