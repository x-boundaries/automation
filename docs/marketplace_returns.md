# Marketplace returns: matching statements with AutoCount

**Status:** built, not live. It only finds and lists. It has no step that posts anything.

**What the list is for:** finding out why the plugin makes no credit note for these refunds, and fixing that at the source. Posting credit notes ourselves is the last resort, only after the cause at the source is known (owner decision, 22 December 2026). An `Exact match` on the list is not an instruction to post.

Some Shopee and Lazada refunds never become a credit note in AutoCount. `scripts/marketplace_match.py` compares the platforms' statements with AutoCount, order by order. Every order ends as `matches` or with one named reason, and every refund without a credit note goes on a list.

It is offline and read only. It reads files and writes four files into one local folder. It never contacts AutoCount, SiteGiant or Google Drive, never moves stock, and posts nothing.

## Run it

1. Copy `config/marketplace_match.example.json` to a private folder and fill in the real AutoCount item codes. Never commit that copy.
2. Collect the files:
   - **Shopee:** Income released workbooks, as downloaded, with all their sheets. Together they must cover every day from the start date.
   - **Lazada:** Income reports, as downloaded (CSV or Income Overview workbook), or finance's joined workbook. Before the first raw export is used, [compare it with finance's file](#first-raw-lazada-export).
   - **AutoCount:** the nightly `sales_lines_<YYYY-MM>.csv` files, one for every month from the start date to the day they were made, all copied on the same day. See the [AC2 data guide](autocount2-automation/AC2_DATA_GUIDE.md#7-sales-and-margin).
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

A refund leaves the list once its credit note is in AutoCount, so the run can be repeated. When only part is credited, only the rest is listed, always `Held`: the tool takes the credited items' amount off the refund and checks that the order then ties. If the rest could be more than one amount, the result is `no reason found`. The nightly files hold no price with GST, so the tool works the credited amount out from the price without GST. The listed rest can therefore be one cent off for each credited line. Check it against the Shopee return.

When an order has several causes, the result names the return first, then the largest amount. `Missing in AutoCount` shows them all, GST included.

## Shopee refunds after the payout

Shopee's workbook has two sheets with money. `Income` has the sale and any refund made before the payout. `Adjustment` has what Shopee takes back or charges later: refunds after the order completed, part quantity returns and the return handling fee. The tool reads both.

The `Adjustment` sheet does not name the returned item, so these refunds are always `Held`. A person looks up the item in the Shopee return.

The sheet can show a refund for a sale that is on no statement yet. Then no total can be checked, so only the amount decides. The refund is not listed when the invoice has a refund line, or a credit note has items, for that same amount. For any other amount it is listed and `Held`.

The sheet can also show money Shopee pays us: compensation for a lost parcel, logistics compensation, or a refund paid to us. Their names come from Shopee's balance report, because no income workbook with one has been read yet. If the sheet uses another name, the run stops and shows it. It also stops when an amount under one of these names is not a plus amount, because that may be a refund.

## Misplaced credit notes

A credit note typed on the wrong order leaves the real refund looking open, and can hide a refund of the order it is on. The tool checks the item first, then the amount.

**The item does not fit the order.** The order ends as `no reason found`, even when the amounts agree. The run fails, the note names the item, and the order's own refund is listed in full and `Held`, as if that credit note was not there. An item fits when:

- **Shopee, or no statement yet:** the invoice has it, in at least that many units. Shopee's statement names no items.
- **Lazada:** the statement shows that it came back, or the invoice has more units than the statement (cancelled before delivery). When invoice and credit note cancel out, it is enough that the order has the item.

**The item fits, but the order does not fully explain the credit note.** Then it may still belong to another order. This is so when the order has no invoice, is on no statement yet, shows no return on its statement, has a Shopee refund that is still partly open, or ends as `no reason found`. A cancelled order whose invoice and credit note cancel out does not count.

In both cases every `Exact match` the credit note could belong to is `Held`:

- **Which matches:** the same item on the same platform, or every match on that platform when the credit note names no item. Also the same order number on the other platform's customer account.

**What nobody can tell from these files:** a Shopee credit note for an item its order also has, for exactly the amount of that order's refund. It counts as that order's own.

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
| A credit note on another order, which that order does not fully explain, may belong here | A person checks that credit note, and corrects its order number or customer account if it is wrong |
| A credit note here names an item that does not fit this order | The same check. It may belong to another order |
| Shopee paid us compensation for this order | A person decides how to book the refund and the compensation |
| The invoice has no fee lines (part return) | The credit note must also carry the fees Lazada kept |
| Full Lazada return without a credit note | The plugin makes that credit note itself, some days later |
| Fee lines gone, not on a statement yet | The next Shopee statement |

## When the plugin starts booking a charge

The plugin has no item code for the LazCoins rebate or Product 360 Boost, so AutoCount misses them. Someone may add a code later. Orders from then on must not be booked a second time.

No setting has to change for that. If AutoCount equals the statement with the charge included, the charge is booked and is not reported as missing. This works for a new item code and for one another fee already uses, with one exception: **do not use the affiliate fee's code**. The tool reads that code as "the affiliate fee is booked", so an order whose affiliate fee is late would end as `no reason found`. Each order is judged by itself, so old orders still show the charge as missing.

## When it stops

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

`scripts/marketplace_statements.py` is the one reader for these exports. The monthly margin reconciliation should use it too, so that each fee name is classified once.

## First raw Lazada export

So far the tool has read finance's joined workbook only. Compare the first raw export with it before relying on raw files. The command only reads, writes no file and shows no order numbers:

```powershell
python scripts\marketplace_statements.py --raw-lazada C:\private\lazada.csv --joined-lazada C:\private\lazada_joined.xlsx
```

It compares every line on the days the raw export covers. `The two sources are equal` (exit code 0) means either can be used. Exit code 1 lists the lines that are in one source only, and names the column when the same charge differs in one detail. Do not give both files to the match until that is solved, because such a charge would count twice.
