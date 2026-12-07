# Weekly sales by channel

Five weekly sales emails, built every Monday from the nightly AC2 sales files: **All channels**, **Shopify**, **MG POS**, **JBM POS** and **Marketplace** (Shopee and Lazada). Each is a tier 2 staff report for the shared accounts notice sender. Until the owner switches a channel on, every email goes to the operations inbox only.

Status: slice SW1 (this page's script, installer and reconciliation) is **built, not installed**. SW2 (the n8n send workflow and the five sender kinds) and SW3 (the daily health check watching it) come next.

## What it does

| | |
|---|---|
| Runs | Server PC, task `\XB\XB-SalesWeekly`: Mondays 09:00, again at 10:00, 11:00 and 12:00 (a missed Monday runs at the next logon) |
| Script | `scripts/sales_weekly.py run --config <settings file outside the clone>` (standard library only) |
| Reads | The Drive for desktop copies of the S2 delivery folders. Finance folder: `last_run_status.json`, `latest_manifest.json`, `sales_margin_feed.json` (only `as_of_local`, `data_from`, `stores` and each month's platform `status`). Sales folder: every `sales_lines_<YYYY-MM>.csv` the manifest lists |
| Writes | Only its own record folder: `sales_weekly_state.json` (what was sent or alerted per week) and `sales_weekly_<week end>.json` (the last run's outcome and the built reports). Nothing in Drive, AutoCount or the repository |
| Sends | One POST per report to the n8n webhook on `127.0.0.1` (Header Auth, secret from Windows Credential Manager). n8n hands each report to the accounts notice sender. Python never sends email |
| Week | The last complete Monday-Sunday week before the run day (a Tuesday run by hand still reports the week to the last Sunday) |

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

### Event sent to n8n (`xb.sales_weekly.v1`)

| Key | Value |
|---|---|
| `schema`, `event` | `xb.sales_weekly.v1`, `sales_weekly` |
| `run_id` | `sw-<local time>-<6 hex>` |
| `week_end` | `YYYY-MM-DD` (a Sunday) |
| `outcome` | `send` or `held` |
| `hold_code` | `null` on send; else `files_missing`, `unreadable`, `run_failed`, `stale_data`, `tie_out`, `report_invalid` |
| `held_channel` | `null` on send; else `mg_pos`, `jbm_pos`, `shopify`, `marketplace`, `other`, `files`, `state` or `report` |
| `notices` | `send`: exactly one `{kind, ref, short, lines, report}`; `held`: empty |

Kinds, in sending order (the summary last, so it sits on top in the inbox): `SALES_WEEKLY_SHOPIFY`, `SALES_WEEKLY_MG`, `SALES_WEEKLY_JBM`, `SALES_WEEKLY_MARKETPLACE`, `SALES_WEEKLY_ALL`. `ref` is `week:<week end>`, so the sender's `<kind>:<ref>` duplicate rule holds each email once. A kind is marked sent only after a 2xx answer; a failed POST (no answer, non-2xx, no secret) is retried on the next run and the kinds already accepted are not resent. **The SW2 webhook must answer 2xx only when the sender accepted that notice** (sent, or held as a duplicate).

## The reports

All money is ex-GST SGD; item names are folded to printable ASCII and cut to 60 characters. No cost or margin is read into any output; no document number, customer, outlet or location code appears. Shopify order names appear only in the Shopify email's refund table.

| Email | This week against last week | KPI tiles | Channel section |
|---|---|---|---|
| Shopify | Gross sales; Discounts; Adjustments on invoices (when not 0); Other invoice lines (when not 0); Refunds (credit notes); **Net sales**; Shipping; **Net receipts**; Orders; Average order | Net sales, Orders, Average order, Refunds | Refunds and adjustments this week (Order, Date, Type, SGD), up to 24 rows plus "and N more". A row is flagged "also adjusted on invoice" when the order has an invoice adjustment and a credit note for the same amount |
| MG POS | Sales before returns; Returns; Other adjustments (when not 0); **Net sales**; Receipts; Average sale; Units; Days with no sale | Net sales, Receipts, Average sale, Units | Top brands |
| JBM POS | as MG | Net sales, Receipts, Average sale, Days with a sale | Top brands, or "No JBM store sales this week" |
| Marketplace | Sales before vouchers; Vouchers and discounts; Returns (credit notes); **Net sales**; Platform fees; After fees; Orders; Average order | Net sales, Orders, Average order, Platform fees | By platform (Shopee, Lazada, Total) |
| All channels | By channel: MG POS, JBM POS, Shopify, Shopee, Lazada, Other / wholesale, **Total** | All channels, Stores, Online, Online share | Last 8 weeks and months as Stores / Online / All; share of sales |

Every channel email also has: the last 8 weeks (newest first, bar against the largest week), month by month since the data starts (the current month as "Dec (to 6th)"), the top 8 items (from the feed), "What happened" (at most 5 bullets from fixed templates: the move and why, returns, days with no sale, a restated prior week, provisional marketplace months, the double-count flag) and 4 fixed notes.

### Definitions

| Figure | Definition |
|---|---|
| Net sales | SubTotal of every non-fee line of the channel dated in the week (the S2 feed's definition; ties to the feed to the cent) |
| Documents (receipts, orders) | Documents whose non-fee total is above 0; return-only documents are left out |
| Average sale / order | Total of those documents / their number. Shopify: net receipts / orders (the Apps Script definition) |
| Stores: Sales before returns / Returns / Other adjustments | Lines with quantity above / below / equal to 0 |
| Shopify: Gross / Discounts / Adjustments / Other invoice lines / Refunds | Invoice product lines with quantity above 0 / invoice discount lines not in `shopify_adjustment_item_codes` / those that are / invoice product lines with quantity 0 or below / all credit-note lines |
| Shipping (Shopify), Platform fees (marketplace) | The channel's fee lines; never sales |
| Change | (this - prior) / prior, 1 decimal. Prior 0 and this above 0: "new"; otherwise no base: "-". Two negative figures compare by size. KPI pills: `+ new`, `= flat` (within 1%) |
| Prior week | From the same (today's) files, so late documents count in both weeks |
| Restated | When last week's figure for that email differs by SGD 1.00 or more from what was sent last week (state file), one bullet says so (All channels: in the notes) |

## Owner questions: decisions and defaults

1. **Shopify scope (owner decided, 7 Dec 2026):** all Shopify orders (the Shopify customer account at any stock location, including HQ-booked ones); most orders should be booked at the XB01 Shopify location.
2. **Other / wholesale (owner decided, 7 Dec 2026):** a summary row in the All-channels email only, no email of its own.
3. **Suspected double-counted refunds (default):** flagged (refund table rows and a bullet), never corrected; figures stay equal to AutoCount.
4. **Shopify reconciliation (default):** an offline command run by hand during the two test weeks and then on request; nothing runs it on a schedule.

## Shopify reconciliation (offline, private)

```
python scripts/sales_weekly.py recon --sales-folder <copy of the sales folder> --week-end 2026-12-06 \
    --shopify-orders <orders.json> [--apps-script <figures.json>] --adjustment-code <code> --out <private file>
```

- **Orders file** (`xb.shopify_orders_week.v1`): `{"schema", "week_end", "orders": [...]}`; each order exactly `name`, `created_at_sgt`, `subtotal` (after discounts, GST-inclusive), `total_tax`, `shipping`, optional `cancelled`, `edited`, `refunds` (`[{created_at_sgt, amount}]`). Unknown keys are refused at every level, so no customer field can come in. Pull it read-only through the Shopify connector into a private scratch folder.
- **Apps Script file** (optional, `xb.shopify_apps_script_week.v1`): any of `orders`, `gross_sales`, `discounts`, `refunds`, `net_sales`, `shipping`, `net_receipts`.
- **Output:** a Markdown report (refused inside the repository clone) with AutoCount net receipts against Shopify's own orders, every difference in one bucket (R1 double count, R2 refund timing, R3 edited order, R5 zero-rated, R6 cancelled before invoicing (the order and its refund both land there; never listed as missing), R8 rounding, U unexplained), the order-set check and, with the Apps Script file, the week-level comparison with the R4 shipping-GST basis and the remainder. Verdict FLAG when an order is missing either way, when the unexplained amount is over max(SGD 10, 0.5%), or when the Apps Script remainder is over max(SGD 25, 1%). The console prints only the verdict flags.
- Not covered: the Aug-to-date cumulative check (needs every order since Aug; run week by week instead).

## Settings

Copy `config/sales_weekly.example.json` to a file **outside the clone** and fill in every `REPLACE` value. `check-settings` refuses anything else.

| Key | Rule |
|---|---|
| `finance_folder`, `sales_folder`, `record_dir` | Full local paths (no network share, no `..`); `record_dir` is refused inside the repository clone (the record holds the full reports) |
| `max_data_age_hours` | 6-72 (30) |
| `final_attempt_hour` | 9-23 (12): from this hour on the Monday after the week, a held week is alerted |
| `shopify_adjustment_item_codes` | 1-10 item codes of the Shopify invoice adjustment line (the real code only in the local file) |
| `send` | `enabled` (false in the example; switched on at step W3); `webhook_url` must be `http://127.0.0.1:<port>/webhook/<path>` (or `localhost`); `auth_header_name`; `secret_credential_target` (a generic Windows credential, read with CredRead, never printed); `timeout_seconds` 5-30 |

## Commands and exit codes

| Command | Does |
|---|---|
| `check-settings --config F` | Validates the settings file only |
| `check --config F [--write-event FILE]` | Reads and checks, prints the verdict and the five kinds (no figures). Posts and records nothing. `--write-event` writes the built event with the reports to a private file outside the clone (for agent UAT and renderer checks) |
| `run --config F` | The scheduled run |
| `recon ...` | The reconciliation above |

Exit 0: sent, already sent, or held. Exit 1: a POST failed or a report failed the renderer check (the next run retries). Exit 2: settings invalid. Exit 3: internal error (one closed code, no detail in the task log).

## Install (each step needs its own owner OK)

Preconditions: this slice and SW2 merged; the tier 2 email renderer merged and imported.

1. **W1 "OK sales weekly W1":** pinned clone `C:\XB\golive\automation-sales-weekly-<sha7>` at the merge commit; settings file outside the clone; create the Header Auth secret in Credential Manager (compared by hash only, never printed); `install_sales_weekly_task.ps1 -DryRun`, then register (created disabled); `sales_weekly.py check` prints `send` with five kinds; add `XB-SalesWeekly` to the daily health `known_tasks`.
2. **W2 "OK sales weekly W2":** the n8n send workflow and the sender kinds (SW2).
3. **W3 "OK sales weekly W3":** one `run` by hand: five `[XB sales TEST]` emails to the owner's address only (no other recipient until the owner OKs a switch); the reconciliation for the same week.
4. **W4 "OK sales weekly W4":** enable the task; two Mondays in test mode, reconciliation after each.
5. **W5 "OK sales weekly live <channel>":** one channel at a time, in the sender's settings.

Rollback: disable the task (`Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-SalesWeekly'`); nothing else depends on it.

## Failure and recovery

| You see | Means | Do |
|---|---|---|
| An `[XB alert] AC2-SALES` email naming a held code (once SW2 is live) | No weekly email went out | Fix the cause (usually `stale_data`: the 02:40 S2 run or the Drive sync), then run `sales_weekly.py run` by hand; it sends the week to last Sunday when the data is fresh |
| Some emails arrived, others not | A POST failed for those kinds | The next hourly run retries them; or run by hand |
| `held` `unreadable` / `state` | The state file is damaged | Look at `sales_weekly_state.json` in the record folder; fix or move it aside (the sender's duplicate rule still stops a resend) |
| `tie_out` with a channel | The CSV and the feed disagree for that channel | Usually a Drive sync caught mid-way: wait for the next S2 run; if it repeats, check the S2 run status |
