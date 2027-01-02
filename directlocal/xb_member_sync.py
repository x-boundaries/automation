"""#155 phase 1: two-way member CREATE sync between Shopify and AutoCount 2.

Scope (Owner decisions, #155 build step 2)
------------------------------------------
* Shopify -> AC2: a Shopify customer who registers as a member (tag
  ``member-mg``, registration instant at or after ``shopify_cutover_utc``)
  becomes an AutoCount member. MemberNo is the phone number in digits
  (Singapore ``65`` + 8 digits; a foreign number keeps its country code; a
  Singapore 8-digit number starting 3/6/8/9 gets ``65``). Without a usable
  phone the member gets AutoCount's own ``GetNextMemberNo`` number (test book only;
  go-live R8: never on the live book). MemberType ``REGISTERED`` (live: ``GUEST``), ExpiryDate NULL, DOB ``2000-MM-01``
  from the configured birthday-month metafield (NULL when absent), IsActive
  ``T``. The Shopify expiry metafield is ignored.
* AC2 -> Shopify: a member created in AutoCount (for example at the till)
  reaches HQ ``dbo.ChangeLog`` as an insert (``TableName = 'Member'``,
  ``ChangeType = 'I'``, XML in ``Content``). Rows are read by an ``ID``
  watermark kept in the sync ledger, re-reading a small overlap below it
  (gaps tolerated; a replay is a no-op; an unparseable row or a numbering
  reset stops with an alert). Before creating, the Shopify customer is looked
  up by phone, and only customers whose own phone matches count: found ->
  link, never a duplicate.
  ``customerCreate`` is sent only when ``shopify_create_enabled`` is true.
  ChangeLog reads are off until ``changelog_xml_column`` is set (Owner Q4).
* No review queue. Same phone + the same name links, where the same name
  means every word of the shorter full name is a word of the longer one
  (Owner Q1, ``full_name_matches``); same phone + another name creates
  ``phone + name letters`` (fits nvarchar(20), a digit 2-9 when taken); no
  phone uses ``GetNextMemberNo``; email never links Shopify -> AC2. In AC2 ->
  Shopify (BF2a), a Shopify customer holding the phone under another name is
  a different person: the member is held for a person (never a second
  customer). Every link, skip and fallback is counted in the run summary
  (counts and keyed refs only).
* #155 slice BF1 (owner, 11 and 12 Nov 2026), one-off and attended:
  ``backfill-registrations`` brings older ``member-mg`` sign-ups (before the
  cutover) into AC2 (link, or a create through the same write-once child;
  doubtful cases held for a person), dry run by default, ``--apply`` only with
  ``backfill_registrations_enabled``; ``coverage`` is a read-only count of
  who is linked and who is not. Neither changes ``run``.
* #155 slice BF2a (owner, 11 and 12 Nov 2026; G0 BF2 design), one-off and
  attended: ``backfill-members`` links every in-scope AutoCount member to a
  Shopify customer (by phone, then by email; the two-word name rule) or
  creates one, only with a usable email and only when no Shopify customer
  holds that phone or email; doubtful cases are held for a person. Dry run
  by default; ``--apply`` only with ``backfill_members_enabled`` AND
  ``shopify_create_enabled``. A member whose AutoCount Note holds
  ``XB-NO-SHOPIFY`` is never created (read only as a 0/1 flag). The live
  AC2 -> Shopify path (S6) uses the same create rules: the "separate
  customer without the phone" path is gone (held), phone-only members are
  not created, and email-only members are linked or created by email.
* #268 AC member import, PR-B (G0 design 3-5, I3): ``void-import-link``
  records, in the sidecar ``link_voids.sqlite3`` beside the ledger, that a
  customer the import created was deleted by the owner (undo). Only after
  ``link-void-readers-ready`` (the VM step once every reader runs this
  code), only for an import link, and only when Shopify answers that the
  customer no longer exists. Every reader (this sync, the digest, coverage,
  the undo report, the tags tool, the member core and the probe) then treats
  the member as unlinked, so a later sign-up or import pass may link or
  create again; that new link is kept in the same sidecar (the ``links``
  table keeps one row per MemberNo and is never changed). No sidecar: no
  voids, and every reader works exactly as before.
* Loop prevention both ways through the ledger mapping (customer GID <->
  MemberNo, both unique): a member this sync created in AC2 never comes back
  to Shopify as new, and a customer it created in Shopify never goes back to
  AC2.

Safety
------
* Go-live (G0 go-live design R1-R8, Owner SCOPE-CONFIRMED 29 Oct 2026): the
  test book ``AED_TESTINGAPI`` and the production book ``AED_XBOUNDARIES``
  are the only books, compared exactly. The production book is admitted for
  this sync only: in the PowerShell bridge only ``sync-lookup``,
  ``sync-changelog`` and ``write-once`` with profile ``sync_p1``; here no
  create without a usable phone (no ``GetNextMemberNo``), and the AutoCount
  login only through the sync's own Credential Manager entry, in the login
  mode the live config states (``ac2_login_mode``: ``owner_shared`` or
  ``dedicated`` with its refused user IDs). The Core, owner console and E7
  scripts stay test-book only.
* Every write switch defaults OFF; at most ``max_writes_per_run`` (<= 5)
  writes per run across both directions; unknown config keys are refused.
* A write is recorded (INTENT) before it starts. A crash, timeout or unclear
  result is never retried blindly: the next run only looks the record up and
  links it when found.
* The ledger (``member_sync.sqlite3`` in a private state root) keeps GIDs,
  MemberNos, watermarks, codes and salted digests. Output carries counts and
  keyed references (``c-``/``m-``), never a name, phone, email or MemberNo.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import time
import unicodedata
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import cached_property
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Iterator, Mapping

_HERE = Path(__file__).resolve().parent
# Appended, never prepended (same rule as the Core): nothing here may shadow a
# standard-library module.
if str(_HERE) not in sys.path:
    sys.path.append(str(_HERE))

import xb_directlocal as dl  # noqa: E402
import xb_member_match as member_match  # noqa: E402
import xb_shopify_direct as direct  # noqa: E402

CONFIG_SCHEMA = "xb.directlocal.member_sync.config.v1"
SUMMARY_SCHEMA = "xb.directlocal.member_sync.run.v1"
LEDGER_FILE = "member_sync.sqlite3"
# v2 (2026-10-22, G2 B2 and fact 7): writes.intent_digest and changelog_seen,
# added to a v1 ledger in one transaction (additive; nothing else changes).
# v3 (go-live R2): a fresh ledger may hold the production book. SQLite cannot
# change a table CHECK in place, so v2 -> v3 is a version bump only: an older
# ledger is always a test-book ledger and keeps its old CHECK.
SCHEMA_VERSION = 3

TEST_BOOK = "AED_TESTINGAPI"
LIVE_BOOK = "AED_XBOUNDARIES"
AUTHORISED_BOOKS = frozenset({TEST_BOOK, LIVE_BOOK})
# Go-live V9 (Owner): on the live book the sync logs in only with the
# AutoCount user read from this Credential Manager target.
LIVE_CREDENTIAL_TARGET = "XB-AC2-MemberSync"
# G2 #281 LATER-3: the test book has its own target, so the live sync user is
# never used against the test book (and the S6 probe never needs it there).
TEST_CREDENTIAL_TARGET = "XB-AC2-MemberSync-Test"
AC2_USER_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# Owner decision 30 Oct 2026 ("Use my login"): which AutoCount user that
# target holds. ``owner_shared``: the Owner's own user, shared with the
# Owner's all-day session on the VM (no refused user IDs). ``dedicated``: a
# separate sync user, with the Owner's ID in ``ac2_refused_user_ids``. The
# live config must state one; there is no default.
AC2_LOGIN_MODES = ("owner_shared", "dedicated")
MAX_WRITES_PER_RUN_LIMIT = 5
MEMBER_NO_WIDTH = 20  # AutoCount Member.MemberNo nvarchar(20)
SGT = timezone(timedelta(hours=8))
REGISTRATION_TAG = "member-mg"
SHOPIFY_PAGE_SIZE = 50
SHOPIFY_WATERMARK_MARGIN_SECONDS = 900  # search-index lag overlap, as in the Core
REGISTRATION_WAIT_MAX_CHECKS = 5  # Forms writes start_date ~3 s after the tag
# #155 P1 (G0 r2): with immediate_create_enabled, runs are also started by the
# sign-up probe, so the two bounded holds (the sign-up time hold and the AC2
# held_for_sign_up / stuck hold) are wall-clock: today's 5 checks at the
# 15-minute schedule, i.e. the first hold plus 4 intervals. With the switch
# off they stay run counts, exactly as before.
SCHEDULE_MINUTES = 15
REGISTRATION_WAIT = timedelta(minutes=(REGISTRATION_WAIT_MAX_CHECKS - 1) * SCHEDULE_MINUTES)
HOLD_SINCE_PREFIX = "hold_since:"  # watermarks rows: first hold time per held item
CAP_ALERT_MARK = "create_rate_capped_alerted_at"  # once per hour (owner D5)
CAP_ALERT_INTERVAL = timedelta(hours=1)
# Owner D1 (4 Nov 2026): all hours. A window is either this word or
# "HH:MM-HH:MM" (Asia/Singapore, start included, end excluded; a start after
# the end runs over midnight; start == end is refused, use all_day).
ALL_DAY = "all_day"
CREATE_WINDOW_RE = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]-(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
LOOKUP_MAX_ROWS = 50
PENDING_LOOKUP_BATCH = 20
# Round 6: after a sync create, re-check for a later staff-made member of
# the same person for this long (bounded lookups per run).
DUPLICATE_WATCH_DAYS = 7
DUPLICATE_WATCH_PER_RUN = 10
LOCAL_TIME_RE = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
MEMBER_TYPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,19}$")
# Round 7: AC2 Member.CreatedTime as the bridge sends it
# (CONVERT(varchar(23), CreatedTime, 126); style 126 drops a zero fraction).
AC2_CREATED_TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,3})?$")
# #268 row 130: the day alone, as the whole member list gives it.
AC2_CREATED_DAY_RE = re.compile(r"^[12][0-9]{3}-[0-9]{2}-[0-9]{2}\Z")
# Round 7c: watermarks of the one-off initial link. Shopify -> AC2 waits
# until an applied pass has read every pre-cutover customer.
INITIAL_LINK_DONE_MARK = "initial_link_completed_at"
INITIAL_LINK_CURSORS = {True: "initial_link_updated_at", False: "initial_link_dry_run_updated_at"}
INITIAL_LINK_FIRST_FLOOR = "2000-01-01T00:00:00Z"  # before any Shopify customer: a new pass reads all of them
INITIAL_LINK_BATCH = PENDING_LOOKUP_BATCH // 2  # two MemberNo forms per customer
# Watermarks-table key of the ChangeLog overlap the last run used (G2 H3).
OVERLAP_MARK = "ac2_changelog_overlap"
IDENTIFIER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _:-]{0,39}$")
METAFIELD_PART_RE = re.compile(r"^[a-z0-9_]{1,64}$")
METAFIELD_TYPES = frozenset({"number_integer", "single_line_text_field"})
CREDENTIAL_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,127}$")
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_SG_LOCAL_RE = re.compile(r"^[3689][0-9]{7}$")
_PHONE_SEPARATORS_RE = re.compile(r"[\s().-]")
_MONTHS = {name: index for index, names in enumerate(
    (("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
     ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december")),
    start=1) for name in names}
# #155 BF2a (13 Nov fix, live field membership.birthday_month): a
# single_line_text_field birthday month is written as one of these names
# (the store's choice list); a number_integer field keeps the number.
MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
# #155 BF2a: a usable email (design 2.3.1): trimmed, at most 254 characters,
# no whitespace, exactly one "@", a non-empty local part, a dotted domain.
# After the "@" only what a domain can hold (#268 row 150): Shopify refuses
# anything else, and a refused create stops the member import.
_DOMAIN_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
USABLE_EMAIL_RE = re.compile(rf"^[^@\s]+@{_DOMAIN_LABEL}(?:\.{_DOMAIN_LABEL})+$")
EMAIL_MAX_LENGTH = 254
# #155 BF2a (design 2.4): create tags that could start a membership, a
# marketing list or the Forms flow are refused in config (casefold).
_REFUSED_CREATE_TAG_PREFIXES = ("member", "shopify-forms")
_REFUSED_CREATE_TAGS = frozenset({"xb member", "newsletter", "prospect"})

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

_CONFIG_REQUIRED = {"schema", "state_root", "autocount_book", "shopify", "shopify_cutover_utc"}
_CONFIG_DEFAULTS: dict[str, Any] = {
    "ac2_create_enabled": False,
    "shopify_create_enabled": False,
    "max_writes_per_run": MAX_WRITES_PER_RUN_LIMIT,
    # Owner: placeholder until Shopify's developer confirms it.
    "birthday_month_metafield": {"namespace": "custom", "key": "birthday_month", "type": "number_integer"},
    # Owner (2026-10-21): tags on a customer created from AC2.
    "shopify_create_tags": ["ac2-member"],
    # The AC2 MemberNo on a customer created from AC2 (maps it back).
    "ac2_member_no_metafield": {"namespace": "custom", "key": "ac2_member_no", "type": "single_line_text_field"},
    # Name of the generic Windows Credential Manager entry holding the
    # AutoCount account the sync logs in with (the Owner's own account,
    # 2026-10-21); null keeps the attended owner-console credential path.
    # Every AutoCount API session runs as SQL login sa whatever the account,
    # so the limits are this source's guards, not the account's rights.
    "ac2_credential_target": None,
    # VM fact r5 (2026-10-21): dbo.ChangeLog.Content nvarchar(max) holds the
    # insert XML. Owner Q4 (2026-10-21): null (off) by default, so AC2 ->
    # Shopify reads no ChangeLog and makes no links; the operator sets
    # "Content" at UAT, after confirming the name rule. Shopify creates still
    # need shopify_create_enabled.
    "changelog_xml_column": None,
    "changelog_batch": 200,
    # IDs below the watermark re-read on every run, so an insert that
    # committed after a higher ID was read is still seen (fact 7).
    "changelog_overlap": 50,
    "max_shopify_customers_per_run": 20,
    # Round 8 (G2 M1): pending sign-ups re-checked per run, outside the
    # budget above, so they never block new sign-ups.
    "max_pending_rechecks_per_run": 100,
    "shopify_max_pages": 10,
    "http_timeout_seconds": 30,
    # Round 6 (Owner, 22 Oct 2026): staff create members by hand from the
    # sign-up sheet. A sign-up still unmatched at this time (HH:MM,
    # Asia/Singapore) on the day after sign-up is created by the sync, with
    # this AutoCount member type (the test book's type; production differs).
    "deferred_create_local_time": "06:00",
    "ac2_create_member_type": "REGISTERED",
    # Round 7 (Owner, 22 Oct 2026): staff key the member in AC2 on the spot.
    # The AC2 member whose MemberNo is the sign-up's phone MemberNo links when
    # its CreatedTime and the sign-up time (round 7c: registration_at, the
    # membership.start_date metafield's createdAt) are at most this many
    # minutes apart (either way). Round 10 (Owner UAT r4, 24 Oct 2026):
    # CreatedTime is when staff OPEN the New Member form, not when they save
    # it, so the window runs from form open; default 60 (was 10). #268 row 21
    # (owner INT-AUT268-007, 22 Dec 2026): staff sometimes key the member
    # late, so the default is 1 day (1440) and the cap 1440. Still the exact
    # phone MemberNo only; both number forms stay a conflict.
    "memberno_link_window_minutes": 1440,
    # Round 7c (Owner): the one-off initial link (CLI ``initial-link``) is a
    # dry run unless ``--apply`` is given AND this is on.
    "initial_link_enabled": False,
    # Go-live R8 (Owner Q2 = A): a sign-up with no usable phone is created
    # with AutoCount's GetNextMemberNo number only when this is true. null
    # means the book's default: true on the test book (phase 1 as merged),
    # false on the live book, where true is refused.
    "ac2_create_without_phone": None,
    # Go-live V9 (Owner): AutoCount user IDs the sync must never log in as
    # (the Owner's own account at least). Required on the live book in
    # ``dedicated`` mode, refused in ``owner_shared`` mode. Kept only in the
    # private config on the VM, never in this repository.
    "ac2_refused_user_ids": [],
    # Owner 30 Oct 2026: ``owner_shared`` or ``dedicated`` (AC2_LOGIN_MODES).
    # null is accepted on the test book only; the live book must state it.
    "ac2_login_mode": None,
    # #155 P1 (G0 r2, owner decisions 4 Nov 2026). Off: today's 06:00 rule,
    # unchanged. On (with ac2_create_enabled): an unmatched sign-up inside the
    # window is created at once, within the caps below; outside the window or
    # over a cap it waits for the 06:00 rule as before.
    "immediate_create_enabled": False,
    "immediate_create_window_local": ALL_DAY,
    # Owner D5: both directions together, counted from the ledger's writes
    # rows (rolling 60 minutes and 24 hours), so a restart never resets them.
    # They gate only the immediate path.
    "max_creates_per_hour": 6,
    "max_creates_per_day": 144,
    # #155 P2: the sign-up probe (``probe``) starts \XB\XB-MemberSync only
    # when this is true; otherwise it records "would wake" (observe).
    "probe_wake_enabled": False,
    "probe_max_wakes_per_day": 60,
    # #155 slice BF1 (owner, 11 and 12 Nov 2026): the one-off
    # ``backfill-registrations`` writes (links, and GUEST creates through the
    # write-once child) only with ``--apply`` AND this on. Off by default.
    # Never add this key, or the next one, to the 15-minute task's live
    # config while that task runs an older commit: an older commit refuses
    # unknown keys (runbook: the backfill uses its own copy of the config).
    "backfill_registrations_enabled": False,
    # #155 BF1: the member core's (#268) state root. When set, the backfill
    # and ``coverage`` read its claim links read-only (a member is linked if
    # either ledger says so); null: not read, and the output says so.
    "member_core_state_root": None,
    # XT till status slice S4: the XT till status tool's state root (read
    # only). None: no XT-made record is ever linked by it (as before).
    "xt_state_root": None,
    # #268 row 53 (owner INT-AUT268-026 and -028, 23 Dec 2026): a sign-up
    # whose mobile is exactly that of one older AutoCount member links by
    # itself when every check of ``older_member_doubt`` and
    # ``older_link_doubt`` passes. Off by default; needs
    # ``member_core_state_root``. Never in the live task's config while that
    # task runs an older commit.
    "older_member_link_enabled": False,
    # #268 row 23 (owner INT-AUT268-037, 23 Dec 2026): a till member whose
    # number is one slip away from the sign-up's is a missed-match case, never
    # a link. Off by default; needs ``changelog_xml_column``, and the updated
    # error-alert workflow imported first (it refuses a code it does not know).
    "near_number_check_enabled": False,
    # #268 row 83 (owner INT-AUT268-042, 24 Dec 2026): the one matching rule
    # (xb_member_match.py) decides new sign-ups, new AutoCount members and
    # ``link-pair``, in place of the match window, the name rules and the
    # older-member rule. Off by default; needs ``member_core_state_root``, the
    # undo mark, and the updated error-alert workflow imported first.
    "match_rule_enabled": False,
    # #268 row 55: the member tags tool's state root, used only by
    # ``import-sitting`` (it holds that tool's lock; it never writes there).
    # Set in the import's own config copy, never in the live task's config
    # while any member tool runs an older commit.
    "member_tags_state_root": None,
    # #155 slice BF2a (owner 11 and 12 Nov 2026): the one-off
    # ``backfill-members`` creates Shopify customers only with ``--apply``
    # AND this AND ``shopify_create_enabled``. Off by default; like the BF1
    # keys, never added to the live task's config while it runs an older
    # commit (the backfill uses its own copy).
    "backfill_members_enabled": False,
    # #155 BF2a (design 2.2): the AutoCount member types that are linked to,
    # or created in, Shopify (backfill and S6). Any other type, or a member
    # with no type, is out of scope.
    "shopify_create_member_types": ["MEMBER", "GUEST"],
    # #155 BF2a (design 2.7): members that need a Shopify read (at most two
    # reads each) per backfill-members call.
    "backfill_members_lookups_per_call": 50,
    # #155 BF2b (design 2.7): the backfill's own caps, used only by
    # ``backfill-members`` (S6 keeps max_writes_per_run). null: the BF2a caps
    # (max_writes_per_run a call, RUNS_PER_HOUR x max_writes_per_run in any 60
    # minutes). Set in the backfill's own config copy for a sitting, together
    # with the daily summary's ``backfill_members_window``: a backfill create
    # outside a declared window, or over its caps, stops the next summary.
    "backfill_members_max_per_call": None,
    "backfill_members_max_per_hour": None,
    # #155 slice FH1 (G0 17 Nov 2026, design B8, B12): the forms watch. It
    # reads the copy records the owner's Flow writes on a customer a form
    # entry was attached to, classifies and counts them; it writes nothing to
    # Shopify or AutoCount. Off by default; like the BF keys, never added to
    # the live task's config while that task runs an older commit.
    "forms_watch_enabled": False,
    # A Singapore date (YYYY-MM-DD), required when the watch is on: the
    # records of customers updated before it are never read.
    "forms_watch_since": None,
    "forms_watch_max_pages": 4,
    # #268 AC member import, PR-A (design 2.1 H5): email domains that are the
    # shop's own (staff or shop addresses), lowercase, at most 20. A member
    # whose email is on one is held. null: not stated, which the live book
    # refuses for ``backfill-members --apply`` ([] states "none"). Set only in
    # the import's own config copy (never in the live task's config).
    "import_refused_email_domains": None,
}
# #155 BF2b: the bounds of the backfill's own caps (design 2.7).
BACKFILL_MEMBERS_MAX_PER_CALL_LIMIT = 25
BACKFILL_MEMBERS_MAX_PER_HOUR_LIMIT = 60
_SHOPIFY_KEYS_REQUIRED = {"store_gid", "shop_domain", "api_version", "auth"}
_SHOPIFY_KEYS_OPTIONAL = {"token_cache"}
_BOUNDS = {
    "max_writes_per_run": (0, MAX_WRITES_PER_RUN_LIMIT),
    "changelog_batch": (1, 500),
    "changelog_overlap": (0, 200),
    "max_shopify_customers_per_run": (1, 100),
    "max_pending_rechecks_per_run": (1, 500),
    "shopify_max_pages": (1, 40),
    "http_timeout_seconds": (5, 60),
    "memberno_link_window_minutes": (1, 1440),
    "max_creates_per_hour": (1, 30),
    "max_creates_per_day": (1, 720),
    "probe_max_wakes_per_day": (1, 240),
    "backfill_members_lookups_per_call": (1, 200),
    "forms_watch_max_pages": (1, 20),
}


@dataclass(frozen=True)
class ShopifyConnection:
    """Duck-typed for ``xb_shopify_poller.token_provider`` (names of
    environment variables only, never a secret value)."""

    store_gid: str
    shop_domain: str
    api_version: str
    auth_method: str
    auth_env: Mapping[str, str]
    token_cache: str
    http_timeout_seconds: int


@dataclass(frozen=True)
class SyncConfig:
    state_root: str
    autocount_book: str
    shopify: ShopifyConnection
    shopify_cutover_utc: datetime
    ac2_create_enabled: bool
    shopify_create_enabled: bool
    max_writes_per_run: int
    birthday_month_metafield: Mapping[str, str]
    ac2_member_no_metafield: Mapping[str, str]
    shopify_create_tags: tuple[str, ...]
    ac2_credential_target: str | None
    changelog_xml_column: str | None
    deferred_create_local_time: str
    ac2_create_member_type: str
    changelog_batch: int
    changelog_overlap: int
    max_shopify_customers_per_run: int
    max_pending_rechecks_per_run: int
    shopify_max_pages: int
    http_timeout_seconds: int
    memberno_link_window_minutes: int
    initial_link_enabled: bool
    ac2_create_without_phone: bool = False
    ac2_refused_user_ids: tuple[str, ...] = ()
    ac2_login_mode: str | None = None
    immediate_create_enabled: bool = False
    immediate_create_window_local: str = ALL_DAY
    max_creates_per_hour: int = 6
    max_creates_per_day: int = 144
    probe_wake_enabled: bool = False
    probe_max_wakes_per_day: int = 60
    backfill_registrations_enabled: bool = False
    member_core_state_root: str | None = None
    xt_state_root: str | None = None
    member_tags_state_root: str | None = None
    older_member_link_enabled: bool = False
    near_number_check_enabled: bool = False
    match_rule_enabled: bool = False
    backfill_members_enabled: bool = False
    shopify_create_member_types: tuple[str, ...] = ("MEMBER", "GUEST")
    backfill_members_lookups_per_call: int = 50
    backfill_members_max_per_call: int | None = None
    backfill_members_max_per_hour: int | None = None
    forms_watch_enabled: bool = False
    forms_watch_since: str | None = None
    forms_watch_max_pages: int = 4
    import_refused_email_domains: tuple[str, ...] | None = None

    @property
    def backfill_members_call_cap(self) -> int:
        """#155 BF2b: creates in one ``backfill-members`` call (BF2a: max_writes_per_run)."""

        return self.max_writes_per_run if self.backfill_members_max_per_call is None else self.backfill_members_max_per_call

    @property
    def backfill_members_hour_cap(self) -> int:
        """#155 BF2b: writes (all kinds) in any 60 minutes that a backfill call
        may reach (BF2a: RUNS_PER_HOUR x max_writes_per_run)."""

        return RUNS_PER_HOUR * self.max_writes_per_run if self.backfill_members_max_per_hour is None else self.backfill_members_max_per_hour

    @property
    def immediate_path_active(self) -> bool:
        """The immediate path needs both switches: ``ac2_create_enabled``
        false stops every create (the S5 rollback) whatever this one says."""

        return self.immediate_create_enabled and self.ac2_create_enabled

    def summary(self) -> dict[str, Any]:
        """PII-free view for ``check-config``."""

        return {
            "autocount_book": self.autocount_book, "ac2_create_enabled": self.ac2_create_enabled,
            "shopify_create_enabled": self.shopify_create_enabled, "max_writes_per_run": self.max_writes_per_run,
            "shopify_cutover_utc": dl.ts(self.shopify_cutover_utc), "birthday_month_metafield": dict(self.birthday_month_metafield),
            "shopify_create_tags": list(self.shopify_create_tags), "ac2_credential": "credential_manager" if self.ac2_credential_target else "owner_console_environment",
            "changelog_configured": self.changelog_xml_column is not None,
            "deferred_create_local_time": self.deferred_create_local_time, "ac2_create_member_type": self.ac2_create_member_type,
            "memberno_link_window_minutes": self.memberno_link_window_minutes, "initial_link_enabled": self.initial_link_enabled,
            "ac2_create_without_phone": self.ac2_create_without_phone, "ac2_refused_user_ids_count": len(self.ac2_refused_user_ids),
            "ac2_login_mode": self.ac2_login_mode,
            "immediate_create_enabled": self.immediate_create_enabled, "immediate_create_window_local": self.immediate_create_window_local,
            "max_creates_per_hour": self.max_creates_per_hour, "max_creates_per_day": self.max_creates_per_day,
            "probe_wake_enabled": self.probe_wake_enabled, "probe_max_wakes_per_day": self.probe_max_wakes_per_day,
            # #155 BF1: printed only when set, so with both keys absent or
            # off check-config prints exactly what it printed before.
            **({"backfill_registrations_enabled": True} if self.backfill_registrations_enabled else {}),
            **({"member_core_state_root_set": True} if self.member_core_state_root is not None else {}),
            **({"xt_state_root_set": True} if self.xt_state_root is not None else {}),
            **({"member_tags_state_root_set": True} if self.member_tags_state_root is not None else {}),
            # #268 rows 53 and 23: likewise printed only when on.
            **({"older_member_link_enabled": True} if self.older_member_link_enabled else {}),
            **({"near_number_check_enabled": True} if self.near_number_check_enabled else {}),
            **({"match_rule_enabled": True} if self.match_rule_enabled else {}),
            # #155 BF2a: likewise printed only when not the default.
            **({"backfill_members_enabled": True} if self.backfill_members_enabled else {}),
            **({"shopify_create_member_types": list(self.shopify_create_member_types)}
               if self.shopify_create_member_types != tuple(_CONFIG_DEFAULTS["shopify_create_member_types"]) else {}),
            **({"backfill_members_lookups_per_call": self.backfill_members_lookups_per_call}
               if self.backfill_members_lookups_per_call != _CONFIG_DEFAULTS["backfill_members_lookups_per_call"] else {}),
            # #155 BF2b: likewise printed only when set.
            **({"backfill_members_max_per_call": self.backfill_members_max_per_call} if self.backfill_members_max_per_call is not None else {}),
            **({"backfill_members_max_per_hour": self.backfill_members_max_per_hour} if self.backfill_members_max_per_hour is not None else {}),
            # #155 FH1: likewise printed only when not the default.
            **({"forms_watch_enabled": True} if self.forms_watch_enabled else {}),
            **({"forms_watch_since": self.forms_watch_since} if self.forms_watch_since is not None else {}),
            **({"forms_watch_max_pages": self.forms_watch_max_pages}
               if self.forms_watch_max_pages != _CONFIG_DEFAULTS["forms_watch_max_pages"] else {}),
            # #268 PR-A: likewise printed only when set (domains are not personal data).
            **({"import_refused_email_domains": list(self.import_refused_email_domains)}
               if self.import_refused_email_domains is not None else {}),
        }


def check_book(book: Any) -> str:
    """Exactly one of the two book names (ordinal string equality: a
    lookalike, another case or any other value is refused)."""

    if not isinstance(book, str) or book not in AUTHORISED_BOOKS:
        raise dl.DirectLocalError("autocount_book_not_authorised")
    return book


def _bool(value: Any, key: str) -> bool:
    if not isinstance(value, bool):
        raise dl.DirectLocalError(f"sync_config_{key}_invalid")
    return value


def parse_config(value: Any) -> SyncConfig:
    if not isinstance(value, dict):
        raise dl.DirectLocalError("sync_config_invalid")
    keys = set(value)
    if not _CONFIG_REQUIRED <= keys or not keys <= _CONFIG_REQUIRED | set(_CONFIG_DEFAULTS):
        raise dl.DirectLocalError("sync_config_keys_invalid")
    if value["schema"] != CONFIG_SCHEMA:
        raise dl.DirectLocalError("sync_config_schema_invalid")
    merged = {**_CONFIG_DEFAULTS, **value}
    book = check_book(merged["autocount_book"])
    if not isinstance(merged["state_root"], str) or not merged["state_root"]:
        raise dl.DirectLocalError("sync_config_state_root_invalid")
    cutover = dl.parse_created_at(merged["shopify_cutover_utc"]) if isinstance(merged["shopify_cutover_utc"], str) else None
    if cutover is None:
        raise dl.DirectLocalError("sync_config_cutover_invalid")
    numbers = {}
    for key, (low, high) in _BOUNDS.items():
        number = merged[key]
        if isinstance(number, bool) or not isinstance(number, int) or not low <= number <= high:
            raise dl.DirectLocalError(f"sync_config_{key}_invalid")
        numbers[key] = number
    shopify = _parse_shopify(merged["shopify"], numbers["http_timeout_seconds"])
    birthday = merged["birthday_month_metafield"]
    if not isinstance(birthday, dict) or set(birthday) != {"namespace", "key", "type"} or not all(
        isinstance(birthday[k], str) and METAFIELD_PART_RE.fullmatch(birthday[k]) for k in ("namespace", "key")
    ) or birthday["type"] not in METAFIELD_TYPES:
        raise dl.DirectLocalError("sync_config_birthday_month_metafield_invalid")
    member_no_field = merged["ac2_member_no_metafield"]
    if not isinstance(member_no_field, dict) or set(member_no_field) != {"namespace", "key", "type"} or not all(
        isinstance(member_no_field[k], str) and METAFIELD_PART_RE.fullmatch(member_no_field[k]) for k in ("namespace", "key")
    ) or member_no_field["type"] != "single_line_text_field" or (member_no_field["namespace"], member_no_field["key"]) == (birthday["namespace"], birthday["key"]):
        raise dl.DirectLocalError("sync_config_ac2_member_no_metafield_invalid")
    tags = merged["shopify_create_tags"]
    if not isinstance(tags, list) or len(tags) > 10 or any(not isinstance(t, str) or not TAG_RE.fullmatch(t) or create_tag_refused(t) for t in tags):
        # The registration tag would send the customer straight back to AC2;
        # BF2a: no membership, marketing or Forms tag at all (design 2.4).
        raise dl.DirectLocalError("sync_config_shopify_create_tags_invalid")
    member_types = merged["shopify_create_member_types"]
    if (not isinstance(member_types, list) or not 1 <= len(member_types) <= 10 or len(set(member_types)) != len(member_types)
            or any(not isinstance(t, str) or not MEMBER_TYPE_RE.fullmatch(t) for t in member_types)):
        raise dl.DirectLocalError("sync_config_shopify_create_member_types_invalid")
    target = merged["ac2_credential_target"]
    if target is not None and (not isinstance(target, str) or not CREDENTIAL_TARGET_RE.fullmatch(target)):
        raise dl.DirectLocalError("sync_config_ac2_credential_target_invalid")
    if numbers["changelog_overlap"] >= numbers["changelog_batch"]:
        raise dl.DirectLocalError("sync_config_changelog_overlap_invalid")
    column = merged["changelog_xml_column"]
    if column is not None and (not isinstance(column, str) or not IDENTIFIER_RE.fullmatch(column)):
        raise dl.DirectLocalError("sync_config_changelog_xml_column_invalid")
    local_time = merged["deferred_create_local_time"]
    if not isinstance(local_time, str) or not LOCAL_TIME_RE.fullmatch(local_time):
        raise dl.DirectLocalError("sync_config_deferred_create_local_time_invalid")
    member_type = merged["ac2_create_member_type"]
    if not isinstance(member_type, str) or not MEMBER_TYPE_RE.fullmatch(member_type):
        raise dl.DirectLocalError("sync_config_ac2_create_member_type_invalid")
    live = book == LIVE_BOOK
    without_phone = merged["ac2_create_without_phone"]
    if without_phone is None:
        without_phone = not live
    elif _bool(without_phone, "ac2_create_without_phone") and live:
        # Go-live R8 (Owner Q2 = A): never GetNextMemberNo on the live book.
        raise dl.DirectLocalError("sync_config_ac2_create_without_phone_live_refused")
    refused_users = merged["ac2_refused_user_ids"]
    if not isinstance(refused_users, list) or len(refused_users) > 10 or any(not isinstance(u, str) or not AC2_USER_ID_RE.fullmatch(u) for u in refused_users):
        raise dl.DirectLocalError("sync_config_ac2_refused_user_ids_invalid")
    if live and target != LIVE_CREDENTIAL_TARGET:
        # Go-live V9: never the attended owner-console credential path.
        raise dl.DirectLocalError("sync_config_ac2_credential_target_live_required")
    if not live and target is not None and target.strip().casefold() == LIVE_CREDENTIAL_TARGET.casefold():
        # G2 #281 LATER-3: Credential Manager targets ignore case, so any
        # spelling of the live target is refused for the test book. Migration:
        # store the test credential under TEST_CREDENTIAL_TARGET (runbook).
        raise dl.DirectLocalError("sync_config_ac2_credential_target_live_only")
    login_mode = merged["ac2_login_mode"]
    if login_mode is not None and (not isinstance(login_mode, str) or login_mode not in AC2_LOGIN_MODES):
        raise dl.DirectLocalError("sync_config_ac2_login_mode_invalid")
    if live and login_mode is None:
        # Owner 30 Oct 2026: the live config states which AutoCount user the
        # sync logs in with; neither choice is a silent default.
        raise dl.DirectLocalError("sync_config_ac2_login_mode_live_required")
    if login_mode == "owner_shared" and refused_users:
        # The Owner's own user is the login in this mode, so a refused list
        # (meant to hold the Owner's ID) contradicts it, on either book.
        raise dl.DirectLocalError("sync_config_ac2_refused_user_ids_owner_shared_refused")
    if live and login_mode == "dedicated" and not refused_users:
        raise dl.DirectLocalError("sync_config_ac2_refused_user_ids_live_required")
    window = merged["immediate_create_window_local"]
    if not isinstance(window, str) or not (window == ALL_DAY or (CREATE_WINDOW_RE.fullmatch(window) and window[:5] != window[6:])):
        raise dl.DirectLocalError("sync_config_immediate_create_window_local_invalid")
    if numbers["max_creates_per_hour"] > numbers["max_creates_per_day"]:
        raise dl.DirectLocalError("sync_config_max_creates_per_day_invalid")
    core_root = merged["member_core_state_root"]
    if core_root is not None and (not isinstance(core_root, str) or not core_root or core_root == merged["state_root"]):
        # #155 BF1: another tool's root, never this sync's own.
        raise dl.DirectLocalError("sync_config_member_core_state_root_invalid")
    xt_root = merged["xt_state_root"]
    if xt_root is not None and (not isinstance(xt_root, str) or not xt_root or xt_root in (merged["state_root"], core_root)):
        # XT till status slice S4: another tool's root, never this sync's own.
        raise dl.DirectLocalError("sync_config_xt_state_root_invalid")
    tags_root = merged["member_tags_state_root"]
    if tags_root is not None and (not isinstance(tags_root, str) or not tags_root or tags_root in (merged["state_root"], core_root, xt_root)):
        raise dl.DirectLocalError("sync_config_member_tags_state_root_invalid")  # #268 row 55: another tool's root
    older_member_link = _bool(merged["older_member_link_enabled"], "older_member_link_enabled")
    if older_member_link and core_root is None:
        raise dl.DirectLocalError("sync_config_older_member_link_member_core_required")  # the claim links must be checked
    near_number_check = _bool(merged["near_number_check_enabled"], "near_number_check_enabled")
    if near_number_check and column is None:
        raise dl.DirectLocalError("sync_config_near_number_check_changelog_required")  # only the ChangeLog reads show new till members
    match_rule = _bool(merged["match_rule_enabled"], "match_rule_enabled")
    if match_rule and core_root is None:
        raise dl.DirectLocalError("sync_config_match_rule_member_core_required")  # the claim links must be checked
    caps = {}
    for key, high in (("backfill_members_max_per_call", BACKFILL_MEMBERS_MAX_PER_CALL_LIMIT),
                      ("backfill_members_max_per_hour", BACKFILL_MEMBERS_MAX_PER_HOUR_LIMIT)):
        # #155 BF2b (design 2.7): null (the BF2a caps) or 1..high.
        number = merged[key]
        if number is not None and (isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= high):
            raise dl.DirectLocalError(f"sync_config_{key}_invalid")
        caps[key] = number
    if None not in caps.values() and caps["backfill_members_max_per_call"] > caps["backfill_members_max_per_hour"]:
        raise dl.DirectLocalError("sync_config_backfill_members_max_per_call_invalid")
    forms_enabled = _bool(merged["forms_watch_enabled"], "forms_watch_enabled")
    forms_since = merged["forms_watch_since"]
    if forms_since is not None and not _is_date(forms_since):
        raise dl.DirectLocalError("sync_config_forms_watch_since_invalid")
    if forms_enabled and forms_since is None:
        # #155 FH1: the watch never reads back to the beginning of time.
        raise dl.DirectLocalError("sync_config_forms_watch_since_required")
    refused_domains = _refused_email_domains(merged["import_refused_email_domains"])
    return SyncConfig(
        state_root=merged["state_root"], autocount_book=book, shopify=shopify, shopify_cutover_utc=cutover,
        ac2_create_enabled=_bool(merged["ac2_create_enabled"], "ac2_create_enabled"),
        shopify_create_enabled=_bool(merged["shopify_create_enabled"], "shopify_create_enabled"),
        initial_link_enabled=_bool(merged["initial_link_enabled"], "initial_link_enabled"),
        birthday_month_metafield=dict(birthday), ac2_member_no_metafield=dict(member_no_field), shopify_create_tags=tuple(tags), ac2_credential_target=target,
        changelog_xml_column=column, deferred_create_local_time=local_time, ac2_create_member_type=member_type,
        ac2_create_without_phone=without_phone, ac2_refused_user_ids=tuple(refused_users), ac2_login_mode=login_mode,
        immediate_create_enabled=_bool(merged["immediate_create_enabled"], "immediate_create_enabled"), immediate_create_window_local=window,
        probe_wake_enabled=_bool(merged["probe_wake_enabled"], "probe_wake_enabled"),
        backfill_registrations_enabled=_bool(merged["backfill_registrations_enabled"], "backfill_registrations_enabled"),
        member_core_state_root=core_root, xt_state_root=xt_root, member_tags_state_root=tags_root,
        older_member_link_enabled=older_member_link, near_number_check_enabled=near_number_check,
        match_rule_enabled=match_rule,
        backfill_members_enabled=_bool(merged["backfill_members_enabled"], "backfill_members_enabled"),
        shopify_create_member_types=tuple(member_types), **numbers, **caps,
        forms_watch_enabled=forms_enabled, forms_watch_since=forms_since, import_refused_email_domains=refused_domains,
    )


def _refused_email_domains(value: Any) -> tuple[str, ...] | None:
    """#268 PR-A (design 5, I1b): default-deny reader. None (not stated), or a
    list of at most 20 distinct lowercase ASCII domains, each 3 to 253
    characters of ``a-z 0-9 . -`` with a dot, no empty label and no label
    starting or ending with a hyphen. Anything else is refused."""

    if value is None:
        return None
    code = "sync_config_import_refused_email_domains_invalid"
    if not isinstance(value, list) or len(value) > IMPORT_REFUSED_EMAIL_DOMAINS_MAX or len(set(map(repr, value))) != len(value):
        raise dl.DirectLocalError(code)
    for domain in value:
        labels = domain.split(".") if isinstance(domain, str) else []
        if (not isinstance(domain, str) or not _IMPORT_DOMAIN_RE.fullmatch(domain) or len(labels) < 2
                or any(not label or label.startswith("-") or label.endswith("-") for label in labels)):
            raise dl.DirectLocalError(code)
    return tuple(value)


def _is_date(value: Any) -> bool:
    """A real calendar date written exactly as YYYY-MM-DD."""

    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def create_tag_refused(tag: str) -> bool:
    """#155 BF2a (design 2.4): a create tag that is the registration tag, any
    ``member*`` tag (``member``, ``member-mg``, ``member-legacy``,
    ``member-qualified``, ``member-bday-month``), ``xb member``,
    ``newsletter``, ``prospect`` or any ``shopify-forms*`` tag, compared
    trimmed and case-insensitively, is refused."""

    folded = tag.strip().casefold()
    return folded.startswith(_REFUSED_CREATE_TAG_PREFIXES) or folded in _REFUSED_CREATE_TAGS


def _parse_shopify(value: Any, timeout: int) -> ShopifyConnection:
    if not isinstance(value, dict) or not _SHOPIFY_KEYS_REQUIRED <= set(value) or not set(value) <= _SHOPIFY_KEYS_REQUIRED | _SHOPIFY_KEYS_OPTIONAL:
        raise dl.DirectLocalError("sync_config_shopify_invalid")
    if dl.QUALIFIED_CONNECTOR_STORES.get(value["store_gid"]) != value["shop_domain"] and not (
        isinstance(value["store_gid"], str) and dl.SHOP_GID_RE.fullmatch(value["store_gid"])
        and isinstance(value["shop_domain"], str) and dl.SYNTHETIC_DOMAIN_RE.fullmatch(value["shop_domain"])
    ):
        raise dl.DirectLocalError("sync_config_store_not_qualified")
    if not isinstance(value["api_version"], str) or not dl.API_VERSION_RE.fullmatch(value["api_version"]):
        raise dl.DirectLocalError("shopify_api_version_invalid")
    auth = value["auth"]
    method = auth.get("method") if isinstance(auth, dict) else None
    names = {"client_credentials": {"client_id_env", "client_secret_env"}, "admin_api_access_token": {"token_env"}}.get(method)
    if names is None or set(auth) != names | {"method"}:
        raise dl.DirectLocalError("sync_config_shopify_auth_invalid")
    env = {key: auth[key] for key in names}
    if any(not isinstance(name, str) or not re.fullmatch(r"^XB_SHOPIFY_[A-Z0-9_]{1,48}$", name) for name in env.values()) or len(set(env.values())) != len(env):
        raise dl.DirectLocalError("sync_config_shopify_auth_invalid")
    token_cache = value.get("token_cache", "none")
    if token_cache not in ("none", "dpapi_current_user") or (token_cache != "none" and method != "client_credentials"):
        raise dl.DirectLocalError("sync_config_shopify_token_cache_invalid")
    return ShopifyConnection(value["store_gid"], value["shop_domain"], value["api_version"], method, env, token_cache, timeout)


def load_config(path: str | Path) -> SyncConfig:
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise dl.DirectLocalError("sync_config_unreadable") from None
    if len(raw) > 65_536:
        raise dl.DirectLocalError("sync_config_invalid")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise dl.DirectLocalError("sync_config_invalid") from None
    return parse_config(value)


# --------------------------------------------------------------------------
# Matching rules (pure)
# --------------------------------------------------------------------------

def phone_member_no(raw: Any) -> tuple[str | None, str]:
    """``(digits, status)``: the MemberNo for a phone, with ``status`` one of
    ``ok``, ``absent`` or ``invalid``.

    * ``+65`` and 8 digits starting 3/6/8/9 -> ``65`` + 8 digits.
    * Any other ``+`` number of 8-15 digits -> the full number with its
      country code.
    * Without ``+``: 8 digits starting 3/6/8/9 -> ``65`` prepended; ``65`` +
      such 8 digits -> unchanged; 9-15 digits -> taken as a full international
      number; anything else is invalid (never guessed).
    """

    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, "absent"
    if not isinstance(raw, str) or len(raw) > 40:
        return None, "invalid"
    text = _PHONE_SEPARATORS_RE.sub("", raw.strip())
    plus = text.startswith("+")
    digits = text[1:] if plus else text
    if not digits.isdigit() or not digits.isascii():
        return None, "invalid"
    if plus:
        if digits.startswith("65"):
            return (digits, "ok") if len(digits) == 10 and _SG_LOCAL_RE.fullmatch(digits[2:]) else (None, "invalid")
        return (digits, "ok") if 8 <= len(digits) <= 15 and digits[0] != "0" else (None, "invalid")
    if len(digits) == 8:
        return ("65" + digits, "ok") if _SG_LOCAL_RE.fullmatch(digits) else (None, "invalid")
    if len(digits) == 10 and digits.startswith("65") and _SG_LOCAL_RE.fullmatch(digits[2:]):
        return digits, "ok"
    if 9 <= len(digits) <= 15 and digits[0] != "0" and not digits.startswith("65"):
        return digits, "ok"
    return None, "invalid"


def e164(digits: str) -> str:
    return "+" + digits


def sg_local(digits: str | None) -> str | None:
    """The Singapore 8 digits of a ``65xxxxxxxx`` MemberNo, else None."""

    return digits[2:] if digits and len(digits) == 10 and digits.startswith("65") and _SG_LOCAL_RE.fullmatch(digits[2:]) else None


def member_no_key(value: str) -> str:
    """AutoCount's MemberNo uniqueness ignores case and trailing spaces; one
    production MemberNo also has a leading space. Duplicate checks therefore
    trim both ends and compare case-insensitively."""

    return value.strip().casefold()


def _name_tokens(text: Any) -> tuple[str, ...]:
    """The words of a name, in order: NFKC, case-folded, and every character
    that is not a Unicode letter, mark or decimal digit (punctuation, hyphens,
    apostrophes, dots, commas, any whitespace) read as a space. Any script: a
    name written without spaces (common in CJK) is one word."""

    if not isinstance(text, str):
        return ()
    folded = unicodedata.normalize("NFKC", text).casefold()
    return tuple("".join(ch if unicodedata.category(ch)[0] in "LM" or unicodedata.category(ch) == "Nd" else " " for ch in folded).split())


def name_words(text: Any) -> frozenset[str]:
    """The name as a set of words (order and repeats do not matter)."""

    return frozenset(_name_tokens(text))


def shopify_full_name(first_name: Any, last_name: Any) -> str:
    """Shopify's full name: ``firstName`` + " " + ``lastName`` (either may be
    empty; AC2 -> Shopify creates put the whole name in ``firstName``)."""

    return " ".join(part for part in (first_name, last_name) if isinstance(part, str))


MIN_NAME_WORDS = 2


def full_name_matches(name_a: Any, name_b: Any) -> bool:
    """Owner Q1 (2026-10-21, addendum r3a): on the same phone, the names
    match when the shorter name has at least two words and every one of them
    is a word of the longer one ("Ann Lee" and "MARY ANN LEE"). Exact words
    only: no prefixes, no fuzzy matching ("Anne" is not "Ann"). A name of 0
    or 1 words (blank, only punctuation, "Lee", or a name written without
    spaces) never matches, even an identical one."""

    shorter, longer = sorted((name_words(name_a), name_words(name_b)), key=len)
    return len(shorter) >= MIN_NAME_WORDS and shorter <= longer


def names_partly_match(name_a: Any, name_b: Any) -> bool:
    """#268 row 53 (owner, 23 Dec 2026: "name partially same"): every word of
    the shorter name is a word of the longer one, one word included. Exact
    words only, and at least one of them has 2 characters (an initial alone is
    no name). Never a link by itself (``older_member_doubt``)."""

    shorter, longer = sorted((name_words(name_a), name_words(name_b)), key=len)
    return shorter <= longer and any(len(word) > 1 for word in shorter)


def one_slip_apart(a: str, b: str) -> bool:
    """#268 row 23: the same length and exactly one typing slip apart: one
    digit wrong, or two neighbouring digits swapped."""

    if len(a) != len(b):
        return False
    wrong = [i for i in range(len(a)) if a[i] != b[i]]
    return len(wrong) == 1 or (len(wrong) == 2 and wrong[1] == wrong[0] + 1 and a[wrong[0]] == b[wrong[1]] and a[wrong[1]] == b[wrong[0]])


def name_letters(*parts: Any) -> str:
    """A-Z only, upper case, accents folded (``Zoe`` from ``Zoë``)."""

    text = " ".join(p for p in parts if isinstance(p, str))
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Z]", "", folded.upper())


def fallback_member_no(phone_digits: str, first_name: Any, last_name: Any) -> str | None:
    """Shared-phone MemberNo (Owner, 2026-10-21): ``<phone digits><FIRST+LAST
    letters>`` truncated to 20 characters. None when no Latin letter is left."""

    letters = name_letters(first_name, last_name)
    if not letters:
        return None
    return (phone_digits + letters)[:MEMBER_NO_WIDTH]


def suffix_candidates(base: str) -> list[str]:
    """``base``, then ``base`` with a digit 2-9 appended, letters trimmed so
    the MemberNo stays within 20 characters."""

    return [base] + [base[:MEMBER_NO_WIDTH - 1] + str(digit) for digit in range(2, 10)]


def deferred_create_cutoff(signed_up: datetime, local_time: str) -> datetime:
    """Round 6: the next morning. ``local_time`` (HH:MM) in Asia/Singapore
    (UTC+8 all year, no daylight saving, so a fixed offset is exact) on the
    day after the sign-up's Singapore date; never the same morning."""

    day = signed_up.astimezone(SGT).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, int(local_time[:2]), int(local_time[3:]), tzinfo=SGT)


def in_create_window(moment: datetime, window: str) -> bool:
    """#155 P1: whether ``moment`` (any timezone) falls in the immediate-create
    window, read in Asia/Singapore. ``all_day`` is always inside; otherwise
    the start minute is inside and the end minute is not, and a start after
    the end runs over midnight ("22:00-06:00")."""

    if window == ALL_DAY:
        return True
    local = moment.astimezone(SGT)
    second = local.hour * 3600 + local.minute * 60 + local.second
    start = int(window[:2]) * 3600 + int(window[3:5]) * 60
    end = int(window[6:8]) * 3600 + int(window[9:11]) * 60
    return start <= second < end if start < end else (second >= start or second < end)


def birthday_month(value: Any) -> int | None:
    """Month 1-12 from the metafield value: a number, a month name, or a date
    (``YYYY-MM-DD``, ``YYYY-MM``, ``--MM-DD``). Anything else is None."""

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 12 else None
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text.isdigit() and text.isascii():
        number = int(text)
        return number if 1 <= number <= 12 else None
    if text in _MONTHS:
        return _MONTHS[text]
    match = re.fullmatch(r"(?:[0-9]{4}|-)-([0-9]{2})(?:-[0-9]{2})?", text)
    if match and 1 <= int(match.group(1)) <= 12:
        return int(match.group(1))
    return None


def dob_from_month(month: int | None) -> str | None:
    return None if month is None else f"2000-{month:02d}-01"


@dataclass(frozen=True)
class Ac2Member:
    member_no: str
    name: str | None = None
    mobile_phone: str | None = None
    email_address: str | None = None
    dob: str | None = None
    created_at: datetime | None = None  # round 7: CreatedTime (form open), in UTC
    # #155 BF2a (design 2.1): the scope columns of sync-lookup and
    # sync-member-scan, and the decline marker as the bridge computes it
    # (True/False; None when the row did not say: never created).
    member_type: str | None = None
    is_active: str | None = None
    expiry_date: str | None = None
    no_shopify: bool | None = None
    # #268 row 130: the day of CreatedTime, the one thing the whole list
    # (sync-member-scan) says about it. Shown with a question, never decided
    # with: every rule reads ``created_at``, which the whole list leaves empty.
    created_day: date | None = None

    def __repr__(self) -> str:  # never render member data
        return "Ac2Member()"


def ac2_created_time(value: Any) -> datetime | None:
    """Round 7: AC2 ``Member.CreatedTime`` as UTC. AC2 stores Singapore local
    time with no offset (VM fact G0, 22 Oct 2026), so the text is read as
    Asia/Singapore (UTC+8 all year). Round 10 (Owner UAT r4): it is the time
    the New Member form was opened, not saved. None when absent or not in the
    bridge's exact shape; a missing time never links."""

    if not isinstance(value, str) or not AC2_CREATED_TIME_RE.fullmatch(value):
        return None
    try:
        local = datetime.fromisoformat(value)
    except ValueError:
        return None
    return local.replace(tzinfo=SGT).astimezone(timezone.utc)


def ac2_created_day(value: Any) -> date | None:
    """#268 row 130: the day as the whole list gives it (``yyyy-mm-dd``,
    Singapore). None when absent or in any other shape."""

    if not isinstance(value, str) or not AC2_CREATED_DAY_RE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


@dataclass(frozen=True)
class ShopifyCustomer:
    gid: str
    first_name: str | None
    last_name: str | None
    phone: str | None
    email: str | None
    created_at: datetime | None
    updated_at: datetime | None
    tags: tuple[str, ...]
    registration_at: datetime | None
    registration_value: str | None
    birthday_value: Any

    def __repr__(self) -> str:  # never render customer data
        return "ShopifyCustomer()"


@dataclass(frozen=True)
class Decision:
    action: str  # LINK | CREATE | SKIP
    code: str
    member_no: str | None = None
    notes: tuple[str, ...] = ()  # counted with the code (UAT visibility only)


def name_fallback_notes(name: Any, others: Iterable[Any]) -> tuple[str, ...]:
    """Counters for a same-phone pair that did not link, so UAT can see the
    fallbacks a short name caused (round 5): ``name_fallback_one_word`` when
    either side has fewer than 2 words (it can never link, r3a), and
    ``name_fallback_initial`` when either side has a one-character word (an
    initial never matches a full word). Counts only; no decision changes."""

    word_sets = [name_words(value) for value in (name, *others)]
    notes = []
    if any(len(words) < MIN_NAME_WORDS for words in word_sets):
        notes.append("name_fallback_one_word")
    if any(len(word) == 1 for words in word_sets for word in words):
        notes.append("name_fallback_initial")
    return tuple(notes)


def _phone_hit(member: Ac2Member, digits: str) -> bool:
    """Same person's phone in AC2: MemberNo equals the phone (or its SG 8
    digits), MobilePhone normalises to the phone, or the SG 8 digits are
    embedded in the MemberNo."""

    local = sg_local(digits)
    key = member_no_key(member.member_no)
    if key in ({digits} | ({local} if local else set())):
        return True
    if phone_member_no(member.mobile_phone)[0] == digits:
        return True
    return bool(local and local in member.member_no)


def member_no_forms(phone_digits: str | None) -> set[str]:
    """Round 7c: the MemberNo keys that are this phone exactly: the phone
    MemberNo, plus the 8 digits without ``65`` for a Singapore number."""

    if phone_digits is None:
        return set()
    local = sg_local(phone_digits)
    return {phone_digits} | ({local} if local else set())


def _decide_by_time(exact: list[Ac2Member], window: timedelta, signed_up: datetime | None) -> Decision:
    """Round 7: the records whose MemberNo is the phone, decided by time alone."""

    if len(exact) > 1:
        # Never guessed, never merged. Round 9: the MemberNo rides along (the
        # alert masks it; both forms end in the same 3 digits).
        return Decision("SKIP", "memberno_conflict", exact[0].member_no)
    staff = exact[0].created_at
    if staff is None or signed_up is None:
        return Decision("SKIP", "created_time_missing", exact[0].member_no)
    if abs(staff - signed_up) <= window:
        return Decision("LINK", "memberno_and_created_time_match", exact[0].member_no)
    return Decision("SKIP", "memberno_exists_outside_window", exact[0].member_no)


# The two answers for a phone that a record holds other than as its MemberNo.
SHARED_PHONE_CODES = ("shared_phone_name_fallback", "shared_phone_digit_fallback")


def phone_member_rows(rows: Iterable[Ac2Member], phone_digits: str) -> list[Ac2Member]:
    """The records whose MemberNo is exactly this phone: by one of its number
    forms (round 7c), else (#268 row 56) typed with a ``+`` in front, with or
    without spaces, dashes, dots or brackets: the number it holds is compared,
    not the text. A ``+`` MemberNo counts only when no record has a number
    form, so a pair decided by a number form is decided as before."""

    found = list(rows)
    forms = member_no_forms(phone_digits)
    return ([r for r in found if member_no_key(r.member_no) in forms]
            or [r for r in found if _plus_member_no(r) == phone_digits])


def near_member_no(member_no: str, phone_digits: str) -> bool:
    """#268 row 23: the MemberNo, as staff typed it (a ``+``, spaces, dashes,
    dots and brackets aside), is one slip away from a form of this phone."""

    typed = _PHONE_SEPARATORS_RE.sub("", member_no).removeprefix("+")
    return typed.isascii() and typed.isdigit() and any(one_slip_apart(typed, form) for form in member_no_forms(phone_digits))


OLDER_MEMBER_TYPES = ("MEMBER", "GUEST")
FILLER_BIRTHDAY = "2000-01-01"  # on many AutoCount members nobody asked (INT-AUT268-029)


def known_birthday_month(value: Any) -> int | None:
    """The month that may show two records are one person: None also for a
    placeholder date and for the filler birthday, which says nothing. (The
    member import still copies the filler as January, INT-AUT268-029.)"""

    if isinstance(value, str) and DATE_RE.fullmatch(value.strip()[:10]):
        value = value.strip()[:10]
        if value == FILLER_BIRTHDAY or dob_placeholder(value):
            return None
    return birthday_month(value)


def older_member_doubt(customer: ShopifyCustomer, phone_digits: str, member: Ac2Member, candidates: Iterable[Ac2Member]) -> str | None:
    """#268 row 53: None when the sign-up and this older member are the same
    person on their own data, else the first doubt. Same phone and partly the
    same name, and either the same email, whatever the birthday month
    (INT-AUT268-027), or no email in AutoCount and the same month
    (INT-AUT268-028). The name alone never links, however many words match.
    ``candidates``: every record the phone lookup returned. The end date is
    not a check (a returning member is still that member)."""

    if {member_no_key(r.member_no) for r in candidates} != {member_no_key(member.member_no)}:
        return "second_member"
    if (member.member_type or "").strip() not in OLDER_MEMBER_TYPES or (member.is_active or "").strip() != "T":
        return "type_or_inactive"
    own, status = phone_member_no(member.mobile_phone)
    if status == "invalid" or own not in (None, phone_digits) or (own is None and not phone_member_rows([member], phone_digits)):
        return "other_phone"
    typed_name = shopify_full_name(customer.first_name, customer.last_name)
    shorter, longer = sorted((name_words(typed_name), name_words(member.name)), key=len)
    if not shorter or not shorter <= longer:
        return "name"
    kept_email = email_key(member.email_address)
    same_email = kept_email is not None and kept_email == email_key(customer.email)
    if "@" in (member.email_address or "") and not same_email:
        return "other_email"  # also an email box with two addresses: not guessed
    typed_month, kept_month = known_birthday_month(customer.birthday_value), known_birthday_month(member.dob)
    if not same_email and None not in (typed_month, kept_month) and typed_month != kept_month:
        return "birthday_month"
    if not names_partly_match(typed_name, member.name):
        return "one_word"
    if not same_email and None in (typed_month, kept_month):
        return "no_email_no_month"  # an unknown month is never the same month
    return None


def decide_shopify_to_ac2(customer: ShopifyCustomer, phone_digits: str | None, candidates: Iterable[Ac2Member], window: timedelta = timedelta(days=1),
                          signed_up: datetime | None = None) -> Decision:
    """The no-review-queue rules for one Shopify registration. ``candidates``
    are AC2 rows found by phone. Email is never consulted.

    Round 7 (Owner): the record whose MemberNo is exactly the phone (round
    7c: the phone MemberNo or its 8 Singapore digits) decides by time alone:
    linked when its CreatedTime and ``signed_up`` (round 7c: the sign-up
    time, not Customer.createdAt) are at most ``window`` apart (either way),
    else neither linked nor created; two such records are a conflict. Name
    is not used there. The 2-word name rule is left only for records that
    hold the phone otherwise (MobilePhone, the 8 digits embedded in a longer
    MemberNo), where it chooses between a link and the shared-phone fallback
    MemberNo.

    #268 row 56: a MemberNo that is the phone typed with a ``+`` is the same
    number, so it never gets a second member. The name rule links it as
    before; where the answer would be a create, time decides as for the
    number forms.

    A CREATE without ``member_no`` takes AutoCount's own next number; a
    shared-phone CREATE carries the base MemberNo, whose free 2-9 variant the
    engine picks."""

    rows = list(candidates)
    if phone_digits is None:
        return Decision("CREATE", "no_phone_generator_member_no")
    hits = [r for r in rows if _phone_hit(r, phone_digits)]
    forms = member_no_forms(phone_digits)
    exact = [r for r in hits if member_no_key(r.member_no) in forms]
    if exact:
        return _decide_by_time(exact, window, signed_up)
    full_name = shopify_full_name(customer.first_name, customer.last_name)
    same = [r for r in hits if full_name_matches(full_name, r.name)]
    if len(same) == 1:
        return Decision("LINK", "phone_and_name_match", same[0].member_no)
    if len(same) > 1:
        # Shared-phone records: never guessed, never merged.
        return Decision("SKIP", "phone_on_multiple_records")
    plus = phone_member_rows(rows, phone_digits)
    if plus:
        return _decide_by_time(plus, window, signed_up)  # #268 row 56: never a second member
    if not hits:
        return Decision("CREATE", "new_member_phone", phone_digits)
    notes = name_fallback_notes(full_name, [r.name for r in hits])
    member_no = fallback_member_no(phone_digits, customer.first_name, customer.last_name)
    if member_no is None:
        # Owner round 2, Q1: no Latin letters -> phone + first free digit 2-9.
        return Decision("CREATE", "shared_phone_digit_fallback", phone_digits, notes)
    return Decision("CREATE", "shared_phone_name_fallback", member_no, notes)


# --------------------------------------------------------------------------
# #155 slice BF1: the one-off backfill of older sign-ups (pure rules)
# --------------------------------------------------------------------------

# Owner 11 and 12 Nov 2026 (G0 two-way backfill plan, sections 2.1 to 2.4 and
# Controller decisions 1 to 3): a ``member-mg`` sign-up from before the
# cutover with no AutoCount member becomes a member of the configured create
# type (live: GUEST); a customer with a legacy tag is never created; a
# shared family phone, both forms of one number, no phone, a malformed phone
# and no name are held for a person (a link in this ledger can never be
# removed, so nothing doubtful is linked or created).
LEGACY_TAG = "member-legacy"
# Fix round 1 (Controller ruling 3, fail closed): the tags the store treats as
# legacy (as the superseded member gateway read them), compared trimmed and
# case-insensitively. A fixed list, not a setting: a link is permanent, so a
# customer carrying any of them is never created as a new member.
LEGACY_TAGS = frozenset({"member-legacy", "xb member"})
BACKFILL_RUN_KIND = "backfill_registrations"
BACKFILL_RUN_PREFIX = "backfill-"
# Resumable: the numeric customer ID of the last customer a call finished,
# one cursor per mode (a dry run never moves the apply cursor).
BACKFILL_CURSORS = {True: "backfill_registrations_cursor", False: "backfill_registrations_dry_run_cursor"}
BACKFILL_DONE_MARK = "backfill_registrations_completed_at"
# The same file name as the type move and the member core use for their stop
# file, here in the sync's own state root; checked before every customer.
STOP_FILE = "STOP"
# The daily summary allows max_writes_per_run writes for each of its 15-minute
# runs in a clock hour; the backfill keeps every rolling 60 minutes within it.
RUNS_PER_HOUR = 60 // SCHEDULE_MINUTES
_CUSTOMER_NUMBER_RE = re.compile(r"^gid://shopify/Customer/([1-9][0-9]{0,19})$")
# Codes of a customer held for a person (the weekly list). ``coverage`` reads
# the latest of these per customer from the applied backfill runs.
BACKFILL_PERSON_CODES = frozenset({
    "backfill_signup_time_missing", "backfill_no_name", "backfill_no_phone", "backfill_phone_invalid",
    "backfill_memberno_conflict", "backfill_shared_phone", "backfill_phone_on_multiple_records",
    "backfill_legacy_needs_person", "backfill_member_linked_elsewhere", "backfill_text_unstorable",
    "backfill_member_no_phone_differs", "backfill_claim_pair_unlinked",
})


def has_legacy_tag(tags: Iterable[Any]) -> bool:
    """True when any tag is one of ``LEGACY_TAGS`` (trimmed, any case)."""

    return any(isinstance(tag, str) and tag.strip().casefold() in LEGACY_TAGS for tag in tags)


def customer_number(gid: Any) -> int | None:
    """The numeric part of a customer GID (Shopify numbers customers in the
    order they were made), or None for any other shape."""

    match = _CUSTOMER_NUMBER_RE.fullmatch(gid) if isinstance(gid, str) else None
    return int(match.group(1)) if match else None


def backfill_precheck(customer: ShopifyCustomer, cutover: datetime) -> str | None:
    """The reasons a tagged, unlinked customer needs no AutoCount lookup:
    signed up on or after the cutover (the live sync's own customers), or
    held for a person before any lookup (no sign-up time, no name, no phone,
    a malformed phone). None: the customer is looked up. The sign-up time is
    the live rule's: the ``membership.start_date`` metafield's creation
    time, else Customer.createdAt."""

    instant = customer.registration_at or customer.created_at
    if instant is None:
        return "backfill_signup_time_missing"
    if instant >= cutover:
        return "backfill_signed_up_after_cutover"
    if not name_words(shopify_full_name(customer.first_name, customer.last_name)):
        return "backfill_no_name"
    status = phone_member_no(customer.phone)[1]
    if status == "absent":
        return "backfill_no_phone"
    if status == "invalid":
        return "backfill_phone_invalid"
    return None


def decide_backfill(customer: ShopifyCustomer, phone_digits: str, candidates: Iterable[Ac2Member]) -> Decision:
    """One older sign-up against the AC2 rows found by its phone. Actions:
    LINK, CREATE or HOLD (a person decides; never linked, never created).

    * One member whose MemberNo is exactly the phone (``member_no_forms``):
      linked, with no time window and no name rule (these are old; the first
      link-up's rule), unless that member's own MobilePhone is a usable
      number other than the customer's phone (held: fix round 1, Controller
      ruling 4; the live sync and ``initial-link`` keep their rule). Both
      forms of the number: held.
    * Otherwise exactly one member holding the phone (MobilePhone, or the 8
      digits inside a longer MemberNo) under the same name (the 2-word rule):
      linked. More than one: held.
    * The phone held under another name (a shared family phone): held, not
      created with the fallback number (Controller decision 2).
    * No member holds the phone: created with MemberNo = the phone (the live
      rule), unless the customer carries a legacy tag (``LEGACY_TAGS``,
      held).
    """

    rows = list(candidates)
    hits = [r for r in rows if _phone_hit(r, phone_digits)]
    forms = member_no_forms(phone_digits)
    exact = [r for r in hits if member_no_key(r.member_no) in forms]
    if len(exact) > 1:
        return Decision("HOLD", "backfill_memberno_conflict", exact[0].member_no)
    if exact:
        own_phone, status = phone_member_no(exact[0].mobile_phone)
        if status == "ok" and own_phone != phone_digits:
            return Decision("HOLD", "backfill_member_no_phone_differs", exact[0].member_no)
        return Decision("LINK", "backfill_member_no", exact[0].member_no)
    full_name = shopify_full_name(customer.first_name, customer.last_name)
    same = [r for r in hits if full_name_matches(full_name, r.name)]
    if len(same) == 1:
        return Decision("LINK", "backfill_phone_and_name", same[0].member_no)
    if len(same) > 1:
        return Decision("HOLD", "backfill_phone_on_multiple_records")
    if hits:
        return Decision("HOLD", "backfill_shared_phone", None, name_fallback_notes(full_name, [r.name for r in hits]))
    if has_legacy_tag(customer.tags):
        return Decision("HOLD", "backfill_legacy_needs_person")
    return Decision("CREATE", "backfill_new_member_phone", phone_digits)


def sync_p1_payload(customer: ShopifyCustomer, name: str, digits: str | None, member_type: str, month: int | None, today: Callable[[], str]) -> dict[str, Any]:
    """The ``sync_p1`` create payload (shared by the live create and the
    backfill). RegisterDate is the sign-up date: the ``membership.start_date``
    value when it is a date, else the sign-up time (or Customer.createdAt) in
    Singapore, else ``today()`` (called only then)."""

    registered = customer.registration_value if isinstance(customer.registration_value, str) and DATE_RE.fullmatch(customer.registration_value) else None
    if registered is None:
        instant = customer.registration_at or customer.created_at
        registered = instant.astimezone(SGT).strftime("%Y-%m-%d") if instant else today()
    return {
        "profile": "sync_p1", "member_type": member_type, "name": name, "mobile_phone": digits, "email_address": customer.email or None,
        "register_date": registered, "dob": dob_from_month(month),
    }


# --------------------------------------------------------------------------
# #155 slice BF2a: AutoCount members -> Shopify (pure rules)
# --------------------------------------------------------------------------

# #268 row 85 (owner INT-AUT268-042): an online account is made only for a
# member nobody online may be, by the matching rule on both whole lists
# (``MatchDesk.look_everybody``). A sure pair is left for the morning's look at
# everybody, which makes the link; any doubt is held for a person. Create only
# with a usable email; the decline marker in AutoCount's Note stops a create.
BF2_RUN_KIND = "backfill_members"
BF2_RUN_PREFIX = "bf2-"  # not "backfill-": coverage reads that prefix as BF1
BF2_DRY_CALL_PREFIX = "bf2dry-"  # #268 PR-A: a dry-run call's id (it stores no run)
BF2_CURSORS = {True: "backfill_members_cursor", False: "backfill_members_dry_run_cursor"}
BF2_DONE_MARK = "backfill_members_completed_at"
BF2_STOP_FILE = "STOP-backfill-members"  # BF1's STOP stops it too
# #155 BF2c (F2): the stored ``stopped`` of an applied call that an uncaught
# error or an interrupt ended; the digest counts it as an unfinished call.
BF2_CALL_INTERRUPTED = "bf2_call_interrupted"
BF2_BACKFILL_TAG = "ac2-backfill"  # fixed, added in backfill mode only
BF2_SCAN_PAGE = 1000  # sync-member-scan TOP
BF2_SCAN_MAX_PAGES = 20  # a longer list is a read failure, never a partial pass
# An expiry before this date is a placeholder (as the 12 Nov VM count reads it).
EXPIRY_PLACEHOLDER_BEFORE = "2001-01-01"
# design 2.8: an uncertain create not found by email after this long is
# settled as not made; its member is eligible again from the next call or run.
UNCERTAIN_SETTLE_AFTER = timedelta(minutes=60)
# Codes counted without a ref (not a person's case). Every other bf2_ hold
# carries a keyed ref and the masked MemberNo (the person list).
BF2_COUNT_ONLY = frozenset({
    "bf2_already_linked", "bf2_claim_linked", "bf2_out_of_scope_type", "bf2_out_of_scope_inactive",
    "bf2_out_of_scope_expired", "bf2_phone_only_not_created", "bf2_left_for_morning_look",
})
# Calls stopped for an operator (exit 3).
BF2_OPERATOR_STOPS = ("bf2_create_uncertain", "bf2_create_rejected", "bf2_read_incomplete", "bf2_created_consent_unexpected")
# A Shopify create can carry the AutoCount Name only within these bounds.
SHOPIFY_NAME_MAX = 255
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# #155 BF2b (Controller ruling on BF2a Q4): an S6 row SKIPPED as out of scope
# is read again once this long has passed, at most this many a run (and only
# while the run's lookup batch has room), so a till member whose type moves
# to an in-scope type later is not skipped for good.
OUT_OF_SCOPE_RECHECK_AFTER = timedelta(hours=24)
OUT_OF_SCOPE_REQUEUE_PER_RUN = 10
# #155 BF2b (Controller answer N2): unparsable ChangeLog Member rows skipped
# (counted, alerted) in one run; one more stops the read as before.
CHANGELOG_UNPARSED_SKIP_MAX = 5
# #155 BF2c (F4): the same bound over a rolling 24 hours. The watermark
# CHANGELOG_UNPARSED_SKIPS holds the times of the skips of the last 24 hours
# (a JSON list, at most CHANGELOG_UNPARSED_SKIP_MAX), written in the same
# transaction as the skip.
CHANGELOG_UNPARSED_SKIP_WINDOW = timedelta(hours=24)
CHANGELOG_UNPARSED_SKIPS = "changelog_unparsed_skipped_at"
# #268 AC member import, PR-A (G0 design 1 Dec 2026, section 2: clean matches
# only). Fixed lists, compared after casefold (names: spaces collapsed too).
# H5: an email whose local part is one of these, or whose domain is in the
# config's ``import_refused_email_domains``, is a staff or shop placeholder:
# the member is held (no account on it).
IMPORT_PLACEHOLDER_EMAIL_LOCAL_PARTS = frozenset({"na", "nil", "none", "no", "noemail", "nomail", "null", "test", "xxx", "abc", "-", "."})
# H6: a whole name that is one of these is a till placeholder: held.
IMPORT_PLACEHOLDER_NAMES = frozenset({"cash", "cash sales", "walk in", "walkin", "customer", "guest", "member", "test", "staff", "na", "nil"})
# H7: a MEMBER whose expiry is blank, unparseable or before this date is
# held (the tags tool reads such an expiry as unreadable and never tags it).
IMPORT_MEMBER_EXPIRY_READABLE_FROM = "2020-01-01"
IMPORT_EXPIRY_TYPE = "MEMBER"
IMPORT_REFUSED_EMAIL_DOMAINS_MAX = 20
_IMPORT_DOMAIN_RE = re.compile(r"^[a-z0-9.-]{3,253}$")
# #268 row 41: a birth date before this is AutoCount's placeholder
# (1753-01-01, 1900-01-01), never a birthday. 2000-01-01 is kept: the sync
# itself writes 2000-MM-01 for a sign-up's birthday month.
DOB_PLACEHOLDER_BEFORE = "1901-01-01"
# C1: the only marketing state an imported customer may have.
IMPORT_CONSENT_STATE = "NOT_SUBSCRIBED"


def usable_email(value: Any) -> str | None:
    """The trimmed email when usable (``USABLE_EMAIL_RE``, at most 254
    characters), else None. Compared elsewhere only after casefold.
    Fix round 1 (G2 B1): printable ASCII only, the bridge's own set
    (``[!-~]``), so no email Python calls usable is refused there;
    any other character (accented, full-width, zero-width, BOM, control)
    counts as no usable email, everywhere. The bridge asks less of the domain.
    BF2b (G2 LATER 7): only spaces are trimmed, as the bridge's SQL
    ``LTRIM/RTRIM`` trims; a tab or line break around the email is kept, so
    the email is unusable here too (fail closed: Python and AutoCount see the
    same set of emails)."""

    if not isinstance(value, str):
        return None
    text = value.strip(" ")
    if not (text.isascii() and text.isprintable()):
        return None
    return text if len(text) <= EMAIL_MAX_LENGTH and USABLE_EMAIL_RE.fullmatch(text) else None


def email_key(value: Any) -> str | None:
    """Trim + casefold of a usable email (the only way two emails compare)."""

    text = usable_email(value)
    return None if text is None else text.casefold()


def member_scope_code(member: Ac2Member, member_types: Iterable[str], today_sgt: str) -> str | None:
    """None when the member is in scope (design 2.2), else the count code.
    Fail closed: a missing or unknown type, a flag other than ``T`` and an
    unreadable expiry are out of scope. Expiry: blank, before 2001-01-01 (a
    placeholder) or today (Singapore date) or later is in scope."""

    kind = member.member_type.strip() if isinstance(member.member_type, str) else None
    if kind is None or kind not in tuple(member_types):
        return "bf2_out_of_scope_type"
    if not isinstance(member.is_active, str) or member.is_active.strip() != "T":
        return "bf2_out_of_scope_inactive"
    expiry = member.expiry_date
    if expiry is None or (isinstance(expiry, str) and not expiry.strip()):
        return None
    if not isinstance(expiry, str) or not DATE_RE.fullmatch(expiry.strip()):
        return "bf2_out_of_scope_expired"
    expiry = expiry.strip()
    if expiry < EXPIRY_PLACEHOLDER_BEFORE or expiry >= today_sgt:
        return None
    return "bf2_out_of_scope_expired"


def member_expiry_unreadable(member: Ac2Member) -> bool:
    """#268 PR-A (design 2.1 H7): a ``MEMBER`` whose expiry is blank, not a
    real ``YYYY-MM-DD`` date, or before 2020-01-01: the tags tool's own
    "unreadable" line, so the member would get no 15% online. Other types
    (GUEST) are never caught here."""

    kind = member.member_type.strip() if isinstance(member.member_type, str) else None
    if kind != IMPORT_EXPIRY_TYPE:
        return False
    expiry = member.expiry_date.strip() if isinstance(member.expiry_date, str) else None
    return not expiry or not _is_date(expiry) or expiry < IMPORT_MEMBER_EXPIRY_READABLE_FROM


def email_placeholder(email: Any, refused_domains: Iterable[str] | None) -> bool:
    """#268 PR-A (design 2.1 H5): a usable email whose local part (casefold)
    is a placeholder word, or whose domain (casefold) is exactly one of the
    refused domains (a subdomain is another domain)."""

    key = email_key(email)
    if key is None:
        return False
    local_part, _, domain = key.rpartition("@")
    return local_part in IMPORT_PLACEHOLDER_EMAIL_LOCAL_PARTS or domain in tuple(refused_domains or ())


def name_placeholder(name: Any) -> bool:
    """#268 PR-A (design 2.1 H6): the whole name (casefold, spaces collapsed)
    is a till placeholder such as "Cash" or "Walk In"."""

    return isinstance(name, str) and " ".join(name.casefold().split()) in IMPORT_PLACEHOLDER_NAMES


def shopify_name_issue(name: Any) -> bool:
    """True when the AutoCount Name cannot become the customer's first name:
    blank (no word), longer than Shopify's 255, or holding a control
    character."""

    return (not isinstance(name, str) or not name_words(name) or len(name.strip()) > SHOPIFY_NAME_MAX
            or bool(_CONTROL_RE.search(name)))


def dob_placeholder(dob: Any) -> bool:
    """#268 row 41: a DOB that is a date but nobody's birthday: before
    ``DOB_PLACEHOLDER_BEFORE`` (AutoCount's 1753-01-01 and 1900-01-01). No
    other year is judged, a future one included: only the month matters
    (owner, 22 Dec 2026)."""

    return isinstance(dob, str) and bool(DATE_RE.fullmatch(dob[:10])) and dob[:10] < DOB_PLACEHOLDER_BEFORE


def birthday_metafield_value(dob: Any, field_type: str) -> str | None:
    """The birthday month metafield value from AutoCount's DOB
    (``YYYY-MM-DD``): the English month NAME for ``single_line_text_field``
    (the store's choice list), the number for ``number_integer``; None when
    there is no usable month or the date is a placeholder
    (``dob_placeholder``)."""

    if not isinstance(dob, str) or not DATE_RE.fullmatch(dob[:10]) or dob_placeholder(dob):
        return None
    month = int(dob[5:7])
    if not 1 <= month <= 12:
        return None
    return MONTH_NAMES[month - 1] if field_type == "single_line_text_field" else str(month)


def build_customer_input(*, name: str, email: str, phone_digits: str | None, member_no: str, dob: Any, tags: Iterable[str],
                         member_no_field: Mapping[str, str], birthday_field: Mapping[str, str]) -> dict[str, Any]:
    """The one ``CustomerInput`` the sync sends (design 2.4): ``firstName``
    (the whole AutoCount Name), ``email`` (required), ``phone`` only when
    the member has a usable phone, ``tags`` and ``metafields`` (MemberNo,
    and the birthday month when the DOB has one). Nothing else: no consent,
    note, locale, address or tax key can be sent."""

    if usable_email(email) is None:
        raise dl.DirectLocalError("shopify_customer_input_invalid")
    customer_input: dict[str, Any] = {"firstName": name, "email": usable_email(email), "tags": list(dict.fromkeys(tags))}
    if phone_digits is not None:
        customer_input["phone"] = e164(phone_digits)
    metafields = [{"namespace": member_no_field["namespace"], "key": member_no_field["key"], "type": member_no_field["type"], "value": member_no.strip()}]
    value = birthday_metafield_value(dob, birthday_field["type"])
    if value is not None:
        metafields.append({"namespace": birthday_field["namespace"], "key": birthday_field["key"], "type": birthday_field["type"], "value": value})
    customer_input["metafields"] = metafields
    return customer_input


# Classes decided before the contact checks: no "unusable email" note.
BF2_PRE_SCOPE_CODES = frozenset({"bf2_already_linked", "bf2_claim_linked", "bf2_member_held_by_open_write",
                                 "bf2_out_of_scope_type", "bf2_out_of_scope_inactive", "bf2_out_of_scope_expired",
                                 "bf2_member_expiry_unreadable"})
_SG_WINDOW_RE = re.compile(r"(?=([3689][0-9]{7}))")


class Bf2Index:
    """The scanned member list, ordered by MemberNo key (trim + casefold,
    the cursor's order), with the AutoCount-side sharing checks: members per
    MemberNo key, per email in the box (``_typed_emails``), and per phone the
    sync's own rule (``_phone_hit``) would see."""

    def __init__(self, members: Iterable[Ac2Member]):
        self.ordered = sorted(members, key=lambda m: (member_no_key(m.member_no), m.member_no))
        self.by_key: dict[str, list[Ac2Member]] = {}
        self.by_email: dict[str, set[str]] = {}
        self._by_phone: dict[str, set[int]] = {}
        for position, member in enumerate(self.ordered):
            key = member_no_key(member.member_no)
            self.by_key.setdefault(key, []).append(member)
            for mail in _typed_emails(member.email_address):
                self.by_email.setdefault(mail, set()).add(key)
            for digits in self._phone_candidates(member):
                self._by_phone.setdefault(digits, set()).add(position)

    def __repr__(self) -> str:
        return "Bf2Index()"

    @staticmethod
    def _phone_candidates(member: Ac2Member) -> set[str]:
        """Every phone ``_phone_hit`` could match for this member: its
        MobilePhone, its MemberNo as a phone, and every Singapore 8 digits
        inside its MemberNo (each checked again in ``phone_shared``)."""

        found = {phone_member_no(member.mobile_phone)[0]}
        key = member_no_key(member.member_no)
        if key.isdigit() and key.isascii():
            found.add(key)
            if _SG_LOCAL_RE.fullmatch(key):
                found.add("65" + key)
        found |= {_plus_member_no(member), _typed_sg_member_no(member)}  # not read by _phone_hit
        found |= {"65" + window for window in _SG_WINDOW_RE.findall(member.member_no)}
        found.discard(None)
        return found

    def phone_shared(self, member: Ac2Member, digits: str) -> bool:
        """Another member (another MemberNo key) holds this phone: by the
        sync's phone rule, or as a ``+`` MemberNo or a Singapore number typed
        any other way, also when that member's MobilePhone is another number
        (#268 rows 43 and 58)."""

        return any(_phone_hit(other, digits) or digits in (_plus_member_no(other), _typed_sg_member_no(other))
                   for other in self._others(member, digits))

    def _others(self, member: Ac2Member, digits: str) -> Iterator[Ac2Member]:
        own = member_no_key(member.member_no)
        return (other for other in (self.ordered[p] for p in self._by_phone.get(digits, ())) if member_no_key(other.member_no) != own)

    def number_extended(self, member: Ac2Member, digits: str) -> bool:
        """#268 row 41: the phone read from a foreign MemberNo is another
        member's phone with a digit 2-9 added (how staff key a second person
        on one number), so it is nobody's phone."""

        return _ac2_phone(member) is None and digits[-1] in "23456789" and self.phone_shared(member, digits[:-1])

    def starts_with_sg_number(self, member: Ac2Member, digits: str) -> bool:
        """#268 row 44: the phone read from a foreign MemberNo starts with
        another member's Singapore 8 digits, so it is that number with digits
        added, not a phone. A member who only has those 8 digits inside a
        foreign number of their own does not hold them: real foreign numbers
        can share their first digits. A Singapore MemberNo typed with gaps,
        brackets, dashes or words holds them too (rows 49 and 58; not read by
        _phone_hit)."""

        if _ac2_phone(member) is not None or not _SG_LOCAL_RE.fullmatch(digits[:8]):
            return False
        holder = "65" + digits[:8]
        return any(_typed_sg_member_no(other) == holder or (_phone_hit(other, holder) and (
                       phone_member_no(other.mobile_phone)[0] == holder or _foreign_member_no(other) in (None, holder)))
                   for other in self._others(member, holder))

    def number_held(self, member: Ac2Member, digits: str) -> bool:
        """The phone is another member's, or made from another member's."""

        return self.phone_shared(member, digits) or self.number_extended(member, digits) or self.starts_with_sg_number(member, digits)


def scan_all_members(ac2: Any) -> list[Ac2Member]:
    """The whole member list, page by page (keyset on MemberNo). A list
    longer than the page bound, or a page that does not advance, is a read
    failure: nothing is decided on part of the list."""

    members: list[Ac2Member] = []
    after = ""
    for _ in range(BF2_SCAN_MAX_PAGES):
        page = ac2.member_scan(after)
        members.extend(page)
        if len(page) < BF2_SCAN_PAGE:
            return members
        if page[-1].member_no == after:
            break
        after = page[-1].member_no
    raise dl.DirectLocalError("bf2_scan_incomplete")


# --------------------------------------------------------------------------
# ChangeLog insert XML
# --------------------------------------------------------------------------

_XML_FIELDS = {"memberno": "member_no", "name": "name", "mobilephone": "mobile_phone", "emailaddress": "email_address", "dob": "dob"}


def parse_changelog_member(xml_text: Any) -> Ac2Member | None:
    """The member of one ChangeLog insert row (the full row as XML). Columns
    may be child elements or attributes; names compare case-insensitively.
    None when the XML is unusable or has no MemberNo."""

    if not isinstance(xml_text, str) or not xml_text.strip() or len(xml_text) > 65_536 or "<!DOCTYPE" in xml_text.upper():
        return None
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    values: dict[str, str] = {}

    def collect(element: ET.Element) -> None:
        for name, value in element.attrib.items():
            key = _XML_FIELDS.get(name.rsplit("}", 1)[-1].lower())
            if key and key not in values:
                values[key] = value
        for child in element:
            key = _XML_FIELDS.get(child.tag.rsplit("}", 1)[-1].lower())
            if key and key not in values and child.text is not None:
                values[key] = child.text
            collect(child)

    collect(root)
    member_no = values.get("member_no")
    if not member_no or not member_no.strip():
        return None
    dob = values.get("dob")
    return Ac2Member(member_no, values.get("name"), values.get("mobile_phone"), values.get("email_address"), dob[:10] if dob else None)


# --------------------------------------------------------------------------
# #155 slice FH1: the forms watch (count only; design B8, B9, B12)
# --------------------------------------------------------------------------
# Shopify Forms attaches a sign-up to an existing customer by phone and drops
# the typed email and the member tags. The owner's copy Flow (design section
# 6.1) writes what was typed onto that customer as six text metafields plus a
# tag; the sync reads them, classifies each new submission and counts. FH1
# writes nothing to Shopify or AutoCount. These names are constants, not
# settings: the Flow and this code must agree on them.

FORMS_NAMESPACE = "xb_form"
FORMS_KEYS = ("submission_id", "submitted_at", "email", "phone", "first_name", "birthday_month")
FORMS_TAG = "xb-form-signup"
FORMS_WATERMARK = "forms_watch_updated_day"  # the Singapore date of the last clean read
FORMS_SEEN_PREFIX = "forms_seen:"  # + keyed digest of the submission id; value "<code>|<decided time>"
FORMS_SEEN_DAYS = 120  # seen-marks older than this are pruned (never a K9 mark: see forms_watch)
# #155 FH1b (G2 L5): a submitted_at more than this ahead of the run is refused (K9), and a valid
# record is skipped once older than FORMS_SEEN_DAYS - FORMS_FUTURE_DAYS, so its mark (made at most
# this much before its submitted_at) is always still there while the record can be classified.
FORMS_FUTURE_DAYS = 1
FORMS_SKIP_DAYS = FORMS_SEEN_DAYS - FORMS_FUTURE_DAYS
# #155 FH1b (G2 L1): the read position inside a read day, kept across runs: JSON
# {"day": <read day>, "after": <the cursor of the last customer fully processed>}.
FORMS_CURSOR_MARK = "forms_watch_cursor"
# The sign-up signal for the daily summary's forms_flow_silent WARN (no
# schema change): the number of sign-up rows in shopify_pending at the last
# forms step, and the time the forms step last saw that number grow.
FORMS_SIGN_UPS_MARK = "forms_sign_up_rows"
FORMS_LAST_SIGN_UP_MARK = "forms_last_sign_up_at"
# shopify_pending rows that are not a new sign-up (an old customer updated).
FORMS_NOT_SIGN_UP_CODES = ("registered_before_cutover", "registration_tag_absent")
FORMS_VALUE_MAX = 254  # every metafield value (a usable email is at most 254)
FORMS_SUBMISSION_ID_RE = re.compile(r"^[!-~]{1,64}$")  # printable ASCII, no space
FORMS_FIRST_NAME_MAX = 100
# Outcome codes: exactly one per new record (they add up to forms_records_new).
FORMS_OUTCOME_CODES = ("forms_ok", "forms_would_heal_tags", "forms_would_heal", "forms_left_used", "forms_other_person",
                       "forms_held_name_unclear", "forms_held_email_elsewhere", "forms_unclassified", "forms_record_invalid")
# Class codes counted beside the outcome (K2, K3 of the design's table).
FORMS_CLASS_CODES = ("forms_same_email_tags_missing", "forms_attached_by_phone")
# Counted with a keyed c- ref (a person may want to look): never an alert.
FORMS_REF_CODES = frozenset({"forms_held_name_unclear", "forms_held_email_elsewhere", "forms_other_person", "forms_unclassified"})
# Design B12: the one number for the Controller ("not healed").
FORMS_NOT_HEALED_CODES = ("forms_left_used", "forms_held_name_unclear", "forms_held_email_elsewhere", "forms_other_person", "forms_unclassified")
FORMS_WOULD_HEAL_CODES = ("forms_would_heal", "forms_would_heal_tags")


def has_tag(tags: Iterable[Any], tag: str) -> bool:
    """The exact tag, compared trimmed and case-insensitively (Shopify's tag
    search is only a candidate list: its exactness is not documented)."""

    wanted = tag.strip().casefold()
    return any(isinstance(t, str) and t.strip().casefold() == wanted for t in tags)


@dataclass(frozen=True)
class FormsCustomer:
    """One customer of the forms read: the fields of the pinned query as
    read (the unused fields raw, so the test below can fail safe)."""

    gid: str
    first_name: Any
    last_name: Any
    email: Any
    phone: Any
    tags: tuple[str, ...]
    number_of_orders: Any
    amount_spent: Any
    can_delete: Any
    state: Any
    metafields: tuple[tuple[Any, Any], ...] | None  # (key, value) pairs; None when the list was not readable

    def __repr__(self) -> str:  # never render customer data
        return "FormsCustomer()"


@dataclass(frozen=True)
class FormsRecord:
    submission_id: str
    submitted_at: datetime
    email: str
    phone_digits: str
    first_name: str
    birthday_month: int | None

    def __repr__(self) -> str:  # never render what the person typed
        return "FormsRecord()"


@dataclass(frozen=True)
class FormsDecision:
    outcome: str  # one of FORMS_OUTCOME_CODES
    class_code: str | None = None  # FORMS_CLASS_CODES, counted beside the outcome
    email_check: bool = False  # K3 on an unused customer: the K6 read decides


def parse_forms_record(metafields: tuple[tuple[Any, Any], ...] | None) -> FormsRecord | None:
    """The copy record, strictly: exactly the six keys, each once, each a
    string of at most FORMS_VALUE_MAX characters; ``submission_id`` 1-64
    printable ASCII; ``submitted_at`` an RFC 3339 instant with an offset;
    ``email`` usable; ``phone`` a phone ``phone_member_no`` accepts;
    ``first_name`` 1-100 characters; ``birthday_month`` empty or a month
    ``birthday_month`` reads. Anything else is None (``forms_record_invalid``)."""

    if metafields is None:
        return None
    values: dict[str, str] = {}
    for key, value in metafields:
        if key not in FORMS_KEYS or key in values or not isinstance(value, str) or len(value) > FORMS_VALUE_MAX:
            return None
        values[key] = value
    if set(values) != set(FORMS_KEYS):
        return None
    submitted_at = dl.parse_created_at(values["submitted_at"])
    email = usable_email(values["email"])
    digits, phone_status = phone_member_no(values["phone"])
    month_text = values["birthday_month"]
    month = birthday_month(month_text) if month_text.strip() else None
    if (not FORMS_SUBMISSION_ID_RE.fullmatch(values["submission_id"]) or submitted_at is None or email is None or phone_status != "ok"
            or not 1 <= len(values["first_name"]) <= FORMS_FIRST_NAME_MAX or (month_text.strip() and month is None)):
        return None
    return FormsRecord(values["submission_id"], submitted_at, email, digits, values["first_name"], month)


def _zero_count(value: Any) -> bool:
    return (isinstance(value, str) and value == "0") or (isinstance(value, int) and not isinstance(value, bool) and value == 0)


def _zero_amount(value: Any) -> bool:
    if isinstance(value, int) and not isinstance(value, bool):
        return value == 0
    return isinstance(value, str) and re.fullmatch(r"-?0+(?:\.0+)?", value) is not None


def forms_unused(customer: FormsCustomer) -> bool:
    """Design B9: the account was never used only when every field says so:
    ``numberOfOrders`` "0", ``amountSpent.amount`` zero, ``canDelete`` true
    and ``state`` DISABLED (never signed in). Any field missing, null,
    unreadable or with another value means used (fail safe)."""

    amount = customer.amount_spent.get("amount") if isinstance(customer.amount_spent, dict) else None
    return (_zero_count(customer.number_of_orders) and _zero_amount(amount) and customer.can_delete is True
            and customer.state == "DISABLED")


def decide_forms(customer: FormsCustomer, record: FormsRecord) -> FormsDecision:
    """Design B8 (FH1 column) for one new record on customer C (E, P, F: the
    typed email, phone and first name). Emails compare only by ``email_key``;
    phones only by ``phone_member_no`` digits; names only by ``name_words``.

    K1 C's email is E and C has member-mg: ``forms_ok``.
    K2 C's email is E, member-mg missing: unused -> ``forms_would_heal_tags``, else ``forms_left_used``.
    K7 C's phone is not P (and C's email is not E): ``forms_unclassified``.
    K5 C's full name or F has no word: ``forms_held_name_unclear``.
    K4 a word of F is not a word of C's full name: ``forms_other_person``.
    K3 otherwise: used -> ``forms_left_used``; unused -> ``forms_would_heal``
       unless the K6 read (``email_check``) finds E on another customer."""

    unused = forms_unused(customer)
    customer_email = email_key(customer.email)
    if customer_email is not None and customer_email == email_key(record.email):
        if has_tag(customer.tags, REGISTRATION_TAG):
            return FormsDecision("forms_ok")
        return FormsDecision("forms_would_heal_tags" if unused else "forms_left_used", "forms_same_email_tags_missing")
    customer_digits = phone_member_no(customer.phone)[0]
    if customer_digits is None or customer_digits != record.phone_digits:
        return FormsDecision("forms_unclassified")
    typed = name_words(record.first_name)
    held = name_words(shopify_full_name(customer.first_name, customer.last_name))
    if not typed or not held:
        return FormsDecision("forms_held_name_unclear")
    if not typed <= held:
        return FormsDecision("forms_other_person")
    if not unused:
        return FormsDecision("forms_left_used", "forms_attached_by_phone")
    return FormsDecision("forms_would_heal", "forms_attached_by_phone", email_check=True)


# --------------------------------------------------------------------------
# Sync ledger
# --------------------------------------------------------------------------

LEDGER_SCHEMA = """
CREATE TABLE meta(
  id INTEGER PRIMARY KEY CHECK (id = 1), ledger_id TEXT NOT NULL, autocount_book TEXT NOT NULL,
  store_gid TEXT NOT NULL, shop_domain TEXT NOT NULL, ref_key TEXT NOT NULL CHECK (length(ref_key) = 64), created_at TEXT NOT NULL,
  CHECK (autocount_book IN ('AED_TESTINGAPI', 'AED_XBOUNDARIES')));
CREATE TABLE links(
  customer_gid TEXT NOT NULL UNIQUE, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL UNIQUE,
  origin TEXT NOT NULL CHECK (origin IN ('created_in_ac2', 'created_in_shopify', 'matched')),
  code TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE writes(
  write_id TEXT PRIMARY KEY, direction TEXT NOT NULL CHECK (direction IN ('shopify_to_ac2', 'ac2_to_shopify')),
  customer_gid TEXT, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('INTENT', 'DONE', 'NOT_WRITTEN', 'REJECTED', 'UNCERTAIN', 'RESOLVED')),
  code TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, intent_digest TEXT);
CREATE TABLE changelog_seen(id INTEGER PRIMARY KEY, seen_at TEXT NOT NULL);
CREATE TABLE watermarks(name TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE member_snapshots(
  member_no_key TEXT PRIMARY KEY, changelog_id INTEGER NOT NULL, digest TEXT NOT NULL, first_seen_at TEXT NOT NULL);
CREATE TABLE ac2_pending(
  member_no_key TEXT PRIMARY KEY, member_no TEXT NOT NULL, changelog_id INTEGER NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('PENDING', 'DONE', 'SKIPPED')), code TEXT, checks INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
CREATE TABLE shopify_pending(
  customer_gid TEXT PRIMARY KEY, state TEXT NOT NULL CHECK (state IN ('PENDING', 'DONE', 'SKIPPED')),
  code TEXT, checks INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
CREATE TABLE runs(run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, summary TEXT);
CREATE TRIGGER meta_immutable BEFORE UPDATE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER meta_no_delete BEFORE DELETE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER links_immutable BEFORE UPDATE ON links BEGIN SELECT RAISE(ABORT, 'link_immutable'); END;
CREATE TRIGGER links_no_delete BEFORE DELETE ON links BEGIN SELECT RAISE(ABORT, 'link_immutable'); END;
CREATE TRIGGER writes_no_delete BEFORE DELETE ON writes BEGIN SELECT RAISE(ABORT, 'write_immutable'); END;
CREATE TRIGGER writes_binding_immutable BEFORE UPDATE OF write_id, direction, member_no, member_no_key, created_at, intent_digest ON writes
  BEGIN SELECT RAISE(ABORT, 'write_immutable'); END;
CREATE TRIGGER writes_transition BEFORE UPDATE OF state ON writes
  WHEN NOT ((OLD.state = 'INTENT' AND NEW.state IN ('DONE', 'NOT_WRITTEN', 'REJECTED', 'UNCERTAIN'))
         OR (OLD.state = 'UNCERTAIN' AND NEW.state = 'RESOLVED'))
  BEGIN SELECT RAISE(ABORT, 'write_transition_invalid'); END;
CREATE TRIGGER snapshots_no_delete BEFORE DELETE ON member_snapshots BEGIN SELECT RAISE(ABORT, 'snapshot_immutable'); END;
"""
# v1 -> v2, additive only: the nullable intent digest (older rows keep NULL
# and are never linked on resolution), the seen-ID table, and the digest in
# the binding trigger.
_LEDGER_V2_MIGRATION = (
    "ALTER TABLE writes ADD COLUMN intent_digest TEXT",
    "CREATE TABLE changelog_seen(id INTEGER PRIMARY KEY, seen_at TEXT NOT NULL)",
    "DROP TRIGGER writes_binding_immutable",
    "CREATE TRIGGER writes_binding_immutable BEFORE UPDATE OF write_id, direction, member_no, member_no_key, created_at, intent_digest ON writes "
    "BEGIN SELECT RAISE(ABORT, 'write_immutable'); END",
)


# #268 AC member import, PR-B (G0 design 3.4 and 5, I3): the link void
# sidecar. Its own file beside the ledger (never a ledger schema bump: a
# reader on an older commit never opens it and keeps seeing the link, the
# status quo). It holds the readers-ready mark (meta), one row per void and
# the links made again for a voided member (``relinks``: the ledger's
# ``links`` keeps one row per MemberNo and is never updated or deleted).
# Nothing in it is ever changed or deleted. File never made = no voids
# (``ANSWER_FILES``).
LINK_VOIDS_FILE = "link_voids.sqlite3"
LINK_VOIDS_VERSION = 1
LINK_VOID_READER_VERSION = 1  # the readers this code ships (sync, digest, coverage, report, tags, member core, probe)
LINK_VOIDS_SCHEMA = """
CREATE TABLE meta(
  id INTEGER PRIMARY KEY CHECK (id = 1), sync_ledger_id TEXT NOT NULL, reader_version INTEGER NOT NULL,
  readers_ready_at TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE link_voids(
  void_id TEXT PRIMARY KEY, customer_gid TEXT NOT NULL UNIQUE, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL,
  link_origin TEXT NOT NULL, link_code TEXT NOT NULL, link_source TEXT NOT NULL CHECK (link_source IN ('links', 'relinks')),
  customer_read TEXT NOT NULL CHECK (customer_read = 'not_found'), created_at TEXT NOT NULL);
CREATE TABLE relinks(
  customer_gid TEXT NOT NULL UNIQUE, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL,
  origin TEXT NOT NULL CHECK (origin IN ('created_in_ac2', 'created_in_shopify', 'matched')),
  code TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TRIGGER meta_immutable BEFORE UPDATE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER meta_no_delete BEFORE DELETE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER link_voids_immutable BEFORE UPDATE ON link_voids BEGIN SELECT RAISE(ABORT, 'link_void_immutable'); END;
CREATE TRIGGER link_voids_no_delete BEFORE DELETE ON link_voids BEGIN SELECT RAISE(ABORT, 'link_void_immutable'); END;
CREATE TRIGGER relinks_immutable BEFORE UPDATE ON relinks BEGIN SELECT RAISE(ABORT, 'link_immutable'); END;
CREATE TRIGGER relinks_no_delete BEFORE DELETE ON relinks BEGIN SELECT RAISE(ABORT, 'link_immutable'); END;
"""
LINK_COLUMNS = "customer_gid, member_no, member_no_key, origin, code, created_at"
Pair = tuple[str, str]  # (customer GID, MemberNo key)
# Every link a reader may use: the ledger's links and the relinks, less every
# voided customer. With no sidecar a reader runs LINKS_SQL, exactly as before.
LINKS_SQL = f"SELECT {LINK_COLUMNS} FROM links"
EFFECTIVE_LINKS_SQL = (
    f"SELECT {LINK_COLUMNS} FROM main.links WHERE customer_gid NOT IN (SELECT customer_gid FROM lv.link_voids) "
    f"UNION ALL SELECT {LINK_COLUMNS} FROM lv.relinks WHERE customer_gid NOT IN (SELECT customer_gid FROM lv.link_voids)"
)
# Import links a void may cover: exactly what the undo report lists (a create
# by backfill-members, or its uncertain create later found and linked).
IMPORT_LINK_CODES = frozenset({"bf2_created", "uncertain_write_found"})


def _check_link_voids(conn: sqlite3.Connection) -> None:
    """The attached sidecar ``lv``: this version, one meta row, and bound to
    this sync ledger (a sidecar copied from another state root is refused)."""

    if conn.execute("PRAGMA lv.user_version").fetchone()[0] != LINK_VOIDS_VERSION:
        raise dl.DirectLocalError("link_voids_version_unknown")
    sidecar = conn.execute("SELECT sync_ledger_id FROM lv.meta WHERE id = 1").fetchone()
    ledger = conn.execute("SELECT ledger_id FROM main.meta WHERE id = 1").fetchone()
    if sidecar is None or ledger is None or sidecar[0] != ledger[0]:
        raise dl.DirectLocalError("link_voids_binding_mismatch")


def attach_link_voids_read_only(conn: sqlite3.Connection, root: str | Path) -> bool:
    """For a reader's ``mode=ro`` ledger connection (another tool's, the
    digest's, the report's): attach the sidecar as ``lv``, also ``mode=ro``,
    and check it. False when it was never made (no voids). Any other problem
    is a refusal, never "no voids"."""

    path = Path(root) / LINK_VOIDS_FILE
    if not answer_file_there(conn, root, LINK_VOIDS_FILE):
        return False
    try:
        conn.execute("ATTACH DATABASE ? AS lv", (path.resolve().as_uri() + "?mode=ro",))
    except sqlite3.Error:
        raise dl.DirectLocalError("link_voids_unreadable") from None
    try:
        _check_link_voids(conn)
    except sqlite3.Error:
        raise dl.DirectLocalError("link_voids_unreadable") from None
    return True


# #268 row 22 undo (owner INT-AUT268-008; Controller option A, 22 Dec 2026):
# the hand-link undo sidecar. Its own file beside the ledger, for the same
# reason as the void sidecar: a reader on an older commit never opens it, so
# it is made (the readers-ready mark) only once every member tool runs this
# code, and ``link-pair --apply`` and ``--undo --apply`` refuse before then.
# It holds one row per undone link (of any kind since row 60) and the
# pairs ``link-pair`` linked again after an undo (``pair_relinks``: the
# ledger's ``links`` keeps its row and is never changed). Nothing in it is
# ever changed or deleted. File never made = no undos (``ANSWER_FILES``).
#
# Every reader (``read_effective_links``: the digest, coverage, the missed-
# match list, the tags tool, the member core and the probe) drops an undone
# link. The sync's own decisions (``SyncLedger.link_for_gid`` and
# ``link_for_member``) keep seeing it, so the sync never links either side
# again, never creates for the customer and never re-decides the pair: only
# another explicit ``link-pair`` links them again. With the matching rule on
# (row 83) that may also be the right partner of either side.
LINK_UNDOS_FILE = "link_undos.sqlite3"
LINK_UNDOS_VERSION = 1
LINK_UNDO_READER_VERSION = 1  # the readers this code ships (sync, digest, coverage, missed matches, tags, member core, probe)
LINK_UNDOS_SCHEMA = """
CREATE TABLE meta(
  id INTEGER PRIMARY KEY CHECK (id = 1), sync_ledger_id TEXT NOT NULL, reader_version INTEGER NOT NULL,
  readers_ready_at TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE link_undos(
  undo_id TEXT PRIMARY KEY, customer_gid TEXT NOT NULL, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL,
  link_source TEXT NOT NULL CHECK (link_source IN ('links', 'relinks', 'pair_relinks')),
  link_code TEXT NOT NULL CHECK (length(link_code) BETWEEN 1 AND 80), link_created_at TEXT NOT NULL, created_at TEXT NOT NULL,
  UNIQUE (customer_gid, link_source, link_created_at));
CREATE TABLE pair_relinks(
  customer_gid TEXT NOT NULL UNIQUE, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL,
  origin TEXT NOT NULL CHECK (origin = 'matched'), code TEXT NOT NULL CHECK (code = 'owner_link_after_skip'), created_at TEXT NOT NULL);
CREATE TRIGGER meta_immutable BEFORE UPDATE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER meta_no_delete BEFORE DELETE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER link_undos_immutable BEFORE UPDATE ON link_undos BEGIN SELECT RAISE(ABORT, 'link_undo_immutable'); END;
CREATE TRIGGER link_undos_no_delete BEFORE DELETE ON link_undos BEGIN SELECT RAISE(ABORT, 'link_undo_immutable'); END;
CREATE TRIGGER pair_relinks_immutable BEFORE UPDATE ON pair_relinks BEGIN SELECT RAISE(ABORT, 'link_immutable'); END;
CREATE TRIGGER pair_relinks_no_delete BEFORE DELETE ON pair_relinks BEGIN SELECT RAISE(ABORT, 'link_immutable'); END;
"""
MISSED_MATCHES_FILE = "missed_matches.sqlite3"  # its tables: below, at row 23

# #268 rows 157 and 164: what a person said about a pair is in two of these
# files, and the import links of deleted customers in the third. A missing one
# is no answer, or no void, only as long as it was never made. So the ledger
# keeps a ``watermarks`` row for each file it has had (the time it was first
# noted): (that row's name, the refusal when the file is gone).
ANSWER_FILES = {LINK_VOIDS_FILE: ("link_voids_file_made", "link_voids_missing"),
                LINK_UNDOS_FILE: ("link_undos_file_made", "link_undos_missing"),
                MISSED_MATCHES_FILE: ("missed_matches_file_made", "missed_matches_missing")}


def answer_file_there(conn: sqlite3.Connection, root: str | Path, name: str) -> bool:
    """False: this file was never made. A refusal when it was and is gone.
    ``conn``: the sync's ledger (``main``), as ``read_effective_links``."""

    mark, missing = ANSWER_FILES[name]
    if (Path(root) / name).is_file():
        return True
    if conn.execute("SELECT 1 FROM main.watermarks WHERE name = ?", (mark,)).fetchone() is not None:
        raise dl.DirectLocalError(missing)
    return False


_LINK_X = ", ".join("x." + column.strip() for column in LINK_COLUMNS.split(","))


def effective_links_sql(*, voids: bool, undos: bool, with_source: bool = False) -> str:
    """The link set a reader uses, for the sidecars attached (``lv``, ``lu``).
    Without the undo sidecar: exactly the SQL before it. ``with_source`` (undo
    sidecar only) adds the table each link comes from, as the undo names it."""

    if not undos:
        return EFFECTIVE_LINKS_SQL if voids else LINKS_SQL
    parts = [f"SELECT {LINK_COLUMNS}, 'links' AS link_source FROM main.links"]
    where = []
    if voids:
        parts.append(f"SELECT {LINK_COLUMNS}, 'relinks' AS link_source FROM lv.relinks")
        where.append("x.customer_gid NOT IN (SELECT customer_gid FROM lv.link_voids)")
    parts.append(f"SELECT {LINK_COLUMNS}, 'pair_relinks' AS link_source FROM lu.pair_relinks")
    where.append("NOT EXISTS (SELECT 1 FROM lu.link_undos u WHERE u.customer_gid = x.customer_gid "
                 "AND u.link_source = x.link_source AND u.link_created_at = x.created_at)")
    columns = _LINK_X + (", x.link_source" if with_source else "")
    return f"SELECT {columns} FROM ({' UNION ALL '.join(parts)}) AS x WHERE {' AND '.join(where)}"


def _check_link_undos(conn: sqlite3.Connection) -> None:
    """The attached undo sidecar ``lu``: this version, one meta row, bound to
    this sync ledger."""

    if conn.execute("PRAGMA lu.user_version").fetchone()[0] != LINK_UNDOS_VERSION:
        raise dl.DirectLocalError("link_undos_version_unknown")
    sidecar = conn.execute("SELECT sync_ledger_id FROM lu.meta WHERE id = 1").fetchone()
    ledger = conn.execute("SELECT ledger_id FROM main.meta WHERE id = 1").fetchone()
    if sidecar is None or ledger is None or sidecar[0] != ledger[0]:
        raise dl.DirectLocalError("link_undos_binding_mismatch")


def attach_link_undos_read_only(conn: sqlite3.Connection, root: str | Path) -> bool:
    """As ``attach_link_voids_read_only``, for the undo sidecar (``lu``)."""

    path = Path(root) / LINK_UNDOS_FILE
    if not answer_file_there(conn, root, LINK_UNDOS_FILE):
        return False
    try:
        conn.execute("ATTACH DATABASE ? AS lu", (path.resolve().as_uri() + "?mode=ro",))
    except sqlite3.Error:
        raise dl.DirectLocalError("link_undos_unreadable") from None
    try:
        _check_link_undos(conn)
    except sqlite3.Error:
        raise dl.DirectLocalError("link_undos_unreadable") from None
    except dl.DirectLocalError:
        conn.execute("DETACH DATABASE lu")
        raise
    return True


def read_effective_links(conn: sqlite3.Connection, root: str | Path) -> list[tuple[str, str, str, str, str, str]]:
    """Every link a reader may use, as ``(customer_gid, member_no,
    member_no_key, origin, code, created_at)``, from a ``mode=ro`` ledger
    connection whose meta the caller has already checked: voided and undone
    links out, relinks in. No sidecar: the ledger's ``links`` as they are.
    One statement, so the files are read together."""

    voids = attach_link_voids_read_only(conn, root)
    undos = False
    try:
        undos = attach_link_undos_read_only(conn, root)
        if not voids and not undos:
            return [tuple(row) for row in conn.execute(LINKS_SQL)]
        try:
            return [tuple(row) for row in conn.execute(effective_links_sql(voids=voids, undos=undos))]
        except sqlite3.Error:
            raise dl.DirectLocalError("link_undos_unreadable" if undos else "link_voids_unreadable") from None
    finally:
        if undos:
            conn.execute("DETACH DATABASE lu")
        if voids:
            conn.execute("DETACH DATABASE lv")


def read_undone_pairs(conn: sqlite3.Connection, root: str | Path) -> dict[Pair, str]:
    """Every pair whose link was undone, with the last time, from the same
    kind of connection as ``read_effective_links`` (a pair linked again after
    its undo is in both answers). No undo sidecar: none."""

    if not attach_link_undos_read_only(conn, root):
        return {}
    try:
        return {(gid, key): at for gid, key, at in conn.execute(
            "SELECT customer_gid, member_no_key, MAX(created_at) FROM lu.link_undos GROUP BY customer_gid, member_no_key")}
    except sqlite3.Error:
        raise dl.DirectLocalError("link_undos_unreadable") from None
    finally:
        conn.execute("DETACH DATABASE lu")


def read_voided_pairs(conn: sqlite3.Connection, root: str | Path) -> dict[Pair, str]:
    """Every pair whose import link was voided (its customer was deleted in
    Shopify; nobody took the two apart), with the last time. No void sidecar:
    none."""

    if not attach_link_voids_read_only(conn, root):
        return {}
    try:
        return {(gid, key): at for gid, key, at in conn.execute(
            "SELECT customer_gid, member_no_key, MAX(created_at) FROM lv.link_voids GROUP BY customer_gid, member_no_key")}
    except sqlite3.Error:
        raise dl.DirectLocalError("link_voids_unreadable") from None
    finally:
        conn.execute("DETACH DATABASE lv")


def read_answered_pairs(conn: sqlite3.Connection, root: str | Path) -> dict[Pair, str]:
    """#268 row 80: every pair a person took apart, with the last time: its
    link was undone, or the owner called it NOT SAME. No tool may link such a
    pair by itself. The same kind of connection as ``read_undone_pairs``; a
    file that cannot be read is a refusal."""

    pairs = read_undone_pairs(conn, root)
    path = Path(root) / MISSED_MATCHES_FILE
    if answer_file_there(conn, root, MISSED_MATCHES_FILE):
        ledger_id = conn.execute("SELECT ledger_id FROM meta WHERE id = 1").fetchone()[0]
        answers = _open_read_only(path, "missed_matches_missing", "missed_matches_unreadable")
        try:
            _check_missed_matches(answers, ledger_id)
            for row in missed_match_rows(answers):
                if row["closed"] == "not_same":
                    pair = row["customer_gid"], row["member_no_key"]
                    pairs[pair] = max(row["closed_at"], pairs.get(pair, ""))
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None
        finally:
            answers.close()
    return pairs


# --------------------------------------------------------------------------
# #268 row 154: one answer to "is this customer linked to this member?"
#
# Two ledgers hold links: this sync's (``links`` and its sidecars) and the
# member core's (``claim_links``). A person can take a pair apart in either.
# ``links_that_count`` is the only place that puts the two together. The
# member core, its email step, the member tags, the birthday fill, the XT
# till status, the member removals and the coverage check all use it. A tool
# that reads one ledger alone may ask "is there a link row", never "are they
# linked".
# --------------------------------------------------------------------------

CLAIM_ORIGIN = "claim"
CLAIM_LINK_CODE = "member_core_claim"  # the member core's own link
# The member core's ledger, read inside one transaction so that a pair is
# never both linked and unlinked. A voided link is history, never a link.
ACTIVE_CLAIMS_SQL = "SELECT customer_gid, member_no, created_at FROM active_claim_links ORDER BY link_id"
UNLINKED_PAIRS_SQL = ("SELECT c.customer_gid, c.member_no_key, MAX(u.created_at) FROM claim_links c JOIN claim_unlinks u ON u.link_id = c.link_id "
                      "GROUP BY c.customer_gid, c.member_no_key")


@dataclass(frozen=True)
class MemberLink:
    """One link row of either ledger."""

    customer_gid: str
    member_no: str
    origin: str
    code: str
    created_at: str

    def __repr__(self) -> str:  # never render customer or member data
        return "MemberLink()"

    @property
    def pair(self) -> Pair:
        return self.customer_gid, member_no_key(self.member_no)


@dataclass(frozen=True)
class SyncLinks:
    """What this sync's files say about links: the ones in use, the pairs a
    person took apart and the pairs whose import link was voided, each with
    the last time (UTC, as ``dl.ts``). ``made_at``: when the ledger was made
    (#268 row 128: what was linked before then may have been in a lost one)."""

    links: tuple[MemberLink, ...] = ()
    apart: Mapping[Pair, str] = field(default_factory=dict)
    voided: Mapping[Pair, str] = field(default_factory=dict)
    made_at: str = ""

    def __repr__(self) -> str:
        return "SyncLinks()"

    @cached_property
    def customers(self) -> frozenset[str]:
        return frozenset(link.customer_gid for link in self.links)

    @cached_property
    def member_keys(self) -> frozenset[str]:
        return frozenset(link.pair[1] for link in self.links)


def read_sync_links(conn: sqlite3.Connection, root: str | Path) -> SyncLinks:
    """The same kind of connection as ``read_effective_links``. The files
    cannot be read in one statement, so the links are read again after the
    rest until nothing changed in between: a pair undone or linked again at
    that moment is seen as it is, never as half of each. (An email taken back
    on half an answer is never written again.)"""

    made_at = conn.execute("SELECT created_at FROM main.meta WHERE id = 1").fetchone()[0]
    links = read_effective_links(conn, root)
    for _ in range(5):
        apart, voided = read_answered_pairs(conn, root), read_voided_pairs(conn, root)
        before, links = links, read_effective_links(conn, root)
        if links == before:
            return SyncLinks(tuple(MemberLink(gid, member_no, origin, code, at) for gid, member_no, _key, origin, code, at in links), apart, voided,
                             made_at)
    raise dl.DirectLocalError("sync_links_changing")


def read_member_core_claims(conn: sqlite3.Connection) -> tuple[list[MemberLink], dict[Pair, str]]:
    """The member core's links in use, and the pairs staff unlinked there with
    the last time. ``conn``: its ledger, checked by the caller, inside a
    transaction."""

    claims = [MemberLink(gid, member_no, CLAIM_ORIGIN, CLAIM_LINK_CODE, at) for gid, member_no, at in conn.execute(ACTIVE_CLAIMS_SQL)]
    return claims, {(gid, key): at for gid, key, at in conn.execute(UNLINKED_PAIRS_SQL)}


def links_that_count(links: SyncLinks, claims: Iterable[MemberLink], unlinked: Mapping[Pair, str]) -> tuple[list[MemberLink], list[MemberLink]]:
    """The links of both ledgers that count, and the ones that do not. A pair
    a person took apart, in either ledger, does not count through a link that
    is left in the other one: only through a link a person made after that
    (``link-pair``). ``claims`` and ``unlinked``: ``read_member_core_claims``."""

    def counts(link: MemberLink) -> bool:
        linked_again = link.code == LINK_PAIR_CODE and link.created_at > unlinked.get(link.pair, "")
        return linked_again or (link.pair not in links.apart and link.pair not in unlinked)

    every = [*links.links, *claims]
    return [link for link in every if counts(link)], [link for link in every if not counts(link)]


# #268 row 23 (owner INT-AUT268-008, 22 Dec 2026): missed matches. When the
# sync finds the phone MemberNo of a sign-up in AutoCount but does not link
# the two (the codes below), it keeps one case row in its own file
# beside the ledger (never a ledger schema bump: readers on older commits
# never open it). The errors-only alert wrapper reads the open cases with
# ``missed-matches`` (read-only) and emails them to the owner; a case closes
# when either side is linked (``link-pair`` or any other link) or the owner
# dismisses it (``dismiss-missed-match``: not the same person). Rows are
# never changed or deleted. File never made = no cases (``ANSWER_FILES``).
#
# Near numbers (rows 67, 71 and 73) are kept apart in ``near_numbers``: one
# line per sign-up and member, each with a case ref of its own. So two
# members near one sign-up are both shown, and an answer to an email about a
# near number can only ever close that line, never the same-number case that
# came after it. A same-number case closes the sign-up's near lines
# (``replaced``), or the owner would be told to correct a number that is
# right by now. A file made before these tables gets them on first use.
#
# Questions of the matching rule (row 82, xb_member_match.py) are kept apart
# in ``match_questions``: one line per customer and member, each with a case
# ref of its own, so a NOT SAME closes that one pair only. Both tables are
# made with the first such question; until then the file is as before. The
# code is not listed in the table: a list there cannot take a later code.
#
# The daily look (row 84) adds two tables, made with their first row.
# ``match_question_reasons``: a pair that was asked, closed by a link, and is a
# question again because that link's record is gone or one we made. The line
# then shows this reason; else it would stay closed and nobody would be told.
# ``match_backlog``: the questions of the first look at everybody. They are on
# its private list, never in the owner's email, until a run meets the pair
# again as a new sign-up or a new member (``match_backlog_asked``).
MISSED_MATCHES_VERSION = 1
# #268 row 23, near numbers: the one code whose MemberNo is not the phone.
NEAR_NUMBER_CODE = "memberno_one_slip_away"
# #268 row 83: no pair to decide, but a person: this sign-up got no member, because its mobile is on somebody else's.
NO_MEMBER_CODE = "sign_up_without_member"
# #268 row 151: a member that is linked to an online customer is gone from AutoCount (deleted, or its number was changed).
GONE_MEMBER_CODE = "linked_member_deleted"
MISSED_MATCH_CODES = ("memberno_exists_outside_window", "created_time_missing", "memberno_conflict", NEAR_NUMBER_CODE, *member_match.QUESTION_CODES, NO_MEMBER_CODE, GONE_MEMBER_CODE)
NOT_ABOUT_A_PAIR = (NO_MEMBER_CODE, GONE_MEMBER_CODE)  # nothing to answer LINK or NOT SAME to, so they hold nothing
NEAR_NUMBERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS near_numbers(
  customer_gid TEXT NOT NULL, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL, signed_up_at TEXT, member_created_at TEXT,
  names_match INTEGER NOT NULL CHECK (names_match IN (0, 1)), found_at TEXT NOT NULL, PRIMARY KEY (customer_gid, member_no_key));
CREATE TABLE IF NOT EXISTS near_closures(
  customer_gid TEXT NOT NULL, member_no_key TEXT NOT NULL, reason TEXT NOT NULL CHECK (reason IN ('not_same', 'replaced')), closed_at TEXT NOT NULL,
  PRIMARY KEY (customer_gid, member_no_key),
  FOREIGN KEY (customer_gid, member_no_key) REFERENCES near_numbers(customer_gid, member_no_key));
CREATE TRIGGER IF NOT EXISTS near_numbers_immutable BEFORE UPDATE ON near_numbers BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS near_numbers_no_delete BEFORE DELETE ON near_numbers BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS near_closures_immutable BEFORE UPDATE ON near_closures BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS near_closures_no_delete BEFORE DELETE ON near_closures BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
"""
MATCH_QUESTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS match_questions(
  customer_gid TEXT NOT NULL, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL, code TEXT NOT NULL CHECK (code GLOB 'match_*'),
  signed_up_at TEXT, member_created_at TEXT, names_match INTEGER NOT NULL CHECK (names_match IN (0, 1)), found_at TEXT NOT NULL,
  PRIMARY KEY (customer_gid, member_no_key));
CREATE TABLE IF NOT EXISTS match_answers(
  customer_gid TEXT NOT NULL, member_no_key TEXT NOT NULL, reason TEXT NOT NULL CHECK (reason = 'not_same'), closed_at TEXT NOT NULL,
  PRIMARY KEY (customer_gid, member_no_key),
  FOREIGN KEY (customer_gid, member_no_key) REFERENCES match_questions(customer_gid, member_no_key));
CREATE TRIGGER IF NOT EXISTS match_questions_immutable BEFORE UPDATE ON match_questions BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS match_questions_no_delete BEFORE DELETE ON match_questions BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS match_answers_immutable BEFORE UPDATE ON match_answers BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS match_answers_no_delete BEFORE DELETE ON match_answers BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
"""
MATCH_REASONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS match_question_reasons(
  customer_gid TEXT NOT NULL, member_no_key TEXT NOT NULL, code TEXT NOT NULL CHECK (code GLOB 'match_*'), found_at TEXT NOT NULL,
  PRIMARY KEY (customer_gid, member_no_key, code),
  FOREIGN KEY (customer_gid, member_no_key) REFERENCES match_questions(customer_gid, member_no_key));
CREATE TRIGGER IF NOT EXISTS match_reasons_immutable BEFORE UPDATE ON match_question_reasons BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS match_reasons_no_delete BEFORE DELETE ON match_question_reasons BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
"""
MATCH_BACKLOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS match_backlog(
  customer_gid TEXT NOT NULL, member_no_key TEXT NOT NULL, marked_at TEXT NOT NULL, PRIMARY KEY (customer_gid, member_no_key),
  FOREIGN KEY (customer_gid, member_no_key) REFERENCES match_questions(customer_gid, member_no_key));
CREATE TABLE IF NOT EXISTS match_backlog_asked(
  customer_gid TEXT NOT NULL, member_no_key TEXT NOT NULL, asked_at TEXT NOT NULL, PRIMARY KEY (customer_gid, member_no_key),
  FOREIGN KEY (customer_gid, member_no_key) REFERENCES match_backlog(customer_gid, member_no_key));
CREATE TRIGGER IF NOT EXISTS match_backlog_immutable BEFORE UPDATE ON match_backlog BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS match_backlog_no_delete BEFORE DELETE ON match_backlog BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS match_backlog_asked_immutable BEFORE UPDATE ON match_backlog_asked BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS match_backlog_asked_no_delete BEFORE DELETE ON match_backlog_asked BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
"""
# One line per customer, made with the first one; ``member_no``: the member that has the mobile.
NO_MEMBER_SCHEMA = """
CREATE TABLE IF NOT EXISTS no_member_cases(
  customer_gid TEXT PRIMARY KEY, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL, signed_up_at TEXT, member_created_at TEXT,
  names_match INTEGER NOT NULL CHECK (names_match IN (0, 1)), found_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS no_member_closures(customer_gid TEXT PRIMARY KEY REFERENCES no_member_cases(customer_gid), closed_at TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS no_member_cases_immutable BEFORE UPDATE ON no_member_cases BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS no_member_cases_no_delete BEFORE DELETE ON no_member_cases BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS no_member_closures_immutable BEFORE UPDATE ON no_member_closures BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS no_member_closures_no_delete BEFORE DELETE ON no_member_closures BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
"""
# #268 row 151: one line per customer and member, ever: a member is named once.
# The daily look opens it and closes it when that link is no longer in use or
# the member is back; the owner's DONE closes it too.
GONE_MEMBER_SCHEMA = """
CREATE TABLE IF NOT EXISTS gone_member_cases(
  customer_gid TEXT NOT NULL, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL, found_at TEXT NOT NULL, PRIMARY KEY (customer_gid, member_no_key));
CREATE TABLE IF NOT EXISTS gone_member_closures(
  customer_gid TEXT NOT NULL, member_no_key TEXT NOT NULL, closed_at TEXT NOT NULL, PRIMARY KEY (customer_gid, member_no_key),
  FOREIGN KEY (customer_gid, member_no_key) REFERENCES gone_member_cases(customer_gid, member_no_key));
CREATE TRIGGER IF NOT EXISTS gone_member_cases_immutable BEFORE UPDATE ON gone_member_cases BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS gone_member_cases_no_delete BEFORE DELETE ON gone_member_cases BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS gone_member_closures_immutable BEFORE UPDATE ON gone_member_closures BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS gone_member_closures_no_delete BEFORE DELETE ON gone_member_closures BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
"""
# #268 row 83: the owner's recorded word on one pair (``link-pair --owner-word``),
# made with the first one. A word counts once for a pair: after a later undo or
# NOT SAME of that pair it takes another word. ``relink_reasons`` (row 155):
# why a pair that was taken apart was linked again on that word.
OWNER_WORDS_SCHEMA = """
CREATE TABLE IF NOT EXISTS owner_words(
  customer_gid TEXT NOT NULL, member_no_key TEXT NOT NULL, word TEXT NOT NULL, recorded_at TEXT NOT NULL,
  PRIMARY KEY (customer_gid, member_no_key, word));
CREATE TRIGGER IF NOT EXISTS owner_words_immutable BEFORE UPDATE ON owner_words BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS owner_words_no_delete BEFORE DELETE ON owner_words BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TABLE IF NOT EXISTS relink_reasons(
  customer_gid TEXT NOT NULL, member_no_key TEXT NOT NULL, word TEXT NOT NULL, reason TEXT NOT NULL, recorded_at TEXT NOT NULL,
  PRIMARY KEY (customer_gid, member_no_key, word, reason),
  FOREIGN KEY (customer_gid, member_no_key, word) REFERENCES owner_words(customer_gid, member_no_key, word));
CREATE TRIGGER IF NOT EXISTS relink_reasons_immutable BEFORE UPDATE ON relink_reasons BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS relink_reasons_no_delete BEFORE DELETE ON relink_reasons BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
"""
# #268 rows 185 and 145: what a person looked at and left as it is: a linked
# pair, with a keyed digest of the details the look compared, or an online
# customer the weekly count shows (no member, ``details``: its class). Other
# details are another row, so the pair or the customer is told again.
LOOKED_AT_SCHEMA = """
CREATE TABLE IF NOT EXISTS looked_at(
  customer_gid TEXT NOT NULL, member_no_key TEXT NOT NULL, details TEXT NOT NULL, looked_at TEXT NOT NULL,
  PRIMARY KEY (customer_gid, member_no_key, details));
CREATE TRIGGER IF NOT EXISTS looked_at_immutable BEFORE UPDATE ON looked_at BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER IF NOT EXISTS looked_at_no_delete BEFORE DELETE ON looked_at BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
"""
LookedAt = tuple[str, str, str]  # (customer GID, MemberNo key or "", details)
MISSED_MATCHES_SCHEMA = """
CREATE TABLE meta(id INTEGER PRIMARY KEY CHECK (id = 1), sync_ledger_id TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE cases(
  customer_gid TEXT PRIMARY KEY, member_no TEXT NOT NULL, member_no_key TEXT NOT NULL,
  code TEXT NOT NULL CHECK (code IN ('memberno_exists_outside_window', 'created_time_missing', 'memberno_conflict')),
  signed_up_at TEXT, member_created_at TEXT, names_match INTEGER NOT NULL CHECK (names_match IN (0, 1)), found_at TEXT NOT NULL);
CREATE TABLE dismissals(customer_gid TEXT PRIMARY KEY REFERENCES cases(customer_gid), dismissed_at TEXT NOT NULL);
CREATE TRIGGER meta_immutable BEFORE UPDATE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER meta_no_delete BEFORE DELETE ON meta BEGIN SELECT RAISE(ABORT, 'meta_immutable'); END;
CREATE TRIGGER cases_immutable BEFORE UPDATE ON cases BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER cases_no_delete BEFORE DELETE ON cases BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER dismissals_immutable BEFORE UPDATE ON dismissals BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
CREATE TRIGGER dismissals_no_delete BEFORE DELETE ON dismissals BEGIN SELECT RAISE(ABORT, 'missed_match_immutable'); END;
""" + NEAR_NUMBERS_SCHEMA.lstrip()
CASES_SQL = ("SELECT c.customer_gid, c.member_no, c.member_no_key, c.code, c.signed_up_at, c.member_created_at, c.names_match, c.found_at, "
             "CASE WHEN d.customer_gid IS NULL THEN NULL ELSE 'not_same' END AS closed, d.dismissed_at AS closed_at FROM cases c "
             "LEFT JOIN dismissals d ON d.customer_gid = c.customer_gid")
NEAR_CASES_SQL = (f"SELECT n.customer_gid, n.member_no, n.member_no_key, '{NEAR_NUMBER_CODE}' AS code, n.signed_up_at, n.member_created_at, n.names_match, "
                  "n.found_at, x.reason AS closed, x.closed_at FROM near_numbers n "
                  "LEFT JOIN near_closures x ON x.customer_gid = n.customer_gid AND x.member_no_key = n.member_no_key")
_QUESTIONS_SQL = ("SELECT q.customer_gid, q.member_no, q.member_no_key, {code} AS code, q.signed_up_at, q.member_created_at, q.names_match, q.found_at, "
                  "a.reason AS closed, a.closed_at FROM match_questions q "
                  "LEFT JOIN match_answers a ON a.customer_gid = q.customer_gid AND a.member_no_key = q.member_no_key")
MATCH_QUESTIONS_SQL = _QUESTIONS_SQL.format(code="q.code")
MATCH_REASONS_SQL = _QUESTIONS_SQL.format(
    code="COALESCE((SELECT r.code FROM match_question_reasons r WHERE r.customer_gid = q.customer_gid AND r.member_no_key = q.member_no_key "
         "ORDER BY r.found_at DESC, r.rowid DESC LIMIT 1), q.code)")
NO_MEMBER_SQL = (f"SELECT n.customer_gid, n.member_no, n.member_no_key, '{NO_MEMBER_CODE}' AS code, n.signed_up_at, n.member_created_at, n.names_match, "
                 "n.found_at, CASE WHEN x.customer_gid IS NULL THEN NULL ELSE 'done' END AS closed, x.closed_at FROM no_member_cases n "
                 "LEFT JOIN no_member_closures x ON x.customer_gid = n.customer_gid")
GONE_MEMBER_SQL = (f"SELECT g.customer_gid, g.member_no, g.member_no_key, '{GONE_MEMBER_CODE}' AS code, NULL AS signed_up_at, NULL AS member_created_at, "
                   "0 AS names_match, g.found_at, CASE WHEN x.customer_gid IS NULL THEN NULL ELSE 'done' END AS closed, x.closed_at FROM gone_member_cases g "
                   "LEFT JOIN gone_member_closures x ON x.customer_gid = g.customer_gid AND x.member_no_key = g.member_no_key")
KEYED_AGAIN_MARK = "member_keyed_again:"  # + the member's ref
SAME_NUMBER_KEYED_AGAIN = "member_with_this_number_keyed_after_not_same"
MISSED_MATCH_MAX_LISTED = 200  # cases on screen; the count is always complete


def _check_missed_matches(conn: sqlite3.Connection, ledger_id: str) -> None:
    """This version, one meta row, bound to this sync ledger (a file copied
    from another state root is refused)."""

    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] != MISSED_MATCHES_VERSION:
            raise dl.DirectLocalError("missed_matches_version_unknown")
        row = conn.execute("SELECT sync_ledger_id FROM meta WHERE id = 1").fetchone()
    except sqlite3.Error:
        raise dl.DirectLocalError("missed_matches_unreadable") from None
    if row is None or row[0] != ledger_id:
        raise dl.DirectLocalError("missed_matches_binding_mismatch")


def customer_masked(gid: str) -> str:
    """The Shopify customer number, last three digits only."""

    return mask_last3(gid.rsplit("/", 1)[-1])


def member_no_masked(member_no: str) -> str:
    """The last three letters (A-Z) or digits of a MemberNo behind 3 to 17
    stars, whatever staff typed around them: the one shape the alert wrapper
    and the workflow take. Only stars when that would show all of it."""

    shown = re.findall(r"[0-9A-Za-z]", member_no)
    return "*" * min(max(len(member_no) - 3, 3), 17) + ("".join(shown[-3:]) if len(shown) > 3 else "")


def _sgt_day(text: str | None) -> str | None:
    when = dl.parse_created_at(text) if text else None
    return when.astimezone(SGT).strftime("%Y-%m-%d") if when is not None else None


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def match_backlog(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """The pairs whose question is on the first look's private list only."""

    if "match_backlog" not in _table_names(conn):
        return set()
    return {tuple(row) for row in conn.execute("SELECT customer_gid, member_no_key FROM match_backlog EXCEPT "
                                               "SELECT customer_gid, member_no_key FROM match_backlog_asked")}


def missed_match_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every case, near-number line, match question, sign-up without a member
    and linked member that is gone, oldest first, with ``closed``: None,
    ``not_same`` (the owner's answer about the pair), ``done`` (the last two
    kinds) or ``replaced``."""

    tables = _table_names(conn)
    questions = MATCH_REASONS_SQL if "match_question_reasons" in tables else MATCH_QUESTIONS_SQL
    parts = [CASES_SQL] + [sql for table, sql in (("near_numbers", NEAR_CASES_SQL), ("match_questions", questions),
                                                       ("no_member_cases", NO_MEMBER_SQL), ("gone_member_cases", GONE_MEMBER_SQL)) if table in tables]
    return conn.execute(f"SELECT * FROM ({' UNION ALL '.join(parts)}) ORDER BY found_at, customer_gid, member_no_key").fetchall()


def is_match_question(code: str) -> bool:
    """A line of ``match_questions``, a code this version does not know included."""

    return code.startswith(member_match.CODE_PREFIX)


def missed_match_settled(code: str, *, gid_link: str | None, key_link: str | None, side_undone: bool, pair_undone: bool) -> bool:
    """A case or question that the links have closed. ``gid_link`` and
    ``key_link``: the origin of the link each side has now, None without one.
    A link of either side closes it, but not for the two questions about a
    side that was linked already. The one about a record we made ends when
    either side is linked to a person's own record (row 99: any link but one
    we made with a create); the one about a record that is gone when both
    sides are linked. A near number also stays closed after a link of either
    side was undone (row 73), a match question after a link of this pair was.
    A sign-up without a member: only a link of that customer. A linked member
    that is gone: never here, the daily look closes it."""

    if code == GONE_MEMBER_CODE:
        return False
    if code == NO_MEMBER_CODE:
        return gid_link is not None
    if code == member_match.RECORD_OURS:
        return "matched" in (gid_link, key_link) or pair_undone
    if code in member_match.LINKED_SIDE_CODES:
        return None not in (gid_link, key_link) or pair_undone
    return (gid_link, key_link) != (None, None) or (code == NEAR_NUMBER_CODE and side_undone) or (is_match_question(code) and pair_undone)


def missed_match_ref(row: Mapping[str, Any], ref_key: str) -> str:
    """The code the owner's email gives a case. A same-number case: the
    customer's own ref. A near number (row 71) and a match question: a ref of
    this customer and this member together, so it fits no other case. A
    sign-up without a member and a linked member that is gone: a ref of their
    own, as they ask nothing about a pair."""

    if row["code"] == NO_MEMBER_CODE:
        return _keyed_ref(ref_key, "c", f"no_member:{row['customer_gid']}")
    kind = "near" if row["code"] == NEAR_NUMBER_CODE else "gone" if row["code"] == GONE_MEMBER_CODE else "match" if is_match_question(row["code"]) else None
    return _keyed_ref(ref_key, "c", f"{kind}:{row['customer_gid']}:{row['member_no_key']}" if kind else row["customer_gid"])


def _missed_match_view(row: Mapping[str, Any], ref_key: str) -> dict[str, Any]:
    """One case for the screen and the alert: keyed refs, masked numbers,
    days in Singapore time and the 2-word name rule's yes or no. Never a
    name, phone, email, customer GID or full MemberNo."""

    return {
        "case_ref": missed_match_ref(row, ref_key),
        "member_ref": _keyed_ref(ref_key, "m", row["member_no_key"]),
        "customer_masked": customer_masked(row["customer_gid"]),
        "member_no_masked": member_no_masked(row["member_no"]),
        "code": row["code"],
        "signed_up_day": _sgt_day(row["signed_up_at"]),
        "member_created_day": _sgt_day(row["member_created_at"]),
        "names_match": bool(row["names_match"]),
        "found_day": _sgt_day(row["found_at"]),
    }


def looked_at_rows(conn: sqlite3.Connection) -> set[LookedAt]:
    """``conn``: the missed-match file. None before the first one was kept."""

    return {tuple(row) for row in conn.execute("SELECT customer_gid, member_no_key, details FROM looked_at")} if "looked_at" in _table_names(conn) else set()


def read_looked_at(conn: sqlite3.Connection, root: str | Path) -> set[LookedAt]:
    """The same kind of connection as ``read_answered_pairs``; a file that
    cannot be read is a refusal."""

    if not answer_file_there(conn, root, MISSED_MATCHES_FILE):
        return set()
    ledger_id = conn.execute("SELECT ledger_id FROM meta WHERE id = 1").fetchone()[0]
    answers = _open_read_only(Path(root) / MISSED_MATCHES_FILE, "missed_matches_missing", "missed_matches_unreadable")
    try:
        _check_missed_matches(answers, ledger_id)
        return looked_at_rows(answers)
    except sqlite3.Error:
        raise dl.DirectLocalError("missed_matches_unreadable") from None
    finally:
        answers.close()


def _read_links(root: Path, config: SyncConfig) -> tuple[sqlite3.Row, list[tuple], dict[Pair, str], bool]:
    """``(meta, links in use, undone pairs, whether there is a missed-match
    file)`` from this config's ledger, read-only as the digest: no lock, no
    migration, no login, no write."""

    conn = _open_read_only(Path(root) / LEDGER_FILE, "sync_ledger_missing", "sync_ledger_unreadable")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (2, SCHEMA_VERSION):
            raise dl.DirectLocalError("sync_ledger_schema_unsupported")
        meta = conn.execute("SELECT ledger_id, autocount_book, store_gid, shop_domain, ref_key FROM meta WHERE id = 1").fetchone()
        if meta is None:
            raise dl.DirectLocalError("sync_ledger_not_initialised")
        check_binding(meta, config)
        return meta, read_effective_links(conn, root), read_undone_pairs(conn, root), answer_file_there(conn, root, MISSED_MATCHES_FILE)
    finally:
        conn.close()


LINKS_MAX_LISTED = 200  # links on screen; the count is always complete


def list_links(root: Path, config: SyncConfig, *, last3: str | None = None) -> dict[str, Any]:
    """The links in use, newest first, each with the two codes that
    ``link-pair --undo`` asks for, how it was made and its day. ``last3``:
    only links whose member number or Shopify customer ID ends in these three
    characters. Never a name, phone, email, customer GID or full MemberNo."""

    if last3 is not None and not re.fullmatch(r"[0-9A-Za-z]{3}", last3):
        raise dl.DirectLocalError("links_last3_invalid")
    meta, links, _undone, _cases = _read_links(root, config)
    if last3 is not None:
        links = [link for link in links if link[1].strip().upper().endswith(last3.upper()) or link[0].endswith(last3)]
    links.sort(key=lambda link: (link[5], link[0]), reverse=True)
    return {"status": "ok", "count": len(links), "links": [
        {"customer_ref": _keyed_ref(meta["ref_key"], "c", gid), "member_ref": _keyed_ref(meta["ref_key"], "m", key),
         "customer_masked": customer_masked(gid), "member_no_masked": mask_last3(member_no),
         "link_origin": origin, "link_code": code, "linked_day": _sgt_day(created_at)}
        for gid, member_no, key, origin, code, created_at in links[:LINKS_MAX_LISTED]]}


# #268 rows 185 and 91: the last complete comparison of the linked pairs, one
# watermark that the daily look replaces as a whole.
PAIRS_COMPARED_MARK = "linked_pairs_compared"


@dataclass(frozen=True)
class DifferingPair:
    """A linked pair whose two records no longer fit. ``details``: a keyed
    digest of what was compared, as a person's "looked at" names it."""

    customer_gid: str
    member_no: str
    differs: tuple[str, ...]
    details: str

    def __repr__(self) -> str:  # never render customer or member data
        return "DifferingPair()"

    @property
    def pair(self) -> Pair:
        return self.customer_gid, member_no_key(self.member_no)

    def view(self, ref_key: str) -> dict[str, Any]:
        gid, key = self.pair
        return {"customer_ref": _keyed_ref(ref_key, "c", gid), "member_ref": _keyed_ref(ref_key, "m", key), "customer_masked": customer_masked(gid),
                "member_no_masked": member_no_masked(self.member_no), "differs": list(self.differs)}


@dataclass(frozen=True)
class PairComparison:
    """One comparison of every linked pair: when, how many, and the ones that differ."""

    compared_at: str | None = None
    compared: int = 0
    misspelt_domains: int = 0
    pairs: tuple[DifferingPair, ...] = ()

    def text(self) -> str:
        return json.dumps({"compared_at": self.compared_at, "compared": self.compared, "misspelt_domains": self.misspelt_domains,
                           "pairs": [[pair.customer_gid, pair.member_no, list(pair.differs), pair.details] for pair in self.pairs]}, ensure_ascii=True)

    @classmethod
    def read(cls, conn: sqlite3.Connection) -> "PairComparison":
        """The last one kept in this sync ledger; an empty one before the first."""

        row = conn.execute("SELECT value FROM main.watermarks WHERE name = ?", (PAIRS_COMPARED_MARK,)).fetchone()
        if row is None:
            return cls()
        value = json.loads(row[0])
        return cls(value["compared_at"], value["compared"], value["misspelt_domains"],
                   tuple(DifferingPair(gid, member_no, tuple(differs), details) for gid, member_no, differs, details in value["pairs"]))

    def split(self, looked_at: Collection[LookedAt]) -> tuple[list[DifferingPair], list[DifferingPair]]:
        """The pairs to look at, and the ones a person looked at and left with these same details."""

        left = [pair for pair in self.pairs if (*pair.pair, pair.details) in looked_at]
        return [pair for pair in self.pairs if pair not in left], left


def linked_pairs_report(root: Path, config: SyncConfig, *, claims: "ClaimLinks | None") -> dict[str, Any]:
    """Read-only, as ``missed_matches_report``: the linked pairs whose phone
    or email no longer match, as the last complete look compared them,
    without the ones a person looked at and left, and without a pair that is
    no longer linked. ``compared_at``: None before the first comparison."""

    conn = _open_read_only(Path(root) / LEDGER_FILE, "sync_ledger_missing", "sync_ledger_unreadable")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (2, SCHEMA_VERSION):
            raise dl.DirectLocalError("sync_ledger_schema_unsupported")
        meta = conn.execute("SELECT autocount_book, store_gid, shop_domain, ref_key FROM meta WHERE id = 1").fetchone()
        if meta is None:
            raise dl.DirectLocalError("sync_ledger_not_initialised")
        check_binding(meta, config)
        last, looked_at = PairComparison.read(conn), read_looked_at(conn, root)
        in_use = {link.pair for link in (claims or ClaimLinks({}, {})).links_in_use(read_sync_links(conn, root))}
    except sqlite3.Error:
        raise dl.DirectLocalError("sync_ledger_unreadable") from None
    finally:
        conn.close()
    open_pairs, left = ([pair for pair in part if pair.pair in in_use] for part in last.split(looked_at))
    return {"status": "ok", "compared_at": last.compared_at, "compared": last.compared, "misspelt_domains": last.misspelt_domains,
            "to_look_at": len(open_pairs), "looked_at": len(left), "pairs": [pair.view(meta["ref_key"]) for pair in open_pairs[:LINKS_MAX_LISTED]]}


def missed_matches_report(root: Path, config: SyncConfig) -> dict[str, Any]:
    """Read-only, as the digest (no lock, no migration, no login, no write):
    the open missed matches, oldest first. Open = not dismissed and neither
    the customer nor the member is linked (the effective links, so a link
    made later by any route closes the case). A near number also stays closed
    after the link was undone (row 73): the sync holds both sides then, so
    correcting the number would link nothing. Match questions:
    ``missed_match_settled``. The open questions of the first look at
    everybody are only counted (``backlog``): the alert wrapper emails what
    is in ``open``, and those are on that look's private list."""

    meta, links, undone, cases = _read_links(root, config)
    result: dict[str, Any] = {"status": "ok", "open_count": 0, "open": [], "dismissed": 0, "closed_by_link": 0}
    if not cases:
        return result
    mm = _open_read_only(Path(root) / MISSED_MATCHES_FILE, "missed_matches_missing", "missed_matches_unreadable")
    try:
        _check_missed_matches(mm, meta["ledger_id"])
        try:
            rows, backlog = missed_match_rows(mm), match_backlog(mm)
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None
    finally:
        mm.close()
    gids, keys = {link[0]: link[3] for link in links}, {link[2]: link[3] for link in links}  # each side's link origin
    undone_pairs, undone_gids, undone_keys = set(undone), {gid for gid, _ in undone}, {key for _, key in undone}
    open_rows = []
    for row in rows:
        gid, key = row["customer_gid"], row["member_no_key"]
        if row["closed"] in ("not_same", "done"):
            result["dismissed"] += 1
        elif row["closed"] == "replaced":
            continue  # its same-number case is counted instead
        elif missed_match_settled(row["code"], gid_link=gids.get(gid), key_link=keys.get(key), side_undone=gid in undone_gids or key in undone_keys,
                                  pair_undone=(gid, key) in undone_pairs):
            result["closed_by_link"] += 1
        elif is_match_question(row["code"]) and (gid, key) in backlog:
            result["backlog"] = result.get("backlog", 0) + 1
        else:
            open_rows.append(row)
    result["open_count"] = len(open_rows)
    result["open"] = [_missed_match_view(row, meta["ref_key"]) for row in open_rows[:MISSED_MATCH_MAX_LISTED]]
    return result


def normalised_name(value: Any) -> str:
    """The name's words in order, from the same normalisation as the name rule
    (for the identity digest only). Exact: "Ann Lee" is not "Mary Ann Lee"."""

    return " ".join(_name_tokens(value))


class SyncLedger:
    """Single-owner SQLite ledger beside (not inside) the Core ledger."""

    def __init__(self, state_root: Path, *, clock: Callable[[], datetime] = dl.utc_now, check_custody: bool = True):
        self.root = Path(state_root)
        self.clock = clock
        self.check_custody = check_custody  # #268 PR-A: the import's private files follow the same rule
        self._mm_conn: sqlite3.Connection | None = None  # #268 row 23: the missed-match sidecar, opened on first use
        if check_custody:
            dl.verify_private_state(self.root)
        self._lock = dl._OwnerLock(self.root / "member_sync.lock")
        try:
            self.conn = sqlite3.connect(self.root / LEDGER_FILE, isolation_level=None, timeout=0)
            self.conn.row_factory = sqlite3.Row
            for pragma in ("journal_mode=WAL", "synchronous=FULL", "foreign_keys=ON", "trusted_schema=OFF"):
                self.conn.execute(f"PRAGMA {pragma}")
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                self.conn.execute("BEGIN IMMEDIATE")
                try:
                    for statement in dl._split_sql(LEDGER_SCHEMA):
                        self.conn.execute(statement)
                    self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                    self.conn.execute("COMMIT")
                except Exception:
                    self.conn.execute("ROLLBACK")
                    raise
            elif version in (1, 2):
                # v1 -> v2 (additive), then v2 -> v3 (version bump only: an
                # existing ledger keeps its test-book-only meta CHECK).
                self.conn.execute("BEGIN IMMEDIATE")
                try:
                    if version == 1:
                        for statement in _LEDGER_V2_MIGRATION:
                            self.conn.execute(statement)
                    self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                    self.conn.execute("COMMIT")
                except Exception:
                    self.conn.execute("ROLLBACK")
                    raise
            elif version != SCHEMA_VERSION:
                raise dl.DirectLocalError("sync_ledger_schema_unsupported")
            # #268 PR-B: the link void sidecar, when it exists (made only by
            # link-void-readers-ready, under this same lock). Attached to this
            # connection, so a relink commits or rolls back with the rest of
            # its transaction; without it every method below runs its old SQL.
            self.voids_attached = self._attach_link_voids()
            # #268 row 22 undo: the hand-link undo sidecar, when it exists
            # (made only by link-undo-readers-ready, under this same lock).
            self.undos_attached = self._attach_link_undos()
            for name in ANSWER_FILES:
                self._note_answer_file(name)
        except BaseException:
            try:
                self.conn.close()
            except Exception:
                pass
            self._lock.release()
            raise

    def _note_answer_file(self, name: str) -> None:
        """#268 row 157: a file that is there is noted, once, also one made
        before this rule; one that was noted and is gone is a refusal."""

        if answer_file_there(self.conn, self.root, name):
            now = dl.ts(self.now())
            self.conn.execute("INSERT OR IGNORE INTO watermarks(name, value, updated_at) VALUES (?, ?, ?)", (ANSWER_FILES[name][0], now, now))

    def _attach_link_undos(self) -> bool:
        path = self.root / LINK_UNDOS_FILE
        if not path.is_file():
            return False
        try:
            self.conn.execute("ATTACH DATABASE ? AS lu", (str(path),))
            self.conn.execute("PRAGMA lu.synchronous=FULL")
            _check_link_undos(self.conn)
        except sqlite3.Error:
            raise dl.DirectLocalError("link_undos_unreadable") from None
        return True

    def _attach_link_voids(self) -> bool:
        path = self.root / LINK_VOIDS_FILE
        if not path.is_file():
            return False
        try:
            self.conn.execute("ATTACH DATABASE ? AS lv", (str(path),))
            self.conn.execute("PRAGMA lv.synchronous=FULL")
            _check_link_voids(self.conn)
        except sqlite3.Error:
            raise dl.DirectLocalError("link_voids_unreadable") from None
        return True

    def now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            raise dl.DirectLocalError("clock_must_be_timezone_aware")
        return value.astimezone(timezone.utc)

    def close(self) -> None:
        try:
            if self._mm_conn is not None:
                self._mm_conn.close()
            self.conn.close()
        finally:
            self._lock.release()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def init_meta(self, *, autocount_book: str, store_gid: str, shop_domain: str) -> dict[str, Any]:
        check_book(autocount_book)
        with self.tx() as conn:
            row = conn.execute("SELECT * FROM meta WHERE id = 1").fetchone()
            if row is not None:
                if (row["autocount_book"], row["store_gid"], row["shop_domain"]) != (autocount_book, store_gid, shop_domain):
                    raise dl.DirectLocalError("sync_ledger_binding_mismatch")
                return {"status": "existing"}
            conn.execute(
                "INSERT INTO meta(id, ledger_id, autocount_book, store_gid, shop_domain, ref_key, created_at) VALUES (1, ?, ?, ?, ?, ?, ?)",
                (f"sync-{uuid.uuid4().hex}", autocount_book, store_gid, shop_domain, secrets.token_hex(32), dl.ts(self.now())),
            )
        return {"status": "initialised"}

    def meta(self) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM meta WHERE id = 1").fetchone()
        if row is None:
            raise dl.DirectLocalError("sync_ledger_not_initialised")
        return row

    def ref(self, kind: str, value: str) -> str:
        digest = hmac.new(bytes.fromhex(self.meta()["ref_key"]), f"{kind}:{value}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{kind}-{digest[:dl.MEMBER_REF_HEX]}"

    def digest(self, member: Ac2Member) -> str:
        body = json.dumps([member.name, member.mobile_phone, member.email_address, member.dob], ensure_ascii=True)
        return "sha256:" + hmac.new(bytes.fromhex(self.meta()["ref_key"]), body.encode("ascii"), hashlib.sha256).hexdigest()

    def identity_digest(self, name: Any, mobile_phone: Any) -> str:
        """Salted digest (the ledger's ref key) of the normalised name and
        phone of the person a write is for. Only the digest is stored."""

        body = json.dumps(["identity", normalised_name(name), phone_member_no(mobile_phone)[0]], ensure_ascii=True)
        return "sha256:" + hmac.new(bytes.fromhex(self.meta()["ref_key"]), body.encode("ascii"), hashlib.sha256).hexdigest()

    def customer_identity_digest(self, name: Any, email: Any, phone: Any) -> str:
        """#155 BF2a (design 2.8): salted digest of the normalised name, the
        casefold email and the phone digits of a Shopify customer the sync
        creates. Its own prefix, so it never equals an AC2 identity digest."""

        body = json.dumps(["customer_identity", normalised_name(name), email_key(email), phone_member_no(phone)[0]], ensure_ascii=True)
        return "sha256:" + hmac.new(bytes.fromhex(self.meta()["ref_key"]), body.encode("ascii"), hashlib.sha256).hexdigest()

    # -- mapping ------------------------------------------------------------
    # #268 PR-B: with the sidecar attached, a voided customer has no link and
    # a relink counts as the member's link; without it, the old SQL.
    def link_for_gid(self, gid: str) -> sqlite3.Row | None:
        return self._sync_link("customer_gid", gid)

    def link_for_member(self, member_no: str) -> sqlite3.Row | None:
        return self._sync_link("member_no_key", member_no_key(member_no))

    def _sync_link(self, column: str, value: str) -> sqlite3.Row | None:
        if self.undos_attached:
            # #268 row 83: a link made by hand after an undo may have another
            # partner than the undone one: the link in use counts first.
            row = self.conn.execute(f"SELECT * FROM lu.pair_relinks WHERE {column} = ? ORDER BY created_at DESC LIMIT 1", (value,)).fetchone()
            if row is not None:
                return row
        source = f"({EFFECTIVE_LINKS_SQL})" if self.voids_attached else "links"
        return self.conn.execute(f"SELECT * FROM {source} WHERE {column} = ?", (value,)).fetchone()

    def open_write_for_member(self, member_no: str, *, besides_done_for: Iterable[str] = ()) -> sqlite3.Row | None:
        """The newest write that holds this member. ``besides_done_for``: a
        finished create for one of these customers does not count."""

        # A DONE create whose customer was deleted and voided no longer holds
        # the member (an INTENT or UNCERTAIN write always does).
        voided = "AND NOT (state = 'DONE' AND customer_gid IN (SELECT customer_gid FROM lv.link_voids)) " if self.voids_attached else ""
        besides = tuple(besides_done_for)
        return self.conn.execute(
            "SELECT * FROM writes WHERE member_no_key = ? AND state IN ('INTENT', 'UNCERTAIN', 'DONE') "
            f"AND NOT (state = 'DONE' AND customer_gid IS NOT NULL AND customer_gid IN ({', '.join('?' * len(besides))})) {voided}ORDER BY created_at DESC LIMIT 1",
            (member_no_key(member_no), *besides),
        ).fetchone()

    def open_write_for_customer(self, gid: str) -> sqlite3.Row | None:
        """A Shopify -> AC2 write for this customer that may still land."""

        return self.conn.execute(
            "SELECT * FROM writes WHERE customer_gid = ? AND direction = 'shopify_to_ac2' AND state IN ('INTENT', 'UNCERTAIN') LIMIT 1",
            (gid,),
        ).fetchone()

    def add_link(self, conn: sqlite3.Connection, gid: str, member_no: str, origin: str, code: str) -> None:
        key = member_no_key(member_no)
        if self.voids_attached:
            held = conn.execute("SELECT customer_gid FROM main.links WHERE member_no_key = ?", (key,)).fetchone()
            if held is not None and conn.execute("SELECT 1 FROM lv.link_voids WHERE customer_gid = ?", (held[0],)).fetchone():
                # #268 PR-B: the member's ledger link was voided; the new link
                # goes to the sidecar, in this same transaction. Still one live
                # link per member and per customer; a voided customer is never
                # linked again (it stays in links or relinks, both UNIQUE).
                if (conn.execute(f"SELECT 1 FROM ({EFFECTIVE_LINKS_SQL}) WHERE member_no_key = ? OR customer_gid = ?", (key, gid)).fetchone()
                        or conn.execute("SELECT 1 FROM main.links WHERE customer_gid = ?", (gid,)).fetchone()):
                    raise sqlite3.IntegrityError("relink_conflict")
                conn.execute(f"INSERT INTO lv.relinks({LINK_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)",
                             (gid, member_no, key, origin, code, dl.ts(self.now())))
                return
        conn.execute(
            "INSERT INTO links(customer_gid, member_no, member_no_key, origin, code, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (gid, member_no, key, origin, code, dl.ts(self.now())),
        )
        if self.voids_attached and conn.execute("SELECT 1 FROM lv.relinks WHERE customer_gid = ?", (gid,)).fetchone():
            raise sqlite3.IntegrityError("relink_conflict")  # the insert rolls back with the transaction

    # -- #268 PR-B: link voids (design 3.4 and 5, I3) -------------------------
    def readers_ready(self) -> sqlite3.Row | None:
        if not self.voids_attached:
            return None
        return self.conn.execute("SELECT reader_version, readers_ready_at FROM lv.meta WHERE id = 1").fetchone()

    def mark_readers_ready(self) -> dict[str, Any]:
        """Make the sidecar with the readers-ready mark (the VM step once the
        live sync, its daily summary, the tags tool and the member core run
        this code). Built under another name and renamed into place, so a
        reader never sees half a file; then attached here. Never changed
        after."""

        if self.voids_attached:
            return {"status": "existing"}
        self._build_marked_sidecar(LINK_VOIDS_FILE, LINK_VOIDS_SCHEMA, LINK_VOIDS_VERSION, LINK_VOID_READER_VERSION, "link_voids_unreadable")
        self.voids_attached = self._attach_link_voids()
        self._note_answer_file(LINK_VOIDS_FILE)
        return {"status": "created"}

    def _build_marked_sidecar(self, name: str, schema: str, version: int, reader_version: int, unreadable: str) -> None:
        """Make a sidecar with its readers-ready mark: built under another
        name and renamed into place, so a reader never sees half a file."""

        meta = self.meta()
        path = self.root / name
        if path.exists():
            raise dl.DirectLocalError(unreadable)  # a file this ledger could not attach
        temp = self.root / f"{name}.{uuid.uuid4().hex}.tmp"
        try:
            build = sqlite3.connect(temp, isolation_level=None)
            try:
                build.execute("PRAGMA journal_mode=WAL")
                build.execute("BEGIN IMMEDIATE")
                for statement in dl._split_sql(schema):
                    build.execute(statement)
                build.execute(f"PRAGMA user_version={version}")
                stamp = dl.ts(self.now())
                build.execute("INSERT INTO meta(id, sync_ledger_id, reader_version, readers_ready_at, created_at) VALUES (1, ?, ?, ?, ?)",
                              (meta["ledger_id"], reader_version, stamp, stamp))
                build.execute("COMMIT")
                build.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                build.close()
            for suffix in ("-wal", "-shm"):
                if Path(str(temp) + suffix).exists():
                    raise dl.DirectLocalError(unreadable)
            os.replace(temp, path)
        finally:
            for leftover in (temp, Path(str(temp) + "-wal"), Path(str(temp) + "-shm")):
                if leftover.exists():
                    leftover.unlink()

    # -- #268 row 22 undo: hand-link undos (the sidecar above) ----------------
    def undo_readers_ready(self) -> sqlite3.Row | None:
        if not self.undos_attached:
            return None
        return self.conn.execute("SELECT reader_version, readers_ready_at FROM lu.meta WHERE id = 1").fetchone()

    def mark_undo_readers_ready(self) -> dict[str, Any]:
        """Make the undo sidecar with its readers-ready mark (the VM step once
        every member tool runs this code). Never changed after."""

        if self.undos_attached:
            return {"status": "existing"}
        self._build_marked_sidecar(LINK_UNDOS_FILE, LINK_UNDOS_SCHEMA, LINK_UNDOS_VERSION, LINK_UNDO_READER_VERSION, "link_undos_unreadable")
        self.undos_attached = self._attach_link_undos()
        self._note_answer_file(LINK_UNDOS_FILE)
        return {"status": "created"}

    def reader_links_sql(self) -> str:
        """The links every reader uses (voids and undos out, relinks in)."""

        return effective_links_sql(voids=self.voids_attached, undos=self.undos_attached)

    def reader_link_for(self, *, gid: str | None = None, key: str | None = None) -> sqlite3.Row | None:
        column, value = ("customer_gid", gid) if gid is not None else ("member_no_key", key)
        return self.conn.execute(f"SELECT * FROM ({self.reader_links_sql()}) WHERE {column} = ?", (value,)).fetchone()

    def undo_file_takes(self, link_code: str) -> bool:
        """The attached undo file can hold an undo of this link code: any
        code, or, in a file made before row 60, only the codes it names (such
        a file is never changed)."""

        row = self.conn.execute("SELECT sql FROM lu.sqlite_master WHERE type = 'table' AND name = 'link_undos'").fetchone()
        return row is not None and ("length(link_code)" in row[0] or f"'{link_code}'" in row[0])

    def made_by_us(self, *, gid: str | None = None, key: str | None = None) -> bool:
        """#268 row 83: an online account that the sync or the import made, or
        an AutoCount member that the sync made; also a member whose import
        account was deleted (voided). An undo does not change who made it."""

        column, value, origin = ("customer_gid", gid, "created_in_shopify") if gid is not None else ("member_no_key", key, "created_in_ac2")
        if self.voids_attached and gid is None and self.conn.execute("SELECT 1 FROM lv.link_voids WHERE member_no_key = ?", (key,)).fetchone():
            return True
        return any(self.conn.execute(f"SELECT 1 FROM {table} WHERE {column} = ? AND origin = ?", (value, origin)).fetchone()
                   for table in ("main.links", *(("lv.relinks",) if self.voids_attached else ())))

    def voided_link(self, gid: str, key: str) -> bool:
        """An import link of either side was voided (its customer was deleted)."""

        return self.voids_attached and self.conn.execute(
            "SELECT 1 FROM lv.link_voids WHERE customer_gid = ? OR member_no_key = ? LIMIT 1", (gid, key)).fetchone() is not None

    def undone_links(self, gid: str, key: str) -> list[sqlite3.Row]:
        """Undone links of this customer or this member (either side)."""

        if not self.undos_attached:
            return []
        return self.conn.execute("SELECT * FROM lu.link_undos WHERE customer_gid = ? OR member_no_key = ?", (gid, key)).fetchall()

    def was_undone(self, *, gid: str | None = None, key: str | None = None) -> bool:
        """A link of this side was undone."""

        column, value = ("customer_gid", gid) if gid is not None else ("member_no_key", key)
        return self.undos_attached and self.conn.execute(f"SELECT 1 FROM lu.link_undos WHERE {column} = ? LIMIT 1", (value,)).fetchone() is not None

    def reader_links_with_source(self) -> list[sqlite3.Row]:
        """The reader view with each link's table (``links``, ``relinks`` or
        ``pair_relinks``). Before the undo sidecar a link sits in exactly one
        table: ``relinks`` holds only customers that ``links`` does not."""

        if self.undos_attached:
            return self.conn.execute(effective_links_sql(voids=self.voids_attached, undos=True, with_source=True)).fetchall()
        rows = [dict(row) for row in self.conn.execute(f"SELECT * FROM ({self.reader_links_sql()})")]
        main = {row[0] for row in self.conn.execute("SELECT customer_gid FROM main.links")}
        return [{**row, "link_source": "links" if row["customer_gid"] in main else "relinks"} for row in rows]

    def void_candidate(self, customer_ref: str) -> sqlite3.Row:
        """The import link whose keyed customer ref is ``customer_ref``, with
        its source table; each refusal is its own code (design 3.4, void row)."""

        if not isinstance(customer_ref, str) or not re.fullmatch(r"c-[0-9a-f]{%d}" % dl.MEMBER_REF_HEX, customer_ref):
            raise dl.DirectLocalError("link_void_ref_invalid")
        if self.readers_ready() is None:
            raise dl.DirectLocalError("link_void_readers_not_ready")
        rows = self.conn.execute(
            f"SELECT {LINK_COLUMNS}, 'links' AS source FROM main.links UNION ALL SELECT {LINK_COLUMNS}, 'relinks' AS source FROM lv.relinks").fetchall()
        found = [row for row in rows if hmac.compare_digest(self.ref("c", row["customer_gid"]), customer_ref)]
        if not found:
            raise dl.DirectLocalError("link_void_link_unknown")
        row = found[0]
        if self.conn.execute("SELECT 1 FROM lv.link_voids WHERE customer_gid = ?", (row["customer_gid"],)).fetchone():
            raise dl.DirectLocalError("link_void_already_voided")
        if row["origin"] != "created_in_shopify" or row["code"] not in IMPORT_LINK_CODES:
            raise dl.DirectLocalError("link_void_not_import_link")
        if self.conn.execute("SELECT 1 FROM writes WHERE member_no_key = ? AND state IN ('INTENT', 'UNCERTAIN')", (row["member_no_key"],)).fetchone():
            raise dl.DirectLocalError("link_void_open_write")
        return row

    def record_void(self, customer_ref: str, gid: str) -> None:
        """One void row, after Shopify answered no customer for ``gid``. The
        candidate is checked again inside the transaction."""

        with self.tx() as conn:
            row = self.void_candidate(customer_ref)
            if row["customer_gid"] != gid:
                raise dl.DirectLocalError("link_void_link_unknown")
            conn.execute(
                "INSERT INTO lv.link_voids(void_id, customer_gid, member_no, member_no_key, link_origin, link_code, link_source, customer_read, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'not_found', ?)",
                (f"void-{uuid.uuid4().hex}", gid, row["member_no"], row["member_no_key"], row["origin"], row["code"], row["source"], dl.ts(self.now())))

    def void_counts(self) -> dict[str, int] | None:
        if not self.voids_attached:
            return None
        return {"voids": int(self.conn.execute("SELECT COUNT(*) FROM lv.link_voids").fetchone()[0]),
                "relinks": int(self.conn.execute("SELECT COUNT(*) FROM lv.relinks").fetchone()[0])}

    def undo_counts(self) -> dict[str, int] | None:
        if not self.undos_attached:
            return None
        return {"undos": int(self.conn.execute("SELECT COUNT(*) FROM lu.link_undos").fetchone()[0]),
                "pair_relinks": int(self.conn.execute("SELECT COUNT(*) FROM lu.pair_relinks").fetchone()[0])}

    # -- #268 row 23: missed matches (the sidecar above) ----------------------
    def _missed_matches(self, *, create: bool) -> sqlite3.Connection | None:
        """The sidecar, opened under this ledger's lock (made on the first
        case: built under another name and renamed into place, as the link
        void sidecar). None when it does not exist and ``create`` is False."""

        if self._mm_conn is not None:
            return self._mm_conn
        ledger_id = self.meta()["ledger_id"]
        path = self.root / MISSED_MATCHES_FILE
        if not answer_file_there(self.conn, self.root, MISSED_MATCHES_FILE):
            if not create:
                return None
            if path.exists():
                raise dl.DirectLocalError("missed_matches_unreadable")
            temp = self.root / f"{MISSED_MATCHES_FILE}.{uuid.uuid4().hex}.tmp"
            try:
                build = sqlite3.connect(temp, isolation_level=None)
                try:
                    build.execute("PRAGMA journal_mode=WAL")
                    build.execute("BEGIN IMMEDIATE")
                    for statement in dl._split_sql(MISSED_MATCHES_SCHEMA):
                        build.execute(statement)
                    build.execute(f"PRAGMA user_version={MISSED_MATCHES_VERSION}")
                    build.execute("INSERT INTO meta(id, sync_ledger_id, created_at) VALUES (1, ?, ?)", (ledger_id, dl.ts(self.now())))
                    build.execute("COMMIT")
                    build.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                finally:
                    build.close()
                for suffix in ("-wal", "-shm"):
                    if Path(str(temp) + suffix).exists():
                        raise dl.DirectLocalError("missed_matches_unreadable")
                os.replace(temp, path)
            finally:
                for leftover in (temp, Path(str(temp) + "-wal"), Path(str(temp) + "-shm")):
                    if leftover.exists():
                        leftover.unlink()
        try:
            conn = sqlite3.connect(path, isolation_level=None, timeout=0)
            conn.row_factory = sqlite3.Row
            for pragma in ("journal_mode=WAL", "synchronous=FULL", "foreign_keys=ON", "trusted_schema=OFF"):
                conn.execute(f"PRAGMA {pragma}")
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None
        try:
            _check_missed_matches(conn, ledger_id)
        except BaseException:
            conn.close()
            raise
        self._note_answer_file(MISSED_MATCHES_FILE)
        self._mm_conn = conn
        return conn

    def record_missed_match(self, gid: str, member_no: str, code: str, *, signed_up: datetime | None,
                            member_created: datetime | None, names_match: bool, backlog: bool = False) -> bool:
        """One same-number case per customer (the first one found stays; it
        closes the customer's near lines), and one line per near number and
        per match question (the first reason found stays, unless a later one
        is about the side's own link, which that line would hide); one line per
        sign-up without a member. ``backlog``: a question of the first look at
        everybody, kept out of the email. True when new. A case that is not kept
        raises: never silently."""

        if code not in MISSED_MATCH_CODES:
            raise dl.DirectLocalError("missed_match_code_invalid")
        conn = self._missed_matches(create=True)
        key, now = member_no_key(member_no), dl.ts(self.now())
        values = (gid, member_no, key, dl.ts(signed_up) if signed_up else None, dl.ts(member_created) if member_created else None,
                  1 if names_match else 0, now)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if is_match_question(code):
                for statement in dl._split_sql(MATCH_QUESTIONS_SCHEMA):
                    conn.execute(statement)  # made with the first question
                added = conn.execute("INSERT OR IGNORE INTO match_questions(customer_gid, member_no, member_no_key, signed_up_at, member_created_at, "
                                     "names_match, found_at, code) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*values, code)).rowcount == 1
                kept = conn.execute(f"SELECT code FROM ({MATCH_QUESTIONS_SQL}) WHERE customer_gid = ? AND member_no_key = ? AND closed IS NULL",
                                    (gid, key)).fetchone()
                if kept is None:
                    raise dl.DirectLocalError("missed_match_code_not_kept")  # answered already: never asked again
                if code in member_match.LINKED_SIDE_CODES and kept["code"] != code:
                    for statement in dl._split_sql(MATCH_REASONS_SCHEMA):
                        conn.execute(statement)
                    conn.execute("INSERT OR IGNORE INTO match_question_reasons(customer_gid, member_no_key, code, found_at) VALUES (?, ?, ?, ?)",
                                 (gid, key, code, now))
                if backlog and added:
                    for statement in dl._split_sql(MATCH_BACKLOG_SCHEMA):
                        conn.execute(statement)
                    conn.execute("INSERT INTO match_backlog(customer_gid, member_no_key, marked_at) VALUES (?, ?, ?)", (gid, key, now))
                conn.execute("COMMIT")
                return added
            if code == NO_MEMBER_CODE:
                for statement in dl._split_sql(NO_MEMBER_SCHEMA):
                    conn.execute(statement)  # made with the first one
                added = conn.execute("INSERT OR IGNORE INTO no_member_cases(customer_gid, member_no, member_no_key, signed_up_at, member_created_at, "
                                     "names_match, found_at) VALUES (?, ?, ?, ?, ?, ?, ?)", values).rowcount == 1
                conn.execute("COMMIT")
                return added
            for statement in dl._split_sql(NEAR_NUMBERS_SCHEMA):
                conn.execute(statement)  # a file made before these tables
            if code == NEAR_NUMBER_CODE:
                added = conn.execute("INSERT OR IGNORE INTO near_numbers(customer_gid, member_no, member_no_key, signed_up_at, member_created_at, "
                                     "names_match, found_at) VALUES (?, ?, ?, ?, ?, ?, ?)", values).rowcount == 1
                if conn.execute("SELECT 1 FROM near_closures WHERE customer_gid = ? AND member_no_key = ?", (gid, key)).fetchone() is not None:
                    raise dl.DirectLocalError("missed_match_code_not_kept")  # closed, but the sign-up is held for it again
                conn.execute("COMMIT")
                return added
            added = conn.execute("INSERT OR IGNORE INTO cases(customer_gid, member_no, member_no_key, signed_up_at, member_created_at, names_match, "
                                 "found_at, code) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*values, code)).rowcount == 1
            kept = conn.execute("SELECT member_no_key FROM cases WHERE customer_gid = ?", (gid,)).fetchone()
            near = "customer_gid = ? AND member_no_key NOT IN (SELECT member_no_key FROM near_closures WHERE customer_gid = ?)"
            if kept is None or (kept["member_no_key"] != key and conn.execute(f"SELECT 1 FROM near_numbers WHERE {near}", (gid, gid)).fetchone()):
                # An earlier case about another member must not stand in for
                # this one while the owner is still told to correct a number.
                raise dl.DirectLocalError("missed_match_code_not_kept")
            conn.execute(f"INSERT INTO near_closures(customer_gid, member_no_key, reason, closed_at) SELECT customer_gid, member_no_key, 'replaced', ? "
                         f"FROM near_numbers WHERE {near}", (now, gid, gid))
            conn.execute("COMMIT")
            return added
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None
        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")

    def keep_gone_members(self, gone: Iterable[MemberLink]) -> list[MemberLink]:
        """#268 row 151: ``gone`` is every link in use whose member is not in
        AutoCount any more, as a complete look found it. One line for each,
        once; an open line that is not among them closes. Returns the new
        ones."""

        links = {link.pair: link for link in gone}
        conn = self._missed_matches(create=bool(links))
        if conn is None:
            return []
        now, new = dl.ts(self.now()), []
        try:
            if links or "gone_member_cases" in _table_names(conn):
                for statement in dl._split_sql(GONE_MEMBER_SCHEMA):
                    conn.execute(statement)  # made with the first one
                for (gid, key), link in sorted(links.items()):
                    if conn.execute("INSERT OR IGNORE INTO gone_member_cases(customer_gid, member_no, member_no_key, found_at) VALUES (?, ?, ?, ?)",
                                    (gid, link.member_no, key, now)).rowcount == 1:
                        new.append(link)
                for gid, key in conn.execute(f"SELECT customer_gid, member_no_key FROM ({GONE_MEMBER_SQL}) WHERE closed IS NULL").fetchall():
                    if (gid, key) not in links:
                        conn.execute("INSERT INTO gone_member_closures(customer_gid, member_no_key, closed_at) VALUES (?, ?, ?)", (gid, key, now))
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None
        return new

    def leave_backlog(self, gid: str, key: str | None = None) -> None:
        """#268 row 84: this customer is a new sign-up, or this member is new:
        their questions of the first look wait for the owner now, so they go
        in the email like any other."""

        conn = self._missed_matches(create=False)
        try:
            for pair in sorted(match_backlog(conn)) if conn is not None else ():
                if pair[0] == gid and key in (None, pair[1]):
                    conn.execute("INSERT INTO match_backlog_asked(customer_gid, member_no_key, asked_at) VALUES (?, ?, ?)", (*pair, dl.ts(self.now())))
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None

    def missed_match_case(self, case_ref: str) -> sqlite3.Row | None:
        """The case, near-number line or match question with this ref (None
        when there is none), with ``closed``."""

        conn = self._missed_matches(create=False)
        if conn is None:
            return None
        ref_key = self.meta()["ref_key"]
        return next((row for row in missed_match_rows(conn) if hmac.compare_digest(missed_match_ref(row, ref_key), case_ref)), None)

    def missed_match_dismissed(self, gid: str) -> bool:
        """The owner said NOT SAME to this customer's same-number case."""

        conn = self._missed_matches(create=False)
        return conn is not None and conn.execute("SELECT 1 FROM dismissals WHERE customer_gid = ?", (gid,)).fetchone() is not None

    def _case_rows(self) -> list[sqlite3.Row]:
        conn = self._missed_matches(create=False)
        try:
            return [] if conn is None else missed_match_rows(conn)
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None

    def _settled(self, row: Mapping[str, Any]) -> bool:
        """``missed_match_settled`` for one case, on the links as they are now."""

        gid, key = row["customer_gid"], row["member_no_key"]
        links = [self.reader_link_for(gid=gid), self.reader_link_for(key=key)]
        undone = self.undone_links(gid, key)
        gid_link, key_link = (link["origin"] if link is not None else None for link in links)
        return missed_match_settled(row["code"], gid_link=gid_link, key_link=key_link, side_undone=bool(undone),
                                    pair_undone=any((link["customer_gid"], link["member_no_key"]) == (gid, key) for link in undone))

    # #268 row 83: what the matching rule and ``link-pair`` ask of the answers kept here.
    def asked_pairs(self) -> set[tuple[str, str]]:
        """Every pair with a line that still waits for the owner's answer."""

        return {(row["customer_gid"], row["member_no_key"]) for row in self._case_rows()
                if row["closed"] is None and row["code"] not in NOT_ABOUT_A_PAIR and not self._settled(row)}

    def answered_pairs(self) -> dict[tuple[str, str], tuple[str, str]]:
        """Every pair the owner called NOT SAME (a same-number case, a near
        number or a match question: always that one pair) or whose link was
        undone: ``(customer GID, member key)`` to ``(why, when)``, the last."""

        found = [((row["customer_gid"], row["member_no_key"]), ("not_same", row["closed_at"])) for row in self._case_rows() if row["closed"] == "not_same"]
        if self.undos_attached:
            found += [((row["customer_gid"], row["member_no_key"]), ("undone", row["created_at"])) for row in self.conn.execute("SELECT * FROM lu.link_undos")]
        return dict(sorted(found, key=lambda item: item[1][1]))

    def open_cases(self, *, gid: str, key: str | None = None) -> list[sqlite3.Row]:
        """The cases about this customer and a member (this one, or any) that
        still wait for an answer, without the ones that ask nothing about a
        pair (``NOT_ABOUT_A_PAIR``)."""

        return [row for row in self._case_rows() if row["customer_gid"] == gid and key in (None, row["member_no_key"]) and row["code"] not in NOT_ABOUT_A_PAIR
                and row["closed"] is None and not self._settled(row)]

    def record_owner_word(self, gid: str, key: str, word: str, *, since: str | None, reason: str | None = None) -> None:
        """Keep the owner's recorded word on this pair, and the reason a pair
        that was taken apart is linked again. Refused when the same word was
        recorded before the pair was undone, unlinked or called NOT SAME
        (``since``): that word is about the time before it."""

        self.check_owner_word(gid, key, word, since=since)

        conn = self._missed_matches(create=True)
        try:
            for statement in dl._split_sql(OWNER_WORDS_SCHEMA):
                conn.execute(statement)
            conn.execute("INSERT OR IGNORE INTO owner_words(customer_gid, member_no_key, word, recorded_at) VALUES (?, ?, ?, ?)", (gid, key, word, dl.ts(self.now())))
            if reason is not None:
                conn.execute("INSERT OR IGNORE INTO relink_reasons(customer_gid, member_no_key, word, reason, recorded_at) VALUES (?, ?, ?, ?, ?)",
                             (gid, key, word, reason, dl.ts(self.now())))
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None
        self.check_owner_word(gid, key, word, since=since)

    def check_owner_word(self, gid: str, key: str, word: str, *, since: str | None) -> None:
        conn = self._missed_matches(create=False)
        try:
            if conn is None or conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'owner_words'").fetchone() is None:
                return
            row = conn.execute("SELECT recorded_at FROM owner_words WHERE customer_gid = ? AND member_no_key = ? AND word = ?", (gid, key, word)).fetchone()
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None
        if row is not None and since is not None and row["recorded_at"] < since:
            raise dl.DirectLocalError("link_pair_owner_word_used")

    def near_numbers_not_same(self, gid: str) -> set[str]:
        """The member keys the owner answered NOT SAME for this sign-up."""

        return {row["member_no_key"] for row in self._case_rows()
                if row["customer_gid"] == gid and row["code"] == NEAR_NUMBER_CODE and row["closed"] == "not_same"}

    def dismiss_missed_match(self, case_ref: str, *, apply: bool) -> dict[str, Any]:
        """The owner's "not the same person" to the case with this ref: it
        closes for good (a same-number pair is never offered again and
        ``link-pair`` refuses it; a match question closes for its one pair,
        and nothing else changes). For a linked member that is gone and for a
        sign-up without a member it is the owner's "done": no answer about
        any pair. For the sign-up ``warning`` then says that
        a member with a number the owner called NOT SAME was keyed after that
        answer (row 106), which may be this person's own. Dry run by default;
        ``apply`` adds the answer and reads it back."""

        if not isinstance(case_ref, str) or not re.fullmatch(r"c-[0-9a-f]{%d}" % dl.MEMBER_REF_HEX, case_ref):
            raise dl.DirectLocalError("missed_match_ref_invalid")
        row = self.missed_match_case(case_ref)
        if row is None:
            raise dl.DirectLocalError("missed_match_unknown")
        if row["closed"] == "replaced":
            raise dl.DirectLocalError("missed_match_replaced")  # a late answer about a near number; the right number has its own case
        if row["closed"] is not None:
            raise dl.DirectLocalError("missed_match_already_dismissed")
        gid, key = row["customer_gid"], row["member_no_key"]
        if self._settled(row):
            raise dl.DirectLocalError("missed_match_already_linked")
        case = _missed_match_view(row, self.meta()["ref_key"])
        warning = {"warning": SAME_NUMBER_KEYED_AGAIN} if row["code"] == NO_MEMBER_CODE and self._keyed_after_not_same(gid) else {}
        if not apply:
            return {"status": "ok", "mode": "dry_run", "case": case, **warning}
        conn = self._missed_matches(create=False)
        table = "near_closures" if row["code"] == NEAR_NUMBER_CODE else "match_answers" if is_match_question(row["code"]) else None
        try:
            if row["code"] == NO_MEMBER_CODE:
                conn.execute("INSERT INTO no_member_closures(customer_gid, closed_at) VALUES (?, ?)", (gid, dl.ts(self.now())))
            elif row["code"] == GONE_MEMBER_CODE:
                conn.execute("INSERT INTO gone_member_closures(customer_gid, member_no_key, closed_at) VALUES (?, ?, ?)", (gid, key, dl.ts(self.now())))
            elif table is not None:
                conn.execute(f"INSERT INTO {table}(customer_gid, member_no_key, reason, closed_at) VALUES (?, ?, 'not_same', ?)", (gid, key, dl.ts(self.now())))
            else:
                conn.execute("INSERT INTO dismissals(customer_gid, dismissed_at) VALUES (?, ?)", (gid, dl.ts(self.now())))
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None
        return {"status": "ok", "mode": "applied", "case": case, "dismissed": self.missed_match_case(case_ref)["closed"] in ("not_same", "done"), **warning}

    # #268 rows 185 and 145: what a person looked at and left as it is.
    def pair_details(self, customer: member_match.Side, member: member_match.Side) -> str:
        """Salted digest of what the comparison of a linked pair reads."""

        body = json.dumps([[side.email, sorted(side.emails_in_box), sorted(side.phones), sorted(side.digits), sorted(side.words), side.birthday_month]
                           for side in (customer, member)], ensure_ascii=True)
        return "sha256:" + hmac.new(bytes.fromhex(self.meta()["ref_key"]), ("linked_pair:" + body).encode("ascii"), hashlib.sha256).hexdigest()

    def looked_at(self) -> set[LookedAt]:
        conn = self._missed_matches(create=False)
        try:
            return set() if conn is None else looked_at_rows(conn)
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None

    def keep_looked_at(self, rows: Iterable[LookedAt]) -> None:
        """All of them or none, and read back."""

        rows, conn = list(rows), self._missed_matches(create=True)
        try:
            conn.execute("BEGIN IMMEDIATE")
            for statement in dl._split_sql(LOOKED_AT_SCHEMA):
                conn.execute(statement)  # made with the first one
            conn.executemany("INSERT OR IGNORE INTO looked_at(customer_gid, member_no_key, details, looked_at) VALUES (?, ?, ?, ?)",
                             [(*row, dl.ts(self.now())) for row in rows])
            conn.execute("COMMIT")
        except sqlite3.Error:
            raise dl.DirectLocalError("missed_matches_unreadable") from None
        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        if not set(rows) <= self.looked_at():
            raise dl.DirectLocalError("looked_at_not_kept")

    def look_at_pair(self, *, customer_ref: Any, member_ref: Any, apply: bool) -> dict[str, Any]:
        """A person looked at this linked pair of the last comparison and
        leaves it as it is: not told again until its details change. No link
        and no record is changed. Dry run by default."""

        if not isinstance(customer_ref, str) or not _REF_RE["c"].fullmatch(customer_ref) or not isinstance(member_ref, str) or not _REF_RE["m"].fullmatch(member_ref):
            raise dl.DirectLocalError("linked_pair_ref_invalid")
        last = PairComparison.read(self.conn)
        if last.compared_at is None:
            raise dl.DirectLocalError("linked_pairs_not_compared")
        found = next((pair for pair in last.pairs if (self.ref("c", pair.pair[0]), self.ref("m", pair.pair[1])) == (customer_ref, member_ref)), None)
        if found is None:
            raise dl.DirectLocalError("linked_pair_not_listed")
        row = (*found.pair, found.details)
        result = "left_already" if row in self.looked_at() else "left" if apply else "would_leave"
        if result == "left":
            self.keep_looked_at([row])
        return {"status": "ok", "mode": "applied" if apply else "dry_run", "result": result, "pair": found.view(self.meta()["ref_key"])}

    def _keyed_after_not_same(self, gid: str) -> bool:
        """#268 row 106: NOT SAME stays with the member number, so no run links
        a member keyed later under that very number, also when it is this
        person's own."""

        for (customer, key), (why, when) in self.answered_pairs().items():
            if customer == gid and why == "not_same":
                row = self.conn.execute("SELECT first_seen_at FROM member_snapshots WHERE member_no_key = ?", (key,)).fetchone()
                if any(keyed is not None and keyed > when for keyed in (row and row["first_seen_at"], self.watermark(KEYED_AGAIN_MARK + self.ref("m", key)))):
                    return True
        return False

    def watermark(self, name: str) -> str | None:
        row = self.conn.execute("SELECT value FROM watermarks WHERE name = ?", (name,)).fetchone()
        return row["value"] if row else None

    def set_watermark(self, conn: sqlite3.Connection, name: str, value: str) -> None:
        conn.execute(
            "INSERT INTO watermarks(name, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (name, value, dl.ts(self.now())),
        )


def check_binding(meta: Mapping[str, Any], config: SyncConfig) -> None:
    """A ledger serves only the book, store and domain it was made for (I2):
    a live config never opens a test ledger, and the reverse."""

    if (meta["autocount_book"], meta["store_gid"], meta["shop_domain"]) != (check_book(config.autocount_book), config.shopify.store_gid, config.shopify.shop_domain):
        raise dl.DirectLocalError("sync_ledger_binding_mismatch")


# --------------------------------------------------------------------------
# Ports (real clients below; fakes in tests)
# --------------------------------------------------------------------------

class WriteRefused(dl.DirectLocalError):
    """A write switch is off or the run's write budget is spent."""


@dataclass
class RunSummary:
    counts: dict[str, int] = field(default_factory=dict)
    refs: list[dict[str, str]] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)
    writes: int = 0
    # #155 P1: seconds from sign-up to the HQ create, recorded only while
    # immediate_create_enabled is true (the digest's latency figures).
    latencies: list[int] = field(default_factory=list)

    def alert(self, code: str, ref: str | None = None, member_no: str | None = None) -> None:
        """Needs an operator; the run summary status says so."""

        self.count(code, ref, member_no=member_no)
        if code not in self.alerts:
            self.alerts.append(code)

    def count(self, code: str, ref: str | None = None, action: str | None = None, member_no: str | None = None) -> None:
        self.counts[code] = self.counts.get(code, 0) + 1
        if ref is not None:
            entry = {"ref": ref, "action": action or "skip", "code": code}
            if member_no is not None:
                # Round 7: so staff can find the record; last 3 characters only.
                entry["member_no_masked"] = mask_last3(member_no)
            self.refs.append(entry)


def import_stop_requested(root: Path) -> bool:
    """A person's stop file for the import (BF1's STOP stops it too)."""

    return (Path(root) / STOP_FILE).exists() or (Path(root) / BF2_STOP_FILE).exists()


class SyncEngine:
    """One bounded run of the phase-1 create sync.

    ``shopify`` provides ``registrations(search, max_pages)``, ``customer(gid)``,
    ``find_by_phone(e164)`` and ``create_customer(input)``. ``ac2`` provides
    ``lookup(phone_digits, member_nos)``, ``changelog_inserts(after_id, limit,
    column)`` and ``create_member(member_no, payload, claim_dir)``.
    """

    def __init__(self, ledger: SyncLedger, config: SyncConfig, *, shopify: Any, ac2: Any):
        self.ledger = ledger
        self.config = config
        self.shopify = shopify
        # PR-A G2 L2: while a backfill call settles, the creates it finds
        # (customer GID, member ref, MemberNo, whether a phone was sent).
        self._bf2_settled: list[tuple[str, str, str, bool]] | None = None
        self.ac2 = ac2
        check_binding(ledger.meta(), config)
        self.summary = RunSummary()
        self._pending_sign_ups: tuple[dict[str, list[ShopifyCustomer]], bool] | None = None  # round 8: per run
        # #155 BF2a (design 2.8): members whose uncertain create was settled
        # as "not made" in this run or call: eligible again only next time.
        self._settled_keys: set[str] = set()
        # #268 PR-A, per backfill-members call: the held members (key ->
        # (MemberNo, code), for the private held file only) and each member's
        # outcome counted by member type.
        self._bf2_held: dict[str, tuple[str, str]] = {}
        self._bf2_types: dict[str, dict[str, int]] = {}
        # #268 row 55: set by an import sitting; why the call must stop before its next member, or None.
        self.bf2_sitting_stop: Callable[[], str | None] | None = None
        # XT till status slice S4: the records the XT tool created, read once
        # per run (None: not read yet).
        self._xt_made: frozenset[tuple[str, str]] | None = None
        self._changelog_read: bool | None = None  # row 68: what an early read in this run answered
        self.desk = MatchDesk(ledger, config, shopify=shopify, ac2=ac2)  # row 83: used only with match_rule_enabled
        self.everybody = EverybodyLook(self)  # row 84: likewise

    def _older_member_links(self, customer: ShopifyCustomer, digits: str, member: Ac2Member | None, candidates: Iterable[Ac2Member],
                            ref: str | None) -> bool:
        """#268 row 53: whether this sign-up links to this older member by
        itself. False leaves the path the sync takes without the rule."""

        return member is not None and self._older_member_doubt(customer, digits, member, candidates, ref) is None

    def _older_member_doubt(self, customer: ShopifyCustomer, digits: str, member: Ac2Member, candidates: Iterable[Ac2Member],
                            ref: str | None) -> str | None:
        """The rule's first doubt, counted (``older_member_doubt_<why>``,
        never a value)."""

        doubt = older_link_doubt(self.ledger, customer, digits, member, candidates, claims=lambda: load_claim_links(self.config))
        if doubt is not None:
            self.summary.count(f"older_member_doubt_{doubt}", ref)
        return doubt

    def _made_by_xt(self, gid: str, member_no: str) -> bool:
        """XT till status slice S4: the XT till status tool created this
        AutoCount record (exactly this MemberNo) for this Shopify customer
        (its ledger, read only). Off without ``xt_state_root``. A ledger that
        cannot be read is counted (``xt_ledger_unreadable``) and the sync
        decides as before: never a link on a guess."""

        if self.config.xt_state_root is None:
            return False
        if self._xt_made is None:
            self._read_xt_ledger()
        return (gid, member_no_key(member_no)) in self._xt_made

    def _read_xt_ledger(self) -> None:
        """XT till status slice S4 (G2 L1): read the XT ledger now. ``run``
        calls this at the start of every run with ``xt_state_root`` set, so
        an unreadable ledger is counted (``xt_ledger_unreadable``) on every
        such run, not only when a sign-up already needs the link."""

        try:
            self._xt_made = load_xt_created(self.config)
        except dl.DirectLocalError:
            self.summary.count("xt_ledger_unreadable")
            self._xt_made = frozenset()

    def _today_sgt(self) -> str:
        return self.ledger.now().astimezone(SGT).strftime("%Y-%m-%d")

    # -- write budget ----------------------------------------------------------
    def _spend_write(self, switch: bool, disabled_code: str, limit: int | None = None) -> None:
        """``limit``: the call's own write budget (#155 BF2b: the backfill's
        ``backfill_members_call_cap``); None: ``max_writes_per_run``."""

        if not switch:
            raise WriteRefused(disabled_code)
        if self.summary.writes >= (self.config.max_writes_per_run if limit is None else limit):
            raise WriteRefused("max_writes_per_run_reached")
        self.summary.writes += 1

    def _intent(self, direction: str, member_no: str, gid: str | None, identity_digest: str | None = None) -> str:
        write_id = f"write-{uuid.uuid4().hex}"
        now = dl.ts(self.ledger.now())
        with self.ledger.tx() as conn:
            conn.execute(
                "INSERT INTO writes(write_id, direction, customer_gid, member_no, member_no_key, state, created_at, updated_at, intent_digest) "
                "VALUES (?, ?, ?, ?, ?, 'INTENT', ?, ?, ?)",
                (write_id, direction, gid, member_no, member_no_key(member_no), now, now, identity_digest),
            )
        return write_id

    def _close_write(self, conn: sqlite3.Connection, write_id: str, state: str, code: str | None, gid: str | None = None) -> None:
        conn.execute(
            "UPDATE writes SET state = ?, code = ?, customer_gid = COALESCE(?, customer_gid), updated_at = ? WHERE write_id = ?",
            (state, code, gid, dl.ts(self.ledger.now()), write_id),
        )

    # -- #155 P1: immediate create, caps and wall-clock holds ---------------------
    def _immediate_create_allowed(self) -> bool:
        """An unmatched sign-up may be created before the 06:00 cutoff only
        with both switches on and inside the window (owner D1: all hours by
        default). The caps are checked just before the write."""

        return self.config.immediate_path_active and in_create_window(self.ledger.now(), self.config.immediate_create_window_local)

    def _create_rate_capped(self) -> bool:
        """Owner D5: writes in both directions together, from the ledger's
        ``writes`` rows (any state: an attempt counts), so a restart or a new
        process never resets the count."""

        now = self.ledger.now()

        def since(span: timedelta) -> int:
            return int(self.ledger.conn.execute("SELECT COUNT(*) FROM writes WHERE created_at >= ?", (dl.ts(now - span),)).fetchone()[0])

        return since(timedelta(hours=1)) >= self.config.max_creates_per_hour or since(timedelta(hours=24)) >= self.config.max_creates_per_day

    def _cap_hold(self, gid: str, ref: str) -> None:
        """Over a cap: held (the 06:00 rule still creates it at the cutoff),
        one alert per hour at most (the time is kept in the ledger)."""

        self._shopify_pending(gid, "PENDING", "create_rate_capped")
        last = self.ledger.watermark(CAP_ALERT_MARK)
        now = self.ledger.now()
        if last is None or now - dl.parse_ts(last) >= CAP_ALERT_INTERVAL:
            with self.ledger.tx() as conn:
                self.ledger.set_watermark(conn, CAP_ALERT_MARK, dl.ts(now))
            self.summary.alert("create_rate_capped", ref)
        else:
            self.summary.count("create_rate_capped", ref)

    def _wait_continues(self, kind: str, key: str, checks: int) -> bool:
        """The bounded hold for a sign-up time that is not readable yet. Off
        (``immediate_create_enabled`` false): today's rule, at most
        REGISTRATION_WAIT_MAX_CHECKS - 1 held runs. On: held while less than
        REGISTRATION_WAIT has passed since the first hold (kept in the
        watermarks table, so a restart or extra woken runs change nothing)."""

        if not self.config.immediate_create_enabled:
            return checks + 1 < REGISTRATION_WAIT_MAX_CHECKS
        name = f"{HOLD_SINCE_PREFIX}{kind}:{key}"
        first = self.ledger.watermark(name)
        now = self.ledger.now()
        if first is None:
            with self.ledger.tx() as conn:
                self.ledger.set_watermark(conn, name, dl.ts(now))
            return True
        if now - dl.parse_ts(first) < REGISTRATION_WAIT:
            return True
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM watermarks WHERE name = ?", (name,))
        return False

    def _prune_hold_clocks(self) -> None:
        """Drop the first-hold times of items no longer held, so a later hold
        of the same item starts a new bounded wait."""

        held = {f"{HOLD_SINCE_PREFIX}shopify:{row[0]}" for row in self.ledger.conn.execute(
            "SELECT customer_gid FROM shopify_pending WHERE state = 'PENDING' AND code = 'registration_event_pending'")}
        held |= {f"{HOLD_SINCE_PREFIX}ac2:{row[0]}" for row in self.ledger.conn.execute(
            "SELECT member_no_key FROM ac2_pending WHERE state = 'PENDING' AND code = 'held_for_sign_up'")}
        stale = [row[0] for row in self.ledger.conn.execute("SELECT name FROM watermarks WHERE substr(name, 1, ?) = ?", (len(HOLD_SINCE_PREFIX), HOLD_SINCE_PREFIX)) if row[0] not in held]
        if stale:
            with self.ledger.tx() as conn:
                conn.executemany("DELETE FROM watermarks WHERE name = ?", [(name,) for name in stale])

    # -- run -------------------------------------------------------------------
    def run(self, *, direction: str = "both") -> dict[str, Any]:
        if direction not in ("both", "shopify_to_ac2", "ac2_to_shopify"):
            raise dl.DirectLocalError("sync_direction_invalid")
        run_id = f"run-{uuid.uuid4().hex}"
        started = self.ledger.now()
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, started_at) VALUES (?, ?)", (run_id, dl.ts(started)))
        if self.config.xt_state_root is not None:
            # XT till status slice S4 (G2 L1): once per run, whatever the run finds.
            self._read_xt_ledger()
        self._recover_crashed_intents()
        if self.config.immediate_create_enabled:
            self._prune_hold_clocks()
        if direction in ("both", "shopify_to_ac2"):
            self._resolve_uncertain("shopify_to_ac2")
            if self.config.near_number_check_enabled:
                # #268 row 68: a till member keyed since the last run must be
                # known before a sign-up gets a member of its own.
                self._changelog_read = self._read_changelog()
            self.shopify_to_ac2(started)
        if direction in ("both", "ac2_to_shopify"):
            self._resolve_uncertain("ac2_to_shopify")
            self.ac2_to_shopify()
        if self.config.forms_watch_enabled:
            # #155 FH1: after the directions, inside the same lock; a run
            # refused above never gets here. Reads only.
            self.forms_watch()
        result = {
            "schema": SUMMARY_SCHEMA, "status": "completed_with_alerts" if self.summary.alerts else "completed", "direction": direction,
            "alerts": list(self.summary.alerts),
            "autocount_book": self.config.autocount_book, "writes": self.summary.writes,
            "ac2_create_enabled": self.config.ac2_create_enabled, "shopify_create_enabled": self.config.shopify_create_enabled,
            "counts": dict(sorted(self.summary.counts.items())), "refs": self.summary.refs,
        }
        # Go-live (digest): counts, alert codes and keyed refs with masked
        # MemberNos only, as the run prints them. Older rows hold counts only.
        stored = {"counts": result["counts"], "alerts": result["alerts"], "refs": result["refs"]}
        if self.summary.latencies:
            # #155 P1: only ever set with immediate_create_enabled (seconds only).
            result["create_latency_seconds"] = stored["create_latency_seconds"] = list(self.summary.latencies)
        with self.ledger.tx() as conn:
            conn.execute("UPDATE runs SET finished_at = ?, summary = ? WHERE run_id = ?", (dl.ts(self.ledger.now()), json.dumps(stored, sort_keys=True), run_id))
        return result

    # -- #155 FH1: the forms watch (reads only; design B8, B9, B12) ----------------------
    def forms_watch(self) -> None:
        """Read the copy records of customers tagged ``xb-form-signup``
        updated since the day before the last complete read (never before
        ``forms_watch_since``), classify each submission not seen before and
        count. Writes only this ledger's watermarks rows: one seen-mark per
        submission (``forms_seen:`` + keyed digest; the code and the time,
        nothing the person typed), the read day, the read position and the
        sign-up signal.

        #155 FH1b (G2 L1), progress: the read is oldest update first, in
        Shopify's cursor order (updatedAt, then id, so ties have one order).
        After every customer fully processed (classified and marked, or
        skipped) the run holds that customer's cursor; when the run stops
        before the end (page cap, read failure, K6 budget or K6 read
        failure) the position is kept with its read day
        (``forms_watch_cursor``) and the next run goes on after it. Nothing
        before the position is unprocessed, so nothing is skipped; a customer
        updated again after being passed moves behind the position and is
        read again, and its seen-mark stops a second count. Only a complete
        read moves the read day (then the position is cleared). Every run
        that stops before the end counts ``forms_read_incomplete``; one that
        also made no progress counts ``forms_read_stalled``. #155 FH1c (G2
        LC): a kept position whose first page is empty with no next page is
        not a complete read; it is cleared like a failure with no step."""

        now = self.ledger.now()
        with self.ledger.tx() as conn:
            # G2 L5: a K9 (unreadable) mark is never pruned: its name is the digest of the raw
            # values (or, FH1c LA, of the submission id when only the time is too far ahead), so
            # it stays as long as they are unchanged and stops a second count.
            conn.execute("DELETE FROM watermarks WHERE substr(name, 1, ?) = ? AND updated_at < ? AND substr(value, 1, ?) != ?",
                         (len(FORMS_SEEN_PREFIX), FORMS_SEEN_PREFIX, dl.ts(now - timedelta(days=FORMS_SEEN_DAYS)),
                          len("forms_record_invalid|"), "forms_record_invalid|"))
        self._forms_track_sign_ups()
        day = self._forms_read_day()
        search = forms_search(day)
        start = self._forms_saved_cursor(day)
        after, complete, failed, counts = start, False, False, {"seen": 0, "new": 0}
        budget = [self.config.forms_watch_max_pages * SHOPIFY_PAGE_SIZE]  # K6 reads left this run
        for page in range(self.config.forms_watch_max_pages):
            try:
                items, has_next = self.shopify.forms_page(search, after)
            except direct.ShopifyDirectError:
                failed = True
                break
            if page == 0 and start is not None and not items and not has_next:
                # #155 FH1c (G2 LC): a kept position answered with "the end" at once is not taken as
                # a complete read (Shopify documents nothing on cursor stability; moving the read
                # day here could skip customers never read). Treated as a failure with no step: the
                # position is cleared and the next run reads the day again (marks stop recounts).
                failed = True
                break
            stopped = False
            for customer, cursor in items:
                if not self._forms_one(customer, now, budget, counts):
                    stopped = True
                    break
                after = cursor  # this customer is done: the next run starts after it
            if stopped:
                break
            if not has_next:
                complete = True
                break
        for code, key in (("forms_records_seen", "seen"), ("forms_records_new", "new")):
            self.summary.counts[code] = self.summary.counts.get(code, 0) + counts[key]
        with self.ledger.tx() as conn:
            if complete:
                self.ledger.set_watermark(conn, FORMS_WATERMARK, now.astimezone(SGT).strftime("%Y-%m-%d"))
                conn.execute("DELETE FROM watermarks WHERE name = ?", (FORMS_CURSOR_MARK,))
            elif after != start:
                self.ledger.set_watermark(conn, FORMS_CURSOR_MARK, json.dumps({"day": day, "after": after}, sort_keys=True))
            elif failed and start is not None:
                # No step from a kept position: it may no longer be valid, so the next run
                # starts the day again (seen-marks stop a second count).
                conn.execute("DELETE FROM watermarks WHERE name = ?", (FORMS_CURSOR_MARK,))
        if not complete:
            self.summary.count("forms_read_incomplete")
            if after == start:
                self.summary.count("forms_read_stalled")

    def _forms_one(self, customer: FormsCustomer, now: datetime, budget: list[int], counts: dict[str, int]) -> bool:
        """One customer of the forms read. False: stop the run here (the K6
        budget is spent or its read failed); the customer is not done."""

        if not has_tag(customer.tags, FORMS_TAG):
            return True  # the tag search is only a candidate list
        counts["seen"] += 1
        record = parse_forms_record(customer.metafields)
        # G2 L5: a submission time ahead of the run is not readable (K9). #155 FH1c (G2 LA): its
        # mark is still named by the submission id (and, being K9, never pruned), so once the time
        # comes within range the same submission finds that mark and is not counted a second time.
        far_ahead = record is not None and record.submitted_at > now + timedelta(days=FORMS_FUTURE_DAYS)
        if record is not None and record.submitted_at < now - timedelta(days=FORMS_SKIP_DAYS):
            return True  # older than its seen-mark can be: never classified (no double count)
        mark = FORMS_SEEN_PREFIX + self._forms_key(customer, record)
        if self.ledger.watermark(mark) is not None:
            return True  # classified before: never counted twice
        decision = FormsDecision("forms_record_invalid") if record is None or far_ahead else decide_forms(customer, record)
        outcome = decision.outcome
        if decision.email_check:
            # K6: one customerByIdentifier read of the typed email (the existing read path);
            # another customer holding it is held.
            if budget[0] <= 0:
                return False
            budget[0] -= 1
            try:
                found = self.shopify.find_by_email(record.email)
            except direct.ShopifyDirectError:
                return False
            if found is not None and found.gid != customer.gid:
                outcome = "forms_held_email_elsewhere"
        counts["new"] += 1
        if decision.class_code is not None:
            self.summary.count(decision.class_code)
        self.summary.count(outcome, self.ledger.ref("c", customer.gid) if outcome in FORMS_REF_CODES else None)
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, mark, f"{outcome}|{dl.ts(self.ledger.now())}")
        return True

    def _forms_saved_cursor(self, day: str) -> str | None:
        """The kept read position, only when it was made for this read day
        (a new day or another ``forms_watch_since`` starts from the day's
        beginning). Anything unreadable: None."""

        raw = self.ledger.watermark(FORMS_CURSOR_MARK)
        try:
            value = json.loads(raw) if raw is not None else None
        except (json.JSONDecodeError, RecursionError):
            return None
        if not isinstance(value, dict) or value.get("day") != day or not _forms_cursor_ok(value.get("after")):
            return None
        return value["after"]

    def _forms_read_day(self) -> str:
        """The day before the last clean read (whole-day ``updated_at``
        filter, so the overlap re-reads that day), never before
        ``forms_watch_since``; ``forms_watch_since`` when there is none."""

        since = self.config.forms_watch_since
        mark = self.ledger.watermark(FORMS_WATERMARK)
        if since is None:
            raise dl.DirectLocalError("sync_config_forms_watch_since_required")  # parse_config refuses this first
        if mark is None or not _is_date(mark):
            return since
        return max((date.fromisoformat(mark) - timedelta(days=1)).isoformat(), since)

    def _forms_key(self, customer: FormsCustomer, record: FormsRecord | None) -> str:
        """The keyed digest (the ledger's ref key) a seen-mark is named by:
        of the submission id (also for a record refused only because its time
        is too far ahead, #155 FH1c), or, for a record that cannot be parsed,
        of the customer and the raw values as read (a new submission changes
        it)."""

        body = f"submission:{record.submission_id}" if record is not None else "unreadable:" + json.dumps(
            [customer.gid, None if customer.metafields is None else [list(pair) for pair in customer.metafields]], ensure_ascii=True)
        return hmac.new(bytes.fromhex(self.ledger.meta()["ref_key"]), f"forms:{body}".encode("utf-8"), hashlib.sha256).hexdigest()

    def _forms_track_sign_ups(self) -> None:
        """The sign-up signal for the summary's ``forms_flow_silent`` WARN,
        from this ledger only (no schema change): when the number of
        sign-up rows in ``shopify_pending`` (rows are never deleted) has grown
        since the last forms step, a sign-up was seen: its time is kept."""

        rows = int(self.ledger.conn.execute(
            "SELECT COUNT(*) FROM shopify_pending WHERE code IS NULL OR code NOT IN (%s)" % ", ".join("?" * len(FORMS_NOT_SIGN_UP_CODES)),
            FORMS_NOT_SIGN_UP_CODES).fetchone()[0])
        before = self.ledger.watermark(FORMS_SIGN_UPS_MARK)
        with self.ledger.tx() as conn:
            if before is not None and before.isdigit() and rows > int(before):
                self.ledger.set_watermark(conn, FORMS_LAST_SIGN_UP_MARK, dl.ts(self.ledger.now()))
            if before != str(rows):
                self.ledger.set_watermark(conn, FORMS_SIGN_UPS_MARK, str(rows))

    def initial_link(self, *, apply: bool) -> dict[str, Any]:
        """Round 7c (Owner): link the Shopify customers made before the
        cutover (Customer.createdAt < shopify_cutover_utc, any tag) to the AC2
        member whose MemberNo is exactly their phone (``member_no_forms``),
        with no time or name rule. A dry run (the default) writes no link;
        ``apply`` needs ``initial_link_enabled``. Only ledger links are
        written: no AC2 or Shopify write, no field change. A conflict (both
        number forms in AC2, or the member already linked elsewhere) alerts
        and is never merged. Resumable: a cursor on updatedAt per mode; an
        applied pass that reaches the end opens Shopify -> AC2."""

        if apply and not self.config.initial_link_enabled:
            raise dl.DirectLocalError("initial_link_disabled")
        cursor = INITIAL_LINK_CURSORS[apply]
        floor = self.ledger.watermark(cursor)
        search = f"updated_at:>='{floor or INITIAL_LINK_FIRST_FLOOR}'"
        customers, complete = self.shopify.registrations(search, self.config.shopify_max_pages, self.config.birthday_month_metafield)
        historical = []
        for customer in customers:
            if customer.created_at is None or customer.created_at >= self.config.shopify_cutover_utc:
                continue  # Shopify's customer search has no created_at filter: this is the only cutover check
            if self.ledger.link_for_gid(customer.gid) is not None:
                self.summary.count("initial_link_already_linked")
                continue
            digits = phone_member_no(customer.phone)[0]
            if digits is None:
                self.summary.count("initial_link_no_phone")
                continue
            historical.append((customer, member_no_forms(digits)))
        claimed: set[str] = set()
        for start in range(0, len(historical), INITIAL_LINK_BATCH):
            batch = historical[start:start + INITIAL_LINK_BATCH]
            members = self.ac2.lookup(None, sorted({form for _, forms in batch for form in forms}))
            for customer, forms in batch:
                self._initial_link_one(customer, [m for m in members if member_no_key(m.member_no) in forms], claimed, apply)
        if customers and not complete:
            last = dl.ts(max(c.updated_at for c in customers if c.updated_at is not None))
            if floor is not None and last <= floor:
                # More customers share one updatedAt than one run reads.
                self.summary.alert("initial_link_cursor_stuck")
            else:
                with self.ledger.tx() as conn:
                    self.ledger.set_watermark(conn, cursor, last)
        if complete:
            with self.ledger.tx() as conn:
                # A finished pass: the next one (dry run or a re-check) starts
                # from the beginning again; an applied one opens Shopify -> AC2.
                conn.execute("DELETE FROM watermarks WHERE name = ?", (cursor,))
                if apply:
                    self.ledger.set_watermark(conn, INITIAL_LINK_DONE_MARK, dl.ts(self.ledger.now()))
        return {
            "schema": SUMMARY_SCHEMA, "status": "completed_with_alerts" if self.summary.alerts else "completed", "direction": "initial_link",
            "mode": "apply" if apply else "dry_run", "complete": complete, "alerts": list(self.summary.alerts),
            "autocount_book": self.config.autocount_book, "writes": self.summary.writes,
            "counts": dict(sorted(self.summary.counts.items())), "refs": self.summary.refs,
        }

    def _initial_link_one(self, customer: ShopifyCustomer, found: list[Ac2Member], claimed: set[str], apply: bool) -> None:
        ref = self.ledger.ref("c", customer.gid)
        if not found:
            self.summary.count("initial_link_no_member")
            return
        member_no = found[0].member_no
        key = member_no_key(member_no)
        if len(found) > 1 or key in claimed or self.ledger.link_for_member(member_no) is not None:
            self.summary.alert("initial_link_member_no_conflict", ref, member_no=member_no)
            return
        if self.ledger.open_write_for_member(member_no) is not None or self.ledger.open_write_for_customer(customer.gid) is not None:
            self.summary.count("initial_link_held_by_open_write", ref, member_no=member_no)
            return
        claimed.add(key)
        if not apply:
            self.summary.count("initial_link_would_link", ref, "would_link", member_no=member_no)
            return
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, customer.gid, member_no, "matched", "initial_link_member_no")
        self.summary.count("initial_link_linked", ref, "link", member_no=member_no)

    # -- #155 slice BF1: the one-off backfill of older sign-ups -------------------
    def backfill_registrations(self, *, apply: bool, max_creates: int, claims: "ClaimLinks | None" = None) -> dict[str, Any]:
        """Older ``member-mg`` sign-ups (before the cutover) with no link:
        linked to their AutoCount member, created as the configured member
        type (live: GUEST) through the unchanged write-once child, or held
        for a person (``decide_backfill``). A dry run (the default) writes
        nothing but its own cursor. ``apply`` needs
        ``backfill_registrations_enabled``; it creates at most
        ``max_creates`` (1 to ``max_writes_per_run``) members a call, never
        a write that would put a rolling 60 minutes over the daily summary's
        hourly allowance, and stops before the next customer when the stop
        file exists or after a create that is not verified. At most
        ``max_shopify_customers_per_run`` customers are looked up in AC2 a
        call. Resumable: customers are taken in customer-number order after
        the mode's cursor. No Shopify write, no new AutoCount operation, no
        alert (counts only); an applied call is stored as its own run kind.
        ``claims``: the member core's claim links (read-only), or None."""

        if apply and not self.config.backfill_registrations_enabled:
            raise dl.DirectLocalError("backfill_registrations_disabled")
        if isinstance(max_creates, bool) or not isinstance(max_creates, int) or not 1 <= max_creates <= self.config.max_writes_per_run:
            raise dl.DirectLocalError("backfill_max_invalid")
        run_id = f"{BACKFILL_RUN_PREFIX}{uuid.uuid4().hex}"
        if apply:
            with self.ledger.tx() as conn:
                conn.execute("INSERT INTO runs(run_id, started_at) VALUES (?, ?)", (run_id, dl.ts(self.ledger.now())))
        cursor_name = BACKFILL_CURSORS[apply]
        floor = self.ledger.watermark(cursor_name)
        floor_number = int(floor) if floor is not None else 0
        customers, complete = self.shopify.registrations(f"tag:'{REGISTRATION_TAG}'", self.config.shopify_max_pages, self.config.birthday_month_metafield)
        stopped = None
        finished = False
        last = floor_number
        population: dict[str, int] = {}
        if not complete:
            # Customers come back in updatedAt order, so a partial read is not
            # a prefix in customer-number order: nothing is decided.
            stopped = "backfill_read_incomplete"
        else:
            ordered = self._backfill_order(customers)
            population = self._backfill_population(ordered, claims)
            lookups = creates = 0
            claimed: set[str] = set()
            finished = True
            for number, customer in ordered:
                if number <= floor_number:
                    continue
                if self._backfill_stop_requested():
                    stopped, finished = "stop_file_present", False
                    break
                code = self._backfill_skip(customer, claims)
                if code is not None:
                    self._backfill_count(code, customer)
                    last = number
                    continue
                if lookups >= self.config.max_shopify_customers_per_run:
                    stopped, finished = "backfill_lookup_budget_reached", False
                    break
                lookups += 1
                digits = phone_member_no(customer.phone)[0]
                decision = decide_backfill(customer, digits, self.ac2.lookup(digits, []))
                outcome = self._backfill_act(customer, digits, decision, claimed, claims, apply=apply, creates=creates, max_creates=max_creates)
                if outcome == "created":
                    creates += 1
                elif outcome != "done":
                    stopped, finished = outcome, False
                    break
                last = number
        with self.ledger.tx() as conn:
            if finished:
                # A finished pass: the next call in this mode starts again.
                conn.execute("DELETE FROM watermarks WHERE name = ?", (cursor_name,))
                if apply:
                    self.ledger.set_watermark(conn, BACKFILL_DONE_MARK, dl.ts(self.ledger.now()))
            elif last > floor_number:
                self.ledger.set_watermark(conn, cursor_name, str(last))
        result = {
            "schema": SUMMARY_SCHEMA, "status": "completed", "direction": BACKFILL_RUN_KIND, "mode": "apply" if apply else "dry_run",
            "complete": finished, "stopped": stopped, "alerts": [], "autocount_book": self.config.autocount_book,
            "member_type": self.config.ac2_create_member_type, "max_creates": max_creates, "writes": self.summary.writes,
            "member_core_ledger": "read" if claims is not None else "not_configured",
            "population": dict(sorted(population.items())), "counts": dict(sorted(self.summary.counts.items())), "refs": self.summary.refs,
        }
        if apply:
            # Its own run kind (a later summary can show "backfill: N"); no
            # alert is ever stored, so the daily summary's alert list is
            # unchanged. Counts, codes and keyed refs with masked MemberNos.
            stored = {"kind": BACKFILL_RUN_KIND, "counts": result["counts"], "alerts": [], "refs": result["refs"], "stopped": stopped}
            with self.ledger.tx() as conn:
                conn.execute("UPDATE runs SET finished_at = ?, summary = ? WHERE run_id = ?", (dl.ts(self.ledger.now()), json.dumps(stored, sort_keys=True), run_id))
        return result

    def _backfill_stop_requested(self) -> bool:
        return (self.ledger.root / STOP_FILE).exists()

    @staticmethod
    def _backfill_order(customers: Iterable[ShopifyCustomer]) -> list[tuple[int, ShopifyCustomer]]:
        """Tagged customers once each, in customer-number order. A GID of any
        other shape is never decided (it cannot hold a cursor place)."""

        unique: dict[int, ShopifyCustomer] = {}
        for item in customers:
            number = customer_number(item.gid)
            if number is not None and REGISTRATION_TAG in item.tags:
                unique[number] = item
        return sorted(unique.items())

    def _backfill_skip(self, customer: ShopifyCustomer, claims: "ClaimLinks | None") -> str | None:
        """Decided without AutoCount: already linked (either ledger), an open
        write that may still land, or ``backfill_precheck``."""

        if self.ledger.link_for_gid(customer.gid) is not None:
            return "backfill_already_linked"
        if claims is not None and customer.gid in claims.by_gid:
            return "backfill_claim_linked"
        if self.ledger.open_write_for_customer(customer.gid) is not None:
            # Never re-sent: the write may still land (as the live G2 H2 rule).
            return "backfill_held_by_open_write"
        return backfill_precheck(customer, self.config.shopify_cutover_utc)

    def _backfill_population(self, ordered: list[tuple[int, ShopifyCustomer]], claims: "ClaimLinks | None") -> dict[str, int]:
        """Every tagged customer read, by the class it has before any lookup
        (the dry run's first figures: how many need a lookup at all)."""

        population: dict[str, int] = {"tagged": len(ordered)}
        for _, customer in ordered:
            code = self._backfill_skip(customer, claims) or "backfill_needs_lookup"
            population[code] = population.get(code, 0) + 1
        return population

    def _backfill_count(self, code: str, customer: ShopifyCustomer, action: str | None = None, member_no: str | None = None) -> None:
        if code in ("backfill_already_linked", "backfill_claim_linked", "backfill_signed_up_after_cutover"):
            self.summary.count(code)
        else:
            self.summary.count(code, self.ledger.ref("c", customer.gid), action or "hold", member_no=member_no)

    def _backfill_act(self, customer: ShopifyCustomer, digits: str, decision: Decision, claimed: set[str], claims: "ClaimLinks | None", *,
                      apply: bool, creates: int, max_creates: int) -> str:
        """``done``, ``created``, or the code that stops the call (the cursor
        then stays before this customer: after an uncertain write the next
        call finds the open write and holds it, never re-sends)."""

        gid = customer.gid
        if decision.action == "HOLD":
            self._backfill_count(decision.code, customer, member_no=decision.member_no)
            for note in decision.notes:
                self.summary.count(note)
            return "done"
        member_no = decision.member_no
        key = member_no_key(member_no)
        if claims is not None and (gid, key) in claims.voided:
            # Fix round 2 (Controller ruling 2): staff unlinked exactly this
            # pair in the member core; a link here is permanent, so a person
            # decides (the member core refuses the pair too).
            self._backfill_count("backfill_claim_pair_unlinked", customer, member_no=member_no)
            return "done"
        if key in claimed or self.ledger.link_for_member(member_no) is not None or (claims is not None and key in claims.by_key):
            # The member already belongs to another customer: never a second link.
            self._backfill_count("backfill_member_linked_elsewhere", customer, member_no=member_no)
            return "done"
        if self.ledger.open_write_for_member(member_no) is not None:
            self._backfill_count("backfill_member_held_by_open_write", customer, member_no=member_no)
            return "done"
        if decision.action == "LINK":
            claimed.add(key)
            if not apply:
                self._backfill_count("backfill_would_link", customer, "would_link", member_no)
                self.summary.count(decision.code)
                return "done"
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, gid, member_no, "matched", decision.code)
            self._backfill_count("backfill_linked", customer, "link", member_no)
            self.summary.count(decision.code)
            return "done"
        name = " ".join(part.strip() for part in (customer.first_name, customer.last_name) if isinstance(part, str) and part.strip())
        month = birthday_month(customer.birthday_value)
        payload = sync_p1_payload(customer, name, digits, self.config.ac2_create_member_type, month, self._today_sgt)
        issue = dl.autocount_text_issue(payload)
        if issue or not dl.MEMBER_NO_RE.fullmatch(member_no):
            self._backfill_count("backfill_text_unstorable", customer, member_no=member_no)
            self.summary.count(issue or "member_no_invalid")
            return "done"
        if customer.birthday_value not in (None, "") and month is None:
            self.summary.count("birthday_month_unparsed")
        if not apply:
            claimed.add(key)
            self._backfill_count("backfill_would_create", customer, "would_create", member_no)
            return "done"
        if not self.config.ac2_create_enabled:
            return "ac2_create_disabled"  # the live switch stops every create, the backfill's too
        if creates >= max_creates or self.summary.writes >= self.config.max_writes_per_run:
            return "backfill_max_reached"
        hour = int(self.ledger.conn.execute("SELECT COUNT(*) FROM writes WHERE created_at >= ?", (dl.ts(self.ledger.now() - timedelta(hours=1)),)).fetchone()[0])
        if hour >= RUNS_PER_HOUR * self.config.max_writes_per_run:
            return "backfill_hour_cap_reached"
        claimed.add(key)
        self._spend_write(True, "ac2_create_disabled")
        write_id = self._intent("shopify_to_ac2", member_no, gid, self.ledger.identity_digest(name, digits))
        state, code = self.ac2.create_member(member_no, payload, write_id=write_id)
        with self.ledger.tx() as conn:
            if state == "CREATED_VERIFIED":
                self._close_write(conn, write_id, "DONE", "created")
                self.ledger.add_link(conn, gid, member_no, "created_in_ac2", decision.code)
            elif state == "NOT_WRITTEN_PROVEN":
                self._close_write(conn, write_id, "NOT_WRITTEN", code)
            else:
                # Looked up by the live run's existing resolution, never re-sent.
                self._close_write(conn, write_id, "UNCERTAIN", code or state.lower())
        if state == "CREATED_VERIFIED":
            self._backfill_count("backfill_ac2_member_created", customer, "create", member_no)
            self.summary.count(decision.code)
            return "created"
        if state == "NOT_WRITTEN_PROVEN":
            self._backfill_count("backfill_ac2_create_not_written", customer, member_no=member_no)
            if code and re.fullmatch(r"[a-z0-9_]{1,64}", code):
                self.summary.count(code)
            return "backfill_create_not_written"
        self._backfill_count("backfill_ac2_create_uncertain", customer, member_no=member_no)
        return "backfill_create_uncertain"

    # -- #155 slice BF2a: AutoCount members -> Shopify (one-off) ------------------
    def backfill_members(self, *, apply: bool, max_creates: int, claims: "ClaimLinks | None" = None) -> dict[str, Any]:
        """Every AutoCount member (``sync-member-scan``) with no link: created
        in Shopify when nobody online may be that person (the matching rule on
        both whole lists) and it has a usable email and no decline marker, else
        left for the morning's look or held for a person (design 2.3). A
        dry run (the default) writes nothing but its own cursor. ``apply``
        needs ``backfill_members_enabled`` AND ``shopify_create_enabled``;
        it settles earlier uncertain creates first, creates at most
        ``max_creates`` (1 to ``backfill_members_call_cap``: BF2a
        ``max_writes_per_run``, BF2b ``backfill_members_max_per_call``)
        customers a call, never over the rolling-hour cap
        (``backfill_members_hour_cap``), holds a member whose create Shopify
        refused for the same details, stops before the next member when a stop
        file exists, and stops for an operator after a create that is
        rejected or uncertain, or a read that fails. At most
        ``backfill_members_lookups_per_call`` members are searched in
        Shopify a call. Resumable by a MemberNo cursor per mode. No alert (counts
        only); an applied call is stored as run kind ``backfill_members``.
        BF2c (F2): an applied call that an uncaught error or an interrupt
        (Ctrl+C) ends still stores its end and its counts so far, with
        ``stopped`` = ``bf2_call_interrupted``; the error is raised again
        (the exit code stays non-zero)."""

        if apply and not self.config.backfill_members_enabled:
            raise dl.DirectLocalError("backfill_members_disabled")
        if apply and not self.config.shopify_create_enabled:
            raise dl.DirectLocalError("shopify_create_disabled")
        if isinstance(max_creates, bool) or not isinstance(max_creates, int) or not 1 <= max_creates <= self.config.backfill_members_call_cap:
            raise dl.DirectLocalError("backfill_members_max_invalid")
        if apply and self.config.autocount_book == LIVE_BOOK and self.config.import_refused_email_domains is None:
            # #268 PR-A (H5): the live import never runs without the shop's
            # own domains stated ([] is a statement).
            raise dl.DirectLocalError("import_refused_email_domains_unset")
        started = self.ledger.now()
        # #268 PR-A (I2): every call has an id (an applied call's is its run
        # id); its held members (full MemberNo + code) go to a private file in
        # the state root (``ImportReport``), never to the output or the ledger.
        call_id = f"{BF2_RUN_PREFIX if apply else BF2_DRY_CALL_PREFIX}{uuid.uuid4().hex}"
        self._bf2_held, self._bf2_types = {}, {}
        if not apply:
            result = self._bf2_call(apply=False, max_creates=max_creates, claims=claims)
            return {**result, "call_id": call_id, "held_file": self._write_held(call_id, "dry_run", started)}
        with self.ledger.tx() as conn:
            conn.execute("INSERT INTO runs(run_id, started_at) VALUES (?, ?)", (call_id, dl.ts(started)))
        result = None
        try:
            result = self._bf2_call(apply=True, max_creates=max_creates, claims=claims)
        finally:
            # Its own run kind; no alert is ever stored. Counts, codes and
            # keyed refs with masked MemberNos only. BF2c (F2): written on
            # every way out, so a create that landed before an error or an
            # interrupt is never missing from the digest.
            stored = {"kind": BF2_RUN_KIND, "counts": dict(sorted(self.summary.counts.items())), "alerts": [], "refs": self.summary.refs,
                      "stopped": result["stopped"] if result is not None else BF2_CALL_INTERRUPTED}
            with self.ledger.tx() as conn:
                conn.execute("UPDATE runs SET finished_at = ?, summary = ? WHERE run_id = ?", (dl.ts(self.ledger.now()), json.dumps(stored, sort_keys=True), call_id))
            held_file = self._write_held(call_id, "apply", started)
        return {**result, "call_id": call_id, "held_file": held_file}

    def _write_held(self, call_id: str, mode: str, started: datetime) -> str:
        """#268 PR-A (I2): ``written``, or ``unwritten`` when the private file
        could not be made (the report then names the call as missing; the
        ledger, and so the undo list, is complete either way)."""

        try:
            ImportReport(self.ledger.root, check_custody=self.ledger.check_custody).write_held(
                call_id=call_id, mode=mode, started=started, finished=self.ledger.now(), held=self._bf2_held.values())
        except (dl.DirectLocalError, OSError):
            return "unwritten"
        return "written"

    def _bf2_call(self, *, apply: bool, max_creates: int, claims: "ClaimLinks | None") -> dict[str, Any]:
        """The body of one ``backfill_members`` call (checks done, the run
        row of an applied call written by the caller)."""

        stopped = None
        if apply:
            self._bf2_settled = []
            try:
                self._resolve_uncertain("ac2_to_shopify")  # design 2.8: settle before any decision
            except dl.DirectLocalError:
                stopped = "bf2_read_incomplete"
            settled, self._bf2_settled = self._bf2_settled, None
            for gid, ref, member_no, phone_sent in settled:
                # PR-A G2 L2: a create found by the settle gets the same
                # consent read-back as a DONE create (C1), and stops the call.
                issue = self._bf2_consent_issue(gid, phone_sent=phone_sent)
                if issue is not None:
                    self.summary.count(issue)
                    self.summary.count("bf2_created_consent_unexpected", ref, "create", member_no=member_no)
                    stopped = "bf2_created_consent_unexpected"
                    break
        cursor_name = BF2_CURSORS[apply]
        floor = self.ledger.watermark(cursor_name)
        finished = False
        last: str | None = None
        population: dict[str, int] = {}
        population_by_type: dict[str, dict[str, int]] = {}
        index = None
        if stopped is None:
            try:
                self.desk.know(claims)
                customers, members = self.everybody.lists()
                by_rule = self._bf2_by_rule(self.desk.look_everybody(customers, members)[0])
                index = Bf2Index(members)
            except (dl.DirectLocalError, OSError, sqlite3.Error):
                stopped = "bf2_read_incomplete"  # nothing decided on a partial list
        if index is not None:
            if floor is None:
                population, population_by_type = self._bf2_population(index, claims, by_rule)
            lookups = creates = 0
            made: list[member_match.Side] = []  # the accounts of this call: not in the list that was read
            finished = True
            for member in index.ordered:
                key = member_no_key(member.member_no)
                if floor is not None and key <= floor:
                    continue
                stop = self._bf2_stop_reason()
                if stop is not None:
                    stopped, finished = stop, False
                    break
                code = self._bf2_known(member, index, claims, by_rule)
                if code is None and member_match.decide(made, [match_member(member, refused_domains=self.desk.domains)]):
                    code = "bf2_customer_linked_elsewhere"  # fits an account made for another member just now
                if code not in BF2_PRE_SCOPE_CODES and isinstance(member.email_address, str) and member.email_address.strip() and usable_email(member.email_address) is None:
                    self.summary.count("bf2_email_unusable")  # never sent (design 2.3.1)
                if code is not None:
                    self._bf2_count(code, member)
                    if code == "bf2_create_rejected_held":
                        self.summary.count(self._rejected_create_class(member))  # the class only (runbook)
                    last = key
                    continue
                if lookups >= self.config.backfill_members_lookups_per_call:
                    stopped, finished = "backfill_lookup_budget_reached", False
                    break
                lookups += 1
                outcome = self._bf2_one(member, made, apply=apply, creates=creates, max_creates=max_creates)
                if outcome == "created":
                    creates += 1
                elif outcome != "done":
                    stopped, finished = outcome, False
                    break
                last = key
        with self.ledger.tx() as conn:
            if finished:
                # A finished pass: the next call in this mode starts again.
                conn.execute("DELETE FROM watermarks WHERE name = ?", (cursor_name,))
                if apply:
                    self.ledger.set_watermark(conn, BF2_DONE_MARK, dl.ts(self.ledger.now()))
            elif last is not None and (floor is None or last > floor):
                self.ledger.set_watermark(conn, cursor_name, last)
        result = {
            "schema": SUMMARY_SCHEMA, "status": "completed", "direction": BF2_RUN_KIND, "mode": "apply" if apply else "dry_run",
            "complete": finished, "stopped": stopped, "alerts": [], "autocount_book": self.config.autocount_book,
            "max_creates": max_creates, "writes": self.summary.writes,
            "member_core_ledger": "read" if claims is not None else "not_configured",
            "population": dict(sorted(population.items())), "counts": dict(sorted(self.summary.counts.items())), "refs": self.summary.refs,
            # #268 PR-A (I1f): the same split by member type (a configured
            # type by name, any other "other"); each adds up to its total.
            "population_by_type": {kind: dict(sorted(part.items())) for kind, part in sorted(population_by_type.items())},
            "counts_by_type": {kind: dict(sorted(part.items())) for kind, part in sorted(self._bf2_types.items())},
        }
        return result

    def _bf2_stop_reason(self) -> str | None:
        """Read before every member: a stop file, or the sitting's own end (#268 row 55)."""

        if import_stop_requested(self.ledger.root):
            return "stop_file_present"
        return self.bf2_sitting_stop() if self.bf2_sitting_stop is not None else None

    def _bf2_by_rule(self, look: "MatchLook") -> dict[str, str]:
        """#268 row 85: the members somebody online may be, each with the code
        that says why it gets no account here. The last word counts: a pair the
        owner answered or undid stays held, an open question too, whatever the
        records say now; a sure pair is linked by the morning's look."""

        codes = {a.member: "bf2_customer_linked_elsewhere" for a in look.answers if a.code == member_match.ALREADY_LINKED}
        codes |= {key: "bf2_pair_answered" for _gid, key in self.desk.answered}
        codes |= {key: "bf2_match_question" for _gid, key in (*self.ledger.asked_pairs(), *((a.customer, a.member) for a in look.questions))}
        return codes | {a.member: "bf2_left_for_morning_look" for a in look.answers if a.result == member_match.LINK}

    def _bf2_known(self, member: Ac2Member, index: "Bf2Index", claims: "ClaimLinks | None", by_rule: Mapping[str, str]) -> str | None:
        """What stops this member's account, or None: everything the lists and
        the ledgers say, before any search."""

        key, email = member_no_key(member.member_no), email_key(member.email_address)
        code = self._bf2_precheck(member, index, claims) or by_rule.get(key)
        if code is not None:
            return code
        if _typed_emails(member.email_address) != {email} - {None} or (email is None and _email_typed(member.email_address)):
            return "bf2_email_stray_sign"  # rows 109, 119, 124: staff correct it; never sent as it is, never "no email"
        if email is None:
            return "bf2_phone_only_not_created"  # D1 (owner, 12 Nov)
        if member.no_shopify is not False:
            return "bf2_declined_not_created"  # D2 (unknown flag: never created)
        return "bf2_member_linked_elsewhere" if key in self._settled_keys else None  # D3: settled in this call

    def _bf2_precheck(self, member: Ac2Member, index: "Bf2Index", claims: "ClaimLinks | None") -> str | None:
        """Design 2.3.1: what the member's own record and the shop's list say."""

        key = member_no_key(member.member_no)
        if self.ledger.reader_link_for(key=key) is not None:
            return "bf2_already_linked"  # A1; a link that was undone is an answered pair
        if claims is not None and key in claims.by_key:
            return "bf2_claim_linked"  # A2
        if self.ledger.open_write_for_member(member.member_no) is not None:
            return "bf2_member_held_by_open_write"  # A3: never re-sent
        scope = member_scope_code(member, self.config.shopify_create_member_types, self._today_sgt())
        if scope in (None, "bf2_out_of_scope_expired") and member_expiry_unreadable(member):
            # #268 PR-A H7: an in-scope, active MEMBER whose expiry is blank,
            # unparseable or before 2020 (the scope rule counts the last two
            # as expired): held for staff, never counted away.
            return "bf2_member_expiry_unreadable"
        if scope is not None:
            return scope  # A4
        digits = _import_phone(member)
        email = email_key(member.email_address)
        if digits is None and email is None:
            return "bf2_email_stray_sign" if _email_typed(member.email_address) else "bf2_no_contact"  # A5
        if any(len(index.by_email[mail]) > 1 for mail in _typed_emails(member.email_address)):
            return "bf2_email_shared_in_ac2"  # A6
        if len(index.by_key.get(key, ())) > 1 or (digits is not None and len({k for k in member_no_forms(digits) if k in index.by_key}) > 1):
            return "bf2_memberno_conflict"  # A8 (checked before A7, which it is a case of)
        if digits is not None and index.number_held(member, digits):
            return "bf2_phone_shared_in_ac2"  # A7
        if shopify_name_issue(member.name):
            return "bf2_no_name"  # A9
        if email_placeholder(member.email_address, self.config.import_refused_email_domains):
            return "bf2_email_placeholder"  # #268 PR-A H5: no account on it
        if name_placeholder(member.name):
            return "bf2_name_placeholder"  # #268 PR-A H6
        if self._rejected_create_class(member) is not None:
            # BF2b (G2 LATER 3): Shopify refused a create for exactly these
            # details; held until staff change the email, phone or name.
            return "bf2_create_rejected_held"
        return None

    def _rejected_create_class(self, member: Ac2Member) -> str | None:
        """#155 BF2b: the classified code of a REJECTED create sent for this
        member with its current name, email and phone (the INTENT's identity
        digest), or None. Any change to those details releases the hold."""

        email = usable_email(member.email_address)
        if email is None:
            return None
        digest = self.ledger.customer_identity_digest((member.name or "").strip(), email, _import_phone(member))
        row = self.ledger.conn.execute(
            "SELECT code FROM writes WHERE member_no_key = ? AND direction = 'ac2_to_shopify' AND state = 'REJECTED' AND intent_digest = ? "
            "ORDER BY created_at DESC LIMIT 1", (member_no_key(member.member_no), digest)).fetchone()
        return None if row is None else (row["code"] or "shopify_user_errors_other")

    def _bf2_population(self, index: "Bf2Index", claims: "ClaimLinks | None", by_rule: Mapping[str, str]) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
        """Every member scanned, by its class before any search (the first
        call of a pass); the classes add up to ``scanned``. #268 PR-A: and
        the same per member type."""

        population: dict[str, int] = {"scanned": len(index.ordered)}
        by_type: dict[str, dict[str, int]] = {}
        for member in index.ordered:
            code = self._bf2_known(member, index, claims, by_rule) or "bf2_needs_lookup"
            population[code] = population.get(code, 0) + 1
            part = by_type.setdefault(self._bf2_type_label(member), {})
            for key in ("scanned", code):
                part[key] = part.get(key, 0) + 1
        return population, by_type

    def _bf2_type_label(self, member: Ac2Member) -> str:
        """#268 PR-A (I1f): the member's type when it is a configured type, else ``other``."""

        kind = member.member_type.strip() if isinstance(member.member_type, str) else None
        return kind if kind in self.config.shopify_create_member_types else "other"

    def _bf2_count(self, code: str, member: Ac2Member, action: str | None = None) -> None:
        """One member's outcome in this call (called once per decided member)."""

        part = self._bf2_types.setdefault(self._bf2_type_label(member), {})
        part[code] = part.get(code, 0) + 1
        if code in BF2_COUNT_ONLY:
            self.summary.count(code)
            return
        self.summary.count(code, self.ledger.ref("m", member_no_key(member.member_no)), action or "hold", member_no=member.member_no)
        if action is None:
            # #268 PR-A (I2): a held member for the private held file only.
            self._bf2_held[member_no_key(member.member_no)] = (member.member_no, code)

    def _bf2_one(self, member: Ac2Member, made: list[member_match.Side], *, apply: bool, creates: int, max_creates: int) -> str:
        """One member nobody in the list may be: searched once more, for an
        account made since, then created. ``done``, ``created``, or the code
        that stops the call (the cursor then stays before this member)."""

        key = member_no_key(member.member_no)
        digits = _import_phone(member)
        email = usable_email(member.email_address)
        try:
            online = self.desk.found_online(member)
        except dl.DirectLocalError:
            return "bf2_read_incomplete"
        if online:
            # Its mobile or its email is somebody's: Shopify takes neither twice.
            self._bf2_count("bf2_contact_online", member)
            return "done"
        account = ShopifyCustomer(f"made:{key}", member.name, None, None if digits is None else e164(digits), email, None, None, (), None, None, None)
        ref = self.ledger.ref("m", key)
        if not apply:
            made.append(match_customer(account))
            self._bf2_count("bf2_would_create", member, "would_create")
            self._bf2_count_placeholder_dob(member)
            return "done"
        if not self.config.shopify_create_enabled:
            return "shopify_create_disabled"  # refused before any login too
        if creates >= max_creates or self.summary.writes >= self.config.backfill_members_call_cap:
            return "backfill_max_reached"
        hour = int(self.ledger.conn.execute("SELECT COUNT(*) FROM writes WHERE created_at >= ?", (dl.ts(self.ledger.now() - timedelta(hours=1)),)).fetchone()[0])
        if hour >= self.config.backfill_members_hour_cap:  # BF2b: the backfill's own hour cap (design 2.7)
            return "backfill_hour_cap_reached"
        outcome = self._create_in_shopify(member, digits, email, key, ref, backfill=True)
        if outcome == "created":
            made.append(match_customer(account))
            self._bf2_count("bf2_created", member, "create")
            self._bf2_count_placeholder_dob(member)
            issue = self._bf2_consent_issue(self.ledger.link_for_member(member.member_no)["customer_gid"], phone_sent=digits is not None)
            if issue is not None:
                # #268 PR-A C1: the customer exists and is linked (it is on the
                # undo list); the call stops for an operator, and so does the
                # next daily summary.
                self.summary.count(issue)
                self.summary.count("bf2_created_consent_unexpected", ref, "create", member_no=member.member_no)
                return "bf2_created_consent_unexpected"
            return "created"
        if outcome == "rejected":
            self._bf2_count("bf2_create_rejected", member)
            return "bf2_create_rejected"
        if outcome == "uncertain":
            self._bf2_count("bf2_create_uncertain", member)
            return "bf2_create_uncertain"
        if outcome == "refused":
            return "backfill_max_reached"
        self._bf2_count("bf2_no_name", member)  # "invalid": nothing sent (the prechecks make this unreachable)
        return "done"

    def _bf2_count_placeholder_dob(self, member: Ac2Member) -> None:
        """#268 row 41: a member created (or to be) without a birthday month
        because the DOB is a placeholder. A count beside the outcome, no ref."""

        if dob_placeholder(member.dob):
            self.summary.count("bf2_dob_placeholder")

    def _bf2_consent_issue(self, gid: str, *, phone_sent: bool) -> str | None:
        """#268 PR-A C1 (design 2.2): one read of the new customer's email
        and SMS marketing state, made only after its create is DONE. None
        when both are ``NOT_SUBSCRIBED`` (SMS: or absent when no phone was
        sent); else the class: read failed, email or SMS state unexpected."""

        try:
            states = self.shopify.consent_states(gid)
        except dl.DirectLocalError:
            return "bf2_consent_read_failed"
        if not isinstance(states, dict):
            return "bf2_consent_read_failed"  # no such customer
        if states.get("email") != IMPORT_CONSENT_STATE:
            return "bf2_consent_email_unexpected"
        if states.get("sms") != IMPORT_CONSENT_STATE and (phone_sent or states.get("sms") is not None):
            return "bf2_consent_sms_unexpected"
        return None

    def _recover_crashed_intents(self) -> None:
        """An INTENT left by a crashed run may or may not have been written:
        it becomes UNCERTAIN and is only ever looked up, never re-sent. Its
        customer is held (G2 H2): the write-once child of a killed parent may
        still save, so the customer is never registered again."""

        held = []
        with self.ledger.tx() as conn:
            for row in conn.execute("SELECT write_id, direction, customer_gid FROM writes WHERE state = 'INTENT'").fetchall():
                self._close_write(conn, row["write_id"], "UNCERTAIN", "crashed_intent")
                self.summary.count("crashed_intent_uncertain")
                if row["direction"] == "shopify_to_ac2" and row["customer_gid"]:
                    self._set_shopify_pending(conn, row["customer_gid"], "SKIPPED", "customer_held_by_open_write")
                    held.append(row["customer_gid"])
        for gid in held:
            self.summary.alert("customer_held_by_open_write", self.ledger.ref("c", gid))

    def _resolve_uncertain(self, direction: str) -> None:
        rows = self.ledger.conn.execute("SELECT * FROM writes WHERE state = 'UNCERTAIN' AND direction = ?", (direction,)).fetchall()
        for row in rows:
            if self.ledger.link_for_member(row["member_no"]) is not None:
                with self.ledger.tx() as conn:
                    self._close_write(conn, row["write_id"], "RESOLVED", "already_linked")
                continue
            if direction == "shopify_to_ac2":
                found = [m for m in self.ac2.lookup(None, [row["member_no"]]) if member_no_key(m.member_no) == row["member_no_key"]]
                gid = row["customer_gid"]
                ref = self.ledger.ref("m", row["member_no_key"])
                if len(found) == 1 and row["intent_digest"] is None:
                    # G2 B2: a row without the intended identity is never linked.
                    self.summary.count("uncertain_write_identity_unverifiable", ref)
                elif len(found) == 1 and not hmac.compare_digest(self.ledger.identity_digest(found[0].name, found[0].mobile_phone), row["intent_digest"]):
                    # Someone else holds the number: never linked; stays UNCERTAIN.
                    self.summary.count("uncertain_write_identity_mismatch", ref)
                elif len(found) == 1 and gid and self.ledger.link_for_gid(gid) is None:
                    with self.ledger.tx() as conn:
                        self.ledger.add_link(conn, gid, found[0].member_no, "created_in_ac2", "uncertain_write_found")
                        self._close_write(conn, row["write_id"], "RESOLVED", "uncertain_write_found")
                    self.summary.count("uncertain_write_resolved_linked", self.ledger.ref("m", row["member_no_key"]), "link")
                else:
                    self.summary.count("uncertain_write_unresolved", self.ledger.ref("m", row["member_no_key"]))
            else:
                self._resolve_uncertain_shopify_create(row)

    def _resolve_uncertain_shopify_create(self, row: sqlite3.Row) -> None:
        """#155 BF2a (design 2.8): an AC2 -> Shopify create whose outcome is
        unknown is settled by reading the member's current email
        (``customerByIdentifier``), never re-sent. Found with the INTENT's
        identity digest and not linked: linked. Found with another identity:
        stays UNCERTAIN. Not found: stays UNCERTAIN under 60 minutes, then
        settled as not made; the member is eligible again only from the next
        call or run. A row without a digest is never linked automatically."""

        ref = self.ledger.ref("m", row["member_no_key"])
        members = [m for m in self.ac2.lookup(None, [row["member_no"]]) if member_no_key(m.member_no) == row["member_no_key"]]
        email = usable_email(members[0].email_address) if len(members) == 1 else None
        if row["intent_digest"] is None:
            self.summary.count("uncertain_write_identity_unverifiable", ref)
            return
        if email is None:
            self.summary.count("uncertain_write_unresolved", ref)
            return
        found = self.shopify.find_by_email(email)
        if found is not None:
            if not hmac.compare_digest(self.ledger.customer_identity_digest(shopify_full_name(found.first_name, found.last_name), found.email, found.phone),
                                       row["intent_digest"]):
                self.summary.count("uncertain_write_identity_mismatch", ref)  # someone else holds the email
            elif self.ledger.link_for_gid(found.gid) is not None:
                self.summary.count("uncertain_write_unresolved", ref)
            else:
                with self.ledger.tx() as conn:
                    self.ledger.add_link(conn, found.gid, members[0].member_no, "created_in_shopify", "uncertain_write_found")
                    self._close_write(conn, row["write_id"], "RESOLVED", "uncertain_write_found", found.gid)
                    conn.execute("UPDATE ac2_pending SET state = 'DONE', code = 'uncertain_write_found', updated_at = ? WHERE member_no_key = ?",
                                 (dl.ts(self.ledger.now()), row["member_no_key"]))
                self.summary.count("uncertain_write_resolved_linked", ref, "link")
                if self._bf2_settled is not None:
                    # The identity digest matched, so the found phone is the one sent.
                    self._bf2_settled.append((found.gid, ref, members[0].member_no, phone_member_no(found.phone)[0] is not None))
            return
        # Either phone rule: the INTENT is the live run's or an import call's
        # (#268 row 41), and each settles the other's rows.
        if not any(hmac.compare_digest(self.ledger.customer_identity_digest((members[0].name or "").strip(), email, digits), row["intent_digest"])
                   for digits in (_ac2_phone(members[0]), _import_phone(members[0]))):
            # BF2b (G2 LATER 6): the member's name, email or phone changed
            # since the INTENT, so "not found by the current email" proves
            # nothing (the create may have landed under the old email): never
            # settled automatically; it stays UNCERTAIN for a person.
            self.summary.count("uncertain_write_identity_changed", ref)
            return
        if self.ledger.now() - dl.parse_ts(row["created_at"]) < UNCERTAIN_SETTLE_AFTER:
            self.summary.count("uncertain_write_unresolved", ref)
            return
        with self.ledger.tx() as conn:
            self._close_write(conn, row["write_id"], "RESOLVED", "uncertain_write_settled_not_found")
            # S6: decided again from the next run (this run skips it).
            conn.execute("UPDATE ac2_pending SET state = 'PENDING', code = 'uncertain_write_settled', checks = 0, updated_at = ? WHERE member_no_key = ?",
                         (dl.ts(self.ledger.now()), row["member_no_key"]))
        self._settled_keys.add(row["member_no_key"])
        self.summary.count("uncertain_write_settled_not_found", ref)

    # -- Shopify -> AC2 ----------------------------------------------------------
    def shopify_to_ac2(self, started: datetime) -> None:
        if self.ledger.watermark(INITIAL_LINK_DONE_MARK) is None:
            # Round 7c (Owner): existing customers are linked first. Until an
            # applied initial link has completed, no sign-up is read and no
            # link or create is made (the start-up housekeeping above still
            # runs; round 8, G2 L4).
            self.summary.alert("initial_link_not_complete")
            return
        if self.config.match_rule_enabled:
            self.everybody.run_when_due()  # row 84: before the sign-ups, so before the 06:00 creates
        # Round 8 (G2 M1): pending sign-ups are re-checked under their own
        # bound, oldest first (each re-check moves it to the back), so the
        # budget below is only for new sign-ups and they are always read.
        limit = self.config.max_pending_rechecks_per_run
        pending = self.ledger.conn.execute("SELECT customer_gid, code, updated_at FROM shopify_pending WHERE state = 'PENDING' ORDER BY updated_at").fetchall()
        if self.config.match_rule_enabled:
            pending = [row for row in pending if not self._rests(row)]
        if len(pending) > limit:
            self.summary.alert("shopify_pending_backlog")
            pending = pending[:limit]
        budget = self.config.max_shopify_customers_per_run
        for row in pending:
            customer = self.shopify.customer(row["customer_gid"], self.config.birthday_month_metafield)
            if customer is None:
                self._shopify_pending(row["customer_gid"], "SKIPPED", "customer_not_found")
                self.summary.count("shopify_customer_not_found", self.ledger.ref("c", row["customer_gid"]))
                continue
            self._register(customer)
        since = self.ledger.watermark("shopify_updated_at") or dl.ts(self.config.shopify_cutover_utc)
        search = f"tag:'{REGISTRATION_TAG}' AND updated_at:>='{since}'"
        customers, complete = self.shopify.registrations(search, self.config.shopify_max_pages, self.config.birthday_month_metafield)
        for customer in customers:
            if budget <= 0:
                complete = False
                self.summary.count("shopify_customer_budget_reached")
                break
            if self.ledger.link_for_gid(customer.gid) is not None:
                self.summary.count("shopify_already_linked")
                continue
            pending_row = self.ledger.conn.execute("SELECT state FROM shopify_pending WHERE customer_gid = ?", (customer.gid,)).fetchone()
            if pending_row is not None:
                continue  # handled through the pending list
            budget -= 1
            self._register(customer)
        if complete:
            mark = started - timedelta(seconds=SHOPIFY_WATERMARK_MARGIN_SECONDS)
            with self.ledger.tx() as conn:
                self.ledger.set_watermark(conn, "shopify_updated_at", dl.ts(max(mark, self.config.shopify_cutover_utc)))
        if self.config.older_member_link_enabled and not self.config.match_rule_enabled and self.ledger.undo_readers_ready() is not None:
            self._recheck_older_skips()
        self._watch_sync_created_members()

    def _recheck_older_skips(self) -> None:
        """#268 row 53: the sign-ups skipped before the switch was on are
        looked at once, oldest first, ``OLDER_MEMBER_RECHECKS_PER_RUN`` a run:
        linked when the rule passes; otherwise still skipped, with a
        missed-match case so the owner is asked. Never a create."""

        mark = self.ledger.watermark(OLDER_MEMBER_RECHECK_MARK)
        if mark is None:
            mark = dl.ts(self.ledger.now())
            with self.ledger.tx() as conn:
                self.ledger.set_watermark(conn, OLDER_MEMBER_RECHECK_MARK, mark)
        rows = self.ledger.conn.execute(
            "SELECT customer_gid, code FROM shopify_pending WHERE state = 'SKIPPED' AND code IN (?, ?) AND updated_at < ? ORDER BY updated_at LIMIT ?",
            (*LINK_PAIR_SKIP_CODES, mark, OLDER_MEMBER_RECHECKS_PER_RUN)).fetchall()
        for row in rows:
            self.summary.count("older_member_rechecked")
            looked = self._recheck_older_skip(row["customer_gid"], row["code"])
            if looked is None:
                self.summary.count("older_member_recheck_postponed")
                continue  # #268 row 69: not every check could be read; the next run looks again
            self._shopify_pending(row["customer_gid"], *looked)  # its new time: never looked at again

    def _recheck_older_skip(self, gid: str, code: str) -> tuple[str, str] | None:
        """One earlier skip; its new state and code (the old ones when
        nothing changes). None when the member core could not be read."""

        if self.ledger.link_for_gid(gid) is not None:
            return "DONE", "already_linked"
        ref = self.ledger.ref("c", gid)
        customer = self.shopify.customer(gid, self.config.birthday_month_metafield)
        digits = phone_member_no(customer.phone)[0] if customer is not None and REGISTRATION_TAG in customer.tags else None
        candidates = self.ac2.lookup(digits, []) if digits is not None else []
        exact = list({member_no_key(r.member_no): r for r in phone_member_rows(candidates, digits)}.values()) if digits is not None else []
        if not exact:
            return "SKIPPED", code  # the customer, the tag, the phone or the member is gone since
        member = exact[0]
        if len(exact) > 1:
            self._record_missed_match(customer, member, member.member_no, "memberno_conflict", customer.registration_at or customer.created_at, ref)
            return "SKIPPED", code
        if self.ledger.reader_link_for(key=member_no_key(member.member_no)) is not None:
            self.summary.alert("member_linked_to_other_customer", ref, member_no=member.member_no)
            return "SKIPPED", "member_linked_to_other_customer"
        doubt = self._older_member_doubt(customer, digits, member, candidates, ref)
        if doubt == MEMBER_CORE_UNREADABLE:
            return None
        if doubt is not None:
            self._record_missed_match(customer, member, member.member_no, code, customer.registration_at or customer.created_at, ref)
            return "SKIPPED", code
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid, member.member_no, "matched", OLDER_MEMBER_LINK_CODE)
        self.summary.count(OLDER_MEMBER_LINK_CODE, self.ledger.ref("m", member_no_key(member.member_no)), "link")
        return "DONE", OLDER_MEMBER_LINK_CODE

    def _near_number_members(self, customer: ShopifyCustomer, digits: str, signed_up: datetime) -> list[Ac2Member]:
        """#268 row 23: the till members whose MemberNo is one slip away from
        this sign-up's number, keyed at most ``NEAR_NUMBER_WINDOW`` before or
        after it, active, in no link or open write, with partly the same name
        and no NOT SAME from the owner (nearest in time first). Till members are known from the ChangeLog
        queue; AutoCount is read only for the few numbers that are near."""

        rows = self.ledger.conn.execute("SELECT member_no FROM ac2_pending WHERE updated_at >= ? ORDER BY updated_at DESC",
                                        (dl.ts(signed_up - NEAR_NUMBER_WINDOW),)).fetchall()
        try:
            not_same = self.ledger.near_numbers_not_same(customer.gid)
            if self.config.match_rule_enabled:
                not_same |= {key for gid, key in self.desk.answered if gid == customer.gid}
        except dl.DirectLocalError:
            not_same = set()  # hold rather than create; recording the case raises the alert
        numbers = [row["member_no"] for row in rows if near_member_no(row["member_no"], digits) and member_no_key(row["member_no"]) not in not_same
                   and self.ledger.link_for_member(row["member_no"]) is None and self.ledger.open_write_for_member(row["member_no"]) is None]
        if not numbers:
            return []
        numbers = numbers[:PENDING_LOOKUP_BATCH]
        keys = {member_no_key(number) for number in numbers}
        full_name = shopify_full_name(customer.first_name, customer.last_name)
        found = [m for m in self.ac2.lookup(None, numbers)
                 if member_no_key(m.member_no) in keys and (m.is_active or "").strip() == "T" and m.created_at is not None
                 and abs(m.created_at - signed_up) <= NEAR_NUMBER_WINDOW and names_partly_match(full_name, m.name)]
        return sorted(found, key=lambda m: abs(m.created_at - signed_up))

    def _watch_sync_created_members(self) -> None:
        """Round 6: a member staff make by hand AFTER the sync created one for
        the same person (same phone, name rule) is a possible duplicate:
        alert and count only, never merged, linked or written. Read-only, for
        members this sync created in the last DUPLICATE_WATCH_DAYS days. A
        member created without a phone cannot be checked."""

        since = dl.ts(self.ledger.now() - timedelta(days=DUPLICATE_WATCH_DAYS))
        rows = self.ledger.conn.execute(
            "SELECT member_no, member_no_key FROM links WHERE origin = 'created_in_ac2' AND created_at >= ? ORDER BY created_at DESC LIMIT ?",
            (since, DUPLICATE_WATCH_PER_RUN),
        ).fetchall()
        for row in rows:
            ours = [m for m in self.ac2.lookup(None, [row["member_no"]]) if member_no_key(m.member_no) == row["member_no_key"]]
            digits = phone_member_no(ours[0].mobile_phone)[0] if len(ours) == 1 else None
            if digits is None:
                continue
            others = [
                m for m in self.ac2.lookup(digits, [])
                if member_no_key(m.member_no) != row["member_no_key"] and _phone_hit(m, digits)
                and full_name_matches(ours[0].name, m.name) and self.ledger.link_for_member(m.member_no) is None
            ]
            if others:
                self.summary.alert("possible_duplicate_member", self.ledger.ref("m", row["member_no_key"]))

    def _shopify_pending(self, gid: str, state: str, code: str, *, count_check: bool = False) -> None:
        with self.ledger.tx() as conn:
            self._set_shopify_pending(conn, gid, state, code, count_check=count_check)

    def _set_shopify_pending(self, conn: sqlite3.Connection, gid: str, state: str, code: str, *, count_check: bool = False) -> None:
        conn.execute(
            "INSERT INTO shopify_pending(customer_gid, state, code, checks, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(customer_gid) DO UPDATE SET state = excluded.state, code = excluded.code, checks = shopify_pending.checks + ?, updated_at = excluded.updated_at",
            (gid, state, code, 1 if count_check else 0, dl.ts(self.ledger.now()), 1 if count_check else 0),
        )

    def _register(self, customer: ShopifyCustomer) -> None:
        gid = customer.gid
        ref = self.ledger.ref("c", gid)
        if self.ledger.link_for_gid(gid) is not None:
            self._shopify_pending(gid, "DONE", "already_linked")
            self.summary.count("shopify_already_linked")
            return
        if REGISTRATION_TAG not in customer.tags:
            self._shopify_pending(gid, "SKIPPED", "registration_tag_absent")
            self.summary.count("shopify_registration_tag_absent", ref)
            return
        instant = customer.registration_at
        if instant is None:
            row = self.ledger.conn.execute("SELECT checks FROM shopify_pending WHERE customer_gid = ?", (gid,)).fetchone()
            if self._wait_continues("shopify", gid, 0 if row is None else row["checks"]):
                self._shopify_pending(gid, "PENDING", "registration_event_pending", count_check=True)
                self.summary.count("shopify_registration_event_pending", ref)
                return
            instant = customer.created_at  # bounded wait spent: Customer.createdAt decides
        if instant is None or instant < self.config.shopify_cutover_utc:
            self._shopify_pending(gid, "SKIPPED", "registered_before_cutover")
            self.summary.count("shopify_registered_before_cutover", ref)
            return
        digits, phone_status = phone_member_no(customer.phone)
        if phone_status == "invalid":
            self.summary.count("shopify_phone_invalid_treated_as_absent", ref)
        if self.config.match_rule_enabled:
            self._register_by_rule(customer, digits, instant, ref)
            return
        candidates = self.ac2.lookup(digits, []) if digits is not None else []
        decision = decide_shopify_to_ac2(customer, digits, candidates, timedelta(minutes=self.config.memberno_link_window_minutes), signed_up=instant)
        if decision.action == "SKIP" and decision.code == "memberno_exists_outside_window" and self._made_by_xt(gid, decision.member_no):
            # XT till status slice S4: the phone MemberNo is a record the XT
            # tool created for this very customer (a traveller who signs up
            # later): linked, not left for an operator.
            decision = Decision("LINK", XT_CREATED_LINK_CODE, decision.member_no)
        if self.config.older_member_link_enabled and decision.action == "LINK" and decision.code == "phone_and_name_match":
            # #268 row 70 (INT-AUT268-027): the name alone no longer links an
            # older member; the older-member rule below decides, or the owner.
            member = next(r for r in candidates if member_no_key(r.member_no) == member_no_key(decision.member_no))
            gap = self._outside_window(member, instant)
            if gap is not None and not self._made_by_xt(gid, decision.member_no):
                decision = Decision("SKIP", gap, decision.member_no)
        if self.config.older_member_link_enabled and decision.action == "SKIP" and decision.code in LINK_PAIR_SKIP_CODES:
            if self.ledger.reader_link_for(key=member_no_key(decision.member_no)) is not None:
                # #268 row 53: already someone's. A case would count as closed
                # by that link and never reach the owner, so an alert.
                self._shopify_pending(gid, "SKIPPED", "member_linked_to_other_customer")
                self.summary.alert("member_linked_to_other_customer", ref, member_no=decision.member_no)
                return
            member = next((r for r in candidates if member_no_key(r.member_no) == member_no_key(decision.member_no)), None)
            if self._older_member_links(customer, digits, member, candidates, ref):
                decision = Decision("LINK", OLDER_MEMBER_LINK_CODE, decision.member_no)
        elif self.config.older_member_link_enabled and decision.action == "CREATE" and decision.code in SHARED_PHONE_CODES:
            # #268 row 53: an older member with another MemberNo whose mobile
            # is this phone: linked when the rule passes, never given a second
            # member. Any doubt: the shared-phone answer, as without the rule
            # (asked again each run while it waits, so counted without a ref).
            holders = [r for r in candidates if phone_member_no(r.mobile_phone)[0] == digits]
            if len(holders) == 1 and self._older_member_links(customer, digits, holders[0], candidates, None):
                decision = Decision("LINK", OLDER_MEMBER_LINK_CODE, holders[0].member_no)
        if decision.action == "SKIP":
            self._shopify_pending(gid, "SKIPPED", decision.code)
            if decision.code in MISSED_MATCH_CODES:
                # Round 7: the phone MemberNo is in AC2 but cannot be linked
                # by time; never created again. #268 row 23: the owner decides
                # (a missed-match case, emailed by the alert wrapper).
                self.summary.alert(decision.code, ref, member_no=decision.member_no)
                member = next((r for r in candidates if member_no_key(r.member_no) == member_no_key(decision.member_no)), None)
                self._record_missed_match(customer, member, decision.member_no, decision.code, instant, ref)
            else:
                self.summary.count(decision.code, ref)
            return
        if decision.action == "LINK":
            self._link_sign_up(gid, decision.member_no, decision.code, ref)
            return
        self._create_when_due(customer, digits, decision, instant, ref)

    def _create_when_due(self, customer: ShopifyCustomer, digits: str | None, decision: Decision, instant: datetime, ref: str) -> None:
        """A sign-up with no member in AutoCount: the waits, then the create."""

        gid = customer.gid
        if self.config.near_number_check_enabled and digits is not None:
            near = self._near_number_members(customer, digits, instant)
            if near:
                # #268 row 23: probably this person, keyed with a slip. Never
                # linked and no second member made while the owner's case is
                # open: it ends when staff correct the number (the normal match
                # links it) or the owner says NOT SAME to each such member
                # (created as usual).
                self._shopify_pending(gid, "PENDING", "near_number_waiting")
                self.summary.count("near_number_waiting", ref)
                for member in near:
                    self._record_missed_match(customer, member, member.member_no, NEAR_NUMBER_CODE, instant, ref)
                return
        immediate = False
        if self.ledger.now() < deferred_create_cutoff(instant, self.config.deferred_create_local_time):
            # #155 P1 (owner D1, D3): with the immediate path on and inside
            # its window the create goes ahead now (the caps are checked just
            # before the write); staff keying still links or wins, see
            # _create_in_ac2. Otherwise round 6 as before:
            immediate = self._immediate_create_allowed()
            if not immediate:
                # Round 6 (Owner): staff create members by hand from the sign-up
                # sheet. Until the next morning's cutoff the sync only looks for
                # their member (each run re-reads this pending customer) and
                # writes nothing.
                self._shopify_pending(gid, "PENDING", "waiting_for_staff")
                self.summary.count("waiting_for_staff", ref)
                return
        if self.config.match_rule_enabled and not self.everybody.covers(gid, instant):
            # #268 row 84: no member is made for a person that a look at
            # everybody has not seen since the sign-up and this morning.
            self._shopify_pending(gid, "PENDING", LOOK_WAITING_CODE)
            self.summary.count(LOOK_WAITING_CODE, ref)
            return
        holder = self.everybody.number_holder(gid) if self.config.match_rule_enabled else None
        if holder is not None:
            taken = self.ledger.reader_link_for(key=member_no_key(holder)) is not None or member_no_key(holder) in self.desk.claims.by_key
            self._no_member(customer, None, holder, "member_linked_to_other_customer" if taken else "sign_up_mobile_on_other_member", instant, ref)
            return
        if decision.member_no is None and not self.config.ac2_create_without_phone:
            # Go-live R8 (Owner Q2 = A): past the cutoff and no usable phone.
            # Never GetNextMemberNo here: staff key this member by hand.
            # SKIPPED rows are never read again, so the alert is raised once.
            self._shopify_pending(gid, "SKIPPED", "no_phone_sign_up_needs_staff")
            self.summary.alert("no_phone_sign_up_needs_staff", ref)
            return
        member_no = decision.member_no
        if member_no is None:
            self._create_in_ac2(customer, digits, decision, ref, immediate=immediate, signed_up=instant)  # GetNextMemberNo at write time
            return
        if decision.code in SHARED_PHONE_CODES:
            member_no = self._free_suffix(member_no, include_base=decision.code == "shared_phone_name_fallback")
            if member_no is None:
                self._shopify_pending(gid, "SKIPPED", "shared_phone_member_no_exhausted")
                self.summary.count("shared_phone_member_no_exhausted", ref)
                return
            if member_no != decision.member_no and decision.code == "shared_phone_name_fallback":
                self.summary.count("shared_phone_suffix_digit")
            decision = replace(decision, member_no=member_no)
        if self.config.match_rule_enabled and self.ledger.link_for_member(member_no) is not None:
            self._no_member(customer, None, member_no, "member_linked_to_other_customer", instant, ref)
            return
        if self._member_is_linked(gid, member_no, ref):
            return
        if self.ledger.open_write_for_member(member_no) is not None:
            self._shopify_pending(gid, "SKIPPED", "member_no_held_by_open_write")
            self.summary.count("member_no_held_by_open_write", ref)
            return
        self._create_in_ac2(customer, digits, decision, self.ledger.ref("m", member_no_key(member_no)), immediate=immediate, signed_up=instant)

    def _member_is_linked(self, gid: str, member_no: str, ref: str) -> bool:
        """The AC2 member is already mapped to another Shopify customer
        (round 8, G2 H1: an alert, never silent)."""

        if self.ledger.link_for_member(member_no) is None:
            return False
        self._shopify_pending(gid, "SKIPPED", "member_linked_to_other_customer")
        self.summary.alert("member_linked_to_other_customer", ref, member_no=member_no)
        return True

    def _link_sign_up(self, gid: str, member_no: str, code: str, ref: str) -> None:
        if self._member_is_linked(gid, member_no, ref):
            return
        if self.ledger.open_write_for_customer(gid) is not None:
            # #268 row 29: as a create (``_create_in_ac2``). A run stopped
            # right after its create became UNCERTAIN leaves the customer
            # PENDING; if that create lands, this would be a second member.
            self._shopify_pending(gid, "SKIPPED", "customer_held_by_open_write")
            self.summary.alert("customer_held_by_open_write", ref, member_no=member_no)
            return
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, gid, member_no, "matched", code)
        self._shopify_pending(gid, "DONE", code)
        self.summary.count(code, self.ledger.ref("m", member_no_key(member_no)), "link")

    # -- #268 row 83: the matching rule on both sides ------------------------------
    def _rests(self, row: sqlite3.Row) -> bool:
        """A sign-up that waits for the owner's answer, read less than
        ``MATCH_LOOK_AGAIN`` ago: every full look signs in to AutoCount, and
        an answer may take days. An answer ends the rest at once."""

        gid, looked = row["customer_gid"], row["updated_at"]
        if row["code"] != MATCH_WAITING_CODE or self.ledger.now() - dl.parse_ts(looked) >= MATCH_LOOK_AGAIN:
            return False
        try:
            answered = any(customer == gid and when >= looked for (customer, _), (_, when) in self.ledger.answered_pairs().items())
            return not answered and bool(self.ledger.open_cases(gid=gid))
        except dl.DirectLocalError:
            return False

    def _rule_ready(self) -> bool:
        why = self.desk.not_ready()
        if why is None:
            return True
        self.summary.alert(MATCH_NOT_READY_CODE)
        self.summary.count(f"{MATCH_NOT_READY_CODE}_{why}")
        return False

    def _made_by_xt_in(self, look: MatchLook) -> tuple[str, Ac2Member] | None:
        """XT till status slice S4, as without the rule: a record the XT tool
        made for this very customer is theirs; nothing is compared. Not after
        a person answered the pair, and not when a side is linked or had a
        link that was undone: the rule asks about those."""

        return next(((gid, member) for gid in look.customers for key, member in look.members.items()
                     if self._made_by_xt(gid, member.member_no) and (gid, key) not in self.desk.answered and not self.ledger.undone_links(gid, key)
                     and link_blocker(self.ledger, self.desk.claims, gid, member.member_no, same_claim_ok=True) is None), None)

    def _ask(self, look: MatchLook, ref: str) -> bool:
        """Keep each question of this look; one that is open already, in any
        form the owner can answer with LINK, is not asked twice. False when
        one could not be kept: the caller must look again."""

        kept = True
        for answer in look.questions:
            customer, member = look.customers[answer.customer], look.members[answer.member]
            self.summary.count(answer.question, ref)
            try:
                if any(row["code"] in LINK_PAIR_SKIP_CODES for row in self.ledger.open_cases(gid=answer.customer, key=answer.member)):
                    continue
                self.ledger.leave_backlog(answer.customer, answer.member)
                self.ledger.record_missed_match(
                    answer.customer, member.member_no, answer.question, signed_up=customer.registration_at or customer.created_at,
                    member_created=member.created_at, names_match=answer.name in (member_match.CLOSE, member_match.PART))
            except (dl.DirectLocalError, OSError):
                self.summary.alert("missed_match_unrecorded", ref)
                kept = False
        return kept

    def _no_member(self, customer: ShopifyCustomer, holder: Ac2Member | None, member_no: str, code: str, signed_up: datetime, ref: str) -> None:
        """This sign-up gets no member: its mobile is on somebody else's
        (``holder``, where AutoCount has it). Kept as a line of the
        missed-match list, which is emailed until this person has a member or
        the owner says done; the sign-up is closed only once it is kept."""

        if not self._record_missed_match(customer, holder, member_no, NO_MEMBER_CODE, signed_up, ref):
            self._shopify_pending(customer.gid, "PENDING", "missed_match_unrecorded")
            return
        self._shopify_pending(customer.gid, "SKIPPED", code)
        self.summary.count(code, ref)

    def _register_by_rule(self, customer: ShopifyCustomer, digits: str | None, instant: datetime, ref: str) -> None:
        """One sign-up under the matching rule: linked, asked, or (nobody in
        AutoCount fits) the staff wait and the create as before. Waits, never
        a create, while a question about it is open or the rule cannot read
        everything it needs."""

        gid = customer.gid
        if not self._rule_ready():
            self._shopify_pending(gid, "PENDING", MATCH_NOT_READY_CODE)
            return
        try:
            look = self.desk.look_customer(customer)
        except MemberNumberTwice as twice:
            self._shopify_pending(gid, "PENDING", twice.code)
            self.summary.alert(twice.code, ref, member_no=twice.member_no)
            return
        made = self._made_by_xt_in(replace(look, customers={gid: customer}))
        if made is not None:
            self._link_sign_up(gid, made[1].member_no, XT_CREATED_LINK_CODE, ref)
            return
        if look.link is not None:
            member_no = look.members[look.link.member].member_no
            if self.ledger.open_write_for_member(member_no) is not None:
                # It may become another customer's: decided once that write is settled.
                self._shopify_pending(gid, "PENDING", "member_no_held_by_open_write")
                self.summary.count("member_no_held_by_open_write", ref)
                return
            self._link_sign_up(gid, member_no, MATCH_RULE_LINK_CODE, ref)
            return
        self._ask(look, ref)
        # An almost-the-same number holds the sign-up by its own check, below.
        if look.questions or any(row["code"] != NEAR_NUMBER_CODE for row in self.ledger.open_cases(gid=gid)):
            try:
                self.ledger.leave_backlog(gid)  # this person waits for the answer, so the owner has to see the question
            except (dl.DirectLocalError, OSError):
                self._shopify_pending(gid, "PENDING", "missed_match_unrecorded")  # tried again at the next run
                self.summary.alert("missed_match_unrecorded", ref)
                return
            self._shopify_pending(gid, "PENDING", MATCH_WAITING_CODE)
            self.summary.count(MATCH_WAITING_CODE, ref)
            return
        # Nobody fits, or only a member the owner said is someone else, or one
        # that has its own customer. A new member needs a free number.
        same_mobile = {a.code: look.members[a.member] for a in look.answers if a.mobile == member_match.SAME}
        if member_match.ALREADY_LINKED in same_mobile:
            holder = same_mobile[member_match.ALREADY_LINKED]
            self._no_member(customer, holder, holder.member_no, "member_linked_to_other_customer", instant, ref)
            return
        decision = decide_shopify_to_ac2(customer, digits, look.members.values(), signed_up=instant)
        if decision.action != "CREATE" or same_mobile:
            holder = next(iter((*same_mobile.values(), *look.members.values())))  # the look lists the mobile's own hits first
            self._no_member(customer, holder, holder.member_no, "sign_up_mobile_on_other_member", instant, ref)
            return
        self._create_when_due(customer, digits, decision, instant, ref)

    def _member_by_rule(self, member: Ac2Member, key: str, ref: str) -> bool:
        """One new AutoCount member under the matching rule. False when no
        online customer has its mobile or its email: the caller goes on as
        without the rule. A question is kept and the member is done here."""

        if not self._rule_ready():
            return True  # stays pending
        phone = _ac2_phone(member)
        waiting, sure = self._pending_sign_ups_with_phone(phone) if phone is not None and member_no_key(member.member_no) in member_no_forms(phone) else ([], True)
        try:
            look = self.desk.look_member(member, also=waiting)
        except MemberNumberTwice as twice:
            self._ac2_done(key, "PENDING", twice.code)  # decided once staff corrected one of the two
            self.summary.alert(twice.code, ref, member_no=twice.member_no)
            return True
        if not look.customers:
            return self._hold_for_sign_up(member, key, ref) if not sure else False
        made = self._made_by_xt_in(replace(look, members={key: member}))
        link = look.link
        if made is not None or link is not None:
            gid, code = (made[0], XT_CREATED_LINK_CODE) if made is not None else (link.customer, MATCH_RULE_LINK_CODE)
            if self._held_by_open_write(gid, member, key, ref):
                return True
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, gid, member.member_no, "matched", code)
            self._ac2_done(key, "DONE", code)
            self.summary.count(code, ref, "link")
            return True
        if not self._ask(look, ref):
            self._ac2_done(key, "PENDING", "missed_match_unrecorded")
        elif look.questions:
            self._ac2_done(key, "SKIPPED", look.questions[0].question)
        elif any(a.code == member_match.ALREADY_LINKED for a in look.answers):
            self._ac2_done(key, "SKIPPED", "shopify_customer_linked_to_other_member")
            self.summary.alert("shopify_customer_linked_to_other_member", ref, member_no=member.member_no)
        else:
            # Someone else has its mobile or its email online: never a second customer.
            digits = match_member(member).phones
            code = "ac2_phone_on_other_customer" if any(phone_member_no(c.phone)[0] in digits for c in look.customers.values()) else "ac2_email_on_other_customer"
            self._ac2_done(key, "SKIPPED", code)
            self.summary.count(code, ref)
        return True

    def _outside_window(self, member: Ac2Member, signed_up: datetime | None) -> str | None:
        """Why this member's created time does not show it is the sign-up's
        (a ``LINK_PAIR_SKIP_CODES`` code), or None inside the window."""

        if member.created_at is None or signed_up is None:
            return "created_time_missing"
        return "memberno_exists_outside_window" if abs(member.created_at - signed_up) > timedelta(minutes=self.config.memberno_link_window_minutes) else None

    def _member_no_taken(self, numbers: list[str]) -> set[str]:
        """Keys of the numbers held in AC2 (trimmed, case-insensitive) or by
        this ledger (a link or an open write)."""

        taken = {member_no_key(m.member_no) for m in self.ac2.lookup(None, numbers)}
        for number in numbers:
            if self.ledger.link_for_member(number) is not None or self.ledger.open_write_for_member(number) is not None:
                taken.add(member_no_key(number))
        return taken

    def _free_suffix(self, base: str, *, include_base: bool = True) -> str | None:
        candidates = suffix_candidates(base) if include_base else suffix_candidates(base)[1:]
        taken = self._member_no_taken(candidates)
        return next((c for c in candidates if member_no_key(c) not in taken), None)

    def _allocate_generator(self) -> tuple[str | None, str]:
        """AutoCount's own number (``GetNextMemberNo``, a preview that saving
        does not advance, observed 16 Oct 2026). A taken preview continues in
        the generator's format (``member_no_successor``), at most three
        candidates, each checked against AC2 and this ledger."""

        if self.config.autocount_book == LIVE_BOOK:
            # Go-live R8: never on the live book (the bridge refuses
            # next-member-no there too); config and _register stop it first.
            return None, "member_no_generator_not_authorised"
        try:
            candidate = self.ac2.next_member_no()
        except dl.DirectLocalError:
            return None, "member_no_generator_failed"
        # Numbers this ledger already used: the preview does not advance after
        # a save, so continue above them instead of spending candidates.
        tried: set[str] = {row[0] for row in self.ledger.conn.execute("SELECT member_no FROM links UNION SELECT member_no FROM writes")}
        for _ in range(dl.MAX_MEMBER_NO_CANDIDATES):
            if not isinstance(candidate, str) or not dl.MEMBER_NO_RE.fullmatch(candidate):
                return None, "member_no_generator_invalid"
            if member_no_key(candidate) not in self._member_no_taken([candidate]):
                return candidate, "no_phone_generator_member_no"
            tried.add(candidate)
            candidate = dl.member_no_successor(candidate, tried)
            if candidate is None:
                return None, "member_no_generator_not_advancing"
        return None, "member_no_candidates_exhausted"

    def _create_in_ac2(self, customer: ShopifyCustomer, digits: str | None, decision: Decision, member_ref: str, *,
                       immediate: bool = False, signed_up: datetime | None = None) -> None:
        """``immediate``: before the 06:00 cutoff, through the #155 P1 path
        (capped; counted ``created_immediately``). Otherwise the 06:00 rule
        (``created_after_wait``). Every other rule is the same for both."""

        gid = customer.gid
        member_no = decision.member_no
        if self.ledger.open_write_for_customer(gid) is not None:
            # G2 H2: an earlier write for this customer may still land (a
            # killed run's child); another create would be a second member.
            # Never re-sent blindly, like any unclear result.
            self._shopify_pending(gid, "SKIPPED", "customer_held_by_open_write")
            self.summary.alert("customer_held_by_open_write", member_ref)
            return
        name = " ".join(part.strip() for part in (customer.first_name, customer.last_name) if isinstance(part, str) and part.strip())
        if not name:
            self._shopify_pending(gid, "SKIPPED", "name_missing")
            self.summary.count("shopify_name_missing", member_ref)
            return
        month = birthday_month(customer.birthday_value)
        if customer.birthday_value not in (None, "") and month is None:
            self.summary.count("birthday_month_unparsed", member_ref)
        payload = sync_p1_payload(customer, name, digits, self.config.ac2_create_member_type, month, self._today_sgt)
        issue = dl.autocount_text_issue(payload)
        if issue or (member_no is not None and not dl.MEMBER_NO_RE.fullmatch(member_no)):
            self._shopify_pending(gid, "SKIPPED", issue or "member_no_invalid")
            self.summary.count(issue or "member_no_invalid", member_ref)
            return
        if immediate and self._create_rate_capped():
            self._cap_hold(gid, member_ref)
            return
        try:
            self._spend_write(self.config.ac2_create_enabled, "ac2_create_disabled")
        except WriteRefused as refused:
            self._shopify_pending(gid, "PENDING", refused.code)
            self.summary.count(refused.code, member_ref, "would_create")
            if refused.code == "ac2_create_disabled":
                # Dry run (round 5): count the MemberNo rule this create would
                # use, as a real create counts it; nothing else changes.
                self._count_decision(decision)
                # Round 8 (G2 M1): past the cutoff with creates off it stays
                # pending for good: an operator must know.
                self.summary.alert("sign_up_past_cutoff_create_disabled", self.ledger.ref("c", gid), member_no=member_no)
            return
        if member_no is None:
            # Allocated only when the write will really start.
            member_no, code = self._allocate_generator()
            if member_no is None:
                self.summary.writes -= 1  # nothing was written
                self._shopify_pending(gid, "PENDING", code)
                self.summary.count(code, member_ref)
                return
            member_ref = self.ledger.ref("m", member_no_key(member_no))
            if self.ledger.link_for_member(member_no) is not None or self.ledger.open_write_for_member(member_no) is not None:
                self.summary.writes -= 1
                self._shopify_pending(gid, "PENDING", "member_no_held_by_open_write")
                self.summary.count("member_no_held_by_open_write", member_ref)
                return
        write_id = self._intent("shopify_to_ac2", member_no, gid, self.ledger.identity_digest(name, digits))
        state, code = self.ac2.create_member(member_no, payload, write_id=write_id)
        with self.ledger.tx() as conn:
            if state == "CREATED_VERIFIED":
                self._close_write(conn, write_id, "DONE", "created")
                self.ledger.add_link(conn, gid, member_no, "created_in_ac2", decision.code)
            elif state == "NOT_WRITTEN_PROVEN":
                self._close_write(conn, write_id, "NOT_WRITTEN", code)
            else:
                self._close_write(conn, write_id, "UNCERTAIN", code or state.lower())
        if state == "CREATED_VERIFIED":
            self._shopify_pending(gid, "DONE", decision.code)
            self.summary.count("ac2_member_created", member_ref, "create")
            if immediate:
                # #155 P1: a count, not an alert (one per sign-up would flood
                # the digest); the 06:00 path below keeps its alert.
                self.summary.count("created_immediately")
            else:
                # Round 6: every sync create comes after the staff wait; the
                # operator checks staff did not make the member too.
                self.summary.alert("created_after_wait")
            if self.config.immediate_create_enabled and signed_up is not None:
                self.summary.latencies.append(max(int((self.ledger.now() - signed_up).total_seconds()), 0))
            self._count_decision(decision)
        elif state == "NOT_WRITTEN_PROVEN":
            self._shopify_pending(gid, "PENDING", "ac2_not_written")
            self.summary.count("ac2_create_not_written", member_ref)
            if code == "member_type_unknown":
                # Go-live R7: the configured type is not in the book; every
                # create is refused before the claim until an operator fixes it.
                self.summary.alert("member_type_unknown", member_ref)
        else:
            self._shopify_pending(gid, "SKIPPED", "ac2_write_uncertain")
            self.summary.count("ac2_create_uncertain", member_ref)

    def _count_decision(self, decision: Decision) -> None:
        self.summary.count(decision.code)
        for note in decision.notes:
            self.summary.count(note)

    def _unparsed_skips_recent(self) -> list[str] | None:
        """BF2c (F4): the times of the unparsable-row skips of the last 24
        hours (oldest first). None when the stored value cannot be read: no
        more row is skipped then (fails closed; the read stops and alerts)."""

        value = self.ledger.watermark(CHANGELOG_UNPARSED_SKIPS)
        if value is None:
            return []
        try:
            stamps = json.loads(value)
        except (json.JSONDecodeError, RecursionError):
            return None
        if not isinstance(stamps, list) or not all(isinstance(s, str) and dl.parse_created_at(s) is not None for s in stamps):
            return None
        since = self.ledger.now() - CHANGELOG_UNPARSED_SKIP_WINDOW
        return sorted(s for s in stamps if dl.parse_created_at(s) > since)

    # -- AC2 -> Shopify ----------------------------------------------------------
    def ac2_to_shopify(self) -> None:
        if self._read_changelog() if self._changelog_read is None else self._changelog_read:
            self._process_ac2_pending()

    def _read_changelog(self) -> bool:
        """Queue the members inserted in AutoCount since the last read. False
        when the queue is not to be decided this run (reads are off, the
        first run, or the numbering went backwards)."""

        column = self.config.changelog_xml_column
        if column is None:
            self.summary.count("changelog_column_unconfigured")
            return False
        overlap = self.config.changelog_overlap
        watermark = self.ledger.watermark("ac2_changelog_id")
        if watermark is None:
            self._initialise_changelog(column, overlap)
            return False
        current = int(watermark)
        self._baseline_overlap(column, current, overlap)
        after = max(current - overlap, 0) if overlap else current
        rows, max_id = self.ac2.changelog_inserts(after, self.config.changelog_batch + overlap, column)
        if max_id < current:
            # ChangeLog numbering went backwards (reseed or restore): refuse,
            # never reset the watermark automatically.
            self.summary.alert("changelog_id_reset_detected")
            return False
        unparsed = 0
        for row_id, xml_text in sorted(rows, key=lambda item: item[0]):
            if self.ledger.conn.execute("SELECT 1 FROM changelog_seen WHERE id = ?", (row_id,)).fetchone() is not None:
                if row_id > current:
                    self.summary.count("changelog_row_replayed")  # a replay is a no-op
                continue  # an overlap re-read of a processed row: nothing to do
            member = parse_changelog_member(xml_text)
            if member is None:
                # Every run that meets one alerts (a person looks).
                self.summary.alert("changelog_row_unparsed")
                recent = self._unparsed_skips_recent()
                if unparsed >= CHANGELOG_UNPARSED_SKIP_MAX or recent is None or len(recent) >= CHANGELOG_UNPARSED_SKIP_MAX:
                    # Too many in one run, or (BF2c, F4) in the last 24 hours:
                    # stop here as before; the watermark stays at the last good
                    # ID, so this row and everything after it are read again
                    # next run.
                    break
                # BF2b (Controller answer N2): counted and skipped (marked
                # seen, the watermark moves past it), so one bad row no longer
                # blocks every later insert. The backfill re-sweep finds the
                # member.
                unparsed += 1
                with self.ledger.tx() as conn:
                    self.ledger.set_watermark(conn, CHANGELOG_UNPARSED_SKIPS, json.dumps(sorted([*recent, dl.ts(self.ledger.now())])))
                    conn.execute("INSERT INTO changelog_seen(id, seen_at) VALUES (?, ?)", (row_id, dl.ts(self.ledger.now())))
                    if row_id > current:
                        self.ledger.set_watermark(conn, "ac2_changelog_id", str(row_id))
                        current = row_id
                self.summary.count("changelog_row_unparsed_skipped")
                continue
            with self.ledger.tx() as conn:
                key = member_no_key(member.member_no)
                conn.execute(
                    "INSERT OR IGNORE INTO member_snapshots(member_no_key, changelog_id, digest, first_seen_at) VALUES (?, ?, ?, ?)",
                    (key, row_id, self.ledger.digest(member), dl.ts(self.ledger.now())),
                )
                if self.ledger.link_for_member(member.member_no) is not None or self.ledger.open_write_for_member(member.member_no) is not None:
                    self.summary.count("ac2_insert_linked_or_own_write")  # loop prevention
                else:
                    inserted = conn.execute(
                        "INSERT OR IGNORE INTO ac2_pending(member_no_key, member_no, changelog_id, state, updated_at) VALUES (?, ?, ?, 'PENDING', ?)",
                        (key, member.member_no, row_id, dl.ts(self.ledger.now())),
                    ).rowcount
                    self.summary.count("ac2_insert_queued" if inserted else "ac2_insert_already_seen")
                    if not inserted and self.config.match_rule_enabled:
                        # Row 106: another member under a number that was keyed before.
                        self.ledger.set_watermark(conn, KEYED_AGAIN_MARK + self.ledger.ref("m", key), dl.ts(self.ledger.now()))
                if row_id <= current:
                    self.summary.count("changelog_late_row_processed")
                conn.execute("INSERT INTO changelog_seen(id, seen_at) VALUES (?, ?)", (row_id, dl.ts(self.ledger.now())))
                if row_id > current:
                    self.ledger.set_watermark(conn, "ac2_changelog_id", str(row_id))
                    current = row_id
        with self.ledger.tx() as conn:
            conn.execute("DELETE FROM changelog_seen WHERE id <= ?", (current - overlap,))  # never re-read again
        return True

    def _initialise_changelog(self, column: str, overlap: int) -> None:
        """First run: start from the current highest ID (history is the
        phase-2 backfill). Rows already visible inside the overlap window
        are history too, so they are marked seen; an insert that commits
        later below the watermark is then still processed."""

        _, max_id = self.ac2.changelog_inserts(None, 1, column)
        visible: list = []
        if overlap and max_id > 0:
            visible, _ = self.ac2.changelog_inserts(max(max_id - overlap, 0), overlap, column)
        with self.ledger.tx() as conn:
            for row_id, _xml in visible:
                if row_id <= max_id:
                    conn.execute("INSERT OR IGNORE INTO changelog_seen(id, seen_at) VALUES (?, ?)", (row_id, dl.ts(self.ledger.now())))
            self.ledger.set_watermark(conn, "ac2_changelog_id", str(int(max_id)))
            self.ledger.set_watermark(conn, OVERLAP_MARK, str(overlap))
        self.summary.count("changelog_watermark_initialised")

    def _baseline_overlap(self, column: str, current: int, overlap: int) -> None:
        """G2 H3 (Option A): the seen IDs cover the overlap window only when
        the last run used at least this overlap. A ledger without the stored
        overlap (upgraded from v1, or written before this rule) or a larger
        overlap than stored would re-read rows that were never recorded or
        were already pruned, and queue history as new. Those rows are marked
        seen without processing, as on the first run (the same accepted risk:
        an insert committing late inside the window on that one run is
        treated as history). A numbering reset is left to the main read."""

        stored = self.ledger.watermark(OVERLAP_MARK)
        if stored is not None and int(stored) >= overlap:
            if int(stored) != overlap:
                with self.ledger.tx() as conn:  # smaller now: pruning follows it
                    self.ledger.set_watermark(conn, OVERLAP_MARK, str(overlap))
            return
        rows: list = []
        if overlap and current > 0:
            rows, max_id = self.ac2.changelog_inserts(max(current - overlap, 0), overlap, column)
            if max_id < current:
                return
        marked = 0
        with self.ledger.tx() as conn:
            for row_id, _xml in rows:
                if row_id <= current:
                    marked += conn.execute("INSERT OR IGNORE INTO changelog_seen(id, seen_at) VALUES (?, ?)", (row_id, dl.ts(self.ledger.now()))).rowcount
            self.ledger.set_watermark(conn, OVERLAP_MARK, str(overlap))
        if overlap:
            self.summary.alert("changelog_overlap_baselined")
            for _ in range(marked):
                self.summary.count("changelog_overlap_baselined_rows")

    def _ac2_done(self, key: str, state: str, code: str, *, count_check: bool = False) -> None:
        with self.ledger.tx() as conn:
            conn.execute(
                "UPDATE ac2_pending SET state = ?, code = ?, checks = checks + ?, updated_at = ? WHERE member_no_key = ?",
                (state, code, 1 if count_check else 0, dl.ts(self.ledger.now()), key),
            )

    def _requeue_stuck_holds(self) -> None:
        """Round 10 (G2 L8): ``ac2_member_hold_stuck`` only means the pending
        sign-ups could not all be read. Once they can (no more PENDING than
        ``max_pending_rechecks_per_run``, the ``sure`` rule), every stuck
        member is PENDING again with ``checks`` 0 and is decided like any
        other: linked, or created in Shopify for a genuine walk-in. A later
        backlog can hold it again for the same bounded wait (one more stuck
        alert)."""

        limit = self.config.max_pending_rechecks_per_run
        backlog = self.ledger.conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM shopify_pending WHERE state = 'PENDING' LIMIT ?)", (limit + 1,)).fetchone()[0]
        if backlog > limit:
            return
        keys = [row["member_no_key"] for row in self.ledger.conn.execute("SELECT member_no_key FROM ac2_pending WHERE state = 'SKIPPED' AND code = 'ac2_member_hold_stuck'")]
        for key in keys:
            with self.ledger.tx() as conn:
                conn.execute(
                    "UPDATE ac2_pending SET state = 'PENDING', code = 'hold_requeued', checks = 0, updated_at = ? WHERE member_no_key = ?",
                    (dl.ts(self.ledger.now()), key),
                )
            self.summary.count("ac2_member_hold_requeued", self.ledger.ref("m", key))

    def _requeue_out_of_scope(self) -> None:
        """#155 BF2b (Controller ruling on BF2a Q4): a row SKIPPED as
        ``ac2_member_out_of_scope`` (for example a ``Default`` till member)
        is PENDING again once OUT_OF_SCOPE_RECHECK_AFTER has passed since it
        was decided, oldest first, at most OUT_OF_SCOPE_REQUEUE_PER_RUN a run
        and only while this run's lookup batch has room. It is then decided
        like any other row: still out of scope, SKIPPED again (read again a
        day later); in scope (the type moved, active, expiry ok), linked or
        created. No lookup of its own: it rides in the run's one lookup."""

        queued = self.ledger.conn.execute("SELECT COUNT(*) FROM ac2_pending WHERE state = 'PENDING'").fetchone()[0]
        room = min(OUT_OF_SCOPE_REQUEUE_PER_RUN, PENDING_LOOKUP_BATCH - queued)
        if room <= 0:
            return
        due = dl.ts(self.ledger.now() - OUT_OF_SCOPE_RECHECK_AFTER)
        keys = [row["member_no_key"] for row in self.ledger.conn.execute(
            "SELECT member_no_key FROM ac2_pending WHERE state = 'SKIPPED' AND code = 'ac2_member_out_of_scope' AND updated_at <= ? "
            "ORDER BY updated_at, member_no_key LIMIT ?", (due, room))]
        for key in keys:
            with self.ledger.tx() as conn:
                conn.execute("UPDATE ac2_pending SET state = 'PENDING', code = 'out_of_scope_recheck', checks = 0, updated_at = ? WHERE member_no_key = ?",
                             (dl.ts(self.ledger.now()), key))
            self.summary.count("ac2_member_out_of_scope_rechecked", self.ledger.ref("m", key))

    def _process_ac2_pending(self) -> None:
        self._requeue_stuck_holds()
        self._requeue_out_of_scope()
        # Go-live L10 (G2 r10): a row waiting only for shopify_create_enabled
        # (code would_create) must not hold a batch slot while creates are
        # off, so every other PENDING row is read first, oldest first; the
        # would_create rows follow oldest first. G2 #281 LATER-1: once creates
        # are on, the whole queue is read oldest first (plain changelog_id),
        # so a new walk-in never jumps the backlog.
        if self.config.shopify_create_enabled:
            order_sql = "SELECT * FROM ac2_pending WHERE state = 'PENDING' ORDER BY changelog_id LIMIT ?"
        else:
            order_sql = "SELECT * FROM ac2_pending WHERE state = 'PENDING' ORDER BY (code IS 'would_create'), changelog_id LIMIT ?"
        pending = self.ledger.conn.execute(order_sql, (PENDING_LOOKUP_BATCH,)).fetchall()
        if not pending:
            return
        if len(pending) == PENDING_LOOKUP_BATCH and all(row["code"] == "would_create" for row in pending):
            # Nothing decidable is left in a full batch: one alert per run.
            self.summary.alert("ac2_pending_would_create_backlog")
        found = {member_no_key(m.member_no): m for m in self.ac2.lookup(None, [row["member_no"] for row in pending])}
        for row in pending:
            key = row["member_no_key"]
            ref = self.ledger.ref("m", key)
            if self.ledger.link_for_member(row["member_no"]) is not None or self.ledger.open_write_for_member(row["member_no"]) is not None:
                self._ac2_done(key, "DONE", "already_linked")
                self.summary.count("ac2_already_linked")
                continue
            member = found.get(key)
            if member is None:
                self._ac2_done(key, "SKIPPED", "ac2_member_not_found")  # deleted or renumbered since the insert
                self.summary.count("ac2_member_not_found", ref)
                continue
            if key in self._settled_keys:
                continue  # BF2a (design 2.8): settled in this run, decided again next run
            if member_scope_code(member, self.config.shopify_create_member_types, self._today_sgt()) is not None:
                # BF2a (design 2.2, 2.3.3): another type, inactive or expired.
                self._ac2_done(key, "SKIPPED", "ac2_member_out_of_scope")
                self.summary.count("ac2_member_out_of_scope", ref)
                continue
            if self.config.match_rule_enabled and self._member_by_rule(member, key, ref):
                continue
            digits = _ac2_phone(member)
            email = usable_email(member.email_address)
            if digits is None and email is None:
                self._ac2_done(key, "SKIPPED", "ac2_member_without_phone")
                self.summary.count("ac2_member_without_phone", ref)
                continue
            if digits is None:
                self._s6_by_email(member, None, email, key, ref)  # BF2a: email-only member
                continue
            forms = member_no_forms(digits)
            phone_form = member_no_key(member.member_no) in forms
            if phone_form and len({member_no_key(r.member_no) for r in self.ac2.lookup(digits, []) if _phone_hit(r, digits) and member_no_key(r.member_no) in forms}) > 1:
                # Round 9 (G2 M2): both forms of the phone are MemberNos: the
                # Shopify -> AC2 conflict rule. Never linked, never created.
                self._ac2_done(key, "SKIPPED", "memberno_conflict")
                self.summary.alert("memberno_conflict", ref, member_no=member.member_no)
                continue
            if self.config.match_rule_enabled:
                self._s6_by_email(member, digits, email, key, ref)  # row 83: nobody online fits
                continue
            customers = self.shopify.find_by_phone(e164(digits))
            if phone_form and not customers:
                # Round 8 (G2 H1): a sign-up the phone search does not show
                # yet is still a sign-up: look in the pending list too.
                customers, sure = self._pending_sign_ups_with_phone(digits)
                if not customers and not sure:
                    self._hold_for_sign_up(member, key, ref)
                    continue
            if len(customers) > 1:
                self._ac2_done(key, "SKIPPED", "shopify_phone_on_multiple_customers")
                self.summary.count("shopify_phone_on_multiple_customers", ref)
                continue
            if len(customers) == 1 and phone_form:
                self._ac2_member_by_time(row, member, customers[0], key, ref)
                continue
            if len(customers) == 1:
                customer = customers[0]
                if not full_name_matches(shopify_full_name(customer.first_name, customer.last_name), member.name):
                    # Owner (2026-10-21): another name (Q1 word rule) is
                    # another person; never linked. BF2a (design 2.3.3,
                    # Controller decision 2): held for a person, never a
                    # second customer without the phone.
                    self._ac2_done(key, "SKIPPED", "ac2_phone_on_other_customer")
                    self.summary.count("ac2_phone_on_other_customer", ref)
                    for note in name_fallback_notes(member.name, [shopify_full_name(customer.first_name, customer.last_name)]):
                        self.summary.count(note)
                elif (link := self.ledger.link_for_gid(customer.gid)) is not None:
                    if link["origin"] == "created_in_ac2":
                        # Round 6: staff made a member for a person the sync
                        # already created: possible duplicate, never merged.
                        self._ac2_done(key, "SKIPPED", "possible_duplicate_member")
                        self.summary.alert("possible_duplicate_member", ref)
                    else:
                        self._ac2_done(key, "SKIPPED", "shopify_customer_linked_to_other_member")
                        self.summary.alert("shopify_customer_linked_to_other_member", ref, member_no=member.member_no)
                elif self._held_by_open_write(customer.gid, member, key, ref):
                    pass
                elif self.config.older_member_link_enabled:
                    # #268 row 70: as the sign-up side; the name alone links
                    # only a member keyed within the window.
                    self._ac2_member_by_time(row, member, customer, key, ref, code="shopify_phone_and_name_match")
                else:
                    with self.ledger.tx() as conn:
                        self.ledger.add_link(conn, customer.gid, member.member_no, "matched", "shopify_phone_and_name_match")
                    self._ac2_done(key, "DONE", "linked_existing_shopify_customer")
                    self.summary.count("linked_existing_shopify_customer", ref, "link")
                continue
            self._s6_by_email(member, digits, email, key, ref)

    def _hold_for_sign_up(self, member: Ac2Member, key: str, ref: str) -> bool:
        """A member whose sign-up may still be among the pending ones that
        were not all read. Always True: held."""

        checks = self.ledger.conn.execute("SELECT checks FROM ac2_pending WHERE member_no_key = ?", (key,)).fetchone()["checks"]
        if self._wait_continues("ac2", key, checks):
            self._ac2_done(key, "PENDING", "held_for_sign_up", count_check=True)
            self.summary.alert("ac2_member_held_for_sign_up", ref, member_no=member.member_no)
        else:
            # Round 9 (G2 L6): the same bounded wait as the sign-up
            # time hold; never created while stuck. Round 10 (G2
            # L8): re-queued once the backlog clears.
            self._ac2_done(key, "SKIPPED", "ac2_member_hold_stuck", count_check=True)
            self.summary.alert("ac2_member_hold_stuck", ref, member_no=member.member_no)
        return True

    def _s6_by_email(self, member: Ac2Member, digits: str | None, email: str | None, key: str, ref: str) -> None:
        """#155 BF2a (design 2.3.3): no Shopify customer holds the member's
        phone (or the member has none). Without a usable email: not created.
        With one: held when another AutoCount member has it; linked when one
        customer holds it under the same name (and no other phone); held when
        that customer is someone else; never created with the decline
        marker; otherwise created. New codes are counts, except the alert when
        the customer has an open write (``_held_by_open_write``).
        BF2b (G2 LATER 5): with ``shopify_create_enabled`` false, a member
        that could only end ``would_create`` skips the AutoCount email check
        (one AutoCount sign-in a row a run) unless the email read finds a
        customer; the row is decided in full once creates are on. BF2b (G2
        LATER 8): before a create, a member whose phone another AutoCount
        member holds is SKIPPED (``ac2_phone_shared_in_ac2``, a count), as
        the backfill's A7."""

        if email is None:
            self._ac2_done(key, "SKIPPED", "ac2_member_phone_only_not_created")
            self.summary.count("ac2_member_phone_only_not_created", ref)
            return
        deferred = not self.config.shopify_create_enabled and member.no_shopify is False
        if not deferred and self._s6_email_shared(member, email, key, ref):
            return
        found = self.shopify.find_by_email(email)
        if found is not None:
            if deferred and self._s6_email_shared(member, email, key, ref):
                return
            theirs = phone_member_no(found.phone)[0]
            if self.config.match_rule_enabled:
                # Row 83: the rule found nobody, so this is an email it does
                # not trust (a placeholder); no link by the older name rule.
                self._ac2_done(key, "SKIPPED", "ac2_email_on_other_customer")
                self.summary.count("ac2_email_on_other_customer", ref)
            elif (link := self.ledger.link_for_gid(found.gid)) is not None:
                # The same existing alerts as the phone path.
                code = "possible_duplicate_member" if link["origin"] == "created_in_ac2" else "shopify_customer_linked_to_other_member"
                self._ac2_done(key, "SKIPPED", code)
                self.summary.alert(code, ref, member_no=member.member_no)
            elif (digits is not None and theirs is not None and theirs != digits) or not full_name_matches(
                    shopify_full_name(found.first_name, found.last_name), member.name):
                self._ac2_done(key, "SKIPPED", "ac2_email_on_other_customer")
                self.summary.count("ac2_email_on_other_customer", ref)
            elif self._held_by_open_write(found.gid, member, key, ref):
                pass
            else:
                with self.ledger.tx() as conn:
                    self.ledger.add_link(conn, found.gid, member.member_no, "matched", "linked_existing_shopify_customer_by_email")
                self._ac2_done(key, "DONE", "linked_existing_shopify_customer_by_email")
                self.summary.count("linked_existing_shopify_customer_by_email", ref, "link")
            return
        if member.no_shopify is not False:
            # The decline marker (or a row that did not say): never created.
            self._ac2_done(key, "SKIPPED", "ac2_member_declined_not_created")
            self.summary.count("ac2_member_declined_not_created", ref)
            return
        if digits is not None and self.config.shopify_create_enabled and any(
                member_no_key(other.member_no) != key and _phone_hit(other, digits) for other in self.ac2.lookup(digits, [])):
            self._ac2_done(key, "SKIPPED", "ac2_phone_shared_in_ac2")
            self.summary.count("ac2_phone_shared_in_ac2", ref)
            return
        self._create_in_shopify(member, digits, email, key, ref)

    def _held_by_open_write(self, gid: str, member: Ac2Member, key: str, ref: str) -> bool:
        """Every AutoCount -> Shopify link to an existing customer: never
        while a Shopify -> AC2 write for that customer may still land (INTENT
        or UNCERTAIN). The row is SKIPPED with an alert, not only a count
        (PR 550 fix round 1, G2 M1; the email path was a count since Fix round
        1 G2 LATER 2): if the write lands, AutoCount holds two members for one
        person, one of them linked to nobody."""

        if self.ledger.open_write_for_customer(gid) is None:
            return False
        self._ac2_done(key, "SKIPPED", "ac2_customer_held_by_open_write")
        self.summary.alert("ac2_customer_held_by_open_write", ref, member_no=member.member_no)
        return True

    def _s6_email_shared(self, member: Ac2Member, email: str, key: str, ref: str) -> bool:
        """BF2a: another AutoCount member holds this email (an email-only
        ``sync-lookup``): the row is SKIPPED (``ac2_email_shared_in_ac2``)."""

        mine = email.casefold()
        if any(email_key(m.email_address) == mine and member_no_key(m.member_no) != key for m in self.ac2.lookup(None, [], email=email)):
            self._ac2_done(key, "SKIPPED", "ac2_email_shared_in_ac2")
            self.summary.count("ac2_email_shared_in_ac2", ref)
            return True
        return False

    def _ac2_member_by_time(self, row: sqlite3.Row, member: Ac2Member, customer: ShopifyCustomer, key: str, ref: str,
                            code: str = "memberno_and_created_time_match") -> None:
        """Round 8 (G2 H1): an AC2 member whose MemberNo is exactly the phone
        of a Shopify customer is never created in Shopify and never judged by
        name (staff typing is unreliable). The Shopify -> AC2 rule decides:
        linked when CreatedTime and the customer's sign-up time are at most
        the window apart; otherwise held with an alert. A sign-up whose
        start_date metafield is not readable yet is held (alert) for the same
        bounded wait as Shopify -> AC2, after which Customer.createdAt stands
        in, as it does there. ``code``: the link's code inside the window
        (#268 row 70: also for a member that holds the phone and the name)."""

        if (link := self.ledger.link_for_gid(customer.gid)) is not None:
            code = "possible_duplicate_member" if link["origin"] == "created_in_ac2" else "shopify_customer_linked_to_other_member"
            self._ac2_done(key, "SKIPPED", code)
            self.summary.alert(code, ref, member_no=member.member_no)
            return
        if self._held_by_open_write(customer.gid, member, key, ref):
            return
        # The phone search returns no sign-up fields: read the customer.
        full = self.shopify.customer(customer.gid, self.config.birthday_month_metafield) or customer
        signed_up = full.registration_at
        if signed_up is None and REGISTRATION_TAG in full.tags and self._wait_continues("ac2", key, row["checks"]):
            self._ac2_done(key, "PENDING", "held_for_sign_up", count_check=True)
            self.summary.alert("ac2_member_held_for_sign_up", ref, member_no=member.member_no)
            return
        signed_up = signed_up or full.created_at
        digits = phone_member_no(full.phone)[0]
        gap = self._outside_window(member, signed_up)
        if (self.config.older_member_link_enabled and digits is not None and gap is not None
                and not self._made_by_xt(customer.gid, member.member_no)
                and self._older_member_links(full, digits, member, self.ac2.lookup(digits, []), ref)):
            # #268 row 53: keyed days after the sign-up, and the same person.
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, customer.gid, member.member_no, "matched", OLDER_MEMBER_LINK_CODE)
            self._ac2_done(key, "DONE", OLDER_MEMBER_LINK_CODE)
            self.summary.count(OLDER_MEMBER_LINK_CODE, ref, "link")
            return
        if gap is not None:
            if gap == "created_time_missing" or not self._made_by_xt(customer.gid, member.member_no):
                self._ac2_done(key, "SKIPPED", gap)
                self.summary.alert(gap, ref, member_no=member.member_no)
                self._record_missed_match(full, member, member.member_no, gap, signed_up, ref)
                return
            code = XT_CREATED_LINK_CODE  # XT till status slice S4, as in _register
        with self.ledger.tx() as conn:
            self.ledger.add_link(conn, customer.gid, member.member_no, "matched", code)
        self._ac2_done(key, "DONE", code)
        self.summary.count(code, ref, "link")

    def _record_missed_match(self, customer: ShopifyCustomer, member: Ac2Member | None, member_no: str, code: str,
                             signed_up: datetime | None, ref: str) -> bool:
        """#268 row 23: keep the case for the owner (sign-up and member days,
        the name rule's yes or no, ``case_names_match``). A case that cannot be kept is an
        alert of its own (default-deny: the wrapper emails it), never a
        stopped run: the skip itself is already recorded. True when kept."""

        try:
            self.ledger.record_missed_match(
                customer.gid, member_no, code, signed_up=signed_up, member_created=member.created_at if member else None,
                names_match=member is not None and case_names_match(self.config, customer, member, code))
            return True
        except (dl.DirectLocalError, OSError):
            self.summary.alert("missed_match_unrecorded", ref)
            return False

    def _pending_sign_ups_with_phone(self, digits: str) -> tuple[list[ShopifyCustomer], bool]:
        """Round 8 (G2 H1): pending Shopify sign-ups (not linked yet) with this
        phone, read once per run (bounded by max_pending_rechecks_per_run).
        ``sure`` is False when more sign-ups are pending than were read."""

        if self._pending_sign_ups is None:
            limit = self.config.max_pending_rechecks_per_run
            rows = self.ledger.conn.execute("SELECT customer_gid FROM shopify_pending WHERE state = 'PENDING' ORDER BY updated_at LIMIT ?", (limit + 1,)).fetchall()
            found: dict[str, list[ShopifyCustomer]] = {}
            for row in rows[:limit]:
                item = self.shopify.customer(row["customer_gid"], self.config.birthday_month_metafield)
                number = phone_member_no(item.phone)[0] if item is not None else None
                if number is not None:
                    found.setdefault(number, []).append(item)
            self._pending_sign_ups = (found, len(rows) <= limit)
        found, sure = self._pending_sign_ups
        return list(found.get(digits, [])), sure

    def _create_in_shopify(self, member: Ac2Member, digits: str | None, email: str | None, key: str, ref: str, *, backfill: bool = False) -> str:
        """The sync's only Shopify write (S6 and ``backfill-members``; design
        2.4). ``email`` is required (a usable email; Shopify keeps it unique,
        which makes a retry after a wrong settle a refusal, never a second
        customer); ``digits`` None: an email-only member, created without a
        phone. The ac2_pending row is updated on the S6 path only. Returns
        ``created``, ``rejected``, ``uncertain``, ``refused`` (switch off or
        write budget spent; nothing sent) or ``invalid`` (nothing sent)."""

        name = (member.name or "").strip()
        if not name:
            if not backfill:
                self._ac2_done(key, "SKIPPED", "ac2_member_without_name")
            self.summary.count("ac2_member_without_name", ref)
            return "invalid"
        if usable_email(email) is None:
            if not backfill:
                self._ac2_done(key, "SKIPPED", "shopify_customer_input_invalid")
            self.summary.count("shopify_customer_input_invalid", ref)
            return "invalid"
        try:
            self._spend_write(self.config.shopify_create_enabled, "shopify_create_disabled",
                              self.config.backfill_members_call_cap if backfill else None)
        except WriteRefused as refused:
            self.summary.count(refused.code, ref, "would_create")  # stays PENDING
            if refused.code == "shopify_create_disabled" and not backfill:
                # Go-live L10: read after every decidable row (see above).
                self._ac2_done(key, "PENDING", "would_create")
            return "refused"
        tags = list(self.config.shopify_create_tags) + ([BF2_BACKFILL_TAG] if backfill else [])
        customer_input = build_customer_input(
            name=name, email=email, phone_digits=digits, member_no=member.member_no, dob=member.dob, tags=tags,
            member_no_field=self.config.ac2_member_no_metafield, birthday_field=self.config.birthday_month_metafield,
        )
        # INTENT before the send, with the identity a settle read must find.
        write_id = self._intent("ac2_to_shopify", member.member_no, None, self.ledger.customer_identity_digest(name, email, digits))
        try:
            gid = self.shopify.create_customer(customer_input)
        except ShopifyCreateRejected as rejected:
            with self.ledger.tx() as conn:
                # Only a classified code from the field path; never the message.
                self._close_write(conn, write_id, "REJECTED", rejected.field_class)
            if not backfill:
                self._ac2_done(key, "SKIPPED", "shopify_create_rejected")
            self.summary.count("shopify_create_rejected", ref)
            return "rejected"
        except dl.DirectLocalError:
            with self.ledger.tx() as conn:
                self._close_write(conn, write_id, "UNCERTAIN", "shopify_create_outcome_unknown")
            if not backfill:
                self._ac2_done(key, "SKIPPED", "shopify_create_uncertain")
            self.summary.count("shopify_create_uncertain", ref)
            return "uncertain"
        with self.ledger.tx() as conn:
            self._close_write(conn, write_id, "DONE", "created", gid)
            self.ledger.add_link(conn, gid, member.member_no, "created_in_shopify", "bf2_created" if backfill else "created_from_ac2")
        if not backfill:
            self._ac2_done(key, "DONE", "shopify_customer_created")
        self.summary.count("shopify_customer_created", ref, "create")
        return "created"


_SG_MEMBER_NO_RE = re.compile(r"65[3689][0-9]{7}|[3689][0-9]{7}")


def _ac2_phone(member: Ac2Member) -> str | None:
    """The member's phone: MobilePhone (``phone_member_no``, unchanged), else
    a MemberNo that is a Singapore number (Owner Q3, 2026-10-21): ``65`` + 8
    digits starting 3/6/8/9 as is, or those 8 digits alone with ``65``. Any
    other MemberNo (a generator number, a foreign number, a phone + suffix
    digit, a leading 0, 9 digits) gives no phone."""

    digits, _ = phone_member_no(member.mobile_phone)
    if digits is None:
        number = member.member_no.strip()
        if _SG_MEMBER_NO_RE.fullmatch(number):
            digits = number if len(number) == 10 else "65" + number
    return digits


# Row 63: what else staff put inside a "+" number: long dashes, square
# brackets, more pluses, and a slash between groups of 2 or more digits (one
# digit after a slash is a second person or number, never part of this one).
_PLUS_NUMBER_EXTRA_RE = re.compile(r"[\u2013\u2014\[\]+]|/(?=[0-9]{2})")


# A foreign number in full: "+" and 9-15 digits, or 10-15 digits alone. 9
# digits alone are not read: till generator numbers and Singapore numbers
# with one digit too many look the same. Digits only, so a number with
# "-1", letters or spaces after it is never one longer number.
_FOREIGN_MEMBER_NO_RE = re.compile(r"\+[0-9]{9,15}|[0-9]{10,15}")


def _foreign_member_no(member: Ac2Member) -> str | None:
    """A MemberNo that is a number in full with its country code, under the
    one number rule (``phone_member_no``), whatever MobilePhone says."""

    number = member.member_no.strip()
    return phone_member_no(number)[0] if _FOREIGN_MEMBER_NO_RE.fullmatch(number) else None


def _plus_member_no(member: Ac2Member) -> str | None:
    """#268 row 43: the number a ``+`` MemberNo holds, whatever MobilePhone
    says. Only for "is this member's number that phone?", so it also reads
    the shapes the import never sends (spaces, brackets, also around the
    ``+``, 8 digits; #268 row 63: the ones above and a ``(0)`` after the
    country code). The bridge's lookup tidies a MemberNo the same way."""

    number = _PHONE_SEPARATORS_RE.sub("", member.member_no.replace("(0)", "", 1).replace("[", "(").replace("]", ")"))
    return phone_member_no("+" + _PLUS_NUMBER_EXTRA_RE.sub("", number))[0] if number.startswith("+") else None


# A Singapore number at the start of a MemberNo, however staff typed it: an
# optional 65 (with + or 00, in brackets or not), then 4 and 4 digits.
# Without the 65 the 8 digits must stand alone: "6012 0000001" is not one.
_TYPED_GAP = r"[\s().\-]*"
_TYPED_SG_RE = re.compile(rf"{_TYPED_GAP}(?:(?:\+|00)?{_TYPED_GAP}65{_TYPED_GAP}([3689][0-9]{{3}}){_TYPED_GAP}([0-9]{{4}})"
                          rf"|([3689][0-9]{{3}}){_TYPED_GAP}([0-9]{{4}})(?![0-9]))", re.ASCII)


def _plain_dashes(text: str) -> str:
    """Full-width characters as plain ones, and any dash as "-"."""

    return "".join("-" if unicodedata.category(ch) == "Pd" or ch == "\u2212" else ch for ch in unicodedata.normalize("NFKC", text))


def _typed_sg_member_no(member: Ac2Member) -> str | None:
    """#268 rows 43 and 58: the Singapore number (``65`` + 8 digits) a
    MemberNo holds, however it was typed: brackets, any dash or gap, ``65``
    or ``0065`` in front, words or digits after it. Only for "does another
    member hold this phone?"; never a phone that is sent. A MemberNo that
    reads as a foreign number in full is never one."""

    known = _plus_member_no(member) or _foreign_member_no(member)
    if known is None:
        text = _plain_dashes(member.member_no).strip()
        # Row 61: a number with a word after it is read as the number alone.
        number = re.split(r"[^\W\d_]", text, maxsplit=1)[0]
        tidy = _PHONE_SEPARATORS_RE.sub("", number if any(ch.isdigit() for ch in number) else text)
        known = phone_member_no("+" + tidy[2:] if tidy.startswith("00") else tidy)[0]
        if known is None or (len(known) == 9 and not tidy.startswith(("+", "00"))):
            # Not one number (or 9 digits alone: a Singapore number and one
            # more digit looks the same): the number it starts with.
            found = _TYPED_SG_RE.match(text)
            return "65" + "".join(part for part in found.groups() if part) if found else None
    return known if sg_local(known) else None


def _import_phone(member: Ac2Member) -> str | None:
    """#268 row 41: the member's phone in ``backfill-members`` only: the live
    run's (``_ac2_phone``), else a MemberNo that is a number in full."""

    return _ac2_phone(member) or _foreign_member_no(member)


# #268 row 82: the two readers for the one matching rule (xb_member_match.py,
# pure).
_EMAIL_BOX_SPLIT_RE = re.compile(r"[\s;,/|<>()]+")
_MORE_THAN_AN_EMAIL_RE = re.compile(r"[;,<>()]|@.*[/|]")
MIN_PHONE_DIGITS = 7
_NUMBER_CUT_RE = re.compile(r"[\W_]")  # any sign, also one nobody sees; never a letter
# Row 103: a number with the letter O or l (or a capital I) typed for a 0 or a 1. It starts with a digit.
_LETTERS_FOR_DIGITS_RE = re.compile(r"[0-9][0-9OolI]{%d,}" % (MIN_PHONE_DIGITS - 1))
_LETTERS_AS_DIGITS = str.maketrans("OolI", "0011")


def _typed_email(text: Any) -> str | None:
    """#268 row 109: the one email typed here, as ``email_key``, without the
    signs somebody left around it (``name@example.com;``). An address ends in
    a letter or a digit; it may start with ``_``, ``+`` or ``-``. None when
    more than an address is typed."""

    if not isinstance(text, str):
        return None
    signs = {ch for ch in text if not ch.isalnum()}
    found = email_key(text.rstrip("".join(signs)).lstrip("".join(signs - set("_+-"))))
    return None if found is None or _MORE_THAN_AN_EMAIL_RE.search(found) else found


def _typed_emails(text: Any) -> set[str]:
    """Every email in the box: the one, or each of several."""

    one = _typed_email(text)
    if one is not None or not isinstance(text, str):
        return {one} - {None}
    return {_typed_email(part) for part in _EMAIL_BOX_SPLIT_RE.split(text)} - {None}


def _email_typed(text: Any) -> bool:
    """#268 row 124: there is an "@" (also a full-width one) in the box, so
    somebody typed an email, whether it can be read or not."""

    return isinstance(text, str) and "@" in unicodedata.normalize("NFKC", text)


def _digit_groups(text: str) -> list[str]:
    """The groups of digits in a typed number, without separators and leading
    zeros (0065), and those that appear once the signs inside the number (a
    comma, a slash, a zero-width space) are taken out or a letter typed for a
    digit is read as that digit (#268 rows 101, 103). The digits of any script
    count. What is found here is a doubt, never "the same number"."""

    western = "".join(str(unicodedata.decimal(ch)) if ch.isdecimal() else ch for ch in _plain_dashes(text))
    plain = _PHONE_SEPARATORS_RE.sub("", western)
    parts = [plain, _NUMBER_CUT_RE.sub("", plain)]
    parts += [found.translate(_LETTERS_AS_DIGITS) for part in parts for found in _LETTERS_FOR_DIGITS_RE.findall(part)]
    return [group.lstrip("0") for part in dict.fromkeys(parts) for group in re.split(r"[^0-9]+", part)]


def _numbers_with_a_gap(phone_digits: str) -> list[str]:
    """Row 103: the 8 digits of a Singapore number as staff type them in two
    halves (four digits, a space, four digits). AutoCount's search by phone finds such a member
    number only with the 65 in front, so ``MatchDesk`` asks for these too."""

    digits = sg_local(phone_digits)
    return [] if digits is None else [digits[:4] + gap + digits[4:] for gap in (" ", "-", ".", ",", "/", "  ")]


def _singapore_shaped(digits: str) -> bool:
    """A Singapore number, or ``65`` with a wrong number of digits (#268 row
    101: a number with a digit missing, not one of the short codes)."""

    return sg_local(phone_member_no(digits)[0]) is not None or (digits.startswith("65") and len(digits) >= MIN_PHONE_DIGITS)


def _holds_typed_phone(member_no: str, groups: Iterable[str]) -> bool:
    """A MemberNo that holds a phone nobody can read for sure: a number with
    something typed around or inside it, or with a wrong length. Never up to 9
    digits alone, unless they are Singapore shaped. In a code that starts with
    a letter only a Singapore shaped number or 10 digits and more count.
    ``groups``: ``_digit_groups`` of it."""

    text = _plain_dashes(member_no).strip()
    if text.isdigit() and len(text) <= 9:
        return any(map(_singapore_shaped, groups))
    enough = 10 if text[:1].isalpha() else 8
    return any(len(group) >= enough or _singapore_shaped(group) for group in groups)


def _match_side(key: str, name: Any, email: Any, mobile: Any, birthday: Any, *, member_no: str | None = None,
                refused_domains: Iterable[str] = (), **known: Any) -> member_match.Side:
    own_email = _typed_email(email)
    in_box = _typed_emails(email) - {own_email}
    email_unread = own_email is None and _email_typed(email)
    if email_placeholder(own_email, refused_domains):
        own_email = None
    in_number = _typed_email(member_no)
    if own_email is None and in_number and not email_placeholder(in_number, refused_domains):
        # Staff typed the email as the member number: a doubt, never the one usable email.
        in_box, email_unread = in_box | {in_number}, True
    phones, typed = {phone_member_no(mobile)[0]}, [mobile if isinstance(mobile, str) else ""]
    if member_no is not None:
        # A member number is a phone when it is one in full: with a "+", 10 to 15
        # digits, or a Singapore number. 9 digits alone are a till's own number.
        in_full = phone_member_no(member_no)[0]
        phones |= {_plus_member_no(Ac2Member(member_no)), _foreign_member_no(Ac2Member(member_no)), in_full if sg_local(in_full) else None}
        typed.append(member_no)
    phones -= {None}
    groups = [_digit_groups(text) for text in typed]  # what else was typed that may be a number
    digits = {group for part in groups for group in part if len(group) >= MIN_PHONE_DIGITS}
    unread = phone_member_no(mobile)[0] is None and any(len(group) >= MIN_PHONE_DIGITS for group in groups[0])
    till_word = name_placeholder(name)
    return member_match.Side(
        key=key, email=own_email, emails_in_box=frozenset(in_box), email_unread=email_unread, phones=frozenset(phones),
        digits=frozenset(digits.union(*(member_no_forms(phone) for phone in phones))),
        phone_unread=unread or (member_no is not None and _holds_typed_phone(member_no, groups[1])),
        words=() if till_word else _name_tokens(name), till_word=till_word, birthday_month=known_birthday_month(birthday), **known)


def match_customer(customer: ShopifyCustomer, *, refused_domains: Iterable[str] = (), link: str = member_match.NOT_LINKED, ours: bool = False) -> member_match.Side:
    """An online customer for the matching rule. ``link`` and ``ours``: what
    the ledger knows (``member_match.Side``)."""

    return _match_side(customer.gid, shopify_full_name(customer.first_name, customer.last_name), customer.email, customer.phone, customer.birthday_value,
                       refused_domains=refused_domains, link=link, ours=ours)


def match_member(member: Ac2Member, *, refused_domains: Iterable[str] = (), link: str = member_match.NOT_LINKED, ours: bool = False) -> member_match.Side:
    """An AutoCount member for the matching rule: its phone is the member
    number (when that is one) and the mobile box, both."""

    return _match_side(member_no_key(member.member_no), member.name, member.email_address, member.mobile_phone, member.dob, member_no=member.member_no,
                       refused_domains=refused_domains, link=link, ours=ours, active=(member.is_active or "").strip() == "T",
                       linkable_type=(member.member_type or "").strip() in OLDER_MEMBER_TYPES)


# #268 row 83: the link the matching rule makes by itself, and why a sign-up
# waits while the owner has a question about it.
MATCH_RULE_LINK_CODE = "match_rule_same_person"
MATCH_WAITING_CODE = "match_question_waiting"
MATCH_NOT_READY_CODE = "match_rule_not_ready"
MATCH_UNREADABLE_CODE = "match_member_number_on_two_records"
MATCH_LOOK_AGAIN = timedelta(hours=1)  # a waiting sign-up is read again in full only this often


class MemberNumberTwice(dl.DirectLocalError):
    """Two different AutoCount records whose numbers differ only in spaces or
    capitals: the rule cannot tell them apart. ``member_no``: one of them."""

    def __init__(self, member_no: str):
        super().__init__(MATCH_UNREADABLE_CODE)
        self.member_no = member_no


@dataclass(frozen=True)
class MatchLook:
    """What the rule says about one customer or one member: every record that
    was read for it, and the answers about the one looked for.
    ``fits_twice``: the customers that fit a number that is on two records.
    ``same_number`` (#268 row 110): the members a customer's whole mobile is
    typed on in any way, also one no search finds. ``linked``: the members
    that have a link."""

    customers: Mapping[str, ShopifyCustomer]
    members: Mapping[str, Ac2Member]
    answers: tuple[member_match.Answer, ...]
    fits_twice: frozenset[str] = frozenset()
    same_number: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    linked: frozenset[str] = frozenset()

    @property
    def link(self) -> member_match.Answer | None:
        return next((answer for answer in self.answers if answer.result == member_match.LINK), None)

    @property
    def questions(self) -> tuple[member_match.Answer, ...]:
        return tuple(answer for answer in self.answers if answer.question is not None)

    def __repr__(self) -> str:  # never render customer or member data
        return "MatchLook()"


class MatchDesk:
    """#268 row 83: everything the matching rule needs, read in one place for
    the sign-ups, the new members and ``link-pair``: the records that may fit
    on both sides, and what the ledgers know about them. Reads only."""

    def __init__(self, ledger: "SyncLedger", config: SyncConfig, *, shopify: Any, ac2: Any):
        self.ledger, self.config, self.shopify, self.ac2 = ledger, config, shopify, ac2
        self.domains = tuple(config.import_refused_email_domains or ())
        self.claims = ClaimLinks({}, {})
        self.answered: Mapping[tuple[str, str], tuple[str, str]] = {}

    def not_ready(self) -> str | None:
        """Why nothing may be decided by the rule now, or None. Reads again
        what the ledgers know: no link that every tool could not undo, and
        none without the owner's answers and the member core's claims."""

        if self.ledger.undo_readers_ready() is None:
            return "undo_not_ready"
        if not self.ledger.undo_file_takes(MATCH_RULE_LINK_CODE):
            return "undo_file_old"
        try:
            claims = load_claim_links(self.config)
            self.know(claims)
        except (dl.DirectLocalError, OSError, sqlite3.Error):
            claims = None
        return None if claims is not None else MEMBER_CORE_UNREADABLE

    def know(self, claims: ClaimLinks | None) -> None:
        """``answered``: every pair a person took apart, here or in the
        member core, with the last time in either."""

        self.claims = claims or ClaimLinks({}, {})
        self.answered = dict(self.ledger.answered_pairs())
        for pair, at in self.claims.voided.items():
            if at > self.answered.get(pair, ("", ""))[1]:
                self.answered[pair] = ("unlinked_by_staff", at)

    def links_in_use(self) -> list[MemberLink]:
        """The links of both ledgers that count, as every member tool sees them."""

        ours = SyncLinks(tuple(MemberLink(row["customer_gid"], row["member_no"], row["origin"], row["code"], row["created_at"])
                               for row in self.ledger.reader_links_with_source()), dict.fromkeys(self.answered, ""))
        return self.claims.links_in_use(ours)

    # -- the records that may fit ---------------------------------------------
    def members_for(self, customer: ShopifyCustomer) -> list[Ac2Member]:
        side = self._customer_side(customer)
        found = [m for digits in sorted(side.phones) for m in self.ac2.lookup(digits, _numbers_with_a_gap(digits))]
        return found + (self.ac2.lookup(None, [], email=usable_email(customer.email)) if side.email else [])

    def found_online(self, member: Ac2Member) -> list[ShopifyCustomer]:
        side = self._member_side(member)
        found = [c for digits in sorted(side.phones) for c in self.shopify.find_by_phone(e164(digits))]
        found += [self.shopify.find_by_email(email) for email in sorted({side.email} - {None} or side.emails_in_box)]
        return [c for c in found if c is not None]

    def customers_for(self, member: Ac2Member) -> list[ShopifyCustomer]:
        # The two searches return no birthday and no sign-up time.
        full = {c.gid: self.shopify.customer(c.gid, self.config.birthday_month_metafield) or c for c in self.found_online(member)}
        return list(full.values())

    # -- the decision ----------------------------------------------------------
    def look_customer(self, customer: ShopifyCustomer) -> MatchLook:
        members = self.members_for(customer)
        customers = [c for m in {m.member_no: m for m in members}.values() for c in self.customers_for(m)]
        return self._look({**{c.gid: c for c in customers}, customer.gid: customer}, members, gid=customer.gid)

    def look_member(self, member: Ac2Member, *, also: Iterable[ShopifyCustomer] = ()) -> MatchLook:
        """``also``: customers a search may not show yet."""

        customers = {c.gid: c for c in (*also, *self.customers_for(member))}
        members = [m for c in customers.values() for m in self.members_for(c)]
        return self._look(customers, [*members, member], key=member_no_key(member.member_no))

    def _look(self, customers: Mapping[str, ShopifyCustomer], members: Iterable[Ac2Member], *, gid: str | None = None, key: str | None = None) -> MatchLook:
        by_number = {m.member_no: m for m in members}
        by_key = {member_no_key(number): m for number, m in by_number.items()}
        for number in by_number:
            if by_key[member_no_key(number)].member_no != number:
                raise MemberNumberTwice(number)
        claimed = {(c, k) for c, k in self.claims.by_gid.items() if c in customers and k in by_key}
        answers = member_match.every_answer(
            [self._customer_side(c, claimed) for c in customers.values()], [self._member_side(m, claimed) for m in by_key.values()],
            answered=self.answered)
        own = [a for a in answers if gid in (None, a.customer) and key in (None, a.member)]
        return MatchLook(customers, by_key, member_match.unsettled(own, [(a.customer, a.member) for a in own if a.result == member_match.LINK]))

    def look_everybody(self, customers: Mapping[str, ShopifyCustomer], members: Iterable[Ac2Member]) -> tuple[MatchLook, tuple[Ac2Member, ...]]:
        """#268 row 84: the rule on both whole lists (every answer; the caller
        settles them with the links it makes), and the members whose number is
        on two records. Those two cannot be told apart, so neither
        links and each still counts as a second candidate; who fits one of
        them is in ``fits_twice``. With the whole lists at hand a link to a
        record that is inactive or no longer there shows too."""

        by_key: dict[str, Ac2Member] = {}
        twice: dict[str, list[Ac2Member]] = {}
        for member in members:
            key = member_no_key(member.member_no)
            if by_key.setdefault(key, member).member_no != member.member_no:
                twice.setdefault(key, [by_key[key]]).append(member)
        for key in twice:
            del by_key[key]
        active = {key for key, member in by_key.items() if (member.is_active or "").strip() == "T"} | set(twice)
        sides = [self._member_side(m, customers=customers.keys()) for m in by_key.values()]
        sides += [replace(self._member_side(m), key=f"{key}\n{m.member_no}", link=member_match.LINKED) for key, found in twice.items() for m in found]
        online = [self._customer_side(c, members=active) for c in customers.values()]
        answers = member_match.every_answer(online, sides, answered=self.answered)
        holders: dict[str, list[str]] = {}
        for side in sides:
            for digits in side.digits:
                holders.setdefault(digits, []).append(side.key)
        same = {side.key: tuple(dict.fromkeys(key for phone in side.phones for digits in sorted(member_no_forms(phone)) for key in holders.get(digits, ())))
                for side in online}
        twice_too = {a.customer for a in answers if a.member not in by_key} | {gid for gid, keys in same.items() if not by_key.keys() >= set(keys)}
        look = MatchLook(customers, by_key, tuple(a for a in answers if a.member in by_key), frozenset(twice_too), same,
                         frozenset(side.key for side in sides if side.link))
        return look, tuple(m for found in twice.values() for m in found)

    def compare(self, customer: ShopifyCustomer, member: Ac2Member) -> member_match.Answer | None:
        """The rule on this one pair's own data: nothing else read, no answer
        and no link counted. None: separate."""

        plain = [match_customer(customer, refused_domains=self.domains)], [match_member(member, refused_domains=self.domains)]
        return next(iter(member_match.decide(*plain)), None)

    def compare_links(self, look: MatchLook) -> tuple[int, int, list[DifferingPair]]:
        """#268 rows 185 and 91: every pair that is linked and has both
        records in this look: how many, how many differ by a misspelt email
        domain only, and the ones a person should look at."""

        online = {gid: match_customer(customer, refused_domains=self.domains) for gid, customer in look.customers.items()}
        shop = {key: match_member(member, refused_domains=self.domains) for key, member in look.members.items()}
        links: dict[Pair, list[MemberLink]] = {}
        for link in self.links_in_use():
            if link.customer_gid in online and link.pair[1] in shop:
                links.setdefault(link.pair, []).append(link)
        # As if nobody was linked: who else fits one of the two.
        two_fit = {(a.customer, a.member) for a in member_match.every_answer(online.values(), shop.values(), answered=self.answered)
                   if a.code == member_match.SECOND_CANDIDATE}
        misspelt, found = 0, []
        for (gid, key), rows in sorted(links.items()):
            sides = online[gid], shop[key]
            earlier = all(row.origin in EARLIER_LINK_ORIGINS and row.code not in LINKED_BY_TODAYS_RULE for row in rows)
            differs = member_match.linked_pair_differs(*sides, earlier=earlier)
            if not differs and earlier and (gid, key) in two_fit:
                differs = (member_match.SECOND_PERSON,)
            if differs:
                found.append(DifferingPair(gid, look.members[key].member_no, differs, self.ledger.pair_details(*sides)))
            elif member_match.misspelt_domain(*sides):
                misspelt += 1
        return len(links), misspelt, found

    def _customer_side(self, customer: ShopifyCustomer, claimed: Collection[tuple[str, str]] = (), *,
                       members: Collection[str] | None = None) -> member_match.Side:
        """``members``: the keys of every active member, when they are known."""

        gid = customer.gid
        partner, row = self.claims.by_gid.get(gid), self.ledger.reader_link_for(gid=gid)
        link = self._link_state(row, "created_in_ac2", partner is not None and (gid, partner) not in claimed,
                                gone=row is not None and members is not None and row["member_no_key"] not in members)
        return replace(match_customer(customer, refused_domains=self.domains, link=link, ours=self.ledger.made_by_us(gid=gid)),
                       was_undone=self.ledger.was_undone(gid=gid))

    def _member_side(self, member: Ac2Member, claimed: Collection[tuple[str, str]] = (), *,
                     customers: Collection[str] | None = None) -> member_match.Side:
        """``customers``: every online customer, when they are known."""

        key = member_no_key(member.member_no)
        partner, row = self.claims.by_key.get(key), self.ledger.reader_link_for(key=key)
        link = self._link_state(row, "created_in_shopify", partner is not None and (partner, key) not in claimed,
                                gone=row is not None and customers is not None and row["customer_gid"] not in customers)
        return replace(match_member(member, refused_domains=self.domains, link=link, ours=self.ledger.made_by_us(key=key)),
                       was_undone=self.ledger.was_undone(key=key))

    @staticmethod
    def _link_state(row: sqlite3.Row | None, partner_made: str, claimed_elsewhere: bool, *, gone: bool) -> str:
        """``partner_made``: the origin of a link whose other side we made."""

        if row is None:
            return member_match.LINKED if claimed_elsewhere else member_match.NOT_LINKED
        if row["origin"] == partner_made:
            return member_match.LINKED_TO_OURS
        return member_match.LINKED_TO_GONE if gone else member_match.LINKED


# #268 row 84: the daily look at everybody without a link.
LOOK_FROM_HOUR = 5  # Singapore time: the first run from here on, so before the 06:00 creates
LOOK_MAX_LINKS = 20  # more sure pairs than this on one day: none is linked, and an alert
LOOK_MAX_GONE = 20  # more linked members gone than this: maybe a short member list, so none is named, and an alert
LOOK_SECONDS = 300  # both lists read and the missing numbers asked, or the look is not complete; a run has 520 seconds in all
LOOK_REST = timedelta(hours=1)  # after a look that never came back (the run was stopped), so other runs get their turn
LOOK_FIRST_MARK, LOOK_DONE_MARK = "match_everybody_first_at", "match_everybody_done_at"
LOOK_STARTED_MARK, LOOK_ALERTS_MARK = "match_everybody_started_at", "match_everybody_alerts"
# The waiting sign-ups this look found nobody for, by ref: null, or the member
# whose number is theirs. Any other sign-up gets no member before the next look.
LOOK_CLEARED_MARK = "match_everybody_cleared"
LOOK_WAITING_CODE = "match_everybody_waiting"
LOOK_LIST_SCHEMA = "xb.member_sync.match_everybody_list.v1"


class LookNotComplete(dl.DirectLocalError):
    """One of the two lists was not read to its end, or not in time, or is short."""


class EverybodyLook:
    """#268 row 84: once a day the matching rule on every member and every
    online customer, for the pairs no sign-up and no new member leads to: two
    old records, or a record corrected later. It links the sure pairs and
    keeps the questions, and names each linked member that is gone from
    AutoCount (row 151); it writes nothing in AutoCount or Shopify and never
    changes a link. Part of a list decides nothing: every link or none."""

    def __init__(self, engine: "SyncEngine"):
        self.engine, self.ledger, self.desk = engine, engine.ledger, engine.desk
        self.timer: Callable[[], float] = time.monotonic
        self.alerts: list[str] = []  # of the last look read
        self.gone: list[MemberLink] = []  # of the last look read: the links in use of a customer that is there to a member that is not

    # -- when --------------------------------------------------------------------
    def _this_morning(self) -> datetime:
        """The last time the look fell due."""

        due = self.ledger.now().astimezone(SGT).replace(hour=LOOK_FROM_HOUR, minute=0, second=0, microsecond=0)
        return due if due <= self.ledger.now() else due - timedelta(days=1)

    def _mark(self, name: str) -> datetime | None:
        value = self.ledger.watermark(name)
        return None if value is None else dl.parse_ts(value)

    def _set_mark(self, name: str, value: str) -> None:
        with self.ledger.tx() as conn:
            self.ledger.set_watermark(conn, name, value)

    def covers(self, gid: str, signed_up: datetime) -> bool:
        """A complete look has started since this sign-up and since the last
        05:00, it took this person as a sign-up that waits, and it found
        nobody for them that is not settled yet."""

        done = self._mark(LOOK_DONE_MARK)
        return done is not None and done >= max(signed_up, self._this_morning()) and self.ledger.ref("c", gid) in self._cleared()

    def _cleared(self) -> dict[str, str | None]:
        return json.loads(self.ledger.watermark(LOOK_CLEARED_MARK) or "{}")

    def number_holder(self, gid: str) -> str | None:
        """#268 rows 110 and 118: the member whose number is this sign-up's
        mobile, however it is typed: linked to somebody else, called NOT SAME,
        or another person's by the rule. A new member needs a free number."""

        return self._cleared().get(self.ledger.ref("c", gid))

    def run_when_due(self) -> None:
        """The run's look: at the first run from 05:00, and again at each
        next run until one is complete. Never the first look of all: that one
        is made by hand, because its questions are many and old."""

        now, done, started = self.ledger.now(), self._mark(LOOK_DONE_MARK), self._mark(LOOK_STARTED_MARK)
        summary = self.engine.summary
        if self._mark(LOOK_FIRST_MARK) is None:
            summary.alert("match_everybody_first_look_missing")
            return
        if done is not None and done >= self._this_morning():
            if done.astimezone(SGT).date() == now.astimezone(SGT).date():
                for code in filter(None, (self.ledger.watermark(LOOK_ALERTS_MARK) or "").split("|")):
                    summary.alert(code)  # the wrapper emails it once a day; said by each run, as a post can fail
            return
        if started is not None and now - started < LOOK_REST:
            summary.count("match_everybody_rests")
            return
        if not self.engine._rule_ready():
            return
        self._set_mark(LOOK_STARTED_MARK, dl.ts(now))
        try:
            look, _seconds = self.read()
            links = self.links(look)
            if len(links) > LOOK_MAX_LINKS:
                self._alert("match_everybody_too_many_links")
                links = []
            self.keep(look, links, self.questions(look, links), started=now)
            self.keep_comparison(self.compare(look), started=now)
        except (dl.DirectLocalError, OSError, sqlite3.Error) as exc:
            code = exc.code if isinstance(exc, dl.DirectLocalError) else "storage_failed"
            summary.count("match_everybody_stopped_by_" + re.sub(r"[^a-z0-9_]", "_", code)[:36])
            summary.alert("match_everybody_not_complete")
        with self.ledger.tx() as conn:  # it came back (else ``LOOK_REST``): the next run may try again at once
            conn.execute("DELETE FROM watermarks WHERE name = ?", (LOOK_STARTED_MARK,))

    def _alert(self, code: str, ref: str | None = None, member_no: str | None = None) -> None:
        """An alert about what this look found: ``keep`` leaves it for the later runs of the day."""

        self.engine.summary.alert(code, ref, member_no=member_no)
        if code not in self.alerts:
            self.alerts.append(code)

    # -- the look ----------------------------------------------------------------
    def _time_left(self) -> Callable[[], float]:
        """The seconds that a look which begins now has left, or an error when there are none."""

        begun = self.timer()

        def left() -> float:
            seconds = LOOK_SECONDS - (self.timer() - begun)
            if seconds <= 0:
                raise LookNotComplete("match_everybody_time_limit")
            return seconds

        return left

    def lists(self, left: Callable[[], float] | None = None) -> tuple[dict[str, ShopifyCustomer], list[Ac2Member]]:
        """Every online customer and every member, or an error: part of a list decides nothing."""

        left = left or self._time_left()

        class InTime:
            @staticmethod
            def member_scan(after: str) -> list[Ac2Member]:
                left()
                return self.engine.ac2.member_scan(after)

        members = scan_all_members(InTime)
        customers = {c.gid: c for c in self.engine.shopify.all_customers(self.engine.config.birthday_month_metafield, seconds=left())}
        left()
        if not members or not customers:
            raise LookNotComplete("match_everybody_list_empty")
        return customers, members

    def read(self) -> tuple[MatchLook, int]:
        """Both whole lists and what the rule says, with the seconds it took."""

        begun, left, self.alerts = self.timer(), self._time_left(), []
        customers, members = self.lists(left)
        look, twice = self.desk.look_everybody(customers, members)
        for member in twice:
            self._alert(MATCH_UNREADABLE_CODE, self.ledger.ref("m", member_no_key(member.member_no)), member_no=member.member_no)
        self.gone = self._gone(customers, {member_no_key(member.member_no) for member in members}, left)
        if len(self.gone) > LOOK_MAX_GONE:
            self._alert("match_everybody_too_many_members_gone")
        self.engine.summary.counts.update({"match_everybody_members_read": len(members), "match_everybody_customers_read": len(customers)})
        return look, round(self.timer() - begun)

    def _gone(self, customers: Collection[str], keys: Collection[str], left: Callable[[], float]) -> list[MemberLink]:
        """The links in use of these customers to a member that is not in the
        list. A pair is named once only, so AutoCount is first asked for every
        one of those numbers, one read for each ``PENDING_LOOKUP_BATCH`` (#268
        row 163: also when there are too many to name). A member that answers
        proves that the list was short, and part of a list decides nothing
        (row 161): that stops the look, as a read that fails does, or one
        that takes longer than the look has ``left``."""

        gone = list({link.pair: link for link in self.desk.links_in_use() if link.customer_gid in customers and link.pair[1] not in keys}.values())
        for start in range(0, len(gone), PENDING_LOOKUP_BATCH):
            left()
            asked = gone[start:start + PENDING_LOOKUP_BATCH]
            there = {member_no_key(member.member_no) for member in self.engine.ac2.lookup(None, [link.member_no for link in asked])}
            answered = sum(link.pair[1] in there for link in asked)
            if answered:
                self.engine.summary.counts["linked_member_not_in_list"] = answered
                raise LookNotComplete("match_everybody_list_short")
        return gone

    def links(self, look: MatchLook) -> list[tuple[str, Ac2Member]]:
        """The sure pairs that nothing in the ledgers holds back."""

        found = [(a.customer, look.members[a.member]) for a in look.answers if a.result == member_match.LINK]
        return [(gid, member) for gid, member in found if link_blocker(self.ledger, self.desk.claims, gid, member.member_no) is None]

    def _waiting(self, look: MatchLook) -> set[str]:
        """The sign-ups that have no member yet and are still looked at, with
        the ones no run has seen: this very run may read them next."""

        seen = {row["customer_gid"]: row["state"] for row in self.ledger.conn.execute("SELECT customer_gid, state FROM shopify_pending")}
        waiting = {gid for gid, state in seen.items() if state == "PENDING"}
        for gid, customer in look.customers.items():
            # As ``_register`` takes the time. The sign-up time alone will do: the tag may come a moment later.
            signed_up = customer.registration_at or (customer.created_at if REGISTRATION_TAG in customer.tags else None)
            if gid not in seen and signed_up is not None and signed_up >= self.engine.config.shopify_cutover_utc:
                waiting.add(gid)
        return waiting

    def questions(self, look: MatchLook, links: Collection[tuple[str, Ac2Member]]) -> list[member_match.Answer]:
        """What to ask beside these links, without the pairs that wait for an
        answer already. An inactive record, or one of a type that never links,
        is asked about only for a waiting sign-up, or it would get a second
        record; for others it is looked at again every day."""

        asked, waiting = self.ledger.asked_pairs(), self._waiting(look)
        return [a for a in member_match.unsettled(look.questions, [(gid, member_no_key(m.member_no)) for gid, m in links])
                if (a.customer, a.member) not in asked and (a.code != member_match.RECORD_NOT_ACTIVE or a.customer in waiting)]

    def keep(self, look: MatchLook, links: Collection[tuple[str, Ac2Member]], questions: Iterable[member_match.Answer], *, started: datetime) -> None:
        """The questions first: a question that cannot be kept stops the look
        before any link. Then every link and the mark that this look is
        complete, together or not at all. The first look of all is made by
        hand: its questions are the backlog, but for a person who waits."""

        first, waiting, summary = self._mark(LOOK_FIRST_MARK) is None, self._waiting(look), self.engine.summary
        for answer in questions:
            customer, member = look.customers[answer.customer], look.members[answer.member]
            made = member.created_day  # row 130: shown only
            self.ledger.record_missed_match(
                answer.customer, member.member_no, answer.question, signed_up=customer.registration_at or customer.created_at,
                member_created=datetime(made.year, made.month, made.day, tzinfo=SGT) if made is not None else None,
                names_match=answer.name in (member_match.CLOSE, member_match.PART),
                backlog=first and answer.customer not in waiting)
            if not first:
                self.ledger.leave_backlog(answer.customer, answer.member)  # an old question, open again for a new reason
            summary.count(answer.question, self.ledger.ref("c", answer.customer))
        if len(self.gone) <= LOOK_MAX_GONE:
            for link in self.ledger.keep_gone_members(self.gone):
                summary.count(GONE_MEMBER_CODE, self.ledger.ref("m", link.pair[1]))
        found = {a.customer for a in look.answers if a.result == member_match.LINK} | look.fits_twice
        linked = look.linked | {member_no_key(member.member_no) for _gid, member in links}
        cleared = {self.ledger.ref("c", gid): next((look.members[key].member_no for key in sorted(look.same_number[gid], key=lambda key: key not in linked)), None)
                   for gid in (waiting & look.customers.keys()) - found}
        with self.ledger.tx() as conn:
            for gid, member in links:
                self.ledger.add_link(conn, gid, member.member_no, "matched", MATCH_RULE_LINK_CODE)
                conn.execute("UPDATE shopify_pending SET state = 'DONE', code = ?, updated_at = ? WHERE customer_gid = ?",
                             (MATCH_RULE_LINK_CODE, dl.ts(self.ledger.now()), gid))
            self.ledger.set_watermark(conn, LOOK_DONE_MARK, dl.ts(started))
            self.ledger.set_watermark(conn, LOOK_CLEARED_MARK, json.dumps(cleared, sort_keys=True))
            self.ledger.set_watermark(conn, LOOK_ALERTS_MARK, "|".join(self.alerts))
            if first:
                self.ledger.set_watermark(conn, LOOK_FIRST_MARK, dl.ts(started))
        for _gid, member in links:
            summary.count(MATCH_RULE_LINK_CODE, self.ledger.ref("m", member_no_key(member.member_no)), "link")
        summary.count("match_everybody_done")

    # -- the pairs that are linked ---------------------------------------------------
    def compare(self, look: MatchLook) -> PairComparison | None:
        """#268 rows 185 and 91: the linked pairs, on the records this look
        has. None when that failed: the look and its links stand without it,
        and the list that was kept grows old, which the weekly job tells."""

        try:
            compared, misspelt, pairs = self.desk.compare_links(look)
        except Exception:  # noqa: BLE001 - whatever is wrong with a comparison must never stop the links of this look or its run
            self.engine.summary.count("linked_pairs_comparison_failed")
            return None
        self.engine.summary.counts.update({"linked_pairs_compared": compared, "linked_pairs_differ": len(pairs)})
        return PairComparison(compared=compared, misspelt_domains=misspelt, pairs=tuple(pairs))

    def keep_comparison(self, comparison: PairComparison | None, *, started: datetime) -> None:
        """After ``keep``, whose links stand also when this list cannot be kept."""

        if comparison is not None:
            try:
                self._set_mark(PAIRS_COMPARED_MARK, replace(comparison, compared_at=dl.ts(started)).text())
            except sqlite3.Error:
                self.engine.summary.count("linked_pairs_comparison_failed")

    # -- by hand -------------------------------------------------------------------
    def by_hand(self, *, apply: bool, max_links: int, report: "ImportReport") -> dict[str, Any]:
        """``match-everybody``: counts, the time it took and one private list
        on this PC. Dry run by default. ``apply`` writes only when there are
        at most ``max_links`` sure pairs, the number a person agreed to."""

        started = self.ledger.now()
        why = self.desk.not_ready()
        if why is not None:
            raise dl.DirectLocalError(f"{MATCH_NOT_READY_CODE}_{why}")
        if self.ledger.watermark(INITIAL_LINK_DONE_MARK) is None:
            raise dl.DirectLocalError("initial_link_not_complete")
        look, seconds = self.read()
        links = self.links(look)
        questions = self.questions(look, links)
        comparison = self.compare(look)
        to_look_at = comparison.split(self.ledger.looked_at())[0] if comparison is not None else []
        name = f"match-everybody-{started.astimezone(SGT).strftime('%Y%m%d-%H%M%S')}-{'apply' if apply else 'dry'}.json"
        report.write_report(report.report_path(None, name), {
            "schema": LOOK_LIST_SCHEMA, "mode": "apply" if apply else "dry_run", "started_at": dl.ts(started),
            "links": [self._line(look, a) for a in look.answers if (a.customer, a.member) in {(gid, member_no_key(m.member_no)) for gid, m in links}],
            "questions": [self._line(look, a) for a in questions],
            "linked_members_gone": [{"customer_id": link.customer_gid.rsplit("/", 1)[-1], "member_no": link.member_no,
                                     "customer_ref": self.ledger.ref("c", link.customer_gid), "member_ref": self.ledger.ref("m", link.pair[1])}
                                    for link in self.gone],
            "linked_pairs": [{**pair.view(self.ledger.meta()["ref_key"]), "customer_id": pair.customer_gid.rsplit("/", 1)[-1], "member_no": pair.member_no}
                             for pair in to_look_at]})
        too_many = len(links) > max_links
        codes = [a.question for a in questions]
        result = {"status": "ok", "mode": "apply" if apply else "dry_run", "result": "too_many_links" if too_many else "done" if apply else "would_do",
                  "members_read": self.engine.summary.counts["match_everybody_members_read"],
                  "customers_read": self.engine.summary.counts["match_everybody_customers_read"], "links": len(links), "max_links": max_links,
                  "questions": len(questions), "questions_by_code": {code: codes.count(code) for code in sorted(set(codes))},
                  "linked_members_gone": len(self.gone), "linked_pairs_to_look_at": len(to_look_at) if comparison is not None else None, "first_look": self._mark(LOOK_FIRST_MARK) is None, "seconds": seconds, "alerts": list(self.engine.summary.alerts), "list_file": name}
        if apply and not too_many:
            self.keep(look, links, questions, started=started)
            self.keep_comparison(comparison, started=started)
        return result

    def _line(self, look: MatchLook, answer: member_match.Answer) -> dict[str, Any]:
        """One pair on the private list: the two numbers to open the records
        with, the refs of ``link-pair``, and how the two compare."""

        member = look.members[answer.member]
        return {"customer_id": answer.customer.rsplit("/", 1)[-1], "member_no": member.member_no, "customer_ref": self.ledger.ref("c", answer.customer),
                "member_ref": self.ledger.ref("m", answer.member), "case_ref": self.ledger.ref("c", f"match:{answer.customer}:{answer.member}"),
                "code": answer.code, "email": answer.email, "mobile": answer.mobile, "name": answer.name,
                "member_created_day": None if member.created_day is None else member.created_day.isoformat()}


class ShopifyCreateRejected(dl.DirectLocalError):
    """customerCreate answered with userErrors (nothing was created).
    ``field_class`` is the classified field path of the first error
    (``shopify_user_errors_email``, ``_phone``, ``_metafield``, ``_other``);
    the message text is never kept."""

    def __init__(self, code: str = "shopify_create_rejected", field_class: str = "shopify_user_errors_other"):
        super().__init__(code)
        self.field_class = field_class


def classify_user_errors(errors: Any) -> str:
    """#155 BF2a (design 2.8.6): the first userError's ``field`` path read
    only for the words ``email``, ``phone`` or ``metafields``."""

    first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
    path = first.get("field")
    words = {str(part).casefold() for part in path} if isinstance(path, list) else set()
    for word, code in (("email", "shopify_user_errors_email"), ("phone", "shopify_user_errors_phone"), ("metafields", "shopify_user_errors_metafield")):
        if word in words:
            return code
    return "shopify_user_errors_other"


# --------------------------------------------------------------------------
# Real Shopify client
# --------------------------------------------------------------------------

_CUSTOMER_FIELDS = """id createdAt updatedAt tags firstName lastName
      defaultEmailAddress { emailAddress }
      defaultPhoneNumber { phoneNumber }
      registration: metafield(namespace: "membership", key: "start_date") { createdAt value }
      birthday: metafield(namespace: $birthdayNamespace, key: $birthdayKey) { value }"""
REGISTRATIONS_QUERY = """query XbMemberSyncRegistrations($first: Int!, $after: String, $search: String!, $birthdayNamespace: String!, $birthdayKey: String!) {
  customers(first: $first, after: $after, sortKey: UPDATED_AT, query: $search) {
    pageInfo { hasNextPage endCursor }
    nodes { """ + _CUSTOMER_FIELDS + """ }
  }
}"""
# #268 row 84: every customer, for the daily look at everybody. In ID order, so a
# customer changed during the read keeps its place and none is skipped. Cost
# (shopify.dev: an object 1, a connection sized by ``first``, a query at most
# 1,000): 5 for each customer, so 100 a page.
CUSTOMERS_QUERY = """query XbMemberSyncCustomers($first: Int!, $after: String, $birthdayNamespace: String!, $birthdayKey: String!) {
  customers(first: $first, after: $after, sortKey: ID) {
    pageInfo { hasNextPage endCursor }
    nodes { """ + _CUSTOMER_FIELDS + """ }
  }
}"""
CUSTOMERS_PAGE_SIZE = 100
CUSTOMER_QUERY = """query XbMemberSyncCustomer($id: ID!, $birthdayNamespace: String!, $birthdayKey: String!) {
  customer(id: $id) { """ + _CUSTOMER_FIELDS + """ }
}"""
PHONE_LOOKUP_QUERY = """query XbMemberSyncPhoneLookup($search: String!) {
  customers(first: 5, query: $search) { nodes { id firstName lastName defaultEmailAddress { emailAddress } defaultPhoneNumber { phoneNumber } } }
}"""
# #155 BF2a (design 2.1): a direct lookup by email (read_customers). The
# answer is kept only when its own email equals ours after trim + casefold.
EMAIL_LOOKUP_QUERY = """query XbMemberSyncEmailLookup($email: String!) {
  customerByIdentifier(identifier: {emailAddress: $email}) { id firstName lastName defaultEmailAddress { emailAddress } defaultPhoneNumber { phoneNumber } }
}"""
CUSTOMER_CREATE_MUTATION = """mutation XbMemberSyncCustomerCreate($input: CustomerInput!) {
  customerCreate(input: $input) { customer { id } userErrors { field message } }
}"""
# #155 FH1 (design B8, B9): the forms watch's one read (read_customers): the
# customers carrying the copy Flow's tag, the B9 "unused" fields and the six
# copy-record metafields, oldest update first, in cursor pages. FH1b (G2 L1):
# each customer comes with its own cursor, so a run can stop after any
# customer and the next run goes on from exactly there.
FORMS_QUERY = """query XbMemberSyncFormsWatch($first: Int!, $after: String, $search: String!) {
  customers(first: $first, after: $after, sortKey: UPDATED_AT, query: $search) {
    pageInfo { hasNextPage }
    edges { cursor node { id firstName lastName defaultEmailAddress { emailAddress } defaultPhoneNumber { phoneNumber } tags
      numberOfOrders amountSpent { amount } canDelete state
      metafields(namespace: "xb_form", first: 10) { nodes { key value } } } }
  }
}"""
# #268 PR-A C1 (design 2.2; shopify.dev Admin GraphQL: CustomerEmailAddress
# and CustomerPhoneNumber ``marketingState``): the import's read-back of a
# customer it just created (read_customers). Never a write.
CONSENT_QUERY = """query XbMemberSyncMarketingStates($id: ID!) {
  customer(id: $id) { id defaultEmailAddress { marketingState } defaultPhoneNumber { marketingState } }
}"""
FORMS_CURSOR_MAX = 1024
FORMS_SEARCH_RE = re.compile(r"^tag:'xb-form-signup' AND updated_at:>='[0-9]{4}-[0-9]{2}-[0-9]{2}'$")
SYNC_READ_QUERIES = frozenset({direct.SESSION_QUERY, REGISTRATIONS_QUERY, CUSTOMERS_QUERY, CUSTOMER_QUERY, PHONE_LOOKUP_QUERY, EMAIL_LOOKUP_QUERY, FORMS_QUERY,
                               CONSENT_QUERY})


def forms_search(day: str) -> str:
    """The forms read's search: the exact tag, customers updated on or after
    ``day`` (a whole-day filter)."""

    search = f"tag:'{FORMS_TAG}' AND updated_at:>='{day}'"
    if not _is_date(day) or not FORMS_SEARCH_RE.fullmatch(search):
        raise dl.DirectLocalError("forms_search_invalid")
    return search


def _forms_cursor_ok(value: Any) -> bool:
    """An opaque Shopify cursor: printable ASCII, bounded (it is kept in the ledger)."""

    return isinstance(value, str) and 0 < len(value) <= FORMS_CURSOR_MAX and value.isascii() and value.isprintable()


def _forms_customer_from_node(node: Any) -> FormsCustomer:
    if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not dl.GID_RE.fullmatch(node["id"]):
        raise direct.ShopifyDirectError("shopify_response_shape_invalid")
    phone = node.get("defaultPhoneNumber") if isinstance(node.get("defaultPhoneNumber"), dict) else {}
    email = node.get("defaultEmailAddress") if isinstance(node.get("defaultEmailAddress"), dict) else {}
    tags = node.get("tags") if isinstance(node.get("tags"), list) else []
    fields = node.get("metafields")
    nodes = fields.get("nodes") if isinstance(fields, dict) else None
    metafields = None
    if isinstance(nodes, list) and all(isinstance(item, dict) for item in nodes):
        metafields = tuple((item.get("key"), item.get("value")) for item in nodes)
    return FormsCustomer(
        gid=node["id"], first_name=node.get("firstName"), last_name=node.get("lastName"), email=email.get("emailAddress"),
        phone=phone.get("phoneNumber"), tags=tuple(t for t in tags if isinstance(t, str)), number_of_orders=node.get("numberOfOrders"),
        amount_spent=node.get("amountSpent"), can_delete=node.get("canDelete"), state=node.get("state"), metafields=metafields,
    )
CUSTOMER_INPUT_KEYS = frozenset({"firstName", "phone", "email", "tags", "metafields"})


def _customer_from_node(node: Any) -> ShopifyCustomer:
    if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not dl.GID_RE.fullmatch(node["id"]):
        raise direct.ShopifyDirectError("shopify_response_shape_invalid")
    registration = node.get("registration") if isinstance(node.get("registration"), dict) else None
    phone = node.get("defaultPhoneNumber") if isinstance(node.get("defaultPhoneNumber"), dict) else {}
    email = node.get("defaultEmailAddress") if isinstance(node.get("defaultEmailAddress"), dict) else {}
    birthday = node.get("birthday") if isinstance(node.get("birthday"), dict) else {}
    tags = node.get("tags") if isinstance(node.get("tags"), list) else []
    return ShopifyCustomer(
        gid=node["id"], first_name=node.get("firstName"), last_name=node.get("lastName"),
        phone=phone.get("phoneNumber"), email=email.get("emailAddress"),
        created_at=dl.parse_created_at(node.get("createdAt")), updated_at=dl.parse_created_at(node.get("updatedAt")),
        tags=tuple(t for t in tags if isinstance(t, str)),
        registration_at=dl.parse_created_at(registration.get("createdAt")) if registration else None,
        registration_value=registration.get("value") if registration else None, birthday_value=birthday.get("value"),
    )


class SyncShopifyClient(direct.ShopifyDirectClient):
    """Admin GraphQL client for the sync: its own pinned reads plus exactly
    one write, ``customerCreate``, refused unless ``create_enabled``. The
    write is never retried after a transport or server failure (its outcome
    is unknown); the next run looks the customer up by phone instead."""

    def __init__(self, *, create_enabled: bool, **kwargs: Any):
        super().__init__(**kwargs)
        self.create_enabled = create_enabled

    def __repr__(self) -> str:
        return "SyncShopifyClient()"

    def _query_allowed(self, query: str) -> bool:
        return query in SYNC_READ_QUERIES or (query == CUSTOMER_CREATE_MUTATION and self.create_enabled)

    def _retry_allowed(self, query: str, error: direct.ShopifyDirectError) -> bool:
        # A throttled GraphQL answer means the mutation was not executed.
        return query != CUSTOMER_CREATE_MUTATION or error.code == "shopify_graphql_throttled"

    def verify_session(self, *, store_gid: str) -> None:
        data = self.execute(direct.SESSION_QUERY, {})
        if set(data) != {"shop", "currentAppInstallation"} or data.get("shop") != {"id": store_gid, "myshopifyDomain": self.shop_domain}:
            raise direct.ShopifyDirectError("shopify_store_identity_mismatch")
        installation = data["currentAppInstallation"]
        scopes = installation.get("accessScopes") if isinstance(installation, dict) else None
        if not isinstance(scopes, list) or any(not isinstance(item, dict) or not isinstance(item.get("handle"), str) for item in scopes):
            raise direct.ShopifyDirectError("shopify_response_shape_invalid")
        handles = frozenset(item["handle"] for item in scopes)
        expected = {"read_customers", "write_customers"} if self.create_enabled else {"read_customers"}
        if handles != expected:
            raise direct.ShopifyDirectError("shopify_token_scope_not_expected")

    def registrations(self, search: str, max_pages: int, birthday: Mapping[str, str]) -> tuple[list[ShopifyCustomer], bool]:
        customers: list[ShopifyCustomer] = []
        after = None
        for _ in range(max_pages):
            data = self.execute(REGISTRATIONS_QUERY, {"first": SHOPIFY_PAGE_SIZE, "after": after, "search": search, "birthdayNamespace": birthday["namespace"], "birthdayKey": birthday["key"]})
            page = data.get("customers")
            if not isinstance(page, dict) or not isinstance(page.get("nodes"), list) or not isinstance(page.get("pageInfo"), dict):
                raise direct.ShopifyDirectError("shopify_response_shape_invalid")
            customers.extend(_customer_from_node(node) for node in page["nodes"])
            if not page["pageInfo"].get("hasNextPage"):
                return customers, True
            after = page["pageInfo"].get("endCursor")
            if not isinstance(after, str) or not after:
                raise direct.ShopifyDirectError("shopify_response_shape_invalid")
        return customers, False

    def all_customers(self, birthday: Mapping[str, str], *, seconds: float) -> list[ShopifyCustomer]:
        """#268 row 84: every customer, or an error; never part of the list.
        A list this long has to wait for Shopify's rate limit many times, so
        each page has its own wait budget and ``seconds`` bounds the whole."""

        return self._every_page(CUSTOMERS_QUERY, {"first": CUSTOMERS_PAGE_SIZE}, birthday, seconds)

    def every_registration(self, search: str, birthday: Mapping[str, str], *, seconds: float) -> list[ShopifyCustomer]:
        """#268 row 145: every customer this search finds, or an error, in the
        same way: for a count that is only right when it is complete."""

        return self._every_page(REGISTRATIONS_QUERY, {"first": SHOPIFY_PAGE_SIZE, "search": search}, birthday, seconds)

    def _every_page(self, query: str, variables: Mapping[str, Any], birthday: Mapping[str, str], seconds: float) -> list[ShopifyCustomer]:
        customers: list[ShopifyCustomer] = []
        after, waited, deadline = None, self.stats.wait_seconds, self._deadline
        self._deadline = self._monotonic() + seconds
        try:
            while True:
                self.stats.wait_seconds = 0
                data = self.execute(query, {**variables, "after": after, "birthdayNamespace": birthday["namespace"], "birthdayKey": birthday["key"]})
                page = data.get("customers")
                if not isinstance(page, dict) or not isinstance(page.get("nodes"), list) or not isinstance(page.get("pageInfo"), dict):
                    raise direct.ShopifyDirectError("shopify_response_shape_invalid")
                customers.extend(_customer_from_node(node) for node in page["nodes"])
                more, cursor = page["pageInfo"].get("hasNextPage"), page["pageInfo"].get("endCursor")
                if more is False:
                    return customers
                if more is not True or not isinstance(cursor, str) or not cursor or cursor == after:
                    raise direct.ShopifyDirectError("shopify_response_shape_invalid")
                after = cursor
        finally:
            self.stats.wait_seconds, self._deadline = waited, deadline

    def forms_page(self, search: str, after: str | None) -> tuple[list[tuple[FormsCustomer, str]], bool]:
        """#155 FH1b: one page of the forms read after ``after`` (None: from
        the start): each customer with its own cursor, and whether a next
        page exists. Reads only."""

        if not isinstance(search, str) or not FORMS_SEARCH_RE.fullmatch(search):
            raise dl.DirectLocalError("forms_search_invalid")
        if after is not None and not _forms_cursor_ok(after):
            raise dl.DirectLocalError("forms_cursor_invalid")
        data = self.execute(FORMS_QUERY, {"first": SHOPIFY_PAGE_SIZE, "after": after, "search": search})
        page = data.get("customers")
        if not isinstance(page, dict) or not isinstance(page.get("edges"), list) or not isinstance(page.get("pageInfo"), dict):
            raise direct.ShopifyDirectError("shopify_response_shape_invalid")
        items = []
        for edge in page["edges"]:
            if not isinstance(edge, dict) or not _forms_cursor_ok(edge.get("cursor")):
                raise direct.ShopifyDirectError("shopify_response_shape_invalid")
            items.append((_forms_customer_from_node(edge.get("node")), edge["cursor"]))
        has_next = page["pageInfo"].get("hasNextPage")
        if not isinstance(has_next, bool) or (has_next and not items):
            raise direct.ShopifyDirectError("shopify_response_shape_invalid")  # a next page after nothing would never move
        return items, has_next

    def customer(self, gid: str, birthday: Mapping[str, str]) -> ShopifyCustomer | None:
        data = self.execute(CUSTOMER_QUERY, {"id": gid, "birthdayNamespace": birthday["namespace"], "birthdayKey": birthday["key"]})
        node = data.get("customer")
        return None if node is None else _customer_from_node(node)

    def find_by_phone(self, phone_e164: str) -> list[ShopifyCustomer]:
        """Customers whose own phone is this phone. The search is only a
        candidate list (its matching may be loose): every node's phone goes
        through the same ``phone_member_no`` normalisation as ours, and a node
        with no phone or another phone is dropped before any decision (G2 B1)."""

        digits, status = phone_member_no(phone_e164)
        if status != "ok":
            raise dl.DirectLocalError("phone_lookup_input_invalid")
        # Open item for live UAT: Shopify's customer search syntax for phone.
        data = self.execute(PHONE_LOOKUP_QUERY, {"search": f"phone:{phone_e164}"})
        page = data.get("customers")
        if not isinstance(page, dict) or not isinstance(page.get("nodes"), list):
            raise direct.ShopifyDirectError("shopify_response_shape_invalid")
        customers = [_customer_from_node({**node, "tags": []}) for node in page["nodes"]]
        return [c for c in customers if phone_member_no(c.phone)[0] == digits]

    def find_by_email(self, email: str) -> ShopifyCustomer | None:
        """#155 BF2a: the one customer holding this email, or None. A null
        answer is "none"; any GraphQL error is a read failure (raised, so
        the caller stops; shopify.dev documents no not-found error form).
        An answer whose own email differs after trim + casefold is dropped."""

        wanted = email_key(email)
        if wanted is None:
            raise dl.DirectLocalError("email_lookup_input_invalid")
        data = self.execute(EMAIL_LOOKUP_QUERY, {"email": usable_email(email)})
        if "customerByIdentifier" not in data:
            raise direct.ShopifyDirectError("shopify_response_shape_invalid")
        node = data["customerByIdentifier"]
        if node is None:
            return None
        found = _customer_from_node({**node, "tags": []})
        return found if email_key(found.email) == wanted else None

    def consent_states(self, gid: str) -> dict[str, str | None] | None:
        """#268 PR-A C1: ``{"email": state, "sms": state}`` of one customer
        (a missing address or an unreadable state is None), or None when
        Shopify answers no customer. Any error, or an answer for another
        customer, is a read failure (raised)."""

        if not isinstance(gid, str) or not dl.GID_RE.fullmatch(gid):
            raise dl.DirectLocalError("consent_read_input_invalid")
        data = self.execute(CONSENT_QUERY, {"id": gid})
        if "customer" not in data:
            raise direct.ShopifyDirectError("shopify_response_shape_invalid")
        node = data["customer"]
        if node is None:
            return None
        if not isinstance(node, dict) or node.get("id") != gid:
            raise direct.ShopifyDirectError("shopify_response_shape_invalid")

        def state(part: Any) -> str | None:
            value = part.get("marketingState") if isinstance(part, dict) else None
            return value if isinstance(value, str) else None

        return {"email": state(node.get("defaultEmailAddress")), "sms": state(node.get("defaultPhoneNumber"))}

    def create_customer(self, customer_input: Mapping[str, Any]) -> str:
        if not self.create_enabled:
            raise WriteRefused("shopify_create_disabled")
        if not set(customer_input) <= CUSTOMER_INPUT_KEYS or usable_email(customer_input.get("email")) is None:
            # BF2a: every create carries a usable email (design 2.4).
            raise dl.DirectLocalError("shopify_customer_input_invalid")
        data = self.execute(CUSTOMER_CREATE_MUTATION, {"input": dict(customer_input)})
        result = data.get("customerCreate")
        if not isinstance(result, dict):
            raise direct.ShopifyDirectError("shopify_response_shape_invalid")
        if result.get("userErrors"):
            raise ShopifyCreateRejected("shopify_create_rejected", classify_user_errors(result.get("userErrors")))
        customer = result.get("customer")
        if not isinstance(customer, dict) or not isinstance(customer.get("id"), str) or not dl.GID_RE.fullmatch(customer["id"]):
            raise direct.ShopifyDirectError("shopify_response_shape_invalid")
        return customer["id"]


# --------------------------------------------------------------------------
# Real AutoCount bridge client and credential loader
# --------------------------------------------------------------------------

AC2_PASSWORD_ENV = "XB_AC2_SYNC_PASSWORD"


@dataclass(frozen=True)
class Ac2Credential:
    user_id: str
    password: str = field(repr=False)

    def __repr__(self) -> str:
        return f"Ac2Credential(user_id={mask_last3(self.user_id)!r})"

    def child_environment(self, base: Mapping[str, str]) -> dict[str, str]:
        """The bridge child's environment: the adapter reads the user ID and,
        through ``XB_AC2_PASSWORD_ENV_VAR``, the password. The parent's own
        environment never holds either."""

        env = {k: v for k, v in base.items() if k not in ("AC2_PROBE_USER_ID", "AC2_PROBE_PASSWORD", "XB_AC2_USER_ID", "XB_AC2_PASSWORD_ENV_VAR", AC2_PASSWORD_ENV)}
        env.update({"XB_AC2_USER_ID": self.user_id, "XB_AC2_PASSWORD_ENV_VAR": AC2_PASSWORD_ENV, AC2_PASSWORD_ENV: self.password})
        return env


def mask_last3(value: str | None) -> str:
    """Only the last three characters are ever shown."""

    if not value:
        return ""
    return "*" * max(len(value) - 3, 3) + value[-3:]


def _win_cred_read(target: str) -> tuple[str, str] | None:
    """(user name, secret) of a generic Windows Credential Manager entry of
    the current Windows user, or None when absent. Read in memory only."""

    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredReadW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIAL)))
    advapi32.CredFree.argtypes = (ctypes.c_void_p,)
    pointer = ctypes.POINTER(CREDENTIAL)()
    if not advapi32.CredReadW(target, 1, 0, ctypes.byref(pointer)):  # CRED_TYPE_GENERIC
        return None
    try:
        credential = pointer.contents
        blob = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
        return credential.UserName or "", blob.decode("utf-16-le")
    finally:
        advapi32.CredFree(pointer)


def load_ac2_credential(target: str, *, refused_user_ids: Iterable[str] = (), cred_read: Callable[[str], tuple[str, str] | None] | None = None) -> Ac2Credential:
    """Load the credential of the AutoCount account the sync logs in with.
    Never prints, logs or returns the secret in an error; failures are fixed
    codes. ``ac2_credential_sa_refused`` refuses an AutoCount user ID of
    ``sa`` only; it does not change the SQL login (always ``sa``). Go-live
    V9: ``ac2_credential_user_refused`` refuses any of ``refused_user_ids``
    (the Owner's own account in ``dedicated`` mode; none in
    ``owner_shared`` mode), case-insensitively, before any login."""

    if not isinstance(target, str) or not CREDENTIAL_TARGET_RE.fullmatch(target):
        raise dl.DirectLocalError("ac2_credential_target_invalid")
    try:
        value = (cred_read or _win_cred_read)(target)
    except Exception:  # noqa: BLE001 - the OS error text is never surfaced
        raise dl.DirectLocalError("ac2_credential_unreadable") from None
    if value is None:
        raise dl.DirectLocalError("ac2_credential_missing")
    user_id, password = value
    if not isinstance(user_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", user_id):
        raise dl.DirectLocalError("ac2_credential_user_invalid")
    if user_id.casefold() == "sa":
        raise dl.DirectLocalError("ac2_credential_sa_refused")
    if user_id.casefold() in {refused.casefold() for refused in refused_user_ids}:
        raise dl.DirectLocalError("ac2_credential_user_refused")
    if not isinstance(password, str) or not password or len(password) > 256:
        raise dl.DirectLocalError("ac2_credential_secret_invalid")
    return Ac2Credential(user_id, password)


class SyncBridgeClient(dl.BridgeClient):
    """The DirectLocal bridge with the sync's two read-only operations and
    the ``sync_p1`` create through the unchanged write-once path."""

    def __init__(self, command: list[str], *, autocount_book: str, claims: Path, env: Mapping[str, str] | None = None, deadline_seconds: int = dl.WRITER_DEADLINE_SECONDS, **kwargs: Any):
        super().__init__(command, autocount_book=check_book(autocount_book), **kwargs)
        self.claims = Path(claims)
        self.deadline_seconds = deadline_seconds
        self._env = None if env is None else dict(env)

    def __repr__(self) -> str:
        return "SyncBridgeClient()"

    def _start(self, arguments: list[str]):
        book = ["-TargetBook", self.autocount_book] if self.autocount_book else []
        return self._popen(
            self.command + arguments + book, stdin=dl.subprocess.PIPE, stdout=dl.subprocess.PIPE, stderr=dl.subprocess.PIPE,
            creationflags=getattr(dl.subprocess, "CREATE_NO_WINDOW", 0), env=self._env,
        )

    def lookup(self, phone_digits: str | None, member_nos: list[str], *, email: str | None = None) -> list[Ac2Member]:
        """``email`` (BF2a, S6's AutoCount-side shared-email check): the
        members holding exactly this email, alone (no phone or number)."""

        if email is not None:
            if usable_email(email) is None or phone_digits is not None or member_nos:
                raise dl.DirectLocalError("sync_lookup_request_invalid")
            request: dict[str, Any] = {"phone_digits": None, "sg_local": None, "member_nos": [], "email_address": usable_email(email)}
        else:
            request = {"phone_digits": phone_digits, "sg_local": sg_local(phone_digits), "member_nos": [m for m in member_nos if m][:PENDING_LOOKUP_BATCH]}
        result = self._read("sync-lookup", request)
        rows = result.get("members")
        if not isinstance(rows, list) or len(rows) > LOOKUP_MAX_ROWS:
            raise dl.BridgeError("bridge_output_invalid")
        return [_member_from_row(row) for row in rows]

    def member_scan(self, after_member_no: str) -> list[Ac2Member]:
        """#155 BF2a: one page (at most ``BF2_SCAN_PAGE``) of every member
        after a MemberNo (keyset; "" for the first page), in AutoCount's
        MemberNo order, with the scope columns and the decline flag."""

        if not isinstance(after_member_no, str) or len(after_member_no) > 40 or _CONTROL_RE.search(after_member_no):
            raise dl.DirectLocalError("sync_member_scan_request_invalid")
        result = self._read("sync-member-scan", {"after_member_no": after_member_no})
        rows = result.get("members")
        if not isinstance(rows, list) or len(rows) > BF2_SCAN_PAGE:
            raise dl.BridgeError("bridge_output_invalid")
        return [_member_from_row(row) for row in rows]

    def changelog_inserts(self, after_id: int | None, limit: int, column: str) -> tuple[list[tuple[int, str]], int]:
        result = self._read("sync-changelog", {"after_id": after_id if after_id is not None else -1, "limit": limit, "xml_column": column})
        rows, max_id = result.get("rows"), result.get("max_id")
        if not isinstance(rows, list) or isinstance(max_id, bool) or not isinstance(max_id, int):
            raise dl.BridgeError("bridge_output_invalid")
        parsed = []
        for row in rows:
            if not isinstance(row, dict) or isinstance(row.get("id"), bool) or not isinstance(row.get("id"), int):
                raise dl.BridgeError("bridge_output_invalid")
            parsed.append((row["id"], row.get("xml")))
        return parsed, max_id

    def create_member(self, member_no: str, payload: Mapping[str, Any], *, write_id: str) -> tuple[str, str | None]:
        fence_id = "fence-" + write_id.removeprefix("write-")
        salt = secrets.token_hex(16)
        text = dl.canonical_payload(payload)
        digest = dl.payload_digest(salt, text)
        deadline = (dl.utc_now() + timedelta(seconds=self.deadline_seconds)).replace(microsecond=0)
        run = self.write_once(
            fence_id=fence_id, claim_directory=self.claims, deadline=deadline,
            stdin_value={"fence_id": fence_id, "member_no": member_no, "salt": salt, "payload_canonical": text, "payload_digest": digest},
            wait_seconds=self.deadline_seconds + dl.WRITER_GRACE_SECONDS, on_started=lambda pid, created: None,
        )
        state, code = dl.classify_write(run, claim_exists=(self.claims / f"{fence_id}.claim").exists())
        if (state, code) == ("NOT_WRITTEN_PROVEN", "writer_failed_before_claim"):
            # Go-live R7: name the bridge's own refusal when it is one the
            # engine acts on (classify_write proves only "before the claim").
            refusal = _bridge_refusal(run.stdout)
            if refusal in BRIDGE_REFUSALS_BEFORE_CLAIM:
                code = refusal
        return state, code


def _member_from_row(row: Any) -> Ac2Member:
    """One bridge member row. The decline flag is True only for 1, False
    only for 0; anything else (absent, another value) is None, which never
    creates."""

    if not isinstance(row, dict) or not isinstance(row.get("member_no"), str):
        raise dl.BridgeError("bridge_output_invalid")
    flag = row.get("no_shopify")
    no_shopify = None if isinstance(flag, bool) else {1: True, 0: False}.get(flag) if isinstance(flag, int) else None
    return Ac2Member(
        row["member_no"], row.get("name"), row.get("mobile_phone"), row.get("email_address"), row.get("dob"), ac2_created_time(row.get("created_time")),
        member_type=row.get("member_type") if isinstance(row.get("member_type"), str) else None,
        is_active=row.get("is_active") if isinstance(row.get("is_active"), str) else None,
        expiry_date=row.get("expiry_date") if isinstance(row.get("expiry_date"), str) else None,
        no_shopify=no_shopify, created_day=ac2_created_day(row.get("created_day")),
    )


# Child refusals before the claim that the engine reports by name.
BRIDGE_REFUSALS_BEFORE_CLAIM = frozenset({"member_type_unknown", "member_no_taken", "production_book_not_authorised"})


def _bridge_refusal(stdout: Any) -> str | None:
    """The ``error`` code of the child's last output line, or None."""

    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", "replace")
    if not isinstance(stdout, str):
        return None
    lines = [line for line in stdout.replace("\r", "\n").split("\n") if line.strip()]
    try:
        value = json.loads(lines[-1]) if lines else None
    except (json.JSONDecodeError, RecursionError):
        return None
    code = value.get("error") if isinstance(value, dict) else None
    return code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,64}", code) else None


# --------------------------------------------------------------------------
# #155 slice BF1: the member core's claim links and the coverage check
# --------------------------------------------------------------------------

# The member core's (#268) ledger file and tool name, as xb_member_benefits
# defines them (not imported: that module imports this one; a test pins both).
MEMBER_CORE_LEDGER_FILE = "member_benefits.sqlite3"
MEMBER_CORE_TOOL = "xb268_member_benefits"
COVERAGE_SCHEMA = "xb.directlocal.member_sync.coverage.v1"
COVERAGE_MAX_REFS = 200
COVERAGE_TAG_SECONDS = 600  # one tag's customers read, or the count is not made
# Nobody has to look: linked, or the live sync's own work, which it reports itself.
COVERAGE_NOBODY_LOOKS = ("linked", "linked_claim_only", "after_cutover_not_linked", "open_write")
# Fix round 2 (Controller ruling 2): the one member core ledger version this
# module reads (xb_member_benefits.SCHEMA_VERSION; a test pins both). Any
# other version is refused: a later one must be a deliberate change here.
MEMBER_CORE_LEDGER_VERSION = 2


@dataclass(frozen=True)
class ClaimLinks:
    """The member core's claim links in use (customer GID -> MemberNo key, and
    back): who holds a link there, whether or not it counts. ``voided``: the
    pairs staff unlinked there, with the last time; no run links them again,
    only a person does (``link-pair``, #268 row 155)."""

    by_gid: Mapping[str, str]
    by_key: Mapping[str, str]
    voided: Mapping[Pair, str] = field(default_factory=dict)

    def __repr__(self) -> str:  # never render customer or member data
        return "ClaimLinks()"

    def links_in_use(self, ours: SyncLinks) -> list[MemberLink]:
        """The links of both ledgers that count, as every member tool sees them."""

        return links_that_count(ours, [MemberLink(gid, key, CLAIM_ORIGIN, CLAIM_LINK_CODE, "") for gid, key in self.by_gid.items()], self.voided)[0]


def _open_read_only(path: Path, missing: str, unreadable: str) -> sqlite3.Connection:
    if not path.is_file():
        raise dl.DirectLocalError(missing)
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        raise dl.DirectLocalError(unreadable) from None
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def read_claim_links(root: str | Path, config: SyncConfig) -> ClaimLinks:
    """Read-only (no lock, no migration, no write), as the member core
    reads this sync's links: its version must be ``MEMBER_CORE_LEDGER_VERSION``
    and its meta the member core's, bound to the same book, store and domain.
    Active links come from ``active_claim_links``; voided pairs separately."""

    conn = _open_read_only(Path(root) / MEMBER_CORE_LEDGER_FILE, "member_core_ledger_missing", "member_core_ledger_unreadable")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] != MEMBER_CORE_LEDGER_VERSION:
            raise dl.DirectLocalError("member_core_ledger_version_unknown")
        meta = conn.execute("SELECT tool, autocount_book, store_gid, shop_domain FROM meta WHERE id = 1").fetchone()
        if meta is None or meta["tool"] != MEMBER_CORE_TOOL or (meta["autocount_book"], meta["store_gid"], meta["shop_domain"]) != (
                config.autocount_book, config.shopify.store_gid, config.shopify.shop_domain):
            raise dl.DirectLocalError("member_core_ledger_binding_mismatch")
        conn.execute("BEGIN")  # one snapshot; ends with the connection
        claims, unlinked = read_member_core_claims(conn)
        return ClaimLinks(dict(claim.pair for claim in claims), {key: gid for gid, key in (claim.pair for claim in claims)}, unlinked)
    except sqlite3.Error:
        raise dl.DirectLocalError("member_core_ledger_unreadable") from None
    finally:
        conn.close()


# XT till status slice S4: the XT till status tool's ledger file, tool name
# and the ledger version that has its type periods (xb_xt_till_status defines
# them; not imported: that module imports this one; a test pins all three).
XT_LEDGER_FILE = "xt_till_status.sqlite3"
XT_TOOL = "xb355_xt_till_status"
XT_LEDGER_VERSION = 2
XT_CREATED_LINK_CODE = "xt_created_record"


def read_xt_created(root: str | Path, config: SyncConfig) -> frozenset[tuple[str, str]]:
    """XT till status slice S4: ``(customer GID, MemberNo key)`` of every
    AutoCount record the XT till status tool created (a trip period of origin
    ``created``, opened only once the create landed). Read only (no lock,
    no migration, no write); the ledger must be the version with periods and
    bound to the same book, store and domain."""

    conn = _open_read_only(Path(root) / XT_LEDGER_FILE, "xt_ledger_missing", "xt_ledger_unreadable")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] != XT_LEDGER_VERSION:
            raise dl.DirectLocalError("xt_ledger_version_unknown")
        meta = conn.execute("SELECT tool, autocount_book, store_gid, shop_domain FROM meta WHERE id = 1").fetchone()
        if meta is None or meta["tool"] != XT_TOOL or (meta["autocount_book"], meta["store_gid"], meta["shop_domain"]) != (
                config.autocount_book, config.shopify.store_gid, config.shopify.shop_domain):
            raise dl.DirectLocalError("xt_ledger_binding_mismatch")
        return frozenset((row["customer_gid"], member_no_key(row["member_no"]))
                         for row in conn.execute("SELECT customer_gid, member_no FROM periods WHERE origin = 'created'"))
    except sqlite3.Error:
        raise dl.DirectLocalError("xt_ledger_unreadable") from None
    finally:
        conn.close()


def load_xt_created(config: SyncConfig) -> frozenset[tuple[str, str]]:
    """The XT-created records when ``xt_state_root`` is set, else none."""

    if config.xt_state_root is None:
        return frozenset()
    root = dl.validate_state_root(config.xt_state_root)
    dl.verify_private_state(root)
    return read_xt_created(root, config)


def load_claim_links(config: SyncConfig) -> ClaimLinks | None:
    """The claim links when ``member_core_state_root`` is set, else None."""

    if config.member_core_state_root is None:
        return None
    root = dl.validate_state_root(config.member_core_state_root)
    dl.verify_private_state(root)
    return read_claim_links(root, config)


def _keyed_ref(ref_key: str, kind: str, value: str) -> str:
    """``SyncLedger.ref`` from a read-only connection (same key, same shape)."""

    digest = hmac.new(bytes.fromhex(ref_key), f"{kind}:{value}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{kind}-{digest[:dl.MEMBER_REF_HEX]}"


def coverage_report(root: Path, config: SyncConfig, *, shopify: Any, claims: ClaimLinks | None) -> dict[str, Any]:
    """The weekly count (``count_customers``), for the screen and the job."""

    return count_customers(root, config, shopify=shopify, claims=claims)[0]


def look_at_customers(ledger: SyncLedger, config: SyncConfig, *, shopify: Any, claims: ClaimLinks | None, apply: bool, customer_ref: Any = None,
                      every: bool = False) -> dict[str, Any]:
    """#268 row 145: a person looked at this online customer of the count, or
    at every one it shows now, and leaves it as it is: ``to_look_at`` leaves
    it out until its class changes. Counts once more (Shopify reads only);
    writes this PC's own file only. Dry run by default."""

    if not every and (not isinstance(customer_ref, str) or not _REF_RE["c"].fullmatch(customer_ref)):
        raise dl.DirectLocalError("linked_pair_ref_invalid")
    look = count_customers(ledger.root, config, shopify=shopify, claims=claims)[1]
    rows = [row for row in look if every or ledger.ref("c", row[0]) == customer_ref]
    if not rows and not every:
        raise dl.DirectLocalError("looked_at_customer_not_listed")
    if apply and rows:
        ledger.keep_looked_at(rows)
    codes = [code for _gid, _key, code in rows]
    return {"status": "ok", "mode": "applied" if apply else "dry_run", "result": "left" if apply else "would_leave",
            "classes": {code: codes.count(code) for code in sorted(set(codes))}}


def count_customers(root: Path, config: SyncConfig, *, shopify: Any, claims: ClaimLinks | None) -> tuple[dict[str, Any], list[LookedAt]]:
    """#155 BF1 / G0 section 4: the read-only coverage check. Reads the
    customers tagged ``member-mg`` or ``member-legacy`` (Shopify reads
    only), this sync's ledger read-only (no lock, no migration, no write)
    and, when given, the member core's claim links. Writes nothing anywhere
    and opens no AutoCount session. Every tagged customer falls in exactly
    one class, and every linked AutoCount member in exactly one class, so
    each side adds up to its total. Counts, codes and keyed refs (with a
    masked MemberNo) only. ``to_look_at`` (#268 row 145): what a person has to
    look at now, also the second value (as ``looked_at`` keeps it), without
    what a person looked at and left."""

    member_core_ledger = "read" if claims is not None else "not_configured"
    customers: dict[str, ShopifyCustomer] = {}
    for tag in (REGISTRATION_TAG, LEGACY_TAG):
        for item in shopify.every_registration(f"tag:'{tag}'", config.birthday_month_metafield, seconds=COVERAGE_TAG_SECONDS):
            if REGISTRATION_TAG in item.tags or has_legacy_tag(item.tags):  # the search is only a candidate list
                customers[item.gid] = item
    conn = _open_read_only(Path(root) / LEDGER_FILE, "sync_ledger_missing", "sync_ledger_unreadable")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (2, SCHEMA_VERSION):
            raise dl.DirectLocalError("sync_ledger_schema_unsupported")
        meta = conn.execute("SELECT autocount_book, store_gid, shop_domain, ref_key FROM meta WHERE id = 1").fetchone()
        if meta is None:
            raise dl.DirectLocalError("sync_ledger_not_initialised")
        check_binding(meta, config)
        ref_key = meta["ref_key"]
        sync_links = read_sync_links(conn, root)
        looked_at = read_looked_at(conn, root)
        open_writes = {row[0] for row in conn.execute(
            "SELECT customer_gid FROM writes WHERE direction = 'shopify_to_ac2' AND state IN ('INTENT', 'UNCERTAIN') AND customer_gid IS NOT NULL")}
        # The latest person code per customer ref from the applied backfill
        # runs (a later link or create clears it; a dry run stores nothing).
        held: dict[str, str] = {}
        for (summary,) in conn.execute("SELECT summary FROM runs WHERE substr(run_id, 1, ?) = ? AND finished_at IS NOT NULL ORDER BY started_at",
                                       (len(BACKFILL_RUN_PREFIX), BACKFILL_RUN_PREFIX)):
            try:
                stored = json.loads(summary or "{}")
            except (json.JSONDecodeError, RecursionError):
                continue
            if not isinstance(stored, dict) or stored.get("kind") != BACKFILL_RUN_KIND or not isinstance(stored.get("refs"), list):
                continue
            for entry in stored["refs"]:
                if not isinstance(entry, dict) or not isinstance(entry.get("ref"), str):
                    continue
                if entry.get("code") in BACKFILL_PERSON_CODES:
                    held[entry["ref"]] = entry["code"]
                else:
                    held.pop(entry["ref"], None)
        pending = {f"{state}/{code}": number for state, code, number in conn.execute(
            "SELECT state, COALESCE(code, ''), COUNT(*) FROM shopify_pending GROUP BY state, code")}
    except sqlite3.Error:
        raise dl.DirectLocalError("sync_ledger_unreadable") from None
    finally:
        conn.close()
    claims = claims or ClaimLinks({}, {})
    counting, apart = links_that_count(
        sync_links, [MemberLink(gid_value, key, CLAIM_ORIGIN, CLAIM_LINK_CODE, "") for gid_value, key in claims.by_gid.items()], claims.voided)
    links = dict(link.pair for link in counting if link.origin != CLAIM_ORIGIN)
    claim_gids = dict(link.pair for link in counting if link.origin == CLAIM_ORIGIN)
    claim_keys = {key: gid_value for gid_value, key in claim_gids.items()}
    # Taken apart by a person: also when one of the two ledgers still holds the link.
    unlinked_gids = {pair[0] for pair in claims.voided} | {link.customer_gid for link in apart}
    classes: dict[str, int] = {}
    refs: list[dict[str, str]] = []
    listed = 0  # customers with a ref-worthy class (refs holds the first COVERAGE_MAX_REFS)
    look: list[LookedAt] = []
    for gid_value, item in sorted(customers.items()):
        ref = _keyed_ref(ref_key, "c", gid_value)
        if gid_value in links:
            code = "linked"
        elif gid_value in claim_gids:
            code = "linked_claim_only"
        elif gid_value in open_writes:
            code = "open_write"
        elif gid_value in unlinked_gids:
            code = "claim_unlinked_not_linked"  # fix round 2: staff unlinked it in the member core; a person decides
        elif REGISTRATION_TAG not in item.tags:
            code = "legacy_not_linked"  # never created by a tool: a person decides
        else:
            pre = backfill_precheck(item, config.shopify_cutover_utc)
            if pre == "backfill_signed_up_after_cutover":
                code = "after_cutover_not_linked"  # the live sync's own (pending or held there)
            elif pre is not None:
                code = pre
            else:
                code = held.get(ref, "gap")
        classes[code] = classes.get(code, 0) + 1
        if code not in COVERAGE_NOBODY_LOOKS:
            look.append((gid_value, "", code))
        if code not in ("linked", "linked_claim_only", "gap", "after_cutover_not_linked"):
            listed += 1
            if len(refs) < COVERAGE_MAX_REFS:
                refs.append({"ref": ref, "code": code})
    member_classes: dict[str, int] = {}
    sync_by_key = {key: gid_value for gid_value, key in links.items()}
    for key in set(sync_by_key) | set(claim_keys):
        if key in sync_by_key and key in claim_keys:
            code = "linked_both" if sync_by_key[key] == claim_keys[key] else "linked_conflict"
        elif key in sync_by_key:
            code = "linked_sync_only"
        else:
            code = "linked_claim_only"
        member_classes[code] = member_classes.get(code, 0) + 1
    customer_conflicts = sum(1 for gid_value, key in links.items() if gid_value in claim_gids and claim_gids[gid_value] != key)
    person = sum(n for code, n in classes.items() if code not in ("linked", "linked_claim_only", "gap", "after_cutover_not_linked", "open_write"))
    left = [row for row in look if row in looked_at]
    look = [row for row in look if row not in looked_at]
    look_codes = [code for _gid, _key, code in look]
    return {
        "schema": COVERAGE_SCHEMA, "status": "ok", "autocount_book": config.autocount_book,
        "to_look_at": {"customers": len(look), "classes": {code: look_codes.count(code) for code in sorted(set(look_codes))}, "looked_at": len(left),
                       "linked_twice": member_classes.get("linked_conflict", 0) + customer_conflicts},
        "member_core_ledger": member_core_ledger,
        "shopify": {"tagged_total": len(customers), "classes": dict(sorted(classes.items())), "gap": classes.get("gap", 0),
                    "after_cutover_not_linked": classes.get("after_cutover_not_linked", 0), "needs_person": person},
        "ac2": {"linked_members_total": len(set(sync_by_key) | set(claim_keys)), "classes": dict(sorted(member_classes.items())),
                "customers_linked_to_two_members": customer_conflicts,
                # No AutoCount session: the book's member totals per type are in
                # the daily summary email (its read-only counts).
                "members_in_book": "not_read"},
        "shopify_pending": dict(sorted(pending.items())),
        "complete": classes.get("gap", 0) == 0 and classes.get("after_cutover_not_linked", 0) == 0 and classes.get("open_write", 0) == 0
                    and classes.get("claim_unlinked_not_linked", 0) == 0 and member_classes.get("linked_conflict", 0) == 0 and customer_conflicts == 0,
        "refs": refs,
        # Fix round 1 (G2 LATER 1): true when more customers have a listed
        # class than refs holds (the person list is then not the whole list).
        "refs_truncated": listed > len(refs),
    }, look


# #268 row 44: the country codes of ITU-T E.164 (ITU list of 1 Nov 2011, plus
# 383, assigned since, and 970, which that list has as reserved but is in
# use). Countries only: a code of a global service (800, 808, 870, 878, 881,
# 882, 883, 888, 979) or a shared or trial code is not a member's mobile.
COUNTRY_CODES = frozenset("""
1 7 20 27 30 31 32 33 34 36 39 40 41 43 44 45 46 47 48 49 51 52 53 54 55 56 57 58 60 61 62 63 64 65 66 81 82 84 86 90 91 92 93 94 95 98
211 212 213 216 218 220 221 222 223 224 225 226 227 228 229 230 231 232 233 234 235 236 237 238 239 240 241 242 243 244 245 246 247 248 249
250 251 252 253 254 255 256 257 258 260 261 262 263 264 265 266 267 268 269 290 291 297 298 299
350 351 352 353 354 355 356 357 358 359 370 371 372 373 374 375 376 377 378 380 381 382 383 385 386 387 389 420 421 423
500 501 502 503 504 505 506 507 508 509 590 591 592 593 594 595 596 597 598 599
670 672 673 674 675 676 677 678 679 680 681 682 683 685 686 687 688 689 690 691 692
850 852 853 855 856 880 886 960 961 962 963 964 965 966 967 968 970 971 972 973 974 975 976 977 992 993 994 995 996 998
""".split())
_LONG_MEMBER_NO_RE = re.compile(r"[0-9]{10,15}")


def country_code(digits: str) -> str | None:
    """The country code a full number starts with (no code starts another)."""

    return next((digits[:size] for size in (1, 2, 3) if digits[:size] in COUNTRY_CODES), None)


def _number_group(numbers: list[tuple[Ac2Member, str]], index: Bf2Index) -> dict[str, Any]:
    """Counts of one group of members with the phone read from their MemberNo."""

    def tally(values: Iterable[str]) -> dict[str, int]:
        found: dict[str, int] = {}
        for value in values:
            found[value] = found.get(value, 0) + 1
        return dict(sorted(found.items()))

    runs: list[list[int]] = []
    for number in sorted({int(digits) for _, digits in numbers}):
        if runs and number == runs[-1][-1] + 1:
            runs[-1].append(number)
        else:
            runs.append([number])
    lengths = [len(run) for run in runs if len(run) > 1]
    by_code: dict[str, list[str]] = {}
    for _, digits in numbers:
        by_code.setdefault(country_code(digits) or "none", []).append(digits)
    return {
        "members": len(numbers), "with_email": sum(usable_email(m.email_address) is not None for m, _ in numbers),
        "by_country_code_and_length": {code: tally(str(len(digits)) for digits in same) for code, same in sorted(by_code.items())},
        "consecutive": {"runs": len(lengths), "numbers": sum(lengths), "longest_run": max(lengths, default=0)},
        "starts_with_singapore_number": sum(index.starts_with_sg_number(m, digits) for m, digits in numbers),
        "held": sum(index.number_held(m, digits) for m, digits in numbers),
    }


def member_number_count(members: Iterable[Ac2Member], linked_keys: frozenset[str], member_types: Iterable[str], today_sgt: str) -> dict[str, Any]:
    """#268 row 44: the members whose MemberNo is 10 to 15 digits alone, each
    in exactly one class, and for those the import reads as a phone the
    counts a person needs to judge them: every such member, and the ones the
    import would decide (in scope and not linked). Pure; counts only."""

    index = Bf2Index(members)
    classes = {"mobile_phone_used": 0, "singapore_number": 0, "not_a_phone": 0, "read_as_phone": 0}
    read: list[tuple[Ac2Member, str]] = []
    for member in index.ordered:
        if not _LONG_MEMBER_NO_RE.fullmatch(member.member_no.strip()):
            continue
        digits = _import_phone(member)
        if phone_member_no(member.mobile_phone)[0] is not None:
            classes["mobile_phone_used"] += 1
        elif digits is None:
            classes["not_a_phone"] += 1
        elif sg_local(digits) is not None:
            classes["singapore_number"] += 1
        else:
            classes["read_as_phone"] += 1
            read.append((member, digits))
    types = tuple(member_types)
    to_import = [(m, digits) for m, digits in read if member_no_key(m.member_no) not in linked_keys
                 and member_scope_code(m, types, today_sgt) is None and not member_expiry_unreadable(m)]
    return {"scanned": len(index.ordered), "long_member_numbers": sum(classes.values()), "classes": classes,
            "read_as_phone": _number_group(read, index), "to_import": _number_group(to_import, index)}


def linked_member_keys(root: Path, config: SyncConfig, claims: ClaimLinks | None) -> frozenset[str]:
    """The MemberNo keys linked in this ledger or the member core, read-only
    (no lock, no migration, no write), so it can run beside the live sync."""

    conn = _open_read_only(Path(root) / LEDGER_FILE, "sync_ledger_missing", "sync_ledger_unreadable")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (2, SCHEMA_VERSION):
            raise dl.DirectLocalError("sync_ledger_schema_unsupported")
        meta = conn.execute("SELECT autocount_book, store_gid, shop_domain FROM meta WHERE id = 1").fetchone()
        if meta is None:
            raise dl.DirectLocalError("sync_ledger_not_initialised")
        check_binding(meta, config)
        keys = {row[2] for row in read_effective_links(conn, root)}
    except sqlite3.Error:
        raise dl.DirectLocalError("sync_ledger_unreadable") from None
    finally:
        conn.close()
    return frozenset(keys | set(claims.by_key if claims is not None else ()))


def _signed_in_shopify(config: SyncConfig, root: Path, *, environ: Mapping[str, str]) -> SyncShopifyClient:
    """The sync's Shopify client, signed in and its session checked. Only a
    config that may create customers may sign in with the right to write
    them (#268 row 140); every other config refuses any write right."""

    import xb_shopify_poller as poller

    transport = direct.UrllibTransport()
    shopify = SyncShopifyClient(
        create_enabled=config.shopify_create_enabled, shop_domain=config.shopify.shop_domain, api_version=config.shopify.api_version,
        token_provider=poller.token_provider(config.shopify, environ, transport, dl.utc_now, root=root,
                                             accepted_scopes=direct.CUSTOMER_WRITE_SCOPE_SETS if config.shopify_create_enabled else direct.READ_ONLY_SCOPE_SETS),
        transport=transport, timeout=config.http_timeout_seconds,
    )
    shopify.verify_session(store_gid=config.shopify.store_gid)
    return shopify


def build_read_only_shopify(config: SyncConfig, root: Path, *, environ: Mapping[str, str]) -> SyncShopifyClient:
    """The sync's Shopify client with every write refused: the session is
    checked against the scopes the config expects, then its one mutation is
    switched off for the rest of the process."""

    shopify = _signed_in_shopify(config, root, environ=environ)
    shopify.create_enabled = False
    return shopify


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _emit(value: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


def _state_root(config: SyncConfig) -> Path:
    root = dl.validate_state_root(config.state_root)
    (root / "claims").mkdir(exist_ok=True)
    return root


def build_real_engine(config: SyncConfig, ledger: SyncLedger, *, environ: Mapping[str, str]) -> SyncEngine:
    shopify = _signed_in_shopify(config, ledger.root, environ=environ)
    return SyncEngine(ledger, config, shopify=shopify, ac2=build_ac2_client(config, ledger.root, environ=environ))


def build_ac2_client(config: SyncConfig, root: Path, *, environ: Mapping[str, str]) -> SyncBridgeClient:
    env = None
    if config.ac2_credential_target is not None:
        env = load_ac2_credential(config.ac2_credential_target, refused_user_ids=config.ac2_refused_user_ids).child_environment(environ)
    elif config.autocount_book == LIVE_BOOK:
        raise dl.DirectLocalError("ac2_credential_target_unconfigured")  # parse_config refuses this first
    return SyncBridgeClient(dl.default_bridge_command(), autocount_book=config.autocount_book, claims=root / "claims", env=env)


DIGEST_SCHEMA = "xb.directlocal.member_sync.digest.v1"
DIGEST_MAX_HOURS = 720
DIGEST_MAX_REFS = 200
_DIGEST_REF_RE = re.compile(r"^[cm]-[0-9a-f]{1,64}$")
_DIGEST_CODE_RE = re.compile(r"^[a-z0-9_]{1,64}$")
DIGEST_MAX_LATENCY_SECONDS = 30 * 24 * 3600


def _nearest_rank(ordered: list[int], percent: int) -> int | None:
    """Nearest-rank percentile of an ascending list (None when empty)."""

    if not ordered:
        return None
    return ordered[max(-(-len(ordered) * percent // 100), 1) - 1]


BF2_DIGEST_CODES = ("shopify_customer_created", "shopify_create_uncertain", "shopify_create_rejected", "bf2_created_consent_unexpected")


def _digest_backfill_members(conn: sqlite3.Connection, runs: list, *, since: str, now: datetime, per_hour: Mapping[str, int],
                             live_counts: dict[str, int]) -> dict[str, Any] | None:
    """#155 BF2b (design 2.12): the ``backfill-members`` calls (run ids
    ``bf2-``) of the period, apart from the live runs, for the daily
    summary: calls, their create outcomes (from each call's stored counts),
    and their writes. A write row does not name its run, so a write belongs
    to the call whose time span holds its ``created_at`` (from the call's
    start to its end, or to the next run's start, or now, for a call that
    did not finish): runs never overlap (they share the ledger lock). None
    when no call ran in the period.
    BF2c (F2): a call's creates are never fewer than the Shopify create
    rows (``ac2_to_shopify``, DONE) in its span, so a call killed before it
    stored its counts still shows them; ``unfinished``: the calls with no
    stored end (killed) or that an error or an interrupt ended.
    BF2d (PR #311 G2 F1): ``live_counts`` is the digest's counts, which
    hold only the stored counts of runs with a stored end. Each call's
    landed creates that its stored counts miss (``max(0, landed -
    stored)``: a process kill stores nothing, an interrupt between the DONE
    row and the count stores one fewer) are added to its
    ``shopify_customer_created``, so the email's ``Shopify writes=`` is the
    total. Never subtracted, never added twice; untouched when no call ran."""

    starts = [dl.parse_created_at(row["started_at"]) for row in runs]
    spans = []
    stored_creates: list[int] = []
    unfinished = 0
    outcomes = {code: 0 for code in BF2_DIGEST_CODES}
    for index, row in enumerate(runs):
        if not str(row["run_id"]).startswith(BF2_RUN_PREFIX) or starts[index] is None:
            continue
        finished = dl.parse_created_at(row["finished_at"]) if row["finished_at"] else None
        later = [s for s in starts[index + 1:] if s is not None]
        spans.append((starts[index], finished or (later[0] if later else now)))
        try:
            stored = json.loads(row["summary"] or "{}")
        except (json.JSONDecodeError, RecursionError):
            stored = {}
        if finished is None or (isinstance(stored, dict) and stored.get("stopped") == BF2_CALL_INTERRUPTED):
            unfinished += 1
        counts = stored.get("counts") if isinstance(stored, dict) and isinstance(stored.get("counts"), dict) else {}
        stored_creates.append(0)
        for code in BF2_DIGEST_CODES:
            number = counts.get(code)
            if isinstance(number, int) and not isinstance(number, bool) and number > 0:
                outcomes[code] += number
                if code == "shopify_customer_created":
                    stored_creates[-1] = number
    if not spans:
        return None
    per_call = [0] * len(spans)
    landed = [0] * len(spans)
    backfill_hour: dict[str, int] = {}
    for created, direction, state in conn.execute("SELECT created_at, direction, state FROM writes WHERE created_at >= ?", (since,)):
        moment = dl.parse_created_at(created)
        if moment is None:
            continue
        for position, (start, end) in enumerate(spans):
            if start <= moment <= end:
                per_call[position] += 1
                if direction == "ac2_to_shopify" and state == "DONE":
                    landed[position] += 1
                hour = moment.astimezone(SGT).strftime("%Y-%m-%dT%H")
                backfill_hour[hour] = backfill_hour.get(hour, 0) + 1
                break
    missed = sum(max(0, m - n) for n, m in zip(stored_creates, landed))
    if missed > 0:
        live_counts["shopify_customer_created"] = live_counts.get("shopify_customer_created", 0) + missed
    return {
        "calls": len(spans), "creates": sum(max(n, m) for n, m in zip(stored_creates, landed)), "unfinished": unfinished,
        "uncertain": outcomes["shopify_create_uncertain"],
        "rejected": outcomes["shopify_create_rejected"], "writes": sum(per_call), "writes_per_call_max": max(per_call),
        # #268 PR-A C1: creates whose consent read-back was not NOT_SUBSCRIBED (a summary stop).
        "consent_unexpected": outcomes["bf2_created_consent_unexpected"],
        "writes_per_hour_max": max(backfill_hour.values(), default=0),
        "live_writes_per_hour_max": max((n - backfill_hour.get(hour, 0) for hour, n in per_hour.items()), default=0),
    }


FORMS_DIGEST_CODES = ("forms_records_seen", "forms_records_new", "forms_read_incomplete", "forms_read_stalled") + FORMS_CLASS_CODES + FORMS_OUTCOME_CODES


def _digest_forms(conn: sqlite3.Connection, counts: Mapping[str, int]) -> dict[str, Any]:
    """#155 FH1 (design B12): the forms watch's counts of the period (each
    code, then the "not healed" and "would heal" sums), the newest seen-mark
    time and the newest time the forms step saw a new sign-up. Counts and
    times only: no ref, email, name or GID."""

    def number(code: str) -> int:
        return counts.get(code, 0)

    def instant(value: Any) -> str | None:
        parsed = dl.parse_created_at(value) if isinstance(value, str) else None
        return None if parsed is None else dl.ts(parsed)

    last_record = conn.execute("SELECT MAX(updated_at) FROM watermarks WHERE substr(name, 1, ?) = ?",
                               (len(FORMS_SEEN_PREFIX), FORMS_SEEN_PREFIX)).fetchone()[0]
    last_sign_up = conn.execute("SELECT value FROM watermarks WHERE name = ?", (FORMS_LAST_SIGN_UP_MARK,)).fetchone()
    return {
        "counts": {code: number(code) for code in FORMS_DIGEST_CODES},
        "not_healed": sum(number(code) for code in FORMS_NOT_HEALED_CODES),
        "would_heal": sum(number(code) for code in FORMS_WOULD_HEAL_CODES),
        "last_record_at": instant(last_record), "last_sign_up_at": instant(last_sign_up[0] if last_sign_up else None),
    }


def ledger_digest(root: Path, *, hours: int, now: datetime, config: SyncConfig) -> dict[str, Any]:
    """Go-live S7: the read-only daily digest. Opens the ledger read-only
    (no lock, no migration, no write), reads the ``runs`` of the last
    ``hours`` and the open-work totals. Output: run counts and durations,
    counts per code, alerts per code with keyed refs and masked MemberNos
    only (what each run already printed), never a name, phone, email,
    customer GID or full MemberNo."""

    path = Path(root) / LEDGER_FILE
    if not path.is_file():
        raise dl.DirectLocalError("sync_ledger_missing")
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        raise dl.DirectLocalError("sync_ledger_unreadable") from None
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (2, SCHEMA_VERSION):
            raise dl.DirectLocalError("sync_ledger_schema_unsupported")
        meta = conn.execute("SELECT autocount_book, store_gid, shop_domain FROM meta WHERE id = 1").fetchone()
        if meta is None:
            raise dl.DirectLocalError("sync_ledger_not_initialised")
        check_binding(meta, config)
        since = dl.ts(now - timedelta(hours=hours))
        runs = conn.execute("SELECT run_id, started_at, finished_at, summary FROM runs WHERE started_at >= ? ORDER BY started_at", (since,)).fetchall()
        counts: dict[str, int] = {}
        alerts: dict[str, int] = {}
        refs: list[dict[str, str]] = []
        durations: list[int] = []
        latencies: list[int] = []
        unfinished = 0
        for row in runs:
            started, finished = dl.parse_created_at(row["started_at"]), dl.parse_created_at(row["finished_at"]) if row["finished_at"] else None
            if finished is None or started is None:
                unfinished += 1  # refused or stopped part-way (exit 2 or killed)
                continue
            durations.append(int((finished - started).total_seconds()))
            try:
                stored = json.loads(row["summary"] or "{}")
            except (json.JSONDecodeError, RecursionError):
                stored = {}
            run_counts = stored.get("counts", stored) if isinstance(stored, dict) else {}
            for code, number in (run_counts.items() if isinstance(run_counts, dict) else ()):
                if isinstance(code, str) and _DIGEST_CODE_RE.fullmatch(code) and isinstance(number, int) and not isinstance(number, bool):
                    counts[code] = counts.get(code, 0) + number
            stored_latencies = stored.get("create_latency_seconds") if isinstance(stored, dict) else None
            for seconds in (stored_latencies if isinstance(stored_latencies, list) else []):
                if isinstance(seconds, int) and not isinstance(seconds, bool) and 0 <= seconds <= DIGEST_MAX_LATENCY_SECONDS:
                    latencies.append(seconds)
            run_alerts = [code for code in stored.get("alerts", []) if isinstance(code, str) and _DIGEST_CODE_RE.fullmatch(code)] if isinstance(stored, dict) else []
            for code in run_alerts:
                alerts[code] = alerts.get(code, 0) + 1
            for entry in (stored.get("refs", []) if isinstance(stored, dict) else []):
                # Only the refs of alert codes, re-checked field by field.
                if not isinstance(entry, dict) or entry.get("code") not in run_alerts or len(refs) >= DIGEST_MAX_REFS:
                    continue
                ref = entry.get("ref")
                if not isinstance(ref, str) or not _DIGEST_REF_RE.fullmatch(ref):
                    continue
                item = {"ref": ref, "code": entry["code"]}
                masked = entry.get("member_no_masked")
                if isinstance(masked, str) and re.fullmatch(r"\*{3,}[^*]{1,3}", masked):
                    item["member_no_masked"] = masked
                refs.append(item)
        durations.sort()
        latencies.sort()
        # #155 P1: writes per Singapore clock hour, both directions, any state
        # (what the caps count), from the ledger's own rows.
        per_hour: dict[str, int] = {}
        for (created,) in conn.execute("SELECT created_at FROM writes WHERE created_at >= ?", (since,)):
            moment = dl.parse_created_at(created)
            if moment is not None:
                hour = moment.astimezone(SGT).strftime("%Y-%m-%dT%H")
                per_hour[hour] = per_hour.get(hour, 0) + 1

        def total(sql: str) -> int:
            return int(conn.execute(sql).fetchone()[0])

        # #268 PR-B: the link count every reader uses (voids out, relinks in);
        # the void block only when the sidecar exists, so a digest without
        # one is exactly as before.
        effective_links = len(read_effective_links(conn, root))
        voids = _digest_link_voids(conn, root)
        undos = _digest_link_undos(conn, root)  # #268 row 22 undo

        import xb_member_sync_probe as probe  # the probe module reads only its status file here

        backfill = _digest_backfill_members(conn, runs, since=since, now=now, per_hour=per_hour, live_counts=counts)  # BF2d: may add to counts
        # #155 FH1: only when the watch is on or a run of the period counted
        # a forms code, so a digest without either is exactly as before.
        forms = _digest_forms(conn, counts) if config.forms_watch_enabled or any(code.startswith("forms_") for code in counts) else None
        return {
            "schema": DIGEST_SCHEMA, "status": "ok", "autocount_book": meta["autocount_book"], "hours": hours,
            "runs": {"completed": len(durations), "unfinished": unfinished,
                     "duration_seconds_max": durations[-1] if durations else None,
                     "duration_seconds_median": durations[len(durations) // 2] if durations else None},
            "counts": dict(sorted(counts.items())), "alerts": dict(sorted(alerts.items())), "alert_refs": refs,
            "open": {
                "shopify_pending": total("SELECT COUNT(*) FROM shopify_pending WHERE state = 'PENDING'"),
                "ac2_pending": total("SELECT COUNT(*) FROM ac2_pending WHERE state = 'PENDING'"),
                "ac2_pending_would_create": total("SELECT COUNT(*) FROM ac2_pending WHERE state = 'PENDING' AND code = 'would_create'"),
                "uncertain_writes": total("SELECT COUNT(*) FROM writes WHERE state = 'UNCERTAIN'"),
                "links": effective_links,
            },
            # #155 P1 / P2 (G0 r2 monitoring): latency is recorded only while
            # immediate_create_enabled is on; the probe figures come from its
            # status file (counts per Singapore day), null when absent.
            "create_latency_seconds": {"count": len(latencies), "p50": _nearest_rank(latencies, 50), "p95": _nearest_rank(latencies, 95),
                                       "max": latencies[-1] if latencies else None},
            "creates": {"ac2_member_created": counts.get("ac2_member_created", 0), "created_immediately": counts.get("created_immediately", 0),
                        "created_after_wait": counts.get("created_after_wait", 0), "writes_per_hour_max": max(per_hour.values(), default=0),
                        "writes_per_hour": dict(sorted(per_hour.items()))},
            "caps": {"create_rate_capped": counts.get("create_rate_capped", 0), "create_rate_capped_alerts": alerts.get("create_rate_capped", 0)},
            "probe": probe.probe_digest(Path(root), since=now - timedelta(hours=hours)),
            # #155 BF2b: only when a backfill-members call ran in the period,
            # so a digest without one is exactly as before.
            **({"backfill_members": backfill} if backfill is not None else {}),
            **({"forms": forms} if forms is not None else {}),
            **({"link_voids": voids} if voids is not None else {}),
            **({"link_undos": undos} if undos is not None else {}),
        }
    except sqlite3.Error:
        raise dl.DirectLocalError("sync_ledger_unreadable") from None
    finally:
        conn.close()


def _digest_link_undos(conn: sqlite3.Connection, root: Path) -> dict[str, int] | None:
    """#268 row 22 undo: the undo sidecar's counts, or None without one."""

    if not attach_link_undos_read_only(conn, root):
        return None
    try:
        return {"undos": int(conn.execute("SELECT COUNT(*) FROM lu.link_undos").fetchone()[0]),
                "pair_relinks": int(conn.execute("SELECT COUNT(*) FROM lu.pair_relinks").fetchone()[0])}
    except sqlite3.Error:
        raise dl.DirectLocalError("link_undos_unreadable") from None
    finally:
        conn.execute("DETACH DATABASE lu")


def _digest_link_voids(conn: sqlite3.Connection, root: Path) -> dict[str, int] | None:
    """#268 PR-B: the sidecar's counts (voids, relinks), or None without one."""

    if not attach_link_voids_read_only(conn, root):
        return None
    try:
        return {"voids": int(conn.execute("SELECT COUNT(*) FROM lv.link_voids").fetchone()[0]),
                "relinks": int(conn.execute("SELECT COUNT(*) FROM lv.relinks").fetchone()[0])}
    except sqlite3.Error:
        raise dl.DirectLocalError("link_voids_unreadable") from None
    finally:
        conn.execute("DETACH DATABASE lv")


# --------------------------------------------------------------------------
# #268 AC member import, PR-A (design 2.4 and 4, I2): the private undo and
# held report
# --------------------------------------------------------------------------

IMPORT_REPORT_DIR = "import_reports"
IMPORT_HELD_SCHEMA = "xb.directlocal.member_import.held.v1"
IMPORT_REPORT_SCHEMA = "xb.directlocal.member_import.report.v1"
IMPORT_REPORT_MAX_SPAN = timedelta(days=31)
IMPORT_HELD_MAX = 20_000  # more than the whole member book; a longer file is unreadable
_IMPORT_CALL_ID_RE = re.compile(r"^bf2(?:dry)?-[0-9a-f]{32}$")
_IMPORT_REPORT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,94}\.json$")
_WINDOWS_DEVICE_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(10)), *(f"LPT{n}" for n in range(10))})


class ImportReport:
    """Owner of the import's private files, all in ``<state root>/import_reports``
    (the state root is private: user, SYSTEM and Administrators only, checked
    before every write unless ``check_custody`` is off in tests). Each
    ``backfill-members`` call writes one held file (``<call id>.held.json``:
    full MemberNo + hold code); ``backfill-members-report`` writes one report
    file. Files are created new, never overwritten, and never printed."""

    def __init__(self, root: Path, *, check_custody: bool = True):
        self.root = Path(root)
        self.check_custody = check_custody

    def __repr__(self) -> str:
        return "ImportReport()"

    def _folder(self) -> Path:
        if self.check_custody:
            dl.verify_private_state(self.root)
        folder = self.root / IMPORT_REPORT_DIR
        folder.mkdir(exist_ok=True)
        if folder.is_symlink() or not folder.is_dir() or folder.resolve().parent != self.root.resolve():
            raise dl.DirectLocalError("import_report_path_refused")
        return folder

    @staticmethod
    def _write_new(path: Path, value: Mapping[str, Any]) -> None:
        try:
            with open(path, "x", encoding="utf-8") as handle:
                handle.write(json.dumps(value, sort_keys=True, indent=1) + "\n")
        except FileExistsError:
            raise dl.DirectLocalError("import_report_exists") from None

    def write_held(self, *, call_id: str, mode: str, started: datetime, finished: datetime, held: Iterable[tuple[str, str]]) -> None:
        if not _IMPORT_CALL_ID_RE.fullmatch(call_id) or mode not in ("apply", "dry_run"):
            raise dl.DirectLocalError("import_report_call_invalid")
        rows = sorted(({"member_no": no, "code": code} for no, code in held), key=lambda row: (member_no_key(row["member_no"]), row["member_no"]))
        self._write_new(self._folder() / f"{call_id}.held.json", {
            "schema": IMPORT_HELD_SCHEMA, "call_id": call_id, "mode": mode, "started_at": dl.ts(started), "finished_at": dl.ts(finished), "held": rows})

    def held(self, call_id: str) -> dict[str, Any] | None:
        """The call's held file, or None when it is missing or unreadable."""

        path = self.root / IMPORT_REPORT_DIR / f"{call_id}.held.json"
        try:
            value = json.loads(path.read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            return None
        if not isinstance(value, dict):
            return None
        rows = value.get("held")
        if (value.get("schema") != IMPORT_HELD_SCHEMA or value.get("call_id") != call_id or value.get("mode") not in ("apply", "dry_run")
                or not isinstance(rows, list) or len(rows) > IMPORT_HELD_MAX or not isinstance(value.get("started_at"), str)
                or dl.parse_created_at(value.get("started_at")) is None
                or any(not isinstance(r, dict) or set(r) != {"member_no", "code"} or not isinstance(r["member_no"], str)
                       or not isinstance(r["code"], str) or not _DIGEST_CODE_RE.fullmatch(r["code"]) for r in rows)):
            return None
        return value

    def dry_calls(self, since: datetime, until: datetime) -> list[str]:
        """Dry-run call ids whose held file says they started in the period."""

        folder = self.root / IMPORT_REPORT_DIR
        found = []
        for path in sorted(folder.glob(f"{BF2_DRY_CALL_PREFIX}*.held.json")) if folder.is_dir() else ():
            call_id = path.name[: -len(".held.json")]
            value = self.held(call_id) if _IMPORT_CALL_ID_RE.fullmatch(call_id) else None
            started = dl.parse_created_at(value["started_at"]) if value else None
            if started is not None and since <= started <= until:
                found.append(call_id)
        return found

    def report_path(self, out: str | None, default: str) -> Path:
        """The report's path: a plain file name inside the report folder; a
        path, another folder, stdout (``-``), a device name or an existing
        file is refused."""

        if out == "-":
            raise dl.DirectLocalError("import_report_stdout_refused")
        name = default if out is None else out
        if not isinstance(name, str) or not _IMPORT_REPORT_NAME_RE.fullmatch(name) or name.split(".")[0].upper() in _WINDOWS_DEVICE_NAMES:
            raise dl.DirectLocalError("import_report_path_refused")
        folder = self._folder()
        path = folder / name
        if path.resolve().parent != folder.resolve():
            raise dl.DirectLocalError("import_report_path_refused")
        if path.exists():
            raise dl.DirectLocalError("import_report_exists")
        return path

    def write_report(self, path: Path, value: Mapping[str, Any]) -> None:
        self._write_new(path, value)


def _import_selector(run: str | None, since: datetime | None, until: datetime | None) -> None:
    if run is not None:
        if since is not None or until is not None or not isinstance(run, str) or not _IMPORT_CALL_ID_RE.fullmatch(run):
            raise dl.DirectLocalError("import_report_selector_invalid")
        return
    if since is None or until is None or not since < until or until - since > IMPORT_REPORT_MAX_SPAN:
        raise dl.DirectLocalError("import_report_selector_invalid")


# One applied call's creates: Shopify customers whose create INTENT was
# written in the call's span (DONE, or UNCERTAIN later found: RESOLVED
# uncertain_write_found), joined to their link on BOTH the customer and the
# MemberNo. Never by the link's own time (a link the call did not create
# could fall inside its span).
# #268 PR-B: with the sidecar, relinks join too (a member created again after
# a void), and a voided customer stays on its call's list marked as voided.
_IMPORT_UNDO_WHERE = (
    "WHERE w.direction = 'ac2_to_shopify' AND l.origin = 'created_in_shopify' "
    "AND ((w.state = 'DONE' AND w.code = 'created' AND l.code = 'bf2_created') "
    "OR (w.state = 'RESOLVED' AND w.code = 'uncertain_write_found' AND l.code = 'uncertain_write_found')) "
    "AND w.created_at >= ? AND w.created_at <= ? ORDER BY w.created_at, l.member_no_key"
)
_IMPORT_UNDO_SQL = (
    "SELECT l.customer_gid, l.member_no, l.member_no_key, l.code AS link_code, w.created_at, 0 AS voided FROM writes w "
    "JOIN links l ON l.customer_gid = w.customer_gid AND l.member_no_key = w.member_no_key " + _IMPORT_UNDO_WHERE
)
_IMPORT_UNDO_SQL_WITH_VOIDS = (
    "SELECT l.customer_gid, l.member_no, l.member_no_key, l.code AS link_code, w.created_at, "
    "EXISTS (SELECT 1 FROM lv.link_voids v WHERE v.customer_gid = l.customer_gid) AS voided FROM writes w "
    f"JOIN (SELECT {LINK_COLUMNS} FROM main.links UNION ALL SELECT {LINK_COLUMNS} FROM lv.relinks) l "
    "ON l.customer_gid = w.customer_gid AND l.member_no_key = w.member_no_key " + _IMPORT_UNDO_WHERE
)


def backfill_members_report(root: Path, config: SyncConfig, *, now: datetime, run: str | None = None, since: datetime | None = None,
                            until: datetime | None = None, out: str | None = None, check_custody: bool = True) -> dict[str, Any]:
    """#268 PR-A (I2, design 2.4 and 4 U2): for one ``backfill-members`` call
    (``run``: its call id) or a sitting (``since``/``until``, at most 31
    days), write one private file in the state root with the undo list
    (customer GID + MemberNo of every customer the calls created) and the
    held list (MemberNo + code from each call's held file). Reads the ledger
    read-only (no lock, no write) and makes no Shopify or AutoCount call.
    Returns the screen view: counts, codes, keyed refs and masked MemberNos
    only. A call with no readable held file is named, never skipped."""

    _import_selector(run, since, until)
    store = ImportReport(root, check_custody=check_custody)
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    label = run if run is not None else f"{since.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}-{until.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"
    path = store.report_path(out, f"{label}-report-{stamp}.json")
    ledger_path = Path(root) / LEDGER_FILE
    if not ledger_path.is_file():
        raise dl.DirectLocalError("sync_ledger_missing")
    try:
        conn = sqlite3.connect(ledger_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        raise dl.DirectLocalError("sync_ledger_unreadable") from None
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        if conn.execute("PRAGMA user_version").fetchone()[0] not in (2, SCHEMA_VERSION):
            raise dl.DirectLocalError("sync_ledger_schema_unsupported")
        meta = conn.execute("SELECT autocount_book, store_gid, shop_domain, ref_key FROM meta WHERE id = 1").fetchone()
        if meta is None:
            raise dl.DirectLocalError("sync_ledger_not_initialised")
        check_binding(meta, config)
        voids = attach_link_voids_read_only(conn, root)  # #268 PR-B
        runs = conn.execute("SELECT run_id, started_at, finished_at FROM runs ORDER BY started_at, run_id").fetchall()
        starts = [dl.parse_created_at(row["started_at"]) for row in runs]
        spans: dict[str, tuple[str, str]] = {}
        all_spans: dict[str, tuple[str, str]] = {}
        for index, row in enumerate(runs):
            if not str(row["run_id"]).startswith(BF2_RUN_PREFIX) or starts[index] is None:
                continue
            # A call that stored no end ends where the next run starts (runs share the lock), or now.
            later = [s for s in starts[index + 1:] if s is not None and s > starts[index]]
            end = row["finished_at"] or dl.ts(later[0] if later else now)
            all_spans[row["run_id"]] = (row["started_at"], end)
            if run is None and not since <= starts[index] <= until:
                continue
            spans[row["run_id"]] = all_spans[row["run_id"]]
        if run is not None:
            calls = [run]
            if run.startswith(BF2_RUN_PREFIX) and run not in spans:
                raise dl.DirectLocalError("import_report_run_unknown")
            if run.startswith(BF2_DRY_CALL_PREFIX) and store.held(run) is None:
                raise dl.DirectLocalError("import_report_run_unknown")  # a dry call leaves no other record
        else:
            calls = sorted(spans, key=lambda call: spans[call]) + store.dry_calls(since, until)
        # PR-A G2 L3: spans include both ends (seconds), so a create in the
        # second one call ends and the next starts falls in both. Each create
        # belongs to the oldest call whose span holds it (every call is
        # walked, selected or not), and is listed only under that call.
        undo_sql = _IMPORT_UNDO_SQL_WITH_VOIDS if voids else _IMPORT_UNDO_SQL
        owner: dict[str, str] = {}
        undo: dict[str, dict[str, Any]] = {}
        selected = set(calls)
        for call in sorted(all_spans, key=lambda call: (all_spans[call], call)):
            for row in conn.execute(undo_sql, all_spans[call]):
                if row["customer_gid"] in owner:
                    continue
                owner[row["customer_gid"]] = call
                if call in selected:
                    undo[row["customer_gid"]] = {"call_id": call, "customer_gid": row["customer_gid"], "member_no": row["member_no"],
                                                 "link_code": row["link_code"], "write_created_at": row["created_at"], "voided": bool(row["voided"])}
        ref_key = meta["ref_key"]
    except sqlite3.Error:
        raise dl.DirectLocalError("sync_ledger_unreadable") from None
    finally:
        conn.close()
    held: dict[str, dict[str, str]] = {}
    missing = []
    values = {}
    for call in calls:
        value = store.held(call)
        if value is None:
            missing.append(call)
        else:
            values[call] = value
    # PR-A G2 L4: oldest first by each call's own start (applied and dry calls
    # mixed), so a later call's code for a member wins; a member on the undo
    # list is not also on the held list.
    created = {member_no_key(row["member_no"]) for row in undo.values()}
    for call in sorted(values, key=lambda call: (dl.parse_created_at(values[call]["started_at"]), call)):
        for row in values[call]["held"]:
            key = member_no_key(row["member_no"])
            if key not in created:
                held[key] = {"member_no": row["member_no"], "code": row["code"], "call_id": call, "mode": values[call]["mode"]}
    undo_rows = sorted(undo.values(), key=lambda row: (row["write_created_at"], member_no_key(row["member_no"])))
    held_rows = sorted(held.values(), key=lambda row: (member_no_key(row["member_no"]), row["member_no"]))
    store.write_report(path, {
        "schema": IMPORT_REPORT_SCHEMA, "generated_at": dl.ts(now), "selector": {"run": run, "since": dl.ts(since) if since else None,
                                                                                 "until": dl.ts(until) if until else None},
        "calls": calls, "held_files_missing": missing, "undo": undo_rows, "held": held_rows,
    })
    held_by_code: dict[str, int] = {}
    for row in held_rows:
        held_by_code[row["code"]] = held_by_code.get(row["code"], 0) + 1
    return {
        "status": "ok", "report": path.name, "calls": len(calls), "undo_count": len(undo_rows), "held_count": len(held_rows),
        "held_by_code": dict(sorted(held_by_code.items())), "held_files_missing": len(missing),
        # #268 PR-B: the customer ref is what void-import-link takes (a keyed
        # ref, never the GID); a voided create stays listed, marked.
        "undo_refs": [{"ref": _keyed_ref(ref_key, "m", member_no_key(row["member_no"])), "member_no_masked": mask_last3(row["member_no"]),
                       "customer_ref": _keyed_ref(ref_key, "c", row["customer_gid"]), **({"voided": True} if row["voided"] else {})}
                      for row in undo_rows],
        **({"voided_count": sum(1 for row in undo_rows if row["voided"])} if any(row["voided"] for row in undo_rows) else {}),
    }


# --------------------------------------------------------------------------
# #268 AC member import, PR-B (design 3.4, 4 U4 and 5, I3): void an import
# link after the owner deleted its customer
# --------------------------------------------------------------------------

def void_import_link(ledger: SyncLedger, *, shopify: Any, customer_ref: str, apply: bool) -> dict[str, Any]:
    """Void the import link whose keyed customer ref (``c-...`` from the
    undo report's screen) is ``customer_ref``, so the member counts as
    unlinked for every reader and a later pass may link or create again.
    Refused before readers-ready, for a link the import did not make, while
    a write for the member is open, and unless Shopify answers that the
    customer no longer exists (the pinned ``customer(id)`` read; a read
    failure refuses too). Dry run by default; ``apply`` writes one sidecar
    row. Never writes to Shopify or AutoCount. Output: keyed refs and a
    masked MemberNo only."""

    row = ledger.void_candidate(customer_ref)
    gid = row["customer_gid"]
    try:
        found = shopify.consent_states(gid)
    except dl.DirectLocalError:
        raise dl.DirectLocalError("link_void_customer_read_failed") from None
    if found is not None:
        raise dl.DirectLocalError("link_void_customer_exists")
    if apply:
        ledger.record_void(customer_ref, gid)
    return {"status": "ok", "mode": "apply" if apply else "dry_run", "result": "voided" if apply else "would_void",
            "customer_ref": customer_ref, "member_ref": ledger.ref("m", row["member_no_key"]), "member_no_masked": mask_last3(row["member_no"]),
            "link_code": row["code"]}


# --------------------------------------------------------------------------
# #268 row 22 (owner INT-AUT268-008, 22 Dec 2026): link one skipped pair on
# the owner's word
# --------------------------------------------------------------------------

LINK_PAIR_CODE = "owner_link_after_skip"
# #268 row 91: a link that a person or today's rule made, or whose one record a
# tool made from the other, was never a match that today's rule would ask about.
LINKED_BY_TODAYS_RULE = frozenset({LINK_PAIR_CODE, MATCH_RULE_LINK_CODE, XT_CREATED_LINK_CODE})
EARLIER_LINK_ORIGINS = frozenset({"matched", CLAIM_ORIGIN})
LINK_PAIR_SKIP_CODES = ("memberno_exists_outside_window", "created_time_missing")
LINK_UNDONE_CODE = "link_undone"
# #268 row 53: the sync's own link of a sign-up to an older member.
OLDER_MEMBER_LINK_CODE = "older_member_phone_and_name"
MEMBER_CORE_UNREADABLE = "member_core_unreadable"  # the one doubt that passes by itself
OLDER_MEMBER_RECHECK_MARK = "older_member_recheck_from"
OLDER_MEMBER_RECHECKS_PER_RUN = 20
NEAR_NUMBER_WINDOW = timedelta(days=1)
# What an undo cannot take back: the tools act on a link in their own
# systems, and the undo only removes the link from every tool's view. The two
# customer tags, and with them the member and birthday discounts, do come off:
# the tags tool reads the undo (``tags_and_discount`` in the undo's answer).
LINK_UNDO_NOT_TAKEN_BACK = ("autocount_member_type", "autocount_member_email", "shopify_birthday_month")
# #268 row 83: a decision record's number, as #117 and its child tasks write it.
OWNER_WORD_RE = re.compile(r"INT-AUT[0-9]{1,4}-[0-9]{3,4}")
# #268 row 155: why a pair that was taken apart is linked again. Codes, never free text (it could hold a person's data).
RELINK_REASONS = ("taken_apart_by_mistake", "confirmed_same_person", "other")
_REF_RE = {kind: re.compile(r"%s-[0-9a-f]{%d}" % (kind, dl.MEMBER_REF_HEX)) for kind in ("c", "m")}


def _ref_match(ledger: SyncLedger, kind: str, values: Iterable[str], ref: str) -> str | None:
    return next((value for value in values if hmac.compare_digest(ledger.ref(kind, value), ref)), None)


def case_names_match(config: SyncConfig, customer: ShopifyCustomer, member: Ac2Member, code: str | None = None) -> bool:
    """The "names partly match" the owner reads: the rule the sync itself
    used. The 2-word rule, or one equal word is enough when the older-member
    rule is on or the case is a near number."""

    rule = names_partly_match if config.older_member_link_enabled or code == NEAR_NUMBER_CODE else full_name_matches
    return rule(shopify_full_name(customer.first_name, customer.last_name), member.name)


def link_blocker(ledger: SyncLedger, claims: ClaimLinks, gid: str, member_no: str, *, same_claim_ok: bool = False,
                 after_undo: bool = False) -> str | None:
    """Why neither ``link-pair`` nor the older-member rule may link this pair
    now, or None. ``link-pair`` refuses with ``link_pair_<this>``.
    ``same_claim_ok``: a claim link of exactly this pair in the member core
    is no reason (it already says they are one person). ``after_undo`` (row
    83, the owner's yes on this very pair): a create whose link was undone
    does not hold its member against the right customer either, and a pair
    staff unlinked in the member core may be linked again (row 155)."""

    key = member_no_key(member_no)
    # The view every reader uses: an undone link no longer counts.
    if ledger.reader_link_for(gid=gid) is not None:
        return "customer_linked"
    if ledger.reader_link_for(key=key) is not None:
        return "member_linked"
    claimed = (claims.by_gid.get(gid), claims.by_key.get(key))
    if claimed != (None, None) and not (same_claim_ok and claimed == (key, gid)):
        return "claim_linked"
    if (gid, key) in claims.voided and not after_undo:
        return "unlinked_by_staff"
    if ledger.conn.execute("SELECT 1 FROM writes WHERE (customer_gid = ? OR member_no_key = ?) AND state IN ('INTENT', 'UNCERTAIN') LIMIT 1",
                           (gid, key)).fetchone() is not None:
        return "open_write"
    # A finished create holds its member for good, except for the customer it
    # was made with once the owner undid that link: only they link again.
    undone = [row["customer_gid"] for row in ledger.undone_links(gid, key) if row["member_no_key"] == key and (after_undo or row["customer_gid"] == gid)]
    if ledger.open_write_for_member(member_no, besides_done_for=undone) is not None:
        return "open_write"
    return None


def older_link_doubt(ledger: SyncLedger, customer: ShopifyCustomer, digits: str, member: Ac2Member, candidates: Iterable[Ac2Member], *,
                     claims: Callable[[], ClaimLinks | None]) -> str | None:
    """#268 row 53: None when the sync may link this pair by itself, else the
    first doubt: the two people's own data (``older_member_doubt``), then what
    the ledgers know. No automatic link while it could not be undone in every
    member tool, and none on a pair a person already decided. ``claims`` is
    read only when everything before it passes; unreadable is a doubt, never
    a stopped run."""

    doubt = older_member_doubt(customer, digits, member, candidates)
    if doubt is not None:
        return doubt
    if ledger.undo_readers_ready() is None:
        return "undo_not_ready"
    if not ledger.undo_file_takes(OLDER_MEMBER_LINK_CODE):
        return "undo_file_old"
    gid, key = customer.gid, member_no_key(member.member_no)
    if ledger.missed_match_dismissed(gid) or ledger.near_numbers_not_same(gid):
        return "dismissed"
    if ledger.undone_links(gid, key):
        return "undone"
    if ledger.voided_link(gid, key):
        return "voided"
    try:
        known = claims()
    except (dl.DirectLocalError, OSError, sqlite3.Error):
        known = None
    if known is None:
        return MEMBER_CORE_UNREADABLE
    return link_blocker(ledger, known, gid, member.member_no, same_claim_ok=True)


def link_pair(ledger: SyncLedger, config: SyncConfig, *, shopify: Any, ac2: Any, claims: ClaimLinks | None,
              customer_ref: str, member_ref: str, apply: bool, owner_word: str | None = None, reason: str | None = None) -> dict[str, Any]:
    """Link the AutoCount member ``member_ref`` and the Shopify customer
    ``customer_ref`` (keyed refs, as the missed-match email and the digest
    show them) that the sync skipped with ``memberno_exists_outside_window``
    or ``created_time_missing``. Refused unless the customer's mobile number
    is exactly the member's MemberNo (one form only in AutoCount) or, for a
    pair kept as such a case, its own mobile number, neither
    side is linked in this ledger or in the member core's active claim
    links, staff never unlinked the pair, the owner did not dismiss it and
    no write is open for either. Dry run by default; ``apply`` adds the one
    link a normal match adds (origin ``matched``) under the ledger lock and
    reads it back. Reads Shopify and AutoCount only: never writes to either,
    never changes a MemberType. Output: keyed refs, masked numbers, days.
    With ``match_rule_enabled`` the rule decides instead
    (``_link_pair_by_rule``); ``owner_word`` and ``reason`` count only then."""

    if apply and ledger.undo_readers_ready() is None:
        # Controller option A: no pair is linked while a wrong link could not
        # be undone in every member tool (the mark is set after the repin).
        raise dl.DirectLocalError("link_pair_undo_readers_not_ready")
    if not isinstance(customer_ref, str) or not _REF_RE["c"].fullmatch(customer_ref) \
            or not isinstance(member_ref, str) or not _REF_RE["m"].fullmatch(member_ref):
        raise dl.DirectLocalError("link_pair_ref_invalid")
    if claims is None:
        raise dl.DirectLocalError("link_pair_member_core_unset")  # the claim links must be checked
    if owner_word is not None and not OWNER_WORD_RE.fullmatch(owner_word):
        raise dl.DirectLocalError("link_pair_owner_word_invalid")
    if reason is not None and reason not in RELINK_REASONS:
        raise dl.DirectLocalError("link_pair_reason_invalid")
    if config.match_rule_enabled:
        desk = MatchDesk(ledger, config, shopify=shopify, ac2=ac2)
        desk.know(claims)
        return _link_pair_by_rule(desk, customer_ref=customer_ref, member_ref=member_ref, apply=apply, owner_word=owner_word, reason=reason)
    if owner_word is not None or reason is not None:
        raise dl.DirectLocalError("link_pair_owner_word_needs_match_rule")
    conn = ledger.conn
    mm = ledger._missed_matches(create=False)
    case_gids = [row[0] for row in mm.execute("SELECT customer_gid FROM cases")] if mm is not None else []
    undone_gids = [row[0] for row in conn.execute("SELECT customer_gid FROM lu.link_undos")] if ledger.undos_attached else []
    gid = _ref_match(ledger, "c", [row[0] for row in conn.execute("SELECT customer_gid FROM shopify_pending")] + case_gids + undone_gids, customer_ref)
    if gid is None:
        # A customer this ledger never registered (an older sign-up the AC2
        # side found by phone): look for it by the member's phone.
        numbers = {row[0]: row[1] for row in conn.execute("SELECT member_no_key, member_no FROM ac2_pending")}
        if mm is not None:
            numbers.update({row[0]: row[1] for row in mm.execute("SELECT member_no_key, member_no FROM cases")})
        key = _ref_match(ledger, "m", numbers, member_ref)
        if key is None:
            raise dl.DirectLocalError("link_pair_customer_unknown")
        found = [m for m in ac2.lookup(None, [numbers[key]]) if member_no_key(m.member_no) == key]
        digits = _ac2_phone(found[0]) if len(found) == 1 else None
        if digits is not None:
            gid = _ref_match(ledger, "c", [c.gid for c in shopify.find_by_phone(e164(digits))], customer_ref)
        if gid is None:
            raise dl.DirectLocalError("link_pair_customer_unknown")
    customer = shopify.customer(gid, config.birthday_month_metafield)
    if customer is None:
        raise dl.DirectLocalError("link_pair_customer_not_found")
    digits, _ = phone_member_no(customer.phone)
    if digits is None:
        raise dl.DirectLocalError("link_pair_phone_missing")
    candidates = ac2.lookup(digits, [])
    exact = list({member_no_key(r.member_no): r for r in phone_member_rows(candidates, digits)}.values())
    if len(exact) > 1:
        raise dl.DirectLocalError("link_pair_memberno_conflict")  # both number forms are MemberNos: staff fix AutoCount first
    # #268 row 70: or the named member holds the number in its mobile box; that
    # one only when the skip, the case or the undone link is about this member.
    member = next((r for r in [*exact, *(r for r in candidates if phone_member_no(r.mobile_phone)[0] == digits)]
                   if hmac.compare_digest(ledger.ref("m", member_no_key(r.member_no)), member_ref)), None)
    if member is None:
        raise dl.DirectLocalError("link_pair_member_mismatch" if exact else "link_pair_phone_not_member_no")
    key = member_no_key(member.member_no)
    shopify_row = conn.execute("SELECT state, code FROM shopify_pending WHERE customer_gid = ?", (gid,)).fetchone()
    ac2_row = conn.execute("SELECT state, code FROM ac2_pending WHERE member_no_key = ?", (key,)).fetchone()
    case = mm.execute("SELECT code, member_no_key FROM cases WHERE customer_gid = ?", (gid,)).fetchone() if mm is not None else None
    own_number = any(member_no_key(r.member_no) == key for r in exact)
    skipped = [row["code"] for row in (shopify_row if own_number else None, ac2_row) if row is not None and row["state"] == "SKIPPED"]
    if case is not None and case["member_no_key"] == key:
        skipped.append(case["code"])
    undone = ledger.undone_links(gid, key)
    if any(row["customer_gid"] != gid or row["member_no_key"] != key for row in undone):
        raise dl.DirectLocalError("link_pair_undone_pair_differs")  # an undone side is linked again only to its own partner
    if undone:
        skipped.append(LINK_UNDONE_CODE)  # a pair the owner undid: linked again only by this explicit command
    if not any(code in LINK_PAIR_SKIP_CODES or code == LINK_UNDONE_CODE for code in skipped):
        raise dl.DirectLocalError("link_pair_not_skipped")
    if ledger.missed_match_dismissed(gid):
        raise dl.DirectLocalError("link_pair_dismissed")  # the owner said: not the same person

    def refuse_if_taken() -> None:
        blocker = link_blocker(ledger, claims, gid, member.member_no)
        if blocker is not None:
            raise dl.DirectLocalError(f"link_pair_{blocker}")

    refuse_if_taken()
    signed_up = customer.registration_at or customer.created_at
    result = {
        "status": "ok", "mode": "apply" if apply else "dry_run", "result": "would_link",
        "customer_ref": customer_ref, "member_ref": member_ref, "customer_masked": customer_masked(gid),
        "member_no_masked": mask_last3(member.member_no), "skip_codes": sorted(set(skipped)),
        "signed_up_day": signed_up.astimezone(SGT).strftime("%Y-%m-%d") if signed_up else None,
        "member_created_day": member.created_at.astimezone(SGT).strftime("%Y-%m-%d") if member.created_at else None,
        "names_match": case_names_match(config, customer, member),
        # #268 row 53: why the sync did not link the pair by itself (null: it would now).
        "older_member_doubt": (older_link_doubt(ledger, customer, digits, member, candidates, claims=lambda: claims)
                               if config.older_member_link_enabled else "switch_off"),
    }
    if not apply:
        return result
    _add_hand_link(ledger, gid, member.member_no, refuse_if_taken)
    return {**result, "result": "linked"}


def _add_hand_link(ledger: SyncLedger, gid: str, member_no: str, refuse_if_taken: Callable[[], None]) -> None:
    """The one link of ``link-pair``, checked again inside the transaction
    and read back."""

    key = member_no_key(member_no)
    with ledger.tx() as tx:
        refuse_if_taken()
        try:
            if ledger.undone_links(gid, key):
                # The ledger's links keep the undone row; the pair's new link
                # goes to the undo sidecar, in this same transaction.
                tx.execute(f"INSERT INTO lu.pair_relinks({LINK_COLUMNS}) VALUES (?, ?, ?, 'matched', ?, ?)",
                           (gid, member_no, key, LINK_PAIR_CODE, dl.ts(ledger.now())))
            else:
                ledger.add_link(tx, gid, member_no, "matched", LINK_PAIR_CODE)
        except sqlite3.IntegrityError:
            raise dl.DirectLocalError("link_pair_link_conflict") from None  # e.g. a voided customer is never linked again
        stamp = dl.ts(ledger.now())
        tx.execute("UPDATE shopify_pending SET state = 'DONE', code = ?, updated_at = ? WHERE customer_gid = ?", (LINK_PAIR_CODE, stamp, gid))
        tx.execute("UPDATE ac2_pending SET state = 'DONE', code = ?, updated_at = ? WHERE member_no_key = ?", (LINK_PAIR_CODE, stamp, key))
    by_gid, by_member = ledger.reader_link_for(gid=gid), ledger.reader_link_for(key=key)
    linked = (by_gid is not None and by_member is not None and by_gid["member_no_key"] == key and by_member["customer_gid"] == gid
              and by_gid["code"] == LINK_PAIR_CODE)
    if not linked:
        raise dl.DirectLocalError("link_pair_read_back_failed")


def _find_member(desk: MatchDesk, ref: str) -> Ac2Member:
    """The AutoCount member with this ref, read now: by its number when the
    ledger's files know it, else from the whole member list."""

    ledger = desk.ledger
    numbers = {row["member_no_key"]: row["member_no"] for row in (
        *ledger.conn.execute("SELECT member_no_key, member_no FROM ac2_pending"), *ledger.conn.execute("SELECT member_no_key, member_no FROM main.links"),
        *ledger._case_rows())}
    key = _ref_match(ledger, "m", numbers, ref)
    rows = desk.ac2.lookup(None, [numbers[key]]) if key is not None else scan_all_members(desk.ac2)
    found = [m for m in rows if hmac.compare_digest(ledger.ref("m", member_no_key(m.member_no)), ref)]
    if not found:
        raise dl.DirectLocalError("link_pair_member_unknown")
    if len(found) > 1:
        raise dl.DirectLocalError("link_pair_memberno_conflict")  # two records whose numbers differ only in spaces or capitals
    if key is not None:
        return found[0]
    # The whole list has only the day of CreatedTime: the time itself comes from the record's own read.
    again = [m.created_at for m in desk.ac2.lookup(None, [found[0].member_no]) if m.member_no == found[0].member_no]
    return replace(found[0], created_at=again[0]) if again else found[0]


def _find_customer(desk: MatchDesk, ref: str, member: Ac2Member) -> ShopifyCustomer:
    """The online customer with this ref (its own, or a match question's),
    read now: known to the ledger's files, or found by the member's phone or
    email."""

    ledger = desk.ledger
    question = ledger.missed_match_case(ref)
    if question is not None and is_match_question(question["code"]):
        if question["member_no_key"] != member_no_key(member.member_no):
            raise dl.DirectLocalError("link_pair_member_mismatch")
        gid = question["customer_gid"]
    else:
        known = {row[0] for row in (*ledger.conn.execute("SELECT customer_gid FROM shopify_pending"), *ledger.conn.execute("SELECT customer_gid FROM main.links"))}
        gid = (_ref_match(ledger, "c", known | {row["customer_gid"] for row in ledger._case_rows()}, ref)
               or _ref_match(ledger, "c", [c.gid for c in desk.customers_for(member)], ref))
    if gid is None:
        raise dl.DirectLocalError("link_pair_customer_unknown")
    customer = desk.shopify.customer(gid, desk.config.birthday_month_metafield)
    if customer is None:
        raise dl.DirectLocalError("link_pair_customer_not_found")
    return customer


def _link_pair_by_rule(desk: MatchDesk, *, customer_ref: str, member_ref: str, apply: bool, owner_word: str | None, reason: str | None) -> dict[str, Any]:
    """#268 row 83: ``link-pair`` with the matching rule on. A pair links on
    the owner's yes only: to an open question about this very pair, or a
    recorded word (``owner_word``, a decision record's number). A pair that
    was undone, unlinked in the member core or called NOT SAME takes a new
    word; the unlinked one also a reason that is kept (row 155), and the
    member core then follows the new link and looks at the held orders again.
    Refused when the rule keeps the two apart on their data as it is now,
    when the shop record is not an active member, and when either side has a
    link (undo that first). The link the pair has already is no change, and
    one that does not count since staff unlinked the pair is undone first."""

    ledger = desk.ledger
    member = _find_member(desk, member_ref)
    customer = _find_customer(desk, customer_ref, member)
    gid, key = customer.gid, member_no_key(member.member_no)
    now_linked = ledger.reader_link_for(gid=gid)
    linked = now_linked is not None and now_linked["member_no_key"] == key
    pair = desk.compare(customer, member)
    questions = [row["code"] for row in ledger.open_cases(gid=gid, key=key) if row["code"] in LINK_PAIR_SKIP_CODES or is_match_question(row["code"])]
    why, since = desk.answered.get((gid, key), (None, None))

    def refuse_if_taken() -> None:
        # A claim the member core still holds on a pair that was taken apart here is no reason to keep it apart.
        blocker = link_blocker(ledger, desk.claims, gid, member.member_no, same_claim_ok=why is not None, after_undo=True)
        if blocker is not None:
            raise dl.DirectLocalError(f"link_pair_{blocker}")

    if linked:
        if (gid, key) not in {link.pair for link in desk.links_in_use()}:
            raise dl.DirectLocalError("link_pair_undo_first")
    else:
        refuse_if_taken()
        if pair is None:
            raise dl.DirectLocalError("link_pair_not_the_same_person")
        if pair.code == member_match.RECORD_NOT_ACTIVE:
            raise dl.DirectLocalError("link_pair_record_not_active")
        if owner_word is not None:
            ledger.check_owner_word(gid, key, owner_word, since=since)
        elif why is not None:
            raise dl.DirectLocalError("link_pair_needs_new_owner_word")
        elif not questions:
            raise dl.DirectLocalError("link_pair_no_question_or_word")
        if reason is None and (gid, key) in desk.claims.voided:
            raise dl.DirectLocalError("link_pair_reason_needed")
        if reason is not None and why is None:
            raise dl.DirectLocalError("link_pair_reason_not_needed")
    signed_up = customer.registration_at or customer.created_at
    result = {
        "status": "ok", "mode": "apply" if apply else "dry_run", "result": "already_linked" if linked else "would_link",
        "customer_ref": customer_ref, "member_ref": member_ref, "customer_masked": customer_masked(gid),
        "member_no_masked": member_no_masked(member.member_no), "open_questions": sorted(questions), "answered_before": why, "owner_word": owner_word,
        "reason": reason,
        "signed_up_day": signed_up.astimezone(SGT).strftime("%Y-%m-%d") if signed_up else None,
        "member_created_day": member.created_at.astimezone(SGT).strftime("%Y-%m-%d") if member.created_at else None,
        # What the rule says on the two records alone: null when they are kept apart.
        "rule": None if pair is None else {"result": pair.result, "code": pair.code, "email": pair.email, "mobile": pair.mobile, "name": pair.name},
    }
    if linked or not apply:
        return result
    if owner_word is not None:
        ledger.record_owner_word(gid, key, owner_word, since=since, reason=reason)
    _add_hand_link(ledger, gid, member.member_no, refuse_if_taken)
    return {**result, "result": "linked"}


def match_look(ledger: SyncLedger, config: SyncConfig, *, shopify: Any, ac2: Any, claims: ClaimLinks | None, last3: str) -> dict[str, Any]:
    """#268 row 86: the refs ``link-pair`` needs for a pair no run has seen:
    every AutoCount member whose number ends in these 3 characters and has no
    link, with what the rule says about each online customer it may be.
    Reads only; keyed refs and masked numbers."""

    if claims is None:
        raise dl.DirectLocalError("link_pair_member_core_unset")
    if not isinstance(last3, str) or not re.fullmatch(r"[0-9A-Za-z]{3}", last3):
        raise dl.DirectLocalError("links_last3_invalid")
    desk = MatchDesk(ledger, config, shopify=shopify, ac2=ac2)
    desk.know(claims)
    found = []
    for member in scan_all_members(ac2):
        key = member_no_key(member.member_no)
        if not member.member_no.strip().upper().endswith(last3.upper()) or ledger.reader_link_for(key=key) is not None \
                or key in claims.by_key and (claims.by_key[key], key) not in desk.answered:
            continue
        look = desk.look_member(member)
        found.append({"member_ref": ledger.ref("m", key), "member_no_masked": member_no_masked(member.member_no), "customers": [
            {"customer_ref": ledger.ref("c", a.customer), "customer_masked": customer_masked(a.customer), "rule": a.result, "code": a.code,
             "email": a.email, "mobile": a.mobile, "name": a.name} for a in look.answers]})
    return {"status": "ok", "members": found}


def undo_link_pair(ledger: SyncLedger, *, claims: ClaimLinks | None, customer_ref: str, member_ref: str, apply: bool) -> dict[str, Any]:
    """Undo one link of any kind (#268 row 60: a match by time, by name or by
    the first-link pass, a create, a hand link, the older-member rule): one
    undo record, after which every reader treats both sides as unlinked and
    the sync keeps both held (only another ``link-pair`` links them again).
    Dry run by default and at any time; ``apply`` only after the undo
    readers-ready mark, under the ledger lock, read back. The tags tool takes
    the customer's member tags off at its next run, and the discount with
    them, unless the member core claims another member for the customer. An
    AutoCount change is not taken back: it is listed for a hand check."""

    if not isinstance(customer_ref, str) or not _REF_RE["c"].fullmatch(customer_ref) \
            or not isinstance(member_ref, str) or not _REF_RE["m"].fullmatch(member_ref):
        raise dl.DirectLocalError("link_pair_ref_invalid")
    if claims is None:
        raise dl.DirectLocalError("link_pair_member_core_unset")
    if apply and ledger.undo_readers_ready() is None:
        raise dl.DirectLocalError("link_pair_undo_readers_not_ready")
    conn = ledger.conn

    def find() -> tuple[Mapping[str, Any], str]:
        rows = ledger.reader_links_with_source()
        row = next((r for r in rows if hmac.compare_digest(ledger.ref("c", r["customer_gid"]), customer_ref)), None)
        if row is None:
            raise dl.DirectLocalError("link_pair_undo_link_unknown")  # no link (or already undone) for this customer
        if not hmac.compare_digest(ledger.ref("m", row["member_no_key"]), member_ref):
            raise dl.DirectLocalError("link_pair_member_mismatch")
        if ledger.undos_attached and not ledger.undo_file_takes(row["code"]):
            raise dl.DirectLocalError("link_pair_undo_file_old")  # made by a copy that undid only hand and older-member links
        if conn.execute("SELECT 1 FROM writes WHERE (customer_gid = ? OR member_no_key = ?) AND state IN ('INTENT', 'UNCERTAIN') LIMIT 1",
                        (row["customer_gid"], row["member_no_key"])).fetchone() is not None:
            raise dl.DirectLocalError("link_pair_open_write")
        return row, row["link_source"]

    row, source = find()
    gid, key = row["customer_gid"], row["member_no_key"]
    writes = int(conn.execute("SELECT COUNT(*) FROM writes WHERE (customer_gid = ? OR member_no_key = ?) AND created_at >= ?",
                              (gid, key, row["created_at"])).fetchone()[0])
    result = {
        "status": "ok", "mode": "apply" if apply else "dry_run", "result": "would_undo",
        "customer_ref": customer_ref, "member_ref": member_ref, "customer_masked": customer_masked(gid),
        "member_no_masked": mask_last3(row["member_no"]), "linked_day": _sgt_day(row["created_at"]),
        "link_code": row["code"], "link_origin": row["origin"],
        "tags_and_discount": "kept_by_member_core_claim" if claims.by_gid.get(gid) not in (None, key) else "come_off_at_next_tags_run",
        "not_taken_back": list(LINK_UNDO_NOT_TAKEN_BACK),
        "seen": {"member_core_claim": claims.by_gid.get(gid) is not None or claims.by_key.get(key) is not None,
                 "sync_writes_since_link": writes},
    }
    if not apply:
        return result
    with ledger.tx() as tx:
        row, source = find()
        tx.execute("INSERT INTO lu.link_undos(undo_id, customer_gid, member_no, member_no_key, link_source, link_code, link_created_at, created_at) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (f"undo-{uuid.uuid4().hex}", gid, row["member_no"], key, source, row["code"], row["created_at"], dl.ts(ledger.now())))
    if ledger.reader_link_for(gid=gid) is not None or ledger.reader_link_for(key=key) is not None:
        raise dl.DirectLocalError("link_pair_read_back_failed")
    return {**result, "result": "undone"}


# --------------------------------------------------------------------------
# #268 row 55: an import sitting (xb_member_import_sitting) with the live tools held
# --------------------------------------------------------------------------

# The member core's and the tags tool's lock file, and the tags tool's ledger and name, as those
# tools define them (not imported: they import this module; a test pins them).
MEMBER_CORE_LOCK_FILE = "member_benefits.lock"
MEMBER_TAGS_LEDGER_FILE = "member_tags.sqlite3"
MEMBER_TAGS_LOCK_FILE = "member_tags.lock"
MEMBER_TAGS_TOOL = "xb268_member_tags"


def refuse_backfill_members(config: SyncConfig, *, apply: bool, max_creates: int) -> None:
    """#155 BF2a: every refusal of an import call before any login, read or lock."""

    if apply and not config.backfill_members_enabled:
        raise dl.DirectLocalError("backfill_members_disabled")
    if apply and not config.shopify_create_enabled:
        raise dl.DirectLocalError("shopify_create_disabled")
    if not 1 <= max_creates <= config.backfill_members_call_cap:
        raise dl.DirectLocalError("backfill_members_max_invalid")
    if apply and config.autocount_book == LIVE_BOOK and config.import_refused_email_domains is None:
        raise dl.DirectLocalError("import_refused_email_domains_unset")  # #268 PR-A (H5)


def run_backfill_members(config: SyncConfig, ledger: SyncLedger, *, apply: bool, max_creates: int,
                         sitting_stop: Callable[[], str | None] | None = None) -> dict[str, Any]:
    """One import call with the real Shopify and AutoCount clients."""

    claims = load_claim_links(config)
    engine = build_real_engine(config, ledger, environ=os.environ)
    if not apply:
        engine.shopify.create_enabled = False  # a dry run never writes to Shopify
    engine.bf2_sitting_stop = sitting_stop
    return engine.backfill_members(apply=apply, max_creates=max_creates, claims=claims)


def _emit_now(value: Mapping[str, Any]) -> None:
    """A sitting's line at once, also when the output goes to a file."""

    _emit(value)
    sys.stdout.flush()


def sitting_creates(root: Path, since: str) -> int:
    """The customers an import sitting made: the ledger's Shopify creates from ``since`` on, also
    of a call that never gave its answer (the same creates as the report's undo list)."""

    try:
        conn = sqlite3.connect((Path(root) / LEDGER_FILE).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM writes WHERE direction = 'ac2_to_shopify' AND created_at >= ? AND ((state = 'DONE' AND code = 'created') "
                "OR (state = 'RESOLVED' AND code = 'uncertain_write_found'))", (since,)).fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        raise dl.DirectLocalError("sync_ledger_unreadable") from None


def import_sitting_command(config: SyncConfig, command: str, *, apply: bool, max_creates: int, total: int | None, minutes: int, check_minutes: int) -> int:
    """``import-sitting``, ``import-sitting-status`` and ``import-sitting-end``."""

    import xb_member_import_sitting as sitting

    if command == "import-sitting":
        refuse_backfill_members(config, apply=apply, max_creates=max_creates)
        if total is not None and total < 1:
            raise dl.DirectLocalError("import_sitting_total_invalid")
        if not 1 <= minutes <= sitting.MAX_MINUTES or not 1 <= check_minutes <= sitting.MAX_CHECK_MINUTES:
            raise dl.DirectLocalError("import_sitting_minutes_invalid")
        if config.member_core_state_root is None or config.member_tags_state_root is None:
            raise dl.DirectLocalError("import_sitting_tool_roots_unset")
    root = dl.validate_state_root(config.state_root)
    dl.verify_private_state(root)
    if command == "import-sitting-status":
        def stopped(folder: str | None) -> bool | None:
            return None if folder is None else (dl.validate_state_root(folder) / STOP_FILE).exists()  # both tools' stop file has this name too

        status = sitting.sitting_status(root)
        record = status["sitting"]
        if record is not None and record["mode"] == "apply" and record["held_from"] is not None and record["phase"] != sitting.PHASE_ENDED:
            try:  # a crash in a call left the number behind
                record["created"] = sitting_creates(root, record["held_from"])
            except dl.DirectLocalError:
                record["created"] = None  # unknown; the hold must still be shown
        _emit({**status, "import_stop_file": import_stop_requested(root),
               "member_core_stop_file": stopped(config.member_core_state_root), "member_tags_stop_file": stopped(config.member_tags_state_root)})
        return 0
    if command == "import-sitting-end":
        _emit(sitting.request_end(root))
        return 0
    if import_stop_requested(root):
        raise dl.DirectLocalError("import_stop_file_present")  # a person's stop: removed by a person, before the sitting
    binding = (config.autocount_book, config.shopify.store_gid, config.shopify.shop_domain)
    tools = []
    for name, folder, ledger_file, tool, lock_file in (
            ("member_tags", config.member_tags_state_root, MEMBER_TAGS_LEDGER_FILE, MEMBER_TAGS_TOOL, MEMBER_TAGS_LOCK_FILE),
            ("member_core", config.member_core_state_root, MEMBER_CORE_LEDGER_FILE, MEMBER_CORE_TOOL, MEMBER_CORE_LOCK_FILE)):
        tool_root = dl.validate_state_root(folder)
        dl.verify_private_state(tool_root)
        held = sitting.HeldTool(name, tool_root, ledger_file, tool, lock_file)
        held.check(binding)
        tools.append(held)
    _state_root(config)  # makes the claims folder, as every other command that opens the ledger

    def run_call(ledger: SyncLedger, remaining: int | None, stop_reason: Callable[[], str | None]) -> dict[str, Any]:
        most = max_creates if remaining is None else min(max_creates, remaining)
        return run_backfill_members(config, ledger, apply=apply, max_creates=most, sitting_stop=stop_reason)

    return sitting.ImportSitting(
        root, tools, open_ledger=lambda: SyncLedger(root), run_call=run_call, emit=_emit_now,
        stop_requested=lambda: import_stop_requested(root), operator_stops=BF2_OPERATOR_STOPS,
        count_created=lambda since: sitting_creates(root, since),
    ).run(mode="apply" if apply else "dry_run", minutes=minutes, check_minutes=check_minutes, total=total)


def _report_time(value: str | None) -> datetime | None:
    """A ``--since`` / ``--until`` value: ``YYYY-MM-DDTHH:MM:SSZ`` (UTC) only."""

    if value is None:
        return None
    parsed = dl.parse_created_at(value) if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value) else None
    if parsed is None:
        raise dl.DirectLocalError("import_report_selector_invalid")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="#155 phase 1 two-way member create sync")
    parser.add_argument("command", choices=("check-config", "init", "run", "status", "check-credential", "initial-link", "digest", "probe",
                                            "backfill-registrations", "coverage", "backfill-members", "backfill-members-report",
                                            "link-void-readers-ready", "void-import-link", "missed-matches", "dismiss-missed-match",
                                            "links", "linked-pairs", "looked-at", "link-pair", "match-look", "match-everybody", "link-undo-readers-ready", "member-number-count",
                                            "import-sitting", "import-sitting-status", "import-sitting-end"))
    parser.add_argument("--config", required=True)
    parser.add_argument("--apply", action="store_true", help="initial-link (needs initial_link_enabled), backfill-registrations (needs "
                        "backfill_registrations_enabled), backfill-members and import-sitting (need backfill_members_enabled and "
                        "shopify_create_enabled), link-void-readers-ready, void-import-link, dismiss-missed-match, looked-at, link-pair (also "
                        "with --undo; both need link-undo-readers-ready first) or link-undo-readers-ready: write; default is a dry run")
    parser.add_argument("--direction", default="both", choices=("both", "shopify_to_ac2", "ac2_to_shopify"))
    parser.add_argument("--hours", type=int, default=24, help="digest only: the last N hours of runs (1-720)")
    parser.add_argument("--max", type=int, default=1, dest="max_creates",
                        help="backfill-registrations / backfill-members / import-sitting only: members or customers created in one call "
                             "(1 to max_writes_per_run)")
    # #268 row 55: import-sitting only.
    parser.add_argument("--total", type=int, help="import-sitting: customers created in the whole sitting (default: until the pass is complete "
                        "or the hour cap)")
    parser.add_argument("--minutes", type=int, default=120, help="import-sitting: the calls end after this many minutes (1-240)")
    parser.add_argument("--check-minutes", type=int, default=60, help="import-sitting: how long the tools stay held for the checks (1-120)")
    # #268 PR-A (I2): backfill-members-report only.
    parser.add_argument("--run", help="backfill-members-report: one call's id (bf2-... or bf2dry-..., printed by backfill-members)")
    parser.add_argument("--since", help="backfill-members-report: a sitting's start, YYYY-MM-DDTHH:MM:SSZ (with --until; at most 31 days)")
    parser.add_argument("--until", help="backfill-members-report: a sitting's end, YYYY-MM-DDTHH:MM:SSZ")
    # #268 rows 22 and 23: the keyed member ref (m-...) of link-pair.
    parser.add_argument("--member-ref", help="link-pair: the AutoCount member's keyed ref (m-..., from the missed-match email or links); "
                        "looked-at: from linked-pairs")
    parser.add_argument("--every-customer", action="store_true", help="looked-at: every online customer that coverage shows to look at now")
    parser.add_argument("--owner-word", help="link-pair (with match_rule_enabled): the decision record that names this pair, INT-AUT...-...")
    parser.add_argument("--reason", choices=RELINK_REASONS, help="link-pair (with match_rule_enabled): why a pair that was taken apart is linked again; kept")
    parser.add_argument("--last3", help="links: only links whose member number or Shopify customer ID ends in these 3 characters; "
                        "match-look: the members to look at, by the last 3 characters of their number")
    parser.add_argument("--max-links", type=int, default=LOOK_MAX_LINKS, help="match-everybody: with more sure pairs than this nothing is written "
                        f"(1 to 1000; default {LOOK_MAX_LINKS}, as every morning)")
    parser.add_argument("--undo", action="store_true", help="link-pair: undo the link of this pair instead, however it was made (dry run unless --apply)")
    parser.add_argument("--out", help="backfill-members-report: the report's file name inside the state root's import_reports folder (never a path or stdout)")
    # #268 PR-B (I3).
    parser.add_argument("--customer-ref", help="void-import-link: the c-... ref of one created customer, from backfill-members-report's screen; "
                        "dismiss-missed-match and link-pair: the case's ref (c-..., from the missed-match email); link-pair --undo: from links; "
                        "looked-at: from linked-pairs, or (without --member-ref) from coverage")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.command == "check-config":
            _emit({"status": "ok", **config.summary()})
            return 0
        if args.command == "check-credential":
            if config.ac2_credential_target is None:
                raise dl.DirectLocalError("ac2_credential_target_unconfigured")
            credential = load_ac2_credential(config.ac2_credential_target, refused_user_ids=config.ac2_refused_user_ids)
            _emit({"status": "ok", "user_id": mask_last3(credential.user_id), "secret_present": True})
            return 0
        if args.command == "digest":
            # Read-only: no lock, no migration, no login (go-live S7).
            if not 1 <= args.hours <= DIGEST_MAX_HOURS:
                raise dl.DirectLocalError("digest_hours_invalid")
            root = dl.validate_state_root(config.state_root)
            dl.verify_private_state(root)
            _emit(ledger_digest(root, hours=args.hours, now=dl.utc_now(), config=config))
            return 0
        if args.command == "probe":
            # #155 P2: Shopify read only; the ledger read-only with no lock
            # (as digest); never AutoCount. It may start \XB\XB-MemberSync.
            import xb_member_sync_probe as probe

            root = dl.validate_state_root(config.state_root)
            dl.verify_private_state(root)
            result = probe.run_probe(config, root, environ=os.environ)
            _emit(result)
            return 3 if result["decision"] == "wake_failed" else 0  # 3: an operator must look
        if args.command == "backfill-members-report":
            # #268 PR-A (I2): the ledger read-only (no lock, no write), no
            # login; one private file in the state root; counts on screen.
            root = dl.validate_state_root(config.state_root)
            dl.verify_private_state(root)
            _emit(backfill_members_report(root, config, now=dl.utc_now(), run=args.run, since=_report_time(args.since),
                                          until=_report_time(args.until), out=args.out))
            return 0
        if args.command == "missed-matches":
            # #268 row 23: read-only, as digest (no lock, no migration, no login).
            root = dl.validate_state_root(config.state_root)
            dl.verify_private_state(root)
            _emit(missed_matches_report(root, config))
            return 0
        if args.command == "links":
            # Read-only, as missed-matches: the two codes of any link, for link-pair --undo.
            root = dl.validate_state_root(config.state_root)
            dl.verify_private_state(root)
            _emit(list_links(root, config, last3=args.last3))
            return 0
        if args.command == "linked-pairs":
            # #268 row 185: read-only, as missed-matches (no lock, no login).
            root = dl.validate_state_root(config.state_root)
            dl.verify_private_state(root)
            _emit(linked_pairs_report(root, config, claims=load_claim_links(config)))
            return 0
        if args.command == "member-number-count":
            # #268 row 44: the ledgers read-only, one AutoCount read
            # (sync-member-scan), no Shopify; counts on screen.
            root = dl.validate_state_root(config.state_root)
            dl.verify_private_state(root)
            claims = load_claim_links(config)
            linked = linked_member_keys(root, config, claims)
            members = scan_all_members(build_ac2_client(config, root, environ=os.environ))
            _emit({"status": "ok", "autocount_book": config.autocount_book,
                   "member_core_ledger": "read" if claims is not None else "not_configured",
                   **member_number_count(members, linked, config.shopify_create_member_types,
                                         dl.utc_now().astimezone(SGT).strftime("%Y-%m-%d"))})
            return 0
        if args.command.startswith("import-sitting"):
            return import_sitting_command(config, args.command, apply=args.apply, max_creates=args.max_creates, total=args.total,
                                          minutes=args.minutes, check_minutes=args.check_minutes)
        link_pair_claims: ClaimLinks | None = None
        if args.command == "link-pair":
            # #268 row 22: every refusal it can make without the ledger
            # before any login or lock.
            if not isinstance(args.customer_ref, str) or not _REF_RE["c"].fullmatch(args.customer_ref) \
                    or not isinstance(args.member_ref, str) or not _REF_RE["m"].fullmatch(args.member_ref):
                raise dl.DirectLocalError("link_pair_ref_invalid")
        if args.command == "match-everybody":
            if args.apply and not config.match_rule_enabled:
                raise dl.DirectLocalError("match_rule_disabled")
            if not 1 <= args.max_links <= 1000:
                raise dl.DirectLocalError("match_everybody_max_invalid")
        if args.command in ("link-pair", "match-look"):
            link_pair_claims = load_claim_links(config)
            if link_pair_claims is None:
                raise dl.DirectLocalError("link_pair_member_core_unset")
        if args.command == "initial-link" and args.apply and not config.initial_link_enabled:
            raise dl.DirectLocalError("initial_link_disabled")  # before any login or read
        if args.command == "coverage":
            # #155 BF1: read-only everywhere, as digest (no lock, no migration,
            # no AutoCount session); Shopify reads only.
            root = dl.validate_state_root(config.state_root)
            dl.verify_private_state(root)
            claims = load_claim_links(config)
            _emit(coverage_report(root, config, shopify=build_read_only_shopify(config, root, environ=os.environ), claims=claims))
            return 0
        if args.command == "backfill-registrations":
            # #155 BF1: both refusals before any login, read or lock.
            if args.apply and not config.backfill_registrations_enabled:
                raise dl.DirectLocalError("backfill_registrations_disabled")
            if not 1 <= args.max_creates <= config.max_writes_per_run:
                raise dl.DirectLocalError("backfill_max_invalid")
        if args.command == "backfill-members":
            refuse_backfill_members(config, apply=args.apply, max_creates=args.max_creates)
            if args.apply and config.autocount_book == LIVE_BOOK:
                # #268 row 55: on the live book customers are only made with the live tools held.
                raise dl.DirectLocalError("import_sitting_required")
        root = _state_root(config)
        ledger = SyncLedger(root)
        try:
            if args.command == "init":
                _emit(ledger.init_meta(autocount_book=config.autocount_book, store_gid=config.shopify.store_gid, shop_domain=config.shopify.shop_domain))
            elif args.command == "status":
                check_binding(ledger.meta(), config)  # go-live L4
                counts = {name: ledger.conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in ("writes", "ac2_pending", "shopify_pending")}
                # The links in use, as digest counts them: a voided or undone link stays as a row and is no link.
                counts["links"] = ledger.conn.execute(f"SELECT COUNT(*) FROM ({ledger.reader_links_sql()})").fetchone()[0]
                voids, undos = ledger.void_counts(), ledger.undo_counts()  # each only when its sidecar exists
                _emit({"status": "ok", "counts": counts, "uncertain_writes": ledger.conn.execute("SELECT COUNT(*) FROM writes WHERE state = 'UNCERTAIN'").fetchone()[0],
                       **({"link_voids": voids} if voids is not None else {}),
                       **({"link_undos": undos} if undos is not None else {})})
            elif args.command == "link-void-readers-ready":
                # #268 PR-B: the VM step once the live sync, its summary, the
                # tags tool and the member core run this code. No login.
                check_binding(ledger.meta(), config)
                ready = ledger.readers_ready()
                if args.apply:
                    _emit(ledger.mark_readers_ready())
                else:
                    _emit({"status": "ok", "mode": "dry_run", "readers_ready": ready is not None})
            elif args.command == "void-import-link":
                # #268 PR-B (I3): every ledger refusal before the Shopify login.
                check_binding(ledger.meta(), config)
                ledger.void_candidate(args.customer_ref)
                _emit(void_import_link(ledger, shopify=build_read_only_shopify(config, root, environ=os.environ),
                                       customer_ref=args.customer_ref, apply=args.apply))
            elif args.command == "dismiss-missed-match":
                # #268 row 23: the owner's "not the same person". No login.
                check_binding(ledger.meta(), config)
                _emit(ledger.dismiss_missed_match(args.customer_ref, apply=args.apply))
            elif args.command == "looked-at":
                # #268 row 185: this PC's own file only; for a pair no login.
                check_binding(ledger.meta(), config)
                if args.member_ref is None and (args.customer_ref is not None or args.every_customer):
                    # Row 145: a customer of the count, which is made again for it (Shopify reads only).
                    _emit(look_at_customers(ledger, config, shopify=build_read_only_shopify(config, root, environ=os.environ), claims=load_claim_links(config),
                                            apply=args.apply, customer_ref=args.customer_ref, every=args.every_customer))
                else:
                    _emit(ledger.look_at_pair(customer_ref=args.customer_ref, member_ref=args.member_ref, apply=args.apply))
            elif args.command == "link-undo-readers-ready":
                # #268 row 22 undo: the VM step once every member tool runs
                # this code (the sync, its summary, the tags tool, the member
                # core, the probe). No login.
                check_binding(ledger.meta(), config)
                ready = ledger.undo_readers_ready()
                if args.apply:
                    _emit(ledger.mark_undo_readers_ready())
                else:
                    _emit({"status": "ok", "mode": "dry_run", "readers_ready": ready is not None})
            elif args.command == "link-pair" and args.undo:
                # #268 row 22 undo: the ledger only, no login.
                check_binding(ledger.meta(), config)
                _emit(undo_link_pair(ledger, claims=link_pair_claims, customer_ref=args.customer_ref, member_ref=args.member_ref,
                                     apply=args.apply))
            elif args.command == "link-pair":
                # #268 row 22: Shopify and AutoCount reads only (never a write to either).
                check_binding(ledger.meta(), config)
                if args.apply and ledger.undo_readers_ready() is None:
                    raise dl.DirectLocalError("link_pair_undo_readers_not_ready")  # before any login
                engine = build_real_engine(config, ledger, environ=os.environ)
                engine.shopify.create_enabled = False
                _emit(link_pair(ledger, config, shopify=engine.shopify, ac2=engine.ac2, claims=link_pair_claims,
                                customer_ref=args.customer_ref, member_ref=args.member_ref, apply=args.apply, owner_word=args.owner_word,
                                reason=args.reason))
            elif args.command == "match-look":
                # #268 row 86: Shopify and AutoCount reads only.
                check_binding(ledger.meta(), config)
                engine = build_real_engine(config, ledger, environ=os.environ)
                engine.shopify.create_enabled = False
                _emit(match_look(ledger, config, shopify=engine.shopify, ac2=engine.ac2, claims=link_pair_claims, last3=args.last3))
            elif args.command == "match-everybody":
                # #268 row 84: Shopify and AutoCount reads only; links and questions in this PC's own ledger.
                check_binding(ledger.meta(), config)
                engine = build_real_engine(config, ledger, environ=os.environ)
                engine.shopify.create_enabled = False
                result = engine.everybody.by_hand(apply=args.apply, max_links=args.max_links, report=ImportReport(root))
                _emit(result)
                if result["result"] == "too_many_links" or result["alerts"]:
                    return 3
            elif args.command == "initial-link":
                result = build_real_engine(config, ledger, environ=os.environ).initial_link(apply=args.apply)
                _emit(result)
                if result["alerts"]:
                    return 3
            elif args.command == "backfill-registrations":
                claims = load_claim_links(config)
                engine = build_real_engine(config, ledger, environ=os.environ)
                engine.shopify.create_enabled = False  # the backfill never writes to Shopify
                result = engine.backfill_registrations(apply=args.apply, max_creates=args.max_creates, claims=claims)
                _emit(result)
                if result["stopped"] in ("backfill_create_not_written", "backfill_create_uncertain", "backfill_read_incomplete"):
                    return 3  # an operator must look before the next call
            elif args.command == "backfill-members":
                result = run_backfill_members(config, ledger, apply=args.apply, max_creates=args.max_creates)
                _emit(result)
                if result["stopped"] in BF2_OPERATOR_STOPS:
                    return 3  # an operator must look before the next call
            else:
                result = build_real_engine(config, ledger, environ=os.environ).run(direction=args.direction)
                _emit(result)
                if result["alerts"]:
                    return 3  # completed, but an operator must look (summary.alerts)
        finally:
            ledger.close()
        return 0
    except dl.DirectLocalError as exc:
        _emit({"status": "refused", "code": exc.code})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
