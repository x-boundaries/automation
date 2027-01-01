"""#155 phase 1: two-way member create sync (offline, fakes only).

No AutoCount process, Shopify request or network call happens: the Shopify
and AC2 ports are in-memory fakes, the real Shopify client runs on a scripted
transport, and the credential loader reads a fake store. Phone numbers are
built at runtime from fragments in the reserved fake range (country code,
then 8000, then 0001-0099); emails use example.com.
"""

from __future__ import annotations

import gc
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))

import xb_directlocal as dl  # noqa: E402
import xb_member_match as member_match  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402

STORE = "gid://shopify/Shop/900000001"
DOMAIN = "xb-sync-test.synthetic.invalid"
T0 = datetime(2026, 10, 21, 2, 0, 0, tzinfo=timezone.utc)
CUTOVER = T0 - timedelta(days=1)
TEST_BOOK = "AED_TESTINGAPI"
PROD_BOOK = "AED_XBOUNDARIES"


# The committed example configs carry placeholders, never the real store (as member_tags.live.example.json
# does, Controller answer 5). A test that needs one to parse copies the qualified store's two values in, as the
# operator does in the private config.
PLACEHOLDER_STORE = ("gid://shopify/Shop/1", "example.myshopify.com")
((QUALIFIED_GID, QUALIFIED_DOMAIN),) = dl.QUALIFIED_CONNECTOR_STORES.items()


def example_config(name: str) -> dict:
    value = json.loads((ROOT / "config" / name).read_text(encoding="utf-8"))
    shopify = value["shopify"]
    assert (shopify["store_gid"], shopify["shop_domain"]) == PLACEHOLDER_STORE, name
    shopify.update(store_gid=QUALIFIED_GID, shop_domain=QUALIFIED_DOMAIN)
    return value


def sg(n: int) -> str:
    """Reserved fake Singapore number ``65`` + ``8000`` + 4 digits (n 1-99)."""

    assert 1 <= n <= 99
    return "65" + "8000" + f"{n:04d}"


def local(n: int) -> str:
    return sg(n)[2:]


def plus(digits: str) -> str:
    return "+" + digits


def em(n: int) -> str:
    """#155 BF2a: a fake email for member n (S6 creates need one)."""

    return f"m{n:02d}@example.com"


# A fake foreign (Malaysian-format) number, assembled so no literal appears.
FOREIGN_DIGITS = "60" + "1" + "2000" + "0001"


def plus_65_typed_with_a_gap(n: int) -> tuple[str, ...]:
    """#268 row 49: ``sg(n)`` as a member number typed ``+65`` with a space or dash inside the 8 digits."""

    first, last = local(n)[:4], local(n)[4:]
    return (f"+65{first} {last}", f"+65{first}-{last}", f"+65 {first} {last}", f"+65-{first}-{last}")


def gid(n: int) -> str:
    return f"gid://shopify/Customer/{700000 + n}"


def config_value(**overrides) -> dict:
    value = {
        "schema": sync.CONFIG_SCHEMA, "state_root": "C:\\XB\\xb155-member-sync", "autocount_book": TEST_BOOK,
        "shopify": {"store_gid": STORE, "shop_domain": DOMAIN, "api_version": "2026-07", "auth": {"method": "admin_api_access_token", "token_env": "XB_SHOPIFY_SYNC_TOKEN"}},
        "shopify_cutover_utc": dl.ts(CUTOVER),
    }
    value.update(overrides)
    return value


def make_config(**overrides) -> sync.SyncConfig:
    return sync.parse_config(config_value(**overrides))


def customer(n: int, *, first="Alpha", last="Tester", phone="sg", email=None, registered=None, tags=("member-mg",), birthday=None, start_value="2026-10-21") -> sync.ShopifyCustomer:
    registered = T0 if registered is None else registered
    phone_value = plus(sg(n)) if phone == "sg" else phone
    return sync.ShopifyCustomer(
        gid=gid(n), first_name=first, last_name=last, phone=phone_value, email=email, created_at=registered - timedelta(days=400),
        updated_at=registered, tags=tuple(tags), registration_at=registered, registration_value=start_value, birthday_value=birthday,
    )


def changelog_xml(member_no: str, name: str, mobile: str | None = None, email: str | None = None, dob: str | None = None) -> str:
    """The VM-observed insert shape (fact r5-2): one root ``<Member .../>``
    with attributes only; a NULL column is omitted; DOB as YYYY-MM-DDTHH:MM:SS."""

    from xml.sax.saxutils import quoteattr

    values = {"MemberNo": member_no, "Name": name, "MobilePhone": mobile, "EmailAddress": email, "DOB": None if dob is None else dob + "T00:00:00"}
    return "<Member " + " ".join(f"{key}={quoteattr(value)}" for key, value in values.items() if value is not None) + "/>"


class FakeShopify:
    CONSENT_DEFAULT = "default"  # what Shopify gives a customer created without consent keys

    def __init__(self):
        self.customers: dict[str, sync.ShopifyCustomer] = {}
        self.created: list[dict] = []
        self.searches: list[str] = []
        self.create_mode = "ok"
        self.next_gid = 900
        self.page_limit = None  # round 7c: initial-link pages
        self.unindexed: set[str] = set()  # round 8: not yet in the phone search
        self.full_reads: list[float] = []  # #268 row 84: the time each read of everybody was given
        self.full_read_error: Exception | None = None
        self.email_reads: list[str] = []  # #155 BF2a
        self.email_read_error = False
        self.consent_reads: list[str] = []  # #268 PR-A (C1): the read after each create
        self.consent_answer = self.CONSENT_DEFAULT  # or a {"email", "sms"} answer, None (no customer) or an error, for every read

    def add(self, item: sync.ShopifyCustomer) -> sync.ShopifyCustomer:
        self.customers[item.gid] = item
        return item

    def registrations(self, search, max_pages, birthday):
        self.searches.append(search)
        if "tag:" not in search:
            # Round 7c initial link: every customer, updated_at ascending from
            # the cursor. Shopify's customer search has no ``created_at``
            # filter and ignores one (#268 row 127), so this fake does too.
            since = re.search(r"updated_at:>='([^']+)'", search)
            floor = dl.parse_created_at(since.group(1)) if since else None
            found = sorted((c for c in self.customers.values() if floor is None or c.updated_at >= floor), key=lambda c: (c.updated_at, c.gid))
            if self.page_limit is not None and len(found) > self.page_limit:
                return found[:self.page_limit], False
            return found, True
        return [c for c in self.customers.values() if "member-mg" in c.tags], True

    def every_registration(self, search, birthday, *, seconds):
        # #268 row 145: every page, or an error.
        found, complete = self.registrations(search, None, birthday)
        if not complete:
            raise direct.ShopifyDirectError("shopify_transport_failed")
        return found

    def customer(self, customer_gid, birthday):
        return self.customers.get(customer_gid)

    def all_customers(self, birthday, *, seconds):
        # #268 row 84: the whole list, or an error.
        self.full_reads.append(seconds)
        if self.full_read_error is not None:
            raise self.full_read_error
        return list(self.customers.values())

    @staticmethod
    def _as_found(item):
        # What the real searches ask for: id, names, phone and email.
        return replace(item, created_at=None, updated_at=None, tags=(), registration_at=None, registration_value=None, birthday_value=None)

    def find_by_phone(self, phone_e164):
        digits = phone_e164[1:]
        return [self._as_found(c) for c in self.customers.values()
                if sync.phone_member_no(c.phone)[0] == digits and c.gid not in self.unindexed]

    def find_by_email(self, email):
        # #155 BF2a: customerByIdentifier (one customer per email in Shopify).
        self.email_reads.append(email)
        if self.email_read_error:
            raise direct.ShopifyDirectError("shopify_transport_failed")
        found = [self._as_found(c) for c in self.customers.values() if sync.email_key(c.email) == sync.email_key(email)]
        return found[0] if found else None

    def create_customer(self, customer_input):
        if self.create_mode == "uncertain":
            raise direct.ShopifyDirectError("shopify_transport_failed")
        if self.create_mode == "rejected":
            raise sync.ShopifyCreateRejected("shopify_create_rejected")
        self.created.append(dict(customer_input))
        self.next_gid += 1
        created = sync.ShopifyCustomer(gid(self.next_gid), customer_input["firstName"], None, customer_input.get("phone"), customer_input.get("email"), T0, T0, tuple(customer_input["tags"]), None, None, None)
        self.customers[created.gid] = created
        return created.gid

    def consent_states(self, customer_gid):
        self.consent_reads.append(customer_gid)
        answer = self.consent_answer
        if isinstance(answer, Exception):
            raise answer
        if answer != self.CONSENT_DEFAULT:
            return None if answer is None else dict(answer)
        item = self.customers.get(customer_gid)
        if item is None:
            return None
        return {"email": "NOT_SUBSCRIBED", "sms": "NOT_SUBSCRIBED" if item.phone else None}


class FakeAc2:
    """In-memory AC2 book and HQ ChangeLog (ids with gaps)."""

    def __init__(self):
        self.members: list[sync.Ac2Member] = []
        self.changelog: list[tuple[int, str]] = []
        self.next_id = 1000
        self.creates: list[tuple[str, dict]] = []
        self.create_result = ("CREATED_VERIFIED", None)
        self.lookups = 0
        # GetNextMemberNo previews; like the test book, saving does not advance it.
        self.next_previews: list = ["M000201"]
        self.generator_calls = 0

    def next_member_no(self):
        self.generator_calls += 1
        value = self.next_previews[min(self.generator_calls, len(self.next_previews)) - 1]
        if isinstance(value, Exception):
            raise value
        return value

    def add(self, member: sync.Ac2Member, *, log: bool = False) -> None:
        # #155 BF2a: the bridge now returns the scope columns and the decline
        # flag; a fake member without them is an in-scope active MEMBER with
        # no marker (pass them explicitly to test the scope rules).
        if member.member_type is None and member.is_active is None and member.no_shopify is None:
            member = replace(member, member_type="MEMBER", is_active="T", no_shopify=False)
        self.members.append(member)
        if log:
            self.log_insert(member)

    def log_insert(self, member: sync.Ac2Member) -> None:
        self.next_id += 7  # ids have gaps
        self.changelog.append((self.next_id, changelog_xml(member.member_no, member.name or "", member.mobile_phone, member.email_address, member.dob)))

    def lookup(self, phone_digits, member_nos, *, email=None):
        self.lookups += 1
        if email is not None:  # #155 BF2a: the email-only condition
            return [m for m in self.members if sync.email_key(m.email_address) == sync.email_key(email)]
        local_digits = sync.sg_local(phone_digits)
        keys = {sync.member_no_key(m) for m in member_nos}
        found = []
        for m in self.members:
            key = sync.member_no_key(m.member_no)
            mobile = "".join(ch for ch in (m.mobile_phone or "") if ch not in " -+().")  # the bridge's REPLACE lists, no more
            typed = "".join(ch for ch in m.member_no.replace("(0)", "") if ch not in " -+()./[]\t\u00a0\u2013\u2014")
            if (phone_digits and (key in {phone_digits, local_digits} or mobile in {phone_digits, local_digits} or typed == phone_digits)) or (
                    local_digits and local_digits in m.member_no) or key in keys:
                found.append(m)
        return found

    def changelog_inserts(self, after_id, limit, column):
        assert column == "Content"
        rows = sorted(row for row in self.changelog if after_id is None or row[0] > after_id)[:limit]
        return rows, max([row[0] for row in self.changelog], default=0)

    def create_member(self, member_no, payload, *, write_id):
        self.creates.append((member_no, dict(payload)))
        state, code = self.create_result
        if state in ("CREATED_VERIFIED", "WRITE_OUTCOME_UNCERTAIN"):
            member = sync.Ac2Member(member_no, payload["name"], payload["mobile_phone"], payload["email_address"], payload["dob"])
            self.add(member, log=True)  # HQ ChangeLog sees our own insert
        return state, code


class SyncTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-member-sync-"))
        # A day after the default sign-up (T0, 10:00 Singapore time): past the
        # next-morning cutoff, so a create is due. DeferredCreateTests set
        # earlier times for the waiting period.
        self.now = T0 + timedelta(days=1)
        self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)
        self.ledger.init_meta(autocount_book=TEST_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        self.shopify = FakeShopify()
        self.ac2 = FakeAc2()
        # Round 7c: the one-off initial link has run (InitialLinkTests undo this).
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, "initial_link_completed_at", dl.ts(CUTOVER))

    def tearDown(self):
        self.ledger.close()
        shutil.rmtree(self.temp, ignore_errors=True)

    def engine(self, **overrides) -> sync.SyncEngine:
        # ChangeLog reads are off by default (Owner Q4); these tests turn them on.
        settings = {"ac2_create_enabled": True, "shopify_create_enabled": True, "changelog_xml_column": "Content"}
        settings.update(overrides)
        return sync.SyncEngine(self.ledger, make_config(**settings), shopify=self.shopify, ac2=self.ac2)

    def run_sync(self, direction="both", **overrides) -> dict:
        return self.engine(**overrides).run(direction=direction)

    def links(self) -> dict[str, str]:
        return {row["customer_gid"]: row["member_no"] for row in self.ledger.conn.execute("SELECT * FROM links")}

    def assert_no_pii(self, value) -> None:
        text = json.dumps(value)
        for n in range(1, 100):
            self.assertNotIn(local(n), text)
        for word in ("Alpha", "Tester", "Bravo", "example.com", "<Member"):
            self.assertNotIn(word, text)


class PhoneRuleTests(unittest.TestCase):
    def test_singapore_foreign_and_missing_country_code(self):
        cases = [
            (plus(sg(1)), (sg(1), "ok")),
            ("+65 " + local(2)[:4] + " " + local(2)[4:], (sg(2), "ok")),
            (local(3), (sg(3), "ok")),  # SG 8 digits without 65 -> 65 prepended
            (sg(4), (sg(4), "ok")),
            (plus(FOREIGN_DIGITS), (FOREIGN_DIGITS, "ok")),  # foreign keeps its country code
            (FOREIGN_DIGITS, (FOREIGN_DIGITS, "ok")),
            ("1" + local(5)[1:], (None, "invalid")),  # 8 digits not starting 3/6/8/9
            ("+65" + "1234", (None, "invalid")),
            ("12345", (None, "invalid")),
            ("call me", (None, "invalid")),
            (None, (None, "absent")),
            ("  ", (None, "absent")),
        ]
        for raw, expected in cases:
            with self.subTest(case=cases.index((raw, expected))):
                self.assertEqual(sync.phone_member_no(raw), expected)
        for prefix in "3689":
            self.assertEqual(sync.phone_member_no(prefix + "0000001")[1], "ok")

    def test_member_no_key_ignores_case_and_surrounding_spaces(self):
        self.assertEqual(sync.member_no_key(" abC1  "), sync.member_no_key("ABC1"))
        self.assertNotEqual(sync.member_no_key("AB-C1"), sync.member_no_key("ABC1"))  # hyphens stay significant

    def test_full_name_word_rule(self):
        self.assertEqual(sync.name_words("  Mary-Ann  LEE. "), frozenset({"mary", "ann", "lee"}))
        self.assertEqual(sync.name_words("Ｍａｒｙ"), frozenset({"mary"}))  # NFKC folds full-width letters
        self.assertEqual(sync.name_words("O'Brien, J."), frozenset({"o", "brien", "j"}))
        self.assertEqual(sync.name_words("Lee Lee"), frozenset({"lee"}))
        for empty in (None, "", "  ", "...", "-'.,"):
            self.assertEqual(sync.name_words(empty), frozenset())
        self.assertTrue(sync.full_name_matches("Ann Lee", "MARY ANN LEE"))
        self.assertTrue(sync.full_name_matches("MARY ANN LEE", "Ann Lee"))  # either side may be the shorter
        self.assertTrue(sync.full_name_matches("Lee Mary Ann", "MARY ANN LEE"))
        self.assertFalse(sync.full_name_matches("Mary Tan", "MARY ANN LEE"))
        self.assertFalse(sync.full_name_matches("Anne Lee", "ANN LEE"))  # exact words only
        self.assertFalse(sync.full_name_matches("Al", "Alpha Tester"))  # no prefixes
        self.assertFalse(sync.full_name_matches("..", ".."))
        self.assertTrue(sync.full_name_matches("Ann Lee", "ANN LEE"))  # 2 to 2
        for one_word in (("Lee", "MARY ANN LEE"), ("Mary", "MARY"), ("MARY ANN LEE", "Lee"), ("Mary.", "Mary")):
            self.assertFalse(sync.full_name_matches(*one_word))  # r3a: one word never links
        self.assertFalse(sync.full_name_matches("", "Alpha"))
        self.assertFalse(sync.full_name_matches(None, "Alpha"))
        self.assertEqual(sync.shopify_full_name("MARY ANN", "LEE"), "MARY ANN LEE")
        self.assertEqual(sync.shopify_full_name("MARY ANN LEE", None), "MARY ANN LEE")
        self.assertFalse(hasattr(sync, "first_name_matches"))

    def test_fallback_member_no_fits_twenty_characters(self):
        value = sync.fallback_member_no(sync.phone_member_no(plus(sg(9)))[0], "Bravo-Zoë", "Very Long Family Name")
        self.assertEqual(len(value), 20)
        self.assertTrue(value.startswith(sg(9)))
        self.assertRegex(value[10:], r"^[A-Z]+$")
        self.assertEqual(sync.fallback_member_no(sg(9), "Bravo", "Tester"), sg(9) + "BRAVOTESTE")
        self.assertIsNone(sync.fallback_member_no(sg(9), "陈", "美玲"))
        self.assertTrue(dl.MEMBER_NO_RE.fullmatch(value))

    def test_suffix_candidates_trim_letters_for_the_digit(self):
        base = sync.fallback_member_no(sg(9), "Bravo", "Tester")
        candidates = sync.suffix_candidates(base)
        self.assertEqual(candidates[0], base)
        self.assertEqual(candidates[1:], [base[:19] + str(d) for d in range(2, 10)])
        self.assertTrue(all(len(c) <= 20 for c in candidates))
        short = sync.suffix_candidates(FOREIGN_DIGITS + "AB")
        self.assertEqual(short[1], FOREIGN_DIGITS + "AB2")

    def test_birthday_month_and_dob(self):
        for raw, month in ((3, 3), ("03", 3), ("March", 3), ("sep", 9), ("1990-07-15", 7), ("--12-01", 12), ("2001-02", 2), ("13", None), ("", None), (True, None), ("Smarch", None)):
            self.assertEqual(sync.birthday_month(raw), month, raw)
        self.assertEqual(sync.dob_from_month(4), "2000-04-01")
        self.assertIsNone(sync.dob_from_month(None))

    def test_changelog_xml_parsing(self):
        member = sync.parse_changelog_member(changelog_xml(sg(1), "Alpha Tester", local(1), "alpha@example.com", "2000-05-01"))
        self.assertEqual((member.member_no, member.name, member.mobile_phone, member.dob), (sg(1), "Alpha Tester", local(1), "2000-05-01"))
        attrs = sync.parse_changelog_member(f'<row MEMBERNO="{sg(2)}" Name="Bravo" />')
        self.assertEqual(attrs.member_no, sg(2))
        for bad in (None, "", "<Member><Name>x</Name></Member>", "<not-xml", '<!DOCTYPE x [<!ENTITY a "b">]><Member/>'):
            self.assertIsNone(sync.parse_changelog_member(bad))
        self.assertEqual(repr(member), "Ac2Member()")


class ConfigTests(unittest.TestCase):
    def test_defaults_switch_every_write_off(self):
        config = make_config()
        self.assertFalse(config.ac2_create_enabled)
        self.assertFalse(config.shopify_create_enabled)
        self.assertEqual(config.max_writes_per_run, 5)

    def test_unknown_keys_refused(self):
        for value in (config_value(extra=True), config_value(shopify={**config_value()["shopify"], "extra": 1})):
            with self.assertRaises(dl.DirectLocalError):
                sync.parse_config(value)
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.parse_config(config_value(birthday_month_metafield={"namespace": "custom", "key": "birthday_month", "type": "number_integer", "x": 1}))
        self.assertEqual(caught.exception.code, "sync_config_birthday_month_metafield_invalid")

    def test_production_book_refused(self):
        # Go-live R1 (moved refusal): the production book is admitted only
        # with the sync's own credential (V9); any other name stays refused.
        # The GoLive closure matrix below pins every row.
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.parse_config(config_value(autocount_book=PROD_BOOK))
        self.assertEqual(caught.exception.code, "sync_config_ac2_credential_target_live_required")
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.parse_config(config_value(autocount_book="AED_OTHER"))
        self.assertEqual(caught.exception.code, "autocount_book_not_authorised")
        with self.assertRaises(dl.DirectLocalError):
            sync.SyncBridgeClient(["x"], autocount_book="AED_OTHER", claims=Path("."))

    def test_write_cap_bounds(self):
        for bad in (6, -1, True, "5"):
            with self.assertRaises(dl.DirectLocalError):
                sync.parse_config(config_value(max_writes_per_run=bad))

    def test_member_no_metafield_is_validated(self):
        for bad in (
            {"namespace": "custom", "key": "ac2_member_no", "type": "number_integer"},
            {"namespace": "custom", "key": "birthday_month", "type": "single_line_text_field"},
            {"namespace": "custom", "key": "ac2_member_no", "type": "single_line_text_field", "x": 1},
        ):
            with self.assertRaises(dl.DirectLocalError):
                sync.parse_config(config_value(ac2_member_no_metafield=bad))

    def test_registration_tag_cannot_be_a_create_tag(self):
        with self.assertRaises(dl.DirectLocalError):
            sync.parse_config(config_value(shopify_create_tags=["member-mg"]))

    def test_example_config_parses_with_writes_off(self):
        example = example_config("member_sync.example.json")
        config = sync.parse_config(example)
        self.assertEqual(config.autocount_book, TEST_BOOK)
        self.assertFalse(config.ac2_create_enabled or config.shopify_create_enabled)

    def test_an_unqualified_store_is_refused(self):
        # G2 #347 G-1: member_sync's own proof that a store outside the pin is refused (test_member_tags.py has one
        # for member_tags). The committed example holds the placeholders and is refused as it stands; so are a
        # fake *.myshopify.com domain with the pinned GID, and another GID with the pinned domain.
        raw = (ROOT / "config" / "member_sync.example.json").read_text(encoding="utf-8")
        for gid, domain in (PLACEHOLDER_STORE, (QUALIFIED_GID, "other-store.myshopify.com"),
                            ("gid://shopify/Shop/2", QUALIFIED_DOMAIN)):
            value = json.loads(raw)
            value["shopify"].update(store_gid=gid, shop_domain=domain)
            with self.subTest(store_gid=gid[-3:]), self.assertRaises(dl.DirectLocalError) as caught:
                sync.parse_config(value)
            self.assertEqual(caught.exception.code, "sync_config_store_not_qualified")

    def test_store_pin_tripwire(self):
        # G2 #347 G-2: the example configs hold placeholders and the tests copy the pin in, so a changed pin would
        # pass every suite. This hash of the single pinned `gid|domain` pair breaks on any change to it. Change the
        # hash only together with an approved pin change. The pair itself is never written here.
        ((gid, domain),) = dl.QUALIFIED_CONNECTOR_STORES.items()
        digest = hashlib.sha256(f"{gid}|{domain}".encode("utf-8")).hexdigest()
        self.assertEqual(digest, "f9631df2480cae5dba3bd177b83f52f833da532cfbd97616567146af8a7896bf",
                         "QUALIFIED_CONNECTOR_STORES changed: update this hash only with an approved pin change")


class LedgerTests(unittest.TestCase):
    def test_production_book_refused_by_ledger(self):
        temp = Path(tempfile.mkdtemp(prefix="xb-member-sync-ledger-"))
        try:
            ledger = sync.SyncLedger(temp, check_custody=False)
            try:
                # Go-live R2 (moved refusal): a v3 ledger may hold the
                # production book; any other name is refused by check_book
                # and by the meta CHECK.
                with self.assertRaises(dl.DirectLocalError):
                    ledger.init_meta(autocount_book="AED_OTHER", store_gid=STORE, shop_domain=DOMAIN)
                import sqlite3
                with self.assertRaises(sqlite3.IntegrityError):
                    ledger.conn.execute("INSERT INTO meta(id, ledger_id, autocount_book, store_gid, shop_domain, ref_key, created_at) VALUES (1, 'x', ?, 's', 'd', ?, 't')", ("AED_OTHER", "0" * 64))
            finally:
                ledger.close()
        finally:
            shutil.rmtree(temp, ignore_errors=True)

    def test_custody_is_checked_by_default(self):
        temp = Path(tempfile.mkdtemp(prefix="xb-member-sync-ledger-"))
        try:
            with mock.patch.object(dl, "verify_private_state", side_effect=dl.DirectLocalError("state_root_acl_unsafe")):
                with self.assertRaises(dl.DirectLocalError):
                    sync.SyncLedger(temp)
        finally:
            shutil.rmtree(temp, ignore_errors=True)


class ShopifyToAc2Tests(SyncTestCase):
    def test_new_registration_creates_phone_member_no(self):
        self.shopify.add(customer(1, email="alpha@example.com", birthday="7"))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(len(self.ac2.creates), 1)
        member_no, payload = self.ac2.creates[0]
        self.assertEqual(member_no, sg(1))
        self.assertEqual(payload, {"profile": "sync_p1", "member_type": "REGISTERED", "name": "Alpha Tester", "mobile_phone": sg(1), "email_address": "alpha@example.com", "register_date": "2026-10-21", "dob": "2000-07-01"})
        self.assertEqual(self.links(), {gid(1): sg(1)})
        self.assertEqual(result["counts"]["ac2_member_created"], 1)
        self.assert_no_pii(result)

    def test_same_phone_same_name_links(self):
        self.ac2.add(sync.Ac2Member("HOLD02", "TESTER ALPHA", local(2)))  # round 7: phone in MobilePhone, so the name rule decides
        self.shopify.add(customer(2))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ac2.creates, [])
        self.assertEqual(self.links(), {gid(2): "HOLD02"})
        self.assertEqual(result["counts"]["phone_and_name_match"], 1)

    def test_mobile_phone_and_embedded_digits_count_as_same_phone(self):
        # Q1: exact words only, so the full name (an initial "T" is not "Tester").
        self.ac2.add(sync.Ac2Member("OLD-17", "Alpha Tester", local(3)[:4] + " " + local(3)[4:]))
        self.shopify.add(customer(3))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(3): "OLD-17"})
        self.ac2.add(sync.Ac2Member("X" + local(4), "Alpha Tester", None))
        self.shopify.add(customer(4))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links()[gid(4)], "X" + local(4))
        self.assertEqual(self.ac2.creates, [])

    def test_same_phone_other_name_creates_suffix_member_no(self):
        self.ac2.add(sync.Ac2Member("HOLD05", "Charlie Holder", local(5)))  # round 7: phone in MobilePhone, so the name rule decides
        self.shopify.add(customer(5, first="Bravo", last="Tester"))
        result = self.run_sync("shopify_to_ac2")
        member_no = self.ac2.creates[0][0]
        self.assertEqual(member_no, (sg(5) + "BRAVOTESTER")[:20])
        self.assertLessEqual(len(member_no), 20)
        self.assertEqual(result["counts"]["shared_phone_name_fallback"], 1)
        self.assertEqual(self.links(), {gid(5): member_no})

    def test_suffix_member_no_taken_adds_a_digit(self):
        base = (sg(6) + "BRAVOTESTER")[:20]
        self.ac2.add(sync.Ac2Member("HOLD06", "Charlie Holder", local(6)))  # round 7: phone in MobilePhone, so the name rule decides
        # Taken in a different case and with spaces: still taken.
        self.ac2.add(sync.Ac2Member(" " + base.lower() + " ", "Delta Other", None))
        self.shopify.add(customer(6, first="Bravo", last="Tester"))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual([m for m, _ in self.ac2.creates], [base[:19] + "2"])
        self.assertEqual(result["counts"]["shared_phone_suffix_digit"], 1)
        self.assertEqual(self.links(), {gid(6): base[:19] + "2"})

    def test_suffix_digits_two_to_nine_all_taken_skips(self):
        base = (sg(17) + "BRAVOTESTER")[:20]
        self.ac2.add(sync.Ac2Member("HOLD17", "Charlie Holder", local(17)))  # round 7: phone in MobilePhone, so the name rule decides
        for candidate in sync.suffix_candidates(base):
            self.ac2.add(sync.Ac2Member(candidate, "Delta Other", None))
        self.shopify.add(customer(17, first="Bravo", last="Tester"))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ac2.creates, [])
        self.assertEqual(result["counts"]["shared_phone_member_no_exhausted"], 1)

    def test_suffix_taken_by_our_own_link_adds_a_digit(self):
        base = (sg(18) + "BRAVOTESTER")[:20]
        self.ac2.add(sync.Ac2Member("HOLD18", "Charlie Holder", local(18)))  # round 7: phone in MobilePhone, so the name rule decides
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(99), base, "matched", "test")
        self.shopify.add(customer(18, first="Bravo", last="Tester"))
        self.run_sync("shopify_to_ac2")
        self.assertEqual([m for m, _ in self.ac2.creates], [base[:19] + "2"])

    def test_no_phone_uses_autocount_next_member_no(self):
        self.shopify.add(customer(7, phone=None, first="Echo", last="Tester"))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ac2.creates[0][0], "M000201")
        self.assertIsNone(self.ac2.creates[0][1]["mobile_phone"])
        self.assertEqual(result["counts"]["no_phone_generator_member_no"], 1)
        self.assertEqual(self.links(), {gid(7): "M000201"})

    def test_invalid_phone_uses_autocount_next_member_no(self):
        self.shopify.add(customer(8, phone="12345", first="Echo", last="Tester"))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ac2.creates[0][0], "M000201")
        self.assertEqual(result["counts"]["shopify_phone_invalid_treated_as_absent"], 1)
        self.assertEqual(result["counts"]["no_phone_generator_member_no"], 1)

    def test_repeated_generator_preview_continues_its_format(self):
        # The preview repeats after a save (test-book behaviour, 16 Oct 2026).
        self.shopify.add(customer(19, phone=None, first="Echo", last="Tester"))
        self.shopify.add(customer(28, phone=None, first="Foxtrot", last="Tester"))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(sorted(m for m, _ in self.ac2.creates), ["M000201", "M000202"])
        self.ac2.add(sync.Ac2Member(" m000203 ", "Golf Other", None))
        self.shopify.add(customer(29, phone=None, first="Hotel", last="Tester"))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ac2.creates[-1][0], "M000204")

    def test_generator_failure_writes_nothing_and_retries_later(self):
        self.ac2.next_previews = [dl.BridgeError("bridge_read_failed")]
        self.shopify.add(customer(34, phone=None))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.ac2.creates, result["writes"]), ([], 0))
        self.assertEqual(result["counts"]["member_no_generator_failed"], 1)
        self.ac2.next_previews = ["M000301"]
        self.ac2.generator_calls = 0
        self.run_sync("shopify_to_ac2")
        self.assertEqual([m for m, _ in self.ac2.creates], ["M000301"])

    def test_generator_not_called_while_writes_are_off(self):
        self.shopify.add(customer(35, phone=None))
        result = self.run_sync("shopify_to_ac2", ac2_create_enabled=False)
        self.assertEqual(self.ac2.generator_calls, 0)
        self.assertEqual(result["counts"]["ac2_create_disabled"], 1)

    def test_member_no_with_spaces_and_case_still_links(self):
        # Round 7: the exact MemberNo (trimmed, any case) links by time.
        self.ac2.add(sync.Ac2Member(" " + sg(9) + "  ", None, None, created_at=T0 + timedelta(minutes=1)))
        self.shopify.add(replace(customer(9), created_at=T0))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ac2.creates, [])
        self.assertEqual(self.links(), {gid(9): " " + sg(9) + "  "})

    def test_email_only_match_never_links(self):
        self.ac2.add(sync.Ac2Member(sg(10), "Alpha Tester", sg(10), "alpha@example.com"))
        self.shopify.add(customer(11, email="alpha@example.com"))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ac2.creates[0][0], sg(11))
        self.assertEqual(result["counts"]["new_member_phone"], 1)

    def test_shared_phone_records_link_only_to_exact_member_no(self):
        # Round 7: the record whose MemberNo is the phone decides, by time.
        self.ac2.add(sync.Ac2Member(sg(12), "Alpha Tester", None, created_at=T0))
        self.ac2.add(sync.Ac2Member("A" + local(12), "Alpha Tester", sg(12)))
        self.shopify.add(replace(customer(12), created_at=T0))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(12): sg(12)})
        self.ac2.add(sync.Ac2Member("B" + local(13), "Alpha Tester", sg(13)))
        self.ac2.add(sync.Ac2Member("C" + local(13), "Alpha Tester", sg(13)))
        self.shopify.add(customer(13))
        result = self.run_sync("shopify_to_ac2")
        self.assertNotIn(gid(13), self.links())
        self.assertEqual(result["counts"]["phone_on_multiple_records"], 1)
        self.assertEqual(self.ac2.creates, [])

    def test_before_cutover_and_untagged_are_skipped(self):
        self.shopify.add(customer(14, registered=CUTOVER - timedelta(minutes=1)))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ac2.creates, [])
        self.assertEqual(result["counts"]["shopify_registered_before_cutover"], 1)

    def test_registration_event_waits_then_decides(self):
        pending = replace(customer(15), registration_at=None, registration_value=None)
        self.shopify.add(pending)
        for _ in range(sync.REGISTRATION_WAIT_MAX_CHECKS - 1):
            self.assertEqual(self.run_sync("shopify_to_ac2")["counts"]["shopify_registration_event_pending"], 1)
        self.assertEqual(self.ac2.creates, [])
        self.shopify.customers[gid(15)] = customer(15)  # start_date written
        self.run_sync("shopify_to_ac2")
        self.assertEqual(len(self.ac2.creates), 1)

    def test_ac2_create_disabled_is_refused_and_retried_later(self):
        self.shopify.add(customer(16))
        result = self.run_sync("shopify_to_ac2", ac2_create_enabled=False)
        self.assertEqual(self.ac2.creates, [])
        self.assertEqual(result["counts"]["ac2_create_disabled"], 1)
        self.assertEqual(result["writes"], 0)
        self.run_sync("shopify_to_ac2")
        self.assertEqual([m for m, _ in self.ac2.creates], [sg(16)])

    def test_max_writes_per_run(self):
        for n in range(20, 27):
            self.shopify.add(customer(n))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(len(self.ac2.creates), 5)
        self.assertEqual(result["counts"]["max_writes_per_run_reached"], 2)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(len(self.ac2.creates), 7)
        self.assertEqual(len({m for m, _ in self.ac2.creates}), 7)

    def test_uncertain_write_is_never_retried_and_resolves_by_lookup(self):
        self.ac2.create_result = ("WRITE_OUTCOME_UNCERTAIN", "writer_timeout")
        self.shopify.add(customer(30))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(len(self.ac2.creates), 1)
        self.assertNotIn(gid(30), self.links())
        self.ac2.create_result = ("CREATED_VERIFIED", None)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(len(self.ac2.creates), 1)  # never a second SaveMember
        self.assertEqual(self.links(), {gid(30): sg(30)})
        self.assertEqual(result["counts"]["uncertain_write_resolved_linked"], 1)

    def test_not_written_is_retried(self):
        self.ac2.create_result = ("NOT_WRITTEN_PROVEN", "writer_failed_before_claim")
        self.shopify.add(customer(31))
        self.run_sync("shopify_to_ac2")
        self.ac2.create_result = ("CREATED_VERIFIED", None)
        self.run_sync("shopify_to_ac2")
        self.assertEqual([m for m, _ in self.ac2.creates], [sg(31), sg(31)])
        self.assertEqual(self.links(), {gid(31): sg(31)})

    def test_crashed_intent_becomes_uncertain(self):
        engine = self.engine()
        engine._intent("shopify_to_ac2", sg(32), gid(32))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(result["counts"]["crashed_intent_uncertain"], 1)
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")

    def test_watermark_advances_with_margin(self):
        self.shopify.add(customer(33))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ledger.watermark("shopify_updated_at"), dl.ts(self.now - timedelta(seconds=sync.SHOPIFY_WATERMARK_MARGIN_SECONDS)))
        self.run_sync("shopify_to_ac2")
        self.assertIn(self.ledger.watermark("shopify_updated_at"), self.shopify.searches[-1])
        self.assertEqual(len(self.ac2.creates), 1)


class Ac2ToShopifyTests(SyncTestCase):
    def initialise(self):
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"], {"changelog_watermark_initialised": 1})

    def test_first_run_starts_from_now(self):
        self.ac2.add(sync.Ac2Member(sg(40), "Alpha Tester", sg(40)), log=True)
        self.initialise()
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.shopify.created, [])

    def test_till_member_creates_shopify_customer(self):
        self.initialise()
        self.ac2.add(sync.Ac2Member(sg(41), "Alpha Tester", sg(41), "alpha@example.com", "2000-09-01"), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.shopify.created, [{
            "firstName": "Alpha Tester", "phone": plus(sg(41)), "email": "alpha@example.com", "tags": ["ac2-member"],
            "metafields": [
                {"namespace": "custom", "key": "ac2_member_no", "type": "single_line_text_field", "value": sg(41)},
                {"namespace": "custom", "key": "birthday_month", "type": "number_integer", "value": "9"},
            ],
        }])
        self.assertEqual(list(self.links().values()), [sg(41)])
        self.assertEqual(result["counts"]["shopify_customer_created"], 1)
        self.assert_no_pii(result)

    def test_existing_shopify_phone_links_instead_of_creating(self):
        self.initialise()
        self.shopify.add(customer(42, tags=()))
        self.ac2.add(sync.Ac2Member("TILL42", "alpha tester", local(42)), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.shopify.created, [])
        self.assertEqual(self.links(), {gid(42): "TILL42"})
        self.assertEqual(result["counts"]["linked_existing_shopify_customer"], 1)

    def test_shopify_phone_with_other_name_is_held_never_a_second_customer(self):
        # BF2a (design 2.3.3, Controller decision 2): was "a separate customer
        # without the phone"; now held for a person, nothing sent.
        self.initialise()
        self.shopify.add(customer(43, first="Bravo", tags=()))
        self.ac2.add(sync.Ac2Member("TILL43", "Alpha Tester", local(43), "alpha@example.com"), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.shopify.created, self.links(), self.shopify.email_reads), ([], {}, []))
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM ac2_pending").fetchone()[:], ("SKIPPED", "ac2_phone_on_other_customer"))
        self.assertEqual(result["counts"]["ac2_phone_on_other_customer"], 1)
        self.assertEqual(result["alerts"], [])
        self.assert_no_pii(result)
        self.assertEqual(self.run_sync("ac2_to_shopify")["counts"], {})  # done; nothing repeats

    def test_phone_on_other_customer_without_email_is_held_too(self):
        # BF2a: was "a separate customer with the name only"; now held.
        self.initialise()
        self.shopify.add(customer(51, first="Bravo", tags=()))
        self.ac2.add(sync.Ac2Member("TILL51", "Alpha Tester", sg(51)), log=True)  # round 8: a till number, so the name rule decides
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.shopify.created, result["counts"]["ac2_phone_on_other_customer"]), ([], 1))

    def test_phone_on_other_customer_is_held_while_shopify_create_is_off(self):
        # BF2a (design 2.3.3): with creates off only a real create candidate
        # stays PENDING would_create; this member ends SKIPPED with its code.
        self.initialise()
        self.shopify.add(customer(52, first="Bravo", tags=()))
        self.ac2.add(sync.Ac2Member("TILL52", "Alpha Tester", sg(52), em(52)), log=True)  # round 8: a till number, so the name rule decides
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual((self.shopify.created, self.links()), ([], {}))
        self.assertNotIn("shopify_create_disabled", result["counts"])
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM ac2_pending").fetchone()[:], ("SKIPPED", "ac2_phone_on_other_customer"))

    def test_watermark_with_gaps_and_replay_is_a_no_op(self):
        self.initialise()
        for n in (44, 45, 46):
            self.ac2.add(sync.Ac2Member(sg(n), f"Member {n}", sg(n), em(n)), log=True)  # BF2a: creates need an email
        ids = [row[0] for row in self.ac2.changelog]
        self.assertTrue(all(b - a > 1 for a, b in zip(ids, ids[1:])))  # gaps
        self.run_sync("ac2_to_shopify")
        self.assertEqual(len(self.shopify.created), 3)
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), str(ids[-1]))
        # Replay: the watermark is rolled back and the same rows are read again.
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, "ac2_changelog_id", str(ids[0] - 1))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(len(self.shopify.created), 3)
        self.assertEqual(result["counts"]["changelog_row_replayed"], 3)  # seen IDs
        self.assertNotIn("shopify_customer_created", result["counts"])
        # Even without the seen IDs, the ledger links stop any second create.
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM changelog_seen")
            self.ledger.set_watermark(conn, "ac2_changelog_id", str(ids[0] - 1))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(len(self.shopify.created), 3)
        self.assertEqual(result["counts"]["ac2_insert_linked_or_own_write"], 3)

    def test_shopify_create_disabled_refuses_and_keeps_member_pending(self):
        self.initialise()
        self.ac2.add(sync.Ac2Member(sg(47), "Alpha Tester", sg(47), em(47)), log=True)  # BF2a: creates need an email
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(self.shopify.created, [])
        self.assertEqual(result["counts"]["shopify_create_disabled"], 1)
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM ac2_pending").fetchone()[0], "PENDING")
        self.run_sync("ac2_to_shopify")
        self.assertEqual(len(self.shopify.created), 1)

    def test_member_without_phone_is_counted(self):
        self.initialise()
        self.ac2.add(sync.Ac2Member("TILL48", "Alpha Tester", None), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"]["ac2_member_without_phone"], 1)
        self.assertEqual(self.shopify.created, [])

    def test_uncertain_shopify_create_is_not_repeated(self):
        self.initialise()
        self.ac2.add(sync.Ac2Member(sg(49), "Alpha Tester", sg(49), em(49)), log=True)  # BF2a: creates need an email
        self.shopify.create_mode = "uncertain"
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"]["shopify_create_uncertain"], 1)
        self.shopify.create_mode = "ok"
        self.shopify.add(customer(49, tags=(), email=em(49)))  # it had been created after all (BF2a: found by its email)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.shopify.created, [])
        self.assertEqual(self.links(), {gid(49): sg(49)})
        self.assertEqual(result["counts"]["uncertain_write_resolved_linked"], 1)

    def test_rejected_create_is_counted(self):
        self.initialise()
        self.ac2.add(sync.Ac2Member(sg(50), "Alpha Tester", sg(50), em(50)), log=True)  # BF2a: creates need an email
        self.shopify.create_mode = "rejected"
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"]["shopify_create_rejected"], 1)

    def test_unconfigured_changelog_column_does_nothing(self):
        result = self.run_sync("ac2_to_shopify", changelog_xml_column=None)
        self.assertEqual(result["counts"], {"changelog_column_unconfigured": 1})


class LoopPreventionTests(SyncTestCase):
    def test_member_created_in_ac2_never_returns_to_shopify(self):
        self.run_sync("ac2_to_shopify")  # watermark at the current end
        self.shopify.add(customer(60))
        result = self.run_sync()
        self.assertEqual(len(self.ac2.creates), 1)
        self.assertEqual(self.shopify.created, [])
        self.assertEqual(result["counts"]["ac2_insert_linked_or_own_write"], 1)
        result = self.run_sync()
        self.assertEqual((len(self.ac2.creates), self.shopify.created), (1, []))

    def test_customer_created_in_shopify_never_returns_to_ac2(self):
        self.run_sync("ac2_to_shopify")
        self.ac2.add(sync.Ac2Member(sg(61), "Alpha Tester", sg(61), em(61)), log=True)  # BF2a: creates need an email
        self.run_sync()
        self.assertEqual(len(self.shopify.created), 1)
        created_gid = next(iter(self.links()))
        # Even if staff later tag the new customer as a member, it is linked.
        self.shopify.customers[created_gid] = replace(self.shopify.customers[created_gid], tags=("member-mg", "ac2-member"), registration_at=T0, updated_at=T0)
        result = self.run_sync()
        self.assertEqual(self.ac2.creates, [])
        self.assertEqual(result["counts"]["shopify_already_linked"], 1)


class CredentialTests(unittest.TestCase):
    SECRET = "fake-secret-value-9f2c"

    def test_loader_never_reveals_the_secret(self):
        credential = sync.load_ac2_credential("XB-AC2-MemberSync", cred_read=lambda target: ("fakeuser01", self.SECRET))
        self.assertNotIn(self.SECRET, repr(credential))
        self.assertNotIn("fakeuser01", repr(credential))
        self.assertIn("r01", repr(credential))
        env = credential.child_environment({"PATH": "x", "AC2_PROBE_PASSWORD": "stale"})
        self.assertEqual(env["XB_AC2_PASSWORD_ENV_VAR"], sync.AC2_PASSWORD_ENV)
        self.assertEqual(env[sync.AC2_PASSWORD_ENV], self.SECRET)
        self.assertNotIn("AC2_PROBE_PASSWORD", env)

    def test_loader_failures_are_codes_only(self):
        cases = [
            (lambda target: None, "ac2_credential_missing"),
            (lambda target: (_ for _ in ()).throw(OSError(self.SECRET)), "ac2_credential_unreadable"),
            (lambda target: ("sa", self.SECRET), "ac2_credential_sa_refused"),
            (lambda target: ("SA", self.SECRET), "ac2_credential_sa_refused"),
            (lambda target: ("fakeuser01", ""), "ac2_credential_secret_invalid"),
        ]
        for reader, code in cases:
            with self.assertRaises(dl.DirectLocalError) as caught:
                sync.load_ac2_credential("XB-AC2-MemberSync", cred_read=reader)
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn(self.SECRET, str(caught.exception))

    def test_check_credential_command_prints_masked_user_only(self):
        temp = Path(tempfile.mkdtemp(prefix="xb-member-sync-cli-"))
        try:
            path = temp / "config.json"
            path.write_text(json.dumps(config_value(ac2_credential_target=sync.TEST_CREDENTIAL_TARGET)), encoding="utf-8")
            out = io.StringIO()
            with mock.patch.object(sync, "_win_cred_read", return_value=("fakeuser01", self.SECRET)), redirect_stdout(out):
                code = sync.main(["check-credential", "--config", str(path)])
            self.assertEqual(code, 0)
            self.assertNotIn(self.SECRET, out.getvalue())
            self.assertNotIn("fakeuser01", out.getvalue())
            self.assertEqual(json.loads(out.getvalue())["user_id"], "*******r01")
        finally:
            shutil.rmtree(temp, ignore_errors=True)

    def test_mask_last3(self):
        self.assertEqual(sync.mask_last3(sg(1)), "*******" + sg(1)[-3:])
        self.assertEqual(sync.mask_last3("fakeuser01"), "*******r01")
        self.assertNotIn(local(1), sync.mask_last3(sg(1)))


def _graphql(data: dict | None = None, *, errors=None, status: int = 200) -> direct.HttpResponse:
    body = {"data": data} if errors is None else {"errors": errors}
    return direct.HttpResponse(status, {}, json.dumps(body).encode("utf-8"))


class SyncShopifyClientTests(unittest.TestCase):
    def client(self, responses, *, create_enabled):
        sent = []

        def transport(url, body, headers, timeout):
            sent.append(json.loads(body))
            return responses.pop(0)

        client = sync.SyncShopifyClient(
            create_enabled=create_enabled, shop_domain=DOMAIN, api_version="2026-07",
            token_provider=direct.StaticTokenProvider("shpat_synthetic_token_value_0001"), transport=transport, sleep=lambda s: None,
        )
        return client, sent

    def test_create_refused_while_disabled(self):
        client, sent = self.client([], create_enabled=False)
        with self.assertRaises(sync.WriteRefused):
            client.create_customer({"firstName": "Alpha"})
        with self.assertRaises(direct.ShopifyDirectError) as caught:
            client.execute(sync.CUSTOMER_CREATE_MUTATION, {"input": {}})
        self.assertEqual(caught.exception.code, "shopify_query_not_pinned")
        self.assertEqual(sent, [])

    def test_create_is_never_retried_after_server_error(self):
        client, sent = self.client([direct.HttpResponse(503, {}, b"")], create_enabled=True)
        with self.assertRaises(direct.ShopifyDirectError):
            client.create_customer({"firstName": "Alpha", "phone": plus(sg(70)), "email": em(70), "tags": []})
        self.assertEqual(len(sent), 1)

    def test_reads_are_retried_and_create_returns_gid(self):
        responses = [
            direct.HttpResponse(503, {}, b""),
            _graphql({"customers": {"nodes": [{"id": gid(71), "firstName": "Alpha", "lastName": None, "defaultPhoneNumber": {"phoneNumber": plus(sg(71))}}]}}),
            _graphql({"customerCreate": {"customer": {"id": gid(72)}, "userErrors": []}}),
            _graphql({"customerCreate": {"customer": None, "userErrors": [{"field": ["phone"], "message": "taken"}]}}),
        ]
        client, sent = self.client(responses, create_enabled=True)
        found = client.find_by_phone(plus(sg(71)))
        self.assertEqual([c.gid for c in found], [gid(71)])
        self.assertEqual(sent[0]["variables"], {"search": "phone:" + plus(sg(71))})
        self.assertEqual(client.create_customer({"firstName": "Alpha", "phone": plus(sg(72)), "email": em(72), "tags": []}), gid(72))
        with self.assertRaises(sync.ShopifyCreateRejected) as rejected:
            client.create_customer({"firstName": "Alpha", "phone": plus(sg(72)), "email": em(72), "tags": []})
        self.assertEqual(rejected.exception.field_class, "shopify_user_errors_phone")  # BF2a: classified, message never kept
        with self.assertRaises(dl.DirectLocalError):
            client.create_customer({"firstName": "Alpha", "note": "x"})

    def test_session_scopes_follow_the_create_switch(self):
        session = {"shop": {"id": STORE, "myshopifyDomain": DOMAIN}, "currentAppInstallation": {"accessScopes": [{"handle": "read_customers"}, {"handle": "write_customers"}]}}
        client, _ = self.client([_graphql(session)], create_enabled=False)
        with self.assertRaises(direct.ShopifyDirectError) as caught:
            client.verify_session(store_gid=STORE)
        self.assertEqual(caught.exception.code, "shopify_token_scope_not_expected")
        client, _ = self.client([_graphql(session)], create_enabled=True)
        client.verify_session(store_gid=STORE)

    def test_poller_allowlist_is_unchanged(self):
        poller_client = direct.ShopifyDirectClient(shop_domain=DOMAIN, api_version="2026-07", token_provider=direct.StaticTokenProvider("shpat_synthetic_token_value_0001"), transport=lambda *a: None)
        for query in (sync.CUSTOMER_CREATE_MUTATION, sync.PHONE_LOOKUP_QUERY, sync.REGISTRATIONS_QUERY):
            with self.assertRaises(direct.ShopifyDirectError):
                poller_client.execute(query, {})


class BridgeClientTests(unittest.TestCase):
    def test_password_only_in_child_environment_and_lookup_parsing(self):
        captured = {}

        class Process:
            returncode = 0
            pid = 1

            def communicate(self, data, timeout=None):
                captured["stdin"] = data
                return (json.dumps({"members": [{"member_no": sg(80), "name": "Alpha", "mobile_phone": None, "email_address": None, "dob": None}]}).encode(), b"")

        def popen(args, **kwargs):
            captured["args"] = args
            captured["env"] = kwargs.get("env")
            return Process()

        env = sync.Ac2Credential("fakeuser01", "fake-secret-value-9f2c").child_environment({"PATH": "x"})
        client = sync.SyncBridgeClient(["powershell.exe"], autocount_book=TEST_BOOK, claims=Path("."), env=env, popen=popen)
        members = client.lookup(sg(80), [])
        self.assertEqual(members[0].member_no, sg(80))
        self.assertEqual(captured["env"][sync.AC2_PASSWORD_ENV], "fake-secret-value-9f2c")
        self.assertNotIn("fake-secret-value-9f2c", " ".join(captured["args"]))
        self.assertNotIn(b"fake-secret", captured["stdin"])
        self.assertEqual(captured["args"][-2:], ["-TargetBook", TEST_BOOK])
        self.assertEqual(json.loads(captured["stdin"]), {"phone_digits": sg(80), "sg_local": local(80), "member_nos": []})


# A fake 9-digit number without "+" that is not a Singapore number (L1).
NINE_DIGITS = "9" + "123" + "45" + "678"


class ScriptedPhoneSearch:
    """Shopify's ``phone:`` search answered by a scripted transport that
    returns raw nodes unfiltered, through the real ``SyncShopifyClient``."""

    def __init__(self, nodes):
        self.nodes = nodes
        self.searches = []

        def transport(url, body, headers, timeout):
            self.searches.append(json.loads(body)["variables"]["search"])
            return _graphql({"customers": {"nodes": list(self.nodes)}})

        self.client = sync.SyncShopifyClient(
            create_enabled=False, shop_domain=DOMAIN, api_version="2026-07",
            token_provider=direct.StaticTokenProvider("shpat_synthetic_token_value_0001"), transport=transport, sleep=lambda s: None,
        )


def phone_node(n: int, phone: str | None, first: str = "Alpha", last: str | None = "Tester") -> dict:
    return {"id": gid(n), "firstName": first, "lastName": last, "defaultPhoneNumber": None if phone is None else {"phoneNumber": phone}}


class B1PhoneLookupVerifiesPhoneTests(SyncTestCase):
    """B1: a loose ``phone:`` search must never decide a link by itself."""

    def use_search(self, nodes):
        search = ScriptedPhoneSearch(nodes)
        self.shopify.find_by_phone = search.client.find_by_phone
        self.run_sync("ac2_to_shopify")  # watermark
        return search

    def test_node_with_other_phone_never_links_and_phone_counts_as_free(self):
        self.use_search([phone_node(90, plus(sg(91)))])
        self.ac2.add(sync.Ac2Member(sg(90), "Alpha Tester", sg(90), em(90)), log=True)  # BF2a: creates need an email
        result = self.run_sync("ac2_to_shopify")
        self.assertNotIn(gid(90), self.links())
        self.assertEqual(self.shopify.created[0]["phone"], plus(sg(90)))  # phone free: created with it
        self.assertEqual(result["counts"]["shopify_customer_created"], 1)

    def test_one_match_plus_one_other_phone_is_single(self):
        self.use_search([phone_node(92, plus(sg(92))), phone_node(93, plus(sg(93)))])
        self.ac2.add(sync.Ac2Member("TILL92", "Alpha Tester", sg(92)), log=True)  # round 8: a till number, so the name rule decides
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.links(), {gid(92): "TILL92"})
        self.assertNotIn("shopify_phone_on_multiple_customers", result["counts"])
        self.assertEqual(self.shopify.created, [])

    def test_node_without_phone_is_ignored(self):
        self.use_search([phone_node(94, None)])
        self.ac2.add(sync.Ac2Member(sg(94), "Alpha Tester", sg(94), em(94)), log=True)  # BF2a: creates need an email
        self.run_sync("ac2_to_shopify")
        self.assertNotIn(gid(94), self.links())
        self.assertEqual(self.shopify.created[0]["phone"], plus(sg(94)))

    def test_non_sg_number_without_plus_compares_as_typed(self):
        search = self.use_search([phone_node(95, "+" + NINE_DIGITS), phone_node(96, "+" + "65" + NINE_DIGITS)])
        self.ac2.add(sync.Ac2Member("TILL95", "Alpha Tester", NINE_DIGITS), log=True)
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.links(), {gid(95): "TILL95"})
        self.assertEqual(search.searches[-1], "phone:+" + NINE_DIGITS)


class B2UncertainCreateIdentityTests(SyncTestCase):
    """B2: an unclear AC2 create links only when the member found under that
    MemberNo is the person the write was for."""

    def uncertain_create(self, n: int, *, found_name: str | None) -> None:
        self.ac2.create_result = ("WRITE_OUTCOME_UNCERTAIN", "writer_failed_after_claim")
        original = self.ac2.create_member

        def taken_by(member_no, payload, *, write_id):
            self.ac2.creates.append((member_no, dict(payload)))
            if found_name is not None:  # who holds the number afterwards
                self.ac2.add(sync.Ac2Member(member_no, found_name, payload["mobile_phone"] if found_name == payload["name"] else None))
            return self.ac2.create_result

        self.ac2.create_member = taken_by
        self.shopify.add(customer(n))
        self.run_sync("shopify_to_ac2")
        self.ac2.create_member = original
        self.ac2.create_result = ("CREATED_VERIFIED", None)

    def test_number_held_by_another_person_is_never_linked(self):
        self.uncertain_create(36, found_name="Kilo Other")
        result = self.run_sync("shopify_to_ac2")
        self.assertNotIn(gid(36), self.links())
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")
        self.assertEqual(result["counts"]["uncertain_write_identity_mismatch"], 1)
        self.assertEqual(len(self.ac2.creates), 1)

    def test_same_person_found_links(self):
        self.uncertain_create(37, found_name="Alpha Tester")
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(37): sg(37)})
        self.assertEqual(result["counts"]["uncertain_write_resolved_linked"], 1)

    def test_old_intent_without_digest_is_never_linked(self):
        self.ac2.add(sync.Ac2Member(sg(38), "Alpha Tester", sg(38)))
        now = dl.ts(self.now)
        with self.ledger.tx() as conn:
            conn.execute(
                "INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, code, created_at, updated_at) VALUES (?, 'shopify_to_ac2', ?, ?, ?, 'UNCERTAIN', 'old', ?, ?)",
                ("write-" + "f" * 32, gid(38), sg(38), sync.member_no_key(sg(38)), now, now),
            )
        result = self.run_sync("shopify_to_ac2")
        self.assertNotIn(gid(38), self.links())
        self.assertEqual(result["counts"]["uncertain_write_identity_unverifiable"], 1)

    def test_ledger_holds_only_the_digest(self):
        self.uncertain_create(39, found_name=None)
        dump = "\n".join(self.ledger.conn.iterdump())
        self.assertNotIn("Alpha", dump)
        self.assertNotIn("alpha tester", dump)
        self.assertNotIn(local(39), dump.replace(sg(39), ""))  # only the MemberNo itself carries the digits
        self.assertRegex(self.ledger.conn.execute("SELECT intent_digest FROM writes").fetchone()[0], r"^sha256:[0-9a-f]{64}$")


# Owner decision Q1 (2026-10-21, with addendum r3a): on the same phone, link
# when the shorter full name has at least 2 words and every one of them is a
# word of the longer one; a name of 0 or 1 words never links, even when
# identical. Every example runs on one shared fake phone. Non-Latin names are
# built from escapes (ASCII source).
NAME_PHONE = 81
NAME_TILL = "TILL81"
CJK_NAME = "陈美玲"  # written without spaces: one word
CJK_TWO_WORDS = "陈 美玲"  # the same name written with a space: two words

# (label, Shopify firstName, Shopify lastName, AC2 Name, links)
SHOPIFY_TO_AC2_NAMES = (
    ("ann_lee", "Ann", "Lee", "MARY ANN LEE", True),
    ("mary_lee", "Mary", "Lee", "MARY ANN LEE", True),
    ("mary_ann_lee", "Mary Ann", "Lee", "MARY ANN LEE", True),
    ("mary_tan", "Mary", "Tan", "MARY ANN LEE", False),  # re-added: first name only linked it
    ("john_lim", "John", "Lim", "MARY ANN LEE", False),
    ("anne_lee", "Anne", "Lee", "ANN LEE", False),
    ("word_order", "Lee", "Mary Ann", "MARY ANN LEE", True),
    ("punctuation_and_spacing", "Mary-Ann ", " Lee.", "MARY ANN LEE", True),
    ("one_word_surname", "Lee", None, "MARY ANN LEE", False),  # r3a: one word never links
    ("one_word_first_name", "Mary", None, "MARY ANN LEE", False),
    ("one_word_identical", "Mary", None, "MARY", False),
    ("one_word_ac2_side", "Mary", "Lee", "LEE", False),
    ("punctuation_only_both_sides", "..", None, "..", False),
    ("non_latin_identical_one_word", CJK_NAME, None, CJK_NAME, False),
    ("non_latin_identical_two_words", CJK_TWO_WORDS, None, CJK_TWO_WORDS, True),
    ("non_latin_spaced_vs_unspaced", CJK_NAME[0], CJK_NAME[1:], CJK_NAME, False),
    ("non_latin_vs_latin", CJK_NAME, None, "MARY ANN LEE", False),
    ("latin_vs_non_latin", "Mary", "Lee", CJK_NAME, False),
)

# (label, AC2 Name, Shopify firstName, Shopify lastName, links). Shopify holds
# the name split, or whole in firstName as AC2 -> Shopify creates write it.
AC2_TO_SHOPIFY_NAMES = (
    ("ann_lee_split", "Ann Lee", "MARY ANN", "LEE", True),  # re-added
    ("ann_lee_whole", "Ann Lee", "MARY ANN LEE", None, True),  # re-added
    ("mary_lee_split", "Mary Lee", "MARY ANN", "LEE", True),  # re-added
    ("mary_lee_whole", "Mary Lee", "MARY ANN LEE", None, True),  # re-added
    ("mary_ann_lee_split", "Mary Ann Lee", "MARY ANN", "LEE", True),
    ("mary_ann_lee_whole", "Mary Ann Lee", "MARY ANN LEE", None, True),
    ("mary_tan_split", "Mary Tan", "MARY ANN", "LEE", False),
    ("mary_tan_whole", "Mary Tan", "MARY ANN LEE", None, False),
    ("john_lim_split", "John Lim", "MARY ANN", "LEE", False),
    ("john_lim_whole", "John Lim", "MARY ANN LEE", None, False),
    ("anne_lee_split", "Anne Lee", "ANN", "LEE", False),
    ("anne_lee_whole", "Anne Lee", "ANN LEE", None, False),
    ("word_order_split", "Lee Mary Ann", "MARY ANN", "LEE", True),
    ("word_order_whole", "Lee Mary Ann", "MARY ANN LEE", None, True),
    ("punctuation_and_spacing_split", "Mary-Ann  Lee.", "MARY ANN", "LEE", True),
    ("punctuation_and_spacing_whole", "Mary-Ann  Lee.", "MARY ANN LEE", None, True),
    ("one_word_surname", "MARY ANN LEE", "Lee", None, False),  # r3a: one word never links
    ("one_word_first_name", "MARY ANN LEE", "Mary", None, False),
    ("one_word_identical", "MARY", "Mary", None, False),
    ("one_word_ac2_side", "Lee", "MARY ANN", "LEE", False),
    ("punctuation_only_both_sides", "..", "..", None, False),
    ("non_latin_identical_one_word", CJK_NAME, CJK_NAME, None, False),
    ("non_latin_identical_two_words", CJK_TWO_WORDS, CJK_TWO_WORDS, None, True),
    ("non_latin_vs_latin", CJK_NAME, "MARY ANN", "LEE", False),
)


class FullNameRuleTests(unittest.TestCase):
    """Q1 examples in both directions. A non-link must take that direction's
    existing no-link path: Shopify -> AC2 the shared-phone MemberNo (phone +
    letters, or phone + digit 2-9 without Latin letters); AC2 -> Shopify a
    separate customer without the phone. Round 7: Shopify -> AC2 uses the name
    rule only for a record holding the phone under another MemberNo."""

    def fresh(self):
        case = SyncTestCase("run_sync")
        case.setUp()
        self.addCleanup(case.tearDown)
        return case

    def check_shopify_to_ac2(self, first, last, ac2_name, links):
        case = self.fresh()
        phone = sg(NAME_PHONE)
        case.ac2.add(sync.Ac2Member(NAME_TILL, ac2_name, phone))
        case.shopify.add(customer(NAME_PHONE, first=first, last=last))
        result = case.run_sync("shopify_to_ac2")
        if links:
            self.assertEqual((case.links(), case.ac2.creates), ({gid(NAME_PHONE): NAME_TILL}, []))
            return
        letters = sync.fallback_member_no(phone, first, last)
        expected, code = (letters, "shared_phone_name_fallback") if letters else (phone + "2", "shared_phone_digit_fallback")
        self.assertEqual([m for m, _ in case.ac2.creates], [expected])
        self.assertEqual(case.links(), {gid(NAME_PHONE): expected})  # the new member, never the phone's holder
        self.assertEqual(result["counts"][code], 1)

    def check_ac2_to_shopify(self, ac2_name, first, last, links):
        case = self.fresh()
        case.run_sync("ac2_to_shopify")  # watermark
        case.shopify.add(customer(NAME_PHONE, first=first, last=last, tags=()))
        case.ac2.add(sync.Ac2Member(NAME_TILL, ac2_name, sg(NAME_PHONE)), log=True)
        result = case.run_sync("ac2_to_shopify")
        if links:
            self.assertEqual((case.links(), case.shopify.created), ({gid(NAME_PHONE): NAME_TILL}, []))
            return
        self.assertNotIn(gid(NAME_PHONE), case.links())
        # BF2a: another name on the phone is held, never a second customer.
        self.assertEqual(case.shopify.created, [])
        self.assertEqual(result["counts"]["ac2_phone_on_other_customer"], 1)

    def test_ac2_to_shopify_no_link_only_counts_while_shopify_create_is_off(self):
        case = self.fresh()
        case.run_sync("ac2_to_shopify")
        case.shopify.add(customer(NAME_PHONE, first="MARY ANN", last="LEE", tags=()))
        case.ac2.add(sync.Ac2Member(NAME_TILL, "Mary Tan", sg(NAME_PHONE)), log=True)
        result = case.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual((case.links(), case.shopify.created), ({}, []))
        # BF2a: held for a person (SKIPPED with its code), not a would_create.
        self.assertEqual((result["counts"]["ac2_phone_on_other_customer"], result["counts"].get("shopify_create_disabled")), (1, None))
        self.assertEqual(case.ledger.conn.execute("SELECT state FROM ac2_pending").fetchone()[0], "SKIPPED")

    def test_empty_shopify_name_never_links_and_is_still_skipped(self):
        case = self.fresh()
        case.ac2.add(sync.Ac2Member(NAME_TILL, "MARY ANN LEE", sg(NAME_PHONE)))
        case.shopify.add(customer(NAME_PHONE, first="", last=" "))
        result = case.run_sync("shopify_to_ac2")
        self.assertEqual((case.links(), case.ac2.creates), ({}, []))
        self.assertEqual(result["counts"]["shopify_name_missing"], 1)

    def test_empty_ac2_name_never_links(self):
        case = self.fresh()
        case.run_sync("ac2_to_shopify")
        case.shopify.add(customer(NAME_PHONE, first="MARY ANN", last="LEE", tags=()))
        case.ac2.add(sync.Ac2Member(NAME_TILL, "", sg(NAME_PHONE)), log=True)
        result = case.run_sync("ac2_to_shopify")
        self.assertEqual((case.links(), case.shopify.created), ({}, []))
        self.assertEqual(result["counts"]["ac2_phone_on_other_customer"], 1)  # BF2a: held (was: create path, no name)

    def test_uncertain_shopify_create_resolves_with_the_word_rule(self):
        case = self.fresh()
        case.run_sync("ac2_to_shopify")
        case.ac2.add(sync.Ac2Member(sg(NAME_PHONE), "Mary Ann Lee", sg(NAME_PHONE), em(NAME_PHONE)), log=True)  # BF2a: email
        case.shopify.create_mode = "uncertain"
        case.run_sync("ac2_to_shopify")
        case.shopify.create_mode = "ok"
        # It had been created after all. BF2a: found by its email; the
        # identity digest normalises the name the same way ("Mary-Ann").
        case.shopify.add(customer(NAME_PHONE, first="Mary-Ann", last="Lee", tags=(), email=em(NAME_PHONE).upper()))
        result = case.run_sync("ac2_to_shopify")
        self.assertEqual((case.links(), case.shopify.created), ({gid(NAME_PHONE): sg(NAME_PHONE)}, []))
        self.assertEqual(result["counts"]["uncertain_write_resolved_linked"], 1)


def _name_test(method, args):
    return lambda self: getattr(self, method)(*args)


# One test per example and direction, so each result is reported by name.
for _label, _first, _last, _ac2_name, _links in SHOPIFY_TO_AC2_NAMES:
    setattr(FullNameRuleTests, f"test_shopify_to_ac2_{_label}", _name_test("check_shopify_to_ac2", (_first, _last, _ac2_name, _links)))
for _label, _ac2_name, _first, _last, _links in AC2_TO_SHOPIFY_NAMES:
    setattr(FullNameRuleTests, f"test_ac2_to_shopify_{_label}", _name_test("check_ac2_to_shopify", (_ac2_name, _first, _last, _links)))


class B2IdentityNormalisationTests(SyncTestCase):
    """B2 stays an exact identity check, with the name normalised by the same
    helper as the word rule (case, spacing and punctuation)."""

    def test_identity_digest_uses_the_shared_normalisation_exactly(self):
        digest = self.ledger.identity_digest
        self.assertEqual(digest("Mary-Ann  Lee.", sg(85)), digest("MARY ANN LEE", sg(85)))
        self.assertNotEqual(digest("Ann Lee", sg(85)), digest("Mary Ann Lee", sg(85)))  # never a subset
        self.assertNotEqual(digest("Lee Mary Ann", sg(85)), digest("Mary Ann Lee", sg(85)))  # the exact word sequence
        self.assertNotEqual(digest("Mary Ann Lee", sg(85)), digest("Mary Ann Lee", sg(86)))

    def uncertain_create(self, holder_name: str) -> dict:
        self.ac2.create_result = ("WRITE_OUTCOME_UNCERTAIN", "writer_failed_after_claim")
        original = self.ac2.create_member

        def lands_as(member_no, payload, *, write_id):
            self.ac2.creates.append((member_no, dict(payload)))
            self.ac2.add(sync.Ac2Member(member_no, holder_name, payload["mobile_phone"]))
            return self.ac2.create_result

        self.ac2.create_member = lands_as
        self.shopify.add(customer(85, first="Mary-Ann", last="Lee"))
        self.run_sync("shopify_to_ac2")
        self.ac2.create_member = original
        return self.run_sync("shopify_to_ac2")

    def test_same_words_link(self):
        result = self.uncertain_create("MARY ANN LEE")
        self.assertEqual(self.links(), {gid(85): sg(85)})
        self.assertEqual(result["counts"]["uncertain_write_resolved_linked"], 1)

    def test_a_subset_name_is_not_the_written_identity(self):
        result = self.uncertain_create("Ann Lee")
        self.assertEqual(self.links(), {})
        self.assertEqual(result["counts"]["uncertain_write_identity_mismatch"], 1)


class Q1NonLatinSharedPhoneTests(SyncTestCase):
    """Owner round 2 Q1: shared phone, no Latin letters -> phone + 2-9."""

    def register(self, n: int) -> dict:
        self.ac2.add(sync.Ac2Member(f"HOLD{n}", "Charlie Holder", local(n)))  # round 7: phone in MobilePhone, so the name rule decides
        self.shopify.add(customer(n, first="陈", last="美玲"))
        return self.run_sync("shopify_to_ac2")

    def test_non_latin_name_gets_phone_plus_two(self):
        result = self.register(53)
        self.assertEqual([m for m, _ in self.ac2.creates], [sg(53) + "2"])
        self.assertEqual(result["counts"]["shared_phone_digit_fallback"], 1)

    def test_two_taken_in_ac2_gives_three(self):
        self.ac2.add(sync.Ac2Member(sg(54) + "2", "Delta Other", None))
        self.register(54)
        self.assertEqual([m for m, _ in self.ac2.creates], [sg(54) + "3"])

    def test_three_taken_in_the_ledger_gives_the_next_free_digit(self):
        self.ac2.add(sync.Ac2Member(sg(55) + "2", "Delta Other", None))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(98), sg(55) + "3", "matched", "test")
        self.register(55)
        self.assertEqual([m for m, _ in self.ac2.creates], [sg(55) + "4"])

    def test_two_to_nine_all_taken_skips_and_counts(self):
        for digit in range(2, 10):
            self.ac2.add(sync.Ac2Member(sg(56) + str(digit), "Delta Other", None))
        result = self.register(56)
        self.assertEqual(self.ac2.creates, [])
        self.assertEqual(result["counts"]["shared_phone_member_no_exhausted"], 1)


class ChangeLogCursorTests(SyncTestCase):
    def initialise(self):
        self.run_sync("ac2_to_shopify")

    def member_xml(self, n: int) -> str:
        return changelog_xml(sg(n), f"Member {n}", sg(n))

    def pending_numbers(self) -> list[str]:
        return [row[0] for row in self.ledger.conn.execute("SELECT member_no FROM ac2_pending ORDER BY changelog_id")]

    def test_unparseable_row_is_skipped_with_an_alert_and_the_read_goes_on(self):
        # BF2b (Controller answer N2; was "stops and keeps the watermark"): the row is counted and
        # skipped, the alert is raised, and the rows after it are processed in the same run.
        self.initialise()  # empty ChangeLog: watermark 0
        self.ac2.changelog += [(1, self.member_xml(57)), (2, "<Member Name=" + chr(34) + "x"), (3, self.member_xml(58))]
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), "3")
        self.assertEqual(self.pending_numbers(), [sg(57), sg(58)])  # row 3 processed in this run
        self.assertEqual((result["status"], result["alerts"]), ("completed_with_alerts", ["changelog_row_unparsed"]))
        self.assertEqual((result["counts"]["changelog_row_unparsed"], result["counts"]["changelog_row_unparsed_skipped"]), (1, 1))
        self.assertEqual([row[0] for row in self.ledger.conn.execute("SELECT id FROM changelog_seen ORDER BY id")], [1, 2, 3])
        # The next run does not see it again (marked seen; inside the overlap window too).
        again = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual((again["alerts"], again["counts"].get("changelog_row_unparsed_skipped")), ([], None))

    def test_a_control_character_entity_row_is_skipped_not_a_stop(self):
        # The G2's N2 case: a control-character entity in the insert XML (any field).
        self.initialise()
        bad = '<Member MemberNo="TILLN2" Name="Alpha&#x1;Tester" MobilePhone="%s"/>' % local(59)  # as FOR XML writes it
        self.assertIsNone(sync.parse_changelog_member(bad))
        self.ac2.changelog += [(1, bad), (2, self.member_xml(58))]
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual((self.ledger.watermark("ac2_changelog_id"), self.pending_numbers()), ("2", [sg(58)]))
        self.assertEqual(result["counts"]["changelog_row_unparsed_skipped"], 1)

    def test_more_unparseable_rows_than_the_bound_stop_the_read_as_before(self):
        self.initialise()
        bound = sync.CHANGELOG_UNPARSED_SKIP_MAX
        self.assertEqual(bound, 5)
        self.ac2.changelog += [(n, "<Member Name=" + chr(34) + "x") for n in range(1, bound + 2)] + [(bound + 2, self.member_xml(58))]
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        # Five skipped (watermark at the fifth), the sixth stops the read; nothing after it.
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), str(bound))
        self.assertEqual(self.pending_numbers(), [])
        self.assertEqual((result["counts"]["changelog_row_unparsed_skipped"], result["counts"]["changelog_row_unparsed"]), (bound, bound + 1))
        self.assertEqual(result["alerts"], ["changelog_row_unparsed"])
        # BF2c (F4; was "skipped then, a fresh bound"): the next run within 24 hours meets the
        # sixth again and stops again (the rolling 24-hour bound), with the alert.
        self.now += timedelta(minutes=15)
        again = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual((again["counts"].get("changelog_row_unparsed_skipped"), again["counts"]["changelog_row_unparsed"]), (None, 1))
        self.assertEqual((self.ledger.watermark("ac2_changelog_id"), self.pending_numbers(), again["alerts"]), (str(bound), [], ["changelog_row_unparsed"]))
        # Once the first skips are 24 hours old: skipped then, and the read goes on.
        self.now += sync.CHANGELOG_UNPARSED_SKIP_WINDOW
        later = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual((later["counts"]["changelog_row_unparsed_skipped"], self.pending_numbers()), (1, [sg(58)]))
        self.assertEqual(later["alerts"], ["changelog_row_unparsed"])

    def test_numbering_reset_is_refused_with_an_alert(self):
        self.ac2.add(sync.Ac2Member(sg(59), "Member", sg(59)), log=True)
        self.initialise()
        watermark = self.ledger.watermark("ac2_changelog_id")
        self.ac2.changelog = [(5, self.member_xml(60))]  # IDs went backwards
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["alerts"], ["changelog_id_reset_detected"])
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), watermark)
        self.assertEqual(self.pending_numbers(), [])

    def test_overlap_reread_of_processed_rows_is_a_no_op(self):
        self.initialise()
        self.ac2.add(sync.Ac2Member(sg(61), "Member", sg(61), em(61)), log=True)  # BF2a: creates need an email
        self.run_sync("ac2_to_shopify")
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"], {})
        self.assertEqual(len(self.shopify.created), 1)

    def test_late_lower_id_inside_the_overlap_is_processed(self):
        self.initialise()
        self.ac2.add(sync.Ac2Member(sg(62), "Member", sg(62)), log=True)
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        watermark = int(self.ledger.watermark("ac2_changelog_id"))
        self.ac2.changelog.append((watermark - 3, self.member_xml(63)))  # committed late
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(result["counts"]["changelog_late_row_processed"], 1)
        self.assertEqual(self.pending_numbers(), [sg(63), sg(62)])
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), str(watermark))

    def test_a_late_unparseable_row_inside_the_overlap_is_skipped_and_the_watermark_stays(self):
        # BF2b fix round 1 (G2 Y22): the N2 skip never moves the watermark back to a late row.
        self.initialise()
        self.ac2.add(sync.Ac2Member(sg(62), "Member", sg(62)), log=True)
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        watermark = int(self.ledger.watermark("ac2_changelog_id"))
        self.ac2.changelog.append((watermark - 3, "<Member Name=" + chr(34) + "x"))  # committed late
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(result["counts"]["changelog_row_unparsed_skipped"], 1)
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), str(watermark))
        self.assertNotIn("changelog_row_replayed", result["counts"])  # the seen row above it is no replay
        again = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual((again["counts"], again["alerts"]), ({}, []))
        self.assertEqual(self.pending_numbers(), [sg(62)])

    def test_overlap_zero_behaves_as_before(self):
        self.run_sync("ac2_to_shopify", changelog_overlap=0)
        self.ac2.add(sync.Ac2Member(sg(64), "Member", sg(64)), log=True)
        self.run_sync("ac2_to_shopify", changelog_overlap=0, shopify_create_enabled=False)
        watermark = int(self.ledger.watermark("ac2_changelog_id"))
        self.ac2.changelog.append((watermark - 3, self.member_xml(65)))
        result = self.run_sync("ac2_to_shopify", changelog_overlap=0, shopify_create_enabled=False)
        self.assertNotIn("changelog_late_row_processed", result["counts"])
        self.assertEqual(self.pending_numbers(), [sg(64)])

    def test_rows_visible_at_first_run_are_history(self):
        for n in (66, 67):
            self.ac2.add(sync.Ac2Member(sg(n), "Member", sg(n)), log=True)
        self.initialise()
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM changelog_seen").fetchone()[0], 2)
        self.run_sync("ac2_to_shopify")
        self.assertEqual((self.pending_numbers(), self.shopify.created), ([], []))


class InsertXmlShapeTests(unittest.TestCase):
    """VM fact r5-2: attribute-only ``<Member .../>``; NULL columns omitted."""

    def test_all_five_attributes(self):
        member = sync.parse_changelog_member(changelog_xml(sg(68), "Alpha Tester", sg(68), "alpha@example.com", "2000-05-01"))
        self.assertEqual((member.member_no, member.name, member.mobile_phone, member.email_address, member.dob), (sg(68), "Alpha Tester", sg(68), "alpha@example.com", "2000-05-01"))

    def test_missing_attributes_are_null(self):
        for missing in ("MobilePhone", "EmailAddress", "DOB"):
            with self.subTest(missing=missing):
                fields = {"mobile": sg(69), "email": "alpha@example.com", "dob": "2000-05-01"}
                fields[{"MobilePhone": "mobile", "EmailAddress": "email", "DOB": "dob"}[missing]] = None
                member = sync.parse_changelog_member(changelog_xml(sg(69), "Alpha Tester", **fields))
                values = {"MobilePhone": member.mobile_phone, "EmailAddress": member.email_address, "DOB": member.dob}
                self.assertIsNone(values[missing])
                self.assertEqual(sum(v is not None for v in values.values()), 2)

    def test_dob_datetime_form(self):
        xml = '<Member MemberNo="TILL1" Name="Alpha" DOB="2000-11-01T00:00:00"/>'
        self.assertEqual(sync.parse_changelog_member(xml).dob, "2000-11-01")


class Ac2PhoneSourceTests(SyncTestCase):
    """VM fact r5-3: MobilePhone is usually missing; the MemberNo is then the
    phone when it is one under ``phone_member_no``."""

    def test_phone_source_shapes(self):
        cases = [
            (sync.Ac2Member(sg(70), "Alpha", None), sg(70)),  # SG phone MemberNo
            (sync.Ac2Member((sg(70) + "ALPHATESTER")[:20], "Alpha", None), None),  # phone + initials
            (sync.Ac2Member(sg(70) + "2", "Alpha", None), None),  # phone + digit (11 digits, 65...)
            (sync.Ac2Member("M000201", "Alpha", None), None),  # generator number
            (sync.Ac2Member("TILL70", "Alpha", local(71)), sg(71)),  # MobilePhone present
            (sync.Ac2Member(sg(72), "Alpha", local(73)), sg(73)),  # MobilePhone wins
        ]
        for member, expected in cases:
            with self.subTest(case=cases.index((member, expected))):
                self.assertEqual(sync._ac2_phone(member), expected)

    def test_member_no_phone_used_when_mobile_missing(self):
        self.run_sync("ac2_to_shopify")
        self.ac2.add(sync.Ac2Member(sg(74), "Alpha Tester", None, em(74)), log=True)  # BF2a: creates need an email
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.shopify.created[0]["phone"], plus(sg(74)))


class Q4PhonelessUncertainTests(SyncTestCase):
    def test_phone_on_other_customer_sends_nothing_so_nothing_can_be_lost(self):
        # BF2a: the phoneless "separate customer" create is gone, so this
        # case sends nothing at all (held for a person, no write row).
        self.run_sync("ac2_to_shopify")
        self.shopify.add(customer(75, first="Bravo", tags=()))
        self.ac2.add(sync.Ac2Member("TILL75", "Alpha Tester", local(75), em(75)), log=True)
        self.shopify.create_mode = "uncertain"
        self.run_sync("ac2_to_shopify")
        self.shopify.create_mode = "ok"
        for _ in range(2):
            result = self.run_sync("ac2_to_shopify")
            self.assertNotIn("uncertain_write_unresolved", result["counts"])
        self.assertEqual((self.shopify.created, self.ledger.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0]), ([], 0))
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM ac2_pending").fetchone()[:], ("SKIPPED", "ac2_phone_on_other_customer"))


class LedgerMigrationTests(unittest.TestCase):
    def test_v1_ledger_gets_the_additive_v2_columns(self):
        import sqlite3

        temp = Path(tempfile.mkdtemp(prefix="xb-member-sync-v1-"))
        try:
            v1 = sync.LEDGER_SCHEMA.replace(", intent_digest TEXT", "").replace("CREATE TABLE changelog_seen(id INTEGER PRIMARY KEY, seen_at TEXT NOT NULL);\n", "")
            v1 = v1.replace("created_at, intent_digest ON writes", "created_at ON writes")
            conn = sqlite3.connect(temp / sync.LEDGER_FILE)
            conn.executescript(v1)
            conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) VALUES ('write-1', 'shopify_to_ac2', 'M1', 'm1', 'UNCERTAIN', 't', 't')")
            conn.execute("PRAGMA user_version=1")
            conn.commit()
            conn.close()
            ledger = sync.SyncLedger(temp, check_custody=False)
            try:
                self.assertEqual(ledger.conn.execute("PRAGMA user_version").fetchone()[0], sync.SCHEMA_VERSION)
                self.assertIsNone(ledger.conn.execute("SELECT intent_digest FROM writes").fetchone()[0])
                ledger.conn.execute("SELECT COUNT(*) FROM changelog_seen").fetchone()
                with self.assertRaises(sqlite3.IntegrityError):
                    ledger.conn.execute("UPDATE writes SET intent_digest = 'x'")
            finally:
                ledger.close()
        finally:
            shutil.rmtree(temp, ignore_errors=True)


class ChangeLogConfigTests(unittest.TestCase):
    def test_content_column_off_by_default_and_overlap_default(self):
        value = config_value()
        self.assertNotIn("changelog_xml_column", value)
        config = sync.parse_config(value)
        self.assertEqual((config.changelog_xml_column, config.changelog_overlap), (None, 50))  # Owner Q4: null
        self.assertEqual(sync.parse_config(config_value(changelog_xml_column="Content")).changelog_xml_column, "Content")
        with self.assertRaises(dl.DirectLocalError):
            sync.parse_config(config_value(changelog_overlap=200, changelog_batch=200))


class L1PhoneWithoutPlusTests(unittest.TestCase):
    def test_member_no_is_the_digits_as_typed(self):
        self.assertEqual(sync.phone_member_no(NINE_DIGITS), (NINE_DIGITS, "ok"))
        self.assertEqual(sync.phone_member_no(sg(83)), (sg(83), "ok"))  # 10 digits starting 65
        self.assertEqual(sync.phone_member_no(local(84)), (sg(84), "ok"))  # SG 8 digits still get 65
        self.assertEqual(sync.phone_member_no("+" + NINE_DIGITS), (NINE_DIGITS, "ok"))  # "+" unchanged

    def test_invalid_without_plus_is_unchanged(self):
        for raw in ("0" + NINE_DIGITS[1:], "65" + "1" + "2345678", "1" + "2345678", "12" + "34567", "1" * 16):
            with self.subTest(length=len(raw)):
                self.assertEqual(sync.phone_member_no(raw), (None, "invalid"))


# A 9-digit all-digit MemberNo shaped like a generator number (not a phone).
GENERATOR_LIKE = "1" + "0000" + "0123"


class Q3MemberNoPhoneFallbackTests(SyncTestCase):
    """Owner Q3: without MobilePhone, the MemberNo gives a phone only when it
    is a Singapore number (65 + 8 digits starting 3/6/8/9, or those 8 digits)."""

    def test_member_no_shapes(self):
        cases = [
            ("sg_65_plus_8", sync.Ac2Member(sg(86), "Alpha", None), sg(86)),
            ("sg_bare_8", sync.Ac2Member(local(86), "Alpha", None), sg(86)),
            ("sg_with_spaces_around", sync.Ac2Member(" " + sg(86) + " ", "Alpha", None), sg(86)),
            ("nine_digits_generator_like", sync.Ac2Member(GENERATOR_LIKE, "Alpha", None), None),
            ("foreign_plus_suffix_digit", sync.Ac2Member(FOREIGN_DIGITS + "2", "Alpha", None), None),
            ("foreign_digits", sync.Ac2Member(FOREIGN_DIGITS, "Alpha", None), None),
            ("nine_digits_phone_like", sync.Ac2Member(NINE_DIGITS, "Alpha", None), None),
            ("sg_plus_suffix_digit", sync.Ac2Member(sg(86) + "2", "Alpha", None), None),
            ("65_then_8_starting_1", sync.Ac2Member("65" + "1" + local(86)[1:], "Alpha", None), None),
            ("bare_8_starting_1", sync.Ac2Member("1" + local(86)[1:], "Alpha", None), None),
            ("leading_zero", sync.Ac2Member("0" + local(86), "Alpha", None), None),
            ("phone_plus_initials", sync.Ac2Member(sg(86) + "AT", "Alpha", None), None),
            ("generator_letters", sync.Ac2Member("M000201", "Alpha", None), None),
            ("mobile_present_sg", sync.Ac2Member(GENERATOR_LIKE, "Alpha", local(87)), sg(87)),
            ("mobile_present_foreign", sync.Ac2Member("TILL87", "Alpha", FOREIGN_DIGITS), FOREIGN_DIGITS),
            ("mobile_present_wins_over_member_no", sync.Ac2Member(sg(88), "Alpha", local(87)), sg(87)),
        ]
        for label, member, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(sync._ac2_phone(member), expected)

    def check_no_phone(self, member_no: str) -> None:
        self.run_sync("ac2_to_shopify")
        self.shopify.add(customer(89, phone="+" + member_no, tags=()))  # someone holds those digits in Shopify
        self.ac2.add(sync.Ac2Member(member_no, "Alpha Tester", None), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"]["ac2_member_without_phone"], 1)
        self.assertEqual((self.links(), self.shopify.created), ({}, []))

    def test_generator_like_member_no_is_not_a_phone(self):
        self.check_no_phone(GENERATOR_LIKE)

    def test_foreign_member_no_with_suffix_is_not_a_phone(self):
        self.check_no_phone(FOREIGN_DIGITS + "2")

    def test_bare_sg_member_no_gets_65(self):
        self.run_sync("ac2_to_shopify")
        self.ac2.add(sync.Ac2Member(local(90), "Alpha Tester", None, em(90)), log=True)  # BF2a: creates need an email
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.shopify.created[0]["phone"], plus(sg(90)))


class Q4ChangeLogDefaultOffTests(SyncTestCase):
    """Owner Q4: with the default config (every write switch off, the
    ChangeLog column null) AC2 -> Shopify reads no ChangeLog and links nothing."""

    def test_default_config_makes_no_links_and_sends_nothing(self):
        reads = []
        original = self.ac2.changelog_inserts
        self.ac2.changelog_inserts = lambda *args: reads.append(args) or original(*args)
        # G2 O1 shape: the AC2 insert has MemberNo = phone and no MobilePhone;
        # a Shopify customer already holds that phone.
        self.shopify.add(customer(91, first="MARY ANN", last="LEE", tags=()))
        config = make_config()
        self.assertEqual((config.ac2_create_enabled, config.shopify_create_enabled, config.changelog_xml_column), (False, False, None))
        results = [sync.SyncEngine(self.ledger, config, shopify=self.shopify, ac2=self.ac2).run(direction="ac2_to_shopify")]
        self.ac2.add(sync.Ac2Member(sg(91), "MARY ANN LEE", None), log=True)
        results.append(sync.SyncEngine(self.ledger, config, shopify=self.shopify, ac2=self.ac2).run(direction="ac2_to_shopify"))
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0], 0)
        self.assertEqual(self.shopify.created, [])
        self.assertEqual(reads, [])
        for result in results:
            self.assertEqual(result["counts"], {"changelog_column_unconfigured": 1})
            self.assertEqual([c for c in result["counts"] if "link" in c], [])
            self.assertEqual([r for r in result["refs"] if r["action"] == "link"], [])


class SimulatedParentDeath(BaseException):
    """The parent process dies after INTENT; the write-once child may still save."""


class H2OpenWriteRefusalTests(SyncTestCase):
    """G2 H2: a customer whose earlier write is open (INTENT or UNCERTAIN) is
    never registered again, so a killed run cannot leave two AC2 members."""

    def killed_after_intent(self, n: int) -> sync.Ac2Member:
        landed = []

        def die(member_no, payload, *, write_id):
            self.ac2.creates.append((member_no, dict(payload)))
            landed.append(sync.Ac2Member(member_no, payload["name"], payload["mobile_phone"]))
            raise SimulatedParentDeath()

        self.ac2.create_member = die
        self.shopify.add(customer(n, phone=None))  # no phone: a generator number
        with self.assertRaises(SimulatedParentDeath):
            self.run_sync("shopify_to_ac2")
        del self.ac2.create_member
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "INTENT")
        return landed[0]

    def pending_state(self, n: int) -> tuple:
        return tuple(self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid(n),)).fetchone())

    def test_rerun_after_a_killed_run_creates_nothing_for_that_customer(self):
        orphan = self.killed_after_intent(92)
        result = self.run_sync("shopify_to_ac2")  # the orphaned child has not saved yet
        self.assertEqual(len(self.ac2.creates), 1)
        self.assertEqual(result["counts"].get("ac2_member_created", 0), 0)
        self.assertEqual(result["counts"]["customer_held_by_open_write"], 1)
        self.assertIn("customer_held_by_open_write", result["alerts"])
        self.assertEqual(self.pending_state(92), ("SKIPPED", "customer_held_by_open_write"))
        self.assertEqual(self.run_sync("shopify_to_ac2")["counts"].get("ac2_member_created", 0), 0)
        # The orphaned save lands: it is found, verified and linked. Still one member.
        self.ac2.add(orphan)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(92): orphan.member_no})
        self.assertEqual(result["counts"]["uncertain_write_resolved_linked"], 1)
        self.assertEqual(len(self.ac2.creates), 1)

    def test_another_customer_is_still_created(self):
        self.killed_after_intent(93)
        self.shopify.add(customer(94))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual([m for m, _ in self.ac2.creates[1:]], [sg(94)])
        self.assertEqual(result["counts"]["ac2_member_created"], 1)

    def add_write(self, n: int, state: str, member_no: str) -> None:
        now = dl.ts(self.now)
        with self.ledger.tx() as conn:
            conn.execute(
                "INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, code, created_at, updated_at) VALUES (?, 'shopify_to_ac2', ?, ?, ?, ?, 'test', ?, ?)",
                (f"write-{n:032d}", gid(n), member_no, sync.member_no_key(member_no), state, now, now),
            )

    def test_open_write_for_the_customer_refuses_any_create(self):
        self.add_write(95, "UNCERTAIN", "M000150")
        self.shopify.add(customer(95))  # the phone path too
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ac2.creates, [])
        self.assertEqual(result["counts"]["customer_held_by_open_write"], 1)
        self.assertIn("customer_held_by_open_write", result["alerts"])
        self.assertEqual(self.pending_state(95), ("SKIPPED", "customer_held_by_open_write"))

    def test_closed_writes_do_not_block(self):
        for n, state in ((96, "NOT_WRITTEN"), (97, "RESOLVED"), (98, "DONE"), (99, "REJECTED")):
            self.add_write(n, state, f"M0001{n}")
            self.shopify.add(customer(n))
        result = self.run_sync("shopify_to_ac2")
        self.assertNotIn("customer_held_by_open_write", result["counts"])
        self.assertEqual(sorted(m for m, _ in self.ac2.creates), sorted(sg(n) for n in (96, 97, 98, 99)))


class H3ChangeLogOverlapBaselineTests(SyncTestCase):
    """G2 H3 (Option A): when the overlap window cannot be trusted (a ledger
    upgraded from v1, or a larger overlap than the last run used), the rows
    already in it are history: marked seen, never queued."""

    def log_history(self, numbers) -> None:
        for n in numbers:
            self.ac2.add(sync.Ac2Member(sg(n), f"Member {n}", sg(n)), log=True)

    def pending(self, ledger=None) -> int:
        return (ledger or self.ledger).conn.execute("SELECT COUNT(*) FROM ac2_pending").fetchone()[0]

    def test_upgraded_v1_ledger_with_a_watermark_queues_no_history(self):
        import sqlite3

        self.log_history((11, 12, 13, 14))
        watermark = self.ac2.changelog[-1][0]
        temp = Path(tempfile.mkdtemp(prefix="xb-member-sync-v1wm-"))
        self.addCleanup(shutil.rmtree, temp, True)
        v1 = sync.LEDGER_SCHEMA.replace(", intent_digest TEXT", "").replace("CREATE TABLE changelog_seen(id INTEGER PRIMARY KEY, seen_at TEXT NOT NULL);\n", "")
        conn = sqlite3.connect(temp / sync.LEDGER_FILE)
        conn.executescript(v1.replace("created_at, intent_digest ON writes", "created_at ON writes"))
        conn.execute("INSERT INTO meta(id, ledger_id, autocount_book, store_gid, shop_domain, ref_key, created_at) VALUES (1, 'sync-v1', ?, ?, ?, ?, 't')", (TEST_BOOK, STORE, DOMAIN, "ab" * 32))
        conn.execute("INSERT INTO watermarks(name, value, updated_at) VALUES ('ac2_changelog_id', ?, 't')", (str(watermark),))
        conn.execute("PRAGMA user_version=1")
        conn.commit()
        conn.close()
        ledger = sync.SyncLedger(temp, clock=lambda: self.now, check_custody=False)
        self.addCleanup(ledger.close)
        engine = lambda: sync.SyncEngine(ledger, make_config(changelog_xml_column="Content"), shopify=self.shopify, ac2=self.ac2)
        result = engine().run(direction="ac2_to_shopify")
        self.assertEqual(self.pending(ledger), 0)
        self.assertNotIn("ac2_insert_queued", result["counts"])
        self.assertEqual(result["counts"]["changelog_overlap_baselined"], 1)
        self.assertEqual(result["counts"]["changelog_overlap_baselined_rows"], 4)
        self.assertIn("changelog_overlap_baselined", result["alerts"])
        # Afterwards a new insert is processed as usual, and no second baseline runs.
        self.log_history((15,))
        result = engine().run(direction="ac2_to_shopify")
        self.assertEqual((self.pending(ledger), result["counts"]["ac2_insert_queued"]), (1, 1))
        self.assertNotIn("changelog_overlap_baselined", result["counts"])

    def test_raising_the_overlap_queues_no_pruned_history(self):
        self.log_history(range(11, 23))
        self.run_sync("ac2_to_shopify", changelog_overlap=10)  # first run: watermark at the end
        self.log_history((23,))
        self.run_sync("ac2_to_shopify", changelog_overlap=10, shopify_create_enabled=False)
        self.assertEqual(self.pending(), 1)
        result = self.run_sync("ac2_to_shopify", changelog_overlap=100, shopify_create_enabled=False)
        self.assertEqual(self.pending(), 1)
        self.assertNotIn("ac2_insert_queued", result["counts"])
        self.assertIn("changelog_overlap_baselined", result["alerts"])
        # The larger overlap is now the stored one: the next run is a normal run.
        result = self.run_sync("ac2_to_shopify", changelog_overlap=100, shopify_create_enabled=False)
        self.assertNotIn("changelog_overlap_baselined", result["counts"])

    def test_unchanged_overlap_still_processes_a_late_row_once(self):
        self.run_sync("ac2_to_shopify")
        self.log_history((24,))
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        watermark = int(self.ledger.watermark("ac2_changelog_id"))
        self.ac2.changelog.append((watermark - 3, changelog_xml(sg(25), "Member", sg(25))))
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(result["counts"]["changelog_late_row_processed"], 1)
        self.assertNotIn("changelog_overlap_baselined", result["counts"])
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertNotIn("changelog_late_row_processed", result["counts"])
        self.assertEqual(self.pending(), 2)

    def test_fresh_ledger_first_run_is_unchanged(self):
        self.log_history((26, 27))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"], {"changelog_watermark_initialised": 1})
        self.assertEqual(self.ledger.watermark("ac2_changelog_overlap"), "50")
        self.assertEqual(self.run_sync("ac2_to_shopify")["counts"], {})

    def test_overlap_zero_never_baselines(self):
        self.run_sync("ac2_to_shopify", changelog_overlap=0)
        self.log_history((28,))
        result = self.run_sync("ac2_to_shopify", changelog_overlap=0, shopify_create_enabled=False)
        self.assertEqual(result["counts"].get("ac2_insert_queued"), 1)
        self.assertNotIn("changelog_overlap_baselined", result["counts"])


class DryRunFallbackCountTests(SyncTestCase):
    """Round 5 (Owner-approved): with ac2_create_enabled off, the summary
    counts show how many creates WOULD use a fallback MemberNo, and how many
    of those come from a one-word name or an initial (UAT checklist)."""

    def register(self, ac2_name: str, first: str, last: str | None, **overrides) -> dict:
        self.ac2.add(sync.Ac2Member("HOLD30", ac2_name, local(30)))  # round 7: phone in MobilePhone, so the name rule decides
        self.shopify.add(customer(30, first=first, last=last))
        return self.run_sync("shopify_to_ac2", **overrides)

    def test_dry_run_counts_the_name_fallback(self):
        counts = self.register("MARY ANN LEE", "Mary", "Tan", ac2_create_enabled=False)["counts"]
        self.assertEqual((counts["shared_phone_name_fallback"], counts["ac2_create_disabled"]), (1, 1))
        self.assertNotIn("name_fallback_one_word", counts)
        self.assertNotIn("name_fallback_initial", counts)
        self.assertEqual(self.ac2.creates, [])

    def test_dry_run_counts_a_one_word_name_fallback(self):
        counts = self.register("MARY ANN LEE", "Lee", None, ac2_create_enabled=False)["counts"]
        self.assertEqual((counts["shared_phone_name_fallback"], counts["name_fallback_one_word"]), (1, 1))
        self.assertEqual(self.ac2.creates, [])

    def test_dry_run_counts_an_initial_fallback(self):
        counts = self.register("Alpha T", "Alpha", "Tester", ac2_create_enabled=False)["counts"]
        self.assertEqual((counts["shared_phone_name_fallback"], counts["name_fallback_initial"]), (1, 1))
        self.assertNotIn("name_fallback_one_word", counts)

    def test_dry_run_counts_the_digit_fallback(self):
        counts = self.register("Charlie Holder", CJK_NAME, None, ac2_create_enabled=False)["counts"]
        self.assertEqual((counts["shared_phone_digit_fallback"], counts["name_fallback_one_word"]), (1, 1))

    def test_dry_run_counts_new_phone_and_generator_creates(self):
        self.shopify.add(customer(31))
        self.shopify.add(customer(32, phone=None))
        counts = self.run_sync("shopify_to_ac2", ac2_create_enabled=False)["counts"]
        self.assertEqual((counts["new_member_phone"], counts["no_phone_generator_member_no"], counts["ac2_create_disabled"]), (1, 1, 2))
        self.assertEqual(self.ac2.generator_calls, 0)  # still never called while writes are off

    def test_switch_on_counts_are_unchanged_apart_from_the_reason(self):
        counts = self.register("MARY ANN LEE", "Lee", None)["counts"]
        self.assertEqual((counts["ac2_member_created"], counts["shared_phone_name_fallback"], counts["name_fallback_one_word"]), (1, 1, 1))
        self.assertNotIn("ac2_create_disabled", counts)

    def test_write_cap_refusal_with_the_switch_on_counts_no_decision(self):
        counts = self.register("MARY ANN LEE", "Lee", None, max_writes_per_run=0)["counts"]
        self.assertEqual(counts["max_writes_per_run_reached"], 1)
        self.assertNotIn("shared_phone_name_fallback", counts)
        self.assertNotIn("name_fallback_one_word", counts)

    def test_ac2_to_shopify_counts_a_one_word_name_while_create_is_off(self):
        self.run_sync("ac2_to_shopify")
        self.shopify.add(customer(33, first="Lee", last=None, tags=()))
        self.ac2.add(sync.Ac2Member("TILL33", "MARY ANN LEE", sg(33)), log=True)
        counts = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)["counts"]
        self.assertEqual((counts["ac2_phone_on_other_customer"], counts["name_fallback_one_word"], counts.get("shopify_create_disabled")), (1, 1, None))  # BF2a: held
        self.assertEqual(self.shopify.created, [])


SGT = timezone(timedelta(hours=8))  # Asia/Singapore: UTC+8 all year


def sgt(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=SGT)


class DeferredCreateTests(SyncTestCase):
    """Round 6 (Owner, 22 Oct 2026): staff keep creating members by hand from
    the sign-up sheet. A Shopify sign-up is first linked to the member staff
    create (phone + name rule, no AC2 write); only one still unmatched at the
    cutoff (06:00 Asia/Singapore the day after sign-up) is created by the sync,
    with an alert. Before the cutoff nothing is written."""

    def pending(self) -> dict:
        return {row[0]: (row[1], row[2]) for row in self.ledger.conn.execute("SELECT customer_gid, state, code FROM shopify_pending")}

    def test_before_the_cutoff_nothing_is_written(self):
        self.now = T0 + timedelta(hours=1)
        self.shopify.add(customer(40))
        self.shopify.add(customer(41, phone=None))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.ac2.creates, self.ac2.generator_calls, self.links()), ([], 0, {}))
        self.assertEqual(result["counts"]["waiting_for_staff"], 2)
        self.assertEqual(self.pending(), {gid(40): ("PENDING", "waiting_for_staff"), gid(41): ("PENDING", "waiting_for_staff")})
        self.assertEqual(result["alerts"], [])

    def test_a_staff_member_made_before_the_cutoff_is_linked_without_a_write(self):
        self.now = T0 + timedelta(hours=1)
        self.shopify.add(replace(customer(42, first="Mary Ann", last="Lee"), created_at=T0))
        self.run_sync("shopify_to_ac2")
        # Staff key the member on the spot (round 7: MemberNo + CreatedTime).
        self.ac2.add(sync.Ac2Member(sg(42), "MARY A LEE", None, created_at=T0 + timedelta(minutes=4)))
        self.now = T0 + timedelta(hours=3)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates), ({gid(42): sg(42)}, []))
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 1)
        self.now = T0 + timedelta(days=2)  # nothing more after the cutoff
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.ac2.creates, result["alerts"]), ([], []))

    def test_initials_never_link_so_the_sign_up_waits_then_is_created(self):
        self.now = T0 + timedelta(hours=1)
        self.ac2.add(sync.Ac2Member("STAFF43", "Mary A Lee", local(43)))  # an initial; round 7: phone in MobilePhone
        self.shopify.add(customer(43, first="Mary Ann", last="Lee"))
        self.assertEqual(self.run_sync("shopify_to_ac2")["counts"]["waiting_for_staff"], 1)
        self.now = T0 + timedelta(days=1)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual([m for m, _ in self.ac2.creates], [sync.fallback_member_no(sg(43), "Mary Ann", "Lee")])
        self.assertIn("created_after_wait", result["alerts"])

    def test_email_never_links_while_waiting(self):
        self.now = T0 + timedelta(hours=1)
        self.ac2.add(sync.Ac2Member("STAFF44", "Alpha Tester", None, "alpha@example.com"))
        self.shopify.add(customer(44, phone=None, email="alpha@example.com"))
        self.run_sync("shopify_to_ac2")
        self.now = T0 + timedelta(days=1)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(len(self.ac2.creates), 1)
        self.assertNotEqual(self.links()[gid(44)], "STAFF44")

    def test_unmatched_at_the_cutoff_is_created_with_the_member_type_and_an_alert(self):
        self.shopify.add(customer(45))
        result = self.run_sync("shopify_to_ac2", ac2_create_member_type="GUEST")
        self.assertEqual([(m, p["member_type"]) for m, p in self.ac2.creates], [(sg(45), "GUEST")])
        self.assertEqual((result["counts"]["ac2_member_created"], result["counts"]["created_after_wait"]), (1, 1))
        self.assertIn("created_after_wait", result["alerts"])
        self.assertNotIn("waiting_for_staff", result["counts"])

    def test_default_member_type_and_cutoff_time(self):
        config = make_config()
        self.assertEqual((config.ac2_create_member_type, config.deferred_create_local_time), ("REGISTERED", "06:00"))
        self.shopify.add(customer(46))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ac2.creates[0][1]["member_type"], "REGISTERED")

    def test_cutoff_is_the_next_morning_in_singapore(self):
        cutoff = sync.deferred_create_cutoff
        self.assertEqual(cutoff(sgt(21, 23, 30), "06:00"), sgt(22, 6))
        self.assertEqual(cutoff(sgt(21, 0, 10), "06:00"), sgt(22, 6))  # never the same morning
        self.assertEqual(cutoff(datetime(2026, 10, 21, 17, 0, tzinfo=timezone.utc), "06:00"), sgt(23, 6))  # 01:00 on the 22nd in Singapore
        self.assertEqual(cutoff(sgt(21, 10), "09:30"), sgt(22, 9, 30))

    def check_cutoff(self, n: int, signed_up: datetime, before: datetime, at: datetime, **overrides) -> None:
        self.shopify.add(customer(n, registered=signed_up.astimezone(timezone.utc)))
        self.now = before
        self.assertEqual(self.run_sync("shopify_to_ac2", **overrides)["counts"].get("waiting_for_staff"), 1)
        self.assertEqual(self.ac2.creates, [])
        self.now = at
        self.run_sync("shopify_to_ac2", **overrides)
        self.assertEqual([m for m, _ in self.ac2.creates], [sg(n)])

    def test_late_evening_sign_up_waits_until_six(self):
        self.check_cutoff(47, sgt(21, 23, 30), sgt(22, 5, 59), sgt(22, 6))

    def test_configured_cutoff_time(self):
        self.check_cutoff(48, sgt(21, 10), sgt(22, 9, 29), sgt(22, 9, 30), deferred_create_local_time="09:30")

    def test_dry_run_after_the_cutoff_counts_what_would_be_created(self):
        self.shopify.add(customer(49))
        result = self.run_sync("shopify_to_ac2", ac2_create_enabled=False)
        self.assertEqual((result["counts"]["ac2_create_disabled"], result["counts"]["new_member_phone"]), (1, 1))
        self.assertNotIn("created_after_wait", result["counts"])
        self.assertNotIn("waiting_for_staff", result["counts"])

    def test_settings_are_validated(self):
        for value in ("6:00", "24:00", "06:60", "06:00 ", 600, None):
            with self.subTest(time=value), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(deferred_create_local_time=value)
            self.assertEqual(caught.exception.code, "sync_config_deferred_create_local_time_invalid")
        for value in ("", "A B", "X" * 21, "GUÉST", "-GUEST", None, 1):
            with self.subTest(member_type=ascii(value)), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(ac2_create_member_type=value)
            self.assertEqual(caught.exception.code, "sync_config_ac2_create_member_type_invalid")
        self.assertEqual(make_config(ac2_create_member_type="Default").ac2_create_member_type, "Default")

    def test_the_sync_has_no_way_to_change_an_existing_member(self):
        # Owner: never change MemberType (or anything) on a member staff created.
        bridge = (ROOT / "scripts" / "ac2_directlocal_member_bridge.ps1").read_text(encoding="utf-8")
        operations = re.search(r'ValidateSet\(([^)]*)\)\]\[string\]\$Operation', bridge).group(1)
        self.assertEqual(sorted(re.findall(r'"([a-z-]+)"', operations)),
                         sorted(["book-check", "pos-sync-status", "legacy-precheck", "next-member-no", "probe", "reconcile", "write-once", "sync-lookup", "sync-changelog",
                                 "sync-member-scan"]))  # BF2a: one more read, no write
        source = (ROOT / "directlocal" / "xb_member_sync.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?i)update_?member|edit_?member|change_?member_?type")
        member_script = (ROOT / "scripts" / "ac2_member_sync_member.ps1").read_text(encoding="utf-8")
        self.assertEqual((member_script.count(".SaveMember("), member_script.count(".NewMember(")), (1, 1))


class PossibleDuplicateTests(SyncTestCase):
    """Round 6: a staff-created member that appears after the sync created
    one for the same person (same phone, name rule) raises an alert; nothing
    is merged, linked or written."""

    def created_by_sync(self, n: int) -> str:
        self.shopify.add(customer(n, first="Mary Ann", last="Lee"))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(len(self.ac2.creates), 1)
        return self.ac2.creates[0][0]

    def test_a_later_staff_member_for_the_same_person_is_flagged(self):
        member_no = self.created_by_sync(50)
        self.ac2.add(sync.Ac2Member("STAFF50", "MARY ANN LEE", local(50)))
        self.now += timedelta(hours=2)
        result = self.run_sync("shopify_to_ac2")
        self.assertIn("possible_duplicate_member", result["alerts"])
        self.assertEqual(result["counts"]["possible_duplicate_member"], 1)
        self.assertEqual((len(self.ac2.creates), self.links()), (1, {gid(50): member_no}))

    def test_another_name_on_the_phone_is_not_flagged(self):
        self.created_by_sync(51)
        self.ac2.add(sync.Ac2Member("STAFF51", "John Lim", local(51)))
        self.now += timedelta(hours=2)
        self.assertNotIn("possible_duplicate_member", self.run_sync("shopify_to_ac2")["counts"])

    def test_the_watch_ends_after_seven_days(self):
        self.created_by_sync(52)
        self.ac2.add(sync.Ac2Member("STAFF52", "MARY ANN LEE", local(52)))
        self.now += timedelta(days=8)
        self.assertNotIn("possible_duplicate_member", self.run_sync("shopify_to_ac2")["counts"])

    def test_a_changelog_insert_for_a_sync_created_customer_is_flagged(self):
        self.run_sync("ac2_to_shopify")  # watermark
        self.created_by_sync(53)
        self.run_sync("ac2_to_shopify")  # our own insert: loop prevention
        self.ac2.add(sync.Ac2Member("STAFF53", "MARY ANN LEE", local(53)), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertIn("possible_duplicate_member", result["alerts"])
        self.assertEqual(self.shopify.created, [])
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM ac2_pending WHERE member_no = 'STAFF53'").fetchone()[:], ("SKIPPED", "possible_duplicate_member"))


class MemberNoTimeWindowTests(SyncTestCase):
    """Round 7 (Owner, 22 Oct 2026): shop staff key the member in AC2 on the
    spot. A Shopify sign-up links to the AC2 member whose MemberNo is exactly
    the sign-up's phone MemberNo when AC2 CreatedTime (Singapore local time,
    no offset) and the sign-up time (round 7c: the start_date metafield's
    createdAt; the ``signup`` helper sets both) are at most
    ``memberno_link_window_minutes`` (round 10: default 60, was 10; #268 row
    21: default 1440, 1 day) apart, either way. Name is not used. The same MemberNo outside the window: no
    link, no create, an alert. Only stored times are compared, so any run
    frequency works. Round 10 (Owner UAT r4): CreatedTime is when the New
    Member form opens, not when it is saved, so the window runs from form
    open."""

    def signup(self, n: int, at: datetime, **kwargs) -> sync.ShopifyCustomer:
        return self.shopify.add(replace(customer(n, registered=at, **kwargs), created_at=at))

    def staff(self, n: int, at: datetime | None, name: str | None = "SOMEONE ELSE") -> None:
        # Typed by staff; deliberately not the sign-up's name (name not used).
        self.ac2.add(sync.Ac2Member(sg(n), name, None, created_at=at))

    def pending(self, n: int):
        return self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid(n),)).fetchone()[:]

    def assert_linked(self, n: int, result: dict) -> None:
        self.assertEqual((self.links().get(gid(n)), self.ac2.creates), (sg(n), []))
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 1)
        self.assertEqual(result["alerts"], [])

    def assert_alerted(self, n: int, result: dict) -> None:
        self.assertEqual((self.links(), self.ac2.creates, self.ac2.generator_calls), ({}, [], 0))
        self.assertIn("memberno_exists_outside_window", result["alerts"])
        self.assertEqual(self.pending(n), ("SKIPPED", "memberno_exists_outside_window"))
        flagged = [r for r in result["refs"] if r["code"] == "memberno_exists_outside_window"]
        self.assertEqual(flagged, [{"ref": self.ledger.ref("c", gid(n)), "action": "skip", "code": "memberno_exists_outside_window", "member_no_masked": "*******" + sg(n)[-3:]}])
        self.assert_no_pii(result)

    def test_staff_two_minutes_before_sign_up_links(self):
        self.now = T0 + timedelta(hours=1)  # before the next-morning cutoff
        self.signup(60, T0)
        self.staff(60, T0 - timedelta(minutes=2))
        self.assert_linked(60, self.run_sync("shopify_to_ac2"))

    def test_staff_two_minutes_after_sign_up_links_without_a_name(self):
        self.now = T0 + timedelta(hours=1)
        self.signup(61, T0)
        self.staff(61, T0 + timedelta(minutes=2), name=None)
        self.assert_linked(61, self.run_sync("shopify_to_ac2"))

    def test_more_than_a_day_apart_alerts_and_never_creates(self):
        self.now = T0 + timedelta(days=1, hours=2)
        self.signup(62, T0)
        self.staff(62, T0 + timedelta(days=1, minutes=1))
        self.signup(63, T0)
        self.staff(63, T0 - timedelta(days=1, minutes=1))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(result["counts"]["memberno_exists_outside_window"], 2)
        self.assertEqual((self.pending(62), self.pending(63)), (("SKIPPED", "memberno_exists_outside_window"),) * 2)
        self.now = T0 + timedelta(days=3)  # long past the cutoff: still never created
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates, self.ac2.generator_calls), ({}, [], 0))
        self.assertEqual(result["alerts"], [])  # SKIPPED is final: alerted once, never re-read
        self.assertEqual((self.pending(62), self.pending(63)), (("SKIPPED", "memberno_exists_outside_window"),) * 2)

    def test_alert_shows_only_the_last_three_characters(self):
        self.now = T0 + timedelta(days=1, hours=2)
        self.signup(64, T0)
        self.staff(64, T0 + timedelta(days=1, minutes=1))
        self.assert_alerted(64, self.run_sync("shopify_to_ac2"))

    def test_at_a_60_minute_setting_exactly_60_links_and_a_millisecond_more_does_not(self):
        # #268 row 21: 60 is the rollback value; the boundary rule holds there.
        self.now = T0 + timedelta(hours=2)
        for n, offset in ((65, timedelta(minutes=60)), (66, -timedelta(minutes=60))):
            self.signup(n, T0)
            self.staff(n, T0 + offset)
        self.signup(67, T0)
        self.staff(67, T0 + timedelta(minutes=60, milliseconds=1))
        self.signup(68, T0)
        self.staff(68, T0 - timedelta(minutes=60, milliseconds=1))
        result = self.run_sync("shopify_to_ac2", memberno_link_window_minutes=60)
        self.assertEqual(self.links(), {gid(65): sg(65), gid(66): sg(66)})
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 2)
        self.assertEqual(result["counts"]["memberno_exists_outside_window"], 2)
        self.assertEqual(self.ac2.creates, [])

    def test_window_is_configurable_and_validated(self):
        self.assertEqual(make_config().memberno_link_window_minutes, 1440)
        self.now = T0 + timedelta(hours=1)
        self.signup(69, T0)
        self.staff(69, T0 + timedelta(minutes=11))
        result = self.run_sync("shopify_to_ac2", memberno_link_window_minutes=10)
        self.assertEqual((self.links(), result["counts"]["memberno_exists_outside_window"]), ({}, 1))
        self.signup(59, T0)
        self.staff(59, T0 + timedelta(minutes=11))
        result = self.run_sync("shopify_to_ac2", memberno_link_window_minutes=15)
        self.assertEqual(self.links(), {gid(59): sg(59)})
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 1)
        for bad in (0, 1441, "10", True, None, 10.5):
            with self.subTest(bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(memberno_link_window_minutes=bad)
            self.assertEqual(caught.exception.code, "sync_config_memberno_link_window_minutes_invalid")

    def test_form_opened_forty_five_minutes_before_the_sign_up_links_by_default(self):
        # Round 10 (Owner UAT r4): staff open the New Member form (CreatedTime),
        # the customer signs up on the phone, staff save later. 45 minutes
        # from form open to sign-up is inside the default 60-minute window.
        self.now = T0 + timedelta(hours=1)
        self.signup(57, T0)
        self.staff(57, T0 - timedelta(minutes=45))
        self.assert_linked(57, self.run_sync("shopify_to_ac2"))

    def test_staff_created_across_singapore_midnight_links(self):
        # Sign-up 23:58 Singapore time on 21 Oct (15:58Z); staff key the
        # member at 00:03 on 22 Oct Singapore time (AC2 stores it with no
        # offset). Read as UTC by mistake it would be 8 hours away.
        signed_up = datetime(2026, 10, 21, 15, 58, tzinfo=timezone.utc)
        self.now = signed_up + timedelta(hours=1)
        self.signup(70, signed_up)
        self.ac2.add(sync.Ac2Member(sg(70), "SOMEONE ELSE", None, created_at=sync.ac2_created_time("2026-10-22T00:03:00")))
        self.assert_linked(70, self.run_sync("shopify_to_ac2"))

    def test_daily_run_still_links_from_stored_times(self):
        # The only run of the day is long after both events and after the
        # next-morning cutoff: the stored times decide, not the run time.
        self.signup(71, T0)
        self.staff(71, T0 + timedelta(minutes=3))
        self.now = T0 + timedelta(days=1, hours=2)
        self.assertGreater(self.now, sync.deferred_create_cutoff(T0, "06:00"))
        self.assert_linked(71, self.run_sync("shopify_to_ac2"))

    def test_no_member_no_match_waits_then_is_created(self):
        # Round 6 behaviour unchanged when no AC2 MemberNo is the phone.
        self.now = T0 + timedelta(hours=1)
        self.signup(72, T0)
        self.assertEqual(self.run_sync("shopify_to_ac2")["counts"]["waiting_for_staff"], 1)
        self.now = T0 + timedelta(days=1)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual([c[0] for c in self.ac2.creates], [sg(72)])
        self.assertEqual(self.ac2.creates[0][1]["member_type"], "REGISTERED")
        self.assertIn("created_after_wait", result["alerts"])

    def test_no_phone_is_unchanged(self):
        # No phone: no MemberNo to compare, so a member staff keyed at the
        # same minute is never linked; wait, then the generator create.
        self.now = T0 + timedelta(hours=1)
        self.signup(73, T0, phone=None)
        self.ac2.add(sync.Ac2Member("STAFF73", "Alpha Tester", None, created_at=T0))
        self.assertEqual(self.run_sync("shopify_to_ac2")["counts"]["waiting_for_staff"], 1)
        self.now = T0 + timedelta(days=1)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual([c[0] for c in self.ac2.creates], ["M000201"])
        self.assertEqual(result["counts"]["no_phone_generator_member_no"], 1)
        self.assertIn("created_after_wait", result["alerts"])
        self.assertNotIn("memberno_and_created_time_match", result["counts"])

    def test_missing_created_time_never_links_or_creates(self):
        # Round 7c: the Shopify side is the sign-up time, which a registered
        # customer always has (no sign-up time never reaches this rule).
        self.now = T0 + timedelta(days=1)
        self.signup(74, T0)
        self.staff(74, None)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates), ({}, []))
        self.assertEqual(result["counts"]["created_time_missing"], 1)
        self.assertIn("created_time_missing", result["alerts"])

    def test_name_rule_applies_only_when_no_member_no_is_the_phone(self):
        # A legacy record holding the phone in MobilePhone under another
        # MemberNo still needs the 2-word name rule (shared-phone fallback).
        self.now = T0 + timedelta(days=1)
        self.signup(77, T0, first="Mary Ann", last="Lee")
        self.ac2.add(sync.Ac2Member("LEGACY77", "MARY ANN LEE", local(77), created_at=T0 - timedelta(days=900)))
        self.signup(78, T0, first="Mary Ann", last="Lee")
        self.ac2.add(sync.Ac2Member("LEGACY78", "John Lim", local(78), created_at=T0))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links()[gid(77)], "LEGACY77")
        self.assertEqual(result["counts"]["phone_and_name_match"], 1)
        self.assertEqual(result["counts"]["shared_phone_name_fallback"], 1)
        self.assertEqual([c[0] for c in self.ac2.creates], [sync.fallback_member_no(sg(78), "Mary Ann", "Lee")])


class OneDayMatchWindowTests(SyncTestCase):
    """#268 row 21 (owner INT-AUT268-007, 22 Dec 2026): staff sometimes key
    the member late, so ``memberno_link_window_minutes`` defaults to 1440 (1
    day; it was 60) and accepts 1 to 1440. Still exact phone MemberNo only,
    either way, the boundary included, in both directions. Sign-up T0 is
    10:00 Singapore time, so its next-morning cutoff is 06:00 the next day
    (T0 + 20 hours)."""

    def signup(self, n: int, at: datetime = T0) -> sync.ShopifyCustomer:
        return self.shopify.add(replace(customer(n, registered=at), created_at=at))

    def staff(self, member_no: str, at: datetime, *, log: bool = False) -> None:
        # Typed by staff; deliberately not the sign-up's name (name not used).
        self.ac2.add(sync.Ac2Member(member_no, "SOMEONE ELSE", None, created_at=at), log=log)

    def shopify_pending(self, n: int):
        row = self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid(n),)).fetchone()
        return None if row is None else row[:]

    def ac2_pending(self, member_no: str):
        row = self.ledger.conn.execute("SELECT state, code FROM ac2_pending WHERE member_no = ?", (member_no,)).fetchone()
        return None if row is None else row[:]

    def test_an_open_create_for_the_sign_up_holds_the_other_number_form(self):
        # PR 550 fix round 1 (G2 M1): the sync's 06:05 create for the sign-up
        # is UNCERTAIN (not landed); staff key the other number form 22 hours
        # after the sign-up. Never linked while that create may still land
        # (it would leave both forms in AutoCount, one an orphan): an alert.
        self.now = T0 - timedelta(days=2)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.now = T0 + timedelta(hours=1)
        self.shopify.add(customer(47))
        self.run_sync("shopify_to_ac2")  # waiting for staff
        real = self.ac2.create_member

        def uncertain(member_no, payload, *, write_id):  # sent, outcome unknown, not landed
            self.ac2.creates.append((member_no, dict(payload)))
            return "WRITE_OUTCOME_UNCERTAIN", "writer_timeout"

        self.ac2.create_member = uncertain
        self.now = T0 + timedelta(hours=20, minutes=5)
        self.run_sync("shopify_to_ac2")
        self.ac2.create_member = real
        self.assertIsNotNone(self.ledger.open_write_for_customer(gid(47)))
        self.staff(local(47), T0 + timedelta(hours=22), log=True)
        self.now = T0 + timedelta(hours=23)
        result = self.run_sync("both")
        self.assertEqual(self.links(), {}, "linked while the sync's own create for this sign-up may still land")
        self.assertEqual(self.ac2_pending(local(47)), ("SKIPPED", "ac2_customer_held_by_open_write"))
        self.assertIn("ac2_customer_held_by_open_write", result["alerts"])
        self.assertEqual(self.shopify.created, [])

    def killed_after_an_uncertain_create(self, n: int) -> None:
        """The sync's create for sign-up n is UNCERTAIN (not landed) and the
        process is stopped before the customer is marked SKIPPED."""

        self.now = T0 - timedelta(days=2)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.now = T0 + timedelta(hours=1)
        self.signup(n)
        self.run_sync("shopify_to_ac2")  # waiting for staff
        real = sync.SyncEngine._shopify_pending

        def killed(engine, customer_gid, state, code, **kwargs):
            if code == "ac2_write_uncertain":
                raise SystemExit("killed")
            return real(engine, customer_gid, state, code, **kwargs)

        self.now = T0 + timedelta(hours=20, minutes=5)
        with mock.patch.object(self.ac2, "create_member", lambda *args, **kwargs: ("WRITE_OUTCOME_UNCERTAIN", "writer_timeout")), \
                mock.patch.object(sync.SyncEngine, "_shopify_pending", killed), self.assertRaises(SystemExit):
            self.run_sync("shopify_to_ac2")
        self.assertEqual(self.shopify_pending(n)[0], "PENDING")
        self.assertIsNotNone(self.ledger.open_write_for_customer(gid(n)))

    def test_a_run_killed_after_its_uncertain_create_never_links_the_other_number_form(self):
        # PR 550 G2 L4 (#268 row 29).
        self.killed_after_an_uncertain_create(47)
        self.staff(local(47), T0 + timedelta(hours=20, minutes=10))
        self.now += timedelta(minutes=15)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {}, "linked while the sync's own create for this sign-up may still land")
        self.assertEqual(self.shopify_pending(47), ("SKIPPED", "customer_held_by_open_write"))
        self.assertEqual(result["alerts"], ["customer_held_by_open_write"])
        self.assert_no_pii(result)
        self.now += timedelta(minutes=15)
        self.assertEqual((self.run_sync("shopify_to_ac2")["alerts"], self.links()), ([], {}))  # alerted once, still held

    def test_a_held_sign_up_is_linked_once_its_create_landed_or_staff_renumber_their_record(self):
        # The runbook's step 4a: nothing is linked or created by hand.
        for landed in (True, False):
            with self.subTest(landed=landed):
                self.tearDown()
                self.setUp()
                self.killed_after_an_uncertain_create(47)
                self.staff(local(47), T0 + timedelta(hours=20, minutes=10))
                self.now += timedelta(minutes=15)
                self.run_sync("shopify_to_ac2")
                own = sync.Ac2Member(sg(47), "Alpha Tester", plus(sg(47)))
                if landed:
                    self.ac2.add(own)
                else:
                    self.ac2.members = []
                    self.ac2.add(own)  # the record staff keyed, renumbered, with the sign-up's name and phone
                self.now += timedelta(minutes=15)
                result = self.run_sync("shopify_to_ac2")
                self.assertEqual(result["counts"]["uncertain_write_resolved_linked"], 1)
                self.assertEqual((self.links(), self.ac2.creates), ({gid(47): sg(47)}, []))
                self.assertIsNone(self.ledger.open_write_for_customer(gid(47)))

    def test_default_is_one_day_and_the_range_is_1_to_1440(self):
        self.assertEqual(make_config().memberno_link_window_minutes, 1440)
        self.assertEqual(sync._BOUNDS["memberno_link_window_minutes"], (1, 1440))
        for good in (1, 60, 1440):
            self.assertEqual(make_config(memberno_link_window_minutes=good).memberno_link_window_minutes, good)
        for bad in (0, 1441, 10080):
            with self.subTest(bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(memberno_link_window_minutes=bad)
            self.assertEqual(caught.exception.code, "sync_config_memberno_link_window_minutes_invalid")

    def test_shopify_side_links_up_to_one_day_either_way_and_not_a_minute_more(self):
        offsets = {
            40: timedelta(hours=23, minutes=59), 41: -timedelta(hours=23, minutes=59),
            42: timedelta(days=1), 43: -timedelta(days=1),
            44: timedelta(days=1, minutes=1), 45: -timedelta(days=1, minutes=1),
        }
        for n, offset in offsets.items():
            self.signup(n)
            self.staff(sg(n), T0 + offset)
        self.now = T0 + timedelta(days=1, hours=1)  # after the latest keying
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(n): sg(n) for n in (40, 41, 42, 43)})
        self.assertEqual((self.ac2.creates, self.ac2.generator_calls), ([], 0))
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 4)
        self.assertEqual(result["counts"]["memberno_exists_outside_window"], 2)
        self.assertEqual((self.shopify_pending(44), self.shopify_pending(45)), (("SKIPPED", "memberno_exists_outside_window"),) * 2)
        flagged = sorted(r["member_no_masked"] for r in result["refs"] if r["code"] == "memberno_exists_outside_window")
        self.assertEqual(flagged, sorted("*******" + sg(n)[-3:] for n in (44, 45)))
        self.assert_no_pii(result)
        self.now = T0 + timedelta(days=3)  # later runs: still never created, never alerted again
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.ac2.creates, self.ac2.generator_calls, result["alerts"]), ([], 0, []))

    def test_ac2_side_links_up_to_one_day_either_way_and_not_a_minute_more(self):
        self.now = T0 - timedelta(days=2)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        offsets = {
            50: timedelta(hours=23, minutes=59), 51: -timedelta(hours=23, minutes=59),
            52: timedelta(days=1), 53: -timedelta(days=1),
            54: timedelta(days=1, minutes=1), 55: -timedelta(days=1, minutes=1),
        }
        for n, offset in offsets.items():
            self.signup(n)
            self.staff(sg(n), T0 + offset, log=True)
        self.now = T0 + timedelta(days=1, hours=1)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.links(), {gid(n): sg(n) for n in (50, 51, 52, 53)})
        self.assertEqual(self.shopify.created, [])
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 4)
        self.assertEqual([self.ac2_pending(sg(n)) for n in (50, 51, 52, 53)], [("DONE", "memberno_and_created_time_match")] * 4)
        self.assertEqual((self.ac2_pending(sg(54)), self.ac2_pending(sg(55))), (("SKIPPED", "memberno_exists_outside_window"),) * 2)
        self.assertIn("memberno_exists_outside_window", result["alerts"])
        self.assert_no_pii(result)

    def test_member_keyed_late_the_same_evening_links_instead_of_alerting(self):
        # The 19 Dec 2026 case: staff keyed the member 131 minutes after the
        # sign-up, well before the next-morning cutoff. Before row 21 this was
        # the memberno_exists_outside_window alert.
        self.now = T0 + timedelta(minutes=30)
        self.signup(46)
        self.assertEqual(self.run_sync("shopify_to_ac2")["counts"]["waiting_for_staff"], 1)
        self.staff(sg(46), T0 + timedelta(minutes=131))
        self.now = T0 + timedelta(hours=3)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates, result["alerts"]), ({gid(46): sg(46)}, [], []))
        self.assertEqual(self.shopify_pending(46), ("DONE", "memberno_and_created_time_match"))

    def test_next_morning_create_is_unchanged_and_a_later_keying_is_never_linked(self):
        # No member by the 06:00 cutoff: the sync creates it (phone MemberNo).
        # Staff keying the same person later the same day (the 8 digits, as
        # the 65 form is taken) is inside one day of the sign-up, but both
        # forms of the number are then in AutoCount: the conflict alert, no
        # second link, no Shopify create.
        self.now = T0 - timedelta(days=2)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.now = T0 + timedelta(hours=1)
        self.signup(47)
        self.assertEqual(self.run_sync("shopify_to_ac2")["counts"]["waiting_for_staff"], 1)
        self.now = T0 + timedelta(hours=20, minutes=5)  # just after 06:00 the next morning
        self.assertGreater(self.now, sync.deferred_create_cutoff(T0, "06:00"))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual([c[0] for c in self.ac2.creates], [sg(47)])
        self.assertIn("created_after_wait", result["alerts"])
        self.assertEqual(self.links(), {gid(47): sg(47)})
        self.staff(local(47), T0 + timedelta(hours=22), log=True)
        self.now = T0 + timedelta(hours=23)
        result = self.run_sync("both")
        self.assertEqual(self.links(), {gid(47): sg(47)})
        self.assertEqual((len(self.ac2.creates), self.shopify.created), (1, []))
        self.assertIn("memberno_conflict", result["alerts"])
        self.assertEqual(self.ac2_pending(local(47)), ("SKIPPED", "memberno_conflict"))

    def test_member_made_the_day_before_the_sign_up_links_and_an_older_one_still_alerts(self):
        # A walk-in keyed yesterday who signs up online today: linked. A
        # member from two days earlier is still an operator's call
        # (INT-AUT268-007: an older member is not linked by this rule).
        self.now = T0 + timedelta(hours=1)
        self.signup(48)
        self.staff(sg(48), T0 - timedelta(hours=23))
        self.signup(49)
        self.staff(sg(49), T0 - timedelta(days=2))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(48): sg(48)})
        self.assertEqual((self.ac2.creates, self.ac2.generator_calls), ([], 0))
        self.assertEqual(self.shopify_pending(49), ("SKIPPED", "memberno_exists_outside_window"))
        self.assertIn("memberno_exists_outside_window", result["alerts"])

    def test_two_sign_ups_for_one_phone_never_both_link_to_one_member(self):
        # Two Shopify sign-ups with the same phone 3 hours apart, one staff
        # member keyed in between: one link, and the other sign-up alerts
        # (never a second, silent link to the same member). AutoCount ->
        # Shopify sees two customers on the phone and links neither.
        twin = self.shopify.add(replace(customer(56, registered=T0 + timedelta(hours=3)), gid=gid(57), created_at=T0 + timedelta(hours=3)))
        self.signup(56)
        self.staff(sg(56), T0 + timedelta(hours=2))
        self.now = T0 + timedelta(hours=4)
        result = self.run_sync("shopify_to_ac2")
        links = self.links()
        self.assertEqual(list(links.values()), [sg(56)])
        self.assertIn(next(iter(links)), (gid(56), twin.gid))
        other = gid(57) if gid(56) in links else gid(56)
        self.assertIn("member_linked_to_other_customer", result["alerts"])
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (other,)).fetchone()[:],
                         ("SKIPPED", "member_linked_to_other_customer"))
        self.assertEqual(self.ac2.creates, [])

    def test_two_sign_ups_for_one_phone_on_the_ac2_side_link_neither(self):
        self.now = T0 - timedelta(days=2)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.shopify.add(replace(customer(58, registered=T0 + timedelta(hours=3)), gid=gid(59), created_at=T0 + timedelta(hours=3)))
        self.signup(58)
        self.staff(sg(58), T0 + timedelta(hours=2), log=True)
        self.now = T0 + timedelta(hours=4)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.links(), self.shopify.created), ({}, []))
        self.assertEqual(result["counts"]["shopify_phone_on_multiple_customers"], 1)
        self.assertEqual(self.ac2_pending(sg(58)), ("SKIPPED", "shopify_phone_on_multiple_customers"))

    def test_a_second_sign_up_within_a_day_of_the_sync_create_alerts(self):
        # The sync created the member for the first sign-up at the cutoff; a
        # second sign-up with the same phone a few hours later is inside one
        # day of that create, but the member is already linked: an alert.
        self.now = T0 + timedelta(hours=20, minutes=5)
        self.signup(60)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(60): sg(60)})
        # AutoCount stamps the created record's CreatedTime (the fake leaves it empty).
        self.ac2.members = [replace(m, created_at=self.now) if m.member_no == sg(60) else m for m in self.ac2.members]
        self.shopify.add(replace(customer(60, registered=T0 + timedelta(hours=23)), gid=gid(61), created_at=T0 + timedelta(hours=23)))
        self.now = T0 + timedelta(hours=23, minutes=30)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(60): sg(60)})
        self.assertIn("member_linked_to_other_customer", result["alerts"])
        self.assertEqual(self.shopify_pending(61), ("SKIPPED", "member_linked_to_other_customer"))
        self.assertEqual(len(self.ac2.creates), 1)

    def test_a_pair_already_skipped_is_not_read_again_after_the_window_grows(self):
        # Changing the setting does not reopen a pair SKIPPED under the old
        # window: the customer is not read again (operator route, docs).
        self.now = T0 + timedelta(hours=3)
        self.signup(62)
        self.staff(sg(62), T0 + timedelta(minutes=131))
        first = self.run_sync("shopify_to_ac2", memberno_link_window_minutes=60)
        self.assertIn("memberno_exists_outside_window", first["alerts"])
        self.assertEqual(self.shopify_pending(62), ("SKIPPED", "memberno_exists_outside_window"))
        self.now = T0 + timedelta(hours=4)
        second = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), second["alerts"]), ({}, []))
        self.assertEqual(self.shopify_pending(62), ("SKIPPED", "memberno_exists_outside_window"))


class PlusMemberNoSignUpTests(SyncTestCase):
    """#268 row 56 (G0 older-link F1): a member number typed with a ``+`` is the person's phone, so
    their online sign-up never makes a second AutoCount member."""

    def sign_up(self, member_no: str, phone: str, *, name="Alpha Tester", first="Alpha", last="Tester", staff=timedelta(minutes=5), mobile=None):
        self.shopify.add(customer(1, first=first, last=last, phone=phone))
        self.ac2.add(sync.Ac2Member(member_no, name, mobile, created_at=None if staff is None else T0 + staff))
        return self.run_sync("shopify_to_ac2")

    def fresh(self) -> None:
        self.tearDown()
        self.setUp()

    def test_no_second_member_whatever_the_name_or_time(self):
        for kind, digits in (("65", sg(1)), ("foreign", FOREIGN_DIGITS)):
            for first, last in (("Alpha", None), ("Bravo", "Other"), ("Alpha", "Tester")):
                for staff in (timedelta(minutes=5), timedelta(days=-400), None):
                    for typed in (plus(digits), " " + plus(digits)):
                        with self.subTest(kind=kind, first=first, last=last, staff=staff, space=typed[0] == " "):
                            self.fresh()
                            self.sign_up(typed, plus(digits), first=first, last=last, staff=staff)
                            self.assertEqual((self.ac2.creates, len(self.ac2.members)), ([], 1))

    @staticmethod
    def typed_with_gaps(digits: str) -> tuple[str, ...]:
        code, rest = digits[:2], digits[2:]
        return (f"+{code} {rest}", f"+{code}-{rest}", f"+{code} {rest[:4]} {rest[4:]}", f"+{code}-{rest[:4]}-{rest[4:]}",
                f"+{code}.{rest[:4]}.{rest[4:]}", f"+({code}) {rest[:4]}-{rest[4:]}", f"(+{code}) {rest[:4]} {rest[4:]}", f"+ {code} ({rest})",
                # row 63
                f"+{code}\u2013{rest[:4]}\u2014{rest[4:]}", f"+{code}\u00a0{rest}", f"+{code}\t{rest}", f"+{code}/{rest[:4]}/{rest[4:]}", f"+{code} [{rest}]",
                f"[+{code}] {rest}", f"+{code}(0){rest}", f"+{code} (0) {rest}", f"++{code}{rest}", f"+{code} +{rest}")

    def test_no_second_member_when_the_plus_number_is_typed_with_gaps(self):
        # PR 596 review M1: the reviewer's 32 cases (the first four shapes), and dots and brackets.
        for digits in (sg(1), FOREIGN_DIGITS):
            for typed in self.typed_with_gaps(digits):
                for last in (None, "Tester"):
                    for staff in (timedelta(minutes=5), timedelta(days=-400)):
                        with self.subTest(shape=re.sub("[0-9]", "9", typed), full_name=last is not None, staff=staff):
                            self.fresh()
                            self.sign_up(typed, plus(digits), last=last, staff=staff)
                            self.assertEqual((len(self.ac2.creates), len(self.ac2.members)), (0, 1))

    def test_a_plus_number_typed_with_gaps_is_decided_as_one_without(self):
        # The same link, or the same case for the owner, as for "+" and the digits alone.
        for digits in (sg(1), FOREIGN_DIGITS):
            for staff, last in ((timedelta(minutes=5), None), (timedelta(days=-400), None), (None, None), (timedelta(minutes=5), "Tester")):
                answers = set()
                for typed in (plus(digits), *self.typed_with_gaps(digits)):
                    self.fresh()
                    result = self.sign_up(typed, plus(digits), last=last, staff=staff)
                    answers.add((tuple(self.links().values()) == (typed,), tuple(result["alerts"])))
                with self.subTest(length=len(digits), staff=staff, full_name=last is not None):
                    self.assertEqual(len(answers), 1, answers)

    def test_a_number_that_only_looks_alike_when_tidied_is_another_person(self):
        # The lookup finds these; the rule reads the number itself. No "+": as before, a new member.
        for typed in ("60-12000000-1", "(60) 120 000 001", plus(FOREIGN_DIGITS) + "/2", plus(FOREIGN_DIGITS[:-1]) + "/" + FOREIGN_DIGITS[-1],
                      plus(FOREIGN_DIGITS[:-2]) + "/" + FOREIGN_DIGITS[-2:] + "/3"):
            with self.subTest(shape=re.sub("[0-9]", "9", typed)):
                self.fresh()
                self.sign_up(typed, plus(FOREIGN_DIGITS), first="Bravo", last="Other")
                self.assertEqual([number for number, _ in self.ac2.creates], [FOREIGN_DIGITS])

    def test_keyed_within_the_window_links_by_time_as_the_plain_number_does(self):
        for digits in (sg(1), FOREIGN_DIGITS):
            for typed in (digits, plus(digits)):
                with self.subTest(length=len(digits), plus=typed[0] == "+"):
                    self.fresh()
                    result = self.sign_up(typed, plus(digits), first="Alpha", last=None)
                    self.assertEqual((self.links(), result["counts"].get("memberno_and_created_time_match")), ({gid(1): typed}, 1))

    def test_keyed_outside_the_window_is_kept_for_the_owner(self):
        for digits in (sg(1), FOREIGN_DIGITS):
            with self.subTest(length=len(digits)):
                self.fresh()
                result = self.sign_up(plus(digits), plus(digits), first="Alpha", last=None, staff=timedelta(days=-400))
                self.assertEqual((self.links(), result["alerts"]), ({}, ["memberno_exists_outside_window"]))
                self.assertIsNotNone(self.ledger.missed_match_case(self.ledger.ref("c", gid(1))))

    def test_links_made_today_are_made_the_same_way(self):
        # +65 with the full name, any day; and a plain number wins over a "+" one.
        self.sign_up(plus(sg(1)), plus(sg(1)), staff=timedelta(days=-400))
        self.assertEqual([tuple(row) for row in self.ledger.conn.execute("SELECT member_no, origin, code FROM links")],
                         [(plus(sg(1)), "matched", "phone_and_name_match")])
        self.fresh()
        self.ac2.add(sync.Ac2Member(plus(sg(1)), "Bravo Other", None, created_at=T0))
        self.sign_up(sg(1), plus(sg(1)))
        self.assertEqual(self.links(), {gid(1): sg(1)})

    def test_two_plus_records_are_a_conflict(self):
        self.ac2.add(sync.Ac2Member(" " + plus(FOREIGN_DIGITS), "Bravo Other", None, created_at=T0))
        result = self.sign_up(plus(FOREIGN_DIGITS), plus(FOREIGN_DIGITS))
        self.assertEqual((self.links(), self.ac2.creates, result["alerts"]), ({}, [], ["memberno_conflict"]))

    def test_other_people_still_get_a_member(self):
        self.ac2.add(sync.Ac2Member(plus(FOREIGN_DIGITS) + "5", "Bravo Other", None, created_at=T0))  # another number
        self.shopify.add(customer(1, phone=plus(FOREIGN_DIGITS)))
        self.run_sync("shopify_to_ac2")
        self.assertEqual([number for number, _ in self.ac2.creates], [FOREIGN_DIGITS])


class Ac2CreatedTimeTests(unittest.TestCase):
    """VM fact (G0, 22 Oct 2026): dbo.Member.CreatedTime is a datetime in
    Singapore local time with no offset, millisecond precision. The bridge
    sends it as CONVERT(varchar(23), CreatedTime, 126); the sync reads it as
    Asia/Singapore (UTC+8) and compares in UTC."""

    def test_singapore_local_time_becomes_utc(self):
        utc = timezone.utc
        self.assertEqual(sync.ac2_created_time("2026-10-21T10:02:00.123"), datetime(2026, 10, 21, 2, 2, 0, 123000, tzinfo=utc))
        self.assertEqual(sync.ac2_created_time("2026-10-21T10:02:00"), datetime(2026, 10, 21, 2, 2, tzinfo=utc))  # style 126 drops .000
        self.assertEqual(sync.ac2_created_time("2026-10-22T00:05:00.5"), datetime(2026, 10, 21, 16, 5, 0, 500000, tzinfo=utc))
        self.assertEqual(sync.ac2_created_time("2026-10-22T07:59:59.997"), datetime(2026, 10, 21, 23, 59, 59, 997000, tzinfo=utc))
        self.assertEqual(sync.ac2_created_time("2027-01-01T03:00:00"), datetime(2026, 12, 31, 19, 0, tzinfo=utc))  # across the year
        self.assertEqual(sync.ac2_created_time("2026-10-22T00:05:00").utcoffset(), timedelta(0))

    def test_anything_else_is_unreadable(self):
        for bad in (None, "", 20261021, "2026-10-21 10:02:00", "2026-10-21T10:02:00+08:00", "2026-10-21T10:02:00Z", "2026-10-21T10:02",
                    "2026-13-01T00:00:00", "2026-10-21T24:00:00", "2026-10-21T10:02:00.1234", " 2026-10-21T10:02:00", "2026-10-21T10:02:00\n"):
            with self.subTest(bad=bad):
                self.assertIsNone(sync.ac2_created_time(bad))

    def test_bridge_lookup_rows_carry_the_created_time(self):
        class Process:
            returncode = 0
            pid = 1

            def communicate(self, data, timeout=None):
                rows = [{"member_no": sg(80), "name": None, "mobile_phone": None, "email_address": None, "dob": None, "created_time": "2026-10-21T10:02:00.123"},
                        {"member_no": sg(81), "name": None, "mobile_phone": None, "email_address": None, "dob": None, "created_time": None}]
                return (json.dumps({"members": rows}).encode(), b"")

        client = sync.SyncBridgeClient(["powershell.exe"], autocount_book=TEST_BOOK, claims=Path("."), env={}, popen=lambda args, **kwargs: Process())
        members = client.lookup(sg(80), [])
        self.assertEqual([m.created_at for m in members], [datetime(2026, 10, 21, 2, 2, 0, 123000, tzinfo=timezone.utc), None])


class SignUpTimeWindowTests(SyncTestCase):
    """Round 7c (Owner, 22 Oct 2026): the window compares AC2 CreatedTime with
    the sign-up time the sync already reads (``registration_at``, the
    ``membership.start_date`` metafield's ``createdAt``), not
    Customer.createdAt; a MemberNo of the 8 Singapore digits without ``65``
    is the same number; a foreign ``+`` number gets the same rule."""

    def staff(self, member_no: str, at: datetime) -> None:
        self.ac2.add(sync.Ac2Member(member_no, "SOMEONE ELSE", None, created_at=at))

    def test_an_older_shopify_account_links_by_its_sign_up_time(self):
        # customer(): account made 400 days before the sign-up at T0.
        self.now = T0 + timedelta(hours=1)
        self.shopify.add(customer(80))
        self.staff(sg(80), T0 + timedelta(minutes=2))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates), ({gid(80): sg(80)}, []))
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 1)

    def test_customer_created_at_alone_never_links(self):
        # Account made at T0, sign-up (start_date metafield) 2 days later:
        # staff keyed the member at T0 + 1 min, near the account's createdAt
        # but outside the default 1-day window of the sign-up (#268 row 21).
        self.now = T0 + timedelta(days=2, hours=1)
        self.shopify.add(replace(customer(81, registered=T0 + timedelta(days=2)), created_at=T0))
        self.staff(sg(81), T0 + timedelta(minutes=1))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates), ({}, []))
        self.assertIn("memberno_exists_outside_window", result["alerts"])

    def test_eight_digit_member_no_is_the_same_number(self):
        self.now = T0 + timedelta(hours=1)
        self.shopify.add(customer(82))
        self.staff(local(82), T0 - timedelta(minutes=3))
        self.shopify.add(customer(83))
        self.staff(local(83), T0 - timedelta(days=1, minutes=1))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(82): local(82)})
        self.assertEqual(self.ac2.creates, [])
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 1)
        flagged = [r for r in result["refs"] if r["code"] == "memberno_exists_outside_window"]
        self.assertEqual([r["member_no_masked"] for r in flagged], ["*****" + local(83)[-3:]])
        self.assert_no_pii(result)

    def test_both_forms_of_the_number_alert_as_a_conflict(self):
        self.now = T0 + timedelta(days=1)  # past the cutoff: still never created
        self.shopify.add(customer(84))
        self.staff(sg(84), T0)
        self.staff(local(84), T0)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates), ({}, []))
        self.assertIn("memberno_conflict", result["alerts"])
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid(84),)).fetchone()[:], ("SKIPPED", "memberno_conflict"))

    def test_foreign_numbers_get_the_same_window(self):
        other = "60" + "1" + "2000" + "0002"  # a second fake foreign number
        self.now = T0 + timedelta(hours=1)
        self.shopify.add(customer(85, phone=plus(FOREIGN_DIGITS)))
        self.staff(FOREIGN_DIGITS, T0 + timedelta(days=1))
        self.shopify.add(customer(86, phone=plus(other)))
        self.staff(other, T0 - timedelta(days=1, seconds=1))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(85): FOREIGN_DIGITS})
        self.assertEqual(self.ac2.creates, [])
        self.assertIn("memberno_exists_outside_window", result["alerts"])


class InitialLinkTests(SyncTestCase):
    """Round 7c (Owner, 22 Oct 2026): before the window rule applies, the
    Shopify customers made before the cutover (Customer.createdAt <
    shopify_cutover_utc, any tag) are linked once to the AC2 member whose
    MemberNo is their phone (65 + 8 digits, or the 8 digits), with no time
    or name rule. Dry run by default; applying needs initial_link_enabled.
    Link-only: only ledger links are written. A conflict alerts, never
    merges. Shopify -> AC2 waits until an applied pass has completed."""

    def setUp(self):
        super().setUp()
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM watermarks WHERE name = 'initial_link_completed_at'")
        self.shopify.page_limit = None

    def historical(self, n: int, *, phone="sg", updated=None) -> sync.ShopifyCustomer:
        item = customer(n, phone=phone, tags=())
        made = CUTOVER - timedelta(days=30)
        return self.shopify.add(replace(item, created_at=made, updated_at=updated or made, registration_at=None, registration_value=None))

    def member(self, member_no: str, name: str = "WHOEVER TYPED") -> None:
        self.ac2.add(sync.Ac2Member(member_no, name, None, created_at=T0 - timedelta(days=900)))

    def link_codes(self) -> dict:
        return {row[0]: (row[1], row[2], row[3]) for row in self.ledger.conn.execute("SELECT customer_gid, member_no, origin, code FROM links")}

    def initial_link(self, *, apply: bool, **overrides) -> dict:
        return self.engine(**overrides).initial_link(apply=apply)

    def test_shopify_to_ac2_waits_for_the_initial_link(self):
        self.shopify.add(customer(1))
        result = self.run_sync("shopify_to_ac2")
        self.assertIn("initial_link_not_complete", result["alerts"])
        self.assertEqual((self.ac2.lookups, self.ac2.creates, self.links(), self.shopify.searches), (0, [], {}, []))

    def test_dry_run_counts_and_lists_masked_and_writes_nothing(self):
        self.historical(20)
        self.member(sg(20))
        self.historical(21)
        self.member(local(21))  # the 8 digits without 65: the same number
        self.historical(22, phone=None)
        self.historical(23)  # no AC2 member
        self.shopify.add(replace(customer(24), created_at=T0))  # made after the cutover: not historical
        self.member(sg(24))
        result = self.initial_link(apply=False)
        self.assertEqual(result["mode"], "dry_run")
        counts = result["counts"]
        self.assertEqual((counts["initial_link_would_link"], counts["initial_link_no_phone"], counts["initial_link_no_member"]), (2, 1, 1))
        self.assertEqual(sorted(r["member_no_masked"] for r in result["refs"] if r["action"] == "would_link"),
                         sorted(["*******" + sg(20)[-3:], "*****" + local(21)[-3:]]))
        self.assertEqual((self.links(), self.ac2.creates, self.shopify.created), ({}, [], []))
        self.assertIsNone(self.ledger.watermark("initial_link_completed_at"))
        self.assert_no_pii(result)

    def test_the_search_asks_only_for_filters_that_shopify_knows(self):
        # #268 row 127: Shopify ignores ``created_at`` in a customer search.
        # The cutover is kept by the pass's own check, in every page.
        for n, minutes in ((39, 1), (40, 2)):
            self.historical(n, updated=CUTOVER - timedelta(minutes=60 - minutes))
            self.member(sg(n))
        self.shopify.add(replace(customer(41), created_at=CUTOVER))  # made at the cutover: a sign-up of the live run
        self.member(sg(41))
        self.shopify.page_limit = 1
        self.initial_link(apply=True, initial_link_enabled=True)
        self.shopify.page_limit = None
        self.assertTrue(self.initial_link(apply=True, initial_link_enabled=True)["complete"])
        self.assertEqual(set(self.links()), {gid(39), gid(40)})
        self.assertEqual(len(self.shopify.searches), 2)
        for search in self.shopify.searches:
            self.assertRegex(search, r"\Aupdated_at:>='[^']+'\Z")

    def test_apply_needs_its_own_owner_gate(self):
        self.historical(25)
        self.member(sg(25))
        with self.assertRaises(dl.DirectLocalError) as caught:
            self.initial_link(apply=True)
        self.assertEqual(caught.exception.code, "initial_link_disabled")
        self.assertEqual(self.links(), {})
        self.assertFalse(make_config().initial_link_enabled)

    def test_apply_links_by_member_no_without_time_or_name_and_writes_nothing_else(self):
        self.historical(26)
        self.member(sg(26))
        self.historical(27)
        self.member(local(27))
        result = self.initial_link(apply=True, initial_link_enabled=True)
        self.assertEqual(result["mode"], "apply")
        self.assertEqual(self.link_codes(), {gid(26): (sg(26), "matched", "initial_link_member_no"), gid(27): (local(27), "matched", "initial_link_member_no")})
        self.assertEqual(result["counts"]["initial_link_linked"], 2)
        self.assertEqual((self.ac2.creates, self.ac2.generator_calls, self.shopify.created, result["writes"]), ([], 0, [], 0))
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0], 0)
        self.assertIsNotNone(self.ledger.watermark("initial_link_completed_at"))
        # Later the customer signs up: already linked, no window rule, no alert.
        self.shopify.add(replace(self.shopify.customers[gid(26)], tags=("member-mg",), registration_at=T0, registration_value="2026-10-21"))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(result["alerts"], [])
        self.assertEqual(self.ac2.creates, [])

    def test_conflicts_alert_and_never_link(self):
        self.historical(28)
        self.member(sg(28))
        self.member(local(28))  # both forms in AC2
        self.historical(29)
        self.member(sg(29))
        with self.ledger.tx() as conn:  # that member is already linked to another customer
            self.ledger.add_link(conn, gid(97), sg(29), "matched", "test")
        result = self.initial_link(apply=True, initial_link_enabled=True)
        self.assertEqual(result["counts"]["initial_link_member_no_conflict"], 2)
        self.assertIn("initial_link_member_no_conflict", result["alerts"])
        self.assertEqual(self.links(), {gid(97): sg(29)})
        self.assert_no_pii(result)

    def test_an_unfinished_pass_resumes_and_keeps_the_sync_waiting(self):
        for n, minutes in ((30, 1), (31, 2), (32, 3)):
            self.historical(n, updated=CUTOVER - timedelta(minutes=60 - minutes))
            self.member(sg(n))
        self.shopify.page_limit = 2
        first = self.initial_link(apply=True, initial_link_enabled=True)
        self.assertFalse(first["complete"])
        self.assertIsNone(self.ledger.watermark("initial_link_completed_at"))
        self.assertIn("initial_link_not_complete", self.run_sync("shopify_to_ac2")["alerts"])
        second = self.initial_link(apply=True, initial_link_enabled=True)
        self.assertTrue(second["complete"])
        self.assertEqual(set(self.links()), {gid(30), gid(31), gid(32)})
        self.assertIsNotNone(self.ledger.watermark("initial_link_completed_at"))
        self.assertIsNone(self.ledger.watermark("initial_link_updated_at"))  # a later pass starts again

    def test_dry_runs_resume_then_start_again_and_never_link(self):
        for n, minutes in ((36, 1), (37, 2), (38, 3)):
            self.historical(n, updated=CUTOVER - timedelta(minutes=60 - minutes))
            self.member(sg(n))
        self.shopify.page_limit = 2
        counts = [self.initial_link(apply=False)["counts"].get("initial_link_would_link", 0) for _ in range(3)]
        # Pages 1 (2 customers), 2 (the cursor customer again + the last), then a fresh pass.
        self.assertEqual(counts, [2, 2, 2])
        self.assertEqual((self.links(), self.ledger.watermark("initial_link_completed_at")), ({}, None))
        self.assertIsNone(self.ledger.watermark("initial_link_updated_at"))

    def test_a_stuck_cursor_alerts(self):
        for n in (33, 34, 35):
            self.historical(n)  # all updated at the same instant
        self.shopify.page_limit = 2
        self.initial_link(apply=True, initial_link_enabled=True)
        result = self.initial_link(apply=True, initial_link_enabled=True)
        self.assertIn("initial_link_cursor_stuck", result["alerts"])
        self.assertIsNone(self.ledger.watermark("initial_link_completed_at"))

    def test_cli_runs_a_dry_run_unless_apply_is_given(self):
        temp = Path(tempfile.mkdtemp(prefix="xb-member-sync-cli-"))
        self.addCleanup(shutil.rmtree, temp, True)
        path = temp / "config.json"
        path.write_text(json.dumps(config_value()), encoding="utf-8")
        engine = mock.Mock()
        engine.initial_link.return_value = {"alerts": []}
        with mock.patch.object(sync, "_state_root", return_value=temp), mock.patch.object(sync, "SyncLedger"), \
                mock.patch.object(sync, "build_real_engine", return_value=engine), redirect_stdout(io.StringIO()):
            self.assertEqual(sync.main(["initial-link", "--config", str(path)]), 0)
            engine.initial_link.assert_called_once_with(apply=False)
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(sync.main(["initial-link", "--apply", "--config", str(path)]), 2)
            self.assertEqual(json.loads(out.getvalue()), {"status": "refused", "code": "initial_link_disabled"})
            self.assertEqual(engine.initial_link.call_count, 1)  # refused before any engine call


class StaffMemberBeforeSignUpLinkTests(SyncTestCase):
    """Round 8, G2 H1: with ChangeLog reads and Shopify creates on, AC2 ->
    Shopify must never turn a staff-keyed member into a second Shopify
    customer. When the member's MemberNo is exactly a phone form (65 + 8
    digits or the 8 digits) and a Shopify customer or a pending sign-up has
    that phone, AC2 -> Shopify creates nothing: it links by the Shopify ->
    AC2 rule (exact MemberNo + CreatedTime within the window of the sign-up
    time), otherwise it holds the member and alerts."""

    def setUp(self):
        super().setUp()
        self.now = T0 + timedelta(hours=1)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark

    def sign_up(self, n: int, *, pending_metafield=False, tags=("member-mg",)) -> sync.ShopifyCustomer:
        item = replace(customer(n, tags=tags), created_at=T0)
        if pending_metafield:
            item = replace(item, registration_at=None, registration_value=None)
        return self.shopify.add(item)

    def staff(self, member_no: str, at: datetime, email: str | None = None) -> None:
        # Staff key the member at the till with a name typed differently.
        # BF2a: a walk-in that should be created needs an email.
        self.ac2.add(sync.Ac2Member(member_no, "SOMEONE ELSE", None, email, created_at=at), log=True)

    def ac2_pending(self, member_no: str):
        row = self.ledger.conn.execute("SELECT state, code FROM ac2_pending WHERE member_no = ?", (member_no,)).fetchone()
        return None if row is None else row[:]

    def test_g2_repro_metafield_pending_never_creates_a_duplicate(self):
        self.sign_up(90, pending_metafield=True)
        self.staff(sg(90), T0 + timedelta(minutes=2))
        first = self.run_sync("both")
        self.assertEqual((self.shopify.created, self.links()), ([], {}))
        self.assertIn("ac2_member_held_for_sign_up", first["alerts"])
        self.assertEqual(self.ac2_pending(sg(90)), ("PENDING", "held_for_sign_up"))
        # The start_date metafield appears: Shopify -> AC2 links by time and
        # AC2 -> Shopify then finds the member linked.
        self.shopify.add(replace(self.shopify.customers[gid(90)], registration_at=T0, registration_value="2026-10-21"))
        self.now += timedelta(hours=1)
        second = self.run_sync("both")
        self.assertEqual((self.links(), self.shopify.created, self.ac2.creates), ({gid(90): sg(90)}, [], []))
        self.assertEqual(second["counts"]["memberno_and_created_time_match"], 1)
        self.assertEqual(self.ac2_pending(sg(90)), ("DONE", "already_linked"))
        self.assertEqual(second["alerts"], [])

    def test_ac2_side_links_by_time_when_it_runs_first(self):
        self.sign_up(91)
        self.staff(sg(91), T0 + timedelta(minutes=3))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.links(), self.shopify.created), ({gid(91): sg(91)}, []))
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 1)
        self.assertEqual(self.ac2_pending(sg(91)), ("DONE", "memberno_and_created_time_match"))
        self.assertEqual(self.run_sync("shopify_to_ac2")["counts"]["shopify_already_linked"], 1)

    def test_eight_digit_member_no_links_by_time_too(self):
        self.sign_up(92)
        self.staff(local(92), T0 - timedelta(minutes=4))
        self.run_sync("ac2_to_shopify")
        self.assertEqual((self.links(), self.shopify.created), ({gid(92): local(92)}, []))

    def test_outside_the_window_alerts_and_never_creates(self):
        self.sign_up(93)
        self.staff(sg(93), T0 - timedelta(days=1, minutes=1))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.links(), self.shopify.created), ({}, []))
        self.assertIn("memberno_exists_outside_window", result["alerts"])
        self.assertEqual(self.ac2_pending(sg(93)), ("SKIPPED", "memberno_exists_outside_window"))
        self.assert_no_pii(result)

    def test_a_pending_sign_up_missing_from_the_phone_search_is_not_duplicated(self):
        self.sign_up(94)
        self.run_sync("shopify_to_ac2")  # the sign-up is now a pending (waiting) customer
        self.shopify.unindexed.add(gid(94))  # Shopify's phone search does not show it yet
        self.staff(sg(94), T0 + timedelta(minutes=1))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.links(), self.shopify.created), ({gid(94): sg(94)}, []))
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 1)

    def test_an_existing_customer_who_is_not_a_sign_up_is_held_with_an_alert(self):
        # An older non-member Shopify account with the phone: no sign-up time
        # within the window (its createdAt stands in), so no link and no create.
        self.shopify.add(replace(customer(95, tags=()), created_at=T0 - timedelta(days=30), registration_at=None, registration_value=None))
        self.staff(sg(95), T0)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.links(), self.shopify.created), ({}, []))
        self.assertIn("memberno_exists_outside_window", result["alerts"])

    def test_a_held_member_without_a_sign_up_time_ends_after_the_bounded_wait(self):
        self.sign_up(96, pending_metafield=True)
        self.shopify.customers[gid(96)] = replace(self.shopify.customers[gid(96)], created_at=T0 - timedelta(days=2))
        self.staff(sg(96), T0)
        for _ in range(sync.REGISTRATION_WAIT_MAX_CHECKS - 1):
            self.assertIn("ac2_member_held_for_sign_up", self.run_sync("ac2_to_shopify")["alerts"])
        result = self.run_sync("ac2_to_shopify")  # wait spent: createdAt decides, two days off
        self.assertIn("memberno_exists_outside_window", result["alerts"])
        self.assertEqual((self.links(), self.shopify.created), ({}, []))
        self.assertEqual(self.ac2_pending(sg(96)), ("SKIPPED", "memberno_exists_outside_window"))

    def test_customer_linked_to_another_member_alerts_on_both_sides(self):
        self.sign_up(97)
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(97), "OTHER97", "matched", "test")
        self.staff(sg(97), T0)
        result = self.run_sync("ac2_to_shopify")
        self.assertIn("shopify_customer_linked_to_other_member", result["alerts"])
        self.assertEqual(self.shopify.created, [])
        # Shopify -> AC2: the exact MemberNo is already linked to another customer.
        self.sign_up(98)
        self.ac2.add(sync.Ac2Member(sg(98), "SOMEONE ELSE", None, created_at=T0))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(88), sg(98), "matched", "test")
        result = self.run_sync("shopify_to_ac2")
        self.assertIn("member_linked_to_other_customer", result["alerts"])

    def test_name_rule_still_decides_when_the_member_no_is_not_a_phone_form(self):
        # A till member with a generator number and the phone in MobilePhone:
        # the round 7 name rule (unchanged): another name -> BF2a: held for a
        # person (was: a separate customer without the phone).
        self.sign_up(99)
        self.ac2.add(sync.Ac2Member("M000999", "Charlie Holder", local(99)), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"]["ac2_phone_on_other_customer"], 1)




class XtLedgerTestCase(SyncTestCase):
    """A world with the XT till status tool's own ledger (its class and schema), never a hand-made table."""

    def setUp(self):
        super().setUp()
        import xb_xt_till_status as xt

        self.xt = xt
        self.xt_root = self.temp / "xt"
        self.xt_root.mkdir()
        raw = json.loads((ROOT / "config" / "xt_till_status.example.json").read_text(encoding="utf-8"))
        raw.pop("_comment", None)
        raw.update({"state_root": str(self.xt_root), "member_sync_state_root": str(self.temp / "sync"),
                    "member_core_state_root": str(self.temp / "core"), "autocount_book": TEST_BOOK})
        raw["shopify"] = {**raw["shopify"], "store_gid": STORE, "shop_domain": DOMAIN}
        self.xt_config = xt.parse_config(raw)
        self.xt_ledger = xt.XtLedger(self.xt_root, clock=lambda: self.now)
        self.xt_ledger.init_meta(self.xt_config)
        # A temp folder, not a private root on the VM (as the XT tool's own tests do).
        for patcher in (mock.patch.object(sync.dl, "verify_private_state", lambda root: None),
                        mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.temp / "elsewhere")})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.xt_ledger.close()  # before the temp folder goes
        super().tearDown()

    def xt_period(self, n: int, *, member_no: str | None = None, origin: str = "created") -> None:
        self.xt_ledger.open_period(member_no=member_no or sg(n), xt_type="TRIPX", origin=origin, original_type="GUEST", customer_gid=gid(n),
                                   code_gid=f"gid://shopify/DiscountCodeNode/{800000 + n}",
                                   move_id=None if origin == "adopted" else "xm-" + f"{n:032x}")


class XtCreatedRecordLinkTests(XtLedgerTestCase):
    """XT till status slice S4. The XT till status tool creates an AutoCount
    record for a traveller with a live trip code and no record (MemberNo =
    the phone, the sync's create rules), days or weeks before the person may
    sign up online. Under the round 7 time rule that sign-up would only alert
    ``memberno_exists_outside_window``. With ``xt_state_root`` set, the sync
    reads the XT tool's ledger (read only) and links instead, but only for
    exactly that MemberNo and exactly the Shopify customer the XT tool
    created it for, and only for a record it created (not one it moved or
    adopted)."""

    def xt_made(self, n: int, *, days_before: int = 10) -> None:
        """The record the XT tool created for traveller n, days before the sign-up."""

        self.ac2.add(sync.Ac2Member(sg(n), "Alpha Tester", sg(n), None, created_at=T0 - timedelta(days=days_before),
                                    member_type="GUEST", is_active="T", no_shopify=False))
        self.xt_period(n)

    def sign_up(self, n: int) -> sync.ShopifyCustomer:
        return self.shopify.add(replace(customer(n), created_at=T0))

    def shopify_pending(self, n: int):
        return self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid(n),)).fetchone()[:]

    def ac2_pending(self, member_no: str):
        row = self.ledger.conn.execute("SELECT state, code FROM ac2_pending WHERE member_no = ?", (member_no,)).fetchone()
        return None if row is None else row[:]

    def link_code(self, n: int) -> str | None:
        row = self.ledger.conn.execute("SELECT origin, code FROM links WHERE customer_gid = ?", (gid(n),)).fetchone()
        return None if row is None else f"{row['origin']}:{row['code']}"

    def test_a_sign_up_links_to_the_record_the_xt_tool_created_for_that_customer(self):
        self.xt_made(80)
        self.sign_up(80)
        result = self.run_sync("shopify_to_ac2", xt_state_root=str(self.xt_root))
        self.assertEqual((self.links(), self.ac2.creates, self.ac2.generator_calls), ({gid(80): sg(80)}, [], 0))
        self.assertEqual(self.link_code(80), "matched:xt_created_record")
        self.assertEqual(self.shopify_pending(80), ("DONE", "xt_created_record"))
        self.assertEqual((result["counts"]["xt_created_record"], result["alerts"]), (1, []))
        self.assert_no_pii(result)

    def test_without_the_setting_it_alerts_as_before(self):
        self.xt_made(81)
        self.sign_up(81)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates), ({}, []))
        self.assertIn("memberno_exists_outside_window", result["alerts"])
        self.assertEqual(self.shopify_pending(81), ("SKIPPED", "memberno_exists_outside_window"))
        self.assertNotIn("xt_ledger_unreadable", result["counts"])

    def test_the_older_member_rule_leaves_the_xt_tools_own_record_to_the_name_match(self):
        """Row 70: a name and mobile-box match outside the window asks the older-member rule, but not
        for the record the XT tool made for this very customer."""

        for made in (True, False):
            with self.subTest(made=made):
                self.tearDown()
                self.setUp()
                self.ac2.add(sync.Ac2Member("M000080", "Alpha Tester", local(80), None, created_at=T0 - timedelta(days=10), member_type="GUEST",
                                            is_active="T", no_shopify=False))
                if made:
                    self.xt_period(80, member_no="M000080")
                self.sign_up(80)
                self.run_sync("shopify_to_ac2", xt_state_root=str(self.xt_root), older_member_link_enabled=True, member_core_state_root=str(self.temp / "core"))
                self.assertEqual((self.links(), self.ac2.creates), ({gid(80): "M000080"} if made else {}, []))
                self.assertEqual(self.link_code(80), "matched:phone_and_name_match" if made else None)

    def test_only_that_number_that_customer_and_a_created_record(self):
        """A period for another customer on the same number, the same
        customer on another number, or a record the XT tool moved or adopted
        (not created): no link, the alert as before."""

        self.ac2.add(sync.Ac2Member(sg(82), "Alpha Tester", sg(82), None, created_at=T0 - timedelta(days=10), member_type="GUEST", is_active="T",
                                    no_shopify=False))
        self.xt_period(99, member_no=sg(82))  # created for another customer
        self.xt_period(82, member_no=sg(98))  # this customer, another number
        self.sign_up(82)
        for n, origin in ((83, "moved"), (84, "adopted")):
            self.ac2.add(sync.Ac2Member(sg(n), "Alpha Tester", sg(n), None, created_at=T0 - timedelta(days=10), member_type="GUEST", is_active="T",
                                        no_shopify=False))
            self.xt_period(n, origin=origin)
            self.sign_up(n)
        result = self.run_sync("shopify_to_ac2", xt_state_root=str(self.xt_root))
        self.assertEqual((self.links(), self.ac2.creates), ({}, []))
        self.assertEqual(result["counts"]["memberno_exists_outside_window"], 3)
        self.assertEqual([self.shopify_pending(n) for n in (82, 83, 84)], [("SKIPPED", "memberno_exists_outside_window")] * 3)

    def test_an_eight_digit_member_no_form_is_the_same_record(self):
        self.ac2.add(sync.Ac2Member(local(85), "Alpha Tester", sg(85), None, created_at=T0 - timedelta(days=10), member_type="GUEST", is_active="T",
                                    no_shopify=False))
        self.xt_period(85, member_no=local(85))
        self.sign_up(85)
        self.run_sync("shopify_to_ac2", xt_state_root=str(self.xt_root))
        self.assertEqual(self.links(), {gid(85): local(85)})

    def test_an_unreadable_xt_ledger_is_counted_and_never_a_guess(self):
        self.xt_made(86)
        self.sign_up(86)
        empty = self.temp / "no-xt-ledger"
        empty.mkdir()
        result = self.run_sync("shopify_to_ac2", xt_state_root=str(empty))
        self.assertEqual(self.links(), {})
        self.assertEqual(result["counts"]["xt_ledger_unreadable"], 1)
        self.assertIn("memberno_exists_outside_window", result["alerts"])

    def test_every_run_with_the_setting_reads_the_xt_ledger(self):
        """G2 L1: the go-live check "no ``xt_ledger_unreadable``" must mean
        the ledger was read. A run with no sign-up outside the window still
        reads it once, so an unreadable ledger shows at once (once per run,
        both directions), and a readable one shows nothing."""

        empty = self.temp / "no-xt-ledger"
        empty.mkdir()
        for direction in ("shopify_to_ac2", "ac2_to_shopify", "both"):
            with self.subTest(direction=direction):
                result = self.run_sync(direction, xt_state_root=str(empty))
                self.assertEqual(result["counts"].get("xt_ledger_unreadable"), 1)
                self.assertEqual(self.links(), {})
                self.assertNotIn("xt_ledger_unreadable", self.run_sync(direction, xt_state_root=str(self.xt_root))["counts"])
        self.assertNotIn("xt_ledger_unreadable", self.run_sync("both")["counts"])

    def test_an_xt_ledger_of_another_store_or_version_is_refused(self):
        self.xt_made(87)
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.read_xt_created(self.xt_root, make_config(shopify={**config_value()["shopify"], "store_gid": "gid://shopify/Shop/900000002"}))
        self.assertEqual(caught.exception.code, "xt_ledger_binding_mismatch")
        self.assertEqual(sync.read_xt_created(self.xt_root, make_config()), frozenset({(gid(87), sg(87))}))
        self.xt_ledger.conn.execute("PRAGMA user_version=3")
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.read_xt_created(self.xt_root, make_config())
        self.assertEqual(caught.exception.code, "xt_ledger_version_unknown")

    def test_the_xt_ledger_is_only_read(self):
        self.xt_made(88)
        self.sign_up(88)
        path = self.xt_root / self.xt.LEDGER_FILE
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.run_sync("both", xt_state_root=str(self.xt_root))
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_the_ac2_side_links_an_xt_made_record_to_its_traveller_too(self):
        """The XT-made record appears in the ChangeLog on the traveller type
        (out of scope: never sent to Shopify). When the trip ends it is GUEST,
        and the daily out-of-scope recheck decides it again: the AutoCount ->
        Shopify side finds the traveller's customer by phone. The customer
        never signed up, so the time rule alone would hold it with an alert;
        the XT ledger links it. No Shopify customer is ever created for it."""

        self.now = T0 + timedelta(hours=1)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.shopify.add(replace(customer(89, tags=()), created_at=T0 - timedelta(days=30), registration_at=None, registration_value=None))
        member = sync.Ac2Member(sg(89), "Alpha Tester", sg(89), None, created_at=T0, member_type="TRIPX", is_active="T", no_shopify=False)
        self.ac2.add(member, log=True)
        self.xt_period(89)
        first = self.run_sync("ac2_to_shopify", xt_state_root=str(self.xt_root))
        self.assertEqual((self.ac2_pending(sg(89)), self.links(), self.shopify.created), (("SKIPPED", "ac2_member_out_of_scope"), {}, []))
        self.assertNotIn("xt_created_record", first["counts"])
        self.ac2.members[self.ac2.members.index(member)] = replace(member, member_type="GUEST")  # the trip ended
        self.now += sync.OUT_OF_SCOPE_RECHECK_AFTER + timedelta(minutes=1)
        result = self.run_sync("ac2_to_shopify", xt_state_root=str(self.xt_root))
        self.assertEqual((self.links(), self.shopify.created), ({gid(89): sg(89)}, []))
        self.assertEqual(self.ac2_pending(sg(89)), ("DONE", "xt_created_record"))
        self.assertEqual((result["counts"]["xt_created_record"], result["alerts"]), (1, []))
        self.assert_no_pii(result)

    def test_the_ac2_side_without_the_setting_alerts_as_before(self):
        self.now = T0 + timedelta(hours=1)
        self.run_sync("ac2_to_shopify")
        self.shopify.add(replace(customer(90, tags=()), created_at=T0 - timedelta(days=30), registration_at=None, registration_value=None))
        self.ac2.add(sync.Ac2Member(sg(90), "Alpha Tester", sg(90), None, created_at=T0, member_type="GUEST", is_active="T", no_shopify=False), log=True)
        self.xt_period(90)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.links(), self.shopify.created), ({}, []))
        self.assertIn("memberno_exists_outside_window", result["alerts"])
        self.assertEqual(self.ac2_pending(sg(90)), ("SKIPPED", "memberno_exists_outside_window"))

    def test_the_setting(self):
        self.assertIsNone(make_config().xt_state_root)
        self.assertNotIn("xt_state_root_set", make_config().summary())
        self.assertTrue(make_config(xt_state_root="C:\\XB\\xb355-xt-till-status").summary()["xt_state_root_set"])
        for bad in ("", 5, "C:\\XB\\xb155-member-sync"):
            with self.subTest(bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(xt_state_root=bad)
            self.assertEqual(caught.exception.code, "sync_config_xt_state_root_invalid")
        with self.assertRaises(dl.DirectLocalError):
            make_config(member_core_state_root="C:\\XB\\xb268-core", xt_state_root="C:\\XB\\xb268-core")

    def test_the_xt_names_match_the_xt_tool(self):
        self.assertEqual((sync.XT_LEDGER_FILE, sync.XT_TOOL, sync.XT_LEDGER_VERSION),
                         (self.xt.LEDGER_FILE, self.xt.TOOL, self.xt.SCHEMA_VERSION))


class Ac2SideMatchesShopifySideTests(SyncTestCase):
    """Round 9 (Owner, 22 Oct 2026): the AC2 -> Shopify time link applies the
    same rules as Shopify -> AC2. G2 M2: when both forms of one phone (65 + 8
    digits and the 8 digits) are MemberNos, neither side ever links; both
    alert memberno_conflict with the MemberNo masked to its last 3
    characters. G2 L6: the hold used when more sign-ups are pending than one
    run reads ends after the same bounded wait as the sign-up-time hold, with
    an alert naming it stuck. G2 L7: the AC2 side's window boundary."""

    def setUp(self):
        super().setUp()
        self.now = T0 + timedelta(hours=1)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark

    sign_up = StaffMemberBeforeSignUpLinkTests.sign_up
    staff = StaffMemberBeforeSignUpLinkTests.staff
    ac2_pending = StaffMemberBeforeSignUpLinkTests.ac2_pending

    def legacy(self, member_no: str, mobile_phone: str | None = None) -> None:
        # A record keyed long before the sync, not in the ChangeLog window.
        self.ac2.add(sync.Ac2Member(member_no, "Legacy Holder", mobile_phone, created_at=T0 - timedelta(days=400)))

    def assert_conflict(self, result: dict, n: int) -> None:
        self.assertIn("memberno_conflict", result["alerts"])
        flagged = [r for r in result["refs"] if r["code"] == "memberno_conflict"]
        self.assertTrue(flagged)
        for ref in flagged:
            self.assertEqual(ref["member_no_masked"].lstrip("*"), sg(n)[-3:])
        self.assert_no_pii(result)

    def test_g2_a_sign_up_read_first_then_staff_key_the_other_form(self):
        self.legacy(local(70))
        self.sign_up(70)
        first = self.run_sync("shopify_to_ac2")
        self.assertIn("memberno_exists_outside_window", first["alerts"])
        self.staff(sg(70), T0 + timedelta(minutes=2))
        self.now += timedelta(hours=1)
        result = self.run_sync("both")
        self.assertEqual((self.links(), self.shopify.created), ({}, []))
        self.assert_conflict(result, 70)
        self.assertNotIn("memberno_and_created_time_match", result["counts"])
        self.assertEqual(self.ac2_pending(sg(70)), ("SKIPPED", "memberno_conflict"))

    def test_g2_b_both_forms_before_the_first_read_alert_on_both_sides(self):
        self.legacy(local(71))
        self.sign_up(71)
        self.staff(sg(71), T0 + timedelta(minutes=2))
        result = self.run_sync("both")
        self.assertEqual((self.links(), self.shopify.created, self.ac2.creates), ({}, [], []))
        self.assert_conflict(result, 71)
        self.assertEqual(result["counts"]["memberno_conflict"], 2)  # one per side
        self.assertEqual(self.ac2_pending(sg(71)), ("SKIPPED", "memberno_conflict"))

    def test_g2_c_ac2_side_first_never_links_so_shopify_side_alerts_too(self):
        # The other way round: the legacy record has 65 + 8 digits, staff key 8.
        self.legacy(sg(72))
        self.sign_up(72)
        self.staff(local(72), T0 - timedelta(minutes=2))
        first = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.links(), self.shopify.created), ({}, []))
        self.assert_conflict(first, 72)
        second = self.run_sync("shopify_to_ac2")
        self.assertNotIn("shopify_already_linked", second["counts"])
        self.assert_conflict(second, 72)

    def test_both_forms_with_no_shopify_customer_never_create(self):
        self.legacy(local(73))
        self.staff(sg(73), T0)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.links(), self.shopify.created), ({}, []))
        self.assert_conflict(result, 73)

    def test_one_form_only_still_links_by_time(self):
        # Round 10 (G2 L9): the other record holds the same phone in
        # MobilePhone, so the phone lookup returns it; only exact MemberNo
        # forms count towards a conflict, so it still links by time.
        self.legacy("TILL74", mobile_phone=local(74))
        self.sign_up(74)
        self.staff(sg(74), T0 + timedelta(minutes=2))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.links(), {gid(74): sg(74)})
        self.assertEqual(result["alerts"], [])
        self.assertEqual(self.ac2_pending(sg(74)), ("DONE", "memberno_and_created_time_match"))

    def test_a_member_no_with_the_phone_embedded_is_not_a_conflict(self):
        # Round 10 (G2 L9, probe P2): the 8 digits embedded in a longer
        # MemberNo are a phone hit, not a MemberNo form of the phone.
        self.legacy(local(68) + "JO")
        self.sign_up(68)
        self.staff(sg(68), T0 - timedelta(minutes=2))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.links(), {gid(68): sg(68)})
        self.assertNotIn("memberno_conflict", result["counts"])
        self.assertEqual(result["alerts"], [])

    def test_hold_for_an_unread_pending_sign_up_ends_as_stuck_after_the_bounded_wait(self):
        for n in range(75, 80):
            self.sign_up(n)
        self.run_sync("shopify_to_ac2")  # five waiting sign-ups
        # The target sign-up is the newest pending row (outside a bound of 3)
        # and not yet in Shopify's phone search.
        with self.ledger.tx() as conn:
            conn.execute("UPDATE shopify_pending SET updated_at = ? WHERE customer_gid = ?", ("2099-01-01T00:00:00Z", gid(79)))
        self.shopify.unindexed.add(gid(79))
        self.staff(sg(79), T0 + timedelta(minutes=1))
        for _ in range(sync.REGISTRATION_WAIT_MAX_CHECKS - 1):
            held = self.run_sync("ac2_to_shopify", max_pending_rechecks_per_run=3)
            self.assertIn("ac2_member_held_for_sign_up", held["alerts"])
            self.assertEqual((self.links(), self.shopify.created), ({}, []))
            self.assertEqual(self.ac2_pending(sg(79)), ("PENDING", "held_for_sign_up"))
        stuck = self.run_sync("ac2_to_shopify", max_pending_rechecks_per_run=3)
        self.assertIn("ac2_member_hold_stuck", stuck["alerts"])
        self.assertEqual([r["member_no_masked"].lstrip("*") for r in stuck["refs"] if r["code"] == "ac2_member_hold_stuck"], [sg(79)[-3:]])
        self.assertEqual((self.links(), self.shopify.created), ({}, []))
        self.assertEqual(self.ac2_pending(sg(79)), ("SKIPPED", "ac2_member_hold_stuck"))
        self.assertEqual(self.run_sync("ac2_to_shopify", max_pending_rechecks_per_run=3)["alerts"], [])  # alerted once
        self.assert_no_pii(stuck)
        # Shopify -> AC2 still links the sign-up by time on its own.
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(79): sg(79)})
        # Round 10 (G2 L8): once the backlog clears the stuck row is
        # re-queued and closes as already linked; nothing is created.
        healed = self.run_sync("ac2_to_shopify")  # 4 pending now, bound 100
        self.assertEqual(healed["counts"]["ac2_member_hold_requeued"], 1)
        self.assertEqual(self.ac2_pending(sg(79)), ("DONE", "already_linked"))
        self.assertEqual(self.shopify.created, [])

    def test_a_walk_in_stuck_during_a_backlog_is_requeued_and_created_once_it_clears(self):
        # Round 10 (G2 L8, probe P3): a genuine walk-in (no Shopify customer,
        # no sign-up) held while more sign-ups are pending than one run reads.
        for n in range(75, 80):
            self.sign_up(n)
        self.run_sync("shopify_to_ac2")  # five waiting sign-ups, a bound of 3
        self.staff(sg(60), T0 + timedelta(minutes=1), em(60))
        for _ in range(sync.REGISTRATION_WAIT_MAX_CHECKS - 1):
            self.assertIn("ac2_member_held_for_sign_up", self.run_sync("ac2_to_shopify", max_pending_rechecks_per_run=3)["alerts"])
        self.assertIn("ac2_member_hold_stuck", self.run_sync("ac2_to_shopify", max_pending_rechecks_per_run=3)["alerts"])
        # Backlog still there: stays stuck and quiet, not re-queued.
        quiet = self.run_sync("ac2_to_shopify", max_pending_rechecks_per_run=3)
        self.assertEqual(quiet["alerts"], [])
        self.assertNotIn("ac2_member_hold_requeued", quiet["counts"])
        self.assertEqual((self.ac2_pending(sg(60)), self.shopify.created), (("SKIPPED", "ac2_member_hold_stuck"), []))
        # The backlog clears (every pending sign-up fits the bound; exactly
        # 5 of 5 is clear, the `sure` rule): re-queued with a fresh wait and
        # decided in the same run, created once.
        healed = self.run_sync("ac2_to_shopify", max_pending_rechecks_per_run=5)
        self.assertEqual(healed["counts"]["ac2_member_hold_requeued"], 1)
        self.assertEqual([r["ref"] for r in healed["refs"] if r["code"] == "ac2_member_hold_requeued"], [self.ledger.ref("m", sync.member_no_key(sg(60)))])
        self.assertEqual(healed["counts"]["shopify_customer_created"], 1)
        self.assertEqual(len(self.shopify.created), 1)
        self.assertEqual(self.ac2_pending(sg(60)), ("DONE", "shopify_customer_created"))
        self.assert_no_pii(healed)
        again = self.run_sync("ac2_to_shopify")
        self.assertEqual(len(self.shopify.created), 1)
        self.assertNotIn("ac2_member_hold_requeued", again["counts"])

    def test_a_requeued_walk_in_is_held_again_if_the_backlog_returns(self):
        # Re-queue resets checks: a new backlog gets the same bounded wait,
        # never an unbounded hold and never a create while unsure.
        for n in range(75, 80):
            self.sign_up(n)
        self.run_sync("shopify_to_ac2")
        self.staff(sg(61), T0 + timedelta(minutes=1), em(61))
        for _ in range(sync.REGISTRATION_WAIT_MAX_CHECKS):
            self.run_sync("ac2_to_shopify", max_pending_rechecks_per_run=3)
        self.assertEqual(self.ac2_pending(sg(61)), ("SKIPPED", "ac2_member_hold_stuck"))
        # The bound covers the backlog but Shopify creates are off: re-queued,
        # stays PENDING (would_create) with checks 0.
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(result["counts"]["ac2_member_hold_requeued"], 1)
        self.assertEqual(self.ac2_pending(sg(61))[0], "PENDING")
        checks = lambda: self.ledger.conn.execute("SELECT checks FROM ac2_pending WHERE member_no = ?", (sg(61),)).fetchone()[0]
        self.assertEqual(checks(), 0)
        for _ in range(sync.REGISTRATION_WAIT_MAX_CHECKS - 1):
            self.assertIn("ac2_member_held_for_sign_up", self.run_sync("ac2_to_shopify", max_pending_rechecks_per_run=3)["alerts"])
        self.assertIn("ac2_member_hold_stuck", self.run_sync("ac2_to_shopify", max_pending_rechecks_per_run=3)["alerts"])
        self.assertEqual(self.shopify.created, [])

    def test_ac2_side_at_a_60_minute_setting_exactly_60_links_and_a_millisecond_more_does_not(self):
        # #268 row 21: 60 is the rollback value; the boundary rule holds there.
        self.now = T0 + timedelta(hours=2)
        cases = ((80, timedelta(minutes=60)), (81, -timedelta(minutes=60)),
                 (82, timedelta(minutes=60, milliseconds=1)), (83, -timedelta(minutes=60, milliseconds=1)))
        for n, offset in cases:
            self.sign_up(n)
            self.staff(sg(n), T0 + offset)
        result = self.run_sync("ac2_to_shopify", memberno_link_window_minutes=60)
        self.assertEqual(self.links(), {gid(80): sg(80), gid(81): sg(81)})
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 2)
        self.assertEqual(result["counts"]["memberno_exists_outside_window"], 2)
        self.assertEqual(self.shopify.created, [])


class PendingBudgetTests(SyncTestCase):
    """Round 8, G2 M1: pending sign-ups (waiting for staff, or past the
    cutoff while AC2 creates are off) never use max_shopify_customers_per_run,
    so new sign-ups are always read; their own bound is
    max_pending_rechecks_per_run (alert when more are pending). A sign-up past
    the cutoff while creates are off raises an alert with the MemberNo masked
    to its last 3 characters."""

    def pending_count(self) -> int:
        return self.ledger.conn.execute("SELECT COUNT(*) FROM shopify_pending").fetchone()[0]

    def test_twenty_five_waiting_sign_ups_never_block_a_new_one(self):
        self.now = T0 + timedelta(hours=1)
        for n in range(1, 26):
            self.shopify.add(customer(n))
        first = self.run_sync("shopify_to_ac2")
        self.assertEqual((first["counts"]["waiting_for_staff"], first["counts"]["shopify_customer_budget_reached"]), (20, 1))
        self.shopify.add(customer(26))
        self.now += timedelta(minutes=5)
        second = self.run_sync("shopify_to_ac2")
        self.assertEqual(self.pending_count(), 26)  # the last 5 and the new one were read
        self.assertNotIn("shopify_customer_budget_reached", second["counts"])
        self.assertEqual(second["counts"]["waiting_for_staff"], 26)

    def test_past_cutoff_with_creates_off_alerts_with_the_masked_member_no(self):
        self.now = T0 + timedelta(days=1)
        self.shopify.add(customer(40))
        self.shopify.add(customer(41, phone=None))
        result = self.run_sync("shopify_to_ac2", ac2_create_enabled=False)
        self.assertIn("sign_up_past_cutoff_create_disabled", result["alerts"])
        self.assertEqual(result["counts"]["sign_up_past_cutoff_create_disabled"], 2)
        flagged = [r for r in result["refs"] if r["code"] == "sign_up_past_cutoff_create_disabled"]
        self.assertEqual(sorted(r.get("member_no_masked", "") for r in flagged), ["", "*******" + sg(40)[-3:]])
        self.assertEqual(self.ac2.creates, [])
        self.assert_no_pii(result)
        # Still pending, so it alerts again next run (and never blocks new ones).
        self.now += timedelta(hours=1)
        self.assertIn("sign_up_past_cutoff_create_disabled", self.run_sync("shopify_to_ac2", ac2_create_enabled=False)["alerts"])

    def test_rechecks_have_their_own_bound_and_alert_beyond_it(self):
        self.assertEqual(make_config().max_pending_rechecks_per_run, 100)
        self.now = T0 + timedelta(hours=1)
        for n in range(1, 6):
            self.shopify.add(customer(n))
        self.run_sync("shopify_to_ac2")
        result = self.run_sync("shopify_to_ac2", max_pending_rechecks_per_run=3)
        self.assertIn("shopify_pending_backlog", result["alerts"])
        self.assertEqual(result["counts"]["waiting_for_staff"], 3)
        for bad in (0, 501, "100", True):
            with self.subTest(bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(max_pending_rechecks_per_run=bad)
            self.assertEqual(caught.exception.code, "sync_config_max_pending_rechecks_per_run_invalid")


# --------------------------------------------------------------------------
# Go-live closure matrix (G0 go-live design section 4.4, Owner SCOPE-CONFIRMED
# 29 Oct 2026, plus the V4 and V9 rows, and ML10d, V9b, T6 from the G2 #281 LATER notes,
# and V9c, V9d for the Owner's login decision of 30 Oct 2026). One row = one test, named
# ``test_row_<ID>_...``; the PowerShell rows (B1-B16, B18, T1-T3, T6) are in
# tests/test_member_sync_bridge_ps.py. GoLiveRowCoverageTests proves every
# row has its test. Fake data only: reserved phones, example.com, fake IDs.
# --------------------------------------------------------------------------

GOLIVE_ROWS = (
    "B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8", "B9", "B10", "B11", "B12", "B13", "B14", "B15", "B16", "B17", "B18",
    "L1", "L2", "L3", "L4", "L5", "L6",
    "S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9",
    "D1", "D2", "D3", "D4", "D5", "D6", "D7",
    "ML10a", "ML10b", "ML10c", "ML10d",
    "T1", "T2", "T3", "T4", "T5", "T6",
    "V4", "V9", "V9b", "V9c", "V9d",
)
FAKE_OWNER_USER = "ownerfake01"
# Owner 30 Oct 2026 ("Use my login"): the live config logs in with the
# Owner's own AutoCount user. DEDICATED_KEYS is the other mode (V9 as built).
LIVE_KEYS = {
    "autocount_book": PROD_BOOK, "ac2_credential_target": "XB-AC2-MemberSync", "ac2_login_mode": "owner_shared",
    "ac2_create_member_type": "Default",
}
DEDICATED_KEYS = {**LIVE_KEYS, "ac2_login_mode": "dedicated", "ac2_refused_user_ids": [FAKE_OWNER_USER]}
V2_META_CHECK = "CHECK (autocount_book <> 'AED_XBOUNDARIES'));"


def live_config(**overrides) -> sync.SyncConfig:
    return make_config(**{**LIVE_KEYS, **overrides})


class GoLiveRowCoverageTests(unittest.TestCase):
    def test_every_closure_matrix_row_has_its_test(self):
        sources = (Path(__file__).read_text(encoding="utf-8") + (ROOT / "tests" / "test_member_sync_bridge_ps.py").read_text(encoding="utf-8"))
        found = re.findall(r"def test_row_([A-Za-z0-9]+)_", sources)
        self.assertEqual(sorted(set(found)), sorted(GOLIVE_ROWS))
        self.assertEqual(len(found), len(set(found)))  # one test per row


class GoLiveTestCase(SyncTestCase):
    """A live-book ledger (same engine, book = AED_XBOUNDARIES)."""

    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-member-sync-live-"))
        self.addCleanup(shutil.rmtree, self.temp, True)  # BF1 fix 1: also when a test moves self.temp
        self.now = T0 + timedelta(days=1)
        self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)
        self.ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        self.shopify = FakeShopify()
        self.ac2 = FakeAc2()
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, "initial_link_completed_at", dl.ts(CUTOVER))

    def engine(self, **overrides) -> sync.SyncEngine:
        settings = {**LIVE_KEYS, "ac2_create_enabled": True, "shopify_create_enabled": True, "changelog_xml_column": "Content"}
        settings.update(overrides)
        return sync.SyncEngine(self.ledger, make_config(**settings), shopify=self.shopify, ac2=self.ac2)

    def pending(self, n: int):
        row = self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid(n),)).fetchone()
        return None if row is None else tuple(row)

    def signup(self, n: int, at: datetime = T0, **kwargs) -> sync.ShopifyCustomer:
        return self.shopify.add(replace(customer(n, registered=at, **kwargs), created_at=at))

    def private_root(self) -> Path:
        holder = Path(tempfile.mkdtemp(prefix="xb-member-sync-root-"))
        self.addCleanup(shutil.rmtree, holder, True)
        root = holder / "state"
        dl.prepare_state_root(root, environ={})
        return root

    def cli(self, *args: str, config: dict) -> tuple[int, dict]:
        path = self.temp / "cli-config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        out = io.StringIO()
        real = dl.validate_state_root
        # Temp folders sit under %LOCALAPPDATA% on Windows, which the location
        # rule refuses for a real root; the custody check itself still runs.
        with redirect_stdout(out), mock.patch.object(dl, "validate_state_root", side_effect=lambda path, environ=None: real(path, environ={})):
            code = sync.main([args[0], "--config", str(path), *args[1:]])
        return code, json.loads(out.getvalue())



class GoLiveMatrixTests(GoLiveTestCase):
    # -- book (Python layer) ---------------------------------------------------
    def test_row_B17_core_refuses_the_production_environment(self):
        self.assertEqual(dl.AUTHORISED_REAL_ENVIRONMENTS, frozenset({"development"}))
        ledger = dl.Ledger(self.private_root())
        try:
            with self.assertRaises(dl.DirectLocalError) as caught:
                dl.Processor(ledger).init_ledger(mode="connector", environment="production", store_gid=STORE, shop_domain=DOMAIN)
            self.assertEqual(caught.exception.code, "production_environment_not_authorised")
        finally:
            ledger.close()

    # -- ledger ------------------------------------------------------------------
    def test_row_L1_fresh_ledger_is_v3_and_holds_the_live_book(self):
        self.assertEqual(sync.SCHEMA_VERSION, 3)
        self.assertEqual(self.ledger.conn.execute("PRAGMA user_version").fetchone()[0], 3)
        self.assertEqual(self.ledger.meta()["autocount_book"], PROD_BOOK)
        self.assertEqual(self.ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN), {"status": "existing"})

    def build_old_ledger(self, version: int) -> Path:
        import sqlite3

        root = Path(tempfile.mkdtemp(prefix=f"xb-member-sync-v{version}-"))
        self.addCleanup(shutil.rmtree, root, True)
        schema = sync.LEDGER_SCHEMA.replace("CHECK (autocount_book IN ('AED_TESTINGAPI', 'AED_XBOUNDARIES')));", V2_META_CHECK)
        self.assertIn(V2_META_CHECK, schema)
        if version == 1:
            schema = schema.replace(", intent_digest TEXT", "").replace("CREATE TABLE changelog_seen(id INTEGER PRIMARY KEY, seen_at TEXT NOT NULL);\n", "")
            schema = schema.replace("created_at, intent_digest ON writes", "created_at ON writes")
        conn = sqlite3.connect(root / sync.LEDGER_FILE)
        conn.executescript(schema)
        conn.execute("INSERT INTO meta(id, ledger_id, autocount_book, store_gid, shop_domain, ref_key, created_at) VALUES (1, 'sync-old', ?, ?, ?, ?, 't')", (TEST_BOOK, STORE, DOMAIN, "a" * 64))
        conn.execute("INSERT INTO links VALUES (?, ?, ?, 'matched', 'phone_and_name_match', 't')", (gid(1), sg(1), sg(1)))
        conn.execute("INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, created_at, updated_at) VALUES ('write-1', 'shopify_to_ac2', ?, ?, ?, 'DONE', 't', 't')", (gid(2), sg(2), sg(2)))
        conn.execute("INSERT INTO watermarks VALUES ('ac2_changelog_id', '1000', 't')")
        conn.execute(f"PRAGMA user_version={version}")
        conn.commit()
        conn.close()
        return root

    def dump_rows(self, ledger: sync.SyncLedger) -> dict:
        return {name: [tuple(r) for r in ledger.conn.execute(f"SELECT * FROM {name} ORDER BY 1")] for name in ("meta", "links", "writes", "watermarks")}

    def test_row_L2_v2_test_ledger_is_bumped_to_v3_rows_unchanged(self):
        import sqlite3

        root = self.build_old_ledger(2)
        conn = sqlite3.connect(root / sync.LEDGER_FILE)
        before = {name: [tuple(r) for r in conn.execute(f"SELECT * FROM {name} ORDER BY 1")] for name in ("meta", "links", "writes", "watermarks")}
        conn.close()
        ledger = sync.SyncLedger(root, check_custody=False)
        try:
            self.assertEqual(ledger.conn.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual(self.dump_rows(ledger), before)
            self.assertIn(V2_META_CHECK.rstrip(";"), ledger.conn.execute("SELECT sql FROM sqlite_master WHERE name = 'meta'").fetchone()[0])
            sync.SyncEngine(ledger, make_config(), shopify=FakeShopify(), ac2=FakeAc2())  # the test config still binds
        finally:
            ledger.close()

    def test_row_L3_v1_ledger_migrates_through_v2_to_v3(self):
        root = self.build_old_ledger(1)
        ledger = sync.SyncLedger(root, check_custody=False)
        try:
            self.assertEqual(ledger.conn.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertIsNone(ledger.conn.execute("SELECT intent_digest FROM writes").fetchone()[0])
            self.assertEqual(ledger.conn.execute("SELECT COUNT(*) FROM changelog_seen").fetchone()[0], 0)
            self.assertEqual(ledger.link_for_gid(gid(1))["member_no"], sg(1))
        finally:
            ledger.close()

    def test_row_L4_live_config_and_test_ledger_never_meet(self):
        test_ledger_root = Path(tempfile.mkdtemp(prefix="xb-member-sync-test-ledger-"))
        self.addCleanup(shutil.rmtree, test_ledger_root, True)
        test_ledger = sync.SyncLedger(test_ledger_root, check_custody=False)
        try:
            test_ledger.init_meta(autocount_book=TEST_BOOK, store_gid=STORE, shop_domain=DOMAIN)
            for ledger, config in ((test_ledger, live_config()), (self.ledger, make_config())):
                with self.subTest(book=config.autocount_book), self.assertRaises(dl.DirectLocalError) as caught:
                    sync.SyncEngine(ledger, config, shopify=self.shopify, ac2=self.ac2)  # run and initial-link
                self.assertEqual(caught.exception.code, "sync_ledger_binding_mismatch")
        finally:
            test_ledger.close()
        root = self.private_root()
        ledger = sync.SyncLedger(root)
        ledger.init_meta(autocount_book=TEST_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        ledger.close()
        for command in ("status", "digest"):
            with self.subTest(command=command):
                self.assertEqual(self.cli(command, config=config_value(**LIVE_KEYS, state_root=str(root))), (2, {"status": "refused", "code": "sync_ledger_binding_mismatch"}))
        self.assertEqual(self.cli("status", config=config_value(state_root=str(root)))[0], 0)  # its own config still reads it

    def test_row_L5_meta_links_and_writes_are_immutable(self):
        import sqlite3

        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(5), sg(5), "matched", "x")
            conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) VALUES ('write-5', 'shopify_to_ac2', 'M5', 'm5', 'DONE', 't', 't')")
        for statement in (
            "UPDATE meta SET autocount_book = 'AED_TESTINGAPI'", "DELETE FROM meta", "UPDATE links SET member_no = 'X'", "DELETE FROM links", "DELETE FROM writes",
        ):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.DatabaseError):
                self.ledger.conn.execute(statement)

    def test_row_L6_unknown_schema_version_is_refused(self):
        import sqlite3

        root = Path(tempfile.mkdtemp(prefix="xb-member-sync-v4-"))
        self.addCleanup(shutil.rmtree, root, True)
        self.addCleanup(gc.collect)  # BF1 fix 1: runs first, frees the refused ledger's file
        conn = sqlite3.connect(root / sync.LEDGER_FILE)
        conn.execute("PRAGMA user_version=4")
        conn.close()
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.SyncLedger(root, check_custody=False)
        self.assertEqual(caught.exception.code, "sync_ledger_schema_unsupported")

    # -- switches and scope ------------------------------------------------------
    def test_row_S1_shadow_mode_links_and_counts_but_writes_nothing(self):
        shadow = {"ac2_create_enabled": False, "shopify_create_enabled": False}
        self.assertEqual(self.run_sync("ac2_to_shopify", **shadow)["counts"], {"changelog_watermark_initialised": 1})
        self.signup(1)  # past the cutoff, no AC2 member
        self.signup(3)
        self.ac2.add(sync.Ac2Member(sg(3), "SOMEONE", None, created_at=T0 + timedelta(minutes=2)), log=True)  # staff keyed
        self.ac2.add(sync.Ac2Member(sg(2), "Walk In", sg(2), em(2)), log=True)  # a walk-in: no Shopify customer (BF2a: with an email)
        first = self.run_sync("both", **shadow)
        second = self.run_sync("both", **shadow)
        self.assertEqual((self.ac2.creates, self.shopify.created), ([], []))
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0], 0)
        self.assertEqual(self.links(), {gid(3): sg(3)})
        for result in (first, second):
            self.assertEqual((result["writes"], result["counts"]["ac2_create_disabled"], result["counts"]["shopify_create_disabled"]), (0, 1, 1))

    def test_row_S2_ac2_create_on_past_cutoff_creates_once_with_the_live_type(self):
        self.signup(4)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual([(no, p["member_type"], p["profile"]) for no, p in self.ac2.creates], [(sg(4), "Default", "sync_p1")])
        self.assertEqual((self.links(), result["status"], result["alerts"]), ({gid(4): sg(4)}, "completed_with_alerts", ["created_after_wait"]))
        self.assertEqual(self.run_sync("shopify_to_ac2")["counts"].get("ac2_member_created", 0), 0)

    def test_row_S3_no_usable_phone_is_skipped_with_one_staff_alert(self):
        self.now = T0 + timedelta(hours=1)  # before the cutoff it waits for staff, as any sign-up
        self.signup(5, phone=None)
        self.signup(6, phone="+" + "1" * 3)  # invalid: treated as absent
        self.assertEqual(self.run_sync("shopify_to_ac2")["counts"]["waiting_for_staff"], 2)
        self.now = T0 + timedelta(days=1)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.ac2.creates, self.ac2.generator_calls), ([], 0))
        self.assertEqual((self.pending(5), self.pending(6)), (("SKIPPED", "no_phone_sign_up_needs_staff"),) * 2)
        self.assertEqual((result["alerts"], result["counts"]["no_phone_sign_up_needs_staff"]), (["no_phone_sign_up_needs_staff"], 2))
        flagged = [r for r in result["refs"] if r["code"] == "no_phone_sign_up_needs_staff"]
        self.assertEqual(sorted(r["ref"] for r in flagged), sorted([self.ledger.ref("c", gid(5)), self.ledger.ref("c", gid(6))]))
        self.assert_no_pii(result)
        self.now += timedelta(hours=1)
        self.assertEqual(self.run_sync("shopify_to_ac2")["alerts"], [])  # SKIPPED: raised once

    def test_row_S4_create_without_phone_is_refused_on_the_live_book(self):
        with self.assertRaises(dl.DirectLocalError) as caught:
            live_config(ac2_create_without_phone=True)
        self.assertEqual(caught.exception.code, "sync_config_ac2_create_without_phone_live_refused")
        self.assertEqual(self.cli("check-config", config=config_value(**LIVE_KEYS, ac2_create_without_phone=True)), (2, {"status": "refused", "code": "sync_config_ac2_create_without_phone_live_refused"}))
        self.assertFalse(live_config().ac2_create_without_phone)
        self.assertFalse(live_config(ac2_create_without_phone=False).ac2_create_without_phone)
        self.assertTrue(make_config().ac2_create_without_phone)  # the test book keeps phase 1
        self.assertFalse(make_config(ac2_create_without_phone=False).ac2_create_without_phone)
        with self.assertRaises(dl.DirectLocalError):
            make_config(ac2_create_without_phone="yes")

    def scoped_client(self, scopes, *, create_enabled):
        session = {"shop": {"id": STORE, "myshopifyDomain": DOMAIN}, "currentAppInstallation": {"accessScopes": [{"handle": s} for s in scopes]}}
        responses = [_graphql(session)]
        return sync.SyncShopifyClient(
            create_enabled=create_enabled, shop_domain=DOMAIN, api_version="2026-07", token_provider=direct.StaticTokenProvider("shpat_synthetic_token_value_0001"),
            transport=lambda url, body, headers, timeout: responses.pop(0), sleep=lambda s: None,
        )

    def test_row_S5_creates_off_with_write_scope_refuses_every_run(self):
        with self.assertRaises(direct.ShopifyDirectError) as caught:
            self.scoped_client(("read_customers", "write_customers"), create_enabled=False).verify_session(store_gid=STORE)
        self.assertEqual(caught.exception.code, "shopify_token_scope_not_expected")

    def test_row_S6_creates_on_with_read_scope_only_is_refused(self):
        with self.assertRaises(direct.ShopifyDirectError) as caught:
            self.scoped_client(("read_customers",), create_enabled=True).verify_session(store_gid=STORE)
        self.assertEqual(caught.exception.code, "shopify_token_scope_not_expected")
        self.scoped_client(("read_customers", "write_customers"), create_enabled=True).verify_session(store_gid=STORE)

    def test_row_S7_write_budget_reached_counts_and_writes_no_more(self):
        for n in (7, 8, 9):
            self.signup(n)
        result = self.run_sync("shopify_to_ac2", max_writes_per_run=1)
        self.assertEqual((len(self.ac2.creates), result["writes"], result["counts"]["max_writes_per_run_reached"]), (1, 1, 2))

    def test_row_S8_initial_link_apply_needs_its_switch_before_any_login(self):
        with self.assertRaises(dl.DirectLocalError) as caught:
            self.engine().initial_link(apply=True)
        self.assertEqual(caught.exception.code, "initial_link_disabled")
        missing = config_value(**LIVE_KEYS, state_root=str(self.temp / "no-such-root"))
        self.assertEqual(self.cli("initial-link", "--apply", config=missing), (2, {"status": "refused", "code": "initial_link_disabled"}))
        self.assertEqual(self.links(), {})

    def test_row_S9_no_sign_up_is_read_until_the_initial_link_completes(self):
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM watermarks WHERE name = 'initial_link_completed_at'")
        self.signup(10)
        result = self.run_sync("shopify_to_ac2")
        self.assertIn("initial_link_not_complete", result["alerts"])
        self.assertEqual((self.ac2.lookups, self.ac2.creates, self.shopify.searches), (0, [], []))

    # -- decisions on the live book -----------------------------------------------
    def test_row_D1_member_no_and_created_time_within_the_window_links(self):
        self.signup(11)
        self.ac2.add(sync.Ac2Member(sg(11), "STAFF TYPED", None, created_at=T0 + timedelta(minutes=59)))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates, result["counts"]["memberno_and_created_time_match"]), ({gid(11): sg(11)}, [], 1))

    def test_row_D2_one_millisecond_outside_the_window_alerts_never_creates(self):
        self.signup(12)
        self.ac2.add(sync.Ac2Member(sg(12), "STAFF TYPED", None, created_at=T0 + timedelta(days=1, milliseconds=1)))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates), ({}, []))
        self.assertIn("memberno_exists_outside_window", result["alerts"])
        self.assertEqual(self.pending(12), ("SKIPPED", "memberno_exists_outside_window"))

    def test_row_D3_both_number_forms_are_a_conflict_both_ways(self):
        self.signup(13)
        self.ac2.add(sync.Ac2Member(sg(13), "STAFF ONE", None, created_at=T0))
        self.ac2.add(sync.Ac2Member(local(13), "STAFF TWO", None, created_at=T0))
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates, self.pending(13)), ({}, [], ("SKIPPED", "memberno_conflict")))
        self.assertIn("memberno_conflict", result["alerts"])
        self.run_sync("ac2_to_shopify")  # watermark
        self.ac2.add(sync.Ac2Member(sg(14), "STAFF ONE", sg(14), created_at=T0), log=True)
        self.ac2.add(sync.Ac2Member(local(14), "STAFF TWO", None, created_at=T0))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.shopify.created, result["counts"].get("memberno_conflict")), ([], 1))
        self.assertNotIn(sg(14), self.links().values())

    def test_row_D4_email_alone_never_links(self):
        self.signup(15, email="alpha@example.com")
        self.ac2.add(sync.Ac2Member("TILLX15", "Alpha Tester", None, "alpha@example.com"))
        self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), [no for no, _ in self.ac2.creates]), ({gid(15): sg(15)}, [sg(15)]))
        self.run_sync("ac2_to_shopify")  # watermark
        self.shopify.add(customer(16, email="bravo@example.com", tags=()))
        self.ac2.add(sync.Ac2Member("TILLX16", "Alpha Tester", None, "bravo@example.com"), log=True)
        result = self.run_sync("ac2_to_shopify")
        # BF2a (design 2.3.3): AC2 -> Shopify now links an email-only member
        # by email under the two-word name rule (Shopify -> AC2 is unchanged).
        self.assertEqual((result["counts"].get("linked_existing_shopify_customer_by_email"), self.shopify.created), (1, []))
        self.assertEqual(self.links()[gid(16)], "TILLX16")

    def test_row_D5_open_uncertain_write_holds_the_customer(self):
        now = dl.ts(self.now)
        with self.ledger.tx() as conn:
            conn.execute(
                "INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, code, created_at, updated_at, intent_digest) "
                "VALUES ('write-d5', 'shopify_to_ac2', ?, 'M000901', 'm000901', 'UNCERTAIN', 'writer_timeout', ?, ?, 'sha256:x')", (gid(17), now, now),
            )
        self.signup(17)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.ac2.creates, self.pending(17)), ([], ("SKIPPED", "customer_held_by_open_write")))
        self.assertIn("customer_held_by_open_write", result["alerts"])

    def uncertain_create(self, n: int, found_name: str) -> None:
        def taken_by(member_no, payload, *, write_id):
            self.ac2.creates.append((member_no, dict(payload)))
            self.ac2.add(sync.Ac2Member(member_no, found_name, payload["mobile_phone"] if found_name == payload["name"] else None))
            return "WRITE_OUTCOME_UNCERTAIN", "writer_failed_after_claim"

        self.ac2.create_member = taken_by
        self.signup(n)
        self.run_sync("shopify_to_ac2")
        del self.ac2.create_member

    def test_row_D6_uncertain_write_found_with_equal_digest_resolves_and_links(self):
        self.uncertain_create(18, "Alpha Tester")
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), result["counts"]["uncertain_write_resolved_linked"]), ({gid(18): sg(18)}, 1))
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "RESOLVED")
        self.assertEqual(len(self.ac2.creates), 1)

    def test_row_D7_uncertain_write_found_with_another_digest_stays_uncertain(self):
        self.uncertain_create(19, "Kilo Other")
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), result["counts"]["uncertain_write_identity_mismatch"]), ({}, 1))
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")
        self.assertEqual(len(self.ac2.creates), 1)

    # -- L10 -----------------------------------------------------------------------
    def walk_ins(self, numbers) -> None:
        for n in numbers:
            self.ac2.add(sync.Ac2Member(sg(n), "Walk In", sg(n), em(n)), log=True)  # BF2a: creates need an email

    def test_row_ML10a_a_linkable_row_is_decided_behind_twenty_would_create_rows(self):
        off = {"shopify_create_enabled": False}
        self.run_sync("ac2_to_shopify", **off)  # watermark
        self.walk_ins(range(1, 21))
        self.assertEqual(self.run_sync("ac2_to_shopify", **off)["counts"]["shopify_create_disabled"], 20)
        self.shopify.add(customer(21, tags=()))
        self.ac2.add(sync.Ac2Member("TILL21", "Alpha Tester", local(21)), log=True)
        result = self.run_sync("ac2_to_shopify", **off)
        self.assertEqual(self.links(), {gid(21): "TILL21"})
        self.assertEqual((result["counts"]["linked_existing_shopify_customer"], self.shopify.created), (1, []))

    def test_row_ML10b_a_full_batch_of_would_create_rows_alerts_once_per_run(self):
        off = {"shopify_create_enabled": False}
        self.run_sync("ac2_to_shopify", **off)  # watermark
        self.walk_ins(range(1, 26))
        self.run_sync("ac2_to_shopify", **off)
        self.run_sync("ac2_to_shopify", **off)  # the last 5 are read: all 25 wait for the switch
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM ac2_pending WHERE state = 'PENDING' AND code = 'would_create'").fetchone()[0], 25)
        for _ in range(2):
            result = self.run_sync("ac2_to_shopify", **off)
            self.assertEqual((result["alerts"], result["counts"]["ac2_pending_would_create_backlog"]), (["ac2_pending_would_create_backlog"], 1))
            self.assertEqual((result["writes"], self.shopify.created), (0, []))

    def would_create_backlog(self, count: int) -> None:
        off = {"shopify_create_enabled": False}
        self.run_sync("ac2_to_shopify", **off)  # watermark
        self.walk_ins(range(1, count + 1))
        self.run_sync("ac2_to_shopify", **off)
        self.run_sync("ac2_to_shopify", **off)

    def test_row_ML10c_creates_turned_on_drain_the_backlog_oldest_first_within_the_cap(self):
        self.would_create_backlog(25)
        for run in range(1, 6):
            result = self.run_sync("ac2_to_shopify", max_writes_per_run=5)
            self.assertEqual(result["writes"], 5)
            self.assertEqual([c["phone"] for c in self.shopify.created], [plus(sg(n)) for n in range(1, 5 * run + 1)])
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM ac2_pending WHERE state = 'PENDING'").fetchone()[0], 0)
        self.assertEqual(self.run_sync("ac2_to_shopify", max_writes_per_run=5)["writes"], 0)  # each created exactly once

    def test_row_ML10d_creates_on_a_new_walk_in_waits_behind_the_older_backlog(self):
        # G2 #281 LATER-1: 25 would_create rows + 1 new walk-in after the
        # switch: the whole queue is created oldest first, the new one last.
        self.would_create_backlog(25)
        self.walk_ins([26])
        for _ in range(6):
            self.run_sync("ac2_to_shopify", max_writes_per_run=5)
        self.assertEqual([c["phone"] for c in self.shopify.created], [plus(sg(n)) for n in range(1, 27)])

    # -- task ----------------------------------------------------------------------
    def test_row_T4_a_second_runner_is_refused_by_the_ledger_lock(self):
        runs = self.ledger.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.SyncLedger(self.temp, check_custody=False)
        self.assertEqual(caught.exception.code, "ledger_locked_by_another_owner")
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], runs)

    def test_row_T5_digest_is_read_only_masked_and_exits_0(self):
        import hashlib

        root = self.private_root()
        self.ledger.close()
        self.ledger = sync.SyncLedger(root, clock=lambda: self.now)
        self.ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, "initial_link_completed_at", dl.ts(CUTOVER))
        self.signup(20, phone=None)
        self.signup(22)
        self.ac2.add(sync.Ac2Member(sg(22), "STAFF TYPED", None, created_at=T0 + timedelta(days=1, hours=3)))
        self.run_sync("shopify_to_ac2", ac2_create_enabled=False)
        self.run_sync("shopify_to_ac2", ac2_create_enabled=False)
        self.ledger.close()
        self.ledger = sync.SyncLedger(self.temp, check_custody=False)  # tearDown closes this one

        def fingerprint():
            # The database file itself, plus any write-ahead log content (a
            # read-only reader may leave SQLite's empty -wal/-shm files).
            wal = root / (sync.LEDGER_FILE + "-wal")
            return hashlib.sha256((root / sync.LEDGER_FILE).read_bytes()).hexdigest(), (wal.stat().st_size if wal.exists() else 0)

        before = fingerprint()
        config = config_value(**LIVE_KEYS, state_root=str(root))
        with mock.patch.object(dl, "utc_now", return_value=self.now + timedelta(minutes=1)):
            code, out = self.cli("digest", "--hours", "24", config=config)
        self.assertEqual(code, 0)
        self.assertEqual(fingerprint(), before)
        self.assertEqual(before[1], 0)
        self.assertEqual((out["schema"], out["status"], out["autocount_book"], out["runs"]["completed"], out["runs"]["unfinished"]), (sync.DIGEST_SCHEMA, "ok", PROD_BOOK, 2, 0))
        self.assertEqual(out["alerts"], {"memberno_exists_outside_window": 1, "no_phone_sign_up_needs_staff": 1})
        self.assertEqual(out["open"]["uncertain_writes"], 0)
        refs = {(r["code"], r.get("member_no_masked")) for r in out["alert_refs"]}
        self.assertEqual(refs, {("no_phone_sign_up_needs_staff", None), ("memberno_exists_outside_window", "*******" + sg(22)[-3:])})
        self.assertTrue(all(re.fullmatch(r"c-[0-9a-f]+", r["ref"]) for r in out["alert_refs"]))
        self.assert_no_pii(out)
        self.assertNotIn("gid://", json.dumps(out))
        for bad in ("0", "721"):
            self.assertEqual(self.cli("digest", "--hours", bad, config=config), (2, {"status": "refused", "code": "digest_hours_invalid"}))

    # -- VM facts ------------------------------------------------------------------
    def test_row_V4_initial_link_never_links_a_phone_held_by_two_members(self):
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM watermarks WHERE name = 'initial_link_completed_at'")
        made = CUTOVER - timedelta(days=30)
        self.shopify.add(replace(customer(23, tags=()), created_at=made, updated_at=made, registration_at=None))
        self.ac2.add(sync.Ac2Member(sg(23), "ONE", None))
        self.ac2.add(sync.Ac2Member(local(23), "TWO", None))  # the same phone in its 8-digit form
        for apply in (False, True):
            with self.subTest(apply=apply):
                result = self.engine(initial_link_enabled=True).initial_link(apply=apply)
                self.assertEqual(result["alerts"], ["initial_link_member_no_conflict"])
                flagged = [r for r in result["refs"] if r["code"] == "initial_link_member_no_conflict"]
                self.assertEqual(flagged, [{"ref": self.ledger.ref("c", gid(23)), "action": "skip", "code": "initial_link_member_no_conflict", "member_no_masked": sync.mask_last3(sg(23))}])
                self.assertEqual(self.links(), {})
                self.assert_no_pii(result)

    def test_row_V9_the_live_book_logs_in_only_as_the_sync_user(self):
        # The ``dedicated`` login mode (a separate sync user).
        for overrides, code in (
            ({"ac2_credential_target": None}, "sync_config_ac2_credential_target_live_required"),
            ({"ac2_credential_target": "XB-AC2-Owner"}, "sync_config_ac2_credential_target_live_required"),
            ({"ac2_refused_user_ids": []}, "sync_config_ac2_refused_user_ids_live_required"),
            ({"ac2_refused_user_ids": ["bad user"]}, "sync_config_ac2_refused_user_ids_invalid"),
        ):
            with self.subTest(code=code, overrides=overrides), self.assertRaises(dl.DirectLocalError) as caught:
                live_config(**{**DEDICATED_KEYS, **overrides})
            self.assertEqual(caught.exception.code, code)
        secret = "fake-secret-value-9f2c"
        for user in (FAKE_OWNER_USER, FAKE_OWNER_USER.upper()):
            with self.subTest(user=user), self.assertRaises(dl.DirectLocalError) as caught:
                sync.load_ac2_credential("XB-AC2-MemberSync", refused_user_ids=live_config(**DEDICATED_KEYS).ac2_refused_user_ids, cred_read=lambda target: (user, secret))
            self.assertEqual(caught.exception.code, "ac2_credential_user_refused")
            self.assertNotIn(secret, str(caught.exception))
        with mock.patch.object(sync, "_win_cred_read", return_value=(FAKE_OWNER_USER, secret)):
            self.assertEqual(self.cli("check-credential", config=config_value(**DEDICATED_KEYS)), (2, {"status": "refused", "code": "ac2_credential_user_refused"}))
        with mock.patch.object(sync, "_win_cred_read", return_value=("syncfake02", secret)):
            self.assertEqual(self.cli("check-credential", config=config_value(**DEDICATED_KEYS)), (0, {"status": "ok", "user_id": "*******e02", "secret_present": True}))
        built = []
        with mock.patch.object(sync, "_win_cred_read", return_value=(FAKE_OWNER_USER, secret)), \
                mock.patch.object(sync.SyncShopifyClient, "verify_session", lambda self, **kw: None), \
                mock.patch.object(sync, "SyncBridgeClient", side_effect=lambda *a, **kw: built.append(1)):
            with self.assertRaises(dl.DirectLocalError) as caught:
                sync.build_real_engine(live_config(**DEDICATED_KEYS), self.ledger, environ={"XB_SHOPIFY_SYNC_TOKEN": "shpat_synthetic_token_value_0001"})
        self.assertEqual((caught.exception.code, built), ("ac2_credential_user_refused", []))  # no bridge, so no login

    def test_row_V9b_the_live_credential_target_is_used_only_by_the_live_config(self):
        # G2 #281 LATER-3: the test book has its own target; any spelling of
        # the live target is refused there (Credential Manager ignores case).
        for target in (sync.LIVE_CREDENTIAL_TARGET, "xb-ac2-membersync", "XB-AC2-MEMBERSYNC", "XB-AC2-MemberSync "):
            with self.subTest(target=target), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(ac2_credential_target=target)
            self.assertEqual(caught.exception.code, "sync_config_ac2_credential_target_live_only")
        secret = "fake-secret-value-9f2c"
        read = []
        with mock.patch.object(sync, "_win_cred_read", side_effect=lambda target: read.append(target) or ("syncfake02", secret)):
            refused = self.cli("check-credential", config=config_value(ac2_credential_target=sync.LIVE_CREDENTIAL_TARGET))
            accepted = self.cli("check-credential", config=config_value(ac2_credential_target=sync.TEST_CREDENTIAL_TARGET))
        self.assertEqual(refused, (2, {"status": "refused", "code": "sync_config_ac2_credential_target_live_only"}))
        self.assertEqual(accepted, (0, {"status": "ok", "user_id": "*******e02", "secret_present": True}))
        self.assertEqual(read, [sync.TEST_CREDENTIAL_TARGET])  # the refused config never read a credential
        # The other way: the live config still needs exactly the live target,
        # and the test book keeps its other options (null, any other target).
        with self.assertRaises(dl.DirectLocalError) as caught:
            live_config(ac2_credential_target=sync.TEST_CREDENTIAL_TARGET)
        self.assertEqual(caught.exception.code, "sync_config_ac2_credential_target_live_required")
        self.assertEqual(live_config().ac2_credential_target, sync.LIVE_CREDENTIAL_TARGET)
        self.assertIsNone(make_config(ac2_credential_target=None).ac2_credential_target)
        self.assertEqual(make_config(ac2_credential_target=sync.TEST_CREDENTIAL_TARGET).ac2_credential_target, "XB-AC2-MemberSync-Test")

    def test_row_V9c_the_live_config_states_its_login_mode_and_owner_shared_uses_the_owners_login(self):
        # Owner 30 Oct 2026 ("Use my login"): no silent default either way.
        for overrides, code in (
            ({"ac2_login_mode": None}, "sync_config_ac2_login_mode_live_required"),
            ({"ac2_login_mode": "Owner_Shared"}, "sync_config_ac2_login_mode_invalid"),
            ({"ac2_login_mode": "owner_shared "}, "sync_config_ac2_login_mode_invalid"),
            ({"ac2_login_mode": "shared"}, "sync_config_ac2_login_mode_invalid"),
            # G2 #283 L2: non-ASCII lookalikes (a Cyrillic letter; fullwidth forms).
            ({"ac2_login_mode": "owner_\u0455hared"}, "sync_config_ac2_login_mode_invalid"),
            ({"ac2_login_mode": "\u043ewner_shared"}, "sync_config_ac2_login_mode_invalid"),
            ({"ac2_login_mode": "\uff4f\uff57\uff4e\uff45\uff52\uff3f\uff53\uff48\uff41\uff52\uff45\uff44"}, "sync_config_ac2_login_mode_invalid"),
            ({"ac2_login_mode": "dedicate\uff44"}, "sync_config_ac2_login_mode_invalid"),
            ({"ac2_login_mode": ""}, "sync_config_ac2_login_mode_invalid"),
            ({"ac2_login_mode": True}, "sync_config_ac2_login_mode_invalid"),
            ({"ac2_login_mode": ["owner_shared"]}, "sync_config_ac2_login_mode_invalid"),
            ({"ac2_refused_user_ids": [FAKE_OWNER_USER]}, "sync_config_ac2_refused_user_ids_owner_shared_refused"),
            ({"ac2_credential_target": None}, "sync_config_ac2_credential_target_live_required"),
            ({"ac2_create_without_phone": True}, "sync_config_ac2_create_without_phone_live_refused"),
        ):
            with self.subTest(overrides=overrides), self.assertRaises(dl.DirectLocalError) as caught:
                live_config(**overrides)
            self.assertEqual(caught.exception.code, code)
        missing = config_value(**LIVE_KEYS)
        del missing["ac2_login_mode"]
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.parse_config(missing)
        self.assertEqual(caught.exception.code, "sync_config_ac2_login_mode_live_required")
        config = live_config()
        self.assertEqual((config.ac2_login_mode, config.ac2_refused_user_ids), ("owner_shared", ()))
        self.assertEqual(config.summary()["ac2_login_mode"], "owner_shared")
        self.assertEqual(live_config(**DEDICATED_KEYS).summary()["ac2_login_mode"], "dedicated")
        # The test book: the mode may be left out (UAT as merged) or stated;
        # owner_shared with a refused list is a contradiction on either book.
        self.assertIsNone(make_config().ac2_login_mode)
        self.assertEqual(make_config(ac2_login_mode="owner_shared").ac2_login_mode, "owner_shared")
        self.assertEqual(make_config(ac2_login_mode="dedicated", ac2_refused_user_ids=[FAKE_OWNER_USER]).ac2_refused_user_ids, (FAKE_OWNER_USER,))
        for overrides, code in (({"ac2_login_mode": "other"}, "sync_config_ac2_login_mode_invalid"),
                                ({"ac2_login_mode": "owner_shared", "ac2_refused_user_ids": [FAKE_OWNER_USER]}, "sync_config_ac2_refused_user_ids_owner_shared_refused")):
            with self.subTest(book=TEST_BOOK, overrides=overrides), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(**overrides)
            self.assertEqual(caught.exception.code, code)
        # owner_shared: the Owner's own user is loaded and handed to the
        # bridge child; sa stays refused and the secret is never printed.
        secret = "fake-secret-value-9f2c"
        with mock.patch.object(sync, "_win_cred_read", return_value=(FAKE_OWNER_USER, secret)):
            self.assertEqual(self.cli("check-credential", config=config_value(**LIVE_KEYS)), (0, {"status": "ok", "user_id": "********e01", "secret_present": True}))
        code, out = self.cli("check-config", config=config_value(**LIVE_KEYS))
        self.assertEqual((code, out["ac2_login_mode"], out["ac2_refused_user_ids_count"]), (0, "owner_shared", 0))
        with mock.patch.object(sync, "_win_cred_read", return_value=("SA", secret)):
            self.assertEqual(self.cli("check-credential", config=config_value(**LIVE_KEYS)), (2, {"status": "refused", "code": "ac2_credential_sa_refused"}))
        built = []
        with mock.patch.object(sync, "_win_cred_read", return_value=(FAKE_OWNER_USER, secret)), \
                mock.patch.object(sync.SyncShopifyClient, "verify_session", lambda self, **kw: None), \
                mock.patch.object(sync, "SyncBridgeClient", side_effect=lambda *a, **kw: built.append(kw["env"]) or object()):
            sync.build_real_engine(live_config(), self.ledger, environ={"XB_SHOPIFY_SYNC_TOKEN": "shpat_synthetic_token_value_0001"})
        self.assertEqual(len(built), 1)
        self.assertEqual((built[0]["XB_AC2_USER_ID"], built[0][sync.AC2_PASSWORD_ENV]), (FAKE_OWNER_USER, secret))

    def test_row_V9d_owner_shared_fails_closed_when_autocount_refuses_the_login(self):
        # Owner 30 Oct 2026: the Owner's user may be refused by AutoCount
        # (signed in elsewhere in a way AutoCount rejects, no free licence,
        # wrong password). Same codes as before the decision; nothing written.
        self.assertEqual(live_config().ac2_login_mode, "owner_shared")
        claims = self.temp / "claims"
        claims.mkdir()
        for child_code in ("autocount_login_rejected", "autocount_authentication_failed", "autocount_session_initialization_failed"):
            refused = b"vendor noise\n" + json.dumps({"error": child_code}).encode()

            class Process:
                returncode = 1
                pid = 1

                def communicate(self, data, timeout=None):
                    return (refused, b"")

            client = sync.SyncBridgeClient(["powershell.exe"], autocount_book=PROD_BOOK, claims=claims, env={}, popen=lambda args, **kwargs: Process())
            with self.subTest(child_code=child_code, stage="read"), self.assertRaises(dl.BridgeError) as caught:
                client.lookup(sg(25), [])
            self.assertEqual(caught.exception.code, f"bridge_read_failed:{child_code}")
            # The run stops at its first AutoCount read: no write either side.
            self.signup(25)
            with self.subTest(child_code=child_code, stage="run"), \
                    mock.patch.object(self.ac2, "lookup", side_effect=dl.BridgeError(f"bridge_read_failed:{child_code}")), \
                    self.assertRaises(dl.BridgeError) as caught:
                self.engine().run(direction="both")
            self.assertEqual(caught.exception.code, f"bridge_read_failed:{child_code}")
            self.assertEqual((self.ac2.creates, self.shopify.created, self.links()), ([], [], {}))
            self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0], 0)
            # A create whose child is refused at login stops before its claim:
            # proven not written, under the same code as today.
            with mock.patch.object(client, "write_once", return_value=dl.WriteRun(started=True, exit_code=1, stdout=refused.decode())):
                state = client.create_member(sg(25), {"name": "Alpha"}, write_id="write-0001")
            self.assertEqual(state, ("NOT_WRITTEN_PROVEN", "writer_failed_before_claim"))
            self.assertEqual(list(claims.iterdir()), [])


class GoLiveEngineExtrasTests(GoLiveTestCase):
    """Go-live behaviour that is not its own matrix row."""

    def test_member_type_unknown_is_not_written_and_alerts(self):
        self.ac2.create_result = ("NOT_WRITTEN_PROVEN", "member_type_unknown")
        self.signup(24)
        result = self.run_sync("shopify_to_ac2")
        self.assertIn("member_type_unknown", result["alerts"])
        self.assertEqual((self.links(), self.pending(24)), ({}, ("PENDING", "ac2_not_written")))
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM writes").fetchone()[:], ("NOT_WRITTEN", "member_type_unknown"))

    def test_digest_prints_the_longest_and_median_run_time(self):
        # G2 #281 LATER-2: S4 and S7 compare duration_seconds_max with the
        # 600 s execution limit, so the digest must print it.
        root = self.private_root()
        ledger = sync.SyncLedger(root, clock=lambda: self.now)
        try:
            ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN)
            with ledger.tx() as conn:
                for n, seconds in enumerate((40, 595, 310)):
                    start = self.now - timedelta(hours=3, minutes=20 * n)
                    conn.execute("INSERT INTO runs(run_id, started_at, finished_at, summary) VALUES (?, ?, ?, '{}')",
                                 (f"run-{n}", dl.ts(start), dl.ts(start + timedelta(seconds=seconds))))
                conn.execute("INSERT INTO runs(run_id, started_at, finished_at, summary) VALUES ('run-stopped', ?, NULL, NULL)", (dl.ts(self.now - timedelta(hours=1)),))
        finally:
            ledger.close()
        with mock.patch.object(dl, "utc_now", return_value=self.now):
            code, out = self.cli("digest", "--hours", "24", config=config_value(**LIVE_KEYS, state_root=str(root)))
        self.assertEqual(code, 0)
        self.assertEqual(out["runs"], {"completed": 3, "unfinished": 1, "duration_seconds_max": 595, "duration_seconds_median": 310})

    def test_generator_is_never_used_on_the_live_book(self):
        self.assertEqual(self.engine()._allocate_generator(), (None, "member_no_generator_not_authorised"))
        self.assertEqual(self.ac2.generator_calls, 0)

    def test_bridge_refusal_before_the_claim_is_named(self):
        self.assertEqual(sync._bridge_refusal('vendor noise\n{"error":"member_type_unknown"}\n'), "member_type_unknown")
        self.assertIsNone(sync._bridge_refusal('{"error":"Login failed for user"}'))
        self.assertIsNone(sync._bridge_refusal("not json"))

    def test_live_example_config_fails_until_its_placeholders_are_set(self):
        example = example_config("member_sync.live.example.json")
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.parse_config(example)
        self.assertEqual(caught.exception.code, "sync_config_cutover_invalid")
        example["shopify_cutover_utc"] = dl.ts(CUTOVER)
        config = sync.parse_config(example)
        # Owner 30 Oct 2026 ("Use my login"): the example states that decision.
        self.assertEqual((config.ac2_login_mode, config.ac2_refused_user_ids), ("owner_shared", ()))
        self.assertEqual((config.autocount_book, config.ac2_create_member_type, config.ac2_credential_target), (PROD_BOOK, "Default", "XB-AC2-MemberSync"))
        self.assertFalse(config.ac2_create_enabled or config.shopify_create_enabled or config.initial_link_enabled or config.ac2_create_without_phone)
        self.assertIsNone(config.changelog_xml_column)
        test_example = sync.parse_config(example_config("member_sync.example.json"))
        self.assertNotEqual(config.state_root, test_example.state_root)


# --------------------------------------------------------------------------
# #155 P1 + P2 (G1 immediate create; G0 r2 #155:6610257893 and the owner
# decisions #155:6619639133). P1: the immediate-create timing mode, its caps
# and the wall-clock holds, all off by default. P2: the sign-up probe. Fake
# data only: reserved phones built at runtime, example.com, fake IDs.
# --------------------------------------------------------------------------

import hashlib  # noqa: E402

IMMEDIATE = {"immediate_create_enabled": True}
# The new keys written out at their defaults (and other values that must not
# change a run while the immediate path is off).
NEW_KEYS_OFF = {"immediate_create_enabled": False, "immediate_create_window_local": "all_day", "max_creates_per_hour": 6,
                "max_creates_per_day": 144, "probe_wake_enabled": False, "probe_max_wakes_per_day": 60}
LINK_KEYS_OFF = {"older_member_link_enabled": False, "near_number_check_enabled": False, "match_rule_enabled": False}  # #268 rows 53, 23 and 83
NEW_KEYS_OFF_ODD = {"immediate_create_enabled": False, "immediate_create_window_local": "23:00-01:00", "max_creates_per_hour": 1,
                    "max_creates_per_day": 1, "probe_wake_enabled": True, "probe_max_wakes_per_day": 1}
# The defaults-off golden trace: ``defaults_off_trace(sync)`` run on the
# 32e9b31 source of directlocal/xb_member_sync.py (that file loaded in place
# of this one; xb_directlocal and xb_shopify_direct are unchanged since). Only
# its SHA-256 and run count are kept: no data file (tests/ holds no JSON
# fixtures, test_member_intake_validate guardrail).
# #155 BF2a re-baseline (design 2.3.3, intended S6 rows only): the trace of
# main a6e7142 (still 4bcb98f2..., the 32e9b31 digest) and of the BF2a source
# differ in exactly one scenario, walk_ins_test_book runs 8 and 9 (AC2 ->
# Shopify): the two walk-ins with a phone and no email are no longer created
# (ac2_member_phone_only_not_created) and the member whose phone a customer
# holds under another name is held (ac2_phone_on_other_customer), not
# created without the phone; no Shopify create, write row or link for the
# three. Every other run, row and write is identical (scripted, BF2a G1).
# #155 BF2b re-baseline (G2 LATER 9, scenario only): walk_ins_test_book gains a walk-in with a
# phone and an email, one with an email only (both created in Shopify) and one linked by email.
# The trace of main 3340b03 (the BF2a source, its module loaded in place of this one with these
# scenarios) and of the BF2b source are identical, with the keys absent and with creates off
# (scripted, BF2b G1): BF2b changes no line the defaults-off trace walks.
GOLDEN_SOURCE_COMMIT = "bf2b"
GOLDEN_TRACE_SHA256_32E9B31 = "4bcb98f229cc481c4792326cffb10e1b3d0a1bb39a377242c19a1a8ac2d37ac6"
GOLDEN_TRACE_SHA256 = "8e322822bc9684b79ff456116334b5215418f60da3d1e1cf7c4268fa397eb240"
GOLDEN_TRACE_SHA256_CREATES_OFF = "f75aecb0e6984f6d995afda79a1bcad15665efc6b02f9d4ce96fbf6d6ad6d82c"
GOLDEN_TRACE_RUNS = 50
PROBE_TOKEN_ENV = {"XB_SHOPIFY_SYNC_TOKEN": "shpat_synthetic_token_value_0001"}


def _probe_module():
    import xb_member_sync_probe as probe

    return probe


# -- defaults-off equivalence: one deterministic trace over the fixtures above --

class _EquivalenceWorld:
    """One ledger, the in-memory fakes and a fake clock; every run's result
    is kept. The ledger ref key is fixed so refs and digests repeat."""

    def __init__(self, module, temp: Path, book: str, settings: dict, readers_ready: bool = False):
        self.module = module
        self.book = book
        self.settings = settings
        self.now = T0 + timedelta(hours=1)
        self.ledger = module.SyncLedger(temp, clock=lambda: self.now, check_custody=False)
        with mock.patch.object(module.secrets, "token_hex", return_value="5a" * 32):
            self.ledger.init_meta(autocount_book=book, store_gid=STORE, shop_domain=DOMAIN)
        self.shopify, self.ac2 = FakeShopify(), FakeAc2()
        self.results: list[dict] = []
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, "initial_link_completed_at", dl.ts(CUTOVER))
        if readers_ready:  # #268 PR-B: the link void sidecar made, with no void in it
            self.ledger.mark_readers_ready()

    def run(self, direction: str = "both", **overrides) -> dict:
        settings = {"ac2_create_enabled": True, "shopify_create_enabled": True, "changelog_xml_column": "Content"}
        if self.book == PROD_BOOK:
            settings.update(LIVE_KEYS)
        settings.update(self.settings)
        settings.update(overrides)
        config = self.module.parse_config(config_value(**settings))
        result = self.module.SyncEngine(self.ledger, config, shopify=self.shopify, ac2=self.ac2).run(direction=direction)
        self.results.append(result)
        return result

    def dump(self) -> dict:
        tables = {
            "links": "SELECT customer_gid, member_no, member_no_key, origin, code, created_at FROM links",
            "writes": "SELECT direction, customer_gid, member_no, member_no_key, state, code, created_at, updated_at, intent_digest FROM writes",
            "shopify_pending": "SELECT * FROM shopify_pending", "ac2_pending": "SELECT * FROM ac2_pending", "watermarks": "SELECT * FROM watermarks",
            "member_snapshots": "SELECT * FROM member_snapshots", "changelog_seen": "SELECT * FROM changelog_seen",
            "runs": "SELECT started_at, finished_at, summary FROM runs",
        }
        return {name: sorted(([*row] for row in self.ledger.conn.execute(sql)), key=json.dumps) for name, sql in tables.items()}


def _scenario_staff_first(w: _EquivalenceWorld) -> None:
    w.run("ac2_to_shopify")  # ChangeLog watermark
    w.shopify.add(replace(customer(40), created_at=T0))
    w.shopify.add(replace(customer(41, phone=None), created_at=T0))
    w.shopify.add(replace(customer(42, first="Mary Ann", last="Lee"), created_at=T0))
    w.ac2.add(sync.Ac2Member("STAFF43", "Mary A Lee", local(43)))
    w.shopify.add(replace(customer(43, first="Mary Ann", last="Lee"), created_at=T0))
    w.run("shopify_to_ac2")
    w.ac2.add(sync.Ac2Member(sg(42), "MARY A LEE", None, created_at=T0 + timedelta(minutes=4)), log=True)
    w.now = T0 + timedelta(hours=3)
    w.run()
    w.now = T0 + timedelta(days=1)
    w.run()
    w.run()
    w.now = T0 + timedelta(days=2)
    w.run()


def _scenario_holds(w: _EquivalenceWorld) -> None:
    w.run("ac2_to_shopify")
    w.shopify.add(replace(customer(60), created_at=T0, registration_at=None, registration_value=None))
    for minute in (0, 0, 1, 1, 2, 3):
        w.now = T0 + timedelta(hours=1, minutes=minute)
        w.run("shopify_to_ac2")
    w.shopify.add(replace(customer(61), created_at=T0, registration_at=None, registration_value=None))
    w.ac2.add(sync.Ac2Member(sg(61), "SOMEONE ELSE", None, created_at=T0 + timedelta(minutes=1)), log=True)
    for minute in (4, 4, 5, 5, 6, 7):
        w.now = T0 + timedelta(hours=1, minutes=minute)
        w.run("ac2_to_shopify")


def _scenario_walk_ins(w: _EquivalenceWorld) -> None:
    w.run("ac2_to_shopify")
    for n in range(75, 80):
        w.shopify.add(replace(customer(n), created_at=T0))
    w.run("shopify_to_ac2")
    w.ac2.add(sync.Ac2Member(sg(30), "Walk In Person", None, created_at=T0 + timedelta(minutes=1)), log=True)
    for _ in range(6):
        w.run("ac2_to_shopify", max_pending_rechecks_per_run=3)
    w.run("ac2_to_shopify")
    w.ac2.add(sync.Ac2Member("T0099", "Bravo Walker", sg(31)), log=True)
    w.shopify.add(replace(customer(32, first="Charlie", last="Day"), tags=()))
    w.ac2.add(sync.Ac2Member("T0100", "Charlie Day", sg(32)), log=True)
    w.ac2.add(sync.Ac2Member("T0101", "Other Person", sg(32)), log=True)
    # #155 BF2b (G2 LATER 9): the trace keeps a Shopify create and the email path: a walk-in
    # with a phone and an email, one with an email only, and one whose email a customer holds.
    w.ac2.add(sync.Ac2Member("T0102", "Delta Walker", sg(33), em(33)), log=True)
    w.ac2.add(sync.Ac2Member("T0103", "Echo Walker", None, em(34)), log=True)
    w.shopify.add(replace(customer(35, first="Foxtrot", last="Walker", phone=None, email=em(35)), tags=()))
    w.ac2.add(sync.Ac2Member("T0104", "Foxtrot Walker", None, em(35)), log=True)
    w.run("ac2_to_shopify")
    w.now += timedelta(minutes=15)
    w.run()


def _scenario_writes(w: _EquivalenceWorld) -> None:
    w.run("ac2_to_shopify")
    for n in range(1, 9):
        w.shopify.add(replace(customer(n), created_at=T0))
    w.ac2.add(sync.Ac2Member("STAFF05", "Someone Else", local(5)))
    w.now = T0 + timedelta(days=1)
    w.run(max_writes_per_run=3)
    w.ac2.create_result = ("WRITE_OUTCOME_UNCERTAIN", "writer_timeout")
    w.run(max_writes_per_run=1)
    w.ac2.create_result = ("NOT_WRITTEN_PROVEN", "member_no_taken")
    w.run(max_writes_per_run=1)
    w.ac2.create_result = ("CREATED_VERIFIED", None)
    w.now += timedelta(minutes=15)
    w.run()
    w.run()
    w.shopify.add(replace(customer(9), created_at=T0))
    w.now = T0 + timedelta(days=1, hours=1)
    w.run(ac2_create_enabled=False)


EQUIVALENCE_SCENARIOS = (
    ("staff_first_test_book", TEST_BOOK, _scenario_staff_first), ("staff_first_live_book", PROD_BOOK, _scenario_staff_first),
    ("holds_test_book", TEST_BOOK, _scenario_holds), ("walk_ins_test_book", TEST_BOOK, _scenario_walk_ins),
    ("writes_test_book", TEST_BOOK, _scenario_writes), ("writes_live_book", PROD_BOOK, _scenario_writes),
)


def defaults_off_trace(module, settings: dict | None = None, *, readers_ready: bool = False) -> dict:
    """Every run result, the final ledger rows (random IDs left out) and the
    fakes' writes of each scenario, for ``module`` (this source, or the
    32e9b31 source when the golden digest is made)."""

    trace = {}
    for name, book, scenario in EQUIVALENCE_SCENARIOS:
        temp = Path(tempfile.mkdtemp(prefix="xb-member-sync-equivalence-"))
        try:
            world = _EquivalenceWorld(module, temp, book, dict(settings or {}), readers_ready)
            try:
                scenario(world)
                trace[name] = {"runs": world.results, "ledger": world.dump(), "ac2_creates": [[m, p] for m, p in world.ac2.creates],
                               "shopify_created": world.shopify.created, "generator_calls": world.ac2.generator_calls}
            finally:
                world.ledger.close()
        finally:
            shutil.rmtree(temp, ignore_errors=True)
    return trace


def trace_digest(trace: dict) -> str:
    return hashlib.sha256(json.dumps(trace, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def trace_outline(trace: dict) -> dict:
    """Counts, alerts and writes per run (printed when the digest differs)."""

    return {name: [{"counts": r["counts"], "alerts": r["alerts"], "writes": r["writes"]} for r in item["runs"]] for name, item in trace.items()}


class DefaultsOffEquivalenceTests(unittest.TestCase):
    """Sequencing (owner, 4 Nov 2026): with the new switches off this source
    decides every run exactly as 32e9b31 did: the trace's SHA-256 equals the
    one made on the 32e9b31 source, except the intended BF2a S6 rows
    (GOLDEN_TRACE_SHA256, re-baselined on the BF2a source)."""

    def assert_matches_golden(self, settings: dict | None, digest: str = GOLDEN_TRACE_SHA256) -> None:
        self.assertEqual(GOLDEN_SOURCE_COMMIT, "bf2b")
        trace = defaults_off_trace(sync, settings)
        self.assertEqual(sum(len(item["runs"]) for item in trace.values()), GOLDEN_TRACE_RUNS)
        self.assertEqual(trace_digest(trace), digest, json.dumps(trace_outline(trace), sort_keys=True))

    def test_new_keys_absent(self):
        self.assert_matches_golden(None)

    def test_creates_off_as_on_the_live_task(self):
        # #155 BF2b: the live task runs with shopify_create_enabled false until the S6 sitting.
        self.assert_matches_golden({"shopify_create_enabled": False}, GOLDEN_TRACE_SHA256_CREATES_OFF)

    def test_bf2b_caps_change_no_live_run(self):
        self.assert_matches_golden({"backfill_members_max_per_call": None, "backfill_members_max_per_hour": None})
        self.assert_matches_golden({"backfill_members_max_per_call": 25, "backfill_members_max_per_hour": 60})

    def test_new_keys_written_out_at_their_defaults(self):
        self.assert_matches_golden(NEW_KEYS_OFF)
        self.assert_matches_golden(LINK_KEYS_OFF)

    def test_other_values_change_nothing_while_the_immediate_path_is_off(self):
        self.assert_matches_golden(NEW_KEYS_OFF_ODD)

    def test_the_trace_covers_the_decisions_that_matter(self):
        # The digest is only as strong as what the scenarios exercise.
        trace = defaults_off_trace(sync)
        codes = {code for item in trace.values() for run in item["runs"] for code in run["counts"]}
        for code in ("waiting_for_staff", "created_after_wait", "memberno_and_created_time_match", "no_phone_sign_up_needs_staff",
                     "no_phone_generator_member_no", "shopify_registration_event_pending", "ac2_member_held_for_sign_up", "ac2_member_hold_stuck",
                     "ac2_member_hold_requeued", "ac2_create_not_written", "ac2_create_uncertain", "uncertain_write_resolved_linked",
                     "max_writes_per_run_reached", "shared_phone_name_fallback", "ac2_insert_linked_or_own_write",
                     "linked_existing_shopify_customer", "sign_up_past_cutoff_create_disabled",
                     # BF2a: the intended S6 rows (the trace's creates in Shopify were these).
                     "ac2_member_phone_only_not_created", "ac2_phone_on_other_customer",
                     # BF2b (G2 LATER 9): a Shopify create and the email path stay in the trace.
                     "shopify_customer_created", "linked_existing_shopify_customer_by_email"):
            self.assertIn(code, codes)
        self.assertEqual(sum(len(item["shopify_created"]) for item in trace.values()), 2)
        self.assertEqual(sorted("phone" in item for scenario in trace.values() for item in scenario["shopify_created"]), [False, True])
        self.assertEqual({book for _, book, _ in EQUIVALENCE_SCENARIOS}, {TEST_BOOK, PROD_BOOK})


# -- configuration ---------------------------------------------------------------

class ImmediateCreateConfigTests(unittest.TestCase):
    def test_defaults_are_off_with_the_owner_caps(self):
        config = make_config()
        self.assertEqual(
            (config.immediate_create_enabled, config.immediate_create_window_local, config.max_creates_per_hour, config.max_creates_per_day,
             config.probe_wake_enabled, config.probe_max_wakes_per_day),
            (False, "all_day", 6, 144, False, 60))
        self.assertFalse(config.immediate_path_active)
        self.assertFalse(make_config(immediate_create_enabled=True).immediate_path_active)  # creates still off
        self.assertTrue(make_config(immediate_create_enabled=True, ac2_create_enabled=True).immediate_path_active)
        summary = make_config(**NEW_KEYS_OFF).summary()
        for key, value in NEW_KEYS_OFF.items():
            self.assertEqual(summary[key], value)

    def test_window_values_and_lookalikes(self):
        for good in ("all_day", "10:00-22:00", "22:00-06:00", "00:00-23:59", "06:00-00:00"):
            self.assertEqual(make_config(immediate_create_window_local=good).immediate_create_window_local, good)
        for bad in ("All_Day", "ALL_DAY", "all-day", "allday", "all_day ", " all_day", "10:00-10:00", "00:00-24:00", "24:00-01:00", "10:00 - 22:00",
                    "10:00-22:00 ", "1000-2200", "10:00–22:00", "10:00-22:0", "9:00-22:00", "10:00-22:00\n", "", None, 1, True, ["10:00", "22:00"]):
            with self.subTest(window=ascii(bad)), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(immediate_create_window_local=bad)
            self.assertEqual(caught.exception.code, "sync_config_immediate_create_window_local_invalid")

    def test_switches_are_strict_booleans(self):
        for key in ("immediate_create_enabled", "probe_wake_enabled"):
            for bad in (1, 0, "true", "false", None, "True"):
                with self.subTest(key=key, value=bad), self.assertRaises(dl.DirectLocalError) as caught:
                    make_config(**{key: bad})
                self.assertEqual(caught.exception.code, f"sync_config_{key}_invalid")

    def test_caps_and_wake_cap_bounds(self):
        for key, low, high in (("max_creates_per_hour", 1, 30), ("max_creates_per_day", 1, 720), ("probe_max_wakes_per_day", 1, 240)):
            for good in (low, high):
                extra = {"max_creates_per_hour": 1} if key == "max_creates_per_day" else {}
                self.assertEqual(getattr(make_config(**{key: good}, **extra), key), good)
            for bad in (low - 1, -1, high + 1, "6", 6.0, True, None):
                with self.subTest(key=key, value=bad), self.assertRaises(dl.DirectLocalError) as caught:
                    make_config(**{key: bad})
                self.assertEqual(caught.exception.code, f"sync_config_{key}_invalid")
        with self.assertRaises(dl.DirectLocalError) as caught:
            make_config(max_creates_per_hour=7, max_creates_per_day=6)
        self.assertEqual(caught.exception.code, "sync_config_max_creates_per_day_invalid")
        self.assertEqual(make_config(max_creates_per_hour=6, max_creates_per_day=6).max_creates_per_day, 6)

    def test_unknown_and_lookalike_keys_are_refused(self):
        for key in ("immediate_create", "immediate_create_enabled ", "Immediate_create_enabled", "max_create_per_hour", "probe_enabled", "immediate_create_window"):
            with self.subTest(key=key), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(**{key: False})
            self.assertEqual(caught.exception.code, "sync_config_keys_invalid")

    def test_live_example_config_allows_all_hours_with_every_switch_off(self):
        example = example_config("member_sync.live.example.json")
        example["shopify_cutover_utc"] = dl.ts(CUTOVER)
        config = sync.parse_config(example)
        self.assertEqual((config.immediate_create_window_local, config.max_creates_per_hour, config.max_creates_per_day), ("all_day", 6, 144))
        self.assertFalse(config.immediate_create_enabled or config.probe_wake_enabled or config.ac2_create_enabled)
        self.assertEqual(config.ac2_create_member_type, "Default")  # owner D2: never a qualified type
        self.assertEqual({k: example[k] for k in NEW_KEYS_OFF}, NEW_KEYS_OFF)

    def test_check_config_prints_the_new_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps(config_value(**IMMEDIATE, immediate_create_window_local="10:00-22:00")), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = sync.main(["check-config", "--config", str(path)])
        value = json.loads(out.getvalue())
        self.assertEqual((code, value["immediate_create_enabled"], value["immediate_create_window_local"], value["max_creates_per_hour"]), (0, True, "10:00-22:00", 6))


class CreateWindowTests(unittest.TestCase):
    def test_all_day_includes_midnight_and_the_last_second(self):
        for moment in (sgt(21, 0, 0), sgt(21, 23, 59) + timedelta(seconds=59), sgt(21, 6, 0), sgt(21, 12, 0)):
            self.assertTrue(sync.in_create_window(moment, "all_day"))

    def test_day_window_start_included_end_excluded(self):
        window = "10:00-22:00"
        self.assertFalse(sync.in_create_window(sgt(21, 9, 59) + timedelta(seconds=59), window))
        self.assertTrue(sync.in_create_window(sgt(21, 10, 0), window))
        self.assertTrue(sync.in_create_window(sgt(21, 21, 59) + timedelta(seconds=59), window))
        self.assertFalse(sync.in_create_window(sgt(21, 22, 0), window))
        self.assertFalse(sync.in_create_window(sgt(21, 0, 0), window))

    def test_window_over_midnight(self):
        window = "22:00-06:00"
        self.assertTrue(sync.in_create_window(sgt(21, 22, 0), window))
        self.assertTrue(sync.in_create_window(sgt(21, 23, 59) + timedelta(seconds=59), window))
        self.assertTrue(sync.in_create_window(sgt(22, 0, 0), window))
        self.assertTrue(sync.in_create_window(sgt(22, 5, 59) + timedelta(seconds=59), window))
        self.assertFalse(sync.in_create_window(sgt(22, 6, 0), window))
        self.assertFalse(sync.in_create_window(sgt(21, 21, 59), window))
        self.assertFalse(sync.in_create_window(sgt(22, 0, 0), "06:00-00:00"))
        self.assertTrue(sync.in_create_window(sgt(21, 23, 59), "06:00-00:00"))

    def test_utc_is_read_in_singapore_time(self):
        # 14:30 UTC is 22:30 in Singapore: outside 10:00-22:00, inside 22:00-06:00.
        moment = datetime(2026, 10, 21, 14, 30, tzinfo=timezone.utc)
        self.assertFalse(sync.in_create_window(moment, "10:00-22:00"))
        self.assertTrue(sync.in_create_window(moment, "22:00-06:00"))


# -- the immediate path ------------------------------------------------------------

class ImmediateCreateTests(GoLiveTestCase):
    """Owner D1 (all hours), D2 (member type Default), D3 (staff keying stays),
    D4 (no phone unchanged), on the live book (owner_shared, max 1 write)."""

    def setUp(self):
        super().setUp()
        self.now = T0 + timedelta(minutes=2)  # 10:02 Singapore time; the 06:00 cutoff is tomorrow

    def immediate(self, direction="shopify_to_ac2", **overrides):
        return self.run_sync(direction, **{**IMMEDIATE, "max_writes_per_run": 1, **overrides})

    def test_an_unmatched_sign_up_is_created_at_once_with_a_count_not_an_alert(self):
        self.signup(50)
        result = self.immediate()
        self.assertEqual([(m, p["member_type"]) for m, p in self.ac2.creates], [(sg(50), "Default")])
        self.assertEqual((result["counts"]["ac2_member_created"], result["counts"]["created_immediately"], result["counts"]["new_member_phone"]), (1, 1, 1))
        self.assertNotIn("created_after_wait", result["counts"])
        self.assertEqual((result["alerts"], result["status"]), ([], "completed"))
        self.assertEqual(result["create_latency_seconds"], [120])
        self.assertEqual((self.links(), self.pending(50)), ({gid(50): sg(50)}, ("DONE", "new_member_phone")))
        self.assert_no_pii(result)

    def test_at_any_hour_by_default(self):
        for n, hour in ((51, 0), (52, 3), (53, 23)):
            at = sgt(21, hour, 1)
            self.signup(n, at=at.astimezone(timezone.utc))
            self.now = at + timedelta(minutes=1)
            self.assertEqual(self.immediate()["counts"]["created_immediately"], 1)
        self.assertEqual([m for m, _ in self.ac2.creates], [sg(51), sg(52), sg(53)])

    def test_outside_the_window_it_waits_for_six_as_today(self):
        self.signup(54)
        result = self.immediate(immediate_create_window_local="11:00-12:00")
        self.assertEqual((result["counts"]["waiting_for_staff"], self.ac2.creates, self.pending(54)), (1, [], ("PENDING", "waiting_for_staff")))
        self.now = sgt(21, 11, 0).astimezone(timezone.utc)
        self.assertEqual(self.immediate(immediate_create_window_local="11:00-12:00")["counts"]["created_immediately"], 1)

    def test_switch_off_or_creates_off_is_todays_rule(self):
        self.signup(55)
        for overrides in ({"immediate_create_enabled": False}, {"ac2_create_enabled": False}):
            with self.subTest(**overrides):
                result = self.immediate(**overrides)
                self.assertEqual((result["counts"]["waiting_for_staff"], result["alerts"], self.ac2.creates), (1, [], []))
                self.assertNotIn("sign_up_past_cutoff_create_disabled", result["counts"])

    def test_created_after_wait_only_on_the_six_oclock_path(self):
        self.signup(56)
        self.immediate(immediate_create_window_local="11:00-12:00")  # waits (outside the window)
        self.now = sgt(22, 6, 0).astimezone(timezone.utc)  # the cutoff, still outside the window
        result = self.immediate(immediate_create_window_local="11:00-12:00")
        self.assertEqual((result["counts"]["created_after_wait"], result["alerts"]), (1, ["created_after_wait"]))
        self.assertNotIn("created_immediately", result["counts"])
        # Latency is recorded on both paths while the switch is on ...
        self.assertEqual(result["create_latency_seconds"], [int((sgt(22, 6, 0) - sgt(21, 10, 0)).total_seconds())])
        # ... and never with it off (today's output, unchanged).
        self.signup(57)
        off = self.run_sync("shopify_to_ac2")
        self.assertEqual(off["counts"]["created_after_wait"], 1)
        self.assertNotIn("create_latency_seconds", off)

    def test_staff_key_at_hq_before_the_lookup_links_with_no_write(self):
        # D3: staff keep keying by hand. The member saved at HQ before the
        # sync looks is linked by MemberNo + CreatedTime; nothing is written.
        self.ac2.add(sync.Ac2Member(sg(58), "SOMEONE TYPED", None, created_at=T0 + timedelta(minutes=1)))
        self.signup(58)
        result = self.immediate()
        self.assertEqual((self.links(), self.ac2.creates, result["counts"]["memberno_and_created_time_match"]), ({gid(58): sg(58)}, [], 1))
        self.assertNotIn("created_immediately", result["counts"])

    def test_staff_save_between_lookup_and_save_is_proven_not_written_then_linked(self):
        # D3 / G0 r2 race 2: staff save the same MemberNo at HQ after the
        # sync's lookup and before its save. The bridge refuses the save
        # before the claim (member_no_taken, proven not written); the next
        # run finds the staff member and links it. Never created twice.
        class StaffSavesFirst(FakeAc2):
            def create_member(inner, member_no, payload, *, write_id):
                inner.creates.append((member_no, dict(payload)))
                inner.add(sync.Ac2Member(member_no, "SOMEONE TYPED", None, created_at=T0 + timedelta(minutes=1)), log=True)
                return "NOT_WRITTEN_PROVEN", "member_no_taken"

        self.ac2 = StaffSavesFirst()
        self.signup(59)
        first = self.immediate()
        self.assertEqual((len(self.ac2.creates), first["counts"]["ac2_create_not_written"], self.pending(59)), (1, 1, ("PENDING", "ac2_not_written")))
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM writes").fetchall()[0][:], ("NOT_WRITTEN", "member_no_taken"))
        self.assertEqual(self.links(), {})
        self.now += timedelta(minutes=1)
        second = self.immediate()
        self.assertEqual((self.links(), len(self.ac2.creates), second["counts"]["memberno_and_created_time_match"]), ({gid(59): sg(59)}, 1, 1))
        self.assertEqual(self.pending(59), ("DONE", "memberno_and_created_time_match"))

    def test_staff_key_after_the_sync_created_is_a_possible_duplicate_alert(self):
        self.signup(60, first="Mary Ann", last="Lee")
        self.immediate()
        self.ac2.add(sync.Ac2Member("TILL60", "MARY ANN LEE", local(60), created_at=T0 + timedelta(minutes=5)))
        self.now += timedelta(minutes=10)
        self.assertIn("possible_duplicate_member", self.immediate()["alerts"])
        self.assertEqual(len(self.ac2.creates), 1)

    def test_no_phone_sign_up_is_unchanged(self):
        # D4: never GetNextMemberNo on the live book; with the switch on the
        # staff alert is raised at once instead of after the cutoff.
        self.signup(61, phone=None)
        result = self.immediate()
        self.assertEqual((result["alerts"], self.ac2.creates, self.ac2.generator_calls), (["no_phone_sign_up_needs_staff"], [], 0))
        self.assertEqual(self.pending(61), ("SKIPPED", "no_phone_sign_up_needs_staff"))
        self.signup(62, phone=None)
        off = self.run_sync("shopify_to_ac2")  # switch off: waits, as today
        self.assertEqual((off["counts"]["waiting_for_staff"], self.pending(62)), (1, ("PENDING", "waiting_for_staff")))

    def test_ac2_to_shopify_never_sends_the_sync_created_member(self):
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.signup(63)
        result = self.immediate("both")
        self.assertEqual((len(self.ac2.creates), self.shopify.created, result["counts"]["ac2_insert_linked_or_own_write"]), (1, [], 1))
        self.now += timedelta(minutes=1)
        again = self.immediate("both")
        self.assertEqual((len(self.ac2.creates), self.shopify.created), (1, []))
        self.assertNotIn("shopify_customer_created", again["counts"])

    def test_pending_sign_ups_from_before_the_switch_are_created_on_the_next_run(self):
        for n in (64, 65):
            self.signup(n)
        self.run_sync("shopify_to_ac2")  # switch off: both wait
        result = self.immediate(max_writes_per_run=5)
        self.assertEqual((result["counts"]["created_immediately"], sorted(m for m, _ in self.ac2.creates)), (2, [sg(64), sg(65)]))


class CreateCapTests(GoLiveTestCase):
    """Owner D5: caps per hour and per day, both directions together, counted
    from the ledger's writes rows; over a cap the sign-up is held and falls
    back to the 06:00 rule, with one alert per hour."""

    def setUp(self):
        super().setUp()
        self.now = T0 + timedelta(minutes=2)

    def immediate(self, **overrides):
        return self.run_sync("shopify_to_ac2", **{**IMMEDIATE, "max_writes_per_run": 5, "max_creates_per_hour": 2, "max_creates_per_day": 3, **overrides})

    def restart(self) -> None:
        self.ledger.close()
        self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)

    def test_the_owner_defaults(self):
        config = live_config(**IMMEDIATE)
        self.assertEqual((config.max_creates_per_hour, config.max_creates_per_day), (6, 144))
        for n in range(1, 9):
            self.signup(n)
        result = self.run_sync("shopify_to_ac2", **IMMEDIATE, max_writes_per_run=5)
        self.assertEqual(result["counts"]["created_immediately"], 5)  # the per-run limit first
        result = self.run_sync("shopify_to_ac2", **IMMEDIATE, max_writes_per_run=5)
        self.assertEqual((result["counts"]["created_immediately"], result["counts"]["create_rate_capped"]), (1, 2))
        self.assertIn("create_rate_capped", result["alerts"])

    def test_over_the_hourly_cap_held_then_falls_back_to_six(self):
        for n in range(1, 5):
            self.signup(n)
        result = self.immediate()
        self.assertEqual((result["counts"]["created_immediately"], result["counts"]["create_rate_capped"]), (2, 2))
        self.assertEqual(result["alerts"], ["create_rate_capped"])  # once, with the run's first capped ref
        self.assertEqual([r["code"] for r in result["refs"]].count("create_rate_capped"), 2)
        self.assertEqual((self.pending(3), self.pending(4)), (("PENDING", "create_rate_capped"),) * 2)
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0], 2)  # no write for the held ones
        # The 06:00 rule creates them at the cutoff, caps or not.
        self.now = sgt(22, 6, 0).astimezone(timezone.utc)
        late = self.immediate(max_creates_per_hour=1, max_creates_per_day=1)
        self.assertEqual((late["counts"]["created_after_wait"], sorted(m for m, _ in self.ac2.creates)), (2, [sg(n) for n in range(1, 5)]))
        self.assertNotIn("create_rate_capped", late["counts"])

    def test_caps_survive_a_restart(self):
        for n in range(1, 4):
            self.signup(n)
        self.immediate()
        self.restart()  # a new process: the counts come from the ledger
        self.now = T0 + timedelta(minutes=30)
        result = self.immediate()
        self.assertEqual((result["counts"]["create_rate_capped"], len(self.ac2.creates)), (1, 2))
        self.assertEqual(result["alerts"], [])  # alerted 28 minutes ago, in the ledger
        self.restart()
        self.now = T0 + timedelta(minutes=63)  # the first writes left the hour
        result = self.immediate()
        self.assertEqual((result["counts"]["created_immediately"], len(self.ac2.creates)), (1, 3))
        self.signup(4)
        self.restart()
        self.now = T0 + timedelta(hours=3)  # hour free; the day cap (3) is reached
        result = self.immediate()
        self.assertEqual((result["counts"]["create_rate_capped"], len(self.ac2.creates), result["alerts"]), (1, 3, ["create_rate_capped"]))
        self.now = T0 + timedelta(hours=24, minutes=3)  # the day is rolling 24 hours
        self.signup(5, at=T0 + timedelta(hours=24))
        self.restart()
        self.assertEqual(self.immediate()["counts"]["created_immediately"], 1)

    def test_the_hourly_cap_is_a_rolling_sixty_minutes(self):
        # G2 #285 L1: a write 59 minutes old counts, one 61 minutes old does not.
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) "
                         "VALUES ('write-edge', 'shopify_to_ac2', 'E1', 'e1', 'DONE', ?, ?)", (dl.ts(self.now - timedelta(minutes=59)),) * 2)
        self.signup(1)
        result = self.immediate(max_creates_per_hour=1, max_creates_per_day=10)
        self.assertEqual((result["counts"].get("create_rate_capped"), self.ac2.creates), (1, []))
        self.now += timedelta(minutes=2)  # the write is now 61 minutes old
        result = self.immediate(max_creates_per_hour=1, max_creates_per_day=10)
        self.assertEqual((result["counts"].get("created_immediately"), len(self.ac2.creates)), (1, 1))

    def test_one_cap_alert_per_hour(self):
        for n in range(1, 5):
            self.signup(n)
        self.assertEqual(self.immediate()["alerts"], ["create_rate_capped"])
        self.now = T0 + timedelta(minutes=61)
        self.assertEqual(self.immediate(max_creates_per_hour=1, max_creates_per_day=2)["alerts"], [])  # 59 minutes since the alert
        self.now = T0 + timedelta(minutes=62)
        self.assertEqual(self.immediate(max_creates_per_hour=1, max_creates_per_day=2)["alerts"], ["create_rate_capped"])
        self.assertEqual(self.ledger.watermark("create_rate_capped_alerted_at"), dl.ts(T0 + timedelta(minutes=62)))

    def test_both_directions_count(self):
        with self.ledger.tx() as conn:
            for n in (1, 2):
                conn.execute("INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, created_at, updated_at) "
                             "VALUES (?, 'ac2_to_shopify', ?, ?, ?, 'DONE', ?, ?)", (f"write-{n}", gid(90 + n), f"T{n}", f"t{n}", dl.ts(self.now), dl.ts(self.now)))
        self.signup(6)
        result = self.immediate()
        self.assertEqual((result["counts"]["create_rate_capped"], self.ac2.creates), (1, []))

    def test_a_capped_sign_up_is_created_once_the_hour_frees(self):
        for n in range(1, 4):
            self.signup(n)
        self.immediate()
        self.now = T0 + timedelta(minutes=63)
        self.assertEqual(self.immediate()["counts"]["created_immediately"], 1)
        self.assertEqual(self.pending(3), ("DONE", "new_member_phone"))


class WallClockHoldTests(GoLiveTestCase):
    """G0 r2 section 6: woken runs would shorten run-count holds, so with the
    switch on they are wall-clock: today's 5 runs at 15 minutes (60 minutes
    from the first hold). With it off they stay run counts."""

    def setUp(self):
        super().setUp()
        self.now = T0 + timedelta(minutes=2)

    def late_metafield(self, n: int) -> None:
        self.shopify.add(replace(customer(n), created_at=T0, registration_at=None, registration_value=None))

    def test_off_the_sign_up_time_hold_counts_runs_as_today(self):
        self.late_metafield(70)
        for _ in range(sync.REGISTRATION_WAIT_MAX_CHECKS - 1):
            self.assertEqual(self.run_sync("shopify_to_ac2")["counts"]["shopify_registration_event_pending"], 1)
        result = self.run_sync("shopify_to_ac2")  # 5th run, same minute: the wait is spent
        self.assertEqual(result["counts"]["waiting_for_staff"], 1)
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM watermarks WHERE name LIKE 'hold_since:%'").fetchone()[0], 0)

    def test_on_the_sign_up_time_hold_is_sixty_minutes_whatever_the_run_count(self):
        self.assertEqual(sync.REGISTRATION_WAIT, timedelta(minutes=60))
        self.late_metafield(71)
        for minute in [2] * 8 + [30, 61]:
            self.now = T0 + timedelta(minutes=minute)
            self.assertEqual(self.run_sync("shopify_to_ac2", **IMMEDIATE)["counts"]["shopify_registration_event_pending"], 1, minute)
        self.assertEqual(self.ac2.creates, [])
        self.now = T0 + timedelta(minutes=62)  # 60 minutes after the first hold
        result = self.run_sync("shopify_to_ac2", **IMMEDIATE)
        self.assertEqual((result["counts"]["created_immediately"], [m for m, _ in self.ac2.creates]), (1, [sg(71)]))
        self.assertIsNone(self.ledger.watermark(f"hold_since:shopify:{gid(71)}"))

    def test_on_the_hold_clock_survives_a_restart(self):
        self.late_metafield(72)
        self.run_sync("shopify_to_ac2", **IMMEDIATE)
        self.ledger.close()
        self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)
        self.now = T0 + timedelta(minutes=61)
        self.assertEqual(self.run_sync("shopify_to_ac2", **IMMEDIATE)["counts"]["shopify_registration_event_pending"], 1)
        self.now = T0 + timedelta(minutes=62)
        self.assertEqual(self.run_sync("shopify_to_ac2", **IMMEDIATE)["counts"]["created_immediately"], 1)

    def setup_ac2_hold(self, n: int) -> None:
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.late_metafield(n)
        self.ac2.add(sync.Ac2Member(sg(n), "SOMEONE TYPED", None, created_at=T0 + timedelta(minutes=1)), log=True)

    def test_off_the_ac2_hold_counts_runs_as_today(self):
        self.setup_ac2_hold(73)
        for _ in range(sync.REGISTRATION_WAIT_MAX_CHECKS - 1):
            self.assertIn("ac2_member_held_for_sign_up", self.run_sync("ac2_to_shopify")["alerts"])
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.links(), {gid(73): sg(73)})  # Customer.createdAt stands in, within the window

    def test_on_the_ac2_hold_is_sixty_minutes_whatever_the_run_count(self):
        self.setup_ac2_hold(74)
        for minute in [2] * 8 + [61]:
            self.now = T0 + timedelta(minutes=minute)
            self.assertIn("ac2_member_held_for_sign_up", self.run_sync("ac2_to_shopify", **IMMEDIATE)["alerts"])
        self.assertEqual(self.links(), {})
        self.now = T0 + timedelta(minutes=62)
        self.run_sync("ac2_to_shopify", **IMMEDIATE)
        self.assertEqual((self.links(), self.shopify.created), ({gid(74): sg(74)}, []))

    def test_on_the_stuck_hold_is_sixty_minutes(self):
        # More sign-ups pending than one run reads (bound 3): the walk-in is
        # held, then stuck after 60 minutes, never created while stuck.
        self.run_sync("ac2_to_shopify")
        for n in range(75, 80):
            self.signup(n)
        self.run_sync("shopify_to_ac2", **IMMEDIATE, immediate_create_window_local="23:00-23:30")  # 5 waiting (outside the window)
        self.ac2.add(sync.Ac2Member(sg(30), "Walk In Person", None, created_at=T0 + timedelta(minutes=1)), log=True)
        settings = {**IMMEDIATE, "max_pending_rechecks_per_run": 3, "immediate_create_window_local": "23:00-23:30"}
        for minute in [3] * 8 + [62]:
            self.now = T0 + timedelta(minutes=minute)
            self.assertIn("ac2_member_held_for_sign_up", self.run_sync("ac2_to_shopify", **settings)["alerts"])
        self.now = T0 + timedelta(minutes=63)
        self.assertIn("ac2_member_hold_stuck", self.run_sync("ac2_to_shopify", **settings)["alerts"])
        self.assertEqual(self.shopify.created, [])

    def test_hold_clocks_of_items_no_longer_held_are_pruned(self):
        self.late_metafield(76)
        self.run_sync("shopify_to_ac2", **IMMEDIATE)
        self.assertIsNotNone(self.ledger.watermark(f"hold_since:shopify:{gid(76)}"))
        self.shopify.customers[gid(76)] = replace(self.shopify.customers[gid(76)], registration_at=T0)  # the metafield arrives
        self.run_sync("shopify_to_ac2", **IMMEDIATE)
        self.run_sync("shopify_to_ac2", **IMMEDIATE)
        self.assertIsNone(self.ledger.watermark(f"hold_since:shopify:{gid(76)}"))


class DigestImmediateTests(GoLiveTestCase):
    def test_digest_prints_latency_writes_per_hour_caps_and_probe_days(self):
        root = self.private_root()
        self.ledger.close()
        self.temp, self.ledger = root, sync.SyncLedger(root, clock=lambda: self.now)
        self.ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, "initial_link_completed_at", dl.ts(CUTOVER))
        for n, minutes in ((1, 1), (2, 3), (3, 9)):
            self.signup(n)
            self.now = T0 + timedelta(minutes=minutes)
            self.run_sync("shopify_to_ac2", **IMMEDIATE, max_creates_per_hour=2, max_creates_per_day=2)
        config = config_value(**LIVE_KEYS, state_root=str(root))
        with mock.patch.object(dl, "utc_now", return_value=self.now):
            code, out = self.cli("digest", "--hours", "24", config=config)
        self.assertEqual(code, 0)
        self.assertEqual(out["create_latency_seconds"], {"count": 2, "p50": 60, "p95": 180, "max": 180})
        self.assertEqual((out["creates"]["created_immediately"], out["creates"]["writes_per_hour_max"], out["creates"]["writes_per_hour"]),
                         (2, 2, {"2026-10-21T10": 2}))
        self.assertEqual(out["caps"], {"create_rate_capped": 1, "create_rate_capped_alerts": 1})
        self.assertIsNone(out["probe"])
        probe = _probe_module()
        status = probe._default_status()
        status["days"] = {"2026-10-20": {"checks": 5, "wakes": 9, "would_wakes": 0, "reasons": {}},
                          "2026-10-21": {"checks": 7, "wakes": 2, "would_wakes": 1, "reasons": {"new_sign_up": 2}}}
        status["last_check_at"], status["last_decision"], status["last_reason"] = dl.ts(self.now), "no_work", "no_new_sign_up"
        probe.save_status(root, status)
        with mock.patch.object(dl, "utc_now", return_value=self.now):
            _, out = self.cli("digest", "--hours", "6", config=config)
        self.assertEqual(out["probe"]["days"], {"2026-10-21": {"checks": 7, "wakes": 2, "would_wakes": 1}})
        (root / probe.PROBE_STATUS_FILE).write_text("{not json", encoding="utf-8")
        with mock.patch.object(dl, "utc_now", return_value=self.now):
            _, out = self.cli("digest", "--hours", "6", config=config)
        self.assertEqual(out["probe"], {"status": "unreadable"})
        self.assert_no_pii(out)

    def test_nearest_rank_percentiles(self):
        self.assertEqual([sync._nearest_rank(list(range(1, 101)), p) for p in (50, 95, 100)], [50, 95, 100])
        self.assertEqual((sync._nearest_rank([7], 95), sync._nearest_rank([], 50)), (7, None))


# -- P2: the sign-up probe -----------------------------------------------------------

SESSION_READ = {"shop": {"id": STORE, "myshopifyDomain": DOMAIN}, "currentAppInstallation": {"accessScopes": [{"handle": "read_customers"}]}}


def probe_node(n: int, updated: datetime, tags=("member-mg",)) -> dict:
    return {"id": gid(n), "tags": list(tags), "updatedAt": dl.ts(updated)}


class ProbeTestCase(GoLiveTestCase):
    """The probe against a real (temporary) live-book ledger that a SyncLedger
    keeps open, so it holds the run's lock the whole time: the probe must
    work without it."""

    def setUp(self):
        super().setUp()
        self.probe = _probe_module()
        self.now = T0 + timedelta(minutes=2)
        self.nodes: list[dict] = []
        self.sent: list[dict] = []
        self.starts = 0
        self.start_ok = True

    def transport(self, url, body, headers, timeout):
        request = json.loads(body)
        self.sent.append(request)
        if request["query"] == direct.SESSION_QUERY:
            return _graphql(SESSION_READ)
        return _graphql({"customers": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": self.nodes}})

    def starter(self) -> bool:
        self.starts += 1
        return self.start_ok

    def tick(self, **overrides) -> dict:
        config = live_config(**overrides)
        return self.probe.run_probe(config, self.temp, environ=PROBE_TOKEN_ENV, transport=self.transport, clock=lambda: self.now, starter=self.starter)

    def wake_settings(self, **overrides) -> dict:
        return {"probe_wake_enabled": True, "immediate_create_enabled": True, "ac2_create_enabled": True, **overrides}

    def add_run(self, started: datetime, finished: datetime | None) -> None:
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, started_at, finished_at) VALUES (?, ?, ?)", (f"run-{started.timestamp()}", dl.ts(started), dl.ts(finished) if finished else None))

    def status(self) -> dict:
        return json.loads((self.temp / self.probe.PROBE_STATUS_FILE).read_text(encoding="utf-8"))


class ProbeDecisionTests(ProbeTestCase):
    def test_no_work_when_every_sign_up_is_known(self):
        self.signup(1)
        self.run_sync("shopify_to_ac2")  # waiting_for_staff: a pending row
        self.nodes = [probe_node(1, T0), probe_node(2, T0, tags=("other",))]
        result = self.tick(**self.wake_settings())
        self.assertEqual((result["decision"], result["reason"], self.starts), ("no_work", "no_new_sign_up", 0))
        self.assertEqual(result["counts"], {"sign_ups_seen": 2, "new_sign_ups": 0, "known_sign_ups": 1, "search_complete": 1})

    def test_observe_mode_records_would_wake_once_per_piece_of_work(self):
        self.nodes = [probe_node(3, T0)]
        result = self.tick()
        self.assertEqual((result["decision"], result["reason"], self.starts, result["mode"]), ("would_wake", "observe_mode", 0, "observe"))
        self.now += timedelta(seconds=90)
        self.assertEqual(self.tick()["reason"], "work_already_woken")
        self.nodes.append(probe_node(4, T0 + timedelta(minutes=1)))
        self.assertEqual(self.tick()["decision"], "would_wake")
        self.assertEqual(self.status()["days"]["2026-10-21"]["would_wakes"], 2)

    def test_wake_starts_the_main_task_once_per_piece_of_work(self):
        self.nodes = [probe_node(5, T0)]
        result = self.tick(**self.wake_settings())
        self.assertEqual((result["decision"], result["reason"], self.starts, result["wakes_today"]), ("wake", "new_sign_up", 1, 1))
        self.now += timedelta(seconds=90)
        self.assertEqual((self.tick(**self.wake_settings())["reason"], self.starts), ("work_already_woken", 1))

    def test_debounce_sixty_seconds_after_the_last_start_or_wake(self):
        self.add_run(self.now - timedelta(seconds=59), self.now - timedelta(seconds=50))
        self.nodes = [probe_node(6, T0)]
        self.assertEqual(self.tick(**self.wake_settings())["reason"], "debounce_recent_start")
        self.now += timedelta(seconds=1)  # 60 s after the run start
        self.assertEqual(self.tick(**self.wake_settings())["decision"], "wake")
        self.nodes.append(probe_node(7, T0 + timedelta(minutes=1)))
        self.now += timedelta(seconds=59)
        self.assertEqual((self.tick(**self.wake_settings())["reason"], self.starts), ("debounce_recent_start", 1))
        self.now += timedelta(seconds=1)
        self.assertEqual((self.tick(**self.wake_settings())["decision"], self.starts), ("wake", 2))

    def test_no_wake_while_a_run_is_unfinished_or_just_hard_stopped(self):
        self.nodes = [probe_node(8, T0)]
        started = self.now - timedelta(minutes=9, seconds=59)
        self.add_run(started, None)
        self.assertEqual(self.tick(**self.wake_settings())["reason"], "run_unfinished")
        self.now = started + timedelta(minutes=10)  # Task Scheduler stops it at PT10M
        self.assertEqual(self.tick(**self.wake_settings())["reason"], "run_hard_stopped_recently")
        self.now = started + timedelta(minutes=11, seconds=59)
        self.assertEqual(self.tick(**self.wake_settings())["reason"], "run_hard_stopped_recently")
        self.now = started + timedelta(minutes=12)  # 120 s after the hard stop
        self.assertEqual((self.tick(**self.wake_settings())["decision"], self.starts), ("wake", 1))

    def test_daily_wake_cap_per_singapore_day(self):
        settings = self.wake_settings(probe_max_wakes_per_day=1)
        self.nodes = [probe_node(9, T0)]
        self.assertEqual(self.tick(**settings)["decision"], "wake")
        self.nodes.append(probe_node(10, T0 + timedelta(minutes=1)))
        self.now += timedelta(minutes=2)
        self.assertEqual((self.tick(**settings)["reason"], self.starts), ("wake_cap_reached", 1))
        self.now = sgt(22, 0, 0).astimezone(timezone.utc)  # a new Singapore day
        self.assertEqual((self.tick(**settings)["decision"], self.starts), ("wake", 2))
        self.assertEqual({day: entry["wakes"] for day, entry in self.status()["days"].items()}, {"2026-10-21": 1, "2026-10-22": 1})

    def test_wake_needs_the_immediate_path_its_window_and_room_under_the_caps(self):
        self.nodes = [probe_node(11, T0)]
        self.assertEqual(self.tick(**self.wake_settings(immediate_create_enabled=False))["reason"], "immediate_create_off")
        self.nodes = [probe_node(12, T0 + timedelta(minutes=1))]
        self.now += timedelta(minutes=2)
        self.assertEqual(self.tick(**self.wake_settings(ac2_create_enabled=False))["reason"], "immediate_create_off")
        self.nodes = [probe_node(13, T0 + timedelta(minutes=2))]
        self.now += timedelta(minutes=2)
        self.assertEqual(self.tick(**self.wake_settings(immediate_create_window_local="22:00-23:00"))["reason"], "outside_create_window")
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) VALUES ('write-x', 'shopify_to_ac2', 'X1', 'x1', 'DONE', ?, ?)",
                         (dl.ts(self.now), dl.ts(self.now)))
        self.assertEqual(self.tick(**self.wake_settings(max_creates_per_hour=1, max_creates_per_day=1))["reason"], "create_rate_capped")
        self.assertEqual(self.starts, 0)

    def test_writes_last_hour_is_a_rolling_sixty_minutes(self):
        # G2 #285 L1: a write 59 minutes old counts, one 61 minutes old does not.
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) "
                         "VALUES ('write-edge', 'shopify_to_ac2', 'E1', 'e1', 'DONE', ?, ?)", (dl.ts(self.now - timedelta(minutes=59)),) * 2)
        conn = self.probe._open_read_only(self.temp, live_config())
        try:
            facts = self.probe.ledger_facts(conn, live_config(), [], self.now, root=self.temp)
            self.assertEqual((facts.writes_last_hour, facts.writes_last_day), (1, 1))
            facts = self.probe.ledger_facts(conn, live_config(), [], self.now + timedelta(minutes=2), root=self.temp)
            self.assertEqual((facts.writes_last_hour, facts.writes_last_day), (0, 1))
        finally:
            conn.close()
        settings = self.wake_settings(max_creates_per_hour=1, max_creates_per_day=10)
        self.nodes = [probe_node(19, T0)]
        self.assertEqual((self.tick(**settings)["reason"], self.starts), ("create_rate_capped", 0))
        self.now += timedelta(minutes=2)  # the write is now 61 minutes old
        self.assertEqual((self.tick(**settings)["decision"], self.starts), ("wake", 1))

    def test_newest_sign_ups_come_first_past_two_pages(self):
        # G2 #285 L3: 150 sign-ups match (3 pages). A store that honours the
        # query's order serves them newest first only for reverse: true, so
        # the newest is seen on page 1; at most 2 pages of 50 are read.
        signups = [probe_node(n, T0 + timedelta(minutes=n)) for n in range(1, 151)]

        def store(url, body, headers, timeout):
            request = json.loads(body)
            self.sent.append(request)
            if request["query"] == direct.SESSION_QUERY:
                return _graphql(SESSION_READ)
            newest_first = re.search(r"customers\([^)]*\breverse: true\b", request["query"]) is not None
            ordered = sorted(signups, key=lambda node: node["updatedAt"], reverse=newest_first)
            page = {None: 0, "cursor-1": 1, "cursor-2": 2}[request["variables"]["after"]]
            first = request["variables"]["first"]
            nodes = ordered[page * first:(page + 1) * first]
            return _graphql({"customers": {"pageInfo": {"hasNextPage": (page + 1) * first < len(ordered), "endCursor": f"cursor-{page + 1}"}, "nodes": nodes}})

        result = self.probe.run_probe(live_config(), self.temp, environ=PROBE_TOKEN_ENV, transport=store, clock=lambda: self.now, starter=self.starter)
        self.assertEqual((result["decision"], result["counts"]["sign_ups_seen"], result["counts"]["search_complete"]), ("would_wake", 100, 0))
        self.assertEqual(self.status()["work_marker"], dl.ts(T0 + timedelta(minutes=150)))  # the newest sign-up
        self.assertEqual(len(self.sent), 3)  # the session check and 2 pages of 50, no more

    def test_nothing_before_the_initial_link_completes(self):
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM watermarks WHERE name = 'initial_link_completed_at'")
        self.nodes = [probe_node(14, T0)]
        self.assertEqual(self.tick(**self.wake_settings())["reason"], "initial_link_not_complete")

    def test_a_failed_task_start_is_recorded_and_exits_three(self):
        self.start_ok = False
        self.nodes = [probe_node(15, T0)]
        result = self.tick(**self.wake_settings())
        self.assertEqual((result["decision"], result["reason"], result["wakes_today"]), ("wake_failed", "task_start_failed", 0))
        self.assertIsNone(self.status()["work_marker"])  # tried again on the next tick
        with mock.patch.object(self.probe, "run_probe", return_value=result):
            code, out = self.cli("probe", config=config_value(**LIVE_KEYS, **self.wake_settings(), state_root=str(self.private_root())))
        self.assertEqual((code, out["decision"]), (3, "wake_failed"))

    def test_the_search_starts_at_the_sync_watermark(self):
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, "shopify_updated_at", "2026-10-21T01:45:00Z")
        self.tick()
        self.assertEqual([r["query"] for r in self.sent], [direct.SESSION_QUERY, self.probe.PROBE_QUERY])
        self.assertEqual(self.sent[1]["variables"], {"first": 50, "after": None, "search": "tag:'member-mg' AND updated_at:>='2026-10-21T01:45:00Z'"})


class ProbeStatusTests(ProbeTestCase):
    def test_status_file_holds_counts_times_and_codes_only(self):
        self.signup(16)
        self.nodes = [probe_node(16, T0), probe_node(17, T0)]
        self.tick(**self.wake_settings())
        status = self.status()
        self.assertEqual(set(status), {"schema", "mode", "last_check_at", "last_decision", "last_reason", "last_wake_at", "last_would_wake_at", "work_marker", "last_counts", "days"})
        text = json.dumps(status)
        self.assertNotIn("Customer/", text)
        self.assertNotIn(str(700000 + 16), text)
        self.assert_no_pii(status)
        self.assertTrue(self.probe._valid_status(status))

    def test_an_unreadable_status_file_fails_closed_for_the_day(self):
        (self.temp / self.probe.PROBE_STATUS_FILE).write_text("[]", encoding="utf-8")
        self.nodes = [probe_node(18, T0)]
        result = self.tick(**self.wake_settings())
        self.assertEqual((result["reason"], self.starts), ("wake_cap_reached", 0))
        self.assertEqual(self.status()["days"]["2026-10-21"]["reasons"]["probe_status_reset"], 1)
        self.now = sgt(22, 0, 1).astimezone(timezone.utc)
        self.assertEqual(self.tick(**self.wake_settings())["decision"], "wake")

    def test_a_refusal_is_recorded_then_raised(self):
        def broken(url, body, headers, timeout):
            return direct.HttpResponse(401, {}, b"")

        with self.assertRaises(dl.DirectLocalError) as caught:
            self.probe.run_probe(live_config(), self.temp, environ=PROBE_TOKEN_ENV, transport=broken, clock=lambda: self.now, starter=self.starter)
        status = self.status()
        self.assertEqual((status["last_decision"], status["last_reason"]), ("refused", caught.exception.code))
        self.assertEqual(self.starts, 0)

    def test_a_corrupt_ledger_is_refused_as_digest_refuses_it(self):
        # G2 #285 L2: exit 2, the status file records the reason, no wake.
        root = self.private_root()
        (root / sync.LEDGER_FILE).write_bytes(b"not a sqlite database, synthetic " * 64)
        config = config_value(**LIVE_KEYS, **self.wake_settings(), state_root=str(root))
        probe = _probe_module()
        with mock.patch.object(probe, "start_main_task", side_effect=AssertionError("no wake")), mock.patch.object(dl, "utc_now", return_value=self.now):
            code, out = self.cli("probe", config=config)
            digest_code, digest_out = self.cli("digest", "--hours", "24", config=config)
        self.assertEqual((digest_code, digest_out), (2, {"status": "refused", "code": "sync_ledger_unreadable"}))
        self.assertEqual((code, out), (digest_code, digest_out))
        status = json.loads((root / probe.PROBE_STATUS_FILE).read_text(encoding="utf-8"))
        self.assertEqual((status["last_decision"], status["last_reason"], status["last_wake_at"]), ("refused", "sync_ledger_unreadable", None))

    def test_old_days_are_dropped(self):
        for day in range(1, 20):
            self.now = datetime(2026, 10, day, 4, 0, tzinfo=timezone.utc)
            self.tick()
        self.assertEqual(len(self.status()["days"]), self.probe.STATUS_DAYS_KEPT)


class ProbeSafetyTests(ProbeTestCase):
    """Pass bar (G0 r2 P2): the probe never starts the bridge, never loads
    AutoCount, has no write path, takes no ledger lock and reads no name,
    email or phone field."""

    SOURCE = ROOT / "directlocal" / "xb_member_sync_probe.py"

    def code_only(self) -> str:
        """The probe's source with every comment and docstring blanked out
        (everything else, string constants included, kept as written)."""

        import ast
        import io as _io
        import tokenize

        source = self.SOURCE.read_text(encoding="utf-8")
        docstrings = {(node.body[0].value.lineno, node.body[0].value.col_offset) for node in ast.walk(ast.parse(source))
                      if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and node.body and isinstance(node.body[0], ast.Expr)
                      and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str)}
        lines = [list(line) for line in source.splitlines(keepends=True)]
        for token in tokenize.generate_tokens(_io.StringIO(source).readline):
            if token.type == tokenize.COMMENT or (token.type == tokenize.STRING and token.start in docstrings):
                (row, col), (end_row, end_col) = token.start, token.end
                for r in range(row, end_row + 1):
                    first = col if r == row else 0
                    last = end_col if r == end_row else len(lines[r - 1])
                    for c in range(first, last):
                        if lines[r - 1][c] not in "\r\n":
                            lines[r - 1][c] = " "
        return "".join("".join(line) for line in lines)

    def test_static_no_bridge_no_autocount_no_write_no_lock(self):
        code = self.code_only()
        forbidden = ("BridgeClient", "default_bridge_command", "write_once", "create_member", "next_member_no", "powershell", ".ps1", "AutoCount",
                     "sqlcmd", "SyncLedger", "SyncEngine", "_OwnerLock", "member_sync.lock", ".tx(", "BEGIN", "INSERT", "UPDATE ", "DELETE",
                     "customerCreate", "CUSTOMER_CREATE_MUTATION", "create_customer", "mutation", "build_real_engine", "load_ac2_credential", "Popen")
        self.assertEqual([word for word in forbidden if word in code], [])
        self.assertEqual(code.count("sqlite3.connect("), 1)
        self.assertIn('"?mode=ro"', code)
        self.assertIn('"PRAGMA query_only=ON"', code)
        self.assertEqual(code.count("subprocess.run("), 1)
        self.assertEqual(self.probe.MAIN_TASK, "\\XB\\XB-MemberSync")

    def test_static_reads_no_contact_field(self):
        import re as _re

        # (The ledger's own watermarks.name column is the only "name" in the code.)
        self.assertEqual(_re.findall(r"(?i)phone|e-?mail|first_?name|last_?name|display_?name|address|metafield|birthday", self.code_only()), [])
        selection = _re.search(r"nodes \{ ([^}]*) \}", self.probe.PROBE_QUERY).group(1).split()
        self.assertEqual(selection, ["id", "tags", "updatedAt"])
        # G2 #285 L3: newest first, the same 2 pages of 50 at most.
        self.assertIn("customers(first: $first, after: $after, sortKey: UPDATED_AT, reverse: true, query: $search)", self.probe.PROBE_QUERY)
        self.assertEqual((self.probe.PROBE_PAGE_SIZE, self.probe.PROBE_MAX_PAGES), (50, 2))
        self.assertEqual(self.probe.PROBE_NODE_KEYS, frozenset(selection))

    def test_static_imports(self):
        import ast

        tree = ast.parse(self.SOURCE.read_text(encoding="utf-8"))
        imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertEqual(imported, {"__future__", "json", "os", "sqlite3", "subprocess", "time", "dataclasses", "datetime", "pathlib", "typing",
                                    "xb_directlocal", "xb_member_sync", "xb_shopify_direct", "xb_shopify_poller"})

    def test_client_allows_only_the_session_check_and_the_probe_query(self):
        client = self.probe.ProbeShopifyClient(create_enabled=True, shop_domain=DOMAIN, api_version="2026-07",
                                               token_provider=direct.StaticTokenProvider("shpat_synthetic_token_value_0001"), transport=lambda *a: None)
        self.assertEqual(self.probe.PROBE_QUERIES, frozenset({direct.SESSION_QUERY, self.probe.PROBE_QUERY}))
        for query in (sync.CUSTOMER_CREATE_MUTATION, sync.REGISTRATIONS_QUERY, sync.CUSTOMER_QUERY, sync.PHONE_LOOKUP_QUERY):
            with self.subTest(query=query[:40]), self.assertRaises(direct.ShopifyDirectError) as caught:
                client.execute(query, {})
            self.assertEqual(caught.exception.code, "shopify_query_not_pinned")
        self.assertFalse(hasattr(client, "create_customer") or hasattr(client, "registrations") or hasattr(client, "find_by_phone"))

    def test_a_contact_field_in_the_answer_is_refused(self):
        self.nodes = [{**probe_node(19, T0), "displayName": "Alpha Tester"}]
        with self.assertRaises(dl.DirectLocalError) as caught:
            self.tick()
        self.assertEqual(caught.exception.code, "shopify_response_shape_invalid")

    def test_runtime_no_lock_no_ledger_write_no_bridge_no_process(self):
        # The SyncLedger of this test holds the run's lock the whole time.
        self.signup(20)
        self.run_sync("shopify_to_ac2")
        self.now += timedelta(minutes=2)  # past the 60 s debounce of that run
        self.ledger.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        ledger_file = self.temp / sync.LEDGER_FILE
        before = hashlib.sha256(ledger_file.read_bytes()).hexdigest()
        self.nodes = [probe_node(20, T0), probe_node(21, T0)]

        def refuse(*args, **kwargs):
            raise AssertionError("the probe must not reach this")

        with mock.patch.object(dl, "BridgeClient", side_effect=refuse), mock.patch.object(dl, "_OwnerLock", side_effect=refuse), \
                mock.patch.object(sync, "SyncLedger", side_effect=refuse), mock.patch.object(sync, "SyncEngine", side_effect=refuse), \
                mock.patch("subprocess.Popen", side_effect=refuse), mock.patch("subprocess.run", side_effect=refuse):
            result = self.tick(**self.wake_settings())
        self.assertEqual((result["decision"], self.starts), ("wake", 1))
        self.assertEqual(hashlib.sha256(ledger_file.read_bytes()).hexdigest(), before)
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 1)

    def test_the_task_start_command_is_pinned(self):
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "System32" / "schtasks.exe"
            exe.parent.mkdir()
            exe.write_bytes(b"")
            self.assertEqual(self.probe.task_start_command({"SystemRoot": folder}), [str(exe), "/Run", "/TN", "\\XB\\XB-MemberSync"])
            calls = []
            with mock.patch("subprocess.run", side_effect=lambda argv, **kw: calls.append((argv, kw)) or mock.Mock(returncode=0)):
                self.assertTrue(self.probe.start_main_task({"SystemRoot": folder}))
            self.assertEqual(calls[0][0], [str(exe), "/Run", "/TN", "\\XB\\XB-MemberSync"])
            self.assertEqual((calls[0][1]["capture_output"], calls[0][1]["check"]), (True, False))
        for environ in ({}, {"SystemRoot": ""}, {"SystemRoot": "relative"}):
            with self.subTest(environ=environ), self.assertRaises(dl.DirectLocalError) as caught:
                self.probe.task_start_command(environ)
            self.assertEqual(caught.exception.code, "probe_task_starter_missing")



# -- #155 slice BF1: older sign-ups into AutoCount (backfill) and coverage ----------

import sqlite3  # noqa: E402

BF_OLD = CUTOVER - timedelta(days=30)  # a sign-up from before the cutover
BF_KEYS = {"backfill_registrations_enabled": True, "ac2_create_member_type": "GUEST"}
GUEST = "GUEST"


class BackfillShopify(FakeShopify):
    """The backfill and coverage read customers by one exact tag."""

    def __init__(self):
        super().__init__()
        self.incomplete: set[str] = set()
        self.loose = False  # a search that also returns customers without the tag

    def registrations(self, search, max_pages, birthday):
        match = re.fullmatch(r"tag:'([a-z-]+)'", search)
        if match is None:
            return super().registrations(search, max_pages, birthday)  # the live run's searches
        self.searches.append(search)
        tag = match.group(1)
        return [c for c in self.customers.values() if self.loose or tag in c.tags], tag not in self.incomplete


def old_sign_up(n: int, *, first="Alpha", last="Tester", phone="sg", tags=("member-mg",), birthday=None, made=None) -> sync.ShopifyCustomer:
    """A sign-up from before the cutover: no ``membership.start_date`` (made
    at the cutover), so the sign-up time is Customer.createdAt."""

    item = customer(n, first=first, last=last, phone=phone, tags=tags, birthday=birthday)
    made = BF_OLD if made is None else made
    return replace(item, created_at=made, updated_at=made, registration_at=None, registration_value=None)


def make_member_core_ledger(root: Path, *, claims=(), book=TEST_BOOK, tool="xb268_member_benefits", store=STORE, voided=()) -> None:
    """A member core ledger made by the member core's own ledger class (its
    live schema and version: v2 on main), with meta and claims written
    directly. ``voided``: (customer GID, MemberNo) pairs linked and then
    unlinked by staff (claim_unlinks), written before the active ``claims``."""

    import xb_member_benefits as mb

    if tool == "xb268_member_benefits":
        ledger = mb.BenefitsLedger(root, clock=lambda: T0)
        conn, close = ledger.conn, ledger.close
    else:  # a ledger of another tool: the live schema without its tool check
        conn = sqlite3.connect(root / mb.LEDGER_FILE, isolation_level=None)
        conn.executescript(mb.LEDGER_SCHEMA.replace("CHECK (tool = 'xb268_member_benefits')", ""))
        conn.execute(f"PRAGMA user_version={mb.SCHEMA_VERSION}")
        close = conn.close
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO meta(id, tool, ledger_id, autocount_book, store_gid, shop_domain, ref_key, created_at, rule_fingerprint) "
                     "VALUES (1, ?, 'b-1', ?, ?, ?, ?, ?, ?)", (tool, book, store, DOMAIN, "6b" * 32, dl.ts(T0), "sha256:" + "0" * 64))
        for customer_gid, member_no in voided:
            cursor = conn.execute("INSERT INTO claim_links(customer_gid, member_no, member_no_key, source, code, created_at) "
                                  "VALUES (?, ?, ?, 'order', 'claim_test', ?)", (customer_gid, member_no, sync.member_no_key(member_no), dl.ts(T0)))
            conn.execute("INSERT INTO claim_unlinks(link_id, reason, run_id, created_at) VALUES (?, 'wrong_person', 'run-unlink', ?)",
                         (cursor.lastrowid, dl.ts(T0)))
        for customer_gid, member_no in claims:
            conn.execute("INSERT INTO claim_links(customer_gid, member_no, member_no_key, source, code, created_at) VALUES (?, ?, ?, 'order', 'claim_test', ?)",
                         (customer_gid, member_no, sync.member_no_key(member_no), dl.ts(T0)))
        conn.execute("COMMIT")
    finally:
        close()


class BackfillTestCase(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.shopify = BackfillShopify()

    def member(self, member_no: str, name: str = "Alpha Tester", mobile: str | None = None) -> sync.Ac2Member:
        item = sync.Ac2Member(member_no, name, mobile, created_at=T0 - timedelta(days=900))
        self.ac2.add(item)
        return item

    def backfill(self, *, apply: bool = False, max_creates: int = 5, claims=None, **overrides) -> dict:
        settings = {**BF_KEYS, **overrides}
        return self.engine(**settings).backfill_registrations(apply=apply, max_creates=max_creates, claims=claims)

    def link_rows(self) -> dict:
        return {row[0]: (row[1], row[2], row[3]) for row in self.ledger.conn.execute("SELECT customer_gid, member_no, origin, code FROM links")}

    def dump(self) -> dict:
        tables = [row[0] for row in self.ledger.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        return {name: sorted(tuple(row) for row in self.ledger.conn.execute(f"SELECT * FROM {name}")) for name in tables}

    def assert_private(self, value) -> None:
        self.assert_no_pii(value)
        text = json.dumps(value)
        self.assertNotIn("gid://shopify/Customer", text)
        # No customer ID (not inside a keyed ref's hex, so no chance match).
        self.assertIsNone(re.search(r"(?<![0-9a-f])7000[0-9]{2}(?![0-9a-f])", text))
        for n in range(1, 100):
            self.assertNotIn(sg(n), text)


class BackfillRuleTests(BackfillTestCase):
    """Every row of the G0 tables 2.1 and 2.2, and Controller decisions 1-3."""

    def decide(self, item, members):
        return sync.decide_backfill(item, sync.phone_member_no(item.phone)[0], members)

    def test_mg_sign_up_with_no_member_is_created_as_guest_with_the_phone_member_no(self):
        self.shopify.add(old_sign_up(1, birthday="7"))
        result = self.backfill(apply=True)
        self.assertEqual(len(self.ac2.creates), 1)
        member_no, payload = self.ac2.creates[0]
        self.assertEqual(member_no, sg(1))
        self.assertEqual(payload["member_type"], GUEST)
        self.assertEqual(payload["profile"], "sync_p1")
        self.assertNotIn("expiry_date", payload)  # no expiry: the write-once child sets none for sync_p1
        self.assertEqual(payload["register_date"], BF_OLD.astimezone(SGT).strftime("%Y-%m-%d"))  # the sign-up date
        self.assertEqual(payload["dob"], "2000-07-01")  # the configured birthday field, as the live sync
        self.assertEqual(self.link_rows(), {gid(1): (sg(1), "created_in_ac2", "backfill_new_member_phone")})
        self.assertEqual(result["counts"]["backfill_ac2_member_created"], 1)
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM writes").fetchall()[0][:], ("DONE", "created"))

    def test_register_date_prefers_the_start_date_value(self):
        today = lambda: "2000-01-01"  # noqa: E731
        item = replace(customer(1), registration_value="2026-10-19")  # signed up on the 21st, the form's date is the 19th
        self.assertEqual(sync.sync_p1_payload(item, "Alpha Tester", sg(1), GUEST, None, today)["register_date"], "2026-10-19")
        for bad in ("19/10/2026", "2026-10-19T00:00:00", None, 20261019):
            self.assertEqual(sync.sync_p1_payload(replace(item, registration_value=bad), "A B", None, GUEST, None, today)["register_date"], "2026-10-21")
        self.assertEqual(sync.sync_p1_payload(replace(item, registration_value=None, registration_at=None, created_at=None), "A B", None, GUEST, 3, today),
                         {"profile": "sync_p1", "member_type": GUEST, "name": "A B", "mobile_phone": None, "email_address": None,
                          "register_date": "2000-01-01", "dob": "2000-03-01"})

    def test_foreign_number_is_created_with_the_full_number(self):
        self.shopify.add(old_sign_up(2, phone=plus(FOREIGN_DIGITS)))
        self.backfill(apply=True)
        self.assertEqual([m for m, _ in self.ac2.creates], [FOREIGN_DIGITS])

    def test_exact_member_no_links_with_no_time_window_and_no_name_rule(self):
        self.shopify.add(old_sign_up(3))
        self.member(sg(3), "SOMEONE ELSE")  # made 900 days before: far outside any window
        result = self.backfill(apply=True)
        self.assertEqual(self.link_rows(), {gid(3): (sg(3), "matched", "backfill_member_no")})
        self.assertEqual((self.ac2.creates, result["counts"]["backfill_linked"]), ([], 1))

    def test_the_eight_digit_member_no_is_the_same_number(self):
        self.shopify.add(old_sign_up(4))
        self.member(local(4))
        self.backfill(apply=True)
        self.assertEqual(self.link_rows(), {gid(4): (local(4), "matched", "backfill_member_no")})

    def test_phone_in_mobile_phone_with_the_same_name_links_not_creates(self):
        self.shopify.add(old_sign_up(5))
        self.member("TILL5", "ALPHA TESTER", mobile=plus(sg(5)))
        self.backfill(apply=True)
        self.assertEqual(self.link_rows(), {gid(5): ("TILL5", "matched", "backfill_phone_and_name")})
        self.assertEqual(self.ac2.creates, [])

    def test_phone_inside_a_longer_member_no_with_the_same_name_links(self):
        self.shopify.add(old_sign_up(6))
        self.member(sg(6) + "AT", "Alpha Tester")
        self.backfill(apply=True)
        self.assertEqual(self.link_rows(), {gid(6): (sg(6) + "AT", "matched", "backfill_phone_and_name")})

    def test_shared_phone_under_another_name_is_held_for_a_person(self):
        self.shopify.add(old_sign_up(7))
        self.member("TILL7", "BRAVO OTHER", mobile=local(7))
        result = self.backfill(apply=True)
        self.assertEqual((self.link_rows(), self.ac2.creates), ({}, []))
        self.assertEqual(result["counts"]["backfill_shared_phone"], 1)
        self.assertEqual([r["code"] for r in result["refs"]], ["backfill_shared_phone"])

    def test_two_same_name_records_on_the_phone_are_held(self):
        item = old_sign_up(8)
        members = [sync.Ac2Member("TILL8A", "Alpha Tester", local(8)), sync.Ac2Member("TILL8B", "Alpha Tester", local(8))]
        self.assertEqual(self.decide(item, members), sync.Decision("HOLD", "backfill_phone_on_multiple_records"))

    def test_rows_that_do_not_hold_the_phone_are_never_used(self):
        # The lookup is only a candidate list: a row that holds neither the
        # phone nor its 8 digits never links, holds or blocks a create.
        item = old_sign_up(26)
        stranger = sync.Ac2Member("TILL26", "Alpha Tester", plus(sg(27)))
        self.assertEqual(self.decide(item, [stranger]), sync.Decision("CREATE", "backfill_new_member_phone", sg(26)))
        other_name = sync.Ac2Member(sg(27), "BRAVO OTHER", None)
        self.assertEqual(self.decide(item, [other_name]).action, "CREATE")

    def test_both_forms_of_the_number_are_held_never_linked_or_created(self):
        self.shopify.add(old_sign_up(9))
        self.member(sg(9))
        self.member(local(9))
        result = self.backfill(apply=True)
        self.assertEqual((self.link_rows(), self.ac2.creates), ({}, []))
        self.assertEqual(result["counts"]["backfill_memberno_conflict"], 1)
        self.assertEqual(result["refs"][0]["member_no_masked"][-3:], sg(9)[-3:])

    def test_legacy_customer_with_a_member_links_and_without_one_is_never_created(self):
        self.shopify.add(old_sign_up(10, tags=("member-mg", "member-legacy")))
        self.member(sg(10))
        self.shopify.add(old_sign_up(11, tags=("member-mg", "member-legacy")))
        result = self.backfill(apply=True)
        self.assertEqual(self.link_rows(), {gid(10): (sg(10), "matched", "backfill_member_no")})
        self.assertEqual((self.ac2.creates, result["counts"]["backfill_legacy_needs_person"]), ([], 1))

    def test_legacy_only_customers_are_not_read_by_the_backfill(self):
        self.shopify.add(old_sign_up(12, tags=("member-legacy",)))
        result = self.backfill(apply=True)
        self.assertEqual((self.ac2.lookups, self.ac2.creates, result["population"]["tagged"]), (0, [], 0))

    def test_a_loose_search_result_without_the_sign_up_tag_is_never_decided(self):
        self.shopify.loose = True  # the search is only a candidate list
        self.shopify.add(old_sign_up(27, tags=("member-legacy",)))
        self.shopify.add(old_sign_up(28, tags=()))
        result = self.backfill(apply=True)
        self.assertEqual((self.ac2.lookups, self.ac2.creates, result["population"]["tagged"]), (0, [], 0))

    def test_no_phone_malformed_phone_and_no_name_are_held_before_any_lookup(self):
        self.shopify.add(old_sign_up(13, phone=None))
        self.shopify.add(old_sign_up(14, phone="12345"))
        self.shopify.add(old_sign_up(15, first="  ", last="-"))
        result = self.backfill(apply=True)
        self.assertEqual((self.ac2.lookups, self.ac2.creates, self.link_rows()), (0, [], {}))
        self.assertEqual({k: result["counts"][k] for k in ("backfill_no_phone", "backfill_phone_invalid", "backfill_no_name")},
                         {"backfill_no_phone": 1, "backfill_phone_invalid": 1, "backfill_no_name": 1})
        self.assertEqual(len(result["refs"]), 3)

    def test_precheck_order_and_sign_up_time(self):
        cut = CUTOVER
        self.assertEqual(sync.backfill_precheck(old_sign_up(16), cut), None)
        self.assertEqual(sync.backfill_precheck(old_sign_up(16, made=cut), cut), "backfill_signed_up_after_cutover")
        self.assertEqual(sync.backfill_precheck(replace(old_sign_up(16), registration_at=cut + timedelta(minutes=1)), cut), "backfill_signed_up_after_cutover")
        self.assertEqual(sync.backfill_precheck(replace(old_sign_up(16), created_at=None), cut), "backfill_signup_time_missing")
        self.assertEqual(sync.backfill_precheck(old_sign_up(16, first=None, last=None, phone=None), cut), "backfill_no_name")

    def test_signed_up_after_the_cutover_is_left_to_the_live_sync(self):
        self.shopify.add(customer(17))  # signed up at T0, after the cutover
        result = self.backfill(apply=True)
        self.assertEqual((self.ac2.lookups, result["counts"]["backfill_signed_up_after_cutover"]), (0, 1))

    def test_a_customer_already_linked_is_skipped_without_a_lookup(self):
        self.shopify.add(old_sign_up(18))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(18), sg(18), "matched", "initial_link_member_no")
        result = self.backfill(apply=True)
        self.assertEqual((self.ac2.lookups, result["counts"]["backfill_already_linked"]), (0, 1))

    def test_member_already_linked_to_another_customer_is_held(self):
        self.shopify.add(old_sign_up(19))
        self.member(sg(19))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(90), sg(19), "matched", "initial_link_member_no")
        result = self.backfill(apply=True)
        self.assertEqual(result["counts"]["backfill_member_linked_elsewhere"], 1)
        self.assertNotIn(gid(19), self.link_rows())

    def test_two_customers_on_one_new_phone_make_one_member(self):
        self.shopify.add(old_sign_up(20))
        self.shopify.add(replace(old_sign_up(20), gid=gid(21)))
        result = self.backfill(apply=True)
        self.assertEqual([m for m, _ in self.ac2.creates], [sg(20)])
        self.assertEqual(result["counts"]["backfill_member_linked_elsewhere"], 1)
        dry = self.backfill(apply=False)
        self.assertEqual(dry["counts"].get("backfill_would_create"), None)

    def test_dry_run_holds_the_second_customer_on_one_new_phone_too(self):
        self.shopify.add(old_sign_up(22))
        self.shopify.add(replace(old_sign_up(22), gid=gid(23)))
        result = self.backfill(apply=False)
        self.assertEqual((result["counts"]["backfill_would_create"], result["counts"]["backfill_member_linked_elsewhere"]), (1, 1))

    def test_member_with_an_open_write_is_held(self):
        self.shopify.add(old_sign_up(24))
        engine = self.engine(**BF_KEYS)
        engine._intent("shopify_to_ac2", sg(24), gid(91))
        result = engine.backfill_registrations(apply=True, max_creates=5)
        self.assertEqual((result["counts"]["backfill_member_held_by_open_write"], self.ac2.creates), (1, []))

    def test_unstorable_text_is_held(self):
        self.shopify.add(old_sign_up(25, first="Alpha" * 30))
        result = self.backfill(apply=True)
        self.assertEqual((result["counts"]["backfill_text_unstorable"], self.ac2.creates), (1, []))


class BackfillSafetyTests(BackfillTestCase):
    def test_dry_run_writes_nothing_but_its_own_cursor(self):
        for n in (30, 31, 32):
            self.shopify.add(old_sign_up(n))
        self.member(sg(31))
        before = self.dump()
        result = self.backfill(apply=False, max_shopify_customers_per_run=2)
        after = self.dump()
        self.assertEqual(result["mode"], "dry_run")
        self.assertEqual((result["counts"]["backfill_would_create"], result["counts"]["backfill_would_link"]), (1, 1))
        changed = {name for name in before if before[name] != after[name]}
        self.assertEqual(changed, {"watermarks"})
        marks = {row[0]: row[1] for row in after["watermarks"]}
        self.assertEqual(set(marks) - {row[0] for row in before["watermarks"]}, {"backfill_registrations_dry_run_cursor"})
        self.assertEqual((self.ac2.creates, self.shopify.created), ([], []))
        self.assertIsNone(self.ledger.watermark("backfill_registrations_cursor"))

    def test_a_finished_dry_run_clears_its_cursor_and_marks_nothing_done(self):
        self.shopify.add(old_sign_up(29))
        before = self.dump()
        result = self.backfill(apply=False)
        self.assertTrue(result["complete"])
        self.assertEqual(self.dump(), before)  # no cursor left, no done mark, nothing else
        self.assertIsNone(self.ledger.watermark("backfill_registrations_completed_at"))

    def test_apply_is_refused_while_the_switch_is_off(self):
        self.shopify.add(old_sign_up(33))
        with self.assertRaises(dl.DirectLocalError) as caught:
            self.backfill(apply=True, backfill_registrations_enabled=False)
        self.assertEqual(caught.exception.code, "backfill_registrations_disabled")
        self.assertEqual((self.ac2.lookups, self.shopify.searches, self.link_rows()), (0, [], {}))
        self.assertEqual(self.backfill(apply=False, backfill_registrations_enabled=False)["mode"], "dry_run")  # a dry run needs no switch

    def test_max_is_bounded_by_the_live_cap(self):
        for bad in (0, -1, 6, True, "1", 1.0):
            with self.subTest(bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                self.backfill(max_creates=bad)
            self.assertEqual(caught.exception.code, "backfill_max_invalid")
        with self.assertRaises(dl.DirectLocalError):
            self.backfill(max_creates=3, max_writes_per_run=2)
        self.assertEqual(self.backfill(max_creates=2, max_writes_per_run=2)["max_creates"], 2)

    def test_at_most_max_creates_a_call_then_resumes(self):
        for n in range(34, 38):
            self.shopify.add(old_sign_up(n))
        first = self.backfill(apply=True, max_creates=3)
        self.assertEqual((len(self.ac2.creates), first["stopped"], first["complete"]), (3, "backfill_max_reached", False))
        self.assertEqual(self.ledger.watermark("backfill_registrations_cursor"), str(700036))
        second = self.backfill(apply=True, max_creates=3)
        self.assertEqual((len(self.ac2.creates), second["stopped"], second["complete"]), (4, None, True))
        self.assertIsNone(self.ledger.watermark("backfill_registrations_cursor"))
        self.assertIsNotNone(self.ledger.watermark("backfill_registrations_completed_at"))

    def test_never_more_than_max_writes_per_run(self):
        for n in range(38, 42):
            self.shopify.add(old_sign_up(n))
        result = self.backfill(apply=True, max_creates=2, max_writes_per_run=2)
        self.assertEqual((len(self.ac2.creates), result["writes"], result["stopped"]), (2, 2, "backfill_max_reached"))

    def test_a_rolling_hour_stays_within_the_daily_summary_allowance(self):
        self.shopify.add(old_sign_up(42))
        engine = self.engine(**BF_KEYS, max_writes_per_run=2)
        for n in range(8):  # 4 runs an hour x 2 writes
            engine._intent("ac2_to_shopify", f"HOURCAP{n}", None)
        result = engine.backfill_registrations(apply=True, max_creates=1)
        self.assertEqual((result["stopped"], self.ac2.creates), ("backfill_hour_cap_reached", []))
        self.now += timedelta(minutes=45)  # still inside the 60 minutes
        self.assertEqual(self.backfill(apply=True, max_creates=1, max_writes_per_run=2)["stopped"], "backfill_hour_cap_reached")
        self.now += timedelta(minutes=16)
        self.assertEqual(self.backfill(apply=True, max_creates=1, max_writes_per_run=2)["counts"]["backfill_ac2_member_created"], 1)

    def test_seven_writes_in_the_hour_still_allow_the_eighth(self):
        self.shopify.add(old_sign_up(43))
        engine = self.engine(**BF_KEYS, max_writes_per_run=2)
        for n in range(7):
            engine._intent("ac2_to_shopify", f"HOURCAP{n}", None)
        self.assertEqual(engine.backfill_registrations(apply=True, max_creates=1)["counts"]["backfill_ac2_member_created"], 1)

    def test_the_stop_file_stops_before_the_first_customer(self):
        self.shopify.add(old_sign_up(44))
        (self.temp / sync.STOP_FILE).write_text("", encoding="utf-8")
        result = self.backfill(apply=True)
        self.assertEqual((result["stopped"], self.ac2.lookups, self.ac2.creates), ("stop_file_present", 0, []))
        self.assertIsNone(self.ledger.watermark("backfill_registrations_cursor"))

    def test_the_stop_file_stops_before_the_next_customer(self):
        for n in (45, 46):
            self.shopify.add(old_sign_up(n))
        real = self.ac2.create_member

        def create_then_stop(*args, **kwargs):
            outcome = real(*args, **kwargs)
            (self.temp / sync.STOP_FILE).write_text("", encoding="utf-8")
            return outcome

        self.ac2.create_member = create_then_stop
        result = self.backfill(apply=True)
        self.assertEqual(([m for m, _ in self.ac2.creates], result["stopped"]), ([sg(45)], "stop_file_present"))
        self.assertEqual(self.ledger.watermark("backfill_registrations_cursor"), str(700045))

    def test_lookups_a_call_are_bounded_and_the_cursor_resumes(self):
        for n in (47, 48, 49):
            self.shopify.add(old_sign_up(n))
            self.member(sg(n))
        first = self.backfill(apply=True, max_shopify_customers_per_run=2)
        self.assertEqual((self.ac2.lookups, first["stopped"], len(self.link_rows())), (2, "backfill_lookup_budget_reached", 2))
        second = self.backfill(apply=True, max_shopify_customers_per_run=2)
        self.assertEqual((self.ac2.lookups, second["complete"], len(self.link_rows())), (3, True, 3))

    def test_a_held_customer_at_the_cursor_is_not_looked_up_again(self):
        self.shopify.add(old_sign_up(72))
        self.member("TILL72", "BRAVO OTHER", local(72))  # held: shared phone
        self.shopify.add(old_sign_up(73))
        first = self.backfill(apply=True, max_shopify_customers_per_run=1)
        self.assertEqual((first["stopped"], self.ledger.watermark("backfill_registrations_cursor")), ("backfill_lookup_budget_reached", str(700072)))
        second = self.backfill(apply=True, max_shopify_customers_per_run=1)
        self.assertEqual((self.ac2.lookups, [m for m, _ in self.ac2.creates], second["complete"]), (2, [sg(73)], True))

    def test_a_second_pass_does_not_create_twice(self):
        self.shopify.add(old_sign_up(50))
        self.backfill(apply=True)
        result = self.backfill(apply=True)
        self.assertEqual((len(self.ac2.creates), result["counts"]["backfill_already_linked"]), (1, 1))

    def test_an_interrupted_create_is_never_sent_again(self):
        self.shopify.add(old_sign_up(51))

        def die(*args, **kwargs):
            raise SimulatedParentDeath()

        self.ac2.create_member = die
        with self.assertRaises(SimulatedParentDeath):
            self.backfill(apply=True)
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "INTENT")
        unfinished = self.ledger.conn.execute("SELECT finished_at FROM runs WHERE run_id LIKE 'backfill-%'").fetchone()[0]
        self.assertIsNone(unfinished)  # the daily summary sees an unfinished run
        self.ac2 = FakeAc2()
        result = self.backfill(apply=True)
        self.assertEqual((self.ac2.creates, result["counts"]["backfill_held_by_open_write"]), ([], 1))

    def test_an_uncertain_create_stops_the_call_and_is_never_sent_again(self):
        for n in (52, 53):
            self.shopify.add(old_sign_up(n))
        self.ac2.create_result = ("WRITE_OUTCOME_UNCERTAIN", "writer_timeout")
        result = self.backfill(apply=True)
        self.assertEqual((len(self.ac2.creates), result["stopped"]), (1, "backfill_create_uncertain"))
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")
        self.assertEqual(self.link_rows(), {})
        self.ac2.create_result = ("CREATED_VERIFIED", None)
        again = self.backfill(apply=True)
        self.assertEqual(again["counts"]["backfill_held_by_open_write"], 1)
        self.assertEqual([m for m, _ in self.ac2.creates], [sg(52), sg(53)])  # 52 once only

    def test_a_create_proven_not_written_stops_the_call(self):
        for n in (54, 55):
            self.shopify.add(old_sign_up(n))
        self.ac2.create_result = ("NOT_WRITTEN_PROVEN", "member_type_unknown")
        result = self.backfill(apply=True)
        self.assertEqual((len(self.ac2.creates), result["stopped"], result["counts"]["member_type_unknown"]), (1, "backfill_create_not_written", 1))
        self.assertEqual(result["alerts"], [])
        self.assertIsNone(self.ledger.watermark("backfill_registrations_cursor"))

    def test_creates_stay_off_while_the_live_create_switch_is_off(self):
        self.shopify.add(old_sign_up(56))
        result = self.backfill(apply=True, ac2_create_enabled=False)
        self.assertEqual((result["stopped"], self.ac2.creates, result["writes"]), ("ac2_create_disabled", [], 0))

    def test_a_partial_shopify_read_decides_nothing(self):
        self.shopify.add(old_sign_up(57))
        self.shopify.incomplete.add("member-mg")
        result = self.backfill(apply=True)
        self.assertEqual((result["stopped"], result["complete"], self.ac2.lookups, self.ac2.creates), ("backfill_read_incomplete", False, 0, []))

    def test_member_core_claim_links_count_as_linked(self):
        self.shopify.add(old_sign_up(58))
        self.shopify.add(old_sign_up(59))
        claims = sync.ClaimLinks({gid(58): sync.member_no_key("CLAIM58"), gid(92): sync.member_no_key(sg(59))},
                                 {sync.member_no_key("CLAIM58"): gid(58), sync.member_no_key(sg(59)): gid(92)})
        result = self.backfill(apply=True, claims=claims)
        self.assertEqual(result["counts"]["backfill_claim_linked"], 1)
        self.assertEqual(result["counts"]["backfill_member_linked_elsewhere"], 1)  # its new MemberNo is a claimed member
        self.assertEqual((self.ac2.creates, self.link_rows(), result["member_core_ledger"]), ([], {}, "read"))
        self.assertEqual(self.backfill(apply=False)["member_core_ledger"], "not_configured")

    def test_no_shopify_write_and_no_alert(self):
        for n in (60, 61, 62):
            self.shopify.add(old_sign_up(n))
        self.member("TILL61", "BRAVO OTHER", local(61))
        result = self.backfill(apply=True)
        self.assertEqual((self.shopify.created, result["alerts"]), ([], []))

    def test_an_applied_call_is_stored_as_its_own_run_kind_and_the_digest_reads_it(self):
        self.shopify.add(old_sign_up(63))
        self.shopify.add(old_sign_up(64, phone=None))
        self.backfill(apply=True)
        self.backfill(apply=False)  # a dry run stores no run
        rows = self.ledger.conn.execute("SELECT run_id, finished_at, summary FROM runs").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0][0].startswith("backfill-"))
        stored = json.loads(rows[0][2])
        self.assertEqual((stored["kind"], stored["alerts"]), ("backfill_registrations", []))
        self.assert_private(stored)
        digest = sync.ledger_digest(self.temp, hours=48, now=self.now, config=make_config())
        self.assertEqual((digest["alerts"], digest["counts"]["backfill_ac2_member_created"], digest["runs"]["completed"]), ({}, 1, 1))

    def test_outputs_are_private(self):
        self.shopify.add(old_sign_up(65))
        self.shopify.add(old_sign_up(66))
        self.member(sg(66))
        self.shopify.add(old_sign_up(67))
        self.member("TILL67", "BRAVO OTHER", local(67))
        self.shopify.add(old_sign_up(68, phone=None, first="Bravo"))
        self.shopify.add(old_sign_up(74))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(74), sg(74), "matched", "initial_link_member_no")  # already linked
        self.shopify.add(customer(75))  # signed up after the cutover
        self.shopify.add(old_sign_up(76))  # claim-linked in the member core
        claims = sync.ClaimLinks({gid(76): "claim76"}, {"claim76": gid(76)})
        for apply in (False, True):
            result = self.backfill(apply=apply, claims=claims)
            for code in ("backfill_already_linked", "backfill_signed_up_after_cutover", "backfill_claim_linked"):
                self.assertEqual(result["counts"][code], 1)
            self.assert_private(result)
            self.assertTrue(all(set(r) <= {"ref", "action", "code", "member_no_masked"} for r in result["refs"]))
        for (summary,) in self.ledger.conn.execute("SELECT summary FROM runs"):
            self.assert_private(json.loads(summary))

    def test_the_ledger_schema_is_unchanged(self):
        self.shopify.add(old_sign_up(69))
        self.shopify.add(old_sign_up(70))
        self.member(sg(70))
        self.backfill(apply=False)
        self.backfill(apply=True)
        fresh = Path(tempfile.mkdtemp(prefix="xb-member-sync-fresh-"))
        self.addCleanup(shutil.rmtree, fresh, True)
        other = sync.SyncLedger(fresh, check_custody=False)
        try:
            schema = "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
            self.assertEqual(self.ledger.conn.execute(schema).fetchall(), other.conn.execute(schema).fetchall())
            self.assertEqual(self.ledger.conn.execute("PRAGMA user_version").fetchone()[0], 3)
        finally:
            other.close()
        self.assertEqual(sync.SCHEMA_VERSION, 3)

    def test_the_live_run_reads_backfill_links_as_any_link(self):
        self.shopify.add(old_sign_up(71))
        self.backfill(apply=True)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(result["counts"].get("shopify_already_linked"), 1)
        self.assertEqual(len(self.ac2.creates), 1)


class BackfillCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-member-sync-bf-cli-"))
        self.addCleanup(shutil.rmtree, self.temp, True)

    def main(self, args, **overrides) -> tuple[int, dict]:
        path = self.temp / "config.json"
        path.write_text(json.dumps(config_value(state_root=str(self.temp / "missing-root"), **overrides)), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = sync.main([args[0], "--config", str(path), *args[1:]])
        return code, json.loads(out.getvalue())

    def test_apply_and_max_are_refused_before_any_login_read_or_lock(self):
        with mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("no login")), \
                mock.patch.object(sync, "SyncLedger", side_effect=AssertionError("no lock")), \
                mock.patch.object(sync, "load_claim_links", side_effect=AssertionError("no read")):
            self.assertEqual(self.main(["backfill-registrations", "--apply"]), (2, {"status": "refused", "code": "backfill_registrations_disabled"}))
            self.assertEqual(self.main(["backfill-registrations", "--apply", "--max", "1"], ac2_create_enabled=True),
                             (2, {"status": "refused", "code": "backfill_registrations_disabled"}))
            for bad in ("0", "6", "-1"):
                self.assertEqual(self.main(["backfill-registrations", "--max", bad]), (2, {"status": "refused", "code": "backfill_max_invalid"}))
            self.assertEqual(self.main(["backfill-registrations", "--max", "2"], max_writes_per_run=1),
                             (2, {"status": "refused", "code": "backfill_max_invalid"}))

    def test_cli_runs_a_dry_run_unless_apply_is_given_and_never_writes_to_shopify(self):
        engine = mock.Mock()
        engine.backfill_registrations.return_value = {"stopped": None}
        with mock.patch.object(sync, "_state_root", return_value=self.temp), mock.patch.object(sync, "SyncLedger"), \
                mock.patch.object(sync, "build_real_engine", return_value=engine):
            code, _ = self.main(["backfill-registrations"])
            self.assertEqual(code, 0)
            engine.backfill_registrations.assert_called_once_with(apply=False, max_creates=1, claims=None)
            self.assertIs(engine.shopify.create_enabled, False)
            code, _ = self.main(["backfill-registrations", "--apply", "--max", "3"], backfill_registrations_enabled=True)
            self.assertEqual(code, 0)
            engine.backfill_registrations.assert_called_with(apply=True, max_creates=3, claims=None)
            for stopped in ("backfill_create_not_written", "backfill_create_uncertain", "backfill_read_incomplete"):
                engine.backfill_registrations.return_value = {"stopped": stopped}
                self.assertEqual(self.main(["backfill-registrations"])[0], 3)
            for stopped in ("stop_file_present", "backfill_max_reached", "backfill_lookup_budget_reached", "backfill_hour_cap_reached"):
                engine.backfill_registrations.return_value = {"stopped": stopped}
                self.assertEqual(self.main(["backfill-registrations"])[0], 0)

    def test_coverage_opens_no_lock_and_no_autocount_session(self):
        report = {"schema": sync.COVERAGE_SCHEMA}
        with mock.patch.object(sync.dl, "validate_state_root", return_value=self.temp), mock.patch.object(sync.dl, "verify_private_state"), \
                mock.patch.object(sync, "build_read_only_shopify", return_value=mock.Mock()) as shop, \
                mock.patch.object(sync, "coverage_report", return_value=report) as cover, \
                mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("no AutoCount")), \
                mock.patch.object(sync, "SyncLedger", side_effect=AssertionError("no lock")):
            self.assertEqual(self.main(["coverage"]), (0, report))
        self.assertIsNone(cover.call_args.kwargs["claims"])
        shop.assert_called_once()

    def test_the_read_only_shopify_client_refuses_every_write(self):
        import xb_shopify_poller as poller

        with mock.patch.object(poller, "token_provider", return_value=lambda: "shpat_synthetic"),                 mock.patch.object(sync.SyncShopifyClient, "verify_session") as verify:
            client = sync.build_read_only_shopify(make_config(shopify_create_enabled=True), self.temp, environ={})
        verify.assert_called_once_with(store_gid=STORE)
        self.assertIs(client.create_enabled, False)
        self.assertFalse(client._query_allowed(sync.CUSTOMER_CREATE_MUTATION))
        with self.assertRaises(sync.WriteRefused):
            client.create_customer({"firstName": "Alpha"})


class BackfillConfigTests(unittest.TestCase):
    def test_defaults_are_off(self):
        config = make_config()
        self.assertEqual((config.backfill_registrations_enabled, config.member_core_state_root), (False, None))

    def test_switch_is_a_strict_boolean_and_the_root_is_another_root(self):
        for bad in (1, 0, "true", None):
            with self.subTest(bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(backfill_registrations_enabled=bad)
            self.assertEqual(caught.exception.code, "sync_config_backfill_registrations_enabled_invalid")
        for bad in ("", 1, True, ["C:\\XB\\core"], "C:\\XB\\xb155-member-sync"):
            with self.subTest(bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(member_core_state_root=bad)
            self.assertEqual(caught.exception.code, "sync_config_member_core_state_root_invalid")
        self.assertEqual(make_config(member_core_state_root="C:\\XB\\xb268-member-core").member_core_state_root, "C:\\XB\\xb268-member-core")

    def test_lookalike_keys_are_refused(self):
        for key in ("backfill_enabled", "backfill_registrations_enabled ", "Backfill_registrations_enabled", "member_core_root"):
            with self.subTest(key=key), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(**{key: False})
            self.assertEqual(caught.exception.code, "sync_config_keys_invalid")

    def check_config(self, **overrides) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps(config_value(**overrides)), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(sync.main(["check-config", "--config", str(path)]), 0)
        return json.loads(out.getvalue())

    def test_check_config_prints_exactly_as_before_with_the_keys_absent_or_off(self):
        before = self.check_config()
        self.assertEqual(self.check_config(backfill_registrations_enabled=False, member_core_state_root=None), before)
        on = self.check_config(backfill_registrations_enabled=True, member_core_state_root="C:\\XB\\xb268-member-core")
        self.assertEqual({k: v for k, v in on.items() if k not in before}, {"backfill_registrations_enabled": True, "member_core_state_root_set": True})
        self.assertNotIn("xb268", json.dumps(on))  # the path itself is never printed

    def test_live_example_config_is_unchanged_and_still_parses(self):
        example = example_config("member_sync.live.example.json")
        self.assertNotIn("backfill_registrations_enabled", example)
        example["shopify_cutover_utc"] = dl.ts(CUTOVER)
        self.assertFalse(sync.parse_config(example).backfill_registrations_enabled)

    def test_member_core_names_match_the_member_core(self):
        import xb_member_benefits as mb

        self.assertEqual((sync.MEMBER_CORE_LEDGER_FILE, sync.MEMBER_CORE_TOOL), (mb.LEDGER_FILE, "xb268_member_benefits"))
        self.assertIn("tool = 'xb268_member_benefits'", mb.LEDGER_SCHEMA)


class BackfillRunUnchangedTests(unittest.TestCase):
    """With the BF1 keys on, every scheduled run decides exactly as before
    (the defaults-off golden trace): the switch gates only the backfill."""

    def test_the_golden_trace_with_the_backfill_keys_on(self):
        trace = defaults_off_trace(sync, {"backfill_registrations_enabled": True, "member_core_state_root": "C:\\XB\\xb268-member-core"})
        self.assertEqual(trace_digest(trace), GOLDEN_TRACE_SHA256)

    def test_the_golden_trace_with_the_bf2a_keys_on(self):
        # #155 BF2a: backfill_members_enabled gates only backfill-members;
        # the lookup budget is the backfill's own. The scope types at their
        # default are the trace's members' type.
        trace = defaults_off_trace(sync, {"backfill_members_enabled": True, "backfill_members_lookups_per_call": 7,
                                          "shopify_create_member_types": ["MEMBER", "GUEST"]})
        self.assertEqual(trace_digest(trace), GOLDEN_TRACE_SHA256)


class CoverageTests(BackfillTestCase):
    def setUp(self):
        super().setUp()
        self.core = Path(tempfile.mkdtemp(prefix="xb-member-core-"))
        self.addCleanup(shutil.rmtree, self.core, True)

    def every_class_world(self) -> sync.ClaimLinks:
        """At least one customer in every Shopify class and one member in
        every AC2 class."""

        add = self.shopify.add
        add(old_sign_up(10))                                  # held: backfill_shared_phone (from an applied run)
        self.member("TILL10", "BRAVO OTHER", local(10))
        self.backfill(apply=True)
        add(old_sign_up(1))                                   # linked (sync ledger), also claimed: linked_both
        add(old_sign_up(2))                                   # linked_claim_only
        add(old_sign_up(3))                                   # open_write
        add(old_sign_up(4, tags=("member-legacy",)))          # legacy_not_linked
        add(customer(5))                                      # after_cutover_not_linked
        add(old_sign_up(6, phone=None))                       # backfill_no_phone
        add(old_sign_up(7, phone="12345"))                    # backfill_phone_invalid
        add(old_sign_up(8, first=None, last=None))            # backfill_no_name
        add(replace(old_sign_up(9), created_at=None))         # backfill_signup_time_missing
        add(old_sign_up(11))                                  # gap
        add(old_sign_up(12))                                  # linked, member claimed by another customer: linked_conflict
        add(old_sign_up(13))                                  # linked, and claimed to another member
        add(sync.ShopifyCustomer(gid(14), "Bravo", "Other", None, None, BF_OLD, BF_OLD, ("other",), None, None, None))  # neither tag: not counted
        with self.ledger.tx() as conn:
            for n in (1, 12, 13):
                self.ledger.add_link(conn, gid(n), sg(n), "matched", "initial_link_member_no")
        self.engine()._intent("shopify_to_ac2", sg(3), gid(3))
        self.shopify.loose = True
        claims = [(gid(1), sg(1)), (gid(2), "CLAIM2"), (gid(93), sg(12)), (gid(13), "CLAIM13X"), (gid(94), "CLAIMONLY94")]
        make_member_core_ledger(self.core, claims=claims)
        return sync.read_claim_links(self.core, make_config())

    def report(self, claims) -> dict:
        return sync.coverage_report(self.temp, make_config(), shopify=self.shopify, claims=claims)

    def test_every_class_present_and_both_sides_add_up(self):
        claims = self.every_class_world()
        result = self.report(claims)
        shop = result["shopify"]
        self.assertEqual(shop["classes"], {
            "after_cutover_not_linked": 1, "backfill_no_name": 1, "backfill_no_phone": 1, "backfill_phone_invalid": 1, "backfill_shared_phone": 1,
            "backfill_signup_time_missing": 1, "gap": 1, "legacy_not_linked": 1, "linked": 3, "linked_claim_only": 1, "open_write": 1})
        self.assertEqual(sum(shop["classes"].values()), shop["tagged_total"])
        self.assertEqual(shop["tagged_total"], 13)
        self.assertEqual((shop["gap"], shop["after_cutover_not_linked"], shop["needs_person"]), (1, 1, 6))
        ac2 = result["ac2"]
        self.assertEqual(ac2["classes"], {"linked_both": 1, "linked_claim_only": 3, "linked_conflict": 1, "linked_sync_only": 1})
        self.assertEqual(sum(ac2["classes"].values()), ac2["linked_members_total"])
        self.assertEqual((ac2["customers_linked_to_two_members"], ac2["members_in_book"]), (1, "not_read"))
        self.assertFalse(result["complete"])
        self.assertEqual(result["member_core_ledger"], "read")
        self.assert_private(result)

    def test_the_count_names_only_what_somebody_has_to_look_at(self):
        """#268 row 145: a new sign-up is the live sync's own work, and so is an open write; a person already looked at the
        customers marked so. A customer whose class changed is told again."""

        claims = self.every_class_world()
        look = self.report(claims)["to_look_at"]
        person = {"backfill_no_name": 1, "backfill_no_phone": 1, "backfill_phone_invalid": 1, "backfill_shared_phone": 1, "backfill_signup_time_missing": 1,
                  "gap": 1, "legacy_not_linked": 1}
        self.assertEqual(look, {"customers": 7, "classes": person, "looked_at": 0, "linked_twice": 2})

        def look_at(*, apply=True, **which):
            result = sync.look_at_customers(self.ledger, make_config(), shopify=self.shopify, claims=claims, apply=apply, **which)
            self.assert_private(result)
            return result
        legacy = next(entry["ref"] for entry in self.report(claims)["refs"] if entry["code"] == "legacy_not_linked")
        self.assertEqual(look_at(customer_ref=legacy, apply=False), {"status": "ok", "mode": "dry_run", "result": "would_leave", "classes": {"legacy_not_linked": 1}})
        self.assertEqual(self.report(claims)["to_look_at"], look)
        self.assertEqual(look_at(customer_ref=legacy)["result"], "left")
        now = self.report(claims)["to_look_at"]
        self.assertEqual((now["customers"], now["looked_at"], "legacy_not_linked" in now["classes"]), (6, 1, False))
        with self.assertRaisesRegex(dl.DirectLocalError, "looked_at_customer_not_listed"):
            look_at(customer_ref=legacy)
        with self.assertRaisesRegex(dl.DirectLocalError, "linked_pair_ref_invalid"):
            look_at(customer_ref="x")
        self.assertEqual(sum(look_at(every=True)["classes"].values()), 6)
        self.assertEqual(self.report(claims)["to_look_at"], {"customers": 0, "classes": {}, "looked_at": 7, "linked_twice": 2})
        self.assertEqual(self.report(claims)["shopify"]["needs_person"], 6)  # the count itself hides nothing
        gone_wrong = next(c for c in self.shopify.customers.values() if self.ledger.ref("c", c.gid) == legacy)
        self.shopify.add(replace(gone_wrong, tags=("member-mg",), phone=None))
        self.assertEqual(self.report(claims)["to_look_at"]["classes"], {"backfill_no_phone": 1})

    def test_the_count_reads_every_page_of_each_tag(self):
        self.shopify.add(old_sign_up(20))
        with mock.patch.object(self.shopify, "registrations", side_effect=AssertionError("a read with a page limit")), \
                mock.patch.object(self.shopify, "every_registration", return_value=[]) as read:
            self.report(None)
        self.assertEqual([call.args[0] for call in read.call_args_list], ["tag:'member-mg'", "tag:'member-legacy'"])

    def test_coverage_writes_nothing_and_needs_no_lock(self):
        claims = self.every_class_world()
        core_file = self.core / sync.MEMBER_CORE_LEDGER_FILE
        before, core_before = self.dump(), core_file.read_bytes()
        self.report(claims)  # the test's own ledger holds the lock throughout
        self.assertEqual((self.dump(), core_file.read_bytes()), (before, core_before))
        self.assertEqual(self.shopify.created, [])
        self.assertEqual(self.shopify.searches[-2:], ["tag:'member-mg'", "tag:'member-legacy'"])

    def test_refs_match_the_ledger_refs(self):
        self.shopify.add(old_sign_up(20, phone=None))
        result = self.report(None)
        self.assertEqual(result["refs"], [{"ref": self.ledger.ref("c", gid(20)), "code": "backfill_no_phone"}])
        self.assertEqual(result["member_core_ledger"], "not_configured")

    def test_a_later_link_clears_a_hold_and_complete_needs_no_gap(self):
        self.shopify.add(old_sign_up(21))
        self.member("TILL21", "BRAVO OTHER", local(21))
        self.backfill(apply=True)
        self.assertEqual(self.report(None)["shopify"]["classes"], {"backfill_shared_phone": 1})
        self.ac2.members = [sync.Ac2Member(sg(21), "Alpha Tester", None)]
        self.backfill(apply=True)
        result = self.report(None)
        self.assertEqual((result["shopify"]["classes"], result["complete"]), ({"linked": 1}, True))

    def test_the_read_only_open_refuses_writes_even_without_query_only(self):
        conn = sync._open_read_only(self.temp / sync.LEDGER_FILE, "missing", "unreadable")
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO watermarks(name, value, updated_at) VALUES ('x', 'y', 'z')")
            conn.execute("PRAGMA query_only=OFF")
            with self.assertRaises(sqlite3.OperationalError):  # the read-only open itself
                conn.execute("INSERT INTO watermarks(name, value, updated_at) VALUES ('x', 'y', 'z')")
        finally:
            conn.close()
        self.assertIsNone(self.ledger.watermark("x"))

    def test_an_open_write_alone_is_not_complete(self):
        self.shopify.add(old_sign_up(25))
        self.engine()._intent("shopify_to_ac2", sg(25), gid(25))
        result = self.report(None)
        self.assertEqual((result["shopify"]["classes"], result["complete"]), ({"open_write": 1}, False))

    def test_only_backfill_runs_of_their_own_kind_give_holds(self):
        self.shopify.add(old_sign_up(26))
        ref = self.ledger.ref("c", gid(26))
        forged = json.dumps({"counts": {}, "alerts": [], "refs": [{"ref": ref, "action": "hold", "code": "backfill_shared_phone"}]})
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, started_at, finished_at, summary) VALUES ('backfill-x', ?, ?, ?)", (dl.ts(T0), dl.ts(T0), forged))
            conn.execute("INSERT INTO runs(run_id, started_at, finished_at, summary) VALUES ('run-x', ?, ?, ?)",
                         (dl.ts(T0), dl.ts(T0), json.dumps({"kind": "backfill_registrations", "refs": json.loads(forged)["refs"]})))
        self.assertEqual(self.report(None)["shopify"]["classes"], {"gap": 1})

    def test_a_customer_with_both_tags_follows_the_sign_up_path(self):
        self.shopify.add(old_sign_up(23, tags=("member-mg", "member-legacy")))
        self.shopify.add(old_sign_up(24, tags=("member-legacy",)))
        self.assertEqual(self.report(None)["shopify"]["classes"], {"gap": 1, "legacy_not_linked": 1})

    def test_a_later_outcome_that_is_not_a_hold_clears_the_hold(self):
        self.shopify.add(old_sign_up(22))
        self.member("TILL22", "BRAVO OTHER", local(22))
        self.backfill(apply=True)
        self.assertEqual(self.report(None)["shopify"]["classes"], {"backfill_shared_phone": 1})
        self.ac2.members = []  # staff fixed the other record; the create is then proven not written
        self.ac2.create_result = ("NOT_WRITTEN_PROVEN", "member_no_taken")
        self.backfill(apply=True)
        self.assertEqual(self.report(None)["shopify"]["classes"], {"gap": 1})

    def test_a_partial_read_or_another_ledger_is_refused(self):
        self.shopify.incomplete.add("member-legacy")
        with self.assertRaises(dl.DirectLocalError) as caught:
            self.report(None)
        self.assertEqual(caught.exception.code, "shopify_transport_failed")
        self.shopify.incomplete.clear()
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.coverage_report(self.temp, live_config(), shopify=self.shopify, claims=None)
        self.assertEqual(caught.exception.code, "sync_ledger_binding_mismatch")

    def test_member_core_ledger_is_read_only_and_bound(self):
        make_member_core_ledger(self.core, claims=[(gid(30), "CLAIM30")])
        claims = sync.read_claim_links(self.core, make_config())
        self.assertEqual((dict(claims.by_gid), repr(claims)), ({gid(30): "claim30"}, "ClaimLinks()"))
        other = Path(tempfile.mkdtemp(prefix="xb-member-core-other-"))
        self.addCleanup(shutil.rmtree, other, True)
        make_member_core_ledger(other, book=PROD_BOOK)
        for root, code in ((other, "member_core_ledger_binding_mismatch"), (self.temp, "member_core_ledger_missing")):
            with self.subTest(code=code), self.assertRaises(dl.DirectLocalError) as caught:
                sync.read_claim_links(root, make_config())
            self.assertEqual(caught.exception.code, code)
        wrong_tool = Path(tempfile.mkdtemp(prefix="xb-member-core-tool-"))
        self.addCleanup(shutil.rmtree, wrong_tool, True)
        make_member_core_ledger(wrong_tool, tool="xb_other_tool")
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.read_claim_links(wrong_tool, make_config())
        self.assertEqual(caught.exception.code, "member_core_ledger_binding_mismatch")
        self.assertIsNone(sync.load_claim_links(make_config()))



# -- #155 slice BF1 fix round 1 (G2 M1 and LATER, Controller rulings 2-7) ----------


class BackfillFix1Tests(BackfillTestCase):
    """Rulings 3 (legacy tags) and 4 (exact MemberNo, other phone), and the
    tests G2 recommended (G01, G03, G05, G09 + G20, G10, G23, G25)."""

    def decide(self, item, members):
        return sync.decide_backfill(item, sync.phone_member_no(item.phone)[0], members)

    # -- ruling 3: legacy tags, trimmed and case-insensitive ------------------------
    def test_legacy_tags_are_a_fixed_trimmed_case_insensitive_list(self):
        self.assertEqual(sync.LEGACY_TAGS, frozenset({"member-legacy", "xb member"}))
        for tags in (("member-legacy",), ("Member-Legacy",), (" MEMBER-LEGACY ",), ("XB Member",), ("xb member",), ("  XB MEMBER",)):
            with self.subTest(tags=tags):
                self.assertTrue(sync.has_legacy_tag(("member-mg",) + tags))
        for tags in ((), ("member-mg",), ("xb members",), ("member legacy",), ("XBMember",), (None,)):
            with self.subTest(tags=tags):
                self.assertFalse(sync.has_legacy_tag(tags))

    def test_each_legacy_tag_and_a_case_variant_is_held_never_created(self):
        variants = ("member-legacy", "Member-Legacy ", "XB Member", "xb MEMBER")
        for n, tag in enumerate(variants, start=60):
            self.shopify.add(old_sign_up(n, tags=("member-mg", tag)))
        result = self.backfill(apply=True)
        self.assertEqual((self.ac2.creates, self.link_rows()), ([], {}))
        self.assertEqual(result["counts"]["backfill_legacy_needs_person"], len(variants))
        self.assertEqual({r["code"] for r in result["refs"]}, {"backfill_legacy_needs_person"})
        self.assertIn("backfill_legacy_needs_person", sync.BACKFILL_PERSON_CODES)

    def test_a_legacy_tagged_sign_up_with_a_member_still_links(self):
        for n, tag in ((64, "XB Member"), (65, "MEMBER-LEGACY")):
            self.shopify.add(old_sign_up(n, tags=("member-mg", tag)))
            self.member(sg(n))
        self.backfill(apply=True)
        self.assertEqual(self.link_rows(), {gid(64): (sg(64), "matched", "backfill_member_no"), gid(65): (sg(65), "matched", "backfill_member_no")})
        self.assertEqual(self.ac2.creates, [])

    def test_a_tag_that_only_looks_like_a_legacy_tag_is_created(self):
        self.shopify.add(old_sign_up(66, tags=("member-mg", "xb members")))
        self.backfill(apply=True)
        self.assertEqual([m for m, _ in self.ac2.creates], [sg(66)])

    def test_coverage_counts_a_legacy_tag_in_any_case(self):
        self.shopify.loose = True  # the search is only a candidate list
        self.shopify.add(old_sign_up(67, tags=("Member-Legacy",)))
        self.shopify.add(old_sign_up(68, tags=("other",)))
        result = sync.coverage_report(self.temp, make_config(**BF_KEYS), shopify=self.shopify, claims=None)
        self.assertEqual(result["shopify"]["classes"], {"legacy_not_linked": 1})

    # -- ruling 4: exact MemberNo whose own MobilePhone is another number ------------
    def test_exact_member_no_with_another_usable_mobile_is_held(self):
        item = old_sign_up(70)
        for other in (plus(sg(71)), local(71), plus(FOREIGN_DIGITS)):
            with self.subTest(mobile=other):
                self.assertEqual(self.decide(item, [sync.Ac2Member(sg(70), "SOMEONE ELSE", other)]),
                                 sync.Decision("HOLD", "backfill_member_no_phone_differs", sg(70)))
        self.assertIn("backfill_member_no_phone_differs", sync.BACKFILL_PERSON_CODES)

    def test_exact_member_no_with_a_blank_unusable_or_same_mobile_links(self):
        item = old_sign_up(72)
        for mobile in (None, "", "   ", "12345", "not a phone", plus(sg(72)), local(72), sg(72)):
            with self.subTest(mobile=mobile):
                self.assertEqual(self.decide(item, [sync.Ac2Member(sg(72), "SOMEONE ELSE", mobile)]),
                                 sync.Decision("LINK", "backfill_member_no", sg(72)))
        # The 8-digit MemberNo form follows the same rule.
        self.assertEqual(self.decide(item, [sync.Ac2Member(local(72), "X Y", plus(sg(73)))]).code, "backfill_member_no_phone_differs")

    def test_apply_holds_the_other_phone_member_and_lists_it_masked(self):
        self.shopify.add(old_sign_up(74))
        self.member(sg(74), "SOMEONE ELSE", mobile=plus(sg(75)))
        result = self.backfill(apply=True)
        self.assertEqual((self.link_rows(), self.ac2.creates), ({}, []))
        self.assertEqual(result["counts"]["backfill_member_no_phone_differs"], 1)
        self.assertEqual([(r["code"], r["member_no_masked"][-3:]) for r in result["refs"]], [("backfill_member_no_phone_differs", sg(74)[-3:])])
        self.assert_private(result)
        report = sync.coverage_report(self.temp, make_config(**BF_KEYS), shopify=self.shopify, claims=None)
        self.assertEqual(report["shopify"]["classes"], {"backfill_member_no_phone_differs": 1})

    def test_initial_link_keeps_its_exact_member_no_rule(self):
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM watermarks WHERE name = 'initial_link_completed_at'")
        self.shopify.page_limit = None
        made = CUTOVER - timedelta(days=30)
        self.shopify.add(replace(customer(76, tags=()), created_at=made, updated_at=made, registration_at=None, registration_value=None))
        self.ac2.add(sync.Ac2Member(sg(76), "SOMEONE ELSE", plus(sg(77)), created_at=T0 - timedelta(days=900)))
        self.engine(initial_link_enabled=True).initial_link(apply=True)
        self.assertEqual(self.link_rows(), {gid(76): (sg(76), "matched", "initial_link_member_no")})

    # -- G2 recommended tests ------------------------------------------------------
    def test_G01_a_member_claimed_in_the_member_core_in_another_case_is_held(self):
        claimed_no = "Zq" + local(80) + "Ab"
        self.shopify.add(old_sign_up(80))
        self.member(claimed_no, "Alpha Tester", plus(sg(80)))
        core = self.temp / "core"
        core.mkdir()
        make_member_core_ledger(core, claims=[(gid(90), claimed_no)])
        result = self.backfill(apply=True, claims=sync.read_claim_links(core, make_config()))
        self.assertEqual(result["counts"]["backfill_member_linked_elsewhere"], 1)
        self.assertEqual((self.link_rows(), self.ac2.creates), ({}, []))

    def test_G05_not_written_rows_count_toward_the_hourly_allowance(self):
        engine = self.engine(**BF_KEYS)
        for i in range(19):
            write_id = engine._intent("shopify_to_ac2", f"OLD{i:03d}", None)
            with self.ledger.tx() as conn:
                engine._close_write(conn, write_id, "NOT_WRITTEN" if i % 2 else "DONE", "test")
        for n in (81, 82, 83):
            self.shopify.add(old_sign_up(n))
        result = self.backfill(apply=True, max_creates=5)
        self.assertEqual((len(self.ac2.creates), result["stopped"]), (1, "backfill_hour_cap_reached"))

    def test_G09_G20_padded_member_no_forms(self):
        item = old_sign_up(84)
        # A trailing space is the same MemberNo: linked.
        self.assertEqual(self.decide(item, [sync.Ac2Member(sg(84) + " ", "SOMEONE ELSE", None)]),
                         sync.Decision("LINK", "backfill_member_no", sg(84) + " "))
        # A leading-space twin of the same number, or a padded 8-digit form: held.
        for twin in (" " + sg(84), local(84) + " "):
            with self.subTest(twin=twin):
                self.assertEqual(self.decide(item, [sync.Ac2Member(sg(84), "A B", None), sync.Ac2Member(twin, "A B", None)]).code,
                                 "backfill_memberno_conflict")

    def test_G10_a_shared_phone_under_the_same_surname_is_held(self):
        item = old_sign_up(85)  # Alpha Tester
        for member in (sync.Ac2Member("FAM" + local(85), "Bravo Tester", plus(sg(85))), sync.Ac2Member("Q7", "Charlie Tester", plus(sg(85)))):
            with self.subTest(name=member.name):
                self.assertEqual(self.decide(item, [member]).code, "backfill_shared_phone")

    def test_G25_an_uncertain_backfill_create_is_resolved_by_the_regular_run(self):
        self.shopify.add(old_sign_up(86))
        self.ac2.create_result = ("WRITE_OUTCOME_UNCERTAIN", "writer_timeout")  # the fake saves the member anyway
        self.backfill(apply=True)
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")
        self.assertIsNotNone(self.ledger.conn.execute("SELECT intent_digest FROM writes").fetchone()[0])
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(result["counts"].get("uncertain_write_resolved_linked"), 1)
        self.assertEqual(self.links(), {gid(86): sg(86)})
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "RESOLVED")
        self.assertEqual(len(self.ac2.creates), 1)  # never sent again

    def test_G03_two_would_links_to_one_member_in_a_dry_run(self):
        for n in (87, 88):
            self.shopify.add(old_sign_up(n, phone=plus(sg(87))))
        self.member(sg(87))
        result = self.backfill(apply=False)
        self.assertEqual(result["counts"].get("backfill_would_link"), 1)
        self.assertEqual(result["counts"].get("backfill_member_linked_elsewhere"), 1)

    def test_G23_a_member_core_ledger_of_another_store_is_refused(self):
        other = self.temp / "core-other-store"
        other.mkdir()
        make_member_core_ledger(other, store="gid://shopify/Shop/900000002")
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.read_claim_links(other, make_config())
        self.assertEqual(caught.exception.code, "member_core_ledger_binding_mismatch")


class CoverageRefsTruncatedTests(BackfillTestCase):
    """Ruling 5 (G2 LATER 1): the person list says when it is cut."""

    def report(self) -> dict:
        return sync.coverage_report(self.temp, make_config(**BF_KEYS), shopify=self.shopify, claims=None)

    def test_refs_truncated_is_false_when_every_listed_customer_fits(self):
        for n in (1, 2):
            self.shopify.add(old_sign_up(n, phone=None))
        self.shopify.add(old_sign_up(3))  # gap: never listed
        with mock.patch.object(sync, "COVERAGE_MAX_REFS", 2):
            result = self.report()
        self.assertEqual((len(result["refs"]), result["refs_truncated"]), (2, False))

    def test_refs_truncated_is_true_when_the_list_is_cut(self):
        for n in (1, 2, 3):
            self.shopify.add(old_sign_up(n, phone=None))
        with mock.patch.object(sync, "COVERAGE_MAX_REFS", 2):
            result = self.report()
        self.assertEqual((len(result["refs"]), result["refs_truncated"]), (2, True))
        self.assertEqual(result["shopify"]["classes"], {"backfill_no_phone": 3})  # the counts stay whole
        self.assertEqual(sync.COVERAGE_MAX_REFS, 200)



# -- #155 slice BF1 fix round 2 (G2 recheck 1: B1, M2, H01/H02/H04/H12) ------------


class MemberCoreV2Tests(BackfillTestCase):
    """Controller ruling 2: the member core's active claim links only; a voided
    pair is held for a person and never linked; an unknown ledger version is
    refused. G2 recheck 1 cases P1 to P4."""

    def core(self, *, claims=(), voided=()) -> sync.ClaimLinks:
        root = self.temp / "core"
        root.mkdir()
        make_member_core_ledger(root, claims=claims, voided=voided)
        return sync.read_claim_links(root, make_config())

    def report(self, claims) -> dict:
        return sync.coverage_report(self.temp, make_config(**BF_KEYS), shopify=self.shopify, claims=claims)

    def test_the_version_read_is_the_member_core_s_own(self):
        import xb_member_benefits as mb

        self.assertEqual(sync.MEMBER_CORE_LEDGER_VERSION, mb.SCHEMA_VERSION)

    def test_an_unknown_member_core_ledger_version_is_refused(self):
        for version in (1, 3):
            with self.subTest(version=version):
                root = self.temp / f"core-v{version}"
                root.mkdir()
                make_member_core_ledger(root, claims=[(gid(30), "CLAIM30")])
                conn = sqlite3.connect(root / sync.MEMBER_CORE_LEDGER_FILE)
                conn.execute(f"PRAGMA user_version={version}")
                conn.close()
                with self.assertRaises(dl.DirectLocalError) as caught:
                    sync.read_claim_links(root, make_config())
                self.assertEqual(caught.exception.code, "member_core_ledger_version_unknown")

    def test_claims_hold_active_links_and_voided_pairs_apart(self):
        claims = self.core(claims=[(gid(31), "CLAIM31")], voided=[(gid(32), "CLAIM32")])
        self.assertEqual((dict(claims.by_gid), dict(claims.by_key)), ({gid(31): "claim31"}, {"claim31": gid(31)}))
        self.assertEqual(set(claims.voided), {(gid(32), "claim32")})
        self.assertEqual(repr(claims), "ClaimLinks()")

    def test_P1_a_customer_whose_only_claim_was_voided_follows_the_normal_rules(self):
        self.shopify.add(old_sign_up(40))
        claims = self.core(voided=[(gid(40), "ZQ" + local(41) + "X")])
        before = self.report(claims)
        self.assertEqual(before["shopify"]["classes"], {"claim_unlinked_not_linked": 1})
        self.assertEqual((before["shopify"]["needs_person"], before["ac2"]["classes"], before["complete"]), (1, {}, False))
        self.assertEqual(before["refs"], [{"ref": self.ledger.ref("c", gid(40)), "code": "claim_unlinked_not_linked"}])
        result = self.backfill(apply=True, claims=claims)
        self.assertNotIn("backfill_claim_linked", result["counts"])
        self.assertEqual(self.link_rows(), {gid(40): (sg(40), "created_in_ac2", "backfill_new_member_phone")})
        after = self.report(claims)
        self.assertEqual((after["shopify"]["classes"], after["complete"]), ({"linked": 1}, True))

    def test_P2_a_member_freed_by_an_unlink_links_to_its_real_owner(self):
        self.shopify.add(old_sign_up(42))
        self.member(sg(42), "Alpha Tester", plus(sg(42)))
        claims = self.core(voided=[(gid(99), sg(42))])
        result = self.backfill(apply=True, claims=claims)
        self.assertNotIn("backfill_member_linked_elsewhere", result["counts"])
        self.assertEqual(self.link_rows(), {gid(42): (sg(42), "matched", "backfill_member_no")})

    def test_P3_the_voided_pair_itself_is_held_for_a_person_never_linked(self):
        self.shopify.add(old_sign_up(44))
        self.member(sg(44), "Alpha Tester", plus(sg(44)))
        claims = self.core(voided=[(gid(44), sg(44))])
        dry = self.backfill(apply=False, claims=claims)
        self.assertEqual((dry["counts"].get("backfill_claim_pair_unlinked"), dry["counts"].get("backfill_would_link")), (1, None))
        result = self.backfill(apply=True, claims=claims)
        self.assertEqual((self.link_rows(), self.ac2.creates), ({}, []))
        self.assertEqual(result["counts"]["backfill_claim_pair_unlinked"], 1)
        self.assertEqual([(r["code"], r["member_no_masked"][-3:]) for r in result["refs"]], [("backfill_claim_pair_unlinked", sg(44)[-3:])])
        self.assertIn("backfill_claim_pair_unlinked", sync.BACKFILL_PERSON_CODES)
        self.assert_private(result)
        report = self.report(claims)
        self.assertEqual((report["shopify"]["classes"], report["complete"]), ({"claim_unlinked_not_linked": 1}, False))
        # Without the member core's view of it the same customer would link.
        self.assertEqual(self.backfill(apply=False)["counts"].get("backfill_would_link"), 1)

    def test_P3_a_voided_pair_is_held_before_the_member_is_created(self):
        self.shopify.add(old_sign_up(45))  # no AutoCount member holds the phone: the decision is a create
        claims = self.core(voided=[(gid(45), sg(45))])
        result = self.backfill(apply=True, claims=claims)
        self.assertEqual((self.ac2.creates, result["counts"].get("backfill_claim_pair_unlinked")), ([], 1))

    def test_P4_a_newer_active_claim_wins_and_the_voided_member_is_free(self):
        self.shopify.add(old_sign_up(46))
        self.shopify.add(old_sign_up(47))
        self.member(sg(47), "Alpha Tester", plus(sg(47)))
        claims = self.core(claims=[(gid(46), sg(46))], voided=[(gid(46), sg(47))])
        self.assertEqual(dict(claims.by_gid), {gid(46): sg(46)})
        result = self.backfill(apply=True, claims=claims)
        self.assertEqual(result["counts"].get("backfill_claim_linked"), 1)  # customer 46: its active claim
        self.assertEqual(self.link_rows(), {gid(47): (sg(47), "matched", "backfill_member_no")})  # member sg(47) to its owner
        report = self.report(claims)
        self.assertEqual(report["shopify"]["classes"], {"linked": 1, "linked_claim_only": 1})
        self.assertEqual(report["ac2"]["classes"], {"linked_claim_only": 1, "linked_sync_only": 1})
        self.assertTrue(report["complete"])

    def test_a_pair_only_one_ledger_undid_is_not_linked(self):
        """#268 row 154: coverage gives the member core's own answer, and a person decides."""

        for apart in ("in the member core", "in the sync"):
            with self.subTest(apart):
                self.setUp()
                self.shopify.add(old_sign_up(49))
                pair = gid(49), sync.member_no_key(sg(49))
                with self.ledger.tx() as conn:
                    self.ledger.add_link(conn, gid(49), sg(49), "matched", "test")
                claims = sync.ClaimLinks(dict([pair]), {pair[1]: pair[0]})
                self.assertEqual(self.report(claims)["ac2"]["classes"], {"linked_both": 1})
                if apart == "in the sync":
                    self.ledger.mark_undo_readers_ready()
                    sync.undo_link_pair(self.ledger, claims=claims, customer_ref=self.ledger.ref("c", pair[0]), member_ref=self.ledger.ref("m", pair[1]),
                                        apply=True)
                else:
                    claims = sync.ClaimLinks({}, {}, {pair: "2026-12-01T00:00:00Z"})
                report = self.report(claims)
                self.assertEqual((report["shopify"]["classes"], report["ac2"]["classes"], report["complete"]), ({"claim_unlinked_not_linked": 1}, {}, False))

    def test_a_voided_member_is_never_counted_as_linked_on_the_member_side(self):
        claims = self.core(voided=[(gid(48), "CLAIM48")])
        report = self.report(claims)
        self.assertEqual((report["ac2"]["linked_members_total"], report["ac2"]["classes"]), (0, {}))

    def test_the_cli_stops_on_an_unknown_version_before_any_decision(self):
        refused = dl.DirectLocalError("member_core_ledger_version_unknown")
        cli = BackfillCliTests("test_coverage_opens_no_lock_and_no_autocount_session")
        cli.setUp()
        self.addCleanup(cli.doCleanups)
        with mock.patch.object(sync, "_state_root", return_value=self.temp), mock.patch.object(sync, "SyncLedger"), \
                mock.patch.object(sync, "load_claim_links", side_effect=refused), \
                mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("no decision")):
            code, out = cli.main(["backfill-registrations"])
        self.assertEqual((code, out.get("code")), (2, "member_core_ledger_version_unknown"))
        with mock.patch.object(sync.dl, "validate_state_root", return_value=self.temp), mock.patch.object(sync.dl, "verify_private_state"), \
                mock.patch.object(sync, "load_claim_links", side_effect=refused), \
                mock.patch.object(sync, "build_read_only_shopify", side_effect=AssertionError("no read")):
            code, out = cli.main(["coverage"])
        self.assertEqual((code, out.get("code")), (2, "member_core_ledger_version_unknown"))


class BackfillOtherPhoneBoundaryTests(BackfillTestCase):
    """G2 recheck 1 test gaps H01, H02, H04 (the other-phone rule) and H12
    (it is the backfill's only)."""

    def decide(self, item, members):
        return sync.decide_backfill(item, sync.phone_member_no(item.phone)[0], members)

    def test_H01_the_exact_member_s_own_phone_decides_whatever_else_holds_the_phone(self):
        item = old_sign_up(50)
        exact = sync.Ac2Member(sg(50), "SOMEONE ELSE", plus(sg(51)))
        other = sync.Ac2Member("TILL50", "Alpha Tester", plus(sg(50)))  # a second member holding the phone
        for members in ([exact, other], [other, exact]):
            with self.subTest(first=members[0].member_no):
                self.assertEqual(self.decide(item, members), sync.Decision("HOLD", "backfill_member_no_phone_differs", sg(50)))

    def test_H02_the_same_name_with_another_phone_is_still_held(self):
        item = old_sign_up(52)  # Alpha Tester
        self.assertEqual(self.decide(item, [sync.Ac2Member(sg(52), "Alpha Tester", plus(sg(53)))]).code, "backfill_member_no_phone_differs")

    def test_H04_a_foreign_number_ending_in_the_same_eight_digits_is_another_number(self):
        item = old_sign_up(54)
        self.assertEqual(self.decide(item, [sync.Ac2Member(sg(54), "SOMEONE ELSE", "+852" + local(54))]).code, "backfill_member_no_phone_differs")


class LiveRuleOtherPhoneTests(GoLiveTestCase):
    """H12: the 15-minute run keeps its exact-MemberNo rule."""

    def test_H12_the_live_rule_still_links_a_member_made_in_the_window_with_another_phone(self):
        self.now = T0 + timedelta(hours=1)
        self.signup(56)
        self.run_sync("shopify_to_ac2")
        self.ac2.add(sync.Ac2Member(sg(56), "SOMEONE ELSE", plus(sg(57)), created_at=T0 + timedelta(minutes=4)))
        self.now = T0 + timedelta(hours=3)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), self.ac2.creates), ({gid(56): sg(56)}, []))
        self.assertEqual(result["counts"]["memberno_and_created_time_match"], 1)


class VoidedPairFollowUpTests(BackfillTestCase):
    """#155 BF1 G2 recheck 2 LATER 1: tests T5 (M04), T6 (M15, M19) and
    T7 (M06), before the first applied backfill call. Tests only."""

    def core(self, *, claims=(), voided=()) -> sync.ClaimLinks:
        root = self.temp / "core"
        root.mkdir()
        make_member_core_ledger(root, claims=claims, voided=voided)
        return sync.read_claim_links(root, make_config())

    def test_T5_a_voided_pair_whose_member_no_is_not_its_key_is_held_never_linked(self):
        # 60: a MemberNo with letters, linked by phone and name.
        # 61: a MemberNo with a leading space, linked by exact MemberNo.
        self.shopify.add(old_sign_up(60))
        self.shopify.add(old_sign_up(61))
        self.member("TILL60", "Alpha Tester", plus(sg(60)))
        self.member(" " + sg(61), "Alpha Tester", plus(sg(61)))
        self.assertNotEqual(sync.member_no_key("TILL60"), "TILL60")
        self.assertNotEqual(sync.member_no_key(" " + sg(61)), " " + sg(61))
        # Without the member core's view of them both customers would link.
        self.assertEqual(self.backfill(apply=False)["counts"].get("backfill_would_link"), 2)
        claims = self.core(voided=[(gid(60), "TILL60"), (gid(61), " " + sg(61))])
        dry = self.backfill(apply=False, claims=claims)
        self.assertEqual((dry["counts"].get("backfill_claim_pair_unlinked"), dry["counts"].get("backfill_would_link")), (2, None))
        result = self.backfill(apply=True, claims=claims)
        self.assertEqual(result["counts"].get("backfill_claim_pair_unlinked"), 2)
        self.assertEqual((self.link_rows(), self.ac2.creates), ({}, []))
        self.assertEqual(sorted(r["code"] for r in result["refs"]), ["backfill_claim_pair_unlinked"] * 2)
        self.assert_private(result)

    def test_T6_a_legacy_only_customer_whose_only_claim_was_voided_keeps_coverage_incomplete(self):
        self.shopify.add(old_sign_up(62, tags=("member-legacy",)))  # no member-mg
        claims = self.core(voided=[(gid(62), "CLAIM62")])
        report = sync.coverage_report(self.temp, make_config(**BF_KEYS), shopify=self.shopify, claims=claims)
        self.assertEqual(report["shopify"]["classes"], {"claim_unlinked_not_linked": 1})
        self.assertFalse(report["complete"])

    def test_T7_the_real_owner_later_in_the_same_call_still_links_after_a_pair_hold(self):
        # 63 (earlier) and 64 (later) share a phone and a name; staff unlinked 63 and TILL63.
        self.shopify.add(old_sign_up(63, first="Bravo", last="Owner", phone=plus(sg(63))))
        self.shopify.add(old_sign_up(64, first="Bravo", last="Owner", phone=plus(sg(63)), made=BF_OLD + timedelta(minutes=1)))
        self.member("TILL63", "Bravo Owner", plus(sg(63)))
        claims = self.core(voided=[(gid(63), "TILL63")])
        result = self.backfill(apply=True, claims=claims)
        self.assertEqual(result["counts"].get("backfill_claim_pair_unlinked"), 1)
        self.assertNotIn("backfill_member_linked_elsewhere", result["counts"])
        self.assertEqual(set(self.link_rows()), {gid(64)})
        self.assertEqual(self.link_rows()[gid(64)][0], "TILL63")


# ======================================================================================
# #155 slice BF2a: AutoCount members -> Shopify (design 2.13 T1-T11). Fakes only;
# fake MemberNos "BF2..." and fake phones/emails (example.com).
# ======================================================================================

BF2_KEYS = {"backfill_members_enabled": True}
SGT_TZ = timezone(timedelta(hours=8))


# An online account that fits nobody: Shopify never answers with an empty list.
NOBODY = customer(998, first="Zulu", last="Nobody", phone=None, tags=())


class Bf2Ac2(FakeAc2):
    """FakeAc2 plus the sync-member-scan page read (keyset, page bound)."""

    def __init__(self):
        super().__init__()
        self.scans: list[str] = []
        self.scan_error = False

    @staticmethod
    def order(member: sync.Ac2Member):
        return (member.member_no.strip().casefold(), member.member_no)

    def member_scan(self, after):
        self.scans.append(after)
        if self.scan_error:
            raise dl.BridgeError("bridge_read_timeout")
        # The pinned scan SQL has only the day of CreatedTime; the lookup has the time.
        rows = sorted((replace(m, created_at=None, created_day=m.created_at.astimezone(sync.SGT).date() if m.created_at else None) for m in self.members),
                      key=self.order)
        if after:
            rows = [m for m in rows if self.order(m) > (after.strip().casefold(), after)]
        return rows[:sync.BF2_SCAN_PAGE]


def ac2m(member_no: str, name: str | None = "Alpha Tester", phone: str | None = None, email: str | None = None, dob: str | None = None, *,
         member_type: str | None = "MEMBER", active: str | None = "T", expiry: str | None = "2099-12-31", no_shopify: bool | None = False) -> sync.Ac2Member:
    # #268 PR-A (H7): a test MEMBER has a readable expiry unless a test says otherwise.
    return sync.Ac2Member(member_no, name, phone, email, dob, member_type=member_type, is_active=active, expiry_date=expiry, no_shopify=no_shopify)


class Bf2TestCase(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.ac2 = Bf2Ac2()
        self.shopify.add(NOBODY)

    def today(self) -> str:
        return self.now.astimezone(SGT_TZ).strftime("%Y-%m-%d")

    def add(self, *args, **kwargs) -> sync.Ac2Member:
        member = ac2m(*args, **kwargs)
        self.ac2.add(member)
        return member

    def shop(self, n: int, *, first="Alpha", last="Tester", phone="sg", email=None) -> sync.ShopifyCustomer:
        return self.shopify.add(customer(n, first=first, last=last, phone=phone, email=email, tags=()))

    def bf2(self, *, apply: bool = False, max_creates: int = 5, claims=None, **overrides) -> dict:
        settings = {**BF2_KEYS, **overrides}
        return self.engine(**settings).backfill_members(apply=apply, max_creates=max_creates, claims=claims)

    def link_rows(self) -> dict:
        return {row[1]: (row[0], row[2], row[3]) for row in self.ledger.conn.execute("SELECT customer_gid, member_no, origin, code FROM links")}

    def codes_for(self, result: dict, member_no: str) -> list[str]:
        ref = self.ledger.ref("m", sync.member_no_key(member_no))
        return [r["code"] for r in result["refs"] if r["ref"] == ref]

    def dump(self) -> dict:
        tables = [row[0] for row in self.ledger.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        return {name: sorted(tuple(row) for row in self.ledger.conn.execute(f"SELECT * FROM {name}")) for name in tables}

    def assert_private(self, value) -> None:
        text = json.dumps(value)
        for word in ("Alpha", "Tester", "Bravo", "Charlie", "example.com", "gid://shopify/Customer", "XB-NO-SHOPIFY"):
            self.assertNotIn(word, text)
        for n in range(1, 100):
            self.assertNotIn(local(n), text)
        self.assertIsNone(re.search(r"BF2[A-Z]*[0-9]{2,}", text))  # no full fake MemberNo
        self.assertIsNone(re.search(r"(?<![0-9a-f])bf2[a-z]*[0-9]{2,}(?![0-9a-f])", text))  # nor its key (fix round 1, G2 X22)
        self.assertIsNone(re.search(r"(?<![0-9a-f])7000[0-9]{2}(?![0-9a-f])", text))


class Bf2ScopeTests(unittest.TestCase):
    """T1 scope edges (design 2.2), pure."""

    TODAY = "2026-11-13"

    def code(self, **kwargs):
        return sync.member_scope_code(ac2m("BF2S01", **kwargs), ("MEMBER", "GUEST"), self.TODAY)

    def test_types(self):
        self.assertIsNone(self.code(member_type="MEMBER"))
        self.assertIsNone(self.code(member_type="GUEST"))
        self.assertIsNone(self.code(member_type=" GUEST "))  # trimmed
        for kind in ("Default", "REGISTERED", "member", "", None):
            with self.subTest(kind=kind):
                self.assertEqual(self.code(member_type=kind), "bf2_out_of_scope_type")  # unknown fails closed

    def test_active_flag(self):
        for flag in ("F", "", None, "t", "Y"):
            with self.subTest(flag=flag):
                self.assertEqual(self.code(active=flag), "bf2_out_of_scope_inactive")

    def test_expiry_edges(self):
        for expiry in (None, "", " ", self.TODAY, "2026-11-14", "2099-12-31", "1900-01-01", "2000-12-31"):
            with self.subTest(expiry=expiry):
                self.assertIsNone(self.code(expiry=expiry))
        for expiry in ("2026-11-12", "2001-01-01", "2020-06-30", "13/11/2026", "2026-11", "x"):
            with self.subTest(expiry=expiry):
                self.assertEqual(self.code(expiry=expiry), "bf2_out_of_scope_expired")

    def test_config_member_types(self):
        self.assertEqual(make_config().shopify_create_member_types, ("MEMBER", "GUEST"))
        self.assertEqual(make_config(shopify_create_member_types=["REGISTERED"]).shopify_create_member_types, ("REGISTERED",))
        for bad in ([], ["MEMBER", "MEMBER"], ["BAD TYPE"], "MEMBER", [1], None, ["X"] * 11):
            with self.subTest(bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(shopify_create_member_types=bad)
            self.assertEqual(caught.exception.code, "sync_config_shopify_create_member_types_invalid")


class Bf2PrecheckTests(Bf2TestCase):
    """T1 design 2.3.1, rows A1-A9 (before any Shopify read)."""

    def test_A1_already_linked_is_counted_without_a_ref(self):
        self.add("BF2A01", phone=plus(sg(1)), email=em(1))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(1), "BF2A01", "matched", "test")
        result = self.bf2()
        self.assertEqual(result["counts"], {"bf2_already_linked": 1})
        self.assertEqual(result["refs"], [])
        self.assertEqual(self.shopify.email_reads, [])

    def test_A2_active_claim_link_is_counted_without_a_ref(self):
        self.add("BF2A02", phone=plus(sg(2)), email=em(2))
        claims = sync.ClaimLinks({gid(2): "bf2a02"}, {"bf2a02": gid(2)})
        result = self.bf2(claims=claims)
        self.assertEqual((result["counts"], result["refs"]), ({"bf2_claim_linked": 1}, []))

    def test_A3_open_write_is_held_never_resent(self):
        for n, state in ((3, "INTENT"), (4, "UNCERTAIN"), (5, "DONE")):
            self.add(f"BF2A0{n}", phone=plus(sg(n)), email=em(n))
            with self.ledger.tx() as conn:
                conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) VALUES (?, 'ac2_to_shopify', ?, ?, ?, ?, ?)",
                             (f"write-{n}", f"BF2A0{n}", f"bf2a0{n}", state, dl.ts(self.now), dl.ts(self.now)))
        result = self.bf2(apply=True)
        self.assertEqual(result["counts"]["bf2_member_held_by_open_write"], 3)
        self.assertEqual(self.shopify.created, [])

    def test_A4_out_of_scope_classes_are_counts_only(self):
        self.add("BF2A06", phone=plus(sg(6)), email=em(6), member_type="Default")
        self.add("BF2A07", phone=plus(sg(7)), email=em(7), active="F")
        self.add("BF2A08", phone=plus(sg(8)), email=em(8), expiry="2025-01-01")
        self.add("BF2A09", phone=plus(sg(9)), email=em(9), member_type=None)
        result = self.bf2(apply=True)
        self.assertEqual(result["counts"], {"bf2_out_of_scope_type": 2, "bf2_out_of_scope_inactive": 1, "bf2_out_of_scope_expired": 1})
        self.assertEqual((result["refs"], self.shopify.created, self.shopify.email_reads), ([], [], []))

    def test_A4_expiry_today_is_in_scope_and_yesterday_is_not(self):
        today = self.today()
        yesterday = (self.now.astimezone(SGT_TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
        self.add("BF2A10", phone=plus(sg(10)), email=em(10), expiry=today)
        self.add("BF2A11", phone=plus(sg(11)), email=em(11), expiry=yesterday)
        result = self.bf2()
        self.assertEqual(result["counts"].get("bf2_would_create"), 1)
        self.assertEqual(self.codes_for(result, "BF2A10"), ["bf2_would_create"])
        self.assertEqual(result["counts"].get("bf2_out_of_scope_expired"), 1)

    def test_A5_no_contact_is_an_exception_with_a_ref(self):
        self.add("BF2A12", phone=None, email=None)
        self.add("BF2A13", phone="123", email="not an email")
        result = self.bf2()
        self.assertEqual(result["counts"]["bf2_no_contact"], 2)
        self.assertEqual(result["counts"]["bf2_email_unusable"], 1)
        self.assertEqual(self.codes_for(result, "BF2A12"), ["bf2_no_contact"])

    def test_A6_email_shared_in_autocount_after_trim_and_casefold(self):
        self.add("BF2A14", phone=plus(sg(14)), email="Same@Example.com")
        self.add("BF2A15", phone=plus(sg(15)), email=" same@example.COM ")
        result = self.bf2()
        self.assertEqual(result["counts"], {"bf2_email_shared_in_ac2": 2})
        self.assertEqual(self.shopify.email_reads, [])

    def test_A7_phone_shared_by_mobile_or_member_no_or_embedded_digits(self):
        self.add("BF2A16", phone=plus(sg(16)), email=em(16))
        self.add("BF2A17", "Other Person", phone=local(16), email=em(17))  # MobilePhone, local form
        self.add("BF2A18", phone=plus(sg(18)), email=em(18))
        self.add("X" + local(18), "Other Person", phone=None, email=em(19))  # embedded 8 digits (no phone of its own)
        result = self.bf2()
        self.assertEqual(result["counts"].get("bf2_phone_shared_in_ac2"), 3)
        self.assertEqual(self.codes_for(result, "BF2A18"), ["bf2_phone_shared_in_ac2"])
        self.assertEqual(self.codes_for(result, "X" + local(18)), ["bf2_would_create"])

    def test_A8_both_forms_of_the_number_are_member_nos(self):
        self.add(sg(20), phone=None, email=em(20))
        self.add(local(20), "Other Person", phone=None, email=em(21))
        result = self.bf2()
        self.assertEqual(result["counts"], {"bf2_memberno_conflict": 2})

    def test_A8_two_member_nos_with_the_same_key(self):
        self.add("BF2A22", phone=plus(sg(22)), email=em(22))
        self.add(" bf2a22", "Other Person", phone=plus(sg(23)), email=em(23))
        self.assertEqual(self.bf2()["counts"], {"bf2_memberno_conflict": 2})

    def test_A9_name_blank_or_not_carried(self):
        for n, name in ((24, ""), (25, "   "), (26, "Alpha\x01Tester"), (27, "A" * 256), (28, None), (29, "--")):
            self.add(f"BF2A{n}", name, phone=plus(sg(n)), email=em(n))
        result = self.bf2()
        self.assertEqual(result["counts"], {"bf2_no_name": 6})

    def test_population_adds_up_to_the_members_scanned(self):
        self.add("BF2P01", phone=plus(sg(30)), email=em(30))
        self.add("BF2P02", phone=None, email=None)
        self.add("BF2P03", phone=plus(sg(31)), email=em(31), member_type="Default")
        self.add("BF2P04", phone=plus(sg(32)), email=em(32))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(32), "BF2P04", "matched", "test")
        population = self.bf2()["population"]
        self.assertEqual(population, {"scanned": 4, "bf2_needs_lookup": 1, "bf2_no_contact": 1, "bf2_out_of_scope_type": 1, "bf2_already_linked": 1})
        self.assertEqual(sum(v for k, v in population.items() if k != "scanned"), population["scanned"])


class Bf2DecisionTests(Bf2TestCase):
    """T1 design 2.3.2: the matching rule (row 85), then D1-D6."""

    def test_a_sure_pair_is_left_for_the_morning_look(self):
        self.add("BF2B06", "MARY ANN TESTER", phone=local(6), email=em(6))
        self.shop(6, first="Mary", last="Tester")
        self.add("BF2C04", phone=None, email=" M15@Example.COM ")
        self.shop(15, phone=None, email="m15@example.com")
        self.add("BF2D05", phone=plus(sg(25)), email=em(25), no_shopify=True)  # said no to an online account, and has one
        self.shop(25)
        for apply in (False, True):
            result = self.bf2(apply=apply)
            self.assertEqual((result["counts"], result["refs"], result["complete"]), ({"bf2_left_for_morning_look": 3}, [], True))
        self.assertEqual((self.link_rows(), self.shopify.created), ({}, []))

    def test_D1_phone_only_is_never_created_and_counted_without_a_ref(self):
        self.add("BF2D01", phone=plus(sg(21)), email=None)
        self.add("BF2D02", phone=plus(sg(22)), email="no mail")
        result = self.bf2(apply=True)
        self.assertEqual(result["counts"]["bf2_phone_only_not_created"], 2)
        self.assertEqual((result["refs"], self.shopify.created, self.shopify.email_reads), ([], [], []))

    def test_D2_declined_member_is_never_created(self):
        self.add("BF2D03", phone=plus(sg(23)), email=em(23), no_shopify=True)
        self.add("BF2D04", phone=plus(sg(24)), email=em(24), no_shopify=None)  # the row did not say: never created
        result = self.bf2(apply=True)
        self.assertEqual(result["counts"]["bf2_declined_not_created"], 2)
        self.assertEqual(self.codes_for(result, "BF2D03"), ["bf2_declined_not_created"])
        self.assertEqual(self.shopify.created, [])

    def test_D4_create_with_the_exact_input_and_the_backfill_tag(self):
        self.add("BF2D07 ", "Alpha Tester", phone=local(27), email=" Alpha.T@Example.com ", dob="1990-03-15")
        dry = self.bf2()
        self.assertEqual((dry["counts"], self.shopify.created), ({"bf2_would_create": 1}, []))
        result = self.bf2(apply=True, birthday_month_metafield={"namespace": "membership", "key": "birthday_month", "type": "single_line_text_field"})
        self.assertEqual(self.shopify.created, [{
            "firstName": "Alpha Tester", "email": "Alpha.T@Example.com", "phone": plus(sg(27)), "tags": ["ac2-member", "ac2-backfill"],
            "metafields": [
                {"namespace": "custom", "key": "ac2_member_no", "type": "single_line_text_field", "value": "BF2D07"},
                {"namespace": "membership", "key": "birthday_month", "type": "single_line_text_field", "value": "March"},
            ],
        }])
        new_gid = list(self.shopify.customers)[-1]
        self.assertEqual(self.link_rows(), {"BF2D07 ": (new_gid, "created_in_shopify", "bf2_created")})
        self.assertEqual((result["counts"]["bf2_created"], result["counts"]["shopify_customer_created"], result["writes"]), (1, 1, 1))
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM writes").fetchall()[0][:], ("DONE", "created"))
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM ac2_pending").fetchone()[0], 0)  # S6 rows untouched
        self.assert_private(result)

    def test_D4_email_only_member_is_created_without_a_phone(self):
        self.add("BF2D08", phone=None, email=em(28))
        self.bf2(apply=True)
        self.assertNotIn("phone", self.shopify.created[0])
        self.assertEqual(self.shopify.created[0]["email"], em(28))

    def test_D5_rejected_create_stops_the_call_and_holds(self):
        self.add("BF2D09", phone=plus(sg(29)), email=em(29))
        self.add("BF2D10", phone=plus(sg(30)), email=em(30))
        self.shopify.create_mode = "rejected"
        result = self.bf2(apply=True)
        self.assertEqual((result["stopped"], result["complete"]), ("bf2_create_rejected", False))
        self.assertEqual(self.codes_for(result, "BF2D09"), ["shopify_create_rejected", "bf2_create_rejected"])
        self.assertEqual(self.codes_for(result, "BF2D10"), [])  # never reached
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM writes").fetchall()[0][:], ("REJECTED", "shopify_user_errors_other"))
        self.assertIsNone(self.ledger.watermark(sync.BF2_CURSORS[True]))  # cursor before the member

    def test_D6_uncertain_create_stops_and_is_never_resent(self):
        self.add("BF2D11", phone=plus(sg(31)), email=em(31))
        self.shopify.create_mode = "uncertain"
        result = self.bf2(apply=True)
        self.assertEqual(result["stopped"], "bf2_create_uncertain")
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")
        self.shopify.create_mode = "ok"
        again = self.bf2(apply=True)  # under 60 minutes: stays uncertain and the member is held
        self.assertEqual(self.codes_for(again, "BF2D11"), ["uncertain_write_unresolved", "bf2_member_held_by_open_write"])
        self.assertEqual(self.shopify.created, [])


class Bf2CreateInputTests(unittest.TestCase):
    """T2 design 2.4."""

    NUMBER = {"namespace": "custom", "key": "ac2_member_no", "type": "single_line_text_field"}
    TEXT = {"namespace": "membership", "key": "birthday_month", "type": "single_line_text_field"}
    INTEGER = {"namespace": "custom", "key": "birthday_month", "type": "number_integer"}

    def build(self, **kwargs):
        args = {"name": "Alpha Tester", "email": em(1), "phone_digits": sg(1), "member_no": " BF2I01 ", "dob": "1990-07-04",
                "tags": ["ac2-member"], "member_no_field": self.NUMBER, "birthday_field": self.TEXT}
        args.update(kwargs)
        return sync.build_customer_input(**args)

    def test_exact_keys_and_values(self):
        value = self.build()
        self.assertEqual(set(value), {"firstName", "email", "phone", "tags", "metafields"})
        self.assertLessEqual(set(value), sync.CUSTOMER_INPUT_KEYS)
        self.assertEqual(sync.CUSTOMER_INPUT_KEYS, frozenset({"firstName", "phone", "email", "tags", "metafields"}))
        self.assertEqual(value["metafields"][0]["value"], "BF2I01")  # trimmed
        self.assertEqual(value["phone"], plus(sg(1)))

    def test_email_is_required(self):
        for bad in (None, "", " ", "no-at-sign", "a@b", "a b@example.com", "a@b@example.com", "x" * 250 + "@example.com"):
            with self.subTest(email=bad), self.assertRaises(dl.DirectLocalError) as caught:
                self.build(email=bad)
            self.assertEqual(caught.exception.code, "shopify_customer_input_invalid")

    def test_phone_left_out_for_an_email_only_member(self):
        self.assertNotIn("phone", self.build(phone_digits=None))

    def test_month_name_for_every_month_and_number_for_integer(self):
        for month in range(1, 13):
            dob = f"1990-{month:02d}-15"
            with self.subTest(month=month):
                self.assertEqual(self.build(dob=dob)["metafields"][1]["value"], sync.MONTH_NAMES[month - 1])
                self.assertEqual(self.build(dob=dob, birthday_field=self.INTEGER)["metafields"][1]["value"], str(month))
        self.assertEqual(sync.MONTH_NAMES[0], "January")
        self.assertEqual(sync.MONTH_NAMES[11], "December")
        self.assertEqual(len(set(sync.MONTH_NAMES)), 12)

    def test_no_birthday_without_a_usable_dob(self):
        for dob in (None, "", "1990-13-01", "1990-00-10", "15/07/1990", 7):
            with self.subTest(dob=dob):
                self.assertEqual(len(self.build(dob=dob)["metafields"]), 1)

    def test_backfill_tag_only_in_backfill_mode_and_refused_tags(self):
        self.assertEqual(self.build(tags=["ac2-member", "ac2-member"])["tags"], ["ac2-member"])
        for bad in ("member", "Member-MG", "member-legacy", "member-qualified", "member-bday-month", " member", "XB Member", "newsletter", "Prospect",
                    "shopify-forms", "Shopify-Forms-x", "membership"):
            with self.subTest(tag=bad), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(shopify_create_tags=["ac2-member", bad])
            self.assertEqual(caught.exception.code, "sync_config_shopify_create_tags_invalid")
        for good in ("ac2-member", "vip", "xb-members-list", "ac2-backfill"):
            self.assertEqual(make_config(shopify_create_tags=[good]).shopify_create_tags, (good,))

    def test_forbidden_keys_are_refused_before_any_send(self):
        sent = []
        client = sync.SyncShopifyClient(create_enabled=True, shop_domain=DOMAIN, api_version="2026-07",
                                        token_provider=direct.StaticTokenProvider("shpat_synthetic_token_value_0001"),
                                        transport=lambda *a, **k: sent.append(a), sleep=lambda s: None)
        base = {"firstName": "Alpha", "email": em(1), "tags": []}
        for key in ("emailMarketingConsent", "smsMarketingConsent", "whatsAppMarketingConsent", "note", "locale", "addresses", "taxExempt",
                    "taxExemptions", "multipassIdentifier", "lastName", "id"):
            with self.subTest(key=key), self.assertRaises(dl.DirectLocalError) as caught:
                client.create_customer({**base, key: "x"})
            self.assertEqual(caught.exception.code, "shopify_customer_input_invalid")
        with self.assertRaises(dl.DirectLocalError):
            client.create_customer({"firstName": "Alpha", "tags": []})  # no email
        self.assertEqual(sent, [])

    def test_the_one_mutation_has_no_invite_or_other_write(self):
        source = (ROOT / "directlocal" / "xb_member_sync.py").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r'"""mutation ', source)), 1)
        self.assertNotRegex(source, r"customerSendAccountInviteEmail|customerUpdate|customerDelete|tagsAdd|metafieldsSet|Consent\s*\(")

    def test_user_errors_are_classified_by_field_only(self):
        for errors, code in (([{"field": ["email"], "message": "taken"}], "shopify_user_errors_email"),
                             ([{"field": ["input", "phone"], "message": "x"}], "shopify_user_errors_phone"),
                             ([{"field": ["metafields", "1", "value"], "message": "x"}], "shopify_user_errors_metafield"),
                             ([{"field": None, "message": "x"}], "shopify_user_errors_other"), ([], "shopify_user_errors_other"), ("x", "shopify_user_errors_other")):
            with self.subTest(code=code):
                self.assertEqual(sync.classify_user_errors(errors), code)


class Bf2S6Tests(SyncTestCase):
    """T3 design 2.3.3: every new or changed S6 line (the live 15-minute run)."""

    def setUp(self):
        super().setUp()
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark

    def walk_in(self, member_no, name="Alpha Tester", phone=None, email=None, **scope):
        member = ac2m(member_no, name, phone, email, **scope) if scope else sync.Ac2Member(member_no, name, phone, email)
        self.ac2.add(member, log=True)

    def pending(self, member_no):
        return self.ledger.conn.execute("SELECT state, code FROM ac2_pending WHERE member_no = ?", (member_no,)).fetchone()[:]

    def test_out_of_scope_is_skipped(self):
        self.walk_in("TILLS1", phone=local(1), email=em(1), member_type="Default", active="T")
        self.walk_in("TILLS2", phone=local(2), email=em(2), member_type="MEMBER", active="F")
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"]["ac2_member_out_of_scope"], 2)
        self.assertEqual((self.pending("TILLS1"), self.shopify.created), (("SKIPPED", "ac2_member_out_of_scope"), []))

    def test_phone_only_member_is_not_created(self):
        self.walk_in("TILLS3", phone=local(3))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((result["counts"]["ac2_member_phone_only_not_created"], self.shopify.created), (1, []))
        self.assertEqual(self.pending("TILLS3"), ("SKIPPED", "ac2_member_phone_only_not_created"))

    def test_email_only_member_is_created_without_a_phone_and_only_the_live_tag(self):
        self.walk_in("TILLS4", email=em(4))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.shopify.created[0]["tags"], ["ac2-member"])
        self.assertNotIn("phone", self.shopify.created[0])
        self.assertEqual((result["counts"]["shopify_customer_created"], result["alerts"]), (1, []))
        self.assertEqual(self.pending("TILLS4"), ("DONE", "shopify_customer_created"))

    def test_email_on_one_customer_with_the_same_name_links(self):
        self.shopify.add(customer(5, phone=None, email=em(5), tags=()))
        self.walk_in("TILLS5", email=" " + em(5).upper())
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.links(), {gid(5): "TILLS5"})
        self.assertEqual(self.ledger.conn.execute("SELECT origin, code FROM links").fetchone()[:], ("matched", "linked_existing_shopify_customer_by_email"))
        self.assertEqual((result["counts"]["linked_existing_shopify_customer_by_email"], self.shopify.created), (1, []))

    def test_email_on_a_customer_with_another_name_or_phone_is_skipped(self):
        self.shopify.add(customer(6, first="Bravo", last="Other", phone=None, email=em(6), tags=()))
        self.shopify.add(customer(8, email=em(7), tags=()))  # same name, another phone
        self.walk_in("TILLS6", email=em(6))
        self.walk_in("TILLS7", phone=local(7), email=em(7))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"]["ac2_email_on_other_customer"], 2)
        self.assertEqual((self.links(), self.shopify.created, result["alerts"]), ({}, [], []))

    def test_email_shared_with_another_autocount_member_is_skipped(self):
        self.ac2.add(sync.Ac2Member("OLD09", "Other Person", None, em(9)))
        self.walk_in("TILLS9", phone=local(9), email=em(9).upper())
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((result["counts"]["ac2_email_shared_in_ac2"], self.shopify.created), (1, []))
        self.assertEqual(self.shopify.email_reads, [])

    def test_declined_member_is_not_created(self):
        self.walk_in("TILLS10", phone=local(10), email=em(10), member_type="MEMBER", active="T", no_shopify=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((result["counts"]["ac2_member_declined_not_created"], self.shopify.created), (1, []))
        self.assertEqual(self.pending("TILLS10"), ("SKIPPED", "ac2_member_declined_not_created"))  # never waits for the switch
        self.assertEqual(self.run_sync("ac2_to_shopify", shopify_create_enabled=False)["counts"], {})

    def test_with_creates_off_only_a_real_candidate_waits(self):
        self.walk_in("TILLS11", phone=local(11), email=em(11))
        self.walk_in("TILLS12", phone=local(12))
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(self.pending("TILLS11"), ("PENDING", "would_create"))
        self.assertEqual(self.pending("TILLS12"), ("SKIPPED", "ac2_member_phone_only_not_created"))
        self.assertEqual((result["counts"]["shopify_create_disabled"], result["writes"]), (1, 0))

    def test_new_s6_codes_are_counts_never_alerts(self):
        self.shopify.add(customer(13, first="Bravo", tags=()))
        self.walk_in("TILLS13", phone=local(13), email=em(13))
        self.walk_in("TILLS14", phone=local(14))
        self.walk_in("TILLS15", member_type="Default", active="T", email=em(15))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["alerts"], [])
        self.assert_no_pii(result)


class Bf2IdempotenceTests(Bf2TestCase):
    """T4 design 2.8."""

    def test_intent_is_written_before_the_send_with_the_identity_digest(self):
        self.add("BF2I01", phone=plus(sg(1)), email=em(1))
        seen = []
        original = self.shopify.create_customer

        def create(customer_input):
            seen.append(self.ledger.conn.execute("SELECT state, intent_digest FROM writes").fetchall())
            return original(customer_input)

        self.shopify.create_customer = create
        self.bf2(apply=True)
        state, digest = seen[0][0]
        self.assertEqual(state, "INTENT")
        self.assertEqual(digest, self.ledger.customer_identity_digest("Alpha Tester", em(1), sg(1)))

    def make_uncertain(self, n=2, **member):
        self.add(f"BF2I0{n}", phone=plus(sg(n)), email=em(n), **member)
        self.shopify.create_mode = "uncertain"
        self.assertEqual(self.bf2(apply=True)["stopped"], "bf2_create_uncertain")
        self.shopify.create_mode = "ok"

    def test_found_with_the_same_identity_links(self):
        self.make_uncertain()
        self.shopify.add(customer(2, email=em(2).upper(), tags=()))  # it had been made after all
        result = self.bf2(apply=True)
        self.assertEqual(self.link_rows(), {"BF2I02": (gid(2), "created_in_shopify", "uncertain_write_found")})
        self.assertEqual(result["counts"]["uncertain_write_resolved_linked"], 1)
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM writes").fetchone()[:], ("RESOLVED", "uncertain_write_found"))
        self.assertEqual(self.shopify.created, [])

    def test_found_with_another_identity_stays_uncertain(self):
        self.make_uncertain()
        self.shopify.add(customer(3, first="Bravo", last="Other", phone=None, email=em(2), tags=()))
        result = self.bf2(apply=True)
        self.assertEqual(result["counts"]["uncertain_write_identity_mismatch"], 1)
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")
        self.assertEqual(self.link_rows(), {})

    def test_not_found_waits_sixty_minutes_then_settles_for_the_next_call_only(self):
        self.make_uncertain()
        self.now += timedelta(minutes=59, seconds=59)
        early = self.bf2(apply=True)
        self.assertEqual(early["counts"]["uncertain_write_unresolved"], 1)
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")
        self.now += timedelta(seconds=1)
        settled = self.bf2(apply=True)
        self.assertEqual(settled["counts"]["uncertain_write_settled_not_found"], 1)
        self.assertEqual(self.codes_for(settled, "BF2I02")[-1], "bf2_member_linked_elsewhere")  # D3: not in the same call
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM writes").fetchone()[:], ("RESOLVED", "uncertain_write_settled_not_found"))
        self.assertEqual(self.shopify.created, [])
        later = self.bf2(apply=True)
        self.assertEqual((later["counts"]["bf2_created"], len(self.shopify.created)), (1, 1))

    def test_a_retry_after_a_wrong_settle_is_refused_by_email_uniqueness(self):
        self.make_uncertain()
        self.now += timedelta(hours=2)
        self.bf2(apply=True)  # settled
        self.shopify.create_mode = "rejected"  # Shopify: the email is already taken
        result = self.bf2(apply=True)
        self.assertEqual(result["stopped"], "bf2_create_rejected")
        self.assertEqual(self.shopify.created, [])

    def test_a_row_without_a_digest_is_never_linked(self):
        self.add("BF2I04", phone=plus(sg(4)), email=em(4))
        self.shopify.add(customer(4, email=em(4), tags=()))
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) VALUES "
                         "('write-old', 'ac2_to_shopify', 'BF2I04', 'bf2i04', 'UNCERTAIN', ?, ?)", (dl.ts(self.now - timedelta(days=1)),) * 2)
        result = self.bf2(apply=True)
        self.assertEqual(result["counts"]["uncertain_write_identity_unverifiable"], 1)
        self.assertEqual(self.link_rows(), {})

    def test_a_crashed_intent_becomes_uncertain_in_the_live_run(self):
        self.add("BF2I05", phone=plus(sg(5)), email=em(5))
        engine = self.engine(**BF2_KEYS)
        engine._intent("ac2_to_shopify", "BF2I05", None, self.ledger.customer_identity_digest("Alpha Tester", em(5), sg(5)))
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")
        self.assertEqual(self.bf2(apply=True)["counts"].get("bf2_created"), None)

    def test_found_with_the_same_identity_but_linked_elsewhere_stays_uncertain(self):
        self.make_uncertain()
        self.shopify.add(customer(2, email=em(2), tags=()))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(2), "OTHER02", "matched", "test")
        result = self.bf2(apply=True)
        self.assertEqual(result["counts"]["uncertain_write_unresolved"], 1)
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")
        self.assertNotIn("BF2I02", self.link_rows())

    def test_the_create_refuses_a_missing_email_before_anything_is_written(self):
        # Defence in depth: the callers never pass a member without an email.
        engine = self.engine(**BF2_KEYS)
        member = ac2m("BF2I08", phone=plus(sg(8)), email=None)
        self.assertEqual(engine._create_in_shopify(member, sg(8), None, "bf2i08", "m-x", backfill=True), "invalid")
        self.assertEqual(engine._create_in_shopify(member, sg(8), "not an email", "bf2i08", "m-x"), "invalid")
        self.assertEqual((self.shopify.created, engine.summary.writes), ([], 0))
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0], 0)
        self.assertEqual(engine.summary.counts["shopify_customer_input_invalid"], 2)

    def test_a_second_call_never_creates_twice(self):
        self.add("BF2I06", phone=plus(sg(6)), email=em(6))
        self.bf2(apply=True)
        self.bf2(apply=True)
        self.assertEqual(len(self.shopify.created), 1)

    def test_live_run_settles_an_s6_create_and_requeues_it_for_the_next_run_only(self):
        self.run_sync("ac2_to_shopify")
        self.ac2.add(sync.Ac2Member("TILLI7", "Alpha Tester", local(7), em(7)), log=True)
        self.shopify.create_mode = "uncertain"
        self.run_sync("ac2_to_shopify")
        self.shopify.create_mode = "ok"
        self.now += timedelta(minutes=61)
        settled = self.run_sync("ac2_to_shopify")
        self.assertEqual((settled["counts"]["uncertain_write_settled_not_found"], self.shopify.created), (1, []))
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM ac2_pending").fetchone()[:], ("PENDING", "uncertain_write_settled"))
        self.run_sync("ac2_to_shopify")
        self.assertEqual(len(self.shopify.created), 1)


class Bf2SwitchCapTests(Bf2TestCase):
    """T5 switches, caps, stop files, operator stops."""

    def test_apply_needs_both_switches_in_the_engine(self):
        self.add("BF2W01", phone=plus(sg(1)), email=em(1))
        for overrides, code in (({"backfill_members_enabled": False}, "backfill_members_disabled"), ({"shopify_create_enabled": False}, "shopify_create_disabled")):
            with self.subTest(code=code), self.assertRaises(dl.DirectLocalError) as caught:
                self.bf2(apply=True, **overrides)
            self.assertEqual(caught.exception.code, code)
        self.assertEqual((self.ac2.scans, self.shopify.created), ([], []))
        self.assertEqual(self.bf2(backfill_members_enabled=False, shopify_create_enabled=False)["mode"], "dry_run")  # a dry run needs neither

    def test_the_create_switch_is_checked_again_at_the_create(self):
        # Defence in depth behind the refusal before login: a backfill call
        # whose config has creates off never sends, even with apply set.
        self.add("BF2W30", phone=plus(sg(30)), email=em(30))
        engine = self.engine(**BF2_KEYS, shopify_create_enabled=False)
        member = self.ac2.members[-1]
        self.assertEqual(engine._bf2_one(member, [], apply=True, creates=0, max_creates=1), "shopify_create_disabled")
        self.assertEqual((self.shopify.created, self.ledger.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0]), ([], 0))

    def test_max_bounds(self):
        for bad in (0, 6, -1, True, "1"):
            with self.subTest(max=bad), self.assertRaises(dl.DirectLocalError) as caught:
                self.engine(**BF2_KEYS).backfill_members(apply=False, max_creates=bad)
            self.assertEqual(caught.exception.code, "backfill_members_max_invalid")
        with self.assertRaises(dl.DirectLocalError):
            self.bf2(max_creates=3, max_writes_per_run=2)

    def test_max_per_call(self):
        for n in range(1, 5):
            self.add(f"BF2W0{n}", phone=plus(sg(11 * n)), email=em(n))
        result = self.bf2(apply=True, max_creates=2)
        self.assertEqual((len(self.shopify.created), result["stopped"]), (2, "backfill_max_reached"))
        self.assertEqual(self.ledger.watermark(sync.BF2_CURSORS[True]), "bf2w02")
        self.bf2(apply=True, max_creates=5)
        self.assertEqual(len(self.shopify.created), 4)

    def test_hour_cap(self):
        self.add("BF2W05", phone=plus(sg(5)), email=em(5))
        with self.ledger.tx() as conn:
            for i in range(sync.RUNS_PER_HOUR * 5):
                conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) VALUES (?, 'shopify_to_ac2', ?, ?, 'DONE', ?, ?)",
                             (f"write-h{i}", f"H{i}", f"h{i}", dl.ts(self.now - timedelta(minutes=59)), dl.ts(self.now)))
        result = self.bf2(apply=True)
        self.assertEqual((result["stopped"], self.shopify.created), ("backfill_hour_cap_reached", []))
        self.now += timedelta(minutes=2)
        self.assertEqual(len(self.bf2(apply=True) and self.shopify.created), 1)

    def test_both_stop_files_stop_before_the_next_member(self):
        self.add("BF2W06", phone=plus(sg(6)), email=em(6))
        for name in (sync.STOP_FILE, sync.BF2_STOP_FILE):
            with self.subTest(name=name):
                (self.temp / name).write_text("", encoding="utf-8")
                result = self.bf2(apply=True)
                self.assertEqual((result["stopped"], self.shopify.created), ("stop_file_present", []))
                (self.temp / name).unlink()
        self.bf2(apply=True)
        self.assertEqual(len(self.shopify.created), 1)

    def test_lookup_budget(self):
        for n in range(1, 4):
            self.add(f"BF2W1{n}", phone=plus(sg(11 * n)), email=em(n))
        result = self.bf2(backfill_members_lookups_per_call=2)
        self.assertEqual((result["stopped"], result["counts"]["bf2_would_create"]), ("backfill_lookup_budget_reached", 2))
        self.assertEqual(self.ledger.watermark(sync.BF2_CURSORS[False]), "bf2w12")
        for bad in (0, 201, "5", True):
            with self.subTest(bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(backfill_members_lookups_per_call=bad)
            self.assertEqual(caught.exception.code, "sync_config_backfill_members_lookups_per_call_invalid")

    def test_read_failures_stop_for_an_operator(self):
        self.add("BF2W07", phone=plus(sg(7)), email=em(7))
        self.ac2.scan_error = True
        self.assertEqual(self.bf2(apply=True)["stopped"], "bf2_read_incomplete")
        self.ac2.scan_error = False
        self.shopify.email_read_error = True
        result = self.bf2(apply=True)
        self.assertEqual((result["stopped"], self.shopify.created), ("bf2_read_incomplete", []))
        self.assertIsNone(self.ledger.watermark(sync.BF2_CURSORS[True]))

    def test_scan_pages_and_a_list_too_long_for_the_bound(self):
        with mock.patch.object(sync, "BF2_SCAN_PAGE", 2):
            for n in range(1, 6):
                self.add(f"BF2W2{n}", phone=None, email=None)
            self.assertEqual(self.bf2()["population"]["scanned"], 5)
            self.assertEqual(self.ac2.scans, ["", "BF2W22", "BF2W24"])
            with mock.patch.object(sync, "BF2_SCAN_MAX_PAGES", 2):
                self.assertEqual(self.bf2()["stopped"], "bf2_read_incomplete")

    def cli(self, *args, config=None):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps(config_value(**(config or {}))), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = sync.main(["backfill-members", "--config", str(path), *args])
        return code, json.loads(out.getvalue())

    def test_cli_refuses_before_any_login_read_or_lock(self):
        with mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")), \
                mock.patch.object(sync, "SyncLedger", side_effect=AssertionError("lock")), \
                mock.patch.object(sync, "load_claim_links", side_effect=AssertionError("read")):
            for args, config, code in (
                (["--apply"], {"shopify_create_enabled": True}, "backfill_members_disabled"),
                (["--apply"], {"backfill_members_enabled": True}, "shopify_create_disabled"),
                (["--max", "0"], {}, "backfill_members_max_invalid"),
                (["--max", "6"], {}, "backfill_members_max_invalid"),
            ):
                with self.subTest(code=code):
                    self.assertEqual(self.cli(*args, config=config), (2, {"status": "refused", "code": code}))

    def test_cli_exit_codes_and_dry_run_never_writes_to_shopify(self):
        engine = mock.MagicMock()
        engine.shopify.create_enabled = True
        for stopped, exit_code in (("bf2_create_uncertain", 3), ("bf2_create_rejected", 3), ("bf2_read_incomplete", 3), ("stop_file_present", 0),
                                   ("backfill_max_reached", 0), (None, 0), ("bf2_created_consent_unexpected", 3)):  # last: #268 PR-A C1
            engine.backfill_members.return_value = {"stopped": stopped}
            with self.subTest(stopped=stopped), mock.patch.object(sync, "build_real_engine", return_value=engine), \
                    mock.patch.object(sync, "SyncLedger"), mock.patch.object(sync, "_state_root", return_value=self.temp), \
                    mock.patch.object(sync, "load_claim_links", return_value=None):
                self.assertEqual(self.cli()[0], exit_code)
        self.assertFalse(engine.shopify.create_enabled)  # dry run: the one mutation switched off


class Bf2DryRunAndCursorTests(Bf2TestCase):
    """T6."""

    def test_dry_run_writes_nothing_but_its_cursor(self):
        for n in range(1, 5):
            self.add(f"BF2R0{n}", phone=plus(sg(11 * n)), email=em(n))
        self.shop(22)
        before = self.dump()
        result = self.bf2(backfill_members_lookups_per_call=2)
        after = self.dump()
        self.assertEqual({k: v for k, v in before.items() if k != "watermarks"}, {k: v for k, v in after.items() if k != "watermarks"})
        self.assertEqual([row[0] for row in after["watermarks"] if row not in before["watermarks"]], [sync.BF2_CURSORS[False]])
        self.assertEqual((result["counts"]["bf2_left_for_morning_look"], result["counts"]["bf2_would_create"]), (1, 2))
        self.assertEqual(self.shopify.created, [])

    def test_resumable_by_member_no_key_with_a_leading_space_and_mixed_case(self):
        for no in (" bf2r10", "BF2R11", "bf2R12", "BF2r13"):
            self.add(no, phone=None, email=em(int(no.strip()[-2:])))
        first = self.bf2(backfill_members_lookups_per_call=2)
        self.assertEqual((first["stopped"], self.ledger.watermark(sync.BF2_CURSORS[False])), ("backfill_lookup_budget_reached", "bf2r11"))
        self.assertEqual(first["population"]["scanned"], 4)
        second = self.bf2(backfill_members_lookups_per_call=2)
        self.assertEqual((second["complete"], second["counts"]["bf2_would_create"], second["population"]), (True, 2, {}))
        self.assertIsNone(self.ledger.watermark(sync.BF2_CURSORS[False]))  # a finished pass clears it
        self.assertIsNone(self.ledger.watermark(sync.BF2_DONE_MARK))  # done mark only on apply
        self.assertIsNone(self.ledger.watermark(sync.BF2_CURSORS[True]))  # the apply cursor never moves in a dry run

    def test_apply_pass_sets_the_done_mark_and_stores_its_run(self):
        self.add("BF2R20", phone=None, email=em(20))
        result = self.bf2(apply=True)
        self.assertTrue(result["complete"])
        self.assertIsNotNone(self.ledger.watermark(sync.BF2_DONE_MARK))
        run_id, summary = self.ledger.conn.execute("SELECT run_id, summary FROM runs").fetchone()
        self.assertTrue(run_id.startswith("bf2-"))
        stored = json.loads(summary)
        self.assertEqual((stored["kind"], stored["alerts"]), ("backfill_members", []))
        self.assert_private(stored)
        self.assertEqual(self.bf2()["mode"], "dry_run")
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 1)  # a dry run stores no run


class Bf2LedgerTests(Bf2TestCase):
    """T7: schema 3 unchanged; coverage does not read bf2- runs as BF1."""

    def test_schema_version_and_tables_unchanged(self):
        self.assertEqual(sync.SCHEMA_VERSION, 3)
        self.assertEqual(self.ledger.conn.execute("PRAGMA user_version").fetchone()[0], 3)
        tables = {row[0] for row in self.ledger.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual(tables, {"meta", "links", "writes", "changelog_seen", "watermarks", "member_snapshots", "ac2_pending", "shopify_pending", "runs"})

    def test_coverage_ignores_bf2_runs(self):
        self.shopify.add(customer(1, tags=("member-mg",), registered=CUTOVER - timedelta(days=30)))
        ref = self.ledger.ref("c", gid(1))
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, started_at, finished_at, summary) VALUES ('bf2-x', ?, ?, ?)",
                         (dl.ts(self.now), dl.ts(self.now), json.dumps({"kind": "backfill_registrations", "refs": [{"ref": ref, "code": "backfill_no_name"}]})))
        report = sync.coverage_report(self.temp, make_config(), shopify=self.shopify, claims=None)
        self.assertEqual(report["shopify"]["classes"], {"gap": 1})


class Bf2PrivacyTests(Bf2TestCase):
    """T9: every output and stored summary: codes, counts, keyed refs and
    masked MemberNos only; the email only in request variables."""

    def test_every_class_output_is_private(self):
        self.add("BF2V01", phone=plus(sg(1)), email=em(1))  # create
        self.add("BF2V02", phone=plus(sg(2)), email=em(2))  # link
        self.add("BF2V03", phone=plus(sg(3)), email=em(3))  # other name
        self.add("BF2V04", phone=None, email=None)  # no contact
        self.add("BF2V05", phone=plus(sg(5)), email=em(5), no_shopify=True)  # declined
        self.shop(2)
        self.shop(3, first="Bravo", last="Other")
        for apply in (False, True):
            result = self.bf2(apply=apply)
            self.assert_private(result)
            masked = [r["member_no_masked"] for r in result["refs"] if "member_no_masked" in r]
            self.assertTrue(masked and all(re.fullmatch(r"\*{3,}[0-9V]{3}", m) for m in masked))
        for (summary,) in self.ledger.conn.execute("SELECT summary FROM runs"):
            self.assert_private(json.loads(summary))
        text = json.dumps(self.dump())
        for n in (1, 2, 3, 5):
            self.assertNotIn(em(n), text)  # the ledger never keeps an email
        self.assertNotIn("XB-NO-SHOPIFY", (ROOT / "directlocal" / "xb_member_sync.py").read_text(encoding="utf-8").split("class SyncLedger")[1])

    def test_repr_never_renders_member_data(self):
        self.assertEqual(repr(ac2m("BF2V09", phone=plus(sg(9)), email=em(9))), "Ac2Member()")
        self.assertEqual(repr(sync.Bf2Index([ac2m("BF2V09")])), "Bf2Index()")


class Bf2Fix1EmailTests(Bf2TestCase):
    """Fix round 1, G2 B1: an email the bridge would refuse (any character
    outside printable ASCII) is no usable email everywhere; the live run
    (S6) never raises on it, with creates off and on."""

    ODD = ("é", "＿", "​", "﻿", "\x01", "\x7f")

    @staticmethod
    def odd(n: int, ch: str, where: str = "local") -> str:
        return f"m{n:02d}{ch}x@example.com" if where == "local" else f"m{n:02d}@exa{ch}mple.com"

    def strict_ac2(self) -> None:
        """The fake AutoCount refuses as the real bridge does (G2 probe P1)."""

        real = self.ac2.lookup

        def lookup(phone_digits, member_nos, *, email=None):
            if email is not None and any(not "\x21" <= ch <= "\x7e" for ch in email):
                raise dl.BridgeError("bridge_read_failed:phone_keys_invalid")
            return real(phone_digits, member_nos, email=email)

        self.ac2.lookup = lookup

    def test_usable_email_is_printable_ascii_only(self):
        for ch in self.ODD:
            for where in ("local", "domain"):
                with self.subTest(ch=ascii(ch), where=where):
                    self.assertIsNone(sync.usable_email(self.odd(1, ch, where)))
                    self.assertIsNone(sync.email_key(self.odd(1, ch, where)))
        for good in ("a.b+c_d'e@example.com", "M01@Example.com", "  m01@example.com  "):
            with self.subTest(good=good):
                self.assertEqual(sync.usable_email(good), good.strip())
        # #268 row 150: only the characters a domain can hold, as Shopify asks.
        for domain in ("sub.exa-mple.com", "3m.example.com", "x.example.co", "a--b.example.com"):
            self.assertEqual(sync.usable_email("m_01@" + domain), "m_01@" + domain)
        for domain in ("my_shop.example.com", "example.c_m", "exam+ple.com", "example!.com", "-example.com", "example-.com", "example.com-", "example..com",
                       ".example.com", "example.com.", "exa'mple.com", "[127.0.0.1]", "example,com.sg", "example"):
            with self.subTest(domain=domain):
                self.assertIsNone(sync.usable_email("m01@" + domain))
                self.assertIsNone(sync.email_key("m01@" + domain))
        # BF2b (G2 LATER 7): only spaces are trimmed (the bridge's LTRIM/RTRIM);
        # a tab or line break around the email makes it unusable (fail closed).
        for bad in (" \tm01@example.com\n", "m01@example.com\t", "\nm01@example.com", "m01@example.com\r\n"):
            with self.subTest(bad=ascii(bad)):
                self.assertIsNone(sync.usable_email(bad))

    def s6_odd_members(self, creates: bool) -> dict:
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.strict_ac2()
        for i, ch in enumerate(self.ODD):
            for member in (ac2m(f"TILLO{i}P", phone=local(40 + i), email=self.odd(40 + i, ch)), ac2m(f"TILLO{i}N", email=self.odd(50 + i, ch))):
                self.ac2.add(member)
                self.ac2.log_insert(replace(member, email_address=None))  # S6 reads the email from sync-lookup, not the XML
        self.ac2.add(ac2m("TILLOK", email=em(60)), log=True)  # queued behind them: still reached
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=creates)
        self.assertEqual(self.shopify.email_reads, [em(60)])  # never an odd email: only the good member is read
        return result

    def assert_odd_rows_skipped(self, result: dict) -> None:
        rows = {r[0]: (r[1], r[2]) for r in self.ledger.conn.execute("SELECT member_no, state, code FROM ac2_pending")}
        for i in range(len(self.ODD)):
            self.assertEqual(rows[f"TILLO{i}P"], ("SKIPPED", "ac2_member_phone_only_not_created"))
            self.assertEqual(rows[f"TILLO{i}N"], ("SKIPPED", "ac2_member_without_phone"))
        self.assertEqual((result["counts"]["ac2_member_phone_only_not_created"], result["counts"]["ac2_member_without_phone"]), (6, 6))
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM runs WHERE finished_at IS NULL").fetchone()[0], 0)
        self.assertEqual(result["alerts"], [])
        return rows

    def test_s6_odd_email_is_skipped_never_raises_creates_off(self):
        result = self.s6_odd_members(creates=False)
        rows = self.assert_odd_rows_skipped(result)
        self.assertEqual(rows["TILLOK"], ("PENDING", "would_create"))

    def test_s6_odd_email_is_skipped_never_raises_creates_on(self):
        result = self.s6_odd_members(creates=True)
        rows = self.assert_odd_rows_skipped(result)
        self.assertEqual(rows["TILLOK"], ("DONE", "shopify_customer_created"))
        self.assertEqual([c["email"] for c in self.shopify.created], [em(60)])

    def test_backfill_odd_email_is_counted_never_read_or_created(self):
        for i, ch in enumerate(self.ODD):
            self.add(f"BF2E{i}P", phone=plus(sg(40 + i)), email=self.odd(40 + i, ch))
            self.add(f"BF2E{i}N", phone=None, email=self.odd(50 + i, ch))
        for apply in (False, True):
            with self.subTest(apply=apply):
                self.ledger.conn.execute("DELETE FROM watermarks")
                self.ledger.conn.commit()
                result = self.bf2(apply=apply)
                self.assertEqual(result["counts"]["bf2_email_unusable"], 12)
                self.assertEqual(result["counts"], {"bf2_email_unusable": 12, "bf2_email_stray_sign": 12})  # row 124: staff see every one
                self.assertEqual(self.codes_for(result, "BF2E0P") + self.codes_for(result, "BF2E0N"), ["bf2_email_stray_sign"] * 2)
                self.assertEqual((self.shopify.email_reads, self.shopify.created), ([], []))

    def test_create_and_both_reads_refuse_an_odd_email_before_any_send(self):
        sent = []
        client = sync.SyncShopifyClient(create_enabled=True, shop_domain=DOMAIN, api_version="2026-07",
                                        token_provider=direct.StaticTokenProvider("shpat_synthetic_token_value_0001"),
                                        transport=lambda *a: sent.append(a), sleep=lambda s: None)
        bridge = sync.SyncBridgeClient(["powershell.exe", "-NoProfile", "-File", "never-run.ps1"], autocount_book="AED_TESTINGAPI",
                                       claims=self.temp / "claims.json", deadline_seconds=60)
        for ch in self.ODD:
            email = self.odd(1, ch)
            with self.subTest(ch=ascii(ch)):
                with self.assertRaises(dl.DirectLocalError) as caught:
                    sync.build_customer_input(name="Alpha Tester", email=email, phone_digits=sg(1), member_no="BF2E01", dob=None, tags=["ac2-member"],
                                              member_no_field=Bf2CreateInputTests.NUMBER, birthday_field=Bf2CreateInputTests.TEXT)
                self.assertEqual(caught.exception.code, "shopify_customer_input_invalid")
                with self.assertRaises(dl.DirectLocalError):
                    client.create_customer({"firstName": "Alpha Tester", "email": email, "tags": ["ac2-member"]})
                with self.assertRaises(dl.DirectLocalError) as caught:
                    client.find_by_email(email)
                self.assertEqual(caught.exception.code, "email_lookup_input_invalid")
                with self.assertRaises(dl.DirectLocalError) as caught:
                    bridge.lookup(None, [], email=email)
                self.assertEqual(caught.exception.code, "sync_lookup_request_invalid")
        self.assertEqual(sent, [])

    def test_settle_read_skips_an_odd_email(self):
        self.add("BF2E20", phone=plus(sg(20)), email=em(20))
        self.shopify.create_mode = "uncertain"
        self.bf2(apply=True)
        self.shopify.create_mode = "ok"
        self.ac2.members = [ac2m("BF2E20", phone=plus(sg(20)), email=self.odd(20, "​"))]
        self.now += timedelta(hours=2)
        self.shopify.email_reads.clear()
        result = self.bf2(apply=True)
        self.assertEqual(result["counts"].get("uncertain_write_unresolved"), 1)
        self.assertEqual(self.shopify.email_reads, [])
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")


class Bf2Fix1SurvivorTests(Bf2TestCase):
    """Fix round 1, G2 B2 (SP1-SP4) and LATER 1 (SP5-SP8): the G2's probes
    as tests, each failing under its surviving mutant."""

    def test_hour_cap_counts_the_backfills_own_creates(self):  # SP1, BF1x-G04
        self.add("BF2S01", phone=plus(sg(1)), email=em(1))
        with self.ledger.tx() as conn:
            for i in range(sync.RUNS_PER_HOUR * 5):
                conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) VALUES (?, 'ac2_to_shopify', ?, ?, 'DONE', ?, ?)",
                             (f"write-s{i}", f"S{i}", f"s{i}", dl.ts(self.now - timedelta(minutes=30)), dl.ts(self.now)))
        result = self.bf2(apply=True)
        self.assertEqual((result["stopped"], self.shopify.created), ("backfill_hour_cap_reached", []))

    def test_s6_never_creates_a_member_whose_flag_is_unknown(self):  # SP2, X03
        self.run_sync("ac2_to_shopify")
        self.ac2.add(ac2m("TILLS2", email=em(2), no_shopify=None), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.shopify.created, result["counts"].get("ac2_member_declined_not_created")), ([], 1))

    def test_dry_run_never_settles_or_links_an_uncertain_create(self):  # SP3, X14
        self.add("BF2S03", phone=plus(sg(3)), email=em(3))
        self.add("BF2S04", phone=plus(sg(4)), email=em(4))
        self.shopify.create_mode = "uncertain"
        self.bf2(apply=True, max_creates=2)
        self.shopify.create_mode = "ok"
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes WHERE state = 'UNCERTAIN'").fetchone()[0], 1)
        self.shopify.add(customer(3, email=em(3), tags=()))  # the uncertain create had landed
        self.now += timedelta(hours=2)
        before = self.dump()
        result = self.bf2(apply=False)
        after = self.dump()
        after["watermarks"] = before["watermarks"] = []  # the dry-run cursor may move
        self.assertEqual(after, before)
        self.assertNotIn("uncertain_write_resolved_linked", result["counts"])

    def test_output_never_holds_a_member_key_in_any_case(self):  # SP4, X22
        for n in range(1, 4):
            self.add(f"BF2S1{n}", phone=plus(sg(10 + n)), email=em(10 + n))
        result = self.bf2(backfill_members_lookups_per_call=2)
        self.assert_private(result)
        text = json.dumps(result).casefold()
        for n in range(1, 4):
            self.assertNotIn(f"bf2s1{n}", text)

    def test_s6_email_customer_linked_elsewhere_alerts_and_skips(self):  # SP5, X05
        self.run_sync("ac2_to_shopify")
        self.shopify.add(customer(5, phone=None, email=em(5), tags=()))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(5), "OTHER05", "created_in_ac2", "test")
        self.ac2.add(ac2m("TILLS5", email=em(5)), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertIn("possible_duplicate_member", result["alerts"])
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM ac2_pending").fetchone()[:], ("SKIPPED", "possible_duplicate_member"))

    def test_settle_with_the_same_name_and_email_but_another_phone_stays_uncertain(self):  # SP6, X13
        self.add("BF2S06", phone=plus(sg(6)), email=em(6))
        self.shopify.create_mode = "uncertain"
        self.bf2(apply=True)
        self.shopify.create_mode = "ok"
        self.shopify.add(customer(7, email=em(6), tags=()))  # same name and email, another phone
        result = self.bf2(apply=True)
        self.assertEqual(result["counts"].get("uncertain_write_identity_mismatch"), 1)
        self.assertEqual(self.link_rows(), {})

    def test_stop_file_is_not_a_finished_pass(self):  # SP7, BF1x-G18
        self.add("BF2S08", phone=plus(sg(8)), email=em(8))
        (self.temp / sync.BF2_STOP_FILE).write_text("", encoding="utf-8")
        result = self.bf2(apply=True)
        self.assertEqual((result["stopped"], result["complete"]), ("stop_file_present", False))
        self.assertIsNone(self.ledger.watermark(sync.BF2_DONE_MARK))

    def test_cli_refuses_max_above_the_configured_run_cap_before_login(self):  # SP8, BF1x-G07
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps(config_value(max_writes_per_run=1)), encoding="utf-8")
            out = io.StringIO()
            with mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")), \
                    mock.patch.object(sync, "SyncLedger", side_effect=AssertionError("lock")), redirect_stdout(out):
                code = sync.main(["backfill-members", "--config", str(path), "--max", "2"])
        self.assertEqual((code, json.loads(out.getvalue())), (2, {"status": "refused", "code": "backfill_members_max_invalid"}))


class Bf2Fix1OpenWriteTests(Bf2TestCase):
    """Fix round 1, G2 LATER 2: a found customer with an open Shopify -> AC2
    write (INTENT or UNCERTAIN) is never linked meanwhile, as initial-link
    and BF1: the S6 email path."""

    def open_write(self, n: int, state: str = "INTENT") -> None:
        engine = self.engine(**BF2_KEYS)
        write_id = engine._intent("shopify_to_ac2", f"SHOP{n:02d}", gid(n))
        if state != "INTENT":
            with self.ledger.tx() as conn:
                conn.execute("UPDATE writes SET state = ? WHERE write_id = ?", (state, write_id))

    def test_s6_email_path_holds_with_an_alert(self):
        # PR 550 fix round 1 (G2 M1): was a count. If the open create lands,
        # AutoCount holds two members for one person, so an operator must look.
        self.run_sync("ac2_to_shopify")
        self.shopify.add(customer(5, phone=None, email=em(5), tags=()))
        self.open_write(5, "UNCERTAIN")  # an INTENT would be a crashed run's, with its own alert
        self.ac2.add(ac2m("TILLH5", email=em(5)), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM ac2_pending").fetchone()[:], ("SKIPPED", "ac2_customer_held_by_open_write"))
        self.assertEqual((result["counts"]["ac2_customer_held_by_open_write"], result["alerts"], self.link_rows(), self.shopify.created),
                         (1, ["ac2_customer_held_by_open_write"], {}, []))

    def test_phone_and_name_path_holds_with_an_alert(self):
        # PR 550 fix round 1 (G2 M1, sibling): a member under another number
        # (a till number) with the sign-up's phone and name is never linked
        # while the sync's own create for that sign-up may still land.
        self.run_sync("ac2_to_shopify")
        self.shopify.add(customer(6, tags=()))
        self.open_write(6, "UNCERTAIN")
        self.ac2.add(ac2m("TILLH6", phone=local(6)), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM ac2_pending").fetchone()[:], ("SKIPPED", "ac2_customer_held_by_open_write"))
        self.assertEqual((result["alerts"], self.link_rows(), self.shopify.created), (["ac2_customer_held_by_open_write"], {}, []))


class Bf2BridgeRowTests(unittest.TestCase):
    """T8 (Python side): the decline flag is True only for 1 and False only
    for 0; anything else (absent, null, text, a boolean, 2) never creates."""

    def test_decline_flag_parsing(self):
        for value, expected in ((1, True), (0, False), (None, None), ("1", None), ("0", None), (True, None), (False, None), (2, None), (-1, None)):
            with self.subTest(value=value):
                self.assertIs(sync._member_from_row({"member_no": "BF2B01", "no_shopify": value}).no_shopify, expected)
        self.assertIsNone(sync._member_from_row({"member_no": "BF2B01"}).no_shopify)
        row = sync._member_from_row({"member_no": "BF2B01", "member_type": "GUEST", "is_active": "T", "expiry_date": "2027-01-31", "no_shopify": 0})
        self.assertEqual((row.member_type, row.is_active, row.expiry_date), ("GUEST", "T", "2027-01-31"))
        for bad in ({"member_no": 5}, {}, "x"):
            with self.assertRaises(dl.BridgeError):
                sync._member_from_row(bad)

    def test_scan_page_bound_and_cursor_checked_before_the_bridge(self):
        client = sync.SyncBridgeClient(["x"], autocount_book="AED_TESTINGAPI", claims=Path("."))
        client._read = mock.Mock(return_value={"members": [{"member_no": "A"}] * (sync.BF2_SCAN_PAGE + 1)})
        with self.assertRaises(dl.BridgeError):
            client.member_scan("")
        client._read = mock.Mock(side_effect=AssertionError("sent"))
        for bad in (None, "x" * 41, "A"):
            with self.assertRaises(dl.DirectLocalError):
                client.member_scan(bad)
        with self.assertRaises(dl.DirectLocalError):
            client.lookup(None, [], email="not an email")


class Bf2ShopifyClientTests(unittest.TestCase):
    """T11: customerByIdentifier, pinned and checked."""

    def client(self, responses, create_enabled=False):
        sent = []
        queue = list(responses)

        def transport(url, body, headers, timeout):
            sent.append(json.loads(body))
            return queue.pop(0)

        client = sync.SyncShopifyClient(create_enabled=create_enabled, shop_domain=DOMAIN, api_version="2026-07",
                                        token_provider=direct.StaticTokenProvider("shpat_synthetic_token_value_0001"), transport=transport, sleep=lambda s: None)
        return client, sent

    NODE = {"id": gid(1), "firstName": "Alpha", "lastName": "Tester", "defaultEmailAddress": {"emailAddress": "m01@example.com"}, "defaultPhoneNumber": None}

    def test_pinned_query_and_variables(self):
        self.assertIn(sync.EMAIL_LOOKUP_QUERY, sync.SYNC_READ_QUERIES)
        self.assertIn("customerByIdentifier(identifier: {emailAddress: $email})", sync.EMAIL_LOOKUP_QUERY)
        client, sent = self.client([_graphql({"customerByIdentifier": self.NODE})])
        found = client.find_by_email("  M01@Example.com ")
        self.assertEqual(found.gid, gid(1))
        self.assertEqual(sent[0]["query"], sync.EMAIL_LOOKUP_QUERY)
        self.assertEqual(sent[0]["variables"], {"email": "M01@Example.com"})

    def test_null_is_none_and_another_email_is_dropped(self):
        client, _ = self.client([_graphql({"customerByIdentifier": None}),
                                 _graphql({"customerByIdentifier": dict(self.NODE, defaultEmailAddress={"emailAddress": "other@example.com"})}),
                                 _graphql({"customerByIdentifier": dict(self.NODE, defaultEmailAddress=None)})])
        self.assertIsNone(client.find_by_email(em(1)))
        self.assertIsNone(client.find_by_email(em(1)))
        self.assertIsNone(client.find_by_email(em(1)))

    def test_errors_and_bad_input_are_read_failures(self):
        client, sent = self.client([_graphql(errors=[{"message": "x"}]), _graphql({})])
        with self.assertRaises(dl.DirectLocalError):
            client.find_by_email(em(1))
        with self.assertRaises(dl.DirectLocalError):
            client.find_by_email(em(1))
        with self.assertRaises(dl.DirectLocalError) as caught:
            client.find_by_email("not an email")
        self.assertEqual(caught.exception.code, "email_lookup_input_invalid")

    def test_the_poller_cannot_send_it(self):
        poller_client = direct.ShopifyDirectClient(shop_domain=DOMAIN, api_version="2026-07", token_provider=direct.StaticTokenProvider("shpat_synthetic_token_value_0001"), transport=lambda *a: None)
        with self.assertRaises(direct.ShopifyDirectError):
            poller_client.execute(sync.EMAIL_LOOKUP_QUERY, {})


class Bf2ConfigTests(unittest.TestCase):
    def test_new_keys_default_safe_and_are_printed_only_when_set(self):
        config = make_config()
        self.assertEqual((config.backfill_members_enabled, config.shopify_create_member_types, config.backfill_members_lookups_per_call),
                         (False, ("MEMBER", "GUEST"), 50))
        summary = config.summary()
        for key in ("backfill_members_enabled", "shopify_create_member_types", "backfill_members_lookups_per_call"):
            self.assertNotIn(key, summary)
        on = make_config(backfill_members_enabled=True, shopify_create_member_types=["MEMBER"], backfill_members_lookups_per_call=9).summary()
        self.assertEqual((on["backfill_members_enabled"], on["shopify_create_member_types"], on["backfill_members_lookups_per_call"]), (True, ["MEMBER"], 9))
        for bad in (1, "true", None):
            with self.assertRaises(dl.DirectLocalError) as caught:
                make_config(backfill_members_enabled=bad)
            self.assertEqual(caught.exception.code, "sync_config_backfill_members_enabled_invalid")

    def test_live_example_birthday_field_is_the_live_text_field(self):
        example = example_config("member_sync.live.example.json")
        self.assertEqual(example["birthday_month_metafield"], {"namespace": "membership", "key": "birthday_month", "type": "single_line_text_field"})
        self.assertNotIn("backfill_members_enabled", example)  # not needed in the live config
        self.assertEqual(sync._CONFIG_DEFAULTS["birthday_month_metafield"], {"namespace": "custom", "key": "birthday_month", "type": "number_integer"})


# --------------------------------------------------------------------------------------------
# #155 slice BF2b (fake data only)
# --------------------------------------------------------------------------------------------

BF2B_CAPS = {"backfill_members_max_per_call": 8, "backfill_members_max_per_hour": 12}


def _insert_writes(ledger, count: int, at: datetime, prefix: str = "w") -> None:
    with ledger.tx() as conn:
        for i in range(count):
            conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) VALUES (?, 'shopify_to_ac2', ?, ?, 'DONE', ?, ?)",
                         (f"write-{prefix}{i}", f"H{prefix}{i}", f"h{prefix}{i}", dl.ts(at), dl.ts(at)))


class Bf2bConfigTests(unittest.TestCase):
    """BF2b design 2.7: the backfill's own caps (config)."""

    def test_caps_default_to_the_bf2a_caps_and_are_printed_only_when_set(self):
        config = make_config(max_writes_per_run=3)
        self.assertEqual((config.backfill_members_max_per_call, config.backfill_members_max_per_hour), (None, None))
        self.assertEqual((config.backfill_members_call_cap, config.backfill_members_hour_cap), (3, sync.RUNS_PER_HOUR * 3))
        self.assertEqual(sync.RUNS_PER_HOUR, 4)
        self.assertNotIn("backfill_members_max_per_call", config.summary())
        self.assertNotIn("backfill_members_max_per_hour", config.summary())
        self.assertEqual(make_config(max_writes_per_run=3, backfill_members_max_per_call=None, backfill_members_max_per_hour=None).summary(), config.summary())
        on = make_config(max_writes_per_run=3, **BF2B_CAPS)
        self.assertEqual((on.backfill_members_call_cap, on.backfill_members_hour_cap), (8, 12))
        self.assertEqual((on.summary()["backfill_members_max_per_call"], on.summary()["backfill_members_max_per_hour"]), (8, 12))
        self.assertEqual(make_config(backfill_members_max_per_call=25, backfill_members_max_per_hour=60).backfill_members_call_cap, 25)
        self.assertEqual(make_config(backfill_members_max_per_hour=1).backfill_members_hour_cap, 1)  # the per-call cap alone may stay null
        self.assertEqual(make_config(backfill_members_max_per_call=1).backfill_members_call_cap, 1)
        self.assertEqual(make_config(backfill_members_max_per_call=12, backfill_members_max_per_hour=12).backfill_members_call_cap, 12)

    def test_cap_bounds(self):
        for key, bad in (("backfill_members_max_per_call", 0), ("backfill_members_max_per_call", 26), ("backfill_members_max_per_call", True),
                         ("backfill_members_max_per_call", "5"), ("backfill_members_max_per_call", 5.0), ("backfill_members_max_per_hour", 0),
                         ("backfill_members_max_per_hour", 61), ("backfill_members_max_per_hour", False), ("backfill_members_max_per_hour", [60])):
            with self.subTest(key=key, bad=bad), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(**{key: bad})
            self.assertEqual(caught.exception.code, f"sync_config_{key}_invalid")
        with self.assertRaises(dl.DirectLocalError) as caught:
            make_config(backfill_members_max_per_call=13, backfill_members_max_per_hour=12)  # more a call than an hour
        self.assertEqual(caught.exception.code, "sync_config_backfill_members_max_per_call_invalid")

    def test_sync_example_carries_the_caps_at_null_and_the_live_example_never(self):
        example = example_config("member_sync.example.json")
        self.assertEqual((example["backfill_members_max_per_call"], example["backfill_members_max_per_hour"]), (None, None))
        live = example_config("member_sync.live.example.json")
        self.assertNotIn("backfill_members_max_per_call", live)
        self.assertNotIn("backfill_members_max_per_hour", live)


class Bf2bCapTests(Bf2TestCase):
    """BF2b design 2.7: the backfill's own caps in the engine and the CLI."""

    def members(self, count: int) -> None:
        for n in range(1, count + 1):
            self.add(f"BF2C{n:02d}", phone=plus(sg(11 * n)), email=em(n))

    def test_a_call_may_create_up_to_its_own_cap_above_max_writes_per_run(self):
        self.members(9)
        result = self.bf2(apply=True, max_creates=8, max_writes_per_run=5, **BF2B_CAPS)
        self.assertEqual((len(self.shopify.created), result["writes"], result["stopped"]), (8, 8, "backfill_max_reached"))
        self.assertEqual(result["counts"].get("max_writes_per_run_reached"), None)  # not the live run's budget

    def test_the_call_cap_bounds_max(self):
        for bad in (0, 9):
            with self.subTest(max=bad), self.assertRaises(dl.DirectLocalError) as caught:
                self.engine(**BF2_KEYS, **BF2B_CAPS).backfill_members(apply=False, max_creates=bad)
            self.assertEqual(caught.exception.code, "backfill_members_max_invalid")
        self.assertEqual(self.bf2(max_creates=8, **BF2B_CAPS)["mode"], "dry_run")
        with self.assertRaises(dl.DirectLocalError):
            self.bf2(max_creates=6)  # without the key: max_writes_per_run (5), as BF2a

    def test_the_call_cap_also_bounds_the_writes_of_one_call(self):
        # Defence in depth: the write budget of the call is its own cap, never more.
        self.members(4)
        engine = self.engine(**BF2_KEYS, **BF2B_CAPS)
        engine.summary.writes = 8
        self.assertEqual(engine._bf2_one(self.ac2.members[0], [], apply=True, creates=0, max_creates=8), "backfill_max_reached")
        self.assertEqual(self.shopify.created, [])
        self.assertNotIn("max_writes_per_run_reached", engine.summary.counts)  # stopped before the create path

    def test_the_spend_check_uses_the_call_cap_in_backfill_mode_only(self):
        engine = self.engine(**BF2_KEYS, max_writes_per_run=2, **BF2B_CAPS)
        engine.summary.writes = 2
        with self.assertRaises(sync.WriteRefused):
            engine._spend_write(True, "x")  # the live budget
        engine._spend_write(True, "x", 8)
        self.assertEqual(engine.summary.writes, 3)
        engine.summary.writes = 8
        with self.assertRaises(sync.WriteRefused):
            engine._spend_write(True, "x", 8)

    def test_own_hour_cap(self):
        self.members(1)
        _insert_writes(self.ledger, 12, self.now - timedelta(minutes=59))
        result = self.bf2(apply=True, **BF2B_CAPS)
        self.assertEqual((result["stopped"], self.shopify.created), ("backfill_hour_cap_reached", []))
        # Two minutes later those 12 are out of the 60 minutes; 11 newer writes leave room for one.
        self.now += timedelta(minutes=2)
        _insert_writes(self.ledger, 11, self.now - timedelta(minutes=30), prefix="b")
        self.assertEqual(self.bf2(apply=True, **BF2B_CAPS)["counts"]["bf2_created"], 1)
        self.assertEqual(len(self.shopify.created), 1)

    def test_own_hour_cap_above_the_bf2a_hour_cap(self):
        self.members(1)
        _insert_writes(self.ledger, 20, self.now - timedelta(minutes=30))
        self.assertEqual(self.bf2(apply=True)["stopped"], "backfill_hour_cap_reached")  # BF2a: 4 x 5
        result = self.bf2(apply=True, backfill_members_max_per_call=5, backfill_members_max_per_hour=21)
        self.assertEqual((result["counts"]["bf2_created"], len(self.shopify.created)), (1, 1))

    def cli(self, *args, config=None):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps(config_value(**(config or {}))), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = sync.main(["backfill-members", "--config", str(path), *args])
        return code, json.loads(out.getvalue())

    def test_cli_max_is_bounded_by_the_call_cap_before_any_login(self):
        with mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")), \
                mock.patch.object(sync, "SyncLedger", side_effect=AssertionError("lock")):
            self.assertEqual(self.cli("--max", "9", config=BF2B_CAPS), (2, {"status": "refused", "code": "backfill_members_max_invalid"}))
            self.assertEqual(self.cli("--max", "6"), (2, {"status": "refused", "code": "backfill_members_max_invalid"}))
        engine = mock.MagicMock()
        engine.backfill_members.return_value = {"stopped": None}
        with mock.patch.object(sync, "build_real_engine", return_value=engine), mock.patch.object(sync, "SyncLedger"), \
                mock.patch.object(sync, "_state_root", return_value=self.temp), mock.patch.object(sync, "load_claim_links", return_value=None):
            self.assertEqual(self.cli("--max", "8", config=BF2B_CAPS)[0], 0)
        self.assertEqual(engine.backfill_members.call_args.kwargs["max_creates"], 8)

    def test_s6_keeps_max_writes_per_run(self):
        self.run_sync("ac2_to_shopify")
        for n in range(1, 4):
            self.ac2.add(ac2m(f"TILLC{n}", phone=local(n), email=em(n)), log=True)
        result = self.run_sync("ac2_to_shopify", max_writes_per_run=2, **BF2B_CAPS)
        self.assertEqual((len(self.shopify.created), result["counts"]["max_writes_per_run_reached"]), (2, 1))


class Bf2bRejectedHoldTests(Bf2TestCase):
    """BF2b (G2 LATER 3): a rejected backfill create is held, not retried by every call."""

    def reject_with(self, field_class: str):
        def create(customer_input):
            raise sync.ShopifyCreateRejected("shopify_create_rejected", field_class)
        return create

    def test_held_after_the_first_rejection_until_the_details_change(self):
        self.add("BF2R01", phone=plus(sg(1)), email=em(1))
        self.add("BF2R02", phone=plus(sg(22)), email=em(2))
        real = self.shopify.create_customer
        self.shopify.create_customer = self.reject_with("shopify_user_errors_email")
        first = self.bf2(apply=True)
        self.assertEqual(first["stopped"], "bf2_create_rejected")  # the first rejection still stops (exit 3)
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM writes").fetchone()[:], ("REJECTED", "shopify_user_errors_email"))
        self.shopify.create_customer = real
        second = self.bf2(apply=True)
        self.assertEqual(self.codes_for(second, "BF2R01"), ["bf2_create_rejected_held"])
        self.assertEqual((second["counts"]["bf2_create_rejected_held"], second["counts"]["shopify_user_errors_email"]), (1, 1))
        self.assertEqual((second["stopped"], [c["email"] for c in self.shopify.created]), (None, [em(2)]))  # the call goes on
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes WHERE member_no = 'BF2R01'").fetchone()[0], 1)  # never re-sent
        self.assert_private(second)
        # Staff fix the email in AutoCount: the hold no longer applies, the next call tries once more.
        self.ac2.members[0] = replace(self.ac2.members[0], email_address=em(51))
        third = self.bf2(apply=True)
        self.assertEqual([c["email"] for c in self.shopify.created], [em(2), em(51)])
        self.assertEqual(third["counts"]["bf2_created"], 1)

    def test_a_phone_or_name_change_releases_it_too_and_a_dry_run_shows_it(self):
        self.add("BF2R03", phone=plus(sg(3)), email=em(3))
        self.shopify.create_customer = self.reject_with("shopify_user_errors_phone")
        self.bf2(apply=True)
        dry = self.bf2()
        self.assertEqual((dry["population"]["bf2_create_rejected_held"], dry["counts"]["shopify_user_errors_phone"]), (1, 1))
        self.assertEqual(dry["counts"].get("bf2_would_create"), None)
        for change in ({"mobile_phone": plus(sg(33))}, {"name": "Alpha B Tester"}):
            with self.subTest(change=change):
                engine = self.engine(**BF2_KEYS)
                self.assertIsNone(engine._bf2_precheck(replace(self.ac2.members[0], **change), sync.Bf2Index(self.ac2.members), None))
        self.assertEqual(self.engine(**BF2_KEYS)._bf2_precheck(self.ac2.members[0], sync.Bf2Index(self.ac2.members), None), "bf2_create_rejected_held")

    def test_only_a_rejected_create_of_this_member_holds(self):
        self.add("BF2R04", phone=plus(sg(4)), email=em(4))
        digest = self.ledger.customer_identity_digest("Alpha Tester", em(4), sg(4))
        with self.ledger.tx() as conn:
            for write_id, member_no, state, direction in (("write-r1", "OTHER04", "REJECTED", "ac2_to_shopify"), ("write-r2", "BF2R04", "RESOLVED", "ac2_to_shopify"),
                                                          ("write-r3", "BF2R04", "REJECTED", "shopify_to_ac2")):
                conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, code, created_at, updated_at, intent_digest) "
                             "VALUES (?, ?, ?, ?, ?, 'shopify_user_errors_other', ?, ?, ?)",
                             (write_id, direction, member_no, sync.member_no_key(member_no), state, dl.ts(self.now), dl.ts(self.now), digest))
        self.assertEqual(self.bf2(apply=True)["counts"]["bf2_created"], 1)

    def test_an_s6_rejection_holds_the_member_in_the_backfill_too(self):
        self.run_sync("ac2_to_shopify")
        self.ac2.add(ac2m("TILLR5", phone=local(5), email=em(5)), log=True)
        self.shopify.create_mode = "rejected"
        self.run_sync("ac2_to_shopify")
        self.shopify.create_mode = "ok"
        self.assertEqual(self.codes_for(self.bf2(apply=True), "TILLR5"), ["bf2_create_rejected_held"])
        self.assertEqual(self.shopify.created, [])


class Bf2bRefMixin:
    """BF2b fix round 1 (G2 B1): a BF2b count's refs are the member's keyed ref, in the run
    output and in the stored run summary, never the MemberNo or its key."""

    def assert_keyed_refs(self, result: dict, code: str, member_no: str) -> None:
        expected = self.ledger.ref("m", sync.member_no_key(member_no))
        self.assertRegex(expected, r"^m-[0-9a-f]+$")
        shown = [r["ref"] for r in result["refs"] if r["code"] == code]
        (summary,) = self.ledger.conn.execute("SELECT summary FROM runs WHERE summary IS NOT NULL ORDER BY rowid DESC LIMIT 1").fetchone()
        stored = [r["ref"] for r in json.loads(summary)["refs"] if r["code"] == code]
        self.assertTrue(shown)
        self.assertEqual(shown, [expected] * len(shown))
        self.assertEqual(stored, shown)


class Bf2bSettleTests(Bf2bRefMixin, Bf2TestCase):
    """BF2b (G2 LATER 6): an uncertain create is never settled after the member's details changed."""

    def test_email_only_member_whose_email_changed_stays_uncertain(self):
        self.add("BF2E01", phone=None, email=em(1))
        self.shopify.create_mode = "uncertain"
        self.assertEqual(self.bf2(apply=True)["stopped"], "bf2_create_uncertain")
        self.shopify.create_mode = "ok"
        self.shopify.add(customer(1, phone=None, email=em(1), tags=()))  # it had landed, under the old email
        self.ac2.members[0] = replace(self.ac2.members[0], email_address=em(61))  # staff edited the email meanwhile
        self.now += timedelta(minutes=61)
        result = self.bf2(apply=True)
        self.assertEqual(result["counts"]["uncertain_write_identity_changed"], 1)
        self.assert_keyed_refs(result, "uncertain_write_identity_changed", "BF2E01")
        self.assertEqual(self.codes_for(result, "BF2E01")[-1], "bf2_member_held_by_open_write")
        self.assertEqual(self.ledger.conn.execute("SELECT state FROM writes").fetchone()[0], "UNCERTAIN")
        self.now += timedelta(hours=5)
        self.bf2(apply=True)
        self.assertEqual((self.shopify.created, self.link_rows()), ([], {}))  # never a second customer

    def test_put_back_the_email_and_it_settles_or_links_as_before(self):
        self.add("BF2E02", phone=None, email=em(2))
        self.shopify.create_mode = "uncertain"
        self.bf2(apply=True)
        self.shopify.create_mode = "ok"
        self.ac2.members[0] = replace(self.ac2.members[0], email_address=em(62))
        self.now += timedelta(minutes=61)
        self.assertEqual(self.bf2(apply=True)["counts"]["uncertain_write_identity_changed"], 1)
        self.ac2.members[0] = replace(self.ac2.members[0], email_address=" " + em(2).upper())  # trim and case do not change the identity
        settled = self.bf2(apply=True)
        self.assertEqual(settled["counts"]["uncertain_write_settled_not_found"], 1)

    def test_live_run_s6_settle_is_guarded_too(self):
        self.run_sync("ac2_to_shopify")
        self.ac2.add(ac2m("TILLE3", phone=None, email=em(3)), log=True)
        self.shopify.create_mode = "uncertain"
        self.run_sync("ac2_to_shopify")
        self.shopify.create_mode = "ok"
        self.ac2.members[-1] = replace(self.ac2.members[-1], email_address=em(63))
        self.now += timedelta(minutes=61)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"]["uncertain_write_identity_changed"], 1)
        self.assert_keyed_refs(result, "uncertain_write_identity_changed", "TILLE3")
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.shopify.created, [])


class Bf2bEmailTrimTests(Bf2TestCase):
    """BF2b (G2 LATER 7): Python trims spaces only, as the bridge's SQL does."""

    def test_a_tab_wrapped_email_is_not_an_email_for_s6_or_the_backfill(self):
        self.add("BF2T01", phone=plus(sg(1)), email=em(1))
        self.add("BF2T02", phone=None, email=em(1).upper() + "\t")
        result = self.bf2()
        # The tab-wrapped copy is no email to send, but another member's box holds the address (row 85).
        self.assertEqual(self.codes_for(result, "BF2T01"), ["bf2_email_shared_in_ac2"])
        self.assertEqual(self.codes_for(result, "BF2T02"), ["bf2_email_stray_sign"])  # row 124: typed, so not "no contact"
        self.assertEqual(result["counts"]["bf2_email_unusable"], 1)
        self.assertEqual([m.member_no for m in self.ac2.lookup(None, [], email=em(1))], ["BF2T01"])  # the fake: as the SQL condition
        self.assertIsNone(sync.email_key(" " + em(1) + "\n"))
        self.assertEqual(sync.email_key("  " + em(1).upper() + " "), em(1))


class Bf2bS6Tests(Bf2bRefMixin, SyncTestCase):
    """BF2b S6 lines: out-of-scope re-queue (Controller ruling), the AutoCount-side shared-phone
    hold (G2 LATER 8), the AutoCount email check deferred while creates are off (G2 LATER 5),
    and possible_duplicate_member on the email path (G2 LATER 12)."""

    def setUp(self):
        super().setUp()
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark

    def walk_in(self, member_no, phone=None, email=None, **scope):
        member = ac2m(member_no, "Alpha Tester", phone, email, **scope)
        self.ac2.add(member, log=True)
        return member

    def move(self, member_no, **changes):
        index = next(i for i, m in enumerate(self.ac2.members) if m.member_no == member_no)
        self.ac2.members[index] = replace(self.ac2.members[index], **changes)

    def pending(self, member_no):
        return self.ledger.conn.execute("SELECT state, code FROM ac2_pending WHERE member_no = ?", (member_no,)).fetchone()[:]

    # -- out-of-scope re-queue ---------------------------------------------------------------
    def test_a_default_member_moved_to_member_is_requeued_after_a_day_and_created(self):
        self.walk_in("TILLQ1", phone=local(1), email=em(1), member_type="Default")
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.pending("TILLQ1"), ("SKIPPED", "ac2_member_out_of_scope"))
        self.move("TILLQ1", member_type="MEMBER")
        self.now += timedelta(hours=23, minutes=59)
        early = self.run_sync("ac2_to_shopify")
        self.assertEqual((early["counts"].get("ac2_member_out_of_scope_rechecked"), self.shopify.created), (None, []))
        self.now += timedelta(minutes=1)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(result["counts"]["ac2_member_out_of_scope_rechecked"], 1)
        self.assert_keyed_refs(result, "ac2_member_out_of_scope_rechecked", "TILLQ1")
        self.assertEqual((self.pending("TILLQ1"), len(self.shopify.created)), (("DONE", "shopify_customer_created"), 1))
        self.assertEqual(result["alerts"], [])

    def test_still_out_of_scope_is_skipped_again_and_waits_another_day(self):
        self.walk_in("TILLQ2", phone=local(2), email=em(2), member_type="Default")
        self.run_sync("ac2_to_shopify")
        self.now += timedelta(days=1)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((result["counts"]["ac2_member_out_of_scope_rechecked"], result["counts"]["ac2_member_out_of_scope"]), (1, 1))
        self.assertEqual(self.pending("TILLQ2"), ("SKIPPED", "ac2_member_out_of_scope"))
        self.now += timedelta(hours=12)
        self.assertNotIn("ac2_member_out_of_scope_rechecked", self.run_sync("ac2_to_shopify")["counts"])
        self.move("TILLQ2", member_type="GUEST")
        self.now += timedelta(hours=12)
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.pending("TILLQ2"), ("DONE", "shopify_customer_created"))

    def test_an_expired_member_renewed_and_an_inactive_one_reactivated_come_back(self):
        self.walk_in("TILLQ3", phone=local(3), email=em(3), expiry="2026-01-01")
        self.walk_in("TILLQ4", phone=local(4), email=em(4), active="F")
        self.run_sync("ac2_to_shopify")
        self.move("TILLQ3", expiry_date="2099-12-31")
        self.move("TILLQ4", is_active="T")
        self.now += timedelta(days=1)
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual((self.pending("TILLQ3"), self.pending("TILLQ4")), (("PENDING", "would_create"), ("PENDING", "would_create")))

    def test_requeue_is_bounded_per_run_and_by_the_room_in_the_batch(self):
        for n in range(1, 13):
            self.walk_in(f"TILLR{n:02d}", phone=local(n), email=em(n), member_type="Default")
        self.run_sync("ac2_to_shopify")
        self.now += timedelta(days=1)
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(sync.OUT_OF_SCOPE_REQUEUE_PER_RUN, 10)
        self.assertEqual(result["counts"]["ac2_member_out_of_scope_rechecked"], 10)
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM ac2_pending WHERE updated_at < ?", (dl.ts(self.now),)).fetchone()[0], 2)
        # A full queue leaves no room: 18 rows waiting, so 2 more at most.
        for n in range(13, 31):
            self.walk_in(f"TILLW{n:02d}", phone=local(n), email=em(n))
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)  # 18 new would_create rows
        self.now += timedelta(days=1)
        again = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(again["counts"]["ac2_member_out_of_scope_rechecked"], 2)

    def test_an_over_full_queue_requeues_nothing(self):
        self.walk_in("TILLQ6", phone=local(60), email=em(60), member_type="Default")
        self.run_sync("ac2_to_shopify")
        for n in range(1, 24):  # 23 would_create rows: more than the batch of 20
            self.walk_in(f"TILLV{n:02d}", phone=local(n), email=em(n))
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.now += timedelta(days=2)
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertNotIn("ac2_member_out_of_scope_rechecked", result["counts"])
        self.assertEqual(self.pending("TILLQ6"), ("SKIPPED", "ac2_member_out_of_scope"))

    def test_only_out_of_scope_rows_are_requeued(self):
        self.walk_in("TILLQ5", phone=local(5))  # phone only: SKIPPED for good
        self.run_sync("ac2_to_shopify")
        self.now += timedelta(days=2)
        self.assertNotIn("ac2_member_out_of_scope_rechecked", self.run_sync("ac2_to_shopify")["counts"])
        self.assertEqual(self.pending("TILLQ5"), ("SKIPPED", "ac2_member_phone_only_not_created"))

    # -- AutoCount-side shared phone before a create ------------------------------------------
    def test_a_phone_another_member_holds_is_never_created(self):
        self.ac2.add(sync.Ac2Member("OLDP06", "Other Person", local(6)))
        self.walk_in("TILLP6", phone=local(6), email=em(6))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.pending("TILLP6"), self.shopify.created), (("SKIPPED", "ac2_phone_shared_in_ac2"), []))
        self.assertEqual((result["counts"]["ac2_phone_shared_in_ac2"], result["alerts"]), (1, []))  # a count, not an alert
        self.assert_no_pii(result)
        self.assert_keyed_refs(result, "ac2_phone_shared_in_ac2", "TILLP6")

    def test_a_phone_embedded_in_another_member_no_counts_as_shared(self):
        self.ac2.add(sync.Ac2Member(sg(7) + "1", "Other Person", None))  # the sync's phone rule (embedded digits)
        self.walk_in("TILLP7", phone=local(7), email=em(7))
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.pending("TILLP7"), ("SKIPPED", "ac2_phone_shared_in_ac2"))

    def test_a_lookup_row_that_is_not_a_phone_hit_is_not_shared(self):
        # The bridge's phone lookup may return more rows than the sync's phone rule accepts.
        self.walk_in("TILLP11", phone=local(11), email=em(11))
        real = self.ac2.lookup

        def lookup(phone_digits, member_nos, *, email=None):
            rows = real(phone_digits, member_nos, email=email)
            return rows + [ac2m("OTHER11", phone=local(12))] if phone_digits else rows

        self.ac2.lookup = lookup
        self.run_sync("ac2_to_shopify")
        self.assertEqual(self.pending("TILLP11"), ("DONE", "shopify_customer_created"))

    def test_an_unshared_phone_and_an_email_only_member_are_created(self):
        self.walk_in("TILLP8", phone=local(8), email=em(8))
        self.walk_in("TILLP9", email=em(9))
        self.run_sync("ac2_to_shopify")
        self.assertEqual(len(self.shopify.created), 2)

    def test_the_shared_phone_check_waits_while_creates_are_off(self):
        self.ac2.add(sync.Ac2Member("OLDP10", "Other Person", local(10)))
        self.walk_in("TILLP10", phone=local(10), email=em(10))
        before = self.ac2.lookups
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(self.pending("TILLP10"), ("PENDING", "would_create"))
        self.assertEqual(self.ac2.lookups - before, 1)  # the batch lookup only (no email or phone lookup)
        self.run_sync("ac2_to_shopify")  # creates on: decided in full
        self.assertEqual((self.pending("TILLP10"), self.shopify.created), (("SKIPPED", "ac2_phone_shared_in_ac2"), []))

    # -- AutoCount email check deferred while creates are off ----------------------------------
    def test_with_creates_off_a_would_create_row_costs_one_lookup_a_run(self):
        self.walk_in("TILLE11", phone=local(11), email=em(11))
        for _ in range(3):
            before = self.ac2.lookups
            self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
            self.assertEqual(self.ac2.lookups - before, 1)
        self.assertEqual(self.pending("TILLE11"), ("PENDING", "would_create"))
        self.assertEqual(len(self.shopify.email_reads), 3)  # Shopify is still read: a customer may appear and link

    def test_with_creates_off_a_shared_email_is_still_never_linked(self):
        self.ac2.add(sync.Ac2Member("OLD12", "Other Person", None, em(12)))
        self.shopify.add(customer(12, phone=None, email=em(12), tags=()))
        self.walk_in("TILLE12", email=em(12))
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual((self.pending("TILLE12"), self.links()), (("SKIPPED", "ac2_email_shared_in_ac2"), {}))

    def test_with_creates_off_a_shared_email_waits_and_is_skipped_once_creates_are_on(self):
        self.ac2.add(sync.Ac2Member("OLD13", "Other Person", None, em(13)))
        self.walk_in("TILLE13", email=em(13))
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(self.pending("TILLE13"), ("PENDING", "would_create"))
        self.run_sync("ac2_to_shopify")
        self.assertEqual((self.pending("TILLE13"), self.shopify.created), (("SKIPPED", "ac2_email_shared_in_ac2"), []))

    def test_with_creates_off_a_declined_or_unknown_flag_member_still_gets_the_email_check_first(self):
        self.ac2.add(sync.Ac2Member("OLD14", "Other Person", None, em(14)))
        self.walk_in("TILLE14", email=em(14), no_shopify=True)
        self.ac2.add(sync.Ac2Member("OLD15", "Other Person", None, em(15)))
        self.walk_in("TILLE15", email=em(15), no_shopify=None)
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)
        self.assertEqual(self.pending("TILLE14"), ("SKIPPED", "ac2_email_shared_in_ac2"))  # as before BF2b
        self.assertEqual(self.pending("TILLE15"), ("SKIPPED", "ac2_email_shared_in_ac2"))
        self.assertEqual(self.shopify.email_reads, [])

    def test_with_creates_on_the_order_is_as_before(self):
        self.ac2.add(sync.Ac2Member("OLD16", "Other Person", None, em(16)))
        self.walk_in("TILLE16", email=em(16))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((self.pending("TILLE16"), self.shopify.email_reads), (("SKIPPED", "ac2_email_shared_in_ac2"), []))
        self.assert_keyed_refs(result, "ac2_email_shared_in_ac2", "TILLE16")

    # -- possible_duplicate_member on the email path -------------------------------------------
    def test_email_customer_the_sync_created_in_ac2_is_a_possible_duplicate(self):
        self.shopify.add(customer(17, phone=None, email=em(17), tags=()))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(17), "M000117", "created_in_ac2", "test")
        self.walk_in("TILLD17", email=em(17))
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual(self.pending("TILLD17"), ("SKIPPED", "possible_duplicate_member"))
        self.assertEqual((result["alerts"], self.shopify.created), (["possible_duplicate_member"], []))
        self.assertEqual(self.links(), {gid(17): "M000117"})  # never linked to the till member


class Bf2bDigestTests(SyncTestCase):
    """BF2b design 2.12: the digest's backfill-members part (counts only)."""

    def stored_run(self, run_id: str, start: datetime, end: datetime | None, counts: dict) -> None:
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, started_at, finished_at, summary) VALUES (?, ?, ?, ?)",
                         (run_id, dl.ts(start), dl.ts(end) if end else None, json.dumps({"counts": counts, "alerts": [], "refs": []})))

    def digest(self) -> dict:
        return sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config())

    def test_absent_without_a_backfill_call(self):
        self.stored_run("run-a", self.now - timedelta(hours=3), self.now - timedelta(hours=3) + timedelta(seconds=20), {"shopify_customer_created": 1})
        _insert_writes(self.ledger, 1, self.now - timedelta(hours=3) + timedelta(seconds=10))
        self.assertNotIn("backfill_members", self.digest())

    def test_calls_outcomes_and_writes_apart_from_the_live_runs(self):
        hour = self.now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
        self.stored_run("run-a", hour, hour + timedelta(seconds=30), {"shopify_customer_created": 1})
        _insert_writes(self.ledger, 1, hour + timedelta(seconds=10), prefix="live")
        self.stored_run("bf2-a", hour + timedelta(minutes=5), hour + timedelta(minutes=9), {"shopify_customer_created": 3, "shopify_create_rejected": 1, "bf2_created": 3})
        _insert_writes(self.ledger, 4, hour + timedelta(minutes=6), prefix="a")
        self.stored_run("bf2-b", hour + timedelta(minutes=20), None, {})  # killed: its span runs to the next run
        _insert_writes(self.ledger, 2, hour + timedelta(minutes=21), prefix="b")
        self.stored_run("run-b", hour + timedelta(minutes=30), hour + timedelta(minutes=31), {"shopify_create_uncertain": 1})
        _insert_writes(self.ledger, 1, hour + timedelta(minutes=30, seconds=20), prefix="live2")
        part = self.digest()["backfill_members"]
        self.assertEqual(part, {"calls": 2, "creates": 3, "unfinished": 1, "uncertain": 0, "rejected": 1, "writes": 6, "writes_per_call_max": 4,
                                "writes_per_hour_max": 6, "live_writes_per_hour_max": 2,  # BF2c: + unfinished (bf2-b killed)
                                "consent_unexpected": 0})  # #268 PR-A C1
        self.assertEqual(self.digest()["creates"]["writes_per_hour_max"], 8)  # the total is unchanged
        self.assert_no_pii(part)

    def test_only_bf2_runs_count_and_hours_are_kept_apart(self):
        hour = self.now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=6)
        self.stored_run("backfill-x", hour, hour + timedelta(minutes=2), {"ac2_member_created": 1})  # BF1's run kind: not a BF2 call
        _insert_writes(self.ledger, 1, hour + timedelta(minutes=1), prefix="bf1")
        self.stored_run("bf2-a", hour + timedelta(minutes=10), hour + timedelta(minutes=12), {"shopify_customer_created": 3})
        _insert_writes(self.ledger, 3, hour + timedelta(minutes=11), prefix="a")
        self.stored_run("bf2-b", hour + timedelta(hours=1, minutes=10), hour + timedelta(hours=1, minutes=12), {"shopify_customer_created": 2})
        _insert_writes(self.ledger, 2, hour + timedelta(hours=1, minutes=11), prefix="b")
        part = self.digest()["backfill_members"]
        self.assertEqual((part["calls"], part["creates"], part["writes"]), (2, 5, 5))
        self.assertEqual((part["writes_per_call_max"], part["writes_per_hour_max"], part["live_writes_per_hour_max"]), (3, 3, 1))

    def test_a_call_that_has_not_finished_owns_the_writes_until_now(self):
        self.stored_run("bf2-c", self.now - timedelta(minutes=10), None, {})
        _insert_writes(self.ledger, 3, self.now - timedelta(minutes=5))
        self.assertEqual(self.digest()["backfill_members"]["writes"], 3)

    def test_a_real_applied_call_is_read(self):
        self.ac2 = Bf2Ac2()
        self.ac2.add(ac2m("BF2G01", phone=plus(sg(1)), email=em(1)))
        self.ac2.add(ac2m("BF2G02", phone=plus(sg(22)), email=em(2)))
        self.shopify.add(NOBODY)
        self.engine(**BF2_KEYS).backfill_members(apply=True, max_creates=2)
        self.assertEqual({k: v for k, v in self.digest()["backfill_members"].items() if k in ("calls", "creates", "unfinished", "writes")},
                         {"calls": 1, "creates": 2, "unfinished": 0, "writes": 2})


# ------------------------------------------------------------------------------------------------
# #155 slice BF2c (G2 #310 F2 and F4)
# ------------------------------------------------------------------------------------------------

class KillOnSecondCreate(FakeShopify):
    """The G2's probe P1: the second create of a call is interrupted (Ctrl+C, a VM restart) after
    its INTENT is written; the first create landed."""

    def __init__(self, error: BaseException | None = None):
        super().__init__()
        self.error = error if error is not None else KeyboardInterrupt()

    def create_customer(self, customer_input):
        if self.created:
            raise self.error
        return super().create_customer(customer_input)


def _summary_module():
    import xb_member_sync_daily_summary as summary  # directlocal is on the path
    return summary


def _judge(raw: dict, *, expected: bool, window: dict | None, today: str) -> tuple[list[str], dict | None, int | None]:
    """What the morning summary decides from this digest (the calls daily() makes): stops, the
    event's alert line, and the backfill creates it shows."""

    event, creates = _event(raw, expected=expected, window=window, today=today)
    shown = creates["backfill"]["creates"] if creates is not None and creates["backfill"] is not None else None
    return event["stop_reasons"], event["digest"]["alerts"], shown


def _event(raw: dict, *, expected: bool, window: dict | None, today: str) -> tuple[dict, dict | None]:
    """The morning summary's checked event from this digest, and the creates split it used."""

    summary = _summary_module()
    task = summary.task_section({"state": "Ready", "last_run": "2026-10-23T06:30", "last_result": 0, "next_run": "2026-10-23T06:45", "missed_runs": 0})
    config = summary.config_section({"status": "ok", "autocount_book": "AED_XBOUNDARIES", "ac2_create_enabled": True, "shopify_create_enabled": True,
                                     "max_writes_per_run": 1, "max_creates_per_hour": 6, "ac2_create_member_type": "GUEST",
                                     "immediate_create_enabled": False, "deferred_create_local_time": "06:00", "ac2_credential": "credential_manager"}, True)
    in_effect = summary._window(window) if window is not None else None
    in_effect = in_effect if summary.window_in_effect(in_effect, today) else None
    creates = summary.creates_section(raw, expected=expected, window=in_effect)
    digest = summary.digest_section(raw, None)
    event = summary.build_event(now=datetime(2026, 10, 22, 22, 40, tzinfo=timezone.utc), task=task, config=config, digest=digest,
                                members=summary.members_section(None, "disabled"), new_members=summary.new_members_section(None, None, "disabled"),
                                first_create=False, expected_member_type="GUEST", creates=creates, unfinished_backfill=summary.backfill_unfinished(raw))
    summary.check_event(event)
    return event, creates


class Bf2cKilledCallTests(Bf2TestCase):
    """F2: a killed or failing ``backfill-members --apply`` call never hides a create."""

    def digest(self, hours: int = 24) -> dict:
        return json.loads(json.dumps(sync.ledger_digest(self.temp, hours=hours, now=self.now, config=make_config())))

    def three_members(self) -> None:
        for n in range(1, 4):  # BF2d (G2 Z26/Z27): BF2-style MemberNos, so assert_private sees them
            self.add(f"BF2K{n:02d}", phone=local(11 * n), email=em(10 + n))
        self.shopify.add(NOBODY)  # a test may have set another shop

    def call_row(self) -> tuple:
        rows = self.ledger.conn.execute("SELECT run_id, finished_at, summary FROM runs").fetchall()
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_p1_killed_during_the_second_create_the_summary_shows_the_create_and_stops(self):
        self.shopify = KillOnSecondCreate()
        self.three_members()
        with self.assertRaises(KeyboardInterrupt):  # the interrupt is raised again: the exit code stays non-zero
            self.bf2(apply=True, max_creates=3)
        self.assertEqual(len(self.shopify.created), 1)
        self.assertEqual([tuple(r) for r in self.ledger.conn.execute("SELECT state, code FROM writes ORDER BY created_at, state")],
                         [("DONE", "created"), ("INTENT", None)])
        run_id, finished_at, stored = self.call_row()
        self.assertTrue(run_id.startswith(sync.BF2_RUN_PREFIX))
        self.assertIsNotNone(finished_at)  # stored on the way out
        stored = json.loads(stored)
        self.assertEqual((stored["kind"], stored["stopped"], stored["alerts"]), (sync.BF2_RUN_KIND, sync.BF2_CALL_INTERRUPTED, []))
        self.assertEqual((stored["counts"]["shopify_customer_created"], stored["counts"]["bf2_created"]), (1, 1))
        self.assert_private(stored)
        self.now += timedelta(hours=3)
        raw = self.digest()
        self.assertEqual((raw["runs"]["completed"], raw["runs"]["unfinished"], raw["counts"]["shopify_customer_created"]), (1, 0, 1))
        part = raw["backfill_members"]
        self.assertEqual({k: part[k] for k in ("calls", "creates", "unfinished", "writes")}, {"calls": 1, "creates": 1, "unfinished": 1, "writes": 2})
        self.assert_private(raw)
        today = self.today()
        window = {"from": today, "to": today, "max_per_call": 5, "max_per_hour": 20}
        # Inside a window (was: no stop, and backfill_members_creates=0).
        stops, alerts, shown = _judge(raw, expected=True, window=window, today=today)
        self.assertEqual((stops, alerts["backfill_members_creates"], shown), (["unfinished_runs"], 1, 1))
        # Creates expected, no window: the write outside a window still stops, and so does the call.
        self.assertEqual(_judge(raw, expected=True, window=None, today=today)[0], ["unfinished_runs", "shopify_write"])
        # Without the BF2b settings (the BF2a rules): the create is counted now, and the call stops.
        stops, alerts, shown = _judge(raw, expected=False, window=None, today=today)
        self.assertEqual((stops, shown), (["config_unexpected", "unfinished_runs", "shopify_write"], None))

    def test_a_killed_process_that_stored_nothing_still_shows_its_creates_and_stops(self):
        # A process kill (VM restart, task end) runs no finally: the call has no end and no counts.
        self.shopify = KillOnSecondCreate()
        self.three_members()
        with self.assertRaises(KeyboardInterrupt):
            self.bf2(apply=True, max_creates=3)
        with self.ledger.tx() as conn:
            conn.execute("UPDATE runs SET finished_at = NULL, summary = NULL")
        self.now += timedelta(hours=3)
        raw = self.digest()
        # BF2d (G2 F1): the landed create is in the counts too (was None), so `Shopify writes=` is the total.
        self.assertEqual((raw["runs"]["completed"], raw["runs"]["unfinished"], raw["counts"].get("shopify_customer_created")), (0, 1, 1))
        part = raw["backfill_members"]
        self.assertEqual({k: part[k] for k in ("calls", "creates", "unfinished", "writes")}, {"calls": 1, "creates": 1, "unfinished": 1, "writes": 2})
        today = self.today()
        stops, alerts, shown = _judge(raw, expected=True, window={"from": today, "to": today, "max_per_call": 5, "max_per_hour": 20}, today=today)
        self.assertEqual((stops, alerts["backfill_members_creates"], shown), (["no_runs", "unfinished_runs"], 1, 1))
        # The one unfinished run alone was never a stop before; it is now (a bf2- call).
        self.assertIn("unfinished_runs", _judge(raw, expected=False, window=None, today=today)[0])

    def test_an_uncaught_error_after_a_create_is_stored_and_raised_again(self):
        # BF2d (G2 Z27): the error carries a fake member value; it never reaches the stored summary.
        self.shopify = KillOnSecondCreate(RuntimeError("create failed for BF2K02"))
        self.three_members()
        with self.assertRaises(RuntimeError):
            self.bf2(apply=True, max_creates=3)
        stored = json.loads(self.call_row()[2])
        self.assertEqual((stored["stopped"], stored["counts"]["shopify_customer_created"]), (sync.BF2_CALL_INTERRUPTED, 1))
        self.assert_private(stored)
        raw = self.digest()
        self.assertEqual(raw["backfill_members"]["unfinished"], 1)
        self.assert_private(raw)

    def test_an_error_before_any_create_is_stored_too(self):
        self.three_members()
        with mock.patch.object(sync.EverybodyLook, "lists", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.bf2(apply=True, max_creates=3)
        run_id, finished_at, stored = self.call_row()
        self.assertIsNotNone(finished_at)
        self.assertEqual((json.loads(stored)["stopped"], json.loads(stored)["counts"]), (sync.BF2_CALL_INTERRUPTED, {}))
        part = self.digest()["backfill_members"]
        self.assertEqual((part["creates"], part["unfinished"], part["writes"]), (0, 1, 0))

    def test_a_normal_call_is_stored_as_before_and_is_not_unfinished(self):
        self.three_members()
        result = self.bf2(apply=True, max_creates=2)
        self.assertEqual(result["stopped"], "backfill_max_reached")
        stored = json.loads(self.call_row()[2])
        self.assertEqual(stored, {"kind": sync.BF2_RUN_KIND, "counts": result["counts"], "alerts": [], "refs": result["refs"], "stopped": "backfill_max_reached"})
        part = self.digest()["backfill_members"]
        self.assertEqual((part["creates"], part["unfinished"]), (2, 0))
        today = self.today()
        self.assertEqual(_judge(self.digest(), expected=True, window={"from": today, "to": today, "max_per_call": 5, "max_per_hour": 20}, today=today)[0], [])

    def test_a_dry_run_that_is_interrupted_stores_no_run(self):
        self.three_members()
        with mock.patch.object(sync.EverybodyLook, "lists", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.bf2(apply=False, max_creates=3)
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)

    def test_cli_exit_code_stays_non_zero(self):
        engine = mock.MagicMock()
        engine.shopify.create_enabled = True
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps(config_value(backfill_members_enabled=True, shopify_create_enabled=True)), encoding="utf-8")
            with mock.patch.object(sync, "build_real_engine", return_value=engine), mock.patch.object(sync, "SyncLedger"), \
                    mock.patch.object(sync, "_state_root", return_value=self.temp), mock.patch.object(sync, "load_claim_links", return_value=None):
                engine.backfill_members.side_effect = KeyboardInterrupt
                with redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
                    sync.main(["backfill-members", "--config", str(path), "--apply"])
                engine.backfill_members.side_effect = dl.DirectLocalError("bridge_read_timeout")
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(sync.main(["backfill-members", "--config", str(path), "--apply"]), 2)


class Bf2cDigestCreatesTests(SyncTestCase):
    """F2: a call's creates are never fewer than its landed Shopify create rows."""

    stored_run = Bf2bDigestTests.stored_run
    digest = Bf2bDigestTests.digest

    def writes(self, count: int, at: datetime, *, prefix: str, direction: str = "ac2_to_shopify", state: str = "DONE") -> None:
        with self.ledger.tx() as conn:
            for i in range(count):
                conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                             (f"write-{prefix}{i}", direction, f"H{prefix}{i}", f"h{prefix}{i}", state, dl.ts(at), dl.ts(at)))

    def stored_call(self, run_id: str, start: datetime, end: datetime | None, counts: dict, stopped=None) -> None:
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, started_at, finished_at, summary) VALUES (?, ?, ?, ?)",
                         (run_id, dl.ts(start), dl.ts(end) if end else None,
                          json.dumps({"kind": "backfill_members", "counts": counts, "alerts": [], "refs": [], "stopped": stopped}) if end else None))

    def test_per_call_the_larger_of_stored_creates_and_landed_rows(self):
        hour = self.now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
        # a: stored 3, two landed rows in its span (the third settled an earlier create): 3.
        self.stored_call("bf2-a", hour, hour + timedelta(minutes=4), {"shopify_customer_created": 3})
        self.writes(2, hour + timedelta(minutes=1), prefix="a")
        # b: killed, nothing stored; two landed, one open INTENT, one REJECTED, one AutoCount write: 2.
        self.stored_call("bf2-b", hour + timedelta(minutes=10), None, {})
        self.writes(2, hour + timedelta(minutes=11), prefix="b")
        self.writes(1, hour + timedelta(minutes=12), prefix="bi", state="INTENT")
        self.writes(1, hour + timedelta(minutes=12), prefix="br", state="REJECTED")
        self.writes(1, hour + timedelta(minutes=12), prefix="bs", direction="shopify_to_ac2")
        self.stored_run("run-c", hour + timedelta(minutes=20), hour + timedelta(minutes=21), {})
        # d: interrupted, stored 1, one landed: 1.
        self.stored_call("bf2-d", hour + timedelta(minutes=30), hour + timedelta(minutes=31), {"shopify_customer_created": 1}, sync.BF2_CALL_INTERRUPTED)
        self.writes(1, hour + timedelta(minutes=30, seconds=30), prefix="d")
        # A live create row outside every call's span is never a backfill create.
        self.writes(1, hour + timedelta(minutes=20, seconds=10), prefix="live")
        part = self.digest()["backfill_members"]
        self.assertEqual((part["calls"], part["creates"], part["unfinished"], part["writes"]), (3, 6, 2, 8))

    def test_a_stored_stop_other_than_interrupted_is_finished(self):
        start = self.now - timedelta(hours=2)
        for n, stopped in enumerate(("bf2_create_rejected", "stop_file_present", None, "bf2_call_interrupted_x")):
            self.stored_call(f"bf2-{n}", start + timedelta(minutes=10 * n), start + timedelta(minutes=10 * n + 1), {}, stopped)
        self.assertEqual(self.digest()["backfill_members"]["unfinished"], 0)

    def test_an_unreadable_stored_summary_counts_the_landed_rows(self):
        start = self.now - timedelta(hours=2)
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, started_at, finished_at, summary) VALUES ('bf2-x', ?, ?, '{not json')",
                         (dl.ts(start), dl.ts(start + timedelta(minutes=5))))
        self.writes(2, start + timedelta(minutes=1), prefix="x")
        part = self.digest()["backfill_members"]
        self.assertEqual((part["creates"], part["unfinished"]), (2, 0))


class Bf2cUnparsedWindowTests(SyncTestCase):
    """F4: at most 5 unparsable ChangeLog rows skipped in any 24 hours; the 6th stops the read
    (the watermark before it) and alerts, every run."""

    def setUp(self):
        super().setUp()
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)  # empty ChangeLog: watermark 0

    def bad_rows(self, count: int, tag: str = "BAD") -> list[int]:
        ids = []
        for n in range(count):
            self.ac2.next_id += 3
            self.ac2.changelog.append((self.ac2.next_id, f'<Member MemberNo="{tag}{n:02d}" Name="X&#x1;Y"/>'))
            ids.append(self.ac2.next_id)
        return ids

    def run15(self) -> dict:
        self.now += timedelta(minutes=15)
        return self.run_sync("ac2_to_shopify", shopify_create_enabled=False)

    def queued(self, member_no: str) -> int:
        return self.ledger.conn.execute("SELECT COUNT(*) FROM ac2_pending WHERE member_no = ?", (member_no,)).fetchone()[0]

    def test_p5_thirty_bad_rows_at_most_five_skipped_in_24_hours_and_the_good_row_waits(self):
        ids = self.bad_rows(30)
        self.ac2.add(sync.Ac2Member(sg(90), "Member", sg(90), em(90)), log=True)
        per_run = []
        for _ in range(8):  # two hours of 15-minute runs (was: 5 a run, the good row queued in run 6)
            result = self.run15()
            per_run.append((result["counts"].get("changelog_row_unparsed_skipped", 0), result["alerts"], self.queued(sg(90))))
        self.assertEqual(per_run, [(5, ["changelog_row_unparsed"], 0)] + [(0, ["changelog_row_unparsed"], 0)] * 7)
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), str(ids[4]))  # before the 6th
        self.assertEqual(len(json.loads(self.ledger.watermark(sync.CHANGELOG_UNPARSED_SKIPS))), 5)
        # A day later the next five are skipped; the good row still waits behind the rest.
        self.now += timedelta(hours=22)
        result = self.run15()
        self.assertEqual((result["counts"].get("changelog_row_unparsed_skipped"), self.queued(sg(90))), (5, 0))
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), str(ids[9]))
        self.assertEqual(len(json.loads(self.ledger.watermark(sync.CHANGELOG_UNPARSED_SKIPS))), 5)  # the old ones dropped

    def test_skips_spread_over_runs_count_together(self):
        self.bad_rows(3, "BADA")
        self.assertEqual(self.run15()["counts"]["changelog_row_unparsed_skipped"], 3)
        self.now += timedelta(hours=6)
        ids = self.bad_rows(3, "BADB")
        self.ac2.add(sync.Ac2Member(sg(91), "Member", sg(91), em(91)), log=True)
        result = self.run15()
        self.assertEqual((result["counts"]["changelog_row_unparsed_skipped"], result["counts"]["changelog_row_unparsed"]), (2, 3))
        self.assertEqual((self.ledger.watermark("ac2_changelog_id"), self.queued(sg(91)), result["alerts"]), (str(ids[1]), 0, ["changelog_row_unparsed"]))
        # 23 hours after the first three: still five in the last 24 hours.
        self.now += timedelta(hours=16, minutes=30)
        self.assertEqual(self.run15()["counts"].get("changelog_row_unparsed_skipped"), None)
        # Just over 24 hours after them: three more may go; the last bad row and the good one follow.
        self.now += timedelta(hours=1)
        result = self.run15()
        self.assertEqual((result["counts"]["changelog_row_unparsed_skipped"], self.queued(sg(91))), (1, 1))

    def test_exactly_24_hours_old_no_longer_counts(self):
        self.bad_rows(5, "BADA")
        self.run15()
        ids = self.bad_rows(1, "BADB")
        self.now += sync.CHANGELOG_UNPARSED_SKIP_WINDOW - timedelta(minutes=15, seconds=1)
        self.assertEqual(self.run15()["counts"].get("changelog_row_unparsed_skipped"), None)  # 1 second inside
        self.now += timedelta(seconds=1) - timedelta(minutes=15)
        self.assertEqual(self.run15()["counts"].get("changelog_row_unparsed_skipped"), 1)  # exactly 24 hours: out
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), str(ids[0]))

    def test_an_unreadable_stored_value_skips_nothing(self):
        for bad in ("not json", "{}", '["2026-10-22T02:00:00Z", 5]', '["yesterday"]'):
            with self.subTest(bad=bad):
                with self.ledger.tx() as conn:
                    self.ledger.set_watermark(conn, sync.CHANGELOG_UNPARSED_SKIPS, bad)
                before = self.ledger.watermark("ac2_changelog_id")
                self.bad_rows(1, "BADU")
                result = self.run15()
                self.assertEqual((result["counts"].get("changelog_row_unparsed_skipped"), result["alerts"]), (None, ["changelog_row_unparsed"]))
                self.assertEqual(self.ledger.watermark("ac2_changelog_id"), before)
                self.ac2.changelog.pop()

    def test_no_bad_row_writes_nothing_new(self):
        self.ac2.add(sync.Ac2Member(sg(92), "Member", sg(92), em(92)), log=True)
        self.run15()
        self.assertIsNone(self.ledger.watermark(sync.CHANGELOG_UNPARSED_SKIPS))
        self.assertEqual(self.queued(sg(92)), 1)

    def test_the_stored_times_hold_no_member_data(self):
        self.bad_rows(2)
        self.run15()
        stamps = json.loads(self.ledger.watermark(sync.CHANGELOG_UNPARSED_SKIPS))
        self.assertEqual(stamps, [dl.ts(self.now)] * 2)


# ------------------------------------------------------------------------------------------------
# #155 slice BF2d (PR #311 G2: F1, F3 and the test gaps Z08, Z18, Z20, Z22, Z26, Z27)
# ------------------------------------------------------------------------------------------------

class Bf2dShopifyWritesTotalTests(Bf2TestCase):
    """F1: the email's `Shopify writes=` is the total, a killed or interrupted call's creates too
    (the G2's probes PA, PB, PC), never counted twice."""

    digest = Bf2cKilledCallTests.digest
    three_members = Bf2cKilledCallTests.three_members

    def email(self, raw: dict) -> dict:
        """Per settings case: (stops, the email's `Shopify writes=`, the backfill creates shown)."""

        today = self.today()
        window = {"from": today, "to": today, "max_per_call": 5, "max_per_hour": 20}
        out = {}
        for name, kwargs in (("window", dict(expected=True, window=window)), ("expected_no_window", dict(expected=True, window=None)),
                             ("no_settings", dict(expected=False, window=None))):
            event, creates = _event(raw, today=today, **kwargs)
            shown = creates["backfill"]["creates"] if creates is not None and creates["backfill"] is not None else None
            out[name] = (event["stop_reasons"], event["digest"]["shopify_writes"], shown)
        return out

    def test_pa_a_killed_process_after_one_create_shows_shopify_writes_1_and_stops(self):
        self.shopify = KillOnSecondCreate()
        self.three_members()
        with self.assertRaises(KeyboardInterrupt):
            self.bf2(apply=True, max_creates=3)
        with self.ledger.tx() as conn:
            conn.execute("UPDATE runs SET finished_at = NULL, summary = NULL")  # what a process kill leaves
        self.now += timedelta(hours=3)
        raw = self.digest()
        self.assertEqual((raw["counts"].get("shopify_customer_created"), raw["backfill_members"]["creates"]), (1, 1))
        self.assertEqual(self.email(raw), {
            "window": (["no_runs", "unfinished_runs"], 1, 1),  # was Shopify writes=0
            "expected_no_window": (["no_runs", "unfinished_runs", "shopify_write"], 1, 1),
            "no_settings": (["config_unexpected", "no_runs", "unfinished_runs", "shopify_write"], 1, None),  # was 0, and no shopify_write
        })
        self.assert_private(raw)

    def test_pb_an_interrupt_after_the_done_row_before_the_count_shows_shopify_writes_1(self):
        original = sync.RunSummary.count

        def count(summary_self, code, *args, **kwargs):
            if code == "shopify_customer_created":
                raise KeyboardInterrupt  # after the DONE + link transaction, before the count
            return original(summary_self, code, *args, **kwargs)

        self.three_members()
        with mock.patch.object(sync.RunSummary, "count", count), self.assertRaises(KeyboardInterrupt):
            self.bf2(apply=True, max_creates=3)
        stored = json.loads(self.ledger.conn.execute("SELECT summary FROM runs").fetchone()[0])
        self.assertEqual(stored["stopped"], sync.BF2_CALL_INTERRUPTED)
        self.assertNotIn("shopify_customer_created", stored["counts"])  # the stored counts miss it
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes WHERE state = 'DONE'").fetchone()[0], 1)
        self.now += timedelta(hours=3)
        raw = self.digest()
        part = raw["backfill_members"]
        self.assertEqual((raw["counts"].get("shopify_customer_created"), part["creates"], part["unfinished"]), (1, 1, 1))
        self.assertEqual(self.email(raw)["window"], (["unfinished_runs"], 1, 1))

    def test_pc_ctrl_c_between_creates_is_not_counted_twice(self):
        self.shopify = KillOnSecondCreate()
        self.three_members()
        with self.assertRaises(KeyboardInterrupt):
            self.bf2(apply=True, max_creates=3)
        self.now += timedelta(hours=3)
        raw = self.digest()
        self.assertEqual((raw["counts"]["shopify_customer_created"], raw["backfill_members"]["creates"]), (1, 1))  # stored 1, landed 1
        self.assertEqual(self.email(raw)["window"], (["unfinished_runs"], 1, 1))

    def test_a_normal_call_is_counted_once(self):
        self.three_members()
        self.bf2(apply=True, max_creates=2)
        raw = self.digest()
        self.assertEqual((raw["counts"]["shopify_customer_created"], raw["backfill_members"]["creates"]), (2, 2))


class Bf2dDigestCountsTests(SyncTestCase):
    """F1 on hand-made ledgers: only each ``bf2-`` call's ``max(0, landed - stored)`` is added."""

    stored_run = Bf2bDigestTests.stored_run
    digest = Bf2bDigestTests.digest
    writes = Bf2cDigestCreatesTests.writes
    stored_call = Bf2cDigestCreatesTests.stored_call

    def test_only_the_creates_the_stored_counts_miss_are_added(self):
        hour = self.now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
        # A live run: stored 1, its own landed row (its span is not a call's).
        self.stored_run("run-a", hour, hour + timedelta(minutes=1), {"shopify_customer_created": 1})
        self.writes(1, hour + timedelta(seconds=30), prefix="live")
        # a: stored 3, one landed row in its span (the others settled earlier creates): adds 0, never -2.
        self.stored_call("bf2-a", hour + timedelta(minutes=10), hour + timedelta(minutes=14), {"shopify_customer_created": 3})
        self.writes(1, hour + timedelta(minutes=11), prefix="a")
        # b: killed, nothing stored, two landed: adds 2.
        self.stored_call("bf2-b", hour + timedelta(minutes=20), None, {})
        self.writes(2, hour + timedelta(minutes=21), prefix="b")
        # c: interrupted, stored 1, two landed: adds 1.
        self.stored_call("bf2-c", hour + timedelta(minutes=40), hour + timedelta(minutes=41), {"shopify_customer_created": 1}, sync.BF2_CALL_INTERRUPTED)
        self.writes(2, hour + timedelta(minutes=40, seconds=30), prefix="c")
        raw = self.digest()
        self.assertEqual(raw["backfill_members"]["creates"], 3 + 2 + 2)
        self.assertEqual(raw["counts"]["shopify_customer_created"], 1 + 3 + 1 + 2 + 1)  # stored ends, then the missed 2 and 1

    def test_without_a_backfill_call_the_counts_are_as_before(self):
        hour = self.now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
        # A live run killed after its create landed, and one whose stored counts miss a landed row:
        # neither is a bf2- call, so nothing is added (the live counts are as on main).
        self.stored_run("run-a", hour, None, {})
        self.writes(1, hour + timedelta(seconds=30), prefix="k")
        self.stored_run("run-b", hour + timedelta(minutes=15), hour + timedelta(minutes=16), {})
        self.writes(1, hour + timedelta(minutes=15, seconds=30), prefix="m")
        raw = self.digest()
        self.assertNotIn("backfill_members", raw)
        self.assertNotIn("shopify_customer_created", raw["counts"])

    def test_a_live_run_beside_a_call_adds_nothing_for_the_live_run(self):
        hour = self.now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
        self.stored_run("run-a", hour, None, {})  # killed live run with a landed create
        self.writes(1, hour + timedelta(seconds=30), prefix="k")
        self.stored_call("bf2-a", hour + timedelta(minutes=10), hour + timedelta(minutes=12), {"shopify_customer_created": 1})
        self.writes(1, hour + timedelta(minutes=11), prefix="a")
        raw = self.digest()
        self.assertEqual((raw["counts"]["shopify_customer_created"], raw["backfill_members"]["creates"]), (1, 1))


class Bf2dUncertainInACallTests(Bf2TestCase):
    """G2 Z08: a killed call's open INTENT turns UNCERTAIN at the next live run and keeps its time
    in the call's span. It is not a landed create: an open uncertain write (a stop of its own)."""

    digest = Bf2cKilledCallTests.digest
    three_members = Bf2cKilledCallTests.three_members

    def test_an_uncertain_create_row_in_a_killed_calls_span_is_not_counted_as_landed(self):
        self.shopify = KillOnSecondCreate()
        self.three_members()
        with self.assertRaises(KeyboardInterrupt):
            self.bf2(apply=True, max_creates=3)
        with self.ledger.tx() as conn:
            conn.execute("UPDATE runs SET finished_at = NULL, summary = NULL")  # a process kill
        self.now += timedelta(minutes=15)
        self.run_sync("shopify_to_ac2")  # the next live run: the open INTENT becomes UNCERTAIN (crashed_intent)
        self.assertEqual([tuple(r) for r in self.ledger.conn.execute("SELECT direction, state, code FROM writes ORDER BY created_at, state")],
                         [("ac2_to_shopify", "DONE", "created"), ("ac2_to_shopify", "UNCERTAIN", "crashed_intent")])
        self.now += timedelta(hours=3)
        raw = self.digest()
        part = raw["backfill_members"]
        self.assertEqual({k: part[k] for k in ("calls", "creates", "unfinished", "writes")}, {"calls": 1, "creates": 1, "unfinished": 1, "writes": 2})
        self.assertEqual((raw["counts"]["shopify_customer_created"], raw["open"]["uncertain_writes"]), (1, 1))
        today = self.today()
        stops = _judge(raw, expected=True, window={"from": today, "to": today, "max_per_call": 5, "max_per_hour": 20}, today=today)[0]
        self.assertEqual(stops, ["unfinished_runs", "uncertain_writes"])
        self.assert_private(raw)


class Bf2dUnparsedTests(SyncTestCase):
    """F3 (the G2's probe PE) and the test gaps Z18, Z20, Z22 of the 24-hour bound."""

    def setUp(self):
        super().setUp()
        self.run_sync("ac2_to_shopify", shopify_create_enabled=False)  # as Bf2cUnparsedWindowTests: watermark 0

    bad_rows = Bf2cUnparsedWindowTests.bad_rows
    run15 = Bf2cUnparsedWindowTests.run15

    def skipped(self, result: dict):
        return result["counts"].get("changelog_row_unparsed_skipped")

    def test_pe_a_clock_jump_of_a_day_inside_one_run_still_skips_at_most_five(self):
        # A VM suspended mid-run and resumed a day later: this run's own skips leave the 24-hour
        # list, so only the per-run bound holds the run.
        self.bad_rows(12)
        original = sync.SyncEngine._unparsed_skips_recent

        def recent(engine_self):
            value = original(engine_self)
            self.now += timedelta(hours=25)
            return value

        with mock.patch.object(sync.SyncEngine, "_unparsed_skips_recent", recent):
            result = self.run15()
        self.assertEqual((self.skipped(result), result["alerts"]), (5, ["changelog_row_unparsed"]))

    def test_z18_with_immediate_creates_on_the_list_survives_the_hold_clock_prune(self):
        ids = self.bad_rows(6)
        self.now += timedelta(minutes=15)
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False, immediate_create_enabled=True)
        self.assertEqual(self.skipped(result), 5)
        self.assertEqual(len(json.loads(self.ledger.watermark(sync.CHANGELOG_UNPARSED_SKIPS))), 5)
        self.now += timedelta(minutes=15)
        result = self.run_sync("ac2_to_shopify", shopify_create_enabled=False, immediate_create_enabled=True)  # prunes hold_since: clocks
        self.assertEqual((self.skipped(result), result["alerts"]), (None, ["changelog_row_unparsed"]))
        self.assertEqual(len(json.loads(self.ledger.watermark(sync.CHANGELOG_UNPARSED_SKIPS))), 5)
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), str(ids[4]))

    def test_z20_a_deeply_nested_stored_value_fails_closed(self):
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, sync.CHANGELOG_UNPARSED_SKIPS, "[" * 100000 + "]" * 100000)
        before = self.ledger.watermark("ac2_changelog_id")
        self.bad_rows(1, "BADD")
        result = self.run15()  # no crash: skips nothing, alerts
        self.assertEqual((self.skipped(result), result["alerts"]), (None, ["changelog_row_unparsed"]))
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), before)

    def test_z22_a_future_time_counts_until_24_hours_after_it(self):
        # Pins the current rule: a stored time counts while it is newer than now - 24 hours, so a
        # time ahead of the clock (a clock set ahead, then corrected) counts until 24 hours after it.
        ahead = self.now + timedelta(hours=2)
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, sync.CHANGELOG_UNPARSED_SKIPS, json.dumps([dl.ts(ahead)] * 5))
        ids = self.bad_rows(1, "BADF")
        self.assertEqual(self.skipped(self.run15()), None)  # five within the 24 hours: held
        self.now = ahead + sync.CHANGELOG_UNPARSED_SKIP_WINDOW - timedelta(minutes=15, seconds=1)
        self.assertEqual(self.skipped(self.run15()), None)  # past the time itself, still counted
        self.now += timedelta(seconds=1) - timedelta(minutes=15)
        self.assertEqual(self.skipped(self.run15()), 1)  # exactly 24 hours after it: out
        self.assertEqual(self.ledger.watermark("ac2_changelog_id"), str(ids[0]))



# -- #155 slice FH1: the forms watch (count only; design B8, B9, B12) ---------------------------
# Fake data only: phones from the reserved fake range (sg(n)), emails at example.com, the fake
# names used everywhere in this file. FORMS_SINCE is a fixed Singapore date before T0.

FORMS_SINCE = "2026-10-01"
FORMS_ON = {"forms_watch_enabled": True, "forms_watch_since": FORMS_SINCE}


def fe(n: int) -> str:
    """The email typed on the form by person n (fake)."""

    return f"typed{n:02d}@example.com"


def forms_record(n: int, **overrides) -> tuple:
    """The six copy-record metafields the owner's Flow writes (design 6.1), as (key, value) pairs.
    A value of None leaves the key out."""

    values = {"submission_id": f"sub-{n:04d}", "submitted_at": dl.ts(T0), "email": fe(n), "phone": plus(sg(n)),
              "first_name": "Alpha", "birthday_month": "March"}
    values.update(overrides)
    return tuple((key, value) for key, value in values.items() if value is not None)


def forms_customer(n: int, *, first="Alpha", last="Tester", email=None, phone="sg", tags=("xb-form-signup",), orders="0",
                   amount="default", can_delete=True, state="DISABLED", record=None, metafields="record") -> sync.FormsCustomer:
    """The customer a form entry was attached to (fake). Unused by default (design B9)."""

    return sync.FormsCustomer(
        gid=gid(n), first_name=first, last_name=last, email=email, phone=plus(sg(n)) if phone == "sg" else phone, tags=tuple(tags),
        number_of_orders=orders, amount_spent={"amount": "0.0"} if amount == "default" else amount, can_delete=can_delete, state=state,
        metafields=(forms_record(n, **(record or {})) if metafields == "record" else metafields),
    )


class FormsShopify(FakeShopify):
    """FakeShopify plus the forms read, paged like Shopify: customers in (updatedAt, id) order,
    each with a cursor naming its own position, ``page_size`` per page. ``forms`` is what the tag
    search returns (a candidate list: tests put look-alike tags in it), in list order unless
    ``touch`` moved a customer to the end (updated again). ``updated`` sets an explicit sort value
    (equal values: a tie, ordered by id). ``forms_error`` True fails every page; an int fails
    only that call (1-based)."""

    def __init__(self):
        super().__init__()
        self.forms: list[sync.FormsCustomer] = []
        self.updated: dict[str, float] = {}
        self.forms_searches: list[tuple[str, str | None]] = []
        self.forms_error: bool | int = False
        self.page_size = 50

    def touch(self, *gids: str) -> None:
        top = max([self.updated.get(c.gid, i) for i, c in enumerate(self.forms)] + [0])
        for step, value in enumerate(gids, 1):
            self.updated[value] = top + step

    def ordered(self) -> list:
        return sorted(((float(self.updated.get(c.gid, i)), c.gid, c) for i, c in enumerate(self.forms)), key=lambda e: (e[0], e[1]))

    def forms_page(self, search, after):
        self.forms_searches.append((search, after))
        error = self.forms_error
        if error is True or (not isinstance(error, bool) and error == len(self.forms_searches)):
            raise direct.ShopifyDirectError("shopify_transport_failed")
        entries = self.ordered()
        if after is not None:
            key, value = after.split("|")
            entries = [e for e in entries if (e[0], e[1]) > (float(key), value)]
        page = entries[:self.page_size]
        return [(c, f"{k}|{g}") for k, g, c in page], len(entries) > self.page_size


class FormsTestCase(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.shopify = FormsShopify()

    def forms_engine(self, **overrides) -> sync.SyncEngine:
        return self.engine(**{**FORMS_ON, **overrides})

    def watch(self, **overrides) -> dict:
        """One forms step on its own; returns the run summary's counts."""

        engine = self.forms_engine(**overrides)
        engine.forms_watch()
        self.last_summary = engine.summary
        return dict(engine.summary.counts)

    def outcome(self, item: sync.FormsCustomer, **overrides) -> dict:
        self.shopify.forms = [item]
        counts = self.watch(**overrides)
        return {code: n for code, n in counts.items() if code in sync.FORMS_OUTCOME_CODES or code in sync.FORMS_CLASS_CODES}

    def marks(self) -> dict:
        return {row["name"]: row["value"] for row in self.ledger.conn.execute(
            "SELECT name, value FROM watermarks WHERE substr(name, 1, ?) = ?", (len(sync.FORMS_SEEN_PREFIX), sync.FORMS_SEEN_PREFIX))}


class FormsConfigTests(unittest.TestCase):
    def test_defaults_are_off(self):
        config = make_config()
        self.assertEqual((config.forms_watch_enabled, config.forms_watch_since, config.forms_watch_max_pages), (False, None, 4))
        self.assertEqual(make_config().summary(), make_config(forms_watch_enabled=False, forms_watch_max_pages=4).summary())
        self.assertFalse(any(key.startswith("forms_") for key in make_config().summary()))

    def test_since_is_required_when_on_and_must_be_a_real_date(self):
        with self.assertRaises(dl.DirectLocalError) as caught:
            make_config(forms_watch_enabled=True)
        self.assertEqual(caught.exception.code, "sync_config_forms_watch_since_required")
        for bad in ("2026-13-01", "2026-02-30", "2026/10/01", "20261001", " 2026-10-01", 20261001, True, ""):
            with self.assertRaises(dl.DirectLocalError) as caught:
                make_config(forms_watch_since=bad)
            self.assertEqual(caught.exception.code, "sync_config_forms_watch_since_invalid", bad)
        self.assertEqual(make_config(**FORMS_ON).forms_watch_since, FORMS_SINCE)
        self.assertEqual(make_config(forms_watch_since=FORMS_SINCE).forms_watch_enabled, False)  # a date alone switches nothing on

    def test_switch_and_page_bounds(self):
        for bad in ("true", 1, None):
            with self.assertRaises(dl.DirectLocalError):
                make_config(forms_watch_enabled=bad)
        for bad in (0, 21, True, "4", None, 4.0):
            with self.assertRaises(dl.DirectLocalError) as caught:
                make_config(forms_watch_max_pages=bad)
            self.assertEqual(caught.exception.code, "sync_config_forms_watch_max_pages_invalid")
        self.assertEqual((make_config(forms_watch_max_pages=1).forms_watch_max_pages, make_config(forms_watch_max_pages=20).forms_watch_max_pages), (1, 20))

    def test_check_config_prints_the_keys_only_when_set(self):
        summary = make_config(**FORMS_ON, forms_watch_max_pages=2).summary()
        self.assertEqual((summary["forms_watch_enabled"], summary["forms_watch_since"], summary["forms_watch_max_pages"]), (True, FORMS_SINCE, 2))

    def test_unknown_keys_are_still_refused(self):
        for key in ("forms_watch_namespace", "forms_watch_tag", "forms_heal_enabled"):
            with self.assertRaises(dl.DirectLocalError) as caught:
                make_config(**{key: "xb_form"})
            self.assertEqual(caught.exception.code, "sync_config_keys_invalid")

    def test_the_sync_example_carries_the_keys_at_their_defaults_and_the_live_example_never(self):
        example = example_config("member_sync.example.json")
        self.assertEqual((example["forms_watch_enabled"], example["forms_watch_since"], example["forms_watch_max_pages"]), (False, None, 4))
        self.assertEqual(sync.parse_config(example).summary(), sync.parse_config({k: v for k, v in example.items() if not k.startswith("forms_")}).summary())
        live = example_config("member_sync.live.example.json")
        self.assertFalse(any(key.startswith("forms_") for key in live))  # the live task at an older commit refuses unknown keys

    def test_constants_are_the_flow_contract(self):
        self.assertEqual(sync.FORMS_NAMESPACE, "xb_form")
        self.assertEqual(sync.FORMS_KEYS, ("submission_id", "submitted_at", "email", "phone", "first_name", "birthday_month"))
        self.assertEqual(sync.FORMS_TAG, "xb-form-signup")
        self.assertIn('metafields(namespace: "xb_form", first: 10) { nodes { key value } }', sync.FORMS_QUERY)


class FormsDefaultsOffTests(unittest.TestCase):
    def test_golden_trace_with_the_keys_absent_or_written_out_at_their_defaults(self):
        for settings in (None, {"forms_watch_enabled": False}, {"forms_watch_enabled": False, "forms_watch_max_pages": 4},
                         {"forms_watch_enabled": False, "forms_watch_since": FORMS_SINCE, "forms_watch_max_pages": 20}):
            trace = defaults_off_trace(sync, settings)
            self.assertEqual(trace_digest(trace), GOLDEN_TRACE_SHA256, settings)


class FormsSwitchTests(FormsTestCase):
    def test_switch_off_or_absent_reads_nothing_and_counts_nothing(self):
        self.shopify.forms = [forms_customer(1)]
        for overrides in ({}, {"forms_watch_enabled": False, "forms_watch_since": FORMS_SINCE}):
            result = self.run_sync(**overrides)
            self.assertEqual(self.shopify.forms_searches, [])
            self.assertFalse(any(code.startswith("forms_") for code in result["counts"]))
        self.assertEqual(self.marks(), {})
        self.assertIsNone(self.ledger.watermark(sync.FORMS_WATERMARK))

    def test_on_the_run_reads_after_both_directions_and_counts(self):
        self.shopify.forms = [forms_customer(1)]
        result = self.run_sync(**FORMS_ON)
        self.assertEqual(len(self.shopify.forms_searches), 1)
        self.assertEqual((result["counts"]["forms_records_seen"], result["counts"]["forms_records_new"], result["counts"]["forms_would_heal"]), (1, 1, 1))
        self.assertEqual((result["status"], result["alerts"], result["writes"]), ("completed", [], 0))
        stored = json.loads(self.ledger.conn.execute("SELECT summary FROM runs").fetchone()[0])
        self.assertEqual(stored["counts"]["forms_would_heal"], 1)

    def test_one_direction_only_still_runs_the_watch(self):
        self.shopify.forms = [forms_customer(1)]
        self.run_sync("ac2_to_shopify", **FORMS_ON)
        self.assertEqual(len(self.shopify.forms_searches), 1)

    def test_a_refused_run_reads_nothing(self):
        self.shopify.forms = [forms_customer(1)]

        def refused(*args):
            raise dl.DirectLocalError("shopify_token_missing")

        self.shopify.registrations = refused
        with self.assertRaises(dl.DirectLocalError):
            self.run_sync(**FORMS_ON)
        self.assertEqual(self.shopify.forms_searches, [])
        self.assertEqual(self.marks(), {})

    def test_the_watch_writes_nothing_outside_the_ledger(self):
        self.shopify.forms = [forms_customer(n) for n in (1, 2, 3)]
        self.shopify.add(customer(3, email=fe(3), tags=()))  # K6: the typed email is on another customer
        self.run_sync(**FORMS_ON)
        self.assertEqual((self.shopify.created, self.ac2.creates), ([], []))
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0], 0)
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0], 0)


class FormsClassificationTests(FormsTestCase):
    """One test per row of design B8 (FH1 column), K1-K7 and K9."""

    def test_k1_same_email_with_member_mg_is_ok(self):
        item = forms_customer(1, email=fe(1), tags=("xb-form-signup", "member", "member-mg"))
        self.assertEqual(self.outcome(item), {"forms_ok": 1})
        self.assertEqual(self.shopify.email_reads, [])

    def test_k1_emails_compare_trimmed_and_case_folded(self):
        item = forms_customer(1, email="  TYPED01@Example.COM ", tags=("xb-form-signup", "member-mg"))
        self.assertEqual(self.outcome(item), {"forms_ok": 1})

    def test_k1_a_different_email_is_not_the_same_email(self):
        item = forms_customer(1, email="typed01x@example.com", tags=("xb-form-signup", "member-mg"))
        self.assertEqual(self.outcome(item), {"forms_attached_by_phone": 1, "forms_would_heal": 1})

    def test_k2_same_email_tags_missing_unused_would_heal_tags(self):
        self.assertEqual(self.outcome(forms_customer(1, email=fe(1))), {"forms_same_email_tags_missing": 1, "forms_would_heal_tags": 1})
        self.assertEqual(self.shopify.email_reads, [])

    def test_k2_same_email_tags_missing_used_is_left(self):
        self.assertEqual(self.outcome(forms_customer(1, email=fe(1), orders="2")), {"forms_same_email_tags_missing": 1, "forms_left_used": 1})

    def test_k3_attached_by_phone_unused_would_heal_after_one_email_read(self):
        self.assertEqual(self.outcome(forms_customer(1, email=None)), {"forms_attached_by_phone": 1, "forms_would_heal": 1})
        self.assertEqual(self.shopify.email_reads, [fe(1)])

    def test_k3_attached_by_phone_with_another_email_on_the_customer(self):
        self.assertEqual(self.outcome(forms_customer(1, email="old01@example.com")), {"forms_attached_by_phone": 1, "forms_would_heal": 1})

    def test_k3_first_name_words_inside_a_longer_name(self):
        item = forms_customer(1, first="Mary Ann", last="Lee", record={"first_name": "ann  MARY"})
        self.assertEqual(self.outcome(item), {"forms_attached_by_phone": 1, "forms_would_heal": 1})

    def test_k3_used_is_left_and_needs_no_read(self):
        self.assertEqual(self.outcome(forms_customer(1, state="ENABLED")), {"forms_attached_by_phone": 1, "forms_left_used": 1})
        self.assertEqual(self.shopify.email_reads, [])

    def test_k4_another_first_name_is_another_person(self):
        item = forms_customer(1, record={"first_name": "Bravo"})
        self.assertEqual(self.outcome(item), {"forms_other_person": 1})
        self.assertEqual(self.shopify.email_reads, [])
        self.assertEqual([r["code"] for r in self.last_summary.refs], ["forms_other_person"])
        self.assertTrue(self.last_summary.refs[0]["ref"].startswith("c-"))

    def test_k4_one_extra_word_is_enough(self):
        self.assertEqual(self.outcome(forms_customer(1, record={"first_name": "Alpha Bravo"})), {"forms_other_person": 1})

    def test_k4_holds_for_a_used_account_too(self):
        self.assertEqual(self.outcome(forms_customer(1, orders="3", record={"first_name": "Bravo"})), {"forms_other_person": 1})

    def test_k5_no_name_words_on_either_side_is_held(self):
        for first, last, typed in ((None, None, "Alpha"), ("", " ", "Alpha"), ("--", ".", "Alpha"), ("Alpha", "Tester", "-.-")):
            with self.subTest(first=first, last=last, typed=typed):
                with self.ledger.tx() as conn:
                    conn.execute("DELETE FROM watermarks WHERE substr(name, 1, 11) = 'forms_seen:'")
                item = forms_customer(1, first=first, last=last, record={"first_name": typed})
                self.assertEqual(self.outcome(item), {"forms_held_name_unclear": 1})
                self.assertEqual(self.last_summary.refs[-1]["code"], "forms_held_name_unclear")

    def test_k6_the_typed_email_on_another_customer_is_held(self):
        self.shopify.add(customer(2, email=fe(1).upper(), tags=()))
        self.assertEqual(self.outcome(forms_customer(1)), {"forms_attached_by_phone": 1, "forms_held_email_elsewhere": 1})
        self.assertEqual(self.shopify.email_reads, [fe(1)])
        self.assertEqual(self.last_summary.refs[0]["code"], "forms_held_email_elsewhere")

    def test_k6_the_read_finding_the_customer_itself_is_not_elsewhere(self):
        self.shopify.add(customer(1, email=fe(1), tags=()))  # the index still has C under E (a stale answer)
        self.assertEqual(self.outcome(forms_customer(1)), {"forms_attached_by_phone": 1, "forms_would_heal": 1})

    def test_k6_a_failed_read_leaves_the_record_unmarked_and_the_day_unmoved(self):
        self.shopify.email_read_error = True
        counts = self.outcome(forms_customer(1))
        self.assertEqual(counts, {})
        self.assertEqual(self.watch_counts_incomplete(), 1)
        self.assertEqual(self.marks(), {})
        self.assertIsNone(self.ledger.watermark(sync.FORMS_WATERMARK))
        self.shopify.email_read_error = False
        self.assertEqual(self.outcome(forms_customer(1)), {"forms_attached_by_phone": 1, "forms_would_heal": 1})  # next run decides

    def watch_counts_incomplete(self) -> int:
        return self.last_summary.counts.get("forms_read_incomplete", 0)

    def test_k7_neither_phone_nor_email_is_unclassified(self):
        item = forms_customer(1, phone=plus(sg(9)))
        self.assertEqual(self.outcome(item), {"forms_unclassified": 1})
        self.assertEqual(self.outcome(forms_customer(2, phone=None)), {"forms_unclassified": 1})
        self.assertEqual([r["code"] for r in self.last_summary.refs], ["forms_unclassified"])

    def test_k7_phones_compare_by_digits_only(self):
        item = forms_customer(1, phone="+65 " + local(1)[:4] + "-" + local(1)[4:], record={"phone": local(1)})
        self.assertEqual(self.outcome(item), {"forms_attached_by_phone": 1, "forms_would_heal": 1})

    def test_k9_an_unreadable_record_is_invalid(self):
        self.assertEqual(self.outcome(forms_customer(1, record={"email": "not-an-email"})), {"forms_record_invalid": 1})
        self.assertEqual(self.outcome(forms_customer(2, metafields=None)), {"forms_record_invalid": 1})
        self.assertEqual(self.last_summary.refs, [])  # invalid: counted, no ref

    def test_k8_does_not_occur_and_no_alert_code_ever(self):
        self.shopify.add(customer(6, email=fe(5), tags=()))
        self.shopify.forms = [
            forms_customer(1, email=fe(1), tags=("xb-form-signup", "member-mg")), forms_customer(2, email=fe(2)),
            forms_customer(3, email=fe(3), orders="1"), forms_customer(4), forms_customer(5), forms_customer(7, record={"first_name": "Bravo"}),
            forms_customer(8, first=None, last=None), forms_customer(9, phone=None), forms_customer(10, record={"phone": "12"}),
        ]
        result = self.run_sync(**FORMS_ON)
        self.assertEqual((result["alerts"], result["status"]), ([], "completed"))
        outcomes = {code: n for code, n in result["counts"].items() if code in sync.FORMS_OUTCOME_CODES}
        self.assertEqual(outcomes, {"forms_ok": 1, "forms_would_heal_tags": 1, "forms_left_used": 1, "forms_would_heal": 1,
                                    "forms_held_email_elsewhere": 1, "forms_other_person": 1, "forms_held_name_unclear": 1,
                                    "forms_unclassified": 1, "forms_record_invalid": 1})
        self.assertEqual(sum(outcomes.values()), result["counts"]["forms_records_new"])
        self.assertNotIn("forms_left_healed_before", result["counts"])
        self.assertEqual({r["code"] for r in result["refs"]}, set(sync.FORMS_REF_CODES))
        self.assertTrue(all(r["ref"].startswith("c-") and r["action"] == "skip" and "member_no_masked" not in r for r in result["refs"]))


class FormsUnusedTests(unittest.TestCase):
    """Design B9: unused only when all four fields say so; anything else is used (fail safe)."""

    def unused(self, **overrides) -> bool:
        return sync.forms_unused(forms_customer(1, **overrides))

    def test_the_unused_shape(self):
        self.assertTrue(self.unused())
        self.assertTrue(self.unused(orders=0, amount={"amount": "0"}))
        self.assertTrue(self.unused(amount={"amount": "0.00"}))
        self.assertTrue(self.unused(amount={"amount": 0}))

    def test_number_of_orders(self):
        for value in (None, "1", 1, "00", " 0", "0.0", 0.0, False, "", [], {"count": 0}):
            self.assertFalse(self.unused(orders=value), value)

    def test_amount_spent(self):
        for value in (None, {}, {"amount": None}, {"amount": "0.01"}, {"amount": "1"}, {"amount": "abc"}, {"amount": False},
                      {"amount": 0.0}, {"amount": ""}, {"amount": " 0"}, "0.0", 0, [], {"amount": "NaN"}):
            self.assertFalse(self.unused(amount=value), value)

    def test_can_delete(self):
        for value in (None, False, "true", "True", 1, 0):
            self.assertFalse(self.unused(can_delete=value), value)

    def test_state(self):
        for value in ("ENABLED", "INVITED", "DECLINED", "disabled", " DISABLED", None, "", 0):
            self.assertFalse(self.unused(state=value), value)


class FormsRecordParseTests(unittest.TestCase):
    def parse(self, **overrides):
        return sync.parse_forms_record(forms_record(1, **overrides))

    def test_the_record(self):
        record = self.parse()
        self.assertEqual((record.submission_id, record.submitted_at, record.email, record.phone_digits, record.first_name, record.birthday_month),
                         ("sub-0001", T0, fe(1), sg(1), "Alpha", 3))
        self.assertEqual(repr(record), "FormsRecord()")
        self.assertIsNone(self.parse(birthday_month="").birthday_month)
        self.assertEqual(self.parse(birthday_month="12").birthday_month, 12)

    def test_each_key_missing(self):
        for key in sync.FORMS_KEYS:
            self.assertIsNone(self.parse(**{key: None}), key)

    def test_extra_or_repeated_keys_and_wrong_types(self):
        self.assertIsNone(sync.parse_forms_record(forms_record(1) + (("note", "x"),)))
        self.assertIsNone(sync.parse_forms_record(forms_record(1) + (("email", fe(1)),)))
        self.assertIsNone(sync.parse_forms_record(None))
        self.assertIsNone(sync.parse_forms_record(()))
        for key in sync.FORMS_KEYS:
            self.assertIsNone(self.parse(**{key: 7}), key)

    def test_each_value_too_long(self):
        for key in sync.FORMS_KEYS:
            self.assertIsNone(self.parse(**{key: "x" * (sync.FORMS_VALUE_MAX + 1)}), key)
        self.assertIsNone(self.parse(submission_id="s" * 65))
        self.assertIsNotNone(self.parse(submission_id="s" * 64))
        self.assertIsNone(self.parse(first_name="A" * 101))
        self.assertIsNotNone(self.parse(first_name="A" * 100))

    def test_bad_values(self):
        for overrides in ({"submission_id": ""}, {"submission_id": "sub 1"}, {"submission_id": "sub-é"}, {"submission_id": "sub\n1"},
                          {"submitted_at": "2026-10-21 02:00:00"}, {"submitted_at": "2026-10-21T02:00:00"}, {"submitted_at": "yesterday"},
                          {"submitted_at": ""}, {"email": "typed01example.com"}, {"email": "tÿped@example.com"}, {"email": ""},
                          {"phone": ""}, {"phone": "12"}, {"phone": "+65 1234"}, {"phone": "phone"},
                          {"first_name": ""}, {"birthday_month": "Smarch"}, {"birthday_month": "13"}):
            self.assertIsNone(self.parse(**overrides), overrides)

    def test_accepted_shapes(self):
        self.assertEqual(self.parse(submitted_at="2026-10-21T10:00:00+08:00").submitted_at, T0)
        self.assertIsNotNone(self.parse(submitted_at="2026-10-21T02:00:00.123Z"))
        self.assertEqual(self.parse(phone=local(1)).phone_digits, sg(1))
        self.assertEqual(self.parse(email=" " + fe(1) + " ").email, fe(1))


class FormsReadTests(FormsTestCase):
    def test_the_first_read_starts_at_since_and_a_clean_read_moves_the_day(self):
        self.shopify.forms = [forms_customer(1)]
        self.watch()
        self.assertEqual(self.shopify.forms_searches, [(f"tag:'xb-form-signup' AND updated_at:>='{FORMS_SINCE}'", None)])
        today = self.now.astimezone(sync.SGT).strftime("%Y-%m-%d")
        self.assertEqual(self.ledger.watermark(sync.FORMS_WATERMARK), today)
        self.watch(forms_watch_max_pages=7)
        yesterday = (self.now.astimezone(sync.SGT) - timedelta(days=1)).strftime("%Y-%m-%d")
        self.assertEqual(self.shopify.forms_searches[-1], (f"tag:'xb-form-signup' AND updated_at:>='{yesterday}'", None))

    def test_the_day_never_goes_before_since(self):
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, sync.FORMS_WATERMARK, FORMS_SINCE)
        self.watch()
        self.assertEqual(self.shopify.forms_searches[-1][0], f"tag:'xb-form-signup' AND updated_at:>='{FORMS_SINCE}'")
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, sync.FORMS_WATERMARK, "2026-10-12")
        self.watch(forms_watch_since="2026-10-15")
        self.assertEqual(self.shopify.forms_searches[-1][0], "tag:'xb-form-signup' AND updated_at:>='2026-10-15'")
        for broken in ("", "2026-10-xx", "garbage"):
            with self.ledger.tx() as conn:
                self.ledger.set_watermark(conn, sync.FORMS_WATERMARK, broken)
            self.watch()
            self.assertEqual(self.shopify.forms_searches[-1][0], f"tag:'xb-form-signup' AND updated_at:>='{FORMS_SINCE}'")

    def test_a_read_failure_counts_and_leaves_the_day(self):
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, sync.FORMS_WATERMARK, "2026-10-10")
        self.shopify.forms = [forms_customer(1)]
        self.shopify.forms_error = True
        counts = self.watch()
        self.assertEqual((counts["forms_read_incomplete"], counts["forms_records_seen"], counts["forms_records_new"]), (1, 0, 0))
        self.assertEqual(self.ledger.watermark(sync.FORMS_WATERMARK), "2026-10-10")
        self.assertEqual(self.marks(), {})

    def test_the_page_cap_counts_classifies_what_was_read_and_leaves_the_day(self):
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, sync.FORMS_WATERMARK, "2026-10-10")
        self.shopify.forms = [forms_customer(n) for n in range(1, 53)]  # 52: two pages
        counts = self.watch(forms_watch_max_pages=1)
        self.assertEqual((counts["forms_read_incomplete"], counts["forms_would_heal"]), (1, 50))
        self.assertNotIn("forms_read_stalled", counts)  # it made progress
        self.assertEqual(self.ledger.watermark(sync.FORMS_WATERMARK), "2026-10-10")
        counts = self.watch(forms_watch_max_pages=1)
        self.assertNotIn("forms_read_incomplete", counts)
        self.assertEqual(counts["forms_would_heal"], 2)  # the rest only: the first 50 were never read again
        self.assertNotEqual(self.ledger.watermark(sync.FORMS_WATERMARK), "2026-10-10")

    def test_only_the_exact_tag_is_read(self):
        self.shopify.forms = [forms_customer(1, tags=("xb-form-signup-old",)), forms_customer(2, tags=("xb-form", "signup")),
                              forms_customer(3, tags=()), forms_customer(4, tags=(" XB-Form-Signup ", "member"))]
        counts = self.watch()
        self.assertEqual((counts["forms_records_seen"], counts["forms_records_new"]), (1, 1))
        self.assertEqual(len(self.marks()), 1)

    def test_the_email_read_budget_is_pages_times_fifty(self):
        self.shopify.page_size = 60  # a longer page than asked for: the K6 budget still holds
        self.shopify.forms = [forms_customer(n) for n in range(1, 52)]  # 51 records that each need the K6 read
        counts = self.watch(forms_watch_max_pages=1)
        self.assertEqual((len(self.shopify.email_reads), counts["forms_would_heal"], counts["forms_read_incomplete"]), (50, 50, 1))
        self.assertEqual(len(self.marks()), 50)
        self.assertIsNone(self.ledger.watermark(sync.FORMS_WATERMARK))
        counts = self.watch(forms_watch_max_pages=1)
        self.assertEqual((len(self.shopify.email_reads), counts["forms_would_heal"]), (51, 1))
        self.assertNotIn("forms_read_incomplete", counts)


class FormsSeenMarkTests(FormsTestCase):
    def test_a_seen_submission_is_never_classified_again(self):
        self.shopify.forms = [forms_customer(1), forms_customer(2, record={"first_name": "Bravo"})]
        first = self.watch()
        self.assertEqual((first["forms_records_new"], first["forms_would_heal"], first["forms_other_person"]), (2, 1, 1))
        second = self.watch()
        self.assertEqual((second["forms_records_seen"], second["forms_records_new"]), (2, 0))
        self.assertFalse(set(second) & set(sync.FORMS_OUTCOME_CODES))
        self.assertEqual(len(self.shopify.email_reads), 1)  # the K6 read is not repeated either

    def test_the_mark_holds_a_keyed_digest_the_code_and_the_time_only(self):
        self.shopify.forms = [forms_customer(1)]
        self.watch()
        ((name, value),) = self.marks().items()
        self.assertRegex(name, r"^forms_seen:[0-9a-f]{64}$")
        self.assertEqual(value, f"forms_would_heal|{dl.ts(self.now)}")
        self.assertNotIn("sub-0001", name)

    def test_a_new_submission_on_the_same_customer_is_new(self):
        self.shopify.forms = [forms_customer(1)]
        self.watch()
        self.shopify.forms = [forms_customer(1, record={"submission_id": "sub-0099", "first_name": "Bravo"})]
        self.assertEqual(self.watch()["forms_other_person"], 1)

    def test_an_unreadable_record_is_counted_once(self):
        self.shopify.forms = [forms_customer(1, record={"submission_id": "bad id"})]
        self.assertEqual(self.watch()["forms_record_invalid"], 1)
        self.assertNotIn("forms_record_invalid", self.watch())
        self.shopify.forms = [forms_customer(1, record={"submission_id": "bad id", "first_name": "Bravo"})]  # changed: new
        self.assertEqual(self.watch()["forms_record_invalid"], 1)

    def test_marks_older_than_120_days_are_pruned_at_the_start(self):
        old, kept = "forms_seen:" + "a" * 64, "forms_seen:" + "b" * 64
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO watermarks(name, value, updated_at) VALUES (?, ?, ?)",
                         (old, "forms_ok|x", dl.ts(self.now - timedelta(days=120, seconds=1))))
            conn.execute("INSERT INTO watermarks(name, value, updated_at) VALUES (?, ?, ?)",
                         (kept, "forms_ok|x", dl.ts(self.now - timedelta(days=119))))
            self.ledger.set_watermark(conn, "hold_since:shopify:x", dl.ts(self.now - timedelta(days=300)))  # not ours: kept
        self.shopify.forms_error = True  # pruning happens even when the read fails
        self.watch()
        self.assertEqual(set(self.marks()), {kept})
        self.assertIsNotNone(self.ledger.watermark("hold_since:shopify:x"))

    def test_a_record_older_than_the_marks_is_never_classified(self):
        self.shopify.forms = [forms_customer(1, record={"submitted_at": dl.ts(self.now - timedelta(days=121))})]
        counts = self.watch()
        self.assertEqual((counts["forms_records_seen"], counts["forms_records_new"]), (1, 0))
        self.assertEqual(self.marks(), {})


class FormsSignUpSignalTests(FormsTestCase):
    def pending(self, n: int, code: str = "waiting_for_staff") -> None:
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO shopify_pending(customer_gid, state, code, checks, updated_at) VALUES (?, 'PENDING', ?, 0, ?)",
                         (gid(n), code, dl.ts(self.now)))

    def test_the_first_step_only_counts_and_a_new_row_later_is_a_sign_up(self):
        self.pending(1)
        self.watch()
        self.assertEqual(self.ledger.watermark(sync.FORMS_SIGN_UPS_MARK), "1")
        self.assertIsNone(self.ledger.watermark(sync.FORMS_LAST_SIGN_UP_MARK))
        self.now += timedelta(minutes=15)
        self.pending(2)
        self.watch()
        self.assertEqual(self.ledger.watermark(sync.FORMS_LAST_SIGN_UP_MARK), dl.ts(self.now))
        before = self.now
        self.now += timedelta(minutes=15)
        self.watch()  # nothing new: the time stays
        self.assertEqual(self.ledger.watermark(sync.FORMS_LAST_SIGN_UP_MARK), dl.ts(before))

    def test_an_old_customer_updated_is_not_a_sign_up(self):
        self.watch()
        self.pending(3, "registered_before_cutover")
        self.pending(4, "registration_tag_absent")
        self.watch()
        self.assertIsNone(self.ledger.watermark(sync.FORMS_LAST_SIGN_UP_MARK))

    def test_a_real_sign_up_through_the_run(self):
        self.run_sync(**FORMS_ON)
        self.now += timedelta(minutes=15)
        self.shopify.add(customer(5))
        self.run_sync(**FORMS_ON)
        self.assertEqual(self.ledger.watermark(sync.FORMS_LAST_SIGN_UP_MARK), dl.ts(self.now))


class FormsDigestTests(FormsTestCase):
    def digest(self, **overrides) -> dict:
        return sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config(**overrides))

    def test_absent_when_off_and_nothing_counted(self):
        self.run_sync()
        self.assertNotIn("forms", self.digest())

    def test_present_when_on_even_with_nothing_counted(self):
        self.assertEqual(self.digest(**FORMS_ON)["forms"], {
            "counts": {code: 0 for code in sync.FORMS_DIGEST_CODES}, "not_healed": 0, "would_heal": 0,
            "last_record_at": None, "last_sign_up_at": None})

    def test_present_when_a_run_of_the_period_counted_a_forms_code(self):
        self.shopify.add(customer(2, email=fe(4), tags=()))
        self.shopify.forms = [forms_customer(1, email=fe(1)), forms_customer(3, orders="1"), forms_customer(4),
                              forms_customer(5, record={"first_name": "Bravo"}), forms_customer(6, phone=None),
                              forms_customer(7, first=None, last=None), forms_customer(8)]
        self.run_sync(**FORMS_ON)
        block = self.digest()["forms"]  # the switch is off now: the period's counts still show
        self.assertEqual((block["not_healed"], block["would_heal"]), (5, 2))
        self.assertEqual((block["counts"]["forms_records_new"], block["counts"]["forms_left_used"]), (7, 1))
        self.assertEqual(block["last_record_at"], dl.ts(self.now))
        self.assertIsNone(block["last_sign_up_at"])
        later = sync.ledger_digest(self.temp, hours=24, now=self.now + timedelta(hours=25), config=make_config())
        self.assertNotIn("forms", later)  # out of the period, switch off

    def test_last_sign_up_at(self):
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, sync.FORMS_LAST_SIGN_UP_MARK, dl.ts(T0))
        self.assertEqual(self.digest(**FORMS_ON)["forms"]["last_sign_up_at"], dl.ts(T0))
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, sync.FORMS_LAST_SIGN_UP_MARK, "not a time")
        self.assertIsNone(self.digest(**FORMS_ON)["forms"]["last_sign_up_at"])


class FormsPrivacyTests(FormsTestCase):
    def masked_text(self, value) -> str:
        """The JSON text of ``value`` with this ledger's customer refs masked.

        Customer refs (and the ``forms_seen:`` mark names, masked by the caller) are keyed digests under
        the ledger's random key, so a fixed digit string such as the fake phone prefix "8000" turns up in
        them by chance (it failed CI once). Only the exact refs this ledger makes for the test's
        customers are masked, and no other long hex may be left, so a typed or customer value cannot
        hide behind the mask and new random hex fails here every time instead of now and then."""

        text = json.dumps(value)
        for n in range(1, 100):
            ref = self.ledger.ref("c", gid(n))
            self.assertRegex(ref, rf"\Ac-[0-9a-f]{{{dl.MEMBER_REF_HEX}}}\Z")  # a digest alone, nothing else
            text = text.replace(ref, "c-<ref>")
        self.assertIsNone(re.search(r"[0-9a-f]{12,}", text), "unmasked hex: mask it here or keep it out of the output")
        return text

    def test_no_typed_or_customer_value_in_any_output_stored_summary_mark_or_digest(self):
        self.shopify.add(customer(6, email=fe(2), tags=()))
        self.shopify.forms = [forms_customer(1, email=fe(1), tags=("xb-form-signup", "member-mg")), forms_customer(2),
                              forms_customer(3, record={"first_name": "Bravo"}), forms_customer(4, phone=None),
                              forms_customer(5, first=None, last=None), forms_customer(7, record={"email": "x"})]
        result = self.run_sync(**FORMS_ON)
        stored = [row[0] for row in self.ledger.conn.execute("SELECT summary FROM runs")]
        marks = [[*row] for row in self.ledger.conn.execute("SELECT name, value FROM watermarks")]
        seen = [row for row in marks if row[0].startswith(sync.FORMS_SEEN_PREFIX)]
        self.assertEqual(len(seen), 6)
        for row in seen:  # the name is the digest alone, nothing else
            self.assertRegex(row[0], r"\Aforms_seen:[0-9a-f]{64}\Z")
            row[0] = sync.FORMS_SEEN_PREFIX + "<digest>"
        digest = sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config(**FORMS_ON))
        for value in (result, stored, marks, digest):
            text = self.masked_text(value)
            self.assert_no_pii(text)
            for needle in ("gid://", "@", "Alpha", "Bravo", "March", "sub-000", "typed0", "8000"):
                self.assertNotIn(needle, text)
        self.assertEqual(repr(forms_customer(1)), "FormsCustomer()")


class FormsClientTests(unittest.TestCase):
    client = SyncShopifyClientTests.client

    def node(self, n: int, **overrides) -> dict:
        value = {"id": gid(n), "firstName": "Alpha", "lastName": "Tester", "defaultEmailAddress": None,
                 "defaultPhoneNumber": {"phoneNumber": plus(sg(n))}, "tags": ["xb-form-signup"], "numberOfOrders": "0",
                 "amountSpent": {"amount": "0.0"}, "canDelete": True, "state": "DISABLED",
                 "metafields": {"nodes": [{"key": k, "value": v} for k, v in forms_record(n)]}}
        value.update(overrides)
        return value

    def page(self, items, has_next):
        return _graphql({"customers": {"pageInfo": {"hasNextPage": has_next}, "edges": [{"cursor": c, "node": n} for c, n in items]}})

    def test_the_read_is_pinned_paged_and_reads_only(self):
        search = sync.forms_search("2026-10-01")
        client, sent = self.client([self.page([("c1", self.node(1))], True), self.page([("c2", self.node(2, metafields=None))], False)],
                                   create_enabled=False)
        first, more = client.forms_page(search, None)
        second, last = client.forms_page(search, first[-1][1])
        self.assertEqual((more, last, [c for _, c in first + second]), (True, False, ["c1", "c2"]))
        self.assertEqual([s["query"] for s in sent], [sync.FORMS_QUERY, sync.FORMS_QUERY])
        self.assertEqual([s["variables"] for s in sent], [{"first": 50, "after": None, "search": search}, {"first": 50, "after": "c1", "search": search}])
        customer = first[0][0]
        self.assertEqual(sync.decide_forms(customer, sync.parse_forms_record(customer.metafields)).outcome, "forms_would_heal")
        self.assertIsNone(second[0][0].metafields)
        self.assertIn(sync.FORMS_QUERY, sync.SYNC_READ_QUERIES)
        self.assertTrue(sync.FORMS_QUERY.startswith("query ") and "mutation" not in sync.FORMS_QUERY)
        self.assertIn("edges { cursor node {", sync.FORMS_QUERY)

    def test_shapes_searches_and_cursors_refused(self):
        for bad in ("tag:'member-mg' AND updated_at:>='2026-10-01'", "tag:'xb-form-signup'", "tag:'xb-form-signup' AND updated_at:>='2026-10-01' OR id:1"):
            client, sent = self.client([], create_enabled=False)
            with self.assertRaises(dl.DirectLocalError):
                client.forms_page(bad, None)
            self.assertEqual(sent, [])
        for cursor in ("", "x" * 1025, "c\n1", "cé1", 7):
            client, sent = self.client([], create_enabled=False)
            with self.assertRaises(dl.DirectLocalError):
                client.forms_page(sync.forms_search("2026-10-01"), cursor)
            self.assertEqual(sent, [])
        for answer in ({"customers": None}, {"customers": {"edges": [{"cursor": "c1", "node": {"id": "x"}}], "pageInfo": {"hasNextPage": False}}},
                       {"customers": {"edges": [{"cursor": "", "node": self.node(1)}], "pageInfo": {"hasNextPage": False}}},
                       {"customers": {"edges": [{"node": self.node(1)}], "pageInfo": {"hasNextPage": False}}},
                       {"customers": {"edges": [], "pageInfo": {"hasNextPage": True}}},
                       {"customers": {"edges": [], "pageInfo": {}}},
                       {"customers": {"nodes": [self.node(1)], "pageInfo": {"hasNextPage": False}}}):
            client, _ = self.client([_graphql(answer)], create_enabled=False)
            with self.assertRaises(direct.ShopifyDirectError, msg=answer):
                client.forms_page(sync.forms_search("2026-10-01"), None)
        with self.assertRaises(dl.DirectLocalError):
            sync.forms_search("2026-10-1")


class FormsLedgerTests(FormsTestCase):
    def test_marks_are_ordinary_watermarks_rows_and_the_schema_is_unchanged(self):
        self.shopify.forms = [forms_customer(1)]
        self.run_sync(**FORMS_ON)
        self.assertEqual(self.ledger.conn.execute("PRAGMA user_version").fetchone()[0], 3)
        tables = {row[0] for row in self.ledger.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual(tables, {"meta", "links", "writes", "changelog_seen", "watermarks", "member_snapshots", "ac2_pending", "shopify_pending", "runs"})
        result = self.run_sync()  # the switch off again: the rows stay and change nothing
        self.assertFalse(any(code.startswith("forms_") for code in result["counts"]))
        self.assertEqual(len(self.marks()), 1)


# -- #155 slice FH1b: progress after the page cap (G2 L1), L5, L6 -----------------------------------

class FormsProgressTests(FormsTestCase):
    """G2 L1: a read stopped before the end (page cap, read failure, K6 budget) goes on next run from
    the last customer fully processed: nothing is skipped, nothing is counted twice, and the read
    day moves once a read completes."""

    def cursor(self):
        raw = self.ledger.watermark(sync.FORMS_CURSOR_MARK)
        return None if raw is None else json.loads(raw)

    def test_the_g2_reproducer_new_sign_ups_are_counted_within_the_next_runs(self):
        self.shopify.forms = [forms_customer(n) for n in (1, 2, 3)]
        counts = self.watch()
        self.assertEqual((counts["forms_records_new"], self.ledger.watermark(sync.FORMS_WATERMARK)), (3, "2026-10-22"))
        # 210 tagged customers updated after the read day (a bulk edit, say), each with an old
        # submission already seen elsewhere or new, then three new sign-ups.
        bulk = [forms_customer(n % 99 + 1, record={"submission_id": f"bulk-{n:04d}"}) for n in range(210)]
        bulk = [replace(item, gid=f"gid://shopify/Customer/{800000 + n}") for n, item in enumerate(bulk)]
        fresh = [forms_customer(n, record={"submission_id": f"new-{n:04d}", "first_name": "Bravo"}) for n in (4, 5, 6)]
        self.shopify.forms = self.shopify.forms + bulk + fresh
        self.shopify.touch(*[c.gid for c in bulk + fresh])
        totals = {"forms_other_person": 0}
        runs = 0
        while runs < 3:
            self.now += timedelta(minutes=15)
            counts = self.watch()
            runs += 1
            totals["forms_other_person"] += counts.get("forms_other_person", 0)
            self.assertNotIn("forms_read_stalled", counts)
            if "forms_read_incomplete" not in counts:
                break
        self.assertEqual(runs, 2)  # 213 to read from the read day: 200, then the rest
        self.assertEqual(totals["forms_other_person"], 3)  # the three new sign-ups, once each
        self.assertIsNone(self.cursor())
        counts = self.watch()  # nothing new: nothing counted again
        self.assertEqual(counts["forms_records_new"], 0)

    def test_a_capped_run_keeps_its_position_with_its_day_and_counts_incomplete(self):
        self.shopify.forms = [forms_customer(n) for n in range(1, 56)]
        counts = self.watch(forms_watch_max_pages=1)
        self.assertEqual((counts["forms_read_incomplete"], counts["forms_records_new"]), (1, 50))
        self.assertEqual(self.cursor(), {"day": FORMS_SINCE, "after": self.shopify.forms_searches and "49.0|" + gid(50)})
        counts = self.watch(forms_watch_max_pages=1)
        self.assertEqual(self.shopify.forms_searches[-1][1], "49.0|" + gid(50))
        self.assertEqual((counts["forms_records_new"], counts.get("forms_read_incomplete")), (5, None))

    def test_a_stop_inside_a_page_resumes_at_the_first_customer_not_done(self):
        self.shopify.email_read_error = True
        self.shopify.forms = [forms_customer(1, email=fe(1), tags=("xb-form-signup", "member-mg")), forms_customer(2), forms_customer(3)]
        counts = self.watch()
        self.assertEqual((counts["forms_ok"], counts["forms_records_new"], counts["forms_read_incomplete"]), (1, 1, 1))
        self.assertEqual(self.cursor()["after"], "0.0|" + gid(1))  # customer 2 (its K6 read failed) is not done
        self.shopify.email_read_error = False
        counts = self.watch()
        self.assertEqual(self.shopify.forms_searches[-1][1], "0.0|" + gid(1))
        self.assertEqual((counts["forms_would_heal"], counts["forms_records_new"]), (2, 2))  # customers 2 and 3

    def test_a_tie_on_updated_at_resumes_between_the_tied_customers(self):
        self.shopify.page_size = 60
        self.shopify.forms = [forms_customer(n) for n in range(1, 52)]
        self.shopify.updated = {gid(50): 49.0, gid(51): 49.0}  # 50 and 51 share one updatedAt
        counts = self.watch(forms_watch_max_pages=1)  # the K6 budget (50) stops between them
        self.assertEqual(counts["forms_would_heal"], 50)
        self.assertEqual(self.cursor()["after"], "49.0|" + gid(50))
        counts = self.watch(forms_watch_max_pages=1)
        self.assertEqual(counts["forms_would_heal"], 1)  # 51, the other half of the tie
        self.assertEqual(len(self.marks()), 51)

    def test_a_customer_updated_again_after_being_passed_is_read_again_but_counted_once(self):
        self.shopify.forms = [forms_customer(n) for n in range(1, 56)]
        self.watch(forms_watch_max_pages=1)
        self.shopify.touch(gid(3))  # passed already; moves behind the position
        counts = self.watch(forms_watch_max_pages=1)
        self.assertEqual((counts["forms_records_seen"], counts["forms_records_new"]), (6, 5))

    def test_a_failure_with_no_step_from_a_kept_position_starts_the_day_again(self):
        self.shopify.forms = [forms_customer(n) for n in range(1, 56)]
        self.watch(forms_watch_max_pages=1)
        self.shopify.forms_error = True
        counts = self.watch(forms_watch_max_pages=1)
        self.assertEqual((counts["forms_read_incomplete"], counts["forms_read_stalled"]), (1, 1))
        self.assertIsNone(self.cursor())
        self.shopify.forms_error = False
        counts = self.watch(forms_watch_max_pages=2)
        self.assertEqual((counts["forms_records_seen"], counts["forms_records_new"]), (55, 5))  # read again from the start, counted once

    def test_a_failure_after_some_pages_keeps_the_progress(self):
        self.shopify.page_size = 20
        self.shopify.forms = [forms_customer(n) for n in range(1, 60)]
        self.shopify.forms_error = 2  # the second page fails
        counts = self.watch()
        self.assertEqual((counts["forms_records_new"], counts["forms_read_incomplete"]), (20, 1))
        self.assertNotIn("forms_read_stalled", counts)
        self.assertEqual(self.cursor()["after"], "19.0|" + gid(20))

    def test_a_position_from_another_day_is_not_used(self):
        self.shopify.forms = [forms_customer(n) for n in range(1, 56)]
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, sync.FORMS_CURSOR_MARK, json.dumps({"day": "2026-10-02", "after": "49.0|" + gid(50)}))
        before = len(self.shopify.forms_searches)
        self.watch()
        self.assertEqual(self.shopify.forms_searches[before][1], None)
        for broken in ("not json", "[]", json.dumps({"day": FORMS_SINCE}), json.dumps({"day": FORMS_SINCE, "after": ""}), "[" * 50000):
            with self.ledger.tx() as conn:
                self.ledger.set_watermark(conn, sync.FORMS_CURSOR_MARK, broken)
            with self.ledger.tx() as conn:
                conn.execute("DELETE FROM watermarks WHERE name = ?", (sync.FORMS_WATERMARK,))
            before = len(self.shopify.forms_searches)
            self.watch()
            self.assertEqual(self.shopify.forms_searches[before][1], None, broken[:20])

    def test_stalled_and_incomplete_reach_the_digest(self):
        self.shopify.forms_error = True
        self.run_sync(**FORMS_ON)
        block = sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config(**FORMS_ON))["forms"]
        self.assertEqual((block["counts"]["forms_read_incomplete"], block["counts"]["forms_read_stalled"]), (1, 1))


class FormsFh1bRecordTests(FormsTestCase):
    def test_a_submission_time_more_than_a_day_ahead_is_unreadable(self):
        ahead = self.now + timedelta(days=1, seconds=1)
        self.assertEqual(self.outcome(forms_customer(1, record={"submitted_at": dl.ts(ahead)})), {"forms_record_invalid": 1})
        just = self.now + timedelta(days=1)
        self.assertEqual(self.outcome(forms_customer(2, record={"submitted_at": dl.ts(just)})), {"forms_attached_by_phone": 1, "forms_would_heal": 1})

    def test_an_unreadable_mark_is_never_pruned(self):
        self.shopify.forms = [forms_customer(1, record={"submission_id": "bad id"})]
        self.assertEqual(self.watch()["forms_record_invalid"], 1)
        self.now += timedelta(days=400)
        self.assertNotIn("forms_record_invalid", self.watch())  # the same raw values: never counted again
        self.assertEqual(len(self.marks()), 1)

    def test_a_readable_mark_is_pruned_and_its_record_then_skipped_by_age(self):
        self.shopify.forms = [forms_customer(1, record={"submitted_at": dl.ts(self.now + timedelta(days=1))})]  # the latest allowed
        self.assertEqual(self.watch()["forms_would_heal"], 1)
        self.now += timedelta(days=120, seconds=1)  # the mark goes; the record is 119 days and 1 second old
        counts = self.watch()
        self.assertEqual((len(self.marks()), counts["forms_records_new"]), (0, 0))

    def test_a_foreign_phone_sharing_the_last_8_digits_is_unclassified(self):
        foreign = "+44 20 " + local(1)  # the same last 8 digits, another country
        self.assertEqual(self.outcome(forms_customer(1, phone=foreign)), {"forms_unclassified": 1})

    def test_tag_member_alone_is_not_member_mg(self):
        item = forms_customer(1, email=fe(1), tags=("member", "xb-form-signup"))
        self.assertEqual(self.outcome(item), {"forms_same_email_tags_missing": 1, "forms_would_heal_tags": 1})



# ---------------------------------------------------------------------------
# #268 AC member import, PR-A (G0 design sections 2-3, 5): clean matches only,
# the consent read-back, counts by member type and the private undo/held report.
# Each class names the invariant (N1-N10) it covers.
# ---------------------------------------------------------------------------

IMPORT_DOMAIN = "shop.example.com"  # a fake "own domain" for the refused-domain list


class ImportTestCase(Bf2TestCase):
    def import_call(self, *, apply: bool = False, max_creates: int = 5, claims=None, **overrides) -> dict:
        return self.bf2(apply=apply, max_creates=max_creates, claims=claims, **overrides)

    def outcome(self, result: dict, member_no: str) -> list[str]:
        """The member's codes with a ref; a count-only class gives its count code (one member per scenario)."""

        codes = self.codes_for(result, member_no)
        if codes:
            return codes
        return sorted(code for code in result["counts"] if code in sync.BF2_COUNT_ONLY)

    def fresh(self) -> None:
        self.tearDown()
        self.setUp()


class ImportCleanTableTests(ImportTestCase):
    """N4 (and N1, N5): one row per line of design 2.1-2.2, H1/H5/H6/H7 included.
    A dry run decides each row in a fresh ledger; the result is the member's code."""

    def rows(self):
        today = self.today()
        yesterday = (self.now.astimezone(SGT_TZ) - timedelta(days=1)).strftime("%Y-%m-%d")

        def link_ledger(n, no):
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, gid(n), no, "matched", "test")

        def open_write(no):
            with self.ledger.tx() as conn:
                conn.execute("INSERT INTO writes(write_id, direction, member_no, member_no_key, state, created_at, updated_at) "
                             "VALUES ('write-x', 'ac2_to_shopify', ?, ?, 'UNCERTAIN', ?, ?)", (no, no.casefold(), dl.ts(self.now), dl.ts(self.now)))

        return (
            # 2.1, before any Shopify read
            ("A1", lambda: (self.add("IMP01", phone=plus(sg(1)), email=em(1)), link_ledger(1, "IMP01")), {}, ["bf2_already_linked"]),
            ("A2", lambda: self.add("IMP02", phone=plus(sg(2)), email=em(2)), {"claims": sync.ClaimLinks({gid(2): "imp02"}, {"imp02": gid(2)})},
             ["bf2_claim_linked"]),
            ("A3", lambda: (self.add("IMP03", phone=plus(sg(3)), email=em(3)), open_write("IMP03")), {}, ["bf2_member_held_by_open_write"]),
            ("A4 type", lambda: self.add("IMP04", phone=plus(sg(4)), email=em(4), member_type="Default"), {}, ["bf2_out_of_scope_type"]),
            ("A4 inactive", lambda: self.add("IMP04", phone=plus(sg(4)), email=em(4), active="F"), {}, ["bf2_out_of_scope_inactive"]),
            ("A4 expired", lambda: self.add("IMP04", phone=plus(sg(4)), email=em(4), expiry=yesterday), {}, ["bf2_out_of_scope_expired"]),
            ("A4 MEMBER 2020-01-01 is past: expired", lambda: self.add("IMP04", phone=plus(sg(4)), email=em(4), expiry="2020-01-01"), {},
             ["bf2_out_of_scope_expired"]),
            ("H7 MEMBER blank expiry", lambda: self.add("IMP05", phone=plus(sg(5)), email=em(5), expiry=None), {}, ["bf2_member_expiry_unreadable"]),
            ("H7 MEMBER spaces expiry", lambda: self.add("IMP05", phone=plus(sg(5)), email=em(5), expiry="  "), {}, ["bf2_member_expiry_unreadable"]),
            ("H7 MEMBER 1900-01-01", lambda: self.add("IMP05", phone=plus(sg(5)), email=em(5), expiry="1900-01-01"), {},
             ["bf2_member_expiry_unreadable"]),
            ("H7 MEMBER 2019-12-31", lambda: self.add("IMP05", phone=plus(sg(5)), email=em(5), expiry="2019-12-31"), {},
             ["bf2_member_expiry_unreadable"]),
            ("H7 MEMBER unparseable", lambda: self.add("IMP05", phone=plus(sg(5)), email=em(5), expiry="13/11/2026"), {},
             ["bf2_member_expiry_unreadable"]),
            ("H7 MEMBER trimmed type", lambda: self.add("IMP05", phone=plus(sg(5)), email=em(5), member_type=" MEMBER ", expiry=None), {},
             ["bf2_member_expiry_unreadable"]),
            ("H7 MEMBER today is in", lambda: self.add("IMP06", phone=plus(sg(6)), email=em(6), expiry=today), {}, ["bf2_would_create"]),
            ("H7 MEMBER future is in", lambda: self.add("IMP06", phone=plus(sg(6)), email=em(6), expiry="2099-12-31"), {}, ["bf2_would_create"]),
            ("H7 GUEST blank unchanged", lambda: self.add("IMP06", phone=plus(sg(6)), email=em(6), member_type="GUEST", expiry=None), {},
             ["bf2_would_create"]),
            ("H7 GUEST 1900-01-01 unchanged", lambda: self.add("IMP06", phone=plus(sg(6)), email=em(6), member_type="GUEST", expiry="1900-01-01"),
             {}, ["bf2_would_create"]),
            ("A5", lambda: self.add("IMP07", phone=None, email=None, expiry=today), {}, ["bf2_no_contact"]),
            ("A6", lambda: (self.add("IMP08", phone=plus(sg(8)), email=em(8), expiry=today),
                            self.add("IMP09", "Bravo Other", phone=plus(sg(9)), email=em(8), expiry=today)), {}, ["bf2_email_shared_in_ac2"]),
            ("A7", lambda: (self.add("IMP10", phone=plus(sg(10)), email=em(10), expiry=today),
                            self.add("IMP11", "Bravo Other", phone=local(10), email=em(11), expiry=today)), {}, ["bf2_phone_shared_in_ac2"]),
            ("A8", lambda: (self.add(sg(12), phone=None, email=em(12), expiry=today),
                            self.add(local(12), "Bravo Other", phone=None, email=em(13), expiry=today)), {}, ["bf2_memberno_conflict"]),
            ("A9", lambda: self.add("IMP14", "  ", phone=plus(sg(14)), email=em(14), expiry=today), {}, ["bf2_no_name"]),
            # 2.2, the Shopify reads
            ("B1", lambda: (self.add("IMP15", phone=plus(sg(15)), email=em(15), expiry=today), self.shop(15),
                            self.shopify.add(replace(customer(16, tags=()), phone=plus(sg(15))))), {}, ["bf2_match_question"]),
            ("B2", lambda: (self.add("IMP17", phone=plus(sg(17)), email=em(17), expiry=today), self.shop(17), link_ledger(17, "OTHER17"),
                            self.add("OTHER17", "Zulu Nobody")), {},
             ["bf2_customer_linked_elsewhere"]),
            ("B3", lambda: (self.add("IMP18", phone=plus(sg(18)), email=em(18), expiry=today), self.shop(18)),
             {"claims": sync.ClaimLinks({}, {}, {(gid(18), "imp18"): "2026-11-01T00:00:00Z"})}, ["bf2_pair_answered"]),
            ("B4 emails agree", lambda: (self.add("IMP19", phone=plus(sg(19)), email=em(19), expiry=today), self.shop(19, email=" M19@Example.COM ")),
             {}, ["bf2_left_for_morning_look"]),
            ("B4 customer has no email", lambda: (self.add("IMP19", phone=plus(sg(19)), email=em(19), expiry=today), self.shop(19)), {},
             ["bf2_left_for_morning_look"]),
            ("B4 member has no email", lambda: (self.add("IMP19", phone=plus(sg(19)), email=None, expiry=today), self.shop(19, email=em(20))), {},
             ["bf2_left_for_morning_look"]),
            ("H1 phone link, both emails usable and different", lambda: (self.add("IMP21", phone=plus(sg(21)), email=em(21), expiry=today),
                                                                       self.shop(21, email="someone.else@example.com")), {},
             ["bf2_match_question"]),
            ("B5", lambda: (self.add("IMP22", phone=plus(sg(22)), email=em(22), expiry=today), self.shop(22, first="Bravo", last="Other")), {},
             ["bf2_match_question"]),
            ("C3", lambda: (self.add("IMP23", phone=None, email=em(23), expiry=today), self.shop(23, phone=None, email=em(23))), {},
             ["bf2_left_for_morning_look"]),
            ("C2", lambda: (self.add("IMP24", phone=plus(sg(24)), email=em(24), expiry=today), self.shop(52, email=em(24))), {},
             ["bf2_match_question"]),
            ("C4", lambda: (self.add("IMP26", phone=None, email=em(26), expiry=today), self.shop(26, first="Bravo", last="Other", phone=None, email=em(26))),
             {}, ["bf2_contact_online"]),
            ("D1 phone-only never created", lambda: self.add("IMP27", phone=plus(sg(27)), email=None, expiry=today), {}, ["bf2_phone_only_not_created"]),
            ("D2", lambda: self.add("IMP28", phone=plus(sg(28)), email=em(28), expiry=today, no_shopify=True), {}, ["bf2_declined_not_created"]),
            ("D4", lambda: self.add("IMP29", phone=plus(sg(29)), email=em(29), expiry=today), {}, ["bf2_would_create"]),
        )

    def target(self, setup_result) -> str:
        first = setup_result[0] if isinstance(setup_result, tuple) else setup_result
        return first.member_no

    def test_each_row_of_the_clean_table(self):
        for name, setup, kwargs, expected in self.rows():
            with self.subTest(row=name):
                self.fresh()
                member_no = self.target(setup())
                result = self.import_call(**kwargs)
                self.assertEqual(self.outcome(result, member_no), expected)
                self.assertEqual(self.shopify.created, [])  # a dry run never writes
                self.assert_private(result)

    def test_H5_every_placeholder_local_part_is_held_in_any_case(self):
        today = self.today()
        self.assertEqual(sync.IMPORT_PLACEHOLDER_EMAIL_LOCAL_PARTS,
                         frozenset({"na", "nil", "none", "no", "noemail", "nomail", "null", "test", "xxx", "abc", "-", "."}))
        for n, local_part in enumerate(sorted(sync.IMPORT_PLACEHOLDER_EMAIL_LOCAL_PARTS), start=1):
            for variant in (local_part, local_part.upper(), " " + local_part.title()):
                with self.subTest(variant=variant):
                    self.fresh()
                    member = self.add(f"IMH5{n:02d}", phone=plus(sg(n)), email=f"{variant}@example.com", expiry=today)
                    self.shop(n, email=f"{local_part}@example.com")  # would link by phone (emails agree): still held
                    self.assertEqual(self.outcome(self.import_call(), member.member_no), ["bf2_email_placeholder"])

    def test_H5_refused_domain_is_held_and_other_domains_pass(self):
        today = self.today()
        member = self.add("IMH501", phone=None, email="Real.Person@SHOP.example.com", expiry=today)
        other = self.add("IMH502", phone=None, email="real.person@example.com", expiry=today)
        sub = self.add("IMH503", phone=None, email="real.person@mail.shop.example.com", expiry=today)  # exact domain only
        result = self.import_call(import_refused_email_domains=[IMPORT_DOMAIN])
        self.assertEqual(self.outcome(result, member.member_no), ["bf2_email_placeholder"])
        self.assertEqual(self.outcome(result, other.member_no), ["bf2_would_create"])
        self.assertEqual(self.outcome(result, sub.member_no), ["bf2_would_create"])
        self.assertEqual(self.outcome(self.import_call(), member.member_no), ["bf2_would_create"])  # no list: the domain passes

    def test_H5_a_real_local_part_containing_a_placeholder_word_passes(self):
        today = self.today()
        for n, address in enumerate(("nana@example.com", "test.user@example.com", "no.reply.person@example.com", "abc1@example.com"), start=1):
            with self.subTest(address=address):
                self.fresh()
                member = self.add(f"IMH6{n:02d}", phone=None, email=address, expiry=today)
                self.assertEqual(self.outcome(self.import_call(), member.member_no), ["bf2_would_create"])

    def test_H6_every_placeholder_name_is_held_with_spacing_and_case_variants(self):
        today = self.today()
        self.assertEqual(sync.IMPORT_PLACEHOLDER_NAMES,
                         frozenset({"cash", "cash sales", "walk in", "walkin", "customer", "guest", "member", "test", "staff", "na", "nil"}))
        for n, name in enumerate(sorted(sync.IMPORT_PLACEHOLDER_NAMES), start=1):
            for variant in (name, name.upper(), "  " + name.title().replace(" ", "   ") + " "):
                with self.subTest(variant=variant):
                    self.fresh()
                    member = self.add(f"IMH6{n:02d}", variant, phone=None, email=em(n), expiry=today)
                    self.assertEqual(self.outcome(self.import_call(), member.member_no), ["bf2_name_placeholder"])

    def test_H6_real_names_pass(self):
        today = self.today()
        for n, name in enumerate(("Cash Tan", "Walker In", "Guest Lee", "Alpha Tester", "Na Li"), start=1):
            with self.subTest(name=name):
                self.fresh()
                member = self.add(f"IMH7{n:02d}", name, phone=None, email=em(n), expiry=today)
                self.assertEqual(self.outcome(self.import_call(), member.member_no), ["bf2_would_create"])

    def test_H1_holds_on_apply_and_writes_nothing(self):
        member = self.add("IMH101", phone=plus(sg(1)), email=em(1), expiry=self.today())
        self.shop(1, email="someone.else@example.com")
        result = self.import_call(apply=True)
        self.assertEqual(self.outcome(result, member.member_no), ["bf2_match_question"])
        self.assertEqual((self.link_rows(), self.shopify.created), ({}, []))


class ImportMatchRuleTests(ImportTestCase):
    """#268 row 85: the import makes an online account only for a member nobody online may be, by the one matching
    rule on both whole lists. Links come from the morning's look."""

    MEMBER = "IMM01"

    def world(self, *, online=None, **shop) -> None:
        self.fresh()
        self.add(self.MEMBER, **{"phone": plus(sg(1)), "email": em(1), **shop})
        if online is not None:
            self.shopify.add(replace(customer(1, tags=(), email=em(1)), **online))

    def held(self, code: str, **kwargs) -> None:
        """Dry and applied alike: this one code, and nothing made or linked."""

        for apply in (False, True):
            result = self.import_call(apply=apply, **kwargs)
            self.assertEqual((self.outcome(result, self.MEMBER), result["complete"]), ([code], True))
            self.assertEqual((self.shopify.created, self.link_rows()), ([], {}))
            self.assert_private(result)

    def test_every_answer_of_the_rule_but_nobody_stops_the_create(self):
        other, blank = {"first_name": "Bravo", "last_name": "Other"}, {"first_name": None, "last_name": None}
        near = plus(sg(1)[:-1] + "9")
        look, ask, online = "bf2_left_for_morning_look", "bf2_match_question", "bf2_contact_online"
        for label, account, shop, code in (
                ("email and mobile, another name", other, {}, look),
                ("email and name, the mobile one digit off", {"phone": near}, {}, look),
                ("email and name, no mobile online", {"phone": None}, {}, look),
                ("the email is all there is online", {"phone": None, **blank}, {}, look),
                ("mobile and name, another email", {"email": em(7)}, {}, ask),
                ("email and name, another mobile", {"phone": plus(sg(30))}, {}, ask),
                ("email, the mobile one digit off, another name", {"phone": near, **other}, {}, ask),
                ("the mobile one digit off and the name", {"phone": near, "email": em(7)}, {}, ask),
                ("the mobile, another name, no email online", {"email": None, **other}, {}, ask),
                ("the email with a sign after it", {"phone": None}, {"email": em(1) + ";"}, look),
                ("a mobile only the lists can read", {"email": em(7)}, {"phone": local(1)[:4] + "*" + local(1)[4:]}, ask),
                ("the email, another name, no mobile", {"phone": None, **other}, {}, online)):
            with self.subTest(label):
                self.world(online=account, **shop)
                self.held(code)

    def test_two_online_accounts_that_fit_are_a_question(self):
        self.world(online={"phone": None})
        self.shopify.add(customer(2, phone=plus(sg(1)), tags=()))
        self.held("bf2_match_question")

    def test_nobody_fits_and_the_account_is_made_once(self):
        self.world(online={"phone": plus(sg(30)), "email": em(30)})  # the same name alone is nobody
        self.assertEqual(self.outcome(self.import_call(), self.MEMBER), ["bf2_would_create"])
        self.import_call(apply=True)
        self.import_call(apply=True)
        self.assertEqual([c["email"] for c in self.shopify.created], [em(1)])
        self.assertEqual({no: row[1:] for no, row in self.link_rows().items()}, {self.MEMBER: ("created_in_shopify", "bf2_created")})

    def ask(self, member_no: str, code: str = "match_other_mobile") -> str:
        self.ledger.record_missed_match(gid(1), member_no, code, signed_up=None, member_created=None, names_match=True)
        return self.ledger.ref("c", f"match:{gid(1)}:{member_no.casefold()}")

    def test_an_open_question_and_an_answered_pair_stop_the_create_whatever_the_records_say_now(self):
        apart = {"phone": plus(sg(30)), "email": em(30)}
        for label, answer, code in (("open", False, "bf2_match_question"), ("NOT SAME", True, "bf2_pair_answered")):
            with self.subTest(label):
                self.world(online=apart)
                ref = self.ask(self.MEMBER)
                if answer:
                    self.assertTrue(self.ledger.dismiss_missed_match(ref, apply=True)["dismissed"])
                self.held(code)
        self.world(online=apart)
        self.held("bf2_pair_answered", claims=sync.ClaimLinks({}, {}, {(gid(1), "imm01"): "2026-11-01T00:00:00Z"}))

    def test_an_account_that_is_another_members_in_either_ledger_stops_the_create(self):
        for label, claims in (("the sync's", None), ("the member core's", sync.ClaimLinks({gid(1): "imm09"}, {"imm09": gid(1)}))):
            with self.subTest(label):
                self.world(online={"email": em(7)})
                self.add("IMM09", "Zulu Nobody")
                if claims is None:
                    with self.ledger.tx() as conn:
                        self.ledger.add_link(conn, gid(1), "IMM09", "matched", "test")
                for apply in (False, True):
                    self.assertEqual(self.outcome(self.import_call(apply=apply, claims=claims), self.MEMBER), ["bf2_customer_linked_elsewhere"])
                self.assertEqual(self.shopify.created, [])

    def test_an_undone_pair_stops_the_create(self):
        self.world(online={"phone": plus(sg(30)), "email": em(30)})
        self.ledger.mark_undo_readers_ready()
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(1), self.MEMBER, "matched", sync.MATCH_RULE_LINK_CODE)
        refs = {"customer_ref": self.ledger.ref("c", gid(1)), "member_ref": self.ledger.ref("m", "imm01")}
        self.assertEqual(sync.undo_link_pair(self.ledger, claims=sync.ClaimLinks({}, {}), **refs, apply=True)["result"], "undone")
        for apply in (False, True):
            self.assertEqual(self.outcome(self.import_call(apply=apply), self.MEMBER), ["bf2_pair_answered"])
        self.assertEqual(self.shopify.created, [])

    def test_an_account_made_after_the_list_was_read_stops_the_create(self):
        for label, account in (("by mobile", {"email": em(7), "first_name": "Bravo"}), ("by email", {"phone": None, "first_name": "Bravo"})):
            with self.subTest(label):
                self.world()
                real = self.shopify.all_customers

                def lists(*args, **kwargs):
                    found = real(*args, **kwargs)
                    self.shopify.add(replace(customer(1, tags=(), email=em(1)), **account))
                    return found

                with mock.patch.object(self.shopify, "all_customers", lists):
                    result = self.import_call(apply=True)
                self.assertEqual((self.outcome(result, self.MEMBER), self.shopify.created), (["bf2_contact_online"], []))

    def test_a_list_that_was_not_read_to_its_end_makes_nobody(self):
        for label in ("a page fails", "the shop answers nobody", "the member list fails", "the question file cannot be read"):
            with self.subTest(label):
                self.world()
                if label == "a page fails":
                    self.shopify.full_read_error = direct.ShopifyDirectError("shopify_transport_failed")
                elif label == "the shop answers nobody":
                    self.shopify.customers.clear()
                elif label == "the member list fails":
                    self.ac2.scan_error = True
                else:
                    patcher = mock.patch.object(sync.SyncLedger, "asked_pairs", side_effect=dl.DirectLocalError("member_match_file_unreadable"))
                    patcher.start()
                    self.addCleanup(patcher.stop)
                for apply in (False, True):
                    result = self.import_call(apply=apply)
                    self.assertEqual((result["stopped"], result["complete"], result["population"], self.shopify.created),
                                     ("bf2_read_incomplete", False, {}, []))

    def test_a_member_like_one_that_got_its_account_in_this_call_is_held(self):
        for apply in (False, True):
            with self.subTest(apply=apply):
                self.world()
                self.add("IMM02", phone=plus(sg(1)[:-1] + "9"), email=em(2))  # the same name, one digit off: keyed twice?
                self.add("IMM03", "Bravo Other", phone=plus(sg(1)[:-1] + "8"), email=em(3))
                result = self.import_call(apply=apply)
                self.assertEqual(self.codes_for(result, "IMM02"), ["bf2_customer_linked_elsewhere"])
                self.assertEqual([c["email"] for c in self.shopify.created], [em(1), em(3)] if apply else [])

    def test_an_email_with_a_sign_after_it_is_shared_and_never_sent(self):
        self.world(email=em(1) + ";")
        self.held("bf2_email_stray_sign")
        self.add("IMM02", "Bravo Other", phone=plus(sg(2)), email=em(1))
        self.assertEqual(self.codes_for(self.import_call(), "IMM02"), ["bf2_email_shared_in_ac2"])

    def test_any_sign_beside_an_email_is_shown_to_staff_not_counted_as_no_email(self):
        """Row 119: also a sign that makes the whole box unreadable as an email."""

        mail = em(1)
        for typed in (mail + " ;", mail + " ,", mail + "\t", mail + "\n", mail + "\r\n", mail + "\u200b", mail + "\ufeff", mail + "\u00a0", mail + "\uff1b",
                      "\t" + mail, f"{mail}; {em(2)}", f"{mail} {em(2)}", f"{mail} (old)"):
            with self.subTest(typed=ascii(typed)):
                self.world(email=typed)
                self.held("bf2_email_stray_sign")
        for typed in (None, "", "  ", "-", "no mail"):  # nothing to correct
            with self.subTest(typed=typed):
                self.world(email=typed)
                self.held("bf2_phone_only_not_created")

    def test_an_email_box_with_an_at_sign_and_no_clean_email_is_shown_to_staff(self):
        """Row 124: with a mobile and without one; also an "@" typed full-width."""

        mail = em(1)
        for typed in ("broken@", "@example.com", mail.replace(".com", ",com"), mail.replace("@", " @"), mail.replace("@", "@ "), mail.replace("@", "@@"),
                      mail.replace("@", "\u200b@"), mail.replace("@", "\uff20"), f"{mail}&{em(2)}"):
            for phone in (plus(sg(1)), None):
                with self.subTest(typed=ascii(typed), phone=phone):
                    self.world(email=typed, phone=phone)
                    self.held("bf2_email_stray_sign")

    def test_an_email_shopify_would_refuse_is_shown_to_staff_and_the_import_goes_on(self):
        """Row 150: the fake shop refuses such a domain, as Shopify did; a refused create stops the call."""

        real = self.shopify.create_customer.__func__

        def create(shop, customer_input):
            if "_" in customer_input["email"].partition("@")[2]:
                raise sync.ShopifyCreateRejected("shopify_create_rejected", "shopify_user_errors_email")
            return real(shop, customer_input)

        with mock.patch.object(type(self.shopify), "create_customer", create):
            for phone in (plus(sg(1)), None):
                with self.subTest(phone=phone):
                    self.world(email="m01@my_shop.example.com", phone=phone)
                    self.add("IMM02", "Bravo Other", phone=plus(sg(22)), email=em(2))
                    dry = self.import_call()
                    self.assertEqual((self.codes_for(dry, self.MEMBER), dry["counts"]["bf2_would_create"]), (["bf2_email_stray_sign"], 1))
                    result = self.import_call(apply=True)
                    self.assertEqual((self.codes_for(result, self.MEMBER), result["stopped"], result["complete"]), (["bf2_email_stray_sign"], None, True))
                    self.assertEqual([c["email"] for c in self.shopify.created], [em(2)])

    def test_somebody_online_who_fits_a_member_with_such_an_email_is_a_question(self):
        """Row 150: an email that cannot be used is not "no email": the mobile and the name alone never link."""

        member = sync.match_member(ac2m(sg(1), "Alpha Tester", phone=plus(sg(1)), email="m01@my_shop.example.com"))
        (answer,) = member_match.decide([sync.match_customer(replace(customer(1, tags=(), email=em(1)), first_name="Alpha", last_name="Tester"))], [member])
        self.assertEqual((answer.result, answer.question), (member_match.ASK, member_match.SAME_MOBILE_OTHER_EMAIL))

    def test_what_is_known_without_a_search_uses_up_no_search(self):
        self.world(email=None)
        self.add("IMM02", phone=plus(sg(22)), email=em(2))
        self.shop(22)
        self.add("IMM03", phone=plus(sg(33)), email=em(3))
        result = self.import_call(backfill_members_lookups_per_call=1)
        self.assertEqual((result["complete"], self.shopify.email_reads), (True, [em(3)]))
        self.assertEqual(result["population"], {"scanned": 3, "bf2_phone_only_not_created": 1, "bf2_left_for_morning_look": 1, "bf2_needs_lookup": 1})


class AskedFieldsShopify:
    """The world of a ``FakeShopify`` through the real client: Shopify answers only the fields a query asks for."""

    def __init__(self, world):
        self.world, self.late = world, []
        self.client = sync.SyncShopifyClient(
            create_enabled=False, shop_domain=DOMAIN, api_version="2026-07",
            token_provider=direct.StaticTokenProvider("shpat_synthetic_token_value_0001"), transport=self.answer, sleep=lambda s: None)

    @staticmethod
    def node(item: sync.ShopifyCustomer, query: str) -> dict:
        full = {"id": item.gid, "firstName": item.first_name, "lastName": item.last_name, "tags": list(item.tags),
                "defaultPhoneNumber": item.phone and {"phoneNumber": item.phone}, "defaultEmailAddress": item.email and {"emailAddress": item.email}}
        return {key: value for key, value in full.items() if re.search(rf"\b{key}\b", query)}

    def answer(self, url, body, headers, timeout):
        request = json.loads(body)
        query, variables, everybody = request["query"], request["variables"], list(self.world.customers.values())
        if query == sync.CUSTOMERS_QUERY:
            data = {"customers": {"nodes": [self.node(c, query) for c in everybody], "pageInfo": {"hasNextPage": False, "endCursor": None}}}
            for item in self.late:
                self.world.add(item)
        elif query == sync.PHONE_LOOKUP_QUERY:
            data = {"customers": {"nodes": [self.node(c, query) for c in everybody if c.phone and variables["search"] == f"phone:{c.phone}"]}}
        else:
            data = {"customerByIdentifier": next((self.node(c, query) for c in everybody if c.email == variables["email"]), None)}
        return _graphql(data)


class ImportOnTheRealClientTests(ImportTestCase):
    """#268 row 108: one mobile and name with two emails is held with what Shopify really answers."""

    def test_two_emails_for_one_person_are_held(self):
        for label, late, code in (("in the list", False, "bf2_match_question"), ("made since", True, "bf2_contact_online")):
            with self.subTest(label):
                self.fresh()
                self.add("IMQ01", phone=plus(sg(1)), email=em(1))
                shop = AskedFieldsShopify(self.shopify)
                account = customer(1, email=em(7), tags=())
                if late:
                    shop.late.append(account)
                else:
                    self.shopify.add(account)
                self.shopify = shop.client
                self.assertEqual(self.outcome(self.import_call(), "IMQ01"), [code])

    def test_the_search_by_phone_brings_the_email(self):
        self.shopify.add(customer(1, email=em(7), tags=()))
        self.assertEqual([(c.gid, c.email) for c in AskedFieldsShopify(self.shopify).client.find_by_phone(plus(sg(1)))], [(gid(1), em(7))])


class ImportBirthDateGuardTests(ImportTestCase):
    """#268 row 41: AutoCount's placeholder birth dates (1753-01-01,
    1900-01-01) give no birthday month and are counted; every other date
    gives its month, whatever the year (owner, 22 Dec 2026: only the month
    matters)."""

    TEXT = Bf2CreateInputTests.TEXT

    def months(self) -> dict[str, str | None]:
        """Each created customer's birthday month by email (None: no month sent)."""

        return {c["email"]: next((m["value"] for m in c["metafields"] if m["key"] == self.TEXT["key"]), None) for c in self.shopify.created}

    def call(self, **kwargs) -> dict:
        return self.import_call(birthday_month_metafield=self.TEXT, **kwargs)

    def test_a_placeholder_birth_date_is_created_without_a_month_and_counted(self):
        for n, dob in enumerate(("1753-01-01", "1900-01-01", "1900-12-31"), 1):
            self.add(f"IMPB{n:02d}", phone=plus(sg(11 * n)), email=em(n), dob=dob)
        dry = self.call()
        self.assertEqual((dry["counts"]["bf2_would_create"], dry["counts"]["bf2_dob_placeholder"]), (3, 3))
        self.assertEqual(self.shopify.created, [])
        result = self.call(apply=True)
        self.assertEqual(self.months(), {em(n): None for n in range(1, 4)})
        self.assertEqual((result["counts"]["bf2_created"], result["counts"]["bf2_dob_placeholder"]), (3, 3))
        self.assert_private(result)

    def test_a_real_birth_date_keeps_its_month_and_is_not_counted(self):
        # 2000-01-01 stays January: the sync itself writes 2000-MM-01. A year
        # in the future is a typing slip; the month still counts.
        cases = {"1990-05-20": "May", "2000-03-01": "March", "2000-01-01": "January", "1901-01-01": "January",
                 f"{self.now.year + 2}-11-15": "November"}
        for n, dob in enumerate(cases, 1):
            self.add(f"IMPB{n:02d}", phone=plus(sg(11 * n)), email=em(n), dob=dob)
        for result in (self.call(), self.call(apply=True)):
            self.assertNotIn("bf2_dob_placeholder", result["counts"])
        self.assertEqual(self.months(), {em(n): month for n, month in enumerate(cases.values(), 1)})

    def test_only_a_member_that_is_created_is_counted(self):
        self.add("IMPB01", phone=plus(sg(1)), email=em(1), dob="1900-01-01")  # linked: no month is sent
        self.shop(1, email=em(1))
        self.add("IMPB02", phone=plus(sg(2)), email=None, dob="1900-01-01")  # phone only: never created
        self.add("IMPB03", phone=plus(sg(33)), email=em(3), dob="1900-01-01")
        self.shopify.create_mode = "rejected"
        for result in (self.call(), self.call(apply=True)):
            self.assertEqual(result["counts"].get("bf2_dob_placeholder", 0), result["counts"].get("bf2_would_create", 0))
        self.assertEqual(result["stopped"], "bf2_create_rejected")

    def test_the_shared_month_rule(self):
        # The birthday fill tool calls it too.
        for dob, name, number in (("1753-01-01", None, None), ("1900-01-01", None, None), ("1900-12-31", None, None), ("1901-01-01", "January", "1"),
                                  ("2000-01-01", "January", "1"), ("2999-02-15", "February", "2")):
            with self.subTest(dob=dob):
                self.assertEqual((sync.birthday_metafield_value(dob, "single_line_text_field"), sync.birthday_metafield_value(dob, "number_integer")),
                                 (name, number))
                self.assertEqual(sync.dob_placeholder(dob), name is None)
        self.assertFalse(sync.dob_placeholder(None))  # an empty box: no month, not a placeholder date


class ImportForeignMemberNoTests(ImportTestCase):
    """#268 row 41 (owner, 18 Dec 2026: a foreign number is read in full): with
    no usable MobilePhone, a member number that is a foreign mobile is the
    member's phone, in the import only."""

    OTHER_FOREIGN = "44" + "7700" + "900" + "123"  # a number reserved for fiction

    def test_searched_and_sent_in_full(self):
        for member_no, digits in ((FOREIGN_DIGITS, FOREIGN_DIGITS), (" " + FOREIGN_DIGITS + " ", FOREIGN_DIGITS), ("+" + FOREIGN_DIGITS, FOREIGN_DIGITS),
                                  (self.OTHER_FOREIGN, self.OTHER_FOREIGN), ("+" + NINE_DIGITS, NINE_DIGITS), (plus(sg(1)), sg(1))):
            with self.subTest(member_no_length=len(member_no), plus="+" in member_no):
                self.fresh()
                self.add(member_no, phone=None, email=em(1))
                searched = []
                real = self.shopify.find_by_phone
                self.shopify.find_by_phone = lambda number: (searched.append(number), real(number))[1]
                self.assertEqual(self.import_call()["counts"]["bf2_would_create"], 1)
                self.assertEqual((searched, self.shopify.created), ([plus(digits)], []))
                result = self.import_call(apply=True)
                self.assertEqual([c["phone"] for c in self.shopify.created], [plus(digits)])
                self.assertEqual(result["stopped"], None)  # the consent read-back knows a phone was sent
                self.assertNotIn(digits, json.dumps(result))

    def test_the_customer_who_holds_the_number_is_left_for_the_morning_look(self):
        self.add(FOREIGN_DIGITS, phone=None, email=None)
        self.shopify.add(customer(1, phone=plus(FOREIGN_DIGITS), tags=()))
        self.assertEqual(self.import_call(apply=True)["counts"], {"bf2_left_for_morning_look": 1})
        self.assertEqual(self.link_rows(), {})

    def test_another_name_on_the_number_is_held(self):
        self.add(FOREIGN_DIGITS, phone=None, email=em(1))
        self.shopify.add(customer(1, first="Bravo", last="Other", phone=plus(FOREIGN_DIGITS), tags=()))
        self.assertEqual(self.outcome(self.import_call(apply=True), FOREIGN_DIGITS), ["bf2_match_question"])
        self.assertEqual(self.shopify.created, [])

    def test_a_number_that_is_not_a_phone_sends_no_phone(self):
        for member_no in ("M0001", "12345", GENERATOR_LIKE, NINE_DIGITS, "0" + FOREIGN_DIGITS, sg(1) + "2", FOREIGN_DIGITS + "AT", FOREIGN_DIGITS[:-1] + "-1",
                          "1" * 16, "+" + "12345", "+0" + FOREIGN_DIGITS):
            with self.subTest(length=len(member_no), first=member_no[0]):
                self.fresh()
                self.add(member_no, phone=None, email=em(1))
                self.assertEqual(self.import_call(apply=True)["counts"]["bf2_created"], 1)
                self.assertNotIn("phone", self.shopify.created[0])

    def test_mobile_phone_still_wins(self):
        self.add(FOREIGN_DIGITS, phone=plus(sg(1)), email=em(1))
        self.import_call(apply=True)
        self.assertEqual([c["phone"] for c in self.shopify.created], [plus(sg(1))])

    def test_a_number_two_members_hold_is_held_for_both(self):
        for first, second in ((FOREIGN_DIGITS, "+" + FOREIGN_DIGITS), ("+" + FOREIGN_DIGITS, "IMPF02")):
            with self.subTest(second_is_plus=second.startswith("+")):
                self.fresh()
                self.add(first, phone=None, email=em(1))
                self.add(second, "Bravo Other", phone=plus(FOREIGN_DIGITS) if second == "IMPF02" else None, email=em(2))
                result = self.import_call(apply=True)
                self.assertEqual((result["counts"]["bf2_phone_shared_in_ac2"], self.shopify.created), (2, []))

    def test_a_shared_number_with_a_digit_added_is_held_not_sent(self):
        # Staff key a family member as the number + a digit 2-9; that is nobody's phone.
        for holder, kwargs in ((FOREIGN_DIGITS, {}), ("+" + FOREIGN_DIGITS, {}), ("IMPF01", {"phone": plus(FOREIGN_DIGITS)})):
            with self.subTest(holder_length=len(holder)):
                self.fresh()
                self.add(holder, email=em(1), **kwargs)
                self.add(FOREIGN_DIGITS + "2", "Bravo Other", phone=None, email=em(2))
                result = self.import_call(apply=True)
                self.assertEqual(self.outcome(result, FOREIGN_DIGITS + "2"), ["bf2_phone_shared_in_ac2"])
                self.assertEqual([c["phone"] for c in self.shopify.created], [plus(FOREIGN_DIGITS)])

    def test_a_number_under_a_plus_member_number_is_held_whatever_that_members_mobile(self):
        # Row 43: the other member's own MobilePhone is a different number.
        for holder in ("+" + FOREIGN_DIGITS, "+" + FOREIGN_DIGITS[:2] + " " + FOREIGN_DIGITS[2:]):
            for mine, kwargs in ((FOREIGN_DIGITS, {"phone": None}), ("IMPF02", {"phone": plus(FOREIGN_DIGITS)}), (FOREIGN_DIGITS + "2", {"phone": None})):
                with self.subTest(spaced=" " in holder, mine_length=len(mine)):
                    self.fresh()
                    self.add(holder, phone=plus(sg(9)), email=em(1))
                    self.add(mine, "Bravo Other", email=em(2), **kwargs)
                    result = self.import_call(apply=True)
                    self.assertEqual(self.outcome(result, mine), ["bf2_phone_shared_in_ac2"])
                    self.assertEqual([c["phone"] for c in self.shopify.created], [plus(sg(9))])

    def test_a_singapore_number_with_digits_added_is_held_not_sent(self):
        # Row 44: another member's 8 digits plus 2 or more is nobody's phone.
        for holder, phone in (("IMPF01", plus(sg(1))), (local(1), None), (sg(1), None), ("+" + sg(1), None), (local(1) + "AT", None), (local(1), plus(sg(9))),
                              (FOREIGN_DIGITS, plus(sg(1)))):
            for mine in (local(1) + "12", local(1) + "1234567", "+" + local(1) + "12", "+" + local(1) + "1"):
                with self.subTest(holder_length=len(holder), mine_length=len(mine), plus=mine[0] == "+"):
                    self.fresh()
                    self.add(holder, phone=phone, email=em(1))
                    self.add(mine, "Bravo Other", phone=None, email=em(2))
                    result = self.import_call(apply=True)
                    self.assertEqual(self.outcome(result, mine), ["bf2_phone_shared_in_ac2"])
                    self.assertNotIn(plus(mine.lstrip("+")), [c.get("phone") for c in self.shopify.created])

    def test_a_plus_65_number_typed_with_a_gap_is_held_with_digits_added(self):
        # Row 49: a space or dash inside the 8 digits; that member's own MobilePhone is empty or another number.
        for holder in plus_65_typed_with_a_gap(1):
            for phone in (None, plus(sg(9))):
                for mine in (local(1) + "12", "+" + local(1) + "1"):
                    with self.subTest(space=" " in holder, dash="-" in holder, holder_length=len(holder), phone=phone is not None, plus=mine[0] == "+"):
                        self.fresh()
                        self.add(holder, phone=phone, email=em(1))
                        self.add(mine, "Bravo Other", phone=None, email=em(2))
                        result = self.import_call(apply=True)
                        self.assertEqual(self.outcome(result, mine), ["bf2_phone_shared_in_ac2"])
                        self.assertNotIn(plus(mine.lstrip("+")), [c.get("phone") for c in self.shopify.created])

    def test_foreign_numbers_that_share_their_first_digits_are_sent(self):
        # Row 44: nobody holds the 8 digits themselves, so nothing is held;
        # a foreign MobilePhone is never read as a number with digits added.
        first, second = local(1) + "12", local(1) + "13"
        self.add(first, phone=None, email=em(1))
        self.add(second, "Bravo Other", phone=plus(sg(9)), email=em(2))
        self.import_call(apply=True)
        self.assertEqual([c["phone"] for c in self.shopify.created], [plus(first), plus(sg(9))])
        self.fresh()
        self.add("IMPF01", phone=plus(sg(1)), email=em(1))
        self.add("IMPF02", "Bravo Other", phone=plus(first), email=em(2))
        self.import_call(apply=True)
        self.assertEqual([c["phone"] for c in self.shopify.created], [plus(sg(1)), plus(first)])

    def test_an_email_customer_with_another_phone_is_held(self):
        # Row 45 a.
        self.add(FOREIGN_DIGITS, phone=None, email=em(1))
        self.shop(2, email=em(1))
        self.assertEqual(self.outcome(self.import_call(apply=True), FOREIGN_DIGITS), ["bf2_match_question"])
        self.assertEqual((self.link_rows(), self.shopify.created), ({}, []))

    def test_a_live_create_sent_without_a_phone_settles_by_an_import_call_and_by_the_live_run(self):
        # Row 45 b: the live run read no phone from this member number.
        for settle in (lambda: self.import_call(apply=True), lambda: self.run_sync("ac2_to_shopify")):
            self.fresh()
            self.run_sync("ac2_to_shopify")  # ChangeLog watermark
            self.ac2.add(ac2m(FOREIGN_DIGITS, email=em(1)), log=True)
            self.shopify.create_mode = "uncertain"
            self.assertEqual(self.run_sync("ac2_to_shopify")["counts"]["shopify_create_uncertain"], 1)
            self.shopify.create_mode = "ok"
            self.now += timedelta(minutes=61)
            self.assertEqual(settle()["counts"].get("uncertain_write_settled_not_found"), 1)

    def test_exactly_ten_digits_are_read(self):
        # Row 45 c.
        ten = FOREIGN_DIGITS[:10]
        self.add(ten, phone=None, email=em(1))
        self.import_call(apply=True)
        self.assertEqual([c["phone"] for c in self.shopify.created], [plus(ten)])

    def test_only_a_digit_2_to_9_added_to_a_member_number_is_held(self):
        # Row 45 d and e: 0 and 1 are never added by staff, and a MobilePhone
        # is a number a person typed in the phone box.
        for digit in "0123456789":
            for in_mobile in (False, True):
                with self.subTest(digit=digit, in_mobile=in_mobile):
                    self.fresh()
                    self.add(FOREIGN_DIGITS, phone=None, email=em(1))
                    longer = FOREIGN_DIGITS + digit
                    self.add("IMPF02" if in_mobile else longer, "Bravo Other", phone=plus(longer) if in_mobile else None, email=em(2))
                    self.import_call(apply=True)
                    held = digit in "23456789" and not in_mobile
                    self.assertEqual([c["phone"] for c in self.shopify.created], [plus(FOREIGN_DIGITS)] + ([] if held else [plus(longer)]))

    def uncertain_create(self) -> None:
        self.add(FOREIGN_DIGITS, phone=None, email=em(1))
        self.shopify.create_mode = "uncertain"
        self.assertEqual(self.import_call(apply=True)["stopped"], "bf2_create_uncertain")
        self.shopify.create_mode = "ok"

    def test_an_uncertain_create_settles_by_an_import_call_and_by_the_live_run(self):
        for settle in (lambda: self.import_call(apply=True), lambda: self.run_sync("ac2_to_shopify")):
            for landed, code in ((True, "uncertain_write_resolved_linked"), (False, "uncertain_write_settled_not_found")):
                with self.subTest(code=code):
                    self.fresh()
                    self.uncertain_create()
                    if landed:
                        self.shopify.add(customer(1, first="Alpha Tester", last=None, phone=plus(FOREIGN_DIGITS), email=em(1), tags=()))
                    self.now += timedelta(minutes=61)
                    self.assertEqual(settle()["counts"].get(code), 1)

    def test_an_uncertain_create_stays_open_after_the_phone_changed(self):
        self.uncertain_create()
        self.ac2.members[0] = replace(self.ac2.members[0], mobile_phone=plus(sg(2)))
        self.now += timedelta(minutes=61)
        self.assertEqual(self.import_call(apply=True)["counts"]["uncertain_write_identity_changed"], 1)

    def test_a_refused_create_is_held_and_not_sent_again(self):
        self.add(FOREIGN_DIGITS, phone=None, email=em(1))
        self.shopify.create_mode = "rejected"
        self.assertEqual(self.import_call(apply=True)["stopped"], "bf2_create_rejected")
        self.shopify.create_mode = "ok"
        self.assertEqual(self.outcome(self.import_call(apply=True), FOREIGN_DIGITS), ["bf2_create_rejected_held"])
        self.assertEqual(self.shopify.created, [])

    def test_the_live_run_still_reads_no_phone_from_a_foreign_member_number(self):
        self.run_sync("ac2_to_shopify")
        self.shopify.add(customer(1, phone=plus(FOREIGN_DIGITS), tags=()))
        self.ac2.add(ac2m(FOREIGN_DIGITS, email=em(2)), log=True)
        result = self.run_sync("ac2_to_shopify")
        self.assertEqual((result["counts"]["shopify_customer_created"], self.links().get(gid(1))), (1, None))
        self.assertNotIn("phone", self.shopify.created[0])


def sg_typed_loosely(n: int) -> tuple[str, ...]:
    """#268 row 58: ``sg(n)`` as staff could type it as a member number."""

    first, last = local(n)[:4], local(n)[4:]
    en_dash, long_dash, minus = "\u2013", "\u2014", "\u2212"
    return (f"(+65) {first} {last}", f"(65) {first} {last}", f"+65 {first}{en_dash}{last}", f"+65{long_dash}{first}{long_dash}{last}", f"+65 {first}{minus}{last}",
            f"+65 {first} {last}-2", f"+65 {first} {last} AT", f"+65 {first} {last} (son)", f"+65{first} {last}23",
            f"65 {first} {last}", f"65-{first}-{last}", f"0065 {first} {last}", f"00 65 {first}{last}", f"{first} {last}", f"{first}-{last}",
            f"{first} {last}-2", f"{first} {last} AT", f" {first} {last}")


class ImportTypedSingaporeNumberTests(ImportTestCase):
    """#268 row 58 (PR 587 G2 L1): the shared-number hold and the count see another member's Singapore
    number however staff typed it. A real foreign number is still sent in full."""

    MADE_UP = local(1) + "12"  # the other member's 8 digits with two more

    def test_a_made_up_number_is_held(self):
        for typed in sg_typed_loosely(1):
            for phone in (None, "+99", plus(sg(2))):
                with self.subTest(shape=re.sub("[0-9]", "9", typed), phone=phone is not None):
                    self.fresh()
                    self.add(typed, "Bravo Other", phone=phone, email=None)
                    self.add(self.MADE_UP, phone=None, email=em(1))
                    result = self.import_call(apply=True)
                    self.assertEqual((self.codes_for(result, self.MADE_UP), self.shopify.created), (["bf2_phone_shared_in_ac2"], []))

    def test_the_count_shows_it(self):
        for typed in sg_typed_loosely(1):
            with self.subTest(shape=re.sub("[0-9]", "9", typed)):
                group = sync.member_number_count([ac2m(typed), ac2m(self.MADE_UP)], frozenset(), ("MEMBER",), "2026-10-22")["to_import"]
                self.assertEqual((group["starts_with_singapore_number"], group["held"]), (1, 1))

    def test_the_number_itself_is_shared_too(self):
        # As a "+65" member number already was (row 43): the same number held by two members.
        for typed in sg_typed_loosely(1):
            with self.subTest(shape=re.sub("[0-9]", "9", typed)):
                self.fresh()
                self.add(typed, "Bravo Other", phone=None, email=None)
                self.add("IMPT01", phone=plus(sg(1)), email=em(1))
                result = self.import_call(apply=True)
                self.assertEqual((self.codes_for(result, "IMPT01"), self.shopify.created), (["bf2_phone_shared_in_ac2"], []))

    def test_real_foreign_numbers_are_sent_in_full_beside_every_shape(self):
        # The numbers of ImportForeignMemberNoTests and more countries, each beside a Singapore number.
        foreign = (FOREIGN_DIGITS, "44" + "7700" + "900" + "123", "1" + "202" + "555" + "0123", "61" + "491" + "570" + "006", "33" + "6" + "0000" + "0001",
                   "62" + "812" + "0000" + "00001", "86" + "138" + "0000" + "0000", "852" + "9000" + "0001", "91" + "90000" + "00001", "81" + "90" + "0000" + "0001",
                   "971" + "50" + "000" + "0001")
        for digits in foreign:
            for number in (digits, "+" + digits):
                with self.subTest(length=len(digits), code=digits[:2], plus=number[0] == "+"):
                    self.fresh()
                    for n, typed in enumerate(sg_typed_loosely(1), start=10):
                        self.add(typed, f"Bravo Other{n}", phone=None, email=None)
                    self.add(number, phone=None, email=em(1))
                    self.import_call(apply=True)
                    self.assertEqual([c["phone"] for c in self.shopify.created], [plus(digits)])

    def test_a_longer_number_with_a_gap_is_not_a_singapore_number(self):  # row 62
        # A longer number typed with a gap after its fourth digit: the 8 digits it starts with must stand alone.
        # (Without a gap another rule holds it: the 8 digits are inside the member number.)
        head = NINE_DIGITS[:8]
        for typed in (f"{head[:4]} {NINE_DIGITS[4:]}", f"{head[:4]}-{NINE_DIGITS[4:]}", f"{head[:4]} {NINE_DIGITS[4:]} AT", f"{head[:4]} {NINE_DIGITS[4:]}{'0' * 7}"):
            with self.subTest(shape=re.sub("[0-9]", "9", typed)):
                self.fresh()
                self.add(typed, "Bravo Other", phone=None, email=None)
                self.add(head + "12", phone=None, email=em(1))
                self.import_call(apply=True)
                self.assertEqual([item["phone"] for item in self.shopify.created], [plus(head + "12")])
                group = sync.member_number_count([ac2m(typed), ac2m(head + "12")], frozenset(), ("MEMBER",), "2026-10-22")["to_import"]
                self.assertEqual((group["starts_with_singapore_number"], group["held"]), (0, 0))

    def test_a_foreign_number_in_fours_with_a_word_after_it_is_not_a_singapore_number(self):  # row 61
        head = "86" + "12" + "0000"  # the first 8 digits read alone are a Singapore number
        for word in ("AT", " AT", " (AT)", "-AT"):
            with self.subTest(word=word):
                self.fresh()
                self.add(f"{head[:4]} {head[4:]} 0001{word}", "Bravo Other", phone=None, email=None)
                self.add(head + "0002", phone=None, email=em(1))
                self.import_call(apply=True)
                self.assertEqual([item["phone"] for item in self.shopify.created], [plus(head + "0002")])

    def test_a_foreign_number_typed_with_gaps_is_not_a_singapore_number(self):
        # Two foreign numbers with the same first 8 digits, one of them typed with gaps, brackets or words.
        head, tail = FOREIGN_DIGITS[:8], FOREIGN_DIGITS[8:]
        other = head + str((int(tail[0]) + 5) % 10) + tail[1:]
        a, b, c = FOREIGN_DIGITS[:2], FOREIGN_DIGITS[2:4], FOREIGN_DIGITS[4:]
        for typed in (f"{a}{b} {c[:3]} {c[3:]}", f"{a} {b} {c}", f"+{a} {b}-{c}", f"(+{a}) {b} {c}", f"00{a} {b} {c}", f"+{a} {b} {c} AT", f"00{a} {b} {c} AT",
                      f"{head[:4]} {head[4:]} {tail}"):
            with self.subTest(shape=re.sub("[0-9]", "9", typed)):
                self.fresh()
                self.add(typed, "Bravo Other", phone=None, email=None)
                self.add(other, phone=None, email=em(1))
                self.import_call(apply=True)
                self.assertEqual([item["phone"] for item in self.shopify.created], [plus(other)])


class MemberNumberCountTests(GoLiveTestCase):
    """#268 row 44: ``member-number-count``, the read-only count of member
    numbers that are 10 to 15 digits alone."""

    NONE_YET = {"members": 0, "with_email": 0, "by_country_code_and_length": {}, "consecutive": {"runs": 0, "numbers": 0, "longest_run": 0},
                "starts_with_singapore_number": 0, "held": 0}

    def count(self, members, linked=()) -> dict:
        return sync.member_number_count(members, frozenset(linked), ("MEMBER",), "2026-10-22")

    def test_each_long_member_number_is_in_exactly_one_class(self):
        result = self.count([
            ac2m("M0001"), ac2m(local(1)), ac2m(NINE_DIGITS), ac2m("+" + FOREIGN_DIGITS), ac2m("1" * 16), ac2m(FOREIGN_DIGITS + "AT"),  # not counted
            ac2m(FOREIGN_DIGITS + "5", phone=plus(sg(2))), ac2m(sg(3)), ac2m("0" + FOREIGN_DIGITS), ac2m(sg(4) + "2"), ac2m(" " + FOREIGN_DIGITS + " "),
            ac2m(FOREIGN_DIGITS + "7", phone="not a phone")])
        self.assertEqual((result["scanned"], result["long_member_numbers"]), (12, 6))
        self.assertEqual(result["classes"], {"mobile_phone_used": 1, "singapore_number": 1, "not_a_phone": 2, "read_as_phone": 2})

    def test_lengths_country_codes_runs_and_singapore_starts(self):
        base = int(FOREIGN_DIGITS)
        members = [ac2m(str(base + step), email=em(1) if step == 0 else None) for step in (0, 1, 2, 10, 11, 20)]
        members += [ac2m("IMPN01", phone=plus(sg(1))), ac2m(local(1) + "12"), ac2m("999" + "0000" + "0001"), ac2m("1" + "202" + "555" + "0123")]
        group = self.count(members)["read_as_phone"]
        self.assertEqual(group, {
            "members": 9, "with_email": 1, "by_country_code_and_length": {"1": {"11": 1}, "60": {"11": 6}, "none": {"10": 1, "11": 1}},
            "consecutive": {"runs": 2, "numbers": 5, "longest_run": 3}, "starts_with_singapore_number": 1, "held": 1})

    def test_ten_to_fifteen_digits_are_counted(self):
        # Row 51: the shortest and the longest full number.
        numbers = [(FOREIGN_DIGITS + "5555")[:size] for size in (9, 10, 15)] + ["1" * 16]
        result = self.count([ac2m(number) for number in numbers])
        self.assertEqual((result["long_member_numbers"], result["read_as_phone"]["by_country_code_and_length"]), (2, {"60": {"10": 1, "15": 1}}))

    def test_an_unusable_email_is_no_email(self):
        # Row 51.
        numbers = [str(int(FOREIGN_DIGITS) + step) for step in (0, 20, 40)]
        members = [ac2m(number, email=email) for number, email in zip(numbers, (em(1), "not an email", " "))]
        self.assertEqual(self.count(members)["to_import"]["with_email"], 1)

    def test_a_plus_65_number_typed_with_a_gap_is_seen(self):
        # Row 49.
        for holder in plus_65_typed_with_a_gap(1):
            with self.subTest(space=" " in holder, dash="-" in holder, holder_length=len(holder)):
                group = self.count([ac2m(holder), ac2m(local(1) + "12")])["to_import"]
                self.assertEqual((group["members"], group["starts_with_singapore_number"], group["held"]), (1, 1, 1))

    def test_to_import_is_the_unlinked_members_in_scope(self):
        numbers = [str(int(FOREIGN_DIGITS) + step) for step in (0, 20, 40, 60, 80, 100)]
        members = [ac2m(numbers[0]), ac2m(numbers[1]), ac2m(numbers[2], member_type="GUEST"), ac2m(numbers[3], active="F"),
                   ac2m(numbers[4], expiry="2026-10-21"), ac2m(numbers[5], expiry=None)]
        result = self.count(members, linked=[numbers[1]])
        self.assertEqual((result["read_as_phone"]["members"], result["to_import"]["members"]), (6, 1))
        self.assertEqual(self.count([])["to_import"], self.NONE_YET)

    def test_the_country_codes(self):
        for digits, code in ((sg(1), "65"), ("12025550123", "1"), ("77000000001", "7"), ("85500000001", "855"), ("8000000112", None),
                             ("9990000001", None), ("38300000001", "383"), ("2100000000", None)):
            self.assertEqual(sync.country_code(digits), code)
        for code in sync.COUNTRY_CODES:  # no code starts another
            self.assertFalse({code[:size] for size in range(1, len(code))} & sync.COUNTRY_CODES, code)

    def test_the_command_reads_only_beside_a_running_sync(self):
        root = self.private_root()
        config = config_value(state_root=str(root), shopify_create_member_types=["MEMBER"])
        ledger = sync.SyncLedger(root, clock=lambda: self.now)  # the live run holds the lock
        self.addCleanup(ledger.close)
        ledger.init_meta(autocount_book=TEST_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        with ledger.tx() as conn:
            ledger.add_link(conn, gid(1), FOREIGN_DIGITS, "matched", "test")
        rows = [{"member_no": number, "name": "Alpha Tester", "mobile_phone": None, "email_address": em(1), "dob": None, "member_type": "MEMBER",
                 "is_active": "T", "expiry_date": "2099-12-31", "no_shopify": 0} for number in (FOREIGN_DIGITS, self.other())]
        operations = []

        def read(client, operation, request):
            operations.append((operation, request))
            return {"members": rows}

        before = {name: ledger.conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in ("links", "writes", "runs", "watermarks")}
        with mock.patch.object(sync.SyncBridgeClient, "_read", read), \
                mock.patch.object(direct, "UrllibTransport", side_effect=AssertionError("Shopify")), \
                mock.patch.object(sync.SyncBridgeClient, "_start", side_effect=AssertionError("child")):
            code, screen = self.cli("member-number-count", config=config)
        self.assertEqual((code, operations), (0, [("sync-member-scan", {"after_member_no": ""})]))
        self.assertEqual((screen["status"], screen["member_core_ledger"], screen["read_as_phone"]["members"], screen["to_import"]["members"]),
                         ("ok", "not_configured", 2, 1))
        for private in (FOREIGN_DIGITS, self.other(), "Alpha", "example.com"):
            self.assertNotIn(private, json.dumps(screen))
        self.assertEqual({name: ledger.conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in before}, before)

    @staticmethod
    def other() -> str:
        return ImportForeignMemberNoTests.OTHER_FOREIGN

    def test_a_member_linked_only_in_the_member_core_is_linked(self):
        root = self.private_root()
        ledger = sync.SyncLedger(root, clock=lambda: self.now)
        ledger.init_meta(autocount_book=TEST_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        ledger.close()
        config = make_config()
        self.assertEqual(sync.linked_member_keys(root, config, sync.ClaimLinks({gid(1): "x"}, {"x": gid(1)})), frozenset({"x"}))
        self.assertEqual(sync.linked_member_keys(root, config, None), frozenset())

    def test_a_missing_or_other_ledger_is_refused_before_any_login(self):
        root = self.private_root()
        with mock.patch.object(sync, "build_ac2_client", side_effect=AssertionError("login")):
            config = config_value(state_root=str(root))
            self.assertEqual(self.cli("member-number-count", config=config), (2, {"status": "refused", "code": "sync_ledger_missing"}))
            ledger = sync.SyncLedger(root, clock=lambda: self.now)
            ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN)
            ledger.close()
            self.assertEqual(self.cli("member-number-count", config=config), (2, {"status": "refused", "code": "sync_ledger_binding_mismatch"}))

    def count_root(self) -> Path:
        """A private state root with an empty ledger for the test book."""

        root = self.private_root()
        ledger = sync.SyncLedger(root, clock=lambda: self.now)
        ledger.init_meta(autocount_book=TEST_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        ledger.close()
        return root

    def test_a_ledger_of_an_unknown_version_is_refused_before_any_login(self):
        # Row 51.
        root = self.count_root()
        for version in (1, sync.SCHEMA_VERSION + 1):
            conn = sqlite3.connect(root / sync.LEDGER_FILE)
            conn.execute(f"PRAGMA user_version={version}")
            conn.close()
            with self.subTest(version=version), mock.patch.object(sync, "build_ac2_client", side_effect=AssertionError("login")):
                self.assertEqual(self.cli("member-number-count", config=config_value(state_root=str(root))),
                                 (2, {"status": "refused", "code": "sync_ledger_schema_unsupported"}))

    def test_a_state_folder_others_can_open_is_refused_before_any_login(self):
        # Row 51: a real folder with the default access of its parent.
        holder = Path(tempfile.mkdtemp(prefix="xb-member-sync-open-"))
        self.addCleanup(shutil.rmtree, holder, True)
        root = holder / "state"
        root.mkdir()
        root.chmod(0o755)
        shutil.copy2(self.count_root() / sync.LEDGER_FILE, root / sync.LEDGER_FILE)
        with mock.patch.object(sync, "build_ac2_client", side_effect=AssertionError("login")):
            code, screen = self.cli("member-number-count", config=config_value(state_root=str(root)))
        self.assertEqual((code, screen["status"]), (2, "refused"))
        self.assertRegex(screen["code"], "^state_root_")

    def test_today_is_the_singapore_date(self):
        # Row 51: 21 Oct 16:30 UTC is 22 Oct in Singapore, so a member whose last day was 21 Oct has expired.
        config = config_value(state_root=str(self.count_root()), shopify_create_member_types=["MEMBER"])
        rows = [{"member_no": number, "name": "Alpha Tester", "mobile_phone": None, "email_address": em(1), "dob": None, "member_type": "MEMBER",
                 "is_active": "T", "expiry_date": expiry, "no_shopify": 0} for number, expiry in ((FOREIGN_DIGITS, "2026-10-21"), (self.other(), "2026-10-22"))]
        with mock.patch.object(sync.SyncBridgeClient, "_read", lambda *_: {"members": rows}), \
                mock.patch.object(dl, "utc_now", return_value=datetime(2026, 10, 21, 16, 30, tzinfo=timezone.utc)):
            code, screen = self.cli("member-number-count", config=config)
        self.assertEqual((code, screen["read_as_phone"]["members"], screen["to_import"]["members"]), (0, 2, 1))


class ImportRefusedDomainsConfigTests(unittest.TestCase):
    """H5's config reader is default-deny (design 5, I1b): a list of at most 20 lowercase domains, each
    ``^[a-z0-9.-]{3,253}$`` with a dot inside and no empty label; every other value is refused. The
    hostile values mirror the Toolkit's hostile-inputs families that apply to a JSON string list
    (line breaks, invisible and look-alike characters, whitespace, case, large input)."""

    CODE = "sync_config_import_refused_email_domains_invalid"

    def test_absent_means_none_and_valid_lists_parse(self):
        self.assertIsNone(make_config().import_refused_email_domains)
        self.assertNotIn("import_refused_email_domains", make_config().summary())  # check-config unchanged when absent
        self.assertEqual(make_config(import_refused_email_domains=[]).import_refused_email_domains, ())
        value = make_config(import_refused_email_domains=["shop.example.com", "example.org"])
        self.assertEqual(value.import_refused_email_domains, ("shop.example.com", "example.org"))
        self.assertEqual(value.summary()["import_refused_email_domains"], ["shop.example.com", "example.org"])
        self.assertEqual(len(make_config(import_refused_email_domains=[f"d{n}.example.com" for n in range(20)]).import_refused_email_domains), 20)

    def test_hostile_values_are_refused(self):
        cp = chr
        hostile = (
            "shop.example.com", ["Shop.example.com"], ["shop.example.com "], [" shop.example.com"], ["shop.example.com\r"],
            ["shop.example.com\n"], ["shop.example" + cp(0x85) + "com"], ["shop.example" + cp(0x2028) + "com"],
            [cp(0xfeff) + "shop.example.com"], ["shop" + cp(0x200b) + ".example.com"], ["shop.example" + cp(0xa0) + ".com"],
            ["sh" + cp(0x0441) + "op.example.com"], ["shop.ex\tample.com"], ["@shop.example.com"], ["user@shop.example.com"],
            ["shop_example.com"], ["shop.example.com/"], ["*.example.com"], [".example.com"], ["example.com."], ["shop..example.com"],
            ["-shop.example.com"], ["localhost"], ["ab"], ["a" * 250 + ".com"], [""], [None], [1], [True], [["shop.example.com"]],
            [{"domain": "shop.example.com"}], ["shop.example.com", "shop.example.com"], [f"d{n}.example.com" for n in range(21)],
            {"shop.example.com": True}, 5, True,
        )
        for bad in hostile:
            with self.subTest(bad=repr(bad)[:60]), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(import_refused_email_domains=bad)
            self.assertEqual(caught.exception.code, self.CODE)

    def test_live_apply_is_refused_while_the_list_is_not_stated(self):
        """N7: on the live book an applied call needs the list stated ([] is a statement): the H5
        domain rule must never be skipped by a forgotten key."""

        config = live_config(backfill_members_enabled=True, shopify_create_enabled=True)
        ledger_root = Path(tempfile.mkdtemp(prefix="xb-import-live-"))
        self.addCleanup(shutil.rmtree, ledger_root, True)
        ledger = sync.SyncLedger(ledger_root, clock=lambda: T0, check_custody=False)
        self.addCleanup(ledger.close)
        ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        shopify, ac2 = FakeShopify(), Bf2Ac2()
        shopify.add(NOBODY)
        ac2.add(ac2m("IMX01", email=None))
        engine = sync.SyncEngine(ledger, config, shopify=shopify, ac2=ac2)
        with self.assertRaises(dl.DirectLocalError) as caught:
            engine.backfill_members(apply=True, max_creates=1)
        self.assertEqual(caught.exception.code, "import_refused_email_domains_unset")
        self.assertEqual((ac2.scans, shopify.created), ([], []))
        stated = sync.SyncEngine(ledger, replace(config, import_refused_email_domains=()), shopify=shopify, ac2=ac2)
        self.assertTrue(stated.backfill_members(apply=True, max_creates=1)["complete"])
        test_book = make_config(backfill_members_enabled=True, shopify_create_enabled=True)
        self.assertIsNone(test_book.import_refused_email_domains)  # the test book (P0 probe) is not refused


class ImportConsentReadBackTests(ImportTestCase):
    """N3 (C1): after each DONE create one read of the customer's email and SMS marketing state;
    anything other than NOT_SUBSCRIBED stops the call (exit 3) and the summary."""

    def create_one(self, *, phone=True, **answer) -> dict:
        self.add("IMC01", phone=plus(sg(1)) if phone else None, email=em(1), expiry=self.today())
        self.add("IMC02", phone=plus(sg(22)), email=em(2), expiry=self.today())
        if answer:
            self.shopify.consent_answer = answer["value"]
        return self.import_call(apply=True)

    def test_not_subscribed_passes_and_the_read_is_made_after_done(self):
        order = []
        original_create, original_read = self.shopify.create_customer, self.shopify.consent_states

        def create(customer_input):
            order.append("create")
            return original_create(customer_input)

        def read(customer_gid):
            order.append(("read", self.ledger.conn.execute("SELECT state FROM writes WHERE customer_gid = ?", (customer_gid,)).fetchone()[0],
                          self.ledger.link_for_gid(customer_gid) is not None))
            return original_read(customer_gid)

        self.shopify.create_customer, self.shopify.consent_states = create, read
        result = self.create_one()
        self.assertEqual(order, ["create", ("read", "DONE", True), "create", ("read", "DONE", True)])
        self.assertEqual((result["stopped"], result["complete"], result["counts"]["bf2_created"]), (None, True, 2))
        self.assertEqual(len(self.shopify.consent_reads), 2)
        self.assertNotIn("bf2_created_consent_unexpected", result["counts"])

    def test_email_only_member_needs_no_sms_state(self):
        result = self.create_one(phone=False)
        self.assertEqual((result["stopped"], result["counts"]["bf2_created"]), (None, 2))

    def test_anything_but_not_subscribed_stops_the_call(self):
        cases = (
            ({"email": "SUBSCRIBED", "sms": "NOT_SUBSCRIBED"}, "bf2_consent_email_unexpected"),
            ({"email": "PENDING", "sms": "NOT_SUBSCRIBED"}, "bf2_consent_email_unexpected"),
            ({"email": "UNSUBSCRIBED", "sms": "NOT_SUBSCRIBED"}, "bf2_consent_email_unexpected"),
            ({"email": "INVALID", "sms": "NOT_SUBSCRIBED"}, "bf2_consent_email_unexpected"),
            ({"email": None, "sms": "NOT_SUBSCRIBED"}, "bf2_consent_email_unexpected"),
            ({"email": "not_subscribed", "sms": "NOT_SUBSCRIBED"}, "bf2_consent_email_unexpected"),
            ({"email": "NOT_SUBSCRIBED", "sms": "SUBSCRIBED"}, "bf2_consent_sms_unexpected"),
            ({"email": "NOT_SUBSCRIBED", "sms": "PENDING"}, "bf2_consent_sms_unexpected"),
            ({"email": "NOT_SUBSCRIBED", "sms": None}, "bf2_consent_sms_unexpected"),  # a phone was sent: its state must be there
            (None, "bf2_consent_read_failed"),  # the customer was not found
            (direct.ShopifyDirectError("shopify_transport_failed"), "bf2_consent_read_failed"),
        )
        for answer, class_code in cases:
            with self.subTest(answer=repr(answer)):
                self.fresh()
                result = self.create_one(value=answer)  # None: Shopify answered no customer
                self.assertEqual((result["stopped"], result["complete"]), ("bf2_created_consent_unexpected", False))
                self.assertEqual(result["counts"]["bf2_created"], 1)  # the create landed and is linked (undo list)
                self.assertEqual(result["counts"][class_code], 1)
                self.assertEqual(self.codes_for(result, "IMC01"), ["shopify_customer_created", "bf2_created", "bf2_created_consent_unexpected"])
                self.assertEqual(self.codes_for(result, "IMC02"), [])  # never reached
                self.assertEqual(len(self.shopify.created), 1)
                self.assertIn("bf2_created_consent_unexpected", sync.BF2_OPERATOR_STOPS)
                stored = json.loads(self.ledger.conn.execute("SELECT summary FROM runs").fetchone()[0])
                self.assertEqual((stored["stopped"], stored["counts"]["bf2_created_consent_unexpected"]), ("bf2_created_consent_unexpected", 1))
                self.assert_private(result)

    def test_the_digest_counts_the_consent_stop_for_the_daily_summary(self):
        self.create_one(value={"email": "PENDING", "sms": "NOT_SUBSCRIBED"})
        digest = sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config())
        self.assertEqual(digest["backfill_members"]["consent_unexpected"], 1)
        self.assert_private(digest)

    def test_a_subscribed_sms_state_stops_an_email_only_create_too(self):
        result = self.create_one(phone=False, value={"email": "NOT_SUBSCRIBED", "sms": "SUBSCRIBED"})
        self.assertEqual(result["stopped"], "bf2_created_consent_unexpected")

    def test_no_read_without_a_done_create(self):
        for mode in ("rejected", "uncertain"):
            with self.subTest(mode=mode):
                self.fresh()
                self.add("IMC03", phone=plus(sg(3)), email=em(3), expiry=self.today())
                self.shopify.create_mode = mode
                self.import_call(apply=True)
                self.assertEqual(self.shopify.consent_reads, [])
        self.fresh()
        self.add("IMC04", phone=plus(sg(4)), email=em(4), expiry=self.today())
        self.shop(4)
        self.import_call(apply=True)  # left for the morning's look
        self.import_call()  # a dry run
        self.assertEqual(self.shopify.consent_reads, [])

    def test_the_next_call_counts_the_member_as_linked_and_never_creates_again(self):
        self.create_one(value={"email": "SUBSCRIBED", "sms": "NOT_SUBSCRIBED"})
        self.shopify.consent_answer = FakeShopify.CONSENT_DEFAULT
        again = self.import_call(apply=True)
        self.assertEqual(again["counts"]["bf2_already_linked"], 1)
        self.assertEqual(len(self.shopify.created), 2)  # IMC02 only


class ImportConsentClientTests(unittest.TestCase):
    """N3: the real client's one pinned consent read (shopify.dev 2026-10: CustomerEmailAddress.marketingState,
    CustomerPhoneNumber.marketingState)."""

    client = Bf2ShopifyClientTests.client

    def test_pinned_read_only_query(self):
        self.assertIn(sync.CONSENT_QUERY, sync.SYNC_READ_QUERIES)
        self.assertTrue(sync.CONSENT_QUERY.startswith("query "))
        self.assertIn("customer(id: $id) { id defaultEmailAddress { marketingState } defaultPhoneNumber { marketingState } }", sync.CONSENT_QUERY)
        client, sent = self.client([_graphql({"customer": {"id": gid(1), "defaultEmailAddress": {"marketingState": "NOT_SUBSCRIBED"},
                                                           "defaultPhoneNumber": {"marketingState": "NOT_SUBSCRIBED"}}})])
        self.assertEqual(client.consent_states(gid(1)), {"email": "NOT_SUBSCRIBED", "sms": "NOT_SUBSCRIBED"})
        self.assertEqual((sent[0]["query"], sent[0]["variables"]), (sync.CONSENT_QUERY, {"id": gid(1)}))

    def test_shapes(self):
        client, _ = self.client([
            _graphql({"customer": None}),
            _graphql({"customer": {"id": gid(1), "defaultEmailAddress": {"marketingState": "SUBSCRIBED"}, "defaultPhoneNumber": None}}),
            _graphql({"customer": {"id": gid(2), "defaultEmailAddress": {"marketingState": "NOT_SUBSCRIBED"}, "defaultPhoneNumber": None}}),
            _graphql({"customer": {"id": gid(1), "defaultEmailAddress": "x", "defaultPhoneNumber": {"marketingState": 5}}}),
            _graphql({}),
            _graphql(errors=[{"message": "x"}]),
        ])
        self.assertIsNone(client.consent_states(gid(1)))
        self.assertEqual(client.consent_states(gid(1)), {"email": "SUBSCRIBED", "sms": None})
        with self.assertRaises(dl.DirectLocalError):
            client.consent_states(gid(1))  # another customer's answer
        self.assertEqual(client.consent_states(gid(1)), {"email": None, "sms": None})  # odd shapes read as unknown (a stop)
        for _ in range(2):
            with self.assertRaises(dl.DirectLocalError):
                client.consent_states(gid(1))
        with self.assertRaises(dl.DirectLocalError):
            client.consent_states("not a gid")

    def test_the_module_has_exactly_one_mutation(self):
        """N2: the import can only create; the consent check is a read."""

        import ast

        tree = ast.parse((ROOT / "directlocal" / "xb_member_sync.py").read_text(encoding="utf-8"))
        texts = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
        mutations = [t for t in texts if t.lstrip().startswith("mutation ")]
        self.assertEqual(mutations, [sync.CUSTOMER_CREATE_MUTATION])


class ImportNeverOverwriteTests(ImportTestCase):
    """N2: nothing is written anywhere for an existing customer."""

    def test_an_existing_customer_makes_no_write_and_no_consent_read(self):
        self.add("IMN01", phone=plus(sg(1)), email=em(1), expiry=self.today())
        self.add("IMN02", phone=None, email=em(2), expiry=self.today())
        self.shop(1, email=em(1))
        self.shop(2, phone=None, email=em(2))
        before = dict(self.shopify.customers)
        result = self.import_call(apply=True)
        self.assertEqual((result["counts"], self.link_rows()), ({"bf2_left_for_morning_look": 2}, {}))
        self.assertEqual((self.shopify.created, self.shopify.consent_reads, self.shopify.customers), ([], [], before))
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0], 0)


class ImportIdempotentRerunTests(ImportTestCase):
    """N6: a second full pass over the same data makes no create, no link and no write row."""

    def test_second_pass_writes_nothing(self):
        today = self.today()
        self.add("IMR01", phone=plus(sg(1)), email=em(1), expiry=today)  # create
        self.add("IMR02", phone=plus(sg(22)), email=em(2), expiry=today)  # left for the morning's look
        self.add("IMR03", phone=plus(sg(33)), email=em(3), expiry=today)  # held: another email
        self.add("IMR04", phone=plus(sg(44)), email=None, expiry=today)  # phone-only
        self.shop(22)
        self.shop(33, email="someone.else@example.com")
        first = self.import_call(apply=True)
        self.assertEqual((first["counts"]["bf2_created"], first["counts"]["bf2_left_for_morning_look"]), (1, 1))
        tables = {name: rows for name, rows in self.dump().items() if name not in ("runs", "watermarks")}
        created = list(self.shopify.created)
        second = self.import_call(apply=True)
        self.assertTrue(second["complete"])
        self.assertEqual({name: rows for name, rows in self.dump().items() if name not in ("runs", "watermarks")}, tables)
        self.assertEqual((self.shopify.created, self.shopify.consent_reads[1:]), (created, []))
        self.assertEqual(second["counts"].get("bf2_already_linked"), 1)
        self.assertNotIn("bf2_created", second["counts"])


class ImportCountsByTypeTests(ImportTestCase):
    """I1f: population and this call's per-member outcomes split by member type; the sums equal the totals."""

    def test_population_and_counts_by_type_add_up(self):
        today = self.today()
        self.add("IMT01", phone=plus(sg(1)), email=em(1), expiry=today)
        self.add("IMT02", phone=plus(sg(22)), email=None, expiry=today)
        self.add("IMT03", phone=plus(sg(33)), email=em(3), member_type="GUEST")
        self.add("IMT04", phone=plus(sg(44)), email=em(4), member_type="GUEST", active="F")
        self.add("IMT05", phone=plus(sg(55)), email=em(5), member_type="Default")
        self.add("IMT06", phone=plus(sg(66)), email=em(6), expiry=None)  # H7
        self.shop(33)
        result = self.import_call()
        by_type = result["population_by_type"]
        self.assertEqual(set(by_type), {"MEMBER", "GUEST", "other"})
        self.assertEqual(by_type["MEMBER"], {"scanned": 3, "bf2_needs_lookup": 1, "bf2_phone_only_not_created": 1, "bf2_member_expiry_unreadable": 1})
        self.assertEqual(by_type["GUEST"], {"scanned": 2, "bf2_left_for_morning_look": 1, "bf2_out_of_scope_inactive": 1})
        self.assertEqual(by_type["other"], {"scanned": 1, "bf2_out_of_scope_type": 1})
        for code, total in result["population"].items():
            self.assertEqual(sum(part.get(code, 0) for part in by_type.values()), total, code)
        counts = result["counts_by_type"]
        self.assertEqual(counts["MEMBER"], {"bf2_would_create": 1, "bf2_phone_only_not_created": 1, "bf2_member_expiry_unreadable": 1})
        self.assertEqual(counts["GUEST"], {"bf2_left_for_morning_look": 1, "bf2_out_of_scope_inactive": 1})
        for code in {c for part in counts.values() for c in part}:
            self.assertEqual(sum(part.get(code, 0) for part in counts.values()), result["counts"][code], code)
        self.assert_private(result)

    def test_a_configured_type_is_shown_by_name(self):
        self.add("IMT07", phone=None, email=em(7), member_type="PROBE")
        result = self.import_call(shopify_create_member_types=["PROBE"])
        self.assertEqual(result["counts_by_type"], {"PROBE": {"bf2_would_create": 1}})


class ImportReportTestCase(ImportTestCase):
    def report(self, **kwargs) -> tuple[dict, dict]:
        screen = sync.backfill_members_report(self.temp, make_config(**BF2_KEYS), now=self.now, check_custody=False, **kwargs)
        path = self.temp / sync.IMPORT_REPORT_DIR / screen["report"]
        return screen, json.loads(path.read_text(encoding="utf-8"))


class ImportReportTests(ImportReportTestCase):
    """N8/N9 (I2): the undo list is exactly the call's creates (joined on its write rows, never on time
    alone), the held list is the call's holds; the file sits in the state root only; the screen shows
    counts and masked refs only."""

    def setup_call(self):
        today = self.today()
        self.add("IMU01", phone=plus(sg(1)), email=em(1), expiry=today)  # create
        self.add("IMU02", phone=None, email=em(2), expiry=today)  # create
        self.add("IMU03", phone=plus(sg(33)), email=em(3), expiry=today)  # left for the morning's look (on neither list)
        self.add("IMU04", phone=plus(sg(44)), email=em(4), expiry=today)  # held: another email
        self.add("IMU05", "Cash", phone=None, email=em(5), expiry=today)  # held H6
        self.add("IMU06", phone=plus(sg(66)), email=None, expiry=today)  # phone-only: counted, not held
        self.shop(33)
        self.shop(44, email="someone.else@example.com")
        return self.import_call(apply=True)

    def test_the_call_report(self):
        result = self.setup_call()
        self.assertTrue(re.fullmatch(r"bf2-[0-9a-f]{32}", result["call_id"]))
        screen, private = self.report(run=result["call_id"])
        links = {row["member_no"]: row["customer_gid"] for row in self.ledger.conn.execute("SELECT * FROM links WHERE origin = 'created_in_shopify'")}
        self.assertEqual(sorted((u["member_no"], u["customer_gid"]) for u in private["undo"]), sorted(links.items()))
        self.assertEqual({u["member_no"] for u in private["undo"]}, {"IMU01", "IMU02"})
        self.assertEqual(sorted((h["member_no"], h["code"]) for h in private["held"]),
                         [("IMU04", "bf2_match_question"), ("IMU05", "bf2_name_placeholder")])
        self.assertEqual((screen["undo_count"], screen["held_count"], screen["calls"]), (2, 2, 1))
        self.assertEqual(screen["held_by_code"], {"bf2_match_question": 1, "bf2_name_placeholder": 1})
        self.assertEqual(screen.get("held_files_missing", 0), 0)
        self.assert_private(screen)
        self.assertNotIn("IMU0", json.dumps(screen))
        self.assertTrue(all(re.fullmatch(r"\*{3,}[0-9U]{3}", r["member_no_masked"]) and re.fullmatch(r"m-[0-9a-f]+", r["ref"])
                            for r in screen["undo_refs"]))

    def test_a_dry_run_call_has_a_held_list_and_no_undo_list(self):
        self.add("IMU07", "Walk In", phone=None, email=em(7), expiry=self.today())
        result = self.import_call()
        self.assertTrue(re.fullmatch(r"bf2dry-[0-9a-f]{32}", result["call_id"]))
        screen, private = self.report(run=result["call_id"])
        self.assertEqual((private["undo"], [(h["member_no"], h["code"]) for h in private["held"]]), ([], [("IMU07", "bf2_name_placeholder")]))

    def test_undo_is_joined_on_write_rows_not_on_time_alone(self):
        """A create whose outcome was uncertain in call A and found (linked) in call B belongs to A's
        undo list. A link made in B's time span that no write of B made is never on B's list."""

        today = self.today()
        self.add("IMU08", phone=None, email=em(8), expiry=today)
        self.shopify.create_mode = "uncertain"
        first = self.import_call(apply=True)
        self.assertEqual(first["stopped"], "bf2_create_uncertain")
        # Shopify did make it: the settle read finds it by email in the next call.
        self.shopify.create_mode = "ok"
        self.shopify.add(replace(customer(8, phone=None, email=em(8), tags=()), first_name="Alpha", last_name="Tester"))
        self.now += timedelta(minutes=5)
        second = self.import_call(apply=True)
        self.assertEqual(second["counts"].get("uncertain_write_resolved_linked"), 1)
        # A stray created_in_shopify link inside B's span with no write of B (as a time-only join would list it).
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(40), "IMU40", "created_in_shopify", "bf2_created")
        self.ledger.conn.execute("UPDATE runs SET finished_at = ? WHERE run_id = ?", (dl.ts(self.now + timedelta(minutes=1)), second["call_id"]))
        _, private_a = self.report(run=first["call_id"])
        _, private_b = self.report(run=second["call_id"])
        self.assertEqual([u["member_no"] for u in private_a["undo"]], ["IMU08"])
        self.assertEqual(private_b["undo"], [])

    def test_a_sitting_joins_every_call_in_the_period(self):
        today = self.today()
        for n in range(1, 4):
            self.add(f"IMU1{n}", phone=None, email=em(10 + n), expiry=today)
        start = self.now
        first = self.import_call(apply=True, max_creates=2)
        self.now += timedelta(minutes=10)
        second = self.import_call(apply=True, max_creates=2)
        self.assertEqual((first["counts"]["bf2_created"], second["counts"]["bf2_created"]), (2, 1))
        screen, private = self.report(since=start - timedelta(minutes=1), until=self.now + timedelta(minutes=1))
        self.assertEqual(sorted(u["member_no"] for u in private["undo"]), ["IMU11", "IMU12", "IMU13"])
        self.assertEqual(screen["calls"], 2)
        before, _ = self.report(since=start - timedelta(hours=2), until=start - timedelta(hours=1))
        self.assertEqual((before["calls"], before["undo_count"]), (0, 0))

    def test_a_missing_held_file_is_reported_never_silent(self):
        result = self.setup_call()
        (self.temp / sync.IMPORT_REPORT_DIR / f"{result['call_id']}.held.json").unlink()
        screen, private = self.report(run=result["call_id"])
        self.assertEqual((screen["held_files_missing"], private["held_files_missing"], private["held"]), (1, [result["call_id"]], []))

    def test_an_unreadable_held_file_counts_as_missing(self):
        result = self.setup_call()
        path = self.temp / sync.IMPORT_REPORT_DIR / f"{result['call_id']}.held.json"
        good = json.loads(path.read_text(encoding="utf-8"))
        for bad in ("[1]", "null", '"x"', "{", json.dumps({**good, "mode": "other"}), json.dumps({**good, "call_id": "bf2-" + "1" * 32}),
                    json.dumps({**good, "held": [{"member_no": "IMU04", "code": "Bad Code"}]}), json.dumps({**good, "started_at": 5})):
            with self.subTest(bad=bad[:40]):
                path.write_text(bad, encoding="utf-8")
                screen, _ = self.report(run=result["call_id"], out=f"r{hashlib.sha256(bad.encode()).hexdigest()[:8]}.json")
                self.assertEqual((screen["held_files_missing"], screen["held_count"]), (1, 0))

    def test_selectors_and_paths_are_refused(self):
        result = self.setup_call()
        for kwargs, code in (
            ({}, "import_report_selector_invalid"),
            ({"run": "bf2-xyz"}, "import_report_selector_invalid"),
            ({"run": "backfill-" + "0" * 32}, "import_report_selector_invalid"),
            ({"run": result["call_id"], "since": self.now, "until": self.now}, "import_report_selector_invalid"),
            ({"since": self.now}, "import_report_selector_invalid"),
            ({"since": self.now, "until": self.now - timedelta(seconds=1)}, "import_report_selector_invalid"),
            ({"since": self.now - timedelta(days=32), "until": self.now}, "import_report_selector_invalid"),
            ({"run": "bf2-" + "0" * 32}, "import_report_run_unknown"),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(dl.DirectLocalError) as caught:
                self.report(**kwargs)
            self.assertEqual(caught.exception.code, code)
        outside = Path(tempfile.mkdtemp(prefix="xb-import-outside-"))
        self.addCleanup(shutil.rmtree, outside, True)
        for out in ("-", "..\\report.json", "../report.json", str(outside / "report.json"), "sub/report.json", "report.txt", ".hidden.json",
                    "C:report.json", "report.json:stream", "CON.json", "a" * 120 + ".json"):
            with self.subTest(out=out), self.assertRaises(dl.DirectLocalError) as caught:
                self.report(run=result["call_id"], out=out)
            self.assertIn(caught.exception.code, ("import_report_path_refused", "import_report_stdout_refused"))
        self.assertEqual(list(outside.iterdir()), [])
        screen, _ = self.report(run=result["call_id"], out="batch-1.json")
        self.assertEqual(screen["report"], "batch-1.json")
        with self.assertRaises(dl.DirectLocalError) as caught:
            self.report(run=result["call_id"], out="batch-1.json")  # never overwritten
        self.assertEqual(caught.exception.code, "import_report_exists")

    def test_the_report_makes_no_shopify_or_autocount_call_and_no_ledger_write(self):
        result = self.setup_call()
        before, scans, reads = self.dump(), list(self.ac2.scans), len(self.shopify.email_reads)
        self.report(run=result["call_id"])
        self.assertEqual((self.dump(), self.ac2.scans, len(self.shopify.email_reads)), (before, scans, reads))


class ImportReportCliTests(GoLiveTestCase):
    """N9: the CLI command writes only inside a private state root and prints no personal data."""

    def test_cli_report_prints_counts_only_and_refuses_stdout(self):
        root = self.private_root()
        config = config_value(**{**LIVE_KEYS, "state_root": str(root), "backfill_members_enabled": True})
        ledger = sync.SyncLedger(root, clock=lambda: self.now)
        ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        ac2 = Bf2Ac2()
        ac2.add(ac2m("IMK01", "Cash", phone=None, email=em(1), expiry="2099-01-01"))
        shopify = FakeShopify()
        shopify.add(NOBODY)
        result = sync.SyncEngine(ledger, sync.parse_config(config), shopify=shopify, ac2=ac2).backfill_members(apply=False, max_creates=1)
        ledger.close()
        code, screen = self.cli("backfill-members-report", "--run", result["call_id"], config=config)
        self.assertEqual((code, screen["status"], screen["held_count"]), (0, "ok", 1))
        self.assertNotIn("IMK01", json.dumps(screen))
        self.assertNotIn("example.com", json.dumps(screen))
        self.assertTrue((root / sync.IMPORT_REPORT_DIR / screen["report"]).is_file())
        self.assertEqual(self.cli("backfill-members-report", "--run", result["call_id"], "--out", "-", config=config),
                         (2, {"status": "refused", "code": "import_report_stdout_refused"}))

    def test_cli_report_needs_no_login(self):
        root = self.private_root()
        config = config_value(**{**LIVE_KEYS, "state_root": str(root)})
        ledger = sync.SyncLedger(root, clock=lambda: self.now)
        ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        ledger.close()
        with mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")), \
                mock.patch.object(sync, "build_read_only_shopify", side_effect=AssertionError("login")):
            self.assertEqual(self.cli("backfill-members-report", "--run", "bf2-" + "0" * 32, config=config),
                             (2, {"status": "refused", "code": "import_report_run_unknown"}))

    def test_cli_live_apply_needs_the_domain_list_before_any_login(self):
        config = config_value(**{**LIVE_KEYS, "backfill_members_enabled": True, "shopify_create_enabled": True})
        with mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")), \
                mock.patch.object(sync, "SyncLedger", side_effect=AssertionError("lock")):
            self.assertEqual(self.cli("backfill-members", "--apply", config=config),
                             (2, {"status": "refused", "code": "import_refused_email_domains_unset"}))


class ImportConfigExampleTests(unittest.TestCase):
    """Docs: the import config example parses, names only the import app's variables, keeps the
    import switched off and caches no token in the shared state root."""

    def test_example(self):
        value = example_config("member_import.live.example.json")
        live = example_config("member_sync.live.example.json")
        differ = ("shopify", "shopify_create_enabled", "shopify_max_pages")
        self.assertEqual({k: v for k, v in value.items() if k in live and k not in differ}, {k: v for k, v in live.items() if k not in differ})
        # The sign-in check of step V1 (coverage) reads as many sign-ups as the tool can.
        self.assertEqual(value["shopify_max_pages"], sync._BOUNDS["shopify_max_pages"][1])
        self.assertEqual({k: v for k, v in value["shopify"].items() if k not in ("auth", "token_cache")},
                         {k: v for k, v in live["shopify"].items() if k not in ("auth", "token_cache")})
        value["shopify_cutover_utc"] = dl.ts(CUTOVER)  # as the operator copies the live value
        config = sync.parse_config(value)
        self.assertEqual(config.shopify.auth_env, {"client_id_env": "XB_SHOPIFY_IMPORT_CLIENT_ID", "client_secret_env": "XB_SHOPIFY_IMPORT_CLIENT_SECRET"})
        self.assertEqual(config.shopify.token_cache, "none")  # the live sync's token cache is never replaced
        self.assertEqual((config.backfill_members_enabled, config.shopify_create_enabled), (False, True))
        self.assertEqual(config.shopify_create_member_types, ("MEMBER",))
        # The shop's own domain (a placeholder here) and the reserved test domains; the real list goes in at step V1.
        self.assertEqual(config.import_refused_email_domains, ("shop.example.com", "example.com", "example.net", "example.org"))
        # One dry pass in few calls: phone-only members count towards this limit too.
        self.assertEqual(config.backfill_members_lookups_per_call, 200)
        value["member_core_state_root"], value["member_tags_state_root"] = "C:\\XB\\core", "C:\\XB\\tags"
        self.assertEqual(sync.parse_config(value).summary()["member_tags_state_root_set"], True)  # an import sitting needs both
        self.assertEqual(config.autocount_book, PROD_BOOK)
        self.assertEqual((config.backfill_members_max_per_call, config.backfill_members_max_per_hour), (5, 20))



# ---------------------------------------------------------------------------
# #268 AC member import, PR-B (G0 design 3.4, 4 U4 and 5, I3): the link void
# sidecar and its readers, plus the PR-A G2 Lows L2, L3, L4 and L7. Each class
# names the closure-matrix row or invariant (N11) it covers. Fake data only.
# ---------------------------------------------------------------------------

class LinkVoidTestCase(ImportReportTestCase):
    def created(self, member_no: str, n: int, **kwargs) -> str:
        """One import create (apply); returns the new customer's GID."""

        self.add(member_no, phone=kwargs.pop("phone", None), email=em(n), expiry=self.today(), **kwargs)
        result = self.import_call(apply=True)
        self.assertEqual(result["counts"].get("bf2_created"), 1, result["counts"])
        return self.ledger.link_for_member(member_no)["customer_gid"]

    def delete(self, gid_value: str) -> None:
        """The owner deletes the customer in the Shopify admin (U3)."""

        del self.shopify.customers[gid_value]

    def cref(self, gid_value: str) -> str:
        return self.ledger.ref("c", gid_value)

    def void(self, gid_value: str, *, apply: bool = True, ref: str | None = None) -> dict:
        return sync.void_import_link(self.ledger, shopify=self.shopify, customer_ref=ref or self.cref(gid_value), apply=apply)

    def code(self, call) -> str:
        with self.assertRaises(dl.DirectLocalError) as caught:
            call()
        return caught.exception.code

    def sidecar(self) -> Path:
        return self.temp / sync.LINK_VOIDS_FILE

    def sidecar_rows(self) -> dict:
        if not self.sidecar().is_file():
            return {}
        conn = sqlite3.connect(self.sidecar())
        try:
            return {name: sorted(tuple(row) for row in conn.execute(f"SELECT * FROM {name}")) for name in ("meta", "link_voids", "relinks")}
        finally:
            conn.close()


class LinkVoidMatrixTests(LinkVoidTestCase):
    """Closure matrix (design 3.4), row "void (I3)": one case per member state. Every refusal
    leaves the ledger and the sidecar unchanged and makes no Shopify read unless the case needs it."""

    def test_before_readers_ready_every_void_is_refused_and_no_sidecar_is_made(self):
        gid_value = self.created("IMV01", 1)
        self.delete(gid_value)
        self.assertEqual(self.code(lambda: self.void(gid_value)), "link_void_readers_not_ready")
        self.assertFalse(self.sidecar().exists())
        self.assertEqual(self.shopify.consent_reads, [gid_value])  # only the C1 read after the create

    def test_the_void_row(self):
        self.ledger.mark_readers_ready()
        today = self.today()
        import_gid = self.created("IMV02", 2)  # CREATED
        self.add("IMV03", phone=plus(sg(3)), email=em(3), expiry=today)
        self.shop(3, email=em(3))
        matched_gid = gid(3)  # LINKED (matched) by the morning's look
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, matched_gid, "IMV03", "matched", sync.MATCH_RULE_LINK_CODE)
        with self.ledger.tx() as conn:  # an S6 create (never an import link)
            self.ledger.add_link(conn, gid(60), "IMV60", "created_in_shopify", "created_from_ac2")
        with self.ledger.tx() as conn:  # G2 L2: a sign-up's AC2 create found by the settle (same code, other origin)
            self.ledger.add_link(conn, gid(63), "IMV63", "created_in_ac2", "uncertain_write_found")
        open_gid = self.created("IMV04", 44)
        with self.ledger.tx() as conn:  # INTENT / UNCERTAIN: an open write for the member
            conn.execute("INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, code, created_at, updated_at) "
                         "VALUES ('write-open', 'shopify_to_ac2', NULL, 'IMV04', ?, 'UNCERTAIN', 'x', ?, ?)",
                         (sync.member_no_key("IMV04"), dl.ts(self.now), dl.ts(self.now)))
        for gone in (matched_gid, gid(60), open_gid):
            self.shopify.customers.pop(gone, None)
        before = (self.dump(), self.sidecar_rows())
        cases = (
            ("bad ref", lambda: self.void(import_gid, ref="m-" + "0" * 20), "link_void_ref_invalid"),
            ("bad ref shape", lambda: self.void(import_gid, ref="c-XYZ"), "link_void_ref_invalid"),
            ("UNSEEN: no link", lambda: self.void(gid(99)), "link_void_link_unknown"),
            ("LINKED: matched", lambda: self.void(matched_gid), "link_void_not_import_link"),
            ("LINKED: S6 create", lambda: self.void(gid(60)), "link_void_not_import_link"),
            ("LINKED: AC2 create found by the settle", lambda: self.void(gid(63)), "link_void_not_import_link"),
            ("INTENT/UNCERTAIN", lambda: self.void(open_gid), "link_void_open_write"),
            ("CREATED: customer exists", lambda: self.void(import_gid), "link_void_customer_exists"),
        )
        for name, call, code in cases:
            with self.subTest(name):
                self.assertEqual(self.code(call), code)
        self.shopify.consent_answer = direct.ShopifyDirectError("shopify_transport_failed")
        self.assertEqual(self.code(lambda: self.void(import_gid)), "link_void_customer_read_failed")
        self.shopify.consent_answer = FakeShopify.CONSENT_DEFAULT
        self.assertEqual((self.dump(), self.sidecar_rows()), before)
        # CREATED, deleted by the owner: a dry run writes nothing, apply writes one row.
        self.delete(import_gid)
        dry = self.void(import_gid, apply=False)
        self.assertEqual((dry["result"], dry["mode"]), ("would_void", "dry_run"))
        self.assertEqual((self.dump(), self.sidecar_rows()), before)
        done = self.void(import_gid)
        self.assertEqual(done["result"], "voided")
        self.assert_private(done)
        self.assertEqual(done["member_no_masked"], "***V02")
        voids = self.sidecar_rows()["link_voids"]
        self.assertEqual([(v[1], v[2], v[4], v[5], v[6], v[7]) for v in voids],
                         [(import_gid, "IMV02", "created_in_shopify", "bf2_created", "links", "not_found")])
        self.assertEqual(self.dump(), before[0])  # the ledger itself never changes
        # VOIDED: refused again.
        self.assertEqual(self.code(lambda: self.void(import_gid)), "link_void_already_voided")

    def test_the_ledger_rechecks_every_rule_when_it_writes(self):
        """``record_void`` (the one writer) applies the same rules itself, inside its transaction."""

        import_gid = self.created("IMV07", 7)
        self.delete(import_gid)
        self.assertEqual(self.code(lambda: self.ledger.record_void(self.cref(import_gid), import_gid)), "link_void_readers_not_ready")
        self.ledger.mark_readers_ready()
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(62), "IMV62", "matched", "test")
        for ref, gid_value, code in ((self.cref(gid(62)), gid(62), "link_void_not_import_link"),
                                     (self.cref(import_gid), gid(62), "link_void_link_unknown"),
                                     ("c-1", import_gid, "link_void_ref_invalid")):
            with self.subTest(code=code):
                self.assertEqual(self.code(lambda: self.ledger.record_void(ref, gid_value)), code)
        self.assertEqual(self.sidecar_rows()["link_voids"], [])
        self.ledger.record_void(self.cref(import_gid), import_gid)
        self.assertEqual(self.code(lambda: self.ledger.record_void(self.cref(import_gid), import_gid)), "link_void_already_voided")

    def test_a_found_uncertain_create_is_an_import_link(self):
        """The undo report lists an uncertain create found later (RESOLVED uncertain_write_found);
        the void covers exactly what the report lists."""

        self.ledger.mark_readers_ready()
        self.add("IMV05", phone=None, email=em(5), expiry=self.today())
        self.shopify.create_mode = "uncertain"
        self.import_call(apply=True)
        self.shopify.create_mode = "ok"
        found = self.shopify.add(replace(customer(5, phone=None, email=em(5), tags=()), first_name="Alpha", last_name="Tester"))
        self.now += timedelta(minutes=5)
        self.import_call(apply=True)
        self.assertEqual(self.ledger.link_for_member("IMV05")["code"], "uncertain_write_found")
        self.delete(found.gid)
        self.assertEqual(self.void(found.gid)["result"], "voided")

    def test_void_rows_and_relinks_are_never_changed_or_deleted(self):
        self.ledger.mark_readers_ready()
        gid_value = self.created("IMV06", 6)
        self.delete(gid_value)
        self.void(gid_value)
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(61), "IMV06", "matched", "test")
        conn = sqlite3.connect(self.sidecar())
        try:
            for sql in ("UPDATE link_voids SET member_no = 'X'", "DELETE FROM link_voids", "UPDATE relinks SET code = 'x'", "DELETE FROM relinks",
                        "UPDATE meta SET reader_version = 9", "DELETE FROM meta"):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
                    conn.execute(sql)
        finally:
            conn.close()


class LinkVoidAfterTests(LinkVoidTestCase):
    """N11 (design 3.3) and the matrix's VOIDED column: after the owner deletes an imported customer
    and the void is written, the member counts as unlinked for the sync, the next import pass, the
    report and the readers; the old link stays in the ledger."""

    def setUp(self):
        super().setUp()
        self.ledger.mark_readers_ready()
        self.old = self.created("IMV10", 10, phone=plus(sg(10)))
        self.delete(self.old)
        self.void(self.old)

    def test_the_sync_treats_the_member_as_unlinked(self):
        self.assertIsNone(self.ledger.link_for_member("IMV10"))
        self.assertIsNone(self.ledger.link_for_gid(self.old))
        self.assertIsNone(self.ledger.open_write_for_member("IMV10"))  # the old DONE create no longer holds it
        self.assertEqual(self.ledger.conn.execute("SELECT customer_gid FROM links WHERE member_no = 'IMV10'").fetchone()[0], self.old)

    def test_a_dry_run_would_create_again_and_writes_nothing(self):
        before = (self.dump(), self.sidecar_rows())
        result = self.import_call()
        self.assertEqual(self.codes_for(result, "IMV10"), ["bf2_would_create"])
        self.assertEqual((self.dump()["links"], self.dump()["writes"], self.sidecar_rows()), (before[0]["links"], before[0]["writes"], before[1]))

    def test_the_next_import_pass_creates_again_and_the_report_lists_both(self):
        start = self.now - timedelta(minutes=1)
        self.now += timedelta(minutes=10)
        result = self.import_call(apply=True)
        self.assertIn("bf2_created", self.codes_for(result, "IMV10"))
        new = self.ledger.link_for_member("IMV10")
        self.assertNotEqual(new["customer_gid"], self.old)
        self.assertEqual((new["origin"], new["code"]), ("created_in_shopify", "bf2_created"))
        self.assertEqual(self.sidecar_rows()["relinks"][0][:5], (new["customer_gid"], "IMV10", sync.member_no_key("IMV10"), "created_in_shopify", "bf2_created"))
        self.assertEqual(self.shopify.consent_reads[-1], new["customer_gid"])  # C1 on the new create too
        self.assertEqual(len(self.shopify.created), 2)
        # The rerun is idempotent: linked (through the relink), nothing new.
        self.now += timedelta(minutes=10)
        again = self.import_call(apply=True)
        self.assertEqual((again["counts"].get("bf2_already_linked"), len(self.shopify.created)), (1, 2))
        screen, private = self.report(since=start, until=self.now + timedelta(minutes=1))
        self.assertEqual([(u["customer_gid"], u["voided"]) for u in private["undo"]], [(self.old, True), (new["customer_gid"], False)])
        self.assertEqual(screen["voided_count"], 1)
        self.assertEqual([r.get("voided", False) for r in screen["undo_refs"]], [True, False])
        self.assertEqual([r["customer_ref"] for r in screen["undo_refs"]], [self.cref(self.old), self.cref(new["customer_gid"])])
        self.assert_private(screen)
        # The new create can be undone the same way.
        self.delete(new["customer_gid"])
        self.assertEqual(self.void(new["customer_gid"])["result"], "voided")
        self.assertEqual([v[6] for v in sorted(self.sidecar_rows()["link_voids"], key=lambda v: v[8])], ["links", "relinks"])
        self.assertIsNone(self.ledger.link_for_member("IMV10"))

    def test_a_later_online_sign_up_links(self):
        self.shopify.add(customer(10))  # the member signs up online with the same mobile and name
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(result["counts"].get("phone_and_name_match"), 1, result["counts"])
        self.assertEqual(self.ac2.creates, [])
        link = self.ledger.link_for_member("IMV10")
        self.assertEqual((link["customer_gid"], link["origin"]), (gid(10), "matched"))
        self.assertEqual(self.ledger.link_for_gid(gid(10))["member_no"], "IMV10")

    def test_without_the_void_the_sign_up_is_never_linked(self):
        # The control for the test above: the same sign-up against an unvoided import link.
        self.add("IMV11", phone=plus(sg(55)), email=em(55), expiry=self.today())
        self.import_call(apply=True)
        old = self.ledger.link_for_member("IMV11")["customer_gid"]
        self.delete(old)
        self.shopify.add(customer(55))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ledger.link_for_member("IMV11")["customer_gid"], old)
        link = self.ledger.link_for_gid(gid(55))
        self.assertTrue(link is None or link["member_no"] != "IMV11")

    def test_one_live_link_per_member_and_per_customer(self):
        # G2 L3: before the member has a relink, its own voided customer is refused by the customer check alone.
        with self.subTest("voided customer, same member, no relink yet"), self.assertRaises(sqlite3.IntegrityError):
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, self.old, "IMV10", "matched", "test")
        self.assertEqual(self.sidecar_rows()["relinks"], [])
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(70), "IMV10", "matched", "test")
        for gid_value, member_no in ((gid(71), "IMV10"), (gid(70), "IMV99"), (self.old, "IMV10"), (self.old, "IMV98")):
            with self.subTest(gid=gid_value, member=member_no), self.assertRaises(sqlite3.IntegrityError):
                with self.ledger.tx() as conn:
                    self.ledger.add_link(conn, gid_value, member_no, "matched", "test")
        self.assertEqual(len(self.sidecar_rows()["relinks"]), 1)
        with self.ledger.tx() as conn:  # a member never voided still has its own ledger row
            self.ledger.add_link(conn, gid(72), "IMV12", "matched", "test")
        self.assertEqual(self.ledger.conn.execute("SELECT member_no FROM links WHERE customer_gid = ?", (gid(72),)).fetchone()[0], "IMV12")

    def test_a_relink_rolls_back_with_its_transaction(self):
        with self.assertRaises(RuntimeError):
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, gid(73), "IMV10", "matched", "test")
                raise RuntimeError("stop")
        self.assertEqual(self.sidecar_rows()["relinks"], [])

    def test_the_sync_reopens_with_the_sidecar_attached(self):
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(74), "IMV10", "matched", "test")
        self.ledger.close()
        self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)
        self.assertTrue(self.ledger.voids_attached)
        self.assertEqual(self.ledger.link_for_member("IMV10")["customer_gid"], gid(74))
        self.assertIsNone(self.ledger.link_for_gid(self.old))


class LinkVoidReadersTests(LinkVoidTestCase):
    """Readers (design 5, PR-B): the digest, coverage, the report and the probe use the same view;
    every reader opens the sidecar mode=ro; a missing sidecar is no voids; a broken or foreign
    sidecar is a refusal, never "no voids"."""

    def voided_world(self) -> str:
        self.ledger.mark_readers_ready()
        old = self.created("IMV20", 20, phone=plus(sg(20)))
        self.delete(old)
        self.void(old)
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(20), "IMV20", "matched", "phone_and_name_match")
        return old

    def ro(self) -> sqlite3.Connection:
        conn = sqlite3.connect((self.temp / sync.LEDGER_FILE).resolve().as_uri() + "?mode=ro", uri=True)
        conn.execute("PRAGMA query_only=ON")
        return conn

    def test_the_effective_view(self):
        old = self.voided_world()
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(21), "IMV21", "matched", "test")
        conn = self.ro()
        try:
            rows = sync.read_effective_links(conn, self.temp)
            self.assertNotIn("lv", [row[1] for row in conn.execute("PRAGMA database_list")])  # detached after the read
        finally:
            conn.close()
        self.assertEqual(sorted((r[0], r[1]) for r in rows), [(gid(20), "IMV20"), (gid(21), "IMV21")])
        self.assertNotIn(old, [r[0] for r in rows])

    def test_no_sidecar_is_the_links_table_and_no_reader_makes_one(self):
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(22), "IMV22", "matched", "test")
        self.import_call()
        self.run_sync()
        conn = self.ro()
        try:
            self.assertEqual(sync.read_effective_links(conn, self.temp), [tuple(r) for r in conn.execute(sync.LINKS_SQL)])
        finally:
            conn.close()
        digest = sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config())
        self.assertNotIn("link_voids", digest)
        self.report(since=self.now - timedelta(hours=1), until=self.now + timedelta(hours=1))
        self.assertFalse(self.sidecar().exists())
        self.assertEqual(self.code(lambda: self.void(gid(22))), "link_void_readers_not_ready")

    def test_readers_open_the_sidecar_read_only(self):
        self.voided_world()
        conn = self.ro()
        try:
            self.assertTrue(sync.attach_link_voids_read_only(conn, self.temp))
            conn.execute("PRAGMA query_only=OFF")  # only this connection; mode=ro still refuses
            with self.assertRaises(sqlite3.OperationalError) as caught:
                conn.execute("DELETE FROM lv.relinks")
            self.assertIn("readonly", str(caught.exception))
        finally:
            conn.close()
        self.ledger.close()  # no writer: the bytes must not move
        try:
            before = hashlib.sha256(self.sidecar().read_bytes()).hexdigest()
            sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config())
            self.report(since=self.now - timedelta(hours=1), until=self.now + timedelta(hours=1))
            self.assertEqual(hashlib.sha256(self.sidecar().read_bytes()).hexdigest(), before)
        finally:
            self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)

    def test_the_digest_counts_live_links_and_shows_the_voids(self):
        self.ledger.mark_readers_ready()
        old = self.created("IMV23", 23)
        self.created("IMV24", 24)
        self.delete(old)
        self.void(old)

        def digest():
            return sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config())
        self.assertEqual((digest()["open"]["links"], digest()["link_voids"]), (1, {"voids": 1, "relinks": 0}))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(23), "IMV23", "matched", "phone_and_name_match")
        self.assertEqual((digest()["open"]["links"], digest()["link_voids"]), (2, {"voids": 1, "relinks": 1}))
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0], 2)

    def test_the_member_number_count_sees_a_voided_member_as_not_linked(self):
        # Row 51.
        self.ledger.mark_readers_ready()
        old = self.created("IMV25", 25)
        self.assertEqual(sync.linked_member_keys(self.temp, make_config(), None), frozenset({"imv25"}))
        self.delete(old)
        self.void(old)
        self.assertEqual(sync.linked_member_keys(self.temp, make_config(), None), frozenset())

    def test_coverage_and_the_probe_use_the_same_view(self):
        old = self.voided_world()
        shopify = FakeShopify()
        shopify.add(customer(20))
        coverage = sync.coverage_report(self.temp, make_config(), shopify=shopify, claims=None)
        self.assertEqual((coverage["shopify"]["classes"].get("linked"), coverage["ac2"]["linked_members_total"]), (1, 1))
        probe = _probe_module()
        conn = probe._open_read_only(self.temp, make_config())
        try:
            facts = probe.ledger_facts(conn, make_config(), [gid(20), old], self.now, root=self.temp)
        finally:
            conn.close()
        self.assertEqual(facts.known, frozenset({gid(20)}))

    def test_a_lost_void_file_is_refused_everywhere_and_none_is_made(self):
        """#268 row 164: the ledger notes the file once it was made. Lost, no reader says "no voids", or the link of a
        deleted import account would count again. Put back, the voids are there."""

        old = self.voided_world()
        links = self.ledger.reader_links_with_source()
        self.assertNotIn(old, {row["customer_gid"] for row in links})
        self.ledger.close()
        away = self.sidecar().with_name("away.sqlite3")
        self.sidecar().rename(away)
        conn = self.ro()
        try:
            for name, call in (("links", lambda: sync.read_effective_links(conn, self.temp)), ("voided pairs", lambda: sync.read_voided_pairs(conn, self.temp)),
                               ("digest", lambda: sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config())),
                               ("count", lambda: sync.coverage_report(self.temp, make_config(), shopify=FakeShopify(), claims=None)),
                               ("member numbers", lambda: sync.linked_member_keys(self.temp, make_config(), None)),
                               ("undo report", lambda: self.report(since=self.now - timedelta(hours=1), until=self.now)),
                               ("the sync", lambda: sync.SyncLedger(self.temp, check_custody=False).close())):
                with self.subTest(name):
                    self.assertEqual(self.code(call), "link_voids_missing")
                    self.assertFalse(self.sidecar().exists())
        finally:
            conn.close()
            away.rename(self.sidecar())
            self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)
        self.assertEqual([tuple(row) for row in self.ledger.reader_links_with_source()], [tuple(row) for row in links])

    def test_a_broken_or_foreign_sidecar_is_refused_everywhere(self):
        self.voided_world()
        good = self.sidecar().read_bytes()
        self.ledger.close()
        other = Path(tempfile.mkdtemp(prefix="xb-member-sync-other-"))
        self.addCleanup(shutil.rmtree, other, True)
        ledger = sync.SyncLedger(other, check_custody=False)
        ledger.init_meta(autocount_book=TEST_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        ledger.mark_readers_ready()
        ledger.close()
        foreign = (other / sync.LINK_VOIDS_FILE).read_bytes()

        def readers():
            conn = self.ro()
            try:
                yield "reader", lambda: sync.read_effective_links(conn, self.temp)
                yield "digest", lambda: sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config())
                yield "sync", lambda: sync.SyncLedger(self.temp, check_custody=False).close()
            finally:
                conn.close()
        try:
            for name, content, code in (("foreign", foreign, "link_voids_binding_mismatch"), ("garbage", b"not a database" * 50, "link_voids_unreadable")):
                self.sidecar().write_bytes(content)
                for reader, call in readers():
                    with self.subTest(name=name, reader=reader):
                        self.assertEqual(self.code(call), code)
            self.sidecar().write_bytes(good)
            conn = sqlite3.connect(self.sidecar())
            conn.execute("PRAGMA user_version=7")
            conn.close()
            for reader, call in readers():
                with self.subTest(name="version", reader=reader):
                    self.assertEqual(self.code(call), "link_voids_version_unknown")
            self.sidecar().write_bytes(good)
        finally:
            self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)


class LinkVoidReadersReadyTests(LinkVoidTestCase):
    """The readers-ready mark (design 3.4): the sidecar exists only after it, whole or not at all."""

    def test_made_once_whole_and_attached(self):
        self.assertIsNone(self.ledger.readers_ready())
        self.assertEqual(self.ledger.mark_readers_ready(), {"status": "created"})
        self.assertEqual(self.ledger.mark_readers_ready(), {"status": "existing"})
        self.assertEqual(self.ledger.readers_ready()["reader_version"], sync.LINK_VOID_READER_VERSION)
        rows = self.sidecar_rows()
        self.assertEqual((rows["link_voids"], rows["relinks"], rows["meta"][0][1]), ([], [], self.ledger.meta()["ledger_id"]))
        self.assertEqual(sorted(p.name for p in self.temp.iterdir() if p.name.startswith(sync.LINK_VOIDS_FILE) and not p.name.endswith(("-wal", "-shm"))),
                         [sync.LINK_VOIDS_FILE])  # no temp file left behind

    def test_a_file_already_there_is_never_overwritten(self):
        self.sidecar().write_bytes(b"")  # a file this ledger did not attach
        self.assertEqual(self.code(self.ledger.mark_readers_ready), "link_voids_unreadable")
        self.assertEqual(self.sidecar().read_bytes(), b"")
        self.ledger.close()
        try:
            self.assertEqual(self.code(lambda: sync.SyncLedger(self.temp, check_custody=False)), "link_voids_version_unknown")
            self.assertEqual(self.sidecar().read_bytes(), b"")
        finally:
            self.sidecar().unlink()
            self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)

    def test_a_failed_build_leaves_no_file(self):
        with mock.patch.object(sync.os, "replace", side_effect=OSError("disk")), self.assertRaises(OSError):
            self.ledger.mark_readers_ready()
        self.assertEqual([p.name for p in self.temp.iterdir() if p.name.startswith(sync.LINK_VOIDS_FILE)], [])
        self.assertIsNone(self.ledger.readers_ready())


class LinkVoidCliTests(GoLiveTestCase):
    """The two commands on a private state root: every ledger refusal comes before any login;
    output carries refs and a masked MemberNo only."""

    def setUp(self):
        super().setUp()
        self.root = self.private_root()
        self.config = config_value(**{**LIVE_KEYS, "state_root": str(self.root)})
        ledger = sync.SyncLedger(self.root, clock=lambda: self.now)
        ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        with ledger.tx() as conn:
            ledger.add_link(conn, gid(80), "IMC80", "created_in_shopify", "bf2_created")
        self.ref = ledger.ref("c", gid(80))
        ledger.close()

    def test_readers_ready_dry_run_then_apply(self):
        with mock.patch.object(sync, "build_read_only_shopify", side_effect=AssertionError("login")):
            self.assertEqual(self.cli("link-void-readers-ready", config=self.config), (0, {"status": "ok", "mode": "dry_run", "readers_ready": False}))
            self.assertFalse((self.root / sync.LINK_VOIDS_FILE).exists())
            self.assertEqual(self.cli("link-void-readers-ready", "--apply", config=self.config), (0, {"status": "created"}))
            self.assertEqual(self.cli("link-void-readers-ready", config=self.config), (0, {"status": "ok", "mode": "dry_run", "readers_ready": True}))

    def test_void_refusals_before_any_login(self):
        with mock.patch.object(sync, "build_read_only_shopify", side_effect=AssertionError("login")), \
                mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")):
            self.assertEqual(self.cli("void-import-link", "--customer-ref", self.ref, "--apply", config=self.config),
                             (2, {"status": "refused", "code": "link_void_readers_not_ready"}))
            self.cli("link-void-readers-ready", "--apply", config=self.config)
            for ref, code in (("c-" + "0" * 20, "link_void_link_unknown"), ("nope", "link_void_ref_invalid")):
                self.assertEqual(self.cli("void-import-link", "--customer-ref", ref, "--apply", config=self.config), (2, {"status": "refused", "code": code}))
            self.assertEqual(self.cli("void-import-link", "--apply", config=self.config), (2, {"status": "refused", "code": "link_void_ref_invalid"}))

    def test_void_after_the_delete(self):
        self.cli("link-void-readers-ready", "--apply", config=self.config)
        shopify = FakeShopify()  # the customer is gone
        with mock.patch.object(sync, "build_read_only_shopify", return_value=shopify):
            code, out = self.cli("void-import-link", "--customer-ref", self.ref, config=self.config)
            self.assertEqual((code, out["result"]), (0, "would_void"))
            code, out = self.cli("void-import-link", "--customer-ref", self.ref, "--apply", config=self.config)
        self.assertEqual((code, out["result"], out["member_no_masked"], out["customer_ref"]), (0, "voided", "***C80", self.ref))
        self.assertNotIn("IMC80", json.dumps(out))
        self.assertNotIn("gid://", json.dumps(out))
        code, status = self.cli("status", config=self.config)
        self.assertEqual(status["link_voids"], {"voids": 1, "relinks": 0})


class LinkVoidUnchangedTests(unittest.TestCase):
    """Readers before writers (design 5): with the sidecar made and no void in it, every live run
    decides exactly as before (the same golden trace as with no sidecar, but for the note that the
    file was made, #268 row 164)."""

    def trace(self, settings: dict | None) -> dict:
        trace = defaults_off_trace(sync, settings, readers_ready=True)
        for name, scenario in trace.items():
            marks = scenario["ledger"]["watermarks"]
            noted = [row for row in marks if row[0] == "link_voids_file_made"]
            self.assertEqual(len(noted), 1, name)
            marks.remove(noted[0])
        return trace

    def test_golden_trace_with_an_empty_sidecar(self):
        trace = self.trace(None)
        self.assertEqual(trace_digest(trace), GOLDEN_TRACE_SHA256, json.dumps(trace_outline(trace), sort_keys=True))

    def test_golden_trace_creates_off_with_an_empty_sidecar(self):
        trace = self.trace({"shopify_create_enabled": False})
        self.assertEqual(trace_digest(trace), GOLDEN_TRACE_SHA256_CREATES_OFF)


class ImportLaterFixTests(LinkVoidTestCase):
    """PR-A G2 Lows folded into PR-B: L2 (consent read on a settled create), L3 (one call per
    create), L4 (held list order; never on both lists), L7 (H7's scope gate)."""

    def test_L2_a_create_found_by_the_settle_gets_the_consent_read(self):
        for answer, stopped in (({"email": "SUBSCRIBED", "sms": None}, "bf2_created_consent_unexpected"),
                                (FakeShopify.CONSENT_DEFAULT, None)):
            with self.subTest(answer=answer):
                self.fresh()
                self.add("IML01", phone=None, email=em(1), expiry=self.today())
                self.add("IML02", phone=None, email=em(2), expiry=self.today())
                self.shopify.create_mode = "uncertain"
                self.import_call(apply=True, max_creates=1)
                self.shopify.create_mode = "ok"
                found = self.shopify.add(replace(customer(1, phone=None, email=em(1), tags=()), first_name="Alpha", last_name="Tester"))
                self.shopify.consent_answer = answer
                self.now += timedelta(minutes=5)
                result = self.import_call(apply=True, max_creates=1)
                self.assertEqual(result["counts"].get("uncertain_write_resolved_linked"), 1)
                self.assertIn(found.gid, self.shopify.consent_reads)
                self.assertEqual(result["stopped"], stopped)
                self.assertEqual(result["counts"].get("bf2_created") or 0, 0 if stopped else 1)  # a stop decides nothing more

    def test_L3_a_create_is_listed_under_one_call_only(self):
        self.add("IML10", phone=None, email=em(10), expiry=self.today())
        first = self.import_call(apply=True)
        # The next call starts in the same second the first one ended in (runs share the lock).
        later = "bf2-" + "f" * 32
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, started_at, finished_at, summary) VALUES (?, ?, ?, '{}')",
                         (later, dl.ts(self.now), dl.ts(self.now + timedelta(minutes=5))))
        _, private_a = self.report(run=first["call_id"])
        _, private_b = self.report(run=later)
        self.assertEqual(([u["member_no"] for u in private_a["undo"]], private_b["undo"]), (["IML10"], []))
        screen, private = self.report(since=self.now - timedelta(minutes=1), until=self.now + timedelta(minutes=1))
        self.assertEqual([(u["member_no"], u["call_id"]) for u in private["undo"]], [("IML10", first["call_id"])])

    def test_L4_the_latest_call_wins_and_a_created_member_is_not_held(self):
        start = self.now - timedelta(minutes=1)
        self.add("IML20", "Cash", phone=None, email=em(20), expiry=self.today())  # H6, then fixed by staff and created
        self.add("IML21", "Walk In", phone=None, email=em(21), expiry=self.today())  # H6, then a different hold
        self.import_call()  # dry: both held
        self.ac2.members = [m for m in self.ac2.members if m.member_no not in ("IML20", "IML21")]
        self.add("IML20", "Alpha Tester", phone=None, email=em(20), expiry=self.today())
        self.add("IML21", "Alpha Tester", phone=None, email=em(21), expiry="")
        self.now += timedelta(minutes=10)
        applied = self.import_call(apply=True)
        self.assertEqual(self.codes_for(applied, "IML21"), ["bf2_member_expiry_unreadable"])
        _, private = self.report(since=start, until=self.now + timedelta(minutes=1))
        self.assertEqual([u["member_no"] for u in private["undo"]], ["IML20"])
        self.assertEqual([(h["member_no"], h["code"]) for h in private["held"]], [("IML21", "bf2_member_expiry_unreadable")])

    def test_L7_H7_holds_only_an_in_scope_member(self):
        for member, settings, code in (
            (dict(active="F", expiry=""), {}, "bf2_out_of_scope_inactive"),
            (dict(active="F", expiry="2019-12-31"), {}, "bf2_out_of_scope_inactive"),
            (dict(expiry=""), {"shopify_create_member_types": ["GUEST"]}, "bf2_out_of_scope_type"),
            (dict(expiry="1900-01-01"), {"shopify_create_member_types": ["GUEST"]}, "bf2_out_of_scope_type"),
            (dict(expiry=""), {}, "bf2_member_expiry_unreadable"),
        ):
            with self.subTest(member=member, settings=settings):
                self.fresh()
                self.add("IML30", phone=None, email=em(30), **member)
                result = self.import_call(**settings)
                self.assertEqual(self.outcome(result, "IML30"), [code])


class MissedMatchTests(SyncTestCase):
    """#268 row 23 (owner INT-AUT268-008, 22 Dec 2026): a sign-up and an AutoCount member with the
    same phone MemberNo that the sync does not link (outside the window, no created time, both
    number forms) become one missed-match case in its own file beside the ledger; ``missed-matches``
    lists the open ones (read-only, masked) and ``dismiss-missed-match`` closes one for good."""

    def signup(self, n: int, at: datetime = T0, **kwargs) -> sync.ShopifyCustomer:
        return self.shopify.add(replace(customer(n, registered=at, **kwargs), created_at=at))

    def staff(self, member_no: str, at: datetime | None, *, name="SOMEONE ELSE", log: bool = False) -> None:
        self.ac2.add(sync.Ac2Member(member_no, name, None, created_at=at), log=log)

    def report(self) -> dict:
        return sync.missed_matches_report(self.temp, make_config())

    def code(self, call) -> str:
        with self.assertRaises(dl.DirectLocalError) as caught:
            call()
        return caught.exception.code

    def test_no_file_means_no_cases_and_the_ledger_version_never_changes(self):
        self.assertEqual(self.report(), {"status": "ok", "open_count": 0, "open": [], "dismissed": 0, "closed_by_link": 0})
        self.signup(1)
        self.staff(sg(1), T0 + timedelta(days=2))
        self.now = T0 + timedelta(days=3)
        self.run_sync("shopify_to_ac2")
        self.assertTrue((self.temp / sync.MISSED_MATCHES_FILE).is_file())
        self.assertEqual(self.ledger.conn.execute("PRAGMA user_version").fetchone()[0], sync.SCHEMA_VERSION)
        self.assertEqual(sorted(p.name for p in self.temp.iterdir() if p.name.startswith(sync.MISSED_MATCHES_FILE) and not p.name.endswith(("-wal", "-shm"))),
                         [sync.MISSED_MATCHES_FILE])  # no temp file left behind

    def test_the_ledger_notes_each_answer_file_once_also_one_made_before_the_rule(self):
        """#268 row 157: never made is no answer, as on a first start; noted and gone is a refusal, also in the middle of a
        run; a file from before the rule is noted when the ledger is opened next."""

        def noted() -> dict[str, str]:
            return dict(tuple(row) for row in self.ledger.conn.execute("SELECT name, value FROM watermarks WHERE name LIKE '%_file_made'"))

        def reopen() -> None:
            self.ledger.close()
            self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)

        reopen()
        self.assertEqual((noted(), self.ledger.answered_pairs(), self.report()["status"]), ({}, {}, "ok"))
        self.ledger.mark_undo_readers_ready()
        self.ledger.mark_readers_ready()  # #268 row 164: the file with the voids is noted in the same way
        self.ledger.record_missed_match(gid(1), sg(1), "match_same_mobile_other_name", signed_up=T0, member_created=None, names_match=True)
        first = noted()
        self.assertEqual(set(first), {"link_undos_file_made", "link_voids_file_made", "missed_matches_file_made"})
        self.now += timedelta(days=1)
        reopen()
        self.assertEqual(noted(), first)
        self.ledger.conn.execute("DELETE FROM watermarks WHERE name LIKE '%_file_made'")
        reopen()
        self.assertEqual(set(noted()), set(first))
        self.assertEqual(self.ledger.conn.execute("PRAGMA user_version").fetchone()[0], sync.SCHEMA_VERSION)
        (self.temp / sync.MISSED_MATCHES_FILE).unlink()  # this ledger has not opened it yet
        with self.assertRaisesRegex(dl.DirectLocalError, "missed_matches_missing"):
            self.ledger.record_missed_match(gid(2), sg(2), "match_same_mobile_other_name", signed_up=T0, member_created=None, names_match=True)
        self.assertFalse((self.temp / sync.MISSED_MATCHES_FILE).exists())

    def test_a_shopify_side_skip_is_one_open_case_with_masked_numbers_days_and_the_name_rule(self):
        self.signup(1, first="Ann", last="Lee")
        self.staff(sg(1), T0 + timedelta(days=2), name="MARY ANN LEE")  # the 2-word rule: yes
        self.signup(2)
        self.staff(sg(2), T0 - timedelta(days=3))  # keyed before the sign-up, another name: no
        self.now = T0 + timedelta(days=3)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual(sorted(a for a in result["alerts"]), ["memberno_exists_outside_window"])
        report = self.report()
        self.assertEqual(report["open_count"], 2)
        by_ref = {case["case_ref"]: case for case in report["open"]}
        self.assertEqual(by_ref[self.ledger.ref("c", gid(1))], {
            "case_ref": self.ledger.ref("c", gid(1)), "member_ref": self.ledger.ref("m", sync.member_no_key(sg(1))),
            "customer_masked": "***001", "member_no_masked": "*******" + sg(1)[-3:], "code": "memberno_exists_outside_window",
            "signed_up_day": "2026-10-21", "member_created_day": "2026-10-23", "names_match": True, "found_day": "2026-10-24"})
        self.assertEqual((by_ref[self.ledger.ref("c", gid(2))]["names_match"], by_ref[self.ledger.ref("c", gid(2))]["member_created_day"]),
                         (False, "2026-10-18"))
        self.assert_no_pii(report)
        self.assertNotIn("gid://", json.dumps(report))
        self.now = T0 + timedelta(days=4)  # SKIPPED rows are not read again: still one case each
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ledger._missed_matches(create=False).execute("SELECT COUNT(*) FROM cases").fetchone()[0], 2)

    def test_created_time_missing_and_both_number_forms_are_cases_too(self):
        self.signup(3)
        self.staff(sg(3), None)  # no CreatedTime
        self.signup(4)
        self.staff(sg(4), T0)
        self.staff(local(4), T0)  # both forms of the phone: a conflict
        self.now = T0 + timedelta(days=1)
        self.run_sync("shopify_to_ac2")
        cases = {case["case_ref"]: case for case in self.report()["open"]}
        self.assertEqual((cases[self.ledger.ref("c", gid(3))]["code"], cases[self.ledger.ref("c", gid(3))]["member_created_day"]),
                         ("created_time_missing", None))
        self.assertEqual(cases[self.ledger.ref("c", gid(4))]["code"], "memberno_conflict")

    def test_an_ac2_side_skip_is_a_case_with_the_customer_it_found(self):
        self.now = T0 - timedelta(days=4)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.signup(5)
        self.staff(sg(5), T0 + timedelta(days=2), log=True)
        self.signup(6)
        self.staff(sg(6), None, log=True)
        self.now = T0 + timedelta(days=3)
        self.run_sync("ac2_to_shopify")
        cases = {case["case_ref"]: case for case in self.report()["open"]}
        self.assertEqual(cases[self.ledger.ref("c", gid(5))]["code"], "memberno_exists_outside_window")
        self.assertEqual(cases[self.ledger.ref("c", gid(5))]["member_ref"], self.ledger.ref("m", sync.member_no_key(sg(5))))
        self.assertEqual(cases[self.ledger.ref("c", gid(6))]["code"], "created_time_missing")

    def test_a_link_by_any_route_or_a_dismissal_closes_a_case(self):
        for n in (7, 8, 9):
            self.signup(n)
            self.staff(sg(n), T0 + timedelta(days=2))
        self.now = T0 + timedelta(days=3)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.report()["open_count"], 3)
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(7), sg(7), "matched", "test_link")  # the customer is linked
            self.ledger.add_link(conn, gid(70), sg(8), "matched", "test_link")  # the member is linked to someone else
        ref = self.ledger.ref("c", gid(9))
        dry = self.ledger.dismiss_missed_match(ref, apply=False)
        self.assertEqual((dry["mode"], dry["case"]["case_ref"]), ("dry_run", ref))
        self.assertEqual(self.report()["open_count"], 1)  # a dry run changes nothing
        applied = self.ledger.dismiss_missed_match(ref, apply=True)
        self.assertEqual((applied["mode"], applied["dismissed"]), ("applied", True))
        self.assertEqual(self.report(), {"status": "ok", "open_count": 0, "open": [], "dismissed": 1, "closed_by_link": 2})
        self.assert_no_pii(applied)

    def test_dismiss_refusals(self):
        self.signup(10)
        self.staff(sg(10), T0 + timedelta(days=2))
        self.now = T0 + timedelta(days=3)
        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match("c-" + "0" * 20, apply=True)), "missed_match_unknown")  # no file yet
        self.run_sync("shopify_to_ac2")
        ref = self.ledger.ref("c", gid(10))
        for bad in ("nope", "m-" + "0" * 20, None, ref.upper()):
            self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(bad, apply=True)), "missed_match_ref_invalid")
        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match("c-" + "0" * 20, apply=True)), "missed_match_unknown")
        self.ledger.dismiss_missed_match(ref, apply=True)
        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(ref, apply=True)), "missed_match_already_dismissed")
        self.signup(11)
        self.staff(sg(11), T0 + timedelta(days=2))
        self.run_sync("shopify_to_ac2")
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(11), sg(11), "matched", "test_link")
        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(self.ledger.ref("c", gid(11)), apply=True)), "missed_match_already_linked")

    def test_rows_are_never_changed_or_deleted(self):
        self.signup(12)
        self.staff(sg(12), T0 + timedelta(days=2))
        self.now = T0 + timedelta(days=3)
        self.run_sync("shopify_to_ac2")
        self.ledger.dismiss_missed_match(self.ledger.ref("c", gid(12)), apply=True)
        conn = self.ledger._missed_matches(create=False)
        for statement in ("UPDATE cases SET names_match = 1", "DELETE FROM cases", "UPDATE dismissals SET dismissed_at = 'x'",
                          "DELETE FROM dismissals", "UPDATE meta SET sync_ledger_id = 'x'", "DELETE FROM meta"):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.DatabaseError):
                conn.execute(statement)

    def test_a_file_from_another_ledger_is_refused(self):
        self.signup(13)
        self.staff(sg(13), T0 + timedelta(days=2))
        self.now = T0 + timedelta(days=3)
        self.run_sync("shopify_to_ac2")
        self.ledger._mm_conn.close()
        self.ledger._mm_conn = None
        other = sqlite3.connect(self.temp / sync.MISSED_MATCHES_FILE, isolation_level=None)
        other.execute("DROP TRIGGER meta_immutable")
        other.execute("UPDATE meta SET sync_ledger_id = 'sync-other'")
        other.close()
        self.assertEqual(self.code(self.report), "missed_matches_binding_mismatch")
        self.assertEqual(self.code(lambda: self.ledger.missed_match_case("c-" + "0" * 20)), "missed_matches_binding_mismatch")

    def test_a_case_that_cannot_be_kept_is_an_alert_and_the_run_completes(self):
        self.signup(14)
        self.staff(sg(14), T0 + timedelta(days=2))
        self.now = T0 + timedelta(days=3)
        with mock.patch.object(self.ledger, "record_missed_match", side_effect=dl.DirectLocalError("missed_matches_unreadable")):
            result = self.run_sync("shopify_to_ac2")
        self.assertEqual(result["status"], "completed_with_alerts")
        self.assertEqual(sorted(result["alerts"]), ["memberno_exists_outside_window", "missed_match_unrecorded"])
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid(14),)).fetchone()[:],
                         ("SKIPPED", "memberno_exists_outside_window"))


class MatchQuestionTests(SyncTestCase):
    """#268 row 82: the questions of the matching rule in the missed-match file, one line per customer and
    member. The sync writes them only with match_rule_enabled (test_member_match_rule), so each test records its own."""

    NEW_TABLES = {"match_questions", "match_answers"}

    def ask(self, n: int, m: int, code: str = "match_other_mobile", **values) -> bool:
        return self.ledger.record_missed_match(gid(n), sg(m), code, **{"signed_up": T0, "member_created": T0 - timedelta(days=900), "names_match": True, **values})

    def ref(self, n: int, m: int) -> str:
        return self.ledger.ref("c", f"match:{gid(n)}:{sync.member_no_key(sg(m))}")

    def report(self) -> dict:
        return sync.missed_matches_report(self.temp, make_config())

    def open_refs(self) -> set[str]:
        return {case["case_ref"] for case in self.report()["open"]}

    def tables(self) -> set[str]:
        with closing(sqlite3.connect(self.temp / sync.MISSED_MATCHES_FILE)) as conn:
            return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

    def code(self, call) -> str:
        with self.assertRaises(dl.DirectLocalError) as caught:
            call()
        return caught.exception.code

    def link(self, n: int, m: int, origin: str = "matched") -> None:
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(n), sg(m), origin, "test_link")

    def undo(self, n: int, m: int) -> None:
        sync.undo_link_pair(self.ledger, claims=sync.ClaimLinks({}, {}), customer_ref=self.ledger.ref("c", gid(n)),
                            member_ref=self.ledger.ref("m", sync.member_no_key(sg(m))), apply=True)

    def test_every_code_is_kept_and_listed_masked(self):
        for n, code in enumerate(member_match.QUESTION_CODES, start=1):
            self.assertTrue(self.ask(n, n + 40, code, member_created=None, names_match=False))
        report = self.report()
        self.assertEqual((report["open_count"], {case["code"] for case in report["open"]}), (len(member_match.QUESTION_CODES), set(member_match.QUESTION_CODES)))
        case = next(case for case in report["open"] if case["case_ref"] == self.ref(1, 41))
        self.assertEqual(case, {"case_ref": self.ref(1, 41), "member_ref": self.ledger.ref("m", sync.member_no_key(sg(41))), "customer_masked": "***001",
                                "member_no_masked": "*******" + sg(41)[-3:], "code": member_match.QUESTION_CODES[0], "signed_up_day": "2026-10-21",
                                "member_created_day": None, "names_match": False, "found_day": "2026-10-22"})
        self.assert_no_pii(report)
        self.assertNotIn("gid://", json.dumps(report))
        for unknown in ("match_something_else", "pair_already_answered", "side_already_linked"):
            self.assertEqual(self.code(lambda: self.ask(50, 51, unknown)), "missed_match_code_invalid")

    def test_one_line_per_customer_and_member_and_the_first_reason_stays(self):
        self.assertEqual([self.ask(1, 2), self.ask(1, 3), self.ask(4, 2)], [True, True, True])
        self.assertFalse(self.ask(1, 2, "match_second_candidate"))
        self.assertEqual(self.open_refs(), {self.ref(1, 2), self.ref(1, 3), self.ref(4, 2)})
        self.assertEqual({case["code"] for case in self.report()["open"]}, {"match_other_mobile"})

    def test_not_same_closes_that_one_pair_for_good_and_nothing_else(self):
        self.ask(1, 2)
        self.ask(1, 3)
        self.ledger.record_missed_match(gid(1), sg(1), "created_time_missing", signed_up=T0, member_created=None, names_match=True)
        dry = self.ledger.dismiss_missed_match(self.ref(1, 2), apply=False)
        self.assertEqual((dry["mode"], dry["case"]["case_ref"], self.report()["open_count"]), ("dry_run", self.ref(1, 2), 3))
        self.assertEqual(self.ledger.dismiss_missed_match(self.ref(1, 2), apply=True)["dismissed"], True)
        self.assertEqual((self.open_refs(), self.report()["dismissed"]), ({self.ref(1, 3), self.ledger.ref("c", gid(1))}, 1))
        self.assertFalse(self.ledger.missed_match_dismissed(gid(1)))  # today's own-number case and near numbers know nothing of it
        self.assertEqual(self.ledger.near_numbers_not_same(gid(1)), set())
        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(self.ref(1, 2), apply=True)), "missed_match_already_dismissed")
        self.assertEqual(self.code(lambda: self.ask(1, 2)), "missed_match_code_not_kept")  # never asked again
        self.assertEqual(self.report()["open_count"], 2)

    def test_a_link_of_either_side_closes_a_question(self):
        self.ask(1, 2)
        self.ask(3, 4)
        self.ask(5, 6)
        self.link(1, 90)
        self.link(91, 4)
        self.assertEqual((self.open_refs(), self.report()["closed_by_link"]), ({self.ref(5, 6)}, 2))
        for n, m in ((1, 2), (3, 4)):
            self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(self.ref(n, m), apply=True)), "missed_match_already_linked")

    def test_a_question_about_a_linked_side_stays_until_both_sides_are_linked(self):
        for n, code, origin in ((1, "match_record_ours", "created_in_ac2"), (11, "match_linked_record_gone", "matched")):
            with self.subTest(code=code):
                self.link(n, n + 1, origin)  # the record we made, or the one that is gone
                self.ask(n, n + 2, code)
                self.assertEqual(self.open_refs(), {self.ref(n, n + 2)})
                self.assertEqual(self.ledger.dismiss_missed_match(self.ref(n, n + 2), apply=False)["mode"], "dry_run")
                self.link(n + 3, n + 2)
                self.assertEqual(self.open_refs(), set())
                self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(self.ref(n, n + 2), apply=True)), "missed_match_already_linked")

    def test_a_question_about_a_record_we_made_closes_when_one_side_gets_its_own_partner(self):
        """Row 99. ``created``: the side whose record we made for the other one."""

        for n, created, own in ((1, (1, 3), (1, 90)), (11, (91, 12), (92, 12))):
            with self.subTest(created=created):
                self.ledger.mark_undo_readers_ready()
                self.ask(n, n + 1, "match_record_ours")
                self.link(*created, origin="created_in_ac2")
                self.assertEqual(self.open_refs(), {self.ref(n, n + 1)})  # the link we made ourselves settles nothing
                self.undo(*created)
                self.assertEqual(self.open_refs(), {self.ref(n, n + 1)})
                self.ledger.conn.execute("INSERT INTO lu.pair_relinks VALUES (?, ?, ?, 'matched', 'owner_link_after_skip', ?)",
                                         (gid(own[0]), sg(own[1]), sg(own[1]), dl.ts(self.now)))
                self.assertEqual(self.open_refs(), set())
                self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(self.ref(n, n + 1), apply=True)), "missed_match_already_linked")

    def test_an_undone_pair_is_not_asked_again_but_its_sides_may_be(self):
        self.ledger.mark_undo_readers_ready()
        self.ask(1, 2)
        self.ask(1, 3)
        self.ask(1, 4, "match_record_ours")
        self.link(1, 2)
        self.assertEqual(self.open_refs(), set())
        self.undo(1, 2)
        self.assertEqual(self.open_refs(), {self.ref(1, 3), self.ref(1, 4)})
        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(self.ref(1, 2), apply=True)), "missed_match_already_linked")
        self.assertEqual(self.ledger.dismiss_missed_match(self.ref(1, 3), apply=True)["dismissed"], True)

    def test_lines_and_answers_are_never_changed_or_deleted(self):
        self.ask(1, 2)
        self.ledger.dismiss_missed_match(self.ref(1, 2), apply=True)
        conn = self.ledger._missed_matches(create=False)
        for statement in ("UPDATE match_questions SET code = 'match_near_mobile'", "DELETE FROM match_questions", "UPDATE match_answers SET closed_at = 'x'",
                          "DELETE FROM match_answers", "INSERT INTO match_questions SELECT customer_gid, 'X', 'x', 'memberno_conflict', NULL, NULL, 1, found_at FROM match_questions",
                          "INSERT INTO match_answers VALUES ('gid://shopify/Customer/1', 'x', 'not_same', 'x')"):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.DatabaseError):
                conn.execute(statement)

    def test_a_file_made_by_the_code_before_keeps_its_questions_and_takes_the_new_ones(self):
        """Both older kinds of file: with the near-number tables, and from before them."""

        for with_near in (True, False):
            with self.subTest(with_near=with_near):
                self.tearDown()
                self.setUp()
                schema = sync.MISSED_MATCHES_SCHEMA if with_near else sync.MISSED_MATCHES_SCHEMA.replace(sync.NEAR_NUMBERS_SCHEMA.lstrip(), "")
                with mock.patch.object(sync, "MISSED_MATCHES_SCHEMA", schema):
                    conn = self.ledger._missed_matches(create=True)
                conn.execute("INSERT INTO cases VALUES (?, ?, ?, 'created_time_missing', NULL, NULL, 1, ?)", (gid(20), sg(20), sg(20), dl.ts(T0)))
                conn.execute("INSERT INTO cases VALUES (?, ?, ?, 'memberno_conflict', NULL, NULL, 0, ?)", (gid(21), sg(21), sg(21), dl.ts(T0)))
                old = {self.ledger.ref("c", gid(20)), self.ledger.ref("c", gid(21))}
                if with_near:
                    self.ledger.record_missed_match(gid(22), sg(23), "memberno_one_slip_away", signed_up=T0, member_created=T0, names_match=True)
                    old.add(self.ledger.ref("c", f"near:{gid(22)}:{sg(23)}"))
                self.assertEqual(self.open_refs(), old)
                self.assertFalse(self.NEW_TABLES & self.tables())
                self.ask(1, 2)
                self.assertTrue(self.NEW_TABLES <= self.tables())
                self.assertEqual(self.open_refs(), old | {self.ref(1, 2)})
                for ref in old:
                    self.assertEqual(self.ledger.dismiss_missed_match(ref, apply=True)["dismissed"], True)
                self.assertEqual(self.open_refs(), {self.ref(1, 2)})

    def test_a_full_day_of_the_sync_asks_no_match_question(self):
        """Today's behaviour, with every link setting on: a skip is kept as before, and the new tables are not even made."""

        self.shopify.add(replace(customer(1), created_at=T0))
        self.ac2.add(sync.Ac2Member(sg(1), "BRAVO OTHER", None, created_at=T0 - timedelta(days=900), member_type="MEMBER", is_active="T", no_shopify=False), log=False)
        self.shopify.add(replace(customer(2, email=em(2)), created_at=T0))  # the rule would link this one on the email and the name
        self.ac2.add(sync.Ac2Member("M000123", "ALPHA TESTER", None, em(2), created_at=T0 - timedelta(days=900), member_type="MEMBER", is_active="T", no_shopify=False), log=False)
        with tempfile.TemporaryDirectory() as core:
            make_member_core_ledger(Path(core))
            result = self.run_sync("both", older_member_link_enabled=True, near_number_check_enabled=True, member_core_state_root=core, shopify_create_enabled=False)
        self.assertEqual(result["alerts"], ["memberno_exists_outside_window", "created_after_wait"])
        self.assertEqual(self.open_refs(), {self.ledger.ref("c", gid(1))})
        self.assertFalse(self.NEW_TABLES & self.tables())
        self.assertEqual(self.links(), {gid(2): sg(2)})  # as today: a new record, linked to that one

    def test_an_open_or_answered_question_changes_no_link_of_today(self):
        """The same customer and member, once with a match question and once with it answered NOT SAME: the sync links them as before."""

        for answered in (None, False, True):
            with self.subTest(answered=answered):
                self.tearDown()
                self.setUp()
                self.shopify.add(replace(customer(1), created_at=T0))
                self.ac2.add(sync.Ac2Member(sg(1), "BRAVO OTHER", None, created_at=T0 + timedelta(hours=1)), log=False)
                if answered is not None:
                    self.ask(1, 1)
                if answered:
                    self.ledger.dismiss_missed_match(self.ref(1, 1), apply=True)
                self.assertEqual((self.run_sync("both")["alerts"], self.links()), ([], {gid(1): sg(1)}))
                self.assertEqual(self.ledger.link_for_gid(gid(1))["code"], "memberno_and_created_time_match")


class LinkPairTests(SyncTestCase):
    """#268 row 22 (owner INT-AUT268-008, 22 Dec 2026): ``link-pair`` links one named member and one
    named customer that the sync skipped outside the window (or without a created time), on the
    owner's word, and nothing more: no AutoCount or Shopify write, the same one link a normal match
    adds. Dry run first; every refusal has its own code."""

    def setUp(self):
        super().setUp()
        self.claims = sync.ClaimLinks({}, {})
        self.shopify.add(replace(customer(20, first="Ann", last="Lee"), created_at=T0))
        self.ac2.add(sync.Ac2Member(sg(20), "ANN LEE", None, created_at=T0 + timedelta(days=2)))
        self.now = T0 + timedelta(days=3)
        self.run_sync("shopify_to_ac2")
        self.cref, self.mref = self.ledger.ref("c", gid(20)), self.ledger.ref("m", sync.member_no_key(sg(20)))
        self.ledger.mark_undo_readers_ready()  # the VM step after the repin; LinkUndoTests covers before it

    def link(self, cref=None, mref=None, *, apply=False, claims="default"):
        return sync.link_pair(self.ledger, make_config(), shopify=self.shopify, ac2=self.ac2,
                              claims=self.claims if claims == "default" else claims,
                              customer_ref=cref or self.cref, member_ref=mref or self.mref, apply=apply)

    def code(self, **kwargs) -> str:
        with self.assertRaises(dl.DirectLocalError) as caught:
            self.link(**kwargs)
        return caught.exception.code

    def test_a_member_number_typed_with_a_plus_is_linked_on_the_owners_word(self):
        # #268 row 56: the case the sign-up leaves for the owner can also be answered LINK.
        other = FOREIGN_DIGITS[:-1] + "7"
        for n, digits, typed in ((21, sg(21), plus(sg(21))), (22, FOREIGN_DIGITS, plus(FOREIGN_DIGITS)),
                                 (23, sg(23), f"+65 {local(23)[:4]}-{local(23)[4:]}"), (24, other, f"+{other[:2]} {other[2:]}")):
            with self.subTest(length=len(digits), gaps=typed != plus(digits)):
                self.shopify.add(replace(customer(n, first="Ann", last=None, phone=plus(digits)), created_at=T0))
                self.ac2.add(sync.Ac2Member(typed, "ANN LEE", None, created_at=T0 - timedelta(days=40)))
                self.run_sync("shopify_to_ac2")
                refs = {"cref": self.ledger.ref("c", gid(n)), "mref": self.ledger.ref("m", typed)}
                self.assertEqual(self.link(**refs)["result"], "would_link")
                self.assertEqual(self.link(**refs, apply=True)["result"], "linked")
                self.assertEqual(self.links()[gid(n)], typed)

    def test_dry_run_shows_the_pair_masked_and_writes_nothing(self):
        result = self.link()
        self.assertEqual(result, {
            "status": "ok", "mode": "dry_run", "result": "would_link", "customer_ref": self.cref, "member_ref": self.mref,
            "customer_masked": "***020", "member_no_masked": "*******" + sg(20)[-3:], "skip_codes": ["memberno_exists_outside_window"],
            "signed_up_day": "2026-10-21", "member_created_day": "2026-10-23", "names_match": True, "older_member_doubt": "switch_off"})
        self.assertEqual(self.links(), {})
        self.assert_no_pii(result)
        self.assertNotIn("gid://", json.dumps(result))

    def test_apply_adds_the_one_normal_link_reads_it_back_and_closes_the_case(self):
        result = self.link(apply=True)
        self.assertEqual((result["mode"], result["result"]), ("apply", "linked"))
        row = self.ledger.link_for_gid(gid(20))
        self.assertEqual((row["member_no"], row["origin"], row["code"]), (sg(20), "matched", sync.LINK_PAIR_CODE))
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid(20),)).fetchone()[:],
                         ("DONE", sync.LINK_PAIR_CODE))
        self.assertEqual((self.ac2.creates, self.shopify.created, self.ac2.generator_calls), ([], [], 0))  # never a write
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0], 0)
        self.assertEqual(sync.missed_matches_report(self.temp, make_config())["closed_by_link"], 1)
        self.assertEqual(self.code(apply=True), "link_pair_customer_linked")  # once only

    def test_a_pair_skipped_before_cases_were_kept_links_from_its_skipped_rows(self):
        # The live pairs were skipped by older code: SKIPPED rows, no case file entry.
        self.shopify.add(replace(customer(21, first="Bo", last="Tan"), created_at=T0))
        self.ac2.add(sync.Ac2Member(sg(21), "BO TAN", None, created_at=T0 + timedelta(days=2)))
        with mock.patch.object(self.ledger, "record_missed_match"):
            self.run_sync("shopify_to_ac2")
        self.assertIsNone(self.ledger.missed_match_case(self.ledger.ref("c", gid(21))))
        cref, mref = self.ledger.ref("c", gid(21)), self.ledger.ref("m", sync.member_no_key(sg(21)))
        self.assertEqual(self.link(cref, mref)["skip_codes"], ["memberno_exists_outside_window"])
        self.assertEqual(self.link(cref, mref, apply=True)["result"], "linked")
        self.assertEqual(self.ledger.link_for_gid(gid(21))["member_no"], sg(21))

    def test_an_ac2_side_skip_whose_customer_this_ledger_never_registered_links_by_the_members_phone(self):
        self.now = T0 - timedelta(days=4)
        self.run_sync("ac2_to_shopify")
        self.shopify.add(replace(customer(21), created_at=T0))
        self.ac2.add(sync.Ac2Member(sg(21), "SOMEONE ELSE", None, created_at=T0 + timedelta(days=2)), log=True)
        self.now = T0 + timedelta(days=3)
        self.run_sync("ac2_to_shopify")
        self.assertIsNone(self.ledger.conn.execute("SELECT 1 FROM shopify_pending WHERE customer_gid = ?", (gid(21),)).fetchone())
        # Not in the case file either (as for a pair skipped before it existed).
        self.ledger._missed_matches(create=False).execute("DROP TRIGGER cases_no_delete")
        self.ledger._missed_matches(create=False).execute("DELETE FROM cases WHERE customer_gid = ?", (gid(21),))
        cref, mref = self.ledger.ref("c", gid(21)), self.ledger.ref("m", sync.member_no_key(sg(21)))
        result = self.link(cref, mref, apply=True)
        self.assertEqual((result["result"], result["skip_codes"], result["names_match"]), ("linked", ["memberno_exists_outside_window"], False))
        self.assertEqual(self.ledger.conn.execute("SELECT state, code FROM ac2_pending WHERE member_no_key = ?", (sync.member_no_key(sg(21)),)).fetchone()[:],
                         ("DONE", sync.LINK_PAIR_CODE))

    def test_a_created_time_missing_skip_is_linkable(self):
        self.shopify.add(replace(customer(22), created_at=T0))
        self.ac2.add(sync.Ac2Member(sg(22), "SOMEONE ELSE", None, created_at=None))
        self.run_sync("shopify_to_ac2")
        result = self.link(self.ledger.ref("c", gid(22)), self.ledger.ref("m", sync.member_no_key(sg(22))))
        self.assertEqual((result["skip_codes"], result["member_created_day"]), (["created_time_missing"], None))

    def test_refusals_each_with_its_own_code(self):
        for cref, mref in (("nope", None), (None, "nope"), (self.mref, self.cref), (self.cref.upper(), None)):
            self.assertEqual(self.code(cref=cref, mref=mref), "link_pair_ref_invalid")
        self.assertEqual(self.code(claims=None), "link_pair_member_core_unset")
        self.assertEqual(self.code(cref="c-" + "0" * 20), "link_pair_customer_unknown")
        self.assertEqual(self.code(mref="m-" + "0" * 20), "link_pair_member_mismatch")
        self.claims = sync.ClaimLinks({gid(20): "OTHER"}, {})
        self.assertEqual(self.code(), "link_pair_claim_linked")
        self.claims = sync.ClaimLinks({}, {sync.member_no_key(sg(20)): gid(99)})
        self.assertEqual(self.code(), "link_pair_claim_linked")
        self.claims = sync.ClaimLinks({}, {}, {(gid(20), sync.member_no_key(sg(20))): "2026-11-01T00:00:00Z"})
        self.assertEqual(self.code(), "link_pair_unlinked_by_staff")
        self.claims = sync.ClaimLinks({}, {})
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, code, created_at, updated_at) "
                         "VALUES ('w-1', 'ac2_to_shopify', NULL, ?, ?, 'UNCERTAIN', NULL, 'x', 'x')", (sg(20), sync.member_no_key(sg(20))))
        self.assertEqual(self.code(), "link_pair_open_write")
        with self.ledger.tx() as conn:
            conn.execute("UPDATE writes SET state = 'RESOLVED' WHERE write_id = 'w-1'")
        self.ledger.dismiss_missed_match(self.cref, apply=True)
        self.assertEqual(self.code(), "link_pair_dismissed")

    def test_the_phone_must_still_be_exactly_one_member_number(self):
        self.ac2.members[0] = replace(self.ac2.members[0], member_no="X" + sg(20))  # renumbered since the skip
        self.assertEqual(self.code(), "link_pair_phone_not_member_no")
        self.ac2.members[0] = replace(self.ac2.members[0], member_no=sg(20))
        self.ac2.add(sync.Ac2Member(local(20), "ANN LEE", None, created_at=T0))  # both number forms now
        self.assertEqual(self.code(), "link_pair_memberno_conflict")
        self.ac2.members.pop()
        self.shopify.customers[gid(20)] = replace(self.shopify.customers[gid(20)], phone=None)
        self.assertEqual(self.code(), "link_pair_phone_missing")
        del self.shopify.customers[gid(20)]
        self.assertEqual(self.code(), "link_pair_customer_not_found")

    def test_either_side_linked_elsewhere_is_refused(self):
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(71), sg(20), "matched", "test_link")
        self.assertEqual(self.code(), "link_pair_member_linked")

    def test_a_pair_skipped_for_another_reason_is_refused(self):
        self.shopify.add(replace(customer(23), created_at=T0))
        self.ac2.add(sync.Ac2Member(sg(23), "SOMEONE ELSE", None, created_at=T0))
        self.ac2.add(sync.Ac2Member(local(23), "SOMEONE ELSE", None, created_at=T0))
        self.run_sync("shopify_to_ac2")  # memberno_conflict
        self.ac2.members.pop()  # staff fix AutoCount afterwards
        self.assertEqual(self.code(cref=self.ledger.ref("c", gid(23)), mref=self.ledger.ref("m", sync.member_no_key(sg(23)))), "link_pair_not_skipped")


class LinkUndoTests(SyncTestCase):
    """#268 row 22 undo (Controller option A, 22 Dec 2026): ``link-pair --undo`` adds one undo record
    that every reader honours. Apply and undo are refused until the undo readers-ready mark (set on
    the VM once every member tool runs this code); dry runs work at any time. The sync itself keeps
    both sides held, so an undone pair is linked again only by another explicit ``link-pair``."""

    def setUp(self):
        super().setUp()
        self.claims = sync.ClaimLinks({}, {})
        self.shopify.add(replace(customer(20, first="Ann", last="Lee"), created_at=T0))
        self.ac2.add(sync.Ac2Member(sg(20), "ANN LEE", None, created_at=T0 + timedelta(days=2)))
        self.now = T0 + timedelta(days=3)
        self.run_sync("shopify_to_ac2")
        self.cref, self.mref = self.ledger.ref("c", gid(20)), self.ledger.ref("m", sync.member_no_key(sg(20)))

    def link(self, cref=None, mref=None, *, apply=False):
        return sync.link_pair(self.ledger, make_config(), shopify=self.shopify, ac2=self.ac2, claims=self.claims,
                              customer_ref=cref or self.cref, member_ref=mref or self.mref, apply=apply)

    def undo(self, cref=None, mref=None, *, apply=False, claims="default"):
        return sync.undo_link_pair(self.ledger, claims=self.claims if claims == "default" else claims,
                                   customer_ref=cref or self.cref, member_ref=mref or self.mref, apply=apply)

    def code(self, call) -> str:
        with self.assertRaises(dl.DirectLocalError) as caught:
            call()
        return caught.exception.code

    def reader_links(self) -> dict[str, str]:
        conn = sqlite3.connect((self.temp / sync.LEDGER_FILE).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            return {row[0]: row[1] for row in sync.read_effective_links(conn, self.temp)}
        finally:
            conn.close()

    def digest(self) -> dict:
        return sync.ledger_digest(self.temp, hours=24, now=self.now, config=make_config())

    def linked_and_undone(self) -> None:
        self.ledger.mark_undo_readers_ready()
        self.link(apply=True)
        self.undo(apply=True)

    def test_apply_and_undo_are_refused_before_the_mark_and_dry_runs_work(self):
        self.assertEqual(self.link()["result"], "would_link")
        self.assertEqual(self.code(lambda: self.link(apply=True)), "link_pair_undo_readers_not_ready")
        self.assertEqual(self.links(), {})
        with self.ledger.tx() as conn:  # a hand link made some other way still cannot be undone before the mark
            self.ledger.add_link(conn, gid(20), sg(20), "matched", sync.LINK_PAIR_CODE)
        self.assertEqual(self.undo()["result"], "would_undo")
        self.assertEqual(self.code(lambda: self.undo(apply=True)), "link_pair_undo_readers_not_ready")
        self.assertFalse((self.temp / sync.LINK_UNDOS_FILE).exists())
        self.assertEqual(self.reader_links(), {gid(20): sg(20)})

    def test_the_mark_is_made_once_and_bound_to_this_ledger(self):
        self.assertIsNone(self.ledger.undo_readers_ready())
        self.assertEqual(self.ledger.mark_undo_readers_ready(), {"status": "created"})
        self.assertEqual(self.ledger.mark_undo_readers_ready(), {"status": "existing"})
        self.assertEqual(self.ledger.undo_readers_ready()["reader_version"], sync.LINK_UNDO_READER_VERSION)
        self.assertEqual(list(self.temp.glob("*.tmp")), [])

    def test_undo_takes_the_link_out_of_every_reader_and_says_what_it_cannot_take_back(self):
        self.ledger.mark_undo_readers_ready()
        self.link(apply=True)
        self.assertEqual((self.reader_links(), self.digest()["open"]["links"]), ({gid(20): sg(20)}, 1))
        self.assertEqual(sync.missed_matches_report(self.temp, make_config())["open_count"], 0)
        dry = self.undo()
        self.assertEqual(dry, {"status": "ok", "mode": "dry_run", "result": "would_undo", "customer_ref": self.cref, "member_ref": self.mref,
                               "customer_masked": "***020", "member_no_masked": "*******" + sg(20)[-3:], "linked_day": "2026-10-24",
                               "link_code": "owner_link_after_skip", "link_origin": "matched", "tags_and_discount": "come_off_at_next_tags_run",
                               "not_taken_back": ["autocount_member_type", "autocount_member_email", "shopify_birthday_month"],
                               "seen": {"member_core_claim": False, "sync_writes_since_link": 0}})
        self.assert_no_pii(dry)
        result = self.undo(apply=True)
        self.assertEqual((result["mode"], result["result"]), ("apply", "undone"))
        self.assertEqual(self.reader_links(), {})
        self.assertEqual((self.digest()["open"]["links"], self.digest()["link_undos"]), (0, {"undos": 1, "pair_relinks": 0}))
        self.assertIsNone(self.ledger.reader_link_for(gid=gid(20)))
        # The case is open again, so the owner can say NOT SAME.
        self.assertEqual(sync.missed_matches_report(self.temp, make_config())["open_count"], 1)
        self.assertEqual(self.ledger.dismiss_missed_match(self.cref, apply=True)["dismissed"], True)
        # The ledger keeps its row; the sync's own view still holds the pair.
        self.assertEqual(self.links(), {gid(20): sg(20)})
        self.assertIsNotNone(self.ledger.link_for_gid(gid(20)))
        self.assertEqual(self.code(lambda: self.undo(apply=True)), "link_pair_undo_link_unknown")

    def test_undo_lists_a_claim_and_later_writes_for_a_hand_check(self):
        self.ledger.mark_undo_readers_ready()
        self.link(apply=True)
        self.claims = sync.ClaimLinks({gid(20): sync.member_no_key("OTHER1")}, {})
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, code, created_at, updated_at) "
                         "VALUES ('w-9', 'ac2_to_shopify', ?, ?, ?, 'RESOLVED', NULL, ?, ?)",
                         (gid(20), sg(20), sync.member_no_key(sg(20)), dl.ts(self.now + timedelta(hours=1)), dl.ts(self.now)))
        dry = self.undo()
        self.assertEqual((dry["seen"], dry["tags_and_discount"]), ({"member_core_claim": True, "sync_writes_since_link": 1}, "kept_by_member_core_claim"))
        # #268 row 154: a claim of this very pair does not count once it is undone here, so it keeps no tag.
        self.claims = sync.ClaimLinks({gid(20): sync.member_no_key(sg(20))}, {})
        self.assertEqual(self.undo()["tags_and_discount"], "come_off_at_next_tags_run")

    def test_the_sync_never_links_or_creates_an_undone_pair_by_itself(self):
        self.linked_and_undone()
        # Now the member's time would match within the 1-day window if the pair were decided again.
        self.ac2.members[0] = replace(self.ac2.members[0], created_at=T0 + timedelta(hours=1))
        self.shopify.customers[gid(20)] = replace(self.shopify.customers[gid(20)], updated_at=self.now)
        self.now += timedelta(days=1)
        self.run_sync("both")
        self.assertEqual((self.links(), self.ac2.creates, self.shopify.created), ({gid(20): sg(20)}, [], []))
        self.assertEqual(self.reader_links(), {})
        self.assertEqual(self.ledger.conn.execute("SELECT COUNT(*) FROM lu.pair_relinks").fetchone()[0], 0)
        # Even read again from scratch (no pending rows), the sync's own view holds the pair.
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM shopify_pending WHERE customer_gid = ?", (gid(20),))
            conn.execute("DELETE FROM ac2_pending WHERE member_no_key = ?", (sync.member_no_key(sg(20)),))
        self.run_sync("both")
        self.assertEqual((self.links(), self.ac2.creates, self.reader_links()), ({gid(20): sg(20)}, [], {}))

    def test_an_undone_pair_links_again_only_by_link_pair_and_only_once(self):
        self.linked_and_undone()
        dry = self.link()
        self.assertEqual(dry["skip_codes"], ["link_undone", "memberno_exists_outside_window"])
        self.assertEqual(self.link(apply=True)["result"], "linked")
        self.assertEqual(self.reader_links(), {gid(20): sg(20)})
        self.assertEqual(self.digest()["link_undos"], {"undos": 1, "pair_relinks": 1})
        self.assertEqual(self.undo(apply=True)["result"], "undone")  # the relink itself can be undone
        self.assertEqual(self.reader_links(), {})
        self.assertEqual(self.code(lambda: self.link(apply=True)), "link_pair_link_conflict")

    def test_an_undone_side_is_linked_again_only_to_its_own_partner(self):
        self.linked_and_undone()
        self.shopify.add(replace(customer(24), phone=self.shopify.customers[gid(20)].phone, created_at=T0))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.code(lambda: self.link(self.ledger.ref("c", gid(24)), self.mref)), "link_pair_undone_pair_differs")

    def test_undo_refusals_each_with_its_own_code(self):
        self.ledger.mark_undo_readers_ready()
        self.link(apply=True)
        self.assertEqual(self.code(lambda: self.undo(cref="nope")), "link_pair_ref_invalid")
        self.assertEqual(self.code(lambda: self.undo(claims=None)), "link_pair_member_core_unset")
        self.assertEqual(self.code(lambda: self.undo(cref="c-" + "0" * 20)), "link_pair_undo_link_unknown")
        self.assertEqual(self.code(lambda: self.undo(mref="m-" + "0" * 20)), "link_pair_member_mismatch")
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, code, created_at, updated_at) "
                         "VALUES ('w-1', 'ac2_to_shopify', NULL, ?, ?, 'UNCERTAIN', NULL, 'x', 'x')", (sg(20), sync.member_no_key(sg(20))))
        self.assertEqual(self.code(lambda: self.undo(apply=True)), "link_pair_open_write")
        self.assertEqual(self.reader_links()[gid(20)], sg(20))

    def test_a_link_of_any_kind_is_undone_by_the_one_command(self):  # row 60
        self.ledger.mark_undo_readers_ready()
        kinds = (("matched", "memberno_and_created_time_match"), ("matched", "phone_and_name_match"), ("matched", "shopify_phone_and_name_match"),
                 ("matched", "initial_link_member_no"), ("matched", "linked_existing_shopify_customer_by_email"), ("matched", sync.XT_CREATED_LINK_CODE),
                 ("matched", sync.OLDER_MEMBER_LINK_CODE), ("matched", sync.LINK_PAIR_CODE), ("created_in_ac2", "new_member_phone"),
                 ("created_in_shopify", "bf2_created"))
        for n, (origin, code) in enumerate(kinds, start=40):
            with self.subTest(code=code):
                with self.ledger.tx() as conn:
                    self.ledger.add_link(conn, gid(n), sg(n), origin, code)
                refs = (self.ledger.ref("c", gid(n)), self.ledger.ref("m", sync.member_no_key(sg(n))))
                dry = self.undo(*refs)
                self.assertEqual((dry["result"], dry["link_origin"], dry["link_code"]), ("would_undo", origin, code))
                self.assertIn(gid(n), self.reader_links())  # a dry run changes nothing
                self.assertEqual(self.undo(*refs, apply=True)["result"], "undone")
                self.assertNotIn(gid(n), self.reader_links())
                self.assertIsNotNone(self.ledger.link_for_gid(gid(n)))  # the sync still holds both sides
                self.assertEqual(self.code(lambda: self.undo(*refs, apply=True)), "link_pair_undo_link_unknown")

    def test_a_link_by_the_window_and_by_the_first_link_pass_undone_stays_undone(self):  # row 60
        self.ledger.mark_undo_readers_ready()
        self.shopify.add(replace(customer(41), created_at=self.now))
        self.shopify.customers[gid(41)] = replace(self.shopify.customers[gid(41)], registration_at=self.now)
        self.ac2.add(sync.Ac2Member(sg(41), "SOMEONE ELSE", None, created_at=self.now))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ledger.link_for_gid(gid(41))["code"], "memberno_and_created_time_match")
        refs = (self.ledger.ref("c", gid(41)), self.ledger.ref("m", sync.member_no_key(sg(41))))
        self.undo(*refs, apply=True)
        for _ in range(2):
            self.now += timedelta(days=1)
            self.run_sync("both")
            self.assertEqual((self.reader_links(), self.ac2.creates, self.shopify.created), ({}, [], []))
        self.assertEqual(self.link(*refs, apply=True)["result"], "linked")  # the undo itself was the mistake

    def test_an_undo_file_made_before_row_60_refuses_the_links_it_cannot_hold(self):
        old = sync.LINK_UNDOS_SCHEMA.replace("length(link_code) BETWEEN 1 AND 80", "link_code IN ('owner_link_after_skip', 'older_member_phone_and_name')")
        self.assertNotEqual(old, sync.LINK_UNDOS_SCHEMA)
        with mock.patch.object(sync, "LINK_UNDOS_SCHEMA", old):
            self.ledger.mark_undo_readers_ready()
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(25), sg(25), "matched", "memberno_and_created_time_match")
        self.assertEqual(self.code(lambda: self.undo(self.ledger.ref("c", gid(25)), self.ledger.ref("m", sync.member_no_key(sg(25))))),
                         "link_pair_undo_file_old")
        self.link(apply=True)
        self.assertEqual(self.undo(apply=True)["result"], "undone")

    def test_undo_records_are_never_changed_or_deleted(self):
        self.linked_and_undone()
        for statement in ("UPDATE lu.link_undos SET member_no = 'X'", "DELETE FROM lu.link_undos", "DELETE FROM lu.meta",
                          "UPDATE lu.meta SET reader_version = 9"):
            with self.subTest(statement=statement), self.assertRaises(sqlite3.DatabaseError):
                self.ledger.conn.execute(statement)

    def test_the_probe_and_coverage_ignore_an_undone_link(self):
        self.linked_and_undone()
        probe = _probe_module()
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM shopify_pending WHERE customer_gid = ?", (gid(20),))  # known only by its link
        conn = probe._open_read_only(self.temp, make_config())
        try:
            facts = probe.ledger_facts(conn, make_config(), [gid(20)], self.now, root=self.temp)
        finally:
            conn.close()
        self.assertEqual(facts.known, frozenset())
        coverage = sync.coverage_report(self.temp, make_config(), shopify=self.shopify, claims=None)
        self.assertNotIn("linked", coverage["shopify"]["classes"])

    def test_a_broken_or_foreign_undo_file_is_refused_by_every_reader(self):
        self.linked_and_undone()
        self.ledger.close()
        path = self.temp / sync.LINK_UNDOS_FILE
        good = path.read_bytes()
        path.write_bytes(b"not a database" * 50)
        self.assertEqual(self.code(self.reader_links), "link_undos_unreadable")
        self.assertEqual(self.code(lambda: sync.SyncLedger(self.temp, check_custody=False)), "link_undos_unreadable")
        path.write_bytes(good)
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA user_version=2")
        conn.close()
        self.assertEqual(self.code(self.reader_links), "link_undos_version_unknown")
        path.write_bytes(good)
        self.ledger = sync.SyncLedger(self.temp, clock=lambda: self.now, check_custody=False)


class OlderMemberTestCase(SyncTestCase):
    """#268 row 53: a world with the older-member link on, the member core's ledger readable and the
    undo mark set. Members are keyed 900 days before the sign-up unless a test says otherwise."""

    CLAIMS: tuple = ()
    VOIDED: tuple = ()
    UNDO_READY = True

    def setUp(self):
        super().setUp()
        self.core = Path(tempfile.mkdtemp(prefix="xb-member-core-"))
        self.addCleanup(shutil.rmtree, self.core, True)
        make_member_core_ledger(self.core, claims=self.CLAIMS, voided=self.VOIDED)
        for name, stand_in in (("verify_private_state", lambda root: None), ("validate_state_root", Path)):
            patcher = mock.patch.object(sync.dl, name, stand_in)  # the temp folder is not a private state root
            patcher.start()
            self.addCleanup(patcher.stop)
        if self.UNDO_READY:
            self.ledger.mark_undo_readers_ready()

    def settings(self, **overrides) -> dict:
        return {"older_member_link_enabled": True, "member_core_state_root": str(self.core), "max_shopify_customers_per_run": 100, **overrides}

    def engine(self, **overrides) -> sync.SyncEngine:
        return super().engine(**self.settings(**overrides))

    def member(self, member_no: str, name: str | None = "ALPHA TESTER", phone: str | None = None, *, at="old", log=False, **fields) -> None:
        values = {"member_type": "MEMBER", "is_active": "T", "no_shopify": False, "expiry_date": "2027-12-31", "dob": "1990-05-17", **fields}
        self.ac2.add(sync.Ac2Member(member_no, name, phone, created_at=T0 - timedelta(days=900) if at == "old" else at, **values), log=log)

    def sign_up(self, n: int, **fields) -> None:
        self.shopify.add(replace(customer(n, **{"birthday": "5", "email": em(n), **fields}), created_at=T0))

    def refs(self, n: int, member_no: str | None = None) -> dict[str, str]:
        return {"customer_ref": self.ledger.ref("c", gid(n)), "member_ref": self.ledger.ref("m", sync.member_no_key(member_no or sg(n)))}

    def doubts(self, result: dict) -> dict[str, str]:
        prefix = "older_member_doubt_"
        return {entry["ref"]: entry["code"][len(prefix):] for entry in result["refs"] if entry["code"].startswith(prefix)}

    def pending(self, n: int) -> tuple | None:
        row = self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid(n),)).fetchone()
        return None if row is None else tuple(row)

    def case_code(self, n: int) -> str | None:
        conn = self.ledger._missed_matches(create=False)
        rows = sync.missed_match_rows(conn) if conn is not None else []
        return next((row["code"] for row in rows if row["customer_gid"] == gid(n) and row["closed"] != "replaced"), None)

    def claims(self) -> sync.ClaimLinks:
        return sync.read_claim_links(self.core, make_config())

    def pair(self, n: int, *, apply=False, **settings) -> dict:
        return sync.link_pair(self.ledger, make_config(**self.settings(**settings)), shopify=self.shopify, ac2=self.ac2, claims=self.claims(),
                              **self.refs(n), apply=apply)

    def undo(self, n: int, *, apply=False) -> dict:
        return sync.undo_link_pair(self.ledger, claims=self.claims(), **self.refs(n), apply=apply)

    def code(self, call) -> str:
        with self.assertRaises(dl.DirectLocalError) as caught:
            call()
        return caught.exception.code

    def open_write(self, *, customer_gid=None, member_no="OTHER", state="UNCERTAIN", direction="ac2_to_shopify", write_id="w-open") -> None:
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, code, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)", (write_id, direction, customer_gid, member_no, sync.member_no_key(member_no), state,
                                                                    dl.ts(self.now), dl.ts(self.now)))


class OlderMemberRuleTests(OlderMemberTestCase):
    """#268 row 53 (owner INT-AUT268-027 and -028, 23 Dec 2026): a sign-up whose mobile is exactly that
    of one older AutoCount member links by itself when the names partly match and the email is the same,
    or AutoCount has no email and the birthday month is the same. The name alone never links. Any doubt
    is today's path: skipped, a case for the owner, never a link."""

    def test_an_older_member_with_the_same_mobile_and_name_links_with_no_alert_and_no_case(self):
        self.member(sg(1))
        self.sign_up(1)
        result = self.run_sync("shopify_to_ac2")
        row = self.ledger.link_for_gid(gid(1))
        self.assertEqual((row["member_no"], row["origin"], row["code"]), (sg(1), "matched", "older_member_phone_and_name"))
        self.assertEqual((result["alerts"], result["counts"]["older_member_phone_and_name"], self.pending(1)),
                         ([], 1, ("DONE", "older_member_phone_and_name")))
        self.assertEqual((self.case_code(1), self.ac2.creates, self.shopify.created, result["writes"]), (None, [], [], 0))
        self.assert_no_pii(result)

    def test_every_check_of_the_rule(self):
        """One row per check: (what, the AutoCount records, the sign-up, the doubt or None for a link)."""

        foreign = FOREIGN_DIGITS
        rows = (
            # names
            ("words in another order", [dict(name="TESTER ALPHA MARY")], {}, None),
            ("sign-up month unknown", [{}], dict(birthday=None), "no_email_no_month"),
            ("member month unknown", [dict(dob=None)], {}, "no_email_no_month"),
            ("no month on either side is not the same month", [dict(dob=None)], dict(birthday=None), "no_email_no_month"),
            ("a placeholder birth date is no month", [dict(dob="1753-01-01")], dict(birthday="1"), "no_email_no_month"),
            ("three equal words, no email, no month: one family can be like this", [dict(name="TESTER BRAVO ALPHA", dob=None)],
             dict(last="Bravo Tester", birthday=None), "no_email_no_month"),
            ("first name only, same month", [{}], dict(first="Alpha", last=None), None),
            ("first name only, member month unknown", [dict(dob=None)], dict(first="Alpha", last=None), "no_email_no_month"),
            ("first name only, sign-up month unknown", [{}], dict(first="Alpha", last=None, birthday=None), "no_email_no_month"),
            ("first name only, a placeholder birth date", [dict(dob="1753-01-01")], dict(first="Alpha", last=None, birthday="1"), "no_email_no_month"),
            ("the member has one word, same month", [dict(name="ALPHA")], {}, None),
            ("an initial is not a word of the name", [{}], dict(first="Alpha", last="T"), "name"),
            ("one letter only", [dict(name="A TESTER")], dict(first="A", last=None), "one_word"),
            ("initials only, both sides", [dict(name="A T")], dict(first="A", last="T"), "one_word"),
            ("sign-up name blank", [{}], dict(first=None, last=None), "name"),
            ("member name blank", [dict(name=None)], {}, "name"),
            ("another name", [dict(name="BRAVO OTHER")], {}, "name"),
            ("family: same surname, other given name", [dict(name="BRAVO TESTER")], {}, "name"),
            ("a name written without spaces, identical", [dict(name="\u738b\u5c0f\u660e")], dict(first="\u738b\u5c0f\u660e", last=None), None),
            # birthday month
            ("another birthday month", [dict(dob="1990-06-17")], {}, "birthday_month"),
            # the filler birthday 1 Jan 2000 (INT-AUT268-029) is no month here
            ("a filler birthday, sign-up in January", [dict(dob="2000-01-01")], dict(birthday="1"), "no_email_no_month"),
            ("a filler birthday, sign-up in May", [dict(dob="2000-01-01")], {}, "no_email_no_month"),
            ("a filler birthday with a time", [dict(dob="2000-01-01T00:00:00")], dict(birthday="1"), "no_email_no_month"),
            ("a filler birthday typed at the sign-up", [dict(dob="1990-01-17")], dict(birthday="2000-01-01"), "no_email_no_month"),
            ("a filler birthday, same email", [dict(email="same", dob="2000-01-01")], {}, None),
            ("another day in January 2000 is a birthday", [dict(dob="2000-01-02")], dict(birthday="1"), None),
            # email (INT-AUT268-027: same email; INT-AUT268-028: none in AutoCount and the same month)
            ("same email, any case", [dict(email="same")], {}, None),
            ("same email makes one word enough without a month", [dict(email="same", dob=None)], dict(first="Alpha", last=None), None),
            ("same email, no month on either side", [dict(email="same", dob=None)], dict(birthday=None), None),
            ("same email, another birthday month", [dict(email="same", dob="1990-06-17")], {}, None),
            ("same email, one word, another birthday month", [dict(email="same", dob="1990-06-17")], dict(first="Alpha", last=None), None),
            ("same email, another name", [dict(email="same", name="BRAVO OTHER")], {}, "name"),
            ("another email", [dict(email="other@example.com")], {}, "other_email"),
            ("AutoCount has an email, the sign-up has none", [dict(email="other@example.com")], dict(email=None), "other_email"),
            ("two addresses in AutoCount, one the same", [dict(email="two")], {}, "other_email"),
            ("AutoCount's email box holds no email", [dict(email="nil")], {}, None),
            ("no email on either side", [{}], dict(email=None), None),
            # numbers
            ("the 8-digit member number", [dict(no="local")], {}, None),
            ("a member number typed with a plus and a gap", [dict(no="plus gap")], dict(first="Alpha", last=None), None),
            ("a foreign number", [dict(no=foreign)], dict(phone=plus(foreign)), None),
            ("the member's own mobile is this number", [dict(phone="local")], {}, None),
            ("the member's own mobile is another number", [dict(phone=sg(99))], {}, "other_phone"),
            ("the member's own mobile is not one number", [dict(phone="see remarks")], {}, "other_phone"),
            ("a second record on the mobile", [{}, dict(no="family", name="BRAVO TESTER", phone="local")], {}, "second_member"),
            ("a second record with the number in its member number", [{}, dict(no="family", name="BRAVO TESTER")], {}, "second_member"),
            # the member's status
            ("no created time", [dict(at=None)], {}, None),
            ("an expired MEMBER", [dict(expiry_date="2025-01-01")], {}, None),
            ("a GUEST", [dict(member_type="GUEST", expiry_date=None)], {}, None),
            ("TREKKERS", [dict(member_type="TREKKERS")], {}, "type_or_inactive"),
            ("no type read", [dict(member_type=None)], {}, "type_or_inactive"),
            ("inactive", [dict(is_active="F")], {}, "type_or_inactive"),
        )
        for n, (_, records, fields, _) in enumerate(rows, start=1):
            for record in records:
                record = dict(record)
                number = {"local": local(n), "plus gap": f"+65 {local(n)[:4]} {local(n)[4:]}", "family": sg(n) + "BRAVO"}.get(record.pop("no", sg(n)), None)
                number = number or (foreign if "phone" in fields and fields["phone"] == plus(foreign) else sg(n))
                phone, email = record.pop("phone", None), record.pop("email", None)
                self.member(number, record.pop("name", "ALPHA TESTER"), local(n) if phone == "local" else phone,
                            email_address={"same": em(n).upper(), "two": em(n) + "; other@example.com"}.get(email, email), **record)
            self.sign_up(n, **fields)
        result = self.run_sync("shopify_to_ac2")
        doubts = self.doubts(result)
        for n, (what, _, _, doubt) in enumerate(rows, start=1):
            with self.subTest(what=what):
                self.assertEqual(doubts.get(self.ledger.ref("c", gid(n))), doubt)
                self.assertEqual(gid(n) in self.links(), doubt is None)
                self.assertEqual(self.pending(n)[0], "DONE" if doubt is None else "SKIPPED")
                self.assertEqual(self.case_code(n) is None, doubt is None)  # a doubt always reaches the owner
        self.assertEqual((self.ac2.creates, self.shopify.created), ([], []))
        self.assert_no_pii(result)
        self.assertNotIn("Alpha", json.dumps(result))
        self.assertNotIn("example.com", json.dumps(result))

    def test_both_number_forms_stay_a_conflict_for_the_owner(self):
        self.member(sg(2))
        self.member(local(2))
        self.sign_up(2)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((self.links(), result["alerts"], self.case_code(2)), ({}, ["memberno_conflict"], "memberno_conflict"))

    def test_a_member_linked_to_someone_else_is_an_alert_not_a_hidden_case(self):
        self.member(sg(3))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(50), sg(3), "matched", "initial_link_member_no")
        self.sign_up(3)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((result["alerts"], self.pending(3)), (["member_linked_to_other_customer"], ("SKIPPED", "member_linked_to_other_customer")))
        self.assertEqual((self.case_code(3), gid(3) in self.links()), (None, False))

    def test_a_member_inside_the_window_still_links_by_time_whatever_the_name(self):
        self.member(sg(4), "SOMEONE ELSE", at=T0 + timedelta(hours=2), email_address="other@example.com")
        self.sign_up(4)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.ledger.link_for_gid(gid(4))["code"], "memberno_and_created_time_match")

    def test_the_owners_email_says_the_names_partly_match_for_one_equal_word(self):
        self.member(sg(5), dob=None)
        self.sign_up(5, first="Alpha", last=None)
        self.run_sync("shopify_to_ac2")
        self.assertIs(sync.missed_matches_report(self.temp, make_config())["open"][0]["names_match"], True)


class OlderMemberStateTests(OlderMemberTestCase):
    """The states either side may already be in: the member core's claims, undone and voided links,
    the owner's NOT SAME, writes that may still land."""

    CLAIMS = ((gid(1), sg(1)), (gid(51), sg(2)), (gid(3), sg(53)))
    VOIDED = ((gid(4), sg(4)),)

    def test_every_state_that_is_a_doubt(self):
        for n in range(1, 10):
            self.member(sg(n))
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(5), sg(5), "matched", sync.LINK_PAIR_CODE)
        self.undo(5, apply=True)  # undone by hand; the same person then signs up as another customer
        self.shopify.add(replace(customer(65, birthday="5", phone=plus(sg(5))), created_at=T0))
        self.open_write(member_no=sg(6), write_id="w-6")
        self.open_write(customer_gid=gid(7), direction="shopify_to_ac2", write_id="w-7")
        self.ledger.record_missed_match(gid(8), sg(8), "memberno_exists_outside_window", signed_up=T0, member_created=None, names_match=True)
        self.ledger.dismiss_missed_match(self.ledger.ref("c", gid(8)), apply=True)
        for n in (1, 2, 3, 4, 6, 7, 8, 9):
            self.sign_up(n)
        with mock.patch.object(sync.SyncEngine, "_resolve_uncertain"):  # the open writes stay open in this run
            result = self.run_sync("shopify_to_ac2")
        doubts = self.doubts(result)
        for n, doubt in ((1, None), (2, "claim_linked"), (3, "claim_linked"), (4, "unlinked_by_staff"), (65, "undone"), (6, "open_write"),
                         (7, "open_write"), (8, "dismissed"), (9, None)):
            with self.subTest(n=n):
                self.assertEqual(doubts.get(self.ledger.ref("c", gid(n))), doubt)
                self.assertEqual(gid(n) in self.links(), doubt is None)
                self.assertEqual(self.pending(n)[0], "DONE" if doubt is None else "SKIPPED")
        self.assertEqual(self.ac2.creates, [])
        report = sync.missed_matches_report(self.temp, make_config())
        self.assertNotIn(self.ledger.ref("c", gid(8)), [case["case_ref"] for case in report["open"]])  # NOT SAME: never asked again
        self.assertIn(self.ledger.ref("c", gid(65)), [case["case_ref"] for case in report["open"]])

    def test_a_voided_import_link_is_a_doubt(self):
        self.ledger.mark_readers_ready()
        self.member(sg(9))
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO lv.link_voids(void_id, customer_gid, member_no, member_no_key, link_origin, link_code, link_source, "
                         "customer_read, created_at) VALUES ('v-1', ?, ?, ?, 'created_in_shopify', 'bf2_created', 'links', 'not_found', ?)",
                         (gid(59), sg(9), sync.member_no_key(sg(9)), dl.ts(T0)))
        self.sign_up(9)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((list(self.doubts(result).values()), self.links(), self.case_code(9)), (["voided"], {}, "memberno_exists_outside_window"))

    def test_a_member_core_ledger_that_cannot_be_read_is_a_doubt_never_a_stopped_run(self):
        (self.core / sync.MEMBER_CORE_LEDGER_FILE).write_bytes(b"not a database" * 50)
        self.member(sg(9))
        self.sign_up(9)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((result["status"], list(self.doubts(result).values())), ("completed_with_alerts", ["member_core_unreadable"]))
        self.assertEqual((self.links(), self.case_code(9)), ({}, "memberno_exists_outside_window"))


class OlderMemberUndoMarkTests(OlderMemberTestCase):
    """No automatic link while it could not be undone in every member tool."""

    UNDO_READY = False

    def test_without_the_undo_mark_nothing_links(self):
        self.member(sg(1))
        self.sign_up(1)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((list(self.doubts(result).values()), self.links(), self.case_code(1)), (["undo_not_ready"], {}, "memberno_exists_outside_window"))

    def test_an_undo_file_made_before_this_rule_is_a_doubt_not_a_crash(self):
        old = sync.LINK_UNDOS_SCHEMA.replace("length(link_code) BETWEEN 1 AND 80", "link_code = 'owner_link_after_skip'")
        self.assertNotEqual(old, sync.LINK_UNDOS_SCHEMA)
        with mock.patch.object(sync, "LINK_UNDOS_SCHEMA", old):
            self.ledger.mark_undo_readers_ready()
        self.member(sg(1))
        self.sign_up(1)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((list(self.doubts(result).values()), self.links()), (["undo_file_old"], {}))


class OlderMemberOtherRouteTests(OlderMemberTestCase):
    """The rule's other three places: a member keyed days after the sign-up (AutoCount side), a member
    whose number is not the phone but whose mobile is, and the sign-ups skipped before the switch."""

    def test_a_member_keyed_five_days_after_the_sign_up_links_by_the_same_rule(self):
        settings = {"ac2_create_enabled": False}
        self.now = T0 - timedelta(days=2)
        self.run_sync("ac2_to_shopify", **settings)
        late = T0 + timedelta(days=5)
        self.sign_up(1)
        self.sign_up(2)
        self.sign_up(3, tags=(), birthday=None)  # an online customer who never filled the form
        self.sign_up(4, tags=(), birthday=None, first="Alpha", last=None)
        self.now = late
        self.member(sg(1), at=late, log=True)
        self.member(sg(2), "BRAVO OTHER", at=late, log=True)
        self.member(sg(3), at=late, log=True, email_address=em(3))
        self.member(sg(4), at=late, log=True)
        result = self.run_sync("ac2_to_shopify", **settings)
        self.assertEqual(self.links(), {gid(1): sg(1), gid(3): sg(3)})
        self.assertEqual({self.ledger.link_for_gid(gid(n))["code"] for n in (1, 3)}, {"older_member_phone_and_name"})
        self.assertEqual((self.case_code(1), self.case_code(2), self.case_code(4)), (None, "memberno_exists_outside_window", "memberno_exists_outside_window"))
        self.assertEqual({row[0]: tuple(row)[1:] for row in self.ledger.conn.execute("SELECT member_no, state, code FROM ac2_pending")}[sg(1)],
                         ("DONE", "older_member_phone_and_name"))
        self.assertEqual((self.shopify.created, self.ac2.creates), ([], []))
        self.assert_no_pii(result)

    def test_a_member_whose_mobile_is_the_phone_links_and_no_second_member_is_made(self):
        self.member("M000101", phone=local(1))
        self.sign_up(1, first="Alpha", last=None)
        self.member("M000102", "BRAVO OTHER", phone=local(2))  # another person on a shared phone: today's rule
        self.sign_up(2, first="Alpha", last=None)
        self.member("M000103", phone=local(3), dob=None)  # one word and no month: today's rule
        self.sign_up(3, first="Alpha", last=None)
        self.member("M000104", phone=local(4))  # two records on the phone: today's rule
        self.member("M000105", "BRAVO OTHER", phone=local(4))
        self.sign_up(4, first="Alpha", last=None)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links()[gid(1)], "M000101")
        self.assertEqual(self.ledger.link_for_gid(gid(1))["code"], "older_member_phone_and_name")
        self.assertEqual(sorted(member_no for member_no, _ in self.ac2.creates), [sg(n) + "ALPHA" for n in (2, 3, 4)])

    def test_sign_ups_skipped_before_the_switch_are_looked_at_once(self):
        for n in range(1, 25):
            self.member(sg(n), "BRAVO OTHER" if n in (2, 24) else "ALPHA TESTER")
            self.sign_up(n)
        with mock.patch.object(self.ledger, "record_missed_match"):  # skipped by a copy that kept no cases
            self.run_sync("shopify_to_ac2", older_member_link_enabled=False)
        self.assertEqual(self.links(), {})
        self.ac2.members = [m for m in self.ac2.members if m.member_no != sg(3)]  # staff removed this one since
        self.member(local(4))  # and this one now has both number forms
        self.shopify.customers.pop(gid(5))  # deleted in Shopify since
        with self.ledger.tx() as conn:  # linked since by another route
            self.ledger.add_link(conn, gid(6), sg(6), "matched", sync.LINK_PAIR_CODE)
        self.now += timedelta(days=30)
        first = self.run_sync("shopify_to_ac2")
        self.assertEqual(first["counts"]["older_member_rechecked"], 20)  # bounded per run
        self.now += timedelta(minutes=15)
        second = self.run_sync("shopify_to_ac2")
        self.assertEqual(second["counts"]["older_member_rechecked"], 4)
        self.now += timedelta(minutes=15)
        third = self.run_sync("shopify_to_ac2")
        self.assertNotIn("older_member_rechecked", third["counts"])
        self.assertEqual(sorted(self.links()), sorted(gid(n) for n in range(1, 25) if n not in (2, 3, 4, 5, 24)))
        self.assertEqual([self.case_code(n) for n in (1, 2, 3, 4, 5, 24)],
                         [None, "memberno_exists_outside_window", None, "memberno_conflict", None, "memberno_exists_outside_window"])
        self.assertEqual(self.pending(2), ("SKIPPED", "memberno_exists_outside_window"))
        self.assertEqual((self.ac2.creates, self.shopify.created), ([], []))  # never a create, also for the removed member

    def test_the_look_back_alerts_once_when_the_member_went_to_another_customer(self):
        self.member(sg(1))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2", older_member_link_enabled=False)
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(50), sg(1), "matched", "initial_link_member_no")
        for alerts in (["member_linked_to_other_customer"], []):
            self.now += timedelta(minutes=15)
            self.assertEqual(self.run_sync("shopify_to_ac2")["alerts"], alerts)
        self.assertEqual((self.links(), self.ac2.creates), ({gid(50): sg(1)}, []))

    def test_the_look_back_is_not_used_up_while_the_member_core_cannot_be_read(self):  # row 69
        self.member(sg(1))
        self.sign_up(1)
        with mock.patch.object(self.ledger, "record_missed_match"):
            self.run_sync("shopify_to_ac2", older_member_link_enabled=False)
        path = self.core / sync.MEMBER_CORE_LEDGER_FILE
        good = path.read_bytes()
        path.write_bytes(b"not a database" * 50)
        self.now += timedelta(minutes=15)
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((result["counts"]["older_member_recheck_postponed"], self.links(), self.case_code(1)), (1, {}, None))
        path.write_bytes(good)
        self.now += timedelta(minutes=15)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(1): sg(1)})

    #: Row 70: an older member with the number in its mobile box and two equal words of the name.
    #: (what, the member's fields, the sign-up's fields, linked)
    BY_NAME = (("another email and month", dict(email_address="other@example.com", dob="1990-06-17"), {}, False),
               ("no email, another month", dict(dob="1990-06-17"), {}, False),
               ("no email, no month", dict(dob=None), {}, False),
               ("no email, the same month", {}, {}, True),
               ("the same email, another month", dict(email_address="same", dob="1990-06-17"), {}, True))

    def test_a_name_and_a_mobile_box_alone_never_link_an_older_member(self):
        for made in ("old", None):
            for what, fields, typed, linked in self.BY_NAME:
                with self.subTest(what=what, made=made):
                    self.tearDown()
                    self.setUp()
                    fields = dict(fields, **({"email_address": em(1)} if fields.get("email_address") == "same" else {}))
                    self.member("M000101", phone=local(1), at=made, **fields)
                    self.sign_up(1, **typed)
                    result = self.run_sync("shopify_to_ac2")
                    self.assertEqual(self.links(), {gid(1): "M000101"} if linked else {})
                    self.assertEqual(self.ac2.creates, [])  # never a second member
                    if linked:
                        self.assertEqual((self.ledger.link_for_gid(gid(1))["code"], self.case_code(1)), ("older_member_phone_and_name", None))
                        continue
                    code = "created_time_missing" if made is None else "memberno_exists_outside_window"
                    self.assertEqual((result["alerts"], self.case_code(1), self.pending(1)), ([code], code, ("SKIPPED", code)))
                    refs = self.refs(1, "M000101")
                    (case,) = sync.missed_matches_report(self.temp, make_config())["open"]
                    self.assertEqual((case["case_ref"], case["member_ref"], case["names_match"]), (*refs.values(), True))
                    # The LINK that the owner's email offers works, and so do its undo and the link after it.
                    pair = lambda: sync.link_pair(self.ledger, make_config(**self.settings()), shopify=self.shopify, ac2=self.ac2, claims=self.claims(),
                                                  **refs, apply=True)["result"]
                    self.assertEqual(pair(), "linked")
                    self.assertEqual(sync.undo_link_pair(self.ledger, claims=self.claims(), **refs, apply=True)["result"], "undone")
                    self.assertEqual(pair(), "linked")

    def test_the_name_still_links_inside_the_window_and_with_the_switch_off(self):
        for at, settings in ((T0 + timedelta(hours=2), {}), ("old", {"older_member_link_enabled": False})):
            with self.subTest(settings=settings):
                self.tearDown()
                self.setUp()
                self.member("M000101", phone=local(1), at=at, email_address="other@example.com", dob="1990-06-17")
                self.sign_up(1)
                self.run_sync("shopify_to_ac2", **settings)
                self.assertEqual((self.links(), self.ledger.link_for_gid(gid(1))["code"]), ({gid(1): "M000101"}, "phone_and_name_match"))

    def test_the_autocount_side_follows_the_same_rule(self):  # row 70
        rows = [(what, fields, linked, 5, {}) for what, fields, _, linked in self.BY_NAME]
        rows += [("keyed within the window", dict(email_address="other@example.com", dob="1990-06-17"), True, 0, {}),
                 ("switch off", dict(email_address="other@example.com", dob="1990-06-17"), True, 5, {"older_member_link_enabled": False})]
        for what, fields, linked, days, settings in rows:
            with self.subTest(what=what):
                self.tearDown()
                self.setUp()
                self.now = T0 - timedelta(days=2)
                self.run_sync("ac2_to_shopify", **settings)
                self.sign_up(1)
                self.now = T0 + timedelta(days=days, hours=1)
                fields = dict(fields, **({"email_address": em(1)} if fields.get("email_address") == "same" else {}))
                self.member("M000101", phone=local(1), at=self.now, log=True, **fields)
                result = self.run_sync("ac2_to_shopify", **settings)
                self.assertEqual((self.links(), self.shopify.created), ({gid(1): "M000101"} if linked else {}, []))
                self.assertEqual((result["alerts"], self.case_code(1)), ([], None) if linked else (["memberno_exists_outside_window"], "memberno_exists_outside_window"))
                if linked:
                    self.assertEqual(self.ledger.link_for_gid(gid(1))["code"],
                                     "older_member_phone_and_name" if days and not settings else "shopify_phone_and_name_match")

    def test_link_pair_takes_a_mobile_box_only_for_the_member_the_case_names(self):  # row 70
        self.member("M000101", phone=local(1), dob=None)
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.member("M000102", "ALPHA TESTER", phone=local(1))  # another record on the same mobile since
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.link_pair(self.ledger, make_config(**self.settings()), shopify=self.shopify, ac2=self.ac2, claims=self.claims(),
                           **self.refs(1, "M000102"), apply=False)
        self.assertEqual(caught.exception.code, "link_pair_not_skipped")

    def test_the_look_back_waits_for_the_undo_mark_and_the_switch(self):
        self.member(sg(1))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2", older_member_link_enabled=False)
        self.now += timedelta(days=1)
        self.assertNotIn("older_member_rechecked", self.run_sync("shopify_to_ac2", older_member_link_enabled=False)["counts"])
        with mock.patch.object(self.ledger, "undo_readers_ready", return_value=None):
            self.assertNotIn("older_member_rechecked", self.run_sync("shopify_to_ac2")["counts"])
        self.assertIsNone(self.ledger.watermark(sync.OLDER_MEMBER_RECHECK_MARK))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.links(), {gid(1): sg(1)})


class OlderMemberClosureTests(OlderMemberTestCase):
    """The plan's closure matrix: every state of a pair against the sync run and the three commands."""

    #: state: (after a sync run, link-pair, link-pair --undo, NOT SAME). ``ok``: allowed.
    MATRIX = {
        "free": ("linked", "link_pair_not_skipped", "ok", "missed_match_unknown"),
        "doubt": ("held", "ok", "link_pair_undo_link_unknown", "ok"),
        "switch_off": ("held", "ok", "link_pair_undo_link_unknown", "ok"),
        "linked_by_hand": ("linked", "link_pair_customer_linked", "ok", "missed_match_already_linked"),
        "linked_by_window": ("linked", "link_pair_not_skipped", "ok", "missed_match_unknown"),
        "undone": ("free_for_readers", "ok", "link_pair_undo_link_unknown", "missed_match_unknown"),
        "not_same": ("held", "link_pair_dismissed", "link_pair_undo_link_unknown", "missed_match_already_dismissed"),
        "open_create": ("held", "link_pair_open_write", "link_pair_undo_link_unknown", "ok"),
        "claimed_by_other": ("held", "link_pair_claim_linked", "link_pair_undo_link_unknown", "ok"),
    }
    CLAIMS = ((gid(52), sg(2)),)

    def prepare(self, state: str) -> tuple[int, dict]:
        n = 2 if state == "claimed_by_other" else 1
        self.member(sg(n), "BRAVO OTHER" if state in ("doubt", "linked_by_hand") else "ALPHA TESTER",
                    at=T0 if state == "linked_by_window" else "old")
        self.sign_up(n)
        if state == "linked_by_hand":
            self.run_sync("shopify_to_ac2")
            self.pair(n, apply=True)
        elif state == "undone":
            self.run_sync("shopify_to_ac2")
            self.undo(n, apply=True)
        elif state == "not_same":
            self.run_sync("shopify_to_ac2", older_member_link_enabled=False)
            self.ledger.dismiss_missed_match(self.ledger.ref("c", gid(n)), apply=True)
        elif state == "open_create":
            self.open_write(member_no=sg(n))
        return n, {"older_member_link_enabled": False} if state == "switch_off" else {}

    def outcome(self, call) -> str:
        try:
            call()
        except dl.DirectLocalError as refused:
            return refused.code
        return "ok"

    def test_the_closure_matrix(self):
        for state, (after_run, link, undo, not_same) in self.MATRIX.items():
            with self.subTest(state=state):
                self.tearDown()
                self.setUp()
                n, settings = self.prepare(state)
                self.now += timedelta(minutes=15)
                with mock.patch.object(sync.SyncEngine, "_resolve_uncertain"):
                    self.run_sync("both", **settings)
                in_ledger, for_readers = self.ledger.link_for_gid(gid(n)) is not None, self.ledger.reader_link_for(gid=gid(n)) is not None
                self.assertEqual({(True, True): "linked", (False, False): "held", (True, False): "free_for_readers"}[in_ledger, for_readers], after_run)
                self.assertEqual(self.outcome(lambda: self.pair(n)), link)
                self.assertEqual(self.outcome(lambda: self.undo(n)), undo)
                self.assertEqual(self.outcome(lambda: self.ledger.dismiss_missed_match(self.ledger.ref("c", gid(n)), apply=False)), not_same)
                self.assertEqual((self.ac2.creates, self.shopify.created), ([], []))

    def test_an_undone_rule_link_stays_undone_and_can_be_linked_again_by_hand(self):
        self.member(sg(1))
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.undo(1, apply=True)["result"], "undone")
        self.assertEqual(self.ledger.conn.execute("SELECT link_code FROM lu.link_undos").fetchone()[0], "older_member_phone_and_name")
        for _ in range(2):
            self.now += timedelta(minutes=15)
            self.run_sync("both")
            self.assertIsNone(self.ledger.reader_link_for(gid=gid(1)))
        self.assertEqual(self.pair(1, apply=True)["result"], "linked")
        self.assertEqual(self.ledger.reader_link_for(gid=gid(1))["code"], sync.LINK_PAIR_CODE)

    def test_the_link_pair_dry_run_says_why_the_sync_did_not_link(self):
        self.member(sg(1), "BRAVO OTHER")
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.pair(1)["older_member_doubt"], "name")
        self.ac2.members[0] = replace(self.ac2.members[0], name="ALPHA TESTER")  # staff corrected the name
        self.assertIsNone(self.pair(1)["older_member_doubt"])
        self.assertEqual(self.pair(1, older_member_link_enabled=False)["older_member_doubt"], "switch_off")


class OlderMemberConfigTests(unittest.TestCase):
    def test_off_by_default_and_check_config_prints_it_only_when_on(self):
        config = make_config()
        self.assertEqual((config.older_member_link_enabled, config.near_number_check_enabled), (False, False))
        self.assertFalse({"older_member_link_enabled", "near_number_check_enabled"} & set(config.summary()))
        on = make_config(older_member_link_enabled=True, member_core_state_root="C:\\XB\\xb268-member-core", near_number_check_enabled=True,
                         changelog_xml_column="Content").summary()
        self.assertEqual((on["older_member_link_enabled"], on["near_number_check_enabled"]), (True, True))

    def test_refusals(self):
        for settings, code in (({"older_member_link_enabled": True}, "sync_config_older_member_link_member_core_required"),
                               ({"older_member_link_enabled": "yes"}, "sync_config_older_member_link_enabled_invalid"),
                               ({"near_number_check_enabled": 1}, "sync_config_near_number_check_enabled_invalid"),
                               ({"near_number_check_enabled": True}, "sync_config_near_number_check_changelog_required")):
            with self.subTest(settings=settings), self.assertRaises(dl.DirectLocalError) as caught:
                make_config(**settings)
            self.assertEqual(caught.exception.code, code)


class NearNumberTests(SyncTestCase):
    """#268 row 23 (owner INT-AUT268-037, 23 Dec 2026): a till member whose number is one slip away from
    the sign-up's (one digit wrong, or two neighbouring digits swapped), keyed within a day, names partly
    matching, is a case for the owner. It never links, and no second member is made while it is open."""

    TYPED = sg(21)  # the sign-up is sg(12): the last two digits swapped at the till

    def setUp(self):
        super().setUp()
        self.now = T0 - timedelta(hours=1)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.shopify.add(replace(customer(12, first="Alpha", last=None), created_at=T0))
        self.now = T0 + timedelta(hours=2)

    def engine(self, **overrides) -> sync.SyncEngine:
        return super().engine(**{"near_number_check_enabled": True, "shopify_create_enabled": False, **overrides})

    def till(self, member_no: str, name: str = "ALPHA TESTER", at: datetime = T0 + timedelta(minutes=86), **fields) -> None:
        self.ac2.add(sync.Ac2Member(member_no, name, None, created_at=at, **{"member_type": "MEMBER", "is_active": "T", "no_shopify": False, **fields}), log=True)

    def run_twice(self, **overrides) -> dict:
        self.run_sync("both", **overrides)  # the till member is read after the sign-ups of this run
        self.now += timedelta(minutes=15)
        return self.run_sync("both", **overrides)

    def after_the_cutoff(self, **overrides) -> dict:
        self.now = T0 + timedelta(days=1)
        return self.run_sync("both", **overrides)

    def pending(self) -> tuple:
        return tuple(self.ledger.conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid(12),)).fetchone())

    def report(self) -> dict:
        return sync.missed_matches_report(self.temp, make_config())

    def near_ref(self, member_no: str = TYPED) -> str:
        return self.ledger.ref("c", f"near:{gid(12)}:{sync.member_no_key(member_no)}")

    def test_two_members_one_slip_away_are_both_shown_and_each_is_answered(self):  # row 67
        other = sg(12)[:-1] + "3"
        self.till(self.TYPED)
        self.till(other, at=T0 + timedelta(minutes=30))
        for _ in range(3):
            result = self.run_twice()
            self.assertEqual((result["alerts"], self.pending()[1]), ([], "near_number_waiting"))
            self.assertEqual({case["case_ref"] for case in self.report()["open"]}, {self.near_ref(), self.near_ref(other)})
        self.assertEqual({case["member_no_masked"][-3:] for case in self.report()["open"]}, {self.TYPED[-3:], other[-3:]})
        self.ledger.dismiss_missed_match(self.near_ref(other), apply=True)
        self.after_the_cutoff()  # the other member may still be this person
        self.assertEqual((self.ac2.creates, self.report()["open_count"], self.pending()[1]), ([], 1, "near_number_waiting"))
        self.ledger.dismiss_missed_match(self.near_ref(), apply=True)
        self.run_sync("both")
        self.assertEqual([member_no for member_no, _ in self.ac2.creates], [sg(12)])

    def test_a_first_run_after_the_cutoff_knows_the_till_member(self):  # row 68
        for direction in ("both", "shopify_to_ac2"):
            with self.subTest(direction=direction):
                self.tearDown()
                self.setUp()
                self.till(self.TYPED)
                self.now = T0 + timedelta(days=1)  # no run since the member was keyed
                result = self.run_sync(direction)
                self.assertEqual((self.ac2.creates, self.pending()[1], self.report()["open_count"]), ([], "near_number_waiting", 1))
                self.assertEqual(result["alerts"], [])

    def test_the_changes_are_read_once_a_run_and_in_todays_order_without_the_setting(self):  # row 68
        for on, order in ((True, ["changes", "customers"]), (False, ["customers", "changes"])):
            with self.subTest(on=on):
                calls = []
                engine = self.engine(near_number_check_enabled=on)
                with mock.patch.object(self.ac2, "changelog_inserts", side_effect=lambda *a: calls.append("changes") or ([], 0)), \
                        mock.patch.object(self.shopify, "registrations", side_effect=lambda *a: calls.append("customers") or ([], True)):
                    engine.run(direction="both")
                self.assertEqual(calls, order)

    def test_one_slip_only(self):
        for a, b, near in (("70012", "70021", True), ("70012", "70013", True), ("70012", "90012", True), ("70012", "70012", False),
                           ("70012", "70023", False), ("70012", "71002", False), ("70012", "7012", False), ("71200", "72100", True),
                           ("71020", "72010", False)):
            with self.subTest(a=a, b=b):
                self.assertIs(sync.one_slip_apart(a, b), near)
                self.assertIs(sync.one_slip_apart(b, a), near)

    def test_the_first_real_case_with_made_up_numbers(self):
        self.till(self.TYPED)
        result = self.run_twice()
        self.assertEqual((result["alerts"], result["counts"]["near_number_waiting"], self.pending()), ([], 1, ("PENDING", "near_number_waiting")))
        (case,) = self.report()["open"]
        self.assertEqual(case, {
            "case_ref": self.near_ref(), "member_ref": self.ledger.ref("m", sync.member_no_key(self.TYPED)),
            "customer_masked": "***012", "member_no_masked": "*******" + self.TYPED[-3:], "code": "memberno_one_slip_away",
            "signed_up_day": "2026-10-21", "member_created_day": "2026-10-21", "names_match": True, "found_day": "2026-10-21"})
        for day in (1, 2, 9):  # held for as long as the case is open: no GUEST, no link
            self.now = T0 + timedelta(days=day)
            result = self.run_sync("both")
            self.assertEqual((self.links(), self.ac2.creates, self.report()["open_count"], self.pending()[1]), ({}, [], 1, "near_number_waiting"))
        self.assert_no_pii(result)
        self.assertEqual(sync.missed_matches_report(self.temp, make_config())["open_count"], 1)
        # Staff correct the number at the till: the normal match links it and the case closes.
        self.ac2.members[0] = replace(self.ac2.members[0], member_no=sg(12))
        self.run_sync("both")
        self.assertEqual((self.links(), self.ac2.creates), ({gid(12): sg(12)}, []))
        self.assertEqual((self.report()["open_count"], self.report()["closed_by_link"]), (0, 1))

    def test_not_same_lets_the_guest_be_made_as_today(self):
        self.till(self.TYPED)
        self.run_twice()
        self.ledger.dismiss_missed_match(self.near_ref(), apply=True)
        self.after_the_cutoff()
        self.assertEqual([member_no for member_no, _ in self.ac2.creates], [sg(12)])
        self.assertEqual(self.links(), {gid(12): sg(12)})

    def test_a_till_member_removed_since_no_longer_holds_the_sign_up(self):
        self.till(self.TYPED)
        self.run_twice()
        self.ac2.members.clear()
        self.after_the_cutoff()
        self.assertEqual([member_no for member_no, _ in self.ac2.creates], [sg(12)])

    def test_a_near_pair_is_never_linked_by_hand_either(self):
        self.till(self.TYPED)
        self.run_twice()
        with self.assertRaises(dl.DirectLocalError) as caught:
            sync.link_pair(self.ledger, make_config(), shopify=self.shopify, ac2=self.ac2, claims=sync.ClaimLinks({}, {}), apply=False,
                           customer_ref=self.ledger.ref("c", gid(12)), member_ref=self.ledger.ref("m", sync.member_no_key(self.TYPED)))
        self.assertEqual(caught.exception.code, "link_pair_phone_not_member_no")

    def test_what_is_not_a_near_pair_goes_on_as_today(self):
        rows = {
            "two digits wrong": dict(member_no=sg(34)), "another name": dict(member_no=self.TYPED, name="BRAVO OTHER"),
            "keyed over a day after": dict(member_no=self.TYPED, at=T0 + timedelta(days=1, minutes=1)),
            "keyed over a day before": dict(member_no=self.TYPED, at=T0 - timedelta(days=1, minutes=1)),
            "inactive": dict(member_no=self.TYPED, is_active="F"), "no created time": dict(member_no=self.TYPED, at=None),
        }
        for what, member in rows.items():
            with self.subTest(what=what):
                self.tearDown()
                self.setUp()
                self.till(**member)
                self.assertEqual(self.run_twice()["counts"].get("near_number_waiting"), None)
                self.after_the_cutoff()
                self.assertEqual([member_no for member_no, _ in self.ac2.creates], [sg(12)])

    def test_a_till_member_already_linked_is_someone_else(self):
        self.till(self.TYPED)
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid(60), self.TYPED, "matched", "test_link")
        self.run_twice()
        self.after_the_cutoff()
        self.assertEqual([member_no for member_no, _ in self.ac2.creates], [sg(12)])

    def test_the_eight_digit_form_a_plus_and_the_first_digit_count_too(self):
        for typed in (local(21), "+65 " + local(21)[:4] + " " + local(21)[4:], "655" + sg(12)[3:]):
            with self.subTest(length=len(typed)):
                self.tearDown()
                self.setUp()
                self.till(typed)
                self.run_twice()
                self.assertEqual(self.pending()[1], "near_number_waiting")

    def test_off_is_today_and_the_exact_number_always_wins(self):
        self.till(self.TYPED)
        self.run_twice(near_number_check_enabled=False)
        self.assertEqual((self.pending()[1], self.report()["open_count"]), ("waiting_for_staff", 0))
        self.till(sg(12))
        self.now += timedelta(minutes=15)
        self.run_sync("both")
        self.assertEqual(self.links(), {gid(12): sg(12)})

    def test_an_earlier_case_about_another_member_never_hides_the_near_one(self):
        self.ledger.record_missed_match(gid(12), sg(77), "memberno_conflict", signed_up=T0, member_created=None, names_match=False)
        self.till(self.TYPED)
        result = self.run_twice()
        self.assertEqual((result["alerts"], self.pending()[1]), ([], "near_number_waiting"))
        self.assertEqual({case["case_ref"] for case in self.report()["open"]}, {self.ledger.ref("c", gid(12)), self.near_ref()})
        # The right number must not vanish behind that earlier case either, while the near line stays open.
        with self.assertRaises(dl.DirectLocalError) as caught:
            self.ledger.record_missed_match(gid(12), sg(12), "created_time_missing", signed_up=T0, member_created=None, names_match=True)
        self.assertEqual((caught.exception.code, self.report()["open_count"]), ("missed_match_code_not_kept", 2))

    def test_a_case_file_made_before_near_numbers_takes_them(self):
        old = sync.MISSED_MATCHES_SCHEMA.replace(sync.NEAR_NUMBERS_SCHEMA.lstrip(), "")
        self.assertNotEqual(old, sync.MISSED_MATCHES_SCHEMA)
        with mock.patch.object(sync, "MISSED_MATCHES_SCHEMA", old):
            self.ledger._missed_matches(create=True)
        self.assertEqual(self.report()["open_count"], 0)
        self.till(self.TYPED)
        self.assertEqual((self.run_twice()["alerts"], self.report()["open"][0]["case_ref"]), ([], self.near_ref()))

    def test_a_case_that_cannot_be_kept_still_holds_the_create_and_alerts(self):
        self.till(self.TYPED)
        self.ledger._missed_matches(create=True).execute("DROP TABLE near_closures")
        self.ledger._missed_matches(create=True).execute("CREATE TABLE near_closures(x)")
        result = self.run_twice()
        self.assertEqual((result["alerts"], self.pending()[1]), (["missed_match_unrecorded"], "near_number_waiting"))
        self.after_the_cutoff()
        self.assertEqual((self.ac2.creates, self.links()), ([], {}))


class NearCaseReplacedTests(OlderMemberTestCase):
    """#268 row 23: once the sync finds the sign-up's own number, an open wrong-number case gives way to
    the same-number case, so the owner is told LINK or NOT SAME about the right member."""

    def setUp(self):
        super().setUp()
        self.now = T0 - timedelta(hours=1)
        self.run_sync("ac2_to_shopify")  # ChangeLog watermark
        self.sign_up(12, birthday=None)  # no month: a doubt when the older-member rule is on
        self.now = T0 + timedelta(hours=2)

    def settings(self, **overrides) -> dict:
        return super().settings(**{"near_number_check_enabled": True, "shopify_create_enabled": False, **overrides})

    def open_near_case(self, **settings) -> None:
        self.member(sg(21), at=T0 + timedelta(minutes=86), log=True)
        for _ in range(2):  # the till member is read after the sign-ups of the first run
            self.run_sync("both", **settings)
            self.now += timedelta(minutes=15)
        self.assertEqual(self.case_code(12), "memberno_one_slip_away")
        self.near_ref = self.open_cases()[0]["case_ref"]  # the code in the first email

    def open_cases(self) -> list[dict]:
        return sync.missed_matches_report(self.temp, make_config())["open"]

    def test_the_right_number_outside_the_window_replaces_the_near_case(self):
        for route in ("shopify_to_ac2", "ac2_to_shopify"):
            for minutes, what in ((1440, "keyed again three days later"), (60, "corrected on the same record")):
                for older in (False, True):
                    with self.subTest(route=route, what=what, older=older):
                        self.tearDown()
                        self.setUp()
                        settings = {"older_member_link_enabled": older, "memberno_link_window_minutes": minutes}
                        self.open_near_case(**settings)
                        if minutes == 60:
                            self.ac2.members[0] = replace(self.ac2.members[0], member_no=sg(12))
                            if route == "ac2_to_shopify":
                                self.ledger.conn.execute("UPDATE ac2_pending SET member_no = ?, member_no_key = ?, state = 'PENDING'",
                                                         (sg(12), sync.member_no_key(sg(12))))
                        else:
                            self.ac2.members.clear()
                            self.now = T0 + timedelta(days=3)
                            self.member(sg(12), at=self.now, log=True)
                        self.run_sync(route, **settings)
                        self.assertEqual(self.case_code(12), "memberno_exists_outside_window")
                        (case,) = self.open_cases()
                        self.assertEqual((case["case_ref"], case["member_ref"], case["member_no_masked"][-3:]),
                                         (*self.refs(12).values(), sg(12)[-3:]))
                        self.assertEqual((self.links(), self.ac2.creates), ({}, []))
                        # Row 71: a late NOT SAME to the first email never closes the right number's case.
                        self.assertNotEqual(self.near_ref, case["case_ref"])
                        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(self.near_ref, apply=True)), "missed_match_replaced")
                        self.assertEqual(self.open_cases(), [case])
                        found = case["found_day"]
                        self.now += timedelta(days=1)
                        self.run_sync("both", **settings)
                        self.assertEqual([c["found_day"] for c in self.open_cases()], [found])  # replaced once, then it stays
                        self.assertEqual(self.pair(12, apply=True, near_number_check_enabled=False, **settings)["result"], "linked")  # the LINK the email now offers

    def test_both_number_forms_replace_the_near_case_too(self):
        self.open_near_case()
        self.member(sg(12))
        self.member(local(12))
        self.run_sync("shopify_to_ac2")
        self.assertEqual(self.case_code(12), "memberno_conflict")

    def test_after_a_near_case_answered_not_same_the_right_number_is_a_case_of_its_own(self):
        self.open_near_case()
        self.ledger.dismiss_missed_match(self.near_ref, apply=True)
        self.shopify.customers[gid(12)] = replace(self.shopify.customers[gid(12)], birthday_value="5")
        self.member(sg(12))  # every check of the older-member rule passes, but the owner said NOT SAME before
        result = self.run_sync("shopify_to_ac2")
        self.assertEqual((result["alerts"], list(self.doubts(result).values())), (["memberno_exists_outside_window"], ["dismissed"]))
        (case,) = self.open_cases()
        self.assertEqual((case["case_ref"], case["code"], self.links()), (self.refs(12)["customer_ref"], "memberno_exists_outside_window", {}))
        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(self.near_ref, apply=True)), "missed_match_already_dismissed")
        self.assertEqual(self.pair(12, apply=True, near_number_check_enabled=False)["result"], "linked")

    def test_a_near_case_that_is_closed_is_never_kept_again_in_silence(self):
        self.open_near_case()
        self.ledger.dismiss_missed_match(self.near_ref, apply=True)
        with self.assertRaises(dl.DirectLocalError) as caught:  # the run makes this the alert missed_match_unrecorded
            self.ledger.record_missed_match(gid(12), sg(21), "memberno_one_slip_away", signed_up=T0, member_created=T0, names_match=True)
        self.assertEqual((caught.exception.code, self.open_cases()), ("missed_match_code_not_kept", []))

    def test_an_undone_link_does_not_bring_the_near_case_back(self):  # row 73
        self.open_near_case()
        self.shopify.customers[gid(12)] = replace(self.shopify.customers[gid(12)], birthday_value="5")
        self.ac2.members.clear()
        self.member(sg(12))
        self.run_sync("shopify_to_ac2")
        self.assertEqual((self.ledger.link_for_gid(gid(12))["code"], self.open_cases()), ("older_member_phone_and_name", []))
        self.undo(12, apply=True)
        self.assertEqual(self.open_cases(), [])  # its email said that correcting the number links them, and it would not
        self.assertEqual(self.code(lambda: self.ledger.dismiss_missed_match(self.near_ref, apply=True)), "missed_match_already_linked")
        self.now += timedelta(minutes=15)
        self.run_sync("both")
        self.assertEqual((self.open_cases(), self.ac2.creates), ([], []))

    def test_no_other_case_can_be_changed_or_deleted(self):
        self.open_near_case()
        self.ledger.record_missed_match(gid(30), sg(30), "created_time_missing", signed_up=T0, member_created=None, names_match=True)
        self.assertFalse(self.ledger.record_missed_match(gid(30), sg(31), "memberno_conflict", signed_up=T0, member_created=None, names_match=True))
        self.assertEqual(self.case_code(30), "created_time_missing")  # a same-number case stays the first one found
        self.ledger.record_missed_match(gid(12), sg(12), "created_time_missing", signed_up=T0, member_created=None, names_match=True)  # replaces the near line
        conn = self.ledger._missed_matches(create=False)
        for statement, n in (("UPDATE cases SET code = 'memberno_conflict' WHERE customer_gid = ?", 30),
                             ("UPDATE cases SET code = 'memberno_one_slip_away' WHERE customer_gid = ?", 30),
                             ("DELETE FROM cases WHERE customer_gid = ?", 30),
                             ("UPDATE near_numbers SET member_no = 'X' WHERE customer_gid = ?", 12),
                             ("DELETE FROM near_numbers WHERE customer_gid = ?", 12),
                             ("UPDATE near_closures SET reason = 'not_same' WHERE customer_gid = ?", 12),
                             ("DELETE FROM near_closures WHERE customer_gid = ?", 12)):
            with self.subTest(statement=statement), self.assertRaises(sync.sqlite3.IntegrityError):
                conn.execute(statement, (gid(n),))


class UndoAnyLinkTests(OlderMemberTestCase):
    """PR 623 review round 1: the two codes ``link-pair --undo`` asks for can be looked up for a link of
    any kind, and an undone link that a create made can be linked again."""

    def by_time(self):
        self.sign_up(1)
        self.member(sg(1), at=T0)
        self.run_sync("shopify_to_ac2")

    def by_name(self):
        self.sign_up(1)
        self.member("M000001", phone=local(1), at=T0)
        self.run_sync("shopify_to_ac2")

    def by_the_older_member_rule(self):
        self.sign_up(1)
        self.member(sg(1))
        self.run_sync("shopify_to_ac2")

    def by_the_first_link_pass(self):
        self.shopify.add(replace(customer(1), created_at=CUTOVER - timedelta(days=30)))
        self.member(sg(1))
        self.engine(initial_link_enabled=True).initial_link(apply=True)

    def created_in_ac2(self):
        self.sign_up(1)
        self.run_sync("shopify_to_ac2")
        self.now = T0 + timedelta(days=1, hours=8)
        self.run_sync("shopify_to_ac2")

    def created_in_shopify(self):
        self.now = T0 - timedelta(days=2)
        self.run_sync("ac2_to_shopify")
        self.now = T0
        self.member(sg(1), phone=local(1), at=T0, log=True, email_address=em(1))
        self.run_sync("ac2_to_shopify", shopify_create_enabled=True)

    KINDS = {"by_time": "memberno_and_created_time_match", "by_name": "phone_and_name_match",
             "by_the_older_member_rule": "older_member_phone_and_name", "by_the_first_link_pass": "initial_link_member_no",
             "created_in_ac2": None, "created_in_shopify": None}

    def fresh(self, kind: str) -> sqlite3.Row:
        self.tearDown()
        self.doCleanups()
        self.setUp()
        self.now = T0
        getattr(self, kind)()
        (row,) = self.ledger.reader_links_with_source()
        return row

    def undo_ref(self, item: dict, *, apply: bool) -> dict:
        return sync.undo_link_pair(self.ledger, claims=self.claims(), customer_ref=item["customer_ref"], member_ref=item["member_ref"], apply=apply)

    def test_the_list_gives_the_codes_that_undo_each_kind_of_link(self):
        for kind, code in self.KINDS.items():
            with self.subTest(kind=kind):
                row = self.fresh(kind)
                before = (self.temp / sync.LEDGER_FILE).read_bytes()
                out = sync.list_links(self.temp, make_config())
                (item,) = out["links"]
                self.assertEqual((item["link_origin"], item["link_code"]), (row["origin"], code or row["code"]))
                self.assertEqual((out["status"], out["count"], item["member_no_masked"][-3:], item["linked_day"]),
                                 ("ok", 1, row["member_no"][-3:], sync._sgt_day(row["created_at"])))
                self.assertEqual(set(item), {"customer_ref", "member_ref", "customer_masked", "member_no_masked", "link_origin", "link_code", "linked_day"})
                self.assert_no_pii(out)
                self.assertEqual((self.temp / sync.LEDGER_FILE).read_bytes(), before)
                self.assertEqual(self.undo_ref(item, apply=True)["result"], "undone")
                self.assertEqual(sync.list_links(self.temp, make_config())["links"], [])

    def test_the_list_is_newest_first_capped_with_the_full_count_and_searched_by_the_last_three(self):
        with self.ledger.tx() as conn:
            for n in range(1, 6):
                self.now = T0 + timedelta(days=n)
                self.ledger.add_link(conn, gid(n), "TILL-A" + "%03d" % (100 + n), "matched", "phone_and_name_match")
        with mock.patch.object(sync, "LINKS_MAX_LISTED", 2):
            out = sync.list_links(self.temp, make_config())
            self.assertEqual((out["count"], [item["member_no_masked"][-3:] for item in out["links"]]), (5, ["105", "104"]))
            found = sync.list_links(self.temp, make_config(), last3="101")
            self.assertEqual((found["count"], [item["customer_ref"] for item in found["links"]]), (1, [self.ledger.ref("c", gid(1))]))
        by_customer = sync.list_links(self.temp, make_config(), last3=gid(3)[-3:])  # the end of the number in Shopify's address bar
        self.assertEqual([item["customer_ref"] for item in by_customer["links"]], [self.ledger.ref("c", gid(3))])
        self.assertEqual(sync.list_links(self.temp, make_config(), last3="999"), {"status": "ok", "count": 0, "links": []})
        for bad in ("", "12", sg(1), "1 2", "%01"):
            self.assertEqual(self.code(lambda bad=bad: sync.list_links(self.temp, make_config(), last3=bad)), "links_last3_invalid")

    def test_an_undone_link_of_each_kind_can_be_linked_again(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                row = self.fresh(kind)
                refs = {"customer_ref": self.ledger.ref("c", row["customer_gid"]), "member_ref": self.ledger.ref("m", row["member_no_key"])}
                again = lambda: sync.link_pair(self.ledger, make_config(**self.settings()), shopify=self.shopify, ac2=self.ac2,  # noqa: E731
                                               claims=self.claims(), **refs, apply=True)
                with self.assertRaises(dl.DirectLocalError):
                    again()  # still linked: never undone
                self.assertEqual(self.undo_ref(refs, apply=True)["result"], "undone")
                self.assertEqual(again()["result"], "linked")
                self.now += timedelta(days=2)
                creates = (len(self.ac2.creates), len(self.shopify.created))
                self.run_sync("both")
                self.assertEqual([(link["customer_gid"], link["member_no"]) for link in self.ledger.reader_links_with_source()],
                                 [(row["customer_gid"], row["member_no"])])
                self.assertEqual((len(self.ac2.creates), len(self.shopify.created)), creates)

    def test_a_finished_create_still_holds_its_member_against_everyone_else(self):
        row = self.fresh("created_in_ac2")
        claims = sync.ClaimLinks({}, {})
        self.undo(1, apply=True)
        self.assertIsNone(sync.link_blocker(self.ledger, claims, gid(1), row["member_no"]))
        self.assertEqual(sync.link_blocker(self.ledger, claims, gid(2), row["member_no"]), "open_write")
        # A finished create with no link and no undo on record holds the member, also for its own customer.
        self.open_write(customer_gid=gid(4), member_no=sg(4), state="DONE", write_id="w-no-undo")
        self.assertEqual(sync.link_blocker(self.ledger, claims, gid(4), sg(4)), "open_write")
        # An undone link does not free a create that was made for somebody else.
        self.open_write(customer_gid=gid(3), member_no=row["member_no"], state="DONE", write_id="w-other")
        self.assertEqual(sync.link_blocker(self.ledger, claims, gid(1), row["member_no"]), "open_write")

    def test_an_unanswered_write_still_blocks_after_an_undo(self):
        row = self.fresh("created_in_ac2")
        self.undo(1, apply=True)
        self.open_write(customer_gid=gid(1), member_no=row["member_no"], state="UNCERTAIN")
        self.assertEqual(self.code(lambda: self.pair(1, apply=True)), "link_pair_open_write")


class LinkPairCliTests(GoLiveTestCase):
    """The two new ledger commands and ``missed-matches`` through ``main``: refusals before any
    login or lock, and the read-only list needs no lock."""

    def setUp(self):
        super().setUp()
        self.root = self.private_root()
        self.config = config_value(**{**LIVE_KEYS, "state_root": str(self.root)})
        ledger = sync.SyncLedger(self.root, clock=lambda: self.now)
        ledger.init_meta(autocount_book=PROD_BOOK, store_gid=STORE, shop_domain=DOMAIN)
        ledger.record_missed_match(gid(30), sg(30), "memberno_exists_outside_window", signed_up=T0, member_created=T0 + timedelta(days=2),
                                   names_match=False)
        self.ref = ledger.ref("c", gid(30))
        self.mref = ledger.ref("m", sync.member_no_key(sg(30)))
        ledger.close()

    def test_missed_matches_is_read_only_and_masked(self):
        with mock.patch.object(sync, "SyncLedger", side_effect=AssertionError("lock")), \
                mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")):
            code, out = self.cli("missed-matches", config=self.config)
        self.assertEqual((code, out["open_count"], out["open"][0]["case_ref"], out["open"][0]["member_no_masked"]),
                         (0, 1, self.ref, "*******" + sg(30)[-3:]))
        self.assertNotIn(sg(30), json.dumps(out))

    def test_links_is_read_only_and_masked(self):
        ledger = sync.SyncLedger(self.root, clock=lambda: self.now)
        with ledger.tx() as conn:
            ledger.add_link(conn, gid(31), sg(31), "matched", "memberno_and_created_time_match")
        ledger.close()
        with mock.patch.object(sync, "SyncLedger", side_effect=AssertionError("lock")), \
                mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")):
            code, out = self.cli("links", "--last3", sg(31)[-3:], config=self.config)
            self.assertEqual((code, out["count"], out["links"][0]["member_no_masked"]), (0, 1, "*******" + sg(31)[-3:]))
            self.assertNotIn(sg(31), json.dumps(out))
            self.assertNotIn(gid(31), json.dumps(out))
            self.assertEqual(self.cli("links", "--last3", sg(31), config=self.config), (2, {"status": "refused", "code": "links_last3_invalid"}))

    def test_status_counts_the_links_in_use_and_shows_the_undone_ones(self):
        # #268 row 127: an undone link stays in the ledger as a row; status counts links as digest does.
        ledger = sync.SyncLedger(self.root, clock=lambda: self.now)
        with ledger.tx() as conn:
            for n in (31, 32):
                ledger.add_link(conn, gid(n), sg(n), "matched", "memberno_and_created_time_match")
        refs = {"customer_ref": ledger.ref("c", gid(31)), "member_ref": ledger.ref("m", sg(31))}
        ledger.close()

        def counted() -> tuple:
            status = self.cli("status", config=self.config)[1]
            digest = self.cli("digest", config=self.config)[1]
            self.assertEqual((status["counts"]["links"], status.get("link_undos")), (digest["open"]["links"], digest.get("link_undos")))
            return status["counts"]["links"], status.get("link_undos")

        self.assertEqual(counted(), (2, None))
        ledger = sync.SyncLedger(self.root, clock=lambda: self.now)
        ledger.mark_undo_readers_ready()
        self.assertEqual(sync.undo_link_pair(ledger, claims=sync.ClaimLinks({}, {}), **refs, apply=True)["result"], "undone")
        ledger.close()
        self.assertEqual(counted(), (1, {"undos": 1, "pair_relinks": 0}))

    def test_dismiss_through_main(self):
        with mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")):
            self.assertEqual(self.cli("dismiss-missed-match", "--customer-ref", self.ref, config=self.config)[1]["mode"], "dry_run")
            self.assertEqual(self.cli("dismiss-missed-match", "--customer-ref", self.ref, "--apply", config=self.config)[1]["dismissed"], True)
            self.assertEqual(self.cli("dismiss-missed-match", "--customer-ref", self.ref, "--apply", config=self.config),
                             (2, {"status": "refused", "code": "missed_match_already_dismissed"}))

    def test_link_pair_refuses_before_any_login_or_lock(self):
        with mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")), \
                mock.patch.object(sync, "SyncLedger", side_effect=AssertionError("lock")):
            for args, code in ((["--customer-ref", self.ref], "link_pair_ref_invalid"),
                               (["--member-ref", self.mref], "link_pair_ref_invalid"),
                               (["--customer-ref", self.ref, "--member-ref", self.mref, "--apply"], "link_pair_member_core_unset")):
                with self.subTest(code=code):
                    self.assertEqual(self.cli("link-pair", *args, config=self.config), (2, {"status": "refused", "code": code}))

    def test_the_owner_word_and_match_look_reach_their_functions(self):
        # #268 rows 83 and 86.
        engine, seen = mock.MagicMock(), {}
        engine.shopify.create_enabled = True

        def fake_link_pair(ledger, config, *, owner_word, reason, **_kwargs):
            seen.update(owner_word=owner_word, reason=reason)
            return {"status": "ok"}

        def fake_look(ledger, config, *, shopify, ac2, claims, last3):
            seen.update(last3=last3, create_enabled=shopify.create_enabled, claims=claims)
            return {"status": "ok", "members": []}

        claims = sync.ClaimLinks({}, {})
        with mock.patch.object(sync, "build_real_engine", return_value=engine), mock.patch.object(sync, "load_claim_links", return_value=claims), \
                mock.patch.object(sync, "link_pair", side_effect=fake_link_pair), mock.patch.object(sync, "match_look", side_effect=fake_look):
            self.assertEqual(self.cli("link-pair", "--customer-ref", self.ref, "--member-ref", self.mref, "--owner-word", "INT-AUT268-901", "--reason", "other",
                                      config=self.config)[0], 0)
            self.assertEqual(self.cli("match-look", "--last3", "123", config=self.config), (0, {"status": "ok", "members": []}))
        self.assertEqual(seen, {"owner_word": "INT-AUT268-901", "reason": "other", "last3": "123", "create_enabled": False, "claims": claims})

    def test_match_look_refuses_without_the_member_core_or_a_clean_ending(self):
        with mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")):
            self.assertEqual(self.cli("match-look", "--last3", "123", config=self.config), (2, {"status": "refused", "code": "link_pair_member_core_unset"}))
        with mock.patch.object(sync, "build_real_engine", return_value=mock.MagicMock()), \
                mock.patch.object(sync, "load_claim_links", return_value=sync.ClaimLinks({}, {})):
            self.assertEqual(self.cli("match-look", "--last3", "12", config=self.config), (2, {"status": "refused", "code": "links_last3_invalid"}))

    def test_link_undo_readers_ready_and_undo_through_main_need_no_login(self):
        with mock.patch.object(sync, "build_real_engine", side_effect=AssertionError("login")), \
                mock.patch.object(sync, "load_claim_links", return_value=sync.ClaimLinks({}, {})):
            self.assertEqual(self.cli("link-undo-readers-ready", config=self.config), (0, {"status": "ok", "mode": "dry_run", "readers_ready": False}))
            self.assertEqual(self.cli("link-pair", "--customer-ref", self.ref, "--member-ref", self.mref, "--apply", config=self.config),
                             (2, {"status": "refused", "code": "link_pair_undo_readers_not_ready"}))
            self.assertEqual(self.cli("link-pair", "--undo", "--customer-ref", self.ref, "--member-ref", self.mref, config=self.config),
                             (2, {"status": "refused", "code": "link_pair_undo_link_unknown"}))
            self.assertEqual(self.cli("link-undo-readers-ready", "--apply", config=self.config), (0, {"status": "created"}))
            self.assertEqual(self.cli("link-undo-readers-ready", config=self.config)[1]["readers_ready"], True)

    def test_link_pair_uses_reads_only(self):
        engine = mock.MagicMock()
        engine.shopify.create_enabled = True
        seen = {}

        def fake_link_pair(ledger, config, *, shopify, ac2, claims, customer_ref, member_ref, apply, owner_word, reason):
            seen.update(create_enabled=shopify.create_enabled, claims=claims, refs=(customer_ref, member_ref), apply=apply)
            return {"status": "ok", "mode": "dry_run"}

        with mock.patch.object(sync, "build_real_engine", return_value=engine), \
                mock.patch.object(sync, "load_claim_links", return_value=sync.ClaimLinks({}, {})), \
                mock.patch.object(sync, "link_pair", side_effect=fake_link_pair):
            self.assertEqual(self.cli("link-pair", "--customer-ref", self.ref, "--member-ref", self.mref, config=self.config),
                             (0, {"status": "ok", "mode": "dry_run"}))
        self.assertEqual((seen["create_enabled"], seen["refs"], seen["apply"]), (False, (self.ref, self.mref), False))


class PlainProtector:
    """Stands in for Windows DPAPI: bound to its entropy, never the plain text."""

    def protect(self, data: bytes, entropy: bytes) -> bytes:
        return hashlib.sha256(entropy).digest() + bytes(byte ^ 0x5A for byte in data)

    def unprotect(self, blob: bytes, entropy: bytes) -> bytes:
        if blob[:32] != hashlib.sha256(entropy).digest():
            raise direct.ShopifyDirectError("token_cache_unreadable")
        return bytes(byte ^ 0x5A for byte in blob[32:])


class ShopifyOnTheWire:
    """Shopify's own answers, at the transport: everything above it is the real code. The sign-in
    answers as the live store did for the import app on 27 Dec 2026 (#268 row 140): three fields,
    and a ``scope`` that names ``write_customers`` alone, while the app holds both rights."""

    TOKEN = "shpca_synthetic_import_token_0001"

    def __init__(self, scope: str = "write_customers", rights: tuple[str, ...] = ("read_customers", "write_customers")):
        self.scope, self.rights = scope, rights
        self.sign_ins = 0
        self.queries: list[str] = []
        self.inputs: list[dict] = []
        self.sign_ups = 0  # customers with the sign-up tag

    def sign_up_page(self, variables: dict) -> dict:
        start = int(variables["after"] or 0)
        end = min(start + variables["first"], self.sign_ups if sync.REGISTRATION_TAG in variables["search"] else 0)
        return {"customers": {"pageInfo": {"hasNextPage": end < self.sign_ups and end > start, "endCursor": str(end)}, "nodes": [
            {"id": f"gid://shopify/Customer/{800001 + n}", "createdAt": dl.ts(T0), "updatedAt": dl.ts(T0), "tags": [sync.REGISTRATION_TAG],
             "firstName": "Alpha", "lastName": "Tester", "defaultEmailAddress": None, "defaultPhoneNumber": None, "registration": None,
             "birthday": None} for n in range(start, end)]}}

    def __call__(self, url, body, headers, timeout):
        if url == f"https://{DOMAIN}/admin/oauth/access_token":
            self.sign_ins += 1
            answer = {"access_token": self.TOKEN, "expires_in": 86399, "scope": self.scope}
            return direct.HttpResponse(200, {}, json.dumps(answer).encode("utf-8"))
        assert headers["X-Shopify-Access-Token"] == self.TOKEN
        request = json.loads(body)
        self.queries.append(request["query"])
        if request["query"] == sync.CUSTOMER_CREATE_MUTATION:
            self.inputs.append(request["variables"]["input"])
        contact = {"marketingState": "NOT_SUBSCRIBED"}
        return _graphql({
            direct.SESSION_QUERY: {"shop": {"id": STORE, "myshopifyDomain": DOMAIN},
                                   "currentAppInstallation": {"accessScopes": [{"handle": right} for right in self.rights]}},
            sync.CUSTOMERS_QUERY: {"customers": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [
                {"id": NOBODY.gid, "createdAt": dl.ts(T0), "updatedAt": dl.ts(T0), "tags": [], "firstName": "Zulu", "lastName": "Nobody",
                 "defaultEmailAddress": None, "defaultPhoneNumber": None, "registration": None, "birthday": None}]}},
            sync.REGISTRATIONS_QUERY: self.sign_up_page(request["variables"]) if request["query"] == sync.REGISTRATIONS_QUERY else None,
            sync.PHONE_LOOKUP_QUERY: {"customers": {"nodes": []}},
            sync.EMAIL_LOOKUP_QUERY: {"customerByIdentifier": None},
            sync.CUSTOMER_CREATE_MUTATION: {"customerCreate": {"customer": {"id": gid(50)}, "userErrors": []}},
            sync.CONSENT_QUERY: {"customer": {"id": gid(50), "defaultEmailAddress": contact, "defaultPhoneNumber": contact}},
        }[request["query"]])


class ImportSignInTests(Bf2TestCase):
    """#268 row 140: the import signs in with the rights Shopify really gives, and nothing wider.
    The real path: the builders the commands use, the sign-in, the token cache and the session check."""

    ENV = {"XB_SHOPIFY_IMPORT_CLIENT_ID": "synthetic-import-client-id", "XB_SHOPIFY_IMPORT_CLIENT_SECRET": "synthetic-import-client-secret"}
    WRITE_ANSWERS = ("write_customers", "read_customers,write_customers", "write_customers,read_customers")

    def config(self, *, creates: bool = True, cache: str = "none", **overrides) -> sync.SyncConfig:
        shopify = {"store_gid": STORE, "shop_domain": DOMAIN, "api_version": "2026-07", "token_cache": cache,
                   "auth": {"method": "client_credentials", "client_id_env": "XB_SHOPIFY_IMPORT_CLIENT_ID", "client_secret_env": "XB_SHOPIFY_IMPORT_CLIENT_SECRET"}}
        return make_config(shopify=shopify, shopify_create_enabled=creates, **overrides)

    def on(self, wire: ShopifyOnTheWire):
        """The network and Windows' own secret store are the only stand-ins."""

        for name, value in (("UrllibTransport", lambda: wire), ("DpapiProtector", PlainProtector)):
            patcher = mock.patch.object(direct, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return wire

    def sign_in(self, builder: str, config: sync.SyncConfig) -> str:
        """``ok``, or the code the tool refuses with."""

        try:
            if builder == "engine":
                sync.build_real_engine(config, self.ledger, environ=self.ENV)
            else:
                sync.build_read_only_shopify(config, self.ledger.root, environ=self.ENV)
        except direct.ShopifyDirectError as exc:
            return exc.code
        return "ok"

    def test_the_sign_in_takes_exactly_the_rights_its_setting_needs(self):
        refused = "shopify_token_scope_not_minimal"
        wider = ("write_customers,read_orders", "read_customers,write_customers,read_orders", "read_customers,write_customers,write_orders",
                 "write_orders", "read_customers,read_orders")
        table = [(True, scope, "ok") for scope in self.WRITE_ANSWERS] + [(True, scope, refused) for scope in ("read_customers", *wider)]
        table += [(False, "read_customers", "ok")] + [(False, scope, refused) for scope in (*self.WRITE_ANSWERS, *wider)]
        for builder in ("engine", "read_only"):
            for creates, scope, expected in table:
                with self.subTest(builder=builder, creates=creates, scope=scope):
                    wire = self.on(ShopifyOnTheWire(scope, ("read_customers", "write_customers") if creates else ("read_customers",)))
                    self.assertEqual(self.sign_in(builder, self.config(creates=creates)), expected)
                    # Refused at the sign-in: the token was never used.
                    self.assertEqual(wire.queries, [direct.SESSION_QUERY] if expected == "ok" else [])

    def test_after_the_sign_in_the_app_must_hold_exactly_the_two_rights(self):
        for rights in (("write_customers",), ("read_customers",), ("read_customers", "write_customers", "read_orders")):
            for builder in ("engine", "read_only"):
                with self.subTest(rights=rights, builder=builder):
                    self.on(ShopifyOnTheWire(rights=rights))
                    self.assertEqual(self.sign_in(builder, self.config()), "shopify_token_scope_not_expected")

    def test_a_kept_token_is_used_again_and_checked_by_the_same_rule(self):
        import xb_shopify_poller as poller

        for scope in self.WRITE_ANSWERS:
            with self.subTest(scope=scope):
                wire = self.on(ShopifyOnTheWire(scope))
                kept = self.config(cache="dpapi_current_user")
                self.assertEqual((self.sign_in("engine", kept), self.sign_in("read_only", kept), wire.sign_ins), ("ok", "ok", 1))
                self.assertNotIn(wire.TOKEN.encode(), (self.ledger.root / poller.TOKEN_CACHE_FILE).read_bytes())
                # Creates off: the kept token can write, so it is thrown away, and the new one is refused too.
                self.assertEqual(self.sign_in("engine", self.config(creates=False, cache="dpapi_current_user")), "shopify_token_scope_not_minimal")
                self.assertEqual(wire.sign_ins, 2)
                self.assertFalse((self.ledger.root / poller.TOKEN_CACHE_FILE).exists())

    def test_the_probe_of_the_import_runs_from_sign_in_to_consent_check(self):
        # Runbook step P0: the test book's own config, a dry run, then one applied call.
        config = self.config(backfill_members_enabled=True, shopify_create_member_types=["PROBE"])
        self.add("BF2P01", phone=plus(sg(1)), email=em(1), dob="1990-05-04", member_type="PROBE")
        wire = self.on(ShopifyOnTheWire())
        with mock.patch.object(sync, "build_ac2_client", return_value=self.ac2), mock.patch.dict(os.environ, self.ENV):
            dry = sync.run_backfill_members(config, self.ledger, apply=False, max_creates=1)
            self.assertEqual((dry["complete"], dry["stopped"], dry["counts"].get("bf2_would_create"), wire.inputs), (True, None, 1, []))
            done = sync.run_backfill_members(config, self.ledger, apply=True, max_creates=1)
        self.assertEqual((done["complete"], done["stopped"], done["counts"].get("bf2_created"), len(wire.inputs)), (True, None, 1, 1))
        self.assertEqual(self.link_rows()["BF2P01"][0], gid(50))
        self.assertEqual(wire.queries[-1], sync.CONSENT_QUERY)

    def test_the_sign_in_check_reads_every_sign_up_also_past_two_thousand(self):
        # Runbook step V1, and the weekly count (#268 row 145): no setting bounds this read.
        config = self.config(shopify_max_pages=1)
        wire = self.on(ShopifyOnTheWire())
        for sign_ups in (501, 2001):
            with self.subTest(sign_ups=sign_ups):
                wire.sign_ups = sign_ups
                report = sync.coverage_report(self.ledger.root, config, shopify=sync.build_read_only_shopify(config, self.ledger.root, environ=self.ENV), claims=None)
                self.assertEqual(report["shopify"]["tagged_total"], sign_ups)

    def test_the_write_rights_are_one_shared_rule(self):
        import xb_member_tags as tags

        self.assertIs(tags.SCOPE_SETS, direct.CUSTOMER_WRITE_SCOPE_SETS)


if __name__ == "__main__":
    unittest.main()
