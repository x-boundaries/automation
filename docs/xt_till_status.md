# XT till status: runbook (XT trip codes in store, slice S1 "Count and close")

`directlocal/xb_xt_till_status.py` counts how many times each X-Trekkers trip code was used **in the shops** and strikes those uses off the code in Shopify. Shopify counts only online orders, so without it a traveller could use the code 3 times online and as often again at the till.

**Status:** built, off. Merging changes nothing live. Every switch is off and nothing is installed. Each live step below needs the owner's OK at the time.

## For the owner

- Each hour in shop hours the tool looks at every XT code, counts the traveller's in-store uses from the till receipts, and sets the code's online use limit to 3 minus those uses. At 3 uses in total (online plus in store) it closes the code.
- It never changes AutoCount, never changes a Shopify customer, never raises a code above 3 uses and never reopens a closed code.
- You get an email only when something needs a look (system `XT-TILL`), at most once a day per problem. It ends "Ask Claude to check."
- To stop it: ask Claude to switch it off (the task is disabled, or a `STOP` file is put in its folder). Codes keep the limits they have; nothing else depends on it.

## At the till (till look T1, owner, 2 Dec 2026)

- The member screen shows the member type, and staff can search members by mobile number.
- AutoCount gives no discount or promotion by member type (automatic discounts are turned off); staff key every discount by hand when they see the type.
- So the tool counts the 15% line staff key on the receipt; nothing in it relies on an automatic discount by type.
- Staff steps (once slice S2 puts travellers on the `TREKKERS` type): find the customer by mobile number; if the type shows `TREKKERS`, key 15% on the items by hand; if it shows `MEMBER`, give the member rate as usual (one 15% per receipt, never both). Staff never change a member to or from `TREKKERS` by hand.
- Owner rule: when all 3 uses are used up (or the code ends), the record goes back to `GUEST`, unless it is already `MEMBER`; a `MEMBER` is never changed. That move is slice S2; S1 only closes the code.

## What counts as one in-store use

One completed till receipt (not cancelled, total above zero) dated from the day the code was made to its end date, that either:

- carries the traveller's AutoCount member number and a line with the member rate (15%, a setting), while the traveller was not a `MEMBER` (the main way), or
- has the code itself (`XT-INV...`) in the receipt remark: a backup only, off (`sql.remark_column` `null`). The till's remark is `Pos.Remarks`, and V-XT0 found no `XT-INV` text in it in 120 days; the owner asked whether the remark is needed, and it is not.

| Receipt | Counts? |
| --- | --- |
| A sale with the traveller's member number and a 15% line | 1 use, however many items or lines |
| Two such sales on one day | 2 uses |
| The code in the remark, with or without a member number | 1 use (once per receipt, even if both match) |
| Cancelled (`Cancelled` not `F`), a return or a zero receipt | 0, and a return does not give a use back |
| Member number but no 15% line | 0 (a full-price sale) |
| The traveller is a `MEMBER` | 0: the member rate, not the XT code (from the day the tool first saw them as `MEMBER`; one way) |
| Before the code was made or after its end date | 0 |
| A remark with a longer or broken code (`XT-INV0000125`, `XT-INV000012-0`) | 0 (never guessed) |

- **Recounted every run** from the receipts, never "add one": a receipt voided later drops out by itself.
- **Two codes for one person** (two trips): a member-number receipt counts for the code that ends first and still has uses left; a remark always counts for the code it names.
- **Finding the traveller in AutoCount:** the member sign-up sync's link or the member core's claim link (read-only); else the member number equal to the Shopify customer's phone (`65` + 8 digits, or the 8 digits). Both forms present is `memberno_conflict` (no match). No phone, or no record: remark counting only.

## What the tool does with a code

| Situation | Shopify |
| --- | --- |
| Open, online + in store below 3 | `usageLimit` = 3 - in-store uses (one more online use is allowed per use left). Written only when it differs. |
| Online + in store 3 or more | Closed with `discountCodeDeactivate` (status `EXPIRED`). Over 3 is alerted (`over_three_uses`); nothing is taken back. |
| A counted receipt was voided, code still open | The limit goes back up, never above 3. |
| A counted receipt was voided after the tool closed the code | Never reopened: alert `closed_then_voided`, the owner decides. |
| The limit is not what the tool last set (or not 3 before its first change) | Left alone: alert `limit_changed_outside` (someone changed it by hand). |
| Not the XT shape (not one customer, not 15%, combines with something, the code differs from its title) | Left alone: alert `xt_code_unexpected`. |
| Ended, closed or deleted in Shopify | Nothing. |

**No Shopify write at all in a run** when any till has not synced within `sync_stale_minutes` (counts could be low), the AutoCount server clock is more than 10 minutes from the VM clock, a read failed, the code search was cut off at its page cap, or the switch is off. Counting and the run record still happen. Only an under-count is accepted; a code is never closed early.

## Safety design

- **Observe is the default.** `observe` reads and records `would_lower`, `would_raise`, `would_close`. `apply` needs `shopify_write_enabled` true and is refused before any sign-in otherwise.
- **Pinned texts.** Shopify: two reads (session check, XT codes) and two mutations (`discountCodeBasicUpdate` with only `usageLimit`, `discountCodeDeactivate`); a mutation text is accepted only in `apply` with the switch on. SQL: fixed `SELECT` texts with `?` parameters, checked by the POS check's read-only guard and pinned by SHA-256 in the tests (`check-config` prints the hashes). The remark column is one of a fixed list, never free text.
- **Read-only SQL login.** The stock exporter's identity check runs on every connection first: the `sa` login is always refused; sysadmin or db_owner only with `allow_privileged_identity`; the expected login, user and database must match. No AutoCount sign-in, no SDK, no save child.
- **No customer write.** The app may hold `write_customers` (slice S2 tags customers), but S1 has no customer mutation; a test pins it.
- **Ledger.** Private SQLite in its own state root: an `INTENT` row before each mutation; `DONE`, `REJECTED`, `NOT_WRITTEN`, `UNCERTAIN`; an unclear answer stops the run and the next run settles it by reading the code, never by sending again. Database `CHECK`s: only the two code operations, a limit from 1 to 3, a code node ID and an `XT-INV` name.
- **Caps and brakes:** `max_code_writes_per_run` (20), the `STOP` file in the state root, the run lock (a second run is `busy`, not an error), the task's 15-minute limit.

## Settings (`config/xt_till_status.example.json`, `.live.example.json`)

| Setting | Example | Notes |
| --- | --- | --- |
| `shopify_write_enabled` | `false` | The only S1 write switch. |
| `ac2_write_enabled`, `create_enabled`, `tag_write_enabled` | `false` | Slice S2 switches; S1 refuses them on. |
| `xt_member_type` | `TREKKERS` | The AutoCount member type for travellers (owner input, 1 Dec 2026). Used from S2. It lives only in the config (a test checks no code text holds it). Never `MEMBER`, `GUEST` or `Default`. |
| `xt_member_type_max_length` | `10` | The length of the AutoCount `MemberType` code column: a longer type name is refused. V-XT0 did not report it: the owner confirms it in the AutoCount screen when creating the type (input I2), then this is set. |
| `shopify_customer_tag` | `trekkers-trip` | Proposed, waiting for the owner's OK: the Shopify customer tag of S2. Lower case and hyphenated like the member tags (`member-qualified`, `member-bday-month`), read as "has a live Trekkers trip code"; not starting with `member-`, so no member segment or tool reads it; not `X-Trekkers`, the discount tag on the codes. Never a member tag or a case or spacing variant of one. |
| `outlets` | `OUT01`, `OUT02` | The till `Location` codes whose sync time must be fresh (V-XT0 item 5). |
| `member_rates` | `[15]` | The rate texts that count (`15%`, `15.00%`). |
| `sync_stale_minutes` | `240` | Older till sync: no Shopify write that run. V-XT0 saw one outlet about two hours behind on a shop day, so 120 would stop many runs; 240 still stops a till that has not synced for half a shop day. Check the `stale_outlets` count in the first observe runs. |
| `code_lookback_days` | `460` | Codes made earlier are not read (15 months). |
| `sql` | read-only login | Server, database, login and Credential Manager target; `remark_column` `null` (a backup; `Remarks` is the till's column). |
| `alert` | off | The stock exporter's alert block: https webhook, header name, one secret source. |
| `shopify` | `XB_SHOPIFY_XT_TILL_*` | The app's client ID and secret from the task account's environment. One fresh access token per run, in memory only (`token_cache` must stay off). |

## Commands

```
python directlocal\xb_xt_till_status.py check-config --config <config>
python directlocal\xb_xt_till_status.py init --config <config>
python directlocal\xb_xt_till_status.py observe --config <config>
python directlocal\xb_xt_till_status.py apply --config <config>
python directlocal\xb_xt_till_status.py status --config <config>
python directlocal\xb_xt_till_status.py digest --config <config> --hours 24
python directlocal\xb_xt_till_status.py undo-shopify --config <config> --max 5
```

Exit codes: 0 ok, 3 alerts or a stop, 1 a failed run, 2 refused. `undo-shopify` puts the limit back to 3 on open codes whose limit is still what the tool set; codes it closed are listed (`closed_by_tool_left_closed`), never reopened.

## Live steps (each needs the owner's OK at the time)

| Step | What | Who |
| --- | --- | --- |
| L0 | Done: V-XT0 read-only facts (1 Dec 2026, below) and the till look T1 (2 Dec 2026, above). Still open: the `MemberType` code length, confirmed by the owner in the AutoCount screen when creating `TREKKERS` (slice S2) | owner |
| L1 | Shopify app "XB XT Till Status" with `read_customers`, `write_customers`, `read_discounts`, `write_discounts`, installed on the XB store; client ID and secret into the task account's environment variables (never in chat) | owner |
| L2 | Pinned clone on the VM, private config (switch off), `init`, one `observe` by hand, then the task with `scripts/install_xt_till_status_task.ps1 -Mode observe` (dry run first: `-DryRun`) | VM Claude |
| L3 | Import "XT Till Status - Error Email" inactive, re-import `XB Ops Alert Email` with `XT-TILL`, bind credentials, then the alert switch | owner + Controller |
| L4 | `shopify_write_enabled` true, first `apply` by hand with `max_code_writes_per_run` low, read back each code; then the task in `apply` mode | VM Claude, owner OK |

Agent UAT on the Shopify test store and a staff test receipt before L4. Owner UAT: none in S1 (nothing changes at the till).

## V-XT0 facts (read-only check on the VM, 1 Dec 2026)

| # | Fact | Result | What the tool does |
| --- | --- | --- | --- |
| V1 | `dbo.Pos` columns | `DocDate`, `Cancelled`, `MemberNo`, `Total`, `Remarks` found; the receipts were counted with `Total`, and `FinalTotal` was not reported | The receipt reads use `Pos.Total` for the sign of the total (corrected from `FinalTotal`). `DocKey` (receipt to lines) was not listed by name but the check joined lines to receipts; a wrong column fails the first observe run loudly (`sql_read_failed`), never silently |
| V1 | `dbo.PosDtl` columns | `Discount` (nvarchar 20); the 15% lines are stored as `15.00%` (no `15%` form seen) | Both forms count |
| V2, V3 | The remark | `Pos.Remarks` (nvarchar 100); no `XT-INV` (or `XT`) text in any remark-like column in 120 days | Remark counting stays off; `Remarks` is allowed for `sql.remark_column` if it is ever wanted |
| V4 | Member types | `Default`, `GUEST`, `MEMBER` only (few `GUEST` records; almost all are `MEMBER`); `MemberNo` unique. The `MemberType` code length was not reported | `xt_member_type_max_length` stays; the owner confirms the length in the AutoCount screen when creating `TREKKERS` |
| V5 | Till sync | Two outlets in `SyncRegistration`; one was a few minutes behind, the other about two hours | `outlets` lists both; `sync_stale_minutes` 240 |
| V6 | 15% receipts in 120 days | Almost all are `MEMBER` sales; very few `GUEST` ones; some with no member number (figures in the private report) | Few non-member 15% sales today: the count starts small |
| V7 | The login | The check ran as a Windows login that is sysadmin (allowed for read-only VM checks); no non-privileged read-only login was shown | The scheduled task needs either a dedicated read-only SQL login (owner step) or `allow_privileged_identity` true with the owner's OK |
| | Promotions | `Promotion` 2 rows, `PromotionMemberType` 0, `PosTerminalMemberType` 0 | Matches the till look T1: no discount by member type |

## Shopify facts (S0, checked on shopify.dev, Admin GraphQL 2026-10, 1 Dec 2026)

| Fact | Status | What the tool does |
| --- | --- | --- |
| `discountCodeDeactivate` needs `write_discounts`; it sets `endsAt` to now (both dates for a future code); example answer status `EXPIRED`. | documented | Used to close; read back status `EXPIRED`. |
| `asyncUsageCount` is updated asynchronously and may be lower than the real count for a while. | documented | Taken as online uses; the close may come one run late (over-use shown, accepted). |
| `usageLimit` is the most times the code can be used across all customers; `discountCodeBasicUpdate` can set it on an existing code. | documented | Only `usageLimit` is sent. |
| Setting `usageLimit` below the current usage count | not stated | Never sent: below 3 total the limit is always above online uses; at 3 the code is closed instead. |
| `DiscountCodeNode` has metafields (owner type `DISCOUNT`); whether `metafieldsSet` on it works with `write_discounts` alone | not stated | **Not used in S1.** Fallback for the sheet (S5): `Uses in store` = 3 - `usageLimit` (the tool keeps that true while a code is open); `Till status` shows only open or closed. Prove `metafieldsSet` on the test store before S5 wants it. |
| `codeDiscountNodes` (used to list codes, gives `DiscountCodeNode` IDs) is marked deprecated in favour of `discountNodes` | documented | Works in 2026-10; move to `discountNodes` when the API version is next raised. |
| The search `title:XT-INV*` (prefix) | not stated | The tag search `tag:'X-Trekkers'` is the main one; the name search catches adopted codes without the tag. Check both on the test store (UAT). |

## Recovery

| Problem | What to do |
| --- | --- |
| `write_uncertain` | Nothing: the next run reads the code and settles it. If the code is gone, `write_unresolved` stays; check it in Shopify. |
| A limit set wrongly | First disable the task `\XB\XB-XtTillStatus` (or the next hourly `apply` lowers the limits again; `undo-shopify` itself does not read the `STOP` file). Then `undo-shopify --max N` (switch on), fix the cause, and only then enable the task again. |
| A code closed wrongly | Reopen by hand in Shopify admin (the tool never reopens); then the tool alerts `limit_changed_outside` if its limit is not what it set, and leaves it. |
| Stop everything | `STOP` file in the state root, or disable the task `\XB\XB-XtTillStatus`. |

## Not in S1 (later slices)

- S2: the traveller member type on and off in AutoCount, creates for new travellers, the Shopify customer tag; `resolve`, `undo` of AutoCount writes, the shared type-move lock.
- S3: member core and tags tool learn the traveller type. S4: the sign-up sync's link and the daily summary line (`digest` is ready for it). S5: sheet columns.
- The daily health check on the server PC cannot see VM tasks; until S4 wires `digest` into the member daily summary, a missed run shows only in `digest` and the task's last result.
