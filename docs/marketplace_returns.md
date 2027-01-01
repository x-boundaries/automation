# Marketplace sales and returns: matching SiteGiant and the platforms' statements with AutoCount

`scripts/marketplace_match.py` does two separate checks:

| Check | What it reads | What it answers |
| --- | --- | --- |
| [Monthly sales from SiteGiant](#monthly-sales-from-sitegiant) | SiteGiant's payment reports and return list | What marketplace net sales really were, and why AutoCount differs |
| [Returns without a credit note](#returns-without-a-credit-note) | Shopee's and Lazada's own statements | Which refunds have no credit note |

**Status:** the monthly sales are run by hand, with [the weekly job](#the-weekly-job) since 29 Dec 2026. The returns check is built, not live. Both only find and list. There is no step that posts anything.

## Monthly sales from SiteGiant

AutoCount misses many marketplace returns, so its marketplace sales are too high. SiteGiant's payment reports have the right net sale per order. This check gives one figure per channel and month from SiteGiant, marks it [Provisional or Confirmed](#provisional-or-confirmed), names a reason for every order where AutoCount differs, and shows what changed in the two months before. Nobody has to type credit notes for it (owner decision, 23 December 2026).

It is offline and read only: it reads files you exported and writes into one new local folder.

### Run it each month

1. In SiteGiant, press **Sync Customer Return Order** on the marketplace return list first. Without it, later returns are missing.
   - The box takes at most 30 days at a time and goes by the day the return was made. Cover every day since the last run, in several syncs if needed.
2. Export these:
   - Shopee Payment Reconciliation V2, General Report, for the month you report **and for each of the two months before it**. Use the whole month, by order date. The month may still be running: then export it up to today, and it stays Provisional.
   - Lazada Payment Reconciliation V2, Detail Report, for the same three months.
   - Marketplace Order Return Management (customer returns): **the whole list, once, without a date filter**. SiteGiant's date filter goes by order date, so a filtered list misses later returns of earlier orders. Check that the file has as many returns as the tab.
3. Copy the nightly `sales_lines_<YYYY-MM>.csv` files, one for every month from the start date in the settings to the day they were made, all on the same day.
4. Run it (one line) with the same private settings file as the other check. It uses the start date, the GST rate, `return_days` (see [Provisional or Confirmed](#provisional-or-confirmed)), and Shopee's `refund_line_code` and `bundle_code`:

   ```powershell
   python scripts\marketplace_match.py --settings C:\private\marketplace_match.json --out C:\private\sales_2026-11 --previous C:\private\sales_2026-10 --month 2026-11 --autocount-read-on 2026-12-22 --sitegiant-payments C:\private\shopee_09.zip C:\private\shopee_10.zip C:\private\shopee_11.zip C:\private\lazada_09.zip C:\private\lazada_10.zip C:\private\lazada_11.zip --sitegiant-returns C:\private\returns_all.xlsx --sales-lines C:\private\sales_lines_2026-08.csv C:\private\sales_lines_2026-09.csv C:\private\sales_lines_2026-10.csv C:\private\sales_lines_2026-11.csv C:\private\sales_lines_2026-12.csv
   ```

   Add Shopee's own two files at the end when you have them: `--shopee-files C:\private\income.xlsx C:\private\balance.xlsx`. See [Shopee's own files](#shopees-own-files-an-extra-check).

   For the steps from finance's own total, add the slim copy of the order export: `--sitegiant-orders C:\private\orders-slim.csv`. See [From finance's two exports to our net sales](#from-finances-two-exports-to-our-net-sales).

   For the margin per item, add `--sales-feed C:\private\sales_margin_feed.json.gz --stock-receives C:\private\stock-receives-XB05-20261222.csv`. See [Margin per item](#margin-per-item).

5. When the screen says `still open: the Shopee coins the buyer used are not known`, give Shopee's own files, or look those few orders up, and run again. See [Shopee coins](#shopee-coins).

- **`--previous`** is the result folder of the last run. The very first time, give `--first-run` instead. Then the earlier months may be left out.
- **`--out`** must be a new folder each time, so that what was reported stays.
- **Always the last run that counts,** also when it was for the same month, as in the weekly job. Only that folder knows everything that was Confirmed, the coins, and which files were used. `Changed since the last run` then means since that run, and `Changed after Confirmed` still counts from the day a figure was Confirmed.
- **A try you throw away does not count.** Run it again with the `--previous` of that try, for example after you looked up coins.

The zip files can be used as downloaded. They and the results hold real orders, and the return list can hold remarks from customers: keep them in a private folder. The results hold no names, addresses or phone numbers.

### Shopee's own files, an extra check

SiteGiant is the source of the monthly figures, and no month needs Shopee's files to become Confirmed (owner decision, 24 December 2026). They are an extra check, because SiteGiant does not show every amount that Shopee takes back after the payout.

**One person saves these from Shopee each month** and puts them in the shared folder, the first two for the same days: [the five files of each month](marketplace_month_files.md). Copy them from there. Nobody needs a Shopee login for this check, and without new files the month runs as usual:

| File | Name as downloaded |
| --- | --- |
| Income released, with all its sheets | `Income.released.sg.<from>_<to>.xlsx` |
| My Balance transaction report | `my_balance_transaction_report.shopee.<from>_<to>.xlsx` |
| Income statement of the month, only for the last day | `monthly_report_<first day of the month>.pdf` |

- **From:** the day after the one in `checked against Shopee's own files up to <day>`. The very first time: the first day of the oldest month you report. Files may overlap: the same line in two files counts once.
- **To:** the last day of a month, or yesterday. The last day of the files does not count, because a file made on that day lacks what came later. **It counts when the month's PDF is given too** and has the same total as the balance report: then the next files start on the 1st. The PDF proves the order income of that day, not a deduction late on it, so save the files after the month is over. The balance report must cover that whole month.
- Give them with `--shopee-files`, in any order. Later runs remember what they showed through `--previous`, so only the newest files are needed.
- Keep them as downloaded in the private folder. They hold real orders.

**What the check does:**

- **Order by order:** each order counts in the month it was placed. Never compare a month's total of Shopee's files with a month here: Shopee's files go by the day the money moved.
- **It adds up:** for every order, the income file (`Income` and `Adjustment`) must equal the balance report to the cent. The report's own running balance and totals must add up too, so a missing line is found.
- **Money taken back that SiteGiant does not show:** Shopee's file is right (owner decision INT-AUT520-024). It counts as money given back in the month the order was placed. It does not hold the order, unless its amount is only an estimate (see below). The note of the order says `taken back by Shopee, not shown in SiteGiant`. Nobody has to ask Shopee.
  - **How much net sales come off:** Shopee takes back what it had paid out, which is the sale less its fees. So the same part of the sale comes off: half of the payout is half of the sale.
  - A refund can hold a few dollars more, for the parcel. They are left out when the rest is the price of some of the goods on the invoice in one way only. Otherwise they stay in, so the part can be a few dollars too large.
- **The same return on SiteGiant's list counts once.** SiteGiant's figure stays, and the deduction only confirms it. When Shopee took back more than that return, the rest counts too.
- **Money that Shopee gave back again** leaves the sale as it was.
- **A deduction means the same whichever file it comes from.** The income file alone gives an order the same net sale as both files. The balance report alone does so too, except where the [Shopee coins](#shopee-coins) are needed: only the income file has them, so those orders stay Provisional. The mark is the same too, with one exception: a closed return without a deduction needs both files to settle, because only the control total shows that no deduction is missing.
- **What the files do not say clearly is named and never guessed.** The order stays Provisional with `Shopee's own files do not show clearly what it took back after the payout`. That is only so for a kind of line nobody has seen yet, for two files of the same days that contradict each other about the sale (also with the same total: one deduction with two dates, or in two lines), and when Shopee took back less than the return on SiteGiant's list or the coins for that return are not known.
- **A deduction that was read always counts,** but its amount does not always tell how much of the sale it was. Then the order stays Provisional with `part of an order returned after the payout, valued by estimate`, until the check, with both files, has passed its return time. Then the amount itself is the answer: the same part of the sale comes off, and the note says that it is an estimate. Until then no run asks to read its month again for it.
- **A closed return settles** by its deduction. With several returns, only as many settle as there are deductions. The others wait until the check, with both files, has passed the return time of the order: then the sale stands.
- **The amount must fit the return.** Before the return time is over, a deduction settles a return on SiteGiant's list only when it is about what those goods cost. A smaller or larger one can be for something else, and the real one can still come, so the order stays open.
- **One deduction with two days counts once.** A newer file can have the day of a deduction that an earlier file had on another day. When no single file shows both, they count as one, and the order stays Provisional until one file covers both days. Shopee's handling fee with two dates holds nothing.
- **Late charges get a name:** a late affiliate commission, for example, is no unknown adjustment any more.
- **The coins** come from the income file. See [Shopee coins](#shopee-coins).

**What it says.** Under each Shopee month on the screen, and in the last column of `monthly_sales.csv`, there is one sentence: `checked against Shopee's own files up to <day>`, or `not checked against Shopee's own files: <reason>`.

- The month's mark does not depend on that sentence. A deduction that was read counts, also when the check is not done.
- A deduction on an order that was Confirmed before is a `Changed after Confirmed` line.

| Reason why the check is not done | What to do |
| --- | --- |
| `none were given`, `the income file is missing`, `the balance report is missing` | Give both files. When finance has not put them in the shared folder, there is nothing to do |
| `no income file covers <days>`, `no balance report covers <days>`, `no files cover <days>` | Ask finance for those days too |
| `no files cover <last day of a month>` | The PDF of that month was not given with the two files. Give all three together once more |
| `the monthly statement of <month> and the balance report have another total` | Ask for the three files again. [The check of the month](marketplace_month_files.md#part-3-the-check) names the day |
| `the program pdftotext is not on this computer`, `the total cannot be read` | Install Git for Windows, which brings the program, or leave the PDF out: then the check ends one day earlier |
| `they start on <day>, after the month began` | Give older files as well |
| `they end on <day>, before the month began` | Give newer files |
| `<file> is the same file as <file>` | Give each file once |
| `the income file and the balance report differ on <n> orders` | Ask finance to download both again. If they still differ, look at the named orders in Shopee. `shopee_own_files.csv` has both amounts |
| `unknown line`, `unknown adjustment`, unknown sheets or columns | Shopee has something new. Find out what it means, then add it in `scripts/marketplace_statements.py` |
| `the balance after each line does not add up`, `the lines do not add up to the report's own totals` | The file was changed or is not complete. Ask finance to download it again |

Vouchers that Shopee pays back to the shop and marketing packages belong to no order, so they are in no figure here.

### A month from the platforms' own files

SiteGiant's figures start in September 2026. August 2026 can come from Shopee's income file and Lazada's income report, order by order: sales, returns and fees. The cost stays AutoCount's, less the goods that came back into stock. **Status:** built, not switched on yet.

**One setting decides it**, in the private copy of `config/marketplace_match.example.json`. Without it nothing changes:

```json
"own_files": {"month": "2026-08", "Shopee": ["C:/private/own-files-2026-08/income_1.xlsx", "C:/private/own-files-2026-08/income_2.xlsx"], "Lazada": ["C:/private/own-files-2026-08/lazada_income_report.xlsx"]}
```

- **Which month an order is in:** the month it was placed, also when it was paid out later. An order that SiteGiant's months have stays there, so each order counts once and no other month moves.
- **A refund after the payout** comes off the month of the order, by the same rule as in SiteGiant's months. The order says so, and says when its amount is an estimate.
- **The day of a return** is the day of the refund, or of the payout that holds it. A fee that Shopee books weeks later, such as the return handling fee, never moves it.
- **Which item came back:** Lazada's report has the item on every line. Shopee's file has a row for each product with its price and its refund, but not our item code. The price tells the item: it is the invoice's price less 0, 5, 10 or 15 percent. For a refund after the payout, it is the only goods whose sale, less the fees, fits what Shopee took back. When items have the same price, the style number in the product's name tells them apart: it is the second part of the item's name in AutoCount (`BRAND_STYLE_NAME_GENDER_SIZE_COLOUR`). Two sizes or colours of one style at one price have the same number, so they stay not known. **When more than one item fits, or none, or many items at one price give too many ways to try, the order says that the item is not known**, and all of its cost stays.
- **An order that came back whole and that AutoCount never had** is on no item. The month lists it under `without_item` with its units and amount, and the Hub says below the total how much was sold and returned that way.
- **Which source a reader sees:** the month in `marketplace_net_sales.json` has a `source` with the name of its file. The Hub and the sales emails take the figures and that name from there. Nothing else decides it.
- **An order that only AutoCount has** counts from AutoCount, is named as not in the file, and keeps the month Provisional.
- **An item or a cost that is not known** is named as not known, never 0.
- **The checks of the payout and of the order export** are made with SiteGiant's reports. Data issues says that SiteGiant does not have this month.
- **The month is worked out again in every run** and is not in `reported.json`, so taking the setting away is the whole undo.

**The run stops, and writes nothing,** when a file is not there, does not hold the whole month, has a gap up to its last day (a refund could be missing), or has money in a column that no such month ever had. It also stops when the month is before `created_from`, or when SiteGiant's figures have it.

#### Switching it on (live steps)

1. Publish the Hub's page of this version, and update the scripts that the weekly job and the sales emails run. Older ones do not know `source`: they would call the month SiteGiant's.
2. Copy the files into one new private folder on this computer, for example `C:/private/own-files-2026-08`. Do not point the setting at the shared drive: a drive that is not there would stop every weekly run. Compare the copies with the originals by sha256.
3. Keep a copy of the settings file, then add `own_files` to it.
4. Run the weekly job with `--no-hub`. The screen must say `2026-08 Shopee: from Shopee's income file` and `2026-08 Lazada: from Lazada's income report`. In the file it wrote, every other month must equal the one on the Hub, apart from what the week itself changed.
5. Run it without `--no-hub`. On the Hub, open August 2026 under Sales & margin: the line under the total names the two files.

**Undo:** take `own_files` out of the settings and run the weekly job again. When there is no new set of files yet, `undo-hub-copy` puts back the Hub's file from before the last copy, which also takes back that week's figures. Take the setting out before going back to an older version of the scripts.

### Which item came back, from the platforms' own files

SiteGiant's return list does not always say which item came back: some Lazada returns are not on it, and it can name an item that is not on the invoice. The refund is then shared over all items of the order and the cost stays. The platforms' own files know it. **Status:** built, not switched on yet.

**One setting asks them**, in the private copy of `config/marketplace_match.example.json`. Without it nothing changes:

```json
"returned_items_folder": "G:/Shared drives/Fake drive/Marketplace"
```

It is the shared folder with the platforms' files: `Shopee` with the income files (`Income.released...xlsx`), and `Lazada` with the income reports (`Income` in the name, CSV or Excel). The run only reads them.

- **Every amount stays SiteGiant's.** Sales, refunds, fees and net sales of an order and a month do not move. Only which item carries the refund can change, and with it which item's cost leaves once the goods are back in stock.
- **Which orders are asked:** those of more than one item that came back in part.
- **When the file counts:** it must have the same sale and the same refund as SiteGiant, to the cent, and name items of the invoice. Lazada's report has the item on every line. Shopee's file is read by price and style number, [as for a month of its own](#a-month-from-the-platforms-own-files).
- **Else the order stays as SiteGiant has it** and counts as not known: the file does not reach it yet, does not have it, has another amount, fits more than one item, or has too many ways to try.
- **The screen says for each month and platform** how many orders were asked, how many the file named, how many of those are not as on SiteGiant's list, and how many are not known.
- **No run waits for these files.** One that cannot be read or is damaged, or a folder that is not there, is left out with a `CHECK` line, whatever is wrong with it. So is a single order whose amounts make no sense. The next run reads it again.
- **It is worked out again in every run** and is not in `reported.json`, so taking the setting away is the whole undo.

#### Switching it on (live steps)

1. Update the scripts that the weekly job runs. The Hub's page and the sales emails need no change.
2. Have a new set of SiteGiant's files ready. A set that a run has used is refused with `already_used`. A trial does not use it up, so one set is enough for all the runs below.
3. Run the weekly job with `--no-hub` before anything is changed. This trial is the one to compare with.
4. Keep a copy of the settings file, then add `returned_items_folder` to it.
5. Run it with `--no-hub` again. `screen.txt` in this trial has the lines `Items that came back, by the platforms' own files`. In the file it wrote, the net sales of every order and month must equal those of the first trial.
6. Run it without `--no-hub`.

**Undo:** take `returned_items_folder` out of the settings and run the weekly job again. When there is no new set of files yet, `undo-hub-copy` puts back the Hub's file from before the last copy, which also takes back that week's figures. Take the setting out before going back to an older version of the scripts: those stop at a setting they do not know.

### Shopee coins

Some old orders can only settle when it is known how many Shopee coins the buyer used. SiteGiant shows them on the order page, but not in any export. **Shopee's income file has what the buyer paid, so with [Shopee's own files](#shopees-own-files-an-extra-check) nobody looks them up.** Nothing is guessed: until the coins are known, the order stays Provisional.

Look them up by hand only without those files, or when the buyer paid more than the goods cost: then the file does not tell the coins either.

1. Open `sitegiant_orders.csv` and filter `Still open` on `Shopee coins`. It is a few orders a month.
2. Open each order in SiteGiant and read `Platform Coins`.
3. Write them into a CSV file with this first line, in the same private folder. Write 0 when the page shows none, and never a minus:

   ```text
   Shopee Order No,Platform Coins (SGD)
   2611FAKE000001,28.00
   2611FAKE000002,0
   ```

4. Run the same command again with a new `--out` folder and `--shopee-coins C:\private\coins.csv`. Keep the same `--previous`.

- **Later runs remember them** through `--previous`, so the next file needs only the new orders. A number that was typed wrong is corrected by giving that order again.
- **An order that is not in the file** is not known. It is never taken as 0.
- **Shopee's income file wins** over coins typed by hand, also over those of an earlier run. The screen names each order where the two differ: `<n> orders have other Shopee coins typed in than Shopee's own file shows. The file counts: ..`. Nothing needs to be done about it.

### Margin per item

SiteGiant has one line per order, and AutoCount has the items and their cost. With `--sales-feed` the run splits each order's money in SiteGiant over its items and adds it to `marketplace_net_sales.json`, as one more key, `sitegiant`. The Performance Hub works out the margin of every item, brand and category from it. No other figure or file changes.

**What it needs, beside the monthly files:**

| Option | File | What for |
| --- | --- | --- |
| `--sales-feed` | `sales_margin_feed.json.gz` of the nightly sales extract, in its finance folder. It must be from the same night as the `sales_lines` files | The cost of each item sold |
| `--stock-receives` | The goods received at the shop, read from AutoCount: a CSV file with the first line `document_number,date,item_code,quantity,return`. Its name ends with the day it was made, for example `stock-receives-XB05-20261222.csv` | Which returned goods are back. Without it, only goods with a credit note count as back |

- **Always the whole list of goods received, from 1 August 2026.** A part of it would leave out goods that are back.
- `return` is `yes` when the goods came in for a return, `exchange` or `no` when not. Only `yes` counts.
- Never put the reference of a document in that file: it can hold a customer's name.
- Both files have cost or stock figures, so they stay in the private folder.

**How an order is split:**

| Money | Goes to the items by |
| --- | --- |
| Shopee bundle | The items it covered, when one way of 0, 5, 10 or 15% per item gives its amount. Else by price, and the order is marked `open` |
| Other discounts | Price after the bundle. Money that the platform pays towards the sale is taken off them, so this can be a small plus |
| Refund | The item that [the platform's own file](#which-item-came-back-from-the-platforms-own-files) names, when that is switched on. Else the item on the return list, or the one with the credit note. When nobody knows which: all items by price, marked `item unknown`, and the cost stays |
| Platform commission, payment processing, voucher and free shipping fees | Net sale of the item, as the platforms charge it |
| Affiliate commission, corrections and small fees | Net sale of the item. This is our own choice |
| Shipping | Number of pieces. Return shipping goes to the returned item. This is our own choice |

Every part is a whole cent, and the parts always add up to the order in SiteGiant.

**When a returned item's cost comes out:** AutoCount has a credit note for it, or the same item was received for a return 7 days before to 60 days after the return. Each received piece counts for one order only, the oldest return first. Until then the cost stays, so the margin is never too high for goods that are lost. It stays too while SiteGiant still has the sale of what came back.

**Orders that are different.** Each has a note in the file:

| Order | What happens |
| --- | --- |
| SiteGiant's payout does not show a refund | The refund comes off, and its part of the percentage fees too. `not_in_payout` has the difference from SiteGiant's payout |
| SiteGiant shows a Shopee refund as an adjustment | The refund counts once: it comes off the sale, and out of the other charges. What the adjustment has on top, such as the handling fee, stays a charge. There is a note only when the amounts differ |
| More came back than SiteGiant's report shows | The item whose sale is still in SiteGiant keeps its sale and its cost, also when the goods are in stock again. Both go once SiteGiant takes the sale out. A Shopee refund counts for the goods that it pays for in full |
| SiteGiant never got the amounts | AutoCount's sale and fees are used. The payout is 0, and `not_in_payout` has all of it |
| An item was cancelled before delivery | It is left out, also its cost |
| Money without goods, such as a claim for a lost parcel | Listed without an item, under `no_goods` |
| It came back whole, and AutoCount never had it | Listed without an item, and in the month's `without_item`: the order, its units (nothing when the platform does not say them), and what was sold and went back |
| A sale without an invoice in AutoCount yet | One line with the item `NOT IN AUTOCOUNT YET` and no cost |

An order that still waits for its amounts, or that only AutoCount has, is not in the key. The Hub takes it from AutoCount until it is. A cancelled order is listed without items. **An item without a cost in AutoCount** has no cost here either, never 0.

**How old the list of goods received back is:** the key has its day as `stock_receives_read_on` (`null` without a list). `stock_receives_warning` has one sentence when the list is more than 7 days older than AutoCount's files, or when goods came back after its day and still wait. Else it is empty. The screen says it too. The figures are still written: the profit is then too low, never too high.

**Earlier months** stay in the key. `reported.json` keeps what SiteGiant showed for each order, and the cost and the goods received are read again each time. A month that was last read before the tool had this key comes in when it is read again.

**It writes nothing when the money does not add up:** an order, or a month more than 5 cents away from its net sales figure. See [When it stops](#when-it-stops).

### The payment reports line by line

Every run adds one more key to `marketplace_net_sales.json`: `payment_reports`. It has every money line of SiteGiant's two payment reports, per month, channel and order, and the steps from SiteGiant's payout to our net sales. It needs no option. The rest of the file stays as it is. **Status:** in the Performance Hub since 26 Dec 2026. Built 31 Dec 2026, live once published: the Hub no longer shows the steps, and Sales & margin, Checks, Data issues says [when the payout does not lead to our net sales](autocount2-automation/sales_margin_runbook.md#from-payout-to-margin).

**SiteGiant's lines are never corrected.** The totals of the columns are the totals of SiteGiant's own report to the cent. What we count in another way is a step of its own, with its reason and its orders.

All amounts are cents with GST. This example has made-up orders:

```json
"payment_reports": {
  "version": 1,
  "gst_percent": 9,
  "not_included": ["Shopee and Lazada ads", "campaign and marketing packages", "Lazada's programme fee", "vouchers that are repaid to the platform"],
  "months_missing": [],
  "order_columns": ["number", "day", "status", "payout", "fees", "affiliate", "shipping", "other", "unpaid_shipping", "sale", "difference", "net_sale", "why", "note", "amounts"],
  "months": [{
    "month": "2026-11",
    "platform": "Shopee",
    "read_on": "2027-01-31",
    "columns": [["Transaction Fee (SGD)", "fees", -1], ["Commission Fee (SGD)", "fees", -1], ["Shopee Payout Amount (SGD)", "payout", 0]],
    "without_amounts": ["AMS Commission Fee (SGD)"],
    "totals": [327, 1472, 14551],
    "steps": [
      {"step": "payout", "says": "Payout in SiteGiant's payment report", "cents": 14551, "orders": 2, "total": false},
      {"step": "fees", "says": "Commission, payment, service and programme fees", "cents": 1799, "orders": 2, "total": false},
      {"step": "affiliate", "says": "Affiliate commission", "cents": 0, "orders": 0, "total": false},
      {"step": "shipping", "says": "Shipping, less what the buyer and the platform paid", "cents": 0, "orders": 0, "total": false},
      {"step": "other", "says": "Adjustments, corrections and claims", "cents": 0, "orders": 0, "total": false},
      {"step": "sale", "says": "Sale in SiteGiant's payment report, after the refunds it shows", "cents": 16350, "orders": 2, "total": true},
      {"step": "difference", "says": "refund only on the return list", "cents": -5450, "orders": 1, "total": false},
      {"step": "net_sale", "says": "Our net sales with GST", "cents": 10900, "orders": 1, "total": true},
      {"step": "gst", "says": "GST", "cents": -900, "orders": null, "total": false},
      {"step": "net_sales", "says": "Net sales, as the month has them now", "cents": 10000, "orders": null, "total": true}
    ],
    "orders": [
      ["2611EXAMPLE001", "2026-11-10", "Completed", 9701, 1199, 0, 0, 0, 0, 10900, 0, 10900, "", "", [218, 981, 9701]],
      ["2611EXAMPLE002", "2026-11-12", "Completed", 4850, 600, 0, 0, 0, 0, 5450, -5450, 0, "refund only on the return list", "refund only on the return list -50.00", [109, 491, 4850]]
    ],
    "twice": []
  }]
}
```

| Name | What it is |
| --- | --- |
| `not_included` | Costs that SiteGiant does not have, so they are in no line. Whoever shows these figures must say so |
| `months_missing` | The months and channels that are in `months` of the file but have no lines here, each as `{"month": "2026-09", "platform": "Shopee"}`. **The page must say so for such a month,** for example "SiteGiant's lines of September 2026 are not here yet", and never show it as 0. How to bring them in: [below](#bringing-the-earlier-months-in) |
| `read_on` | No order of the month is from an older export than this day |
| `columns` | Each money column that has an amount: its name in SiteGiant, the step it belongs to, and what its amount does to the payout: 1 adds, -1 comes off (Shopee shows a charge as a plus), 0 nothing |
| `without_amounts` | The money columns of the report that are 0 for every order |
| `totals` | The total of each of `columns`, in the same order |
| `steps` | From the payout to our net sales, in this order. A step with `"total": true` is where the ones before it lead, the others are added up. `orders` is the number of orders behind a step |
| `orders` | Every order of the month in the report, also a cancelled one, by the names in `order_columns`. `amounts` has its amounts in the order of `columns`, as SiteGiant shows them |
| `twice` | The second row of an order that one report has twice, in the same way |

- **A column belongs to a step** or is one of these: `sale`, `refund` and `rebate` are parts of Lazada's sale (Shopee's report has only the refund and the rebate). `payout` is Shopee's payout; Lazada's report has no such column, and its payout is the total of all its lines. `information` is in no step, for example a voucher that Shopee paid for.
- **The orders behind a step** are the ones whose amount under the name of the step is not 0. For a `difference` the order's `why` is also the `says` of the step.
- **`twice`** as a step is there only when the report has an order twice. SiteGiant's totals count both rows, our net sales one.
- **`unpaid_shipping`** as a step is there only when a Shopee order shows the buyer's shipping and no payout has it. Either no sale is left, because the order was cancelled or refunded in full, or the amounts are not there yet: it is shipped, waits to be packed, or is completed and SiteGiant has not loaded them. It is in the shipping column.
- **`gst`** also has the rounding, a few cents at most: an order is a whole cent, the month is rounded from the exact amounts. The last step is the month's figure in the same file, with what changed after it was Confirmed.
- **`note`** says more about a difference, and what a Shopee adjustment is, as far as the tool knows. Its amounts are without GST unless it says so. An adjustment of Lazada has its own column, so its name says what it is.
- **The first row of an order that is there twice** is in `orders`, the second in `twice`.

**Why an order's net sale is not the sale in SiteGiant's report** (`why`):

| Reason | What it means |
| --- | --- |
| `refund only on the return list` | The refund came after the payout. The payment report still has the whole sale |
| `taken back by Shopee, not shown in SiteGiant` | Only [Shopee's own files](#shopees-own-files-an-extra-check) show it |
| `refund that SiteGiant has as an adjustment: ...` | It is out of the payout already, as an adjustment, so it is under `other` too. This is no money that SiteGiant does not know |
| `the order came back whole, and Lazada's report still holds a part of it` | Lazada takes a return back in steps |
| `no amounts in SiteGiant's report after the return time: ...` | SiteGiant never got the amounts, so AutoCount's net sale is used |

An order that waits for its amounts has a difference of 0 and counts as 0. An order that only AutoCount has is in no payment report, so it is not here.

**Affiliate commission that Shopee took later** is an adjustment in SiteGiant's report, so here it is under `other`. The [margin per item](#margin-per-item) counts it as affiliate commission. The total of the charges is the same.

**Earlier months** stay as the run that read them last found them. `reported.json` keeps them. A month that was last read before the tool had this key is in `months_missing` until it is read again, and a `CHECK` line says it after every run.

#### Bringing the earlier months in

**Needed once,** after the first run with this key, and before a page is built on it. A run reads only its month and the two before it, and the weekly job never reads an older one by itself. Example: the running month is December and September is missing.

1. Export the payment reports of September to December again, and **the return list last**.
2. Run by hand with `--month 2026-11`, the reports of September to November and the return list. `--previous` is the newest result: of the weekly job, the newest folder in `runs`.
3. Run by hand with `--month 2026-12`, the reports of October to December and the same return list. `--previous` is the result of step 2.
4. `months_missing` in the file of step 3 is empty, and there is no `CHECK` line about payment report lines. The figures and marks of the months are as they were, apart from what is really new.
5. When the weekly job is in use, give it that result with `start-from` and the same return list. With an older list it stops with `old_export`. Its next `run` needs a new set, and only that one brings the lines to the Hub.

When an older month is missing too, begin with the month two after it.

#### Going back to an older version of the tool

It refuses a `reported.json` with this key or with `finance_exports`, so it cannot go on from a run of this version. The chain goes on from the last run of the older version.

- **By hand:** give the result folder of that run as `--previous`.
- **The weekly job:** `start-from` alone does not work, because the job looks at its newest run first and stops with `last_run_damaged`. Nothing is damaged, so put no folder back from the backup. Do this instead:
  1. Switch the morning task off, when it is on, and move the work folder and the raw folder away. Do not delete them.
  2. `start-from` the last run of the older version: its folder in `runs` of the moved work folder, with the return list that run read. That list is in the moved raw folder, in the folder with the same name. When the run came in with `start-from` itself, it is the list that was given then.
  3. `run` with the newest set again. That version has not read it, so it is not used up. A set that is too old by now stops with `old_export`: pull a new one.
  4. When it stops with `hub_has_more`, a run in between Confirmed something. Copy `marketplace_net_sales.json` from the folder of step 2 over the Hub's file, and `run` again.

**It writes nothing when the money does not add up,** in an order or in a month. See [When it stops](#when-it-stops).

### From finance's two exports to our net sales

Finance looks at two exports of SiteGiant: the monthly order export and the marketplace return list. Neither total is our net sales. Every run adds the key `finance_exports` to `marketplace_net_sales.json`: per month and channel the total of the order export, then every step down to our net sales, each with its amount, its orders and a plain reason. The rest of the file stays as it is. **Status:** live in the Performance Hub since 26 Dec 2026 (since the update built on 31 Dec 2026 as a check on Data issues; [what it says](autocount2-automation/sales_margin_runbook.md#from-order-export-to-net-sales)).

**The order export is optional.** Give its slim copy with `--sitegiant-orders`:

- **Only the slim copy, `orders-slim.csv`, never SiteGiant's own file.** That one has buyers' names, phones and addresses. The slim copy has these 25 columns and no other, and the tool refuses a file with one more:
  `order_id`, `order_status`, `payment_status`, `payment_date`, `currency`, `marketplace`, `marketplace_order_id`, `order_creation_date`, `product_sku`, `isku`, `product_price`, `product_quantity`, `product_total`, `product_status`, `shipping_fee`, `total`, `coupon_amount`, `bundle_amount`, `discount_amount`, `voucher_amount`, `shipping_voucher_amount`, `tax_total`, `product_include_tax`, `other_adjustment_total`, `affiliate_commission_amount`.
  It uses `marketplace_order_id`, `marketplace`, `order_status`, `order_creation_date`, `total`, `product_status`, `product_total` and `currency`. The others may be left out.
- **In SiteGiant:** the order export with products, Shopee and Lazada, **all statuses, also Cancelled and Unpaid**, for the whole month by the day the order was made. Make the slim copy at once and delete the full file. An export without any cancelled order of a channel may have been made without them, so its step `cancelled` is "not known", with that reason.
- **An order number must look like one:** 14 characters for Shopee, starting with the day of its own row (year, month, day), and exactly 15 digits for Lazada. Else the file is refused, because a wrong copy can have a buyer's phone number in that column. Should Lazada ever use longer numbers, the message names the row and the rule has to change first.
- **SiteGiant repeats the order total on every item row,** in its own file and so in the slim copy. Adding up the `total` column counts an order with three items three times. The tool counts each order once.
- **A shop belongs to the channel in its name,** wherever "Shopee" or "Lazada" stands in it. Other shops are left out, and a name with both is refused.
- **Once per month is enough.** `reported.json` keeps what the tool used of it, so later runs have it without the file. It can also come later, for any month whose return list is kept. A newer export takes its place, but not one that lacks a part of the month.
- **The weekly job takes no order export.** Give it in a run by hand that goes on from the job's newest result, and give the job that result with `start-from`. From then on the job keeps it.

**Without it** the payment report gives the order totals. For Shopee they are the same. Lazada's payment report leaves out cancelled orders and cancelled items, so those two steps are not known then, and the total is without them.

All amounts are cents with GST. This example has made-up orders:

```json
"finance_exports": {
  "version": 1,
  "gst_percent": 9,
  "months_missing": [],
  "order_columns": ["number", "day", "status", "total", "net_sale", "parts"],
  "months": [{
    "month": "2026-11",
    "platform": "Lazada",
    "starts_from": "order export",
    "order_export": {"read": true, "why": "", "cents": 20450, "orders": 3, "first_day": "2026-11-01", "last_day": "2026-11-30"},
    "return_list": {
      "given_back": {"returns": 1, "rows": 2, "each_once": 4500, "column": 9000},
      "in_part": {"returns": 0, "rows": 0, "each_once": 0, "column": 0},
      "not_given_back": {"returns": 1, "rows": 1, "each_once": null, "column": null}
    },
    "steps": [
      {"step": "orders", "says": "Total of SiteGiant's order export", "cents": 20450, "orders": 3, "total": true, "unknown": ""},
      {"step": "returns", "says": "Given back on SiteGiant's return list, each return once", "cents": -4500, "orders": 1, "total": false, "unknown": ""},
      {"step": "cancelled", "says": "Cancelled orders", "cents": -5000, "orders": 1, "total": false, "unknown": ""},
      {"step": "co_fund", "says": "The part of a discount that Lazada pays us", "cents": 900, "orders": 1, "total": false, "unknown": ""},
      {"step": "more_taken", "says": "More taken back from us than the return list shows. Mostly what the platform's voucher or coins had paid. The files do not prove that for every order", "cents": -950, "orders": 1, "total": false, "unknown": ""},
      {"step": "net_sale", "says": "Our net sales with GST", "cents": 10900, "orders": 2, "total": true, "unknown": ""},
      {"step": "gst", "says": "GST", "cents": -900, "orders": null, "total": false, "unknown": ""},
      {"step": "net_sales", "says": "Net sales, as the month has them now", "cents": 10000, "orders": null, "total": true, "unknown": ""}
    ],
    "orders": [
      ["2611EXAMPLE001", "2026-11-01", "Completed", 10000, 5450, {"returns": -4500, "co_fund": 900, "more_taken": -950}],
      ["2611EXAMPLE002", "2026-11-12", "Cancelled", 5000, 0, {"cancelled": -5000}],
      ["2611EXAMPLE003", "2026-11-30", "Completed", 5450, 5450, {}]
    ]
  }]
}
```

| Name | What it is |
| --- | --- |
| `months_missing` | The months and channels of the file that have no steps, each with `month`, `platform` and `why`. **The page shows the reason,** never 0 |
| `starts_from` | `order export` or `payment report`: where the first step comes from |
| `order_export` | Whether it was used (`read`), and `why` not. Then its amounts are `null` |
| `return_list` | The returns of the month's orders: `given_back`, `in_part` (some items of the return were given back) and `not_given_back` (cancelled, refused, closed or undecided). `each_once` counts each return once. **`column` is what the list's refund column adds up to: too high,** because the list repeats the refund of the whole return on every item. `null`: a refund or a day on the list cannot be read |
| `steps` | From the first total to our net sales, in this order. A step with `"total": true` is where the ones before it lead, the others are added up. A step that no order has is left out. **`says` can differ from month to month,** so the page shows it as it is |
| `unknown` | Why there can be more than the step shows. When nothing of it is known, `cents` and `orders` are `null`. **The page then shows "not known" with this reason** |
| `orders` | Every order behind the steps, by the names in `order_columns`. `total` plus its `parts` is its `net_sale`. `parts` has the name of a step and the order's amount in it, and is empty when nothing differs |

| Step | What it is |
| --- | --- |
| `returns` | What buyers got back, by the return list |
| `only_on_list` | The same of an order that no other file has, so it is taken out again |
| `cancelled`, `lost` | Orders without a sale: cancelled, or a lost or damaged parcel |
| `shipping` | What the buyer paid for shipping |
| `cancelled_items` | Items cancelled inside an order that went on. The export's total still has them |
| `platform_voucher` | Shopee's own voucher, where the order total is without it |
| `rebate`, `co_fund` | What the platform pays towards a discount. It is our sale |
| `more_taken` | The platform took back more than the buyer got. What its voucher or coins had paid goes back too. The files do not prove this for every single order, so it has a limit: together with the refund it is never more than the price of the returned goods on AutoCount's invoice, plus the order's rebate. What is above that is `not_explained`. **That price is the one before our own bundle and voucher discount.** So on an order with a discount of ours, a second refund that is missing on the return list can stand here, up to the size of the discount. The price after it would be too low a limit: a discount can belong to one item only, and then a good order would look unexplained |
| `less_taken` | The list has the return, and the platform has not taken back all of it yet. A refund that the payment report shows is never in it |
| `in_part` | One return with items that were given back and items that were not. Every row has the refund of all of them, so the amount is from the payment report, with the same limit as `more_taken`. When nothing was taken back yet, `unknown` says of how many orders |
| `report_refund` | The payment report has a refund, and the list has no return that was given back |
| `shopee_took` | Only [Shopee's own files](#shopees-own-files-an-extra-check) show it |
| `never_loaded` | SiteGiant never got the amounts, so AutoCount's net sale is used |
| `no_amounts` | The amounts are still to come. The order counts as 0 until then |
| `not_in_report`, `not_in_export` | Only one of the two files has the order |
| `not_explained` | **No reason was found.** The page shows it as a line of its own, with its orders. Nothing is made to fit |

- **A refund that the payment report does not have yet, or not all of,** is valued by [our own rules](#how-old-orders-settle). `more_taken`, `less_taken` and `in_part` then say in `says` for how many of their orders the amount is our own value. The order's `why` in `payment_reports` names each of them.
- **The last three steps** are the ones of [the payment reports line by line](#the-payment-reports-line-by-line).
- **A month that does not add up to the cent is left out as a whole,** and so is one with a return whose refund is not clear. It is in `months_missing` with its reason, and the rest of the file is written as always.
- **Earlier months** stay as the run that read them last found them. A month that an older version read last is in `months_missing` until it is [read again](#bringing-the-earlier-months-in).

### What it writes

| File | What it holds |
| --- | --- |
| `net_sales.csv` | **The table for finance.** Net sales of every month reported so far, by channel, each Provisional or Confirmed. A change after Confirmed is a line of its own |
| `net_sales_by_day.csv` | The same per day |
| `changed_after_confirmed.csv` | Every order that changed after it was Confirmed: the Confirmed amount, the amount now and the change |
| `monthly_sales.csv` | One row per month and channel: SiteGiant's net sales, AutoCount's, the difference, the change since the last run, Provisional or Confirmed, and how far Shopee was checked against its own files |
| `why_different.csv` | The difference split by reason. The lines add up to it exactly |
| `sitegiant_orders.csv` | Every order: net sale on both sides, reason, returns, fees, affiliate commission, shipping and payout, Provisional or Confirmed, and what is still open |
| `not_final.csv` | What can still move, per month and channel: the number of orders, the amount, and whether it is `taken out` of the net sales figure, `still in` it or `not in it yet`. No line means that these exports show nothing open, as long as the screen shows no `CHECK` line and the exit code is 0. A buyer can still start a new return, so it does not mean that the month can never change |
| `shopee_own_files.csv` | Every Shopee order for which Shopee's own files show money taken back, or differ from each other: the amount, what it is, and what came off net sales for it |
| `late_changes.csv` | Every order whose net sale is not what the last run reported, and what changed |
| `marketplace_net_sales.json` | The same figures and marks for the Performance Hub: every page with Shopee and Lazada figures reads it. Copy it into the finance folder that the Hub reads; this tool does not copy it, [the weekly job](#the-weekly-job) does. It also says from and up to which day Shopee's own files were checked. It has [the payment reports line by line](#the-payment-reports-line-by-line), the steps [from finance's two exports](#from-finances-two-exports-to-our-net-sales), and with `--sales-feed` the [margin per item](#margin-per-item) too. It has order numbers and cost, so finance only |
| `reported.json` | What this run reported, what is Confirmed, the Shopee coins known so far, what Shopee's own files showed, each order's money in SiteGiant, every line of its payment reports, the days and refunds of the return list, what the tool used of the order export, and a checksum of each SiteGiant file that this run and the runs before it read, for the next run. Do not edit it |

The screen shows counts and dates only. Exit codes are the same as for the other check: 0 every order has a reason, 1 at least one has none, 2 stopped and nothing written.

### Provisional or Confirmed

Every order, day and month says one of the two (owner decision, 23 December 2026). A Provisional figure can still change.

An order is **Confirmed** when all of these hold:

- **Paid out:** the platform's report shows it as finished and with its amounts, or it was cancelled or lost and nothing is left of the sale. A finished Shopee order whose amounts never came settles by [its own rule](#how-old-orders-settle).
- **No open return:** no return of it is undecided, and nothing of it is in `not_final.csv`.
- **The usual return time is over:** more than `return_days` days have passed since the order, and the return list and the AutoCount files both reach past that day. How far the list goes is looked at for each channel by itself: the day of its newest return. A channel without any return on the list stays Provisional.
- **AutoCount agrees, or the difference has a reason.** `no reason found` and `not in SiteGiant's report` keep it Provisional.
- **Fresh files:** no payment report of an earlier run was given again, and the payment report with the order was exported after the usual return time was over. An old report beside a newer one of another month settles nothing. The tool reads the day of the export inside the workbook, so renaming or copying the file does not matter.

A **day** becomes Confirmed when none of its orders is open. A **month** becomes Confirmed when none of its orders is open and the month is over.

**An order can be open again** after it was Confirmed, for example when a new return is on its way. It keeps its Confirmed amount, and `sitegiant_orders.csv` says in `Still open` what is open. Until that is settled, its day and its month do not become Confirmed. A day or month that was Confirmed before stays so.

**Confirmed stays Confirmed.** The figure keeps its amount. When it changes later, the change is a line of its own, `Changed after Confirmed`, and the screen shows a `CHECK` line. Today's figure is the two lines added.

- **An order that turns up later** in a Confirmed day or month was not in that figure, so all of it is a change.
- **An order that is gone** from the report after it was Confirmed stays in the count of `net_sales.csv`, because its change is still shown. `monthly_sales.csv` counts only the orders of this run.
- **`--previous` carries this.** With `--first-run`, or the folder of an older run, the tool does not know what was Confirmed since.
- **Days and months:** each is rounded to the cent on its own, so the days can add up to a few cents more or less than the month.

**`return_days`** is the usual return time in days, one number in the settings. It was set from the returns on file: the days from the order to the start of its return, for every return where the money went back. The number covers all of them on Shopee and Lazada, plus a few days. Look at it again when many `Changed after Confirmed` lines appear. A larger number is safer and confirms later.

**A month can wait for a few orders for a long time**, for example for a closed Shopee return without Shopee's own files, or for a part return whose Shopee coins are not known. `Orders still open` in `net_sales.csv` shows how many orders the month waits for, and `sitegiant_orders.csv` shows which ones and why. When that is 0 and the month is over but still Provisional, a payment report of an earlier run was given again: the screen of that run has a `CHECK` line for it, and the Hub says that the month waits for a new export (`waits_for` in `marketplace_net_sales.json`). Export the reports of that month and the two before it again, and run that month. The tool never confirms an order because of its age alone, or because its amount is small.

**A month is read three times:** in its own run and in the two after it. When it still has open orders after that, every later run says so with a [`CHECK` line](#when-it-stops), until they are settled.

### How old orders settle

Nobody checks old orders by hand, and there is no cut-off by amount (owner decision INT-AUT520-012). Each kind settles by a rule that was tested on real orders. "The return time" is `return_days`. It counts only as far as the order's own payment report reaches: up to the day that report was exported.

| What is open | Rule | Then |
| --- | --- | --- |
| **Completed, no amounts** (Shopee) | The return time is over, the order has no return of any status on the list, the report has nothing else for it than the shipping the buyer paid and Shopee's own voucher (SiteGiant shows those before any payout), and AutoCount has the invoice without a credit note or a refund line | AutoCount's net sale counts, with a reason of its own. If SiteGiant shows the amounts later, the difference is a change after Confirmed. It can only miss Shopee's rebate |
| **Lazada's share of a refund** | Lazada has booked nothing for the order (`Transaction Date`) for longer than the return time, counted to the newest entry of any order in its reports, and no further than the day this order's report was exported | The share stays in net sales, because Lazada paid it and left it with us. If Lazada takes it back after all, that is a change after Confirmed. When the whole order came back and only that share is left, the share counts from then on |
| **Part return after the payout** (Shopee) | `our refund = buyer's refund x order total / (order total - Shopee's voucher - coins)`. The order total is after the seller's voucher and bundle discount, without shipping | The refund is no estimate any more. It needs the [Shopee coins](#shopee-coins). An adjustment beside it is taken as this refund only when it can be: at least our refund less the fees on that part of the sale. Mostly the handling fee of 4.47 is in it too, but not always. What it has on top of our refund and that fee keeps the order open, and so does any smaller one |
| **Unknown adjustment** (Shopee) | The return time is over, the order has no return on the list and no affiliate commission yet, and the amount is a whole percent, 1 to 20, plus GST of what the buyer paid (order total less Shopee's voucher and coins) | It is an affiliate commission that Shopee booked late: a fee, and the sale stands. It needs the coins too |

**What these rules do not settle.** The order stays Provisional, and `Still open` says why:

- **`return closed on the list`:** give [Shopee's own files](#shopees-own-files-an-extra-check) past the return time of the order. The screen names these orders, and `not_final.csv` has the amount.
- **`Shopee's own files do not show clearly what it took back`:** see [Shopee's own files](#shopees-own-files-an-extra-check) for when that is so. `shopee_own_files.csv` has the amount.
- **`the order has a platform rebate too`:** no part return of such an order has been seen yet, so nobody knows how Shopee shares the rebate.
- **`the buyer's refund does not fit what the buyer paid`:** the refund is 0 or more than the buyer paid. First check the coins, if you typed them.
- **`the payment report with this order was exported before the return time was over`:** export that month again and run again. For Lazada's share of a refund, the return time starts at the order's last entry.
- **`Lazada's reports do not reach the day its share is final: give its newest payment report too`:** exporting the order's own month again does not help, because its orders have no new entries. Export the Lazada report of the newest month again and give it as well. The file of the last run does not count, because the tool has read it before.
- **An adjustment that nobody can explain**, also beside a part return: give Shopee's own files, which name it, or look at the order in Shopee.

The tool asks for the coins only when they can settle the order.

None of these rules makes a credit note or suggests one.

### What the figures mean

- **Net sale:** product price less seller discounts and returns, plus what the platform pays towards a discount. Platform fees, affiliate commission and shipping are not in it. Without GST.
- **Month:** the order date decides, on both sides. A return or credit note counts in the month of its order. The platforms' own statements go by payout date, so their month totals differ.
- **Difference:** SiteGiant minus AutoCount. A minus means that AutoCount is too high.
- **Refunds after the payout:** Shopee's payment report does not show them. They come from the return list, and from [Shopee's own files](#shopees-own-files-an-extra-check) when they are given. When everything that was sold came back, the whole sale is taken off. For a part, [the rule](#how-old-orders-settle) turns what the buyer got back into our refund. Shopee's own income file does not show our refund either: there the fees we get back are already taken off.
- **Estimates:** without the coins, a part return is an **estimate**: the item's price on the AutoCount invoice after the order's discounts. An item that was cancelled and credited before delivery is left out of that sum. The real refund can differ, because Shopee gives a discount only to the items that qualify. `not_final.csv` shows how many orders and how much.
- **A credit note for a part return:** the rule was within a few cents on most orders it was tested on, but not on all. If AutoCount gets a credit note for another amount, the order ends as `no reason found` and a person must check it.
- **Returns on Lazada:** Lazada's payment report decides whether money went back, and how much. What only the return list has stays in net sales and is shown in `not_final.csv`. The price of the refund tells which goods it was for. When goods with the same price fit, the ones on the return list count.
- **Lazada's share of a refund:** Lazada pays a part of some vouchers, price cuts and LazCoins discounts. It takes back the item price first and its own part later. Until then that part is still in net sales, and it is in `not_final.csv`. When it never does, see [How old orders settle](#how-old-orders-settle).
- **Returns that are not decided:** see [What a return status means](#what-a-return-status-means). The sale stays in net sales, and the order is in `not_final.csv` until the return ends one way or the other. A closed one on Shopee counts as open too.
- **Sales still to come:** an order without amounts is in `not_final.csv` too, with its AutoCount amount. Without an invoice nobody knows the amount, so that cell is empty.
- **Refund shown before the seller voucher:** Shopee sometimes shows a refund at the price before the seller's voucher. When the voucher that is gone from the report explains it exactly, the refund is shown after the voucher, and the note says so. Net sales are the same either way.
- **Returned orders on Lazada:** Lazada's report takes a return back in steps. An order with status `Returned`, or with its whole item price taken back, is not a sale (Controller decision, 23 December 2026). What the report still holds of it is taken out of net sales and shown in `not_final.csv`. One exception: when only Lazada's own share is left and [that is final](#how-old-orders-settle), the share counts in net sales. The figure is the same before and after AutoCount has the credit note.
- **Rounding:** AutoCount rounds every line, so up to 0.03 per order counts as equal. The total of it is in the `equal` line.

### What a return status means

| Status on the return list | Platform | What it means for the sale |
| --- | --- | --- |
| `ACCEPTED` | Shopee | Given back |
| `REFUND_SUCCESS`, `REFUND_PENDING` | Lazada | Given back for the returned items, once the payment report shows it |
| `REQUEST_INITIATE`, `BUYER_RETURN_ITEM`, `SELLER_AGREE_RETURN`, `SELLER_AGREE_REFUND` | Lazada | Undecided: the buyer has only just asked, the return is on its way, or the refund has not started. The order stays Provisional. Given back once the payment report has taken back the price of those items |
| `SELLER_REJECT_RETURN`, `SELLER_REJECT_REFUND` | Lazada | Undecided in the same way: we said no, but the buyer can still change the request or dispute it |
| `REQUESTED`, `PROCESSING` | Shopee | Undecided, unless nothing is left of the sale: the buyer has asked, or the return is on its way |
| `JUDGING`, `SELLER_DISPUTE` | Shopee | Undecided in the same way: the return is disputed and Shopee still has to decide |
| `CANCELLED` | Shopee | The sale stands |
| `CLOSED` | Shopee | **Proves nothing.** Shopee took money back for a return that the list calls closed, and SiteGiant does not show it. The sale stays in net sales and the order stays Provisional, with all that is left of it in `not_final.csv`, until [Shopee's own files](#shopees-own-files-an-extra-check) go past its return time |
| `REFUND_REJECT`, `RETURN_REJECT`, `REQUEST_CANCEL` | Lazada | The sale stands, for that return only |

- **Shopee's payment report cannot decide alone.** It leaves out refunds after the payout, so a refund of 0 there proves nothing.
- **Several returns on one order** are looked at one by one. A rejected return does not cancel the next one.
- **Where the words come from:** the return flow charts in [Shopee's](https://open.shopee.com/developer-guide/227) and [Lazada's](https://open.lazada.com/apps/doc/doc?nodeId=45496&docId=121371) own developer guides, read on 29 December 2026. The table has every status in them. Lazada's [message service](https://open.lazada.com/apps/doc/doc?nodeId=29537&docId=120232) has more words, such as `RTM_INIT`. They are left out, because the return list has not shown them.
- **Any other status stops the run**, and so does a known one on the other platform.

### Reasons

| Reason | Meaning |
| --- | --- |
| `equal` | Same net sale on both sides, or cancelled on both |
| `return not booked` | Returned, and AutoCount has neither a credit note nor a refund line for it |
| `return booked as an expense line, not taken off sales` | The refund is on the invoice as a minus line under a fee code, so sales are still too high |
| `platform rebate not in AutoCount` | Shopee's rebate or Lazada's LazCoins rebate is part of the sale, and the plugin does not book it |
| `credit note, return not in SiteGiant's report yet` | AutoCount is ahead. SiteGiant's figure still has the sale, and drops once its report shows the return |
| `returned, not all taken back in SiteGiant's report yet: taken out of net sales` | Lazada only. The order came back, so it is not a sale. The note says how much the report still holds, and whether AutoCount has the credit note |
| `return started in SiteGiant's report, sale not taken back yet: still in net sales` | Lazada only. Small amounts are taken back, the item price is not. Look at the order in Lazada: its sale is probably about to drop |
| `more came back on the return list than SiteGiant's report shows: still in net sales` | Lazada only. The report has no refund for this return yet, or only one for other goods. The amount shown is still counted |
| `unknown adjustment in SiteGiant's report, counted as a charge: still in net sales` | Shopee only. The adjustment is not the return handling fee of 4.47. It may be a refund, so look at the order in Shopee. A late affiliate commission is [recognised](#how-old-orders-settle) and does not end here. An order with another reason keeps that one, and its note has the adjustment. When a return of the order is already taken out and the adjustment is large enough to be its refund, only what it has on top is in `not_final.csv` |
| `discounts missing on the AutoCount invoice` | Lazada only. The invoice lacks exactly the discounts of the order, so AutoCount is too high. The note has the amount |
| `cancelled or lost, invoice not credited` | No sale in SiteGiant, but the invoice still stands |
| `no amounts in SiteGiant's report yet` | The order is not finished, so its sale is missing from the figure until a later run |
| `no amounts in SiteGiant's report after the return time: AutoCount's net sale is used` | Shopee finished the order and SiteGiant never got its amounts. See [How old orders settle](#how-old-orders-settle) |
| `Lazada never took back its share of a refund: it stays in net sales` | AutoCount's credit note has the share already, but Lazada left it with us. See [How old orders settle](#how-old-orders-settle) |
| `no amounts in SiteGiant's report and no invoice yet` | The order is still open on both sides |
| `no invoice in AutoCount`, `credit note without an invoice` | One side is missing |
| `not in SiteGiant's report` | **Fails the run.** The export is not complete, or Lazada cancelled the order and its invoice was not credited |
| `no reason found` | **Fails the run.** No rule explains the difference. The note says what was tried. It also covers an order with several returns where one names an item that is not on the invoice: correct the item code, or look at the order on the platform |

An order with several causes is named after its return, and the note lists each part.

### When it stops

- **Unknown column, return status or channel:** SiteGiant changed the export. Find out what it holds, then add it in `scripts/marketplace_sitegiant.py`. For a return status, look it up in the [platform's own guide](#what-a-return-status-means) and look at a few orders that have it. A new Lazada fee name goes into `scripts/marketplace_statements.py`, which both checks use.
- **An amount that `was never seen there`:** a column that was always 0 now has money, or a charge became a credit. It changes the payout, so a person must find out what it is.
- **`the payment report has no order for <days>`:** more than 3 days in a row without an order. Export the whole month.
- **`the return list lacks <n> Shopee refunds of <month>`:** the payment report has refunds that the list does not. So the list is incomplete, and refunds after the payout, which only the list shows, are missing too. Press Sync and export the whole list again.
- **`no SiteGiant orders for <month>`:** the last run reported this month, so it must be read again.
- **In two files with different amounts:** an old and a new export of the same month were both given. Keep only the newest.
- **`is there twice with different amounts`:** one payment file has the order twice. Find out in SiteGiant which row is right.

- **`Total Refund Amount ... is not an amount in SGD`, or `a return has two different refunds`:** the rows of one Shopee return must all show the same refund. Find out in SiteGiant which is right.
- **A message about the coins file:** it names the row and what is wrong with it.
- **`the workbook does not say when it was exported`:** the file was made or saved by another program. Export it from SiteGiant again and give the file as downloaded.
- **`Transaction Date ... is not a date`:** Lazada's report writes its days in another way than before, so nobody can tell how old its last entry is.
- **`the margin feed was read on <day>`, or `the margin feed and its sales files do not have the same items`:** the feed and the `sales_lines` files are not of the same night. Copy both again.
- **A message about the list of goods received back:** it names the file, and the row when one is wrong. Read the list from AutoCount again. **`the day in its name is still to come`:** give the file the day it was made in its name.
- **`the items of ... do not add up`, or `the items of <month> are ... away from the month's net sales`:** a fault in the tool, not in the files. Nothing was written. Run without `--sales-feed` until it is found.
- **`SiteGiant's lines of <channel> order ... do not add up in <month>`, or `the orders of <month> are not the month's net sales`:** the lines of [a payment report](#the-payment-reports-line-by-line) do not lead to our net sales. A fault in the tool, not in the files. Nothing was written, and no option leaves this part out.

- **`<n> columns that are not on the list of the slim copy`:** the file given with `--sitegiant-orders` can hold customers' details. Nothing of it was used or shown. Take out every column that is not in [the list](#from-finances-two-exports-to-our-net-sales).
- **`<file> row <n>: <column> is not ...`:** a cell of the slim copy does not hold what its column says, for example because the cells moved by one. The message does not show the cell. Make the slim copy again.
- **`order ..<4 characters> is there with two different days, statuses or totals`:** two order exports of different days were given. Keep only the newest.

These `CHECK` lines on the screen do not stop the run:

- **`CHECK: <month> <channel>: <n> orders are not explained`:** their order total does not lead to our net sale by any known reason. The month's net sales do not depend on it. Look at the orders under `not_explained` in [the file](#from-finances-two-exports-to-our-net-sales).
- **`CHECK: <month> <channel>: no steps from finance's two exports, because ...`:** only these steps are missing. The figures of the month are right.
- **`CHECK: the order export of <month> <channel> has no order for <days>: the one of an earlier run counts`:** the new file is not the whole month. Export the whole month again.
- **`CHECK: the order export has orders of <month> <channel>, and no run with this tool read that month`:** [bring that month in](#bringing-the-earlier-months-in), and give its order export then.

- **`CHECK: the payment report lines of <months> are not in the file`:** an older version of the tool read those months last. The figures are right, only [the lines](#the-payment-reports-line-by-line) are missing. [Bring them in](#bringing-the-earlier-months-in).
- **`CHECK: <n> orders changed after Confirmed`:** see `changed_after_confirmed.csv`. Tell finance, because the Confirmed figure was already in use.
- **`CHECK: the month and <n> days changed after Confirmed`:** see the `Changed after Confirmed` lines in `net_sales.csv` and `net_sales_by_day.csv`, and tell finance too. It can appear without the line above. Example: an order came back before its month was Confirmed, and was sold after all.
- **`CHECK: <n> orders of <month> have a new return on the list, but this run does not read that month`:** a run reads only its month and the two before it, so the figure of that older month does not show the return. Export the payment reports of that month again first, and those of the two months before it when they were reported: files that an earlier run read confirm nothing. The first result folders kept only the files of the last run, so the tool cannot always warn you about the September 2026 reports. Always export them again before you run September again. Then run the older month again with `--month <month>`: give those new exports, the newest return list, and the newest result folder as `--previous`. Use the new folder as `--previous` in the next run.
- **`CHECK: <n> orders of <month> have a return that no longer counts on the list, but this run does not read that month`:** the return was given back when that month was last read, and is `CANCELLED`, `CLOSED` or not decided now. So the sale can stand again. Run that month again in the same way. Said only when every return of the order is still on the list: when one is not there at all, the list may not be the whole one.
- **`CHECK: <n> orders of <month> are still open, but this run does not read that month`:** no later run settles them by itself. The lines under it say what they wait for. When that can be over by now, run the older month again as in the line above, **and export the newest Lazada payment report again and give it too**: how long Lazada has booked nothing is counted to the newest entry in the reports given, and a report that an earlier run read confirms nothing. When a person must look first (an adjustment, the coins), do that first. A Provisional month stays so until then, and its figure is right for what is known.
  - **`A new run cannot settle it yet`** instead of `Run <month> again`: only closed Shopee returns and deductions that fit no goods are left, nothing about them has changed on the return list of this run, and Shopee's own files do not go past their return time yet. Do not run the month again for them. Give newer files with `--shopee-files`: the line changes to `Run <month> again` once they go far enough.
- **`CHECK: Shopee's own files show a deduction for <n> orders of <month>, but this run does not read that month`:** run that month again in the same way.
- **`CHECK: <n> returns on SiteGiant's list for which Shopee's own files show no deduction`:** the return is taken off net sales, because SiteGiant is the source, but Shopee took nothing back although the return time is over. Look at the order in Shopee: the sale may stand.
- **`CHECK: not used: <file> (...)`** under `Items that came back`, and in the weekly job **`CHECK: <files> could not be read, so some returned items can stand as SiteGiant has them`:** the figures are right, only [which item came back](#which-item-came-back-from-the-platforms-own-files) can be missing. When the same file is named again in the next run, download it again. An order can be named there too: its amounts in the file make no sense, and it stays as SiteGiant has it.
- **`CHECK: that is old`:** the channel's newest return on the list is more than 3 days older than the AutoCount files, or it has none. Press Sync and export the whole list again. If nothing newer appears, the channel had no newer return, and its latest orders stay Provisional until it has one.
- **`CHECK: ... the same file as in an earlier run`:** an old export was given again, so it cannot show a later change. Export that month again.
- **`CHECK: <n> orders are twice in one payment file and count once`:** the two rows are the same. If they were two real payments, the order's sale is too low: compare it with the order in SiteGiant.
- **`CHECK: <n> Lazada refunds in the payment report are not on the return list`:** the refunds are in the figure, because Lazada's report shows them. SiteGiant's list is known to miss some, but many of them mean that the export lacks its Lazada rows: press Sync and export the whole list again. An order is also named when it has returns on the list and the refund fits none of them. The screen names the orders by their last 4 characters, and their note says it too.

### The weekly job

`scripts/marketplace_weekly.py` does steps 3 and 4 above, and puts the result where the Performance Hub reads it, with one command. **Status:** started by hand; its first real run, on 29 Dec 2026, put the new file where the Hub reads it. There is no schedule yet: [the job by itself](#the-job-by-itself) starts it every morning, once that is switched on.

It begins when SiteGiant's files are there. How they arrive is the setting `route`. Only `folder` is built: somebody puts the set into a folder. It opens no page, signs in nowhere and sends nothing.

| Command | What it does |
| --- | --- |
| `check-settings --config FILE` | Reads the settings and stops |
| `check-files --config FILE` | Checks the set of files and stops |
| `run --config FILE` | Checks, matches, keeps the result and gives the Hub the new file |
| `run --config FILE --no-hub` | A trial. The result goes to `trials` in the work folder. The Hub and the next run are not touched, and the files can be used again |
| `start-from --config FILE --folder RESULT --returns LIST` | Goes on from the result folder of a run by hand. `LIST` is the return list that run read. Needed once, before the first run |
| `undo-hub-copy --config FILE` | Puts the Hub's file from before the last copy back, byte for byte |

- `--files FOLDER` takes a set from another folder than `incoming_folder`.
- `--month YYYY-MM` runs an older month: the set then has that month and the two before it. Without it, the newest month is the month of five days before the AutoCount files.
- The settings are a private copy of `config/marketplace_weekly.example.json`, which says what each one is.

**What a run does, in this order:**

1. Reads the last good run, and finishes a copy to the Hub that an earlier command could not.
2. Checks SiteGiant's set. It is used whole or not at all, and only once.
3. Copies last night's AutoCount files, the margin feed too, and checks each against the manifest of that night. In the first days of a month its sales lines may be missing, when the order lines of the same night have no sale in it either; the match gets `--no-sale-yet` for that. Then it copies the newest list of goods received back from `stock_receives_folder`.
4. Takes new files that somebody saved from Shopee, when there are any. The PDF of a month is taken together with the two files that end on its last day, also when those were read before. A PDF without such a pair is left alone. Without new files, or with one that cannot be read, the run goes on.
5. Runs the match with `--previous` on the last good run.
6. Makes sure that every Confirmed figure of the last run is still there at its amount.
7. Keeps the result. Only now it is the last good run.
8. Writes the Hub's file over in place, reads it back, and keeps the one before it.

A run that stops before step 7 leaves nothing behind, so the same files can be given again. When only step 8 fails, the next `run` copies the result, also when it is given the same files.

#### The set of files

The seven files as downloaded, with one more file, `pulled_files.json`, that says what each is. Put it there last: the set counts as complete once it is there. It is written by whoever pulled the files, from what the screen showed.

```json
{
  "schema": "xb.sitegiant.pulled_files.v1",
  "pulled_on": "2026-12-28",
  "files": [
    {"what": "Shopee payments", "month": "2026-12", "name": "shopee_12.zip", "on_screen": 120, "sha256": "<64 characters>"},
    {"what": "Lazada payments", "month": "2026-12", "name": "lazada_12.zip", "on_screen": 95, "sha256": "<64 characters>"},
    {"what": "returns", "name": "returns_all.xlsx", "on_screen": 60, "sha256": "<64 characters>"}
  ]
}
```

- The two payment reports are there for each of the three months, and the return list once. The example shows only one month.
- **`on_screen`** is the number of orders above the payment report, and the number on the tab of the return list.
- **`sha256`** in PowerShell: `(Get-FileHash shopee_12.zip).Hash.ToLower()`.
- **Empty the folder first,** `pulled_files.json` too. When the list of an earlier set is still there beside a new or changed file, the job stops with `list_missing`: the new files have no list yet.

**The order of the exports** is a rule for whoever pulls the files, a person or a script:

1. One whole set, and only then the next one. Two sets that are pulled at the same time are refused, the second as `old_export`.
2. In each set the six payment reports first, and **the return list last**. Then a run by hand on the same files can be given with `start-from`.

A set is refused, with the name of the report, when:

- a file is missing, half there, unreadable or empty, or holds another report or month than the list says;
- Shopee's report or the return list does not have exactly the rows of the screen. The return list counts returns, not items. Lazada's screen shows more than its file, because the file leaves cancelled orders out;
- the return list lacks a return that the last good run had, also when it has as many as before. Without a closed return the next run would Confirm that order at its full sale. Its status and items may change;
- Lazada's report has fewer rows than last time. When a person looked and it is right, give `--fewer-rows-ok`;
- a file was not exported on the day of `pulled_on`, or that day is more than `max_files_age_days` ago;
- a file was not exported after the newest file of the last good run. SiteGiant writes the time into each file, so two sets of one day are told apart. After a run by hand it is the time of its return list. So export one whole set, and only then the next one, with the return list last;
- an earlier run read one of the files.

#### The list of goods received back

Put each new list into `stock_receives_folder` as `stock-receives-<anything>-<YYYYMMDD>.csv`. The newest day in a name counts, and the job only reads there. What the list is: [Margin per item](#margin-per-item).

- **Always the whole list from 1 August 2026.** A list with fewer lines than last time is refused as `fewer_rows`. When a person looked and it is right, give `--fewer-rows-ok`.
- Without a new list the last one is used again. The run says its day, and so do the status file and the Hub's file. When it is too old there is a `CHECK` line: see [Margin per item](#margin-per-item).
- **Make a new list for every weekly run,** on the day SiteGiant's files are exported. Then nothing came back after it.
- A list whose day is still to come is refused as `receives_wrong_day`. It would count as the newest until that day.
- With `null` in the settings, only goods with a credit note count as back.

#### What it keeps

| In the work folder (private, in the backup) | What it is |
| --- | --- |
| `runs/<number>-<day>/` | One folder for each good run: the files of [What it writes](#what-it-writes), the screen of the match (`screen.txt`) and the facts of the run (`run.json`). Do not change, move or delete one: the next run needs the newest |
| `last_run_status.json` | How the last `run` ended: codes, days, counts and names of files only. `code` and `where` are of that run. The figures and the day of the list of goods received back are of the last good run, named in `good_run` |
| `last_stop.txt` | The words of the last stop. Private: they can hold the end of an order number |
| `hub_before/`, `hub_copy.json` | The Hub's file from before each copy, and how far the last copy came |
| `newest_run.json` | The name of the newest good run, so that a missing folder is noticed |
| `trials/` | Results of `--no-hub`. Can be deleted |

The raw folder has a copy of the files each run read, in a folder with the same name. **It has personal data:** Shopee's income file has buyers' user names, and the return list can have remarks from customers. So keep it private and out of the backup. [The job by itself](#what-it-deletes) deletes these copies after 90 days. No later run needs them.

#### What it says about Shopee's own files

One of these words is on the screen after a run or a trial (`Shopee's own files: <word>`), and after a run in `last_run_status.json` as `shopee_note`. None of them stops a run.

| Word | What it means | What to do |
| --- | --- | --- |
| `used` | New files were there, and the check with them is done. `shopee_checked_to` is the day it goes up to | Nothing |
| `no_new_file` | The folder has no file that no run has used yet, or the new ones do not have [the names as downloaded](#shopees-own-files-an-extra-check) | Nothing. When finance did save new ones, look at their names |
| `no_folder` | The setting `shopee_folder` is `null`, or that folder cannot be opened | Nothing when no folder is set. Else look at the path and the drive |
| `file_not_readable` | At least one new file was left out: open elsewhere, still synchronising, damaged, or with a sheet or column nobody has seen. The others were read | Usually nothing: the next run tries it again. When it stays, open the files. One that is damaged: ask finance to download it again. One that opens and has **a sheet or an amount column that was not there before**: a new download does not help. A builder must add it to `scripts/marketplace_statements.py`, once it is known what it means |
| `check_not_done` | The new files were read, but the check could not be finished. What Shopee took back in them counts all the same, or holds its order | Read the reason: it is under each Shopee month in `screen.txt` in the folder of the run, and [this table](#shopees-own-files-an-extra-check) says what to do about it. The next run reads these files again, beside newer ones |

#### When it does not finish

The screen has one plain sentence and a code. Exit code 0 is done, 1 not done, 2 the settings, 3 a fault in the program. With exit code 1 the Hub's file is as it was, with two exceptions: the screen says `The result of the run before reached the Hub`, or the code is `hub_restore_failed`.

| Code | What to do |
| --- | --- |
| `no_files`, `receipt_invalid`, `set_incomplete`, `file_...`, `wrong_report`, `wrong_month`, `empty_report`, `rows_differ`, `fewer_rows`, `old_export`, `already_used` | Export again and put a new set there |
| `list_missing` | The files are there without `pulled_files.json`. Put it there under exactly that name. Windows can hide a second ending, as in `pulled_files.json.txt`. Or the list is still the one of an earlier set, and another or a changed file is beside it: empty the folder, then put the whole new set there with its own list |
| `incoming_missing` | The path of `incoming_folder` is wrong, or the folder or its drive is gone |
| `fewer_rows: stock receives` | Read the whole list of goods received from AutoCount again, from 1 August 2026 |
| `receives_missing` | Put the list of goods received back into its folder, with its day in the name |
| `receives_wrong_day` | Give that list the day it was made in its name, as in `-20261228.csv`. The screen has its whole name, the email only the end of it |
| `returns_missing` | `last_stop.txt` has the ends of the order and return numbers. Export the whole list again, every page of it. When a return is really gone from SiteGiant, find out what became of that order, make a run by hand, and give it with `start-from`. It says how many returns of the last run are not on the list. No option skips this check |
| `wrong_returns` | Give `start-from` the return list that the run by hand read, unchanged |
| `old_export: returns` after `start-from` | That run by hand is older than the last good run: its return list was exported before the newest file of that run. Nothing was changed. Give a newer run by hand, or none. A run by hand on the same files as the last good run is taken when their return list was exported last |
| `autocount_...` | Usually nothing: the next night brings new files. When it stays, look at the nightly sales extract |
| `no_new_files` | Nothing is wrong. Only the job by itself says it: no new set is in the folder |
| `match_stopped` | Read `last_stop.txt`, then [When it stops](#when-it-stops) |
| `no_chain` | Give the newest run by hand with `start-from` |
| `last_run_damaged` | After going back to an older version of the tool: [see there](#going-back-to-an-older-version-of-the-tool). Else the folder of the named run is damaged or missing. Put it back from the backup. Do not go on from an older one: it does not know what was Confirmed since |
| `confirmed_lost` | Do not work around it. A figure that was Confirmed would have changed without a word. Find out why first |
| `hub_missing` | The shared drive is not there or the path is wrong. The job never makes a new file there |
| `hub_has_more` | Somebody put a newer file on the Hub by hand. Give the folder of that run with `start-from`, then run with a new set |
| `hub_unreadable`, `hub_copy_failed`, `hub_restore_failed` | Run again with the same files. When it stays, look at the file at that place. After `hub_restore_failed` it can be half written: the Hub refuses such a file, and the good one from before is in `hub_before` |
| `hub_changed_since` | Nothing was undone. The copies in `hub_before` can be put there by hand |

`CHECK` lines after a good run: a figure `changed after it was Confirmed` is said once, in the first run that shows it, and again only when it changes again. `the payment report lines of <months> are not in the file` is said after every run until [they are brought in](#bringing-the-earlier-months-in). `<month> can settle now` means: export the reports of that month and the two before it, and `run --month` for it.

- **The files of one visit serve one run.** An older month needs its own exports, also of the months both runs read, and of the return list.
- **Coins typed by hand** are not an input of this job. Give them to a run by hand and `start-from` its result. Shopee's own files make them unnecessary.

#### Switching it on (live steps)

| Step | Do | Undo |
| --- | --- | --- |
| A1 | Clone the merged commit into a folder of its own. Copy the example settings to a private folder and fill them in. `check-settings` says `settings_ok` | Delete both |
| A2 | `start-from` the newest run by hand, the one whose file is on the Hub, with its return list. Pull a new set of files: the ones that run read are used up. `check-files`, then `run --no-hub`. Run the match by hand on the same set and the same AutoCount files, with the same `--previous`. Each month's SiteGiant figure and mark must be the same in both | Delete the work folder and the raw folder |
| A3 | `run` with the same set. Open the Hub, Where these figures come from: the row Sales on Shopee and Lazada has the new day, and the figures of the month are the new ones | `undo-hub-copy`, then open the Hub again |

### The job by itself

`scripts/marketplace_daily.py` starts every morning at 06:15 on the server PC, as the task `\XB\Marketplace Net Sales`. On most mornings no visit is due and it ends at once. **Status:** built, not live. It uses the same settings file, with its `email` block.

**A visit is due** on Mondays, on the 2nd, and on the 38th day after a month ended, when that month can become Confirmed. It stays due until a new set of files was used, so the next morning makes up for a failure or a PC that was off.

**What it does then:** it runs [the weekly job](#the-weekly-job) on the set in `incoming_folder`. **It does not fetch the files.** Until the step that fetches them is built, somebody puts a set there, and a new [list of goods received back](#the-list-of-goods-received-back) with it. A morning with an empty folder, or with nothing but a set that was used before, is no failure: the code is `no_new_files`, nobody is emailed, and the visit stays due. A new or changed file beside the list of a used set is a failure, `list_missing`: [empty the folder first](#the-set-of-files).

**When to export:** on the day of the visit, or at most three days before it (`max_files_age_days`). A set that waits longer for the next visit is refused as `old_export`.

**When only the Hub was behind** (`hub_caught_up`), the day of the run that made the result counts as the visit, not the morning that copied it. A visit that was due after that run stays due.

| Command | What it does |
| --- | --- |
| `check-settings --config FILE` | Reads the settings, the `email` block too, and stops |
| `run --config FILE` | One morning. By hand it does the same as the task |
| `send-test --config FILE` | Sends one made-up email of each kind, with `Test, Nothing to Do` in the subject |

#### Its emails

It sends nothing when all is well. The subject begins with `[ Marketplace Net Sales ]`.

| Subject | When | What to do |
| --- | --- | --- |
| Confirmed Figure Changed | A good run changed a figure that was Confirmed. Once for each run | Tell finance |
| Many More Orders Without a Reason | At least 5 more orders than in the run before differ from AutoCount for no known reason. A SiteGiant report made with a filter on looks like this, and still ends as done | Export the reports again with no filter on. When there was none, a person looks at the orders |
| SiteGiant Files Not Used | The set was refused on two mornings | Put a new set there |
| List of Goods Received Not Used | The list of goods received back was missing or refused on two mornings | Read the whole list from AutoCount again and put it into [its folder](#the-list-of-goods-received-back) |
| Job Stopped | It failed on two mornings for another reason | See [When it does not finish](#when-it-does-not-finish) |
| SiteGiant Needs You to Sign in Again | Not yet. It is for the step that will fetch the files by itself | Sign in |

- **A failure is told once,** on its second morning, because most are over by then. When the job then fails with another code, that one gets its own email, once, on its own second morning. After a good run the next failure is a new one.
- **No email about AutoCount's files** (`autocount_...`): the nightly extract sends its own. The health check shows the failed run.
- **An email that n8n did not take** is kept and sent the next morning. One that n8n refuses does not hold back the others. When the PC stops right after one was sent, it can come twice.
- **When n8n answers later than `timeout_seconds`,** the job takes the email as not sent, although it was. The same email then comes every morning, and the health check shows `alert_send_failed`. Set `timeout_seconds` higher, at most 60.
- **A run started by hand counts too:** the next morning tells what it changed. What was there before the first morning is not told.
- **The jump is not told** after a run by hand that was given with `start-from`, because that run has no such number to compare with.
- **`<month> can settle now` gets no email.** It is on the screen and in `last_run_status.json`. The step that will fetch the files by itself will fetch that month too.

#### What it deletes

- **Copies of files that are more than 90 days old**, in the raw folder only. Never those of the last two good runs. The results in `runs` stay.
- **What a stopped run left**, at once.
- A folder with another name, and one whose run cannot be read, is left alone. What could not be deleted is tried again every morning, and the health check says so.

#### In the daily health check

The job writes `daily/last_run_status.json` in its work folder every morning: codes, days and counts only. The row "Marketplace net sales" of the [daily health check](daily_health_check.md#marketplace-net-sales) reads it.

| Code | What to do |
| --- | --- |
| `run_failed` | It shows the job's code: see [When it does not finish](#when-it-does-not-finish) |
| `good_set_old`, `good_set_too_old` | No new set for more than 8 or 15 days. Export one and put it into the folder |
| `alert_send_failed` | n8n did not take an email. Look at the workflow `Marketplace Net Sales - Alert Email`, and that its address and secret are the ones in the settings |
| `old_files_left` | Look for a program that holds a file in the raw folder |
| `last_run_old`, `last_run_too_old`, `status_missing` | Look at the task: switched on, last result, and that its user is signed in |

The other files in `daily` are the job's own notes (`state.json`). Do not change or delete them. Without them it no longer knows what it has told.

#### Switching the job on (live steps)

Steps A1 to A3 come first. Each step needs the owner's OK.

| Step | Do | Undo |
| --- | --- | --- |
| B1 | n8n: update `XB Ops Alert Email` with the export that knows `NET-SALES` (backup and drift check first). Import `marketplace_net_sales_alert.workflow.json`, set its two placeholders and its own Header Auth credential, and publish it. Put the same secret into the Windows Credential Manager of the task's user, and fill in the `email` block. The same workflow sends the reminder of the [monthly files](marketplace_month_files.md#the-month-job), with the same address and secret. `check-settings`, then `send-test`: n8n takes 5 of 5, and five test emails arrive. Note in the record of this step how many seconds n8n took for the five: a fifth of that is one email, and `timeout_seconds` must be well above it | Unpublish the alert workflow. Put the sender's backup back |
| B2 | Dry run, then register the task from a pinned clone: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_marketplace_daily_task.ps1 -PythonExe <python.exe> -UserId <PC\user> -ConfigPath <settings file> -DryRun`, and again without `-DryRun`. It is registered switched off. Add `Marketplace Net Sales` to `known_tasks` of the daily health check in the same sitting | Remove the task |
| B3 | Put a new set of files there and run it once by hand: `python scripts\marketplace_daily.py run --config <settings file>`. On a day without a visit due the first run counts as due all the same. Look at the Hub as in A3, and at `daily/last_run_status.json` | `undo-hub-copy` |
| B4 | Switch the task on. The same day set the health check's row to `on` ([step HM2](daily_health_check.md#marketplace-net-sales)). The next morning: last result 0 | Switch the task off, and the row to `off` |

### Adding another source later

The rules (`scripts/marketplace_sales.py`) only know the order data described by `SalesSource` in `scripts/marketplace_sitegiant.py`. A reader for an API returns the same data, and no rule changes. There is no such reader today.

## Returns without a credit note

**What the list is for:** finding out why the plugin makes no credit note for these refunds, and fixing that at the source. Posting credit notes ourselves is the last resort, only after the cause at the source is known (owner decision, 22 December 2026). An `Exact match` on the list is not an instruction to post.

Some Shopee and Lazada refunds never become a credit note in AutoCount. `scripts/marketplace_match.py` compares the platforms' statements with AutoCount, order by order. Every order ends as `matches` or with one named reason, and every refund without a credit note goes on a list.

It is offline and read only. It reads files and writes four files into one local folder. It never contacts AutoCount, SiteGiant or Google Drive, never moves stock, and posts nothing.

### Run it

1. Copy `config/marketplace_match.example.json` to a private folder and fill in the real AutoCount item codes. Never commit that copy.
2. Collect the files:
   - **Shopee:** Income released workbooks, as downloaded, with all their sheets. Together they must cover every day from the start date.
   - **Lazada:** Income reports, as downloaded (CSV or Income Overview workbook), or finance's joined workbook. Before the first raw export is used, [compare it with finance's file](#first-raw-lazada-export).
   - **AutoCount:** the nightly `sales_lines_<YYYY-MM>.csv` files, one for every month from the start date to the day they were made, all copied on the same day. A month without any sale yet has no file: use the files of a later night. See the [AC2 data guide](autocount2-automation/AC2_DATA_GUIDE.md#7-sales-and-margin).
3. Run it (one line) with two days. Both are required:
   - `--autocount-read-on` is the day the nightly files were made, not today's date if you use older files.
   - `--statements-to` is the last day that **every** statement must reach. If Shopee goes to 14 September and Lazada to 20 September, give 14 September.

   ```powershell
   python scripts\marketplace_match.py --settings C:\private\marketplace_match.json --out C:\private\marketplace_match --autocount-read-on 2026-09-22 --statements-to 2026-09-14 --shopee C:\private\income1.xlsx C:\private\income2.xlsx --lazada C:\private\lazada.csv --sales-lines C:\private\sales_lines_2026-08.csv C:\private\sales_lines_2026-09.csv
   ```

Statement files may overlap: the same line in two files counts once.

The screen shows the last day of each statement, the days the statements are complete for and the day AutoCount was read. A credit note made after that day is not known to the run.

| Exit code | Meaning |
| --- | --- |
| 0 | Every order has a reason |
| 1 | At least one order has no reason. The files are written, and the screen names the order by its last 4 characters |
| 2 | Stopped, nothing written. The message says why |

### Files of this check

| File | What it holds |
| --- | --- |
| `orders.csv` | Every order: invoice, credit note, result, both totals, the difference and what AutoCount is missing |
| `returns_not_credited.csv` | Every refund without a credit note, with `Exact match` or `Held` and why it is held |
| `fee_split.csv` | A fill-in for Lazada invoices of early August 2026, where AutoCount holds the vouchers, Flexi-Combo and LazCoins discount as one line. It gives the split from the statement, and the parts without GST add up to that line. AutoCount's August books are not changed |
| `summary.json` | Counts and dates only |

The first three hold real orders. Keep them in a private folder. The tool refuses to write into any folder inside a Git checkout, so that they cannot be published by mistake. The same input files always give the same output, byte for byte.

### Results

| Result | Meaning |
| --- | --- |
| `matches` | AutoCount equals the statement to the cent (a refund has its credit note), or the order was cancelled on both sides |
| `return not booked` | Refunded on the statement, no credit note. On the list |
| `refund already booked as a line` | The refund is on the invoice as a minus line. **Never** listed, because a credit note would count it twice |
| `refund booked as a line, a later refund is not` | Shopee refunded twice, and the invoice has a line for the first only. The later one is on the list, held |
| `return credited, fees kept by the platform` | Credit note exists; the platform kept some fees |
| `return credited, fee refunds not booked` | The returned item is credited; the fees given back for it are not |
| `credit note, return not on a statement yet` | AutoCount is ahead of the statement |
| `affiliate fee not booked`, `affiliate fee refund not booked` | Charged or given back after the invoice was made. Shopee's `BD Marketing` adjustment is an affiliate commission too |
| `LazCoins rebate not booked`, `Product 360 Boost not booked` | Lazada lines the plugin has no item code for. See "When the plugin starts booking a charge" |
| `LazCoins rebate reversal not booked` | The plugin booked the rebate; the part Lazada took back later is missing |
| `compensation paid to us not booked` | Shopee paid us, for example for a lost parcel. It is not a refund and is never listed as one |
| `return handling fee not booked` | Shopee's quality check fee for a returned parcel, charged after the payout |
| `return shipping not booked`, `fee correction or claim not booked`, `fee refund not booked`, `other charge not booked` | As named |
| `rounding between the invoice and its credit note` | One cent, only on orders with a credit note |
| `credit note without an invoice` | The order number or the customer account on the credit note may be wrong. See [Misplaced credit notes](#misplaced-credit-notes) |
| `not on a statement yet`, `not in AutoCount` | One side is missing |
| `no reason found` | No rule explains the difference, or a credit note names an item that does not fit the order. The run fails so that a person looks |

A refund leaves the list once its credit note is in AutoCount, so the run can be repeated. When only part is credited, only the rest is listed, always `Held`: the tool takes the credited items' amount, less their discounts, off the refund and checks that the order then ties. If the rest could be more than one amount, the result is `no reason found`. The nightly files hold no price with GST, so the tool works the credited amount out from the price without GST. The listed rest can therefore be one cent off for each credited line. Check it against the Shopee return.

When an order has several causes, the result names the return first, then the largest amount. `Missing in AutoCount` shows them all, GST included.

### Shopee refunds after the payout

Shopee's workbook has two sheets with money. `Income` has the sale and any refund made before the payout. `Adjustment` has what Shopee takes back or charges later: refunds after the order completed, part quantity returns and the return handling fee. The tool reads both.

The `Adjustment` sheet does not name the returned item, so these refunds are always `Held`. A person looks up the item in the Shopee return.

The sheet can show a refund for a sale that is on no statement yet. Then no total can be checked, so only the amount decides. The refund is not listed when the invoice has a refund line, or a credit note has items less all its discounts, for that same amount. For any other amount it is listed and `Held`. When the credit notes cancel the whole invoice, nothing is listed. If Shopee gave back less than that, a credit note may be another order's: see [Misplaced credit notes](#misplaced-credit-notes).

The sheet can also show money Shopee pays us: compensation for a lost parcel, logistics compensation, or a refund paid to us. Their names come from Shopee's balance report, because no income workbook with one has been read yet. If the sheet uses another name, the run stops and shows it. It also stops when an amount under one of these names is not a plus amount, because that may be a refund.

### Misplaced credit notes

A credit note typed on the wrong order leaves the real refund looking open, and can hide a refund of the order it is on. The tool checks the item first, then the amount.

**The item does not fit the order.** The order ends as `no reason found`, even when the amounts agree. The run fails, the note names the item, and the order's own refund is listed in full and `Held`, as if that credit note was not there. An item fits when:

- **Shopee, or no statement yet:** the invoice has it, in at least that many units. Shopee's statement names no items.
- **Lazada:** the statement shows that it came back, or the invoice has more units than the statement (cancelled before delivery). When invoice and credit note cancel out, it is enough that the order has the item.
  - A credit note for a part of the order can be ahead of the statement. It then reads as a wrong item until the statement catches up. Look in Lazada for a return that the statement does not show yet before you correct the credit note.

**The item fits, but the order does not fully explain the credit note.** Then it may still belong to another order. This is so when the order has no invoice, is on no statement yet, shows no return on its statement, has a Shopee refund that is still partly open, has more credited than the refund Shopee shows before the payout, has a second credit note there without an amount for any item, has a refund that Shopee gave back, or ends as `no reason found`. Two kinds of order do not count:

- A cancelled order whose invoice and credit note cancel out. It does count when Shopee shows a smaller refund before the payout, because then it was not cancelled.
- A Shopee order that came back whole, when each credit note names items at the invoice's price and has no discount that the invoice lacks. The rest of that refund is still open, so the order needs that credit note itself. It does count with a refund line on the invoice, or when Shopee paid us for the order or gave money back: then the sale may stand after all.

**When Shopee gave a refund back, or a part of one** (a plus amount under a refund type, also when another refund of the order stays taken, or a refund paid to us), the sale may stand even though the credit notes cover the whole refund. So they can belong to another order. Compensation for a lost parcel is different: the goods are gone, and a credit note for the whole refund is right.

In all these cases every `Exact match` the credit note could belong to is `Held`:

- **Which matches:** the same item on the same platform, or every match on that platform when one of the order's credit notes names no item. A line with 0 units names none. Also the same order number on the other platform's customer account.

**What nobody can tell from these files:** a Shopee credit note for an item its order also has, for exactly the amount of that order's refund. It counts as that order's own. The same goes for a credit note without units, for exactly the amount of the refund: it names no item that could be wrong.

### When a return is an exact match

Statements include GST and the AutoCount files do not. AutoCount rounds each document as a whole, so the statement total without GST must equal the invoice total exactly.

- **Shopee full refund:** the refund equals the whole sale, the fee lines are gone from the invoice, the invoice total equals the refund to the cent, and there is no credit note yet.
- **Lazada part return:** all of these hold.
  - The refund equals the price that same order line was sold at.
  - The item is on the invoice, with the same number of units as on the statement.
  - The item's invoice line equals the statement to the cent.
  - The rest of the invoice matches the statement to the cent.

Everything else is `Held`. The usual reasons:

| Why held | What clears it |
| --- | --- |
| The invoice line is 0.01 away before GST | The nightly file has no price with GST, so the exact price cannot be shown. The live invoice, or a price with GST in the nightly file, settles it |
| Vouchers and LazCoins booked as one line in August | A separate OK for those orders |
| The statement does not say which item came back, or Shopee took the refund back after the payout | A person looks at the Shopee return |
| Part of the invoice already has a credit note (Shopee) | A person checks what that credit note was for |
| A credit note on another order, which that order does not fully explain, may belong here | A person checks that credit note, and corrects its order number or customer account if it is wrong |
| A credit note here names an item that does not fit this order | The same check. It may belong to another order |
| Shopee paid us compensation for this order | A person decides how to book the refund and the compensation |
| The invoice has no fee lines (part return) | The credit note must also carry the fees Lazada kept |
| Full Lazada return without a credit note | The plugin makes that credit note itself, some days later |
| Fee lines gone, not on a statement yet | The next Shopee statement |

### When the plugin starts booking a charge

The plugin has no item code for the LazCoins rebate or Product 360 Boost, so AutoCount misses them. Someone may add a code later. Orders from then on must not be booked a second time.

No setting has to change for that. If AutoCount equals the statement with the charge included, the charge is booked and is not reported as missing. This works for a new item code and for one another fee already uses, with one exception: **do not use the affiliate fee's code**. The tool reads that code as "the affiliate fee is booked", so an order whose affiliate fee is late would end as `no reason found`. Each order is judged by itself, so old orders still show the charge as missing.

### When this check stops

- **Unknown fee name, amount column, adjustment or Shopee sheet:** the platform added a charge. Classify it in `scripts/marketplace_statements.py` first.
- **`Adjustment` sheet missing or not adding up to its own total:** the workbook is not complete. Download it again.
- **`no statement for <days>`:** a statement file was left out, so its refunds would vanish from the list. Add the file for those days.
  - Shopee: the From and To dates on each `Adjustment` sheet must join up from the start date to `--statements-to`.
  - Lazada: its reports state no such dates, so more than 3 days in a row without any line counts as missing.
- **`--statements-to` before the start date:** usually a wrong year. No missing statement would be found.
- **Compensation that is not a plus amount:** see [Shopee refunds after the payout](#shopee-refunds-after-the-payout). A person finds out what Shopee did first.
- **Missing month (up to the day AutoCount was read), or AutoCount read before the statement ends:** a credit note could be missed and made twice. Add the newer files.
- **Newest AutoCount line more than 3 days before the day given as read, or an earlier month's file that ends before the month does:** the files look like an older copy. Copy all months again. A copy made after the month ended cannot be told apart, so a credit note that was added to that month later is missed: that is why all files must be copied on the same day.
- **Blank order number on a marketplace line:** a credit note typed by hand needs the platform order number filled in, or the return would still look open.

`scripts/marketplace_statements.py` is the one reader for these exports. [The check of the monthly files](marketplace_month_files.md) uses it too, and the monthly margin reconciliation should, so that each fee name is classified once.

### First raw Lazada export

So far the tool has read finance's joined workbook only. Compare the first raw export with it before relying on raw files. The command only reads, writes no file and shows no order numbers:

```powershell
python scripts\marketplace_statements.py --raw-lazada C:\private\lazada.csv --joined-lazada C:\private\lazada_joined.xlsx
```

It compares every line on the days the raw export covers. `The two sources are equal` (exit code 0) means either can be used. Exit code 1 lists the lines that are in one source only, and names the column when the same charge differs in one detail. Do not give both files to the match until that is solved, because such a charge would count twice.
