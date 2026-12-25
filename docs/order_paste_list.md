# Checked order list, ready to paste into AutoCount

Staff drop a supplier's confirmed order in a folder. The server PC checks every line against AutoCount's items and last prices and writes an Excel file: a summary, what to check first, and the lines under the column names that AutoCount's paste asks for. A person pastes and saves the order. Nothing here writes to AutoCount.

**Status:** set up, not live. Since 25 Dec 2026 the folders and settings are there and the task is installed, switched off. The paste itself was proved in the test book on that day: see [The paste step](#the-paste-step). Tax on overseas orders is not settled, and must be before staff start. For staff: [the one-page guide](order_paste_list_staff_guide.md).

## What it does

| Part | What |
| --- | --- |
| The task | `\XB\XB-OrderPasteList` runs [`scripts/order_paste_list.py`](../scripts/order_paste_list.py) every 10 minutes on the server PC |
| The order | An `.xlsx`, `.xlsm` or `.csv` file in `<orders folder>/<supplier>/`. The task never changes it |
| The items | The hourly stock balance export: `latest_manifest.json` and `stock_item_index.json.gz` ([data guide](autocount2-automation/AC2_DATA_GUIDE.md)). At most `max_age_minutes` old (180, 3 hours) |
| The last prices | `ac2_purchase_documents_latest.json.gz`, from the AR/AP export (`purchase_documents.enabled`, off today). Same age limit. Without it (`prices_folder` is `null`) every summary says PRICES WERE NOT COMPARED |
| The result | `<orders folder>/<supplier>/Checked/<file> - checked.xlsx` |

A file is checked once. It is checked again when the file or `paste_columns` changes, or when its result is deleted, damaged or without its sheet Summary. A result that a person changed is kept until then. A file that was refused, that waits for a fresh item list or that failed is tried again on every run. A file that fails never stops the others: it gets a result of its own that says NOT CHECKED.

## The rules

- **The layout is never guessed.** A supplier's folder has one or more layouts: the exact headings of the columns. Capitals and extra blanks make no difference. All the headings must stand in one row, in the first 40 rows, on exactly one sheet. Otherwise the file is refused, and the summary names the headings it looked for. It is also refused when that sheet is hidden, when the headings stand twice on it, or when another row on it has more than half of them: a second table with one heading spelled another way.
- **Nothing is left out without a word.** Each row of the sheet is a line, a total, or named under What was read, and so is each other sheet with rows and each column that is not used. "All lines are in the paste list" shows only when nothing that can be an order line was left unread: no sheet, except those in `not_order_sheets`, no row with a number below the headings, and no row above them with a number under both quantity and price. The other rows above the headings are named without an alarm. A row with a quantity but no code and no price is a line that is held, also below the total. Hidden rows count as lines and are named.
- **A number is used only when the cell says plainly that it is one.** A date, TRUE, a formula without a saved result (also one saved as empty), a number of 1,000,000,000 or more, and text such as 1.250 that can mean two things are held. In a CSV file parted by `;` or tabs, 1,250 is held too, and in any CSV file a row with more cells than the heading row.
- **A comma inside a number of a CSV file** (1,250 or 12,50 without quotes) makes two cells of it. When the file has unused columns at its end, the row can still fit. So a number behind the last used column holds its line, unless it is quantity x price, or every line has a number there and not all of them can come from such a comma. A real column of short whole numbers can be held too: drop an Excel file then.
- **An item is found by barcode or exact item code**, never by its name. The item code column counts only when the barcode cell is empty. A code that differs by a blank, a zero at the start or a capital is shown, not used.
- **Not in the paste list, with the reason:** not found (a new item), two items fit, item switched off, quantity not a whole number above zero, price not a number above zero, another currency, the same item twice in one order, no order number where the layout has that column.
- **A price rise** above `price_rise_percent` (5), or a fall above `price_fall_percent` (50, for a slipped decimal point), stays in the paste list, in yellow, and is shown under Check first. The last price is the one of the newest order, receipt or invoice in the same currency and the same unit, after discount. Several on one day: the lowest.
- **A price with more than 2 decimals** stays in the paste list too, in yellow, and is shown under Check first: AutoCount rounds it to 2, so its total can differ from the Summary's.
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
| `paste_tested_on` | `null` until the paste is proved and [the open points](#not-proved) are settled, then the day of the test (`2026-12-25`). While it is `null`, every summary warns |
| `paste_columns` | The columns of Ready to paste, each with a `heading` and a `field` or a fixed `text`. See [The paste columns](#the-paste-columns) |
| `suppliers` | One entry per folder: `folder`, `currency`, `overseas`, `tax_code` (empty for overseas; AutoCount's code for a local supplier) and `layouts` |

### The paste columns

AutoCount goes by the names of the columns. A wrong name is ignored **without a warning**: with `Unit Price` instead of `UnitPrice`, AutoCount fills in a price of its own. So `check-settings` and every run refuse any other heading, and say which column to correct.

| `field` | `heading`, spelled exactly like this |
| --- | --- |
| `item_code` | `ItemCode`, always the first column |
| `description` | `Description` |
| `unit` | `UOM` |
| `quantity` | `Qty` |
| `price` | `UnitPrice` |
| `tax_code` | `TaxCode` |

- Code, quantity and price are required. After `ItemCode` the order is free.
- **A column with a fixed `text`** (may be empty) needs one of AutoCount's other column names, each once: `PackageCode`, `PackageDetailItemCode`, `Desc2`, `UserUOM`, `BatchNo`, `ProjNo`, `DeptNo`, `FOCQty`, `Discount`, `SubTotal`, `TaxRate`, `SalesExemptionNo`, `DeliveryDate`, `EstimatedDeliveryDate`, `Transferable`, `AddToSubTotal`, `PrintOut`, `Location`, `Numbering`, `FurtherDescription`, `UDF_ISku`, `UDF_PostISku`, `UDF_Id`. Pasting a fixed text was not tried: try it in the test book first.
- **An empty tax cell does not mean "no tax".** It means "use the default": AutoCount fills in the supplier's default tax code, or its own. The Summary says so.

### Suppliers and layouts

A layout has a `name`, its `columns` (field to heading: `barcode` or `item_code` or both, `quantity`, `price`, and if the file has them `currency`, `order_no`, `description`), and if needed `totals` (`units` and `amount`, each with the `label` of the row and the `column` where the figure stands), `not_lines` (how a cell begins in a row that is never an order line, such as `FOB SGD`), `not_order_sheets` (the whole names of sheets that are never the order, such as `Read me`: they are named in the summary without the red line) and `rows_without_quantity`. Give `not_order_sheets` only names that always mean the same sheet, never `Sheet2`. A sheet with the order's headings is never passed over, also under such a name.

**A new supplier or layout:** add it to the settings, run `check-settings`, make the folder. Files that were refused before are checked by themselves on the next run. Compare the first result with an order that is already in AutoCount.

## When something is wrong

| The task prints | Meaning | Do |
| --- | --- | --- |
| `"waiting"` above 0 | The item list or price file is missing, damaged or too old | Check Google Drive for desktop on the server PC, then the hourly export's own alerts. The task catches up by itself |
| `"failed"` above 0 | A file or a result could not be read or written (Drive is still syncing, or someone has it open), or the check itself has a fault with this file | Nothing at first: it is tried again. If the result says NOT CHECKED YET, close the file or restart Google Drive. If it says that the check itself has a fault, report it with the file |
| `orders_folder_missing` | The order folder is not there | Check Google Drive for desktop, then the settings |
| `settings_paste_headings_invalid` | A heading in `paste_columns` is not AutoCount's, or `ItemCode` is not first | Do what `why` says beside it |
| `settings_...` | The settings file is not valid | Correct the key it names |
| `internal_error` | A bug | Report it with the time |

Exit codes: 0 done, 1 something waits or failed, 2 settings refused, 3 internal error. The task prints counts and codes, and for a wrong paste heading what to correct.

**Nobody is told by itself when the task does not run.** Staff notice that no result appears. Add the task to the daily health check when it goes live.

## The paste step

Tried on 25 Dec 2026 in the test book (AutoCount 2.2), with made-up quantities and prices. Every order was cancelled without saving. Both commands are on the **Edit** tab of the order window, not in the right-click menu: Copy As Spreadsheet and Paste Item Detail Only.

### Proved

| What | Result |
| --- | --- |
| The six names above, with the heading row | Works |
| Without the heading row, or `ItemCode` not first | Refused, nothing is added |
| A wrong name, such as `Unit Price` or `Tax Code` with a space | Taken without a warning, but the column is ignored: AutoCount fills in its own price |
| The other columns in another order, or an unknown extra column | Works: names count, not places. The unknown column is ignored |
| Codes with a zero at the start or a blank inside, units, quantities, descriptions | Arrive as pasted |
| Prices | Arrive as pasted, rounded to 2 decimals (101.125 became 101.13) |
| An empty tax cell | Local supplier with a default tax code: AutoCount filled that code in. Overseas test supplier: no code and no tax |
| A tax code in the cell | Used, also for an overseas supplier |
| Location and delivery date | Filled in by AutoCount |
| A second paste | Adds the lines again |
| 900 lines | All arrive, in about 12 seconds; the total is the same to the cent |
| Cancel | Asks whether to save, with **Yes** already selected |

### Not proved

- **Tax on an overseas order in the live book.** The test book has other tax defaults than the live book, so its result says nothing about the live one. This has to be settled before staff start. The settings take no tax code for an overseas supplier.
- **A copy out of the real Excel file.** The test put the lines on the clipboard as text. The owner test covers it; use an order with an item whose description holds a quote mark.
- **Saving.** Nothing was saved, so AutoCount's own checks at that moment were not seen.

## Live steps

Steps 1 to 4 were done on 25 Dec 2026. Each step is run through the Controller.

| Step | Do | Check | Undo |
| --- | --- | --- | --- |
| 1 | **The paste step** above | The column names are known | - |
| 2 | **The folders and settings:** make the order folder with one folder per supplier, shared only with people who may see purchase prices. Fill in the private settings file | `check-settings` prints `"ok":true` | Delete the empty folders |
| 3 | **The task, off:** make a pinned clone of the merge commit. Run `install_order_paste_list_task.ps1 -DryRun`, then without it | The task is there and Disabled | `Unregister-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-OrderPasteList'` |
| 4 | **One run by hand** with a confirmed order that is already in AutoCount | The result has the same items, quantities and prices as that order. A second run prints `"kept":1` | Delete the result |
| 5 | **Switch on,** once the tax of overseas orders is settled: move the task to a pinned clone with the check of the headings, set `paste_tested_on`, enable the task and add it to `known_tasks` of the daily health check | A dropped file has its result within 10 minutes | `Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-OrderPasteList'` |
| 6 | **Prices:** once the purchase price file is switched on, set `prices_folder` | The summary shows the time of AutoCount's prices | Set it back to `null` |

**Owner test, after step 5:** drop one confirmed order, open its result, paste it into a new purchase order in the test book, and compare the number of lines and the total.

The installer refuses a task that already exists; move it to a newer version with `scripts/xb_repoint_task_clone.ps1`.

## Tests

`python -m unittest tests.test_order_paste_list`: made-up suppliers, items and prices, temporary folders, the real Excel reader and writer. The installer runs only with `-DryRun`.
