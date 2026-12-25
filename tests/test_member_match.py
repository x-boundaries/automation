"""#268 row 82: the one rule that decides whether an online customer and an AutoCount member are one
person (directlocal/xb_member_match.py), read through the sync's own two readers of a customer and a member.

Offline and pure: no ledger, no Shopify, no AutoCount. Every name, number and email is made up.
"""

import itertools
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT / "directlocal", ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import test_member_sync as ms  # noqa: E402  (its made-up numbers and records)
import xb_member_match as match  # noqa: E402
import xb_member_sync as sync  # noqa: E402

LINK, ASK, SEPARATE = match.LINK, match.ASK, match.SEPARATE
SAME, NEAR, OTHER = ms.sg(7), ms.sg(8), ms.sg(55)  # the mobile, one digit wrong, another number
SHORT = SAME[:4] + SAME[5:]  # one digit missing
NO_PHONE = "M000123"  # a member number that is no phone
MAIL, MAIL2 = ms.em(7), ms.em(55)


def online(name="Alpha Tester", phone=SAME, email=MAIL, month="5", n=7, **known):
    first, _, last = (name or "").partition(" ")
    record = ms.customer(n, first=first or None, last=last or None, phone=phone if phone is None or phone.startswith("+") else "+" + phone,
                         email=email, birthday=month)
    return sync.match_customer(record, **known)


def shop(name="ALPHA TESTER", number=SAME, box=None, email=MAIL, dob="1990-05-01", active="T", kind="MEMBER", **known):
    return sync.match_member(sync.Ac2Member(number, name, box, email, dob, member_type=kind, is_active=active), **known)


def decide(*customers, members=None, answered=frozenset()):
    return match.decide(customers or [online()], members if members is not None else [shop()], answered=answered)


def one(customer, member, **options):
    """(result, code) of one customer and one member; a pair the rule does not name is separate."""

    found = match.decide([customer], [member], **options)
    return (found[0].result, found[0].code) if found else (SEPARATE, None)


class TableTests(unittest.TestCase):
    """Every cell of the owner's table (INT-AUT268-042 and the accepted plan)."""

    EMAILS = {"same": MAIL, "empty": None, "other": MAIL2}
    MOBILES = {"same": SAME, "empty": NO_PHONE, "one digit off": NEAR, "other": OTHER}
    NAMES = {"same": "ALPHA TESTER", "close": "ALPHA", "part": "ALPHA OTHER", "blank": None, "other": "BRAVO OTHER"}
    L, S = (LINK, None), (SEPARATE, None)
    NAME, NEAR_NAME = (ASK, "match_name_unsure"), (ASK, "match_near_mobile_other_name")
    MOBILE, MOBILE_NAME = (ASK, "match_other_mobile"), (ASK, "match_same_mobile_other_name")
    EMAIL, NEAR_MOBILE = (ASK, "match_same_mobile_other_email"), (ASK, "match_near_mobile")
    # (email, mobile): the answers for the name same, close, part, blank, other
    TABLE = {
        ("same", "same"): (L, L, L, L, L),
        ("same", "empty"): (L, L, NAME, NAME, S),
        ("same", "one digit off"): (L, L, NEAR_NAME, NEAR_NAME, NEAR_NAME),
        ("same", "other"): (MOBILE, MOBILE, S, MOBILE, S),
        ("empty", "same"): (L, L, MOBILE_NAME, MOBILE_NAME, MOBILE_NAME),
        ("empty", "empty"): (S, S, S, S, S),
        ("empty", "one digit off"): (NEAR_MOBILE, NEAR_MOBILE, S, S, S),
        ("empty", "other"): (S, S, S, S, S),
        ("other", "same"): (EMAIL, EMAIL, EMAIL, EMAIL, EMAIL),
        ("other", "empty"): (S, S, S, S, S),
        ("other", "one digit off"): (NEAR_MOBILE, NEAR_MOBILE, S, S, S),
        ("other", "other"): (S, S, S, S, S),
    }

    def test_every_cell(self):
        self.assertEqual(set(self.TABLE), set(itertools.product(self.EMAILS, self.MOBILES)))
        for (email, mobile), row in self.TABLE.items():
            for name, wanted in zip(self.NAMES, row, strict=True):
                with self.subTest(email=email, mobile=mobile, name=name):
                    member = shop(self.NAMES[name], self.MOBILES[mobile], email=self.EMAILS[email])
                    self.assertEqual(one(online(), member), wanted)

    def test_the_empty_box_may_be_on_either_side(self):
        for what, customer, member, wanted in (
                ("no mobile online", online(phone=None), shop(), self.L),
                ("no mobile online, part of the name", online("Alpha Other", phone=None), shop(), self.NAME),
                ("no email online", online(email=None), shop(), self.L),
                ("no email online, another name", online("Bravo Other", email=None), shop(), self.MOBILE_NAME),
                ("no name online", online(None), shop(number=NO_PHONE), self.NAME)):
            with self.subTest(what=what):
                self.assertEqual(one(customer, member), wanted)

    def test_an_account_with_only_the_email_links_on_the_email(self):
        self.assertEqual(one(online(None, phone=None), shop()), self.L)
        # Not when the shop is the side without a name or a mobile, nor for a till word as the name.
        self.assertEqual(one(online(phone=None), shop(None)), self.NAME)
        self.assertEqual(one(online("Guest", phone=None), shop()), self.NAME)
        # Nor when the online mobile holds a number nobody can read.
        self.assertEqual(one(online(None, phone="+65" + "1234567"), shop(number=NO_PHONE)), self.NAME)

    def test_every_question_code_is_listed_once(self):
        used = {code for row in self.TABLE.values() for _result, code in row if code}
        self.assertLess(used, set(match.QUESTION_CODES))
        self.assertEqual(len(set(match.QUESTION_CODES)), len(match.QUESTION_CODES))
        self.assertTrue(all(code.startswith("match_") and len(code) <= 40 for code in match.QUESTION_CODES))


class TrickyPairTests(unittest.TestCase):
    """Names and numbers that must not fool the rule: the same email and no mobile online, unless said."""

    def check(self, rows):
        for what, customer, member, result in rows:
            with self.subTest(what=what):
                self.assertEqual(one(customer, member)[0], result)

    def test_names(self):
        def names(typed, kept):
            return online(typed, phone=None), shop(kept)

        self.check([
            ("words in another order", *names("Tester Alpha", "ALPHA TESTER"), LINK),
            ("a space moved, same order", *names("Fay Lin Tester", "FAYLIN TESTER"), LINK),
            ("a space moved and another order", *names("Faylin Tester", "TESTER FAY LIN"), ASK),
            ("one letter missing makes it a short word", *names("Alph Tester", "ALPHA TESTER"), ASK),
            ("one letter wrong in a long word", *names("Alpho Tester", "ALPHA TESTER"), LINK),
            ("one letter missing in a long word", *names("Alpha Testr", "ALPHA TESTER"), LINK),
            ("two neighbouring letters swapped", *names("Alpah Tester", "ALPHA TESTER"), LINK),
            ("two letters wrong", *names("Alphox Tester", "ALPHA TESTER"), ASK),
            ("sisters: one letter in a short word", *names("Fay Lin Tester", "MAY LIN TESTER"), ASK),
            ("a couple with one family name", *names("Bravo Tester", "ALPHA TESTER"), ASK),
            ("father and son: one letter in the short last word", *names("Tester Ah Zed", "TESTER AH ZEE"), ASK),
            ("a single name found in the longer one", *names("Tester", "ALPHA TESTER"), LINK),
            ("an initial only", *names("A", "A TESTER"), ASK),
            ("the same single initial on both sides", *names("A", "A"), ASK),
            ("a till word as the name", *names("Cash", "ALPHA TESTER"), ASK),
            ("one shared word in two longer names", *names("Alpha Bravo", "ALPHA TESTER"), ASK),
            ("the same name twice in one box", *names("Alpha Alpha", "ALPHA ALPHO"), LINK),
            ("a single name with one letter wrong is never a link, and never silent", *names("Alpho", "ALPHA"), ASK),
            ("the same against a longer name", *names("Alpho", "ALPHA TESTER"), ASK),
            ("no word in common", *names("Bravo Other", "ALPHA TESTER"), SEPARATE),
        ])

    def test_numbers(self):
        foreign = ms.FOREIGN_DIGITS
        self.check([
            ("another name, numbers one digit apart (one family's plan)", online("Bravo Other"), shop(number=NEAR), ASK),
            ("one digit missing in the shop", online(), shop(number=SHORT), LINK),
            ("one digit missing in the shop, no email there", online(), shop(number=SHORT, email=None), ASK),
            ("one digit too many", online(), shop(number=SAME + "2"), LINK),
            ("two digits wrong", online(), shop(number=ms.sg(99)), ASK),
            ("typed with spaces and a plus", online(), shop(number="+65 " + ms.local(7)[:4] + " " + ms.local(7)[4:], email=None), LINK),
            ("typed with spaces, no plus", online(), shop(number=ms.local(7)[:4] + " " + ms.local(7)[4:], email=None), LINK),
            ("typed with 0065", online(), shop(number="00" + SAME), LINK),
            ("the 8 digits alone", online(), shop(number=ms.local(7), email=None), LINK),
            ("in the mobile box, the member number is no phone", online(), shop(number=NO_PHONE, box=SAME, email=None), LINK),
            ("the member number, with another mobile in the box", online(), shop(box=OTHER, email=None), LINK),
            ("two numbers in one box, no email", online(), shop(number=NO_PHONE, box=ms.local(7) + " / " + ms.local(55), email=None), ASK),
            ("a word after the number, no email", online(), shop(number=ms.local(7) + " WIFE", email=None), ASK),
            ("a number nobody can read in the mobile box", online(), shop(number=NO_PHONE, box="1" + ms.local(55)[1:]), ASK),
            ("a foreign number, the same", online(phone=foreign), shop(number=foreign, email=None), LINK),
        ])

    def test_a_member_number_that_holds_another_mobile_is_never_an_empty_box(self):
        """Same email and name: the table says ask for another mobile, however staff typed it."""

        four, last = ms.local(55)[:4], ms.local(55)[4:]
        foreign = ms.FOREIGN_DIGITS
        for number in ("0065 " + four + " " + last, "0065" + four + last, "[65] " + four + " " + last, four + "\u2013" + last, "+65 " + four + "\u2212" + last + " W",
                       four + last + " W", four + " " + last + " WIFE", four + last + "-1", four + last + "/2", four + last + " (\u592b)", OTHER + "ALPHATESTE",
                       "HP " + four + " " + last, "+" + OTHER + "1", OTHER + "1", OTHER + "1234", OTHER + "123456",  # 65 with a wrong length, 14 and 16 digits
                       " " + OTHER, "+" + OTHER, foreign[:2] + " " + foreign[2:5] + "-" + foreign[5:], foreign + " W", "0" + foreign[2:]):
            with self.subTest(number=ascii(number)):
                (answer,) = match.decide([online()], [shop(number=number)])
                self.assertEqual((answer.mobile, answer.result, answer.code), ("other", ASK, "match_other_mobile"))
        with self.subTest(what="a long dash in the mobile box"):
            self.assertEqual(one(online(), shop(number=NO_PHONE, box=four + "\u2013" + last)), (ASK, "match_other_mobile"))

    #: #268 row 101: typed oddly, so the box is not empty. (what, how the 8 digits of a number are typed)
    ODD_NUMBERS = (
        ("65 with a digit missing", lambda eight: "65" + eight[:3] + eight[4:]),
        ("full-width digits, 8 of them", lambda eight: "".join(chr(ord(ch) + 0xFEE0) for ch in eight)),
        ("full-width digits with 65", lambda eight: "".join(chr(ord(ch) + 0xFEE0) for ch in "65" + eight)),
        ("cut by a comma", lambda eight: eight[:4] + "," + eight[4:]),
        ("cut by a slash", lambda eight: eight[:4] + "/" + eight[4:]),
        ("cut by an underscore", lambda eight: "65" + eight[:4] + "_" + eight[4:]),
        *((f"cut by {ascii(sign)}", lambda eight, sign=sign: eight[:4] + sign + eight[4:]) for sign in ";:*#'&\\|=~\u00b7\u200b\u2060\uff0f"),
        ("cut twice", lambda eight: "65/" + eight[:4] + "/" + eight[4:]),
        ("cut after a word", lambda eight: "HP " + eight[:4] + "/" + eight[4:]),
        ("65 with a digit missing after a word", lambda eight: "HP 65" + eight[:3] + eight[4:]))

    def test_an_odd_member_number_is_another_mobile_never_an_empty_box(self):
        foreign = ms.FOREIGN_DIGITS
        numbers = [(what, typed(ms.local(55))) for what, typed in self.ODD_NUMBERS]
        numbers += [("9 digits cut by a comma", "123,456789"), ("a foreign number after a word", "WIFE " + foreign), ("the same with a plus and gaps", f"HP +{foreign[:2]} {foreign[2:5]}-{foreign[5:]}")]
        for what, number in numbers:
            with self.subTest(what=what):
                (answer,) = match.decide([online()], [shop(number=number)])
                self.assertEqual((answer.mobile, answer.result, answer.code), ("other", ASK, "match_other_mobile"))
                self.assertEqual(one(online(phone=None, name=None, email=MAIL2), shop(number=number)), (SEPARATE, None))  # nothing in common

    def test_the_same_number_typed_oddly_is_asked_never_linked_on_the_mobile_alone(self):
        for what, typed in self.ODD_NUMBERS:
            with self.subTest(what=what):
                self.assertEqual(one(online(), shop(number=typed(ms.local(7)), email=None)), (ASK, "match_near_mobile"))
        self.assertEqual(one(online(phone=ms.FOREIGN_DIGITS), shop(number="WIFE " + ms.FOREIGN_DIGITS, email=None)), (ASK, "match_near_mobile"))

    def test_a_mobile_box_cut_by_a_slash_is_not_empty(self):
        cut = ms.local(55)[:4] + "/" + ms.local(55)[4:]
        self.assertEqual(one(online(), shop(number=NO_PHONE, box=cut)), (ASK, "match_other_mobile"))

    def test_a_member_number_that_is_no_phone_stays_an_empty_box(self):
        till = "2" + ms.local(55)  # 9 digits alone: the till's own numbers
        for number in (till, " " + till + " ", "8" + ms.local(55), "12345678", NO_PHONE, "XB-2024-00123", "AB12-34567", "XB123456", "12/34567", "650123", ""):
            with self.subTest(number=number):
                (answer,) = match.decide([online()], [shop(number=number)])
                self.assertEqual((answer.mobile, answer.result, answer.code), ("empty", LINK, None))

    def test_nine_digits_alone_are_never_the_same_mobile(self):
        nine = "8" + ms.local(55)
        self.assertEqual(one(online(phone=nine), shop(number="+" + nine, email=None)), (LINK, None))
        self.assertEqual(one(online(phone=nine), shop(number=nine, email=None)), (ASK, "match_near_mobile"))

    def test_the_same_mobile_with_something_extra_is_a_doubt_or_backed_by_the_email(self):
        for number in (" " + SAME, "+" + SAME):
            self.assertEqual(one(online(), shop(number=number, email=None)), (LINK, None))
        for number in (ms.local(7) + " W", SAME + "1", SAME + "ALPHATESTE", ms.local(7)[:4] + "\u2013" + ms.local(7)[4:]):
            with self.subTest(number=ascii(number)):
                self.assertEqual(one(online(), shop(number=number)), (LINK, None))
                self.assertEqual(one(online(), shop(number=number, email=None)), (ASK, "match_near_mobile"))

    def test_an_email_address_as_the_member_number(self):
        """Staff typed it in the wrong box: a doubt to ask about, never a link and never silent."""

        for box in (None, "nil@example.com"):
            with self.subTest(box=box):
                self.assertEqual(one(online(), shop(number=" " + MAIL.upper(), email=box)), (ASK, "match_email_unclear"))
                self.assertEqual(one(online(), shop(number=MAIL, box=SAME, email=box)), (ASK, "match_email_unclear"))
                self.assertEqual(one(online(), shop(number=MAIL2, box=SAME, email=box)), (ASK, "match_same_mobile_other_email"))
        self.assertEqual(one(online(), shop(number=MAIL)), (LINK, None))  # the email box says the same
        self.assertEqual(one(online(), shop(number=MAIL, email=MAIL2)), (SEPARATE, None))  # the email box counts first
        self.assertEqual(one(online(), shop(number="nil@example.com", box=SAME, email=None)), (LINK, None))  # a placeholder is no email

    def test_no_shop_email_and_the_birthday_month(self):
        self.check([
            ("two known months that differ (father and son)", online(), shop(email=None, dob="1990-06-01"), ASK),
            ("the same month", online(), shop(email=None), LINK),
            ("no birthday in the shop", online(), shop(email=None, dob=None), LINK),
            ("no birthday online", online(month=None), shop(email=None), LINK),
            ("the filler birthday 1 Jan 2000", online(), shop(email=None, dob="2000-01-01"), LINK),
            ("another name", online("Bravo Other"), shop(email=None), ASK),
            ("the email the same too: the month says nothing", online(), shop(dob="1990-06-01"), LINK),
        ])
        self.assertEqual(one(online(), shop(email=None, dob="1990-06-01")), (ASK, "match_other_birthday"))

    def test_what_is_only_a_name_or_only_a_family(self):
        self.check([
            ("a family name in common, two known mobiles", online("Bravo Tester"), shop(number=OTHER), SEPARATE),
            ("only the name the same", online(phone=OTHER), shop(email=MAIL2), SEPARATE),
            ("only the name, no email and no mobile", online(phone=None), shop(number=NO_PHONE, email=None), SEPARATE),
            ("a name in Chinese letters, the same mobile", online("\u7532\u4e59\u4e19"), shop("\u7532\u4e59\u4e19", email=None), LINK),
        ])

    def test_emails_are_cleaned_before_they_are_compared(self):
        self.check([
            ("capitals and spaces", online(phone=None), shop(email="  " + MAIL.upper() + " "), LINK),
            ("a placeholder on both sides is no email", online(phone=None, email="noemail@example.com"), shop(email="noemail@example.com"), SEPARATE),
            ("a placeholder in the shop is an empty box", online(), shop(email="nil@example.com"), LINK),
            ("a shop domain the settings refuse", sync.match_customer(ms.customer(7, email="desk@example.org"), refused_domains=("example.org",)),
             sync.match_member(sync.Ac2Member(NO_PHONE, "ALPHA TESTER", None, "desk@example.org", member_type="MEMBER", is_active="T"),
                               refused_domains=("example.org",)), SEPARATE),
        ])

    def test_a_sign_typed_after_or_around_an_email_is_no_other_email(self):
        """Row 109: the keyboard's slip must not keep one person apart."""

        for typed in (MAIL + ";", MAIL + ",", MAIL + ".", MAIL + " ;", MAIL + "\t", MAIL + "\n", MAIL + "\u200b", MAIL + "\uff1b", f"<{MAIL}>", f"({MAIL})", f'"{MAIL}"', ";" + MAIL):
            with self.subTest(typed=ascii(typed)):
                self.assertEqual(one(online(phone=None), shop(email=typed)), (LINK, None))
                self.assertEqual(one(online(phone=None), shop(number=typed, email=None)), (ASK, "match_email_unclear"))  # in the wrong box: asked, as before
                self.assertEqual(one(online("Bravo Other", email=MAIL2), shop(email=typed)), (ASK, "match_same_mobile_other_email"))
        self.assertEqual(one(online(phone=None), shop(email=MAIL + ";home")), (ASK, "match_email_unclear"))  # more than a sign
        self.assertEqual(one(online(phone=None, email="noemail@example.com"), shop(email="noemail@example.com;")), (SEPARATE, None))  # still a placeholder
        for other in ("_" + MAIL, "+" + MAIL, MAIL.replace("@", "+shop@"), MAIL + "sg"):  # these are other addresses
            with self.subTest(other=other):
                self.assertEqual(one(online(phone=None), shop(email=other)), (SEPARATE, None))

    def test_two_addresses_in_the_shops_box_are_never_guessed(self):
        both = f"{MAIL}; {MAIL2}"
        self.assertEqual(one(online(phone=None), shop(email=both)), (ASK, "match_email_unclear"))
        self.assertEqual(one(online(), shop(email=both)), (ASK, "match_email_unclear"))
        self.assertEqual(one(online(email=ms.em(9)), shop(email=both)), (ASK, "match_same_mobile_other_email"))
        self.assertEqual(one(online("Bravo Other", phone=None), shop(email=both)), (SEPARATE, None))


class ConditionTests(unittest.TestCase):
    """What a link needs besides the table. Each doubt is a question or nothing, never a link."""

    def test_a_shop_record_that_cannot_be_linked_is_asked(self):
        for what, member in (("inactive", shop(active="F")), ("no active flag", shop(active=None)), ("a traveller's type", shop(kind="TREKKERS")),
                             ("no type", shop(kind=None))):
            with self.subTest(what=what):
                self.assertEqual(one(online(), member), (ASK, "match_record_not_active"))
        self.assertEqual(one(online(), shop(kind="GUEST")), (LINK, None))

    def test_a_record_we_made_is_asked(self):
        for what, customer, member in (("an account the import made", online(ours=True), shop()), ("a record the sync made", online(), shop(ours=True)),
                                       ("the customer is linked to one", online(link=match.LINKED_TO_OURS), shop()),
                                       ("the member is linked to one", online(), shop(link=match.LINKED_TO_OURS))):
            with self.subTest(what=what):
                self.assertEqual(one(customer, member), (ASK, "match_record_ours"))

    def test_a_link_to_a_record_that_is_gone_is_asked_and_a_good_link_is_left_alone(self):
        self.assertEqual(one(online(link=match.LINKED_TO_GONE), shop()), (ASK, "match_linked_record_gone"))
        for what, customer, member in (("customer", online(link=match.LINKED), shop()), ("member", online(), shop(link=match.LINKED)),
                                       ("one side of each", online(link=match.LINKED_TO_GONE), shop(link=match.LINKED))):
            with self.subTest(what=what):
                (answer,) = match.decide([customer], [member])
                self.assertEqual((answer.result, answer.code, answer.question), (ASK, match.ALREADY_LINKED, None))

    def test_an_answered_pair_never_links_and_is_never_asked_again(self):
        customer, member = online(), shop()
        (answer,) = match.decide([customer], [member], answered={(customer.key, member.key)})
        self.assertEqual((answer.result, answer.code, answer.question), (ASK, match.ALREADY_ANSWERED, None))
        self.assertNotIn(answer.code, match.QUESTION_CODES)
        # Another pair of the same customer is free to link: the owner's no was about one pair.
        right = shop(number=NO_PHONE, box=SAME, email=MAIL2, name="ALPHA TESTER")
        wrong = shop("BRAVO OTHER", email=None)
        found = {a.member: a.code for a in match.decide([customer], [wrong, right], answered={(customer.key, wrong.key)})}
        self.assertEqual(found, {wrong.key: match.ALREADY_ANSWERED, right.key: "match_same_mobile_other_email"})
        found = {a.member: a.result for a in match.decide([customer], [wrong, replace(right, email=MAIL)], answered={(customer.key, wrong.key)})}
        self.assertEqual(found[right.key], LINK)

    def test_separate_stays_separate_whatever_else_is_known(self):
        stranger = shop("BRAVO OTHER", OTHER, email=MAIL2, active="F", ours=True, link=match.LINKED_TO_GONE)
        self.assertEqual(match.decide([online()], [stranger], answered={(online().key, stranger.key)}), ())


class RivalTests(unittest.TestCase):
    """Never a link when two fit, whatever the order they are read in."""

    def same_in_every_order(self, customers, members, **options):
        answers = {match.decide(c, m, **options) for c in itertools.permutations(customers) for m in itertools.permutations(members)}
        self.assertEqual(len(answers), 1)
        return {(a.customer, a.member): (a.result, a.code) for a in answers.pop()}

    def test_two_members_that_fit_one_customer(self):
        customer = online(email=None)
        first, second = shop(email=None), shop(number=NO_PHONE, box=SAME, email=None)
        third = shop(number="M000124", box=SAME, email=None)
        for members in ((first, second), (first, second, third)):
            found = self.same_in_every_order([customer], members)
            self.assertEqual(found, {(customer.key, m.key): (ASK, "match_second_candidate") for m in members})

    def test_two_customers_that_fit_one_member(self):
        by_email, by_mobile = online(phone=None), online(email=None, n=8)
        third = online(phone=NEAR, email=MAIL2, n=9)
        found = self.same_in_every_order([by_email, by_mobile], [shop()])
        self.assertEqual(set(found.values()), {(ASK, "match_second_candidate")})
        found = self.same_in_every_order([by_email, by_mobile, third], [shop()])
        self.assertEqual([result for result, _code in found.values()], [ASK] * 3)

    def test_a_doubtful_second_candidate_is_a_candidate_too(self):
        customer, right, doubt = online(phone=None), shop(), shop("ALPHA OTHER", NO_PHONE)
        found = self.same_in_every_order([customer], [right, doubt])
        self.assertEqual(found, {(customer.key, right.key): (ASK, "match_second_candidate"), (customer.key, doubt.key): (ASK, "match_name_unsure")})

    def test_a_shared_email_links_only_the_member_whose_mobile_matches(self):
        first, second = shop(), shop("BRAVO OTHER", OTHER)  # one email on two shop members, two names
        self.assertEqual(self.same_in_every_order([online()], [first, second]), {(online().key, first.key): (LINK, None)})
        self.assertEqual(self.same_in_every_order([online(phone=None)], [first, second]), {(online().key, first.key): (ASK, "match_second_candidate")})
        # The other member's box holds two addresses, this one among them.
        self.assertEqual(self.same_in_every_order([online(phone=None)], [first, shop("BRAVO OTHER", OTHER, email=f"{MAIL2} {MAIL}")]),
                         {(online().key, first.key): (ASK, "match_second_candidate")})
        # The other one is made inactive, or gets an email of its own: nothing stands in the way any more.
        for freed in (shop("BRAVO OTHER", OTHER, active="F"), shop("BRAVO OTHER", OTHER, email=MAIL2)):
            self.assertEqual(self.same_in_every_order([online(phone=None)], [first, freed]), {(online().key, first.key): (LINK, None)})

    def test_email_and_mobile_the_same_beat_a_doubt_but_never_a_second_match(self):
        customer, best = online(), shop()
        doubt = shop("BRAVO OTHER", NO_PHONE, box=SAME, email=MAIL2)
        self.assertEqual(self.same_in_every_order([customer], [best, doubt]), {(customer.key, best.key): (LINK, None)})  # the doubt is settled by it
        second = shop(number=ms.local(7), email=None)  # the number in its other form: both fit
        self.assertEqual(self.same_in_every_order([customer], [best, second, doubt]),
                         {(customer.key, best.key): (ASK, "match_second_candidate"), (customer.key, second.key): (ASK, "match_second_candidate"),
                          (customer.key, doubt.key): (ASK, "match_same_mobile_other_email")})

    def test_a_member_of_a_type_we_never_link_still_competes(self):
        traveller = shop(number=NO_PHONE, box=SAME, email=None, kind="TREKKERS")
        customer, member = online(email=None), shop(email=None)
        self.assertEqual(self.same_in_every_order([customer], [member, traveller]),
                         {(customer.key, member.key): (ASK, "match_second_candidate"), (customer.key, traveller.key): (ASK, "match_record_not_active")})

    def test_an_inactive_record_and_an_answered_pair_are_no_second_candidate(self):
        customer, member, double = online(email=None), shop(email=None), shop(number=NO_PHONE, box=SAME, email=None)
        self.assertEqual(self.same_in_every_order([customer], [member, replace(double, active=False)]), {(customer.key, member.key): (LINK, None)})
        self.assertEqual(self.same_in_every_order([customer], [member, double], answered={(customer.key, double.key)}), {(customer.key, member.key): (LINK, None)})

    def test_a_linked_side_still_competes(self):
        taken = shop(number=NO_PHONE, box=SAME, email=None, link=match.LINKED)
        customer, member = online(email=None), shop(email=None)
        self.assertEqual(self.same_in_every_order([customer], [member, taken]),
                         {(customer.key, member.key): (ASK, "match_second_candidate"), (customer.key, taken.key): (ASK, match.ALREADY_LINKED)})

    def test_no_side_is_ever_linked_twice(self):
        """Every mix of two customers and two members from a set of look-alikes."""

        customers = [online(n=n, name=name, phone=phone, email=email) for n, (name, phone, email) in enumerate(itertools.product(
            ("Alpha Tester", "Alpha"), (SAME, None, NEAR), (MAIL, None)), start=1)]
        members = [shop(name, number, email=email) for number, name, email in (
            (SAME, "ALPHA TESTER", MAIL), (ms.local(7), "ALPHA TESTER", None), (NEAR, "ALPHA", MAIL), (NO_PHONE, "ALPHA TESTER", MAIL))]
        for pair in itertools.combinations(customers, 2):
            for two in itertools.combinations(members, 2):
                links = [a for a in match.decide(pair, two) if a.result == LINK]
                self.assertEqual((len({a.customer for a in links}), len({a.member for a in links})), (len(links), len(links)))
                self.assertEqual(match.decide(pair, two), match.decide(pair[::-1], two[::-1]))

    def test_one_record_read_twice_is_one_record_and_two_readings_are_refused(self):
        self.assertEqual([a.result for a in match.decide([online()] * 2, [shop()] * 2)], [LINK])
        for customers, members in (([online()], [shop(), shop("ALPHA OTHER")]), ([online(), online(phone=None)], [shop()])):
            with self.assertRaises(ValueError):
                match.decide(customers, members)


class PureTests(unittest.TestCase):
    def test_the_rule_never_shows_a_name_an_email_or_a_number(self):
        shown = repr(online()) + repr(shop()) + repr(decide())
        for word in ("lpha", "LPHA", "example.com", SAME, ms.local(7)):
            self.assertNotIn(word, shown)

    def test_the_rule_reads_and_writes_nothing(self):
        import ast

        tree = ast.parse((ROOT / "directlocal" / "xb_member_match.py").read_text(encoding="utf-8"))
        imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertEqual(imported, {"__future__", "collections", "dataclasses", "typing"})
        called = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertFalse(called & {"open", "print", "exec", "eval", "__import__"})


if __name__ == "__main__":
    unittest.main()
