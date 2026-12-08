# Sales margin builder runbook

**Status:** live since 2 Dec 2026: it runs nightly (02:40 SGT) inside the [AC2 sales extract](sales_extract_runbook.md), which reads AutoCount, runs this builder and delivers its files to the two Drive folders. The live pinned clone (`automation-sales-9552d2f`) predates the per-item, per-day file (`sales_item_days.json.gz`), so the live job does not deliver that file until the clone is re-pointed (its own owner OK). The dashboard that reads the feed is slice S3. Reading the delivered files: [AC2 data guide, section 7](AC2_DATA_GUIDE.md#7-sales-and-margin).

Every example value in this file is fake. This repository is public: never add real figures, codes, order numbers or folder IDs to it.

## What it is for

The finance team exports AutoCount's "Advanced Multi Dimensional" (AMD) report every month, twice (a "Mkp Margin" and a "Mkp Expenses" view), and works out the marketplace margin before and after platform fees by hand. AutoCount's own per-line margin is misleading for marketplace orders: vouchers and fees sit on separate zero-cost lines that show "100% margin", while the products show their price before any deduction.

The builder replaces that monthly work:

1. It rebuilds **both monthly workbooks** in the finance team's own layout and formula version, from one line dataset.
2. It shares each order's **vouchers and fees across its products pro rata** (equal percentage of price), so item, brand and platform margins are fair. Cost never moves.
3. It decides whether each platform's month is **Final or Provisional**, with the reason in plain words.
4. It writes a **dashboard feed**, a **weekly store sales workbook** and **sales and deductions files without cost** for the sales team.
5. It writes a **per-item, per-day file** (`sales_item_days.json.gz`) for the finance dashboard's top-sellers view: units, sales, cost and fees per day, channel and item.

## How it runs

```
python scripts/sales_margin_build.py --settings <settings.json> --lines <lines file> [--lines <newer file> ...] \
    --out-dir <folder> [--as-of 2026-12-01T09:00:00] [--pending-orders <Unicart+ status file>] \
    [--previous-feed <last published sales_margin_feed.json>] [--changed-since-final <file>]
```

- Standard library only (the AutoCount VM runs its jobs without extra packages). It reads the given files and writes under `--out-dir`. It never contacts AutoCount, Drive, n8n or the network.
- `--lines` can be given several times, **oldest first**. Each run of the extract re-reads a window of months, so files overlap: **each month is taken whole from the newest file that holds it**, so a document cancelled or deleted after an earlier read drops out. Every file must therefore hold whole months (one file per month is simplest).
- `--as-of` is the local time (SGT) the data was read. It is "today" for every age and date rule. Default: now.
- `--previous-feed` keeps Final months Final (see [Final or Provisional](#final-or-provisional)). On the first run the file does not exist yet; the summary says `previous_feed: "missing (first run)"`.
- `--changed-since-final` is a JSON object `{month: {...}}` the extract writes each night: for each kept month, how many documents changed in AutoCount after it was last read ([extract runbook, Changed since Final](sales_extract_runbook.md#changed-since-final)). The builder copies each month's entry into the feed as `months[].changed_since_final` for Data checks; it changes no figure. A file that is not an object of objects stops the run (`arguments`).
- Exit 0 prints a JSON summary (`status: success`, months, files, each month's status). Exit 2 prints `status: failed` with a `failure_class` (see [Hard errors](#hard-errors)); its outputs must not be published.

## Input: the line dataset

One CSV row per AutoCount document and item code (the AMD report's own row shape, proven against the October 2026 export on 1 Dec 2026). UTF-8, header row, `.csv` or `.csv.gz`.

| Column | Meaning |
| --- | --- |
| `doc_type` | `IV`, `CN`, `POS`, `CS` or `DN` |
| `doc_no`, `doc_date` | Document number and date (`YYYY-MM-DD`); the date decides the accounting month |
| `order_id`, `mp_order_id` | The AMD "Order ID" and the marketplace order number (required for marketplace documents) |
| `debtor_code`, `company_name` | The customer account and its name |
| `item_code`, `item_description`, `item_group` | The item, its master description (not the line text) and its item group |
| `qty`, `subtotal`, `cost` | Signed: credit notes and returns are negative. `subtotal` is the ex-GST local SubTotal, `cost` the stock cost |
| `location`, `outlet` | Stock location and till outlet (blank when not used) |
| `last_modified` | The document header's last save time (local, ISO) |
| `source_ref` | Optional: the till receipt a cash sale or invoice was made from (double-count guard) |
| `item_category`, `item_brand` | Optional: the item master's category and brand (the S2 extract writes them). Older archived files without them still build; the per-day file then leaves them blank |

Fixture: `tests/fixtures/sales_margin_lines.fake.fixture`.

## Settings

Example: `config/sales_margin.example.json` (fake codes). The real file lives with the job on the VM. Unknown keys stop the run (they are usually typos).

| Key | Meaning |
| --- | --- |
| `platforms` | Marketplace customer account -> platform name (`Shopee`, `Lazada`), in display order |
| `fee_item_codes` | The marketplace fee item codes (17 in October 2026). Fee lines are left out of the margin view |
| `fee_item_group` | An item in this group that is in neither `fee_item_codes` nor `discount_item_codes` is never counted as a product. On a document with product lines it is shared over them as a discount or adjustment, and the run's `warnings` name its code (list it in one of the two lists). On a document with no product line it stops the run (`unknown_fee_item`): a new charge must be classified, never guessed |
| `discount_item_groups` | Voucher and discount items (bundle, seller voucher, coin discount ...): kept in the margin view, shared over the products |
| `discount_item_codes` | Discount and adjustment item codes, on every channel: a manual adjustment or customer discount kept in the fee group, and the extract's `NO-ITEM-CODE` placeholder (an invoice line with no item, for example a wholesale trade discount). Shared over their own document's products, never an item sale. Must not overlap `fee_item_codes` |
| `views` | Channel views, tried in order, first match wins: every line lands in exactly one. One view has `allocate: true` (the marketplace, IV and CN only). `match: "rest"` takes what is left; `match: "none"` takes nothing (a store whose source is not known yet). `group: "overlay"` views are an extra cut of the same lines (for example one stock location) |
| `double_count_guard` | Stops the run when a cash sale or invoice repeats a till receipt of the guarded views (`source_ref`) |
| `final_rules` | Per platform: `date` (Shopee) or `settlement` (Lazada); see below |
| `pending_orders` | How to read the Unicart+ order status export (column names, the "waiting for reconciliation" error text, the "posted" status, the amount's tax basis) |
| `weekly_report_views`, `sales_feed.priority_locations`, `top_n` | The stores in the weekly file, the location listed first in the sales files, the length of top-item lists |
| `customer_groups` | Optional. Splits channels by customer (owner, 8 Dec 2026): `channels` (channel views to split, for example `["other"]`; never the allocated marketplace view), `groups` (`name`, optional `label`, in display order, for example wholesale, a key account, other customers), `default_group` (one of the groups) and `debtor_codes` (customer account -> group name). **The real customer list is private: it lives only in the VM settings file.** A customer of a split channel that is not in `debtor_codes` takes `default_group` and is counted (warning with counts only, the feed's `customer_groups.months[].unmatched`, the manifest's `data_checks.customer_group_unmatched`), never dropped. Left out: no groups, every file keeps its old content apart from empty group fields |
| `placeholder_item_codes` | Optional. Item codes the order sync uses for an order line it could not match to a SKU (a "default item"). Their lines stay in sales as they are and are listed in the feed's `placeholder_items` for Data checks until mapped |

### Store views and the Unicart+ status (read-only VM proof, 1 Dec 2026)

| Setting | What the proof found | Setting now |
| --- | --- | --- |
| `views[mg_pos]` | MG sales are the till (POS) receipts of the MG till outlet, proven against the stock ledger every month from August to November 2026. Outlet and stock location come from the till terminal record; the receipt's ex-GST total is the sales figure (its inc-GST total is not used) | `doc_types: ["POS"]`, `outlets: [<MG outlet>]` |
| `views[shopify]` | Shopify orders are invoices to the online-shop customer account | `debtor_codes: [<Shopify account>]` |
| `views[jbm_pos]` | JBM sales are the receipts of the JBM till. It syncs as its own till terminal and outlet, and sells from the marketplace stock location (owner, 1 Dec 2026, after checking with the store). It has few receipts a month | `doc_types: ["POS"]`, `outlets: [<JBM outlet>]`. Its receipts stay out of the marketplace view (that view takes invoices and credit notes only), and the marketplace-location overlay shows them as their own channel |
| `double_count_guard` | No cash sale documents exist; no invoice points back to a till receipt | Kept as a guard. The extract leaves `source_ref` blank until a link field is proven |
| `pending_orders` | Unicart+ keeps only run-level error text, not a per-order status | Not used: the job passes no `--pending-orders`, so each Lazada month turns Final by the re-save window (day 5 of the month after next) with the no-fee and stability checks. The option stays for a later per-order source |

Till receipts that match no store view land in the rest view (`other`). A till that later registers on the MG outlet is already covered by the MG filter, because the filter is the outlet, not the terminal.

**Channels.** Every line carries its channel (the view name: `marketplace`, `shopify`, `mg_pos`, `jbm_pos`, `other`) in the sales files, and every item, brand and order row of the feed carries `channel`, so a dashboard page for one channel or a mix of channels is a filter on that field. Today only the marketplace channel has vouchers and fees shared over its items (`allocate: true`, exactly one view); sharing fees on another channel (for example Shopify) is a later change to the settings rules.

### Brand

One rule (owner, 8 Dec 2026) for every output (feed `brands[]`, store top brands, the per-day file): the item's AutoCount Brand (`item_brand`, the newest non-blank value over all lines) when it is filled; else the item description's prefix before the first underscore, labelled `<PREFIX> (from description)`; else `(no brand)`. The feed's `items[]` (which also carry `brand`) and `brands[]` rows carry `brand_source` (`item_brand`, `description` or `none`) so Data checks can list items whose brand should be filled in AutoCount.

## Allocation

Per document (one invoice or one credit note) of the marketplace view (discounts and adjustments on the other channels: see [Discounts on every channel](#discounts-on-every-channel)):

1. **Product lines** are everything that is not a fee or a voucher/discount item.
2. Each product's weight is its SubTotal over the document's product SubTotal.
3. **Discount share** = the document's voucher and discount total x weight. **Net sale** = SubTotal + discount share.
4. **Fee share** = the document's fee total x weight. **Profit after fees** = net sale - cost + fee share.
5. Shares are whole cents; leftover cents go to the largest remainders (ties: the earlier line), so every document still adds up exactly.
6. **Cost never changes.**

Margins use the finance team's denominators: net margin = (net sale - cost) / net sale; margin after fees = profit after fees / net sale.

| Case | Handling |
| --- | --- |
| Credit note | Allocated inside itself: a return gives back its share of the voucher and fees |
| Document with vouchers or fees but no products | Shared over the same marketplace order's earlier invoices (`late_deductions`); with no earlier invoice in the data, the amount is **unallocated** for the platform (counted in platform totals, in no item) |
| Zero-SubTotal product (free gift) | Weight 0, keeps its cost, flagged `giveaway`. A document whose products are all zero: deductions unallocated |
| Products with mixed signs | Weights by absolute SubTotal, document flagged `mixed_sign` |

The run checks that every cent of every voucher and fee landed on a product or in "unallocated" (`allocation_mismatch` otherwise).

### Discounts on every channel

A discount or adjustment line on any channel (a voucher, a listed discount code, a fee-group item nobody listed, a line with no item code) is a non-product line of its own document. Its amount is shared over that document's product lines with the same rule (pro rata to SubTotal, absolute values, whole cents), so every item of the document gives up the same percentage. It is never an item sale: the store figures' top items and brands show each item's net sale, and the channel total still includes the discount, so totals equal AutoCount. A document with discounts but no product line (or only zero-SubTotal products) keeps them where they are: counted in the channel total, in no item. Fees are marketplace deductions, never sales, on every channel.

## Final or Provisional

Each platform's month is **Provisional** until its rule passes; the first reason is the badge text. No email for a provisional month: it is a normal state. Provisional means the marketplace figures can still change: Shopee from day 10 of the next month and Lazada from day 5 of the month after next at the earliest, and only once no document of the month changed in the last 3 days. Without the Unicart+ status it does not mean sales are missing: every AutoCount document of the month is in the feed.

**Shopee (`date`):** Final from day `final_on_day_of_next_month` (10) of the next month, once no Shopee document of the month changed in the last `stable_days` (3). Shopee invoices with no fee lines are listed for information only.

**Lazada (`settlement`):** Final when all of these hold:

1. **Unicart+ status, when stored** (`--pending-orders`): no Lazada order dated in the month is still waiting for "payment reconciliation data". When it is not stored, the month waits for day `final_on_day_of_month_after_next` (5) of the month after next.
2. **Re-save guard:** Lazada re-saves invoices about 30 days after their date, adding late fees and re-costing products. No invoice of the month may be younger than `resave_days` (35), unless Unicart+ shows it Posted and AutoCount saved it after that.
3. **No-fee invoices:** none waiting. An invoice with products but no fees at least `accepted_exception_days` (45) old, and not pending in Unicart+, is an accepted exception ("no fees after 45 days: check with Lazada"); it does not hold the month.
4. **Stable:** no Lazada document of the month changed in the last `stable_days`.

**Held orders tile:** with the Unicart+ status, "N Lazada orders awaiting reconciliation (S$X ex-GST)", or "(value not available)" when the tax basis is unknown. These orders are not in AutoCount yet, so they are not in sales, margin or items: the tile only says the month is understated. Without the status: "Lazada reconciliation status not available; month final by re-save window (5 Jan)".

**Once Final, always Final:** with `--previous-feed`, a month that was Final stays Final. If its documents change later (a fingerprint of every line's SubTotal and cost), the change is added to `restated` with the time it was seen.

## Outputs

Under `--out-dir`:

| File | Folder (S2) | Content |
| --- | --- | --- |
| `finance/sales_margin_feed.json` | finance only | The dashboard feed (below). Holds cost and margin |
| `finance/sales_margin_feed.json.gz` | finance only | The same feed bytes gzipped (fixed gzip header time). Readers try it first when the manifest lists it, and fall back to the `.json`, which is still written for older readers |
| `finance/<YYYY-MM>/Mkp Margin <Mon YY> - with totals.xlsx` | finance only | Summary tab + the margin view (no fee lines) |
| `finance/<YYYY-MM>/Mkp Expenses <Mon YY> - with platform.xlsx` | finance only | Expense Summary tab + every line with Platform and Expense Type |
| `finance/sales_item_days.json.gz` | finance only | Units, sales, cost and fees per day, channel and item, for the finance dashboard's top-sellers view (schema below). Holds cost |
| `sales/sales_lines_<YYYY-MM>.csv` | sales | Every line of every view: date, document, order, channel, platform, location, outlet, item, kind, qty, SubTotal, `allocated_discount` (a product's share of its document's discounts; a discount line gives its own amount away) and `net_subtotal` (SubTotal + allocated). Fee lines leave both blank. **No cost** |
| `sales/marketplace_deductions_<YYYY-MM>.csv` | sales | Marketplace vouchers (`discount`) and fees (`fee`) per document and item, with `channel`. **No cost** |
| `sales/marketplace_held_orders.csv` | sales | Orders Unicart+ has not posted (only with `--pending-orders`) |
| `sales/store_sales_week_ending_<YYYY-MM-DD>.xlsx` | sales | The last complete Monday-Sunday week per store: sales ex-GST (marketplace fees are deductions, not sales, so the marketplace row matches the finance workbooks), documents, returns, units, average basket, against the previous week and the same week last year ("n/a" without data), top items and brands. **No cost** |

**The two workbooks** follow the AMD report layout: rows grouped by Order ID (text order), item description (case-insensitive), date, document; repeated values blank; a `d/m/yyyy Total` row in column C when one date of an item has two or more rows; a `<description> Total` row in column B when an item has rows on two or more dates; an `<Order ID> Total` row after every order (AutoCount sometimes leaves these out; here they are always written) and `Grand Total` last. The summary tabs are the finance team's version: month label `Oct 2026`, SUMIFS formulas over the data sheet (with their values stored, so they read correctly before Excel recalculates), profit after fees as an independent sum of the order Total rows, and a check row that must be 0. The same lines always give byte-identical files.

### Feed schema `xb.ac2.sales_margin_feed` v1

- Header: `schema`, `version`, `built_at`, `as_of_local`, `data_from`, `settings_digest` (sha256 of the settings, never the values), `inputs` (file names, sha256, row counts), `platforms`, `notes`.
- `months[]`, one per accounting month in the data:
  - `status.<platform>`: `state` (`final`/`provisional`), `reason`, `reasons[]`, `checks`, `fingerprint`, `final_since`, `restated[]`;
  - `platforms.<platform>` and `whole`: `orders`, `documents`, `sales`, `discounts`, `cost`, `profit_before_fees`, `margin_before_fees`, `fees`, `fees_pct_of_sales`, `profit_after_fees`, `margin_after_fees`, `no_fee_orders {count, value, pct_of_sales}`;
  - `fee_items[]`, `discount_items[]`: `name`, `by_platform`, `total`;
  - `held_orders.<platform>` (settlement platforms): `stored`, `count`, `value`, `value_basis`, `orders[]`, `text`;
  - `unallocated.<platform>`: `discounts`, `fees`, `documents`;
  - `items[]` and `brands[]` (the month the product was sold, after allocation): `channel` (the view name), `platform`, `item_code`/`brand`, `units`, `orders`, `gross`, `discount`, `net_sale`, `cost`, `net_profit`, `net_margin`, `fees`, `late_fees`, `profit_after_fees`, `margin_after_fees`, `giveaway_lines`;
  - `orders[]`: `channel`, `order_id`, `mp_order_id`, `platform`, `documents[]` with `products` as `[item_code, description, qty, gross, cost, discount_share, fee_share, late_fee_share]`, `discounts`, `fees` (`[name, amount]`) and `note`;
  - `issues`: `no_fee_orders` (each with `credit_note`: a credit note on the same marketplace order exists, so a no-fee order may be a cancelled sale), `unallocated`, `giveaways`, `mixed_sign`, `late_deductions`;
  - `changed_since_final`: the extract's count for a kept month (`checked`, `since`, `basis`, `documents`, `by_doc_type`, `last_change`), else `null`;
  - `workbooks`: the two file names in `finance/<YYYY-MM>/`.
- `stores`: `views`, `weeks[]` (up to 8 complete weeks, newest first) and `months[]`, each with per-view `sales`, `documents`, `returns_documents`, `units`, `average_basket`, `top_items`, `top_brands`; `weekly_file`.
- `location_views[]`: per overlay view and month, `by_channel` sales, discounts, fees, units and documents.
- `customer_groups`: `groups`, `channels`, `default_group` and `months[]`, each with `by_group.<name>` and `unmatched`: `sales` (SubTotal, discounts included), `discounts`, `cost`, `units`, `documents`, `customers` (counts). Per month the groups add up to the split channels' lines. Empty lists without the setting.
- `placeholder_items[]`: `month`, `channel`, `doc_type`, `doc_no`, `date`, `item_code`, `qty`, `sales`, `cost` of every line on a placeholder item.

Money is rounded to cents and ratios to 6 places; amounts are signed as in AutoCount.

### Per-item, per-day file `xb.ac2.sales_item_days` v1

`finance/sales_item_days.json.gz`: gzip JSON with a fixed gzip header time, so the same lines and the same `--as-of` time give the same bytes (a rerun reproduces the file). The nightly run reads at a new time, so it writes a new copy each night. The finance dashboard joins it to the hourly stock export's item index (`stock_item_index.json.gz`) by item code for style, colour, size and stock now. It is never written to `sales/`.

- Header: `schema`, `version`, `built_at` (the run's `--as-of` time, not the wall clock, to keep the bytes stable), `as_of_local`, `data_from` (first day held, day 0), `data_to` (the later of the last line's date and the as-of date; that day may be partial), `basis` (plain-words definition of the figures).
- `months[]`: every month in the lines, with `status.<platform>` = `state` and `reason` copied from the feed of the same run (empty when the month has no marketplace document).
- `channels[]`: `name` and `label` of every channel view (not the overlays), in settings order. Rows and `unallocated` refer to a channel by its index here.
- `item_fields` = `code, description, category, brand, group`, and `items[]` in that order, sorted by code: the item attributes from the line files, as fallbacks for items missing from the stock item index. Description and group come from the newest line; category from the newest line that has it (blank in older files); brand by the [brand rule](#brand). `group` marks consignment items.
- `row_fields` = `day, channel, item, units, gross, discount, net_sale, cost, fees, giveaway_units, returned_units, returned_sales, customer_group`, and `rows[]` in that order, sorted by day, channel, item and group:
  - one row per day x channel x item (x customer group on a split channel) with any non-zero value, **product lines only**: fee and discount lines are never rows, their amounts sit inside `discount` and `fees`;
  - `customer_group` is an index into the top-level `customer_groups` (the settings' groups) on the channels in `customer_group_channels`, else `null`. Readers that ignore it and sum rows get the same totals as before;
  - `day` is the offset from `data_from`; `channel` and `item` are indexes into `channels` and `items`;
  - money (`gross`, `discount`, `net_sale`, `cost`, `fees`, `returned_sales`) is in **integer cents**; `net_sale` = `gross` + `discount`;
  - marketplace rows take their allocated voucher and fee shares (see [Allocation](#allocation)); a share that came from a later document with no products (a fee-only document) is dated on **that document's day**, so every month ties to the feed. Other channels take their document's discount share and no fees;
  - `cost` is rounded to cents with a running total per month, channel and platform, so the rows add up to the feed's rounded month cost;
  - `giveaway_units`: units on lines with a zero SubTotal;
  - `returned_units` and `returned_sales` (positive): units back and their net sale, from lines with a negative quantity (credit notes, till returns). `units` and `net_sale` stay net.
- `unallocated_fields` = `month, channel, discounts, fees, customer_group`, and `unallocated[]`: deductions on no item per month and channel (marketplace vouchers and fees the allocation could not place, other channels' discounts on a document with no product, and any fee line off the marketplace), so the totals tie.
- No document, order, customer, location or outlet field.

**Tie-out (checked on every run, `item_days_mismatch` if not):** per month and channel, rows + `unallocated` equal the lines' sales, discounts and fees to the cent, and the cost rounded per platform as the feed rounds it. So, per month, the marketplace channel equals the sum of the feed's platforms, and each store view's `net_sale` + `unallocated` equals `stores.months[].sales`.

**Size (measured on fake data, 2 Dec 2026):** 12 months of about 11,000 lines each (132,000 lines, 6,000 items, random items and days) gave about 95,000 rows: 4.4 MB of JSON, **0.9 MB gzip**, under the 2 MB budget, and the step took about 2 seconds of a 32-second build. Real sales repeat best sellers more, so they should compress better. Past the budget the file would be split per year.

## Finance dashboard: Top sellers tab

The finance dashboard (Sales Margin Desk, a private claude.ai page) gets a **Top sellers** tab. It reads `sales_item_days.json.gz` from the finance folder through the viewer's own Google Drive access, so only people the finance folder is shared with see figures. The page holds no sample data (owner, 8 Dec 2026): while it reads Google Drive it shows only a "Checking Google Drive access" screen, as the stock dashboard and the AR AP tracker do, and if Drive is not connected or the folder or feed is missing it shows what to do and no figures. It joins the hourly stock export's `stock_item_index.json.gz` (folder `AC2 Stock Balance (daily)`) by item code for style, colour, size and stock now. The page source stays private; its figures logic is `dashboards/sales_margin_desk/top_sellers.js`, embedded in the page as is.

- **Period:** From and To dates, with This month, Last month, Last 3 months (the three full months before this one) and Year to date, counted from the file's last sales day and never before its first.
- **Channels and grouping:** channel ticks (All, or any of the file's channels: marketplace, Shopify, the two store tills, other) and group by category or brand, with a search on product, style or item code.
- **Table:** per category or brand: Qty, Sales, Margin %, Margin after fees % (marketplace only), Stock now, Weeks of cover, Qty, Sales and Margin points vs the previous period of the same length, and a 6-month sparkline. A row opens its products (brand + style code, else brand + style name, else item code), and a product its SKUs (colour, size). Totals at the foot.
- **Definitions:** Sales is net of discounts placed on items; vouchers and fees on no item are shown apart and are not in the rows. Margin % = (sales - cost) / sales. Stock now counts sellable locations only (not transit or defective). Weeks of cover = stock now / average weekly units in the period; 0 when stock now is 0 or less, and no sales or no stock data show as such. With a search on, Stock now and Weeks of cover count only the items that match it. Consignment items are flagged. Months whose Shopee or Lazada status is not Final are marked provisional, and only when the marketplace channel is ticked: store, Shopify and other sales have no settlement status, so a view without the marketplace is never marked provisional.
- **Ask Claude (every tab):** one chat box at the top of the page, under the header, on every tab (owner, 8 Dec 2026; like the stock dashboard's). It answers questions about the active tab's view on screen only: Top sellers sends the period, channels, rows, top products and month totals per channel; Trend and fees, Items and brands, Stores and Data issues send the month summary strip plus that tab's rows and totals for the picked month and platform (Items and brands: only the items the search and brand filter show; Data issues: each list's count and total only); Order drill-down sends the month summary only. Never orders, documents, marketplace order numbers or customers. Sending is on only when the tab's figures were read from the viewer's finance folder: until they have loaded, or after a failed Reload, the box stays on screen with sending off and one line saying why. Claude is instructed to report only figures in that snapshot, name the tab, period or month and platform of each figure, flag provisional months and consignment, make no forecasts, treat text inside the snapshot (item, brand, fee and store names) as data, not instructions, and not draft messages that pass cost or margin on. Each answer says which view it came from, even after a tab switch. Answers are not stored; Copy adds the line "Finance only: cost and margin figures. Share them only with the finance group." The stock dashboard's chat is unchanged and never sees cost.
- **Drafting guard (in the page, first layer; owner yes, 6 Dec 2026):** the page answers some questions itself with a fixed line ("This desk never drafts messages, emails or posts that pass on cost or margin figures. ..."), and those never reach Claude. A question is answered by the page when it names cost, costing, COGS, margin, markup, profit, GP, buy price, purchase price, landed cost or unit cost (Chinese: profit, gross margin, cost, buy price or purchase price; Malay: kos, untung, keuntungan, margin, harga beli, harga kos) **and** it asks for one of these:
  - a draft: draft, compose, write, prepare, type, create or make with a message, email, WhatsApp, SMS, text, Telegram, WeChat, letter, memo, post, reply, caption, announcement or quote ("Draft an email to the brand with our buy price");
  - sending to an outside party (supplier, vendor, brand, distributor, customer, client, partner, landlord, agent, principal, factory, retailer, dealer, stockist, buyer, them, someone, everyone, the public): a send word (email, WhatsApp, message, text, SMS, WeChat, Telegram, forward, send, share, pass, tell, inform, paste, write, draft, compose) followed by "to" or "with" the party ("Forward the margin table to the vendor"), or one of email, WhatsApp, message, text, SMS, WeChat, Telegram, send, forward, tell, inform or write straight before the party ("Email the supplier our costs", "Can you message the distributor our buy prices?");
  - in Chinese: draft, send-to, forward, message, email, SMS or WeChat words; "write" only with letter, reply, notice or post, or "write to"; or tell, notify or "to" straight before a supplier, maker, brand, distributor, customer, agent or factory;
  - in Malay: hantar, mesej, emel or surat; tulis, draf, karang or sediakan with WhatsApp, SMS, nota, balasan or pesanan; or beritahu, maklumkan or kongsi with pembekal, jenama, pengedar, pelanggan, kilang, ejen or mereka.
  - Not blocked: plain margin questions ("Which brands had the best margin?"), "share of" as a noun ("What share of cost is for brands with consignment?"), a party word naming figures or picked by a figure ("Send the brand margins for September", "Share the brands with the best margin"), "for" a party ("Write a summary of the margins for each brand"), "write" in a request for figures in Chinese or Malay, and drafts with no cost or margin (a restock request).
  - **Answers:** each answer is checked while it streams, when it ends and after an error. It is replaced by the same line, and the request is stopped, when it carries a cost or margin word and a figure **and** looks like a message: a "Dear" line, a greeting line on its own, "Hi <name>,", a "Subject:" line, a sign-off line (Regards, Thanks, Cheers ...), a heading such as "WhatsApp to supplier:" or "Email to the brand:", or words such as "here is a draft", "draft message", "ready to send", "copy and paste" or "you can send".
  - **What it cannot catch:** it works on words. A request worded another way (another language, a code word, a party it does not list), or an answer that reads like a normal answer with no greeting, sign-off, heading or draft wording, can still reach the viewer from Claude. There, rule 7 in Claude's instructions is the second layer. The owner's test after publishing checks both layers.
- **Data issues:** a closing panel lists items not in the item index and styles split over more than one category, so they can be fixed in AutoCount.

## Hard errors

The run stops (exit 2) and publishes nothing. S2 sends these through the existing alert email.

| `failure_class` | Meaning | What to do |
| --- | --- | --- |
| `settings` | Settings file unreadable, unknown key or invalid value | Fix the settings file |
| `arguments` | `--as-of` / `--data-from` not an ISO date (or `--as-of` has a time zone), or `--data-from` is after the first line's date | Fix the command line |
| `line_columns` | A line file is missing a column or has an unexpected one (the extract changed) | Compare the extract with this runbook |
| `line_value` | A cell is not a number or date, a SubTotal not in whole cents, a time with a time zone (times are local), an unknown document type, a blank document number or item code | Read the named row |
| `credit_note_sign` | A credit note's products add up above zero: the extract did not store it negative | Fix the extract's credit-note sign |
| `no_lines` | The line files are empty | Check the extract ran |
| `unknown_fee_item` | An item in the fee group, in neither list, sits on a document with no product line | Ask the finance team what it is; add it to `fee_item_codes` or `discount_item_codes` |
| `fee_with_cost` | A fee line carries a cost | Check the item in AutoCount |
| `document_header_mismatch` | Lines of one document disagree on date, order or customer | Check the extract |
| `missing_order_id` | A marketplace document has no Order ID | Check the document in AutoCount |
| `view_unmatched` | A line fits no channel view and there is no rest view | Fix `views` |
| `double_count` | A cash sale or invoice repeats a guarded till receipt | Check the documents; the store view must use one source |
| `allocation_mismatch`, `workbook_mismatch`, `item_days_mismatch` | An internal total check failed. `item_days_mismatch` also stops a discount line that carries a cost (cost must sit on a product) | Keep the inputs and report it; for a discount line with cost, check the item in AutoCount |
| `pending_columns` | The Unicart+ status file is missing a named column | Fix `pending_orders.columns` |
| `previous_feed` | The previous feed is unreadable, not a feed object or another schema | Check the file; drop `--previous-feed` once to start over (Final months will be decided again) |

## Privacy

- The feed, the two workbooks and `sales_item_days.json.gz` hold cost and margin: finance folder only, shared only with the people the owner names.
- The sales folder files hold no cost or margin.
- The summary printed by the builder holds counts, file names and status text only. Error messages name a document number at most.

## Tests

`tests/test_sales_margin_build.py` (fake fixture, offline; runs in the Windows full-suite `rest` shard). It covers the three-item order, a credit note, a fee-only document with and without an earlier invoice, a free gift, mixed signs, the workbook layout and formulas, every Final/Provisional path, the re-read window, the store and sales files and the hard errors.

`tests/test_sales_margin_data_checks.py` covers the Hub data checks: customer groups adding up to the split channel (an unmatched customer counted, never dropped), files unchanged in shape without the setting, bad group settings refused, the brand rule, the gzipped feed equal to the `.json`, the workbooks unchanged, `changed_since_final` shown without changing a figure, placeholder items and the no-fee credit-note flag.

`tests/test_sales_margin_item_days.py` covers the per-item, per-day file: finance only, row values in cents, the tie-out to the feed per month (marketplace) and per store view, a late fee in the same and the next month, part-cent costs, fee and discount lines never rows, credit notes and till returns, one row per day x channel x item, older files without category and brand, no document or customer field, and byte-identical output.

`tests/test_sales_margin_desk_top_sellers.py` runs the Top sellers logic (`dashboards/sales_margin_desk/top_sellers.js`) under Node on fake data: totals against a Python sum of the rows, previous-period columns, presets, stock now on sellable locations only, weeks of cover, consignment and category fallback, unallocated amounts kept out of rows, the sparkline, refusing another schema, the edge cases (margin at zero sales, cover at zero units or stock, a previous period starting on the first data day), the chat gate (finance folder only; the not-loaded and failed-read lines), the chat snapshot (exact field sets; no document, customer, location or outlet field), the other tabs' snapshots over a fake margin feed (only the picked month, platform, search and brand; no order, document or marketplace order number on any tab, also over the real builder's feed), the chat rules for every tab word for word (rule 7 on drafting messages, rule 10 on snapshot text being data), and the drafting guard (draft and send requests in English, Chinese and Malay blocked, in either word order; plain margin questions, the known look-alikes and drafts without cost or margin let through; drafted answers with figures replaced, including a "WhatsApp to supplier:" text with no greeting; one case for each word-list entry), and a real-builder run whose marketplace month totals tie to the feed. Needs `node` on the path; it fails, never skips, without it.
