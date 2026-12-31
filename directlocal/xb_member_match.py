"""#268 row 82 (owner INT-AUT268-042, 24 Dec 2026): are an online customer and an AutoCount member one person?

One pure rule: no reads, no writes, no clock. ``decide`` compares the email, the mobile and the name of
every customer and member it is given and answers ``link``, ``ask`` (a person decides) or, by leaving the
pair out, separate. The sync uses it for new sign-ups, new AutoCount members, the daily look at everyone
without a link and ``link-pair`` when its setting ``match_rule_enabled`` is on.

| Email | Mobile | Same or close name | Some word in common | Blank name | Different name |
|---|---|---|---|---|---|
| same | same | link | link | link | link |
| same | empty | link | ask | ask (*) | separate |
| same | one digit off | link | ask | ask | ask |
| same | different | ask | separate | ask | separate |
| empty | same | link | ask | ask | ask |
| different | same | ask | ask | ask | ask |
| empty or different | one digit off | ask | separate | separate | separate |
| anything else | | separate | separate | separate | separate |

(*) link when the online account has no name and no mobile at all.

A link also needs: a shop record that is active and of a type we link, no link on either side, neither side
a record we made ourselves, a pair the owner has not answered or undone, no second record that fits, and an
email that is on one active shop member only (else only the one whose mobile matches too). If one fails, the
pair is asked.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import Collection, Iterable

LINK, ASK, SEPARATE = "link", "ask", "separate"

# The questions a person can be asked, one closed code each (the question file, the owner's email and its
# n8n workflow know exactly these).
OTHER_MOBILE = "match_other_mobile"
NEAR_MOBILE_OTHER_NAME = "match_near_mobile_other_name"
NAME_UNSURE = "match_name_unsure"
SAME_MOBILE_OTHER_NAME = "match_same_mobile_other_name"
SAME_MOBILE_OTHER_EMAIL = "match_same_mobile_other_email"
NEAR_MOBILE = "match_near_mobile"
OTHER_BIRTHDAY = "match_other_birthday"
EMAIL_UNCLEAR = "match_email_unclear"
SECOND_CANDIDATE = "match_second_candidate"
RECORD_NOT_ACTIVE = "match_record_not_active"
RECORD_OURS = "match_record_ours"
LINKED_RECORD_GONE = "match_linked_record_gone"
QUESTION_CODES = (OTHER_MOBILE, NEAR_MOBILE_OTHER_NAME, NAME_UNSURE, SAME_MOBILE_OTHER_NAME, SAME_MOBILE_OTHER_EMAIL, NEAR_MOBILE,
                  OTHER_BIRTHDAY, EMAIL_UNCLEAR, SECOND_CANDIDATE, RECORD_NOT_ACTIVE, RECORD_OURS, LINKED_RECORD_GONE)
CODE_PREFIX = "match_"  # of every question code, and of no other missed-match code
# In these two a side is linked already, so a link alone does not settle the question.
LINKED_SIDE_CODES = (RECORD_OURS, LINKED_RECORD_GONE)
# Never a link either, but nothing to ask: the owner answered this pair (or undid its link), or a side has a good link.
ALREADY_ANSWERED, ALREADY_LINKED = "pair_already_answered", "side_already_linked"

# ``Side.link``: what the side is linked to now.
NOT_LINKED, LINKED, LINKED_TO_OURS, LINKED_TO_GONE = "", "linked", "linked_to_ours", "linked_to_gone"

SAME, EMPTY, NEAR, OTHER = "same", "empty", "near", "other"
UNCLEAR = "unclear"  # an email box with several addresses, the other side's among them
CLOSE, PART, BLANK = "close", "part", "blank"
NAMES = (CLOSE, PART, BLANK, OTHER)
# (email, mobile): the answer for each of NAMES. What is not here is separate.
TABLE = {
    (SAME, SAME): (LINK, LINK, LINK, LINK),
    (SAME, EMPTY): (LINK, NAME_UNSURE, NAME_UNSURE, SEPARATE),
    (SAME, NEAR): (LINK, NEAR_MOBILE_OTHER_NAME, NEAR_MOBILE_OTHER_NAME, NEAR_MOBILE_OTHER_NAME),
    (SAME, OTHER): (OTHER_MOBILE, SEPARATE, OTHER_MOBILE, SEPARATE),
    (EMPTY, SAME): (LINK, SAME_MOBILE_OTHER_NAME, SAME_MOBILE_OTHER_NAME, SAME_MOBILE_OTHER_NAME),
    (OTHER, SAME): (SAME_MOBILE_OTHER_EMAIL,) * 4,
    (EMPTY, NEAR): (NEAR_MOBILE, SEPARATE, SEPARATE, SEPARATE),
    (OTHER, NEAR): (NEAR_MOBILE, SEPARATE, SEPARATE, SEPARATE),
}
MIN_SLIP_LETTERS = 5  # one wrong letter counts only in a longer word: in a short one it is often another person


@dataclass(frozen=True)
class Side:
    """One online customer or one AutoCount member, already cleaned by the sync (``match_customer``,
    ``match_member``), plus what the caller knows from its ledger."""

    key: str  # the customer's GID, or the member number's key
    email: str | None  # the one usable email, cleaned; None when blank or a placeholder
    emails_in_box: frozenset[str]  # without one: the addresses in the email box, or typed as the member number
    email_unread: bool  # there is an "@" in one of them: there is an email, it is not clear
    phones: frozenset[str]  # every valid number the record holds
    digits: frozenset[str]  # every form of those numbers, and what else was typed that may be a number
    phone_unread: bool  # the mobile box or the member number holds a phone that cannot be read for sure
    words: tuple[str, ...]  # the name; empty for a blank one and for a till word such as "Cash"
    till_word: bool
    birthday_month: int | None
    active: bool = True
    linkable_type: bool = True
    link: str = NOT_LINKED
    ours: bool = False  # made by the sync or by the member import
    was_undone: bool = False  # a link of this side was undone: its partner fitted too, so never a link by itself

    def __repr__(self) -> str:  # never render personal data
        return "Side()"


@dataclass(frozen=True)
class Answer:
    """One pair that is not separate. ``code``: None for a link, else the first reason it is not one."""

    customer: str
    member: str
    result: str
    code: str | None
    email: str
    mobile: str
    name: str

    @property
    def question(self) -> str | None:
        """The code to ask a person with; None when there is nothing to ask."""

        return self.code if self.code in QUESTION_CODES else None

    def __repr__(self) -> str:  # the member key may be a phone number
        return f"Answer({self.result}, {self.code})"


def one_slip_or_same(a: str, b: str) -> bool:
    """Equal, or one character wrong, missing or extra, or two neighbours swapped."""

    if len(a) == len(b):
        wrong = [i for i in range(len(a)) if a[i] != b[i]]
        return len(wrong) <= 1 or (len(wrong) == 2 and wrong[1] == wrong[0] + 1 and a[wrong[0]] == b[wrong[1]] and a[wrong[1]] == b[wrong[0]])
    short, long = sorted((a, b), key=len)
    return len(long) == len(short) + 1 and any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def compare_emails(a: Side, b: Side) -> str:
    if a.email and b.email:
        return SAME if a.email == b.email else OTHER
    if a.email in b.emails_in_box or b.email in a.emails_in_box:
        return UNCLEAR
    return OTHER if (a.email or a.email_unread) and (b.email or b.email_unread) else EMPTY


def compare_mobiles(a: Side, b: Side) -> str:
    """A number typed with something after it, or among others, is "near": never the same without a doubt."""

    if a.phones & b.phones:
        return SAME
    if any(one_slip_or_same(x, y) for x in a.digits for y in b.digits):
        return NEAR
    return OTHER if (a.phones or a.phone_unread) and (b.phones or b.phone_unread) else EMPTY


def _long_slip(a: str, b: str) -> bool:
    return min(len(a), len(b)) >= MIN_SLIP_LETTERS and one_slip_or_same(a, b)


def compare_names(a: Side, b: Side) -> str:
    """``close``: the same words in any order, another space, every word of the shorter name in the longer
    one (an initial alone is no name), or one slip in one long word beside at least one equal word."""

    if not a.words or not b.words:
        return BLANK
    shorter, longer = sorted((set(a.words), set(b.words)), key=len)
    if any(len(word) > 1 for word in shorter) and shorter <= longer:
        return CLOSE
    if len("".join(a.words)) > 1 and (shorter == longer or "".join(a.words) == "".join(b.words)):
        return CLOSE
    only_a, only_b = (list((Counter(x.words) - Counter(y.words)).elements()) for x, y in ((a, b), (b, a)))
    if len(a.words) == len(b.words) > 1 and len(only_a) == len(only_b) == 1 and _long_slip(only_a[0], only_b[0]):
        return CLOSE
    # A single name with one wrong letter has no second word to back it up: a doubt, never "another name".
    if shorter & longer or (len(shorter) == 1 and any(_long_slip(*shorter, word) for word in longer)):
        return PART
    return OTHER


def compare(customer: Side, member: Side) -> tuple[str, str, str, str]:
    """``(table answer, email, mobile, name)`` of one pair, on its own data only."""

    email, mobile = compare_emails(customer, member), compare_mobiles(customer, member)
    row = TABLE.get((SAME if email == UNCLEAR else email, mobile))
    if row is None:
        return SEPARATE, email, mobile, ""
    name = compare_names(customer, member)
    cell = row[NAMES.index(name)]
    only_an_email = not (customer.words or customer.till_word or customer.phones or customer.phone_unread)
    if cell == NAME_UNSURE and only_an_email:
        cell = LINK
    return cell, email, mobile, name


def _doubt(customer: Side, member: Side, cell: str, email: str, mobile: str, answered: Collection[tuple[str, str]]) -> str | None:
    """The first reason this pair is not linked, other records aside."""

    links = {customer.link, member.link}
    if (customer.key, member.key) in answered:
        return ALREADY_ANSWERED
    if LINKED in links:
        return ALREADY_LINKED
    if LINKED_TO_OURS in links or customer.ours or member.ours:
        return RECORD_OURS
    if LINKED_TO_GONE in links:
        return LINKED_RECORD_GONE
    if not (member.active and member.linkable_type):
        return RECORD_NOT_ACTIVE
    if cell != LINK:
        return cell
    if email == UNCLEAR:
        return EMAIL_UNCLEAR
    if (email, mobile) == (EMPTY, SAME) and None not in (customer.birthday_month, member.birthday_month) \
            and customer.birthday_month != member.birthday_month:
        return OTHER_BIRTHDAY
    return None


# #268 rows 185 and 91 (owner INT-AUT268-059): what no longer fits about two records that are linked already.
PHONE_DIFFERS, EMAIL_DIFFERS, NAME_DIFFERS, BIRTHDAY_DIFFERS = "phone", "email", "name", "birthday"
NOTHING_SAME, SECOND_PERSON = "nothing_same", "second_person"
PAIR_DIFFERS = (PHONE_DIFFERS, EMAIL_DIFFERS, NAME_DIFFERS, BIRTHDAY_DIFFERS, NOTHING_SAME, SECOND_PERSON)
# Real mail services whose names are one letter apart: two of these are two addresses, not one with a slip.
MAIL_SERVICES = frozenset({"gmail.com", "ymail.com", "email.com", "mail.com", "yahoo.co.in", "yahoo.co.id"})


def misspelt_domain(a: Side, b: Side) -> bool:
    """The same email but for one slip after the "@"."""

    if not a.email or not b.email or a.email == b.email:
        return False
    (name_a, _at, domain_a), (name_b, _at, domain_b) = a.email.rpartition("@"), b.email.rpartition("@")
    return name_a == name_b and one_slip_or_same(domain_a, domain_b) and not {domain_a, domain_b} <= MAIL_SERVICES


def linked_pair_differs(customer: Side, member: Side, *, earlier: bool) -> tuple[str, ...]:
    """Why a person should look at a pair that is linked, on its own data: the phone or the email is another
    one, or nothing is the same to go by. What one side leaves blank is no difference, and a misspelt domain is
    none either. ``earlier``: nobody and nothing decided this link by today's rule, so what that rule asks a
    person about (another name or birth month beside the one fact that is the same) counts too. Not whether
    the shop record is active: that is about the record, not about the pair."""

    if misspelt_domain(customer, member):
        member = replace(member, email=customer.email)
    cell, email, mobile, _name = compare(customer, member)
    found = [PHONE_DIFFERS] * (mobile in (NEAR, OTHER)) + [EMAIL_DIFFERS] * (email in (UNCLEAR, OTHER))
    if (email, mobile) == (EMPTY, EMPTY):
        found = [NOTHING_SAME]
    elif earlier and not found:
        plain = {"active": True, "linkable_type": True, "link": NOT_LINKED, "ours": False}
        doubt = _doubt(replace(customer, **plain), replace(member, **plain), cell, email, mobile, ())
        found = [] if doubt is None else [BIRTHDAY_DIFFERS if doubt == OTHER_BIRTHDAY else NAME_DIFFERS]
    return tuple(found)


def _slips(digits: str) -> set[str]:
    """What two numbers share when ``one_slip_or_same`` holds: the number, or it with one digit left out."""

    return {digits, *(digits[:i] + digits[i + 1:] for i in range(len(digits)))}


def _marks(side: Side) -> set[tuple[str, str]]:
    emails = side.emails_in_box | ({side.email} if side.email else set())
    return {("email", email) for email in emails} | {("mobile", part) for digits in side.digits | side.phones for part in _slips(digits)}


def _may_fit(customers: Iterable[Side], members: Iterable[Side]) -> Iterable[tuple[Side, Side]]:
    """The pairs that share an email or have (almost) the same number, in key order: every other pair is
    separate by ``TABLE``. Without it a look at everyone compares millions of pairs."""

    holders: dict[tuple[str, str], list[Side]] = {}
    for member in members:
        for mark in _marks(member):
            holders.setdefault(mark, []).append(member)
    for customer in customers:
        found = {member.key: member for mark in _marks(customer) for member in holders.get(mark, ())}
        for key in sorted(found):
            yield customer, found[key]


def _by_key(sides: Iterable[Side]) -> list[Side]:
    unique = set(sides)
    found = {side.key: side for side in unique}
    if len(found) != len(unique):
        raise ValueError("match_one_record_read_two_ways")
    return [found[key] for key in sorted(found)]


def every_answer(customers: Iterable[Side], members: Iterable[Side], *, answered: Collection[tuple[str, str]] = frozenset()) -> tuple[Answer, ...]:
    """The rule. Give it every record that may fit: a second candidate it is not shown cannot stop a link.
    ``answered``: the (customer key, member key) pairs the owner called NOT SAME or whose link was undone.

    One ``Answer`` per pair that is not separate, in key order, the same for any order of the input, also
    for the pairs beside a link: ``unsettled`` leaves those out for the links that are made."""

    customers, members = _by_key(customers), _by_key(members)
    holders = Counter(email for m in members if m.active for email in m.emails_in_box | ({m.email} if m.email else set()))
    pairs = {}
    for customer, member in _may_fit(customers, members):
        cell, email, mobile, name = compare(customer, member)
        if cell != SEPARATE:
            pairs[customer.key, member.key] = (cell, _doubt(customer, member, cell, email, mobile, answered), email, mobile, name, member.active)
    # An inactive record and a pair the owner answered are no candidates.
    rivals_of_customer, rivals_of_member = {}, {}
    for (c, m), (cell, doubt, *_facts, active) in pairs.items():
        if active and doubt != ALREADY_ANSWERED:
            rivals_of_customer.setdefault(c, []).append((m, cell))
            rivals_of_member.setdefault(m, []).append((c, cell))
    email_of = {customer.key: customer.email for customer in customers}
    was_undone = {side.key for side in (*customers, *members) if side.was_undone}
    codes = {}
    for (c, m), (_cell, doubt, email, mobile, _name, _active) in pairs.items():
        if doubt is None:
            others = [cell for key, cell in rivals_of_customer[c] if key != m] + [cell for key, cell in rivals_of_member[m] if key != c]
            if (email, mobile) == (SAME, SAME):
                others = [cell for cell in others if cell == LINK]  # both facts the same beat a doubt, never a second match
            elif email == SAME and holders[email_of[c]] > 1:
                others.append(LINK)
            doubt = SECOND_CANDIDATE if others or was_undone & {c, m} else None
        codes[c, m] = doubt
    return tuple(Answer(c, m, LINK if codes[c, m] is None else ASK, codes[c, m], email, mobile, name)
                 for (c, m), (_cell, _doubt_code, email, mobile, name, _active) in pairs.items())


def unsettled(answers: Iterable[Answer], links: Iterable[tuple[str, str]]) -> tuple[Answer, ...]:
    """The answers without the doubts that ``links`` settle: the other pairs of a customer or a member that
    is linked now. Give it only links that are made. A doubt beside a sure pair that nobody links yet must
    still be asked (#268 row 102)."""

    links = set(links)
    linked = {key for pair in links for key in pair}
    return tuple(a for a in answers if (a.customer, a.member) in links or not {a.customer, a.member} & linked)


def decide(customers: Iterable[Side], members: Iterable[Side], *, answered: Collection[tuple[str, str]] = frozenset()) -> tuple[Answer, ...]:
    """``every_answer`` when every link it names is made: a doubtful pair beside a link is settled by it."""

    answers = every_answer(customers, members, answered=answered)
    return unsettled(answers, [(a.customer, a.member) for a in answers if a.result == LINK])
