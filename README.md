# X-Boundaries Automation

This page lists the automations that are running today, what is built but waiting for a live step, what is still being built, and what has been retired. Status as of **23 Dec 2026**. For one picture of the parts, how they connect and where each can break, see the [system map](docs/system_map.md). Day-to-day progress is tracked on [issue #117](https://github.com/x-boundaries/automation/issues/117) and its child issues.

**Keep this page current: every PR that ships or changes a live automation updates it.**

No runtime below uses an AI model. Every live change (installing, importing, switching on, scheduling) needs the owner's OK for that step, as each runbook says.

Each task on the AC2 server runs its code from its own **pinned clone** (`C:\XB\golive\automation-<purpose>-<sha7>`), updated only by an approved step; the installers refuse any other folder. See [pinned clones runbook](docs/autocount2-automation/vm_pinned_clones_runbook.md). The hourly stock export and AR/AP aging run from their own pinned clones too (`automation-stock-a0e8d5f` and `automation-arap-a67f552` on 23 Dec 2026), so a merge to `main` no longer reaches them; each new commit needs its own re-point step. Their settings files stay where they were (stock: `C:\XB\automation\config`; AR/AP: `C:\XB\automation-arap\config`), named by absolute path in each task's `--config`.

## Live automations

| Automation | Where it runs | When | Issue |
| --- | --- | --- | --- |
| [EnergyGrid bills](#energygrid-bills) | Server PC (Task Scheduler + local n8n) | Daily 11:30 SGT; log cleanup 19:30 SGT | #226, #257 |
| [AC2 stock balance, daily close and buying analysis](#ac2-stock-balance-daily-close-and-buying-analysis) | AutoCount 2 (AC2) server, Task Scheduler `\XB\` | Hourly at :00; close and analysis just after midnight | #245, #292 |
| [AC2 AR/AP aging, tracker and accounts emails](#ac2-arap-aging) | AC2 server, Task Scheduler `\XB\`; emails through n8n | Hourly at :30; emails to the owner's mailbox only for now | #321 |
| [AC2 sales and margin](#ac2-sales-and-margin) | AC2 server, Task Scheduler `\XB\` | Nightly 02:40 SGT | Sales margin |
| [Weekly sales email](#weekly-sales-email) | Server PC, Task Scheduler `\XB\` + n8n | Mondays 09:00 SGT, to the owner's mailbox only for now | Sales reporting |
| [AC2 member sync](#ac2-member-sync-and-member-core) | AC2 server, Task Scheduler `\XB\` | Every 15 minutes | Member sync |
| [Member core (S$300 upgrade), paused](#ac2-member-sync-and-member-core) | AC2 server, Task Scheduler `\XB\` | Every 15 minutes, but writes nothing while paused (since 22 Dec 2026) | #268 |
| [Member removals: expiry on, refund part off](#ac2-member-sync-and-member-core) | AC2 server, Task Scheduler `\XB\` | Hourly at :40 | Member discount |
| [Member tags in Shopify](#ac2-member-sync-and-member-core) | AC2 server, Task Scheduler `\XB\` | Every 2 hours at :11 | Member discount |
| [Trip discount codes](#x-trekkers-trip-codes) | Server PC n8n | Every 15 minutes, 09:00 to 21:45 SGT | #355 |
| [Trip codes used in the shops (XT till status)](#x-trekkers-trip-codes) | AC2 server, Task Scheduler `\XB\` | Hourly, 10:20 to 22:20 SGT | XT trip codes |
| [Shopify kit re-tagger](#shopify-kit-re-tagger) | Server PC n8n | Daily 03:00 SGT | #269 |
| [Courier statements: daily sign-in check only](#courier-statements) | Server PC, Task Scheduler `\XB\` | Daily 09:30 SGT | Courier statements |
| [AutoCount AP poster: dry run, posts nothing](#built-waiting-for-a-live-step) | AC2 server, Task Scheduler `\XB\` | Every 15 minutes | Supplier invoices |
| [Error alerts by email](#error-alerts-and-daily-health-check) | Server PC n8n (`XB Ops Alert Email`) | When a job reports an error | #288 |
| [Daily health check](#error-alerts-and-daily-health-check) | Server PC, Task Scheduler `\XB\` + n8n | Daily 07:30 SGT | #325 |
| [Heartbeat email](#error-alerts-and-daily-health-check) | Server PC n8n (`XB Heartbeat`) | Daily 07:00 SGT | Daily health |
| [Drive mirror of `main`](#drive-mirror-of-main) | Server PC, Task Scheduler `\XB\` | Sunday 03:00 SGT | #273 |
| n8n backup | Server PC, Task Scheduler | Nightly 03:00 SGT | Server PC |

### EnergyGrid bills

Gets every new EnergyGrid EB Bill and Tenant Bill into Google Drive, checked against Google's copy, and tells the owner when a new bill arrives or something fails. No AI model runs.

- **Where it runs:** one Windows PC with Task Scheduler (the user must be signed in), Google Drive for desktop, and a local n8n.
- **Daily bills (11:30 SGT):** downloads the newest bills, saves each PDF to Drive, checks Google's copy, and emails the owner. Runbook: [Claude-free daily run](energygrid-bill-downloader/docs/native_daily_claude_free.md).
- **Run monitor:** a short table-first email alert (through the shared XB Ops Alert Email workflow) if the daily run has not reported by 14:00 SGT or a bill is still pending. If the monitor itself fails, or the alert sender refuses an alert, the failure is written to a small n8n error log (no failed runs are saved) and the daily health check reports it (#288, live 21 Nov 2026). Runbook: [run monitor](n8n-workflows/energygrid_local_failure_monitor/README.md).
- **Log cleanup (19:30 SGT):** keeps 90 days of clean run logs and archives every run that had a problem. Runbook: [run-log retention](energygrid-bill-downloader/docs/run_log_retention.md).

<details>
<summary>Claude setup prompt</summary>

```text
Set up EnergyGrid bills from the x-boundaries/automation repo on this Windows PC.

Read first: energygrid-bill-downloader/docs/native_daily_claude_free.md (sections 2, 6, 7, 9),
n8n-workflows/energygrid_local_failure_monitor/README.md, and
energygrid-bill-downloader/docs/run_log_retention.md (sections 1 to 6).

I will give you the private values when you ask: the EnergyGrid portal sign-in, the Google Drive
folder and its account, the owner email address, the n8n header token, and the ID of the live
XB Ops Alert Email workflow. Never write them into the repo, a commit, or a log.

Ask me separately before each live action: installing or copying files, changing ACLs, importing
into n8n, binding credentials, creating the Data Table, activating a workflow, daily-preflight,
any live or test run, registering a task, turning on -Apply, and enabling a task.

Before any live run, confirm no other EnergyGrid daily task or Claude routine is enabled on any
PC, so bills are never filed or emailed twice.

Do these steps in order:
1. As administrator, install one locked EG_HOME (for example C:\Program Files\EnergyGrid) as
   section 7 says: its own Python, a hash-locked venv, Playwright Chromium, and the monitor
   folder (egmonitor.cmd and energygrid_monitor_report.py). Only EG_HOME\data may be writable
   by the task user.
2. Write the private native.daily.json from
   energygrid-bill-downloader/config/energygrid.native_daily.example.json.
3. Import into the local n8n as inactive, then bind credentials:
   n8n-workflows/energygrid_drive_verify.workflow.json,
   n8n-workflows/energygrid_owner_email.workflow.json, and
   n8n-workflows/energygrid_local_failure_monitor.workflow.json (in the live copy only, set
   ENABLE_OWNER_ALERTS to true and the XB Ops Alert Email workflow ID, which must already be
   published). Create the email claim Data Table.
4. Prove the Drive Verify and Owner Email webhooks are not reachable from the internet
   (section 6), activate the three workflows, then prove it again.
5. Run daily-preflight as the signed-in task user.
6. Register energygrid-bill-downloader/task-scheduler/energygrid_daily_native.task.example.xml
   disabled for that user, read it back, run it once by hand, show me the result, then enable it.
7. Copy energygrid-bill-downloader/runtime/maintenance/energygrid_retention.py and render
   egretention.ps1.template from the same folder into EG_HOME\maintenance. Lock both, and
   create EG_HOME\data\retention with the ACLs in its section 6. Show the negative ACL proof,
   then one dry run (no -Apply) as the task user after 14:00 SGT.
8. Register energygrid-bill-downloader/task-scheduler/energygrid_retention.task.example.xml,
   set the trigger to 19:30 SGT (the file ships 19:00), read it back, and only then add -Apply
   and enable it.

Never re-run a bill download or email just to test the monitor. After each step, tell me what
you checked and what changed.
```

</details>

### AC2 stock balance, daily close and buying analysis

Publishes AutoCount 2 stock to Google Drive for the XB Performance Hub and for staff (and their AI agents) to read. The separate stock dashboard page was retired (deleted) on 9 Dec 2026; the files it read are still published because the Hub reads them. Read-only: nothing writes to AutoCount. Units only, no prices or costs.

- **Where it runs:** the AC2 server, as a Task Scheduler task in `\XB\`, writing into `Reports/AC2 Stock Balance (daily)` in the company shared drive `Automation Source Data` through Drive for desktop (moved there from the owner's My Drive on 23 Dec 2026).
- **Hourly (:00):** checks AutoCount's stored stock balance against the stock ledger, then replaces one verified latest set in Drive: the stock balance CSV, an item index and a stock summary feed (`stock_dashboard_feed.json.gz`, name kept). If the two disagree, nothing new is published that hour.
- **Just after midnight:** the first run of the day also writes the previous day's stock close (kept from 1 Aug 2026) and rebuilds the nightly buying analysis files (sales units by item, outlet, day and channel; stock-outs; placement; size mix) and the purchasing file (open PO units, goods received, vendor lead days; switched on 22 Nov 2026, first nightly confirmation 23 Nov). A setting (built for the XB Performance Hub, not switched on yet) also gives stock-outs without stock-take write-offs and corrections out, so days in stock reflect real demand. Another setting (built, not switched on yet) gives purchasing's monthly consignment report its units: what each consignment vendor's goods sold and had issued per month from December 2026, a list of items whose vendor is not clear in AutoCount, and every item's stock issues by reason. Each build attempt also adds one line (statuses and file hashes only) to a local history file on the server, kept 60 days, so a past night can still be checked.
- **Errors:** a failed or flagged run sends one email to the operations inbox through `XB Ops Alert Email` (system `AC2-STOCK`). Table-first since 14 Dec 2026 (step E3a): the subject says what happened (for example "Stock export: Drive copy not updated"), and the body is one table row per problem with a Next line.
- **How files reach Drive:** each file is first written as a temp file and checked by hash, then written into the existing Drive file in place (and checked again), with the manifest last. Files are never swapped in by a rename, because Drive for desktop keeps every renamed-over file as a stray `name (n)` copy in the My Drive root (seen from about 2 Dec 2026). AR/AP aging and the sales extract use the same write code.
- **Runbooks:** [hourly stock balance export](docs/autocount2-automation/stock_balance_hourly_runbook.md) (set-up, settings, alert steps) and the [AC2 data guide](docs/autocount2-automation/AC2_DATA_GUIDE.md) (what each file is and how to read it).

### AC2 AR/AP aging

What customers owe us and what we owe suppliers, as a latest-only picture in `Finance/AC2 ARAP Aging (latest)` in the company shared drive (moved there on 23 Dec 2026). Read-only.

- **Where it runs:** the AC2 server, Task Scheduler `\XB\`.
- **Hourly (:30):** replaces one verified latest set (open items, parties, a tracker feed, manifest and status). No history. Checked against AutoCount's own Debtor and Creditor Aging reports on 18 Nov 2026.
- **Errors:** one email through `XB Ops Alert Email` (system `AC2-ARAP`). Table-first since 14 Dec 2026 (step E3a): an outcome subject such as "AR/AP export failed" and one table row per problem.
- **Tracker (live):** per-customer and per-supplier tracker files (overdue, oldest overdue days, last payment, change since last week) beside the export, updated every hour.
- **Accounts emails (live since 18 Dec 2026, to the owner's mailbox only):** a Monday summary of overdue customers and supplier payments due, and a daily AP due reminder. The owner's mailbox stands in for every recipient until the AR records are cleaned up and the owner names who gets them (runbook "Tracker and weekly summary" and "AP due reminder").
- **Runbook:** [AR/AP aging](docs/autocount2-automation/arap_aging_runbook.md); reading the files: [AC2 data guide](docs/autocount2-automation/AC2_DATA_GUIDE.md).

### AC2 sales and margin

Replaces the finance team's monthly AutoCount margin export by hand. Every night it reads the sales documents from AutoCount 2, works out the marketplace margin before and after platform fees, and delivers the files to two folders in the company shared drive. Read-only: nothing writes to AutoCount.

- **Where it runs:** the AC2 server, task `\XB\AC2 Sales Extract`, from its own pinned clone (`automation-sales-ed7a9df` since 18 Dec 2026). Live since 2 Dec 2026.
- **Nightly (02:40 SGT):** re-reads every month that can still change (the current and previous month, and any month whose marketplace figures are not Final yet), from Aug 2026, and rebuilds their files. It publishes only when the whole run passed, so a failed night leaves the last good files in place.
- **Two folders** in the company shared drive `Automation Source Data` (moved there on 23 Dec 2026):
  - `Finance/AC2 Sales Margin - finance (cost)`: cost and margin. The margin feed, the finance team's two monthly workbooks (`Mkp Margin` and `Mkp Expenses`, one pair per month), the manifest and the run status. Confidential: who can open it is the owner's decision.
  - `Reports/AC2 Sales - stores and channels (no cost)`: sales lines and marketplace deductions per month, and a weekly store sales workbook. No cost or margin.
- **Hub data build (XB Performance Hub; live since 14 Dec 2026):** splits the `other` channel into customer groups (for example wholesale, a key account and other customers) from a private customer list in the VM settings, uses AutoCount's item Brand (description prefix as a labelled fallback), counts each night the documents changed after a month went Final (never re-read without the owner's OK) and the delivery-order units not yet invoiced, and also writes the feed gzipped (`sales_margin_feed.json.gz`, listed in `latest_manifest.json`). The nightly job moved to it on 14 Dec 2026, with the owner's OK; the plain `sales_margin_feed.json` is still written for older readers.
- **Margin by channel (nightly files live since 19 Dec 2026, shown in the Hub since 22 Dec 2026):** fees stay marketplace fees, shared only over marketplace items, so margin after fees for any mix of channels is margin after marketplace fees. A fee-coded line on another channel (today Shopify shipping) goes to the per-item file's new `other_charges` column: not sales, not fees (until now it counted as a fee, so a channel group with Shopify showed a slightly higher margin after fees). The settings now refuse a view with no filter and a filtered channel view before the marketplace view. Built, live after the sales job's next repin: the feed's location overlay (`location_views`) follows the same rule, so Shopify shipping there shows as Shopify other charges, not Shopify fees (nothing reads it today).
- **Errors:** a failed night or a failed Drive copy sends one email to the operations inbox through `XB Ops Alert Email` (system `AC2-SALES`, a table-first email such as "Sales extract failed"), live since 16 Dec 2026 (steps E1-E6 in the [sales extract runbook](docs/autocount2-automation/sales_extract_runbook.md#live-steps-e1-e6)). The daily health check's sales entry is live since 14 Dec 2026: a WARN in the 07:30 health email when the sales figures in the finance folder are more than 27 hours old, FAIL after 51 hours (step HS1 in the [daily health check](docs/daily_health_check.md#ac2-nightly-sales-extract)). The health email's watch on the alert route itself, so a lost sales alert shows the next morning, is live since 19 Dec 2026 (step HS2). A "Marketplace orders (SiteGiant)" row, which warns when no new Shopee, Lazada or Shopify invoice reached AutoCount for longer than normal (48, 96 and 72 hours), so a stopped SiteGiant is noticed, has been in the health check since 23 Dec 2026 but is switched off: it needs the sales job's next repin first (steps HQ1, HQ2 and HQ4 in the [daily health check](docs/daily_health_check.md#marketplace-orders-sitegiant)). `last_run_status.json` in the finance folder says how the last night went.
- **AC1 money history:** sales, cost and margin per item and month from the old AutoCount 1 reports (Feb 2023 to Jul 2026, label "AC1 history (channel mix unconfirmed)"), copied by hand into the top level of the finance folder on 15 Dec 2026; each later copy needs the owner's OK ([runbook](docs/autocount2-automation/ac1_sales_history_runbook.md#money-build)). The Hub shows it under Sales & margin > History (AC1) since 16 Dec 2026.
- **XB Performance Hub (live, private page):** the finance dashboard that reads these files and the stock files. Four tabs: Home (a one-sentence summary, four numbers and what needs a look), Sales & margin, Buying and Monthly report. The version published on 22 Dec 2026 has the tidier Sales & margin, season choices (FW = Aug to Jan, SS = Feb to Jul, named by the year it starts), tables that sort by clicking a column title, Export to Excel, margin after marketplace fees for every channel mix with the marketplace in it, Shopify shipping apart as other charges, and a Monthly report button that gets the month's two finance workbooks. The owner's own check of that version is not recorded yet. A month's report can be saved as sent only once Shopee and Lazada are both Final. Buying's stock-adjustment check shows as not switched on until the stock export writes it. Shopify sales leave out the shipping customers pay. AR/AP stays on its own tracker page. Staff use waits for the owner to share the Drive folders (logic in `dashboards/hub/` and `dashboards/sales_margin_desk/`; [sales margin runbook](docs/autocount2-automation/sales_margin_runbook.md#xb-performance-hub-finance-dashboard)).
- **Runbooks:** [sales extract](docs/autocount2-automation/sales_extract_runbook.md) (set-up, settings, failure classes) and [sales margin builder](docs/autocount2-automation/sales_margin_runbook.md) (sharing, Final or Provisional months, outputs); reading the files: [AC2 data guide, section 7](docs/autocount2-automation/AC2_DATA_GUIDE.md#7-sales-and-margin).

### Weekly sales email

Every Monday the server PC builds sales reports from the nightly AC2 sales files and n8n emails them. Read-only: nothing writes to AutoCount. No cost or margin.

- **Where it runs:** the server PC, task `\XB\XB-SalesWeekly` (Mondays 09:00 SGT, tried again hourly until 12:00), then the n8n workflow `Sales Reports - Send` (still called `Sales Weekly - Send Report` in n8n until its next update) and the shared sender `XB Accounts Notice Email`.
- **Who gets it:** real emails since 19 Dec 2026, but only to the owner's mailbox, which stands in for every recipient until the owner names them.
- **What goes out today:** five reports: All channels, Shopify, MG POS, JBM POS, and Shopee and Lazada. Each is table-first: the title and subject state the week's outcome with its date (for example `All channels week to 6 Dec: S$12,341 net sales, +8.1%`, a made-up figure).
- **Built, not live yet:** one All channels email in place of the five (the other four stay available behind the setting `channel_emails`), with the month to date by channel and a target column; and a monthly All channels email on the first Monday from the 3rd (planned first send Mon 4 Jan 2027). Both start when the task moves to a newer clone and the n8n workflows are updated.
- **Runbook:** [weekly and monthly sales by channel](docs/sales_weekly.md).

### AC2 member sync and member core

Keeps Shopify members and AutoCount members in step. Shopify is the source of truth for sign-ups.

- **Member sync (#155), every 15 minutes on the AC2 server:** links each Shopify sign-up to the AC2 member that staff keyed (phone rule: a MemberNo that is exactly the phone links when keyed up to 1 day before or after the sign-up, owner decision of 22 Dec 2026; the server keeps 60 minutes until its settings step W1-W2 in the runbook), and when none appears by the next morning creates it in AutoCount as type `GUEST` (capped per run). Shopify creates from AutoCount are off. Built, not live yet (owner decision of 22 Dec 2026): a sign-up and an AutoCount member with the same mobile number that it does not link become a missed match, emailed to the owner once that day and every Monday until linked (`link-pair`, which links one owner-approved skipped pair exactly as a normal match) or dismissed (a hand link can be undone with `link-pair --undo`, only after every member tool is repinned and the undo readers-ready mark is set); it uses the error alert's route, so it starts once the task moves to a newer clone and the updated `Member Sync - Error Alert` export is imported. With its `xt_state_root` setting (set on the server since 16 Dec 2026) it also links a traveller's sign-up to the AutoCount record the XT till status tool created for that customer. Runbook: [member sync phase 1](docs/autocount2-automation/member_sync_phase1.md).
- **Daily summary (06:40 SGT): off** (VM task disabled 6 Dec 2026, n8n workflow deactivated 7 Dec 2026, owner decision). It used to send one email to the operations inbox (`Member Sync - Daily Summary`, through `XB Ops Alert Email`). Its place is taken by the errors-only alert below.
- **Error alert (live since 8 Dec 2026):** a refused, stopped or unfinished run, an uncertain write or a possible duplicate member emails the owner through `Member Sync - Error Alert`, at most once per problem per day; silent while all is fine.
- **Member core, every 15 minutes, about 7 minutes after the sync (paused):** reads paid Shopify orders and moves a customer to `MEMBER` for 2 years after one order of S$300 or more. AutoCount writes went on as a capped pilot on 18 Dec 2026 (at most 3 per run); nobody has been upgraded by it yet. **Paused since 22 Dec 2026 by its STOP file:** the task still runs but writes nothing.
  - **Why it waits:** the S$300 is what the customer pays for the goods after every discount, the travellers' 15% code included, with GST, without shipping, refunded units or gift card payments (owner decision, 22 Dec 2026). The copy on the server still counts before discounts, so the member core needs a new start with the merged code (runbook section 7, NET).
  - **Still valid members:** a `MEMBER` still valid on the order date is left as it is; only a blank, placeholder or past end date gets the order date + 24 months (owner decision, 22 Dec 2026; renewals in the shops stay by hand).
  - **Travellers:** with its `xt_status_config` setting (on since 16 Dec 2026) it upgrades a traveller on the XT type `TREKKERS` like a `GUEST`.
  - **Runbook:** [member core](docs/autocount2-automation/member_benefits_runbook.md).
- **Member removals, hourly at :40 (a clone of `6b0d02c`):** moves a `MEMBER` back to `GUEST` the day after the 2-year expiry date, at most 3 per run. Live since 22 Dec 2026. Nobody is due yet (the first real date is in July 2027), so it has not yet moved a real member. Taking a membership back after a refund below S$300, and the undo, are built and switched off; each needs the owner's OK. Runbook: [member removals](docs/autocount2-automation/member_removals_runbook.md).
- **Member tags, every 2 hours at :11 (a clone of `e89ddeb`):** keeps two Shopify customer tags in step with AutoCount, both live since 23 Dec 2026: `member-qualified` (a valid `MEMBER` linked to a Shopify customer) and `member-bday-month` (such a member whose birthday month is this month). A tag gives no discount on its own; the online member and birthday discounts are not live (see [Built, waiting for a live step](#built-waiting-for-a-live-step)). Runbook: [member tags](docs/autocount2-automation/member_tags_runbook.md).
- **One lock for the member core, member removals and XT till status:** these three tools write AutoCount members only while holding the member type move's shared lock. The sign-up sync creates AutoCount members outside this lock. In merged code (since December 2026), each tool's `check-config` with a write switch on refuses when that lock's ledger (`member_type_move.sqlite3`, made by the type move's `init`) is missing, not initialised, set up for the other AutoCount book, busy, unreadable or on a network drive (each its own `type_move_ledger_*` code), and a run that meets the same at the lock writes nothing (XT till status finishes its run with the alert `type_move_ledger_refused`, or `writer_busy` when the ledger is busy). The check reads the ledger without leaving `-wal` or `-shm` files. It reaches each server task at that task's next update.

### X-Trekkers trip codes

Each traveller on an X-Trekkers trip gets a 15% discount code with 3 uses, online and in the shops together. The first job makes the codes; the second counts the uses at the tills.

| What | State |
| --- | --- |
| XT trip discount codes (15% Shopify code per X-Trekkers traveller, from the intake sheet) | Live since 1 Dec 2026 (daily 10:00 SGT). Every 15 minutes from 09:00 to 21:45 SGT, so a row ticked during the day gets its code within about 15 minutes, with at most 30 travellers a day and each problem emailed at most once a day (owner, 8 Dec 2026), is live since 9 Dec 2026 (runbook step X9). Live since 16 Dec 2026 (no-phone slice S1, runbook step X10): the traveller's WhatsApp phone from the sheet is copied onto each made code as the admin-only metafield `xb_xt.traveller_phone`, so the XT till status tool can find a traveller who has no phone on Shopify; customers stay untouched. Change or cancel (owner, 16 Dec 2026) is live since 17 Dec 2026 (runbook steps X11-X13): the consultant edits a trip's departure date and the code's end date follows; picking Cancelled in the `Trip status` column ends the code and marks the row's code cell `CANCELLED XT-INV...` so nobody sends it; clearing it brings the code back. Codes keep 3 uses, a code the XT till status tool closed after 3 uses is never moved back, and more than 20 changes in one run changes none. The mobile rule (owner 17 Dec 2026) is live since 17 Dec 2026 (runbook steps X14 and X15): a ticked row gets a code only with the traveller's own mobile in the sheet (not a number already on another traveller's row); otherwise it waits as `NEEDS_PHONE` (no lookup, account or code) until the consultant types it in, and codes already made are not touched. Built, not live until runbook steps X16 and X17 (follow-ups, 18 Dec 2026): a number on two travellers' codes is copied onto neither, a cancelled row still holding its code blocks its number for a new row anywhere in the sheet, a traveller's own foreign mobile (with its country code) counts the same as a Singapore one (owner, 18 Dec 2026), a date typo never ends a live code, a code the till closed on its last day never reopens after a cancel and clear, a note names the sheet when the sheet's end date is the cause, and the sheet's `How to use` `NEEDS_PHONE` row and items 4 and 8 match the runbook (X16 runs after X17 and X18). A foreign number typed without its `+`, or with a `(0)` trunk digit, is read exactly as the member sync reads it, and a foreign number of 8 digits in all goes onto the code with its `+`, so the till tool never reads it as a Singapore number. The sheet uses layout v3 (the consultant's columns on the left, the automation's on the right with warning-only protection). A traveller without a Shopify account gets one (email and name only, tag `xt-traveller`, not subscribed, no invite) and the code locked to it, live since 6 Dec 2026 (runbook step X8; [runbook](docs/xt_trip_discount_codes.md)). Built, not live until runbook step X18 (after X17): every 15 minutes, day and night (owner, 19 Dec 2026), so a row ticked at any hour gets its code within about 15 minutes; live updates then pause the workflow first. Errors (system `XT-CODES`) go to the daily health check. |
| XT till status (in-store uses of an XT trip code counted from the till receipts and struck off the Shopify code: its use limit lowered, the code closed at 3 uses) | Live since 8 Dec 2026 (slices S1 and S2; in observe until 16 Dec 2026), every write switch on since 18 Dec 2026: a task on the AutoCount server runs `apply` hourly from 10:20 to 22:20. It lowers the Shopify use limits since 18 Dec 2026 22:27 SGT (runbook step L4; the first lowered limit was read back correct), and moves AutoCount member types, makes AutoCount records and tags Shopify customers since 16 Dec 2026 (steps S2-L4 to S2-L6). S2 adds the AutoCount member type `TREKKERS` while a code is live (back to `GUEST` after the trip, a `MEMBER` never changed), an AutoCount record for a traveller who has none, and the Shopify customer tag `trekkers-trip`; with its AutoCount switch on, it moves nobody until the member core says it knows the traveller type (member tools' slice S3, live with step S2-L4), and creates went on with the sign-up sync's `xt_state_root` setting (slice S4, step S2-L6), so a traveller who signs up later is linked to the record ([runbook](docs/xt_till_status.md)). Errors (system `XT-TILL`) email once a day per problem. A receipt counts on the day it was rung at the till (`CreatedTime`), not the till's POS day (`DocDate`, which stays on the day the counter was opened while it is left open); live since step H-L2 (15 Dec 2026). Setting `outlet_hours` (shop hours per outlet; default `{}`, every hour counts) makes a till's sync lag count only its shop's open hours, so time after closing never counts as lag: either one window every day or a window per weekday, where a weekday left out is closed. Setting `outlet_stale_minutes` gives a quiet outlet whose till is often off on an open day its own allowance in open minutes (no alert and no write hold within it). On the server: `***B01` 10:00 to 22:00 every day (step H-L1, 10 Dec 2026), and `***B05` 10:00 to 17:00 Monday to Saturday, Sunday closed, with an allowance of 1260 open minutes (step H-L2, 15 Dec 2026). Setting `code_phone_enabled` (default false; on since 16 Dec 2026, step XP-L1): a traveller with no Shopify phone is matched by the WhatsApp phone (a Singapore or foreign mobile, owner decision INT-AUT355-005) from the XT intake sheet that the XT trip codes workflow stores on the code (metafield `xb_xt.traveller_phone`); a foreign number is looked up in its one form (foreign numbers read since 18 Dec 2026), and, from step X17, one of 8 digits in all is stored with its `+` so it is never read as a Singapore number; the Shopify phone always wins, a number another customer also has matches nobody, and two different code phones on one customer match nothing. Live since 17 Dec 2026 (adding a missed in-store use, step AU-L1): `add-use` adds a traveller's till receipt that has no member number on it as an in-store use of their code, by receipt number, after the owner's OK for that case; it checks the receipt read-only first (no member number on it, completed, above zero, a 15% line, in the code's days, not already counted) and refuses with a plain reason otherwise, keeps only the code and receipt in the tool's own ledger, and every run then counts it like a matched receipt (a void drops it; `remove-use` takes it back). An added use counts before a member receipt picks one of a traveller's two codes, so a member receipt never lands on a code an added use filled, and `add-use` refuses a use that would send any of the traveller's codes over 3; a receipt number that names several receipts is taken only when exactly one could be in the code's days (else refused), and the runbook's read-only step AU-V1 checks how often numbers repeat. Live since 17 Dec 2026 (owner decision INT-AUT355-004, step QC-L1): a run that leaves moves waiting because of a per-run or day cap no longer emails; it still shows the number waiting (`moves_capped`) and exits 3, and emails only when that number grows two runs in a row; its `digest` counts the capped runs, including the ones not alerted (the quiet rule held the alert back), and the number still waiting. The type move ledger alert (`type_move_ledger_refused`) is live since 18 Dec 2026 (step TL-L1). Built, not live until runbook step ME-L1 (owner decision INT-AUT355-007, 22 Dec 2026): when a traveller's membership ends (the record's type goes back to `GUEST`) while the trip code is still live, their shop sales count against the code again; sales rung on a day they were a `MEMBER` never count. Until then the tool stops counting for good once it has seen them as `MEMBER`. |

### Shopify kit re-tagger

Keeps the "Pack for this trip" gear-kit tags on the Shopify store in line with the kit rules, so new products join the right kit collections.

- **Where it runs:** n8n on the server PC (`XB Kit Re-tagger`).
- **Daily (03:00 SGT):** reads every active product and adds or removes only its own kit tags. Staff overrides (`kit-no`, `kit-pin-<kit>`) and every other tag are left alone. A safety brake stops the run and emails the owner if it would remove far more than usual.
- **Errors:** one email through `XB Ops Alert Email` (system `KIT-RETAG`).
- **Runbook:** [kit re-tagger](docs/xb_kit_retagger.md) (live since 21 Nov 2026).

### Courier statements

Will file the courier's monthly statement for accounts. Today it only keeps the sign-in alive; the monthly download is not switched on.

- **Where it runs:** the server PC, task `\XB\Courier Statements`, daily 09:30 SGT since 17 Dec 2026.
- **How it signs in:** the owner signs in by hand with a desktop shortcut; the PC reuses that sign-in and visits once a day. It never signs in by itself and never answers a human check: it stops instead.
- **State:** `keep_alive_only` is on, so it downloads nothing. November 2026's statement was filed by a supervised test run on 17 Dec 2026. The run of 23 Dec 2026 stopped at the tool's own page guard and is being looked into; nothing was downloaded or changed.
- **Not live yet:** the "please sign in again" email (system `COURIER`) and the monthly download from the 2nd of each month, planned before 2 Jan 2027, each with the owner's OK. Files stay in a folder on the server PC; the copy to the accounts Drive is not built.
- **Watched by:** the daily health check's "Courier statements" row (since 17 Dec 2026).
- **Runbook:** [courier statements](docs/courier_statement_runbook.md).

### Error alerts and daily health check

- **Error alerts by email (#288):** every job that emails its errors does it through one n8n sub-workflow on the server PC, `XB Ops Alert Email`, which holds the only Gmail send for alerts, folds repeats and logs each alert. Errors only, no "all is well" messages. Each email has the plain text plus a laid-out HTML version (colour by severity, and a "Next: forward this email to Claude." box on every ERROR and WARN); if the HTML fails, the text goes alone. Table-first since 14 Dec 2026 (step E1): the footer is one small-print line, and a caller may send a table-first `report` whose title becomes the subject (the outcome first, the system code in the small print). Since 14 Dec 2026 the AC2 stock and AR/AP export alerts (step E3a), the kit re-tagger, XT trip codes and member sync alerts (step E3b) and the EnergyGrid run monitor (step E3c) send that report: the subject is the outcome (for example `[XB alert] Kit tags: product updates failed`), one table row per problem and a Next line. The XT till status alert's report is built, not live yet (it goes live with the XT till status work's next update). Callers: `AC2-STOCK`, `AC2-ARAP`, `ENERGYGRID`, `MEMBER-SYNC`, `HEALTH`, `KIT-RETAG`, `XT-CODES`, `XT-TILL` (since 8 Dec 2026) and `AC2-SALES` (since 16 Dec 2026, table-first); `MEMBER-POS` is switched off (since 1 Dec 2026). The sender also accepts `COURIER` since 22 Dec 2026, but the courier job's own alert workflow is not in n8n yet. Telegram is retired. Docs: [workflow exports](n8n-workflows/README.md) and the [alert log table](docs/ops_alert_email_log.md).
- **Daily health check (#325, 07:30 SGT):** a read-only checker on the server PC judges every scheduled job OK, WARN or FAIL and emails the owner only when something needs a look, plus a heartbeat every Monday. **No `[XB health]` email on a Monday by 09:00 means the checker is down.** The email leads with how many jobs need a look, then one row per problem (Job / Status / Since / What is wrong), the OK jobs in one row and one small-print note. Runbook: [daily health check](docs/daily_health_check.md).
  - **Checked today:** the stock, AR/AP and sales exports and their alert routes, member removals, the AP poster, EnergyGrid bills and log cleanup, courier statements, the Drive mirror, the n8n backup (WARN when the newest is more than 26 hours old; on since 23 Dec 2026), the n8n workflows and the server PC's tasks.
  - **Known to the check but switched off (23 Dec 2026):** member sync, member core, member tags and XT till status (did-it-run rows; the member tags task already writes its status file, the other three still need their server steps HG3a, HG3b and HG3d, then HG4 switches each row on), marketplace orders (HQ1, HQ2 and HQ4), and the SIMBA intake. Until then a daily check by hand covers all four: member sync and XT till status email their own errors, but only from a run that started, and member core and member tags have no error email.
  - **Built, not live yet:** a job stopped by its `STOP` file shows as paused instead of OK, and a broken n8n backup zip no longer counts (step HK1); a "Not yet proven" list of the member discount write tools, sent Monday to Friday while it is not empty, from a new hourly read-only task on the AC2 server (steps HW1 to HW3; [write proof runbook](docs/autocount2-automation/write_proof_status_runbook.md)).
- **Heartbeat email (07:00 SGT, live since 23 Dec 2026):** n8n sends one small `[XB heartbeat]` email a day, so a dead server PC, a stopped n8n or a broken email route shows the same morning. The health check fails if the workflow is off. The second half, a Google Apps Script in the owner's account that emails only when the heartbeat did not arrive (step HB3), waits for the owner to paste it in once; until then a missing heartbeat has to be noticed by eye.

### Drive mirror of `main`

Once a week (Sunday 03:00 SGT) the server PC copies this repository's `main` branch into one company Drive folder, read-only, so people without GitHub can read it. Runbook: [Drive mirror](docs/drive_mirror_runbook.md).

## Built, waiting for a live step

| What | Issue | Waiting for |
| --- | --- | --- |
| Member core upgrades (S$300 order to `MEMBER`), new start | [#268](https://github.com/x-boundaries/automation/issues/268) | Writes were on from 18 Dec 2026 and are paused since 22 Dec 2026. Next, with the owner's OK: a new start on the server with the after-discount S$300 rule, then the first 3 real upgrades read back in AutoCount, then the normal cap ([runbook](docs/autocount2-automation/member_benefits_runbook.md)). |
| Member removals: take a membership back after a refund, and the undo | [#268](https://github.com/x-boundaries/automation/issues/268) | Built, switched off (the expiry part is live). It needs a real member core upgrade first, then a test order and refund, with the owner's OK ([runbook](docs/autocount2-automation/member_removals_runbook.md)). |
| Online member 15% and birthday-month 20% discounts | [#268](https://github.com/x-boundaries/automation/issues/268) | Not live; no start day is set. The Shopify tags they read are live and give no discount on their own. They go live only on the partner's and the owner's say. |
| Member sync: 1-day link window, missed-match email and `link-pair` | Member sync | Built, not on the server yet: it still links within 60 minutes and leaves an older AutoCount member who signs up online for staff ([runbook](docs/autocount2-automation/member_sync_phase1.md)). |
| Monthly in-store member discount check (member rate keyed at the till for a member record that does not qualify) | [#268](https://github.com/x-boundaries/automation/issues/268) | Off since 1 Dec 2026 (owner's decision: not needed), and not part of the member discount's finish line: member problems reach the owner by error email, the daily health check and a daily check by hand. It was installed on the AC2 server and its email workflow published on 24 Nov 2026; on 1 Dec 2026 the server task was disabled and the n8n email workflow unpublished (neither deleted), so it runs and sends nothing. It stays off; switching it back on needs the owner's OK ([runbook](docs/autocount2-automation/member_pos_exceptions_runbook.md)). Read-only; when on, it emails (system `MEMBER-POS`) only when there is something to act on. |
| AutoCount member import into Shopify, clean matches only (existing members linked or created; doubtful ones held for staff; phone-only members never created; every imported customer "not subscribed") | Member journey | Built, switched off: clean-only rules, consent read-back, undo and hold report, and the link void (an undone create can be linked or created again later). Next, each with its own owner OK: a read-only count of doubtful member numbers, the owner's own import app, a dry run, a probe and a batch of 5; the large batches wait for the readers-ready mark ([runbook section](docs/autocount2-automation/member_sync_phase1.md#autocount-member-import-clean-matches-only)). |
| Town Council S&CC e-notice filing (email to Drive, PDF filed as received) | Town Council notices | Imported into n8n on 16 Dec 2026, switched off, with no mailbox login. Needs the info@ automatic forward (a person), then the mailbox login and activation, each with its own owner OK ([runbook](docs/town_council_notice_intake.md)). After filing it labels the email (`Automation/Town Council`, plus `Automation/Needs review` on a review), archives it only when filed, and sends the owner a trial copy while trialling. |
| AutoCount AP poster (an approved consignment supplier invoice becomes an AutoCount Purchase Invoice, transferred from the supplier's open Purchase Consignment; undo cancels it) | Consignment supplier invoices into AutoCount | Installed on the AC2 server in **dry run** since 16 Dec 2026: every 15 minutes it reads the queue and posts nothing, and the daily health check watches it. The proof on the AutoCount test book ran in December 2026 (a post, its read-back, an undo, the refusals). A refused AutoCount login (for example no free licence seat) holds the approvals and tries again once a night, after midnight. Next: AP approvals switched on, then the owner's OK to post, one supplier at a time, for invoices dated from 1 Jan 2027 ([runbook](autocount-ap-poster/README.md#switch-on-in-order)). PIs it makes carry `RefNo2` `AUTO-...`. |
| AP approvals: approve consignment invoices before they are posted into AutoCount (one row per invoice checked as MATCH in a private `AP approvals` Sheet; a person ticks Approve, on the approval page or in the Sheet; ticks become queue files for the AutoCount AP poster, its answers come back into the row; daily notices to accounts, no amounts) | Consignment supplier invoices into AutoCount | Set up, off: done on 10 Dec 2026 under "OK AP approvals setup". The Sheet and the queue folders exist; the four AP workflows are imported, with `AP Approvals - Save Queue File` and `AP Approvals - Add Row` published (they run only when called) and Sync and Daily Notices off; the consignment check's `approval_rows` switch is still off; the approval page is published privately. The reworked page (finds the Sheet in the viewer's Google Drive by itself, no pasting) was republished to the same page on 10 Dec 2026. `XB Accounts Notice Email` already takes the new notice table (updated 14 Dec 2026); its notice check changes again with the held-invoice wording of 15 Dec 2026, so it is updated again with the others. Next, each with its own owner OK: "OK AP approvals on" (the live notice email, Sync and Daily Notices updated from the merged exports first, so a refused approval is shown as not posted and needing a new tick, and one held by a refused AutoCount login as tried again tonight by itself; then sync and notices on, rows on, shared to accounts), then "OK AP approvals go-live" with the poster's own switch-on ([runbook](docs/ap_approvals.md)). The two published workflows take shared-drive folders since 23 Dec 2026, but the Sheet and the queue folders are still in the owner's My Drive; they move at their own step ([shared drives](docs/ap_approvals.md#shared-drives-update-the-live-copies)). Never writes AutoCount itself. **v2 (supplier bills), built, off:** supplier bills of the known payables (electricity, SIMBA, courier, Town Council, the AP inbox folder) get rows too, with the AutoCount creditor, account and tax code from a supplier table in the Sheet; a bill with no matching supplier waits in a "No matching supplier" section and cannot be approved; an hourly `AP Approvals - Refresh Lists` copies the AutoCount creditors, accounts and tax codes into the Sheet; the approval page adds the supplier table and the code drop-downs. Its live steps go readers first (Sheet, poster, page, workflows, then the invoice reader), each with its own owner OK ([v2 steps](docs/ap_approvals.md#v2-supplier-bills)). |
| SIMBA invoice intake (email to Drive; Gmail labels `Automation/SIMBA` and `Automation/Needs review`, filed emails archived; review and failure alerts by email, system `SIMBA-INV`; a trial copy of each email acted on to the operations inbox) | [#244](https://github.com/x-boundaries/automation/issues/244) | Built, off: inactive n8n exports. An older import of this design (with Telegram alerts) sits inactive in n8n. Next, with the owner's OK ("OK SIMBA intake on") once the Town Council and consignment lane is in too: update `XB Ops Alert Email`, delete the old pair (no backup: it was never really tested), bind the new pair to the accounts inbox, and switch it on ([runbook](docs/simba_invoice_intake.md#live-steps-replace-the-old-simba-pair-s9-s10)). |

## Cancelled

- **Shopify creates from AutoCount in the live sync** ([#155](https://github.com/x-boundaries/automation/issues/155), S6): cancelled by the owner on 22 Nov 2026. The live sync stays one way (Shopify to AutoCount); the code stays in the repository, switched off. The one-off import of existing members (BF2) was cancelled the same day and re-approved on 1 Dec 2026 as the clean-only member import (above).

## In progress

- [#268](https://github.com/x-boundaries/automation/issues/268) member journey: member types, discounts and tags (the online discounts go live only on the partner's and the owner's say).
- [#292](https://github.com/x-boundaries/automation/issues/292) buying analysis: the nightly analysis files feed the XB Performance Hub's buying tools (the separate stock dashboard page was retired on 9 Dec 2026).
- Courier statements: the sign-in email, then the monthly download, then the copy to the accounts Drive (see [Courier statements](#courier-statements)).
- Company shared drive: the stock, AR/AP and sales folders, the member sign-up sheet and the trip code sheet moved to `Automation Source Data` on 23 Dec 2026. Still in the owner's My Drive: the AP approvals Sheet, the AP posting queue and the AP poster's and member removals' status folders.
- Sales reporting: one weekly All channels email and the monthly email (see [Weekly sales email](#weekly-sales-email)).
- Consignment invoices: when a consignor replies to our monthly sales report email with an invoice PDF, an n8n workflow checks the invoice against the report (quantity and unit cost per item, totals, GST, dates), files the PDF and a check note in the supplier's Drive folder and tells accounts (MATCH, MISMATCH or CANNOT_CHECK). Then it labels the supplier's invoice email, archives it only on MATCH, and sends the owner a trial copy while trialling. Imported into n8n and inactive (checked 16 Dec 2026): no Gmail credential yet, and its settings and the ids of the workflows it calls are still placeholders. It goes live with the other invoice intakes on the accounts mailbox, then feeds AP approvals. It never changes AutoCount, and never marks email read or deletes it ([runbook](docs/consignment_invoice_check.md)).
- Consignment supplier invoices into AutoCount: built, not posting yet (the consignment invoice check above, then the AP approvals and AutoCount AP poster rows under [Built, waiting for a live step](#built-waiting-for-a-live-step)). Expense bills and staff expense claims are parked in the same task: they are not recorded in AutoCount today, so they wait until accounts say where they are kept.
- Paused or scoping only: X-Trekkers operational flow, RFID / barcode for inventory.

## Retired

| What | Replaced by |
| --- | --- |
| Telegram alerts (credential deleted and bot revoked, 21 Nov 2026) | Email through `XB Ops Alert Email` (#288). |
| EnergyGrid Claude routine | The Claude-free native daily task (#226, 19 Oct 2026). |
| EnergyGrid alert ingress and download error handler workflows (never live / archived) | The email run monitor (#288). |
| Member gateway worker and its Google Forms gateway workflow (never activated) | AC2 member sync phase 1 (#155). |
| Member intake lookup bridge (Gates 3-5) and the n8n member intake UAT workflows (earlier member intake design, not in use) | AC2 member sync phase 1 (#155). The scripts and runbooks stay below as reference. |

## Developers and CI

The full repository reference (scripts, config templates, output folders, runbooks, and data rules) is in the section below. Many member-intake scripts listed there belong to the earlier member intake design and are kept as reference only (see [Retired](#retired)). CI workflows are in [.github/workflows/](.github/workflows/) and run offline tests only.

<details>
<summary>Repository reference</summary>

This repository contains AutoCount 2 automation work: local extraction scripts, SQL/API investigation notes, configuration templates, and runbooks for safe read-only automation around the AutoCount 2 environment. It also contains the isolated Energy@Grid bill downloader documented below.

Task tracking, pending-work dashboards, completed-task logs, and personal planning notes are intentionally kept outside this repo. Programme status lives on parent issue #117 and its child issues; this repository uses the canonical Toolkit Controller and keeps no local Controller copy.

## XB Automation Operating Model

Automation XB defaults to a **Google Workspace-first, Claude Code-first** operating model.

- **Google Workspace is the corporate working surface.** Prefer approved Google Drive / Google Workspace connectors for corporate documents, operational files, shared working data, and business context that already live there. Do not duplicate those materials into Git merely to make them available to an agent.
- **Claude Code is the preferred executor.** Prefer approved plugins/connectors, then supported APIs, then browser/UI interaction only when required. Production-facing work should not be forced into manual Owner clicks when the current child authority permits Claude to perform the exact operation safely.
- **Prefer connector-native SaaS access over local sync clients.** When Claude Code can reach Google Workspace, Shopify, n8n, or another SaaS surface through an approved connector/API, do not install a local sync/mount client merely to expose the same data unless the child contract proves a concrete runtime need.
- **Authority remains operation-scoped.** This preference does not grant blanket production mutation, credentials, deployment, customer/accounting writes, destructive operations, merge, or finality.
- **Runtime hosts stay thin.** Production hosts and VMs are execution targets, not default development workstations. Repository development, broad diagnostics, n8n workflow work, Toolkit work, and agent-skill work normally belong on the laptop, server PC, or controller environment. For Windows-hosted recurring automation, prefer Windows Task Scheduler as the deterministic cadence/launch boundary and a tightly scoped Claude Code CLI invocation when connector-aware orchestration is required.
- **Do not install Toolkit or general-purpose agent skills on runtime VMs by default.** Add runtime-side tooling only when the active delivery contract proves it is genuinely required there and Owner/Web explicitly approves it.
- **Use deterministic runtime seams.** AutoCount remains behind its reviewed local official-API worker/adapter; Claude may supervise an already-authorised closed command envelope without turning the VM into a development environment.
- **Sensitive operational detail stays private.** Public Git/GitHub surfaces contain sanitised policy, architecture, identities/digests, and secret names only. Durable sensitive operational mappings use the existing private `x-boundaries/TRANSPORT-automation` custody workflow.
- **Never put secrets into repo `.env` files.** Use approved connector credential stores, Windows/private-host environment bindings, or other authorised private configuration outside Git.

Preferred topology:

```text
Google Workspace / SaaS source
    -> approved connector or supported API
    -> Claude Code / controller
    -> reviewed deterministic automation
    -> thin production runtime
```

This is the default direction for new Automation XB work unless a child-specific contract records a concrete reason to deviate.

The isolated Energy@Grid utility surface is documented in [energygrid-bill-downloader/](energygrid-bill-downloader/README.md) and does not change the AutoCount integration surfaces above.

## Current Automation Surfaces

- `scripts/autocount_sql_probe.py`: read-only SQL metadata probe for discovering AutoCount database objects, columns, role memberships, and risky permissions.
- `scripts/autocount_phase1_reconcile.py`: safe aggregate Phase 1 stock reconciliation summaries for validating candidate SQL surfaces against AutoCount UI/report outputs before scheduling extraction.
- `scripts/autocount_broader_surface_discovery.py`: metadata-only broader AC2 surface discovery for customer, supplier, GL/accounting, AR/AP, locations, payment, PO, and stock-in-transit planning.
- `scripts/autocount_inventory_operation_discovery.py`: metadata-only inventory-operation surface discovery for GRN, stock transfer, location, richer item attributes, movement semantics, supplier context, and outstanding PO support.
- `scripts/ac2_member_api_probe.ps1`: local-only metadata/reflection probe for the installed AutoCount 2.2 member API surface.
- `scripts/ac2_bootstrap_api_probe.ps1`: local-only metadata/reflection probe for AutoCount bootstrap/session types needed before any member command factory use.
- `scripts/ac2_session_auth_probe.ps1`: explicit opt-in local authentication probe for DBSetting/UserSession only, with no member reads or writes.
- `scripts/ac2_member_type_browse_probe.ps1`: explicit opt-in read-only member type browse probe for confirmed member type values.
- `scripts/ac2_member_no_save_schema_probe.ps1`: explicit opt-in local MemberCommand no-save schema probe for an in-memory MemberEntity only.
- `scripts/ac2_member_no_save_assignment_probe.ps1`: explicit opt-in local MemberCommand fake-data no-save assignment probe for an in-memory MemberEntity row only.
- `scripts/ac2_member_fake_create_probe.ps1`: explicitly gated local write probe that creates exactly one synthetic fake AutoCount member only after all write confirmations are supplied.
- `scripts/ac2_member_gateway_worker.ps1` (with `scripts/ac2_member_gateway_worker_lib.ps1` and `scripts/ac2_member_gateway_autocount_adapter.ps1`): the bounded production member-first worker seam. **Retired, never activated:** the AC2 member sync (#155, below) replaced it; the member sync still reuses helpers from the adapter. It is outbound-only, disabled by default, uses only the reviewed `member.create` AutoCount API surface, and never contacts AutoCount from repository tests.
- `scripts/ac2_member_expiry_capability_probe.ps1` (with pure helper library `scripts/member_expiry_capability_probe_lib.ps1`): explicitly gated, inactive-by-default synthetic capability probe that creates exactly one synthetic member with `ExpiryDate=2028-06-30`, verifies the value after a `GetMember` read-back, and never updates, deletes, rolls back, or cleans up. Its permanent single-use attempt claim and its authoritative durable result both live in the fixed canonical machine-local state root `C:\XB\create_uat\expiry_probe_state`, which is fixed in reviewed code and not operator-selectable; the root must already exist and is validated before any AutoCount contact, and the probe never creates, repairs, redirects, migrates or cleans it. Before the irreversible save it atomically creates the claim there exclusively and durably (no-clobber, never overwritten or deleted, so crashes and concurrent launches fail closed), which is the concurrency and no-retry boundary. The result is durably written to a no-clobber `*.incomplete` staging artefact and then published by an atomic no-replace move, with authority bound to the exact final path, so a failed publication is nonzero and leaves only a non-authoritative staging artefact. Evidence is bound to the run via `operation_id`, `-ApprovalReference`, and a non-secret target fingerprint; terminal outcomes are honest (a confirmed save with a failed read-back is `WRITE_CONFIRMED_READBACK_FAILED`, never a pre-write failure), and it returns exit `0` only for an authoritative `EXPIRY_VERIFIED`. It exists only to prove ExpiryDate persistence before the main creation UAT enables it; it requires current-turn owner approval naming the AutoCount target and one synthetic record, and any uncertain save is terminal and never retried. See [Synthetic ExpiryDate capability probe runbook](docs/autocount2-automation/member_expiry_capability_probe_runbook.md).
- `scripts/ac2_member_browse_extract_review.ps1`: explicit opt-in read-only local member browse extract for migration reconciliation review; output contains PII and must not be committed.
- `scripts/ac2_member_lookup_review.ps1`: explicit opt-in read-only local member lookup for future duplicate checking; the Windows AC2 lookup bridge should pass form values with `MemberNoBase64Utf8`, AC2 is source of truth, Google Form mobile/member number maps to AutoCount `MemberNo`, AutoCount `MobilePhone` is intentionally unused, and it does not create/update/delete members.
- `scripts/ac2_member_lookup_bridge_worker.py`: disabled-by-default local polling worker skeleton for review-only AC2 member lookup bridge design; fixture/mock mode models the first Google Sheets UAT queue in fixture-only mode with source-agnostic fields for a future custom intake surface, without real Google API calls, PowerShell lookup mode is separately opt-in, and it never writes to AutoCount.
- `scripts/member_lookup_gate3b_prepare_local_queue.py`: local-only Gate 3B helper that writes exactly one ignored `PENDING_LOOKUP` queue JSONL row from an operator-supplied test member/member-number value at runtime and prints only aggregate queue-prep metadata.
- `scripts/member_lookup_gate3b_evidence_summary.py`: local aggregate-only Gate 3B evidence summarizer for sanitized AC2 bridge result JSONL; it proves AC2-side local bridge readiness only and does not require n8n, Google Sheets, hosted services, scheduler, webhook, or result mapping.
- `scripts/member_lookup_gate4a_queue_precheck.py`: local aggregate-only Gate 4A pre-bridge queue checker for exactly one sanitized non-dummy `PENDING_LOOKUP` queue JSONL row; it decodes lookup values only in memory and prints only aggregate counters before the operator stops for explicit bridge-handoff approval.
- `scripts/member_lookup_gate3c_local_bridge_runtime.py`: local-only Gate 3C runtime harness for repeated AC2 bridge-host runs against ignored pending/results/processed/failed filesystem paths, with aggregate-only evidence, idempotency markers, read-only lookup mode, and no n8n, Google Sheets, hosted service, scheduler, queue API, AutoCount write, or direct SQL write path.
- `scripts/member_lookup_gate3d_prepare_small_batch.py`: local-only Gate 3D helper that writes ignored duplicate-seed or mixed-batch pending JSONL rows from an operator-supplied synthetic value and prints only aggregate queue-prep metadata.
- `scripts/member_lookup_gate3d_local_bridge_small_batch.py`: local-only Gate 3D small-batch wrapper around the Gate 3C runtime harness, proving fresh lookup, duplicate idempotency, and expected malformed-job dead-letter routing with aggregate-only evidence and no n8n, Google Sheets, hosted service, scheduler, queue API, AutoCount write, or direct SQL write path.
- `scripts/member_lookup_gate3e_service_readiness.py`: local-only Gate 3E service-readiness discipline wrapper around the Gate 3C runtime harness, proving explicit opt-in, single-instance lock, operator stop switch, and bounded non-daemonized cycles with aggregate-only evidence, and no n8n, Google Sheets, hosted service, scheduler, Windows service installation, queue API, AutoCount write, or direct SQL write path.
- `scripts/member_lookup_gate4a_evidence_summary.py`: local aggregate-only Gate 4A evidence summarizer for sanitized bridge result JSONL; it prints counts and fixed false write/activation flags only, never row-level data.
- `scripts/member_lookup_gate4_real_queue_lookup.py`: local-only Gate 4 lookup-only handoff wrapper that takes the single approved Gate 4A `PENDING_LOOKUP` queue row placed on the Windows AC2 bridge host, reuses the Gate 4A precheck for exact one-row/dummy validation and the Gate 3C runtime harness for the read-only PowerShell lookup and idempotency markers, and prints aggregate-only Gate 4 evidence; it never decodes/echoes the member value, never maps results to n8n, and has no AutoCount write, direct SQL, scheduler, service, webhook, or tunnel path.
- `scripts/member_lookup_gate4_failed_attempt_recovery.py`: local-only fail-closed Gate 4 failed-attempt recovery wrapper that authorizes exactly one explicitly approved read-only retry of the failed Gate 4 lookup; it strictly validates the complete original failed attempt against the exact diagnosed failure signature (originals preserved byte-for-byte and never modified), requires the four `AC2_PROBE_*` runtime values plus a passing authentication-only preflight via `scripts/ac2_session_auth_probe.ps1` (never with root login), enforces at-most-one-lookup mechanically with a permanent atomic exclusive `recovery1` attempt claim (concurrency- and crash-safe, never auto-reset), writes only to isolated ignored `recovery1` claim/result/marker paths, blocks any second recovery generation, and prints aggregate-only evidence with no AutoCount write, direct SQL, n8n mapping, scheduler, service, webhook, or tunnel path.
- `scripts/member_lookup_shared_folder_handoff.py`: VM-side fail-closed manual runner for the private host-to-VM shared-folder lookup handoff; it reads the exactly-one-row Gate 4A pending-queue file from the share inbox, delegates the full canonical validation, read-only PowerShell lookup, and marker/result state machine in-process to the proven Gate 4 real-queue runner against VM-local staging paths, guards execution with an atomic VM-local exclusive claim, atomically publishes the validated sanitized Gate 5A result copy to the share outbox (never appending to or overwriting a nonempty final file), and has no mock route, AutoCount write, direct SQL, member create/update/delete, queue API, tunnel, webhook, scheduler, or service path.
- `scripts/member_lookup_gate5a_result_precheck.py`: local aggregate-only Gate 5A precheck for the operator-copied sanitized Gate 4 recovery result staging file; it accepts exactly one durable result row matching the merged Gate 4 contract, fails closed on missing/extra/forbidden fields, invalid types, or an inconsistent recomputed review state, opens the copy read-only, and prints only aggregate counters and fixed false write/activation flags before the manual inactive n8n mapping run.
- `scripts/member_intake_validate.py`: dry-run-only validator/normalizer for Google Form member intake CSV rows, with optional matching against a private local AC2 member extract; it never creates, updates, or deletes AutoCount members, and its row-level outputs contain PII and must stay local.
- `scripts/member_intake_decision_review.py`: dry-run-only decision review layer that combines validated Google Form rows with sanitized AC2 lookup JSONL or planned lookup review; AC2 remains source of truth, it does not create/update/delete members, and row-level outputs contain only row numbers, status codes, and issue codes.
- `scripts/member_create_uat_approval.py` and `scripts/ac2_member_create_uat_runner.ps1`: the bounded single-member creation UAT path. The laptop-side approval tool records a controlled reviewer decision for one `READY_FOR_CREATE_REVIEW` row and builds an immutable, single-use create package (validated against `schemas/member_create_uat_package.schema.json`); the AutoCount VM runner validates that package in-process, performs an existing-member duplicate check, assigns only whitelisted fields, reads every assigned field back, and gates a single member-save call behind five explicit confirmation switches plus the fail-closed business confirmations in `config/member_create_uat_business_confirmation.json`. `ExpiryDate=2028-06-30` is now an active assignable field, proven persistent by the synthetic capability probe (durable result SHA-256 `48CC0185EFF59C3A21AC087BC0C120A00B70801599C3F5513675F7950CD1541B`); all four business values are explicitly confirmed. Because the payload shape changed, the package schema is now `member_create_uat_package/v2` and any package built under the previous `v1` contract is refused fail-closed, so a new reviewer decision and a fresh package are required. It is UAT scaffolding, not the production workflow, supports exactly one member, performs no live write here, and performs no member update, deletion, or rollback; a real write still requires the separate explicit operator step. The separate bounded production member gateway is documented in the [member gateway production contract](docs/autocount2-automation/member_gateway_production_contract.md) and remains activation-disabled. See [Single-member creation UAT runbook](docs/autocount2-automation/member_create_uat_runbook.md).
- `scripts/autocount_migration_preflight.py` (with pure contract library `scripts/autocount_migration_preflight_contract.py`): repository-only migration preflight for the AutoCount 2.0 cutover and import data contract. It binds a frozen source dataset to a manifest by cryptographic hash, validates the explicit bounded paste range, checks contract-qualified source-to-destination field mappings, and validates the two external evidence documents (effective import-time field routing, and the actual import execution context across both account-book/company and import surface/entity). It prepares and validates migration evidence only: it never contacts AutoCount, never opens the vendor `.xls` templates, never reads live AutoCount settings or a live session, never writes to production SQL, and never performs, triggers or approves an import. Unknown, partial, stale or unverifiable authority fails closed as `UNKNOWN` and `NOT_IMPORT_READY`, and unrecognised input columns block rather than being silently dropped. The strongest outcome is `REPOSITORY_PREFLIGHT_SATISFIED`, which is not production import approval; production import remains a human/vendor-controlled AutoCount action. Manifest and evidence contracts live in `schemas/autocount_migration_preflight_manifest.schema.json`, `schemas/autocount_migration_routing_evidence.schema.json`, and `schemas/autocount_migration_execution_context_evidence.schema.json`. See [AutoCount migration preflight and manifest runbook](docs/autocount2-automation/migration_preflight_manifest_runbook.md).
- `scripts/autocount_stock_extract.py`: stock extraction/archive workflow for AutoCount stock master, stock balance, and stock movement datasets.
- `scripts/install_autocount_stock_extract_task.ps1`: Windows Task Scheduler installer for the stock extraction job.
- `scripts/autocount_stock_balance_hourly.py`: hourly read-only AC2 stock balance export (#245, **live** on the AC2 server): every run checks the stock ledger against the stored balance and replaces one verified latest pair, a gzipped stock summary feed, an item index and `last_run_status.json` in a Drive for desktop sync folder (no hourly folders in Drive); the first run after midnight also publishes the previous day's ledger close (`--backfill` from 1 Aug 2026, 7-day restate window) and, when analysis is on, the nightly buying analysis set built by `scripts/autocount_stock_analysis.py` (#292; the purchasing file is on since 22 Nov 2026) and, behind its own setting (built, off), the monthly consignment and stock issue units built by `scripts/autocount_consignment_month.py`; local hourly folders and daily files are pruned behind a setting. Errors go by email through `XB Ops Alert Email` (`n8n-workflows/ac2_stock_alert.workflow.json`).
- `scripts/install_autocount_stock_balance_hourly_task.ps1`: Task Scheduler installer for the hourly stock balance export (#245): one hourly trigger with no daily trigger, `\XB\` folder, `-DryRun` by default; each registration needs a separate owner OK.
- `scripts/ac1_sales_history_build.py`: one-off AC1 monthly sales history from the old AutoCount 1 reports: units for the Buying view (in the stock folder), and with `--money` units, Subtotal and Total Cost with AC1's brand and category for the XB Performance Hub (finance folder only; the money build refuses a folder with stock files). Each publish needs the owner's OK. See [AC1 sales history build runbook](docs/autocount2-automation/ac1_sales_history_runbook.md).
- `scripts/autocount_arap_aging.py`: hourly read-only AC2 AR/AP aging export (#321, **live** on the AC2 server): replaces one verified latest set (open items, parties, tracker feed, manifest, `last_run_status.json`) in the archive folder and the private Drive folder; no history. Errors go by email (`n8n-workflows/ac2_arap_alert.workflow.json`). See [AR/AP aging runbook](docs/autocount2-automation/arap_aging_runbook.md).
- `scripts/autocount_arap_tracking.py`: the AR/AP export's tracker files, weekly summary email and daily AP due reminder, called by the hourly export after each successful run; all off by default in the code (`tracker.enabled`, `summary.enabled`, `reminder.enabled`), and the emails name only the suppliers in `ap_scope` (none by default; a list of codes, or `"all"` for every supplier in each export, new ones included). Live on the AC2 server: the tracker, and since 18 Dec 2026 both emails, to the owner's mailbox only. The emails go through `n8n-workflows/ac2_arap_weekly_summary.workflow.json` and `n8n-workflows/accounts_reminder.workflow.json` (both hand the email to `XB Accounts Notice Email`); the weekly summary also sends its figures as a staff report (`report`), shown as the email's HTML layout with the lines as the plain-text part. Since 15 Dec 2026 the daily AP due reminder also sends a table-first `TO DO` report (one row per invoice, `xb.ac2.ap_due_reminder.v2`), and the weekly summary is table-first (`INFO`) with one small-print note and amounts as `S$`.
- `scripts/install_autocount_arap_aging_task.ps1`: Task Scheduler installer for the AR/AP aging export (#321 slice A2): task `\XB\AC2 ARAP Aging`, one hourly trigger at `schedule.run_minute` (:30), `-DryRun` by default; each registration needs a separate owner OK.
- `directlocal/xb_member_sync.py` (with `scripts/ac2_directlocal_member_bridge.ps1`, `scripts/ac2_member_sync_member.ps1` and the installer `scripts/install_member_sync_task.ps1`): the #155 two-way member create sync, **live** on the AC2 server every 15 minutes (AutoCount `GUEST` creates on, Shopify creates off). The daily summary `directlocal/xb_member_sync_daily_summary.py` (installer `scripts/install_member_sync_summary_task.ps1`) is **off** (VM task disabled 6 Dec 2026, n8n workflow deactivated 7 Dec 2026, owner decision); when it ran at 06:40 SGT it sent, under the #288 errors-only rule, nothing on a clean morning unless it carries an action alert (an alert from the runbook's "Hypercare alerts that need action" list, FIRST CREATE or the forms watch's `forms_flow_silent`); a clean morning is only logged (`clean_not_sent`); the daily health check no longer watches the summary (owner, 6 Dec 2026). See [member sync phase 1](docs/autocount2-automation/member_sync_phase1.md).
- `directlocal/xb_member_benefits.py` (with `scripts/ac2_member_benefits_bridge.ps1`, `scripts/ac2_member_benefits.ps1` and `scripts/install_member_benefits_task.ps1`): the #268 member core (S$300 online order to `MEMBER`, plus claim links), installed on the AC2 server; its capped pilot started on 18 Dec 2026 and is paused since 22 Dec 2026 (its `STOP` file), so it writes nothing. See [member core runbook](docs/autocount2-automation/member_benefits_runbook.md).
- `directlocal/xb_member_sync_alert.py` (n8n workflow `n8n-workflows/member_sync_error_alert.workflow.json`): the member sync's errors-only alert (owner, 6 Dec 2026). The sync task runs the sync through it with the same arguments; it emails a refusal, a stopped or crashed run, runs that did not finish, open uncertain writes, a possible duplicate member, a missing member type, an unexpected Shopify write or any other run alert that is not on its closed staff list through `XB Ops Alert Email` (system `MEMBER-SYNC`), at most once per problem per day, and sends nothing while all is fine. Live since 8 Dec 2026 (the sync task runs through it); table-first since 14 Dec 2026 (step E3b). See [member sync phase 1](docs/autocount2-automation/member_sync_phase1.md), "Error alerts".
- `directlocal/xb_member_removals.py` (with `scripts/ac2_member_removals_bridge.ps1`, `scripts/ac2_member_removals.ps1` and `scripts/install_member_removals_task.ps1`): the #268 slice E member removals (an expired `MEMBER` back to `GUEST`; a refunded member core upgrade revoked; undo list and restore). The task runs it through `directlocal/xb_member_removals_status.py`, which writes a codes-only `last_run_status.json` into a Drive-synced folder after every run for the daily health check. On the AC2 server since 16 Dec 2026; the expiry part is **live** since 22 Dec 2026, refund revoke and restore are off. See [member removals runbook](docs/autocount2-automation/member_removals_runbook.md).
- `directlocal/xb_member_tags.py` (installer `scripts/install_member_tags_task.ps1`): the #268 Shopify tags `member-qualified` and `member-bday-month`, **live** on the AC2 server since 23 Dec 2026 (in the code, observe is the default and both write switches are off). See [member tags runbook](docs/autocount2-automation/member_tags_runbook.md).
- `directlocal/xb_member_type_move.py` (with `scripts/ac2_member_type_move_bridge.ps1` and `scripts/ac2_member_type_move.ps1`): the attended one-off move of existing members from type `Default` to `MEMBER` / `GUEST` (#268); no standing schedule. See [member type move runbook](docs/autocount2-automation/member_type_move_runbook.md).
- `scripts/xb_daily_health.py` (installer `scripts/install_daily_health_task.ps1`, workflow `n8n-workflows/xb_daily_health.workflow.json`): the read-only daily health check (**live**, 07:30 SGT on the server PC). It also WARNs on the AR/AP export's tracker, weekly summary and AP due reminder failures (AR/AP accounts notices, slice H; live since 7 Dec 2026). It no longer watches the member-sync daily summary (owner, 6 Dec 2026; live since 7 Dec 2026). Its nightly AC2 sales extract entry (`ac2_sales_export`, 27-hour rule) is live since 14 Dec 2026 (step HS1). Its marketplace orders entry (`sitegiant_orders`) is in the live check since 23 Dec 2026 but switched off until the sales job's next repin (steps HQ1, HQ2, HQ4). Built, not live yet (step HK1): a member or XT till job whose `STOP` file ended its last run shows as paused instead of OK, a broken n8n backup zip no longer counts, and the marketplace entry is not checked while the sales export is paused or off. See [daily health check](docs/daily_health_check.md).
- `scripts/sales_weekly.py` (installer `scripts/install_sales_weekly_task.ps1`): the weekly sales report (slice SW1). Its task runs every Monday: reads the Drive copies of the nightly AC2 sales files, checks them against the S2 feed and manifest, and posts one All channels report, plus the four channel reports when `channel_emails` is on (or one held alert) to n8n on the server PC (the clone it runs from today is older and always posts all five); also an offline Shopify reconciliation command. See [weekly sales by channel](docs/sales_weekly.md).
- `n8n-workflows/sales_weekly_send.workflow.json`: `Sales Reports - Send` (slice SW2, **live** since 19 Dec 2026, to the owner's mailbox only). Receives the sales task's weekly events (and, once updated live, the monthly one) on a Header Auth webhook, sends each report through `XB Accounts Notice Email` (the five `SALES_WEEKLY_*` kinds, live, and `SALES_MONTHLY_ALL`, which stays `[XB sales TEST]` to the operations inbox until it is in the sender's `live_kinds`) and a held week or month through `XB Ops Alert Email` (system `AC2-SALES`); a send it could not hand over is logged as a `SALES-WEEKLY` `send_failed` row for the daily health check. See [weekly and monthly sales by channel](docs/sales_weekly.md).
- `n8n-workflows/xb_kit_retagger.workflow.json`: the daily Shopify kit re-tagger (#269 Part A, **live**, 03:00 SGT in n8n on the server PC). See [kit re-tagger runbook](docs/xb_kit_retagger.md).
- `n8n-workflows/xt_trip_discount_codes.workflow.json`: the XT trip discount codes (#355, **live** since 1 Dec 2026; every 15 minutes 09:00-21:45 SGT since 9 Dec 2026; around the clock from runbook step X18, not live yet). See [XT trip discount codes runbook](docs/xt_trip_discount_codes.md).
- `n8n-workflows/consignment_invoice_check.workflow.json`: the consignment invoice check (**built, off**: imported inactive, settings and called-workflow ids still placeholders). Errors go through `XB Ops Alert Email` (system `CONSIGN-INV`); results and the owner's `INTAKE_TRIAL` trial copies go through `XB Accounts Notice Email`. See [consignment invoice check runbook](docs/consignment_invoice_check.md).
- `n8n-workflows/ap_approvals_*.workflow.json` (shared code `n8n-workflows/shared/xb_ap_approvals.js`) and the approval page `dashboards/ap_approvals/approval_page.html` (finds the `AP approvals` Sheet in the viewer's Google Drive by itself): AP approvals, approve before posting into AutoCount (**set up, off**: Add Row and Save Queue File published, Sync and Daily Notices off, rows off; the v2 supplier bills, the supplier table and `ap_approvals_refresh_lists.workflow.json` are built, not imported). Errors go through `XB Ops Alert Email` (system `CONSIGN-INV`); the daily `AP_APPROVE` and `AP_POSTED` notices through `XB Accounts Notice Email`, each as one table (Supplier / Invoice / Dated / Status; the live sender takes this since 14 Dec 2026, the Daily Notices workflow at "OK AP approvals on"). See [AP approvals runbook](docs/ap_approvals.md).
- `apps-script/xt_intake_sheet/Code.js`: the XT intake sheet's own bound script that fills `Row no.` and stamps each traveller's participant no. once (**live** since 1 Dec 2026; the version here adds a lock so two quick edits cannot stamp a row twice, applied by its README steps with an owner OK). See [its README](apps-script/xt_intake_sheet/README.md).
- `n8n-workflows/xb_heartbeat.workflow.json`: `XB Heartbeat` (**live** since 23 Dec 2026): one small email a day at 07:00 SGT through `XB Ops Alert Email`, watched by the daily health check; the off-PC watch in `apps-script/xb_heartbeat_watch/` waits for the owner. See [daily health check](docs/daily_health_check.md).
- `n8n-workflows/ops_alert_email.workflow.json`: the shared alert email sub-workflow `XB Ops Alert Email` (#288, **live**) that every job above sends its errors through. See [n8n-workflows/README.md](n8n-workflows/README.md) and [alert log table](docs/ops_alert_email_log.md).
- `n8n-workflows/accounts_notice_email.workflow.json`: the shared accounts notice email sub-workflow `XB Accounts Notice Email` (AR/AP accounts notices and the weekly and monthly sales reports, **live**: the weekly AR/AP summary and AP due reminder since 18 Dec 2026 and the five weekly sales reports since 19 Dec 2026, all to the owner's mailbox only; a kind that is not in `live_kinds` goes as a TEST email to the operations inbox). The only route that emails staff about accounts (overdue customers, supplier payments due, invoice checks) and the weekly and monthly sales reports. Each email has a plain-text part and a formatted HTML part (a polished report layout when the caller sends a `report`), sent through the Gmail API; the renderer's one source is `n8n-workflows/shared/xb_email_render.js`. Table-first since 14 Dec 2026 (step E1): a table-first `report` (a status badge, an optional one-line `next`, tables first) and the footer is one small-print line; the subject and recipients stay fixed by kind. AP notices as tables, live in the sender since 14 Dec 2026 (step E4): each daily AP approval notice is one closed table (Supplier / Invoice / Dated / Status, no amounts) that the sender rebuilds and checks, and the two kinds no workflow ever sent (`AP_NOT_KEYED`, `TC_MISSING`) are removed. The `AP Approvals - Daily Notices` workflow (off) is updated to send that table before "OK AP approvals on" (runbook live step 10); the sender refuses its older notices. See [accounts notice email runbook](docs/accounts_notice_email.md).
- `n8n-workflows/accounts_reminder.workflow.json`: `AC2 AP Due Reminder` (AR/AP accounts notices, **live** since 18 Dec 2026, to the owner's mailbox only). Receives the AR/AP export's daily AP due reminder and sends it through `XB Accounts Notice Email` (kind `AP_DUE`); a day with nothing due answers without an email. Since 15 Dec 2026 it also checks and passes on the reminder's table-first `report` (`v2`), still accepting the older `v1` event. See [AR/AP aging runbook](docs/autocount2-automation/arap_aging_runbook.md) (AP due reminder).
- `scripts/mirror_main_to_drive.py`: weekly read-only copy of GitHub `main` into one marked company Drive folder (#273, **live**); no-op when `main` has not moved, never writes outside the marked folder.
- `scripts/install_mirror_main_to_drive_task.ps1`: registers the Sunday 03:00 mirror task for the signed-in user; registering needs a separate owner OK.
- `scripts/xb_pinned_clone.ps1` and `scripts/xb_repoint_task_clone.ps1`: the pinned-clone check every AC2 server installer runs before registering, and the tool that re-points an existing task to a new pinned clone (dry run by default; backup, readback and a rollback line). See [pinned clones runbook](docs/autocount2-automation/vm_pinned_clones_runbook.md).
- `scripts/pii_guard.py`: CI guard that blocks personal data in added lines (#211, #270).

## Configuration Templates

- `config/autocount_sql_probe.example.json`
- `config/autocount_readonly_login_validate.example.json`
- `config/autocount_phase1_reconcile.example.json`
- `config/autocount_broader_surface_discovery.example.json`
- `config/autocount_inventory_operation_discovery.example.json`
- `config/autocount_stock_extract.ac2_smoke.example.json`
- `config/autocount_stock_extract.example.json`
- `config/autocount_stock_extract.from_probe.example.json`
- `config/autocount_stock_balance_hourly.example.json` (#245 hourly stock balance export; fake values only, the real file is the gitignored `config/autocount_stock_balance_hourly.local.json`)
- `config/member_gateway.production.example.json` (closed `xb.member.gateway.config.v2` example; MemberNo is fixed at 20, activation is disabled, the kill switch is on, the adapter is not ready, and all real source, database, network, watermark, and credential bindings remain external)
- `config/mirror_main_to_drive.example.json` (Drive mirror settings with placeholder folders; copy to the gitignored `config/mirror_main_to_drive.local.json`)
- `config/autocount_arap_aging.example.json` (#321 AR/AP aging export)
- `config/member_sync.example.json`, `config/member_sync.live.example.json` and `config/member_sync_daily_summary.example.json` (#155 member sync and its daily summary)
- `config/member_sync_error_alert.example.json` (member sync errors-only alert)
- `config/member_import.live.example.json` (member import: the import's own config copy with its own Shopify app)
- `config/member_benefits.example.json` and `config/member_benefits.live.example.json` (#268 member core)
- `config/member_tags.example.json` and `config/member_tags.live.example.json` (#268 member tags)
- `config/member_removals.example.json` and `config/member_removals.live.example.json` (#268 slice E member removals)
- `config/member_type_move.example.json` and `config/member_type_move.live.example.json` (#268 member type move)
- `config/daily_health.example.json` (#325 daily health check)
- `config/sales_weekly.example.json` (weekly and monthly sales by channel)

Copy example files to local ignored config paths before use. Do not commit credentials, connection strings, production exports, or real operational data.

## Local Output Convention

Keep all generated AutoCount outputs under `C:\XB\autocount_outputs`:

- SQL probe: `C:\XB\autocount_outputs\probe`
- Broader surface discovery: `C:\XB\autocount_outputs\probe\broader_surfaces`
- Inventory operation discovery: `C:\XB\autocount_outputs\probe\inventory_operations`
- Member intake API discovery review: `C:\XB\autocount_outputs\review\member_intake_discovery`
- Member browse extract review: `C:\XB\autocount_outputs\review\member_browse_extract`
- Member lookup review: sanitized console JSON only; no local member data output file is required. The Windows AC2 lookup bridge may parse this JSON for duplicate-check routing, but it must not be used as final write automation.
- Member lookup bridge worker fixture, Gate 3B local bridge readiness, Gate 3C local runtime hardening, Gate 3D local small-batch proof, Gate 3E service-readiness discipline, and Gate 4A manual handoff outputs: `C:\XB\autocount_outputs\review\member_lookup_bridge`
- Gate 5A sanitized recovery-result staging copy (operator PC): `member_lookup_bridge_gate5a_result_copy.jsonl` under the local ignored review root; the original recovery result on the AutoCount host stays unchanged
- Shared-folder handoff VM-local state: `member_lookup_bridge_shared_folder_claim.json`, `member_lookup_bridge_shared_folder_staging_results.jsonl`, `member_lookup_bridge_shared_folder_processed`, and `member_lookup_bridge_shared_folder_failed` under `C:\XB\autocount_outputs\review\member_lookup_bridge`; the private share itself holds only the contract files and stays outside the repository
- Member intake dry-run validation: `C:\XB\autocount_outputs\review\member_intake_validation`
- Member intake dry-run decision review: `C:\XB\autocount_outputs\review\member_intake_decision`
- Phase 1 reconciliation: `C:\XB\autocount_outputs\reconcile`
- Stock extraction: `C:\XB\autocount_outputs\extract\stock`

Raw CSVs and member browse extracts stay local and must not be committed. Member browse output contains PII and personal data; paste back only reviewed sanitized status fields or safe summaries. Decision-review outputs are designed to be PII-free, but they are still local review artifacts and must not be used as final write automation.

## Runbooks And Design Notes

- [System map](docs/system_map.md) (the parts, how they connect, and where each can break)
- [SQL Server local probe runbook](docs/autocount_sql_probe.md)
- [AutoCount stock extraction runbook](docs/autocount_stock_extraction.md)
- [AC2 data guide for people and AI agents](docs/autocount2-automation/AC2_DATA_GUIDE.md) (what each AC2 data file is, where, how fresh, traps; #292, #321)
- [Pinned clones for the AC2 server's scheduled tasks](docs/autocount2-automation/vm_pinned_clones_runbook.md)
- [AC2 hourly stock balance export runbook](docs/autocount2-automation/stock_balance_hourly_runbook.md) (#245)
- [AC1 sales history build runbook](docs/autocount2-automation/ac1_sales_history_runbook.md) (#292)
- [AC2 AR/AP aging runbook](docs/autocount2-automation/arap_aging_runbook.md) (#321)
- [Sales margin builder runbook](docs/autocount2-automation/sales_margin_runbook.md) (runs nightly inside the sales extract)
- [AC2 sales extract runbook](docs/autocount2-automation/sales_extract_runbook.md) (nightly, read-only; live since 2 Dec 2026)
- [Member sync phase 1](docs/autocount2-automation/member_sync_phase1.md) (#155)
- [Member core runbook](docs/autocount2-automation/member_benefits_runbook.md) (#268)
- [Member tags runbook](docs/autocount2-automation/member_tags_runbook.md) (#268)
- [Member removals runbook](docs/autocount2-automation/member_removals_runbook.md) (#268 slice E)
- [Member type move runbook](docs/autocount2-automation/member_type_move_runbook.md) (#268)
- [Shopify kit re-tagger runbook](docs/xb_kit_retagger.md) (#269)
- [XT trip discount codes runbook](docs/xt_trip_discount_codes.md) (#355)
- [Daily health check](docs/daily_health_check.md) (#325)
- [Marketplace returns match](docs/marketplace_returns.md) (built, not live; offline list of Shopee and Lazada refunds with no credit note)
- [Weekly and monthly sales by channel](docs/sales_weekly.md) (live every Monday, to the owner's mailbox only)
- [Consignment invoice check runbook](docs/consignment_invoice_check.md) (not live yet)
- [AutoCount AP poster runbook](autocount-ap-poster/README.md) (installed in dry run, posts nothing; approved consignment invoices to Purchase Invoices)
- [AutoCount item create runbook](docs/autocount2-automation/item_create_runbook.md) (a probe for the test book only, run by hand; the product sheet to AutoCount item sync itself is not built)
- [AP approvals runbook](docs/ap_approvals.md) (not live yet)
- [Ops alert email log table](docs/ops_alert_email_log.md) (#288)
- [Accounts notice email](docs/accounts_notice_email.md) (AR/AP accounts notices and the weekly and monthly sales reports)
- [n8n workflow exports](n8n-workflows/README.md)
- [SIMBA invoice intake](docs/simba_invoice_intake.md) (#244, on hold)
- [Town Council notice intake](docs/town_council_notice_intake.md) (imported, switched off)
- [Drive mirror of main runbook](docs/drive_mirror_runbook.md)
- [AutoCount 2 automation architecture](docs/autocount2-automation/architecture.md)
- [AutoCount 2 API research](docs/autocount2-automation/api_research.md)
- [Inventory intelligence scope](docs/autocount2-automation/inventory_intelligence_scope.md)
- [Inventory operation surface discovery runbook](docs/autocount2-automation/inventory_operation_surface_discovery_runbook.md)
- [Member intake API research](docs/autocount2-automation/member_intake_api_research.md)
- [Member intake field mapping](docs/autocount2-automation/member_intake_field_mapping.md)
- [Member intake local probe runbook](docs/autocount2-automation/member_intake_local_probe_runbook.md)
- [Member intake bootstrap probe runbook](docs/autocount2-automation/member_intake_bootstrap_probe_runbook.md)
- [Member intake session auth probe runbook](docs/autocount2-automation/member_intake_session_auth_probe_runbook.md)
- [Member type browse probe runbook](docs/autocount2-automation/member_type_browse_probe_runbook.md)
- [AC2 member no-save schema probe runbook](docs/autocount2-automation/member_no_save_schema_probe_runbook.md)
- [AC2 member no-save assignment probe runbook](docs/autocount2-automation/member_no_save_assignment_probe_runbook.md)
- [AC2 member fake create probe runbook](docs/autocount2-automation/member_fake_create_probe_runbook.md)
- [Synthetic ExpiryDate capability probe runbook](docs/autocount2-automation/member_expiry_capability_probe_runbook.md)
- [AC2 member browse extract review runbook](docs/autocount2-automation/member_browse_extract_review_runbook.md)
- [AC2 member lookup review runbook](docs/autocount2-automation/member_lookup_review_runbook.md)
- [Member intake local lookup bridge runbook](docs/autocount2-automation/member_intake_local_lookup_bridge_runbook.md)
- [Member intake shared-folder lookup bridge runbook](docs/autocount2-automation/member_intake_shared_folder_lookup_bridge_runbook.md)
- [Member intake n8n direct lookup runbook](docs/autocount2-automation/member_intake_n8n_direct_lookup_runbook.md)
- [Member intake n8n dry-run workflow](docs/autocount2-automation/member_intake_n8n_dry_run_workflow.md)
- [Member intake n8n UAT setup runbook](docs/autocount2-automation/member_intake_n8n_uat_setup_runbook.md)
- [Member intake n8n Gate 2 dummy rehearsal runbook](docs/autocount2-automation/member_intake_n8n_gate2_dummy_rehearsal_runbook.md)
- [Member intake n8n lookup bridge UAT plan](docs/autocount2-automation/member_intake_n8n_lookup_bridge_uat_plan.md)
- [Member intake n8n Gate 4A manual queue handoff runbook](docs/autocount2-automation/member_intake_n8n_gate4a_manual_queue_handoff_runbook.md)
- [Member intake n8n Gate 4A container queue-write workflow](n8n-workflows/member_intake_gate4a_container_queue_write.workflow.json)
- [Member intake n8n Gate 5A manual result-mapping runbook](docs/autocount2-automation/member_intake_n8n_gate5a_manual_result_mapping_runbook.md)
- [Member intake n8n Gate 5A sanitized result-mapping workflow](n8n-workflows/member_intake_gate5a_sanitized_result_mapping.workflow.json)
- [Member intake n8n node contract](docs/autocount2-automation/member_intake_n8n_node_contract.md)
- [Member form intake contract (dry-run validator)](docs/autocount2-automation/member_form_intake_contract.md)
- [Member intake decision review runbook](docs/autocount2-automation/member_intake_decision_review_runbook.md)
- [Member gateway production contract](docs/autocount2-automation/member_gateway_production_contract.md) (retired, never activated)
- [Member gateway production runbook](docs/autocount2-automation/member_gateway_production_runbook.md) (retired, never activated)
- [Single-member creation UAT runbook](docs/autocount2-automation/member_create_uat_runbook.md)
- [AutoCount migration preflight and manifest runbook](docs/autocount2-automation/migration_preflight_manifest_runbook.md)
- [AutoCount 2 MVP plan](docs/autocount2-automation/mvp_plan.md)
- [Extraction surface decision pack](docs/autocount2-automation/extraction_surface_decision.md)
- [AC2 read-only SQL login validation runbook](docs/autocount2-automation/readonly_sql_login_runbook.md)
- [Broader AC2 surface discovery runbook](docs/autocount2-automation/broader_surface_discovery_runbook.md)
- [Phase 1 extraction mapping](docs/autocount2-automation/phase1_extraction_mapping.md)
- [Phase 1 AC2 stock extraction smoke runbook](docs/autocount2-automation/phase1_stock_extract_smoke_runbook.md)
- [Phase 1 reconciliation runbook](docs/autocount2-automation/phase1_reconciliation_runbook.md)
- [Stock reconciliation checklist](docs/autocount2-automation/reconciliation_checklist.md)
- [Security guardrails](docs/autocount2-automation/security_guardrails.md)
- [Data policy](docs/data_policy.md)

## AutoCount Template References

The `migration/` folder contains vendor AutoCount Excel import templates. These are kept as AutoCount reference artifacts, not as migration planning notes or task tracking.

## Data Policy Warning

Do not commit real company operational data to this repository.

This repository must not store:

- Real stock master or product master files.
- Real customer or supplier lists.
- AP/AR records or invoices.
- Bank or payment exports.
- AutoCount database backups.
- Passwords, API keys, or `.env` files.

Real data should stay in approved secure storage outside GitHub. AutoCount workflow outputs should go under `C:\XB\autocount_outputs` on the VM; generic local test outputs should go into ignored folders such as `data/`, `exports/`, `outputs/`, or `exceptions/`.

</details>
