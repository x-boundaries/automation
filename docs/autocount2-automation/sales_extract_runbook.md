# AC2 sales extract runbook (nightly, read-only)

**Status:** live since 2 Dec 2026 on the AutoCount VM: task `\XB\AC2 Sales Extract`, nightly at 02:40 SGT, from the pinned clone `automation-sales-3d1b074` (moved on 24 Dec 2026, 09:51; its first night is 25 Dec, and it reads each item's brand from the item list every night). The night of 24 Dec ran on `3b54edd`, which brought the location overlay's `other_charges` rule and the manifest's `channel_last_invoice` (step HQ1 in the [daily health check](../daily_health_check.md#marketplace-orders-sitegiant)). Built, not on the server yet: the [supplier's full price for goods from overseas](#goods-from-overseas-suppliers). The files go to two folders in the company shared drive `Automation Source Data` since 23 Dec 2026: `Finance/AC2 Sales Margin - finance (cost)` and `Reports/AC2 Sales - stores and channels (no cost)`. [Error alerts](#error-alerts) are live: steps E1-E6 passed, the first night with alerts on was 16 Dec 2026 (`alert_status: no_alert`). The daily health check's sales entry (`ac2_sales_export`, 27-hour rule) is live since step HS1 (14 Dec 2026); its watch on the alert route (`sales_alert_route`, step HS2) is live since 19 Dec 2026 ([daily health check](../daily_health_check.md#ac2-nightly-sales-extract)). Reading the delivered files: [AC2 data guide, section 7](AC2_DATA_GUIDE.md#7-sales-and-margin).

Every example value in this file is fake. This repository is public: never add real figures, customer codes, document numbers, folder paths or IDs to it.

## What it is for

The finance team used to export AutoCount's "Advanced Multi Dimensional" (AMD) report by hand every month to work out the marketplace margin. This job reads the same data from AutoCount every night, the way the hourly stock export reads stock, and feeds the [sales margin builder](sales_margin_runbook.md). The builder then writes the margin dashboard feed, the finance team's two monthly workbooks and the sales team's files (no cost). Nobody needs to export anything by hand.

## What it does each night

`scripts/autocount_sales_extract.py`, task `\XB\AC2 Sales Extract`, daily at `schedule.run_time` (02:40, after the midnight stock close), on the AutoCount VM, from its own [pinned clone](vm_pinned_clones_runbook.md).

1. **Read (read-only).** It opens one connection, checks the identity (below), reads the SQL Server clock, works out the **open months**, and reads each open month **twice** on the same connection. Both reads must give the same rows and sums, or the attempt is retried (`read.max_attempts`, then `unstable_snapshot`).
2. **Stage.** One line file per open month, `ac2_sales_lines_<YYYY-MM>.csv.gz`, in `<archive_root>\staging\<run>\lines`.
3. **Build.** It runs `scripts/sales_margin_build.py` as a child process, with the staged files of the open months, the archived files of the other months, `--as-of` = the SQL Server clock, and `--previous-feed` = the archived feed (so a Final month stays Final). **Any exit other than 0 is a failed run** (`build_failed`, with the builder's own class in `build_failure_class`).
4. **Archive.** Only now: the new month files, the feed and `latest_manifest.json` replace the archived copies together (every copy is written and re-read before any is moved).
5. **Deliver.** The builder's `finance/` files and the manifest are copied to `output.finance_delivery_root`, and its `sales/` files to `output.sales_delivery_root`. A file whose bytes did not change is not rewritten (no needless Drive versions). Changed files go through the stock exporter's `publish_verified_set`: a verified temp file, then an in-place write into the existing file (re-read and hashed), the manifest last, never a rename over the file, because Drive for desktop keeps a renamed-over file as a stray `name (n)` copy in the My Drive root (Dec 2026; see the [stock runbook](stock_balance_hourly_runbook.md#outputs-and-folder-layout)). `last_run_status.json` is written the same way. The job **never creates** a delivery folder (a missing folder is `folder_missing`, so an unmounted drive cannot become a local folder) and **never deletes** anything there.
6. **Status and alert.** `last_run_status.json` in the archive root and the finance folder; an error alert when switched on (below).

A failed step before 4 (the `item_brands` query excepted, see [What it reads](#what-it-reads)) publishes nothing: the archive and both Drive folders keep the last good files. The failed run's staging folder is kept as `<archive_root>\staging\last_failed_run` (only the latest one) for diagnosis; a successful run removes its staging folder.

### Open months

| Month | Read again tonight? |
| --- | --- |
| No archived file yet (from `extract.first_month` on: the first run reads them all) | Yes |
| An archived file without the column `cost_added` (read before [overseas costs](#goods-from-overseas-suppliers)) | Yes, once |
| A damaged archived file | As if it were whole: an open month is read again and its file written new. A kept month stops the night: set its file aside as in [Take a change in](#take-a-change-in) |
| The current month and the previous month | Yes, always |
| Any other month the last feed shows **Provisional** for any platform | Yes, until it is Final |
| A month the last feed shows **Final** for every platform | No: its archived file is used as it is |
| An archived month with no marketplace document (no Final rule) older than the previous month | No |

Each file holds a **whole month**: the builder takes each month whole from the newest file that holds it, so a document cancelled since the last read drops out. Final follows the builder's rules ([Final or Provisional](sales_margin_runbook.md#final-or-provisional)): Lazada about the 5th of the month after next, with no missing fee lines and 3 days without changes; Shopee the 10th of the next month. **A change to a month after it turned Final is not read** (its file is kept); re-reading it needs its archived file removed by hand (owner OK), which makes the next night read it again. Each night counts those changes so they are seen: [Changed since Final](#changed-since-final).

### Changed since Final

Every night, for each kept month, the job counts the invoices and credit notes dated in that month whose `LastModified` is **after the month was last read** (query `changed_since_read`). A cancelled document counts too (cancelling a document saves it). The count only marks the month: the job **never re-reads a kept month by itself** and no figure changes. The marked month shows on the dashboard's Data checks (the feed's `months[].changed_since_final`), as a run warning (counts only) and in `last_run_status.json` and the manifest.

The "last read" time, per kept month (`basis`):

| `basis` | When | Time used |
| --- | --- | --- |
| `recorded` | The month's manifest entry has `read_at_local` (written by every run that reads the month, and carried forward while the month is kept) or the previous manifest read it (`source: "read"`, its `as_of_local`) | That time |
| `latest_change_in_file` | Older archives with no recorded time | The newest invoice or credit-note `last_modified` in the month's archived file, rounded up to the next whole second (the file keeps whole seconds, AutoCount keeps milliseconds, so without it the newest document would count as changed every night). A document saved later than that is a change. Missed: a change saved in the same second as the newest saved document, and a change that happened before the read but after the newest saved document |
| `unknown` | Neither | Not checked (`checked: false`) |

Not seen by this check: till receipts (the check reads invoices and credit notes only) and deleted documents (a deleted document leaves no row to count). Both stay in the month as last read. The cost check below sees both when they carry a cost.

### Cost moved since Final

AutoCount works out the cost of old documents again when stock entries before them change, and does not save the document. So `LastModified` stays the same and the check above cannot see it. Every night the job therefore also reads the cost AutoCount has **now** for each document of a kept month (queries `cost_now` and `pos_cost_now`) and compares it with the month's archived file, to the cent. Both sides include what is added for [goods from overseas suppliers](#goods-from-overseas-suppliers), so a cost that AutoCount has corrected since does not read as moved. A document with such goods may differ by one cent for each of those lines, two cents at least (rounding).

- **What counts:** a document with another cost, and one that is only on one side (added, cancelled, deleted, or moved to another month). Till receipts count when the archived file has them.
- **What you see:** a run warning (counts only), `cost_moved_since_final` in `last_run_status.json` and the manifest, and `months[].changed_since_final.cost` in the feed (`documents`, `then`, `now`, `change`). The Performance Hub shows it under Needs attention and on Data issues. The amount is all channels together.
- **What does not happen:** no figure changes and the month is not read again.

### Goods from overseas suppliers

AutoCount takes some receipts from overseas suppliers into stock below the supplier's price. It keeps one moving average per item and stock location, so the cost of every later sale reads a little too low. AutoCount is not changed. The reports add the missing part (built, live at the next sales repin).

**How it works, every night** ([`scripts/overseas_cost.py`](../../scripts/overseas_cost.py)):

1. A goods receipt or supplier invoice that moved stock and is not in SGD is an overseas receipt. What it lacks is its line amount in S$ less its cost in stock.
2. That part is followed through all stock movements, in date order: into the average, to other locations, to sales and returns. AutoCount's own cost of each movement stays the base. Goods that never came on such a receipt keep AutoCount's cost exactly.
3. **An estimate never gets more than the item's receipts lacked.** A sale whose cost matches no average gets an estimate: never below nil, and never over the largest share that the item's receipts lacked so far. The same limit holds when an average is not sound. That happens when goods were sold before their receipt was keyed and AutoCount kept their cost: what is left can then be close to nil or below it. An average is not sound when over a tenth of it is missing, the most that a receipt may lack.
   - **A sale that matches a sound average gets that average's part, up to a tenth of its cost.** That can be more than any receipt lacked, when other units left at the item list's cost and took nothing with them. The total stays right. When it is clearly more (more than 1.25 times the largest share so far plus a cent a unit), the sale keeps its amount and counts as an estimate.
   - **What the limit cuts stays in the average.** The note counts it for the month that reports the sale, each amount once a month and never more than is missing. Goods on a delivery order count in the month of their invoice, and not before there is one. What is cut from a transfer or an adjustment is not in the note. It is under `totals` in `overseas_cost_check.json`: in `in_stock`, or in `sold_before` when the last units left with it.
   - **A return** takes the part of the parcel it came from: the sale of the same order with the nearest cost.
4. An invoice made from a delivery order takes the order's part, in the invoice's month.
5. The result is the column `cost_added` in the month's line file. `cost` stays AutoCount's own. Every report shows `cost` + `cost_added`.

It ends by itself: a receipt that holds the full price lacks nothing. A kept month keeps what was added when it was read.

**What each warning means.** They start with `overseas_cost:` and give item codes. `overseas_cost_check.json` in the archive folder names the documents. It never goes to Drive.

| Warning | Meaning | What to do |
| --- | --- | --- |
| Receipt lines do not look right | The missing part is below zero or over a tenth of the stock cost. Nothing is added for them | Check the receipt's price and cost in AutoCount |
| Impossible cost | A movement costs over S$100,000 a unit. The reports show the average for it, and no other sale is touched | Correct the document in AutoCount. The line then rights itself |
| Value without a quantity | A stock adjustment changed a value only. If the next sale shows that AutoCount took it into the average, it counts as making up for the missing part first, so nothing is added twice | Check that this is what the adjustment was for |
| A kind of movement this job does not know | It is followed at the average like the others | Tell the maintainer: add it to `KNOWN_KINDS` after a check |
| Sale lines with a cost but no stock movement and no delivery order | Nothing is added to them | Look the documents up in AutoCount |
| Many estimates | The share of sales with an estimated part is over twice the first night's, and over 2%. Usual cause: receipts were corrected, but AutoCount has not worked out its costs again | Ask for AutoCount's cost recalculation. Until then margins can read too high, and the note says so |

**The note beside the margins** is written by the builder: the amounts for the newest month and since the first month. It names a month when cost that could not be followed to a receipt could move that month's margin by over 0.05 points, and says by how many points it could be off, up or down. It goes when nothing is added. A `cost_note` in the settings comes first; if both do not fit in 400 characters, only the builder's note shows and a warning says so.

**Counts** are in `last_run_status.json` (`overseas_cost`) and the manifest (`data_checks.overseas_cost`): receipts left out, impossible costs, values without a quantity, unknown movements, sales without a movement, the share of estimates tonight and on the first night, and per month the lines with an added part, the estimates and the sales with no history.

**First night.** Every archived month has no `cost_added` yet, so all months are read again once. Final months stay Final, and the added cost alone does not show as `restated`: that mark follows AutoCount's own figures. A document that changed in AutoCount after its month went Final is taken in on this night too, and does show as `restated`.

**Undo.** Copy the archive folder before the switch. To go back, point the task at the old clone **and** put the copied archive folder back. The clone alone is not enough: the old builder refuses a line file with the new column.

### Take a change in

**With the owner's OK:** set the month's archived line file `lines\ac2_sales_lines_<YYYY-MM>.csv.gz` aside (move it to a dated folder outside `lines\`; never delete it). The next night reads that month again as a month with no archived file, and the builder marks any change to a Final month under `restated` (the month stays Final).

## What it reads

Fixed `SELECT` texts. Their `?` parameter markers take only the month window and, in the check queries, a kept month's window and last read time (`changed_since_read`, `cost_now`, `pos_cost_now`) and one customer account (`newest_invoice_created`). Their SHA-256s are in the manifest and in `--dry-run-config`.

| Query | Source | Proven by |
| --- | --- | --- |
| `invoice_lines` | Invoices (`IV`/`IVDTL`) and credit notes (`CN`/`CNDTL`) of **every customer**, `Cancelled = 'F'`, `DocDate` in the month. One row per document, item code and stock location: SubTotal = `LocalSubTotalExTax` (ex-GST), cost = `IVDTL.LocalTotalCost` or `CNDTL.Qty * UnitCost`, credit notes x -1, description from the item master, Order ID and marketplace order number from the header UDFs, the header's `LastModified`, the item's group, category and brand | Read-only VM check of 1 Dec 2026: reproduces the finance team's October AMD export document for document (every difference was a document re-saved after the export) |
| `pos_lines` | Till receipts (`Pos`/`PosDtl`), `Cancelled = 'F'`, one row per receipt and item code; outlet and stock location from the till terminal (`PosTerminal`); cost from the till's stock-ledger rows (`StockDTL` DocType `OS`, same DocKey) as `-SUM(Qty * Cost)`. Read when `extract.include_pos` is `true` (the setting for install) | Outlet and `OS` link: read-only VM check of 1 Dec 2026. Line amount: the S2 dry run matched every receipt's ex-GST total to the cent, August to November 2026, on both tills |
| `other_documents` | Counts of cash sales (`CS`) and debit notes (`DN`) in the month. None exist today; one appearing stops the run (`unsupported_documents`) rather than leaving sales out | Read-only VM check of 1 Dec 2026 |
| `changed_since_read` (check) | Per kept month: the count and newest `LastModified` of invoices and credit notes (cancelled ones included) dated in the month and saved after the month was last read. See [Changed since Final](#changed-since-final). Read once, after the month reads are stable | Read-only VM check of 8 Dec 2026: invoices of a Final month re-saved weeks after the read |
| `cost_now` (check) | Per kept month: the cost now of each invoice and credit note, with the same columns, signs and filters as `invoice_lines`. See [Cost moved since Final](#cost-moved-since-final) | Not run on the live database yet. On the first night after the update, compare a month whose cost did not change: it must show no moved cost |
| `pos_cost_now` (check) | The same for till receipts, as in `pos_lines`. Only when `extract.include_pos` is `true` | Not run on the live database yet, as above |
| `delivered_not_invoiced` (check) | Delivery orders (`DO`/`DODTL`, not cancelled) with units not yet carried to an invoice (`Qty - TransferedQty`), counted per DO month, stock location and customer account: documents, lines, units. The manifest adds the accounts up away; the builder gets them (`--delivered`) only to put the units in their channel and customer group in the feed. A customer that trades on delivery orders only is not in sales until invoiced; this shows how much is waiting | Read-only VM check of 8 Dec 2026 |
| `till_times` (check) | `DocNo` and `CreatedTime` (when it was rung) of every till receipt that is not cancelled, `DocDate` from `extract.first_month` to the end of this month, read once a night. `Pos.DocDate` is the day the counter was opened. The builder gets it as `--till-times` ([till days](sales_margin_runbook.md#till-receipts-on-the-day-they-were-rung)); the line files keep `DocDate`, and no month is read again for it. Only when `extract.include_pos` is `true`; a failure stops the run | `CreatedTime`: read-only VM check of 15 Dec 2026 (Singapore time, filled on every receipt). The query itself has not run on the live database yet |
| `newest_invoice_created` (check) | Per customer account of Shopee, Lazada and Shopify (the builder settings' `platforms`, or the view named `shopify`): the newest `CreatedTimeStamp` of its invoices that are not cancelled. One time per channel, for the daily health check's "Marketplace orders (SiteGiant)" row | Read-only VM check of 22 Dec 2026: `CreatedTimeStamp` is filled on every invoice; `LastModified` moves again days later, so it cannot show when an order arrived |
| `item_brands` (check) | `ItemCode` and `ItemBrand` of the item list, filled brands only, read once a night. The builder gets it as `--item-brands`, so a brand filled in AutoCount later reaches every month, kept ones too ([Brand](sales_margin_runbook.md#brand)); no month is read again for it. It only names brands, so it never stops the run: if it fails or comes back empty, the files are written with the brands on the sales lines and the manifest has a warning starting `item_brands:` | Not run on the live database yet. The same two columns `invoice_lines` already reads from the same table. On the first night after the update, an item whose brand was filled after its month was Final must show that brand in the feed. Before that night, run it once by hand, read only |
| `stock_movements` (check) | Every row of the stock ledger (`StockDTL`) since the first, with the document number of an invoice, credit note or till receipt and the marketplace order number. For [goods from overseas suppliers](#goods-from-overseas-suppliers), as the next three. Read once a night; a failure stops the run | Read-only VM check of 24 Dec 2026: under a second |
| `overseas_receipts` (check) | Lines of goods receipts (`GR`/`GRDTL`) and supplier invoices (`PI`/`PIDTL`), not cancelled, in another currency than SGD: `LocalSubTotal`, the line amount in S$ | As above |
| `item_costs` (check) | The item list's cost of one stock unit (`ItemUOM`, `Rate = 1`), which AutoCount takes when an item has no stock | As above |
| `order_links` (check) | Which delivery order line each invoice line was made from, and the invoice's day (`DocTransfer`, invoices not cancelled) | As above |

Lines with no item code keep their amounts as item `NO-ITEM-CODE` ("Line without an item code"); the manifest counts them per month (`no_item_code_rows`).

## Safety contract

- **Read-only.** `SELECT` only (each text is checked for write, DDL, `INTO`, `EXEC`, separators and comments before use), `ApplicationIntent=ReadOnly`, `READ COMMITTED`, `SET LOCK_TIMEOUT`, a query timeout, one connection per attempt.
- **Identity**, on every connection before any business query (the stock export's check): the `sa` login is always refused; `DB_NAME()` must be `source.expected_database`; login, user and database must equal the machine's `AUTOCOUNT_EXPECTED_SQL_*` variables (the ones the stock export already uses); a sysadmin or db_owner identity only with `identity.allow_privileged_identity: true` (a warning is recorded).
- **Fail closed:** two documents with one number in a month (`duplicate_document`), a row outside its month, a non-number in a number column, cash sales or debit notes, an unreadable archived feed, a builder stop or a failed archive write publish nothing.
- **Privacy:** the console output, `last_run_status.json` and `latest_manifest.json` carry counts, sums per month, file hashes, status texts, month reasons and the builder's warnings (item codes, till days and counts): never a customer name or code or a document number. The line files (with cost, customer codes and document numbers) and `overseas_cost_check.json` (document numbers) stay in the VM archive and are never copied to Drive. The finance folder holds cost and margin (finance team and owner only); the sales folder holds no cost.
- A lock (`.ac2_sales.lock`, the stock export's rule) stops a second run from overlapping.

## Settings

Example: [`config/autocount_sales_extract.example.json`](../../config/autocount_sales_extract.example.json) (fake values). The real file lives on the VM, outside the pinned clone. Unknown keys stop the run.

| Key | Meaning |
| --- | --- |
| `timezone` | `Asia/Singapore` (needs `tzdata` for the task's Python) |
| `schedule.run_time`, `schedule.logon_type` | Daily start `HH:MM`; `S4U` with Windows sign-in (or `Password` with a SQL login) |
| `source.*`, `identity.*`, `read.*` | As the stock and AR/AP exports. `identity.allow_privileged_identity` must be `true` while the task account is a sysadmin |
| `output.archive_root` | Local VM folder: `lines\`, `sales_margin_feed.json`, `latest_manifest.json`, `overseas_cost_check.json`, `last_run_status.json`, `alert_state.json`, `staging\`, the lock |
| `output.finance_delivery_root` | The finance Drive for desktop folder (feed, workbooks, per-item per-day file, manifest, status). `null` = not delivered |
| `output.sales_delivery_root` | The sales Drive for desktop folder (sales lines, deductions, weekly store file: no cost). `null` = not delivered |
| `extract.first_month` | The first month ever read (`YYYY-MM`) |
| `extract.include_pos` | Read till receipts too. `true` for install (the dry run proved the till line amount); `false` leaves the store views without till sales |
| `build.settings_path` | The builder's settings file on the VM ([sales margin runbook, Settings](sales_margin_runbook.md#settings)): real customer codes, fee codes, views. Its `discount_item_codes` must list `NO-ITEM-CODE` (the extract's placeholder for a line with no item code), or the settings check refuses it. Its optional `cost_note` is one line shown beside every margin (the feed, both workbooks, the Hub and its Excel exports), for example while some costs are being corrected. Take it out when it no longer holds. The wording can be private, so it is never in this repository. Margins use AutoCount's own cost, plus the missing part of [goods from overseas suppliers](#goods-from-overseas-suppliers), whose note the builder writes itself |
| `build.timeout_seconds` | The builder's time limit (default 900, at most 1800: half the task's 60-minute limit, so a slow build is a failed run with a status and an alert, not a silent kill) |
| `alert.*` | Error alerts, below. Off by default |

`--dry-run-config` checks the settings (and the builder settings file) and prints the query hashes; it reads no data.

## Exit codes and status

- `0`: success, and each configured Drive folder got its files.
- `1`: anything else (failed run, or a Drive copy failed). Task Scheduler shows the code; `last_run_status.json` says why.

`last_run_status.json`: `status`, `failure_class`, `build_failure_class`, `build_warnings` (the builder's warnings: item codes, till days and counts, for example a fee-group item nobody listed that was shared as a discount; also in the manifest's `warnings`), `message`, `as_of_local`, `months_read`, `months_kept`, `month_status` (the builder's reason text per month and platform), `changed_since_final` (kept month -> documents changed since its last read; months with none are left out), `cost_moved_since_final` (kept month -> documents with another cost now; months with none are left out), `overseas_cost` (counts, see [Goods from overseas suppliers](#goods-from-overseas-suppliers)), `delivery` (`finance`, `sales`), `delivery_status`, `files_written`, `alert_status`, `alert_http_status`.

`latest_manifest.json`: per month, the rows, documents, source lines, qty, SubTotal and cost in all and per document type, the no-item-code row count and the line file's SHA-256, with `read_at_local` (or `"source": "kept"` with the carried `read_at_local` and `changed_since_read`: `checked`, `since`, `basis`, `documents`, `by_doc_type`, `last_change`, and `cost` with `documents`, `then`, `now`, `change`); `changed_since_final`; `cost_moved_since_final`; `data_checks` (`delivered_not_invoiced` rows, `customer_group_unmatched`, `placeholder_item_lines`: counts only; `channel_last_invoice`: when the newest `shopee`, `lazada` and `shopify` invoice was created, `null` when the settings name no account for it or it has none; `overseas_cost`: counts). The cost per month is AutoCount's own, without the added part; the query and settings hashes; every output file's SHA-256.

### Failure classes

| `failure_class` | Meaning | What to do |
| --- | --- | --- |
| `config_invalid`, `timezone_unavailable` | Settings (or the builder settings file) invalid; no time zone data | Fix the file; install `tzdata` for that Python |
| `already_running`, `stale_lock` | Another run holds the lock; a lock left by a killed run could not be cleared | Check no run is active, then remove `.ac2_sales.lock` |
| `identity_refused` | `sa`, another database, a context mismatch, or a privileged identity without the setting | Fix the task account or settings; never use `sa` |
| `credential_unavailable`, `source_error` | SQL login password unreadable; connection or query failed (a missing column shows here) | Check SQL Server; compare the columns with this runbook |
| `lock_timeout`, `unstable_snapshot` | Locked or changing data on every attempt | Usually passes the next night; repeated: check for a long posting job |
| `duplicate_document` | Two AutoCount documents of one type share a number in a month | Check the numbering in AutoCount |
| `unsupported_documents` | A cash sale or debit note appeared | Extend the extract (new slice) before relying on the figures |
| `previous_feed_unreadable` | The archived feed is damaged | Rename it aside (owner OK): the next run rebuilds and Final months are decided again |
| `build_failed` | The builder stopped; `build_failure_class` names why ([builder hard errors](sales_margin_runbook.md#hard-errors)), `crashed` or `timeout` | Follow the builder's table; the inputs are in `staging\last_failed_run` |
| `latest_publish_failed` | The archive copies could not be replaced | Check disk space and permissions |
| `internal_error` | A bug | Keep `staging\last_failed_run` and report it |

Delivery statuses (per folder): `handed_to_drive_sync_folder`, `not_configured`, `folder_missing` (the folder does not exist: Drive for desktop not running or path wrong), `verify_failed`, `copy_failed`, `skipped_failed_run`.

## Error alerts

Live since 16 Dec 2026. In this repository the setting is **off by default** (`alert.webhook_enabled: false`) and the n8n export ships inactive. A copy of the AR/AP export's alert path ([AR/AP runbook, A3](arap_aging_runbook.md#a3-error-alerts)): same settings, secret handling (`alert.secret_env_var`; Credential Manager only with a Password logon), de-duplication and `alert_status` values, reusing the stock exporter's helpers.

- Conditions: `run_failed` (keyed by `failure_class`, and by `build_failure_class` for a builder stop, so a different problem is a new alert) and `delivery_failed` (`folder_missing`, `verify_failed` or `copy_failed`). Severity ERROR. A still-open problem is repeated each night (`alert.repeat_hours` 20); recovery sends nothing. Not alerted: a run that never starts (VM off, task disabled) and invalid settings (`alert_status: skipped_config_invalid`).
- Event `xb.ac2.sales_alert.v1`, exactly: `schema`, `event` (`ac2_sales_alert`), `run_id`, `run_day_local`, `alert_kind`, `status`, `failure_class`, `build_failure_class`, `conditions`, `delivery_status`. No customer, document, item, amount, path or message.
- n8n workflow `AC2 Sales Extract - Error Alert` ([`n8n-workflows/ac2_sales_alert.workflow.json`](../../n8n-workflows/ac2_sales_alert.workflow.json)) checks it and calls `XB Ops Alert Email` with system **`AC2-SALES`** (added to that sub-workflow's closed list). The email is table-first (email tables step E3a): the subject is the outcome, `[XB alert] Sales extract failed` or `[XB alert] Sales extract: Drive copy not updated` (no date or run id, so repeats of one problem share one Gmail thread), the body is one table row (What / Status / Count / Action), "Next: Forward this email to Claude." and one small-print line with the night, run id, failure class (for a builder stop also the builder class, for example `unknown_fee_item`) and this runbook's name. It needs the sender's table-first `report` input (email tables step E1).
- An alert, sent or lost, never changes the run's status, exit code or files.

### Live steps (E1-E6)

Each step needs its own owner OK, given with its OK words (the Controller may put several in one prompt; each still has its own pass check and stop). n8n steps run on the server PC through the local API `http://127.0.0.1:5678/api/v1` only; VM steps run as the task's Windows account. Results go to the private mailbox only: never the secret, the webhook path or the operations inbox address. A copy of the AR/AP alert's proven steps ([AR/AP runbook, A3](arap_aging_runbook.md#a3-error-alerts), E1-E6, live since Nov 2026); the alert workflow is the same graph and settings as `AC2 ARAP Export - Error Alert` (pinned by its tests).

Why it is safe to switch on: errors only (at most one ERROR email a night, only for a failed run or a failed Drive delivery); the email goes through `XB Ops Alert Email` (system `AC2-SALES`), never Telegram; the alert code already ships in the extract's pinned clone (it came with S2), so the VM change is settings only; an alert, sent or lost, never changes the run's status, exit code or files.

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| E1 | **Sender check (read only).** Done on 7 Dec 2026: the email-format update of `XB Ops Alert Email` brought `AC2-SALES` into its system list. Read the live workflow through the local API: `'AC2-SALES'` is in `Validate Alert Request`'s `SYSTEMS`, the trigger declares the `report` input (the email tables step E1 update; without it every sales alert is refused and answered 500), and the workflow is published (`activeVersionId` equals `versionId`). If either is missing, stop: re-importing the sender is its own step (back up, diff node by node, re-import, read back). | none (read only) | None. |
| E2 | **Secret and credential.** The owner generates a new random secret and keeps it (never in chat, the repo or a mailbox file; a different secret from the stock and AR/AP alerts). On the server PC: create a new Header Auth credential, header name `X-XB-Alert-Token` (the extract's default `alert.auth_header_name`), value = that secret. On the VM, signed in as the task's account, store it without echoing it (paste with a **right-click**; Ctrl+V at `Read-Host` stores a control character): `$s = Read-Host -AsSecureString "Alert secret"` then `[Environment]::SetEnvironmentVariable("XB_AC2_SALES_ALERT_SECRET", [System.Net.NetworkCredential]::new("", $s).Password, "User")`. | "SALES ALERT SECRET" | Delete the new Header Auth credential; `[Environment]::SetEnvironmentVariable("XB_AC2_SALES_ALERT_SECRET", $null, "User")` on the VM. |
| E3 | **Import inactive** [`ac2_sales_alert.workflow.json`](../../n8n-workflows/ac2_sales_alert.workflow.json) from the merged `main` as a new workflow. In a git-ignored local import copy only: replace `REPLACE_WITH_SALES_ALERT_WEBHOOK_PATH` with a new private, unguessable path (not another alert's) and `REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID` with the sender's ID; bind the E2 Header Auth credential on the webhook. Read back: inactive, MCP off, no saved executions (`saveDataErrorExecution` and `saveDataSuccessExecution` `none`), the path and the sender ID set, the credential bound, `Send Alert Email` still pins system `AC2-SALES`. | "SALES N8N IMPORT" | Archive or delete the inactive `AC2 Sales Extract - Error Alert` (never active; nothing calls it). |
| E4 | **Test event** (sends one email). In the editor, listen for a test event; from the server PC POST the fake event below to `http://127.0.0.1:5678/webhook-test/<private path>` with the secret header. Pass: one email `[XB alert] Sales extract failed` with the row "Nightly sales extract \| FAIL" and "run 00000000 \| failure internal_error" in the small print, one `sent` row with system `AC2-SALES` in `xb_alert_email_log`; the same event with an extra key answers 400 and sends nothing; without the header 403. | "SALES TEST EMAIL" | None needed (nothing is active). The one test email cannot be recalled. |
| E5 | **Activate** `AC2 Sales Extract - Error Alert`; read back `active: true` (and `activeVersionId` equals `versionId`) through the local API. | "SALES ALERT ACTIVATE" | Deactivate it. The VM then gets 404 and records `send_failed` for a failed night; runs and exit codes are unchanged. |
| E6 | **VM: switch alerts on** (settings only). Back up the extract's settings file next to it (`<settings>.bak-<date>`). Set `"alert": {"webhook_enabled": true, "webhook_url": "https://<n8n host>/webhook/<private path>", "secret_env_var": "XB_AC2_SALES_ALERT_SECRET"}` (other keys default), open a **new** PowerShell window and run `--dry-run-config` with the task's `python.exe` from the task's pinned clone (pass: the settings are valid). Then wait for the next 02:40 run. Pass: `last_run_status.json` shows `status: success` and `alert_status: no_alert` with `alert_http_status: null`. Because the secret is checked on every run, `no_alert` proves the S4U task sees the variable; `secret_unavailable` means it does not. | "SALES ALERTS ON" | Restore the settings backup (or set `alert.webhook_enabled` back to `false`; the next run shows `disabled`); optionally delete `alert_state.json` in the archive root. |

After E6 (never before E5: a bound but inactive alert gives a false FAIL in the morning email): the daily health check's step HS2 binds the alert workflow's ID in its `WATCH` list and sets `sales_alert_route` to `on`, so a lost alert (`send_failed`, `secret_unavailable`, `error`) shows in the next morning's health email. Then update the README's "AC2 sales and margin" errors line and the AC2 data guide's rule 3 sales note (and its Drive copy) to say the alert is live.

Fake test event for E4:

```json
{"schema": "xb.ac2.sales_alert.v1", "event": "ac2_sales_alert", "run_id": "00000000000000000000000000000000", "run_day_local": "2026-11-19", "alert_kind": "new", "status": "failed", "failure_class": "internal_error", "build_failure_class": null, "conditions": ["run_failed"], "delivery_status": "skipped_failed_run"}
```

**What the daily health check adds** (independent of E1-E6): the alert cannot report a night that never started (VM off, task disabled) or invalid settings. The health check's `ac2_sales_export` job covers those: it reads the finance folder's `latest_manifest.json` at 07:30 and WARNs when the sales figures are more than 27 hours old (FAIL after 51 hours, or when the manifest or status file is missing) ([rules](../daily_health_check.md#rules)).

## Install (VM)

Only after the PR is merged, the read-only dry run has passed and the owner has said OK for this install. The VM prompt for these steps lives in the private mailbox. Run in Windows PowerShell 5.1 from `C:\XB\vm-work`; never inside `C:\XB\automation` or a pinned clone, never with `sa`.

1. **Folders (owner hand step).** In Google Drive, create the finance folder and the sales folder, each shared only with the people the owner names (the finance folder holds cost and margin); confirm both appear under the VM's Drive for desktop drive.
2. **Pinned clone** at the approved merge commit: `C:\XB\golive\automation-sales-<sha7>` ([pinned clones runbook](vm_pinned_clones_runbook.md) steps 2 and 3; the check must print nothing).
3. **Settings** outside the clone: the extract settings (real server, book, archive root, both Drive folders, `first_month`) and the builder settings (real customer codes, fee codes, views; from the dry run). `identity.allow_privileged_identity: true` while the account is a sysadmin.
4. **Check:** `python.exe <clone>\scripts\autocount_sales_extract.py --config <settings> --dry-run-config` with the task's own `python.exe` (full path).
5. **Installer dry run, then register:**

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File <clone>\scripts\install_autocount_sales_extract_task.ps1 -UserId "<VM>\<account>" -ConfigPath <settings> -PythonExe <python.exe> -DryRun
   ```

   It must print `Pinned clone: yes.` and `(disabled)`. Then the same line without `-DryRun`. The task is created **disabled**.
6. **First run by hand** with the same `python.exe` and settings (not through the task): exit code 0, `last_run_status.json` `status: success`, both delivery statuses `handed_to_drive_sync_folder`, the files visible in both Drive folders, the October figures as in the dry run.
7. **Enable** (owner OK): `Enable-ScheduledTask -TaskPath '\XB\' -TaskName 'AC2 Sales Extract'`. Check the next morning: Task Scheduler last result `0`, a new `last_run_status.json`.

**Stop it:** `Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'AC2 Sales Extract'`. Nothing else needs undoing: the job writes only its archive root and the two Drive folders.

## Tests

- [`tests/test_autocount_sales_extract.py`](../../tests/test_autocount_sales_extract.py): the read-only query contract, settings, the month windows and the open-month matrix, the line rows, end to end with a fake SQL source and the real builder (first run, unchanged second run, Final month kept, changes after Final counted but never re-read, every fail-closed path publishing nothing, Drive folder missing, till receipts, the newest invoice time per channel, privacy canaries), alerts, the CLI and the installer (static, parse, Windows PowerShell 5.1 `-DryRun`).
- [`tests/test_overseas_cost.py`](../../tests/test_overseas_cost.py): the rules for goods from overseas suppliers, on made-up stock ledgers checked against the same ledgers booked at the full price.
- [`tests/test_ac2_sales_alert_workflow.py`](../../tests/test_ac2_sales_alert_workflow.py): the n8n alert export, run with Node against real events and the shared sender's own check.
