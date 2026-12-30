# Sales checks: AutoCount's Shopify sales against Shopify

AutoCount's Shopify sales are not right for every order: a refund can be taken off twice, and an item added by an exchange is not invoiced. Every night this job compares AutoCount with Shopify's own order records and writes one list of the orders that differ. **AutoCount's figure plus the list is Shopify's own net sale**, per order, item and day.

**Status:** built, not live. The live steps are [below](#live-steps). The Performance Hub reads the list as soon as its new page is published ([how](#in-the-performance-hub)). Until then nobody sees a different figure.

| | |
| --- | --- |
| **What starts it** | The task `\XB\Sales Checks` on the server PC, every day at 05:45: after AutoCount's nightly files (02:40), before the health check (07:30) |
| **Reads** | Shopify's order records, with a key that can only read orders; AutoCount's nightly files `latest_manifest.json`, `sales_order_lines.json.gz` and `sales_lines_<YYYY-MM>.csv` |
| **Writes** | `shopify_differences.json` in the finance folder; its own copy and `last_run_status.json` in its private work folder |
| **Never** | Writes to Shopify or AutoCount, sends an email, or reads a buyer's name, phone, email or address |
| **Who is told** | The [daily health check](daily_health_check.md#sales-checks): a failed run, an order nobody can explain, how many new orders there are to put right, and when the Performance Hub has had no good list for more than three days |

## What it compares

- **Shopify's figure:** the amount less GST of the product lines and the refund adjustments, on the day in Singapore on which each sale, exchange or refund happened. Shipping, tips, gift cards and test orders are left out. A refund adjustment is on no item, so it goes to the order's largest item of that day.
- **AutoCount's figure:** the net sale of its Shopify invoices and credit notes.
- **Days:** from the first day of AutoCount's file to the day before it was made (`checked_to`), so both sides are whole.
- **Rounding:** an order that is less than 10 cents off on every day is left out. One with money on no item is on the list also when each day adds up; two such documents that cancel out on one day are no difference. A document without an order number that sells nothing is none either. More than S$1.00 of rounding in one month stops the job.
- **An item without a code in Shopify** takes the only AutoCount item of the same order and day with the same units.
- **Cost:** AutoCount's cost of the item on the same order, else its newest cost on any order that is not from a marketplace, else none (`null`). The list counts the lines without a cost.

**Nothing is corrected twice.** The list is made new every night and remembers no correction: from the last good list it takes only since when an order stands on it. When finance puts an order right in AutoCount, or the order sync is changed, the order leaves the list or its lines change that same night. Each order carries AutoCount's own total, so a reader that still has last night's list can see that AutoCount has changed since, and leave that order alone.

### Line types

Shopify names nine types of line ([its list](https://shopify.dev/docs/api/admin-graphql/2026-10/enums/SaleLineType)):

| Type | In the net sale |
| --- | --- |
| `PRODUCT`, `ADJUSTMENT` | Yes |
| `GIFT_CARD` | No. The job keeps the line only to explain a difference |
| `SHIPPING`, `TIP` | No. Shopify's report has a figure of its own for each |
| `DUTY`, `FEE`, `ADDITIONAL_FEE`, `UNKNOWN`, and any new one | Not decided: the job stops with `shopify_unknown_line` |

**An old order does not stop the job.** Somebody can change an order of years ago, and then the job reads it again. A line of an undecided type from before AutoCount's first day (`data_from`) is on no day that is compared, so it is left out. The run says how many and of which type, on the screen and in the list (`counts.left_out_before_first_day`). From `data_from` on, such a line stops the job.

## Why an order is on the list

| `why` | What happened | What puts it right |
| --- | --- | --- |
| `refund_twice` | The order sync took the refund off the invoice and made a credit note as well | Take the adjustment line off the invoice |
| `replacement_not_invoiced` | An exchange added an item that AutoCount never invoiced | Invoice the new item |
| `credit_note_at_list_price` | The credit note gives back the price before the discount | Correct the credit note |
| `no_gst` | Shopify charged no GST, AutoCount took it out of the price | Correct the invoice |
| `gift_card` | A gift card was invoiced as a sale | Take it off the sales |
| `money_on_no_item` | The order's money adds up, but AutoCount has some of it on no item, for example a credit note without an item | When `to_put_right` is true: credit the item that came back. Else nothing |
| `credit_note_on_another_day` | Only the day differs | Nothing: the order adds up |
| `never_in_autocount` | AutoCount has no document of the order after two days | See why the order sync left it out |
| `not_in_autocount_yet` | It happened on the last day checked | Nothing yet |
| `no_order_number` | A document without a Shopify order number. The list takes it off, because the order itself stands on the list too | Put the number on the document |
| `not_in_shopify` | Shopify does not know the order number | Correct the number |
| `not_explained` | None of these | Look at the order; tell Claude |

An order can have several reasons, the largest cause first. The amounts never depend on the reason. `to_put_right` is false when the order adds up in the end or is too new to judge.

**New orders.** The health email points only at orders that are new. An order is new for seven days:

- after the night on which it came on the list, however old the order is, for example when somebody changes or removes an invoice of last month;
- after the night on which it went wrong on the list: before that it added up, or its reason was known;
- after its own last sale, refund or document.

An order that is put right in part is not new again. The first list has nothing to compare with, so there only the order's own last day counts. The same holds for a trial, and for the night after the job's own copy of the list was damaged.

## In the Performance Hub

Built 29 Dec 2026, live once the page is published. That happens only after the task has written its first good list. `dashboards/hub/hub_shopify.js` reads the list and adds its lines to AutoCount's per-item file before any figure is made, so every page has one Shopify figure: Home, Summary, Sales targets, Trend, Top sellers, Items and brands, Order lookup, Stores and Ask Claude. Each says up to which day Shopify is checked, or why its figures are AutoCount's.

- **AutoCount itself is not changed.** The cost of one unit is AutoCount's, but the total cost changes with the list: an item that came back takes its cost off, and one that AutoCount never invoiced adds it. So the margin changes too. An item without a cost says "No cost" and is counted under the table.
- **Rounding:** the Hub's figure can be some cents off Shopify's own, at most S$1.00 in a month. Data issues shows it as "Rounding left".
- **To be seen, not hidden:** Items and brands and the order card have the amount in a column of its own, "Shopify difference", with the reason. Data issues has the way from AutoCount's figure to Shopify's for the month, and the orders to correct. An order that never reached AutoCount is found in Order lookup by its Shopify number.
- **Still AutoCount's own:** the number of sales and the average basket on Stores, because they count invoices, the finance team's two workbooks, the weekly store workbook and the sales emails. Buying uses units of AutoCount only. The Sales targets page says so for the emails.
- **No list, a list that does not add up, or one made from AutoCount files more than three days old:** every page shows AutoCount's Shopify figures, exactly as before, and one line says so. A list that does not add up also has a `HUB-` reference.
- **Last night's list beside tonight's AutoCount files:** an order counts only when AutoCount's documents of it are still the ones the list was made from. An order that AutoCount changed since, that has a document after `checked_to`, or that has money on no item keeps AutoCount's figures until the next list, and the line says how many there are.
- **An order card in Order lookup** shows every document, also one of the morning on which the files were read. That day is not checked yet, so with such a document the card has AutoCount's figures only and says so.

A program of your own that reads the list has to keep the last three rules too.

## Commands

| Command | What it does |
| --- | --- |
| `python scripts/sales_checks_daily.py check-settings --config FILE` | Reads the settings and stops. No key is read and nothing is asked |
| `python scripts/sales_checks_daily.py trial --config FILE --to FOLDER` | Makes the list in a private folder of your own. The finance folder, the last good list and the status file stay as they are |
| `python scripts/sales_checks_daily.py run --config FILE` | One night, as the task does it |

The screen shows codes, days and counts, never an order number or an amount. The settings are described in [the example](../config/sales_checks.example.json). The two keys stay in `toolkit env` on the server PC; the settings have only their names.

| Code | Exit | What to do |
| --- | --- | --- |
| `done`, `tried`, `settings_ok` | 0 | Nothing |
| `settings_invalid` | 2 | Correct the key that is named |
| `internal_error` | 3 | A fault in the program: tell Claude |
| `key_missing` | 1 | Put the named key into `toolkit env` for the user of the task |
| `shopify_key_refused` | 1 | With `shopify_token_missing` behind it: a key in `toolkit env` is empty, too short, or was saved with a space or a line end; save it again. Else the app was removed, or its secret changed: put the new secret into `toolkit env` |
| `shopify_orders_refused` | 1 | The secret is right, so leave it. Shopify does not let the app read orders: do [step L2a](#live-steps) again |
| `shopify_rights_differ` | 1 | The app must have exactly `read_orders` and `read_all_orders`. Take any other right away, or add the missing one |
| `shopify_wrong_store` | 1 | The key or `store_gid` is of another store |
| `shopify_not_reached` | 1 | Nothing on the first night: the next run tries again. Then look at the internet connection and Shopify's status page |
| `shopify_cut_short` | 1 | Shopify's answer was not whole or not in the known shape. The word after it names the case. When it comes back, tell Claude |
| `shopify_unknown_line` | 1 | An order has a type of line (named on the screen) that nobody has decided on, for example a duty or a fee. Decide how it counts, then change the program. A line from before AutoCount's first day [does not stop the job](#line-types) |
| `does_not_add_up` | 1 | AutoCount plus the list is not Shopify's figure for the month that is named. Tell Claude |
| `autocount_missing`, `autocount_failed`, `autocount_old`, `autocount_incomplete` | 1 | See the health check's row of the nightly sales export. The files must be of last night, whole, and not older than those of the last list. In the first days of a month its sales lines may be missing, as long as the order lines of the same night have no sale in it either |
| `autocount_unreadable` | 1 | The nightly file has a shape this job does not know: the two programs are not of the same version |
| `list_not_copied` | 1 | The list is made, but the finance folder could not be written: Google Drive for desktop. The list from before was put back. The next run tries again |
| `run_in_progress` | 1 | Another run is still busy |
| `work_folder_error` | 1 | The work folder cannot be read or written |

**When a run fails, the last good list stays.** Every run also puts it back when the copy in the finance folder is damaged or gone. A copy that was cut short cannot be read as a list. When the list in the finance folder is more than three days old, or there has been none for more than three days, the health check says FAIL.

## The list

`shopify_differences.json` (schema `xb.shopify_differences.v1`) has order numbers, item codes, amounts and cost: it stays in the finance folder and the private work folder. Made-up example (`#<number>` stands for an order number):

```json
{"schema": "xb.shopify_differences.v1", "made_at": "2026-12-01T05:45:00", "autocount_as_of": "2026-12-01T02:40:11",
 "data_from": "2026-10-01", "checked_to": "2026-11-30", "basis": "...",
 "line_fields": ["day", "item_code", "units", "net_sale", "cost"],
 "orders": [{"order": "#<number>", "document": "", "why": ["refund_twice"], "to_put_right": true, "since": "2026-11-15",
             "autocount": [1, 5000], "autocount_documents": 2, "autocount_lines": [[40, "ZP001", 1, 5000]], "shopify": [1, 10000], "lines": [[40, "ZP001", 0, 5000, 0]]}],
 "months": {"2026-11": {"autocount": 5000, "shopify": 10000, "rounding_left": 0, "reasons": {"refund_twice": 5000}}},
 "counts": {"orders_compared": 1, "to_put_right": 1, "new_to_put_right": 0, "not_explained": 0, "new_not_explained": 0,
            "lines_without_cost": 0, "by_reason": {"refund_twice": 1}, "left_out_before_first_day": {}}}
```

| Field | What it is |
| --- | --- |
| `autocount_as_of` | The nightly read the list was made from (`as_of_local` in `latest_manifest.json`) |
| `orders[].order`, `document` | The Shopify order number; for a document without one, `order` is empty and `document` has AutoCount's number |
| `orders[].autocount`, `autocount_documents` | Units and net sale of the order's items in `sales_order_lines.json.gz`, and the number of its documents there, up to `checked_to` |
| `orders[].autocount_lines` | The same units and net sale for each day and item: `[day, item code, units, net sale]` |
| `orders[].shopify` | Units and net sale of the whole order in Shopify, up to `checked_to` |
| `orders[].since` | The night on which the order came on the list, or went wrong on it ([new orders](#why-an-order-is-on-the-list)). On the first list the order's own last day. With `why`, `lines` and `to_put_right` this is what an email to staff about a new exchange without an invoice needs: which order, which item, how many, and since when |
| `orders[].lines` | What to **add** to AutoCount: `day` counts from `data_from`; units, net sale and cost in cents are signed. `cost` is `null` when AutoCount never sold the item. `item_code` is empty when Shopify has none. It is `null` on a line that takes off money AutoCount has on no item, see below |
| `months` | Both totals of each month and the way between them. An order's amount stands under its first reason |
| `counts.left_out_before_first_day` | How many lines of an undecided [type](#line-types) were left out, by type. Empty when there were none |
| `counts.new_...` | [New orders](#why-an-order-is-on-the-list): `since`, or the last sale, refund or document, is not older than seven days |

**For a reader:** take a list only when its schema is known and it is at most three days old; a file that cannot be read counts as none. With AutoCount files of another night (`autocount_as_of`), use an order only when AutoCount's sale of it on each day and item, and its number of documents, up to `checked_to`, are still the ones in `autocount_lines` and `autocount_documents`, and it has no line on no item: the orders file does not have that money, so a change of it cannot be seen. Never add the lines beside a document of a day after `checked_to`. Add all lines of an order or none.

**Money on no item:** a correction can be a document with only an adjustment line, or a credit note without an item. AutoCount's per-item file then has the money under `unallocated`, by month and without a day. The list counts it on its order and takes it off with an `item_code` of `null`, so the order is not corrected twice. The line is there also with an amount of 0, when such documents cancel out on one day: it adds nothing, but a reader with AutoCount files of another night has to leave that order alone. An order is never on the list for such a line alone. A reader that shows part of a month, and so leaves `unallocated` out, leaves these lines out as well.

## Status file

`last_run_status.json` in the work folder has codes, days and counts only: `schema` (`xb.sales_checks.status.v1`), `finished_at`, `code`, `exit`, `list_of` (the day of AutoCount's files behind the list the Hub can read now; `null` when it has none), `no_list_since` (when it has none: the day of the last list it had, or of the first run; else `null`), `orders`, `to_put_right`, `new_to_put_right`, `not_explained`, `new_not_explained`, `lines_without_cost`. The counts are those of that list too, also after a failed run.

## Live steps

Nothing here is done by merging. Every step has its undo.

| Step | Do | Undo |
| --- | --- | --- |
| **L2: the key** (done 27 Dec 2026) | The app "XB Sales Check" of our own organisation, for this job only, in Shopify's Dev Dashboard. 1. Make it with the one right `read_orders`: the form for a new app refuses `read_all_orders`. 2. Add `read_all_orders` (orders older than 60 days) in a second version, and no other right. 3. Install it on the store. 4. Put its client ID and secret into `toolkit env` on the server PC as `XB_SHOPIFY_SALES_CHECK_CLIENT_ID` and `XB_SHOPIFY_SALES_CHECK_CLIENT_SECRET` | Uninstall and delete the app; remove the two names from `toolkit env` |
| **L2a: access to orders** (done 27 Dec 2026) | Shopify counts order records as protected customer data, so the two rights alone are not enough: it answers "This app is not approved to access the Order object". Dev Dashboard, the app, Settings, Access requests, Manage: ask for level 1 of protected customer data. Leave name, email, phone and address not selected. The same key works at once, without a new version or install | Take the access back on the same page. The job then stops with `shopify_orders_refused` |
| **L3: a trial** | Copy the example settings to a private folder outside every clone and fill them in. `check-settings` says `settings_ok`. Then `trial --to` a private folder. Hold the list against the private list of orders for finance, and `months` against Shopify's own sales report (net sales without shipping, less the gift cards). Look by hand at every order that is `not_explained` | Delete the trial folder and the settings |
| **L4: switch it on** | 1. Add the work folder to the backup. 2. `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_sales_checks_task.ps1 -PythonExe <python.exe> -UserId <PC\user> -ConfigPath <settings file> -DryRun` from a pinned clone, then again without `-DryRun`: the task is registered switched off. 3. `run` once by hand: `done`, and the finance folder has the list. 4. Switch the task on. 5. [Step HN2](daily_health_check.md#sales-checks) of the health check. The next morning: last result 0 and no problem row | 1. Remove the task: `Unregister-ScheduledTask -TaskPath '\XB\' -TaskName 'Sales Checks'`. Switched off only, it stays in the way of the installer. 2. In the health check's settings set `sales_checks` to `not_installed` and take `Sales Checks` out of `known_tasks`. 3. Delete `shopify_differences.json` from the finance folder. 4. Delete the work folder and take it out of the backup. To stop the job for a few days only, switch the task off and pause its row |

The health check's own step HN1 can go before L4: until HN2 it only knows the job as not installed.

## Tests

`python -m unittest tests.test_sales_checks_daily`: made-up orders only. The real command runs with the real Shopify client; only Shopify's answers are made up. `python -m unittest tests.test_hub_shopify`: the Hub on the files of the real nightly builder and the list of the real command. Shared parts: the Shopify client (`directlocal/xb_shopify_direct.py`) and the reader of AutoCount's nightly files (`scripts/marketplace_weekly.py`).
