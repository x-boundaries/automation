# XT Trip Discount Codes: runbook (#355)

The n8n workflow `XT Trip Discount Codes` ([`n8n-workflows/xt_trip_discount_codes.workflow.json`](../n8n-workflows/xt_trip_discount_codes.workflow.json)) makes the 15% Shopify discount code that each X-Trekkers traveller gets after paying a trip deposit. The X-Trekkers consultant adds one row per traveller to the Google Sheet `XT discount codes - intake` and ticks Ready. Every 15 minutes from 09:00 to 21:45 SGT the workflow checks each ticked row, finds the traveller's own x-boundaries.com customer account by exact email (and makes one when the traveller has none), makes or adopts the code, and writes the result back into the row. The consultant sends the code to the traveller.

Owner rules (24 Nov 2026; account rule 1 Dec 2026): a code is locked only to the customer whose email matches exactly; when no customer has the email, the workflow makes one (the email, the guest name, one tag, not subscribed to email marketing, no invite) and locks the code to it in the same run; it never edits, tags or invites an existing customer; otherwise the row says why; errors go to the daily health check and row problems stay in the sheet; dry run is the default, with a brake of 30 code writes per run. Owner, 8 Dec 2026: a traveller added during the day should be able to use the code almost at once, so the workflow runs every 15 minutes (09:00-21:45 SGT), with a daily brake of 30 travellers and each problem emailed at most once a day.

**Status:** live since 1 Dec 2026 19:36 SGT (X7: active, `DRY_RUN` off, daily 10:00 SGT); making accounts for travellers without one is live since 6 Dec 2026 (X8). Running every 15 minutes from 09:00 to 21:45 SGT, with the daily brake and once-a-day alerts (owner, 8 Dec 2026), is live since 9 Dec 2026 (X9). Copying the traveller's WhatsApp phone onto each made code (no-phone slice S1, 15 Dec 2026; see "Traveller phone on the code") is in this repository and reaches the live workflow only by step X10. Committing the workflow changes nothing live; every live step below needs the owner's OK in the words shown.

## For the owner

- Every 15 minutes from 9 am to 9:45 pm the consultant's ticked rows get their code, written into the sheet: a row ticked Ready during the day has its code within about 15 minutes. You get no email when it works.
- You get an email only when a run had a problem (for example Shopify or the sheet could not be reached). Its subject says what happened (for example "XT trip codes: rows not checked in Shopify"), a short table lists each problem and what happens next, and it ends "Next: Forward this email to Claude." The next morning's health check counts it too. The same problem is emailed at most once a day, however many runs it lasts; a new problem gets its own email.
- Problems with a single row (no email yet, no online account yet, a typo, a code that already belongs to someone else) never reach you: the row's Status and Message tell the consultant what to do.
- A traveller without an x-boundaries.com account gets one, made from the sheet's email and guest name (no phone, no address, not subscribed to marketing emails, no invite email), tagged `xt-traveller`, and the code is locked to it in the same run. The row's Message says "Account created ...": the traveller signs in on x-boundaries.com with that email and a one-time code, no password.
- At most 30 travellers a day get a new code or account (the same ceiling as the old once-a-day run). If more are ticked, the first ones in sheet order are made and the rest show `HELD`: they are done automatically at later runs, up to 30 a day, in the order they appear in the sheet (owner, 8 Dec 2026). That is normal, so there is no email and nothing needs unticking. You get one email (at most once a day) only if a row is still `HELD` after the last run of the day after it was first held.
- The traveller's WhatsApp number from the sheet is also stored on their code (hidden from customers), so the shop tills can find a traveller who has no phone on their online account. Nobody does anything new; a number missing or mistyped in the sheet just means the tills cannot find that traveller by it.
- To stop it, ask Claude to switch it off. Codes already made stay valid; nothing else depends on it.

**In-store uses:** Shopify counts only online orders. The separate VM tool [XT till status](xt_till_status.md) (live in observe since 8 Dec 2026, every write switch off) counts the uses at the shop tills from AutoCount receipts and lowers the code's `usageLimit` to 3 minus the in-store uses, closing the code at 3 uses in total. This workflow does not depend on it.

## What a code is

| Setting | Value |
| --- | --- |
| Name | The consultant's own rule (layout v3, Controller ruling 1 Dec 2026: one code per participant): `XT-INV<invoice digits>`, for example `XT-INV000123`, when the invoice is on one row only and that row is participant 1; otherwise `XT-INV000123-01`, `-02` ... by the row's own `Participant no. on booking` (owner, 1 Dec 2026: a lone row left after a delete keeps its `-NN`). Participant 1 also matches the old plain name, so a code made before the booking had a second row is adopted, never made twice. A blank, zero or non-whole participant no., or the same invoice and participant no. on two rows, is `CHECK_ROW`; the number is never guessed. The sheet stamps each participant no. once and never reuses one, so sorting or deleting rows does not change it (see "Stamped participant no."); a code already made is final and a clash shows as `CHECK_ROW` or `CONFLICT`, never a code for the wrong person. Without a traveller column (`traveller` `''`, ruling F1, 24 Nov 2026) the first row of an invoice gets `XT-INV<digits>` and later rows `-02`, `-03` ... in row order. In both modes the lookup also asks for the invoice's other code names: the other rows' names; with a participant column also the plain name and `-01` up to one past the largest number or row count; and the row's own code cell when it names another code of the same invoice (at most 20 names). So a code this customer already holds under another of those names (a failed write-back, then rows inserted, deleted or re-sorted) is adopted, never made twice (G2 L1, and the layout v3 review). Two such codes is `CONFLICT` |
| Discount | 15% off all items (order discount) |
| Who | only that one customer account (`context.customers`) |
| Uses | 3 in total (`usageLimit` 3, `appliesOncePerCustomer` false) |
| Combining | none (order, product and shipping discounts all false), so it never stacks with the member discount |
| Starts | when it is made |
| Ends | 23:59:59 SGT on max(deposit date + 12 months, departure date) (`VALIDITY_RULE` `later`, the owner's rule; Controller ruling F2); `earlier` takes the min. Deposit + 12 months is the same day next year; 29 Feb becomes 28 Feb |
| Tag | `X-Trekkers` (a discount tag, not a customer tag) |

**Adopting existing codes.** A code made by hand before go-live under the row's code name is kept, not remade. The code column the consultant pre-filled is only a hint: Shopify is always asked. When it is locked to exactly the row's customer, has been used at most 3 times and is 15% off, one `discountCodeBasicUpdate` sets only `usageLimit` 3, `endsAt` (the rule above) and `combinesWith` (none); value, items, customer and name stay. When it already has exactly those settings, nothing is written. Anything else (another customer, several customers, more than 3 uses, not 15%, not a simple code, both names present) is `CONFLICT` and nothing changes in Shopify.

## New accounts (owner, 1 Dec 2026)

- **When:** only when the row's lookup finds no customer with exactly this email (`customerByIdentifier`) and the customer search on the quoted email (`customers(query: "email:\"...\"")`, 5 hits) finds no customer with this email in any letter case either. The search finding one (capital letters only, two accounts, a declined or disabled one), or 5 hits that cannot all be seen, is `CHECK_EMAIL` and no account. Never for a row whose end date has passed.
- **What:** one `customerCreate` with the email (as in the sheet, lower case), `firstName` and `lastName` from `Guest name` and `tags: [ACCOUNT_TAG]`, and nothing else: no phone, address, note, consent or invite. A new customer's email marketing is `NOT_SUBSCRIBED` by default, and Shopify refuses `NOT_SUBSCRIBED` as input, so the workflow sends no consent field and reads the state back instead. The workflow never calls an invite mutation; with new customer accounts the traveller signs in with a one-time code sent to the email.
- **Name split:** spaces collapsed; the last word is the last name and the words before it the first name (`Mary Jane Example` -> `Mary Jane` / `Example`); one word is a first name only; an empty name, or one with a digit or `@` or over 100 characters, gives an account with the email only. Shopify shows first and last name together, so the full name reads as typed.
- **Read back, then the code:** `Read Back Accounts` asks for the customer by exact email. Only when it is the id `customerCreate` returned, with exactly this email, `NOT_SUBSCRIBED`, exactly one tag `ACCOUNT_TAG` and the planned names, does `Check New Accounts` lock the row's code to it (the same code create as for an existing customer) in the same run. Otherwise the row is `ERROR` with no code.
- **Never twice:** one account per email per run (a second row with the same email waits as `NEEDS_SHOPIFY_ACCOUNT` until the next run); `Create Accounts` is never retried by n8n; an account made but not confirmed is found by its email at the next run, which then makes only the code; Shopify refuses a second customer with the same email.
- **Brake:** `ACCOUNT_CREATE_CAP` (30) new accounts a run. The code brake of 30 a run counts the codes of new accounts too. The daily brake (below) counts a new traveller's account and code as one traveller. Past any of them the first rows in sheet order go and the rest wait as `HELD` for a later run.
- **Dry run:** the plan shows `would CREATE customer and code` for such a row; nothing is made.

## Row statuses (the status column)

The sheet's `How to use` tab has the consultant's copy of this table.

| Status | Meaning | Who acts |
| --- | --- | --- |
| (empty), or the consultant's old `Active` / `Expired` | Not processed yet (any value not on this list counts as not processed) | Consultant ticks Ready |
| `CHECK_ROW` | The invoice format, the deposit date or the departure date (on or after the deposit) is wrong, or the email is not an email; Message names the field. A repeated invoice is not a problem (later rows get `-02` ...) | Consultant fixes the row |
| `NEEDS_EMAIL` | No email for this traveller | Consultant gets it from the lead booker |
| `NEEDS_SHOPIFY_ACCOUNT` | No customer with exactly this email yet, and no account is made this run: `ACCOUNT_CREATE_CAP` is 0, or another row with the same email gets the account first ("Row N has the same email and gets the Shopify account first ..."; this code follows at the next run after that account is made); checked again every run | Nobody (automatic next run); with `ACCOUNT_CREATE_CAP` 0 the traveller signs up online with this email |
| `CHECK_EMAIL` | Another row on the same trip already uses this email, or Shopify's account email is not exactly this one, or Shopify has an account for this email that is not an exact match (capital letters, two accounts, a closed or declined one: Message "No account was made. Tell XB.") | Consultant checks the email; XB checks the accounts |
| `CONFLICT` | The code already exists for someone else, or an existing code fails the adopt guard, or the end date passed while a code exists | Consultant tells XB; Claude checks |
| `HELD` | A brake held this row: more than 300 rows to look up (all of them), or this row came after the first ones in sheet order that the run could take (`ACCOUNT_CREATE_CAP` new accounts and 30 code writes a run, the codes of new accounts included), or 30 travellers already got a code or account today ("Daily limit of 30 travellers reached; tried again tomorrow from 09:00."); nothing was written for this row | Automatic: later runs take the waiting rows in sheet order (the daily limit: from 09:00 the next day, up to 30 a day). No email for rows held by the daily or account limit (normal operation); a row still `HELD` after the last run of the day after it was first held sends `queue_stuck` (once a day). The 300-row stop (`too_many_rows`) and the 30-writes ceiling (`too_many_codes`) still email |
| `ERROR` | Shopify did not answer, did not confirm the code, or did not make or confirm a new account (no code is locked to an account that was not read back as planned) | Automatic retry next run; the run's error email and the health check show it |
| `DONE` | Code made (code, end-date and created columns filled). When the workflow also made the traveller's account, Message says "Account created for this email. Send the code; the traveller signs in at x-boundaries.com with this email (a one-time code, no password)."; otherwise Message is empty | Consultant sends the code |
| `ADOPTED` | A code already existed for this customer and now has these settings | Consultant sends it if the traveller does not have it yet |
| `EXPIRED_NO_ACCOUNT` | The end date passed before the traveller had an account; no code made | none |

Rows that are `DONE`, `ADOPTED` or `EXPIRED_NO_ACCOUNT` are never processed again. Editing such a row afterwards (a new departure date, say) changes nothing in Shopify: tell XB, and Claude changes the code by hand. A row whose `ERROR` was a code that Shopify made but did not confirm is found the next run and becomes `ADOPTED`, never a second code. A row whose `ERROR` came after its account was made ("Account created; Shopify did not confirm the code", or an account not confirmed as planned) is found by its email the next run and gets its code: never a second account (Shopify also refuses a second customer with the same email).

## Settings (`Run Settings` node)

| Setting | Export value | Notes |
| --- | --- | --- |
| `DRY_RUN` | `true` | A dry run reads the sheet and Shopify and writes nothing anywhere. It emails only when the run cannot start (the first five keys in "Error emails"). `false` only at the capped first run (X6) and activation (X7). |
| `VALIDITY_RULE` | `later` | `later` or `earlier`; anything else stops the run (`settings_invalid`). |
| `API_VERSION` | `2026-10` | Shopify Admin GraphQL version, the same as the kit re-tagger. |
| `SHOP_DOMAIN` | `REPLACE_WITH_SHOPIFY_SHOP_DOMAIN` | The store's myshopify domain, set in the local import copy only. |
| `ACCOUNT_CREATE_CAP` | `30` | The brake on new Shopify accounts per run: a whole number from 0 to 30 (0 makes no account: rows without one wait as `NEEDS_SHOPIFY_ACCOUNT`). More rows needing an account than this: the first ones in sheet order get theirs, the rest show `HELD` and go at the next runs, one `too_many_accounts` email. Anything else stops the run (`settings_invalid`); a limit above 30 needs a reviewed PR. |
| `ACCOUNT_TAG` | `xt-traveller` | The one tag every account the workflow makes gets (lower-case letters, digits and `-`, at most 40; else `settings_invalid`). The read-back checks it is the account's only tag. |
| `SHEET_ID` | `REPLACE_WITH_XT_INTAKE_SHEET_ID` | The intake sheet's ID, set in the local import copy only (it is in the private mailbox report, not here). |
| `SHEET_LAYOUT` | see below | The tab, the last row read, the invoice pattern and the header name of every column the workflow reads or writes. |

The brakes of 300 lookups, 30 code writes a run and 30 travellers a day are fixed in the Code nodes on purpose: they change only through a reviewed PR. The account brake is the `ACCOUNT_CREATE_CAP` setting, which can only be lowered (or set to 0) without a PR.

### Sheet layout (`SHEET_LAYOUT`)

`SHEET_LAYOUT` is the only place the sheet's columns are named (Controller, 24 Nov 2026: the sheet follows the consultant's own layout). Each role maps to the exact header text in row 1; the workflow finds the columns by header at run time, so columns may sit in any order among other columns, with one rule (layout v3, owner, 1 Dec 2026): every column the workflow writes sits right of every column it only reads. The consultant's columns are the left block; the automation's columns are the right block, protected with a warning in the sheet. No Code node holds a column name or letter (a test checks this).

| Role | Read or written | Required |
| --- | --- | --- |
| `ready` (tick box), `invoice`, `email`, `deposit`, `departure` | read | yes |
| `traveller` (`Participant no. on booking` in layout v3; `''` = no such column, numbers from row order, ruling F1) | read | no |
| `name` (`Guest name` in layout v3; `''` = accounts are made with the email only) | read, only to name a new account | no |
| `phone` (`Phone (WhatsApp)`, no-phone slice S1; `''` = no phone is copied and no code is read for it) | read, only to copy it onto made codes ("Traveller phone on the code") | no; needs `customer` |
| `trip` (rows on one trip share it; else the invoice is used) | read | no |
| `status` | read and written | yes |
| `code`, `message` | written | yes |
| `ends`, `valid_until` (ruling F2: the same end date), `customer`, `checked`, `made` | written | no (`''` = no such column) |

- `version`: `3`. Any other value stops the run as `settings_invalid`.
- `tab`: the tab name. `last_row`: the last sheet row processed (1000 today: 999 data rows). The read covers columns A to ZZ and rows 1 to `last_row` + 1, so a row past `last_row` is seen and stops the run as `sheet_too_long` instead of being skipped (G2 L6); raise `last_row` by a reviewed PR before the sheet gets that long. `invoice_pattern`: a regular expression whose first group captures the invoice digits used in the code name.
- A header the layout names that is missing or appears twice, or a written column that sits left of a read-only one (a column dragged into the wrong block), stops the run (`sheet_layout_changed`); at write time the same check on the re-read writes nothing (`sheet_reread_failed`). Columns the layout does not name (`Row no.`, `Email sent`, notes, the consultant's end-date check) may sit anywhere. A layout that is not valid (a required role empty, two roles on one header, an unknown role, `version` not `3`) stops it as `settings_invalid`.
- Renaming a header in the sheet means changing `SHEET_LAYOUT` in a reviewed PR and re-importing; until then runs stop safely.
- **Layout v3** (owner, 1 Dec 2026; same headers as v2.1, `mailbox/355/20261124-1430-xt-sheet-layout-v2-1.md`, private, only the order and the protection change): tab `Travellers`.
  - Left, the consultant fills: `Ready` first, then his own columns in his order (on 1 Dec: `Row no.`, `Guest name`, `Email`, `Trip`, `Trip code`, `Invoice no. (deposit)`, `Deposit date`, `Deposit paid by`, `Departure date`, `Email sent`, `Data check / notes`; columns he adds go here too). The workflow reads `Ready`, `Guest name`, `Email`, `Phone (WhatsApp)` (since no-phone slice S1; the consultant added it after 1 Dec, after `Email`), `Trip`, `Invoice no. (deposit)`, `Deposit date` and `Departure date`.
  - Right, the automation fills: the last eight columns, in this order, with grey headers and "warning only" protection: `Code valid until` (ruling F2), `Discount code`, `Code status` (also read), `Code created in Shopify (SGT)`, `Shopify end date (SGT)`, `Shopify end date check` (the consultant's formula, never written), `Message`, `Shopify customer ID`. The workflow writes seven of them (not the check).
  - Column letters are not part of the contract: the workflow finds every column by header, and only the order rule above is checked.
  - The traveller role is the consultant's `Participant no. on booking` (read, in his block). No last-checked column. The workflow never writes the consultant's columns.
  - The consultant's own Shopify columns from his file (`Code in Shopify`, `Shopify end date`, `Shopify max uses`, `Shopify check`) are not in the sheet: the automation's `Code created in Shopify (SGT)`, `Shopify end date (SGT)` and `Shopify end date check` replace the first, second and fourth, and `DONE` or `ADOPTED` means the code was confirmed with 3 uses (the third).
- **Write rules:** `DONE` and `ADOPTED` write the code, status, created time (`d mmm yyyy hh:mm` SGT, written as text: a Sheets date-time number would show as a bare number unless the column's format is changed in the sheet, a live sheet edit; the column's warn-only `ISDATE` check therefore marks these cells, G2 L5), the end date into both `Shopify end date (SGT)` and `Code valid until` (real Sheets dates, plain values, so the consultant's `Shopify end date check` shows OK) and the customer ID, and clear the message. Every other status writes only the status and message (and the customer ID when one customer matched), so the consultant's own code, created and end-date values stay until a code is made.
- **Made codes stay (Controller, 1 Dec 2026):** a participant no. or invoice changed by hand can change the name a row would get now. A `DONE` or `ADOPTED` row never gets a new name, a second code or a move: it keeps its status, code and customer, and if its code cell no longer equals its name now (or, for participant 1, the old plain name it adopted) only its `Message` says so; Shopify is not asked. A row still to do whose name is already in the code cell of a made row is `CHECK_ROW`.
- **Stamped participant no. (owner, live since 1 Dec 2026):** the sheet keeps the participant no. stable; the workflow does not read `Row no.` and does not depend on row order (it finds every column by header).
  - The sheet's own script fills `Row no.` once when a guest name is entered, and stamps `Participant no. on booking` once when the invoice is entered: the next number for that invoice, never reused. A filled number never changes, even when rows are sorted or deleted. (Only a row without a discount code whose invoice is changed gets a new number for its new invoice.) How the script runs, its lock and its busy-sheet notes: see "Intake sheet script" below.
  - So after a delete an invoice can hold gaps (2, 3 or 1, 2, 4) or one row that is not participant 1. Each row keeps `-NN` by its own number; the plain name is only for an invoice on one row that is participant 1, so a lone participant 2 never takes the plain code a deleted participant 1 may hold for someone else.
  - Sorting, filtering and deleting rows are safe. Never change a `Row no.` (the script keys on it). The rows are kept in invoice order, the Lead row first (the consultant's `Role` column), then `Row no.`
  - The workflow's clash messages in `Message` say this: "Sorting and deleting rows are safe; never change a Row no." and ask the consultant to tell XB.
  - Without a participant column (ruling F1) codes are still named by row order, so in that mode the messages still say "don't re-sort or delete rows".
- **End-date rule (ruling F2):** codes end by the owner's later rule. Old rows keep the consultant's own `Code valid until` (his earlier rule) until the row is processed or adopted; the how-it-works note tells him the rule.

## Error emails (through `XB Ops Alert Email`, system `XT-CODES`)

At most one ERROR email per run, built by `Build Error Alert` as a table-first report (step E3b) from fixed English text keyed by closed codes: subject `[XB alert] XT trip codes: <problem>` (one fixed title per key, or "several run problems"), a Problem / Status / Count / What happens table with one row per key (the key as the row's small tag), "Next: Forward this email to Claude." and the runbook in the small print; the plain-text part has one line per row. Then the run ends as failed (`End Run As Failed`), also when the sender refuses or cannot send it. No sheet text, name, email or Shopify text reaches the email.

**Once a day (owner, 8 Dec 2026):** each key below is emailed at most once a Singapore day. `Build Error Alert` drops the keys already emailed today (the day record, below) and sends the rest; when none is left it sends nothing and the run ends quietly (the rows still show their status). `Unexpected Alert Once A Day` does the same for `unexpected_error`. When the day record cannot be used at all, the email is sent anyway: a repeat beats a miss. A failed send is not retried that day (the sender logs `send_failed`, which the health check reports).

**No email for a queue that drains (Controller, 8 Dec 2026):** rows held by the daily limit (`daily_limit`, 30 travellers a day) or the new-account limit (`too_many_accounts`, `ACCOUNT_CREATE_CAP` a run) are normal operation: they show `HELD` in the sheet and go at later runs in sheet order, with no email. The owner hears only when the queue is stuck (`queue_stuck`, below).

| Key | When | What changed |
| --- | --- | --- |
| `settings_invalid` | `VALIDITY_RULE` is not `later` or `earlier` | nothing |
| `sheet_read_failed` | the sheet could not be read after 3 tries | nothing |
| `sheet_layout_changed` | a header `SHEET_LAYOUT` names is missing or appears twice in row 1, or a written column sits left of a read-only one | nothing |
| `sheet_too_long` | the sheet has a row past `last_row` | nothing |
| `token_failed` | the Shopify sign-in failed after 3 tries | nothing |
| `too_many_rows` | more than 300 rows to look up | those rows `HELD` in the sheet; nothing in Shopify |
| `queue_stuck` | a row first held (by the daily or the account limit) on one day is still `HELD` after the last run of the next day: checked at each run, for rows that were `HELD` at the run before and were first held two or more Singapore days ago (`xtHeld`, see the day record) | nothing; the rows still go in sheet order, up to 30 a day. More rows are waiting than the limits clear: untick rows that are not needed now, or raise `ACCOUNT_CREATE_CAP` (up to 30) or the daily limit by a reviewed PR |
| `too_many_codes` | more than 30 creates plus adopt updates (the codes of new accounts included) | the first 30 in sheet order go; the rest `HELD`, made at the next runs in sheet order (owner, 8 Dec 2026). The daily limit of 30 is checked first, so this fires only when today's record lists more code names as counted than its count (a damaged record): a ceiling, not an everyday brake |
| `day_record_unreadable` | today's day record, or the count of rows made today, could not be read | no more writes today (the safe side): the rows show `HELD` ("Daily limit of 30 travellers reached ...") and go from 09:00 the next day. Ask Claude to check the day record (`xtDay`, below) |
| `lookup_failed` | a row's Shopify read failed (HTTP, GraphQL, throttled, no data) | that row `ERROR` |
| `account_failed` | a new account was not made, or not read back as planned (this id, this exact email, `NOT_SUBSCRIBED`, only the `ACCOUNT_TAG` tag, the planned names) | that row `ERROR`, no code; the next run finds an account that was made by its email and locks the code to it without checking the account again. So soon after the email (the next run is within 15 minutes), look at that customer in Shopify admin (Customers, search the row's email; its number is in the row's customer column when one was made): only the `ACCOUNT_TAG` tag, email marketing not subscribed, the planned name. If anything else is on it, find out why (a store app or Flow that changes new customers) and untick Ready on the row until it is fixed |
| `write_failed` | a create or update was not confirmed | that row `ERROR`; any other code of the run stands |
| `rows_moved` | a row's booking no. (or traveller no.) or email changed during the run | that row's result is written next run |
| `sheet_reread_failed`, `sheet_write_failed` | the write-back could not be done | the results are written next run; codes made stand |
| `phone_failed` | a made code could not be read for its phone, or a phone write was not confirmed ("Traveller phone on the code") | nothing on the rows; tried again at the next run |
| `several_problems` | more than one of the above | as listed in the email |
| `unexpected_error` | a Code node failed (`Build Unexpected Alert`, then `Unexpected Alert Once A Day`) | says whether `Create Accounts` or `Write Codes` had run |

A dry run sends an email only for the first five (the run could not start).

## Shopify app and n8n credential (owner step O2)

- **Shopify app:** a separate Dev Dashboard app, for example "XB XT Trip Codes", with scopes `read_customers`, `read_discounts` and `write_discounts`, plus `write_customers` and protected customer data Name for new accounts (owner, 1 Dec 2026; step O2b), installed on the XB store, in the same Shopify organisation as the store (needed for the client credentials grant). Do not reuse another app.
- **n8n credential:** type **Custom Auth** (`httpCustomAuth`), created by the owner in the n8n UI. Its single field `JSON` holds:

  ```json
  { "body": { "client_id": "<the app's client ID>", "client_secret": "<the app's client secret>" } }
  ```

  Paste the real values only in the n8n UI: never in chat, a file, an issue or this repository. If the form offers "Allowed HTTP Request Domains", set it to the store's myshopify domain only.
- Bind it on **Get Shopify Access Token** only. That node posts `grant_type=client_credentials` as a form body, the same shape as the kit re-tagger's proven token request. The token (valid 24 hours) is fetched fresh each run and passed to `Look Up Shopify` and `Write Codes` in the `X-Shopify-Access-Token` header; redirects are not followed.

### Customer write access (owner step O2b, before X8)

Making accounts needs the app's `write_customers` scope and the protected customer field Name. The owner does this; no secret changes, the access token stays the same and the n8n credential is not touched. Steps follow Shopify's "Change access scopes" and "Work with protected customer data" pages (shopify.dev, checked 2 Dec 2026):

1. **Protected customer data.** In the Dev Dashboard (dev.shopify.com), open **Apps**, then **XB XT Trip Codes**, then **Settings**, then **Access requests**. At **Protected customer data** click **Manage**.
   - Keep **Customer data** selected (it already is if the app reads emails today), with the reason "Look up and make a customer account for a travel booking so its discount code can be locked to it".
   - Under the protected customer fields, select **Name** (keep **Email** if it is already selected), give the same reason and click **Apply reasons**. Select no other field.
   - Complete **Data protection details** if asked, then click **Save**. A custom app in the store's own organisation needs no Shopify review.
2. **Scope.** In the Shopify admin, open the app's page (**Settings**, **Apps**, **XB XT Trip Codes**) and click **Manage scopes** on the **Manage in Dev Dashboard** card. In the Dev Dashboard click **Create version**; keep `read_customers`, `read_discounts` and `write_discounts`, add `write_customers`, and click **Release**.
3. **Approve on the store.** Back on the app's page in the Shopify admin, on the **New access requested** banner click **Review access**, then **Update**.
4. Tell the Controller "O2b done". Never paste the client ID or secret in chat.

Until step 3 is done the workflow keeps its old access: every account create fails as `account_failed` (rows `ERROR`, no account, no code, one email), which does no harm. So X8 waits for "O2b done".

## Google Sheets credential (owner step O4)

- **n8n credential:** type **Google Sheets OAuth2 API** (`googleSheetsOAuth2Api`), created by the owner in the n8n UI and signed in with a Google account that can edit `XT discount codes - intake`.
- **Google Cloud project behind n8n's Google OAuth client** (G2 L4): the **Google Sheets API** must be enabled there. If the OAuth consent screen is External and still in **Testing**, Google expires the refresh token after 7 days and the daily run fails with `sheet_read_failed`; publish the consent screen (or use an Internal one) first.
- Bind it on **Read Intake Sheet**, **Re-read Row Keys** and **Write Back To Sheet** only. The workflow reads the layout's tab (columns A:ZZ, rows 1 to `last_row` + 1) and writes only the cells of the roles `SHEET_LAYOUT` writes (seven of the automation's eight columns), in the rows it decided.
- Reach: an OAuth sign-in can reach every sheet that account can open. To limit it to this one sheet, sign in with a Google account that has only this sheet (or its folder) shared with it; the workflow itself never addresses another file (the sheet ID is fixed in `Run Settings`). Which account to use is the owner's choice at O4.
- Protection on the automation's columns (the last eight columns of `Travellers`, rows 1-1000, in layout v3) must be "warning only" (or the credential's account an editor of them), so API writes go through; data validation on the status column, if any, must list every status the workflow writes.

## Reading a dry run (Claude)

A dry run sends no email and saves no execution. Its plan is the output item of `Decide Code Writes` (or of `Check Intake Rows` when no row needs a Shopify lookup): `mode: "dry_run"`, `summary` (counts: rows, Ready rows, rows decided without Shopify and lookups; from `Decide Code Writes` also the planned writes, creates and adopts, and whether the brake would fire; `day_used`, `day_cap` and `day_held`: travellers counted today, the daily limit, and the rows the daily brake would hold) and `plan` (row number, status or "would CREATE" / "would ADOPT", code, end date, message). Since no-phone slice S1 the summaries also show `phone_codes` and `phone_invalid` (made codes checked, and phone cells that are not a phone) and, from `Decide Code Writes`, `phone_sets`, `phone_clears`, `phone_held` (past the 30 a run) and `phone_skipped`; the plan shows `would SET traveller phone` or `would CLEAR traveller phone` with the code only, never the number.

1. On the server, Claude opens the workflow in the n8n editor in Chrome (`DRY_RUN` on in the live copy).
2. Claude clicks "Test workflow" (`Manual Run`) once.
3. Claude reads `summary` and `plan` in the editor.
4. Claude reports only counts, statuses, row numbers and codes. Names and emails stay in the editor (the plan holds none; the lookup items do) and are gone when the tab closes.

"Save manual executions" is never switched on.

## Live path

| Step | Who | What | Owner OK words | Rollback |
| --- | --- | --- | --- | --- |
| O2 | Owner (hand step) | Create the Shopify app and the Custom Auth credential (above). | (owner action) | Uninstall and delete the app; delete the credential. |
| O4 | Owner (hand step) | Create the Google Sheets OAuth2 credential (above). | (owner action) | Delete the credential; revoke the app access in the Google account. |
| X1 | G2 / owner | Full G2 review of the exact head; the owner merges. | owner merge | Revert PR. |
| X2 | Work Claude | After X1: update the live `XB Ops Alert Email` with `XT-CODES` from the **merged** export by the house procedure (`docs/daily_health_check.md`, #325 L1): back up, diff node by node and stop on any drift beyond the known private values (recipient, table ID, Gmail credential binding), re-import keeping them (local `.tmp` copy), re-publish, read back. Then the daily health step H-XT (`docs/daily_health_check.md`, "XT trip discount codes"). | "OK XT CODES SENDER AND HEALTH" | Re-apply each backup; read back. |
| X3 | Work Claude | Import `XT Trip Discount Codes` INACTIVE through the local API (`http://127.0.0.1:5678/api/v1`) from a local `.tmp` copy with `SHOP_DOMAIN`, `SHEET_ID` and the alert workflow id set; bind the two credentials (O2 on the token node, O4 on the three sheet nodes); read the nodes back in the editor. | "OK XT CODES IMPORT INACTIVE" | Archive the imported workflow (it never ran). |
| X4 | Work Claude | One manual dry run in the open editor, read as above: reads the sheet and Shopify, writes nothing, sends nothing, saves no execution. Report the summary and plan (statuses and counts only) to the Controller. | "OK XT CODES DRY RUN" | Nothing to roll back. |
| X5 | Controller | Review the plan. Stop if the sign-in or the lookup query failed, a brake would fire, or a status looks wrong. | (Controller) | Nothing to roll back. |
| X6 | Work Claude | Capped first real run on one row (preferably an adopt of a hand-made code, addendum section 3). Before it: note row `<n>`'s values in the written columns (`Code valid until`, `Discount code`, `Code status`, `Code created in Shopify (SGT)`, `Shopify end date (SGT)`, `Message`, `Shopify customer ID`) for the rollback; tick Ready on row `<n>` only if the owner's OK names it. Stop (and untick row `<n>`) if any other row is ticked Ready, or if a dry run just before does not plan exactly one write, for row `<n>` only (G2 L3). Then `DRY_RUN` `false` in the live copy, one manual run, `DRY_RUN` back to `true`. Check the real run decided row `<n>` only; read back in Shopify admin (the code's uses, end date, combinations and customer) and row `<n>`'s written columns. | "OK XT CODES CAPPED RUN ROW <n>" | In Shopify admin, put an adopted code back to its noted settings or delete a new code. In row `<n>`, put every written column back to the value noted before the run (an empty one stays empty). Never touch the consultant's columns or his `Shopify end date check`. |
| X7 | Work Claude | Activate: `DRY_RUN` `false` in the live copy, activate, read back that the schedule is registered. Then bind the live `XB Daily Health` `WATCH` entry `REPLACE_WITH_XT_CODES_WORKFLOW_ID` to this workflow's id by the health workflow's own update procedure. Then hand the "how it works" note for the consultant to the Controller (the owner sends it). | "OK XT CODES ACTIVATE" | Deactivate; re-apply the health workflow backup; read back. |
| O2b | Owner (hand step) | Add the protected customer field Name and the `write_customers` scope to the app, and approve the new access on the store ("Customer write access" above). | (owner action) | Release a version without `write_customers`; on a scope removal Shopify keeps the old access until the app is reinstalled (a new token), so setting `ACCOUNT_CREATE_CAP` 0 is the quick stop. |
| X8 | Work Claude | Done 6 Dec 2026. After the account PR is merged and O2b is done: update the ACTIVE live workflow from the merged export by the live-update prompt (`mailbox/355`, private): never between 09:45 and 10:30 SGT; back up; change only the nodes this PR changes or adds, the connections and the three `Run Settings` items, keeping the live private values, credentials, `active` true and `DRY_RUN` false; read back by sha256; one manual dry run (`DRY_RUN` true, run, `false` again) whose plan shows `would CREATE customer and code`. | "OK XT CODES ACCOUNTS UPDATE" | PUT the backup back; read back; accounts already made stay (they are ordinary customers tagged `xt-traveller`). |

| X9 | Work Claude | After the every-15-minutes PR (owner, 8 Dec 2026) is merged: update the ACTIVE live workflow from the merged export by the live-update prompt (`mailbox/355`, private), the X8 pattern: only outside 09:00-21:50 SGT; back up; drift check against the X8 result; change only the nodes this PR changes or adds (the renamed trigger, five Code nodes, `Build Unexpected Alert`, the new `Unexpected Alert Once A Day`, the notes) and the connections, keeping the live private values, credentials, `active` true and `DRY_RUN` false; never send `staticData`; read back by sha256 and check the published trigger is the new cron; one manual dry run (`DRY_RUN` true, run, `false` again). | "OK XT CODES EVERY 15 MIN" | PUT the backup's nodes, connections and settings back (without `staticData`); read back. Codes and accounts already made stay. |
| X10 | Work Claude | After the no-phone slice S1 change (traveller phone on the code) is merged: update the ACTIVE live workflow from the merged export by the X9 pattern: only outside 09:00-21:50 SGT and with no running execution; back up; drift check against the X9 result; change only `Run Settings` `SHEET_LAYOUT` (the new `phone` role), `Check Intake Rows`, `Decide Code Writes`, `Check Code Writes`, `Build Sheet Update`, `Build Error Alert` and the three notes, keeping the live private values, credentials, `active` true and `DRY_RUN` false; never send `staticData`; read back by sha256. Then one manual dry run (`DRY_RUN` true, run, `false` again): report `phone_codes`, `phone_invalid`, `phone_sets`, `phone_skipped` and the `would SET traveller phone` rows (counts, row numbers and codes only). Then the capped first real run: one manual run (it writes at most 30 phones, and any code due, as a scheduled run would), and a second dry run whose plan has no `would SET traveller phone` row: that is the read-back that Shopify kept each metafield. Stop on any `phone_failed` or `phone_skipped` above 0 and report. | "OK XT CODES PHONE ON CODE" | PUT the backup's nodes, connections and settings back (without `staticData`); read back. Metafields already set stay (admin-only, read only by the XT till status tool when its code-phone switch is on); removing them is its own owner OK (one `metafieldsDelete` per code). |

**Live-update write gate:** the runs start every 15 minutes from 09:00 to 21:45 SGT. A run usually takes a minute or two, but with a slow Shopify it can take longer than 15 minutes, so the time window alone does not protect a write. From X9 on every live write to this workflow happens outside 09:00-21:50 SGT and only when the local API shows no running execution of it, checked just before each write: that check is what protects the X9 writes, and the window keeps them away from the scheduled starts (until X9 the daily run made the gate 09:45-10:30).

Agent UAT after X6 (Controller decides who): checkout tests on an existing staff test customer account (not logged in with the matching email, logged in, a different email must fail, a 4th use must fail, with the member code must not combine). Owner UAT after X7: the consultant adds a real row, and the next morning its code is in the sheet. Owner UAT after X9: the consultant ticks Ready on a real new row during the day, and within about 15 minutes its code (and, for a traveller without an account, "Account created ...") is in the sheet.

## Daily health

- `XB Daily Health` counts the `XT-CODES` `ERROR` rows of `xb_alert_email_log` in the 24 hours before the check (each problem key at most once a Singapore day, so it counts problems, not runs): WARN `xt_code_errors` under the n8n workflows job. It needs no id and stays at 0 until this workflow runs.
- Its `WATCH.n8n_workflows` entry `{ id: 'REPLACE_WITH_XT_CODES_WORKFLOW_ID', label: 'XT trip codes', errors: false, bind_later: true }` is skipped until X7 binds it; from then on an inactive or missing workflow is a FAIL.
- Details: `docs/daily_health_check.md`, "XT trip discount codes".

## Intake sheet script

The intake sheet has its own bound Apps Script (one simple `onEdit` trigger, no authorisation, no outside calls). It fills `Row no.` once when a guest name is entered and stamps `Participant no. on booking` once when the invoice is entered: the next number for that invoice, never reused. The workflow does not run it. Its source, apply and rollback steps are in [apps-script/xt_intake_sheet](../apps-script/xt_intake_sheet/README.md); a change to it is a live sheet change with its own owner OK.

- **One run at a time (fix found 1 Dec 2026):** typing several cells of a new row within about a second starts overlapping runs, and the script live on 1 Dec could then stamp participant no. 2 on a brand-new invoice ("Added 1", then "Replaced 1 with 2"). The fixed script takes the sheet's document lock (up to 15 seconds) around every run, reads the row and the stored numbers inside it, and flushes before it lets the next run in. It never stamps a row that already has a number, except the one kept from before: a row without a `Discount code` whose invoice is changed gets a new number for its new invoice.
- **Busy sheet:** a run that cannot get the lock writes no number. It leaves the note "Not filled yet: the sheet was busy ..." on a blank `Row no.` or participant no. cell it would have filled, or "Not updated yet: the invoice changed while the sheet was busy ..." on the participant no. of a codeless row whose invoice it changed. The next edit of any cell in that row fills or re-stamps it and removes the note. Meanwhile a `Ready` row with a blank participant no. is `CHECK_ROW` (never guessed); a row still holding an old invoice's number is `CHECK_ROW` only when that number duplicates one on the new invoice, so a noted row is edited again before `Ready` is ticked.

## Troubleshooting (Claude)

- First look for any email or health WARN: run it by hand with `DRY_RUN` on (above) and read the plan and `problems`.
- `token_failed`: the Shopify app is uninstalled, its secret was rotated, or the credential shape is wrong (above).
- `sheet_read_failed` or `sheet_write_failed`: the Google credential lost access, or the sheet moved; check the sheet ID and the account's access.
- `sheet_layout_changed`: a header named in `SHEET_LAYOUT` was renamed, deleted or doubled, or one of the automation's columns was moved in among the consultant's columns (or one of his into the automation's block). Put it back, or change `SHEET_LAYOUT` in a reviewed PR; moving columns within their own block or adding other columns is fine. The workflow does not guess columns.
- `lookup_failed` with `graphql_errors` on every row after a Shopify API change: the lookup query in `Check Intake Rows` needs a reviewed fix; nothing was written meanwhile.
- `write_failed`: read the row's code in Shopify admin. If it exists, the next run adopts it; if Shopify refused it, the row stays `ERROR` at every run until fixed (the email once a day; a retry of a code already counted today does not use the daily limit).

## Rollback and recovery

- Switch off: deactivate the workflow. Codes already made stay valid and unchanged.
- Stop making accounts only: set `ACCOUNT_CREATE_CAP` to 0 in `Run Settings` (live copy, by the live-update procedure). Rows without an account then wait as `NEEDS_SHOPIFY_ACCOUNT`. Accounts already made stay: find them in Shopify admin by the tag `xt-traveller`.
- A wrong code: change or delete it by hand in Shopify admin, then clear the row's automation cells and untick Ready, or fix the row and leave it for the next run.
- n8n keeps one small record, the day record (below), and no executions. A live update or re-import never sends `staticData` (a PUT without it keeps the stored record). If the record is lost anyway, the next run rebuilds the day's count from the rows the sheet shows made today, so the daily limit still holds (see the day record for what it cannot cover); a problem already emailed may be emailed once more.
- Back to once a day: revert this change by a reviewed PR and update the live workflow by the same procedure as X9.

## Traveller phone on the code (no-phone slice S1)

G0 no-phone (15 Dec 2026, `mailbox/355/20261215-1850-g0-xt-no-phone.md`, private); owner pick A the same day: store the phone on the discount code, never on the customer. The XT till status tool ([runbook](xt_till_status.md)) can count an in-store use only when it finds the traveller's AutoCount member record, and it finds it by phone (the member number); most travellers have no phone on Shopify (new accounts are made without one, owner rule 1 Dec 2026). The consultant's sheet already holds the WhatsApp number he sends the code to.

- **What:** for every made code, the workflow keeps the admin-only metafield `xb_xt.traveller_phone` (type `single_line_text_field`, no metafield definition, so no storefront access) equal to the row's `Phone (WhatsApp)` cell as the Singapore member number: exactly `65` and 8 digits, no `+`, spaces or dashes, the only form the till tool accepts (it counts anything else as `code_phone_invalid`). The till tool (no-phone slice S2) reads it when its own code-phone switch is on.
- **Which codes:** rows `DONE` or `ADOPTED` whose code cell is an `XT-INV...` code on that row only, with a `Shopify customer ID`, and not ended before today by the `Shopify end date (SGT)` cell. In Shopify the code must be a simple code locked to exactly that customer and not ended, else nothing is written (`phone_skipped`). Rows still to do are not checked: a new code gets its phone at the next run (within about 15 minutes).
- **Number rule:** the Singapore part of the member sync's phone rule (`directlocal/xb_member_sync.py`, `phone_member_no`; the tests share its vectors): `+65` and 8 digits starting 3, 6, 8 or 9 gives `65` and those 8 digits; such 8 digits alone get `65` in front; `65` and such 8 digits stay; spaces, brackets, dots and dashes are ignored. A cell holding a whole number reads as its digits. Anything else, a number from another country included (the till tool accepts only the Singapore form; Controller, 15 Dec 2026), is not written: counted (`phone_invalid`), never guessed, and treated as blank.
- **Writes:** one `metafieldsSet` per code when the number differs from the one stored, with compare-and-set (`compareDigest` of the value read, or none when there was none), and one `metafieldsDelete` when the cell is blank or not a phone and the code has one. At most 30 a run, in sheet order; the rest go at the next run, with no email. They are not travellers of the day: no code brake, no daily count, no `HELD`. No row, Message, customer or code setting changes. The Shopify app's `write_discounts` scope covers them (shopify.dev, Admin GraphQL 2026-10, `metafieldsSet`: the same access as changing the owner, here the discount); the first real run at X10 proves it.
- **Reads:** made codes are read with their metafield, 25 codes a request, at every run (a few requests a run).
- **Errors:** a read that failed or a write not confirmed is `phone_failed` (one email a day at most); the next run reads the codes again and retries. Group bookings where one number is on two travellers' rows are copied as they are: per the G0 plan, the till tool (S2) treats one number on codes of two different customers as no match.
- **Off:** set the `phone` role to `''` in `Run Settings` (live copy, by the live-update procedure): no phone is read or written, the requests are exactly as before S1.

## Day record (workflow static data)

The daily brake and the once-a-day emails share one record in the workflow's static data, key `xtDay`: `{ v: 1, day: "YYYY-MM-DD" (SGT), used, codes, alerted }`. It holds no names, emails or ids: `codes` are the code names (for example `XT-INV000123-02`) of the travellers given a Shopify write today, `used` their count, `alerted` the problem keys already emailed today.

- `Decide Code Writes` reads it, holds the rows past 30 travellers (the daily limit, `daily_limit` in the dry-run `summary.day_held`) and adds the code names it sends to Shopify. A new traveller's account and code count once. A retry of a code name already on today's record (after an `ERROR`) does not count again. A dry run counts nothing, and held rows count nothing.
- **Durable floor (G2 R1, Controller 8 Dec 2026):** `Check Intake Rows` counts the rows that are `DONE` or `ADOPTED` with a created time (`Code created in Shopify (SGT)`) of today, and `Decide Code Writes` uses the larger of that count and `used`, and saves it. So a record lost (n8n stopped during a run, a failed save) or overwritten by an overlapping run heals at the next run. It counts rows, so an adopt that needed no Shopify write counts too (the safe side), and a made row deleted from the sheet no longer counts. Without a `made` column the floor is 0.
- **What the floor cannot cover:** two runs deciding at the same time. n8n starts a run every 15 minutes even while the last one is still running, so this happens only when a run takes more than 15 minutes (a slow Shopify; a run usually takes a minute or two). Each of those runs is still capped at 30 code writes, so the day can pass 30 by at most one run's writes. Both runs may plan the same row: Shopify then refuses the second code (or customer) as taken, that row shows `ERROR` with a `write_failed` or `account_failed` email, and the next run adopts the code (never a second one). An alert may then be emailed twice that day. Also, a code whose sheet write-back failed in a run whose record was lost too counts only once its row shows `DONE`.
- Rows the daily limit holds are looked up in Shopify and their `HELD` cells rewritten at every run until the next day (up to 52 times): harmless reads, not a fault.
- `Build Error Alert` and `Unexpected Alert Once A Day` read it and add the keys they email.
- A record from another day starts the day afresh. A record for today that cannot be read counts as full (no more writes today, one `day_record_unreadable` email) and as nothing emailed yet.
- **Held since (`xtHeld`, Controller 8 Dec 2026):** a second static-data key, `{ v: 1, since: { <code name>: "YYYY-MM-DD" } }`, keeps for each code name `HELD` at the last run the Singapore day it was first held (code names only). `Decide Code Writes` rewrites it at every real run with the rows held now, so a row that went, was unticked or turned `ERROR` drops out. A waiting row that was in it with a day two or more days ago is `queue_stuck`. A record that cannot be read starts afresh (its rows count from today, so the email can come up to two days later). A dry run shows the count as `summary.stuck` and saves nothing.
- n8n saves static data only after a scheduled run (also one that ends as failed), never after a manual run (checked against n8n's source at tag `n8n@2.48.5`: `processSuccessExecution` passes changed static data to the `workflowExecuteAfter` hook, which saves it unless the mode is `manual`). A manual real run (as at X6) therefore writes no record and marks no email as sent; the rows it made count toward the day through the floor once the sheet shows them made.
- The Schedule Trigger keeps its own entry in the same static data; it is n8n's, not part of this record. After X9 its key `node:Every 15 Min 09:00-21:45 SGT` appears among the static data's top-level names at the first scheduled run, which proves the new schedule fired even when no row waits (if n8n runs the trigger through its newer schedule path, the key may not appear: then the first real row or the owner UAT proves it).
- To read it: `GET /workflows/<id>` on the local API and look at `staticData.global.xtDay` (counts and code names only).

## Tests

`tests/test_xt_trip_discount_codes_workflow.py` (run by `.github/workflows/xt-trip-discount-codes-tests.yml`) executes the committed Code nodes, IF expressions and the shared sender's own `Validate Alert Request` with Node against fake sheets and fake Shopify answers (`example.com` emails, fake invoice numbers). Nothing live is contacted.

The traveller phone tests share their number vectors with the member sync's `phone_member_no` (they import it), so the CI job also runs when `directlocal/xb_member_sync.py` changes.

`apps-script/xt_intake_sheet/tests/` (run by the same CI job) runs the intake sheet script on a fake sheet with overlapping `onEdit` runs; see its README.
