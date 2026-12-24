# Sales margin builder runbook

**Status:** live since 2 Dec 2026: it runs nightly (02:40 SGT) inside the [AC2 sales extract](sales_extract_runbook.md), which reads AutoCount, runs this builder and delivers its files to the two Drive folders. The live pinned clone (`automation-sales-ed7a9df` since 18 Dec 2026, margin by channel) also delivers the per-item, per-day file (`sales_item_days.json.gz`). The dashboard that reads the feed is slice S3. Reading the delivered files: [AC2 data guide, section 7](AC2_DATA_GUIDE.md#7-sales-and-margin).

Every example value in this file is fake. This repository is public: never add real figures, codes, order numbers or folder IDs to it.

## What it is for

The finance team exports AutoCount's "Advanced Multi Dimensional" (AMD) report every month, twice (a "Mkp Margin" and a "Mkp Expenses" view), and works out the marketplace margin before and after platform fees by hand. AutoCount's own per-line margin is misleading for marketplace orders: vouchers and fees sit on separate zero-cost lines that show "100% margin", while the products show their price before any deduction.

The builder replaces that monthly work:

1. It rebuilds **both monthly workbooks** in the finance team's own layout and formula version, from one line dataset.
2. It shares each order's **vouchers and fees across its products pro rata** (equal percentage of price), so item, brand and platform margins are fair. Cost never moves.
3. It decides whether each platform's month is **Final or Provisional**, with the reason in plain words.
4. It writes a **dashboard feed**, a **weekly store sales workbook** and **sales and deductions files without cost** for the sales team.
5. It writes a **per-item, per-day file** (`sales_item_days.json.gz`) for the XB Performance Hub (Home, Top sellers, buying questions): units, sales, cost and fees per day, channel and item.

## How it runs

```
python scripts/sales_margin_build.py --settings <settings.json> --lines <lines file> [--lines <newer file> ...] \
    --out-dir <folder> [--as-of 2026-12-01T09:00:00] [--pending-orders <Unicart+ status file>] \
    [--previous-feed <last published sales_margin_feed.json>] [--changed-since-final <file>] [--item-brands <file>]
```

- Standard library only (the AutoCount VM runs its jobs without extra packages). It reads the given files and writes under `--out-dir`. It never contacts AutoCount, Drive, n8n or the network.
- `--lines` can be given several times, **oldest first**. Each run of the extract re-reads a window of months, so files overlap: **each month is taken whole from the newest file that holds it**, so a document cancelled or deleted after an earlier read drops out. Every file must therefore hold whole months (one file per month is simplest).
- `--as-of` is the local time (SGT) the data was read. It is "today" for every age and date rule. Default: now.
- `--previous-feed` keeps Final months Final (see [Final or Provisional](#final-or-provisional)). On the first run the file does not exist yet; the summary says `previous_feed: "missing (first run)"`.
- `--changed-since-final` is a JSON object `{month: {...}}` the extract writes each night: for each kept month, how many documents changed in AutoCount after it was last read ([extract runbook, Changed since Final](sales_extract_runbook.md#changed-since-final)). The builder copies each month's entry into the feed as `months[].changed_since_final` for Data checks; it changes no figure. A file that is not an object of objects stops the run (`arguments`).
- `--item-brands` is a JSON object `{item code: brand}` the extract writes each night from AutoCount's item list (filled brands only). It decides the brand of every item in every month ([Brand](#brand)); it changes no figure. `inputs.item_brands` in the feed records its name, sha256 and count, or `null` without it. A file that is not an object of texts stops the run (`arguments`).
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
| `qty`, `subtotal`, `cost` | Signed: credit notes and returns are negative. `subtotal` is the ex-GST local SubTotal, `cost` AutoCount's own stock cost |
| `location`, `outlet` | Stock location and till outlet (blank when not used) |
| `last_modified` | The document header's last save time (local, ISO) |
| `source_ref` | Optional: the till receipt a cash sale or invoice was made from (double-count guard) |
| `item_category`, `item_brand` | Optional: the item master's category and brand (the S2 extract writes them). Older archived files without them still build; the per-day file then leaves them blank |
| `cost_added` | Optional: what the extract adds to `cost` so that goods from overseas suppliers are at the supplier's full price ([how](sales_extract_runbook.md#goods-from-overseas-suppliers)). Every output shows `cost` + `cost_added`. Blank or missing counts as 0 |

Fixture: `tests/fixtures/sales_margin_lines.fake.fixture`.

## Settings

Example: `config/sales_margin.example.json` (fake codes). The real file lives with the job on the VM. Unknown keys stop the run (they are usually typos).

| Key | Meaning |
| --- | --- |
| `platforms` | Marketplace customer account -> platform name (`Shopee`, `Lazada`), in display order |
| `fee_item_codes` | The marketplace fee item codes (17 in October 2026). Fee lines are left out of the margin view. A listed fee code on another channel (today only the Shopify shipping line) is that channel's **other charges**: not a sale and not a marketplace fee (see **Channels** below) |
| `fee_item_group` | An item in this group that is in neither `fee_item_codes` nor `discount_item_codes` is never counted as a product. On a document with product lines it is shared over them as a discount or adjustment, and the run's `warnings` name its code (list it in one of the two lists). On a document with no product line it stops the run (`unknown_fee_item`): a new charge must be classified, never guessed |
| `discount_item_groups` | Voucher and discount items (bundle, seller voucher, coin discount ...): kept in the margin view, shared over the products |
| `discount_item_codes` | Discount and adjustment item codes, on every channel: a manual adjustment or customer discount kept in the fee group, and the extract's `NO-ITEM-CODE` placeholder (an invoice line with no item, for example a wholesale trade discount). Shared over their own document's products, never an item sale. Must not overlap `fee_item_codes` |
| `views` | Channel views, tried in order, first match wins: every line lands in exactly one. One view has `allocate: true` (the marketplace, IV and CN only). `match: "rest"` takes what is left; `match: "none"` takes nothing (a store whose source is not known yet). `group: "overlay"` views are an extra cut of the same lines (for example one stock location). Two rules stop the run (`settings`) when broken: every view that matches by filter (channel or overlay) has at least one of `doc_types`, `debtor_codes`, `locations` or `outlets` (a view with none would take every line), and the allocated view is the **first** channel view with a filter (a filtered view before it would take marketplace lines out of the fee allocation; `match: "none"` views may come before it) |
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
| `views[shopify]` | Shopify orders are invoices to the online-shop customer account | `doc_types: ["IV", "CN"]`, `debtor_codes: [<Shopify account>]`, no `locations` or `outlets`: the Shopify account at any stock location, HQ-booked orders included (owner decision INT-AUT520-001, 18 Dec 2026; the same scope as the weekly sales report). Pinned by a test |
| `views[jbm_pos]` | JBM sales are the receipts of the JBM till. It syncs as its own till terminal and outlet, and sells from the marketplace stock location (owner, 1 Dec 2026, after checking with the store). It has few receipts a month | `doc_types: ["POS"]`, `outlets: [<JBM outlet>]`. Its receipts stay out of the marketplace view (that view takes invoices and credit notes only), and the marketplace-location overlay shows them as their own channel |
| `double_count_guard` | No cash sale documents exist; no invoice points back to a till receipt | Kept as a guard. The extract leaves `source_ref` blank until a link field is proven |
| `pending_orders` | Unicart+ keeps only run-level error text, not a per-order status | Not used: the job passes no `--pending-orders`, so each Lazada month turns Final by the re-save window (day 5 of the month after next) with the no-fee and stability checks. The option stays for a later per-order source |

Till receipts that match no store view land in the rest view (`other`). A till that later registers on the MG outlet is already covered by the MG filter, because the filter is the outlet, not the terminal.

**Channels.** Every line carries its channel (the view name: `marketplace`, `shopify`, `mg_pos`, `jbm_pos`, `other`) in the sales files, and every item, brand and order row of the feed carries `channel`, so a dashboard page for one channel or a mix of channels is a filter on that field. **Fees are marketplace fees:** only the marketplace channel has fees shared over its items (`allocate: true`, exactly one view), so no channel's fee ever lands on another channel's item, and margin after fees for any mix of channels is margin after marketplace fees. A fee-coded line on another channel is reported apart as that channel's **other charges** (`other_charges` in the per-item file): never sales, never fees (owner decision INT-AUT520-002, Q1, 18 Dec 2026). Shopify payment and app fees are not in AutoCount, so Shopify margin is before Shopify's own fees.

**Fee codes off the marketplace (proof, 1 Dec 2026).** The read-only VM dry run of the S2 extract (August to November 2026 lines) found fee-coded and fee-group lines off the marketplace **only on the Shopify account**: an adjustment, a discount and shipping; none on the tills and none on other customers. The adjustment and discount codes are in `discount_item_codes` (shared over their document); shipping stays a fee code (never sales), so it shows as Shopify other charges. So fee classification and the unknown-fee stop apply on every channel: a fee-group item in neither list, alone on a document, stops the run on any channel. Tests pin both.

### Brand

One rule (owner, 8 Dec 2026; plain words since 23 Dec 2026) for every output (feed `items[]` and `brands[]`, store top brands, the per-day file, and so the Hub and the monthly sales email). The first that applies, upper-cased so `Montbell` and `MONTBELL` stay one brand:

| What AutoCount has | The brand reads | `brand_source` |
| --- | --- | --- |
| The placeholder item (`placeholder_item_codes`): sales of a product code AutoCount does not know | `Product not matched in AutoCount`. It has no cost, so its margin reads too high; the Hub says so beside it | `none` |
| Item Brand filled on the item's card now (`--item-brands`) | That brand | `item_brand` |
| Else an Item Brand on any of the item's lines (the newest), for example an item that is no longer in the item list | That brand | `item_brand` |
| No Item Brand | `Brand missing in AutoCount`, one group for all such items | `none` |

An item has one brand for all months. A Final month's lines keep the brand they were read with, so without the item list a brand filled in later would never reach them. The brand is never read from the item's name, nor from its Item Type, which is often the supplier. To list the items to fix in AutoCount, filter `items[]` on `brand_source` `none`.

## Allocation

Per document (one invoice or one credit note) of the marketplace view (discounts and adjustments on the other channels: see [Discounts on every channel](#discounts-on-every-channel)):

1. **Product lines** are everything that is not a fee or a voucher/discount item.
2. Each product's weight is its SubTotal over the document's product SubTotal.
3. **Discount share** = the document's voucher and discount total x weight. **Net sale** = SubTotal + discount share.
4. **Fee share** = the document's fee total x weight. **Profit after fees** = net sale - cost + fee share.
5. Shares are whole cents; leftover cents go to the largest remainders (ties: the earlier line), so every document still adds up exactly.
6. **Sharing never changes cost.**

Margins use the finance team's denominators: net margin = (net sale - cost) / net sale; margin after fees = profit after fees / net sale.

| Case | Handling |
| --- | --- |
| Credit note | Allocated inside itself: a return gives back its share of the voucher and fees |
| Document with vouchers or fees but no products | Shared over the same marketplace order's earlier invoices (`late_deductions`); with no earlier invoice in the data, the amount is **unallocated** for the platform (counted in platform totals, in no item) |
| Zero-SubTotal product (free gift) | Weight 0, keeps its cost, flagged `giveaway`. A document whose products are all zero: deductions unallocated |
| Products with mixed signs | Weights by absolute SubTotal, document flagged `mixed_sign` |

The run checks that every cent of every voucher and fee landed on a product or in "unallocated" (`allocation_mismatch` otherwise).

### Discounts on every channel

A discount or adjustment line on any channel (a voucher, a listed discount code, a fee-group item nobody listed, a line with no item code) is a non-product line of its own document. Its amount is shared over that document's product lines with the same rule (pro rata to SubTotal, absolute values, whole cents), so every item of the document gives up the same percentage. It is never an item sale: the store figures' top items and brands show each item's net sale, and the channel total still includes the discount, so totals equal AutoCount. A document with discounts but no product line (or only zero-SubTotal products) keeps them where they are: counted in the channel total, in no item. Fee lines are never sales, on every channel; off the marketplace they are other charges, not fees.

## Final or Provisional

Each platform's month is **Provisional** until its rule passes; the first reason is the badge text. No email for a provisional month: it is a normal state. Provisional means the marketplace figures can still change: Shopee from day 10 of the next month and Lazada from day 5 of the month after next at the earliest, and only once no document of the month changed in the last 3 days. Without the Unicart+ status it does not mean sales are missing: every AutoCount document of the month is in the feed.

**Shopee (`date`):** Final from day `final_on_day_of_next_month` (10) of the next month, once no Shopee document of the month changed in the last `stable_days` (3). Shopee invoices with no fee lines are listed for information only.

**Lazada (`settlement`):** Final when all of these hold:

1. **Unicart+ status, when stored** (`--pending-orders`): no Lazada order dated in the month is still waiting for "payment reconciliation data". When it is not stored, the month waits for day `final_on_day_of_month_after_next` (5) of the month after next.
2. **Re-save guard:** Lazada re-saves invoices about 30 days after their date, adding late fees and re-costing products. No invoice of the month may be younger than `resave_days` (35), unless Unicart+ shows it Posted and AutoCount saved it after that.
3. **No-fee invoices:** none waiting. An invoice with products but no fees at least `accepted_exception_days` (45) old, and not pending in Unicart+, is an accepted exception ("no fees after 45 days: check with Lazada"); it does not hold the month.
4. **Stable:** no Lazada document of the month changed in the last `stable_days`.

**Held orders tile:** with the Unicart+ status, "N Lazada orders awaiting reconciliation (S$X ex-GST)", or "(value not available)" when the tax basis is unknown. These orders are not in AutoCount yet, so they are not in sales, margin or items: the tile only says the month is understated. Without the status: "Lazada reconciliation status not available; month final by re-save window (5 Jan)".

**Once Final, always Final:** with `--previous-feed`, a month that was Final stays Final. If its documents change later (a fingerprint of every line's SubTotal and AutoCount's own cost, without `cost_added`), the change is added to `restated` with the time it was seen.

## Outputs

Under `--out-dir`:

| File | Folder (S2) | Content |
| --- | --- | --- |
| `finance/sales_margin_feed.json` | finance only | The dashboard feed (below). Holds cost and margin |
| `finance/sales_margin_feed.json.gz` | finance only | The same feed bytes gzipped (fixed gzip header time). Readers try it first when the manifest lists it, and fall back to the `.json`, which is still written for older readers |
| `finance/<YYYY-MM>/Mkp Margin <Mon YY> - with totals.xlsx` | finance only | Summary tab + the margin view (no fee lines) |
| `finance/<YYYY-MM>/Mkp Expenses <Mon YY> - with platform.xlsx` | finance only | Expense Summary tab + every line with Platform and Expense Type |
| `finance/sales_item_days.json.gz` | finance only | Units, sales, cost and fees per day, channel and item, for the XB Performance Hub (schema below). Holds cost |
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
- `location_views[]`: per overlay view and month, `by_channel` sales, discounts, fees, other charges, units and documents. `fees` are marketplace fees (0 on every other channel); `other_charges` (live at the next sales repin, not yet in the delivered feed; read it by name, 0 when absent) are fee-coded lines on other channels, today Shopify shipping: not sales, not fees, the same rule as the per-item file.
- `customer_groups`: `groups`, `channels`, `default_group` and `months[]`, each with `by_group.<name>` and `unmatched`: `sales` (SubTotal, discounts included), `discounts`, `cost`, `units`, `documents`, `customers` (counts). Per month the groups add up to the split channels' lines. Empty lists without the setting.
- `cost_added[]`, one per month (built, live at the next sales repin): what was added to AutoCount's cost for goods from overseas suppliers, `all_channels` and per `platforms`; `not_followed` (cost that could not be followed to a receipt) and `points_at_most` (by how many points the month's margin could be off for it, too high or too low, at most). A replaced impossible cost is not counted in it.
- `cost_note`: the line shown beside every margin; absent when there is nothing to say. The settings' `cost_note`, then the note on goods from overseas suppliers. Each month's workbooks carry that month's own amounts per platform instead.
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
  - marketplace rows take their allocated voucher and fee shares (see [Allocation](#allocation)); a share that came from a later document with no products (a fee-only document) is dated on **that document's day**, so every month ties to the feed. Other channels take their document's discount share and no fees (fees are marketplace fees);
  - `cost` is rounded to cents with a running total per month, channel and platform, so the rows add up to the feed's rounded month cost;
  - `giveaway_units`: units on lines with a zero SubTotal;
  - `returned_units` and `returned_sales` (positive): units back and their net sale, from lines with a negative quantity (credit notes, till returns). `units` and `net_sale` stay net.
- `unallocated_fields` = `month, channel, discounts, fees, customer_group, other_charges`, and `unallocated[]`: amounts on no item per month and channel, so the totals tie: `discounts` (marketplace vouchers the allocation could not place, other channels' discounts on a document with no product), `fees` (marketplace fees the allocation could not place; 0 on every other channel) and `other_charges` (appended 18 Dec 2026: fee-coded lines on other channels, today Shopify shipping; not sales, not fees). Files written before it have no `other_charges`; readers read fields by name and take 0 when it is absent.
- No document, order, customer, location or outlet field.

**Tie-out (checked on every run, `item_days_mismatch` if not):** per month and channel, rows + `unallocated` equal the lines' sales, discounts, marketplace fees and other charges to the cent, and the cost rounded per platform as the feed rounds it. So, per month, the marketplace channel equals the sum of the feed's platforms, and each store view's `net_sale` + `unallocated` equals `stores.months[].sales`.

**Size (measured on fake data, 2 Dec 2026):** 12 months of about 11,000 lines each (132,000 lines, 6,000 items, random items and days) gave about 95,000 rows: 4.4 MB of JSON, **0.9 MB gzip**, under the 2 MB budget, and the step took about 2 seconds of a 32-second build. Real sales repeat best sellers more, so they should compress better. Past the budget the file would be split per year.

## XB Performance Hub (finance dashboard)

The finance dashboard is the **XB Performance Hub**, a private claude.ai page. It replaces the Sales Margin Desk at the same link (the desk's figures, renamed, with a Home page, plus the Buying page and the Marketplace report). The page source stays private; its figures logic lives here and is embedded in the page unchanged: `dashboards/hub/hub_metrics.js` (Home and the Marketplace report), `dashboards/hub/hub_pdf.js` (the report's PDF), `dashboards/hub/hub_tables.js` and `dashboards/hub/hub_xlsx.js` (sortable tables and Export to Excel), `dashboards/hub/hub_notes.js` and `.css` (the "How this is worked out" box), `dashboards/hub/hub_consignment.js` (the Consignment page and the vendor's file), `dashboards/sales_margin_desk/top_sellers.js` (the Sales & margin views), `dashboards/sales_margin_desk/buying_tools.js` (buying questions), with the shared top band, controls, loading screen and Ask Claude from `dashboards/shared/`.

**Loading (full preload).** A full-page Google Drive screen reads every file through the viewer's own Google Drive connection before anything shows; there is no sample data and no loading text after it. Only people the two folders are shared with (view only) see figures.

| On the loading screen | File | Folder |
| --- | --- | --- |
| Sales and margin figures | `sales_margin_feed.json.gz` when `latest_manifest.json` lists it (checked against its sha256), else `sales_margin_feed.json` | `AC2 Sales Margin - finance (cost)` |
| Sales by item and day | `sales_item_days.json.gz` | `AC2 Sales Margin - finance (cost)` |
| Item list and stock now | `stock_item_index.json.gz` (+ `stock_dashboard_feed.json.gz` for location names, optional) | `AC2 Stock Balance (daily)` |
| Stock history | `analysis_stock_state.json.gz`, checked against `analysis_manifest.json` (sha256, run id) | `AC2 Stock Balance (daily)` |
| Purchase orders | `analysis_purchasing.json.gz`, same check; when the nightly purchasing build is off or failed, the Hub says open PO units are not available (never 0) | `AC2 Stock Balance (daily)` |
| Sales before go-live (AC1) | `ac1_sales_monthly.json.gz`, checked against `ac1_sales_monthly_manifest.json` | `AC2 Stock Balance (daily)` |
| Sales history with money (AC1) | `ac1_sales_monthly_money.json.gz`, checked against `ac1_sales_monthly_money_manifest.json` (sha256, bytes, 1 MB limit) and to the cent against its own month and year totals; optional: when it is missing or cannot be used, History (AC1) says why and shows no AC1 money figure, and the rest of the Hub loads | `AC2 Sales Margin - finance (cost)` |
| Consignment month | the newest final `consignment_<YYYY-MM>.json.gz` (else the running month), checked against `analysis_manifest.json` (sha256) and its own totals; optional: when it is not written yet or cannot be used, the Consignment page says why, and the rest of the Hub loads | `AC2 Stock Balance (daily)` |

- **Fails closed:** a missing folder or file, a refused file, a file that does not match its build, a feed without months or platforms, or a newer file version shows a red card naming the file, the reason, what to do and a `HUB-` reference, and no figures. Before drawing anything the Hub checks that the margin feed and the per-item file agree to the cent per month (marketplace sales, cost and fees); if they do not, it shows no figures and says so.
- **Reload:** reads every file again. A temporary failure keeps the figures on screen with a line saying when they were read; a lost connection or folder hides the page and drops every figure. A failed read stops the reads still running, so nothing comes back after the page is hidden, and Try again searches the folders afresh.
- **Layout:** one slim navy band with the five page tabs: Home, Marketplace report, Sales & margin, Buying and Consignment (short labels at phone width). The Hub has no AR/AP parts: AR/AP is its own tracker page (owner 11 Dec 2026). Home has no controls row; the other pages have a right-aligned controls row (filters, then Reload last), shown at phone width as one chip that opens the controls. A footer line says when the files were read from Google Drive, with Reload. On every page Ask Claude is one bubble just beside the page's column, or in the bottom right corner when there is no room beside it. It opens a chat window right above it, over the dimmed page: 88% of the page's width, the full width at phone width, with no Model or Reasoning choice. The bubble stays while the window is open, and pressing it again closes the window. The four tabs are live since 14 Dec 2026 and this chat since 23 Dec 2026.
- **"How this is worked out":** every figure has its formula with the real numbers in bold under it (collapsed under each card or line, tap to show).

**New design (built 24 Dec 2026, live once published).** Until the page is published, the live Hub works as the rest of this section says. After that, these points replace the older ones below:

- **Look:** one look for the dashboards, in `dashboards/shared/`: `xb_filterbar.js` (one filter bar, filters from the left, Clear all and Reload or the page's actions on the right; on a phone one Filters button opens a sheet), `xb_columns.js` (what a column title means, on hover, focus or tap, and again in the table's "How this is worked out") and `xb_look.css`. The Hub's own words for its columns are in `dashboards/hub/hub_words.js`, once per column. Dates read as "21 Nov 2026".
- **Items and brands, every channel** (`hub_brands.js`): Channel has All channels, Shopee and Lazada together, each of the two alone, and every other group that has sales. All channels shows the brands together, then net sale per channel; Shopee and Lazada together shows the two side by side. In a month still running, Change compares the same days of the month before, and the page says which days. Items has a search, a brand and any column to sort by, and a line per item. Fees are Shopee and Lazada fees only, because AutoCount holds none for the other channels.
- **Shopify and the MG store are two channels** everywhere. A budget file that names them together still counts both.
- **Shopee and Lazada only, with the reason on the page:** the fee part of Trend and fees, Marketplace net sales, Order lookup, Data issues, and the Marketplace report with its workbooks.
- **Buying** (`hub_buying.js`): **Sizes and colours** replaces Seasons and sizes: which sizes and colours sold in a season or between any two dates, with the styles behind them and the seasons under each other. **Clear speed** has the same choice of dates: all days, last 30 days, a month, or From and To. When the dates start before the data does, it says so and shows the part the data covers; sell-through and stock are always as of now. Channel has both stores together and each store alone; a store's stock is the whole retail network's, as in the stock file.
- **Every filter opens on All** (`hub_picks.js`, live since 24 Dec 2026): each filter with an All choice (channel, platform, brand, gender, category, style, size, colour, the days of Clear speed, the year of History) starts on it, on every page. A pick is kept during the visit, over views and Reload; one that is no longer in the data goes back to All. To add such a filter, add its line to `FILTERS` there and to `tests/test_hub_picks.py`; the page takes its start, its first choice and its way back to All from that line, and does not open when it sets such a start itself.
  - **No All, so they keep their start:** Month and Report month (newest), Consignment's month (newest final), Compare to (month before), Top sellers' Period (last month), Sizes and colours' Period (the season running now: the old and the new AutoCount are never added together) and Order for (next season).
  - **All brands on Buying:** Stock and POs and Order suggestion list the first 20 sizes and draw the 10 largest when there are more than 20; Show all shows the rest, and the totals always cover every size. Their Excel files hold every size, whatever is showing.
  - **Order suggestion for several brands** is every brand's own order added up (built 24 Dec 2026, live once published): the big line says "All brands together: N units", and the line under it, in the copied draft and in the Excel file, says to pick a brand to see its own order. Items with no brand in the item list are in the sum of all brands only, and that line says how many units they are.
  - **Ask Claude** reads all four Buying views as they open. A list too long for one reading keeps its largest sizes and styles, and says how many it leaves out and what they add up to; the totals cover every row.
- **Marketplace report** (`hub_report_view.js` for the screen, `hub_report_out.js` for the email, PDF and Excel): the same order of parts and the same look in all four. There is no Save as the sent report and no As sent or Current switch.
  - **Versions keep themselves:** when the Hub's owner opens the Hub and a month's figures differ from the last version kept, the page keeps them, one document per month and data time at `reports/<YYYY-MM>_<YYYY-MM-DD-HHMM>`. Earlier versions lists them with what changed from one to the next, and each opens on its own. Nothing runs at night for this, so a day the owner does not open the Hub has no version. A copy saved as sent before stays in the list.
  - **A version never replaces another,** and the page has no delete. When one cannot be kept, the page names its month with a `HUB-` reference, whichever month is on screen, until that month is kept or Reload is pressed; the report still shows and the other months are still kept. A month with a version that cannot be read is left alone. When the store or the check of who is looking does not open, the page says that nothing is kept.
  - **Who sees them:** the Hub's owner only, as before.
- **Ask Claude** reads Items and brands for any channel (`item_channel`) and Clear speed for any dates, with the same notes as the page; dates that are no real day, or an end before the start, are refused.

**Home.** Answers "how is the month going and what needs a look" on the first screen. Opens on this month with All channels; the Channel and Month picked on Sales & margin apply here too (the scope line says which).

- **Summary:** a headline ("November is 11.5% behind October so far.", "level" within 1% either way) and one line with the net sales figures it compares. The page works the sentence out from the figures beside it with a fixed template; Claude never writes it.
- **Four numbers:** net sales (with the earlier period's figure), margin before fees, margin after fees (each with its % of net sales) and Esales orders, each with one comparison (green up, red down). A month still running is compared with the same days of the month before, on item lines only (vouchers and fees on no item are dated by month, not by day). At phone width the numbers show the arrow and % only.
- **Where sales came from:** one thin bar with each channel group's share.
- **Needs attention:** only the items that need a look (warn or crit): marketplace data checks, lost demand, top-seller stock cover and late files. Each has a plain sentence, an Open button to its view and **Ask Claude why**, which fills that question into the Ask Claude box ready to send (nothing is sent until the viewer presses Send). Good news and the provisional note fold into one quiet line under the list. At phone width a line under the headline says what needs a look and scrolls to the list.

**Sales & margin.** Opens on a summary: one line saying where the gap against the earlier period is (the channel group that moved most), net sales by month (the last 6 months: a hatched bar for the month to date, muted bars for the month before, a one-line text summary) and the channel group table (each group's net sales, share and margin before fees, with the month before; a row switches the Channel filter to it). Controls: Channel (multi-select: All channels first, then Esales, Shopify + MG store, JBM store and the customer groups of the `other` channel), Month (newest first; a running month shows "to <day>") and Compare to (Month before, or No comparison). Under it, **Go deeper** lists the six views below, each with a one-line description; each view has a link back to the summary.

**Sales & margin tidy (live since 22 Dec 2026).** Same figures and the same "How this is worked out" texts (checked figure for figure, and text for text, against the live page on fake data); only the layout and two names change:

- **One row of tabs:** Summary and the seven views, the one shown underlined; the summary's Go deeper groups the views by what they cover (All channels; Marketplace (Shopee and Lazada); Before go-live), with a "to check" mark on Data issues when its "to check" count is above 0 (one rule for both, `dataChecks` in `dashboards/hub/hub_metrics.js`).
- **Summary headline:** the same sentence as Home's ("November is 11.5% behind October so far."); with No comparison, the month's net sales.
- **One closed box per table:** each table, chart or section has at most one "How this is worked out" line, closed, on every page. Open, it lists every note of that table: each figure's name in bold beside its formula, then the worked sums, grouped by row. Needs attention on Home has one box for all its items. The notes themselves are unchanged, also in Copy for email, Download PDF, the workbooks and the saved sent copies, which still print them one by one.
- **More columns:** wide tables show their main columns first; More columns shows the rest, and the choice is kept per table on this device (when the browser blocks storage, the main columns show each visit). Long lists (Trend months, store weeks) show the latest rows with Show all.
- **Order lookup** (was Order drill-down; Ask Claude's view name stays `order_drill_down`): opens on the search box and shows an order once one is looked up.
- **Data issues:** a list of what needs a check (restated months, held orders, invoices without fees, vouchers or fees on no item), each with its rows behind Show the rows; empty checks fold into one All clear line. A held-orders check with no pending-orders file is never folded: it stays listed as Not available with the feed's text and the re-save date the month waits for.
- **History (AC1):** Show and Year sit in the panel; AC1 beside AC2 by year is behind its own line.

**Sortable tables and Export to Excel (live since 22 Dec 2026).** Every table on Sales & margin, Buying and the Marketplace report screen:

- **Sort:** click a column title (or press Enter on it): first low to high, then high to low; an arrow in the title shows which. Numbers sort as numbers (S$, %, the up or down arrow of a change), dates as dates (a week by its first day), season codes by season order (Buying's Season column: 25SS before 25FW before 26SS, by each season's first month), text in natural order (A2 before A10). Blanks (n/a, no %, none, Gap) go last both ways; total rows stay at the bottom; with Show all off, the first rows in the new order show. A sort is kept per table through filter, month and More columns changes on this visit; a reload shows each table's usual order. Sorting moves rows on screen only: Ask Claude, Copy for email, Download PDF and the saved sent copy keep their own order. Items and Top sellers sort their own data (Ask Claude reads that order) with the same rule; Top sellers now also sorts by Qty, Sales and Margin vs prev (categories or brands; products keep their order).
- **Export to Excel:** a button beside More columns saves what the table shows (filters, period, sort, More columns and Show all as set) as an .xlsx, one sheet. A table with a Total is saved whole, also the rows not showing, so the file adds up; the Marketplace report's button saves all its tables, one sheet each (sheet names follow Excel's rules: no `[ ] : * ? / \`, no quote at either end, at most 31 characters, never "History", never a repeat). Numbers are written as numbers (money `#,##0.00`, % as a fraction), dates as Excel dates; codes stay text. A line under a cell that is shown (an item's description, a store's sales count) is its own column. The file is made in the browser (`hub_xlsx.js`, no outside library), nothing is uploaded, and the viewer's browser asks before saving. Needs the page's `downloads` capability (the Marketplace report's PDF uses it already); without it the button does not show.
- **Also:** the marketplace chart on Trend and fees shows the sales bars only (the margins are on the month cards and in the months table), and the summary's "to check" mark on Data issues opens it on the platform with the open check (both platforms when each has one).

**Sales & margin views.** The Sales Margin Desk's views, with the same figures (checked figure for figure on fake data; the Trend table follows the Channel picked, which now opens on All channels rather than Esales):

- **Trend and fees:** a "Sales and margin by month" table for the picked channel groups (with the month before), then, with Esales picked, the marketplace chart (with a one-line text summary), the Shopee, Lazada and whole-marketplace month cards, and the fee and voucher tables for the platform picked.
- **Items and brands, Order drill-down, Data issues:** XB05 Marketplace, for the month and platform picked; Items and brands adds each brand's month-before net sale and change.
- **Stores:** weeks and months per store view, plus the picked month against the month before.
- **Top sellers:** its own period and channels:
  - **Period:** From and To dates, with This month, Last month, Last 3 months (the three full months before this one) and Year to date, counted from the file's last sales day and never before its first.
  - **Season** (with the tidy): one choice per season that has sales in the file: FW = Aug to Jan, SS = Feb to Jul, named by the year it starts (26FW = Aug 2026 to Jan 2027, so January stays in the previous year's FW). A season still running says "to date" and ends on the file's last sales day; one that starts before the file starts from its first day. The list is worked out when the page opens (`seasonList` in `dashboards/hub/hub_metrics.js`).
  - **Channels and grouping:** channel ticks (All, or any of the file's channels: marketplace, Shopify, the two store tills, other) and group by category or brand, with a search on product, style or item code.
  - **Table:** per category or brand: Qty, Sales, Margin %, Margin after marketplace fees % (whenever the marketplace is ticked: alone, in a mix or All; hidden without it, where it would equal Margin %), Stock now, Weeks of cover, Qty, Sales and Margin points vs the previous period of the same length, and a 6-month sparkline. A row opens its products (brand + style code, else brand + style name, else item code), and a product its SKUs (colour, size). Totals at the foot.
  - **Definitions:** Sales is net of discounts placed on items; vouchers and fees on no item are shown apart and are not in the rows. Shopify sales leave out the shipping customers pay: on Shopify invoices shipping is a fee line, never sales (the same as the weekly sales report's Net sales); it shows apart as shipping and other charges, not sales and not marketplace fees. Margin after marketplace fees % = (sales - cost + marketplace fees) / sales; only marketplace rows carry fees, and it is before Shopify's own payment and app fees (not in AutoCount). Margin % = (sales - cost) / sales. Stock now counts sellable locations only (not transit or defective). Weeks of cover = stock now / average weekly units in the period; 0 when stock now is 0 or less, and no sales or no stock data show as such. With a search on, Stock now and Weeks of cover count only the items that match it. Consignment items are flagged. Months whose Shopee or Lazada status is not Final are marked provisional, and only when the marketplace channel is ticked: store, Shopify and other sales have no settlement status, so a view without the marketplace is never marked provisional.
  - **Data issues in this view:** items not in the item list and styles split over more than one category, so they can be fixed in AutoCount.
- **History (AC1)** (live since 16 Dec 2026): AC1's sales (Subtotal), cost, margin and units before go-live, from the one-off AC1 money file, labelled "AC1 history (channel mix unconfirmed)". Controls: Show (By year, By month, By brand = AC1 Item Type, By category = AC1 Item Group) and Year (All years first). By month gives the same month a year before and the change when both are whole AC1 months. A gap month (Dec 2024) shows "Gap" and no figure, never 0; a partial month (Jan 2025) is marked and never compared. Every figure is checked to the cent against the file's own month and year totals first; costs are kept to 4 decimals as exported and rounded to the cent once per figure. Under it, **AC1 beside AC2, by year**: AC1 sales up to Jul 2026 and AC2 net sales (all channels) from Aug 2026 in their own columns, never added. When the file is missing or cannot be used, the view says why, with a `HUB-` reference, and the rest of the Hub works as before.

**Marketplace report.** The Marketplace report tab (called Monthly report until Dec 2026; the second tab, `Market` on a phone) opens the month's Esales report (Shopee and Lazada), laid out as the monthly email: 1. expenses by fee line, 2. sales, profit and margin before and after fees with expenses as % of sales, marketing spend (not in AutoCount: the margins are before marketing), 3. budget and target pace, 4. top brands and 5. top items by margin after fees, each with its "How this is worked out" line in bold. It opens on the month picked on Sales & margin (this month until one is picked); Report month picks another. The page tabs lead back to the other pages; `#report-YYYY-MM` opens a month directly.

- **Copy for email:** copies the report with its tables (HTML for Gmail, tab-separated plain text beside it) to paste into an email. Nothing is sent from the Hub.
- **Download PDF:** an A4 PDF of the report on screen (`Esales report <month>.pdf`, or `(as sent).pdf` for the sent copy), made in the page with the built-in Helvetica font; a character that font cannot show is replaced with `?` and the PDF says so. The viewer confirms the save. Needs the page's `downloads` capability; without it the button does not show.
- **Finance workbooks (live since 22 Dec 2026):** under the report's status, a block for the month picked offers the finance team's two workbooks, `Mkp Margin <Mon YY> - with totals.xlsx` and `Mkp Expenses <Mon YY> - with platform.xlsx`, as the nightly job wrote them, with Final or Provisional beside it (Provisional names each platform not final yet and why, from the feed). The names come from the feed's `workbooks` for that month and must be listed under `outputs.finance` in `latest_manifest.json` (`<YYYY-MM>/<name>` with its sha256); the page never guesses a name (`financeWorkbooks` in `hub_metrics.js`). "Get the <month> workbooks" finds the month's folder and the two files by those names in `AC2 Sales Margin - finance (cost)`, reads them and checks each against the manifest's sha256, then offers Open in Google Drive and Download for each. The files offered belong to the load on screen: a Reload (or a Reload pressed while reading) clears them, and Get reads them again against the newly loaded manifest. Plain messages instead of files: a month with no workbooks (no sales that month), a month the manifest does not list (press Reload after the next nightly run), a folder or file not there yet (probably still syncing; try again), a file that does not match the build the page loaded (a newer nightly build, said plainly when Drive's manifest already lists it: press Reload, then get the workbooks again), and a viewer whose Google account cannot open the folder (ask the owner to share it, view only). Warnings and errors show as the report's own warning and error banners. Download needs the page's `downloads` capability; without it only Open in Google Drive shows.
- **Save as the sent report:** once the report has gone out, keeps a frozen copy of the figures on screen in the Hub (the page's `db` capability, one document per month at `reports/<YYYY-MM>`). It is on only when both platforms are Final, the saved reports have loaded, and the viewer is the Hub's owner; it asks to confirm, reads the month again and never replaces a copy that is there. No file goes to Google Drive.
  - **Why a recent month cannot be saved yet (by design):** a report is kept as sent only once its figures can no longer change, so a month waits for [Final or Provisional](#final-or-provisional): Shopee from the 10th of the next month, Lazada after its re-save window (the 5th of the month after next at the earliest), each also once no document of the month changed in the last 3 days. So November can first be saved in early January. While Save is off, the note under the report title (and the Save button's hover text) names each platform that is not final with the feed's reason, for example "Not final yet: Lazada (Lazada re-save window until 5 Jan)", and says when months turn final (`saveHoldText` in `hub_metrics.js`).
- **After saving:** As sent and Current figures switch between the frozen copy and today's figures. A figure that changed since is marked (hover or tap for the other value) and listed under "What changed since it was sent"; Copy for email and Download PDF of the current figures include that list. A saved copy is checked field by field when read; one that does not read is left as it is and the page says so with a `HUB-` reference.
- **Who sees the sent copy:** the Hub's owner only (rules `read` and `write` at `owner`), because it holds cost and margin figures; editors and other viewers see the report figures from Drive but not the saved copy, and Ask Claude tells them the sent copy is kept for the owner rather than saying it was never saved. The owner can widen this later with new rules. Removing a saved copy is an owner step outside the page (the artifact's data tools); the page has no delete.

**Consignment page (built 23 Dec 2026; live once the owner publishes the page).** A page tab after Buying, for purchasing's monthly report to each consignment vendor. It reads the [consignment month files](stock_balance_hourly_runbook.md#consignment-and-stock-issue-month-files). Units only: no price, cost or margin.

- **Until those files are switched on** the page says "Not ready yet", which is not an error. It fills in by itself after the first good night. When last night's files could not be made and no month is listed, it says so, and to tell the owner if it stays like this for two days: both copies of a final month's file may be lost, which no later night puts right (`consignment_publish_failed` in the [failure table](stock_balance_hourly_runbook.md#consignment-and-stock-issue-month-files)).
- **Month:** opens on the newest final month. A month still running is marked "still open", shows figures to the last day read and has no Export. Another month is read when it is picked.
- **Vendors:** one row per vendor with Sold, Returns, Stock issues, Late units and Total, which adds up across: Total = Sold - Returns + Stock issues + Late units. The file's own `sold` already has returns taken off, so the page puts them back to show both. Click a vendor to see its items; a late unit names the month it is from. Every column title sorts.
- **Export (final months only):** one Excel file per vendor, `<Vendor> Sales Report <Mon YYYY>.xlsx`, with SKU, Description, Description 2, Quantity and a Total row. Quantity is the Total on screen. The file never says how it is made up and never mentions stock issues; an item that comes to 0 is left out. These tables have no general Export to Excel button, so the on-screen split cannot be sent to a vendor by mistake.
- **Items to fix:** items with units but no clear vendor, with what is wrong and what to do in AutoCount. Their units are in no vendor's figures or file, and the top of the page says how many. In a final month they stay there; once fixed, they reach the vendor as late units. Units of an earlier month show that month under the figure. An item that left consignment after its vendor was told about it stays on the list every month: settle it once, with the vendor named there (the last one told about it).
- **No units this month:** names the vendors with no units at all. A vendor named on Items to fix is not among them.
- **Units to check by hand (closed line):** units sold before an item was consignment, items that changed vendor, and units taken out on stock adjustments. None is in a total.
- **"The consignment months cannot be shown":** the export's private record of the final months is lost or damaged (`consignment_record_failed` or `consignment_status_failed`), so it listed no month. It does not come right by itself: restore it as in the [failure table](stock_balance_hourly_runbook.md#consignment-and-stock-issue-month-files).
- **When one month cannot be shown:** "still syncing" means the file in Drive is not yet the one the manifest lists: press Reload in a few minutes. A damaged file, or one that does not add up to its own totals, is refused with a `HUB-CONS_` reference. No figures and no Export show in either case.
- **Ask Claude** reads the picked month through `get_view` (view name `consignment`). A long month is cut to its largest lines, and it says how many are not listed; the totals always cover everything.

**Buying page (live).** A page tab after Sales & margin, for buying questions. Its logic is `dashboards/sales_margin_desk/buying_tools.js`.

- **Controls:** Brand, Gender, Category and Style, each narrowing the next, then Sales channel (All channels, Esales, Shopify, Stores, Wholesale and other). Stock counts the places the picked channels sell from; with All channels, every place in the stock file. The file's pools overlap (a shop can be in its own pool, the retail network and the online pool), so units are added over the fewest pools that hold each place exactly once, and the notes name the places. When no set of pools can do that, the view stops with the reference `places_overlap` instead of a figure; fix `analysis.pools`. Wholesale and other sells from no stock pool, so with only it picked, stock now and the suggested order show n/a with the reason (never 0). Open PO units are company-wide.
- **Clear speed:** units sold / days in stock for each style, colour or size, with days out, sold-out day, lost demand, sell-through, stock now and on order. Sell-through counts all channels and every place for the items listed (the channel only decides which items are listed): units sold / (stock at go-live + goods received). Stock now leaves out places no picked channel sells from (wholesale), so with All channels it is lower than on Stock and POs; the note under the table names them.
- **Seasons and sizes:** units per season and size. FW = Aug to Jan, SS = Feb to Jul. AC1 (before go-live) and AC2 are never added together, and a gap month has no figure. Under it is the size split, labelled Suggestion; it always sums to 100.0%.
- **Stock and POs:** stock now and open PO units per size.
- **Order suggestion** (the view's old name was Forecast; Ask Claude's view name stays `buying_forecast`): an order **Suggestion** for a target season (default: the next season; up to four ahead) with a growth % (default 0, -100 to 1000).
  - **Answer first:** a card above the table says "Order N units for <season>" (or the target demand when the order cannot be worked out, with the reason), the sum in one line, and one bar per size with its target demand, stock now and units on order. It ends "The decision stays with the buyer." The table, inputs and assumptions below are unchanged.
  - **Base season:** the same half of the year 1 to 4 years back. It is AC2 when AC2 holds the whole season; else AC1 when all 6 months are held with no gap; else a running AC2 season with at least half its days. An AC2 base is scaled to a full season by days in stock (at least 7 days in stock, else by days held).
  - **The sum** (built 24 Dec 2026, live once published): target demand = base × (1 + growth). The order is worked out for **each colour of each style by itself, size by size**: its target demand less its own stock now and open PO units, never below 0. Every other figure is those added up, so the figures of all brands, a brand, a category and a style always agree, and extra stock of one brand, category, style, colour or size never covers another.
    - **Sizes:** the demand of a colour is shared over the sizes it is made in, as its style sold them in its last three complete seasons with sales (weights 3, 2, 1), else as they sold in the base season. The split shown per size is that size's part of the target demand.
    - **Whole units:** each colour rounds once, on its total, and the sizes with the largest part left over get the odd units.
    - **Stock below zero** comes off the open PO units of the same size and never adds to an order.
    - **A size can need an order although its stock looks enough:** that stock is of another style or colour. A note says how many units in stock or on order are more than their own style, colour and size is expected to sell.
    - **A colour no longer made** still counts: if it sold in the base season, it is ordered again, and the assumptions say so.
    - **One colour spelt two ways** in AutoCount is two colours here, so the stock of one spelling does not cover the other.
    - With no purchasing file, or no stock pool for the picked channels, the order shows n/a, never 0. Items with no size (one-size items) are in one "(no size)" row of their own, also when their colour has items with sizes: neither covers the other.
  - **What it shows:** every input (14 lines: target, items, channels, base, base sold, full-season base, growth, demand, split, stock, open PO, suggestion, base data age, data as of), its assumptions and notes. The figures follow the growth box as it is typed.
  - **By style:** the "Base by style" table shows the order of each style, the most to order first. It lists 30 styles, and the line under it says how many units the others come to.
  - **A 0 order:** a note gives the reason: stock now and open PO units already cover the target demand in every size of every style and colour, or what is still needed is only part of a unit in each and rounds to 0. It adds the smallest growth % at which anything would be ordered (left out when no growth up to 1000% reaches one).
  - **An AC1 base:** a note says it may read low, because AC1 may not cover every channel or location; compare it with the AC2 seasons on Seasons and sizes. With one channel picked, the base is still AC1's whole total.
  - **Copy as order draft:** gives the suggestion as tab-separated text headed "SUGGESTION (not an order)". Nothing is saved or sent.
- **Adjustment check:** a line at the top of each Buying view. It reads "Not switched on yet" until the stock export writes `zero_intervals_ex_adjust` ([Manual adjustments](stock_balance_hourly_runbook.md#manual-adjustments)), and the Hub then uses the stock balances as they are; it never fakes the field. Once the field is written, days in stock leave out stock takes and corrections out. **The 10% rule:** where those adjustments moved 10% or more of the units sold plus received for an item and stock pool, that row keeps the real balances and is flagged "check adjustments".
- **Ask Claude:** reads the Buying views through `get_view` and has two more tools: `stock_by_size` and `order_suggestion` (a target season and a growth %). The suggestion keeps its Suggestion label and lists its inputs and assumptions. A past target season is refused. There are no manual figures unless the viewer gives them, and then they are labelled.

**Ask Claude.** One chat (the shared engine `dashboards/shared/xb_ask.js`): one floating bubble on every page opens and closes one chat window right above it, over the dimmed page. Both sit at the right: the bubble just beside the page's column (1200px, or the width a page gives as `--xbt-page-w`), the window 88% of the column's width, or the full width on a phone. The bubble, the X, Esc or a click on the dimmed page closes it; a double click on the bubble counts once. The conversation and a question being typed stay from page to page and after closing; a browser reload empties them, because answers hold figures, which are never written to the browser, and the reload reads the figures again. Ask Claude why on a Needs attention item opens the same window with its question filled in, not sent; a question the viewer was typing stays, with the new one on the next line. An answer that failed or was cut short offers Try again. Every question uses one fixed model at High reasoning (Opus 5.6, set by the owner 23 Dec 2026), with no choice on the page; where the viewer's plan cannot use it, Claude's most capable model answers and the line under the answer says so. (Live since 23 Dec 2026. Built the same day and live with the Hub's next publish: on a very short screen the typing box, Send and the model line always stay in view; Tab goes round the window and its bubble; and snapshot mode, where Claude reads a snapshot of every view in place of the page's tools, stays on only when the snapshot got an answer.) Claude reads any view through `get_view` (Home, Trend and fees, Top sellers, Items and brands, Order drill-down, Stores, Data issues, Marketplace report, with whether a sent copy was saved and what changed since) with its own month, channel groups and platform, whatever is on screen, plus the buying tools (sales clear speed, sales by attribute, season history, open PO by size, size split; a size split is always labelled Suggestion). Every result names its period and source file. Orders, documents, marketplace order numbers and customers are never sent. Claude may draft messages for internal readers, such as the covering email for the Marketplace report; nothing is ever sent from the page, and no tool can send, save or change anything. Copy gives the answer as formatted text and plain text. Answers are not stored.

- **Changing the model (by hand, the page never looks for a newer one):**
  1. In `dashboards/shared/xb_ask.js`, change the line under "THE CHAT'S MODEL": the `label` (the name shown) and the `id` together, for example "Opus 5.6" and "claude-opus-5-6".
  2. Rebuild the Hub page and publish it. Until then the live Hub keeps the old model.
  3. Ask the live chat one question: the line under the answer must name the new model.
- **Claude's limits:** Claude refuses a whole question when one tool's description passes 1 KB or its form passes 4 KB. `tests/fixtures/fake_sample_limits.js` holds these limits, and `tests/test_xb_ask.py` fails when the shared chat passes one. The page's own tools are in the private source: check them with the same file before a publish.
- **"Claude could not answer just now. Reference: HUB-ASK_INVALID_RE...":** Claude refused the request itself. The page has already tried once more without its tools, from a snapshot of every view. The browser console (F12) shows Claude's reason, never the question or a figure. Pass the reason to whoever maintains the page; asking again does not help.

**Marketplace report set-up:** its links (`#report-<YYYY-MM>`), saved copies (`reports/<YYYY-MM>`) and Ask Claude view key (`monthly_report`) keep the old name, so nothing saved is lost; the page holds the `db` capability (rules: only the owner reads and writes, used for the sent copy) and the `downloads` capability (Download PDF). After the owner's first Save as the sent report, check that no one below owner can list the saved reports.

**Before the Hub replaces the desk (owner steps):** share `AC2 Sales Margin - finance (cost)` and `AC2 Stock Balance (daily)` with each new viewer, view only; then the owner's OK to publish the Hub over the desk's link.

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

`tests/test_sales_margin_build.py` (fake fixture, offline; runs in the Windows full-suite legs). It covers the three-item order, a credit note, a fee-only document with and without an earlier invoice, a free gift, mixed signs, the workbook layout and formulas, every Final/Provisional path, the re-read window, the store and sales files and the hard errors. Since the margin-by-channel change (18 Dec 2026) it also covers the settings guard (a view with no filter, a filtered view before the marketplace view, valid settings still loading: an outlet-only filter view, an overlay or the rest view before the marketplace view), the Shopify account rule at any location, the till outlet, first-match, document-type and location filters, deductions on all-zero products, late fees going to invoices and never to credit notes, a Shopify shipping line (a fee-coded line: not a sale, not in the store figures, other charges in the per-item file and in the location overlay), the unknown-fee stop on a Shopify document, a credit note whose only product is a zero-value return, and the boundary days (Shopee day 10, the Lazada re-save window and the 45-day accepted exception, a change exactly 3 days old, a missing last-modified time, Unicart+ status against error text and month, the Monday-Sunday store week, a fee-only document on its invoice's day, case-insensitive workbook order).

`tests/test_hub_brands.py`, `tests/test_hub_buying.py`, `tests/test_hub_words.py` and `tests/test_hub_report.py` cover the new design under Node on made-up data: every channel's brands and items against hand sums, the same-days comparison, the dates of Clear speed before, over and outside the data, one meaning per column title, and the report's versions (kept once, never replaced, what changed). `tests/test_hub_picks.py` fails when a filter with an All choice opens on anything else, the brand of the Buying page first. `tests/test_xb_look.py` presses the shared filter bar and column words in headless Chrome.

`tests/test_hub_consignment.py` runs the Consignment page's rules (`dashboards/hub/hub_consignment.js`) under Node on month files built by the real nightly builder from fake vendors, and reads the vendor's Excel file back: months final and open, not ready yet, a failed night, rows that add up, late units, items to fix, a damaged or changed file refused, no file for an open month, no word of stock issues or of another vendor in the file, and the chat's size limit.

`tests/test_sales_margin_data_checks.py` covers the Hub data checks: customer groups adding up to the split channel (an unmatched customer counted, never dropped), files unchanged in shape without the setting, bad group settings refused, the brand rule, the gzipped feed equal to the `.json`, the workbooks unchanged, `changed_since_final` shown without changing a figure, placeholder items and the no-fee credit-note flag.

`tests/test_sales_margin_item_days.py` covers the per-item, per-day file: finance only, row values in cents, the tie-out to the feed per month (marketplace) and per store view, a late fee in the same and the next month, part-cent costs, fee and discount lines never rows, credit notes and till returns, one row per day x channel x item, older files without category and brand, no document or customer field, byte-identical output, and other charges (a Shopify shipping line in `other_charges`, never in `fees`, checked by the tie-out).

`tests/test_sales_margin_desk_top_sellers.py` runs the Top sellers logic (`dashboards/sales_margin_desk/top_sellers.js`) under Node on fake data: totals against a Python sum of the rows, previous-period columns, presets, stock now on sellable locations only, weeks of cover, consignment and category fallback, unallocated amounts kept out of rows, the sparkline, refusing another schema, the edge cases (margin at zero sales, cover at zero units or stock, a previous period starting on the first data day), the chat gate (finance folder only; the not-loaded and failed-read lines), the chat snapshot (exact field sets; no document, customer, location or outlet field), the other tabs' snapshots over a fake margin feed (only the picked month, platform, search and brand; no order, document or marketplace order number on any tab, also over the real builder's feed), the chat rules for every tab word for word (rule 7 on drafting messages, rule 10 on snapshot text being data), and the drafting guard (draft and send requests in English, Chinese and Malay blocked, in either word order; plain margin questions, the known look-alikes and drafts without cost or margin let through; drafted answers with figures replaced, including a "WhatsApp to supplier:" text with no greeting; one case for each word-list entry), a real-builder run whose marketplace month totals tie to the feed, and margin after marketplace fees for every view with the marketplace in it, other charges shown apart (absent in older files reads as 0) and the chat snapshot's after-fee margin only with the marketplace. `tests/test_hub_metrics.py` also checks on the real builder's files that a Shopify shipping line leaves Home's Shopify + MG store fees at 0. Needs `node` on the path; it fails, never skips, without it.
