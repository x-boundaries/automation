# #268 member core: S$300 online order -> AC2 `MEMBER` with a 2-year expiry, plus claim links

Tool: `directlocal/xb_member_benefits.py` (working name, kept so later slices extend it), its AutoCount child `scripts/ac2_member_benefits_bridge.ps1` + `scripts/ac2_member_benefits.ps1` (profile `benefit_p1`), the task installer `scripts/install_member_benefits_task.ps1`, configs `config/member_benefits.example.json` (test book) and `config/member_benefits.live.example.json`. Tests: `tests/test_member_benefits.py`, `tests/test_member_benefits_ps.py`. The email step (section 11): `directlocal/xb_member_email_fill.py`, `scripts/ac2_member_email_fill.ps1` (profile `benefit_e1`), settings example `config/member_email_fill.example.json`, tests `tests/test_member_email_fill.py` and `tests/test_member_email_fill_ps.py`.

**Status (27 Dec 2026): installed, paused.** The task runs every 15 minutes on the AC2 server, from a clone of `aa6c4ed` since 26 Dec 2026. AutoCount writes went on as a capped pilot (3 per run) on 18 Dec 2026; nobody has been upgraded yet. The task runs `apply`; only its `STOP` file, in place since 22 Dec 2026, keeps it from writing to AutoCount. The server's copy counts the S$300 after every discount since its new start on 26 Dec 2026 (section 7, NET); the first real upgrades wait for step B4. The email step (section 11) is built, switched off. In this repository every switch is off by default and nothing runs on merge; each VM step below needs its own owner OK.

## 1. What it does, in plain words

Every 15 minutes (about 7 minutes after `\XB\XB-MemberSync`) the tool:

1. Reads paid Shopify orders that changed since its last clean read. Read only, through its **own** Shopify app whose token must hold exactly `read_orders` and `read_customers`. A read that ends at the page cap (20 pages x 5 orders) records what it read, keeps Shopify's cursor and alerts `orders_read_incomplete`; the next run continues after that cursor, so a bulk update of many orders delays new orders by a few runs instead of stopping the reader. The watermark (newest `updatedAt`, minus a 15-minute overlap) moves only when a read reaches the end.
2. Writes one row per order into its own ledger on the VM (`member_benefits.sqlite3`), forever. Reading the same order again updates the same row.
3. Works out the order's qualifying amount: **what the customer pays for the goods after every discount** (line-level and order-level, discount codes and automatic discounts alike, the travellers' 15% code included; owner decision INT-AUT268-009, 22 Dec 2026, which replaced the before-discount rule of 6 Nov 2026), **including GST, excluding shipping**, less refunded or removed units, **less everything paid by gift card**, never below zero. Sale items count. Worked examples: S$300.00 of goods with a S$17.00 code is S$283.00 and does not qualify; S$353.00 with the 15% code is S$300.05 and qualifies; S$352.00 with it is S$299.20 and does not. Each line is its before-discount price times the units ordered, less every discount Shopify allocated to that line (`LineItem.discountAllocations`, whole cents; an order-level discount is spread over the lines by Shopify). **Shopify's own subtotal is the check:** the lines after their discounts must add up exactly to the order's `subtotalPriceSet` (all lines, or the lines other than gift card purchases when no gift card line carries a discount: shopify.dev does not say whether the subtotal holds gift card purchases, so both are accepted), and no line may be discounted below zero; otherwise the order is `amount_unverifiable` with code `discounts_unreconciled` and the alert `order_amount_unverifiable`, never guessed (a person decides it). **Rounding:** when units are refunded or removed (a refund or an order edit; `currentQuantity`), each line's units kept take their exact share of the line's after-discount total, and the total of the goods kept is rounded down to the cent once (never line by line, so goods kept worth exactly S$300.00 read S$300.00, and never in the customer's favour); the refunded units take the rest. **Buying a gift card counts; the part of an order paid with a gift card does not** (owner, 10 Nov 2026): S$500 of goods with S$200 paid by gift card is S$300 and qualifies; S$400 of goods with S$150 paid by gift card is S$250 and does not. The gift-card-paid amount is the sum of the order's successful `SALE` and `CAPTURE` transactions whose gateway is one of `gift_card_gateways`. It comes off in full, even when part of it paid for shipping: a payment cannot be tied to a line, so this can only under-count (staff can upgrade by hand). A refund back to a gift card is never added back. An order whose payments cannot be read (10 or more transactions; a transaction count from Shopify, `Order.transactionsCount`, that is missing, not `EXACT` or not equal to the transactions listed; a payment on a gift card gateway whose kind is not one of the eight kinds Shopify documents; a gift card payment that is still `PENDING`, `AWAITING_RESPONSE` or `UNKNOWN`; or a transaction amount that is not SGD or is malformed) is `amount_unverifiable` with code `payments_unreadable` and the alert `order_amount_unverifiable`; it is measured again when the order is next read. The gateway name is compared trimmed and in lower case. An order with more than 20 line items (rows, not units) cannot be read in one page: it is `amount_unverifiable` with code `currency_or_lines` and the same alert, and a person decides it. The same amount is used for the first decision, for the second look at a held claim receipt and for the check after an upgrade. If the goods of an upgraded order can no longer be measured (an order edit moved its subtotal, a null subtotal), the alert `order_amount_unverifiable` is raised once for that order: its basis can no longer be checked, so a person looks. **Refunds by money are never netted** (Controller, fix round 1): an order that is fully refunded (`REFUNDED`), or whose refunded money is more than the after-discount value of its refunded or removed units plus one cent a unit of a discounted line (Shopify rounds each refunded unit's share of a discount to the cent; a line with no discount has nothing to round; an amount-only refund, a shipping refund or an adjustment), is held before the decision (`refund_unattributed`, one alert) and never decided automatically.
4. If one order is **S$300.00 or more** and its customer counts (next paragraph), it finds the customer's AC2 member through the #155 sync's links (read only) or its own claim links.
5. Reads that AC2 member. AutoCount decides the type:
   - `GUEST` -> `MEMBER` with `ExpiryDate` = order's Singapore date + 24 months (`would_upgrade`);
   - the XT traveller type (`TREKKERS`, only when `xt_status_config` is set; XT till status slice S3) -> `MEMBER` exactly like a `GUEST` (`would_upgrade`, also counted `upgrade_from_traveller`);
   - `MEMBER` still valid on the order's Singapore date (valid through its `ExpiryDate` day) -> **no change** (`membership_still_valid`; owner decision INT-AUT268-011, 22 Dec 2026: S$300 spent while a membership is valid does not extend it; renewals in the shops stay by hand);
   - `MEMBER` whose `ExpiryDate` is blank, a placeholder (before 2020-01-01, as member removals and tags read it) or already past on the order date -> `ExpiryDate` = order's Singapore date + 24 months (`would_extend`). An order on 29 Feb after an end date of 28 Feb is held (`renewal_leap_day`, one alert; a person renews it), because the write boundary sees only the new date;
   - `Default`, held, inactive or any other type -> counted, never written.
6. **Observe** (the default): records and reports `would_upgrade` / `would_extend`; no AutoCount save is reachable. **Apply** (switch `benefits_write_enabled` on, at most `max_upgrades_per_run`, default 3): one `SaveMember` per decision through `benefit_p1`, with the #268 guard set (book guard, host pin, identity proof, lock, `STOP` file, `INTENT` / `DONE` / `NOT_WRITTEN` / `UNCERTAIN` / `HELD`, read-back of every column, exit 2 with nothing partial).

**Whose order counts** (owner decisions INT-AUT268-056 and INT-AUT268-058, 30 Dec 2026). One of these is enough, and it must be there before the order's `signup_wait_hours` (48 hours) end:

- **Signed up:** the customer carries the #155 sign-up marker (tag `member-mg` and the `membership.start_date` time). A sign-up in the 48 hours after the order counts, also when the AC2 member is only made by that sign-up. The time is when Shopify stored that field, to the second: normally a few seconds after the customer sent the form.
- **Linked:** the customer has a link to an AC2 member that is in use, whichever way it was made: the sign-up form, the daily look, the member import, by hand, or a claim link of this tool.
  - **A link that is undone or voided is no basis.** When it goes before the upgrade, the order goes back to waiting (count `linked_member_gone`) and nothing is claimed for that customer.
  - **A pair that a person took apart is no basis, also when the other ledger still links it** (the sync and this tool may both hold a link of one pair). It counts again only through a link that a person makes after that, from the time of that link. Meanwhile an order without the sign-up mark goes back to waiting and then settles as `not_signed_up`; one with the mark is held (`claim_pair_unlinked`, one alert).
  - A `ready` receipt that counts this way has the code `linked_member`; one that was waiting when the link came is counted as `linked_member_seen`.

For both:

- **Why that date rule:** it is one rule for every way of joining. The time of the sign-up or the link decides, not the time of the run, so a server that was off gives the same answer. An import or a match made later never reaches back to an old order.
- **An old order that is read again** (fulfilled, a note, a tag) makes nobody a member: once it settled as `not_signed_up` it stays so for that customer, also when the sign-up or the link was there in time. That covers every order settled by the version before this rule, which settled an order at once when the sign-up was on a later day. It is decided afresh only when it did not count for a while (part paid, below S$300, or an amount the tool could not read) and counts again, or when it gets another customer. An amount that changes and stays at S$300 or more opens nothing.
- **A sign-up or a link that is later than 48 hours after the order** does not count for that order. Exactly 48 hours counts. The link of a sign-up that was in time may come later.

A shopper with neither stays `not_signed_up`. This tool never makes an AutoCount record.

**The sign-up's email (section 11, built, switched off).** When a member is linked to an online sign-up and the AutoCount record has no email, an `apply` run can write the sign-up's email there, and take it back when the link is undone. It runs before the S$300 upgrades of the same run. Without its settings file `email_fill.json` nothing of it runs.

**Claim links (the owner's "auto linking").** An AC2 `MEMBER` or `GUEST` with no #155 link, **exactly one** Shopify customer whose phone gives that MemberNo under the #155 phone rule, and the #155 two-word name rule matches -> linked in this tool's ledger (`claim_links`). Anything else -> no link and one `claim_needs_review` alert per customer: two MemberNo forms of one phone in AC2, more than one customer on the phone (or more candidates than the search returns in one page), a name mismatch, or a link conflict. A customer never maps to two MemberNos across both ledgers (and the reverse); a conflict holds that member (`link_conflict`) and blocks any write for it. The #155 ledger is opened read-only (`mode=ro`, `query_only`) and never copied or written; its links are read through the sync's own reader, so when the member import's link void sidecar `link_voids.sqlite3` exists (also `mode=ro`), a voided import link is left out and the member's new link is used. Which links count is one rule for every member tool (`links_that_count` in `xb_member_sync.py`): this tool and its email step, the tags, the birthday month, the XT till status and its moves, member removals and the sync's coverage count.

**Claim outcomes settle the receipt.** A claim review (`claim_name_mismatch`, `claim_phone_not_unique`, `claim_link_conflict`, `claim_memberno_conflict`, `claim_pair_unlinked`), a member out of scope (`claim_member_not_in_scope`, for example still `Default`) or a customer with no phone (`claim_no_phone`, alert `qualified_member_no_phone`) puts the receipt in `held` with that code. It is not re-checked; it re-opens (back to `ready`) only when a #155 link or a claim link for that customer appears (for example after the B3 index), and only in a run whose orders read was complete (slice B2: a read that ended at the page cap counts `claim_reopen_deferred` and re-opens on the next complete read). An order 60 days old or older can never be read again (Shopify's `read_orders` window), so from that age a held claim receipt settles to `order_past_read_window` and a `waiting_member` receipt is held with that code, with one `receipt_past_read_window` alert each (slice B2; exactly 60 days settles). A genuine `waiting_member` receipt (no AC2 member yet) is re-checked at most once per `waiting_member_recheck_hours` (default 6), or at once when a link for the customer appears. Linked `ready` receipts are decided first, then other `ready` ones, then `waiting_member`. Reaching `max_member_reads_per_run` raises the alert `member_reads_capped`.

**A MemberNo outside the pattern is held, never sent (slice NF2).** The AutoCount child accepts only MemberNos that match the tool's pattern (`dl.MEMBER_NO_RE`: a letter or digit, then letters, digits, `.`, `_`, `/`, `-`, at most 20 in all). A #155 link or claim link to a member whose MemberNo falls outside it (a leading space, a `+` number, an email form) used to make the member read fail and stop the run. Now, before any AutoCount member read (the receipt path and the claim path), such a MemberNo puts the receipt in `held` with code `member_no_unsupported` and raises one alert of that name whose ref is the order's `o-` ref only. No AutoCount read, no write; the other receipts of the run go on; the run exits 3 as for any alert. The receipt is decided: staff extend that member by hand (section 8), finding the order and the member with `held --code member_no_unsupported` (section 4). The pattern is not loosened and there is no allow-list. Should a later code path ever read a member without the hold (none does today), the run stops with `stopped` and one alert `member_no_unsupported` and its run row is finished, never left unfinished.

**A held claim receipt is looked at again whenever its order is read again.** If the order stops qualifying while the receipt is held (a unit refund below S$300, a cancellation, any other reason), the receipt is settled for good with code `order_no_longer_qualifies` and never re-opens: silently, because nothing was granted. A refund by money settles it as `refund_unattributed` with that alert, once. A receipt re-opens only when the order as last read still qualifies. An order that is moved to another customer (or loses its customer) while its receipt is held settles the hold the same way, silently; the new customer is handled by hand.

**Claim links are voided, never edited.** Links written in observe (B1, B2) and by the index (B3) are append-only rows. A wrong one is voided with `unlink` (section 4, "Void one claim link"): the link row stays as history and the void is a new row. A voided pair (that customer and that member) is never linked again by the tool: an order of that customer is held with `claim_pair_unlinked` and one `claim_needs_review` alert, and the index counts `index_pair_unlinked`. **A pair taken apart in the sign-up sync counts the same**: its link was undone there (`link-pair --undo`), or the owner called the pair NOT SAME. **One is enough:** a link of that pair that is left in the other ledger no longer counts. Only a person links it again, with the sync's `link-pair`; the held order is then looked at again. With the sync's `match_rule_enabled` on, that takes a new decision record (`--owner-word`), and for a pair that was voided **here** also a `--reason`, which is kept ("Link a pair again", section 4). With the setting off it works for an undone pair only: a pair voided here (`link_pair_unlinked_by_staff`) or a same-number pair called NOT SAME (`link_pair_dismissed`) is refused, so the order stays held and staff upgrade by hand if it is due (section 8). The sync's answers are read read-only from `link_undos.sqlite3` and `missed_matches.sqlite3`; a file that cannot be read stops the run (exit 2). The customer may be claimed to another member, and the member to another customer, by the normal rule. Links of the #155 sync are never written, voided or masked by this tool: a wrong #155 link is fixed in the #155 process.

## 2. What it never does

- Any Shopify write: no tag, metafield, customer or discount change. The app holds no write scope; the module contains no GraphQL mutation (pinned by tests).
- Discount codes, the birthday tag, segments.
- POS receipts (in store stays manual by decision).
- Refund revoke, the expiry job, any `MEMBER` -> `GUEST` move, an earlier `ExpiryDate`.
- Any change to the #155 sync (code, ledger, task) or to the #268 type move (code and tests unchanged).
- An email written over one that is already in AutoCount, or taken back after staff changed it (section 11).

### Upgrade only, enforced at the write boundary

`benefit_p1` (PowerShell child) refuses, before any session or claim: a target type other than `MEMBER`; a source type other than `GUEST` or the traveller type (kind `upgrade`; the traveller type is never `MEMBER`, `GUEST` or `Default`) or `MEMBER` (kind `extend`); a new `ExpiryDate` that is not later than the expected one; an `extend` of a membership still valid on the order date (`benefit_member_still_valid`; the order date is taken as the new `ExpiryDate` less 24 months). Just before `SaveMember` it re-reads the member and skips (`type_not_in_scope_now`, `type_changed_since_read`, `changed_since_read`, `expiry_not_later_now`) when the type, `LastModified` or `ExpiryDate` is not what the parent read. Only `MemberType` (upgrade) and `ExpiryDate` are assigned. The same rules are repeated in Python before the `INTENT` row, and as ledger `CHECK`s but for `benefit_member_still_valid`, which the ledger does not check.

## 3. The rule (config, defaults; the owner may still adjust before go-live)

| Key | Default | Meaning |
|---|---|---|
| `qualify_threshold_cents` | `30000` | S$300.00, inclusive |
| `amount_before_discounts` | `false` | Only `false` is accepted (owner, 22 Dec 2026, INT-AUT268-009: the S$300 is after every discount). A config that still says `true` is refused with `benefits_config_amount_before_discounts_unsupported`: delete the key |
| `amount_include_tax` | `true` | Only `true` is accepted: line prices are read incl. GST, which needs `Order.taxesIncluded` true (an order without it is `amount_unverifiable` + alert) |
| `amount_exclude_shipping` | `true` | Shipping lines never count |
| `amount_exclude_gift_cards` | `false` | Gift-card purchase lines count (owner, 10 Nov 2026). `true` takes them off |
| `gift_card_gateways` | `["gift_card"]` | The `OrderTransaction.gateway` names that mean "paid by gift card": 1 to 5 names of `a-z`, `0-9` and `_`; the order's gateway is compared in lower case. What is paid through these never counts. The name is **not** stated on shopify.dev: prove it in step B2 before B4 |
| `amount_count_sale_items` | `true` | Only `true` is accepted: an order line records no compare-at (sale) price, so sale items cannot be told apart |
| `orders_start_utc` | set at install | Orders created before this never count (`before_start`); the first read starts here |
| `waiting_member_alert_hours` | `48` | A qualifying order with no AC2 member yet alerts `qualified_member_missing` once after this |
| `waiting_member_recheck_hours` | `6` | A `waiting_member` receipt is re-checked (Shopify customer read, phone search, AutoCount reads) at most once per this many hours, unless a link for its customer appears |
| `signup_wait_hours` | `48` | How long after the order a sign-up or a link still counts, and how long an order without one is re-checked before it settles as `not_signed_up` (section 1, "Whose order counts") |
| `max_upgrades_per_run` | `3` | Saves per run (hard max 20) |
| `max_member_reads_per_run` | `20` | AutoCount member reads per run |
| `shopify_max_pages` | `20` | Pages of 5 orders read in one run: 100 orders (hard max 40 pages, 200 orders). A read that ends at the cap carries on next run |
| `type_move_state_root` | live: the type move's root | `apply` holds the type move's ledger lock (section 6); required for `apply` on the live book |
| `xt_status_config` | `null` | XT till status slice S3: the path of the XT till status tool's private config. The tool reads only its `xt_member_type` (read only, checked by the XT tool's own rule) so that the traveller type has one home. `null`: travellers are not in scope (see below) |

`ExpiryDate` is written as the date at 00:00 (AutoCount stores Singapore local time). 29 Feb + 24 months = 28 Feb.

**The rule fingerprint.** `init` keeps a fingerprint of the amount rule in the ledger: `AMOUNT_RULE_VERSION` (in the module; raised by any code change to how an amount is measured) and the settings `qualify_threshold_cents`, `amount_before_discounts`, `amount_include_tax`, `amount_exclude_shipping`, `amount_exclude_gift_cards`, `gift_card_gateways` (order does not matter) and `amount_count_sale_items`. `check-config` prints it (`rule_fingerprint`); `status` and `digest` print `rule_settings_match`. When it differs, `observe` and `apply` refuse with `benefits_rule_settings_changed` before anything is read or recorded, because the receipts already recorded keep their old amount: the way on is a new start (section 7, NET). `status`, `digest`, `resolve`, `index`, `release-held` and `unlink` still run. The sign-up settings, the rule on whose order counts, `orders_start_utc`, caps and timeouts are not in it: no amount changes with them.

Each receipt row keeps the gift-card-paid amount (`gift_card_cents`) and the gateway names of the order's transactions (`payment_gateways`, private ledger only). `digest` shows them under `gift_cards`, for all receipts (not only the last N hours): `receipts_paid_by_gift_card` (receipts with an amount paid by gift card) and `gateways_seen` (for each gateway name, the number of receipts it was seen on). A name is shown only when it is a plain code word (`a-z`, `0-9`, `_`, at most 64 characters); any other name (for example the free text of a manual payment method, or a payment with no gateway) is counted as `other`.

## 4. Commands

```
python directlocal\xb_member_benefits.py check-config --config <config>   # no login, no network, no ledger write (with the write switch on it reads the type-move ledger, read only; section 6)
python directlocal\xb_member_benefits.py init        --config <config>   # creates the ledger (own state root)
python directlocal\xb_member_benefits.py observe     --config <config>   # the installer's default mode: reads + would_* counts
python directlocal\xb_member_benefits.py apply       --config <config>   # needs benefits_write_enabled true
python directlocal\xb_member_benefits.py resolve     --config <config>   # UNCERTAIN rows: read-back only, never a re-send
python directlocal\xb_member_benefits.py status      --config <config>
python directlocal\xb_member_benefits.py digest      --config <config> --hours 24   # read only
python directlocal\xb_member_benefits.py index       --config <config> --max 200 [--apply]
python directlocal\xb_member_benefits.py release-held --config <config> --order-ref o-<20 hex> --member-last3 <3> --finding as_intended|not_as_intended [--apply]
python directlocal\xb_member_benefits.py unlink      --config <config> --order-ref o-<20 hex> | --customer-ref c-<20 hex> --member-last3 <3> --reason wrong_person|customers_merged|member_renumbered|other [--accept-applied] [--apply]
python directlocal\xb_member_benefits.py claim-links --config <config>   # read only: the active claim links
python directlocal\xb_member_benefits.py held        --config <config> --code member_no_unsupported   # read only, VM screen only: full MemberNos
python directlocal\xb_member_benefits.py email-fill  --config <config> [--customer-ref c-<20 hex> --member-last3 <3>] [--max 200] [--apply]   # section 11
python directlocal\xb_member_benefits.py email-undo  --config <config> --customer-ref c-<20 hex> --member-last3 <3> | --all [--apply]   # section 11
python directlocal\xb_member_benefits.py release-held --config <config> --customer-ref c-<20 hex> --member-last3 <3> --finding as_intended|not_as_intended [--apply]   # a HELD email save, section 11
```

`release-held` and `unlink` change only this tool's ledger (no AutoCount save, no Shopify call; `release-held` makes one read-only AutoCount member read). Both are dry runs unless `--apply`, take the keyed ref the digest shows plus the last 3 characters of the MemberNo (never a full MemberNo, phone or name), and leave a `runs` row only with `--apply`.

`claim-links` (slice B2) lists the active claim links, read only (opened as the digest is: no lock, no write, no `runs` row; it also runs while the task holds the ledger): `{"status", "command": "claim_links", "links": [{"ref": "c-...", "member_no_masked": "*******001", "source": "order" | "index", "created_day": "YYYY-MM-DD"}], "active", "voided", "truncated"}`. Entries are sorted by ref, at most 500 (`truncated` true when there are more); `created_day` is the Singapore day the link was made; voided links are counted, never listed. Each `ref` is the `c-` ref `unlink --customer-ref` takes.

`held --code <code>` (PR #328 G2 L1) lists the receipts held with that code, read only (opened as the digest is). It is the one command that shows a **full MemberNo**, so it prints plain text for the VM screen, not a JSON line: run it by hand on the VM console only; never redirect it to a file, a log or a scheduled task, and never copy its output into email, chat or a GitHub issue (the daily summary can only run `digest`). Each entry gives the Singapore day of the order, its `o-` ref (the one the digest's `alert_refs` show), the Shopify admin link of the order (`https://<shop>.myshopify.com/admin/orders/<order ID>`; it opens the order and shows its name, which the ledger does not keep), the MemberNo in quotes with escapes (a leading space shows as `" ...`, a tab as `\t`), or `(none recorded)` for a hold on the claim path, and the link source. Sorted by order time, at most 500 (a count of the rest is printed). Refusals are the usual JSON line: `held_code_invalid` (no `--code`, or not a code word) and the `digest` refusals.

`claim-links`, `held` and `digest` open the ledger read-only; SQLite may leave `-wal`/`-shm` side files next to it. The main file is unchanged: leave them.

Exit codes: 0 ok, 3 completed with alerts (an operator looks), 2 refused (nothing written). A refused query to Shopify ends with one of `shopify_graphql_error`, `shopify_retry_budget_exhausted`, `shopify_query_cost_exceeds_bucket` or `shopify_access_denied`, with nothing read, recorded or moved. Output carries codes, counts, keyed refs (`o-`, `c-`, `m-`) and MemberNos masked to the last 3 characters only. `observe` and `apply` also print `orders_query_cost`: Shopify's requested cost of the orders query on that run, in whole points, or `null` (section 9).

**`STOP` lies inside the state folder, so a new or renamed state folder has none:** put it back before anything else (section 7, NET step 10). `apply` refuses while any write is `INTENT`/`UNCERTAIN` (`benefit_uncertain_unresolved`: run `resolve` after the writer deadline) or `HELD` and not released (`benefit_held_rows_present`: see "When a write is HELD" below). A `STOP` file in the state root stops writes before the next member: the S$300 saves and the email saves. A `STOP_UPGRADES` file there stops only the S$300 saves. A run that meets either ends with `stopped` `stop_file_present`; `status` shows them apart (`stop_file_present`, `stop_upgrades_file_present`). **Going back to code from before the email step: read "Going back to older code" in section 11 first, and put `STOP` in place before the move.**

Refusal codes of slice B1 (exit 2, nothing recorded):

- `observe`, `apply`: `benefits_rule_settings_changed` (section 3, the rule fingerprint).
- Every command that opens the ledger: `benefits_ledger_not_recognised` (a ledger made by older code; section 7, B0).
- `release-held`: `release_arguments_invalid`, `benefit_uncertain_unresolved`, `writer_may_be_live`, `release_no_held_write` (no unreleased `HELD` write for that ref), `release_member_mismatch`, `release_finding_not_proven` (the AutoCount read does not show what `--finding` says), a `bridge_read_failed:...` code, `ledger_locked_by_another_owner`.
- Every member tool that reads links: `sync_links_changing`. The sync's links changed five times while they were read, so nothing was decided on half an answer. The next run tries again; nothing to do unless it comes back run after run. The email step reports it as `email_fill_failed`, XT till status as `links_unreadable`.
- Every member tool that reads links: `missed_matches_missing`, `link_undos_missing`, `link_voids_missing`. A file of the sync with staff's answers, or with the links that were taken away, was there and is gone ([sync runbook](member_sync_phase1.md), "A lost file stops every member tool"). Nothing is decided until it is put back.
- `unlink`: `unlink_arguments_invalid` (also both or neither of `--order-ref` and `--customer-ref`, and from slice B2 a malformed ref of either kind), `unlink_not_a_claim_link` (no active claim link for that ref: a well-formed `o-` ref that names no receipt, a receipt with no customer, or a customer with no active claim link; also the answer for a customer linked by #155 only), `unlink_member_mismatch`, `benefit_uncertain_unresolved`, `unlink_member_write_held` (release that write first), `unlink_receipt_needs_repair` (run `observe` once), `unlink_has_applied` (needs `--accept-applied`), `ledger_locked_by_another_owner`.
- `claim-links` (slice B2), as `digest`: `benefits_ledger_missing`, `benefits_ledger_unreadable`, `benefits_ledger_not_recognised`, `benefits_ledger_not_initialised`, `benefits_ledger_binding_mismatch`.

New codes of slice B2 (no new refusal besides the malformed refs above):

- Alerts (each once per order): `order_customer_changed_after_upgrade`, `claim_hold_settled_unclear`, `receipt_past_read_window` (see "Alert codes").
- Counts: `claim_reopen_deferred` (a capped read: claim holds re-open on the next complete read), `below_threshold_payments_unread` (payments unreadable, but the goods alone are below the threshold, so `below_threshold` with no alert), `release_receipt_left_open` (`release-held` on a receipt neither `ready` nor decided), `release_receipt_settled_late` (a run met a `ready` receipt whose `HELD` write was released and set it as `release-held` would have: no AutoCount read, no save).
- `resolve` and `release-held` hold `writer_may_be_live` unless the writer probe says `exited` (a probe result `unknown` now holds).

### When a write is HELD (the owner's recovery)

A `HELD` write means the read-back did not prove the save as intended (another column changed, the type or `ExpiryDate` read back wrong, an outbound queue row existed after the save, or `resolve` could not tell). `apply` then refuses every run until the owner decides; `observe` keeps running.

1. Disable the task (`Disable-ScheduledTask -TaskPath \XB\ -TaskName XB-MemberBenefits`) and run `status` and `digest` (masked MemberNo, code).
2. Open that member in AutoCount and compare with what the tool meant to write (`MEMBER`, `ExpiryDate` = order date + 24 months) and with the member's history. Note: `outbound_queue_changed` fires when any `UserScript`, `MailQueue` or `EInvoiceQueue` row exists after the save, not only a new one; check whether that row predates the save.
3. Fix the member by hand in AutoCount if needed (the tool never downgrades).
4. **Release one HELD write** (the latch). The `HELD` write row itself stays as it is for ever (rows are immutable, and that receipt is never sent again); the release is a new row.
   1. The task stays disabled (step 1). `status` shows `held_writes`; the digest's `write_held` alert carries the order's `o-` ref and the masked MemberNo. A write made `HELD` by `resolve` has no `write_held` alert (`resolve` prints codes only): its `o-` ref is the one on the earlier `write_uncertain` alert of the run that left the write open. If that run is older than the last 24 hours, use `digest --hours 720`.
   2. Decide the finding from AutoCount: `as_intended` = the member is `MEMBER` with exactly the `ExpiryDate` the tool meant (whoever made it so); `not_as_intended` = anything else (left as it was, or fixed by hand to something else).
   3. Dry run: `release-held --order-ref <o-ref> --member-last3 <last 3> --finding <finding>`. The tool reads the member once (read only) and refuses `release_finding_not_proven` if AutoCount does not show that finding. Check `receipt_now`: `applied` (as intended: the receipt becomes `applied`), `held` (not as intended: the receipt is held with `held_write_released`; upgrade that member by hand if still due), `left_decided` (the receipt was already decided; nothing changes on it) or `left_open` (slice B2: the receipt was neither `ready` nor decided; nothing changes on it now, and if it is `ready` again later the next run sets it as the finding says, count `release_receipt_settled_late`).
   4. Owner OK **"BENEFITS RELEASE HELD <o-ref>"**, then the same command with `--apply`.
   5. `status` shows `held_writes` one fewer. With none left, `apply` runs again. Re-enable the task (`Enable-ScheduledTask -TaskPath \XB\ -TaskName XB-MemberBenefits`).
   The release row and its `runs` row are the record. Two `HELD` writes are released one at a time; the latch stays until both are.

### Void one claim link (`unlink`)

Use it for a claim link this tool made (by an order or by the index) that is wrong: the wrong person, two customers merged, a member renumbered. Never for a #155 link (the tool refuses `unlink_not_a_claim_link`; fix it in the #155 process). A claim link that conflicts with a #155 link is exactly what `unlink` is for: voiding the claim ends the conflict on the next run (`link_conflict` receipts already held stay held; staff upgrade by hand if due).

1. Disable the task (as above) and run `status` and `digest`.
2. Dry run: `unlink --order-ref <o-ref> --member-last3 <last 3> --reason <reason>`. The `o-` ref is the order's: the digest's `link_conflict` and `write_held` alerts carry it, and so do the `would_upgrade` and `upgraded` refs of a run's own output. The tool voids the active claim link of that order's customer (any order of that customer names the same link). `--customer-ref <c-ref>` (exactly one of the two) takes the customer's `c-` ref, which the `claim_linked` refs of the run that made the link carry (the digest does not keep it), and which `claim-links` lists for every active link (slice B2). Use `claim-links` for a link the index made for a customer with no order in the ledger: no `o-` ref names it. The output's `claim_unlinked` ref is the `c-` ref of the link it voids. Check `counts`: `unlink_receipt_reset` (ready receipts that lose their member and are decided afresh by the next run: another claim, a hold, or back to waiting; a #155 link of the same pair no longer counts), `unlink_receipt_kept` (held, `no_change`, `not_in_scope`: nothing was written; kept), `unlink_receipt_applied`.
3. If a receipt through the link is already `applied`, the tool refuses `unlink_has_applied`. With `--accept-applied` the receipt is kept (the tool never downgrades) and the alert `unlinked_with_applied` names the order: check that member in AutoCount by hand.
4. Owner OK **"BENEFITS UNLINK <ref>"** (the `o-` or `c-` ref given to the dry run), then the same command with `--apply`.
5. `status` shows `claim_links` one fewer and `claim_links_voided` one more. Re-enable the task.

The void row and its `runs` row are the record. A mistaken unlink is put right with the next command.

**When the sync holds a link of the same pair too** (an order made the claim, and the sign-up linked the pair later), that link stays in the sync's ledger. It no longer counts in any tool: no upgrade, no email, and the tags tool takes both tags off. But until it is undone as well (the sync's `link-pair --undo`), neither that customer nor that member can be linked to anybody else. `links --last3 <last 3>` of the sync shows whether there is one.

### Link a pair again that was taken apart by mistake (the sync's `link-pair --reason`)

For a pair that a person took apart (with `unlink` here, with `link-pair --undo` in the sync, or by calling it NOT SAME), when it was one person after all. The steps are the same for all three. Without this act the pair stays apart. It is the sync's command, so the link is the sync's and nothing in this tool's ledger changes. It needs the sync's `match_rule_enabled` on and a new decision record that names the pair.

1. Find the two refs: `match-look --last3 <last 3>` of the sync, or `links --last3 <last 3>` when the sync still has a link of the pair. Both read only.
2. Dry run, right after a sync run ended. It must say `would_link`, the same reason, the same two masked numbers, and in `answered_before` how the pair was taken apart (the table below; when it was done in more than one way, the last one):

   ```powershell
   python directlocal\xb_member_sync.py link-pair --config <sync config> --customer-ref <c-ref> --member-ref <m-ref> --owner-word INT-AUT268-... --reason taken_apart_by_mistake
   ```

   | The pair was taken apart by | `answered_before` |
   |---|---|
   | `unlink` in the member core | `unlinked_by_staff` |
   | `link-pair --undo` in the sync | `undone` |
   | NOT SAME (`dismiss-missed-match` in the sync) | `not_same` |

   Another word than you expect, or none (`null`): stop, it may be another pair. The other reasons are `confirmed_same_person` and `other`; the decision record holds the words.
3. The same with `--apply`. It must say `linked`. The reason is kept beside the decision record in `missed_matches.sqlite3` (table `relink_reasons`, never changed or deleted).
4. The next run of this tool looks at the held order again (`claim_pair_unlinked` goes back to `ready`) and decides it like any other. An order held this way is of a customer with the sign-up mark, so the time of the **sign-up** decides whether it counts, not the time of the new link: linked again days later, it is still upgraded ("Whose order counts", section 1).

- **`link_pair_undo_first`:** the sync still has its own old link of this pair, which does not count any more. Undo it first (`link-pair --undo`), then link the pair again; the dry run then says `undone`, as that was the last.
- **To take it back:** `link-pair --undo` with the same two refs. A customer is linked again at most once this way after an undo in the sync.

### The XT traveller type (XT till status slice S3)

While an X-Trekkers trip code is live, the XT till status tool puts the traveller's AutoCount record on the traveller type (`TREKKERS`). A traveller who then spends S$300 online must still become `MEMBER`, so the member core upgrades that type like `GUEST`:

- **Setting.** `xt_status_config` names the XT tool's private config; the type is read from it on every run (one home, no copy). `check-config` shows `upgrade_from` (`["GUEST", "<type>"]`).
- **Without it** a traveller's order is settled `not_in_scope` for good and never upgraded. So the XT tool holds every AutoCount type move until this tool says it knows the type: each `observe` or `apply` run writes the type into its ledger row `traveller_member_type` (or removes the row when no type is set), and the XT tool moves nobody unless that row names its type, is under 24 hours old and is from this tool's latest `observe` or `apply` run (alert `member_core_not_ready`; its `status` shows `member_core_ready`). Code from before this slice leaves the row behind but records its runs, so a rollback holds the XT tool's moves from its first run.
- **Ledger.** The writes table's `CHECK` allows the traveller type as an upgrade source (never `MEMBER`, `Default` or empty). An existing ledger is widened in place the first time this code opens it (SQLite's documented `writable_schema` way for loosening a `CHECK`, then `integrity_check`); `user_version` stays 2 and every row stays, so the tags, removals, sign-up sync and XT tools read it as before, and older member core code still runs on it. A writes table of any other shape is refused (`benefits_ledger_not_recognised`).
- **The write boundary.** `benefit_p1` accepts a traveller source only when the record still has exactly that type just before the save (else `type_not_in_scope_now` or `type_changed_since_read`).

### Alert codes

`refund_on_basis` / `late_refund_on_basis` (after an upgrade: a unit refund took the order below S$300, the order was cancelled, or any refund by money that no unit explains, including `REFUNDED`; nothing changes), `refund_unattributed` (before the decision: refunded by money, held), `orders_read_incomplete`, `member_reads_capped`, `qualified_member_missing`, `qualified_member_no_phone`, `signup_time_missing`, `claim_needs_review`, `link_conflict`, `member_inactive`, `expiry_unreadable`, `guest_expiry_already_later`, `member_not_found`, `order_amount_unverifiable`, `renewal_leap_day` (an order on 29 Feb after an end date of 28 Feb; held, staff renew by hand, section 8), `write_uncertain`, `write_held`. From slice NF2: `member_no_unsupported` (the linked member's MemberNo is outside the tool's pattern; the receipt is held with that code, with no AutoCount read and no write, and the run goes on; the ref carries the order only; staff extend by hand, section 8). From slice B2: `order_customer_changed_after_upgrade` (an upgraded order now shows another customer, or none; the receipt keeps its customer; check that the upgrade went to the right member, fix by hand, and void a wrong claim link with `unlink`), `claim_hold_settled_unclear` (a claim hold was settled for a reason that is not a positive fact: unpaid, sign-up marker gone, amount unreadable or a test order; nothing is granted; upgrade by hand if still due), `receipt_past_read_window` (a held claim receipt or a `waiting_member` receipt reached 60 days and is settled with `order_past_read_window`; upgrade by hand if still due). From `unlink --accept-applied` only: `unlinked_with_applied` (the link was voided but a receipt through it is already `applied`; check that member by hand). From `resolve` only: `receipt_left_decided` (the save is proven `DONE` and the member is saved, but a run had already held or settled the receipt in between, for example a refund by money read before the resolve; the receipt is left as it is; check the member by hand).

`late_refund_on_basis` cannot fire live: `read_orders` returns only orders created in the last 60 days, so a refund after day 60 is never read. It exists for completeness and tests only.

## 5. Owner's Shopify admin step (before B1)

1. Create a **second** app in the Shopify Dev Dashboard for this store (not the #155 sync's app: the sync checks its own scopes exactly, so widening its app would stop the live sync). Scopes: **`read_orders` and `read_customers` only.** No write scope, no `read_all_orders` (we read forward from `orders_start_utc`; `read_orders` sees orders created in the last 60 days).
2. Install it on the store. Put its client ID and secret in the task account's user environment variables `XB_SHOPIFY_BENEFITS_CLIENT_ID` and `XB_SHOPIFY_BENEFITS_CLIENT_SECRET` (never in a file or chat). The access token is cached with DPAPI in the tool's state root, as #155.
3. If Shopify asks for protected customer data access for names and phone numbers, grant it for this app (read only).

Stop condition: the first run refuses `shopify_token_scope_not_expected` or `shopify_store_identity_mismatch` -> fix the app, do not widen the code.

## 6. Keeping the two AutoCount writers apart

- `apply` takes the **#268 type move's own ledger lock** (`member_type_move.lock` in `type_move_state_root`) for the whole run. While it is held, every type move command that opens its ledger (`init`, `snapshot`, `move`, `resolve`, `rollback`, `reconcile`, `status`) refuses with `ledger_locked_by_another_owner`; while a type move command holds it, `apply` refuses with `type_move_running`. The lock is an OS lock, released if a process dies. The type move code is unchanged.
- The type move is attended (no scheduled task). **Before any type move command** (step S1 below), the benefits task is paused, so no benefits run adds AutoCount sessions during a batch.
- `observe` and `index` never save, so they do not take the lock (they are still paused by S1).
- **The type move state root must stay in place** (with its `member_type_move.sqlite3`, made by the type move's `init`) while `type_move_state_root` is configured: if it is archived, moved or never initialised, `check-config` with `benefits_write_enabled` refuses with `type_move_ledger_missing` (no file) or `type_move_ledger_not_initialised` (a file with no `init`), and `apply` refuses every run with the same code before any write. It also refuses `type_move_ledger_binding_mismatch` (set up for the other AutoCount book), `type_move_ledger_busy` (another program holds it), `type_move_ledger_unreadable` (SQLite cannot read it) and `type_move_ledger_on_network_drive` (a UNC or mapped-drive folder). The check opens the ledger read only, leaves no `-wal` or `-shm` file and never creates it; run the type move's `init` to make it. The member removals and XT till status tools check it the same way. Change the config in the same sitting as any archive of the type move.
- The #155 sync only creates members (never edits a type), so it cannot touch the same member edit; it writes ChangeLog `I` rows only.

### S1. Pause the benefits task around a type move command (from B1 on)

1. `Disable-ScheduledTask -TaskPath \XB\ -TaskName XB-MemberBenefits`.
2. `Get-ScheduledTask -TaskPath \XB\ -TaskName XB-MemberBenefits` shows `State` `Disabled`, not `Running`. If it shows `Running`, wait for the run to end (at most 10 minutes) and check again; **stop if it stays `Running`** and report.
3. Run the type move command and its read-back.
4. `Enable-ScheduledTask -TaskPath \XB\ -TaskName XB-MemberBenefits` after the type move read-back.

S1 is mirrored in the type move runbook (`member_type_move_runbook.md`, "Also pause the member benefits task").

## 7. VM steps (each its own owner OK; S1 before any type move command)

Where a row says to check out another commit in the clone: make a new pinned clone and re-point the task instead ([pinned clones](vm_pinned_clones_runbook.md)). A clone that a task runs from is never changed, and the old clone is the rollback.

| Step | What | Owner OK | Stop condition | Rollback |
|---|---|---|---|---|
| B0 | Clone at **the latest member core merge commit (B2 or later)** (it contains PR #300, PR #301, ledger v2 and slice B2; slice B2 changed no schema and no amount rule). A ledger made by older code is refused (`benefits_ledger_not_recognised`). Live config from `member_benefits.live.example.json`: replace its two placeholders (`store_gid`, `shop_domain`) with the qualified store's values (the single `QUALIFIED_CONNECTOR_STORES` entry in `directlocal/xb_directlocal.py`; as they stand, the placeholders are refused, `benefits_config_store_not_qualified`), and set `orders_start_utc` = the minute B1 starts; `check-config` (record `rule_fingerprint`); `init`. The state folder is made by `prepare-state-root` (as in NET step 10), never by hand. **A new start later** (after a change of the amount rule, or older code's ledger): never by this row but by NET, steps 2 and 10 to 14, with the **same** `orders_start_utc`. No migration code exists | "BENEFITS INSTALL" | `check-config` refuses | Delete the new state root (no other system touched) |
| B-update | **Only if slice B2 merged after B0 ran.** Disable the task (S1 pattern: `Disabled`, not `Running`); in the clone, `git fetch` and check out the B2 merge commit; `check-config`: `rule_fingerprint` **equals** the one recorded at B0; `status`: `rule_settings_match` true; one `observe` by hand: exit 0 or 3, no exit 2; re-enable. **No re-init, no new state folder** (B2 changed no schema and no amount rule) | "BENEFITS UPDATE B2" | The fingerprint differs, or any exit 2: stop, leave the task disabled, report | Check out `5c61c6f` again, re-enable |
| B1 | Install the task in **observe** mode: `install_member_benefits_task.ps1` dry run, then `-Register`. Run once by hand, check exit 0/3 and `digest`. **Record `orders_query_cost` of that first run and compare it with the calculated 862 (852 before INT-AUT268-009)** (section 9, "At B1"). **Record the run duration** of the first runs (the task logs in to AutoCount with the #155 sync's own user, up to `max_member_reads_per_run` times a run); any run over 8 minutes (the task's time limit is 10): tell the Controller. Use S1 before any type move command. Observe writes claim links (a wrong one is voided with `unlink`, section 4) | "BENEFITS SHADOW" | **Exit 2 on the first run, with any code** (section 9, "At B1"); later, exit 2 twice in a row; any `link_conflict` you cannot explain; **a `\XB\XB-MemberSync` run fails while a benefits run is active** | `Disable-ScheduledTask -TaskPath \XB\ -TaskName XB-MemberBenefits` |
| B2 | Review shadow counts for at least 7 days: `digest --hours 168` (`shadow.would_upgrade`, `would_extend`, receipts by state, `claim_needs_review`, `refund_unattributed`, `orders_read_incomplete`, `member_reads_capped`, the count `claim_hold_settled`: how often a held claim receipt was settled for good, and from slice B2 the alert `claim_hold_settled_unclear` and the counts `claim_reopen_deferred` and `below_threshold_payments_unread`), against Shopify's own order list (counts only). Check the open Shopify items of section 9. **Once in the week, force one capped read:** set `shopify_max_pages` to 1 for one observe run at a time when more than 5 orders changed since the last run, confirm the run alerts `orders_read_incomplete`, set it back, and confirm the next run counts `orders_read_resumed`, continues after the kept cursor and that the receipts match the admin list. **Gift card check (needed before B4):** find or make one order paid partly by gift card and run `digest`: `gift_cards.receipts_paid_by_gift_card` must count it. If it does not, read the gift card payment's name in `gift_cards.gateways_seen`, set `gift_card_gateways` to it (in lower case) and run `check-config`. After any change to `gift_card_gateways` or another amount setting, the receipts already recorded keep their old amount: make a new start (NET, below, from the counts of step 2 on). B4 needs every amount setting unchanged since the ledger was created. (The amount settings are `qualify_threshold_cents`, `amount_before_discounts`, `amount_include_tax`, `amount_exclude_shipping`, `amount_exclude_gift_cards`, `gift_card_gateways` and `amount_count_sale_items`.) The tool now refuses `observe` and `apply` with `benefits_rule_settings_changed` until the new start. Confirm the count after the first run of the new start. Without a new start the count would not move by itself: an order is read again only when it changes in Shopify, or while it is still inside the 15-minute overlap of the last complete read. If the name is shown as `other`, stop and tell the Controller. Record the result. **Also record for the Controller (shadow-week list):** (a) order move and customer merge: can staff move a paid order to another customer in the admin, does the order's `updatedAt` move when they do, and what does a customer merge do to the orders of the customer not kept; (b) the count of `payments_unreadable` receipts now that `transactionsCount` is checked; (c) whether any run failed with a Shopify 5xx on a heavy page; (d) the run durations; (e) whether another gateway (for example store credit) appears in `gateways_seen`: it counts as money unless it is named in `gift_card_gateways`; (f) after B3, one `claim-links` output (private mailbox only) | "BENEFITS SHADOW REVIEWED" | A `would_upgrade` you would not have upgraded by hand; a claim link you would not have made | Stay in observe; report to the Controller |
| B3 | One-off `index` (read only towards Shopify and AC2): first dry runs (`--max 200` until `index_member_complete` and `index_guest_complete`), then `--apply` to write claim links. **Only after the #268 L5/L6 batches are finished.** The index makes one AutoCount member read (one child session with the sync's own AutoCount user) per member examined, in a dry run and again with `--apply`: **record the duration of the first `--max 200` run** before going on. Use S1 before any type move command | "INDEX PASS" | `claim_needs_review` higher than expected; any `link_conflict`; **a `\XB\XB-MemberSync` run fails while an index run is active** | Claim links are append-only; void a wrong one with `unlink` (section 4) after the owner's OK, or stop the task and report |
| B4 | **Needs the net rule new start (NET, below) done and its shadow run read again (INT-AUT268-009), slice B1 in the clone (B0 does this) and the gift card check of B2 done** (one order paid partly by gift card counted in the digest), and `status` showing `rule_settings_match` true. After any change to `gift_card_gateways` or another amount setting, the receipts already recorded keep their old amount: make a new start (NET, below, from the counts of step 2 on). B4 needs every amount setting unchanged since the ledger was created; the tool now refuses `observe` and `apply` with `benefits_rule_settings_changed` until the new start. AC2 pilot: config `benefits_write_enabled` true, `max_upgrades_per_run` 3, `type_move_state_root` set (and kept in place); reinstall the task with `-Mode apply` (dry run first), and take `STOP` out of the state folder last. S1 before any type move command (from here `apply` also holds the type move lock). Check every `upgraded`/`extended` member in AC2 by hand (type, `ExpiryDate`) | "BENEFITS AC2 PILOT" | Any `write_held` (see "When a write is HELD"), `write_uncertain` not resolved to `DONE` by `resolve`, a member not as expected, or a sync run failing while a benefits run is active | Put `STOP` in the state folder and see it in `status`, or disable the task; set `benefits_write_enabled` false; a wrong member is corrected by hand in AC2 (the tool never downgrades) |
| B5 | Normal cap: `max_upgrades_per_run` up to the owner's figure (hard max 20) | "BENEFITS NORMAL CAP" | As B4 | Back to 3, or disable |
| XT-S3 | **XT till status slice S3, before the XT tools AutoCount switch (XT step S2-L4).** Disable the task; in the clone, `git fetch` and check out the S3 merge commit; add `"xt_status_config"` (the XT tools private config path; the task account must be able to read it) to the private config; `check-config` shows `upgrade_from` with the traveller type and the same `rule_fingerprint`; one `observe` by hand (the ledger is widened in place: `status` still opens it); re-enable. Then the XT tool's `status` shows `member_core_ready` true | "BENEFITS XT TYPE" | `check-config` refuses, or `observe` fails | **First, if the XT tool's `ac2_write_enabled` is on:** disable the XT task, run its `undo` for the open trip periods (or decide with the owner to leave them), and set `ac2_write_enabled` false. The old code settles a traveller's S$300 order `not_in_scope` for good, so no record may sit on the traveller type while it runs. Then check out the old commit and remove the setting (the old code runs on the widened ledger); the XT tool's `status` shows `member_core_ready` false from the old code's first run |

### LINKED. Move the member core to the version that counts every linked member (INT-AUT268-056)

Before the online discounts start. Owner OK word: "BENEFITS LINKED MEMBERS".

- **No new start.** No amount rule and no ledger table changes, so the `rule_fingerprint` stays the same and the state folder stays as it is. This step moves one tool. The rule that the five member tools move together ([pinned clones](vm_pinned_clones_runbook.md)) does not hold it up: no ledger that the other four read changes, so they stay where they are.
- **What the ledger does then:** orders that settled as `not_signed_up` stay settled ("Whose order counts", section 1, names the two exceptions). Orders still waiting (`pending_signup`, less than 48 hours old) are decided by the new rule, and so is every new order.

| Step | What | Read back | Undo |
|---|---|---|---|
| 1 | A new pinned clone at the chosen commit ([pinned clones](vm_pinned_clones_runbook.md), steps 1 to 3). Write down the clone the task runs from today | `Get-XbPinnedCloneProblem` prints nothing | Nothing uses it yet |
| 2 | In the live settings, after a dated copy: delete the line `same_day_signup_counts`, if it is there. The new version refuses it (`benefits_config_keys_invalid`); today's version and member removals read the file the same without it. Then `check-config` with both clones and the live settings; `status` with today's clone, keep the counts | Both `check-config` exit 0 with the **same `rule_fingerprint`**. `status`: `rule_settings_match` true, **`stop_file_present` true**, `held_writes` 0. Any other answer: stop and tell the Controller | Put the dated copy back |
| 3 | Switch `XB-MemberBenefits` off; it reads `Disabled`, not `Running`. Re-point it (pinned clones, steps 5 and 6); the owner may have to type the Windows password once | Only the script path and the folder change; `Done: ... Readback matches` | The line the re-point prints |
| 4 | One `observe` by hand with the new clone | Exit 0 or 3. `status`: `receipts.not_signed_up` not lower than in step 2, `writes` the same, `stop_file_present` still true | As step 3 |
| 5 | Switch the task on, only with `stop_file_present` true | The next run ends without a new refusal | Switch it off |

`STOP` stays in place: the first real upgrades are step B4, with its own owner OK. From then on a linked member's order is saved like a sign-up's, within the same cap.

**Undo:** put `STOP` in place if it is not, switch the task off, run the line of step 3, switch it on. Before B4 nothing was written to AutoCount. The older version reads the same ledger; it still decides the orders that are already `ready`, and settles later orders of customers without the sign-up mark as `not_signed_up` again.

### ONE LINK ANSWER. Move the member tools to the version where all of them read the links the same way

Before the online discounts start and before the email step (section 11) is switched on. Nothing here runs on merge. `STOP` stays in place throughout.

- **The version to move to:** the merge commit of the pull request "Member links: a pair staff took apart stays apart", or a later one. **Best the merge commit of "Weekly check of the members" or later:** from there `link_voids.sqlite3` is watched too, so one move also closes the last part below. Not the one before it (`6d98a112`), which reads the links the same way but still lacks three things:
  - XT till status finds no member by the mobile number that staff took this customer apart from: no receipt of that member counts, its type is not changed and no second record is made (`till_status:pair_taken_apart`, a count and a ref, no email).
  - The morning look decides nothing on a member list that turns out to be short.
  - A lost file with staff's answers stops all the tools (`missed_matches_missing`, `link_undos_missing`).
- **No new code for n8n** beside `linked_member_deleted` of step 1: the two refusals travel in the refusal field that the live alert already takes.
- **No new start.** No ledger version, amount rule or settings key changes. Two small tables are made in the sync's `missed_matches.sqlite3` when they are first needed. The sync's first run notes in its ledger which of the two answer files exist.
- **All five tools,** so that no tool reads a pair that is linked again in another way than the others. Until all five are moved nobody uses `link-pair --reason`.

| Step | What | Read back | Undo |
|---|---|---|---|
| 1 | n8n, server PC, **first**: dated backup of the live `Member Sync - Error Alert`, then import the updated `member_sync_error_alert.workflow.json` over it. An older one refuses the new notice | The live Code node lists `linked_member_deleted`; path, sub-workflow ID and active state as before | Re-import the backup, only before step 2 or while no `linked_member_deleted` line is open |
| 2 | One new pinned clone at the chosen commit, then each of the five tasks re-pointed and switched on again, one at a time ([pinned clones](vm_pinned_clones_runbook.md)); the sync's error alert runs from the same clone. Write down today's clones first. Move the sync first, with the look at its answer files before and after (below the table) | Each task's next run ends with no new refusal. The member core: `rule_fingerprint` as before, `stop_file_present` true, `writes` the same. The tags: an `observe` first; read every `would_untag` before its next `apply`. A customer whom staff unlinked earlier, while the sync still links the pair, shows there now: both tags come off, within the caps per run. XT till status: an `observe` first; read every `till_status:pair_taken_apart` ref. A traveller moved for such a pair goes back to `GUEST`, and the customer's trip tag comes off | Re-point the tasks back with the lines the re-point printed |
| 3 | The next morning: read the sync's first run after 05:00 | `match_everybody_done`. Instead `match_everybody_not_complete` with the count `match_everybody_stopped_by_match_everybody_list_short`: the member list was short, and the next run tries again. A member that is linked and was deleted is counted as `linked_member_deleted` and named in one email, after AutoCount was asked for its number; more than 20 is the alert `match_everybody_too_many_members_gone` and none is named | None needed: it writes nothing in AutoCount or Shopify and changes no link |
| 4 | Only when a pair was taken apart by mistake: "Link a pair again", section 4 | As there | `link-pair --undo` |

**The sync's answer files, before and after its move (step 2).** The first run on the new version notes the files that are there. One that was lost before that run is not noticed, and the pairs in it count as linked again. So:

1. **Before,** right after a sync run ended, from the sync's clone of today: `missed_matches.sqlite3` and `link_undos.sqlite3` are both in the sync's state folder. One is not there: stop, move nothing and tell the Controller.
2. Write down what these two print (no login, and they change no link or answer):

   ```powershell
   python directlocal\xb_member_sync.py status --config <sync config>
   python directlocal\xb_member_sync.py missed-matches --config <sync config>
   ```

   From `status`: `counts`, `link_undos` and `link_voids`. From `missed-matches`: `open_count`, `dismissed`, `closed_by_link` and `backlog` (not printed when there are none).
3. **After its first run** on the new version, look for both notes. This reads only, and must print `link_undos_file_made` and `missed_matches_file_made`, each with a time:

   ```powershell
   python -c "import sqlite3, sys, pathlib; c = sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri() + '?mode=ro', uri=True); print(c.execute('SELECT name, value FROM watermarks WHERE name LIKE ? ORDER BY name', ('%_file_made',)).fetchall())" "<sync state_root>\member_sync.sqlite3"
   ```

4. Run the two commands of point 2 again, from the new clone. The counts are the same, but for what that run itself did (a new sign-up, link or question). `undos`, `pair_relinks` and `dismissed` are never lower. Otherwise re-point the sync back, move no other tool and tell the Controller.

**The third file, `link_voids.sqlite3`.** From the merge commit of "Weekly check of the members" on it is watched like the two others: the sync's first run notes it (`link_voids_file_made`), and when it is gone after that, every member tool stops with `link_voids_missing` and one email. Without it a customer who should be upgraded could be left out without an alert. **All five tools are on that version before the first `void-import-link --apply` on the live sync, and before the S$300 online upgrade is switched on,** whichever comes first ([step W1](member_sync_phase1.md#the-weekly-check-of-the-members)). A tool that is still older reads a lost file as "nothing was taken away".

The note cannot tell of a file that was lost before it, or lost and made again. So look once, before that first run, from the sync's clone of today, at `voids` and `relinks` under `link_voids` in its `digest` (read only):

| `digest` prints | Means | Do |
|---|---|---|
| `link_voids`, both 0 | The file is there and holds nothing. Right when no `void-import-link --apply` was ever run. When one was, it was lost and made again | The records of the live steps show whether one was run. None: go on. One was: stop, put the file back from a backup, tell the Controller |
| `link_voids`, one or both above 0 | It holds links that were taken away or made again | The numbers are the ones in the records of the live steps: go on. Lower: stop, as above |
| No `link_voids` | The file is not there: never made, or lost | Go on only if it was never made, which means that `link-void-readers-ready --apply` was never run on the live sync. The records of the live steps show that, no command does. It was run, or nobody can tell: stop and tell the Controller |

**Going back after step 4:** a version from before this one holds the order of such a pair again (`claim_pair_unlinked`) and upgrades nobody for it. Nothing in the files has to be put back. An older version does not look at the note about the answer files, so it would again read a lost file as "no answers".

### NET. New start of the member core, with the move of all five member tools (INT-AUT268-009; before B4)

**Done 26 Dec 2026** (the last first run of step 14, XT till status, was on 27 Dec 2026 at 10:20). All five tools run from clones of `aa6c4ed`, and `STOP` is in the member core's new folder. The steps stay here for the next new start or move: "today's clone" and "today's version" mean the ones from before the sitting.

**Why a new start.** The S$300 is now what the customer pays after every discount (`AMOUNT_RULE_VERSION` 3). The ledger keeps the old rule's fingerprint, so the new code refuses `observe` and `apply` on it (`benefits_rule_settings_changed`), and member removals skips every revoke while the core ledger is an old one (count `member_core_rule_changed`). No amount measured before discounts can turn into an upgrade or a revoke. The member core has upgraded nobody, so nothing in AutoCount changes.

**Why all five in one sitting.** The tools read each other's files, and the undo mark (step O4 of the [sync runbook](member_sync_phase1.md)) may come only when all five run the new version. The five: `XB-MemberSync` (its alert wrapper runs from the same clone), `XB-MemberTags`, `XB-XtTillStatus`, `XB-MemberBenefits`, `XB-MemberRemovals`.

> **The pause file.** The task of the member core runs `apply`, with `benefits_write_enabled` true. Only the file `STOP` in its state folder holds it. A new start makes a new state folder, and that folder has no `STOP`: the next run would make up to `max_upgrades_per_run` upgrades. So `STOP` goes into the new folder **before** `init`, and is read back again before the task is switched on. It stays there after this sitting. Taking it away is a step of its own (B4), with its own owner OK, after the new counts were read.

Owner OK word: "BENEFITS NET RULE". The owner types the Windows password once for each of the five tasks. Run every command signed in as the tasks' own Windows account: the state folders, the token cache and the Shopify keys belong to it. `<new core clone>` is the member core's new clone, `<config>` its live settings file, `<state_root>` the folder named in it.

**Before the sitting** (the only live change is the settings line of step 3)

| Step | What | Read back | Undo |
|---|---|---|---|
| 1 | A new pinned clone for each of the five tasks at the chosen commit ([pinned clones](vm_pinned_clones_runbook.md), steps 1 to 3). Write down the clone each task runs from today: it is the way back, keep it | `Get-XbPinnedCloneProblem` prints nothing, five times | Nothing uses them yet |
| 2 | Counts of the member core with today's clone: `status` and `digest --hours 168`. Keep them for step 14 | `stop_file_present` true, `rule_settings_match` true, `writes` empty, `held_writes` 0, `claim_links_voided` 0. No `email_fill.json` and no `member_email_fills.sqlite3` in the state folder. `orders_start_utc` less than 60 days back. **Any other answer: stop and tell the Controller** (why: below) | None (read only) |
| 3 | Dated backup of the member core's settings, then **delete** the line `"amount_before_discounts": true,`. Do not set it to `false`: today's version would then refuse every run | `check-config` with today's clone prints the same `rule_fingerprint` as before the edit: for that version a missing line is the old rule. `check-config` with the new clone: exit 0, `amount_before_discounts` false; write down its new `rule_fingerprint` | Put the backup back, only while no task runs the new version: with the line in, the new member core refuses (`benefits_config_amount_before_discounts_unsupported`), and so does the new member removals, its expiry moves included (`removals_member_core_config_refused`) |
| 4 | `check-config` of the other four tools, each with its new clone and its live settings | Exit 0, four times. The sync's shows no `match_rule_enabled`. Member removals shows the same `rule_fingerprint` as with today's clone, so it needs no new start | None (read only) |
| 5 | Dry run of the re-point for all five (pinned clones, step 5) | Only the script path and the folder change. The member core's arguments still hold `apply` | Nothing changed |

Why step 2 stops: a voided claim link lives only in this ledger, and the new start would make that pair again. Each one must be voided again with its own owner OK (`unlink`, section 4) after step 11 and before B4 of the table above; the Controller plans that first. **A link that the index made** comes back only when the index runs again (below, "If B3 of the table above"), so it can be voided again only after that; until then there is no link to void. The same goes for an open, held or finished write and for the emails this tool wrote: a new folder knows nothing of them. Orders older than 60 days cannot be read again.

**The sitting.** Start at :25 of an odd hour: the tags task runs at :11 of even hours, XT till status at :20, member removals at :40, the sync at :00, :15, :30 and :45, the member core 7 minutes after it. Re-point = pinned clones step 6, with the owner's password; it prints the line that puts the task back.

| Step | What | Read back | Undo |
|---|---|---|---|
| 6 | Switch off `XB-MemberRemovals`, `XB-MemberBenefits` and `XB-MemberTags`. The member core and the tags task stay off until step 12, member removals until step 13 | All three `State` `Disabled`, not `Running`. Then, of the member core with today's clone, `status` and `claim-links`: write down `claim_links` and every `member_no_masked` of the list for step 12 | Switch them on again |
| 7 | Re-point `XB-XtTillStatus` and `XB-MemberTags` | `Done: ... Readback matches`, twice; the tags task is still `Disabled` | The printed line |
| 8 | Re-point `XB-MemberSync`, right after a run ended | As step 7. The next run ends `completed` or `completed_with_alerts`, no new refusal | The printed line |
| 9 | Re-point `XB-MemberBenefits` | As step 7, and the task is still `Disabled` | The printed line |
| 10 | The new state folder, commands below: old folder aside, new folder, `STOP`, read `STOP` back, `init` | `Test-Path` prints `True` before `init` runs. `init` prints `initialised` (`existing` means the old folder is still there: stop). `status`: **`stop_file_present` true**, `rule_settings_match` true, `receipts` empty | "Undo of the sitting", point 2 |
| 11 | `observe` by hand, again and again until the last one has no alert `orders_read_incomplete`. One run reads at most `shopify_max_pages` x 5 orders (100), so a few weeks of orders take more than one. Only `observe` counts `would_upgrade`; the task's own runs do not | Each run exit 0 or 3. Then `status`: `watermark_set` true, `writes` empty, `stop_file_present` true | As step 10 |
| 12 | Read `status` again. Switch `XB-MemberBenefits` on, **only when it says `stop_file_present` true**, and `XB-MemberTags`, only when `claim-links` shows every `member_no_masked` of step 6 again, each at least as often as there. The number of links alone is not enough: one can be gone and another new. Do not compare `ref`: it differs between the two folders. One is missing: leave the tags task off and tell the Controller | The member core's next run ends without a refusal. `status`: `writes` still empty. Do not wait here for the next tags run, up to two hours away: step 14 watches it | Switch them off |
| 13 | Re-point `XB-MemberRemovals`, one run of its status wrapper by hand (the task's exact action), then switch it on | As step 7; the run ends 0 or 3; its `digest` counts no `member_core_rule_changed` in runs from now on | The printed line |
| 14 | Compare with step 2: `digest --hours 168` of the member core. Then watch the next run of each of the five | `receipts` in total equal to the orders of the period; `below_threshold` the same or higher; `receipts.ready` of `status` not higher than `ready`, `waiting_member`, `pending_signup` and `held` together in step 2, new orders apart (a held receipt can turn `ready` in the new start, for example after staff corrected the name; do not compare `would_upgrade` or `would_extend`: step 2 has no count of them, see step 11); `gift_cards.receipts_paid_by_gift_card` the same. Each `discounts_unreconciled` order: tell the Controller (order ref only; section 9). No task has a new refusal | None (read only) |

Step 10, one line at a time, in the new clone's folder. The folder must be made by `prepare-state-root`: one made by hand is refused (`state_root_acl_inherited`).

```powershell
Rename-Item -LiteralPath "<state_root>" -NewName "<folder name>-before-net-<YYYYMMDD>"
python directlocal\xb_directlocal.py --state-root "<state_root>" prepare-state-root
New-Item -ItemType File -Path "<state_root>\STOP"
Test-Path -LiteralPath "<state_root>\STOP"
python directlocal\xb_member_benefits.py init --config "<config>"
python directlocal\xb_member_benefits.py status --config "<config>"
```

- **`Rename-Item` is refused:** another tool is just reading the folder. Wait a minute and run it again.
- **Expected from XT till status in this gap only:** from the rename until `init`, a run fails with `links_unreadable`. From `init` until the first `observe`, it holds its AutoCount moves (`member_core_not_ready`). Both write nothing to AutoCount and are no reason to stop; the next run after that `observe` is right again. So do step 10 and step 11 back to back.
- **Why the tags task waits for step 12:** until step 11 is done, the new folder does not know every claim link. With `remove_unbased_tags_enabled` on, a tags run would take the member tag, and so the discount, off a customer who is linked only by such a claim.
- **The old folder** is never deleted: it is the evidence and the way back.
- **If B3 of the table above (the index) ran before,** run it again after step 11 and before step 12 (dry runs, then `--apply`): it brings its claim links back.

**Only now the undo mark:** step O4 of the sync runbook, when each of the five tasks shows its new clone and has ended a run on it with no new refusal. After O4 no member tool goes back to its version from before this sitting: the old member core and member removals still act on a link that was undone. So this whole sitting can be undone only before O4.

**Stop the sitting** when `STOP` does not read back, `init` refuses or says `existing`, an `observe` ends with exit 2, a re-point says `Readback differs`, or a task refuses in a new way. Leave every task off that is off, and report.

**Undo of the sitting** (before O4; nothing in AutoCount or Shopify was touched):

1. Switch off `XB-MemberRemovals` and `XB-MemberBenefits`; both read `Disabled`.
2. Member core: rename the new state folder to `<folder name>-net-undone-<YYYYMMDD>`, rename the `-before-net-` folder back, and run the re-point line of step 9. `status` with the old clone: `stop_file_present` true (the old `STOP` came back with its folder) and `rule_settings_match` true. The settings line of step 3 may stay deleted.
3. Member removals: the re-point line of step 13, if step 13 ran.
4. The other three: their re-point lines. Each line asks for the password once.
5. Switch member removals, the tags task and the member core on again, the member core only with `stop_file_present` true.

`resolve` runs only after the writer deadline (`write_deadline_seconds` + grace); before that it holds with `writer_may_be_live`.

**Did-it-run file for the daily health check.** Add `-StatusDir "<Drive status folder>"` to `install_member_benefits_task.ps1` and the task runs `directlocal\xb_task_run_status.py member_core --mode <mode>` instead: the same tool, config, mode and exit code, and after every run a codes-only `last_run_status.json` (job, finish time, mode, result, exit code, one closed code; no member or traveller data) in that folder. The folder must exist and may not be a drive root or inside a `state_root` of the config. Without `-StatusDir` the dry run says the health check cannot see the task. An installed `\XB\XB-MemberBenefits` is moved over at daily health step HG3b; then step HG4 switches its health row on ([daily health check](../daily_health_check.md)).

## 8. What staff still do by hand

- Key a counter customer as `MEMBER` (POS creates only `MEMBER`, owner 10 Nov 2026), with an `ExpiryDate` 2 years out.
- Upgrade a `GUEST` to `MEMBER` in store after a S$300 receipt (and set the `ExpiryDate`). A `MEMBER` made by staff is never undone by the tool.
- The in-store rule, one line for the staff briefing: "S$300 means what the customer keeps and pays for with money, after all discounts. Selling a gift card counts. The part of a bill paid **with** a gift card does not count. If an exchange within 7 days takes the bill below S$300, change the member back to GUEST."
- Check the alerts from the digest:
  - `claim_needs_review`: the customer and the AC2 member could not be linked safely (name mismatch, more than one customer on the phone, both MemberNo forms, a link conflict, or a pair somebody took apart, by `unlink` here or in the sync by an undo or NOT SAME: `claim_pair_unlinked`). The receipt is held and is **not** re-checked. When a pair was taken apart by mistake, tell the Controller: it can be linked again (section 4).
  - `unlinked_with_applied`: a claim link was voided after its receipt was upgraded; check that member in AutoCount by hand.
  - A receipt held with `held_write_released`: its `HELD` write was released as not intended; upgrade that member by hand if still due.
  - **No alert:** an order of S$300 or more whose customer was linked only after the 48 hours, or that settled before the version of "LINKED" (section 7) ran, stays `not_signed_up`. If such a customer asks, staff upgrade by hand.
  - `qualified_member_no_phone`: a signed-up customer with a S$300 order has no phone, so the sync never creates their member.
  - `qualified_member_missing`: no AC2 member 48 hours after a qualifying order.
  - `refund_unattributed`: the order was refunded by money (not by returned units) before any upgrade; the receipt is held and never decided by the tool.
  - `member_inactive`: the linked member is inactive.
  - `member_no_unsupported` (slice NF2): the order's linked member has a MemberNo the AutoCount child refuses (outside the tool's MemberNo pattern: a leading space, a `+` number, an email as the MemberNo, and so on). The tool never reads or writes that member; the receipt is held (`member_no_unsupported`) and is **not** re-checked. **Staff extend these members by hand from the digest:** the alert's `o-` ref names the order (no MemberNo is shown, not even masked). On the VM console, `held --code member_no_unsupported` (section 4) lists every such receipt with its `o-` ref, the order's day and Shopify admin link, and the full MemberNo (screen only: never copy it into email, chat or an issue). It lists all of them, so a missed day's email hides none. Upgrade a `GUEST` to `MEMBER` with `ExpiryDate` = order date + 2 years. Extend a `MEMBER` to that date **only when the membership was not valid on the order date** (its end date is before that day, blank or a placeholder before 2020); a membership still valid on that day, its last day included, stays as it is. **Re-check the order just before the hand change** (open its admin link: still paid, not cancelled, not refunded, still S$300 or more): the tool never looks at this order again, so a refund after the hand change raises no `refund_on_basis` alert (that alert is for `applied` receipts only). The daily member email shows it as a member core alert (`WARN`, `alerts`).
  - `renewal_leap_day`: an order on 29 Feb of a member whose membership ended on 28 Feb. The receipt is held, because the tool cannot tell the two days apart when it writes. Staff renew that member by hand: `ExpiryDate` = 28 Feb two years after the order.
  - `orders_read_incomplete` and `member_reads_capped` need no staff action on their own (the tool carries on next run); tell the Controller if they repeat for more than a day.
- **Upgrade by hand after fixing a claim hold.** A held claim receipt re-opens only when the #155 sync links the customer or a claim link appears. When staff fix the cause themselves (correct the name, remove a duplicate customer, correct the member's type, key a member for a customer with no phone), the tool does not notice: the one-off index has already passed that member. Staff then upgrade that member to `MEMBER` by hand in AutoCount with `ExpiryDate` = order date + 2 years, after checking the order is still paid and not refunded. The same applies to a `refund_unattributed` hold the owner decides to honour.

## 9. Shopify API (verified against shopify.dev, Admin GraphQL `2026-10`, 10 Nov 2026; the transaction fields and the query cost 11 Nov 2026; `transactionsCount`, `Count`, `CountPrecision` and `OrderTransactionKind` 12 Nov 2026)

Pinned `api_version`: **`2026-10`**. Queries are pinned in the module (`ORDERS_QUERY`, `CUSTOMER_QUERY`, `PHONE_LOOKUP_QUERY`, plus the #155 session check); nothing else can be sent.

| Object | Fields relied on |
|---|---|
| `orders` query | `first`, `after` (also kept across runs when a read ends at the page cap), `pageInfo { hasNextPage endCursor }`, `sortKey: UPDATED_AT`, `query: "updated_at:>='<UTC>'"`; page size 5 orders, each with up to 20 line items, 3 shipping lines and 10 transactions (see "Query cost" below); `read_orders` sees orders created in the last 60 days |
| `Order` | `id`, `createdAt` (the order date; never changes), `updatedAt` (watermark), `cancelledAt`, `test`, `displayFinancialStatus` (`PAID`, `PARTIALLY_REFUNDED`, `REFUNDED` count; `PENDING`, `AUTHORIZED`, `PARTIALLY_PAID`, `VOIDED`, `EXPIRED` do not), `taxesIncluded`, `currencyCode`, `totalRefundedSet`, `subtotalPriceSet` (INT-AUT268-009, page `objects/Order` 2026-10: the sum of the line item prices after discounts and before returns, incl. tax when `taxesIncluded`; may be null, then the order is `discounts_unreconciled`), `customer` (null when the order has no customer), `lineItems`, `shippingLines`, `transactions(first: 10)` (a plain list `[OrderTransaction!]!`, not a connection: no cursor and no `pageInfo`; `first` cuts the list to that size, so a list of 10 is treated as cut short), `transactionsCount` (type `Count`, may be null, no arguments: "The number of transactions associated with the order"; the list counts as complete only when it is `EXACT` and equal to the transactions listed). Covered by `read_orders`; no gift card scope is needed |
| `Count` / `CountPrecision` | `count` (`Int!`), `precision` (`CountPrecision!`). `CountPrecision` has two values (pages `objects/Count` and `enums/CountPrecision`, 2026-10): `EXACT` ("The count is exactly the value", with the note that a write may not be reflected at once) and `AT_LEAST` ("A limit was imposed and reached"). Only `EXACT` is taken |
| `OrderTransaction` | `gateway` (`String`, may be null; compared trimmed and in lower case), `kind` (`OrderTransactionKind`, eight values on page `enums/OrderTransactionKind` 2026-10: `SALE` and `CAPTURE` count; `AUTHORIZATION`, `CHANGE`, `EMV_AUTHORIZATION`, `REFUND`, `SUGGESTED_REFUND`, `VOID` do not; any other kind on a gift card gateway makes the order `payments_unreadable`), `status` (`SUCCESS` counts; `FAILURE` and `ERROR` are ignored; `PENDING`, `AWAITING_RESPONSE`, `UNKNOWN` make the order `payments_unreadable`), `amountSet` (`MoneyBag`). No field says "gift card": the gateway name is the only marker |
| `LineItem` | `id`, `quantity` (incl. refunded and removed units), `currentQuantity` (excl. them), `isGiftCard`, `originalUnitPriceSet` (before discounts), `discountAllocations.allocatedAmountSet` (`[DiscountAllocation!]!`, a plain list with no arguments: it cannot be cut to a size; page `objects/LineItem` 2026-10: the discounts allocated to the line, incl. those of refunded and removed units; an order-level discount is allocated onto the lines too: `DiscountApplicationTargetSelection.ALL` "is allocated onto all the lines", and `DiscountAllocation` is the final amount applied to each line. Not used: `discountedTotalSet`, `discountedUnitPriceSet` and `totalDiscountSet`, which leave order-level discounts out, and `discountedUnitPriceAfterAllDiscountsSet`, which is approximate) |
| `ShippingLine` | `originalPriceSet` (only with `amount_exclude_shipping` false) |
| `Customer` | `id`, `createdAt`, `tags`, `firstName`, `lastName`, `defaultPhoneNumber.phoneNumber`, `metafield(namespace: "membership", key: "start_date").createdAt` |
| `customers` query | `query: "phone:+<digits>"`, `first: 5`, `pageInfo.hasNextPage` (candidate list only; every node is re-checked with the #155 phone rule; more than one page of candidates is a review) |
| `MoneyBag` | `shopMoney { amount currencyCode }`; any currency other than SGD makes the order `amount_unverifiable` |

Not verifiable from the docs (check in the first shadow week): whether `updated_at:>=` behaves as documented for the orders search (use the `Shopify-Search-Query-Debug: 1` header once if counts look off); how a `+65` phone is stored for the `phone:` search; which customer fields count as protected customer data for this app; **the `gateway` value of a gift card payment** (no shopify.dev page states it; `gift_card` is the default of `gift_card_gateways` and is proven by the B2 gift card check); **whether the replacement items of an exchange become order lines** (if they do not, the tool under-counts, which is the safe side, and staff upgrade by hand); the order in which `transactions` are returned; **how `subtotalPriceSet` reads after an order edit that adds a line or a discount or removes units, whether it holds gift card purchase lines (both forms are accepted), and whether a tip is a line outside it** (INT-AUT268-009: shopify.dev states none of these; a mismatch is `discounts_unreconciled`, the safe side, so count those receipts in the NET after-read and the shadow week, and tell the Controller if any appear); whether a heavy page of orders can fail with a Shopify 5xx (recorded in the shadow week); and how Shopify really costs `ORDERS_QUERY` (the rate limits page gives no rule for nested objects or for a plain list such as `transactions`), which the first B1 run measures (next section).

### Query cost of `ORDERS_QUERY` (calculated 11 Nov 2026; compare with the measured figure at B1)

From shopify.dev (the GraphQL Admin API rate limits page, which carries no version marker; read 11 Nov 2026): a scalar or an enum costs 0 points and an object 1; a connection is "sized by `first` and `last`"; a single query may not cost more than 1,000 points, and that limit is applied to the requested cost before the query runs; the response carries the cost under `extensions.cost` (`requestedQueryCost`, `actualQueryCost`, `throttleStatus`) with no special header (the request header `Shopify-GraphQL-Cost-Debug=1` only adds a field-by-field breakdown). **Not stated there:** whether nested objects are multiplied down a connection, how a plain list is costed, and what the answer to a refused query looks like.

So the page sizes are set for the **strict reading**: every selected object is counted once for each row of every connection and list above it; a connection is its own object, plus its `pageInfo`, plus `first` rows; a plain list with `first` is `first` rows. `LineItem.discountAllocations` takes no size argument (shopify.dev, `LineItem`), so it has no size to count and is taken as one row.

| Line | Selection | Points |
|---|---|---|
| 1 | One line item: `LineItem` 1 + `originalUnitPriceSet` 2 (`MoneyBag` + `MoneyV2`) + `discountAllocations` 3 (`DiscountAllocation` 1 + `allocatedAmountSet` 2) | 6 |
| 2 | `lineItems(first: 20)`: the connection 1 + `pageInfo` 1 + 20 x line 1 | 122 |
| 3 | One shipping line: `ShippingLine` 1 + `originalPriceSet` 2 | 3 |
| 4 | `shippingLines(first: 3)`: the connection 1 + `pageInfo` 1 + 3 x line 3 | 11 |
| 5 | One transaction: `OrderTransaction` 1 + `amountSet` 2 | 3 |
| 6 | `transactions(first: 10)`: 10 x line 5 (a plain list: no connection object, no `pageInfo`) | 30 |
| 7 | `totalRefundedSet`: `MoneyBag` 1 + `MoneyV2` 1 | 2 |
| 8 | `customer`: `Customer` 1 + `defaultPhoneNumber` 1 + `metafield` 1 | 3 |
| 8a | `transactionsCount`: one `Count` object (its `count` and `precision` are scalars, 0 each); slice B1 | 1 |
| 8b | `subtotalPriceSet`: `MoneyBag` 1 + `MoneyV2` 1; INT-AUT268-009 | 2 |
| 9 | One order: `Order` 1 + lines 2, 4, 6, 7, 8, 8a and 8b | 172 |
| 10 | `orders(first: 5)`: the connection 1 + `pageInfo` 1 + 5 x line 9 | **862** |

As one sum: 2 + orders x (13 + 6 x line items + 3 x shipping lines + 3 x transactions) = 2 + 5 x (13 + 120 + 9 + 30) = **862**, under this tool's own ceiling of 900 (847 before slice B1 added `transactionsCount`, 852 before INT-AUT268-009 added `subtotalPriceSet`). With the sizes before slice A2 (10 orders, 50 line items, 5 shipping lines, 25 transactions) and no `transactionsCount`, the same sum is 2 + 10 x 400 = 4,002. The sizes and the total are pinned by `OrdersQueryCostTests`, which works the sum out from the query text: after any change to a page size or to the query, work the figure out again and update this table.

What the sizes mean for an order (an order is never decided on part of its rows):

- **More than 20 line items** (rows, not units): `amount_unverifiable` with code `currency_or_lines` and the alert `order_amount_unverifiable`; a person decides it (before: more than 50).
- **10 or more transactions**, or a `transactionsCount` that does not prove the list complete: `amount_unverifiable` with code `payments_unreadable` and the same alert (before: 25 or more).
- **More than 3 shipping lines**: matters only with `amount_exclude_shipping` false (before: more than 5).

Reach of one run: 5 orders a page x `shopify_max_pages` 20 (the new default) = 100 orders, as before (10 x 10). At the hard maximum of 40 pages it is 200 orders (400 before). A read that ends at the page cap still keeps the cursor and carries on next run. Between pages the client waits until Shopify's bucket holds the last query's requested cost again (at most 90 seconds of waiting in one run; past that the read fails with `shopify_retry_budget_exhausted` and nothing moves), so a run of many pages can take longer than before: B1 records the duration. If `shopify_retry_budget_exhausted` repeats, lower `shopify_max_pages` (never raise it) and tell the Controller. Do not set it above 20 without a Controller decision.

**At B1, compare the measured figure.** Every `observe` and `apply` run prints `orders_query_cost` and keeps it in the run's stored summary: the largest `requestedQueryCost` Shopify reported for a page of the orders read, as a whole number of points, or `null` when Shopify reported none. Record it on the first run.

- At or under 862 (852 on a run before INT-AUT268-009): the calculation holds (a lower figure means Shopify counts less than the strict reading).
- Over 862, or `null`: the read worked, but tell the Controller before B2 (the one-row count for `discountAllocations` is the first thing to look at).
- **The first run exits 2, with any code: stop.** A query that Shopify refuses ends with `shopify_graphql_error`, or with `shopify_retry_budget_exhausted` or `shopify_query_cost_exceeds_bucket` when Shopify codes the refusal `THROTTLED`, or with `shopify_access_denied`. In every case nothing is read, recorded or moved, and the tool cannot show the figure of a refused query. Tell the Controller the code; the page sizes are constants in the module and are changed in a code round, never on the VM.

Open check for the shadow week, not a Shopify docs question: does the #155 sign-up intake ever take the `member-mg` tag off a customer, or delete and re-create the `membership.start_date` metafield (re-registration, renewal)? The tool reads both as the sign-up marker, and a claim-held receipt whose customer loses the marker for a while is settled for good (`claim_hold_settled`, with the alert `claim_hold_settled_unclear` from slice B2). If it happens, tell the Controller before B4.

## 10. Closure rows (G0 design 3.4) in this round

| Row | Test (`tests/test_member_benefits.py` unless noted) |
|---|---|
| Q1 (no tag step) | `ClosureRowTests.test_q01_linked_guest_with_a_300_order_becomes_member_with_expiry` |
| Q2 | `test_q02_299_99_is_below_threshold_with_no_read` |
| Q3 (INT-AUT268-009: net) | `test_q03_300_before_discounts_does_not_qualify_when_less_was_paid`, `NetAmountTests.*` |
| Q4 | `test_q04_shipping_never_counts` |
| Q5 | `test_q05_cancelled_test_and_unpaid_orders_are_not_receipts_that_count` |
| Q6 | `test_q06_signed_up_customer_without_an_ac2_member_waits_then_applies` |
| Q7 | `test_q07_a_customer_who_never_signed_up_gets_nothing`, `test_q07_sign_up_seen_on_a_later_run_moves_the_receipt_on`, `LinkedMemberTests.test_a_sign_up_the_next_morning_counts`, `LinkedMemberTests.test_a_sign_up_counts_until_exactly_48_hours_after_the_order` |
| INT-AUT268-056 and -058 (every linked member counts; a sign-up in the 48 hours after the order counts) | `LinkedMemberTests.*`, on a real sync ledger: imported, matched, signed up and claim-linked accounts; a guest with a record and somebody new who sign up the next morning; a valid and an expired member; a voided, undone or conflicting link; a pair taken apart in one ledger and linked again by hand, also one that `unlink` took apart here by mistake; a sign-up and a link inside and outside the 48 hours; an old order read again; a refund before and after |
| Q8 (INT-AUT268-011: a valid membership is not extended) | `test_q08_a_member_still_valid_on_the_order_day_is_never_extended`, `test_q08b_a_leap_day_order_after_a_28_february_end_date_is_held_for_a_person`, `test_q08c_the_placeholder_floor_is_the_removals_and_tags_one`; PS: `test_extend_moves_only_the_expiry_later`, `test_boundary_refuses_every_move_but_upgrade_or_extend_before_any_session` |
| Q9 (record, no change) | `test_q09_refund_leaving_the_basis_at_300_is_recorded_only` |
| Q12 (record and alert, no change) | `test_q10_q12_refund_taking_the_basis_below_300_alerts_once_and_changes_nothing` |
| Q13 (record and alert, no change) | `test_q13_a_refund_read_after_60_days_alerts_as_late` |
| Q17 | `test_q17_staff_made_member_with_a_blank_expiry_gets_the_receipt_expiry` |
| Q18 | `test_q18_staff_edit_between_read_and_save_skips_and_retries_next_run`; PS: `BenefitsBridgeTests.test_pre_check_skips_are_proven_not_written` |
| Q19 | `test_q19_default_and_other_types_are_counted_and_never_written`; PS: `test_pre_check_skips_are_proven_not_written`, `test_boundary_refuses_every_move_but_upgrade_or_extend_before_any_session` |
| Q20 | `test_q20_uncertain_is_never_re_sent_and_resolves_by_read_back`, `test_q20_uncertain_that_never_saved_resolves_not_written_then_retries_on_a_fresh_read`, `test_q20_a_crash_inside_the_save_call_is_uncertain`; PS: `test_python_client_round_trip_and_kill_after_save_resolves_by_read_back` |
| Q21 | `test_q21_read_back_with_another_field_changed_stops_and_latches`; PS: `test_read_back_mismatch_is_held_by_column_name_only` |
| Q22 | `test_q22_a_shopify_error_moves_nothing`; `ShopifyClientTests.test_pages_are_bounded_and_429_backs_off`, `test_a_malformed_order_fails_the_read` |
| Q24 | `test_q24_the_same_order_read_again_is_a_no_op`, `test_q24_the_watermark_overlaps_and_starts_at_the_configured_start` |
| Q25 (links only) | `test_q25_a_customer_mapped_to_two_members_blocks_the_write`, `test_q25_a_member_mapped_to_two_customers_blocks_the_write` |
| Q26 (links only) | `test_q26_existing_member_signing_up_with_the_same_mobile_is_claim_linked`, `test_q26_the_eight_digit_member_no_form_also_claims`, `IndexTests.*` |
| Q27 | `test_q27_name_mismatch_or_shared_phone_is_reviewed_once_and_never_linked`, `test_q27_both_member_no_forms_present_is_reviewed` |
| Q33 | `test_q33_switch_off_reports_would_counts_and_writes_nothing`, `test_q33_cap_reached_and_stop_file` |
| Q34 | `test_q34_scope_check_fails_before_any_order_read`, `test_q34_an_autocount_guard_failure_refuses_with_nothing_written`; `ShopifyClientTests.test_scopes_must_be_exactly_read_orders_and_read_customers`; PS: `GuardTests.*`, `RealEntryOfflineTests.*` |
| Q35 | `test_q35_a_second_run_is_refused_by_the_lock`, `TypeMoveLockTests.test_apply_and_the_type_move_never_hold_the_lock_together` |

Fix round 1 (G2 at `ceae854`), `G2FixRound1Tests` unless noted: B1 refunds by money (`test_b1_r1_...`, `test_b1_a_partial_refund_by_money_before_the_decision_is_held`, `test_b1_r1b_...`, `test_b1_a_unit_refund_still_behaves_as_before`); B2 claim outcomes and back-off (`test_b2_r4_...`, `test_b2_a_held_claim_review_reopens_when_a_link_appears`, `test_b2_member_out_of_scope_and_no_phone_settle`, `test_b2_waiting_member_rechecks_back_off_until_a_link_appears`); B3 read resume (`test_b3_r5_...`, `test_b3_a_failed_resume_moves_nothing_and_restarts_from_the_watermark`, `ShopifyClientTests.test_b3_a_read_at_the_page_cap_keeps_the_cursor`); B4 (`test_b4_g16_...`, `test_b4_g17_...`, `CliTests.test_b4_g35_...`; PS `test_b4_s04_...`, `test_b4_s08_s09_...`, `test_b4_s10_...`); LATER 1 (`ClosureRowTests.test_q20_one_write_per_receipt_even_after_a_crash_before_the_receipt_update`), LATER 2 (`IndexTests.test_later2_...`), LATER 6 (`test_later6_...`, `ShopifyClientTests.test_later6_...`), LATER 8 (`test_later8_g09_...`, `test_later8_g28_...`, `SyncLedgerReadOnlyTests.test_later8_g29_...`).

Fix round 2 (G2 recheck at `86b42c1`), `G2FixRound2Tests` unless noted: B5 a held claim receipt is looked at again (`test_b5_r6a_...`, `test_b5_r6b_...`, `test_b5_r6c_...`, `test_b5_r6d_...`, `test_b5_a_claim_hold_whose_order_still_qualifies_re_opens_as_before`, `test_b5_the_re_open_rests_on_the_order_as_last_read`); B6 never twice with an open or held write (`test_b6_observe_with_an_uncertain_write_...`, `test_b6_observe_with_a_held_write_...`) and privacy at the re-open, repair and index review (`CliTests.test_b6_re_open_repair_and_index_review_carry_keyed_refs_only`); `resolve` with a receipt held in between (`test_later1_...`); repair before classifying (`test_later2_r2b_...`); the receipts trigger (`test_later3_...`); re-open and end of wait by a claim link (`test_later9_d12_...`), `ready` before `waiting_member` (`test_later9_d25_...`), truncated phone search on the index path (`IndexTests.test_later9_d45_...`).

Fix round 3 (G2 recheck at `eb1fc8b`), `G2FixRound3Tests`: B8 an order that left the receipt's customer (`test_b8_p06_...`, `test_b8_p06d_...`, `test_b8_an_order_whose_customer_was_removed_...`, `test_b8_an_order_moved_and_refunded_by_money_settles_silently`); B7 the privacy check runs after every test (`Base.tearDown`: keyed refs and masked MemberNos only in every stored run summary and every CLI output); test gaps `test_e07b_...`, `test_e26_...`, `test_e09_e10_e11_...`, `test_e13_...`, `test_e15_...`, `test_e23_...`, `test_e32_p03_...`.

Slice A (gift card rule, 11 Nov 2026), `GiftCardRuleTests`: the worked examples (`test_worked_examples_of_the_design`), the rule table (`test_gift_card_amount_table`), payments that cannot be read (`test_payments_that_cannot_be_read_...`, `test_a_malformed_transaction_list_fails_the_read`), the query and the unchanged scopes (`test_the_orders_query_reads_the_transactions_...`), the settings (`test_gift_card_settings`), the first decision (`test_the_first_decision_uses_the_rule`, `test_unreadable_payments_hold_the_order_with_the_existing_alert`), a held claim receipt (`test_a_held_claim_receipt_whose_order_becomes_gift_card_paid_settles_for_good`, `test_a_held_claim_receipt_with_a_gift_card_payment_that_still_qualifies_re_opens`), after the upgrade (`test_an_applied_receipt_is_not_alerted_for_a_gift_card_payment_that_was_already_there`), the digest (`test_the_digest_counts_gift_card_receipts_and_shows_gateway_names_as_code_words_only`, and the gateway-name check in `Base.tearDown`). The three tests left open by the last review (B9), `B9Tests`: the four held verdicts through the engine (`test_b9_the_four_held_verdicts_in_apply`, `..._in_observe`), the end of the sign-up wait when the orders are not read again (`test_b9_the_sign_up_wait_ends_...`), the `HELD` alert of `resolve` (`test_b9_resolve_reports_a_held_write_by_its_code_only`).

Slice A2 (query cost, 11 Nov 2026), `OrdersQueryCostTests`: the page sizes and the strict cost worked out from the query text (`test_the_page_sizes_and_the_strict_cost_of_the_orders_query_are_pinned`), the reach of one run (`test_one_run_still_reaches_as_many_orders_as_before`), the row limits (`test_an_order_with_more_rows_than_a_page_is_held_for_a_person`), the measured cost (`test_whole_points`, `test_the_client_keeps_the_requested_cost_of_the_orders_read_only`, `test_the_run_output_and_the_stored_summary_carry_the_cost_as_a_whole_number`, `test_the_engine_takes_a_whole_number_only_and_the_index_reports_no_cost`, and the whole-number check in `Base.tearDown`), a refused query (`test_a_query_refused_for_its_cost_moves_nothing_and_ends_with_one_code`), and the test gaps of the PR #300 review (`test_p43_p52_a_decided_receipt_read_again_with_unreadable_payments_keeps_its_amounts`; a string in place of the gateway list in `GiftCardRuleTests.test_gift_card_settings`). The check after every test (`Base.tearDown`) also requires every count key, alert code, ref code and `stopped` text to be a code word with no run of four or more digits (`OutputShapeRuleTests.test_the_check_after_every_test_takes_code_words_only`). The one exception is the computed tail of a generic bridge failure code (`bridge_read_failed:<shape>:x<exit code, 8 hex characters>:l<lines>`), tied to the real `bridge_failure_code` function by `test_the_generic_bridge_failure_code_is_the_one_exception` and `test_a_generic_bridge_failure_in_a_run_passes_the_check`. The two CLI privacy tests that failed by chance about once in 75 runs now use fake order and customer numbers of 16 digits (`order_number`, `customer_number`).

The ledger schema gained two receipt columns in place (`gift_card_cents`, `payment_gateways`) with `SCHEMA_VERSION` still 1, because no ledger exists anywhere yet (B0 has not run). From B0 on, a schema change needs a version step.

Slice B1 (unlink round, 12 Nov 2026), before B0:

- Tests first on main's tool (`OutputShapeRuleTests`, `RealOutputsReachTheCheckTests`): the check after every test reads the digest's count keys, a `resolve` alert code and an index run's `stopped` text with bad cases (B11); its patterns end with `\Z`; `counts` is an object of whole numbers; a refused output's `code` is a code word; each output has exactly its command's top-level keys; a real digest with an alert and its ref filter, and a real index run that stops (B12, H07).
- Ledger v2 (`LedgerV2Tests`): `SCHEMA_VERSION` 2 in place, no migration; a ledger made by older code is refused by every command; `meta.rule_fingerprint`; `claim_links.link_id` with the two insert triggers (`claim_link_conflict`, `claim_pair_unlinked`); `claim_unlinks` and the view `active_claim_links` read by every reader; `write_releases` (HELD only); a held claim receipt settles only to `order_no_longer_qualifies`, `refund_unattributed` or `order_past_read_window`; `recursive_triggers` on, so `INSERT OR REPLACE` is refused on every append-only table.
- Amount reading (`AmountReadingTests`, `OrdersQueryCostTests`): `transactionsCount` (M1), strict cost 852 (M2), an undocumented kind on a gift card gateway (M3), the gateway trimmed (M4), `AMOUNT_RULE_VERSION` 2 (M5).
- The rule fingerprint guard (`RuleFingerprintTests`).
- `release-held` (`ReleaseHeldTests`, including the G15 test: a released `HELD` write whose receipt is still `ready` is never sent again).
- `unlink` (`UnlinkTests`).
- Fix round 1 (G2 B13, L1, L2): `unlink --order-ref` voids the active claim link of that order's customer (the right link when two members share their last 3; each refusal records nothing); `--member-last3` is compared exactly with the last 3 characters in `release-held` and `unlink` (a shorter suffix refuses); the CLI passes `--accept-applied` only when given; a receipt of another customer through the same member is not through the link; an undocumented kind on a gift card gateway is unreadable whatever its status; the check after every test also reads the values of the keys slice B1 added (fixed words, whole numbers, true or false).

Slice B2 (member core tidy round, 13 Nov 2026; no schema, `SCHEMA_VERSION`, `AMOUNT_RULE_VERSION` or setting change, so no re-init):

- Tests first on main's tool (`B2TestGapTests`, `B2TokenCacheScopeTests`, `B2NoReinitGuardTests`): a WAL v1 ledger with a reader open is refused by `init`, `observe`, `status`, `digest` and `claim-links`, its main file unchanged (L6); A21, A23, A33, A34, A36, A37, G25, G32, D01, D32; the schema, its version, the amount rule and the example configs' `rule_fingerprint` pinned to their values at `a6e7142`.
- Alerts (`B2AlertTests`): `order_customer_changed_after_upgrade` (B2-1); `claim_hold_settled_unclear` on both settle paths (B2-2).
- Windows (`B2WindowTests`): no re-open after a capped read (B2-3); the 60-day age limit, exactly 60 days settles (B2-4).
- Record (`B2RecordTests`): carry-over resets of an undecided receipt that follows its order (B2-5); goods measured first (B2-7).
- Fix round 1 (G2 F1, F2, L2, L3): the B2-5 reset keeps `member_no` and `link_source` while a write for the receipt is open or landed (`INTENT`, `UNCERTAIN`, `HELD`, `DONE`), so `resolve` after an `observe` that moved the order settles `DONE` cleanly; the age limit also runs after a capped read; the no-re-init guard also pins `refunded_unit_cents` and the order amount parsing; the read-only side files line above.
- Digest and probe (`B2DigestProbeTests`): gateway names with 4 digits in a row shown as `other`, `Payment`/`OrderLine` reprs (B2-6); a probe `unknown` holds in `resolve` and `release-held` (B2-8).
- Release and unlink (`B2ReleaseUnlinkTests`): `left_open` and the late settle (B2-9, L5); malformed refs give `unlink_arguments_invalid` (B2-10).
- `claim-links` (`B2ClaimLinksTests`, B2-11, N1).

Slice NF2 (MemberNo outside the pattern, PR #328): `NF2MemberNoGuardTests`, `NF2OddMemberNoTests` (`tests/test_member_tags.py`). Its G2 LATER items (no schema, `SCHEMA_VERSION`, `AMOUNT_RULE_VERSION` or setting change, so no re-init), `NF2LaterTests`:

- L1: `held --code <code>`, read only, plain text for the VM screen with the full MemberNo, the order's day, `o-` ref and admin link; never through the JSON output; at most 500; refusals as `digest` plus `held_code_invalid`.
- L2: `_MemberNoUnsupported` is a `DirectLocalError`, so a caller without its own handler stops the run (`stopped` and alert `member_no_unsupported`) with the run row finished.
- L3: section 8, re-check the order just before the hand change.

Net rule (owner decision INT-AUT268-009, 22 Dec 2026; `AMOUNT_RULE_VERSION` 3, so a new start: section 7, NET), `NetAmountTests`: S$300 before a discount and under it after; exactly S$300.00 and S$299.99 net; a trip-code order over and under; an order-level discount spread over lines; lines that do not add up to the subtotal (`discounts_unreconciled`); a refund that takes a net order below S$300, before and after the decision; rounding of a discount spread over units; a gift card part payment; the setting refused when `true`; a ledger made under the old rule refused and a new start; review fix round 1: goods kept worth exactly S$300.00 (rounded once, on the total), a gift card purchase with or without Shopify's subtotal holding it, the one cent a unit only on discounted lines, an upgraded order that can no longer be measured alerting once. The refund check now compares refunded money with the after-discount value of the refunded units (the old gap, money hidden inside a unit's discount, is closed to one cent a unit). Member removals: `test_v01b_...` (`tests/test_member_removals.py`).

### Parked (one line each, for the next slice)

- **Q1 tag step**: no Shopify tag or metafield (needs `write_customers` and the I1/I9 tag rules).
- **Q10**: refund revoke (`MEMBER` -> `GUEST`) parked; today: `refund_on_basis` alert, no change.
- **Q11**: moving `ExpiryDate` back to an earlier basis parked; today: alert, no change.
- **Q14**: POS receipt reader (in store stays manual).
- **Q15**: `ExpiryDate` from a POS receipt for a staff-keyed `MEMBER` (needs the POS reader).
- **Q16**: `member_basis_missing` for a `MEMBER` with no receipt (needs the POS reader).
- **Q23**: Shopify tag write failure and repair (no tag writes).
- **Q28**: expiry job (`MEMBER` with a past `ExpiryDate` -> `GUEST`).
- **Q29**: expiry job alert for NULL / 2000-01-01 / unreadable `ExpiryDate`.
- **Q30, Q31**: birthday-month tag.
- **Q32**: `tag_without_basis` reconcile (no tags).
- **I1, I9**: tag invariants, parked with the Shopify writes.
- Tips (`Order.totalTipReceivedSet`): with the subtotal check, a tip line that Shopify leaves out of the subtotal now holds the order (`discounts_unreconciled`) instead of counting; check in the shadow week whether tipping is on.
- **B2 L1**: an order that moves to another customer between its write and the receipt becoming `applied` is not alerted (B2-1 compares at `applied` only); later: alert when the customer at `applied` differs from the customer at the write.
- No ceiling on the new `ExpiryDate` at the child (defence in depth; slice E).
- A refused open of a real (WAL) ledger made by older code leaves `-wal`/`-shm` side files next to it; keep them with the folder (the main file is left as it is; slice B2 test).
- `orders_read_incomplete` can repeat every second run while a bulk update sits inside the 15-minute overlap on a quiet shop (alert noise; progress holds).
- `refund_unattributed` also holds and alerts for a customer who never signed up (the refund is checked before the sign-up); review with the shadow-week noise.

## 11. The sign-up's email in AutoCount

Owner decision INT-AUT268-028 (23 Dec 2026): when a member is linked to an online sign-up and the AutoCount record has no email, the sign-up's email is written there. An email already there is never changed. **Built, switched off.**

### When an email is written

All of these are true in the same run, while the run holds the shared write lock:

1. The link is in use and nothing contradicts it: the same answer as for the S$300 upgrades. A pair that was taken apart in only one of the two ledgers is not linked.
2. The AutoCount record exists, is active and is `MEMBER` or `GUEST`.
3. Its email is blank (nothing, or only spaces). If an email is there, the pair is closed and never looked at again. One exception: an email this tool wrote for another customer (a wrong link since put right) is not a reason to close. The pair waits (`email_waits_for_take_back`) until that email is taken back.
4. The online customer has a usable email: not a placeholder such as `na@...`, and not one of the shop's own domains.
5. The two names have the same words (every word of the shorter one is in the longer one) and the birthday months do not differ. A link the owner made by hand (`link-pair`) skips this check.
6. No other AutoCount member has that email.
7. This tool never wrote an email for this pair before.
8. This tool did not upgrade that member for an order less than 60 days old. The email waits, because the refund undo of member removals needs a record nobody touched after the upgrade.
9. Just before the save, the record is still the one that was read and its email is still blank.

A pair that fails check 2, 4, 5, 6 or 8, or that waits for a take-back, is looked at again once a day. `email-fill` for one named pair looks at once.

**Links covered:** older member linked by itself, hand link, a link inside the sign-up window, the first-link pass, an import linked by phone, and this tool's own claim links. **Not covered:** members matched by email (they have one), customers made in Shopify or members created in AutoCount from the other side, and travellers' own records.

**Only `EmailAddress` is written.** The child reads every other column back and compares it. A written email carries **no marketing consent**: it says how to reach the member, not that they agreed to mailings.

### Taking an email back

- **By itself:** when a link is undone (`link-pair --undo`, an import link void, or this tool's `unlink`), the next `on` run clears the email it wrote. It needs the undo record itself, from after the run that wrote the email began: a link that is only missing takes nothing back, and an undo that was followed by a new link does not count.
- **When it cannot know, the email stays (`email_link_gone`).** Our email is there, the link is not, and no undo made since is on record. That only happens when a file of the sync was lost, or an older backup was put back. The run alerts once with the `c-` ref, and `link_gone` in `digest` and `status` counts these pairs every day until each is settled: link the pair again (`link-pair` in the sync) if it is right, or `email-undo` if it is not.
- **By hand:** `email-undo` for one pair, or `--all` (at most 50 a run). It works in every mode and keeps the link.
- **Only its own email.** If staff changed or cleared it since, theirs stays.
- **Once.** A pair whose email was taken back never gets one again, also when it is linked again. Staff type it.

### Settings: `email_fill.json` in the member core's state folder

It is a file of its own because member removals and the tags tool read the member core's config with their own copy of the code and refuse a key they do not know. Example: `config/member_email_fill.example.json`.

| Key | Meaning |
|---|---|
| `schema` | `xb.directlocal.member_email_fill.settings.v1` |
| `mode` | `off`: nothing is written by the step (same as no file). `attended`: only `email-fill --apply` for one named pair writes; the scheduled run writes nothing. `on`: the scheduled `apply` run writes |
| `shop_email_domains` | The shop's own email domains, lower case, at least one |
| `birthday_month_metafield` | `namespace` and `key` of the customer's birthday month (live: `membership`, `birthday_month`) |
| `max_saves_per_run` | Optional: 1 to 10, default 3. Fills and take-backs together |

An unreadable or wrong file refuses every `apply` run (`email_fill_settings_...`), S$300 upgrades included. Every write also needs `benefits_write_enabled` true, and a scheduled task installed with `-Mode apply`; an `observe` run never touches the step.

The step keeps its own record `member_email_fills.sqlite3` in the same folder: the pair, its state and a salted fingerprint of the email, never the email. It is in the state folder's backup like the ledger. Without it the tool could not tell its own emails from staff's.

### Commands

- `email-fill` without `--apply` is a dry run over at most `--max` links: counts per check, and the `c-` refs of the pairs that `would_fill_email`. It needs the settings file, in any mode, and changes nothing.
- `email-fill --customer-ref <c-ref> --member-last3 <3> --apply` writes one named pair (`attended` or `on`). Without a name it needs mode `on`.
- `email-undo` as above. Dry run first.
- `status` shows `email_fill`: the mode, pairs per state (`open`, `filled`, `taken_back`, `closed`), `link_gone` (emails kept although the link is gone, above; 0 is right) and unclear or held saves. `check-config` shows the settings in use. `digest` adds the step once it has a record.

Refusals: `email_fill_settings_missing`, `email_fill_mode_not_allowed`, `email_fill_arguments_invalid`, `email_fill_max_invalid`, `email_fill_pair_not_linked`, `email_undo_not_ours` (this tool has no email of its own on that pair), `email_fill_uncertain_unresolved`, `email_fill_held_rows_present`, `email_fill_record_unreadable`, `email_fill_record_not_recognised`, `email_fill_record_binding_mismatch`.

### When a save is unclear or held

- **Unclear** (`email_write_uncertain`): the run ends. The next run after the time limit reads the record and settles it. A save is never sent a second time for the same decision. Until it is settled nothing else is written.
- **Held** (`email_write_held`): our email is there but another column changed, the member is gone, or something was queued to go out. Every `apply` run refuses with `email_fill_held_rows_present`. Look at the member in AutoCount, then `release-held --customer-ref <c-ref> --member-last3 <3> --finding as_intended|not_as_intended`, dry run first. `as_intended`: AutoCount shows what the save meant (the email there after a fill, none after a take-back), and the pair goes on as if the save had landed. `not_as_intended` closes the pair.
- **A take-back released as `not_as_intended`:** an email is still on the member, and no command removes it any more (`email-undo` answers `email_undo_not_ours`). The right person's link is closed too when the step next looks at it, because the box is not empty. If the email is the wrong one, clear it in AutoCount by hand and type the right one.
- **`email_fill_failed`**: a read for the step failed. The S$300 part of the run still ran, and the run ends as failed (exit 2). The next run tries again.

- **`email_link_gone`**: see "Taking an email back". Nothing was changed.
- **After a backup of the sync's files was put back:** give the links made after that backup again before the member core's next run (its `STOP` in place until then). A link that no run of this step ever saw cannot be told from one that was never made.

### Going back to older code

Code from before this step opens the state folder without an error, but it knows neither `STOP_UPGRADES` nor the email record. It never shows or settles an email save, and it makes S$300 upgrades as soon as `STOP` is gone.

1. Put `STOP` in place.
2. Still on this code, run `status`. If `email_fill` shows `uncertain_writes` or `held_writes` above 0, settle or release them first (above). An unclear save is settled by `email-fill --apply` for one named pair (mode `attended` or `on`) or by the next `apply` run; both settle also with `STOP` in place.
3. Move back. If an unclear or held save could not be cleared first, keep `STOP` in place until this code is back.
4. Remove `STOP` on the older code only when S$300 upgrades may run.

Keep `member_email_fills.sqlite3` in the folder: the older code leaves it alone, and this code goes on from it.

### Things to know

- **Refund undo and restore.** A take-back on an undone link, or an email staff typed, changes the record after an upgrade. Member removals then leaves a refund on that member for a person.
- **A member's screen left open in AutoCount** may save the old blank back over the email. Nothing is harmed, but the email is lost and is not written again.
- **A wrong link of the sign-up sync, however it was made,** is undone with that tool's `link-pair --undo`; its `links` command gives the two codes. In mode `on` the next run then clears the email this tool wrote; in any other mode use `email-undo`.

### Live steps

Before E7 the controller has an answer to: does AutoCount or a till email receipts to members with an email, or do staff export the emails for mailings?

| Step | What | Good | Undo |
|---|---|---|---|
| E1 | Rehearse on the test book with fake people: a fill, a take-back, a save stopped half way, and staff with the record open | Only the email changed each time; the stopped save settles by itself; the open-record answer is written down | Test book only |
| E2 | Move the member core to a commit with this step **and with section 7, ONE LINK ANSWER**, with `STOP` in place | One clean run; `status` shows `stop_upgrades_file_present` | "Going back to older code" above |
| E3 | Add `email_fill.json`, mode `attended`, with the shop's own domains | `check-config` shows it | Delete the file |
| E4 | `email-fill` dry run | Counts per check and no error. This also proves the Shopify app may read emails. Send the counts to the controller | Nothing to undo |
| E5 | Create `STOP_UPGRADES`, see it in `status`, **then** remove `STOP`. The task must be in `apply` mode with `benefits_write_enabled` true for the step to run; `STOP_UPGRADES` keeps the S$300 upgrades off | The next run makes no S$300 save | Put `STOP` back |
| E6 | **First live write, on a test member (owner OK).** Staff key a test `GUEST` with a number the company holds and no email. Someone signs up online with that number, the same name and month, and an email that is not on the shop's domains. When linked: `email-fill --apply` for that pair. Look at it in AutoCount, and again after both tills synced. Then `email-undo --apply` for that pair | The email is there, then gone, and nothing else changed | `email-undo` for that pair; staff then remove the test records |
| E7 | **Mode `on`, 3 a run (owner OK)** | The first 3 are read back right; the count of open pairs goes down; the runs stay well under the task's 10 minutes | Mode `off`, then `email-undo --all`, dry run first |
| E8 | The next day, read the counts | No held or failed run; the emails are still there | As E7 |

The take-back after `link-pair --undo` runs by itself only in mode `on`: check it on the test pair at E7 if a second test pair is wanted.

### Tests

`tests/test_member_email_fill.py`: `JourneyTests` (the five main journeys, one with the real member removals tool), `SameAnswerTests` (the step and the member core give one answer about a pair, also when only one ledger took it apart), `CheckTests` (each check and each kind of link), `TakeBackTests`, `UnknownResultTests`, `ClosureTests` (every state against every event), `SwitchTests`, `CommandTests`. `tests/test_member_email_fill_ps.py`: the AutoCount child and the book guard.
