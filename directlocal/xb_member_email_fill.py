"""#268 row 57 (owner INT-AUT268-028): the sign-up's email goes into AutoCount
when the linked member's record there has none, and is taken back when the
link is undone.

A step of the member core (``xb_member_benefits.py``), never a tool of its
own: the member core holds the shared AutoCount write lock, the ``STOP`` file
and the bridge, and calls ``EmailFill``. This module holds the rule (pure
functions), the settings file, the step's own record file and the step.

What it promises:

* An email is written only over a blank (nothing, or only spaces), once per
  customer and member, ever; the AutoCount child checks the blank again.
* An email is taken back only when it is exactly the one written here and an
  undo, void or unlink row proves the link was undone since the run that wrote
  it began. A missing link proves nothing, nor does an older row (the pair was
  linked again before the email). An undo also proves nothing once the pair was
  seen linked after it, or when the sync's ledger was made after it (row 128):
  the link made since may be in a file that was lost. So a lost or replaced file
  takes nothing back; the step says ``email_link_gone`` instead.
* A save is never sent again. An unknown result is settled by reading.
* The email itself is never kept: the record holds a salted fingerprint.

Settings: ``email_fill.json`` in the member core's state folder. No file
means off. They are not keys of the member core's config on purpose: the
removals task reads that config with its own copy of the code and refuses a
key it does not know.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.append(str(_HERE))

import xb_directlocal as dl  # noqa: E402
import xb_member_sync as sync  # noqa: E402

PROFILE = "benefit_e1"  # the AutoCount child's: it can only ever assign EmailAddress
SETTINGS_FILE = "email_fill.json"
SETTINGS_SCHEMA = "xb.directlocal.member_email_fill.settings.v1"
RECORD_FILE = "member_email_fills.sqlite3"
RECORD_VERSION = 1
TOOL = "xb268_member_email_fill"
MODE_OFF, MODE_ATTENDED, MODE_ON = MODES = ("off", "attended", "on")
SAVES_PER_RUN_DEFAULT = 3
SAVES_PER_RUN_MAX = 10
LOOKUP_BATCH = sync.PENDING_LOOKUP_BATCH  # MemberNos in one sync-lookup
LOOKUPS_PER_RUN = 40  # members looked at in one run
# Each "who has this email" question is one more AutoCount login: bounded, so
# many blank members cannot use up the task's 10 minutes.
OWNER_CHECKS_PER_RUN = 10
TAKE_BACKS_PER_RUN = 10  # undone links looked at in one run
UNDO_ALL_MAX = 50  # emails one ``email-undo --all`` takes back
LOOK_AGAIN = timedelta(hours=24)
# As the member core's SHOPIFY_ORDER_WINDOW (pinned equal by a test): member
# removals undoes an upgrade only while the record is untouched since, and an
# order's refund can be read for 60 days.
UPGRADE_WAIT = timedelta(days=60)
MEMBER_TYPES = ("MEMBER", "GUEST")
EMAIL_WIDTH = dl.AUTOCOUNT_FIELD_WIDTHS["email_address"]

# The links whose member may still need the email. Every code the sync links
# with is in one of the two sets (a test reads the sync's source), so a new
# kind of link is never filled before someone decided it.
COVERED_LINK_CODES = frozenset({
    sync.OLDER_MEMBER_LINK_CODE, sync.MATCH_RULE_LINK_CODE, sync.LINK_PAIR_CODE, "memberno_and_created_time_match", "phone_and_name_match",
    "backfill_member_no", "backfill_phone_and_name", "initial_link_member_no", "shopify_phone_and_name_match",
})
# Matched by email, or made with whatever email there was: a blank there now
# means there was none, or staff cleared it.
NOT_COVERED_LINK_CODES = frozenset({sync.XT_CREATED_LINK_CODE, "linked_existing_shopify_customer_by_email"})
CREATED_ORIGINS = frozenset({"created_in_ac2", "created_in_shopify"})

KINDS = ("fill", "take_back")
# #268 row 128: our email is there, the link is not, and nothing on record says
# a person undid it since. Kept, and shown until a person settles it.
LINK_GONE_CODE = "email_link_gone"
SAVE_SKIP_CODES = frozenset({"member_not_found", "type_not_in_scope_now", "changed_since_read", "email_not_blank_now", "email_not_ours_now"})
CHILD_CODES = frozenset({"benefit_email_not_allowed"})
REFUSALS_BEFORE_CLAIM = frozenset({"production_book_not_authorised", "benefit_request_invalid", "benefit_email_not_allowed"})

_STORED_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}\Z")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")
_SALT_RE = re.compile(r"^[0-9a-f]{32}\Z")

Binding = tuple[str, str, str]  # (account book, store GID, shop domain)
Pair, Link = sync.Pair, sync.MemberLink


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Settings:
    mode: str = MODE_OFF
    shop_email_domains: tuple[str, ...] = ()
    birthday_month_metafield: Mapping[str, str] = field(default_factory=dict)
    max_saves_per_run: int = SAVES_PER_RUN_DEFAULT

    def summary(self) -> dict[str, Any]:
        return {"mode": self.mode, "shop_email_domains": len(self.shop_email_domains), "max_saves_per_run": self.max_saves_per_run}


def parse_settings(value: Any) -> Settings:
    """Every key is stated by hand except the cap: a missing shop domain or
    birthday field would quietly switch that check off."""

    def require(ok: bool, key: str) -> None:
        if not ok:
            raise dl.DirectLocalError(f"email_fill_settings_{key}_invalid")
    required = {"schema", "mode", "shop_email_domains", "birthday_month_metafield"}
    require(isinstance(value, dict) and required <= set(value) <= required | {"max_saves_per_run"}, "keys")
    require(value["schema"] == SETTINGS_SCHEMA, "schema")
    require(isinstance(value["mode"], str) and value["mode"] in MODES, "mode")
    try:
        domains = sync._refused_email_domains(value["shop_email_domains"])
    except dl.DirectLocalError:
        domains = None
    require(bool(domains), "shop_email_domains")
    birthday = value["birthday_month_metafield"]
    require(isinstance(birthday, dict) and set(birthday) == {"namespace", "key"}
            and all(isinstance(part, str) and sync.METAFIELD_PART_RE.fullmatch(part) for part in birthday.values()), "birthday_month_metafield")
    saves = value.get("max_saves_per_run", SAVES_PER_RUN_DEFAULT)
    require(type(saves) is int and 1 <= saves <= SAVES_PER_RUN_MAX, "max_saves_per_run")
    return Settings(value["mode"], domains, dict(birthday), saves)


def load_settings(root: str | Path) -> Settings:
    path = Path(root) / SETTINGS_FILE
    if not path.exists():
        return Settings()
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8")) if len(raw) <= 65_536 else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise dl.DirectLocalError("email_fill_settings_unreadable") from None
    return parse_settings(value)


# --------------------------------------------------------------------------
# What is read
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Contact:
    """The customer as Shopify has them now."""

    first_name: str | None
    last_name: str | None
    email: str | None
    birthday_month: str | None

    def __repr__(self) -> str:  # never render customer data
        return "Contact()"


@dataclass(frozen=True)
class EmailRead:
    """One member as the AutoCount child's ``benefit-email-member`` shows it:
    whether the email is blank and its salted fingerprint, never the email."""

    found: bool
    member_type: str | None = None
    is_active: str | None = None
    email_blank: bool | None = None
    email_digest: str | None = None
    last_modified_local: str | None = None
    fields_digest: str | None = None

    def __repr__(self) -> str:
        return "EmailRead()"

    def holds(self, digest: str) -> bool:
        return self.found and self.email_blank is False and self.email_digest == digest


@dataclass(frozen=True)
class Links:
    """The links that count, and the pairs whose undo is on record, each with
    the time of the last one (UTC, as ``dl.ts``). Both come from the member
    core (``BenefitsEngine._email_links``): this module reads no link itself,
    so no email is written on a link the member core does not count (#268 row
    154). ``made_at``: when the sync's ledger was made; a link from before then
    may have been in a ledger that was lost (row 128)."""

    in_use: Mapping[Pair, tuple[Link, ...]]
    undone: Mapping[Pair, str]
    made_at: str = ""

    def __repr__(self) -> str:
        return "Links()"

    @classmethod
    def of(cls, links: Iterable[Link], *undone: Mapping[Pair, str], made_at: str = "") -> "Links":
        in_use: dict[Pair, tuple[Link, ...]] = {}
        for link in links:
            in_use[link.pair] = in_use.get(link.pair, ()) + (link,)
        last: dict[Pair, str] = {}
        for pair, at in (item for pairs in undone for item in pairs.items()):
            last[pair] = max(at, last.get(pair, ""))
        return cls(in_use, last, made_at)


# --------------------------------------------------------------------------
# The rule (pure)
# --------------------------------------------------------------------------

def email_fingerprint(salt: str, email: str) -> str:
    """As ``Get-XbMeEmailDigest`` in the child (a test pins both)."""

    return "sha256:" + hashlib.sha256(f"{salt}:email:{email}".encode("utf-8")).hexdigest()


def email_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip(" "))


def link_code(links: Iterable[Link]) -> str | None:
    """The code that decides for one pair's links, or None when the pair is
    not covered: made with an email choice already, or a kind nobody decided."""

    codes = set()
    for link in links:
        if link.origin in CREATED_ORIGINS or link.code in NOT_COVERED_LINK_CODES:
            return None
        if link.code == sync.CLAIM_LINK_CODE or link.code in COVERED_LINK_CODES:
            codes.add(link.code)
    # The owner's own word on the pair counts before any other link of it.
    return sync.LINK_PAIR_CODE if sync.LINK_PAIR_CODE in codes else min(codes, default=None)


def member_doubt(member: sync.Ac2Member | None) -> str | None:
    if member is None:
        return "email_member_not_found"
    if not email_blank(member.email_address):
        return "email_already_there"
    if (member.is_active or "").strip() != "T":
        return "email_member_inactive"
    if (member.member_type or "").strip() not in MEMBER_TYPES:
        return "email_member_type"
    return None


def online_email_doubt(contact: Contact | None, shop_domains: Iterable[str]) -> str | None:
    if contact is None:
        return "email_customer_not_found"
    email = sync.usable_email(contact.email)
    if email is None or len(email) > EMAIL_WIDTH:
        return "email_online_unusable"
    return "email_online_placeholder" if sync.email_placeholder(email, shop_domains) else None


def person_doubt(contact: Contact, member: sync.Ac2Member) -> str | None:
    """The older-member link's own checks of name words, birthday month and a
    name that is only an initial (``sync.older_member_doubt``; a test holds
    the two equal).
    An unknown month is no doubt: the pair is linked already."""

    typed = sync.shopify_full_name(contact.first_name, contact.last_name)
    shorter, longer = sorted((sync.name_words(typed), sync.name_words(member.name)), key=len)
    if not shorter or not shorter <= longer:
        return "email_name_differs"
    months = sync.known_birthday_month(contact.birthday_month), sync.known_birthday_month(member.dob)
    if None not in months and months[0] != months[1]:
        return "email_birthday_month_differs"
    return None if sync.names_partly_match(typed, member.name) else "email_name_initial_only"


def check_save_payload(payload: Mapping[str, Any]) -> None:
    """The child's own checks, made before the record keeps an intent."""

    def require(ok: bool) -> None:
        if not ok:
            raise dl.DirectLocalError("benefit_email_not_allowed")
    require(set(payload) == {"kind", "member_no", "email", "email_digest", "expected_last_modified_local", "salt"})
    require(payload["kind"] in KINDS and isinstance(payload["member_no"], str) and bool(dl.MEMBER_NO_RE.fullmatch(payload["member_no"])))
    require(all(isinstance(payload[key], str) and bool(pattern.fullmatch(payload[key])) for key, pattern in (
        ("salt", _SALT_RE), ("email_digest", _DIGEST_RE), ("expected_last_modified_local", _STORED_RE))))
    if payload["kind"] == "take_back":
        require(payload["email"] is None)
    else:
        email = payload["email"]
        require(isinstance(email, str) and sync.usable_email(email) == email and len(email) <= EMAIL_WIDTH
                and email_fingerprint(payload["salt"], email) == payload["email_digest"])


# --------------------------------------------------------------------------
# The record file
# --------------------------------------------------------------------------

RECORD_SCHEMA = """
CREATE TABLE meta(
  id INTEGER PRIMARY KEY CHECK (id = 1), tool TEXT NOT NULL CHECK (tool = 'xb268_member_email_fill'),
  autocount_book TEXT NOT NULL, store_gid TEXT NOT NULL, shop_domain TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE pairs(
  customer_gid TEXT NOT NULL, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('open', 'filled', 'taken_back', 'closed')), code TEXT NOT NULL,
  checked_at TEXT, updated_at TEXT NOT NULL, PRIMARY KEY (customer_gid, member_no_key));
CREATE TABLE writes(
  write_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('fill', 'take_back')),
  customer_gid TEXT NOT NULL, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL,
  expected_last_modified_local TEXT NOT NULL, salt TEXT NOT NULL,
  email_digest TEXT NOT NULL CHECK (email_digest GLOB 'sha256:*' AND length(email_digest) = 71),
  state TEXT NOT NULL CHECK (state IN ('INTENT', 'DONE', 'SKIPPED', 'NOT_WRITTEN', 'UNCERTAIN', 'HELD', 'CLOSED')),
  code TEXT, post_last_modified_local TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  deadline_at TEXT NOT NULL, child_pid INTEGER, child_created TEXT,
  FOREIGN KEY (customer_gid, member_no_key) REFERENCES pairs(customer_gid, member_no_key),
  CHECK (state <> 'DONE' OR post_last_modified_local IS NOT NULL));
CREATE UNIQUE INDEX one_fill_per_pair ON writes(customer_gid, member_no_key)
  WHERE kind = 'fill' AND state NOT IN ('SKIPPED', 'NOT_WRITTEN');
CREATE TABLE releases(
  write_id TEXT PRIMARY KEY REFERENCES writes(write_id),
  finding TEXT NOT NULL CHECK (finding IN ('as_intended', 'not_as_intended')), run_id TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TRIGGER meta_immutable BEFORE UPDATE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER meta_no_delete BEFORE DELETE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER pairs_no_delete BEFORE DELETE ON pairs BEGIN SELECT RAISE(ABORT, 'pair_immutable'); END;
CREATE TRIGGER pairs_binding_immutable BEFORE UPDATE OF customer_gid, member_no, member_no_key ON pairs
  BEGIN SELECT RAISE(ABORT, 'pair_immutable'); END;
CREATE TRIGGER pairs_transition BEFORE UPDATE OF state ON pairs
  WHEN NOT (NEW.state = OLD.state OR OLD.state = 'open' OR (OLD.state = 'filled' AND NEW.state IN ('taken_back', 'closed')))
  BEGIN SELECT RAISE(ABORT, 'pair_transition_invalid'); END;
CREATE TRIGGER writes_no_delete BEFORE DELETE ON writes BEGIN SELECT RAISE(ABORT, 'write_immutable'); END;
CREATE TRIGGER writes_binding_immutable BEFORE UPDATE OF write_id, run_id, kind, customer_gid, member_no, member_no_key,
  expected_last_modified_local, salt, email_digest, created_at, deadline_at ON writes
  BEGIN SELECT RAISE(ABORT, 'write_immutable'); END;
CREATE TRIGGER writes_transition BEFORE UPDATE OF state ON writes
  WHEN NOT ((OLD.state = 'INTENT' AND NEW.state IN ('DONE', 'SKIPPED', 'NOT_WRITTEN', 'UNCERTAIN', 'HELD'))
         OR (OLD.state = 'UNCERTAIN' AND NEW.state IN ('DONE', 'NOT_WRITTEN', 'HELD', 'CLOSED')))
  BEGIN SELECT RAISE(ABORT, 'write_transition_invalid'); END;
CREATE TRIGGER releases_held_only BEFORE INSERT ON releases
  WHEN NOT EXISTS (SELECT 1 FROM writes w WHERE w.write_id = NEW.write_id AND w.state = 'HELD')
  BEGIN SELECT RAISE(ABORT, 'release_not_held'); END;
CREATE TRIGGER releases_immutable BEFORE UPDATE ON releases BEGIN SELECT RAISE(ABORT, 'release_immutable'); END;
CREATE TRIGGER releases_no_delete BEFORE DELETE ON releases BEGIN SELECT RAISE(ABORT, 'release_immutable'); END;
"""
_UNRELEASED = "state = 'HELD' AND write_id NOT IN (SELECT write_id FROM releases)"
_OPEN = "state IN ('INTENT', 'UNCERTAIN')"


class EmailRecord:
    """What was written, for whom, and how it ended. Used only while the
    member core's own ledger lock is held (a digest reads it read-only)."""

    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], datetime]):
        self.conn = conn
        self.clock = clock

    @classmethod
    def open(cls, root: str | Path, binding: Binding, *, clock: Callable[[], datetime] = dl.utc_now, create: bool = False,
             read_only: bool = False) -> "EmailRecord | None":
        """None when there is no record and ``create`` is not asked."""

        path = Path(root) / RECORD_FILE
        if not path.exists() and not create:
            return None
        conn = None
        try:
            if read_only:
                conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
                conn.execute("PRAGMA query_only=ON")
            else:
                conn = sqlite3.connect(path, isolation_level=None, timeout=5)
            conn.row_factory = sqlite3.Row
            record = cls(conn, clock)
            if not read_only:
                # recursive_triggers: an INSERT OR REPLACE meets the no-delete triggers.
                for pragma in ("synchronous=FULL", "foreign_keys=ON", "trusted_schema=OFF", "recursive_triggers=ON"):
                    conn.execute(f"PRAGMA {pragma}")
                if create and conn.execute("PRAGMA user_version").fetchone()[0] == 0 and not conn.execute("SELECT 1 FROM sqlite_master").fetchone():
                    record._create(binding)
            if conn.execute("PRAGMA user_version").fetchone()[0] != RECORD_VERSION:
                raise dl.DirectLocalError("email_fill_record_not_recognised")
            meta = conn.execute("SELECT tool, autocount_book, store_gid, shop_domain FROM meta WHERE id = 1").fetchone()
            if meta is None or tuple(meta) != (TOOL, *binding):
                raise dl.DirectLocalError("email_fill_record_binding_mismatch")
            return record
        except sqlite3.Error:
            if conn is not None:
                conn.close()
            raise dl.DirectLocalError("email_fill_record_unreadable") from None
        except BaseException:
            if conn is not None:
                conn.close()
            raise

    def _create(self, binding: Binding) -> None:
        with self.tx() as conn:
            for statement in dl._split_sql(RECORD_SCHEMA):
                conn.execute(statement)
            conn.execute("INSERT INTO meta(id, tool, autocount_book, store_gid, shop_domain, created_at) VALUES (1, ?, ?, ?, ?, ?)",
                         (TOOL, *binding, self.stamp()))
            conn.execute(f"PRAGMA user_version={RECORD_VERSION}")

    def close(self) -> None:
        self.conn.close()

    def stamp(self) -> str:
        return dl.ts(self.clock())

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def pairs(self) -> dict[Pair, sqlite3.Row]:
        return {(row["customer_gid"], row["member_no_key"]): row for row in self.conn.execute("SELECT * FROM pairs ORDER BY rowid")}

    def set_pair(self, pair: Pair, member_no: str, state: str, code: str, *, checked: bool = True, conn: sqlite3.Connection | None = None) -> None:
        """``checked`` False: due again on the next run. A filled pair is never
        due; its ``checked_at`` is the last time it was seen linked after an
        undo (``note_link``)."""

        now = self.stamp()
        statement = ("INSERT INTO pairs(customer_gid, member_no, member_no_key, state, code, checked_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                     "ON CONFLICT(customer_gid, member_no_key) DO UPDATE SET state = excluded.state, code = excluded.code, "
                     "checked_at = excluded.checked_at, updated_at = excluded.updated_at")
        values = (pair[0], member_no, pair[1], state, code, now if checked and state != "filled" else None, now)
        if conn is not None:
            conn.execute(statement, values)
        else:
            with self.tx() as own:
                own.execute(statement, values)

    def note_link(self, pair: Pair, code: str, *, seen_at: str | None = None) -> None:
        """#268 row 128, a filled pair: seen linked at ``seen_at``, or not
        linked any more (``LINK_GONE_CODE``)."""

        with self.tx() as conn:
            conn.execute("UPDATE pairs SET code = ?, checked_at = COALESCE(?, checked_at), updated_at = ? WHERE customer_gid = ? AND member_no_key = ? "
                         "AND state = 'filled'", (code, seen_at, self.stamp(), *pair))

    def open_writes(self) -> list[sqlite3.Row]:
        return self.conn.execute(f"SELECT * FROM writes WHERE {_OPEN} ORDER BY rowid").fetchall()

    def held_writes(self) -> list[sqlite3.Row]:
        return self.conn.execute(f"SELECT * FROM writes WHERE {_UNRELEASED} ORDER BY rowid").fetchall()

    def landed_fill(self, pair: Pair) -> sqlite3.Row:
        """The one save that put this pair's email there."""

        return self.conn.execute("SELECT * FROM writes WHERE customer_gid = ? AND member_no_key = ? AND kind = 'fill' "
                                 "AND state IN ('DONE', 'HELD') ORDER BY rowid DESC LIMIT 1", pair).fetchone()

    def add_intent(self, *, run_id: str, pair: Pair, payload: Mapping[str, Any], deadline: datetime) -> sqlite3.Row:
        write_id, now = f"write-{uuid.uuid4().hex}", self.stamp()
        with self.tx() as conn:
            if payload["kind"] == "fill":
                self.set_pair(pair, payload["member_no"], "open", "email_save_sent", conn=conn)
            conn.execute(
                "INSERT INTO writes(write_id, run_id, kind, customer_gid, member_no, member_no_key, expected_last_modified_local, salt, email_digest, "
                "state, created_at, updated_at, deadline_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'INTENT', ?, ?, ?)",
                (write_id, run_id, payload["kind"], pair[0], payload["member_no"], pair[1], payload["expected_last_modified_local"],
                 payload["salt"], payload["email_digest"], now, now, dl.ts(deadline)))
        return self.conn.execute("SELECT * FROM writes WHERE write_id = ?", (write_id,)).fetchone()

    def set_child(self, write_id: str, pid: int, created: str | None) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE writes SET child_pid = ?, child_created = ? WHERE write_id = ?", (pid, created, write_id))

    # The pair's state once a save ended this way (SKIPPED, UNCERTAIN, HELD:
    # the pair stays as it is).
    _AFTER = {("fill", "DONE"): "filled", ("fill", "NOT_WRITTEN"): "open", ("fill", "CLOSED"): "closed",
              ("take_back", "DONE"): "taken_back", ("take_back", "NOT_WRITTEN"): "filled", ("take_back", "CLOSED"): "closed"}

    def finish(self, write: sqlite3.Row, state: str, code: str | None, post: str | None = None) -> None:
        """The write's end and the pair's new state, in one transaction."""

        pair = write["customer_gid"], write["member_no_key"]
        with self.tx() as conn:
            conn.execute("UPDATE writes SET state = ?, code = ?, post_last_modified_local = ?, updated_at = ? WHERE write_id = ?",
                         (state, code, post if state == "DONE" else None, self.stamp(), write["write_id"]))
            after = self._AFTER.get((write["kind"], state))
            if after is not None:
                self.set_pair(pair, write["member_no"], after, code or f"email_{after}", conn=conn)
            elif state == "SKIPPED" and write["kind"] == "fill":  # tried again next run; one NOT_WRITTEN waits a day,
                # so a save that keeps failing cannot hold up the upgrades of every second run
                self.set_pair(pair, write["member_no"], "open", code or "skipped", checked=False, conn=conn)

    def release(self, write: sqlite3.Row, finding: str, pair_state: str, run_id: str) -> None:
        with self.tx() as conn:
            conn.execute("INSERT INTO releases(write_id, finding, run_id, created_at) VALUES (?, ?, ?, ?)",
                         (write["write_id"], finding, run_id, self.stamp()))
            self.set_pair((write["customer_gid"], write["member_no_key"]), write["member_no"], pair_state, "email_write_released", conn=conn)

    def totals(self) -> dict[str, Any]:
        states = Counter(row[0] for row in self.conn.execute("SELECT state FROM pairs"))
        gone = self.conn.execute("SELECT COUNT(*) FROM pairs WHERE state = 'filled' AND code = ?", (LINK_GONE_CODE,)).fetchone()[0]
        return {"pairs": dict(sorted(states.items())), "link_gone": gone, "uncertain_writes": len(self.open_writes()), "held_writes": len(self.held_writes())}


def released_state(write: sqlite3.Row, finding: str) -> str:
    """The pair's state once a held write is released with this finding."""

    if finding != "as_intended":
        return "closed"
    return "filled" if write["kind"] == "fill" else "taken_back"


def shows_intended(write: sqlite3.Row, read: EmailRead) -> bool:
    return read.holds(write["email_digest"]) if write["kind"] == "fill" else read.found and read.email_blank is True


# --------------------------------------------------------------------------
# The step
# --------------------------------------------------------------------------

class RunEnds(Exception):
    """The run ends here: a save's result is unknown, or it went wrong."""


@dataclass
class StepContext:
    """What the member core lends the step."""

    root: Path
    settings: Settings
    record: EmailRecord | None  # None: a dry run with nothing recorded yet
    ac2: Any  # lookup, email_member, email_save
    contact: Callable[[str], Contact | None]
    load_links: Callable[[], Links]
    conflicts: Callable[[Pair], bool]
    run_started: Callable[[str], str | None]  # when a run of the member core began
    recent_upgrades: frozenset[str]  # MemberNo keys
    ref: Callable[[str], str]  # a customer's keyed ref
    summary: Any  # the run's count, alert and stopped
    stop: Callable[[], bool]
    writer_probe: Callable[[int, str | None], str]
    now: Callable[[], datetime]
    new_salt: Callable[[], str]
    run_id: str
    write_deadline_seconds: int
    apply: bool = True
    named: bool = False  # one pair named by a person: show its ref with every code


class EmailFill:
    """One bounded pass: ``settle``, then ``take_back`` and ``fill``."""

    def __init__(self, context: StepContext):
        self.c = context
        self.saves = 0
        self.owner_checks = 0
        # True while a save may have landed without its result on record.
        self.unsettled = False

    @cached_property
    def links(self) -> Links:
        self.links_read_at = dl.ts(self.c.now())  # before the read: an undo made since is newer, or shows in it
        return self.c.load_links()

    # -- 1. saves with an unknown result (read only) -----------------------------
    def settle(self) -> None:
        for write in self.c.record.open_writes() if self.c.record is not None else ():
            self.unsettled = True
            deadline = dl.parse_ts(write["deadline_at"]) + timedelta(seconds=dl.WRITER_GRACE_SECONDS)
            if self.c.now() < deadline or (
                    write["child_pid"] is not None and self.c.writer_probe(write["child_pid"], write["child_created"]) != "exited"):
                self._end("writer_may_be_live", "email_write_uncertain", write)
            if write["state"] == "INTENT":
                self.c.record.finish(write, "UNCERTAIN", "parent_interrupted")
            state, code, post = self._settled(write)
            self.c.record.finish(write, state, code, post)
            self._count(code, write)
            if state == "HELD":
                self._end(f"held:{code}", "email_write_held", write)
            self.unsettled = False

    def _settled(self, write: sqlite3.Row) -> tuple[str, str, str | None]:
        """What reading the member says about a save that was never answered."""

        claim = self.c.root / "claims" / ("fence-" + write["write_id"].removeprefix("write-") + ".claim")
        if not claim.exists():
            return "NOT_WRITTEN", "email_resolved_no_claim", None
        read = self.c.ac2.email_member(write["member_no"], write["salt"])
        if self._child_note(claim.with_suffix(".outcome"), "outbound_queue_changed") is True:
            return "HELD", "email_resolved_outbound_queue_changed", None
        if not read.found:
            return "HELD", "email_resolved_member_missing", None
        before = self._child_note(claim, "before_digest")
        ours = read.holds(write["email_digest"])
        if not ours and not read.email_blank:
            return "CLOSED", "email_resolved_other_email", None
        if ours == (write["kind"] == "fill"):  # the record shows what the save meant
            if read.fields_digest != before or not _STORED_RE.fullmatch(read.last_modified_local or ""):
                return "HELD", "email_resolved_fields_changed", None
            return "DONE", "email_resolved_saved", read.last_modified_local
        if write["kind"] == "take_back" or read.last_modified_local == write["expected_last_modified_local"]:
            return "NOT_WRITTEN", "email_resolved_not_written", None
        return "CLOSED", "email_resolved_blank_changed_since", None

    @staticmethod
    def _child_note(path: Path, key: str) -> Any:
        try:
            return json.loads(path.read_text(encoding="ascii")).get(key)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError, RecursionError):
            return None

    # -- 2. emails of undone links -------------------------------------------------
    def take_back_undone(self) -> None:
        filled = [(pair, row) for pair, row in self._pairs().items() if row["state"] == "filled"]
        if not filled or self._stopped():
            return
        undone = []
        for pair, row in filled:
            at, since = self.links.undone.get(pair), self._undo_counts_from(pair, row)
            if pair in self.links.in_use:
                if row["code"] == LINK_GONE_CODE or (at is not None and at >= since):  # linked again after the undo
                    self.c.record.note_link(pair, "email_filled", seen_at=self.links_read_at)
            elif at is not None and at >= max(since, self.links.made_at):
                undone.append(row)
            elif row["code"] != LINK_GONE_CODE:  # said once with its ref; the totals show it every day until it is settled
                self.c.record.note_link(pair, LINK_GONE_CODE)
                self.c.summary.alert(LINK_GONE_CODE, self.c.ref(pair[0]), row["member_no"])
        for row in undone[:TAKE_BACKS_PER_RUN]:
            self.take_back(row)

    def _undo_counts_from(self, pair: Pair, row: sqlite3.Row) -> str:
        """An undo of this pair from before this moment (UTC, as ``dl.ts``)
        was followed by another link, so it proves nothing. Row 128: the last
        time the pair was seen linked after an undo. Row 76: else the start of
        the run that wrote the email. That run read the links after it began,
        so an older undo was over by then; one made while the email was being
        saved is not older. A run no longer on record: from the save."""

        if row["checked_at"] is not None:
            return row["checked_at"]
        fill = self.c.record.landed_fill(pair)
        return self.c.run_started(fill["run_id"]) or fill["created_at"]

    def take_back(self, row: sqlite3.Row) -> None:
        """Only an email that is still exactly the one written here."""

        if self._capped() or self._stopped():
            return
        pair = row["customer_gid"], row["member_no_key"]
        fill = self.c.record.landed_fill(pair)
        read = self.c.ac2.email_member(fill["member_no"], fill["salt"])
        if not read.holds(fill["email_digest"]):
            code = ("email_member_not_found" if not read.found else "email_already_gone" if read.email_blank else "email_changed_by_staff")
            self._mark(pair, row["member_no"], "closed", code)
            return
        if not self.c.apply:
            self._count("would_take_back_email", row)
            return
        self._save(pair, {"kind": "take_back", "member_no": fill["member_no"], "email": None, "email_digest": fill["email_digest"],
                          "expected_last_modified_local": read.last_modified_local, "salt": fill["salt"]}, "email_taken_back")

    # -- 3. blank members ------------------------------------------------------------
    def fill(self, *, limit: int = LOOKUPS_PER_RUN, only: Pair | None = None) -> None:
        if self._stopped():
            return
        due = self._due(only)
        for start in range(0, min(len(due), limit), LOOKUP_BATCH):
            batch = due[start:min(start + LOOKUP_BATCH, limit)]
            found: dict[str, list[sync.Ac2Member]] = {}
            for member in self.c.ac2.lookup(None, [link.member_no for link, _ in batch]):
                found.setdefault(sync.member_no_key(member.member_no), []).append(member)
            for link, code in batch:
                self._consider(link, code, found.get(link.pair[1], []))
        if len(due) > limit:
            self.c.summary.count("email_more_to_look_at")

    def _due(self, only: Pair | None) -> list[tuple[Link, str]]:
        """The pairs to look at now: never looked at first, then the longest
        ago; a pair that was filled, taken back or closed is left alone."""

        known, due = self._pairs(), []
        for pair, links in self.links.in_use.items():
            if only is not None and pair != only:
                continue
            row, code = known.get(pair), link_code(links)
            if code is None:
                if only is not None or not self.c.apply:
                    self._count("email_link_not_covered", links[0])
                elif any(link.origin not in CREATED_ORIGINS and link.code not in NOT_COVERED_LINK_CODES for link in links):
                    self._count("email_link_code_unknown", links[0])
                continue
            looked = None if row is None else row["checked_at"]
            if only is None and looked is not None and self.c.now() - dl.parse_ts(looked) < LOOK_AGAIN:
                continue
            if row is not None and row["state"] != "open":
                if row["state"] == "taken_back":
                    self._mark(pair, row["member_no"], "taken_back", "email_taken_back_before")
                elif only is not None:
                    self._count(f"email_pair_{row['state']}", links[0])
            elif self.c.conflicts(pair):
                self._count("email_link_conflict", links[0])
            elif not dl.MEMBER_NO_RE.fullmatch(links[0].member_no):
                self._mark(pair, links[0].member_no, "open", "email_member_no_unsupported")
            else:
                due.append((looked or "", links[0].created_at, pair, links[0], code))
        return [(link, code) for _, _, _, link, code in sorted(due, key=lambda item: item[:3])]

    def _consider(self, link: Link, code: str, found: Sequence[sync.Ac2Member]) -> None:
        pair, member = link.pair, found[0] if len(found) == 1 else None
        doubt = member_doubt(member)
        if doubt == "email_already_there" and self._ours_for_another_customer(pair, member.email_address):
            doubt = "email_waits_for_take_back"
        if doubt is not None:
            self._mark(pair, link.member_no, "closed" if doubt == "email_already_there" else "open", doubt)
            return
        if self._capped() or self._stopped():
            return
        if pair[1] in self.c.recent_upgrades:
            self._mark(pair, link.member_no, "open", "email_waits_for_refund_window")
            return
        contact = self.c.contact(pair[0])
        doubt = online_email_doubt(contact, self.c.settings.shop_email_domains)
        if doubt is None and code != sync.LINK_PAIR_CODE:
            doubt = person_doubt(contact, member)
        if doubt is not None:
            self._mark(pair, link.member_no, "open", doubt)
            return
        if self.c.apply and self.owner_checks >= OWNER_CHECKS_PER_RUN:
            self.c.summary.count("email_owner_checks_capped")
            return
        self.owner_checks += 1
        email = sync.usable_email(contact.email)
        if any(sync.member_no_key(other.member_no) != pair[1] for other in self.c.ac2.lookup(None, [], email=email)):
            self._mark(pair, link.member_no, "open", "email_on_another_member")
            return
        if not self.c.apply:
            self._count("would_fill_email", link)
            return
        salt = self.c.new_salt()
        read = self.c.ac2.email_member(link.member_no, salt)
        if not (read.found and read.email_blank and read.is_active == "T" and read.member_type in MEMBER_TYPES
                and _STORED_RE.fullmatch(read.last_modified_local or "")):
            self._mark(pair, link.member_no, "open", "changed_since_read", checked=False)
            return
        self._save(pair, {"kind": "fill", "member_no": link.member_no, "email": email, "email_digest": email_fingerprint(salt, email),
                          "expected_last_modified_local": read.last_modified_local, "salt": salt}, "email_filled")

    def _ours_for_another_customer(self, pair: Pair, email: str) -> bool:
        """The email on this member is one this tool wrote for another
        customer (a wrong link since put right) and has not taken back yet."""

        for other, row in self._pairs().items():
            if other[1] == pair[1] and row["state"] == "filled":
                fill = self.c.record.landed_fill(other)
                if email_fingerprint(fill["salt"], email) == fill["email_digest"]:
                    return True
        return False

    # -- the one save ------------------------------------------------------------------
    def _save(self, pair: Pair, payload: dict[str, Any], done_code: str) -> None:
        if self._stopped():  # the last look before the save
            return
        check_save_payload(payload)
        deadline = (self.c.now() + timedelta(seconds=self.c.write_deadline_seconds)).replace(microsecond=0)
        write = self.c.record.add_intent(run_id=self.c.run_id, pair=pair, payload=payload, deadline=deadline)
        self.unsettled = True
        write_id = write["write_id"]
        try:
            outcome = self.c.ac2.email_save(payload, move_id=write_id, deadline=dl.parse_ts(write["deadline_at"]),
                                            on_started=lambda pid, created: self.c.record.set_child(write_id, pid, created))
            state, code, post = outcome.state, outcome.code, outcome.post_last_modified_local
        except Exception:  # noqa: BLE001 - never sent again: the child may have saved
            state, code, post = "UNCERTAIN", "save_call_failed", None
        self.c.record.finish(write, state, code, post)
        if state in ("UNCERTAIN", "HELD"):
            self._end(f"{state.lower()}:{code}", f"email_write_{state.lower()}", write)
        self.unsettled = False
        if state == "DONE":
            self.saves += 1
        self._count(done_code if state == "DONE" else code or "email_not_written", write)

    # -- helpers ------------------------------------------------------------------------
    def _pairs(self) -> dict[Pair, sqlite3.Row]:
        return {} if self.c.record is None else self.c.record.pairs()

    def _count(self, code: str, row: Any) -> None:
        gid, member_no = (row.customer_gid, row.member_no) if isinstance(row, Link) else (row["customer_gid"], row["member_no"])
        self._note(code, gid, member_no)

    def _note(self, code: str, gid: str, member_no: str) -> None:
        """A dry run over every link shows refs only for what it would write."""

        if self.c.apply or self.c.named or code.startswith("would_"):
            self.c.summary.count(code, self.c.ref(gid), member_no)
        else:
            self.c.summary.count(code)

    def _mark(self, pair: Pair, member_no: str, state: str, code: str, *, checked: bool = True) -> None:
        """Count why, and (not in a dry run) keep when it was looked at."""

        self._note(code, pair[0], member_no)
        if self.c.apply:
            self.c.record.set_pair(pair, member_no, state, code, checked=checked)

    def _capped(self) -> bool:
        if self.saves < self.c.settings.max_saves_per_run:
            return False
        self.c.summary.counts.setdefault("email_save_cap_reached", 1)
        return True

    def _stopped(self) -> bool:
        if not (self.c.apply and self.c.stop()):
            return False
        self.c.summary.stopped = "stop_file_present"
        return True

    def _end(self, stopped: str, alert: str, write: sqlite3.Row) -> None:
        self.c.summary.stopped = stopped
        self.c.summary.alert(alert, self.c.ref(write["customer_gid"]), write["member_no"])
        raise RunEnds()
