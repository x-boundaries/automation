# Member Sync Phase 1: Two-Way Create (#155)

**Cancelled (owner, 22 Nov 2026):** AutoCount -> Shopify creates (S6) and the backfill of AutoCount members to Shopify (BF2) will not go live. The sync stays one way, Shopify -> AutoCount; this code stays in the repository, switched off (`shopify_create_enabled` and `backfill_members_enabled` false, no `write_customers` scope). The S6 and BF2 text below is kept as the record of what was built.

**Status (27 Dec 2026):** live on the AutoCount server, one way (Shopify -> AutoCount), every 15 minutes
from a pinned clone at `aa6c4ed` (since 26 Dec 2026).

- **On:** links, `GUEST` creates in AutoCount (capped per run) and the error alert emails (since 8 Dec
  2026).
- **Off:** the daily summary, and creates in Shopify (cancelled, above).
- **On since 23 Dec 2026:** the 1-day link window (steps W1 and W2; the W3 watch is still open), the
  missed-match email and `link-pair`.
- **On since 26 Dec 2026:** member numbers typed with a `+` or spaces count as the same number.
- **On the server, switched off:** older members that link by themselves
  (`older_member_link_enabled`), the almost-the-same number check (`near_number_check_enabled`) and
  the matching rule (`match_rule_enabled`).
- **Needs the undo mark (step O4):** `link-pair --apply`, and undoing a link (`--undo --apply`).
- **History:** built from October 2026 and proven on the test book (owner UAT, 23-24 October 2026). In
  the code every write switch is off by default, and so are ChangeLog reads (`changelog_xml_column`
  null); turning one on, any AutoCount login and any scheduling each need their own owner approval.

Go-live enablement (29 October 2026, Owner
SCOPE-CONFIRMED on #155): the production book `AED_XBOUNDARIES` is admitted
for this sync only (see "Go-live (production)" below); nothing in this
repository turns it on. Every live step needs its own Owner OK. (#268 adds
one more admission in the same book guard: the one-off member type move's own
`type-move-*` operations with profile `type_move_p1`, through its own entry
point; this sync's operations and profile are unchanged. See
`member_type_move_runbook.md`.)

Code: `directlocal/xb_member_sync.py` (engine, ledger, Shopify client,
credential loader, CLI), the `sync-lookup` / `sync-changelog` operations and
the `sync_p1` write-once profile in `scripts/ac2_directlocal_member_bridge.ps1`,
and the `sync_p1` member create in `scripts/ac2_member_sync_member.ps1` (the
pinned gateway adapter `scripts/ac2_member_gateway_autocount_adapter.ps1` is
unchanged; the new script reuses its helpers). #155 P2: the sign-up probe
`directlocal/xb_member_sync_probe.py` (CLI `probe`), see "Immediate create
(after S5)".
Tests: `tests/test_member_sync.py`, `tests/test_member_sync_bridge_ps.py`.

## What phase 1 does

| Direction | Trigger | Result |
|---|---|---|
| Shopify -> AC2 | A customer tagged `member-mg` whose registration instant (`membership.start_date` metafield `createdAt`) is at or after `shopify_cutover_utc` | A link to the member staff create by hand; only if none matches by the next-morning cutoff, an AC2 member created by the sync (with an alert) |
| AC2 -> Shopify | A `dbo.ChangeLog` insert (`TableName = 'Member'`, `ChangeType = 'I'`) after the stored `ID` watermark, for example a member created at the till | A Shopify customer, or a link to an existing one |

Both directions write the mapping (Shopify customer GID <-> MemberNo, each
unique) to the sync ledger. That mapping is the loop prevention: an AC2
insert for a mapped MemberNo, or for a MemberNo with an open write, is never
sent to Shopify (run count `ac2_insert_linked_or_own_write`; round 10
rename of `ac2_insert_own_or_linked`, same behaviour); a mapped customer is
never sent to AC2.

### Shopify -> AC2: staff first, deferred create (Owner, 22 Oct 2026)

Shop staff key members in AC2 by hand, on the spot (round 7: the till picks
them up after about 15 minutes), and choose Member or Guest themselves.
Online and in-shop customers use the same sign-up form, so the sync cannot
tell them apart. Staff typing of names is unreliable, so the link does not
use the name (round 7). Therefore:

0. **Existing customers first (round 7c).** Before any of this, the
   one-off initial link (below) links every Shopify customer made before the
   cutover to the AC2 member whose MemberNo is their phone. Until an applied
   initial link has completed a full pass, Shopify -> AC2 reads no sign-ups
   and makes no link or create (alert `initial_link_not_complete`). The run's
   start-up housekeeping still runs before that check: crashed `INTENT` rows
   become `UNCERTAIN` and earlier unclear writes are looked up (none can
   exist on a fresh ledger before the hold opens).
1. **Link first.** A new sign-up is not created in AC2 straight away. Every
   run looks it up again (it stays a pending customer); no link writes to
   AC2. Email never links.
   - **MemberNo + created time (round 7, 7c).** The AC2 member whose
     MemberNo is exactly the sign-up's phone (`phone_member_no`: `65` + 8
     digits for a Singapore number, or round 7c the same 8 digits without
     `65`; a foreign `+` number's full digits; MemberNo trimmed, any case) is
     linked when its `CreatedTime` and the **sign-up time** are at most
     `memberno_link_window_minutes` (default 1440, 1 day, since the owner's 22 Dec 2026 decision;
     60 from round 10; 10 before) apart,
     either way, the boundary included (`memberno_and_created_time_match`).
     `CreatedTime` is when staff open the New Member form, not when they
     save it (Owner UAT r4, below), so the window runs from form open. The sign-up time
     (round 7c) is `ShopifyCustomer.registration_at`: the `createdAt` of the
     `membership.start_date` customer metafield the sign-up form writes,
     the same instant the sync uses for the cutover and the 06:00 cutoff
     (after the bounded wait for that metafield, `Customer.createdAt` stands
     in, as it already does for those). `Customer.createdAt` itself is not
     compared, so an older Shopify account that signs up now still links.
     Both forms of the number in AC2 at once (`65` + 8 digits and the 8
     digits) is a conflict: alert `memberno_conflict`, no link, no create.
     The name is not used. AC2 stores `CreatedTime` in Singapore local time
     with no offset (VM fact G0, below); the sync reads it as Asia/Singapore
     (UTC+8), turns it into UTC and compares it with the sign-up time (UTC). Only the two stored
     times are compared, never the run's own clock, so any run frequency
     works, including once a day, and a link found after the next-morning
     cutoff still wins over a create.
   - **Same MemberNo, outside the window:** no link and no create, ever.
     The alert `memberno_exists_outside_window` names the customer's ref
     and the MemberNo masked to its last 3 characters (`member_no_masked`);
     the pending row becomes `SKIPPED` with that code, so the alert is
     raised once and the customer is not read again. An operator decides
     (see "Sign-up match window of 1 day" below for how such a pair is
     linked later). A missing or unreadable time on either side is treated
     the same way (`created_time_missing`, alert).
   - **Name rule, only where still needed:** an AC2 record that holds the
     phone in another way (MobilePhone, or the 8 digits embedded in a longer
     MemberNo) and no record whose MemberNo is exactly the phone: linked when the name rule below
     matches (`phone_and_name_match`); otherwise the shared-phone fallback
     MemberNo after the cutoff, as before.
2. **Wait.** Before the cutoff, an unmatched sign-up is only counted
   (`waiting_for_staff`, pending code `waiting_for_staff`); nothing is
   written and `GetNextMemberNo` is not called.
3. **Deferred create.** The cutoff is `deferred_create_local_time` (default
   `06:00`, Asia/Singapore, which is UTC+8 all year) on the day after the
   sign-up's Singapore date, never the same morning (a sign-up at 00:10 waits
   until 06:00 the next day). A sign-up still unmatched at the cutoff is
   created by the sync with the member type `ac2_create_member_type`
   (default `REGISTERED`, the test book's type), under the numbering and
   matching rules below, and raises the alert `created_after_wait` (the run
   exits 3). With `ac2_create_enabled` off it is counted only
   (`ac2_create_disabled` plus the decision code).
4. **Never change a staff member.** The sync has no update path at all: it
   only links to a member staff made, and never changes its MemberType or any
   other field (the bridge has no update operation; static test).
5. **Possible duplicates.** All duplicate guards stay. When a member staff
   make appears AFTER the sync already created one for the same person (same
   phone, name rule; round 7 keeps the name rule here, alert only), the sync
   raises the alert `possible_duplicate_member` and merges, links or writes
   nothing:
   - Shopify -> AC2 runs re-check the members this sync created in the last
     7 days (at most 10 per run; read-only lookups by MemberNo and phone);
   - AC2 -> Shopify (when ChangeLog reads are on) flags the staff insert
     whose Shopify customer is already linked to a sync-created member
     (pending code `possible_duplicate_member`).
   A member created without a phone cannot be checked (phone is the only
   key; email never links).

### Shopify -> AC2 create

| AC2 field | Value |
|---|---|
| MemberNo | The phone in digits (numbering rules below). Without a usable phone: AutoCount's own `GetNextMemberNo` number. |
| MemberType | `ac2_create_member_type` (default `REGISTERED`, the test book's type); validated in Python and in the bridge (`member_type_invalid`) |
| Name | Shopify first name + last name |
| MobilePhone | The same digits, or NULL |
| EmailAddress | Shopify default email, or NULL |
| DOB | `2000-MM-01` from the birthday-month metafield, or NULL |
| RegisterDate | `membership.start_date` value, else the registration date in Singapore time |
| ExpiryDate | NULL (the Shopify expiry metafield is ignored) |
| IsActive / Individual / OpeningPoints | `T` / `T` / 0 |

### Phone numbering rules (`phone_member_no`)

- With `+`: the full number with its country code (`+65` must be followed by
  8 digits starting 3/6/8/9).
- Without `+`: 8 digits starting 3/6/8/9 get `65` prepended; `65` + such 8
  digits stays as typed.
- Without `+` and not a recognised Singapore number (Owner, L1 option B: "if
  really dont know just leave without country code"): the digits exactly as
  typed, 9-15 of them, never a country code added, stripped or guessed.
- Invalid (no usable phone, so `GetNextMemberNo`): a leading `0`; fewer than
  8 or more than 15 digits; 8 digits not starting 3/6/8/9; a `65`-prefixed
  number that is not `65` + a Singapore 8-digit number; any letter.
- The Shopify phone lookup normalises both sides with this same function.
- Sent to Shopify (Owner Q2, 2026-10-21: keep today's behaviour): the number
  in E.164, `+` and the digits above. A number without `+` that is not a
  recognised Singapore number is therefore sent as `+` + its digits as typed,
  and Shopify reads its leading digits as a country code. This is the Owner's
  accepted choice.

### Matching rules (no review queue)

With `match_rule_enabled` on, "The matching rule" below decides instead of
every row here that links, or skips, by the created time or the name. The
create rows for a free number, the staff wait and the waits before a create
stay the same.

Before the cutoff (above) every CREATE row below is `waiting_for_staff`
instead; after it, every create also raises `created_after_wait`.

| Situation | Action | Counted as |
|---|---|---|
| Round 7c: Shopify -> AC2 before an applied initial link has completed | No sign-up read, no link, no create (start-up housekeeping of earlier writes still runs) | `initial_link_not_complete` (alert) |
| Round 7: an AC2 MemberNo is exactly the phone (round 7c: `65` + 8 digits or the 8 digits), and its `CreatedTime` is within `memberno_link_window_minutes` of the sign-up time (`registration_at`, either way) | Link, no create; name not used | `memberno_and_created_time_match` |
| Round 7c: both forms of the number are MemberNos in AC2 | No link, no create (pending `SKIPPED`); alert with the masked MemberNo. Round 9 (G2 M2): AC2 -> Shopify applies the same rule | `memberno_conflict` |
| Round 7: that MemberNo exists, outside the window | No link, no create (pending `SKIPPED`); alert with the MemberNo masked to its last 3 characters | `memberno_exists_outside_window` |
| XT till status slice S4 (only with `xt_state_root`): that MemberNo exists outside the window, and the XT till status tool created exactly that record for exactly this Shopify customer (its ledger, read only) | Link, no create, no alert. AutoCount -> Shopify applies the same rule when it finds the traveller's customer by phone (the record is out of scope while it is on the traveller type; the daily out-of-scope recheck decides it once it is `GUEST`) | `xt_created_record` |
| Round 7: that MemberNo exists, but a time is missing or unreadable | No link, no create (pending `SKIPPED`); alert | `created_time_missing` |
| A MemberNo is the phone typed with a `+` in front (`+65` or a foreign number), with or without spaces, tabs, short or long dashes, dots, slashes, round or square brackets, a `(0)` after the country code or a second `+`; no MemberNo has a number form above, and the name rule below does not link it | Never a second member: decided by time exactly as the four rows above (link inside the window, else no link, no create and the alert). The number is compared, not the way it is typed. The name rule finds only a Singapore number whose 8 digits stand together, as before | the codes of the rows above |
| No MemberNo is the phone, but the phone is in AC2 otherwise (MobilePhone normalises to it, or the 8 digits are embedded in a longer MemberNo) and the name rule below matches | Link, no create | `phone_and_name_match` |
| Several such records match the name | Skip (never guessed, never merged) | `phone_on_multiple_records` |
| Phone matches that way, the name rule does not match (people sharing a phone) | Create with `<phone digits><FIRST+LAST letters A-Z>` truncated to 20 characters | `shared_phone_name_fallback` |
| That MemberNo is already held (in AC2, trimmed and case-insensitive, or by another customer's link or open write in the ledger) | The first free of the same value with a digit 2-9 appended (letters trimmed to stay within 20) | `shared_phone_suffix_digit` |
| Shared phone but the name has no Latin letters (Owner round 2, Q1) | `<phone digits>` + the first digit 2-9 free in both AC2 and the ledger | `shared_phone_digit_fallback` |
| Digits 2-9 all taken | Skip | `shared_phone_member_no_exhausted` |
| No phone, or an unusable one | Create with AutoCount's next member number (`GetNextMemberNo`) | `no_phone_generator_member_no` (+ `shopify_phone_invalid_treated_as_absent`) |
| Email matches only | Ignored: email never links | - |

`GetNextMemberNo` (no phone): the number is taken only when the write will
really start (never while `ac2_create_enabled` is off). On the test book the
preview does not advance after a save (observed 16 October 2026), so a taken
preview continues in the generator's own format above every number this
ledger has used and every number found taken in AC2, at most three candidates
per member (`member_no_successor`, as in the Core). A generator failure writes
nothing and the customer is retried on a later run. As in the Core, numbers
derived this way run ahead of AutoCount's own counter: production numbering
stays an E9 decision.

### Name rule (Owner decisions Q1 and r3a, 2026-10-21)

Round 7: Shopify -> AC2 no longer uses this rule for a record whose
MemberNo is exactly the phone (that record links by created time, above). It
is left only for records holding the phone in another way, where it chooses
between a link and the shared-phone fallback MemberNo, and for the
`possible_duplicate_member` alert. AC2 -> Shopify is unchanged.

The rule (`full_name_matches`, both directions): on the same phone, the names
match when the **shorter name has at least 2 words** and **every one of them
is a word of the longer name** (2 to 2, or 2 to 3 and more). Any other case
is a different person and takes the no-link path of that direction:

- Shopify -> AC2: the shared-phone MemberNo (phone + name letters, a digit
  2-9 when taken; phone + digit 2-9 when the name has no Latin letters).
- AC2 -> Shopify (#155 BF2a): held for a person (`ac2_phone_on_other_customer`),
  never a second customer; the "separate customer without the phone" path
  is gone.

Details:

- The Shopify name is the full name, `firstName` + " " + `lastName` (either
  may be empty). The AC2 name is `Name`.
- Both sides go through one shared helper (`name_words`): Unicode NFKC, then
  case folding, then every character that is not a Unicode letter, mark or
  digit (punctuation, hyphens, apostrophes, dots, commas, any whitespace)
  becomes a space, then the text is split into words. A name is a set of
  words: word order and repeated words do not matter.
- Exact words only: no prefixes, initials, edit distance or fuzzy matching
  ("Anne" is not "Ann"; "T" is not "Tester").
- A name of 0 or 1 words never links, even when both names are identical
  ("Mary" and "MARY"). A blank or punctuation-only name has 0 words; the
  existing rule still skips a Shopify -> AC2 create without a name
  (`shopify_name_missing`).
- Any script: the helper is script-agnostic and identical normalised words
  match. A name written without spaces (common in CJK) is **one word**, so it
  never links, even when identical; the same name written with a space (2
  words) links when identical. A Latin and a non-Latin name share no words.
  The non-Latin shared-phone path is unchanged (MemberNo = phone + the first
  free digit 2-9, checked in AC2 and the ledger; skipped and counted when all
  are taken).
- B2 (unclear AC2 create) uses the same normalisation but stays an exact
  check of our own write: the found member's words, in order, must equal the
  intended name's (never a subset; see Write safety).

Examples, all on one shared fake phone (`FullNameRuleTests`, one test per
example and direction). "Split" means Shopify `firstName` "MARY ANN" +
`lastName` "LEE"; "whole" means `firstName` "MARY ANN LEE" and an empty
`lastName`, as AC2 -> Shopify creates write it.

| Example | Shopify -> AC2 (Shopify name -> AC2 `Name`) | AC2 -> Shopify (AC2 `Name` -> Shopify split / whole) |
|---|---|---|
| "Ann Lee" vs "MARY ANN LEE" | link | link / link |
| "Mary Lee" vs "MARY ANN LEE" | link | link / link |
| "Mary Ann Lee" vs "MARY ANN LEE" | link | link / link |
| "Mary Tan" vs "MARY ANN LEE" | separate (phone + `MARYTAN`) | separate / separate |
| "John Lim" vs "MARY ANN LEE" | separate (phone + `JOHNLIM`) | separate / separate |
| "Anne Lee" vs "ANN LEE" | separate (phone + `ANNELEE`) | separate / separate (Shopify "ANN" + "LEE", or "ANN LEE" whole) |
| Word order: "Lee Mary Ann" vs "MARY ANN LEE" | link | link / link |
| Punctuation and spacing: "Mary-Ann  Lee." vs "MARY ANN LEE" | link | link / link |
| One word: "Lee" vs "MARY ANN LEE" | separate | separate (Shopify "Lee" alone) |
| One word: "Mary" vs "MARY ANN LEE" | separate | separate (Shopify "Mary" alone) |
| One word, identical: "Mary" vs "MARY" | separate | separate |
| One word on the AC2 side: Shopify "Mary Lee" vs AC2 "LEE"; AC2 "Lee" vs Shopify split | separate | separate |
| Empty or punctuation only ("" or ".." on both sides) | never links (an empty Shopify name is skipped) | never links |
| Non-Latin, identical, written without spaces (1 word) | separate (phone + digit 2-9) | separate |
| Non-Latin, identical, 2 words | link | link |
| Non-Latin, the same characters split into 2 words vs written as 1 word | separate (phone + digit 2-9) | - |
| Non-Latin Shopify name vs Latin AC2 name | separate (phone + digit 2-9) | separate |
| Latin Shopify name vs non-Latin AC2 name | separate (phone + letters) | - |

Before this round the code compared only the Shopify first name with a run
of words of the AC2 `Name`. Re-added as tests (each failed on `3562a21`):
Shopify "Mary Tan" (linked through "Mary"), and AC2 "Ann Lee" and "Mary Lee"
against Shopify split and whole (stayed separate).

### AC2 -> Shopify create

0. Off by default (Owner Q4, 2026-10-21): with `changelog_xml_column` null
   the run reads no ChangeLog, queues nothing and makes no ledger links
   (`changelog_column_unconfigured`). The operator sets it to `"Content"` at
   UAT, deliberately, after confirming the name rule above.
1. First run: the watermark is set to the current highest ChangeLog `ID`
   (history is not replayed; the backfill is phase 2). Inserts already
   visible within the overlap window below it are recorded as seen
   (history), so only an insert that commits later is processed.
2. Each run reads the inserts after `watermark - changelog_overlap`, in `ID`
   order (up to `changelog_batch` new ones). An ID already processed is a
   no-op; an unseen ID below the watermark (an insert that committed late,
   VM fact 7) is processed (`changelog_late_row_processed`). Gaps are normal
   (26 vendor procedures, including `bsp_ChangeMemberNo`, delete their own
   rows by ID). The watermark advances row by row in the same transaction as
   the queueing. The overlap the run used is stored in the ledger
   (`watermarks` key `ac2_changelog_overlap`).

   Overlap baseline (G2 H3, Option A): the seen IDs cover the overlap window
   only when the last run used at least this overlap. When a watermark exists
   and either no overlap is stored (a ledger upgraded from v1, or written
   before this rule) or the configured overlap is larger than the stored one,
   every insert already in the window below the watermark is marked seen as
   history, without processing (alert `changelog_overlap_baselined`, count
   `changelog_overlap_baselined_rows`), and the new overlap is stored. This
   is what the first run already does for a fresh ledger, so it reuses that
   rule; the cost is the same accepted risk: an insert that commits late
   inside the window on that one run is treated as history. Option B
   (refuse until the operator confirms) was not chosen: A needs no new CLI
   flag or schema change and leaves no stalled direction. A smaller overlap
   is stored without a baseline (pruning follows it).
3. A row that cannot be parsed (for example a control-character entity
   in the insert XML) is counted and skipped (#155 BF2b, Controller answer
   N2): it is marked seen, the watermark moves past it and the rows after
   it are processed in the same run. Every run that meets one alerts
   (`changelog_row_unparsed`, run status `completed_with_alerts`, CLI exit
   3) and counts `changelog_row_unparsed_skipped`. The member of a skipped
   row is not queued for S6; the backfill re-sweep (`backfill-members`)
   finds them. Bounded: at most `CHANGELOG_UNPARSED_SKIP_MAX` (5) rows are
   skipped in one run, and (#155 BF2c, G2 F4) at most 5 in any rolling 24
   hours across runs. The next one stops the read as before: the watermark
   stays before it, later rows wait, and every run that meets it alerts
   again. A skip is allowed again only once the oldest of the last five
   skips is 24 hours old. The times of the skips are kept in the watermark
   `changelog_unparsed_skipped_at` (times only, no member data), written
   with the skip; an unreadable value skips nothing (the read stops), and a
   time ahead of the clock counts until 24 hours after that time. So a
   systematic parse failure (for example an XML shape change) skips at most
   5 members a day, not 5 a run. The daily summary reads the alert as
   `alert_unexpected` (STOP): a person looks at the VM. **Repair (#155
   BF2d, G2 F5):** when the stored value is unreadable or holds a time
   ahead of the clock, the bound holds until a person acts: after the cause
   is fixed, a person deletes the watermark `changelog_unparsed_skipped_at`
   (a VM step, with the owner's approval); the next run starts a new list.
4. A highest ID below the watermark (numbering went backwards) is refused:
   alert and count `changelog_id_reset_detected`, nothing processed, the
   watermark never reset automatically.
5. A snapshot (MemberNo, first ChangeLog ID, salted digest) is kept in the
   ledger; the member's Guid is never used as a key (it can change).
6. Queued members are re-read from AC2 by MemberNo (so the ledger holds no
   names or phones). Their phone is `MobilePhone` (through
   `phone_member_no`, unchanged, including L1). When MobilePhone gives no
   phone (VM fact 3: present on 198 of 2,758 production inserts), the
   MemberNo gives one **only when it is a Singapore number** (Owner Q3,
   2026-10-21): `65` + 8 digits starting 3/6/8/9 (used as is), or those 8
   digits alone (`65` added). Any other MemberNo gives no phone (see Known
   limits for the shapes).
7. The member is looked up in Shopify by phone. The search result is only a
   candidate list: a node whose own phone does not normalise to the same
   digits, or has no phone, is dropped before any decision (G2 B1).

   **Round 8 (G2 H1): a staff-keyed member is never a second Shopify
   customer.** When the member's MemberNo is exactly that phone (`65` + 8
   digits or the 8 digits, as Shopify -> AC2 uses), AC2 -> Shopify never
   creates a Shopify customer for it and never judges it by name:
   - round 9 (G2 M2): when both forms of the phone (`65` + 8 digits and the
     8 digits) are MemberNos in AC2, the Shopify -> AC2 conflict rule
     applies: never linked, never created (with or without a Shopify
     customer), pending `SKIPPED`, alert `memberno_conflict` with the
     MemberNo masked to its last 3 characters. The check is one AC2 lookup
     by phone per such member (the batched lookup by MemberNo is capped at
     20 numbers by the unchanged bridge);
   - the Shopify customer is found by the phone search or, if the search
     does not show it yet, among the pending sign-ups of this ledger (read
     once per run, at most `max_pending_rechecks_per_run`; more pending than
     that and no match: held, alert `ac2_member_held_for_sign_up`). Round 9
     (G2 L6): this hold has the same bound as the sign-up-time hold below
     (`REGISTRATION_WAIT_MAX_CHECKS`, 5 runs: at most 4 holds); on the 5th
     run the member is `SKIPPED` with the alert `ac2_member_hold_stuck`
     (masked MemberNo) and is never created while stuck. Shopify -> AC2
     still links the sign-up by time on its own when it reads it. Both holds
     share the member's one `checks` counter, so a member is held at most 4
     runs in all. Round 10 (G2 L8): stuck only means the pending sign-ups
     could not all be read. At the start of every AC2 -> Shopify pending
     step in which no more sign-ups are pending than
     `max_pending_rechecks_per_run` (the backlog has cleared), every stuck
     member is re-queued (`PENDING`, code `hold_requeued`, `checks` 0, count
     `ac2_member_hold_requeued` with its `m-` ref) and decided like any
     other: already linked, linked by time, or, for a genuine walk-in with
     no sign-up, created in Shopify (when `shopify_create_enabled`). A new
     backlog can hold it again for the same bounded wait, with one more
     stuck alert;
   - already linked to another member: alert
     `shopify_customer_linked_to_other_member` (or `possible_duplicate_member`
     when the sync created that member), never merged;
   - otherwise the Shopify -> AC2 rule decides: `CreatedTime` within
     `memberno_link_window_minutes` of the customer's sign-up time
     (`registration_at`) links (`memberno_and_created_time_match`; inclusive:
     at the default exactly 1 day apart links and 1 day and 1 minute does
     not; at a 60-minute setting exactly 60:00 links and
     60:00.001 does not; pinned by tests on both sides, round 9 G2 L7); farther
     apart: alert `memberno_exists_outside_window`, no link, no create; a
     missing time: alert `created_time_missing`;
   - a sign-up whose `start_date` metafield is not readable yet is held
     (pending `held_for_sign_up`, alert `ac2_member_held_for_sign_up`) for
     the same bounded wait as Shopify -> AC2 (`REGISTRATION_WAIT_MAX_CHECKS`,
     5 runs); after that `Customer.createdAt` stands in, as it does there. A
     Shopify -> AC2 run in between usually links it first, and AC2 ->
     Shopify then finds the member linked (`ac2_already_linked`).

   Otherwise (a MemberNo that is not the phone, for example a till number
   with the phone in MobilePhone):
   - one customer, name rule matches: link (`shopify_phone_and_name_match`);
   - one customer, name rule does not match: a different person (Owner,
     21 October 2026). Never linked. **#155 BF2a:** held for a person
     (`SKIPPED`, count `ac2_phone_on_other_customer`); no second customer is
     made (the "separate customer without the phone" path is gone);
   - several customers: skip;
   - none: the email rule below.
8. **#155 BF2a (design 2.3.3), the S6 rules.** Before the phone, a member
   out of scope (type not in `shopify_create_member_types`, `IsActive` not
   `T`, or expired; see BF2a below) is `SKIPPED` (`ac2_member_out_of_scope`).
   A usable email is printable ASCII only (the bridge's own character
   set) with one `@` and a dot after it, at most 254 characters; an email
   with any other character (accented, full-width, zero-width, a byte order
   mark, a control character) counts as no usable email, here and in the
   backfill, the create and the settle read (fix round 1, G2 B1).
   A member with neither a usable phone nor a usable email is skipped as
   before (`ac2_member_without_phone`). When no Shopify customer holds the
   phone (or the member has none):
   - no usable email: not created (`ac2_member_phone_only_not_created`);
   - the email is held by another AutoCount member (an email-only
     `sync-lookup`, trimmed and case-insensitive): `ac2_email_shared_in_ac2`;
   - `customerByIdentifier` finds one customer with that email: linked when
     the name rule matches and it holds no other phone
     (`linked_existing_shopify_customer_by_email`, origin `matched`);
     otherwise `ac2_email_on_other_customer`; already linked to another
     member: the existing alerts `shopify_customer_linked_to_other_member` /
     `possible_duplicate_member`; a Shopify -> AC2 write for that customer
     still open (INTENT or UNCERTAIN): never linked meanwhile
     (`ac2_customer_held_by_open_write`, an alert: see below);
   - the decline marker (`XB-NO-SHOPIFY` in Note, or a row that does not
     say): not created (`ac2_member_declined_not_created`);
   - otherwise `customerCreate` (below), tag `ac2-member` only.
   Every new code is a count, never an alert, except
   `ac2_customer_held_by_open_write`. With `shopify_create_enabled`
   false only a real create candidate stays `PENDING would_create`; the
   others end `SKIPPED` with their code (ledger rows only).
9. **#155 BF2b, S6 lines.**
   - **Out of scope is not for good** (Controller ruling on BF2a Q4): a row
     `SKIPPED` as `ac2_member_out_of_scope` (a `Default` till member, an
     inactive or expired one) is `PENDING` again (code
     `out_of_scope_recheck`, count `ac2_member_out_of_scope_rechecked`) once
     24 hours have passed since it was decided, oldest first, at most 10 a
     run and only while the run's lookup batch (20) has room. It rides in
     the run's one AutoCount lookup and is decided like any other row:
     still out of scope, `SKIPPED` again (read again a day later); in scope
     (type moved to a type in `shopify_create_member_types`, active, expiry
     ok), linked or created.
   - **Shared phone before a create** (G2 LATER 8, the backfill's A7): just
     before a create, a member whose phone another AutoCount member holds
     (MobilePhone, MemberNo, or the phone's 8 digits inside a MemberNo; the
     sync's phone rule) is `SKIPPED` (`ac2_phone_shared_in_ac2`, a count).
     One phone-only `sync-lookup` per create candidate, only while creates
     are on. Links (by phone and name, or by email) are as before.
   - **Creates off costs no AutoCount sign-in a row** (G2 LATER 5): with
     `shopify_create_enabled` false, a member that could only end
     `would_create` skips the AutoCount email check; the Shopify email read
     still runs (a customer may appear and be linked), and when it finds a
     customer the AutoCount email check runs before any link. A member with
     the decline marker (or a row that does not say) gets the check first,
     as before. Once creates are on, every row is decided in full; a shared
     email then ends `SKIPPED` (`ac2_email_shared_in_ac2`).
   - **Usable email trims spaces only** (G2 LATER 7): as the bridge's SQL
     `LTRIM/RTRIM`. A tab or line break around an email makes it unusable
     everywhere (S6, the backfill, the create, the settle read), so Python
     and AutoCount see the same set of emails.
   - The email path keeps `possible_duplicate_member` (alert, an auto-off
     reason in the daily summary) when the customer holding the email is
     linked to a member the sync created in AutoCount, as the phone path
     does (G2 LATER 12).

Every `customerCreate` (S6 and `backfill-members`) sends exactly
`firstName` (the whole AC2 `Name`), `email` (**required**: a usable email,
trimmed; refused before the send without one), `phone` (E.164, only when the
member has a usable phone), the tags (`ac2-member`, plus `ac2-backfill` in
the backfill only) and the metafields: `custom.ac2_member_no` holding the
AC2 MemberNo (Owner round 2, Q2), plus the birthday month when AC2 has a real
DOB (a date before 1901-01-01 is a placeholder and gives none).
#155 BF2a: the birthday month is the English month NAME (`January` ..
`December`, the store's choice list) when the configured type is
`single_line_text_field` (live: `membership.birthday_month`), the number for
`number_integer`. No consent, note, locale, address or tax key can be sent
(the client refuses any other key), and the sync has no invite or any other
mutation. A rejected create keeps only a classified code from the error's
field path (`shopify_user_errors_email`, `_phone`, `_metafield`, `_other`),
never the message.

Till-created members reach the HQ ChangeLog about 15 minutes after creation
(observed 1-72 minutes), so AC2 -> Shopify lags by at least that much.

## Go-live gate: Shopify create (Owner round 2, Q3)

A first-name-only customer must be proven accepted before
`shopify_create_enabled` is enabled. There is no Shopify test store: the only
store this source qualifies is the live one (G2). Owner's chosen method
(2026-10-21): at UAT, one fake customer on the live store, created only with
the Owner's OK at that moment and deleted straight after. The code stays off
(`shopify_create_enabled` default `false`); this source and its CI never test
it.

Go-live (Owner Q9, 29 October 2026): the proof moves to step S6 and runs
through the TEST book with the real `customerCreate` path (one fake member,
deleted straight after), not as a hand-made customer; see "Go-live
(production)".

## Settings (`config/member_sync.example.json`)

Unknown keys, at the top level or nested, are refused.

| Key | Default | Notes |
|---|---|---|
| `autocount_book` | required | `AED_TESTINGAPI` or `AED_XBOUNDARIES` (go-live), compared exactly; anything else is refused. The live book needs `ac2_credential_target` `XB-AC2-MemberSync` and `ac2_login_mode` (in `dedicated` mode also `ac2_refused_user_ids`), and refuses `ac2_create_without_phone` `true` |
| `state_root` | required | Private root (same custody check as the Core); ledger `member_sync.sqlite3`, `claims\` |
| `shopify` | required | Store, API version, auth env names, token cache (as the poller) |
| `shopify_cutover_utc` | required | Registrations before it are skipped by the regular sync; customers made before it are linked once by the initial link (round 7c); older `member-mg` sign-ups with no member are brought in by the one-off backfill (slice BF1, below) |
| `ac2_create_enabled` | `false` | Shopify -> AC2 SaveMember |
| `shopify_create_enabled` | `false` | AC2 -> Shopify `customerCreate`; Q3 gate above. The app also needs `write_customers` (the sign-in and the session check require exactly `read_customers` while off; while on, the session check requires `read_customers` + `write_customers`, and the sign-in also takes Shopify's answer `write_customers` alone) |
| `max_writes_per_run` | `5` | 0-5, both directions together |
| `birthday_month_metafield` | `custom.birthday_month`, `number_integer` | Owner: placeholder until Shopify's developer confirms it |
| `ac2_member_no_metafield` | `custom.ac2_member_no`, `single_line_text_field` | Sent on every create from AC2 (Owner round 2, Q2) |
| `shopify_create_tags` | `["ac2-member"]` | Owner-confirmed; `member-mg` is refused (it would loop) |
| `ac2_credential_target` | `null` | Credential Manager target holding the AutoCount account the sync logs in with; `null` keeps the attended owner-console path (test book only). Go-live V9: on the live book it must be `XB-AC2-MemberSync`, holding the AutoCount user that `ac2_login_mode` names. G2 #281 LATER-3: the test book uses its own target (example `XB-AC2-MemberSync-Test`) and refuses `XB-AC2-MemberSync` in any case (`sync_config_ac2_credential_target_live_only`), so the live sync user is never used on the test book |
| `ac2_login_mode` | `null` | Owner, 30 Oct 2026 ("Use my login"): which AutoCount user the credential holds. `"owner_shared"`: the Owner's own user, shared with the Owner's all-day session on the VM; `ac2_refused_user_ids` must then be empty (`sync_config_ac2_refused_user_ids_owner_shared_refused`). `"dedicated"`: a separate sync user, with the Owner's ID in `ac2_refused_user_ids`. Compared exactly; anything else is `sync_config_ac2_login_mode_invalid`. Required on the live book, with no default (`sync_config_ac2_login_mode_live_required`); optional on the test book. `check-config` prints it |
| `ac2_refused_user_ids` | `[]` | Go-live V9: AutoCount user IDs the sync must never log in as, up to 10, compared case-insensitively before any login (`ac2_credential_user_refused`). `dedicated` mode: at least the Owner's own account, required on the live book. `owner_shared` mode: must be empty. Kept only in the private config on the VM |
| `ac2_create_without_phone` | `null` | Go-live R8 (Owner Q2 = A): `null` means the book's default: `true` on the test book (phase 1: a no-phone sign-up gets `GetNextMemberNo`), `false` on the live book (skipped with the alert `no_phone_sign_up_needs_staff`). `true` with the live book is refused |
| `changelog_xml_column` | `null` | Owner Q4: off. AC2 -> Shopify then reads no ChangeLog and makes no links. Set to `"Content"` (VM fact r5-1) at UAT, deliberately, after the name rule is confirmed; Shopify creates still need `shopify_create_enabled` |
| `changelog_batch` | `200` | 1-500 new rows per run |
| `changelog_overlap` | `50` | 0-200 (below `changelog_batch`); IDs re-read below the watermark; 0 = no overlap |
| `max_shopify_customers_per_run` | `20` | 1-100. Round 8: new sign-ups only; pending ones never use it |
| `max_pending_rechecks_per_run` | `100` | Round 8 (G2 M1): 1-500 pending sign-ups re-checked per run, oldest first, outside the budget above; more pending than this: alert `shopify_pending_backlog` (the rest wait for the next run) |
| `shopify_max_pages` | `10` | 1-40. Pages of 50 customers in one read by tag: 500, at most 2,000. `coverage` does not use it: it reads every page |
| `http_timeout_seconds` | `30` | 5-60 |
| `deferred_create_local_time` | `"06:00"` | Round 6: `HH:MM` (00:00-23:59) in Asia/Singapore on the day after sign-up; before it an unmatched sign-up waits for staff |
| `ac2_create_member_type` | `"REGISTERED"` | Round 6: the AutoCount member type of a member the sync creates (1-20 of `A-Z a-z 0-9 _ -`, starting with a letter or digit). The test book type is `REGISTERED`. Production: `GUEST` since S5 went live (5 November 2026). The live book has three member types, `Default`, `GUEST` and `MEMBER`, all Level 1: website sign-ups the sync creates get `GUEST`; staff-keyed counter members are `MEMBER` (existing members stay on `Default` until #268). Owner Q1 and VM fact V2 first named `Default`, then the only type there. Go-live R7: the bridge checks the type exists in the book before every create (`member_type_unknown`, not written) |
| `memberno_link_window_minutes` | `1440` | 1-1440 (owner decision INT-AUT268-007, 22 Dec 2026: 1 day; it was 1-60, default 60 from round 10 and 10 before). The largest gap, either way, between AC2 `CreatedTime` (when the New Member form was opened) and the sign-up time (round 7c: `registration_at`) for a MemberNo link. Why 1 day is safe: "Sign-up match window of 1 day" below. A version before this change refuses a value above 60 (`sync_config_memberno_link_window_minutes_invalid`), so repin the VM clone before raising it |
| `initial_link_enabled` | `false` | Round 7c: the Owner's gate for `initial-link --apply`; a dry run needs no gate |
| `immediate_create_enabled` | `false` | #155 P1, "Immediate create (after S5)": an unmatched sign-up is created before the 06:00 cutoff, inside the window and under the caps. Needs `ac2_create_enabled` too. With `match_rule_enabled` on, a new member still waits for the next morning's look at everybody. Off: today's rule, unchanged |
| `immediate_create_window_local` | `"all_day"` | `"all_day"` (owner D1, also in the live example) or `"HH:MM-HH:MM"` in Asia/Singapore: start included, end excluded, a start after the end runs over midnight; start = end refused. Anything else, `All_Day` or `00:00-24:00` included, is `sync_config_immediate_create_window_local_invalid` |
| `max_creates_per_hour` | `6` | Owner D5: 1-30. Writes in both directions together in the last 60 minutes, from the ledger's `writes` rows. Gates only the immediate path |
| `max_creates_per_day` | `144` | Owner D5: 1-720, at least `max_creates_per_hour`. The same count over the last 24 hours |
| `probe_wake_enabled` | `false` | #155 P2: the probe starts `\XB\XB-MemberSync` only when true (and the immediate path is on); otherwise it records "would wake" (P3 observe) |
| `probe_max_wakes_per_day` | `60` | 1-240 task starts per Singapore day by the probe |
| `backfill_registrations_enabled` | `false` | #155 slice BF1: the gate for `backfill-registrations --apply` (refused with `backfill_registrations_disabled` before any login, read or lock while off); a dry run needs no gate. Gates nothing else: `run`, `initial-link`, `status`, `digest`, `probe` and `check-config` behave exactly as before. Only in the backfill's own config copy, never in the 15-minute task's live config (see the backfill section) |
| `backfill_members_enabled` | `false` | #155 slice BF2a: with `shopify_create_enabled`, the gate for `backfill-members --apply` (refused with `backfill_members_disabled` or `shopify_create_disabled` before any login, read or lock); a dry run needs neither. Gates nothing else. Only in the backfill's own config copy |
| `shopify_create_member_types` | `["MEMBER", "GUEST"]` | #155 BF2a: the AutoCount member types that may get an online account (S6 and the backfill); 1-10 distinct type codes. Any other type, or a row with no type, is out of scope |
| `backfill_members_lookups_per_call` | `50` | #155 BF2a: 1-200 members about to get an account that a `backfill-members` call searches for in Shopify (one search for each mobile and email). Every call also reads both whole lists |
| `backfill_members_max_per_call` | `null` | #155 BF2b (design 2.7): 1-25 customers a `backfill-members` call may create (`--max` 1 to this). `null`: `max_writes_per_run`, the BF2a cap. Used only by the backfill (S6 keeps `max_writes_per_run`). Not more than `backfill_members_max_per_hour` |
| `backfill_members_max_per_hour` | `null` | #155 BF2b: 1-60 writes (all kinds, from the ledger) in any 60 minutes that a backfill call may reach before it stops (`backfill_hour_cap_reached`). `null`: 4 x `max_writes_per_run` (20), the BF2a cap. Set both in the backfill's own config copy for a sitting, with the daily summary's `backfill_members_window` declaring the same caps and dates (a backfill create outside a declared window, or over its caps, stops the next summary) |
| `member_core_state_root` | `null` | #155 slice BF1: the member core's (#268) state root. When set, the backfill and `coverage` read its active claim links read-only (its ledger version must be 2, the one this module knows, else `member_core_ledger_version_unknown` before any decision; its meta must be the member core's, bound to the same book and store); a member is then linked if either ledger says so. A pair staff unlinked there is never linked by the backfill. `null`: not read, and the output says `"member_core_ledger": "not_configured"`. Must not be this sync's own `state_root` |
| `xt_state_root` | `null` | XT till status slice S4: the XT till status tool's state root. When set, every sync run reads that tool's ledger once at its start, read-only (version 2, bound to the same book, store and domain), for the records it created, and links a traveller's sign-up to one (matching rules, `xt_created_record`). A ledger that cannot be read is counted (`xt_ledger_unreadable`) and the sync decides as before (the alert, an operator links by hand). Must differ from `state_root` and `member_core_state_root`. `check-config` adds `xt_state_root_set: true` only when set |
| `older_member_link_enabled` | `false` | A sign-up links by itself to the one older member with its mobile number when the email and name agree ("Older members link by themselves" below). Needs `member_core_state_root` (else `sync_config_older_member_link_member_core_required`), and links nothing before the undo mark (`link-undo-readers-ready`). `check-config` prints it only when true. An older commit refuses the key |
| `near_number_check_enabled` | `false` | A till member whose number is one slip away from a sign-up's becomes a missed-match case and no second member is made ("Almost the same number" below). Needs `changelog_xml_column` (else `sync_config_near_number_check_changelog_required`). Import the updated `Member Sync - Error Alert` export first: the older one refuses the new code. `check-config` prints it only when true. An older commit refuses the key |
| `match_rule_enabled` | `false` | The one matching rule decides new sign-ups, new AutoCount members and `link-pair`, and looks at everybody without a link every morning ("The matching rule" below), in place of the match window, the name rules and `older_member_link_enabled`. Needs `member_core_state_root` (else `sync_config_match_rule_member_core_required`) and the undo mark (`link-undo-readers-ready`). Import the updated `Member Sync - Error Alert` export first. `check-config` prints it only when true. An older commit refuses the key |
| `member_tags_state_root` | `null` | The member tags tool's state root. Used only by `import-sitting`, which takes that tool's lock there and writes nothing else. Only in the import's own config copy, never in the 15-minute task's live config. Must differ from the three roots above. `check-config` adds `member_tags_state_root_set: true` only when set |
| `forms_watch_enabled` | `false` | #155 slice FH1: the forms watch (section "Forms watch" below): each run, after both directions, reads the copy records of customers tagged `xb-form-signup` and counts them. Reads only: no Shopify, AutoCount or n8n write, no new scope |
| `forms_watch_since` | `null` | #155 FH1: a Singapore date `YYYY-MM-DD`, required when the watch is on (`sync_config_forms_watch_since_required`); records of customers updated before it are never read |
| `forms_watch_max_pages` | `4` | #155 FH1: 1-20 pages of 50 customers per run; also bounds the K6 email reads (pages x 50 a run) |

Neither BF1 key is printed by `check-config` while it is absent or off, so
its output is unchanged; when set it adds `backfill_registrations_enabled:
true` or `member_core_state_root_set: true` (never the path). The three BF2a
keys likewise appear only when set to something other than their default,
and the two BF2b caps only when not `null`. The three FH1 keys likewise
appear only when not their default.
None of them is needed in the 15-minute task's live config (an older commit
refuses unknown keys).

`birthday_month_metafield`: the code default stays
`custom.birthday_month` / `number_integer`; the live config (and the live
example) is `membership.birthday_month` / `single_line_text_field` (13 Nov
2026 fix), so creates send the month NAME.

## What stays switched off

- Both create switches (`ac2_create_enabled`, `shopify_create_enabled`).
- ChangeLog reads (`changelog_xml_column` null), so no AC2 -> Shopify links.
- The Shopify app has no write scope; `customerCreate` is refused by the
  client unless the switch is on and the token carries `write_customers`.
- No scheduled task until go-live step S4 (`scripts/install_member_sync_task.ps1`,
  a dry run unless `-Register`), and no production run until step S1; no n8n.
- The immediate path (`immediate_create_enabled`), probe wakes
  (`probe_wake_enabled`), and the probe task until step P3.
- #155 BF2a: `backfill_members_enabled` and the `write_customers` scope.
  S6 and BF2 are cancelled (owner, 22 Nov 2026): both stay off for good. Before that, S6 was to go on only at the attended S6 sitting (design 6.4), and stay on
  overnight only with the BF2b daily summary and its setting
  `shopify_creates_expected: true` (Controller Q2). The Forms "attached but not applied" alert Flow is a
  separate owner-approved item (Controller Q3).
- #155 FH1: `forms_watch_enabled` (and the summary's `forms_watch_expected`)
  until the owner's copy Flow is built and tested and FH1 is on the live
  task's commit.

## Write safety

- SQL login (fact, closes open item 2): every AutoCount API session runs as
  SQL login `sa` (sysadmin, `db_owner`). This is hard-coded in AutoCount.dll,
  whichever AutoCount user logs in. Every limit is therefore in this code: the
  book guard, the SQL allowlist below, the one-write guards and the write
  switches. `ac2_credential_sa_refused` refuses only an AutoCount **user ID**
  of `sa`; it does not change the SQL login.
- SQL allowlist (G2 H1): `Get-XbDlScalar` in
  `scripts/ac2_directlocal_book_guard.ps1` (not a pinned worker script, so
  hardened in place for every caller, main's included) sends only pinned
  texts. First an ASCII gate (G2 LOW-1): every pinned text and both
  templates are one line of printable ASCII (U+0020-U+007E; U+0020 is the
  only whitespace, no tab, CR or LF), so a text with any other character
  (for example U+00AD, NUL, U+200B, U+200D, U+FEFF, U+00A0 or a line break)
  is refused before any other check (`vendor_query_not_ascii`). Every exact
  comparison is ordinal (`[string]::Equals(..., Ordinal)`), because
  PowerShell's `-ccontains` and `-ceq` are culture-aware and ignore
  characters such as U+00AD. Then a deny check on every text, case-insensitive: `;`, `--`, `/*`,
  `*/`, `EXEC`, `EXECUTE`, `TRUNCATE`, `INSERT`, `UPDATE`, `DELETE`, `MERGE`,
  `DROP`, `ALTER`, `CREATE`, `GRANT`, `REVOKE`, `DENY`, `INTO`, `DBCC`,
  `SHUTDOWN`, `KILL`, `BACKUP`, `RESTORE`, `BULK`, `OPENROWSET`,
  `OPENDATASOURCE`, `OPENQUERY`, `WAITFOR`, `DECLARE`, `SET`, `USE`, any
  `xp_`/`sp_` name, `AED_XBOUNDARIES` and any 3- or 4-part object name
  (`vendor_query_not_read_only`). Then the text must be one of the named
  texts in `$script:XbDlSqlText` (`db_name`, `machine_name`,
  `user_script_rows`, `mail_queue_rows`, `einvoice_queue_rows`,
  `pos_sync_registrations`, `server_now_local`, `member_change_counter`,
  `changelog_max_id`), the `sync-changelog` template (only `TOP (1-1000)` and
  the checked `[column]` vary) or the `sync-lookup` template (only the
  condition list varies: phone block, Singapore block, up to 20 MemberNo
  conditions, at most 26 parameters; the phone block also compares MemberNo
  with spaces, dashes, dots, brackets and `+` taken out, as it does
  MobilePhone; round 7, Owner-approved: the template
  also reads `CONVERT(varchar(23), CreatedTime, 126) AS created_time`, the
  one change to the book guard, so the lookup without it is refused), with exactly one parameter per `?`
  (`vendor_query_not_allowlisted` otherwise). Python builds no AutoCount SQL
  (`SqlPlaceholderStaticTests`).
- AutoCount access rights (`GM_MEMBER_SHOW/OPEN/VIEW/NEW`) are checked only
  in the AutoCount screens; `SaveMember` and the member API check none (VM
  fact r5-6). Every write limit therefore comes from this code: the book
  guard, the create switches, `max_writes_per_run`, the write-once fence
  (one `SaveMember` per fence, exclusive claim, deadline watchdog) and, for
  `sync_p1`, a pre-claim refusal of a MemberNo that already exists
  (`member_no_taken`, proven not written).
- Each write is recorded as `INTENT` before it starts. For a Shopify -> AC2
  create, the intent row also stores a salted digest (the ledger's ref key)
  of the intended person's normalised name and phone; no name or phone is
  stored in plain text. The name is normalised by the name rule's helper
  (case, spacing, punctuation), keeping the words in order.
- Round 6: the sync never changes an existing AC2 member (no update
  operation exists); a member staff made is only linked. A sync create comes
  only after the staff wait and raises `created_after_wait`; a later staff
  member for the same person raises `possible_duplicate_member` and is never
  merged.
- One customer, one open write (G2 H2): a Shopify -> AC2 create is refused
  while a write for the same customer is `INTENT` or `UNCERTAIN` (alert and
  count `customer_held_by_open_write`; the pending row becomes `SKIPPED` and
  is never re-sent blindly). Crash recovery (a left `INTENT` becomes
  `UNCERTAIN`) holds that customer the same way, because the write-once child
  of a killed parent may still save (deadline 120 s): a re-run can no longer
  register the person again under the next generator number. The phone path
  keeps its `open_write_for_member` guard. A write that is `DONE`, proven
  `NOT_WRITTEN`, `REJECTED` or `RESOLVED` does not hold the customer.
- `NOT_WRITTEN` (proven) is retried on a later run. An uncertain outcome
  (timeout, crash, Shopify transport or 5xx error) is never re-sent. A later
  run only looks it up:
  - AC2 create: the member found under that MemberNo is linked only when
    the digest of its Name and MobilePhone, normalised the same way, equals
    the intent digest (G2 B2, exact; a digest stored before fix round 3 for
    a name with punctuation no longer matches, so that write stays
    `UNCERTAIN` and counted, which is safe). A different person holding the number
    (`uncertain_write_identity_mismatch`) or an older intent row without a
    digest (`uncertain_write_identity_unverifiable`) is never linked; the
    write stays `UNCERTAIN`.
  - Shopify create with a phone: looked up by phone (verified as in B1) and
    linked when the name rule matches.
  - Shopify create without a phone (Owner round 2, Q4): it cannot be found
    by phone, so it stays `uncertain_write_unresolved`, is never re-sent, and
    its pending row stays `SKIPPED`. Phase 2 adds a lookup by the
    `custom.ac2_member_no` metafield to resolve it.
- `customerCreate` is retried only after a GraphQL throttle answer (not
  executed).
- The run summary carries counts, alerts and keyed references (`c-`/`m-`)
  only.

## Member.CreatedTime fact (VM read-only check G0, 2026-10-22)

- `dbo.Member.CreatedTime` is `datetime`, always filled, with millisecond
  precision, stored in Singapore local time with no offset (the SQL server's
  clock is +08:00), on the test book.
- The bridge sends it as `CONVERT(varchar(23), CreatedTime, 126)`
  (`YYYY-MM-DDTHH:MM:SS.mmm`; style 126 drops a zero fraction). The sync
  accepts only that shape (`ac2_created_time`), reads it as Asia/Singapore
  and compares in UTC. Anything else is unreadable and never links.
- Owner UAT r4 (test book, 23 October 2026): `CreatedTime` is when the New
  Member form is **opened**, not when it is saved (one member: CreatedTime
  1 min 15 s before its ChangeLog insert and `LastModified`; another: about
  14 minutes before). The link window therefore runs from form open, which
  is why the default became 60 minutes in round 10.

## ChangeLog facts (VM read-only check r5, 2026-10-21)

- Columns: `ID` bigint IDENTITY(1,1) primary key, `TableName` nvarchar(50),
  `Guid`, `NewGuid`, `Content` nvarchar(max) (the XML), `ContentType`
  nchar(1), `ChangeType` nchar(1), `ChangeTime` datetime, `TransactionID`
  bigint. Member inserts: `TableName = 'Member'`, `ChangeType = 'I'`.
- Insert XML: one root `<Member .../>` with attributes only (`MemberNo`,
  `Name`, `MobilePhone`, `EmailAddress`, `DOB`); a NULL column is omitted
  (read as NULL); `DOB` as `YYYY-MM-DDTHH:MM:SS`; no DOCTYPE, declaration or
  namespace (a DOCTYPE is refused; the 65,536-character cap stays).
- The PR's ChangeLog query returned 3 rows on the test book and all 3
  parsed.
- `ExecuteScalar(String, Object[])` rewrites every `?` into a real `@pN`
  parameter, so the SQL text holds no other `?` (static test
  `SqlPlaceholderStaticTests`).
- RCSI (closed): both books have READ_COMMITTED_SNAPSHOT and snapshot
  isolation OFF; `ID` is IDENTITY(1,1); no out-of-order rows were found;
  nothing truncates or purges ChangeLog; 26 procedures delete their own rows
  by ID, which the gap handling covers. The overlap re-read above covers an
  insert that commits after a higher ID was read; no further trailing
  re-read is needed.

## Known limits

- L4: a MemberNo that merely contains the 8 Singapore digits counts as the
  same phone (the embedded-digits rule, Python `_phone_hit` and the bridge
  `CHARINDEX` condition). Rare, and safe only where that is intended.
- L5 (round 8, G2 M1): pending Shopify sign-ups (waiting for staff, or
  past the cutoff while `ac2_create_enabled` is off) are re-checked under
  their own bound, `max_pending_rechecks_per_run` (100), oldest first, and
  never use `max_shopify_customers_per_run`, so new sign-ups are always read.
  More pending than the bound raises `shopify_pending_backlog`; the rest are
  re-checked in later runs. Each pending sign-up costs one Shopify read and
  one AC2 lookup per run. A sign-up past the cutoff while creates are off
  stays pending for good and raises `sign_up_past_cutoff_create_disabled`
  on every run (with the MemberNo it would get, masked to the last 3
  characters). AC2 -> Shopify still re-reads the same first 20 pending
  members each run while its writes are off.
- Waiting customers (round 6) stay in the Shopify -> AC2 pending list until
  they are linked or created (about a day).
- Round 7c: the time link needs the MemberNo to be the phone (`65` + 8
  digits or the 8 digits). A member keyed with the phone only in MobilePhone
  under another MemberNo falls back to the name rule and, without a name
  match, to a second member with the shared-phone MemberNo after the cutoff.
- Round 7c: the initial link reads customers in Shopify `updatedAt` order
  from a cursor; each run reads at most `shopify_max_pages` x 50 customers.
  More customers sharing one `updatedAt` than one run reads stops the pass
  (`initial_link_cursor_stuck`); raise `shopify_max_pages` (max 40) and run
  again. Dry-run counts are per run, and the customer at the cursor is
  counted again in the next run.
- Round 7c: a customer made before the cutover with no phone, or whose
  phone is no AC2 MemberNo, is not linked by the initial link; if they sign
  up later, the regular rules apply to them.
- A sign-up without a usable phone can never be linked to a staff member
  (email never links), so it is created after the cutoff even if staff made
  one, and that duplicate cannot be detected. Staff should not make members
  for sign-ups without a phone, or the Owner accepts these duplicates.
- MemberNo as the phone (AC2 -> Shopify, only when MobilePhone gives none;
  Owner Q3):

  | MemberNo shape | Phone |
  |---|---|
  | `65` + 8 digits starting 3/6/8/9 | itself |
  | 8 digits starting 3/6/8/9 | `65` + the 8 digits |
  | A generator number (letters, or all digits such as 9 digits) | none |
  | A foreign number, with or without a suffix digit | none |
  | A Singapore phone + a suffix digit 2-9 | none |
  | `65` + 8 digits starting with another digit | none |
  | A leading `0`, or a phone + initials | none |

  The member import also reads a foreign number in full (see
  [AutoCount member import](#autocount-member-import-clean-matches-only)); the
  live run does not.

  A member with no phone is skipped and counted (`ac2_member_without_phone`).
- A number without `+` that is not a Singapore number is sent to Shopify as
  `+` and its digits, which Shopify reads as a country code. Owner Q2
  (2026-10-21): accepted, no change.

## Runbook: pre-flight, AutoCount login and credential (not yet done)

Each step is a later, Owner-approved VM step.

### Pre-flight before the first VM run

1. Ledger: confirm there is no old ledger, in particular none with an
   `ac2_changelog_id` watermark or with links made under the old first-name
   rule. Check (read-only; nothing is written; it prints nothing if the file
   is absent):

   ```powershell
   $ledger = "<state_root>\member_sync.sqlite3"
   if (Test-Path -LiteralPath $ledger) { python -c "import sqlite3, sys, pathlib; c = sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri() + '?mode=ro', uri=True); print(c.execute('SELECT name, value FROM watermarks ORDER BY name').fetchall(), c.execute('SELECT COUNT(*) FROM links').fetchone()[0])" $ledger }
   ```

   If a ledger exists, delete it (and its `-wal`/`-shm` files) and run
   `init` for a new one. If any ledger made links under the old first-name
   rule, wipe it before relying on its counts. Nothing was written to
   AutoCount or Shopify by deleting it. (The `status` command is not used
   here: opening a v1 ledger migrates it.)
2. Keep `changelog_xml_column` null until the name rule is confirmed at UAT;
   then set it to `"Content"` deliberately.

### AutoCount login and credential

1. Test book (UAT): the sync logged in with the Owner's own AutoCount
   account (Owner, 2026-10-21). Live book (Owner, 30 Oct 2026, "Use my
   login", replacing the separate sync user of 29 Oct): the sync logs in
   with the Owner's **own** AutoCount user too, and the live config says so
   with `"ac2_login_mode": "owner_shared"` and `"ac2_refused_user_ids": []`.
   The other mode, `"dedicated"`, is kept for a switch-back (a separate
   sync user, with the Owner's user ID in `ac2_refused_user_ids` so a
   credential holding it is refused before any login); see "AutoCount
   sign-in and licence" for when to switch. No user ID is written in this
   repository. AutoCount rights do not limit the member API (VM fact r5-6)
   and the SQL login is always `sa` (see Write safety), so the limits are
   this source's guards.
2. Signed in as the Windows account that will run the sync (the same account
   that owns the state root), store the credential in Windows Credential
   Manager as a generic credential. The password lives only there, never in
   the repository or the config:

   ```bat
   rem Test book (UAT) config:
   cmdkey /generic:XB-AC2-MemberSync-Test /user:<the test-book AutoCount user ID> /pass
   rem Live config only (go-live S1), owner_shared mode:
   cmdkey /generic:XB-AC2-MemberSync /user:<the Owner's own AutoCount user ID> /pass
   rem (dedicated mode instead: /user:<the separate sync user ID>)
   ```

   `cmdkey` prompts for the password, so it is not in the command history.
   The two targets are separate (G2 #281 LATER-3): a test-book config that
   names `XB-AC2-MemberSync` (any case) is refused with
   `sync_config_ac2_credential_target_live_only`, so the live sync user is
   never used on the test book.

   Migration for an existing UAT config (Owner, once, before S0b): the UAT
   config still names `XB-AC2-MemberSync`. Store the same test-book login
   again under `XB-AC2-MemberSync-Test` (first `cmdkey` line above), set the
   UAT config's `ac2_credential_target` to `XB-AC2-MemberSync-Test`, and run
   `check-credential` on it (step 3). The old entry is then read by nothing
   until S1, whose `cmdkey /generic:XB-AC2-MemberSync` replaces it with the
   live login (in `owner_shared` mode the same Owner user).
3. Set `ac2_credential_target` (test book `XB-AC2-MemberSync-Test`, live
   book `XB-AC2-MemberSync`) and check it:

   ```powershell
   python directlocal\xb_member_sync.py check-credential --config <config>
   ```

   The output shows only the last three characters of the user ID and
   `secret_present: true`.
4. When the Owner changes that AutoCount password, update the Credential
   Manager entry to match (step 2 again), or the sync fails to log in
   (nothing is written; the run is refused with a login code).

How it is read: the loader (`load_ac2_credential`) calls `CredReadW` in
memory, refuses an AutoCount user ID of `sa` (`ac2_credential_sa_refused`;
the SQL login is `sa` regardless), and passes the user ID and password only in the bridge
child's environment (`XB_AC2_USER_ID`, `XB_AC2_PASSWORD_ENV_VAR` ->
`XB_AC2_SYNC_PASSWORD`). This follows the EnergyGrid pattern (secret read in
memory, injected only into the child, never printed), but from Credential
Manager as the Owner decided; EnergyGrid itself uses a DPAPI CLIXML file.
The attended `ac2_directlocal_owner_console.ps1` path is unchanged.

### Waiting customers, deferred creates and possible duplicates (round 6)

- `waiting_for_staff` in a run's counts is normal: a sign-up not yet matched
  to a staff-made member. It is linked as soon as staff key the member with
  MemberNo `65` + 8 digits or the 8 digits (round 7c) with the New Member
  form opened within `memberno_link_window_minutes` (default 1440, 1 day,
  since 22 Dec 2026) of the sign-up (round 7), or
  hold the phone otherwise with the same name (at least 2 matching words, no
  initials).
- `created_after_wait` (alert): the sync created a member after the cutoff.
  Tell staff not to make that customer by hand any more.
- `possible_duplicate_member` (alert): staff made a member after the sync
  created one for the same person. Nothing was merged. The Owner decides in
  the AutoCount screens which record to keep; the sync never deletes or
  merges. The Shopify -> AC2 alert repeats on every run for up to 7 days
  after the sync's create while both records exist.
- `memberno_exists_outside_window` (alert, round 7): AC2 already has a
  member with this sign-up's phone as its MemberNo, created more than
  `memberno_link_window_minutes` before or after the sign-up (and the
  initial link did not link it: the customer was made after the cutover).
  With the 1-day window this means the member was keyed more than a day
  before or after the sign-up.
  `memberno_conflict` (round 7c): both `65` + 8 digits and the 8 digits are
  MemberNos in AC2. The
  summary's `refs` show the customer ref and `member_no_masked` (last 3
  characters). Nothing was linked or created, and the customer is not read
  again. Check in AutoCount whether that member is the same person (for
  example a member keyed long after the sign-up; the owner's test: same
  mobile number, else a different person). There is no command that links
  such a pair today ("Sign-up match window of 1 day" below); linking by
  hand is a later, separately approved step. `created_time_missing` is
  handled the same way.
- Round 8: `ac2_member_held_for_sign_up` (alert): staff keyed a member whose
  MemberNo is a sign-up's phone, but the sign-up time is not readable yet;
  usually the next run links it. `shopify_customer_linked_to_other_member`
  and `member_linked_to_other_customer` (alerts): the customer or the
  member is already linked to someone else; nothing was merged.
  `sign_up_past_cutoff_create_disabled` (alert): a sign-up is past the
  cutoff while AC2 creates are off; it stays pending.
  `shopify_pending_backlog` (alert): more sign-ups are pending than one run
  re-checks; raise `max_pending_rechecks_per_run` or let later runs catch up.
- Round 9: `memberno_conflict` can also come from AC2 -> Shopify (the
  ChangeLog member's ref): both forms of one phone are MemberNos; nothing
  was linked or created on either side. `ac2_member_hold_stuck` (alert):
  the member above was held 4 runs because more sign-ups were pending than
  one run reads (`shopify_pending_backlog` alerts too); nothing was created.
  Round 10 (G2 L8): no manual re-queue is needed. The member is re-queued by
  itself (count `ac2_member_hold_requeued`) on the first AC2 -> Shopify run
  with no more sign-ups pending than `max_pending_rechecks_per_run`, then
  linked (a sign-up with that phone) or, for a walk-in, created in Shopify.
  What to do: clear the backlog (staff key the waiting members, or the
  approved AC2 creates run) or raise `max_pending_rechecks_per_run` (up to
  500). If the same masked MemberNo alerts stuck again, the backlog came
  back before it cleared: check `shopify_pending_backlog` first.
- The pending list is private ledger data; read it only on the VM (the
  read-only query style of the pre-flight step).

### Sign-up match window of 1 day (owner, 22 Dec 2026)

Owner decision INT-AUT268-007 (22 December 2026, member discount task): staff sometimes
key the member late (on 19 December a member keyed 131 minutes after the
sign-up ended in `memberno_exists_outside_window`), so
`memberno_link_window_minutes` is 1 day (1440, the new default and the
largest value allowed), either way, in both directions.

**Why 1 day is safe.**

- Only the exact phone links by time: the AutoCount MemberNo must be the
  sign-up's own phone (`65` + 8 digits, or the 8 digits). Name and email
  play no part, and a member that only holds the phone in another way still
  needs the name rule.
- Both forms of one number in AutoCount (`65` + 8 digits and the 8 digits)
  are still a conflict: alert `memberno_conflict`, no link, no create, on
  both sides.
- No AutoCount member is linked to an existing Shopify customer while the
  sync's own create for that customer may still land (INTENT or UNCERTAIN):
  by phone and time, by phone and name, or by email, the AutoCount row ends
  `SKIPPED` with the alert `ac2_customer_held_by_open_write` (emailed as an
  unexpected alert). Otherwise a create that lands late would leave both
  number forms in AutoCount, one of them linked to nobody, with no conflict
  alert. The sign-up side does the same (`customer_held_by_open_write`).
  What to do: step 4a of
  [Releasing a customer held by an open write](#releasing-a-customer-held-by-an-open-write).
- A sign-up with no AutoCount record is created at 06:00 the next morning
  anyway (or at once with the immediate path), so the wider window does not
  hold anyone up.

**What the wider window does** (each pinned by `OneDayMatchWindowTests` in
`tests/test_member_sync.py`):

- Keyed late the same day, before the next-morning create: linked
  (previously the alert). Up to 23 hours 59 minutes and exactly 1 day link,
  either way; 1 day and 1 minute alerts and is never created.
- The next-morning create is unchanged. In practice the after-side of the
  window ends at the first run after 06:00, when the sync creates the member
  with the phone MemberNo; staff can then no longer key that MemberNo, and
  a later keying with the other form of the number is the conflict alert,
  never a second link. The full day after the sign-up only counts while AC2
  creates are off.
- A member keyed up to 1 day before the sign-up (a walk-in who signs up
  online the next day): linked. A member from longer before is still an
  operator's call (alert); the owner's test there is whether the mobile
  number matches.
- Two sign-ups with the same phone (Shopify normally refuses a second
  customer with a taken phone): at most one links; the other gets the alert
  `member_linked_to_other_customer`, also when the member is the one the
  sync created for the first sign-up. AutoCount -> Shopify links neither
  (`shopify_phone_on_multiple_customers`).

**Pairs already skipped.** A sign-up already `SKIPPED` with
`memberno_exists_outside_window` (or `created_time_missing`) is not read
again, and changing the window does not reopen it (pinned by a test). Such
a pair is linked on the owner's word with `link-pair` (below), or by the
one-time look of "Older members link by themselves" once that setting is on,
never by changing the window or editing the ledger.

**Live step W1-W3 (VM, after this change is merged; the Controller sends
it).** Offline from this repository; nothing here runs on merge.

| Step | What | Check | Rollback |
|---|---|---|---|
| W1 | Repin the live task's VM clone to the merged commit (the usual repin). Leave the live config's `memberno_link_window_minutes` at 60 | `check-config` on the live config: `status` `ok`, `memberno_link_window_minutes` 60 (if the key is missing from the live config, it shows 1440: the window is then already 1 day, so record that and skip W2); the next scheduled run ends `completed` or `completed_with_alerts` with no new refusal code | Repin back to the previous commit |
| W2 | Copy the live config to a dated backup next to it, then set `"memberno_link_window_minutes": 1440` in the live config (no other change) | `check-config`: `status` `ok` and `memberno_link_window_minutes` 1440; comparing the config with the backup shows only that line changed; the next scheduled run ends `completed` or `completed_with_alerts`; `digest --hours 24` shows no refusal | Put the backup back (or set 60), then `check-config` shows 60. Links already made stay (a link is never removed); nothing was written to AutoCount or Shopify |
| W3 | Watch: the daily check (INT-AUT268-B4) reads the next sign-ups | A member keyed later than 60 minutes but within a day links (`memberno_and_created_time_match`), no new `memberno_exists_outside_window` for such a gap; `memberno_conflict` and `member_linked_to_other_customer` still alert | As W2 |

Never set a value above 60 before W1: the older code refuses it
(`sync_config_memberno_link_window_minutes_invalid`), which stops every run
and the daily summary's config check until it is put back.

### Older members link by themselves (owner, 23 Dec 2026)

Owner decisions of 23 December 2026 (member discount task):

- **INT-AUT268-027:** the same mobile number, the same email and partly the
  same name: the sync links the sign-up, whatever the birthday month. If not,
  the owner is emailed.
- **INT-AUT268-028:** AutoCount has no email for the member: the birthday month
  must be the same instead.
- **The name alone never links,** however many words match.

Off until `older_member_link_enabled` is true. Where the sync today skips a
sign-up because the member was made more than the match window before or after
it (or has no created time), it now asks one more question, and links with the
code `older_member_phone_and_name` only when **every** check passes:

| Check | Doubt when it fails |
| --- | --- |
| Exactly one AutoCount record comes back for this mobile number, in any way | `second_member` |
| Its type is `MEMBER` or `GUEST` and it is active. The end date does not matter | `type_or_inactive` |
| Its own mobile number is empty or this number | `other_phone` |
| Every word of the shorter name is in the longer one | `name` |
| Its email is the sign-up's email, or AutoCount has none | `other_email` |
| At least one of the equal words has 2 or more characters | `one_word` |
| With no email in AutoCount: the birthday month is known on both sides | `no_email_no_month` |
| With no email in AutoCount: the two months are the same | `birthday_month` |
| The undo mark is set, and the undo file takes this code | `undo_not_ready`, `undo_file_old` |
| The owner did not say NOT SAME; no link of either side was undone or voided | `dismissed`, `undone`, `voided` |
| Neither side is linked, here or in the member core (a claim of this same pair is fine); staff did not unlink the pair; the member core's ledger can be read | `customer_linked`, `member_linked`, `claim_linked`, `unlinked_by_staff`, `member_core_unreadable` |
| No write for either side may still land | `open_write` |

- **Any doubt is the path without this rule:** skipped, a missed-match case,
  the owner's email. The doubt is counted in the run
  (`older_member_doubt_<doubt>`), and the `link-pair` dry run shows it
  (`older_member_doubt`; `switch_off` when the setting is off).
- **A filler birthday is no month here.** The owner's decision on 1 January
  2000 (INT-AUT268-029: it counts as January) is about the member import only.
  For this rule it is our own safe reading, not the owner's decision, that
  1 January 2000 and AutoCount's dates before 1901 say nothing about the
  person: they never count as the same month or as a different one.
- **Also in three other places:** a member keyed days after the sign-up (the
  AutoCount side of the run); a member with another member number whose own
  mobile is the sign-up's number (linked instead of being given a second
  member; on a doubt, the shared-phone rule as before); and the sign-ups
  skipped before the setting was on, each looked at once, 20 a run, never
  creating anything. A look when the member core could not be read does not
  count (`older_member_recheck_postponed`): the next run looks again.
- **The older name rule asks the same questions.** A member that holds the
  number in its mobile box and has two equal words of the name links as before
  (`phone_and_name_match`, `shopify_phone_and_name_match`) only when it was
  made within the match window. Outside it, or with no created time, the checks
  above decide, on both sides of the run; a doubt is a case and the owner's
  email, and no second member is made. With the setting off nothing changes.
- A member already linked to another customer is now the alert
  `member_linked_to_other_customer` (emailed). Without the rule its case
  counted as closed by that other link and nobody was told.
- `link-pair --undo` takes such a link back like any other. `link-pair` can
  link the pair again when the member number is the phone number, or the
  member's own mobile number is.
- The end date and the `membership.start_date` field are never read as a check
  or written.

### Almost the same number (owner, 23 Dec 2026)

Staff can key a new member with one digit wrong, or with two neighbouring
digits swapped. With `near_number_check_enabled` on, a sign-up that would get
a new member is first compared with the members keyed in AutoCount (from
ChangeLog) up to 1 day before or after it. An active, unlinked one that is one
slip away with partly the same name (one equal word is enough) becomes a
missed-match case with the code `memberno_one_slip_away`. Two such members of
one sign-up are two cases, each with its own `NOT SAME` code:

- **Never linked,** not by the sync and not by `link-pair`.
- **No second member is made** while a case is open: the sign-up waits as
  `near_number_waiting`.
- It ends when staff correct the number in AutoCount (the normal match links
  it), when the owner says NOT SAME to each case of the sign-up
  (`dismiss-missed-match`; the member is then made as usual), or when the near
  member is gone, inactive or linked.
- **When the right number does turn up but does not link** (keyed outside the
  match window, or with a doubt), that is a new case with a code of its own,
  emailed with `LINK` or NOT SAME, and the almost-the-same cases close. A late
  NOT SAME to the first email is refused (`missed_match_replaced`) and never
  closes the new case. After a NOT SAME to an almost-the-same number the right
  number still becomes a case, but is never linked without the owner.
- **After an undo** of the sign-up's or the member's link the almost-the-same
  case stays closed: the sync holds both sides, so correcting the number would
  link nothing.
- With the setting on, a run reads AutoCount's new members before it decides
  the sign-ups, so a first run after 06:00 does not make a second member.

Not covered: a till member keyed after the sync already made the sign-up's
member; one the sync already linked to, or created as, another Shopify
customer; and one whose near number is only in the mobile box.

### Live steps for both settings (not before 25 December 2026, 09:40; the Controller sends them)

Nothing here runs on merge. The undo file and the case file are made by the
steps below with the new codes in them, so **step P2 (`link-undo-readers-ready
--apply`) must not run before the merged commit is installed**.

| Step | What | Check | Rollback |
|---|---|---|---|
| O1 | Read only: whether `link_undos.sqlite3` and `missed_matches.sqlite3` already exist in the state root | Neither exists, or was made by this commit. An older undo file links nothing (`undo_file_old`) or cannot undo every kind of link (`link_pair_undo_file_old`): stop, tell the Controller. An older case file gets the new tables on first use | None (read only) |
| O2 | **Done 26 Dec 2026** (`aa6c4ed`). Move every member tool to the merged commit: the sync and its alert wrapper, the tags tool, the member core, the removals tool and XT till status, in one sitting ([member core runbook](member_benefits_runbook.md), section 7, NET, with the member core's new start and its `STOP` file), and the daily summary if it is on (step P1) | Each task's action points at the merged clone; the next run ends `completed` or `completed_with_alerts` with no new refusal | Repin back to the previous commit, only before O4: an older member tool still acts on an undone link |
| O3 | n8n, server PC: import the updated `member_sync_error_alert.workflow.json` over the live workflow (dated backup first) | The live Code node lists `memberno_one_slip_away`; path and sub-workflow ID as before | Re-import the backup, only with O6 off and no open wrong-number case: check that `missed-matches` lists no `memberno_one_slip_away`. The older workflow refuses the whole missed-match email while one is open |
| O4 | **Only when the tasks of all five tools show their new clone and each has ended a run on it with no new refusal (O2 done).** Right after a sync run ended: (1) dated backup of the live settings, then add only `member_core_state_root`, the member core's state folder; (2) `link-undo-readers-ready --config <live>`; (3) only when (1) and (2) read as they should, the same with `--apply` (step P2) | (1) `check-config` shows `member_core_state_root_set: true`. (2) Before the mark: `status` `ok`, `readers_ready` **false**, and no `link_undos.sqlite3` in the state root. `readers_ready` true here means the file is already there: stop, tell the Controller. (3) `--apply` says `status` `created`. After it, the command without `--apply` says `readers_ready` **true**, and `link_undos.sqlite3` is in the state root. The next sync run ends without a new refusal | Put the settings backup back. The mark needs none, but **from here no member tool goes back to its version from before O2:** an older one still acts on a link that was undone |
| O5 | Dated config backup, then `"older_member_link_enabled": true` | `check-config` prints it true; the next runs count `older_member_rechecked` until every earlier skip was looked at once; read each `older_member_phone_and_name` link back in both systems | Remove the line. Undo a wrong link with `link-pair --undo --apply` (`links` gives its two refs); the next tags run takes the customer's member tags, and so the discount, off (read it back), and check what the undo lists under `not_taken_back` |
| O6 | Dated config backup, then `"near_number_check_enabled": true`. Done first: O3, and W1 and W2 (the match window is 1 day). `changelog_xml_column` is set | `check-config` prints it true and `memberno_link_window_minutes` 1440; the next runs end without a new refusal | Remove the line: waiting sign-ups go on as before at the next run. An open wrong-number case stays listed until the sign-up is linked or the owner says NOT SAME |
| O7 | Read back the next day | No `missed_match_unrecorded` and no `missed_matches_failed`; each new link is one person | As O5 and O6 |

Take both settings out before moving the clone back to an older commit: it
refuses keys it does not know (`sync_config_keys_invalid`), which stops every
run. Move the alert wrapper back only when no wrong-number case is open: the
older one refuses the whole list (`missed_matches_failed`).

### Missed matches (owner, 22 Dec 2026)

Owner decision INT-AUT268-008 (22 December 2026, member discount task): when
the sync finds the same mobile number on a sign-up and an AutoCount member
but does not link them, the owner gets one email that day and a reminder
every Monday until it is decided. No open case, no email.

**What is a missed match.** A sign-up whose phone is exactly an AutoCount
MemberNo (`65` + 8 digits, or the 8 digits) that the sync skipped with one
of the first three codes, on either side; the fourth is a number that is almost
the same:

| Code | Means | What the owner replies |
| --- | --- | --- |
| `memberno_exists_outside_window` | the member was keyed more than the match window (1 day) before or after the sign-up (with `older_member_link_enabled` on, also a member that holds the number in its mobile box) | LINK (same person) or NOT SAME |
| `created_time_missing` | the member has no CreatedTime (or the sign-up no start date) | LINK or NOT SAME |
| `memberno_conflict` | both number forms are MemberNos in AutoCount | staff fix AutoCount first; or NOT SAME |
| `memberno_one_slip_away` | a member keyed within a day of the sign-up has one digit wrong or two neighbouring digits swapped ("Almost the same number" above) | staff correct the number; or NOT SAME |

An AutoCount-side `memberno_conflict` without a sign-up stays a run alert
only (no case: there is no customer to pair with).

The file, `missed-matches`, `dismiss-missed-match`, `link-pair`, the alert
wrapper and the email also take the questions of the matching rule, its
sign-ups without a member and the linked members that are gone from AutoCount
("The matching rule" below). A run writes these only with `match_rule_enabled`
on.

**Where it is kept.** The sync keeps one same-number case per sign-up, and one
almost-the-same case per sign-up and member, in
`missed_matches.sqlite3` beside its ledger (its own file: the ledger's
version is unchanged, so readers on older commits are not affected). A case
holds the customer, the MemberNo, the code, both times and whether the
names partly match (the 2-word name rule, yes or no; with
`older_member_link_enabled` on, and always for an almost-the-same number, one
equal word is enough). Rows are never
changed or deleted; how an almost-the-same case ended is a row of its own. A case is open until either side is linked (by
`link-pair` or any other link) or the owner dismisses it. A case the sync
cannot keep is the run alert `missed_match_unrecorded` (an error email:
the skip itself is still recorded).

**A lost file stops every member tool.** The ledger notes that
`missed_matches.sqlite3`, `link_undos.sqlite3` and `link_voids.sqlite3` were
made (one `watermarks` row each, `missed_matches_file_made`,
`link_undos_file_made` and `link_voids_file_made`; a file from before this rule
is noted at the sync's next run). Never made means no answers and no voids, as
on a first start. Noted and gone is a refusal, `missed_matches_missing`,
`link_undos_missing` or `link_voids_missing`: without the file, a pair that
staff called NOT SAME or undid, or an import link of a deleted customer, would
count as linked again. The sync refuses and sends the one email
(`sync_refused` with the code, at most once a day); no n8n change is needed.
The member core, the tags, the birthday month and member removals (every run
that looks at refunds) refuse with the same code and send nothing. XT till
status stops with `links_unreadable`, and emails that itself as for any links it
cannot read (at most once a day).

What to do: put the file back from the newest backup of the state folder (with
its `-wal` file, if the backup has one) and let the next run go. Answers given
after that backup are lost and must be given again. No backup: leave the tools
stopped and tell the Controller. No command makes a new, empty file, and nobody
deletes the ledger's note to get past the refusal.

**The email.** After a completed run, the error-alert wrapper reads
`xb_member_sync.py missed-matches` (read-only) and POSTs the closed event
`xb.member_sync.missed_match.v1` to the same webhook as the error alerts
(`Member Sync - Error Alert`, which must have the updated export first).
New cases go out once, on the day each is found (subject
`[ Member Sync ] Same Mobile Number, Not Linked`, or
`[ Member Sync ] Almost the Same Mobile Number, Not Linked` when every pair is
one slip apart); every Monday one reminder lists every open case
(`[ Member Sync ] Missed Matches Still Open (Monday Reminder)`). When an email got no answer, the retry carries the same
cases only, because the shared sender does not mail a repeat within 60 minutes;
a case found since goes in the next email. Severity WARN, status TO DO. One row per pair: the
masked member number and sign-up number (last 3 digits), the sign-up and
member days, whether the names partly match, and what to reply with the
pair's codes (`LINK c-... m-...` or `NOT SAME c-...`). At most 10 pairs per
email; the rest are counted and go in the next email. Never a name, phone,
email, customer ID or full MemberNo. The state
(`member_sync_missed_match_state.json` in the alert's `output_dir`) keeps
the cases already sent, the last Monday sent and the cases of an email that
got no answer; only n8n's 200 answer
counts as sent. The read and its POST run only when they still fit before
the task's 10-minute limit; a long run leaves them for the next run. A list
that cannot be read is the error alert `missed_matches_failed`; one case that
does not fit is left out with the same alert, and the others are still sent.

**Acting on a reply** (Claude, on the VM, from the owner's forwarded email):

- LINK: `link-pair --customer-ref c-... --member-ref m-...` (dry run, then
  `--apply`), below.
- NOT SAME: `dismiss-missed-match --customer-ref c-...` with the code of that
  email (dry run, then `--apply`): that case closes for good, and for a
  same-number case `link-pair` refuses the pair. `missed_match_replaced`: the
  email was about an almost-the-same number and the right number has its own
  case since; ask the owner about that one.
- A `match_...` question, LINK: the same `link-pair` command, with
  `match_rule_enabled` on. For `match_record_ours` the link to the record we
  made goes first (`link-pair --undo`), then `link-pair`.
- `sign_up_without_member`, DONE (this person needs no member):
  `dismiss-missed-match --customer-ref c-...` with the code of that email (dry
  run, then `--apply`). That line closes for good; it is no answer about any
  pair. When the answer holds
  `"warning": "member_with_this_number_keyed_after_not_same"`, stop: staff
  keyed a member under that very number after the NOT SAME, maybe this
  person's own. Ask the owner; if it is theirs, `link-pair` with a new decision
  record, not DONE.
- `linked_member_deleted`: link the customer to the record that was kept, or
  DONE when none was: "A linked member that is gone from AutoCount" below.
- `memberno_conflict`: staff remove or renumber the wrong member in
  AutoCount first. `link-pair` takes only the two other codes, so a
  conflict pair is linked after that fix only with the Controller's OK for
  a follow-up.

### The matching rule (owner, INT-AUT268-042; off until `match_rule_enabled`)

`directlocal/xb_member_match.py` decides from the email, the mobile number,
the name and the birthday month whether an online customer and an AutoCount
member are the same person. It reads and writes nothing: `match_customer` and
`match_member` in `xb_member_sync.py` turn the two records into what it
compares, and `decide` answers for each pair:

- **Link:** two facts agree, no other record on either side fits, the shop
  record is active, and neither side is linked, made by the
  sync or import, or part of an undone or NOT SAME pair. The two facts are:
  - the same email and the same mobile, whatever the name and birthday month;
  - the same email and a matching name, when the mobile is one digit off or
    missing on one side (an online account that holds nothing but the email
    links on the email alone);
  - the same mobile and a matching name, when the email is missing on one side
    and the birthday months do not differ.
- **Ask:** something fits but not enough, or something disagrees. The owner
  gets a question; the pair is never linked by itself.
- **Separate:** nothing fits. `decide` leaves these pairs out.

**With `match_rule_enabled` on, a run uses it for each new sign-up and each
new AutoCount member.** It looks for the other side by mobile number and by
email, and compares every record it finds:

- **Link:** linked at once, however long ago the member was keyed (code
  `match_rule_same_person`). The match window no longer links by itself: the
  same mobile with another name is a question.
- **Ask:** the question is kept and emailed, and nothing is linked or made
  while it is open. The sign-up waits (`match_question_waiting`) and is read
  again in full once an hour, and at the next run after an answer.
- **Nobody fits:** as before: the staff wait, then the member is made.
- **After NOT SAME** the sign-up gets its own member only when its mobile
  number is free. If the other member holds it, nothing is made
  (`sign_up_mobile_on_other_member`) and the person is kept as a sign-up
  without a member, below. It is the same when only the morning's look can
  read the number (`8000/0001`), and when that member is another person by the
  rule, so that nothing was asked.
- **A side that has a link** keeps it. A sign-up whose mobile is on such a
  member is a sign-up without a member too (`member_linked_to_other_customer`),
  also when only the morning's look can read the number (`8000/0001`).
  A new member whose mobile or email belongs to a linked customer raises the
  alert `shopify_customer_linked_to_other_member`.
- **A sign-up without a member** (`sign_up_without_member`) is one line per
  person in the missed-match list: emailed on the day it is found, again after
  a failed post, and every Monday until it closes. It closes when that person
  is linked, or when the owner replies DONE. Subject when the email holds
  nothing else: `[ Member Sync ] Sign-up Without a Member`. Kept in the
  tables `no_member_cases` and `no_member_closures` of
  `missed_matches.sqlite3`, made with the first line.
  - Staff take the number off the wrong member and key the person's own
    member; the sync then links that new member. A record they only corrected
    is found by the next morning's look at everybody.
  - NOT SAME stays with the member number. If the own member gets the very
    number the owner said NOT SAME about, no run links it: the line stays open
    until `link-pair` with a new decision record. The email says so ("same
    number: forward to Claude"), and `dismiss-missed-match` warns.
- **After an undo** neither side is linked again by a run.
  - A record that comes in later and fits one of them is a question, also one
    the XT till tool made for that customer. So is a record that was there
    already, at the next morning's look.
  - A customer that was linked by hand after an undo, and whose hand link was
    undone too, takes no other link (`link_pair_link_conflict`). Tell the
    Controller.
- **A question or a line that cannot be kept** (`missed_match_unrecorded`,
  emailed): the sign-up or the member stays pending and is tried again at the
  next run.
- **Not ready** (`match_rule_not_ready`, emailed): the undo mark is not set,
  the undo file is an older one, or the member core cannot be read. Nothing
  is decided and everything waits; the count
  `match_rule_not_ready_<why>` says which.
- **Two member numbers that differ only in capitals or spaces**
  (`match_member_number_on_two_records`, emailed): staff correct one. Until
  then the sign-up and the new member wait.
- **A doubt beside a sure pair** is dropped only when that pair is linked in
  the same step. Beside a sure pair that nobody links yet it is asked.
- **More AutoCount reads:** each new sign-up or member takes about two to
  four short reads, one or two today.

The AutoCount member import uses the same rule, whatever this setting says: it
makes an online account only for a member nobody online may be, and leaves the
links to the look below ([AutoCount member import](#autocount-member-import-clean-matches-only)).
Not covered: the one-off backfill of older sign-ups, which keeps its own rules.

#### Every morning: the look at everybody

With `match_rule_enabled` on, the first run from 05:00 (Singapore time) reads
every AutoCount member and every online customer and puts the rule on all who
have no link. It finds what no sign-up and no new member leads to: two old
records of one person, or a record that was corrected later.

- **What it writes:** links and questions in the sync's own files on the
  server. Nothing in AutoCount or Shopify, and it never changes a link.
- **Sure pairs** are linked (`match_rule_same_person`), all of them or none.
  More than 20 on one day: none is linked and one alert goes out
  (`match_everybody_too_many_links`). Look at the list and link them by hand,
  below.
- **Doubts** are questions, one per pair, like all others. A pair that was
  answered, undone or is being asked already is left alone. An inactive record
  is asked about only when a sign-up waits.
  The question shows the day the member was made in AutoCount, like a
  question from a sign-up does. It is shown only: nothing is decided with it.
- **A linked record that is gone or inactive** is a question
  (`match_linked_record_gone`) when another record fits. A pair whose question
  was closed by that link is asked again, with this reason.
- **No member is made before it.** A sign-up gets its new member only after a
  complete look that started after the sign-up and after 05:00 that day, took
  it as a waiting sign-up and found nobody who fits, so also when creates do
  not wait for the morning. Until then it waits as
  `match_everybody_waiting`. A sign-up whose sure pair could not be linked
  that day (too many, or an unfinished write) waits too, and so does one that
  fits a number on two records (`match_member_number_on_two_records`) until
  staff correct one of the two. All this also holds for a sign-up that no run
  has seen before the look.
- **Both lists in full, or nothing.** A page that fails, an empty list, or more
  than 300 seconds: no link, no question and no new member, and an alert
  (`match_everybody_not_complete`; the count
  `match_everybody_stopped_by_<why>` says which). Every next run tries again.
  A member list that left out somebody who is there is not in full either
  (`match_everybody_list_short`; how it shows: next section).
  A look that was stopped from outside rests for an hour first.
- **A linked member that is gone from AutoCount** is named once, below.
- **It compares the linked pairs too,** on the same two lists, for the Monday
  list ([The weekly check of the members](#the-weekly-check-of-the-members)).
  That comparison changes nothing, and one that fails
  (`linked_pairs_comparison_failed`) never stops the look.
- **Alerts** of the look are said again by every run until midnight, so an
  email that could not be sent goes out with a later run. Each code is emailed
  once a day.
- **Time:** about 110 to 240 seconds for some 5,000 customers, nearly all of
  it Shopify's rate limit (an estimate from Shopify's published query costs,
  not measured live). Step M3a measures it.

##### A linked member that is gone from AutoCount

A member that is linked to an online customer and is deleted in AutoCount (or
gets another number) leaves the customer linked to nobody: no tag, no
discount, no upgrade. The look names it, as
`linked_member_deleted`.

- **Which:** every link in use of either ledger whose customer is still online
  and whose member is not in the full AutoCount list. An inactive record is
  there, so it is not named. A pair that somebody took apart is not named.
- **Asked again first:** the look asks AutoCount for all those member numbers,
  20 in one read, however many there are. When one of them answers, the list was short (the count
  `linked_member_not_in_list` says how many answered). Then, and when that read
  fails, the look is not complete (`match_everybody_not_complete`): nobody is
  named, linked or asked about, and the next run tries again. When it comes
  back run after run, tell the Controller: no new member is made meanwhile.
- **Once:** one email, with the last 3 digits of the member number and of the
  online customer. It goes out with the first run that can send it and is not on the
  Monday list. `missed-matches` lists it until it closes.
- **It writes nothing by itself:** not in AutoCount, not in Shopify, and no
  link is changed.
- **It closes** when the customer has another link, the link is undone or the
  member is back, at the next look; or when the owner replies DONE. A pair is
  never named a second time.
- **More than 20 at once** may be a member list that is short: none is named,
  and the alert `match_everybody_too_many_members_gone` goes out. All of them
  are asked as above, and one that answers stops the look. Look at the
  list of `match-everybody` (dry run), under `linked_members_gone`, before
  anything else.
- Kept in the tables `gone_member_cases` and `gone_member_closures` of
  `missed_matches.sqlite3`, made with the first one.

What to do (Claude, on the AutoCount server, from the forwarded email):

1. `links --last3 <member's last 3>` gives the refs of the old link. Ask staff
   which record was kept for this person.
2. Take the old link away wherever it is, dry run first: `link-pair --undo`
   for the sync's link, `unlink` in the member core for a claim link. When
   both hold the pair, do both, or step 3 is refused
   (`link_pair_claim_linked`, or `link_pair_customer_linked`).
3. `match-look --last3 <kept record's last 3>` gives its ref. Link the customer
   to it: `link-pair --owner-word INT-AUT268-...`, dry run first.
4. No record was kept: `dismiss-missed-match --customer-ref c-...` with the
   code of the email (dry run, then `--apply`).

**By hand:** `match-everybody` does the same look and prints counts and the
seconds it took. Dry run by default: it writes one private list,
`import_reports\match-everybody-<time>-dry.json` in the state root, with the
customer ID, member number, refs and reason of each pair. That file stays on
the server. `--apply` links the sure pairs and keeps the questions; with more
sure pairs than `--max-links` (default 20) it writes nothing
(`too_many_links`, exit 3). It holds the sync's lock: start it right after a
run ends, because a run that starts meanwhile is refused.

**The first look is always by hand** (step M4). Until it is applied no run
looks, no member is made for a sign-up, and one email a day says
`match_everybody_first_look_missing`. Its questions are old ones and may be
many, so they are not emailed: `missed-matches` only counts them (`backlog`),
and they are on the private list. One goes in the email like any other when
that person signs up, when that member is keyed again, or when it comes up for
a new reason. LINK and NOT SAME work on them as on all others.

The questions:

| Code | Means | What the owner replies |
| --- | --- | --- |
| `match_other_mobile` | same email, another mobile number | LINK or NOT SAME |
| `match_near_mobile_other_name` | same email, the mobile is one digit off (or two digits swapped), and the name is not the same | LINK or NOT SAME |
| `match_name_unsure` | same email, one side has no mobile, and the names do not settle it | LINK or NOT SAME |
| `match_same_mobile_other_name` | same mobile, one side has no email, and the name is not the same | LINK or NOT SAME |
| `match_same_mobile_other_email` | same mobile, another email | LINK or NOT SAME |
| `match_near_mobile` | same name, the mobile is one digit off, and the email is not the same | LINK or NOT SAME |
| `match_other_birthday` | same mobile and name, another birthday month | LINK or NOT SAME |
| `match_email_unclear` | the shop record does not hold one clear email: several in the box, or one typed as the member number | LINK or NOT SAME |
| `match_second_candidate` | the two fit, but so does another record | LINK or NOT SAME |
| `match_record_not_active` | the shop record is inactive or of a type that is not linked | staff correct the record first; or NOT SAME |
| `match_record_ours` | the sync or import made a record for one of them before | LINK or NOT SAME |
| `match_linked_record_gone` | one side is linked to a record that is inactive or gone (a shop record, or an online account) | the old link goes first; or NOT SAME |

- **A member number that holds a phone** counts as a mobile. Spaces, dashes,
  dots and brackets inside it change nothing. With anything else around or
  inside the number (also a character nobody sees), or with a wrong length, it
  is never "the same": it is one digit off, or another number. Up to 9 digits
  alone (the till's own numbers) are no mobile, and a code that starts with a
  letter is one only when a Singapore number stands by itself in it.
- **A letter typed for a digit** (O for 0, l or I for 1) in a number that
  starts with a digit, and digits of another script, are read as digits: a
  doubt, never "the same".
- **A member number typed in two halves** (four digits, a space, four digits;
  also with a dash, dot, comma or slash) is found by the search for each sign-up. The morning's look
  finds any other way of typing it.
- **One line per customer and member**, in the tables `match_questions` and
  `match_answers` of `missed_matches.sqlite3`, made with the first question.
  Until then the file stays as it is. The first reason found stays, but for
  a later one about a side's own link (`match_question_reasons`). The first
  look's questions are marked in `match_backlog`.
- **NOT SAME** (`dismiss-missed-match`) closes that one pair for good and
  nothing else. The pair is never asked again.
- **A link closes it:** a link of either side. For `match_record_ours` only a
  link to the person's own record counts, not the one we made; for
  `match_linked_record_gone` both sides must be linked. A pair whose link was
  undone is not asked again.

#### `link-pair` with the matching rule on

Same command, refs and output style as "Linking a skipped pair" below, but
the owner's yes must be on record for this very pair:

- **An open question** about the pair (the refs of the email work as they
  are), or an open case of the older kind; or
- **`--owner-word INT-AUT268-...`**, the decision record that names the pair.
  It is kept with the link. It also takes a pair found by email, one with no
  mobile number, and the right partner of a side whose wrong link was undone.
- **A pair that was undone or called NOT SAME** needs a word, and a new one
  each time.
- **A pair that staff unlinked in the member core** needs a new word and
  `--reason`: `taken_apart_by_mistake`, `confirmed_same_person`
  or `other`. The reason is kept with the word (table `relink_reasons` of
  `missed_matches.sqlite3`). The member core then looks at the held order
  again; the steps are in [its runbook](member_benefits_runbook.md), section 4,
  "Link a pair again". `--reason` may go with an undone or NOT SAME pair too.
- A pair that has this link already is no change (`already_linked`).

`match-look --last3 123` gives the refs of a pair no run has seen: every
AutoCount member without a link whose number ends in those 3 characters, and
what the rule says about each online customer it may be. It reads only.

Refusals besides those of the next section that are about the refs, a side
that is linked, the member core and an open write:

| Code | Means |
| --- | --- |
| `link_pair_no_question_or_word` | neither an open question nor a word for this pair |
| `link_pair_needs_new_owner_word` | the pair was undone or called NOT SAME: name the new decision |
| `link_pair_owner_word_used` | this word is from before the undo or the NOT SAME |
| `link_pair_owner_word_invalid` | not the number of a decision record |
| `link_pair_owner_word_needs_match_rule` | `--owner-word` or `--reason` with the setting off |
| `link_pair_reason_needed` | staff unlinked this pair in the member core: say why it is linked again |
| `link_pair_reason_not_needed` | `--reason` for a pair that nobody took apart |
| `link_pair_undo_first` | the sync still has its old link of a pair that staff unlinked in the member core; it does not count. `link-pair --undo` first |
| `link_pair_not_the_same_person` | on their data now the rule keeps the two apart |
| `link_pair_record_not_active` | the shop record is inactive or of a type that is not linked: staff correct it first |
| `link_pair_member_unknown` | AutoCount has no member with this ref |

#### Live steps for `match_rule_enabled` (the Controller sends them)

Nothing here runs on merge. The order: O1, M1 (it covers O3), M2 (it is O2),
O4, M3a, M4. M3 only if `older_member_link_enabled` is on; O5 and O6 are not
needed for the matching rule.

| Step | What | Check | Rollback |
|---|---|---|---|
| M1 | n8n, server PC: import the updated `member_sync_error_alert.workflow.json` over the live workflow (dated backup first) | The live Code node lists every `match_...` code, `sign_up_without_member` and `linked_member_deleted`; path and sub-workflow ID as before | Re-import the backup, only while no `match_...` question and no `sign_up_without_member` or `linked_member_deleted` line is open |
| M2 | **Done 26 Dec 2026** (`aa6c4ed`). Move all five member tools in one sitting, with the member core's new start: [member core runbook](member_benefits_runbook.md), section 7, NET. Owner OK word there: "BENEFITS NET RULE" | As there: each task shows its new clone and ends its next run with no new refusal; the member core's `status` says `stop_file_present` true; the sync's `check-config` prints no `match_rule_enabled` | "Undo of the sitting" there, only before O4 |
| M3 | If `older_member_link_enabled` is on: wait until `missed-matches` and the runs show no more `older_member_rechecked`. The rule stops that one-off look | A run without that count | None needed |
| M3a | **After O4:** dry run of the first look on the live book, right after a run ended: `match-everybody` (it writes only its private list; `match_rule_enabled` may be off). Without the undo mark it refuses `match_rule_not_ready_undo_not_ready`, without `member_core_state_root` `match_rule_not_ready_member_core_unreadable` | `would_do` or `too_many_links`, `first_look` true, no alerts, `seconds` under 300: note the number, the import needs it. Read the private list: every pair under `links` is one person. The owner agrees to the number of links | Delete the private list |
| M4 | Dated config backup, then `"match_rule_enabled": true`. At once, before the next run: `match-everybody --apply --max-links <the agreed number>` | `check-config` prints it true; the command says `done` with the agreed number of links; `missed-matches` gives the old questions as `backlog`; the next runs have no `match_rule_not_ready` and no `match_everybody_first_look_missing`; the first run after 05:00 counts `match_everybody_done`; read each `match_rule_same_person` link back in both systems | Remove the line, after the open `match_...` questions of waiting sign-ups are answered ("Undoing M4", below). Waiting sign-ups go on by the older rules at the next run. Undo a wrong link with `link-pair --undo --apply` |
| M5 | The five approved pairs, below | As below | As below |
| M6 | Read back the next day | No `missed_match_unrecorded` and no `missed_matches_failed`; each question in the email is one pair | As M4 |

**Undoing M4.** With the setting off `link-pair` takes no `match_...` question,
and a waiting sign-up goes on by the older rules, which may give that person a
second member. So first:

- **Answer** the open questions of the sign-ups that wait. They are all in the
  email and under `open` in `missed-matches`; runs count these people as
  `match_question_waiting`.
- **Look** at the sign-ups that runs still count as `match_everybody_waiting`
  after the morning's look. Either the look did not take them as a sign-up yet:
  then the next morning's look is enough. Or they fit a record, but there is no
  question about them: link the pair with `match-everybody`, or let staff
  correct the record.
- **After a correction** run `match-everybody --apply`, or wait for the next
  morning's look, and answer what it asks.
- **The setting goes off only when** a run counts nobody as
  `match_everybody_waiting` or `match_question_waiting`, and no longer says
  `match_everybody_too_many_links` or `match_member_number_on_two_records`:
  somebody who signed up today still counts as `waiting_for_staff`.
- **Leave** the old questions of the first look (`backlog` in
  `missed-matches`; there can be hundreds). Nobody waits for them. They stay
  on the private list and can be answered once the setting is on again.

**Moving the clone back** (never to a version from before O2) comes after that,
with the setting out: older code
refuses the key (`sync_config_keys_invalid`). Code from before the look at
everybody does not know the private list: it counts all old questions as open
and emails them. Code from before the matching rule does not list the
questions or the sign-ups without a member.

**M5, the five approved pairs** (same email, no mobile number in the shop
record). The decision record is INT-AUT268-050. Their endings are named only in
the private store: `<LAST3>`. The sixth pair is not in this step. One pair
at a time, on the AutoCount server:

1. Find the refs. Go on only when exactly one member with the expected ending
   shows exactly one online customer, with `email` `same`, `mobile` `empty` and
   `code` `match_name_unsure`. Else stop and tell the Controller.

   ```powershell
   python directlocal\xb_member_sync.py match-look --config <config> --last3 <LAST3>
   ```

2. Dry run. It must say `would_link`, with the same two masked numbers.

   ```powershell
   python directlocal\xb_member_sync.py link-pair --config <config> --customer-ref <CUSTOMER_REF> --member-ref <MEMBER_REF> --owner-word INT-AUT268-050
   ```

3. Apply. It must say `linked`.

   ```powershell
   python directlocal\xb_member_sync.py link-pair --config <config> --customer-ref <CUSTOMER_REF> --member-ref <MEMBER_REF> --owner-word INT-AUT268-050 --apply
   ```

4. Read back: the pair is in the list with today's day and the code
   `owner_link_after_skip`. Running step 3 again says `already_linked`.

   ```powershell
   python directlocal\xb_member_sync.py links --config <config> --last3 <LAST3>
   ```

5. To take one back: `link-pair --undo` with the same two refs (dry run, then
   `--apply`), next section. Linking it again takes a new decision record.

### The weekly check of the members

Owner, 31 Dec 2026 (INT-AUT268-059). Once a week the Monday health email lists
whom a person has to look at. **Nothing is changed by itself**, in AutoCount, in
Shopify or in the links.

**The linked pairs.** The 05:00 look (so only with `match_rule_enabled` on)
compares every linked pair that has both records, every morning, on the lists it
has read anyway. The last comparison is kept in the sync's ledger. A pair is
listed for:

| Code | Means | Which links |
| --- | --- | --- |
| `phone` | both sides have a mobile number, and none is the same | every link |
| `email` | both sides have an email, and they are not the same | every link |
| `name` | the names do not fit | earlier links that today's rule would have asked about |
| `birthday` | another birth month | as `name` |
| `nothing_same` | no phone or email is on both sides, so nothing shows that it is one person | every link |
| `second_person` | the two fit, but another record fits one of them as well | as `name` |

- **Earlier links** are the ones that the older rules made by a match (the sync's
  and the member core's). A link that a person made, that today's rule made, or
  whose one record a tool made from the other is listed for `phone`, `email` and
  `nothing_same` only.
- **A misspelt email address** is not listed (INT-AUT268-051): the same name
  before the `@`, and an address like `gmial.com` for `gmail.com`. It is counted
  as `misspelt_domains`.

**The online customers.** `coverage` ([above](#coverage-check-read-only-any-day)
for its classes) counts the customers with a member tag. The ones that are not
linked and are not the live sync's own work are for a person.

**The job.** Task `\XB\XB-MemberWatch` on the AutoCount server, every Monday at
06:20, with the sync's own live config: between two sync runs, because both use the
same Shopify app and so share its rate limit. It reads the kept comparison and runs the
count (Shopify reads only, no AutoCount session, no lock), and writes one
`last_run_status.json` into its Drive folder: counts, codes and, for the first
ten pairs, the last three characters of both numbers. The health check puts it in
the Monday email ([Weekly member
check](../daily_health_check.md#weekly-member-check)). No alert goes out for a
week in which nobody has to look. When a part cannot be read, the other part is
still in the email, and the job's own row says which code stopped it.

**What to do with the list** (Claude, on the AutoCount server, from the
forwarded email):

1. The pairs with their refs, also those after the first ten (read only, no
   login):

   ```powershell
   python directlocal\xb_member_sync.py linked-pairs --config <config>
   ```

2. To give staff the full numbers, run `match-everybody` without `--apply`,
   right after a sync run ended. Its private list on the server has them under
   `linked_pairs`. That file stays on the server.
3. Staff look at both records. Three endings:
   - **One of the two is out of date:** staff correct it. The next morning the
     pair is no longer listed.
   - **Not one person:** take the link away ([`link-pair
     --undo`](#linking-a-skipped-pair-link-pair-owner-22-dec-2026), `unlink` in
     the member core for a claim link; dry run first).
   - **One person, and it stays as it is:** note that. The pair is not listed
     again until one of the compared details changes. Dry run first, then
     `--apply`:

     ```powershell
     python directlocal\xb_member_sync.py looked-at --config <config> --customer-ref c-... --member-ref m-...
     ```

4. The online customers: `coverage` gives the refs with the class (`refs`; not
   for `gap`, whose people a dry run of `backfill-registrations` lists), and
   its section says what to do for each class. One that stays as it is:
   `looked-at` with `--customer-ref` alone. All that the count shows now:
   `--every-customer`. Both count again first, are a dry run without `--apply`,
   and tell a customer again once its class changes.

`looked-at` writes only the sync's own file (table `looked_at` of
`missed_matches.sqlite3`, never changed or deleted). It holds the sync's lock:
start it right after a run ends.

| Code | Means | Do |
| --- | --- | --- |
| `linked_pairs_not_compared` | no morning look has compared the pairs yet | wait for the next 05:00 look; `match_rule_enabled` must be on |
| `linked_pair_not_listed` | that pair is not in the last comparison | run `linked-pairs` again and take the refs from there |
| `linked_pair_ref_invalid` | a ref is missing or is not `c-...` / `m-...` | correct the command |
| `looked_at_customer_not_listed` | the count does not show that customer | nothing to note; it is linked, or it lost its tag |
| `comparison_old` (health email) | the 05:00 look has not compared for more than 36 hours | look at `match_everybody_...` and `linked_pairs_comparison_failed` in `digest` |
| `run_failed` (health email) with a `shopify_...`, `sync_ledger_...`, `member_core_ledger_...` or `..._missing` code | that part could not be read | the table of step V1 [below](#autocount-member-import-clean-matches-only) has the same codes; then start the task once by hand |

#### Live steps for the weekly check (the Controller sends them)

Nothing here runs on merge. Each step has its own owner OK. No new right in
Shopify or AutoCount, no new settings key, no new ledger version and no n8n
change beside HV1.

**W1 has a last date:** before the first `void-import-link --apply`, and before
the S$300 online upgrade is switched on, whichever comes first. Until then a lost
`link_voids.sqlite3` is not noticed. W2 to W7 can come later.

| Step | What | Check | Rollback |
| --- | --- | --- | --- |
| W0 | Read only, on the AutoCount server: the clone of every member task; `digest` of the sync, from its clone of today, with its `links`, `link_undos` and `link_voids`; which of the three files are in the state root; `check-config`; **whether the sync's one-minute probe is registered** (`Get-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-MemberSync-Probe' -ErrorAction SilentlyContinue`), and if so its state and `probe_wake_enabled` | Write down the answer about the probe. Registered, switched on and allowed to wake: it can start a sync run in the minute of the weekly count, at any start time, and both share one rate limit. The cost is at most one error email and new members 15 minutes later, so it stops nothing. `match_rule_enabled` prints true, else the pairs are not compared: say so and stop before W3. `link_voids.sqlite3` is not there and was never made (the records show no `link-void-readers-ready --apply`), or it is there and its counts are written down. It should be there and is not: stop, tell the Controller | None (read only) |
| W1 | **Every member tool in one sitting to one new pinned clone** at the merge commit or later: the sync with its error alert, the member core, the tags, the removals and XT till status ([member core runbook](member_benefits_runbook.md), "ONE LINK ANSWER": if that move was not made yet, this one is that move). **Dry run first,** all from the new clone while the old one still runs: `check-config` of each tool with its live config, the sync's `digest` (it reads only; `status` opens the ledger like a run and would already write the notes), and the re-point of each task without `-Apply` ([pinned clones](vm_pinned_clones_runbook.md), steps 5 and 6). Then one task at a time, the sync first | Each task shows the new clone and ends its next run with no new refusal. The sync's `digest` prints the same counts as in W0, but for what that run did. The ledger has the note of each file that is there (the read-only line in the member core runbook) | Re-point every task back with the lines the re-point printed. No file or setting has to be put back: older code does not read the new notes. After the first void, no tool goes back |
| W2 | The next morning, read only: the sync's first run after 05:00 | `match_everybody_done`, `linked_pairs_compared` near the number of links, `linked_pairs_differ`, and no `linked_pairs_comparison_failed`. The look's seconds stay under 300 | None needed: it changes no link |
| W3 | The first list, by hand: `linked-pairs`, then `coverage` with the live config. Staff look at the pairs. The customers are old cases and may be many: when the owner agrees that they stay for now, `looked-at --every-customer` (dry run, read the classes, then `--apply`), so the first Monday email has only new ones | `coverage` ends with exit 0 and its `to_look_at`; after `--apply` it is 0 | None needed: a noted case comes back by itself when its details or class change. Before the first note, keep a dated copy of `missed_matches.sqlite3` with its `-wal` file |
| W4 | Step HV1 of the [health check](../daily_health_check.md#weekly-member-check) (n8n and the server PC), and the new Drive status folder on the AutoCount server, outside every state root | As there | As there |
| W5 | Register the task from the clone of W1. Dry run first (the default): `scripts\install_member_watch_task.ps1` with the sync task's account, `-ConfigPath` (the sync's live config), `-StatusDir` and `-PythonExe`; read the printed XML. Then the same with `-Register` (the owner types the task password). Start it once by hand | The dry run changes nothing. After the start: last result 0, and `last_run_status.json` with both codes `ok`. Last result 1 with a code: the table above | `Unregister-ScheduledTask` for `\XB\XB-MemberWatch`; delete nothing else |
| W6 | Step HV2 of the health check, once the file is visible on the server PC | As there | As there |
| W7 | Read back the next Monday: the email, and `linked-pairs` and `coverage` beside it | The email's numbers are the ones of the two commands | None needed |

**Switched off:** `Disable-ScheduledTask` for `\XB\XB-MemberWatch`, and
`member_watch` set to `off` in the health check's settings the same day. The
05:00 look goes on comparing; nobody is told.

### Linking a skipped pair (`link-pair`, owner, 22 Dec 2026)

`link-pair` links one named AutoCount member and one named Shopify customer
that the sync skipped with `memberno_exists_outside_window` or
`created_time_missing`, on the owner's word (with `match_rule_enabled` on,
which pairs it takes is in the section above). It does exactly what a normal
match does and nothing more: one link (origin `matched`, code
`owner_link_after_skip`) under the ledger lock, and the skipped rows marked
done. It reads Shopify and AutoCount only: no AutoCount write, no MemberType
change, no Shopify write.

```powershell
python directlocal\xb_member_sync.py link-pair --config <config> --customer-ref c-... --member-ref m-...
python directlocal\xb_member_sync.py link-pair --config <config> --customer-ref c-... --member-ref m-... --apply
```

The refs are the keyed refs from the missed-match email, the digest or
`missed-matches`. Dry run by default and at any time: it prints the refs,
the masked numbers, the skip codes, both days and whether the names partly
match. `--apply` works only after the undo readers-ready mark (below), takes
the writer lock, adds the link and reads it back (`result` `linked`).
Refusals, each with its own code (exit 2):

| Code | Means |
| --- | --- |
| `link_pair_ref_invalid` | a ref is missing or not `c-`/`m-` + 20 hex |
| `link_pair_undo_readers_not_ready` | `--apply` (or `--undo --apply`) before `link-undo-readers-ready` |
| `link_pair_member_core_unset` | `member_core_state_root` is not set, so the member core's claim links cannot be checked |
| `link_pair_customer_unknown` | no sign-up in this ledger, its cases or the member's phone search has this ref |
| `link_pair_customer_not_found` | Shopify has no such customer now |
| `link_pair_phone_missing` | the customer has no usable mobile number |
| `link_pair_phone_not_member_no` | no AutoCount MemberNo is exactly that mobile number (however typed after a `+`), and the named member does not hold it as its mobile number |
| `link_pair_memberno_conflict` | both number forms are MemberNos in AutoCount |
| `link_pair_member_mismatch` | the member with that MemberNo is not the named member |
| `link_pair_not_skipped` | the pair was not skipped with one of the two codes (nor undone before) |
| `link_pair_undone_pair_differs` | the customer or the member had a link that was undone, with another partner: it is linked again only to that partner |
| `link_pair_dismissed` | the owner said NOT SAME for this sign-up's same-number case; only with `match_rule_enabled` on can a new decision record link it |
| `link_pair_customer_linked`, `link_pair_member_linked` | either side is already linked in this ledger |
| `link_pair_claim_linked` | either side has an active claim link in the member core |
| `link_pair_unlinked_by_staff` | staff unlinked this pair in the member core before; only with `match_rule_enabled` on can a new decision record and a reason link it again |
| `link_pair_open_write` | a write for either side may still land, or the sync made this member for a link that was not undone |
| `link_pair_link_conflict` | the link cannot be added (for example a customer whose link was voided) |
| `link_pair_read_back_failed` | the link was not read back as written |

**Undo (owner decision INT-AUT268-008), for every kind of link.** A
link row is never changed or deleted; an undo is its own record in
`link_undos.sqlite3` beside the ledger, read by the one shared link reader,
so every member tool (the digest, coverage, the missed-match list, the tags
tool, the member core and the probe) treats both sides as unlinked from
then on.

```powershell
python directlocal\xb_member_sync.py link-pair --config <config> --undo --customer-ref c-... --member-ref m-...
python directlocal\xb_member_sync.py link-pair --config <config> --undo --customer-ref c-... --member-ref m-... --apply
```

- Any link is undone this way, however it was made: by the match window, by a
  name, by the first-link pass, by a create, by the older-member rule or by
  hand. The output shows how (`link_code`, `link_origin`).
- **Where the two refs are:** `links` lists every link in use, newest first,
  with both refs, the last 3 characters of the member number and of the
  Shopify customer ID, how the link was made and its day. Add `--last3 123` to
  see only the links whose member number or customer ID ends in those 3
  characters. It is read-only (no lock, no login), lists at most 200 and
  always gives the full `count`. Match the day and both endings before an
  undo, and keep the undo's output: it shows the refs that link the pair again.
- Dry run any time (`would_undo`); `--apply` only after the
  readers-ready mark, under the writer lock, read back (`result` `undone`).
  Refusals: `link_pair_ref_invalid`, `link_pair_member_core_unset`,
  `link_pair_undo_readers_not_ready`, `link_pair_undo_link_unknown` (no
  link, or already undone), `link_pair_member_mismatch`,
  `link_pair_undo_file_old` (the undo file was made by an older commit that
  undid only some links), `link_pair_open_write`.
- With `match_rule_enabled` on, "`link-pair` with the matching rule on" above
  says who may be linked after an undo, also another partner and a pair
  without a mobile number. The next point is about the setting off.
- After an undo the sync itself keeps both sides held: it never links
  either again, never creates a member for the customer and never decides
  the pair again. If the pair had a same-number case, it opens again (the
  owner can then reply NOT SAME); a pair skipped before cases were kept has
  none, so its undo opens no case and sends no email. In the sync, only another
  explicit `link-pair` links the pair again
  (skip code `link_undone`), at most once more; that link can be undone too. It
  needs the sign-up's mobile number: a link made by email alone, of a customer
  with no mobile number, cannot be made again this way.
- **The member core leaves the pair alone too:** a later order of S$300 or
  more is held for staff (`claim_pair_unlinked`, one `claim_needs_review`
  alert) until somebody links the pair again with `link-pair`. That is so for a
  customer who signed up, also when the member core still has a claim for the
  pair. Without the sign-up mark the order is not held: it counts for nobody
  and settles as `not_signed_up`. The customer may
  still be claimed to another member, and the member to another customer.
- **A pair called NOT SAME is held in the same way, but `link-pair` does not
  simply take it back.** With `match_rule_enabled` off it refuses a same-number
  pair (`link_pair_dismissed`), so the order stays held and staff upgrade by
  hand if it is due. With the setting on it links the pair on a new decision
  record (`--owner-word`).
- **The tags and the discount come off by themselves:** the next `apply` run of
  the tags tool takes both member tags off the customer, and the online
  discounts follow the tags. The output says so (`tags_and_discount`:
  `come_off_at_next_tags_run`), or `kept_by_member_core_claim` when the member
  core holds a claim for the customer on another member: unlink that there
  first. A claim that is left on this same pair keeps nothing.
- **Undo the birthday month first.** If the birthday fill tool wrote the month
  on the Shopify customer, undo that month before the link
  ([its runbook](member_birthday_fill_runbook.md), section 5). After the link is
  undone that tool no longer touches the customer, and the month must be
  cleared by hand in the Shopify admin.
- **What an undo does not take back** (listed in its output as
  `not_taken_back`): anything a tool already did from the link in its own
  system, namely a claim in the member core and any AutoCount change
  (MemberType, or the sign-up's email: the member core takes that one back
  itself on its next run when its email step is on, else with `email-undo`), and
  the birthday month in Shopify (above). The
  output's `seen` shows what the sync can see of those: whether the member
  core holds a claim for either side, and the sync's own writes for either
  side since the link. Check and reverse those by hand.

**The readers-ready mark.** `link-undo-readers-ready --apply` makes the undo
file. Tools on an older commit never read it and would still see an undone
link, so the mark is set only after every member tool runs the merged
commit; until then `link-pair --apply` and `--undo --apply` refuse, so no
pair is ever linked while a wrong link could not be undone everywhere.
`link-undo-readers-ready` without `--apply` shows whether it is set:
`readers_ready` false before the mark, true after it.

**Live step P1-P4 (VM, owner-approved pairs; after this change is merged;
the Controller sends it).** For each pair the owner approved (the two of 22
December 2026 are named only in the private mailbox: `<CUSTOMER_REF_1>` with
`<MEMBER_REF_1>`, `<CUSTOMER_REF_2>` with `<MEMBER_REF_2>`):

| Step | What | Check | Rollback |
|---|---|---|---|
| P1 | Move every member tool the VM runs to the merged commit, as step O2 above: the sync task and its alert wrapper (the probe and the digest run from the same clone), the daily summary if it is switched on again, and the tags tool, the member core, the removals tool and XT till status where installed | Each task's action points at the merged commit's clone; the next sync run ends `completed` or `completed_with_alerts` with no new refusal code | Repin back to the previous commit (P2 not yet run) |
| P2 | When every task of P1 has ended a run on its new clone with no new refusal: `link-undo-readers-ready --config <live>`, then the same with `--apply`. Before P3, `check-config` on the live config must show `member_core_state_root_set: true`; if not, set `member_core_state_root` to the member core's state root first (a dated config backup, that line only), or every `link-pair` refuses `link_pair_member_core_unset` | Before `--apply`: `status` `ok`, `readers_ready` false, no `link_undos.sqlite3` in the state root. After it, without `--apply`: `readers_ready` true, and `link_undos.sqlite3` exists in the state root; `check-config` shows `member_core_state_root_set: true` | None needed for the mark: the file only enables `link-pair`; never repin a member tool below this commit afterwards. For a config change, put the backup back |
| P3 | `link-pair` dry run for each pair, then `--apply` for each | The dry run shows `would_link`, the expected masked numbers and skip codes; the apply shows `result` `linked`; `missed-matches` no longer lists the pair; `digest --hours 1` shows `links` up by the number of pairs | `link-pair --undo ... --apply` for that pair: `result` `undone`, `digest` `link_undos.undos` up by 1; then hand-check the `not_taken_back` list. The two pairs of 22 December 2026 were skipped before missed-match cases were kept, so their undo opens no case and sends no email: record the undo in the mailbox by hand |
| P4 | Read back the next day | The daily check sees no alert for either pair; the tags tool and the member core treat both members as linked | As P3 |

### Initial link: existing customers first (round 7c, one-off)

Run on the VM before the first Shopify -> AC2 run (that direction alerts
`initial_link_not_complete` and does nothing until it is done):

1. Dry run (the default; writes no link, only its own progress mark):
   `python directlocal\xb_member_sync.py initial-link --config <config>`.
   It reads every Shopify customer, takes those made before
   `shopify_cutover_utc` (any tag; Customer.createdAt), looks their phone up in AC2 by MemberNo only
   (`65` + 8 digits, or the 8 digits), and reports `initial_link_would_link`,
   `initial_link_no_phone`, `initial_link_no_member`,
   `initial_link_already_linked`, `initial_link_held_by_open_write` and the
   alert `initial_link_member_no_conflict`, with `refs` holding each
   customer ref and the MemberNo masked to its last 3 characters. `complete`
   says whether the pass reached the end; run again until it does.
2. The Owner reviews the counts and approves the apply step, then sets
   `initial_link_enabled: true`.
3. Apply: the same command with `--apply` (refused with
   `initial_link_disabled` while the setting is off, before any login or
   read). It writes only ledger links (origin `matched`, code
   `initial_link_member_no`): no AC2 or Shopify write, no field change, no
   time or name rule. A conflict (both forms of the number in AC2, or the
   member already linked to another customer) alerts and is never merged.
   Run until `complete` is true; that pass opens Shopify -> AC2.
4. Set `initial_link_enabled` back to `false`.

### Backfill of older sign-ups (#155 slice BF1, one-off)

The live sync creates an AutoCount member only for a sign-up made on or
after `shopify_cutover_utc`; older sign-ups were only linked where a member
with the same phone already existed (the initial link). The owner decided
on 11 and 12 November 2026 that both member lists are synced up completely.
`backfill-registrations` brings in the older `member-mg` sign-ups; the
read-only `coverage` command proves the result. External effect of an
applied batch: new `GUEST` members in AutoCount, each visible at the tills.
Nothing is sent to Shopify and nothing is sent to any customer.

**The rules** (G0 two-way backfill plan, sections 2.1 to 2.4, and the
Controller's decisions):

| Customer (tagged `member-mg`, signed up before the cutover, not linked) | Result | Code |
|---|---|---|
| Phone is in no AutoCount member | Created: MemberNo = the phone (`65` + 8 digits, or a foreign number in full), the configured create type (live: `GUEST`), no expiry, RegisterDate = the sign-up date, DOB from the configured birthday field. Through the unchanged write-once child, profile `sync_p1` | `backfill_ac2_member_created` |
| One member's MemberNo is exactly the phone (or its 8 digits), and its MobilePhone is blank, unusable or the same number | Linked, no time window, no name rule | `backfill_linked` + `backfill_member_no` |
| One member's MemberNo is exactly the phone, but its own MobilePhone is a usable, different number | Held for a person (backfill only; the 15-minute run and `initial-link` keep their rule) | `backfill_member_no_phone_differs` |
| One member holds the phone in MobilePhone or inside a longer MemberNo, same name (the 2-word rule) | Linked | `backfill_linked` + `backfill_phone_and_name` |
| The phone is held under another name (a shared family phone) | Held for a person (never the fallback number) | `backfill_shared_phone` |
| Two members hold it under the same name | Held | `backfill_phone_on_multiple_records` |
| Both forms of the number are MemberNos | Held | `backfill_memberno_conflict` |
| Also carries a legacy tag (`member-legacy` or `XB Member`, any case, spaces trimmed), no member found | Held: never created by a tool | `backfill_legacy_needs_person` |
| No phone; malformed phone; no name; no sign-up time | Held, before any AutoCount lookup | `backfill_no_phone`, `backfill_phone_invalid`, `backfill_no_name`, `backfill_signup_time_missing` |
| The member it would link or create is already linked to another customer (this ledger, the member core's active claim links, or earlier in the same call) | Held | `backfill_member_linked_elsewhere` |
| Staff unlinked exactly this customer and this member in the member core (a voided claim link) | Held for a person: never linked again by a tool (the member core refuses the pair too) | `backfill_claim_pair_unlinked` |
| A text field AutoCount cannot store exactly | Held | `backfill_text_unstorable` |
| Already linked (this ledger, or a claim link) | Skipped, no lookup | `backfill_already_linked`, `backfill_claim_linked` |
| An open (INTENT or UNCERTAIN) write for the customer, or for the MemberNo | Held, never re-sent | `backfill_held_by_open_write`, `backfill_member_held_by_open_write` |
| Signed up on or after the cutover | Left to the live sync | `backfill_signed_up_after_cutover` |

The sign-up time is the live rule's: the `membership.start_date` metafield's
creation time, else Customer.createdAt. That metafield was created at the
cutover, so for older sign-ups it is Customer.createdAt, which is also the
RegisterDate (an account made before the sign-up gives an earlier date).
Customers with a legacy tag but no `member-mg` tag are not read by the
backfill; `coverage` lists those tagged `member-legacy` for a person. The
legacy tags are a fixed list in the code (no setting): a link can never be
removed, so a customer the store treats as legacy is never created as a new
member. Email is never read.

**Bounds, per call.** At most `--max` creates (1 to `max_writes_per_run`,
default 1; anything else is `backfill_max_invalid`, before any login); never
a create while the ledger holds 4 x `max_writes_per_run` writes or more in
the last 60 minutes (the daily summary's hourly allowance; at the live
`max_writes_per_run` of 5 that is 20, so the email never stops with
`writes_over_cap`); at most `max_shopify_customers_per_run` customers looked
up in AutoCount (one sign-in each); creates also need the live
`ac2_create_enabled`. A call stops (`stopped`) before the next customer when
`STOP` exists in the sync's state root (`stop_file_present`), when a bound is
reached (`backfill_max_reached`, `backfill_hour_cap_reached`,
`backfill_lookup_budget_reached`, `ac2_create_disabled`), and after any
create that is not verified (`backfill_create_not_written`,
`backfill_create_uncertain`; exit 3, an operator looks first). A Shopify read
that does not reach the last page decides nothing
(`backfill_read_incomplete`, exit 3; raise `shopify_max_pages` in the
backfill's config copy). The backfill raises no alert: counts only, so the
daily summary's expected-alert list is unchanged.

**Resumable.** Customers are taken in customer-number order after the mode's
cursor (`backfill_registrations_cursor`, or `..._dry_run_cursor` for a dry
run). A call that reaches the end clears its cursor; an applied one also sets
`backfill_registrations_completed_at`. A customer once linked or created is
skipped by every later call; an uncertain write is held, never re-sent (the
15-minute run's existing resolution links it when it is found).

**What it records.** A dry run writes only its cursor. An applied call writes
its links (origin `matched`, or `created_in_ac2` for a create), its `writes`
rows, the cursor and one `runs` row of its own kind (`run_id` starting
`backfill-`, summary `"kind": "backfill_registrations"`, counts, no alerts,
keyed refs with masked MemberNos), so a later summary can show "backfill: N".
`digest` already adds its counts (for example `backfill_ac2_member_created`)
and its writes per hour. No schema change (v3): the ledger still opens under
the commit the 15-minute task runs.

**Effect on the 15-minute run after creates.** Members the backfill creates
are `created_in_ac2` links, so the run's possible-duplicate watch checks the
10 newest of them made in the last 7 days, two lookups each, on every run.
Until 7 days after the last create, each run may take up to 20 more
AutoCount sign-ins. Step 6 of the procedure checks the run times after the
pilot and after each sitting, and says when to stop batching.

#### Procedure (attended, owner OK for each step)

Prerequisites: the slice is merged; the birthday field setting on the live
sync is fixed (G0 step 1); the dry run's counts are reviewed.

1. Clone the merged commit into its own folder on the VM (never the
   15-minute task's clone). Copy the live config to a private file of the
   backfill's own; in that copy only, set `backfill_registrations_enabled`
   (`false` for the dry run), `member_core_state_root` (the member core's
   root, from 17 November), and if needed `shopify_max_pages` (enough pages
   for every `member-mg` customer, 50 a page). The state root stays the
   sync's own (the links must land in its ledger). **Never put either BF1 key
   into the live config the 15-minute task reads**: a commit older than this
   slice refuses unknown keys and the task would stop with
   `sync_config_keys_invalid`. `check-config` on the copy.
2. Pause the 15-minute task (`\XB\XB-MemberSync`) and, from 17 November,
   the member tool's task (`\XB\XB-MemberBenefits`, it signs in with the
   same AutoCount user). Wait until neither is running. The ledger lock
   refuses a second process anyway.
3. Dry run: `backfill-registrations --config <copy>` until `complete` is
   true (each call looks up at most `max_shopify_customers_per_run`
   customers). The first call's `population` is the exact join: every
   `member-mg` customer, by class before any lookup (`backfill_needs_lookup`
   is the gap the batches work on). Read `counts` and `refs` (codes, keyed
   refs, masked MemberNos). **Live check of the search here:** the backfill
   searches only `tag:'member-mg'` (no date filter); `population.tagged`
   must equal the admin's count of customers tagged `member-mg`
   (Customers, filter by tag). If it does not, stop. From 17 November the
   output must say `"member_core_ledger": "read"`; `"not_configured"` is a
   stop (set `member_core_state_root` in the copy).
4. Resume both tasks between sittings.
5. Pilot: set `backfill_registrations_enabled: true` in the copy, pause the
   tasks, `backfill-registrations --apply --max 3 --config <copy>`. Check each
   created member in AutoCount by hand (masked MemberNo in `refs`): type
   `GUEST`, no expiry, RegisterDate the sign-up date, name and mobile right.
   Check links count in `status`. Resume the tasks.
6. **Run-time check, after the pilot and after each sitting.** With both
   tasks resumed, wait about an hour, then run
   `digest --hours 1 --config <live config>`: that window holds only
   15-minute runs. If `runs.duration_seconds_max` is above about 300 s (the
   task is stopped at 600 s), stop batching until 7 days after the last
   create, then check again. Do not use the daily summary for this check:
   its run durations include the backfill's own calls.
7. Batches: `--apply --max 5`, at most 4 calls in a clock hour (20 creates;
   the code refuses more in any 60 minutes), tasks paused for each sitting,
   until `complete` is true. End each sitting with headroom for the
   15-minute run's own writes: keep the sitting's last hour at 15 creates or
   fewer (the daily summary counts both in the same clock hour). Exit 3 or
   any `stopped` other than a bound: stop and look before the next call.
   After each sitting, step 6.
8. To stop at once: create an empty file `STOP` in the sync's state root;
   the call stops before the next customer. Delete it before the next call.
9. When done: `backfill_registrations_enabled` back to `false` in the copy;
   resume both tasks; next morning, read the daily summary.

**A wrong member** (created for the wrong person, or a duplicate staff then
keyed): staff make the member inactive by hand in AutoCount. The tool never
deletes or updates a member, and a link can never be removed.

#### Coverage check (read-only, any day)

`coverage --config <config>` reads the customers tagged `member-mg` or
`member-legacy` (Shopify reads only; the session's one mutation is switched
off), this sync's ledger read-only (no lock, no migration, no write) and, when
`member_core_state_root` is set, the member core's claim links read-only
(active links from its `active_claim_links` view; a voided link is history,
never a link; a ledger version other than 2 is refused with
`member_core_ledger_version_unknown`). It opens no AutoCount session and writes nothing to either ledger, AutoCount or
Shopify (with `token_cache` `dpapi_current_user` the Shopify token cache in
the state root may be refreshed, as for every command). It needs no paused
task.

**It reads every page** of both tags, however many customers there are, with any
config; `shopify_max_pages` does not bound it. It has 10 minutes for each tag. A
page that fails, or more time than that, is a refusal (exit 2, for example
`poller_time_budget_exceeded`), never a count of a part. The backfill of older
sign-ups still stops at `shopify_max_pages` x 50 (at most 2,000).

- `shopify.classes`: every tagged customer in exactly one class, adding up
  to `tagged_total`: `linked`, `linked_claim_only` (an active member core
  claim only), `open_write`, `claim_unlinked_not_linked` (staff unlinked a
  claim of this customer in the member core and it has no active link
  anywhere: a person decides), `legacy_not_linked` (a legacy tag, no `member-mg`), `after_cutover_not_linked`
  (the live sync's own), the person classes of the table above (no phone,
  malformed phone, no name, no sign-up time, and each customer's latest hold
  from the applied backfill calls), and `gap` (signed up before the
  cutover, usable phone, not linked, not held: the backfill's remaining
  work).
- `ac2.classes`: every linked member in exactly one class, adding up to
  `linked_members_total`: `linked_both` (the same customer in both ledgers),
  `linked_sync_only`, `linked_claim_only`, `linked_conflict` (two
  customers); plus `customers_linked_to_two_members`. The members the book
  holds are not read (`members_in_book: "not_read"`): the daily summary
  email gives the member totals per type.
- `complete` is true when `gap`, `after_cutover_not_linked`, `open_write`
  and `claim_unlinked_not_linked` are 0 and there is no conflict on either
  side. Everyone else is on a named
  list.
- `to_look_at`: what a person has to look at now. `customers` with their
  `classes` (every class but `linked`, `linked_claim_only`,
  `after_cutover_not_linked` and `open_write`, and without the ones a person
  looked at and left, which are counted in `looked_at`), and `linked_twice`
  (`linked_conflict` and `customers_linked_to_two_members`).
- `refs`: keyed customer refs and the code for every customer outside the
  linked, gap and after-cutover classes (at most 200). `refs_truncated` is
  true when more customers than that are listed in those classes: the counts
  in `shopify.classes` are still whole, but the list is not; work through
  the listed ones and run `coverage` again.

**The weekly list for a person.** The job of [The weekly check of the
members](#the-weekly-check-of-the-members) runs this count every Monday and puts
the classes with their counts in the health email. Run `coverage` by hand for
the refs, and give them to the person who fixes them: for a conflict
pair, decide in AutoCount which record is real and give the other a new code,
then the next backfill pass links the customer; for no phone, get the number
from the customer and key the member (the sync links it); for a legacy member
or a shared phone, a person decides whether to key or link by hand.

### Backfill of AutoCount members to Shopify (#155 slice BF2a, one-off)

**Cancelled by the owner on 22 Nov 2026; not run.** On 1 Dec 2026 the owner
approved importing existing AutoCount members with this same command, clean
matches only (member journey): see [AutoCount member import](#autocount-member-import-clean-matches-only)
below, which tightens the rules in this table and replaces the procedure at
the end of this section. S6 (creates from the live 15-minute run) stays off.

`backfill-members` makes an online account (only with an email) for every
in-scope AutoCount member nobody online may be, by the matching rule
(INT-AUT268-042). It makes no link: a sure pair is left for the morning's
look at everybody, and any doubt is held for a person. It is attended and
one-off. S6 (the live 15-minute run) sends the same create. BF2b gives the daily summary
"creates are on" (`shopify_creates_expected`), the declared backfill window,
and the backfill its own larger caps (below).

**Who is in scope** (`shopify_create_member_types`, default `MEMBER` and
`GUEST`): `IsActive` = `T`, and ExpiryDate blank, before 2001-01-01 (a
placeholder) or today (Singapore date) or later. `Default`, any other type,
inactive, expired, or a row without a type: counted only (the next pass
picks a `Default` member up after the type move).

**Both lists first.** Every call reads every online customer and every member,
with the same 300 seconds as the morning's look, and puts the matching rule on
all who have no link. A list that is empty or not complete stops the call
(`bf2_read_incomplete`, exit 3): nothing is decided on part of a list.

**Rules, in order** (counts and masked refs; nobody anyone online may be gets
an account):

| # | Case | Result | Code |
|---|---|---|---|
| A1 | Linked in this ledger (a link that was undone: B2) | count | `bf2_already_linked` |
| A2 | Active member core claim | count | `bf2_claim_linked` |
| A3 | Open write (INTENT, UNCERTAIN, DONE) | hold, never re-sent | `bf2_member_held_by_open_write` |
| A4 | Out of scope | count | `bf2_out_of_scope_type`, `_inactive`, `_expired` |
| A5 | No usable phone and nothing typed as an email | person | `bf2_no_contact` |
| A6 | Email shared with another member (capitals, spaces and stray signs around it do not matter) | person | `bf2_email_shared_in_ac2` |
| A8 | Both forms of the number are MemberNos (or two MemberNos with the same key) | person | `bf2_memberno_conflict` |
| A7 | Phone shared with another member (the sync's phone rule, or that member's `+` member number even when their MobilePhone is another number), or a foreign member number made from another member's number: a digit 2-9 added, or a Singapore number with digits added (member import) | person | `bf2_phone_shared_in_ac2` |
| A9 | Name blank, over 255 characters or with a control character | person | `bf2_no_name` |
| H7 | A `MEMBER` whose expiry is blank, not a date, or before 2020-01-01 (member import; checked right after the type and active checks, before the expiry rule) | person | `bf2_member_expiry_unreadable` |
| H5 | A placeholder email: local part (any case) `na`, `nil`, `none`, `no`, `noemail`, `nomail`, `null`, `test`, `xxx`, `abc`, `-` or `.`, or a domain listed in `import_refused_email_domains` (member import) | person; no account on it | `bf2_email_placeholder` |
| H6 | A placeholder name (any case, spaces collapsed): `cash`, `cash sales`, `walk in`, `walkin`, `customer`, `guest`, `member`, `test`, `staff`, `na`, `nil` (member import) | person | `bf2_name_placeholder` |
| A10 | Shopify refused an earlier create for exactly this member's current name, email and phone (BF2b, G2 LATER 3) | person, never re-sent; the class is counted (`shopify_user_errors_email`, `_phone`, `_metafield`, `_other`) | `bf2_create_rejected_held` |
| B1 | The rule is sure of one online customer ("Link" in "The matching rule" above) | count; the morning's look links them | `bf2_left_for_morning_look` |
| B2 | A pair of this member was called NOT SAME or undone, in this sync or in the member core. The member stays held on every pass, also when that online account is deleted later | person | `bf2_pair_answered` |
| B3 | A question about this member is open, or the rule would ask one (same mobile and another email, same email and another mobile, almost the same number, and so on) | person | `bf2_match_question` |
| B4 | The customer who fits is linked to another member (either ledger), or is the account this call just made for another member | person | `bf2_customer_linked_elsewhere` |
| D1 | Nobody online may be this member, nothing typed as an email | count, never created (owner 12 Nov) | `bf2_phone_only_not_created` |
| D7 | An email is typed, but not cleanly: any sign or line break beside it, also one nobody sees, a second address in the box (`name@example.com ;`), or an `@` without a clean email (`name@example,com`), with or without a mobile. Also a character after the `@` that no domain can hold, such as an underscore: Shopify refuses such an email, and that would stop the import. Plain spaces at the ends alone do not matter | person; staff correct the email | `bf2_email_stray_sign` |
| D2 | As D1, decline marker (or the row did not say) | never created | `bf2_declined_not_created` |
| D3 | As D1, the member's uncertain create was settled in this call | wait for the next call | `bf2_member_linked_elsewhere` |
| D8 | The search right before the create finds the mobile or the email with somebody (an account made after the list was read, or somebody online with the same email and another name) | person; asked again in the next pass, not the next call. In the second case the member stays held until staff enter another email | `bf2_contact_online` |
| D4 | Nobody online may be this member, and the search finds nobody | **create** | dry run `bf2_would_create`, apply `bf2_created`; plus the count `bf2_dob_placeholder` when the birth date is before 1901-01-01. An empty birth date gives no month either, but is not counted (member import) |
| D5 | Shopify refused the create (nothing made) | hold, the call stops (exit 3); later calls hold it (A10) | `bf2_create_rejected` |
| D6 | Outcome unknown | UNCERTAIN, never re-sent, the call stops (exit 3) | `bf2_create_uncertain` |
| C1 (consent) | After a create is DONE (or an uncertain create is found by the settle at the start of a call), one read of the new customer's email and SMS marketing state shows anything but `NOT_SUBSCRIBED` (SMS: absent is fine when no phone was sent), or the read fails (member import) | the customer stays (linked, on the undo list); the call stops (exit 3). The next daily summary stops too (`shopify_write`, shown as `backfill_members_consent_unexpected`) only once the summary's own clone runs the import commit or later (see "Who sees a consent stop" below) | `bf2_created_consent_unexpected`, class `bf2_consent_email_unexpected`, `bf2_consent_sms_unexpected` or `bf2_consent_read_failed` |

**Uncertain creates (design 2.8).** Before the send an INTENT row holds a
salted digest of the name, email and phone. At the start of every applied
call (and every live run) an UNCERTAIN create is read by the member's
current email: found with the same digest and not linked: linked
(`uncertain_write_found`); found with another identity: stays UNCERTAIN
(`uncertain_write_identity_mismatch`); not found: stays UNCERTAIN for 60
minutes, then settled as not made (`uncertain_write_settled_not_found`), and
the member is created again only from the **next** call or run. Shopify
keeps emails unique, so a retry after a wrong settle is refused
(`bf2_create_rejected`), never a second customer. BF2b (G2 LATER 6): "not
found" settles only while the member's current name, email and phone still
give the INTENT's digest; after any edit it stays UNCERTAIN
(`uncertain_write_identity_changed`): an email-only member whose email was
edited could otherwise get a second customer under the new email. **Never
edit the email of a member with an open uncertain create**; if it was
edited, put the old value back until the write settles (or a person
resolves it in the admin).

**Caps and stops.** `--max` 1 to `max_writes_per_run` creates a call; never
more than 20 writes (all kinds) in any 60 minutes; at most
`backfill_members_lookups_per_call` members searched in Shopify a call (only
those about to get an account). BF2b:
the backfill's own caps `backfill_members_max_per_call` (up to 25, `--max`
1 to it) and `backfill_members_max_per_hour` (up to 60) replace those two
when set in the backfill's config copy; S6 keeps `max_writes_per_run`. A file
`STOP-backfill-members` (or BF1's `STOP`) in the sync's state root stops the
call before the next member. Bounds and stop files exit 0 with `stopped`
set; the cursor stays before the member. The run is stored as kind
`backfill_members` with run id `bf2-...` (`coverage` reads only BF1's
`backfill-` runs). No alert, counts only.

**Dry run** (the default) writes nothing but its cursor. Its first call of a
pass prints `population`: every member scanned, by class before any read;
the classes add up to `scanned`. Resumable by MemberNo (trimmed,
case-insensitive), one cursor per mode; a finished applied pass sets
`backfill_members_completed_at`.

#### The decline marker (for staff)

When a member says they do not want to be in the online shop (or declined
marketing), staff open the member in AutoCount (HQ Member maintenance) and
**add** `XB-NO-SHOPIFY` at the end of the Note, after a space or a new line.
Never clear or edit the existing Note text. Any case is read. The tools read
only a 0/1 flag computed inside AutoCount's own SQL; the Note text never
leaves AutoCount. A marked member is never created in Shopify (backfill or
S6); one who already made their own Shopify account may still be linked to
it by the matching rule. Marked after a create: the owner deletes the customer by hand in the
Shopify admin (possible while it has no orders); the link row stays.
Unverified (VM read-only check, design 6.1): that Note is editable where
staff work and that a till-typed Note reaches HQ.

#### Procedure (attended, owner OK for each step; design section 6)

Before any create (no build needed): the read-only webhook check, the
decline-marker check and staff briefing, and the owner's test mailbox and
phone for the probe (design 6.1).

1. **Dry run** (after this slice is merged): a fresh VM clone at the merged
   commit, its own config copy (the live config plus
   `member_core_state_root`; `backfill_members_enabled` false), both tasks
   paused, BF1's batches finished first (its links change these answers).
   `backfill-members --config <copy>` until `complete` is true. Check that
   `population` adds up to the member count; read the left-for-the-look,
   would-create and hold counts; masked refs on the VM screen only.
2. **Move the live task** to the merged BF2b commit (its own VM step; all
   switches as now): backup config, `check-config`, one run by hand, two
   scheduled runs clean, digest.
3. **S6 sitting, owner present** (after BF2b): pause `XB-MemberSync`,
   `XB-MemberBenefits` and the tagging task; re-check the Flow list has
   nothing on "Customer created"; add `write_customers` to **XB AutoCount
   Member Sync** (new app version, approve); live config
   `shopify_create_enabled: true` (backup first); `check-config`.
4. **P0 probe:** the test-book config (its own ledger, same store), one
   fake test-book member with the owner's test email and phone. The call
   scans the whole test book and creates, **in the live store**, the first
   would-create in MemberNo order, which need not be the probe member
   (G2 LATER 4). So first a dry run on the test-book config
   (`backfill-members --config <test copy>`): it must show exactly one
   `bf2_would_create`, with the probe member's masked MemberNo; otherwise
   stop. Then `backfill-members --apply --max 1`. In the admin within 5 minutes: first
   name, email, phone, tags `ac2-member` + `ac2-backfill`, MemberNo
   metafield, birthday month shown as a month NAME, email and SMS "not
   subscribed", not invited, timeline with no email sent, one "MG member
   dates" Flow run ending "None", nothing in the test mailbox after 30
   minutes. Delete the probe customer by hand. Pass needed before step 5.
5. **P1 pilot of 3:** the backfill copy with `backfill_members_enabled:
   true` and `shopify_create_enabled: true`, then
   `import-sitting --config <copy> --apply --max 1 --total 3`: three calls
   (the first three would-creates in MemberNo order, not hand-picked), with
   the tasks held by the sitting ("An import sitting" below;
   `backfill-members --apply` alone is refused on the live book). Each
   checked in the admin as P0 (timeline and Flow runs).
6. Resume the three tasks (S6 is live). Watch the next run, then
   `digest --hours 1` after about an hour.
7. **Batches:** on the live book `backfill-members --apply` is refused
   (`import_sitting_required`): use `import-sitting` ("An import
   sitting" below), which holds the tasks itself. Stop file ready. Before the first sitting,
   declare the window in the daily summary settings
   (`backfill_members_window`: the sitting dates and the caps below) and set
   the same caps in the backfill config copy
   (`backfill_members_max_per_call`, `backfill_members_max_per_hour`; for
   example 20 and 60). Then `--apply --max <call cap>`, as many calls as the
   hour cap allows (the call stops with `backfill_hour_cap_reached` at the
   cap). End each sitting with headroom (the live run's own creates count in
   the same hour). Digest after each sitting. Without the caps set, the BF2a
   caps apply (`--max 5`, 20 writes an hour).
   **Never kill a call** (no Ctrl+C, no closing the window, no VM restart
   while a call runs); to end a sitting early, create the stop file and let
   the call stop before its next member. A call that an error or a Ctrl+C
   ends still stores its counts (#155 BF2c: `stopped`
   `bf2_call_interrupted`, a non-zero exit). **If a call ends without an
   exit code, or with any exit other than 0 or 3:** run `digest --hours 24`
   and `status` at once, compare the `backfill_members` part's `creates`
   and `writes`, and treat it as a stop until the Controller says. The next
   daily summary stops on it too (`unfinished_runs`).
   **Any exit 3: stop and look.**
   - `bf2_create_uncertain`: never re-sent; the next call (or live run)
     settles it by email (above). Do not edit that member's email.
   - `bf2_create_rejected`: Shopify refused the create for this member's
     details (nothing made). Read the class from the write row
     (`shopify_user_errors_email`, `_phone`, `_metafield`, `_other`); the
     next calls hold the member (`bf2_create_rejected_held`, class
     counted) and go on with the others. Fix the AutoCount email, phone or
     name (staff, in AutoCount) if it is wrong; any change releases the
     hold and the next call tries once more. If the details are right (for
     example the email belongs to another Shopify customer), leave it held:
     it is on the person list.
   - `bf2_read_incomplete`: a scan or Shopify read failed; call again once
     the cause is fixed.
8. **Done:** `backfill_members_enabled` false in the copy; one more dry run
   shows only named exceptions; the person list goes to the owner weekly.

**Rollback at any point:** `shopify_create_enabled` false AND remove
`write_customers` together (one alone makes every run refuse on scope:
`shopify_token_scope_not_minimal` at the sign-in, or
`shopify_token_scope_not_expected` while a kept token from before is still
used. Safe but stopped). Customers the
backfill made carry the tag `ac2-backfill` and can be deleted by hand while
they have no orders.

### AutoCount member import (clean matches only)

The owner approved on 1 Dec 2026 importing existing AutoCount members into
the live Shopify store with `backfill-members`: clean matches only, anything
doubtful held for staff, every imported customer "not subscribed", phone-only
members never created, and every live step its own owner OK. Design: the
import's G0 design of 1 Dec 2026. This first slice adds to the BF2 command; nothing in the live
15-minute run changes.

**Who gets an account (owner, INT-AUT268-042).** Only a member with no possible
match online, by the matching rule on both whole lists (rows B1 to B4 above).
The import links nobody: sure pairs are for the morning's look, so
`match_rule_enabled` goes on first (step M4). Without that the import still
makes no second account; it only leaves more members out. The open questions
of the look need no answer before the first batch: the import never makes an
account for a member with an open question (row B3).

**The 300 seconds.** Every account the import makes is one more to read, for
the import and for each morning's look. Past 300 seconds both stop, and no
sign-up gets a member. So note `seconds` at step M3a, and read it again before
L1 and between the batches of L2: a dry run of `match-everybody`, with no
sitting running. At 240 or more, make no further batch and tell the Controller.

**What the first slice adds**

- Clean-only rules H5, H6 and H7 (rows above). A held member is on the
  staff list with its code and is decided again on the next pass, so a staff
  fix in AutoCount clears it. Not so for `bf2_pair_answered`: after NOT SAME or
  an undo the member stays held, also when the other account is deleted.
- The consent read-back C1 (row above): `customer(id)` with
  `defaultEmailAddress.marketingState` and `defaultPhoneNumber.marketingState`
  (a read; the create still sends no consent key).
- `population_by_type` and `counts_by_type` in every call's output: the same
  classes split by member type (a configured type by name, any other type
  `other`); each adds up to its total.
- `call_id` in every call's output (`bf2-...` for an applied call, its run
  id; `bf2dry-...` for a dry run) and `held_file` (`written` or
  `unwritten`). Each call writes `<state root>\import_reports\<call id>.held.json`:
  the full MemberNo and code of every member it held. Private (the state
  root's own access rule); never printed, never in the ledger.
- `backfill-members-report --config <copy> --run <call id>` (one call) or
  `--since <UTC time> --until <UTC time>` (a sitting, at most 31 days;
  `YYYY-MM-DDTHH:MM:SSZ`), optional `--out <file name>`: writes one new file
  in `<state root>\import_reports` with the **undo list** (customer GID and
  MemberNo of every customer those calls created: joined on the calls' own
  create rows, never on time alone; an uncertain create found later belongs
  to the call that sent it) and the **held list** (MemberNo and code). The
  screen shows counts, codes, keyed refs and masked MemberNos only; `--out -`
  (stdout), a path, another folder or an existing file is refused. A call
  whose held file is missing is counted in `held_files_missing`, never
  skipped silently. Read-only ledger, no lock, no Shopify or AutoCount call.
- `import_refused_email_domains`: the shop's own email domains (lowercase,
  at most 20; the confirmed list goes in at step V1). On the live book
  `backfill-members --apply` is refused (`import_refused_email_domains_unset`)
  until the key is stated; `[]` states "none".

**Birth date and foreign number guard (22 Dec 2026)**

- **Birth date.** 1753-01-01 and 1900-01-01 are placeholders, not
  birthdays. A birth date before 1901-01-01 gives
  the new customer **no** birthday month, so nobody gets a birthday benefit in
  January by mistake. The customer is still created. Each one is counted as
  `bf2_dob_placeholder`, in a dry run too (a count only; no name or number).
  2000-01-01 still gives January: the sync itself writes `2000-MM-01`, and the
  owner decided that members with that birthday are copied as January
  (INT-AUT268-029). No
  other year is checked: only the month matters (owner, 22 Dec 2026), so a
  birth date typed with a year in the future still gives its month.
- **Foreign mobile kept only in the member number.** When MobilePhone gives no
  phone, the import also reads these member numbers as the phone, looks for
  that customer in Shopify, and sends the number with `+`:

  | Member number | Phone |
  |---|---|
  | `+` and 9-15 digits (`+65` needs a Singapore mobile after it) | the number in full |
  | 10-15 digits, not starting with `0` or `65` | the number in full |
  | 9 digits alone | none: till generator numbers and Singapore numbers with one digit too many look the same |
  | Letters, spaces or `-` in or after the number | none |
  | Another member's number with a digit 2-9 added | held for a person (`bf2_phone_shared_in_ac2`) |
  | Another member's Singapore 8 digits with more digits added, however that member's own number is typed: with `65`, `+65` or `0065`, brackets, spaces, any dash, or words or digits after it | held for a person (`bf2_phone_shared_in_ac2`) |

  Foreign mobiles are valid member numbers (owner): a member number that reads
  as a full foreign number is never taken for a Singapore one, and is sent in full.

  A member with such a number and no email is compared by phone too: left for
  the morning's look, held, or counted (`bf2_phone_only_not_created`), not
  `bf2_no_contact`. If Shopify refuses a number, the call stops
  (`bf2_create_rejected`, exit 3) and that member is held until staff put the
  right number in MobilePhone; run the next call to go on. The same fix
  releases a member held because the number looks like another member's.
- **Count these numbers before the first real batch (step R0).** The import
  trusts 10-15 digits alone. `member-number-count --config <import copy>`
  reads the AutoCount member list and the two link ledgers, writes nothing
  and calls no Shopify. It takes no lock, but it does sign in to AutoCount,
  so run it between two runs of the live sync. It prints counts only:

  | Field | Meaning |
  |---|---|
  | `scanned` | Every member read from AutoCount |
  | `classes` | Every member number that is 10-15 digits alone, once: `mobile_phone_used` (MobilePhone wins), `singapore_number`, `not_a_phone`, `read_as_phone` |
  | `read_as_phone`, `to_import` | The same counts for all `read_as_phone` members, and for those in scope and not linked yet |
  | `with_email` | Could be created. Without an email they are only compared |
  | `by_country_code_and_length` | Members per country code, then per number of digits, code included: `{"60": {"11": 8}}` is 8 members with 11 digits starting `60`. `none` = no country has that code |
  | `consecutive` | Numbers that follow each other: `runs`, the `numbers` in them and the `longest_run`. Long runs look like a number generator |
  | `starts_with_singapore_number` | Another member's Singapore number with digits added, however that member's number is typed |
  | `held` | Held by the A7 rule (the row above included) |

  **No batch (L1 or L2) until the count is clean.** Clean means all of these:

  1. The command exits 0 with `status` `ok`. Exit 2 (`refused`) is not a
     count: fix the cause of its `code` and run it again.
  2. `autocount_book` is the live book and `member_core_ledger` is `read`.
  3. `scanned` equals the number of rows in AutoCount's `Member` table, read
     just before (a read-only count), give or take members added or removed
     in between. An empty or short list also prints `ok`, with counts that
     look clean.
  4. `to_import` has no long run in `consecutive`.
  5. Staff have checked every pair in `to_import` that the rule below
     questions. A member of such a pair also counts as checked when its number
     was read and looks right, or when it is marked `XB-NO-SHOPIFY` (the
     import never makes an account for it). The count still shows both.

  **Which country code and length pairs to question.** A foreign number typed
  without its country code can start with another country's code. Only these
  pairs have the length of a real mobile and no common mix-up:

  | Country code | Digits, code included |
  |---|---|
  | `33` France, `61` Australia, `66` Thailand, `84` Vietnam | 11 |
  | `60` Malaysia, `64` New Zealand, `95` Myanmar | 11 or 12 |
  | `44` United Kingdom, `63` Philippines, `81` Japan, `82` South Korea, `91` India, `886` Taiwan | 12 |
  | `49` Germany | 12 or 13 |
  | `86` China | 13 |
  | `62` Indonesia | 11 to 14 |

  **Question every other pair**, above all:

  - `none`, with any length.
  - Any code with 10 digits: mostly a number typed without its country code
    (for example `90`, `81`, `40` or `7` with 10 digits).
  - `1` with 11 digits: a Chinese mobile without `86` looks the same as an
    American number.
  - `852` or `853` with 11 digits: an Indonesian mobile without `62` can look
    the same as a Hong Kong or Macau number.

  To check a pair, staff list those members in AutoCount: MobilePhone empty,
  a member number that starts with the code and has that many digits. For
  `none` there is no code to look for: list the members with that many digits,
  digits only, and an empty MobilePhone, and leave out those whose code is in
  another group of the count. A right
  number stays as it is. For a wrong one, staff type the real mobile, with its
  country code, in MobilePhone; then run the count again. If nobody can tell,
  or there is no real mobile, stop and ask the Controller. The right length is
  not proof, so staff also look at a few members of each pair in the table.

  The lengths are those of mobile numbers in Google's
  [libphonenumber](https://github.com/google/libphonenumber) 9.0.46, read on
  23 Dec 2026. A few real but shorter ones are left out on purpose, because
  they are easy to mix up: `64` and `95` with 10 digits, `82` with 11.
- **The live 15-minute run** still reads no phone from a foreign member number.
  It can settle an import create whose outcome was unknown. A live clone from
  before this change leaves such a create with a foreign member number open
  (`uncertain_write_identity_changed`) when Shopify has no customer with that
  email; the next import call settles it.

**Separate Shopify app.** The import uses its own app ("XB Member Import",
`read_customers` and `write_customers`), created and installed by the owner
(step O1), never `write_customers` on the live sync app: the live run's scope
check is exact, so adding the scope there would stop it or force S6 on.
Shopify's sign-in names only `write_customers` for this app (seen on 27 Dec
2026: writing includes reading). A config with `shopify_create_enabled` true
accepts that answer, or both rights, and nothing else; the check right after
it still wants exactly the two rights on the app. A config with the switch
off accepts `read_customers` alone.
`config/member_import.live.example.json` is the import's config copy: the
live config plus the import app's variable names
(`XB_SHOPIFY_IMPORT_CLIENT_ID` / `_SECRET`, set by the owner on the VM, never
in chat), `token_cache` `none` (the shared state root keeps the live sync's
cached token; a second app's cache would replace it), `shopify_create_enabled`
true, `backfill_members_enabled` false until a batch, types `["MEMBER"]`,
the member core's and the tags tool's roots, 200 members searched a call
(`backfill_members_lookups_per_call`), the backfill caps and the domain list. The live
task's config is never changed. Uninstalling the app at the end removes all
write power.

**An import sitting: the member tools are held by the import itself.**
`import-sitting` runs the import's calls back to back. From before
the first call until the end it holds the three tools that must not run in
between: the member sync (`XB-MemberSync`), the member core
(`XB-MemberBenefits`) and the member tags task (at :11 of the even hours; it
could give a new customer the discount tag before anybody checked them). On
the live book `backfill-members --apply` alone is refused
(`import_sitting_required`).

```powershell
python directlocal\xb_member_sync.py import-sitting --config <copy>
python directlocal\xb_member_sync.py import-sitting --config <copy> --apply --max 5 --total 5
python directlocal\xb_member_sync.py import-sitting-status --config <copy>
python directlocal\xb_member_sync.py import-sitting-end --config <copy>
```

- **How it holds.** It takes the tools' own locks. A scheduled run that starts
  meanwhile stops at once with `ledger_locked_by_another_owner` (exit 2):
  nothing read, nothing written. The next run after the sitting catches up.
  The clones the tasks run today already do this; none has to move.
- **It is not a stop file.** It never makes, changes or removes a `STOP` file.
  A tool a person stopped is still stopped after the sitting.
- **Start.** It waits up to 25 minutes for a run under way to finish, then
  prints `holding`. A tool still busy after that is a refusal
  (`import_sitting_member_sync_busy`, `_member_core_busy` or
  `_member_tags_busy`), and nothing stays held.
- **Limits.** `--max` customers a call, `--total` customers in the sitting,
  `--minutes` for the calls (120; 1-240), `--check-minutes` for the checks
  (60; 1-120).

| How it ends | The tools are let go |
|---|---|
| Dry run ended, or an applied sitting that created nobody and ended with exit 0 | at once |
| Applied sitting whose calls created a customer, or ended with exit 2 or 3 | it prints `held_for_checks` and waits: at `import-sitting-end`, at a stop file, or by itself after `--check-minutes` |
| `import-sitting-end`, or a stop file (`STOP-backfill-members` or `STOP`), during the calls or the checks | the call stops before its next member, then at once: check the customers it made straight away |
| `--minutes` is over | the call stops before its next member, then as the first two rows |
| A refusal at the start, an unexpected error or Ctrl+C | at once. **After an error or Ctrl+C, do the check below straight away** |
| Crash, closed window, stopped process, restart or power cut | at once, by Windows: the locks belong to the process. `import-sitting-status` shows `left_behind` true; nothing is held and nothing needs cleaning. **Do the check below straight away** |
| The sitting hangs | its own time limit ends the process (exit 4): the 25 minutes, `--minutes` and `--check-minutes` together, plus 10 minutes. **Do the check below straight away** |

**After an error, Ctrl+C, a crash or a hang, straight away:** the tools run
again, but nobody has checked the customers the sitting made. Run
`import-sitting-status` (`created` is the number the ledger holds, also when
the call was cut off; `null` means it could not be read), then
`backfill-members-report --since <held_from> --until <now>`, and check every
customer on it in the admin as in L1. A customer whose create was cut off
half way is on neither yet: the next run of the sync finds it, or `status`
shows it under `uncertain_writes`; the notes for `bf2_create_uncertain` below
apply. No further
call until the Controller says.

- **How to see it.** `import-sitting-status` (read only) shows `running`,
  `holding`, `left_behind`, since when and until when at the latest, and
  whether a person's stop file is there: for the import (`import_stop_file`),
  the member core (`member_core_stop_file`) and the tags tool
  (`member_tags_stop_file`). A sitting never removes one.
- **What else shows.** A held task's last result is 2, and the daily health
  check warns about it until that task's next normal run (the tags task runs
  every 2 hours). The error alert stays quiet for a member sync run held by a
  live sitting, once the live sync's clone has this change. Until that clone is
  moved, expect one `sync_refused` email (`ledger_locked_by_another_owner`) a
  day on sitting days.

**Steps, in this order (each with its own owner OK).** "The copy" is the
import's config copy. Every command runs from the import's clone, in a
PowerShell window opened after O1, as the Windows account that owns the state
root. A window (or chat) opened before O1 does not see the two new variables:
load them into the same command first. Nothing is printed:

```powershell
foreach ($Name in 'XB_SHOPIFY_IMPORT_CLIENT_ID', 'XB_SHOPIFY_IMPORT_CLIENT_SECRET') { [Environment]::SetEnvironmentVariable($Name, [Environment]::GetEnvironmentVariable($Name, 'User'), 'Process') }
```

No scheduled task is paused by hand in any step: `import-sitting` holds the
three member tools itself (above). **Any exit code but 0: stop, no
further call,** and read the exit notes below and in step 7 of the older backfill's
procedure above.

1. **O1, the owner makes the app.** In Shopify: the app "XB Member Import"
   with exactly `read_customers` and `write_customers`, installed on the
   store. Its access to customer data, on the owner's own word: in the
   [Dev Dashboard](https://dev.shopify.com/dashboard/) open **Apps**, the app,
   **Settings**, **Access requests**, then **Manage** beside "Protected
   customer data access", and ask for name, email and phone, not address
   ([Shopify's page](https://shopify.dev/docs/apps/launch/protected-customer-data#request-access-for-a-custom-app),
   read 27 Dec 2026). Without it Shopify refuses every customer read, and an
   import call stops with `bf2_read_incomplete`.
   On the VM: the user variables `XB_SHOPIFY_IMPORT_CLIENT_ID` and
   `XB_SHOPIFY_IMPORT_CLIENT_SECRET`. In the test book: first create the
   member type `PROBE` (the book has only Default, GUEST and MEMBER), then one
   active fake member of that type, with an expiry in the future, a birth
   date, and a test email and a test mobile that no Shopify customer has.
   Without the mobile the probe does not test the SMS half of the consent
   check. Undo: uninstall the app and remove the two variables.
2. **V1, the clone and the copy.** A new pinned clone at the merged commit,
   then the copy from `config/member_import.live.example.json`. The example's
   values win. Take only these from the live config: the store and book, the
   state root and file paths, the cutover time and the AutoCount field names.
   The example differs from live on purpose in `ac2_create_enabled`,
   `changelog_xml_column`, `ac2_create_member_type`, `max_writes_per_run` and
   `shopify_max_pages`. The clone is at the merge commit of the weekly check of
   the members or later: from there the sign-in check below reads every page,
   whatever `shopify_max_pages` says. Then fill in the member core's and the tags tool's state roots, and
   `import_refused_email_domains`: the example holds a placeholder for the
   shop's own domain and the reserved test domains, and **the Controller
   confirms the real list before V1**. `backfill_members_enabled` stays false.
   `check-config --config <copy>` answers `ok`. The live config's sha256 is
   the same before and after. Then the sign-in check, which must pass before
   P0: `coverage --config <copy>` signs in with the import's app and reads
   customers with name, email and phone (reads only: no AutoCount, no lock,
   nothing written). Exit 0 with a report: the sign-in and the access to
   customer data work. Any code with exit 2 is a **safe stop**: nothing was
   written and nothing has to be undone. Correct the cause, then run the check
   again; P0 waits until it ends with exit 0:

   | Code | Means | Do |
   | --- | --- | --- |
   | `shopify_token_missing` | the app's ID or secret is not loaded: the user variable is not there, was set after this window was opened, belongs to another Windows user, or its name is not the one in the copy's `shopify` part | open a new window as the account of the tasks and compare the two **names** with the copy; never print a value |
   | `shopify_client_credentials_rejected` | Shopify does not take the ID and secret: one is wrong or was replaced, the two are swapped, or the app is not installed in this shop | the owner copies both again from the app's page into the user variables; check that the app is installed |
   | `shopify_token_request_failed`, `shopify_shop_unavailable`, `shopify_not_found`, `shopify_http_server_error`, `shopify_transport_failed` | the sign-in or a read got no usable answer: Shopify or the internet has a problem, or the shop domain in the copy is wrong | compare the domain with the live config, then try again after 10 minutes |
   | `shopify_store_identity_mismatch` | the sign-in works, but it is **another shop** than the copy names | stop. Compare the store ID and domain with the live config; the app belongs to the right shop only |
   | `shopify_token_scope_not_minimal` | the clone is older than this rule, or the app has other rights | the clone first, then the app's rights |
   | `shopify_token_scope_not_expected` | the app does not have exactly the two rights | correct them on the app's page |
   | `shopify_access_denied` | the access to customer data in O1 is missing | O1, "Protected customer data access" |
   | `shopify_http_throttled`, `shopify_graphql_throttled`, `shopify_retry_budget_exhausted`, `shopify_retry_after_exceeds_bound`, `poller_time_budget_exceeded` | **Shopify's rate limit:** the tool waited and tried again as long as it may | wait 10 minutes, run it between two sync runs and not beside another import, export or bulk edit in the shop |
   | `sync_ledger_missing`, `sync_ledger_not_initialised` | the copy's `state_root` is not the live sync's folder. Never run `init` for it | correct `state_root` in the copy |
   | `sync_ledger_binding_mismatch` | that ledger belongs to another book or shop | as above, then the book, store ID and domain in the copy |
   | `sync_ledger_schema_unsupported` | the clone does not know the ledger's version | use a clone at the live sync's commit or later |
   | `sync_ledger_unreadable`, `sync_links_changing` | another tool was writing at that moment | run it again right after a sync run ended; twice the same: tell the Controller |
   | `link_voids_...`, `link_undos_...`, `missed_matches_...` | one of the three files beside the ledger is gone (`_missing`), broken or of another version | stop, and "A lost file stops every member tool" above |
   | `member_core_ledger_missing`, `_unreadable`, `_binding_mismatch`, `_version_unknown` | the copy's `member_core_state_root` is not the member core's folder of today, or that tool has a newer version | correct the folder in the copy; for the version, use a later clone |
   | `state_root_...` | the folder is not there, or its access rights are not private | compare the path with the live config; do not change rights without the Controller |

   Any other code: stop and tell the Controller. Undo of V1: delete the copy and
   the clone.
3. **R0, the count.** `member-number-count --config <copy>`, judged as above.
   Staff can check the questioned pairs while steps 4 to 6 go on; L1 waits.
   Nothing to undo (read only).
4. **R1, the readers and the readers-ready mark** (below). It comes before
   the first create, so every undo step works from the start. Step M4 of "The
   matching rule" is done too, and its look has linked the sure pairs.
5. **D1, a full dry run.** `import-sitting --config <copy> --minutes 240`: it
   repeats the call until `complete` is true, then lets the tools go. Each call
   first reads both whole lists (an estimated 2 to 4 minutes), then searches
   Shopify for at most 200 members about to get an account
   (`backfill_members_lookups_per_call`) and stops with
   `backfill_lookup_budget_reached`: normal, exit 0, and the next call goes
   on from there (one call for every 200 such members). If the sitting ends with
   `sitting_time_up`, run it again: it goes on too. The first call prints
   `population`; its `scanned` must match the count's. (An empty `population`
   on the first call means an older dry run was left part-way: finish it,
   then start again.) Then `backfill-members-report --since/--until` for the
   hold list, to staff. Nothing to undo (a dry run).
6. **P0, the probe.** Set up the test book first. Make its private folder with
   `python directlocal\xb_directlocal.py --state-root <new folder> prepare-state-root`:
   the command makes the folder itself, and a folder made by hand is refused
   (`state_root_acl_inherited`). Then a test-book config with that folder as
   `state_root`, the import app's two variable names,
   `token_cache` `none`, `shopify_create_enabled` true and
   `shopify_create_member_types` set to the fake member's type only. Leave
   `member_core_state_root` and `member_tags_state_root` out: they belong to
   the live book, and the member core's is refused here
   (`member_core_ledger_binding_mismatch`). Then
   `check-config` and `init --config <test copy>`. Then step 4 of the older
   backfill's procedure above: the dry run first, between two runs of the live
   sync, and the applied call only when it shows the fake member alone. Set
   `backfill_members_enabled` true for the one applied call, then false. The
   call must also pass the consent read-back C1. It uses the test book's own
   ledger, so it holds no tool. The owner checks the customer in the admin,
   checks the test inbox after 30 minutes, and deletes the customer. Undo is
   that delete. The test ledger still says the member is linked and has no
   readers-ready mark (R1 marks the live ledger only), so a second probe needs
   a new fake member with a new email and mobile.
7. **L1, the batch of 5.** Only with a clean count from the
   same day (run R0 again if needed), R1 done, D1 complete and P0 passed. In
   the copy: `backfill_members_enabled` true, then `check-config`. Then
   `import-sitting --config <copy> --apply --max 5 --total 5`. A call that
   stops with `backfill_lookup_budget_reached` is normal: the sitting goes on
   by itself. At `held_for_checks` the tools are still held. In a second
   window: `backfill-members-report --since/--until` (or `--run <call id>` for
   one call), and the owner checks each
   customer in the admin. Then `import-sitting-end --config <copy>`, wait for
   `released`, and set the switch back to false;
   the next normal sync run must be clean.
8. **L2, the rest, in sittings.** Only after the owner accepts
   L1, with a clean count from the same day. The copy's caps may go up to 25
   a call (`backfill_members_max_per_call`) and 60 an hour
   (`backfill_members_max_per_hour`). Turn the switch on, then
   `import-sitting --config <copy> --apply --max <call cap>`: it repeats the
   call until the hour cap (`backfill_hour_cap_reached`) or the end of the
   list. A call can stop with `backfill_lookup_budget_reached` before it has
   made its customers: normal, the sitting goes on. Never kill a call: to end
   early use `import-sitting-end`, or create
   the stop file `STOP-backfill-members` in the state root, and remove it
   before the next sitting. End each sitting as in L1: the report, a few
   customers checked, `import-sitting-end`, the switch off, one clean sync run.
   Then read `seconds` before the next sitting ("The 300 seconds" above).
   The last batch is the sitting whose last call returns `complete` true.
9. **L3, close.** One last full dry run (as D1): `bf2_would_create` is
   0. If it is not 0 (new or changed members since the last batch), go back to
   L2 for one more pass, then repeat this step. Switch off in the copy, the
   hold list to staff. Uninstall
   the app last: only when the owner accepts the last batch (undo step U4
   needs the app) and the birthday month fill is finished (it uses the same
   app).

The daily summary task is switched off (23 Dec 2026). If it is switched on
again before L3, first move its clone (R1) and declare the sitting dates in
its `backfill_members_window`.

**Undo for a batch, in this order:** U0 the stop file `STOP-backfill-members`
(it also ends a sitting that is still holding the tools); U1
`backfill_members_enabled` false in the copy; U2 `backfill-members-report`
for the call or sitting (the undo list); U3 the owner deletes those customers
in the Shopify admin (only while they have no orders); U4 `void-import-link`
for each deleted customer (below), so the member can be linked or created
again later; U5 uninstall the app. Before R1 (no readers-ready mark) U4 is
refused: a deleted import customer's member then stays "linked" in the
ledger, and their later online sign-up is held for staff.

**Exit 3 `bf2_created_consent_unexpected`:** the customer was created and is
linked. Open it in the admin: if email or SMS is not "not subscribed", the
owner decides (set it back, or delete the customer: U3, then U4). Do not run
another call until the Controller says.

**Exit 3 `bf2_create_uncertain`:** the create may or may not have landed.
When the sitting lets the tools go, the live run may find and link that customer
without any consent read (the read-back runs only for creates DONE in an
import call or found by an import call's own settle). Once the customer
shows in the admin (or the next import call or live run counts
`uncertain_write_resolved_linked`), check its email and SMS marketing
state there; anything but "not subscribed" goes to the owner as above.

**Who sees a consent stop.** While the daily summary task is off, exit 3 in
the VM chat is the only signal. The summary runs `xb_member_sync.py digest`
from its own clone, not from the import's clone. A digest from a commit
before the import has no `consent_unexpected` count, so the summary would
stay CLEAN on a consent stop day. Once its clone is moved (R1), it stops as
the C1 (consent) row says.

**What the second slice adds (link void)**

The ledger's `links` table keeps exactly one row per MemberNo and per
customer and is never changed or deleted, so without this slice a member
whose imported customer the owner deleted stays "linked" to a customer that
no longer exists.

- A sidecar file `link_voids.sqlite3` beside the ledger, in the same private
  state root (no ledger schema change; schema 3 stays). It holds the
  readers-ready mark, one row per void (customer GID, MemberNo, the link's
  code, `customer_read` `not_found`, time) and the links made again for a
  voided member (`relinks`). Nothing in it is ever changed or deleted.
  A file that was never made = no voids: every reader then works exactly as
  before. The sync notes in its ledger that it was made (`link_voids_file_made`).
  Noted and gone is the refusal `link_voids_missing`, in every member tool
  ("A lost file stops every member tool", above).
- Every reader of the sync's links uses the same view (the ledger's links
  and the relinks, less every voided customer): the live run and
  `backfill-members` (link checks, open-write checks, settle), `digest`
  (the `links` count, plus a `link_voids` block with `voids` and `relinks`
  only when the sidecar exists), `coverage`, `status` (the same count and
  block, and a `link_undos` block as in `digest`), `backfill-members-report`, the probe, the tags tool and
  the member core. Readers open the sidecar `mode=ro`; a sidecar that is
  unreadable, of another version, or made for another ledger is a refusal
  (`link_voids_unreadable`, `link_voids_version_unknown`,
  `link_voids_binding_mismatch`), never "no voids". A reader on an older
  commit never opens it and keeps seeing the old link (the status quo).
- A voided member is UNSEEN again: the next import pass may create
  (its old DONE create no longer holds it), and a later online sign-up that
  fits links. That new link goes to `relinks` in the
  same transaction as the rest of the step; still one live link per member
  and per customer, and a voided customer is never linked again.
- `link-void-readers-ready --config <config>` (dry run: shows whether the
  mark exists) and `--apply`: makes the sidecar with the mark, built under
  a temporary name and renamed into place; never changes an existing one.
  No login.
- `void-import-link --config <import copy> --customer-ref <c-...>`, dry run
  by default, `--apply` writes the void. The `c-...` ref is on
  `backfill-members-report`'s screen (`undo_refs[].customer_ref`; a keyed
  ref, never the GID). Refused, each before any Shopify login:
  `link_void_readers_not_ready` (no mark), `link_void_ref_invalid`,
  `link_void_link_unknown`, `link_void_already_voided`,
  `link_void_not_import_link` (only a `created_in_shopify` link with code
  `bf2_created`, or with `uncertain_write_found`: the latter is any found
  uncertain create, by the import's settle or by the live run's own, since
  the ledger cannot tell them apart; harmless, as the customer must already
  be gone),
  `link_void_open_write` (an INTENT or UNCERTAIN write for the member).
  Then one `customer(id)` read with the import app: refused while the
  customer exists (`link_void_customer_exists`) or when the read fails
  (`link_void_customer_read_failed`). Output: refs and a masked MemberNo
  only. Never writes to Shopify or AutoCount.
- `backfill-members-report`: the undo list includes creates made again
  after a void and marks a voided one (`voided`, and `voided_count` on the
  screen); each create is listed under exactly one call, the oldest whose
  span holds it (two calls can share a second); the held list follows the
  calls' own start times (the latest call's code wins, dry and applied calls
  mixed), and a member on the undo list is not also on the held list.

**Crash window (accepted).** The ledger runs in WAL mode, so the two files
are not committed as one: a crash, power loss or I/O failure in the instant
a relink commits can keep the ledger's part (a DONE create) without the
sidecar's (the relink). Effect: that member is held
(`bf2_member_held_by_open_write`, which a DONE write never releases) and
the customer stays unlinked in the sync ledger. Nothing links it
automatically (the live run's sign-up path only takes customers with the
registration tag, which an import create does not carry); no second
customer is ever created. The member stays on the held list until a person
decides. No step edits either file by hand.

**Keep the two files together.** Never copy, move or restore the ledger
without the sidecar beside it (or the sidecar without its ledger). A
ledger found without its sidecar is refused (`link_voids_missing`) once the
sync has noted the file. **Two cases it cannot see:** a file lost before the
first run that notes it, and a tool on a commit from before this rule, which
reads "no voids": voided links would come back and relinks would disappear.
So every member tool moves (step W1 of the weekly check) **before the first
`void-import-link --apply`**.

**R1: readers' move and the readers-ready mark (step 4 above; its own owner
OK; before the probe).** Readers before writers: every live tool that
reads the sync's links must run the link-void commit (a63bf74) or later. As
of 27 Dec 2026 they all do: the live sync, the member core, the member
removals, the XT till status tool and the tags tool all run aa6c4ed. The daily summary task is switched off, and its
clone (4b83e9d) is older: move it before it is switched on again. Check each
clone's commit again on the day; move an older one after the usual full-diff
check and two clean scheduled runs. Then, between two runs of the live sync,
run `link-void-readers-ready --config <live config> --apply`. That notes the
file in the ledger at once. Rollback before
any void: move the clones back (the sidecar then sits unread). After a
void, moving a reader back makes it see the deleted customer's old link
again (the status quo before the slice: safe, but the member's later
sign-up is held for staff).

### Releasing a customer held by an open write

There is no release command (checked at `017ec98`): the CLI has only
`check-config`, `init`, `run`, `status` and `check-credential`; the ledger
triggers forbid deleting a `writes` row and allow `UNCERTAIN` to become only
`RESOLVED`, which only a run sets (`_resolve_uncertain`) when the member
found under that MemberNo has the intended identity (G2 B2). Crash recovery
(`_recover_crashed_intents`) and `_create_in_ac2` hold the customer while
the write is `INTENT` or `UNCERTAIN`. A held customer is released only by
that lookup succeeding:

1. Signs: the alert `customer_held_by_open_write` or
   `ac2_customer_held_by_open_write` (or the count
   `ac2_create_uncertain`); later runs count `uncertain_write_unresolved`;
   `status` shows `uncertain_writes` above 0.
2. Wait past the 120-second write-once deadline, with no sync run and no
   bridge child (`powershell.exe` running the bridge) alive, then run one
   normal `run --config <config> --direction shopify_to_ac2`. If the save
   landed, B2 links it (`uncertain_write_resolved_linked`): done.
3. Still unresolved: list the open writes read-only, in the pre-flight
   style. The output is private (MemberNos and customer GIDs): keep it on
   the VM, never paste it into a ticket, PR or chat.

   ```powershell
   $ledger = "<state_root>\member_sync.sqlite3"
   python -c "import sqlite3, sys, pathlib; c = sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri() + '?mode=ro', uri=True); print(c.execute('SELECT write_id, member_no, customer_gid, created_at, code FROM writes WHERE state = ? AND direction = ?', ('UNCERTAIN', 'shopify_to_ac2')).fetchall())" $ledger
   ```

4. Check that MemberNo in the AutoCount screens, then search AutoCount for the
   same person under any other number (the 8 digits without `65`, the phone,
   the name). If staff already keyed them, go to step 4a.
   - That MemberNo is absent and the person has no record at all: the Owner
     may (an approved live step) create it by hand under exactly that
     MemberNo, with the customer's first + last name (the same
     words in the same order) and phone (none when the customer had no valid
     phone). The next run links it through B2.
   - `uncertain_write_identity_mismatch` on the next run means the typed
     name or phone differs (the Owner corrects it and runs again) or another
     person holds the number: then never link by hand.

   **4a. Staff already keyed this person under another number.** Never create
   a second member.
   - The sync's create landed (its MemberNo is in AutoCount): the next run
     links the sign-up to it. Staff remove or merge the record they keyed.
     Nothing else to link.
   - The create is not in AutoCount: staff renumber the record they keyed to
     the open write's MemberNo, with the sign-up's name (the same words in the
     same order) and phone. The next run links it and closes the write.
   - The record cannot be renumbered (for example a number with sales): leave
     it held and tell the Controller. Not checked: whether AutoCount allows it
     for a member with sales.
   - `link-pair` refuses these pairs on purpose.
5. Never edit ledger rows. The pending row stays `SKIPPED`; the link is the
   record. A customer that stays held is safe: the sync fails closed and
   never creates a second member.

### Forms watch: website sign-ups attached to an existing account (#155 slice FH1)

**The problem.** When someone signs up on the website with a phone our
Shopify store already holds, Shopify Forms attaches the sign-up to that
existing customer and drops the typed email and the member tags (the
person still sees "you're registered"). Design: #155 G0 of 17 Nov 2026
(shared phones and forms auto-heal), sections B8, B9, B12.

**FH1 writes nothing.** It reads, classifies and counts. No Shopify,
AutoCount, n8n or Gmail write; no new Shopify scope (the session check is
unchanged); no new mutation; ledger schema 3 unchanged. The heal itself
is a later slice (FH2), off by default, with its own owner OK.

**What the owner's copy Flow writes** (design section 6.1, "XB member
sign-up copy (no alert)"; trigger "Metaobject entry created" on the
sign-up form's entries, a 5-minute wait, then two "Send Admin API
request" actions on the entry's "Submitted by" customer):

| Written on the customer | Value |
|---|---|
| metafield `xb_form.submission_id` (`single_line_text_field`) | the entry's Submission id: 1-64 printable ASCII characters, no space |
| metafield `xb_form.submitted_at` | Submitted at: RFC 3339 with an offset (`2026-12-01T10:00:00Z` or `2026-12-01T18:00:00+08:00`, an optional fraction of a second); not more than one day ahead of the run |
| metafield `xb_form.email` | the email typed on the form |
| metafield `xb_form.phone` | the phone typed on the form |
| metafield `xb_form.first_name` | the first name typed on the form |
| metafield `xb_form.birthday_month` | the birthday month typed (may be empty) |
| tag `xb-form-signup` | added by `tagsAdd` |

The namespace, the six keys and the tag are constants in the code, not
settings: the Flow must use exactly these names. A record that is not
exactly these six text values is counted `forms_record_invalid`. The
owner's Flow test T1 records the raw shape of Submission id and Submitted
at; if either differs from the table, every record is `forms_record_invalid`
until the code or the Flow is changed.

**The switch.** In the sync config: `forms_watch_enabled: true` and
`forms_watch_since: "<YYYY-MM-DD>"` (the day the Flow went on; earlier
records are never read); `forms_watch_max_pages` 1-20 (default 4). In the
daily summary settings: `forms_watch_expected: true`. Only after the
owner's Flow is built and tested (design 6.2) and the live task runs a
commit with FH1 (an older commit refuses the keys). Off: set both back
to `false` (or remove them); nothing else changes.

**Rollback order.** Before the sync task or the daily summary task is moved
back to a commit older than FH1, remove the three sync keys
(`forms_watch_enabled`, `forms_watch_since`, `forms_watch_max_pages`) from
the live sync config and `forms_watch_expected` from the summary settings
first: an older commit refuses unknown keys, so the next run (or summary)
would refuse. The ledger rows the watch wrote (`forms_*` in `watermarks`)
may stay; older commits ignore them.

**What a run does** (after both directions, inside the same lock; a run
refused earlier reads nothing):

1. Prunes its seen-marks older than 120 days (never the mark of an
   unreadable record, see below).
2. Reads `customers(query: "tag:'xb-form-signup' AND
   updated_at:>='<day>'")`, oldest update first (Shopify's order: update
   time, then customer id), at most `forms_watch_max_pages` pages of 50.
   `<day>` is the day before the last complete read (whole-day filter, so
   that day is read again), never before `forms_watch_since`. A customer
   whose tags lack the exact tag (trimmed, any case) is dropped.
3. Parses each record strictly, skips any submission already seen (one
   seen-mark per submission in the ledger's `watermarks` table: name
   `forms_seen:` + a keyed digest of the submission id; value
   `<code>|<time>`; nothing the person typed is stored), and skips records
   submitted more than 119 days ago.
4. Classifies the rest (below) and counts.
5. **Progress (#155 FH1b).** Each customer read comes with its own Shopify
   cursor. A run that stops before the end (the page cap, a read failure,
   the K6 read budget or a failed K6 read) keeps the cursor of the last
   customer it fully processed, with its read day, in the `watermarks` row
   `forms_watch_cursor`; the next run goes on from there. So a large batch
   of updated tagged customers (a bulk edit, the backfill) takes a few runs
   but never stops the counting, nothing is skipped, and the seen-marks stop
   a second count of anything read again. Only a complete read moves the
   read day (the cursor is then cleared). A cursor from another read day is
   not used; a read that fails without moving from a kept cursor clears it
   (the next run reads the day again from its start). #155 FH1c: so does a
   kept cursor whose first page comes back empty with no next page.
   Shopify documents nothing on cursor stability, so that answer is not
   taken as the end: moving the read day there could skip customers never
   read. It costs one run (`forms_read_incomplete` and
   `forms_read_stalled`), and the seen-marks stop a second count.
6. A run that stops before the end counts `forms_read_incomplete`; one that
   also made no progress at all counts `forms_read_stalled`.

**The codes** (counts in the run summary and the digest; never an alert;
keyed `c-` refs only where a person may want to look):

| Case (C: the customer; E, P, F: the typed email, phone, first name) | Code |
|---|---|
| K1 C's email is E and C has `member-mg` | `forms_ok` (a normal sign-up) |
| K2 C's email is E, `member-mg` missing | `forms_same_email_tags_missing`, then `forms_would_heal_tags` (unused) or `forms_left_used` |
| K3 C's phone is P, the words of F are all words of C's name | `forms_attached_by_phone`, then `forms_would_heal` (unused) or `forms_left_used` |
| K4 as K3, but a word of F is not in C's name | `forms_other_person` (ref) |
| K5 as K3, but C's name or F has no word | `forms_held_name_unclear` (ref) |
| K6 K3, unused, and E is on another Shopify customer (one `customerByIdentifier` read; at most pages x 50 a run) | `forms_held_email_elsewhere` (ref) |
| K7 C's phone is not P and C's email is not E | `forms_unclassified` (ref) |
| K9 the record cannot be read | `forms_record_invalid` |

Also `forms_records_seen` (records read, each run) and `forms_records_new`
(records classified this run; equals the sum of the outcome codes). In the
digest `forms_records_seen` is the sum over the period's runs, so a record
read again by the overlap day counts again there: it is reads, not distinct
records. Emails compare trimmed and case-folded, phones by their digits
(all of them, country code included), names by words.

**Unreadable records and time limits** (#155 FH1b). A `submitted_at` more
than one day ahead of the run is unreadable (`forms_record_invalid`). The
seen-mark of an unreadable record is named by a keyed digest of the customer
and the raw values, and is never pruned, so the same unreadable record is
counted once however long it stays; a new submission changes the values and
is counted as new. #155 FH1c: a record refused only because its
`submitted_at` is too far ahead is marked under its submission id instead
(still `forms_record_invalid`, still never pruned). When its time later
comes within range, the same submission finds that mark and is not counted
again, so it stays counted once as `forms_record_invalid`. A Flow that
writes wrong times shows as a steady `forms_record_invalid`; fix the Flow,
and new submissions are classified normally. A readable record's mark is
pruned after 120 days, and a readable record older than 119 days is never classified, so a pruned mark
can never lead to a second count.

**"Unused"** (design B9) means all four of: `numberOfOrders` "0",
`amountSpent` zero, `canDelete` true, `state` `DISABLED` (never signed
in). Anything missing, null, unreadable or different (`ENABLED`,
`INVITED`, `DECLINED`) is used: fail safe. Whether in-store (POS) orders
count in `numberOfOrders` is not documented (FH2 test H0).

**The digest** gets a `forms` block only when the watch is on or a run of
the period counted a `forms_` code: each code's count, `not_healed`
(`forms_left_used` + `forms_held_*` + `forms_other_person` +
`forms_unclassified`), `would_heal` (`forms_would_heal` +
`forms_would_heal_tags`), `last_record_at` (newest seen-mark) and
`last_sign_up_at` (the last time a run saw a new sign-up row in the
ledger's `shopify_pending` table). Counts and times only.

**The daily email** (with `forms_watch_expected`): the summary builds the
line `Website sign-ups on an existing account (24h): not healed N (account
used N, held N) | would heal N | other person N` ("held" = the
`forms_held_*` codes and `forms_unclassified`). The email's event shape is
closed (the n8n workflow is unchanged), so the counts show in the email's
"Alerts 24h (runs)" line as `forms_not_healed`, `forms_account_used`,
`forms_held`, `forms_would_heal`, `forms_other_person`; they are figures,
not alerts, and never change CLEAN or STOP. The full line is in the VM
record (`daily_summary_<date>.json`, key `forms`).

A day with an incomplete read also shows `forms_read_incomplete` (and
`forms_read_stalled`, if any) in the alert line, and the line ends `| read
incomplete N runs (stalled N)`; a normal day shows neither.

**The WARN `forms_flow_silent`** (#155 FH1b, design B12): the newest
sign-up is between 6 and 72 hours old (both inclusive) and no copy record
was seen at or after it (a record up to 30 minutes before it still counts:
the sync can see the copy record a run or two before it first reads the
sign-up), or there is no record at all. Never right after a sign-up. It
shows as `forms_flow_silent=1` in the alert line, in the record's
`forms.warn` and in the printed answer's `forms_warn`. No STOP. What to do:
first look for `forms_read_incomplete` or `forms_read_stalled` in the same
email (the cap, not the Flow: see below); if neither, open the Flow in
Shopify admin (Apps > Flow), check it is on and its recent runs succeeded.

**How to read the counts.** "Not healed" is the one number for the
Controller: sign-ups that landed on an existing account and stay as they
are (used accounts, held cases, another person on a shared phone).
"Would heal" is what FH2 would fix (never-used accounts only); FH1 fixes
nothing. A steady `forms_record_invalid` means the Flow writes another
shape (check its inputs against the table above). A steady
`forms_read_incomplete` (every run, day after day) or any
`forms_read_stalled` means the reads cannot keep up or keep failing: raise
`forms_watch_max_pages` (up to 20) and check the run's errors before
blaming the Flow; the counts may be behind until it clears.

**Switch-on probe (#155 FH1c G2 N1).** If `forms_read_stalled` alternates
on consecutive runs (one run stalled, the next not) with no read errors and
no new sign-ups, raise `forms_watch_max_pages` by 1. That pattern is a
full last page at exactly the page cap, when Shopify still reports a next
page; it stops at the next tagged update, and the seen-marks stop any
second count meanwhile.

### UAT checklist

Per UAT run, before any create switch goes on for good:

1. Record `shared_phone_name_fallback`, `shared_phone_digit_fallback`,
   `shopify_phone_owned_by_other_name`, `name_fallback_one_word` and
   `name_fallback_initial` from the run summary's `counts`. All of them are
   counted in dry runs too (round 5): while `ac2_create_enabled` is off, a
   Shopify -> AC2 create refused only by that switch still counts the
   MemberNo rule it **would** use (`new_member_phone`,
   `shared_phone_name_fallback`, `shared_phone_digit_fallback`,
   `no_phone_generator_member_no`) next to `ac2_create_disabled`, plus the
   name reason; a create refused for another reason (for example
   `max_writes_per_run_reached` with the switch on) counts no decision,
   as before. `shopify_phone_owned_by_other_name` is counted whether or not
   `shopify_create_enabled` is on. With the switches on, the counts are those
   of the creates actually made. `name_fallback_one_word` counts a same-phone
   pair that did not link where either name has fewer than 2 words (it can
   never link); `name_fallback_initial` one where either name has a
   one-character word (an initial, or a one-character non-Latin word).
   Pending customers are re-read on every dry run, so the same customer is
   counted again in each run (L5).
2. Check in AutoCount which of those fallbacks came from a one-word name or
   initials on either side (for example a Shopify customer with only "Lee",
   or an AC2 `Name` with an initial), since those never link under the name
   rule.
3. Report to the Owner how many second AC2 member records a one-word name
   created (or, for AC2 -> Shopify, how many separate Shopify customers),
   before any create switch goes on.
4. Round 6: record `waiting_for_staff`, `phone_and_name_match`,
   `created_after_wait` and `possible_duplicate_member`. Check at least one
   sign-up that staff made by hand before the cutoff (it must be linked, with
   no AC2 write and its MemberType unchanged) and one left unmatched (it must
   wait until the cutoff, then be created with `ac2_create_member_type`).
   Report how many sign-ups staff did not make by the cutoff.
5. Round 7: record `memberno_and_created_time_match`,
   `memberno_exists_outside_window` and `created_time_missing`. Key at least
   one member on the spot with MemberNo `65` + 8 digits (it must link, with
   no AC2 write, whatever name staff typed) and check one where the times
   are more than `memberno_link_window_minutes` apart (default 1440 from
   22 Dec 2026, 60 from round 10; UAT r4 ran at 10; it must alert, never
   create). `CreatedTime`
   is the time the New Member form was opened. Compare one
   member's `CreatedTime` with that customer's sign-up time
   (`registration_at`: the `createdAt` of the `membership.start_date`
   metafield, UTC; round 7c, not `Customer.createdAt`) to confirm the
   8-hour conversion.
6. Round 7c: run the initial link dry run and record its counts and
   conflicts; after the Owner's approval, apply it and check one linked
   customer (link only, nothing changed in AC2 or Shopify). Then check a
   sign-up whose staff member was keyed with the 8 digits only (it must
   link by time) and one sign-up from an older Shopify account (it must
   link by its sign-up time).

## Go-live (production)

Spec: the G0 go-live design (private store; public summary on #155) with the
Owner's SCOPE-CONFIRMED of 29 October 2026 (Q1 type `Default`, live `GUEST`
since S5, see `ac2_create_member_type`; Q2 = A no
create without a phone on the live book; Q3, Q4, Q6, Q8, Q9 as recommended;
Q5 start at 15 minutes and state the safe minimum; Q7 the member type check
approved). Nothing in this repository runs any step below. VM Claude runs
them on the AC2 VM; every step from S1 on needs its own Owner OK, named in
the OK.

### What the code admits on the live book

| Layer | Live book `AED_XBOUNDARIES` | Still refused |
|---|---|---|
| Python config (`parse_config`) | Exact name only; `ac2_credential_target` must be `XB-AC2-MemberSync`; `ac2_login_mode` must be stated: `owner_shared` (the Owner's own user, `ac2_refused_user_ids` empty) or `dedicated` (`ac2_refused_user_ids` lists at least the Owner's AutoCount user ID) | A missing or unknown `ac2_login_mode` (`sync_config_ac2_login_mode_live_required`, `sync_config_ac2_login_mode_invalid`); `owner_shared` with a refused list; any other name or lookalike (`autocount_book_not_authorised`); `ac2_create_without_phone` `true`; `XB-AC2-MemberSync` in a test-book config (`sync_config_ac2_credential_target_live_only`) |
| Ledger | Schema v3, a fresh ledger in its own state root (example `C:\XB\xb155-member-sync-live`) | A test ledger with the live config and the reverse (`sync_ledger_binding_mismatch`, also for `status` and `digest`) |
| Engine | Same rules as the test book, plus: a sign-up with no usable phone is never created (R8) | `GetNextMemberNo` (`member_no_generator_not_authorised`) |
| PowerShell book guard | `sync-lookup`, `sync-changelog`, and `write-once` with payload profile `sync_p1`. The operation is checked before stdin; the profile once the payload is read, before any session, login or claim. Also (#268) the one-off member type move's `type-move-*` operations, only with profile `type_move_p1` and only through their own entry point (`member_type_move_runbook.md`) | Every other operation, `next-member-no` included, any other profile (`type_move_p1` on a sync operation and `sync_p1` on a `type-move-*` operation included) and any caller without an operation (`production_book_not_authorised`) |
| Write-once `sync_p1` | MemberNo free, then the member type exists (`SELECT COUNT_BIG(*) FROM MemberType WHERE MemberType = ?`, the one new pinned read, one parameter), then the claim | `member_no_taken`, `member_type_unknown`: refused before the claim, proven not written |

Unchanged: the identity proof after login (declared `DBName` = `DB_NAME()` =
the pinned book, host), the outbound-quiet check, the host and assembly
pins, the SQL deny pattern (no SQL text may name the production book), the
Core's environment gate (`production_environment_not_authorised`), the
owner console and E7 scripts (they type and pin `AED_TESTINGAPI`), the
pinned gateway adapter and the `member_gateway` tree. Every book-name
compare is ordinal (closes open item 4). The closure matrix of the design
is pinned row by row by the `test_row_*` tests in `tests/test_member_sync.py`
and `tests/test_member_sync_bridge_ps.py`.

### Order, OKs, pass bars and rollbacks

| Step | What | Owner OK | Pass bar | Off switch / rollback |
|---|---|---|---|---|
| S0 | This PR: G2 review, Owner merge | OK-0 (merge) | G2 PASS; CI green on the exact head | Revert the PR (nothing runs on merge) |
| S0b | Test-book smoke at the merged SHA (inside the existing UAT gate): first the credential migration (Owner re-stores the test-book login under `XB-AC2-MemberSync-Test` and sets it in the UAT config, "AutoCount login and credential" above), copy the UAT ledger, then `check-config`, `check-credential`, one `initial-link` dry run, one `run --direction shopify_to_ac2` | none (test book, no writes) | The v2 UAT ledger opens as v3 with no other change; no new refusal code (a UAT config still naming `XB-AC2-MemberSync` gets `sync_config_ac2_credential_target_live_only`: do the migration, then repeat); 0 writes either side | Restore the ledger copy |
| S1+S2 | Live read-only check: `prepare-state-root` for the new root, the live config (all switches off, cutover = the minute S2 starts), `check-config`, `check-credential`, `init`, initial-link dry runs until `complete: true`, then one `run --direction shopify_to_ac2` | OK-1 "LIVE READ-ONLY" | Book `AED_XBOUNDARIES`; `check-config` shows `ac2_login_mode` `owner_shared` and `ac2_refused_user_ids_count` 0; credential masked (the Owner's user, last 3 characters); the Owner's own AutoCount session on the VM is still signed in after each login of S1 (Owner session check, see "AutoCount sign-in and licence"; recorded yes/no); no `book_*`, `vendor_query_*`, `outbound_*`, `user_script_present` refusal; counts recorded (would link, no phone, no member, conflicts, `initial_link_cursor_stuck` 0); the run returns only `initial_link_not_complete`; 0 writes; after the first initial-link dry run ends, AutoCount's logged-in users list shows the Owner's user only for the Owner's own session (the sync's session released when the bridge child exits; read-only check, see "AutoCount sign-in and licence") | Nothing live to undo; the live ledger may be deleted (no links yet) |
| S3 | `initial_link_enabled` true, `initial-link --apply` until complete, back to false | OK-2 "INITIAL LINK" (may be merged with OK-3, Q8) | `initial_link_linked` = the last dry run's would-link; one linked member unchanged in AutoCount | Before S5 only: archive the live ledger and redo S1-S3 (no external effect). After S5, never delete the live ledger |
| S4 | Shadow schedule: `changelog_xml_column` `"Content"`, installer dry run (no `-Register`) output reviewed, one manual `run --direction both` as the task account, then `-Register` | OK-3 "SHADOW SCHEDULE" | 3 scheduled runs with result 0 or 3 and only expected alerts (`waiting_for_staff` counts, `sign_up_past_cutoff_create_disabled`, `no_phone_sign_up_needs_staff`, `memberno_*`, `ac2_pending_would_create_backlog`); 0 writes; `digest` readable and its `runs.duration_seconds_max` well under 600 s (above about 300 s: lower `max_pending_rechecks_per_run` first, "Schedule" below); then at least 2 days in shadow | Disable `\XB\XB-MemberSync` in Task Scheduler |
| S5 | `max_writes_per_run` 1 and `ac2_create_enabled` true before a 06:00 run; check the first create in AutoCount and at one till; then `max_writes_per_run` 5 | OK-4 "AC2 CREATES" (never merged) | First create correct (MemberNo, type = `ac2_create_member_type`, live `GUEST`, name, mobile, DOB, RegisterDate, no ExpiryDate) and seen at a till; no `uncertain` write; `created_after_wait` raised; no duplicate next run | `ac2_create_enabled` false (next run). A wrong record is fixed or deleted by the Owner in AutoCount; the sync has no update or delete |
| S6 | **Cancelled (owner, 22 Nov 2026); not run.** (#155 BF2b rewrite; design 6.3-6.4, the BF2a procedure steps 2-6.) Before: the live task moved to the merged BF2b commit (its own VM step, switches as now, two clean scheduled runs). One attended sitting, owner present: the three tasks paused; the Flow list re-checked (nothing on "Customer created"); owner adds `write_customers` to **XB AutoCount Member Sync**; live config `shopify_create_enabled: true` (backup first) and `check-config`; the P0 probe (test-book config, the owner's test email and phone, the dry run showing only the probe member first); the P1 pilot of 3 live members (`backfill-members --apply --max 1`, three calls); the daily summary settings `shopify_creates_expected: true`; the tasks resumed. No other test-book probe is needed (the old Q3/Q9 probe is replaced by P0) | OK-5 "SHOPIFY CREATES" (never merged) | P0: first name, email, phone, tags `ac2-member` + `ac2-backfill`, MemberNo metafield, birthday month as a month NAME, email and SMS "not subscribed", not invited, no email in the timeline or the test mailbox, one "MG member dates" Flow run ending "None"; P1: each of the 3 checked the same way; the next live run and `digest --hours 1` clean; the next daily summary CLEAN with S6 creates counted | `shopify_create_enabled` false AND remove `write_customers` (with only one of them every run refuses on scope, `shopify_token_scope_not_expected`, which is safe but stops the sync); summary setting `shopify_creates_expected` back to false; created customers carry `ac2-member` (and `ac2-backfill` for the backfill's) and can be deleted by hand while they have no orders |
| S7 | Hypercare, 14 days: `digest --hours 24` and `status` daily, masked counts and `runs.duration_seconds_max` to the Controller | none (read-only) | No action-needing alert left open; `duration_seconds_max` stays under about 300 s (else lower `max_pending_rechecks_per_run`) | Disable the task after two non-0/3 results in a row |
| P3 | Probe in observe mode, after S5 has passed: VM clone to the merged #155 P1+P2 SHA, the probe task registered with `probe_wake_enabled` false, 3 days ("Immediate create (after S5)" below) | "PROBE OBSERVE" | Would-wake times match real sign-ups (one `would_wake` per new sign-up, within about 2 minutes of it); no wake storm (fewer than about 3 per sign-up, digest `probe.days`); the probe finishes in under 10 s; no AutoCount session from the probe in AutoCount's logged-in users list; the main task unchanged | Disable `\XB\XB-MemberSync-Probe` |
| P4 | Immediate creates: staff briefed on the procedure below first; blocker A6 cleared; the A5 test-book UAT passed (one immediate create, plus a duplicate-MemberNo save in the HQ screen, which AutoCount must refuse); `immediate_create_enabled` and `probe_wake_enabled` true, window `all_day`, caps 6 and 144; 7 days | "IMMEDIATE CREATES" (never merged with OK-4 or OK-5) | 7 days: digest `create_latency_seconds.p95` at most 120 (sign-up to HQ create at most 2 minutes); every counter case seen at the till, with its time recorded; 0 till-side duplicate MemberNos; no `uncertain_*`; the Owner's session never signed out; caps never hit by real traffic (`caps.create_rate_capped` 0) | Any of the three off switches below |

S5 and S6 must stay separate OKs, and never merge with OK-0. P3 and P4 are
separate OKs too, after S5 (at least 3 clean S5 creates seen at a till and
the P0 checks done, owner 4 Nov 2026).

Before S6 (the Q9 probe login, G2 #281 LATER-3): the probe runs with the
test-book config, which signs in with its own target
`XB-AC2-MemberSync-Test` (the test-book login), never the live sync user.
Before the S6 sitting, run `check-credential` on that test config: it must
show the test-book user's last 3 characters, and `check-config` must not
return `sync_config_ac2_credential_target_live_only`. Otherwise do the
credential migration first, so the probe does not fail
(`autocount_login_rejected`) inside the one-sitting window.

### Schedule: interval and the safe minimum

`scripts/install_member_sync_task.ps1 -IntervalMinutes` defaults to **15**
(Owner Q5) and refuses anything below **10 minutes, the safe minimum**:

- Run time and login cost. Every bridge operation is its own PowerShell
  process with its own AutoCount login (one lookup, one ChangeLog read, one
  write each). A run makes them one after another: about 2 plus one per
  pending sign-up re-checked plus one or two per pending AC2 member (at most
  20 per run) plus up to 20 for the duplicate watch. Worst case (G2 #281
  LATER-2) about 160 children in one run: up to 100 pending sign-up
  re-checks (`max_pending_rechecks_per_run` 100), 20 new sign-ups, 20
  duplicate-watch lookups, 1-2 ChangeLog reads, 1 batch lookup and up to 20
  more lookups on the AC2 side. The re-check backlog grows during shadow,
  because past-cutoff sign-ups stay PENDING while AC2 creates are off. How
  long one login takes on the VM is not known yet; S4 measures it (`digest`
  prints `runs.duration_seconds_max` and `duration_seconds_median`).
- Run-time check (S4, then daily in S7): compare the digest's
  `duration_seconds_max` with the 520 s limit (the error-alert wrapper stops
  a run at 520 s, before the task's own 600 s limit). If it passes about
  300 s, lower `max_pending_rechecks_per_run` (config edit, next run). A
  longer interval does not help: it does not shorten a run, only spaces the
  runs out, and a run that reaches the limit is still stopped part-way.
- At the limit Task Scheduler stops the run part-way. That is safe (the OS
  releases the ledger lock; an open INTENT becomes UNCERTAIN and holds its
  customer; nothing is re-sent), but the run's remaining work waits for
  the next run.
- The task's execution limit is 10 minutes (`PT10M`). With an interval of at
  least 10 minutes a new start never meets a run that is still inside its
  limit, so `IgnoreNew` only ever skips a start behind a hung run.
- AutoCount licences (VM fact V9: 5 concurrent): the sync holds one, only
  while one bridge child runs. Within a run the children run one after
  another, and `IgnoreNew` and the ledger lock stop a second runner. One
  exception (G2 #281 LATER-2): when Task Scheduler hard-stops a run at the
  limit, a write-once child it started may be left running on its own (at
  most 120 s: its own deadline watchdog stops it), so it can briefly
  overlap the next run and hold a second licence for that time.
- Licence release (carried from G1/G2 #281; confirm at S1, read-only): when
  the first initial-link dry run (the first command that logs in) has
  ended, open AutoCount's logged-in users list (as the Owner, on the VM)
  and check that the sync's session is gone (in `owner_shared` mode: the
  Owner's user is listed only for the Owner's own session, as before the
  run), and that no `powershell.exe` bridge child is left in Task Manager.
  If the sync's session is still listed after the child exits, stop and
  report before any further step: every run would then hold a licence
  until AutoCount times the session out.
- Run-time measurement before any interval under 15 (carried from G1/G2
  #281): S4's `digest` gives the first `duration_seconds_max`; the rule
  below needs the S7 digests on 3 days in a row.
- ChangeLog volume (V5): about 272,000 rows in 30 days, but the sync reads
  only Member inserts after its ID watermark (3-8 new members a day, median
  3), at most 200 per run: the volume is no limit at any interval.
- Shopify: a run sends a handful of Admin GraphQL queries (session check,
  one or a few registration pages, customer reads and phone searches for the
  pending rows). Shopify's limit is cost-based per app and store; this load
  stays far below it at 10 minutes too.
- What a shorter interval changes: only how soon links and walk-in creates
  appear. Decisions do not depend on it: links compare stored times, and
  AC2 creates still wait until 06:00 the next day.

Rule: go below 15 minutes only when the S7 digests show the longest run
under half of the new interval on 3 days in a row. Below 10 minutes needs a
code change (the execution limit and this floor) and its own review.

### AutoCount sign-in and licence (VM fact V9)

- Owner decision, 30 Oct 2026 ("Use my login"): the sync signs in with the
  Owner's own AutoCount user, the same login the October UAT used, read
  from the Credential Manager target `XB-AC2-MemberSync` of the task
  account. The Owner's user is also signed in on the VM all day, so each
  bridge child opens a second session of the same user. The live config
  records the choice (`"ac2_login_mode": "owner_shared"`,
  `"ac2_refused_user_ids": []`) and refuses any other target; the code has
  no default for the mode on the live book. `check-credential` shows only
  the user ID's last 3 characters.
- Other mode, `dedicated` (the 29 Oct design, kept for a switch-back): a
  separate AutoCount user for the sync, with the Owner's user ID in
  `ac2_refused_user_ids`, so a credential holding the Owner's user is
  refused (`ac2_credential_user_refused`, exit 2) before any bridge child
  starts. Switching is a config edit plus a new `cmdkey` entry; the Owner
  creates that user in AutoCount first.
- Owner session check (S1, read-only, `owner_shared` mode): it is not known
  whether a second sign-in of the same user signs the first one out (the
  October UAT did not record it). Before S1, the Owner has their AutoCount
  window open and signed in on the VM. After `check-credential` (no login
  yet: a baseline), after the first initial-link dry run (the first command
  that logs in) and again after the S2 run, the Owner checks that window is still signed in
  and usable (open any list, no sign-in prompt, no "signed out" or
  "session ended" message), and records yes or no each time. If any answer
  is no: stop, run nothing further, report; the sync then moves to
  `dedicated` mode (a separate AutoCount user, Owner's OK), and S1 is
  repeated in that mode.
- When AutoCount refuses the sign-in (the user is already signed in
  elsewhere in a way AutoCount rejects, all licences are in use, a wrong
  password): the reviewed login fails, the bridge returns a fixed code
  (`autocount_login_rejected` or the stage code), the run stops with exit
  2, and nothing is written (a create fails before its claim and is proven
  not written). This is the same in both modes (closure matrix row V9d).
  The next scheduled run tries again; a run never retries a login. In
  `owner_shared` mode the Owner's own attended use of AutoCount continues
  while the task runs; in `dedicated` mode do not run attended commands
  with the sync user while the task is running: disable the task first.
- Licence use: the Owner's all-day session holds one licence; the sync
  holds one more (of the five), for the length of one bridge child, also
  in `owner_shared` mode, where it is a second session of the Owner's user.
  Not two sync sessions at once, except briefly after a run is
  hard-stopped at the execution limit, when an orphan write-once child (at
  most 120 s) can overlap the next run (above). Assumed, not VM-checked:
  that the second session of the same user takes its own licence. S1
  checked only that the sync's session is released from the logged-in
  users list after the child exits.
- Audit fields (`owner_shared` mode, accepted by the Owner on 30 Oct 2026):
  AutoCount records the signed-in user as the creator of a record, so a
  member the sync creates shows the Owner's user as its creator, the same
  as one the Owner keys by hand. The sync's own ledger (`writes`, keyed
  refs) is the record of which members the sync made. Assumed, not
  VM-checked: that AutoCount records the signed-in user as creator. It is
  confirmed on the first S5 create.

### Scheduled task account (VM fact V8, design T1)

The task runs as the 2-letter Windows account that owns the Credential
Manager target, the DPAPI token cache, the Shopify environment variables
(user scope) and the state root, with logon type **Password** (the Owner
types the Windows password into the prompt; it goes straight to Task
Scheduler). S4U is refused by the installer: an S4U task can read neither
Credential Manager nor the DPAPI cache. Dry run first (the default), then
register only with the OK for S4:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_member_sync_task.ps1 -UserId "<PC>\<account>" -ConfigPath "<live config>" -PythonExe "<full path to python.exe>"
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_member_sync_task.ps1 -UserId "<PC>\<account>" -ConfigPath "<live config>" -PythonExe "<full path to python.exe>" -Register
```

The dry run prints the task XML that `-Register` registers: folder `\XB\`
(pinned: `-TaskPath` accepts only exactly `\XB\`, G2 #281 LATER-4),
name `XB-MemberSync`, one trigger repeating every `-IntervalMinutes` with no
end, `IgnoreNew`, `PT10M`, `LeastPrivilege`, logon `Password`, action
`python <repo>\directlocal\xb_member_sync_alert.py run --config <live config> --direction both`
(the sync through its errors-only alert wrapper: "Error alerts" below).
It never replaces an existing task.

**Did-it-run file for the daily health check.** Add `-StatusDir "<Drive status folder>"` to the installer and the task runs `directlocal\xb_task_run_status.py member_sync` instead: the same tool, config and exit code, and after every run a codes-only `last_run_status.json` (job, finish time, mode, result, exit code, one closed code; no member data) in that folder. The folder must exist and may not be a drive root or inside a `state_root` of the config. Without `-StatusDir` the dry run says the health check cannot see the task. An installed `\XB\XB-MemberSync` is moved over at daily health step HG3a; then step HG4 switches its health row on ([daily health check](../daily_health_check.md)). `-StatusDir` is for the main task only: `-Probe` refuses it.

### Hypercare alerts that need action

These alert codes need someone to act. This list is, code for code, the
closed list `ACTION_ALERTS` in `Member Sync - Daily Summary` (a test checks
that the two match; no prefix match): a CLEAN morning that carries one of
them is still emailed (#288 fix 1, G2 C1).

- `create_rate_capped`: #155 P1: a cap was reached; the held sign-ups wait
  for room or the 06:00 rule; at most one alert per hour.
- `possible_duplicate_member`
- `memberno_exists_outside_window`
- `memberno_conflict`
- `initial_link_member_no_conflict`
- `customer_held_by_open_write`
- `ac2_member_hold_stuck`
- `shopify_pending_backlog`
- `no_phone_sign_up_needs_staff`: staff key that member by hand; it stays
  unlinked in phase 1.
- `member_type_unknown`: the configured type is missing in the book; every
  create is refused until fixed.
- `ac2_pending_would_create_backlog`: expected in shadow; after S6 it means
  the backlog is draining: once `shopify_create_enabled` is true the whole
  AC2 queue is read oldest first by ChangeLog ID, so a new walk-in waits
  behind the older backlog (G2 #281 LATER-1).

Also needing action, but not alert codes: an uncertain write (the sync
counts it under `uncertain_write_*`; the summary's open uncertain writes
make the morning STOP, `uncertain_writes`) and a refusal (exit 2, for
example `ac2_credential_user_refused`; the summary makes the morning STOP,
`task_last_result`, when it is the sync task's last result). A morning whose
alert list was cut to 20 codes (`other_alert_codes`) is emailed too, since a
cut code may be one of the above. The daily summary that emailed them is off
(owner, 6 and 7 Dec 2026). The errors-only alert ("Error alerts", next)
emails `possible_duplicate_member`, `member_type_unknown`, open uncertain
writes, refusals and every alert that is not a staff matter within the run
that finds them; the staff matters listed there are not emailed.

### Error alerts

Owner, 6 Dec 2026: a member-sync failure is emailed as a short errors-only
alert, silent while all is fine (the daily summary is off). The task
`\XB\XB-MemberSync` runs `directlocal\xb_member_sync_alert.py` with the same
arguments as before (`run --config <live config> --direction both`). The
wrapper:

1. runs `xb_member_sync.py run` (unchanged) as a child with the same
   interpreter and arguments, and passes its output through;
2. stops the child after 520 seconds, before the task's own 10-minute limit,
   the same way the limit stopped it before (an open write stays UNCERTAIN and
   holds its customer); the task's last result is then 1;
3. after a completed run only, runs `xb_member_sync.py digest --hours 1`
   (read-only: no lock, no login, no write);
4. when something needs fixing, POSTs one codes-only
   `xb.member_sync.error_alert.v1` event to the n8n workflow
   `Member Sync - Error Alert` (`n8n-workflows/member_sync_error_alert.workflow.json`),
   which emails it through `XB Ops Alert Email` as a table-first report
   (step E3b): subject `[XB alert] <outcome of the first code>`
   (for example `[XB alert] Member sync refused to run`), one table row per
   code (the code as the row's small tag) and "Next: Forward this email to
   Claude."; the fold key stays `<first code>` (`+N` when there are more);
5. after a completed run, when the task's time allows, reads the open missed
   matches and emails the new ones once and every open one on Mondays
   ("Missed matches" above);
6. exits with the sync's own exit code, so the task's last result means what
   it meant before.

| Code | Means | First look |
| --- | --- | --- |
| `sync_refused` (with the refusal code) | exit 2: the sync refused to run (credential, config, ledger, lock ...). An AutoCount login or read failure is a refusal too, for example `bridge_read_failed:autocount_login_rejected` or `bridge_read_failed:autocount_sql_connection_failed` | the refusal code in this runbook; for `bridge_read_failed:*`, AutoCount and its bridge; for `missed_matches_missing` and `link_undos_missing`, "A lost file stops every member tool". `ledger_locked_by_another_owner` while an import sitting holds the sync is not sent ("An import sitting") |
| `sync_timed_out` | the run took over 520 seconds and was stopped | the next run's result; open uncertain writes |
| `sync_crashed` (with the exit code) | an exit code other than 0, 2 or 3 | run `run` by hand on the VM |
| `sync_no_answer` | exit 0 or 3 without the result line | as `sync_crashed` |
| `runs_unfinished` (with a count) | runs of the last hour that did not finish (digest) | the digest |
| `uncertain_writes` (with a count) | open UNCERTAIN writes; each holds its customer (digest) | `digest --hours 1`; never send the write again by hand |
| `possible_duplicate_member` | the alert of that name | "Hypercare alerts that need action" |
| `member_type_unknown` | every create is refused until the type exists in the book | "Hypercare alerts that need action" |
| `shopify_write` | a Shopify customer create while `shopify_create_enabled` is false, or an uncertain create | stop the sync first (off switch), then look |
| `alert_unexpected` (with the alert codes) | a run alert that is not a staff matter (below), for example `changelog_id_reset_detected`, `changelog_row_unparsed`, `member_linked_to_other_customer`, `shopify_customer_linked_to_other_member`, `ac2_member_hold_stuck`, `missed_match_unrecorded`, or any code added to the sync later | the alert's row in "Hypercare alerts that need action" or the sync's code; `digest --hours 1` |
| `digest_failed` | the digest after a completed run refused or did not answer | run `digest --hours 1` by hand |
| `missed_matches_failed` | the missed-match list after a completed run refused or did not answer (no missed-match email until fixed) | run `missed-matches` by hand |

- Errors only: a clean run sends nothing, and so does a run whose only
  alerts are staff matters. The staff matters are a closed list:
  `waiting_for_staff`, `created_after_wait`, `no_phone_sign_up_needs_staff`,
  `max_writes_per_run_reached`, `shopify_pending_backlog`,
  `ac2_pending_would_create_backlog`, `customer_held_by_open_write`,
  `create_rate_capped` and every `memberno_*` code. `created_time_missing`
  and the `memberno_*` codes with a sign-up are missed matches: their own
  email, not an error ("Missed matches" above). Every other alert is
  emailed (`alert_unexpected`), so a new alert never goes silent. There is
  no heartbeat and no daily OK mail.
- Once per problem per Singapore day: the same code is not sent again that
  day; a refusal counts per refusal code and an unexpected alert per alert
  code, so a different AutoCount refusal later the same day is still sent.
  One email names at most 5 unexpected alert codes; the rest go at the next
  run. Only n8n's 200 answer counts as sent: a 400, 500, 502 or no answer
  is not, so the next run (15 minutes later) tries again.
- The event carries closed codes, the sync's refusal and alert codes, two
  counts, the exit code and the time only: never a name, phone, email,
  MemberNo, customer reference or path.
- Settings: `member_sync_error_alert.json` in the same folder as the live
  sync config (no new key in the sync config); example
  `config/member_sync_error_alert.example.json`. `output_dir` is a local
  folder outside the sync state root; it holds
  `member_sync_error_alert_state.json`: today's sent codes and `last`, the
  latest outcome (`at`, `status`, `http_status`, `codes`) whenever a run
  found a problem, including `already_sent_today`, `disabled`,
  `secret_unavailable`, `send_failed` and `internal_error`. The webhook secret is a Windows Credential Manager generic
  credential of the task account (`send.secret_credential_target`), sent in
  the header `send.auth_header_name`. Check the file with
  `python <clone>\directlocal\xb_member_sync_alert.py check-settings --config <live config>`.
- The alert never stops or changes the sync: missing or refused settings, a
  missing secret or a failed POST only change the wrapper's last stderr line
  (`{"member_sync_error_alert": <status>, ...}`), which Task Scheduler does
  not keep, and `last` in the state file (missing or refused settings and an
  invalid output folder leave no state file, only the stderr line). Until the
  health check reads `last` and watches `Member Sync - Error Alert`
  (planned), a broken alert route is seen only on the VM.
- Off, keeping the sync: set `send.enabled` to `false`. Back to the plain
  sync: `scripts\xb_repoint_task_clone.ps1 -RestoreFromXml <backup> -Apply`
  with the backup the re-point wrote (the action goes back to
  `xb_member_sync.py run`). On: re-point the task to a pinned clone with
  `-NewScript xb_member_sync_alert.py` (vm_pinned_clones_runbook.md).

### Daily summary email (#288 slice 3)

**Off (owner decision).** The VM task `\XB\XB-MemberSync-DailySummary` was disabled on
6 Dec 2026 and the n8n workflow `Member Sync - Daily Summary` was deactivated on
7 Dec 2026 (it stays in n8n, not archived). The daily health check no longer
watches it. Member-sync errors email through the errors-only member-sync error alert
(`Member Sync - Error Alert`), live since 8 Dec 2026. Turning the summary back on needs the
owner's OK: activate the n8n workflow first, then re-enable the VM task, so the
VM never posts into an inactive workflow. The rest of this section describes
how it worked.

A separate read-only task, `\XB\XB-MemberSync-DailySummary`, runs once a day
at 06:40 SGT (after the 06:00 deferred-create run and the 06:15 and 06:30
runs) as the sync's own task account, and reports one summary that replaces
the manual daily check: `[XB daily] MEMBER-SYNC STOP <date>` (and `WARN` once
a member tool is switched on: see "Member tools in the email" below). Design:
#288 G0 sections 3, 4 and 6.

**Errors only (owner, 22 Nov 2026: "Yes, errors only").** A CLEAN morning is
not emailed. The task still POSTs its event every morning, because n8n's
answer is the proof that the summary ran:

| Morning | n8n `Member Sync - Daily Summary` | Answer | VM record `email_status` | `xb_alert_email_log` row |
|---|---|---|---|---|
| WARN or STOP | emails `[XB daily] MEMBER-SYNC WARN/STOP <date>` | 200 | `sent` | `sent` (by `XB Ops Alert Email`) |
| CLEAN with FIRST CREATE, the forms watch's `forms_flow_silent`, an action alert ("Hypercare alerts that need action" above) or a cut alert list (`other_alert_codes`) | emails `[XB daily] MEMBER-SYNC CLEAN <date>` (it asks for an action) | 200 | `sent` | `sent` |
| any other CLEAN morning | **no email**; `Log Clean Summary` writes one row | 202 | `logged_clean` | `clean_not_sent` (system `MEMBER-SYNC`, key `daily_summary`, severity `INFO`) |
| email or row failed | none | 502 / 500 | `send_failed` | `send_failed` or none |

The daily health check (`XB Daily Health`) no longer watches this summary
(owner, 6 Dec 2026: taken out after it FAILed `summary_missing` every morning
from 2 Dec; [daily_health_check.md](../daily_health_check.md), "Member-sync
summary taken out"). Its `clean_not_sent` rows are still written, but nothing
reads them. A failed summary email is still seen: `XB Ops Alert Email` logs it
as a `send_failed` row (system `MEMBER-SYNC`), and the health check's `n8n
workflows` job reports every `send_failed` row as WARN `alert_email_failed`.
Every email ends its action with "Next: forward this email to Claude." (owner
rule, 21 Nov 2026): the STOP line and the FIRST CREATE line carry it, and an
email with neither has it as its last line.
So a summary that stops running, a failed POST or a failed row insert is not
reported to anyone; only a failed summary email is (above).
The CLEAN email text itself is unchanged; it is simply not sent.
Script `directlocal/xb_member_sync_daily_summary.py`, settings
`config/member_sync_daily_summary.example.json`, installer
`scripts/install_member_sync_summary_task.ps1`, n8n workflow
`n8n-workflows/member_sync_daily_summary.workflow.json` (it calls the shared
`XB Ops Alert Email` sub-workflow).

**What it reads (each step read-only):**

| Daily-check step | Automated as |
|---|---|
| 1 Task state | `Get-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-MemberSync' \| Get-ScheduledTaskInfo` (a PowerShell child that only reads) |
| 2 Config | `xb_member_sync.py check-config` (child process) |
| 3 Digest | `xb_member_sync.py digest --hours 24` (child process; no lock, no migration, no login) |
| 4 `status` | **Never run**: it takes the ledger lock, so a 15-minute run starting meanwhile would refuse. Its counts come from the digest. |
| 5 Members per type | `SELECT MemberType, COUNT_BIG(*) FROM dbo.Member GROUP BY MemberType` |
| 6 Creates in 24 h | Digest counts (`ac2_member_created`, `created_immediately`, `created_after_wait`). The digest has no per-create list, so the email has no per-create time or link line; alert refs show `***` plus the last 3 characters. "FIRST CREATE" when no earlier daily record saw a create (settings `first_create_already_seen` covers creates made before the task existed). |
| 6a New AC2 members | `SELECT COUNT_BIG(*) FROM dbo.ChangeLog WHERE TableName = N'Member' AND ChangeType = N'I' AND ChangeTime >= DATEADD(hour, -24, GETDATE())`, minus the sync's creates; links compared with yesterday's record |
| 7 Owner session | Not automatable without touching AutoCount: always `owner_session: not_checked` (G0 Q4) |

The two SELECTs use Windows authentication, `ApplicationIntent=ReadOnly`, the
sync's own book (from `check-config`), and the stock export's identity guard
on the same connection: never the `sa` login, `DB_NAME()` must be the book,
and a `sysadmin` or `db_owner` identity is refused unless the settings say
`allow_privileged_identity: true`. If the account has no `SELECT` right (or
pyodbc is missing), those two lines say `not available (<reason>)` and the
summary still sends.

**It never** takes the ledger lock, opens the ledger itself, runs `status`,
`run`, `init`, `initial-link` or an installer, starts the bridge, signs in
to AutoCount, uses the `sa` login, writes the ledger or the sync config,
changes a scheduled task, or prints personal data. Static and runtime tests
prove each (`tests/test_member_sync_daily_summary.py`).

**STOP codes (closed list, in email order):**

| Code | Meaning |
|---|---|
| `task_state_unavailable` | The sync task could not be read |
| `task_last_result` | `LastTaskResult` is not 0 or 3. Only a run in progress (0x41301) is fine: a run killed by the time limit (0x41306) or a task that has not run yet (0x41303) stops. The task is read once a day, so one bad result stops (the manual check asked for two in a row). |
| `task_disabled` | The sync task's state is `Disabled`. A dead sync must not read CLEAN, even when its last result was 0. |
| `check_config_failed` | `check-config` refused or did not answer. This is also what a broken or missing live sync config gives: the summary still records and sends. |
| `config_unexpected` | `shopify_create_enabled` is not exactly false (missing counts; #155 BF2b: with `shopify_creates_expected: true`, true is expected too), the member type is not `expected_member_type` (GUEST), or the live config's `state_root` is not the `sync_state_root` in the summary settings (the email line says `state_root_as_in_settings=no`) |
| `digest_failed` | `digest` refused or did not answer |
| `no_runs` | No completed run in 24 hours, with the digest readable. A dead sync must not read CLEAN. |
| `unfinished_runs` | More than 1 unfinished run in 24 hours, or (#155 BF2c) any `backfill-members` call that did not end normally (the digest's `backfill_members.unfinished`: killed before it stored its end, or ended by an error or an interrupt), with or without the settings below |
| `shopify_write` | Any Shopify write: every outcome code of the sync's one Shopify mutation that means a create was sent (`shopify_customer_created`, `shopify_create_uncertain`; #155 BF2a removed the "without phone" code with its path). A test reads `xb_member_sync.py` and fails if it counts a create outcome that is not on this list. #155 BF2b, with creates expected or a backfill window in effect (below): an uncertain or rejected create, a create while the config says off, or a backfill write outside a declared window |
| `uncertain_writes` | Uncertain writes open |
| `possible_duplicate_member` | The alert, any count |
| `member_type_unknown` | The alert, any count |
| `login_refused` | An `autocount_*` or `bridge_read_failed*` alert (most refusals stop a run before it records; they then show as `unfinished_runs` or `task_last_result`). A single login refusal followed by good runs reads CLEAN (1 unfinished run), as in the manual rule. |
| `writes_over_cap` | More writes in one Singapore clock hour than `max(max_writes_per_run x 4, max_creates_per_hour)`. The digest has no per-run write count, so this is the per-hour form of "more writes in one run than `max_writes_per_run`". #155 BF2b: inside a declared backfill window the live runs' hours are judged without the backfill's writes, and the backfill's own writes against the window's caps (most writes in one call, most in one clock hour) |
| `alert_unexpected` | Any alert code that is not expected. Expected (not a stop): `waiting_for_staff`, `created_after_wait`, `no_phone_sign_up_needs_staff`, `max_writes_per_run_reached` and every `memberno_*` |

**Creates on and the backfill window (#155 BF2b, design 2.12).** Two
optional settings; without them (or at `false` / `null`) every rule above is
exactly as before (a pinned golden output of the summary proves it):

- `shopify_creates_expected` (default `false`): set to `true` at the S6
  sitting, once S6 creates are on. Then `shopify_create_enabled: true` is
  not `config_unexpected` (false still reads fine: that is the rollback),
  and the live runs' creates are counted, not a stop. Still a stop
  (`shopify_write`): an uncertain create, a create Shopify rejected, any
  create while the live config says creates are off (with the auto-off
  reason `shopify_write_while_disabled`), and any backfill write outside a
  declared window. Writes over the live caps still stop.
- `backfill_members_window` (default `null`): the attended
  `backfill-members` sittings, `{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD",
  "max_per_call": N, "max_per_hour": N}` (Singapore dates, inclusive, at
  most 14 days; `max_per_call` 1-25, `max_per_hour` 1-60, a call's cap not
  above the hour's), the same caps as the backfill config copy. It is in
  effect for a morning's summary when its 24 hours (yesterday and today)
  touch those dates. Then the backfill calls' creates (the digest's
  `backfill_members` part: calls whose run id starts `bf2-`, their stored
  create outcomes, and the writes made while each call ran; #155 BF2c: a
  call's creates are never fewer than the Shopify create rows that landed
  (`DONE`) while it ran, so a killed call that stored no counts still
  shows them, and `unfinished` counts the calls that did not end
  normally) are counted apart; an uncertain or rejected backfill create stops (`shopify_write`),
  and more writes in one call or one clock hour than declared is
  `writes_over_cap`. Live creates during the window follow
  `shopify_creates_expected`.
- **Shown apart:** whenever either setting is in use and a backfill call
  ran, the email's alert line carries `backfill_members_creates=N` (the
  backfill's creates; the `Shopify writes=` figure stays the total: #155
  BF2d, G2 F1, the digest's `shopify_customer_created` count also holds
  each call's landed creates that its stored counts miss, `max(0, landed -
  stored)` a call, so a killed call, or one interrupted between its `DONE`
  row and its count, is in that figure too, never twice). The
  event's closed shape and the n8n workflow are unchanged; the record file
  also keeps the split as `creates` (counts, dates and caps only).

**Auto off: observe mode only.** The task reports `auto_off: would_switch`
with its reasons for the three clearest conditions (a Shopify write while
Shopify creates are off, uncertain writes, `possible_duplicate_member`) and
nothing else. No code path writes the sync config. Switching it on (the
guarded, hash-pinned restore of G0 6.4) is a later round after 7 observed
mornings and its own owner OK.

**Email failure never fails the task.** The task writes
`daily_summary_<YYYY-MM-DD>.json` in its own output folder (never inside the
sync state root) before the POST (`email_status: pending`) and after it
(`sent`, `logged_clean` (202: a CLEAN morning logged, no email),
`send_failed` with `http_status`, `secret_unavailable`, `disabled` or
`not_sent_check_only`), and exits 0. Since errors only, a missing morning
email is normal on a CLEAN day, and since 6 Dec 2026 nothing checks that
the summary ran (the daily health check no longer watches it). Exit 2 (no record, no email) only
when the summary's own set-up is wrong: its settings file is unreadable or
refused, its output folder is missing or cannot be written, or its output
folder sits inside the sync state root (the one in the settings, or the one
in the live sync config when that can be read). A broken, missing or
unreadable **live sync config** is not one of these: the summary carries on,
`check-config` refuses, and the email says STOP `check_config_failed`.

**Settings** (`config/member_sync_daily_summary.example.json`): the sync
config path, `sync_state_root` (the sync's state folder, the same value as
`state_root` in the live sync config), the output folder,
`expected_member_type`, `first_create_already_seen`, the timeouts, the SQL
server and ODBC driver, and the send block: the webhook URL
(`https://<n8n host>/webhook/<private path>`), the header name and the
**name** of the Credential Manager target that holds the webhook secret
(`XB-MemberSync-DailySummary-Webhook` by default), and the two optional
BF2b settings above. No secret value is in any
file. `check-settings` checks the file without any network, child process or
SQL, and without reading any other file: it refuses an output folder inside
`sync_state_root`, and timeouts that cannot fit the task's 5-minute limit
(three children at `child_timeout_seconds`, each switched-on member tool at
its own `timeout_seconds`, five SQL waits at `sql.timeout_seconds` when SQL
is on, and the POST must total 285 seconds or less; the example uses 40, 20
and 20 for the tools, 15 and 20, so 255 seconds with both tools on).
`sql.timeout_seconds` is both the
login timeout and the query timeout of every statement. `daily --no-send`
builds and records the summary without posting it.
The POST sends its own User-Agent (`xb-member-sync-daily-summary/1`),
because the public webhook is behind Cloudflare, which blocks the default
Python one with HTTP 403.

**Where to install it.** The summary runs the `xb_member_sync.py` that sits
next to it. Install the summary task from the same deployed clone as the
live sync task, or from one whose `directlocal/xb_member_sync.py` is
byte-identical to the live one (compare the file hashes first), so
`check-config` and `digest` read the config and ledger exactly as the live
sync does.

**Live steps, in order, each with its own owner OK** (nothing in the repo
does any of them):

1. n8n PC: import `Member Sync - Daily Summary` inactive through the local
   API `http://127.0.0.1:5678/api/v1`, set the private webhook path and the
   sub-workflow ID in the local import copy, bind a new Header Auth
   credential (OK: n8n import and credential). Requires `XB Ops Alert
   Email` imported and published first (slice 1 steps).
2. n8n PC: activate it (OK: activation).
3. AC2 VM, read-only V-check as the task account: `python -c "import
   pyodbc"`, then `SELECT SUSER_SNAME()` and the two SELECTs above. If
   refused, either an owner OK to grant `SELECT` on `Member` and `ChangeLog`,
   or accept `not available` lines.
4. AC2 VM: store the webhook secret in the task account's Credential
   Manager under the target name in the settings (OK: VM secret store).
5. AC2 VM: write the private settings file; run `check-settings`, then
   `daily --no-send` once as the task account and read the record (read
   only). The live settings must set `first_create_already_seen` to `true`
   (S5 creates have run since 5 Nov 2026, before this task existed;
   otherwise the first email says "FIRST CREATE: S5 Part B is due"), and
   `sync_state_root` to the `state_root` of the live sync config.
6. AC2 VM: dry-run the installer, then `-Register` (OK: VM task
   registration). Then one `Start-ScheduledTask` and check the record and
   the email.
7. Observe 3 good mornings; then the Controller and owner retire the
   server-PC desktop reminder. Auto off ON is a later round after 7
   mornings (separate OK).

Off switch: `Disable-ScheduledTask -TaskPath '\XB\' -TaskName
'XB-MemberSync-DailySummary'` (by hand; it touches only the summary task).

#### XT till status creates in the email (XT till status slice S4)

The XT till status tool creates AutoCount records for travellers (step
S2-L6 of its runbook). Each is an AutoCount insert, so the line "New AC2
members 24h" would count it as "by staff". With the optional settings key
`xt_till_status` (absent or `enabled` false: nothing changes), the summary
runs that tool's `digest --hours 24` (its sibling script
`xb_xt_till_status.py`, read only, pinned argv, its own timeout) and:

- takes its `creates` (creates that landed, and held creates the owner
  released as intended) out of "by staff" (never below zero), and shows them
  in the email's alert line as `xt_till_creates` (the n8n event is closed:
  no new key, as `backfill_members_creates`);
- when that digest cannot be read (refused, timed out, no answer, a bad
  count), shows `xt_till_creates_unknown` and leaves "by staff" unknown
  (`null`, shown as "n/a"), never a guess. Never a STOP or WARN.

```json
"xt_till_status": {"enabled": true, "config_path": "C:\\XB\\example\\xt_till_status_live.json",
                   "state_root": "C:\\XB\\example\\xt-state", "timeout_seconds": 20}
```

The same four keys and rules as a member tool (refusal
`settings_xt_till_status_invalid`); the record folder is never inside its
state root (`output_dir_inside_tool_state`), and its timeout counts towards
the task's limit. The summary's task account must be able to read the XT
tool's config and ledger (a live check when it is switched on).

#### Member tools in the email (#288 member email wiring)

The summary can also show the member core (`xb_member_benefits.py`, #268)
and the tags tool (`xb_member_tags.py`, #268 slice D), **each behind its own
switch, default off**. With both off, or the key absent, the event, the
record, the stdout line and the email are exactly as before (pinned golden
tests). Design: mailbox 288 G0 "member email wiring" (14 Nov 2026), with the
Controller's six answers (all as recommended).

**Settings.** Optional key `member_tools` (the settings schema stays v1):

```json
"member_tools": {
  "member_core": {"enabled": false, "config_path": "C:\\XB\\example\\member_benefits_live.json",
                  "state_root": "C:\\XB\\example\\member_benefits_state", "timeout_seconds": 20},
  "tags":        {"enabled": false, "config_path": "C:\\XB\\example\\member_tags_live.json",
                  "state_root": "C:\\XB\\example\\member_tags_state", "timeout_seconds": 20}
}
```

Both tools are required when the key is present, each with exactly these
four keys (`config_path` absolute; `state_root` an absolute folder with no
`..`; `timeout_seconds` 10 to 60). Refusals: `settings_member_tools_invalid`,
`settings_member_tools_member_core_invalid`, `settings_member_tools_tags_invalid`,
`output_dir_inside_tool_state` (the output folder inside either tool's state
root, as written and resolved, whether the tool is on or off), and the
existing `settings_timeouts_exceed_task_limit` (each enabled tool's timeout
counts). `check-settings` also prints `member_core_enabled` and
`tags_enabled`.

**How a tool is read.** Only when switched on, after the three sync children
and before the SQL part (member core first, then tags), the summary runs the
tool's sibling script with a pinned argument list: `<python>
xb_member_benefits.py|xb_member_tags.py digest --config <config_path> --hours
24`, with the tool's own timeout. `digest` is the only tool command it may
start; no script path or command is configurable. The answer is the last
JSON line, accepted only with exit 0 and `status: ok`. A `digest` opens the
tool's ledger read-only and takes no lock and no sign-in (the member core's
state-root check also makes sure its claims folder exists, which `init`
already did; SQLite may leave `-wal`/`-shm` side files). Both tools check
that their state root is private to the current user, so the summary task
must run as the **same Windows account** that owns each tool's state root.

- **Tags:** only the digest's fixed `email` block, exactly its 11 keys
  (counts, `alerts` as at most 20 sorted codes, `stale_month`). Any missing,
  extra or wrong-typed key: the tool is unreadable (`email_block_invalid`).
- **Member core:** only these keys of the existing digest, under its own
  `schema` value `xb.directlocal.member_benefits.digest.v1` (any other value,
  or a key missing or wrong-typed: `digest_schema_unknown`):
  `rule_settings_match`, `runs.completed`, `runs.unfinished`,
  `open.uncertain_writes`, `open.held_writes`, `open.waiting_member`,
  `shadow.would_upgrade`, `shadow.would_extend` (ready receipts, all time)
  and `alerts`. Never its alert refs, receipts, counts, gift card part or
  book. The email says `refs: digest on the VM`.
- An alert code that fails the summary's own check (a colon, 6 digits in a
  row, an `@`) is shown as `unreadable_alert_code` and still counts as an
  alert.

**Each tool's status** is its own CLEAN, WARN or STOP, from closed reason
lists (shown in this order). A tool **never** changes the sync's `result`,
`stop_reasons` or `auto_off`, and never stops the email.

| Tool | Status | Reason | When |
|---|---|---|---|
| both | STOP | `digest_failed` | Switched on but not readable: the tool refused (its code is shown, for example `tags_ledger_missing`, `benefits_ledger_missing` or a state-root custody code), `timed_out`, `no_answer`, `exit_code`, `email_block_invalid`, `digest_schema_unknown` or `unreadable_refusal` |
| tags | STOP | `no_runs` | No completed run in 24 hours (tags run every 2 hours) |
| tags | STOP | `unfinished_runs` | More than 1 unfinished run (1 may be the run in progress) |
| tags | STOP | `open_writes` | Open writes and no unfinished run |
| tags | STOP | `write_alert` | Alert `write_uncertain` or `write_unresolved` |
| tags | STOP | `alerts_at_cap` | 20 alert codes: the block cuts its sorted list, so a STOP code may be hidden |
| tags | WARN | `open_writes_run_in_progress` | Open writes with exactly 1 unfinished run (a running apply's INTENT row) |
| tags | WARN | `stale_month` | The month changed and the tags have not |
| tags | WARN | `alerts` | Any other alert (no tags alert is "no action needed" in the tags runbook, so none is ignored) |
| member core | STOP | `rule_settings_mismatch` | `rule_settings_match` false |
| member core | STOP | `no_runs` | No completed run in 24 hours (it runs every 15 minutes) |
| member core | STOP | `unfinished_runs` | More than 1 unfinished run |
| member core | STOP | `uncertain_writes` | Uncertain writes (INTENT or UNCERTAIN) and no unfinished run |
| member core | WARN | `uncertain_writes_run_in_progress` | Uncertain writes with exactly 1 unfinished run (the 06:37 run can still be running at 06:40) |
| member core | WARN | `held_writes` | Held writes not released (owner action: `release-held`) |
| member core | WARN | `alerts` | Any alert other than `orders_read_incomplete` and `member_reads_capped` (member core runbook section 8: no staff action on their own) |

**Event.** Both off: `xb.member_sync.daily_summary.v1`, unchanged. At least
one on: `xb.member_sync.daily_summary.v2`, the same 15 keys plus
`member_tools` (`member_core` and `tags`, `null` for a tool that is off).
Each section has `status`, `reasons`, `available`, `refusal` and the figures
above; an unreadable tool has `reasons: ["digest_failed"]`, its refusal code
and every figure `null`. The member core's alerts are bounded to 20 codes as
the sync's (`other_alert_codes`). The record keeps the event as sent;
`daily` prints `overall` (the subject word) for a v2 event.

**Email (v2).** Subject `[XB daily] MEMBER-SYNC <WORD> <date>`, where WORD is
the worst of the sync's result and each enabled tool's status (STOP, then
WARN, then CLEAN); severity `WARN` for STOP or WARN, `INFO` for CLEAN. Line 1
names each part, so a tool problem never reads as a sync problem:

```
MEMBER-SYNC daily summary 2026-11-19: WARN (sync CLEAN, member core CLEAN, tags WARN)
Sync: no stop condition found.          (a sync stop: "Sync STOP: <codes>. Next: forward this email to Claude.")
Auto off (observe mode, nothing was switched): no action
... the sync lines, unchanged ...
Owner AutoCount session: not checked (manual glance)

Member core: CLEAN runs=96 unfinished=0 rule_settings_match=yes
Member core open: uncertain_writes=0 held_writes=0 waiting_member=2 would_upgrade=3 would_extend=1 (would_* = ready receipts, all time)
Member core alerts 24h (runs): claim_needs_review=2, orders_read_incomplete=1 (refs: digest on the VM)
Tags: WARN (stale_month) runs=12 unfinished=0 tagged_now=812 bday_tagged_now=40 stale_month=yes open_writes=0
Tags latest run: would_tag=3 would_untag=0 would_bday_tag=2 would_bday_untag=0
Tags alerts 24h: none

Generated ... SGT. Record: daily_summary_<date>.json on the VM.
Runbook: ...
Next: forward this email to Claude.
```

An unreadable tool is one line: `Tags: STOP (digest_failed: tags_ledger_missing)`.
The shared `XB Ops Alert Email` sub-workflow refuses more than 30 lines, a
line over 300 characters or 4,000 characters in all, so the Code node fits
the email deterministically: each tool's alert list is one line and keeps
only the codes that fit on it; then, while the email does not fit, it cuts
members per type, sync alert refs, tags alerts, member core alerts and sync
alert codes, in that order, each ending with `+K more (see the VM record)`.
Nothing else is ever cut. The email is always within 30 lines, 300
characters a line and 4,000 in all; the reachable worst case is exactly
4,000. A normal day is never cut.

**VM steps, in order, each with its own owner OK** (prerequisites: this
slice merged; the member core installed and run for a day before it is
switched on; tags installed before tags are switched on):

1. **n8n first.** Re-import `Member Sync - Daily Summary` at the merge commit
   through the reviewed import route (only the `Validate Summary Event` Code
   node changed). It accepts v1 exactly as before, so the next morning's
   email must be identical: compare the subject and line count with the day
   before. Keep the previous export for rollback.
2. **VM script.** Check which checkout each task runs from (the sync, the
   summary, the member core, tags). The summary always runs the tools'
   `digest` from **its own** folder (the sibling files), not from the tools'
   task clones. If one clone serves all four, pulling this merge also moves
   the sync (`xb_member_sync.py`) and both tools: do it only at a commit
   their install already uses, or with the Controller's OK. If the clones
   differ, the summary clone's `xb_member_benefits.py` and `xb_member_tags.py`
   must match the installed tools' ledger schema (`SCHEMA_VERSION`) and
   digest schema, or that tool is STOP with a `*_ledger_not_recognised`
   refusal. Record the previous pin, then pull to the merge commit.
3. **VM settings.** Back up the summary settings file. Add `member_tools`
   with both `enabled: false`; set `child_timeout_seconds` to 40. Run
   `check-settings` (must answer `ok`, both switches false), then `daily
   --no-send`: the record must be v1 with no `member_tools`.
4. **Member core on** (after it has run for a day): `member_core.enabled:
   true`, `check-settings`, `daily --no-send`. The record must show
   `member_tools.member_core.available: true`. `available: false` with a
   custody or `benefits_ledger_*` refusal means the account or a path is
   wrong: switch it back off and report. Then let the 06:40 run send, and
   check the next email: the subject word, the member core lines, the sync
   lines unchanged.
5. **Tags on** (after the tags install), the same way.

**Rollback** (each step undoes alone):

- A tool: set its `enabled: false` (settings only; with both off the next
  email is v1 again).
- The VM script, in this order: switch both off; restore the settings
  backup (no `member_tools`: the previous script refuses that key, so a
  script-only rollback would leave the 06:40 task refusing and send no
  email); then check out the previous summary file; run `check-settings`
  and `daily --no-send`.
- n8n: re-import the previous export, **only after both switches are off**
  (the old validator answers 400 to a v2 event: the VM records
  `send_failed` and no email arrives).

### Known risks

- Python on the VM is a per-user install (V8), writable by the task account
  itself, so the task runs an interpreter that account can change (the same
  class of risk as EnergyGrid CB1). Not changed in this round; recorded for
  a later hardening step.
- The first production sign-in (S1) may take a licence during shop hours:
  run S1 outside them.
- `owner_shared` mode (Owner, 30 Oct 2026): if AutoCount signs a user's
  earlier session out when the same user signs in again, every run would
  sign the Owner out on the VM. The S1 Owner session check finds this
  before anything is scheduled; the remedy is `dedicated` mode.
- The reverse case: the Owner signing in during a run ends the sync's bridge
  child. That fails safe: a read fails (the run stops, nothing more written;
  a create made earlier in the same run stays complete and recorded), or
  a create in flight is UNCERTAIN and held, never re-sent.
- Shadow runs exit 3 every run while past-cutoff sign-ups wait for AC2
  creates; the digest groups them.
- On rollback of Shopify creates the switch and the scope go together, or
  every run refuses (safe, but the sync stops).
- `sqlcmd` on the VM needs `-S localhost\A2006` (VM fact), for any check a
  later prompt runs by hand.

### Immediate create (after S5)

Spec: the G0 r2 design (#155, "Shopify form to till in minutes", slices P1
and P2) with the owner decisions of 4 November 2026 (D1 all hours, D2 type
`Default`, live `GUEST` since S5, D3 staff keying stays, D4 unchanged, D5 caps 6 and 144). Nothing
here runs on merge: the VM clone stays at its go-live SHA until the P3 OK,
and with the new keys absent or false every run decides exactly as before
(pinned by `DefaultsOffEquivalenceTests` against a golden trace made on the
32e9b31 source).

**What changes with the switches on** (`immediate_create_enabled` and
`ac2_create_enabled`), while `match_rule_enabled` is off. With it on, no new
member is made at once: an unmatched sign-up waits for the next complete look
at everybody, from 05:00 ("Every morning: the look at everybody"), and is
created right after it instead of at 06:00.

- A sign-up that would be created at 06:00 the next day (the sync found no
  member staff keyed) is created at once, at any hour (`all_day`; a window
  `HH:MM-HH:MM` is possible, and outside it the 06:00 rule applies). The run
  counts `created_immediately` instead of the alert `created_after_wait`,
  which stays for the 06:00 path. Every other rule is the same: link first,
  MemberNo rules, member type `ac2_create_member_type` (live `GUEST`, never
  a qualified type), the write-once fence and `max_writes_per_run`, UNCERTAIN
  holds, and no create without a usable phone on the live book (the alert
  `no_phone_sign_up_needs_staff` now comes at once instead of the next
  morning).
- **Caps** (owner D5): before each immediate write the ledger's `writes`
  rows of both directions are counted over the last 60 minutes and the last
  24 hours. At `max_creates_per_hour` (6) or `max_creates_per_day` (144) the
  sign-up is held (pending code `create_rate_capped`). A later run creates
  it once there is room, or at the latest the 06:00 rule does, which the
  caps never gate. One alert `create_rate_capped` per hour at most (the time
  is kept in the ledger, so a restart resets neither the caps nor the
  alert).
- **Wall-clock holds**: the bounded waits that counted runs (the sign-up time
  hold, `REGISTRATION_WAIT_MAX_CHECKS`, and the AC2 `held_for_sign_up` hold
  that ends as `ac2_member_hold_stuck`) last 60 minutes from the first hold
  (today's 5 checks at the 15-minute schedule). The first hold time is kept
  in the ledger's `watermarks` table (`hold_since:*` rows), so woken runs do
  not shorten the wait. With the switch off they count runs, as before.
- **Monitoring**: each create records the seconds from sign-up to the HQ
  create (only while `immediate_create_enabled` is true). `digest` prints
  `create_latency_seconds` (count, p50, p95, max), `creates`
  (`created_immediately`, `created_after_wait`, writes per Singapore clock
  hour and its maximum), `caps` and the probe's days (`probe`: checks, wakes
  and would-wakes per Singapore day; null without a status file).

**The sign-up probe** (`python directlocal\xb_member_sync.py probe --config
<config>`, task `\XB\XB-MemberSync-Probe` every minute):

- A search for `member-mg` customers updated since the sync's own
  watermark, newest first. Each tick makes a session check plus up to 2
  search pages of 50, so at most 3 GraphQL queries over 2 query texts, plus
  bounded retries on throttling or errors, plus a token exchange on a cold
  cache. It reads only ID, tags and `updatedAt`
  (never a name, email or phone; an answer with any other field is
  refused). It opens the ledger
  read-only with no lock, as `digest` does. It never starts the bridge,
  signs in to AutoCount, or writes to the ledger or to Shopify (static and
  runtime tests).
- It wakes the main task (`schtasks /Run /TN \XB\XB-MemberSync`, the only
  process it may start; the main task's own `IgnoreNew`, `PT10M` and ledger
  lock still apply) only for a sign-up the ledger has never seen, once per
  piece of work, and only when all of these hold: `probe_wake_enabled` and
  the immediate path are on; inside the window; under the caps; at least
  60 s after the last run start or wake; no run unfinished (started under 10
  minutes ago) and none hard-stopped at that limit in the last 120 s; and
  under `probe_max_wakes_per_day`. With `probe_wake_enabled` false it
  records `would_wake` only (P3). Before the initial link has completed it
  never wakes.
- It writes `member_sync_probe_status.json` in the state root: counts,
  timestamps and reason codes only. An unreadable status file counts the
  day's wakes as spent (no wake until the next Singapore day). Exit 0; 3
  when the task start failed (`wake_failed`); 2 when refused.
- Installer: `install_member_sync_task.ps1 -Probe` (a dry run by default;
  `-Register` registers): `\XB\XB-MemberSync-Probe`, every 1 minute with no
  end, `IgnoreNew`, `PT2M`, `StartWhenAvailable` false, logon Password,
  `LeastPrivilege`. It refuses `-IntervalMinutes` and the main task's name,
  and never replaces, reads or changes `\XB\XB-MemberSync`.

**Three independent off switches** (each works alone; test-pinned):

| Switch | Effect | Takes effect |
|---|---|---|
| 1. Disable `\XB\XB-MemberSync-Probe` | Back to the 15-minute cadence; with switch 2 on, scheduled runs still create at once | Next minute |
| 2. `immediate_create_enabled` false | Back to the 06:00 rule; the holds count runs again | Next run |
| 3. `ac2_create_enabled` false | No AC2 creates at all (the S5 rollback); the immediate path is off with it, and the probe no longer wakes | Next run |

**Staff procedure (owner D3: manual keying stays available).**

- Staff may still key any member by hand, at the HQ backend or at the till,
  as today. The sync never changes or merges a member staff keyed.
- Keying at the **HQ backend** is covered in both orders. A member saved
  before the sync looks is linked by MemberNo and CreatedTime
  (`memberno_and_created_time_match`, no write). A member saved between the
  sync's lookup and its save makes the sync's save refuse before the claim
  (`member_no_taken`, proven not written), and the next run links it. If
  staff save after the sync created the member, AutoCount should refuse the
  duplicate MemberNo at HQ (G0 r2 assumption A5, checked on the test book
  in UAT); a member keyed under another MemberNo raises
  `possible_duplicate_member`.
- Keying a form sign-up **at the till** while the sync creates it at HQ is
  not covered, and code cannot cover it (G0 r2 A6). The sync cannot see a
  till-keyed member until the till uploads it (1-72 minutes), and what
  AutoCount POS sync does with the same MemberNo created at HQ and at a
  till is unknown (vendor question 5). **This blocks P4** until either the
  vendor answers that it is safe, or the Owner adopts a staff rule such as:
  "a customer who used the sign-up form is not keyed at the till; key at
  the HQ backend if needed, or wait for the member to reach the till (0-15
  minutes)". No "staff grace" delay was added: it does not remove the
  till-side race (G0 r2).
- Staff never key by hand a sign-up the sync is holding (UNCERTAIN,
  `customer_held_by_open_write`); the Owner resolves it first.

**Later VM steps** (not run by this PR; each needs the OK named in the
table above, after S5):

P3 "PROBE OBSERVE":

1. Between two main-task runs, move the VM clone to the merged SHA
   (`git fetch`, then fast-forward or check out that exact SHA) and check
   `git rev-parse HEAD`.
2. Optionally write the six new keys into the live config at their defaults
   (`immediate_create_enabled` false, `immediate_create_window_local`
   `"all_day"`, 6, 144, `probe_wake_enabled` false, 60). `check-config` must
   show them, with both switches false.
3. As the task account: `probe --config <live config>` once (exit 0; reason
   `no_new_sign_up` or `observe_mode`), then `digest --hours 1`: `probe` is
   shown, nothing else changed.
4. Installer dry run with `-Probe`; review the XML (`PT1M`, `IgnoreNew`,
   `PT2M`, `probe --config`); then `-Probe -Register`.
5. Three days: `digest --hours 24` daily (`probe.days`, would-wakes against
   new sign-ups), the probe task's last result and run time in Task
   Scheduler, and once in shop hours AutoCount's logged-in users list. Off
   switch: disable `\XB\XB-MemberSync-Probe`.

P4 "IMMEDIATE CREATES" (after P3 passes, A6 cleared, the A5 test-book UAT
passed, staff briefed). A5: on the test book, one immediate create, then
staff save the same MemberNo in the HQ screen, and AutoCount refuses the
duplicate.

1. Between two main-task runs, set `immediate_create_enabled` true and
   `probe_wake_enabled` true in the live config (window `all_day`, caps 6
   and 144; `ac2_create_enabled` is already true since S5); `check-config`.
   Then check that the probe's first wake records `wake`, not `wake_failed`
   (`member_sync_probe_status.json` `last_decision`, or `digest` `probe`).
   If no wake has happened yet, check it instead with one
   `schtasks /Run /TN \XB\XB-MemberSync` as the task account between two
   runs, under the P4 OK. On `wake_failed` (the task account cannot start
   the main task): switch 1 (disable `\XB\XB-MemberSync-Probe`), then
   report.
2. For the first counter sign-ups, staff note the form submit time and when
   the member first appears at the till; compare with the digest's latency.
3. Seven days: `digest --hours 24` daily against the P4 pass bar. Off
   switches as above.

## Commands

```powershell
python directlocal\xb_member_sync.py check-config --config <config>
python directlocal\xb_member_sync.py init --config <config>
python directlocal\xb_member_sync.py run --config <config> [--direction shopify_to_ac2|ac2_to_shopify]
python directlocal\xb_member_sync.py status --config <config>
python directlocal\xb_member_sync.py initial-link --config <config> [--apply]
python directlocal\xb_member_sync.py digest --config <config> [--hours 24]
python directlocal\xb_member_sync.py probe --config <config>
python directlocal\xb_member_sync.py backfill-registrations --config <config> [--apply] [--max N]
python directlocal\xb_member_sync.py coverage --config <config>
python directlocal\xb_member_sync.py backfill-members --config <config> [--apply] [--max N]
python directlocal\xb_member_sync.py member-number-count --config <config>
python directlocal\xb_member_sync.py missed-matches --config <config>
python directlocal\xb_member_sync.py links --config <config> [--last3 123]
python directlocal\xb_member_sync.py linked-pairs --config <config>
python directlocal\xb_member_sync.py looked-at --config <config> --customer-ref c-... --member-ref m-... [--apply]
python directlocal\xb_member_sync.py looked-at --config <config> (--customer-ref c-... | --every-customer) [--apply]
python directlocal\xb_member_sync.py dismiss-missed-match --config <config> --customer-ref c-... [--apply]
python directlocal\xb_member_sync.py link-pair --config <config> --customer-ref c-... --member-ref m-... [--apply]
python directlocal\xb_member_sync.py link-pair --config <config> --customer-ref c-... --member-ref m-... --owner-word INT-AUT268-... [--reason taken_apart_by_mistake|confirmed_same_person|other] [--apply]
python directlocal\xb_member_sync.py link-pair --config <config> --undo --customer-ref c-... --member-ref m-... [--apply]
python directlocal\xb_member_sync.py match-look --config <config> --last3 123
python directlocal\xb_member_sync.py match-everybody --config <config> [--max-links 20] [--apply]
python directlocal\xb_member_sync.py link-undo-readers-ready --config <config> [--apply]
```

`missed-matches`, `dismiss-missed-match` and `link-pair` (owner, 22 Dec
2026) are described in "Missed matches" and "Linking a skipped pair" above.
`missed-matches` and `links` are read-only like `digest` (no lock, no login) and exit 0,
or 2 when refused; the others exit 0, or 2 when refused. `link-pair --undo`
and `link-undo-readers-ready` need no login.

`linked-pairs` and `looked-at` are described in "The weekly check of the
members" above. `linked-pairs` is read-only (no lock, no login); `looked-at`
takes the sync's lock, and signs in to Shopify (reads only) for a customer of
the count. Both exit 0, or 2 when refused.

`member-number-count` is described in "AutoCount member import" above.
It is read-only (one AutoCount read, no lock, no Shopify) and exits 0, or 2
when refused.

`backfill-members` (#155 slice BF2a) is described in "Backfill of AutoCount
members to Shopify" above. It exits 0, or 3 when an operator must look
before the next call (`bf2_create_uncertain`, `bf2_create_rejected`,
`bf2_read_incomplete`), or 2 when refused. #155 BF2c: an applied call that
an error or an interrupt (Ctrl+C) ends stores its end and its counts so far
(`stopped` `bf2_call_interrupted`) and exits non-zero (2 for a refusal
code, otherwise Python's own non-zero exit); the digest counts it in
`backfill_members.unfinished`. A process kill stores nothing; the digest
then counts the call as unfinished and its creates from the landed write
rows.

`backfill-registrations` and `coverage` (#155 slice BF1) are described in
"Backfill of older sign-ups" above. `backfill-registrations` exits 0, or 3
when an operator must look before the next call (a create not verified, or a
Shopify read that did not finish), or 2 when refused. `coverage` exits 0, or
2 when refused (for example `shopify_retry_budget_exhausted`).

`digest` (go-live S7) is read-only: it opens the ledger read-only (no lock,
no migration, no login, no network) and prints, for the runs of the last
`--hours` (1-720): completed and unfinished runs, the longest and median run
time, counts per code, alerts per code with keyed refs (`c-`/`m-`) and
MemberNos masked to the last 3 characters, and the open work (pending
sign-ups, pending AC2 members, `would_create` rows, uncertain writes,
links). It exits 0, or 2 when the ledger cannot be read. It refuses a
ledger made for another book or store (`sync_ledger_binding_mismatch`), as
`status`, `run` and `initial-link` do.

`run` exits 0 when completed, 3 when completed with alerts (see the
summary's `alerts`), 2 when refused.

## Ledger

Schema v3 (go-live R2): a fresh ledger may hold either book (`meta` CHECK
`autocount_book IN ('AED_TESTINGAPI', 'AED_XBOUNDARIES')`). SQLite cannot
change a table CHECK in place, so an existing v2 ledger is bumped to v3
with no other change (it is always a test-book ledger and keeps its old
CHECK); v1 goes through v2 to v3. The production ledger is always created
fresh, in its own state root. The `runs` table's summary now holds the
run's counts, alert codes and keyed refs (older rows: counts only), which
`digest` reads.

Schema v2 (2026-10-22): `writes.intent_digest` and the `changelog_seen`
table were added. A v1 ledger is migrated on open in one transaction
(additive only; existing rows keep a NULL digest and are never linked on
resolution). Fix round 3 adds no schema change: the overlap of the last run
is a `watermarks` row (`ac2_changelog_overlap`), and a ledger without it is
baselined once (G2 H3 above).

## Relation to the DirectLocal Core

The Core's attended path (`xb_directlocal.py`, owner console, fences,
`GetNextMemberNo` allocator) is unchanged and still works. Phase 1 supersedes
its create path for this sync; do not run both against the same book with
writes enabled. The sync ledger is separate from the Core ledger.

## Phase 2 notes (deferred, not built)

- $300 spend detector and the REGISTERED -> QUALIFIED upgrade.
- Expiry downgrade.
- Refund exceptions.
- The fix list for existing data (including the 15 shared-phone pairs).
- The 2,744-member rehearsal / historic backfill (creating members; the
  round 7c initial link only links existing pairs).
- The online-order path.
- A lookup by the `custom.ac2_member_no` metafield for unresolved phoneless
  Shopify creates (Q4).
- Production (`AED_XBOUNDARIES`, member types `Default`, `GUEST` and `MEMBER`
  since 5 November 2026) and its
  POS behaviour; the test book has no POS sync, so till behaviour is never in
  UAT.

## Owner decisions

21 October 2026:

1. No phone or an invalid phone: AutoCount's `GetNextMemberNo` number,
   counted. Same phone, different name: `<phone digits><FIRST+LAST letters>`
   cut to 20; when taken by a member not linked to this customer, a digit
   2-9 (letters trimmed); skip and count only when 2-9 are all taken.
2. Birthday month: placeholder `custom.birthday_month` (`number_integer`)
   until Shopify's developer confirms it.
3. Tag on customers created from AC2: `ac2-member` (`member-mg` refused).
4. The AC2 `Name` goes whole into Shopify `firstName`.
5. One Shopify customer with the same phone but another name is a separate
   person: a separate customer without the phone, with email if any, name,
   tags and the AC2 MemberNo metafield; behind `shopify_create_enabled`.

Round 2 (21-22 October 2026): Q1 non-Latin shared-phone names use phone +
2-9; Q2 keep `custom.ac2_member_no` on every create; Q3 the go-live gate
above; Q4 phoneless uncertain creates stay unresolved until phase 2; the
name rule examples above; L1 option B (digits as typed); VM facts r5 applied.

Round 3 (21 October 2026, fix round 3):

- Q1: the full-name word rule above replaces the first-name rule; r3a: the
  shorter name needs at least 2 words (a name of 0 or 1 words never links,
  even identical).
- Q2: a no-`+` non-Singapore number keeps going to Shopify as `+` + digits.
- Q3: the MemberNo gives a phone only when it is a Singapore number.
- Q4: `changelog_xml_column` defaults to null; set at UAT.
- Shopify gate: one fake customer on the live store at UAT, with the Owner's
  OK at that moment, deleted straight after.
- AutoCount login: the Owner's own account, password in Credential Manager.

Round 4 (G2 delta review of `017ec98`), decisions accepted by the Owner:

- (a) The attended E7 test-book script keeps its own SELECT check
  (`Get-E7Scalar`) for now. A follow-up is **required** before it runs
  again: the same exact-text set and ASCII gate as `Get-XbDlScalar`.
- (b) Initials never count toward a name match (exact words only).
- (c) The H3 trigger "no overlap stored" is kept (not "`changelog_seen`
  empty", which could treat a real late row as history on a quiet
  ChangeLog).

Round 6 (22 October 2026): shop staff keep creating members by hand in AC2
from the Google Sheet the sign-up form fills, choosing Member or Guest; the
sync links first, waits until the next morning (06:00 Asia/Singapore,
configurable) and only then creates an unmatched sign-up with a configurable
member type and the alert `created_after_wait`; it never changes a member
staff made, never links on email, and alerts `possible_duplicate_member`
when staff make a member after the sync created one.

Round 7 (22 October 2026, 10:49Z and 11:20Z): staff key members in AC2 on
the spot and their name typing is unreliable, so Shopify -> AC2 links on the
exact phone MemberNo plus `CreatedTime` within 10 minutes (configurable) of
Shopify `createdAt`, with no name; the same MemberNo outside the window
alerts and is never created; no MemberNo match keeps the round 6 wait and
create. The Owner approved exactly one book-guard change: `CreatedTime` in
the member lookup. The ChangeLog query is unchanged and ChangeLog reads stay
off by default.

Round 7c (22 October 2026, 12:41Z): the window compares `CreatedTime` with
the sign-up time the sync already reads (`registration_at`), not
Customer.createdAt; existing (pre-cutover) Shopify customers are linked
first by exact MemberNo (including the 8-digit form) with no time rule, in a
one-off initial link (dry run by default, link-only, its own gate
`initial_link_enabled`; conflicts alert, never merge); the time link also
accepts the 8 digits without `65`; foreign `+` numbers get the same
10-minute rule.

Round 8 (22 October 2026, 13:52Z, G2 review of `b91d2b2`): fix H1 (AC2 ->
Shopify never creates a Shopify customer for a staff member whose MemberNo
is a sign-up's phone; the Shopify -> AC2 time rule decides, otherwise hold
and alert; linked-elsewhere cases alert), M1 (pending sign-ups never block
new ones; alert past the cutoff while creates are off), L4 and L5 (wording);
L1-L3 recorded as open items.

Round 9 (22 October 2026, 16:37Z, G2 review of `938f7cf`): fix M2 (AC2 ->
Shopify applies the both-forms conflict rule: never link, alert
`memberno_conflict` with the masked MemberNo, both directions agree), L6
(the "more pending than read" hold gets a test and the same 5-run bound,
then `ac2_member_hold_stuck`) and L7 (the AC2-side 10-minute boundary is
pinned by tests). Recorded with no code change:
- L1: keep the 2-word name rule for legacy records that hold the phone only
  in MobilePhone (or an embedded 8-digit MemberNo) in phase 1.
- The hold alert (`ac2_member_held_for_sign_up`, including the few-second
  `start_date` race) stays an alert until UAT shows how often it fires.

Round 10 (27 October 2026, after Owner UAT r4 PASS on 23-24 October and G2
round 9 PASS-WITH-NOTES on `43c8c70`): L8 (a member stuck during a sign-up
backlog is re-queued once the backlog clears, so a genuine walk-in is still
created in Shopify), L9 (tests pin that a non-form phone hit, MobilePhone or
an embedded 8-digit MemberNo, is not an AC2-side conflict), the UAT fact
that `CreatedTime` is form-open time, the run count rename
`ac2_insert_own_or_linked` -> `ac2_insert_linked_or_own_write` (same
behaviour) and `memberno_link_window_minutes` default 10 -> 60 (range 1-60
unchanged). Gates unchanged: Shopify and AC2 creates off by default, test
book only, `book_guard.ps1` unchanged.

Login mode (30 October 2026, Owner "Use my login", after the go-live merge
at `03acf97`): the live sync logs in with the Owner's own AutoCount user on
both books, not a separate sync user. Recorded explicitly as
`"ac2_login_mode": "owner_shared"` (the live config must state a mode; the
29 Oct separate-user design stays available as `"dedicated"`). Accepted by
the Owner: one more licence in use while a bridge child runs, and the
Owner's user shown as creator of sync-created members. S1 adds the Owner
session check; if the Owner's session is signed out, stop and switch to
`dedicated`. No change to the bridge, book guard, live-book admission,
ledger or installer.

Sign-up match window (22 December 2026, owner INT-AUT268-007): the sign-up match
window `memberno_link_window_minutes` default 60 -> 1440 (1 day) and range
1-60 -> 1-1440, in both directions. Everything else unchanged: exact phone
MemberNo only, both number forms a conflict, the next-morning create, the
caps and the write switches.

Missed matches and hand links (22 December 2026, owner INT-AUT268-008): a
sign-up and an AutoCount member with the same phone MemberNo that the sync
does not link become a missed-match case (own file beside the ledger), and
the owner gets one email that day and a Monday reminder until it is linked
or dismissed (`missed-matches`, `dismiss-missed-match`, the wrapper's
missed-match route, the workflow's second event). `link-pair` links one
owner-approved skipped pair, exactly as a normal match; no ledger hand edit.
`link-pair --undo` undoes such a link through an undo record every reader
honours (`link_undos.sqlite3`), only after `link-undo-readers-ready`.
Unchanged: the match rules, the caps, the write switches and the ledger
version.

## Open items

Closed in fix round 3: the name rule (Q1, r3a) and the SQL login (always
`sa`, see Write safety).

1. Required follow-up before the attended E7 test-book script
   (`scripts/ac2_directlocal_e7_testbook_create.ps1`, unchanged) runs again:
   give `Get-E7Scalar` the exact-text set and ASCII gate (round 4 decision
   (a) above).
2. The `custom.ac2_member_no` metafield as a customer metafield definition in
   Shopify admin, so staff can see it.
3. Shopify's customer search syntax for a phone (`phone:+<digits>`), checked
   at UAT (results are verified by B1 either way).
4. Closed by the go-live round (R6): every book-name compare in
   `scripts/ac2_directlocal_book_guard.ps1` is now ordinal, and lookalikes
   of both names are refused in both layers (closure matrix row B8). The
   original note is kept for the record: ordinal book-name checks, deferred
   to a later separate change (G2 round 5 NOTE-2). The book checks in `scripts/ac2_directlocal_book_guard.ps1`
   (`Assert-XbDlAuthorisedBook`, `Assert-XbDlBookIdentity`,
   `Get-XbDlSessionFailureStage`) still compare with the culture-aware
   `-ccontains` / `-cnotcontains` / `-cne`. On Windows PowerShell 5.1 a
   lookalike of the test-book name (for example `AED_TESTINGAPI` with a U+00AD
   soft hyphen inside) is therefore **accepted** by the authorised-book check
   and by the `DB_NAME()` identity check (checked offline, 2026-10-22). It
   cannot reach production: Python's `check_book` compares the configured
   book name exactly (`AUTHORISED_BOOKS`, ordinal string equality) before any
   bridge child starts and passes exactly that name as `-TargetBook`; any
   other name, the production name included, is refused there first; and the
   SQL texts the guard sends are ASCII-gated and ordinal
   (round 4). The fix (ordinal compares) stays a later, separately approved
   change.
5. Staff sign-up Sheet (round 6, from issue #225; read-only, no live check):
   sign-ups reach the staff Google Sheet through Shopify Flow (Shopify
   member form -> Shopify Flow -> tab `Members (from Shopify)`), with the
   headers `Phone`, `First name`, `Email`, `Start date`, `Expiry date`,
   `Birthday month`, `Email consent`. The Phone column's format (for example
   whether it shows `65` + 8 digits like the AC2 MemberNo) is not recorded
   anywhere in the repository or the issue: check the Flow's Sheets action
   and one row on the VM. The Sheet shows only `First name`: if staff type
   only that one word as the AC2 `Name`, the name rule (at least 2 words)
   can never link it and the sync creates a second member at the cutoff
   (`possible_duplicate_member` then needs both names to match, so it may not
   fire). Owner to confirm what staff type as `Name` before UAT. Round 7:
   no longer needed for a member keyed with MemberNo `65` + 8 digits (it
   links by time, without the name); still needed for records holding the
   phone in another way.
6. Closed in round 7c: the window uses the sign-up time (`registration_at`).
7. Closed in round 9 (Owner: keep for phase 1): G2 L1, when no MemberNo is
   exactly the phone but MobilePhone or an embedded 8-digit MemberNo holds
   it, the 2-word name rule still **links** without the time rule
   (`phone_and_name_match`) and still drives the shared-phone fallback
   creates. This affects legacy records only.
8. G2 L2 (round 8, no change): the `possible_duplicate_member` watch still
   needs a name match, so a later staff member with a mistyped name is not
   flagged. Not silent: every sync create already alerts
   `created_after_wait`.
9. G2 L3 (round 8, no change): the initial-link hold ends only when an
   applied pass completes. `initial_link_cursor_stuck` (more than
   `shopify_max_pages` x 50 customers sharing one `updatedAt`) is remedied
   only by raising `shopify_max_pages` (max 40). The UAT dry run shows it.
10. #155 slice BF1, the customers search filter: Shopify ignores `created_at`
    in a customer search (read on 26 December 2026: a search for customers
    made before the year 2000 returned one made in 2020). So `initial-link`
    asks only for `updated_at` and reads every customer; its own per-customer
    createdAt check keeps those made after the cutover out. The backfill and
    `coverage` use only `tag:'...'` and keep their own per-customer checks;
    the dry run compares `population.tagged` with the admin's tag count.
11. #155 slice BF1: the backfill's RegisterDate for an older sign-up is
    Customer.createdAt in Singapore (no `membership.start_date` before the
    cutover). For a customer whose account is older than the sign-up, that
    date is earlier than the sign-up.
12. #155 BF1 G2 LATER 2 (not changed): `coverage` reads the ledger in
    several statements, not one read transaction. While the 15-minute run
    writes, a customer can be read in an older class for that moment; the
    totals still add up. Run it again if a figure looks off.
13. #155 BF1 G2 LATER 5 (not changed): `member_core_state_root` left unset
    after the member core goes live is not refused; the output says
    `"member_core_ledger": "not_configured"`. The procedure treats that as a
    stop from 17 November.
14. #155 BF1 G2 LATER 7 (not changed, existing helper): a MemberNo of 3
    characters or fewer is shown whole by the last-3 mask.
15. #155 BF1 G2 LATER 8 (not changed): `backfill_registrations_completed_at`
    is written but read by nothing yet.
16. #155 BF1 G2 recheck 1 LATER 1 (not changed in fix round 2): procedure
    step 6 reads `runs.duration_seconds_max` only. A run that Task Scheduler
    stops at 600 s has no duration and shows only in `runs.unfinished`; the
    G2 suggests adding "or `runs.unfinished` above 1". Controller to decide.
17. #155 BF1 G2 recheck 1 LATER 2 (not changed): `coverage` searches
    `member-mg` and `member-legacy`, not `XB Member`; a customer tagged only
    `XB Member` is outside its population.
