# AC2 data guide: what AutoCount data exists, where, and how to use it

For people, and for their Claude Code or other AI agents. Point your agent at this file (or install it as a skill, see [Use it as a Claude Code skill](#use-it-as-a-claude-code-skill)) before you ask it about stock, sales, sales margin, buying, purchasing, or what customers owe us and what we owe suppliers.

A copy of this guide lives in the root of the shared folder `Automation Source Data` (in the company shared drive) as `README - for AI agents.md`; it was moved there from `Reports` on 29 Dec 2026. The repository version (`docs/autocount2-automation/AC2_DATA_GUIDE.md` in the automation repository) is the source; if the two differ, the repository wins. A PR that changes AC2 data (files, fields, schedules or switches) updates this guide in the same PR, and the Drive copy is updated in place after it merges (it is kept, never replaced: it may carry private detail this public file cannot).

**Status (24 Dec 2026):** all four data folders moved from the owner's My Drive into the company shared drive on 23 Dec 2026; their names stayed the same. Hourly stock balance, daily close, buying analysis, the purchasing file and AR/AP aging are all live. The purchasing file has been on since 22 Nov 2026 (see [section 4](#4-purchasing-file-292)). The nightly sales and margin files went live on 2 Dec 2026 (see [section 7](#7-sales-and-margin)). The [consignment and stock issue months](#consignment-and-stock-issue-months) are built but not switched on yet. The hourly [open purchase order file](#open-purchase-orders-hourly) is on since 24 Dec 2026, 12:00.

Every example value in this guide is fake (`FAKE-0201`, `LOC-A`, `C-001`, `Example Vendor`). This repository is public: never add real figures, names, codes or folder IDs to it.

## Start here

1. **The data is files in Google Drive**, written by scheduled jobs on the AutoCount 2 (AC2) server. Nothing here talks to AutoCount directly, and nothing here may write to AutoCount.
2. **All of it is in the company shared drive**, in four folders under `Reports` and `Finance`:
   - `Reports/AC2 Stock Balance (daily)`: stock, sales units, buying analysis, purchasing units, and the one-off AC1 sales history (units);
   - `Finance/AC2 ARAP Aging (latest)`: what customers owe us (AR) and what we owe suppliers (AP);
   - `Finance/AC2 Sales Margin - finance (cost)`: sales with cost and margin, the finance team's monthly margin workbooks, the margin feed, and the one-off AC1 money history;
   - `Reports/AC2 Sales - stores and channels (no cost)`: sales lines, marketplace deductions and the weekly store sales file, without cost or margin.
3. **You can only read what has been shared with you.** The owner shares the folders with the staff who need them. If your agent cannot see a folder, ask the owner; do not ask anyone to make it public. See [Access](#access).
4. **Check freshness first, every time,** from the published data's own as-of time in the folder's `latest_manifest.json` (for the sales files, the one in the finance folder; see [section 7](#7-sales-and-margin)). `last_run_status.json` only explains a failed or undelivered run. See [Rules for reading](#rules-for-reading).
5. **It is confidential.** Stock, sales, cost, margin, vendor and AR/AP data is company business data. Keep it inside company tools. See [Privacy](#privacy).

## Index of extracts

| Extract | Drive folder | Updates | Main files | Answers |
| --- | --- | --- | --- | --- |
| [Hourly stock balance](#1-hourly-stock-balance-245) (#245) | `AC2 Stock Balance (daily)` | Every hour at :00 | `stock_balance_latest.csv`, `stock_item_index.json.gz`, `stock_dashboard_feed.json.gz` | How many units, where, right now; negatives; low stock |
| [Daily close](#2-daily-close-history-245) (#245) | same, `daily/<YYYY-MM>/` | Once a day, just after midnight | `stock_close_<YYYY-MM-DD>.csv` | Stock at the end of any day since 1 Aug 2026 |
| [Buying analysis](#3-buying-analysis-files-292) (#292) | same, top level | Nightly, just after midnight | `analysis_*.json.gz`, `analysis_manifest.json` | Units sold by item, outlet, day and channel; stock-outs; placement gaps; size mix; slow sellers |
| [Purchasing file](#4-purchasing-file-292) (#292) | same, top level | Nightly, with the buying files, **only if switched on** | `analysis_purchasing.json.gz` | Open PO units, goods received, vendor lead days |
| [Open purchase orders](#open-purchase-orders-hourly) | same, top level | Every hour at :00 (since 24 Dec 2026) | `purchase_orders_open.json.gz`, `purchase_orders_manifest.json` | What is still to arrive, per order and item; when goods of an order arrived |
| [Consignment and stock issue months](#consignment-and-stock-issue-months) | same, top level | Nightly, with the buying files; each closed month is written once. **Only if switched on** | `consignment_<YYYY-MM>.json.gz`, `consignment_mtd.json.gz`, `stock_issues_<YYYY-MM>.json.gz` | Units sold and issued per consignment vendor and item; items with no clear vendor; stock issues by reason |
| [Restock list](../restock_list.md) | Its own folder, named at go-live | Every hour at :15, **built, not switched on yet** | `restock_list.json` | What is at or below the reorder level staff typed for it, by place; what to move and what to order |
| [Auto-sync list](auto_sync_list_runbook.md) | Its own folder, named at go-live | Every day at 06:55, **built, not switched on yet** | `auto_sync_list.json` | Which items are linked to SiteGiant but not on auto-sync, so the web shops show them as sold out (only stock at the places the shops sell from counts, supplier goods there included: `consigned` says how many of the pieces); which items are switched off on their item card (`switched_off`, not on auto-sync either); which SiteGiant products have no AutoCount item, or a code that starts with a space; which items SiteGiant does not have at a place where they stand (`missing_place`, these are on auto-sync); and which shop options SiteGiant links to another item than the shop's SKU says (`wrong_link`, complete only when `orders.complete` is `true`). It is complete up to `source.written_at` at most. When `complete` is `false`, any item that is not in it may still need auto-sync: say so |
| [AC1 sales history](#5-ac1-sales-history-one-off-292) (#292) | same, top level | One-off; republished by hand | `ac1_sales_monthly.json.gz` | Units sold per item per month before AC2 go-live |
| [AC1 money history](#ac1-money-history) (Performance Hub) | `AC2 Sales Margin - finance (cost)`, top level | One-off; copied in by hand with the owner's OK (first on 15 Dec 2026) | `ac1_sales_monthly_money.json.gz` | Sales and units per item per month, Feb 2023 to Jul 2026 |
| [AR/AP aging](#6-arap-aging-321) (#321) | `AC2 ARAP Aging (latest)` | Every hour at :30 | `ar_*_latest.csv`, `ap_*_latest.csv`, `arap_dashboard_feed.json.gz` | Who owes what, how overdue, what is due to suppliers |
| [Sales margin, finance](#7-sales-and-margin) | `AC2 Sales Margin - finance (cost)` | Nightly at 02:40 | `sales_margin_feed.json`, `<YYYY-MM>/Mkp Margin ...xlsx`, `<YYYY-MM>/Mkp Expenses ...xlsx` | Marketplace margin before and after fees by month, platform, item and brand; sales with cost |
| [Sales, stores and channels](#7-sales-and-margin) | `AC2 Sales - stores and channels (no cost)` | Nightly at 02:40 | `sales_lines_<YYYY-MM>.csv`, `marketplace_deductions_<YYYY-MM>.csv`, `store_sales_week_ending_<YYYY-MM-DD>.xlsx` | Sales value by month, channel, store, item and brand after discounts; marketplace vouchers and fees; last week per store |

**Money is in three places only.** The stock and buying files hold quantities only: no cost, price, sales value, margin or customer data. Money appears in the AR/AP files and the two sales folders; cost and margin only in the finance sales folder (which also holds the AC1 money history). Once the purchase documents file is switched on, the AR/AP folder holds purchase prices too.

Full technical detail lives in the runbooks; this guide summarises them:

- [Hourly stock balance runbook](stock_balance_hourly_runbook.md) (stock, daily close, feed, item index, buying analysis, purchasing);
- [AC1 sales history runbook](ac1_sales_history_runbook.md);
- [AR/AP aging runbook](arap_aging_runbook.md);
- [Sales extract runbook](sales_extract_runbook.md) (the nightly read and delivery) and [sales margin builder runbook](sales_margin_runbook.md) (sharing, Final or Provisional months, the feed and file layouts);
- [Auto-sync list runbook](auto_sync_list_runbook.md) (items the web shops show as sold out by mistake; the keys of its file).

## How an agent should read the files

### Getting at the files

- **Google Drive connector** (for example Claude's Google Drive connector): search for the folder by its name (`AC2 Stock Balance (daily)`, `AC2 ARAP Aging (latest)`, `AC2 Sales Margin - finance (cost)` or `AC2 Sales - stores and channels (no cost)`), then for the file by its exact name inside it. Find files by name on every read and never reuse a file ID from an earlier chat: the jobs replace the files every hour. If more than one copy turns up, take the newest by modified time and say so. Files named like `latest_manifest (187).json` or `stock_balance_latest (93).csv` loose in the owner's My Drive root are leftovers of an old write method (Dec 2026), not data: ignore them. Claude's connector returns a downloaded file's content as base64: decode it first (then gunzip a `.json.gz`).
- **Google Drive for desktop** on your own PC: the same folders appear as local files. The local path depends on how you got access (under `Shared drives`, a shortcut in your My Drive, or "Shared with me"); find it by folder name. An old copy in the owner's My Drive is no longer updated: check the as-of time.
- **`.json.gz` files are gzip-compressed JSON.** Download them and decompress (for example Python `gzip.open(path, "rt", encoding="utf-8")` then `json.load`). If your tool can only read text and cannot decompress gzip, use the CSV files instead, or the local Drive for desktop copy.
- **CSV files** are UTF-8 with a header row. The stock CSVs have no byte-order mark; the AR/AP CSVs have one (read them as `utf-8-sig`, or strip the mark from the first header name). Text cells that started with `=`, `+`, `-` or `@` were made safe with a leading quote (`'`). That includes codes: an item code or location that starts with one of those characters appears with a leading `'`, so allow for it in exact-match lookups. Numbers are plain numbers (negative quantities stay negative). The JSON files are not escaped.

### Rules for reading

1. **Freshness first: judge it from the published data, not from the status file.**
   - The data's own as-of time is in the folder's `latest_manifest.json`: `as_of_local` in the stock folder (also the first column of `stock_balance_latest.csv`), `as_at_local` in the AR/AP folder (also in the feed and in every AR/AP CSV). Note the different spelling.
   - The data is **stale** when that time is more than 70 minutes before now. This is the same rule the jobs' own `--check-latest` check uses, and the feeds carry it as `stale_after_minutes`. Say the data is stale, and give its as-of time.
   - The jobs rewrite each file in place, and the manifest last. For a moment a file can be caught half-written: if a file does not match the `sha256` that `latest_manifest.json` lists for it, read both again a minute later instead of answering from it.
   - The feed, the item index and the analysis files are built in separate steps and can lag the latest CSV if one of them fails. When you answer from one of them, quote that file's own `as_of_local` (analysis files: `built_from_close_day`).
   - Then read `last_run_status.json` to explain why. It describes the latest **attempt**: `status` (`success` or `failed`), `failure_class`, `delivery_status`, `finished_at` and `next_run_local`. Its own `as_of_local` / `as_at_local` is the time that attempt read AutoCount (blank if it failed before reading). The time is set before the later checks run, so a failed attempt can show the current hour over old data. **Never quote it as the data's as-of time.** Neither status file has `stale_after_minutes`.
   - Drive may still hold an **older set** when `status` is `failed`, or when `delivery_status` is anything other than `handed_to_drive_sync_folder` (`copy_failed` or `verify_failed`; a failed run shows `skipped_failed_run`). Two real cases:
     - **AR/AP paused.** After the first supplier payment is knocked off against an invoice, every hourly AR/AP run fails with `failure_class: unknown_knockoff_target`. The status file then shows a recent time every hour, while the data stays at its last good hour.
     - **Stock copy failed.** A stock run can be `status: success` with `delivery_status: copy_failed`. The server built a new set, but Drive still holds the previous one.
   - A failed stock or AR/AP run also emails the operations inbox (subject `[XB alert] Stock export ...` or `[XB alert] AR/AP export ...`; before the table-first email update, `[XB alert] AC2-STOCK` or `AC2-ARAP`), and the daily health check reports a job that stopped running. You do not need to report a stale file you notice; say it is stale in your answer.
   - **The sales files are nightly, not hourly,** and have their own staleness rule ([section 7](#7-sales-and-margin)). A failed sales night emails the operations inbox (subject `[XB alert] Sales extract ...`, system `AC2-SALES`, since 16 Dec 2026), and the daily health check reports sales data older than 27 hours. You do not need to report a stale sales file you notice; say it is stale in your answer.
2. **Quote the data's as-of time** (rule 1) with every answer, and say which folder it came from.
3. **Read fields by name, never by position.** The item index, the analysis files and the purchasing file are compact: rows are arrays, and each file carries its own field list (`fields`, `item_fields`, `stock_fields`, `po_fields` and so on). Look the position up from that list every time; new fields are appended in later versions. The other JSON is ordinary named keys: the manifests and status files are plain objects, and the rows of the stock feed (`negatives`, `low_stock`, `movers`) and of the AR/AP feed (`parties`, `docs`) are named-key objects.
4. **Decode indexes.** Many values are indexes into a dictionary in the same file (`items`, `locations`, `groups`, `channels`, `vendors`, `brands`). Days are often offsets from `day0` or `history_from`.
5. **Prefer the files over the dashboards.** The XB Performance Hub and the AR/AP tracker are private pages built on these same files. Answer from the CSVs and JSON files, not from a screenshot or a page.
6. **Prefer the CSV or JSON that answers the question directly** (the [example questions](#example-questions) say which). Recompute only when you must, and say how you computed it.
7. **Never invent.** If a field is not in the file, or the data does not cover the period asked, say so. Do not fill gaps with zero (a missing AC1 month is a gap, not zero sales).
8. **Never write.** Do not edit, rename, move or delete anything in these folders; the jobs and the dashboards depend on exact names and hashes. Work on a copy.
9. **Keep it private.** Do not paste rows into public places. Summarise; show only what the person asking needs.

## 1. Hourly stock balance (#245)

**Answers:** how many units of an item are at each outlet or store right now; where an item can be found; which items are negative or low.

**Where:** `Reports/AC2 Stock Balance (daily)` in the company shared drive, top level.

**Updates:** every hour at :00, 24 hours a day. Each run reads AutoCount's own stored stock balance and proves it against the stock ledger before publishing. If they disagree, nothing new is published that hour.

**Freshness:** the data time is `as_of_local` in `latest_manifest.json` (and the CSV's first column); the data is stale when it is more than 70 minutes old. `last_run_status.json` only explains a failed or undelivered run: its own `as_of_local` is the latest attempt's read time, not the data's. See [Rules for reading](#rules-for-reading).

| File | What it is |
| --- | --- |
| `stock_balance_latest.csv` | One row per item, location and unit. Default columns: `as_of_local, ItemCode, ItemDescription, ItemType, Location, LocationLabel, UOM, BalQty, IsActive, StockControl, RowSource`. `BalQty` = units on hand. `RowSource` is `balance` for a real balance row, or `no_balance_row` for an active stock item that has never had stock anywhere (Location blank, label `(no balance row)`, BalQty 0). Zero rows of active items are kept. |
| `latest_manifest.json` | Facts about that snapshot: `as_of_local`, `run_id`, `row_count`, per-location totals (`per_location`: rows, non_zero, negative, sum_qty), `large_balances`, `pos_sync` (last POS sync time per location), `warnings`. No item rows except the large-balance list. |
| `stock_item_index.json.gz` | The best file for item questions. `items` (by `item_fields`: `code, description, barcode, group, brand, uom, active, reorder_level, min_qty`, plus, when buying analysis is on, `category, size, size_raw, size_order, size_class, length, gender, colour, style_code, style_name, excluded`); `stock` (by `stock_fields`: `item, location, qty, last_movement`); `history` (close changes over the last 90 days); `locations` (codes only). |
| `stock_dashboard_feed.json.gz` | A small summary: `locations` (code and **label**), `latest` per location (units, SKUs in stock, zero, negative, low stock), `history` per location per day, `movers` (biggest risers and fallers over 1, 7 and 30 days), `negatives` (with `negative_since`), `low_stock`, `anomalies` (counts only). |
| `last_run_status.json` | The latest **attempt**, not the published data; see [Rules for reading](#rules-for-reading). `status`, `failure_class`, `delivery_status`, `finished_at`, `next_run_local`, and also `large_balance_count`, `feed_status`, `item_index_status`, `daily_close_status`, `analysis_status`. |

**Traps:**

- **Location labels.** The item index lists location **codes** only; take the human label from the feed's `locations` (or `LocationLabel` in the CSV). An unmapped code shows as `code - description`.
- **Large-balance flag.** A row with `|BalQty|` above 100,000 is listed in `latest_manifest.json` under `large_balances` and counted in `large_balance_count`. It is usually a keying error in AutoCount (for example an item code typed into a quantity field), exported as AutoCount holds it. Do not add such rows into totals without saying so.
- **Negative stock is real data.** AutoCount allows it (sold before received, or a transfer keyed late). The feed's `negative_since` says how long.
- **Non-stock items are left out** (`StockControl = F`, for example marketplace fee codes). **Inactive items** with zero stock are dropped; inactive items that still hold stock are kept (`IsActive` = `F`).
- **`Default Item`** (AutoCount's placeholder item) is marked `excluded` in the item index when buying analysis is on. The CSV and feed still include it, so they match AutoCount; leave it out of item-level answers.
- **Low stock** in the feed counts **active** items only, with one global rule: 0 < qty <= `low_stock.threshold` (a server setting, default 2). The item index carries each item's `reorder_level` and `min_qty` (each null when 0 or not set) and the global figure as `low_stock_default_threshold`; the dashboard's rule is "reorder level, else minimum quantity, else the default", applied per outlet.
- **Consignment stock balances are not read.** Online marketplace stock figures may include consignment and so may differ from this export (an open owner question).
- **List caps.** The feed's `negatives` and `low_stock` lists stop at 200 rows (`truncated: true`); their `count` is always complete. Use the item index for complete lists.
- **One unit per item.** The job fails rather than mix units of measure, so `BalQty` is always in the item's base unit.

## 2. Daily close history (#245)

**Answers:** how much stock was at each location at the end of a given day.

**Where:** the same folder, `daily/<YYYY-MM>/stock_close_<YYYY-MM-DD>.csv`, with a `.manifest.json` beside each. Drive keeps every day from **1 Aug 2026** (the first day after the opening stock of 31 Jul 2026).

**Updates:** the first successful run after midnight writes the close of the day before. If the server was off, the next run catches up.

**Columns:** `close_date, ItemCode, ItemDescription, ItemType, Location, LocationLabel, UOM, CloseQty, IsActive, StockControl`. **Non-zero closes only:** an item and location missing from a day's file closed at 0 that day.

**Traps:**

- **Close = end of day** (everything dated before the next midnight), summed from the very first ledger row.
- **Recent days can still change.** A close is provisional for 7 days. If someone back-dates a stock document, the next close run rewrites **every** day from that document's date to yesterday, not only the document's own day (`write_reason: revised`, `revision` + 1 in each day's manifest). From `final_from` on, a day changes only for a document dated back more than 7 days, or when an item's stock control is changed. `write_reason` is `new` for a day's first file and `rebuild` when the whole history was rebuilt (a backfill or lost state).
- **Late changes.** From the next stock export repin, a document dated back more than 7 days rewrites the older days too, and so does a change of an item's stock control (closes leave out items that are not stock-controlled), so a daily file always agrees with the feed and item index. The run that finds one reports it (`late_change_day_count` in its status file and feed). Until that repin the older days stay as first published and can differ by a few units; the first close after it writes those days again.
- Descriptions are the item master's **current** text, not the text on that day.

## 3. Buying analysis files (#292)

**Answers:** units sold by item, outlet, day and sales channel; how long items were out of stock; outlets with zero stock while another location holds it; size mix of sales against stock; items that sold out early; slow sellers.

**Where:** the same folder, top level, beside the stock files.

**Updates:** nightly, built by the first run after midnight, from data **up to yesterday** (never today). If the build fails, the previous set stays and the next hourly run retries. `analysis_manifest.json` says which close day the set was built from (`built_from_close_day`) and is written last; `last_run_status.json` shows `analysis_status` (`published`, `not_due`, `failed`, `skipped_failed_run` when the hourly run itself failed, or `disabled`).

**Check it is switched on.** Analysis is off by default in the code; it is switched on in the live export (22 Nov 2026). Use these files only when `analysis_status` is not `disabled` and `analysis_manifest.json` exists; otherwise say buying analysis is not available.

**Units only.** No price, cost, sales value, customer, or document numbers.

| File | What it is |
| --- | --- |
| `analysis_sales_daily.json.gz` | Column arrays (`columns`) over `fields` = `item, location, day, channel, sold, returned, group`. `item`, `location`, `channel`, `group` are indexes into `items`, `locations`, `channels`, `groups`; `day` is an offset from `day0`. `sold` = units out **net of returns** (can be negative); `returned` = units back. |
| `analysis_stock_state.json.gz` | Per item and stock **pool** (a configured group of locations, for example the retail network): `first_stock_day`, `zero_intervals` (day ranges with zero or negative stock after it first held stock), `qty_now` (yesterday's close), `opening_at_golive`, `received` per month. When the file has `schema_minor` 2 (not switched on yet), three more fields: `zero_intervals_ex_adjust` (the same day ranges with the units that stock takes and corrections took out after go-live put back), `adjust_days` and `adjust_units` (how many days and units were put back for the pool). `below_zero` (appended at the next stock export repin): units below zero per item and location (`rows`), each location by itself, with totals `by_location`. A pool's `qty_now` adds its locations up first, so stock in one hides units below zero in another: use `below_zero` for "how many units are below zero". |
| `analysis_placement.json.gz` | One row per configured pair, zero location and item, last 90 days: days the zero location (an outlet) had none while the pair's holder locations together held at least 2 (`zero_days_30`, `zero_days_90`), whether it is still the case (`open_now`), and units sold at the zero location (`sold_at_zero_loc_90`). A holder can be any location named in the pair, for example a wholesale store. The complete list. |
| `analysis_highlights.json.gz` | Ready-made rule results (`lines`): `sold_out_early`, `open_placement`, `size_drift`, `slow_seller`. Each line has `rule`, `section`, `group`, `brand`, `item` and `inputs` (the figures behind it). See the highlights trap below for scope and caps. `brand` is the Item Brand; a blank one reads "Brand missing in AutoCount" (from the next stock export repin; before that it was the item type). |
| `analysis_manifest.json` | The set's index: `built_from_close_day`, `files` (with sha256 and counts), `windows_hint` (go-live, stock take, sales and placement windows), `sold_units_by_channel`, `size_coverage`, `groups`. Read this first. |

**Sales channels** (`channels`): `outlet`, `marketplace`, `shopify`, `wholesale`, `other`. They are assigned by rules in the server's settings, in this order:

1. a customer-account rule;
2. a location rule;
3. any other customer document whose customer account matched no rule goes to the default channel (`debtor_default_channel`), which is **`wholesale`** unless the setting was changed;
4. `other` is only what is left: rows with no customer account and no location rule (or every unmatched row, if the default channel is switched off). It is never folded into a retail channel.

So an unknown customer's sale counts as `wholesale`, not `other`.

**Item details for analysis** (brand, size, gender, colour, category, style) come from the item index's `items` (section 1). Match by item code.

**Traps:**

- **History starts in July 2026.** AC2 sales rows start on 3 Jul 2026 and are **outlet-only for July** (1-2 Jul missing); opening stock is 31 Jul 2026. For July 2026 and earlier, use the [AC1 sales history](#5-ac1-sales-history-one-off-292); never add AC2 July to it.
- **Net sold can be negative** when returns exceed sales in the window. Do not clip it to zero; say it.
- **Sections and consignment.** `highlights` splits lines into `main` (the main item group, default `XB`) and `other` (each other group on its own, for example a consignment group `CSGN`). A consignment group with no stock take can show negative stock.
- **Excluded items** (`Default Item`) are left out of every analysis file and counted in the manifest.
- **Stock-outs and manual adjustments.** `zero_intervals` includes every stock movement, so a stock take that writes off missing units looks like a sell-out, and a correction out and back looks like a gap. Where the file has `zero_intervals_ex_adjust`, use it for days in stock and how fast an item cleared, and say so. It leaves out the units that stock takes and corrections took **out** after go-live (31 Jul 2026), so it can only remove zero days, never add them; the opening stays, staff purchases stay because the goods really left, and stock a stock take *found* stays (the manifest's `adjustments.remove_direction` is `out_only`). The units it adds back stay in the closes from then on, so after a large write-off it can show stock on days the shelf was really empty: when `adjust_units` is large next to the units sold and received, give both figures and say why. The Performance Hub counts 10% or more of the units sold plus received (for that item and pool) as large: that row uses `zero_intervals` and is flagged "check adjustments". The manifest's `adjustments` block counts rows and units per kind (`stock_take`, `staff_purchase`, `correction`).
- **Size data depends on the item master.** Items with an unrecognised size get class `other` and count as not sized. `analysis_manifest.json` counts them under `attributes`: `unrecognised_size_items`, and `unrecognised_size_values`, which lists each unrecognised size **value** with its item count (not the items). Kids categories are always gender `K`.
- **Pools overlap: never add them all up.** One location can sit in several pools (a shop in its own pool, in the retail network and in the online pool), so adding `qty_now`, `opening_at_golive` or `received` over every pool counts it more than once. The file's `pools` list gives each pool's `locations`: add only pools that together hold each location once, with the fewest pools, because an item has no row in a pool where it never held stock.
- **Pools and placement.** Locations outside every pool (for example transit or defective stock) never count in stock-state. Placement does not use pools: only the locations named in its configured pairs count.
- **Highlights are a short list, not the full picture.** They count only the highlights pool and channels (by default the retail network, and `outlet`, `marketplace` and `shopify`). Each rule keeps the top 20 lines per brand and group section; `counts[<rule>].lines_before_cap` holds the full count. `sold_out_early` fires on a first zero within 28 days of first stock, or on a sell-through of 80% or more. For a complete placement list use `analysis_placement.json.gz`.

## 4. Purchasing file (#292)

**Answers:** open purchase-order units by item and vendor; goods received by month; how long vendors take to deliver; ordered versus received by size.

**Where:** `analysis_purchasing.json.gz` in the same folder, built with the buying files.

**Status: only if switched on.** The code is off by default; it was **switched on in the live export on 22 Nov 2026**, with the same file name and fields as described here (the first nightly confirmation is due on 23 Nov 2026). It can be switched off again, so still **check `analysis_manifest.json`:** if its `files` list has no `analysis_purchasing.json.gz` (or it has no `purchasing` block with `status: published`), purchasing data is not available; do not read a stray old copy.

**If the purchasing build fails:** the buying files are still published, but the status file's `analysis_purchasing_status` is `failed`, and since PR #351 that raises a WARN `analysis_failed` in XB Daily Health, so it shows in the 07:30 morning health email (see [daily_health_check.md](../daily_health_check.md)). The manifest's `purchasing` block then has `status: failed` and its `files` list has no `analysis_purchasing.json.gz`: treat purchasing as unavailable for that night.

**Contents:** `vendors` (names), `items`, `brands` (item brand), `groups`; rows with their own field lists:

- `po_rows` (`item, vendor, po_day, ordered, transferred, open, lines, open_lines, over_lines, age_days, stale, group, arrived_unlinked`): `open` = ordered minus received against the line, never below 0, less `arrived_unlinked`; `arrived_unlinked` (appended at the next stock export repin) = units that arrived on a goods receipt with no order link, taken off the oldest order of the same item and vendor that was open by then, so they never count as stock and as on order too. `open + arrived_unlinked` is AutoCount's own open figure, which `open_lines` and `reconcile_po` keep; `stale` = still open more than 60 days after the PO date;
- `gr_rows` (`item, vendor, month, received, linked, lines, group`);
- `lead_rows` (`group, vendor, brand, lines, positive_lines, le0_lines, p25, median, p75, max, hist`): lead days (goods-received date minus the linked PO date). There is **one row per group, vendor and brand**, so a vendor can have several rows. `hist` is `[[lead_days, lines], ...]` over every lead, including 0 or less;
- `lead_all`: one object over every line (`lines, positive_lines, le0_lines, p25, median, p75, max`; no `hist`);
- `size_rows` (ordered and received by size);
- `vendor_rows` (`vendor, brands, items`): the vendor name, a list of its brands, and a **count** of its items (not a list).

**Traps:**

- **Units and vendor names only.** No PO or GR numbers, prices, amounts or supplier codes, by owner decision.
- **No supplier ETA exists in AutoCount**, and no PO status: "open" is computed from line quantities; `stale` is the warning.
- **Live figures move.** A goods receipt keyed today changes `transferred` and `open` for older PO months in tomorrow's file.
- Lead days count only GR lines copied from a PO (`linked`); lines with 0 or fewer days are counted apart (`le0_lines`) and left out of the spread.
- **A renumbered order's receipt reads as unlinked here.** This nightly file matches receipts to orders by order number, and AutoCount keeps the old number on the receipt. `transferred` and `open` are not affected; `linked` and the lead days are. For one order, use the [hourly file](#open-purchase-orders-hourly), which links by key.

### Open purchase orders (hourly)

**Answers:** what is still to arrive on each open purchase order, by item; what an order has received and when.

**Where:** `purchase_orders_open.json.gz`, with `purchase_orders_manifest.json`. On since 24 Dec 2026, 12:00 (`purchase_orders.enabled`). Use it only if the manifest has `status: published` and lists the file, and quote the file's `as_of_local` (stale after 70 minutes).

**Contents:** each list has its columns in `<list>_fields`.

- `orders` (`key, no, vendor, day, state`): every order in the book. `vendor` is an index into `vendors`. `state` is `open`, `received` (in full, recently), `closed` (in full longer ago, or no lines) or `cancelled`;
- `lines` (`order, item, ordered, received, lines`): `order` is the order's `key`. Only for `open` and `received` orders. Still to arrive = `ordered` minus `received`, never below 0;
- `receipts` (`order, item, kind, day, units`): `GR` is a goods receipt, `PI` a purchase invoice made straight from the order, with the invoice's own date;
- `unlinked` (`item, vendor, day, units`): goods receipts AutoCount did not link to any order;
- `items`: description, brand, size, colour.

**Traps:**

- **Match orders by `key`, never by `no`.** Numbers have no fixed format and can be changed after goods arrived.
- **`received` is AutoCount's count** and leaves out `unlinked` receipts. The [delivery tracker page](../delivery_tracker.md) gives those to the oldest open order of the same item and vendor, so it can show less still to arrive than this file.
- **No expected date is in AutoCount**, and nothing there marks an order as closed short. Expected dates and "not coming" are entered on the delivery tracker page and kept in its own Google Sheet.
- Units, order numbers and vendor names only: no price, amount, supplier code or receipt number.

### Consignment and stock issue months

**Answers:** how many units of a consignment vendor's goods were sold, and how many left on stock issues, in a month; which consignment items have no clear vendor; what was issued from stock in a month, where and why.

**Where:** `consignment_<YYYY-MM>.json.gz` and `stock_issues_<YYYY-MM>.json.gz` (one of each per closed month, from December 2026) and `consignment_mtd.json.gz` (the running month), in the same folder.

**Status: built, not switched on yet.** Check `analysis_manifest.json`: use a file only if its `files` list names it and its `consignment` block says `status: published`. `closed_months` lists the months that are final. If the block says `failed`, the closed months it lists are still good; there is no fresh running month. The XB Performance Hub's Consignment page (published, "Not ready yet" until these files exist) shows these months and makes each vendor's Excel file. The [monthly stock issue email](../stock_issues_monthly.md) (built, not live yet) reads the stock issue file on the 1st.

**Contents:** `vendors` (names), `items` (see `item_fields`), then rows with their own field lists:

- `rows` (`vendor, item, sold, returned, issued, late_sold, late_issued, adjusted_out, qty`): `qty` = `sold + issued + late_sold + late_issued`;
- `to_fix` (the same units, with `reason` and `pc_vendors` in place of the vendor): units with no clear vendor. `reported_vendor` names the vendor the item's units were last reported to, or is empty when none was;
- `late`: which earlier month each late unit is from, with a minus and a plus when a sale moved between two closed months; `vendor_changed`: items that moved to another vendor;
- `own_stock` (`item, vendor, month, sold, issued`): units an item sold as our own stock before it became consignment. They are in no vendor's total and are listed once. `item_status_from` is the first day such changes could be seen;
- stock issue file: `rows` (`item, location, reason, docs, units`) and `reason_docs` (documents per reason).

**Traps:**

- **Sold and issued are two different things.** Always show them apart. A vendor's own report shows one combined quantity and does not mention stock issues.
- **Always say how many units are on the to-fix list.** They are in no vendor's total, so a vendor's figure can be too low until AutoCount is fixed.
- **A closed month never changes.** Documents keyed, changed or removed later are in a later month as late units, however old their own month is. To get one month's full figure, add `sold` and `issued` (never the late columns), in the order below. Between two closes, `consignment_mtd.json.gz` counts as a later file and as the **newest** one in every step (an item taken off by mistake and put back since the last close has its units only there), and the figure can still change until the running month closes:
  - that month's `rows`;
  - the `late` rows for that month in every later file **that name a vendor**;
  - from the **newest** file only, what is still on `to_fix` for that month: its `late` rows with no vendor, or its `to_fix` rows if that month is the newest file. Units on the to-fix list are repeated as `late` rows in every later file, so adding those from each file counts them again each time. Leave out items with the reason `not_consignment` and no `reported_vendor`;
  - for each item none of the three steps above has counted (a row with 0 units has not counted it) **and that is no longer a consignment item in AutoCount**: no vendor was ever told about it, so later files do not repeat it. (An item that still is one has no units left for that month: add nothing.) Take its units for that month from the newest file that lists it on `to_fix` with **another** reason (that month's own file or a later one), if any. Then add its units for that month from every **later** file that lists it as `not_consignment` (from every file, when none lists it with another reason): each lists only units no file had listed before. Units taken off AutoCount after a file listed them are not taken off this figure.
- **`consignment_mtd.json.gz` is not for invoicing.** It stops at `through_day` and changes every night.
- **`returned` is already taken off `sold`**, and `adjusted_out` is not in `qty`: never subtract or add them again.
- An item with sales in a normal item group is not in this file, even when a vendor calls it consignment.
- **The stock issue file has no late issues.** An issue keyed, changed or cancelled after its month closed is not corrected in any stock issue file. Say so when you report a month's stock issues.
- Units and vendor names only: no price, cost, amount, document number or issue text.

## 5. AC1 sales history (one-off, #292)

**Answers:** units sold per item per month **before** AC2 go-live. No page of the Hub reads this file (live since 31 Dec 2026); it is for questions only.

**Where:** `ac1_sales_monthly.json.gz` and `ac1_sales_monthly_manifest.json` at the top level of `AC2 Stock Balance (daily)`.

**Updates:** none on a schedule. It was built from the old AutoCount 1 monthly reports and copied in by hand (first on 9 Nov 2026); each republish needs the owner's OK. The manifest's `data_file.sha256` and `bytes` must match the data file.

**Contents:** `months`, `gaps`, `partial_months`, `items`, `item_mapped` (whether each AC1 code is also an AC2 code), and column arrays over `fields` = `item, month, sold` (item and month are indexes); `month_units` per month.

**Traps:**

- **One name:** "Old AutoCount, all sales in the report", as on the Hub. The file itself still has an older label ("AC1 history (channel mix unconfirmed)"): do not use it.
- **One rule:** the reports do not say which shop or channel a sale is from, and it cannot be confirmed (owner, 30 Dec 2026). Never say which shops or channels it holds, never set it beside a shop or a channel, and never add it to AC2 or compare the two. Show it as its own series. Never start an order from it.
- **One source per month:** AC1 up to and including Jul 2026, AC2 from Aug 2026.
- **Gaps are gaps, not zero.** Read `gaps` (at least one month is missing) and `partial_months` (a short export, flagged).
- `sold` is net of returns; negatives kept.
- **It holds units only.** Stock-based views (stock-outs, sell-through, placement) are AC2-only from 31 Jul 2026.
- Items with `item_mapped: false` are AC1 codes that AC2 does not know; they have no size, brand or category in the item index.

### AC1 money history

**Answers:** sales (Subtotal) and units per item, brand and category per month **before** AC2's sales files start: Feb 2023 to Jul 2026.

**Where:** `ac1_sales_monthly_money.json.gz` and `ac1_sales_monthly_money_manifest.json` at the top level of `AC2 Sales Margin - finance (cost)` (folder F), **never** in the stock folder. First copied in by hand on 15 Dec 2026. If the file is not in folder F, it is not available; do not look for it elsewhere.

**Updates:** none on a schedule; built by hand from the same AC1 reports as the units file, and each recopy needs the owner's OK. The manifest's `data_file.sha256` and `bytes` must match the data file.

**Contents:**

- The same month and item lists as the units file (`months`, `gaps`, `partial_months`, `items`, `item_mapped`), with column arrays over `fields` = `item, month, sold, subtotal, cost`.
- `subtotal` (to the cent) and `cost` (to 4 decimals) are AC1's Subtotal and Total Cost in SGD, as exported. The cost is in the file, but **give no cost, profit or margin of the old AutoCount** (owner, 30 Dec 2026): it is before any platform fee, and which sales are in it cannot be confirmed for every month.
- `month_subtotal`, `month_cost`, `month_units`, `month_items` per month and `year_totals` per year, to the cent; each month equals the AC1 report's own total row (checked at build time).
- Brand and category from AC1 itself: `types` (AC1 Item Type, the brand) and `groups` (AC1 Item Group, the category), with `item_type` and `item_group` indexes per item (the item's latest value; `null` when blank). So items AC2 does not know still have a brand.

**Traps:**

- **On the Hub** it stands in one view of its own, Summary > Before August 2026: sales and units per month and year, and sales per brand. Its cost and margin are on no page, and no other view, chart or file has any of it (live since 31 Dec 2026).
- **The same name and the same rule as the units file:** "Old AutoCount, all sales in the report", its own series, never beside a shop or a channel, never added to AC2 or compared with it. One source per month (AC1 to Jul 2026, AC2 from Aug 2026); gaps are gaps.
- **Without GST.** The export does not say so itself; most lines of one unit come to a round shop price once GST is added (checked Dec 2026).
- **AC1 brand is not AC2's brand rule.** AC1's Item Type can differ from AC2's item brand: say which you used.
- Cost and margin: folder F only. Never copy the file, or figures from it, into the stock folder or anywhere shared more widely.

## 6. AR/AP aging (#321)

**Answers:** how much each customer owes us and how overdue; unapplied customer receipts and credit notes; how much we owe each supplier and when it falls due.

**Where:** `Finance/AC2 ARAP Aging (latest)` in the company shared drive.

**Updates:** every hour at :30. **Latest picture only:** no history, no daily files. "What did this customer owe last month?" cannot be answered from these files. The tracker files (when switched on) compare with one earlier week only: "then" is the snapshot named in `compared_with_as_at` (normally last Monday's first run); blank in the first week.

**Freshness:** the data time is `as_at_local` in `latest_manifest.json` (also in the feed and every CSV); the data is stale when it is more than 70 minutes old. A failed run publishes nothing and leaves the previous set. `last_run_status.json` (`status`, `failure_class`, `delivery_status`, `finished_at`, `next_run_local`) only explains a failed or undelivered run: its own `as_at_local` is the latest attempt's read time, not the data's. See [Rules for reading](#rules-for-reading).

**Proven against AutoCount:** `reconciled_on` in the feed is the date the export last matched AutoCount's own Debtor and Creditor Aging reports to the cent (18 Nov 2026). `null` means not yet proven.

| File | One row per | Key fields |
| --- | --- | --- |
| `ar_open_items_latest.csv`, `ap_open_items_latest.csv` | open document | `party_code, party_name, doc_type, doc_no, doc_date, due_date, terms, currency, currency_rate, original_doc, original_local, knocked_off_doc, knocked_off_local, outstanding_doc, outstanding_local, last_knockoff_date, unapplied, post_dated, cheque_date, days_past_due, days_since_doc, bucket_due, bucket_doc, agent, description, ref` |
| `ar_parties_latest.csv`, `ap_parties_latest.csv` | every customer / supplier (active, inactive, zero balance) | `code, name, type, area, agent, terms, currency, credit_limit, aging_on, active, online_shop, outstanding, overdue, unapplied, due_current ... due_over_120, doc_current ... doc_over_120, docs_open, oldest_open_doc_date, oldest_overdue_days, last_payment_date, last_payment_amount` |
| `arap_dashboard_feed.json.gz` | the run | `as_at_local`, `reconciled_on`, `ap_payments_recorded`, `aging` (`bases`, `boundaries`, `bucket_labels`), `ar` and `ap` each with `totals`, `parties[]`, `docs[]`; `ap.schedule` (`overdue`, `this_week`, `next_week`, `later`, weeks Monday to Sunday); `health` |
| `latest_manifest.json`, `last_run_status.json` | the run | Counts, checks and status only; no names or amounts |
| `ar_tracker_latest.csv`, `ap_tracker_latest.csv` (only when the tracker is switched on) | customer / supplier with anything open now or in the compared week | `party_code, party_name, outstanding, overdue, unapplied, oldest_overdue_days, last_payment_date, last_payment_amount, compared_with_as_at, outstanding_then, overdue_then, outstanding_change, overdue_change`; AP also `due_overdue, due_this_week, due_next_week` |
| `ac2_accounts_latest.csv` (only when the lists are switched on) | ordinary AutoCount account; no customer, supplier or header accounts | `code, name, type, active` (always `true`: AutoCount has no active mark) |
| `ac2_tax_codes_latest.csv` (only when the lists are switched on) | active purchase tax code | `code, rate` (`9` means 9%), `description` |
| `ac2_purchase_documents_latest.json.gz` (**built, off**; only when `purchase_documents` is switched on) | purchase order, goods received note and purchase invoice, each with its lines and purchase prices | `as_at_local`, `from_day`, `orders`, `receipts`, `invoices`. See the trap below and the [runbook](arap_aging_runbook.md#purchase-documents-for-the-bill-check) |

**Document types:** AR `IV` invoice, `CN` credit note, `PM` payment (receipt); AP `PI` supplier invoice, `SC` credit note, `PV` payment. Debit notes and deposits are not exported today (see traps).

**Amounts:** `_local` fields are in SGD; `_doc` fields are in the document's own currency (AP holds foreign currencies as well as SGD). Credits are **negative**.

**Buckets:** 30-day steps on two bases. `bucket_due` / `due_*` = days past the due date; `bucket_doc` / `doc_*` = days since the document date. Labels: `current` (not yet due, or 0 days), `1-30`, `31-60`, `61-90`, `91-120`, `over_120` (CSV columns `due_1_30` and so on). Unapplied credits have bucket `unapplied`. On both bases: sum of buckets + unapplied = outstanding.

**Traps:**

- **AP reads as unpaid.** `ap_payments_recorded: false` means AutoCount holds supplier invoices but no supplier payments yet, so **every AP invoice shows as unpaid**, including invoices already paid by bank. Say this whenever you quote an AP figure. It turns `true` once supplier payments are keyed. If the first supplier payment is knocked off against an invoice, the whole AR/AP export (AR too) pauses and goes stale until a short, owner-approved step on the server maps it. While it is paused, the status file still shows a recent time every hour (`failure_class: unknown_knockoff_target`); only `latest_manifest.json` shows how old the data is (rule 1).
- **Our buckets are not AutoCount's menu buckets.** AutoCount's Debtor and Creditor Aging reports age by **document date in calendar months** (current month, then 1, 2, 3, 4 months, then 5 and over) with credits **netted into** the buckets. These files use 30-day steps with credits kept apart. Totals per party match; bucket columns will not. The files carry only the 30-day columns.
- **AutoCount-style ageing ("By month (as AutoCount)").** When someone asks for ageing as AutoCount shows it, compute it from the per-document rows (the open-items CSV or the feed's `docs[]`), the same way the owner's AR/AP tracker page does:
  - months = (year x 12 + month of `as_at_local`) minus (year x 12 + month of `doc_date`), clamped to 0..5: 0 = current (the as-at month), then 1, 2, 3, 4 months, 5 = 5 months and over. A missing or future `doc_date` counts as 0.
  - Add **every** open row, credits included (they net into the month they are dated): `outstanding_local` (feed: `outstanding`) for an SGD view, `outstanding_doc` grouped by `currency` for the per-currency view AutoCount prints.
  - Check: the month buckets add up to the side's total outstanding in SGD, and each currency's buckets to that currency's sum of `outstanding_doc`.
  - AutoCount's "Total Over Due" = invoices whose due date is before the as-at date (the same as `overdue`).
  - This is the rule the 18 Nov 2026 reconciliation proved to the cent. Whether the export itself should carry month buckets is an open owner decision.
- **"Today" is `as_at_local`**, never your own clock, for overdue days, week bands and month buckets.
- **Unapplied credits** (customer receipts and credit notes not yet matched to an invoice) are their own negative rows (`unapplied = true`). They are never netted against an invoice. A customer's `outstanding` already includes them; `overdue` does not.
- **Online-shop customer.** The online-shop debtor account(s) carry `online_shop = true` (feed: `flags.online_shop`). It is a flag, not a filter: totals include it. Say whether you included it.
- **Post-dated.** `post_dated = true` marks a payment dated after the run date. None exist today; it is a flag, not a filter.
- **Foreign currency.** SGD figures for foreign-currency documents use the rate stored on the document (`currency_rate`), not today's rate. For a foreign-currency supplier, quote `outstanding_doc` with its currency. On payment rows `currency_rate` is blank (that rate source is switched off as a guess source); their SGD figure comes from AutoCount's own SGD amount.
- **Debit notes and deposits** are not exported until proven against AutoCount (they are switched off as "guess sources"). If any open ones exist, the manifest counts them under `guess_rows_skipped` and warns. None existed at the 18 Nov 2026 check.
- `days_past_due` counts from the due date, or the document date when there is no due date.
- **Purchase documents: match by receipt and line, never by order number alone.** A bill can cover several receipts and orders, or part of one line: each line's `sources` lists the lines it was made from, by `key`. Compare a supplier's bill with `amount`, not `amount_before_tax`. Units that arrived are `quantity` plus `free_quantity`: AutoCount keeps free units apart, also in `received_free`, `billed_free` and `sources`. Goods sent back to a supplier are not in the file; while there are any, no new file is published. A source of kind `PG` is a purchase consignment, which is not in the file. Its data time is its own `as_at_local`; it is not in `latest_manifest.json`. Amounts are text in the document's own currency, and an empty value is unknown, not 0. Purchase prices are confidential: never copy them anywhere shared more widely.
- **Purchase Invoices with `RefNo2` starting `AUTO-`** are made by the AutoCount AP poster from an approved consignment supplier invoice (installed in dry run; nothing posts until the owner switches it on, and then only invoices dated from 1 Jan 2027). They are ordinary AP invoices for ageing. One that was undone is cancelled in AutoCount, not deleted, and is not in these files. See the [AP poster runbook](../../autocount-ap-poster/README.md).

## 7. Sales and margin

**Answers:** sales value by month, channel, store, platform, item and brand, after discounts; marketplace vouchers and fees per order; marketplace margin before and after platform fees (finance folder only); last week's sales per store against the week before and the same week last year.

**Where:** two folders in the company shared drive, written by the same nightly run:

- `Finance/AC2 Sales Margin - finance (cost)` (folder **F**): cost and margin. Confidential: who can open it is the owner's decision.
- `Reports/AC2 Sales - stores and channels (no cost)` (folder **C**): the same sales without cost or margin.

**Updates:** nightly at 02:40 SGT. Each night re-reads the current month, the previous month and every month that is not yet Final for a marketplace platform, and rebuilds those months' files; Final months are kept as they are. Data starts in **Aug 2026**. A night publishes only when every step passed, so a failed night leaves the previous files. A file whose content did not change is not rewritten, so a file's Drive modified time is **not** its data time.

**Freshness:**

- The data time is `as_of_local` in folder F's `latest_manifest.json` (the AutoCount clock when the night's read started, about 02:40; the feed carries the same `as_of_local`).
- It is normally from last night. When it is **more than 27 hours old**, the last night did not publish: say the data is stale and give its time. Then read `last_run_status.json` in folder F to explain why (`status`, `failure_class`, `build_failure_class`, `delivery`); its own `as_of_local` is that attempt's read time, not the data's.
- Folder C has no manifest or status file. If you can read only folder C, the newest `doc_date` in the current month's `sales_lines_<YYYY-MM>.csv` is the last sales day included (normally yesterday), but folder C cannot tell you whether a later night failed: say so.
- The current month is **month to date**.

**Folder F (cost and margin):**

| File | What it is |
| --- | --- |
| `sales_margin_feed.json` | The margin dashboard's feed (plain JSON, not gzipped; the `.gz` below holds the same bytes, so read that first). `months[]`, one per month (`month` = `YYYY-MM`): `status.<platform>` (`state` `final` or `provisional`, `reason`); `platforms.<platform>` and `whole` (orders, documents, sales, discounts, cost, profit and margin before fees, fees, profit and margin after fees); `fee_items`, `discount_items`; `items[]`, `brands[]` and `orders[]` after sharing, each with `channel` (an order's `mp_order_id` is the first one that any of its documents of the month has); `unallocated`; `issues`. Also `stores` (per store view: up to 8 complete weeks and each month) and `location_views` (sales by channel for one stock location; since the run of 24 Dec 2026 `fees` there are marketplace fees only, and a fee-coded line on another channel, today Shopify shipping, is that channel's `other_charges`). Field list: [builder runbook, feed schema](sales_margin_runbook.md#feed-schema-xbac2sales_margin_feed-v1) |
| `sales_margin_feed.json.gz` | Delivered nightly since 14 Dec 2026 (the Hub data build). The same feed gzipped (about 0.6 MB against 6 MB); when `latest_manifest.json` lists it under `outputs.finance` (with its sha256), read it first and use the `.json` only as the fallback. That build adds to the feed: `customer_groups` (the `other` channel split into the customer groups set in the private settings, per month, with an `unmatched` count of customers not in the private list), `placeholder_items` (lines on the order sync's "default item"), `months[].changed_since_final` (documents changed in AutoCount after a Final month was read: the figures do **not** include them), `brand_source` on `items[]` and `brands[]`, and `credit_note` on no-fee orders. In `sales_item_days.json.gz` it adds `customer_group` to rows |
| `<YYYY-MM>/Mkp Margin <Mon YY> - with totals.xlsx` | The finance team's margin workbook for the month: summary tab and the margin view (fee lines left out), in their own layout |
| `<YYYY-MM>/Mkp Expenses <Mon YY> - with platform.xlsx` | The finance team's expense workbook: expense summary and every marketplace line with its platform and expense type |
| `latest_manifest.json` | Per month: rows, documents, SubTotal and cost per document type, `no_item_code_rows`; `month_status` (each month's Final or Provisional reason per platform); file hashes; `warnings`. With the Hub data build also `changed_since_final` and `data_checks` (delivery-order units not yet invoiced per month and location, unmatched customers, placeholder lines; since 24 Dec 2026 also `channel_last_invoice`: when the newest Shopee, Lazada and Shopify invoice was created in AutoCount). Counts, sums and times only: no customer or document numbers |
| `last_run_status.json` | The latest **attempt**, not the published data (see Freshness) |
| `sales_item_days.json.gz` | Units, sales, cost and fees per day, channel and item, for the XB Performance Hub (Home, Top sellers and the buying questions) and the brand table of the monthly sales email (sales only); holds cost. Rebuilt each night with the other folder F files. `fees` are marketplace fees only: they sit on marketplace rows, never on another channel's items. Its `unallocated[]` rows carry `other_charges` (from the margin-by-channel build of 18 Dec 2026; read it by name, 0 when absent): fee-coded lines on other channels, today Shopify shipping, which are neither sales nor fees. Layout: [builder runbook](sales_margin_runbook.md#per-item-per-day-file-xbac2sales_item_days-v1) |
| `sales_order_lines.json.gz` | The documents behind `sales_item_days.json.gz` for every channel but the marketplace: each Shopify, till and wholesale document with its items, sales and cost (live since the run of 27 Dec 2026). Holds cost. Layout and rules: [the orders behind an item](#the-orders-behind-an-item) |
| `shopify_differences.json` | The Shopify orders whose sale in AutoCount is not Shopify's own, with what to add per order, item and day (**built, not live**). Made every night at about 05:45 by a job on the server PC, not by the nightly run, so it is not in `latest_manifest.json`. Holds sales and cost. Layout, reasons and rules for a reader: [sales checks](../sales_checks.md#the-list) |
| `ac1_sales_monthly_money.json.gz` (+ manifest) | One-off AC1 money history, Feb 2023 to Jul 2026: see [AC1 money history](#ac1-money-history) |

**Folder C (no cost):**

| File | What it is |
| --- | --- |
| `sales_lines_<YYYY-MM>.csv` | Every sales line of the month (no file for a month without a sale yet), every channel, one row per document, item code and location: `doc_date, doc_type, doc_no, order_id, mp_order_id, channel, platform, location, outlet, item_code, item_description, kind, qty, subtotal, allocated_discount, net_subtotal` |
| `marketplace_deductions_<YYYY-MM>.csv` | Marketplace vouchers and fees per document and item: `doc_date, doc_type, doc_no, order_id, mp_order_id, channel, platform, location, kind, item_code, name, amount`; `kind` is `discount` (a voucher or discount) or `fee` |
| `store_sales_week_ending_<YYYY-MM-DD>.xlsx` | The last complete Monday-Sunday week per store and channel (the marketplace row counts fees as deductions, not sales, so it matches the finance workbooks): sales ex-GST, documents, returns, units and average basket, against the week before and the same week last year (`n/a` without data), with top items and brands. A new file each week; earlier weeks stay. Take the newest date |

The CSVs are UTF-8 with a header row and no byte-order mark; text cells are made safe the same way as the stock CSVs (a leading `'` before `=`, `+`, `-` or `@`), numbers are plain numbers.

**Fields in the sales lines:**

- `doc_type`: `IV` invoice, `CN` credit note, `POS` till receipt. The month comes from `doc_date`. For a till receipt `doc_date` is the day it was rung (since the run of 27 Dec 2026; see the traps).
- `channel`: `marketplace` (Shopee and Lazada invoices and credit notes; `platform` says which), `shopify` (online-shop invoices), `mg_pos` and `jbm_pos` (the receipts of those two tills), `other` (everything else, for example wholesale invoices). Every line has exactly one channel.
- `kind`: `product`, `discount` (a voucher, a discount or adjustment code, or a line with no item code) or `fee` (a marketplace fee).
- `subtotal`: the line's SubTotal **ex-GST**, in SGD, signed (credit notes and returns are negative). `allocated_discount`: a product's share of its own document's discounts, pro rata to SubTotal; a discount line shows its own amount given away. `net_subtotal` = `subtotal` + `allocated_discount`. Both are blank on fee lines.

**Traps:**

- **Fee lines are not sales.** Leave `kind` = `fee` out of every sales total. On Shopify invoices the fee lines are the shipping customers pay, so Shopify sales leave out shipping (as the weekly sales report's Net sales and the XB Performance Hub do). Shipping is not a marketplace fee either: the per-item file shows it as Shopify `other_charges`, and margin after fees is margin after marketplace fees for any mix of channels. Channel sales = the sum of `subtotal` over the rows that are not fees (the sum of `net_subtotal` over the same rows gives the same total). Item, brand and top-seller figures = `net_subtotal` of `product` rows (after the document's discounts); `subtotal` is the price before them.
- **Provisional months still change.** Each marketplace platform's month is `provisional` until its rule passes: Shopee from the 10th of the next month, once nothing changed for 3 days; Lazada about the 5th of the month after next, once no invoice is younger than 35 days, none waits for fees and nothing changed for 3 days. Lazada re-saves invoices about 30 days after their date, adding late fees and changing cost, so a provisional Lazada month's fees and margin move. Quote a provisional month as provisional, with its `reason` (feed `months[].status.<platform>`, or `month_status` in the manifest).
- **Final months are not read again.** Once a month is Final, a later change to it in AutoCount does not reach these files. With the Hub data build, `months[].changed_since_final.documents` in the feed counts those changes (invoices and credit notes only): when it is above 0, say the month's figures predate that many changes.
- **Delivery orders are not sales until invoiced.** A customer that trades on delivery orders only shows 0 in these files until the delivery orders are invoiced; the manifest's `data_checks.delivered_not_invoiced` (Hub data build) shows the units waiting per stock location. Since the run of 27 Dec 2026 the feed's `delivered_not_invoiced` gives them per delivery month, channel and customer group (`units` in all, `months[]`), never a customer.
- **Till receipts: the day they were rung** (since the run of 27 Dec 2026). AutoCount dates a receipt by the day the counter was opened, so a trading day could read empty and the day before too full. Every day and week figure (`sales_item_days`, `sales_order_lines`, the feed's `stores.weeks`, the weekly workbook) and `doc_date` in `sales_lines_<YYYY-MM>.csv` now use the day a till receipt was rung. **Months stay on AutoCount's date**, so they tie to the books: a receipt rung in another month than AutoCount's stays on AutoCount's day. To find a receipt in AutoCount, search its number, not its day. The feed's `till_days` lists the days without a receipt per till (a day the shop was shut is one too) and the receipts rung in another month.
- **Lazada orders not yet in AutoCount are missing.** They reach AutoCount only after Lazada's payment reconciliation, so a recent Lazada month is understated until they arrive. There is no file of these held orders today.
- **Margins: use the feed, do not recompute.** Margin before fees = (net sale - cost) / net sale; margin after fees = profit after fees / net sale, with vouchers and fees shared over each order's products. Cost never moves in the sharing. It is AutoCount's stock cost for the line, plus, for goods from overseas suppliers, the part of the supplier's price that AutoCount leaves out (since the run of 26 Dec 2026: the feed has `cost_added[]` with the amounts per month, and `cost_note` says them in words; without `cost_added` the cost is AutoCount's own). So cost here is higher than in AutoCount's own reports by that amount.
- **Item rows do not add up to platform totals exactly.** A voucher or fee on a document with no product, and no earlier invoice of the same order, counts in the platform totals but in no item (feed `unallocated`). Free gifts (zero SubTotal) keep their cost and are flagged.
- **`NO-ITEM-CODE`** is an invoice line with no item (for example a trade discount): `kind` `discount`, shared over its document's products, never an item sale. The manifest counts these per month.
- **AutoCount's Shopify sales are not Shopify's.** They are too low by refunds taken off twice and by exchanged items that were never invoiced. Say "as in AutoCount" beside a Shopify figure from these files. The XB Performance Hub adds the list by itself once its new page is published, so its Shopify figure is then higher or lower than these files. Once `shopify_differences.json` is there, AutoCount's figure plus that list is Shopify's own net sale ([how](../sales_checks.md#the-list)).
- **Not the buying analysis.** These figures come from the sales documents; the buying analysis (section 3) counts units from the stock ledger with its own channel rules. Do not mix the two in one total.
- **No cost in folder C, and never move cost there.** Do not copy folder F files, or figures from them, into folder C or anywhere shared more widely.
- **History:** from Aug 2026 only. For earlier months use the [AC1 money history](#ac1-money-history) (Feb 2023 to Jul 2026, its own series) or the AC1 units file and the buying analysis.

### The orders behind an item

`sales_order_lines.json.gz` (folder F) answers "which orders make up this item's sales?" for Shopify, the stores and wholesale. It is built with `sales_item_days.json.gz` in the same run and adds up to it. Shopee and Lazada are **not** in it: their orders are in the feed (`months[].orders[]`) and in the marketplace files. Live since the run of 27 Dec 2026.

Gzip JSON, one object. Made-up example, with three channels only (`#<number>` stands for an order number, `#` and digits):

```json
{"schema": "xb.ac2.sales_order_lines", "version": 1,
 "built_at": "2026-12-01T02:40:00", "as_of_local": "2026-12-01T02:40:00", "data_from": "2026-10-01", "data_to": "2026-12-01", "basis": "...",
 "channels": [{"name": "marketplace", "label": "Marketplace"}, {"name": "shopify", "label": "Shopify"}, {"name": "other", "label": "Other"}],
 "items": ["ZP001", "ZP002"],
 "document_fields": ["day", "channel", "doc_type", "doc_no", "shopify_order", "customer_group", "lines"],
 "line_fields": ["item", "units", "gross", "discount", "net_sale", "cost"],
 "documents": [
  [40, 2, "IV", "IV-2611-0401", "", 0, [[0, 1, 6000, -2400, 3600, 4000]]],
  [56, 1, "IV", "IV-2611-0301", "#<number>", null, [[0, 1, 9500, -950, 8550, 4000], [1, 2, 2500, -250, 2250, 500]]],
  [58, 1, "CN", "CN-2611-0301", "#<number>", null, [[1, -1, -1120, 0, -1120, -250]]]]}
```

**Read it only when all of this holds**, else say that the orders are not available and show the rest as usual:

1. `latest_manifest.json` lists it under `outputs.finance`, and the file has that sha256. A server set back to an older version leaves the last file in the folder, but its manifest no longer lists it.
2. `schema` is `xb.ac2.sales_order_lines` and `version` is 1.
3. `as_of_local` and `data_from` are the same as in `sales_item_days.json.gz`.

**Document fields** (find each one by its name in `document_fields`, never by its place):

| Field | What it is |
| --- | --- |
| `day` | The document's own date, as days after `data_from` (0 = `data_from`). A credit note has its own day, not the day of its order |
| `channel` | Number of the channel in `channels`, counted from 0. The list and its order are the same as in `sales_item_days.json.gz`, so the marketplace is in the list and has no document |
| `doc_type` | `IV` invoice, `CN` credit note, `POS` till receipt or till return. `CS` (cash sale) and `DN` (debit note) can come too |
| `doc_no` | AutoCount's document number. A document is `doc_type` and `doc_no` together |
| `shopify_order` | The Shopify order number with its `#`, on Shopify invoices and credit notes. An invoice and its credit notes have the same number. Empty on every other channel, and when AutoCount has no proper number there; the run counts those in its warnings and never repeats what was typed |
| `customer_group` | Number of the group in `customer_groups` of `sales_item_days.json.gz`, counted from 0 (wholesale, a key account, other customers). `null` on channels without groups. The names stay out of this file, because a group can be one customer |
| `lines` | One entry per item code, sorted by code. Empty when the document has no item, for example a credit of a discount only |

**Line fields** (by name, from `line_fields`), with the same meaning as in `sales_item_days.json.gz`:

| Field | What it is |
| --- | --- |
| `item` | Number of the item code in this file's own `items`, counted from 0. Description, brand and category: look the code up in the item file |
| `units` | Units sold; negative when they came back |
| `gross` | The amount before discounts, for all the units together. Price per piece = `gross` / `units`, none when `units` is 0 |
| `discount` | The item's share of the document's discounts, 0 or negative on a sale |
| `net_sale` | `gross` + `discount` |
| `cost` | AutoCount's stock cost, with goods from overseas suppliers at the supplier's full price. It can be one cent off the line's own cost, so that the days and months still add up |

Money is in whole cents, ex-GST, S$, signed as in AutoCount: a credit note or a till return is negative. Profit = `net_sale` - `cost`; margin = profit / `net_sale`, and no margin when `net_sale` is 0. There are no platform fees on these channels.

**It adds up:** the sum of the lines per `day`, `channel`, item code and `customer_group` is that row of `sales_item_days.json.gz`, exactly, in units, `gross`, `discount`, `net_sale` and `cost`. The nightly run checks this and publishes nothing when it is a cent off.

**To show the orders behind an item:** take the documents of the chosen days, channels and groups that have a line with that item code, newest first. Leave out unfinished days as for every other figure (documents after the day before `as_of_local`). To find one order, look for `doc_no` or `shopify_order`. The Performance Hub reads the file this way (`read()` in `dashboards/hub/hub_orders.js`; live since 26 Dec 2026).

**Not in it:** marketplace orders; the shipping a Shopify customer paid and discounts on a document without an item (both are in `unallocated` of the item file); customers, descriptions, stock places and outlets.

**Where the cost comes from in AutoCount** (for whoever changes the extract; read-only checks of 24 Dec 2026):

- **Stock ledger** `StockDTL`: one row per movement; stock out is negative, and `Cost` is per stock unit. `DocType`: `IV` invoice, `CN` credit note, `OS` till sale or return, `DO` delivery order, `GR` goods received, `PI` supplier invoice that moved stock itself, `SA` adjustment, `SI` issue, `SR` receive, `ST` transfer (one row out, one row in). An adjustment can hold a value and no quantity.
- **Supplier's price:** `GRDTL` and `PIDTL`, `LocalSubTotal` = the line amount as keyed, in S$. The document's `CurrencyCode` says if it is an overseas one.
- **Sale on a delivery order:** the order moves the stock and the invoice does not. `DocTransfer` links them (`ToDocType` `IV`, `FromDocType` `DO`, `ToDocDtlKey`, `FromDocDtlKey`, `Qty`). It keeps its rows after an undo, so count only invoices that are not cancelled. The invoice line's own `FromDocDtlKey` is empty.
- **How they are used:** [sales extract runbook, Goods from overseas suppliers](sales_extract_runbook.md#goods-from-overseas-suppliers).

## Example questions

Always check freshness first ([rule 1](#rules-for-reading)) and quote the data's as-of time. Folder **S** = `AC2 Stock Balance (daily)`; folder **A** = `AC2 ARAP Aging (latest)`; folder **F** = `AC2 Sales Margin - finance (cost)`; folder **C** = `AC2 Sales - stores and channels (no cost)`.

| # | Question | File (folder) | How |
| --- | --- | --- | --- |
| 1 | How many `FAKE-0201` do we have at `LOC-A` right now? | `stock_balance_latest.csv` (S) | `BalQty` where `ItemCode` and `Location` match (a code starting with `-`, `=`, `+` or `@` has a leading `'` in the CSV). |
| 2 | Which outlets have `FAKE-0201` in stock? | `stock_item_index.json.gz` (S) | `stock` rows for the item with `qty` > 0; labels from the feed's `locations`. |
| 3 | What was the stock of `FAKE-0201` at `LOC-B` at the end of 30 Sep 2026? | `daily/2026-09/stock_close_2026-09-30.csv` (S) | `CloseQty`; no row means 0. |
| 4 | Which items are negative, and since when? | `stock_dashboard_feed.json.gz` (S) | `negatives.rows` (`qty`, `negative_since`); if `truncated`, use the item index. |
| 5 | What is low at `LOC-A` by each item's own reorder level? | `stock_item_index.json.gz` (S) | Active items that are not `excluded`, with 0 < `qty` <= `reorder_level`, else `min_qty`, else `low_stock_default_threshold` (`reorder_level` and `min_qty` are null when not set). |
| 6 | How many units of brand `EXAMPLEBRAND` sold in the last 30 days, by channel? | `analysis_sales_daily.json.gz` + item index (S) | Sum `sold` by `channel` for items whose `brand` matches, over the 30 days ending on `built_from_close_day`: rows whose date (`day0` + `day`) is from `built_from_close_day` minus 29 days to `built_from_close_day`, both included. |
| 7 | Which items sold out soon after arriving? | `analysis_highlights.json.gz` (S) | `lines` with `rule` = `sold_out_early`; `inputs` hold the figures behind each line. |
| 8 | How many days was `FAKE-0201` out of stock in the retail network this month? | `analysis_stock_state.json.gz` (S) | Count the days of `zero_intervals` for that item and pool that fall in the month. |
| 9 | Which outlets are out of an item that another location holds? | `analysis_placement.json.gz` or highlights `open_placement` (S) | Rows with `open_now` true; `sold_at_zero_loc_90` shows demand. |
| 10 | Is our size mix of men's pants in line with what sells? | `analysis_highlights.json.gz` (S) | `size_drift` lines with that `group` and `brand`; `category`, `gender`, `size` and `flags` sit inside each line's `inputs` (check `inputs.flags` for net returns). |
| 11 | How many units are still open on POs to `Example Vendor`, and which are stale? | `analysis_purchasing.json.gz` (S), if published | `po_rows` for that vendor: sum `open`; `stale` true = open over 60 days. |
| 11a | What is still to arrive on order `PO-FAKE-01`? | `purchase_orders_open.json.gz` (S), if published | Find the order's `key` by its `no` in `orders`; its `lines`: `ordered` minus `received`, never below 0. |
| 12 | How long does `Example Vendor` usually take to deliver? | `analysis_purchasing.json.gz` (S), if published | `lead_rows` for that vendor: one row per group and brand. Per brand, quote that row's `median` (and `p25` / `p75`). For the vendor overall, add up the rows' `hist` counts, keep lead days above 0, and take the median of the combined lines; never average the rows' medians. |
| 13 | What did `FAKE-0201` sell per month in 2025? | `ac1_sales_monthly.json.gz` (S) | `sold` per `month`; report `gaps` and `partial_months`; call it "Old AutoCount, all sales in the report". |
| 14 | How much does customer `C-001` owe, and how much is overdue? | `ar_parties_latest.csv` (A) | `outstanding`, `overdue`, `unapplied`, `oldest_overdue_days`. |
| 15 | Which customer invoices are more than 60 days past due? | `ar_open_items_latest.csv` (A) | `days_past_due` > 60 and `unapplied` false; list `party_name`, `doc_no`, `outstanding_local`. |
| 16 | What supplier invoices fall due this week? | `arap_dashboard_feed.json.gz` (A) | `ap.schedule.this_week` (`total`, `parties`). State the `ap_payments_recorded` caveat. |
| 17 | Why does our 31-60 bucket not match AutoCount's Debtor Aging report? | `ar_open_items_latest.csv` (A) | Different bucket rules: recompute by calendar month of `doc_date` with credits netted (see AR/AP traps). |
| 18 | What were total sales by channel in Nov 2026? | `sales_lines_2026-11.csv` (C) | Sum `subtotal` by `channel` over rows whose `kind` is not `fee`. Ex-GST. Say whether the marketplace month is still provisional (folder F, or say you could not check). |
| 19 | What did `FAKE-0201` sell in Nov 2026, after discounts? | `sales_lines_2026-11.csv` (C) | Rows with that `item_code` and `kind` = `product`: sum `qty` and `net_subtotal`, by `channel` if asked. |
| 20 | How much did marketplace fees take from order `MP-0001`? | `marketplace_deductions_<YYYY-MM>.csv` (C) | Rows with that `mp_order_id` and `kind` = `fee`: sum `amount`. Look in the next month's file too (late fees on a later document). |
| 21 | How did each store do last week? | newest `store_sales_week_ending_<YYYY-MM-DD>.xlsx` (C) | Read each store's row: sales, documents, average basket, against last week and last year. |
| 22 | What was the Shopee margin after fees in Oct 2026, and is it final? | `sales_margin_feed.json` (F) | `months[]` with `month` = `2026-10`: `platforms.Shopee.margin_after_fees` (and `sales`, `fees`); `status.Shopee.state` and `reason`. |
| 23 | Which brands made the most margin last month? | `sales_margin_feed.json` (F) | That month's `brands[]`: sort by `net_profit` (or `profit_after_fees` for the marketplace); say if the month is provisional. `Product not matched in AutoCount` is AutoCount's Default Item, with no cost, so its margin reads too high; `Brand missing in AutoCount` is every item with no Item Brand filled in. |
| 24 | What were sales for brand `EXAMPLEBRAND` in 2024? | `ac1_sales_monthly_money.json.gz` (F) | Rows whose item's `item_type` is that brand and whose `month` is in 2024: sum `subtotal`. Report `gaps` (Dec 2024 is missing), call it "Old AutoCount, all sales in the report", without GST, and give no margin. |
| 25 | How many units did `Example Vendor` sell on consignment in Dec 2026? | `consignment_2026-12.json.gz` (S), if published | `rows` for that vendor: `sold` and `issued` apart, late units named, then `qty`. Add how many units are on `to_fix`. |
| 26 | What was issued from stock in Dec 2026, and why? | `stock_issues_2026-12.json.gz` (S), if published | `rows` by `reason` and `location`: sum `units`. Documents from `reason_docs`; never add up the rows' `docs`. |

## Traps at a glance

- [ ] Judged freshness from the data's own as-of time in `latest_manifest.json` (stale after 70 minutes), not from the status file; checked `status` / `delivery_status` for a failed or undelivered run; quoted the data's `as_of_local` / `as_at_local`.
- [ ] Read JSON fields by name from the file's own field list; decoded indexes and day offsets.
- [ ] Large-balance rows (`large_balances`) called out, not silently summed.
- [ ] Daily closes within 7 days may still change; older files are not rewritten.
- [ ] Analysis files cover up to **yesterday**; AC2 sales start July 2026 (July outlet-only).
- [ ] Net `sold` can be negative.
- [ ] Days in stock from `zero_intervals_ex_adjust` when present (stock-take write-offs and corrections out left out), with a large `adjust_units` called out.
- [ ] AC1 history (units and money) kept as its own series; gaps are not zero; AC1 money only from folder F.
- [ ] Buying analysis used only if `analysis_status` is not `disabled` and `analysis_manifest.json` exists; purchasing only if that manifest lists it.
- [ ] Open purchase orders used only if `purchase_orders_manifest.json` says `published`; orders matched by `key`; `unlinked` receipts mentioned.
- [ ] Consignment: file listed in that manifest; closed month, not month to date, for anything sent out; sold and issued shown apart; to-fix units stated.
- [ ] An unmatched customer's sales count as `wholesale` (the default channel), not `other`.
- [ ] AP figures: `ap_payments_recorded` false = every supplier invoice reads unpaid. Purchase Invoices with `RefNo2` `AUTO-...` come from the AP poster, not a person.
- [ ] AR/AP buckets are 30-day steps, not AutoCount's calendar months; credits kept apart. For AutoCount-style ageing, use the by-month rule (credits netted, per currency) with `as_at_local` as today.
- [ ] Online-shop customer flag and foreign-currency amounts stated.
- [ ] No cost, price, margin or sales-value answers from the stock and buying files (they hold none). Sales value from the sales folders; cost and margin only from folder F.
- [ ] Sales: freshness from folder F's `latest_manifest.json` (stale after 27 hours); fee lines left out of sales; figures ex-GST; provisional months said to be provisional, with the reason.
- [ ] Nothing written, moved or deleted; nothing pasted publicly; nothing from folder F copied anywhere wider.

## Access

- All four folders are in the **company shared drive**, two under `Reports` and two under `Finance`. The owner decides who may open each one; a staff member's agent can read only what that staff member's own Google account can open (the folders appear under the shared drive, or under "Shared with me" when only a folder was shared).
- If your agent cannot see a folder, ask the owner. Who gets access, and to which folder, is the **owner's decision**. The AR/AP folder holds customer and supplier names and amounts, and the finance sales folder holds cost and margin: both are more sensitive than the stock folder. Ask the owner; do not change sharing yourself, and never use "anyone with the link".

## Privacy

- All of this is confidential company data: stock, sales units and values, vendor names, and above all AR/AP (customer and supplier names, codes and amounts) and cost and margin (folder F).
- Keep it inside company tools and accounts. Do not paste it into public chats, public repositories (including this one), social media, or personal AI accounts outside the company.
- Share answers only with colleagues who need them; prefer totals to row dumps.
- The jobs' own logs, manifests and status files carry counts only; keep it that way in anything you write.

## Use it as a Claude Code skill

A small wrapper, [`ac2-data-skill/SKILL.md`](ac2-data-skill/SKILL.md), lets a staff member's Claude Code load this guide when asked about stock, buying, purchasing, sales, sales margin or AR/AP:

1. Create the folder `~/.claude/skills/ac2-data/` on the staff member's PC (on Windows, `%USERPROFILE%\.claude\skills\ac2-data\`).
2. Copy `ac2-data-skill/SKILL.md` and this file (`AC2_DATA_GUIDE.md`) into it, side by side.
3. Restart Claude Code. Ask "how many FAKE-0201 do we have?" and check it reads `latest_manifest.json` first and quotes the data's `as_of_local`.
4. The staff member still needs Drive access (see [Access](#access)) and a Google Drive connector or Drive for desktop.

When this guide changes in the repository, copy the new version over the old one.

## Out of scope

- Member sync, member core (member benefits), member tags and member removals (#155, #268): they write to AutoCount and Shopify, not data extracts for reading. All four are installed on the AC2 server; the member core is paused, and member removals does the expiry only (24 Dec 2026). After one online order of S$300 or more the member core sets `MemberType` `MEMBER` and an `ExpiryDate` 24 months after the order; it does so for every customer who signed up online or was linked to a member record at most 48 hours after the order (built 30 Dec 2026, not on the server yet). The member core's email step (built, off) can write `EmailAddress` on a linked `MEMBER` or `GUEST` that has none, with the online sign-up's email; it never changes an email that is there, and such an email carries no marketing consent.
- The weekly check of the members (built, switched off): every Monday on the AC2 server it counts the online customers without a clear member record and takes the linked pairs whose phone or email no longer match from the member sync's 05:00 look. It reads only. Its own Drive folder gets one `last_run_status.json` for the Monday health email, with counts, codes and the last three characters of at most ten pairs of numbers: no data extract. [Runbook](member_sync_phase1.md#the-weekly-check-of-the-members).
- The monthly in-store member discount check (#268, built, switched off): it reads till receipts (`dbo.Pos`, `dbo.PosDtl`, `dbo.PosTerminal`) and member types and record dates (created, last edited) read-only on the AC2 server and keeps its private monthly record there; nothing goes to Drive. Its email (system `MEMBER-POS`) carries counts and receipt numbers with member numbers masked. Facts it relies on: the member discount is keyed by hand on the receipt line as text (`PosDtl.Discount`, for example `15.00%`), member types carry no discount rule, and `Pos.Cancelled` `T` is a cancelled receipt. [Runbook](member_pos_exceptions_runbook.md).
- XT till status (in-store uses of the XT trip codes, slice S1; live since 8 Dec 2026, every write switch on since 18 Dec 2026): hourly in shop hours it reads, read-only on the AC2 server, the member records (`dbo.Member`: MemberNo and MemberType only) of X-Trekkers travellers with a trip code, their till receipts (`dbo.Pos`, `dbo.PosDtl`: receipt key, ring time (`CreatedTime`: the day a receipt was rung; `DocDate` is the day the till's counter was opened and can lag it by days, so it is used only to find a receipt with no ring time), cancelled flag, the sign of the total and the line discount text; with the remark column set, only the `XT-INV` code in the receipt remark) and the till sync times (`dbo.SyncRegistration`). This part writes nothing in AutoCount; it lowers the Shopify code's use limit by the in-store uses and closes the code at 3. Its private ledger stays on the AC2 server; nothing goes to Drive. [Runbook](../xt_till_status.md).
- XT till status slice S2 (live since 16 Dec 2026): adds a member type `TREKKERS` (created by the owner in AutoCount). While a traveller's XT code is live their `dbo.Member` record moves from `GUEST` or `Default` to `TREKKERS`, and back to `GUEST` when the trip ends; only `MemberType` changes, and a `MEMBER` is never changed. A traveller with no record gets one by the member sign-up sync's create rules. Staff should not set or clear `TREKKERS` by hand; the tool notes such a change and leaves the record. Reports that count members by type see `TREKKERS` as a non-member type. From the member tools' slice S3 (once the member core's `xt_status_config` is set), the member core upgrades a `TREKKERS` record to `MEMBER` after a qualifying S$300 online order, exactly as it does a `GUEST`. A record the tool created is linked by the member sign-up sync to that traveller's Shopify customer (sync link code `xt_created_record`, slice S4), and the member daily summary counts those creates apart from staff's.
- The daily health check (#325): it reads the stock and AR/AP `last_run_status.json` files above (and the finance folder's sales status file and the manifest's `as_of_local`; once its marketplace row is live, also `channel_last_invoice`) and emails the owner only when something needs a look; it holds no business data.
- The error alert emails (#288): codes and counts only, no business data.
- The Shopify kit re-tagger (#269), the read-only Drive mirror of this repository, EnergyGrid bills and SIMBA invoices: not AutoCount data.
- The older Phase 1 extract and discovery scripts (for example `autocount_stock_extract.py`, `autocount_selected_surface_extract.py`, and the `autocount_inventory_*` and `*_discovery.py` scripts): they write local files on the server only, and nothing from them is in these Drive folders.
- Stock value (stock at cost): not exported.
- The sales extract's own line files (with cost, customer codes and document numbers) stay on the AC2 server and are never copied to Drive. Of the delivered sales files, only the two finance workbooks show a customer account name (per document, as the finance team's own export did); the feed and the folder C files carry no customer name or code.
