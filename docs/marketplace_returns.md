# Marketplace returns: matching statements with AutoCount

**Status:** built, not live. This is the first step only: it finds and lists. Drafting and posting credit notes are later steps.

Some Shopee and Lazada refunds never become a credit note in AutoCount. `scripts/marketplace_match.py` compares the platforms' statements with AutoCount, order by order. Every order ends as `matches` or with one named reason, and every refund without a credit note goes on a list.

It is offline and read only. It reads files and writes four files into one local folder. It never contacts AutoCount, SiteGiant or Google Drive, never moves stock, and posts nothing.

## Run it

1. Copy `config/marketplace_match.example.json` to a private folder and fill in the real AutoCount item codes. Never commit that copy.
2. Collect the files:
   - **Shopee:** Income released workbooks, as downloaded.
   - **Lazada:** Income reports, as downloaded (CSV or Income Overview workbook), or finance's joined workbook.
   - **AutoCount:** the nightly `sales_lines_<YYYY-MM>.csv` files, one for every month from the start date to today. See the [AC2 data guide](autocount2-automation/AC2_DATA_GUIDE.md#7-sales-and-margin).
3. Run it (one line):

   ```powershell
   python scripts\marketplace_match.py --settings C:\private\marketplace_match.json --out C:\private\marketplace_match --shopee C:\private\income1.xlsx C:\private\income2.xlsx --lazada C:\private\lazada.csv --sales-lines C:\private\sales_lines_2026-08.csv C:\private\sales_lines_2026-09.csv
   ```

Statement files may overlap: the same line in two files counts once.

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

The first three hold real orders. Keep them in a private folder. The tool refuses to write inside this repository, which is public. The same input files always give the same output, byte for byte.

## Results

| Result | Meaning |
| --- | --- |
| `matches` | AutoCount equals the statement to the cent, or the order was cancelled on both sides |
| `return not booked` | Refunded on the statement, no credit note. On the list |
| `refund already booked as a line` | The refund is on the invoice as a minus line. **Never** listed, because a credit note would count it twice |
| `return credited, fees kept by the platform` | Credit note exists; the platform kept some fees |
| `return credited, fee refunds not booked` | The returned item is credited; the fees given back for it are not |
| `credit note, return not on a statement yet` | AutoCount is ahead of the statement |
| `affiliate fee not booked`, `affiliate fee refund not booked` | Charged or given back after the invoice was made |
| `LazCoins rebate not booked`, `Product 360 Boost not booked` | Lazada lines the plugin has no item code for. See "When the plugin starts booking a charge" |
| `LazCoins rebate reversal not booked` | The plugin booked the rebate; the part Lazada took back later is missing |
| `return shipping not booked`, `fee correction or claim not booked`, `fee refund not booked`, `other charge not booked` | As named |
| `rounding between the invoice and its credit note` | One cent, only on orders with a credit note |
| `not on a statement yet`, `not in AutoCount` | One side is missing |
| `no reason found` | No rule explains the difference. The run fails so that a person looks |

When an order has several causes, the result names the return first, then the largest amount. `Missing in AutoCount` shows them all, GST included.

## When a return is an exact match

Statements include GST and the AutoCount files do not. AutoCount rounds each document as a whole, so the statement total without GST must equal the invoice total exactly.

- **Shopee full refund:** the refund equals the whole sale, the fee lines are gone from the invoice, and the invoice total equals the refund to the cent.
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
| The statement does not say which item came back | A person looks at the Shopee return |
| The invoice has no fee lines (part return) | The credit note must also carry the fees Lazada kept |
| Full Lazada return without a credit note | The plugin makes that credit note itself, some days later |
| Fee lines gone, not on a statement yet | The next Shopee statement |

## When the plugin starts booking a charge

The plugin has no item code for the LazCoins rebate or Product 360 Boost, so AutoCount misses them. Someone may add a code later. Orders from then on must not be booked a second time.

No setting has to change for that. If AutoCount equals the statement with the charge included, the charge is booked and is not reported as missing. This works for a new item code and for one another fee already uses. Each order is judged by itself, so old orders still show the charge as missing.

## When it stops

- **Unknown fee name or amount column:** the platform added a charge. Classify it in `scripts/marketplace_statements.py` first.
- **Missing month, or AutoCount files older than the statement:** a credit note could be missed and made twice. Add the newer files.
- **Blank order number on a marketplace line:** a credit note typed by hand needs the platform order number filled in, or the return would still look open.

`scripts/marketplace_statements.py` is the one reader for these exports. The monthly margin reconciliation should use it too, so that each fee name is classified once.
