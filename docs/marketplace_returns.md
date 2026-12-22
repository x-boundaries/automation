# Marketplace returns: matching statements with AutoCount

**Status:** built, not live. It only finds and lists. It has no step that posts anything.

**What the list is for:** finding out why the plugin makes no credit note for these refunds, and fixing that at the source. Posting credit notes ourselves is the last resort, only after the cause at the source is known (owner decision, 22 December 2026). An `Exact match` on the list is not an instruction to post.

Some Shopee and Lazada refunds never become a credit note in AutoCount. `scripts/marketplace_match.py` compares the platforms' statements with AutoCount, order by order. Every order ends as `matches` or with one named reason, and every refund without a credit note goes on a list.

It is offline and read only. It reads files and writes four files into one local folder. It never contacts AutoCount, SiteGiant or Google Drive, never moves stock, and posts nothing.

## Run it

1. Copy `config/marketplace_match.example.json` to a private folder and fill in the real AutoCount item codes. Never commit that copy.
2. Collect the files:
   - **Shopee:** Income released workbooks, as downloaded, with all their sheets.
   - **Lazada:** Income reports, as downloaded (CSV or Income Overview workbook), or finance's joined workbook.
   - **AutoCount:** the nightly `sales_lines_<YYYY-MM>.csv` files, one for every month from the start date to the day they were made. See the [AC2 data guide](autocount2-automation/AC2_DATA_GUIDE.md#7-sales-and-margin).
3. Run it (one line). `--autocount-read-on` is the day the nightly files were made, not today's date if you use older files:

   ```powershell
   python scripts\marketplace_match.py --settings C:\private\marketplace_match.json --out C:\private\marketplace_match --autocount-read-on 2026-09-22 --shopee C:\private\income1.xlsx C:\private\income2.xlsx --lazada C:\private\lazada.csv --sales-lines C:\private\sales_lines_2026-08.csv C:\private\sales_lines_2026-09.csv
   ```

Statement files may overlap: the same line in two files counts once.

The screen shows the last day of each statement and the day AutoCount was read. A credit note made after that day is not known to the run.

| Exit code | Meaning |
| --- | --- |
| 0 | Every order has a reason |
| 1 | At least one order has no reason. The files are written, and the screen names the order by its last 4 characters |
| 2 | Stopped, nothing written. The message says why |

## What it writes

| File | What it holds |
| --- | --- |
| `orders.csv` | Every order: invoice, credit note, result, both totals, the difference and what AutoCount is missing |
| `returns_not_credited.csv` | Every refund without a credit note, with `Exact match` or `Held` and why it is held |
| `fee_split.csv` | A fill-in for Lazada invoices of early August 2026, where AutoCount holds the vouchers, Flexi-Combo and LazCoins discount as one line. It gives the split from the statement, and the parts without GST add up to that line. AutoCount's August books are not changed |
| `summary.json` | Counts and dates only |

The first three hold real orders. Keep them in a private folder. The tool refuses to write into any folder inside a Git checkout, so that they cannot be published by mistake. The same input files always give the same output, byte for byte.

## Results

| Result | Meaning |
| --- | --- |
| `matches` | AutoCount equals the statement to the cent (a refund has its credit note), or the order was cancelled on both sides |
| `return not booked` | Refunded on the statement, no credit note. On the list |
| `refund already booked as a line` | The refund is on the invoice as a minus line. **Never** listed, because a credit note would count it twice |
| `refund booked as a line, a later refund is not` | Shopee refunded twice, and the invoice has a line for the first only. The later one is on the list, held |
| `return credited, fees kept by the platform` | Credit note exists; the platform kept some fees |
| `return credited, fee refunds not booked` | The returned item is credited; the fees given back for it are not |
| `credit note, return not on a statement yet` | AutoCount is ahead of the statement |
| `affiliate fee not booked`, `affiliate fee refund not booked` | Charged or given back after the invoice was made |
| `LazCoins rebate not booked`, `Product 360 Boost not booked` | Lazada lines the plugin has no item code for. See "When the plugin starts booking a charge" |
| `LazCoins rebate reversal not booked` | The plugin booked the rebate; the part Lazada took back later is missing |
| `return handling fee not booked` | Shopee's quality check fee for a returned parcel, charged after the payout |
| `return shipping not booked`, `fee correction or claim not booked`, `fee refund not booked`, `other charge not booked` | As named |
| `rounding between the invoice and its credit note` | One cent, only on orders with a credit note |
| `credit note without an invoice` | The order number on the credit note may be mistyped. Exact matches on that platform with the same item are held (all of them when the note names no item) |
| `not on a statement yet`, `not in AutoCount` | One side is missing |
| `no reason found` | No rule explains the difference. The run fails so that a person looks |

A refund leaves the list once its credit note is in AutoCount, so the run can be repeated. When only part is credited, only the rest is listed.

When an order has several causes, the result names the return first, then the largest amount. `Missing in AutoCount` shows them all, GST included.

## Shopee refunds after the payout

Shopee's workbook has two sheets with money. `Income` has the sale and any refund made before the payout. `Adjustment` has what Shopee takes back or charges later: refunds after the order completed, part quantity returns and the return handling fee. The tool reads both.

The `Adjustment` sheet does not name the returned item, so these refunds are always `Held`. A person looks up the item in the Shopee return.

## When a return is an exact match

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
| A credit note on another order, which has no invoice, may belong here | Correct the order number on that credit note |
| The invoice has no fee lines (part return) | The credit note must also carry the fees Lazada kept |
| Full Lazada return without a credit note | The plugin makes that credit note itself, some days later |
| Fee lines gone, not on a statement yet | The next Shopee statement |

## When the plugin starts booking a charge

The plugin has no item code for the LazCoins rebate or Product 360 Boost, so AutoCount misses them. Someone may add a code later. Orders from then on must not be booked a second time.

No setting has to change for that. If AutoCount equals the statement with the charge included, the charge is booked and is not reported as missing. This works for a new item code and for one another fee already uses, with one exception: **do not use the affiliate fee's code**. The tool reads that code as "the affiliate fee is booked", so an order whose affiliate fee is late would end as `no reason found`. Each order is judged by itself, so old orders still show the charge as missing.

## When it stops

- **Unknown fee name, amount column, adjustment or Shopee sheet:** the platform added a charge. Classify it in `scripts/marketplace_statements.py` first.
- **`Adjustment` sheet missing or not adding up to its own total:** the workbook is not complete. Download it again.
- **Missing month (up to the day AutoCount was read), or AutoCount read before the statement ends:** a credit note could be missed and made twice. Add the newer files.
- **Newest AutoCount line more than 3 days before the day given as read:** the files look like an older copy.
- **Blank order number on a marketplace line:** a credit note typed by hand needs the platform order number filled in, or the return would still look open.

`scripts/marketplace_statements.py` is the one reader for these exports. The monthly margin reconciliation should use it too, so that each fee name is classified once.
