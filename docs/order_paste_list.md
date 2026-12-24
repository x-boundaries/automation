# Checked order list, ready to paste into AutoCount

Staff drop a supplier's confirmed order in a folder. The server PC checks every line against AutoCount's items and last prices and writes an Excel file: a summary, what to check first, and the lines in the column order of AutoCount's purchase order screen. A person pastes and saves the order. Nothing here writes to AutoCount.

**Status:** built, not live. No task is installed and no folder is set up. How AutoCount's screen takes the paste is not proved yet: see [The paste step](#the-paste-step-still-to-be-proved). For staff: [the one-page guide](order_paste_list_staff_guide.md).

## What it does

| Part | What |
| --- | --- |
| The task | `\XB\XB-OrderPasteList` runs [`scripts/order_paste_list.py`](../scripts/order_paste_list.py) every 10 minutes on the server PC |
| The order | An `.xlsx`, `.xlsm` or `.csv` file in `<orders folder>/<supplier>/`. The task never changes it |
| The items | The hourly stock balance export: `latest_manifest.json` and `stock_item_index.json.gz` ([data guide](autocount2-automation/AC2_DATA_GUIDE.md)). At most `max_age_minutes` old (180, 3 hours) |
| The last prices | `ac2_purchase_documents_latest.json.gz`, from the AR/AP export (`purchase_documents.enabled`, off today). Same age limit. Without it (`prices_folder` is `null`) every summary says PRICES WERE NOT COMPARED |
| The result | `<orders folder>/<supplier>/Checked/<file> - checked.xlsx` |

A file is checked once. It is checked again when the file changes, or when its result is deleted, damaged or without its sheet Summary. A result that a person changed is kept until then. A file that was refused, that waits for a fresh item list or that failed is tried again on every run. A file that fails never stops the others: it gets a result of its own that says NOT CHECKED.

## The rules

- **The layout is never guessed.** A supplier's folder has one or more layouts: the exact headings of the columns. Capitals and extra blanks make no difference. All the headings must stand in one row, in the first 40 rows, on exactly one sheet. Otherwise the file is refused, and the summary names the headings it looked for. It is also refused when the headings stand twice on the sheet, or when that sheet is hidden.
- **Nothing is left out without a word.** Each row of the sheet is a line, a total, or named under What was read, and so is each other sheet with rows and each column that is not used. "All lines are in the paste list" shows only when no sheet and no row with a number was left unread. A row with a quantity but no code and no price is a line that is held, also below the total. Hidden rows count as lines and are named.
- **A number is used only when the cell says plainly that it is one.** A date, TRUE, a formula without a saved result, a number of 1,000,000,000 or more, and text such as 1.250 that can mean two things are held. In a CSV file parted by `;` or tabs, 1,250 is held too, and in any CSV file a row with more cells than the heading row.
- **An item is found by barcode or exact item code**, never by its name. The item code column counts only when the barcode cell is empty. A code that differs by a blank, a zero at the start or a capital is shown, not used.
- **Not in the paste list, with the reason:** not found (a new item), two items fit, item switched off, quantity not a whole number above zero, price not a number above zero, another currency, the same item twice in one order, no order number where the layout has that column.
- **A price rise** above `price_rise_percent` (5), or a fall above `price_fall_percent` (50, for a slipped decimal point), stays in the paste list, in yellow, and is shown under Check first. The last price is the one of the newest order, receipt or invoice in the same currency and the same unit, after discount. Several on one day: the lowest.
- **The unit is AutoCount's.** The job does not convert boxes or sets into pieces; every summary says so.
- **The total:** units and amount of the file against the supplier's own total, when the layout says where it stands. When no row has that label, a last row that holds only the sum of the quantities counts as the supplier's total.
- **Rows without a quantity** are shown as faults. For a price list with an order column, set `rows_without_quantity` to `not_ordered`: they are then only counted.
- **Text stays text.** Codes keep their blanks and zeros, and no cell can run as a formula.

## Settings

Copy [`config/order_paste_list.example.json`](../config/order_paste_list.example.json) to a private folder outside every repository. The real suppliers and headings live only there.

| Key | Value |
| --- | --- |
| `schema` | `xb.order_paste_list.settings.v1` |
| `orders_folder` | The Drive folder with one folder per supplier. It holds purchase prices: share it only with people who may see them |
| `stock_folder` | The Drive folder with the hourly AutoCount item list |
| `prices_folder` | The Drive folder with the purchase price file, or `null` while that file is off |
| `max_age_minutes` | `180`: how old both may be |
| `price_rise_percent` | `5`: a price above this rise is shown under Check first |
| `price_fall_percent` | `50`: the same for a fall |
| `paste_tested_on` | `null` until the paste is proved, then the day (`2026-12-31`). While it is `null`, every summary warns |
| `paste_columns` | The columns of Ready to paste, in the order of AutoCount's screen. Each has a `heading` and either a `field` (`item_code`, `description`, `unit`, `quantity`, `price`, `tax_code`) or a fixed `text` (may be empty). Code, quantity and price are required |
| `suppliers` | One entry per folder: `folder`, `currency`, `overseas`, `tax_code` (empty for overseas; AutoCount's code for a local supplier) and `layouts` |

A layout has a `name`, its `columns` (field to heading: `barcode` or `item_code` or both, `quantity`, `price`, and if the file has them `currency`, `order_no`, `description`), and if needed `totals` (`units` and `amount`, each with the `label` of the row and the `column` where the figure stands), `not_lines` (how a cell begins in a row that is never an order line, such as `FOB SGD`) and `rows_without_quantity`.

**A new supplier or layout:** add it to the settings, run `check-settings`, make the folder. Files that were refused before are checked by themselves on the next run. Compare the first result with an order that is already in AutoCount.

## When something is wrong

| The task prints | Meaning | Do |
| --- | --- | --- |
| `"waiting"` above 0 | The item list or price file is missing, damaged or too old | Check Google Drive for desktop on the server PC, then the hourly export's own alerts. The task catches up by itself |
| `"failed"` above 0 | A file or a result could not be read or written (Drive is still syncing, or someone has it open), or the check itself has a fault with this file | Nothing at first: it is tried again. If the result says NOT CHECKED YET, close the file or restart Google Drive. If it says that the check itself has a fault, report it with the file |
| `orders_folder_missing` | The order folder is not there | Check Google Drive for desktop, then the settings |
| `settings_...` | The settings file is not valid | Correct the key it names |
| `internal_error` | A bug | Report it with the time |

Exit codes: 0 done, 1 something waits or failed, 2 settings refused, 3 internal error. The task prints counts and codes only.

**Nobody is told by itself when the task does not run.** Staff notice that no result appears. Add the task to the daily health check when it goes live.

## The paste step, still to be proved

Not known today: which columns the purchase order screen takes, in which order, and what it fills in by itself. The order in the example settings is a placeholder, not a finding. On the AutoCount VM, **in the test book only**, signed in as a user who may make purchase orders:

1. Open an order that is already there. Right-click its lines and choose **Copy As Spreadsheet**. Paste into an empty Excel file. Write down every column and its order. Close the order without saving.
2. Make a new purchase order for an overseas test supplier. Paste three lines with made-up quantities and prices with **Paste Item Detail Only**: one code that starts with a zero, one with a blank inside, one price with decimals. Try it with and without the heading row.
3. Look at each line: is the code whole, are unit, quantity and price as pasted, did AutoCount replace the description or the price, which tax code and tax did it fill in when the tax cell was empty, is "price includes tax" ticked?
4. Paste about 900 lines and note how long it takes and whether every line arrives.
5. **Cancel without saving.** Report the column order and each answer, with no real price in the report.

Then set `paste_columns` and `paste_tested_on`. If AutoCount fills in a tax code where the cell is empty, finance names the code to use for overseas orders before staff start.

## Live steps

Nothing here has been run by the build. Each step is run through the Controller.

| Step | Do | Check | Undo |
| --- | --- | --- | --- |
| 1 | **The paste step** above | The column order is known | - |
| 2 | **The folders and settings:** make the order folder with one folder per supplier, shared only with people who may see purchase prices. Fill in the private settings file | `check-settings` prints `"ok":true` | Delete the empty folders |
| 3 | **The task, off:** make a pinned clone of the merge commit. Run `install_order_paste_list_task.ps1 -DryRun`, then without it | The task is there and Disabled | `Unregister-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-OrderPasteList'` |
| 4 | **One run by hand** with a confirmed order that is already in AutoCount | The result has the same items, quantities and prices as that order. A second run prints `"kept":1` | Delete the result |
| 5 | **Switch on:** enable the task and add it to `known_tasks` of the daily health check | A dropped file has its result within 10 minutes | `Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-OrderPasteList'` |
| 6 | **Prices:** once the purchase price file is switched on, set `prices_folder` | The summary shows the time of AutoCount's prices | Set it back to `null` |

**Owner test, after step 5:** drop one confirmed order, open its result, paste it into a new purchase order in the test book, and compare the total.

The installer refuses a task that already exists; move it to a newer version with `scripts/xb_repoint_task_clone.ps1`.

## Tests

`python -m unittest tests.test_order_paste_list`: made-up suppliers, items and prices, temporary folders, the real Excel reader and writer. The installer runs only with `-DryRun`.
