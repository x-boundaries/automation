# Weekly and monthly sales by channel

Two sales emails, built from the nightly AC2 sales files as tier 2 staff reports for the shared accounts notice sender:

- **Weekly, All channels:** every Monday, for the week to last Sunday.
- **Monthly, All channels:** on the first Monday from the 3rd, for the month just closed: 12 months of sales and a brand breakdown ([The monthly email](#the-monthly-email)).

Until the owner switches a report to staff, it goes to the operations inbox only.

Four more weekly emails, **Shopify**, **MG POS**, **JBM POS** and **Marketplace** (Shopee and Lazada), are built in but off (owner decision, 22 Dec 2026). The setting [`channel_emails`](#the-four-channel-emails-off-by-default) turns all four back on.

**Status (24 Dec 2026):** live every Monday at 09:00 SGT, to the owner's mailbox only.

- **What runs:** the task `\XB\XB-SalesWeekly` (since 7 Dec 2026), the n8n workflow **Sales Reports - Send** (still called `Sales Weekly - Send Report` in n8n until its next update) and the shared accounts notice sender.
- **Real emails:** since 19 Dec 2026 all five weekly kinds are in the sender's `live_kinds`; the owner's mailbox stands in for every recipient until the owner names them.
- **Still five emails a week:** the task runs from a clone made before the single All channels email. That email, the monthly email and the renamed workflow are **built, not live yet**: they start when the task moves to a newer clone and the n8n workflows are updated ([install steps](#install-each-step-needs-its-own-owner-ok), [monthly email steps](#monthly-email-live-steps)).
- **When it did not run:** from step HJ1 of the [daily health check](daily_health_check.md#report-jobs-that-did-not-run) on (built, not live yet), the next 07:30 health email says so.

## What it does

| | |
|---|---|
| Runs | Server PC, task `\XB\XB-SalesWeekly`: Mondays 09:00, again at 10:00, 11:00 and 12:00 (a missed Monday runs at the next logon) |
| Script | `scripts/sales_weekly.py run --config <settings file outside the clone>` (standard library only) |
| Reads | The Drive for desktop copies of the S2 delivery folders. Finance folder: `last_run_status.json`, `latest_manifest.json`, `sales_margin_feed.json.gz` when the manifest lists it, else `sales_margin_feed.json` (the same feed; only `as_of_local`, `data_from`, `stores` and each month's platform `status` and `changed_since_final`); for the monthly email also `sales_item_days.json.gz` (each item's brand, net sales per day and discounts on no item; the file holds cost, which is never read). Sales folder: every `sales_lines_<YYYY-MM>.csv` the manifest lists |
| Writes | Only its own record folder: `sales_weekly_state.json` (what was sent or alerted per week and per month), `sales_weekly_<week end>.json` and `sales_monthly_<YYYY-MM>.json` (the last run's outcome and the built reports). Nothing in Drive, AutoCount or the repository |
| Sends | One POST per report to the n8n webhook on `127.0.0.1` (Header Auth, secret from Windows Credential Manager). **Sales Reports - Send** hands each report to the accounts notice sender. Python never sends email |
| Week | The last complete Monday-Sunday week before the run day (a Tuesday run by hand still reports the week to the last Sunday) |
| Month | The calendar month just closed, on the first Monday from the 3rd (`monthly_from_day`), right after the weekly email and from the same read. A month not sent that day goes the next Monday, up to the 20th; after that, by hand |

### Checks (all or nothing)

Every check must pass, or no report is built for anyone that week ("held"):

1. The three finance files and every needed CSV are there (`files_missing`) and readable, in the expected shape (`unreadable`).
2. The run status and the manifest say `success` (`run_failed`).
3. The status, manifest and feed carry the same `as_of_local`; it is after the end of Sunday, not in the future and at most `max_data_age_hours` (30) old; the feed's newest week ends last Sunday (`stale_data`).
4. The feed's and every CSV's SHA-256 equal the manifest; each month the nightly job read has the manifest's row count and SubTotal sum, fees included (`tie_out`, channel `files`). This catches a half-synced Drive copy.
5. Every marketplace line names Shopee or Lazada, so Shopee + Lazada = the feed's marketplace (`tie_out`, `marketplace`).
6. For each of `mg_pos`, `jbm_pos`, `shopify`, `marketplace`, every week and month in the feed: the CSV's net sales (to the cent), documents and return documents equal the feed (`tie_out`, that channel).
7. Every built report passes the tier 2 renderer check (`report_invalid`, channel `report`; a bug, so the run also exits 1). The task has no Node, so it runs a Python copy of the shared renderer's `xbReportProblem` (`n8n-workflows/shared/xb_email_render.js`); a test runs the real renderer over the same reports so the two cannot drift.

A held week posts **one** held event, and only from the final attempt (12:00 on the Monday after the week, or any later run), once per hold code per week. Earlier Monday runs just wait for late data. An unreadable state file is held as `unreadable` / `state` and is never overwritten.

The monthly email needs all of these except check 7 on the weekly report, plus its own. A fault here holds only the monthly email; the weekly one still goes:

8. The files were read after the month ended (`stale_data`, `files`), and the feed holds the month and the one before (`files_missing`, `files`).
9. `sales_item_days.json.gz` is in the manifest and the folder (`files_missing`), has the manifest's SHA-256 (`tie_out`), comes from the same run (`stale_data`) and has the expected shape (`unreadable`), all `files`.
10. For the month and the one before, each channel's sales by brand add up to that channel's sales lines, to the cent (`tie_out`, `brands`).
11. The built monthly report passes the same renderer check (`report_invalid`, `report`).

A held month is alerted like a held week: from 12:00 on the Monday, once per hold code per month. When the weekly checks themselves fail, both are held and each sends its own alert.

### Events sent to n8n (`xb.sales_weekly.v1`, `xb.sales_monthly.v1`)

| Key | Value |
|---|---|
| `schema`, `event` | `xb.sales_weekly.v1`, `sales_weekly` |
| `run_id` | `sw-<local time>-<6 hex>` |
| `week_end` | `YYYY-MM-DD` (a Sunday) |
| `outcome` | `send` or `held` |
| `hold_code` | `null` on send; else `files_missing`, `unreadable`, `run_failed`, `stale_data`, `tie_out`, `report_invalid` |
| `held_channel` | `null` on send; else `mg_pos`, `jbm_pos`, `shopify`, `marketplace`, `other`, `files`, `state`, `report` or `brands` (monthly only) |
| `notices` | `send`: exactly one `{kind, ref, short, lines, report}`; `held`: empty |

The monthly event has the same keys, except: `schema` `xb.sales_monthly.v1`, `event` `sales_monthly`, `run_id` `sm-<local time>-<6 hex>`, and `month` (`YYYY-MM`) in place of `week_end`. Its one kind is `SALES_MONTHLY_ALL`, `ref` `month:<YYYY-MM>`.

A weekly run sends one kind, `SALES_WEEKLY_ALL`. With `channel_emails` on it sends five, in this order (the summary last, so it sits on top in the inbox): `SALES_WEEKLY_SHOPIFY`, `SALES_WEEKLY_MG`, `SALES_WEEKLY_JBM`, `SALES_WEEKLY_MARKETPLACE`, `SALES_WEEKLY_ALL`. `ref` is `week:<week end>`, so the sender's `<kind>:<ref>` duplicate rule holds each email once. A kind is marked sent only after a 2xx answer; a failed POST (no answer, non-2xx, no secret) is retried on the next run and the kinds already accepted are not resent. The SW2 webhook answers 2xx only when the sender accepted that notice (sent, or held as a duplicate); see below.

## The n8n side: Sales Reports - Send

[`n8n-workflows/sales_weekly_send.workflow.json`](../n8n-workflows/sales_weekly_send.workflow.json), inactive until install step W2.

- **What starts it:** the task's POST to `http://127.0.0.1:5678/webhook/<path>` with the Header Auth header. A request that came through the public proxy (any of the headers `cf-ray`, `cf-connecting-ip`, `cf-ipcountry`, `cf-visitor`, `x-forwarded-for`, `x-forwarded-host`, `x-forwarded-proto` or `x-real-ip`) gets 404: only a caller on this PC is served.
- **Check:** the event must match the table above exactly (one notice per `send` event, a Sunday `week_end` 1-8 days ago or a `month` that is last month, both in Singapore time, a kind that belongs to that event, the notice's `ref` = `week:<week end>` or `month:<month>`, a report that passes the sender's own report check). Anything else is a 400 with a fixed `SALES_*` reason and nothing is sent. The event has no recipient field, so a caller can never choose who gets an email.
- **Send:** one call to `XB Accounts Notice Email` with the notice's kind, ref, short, lines and report. That sender holds the recipients by role (DIRECTOR and SALES_LEAD, cc OWNER, Reply-To OWNER), test mode, the `<kind>:<ref>` duplicate rule, the Gmail API send and its own log rows (`ACCOUNTS-TEST` or `ACCOUNTS`).
- **Test mode:** a sales kind goes for real only when the sender's `test_mode` is false **and** the kind is in its `live_kinds`. Until then each report is a `[XB sales TEST] Weekly sales <short>` email (`short` is the report title, for example `Shopify week to 6 Dec: S$12,341 net sales, +8.1%`) to the operations inbox only (the owner's), or `[XB sales TEST] Monthly sales <short>` for the monthly one, whose first line names the roles it would go to. Owner rule (6 Dec 2026): every report goes to the owner only until the owner OKs a switch.
- **Held:** one call to `XB Ops Alert Email` (system `AC2-SALES`, severity `ERROR`, key `sales_weekly_held:<hold code>` or `sales_monthly_held:<hold code>`) with fixed lines naming the week or month, the reason, the part and the run id. No staff email.

| Answer | When | The task |
| --- | --- | --- |
| 200 | sent, held as a duplicate of one already sent, or the held alert sent or folded | marks that report sent |
| 503 | the send failed or was flood-held (the sender logged it) | tries again next hour |
| 422 | the sender refused the call (a contract bug) | tries again next hour |
| 502 | the call failed (for example the sender is unpublished) or answered outside its contract | tries again next hour |
| 400 | the event broke the contract | tries again next hour |
| 404, 500 | through the proxy; an internal error | tries again next hour |

On 422 and 502, **Log Send Problem** adds one `SALES-WEEKLY` `send_failed` row to `xb_alert_email_log` (code `rejected`, `call_failed`, `error` or `unknown`), so the daily health check counts it; the senders log the 503 cases themselves. No executions are saved: the webhook item holds the Header Auth secret and the report holds sales figures.

Placeholders, set only in the local import copy or the n8n editor: `REPLACE_WITH_SALES_WEEKLY_WEBHOOK_PATH` (a new private path, also the end of the task's `send.webhook_url`), `REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID`, `REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID`, `REPLACE_WITH_ALERT_LOG_TABLE_ID`. The Header Auth credential is bound on the webhook in n8n only; its value is the Credential Manager secret from W1 (compared by hash, never printed).

## The reports

All money is ex-GST Singapore dollars, written `S$12,341` (tiles and the subject) or `S$12,341.50`, the sign in front (`-S$420.00`); table columns are headed `S$` or `Net (S$)`. Item names are folded to printable ASCII and cut to 60 characters. No cost or margin is read into any output; no document number, customer, outlet or location code appears. Shopify order names appear only in the Shopify email's refund table.

### All channels

- **KPI tiles:** All channels, Stores, Online, Online share.
- **By channel:** MG POS, JBM POS, Shopify, Shopee, Lazada, Other / wholesale and **Total**, for the two weeks and the change. The week columns are headed with their dates, for example `14-20 Dec` and `7-13 Dec`, or `30 Nov-6 Dec` across two months.
- **Month to date by channel:** the same rows from the 1st of the month the week ends in to that Sunday, for example `Dec to 20th` (`Jan 2027` when the Sunday is the month's last day). A week across two months counts only the new month's days here. **Target** (`Dec target`) and **Of target** show `-` until there is a target source.
- **Last 8 weeks** and **Month by month** as Stores / Online / All, then **Share of sales this week**.

### The monthly email

All channels for one closed month, for example `All channels Dec 2026: S$12,341 net sales, +8.1%` (made-up figures). Subject: `[XB sales] Monthly sales <title>`.

- **KPI tiles:** as the weekly email, against the month before.
- **By channel:** the weekly rows, for the month, the month before and the change.
- **Against target:** each channel's net sales with **Target** and **Of target**. Both show `-` until there is a target source.
- **Last 12 months** as Stores / Online / All, newest first, with a bar on All and a line saying where the month ranks. AutoCount 2 data begins in Aug 2026, so until the Jul 2027 report it is headed `Month by month since Aug 2026` and shows the months there are. Older AutoCount 1 sales have no channel and are never added in.
- **By brand:** the 20 largest brands of the month against the month before, the rest in one `Other brands` row with their number, `Not on an item (discounts)` when a document's discount belongs to no product, and **Total**, which equals the By channel total. The brand is the item's brand in AutoCount today, so a corrected brand also moves past months. Items with none are one row, `Brand missing in AutoCount`; AutoCount's Default Item reads `Product not matched in AutoCount` ([Brand](autocount2-automation/sales_margin_runbook.md#brand)). To fit a phone (360 px), this table is in whole dollars, a name in capitals with a word of 9 letters or more is shown in title case, and a change from 100% has no decimal, up to `>999%`.
- **Also this month:** shown only when one applies: last month's figure changed by S$1.00 or more since its email, marketplace months still provisional, or documents changed in AutoCount after a month was final (those changes are not in the figures).

### The four channel emails (off by default)

To turn them on, set `"channel_emails": true` in the settings file: the next run sends all four as well as All channels (if All channels already went that week, only the four). To turn them off, set it to `false` or take the key out. `check` prints the kinds a run would send.

The key is refused (`settings_keys`) by a clone from before it existed, so take it out before moving the task back to one.

| Email | This week against last week | KPI tiles | Channel section |
|---|---|---|---|
| Shopify | Gross sales; Discounts; Adjustments on invoices (when not 0); Other invoice lines (when not 0); Refunds (credit notes); **Net sales**; Shipping; **Net receipts**; Orders; Average order | Net sales, Orders, Average order, Refunds | Refunds and adjustments this week (Order, Date, Type, S$), up to 24 rows plus "and N more". A row is flagged "also adjusted on invoice" when the order has an invoice adjustment and a credit note for the same amount |
| MG POS | Sales before returns; Returns; Other adjustments (when not 0); **Net sales**; Receipts; Average sale; Units; Days with no sale | Net sales, Receipts, Average sale, Units | Top brands |
| JBM POS | as MG | Net sales, Receipts, Average sale, Days with a sale | Top brands, or "No JBM store sales this week" |
| Marketplace | Sales before vouchers; Vouchers and discounts; Returns (credit notes); **Net sales**; Platform fees; After fees; Orders; Average order | Net sales, Orders, Average order, Platform fees | By platform (Shopee, Lazada, Total) |

Every channel email also has: the last 8 weeks (newest first, bar against the largest week), month by month since the data starts (the current month as "Dec (to 6th)") and the top 8 items (from the feed).

### Every email

Every weekly email (and the monthly one, with its month in place of the week) is table-first (the shared sender's E1 layout):

- **Title and subject:** the outcome with the week's date, for example `Shopify week to 6 Dec: S$12,341 net sales, +8.1%`, or `JBM store week to 6 Dec: no sales`. The change is left out when there is no base. The same text is the notice's `short`, so the subject is `[XB sales] Weekly sales <title>`.
- **Status badge:** `INFO` (a weekly report needs no action).
- **Also this week:** a short list shown only when one of these applies: last week's figure was restated (below), Shopify orders whose refund may be counted twice ("also adjusted on invoice", below), or marketplace months still provisional. The All channels email carries all three; it names every provisional month in its month table. Figures already in the tiles and tables are not repeated in words.
- **One note** in the small print: the basis, when S2 read AutoCount and `Definitions: sales_weekly.md` (this page), for example `Ex-GST, AutoCount till receipts, as read at 02:41 on Mon 7 Dec. Definitions: sales_weekly.md`.

### Definitions

| Figure | Definition |
|---|---|
| Net sales | SubTotal of every non-fee line of the channel dated in the week (the S2 feed's definition; ties to the feed to the cent) |
| Documents (receipts, orders) | Documents whose non-fee total is above 0; return-only documents are left out |
| Average sale / order | Total of those documents / their number. Shopify: net receipts / orders (the Apps Script definition) |
| Stores: Sales before returns / Returns / Other adjustments | Lines with quantity above / below / equal to 0 |
| Shopify: Gross / Discounts / Adjustments / Other invoice lines / Refunds | Invoice product lines with quantity above 0 / invoice discount lines not in `shopify_adjustment_item_codes` / those that are / invoice product lines with quantity 0 or below / all credit-note lines |
| Shipping (Shopify), Platform fees (marketplace) | The channel's fee lines; never sales |
| Change | (this - prior) / prior, 1 decimal. A change that rounds to zero is `0.0%`, with no sign. Prior 0 and this above 0: "new"; otherwise no base: "-". Two negative figures compare by size. KPI pills: `+ new`, `= flat` (within 1%) |
| Month to date | Net sales dated from the 1st of the month the week ends in to that Sunday; the Total equals that month's row in Month by month |
| Prior week, prior month | From the same (today's) files, so late documents count in both |
| Restated | When last week's figure for that email differs by S$1.00 or more from what was sent last week (state file), one line under "Also this week" says so |
| Stores: returns and exchanges | Net sales are after till discounts and returns. A return counts on the day it is processed; an exchange shows the returned item under Returns and the new item under Sales |
| Shopify basis | AutoCount: invoices on the order day, refunds on the credit-note day, ex-GST. It differs from the live Shopify report by refund timing and shipping GST. Net sales leave out shipping; Net receipts = net sales + shipping |
| "Also adjusted on invoice" (Shopify) | The order has an invoice adjustment and a credit note for the same amount: a possible double count, being checked with finance |
| Provisional months (marketplace) | Can still change: Shopee is final from the 10th of the next month, Lazada after its re-save window |
| Stores / Online (All channels) | Stores = MG and JBM tills. Online = Shopify, Shopee and Lazada. All also includes Other / wholesale |
| JBM POS | JBM has only a few receipts a week, so one receipt more or less moves its figures a lot |
| Year on year | Starts Aug 2027 (AutoCount 2 data begins Aug 2026). No cost or margin is in these emails |

## Owner questions: decisions and defaults

1. **Shopify scope (owner decided, 7 Dec 2026):** all Shopify orders (the Shopify customer account at any stock location, including HQ-booked ones); most orders should be booked at the XB01 Shopify location.
2. **Other / wholesale (owner decided, 7 Dec 2026):** a summary row in the All-channels email only, no email of its own.
3. **Suspected double-counted refunds (default):** flagged (a bullet, and refund table rows in the Shopify email), never corrected; figures stay equal to AutoCount.
4. **Shopify reconciliation (default):** an offline command run by hand during the two test weeks and then on request; nothing runs it on a schedule.
5. **One email (owner decided, 22 Dec 2026):** only All channels is sent; the four channel emails are switched off, not deleted. Target cells show `-` until targets exist.
6. **Monthly email (owner decided, 22 Dec 2026):** a separate monthly All channels email with 12 months and a brand breakdown; every new email goes to the owner first.

## Shopify reconciliation (offline, private)

```
python scripts/sales_weekly.py recon --sales-folder <copy of the sales folder> --week-end 2026-12-06 \
    --shopify-orders <orders.json> [--apps-script <figures.json>] --adjustment-code <code> --out <private file>
```

- **Orders file** (`xb.shopify_orders_week.v1`): `{"schema", "week_end", "orders": [...]}`; each order exactly `name`, `created_at_sgt`, `subtotal` (after discounts, GST-inclusive), `total_tax`, `shipping`, optional `cancelled`, `edited`, `refunds` (`[{created_at_sgt, amount}]`). Unknown keys are refused at every level, so no customer field can come in. Pull it read-only through the Shopify connector into a private scratch folder.
- **Apps Script file** (optional, `xb.shopify_apps_script_week.v1`): any of `orders`, `gross_sales`, `discounts`, `refunds`, `net_sales`, `shipping`, `net_receipts`.
- **Output:** a Markdown report (refused inside the repository clone) with AutoCount net receipts against Shopify's own orders, every difference in one bucket (R1 double count, R2 refund timing, R3 edited order, R5 zero-rated, R6 cancelled before invoicing (the part Shopify refunded pairs off there with its refund; a part Shopify kept, for example a cancellation fee, never reached AutoCount and goes to U; never listed as missing), R8 rounding, U unexplained), the order-set check and, with the Apps Script file, the week-level comparison with the R4 shipping-GST basis and the remainder. Verdict FLAG when an order is missing either way, when the unexplained amount is over max(SGD 10, 0.5%), or when the Apps Script remainder is over max(SGD 25, 1%). The console prints only the verdict flags.
- Not covered: the Aug-to-date cumulative check (needs every order since Aug; run week by week instead).

## Settings

Copy `config/sales_weekly.example.json` to a file **outside the clone** and fill in every `REPLACE` value. `check-settings` refuses anything else.

| Key | Rule |
|---|---|
| `finance_folder`, `sales_folder`, `record_dir` | Full local paths (no network share, no `..`); `record_dir` is refused inside the repository clone (the record holds the full reports) |
| `max_data_age_hours` | 6-72 (30) |
| `final_attempt_hour` | 9-23 (12): from this hour on the Monday after the week, a held week is alerted |
| `shopify_adjustment_item_codes` | 1-10 item codes of the Shopify invoice adjustment line (the real code only in the local file) |
| `channel_emails` | Optional: `true` also sends the four channel emails; `false` or no key sends All channels only |
| `monthly_from_day` | Optional, 2-14 (3): the monthly email goes on the first Monday from this day of the month |
| `send` | `enabled` (false in the example; switched on at step W3); `webhook_url` must be `http://127.0.0.1:<port>/webhook/<path>` (or `localhost`); `auth_header_name`; `secret_credential_target` (a generic Windows credential, read with CredRead, never printed); `timeout_seconds` 5-30 |

## Commands and exit codes

| Command | Does |
|---|---|
| `check-settings --config F` | Validates the settings file only |
| `check --config F [--month YYYY-MM] [--write-event FILE]` | Reads and checks, prints the verdict and the kinds a run would send (no figures); the monthly email's verdict is under `monthly` on a day it is due. Posts and records nothing. `--write-event` writes the built event with the reports to a private file outside the clone (for agent UAT and renderer checks) |
| `run --config F [--month YYYY-MM]` | The scheduled run |
| `--month YYYY-MM` on either | Only the monthly email, on any day; it must be last month (else `month_not_last_month`, exit 2). A month already sent is not sent again |
| `recon ...` | The reconciliation above |

Exit 0: sent, already sent, or held. Exit 1: a POST failed or a report failed the renderer check (the next run retries). Exit 2: settings invalid. Exit 3: internal error (one closed code, no detail in the task log).

The state and record files are written to a temporary file, then moved into place. On Windows a sync client, the virus scanner or the search indexer can hold the target file for a moment; the move is then retried, 5 tries in all over about 1.5 seconds. A lock that does not clear in that time still ends the run with exit 3, and the next run carries on from the state file (a report already accepted is not sent again).

## Install (each step needs its own owner OK)

Preconditions: this slice and SW2 merged; the tier 2 email renderer merged; `XB Ops Alert Email` live.

1. **W1 "OK sales weekly W1":** pinned clone `C:\XB\golive\automation-sales-weekly-<sha7>` at the merge commit; settings file outside the clone; create the Header Auth secret in Credential Manager (compared by hash only, never printed); `install_sales_weekly_task.ps1 -DryRun`, then register (created disabled); `sales_weekly.py check` prints `send` with `SALES_WEEKLY_ALL` only; add `XB-SalesWeekly` to the daily health `known_tasks`.
2. **W2 "OK sales weekly W2":** the n8n side, through the local API `http://127.0.0.1:5678/api/v1` from import copies under `.tmp/`.
   - `XB Accounts Notice Email` from this version of the file: if it is not live yet, its own live steps 1 and 2 ([accounts_notice_email.md](accounts_notice_email.md)); if it is, back it up and update it, keeping its settings and adding `live_kinds` (empty, or the accounts kinds already in real mode, so they stay real), `sales_lead` and `owner` (placeholders), then publish and read back.
   - `Sales Reports - Send`: fill the four placeholders, import inactive, bind the Header Auth credential, read back (inactive, MCP off, both save-data settings `none`), publish, and wait until the webhook answers (n8n registers it a moment after publishing).
   - Set the task's `send.webhook_url` to `http://127.0.0.1:5678/webhook/<path>` in the settings file; `check-settings` passes. `send.enabled` stays false.
3. **W3 "OK sales weekly W3":** switch `send.enabled` on and do one `run` by hand: one `[XB sales TEST] Weekly sales All channels ...` email to the operations inbox (the owner's address) only, no Cc, in the staff report layout (Show original: a `text/plain` and a `text/html` part); one `ACCOUNTS-TEST` `sent` row and no `SALES-WEEKLY` row; the run's summary lists `SALES_WEEKLY_ALL` as sent, and a second `run` says `already_sent`. Then the reconciliation for the same week, run from a clone at or after the SW2 merge commit (the W1 pin `d65e7b2` has the old R6 rule; repin the task to the SW2 merge at W2, or use a second pinned clone).
4. **W4 "OK sales weekly W4":** enable the task; two Mondays in test mode, reconciliation after each (from the same SW2-or-later clone as W3).
5. **W5 "OK sales weekly live <kind>":** one kind at a time (`SALES_WEEKLY_ALL` first): add it to the sender's `live_kinds` (with `test_mode` false and `director`, `sales_lead`, `owner` filled). Each real email goes to DIRECTOR and SALES_LEAD, cc OWNER, subject `[XB sales] Weekly sales <title>`, for example `[XB sales] Weekly sales All channels week to 6 Dec: S$12,341 net sales, +8.1%`.

**Moving the task to a new version (repin):** before Monday 09:00, make a pinned clone `C:\XB\golive\automation-sales-weekly-<sha7>` at the merge commit, then run `scripts\xb_repoint_task_clone.ps1 -TaskName XB-SalesWeekly -NewRepoRoot <clone> -BackupDir <private backup folder>`, first as it is (a dry run), then with `-Apply`. Then `sales_weekly.py check --config <settings file> --write-event <private file>` from the new clone prints `send` and `SALES_WEEKLY_ALL` only. The settings file needs no change. **Undo:** the same script back to the old clone, with no `channel_emails` key in the settings file; the state file works both ways. A clone from before the one-email change sends the four channel emails again, also for a week whose All channels email already went if it runs that week.

### Monthly email: live steps

n8n first, so it accepts the monthly event before the task can post one. Each step needs its own owner OK. Not on a Monday between 08:30 and 12:30, and all three before Mon 4 Jan 2027, 09:00.

1. **C1, the sender:** back up the live `XB Accounts Notice Email` (private folder, note its SHA-256) and check it against the last merged file (only the private values may differ). Update it from this version through the local API, keeping `Notice Settings` as it is: `live_kinds` unchanged, so `SALES_MONTHLY_ALL` stays in test. Publish and read back.
2. **C2, the send workflow:** the same for `Sales Weekly - Send Report`, which becomes `Sales Reports - Send`: keep the webhook path, the two workflow IDs, the table ID and the Header Auth binding. Publish, wait until the webhook answers, read back.
3. **C3, the task:** move it to a pinned clone of the merge commit ("Moving the task to a new version" above). The settings file needs no change. Then, from the new clone, `sales_weekly.py check --config <settings file> --month <last month>` prints `send` and `SALES_MONTHLY_ALL`. A task moved by 28 Dec 2026 sends no Nov 2026 email by itself.
4. **Optional, a first look for the owner:** `sales_weekly.py run --config <settings file> --month <last month>` once: one `[XB sales TEST] Monthly sales All channels ...` email to the operations inbox only, and `already_sent` on a second run.
5. **Mon 4 Jan 2027:** the 09:00 run sends the weekly email, then the first scheduled monthly one (Dec 2026), both to the operations inbox. `SALES_MONTHLY_ALL` goes to staff only by adding it to `live_kinds`, on the owner's OK for that kind.

**Undo**, in reverse: move the task back to the old clone (first take `monthly_from_day` out of the settings file if someone added it; the old clone refuses it), then restore the send workflow, then the sender, from their backups. The state file works both ways. To stop only the monthly email, move the task back; the two workflows can stay as they are.

The installer never changes a task that exists, so the live task keeps its old description in Task Scheduler. That is text only.

Rollback: disable the task (`Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-SalesWeekly'`); nothing else depends on it. A sales kind back to test: take it out of `live_kinds`. Stop the n8n side: unpublish `Sales Reports - Send` (the task's POSTs then fail and retry; nothing reaches anyone).

## Failure and recovery

| You see | Means | Do |
|---|---|---|
| An `[XB alert] AC2-SALES` email with key `sales_weekly_held:<code>` | No weekly email went out: see [A held week](#a-held-week) | Fix the cause, then run the task by hand once |
| An `[XB alert] AC2-SALES` email with key `sales_monthly_held:<code>` | No monthly email went out: see [A held month](#a-held-month) | Fix the cause, then run that month by hand once |
| Some emails arrived, others not (only with `channel_emails` on) | A POST failed for those kinds | The next hourly run retries them; or run by hand |
| The daily health email says that "Weekly sales report" did not run, is disabled or ended with an error | The PC or the task was off on Monday, or a run crashed or could not send | See why, then start the late run through the task: `Start-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-SalesWeekly'`. Not from a console: the task would not count that run, and the row would stay |
| `held` `unreadable` / `state` | The state file is damaged | Look at `sales_weekly_state.json` in the record folder; fix or move it aside (the sender's duplicate rule still stops a resend) |
| `tie_out` with a channel | The CSV and the feed disagree for that channel | Usually a Drive sync caught mid-way: wait for the next S2 run; if it repeats, check the S2 run status |
| The daily health email counts a failed alert email and the log has a `SALES-WEEKLY` row | n8n could not hand a report to a sender (code `call_failed`: a sender unpublished; `rejected`: a contract bug) | Publish the sender again, or report the code to the automation programme; the task retries hourly until 12:00, then run it by hand |

### A held week

The alert's last line reads `Code: <hold code> | Part: <part> | Run: <run id>`. No sales email went to anyone for that week.

| Code | Usual cause | Fix |
| --- | --- | --- |
| `stale_data` | The 02:40 S2 sales extract did not run, or Drive for desktop has not synced it yet | Check the S2 run status and the Drive sync |
| `files_missing`, `unreadable` | A file is missing or damaged in the Drive copy (part `state`: the task's own state file) | Wait for the sync, or see the `unreadable` / `state` row above |
| `run_failed` | The last S2 run failed | Fix the S2 run (its own alert names why) |
| `tie_out` | The files disagree (part: the channel, or `files` for a half-synced copy) | Wait for the next S2 run; if it repeats, check the S2 run |
| `report_invalid` | A built report failed the email check: a bug | Report it to the automation programme with the run id |

Then run `sales_weekly.py run --config <settings file>` by hand once: it sends the week to last Sunday when the data is good. The same code is alerted once per week.

### A held month

The alert names the month and the same kind of code. The weekly email is separate and may have gone out. The codes mean the same as for a week, with two more causes:

| Code | Part | Cause | Fix |
| --- | --- | --- | --- |
| `tie_out` | `brands` | The per-item file and the sales lines disagree for a channel | Wait for the next S2 run; if it repeats, report it to the automation programme with the run id |
| `stale_data`, `files_missing`, `unreadable`, `tie_out` | `files` | `sales_item_days.json.gz` is missing, damaged, half-synced or from another run, or the month is not in the feed | Check the S2 run status and the Drive sync |

Then run `sales_weekly.py run --config <settings file> --month <YYYY-MM>` by hand once, before the next month ends. Left alone, the task tries again the next Monday up to the 20th.
