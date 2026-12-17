# XT till status: runbook (XT trip codes in store: slice S1 "Count and close", slice S2 "Traveller type and tag")

`directlocal/xb_xt_till_status.py` counts how many times each X-Trekkers trip code was used **in the shops** and strikes those uses off the code in Shopify. Shopify counts only online orders, so without it a traveller could use the code 3 times online and as often again at the till.

Slice S2 also puts the traveller on the `TREKKERS` member type in AutoCount while the trip code is live (so staff see it at the till), makes an AutoCount record for a traveller who has none, and tags the Shopify customer `trekkers-trip`; at trip end the record goes back to `GUEST`.

**Status:** live in observe since 8 Dec 2026, every write switch off.
- The scheduled task `\XB\XB-XtTillStatus` on the AutoCount server runs `observe` hourly from 10:20 to 22:20 from a pinned clone. `shopify_write_enabled`, `ac2_write_enabled`, `create_enabled` and `tag_write_enabled` are all false, so it counts and keeps its run record but changes nothing in Shopify or AutoCount.
- Installed with it: the tool's Shopify app "XB XT Till Status", the error emails (system `XT-TILL`, through "XT Till Status - Error Email" and "XB Ops Alert Email"), and the member type `TREKKERS` in AutoCount (S2-L2). Steps L1 to L3 and S2-L1 to S2-L3 below are done.
- `outlet_hours` is set on the server since 10 Dec 2026 (step H-L1, the same window every day). The weekday form (a closed Sunday) and a quiet outlet's `outlet_stale_minutes` reach the server only with step H-L2; until then a quiet till that stays off on an open day raises `pos_sync_stale` that afternoon (see "Till sync and shop hours").
- The code phone (no-phone slice S2, `code_phone_enabled`, default false) is merged code only: it reaches the server with step XP-L1 (see "Travellers with no phone on Shopify").
- Adding a missed in-store use by receipt (`add-use`, `remove-use`) is merged code only: it reaches the server with step AU-L1 (see "Adding a missed in-store use").
- Merging changes nothing live: the task runs its pinned clone, and a new commit reaches the server only through a VM step with the owner's OK.

The member tools' slice S3 is in: the member core and the tags tool read the traveller type from this tool's config (their `xt_status_config` setting), and with the S2 AutoCount switch on, this tool moves nobody until the member core says it knows the type (alert `member_core_not_ready`, see "Member core readiness"). The member sign-up sync's slice S4 is in too: with its `xt_state_root` setting the sync links a traveller's later sign-up to a record this tool created (instead of the `memberno_exists_outside_window` alert), and the member daily summary shows this tool's creates apart from staff's. That setting must be live before `create_enabled` (step S2-L6). Each live step below needs the owner's OK at the time.

## For the owner

- Each hour in shop hours the tool looks at every XT code, counts the traveller's in-store uses from the till receipts, and sets the code's online use limit to 3 minus those uses. At 3 uses in total (online plus in store) it closes the code.
- It never raises a code above 3 uses and never reopens a closed code. Slice S1 never changes AutoCount or a Shopify customer.
- Slice S2 (each part off until its own OK): while a traveller's code is live, their AutoCount record shows `TREKKERS`; when the code is used up or ends, the record goes back to `GUEST`. A `MEMBER` is never changed. A traveller with no AutoCount record gets one (the sign-up sync's rules). The Shopify customer gets the tag `trekkers-trip` while the code is live.
- You get an email only when something needs a look (system `XT-TILL`), at most once a day per problem. Its subject names the problem (for example "XT till status: A shop till has not synced to AutoCount in time"), a short table lists each problem and what the tool did, and it ends "Next: Forward this email to Claude."
- A traveller's use that the till could not link to them (no member number on the receipt) is not counted by itself. With your OK for that case, Claude adds it by receipt number (`add-use`); the tool checks the receipt first and refuses with a plain reason if it does not qualify, including any receipt with a member number on it. A wrongly added use is taken back with `remove-use`.
- To stop it: ask Claude to switch it off (the task is disabled, or a `STOP` file is put in its folder). Codes keep the limits they have; nothing else depends on it.

## At the till (till look T1, owner, 2 Dec 2026)

- The member screen shows the member type, and staff can search members by mobile number.
- AutoCount gives no discount or promotion by member type (automatic discounts are turned off); staff key every discount by hand when they see the type.
- So the tool counts the 15% line staff key on the receipt; nothing in it relies on an automatic discount by type.
- Staff steps (once slice S2 puts travellers on the `TREKKERS` type): find the customer by mobile number; if the type shows `TREKKERS`, key 15% on the items by hand; if it shows `MEMBER`, give the member rate as usual (one 15% per receipt, never both). Staff never change a member to or from `TREKKERS` by hand.
- Owner rule: when all 3 uses are used up (or the code ends), the record goes back to `GUEST`, unless it is already `MEMBER`; a `MEMBER` is never changed. That move is slice S2; S1 only closes the code.
- If staff change a traveller's type by hand anyway, the tool stops tracking that trip and leaves the record as staff set it (alert `xt_changed_at_till`); it never moves that member on again for the same trip.

## What counts as one in-store use

One completed till receipt (not cancelled, total above zero) **rung at the till** from the day the code was made to its end date, that either:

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
- **The receipt's day is the day it was rung at the till** (`Pos.CreatedTime`, Singapore time), not its `DocDate`. `DocDate` is the day the till's POS counter was opened, and it stays on that day while the counter is left open: the VM read of 15 Dec 2026 found receipts dated up to 7 days before they were rung (22% of one outlet's receipts and 48% of the other's, 1 Nov to 15 Dec). With `DocDate`, a use rung on a code's first days could be missed for good, and a traveller's member-rate sale after they became `MEMBER` could count as an XT use and close a code early. The day it was made, the day it ends and the day the traveller became `MEMBER` are all compared with the ring day.
- **A receipt with no ring time** (none seen) is still read, by its `DocDate`, and shown in the run's `receipt_time_missing` count; it never counts as a use (the safe side: a limit left too high, never a code closed early). It is never silently dated by `DocDate`.
- **Shop task (optional, owner):** close the till counter (checkout) at the end of each trading day and open the next one on the morning you trade. The tool no longer depends on it, but other reports dated by `DocDate` do.
- **Two codes for one person** (two trips): a member-number receipt counts for the code that ends first and still has uses left; a remark always counts for the code it names, and so does a use added by hand (`add-use`, below). Those fixed uses are counted first, then the member-number receipts pick a code, so a member-number receipt never takes a use a fixed one needs: the second code is lowered instead of the first going over 3 (`over_three_uses`).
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

**No Shopify write at all in a run** when any till has not synced within `sync_stale_minutes` (or its outlet's `outlet_stale_minutes`) of its shop's open time (counts could be low; alert `pos_sync_stale`), the AutoCount server clock is more than 10 minutes from the VM clock, a read failed, the code search was cut off at its page cap, or the switch is off. Counting and the run record still happen. Only an under-count is accepted; a code is never closed early.

### Till sync and shop hours

A till syncs its receipts to AutoCount only while its till PC is on, and some till PCs go off before others. The tool used to measure the lag on the wall clock, so every run after a till PC went off, or before the first sync of the morning, raised `pos_sync_stale` and emailed a WARN that cleared by itself (last syncs 20:54 and 16:59 on 8 Dec 2026, then 10:18 and 10:12 on the morning of 9 Dec).

- **The rule (owner choice A, 9 Dec 2026):** with `outlet_hours` set for an outlet, a till is stale when the open minutes since its last finished sync are over `sync_stale_minutes`. Closed hours do not count. Example with 10:00-17:00 and 240: last sync 16:59 is 1 minute behind all night; from 10:00 the next day it gains a minute a minute, and if nothing syncs it is stale at 14:00.
- **A real lag still alerts:** a till that stops syncing while its shop is open goes stale after 240 open minutes, and stays stale overnight and the next morning until it syncs.
- **Unknown is stale:** an outlet with no sync row, or a sync time that is not a time, holds writes and alerts, as before.
- **Not used:** "a till is stale when it has receipts newer than its last sync". AutoCount only holds the receipts a sync has already brought in (8 Dec: newest receipts 20:51 and 11:20, both before that day's last sync), so the unsent receipts that make a till stale are never visible there, and the check could never fire.
- **Two forms per outlet:** `["10:00", "17:00"]` is the same window every day (the H-L1 form, unchanged). `{"mon": ["10:00", "17:00"], ..., "sat": ["10:00", "17:00"]}` gives each weekday its own window (keys `mon` to `sun`); **a weekday left out is closed** and adds no lag. Example: last sync Saturday 16:51, run Monday 11:00 is 9 + 0 + 60 = 69 open minutes, not stale; the every-day form would count Sunday's 420 too.
- **Limits:** a dated closed day (a public holiday) still counts its hours, so a busy outlet shut on a public holiday alerts once that afternoon (writes held, the safe side); a quiet outlet with an allowance (below) rides it out. An outlet's hours set later than its real closing time bring back the evening email; set them earlier and a real evening lag waits until the next open hours. Use the real hours.
- The run-level hold is unchanged: any stale till means no Shopify write that run.
- **Live values (step H-L1, 10 Dec 2026):** `***B01` `10:00` to `22:00` and `***B05` `10:00` to `17:00`, every day (owner, 9 Dec 2026). Any other outlet is open 24/7 and gets no entry.
  - **Why `***B05` ends at 17:00:** its till PC is switched off at about 17:00. It stopped syncing then on every observed day (last syncs 17:12 on 1 Dec and 16:59 on 8 Dec), although the shop's hours are 10:00 to 22:00. The tool cannot tell a till PC switched off (nothing left to sync) from a broken sync while sales go on, so this is settled in the config, not the code.
  - **Accepted by the owner:** any `***B05` till sales after 17:00 reach AutoCount the next morning, and are counted then. With `10:00` to `22:00`, the 21:20 run would warn every such day; with `10:00` to `17:00` it stays quiet.

### A quiet outlet (owner, 15 Dec 2026)

`***B05` is open Monday to Saturday and shut on Sunday, and on a day with no sales its till PC is often not switched on at all. With the global 240, every such open day raised `pos_sync_stale` that afternoon and held every Shopify write that hour, for both outlets.

- **The rule (decisions D1 and D2):** `outlet_stale_minutes` gives one outlet its own allowance, counted in that outlet's **open** minutes. Within it: no alert, no `stale_outlets` count, writes go on. Over it: `pos_sync_stale` and the run-level hold exactly as before. Every other outlet keeps `sync_stale_minutes`.
- **Planned live values (step H-L2):** `***B05` Monday to Saturday `10:00` to `17:00`, Sunday closed, allowance `1260` (3 whole open days of 7 hours). `***B01` unchanged: every day `10:00` to `22:00`, the global 240.
- **Worked example** (`***B05`, 1260): last sync Monday 16:51. Thursday 16:00 is 9 + 420 + 420 + 360 = 1209 open minutes: fine. Thursday 17:20 is 1269: stale, WARN, writes held until it syncs. A till last synced Saturday 16:51 and off until Wednesday: Saturday 9, Sunday 0, Monday 420, Tuesday 420 = 849 by Tuesday's close: fine.
- **Why this is safe:** a till that is off rings nothing, so nothing is missing; when it comes back, its offline receipts sync and the next run's full recount counts them. Missing receipts can only make in-store counts low, which leaves a limit too high (the accepted side), never a code closed early. The risk taken: a `***B05` till that is on but not syncing while it rings sales goes unnoticed for up to 3 open days; those uses are counted late when it syncs, and if that takes a code over 3, `over_three_uses` alerts.
- **Checks:** an allowance only for an outlet in `outlets` that has `outlet_hours` (an allowance on clock time would hide a real fault overnight), a whole number from 30 to 5040. No sync row, or a sync time that is not a time, is stale whatever the allowance.
- **Older code** refuses both the weekday form (`xt_config_outlet_hours_invalid`) and the new key (`xt_config_keys_invalid`), so the task's clone moves to this code **before** the config gets them (step H-L2).

## Slice S2: the traveller type and the customer tag

Each hourly run, after the code limits, in this order (all under the shared type-move lock that the member tools (benefits, removals, type move) use, so only one tool changes member types at a time):

| Situation | AutoCount | Ledger |
| --- | --- | --- |
| An open trip period, record now `MEMBER` | Nothing (never stripped) | Period closed `became_member` |
| An open trip period, record still `TREKKERS`, no live code left | `TREKKERS` -> `GUEST` (owner rule: a trip ends at `GUEST`) | Period closed `moved_off` |
| An open trip period, record another type | Nothing | Period closed `staff_changed`, alert `xt_changed_at_till` |
| An open trip period, record gone from the till | Nothing | Period stays open, alert `xt_changed_at_till` (check the record in AutoCount) |
| A live code, record `GUEST` or `Default`, no open period | -> `TREKKERS` if the type and `LastModified` are still what the tool read (else skipped) | Period opened (keeps the type it had, for `undo`) |
| A live code, record already `TREKKERS`, member number is the traveller's phone | Nothing (adopted: staff made it) | Period opened, origin `adopted` |
| A live code, record `TREKKERS` with another member number | Nothing | Alert `xt_type_not_ours` |
| A record `TREKKERS` with no live code and no period | Nothing | Alert `xt_type_without_code` |
| A live code, the traveller has no AutoCount record (matched by phone) | A new record by the member sign-up sync's create rules (name, `MobilePhone` = the phone member number, email, `RegisterDate` today, no expiry, active), type `TREKKERS`, only if neither phone form exists; needs `create_enabled` | Period opened, origin `created` |
| After a staff change or an `undo` | Never moved on again for that trip | |

- **Only `MemberType` is assigned** by an on or off move. Every other column must read back unchanged (a salted digest), else the move is `HELD`: AutoCount changes stop until the owner checks the record and `release-held` proves the finding with one read.
- **Each AutoCount write** is one PowerShell child (`scripts/ac2_xt_till_status_bridge.ps1`, profile `xt_status_p1`, admitted on the live book by the book guard only for `xt-member` and `xt-save`), with a fence id, payload digest, a deadline watchdog and a claim file made just before the save. `MEMBER` is refused as a source or target in Python, in the child and by the ledger's `CHECK`s. A child with no clear answer is `UNCERTAIN`: the run stops and `resolve` (or the next run) settles it by reading the record after the deadline, never by saving again.
- **The tag:** `tagsAdd` / `tagsRemove` with exactly the configured tag, on a customer with an open trip period and a live code; removed only where the tool has a trip record for that customer (else `tag_not_ours`). Needs `tag_write_enabled` and the app's `write_customers` scope (`tag_scope_missing` otherwise). An unclear tag write is settled by the next run's read.
- **Brakes:** per-run caps (5 on, 5 off, 3 creates, 20 tags), 60 moves a day, and a surge stop (more than 30 planned moves in one run: observe only, alert `xt_move_surge`); the `STOP` file; the AutoCount server clock check; a type setting that differs from the open periods' type stops all moves (`xt_type_changed_open_records`).
- **A capped run is counted, not emailed (owner decision INT-AUT355-004, 17 Dec 2026):** when more moves wait than a per-run cap or the day cap allows, the rest wait for later runs, which is expected. The run's output always shows the number left waiting (count `moves_capped`) and the run exits 3, but the alert `moves_capped` (and so the email) is raised only when that number is higher than in the run before, two runs in a row (for example 0, 4, 7: the email comes with the 7; 4, 2, 5 or 4, 4, 6 send none). The runs before are the latest finished `apply` runs that did not fail and reached the moves, read from the tool's own `runs` table (no new file). Such a run records its count, 0 included, so a run that capped nothing counts 0. A run that held its moves (a stale till, the clock check, member core not ready, an open or held move, a surge or a changed type setting) records no count and is skipped, so it neither resets nor advances the streak (4, held, 2, 3 sends none; 2, held, 4 is emailed). An `observe` run, a failed run or another command does not count either. Moves are only counted against the caps in `apply` with `ac2_write_enabled` on, so nothing changes while the task runs in `observe`. Every other alert, the caps and the creates are unchanged; a growing backlog is still emailed at most once a Singapore day, like every alert.
- **Member core readiness (slice S3):** with `ac2_write_enabled` on, every run reads the member core's ledger row `traveller_member_type` (read only, through the tags tool's reader). AutoCount moves (on, off and creates) run only when that row names this tool's `xt_member_type`, was written in the last 24 hours (`MEMBER_CORE_FRESH`; the member core runs every 15 minutes), and is no older than the start of the member core's latest `observe` or `apply` run. The last rule catches a member core rolled back to code from before slice S3: that code leaves the row behind but still records its runs, so this tool holds its moves from that code's first run. Otherwise the run alerts `member_core_not_ready` and changes no AutoCount record; Shopify limits and tags carry on. Why: a member core that does not know the type settles a traveller's S$300 online order as "not in scope" for good, so the traveller would never become `MEMBER`. `undo` is never held. `observe` reads the row only while `ac2_write_enabled` is on (it then alerts the same way). `status` always shows `member_core_ready` (true or false, read only), so the member core step can be checked before the switch goes on.
- **Not done:** no AutoCount write in `observe`; no change to `MEMBER` records; no delete; no write of any column but `MemberType` (creates excepted, by the sync's rules); no name or email kept in the ledger.

## Travellers with no phone on Shopify: the phone on the code (no-phone slice S2)

Most travellers' Shopify accounts have no phone (new accounts are made without one, owner rule 1 Dec 2026), so the tool cannot find their till record. The XT intake sheet holds the phone CK uses for WhatsApp; the codes workflow (no-phone slice S1, [XT trip codes runbook](xt_trip_discount_codes.md)) stores it on the discount code as the admin-only metafield `xb_xt.traveller_phone`. With `code_phone_enabled` true this tool uses it, read with the same normaliser as the Shopify phone and then only when the result is a Singapore member number (`65` + 8 digits, the S1 contract): `+65` and 8 digits, 8 digits alone and `65` and 8 digits (spaces allowed) all give it, and the till record is looked up in both shapes (`65` + 8 digits and 8 digits), as for the Shopify phone. Like the Shopify phone, the code phone belongs to the customer, not to one code. The rule throughout: a missed count beats a wrong one.

| Situation | Match |
| --- | --- |
| The customer has a sign-up sync or member core link | The link, as before (the code phone is not used for this customer, but still blocks others: see `phone_shared`) |
| The customer has a Shopify phone | The Shopify phone, as before. If the code phone differs, the Shopify phone wins and the run counts `phone_sources_differ` |
| No link, no Shopify phone, one code phone on the customer's codes | Every code of that customer matches by the code phone's member number, in both forms (`match_source:code_phone`); from there exactly as a phone match: uses are counted by that member number, S2 moves the record to `TREKKERS`, adopts a staff-made `TREKKERS` record with that number, and creates a record with `MobilePhone` = that number when none exists (`create_enabled`) |
| No link, no Shopify phone, two or more different code phones on the customer's codes | No match for any of that customer's codes: `till_status:code_phone_conflict` with a ref naming each code (Controller ruling, 15 Dec 2026). No use is counted for them, and no record is moved on or created for them. If the conflict appears mid-trip (a second, different phone reaches a traveller already moved to `TREKKERS`), the open trip period ends at the next AutoCount run: the record goes back to `GUEST` (`type_off`), and its number is still read while that period is open. Safe side: uses stop counting rather than count on a doubtful number. What to do: ask CK to correct the sheet so all the traveller's rows carry their one real phone; once the codes workflow has rewritten the codes, the next run matches again and, while the code is live, moves the record back to `TREKKERS` |
| The code phone is also another customer's (on any of their codes, whether that customer matched by link, Shopify phone or code phone; or as their Shopify phone or link) | No code-phone match: `till_status:phone_shared` with a ref naming each code that would have used it. No use is counted for them and no record is moved on or created for them; the number is not read for them. A customer matched by its own link or Shopify phone keeps that match. Two codes of one customer may share their phone. If it appears mid-trip, an open trip period that came from the code phone ends at the next AutoCount run, as above. What to do: check which traveller the number really belongs to (often a group lead's phone given for a participant) and have CK correct or clear the other row in the sheet |
| The metafield holds something else (text, too few digits, a `65` number that is not a Singapore mobile or landline, a non-Singapore number) | Treated as absent and counted `code_phone_invalid`; never guessed. A blank value is simply absent |

`phone_shared` and `code_phone_conflict` are counts and refs only, not email alerts yet (the alert workflow refuses new codes): look at the `observe` output.

- **Switch off (the default):** the tool sends exactly the codes query it sent before this slice (a test pins its SHA-256), ignores any metafield and counts nothing new.
- **Switch on:** the run also counts `match_source:link`, `match_source:customer_phone` and `match_source:code_phone`, so a hand `observe` with a copy of the config shows what the switch adds before it goes on.
- **Reads only:** the metafield is read with the codes (`DiscountCodeNode` needs `read_discounts`, which the app has). The tool never writes a metafield.
- **Accepted risk (G0, owner pick A, 15 Dec 2026):** a wrong phone in the sheet that is a real stranger's member number would count that stranger's 15% receipts (while not `MEMBER`) on the traveller's code and show them `TREKKERS` for the trip. CK uses the number for WhatsApp, so a typo is likely caught; one number on two customers matches nobody.
- **Older code** refuses the new key (`xt_config_keys_invalid`), so the task's clone moves to this code **before** the config gets `code_phone_enabled` (step XP-L1).

## Adding a missed in-store use

The tool counts a receipt only when it carries the traveller's member number or the code in its remark. A traveller who paid at the till under no member number used the code, but nothing links that receipt to them, so the code keeps one use too many. `add-use` adds such a receipt to the code by its receipt number, after the owner's OK for that case. It only takes a receipt with no member number on it: a receipt with one is counted by that number or not at all, and a mistyped receipt number most likely names a member's 15% sale (most member-rate receipts carry a member number). A sale rung under a companion's member number therefore cannot be added.

```
python directlocal\xb_xt_till_status.py add-use --config <config> --code XT-INV000123 --receipt <DocNo> --by <job-tag>
python directlocal\xb_xt_till_status.py add-use --config <config> --code XT-INV000123 --receipt <DocNo> --by <job-tag> --apply
```

- **Arguments:** `--code` is the XT code name (any case), `--receipt` the receipt number staff see (`Pos.DocNo`, letters, digits and `/ _ . -`, up to 30), `--by` a job tag (lower case, digits and hyphens, for example the Controller job id; never a name or a phone). Anything else is `xt_arguments_invalid`.
- **Dry run first:** without `--apply` it makes every read and check and prints the result (`add-use-dry-run`): the code, the receipt masked to its last 3 characters, the checks passed, how many receipts the number named (`receipts_named`), online uses, the code's limit and the in-store uses now and after. "After" is counted as the next run will count it: when the traveller has two codes, a member-number receipt on this code can move to their other code, so "after" can equal "now".
- **Reads only:** the links, the Shopify codes (as a run reads them, no mutation text allowed), and AutoCount over the read-only login: the run's usual reads plus the receipt by number (a new pinned `SELECT`). It writes one row in its own ledger (code, receipt key and number, job tag, run, time; no name, phone or member number) and a run row. It never changes Shopify or AutoCount: the next hourly `apply` run changes the code's limit (or closes it).
- **Not in `observe`'s way:** it needs no write switch and takes the run lock, so it never runs at the same time as the hourly run (`busy`, exit 3: run it again).

| Check (in order) | Refused with |
| --- | --- |
| The same code and receipt are not already added | `already_added` |
| The links and the Shopify codes can be read, in full | `links_unreadable`, `shopify_read_failed` |
| The code exists once, is the XT shape, `ACTIVE` and made inside `code_lookback_days` | `code_not_found`, `code_ambiguous`, `code_not_xt_shape`, `code_not_active`, `code_out_of_scope` |
| AutoCount can be read (identity, clock, the run's reads) | the read's code, for example `sql_read_failed` |
| The receipt number names one receipt; if it names several, exactly one of them could be in the code's days (rung in them, or with no ring time) | `receipt_not_found`, `receipt_ambiguous` |
| The receipt is not already an added use of any code (even one no longer read) | `receipt_already_counted` |
| No remark, member number or other added use already counts the receipt | `receipt_already_counted` |
| There is no member number on the receipt (anyone's, the code's traveller's included) | `receipt_has_member_no` |
| It has a ring time, is completed (`Cancelled` `F`), total above zero, has a member-rate line, and was rung in the code's days | `receipt_time_missing`, `receipt_cancelled`, `receipt_not_above_zero`, `receipt_no_member_rate_line`, `receipt_outside_code_days` |
| When the code's traveller has a till record: it is not a type the tool does not know, and the traveller was not `MEMBER` on that day | `traveller_type_other`, `traveller_member` |
| The code has a use left: online + in store after the add, counted as the next run will count it, is at most 3 | `code_uses_full` |

A refusal prints `{"status": "refused", "code": "<reason>"}` and exits 2; nothing is written.

**What every run does with an added use** (the state model):

| Situation at the run | Count |
| --- | --- |
| The receipt still passes the checks above and nothing else counts it | 1 in-store use for its code, like a matched receipt (`added_uses` count) |
| The receipt was voided, or now fails a check (for example the traveller became `MEMBER` before its day) | Not counted: `added_use_not_counted:<reason>` count and a ref with the code, reason and masked receipt. A still-open code's limit goes back up (never above 3); a code the tool closed stays closed (`closed_then_voided`) |
| A remark or the member number now counts the same receipt | Counted once only, by that match (`added_use_not_counted:receipt_already_counted`) |
| Another member number was put on the receipt after the add | Not counted (`added_use_not_counted:receipt_has_member_no`), as above |
| The code is no longer read (deleted, or older than the lookback) | Not counted (`added_use_not_counted:code_not_read`); the receipt stays taken, so it cannot be added to another code until removed |
| Removed with `remove-use` | Not counted from the next run on |

- **Recounted every run**, never "add one": the use is counted from the receipt each hour, exactly as a matched receipt. It is fixed to its code, so it counts before any member-number receipt picks one of the traveller's codes (see "Two codes for one person").
- **The limit rules are unchanged:** never above 3, never a reopened code, and an added use can only lower a limit or close a code through the normal `apply` run (with its switches, caps, `STOP` file and stale-till hold).
- **No new alert code:** a use left out shows only as counts and refs in the run output (the alert workflow refuses new codes); look at `observe` after adding one.
- **Taking one back:** `remove-use --code <code> --receipt <DocNo> --by <job-tag>` (dry run unless `--apply`; no reads). A removed use stays in the ledger as removed (who, run, time) and is never deleted; the same receipt can then be added again. `not_found` if no active added use matches.
- **`status`** shows `added_uses` (`active`, `removed`).
- **The ledger stays at version 2:** `added_uses` is a new table, made in place on first open by this code. The member sign-up sync reads this tool's ledger (its `xt_state_root` setting) and accepts only version 2, so it keeps reading it unchanged (a test pins this). Older code of this tool opens the same ledger and ignores the table, so a rollback to a clone from before these commands simply stops counting added uses (the safe side: limits go back up, a closed code stays closed).
- **No setting:** there is no switch and no new config key; the commands are the switch, and each live use needs the owner's OK.
- **Repeated receipt numbers:** whether `Pos.DocNo` is unique across outlets and over time is not known yet (step AU-V1 reads it). A number that names several receipts is taken only when exactly one of them could be in the code's days; the others cannot be a use of this code anyway. Two or more that could be (for example two outlets' tills on the same days) are refused with `receipt_ambiguous`, never guessed: report it to the Controller, since the tool has no way to name the outlet. AU-L1's receipt `***649` named one receipt.

## Safety design

- **Observe is the default.** `observe` reads and records `would_lower`, `would_raise`, `would_close` (and, S2, `would_type_on`, `would_type_off`, `would_adopt`, `would_create`, `would_tag_add`, `would_tag_remove`). `apply` needs a write switch true and is refused before any sign-in otherwise; each switch covers only its own writes.
- **Pinned texts.** Shopify: two reads (session check, XT codes; with `code_phone_enabled` the codes read also asks for the code phone metafield, a second pinned text) and two mutations (`discountCodeBasicUpdate` with only `usageLimit`, `discountCodeDeactivate`); a mutation text is accepted only in `apply` with the switch on. SQL: fixed `SELECT` texts with `?` parameters, checked by the POS check's read-only guard and pinned by SHA-256 in the tests (`check-config` prints the hashes). The added-use commands bring two more: the added receipts by `DocKey` (only when the ledger has an active added use) and one receipt by `DocNo` (only in `add-use`); with no added use a run sends exactly the reads it sent before. The remark column is one of a fixed list, never free text.
- **Read-only SQL login.** The stock exporter's identity check runs on every connection first: the `sa` login is always refused; sysadmin or db_owner only with `allow_privileged_identity`; the expected login, user and database must match. S1 has no AutoCount sign-in; S2's child signs in with the member tools' AutoCount login (`ac2_credential_target`, `ac2_login_mode`), never `sa`.
- **Customer writes.** Only S2's two tag mutations with the one configured tag; no customer create, update or delete; a test pins it.
- **Ledger.** Private SQLite in its own state root: an `INTENT` row before each mutation; `DONE`, `REJECTED`, `NOT_WRITTEN`, `UNCERTAIN`; an unclear answer stops the run and the next run settles it by reading the code, never by sending again. Database `CHECK`s: only the two code operations, a limit from 1 to 3, a code node ID and an `XT-INV` name. Added uses: one active row per receipt (a unique index), a whole-number receipt key, never deleted, the code and receipt never changed, and a removed row never made active again (triggers).
- **Caps and brakes:** `max_code_writes_per_run` (20), the `STOP` file in the state root, the run lock (a second run is `busy`, not an error), the task's 15-minute limit.

## Settings (`config/xt_till_status.example.json`, `.live.example.json`)

| Setting | Example | Notes |
| --- | --- | --- |
| `shopify_write_enabled` | `false` | The only S1 write switch. |
| `ac2_write_enabled` | `false` | S2: the AutoCount traveller type on and off. Each move waits until the member core knows the type (slice S3, "Member core readiness"). |
| `create_enabled` | `false` | S2: new AutoCount records for travellers; needs `ac2_write_enabled`. Set only after the sign-up sync's `xt_state_root` is live (step S2-L6); without it a traveller's later sign-up only alerts `memberno_exists_outside_window` and an operator links by hand. |
| `tag_write_enabled` | `false` | S2: the Shopify customer tag. It follows the tool's trip periods, which only AutoCount moves open, so it acts only once `ac2_write_enabled` is on. |
| `code_phone_enabled` | `false` | No-phone S2: also match a traveller with no link and no Shopify phone by the phone stored on the code (metafield `xb_xt.traveller_phone`). Off: today's query and matching exactly. `check-config` shows it. Set only at step XP-L1 (older code refuses the key). See "Travellers with no phone on Shopify". |
| `type_move_state_root` | live: `C:\XB\xb268-type-move-live` | The member tools' shared lock folder; required on the live book with `ac2_write_enabled`. With `ac2_write_enabled`, `check-config` reads its type move ledger (read only, no file left behind) and refuses when it is not usable for this config's book (codes under Recovery). |
| `ac2_credential_target`, `ac2_login_mode`, `ac2_refused_user_ids` | live: `XB-AC2-MemberSync`, `owner_shared`, `[]` | The AutoCount login, as the removals tool. |
| `write_deadline_seconds` | `120` | Each AutoCount save child is killed at its deadline. |
| `max_on_per_run`, `max_off_per_run`, `max_creates_per_run`, `max_moves_per_day`, `surge_stop_count`, `max_tag_writes_per_run` | `5`, `5`, `3`, `60`, `30`, `20` | S2 caps; a move starts up to two AutoCount children, so these keep a run inside the task's 15 minutes. |
| `xt_member_type` | `TREKKERS` | The AutoCount member type for travellers (owner input, 1 Dec 2026). Used from S2. It lives only in the config (a test checks no code text holds it). Never `MEMBER`, `GUEST` or `Default`. |
| `xt_member_type_max_length` | `10` | The length of the AutoCount `MemberType` code column: a longer type name is refused. V-XT0 did not report it: the owner confirms it in the AutoCount screen when creating the type (input I2), then this is set. |
| `shopify_customer_tag` | `trekkers-trip` | The Shopify customer tag of S2 (owner, 1 Dec 2026). Lower case and hyphenated like the member tags (`member-qualified`, `member-bday-month`), read as "has a live Trekkers trip code"; not starting with `member-`, so no member segment or tool reads it; not `X-Trekkers`, the discount tag on the codes. Never a member tag or a case or spacing variant of one. |
| `outlets` | `OUT01`, `OUT02` | The till `Location` codes whose sync time must be fresh (V-XT0 item 5). |
| `member_rates` | `[15]` | The rate texts that count (`15%`, `15.00%`). |
| `sync_stale_minutes` | `240` | Older till sync: no Shopify write that run. V-XT0 saw one outlet about two hours behind on a shop day, so 120 would stop many runs; 240 still stops a till that has not synced for half a shop day. Check the `stale_outlets` count in the first observe runs. |
| `outlet_hours` | `{}` | Shop hours per outlet in Singapore time, for example `{"OUT01": ["10:00", "21:00"], "OUT02": {"mon": ["10:00", "17:00"], "sat": ["10:00", "17:00"]}}`: only open minutes count towards `sync_stale_minutes`. A list is the same window every day; a weekday map (`mon` to `sun`, at least one) gives each day its own window and a weekday left out is closed. An outlet left out counts every hour (the old rule). Each name must be in `outlets`; open before close on the same day, `HH:MM`. See "Till sync and shop hours" above. |
| `outlet_stale_minutes` | `{}` | A quiet outlet's own stale allowance in open minutes, for example `{"OUT02": 1260}` (3 open days of 7 hours); within it no alert and no hold. Only for an outlet with `outlet_hours`; 30 to 5040. Every other outlet uses `sync_stale_minutes`. `check-config` shows how many outlets have one. See "A quiet outlet" above. |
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
python directlocal\xb_xt_till_status.py resolve --config <config>
python directlocal\xb_xt_till_status.py release-held --config <config> --move-ref m-<ref> --member-last3 <abc> --finding as_intended [--apply]
python directlocal\xb_xt_till_status.py undo --config <config> --max 5 [--apply]
python directlocal\xb_xt_till_status.py add-use --config <config> --code XT-INV... --receipt <DocNo> --by <job-tag> [--apply]
python directlocal\xb_xt_till_status.py remove-use --config <config> --code XT-INV... --receipt <DocNo> --by <job-tag> [--apply]
```

Exit codes: 0 ok, 3 alerts, a stop (or a hold) or a capped run (`moves_capped` count, even when its alert is held back), 1 a failed run, 2 refused. `add-use` and `remove-use`: 0 done (or dry run), 2 refused with its reason, 3 `busy` (the hourly run holds the lock; nothing was written, run it again). See "Adding a missed in-store use". `resolve` settles unclear AutoCount writes by reading each record after its deadline. `release-held` (dry run unless `--apply`) clears one `HELD` move after the owner looked at the record: `as_intended` if it shows the target type, `not_as_intended` otherwise; one read must agree. `undo` (dry run unless `--apply`, needs `ac2_write_enabled`) moves the latest open trips' records back to the type they had, latest first; an undone member is never moved on again; created records stay (at `GUEST`), and records staff set to the traveller type themselves (adopted) are left as they are. `undo-shopify` puts the limit back to 3 on open codes whose limit is still what the tool set; codes it closed are listed (`closed_by_tool_left_closed`), never reopened.

## Live steps (each needs the owner's OK at the time)

| Step | What | Who |
| --- | --- | --- |
| L0 | Done: V-XT0 read-only facts (1 Dec 2026, below) and the till look T1 (2 Dec 2026, above). The `MemberType` code length was confirmed at S2-L2 | owner |
| L1 | Done 8 Dec 2026. Shopify app "XB XT Till Status" with `read_customers`, `write_customers`, `read_discounts`, `write_discounts`, installed on the XB store; client ID and secret into the task account's environment variables (never in chat) | owner |
| L2 | Done 8 Dec 2026 (S2 code, hourly observe, alert on). Pinned clone on the VM, private config (switch off), `init`, one `observe` by hand, then the task with `scripts/install_xt_till_status_task.ps1 -Mode observe` (dry run first: `-DryRun`) | VM Claude |
| L3 | Done 8 Dec 2026 (with S2-L1). Import "XT Till Status - Error Email" inactive, re-import `XB Ops Alert Email` with `XT-TILL`, bind credentials, then the alert switch | owner + Controller |
| L4 | `shopify_write_enabled` true, first `apply` by hand with `max_code_writes_per_run` low, read back each code; then the task in `apply` mode. Only after H-L2 PASS (its clone also carries the receipt-day fix: the ring time instead of `DocDate`): the task's clone is the H-L2 pin or later, and `check-config` shows `outlet_hours` and `outlet_stale_minutes`. The till-sync gate G-SYNC before it looks back only to H-L2's hand run (below) | VM Claude, owner OK |
| S2-L1 | Done 8 Dec 2026. Before any S2 code runs on the VM: re-import "XT Till Status - Error Email" with the S2 alert codes (the old one refuses them) | owner + Controller |
| S2-L2 | Done 8 Dec 2026. Create the member type `TREKKERS` in AutoCount (owner, screen) and confirm the `MemberType` length; set `xt_member_type_max_length` | owner |
| S2-L3 | Done 9 Dec 2026. S2 observe (needs L2 done): disable the task, copy the ledger folder and the private config, then the pinned clone at the S2 commit, run `observe`, read the `would_type_*`, `would_create`, `would_tag_*` counts | VM Claude |
| S2-L4 | Slice S3 is merged. In this order: (1) re-import "XT Till Status - Error Email" with the S3 alert code `member_core_not_ready` (owner + Controller; the old one refuses it); (2) member core step XT-S3 (member core runbook, section 7): its clone at the S3 commit and `xt_status_config` = this tool's private config path; one `observe`; (3) the tags tool's clone at the S3 commit with the same `xt_status_config` (optional; clearer untag reason and the `traveller_members` count); (4) this tool's pinned clone at the S3 commit, a copy of the private config, then `ac2_write_enabled` true with the live lock root, credential and login mode; `status` shows `member_core_ready` true, then one `apply` by hand with caps of 1 shows no `member_core_not_ready`; read back each record | VM Claude, owner OK |
| S2-L5 | `tag_write_enabled` true (app has `write_customers`), one `apply` by hand, read back the tags | VM Claude, owner OK |
| S2-L6 | Slice S4 is merged. In this order: (1) the sign-up sync's clone at the S4 commit and its private config `xt_state_root` = this tool's state root (the sync's task account must be able to read it); one sync run shows no `xt_ledger_unreadable`; (2) optional: the member daily summary's settings `xt_till_status` (this tool's private config and state root), then its `check-settings`; (3) this tool's pinned clone at the S4 commit, `create_enabled` true; one create by hand, read back | VM Claude, owner OK |
| H-L1 | Done 10 Dec 2026. Shop hours, the same window every day: `***B01` `10:00`-`22:00`, `***B05` `10:00`-`17:00`; `check-config` showed `outlet_hours` 2 | VM Claude, owner OK |
| H-L2 | Weekday hours, the quiet-outlet allowance and the receipt day from the ring time (after this change merges; OK words `OK H-L2 XT shop hours`). (1) Disable the task; wait until no run is going. (2) A new pinned clone at the merge commit; `Get-XbPinnedCloneProblem` prints nothing. (3) Back up the private config (size and sha256), then the task XML; re-register the task on the new clone in `observe` (`-DryRun` first; owner password H5). (4) Config: `***B05`'s `outlet_hours` entry becomes the weekday form, Monday to Saturday `10:00`-`17:00` (no `sun`), and `outlet_stale_minutes` is `***B05`: `1260`; no other key changes. `check-config` ok, `outlet_hours` 2, `outlet_stale_minutes` 1. (5) One `observe` by hand: exit 0; with `***B05` silent for less than its allowance and `***B01` fresh, no `pos_sync_stale` and `writes_allowed` true. If `***B05` is already over its allowance (or `***B01` is stale) at that moment, `pos_sync_stale` and `writes_allowed` false are the correct result, not a STOP: enable the task and let G-SYNC wait. In that run's own output (`status` and `digest` do not show it), no `receipt_time_missing` count; report `in_store_uses` next to the last run before H-L2 (a difference comes only from receipts rung on another day than their POS day: more near a code's first days, fewer for a traveller already `MEMBER`). `check-config`'s `queries_sha256.receipts` is the new receipt read's hash. Enable the task. (6) If the member daily summary's `xt_till_status` setting is on, its clone must be at or after the merge commit too, or it shows "XT creates unknown" until moved (read and report only). Undo: put back the config backup and the observe task XML (owner password H5) | VM Claude, owner OK |
| XP-L1 | The code phone (no-phone slice 4; after this change and the "add this use" slice merge, and the codes workflow writes the metafield live). (1) G-SYNC as the live steps' current round. (2) A new pinned clone at the merge commit; repoint the task (H-L2 pattern, owner password H5). (3) One `observe` by hand with the config unchanged: exit as before, `check-config` shows `code_phone_enabled` false, and no `match_source:*`, `code_phone_invalid`, `phone_sources_differ`, `phone_shared` or `code_phone_conflict` count. (4) A copy of the private config with `code_phone_enabled` true: `check-config` shows it true; one `observe` with the copy: report `match_source:*`, `till_status:*` (including `phone_shared` and `code_phone_conflict`), `code_phone_invalid`, `phone_sources_differ`, `would_*` and `would_create`. (5) The member daily summary: if its `xt_till_status` setting is on, it runs this tool's `digest` from its own clone with the same private config, and every command loads the whole config, so an older summary clone refuses the new key and shows "XT creates unknown". Move its clone to the merge commit or later before step 6 (read and report only; the member core and the tags tool read only the schema and type keys and are unaffected). (6) Owner OK words (proposed) `OK XT code phone on`: set the key in the private config, one run by hand, then hourly. Undo: set it back to `false`, then the next runs: a limit lowered because of a code-phone match goes back up (never above 3), as for a void; a code the tool closed at 3 uses stays closed (it never reopens; the owner reopens by hand in Shopify admin if wanted); a record moved to `TREKKERS` because of a code-phone match goes back to `GUEST` at the next AutoCount run (its period no longer has a live matched code); a record created because of a code-phone match stays (as `GUEST` after its trip, like any created record); a tag added for it is removed with its period | VM Claude, owner OK |
| AU-L1 | Add a missed in-store use (after this change merges). (1) A new pinned clone at the merge commit or later; repoint the task (H-L2 pattern, owner password H5); the config is unchanged. (2) One `observe` by hand: exit as before, no `added_uses` or `added_use_not_counted:*` count; `check-config`'s `queries_sha256` lists `added_receipts` and `named_receipt`; `status` shows `added_uses` `active` 0. (3) For each case the owner OKs (first: receipt `***649`), only a receipt with no member number on it (else `receipt_has_member_no`): `add-use` dry run, report its result; then the same with `--apply`; `status` shows `active` 1. (4) The next `observe` (or `apply`, once L4 is done) counts `added_uses` 1 and that code's in-store uses one higher; with `apply`, the limit goes down by one and there is no `limit_changed_outside`. Undo: `remove-use ... --apply`; the next run raises the limit back (a code the tool closed stays closed) | VM Claude, owner OK |
| AU-V1 | Repeated receipt numbers (read-only, no OK needed, any time). On the VM, with the read-only SQL login (never `sa`), run this one query and report the two counts only (no receipt number or other value; an empty `SUM` shows NULL, which is 0): `SELECT COUNT(*) AS RepeatedNumbers, SUM(CASE WHEN DATEDIFF(day, x.FirstRung, x.LastRung) <= 460 THEN 1 ELSE 0 END) AS RepeatedWithin460Days FROM (SELECT p.DocNo, MIN(p.CreatedTime) AS FirstRung, MAX(p.CreatedTime) AS LastRung FROM dbo.Pos p GROUP BY p.DocNo HAVING COUNT(*) > 1) x`. Both 0: receipt numbers are unique in practice and `receipt_ambiguous` should not happen. `RepeatedNumbers` above 0 with `RepeatedWithin460Days` 0 (460 days is the default `code_lookback_days`): only receipts too far apart for one code share a number share a number; `add-use` takes the one in the code's days. `RepeatedWithin460Days` above 0: two receipts can share a number inside one code's days; `add-use` refuses those with `receipt_ambiguous`, and the Controller decides whether the tool needs a way to name the outlet | VM Claude |
| QC-L1 | Quiet capped runs (INT-AUT355-004; after this change merges; planned, not run). Two parts, each with the owner's OK, in this order (or both before S2-L4, while nothing is capped): (1) a new pinned clone at the merge commit or later; repoint the task (H-L2 pattern, owner password H5); the config is unchanged. One `observe` by hand: exit as before; (2) then re-import "XT Till Status - Error Email" from the updated export, so a `moves_capped` email says the waiting moves grew two runs in a row and to check the XT trips and the caps (only the words of that row change; no new code). Why this order: with AutoCount moves on, the new words beside the old tool would go out on every single capped run, where they are false (owner + Controller). The quiet rule matters only once AutoCount moves run (`apply` with `ac2_write_enabled`, S2-L4): from then, a single capped run shows `moves_capped` in its counts and exits 3 with no `moves_capped` alert. Undo: re-import the previous export of "XT Till Status - Error Email" first, then repoint the task to the previous clone (a single capped run then emails again, with the old words) | VM Claude, owner + Controller, owner OK |
| TL-L1 | The type move ledger alert (after this change merges). In this order: (1) re-import "XT Till Status - Error Email" with the alert code `type_move_ledger_refused` (Controller, standing OK for a merged re-import; the old one refuses it with 400, so the tool would retry and the email wait); (2) only then a new pinned clone at the merge commit or later and repoint the task (H-L2 pattern, owner password H5); the config is unchanged. (3) One `check-config` and one `observe` by hand: exit as before | Controller, then VM Claude |

**The till-sync gate G-SYNC after H-L2** (decision D4): it still needs no `pos_sync_stale` and `runs.failed` 0 over its look-back and a clean latest run, and adds "latest run `writes_allowed` true". Its look-back starts at H-L2 step 5 (at least 3 hourly runs, up to 24 hours): runs judged by the old rule say nothing about the new one. The earliest L4 window is H-L2 PASS, then at least 3 clean hourly runs.

Agent UAT on the Shopify test store and a staff test receipt before L4. Owner UAT: none in S1 (nothing changes at the till). S2 owner UAT after S2-L4: at the till, a traveller with a live code shows `TREKKERS`; after the trip ends it shows `GUEST`.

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
| V8 | Receipt day (VM read, 15 Dec 2026) | `Pos.CreatedTime` is the ring time: never NULL, no two receipts in one second (not a sync batch), always inside its till session; `TaxInvoiceDate` holds the same value; `LastModified` moves on edits; `PaymentCompletedTime` is always NULL. `DocDate` is always the day the till's counter session was opened (`PosSession.StartTime`) | The receipt reads filter and date on `CreatedTime` |
| | Promotions | `Promotion` 2 rows, `PromotionMemberType` 0, `PosTerminalMemberType` 0 | Matches the till look T1: no discount by member type |

## Shopify facts (S0, checked on shopify.dev, Admin GraphQL 2026-10, 1 Dec 2026)

| Fact | Status | What the tool does |
| --- | --- | --- |
| `discountCodeDeactivate` needs `write_discounts`; it sets `endsAt` to now (both dates for a future code); example answer status `EXPIRED`. | documented | Used to close; read back status `EXPIRED`. |
| `asyncUsageCount` is updated asynchronously and may be lower than the real count for a while. | documented | Taken as online uses; the close may come one run late (over-use shown, accepted). |
| `usageLimit` is the most times the code can be used across all customers; `discountCodeBasicUpdate` can set it on an existing code. | documented | Only `usageLimit` is sent. |
| Setting `usageLimit` below the current usage count | not stated | Never sent: below 3 total the limit is always above online uses; at 3 the code is closed instead. |
| `DiscountCodeNode` has metafields (owner type `DISCOUNT`); whether `metafieldsSet` on it works with `write_discounts` alone | not stated | **Not used in S1.** Fallback for the sheet (S5): `Uses in store` = 3 - `usageLimit` (the tool keeps that true while a code is open); `Till status` shows only open or closed. Prove `metafieldsSet` on the test store before S5 wants it. |
| `DiscountCodeNode` needs the `read_discounts` scope and has `metafield(namespace, key)` (no-phone S2, checked on shopify.dev 15 Dec 2026, Admin GraphQL 2026-01 and 2026-07 pages) | documented | Read with the codes only when `code_phone_enabled`; the first `observe` with the switch on (step XP-L1) proves it on the live app and API version. |
| `codeDiscountNodes` (used to list codes, gives `DiscountCodeNode` IDs) is marked deprecated in favour of `discountNodes` | documented | Works in 2026-10; move to `discountNodes` when the API version is next raised. |
| The search `title:XT-INV*` (prefix) | not stated | The tag search `tag:'X-Trekkers'` is the main one; the name search catches adopted codes without the tag. Check both on the test store (UAT). |

## Recovery

| Problem | What to do |
| --- | --- |
| `write_uncertain` | Nothing: the next run reads the code and settles it. If the code is gone, `write_unresolved` stays; check it in Shopify. |
| A limit set wrongly | First disable the task `\XB\XB-XtTillStatus` (or the next hourly `apply` lowers the limits again; `undo-shopify` itself does not read the `STOP` file). Then `undo-shopify --max N` (switch on), fix the cause, and only then enable the task again. |
| A code closed wrongly | Reopen by hand in Shopify admin (the tool never reopens); then the tool alerts `limit_changed_outside` if its limit is not what it set, and leaves it. |
| `move_uncertain`, `move_unresolved` | Run `resolve` (or wait for the next run). Nothing is saved twice. |
| `move_held` | Look at the record in AutoCount (`m-` ref and last 3 characters in `status`), fix it by hand if needed, then `release-held ... --finding <what you saw> --apply`. |
| Travellers moved wrongly | Disable the task, then `undo --max N` (dry run), then `--apply`. `undo` leaves records staff set to `TREKKERS` themselves (adopted): the tool never changed them. |
| `xt_type_missing` | Create `TREKKERS` in AutoCount, or fix `xt_member_type`. |
| `type_move_ledger_refused`, with the exact code in `stopped` (`status` or `digest`) | The member tools' shared lock folder (`type_move_state_root`) has no usable type move ledger: `type_move_ledger_missing` (no `member_type_move.sqlite3`), `type_move_ledger_not_initialised` (a file the type move's `init` never set up), `type_move_ledger_binding_mismatch` (set up for the other AutoCount book), `type_move_ledger_unreadable` (SQLite cannot open or read it) or `type_move_ledger_on_network_drive` (a UNC or mapped-drive folder; the ledger must be on a local disk). The run wrote nothing to AutoCount or the customer tag and finished. With `ac2_write_enabled`, `check-config` refuses with the same code. Put the folder back, run the type move's `init` for this book, or point the setting at the right local folder (owner OK), then the next run moves again. Before this alert code (December 2026), the same cases alerted `move_refused`. |
| `writer_busy` with `stopped` `type_move_ledger_busy` | Another program holds the type move ledger open (usually the type move itself). Nothing was written; the next run tries again. |
| `member_core_not_ready` | The member core's clone predates slice S3 (or was rolled back), its `xt_status_config` is missing or names another file, or its task has not run for a day. `status` shows `member_core_ready` false. Fix it (member core step XT-S3) and the next run moves again; nothing is lost while it waits. |
| A use added wrongly | `remove-use --code <code> --receipt <DocNo> --by <job-tag>` (dry run), then `--apply`. The next run counts without it: an open code's limit goes back up; a code the tool closed stays closed (`closed_then_voided`), and the owner reopens it by hand in Shopify admin if wanted. |
| `added_use_not_counted:<reason>` in a run | The added receipt no longer qualifies (voided, a member number put on it, the traveller became `MEMBER` before its day, the code is no longer read) or another match counts it. Nothing to do unless the reason is unexpected; `remove-use` clears it from the counts. |
| Roll back to S1 code | S2 code upgrades the ledger to v2 in place, and S1 code refuses a v2 ledger loudly. So copy the ledger folder and the private config just before the first S2 run (step S2-L3). To roll back: disable the task, put the copy back and repoint the task to the S1 clone. Without that copy, disable the task instead. |
| Stop everything | `STOP` file in the state root, or disable the task `\XB\XB-XtTillStatus`. |

## Later slices

- Member tools slice S3 (done): member core and the tags tool learn the traveller type; this tool waits for the member core (`member_core_not_ready`). Later: if many linked travellers fill the tags tool's `max_member_reads_per_run`, give the type its own scan. Later: the member core's AutoCount child accepts any traveller-shaped type as an upgrade source (only the Python side pins the configured type, and the child requires the type to equal what was read); pass the configured type to the child too. Later: the member core writes its run row and its `traveller_member_type` row in two transactions, milliseconds apart; an XT run that reads between them sees `member_core_not_ready` once and moves nobody that hour (safe direction). If it ever shows, write both in one transaction. Sign-up sync slice S4 (done): the sign-up sync's link for created records (`xt_created_record`), and `digest` counts `creates` for the member daily summary. S5: sheet columns.
- The daily health check on the server PC cannot see VM tasks; a missed run shows only in `digest` and the task's last result (the member daily summary reads only `digest`'s `creates`).
