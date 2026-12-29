# Stock bills: compare supplier invoices with the order and the goods received

Two n8n workflows for bills of goods we sell (part of getting supplier invoices into AutoCount). **Built and switched
off.** They were never imported into our n8n, and nothing here has run on a real bill yet.

```text
Google Drive (supplier folders, _AP inbox)
   |  every hour at :40   Stock Bills - Find New Invoices
   |                      each new file is read once by AP Bills - Read Invoice
   v
Sheet tab `Stock bills`: one row per supplier and invoice
   ^
   |  every hour at :50   Stock Bills - Compare With Orders And Goods Received
   |                      reads AutoCount's purchase file and item list, lists every difference
   v
A person looks at the differences and approves. Staff then key the invoice in AutoCount, as today.
The next check finds it there and says so.

With `post_approved` on (it is off):
   approved row --> approved/<row_id>.json --> the AutoCount AP poster makes the purchase invoice
   its answer   <-- results/<row_id>.json      the row says what came of it, and offers the undo
```

They never write to AutoCount and never move, rename or delete a supplier's file. Compare hands approved bills to the
[AutoCount AP poster](../autocount-ap-poster/README.md#stock-bills) only while its setting `post_approved` is `on`
([below](#handing-approved-bills-to-the-poster)).

## Files

| File | What it is |
| --- | --- |
| `n8n-workflows/stock_bill_drafts.workflow.json` | Stock Bills - Find New Invoices |
| `n8n-workflows/stock_bill_check.workflow.json` | Stock Bills - Compare With Orders And Goods Received |
| `n8n-workflows/shared/xb_stock_bills.js` | the rules, copied into both by `n8n-workflows/scripts/generate_stock_bills_code.py` |
| `tests/test_stock_bills_workflows.py` | runs both committed workflows offline against made-up data |
| `tests/test_stock_bills_handover.py` | the hand-over: its files are read, posted and undone by the real poster program against a made-up AutoCount |

They use [AP Bills - Read Invoice](ap_bills_read_invoice.md) (reads one file), AP Approvals - Save Queue File (saves one
small file in Drive) and XB Ops Alert Email.

## The tab `Stock bills`

Row 1 holds these headings, in any order. Other columns may stand beside them.

| Column | Filled by | Meaning |
| --- | --- | --- |
| `row_id` | workflow | fixed id of the row, made from the bill it was made for. Never change it |
| `document` | workflow | `invoice` or `credit note`. Both may carry the same number: each has its own row |
| `supplier`, `invoice_no`, `invoice_date`, `due_date`, `currency` | workflow | the head of the bill |
| `goods`, `freight`, `other_charges`, `discount`, `tax`, `total` | workflow | as on the bill, in its own currency. Empty = the bill does not say |
| `file_link`, `other_copies` | workflow | the copy that was used, and all others. When it was deleted and only a copy nobody can read is left, `file_link` stays on the deleted file (it may still be in Drive's bin) and `other_copies` names the one that is left |
| `orders`, `receipts` | workflow | the AutoCount documents it was compared with |
| `result`, `differences`, `difference_count` | workflow | the outcome in one line, and every difference |
| `checked_at`, `check_id` | workflow | when it was last compared, and the fingerprint of what this result says |
| `status`, `ac2_invoice`, `note` | workflow | see below; the AutoCount invoice with this number; a hint, also that another row with this number was set aside or is in AutoCount, and what that row shows |
| `read_files` | workflow | which saved readings belong to the row, and which file each came from, with its name and the numbers of all bills in it (`-` before a credit note, `~` before a bill nobody could read). `gone` = that version is not in Drive any more. Never change it |
| `approve` | **person** | tick box: "I checked this bill against the order and what we received" |
| `approved_check` | **page** | the `check_id` the person saw when ticking |
| `use_receipts` | **person** | receipt numbers, when the check cannot tell which ones belong to the bill (`GR-000001, GR-000002`; `gr 000001` with a space is fine too) |
| `set_aside` | **person** | tick box: leave this bill alone. Untick to bring it back: the next check looks at the row again, and only the one after it sends an approved bill to the poster. A new file of it that nobody can read still gets a row of its own, and so does a bill with its number but another date, currency or amount. The note of that row says that this one was set aside |
| `undo` | **person** | tick box: cancel the invoice that the poster made. It works only while `posting` says `POSTED` |
| `posting`, `posting_note` | workflow | what became of the bill at the poster, and the next step. Empty while `post_approved` is `off` |
| `sent_at` | workflow | when the last approval was sent to the poster (Singapore time). A check that sees `approve` unticked writes `unticked after <that time> (<row_id>)`: only then can a new tick send the bill again. `left to staff`: `posting` says `BY HAND`. Never change it |

The workflows never write into the cells of a person or of the page. All 34 headings must be there, also while nothing is
handed to the poster.

**When someone types over a cell of the workflow,** the next hourly check writes it again. Two cells of the hand-over are
not always written again ([a tick that is used up](#a-tick-that-is-used-up)). `invoice_no` and `document` say which bill the row is
about, so they are not guessed:

- A number that was typed over or emptied, or a `document` that was typed over, is told as `SB_ROW_CHANGED` every hour, and the
  note says so. The row keeps its last result and is not compared. Put the right value back: the next check goes on as before.
- An invoice that belongs to the typed number may have come into the row meanwhile. It is let go when the number is right
  again, and has its own row an hour later, also when its file holds other bills that have rows already.
- **No bill of a file is forgotten.** Every hour each bill in the files of the tab is looked for in the rows. One without a row
  gets it, or `SB_ROW_ID_TAKEN` says every hour that its place is taken. A row that was set aside while nobody could read it
  never counts as the row of a readable bill, also when that bill's number was typed into it. The part that nobody could read
  then gets a new `CANNOT READ` row, because no row shows its number any more.
- After a supplier was renamed, a row no longer shows for which number it was made. When its number is then typed over, the bill
  gets a new row. Put back the old number, and the bill stands in two rows: keep one and tick `set_aside` in the other. Do the
  same when `SB_ROW_CHANGED` goes on although the right number is back: the bill has got its own row meanwhile.
- An emptied `document` is filled in again without an alert, when the row still says what it was.
- A `supplier` that was typed over is put back without an alert, when a file the row has or had says whose bill it is. In a
  `CANNOT READ` row of which no file ever said it, a typed name of the table stays.
- A number may be typed into a `CANNOT READ` row while none of its files shows any. The readable copy then finds that row.
- **In a finished row** (set aside, or in AutoCount for more than 90 days) nobody is told of a typed cell, and it stays as it is
  until a copy of the row's own bill comes. The `row_id` and the files still say which bill the row is about, so another
  supplier's bill does not join it.
  - The supplier is renamed after the row was finished: when its file is saved again with the same bill, it stays with the row.
    The saved reading of the old version says whose bill the row is about, so the bill of another supplier with a similar name
    gets its own row. When the row holds bills of two suppliers, the reading that prints the row's own name counts. A copy in a new file gets its own row too, whose `note` names the finished one.
  - A file saved again after a rename also gets a second row, with that note, in five rare cases: the supplier was renamed both
    before and after the row was finished; the row was first made for a locked file; it was first made for a bill that prints no
    name; the saved reading of the old version cannot be opened; or the row holds two copies of the bill, one prints exactly the
    supplier name of the row, and the supplier's new name and new printed name fit only the other copy. Tick `set_aside` in the new row when it is the same bill.
  - An emptied number: a copy of its own bill joins the row, and the right number and supplier are written back. When only the
    `supplier` was emptied, the copy joins too and the cell stays empty. A copy that prints no supplier changes no `supplier`.
  - A wrong number or supplier: no new file joins the row. The file gets its own row, whose `note` names the finished one. Only
    when the number is empty and the `row_id` proves the bill, a copy joins and puts a wrong supplier right too.
  - A new version of its bill (another date or amount) also gets its own row with that note.
  - When nothing says for sure which bill the row is about (no saved reading can be opened, or a file holds several bills), the
    new bill gets its own row and the note names the finished one, just in case.
  - A `NO SUPPLIER` row names every finished row with its number, because nobody knows yet whose bill it is.

| `status` | Meaning | Who acts |
| --- | --- | --- |
| `CHECK` | compared (or new and not compared yet). Look at the differences, then approve | approver |
| `WAITING FOR GOODS` | the order is known, nothing is received on it yet | nobody; it is compared again every hour |
| `CANNOT MATCH` | two receipts could belong to it, or none does, or AutoCount has the number twice | type the receipts in `use_receipts`, or wait for the goods |
| `CANNOT READ` | nobody could read the file; `result` says why. Such a file never hides in the row of a credit note, of a bill that is set aside, or of one that was finished more than 90 days ago | replace the file by a better copy, or compare by hand |
| `NO SUPPLIER` | no usable row in `Stock suppliers` fits | add or correct that row |
| `BY HAND` | a credit note. The invoice it belongs to keeps its own row and is compared as usual | key it by hand |
| `APPROVED` | approved, not yet in AutoCount | key the invoice from the goods receipt. With `post_approved` on, `posting` says who acts |
| `IN AUTOCOUNT` | AutoCount has the invoice and its total and currency agree. 90 days after the invoice date the row is not looked at any more | nobody |
| `SET ASIDE` | a person took it out | nobody |
| `FILE GONE` | nobody could read the file, and it was deleted or replaced in Drive. A readable copy has its own row, or stands in the row of its bill | nobody |

**A tick counts only for the check the person saw.** `approved_check` must hold the `check_id` that stands in the row. When
the bill, the order or the receipt changes later, the `check_id` changes, the row goes back to `CHECK` and the note asks
for a new tick. A tick in the Sheet without `approved_check` is not used. Until the approval page shows stock bills, copy
the `check_id` into `approved_check` by hand.

**A part bill that is finished asks for nothing more.** When it is ticked and in AutoCount, and the rest of its receipt is
keyed for other bills afterwards, the row stays `IN AUTOCOUNT` and keeps showing the check that was approved. Any other
change of the bill, its order, its receipt or its own invoice still asks for a new tick. When a later invoice bills more
than the receipt has left, the finished bill stays as it is: the row of that later bill says it.

To get rid of a row, tick `set_aside`. A deleted row comes back within the hour while its file is in Drive.

## Handing approved bills to the poster

**Off by default** (`post_approved` in Stock Check Settings: `off` or `on`). Off: no file is written, the four new columns stay
empty, and staff key every approved bill. On: every hourly check does this for each open row.

1. It works out what may be posted: the exact receipt lines, the freight and charges, the GST and the totals. Any doubt keeps
   the bill by hand, and `posting_note` says why, **before anyone ticks it**.
2. A bill that is `APPROVED` and may be posted gets one file, `approved/<row_id>.json`, in the queue of the poster. One tick
   sends one file ([a tick that is used up](#a-tick-that-is-used-up)).
3. When the tick or the check goes away, or staff key the bill, the file is marked as taken back. The poster then leaves it.
4. The poster's answer is put into the row. An answer to an earlier approval is ignored.

| `posting` | Meaning | Who acts |
| --- | --- | --- |
| empty | nothing to say: not approved yet, staff keyed it, or the row is set aside and the poster is done with it | nobody |
| `BY HAND` | the automation does not post this bill, `posting_note` says why. It stays so while `approve` is ticked, also when the reason goes away | staff key it in AutoCount, unless the row is set aside |
| `WAITS` | something must be put right in AutoCount first: the goods are not received, the GST on the receipt is wrong, or another open row bills the same receipt | the person who keys receipts |
| `SENT` | at the poster, no answer yet | nobody |
| `NOT SENT`, `NOT TAKEN BACK` | the file could not be saved. The next check tries again. `NOT SENT` also stands for one hour in an approved row that was put back after `set_aside`. `NOT TAKEN BACK`: until then the bill can still be posted | nobody, unless it stays |
| `DRY RUN` | the poster runs on trial: it says whether it would post, and writes nothing | staff key it, as today |
| `HELD`: the supplier is not set up or not switched on in the poster, or the bill is dated before the supplier's start date | the poster would post it by itself only if that changes. A bill from before the start date never posts | staff key it, as today |
| `HELD` for another reason | the poster tries it again by itself, for example until accounts name an AutoCount item for the freight | the note says what is missing. When it says that the poster cannot read the file of this approval, nothing is wrong with the bill: the daily health check warns, and the automation owner looks at Google Drive on the poster's server. The same tick posts once the file reads |
| `NOT POSTED` | not tried again for this approval | put it right, untick `approve`, wait for the next check, tick again |
| `WITHDRAWN` | the approval was taken back in time, or the poster was faster and the next check says `POSTED`. A row that is set aside is looked at until the poster has answered, and it does not say `SET ASIDE` in an hour in which its files at the poster could not be read | to send it again: untick `approve`, wait until the note changes, tick again |
| `POSTED` | the invoice is in AutoCount, `posting_note` has its number | nobody; tick `undo` to cancel it |
| `UNDO ASKED` | the poster cancels the invoice on its next run. That cannot be called back | nobody |
| `UNDO NOT DONE` | the invoice still stands: `undo` was ticked before the bill was posted, or AutoCount refused the undo | untick `undo`, wait until it says `POSTED`, tick it again |
| `CANCELLED` | the invoice is cancelled. AutoCount keeps the bill's number on it | key the bill by hand, with an ending such as `-R1`, then tick `set_aside`: the check does not find it under that number |

**What stays by hand**

- its price or its goods are not those of the receipt, or a line is not found in AutoCount;
- it bills a part of a receipt and more than one line could be meant, or its items were matched by style only and it does not
  take the whole receipt;
- a discount on the whole bill, free units, a discount on a receipt line, a credit note;
- GST that does not fit, or amounts that do not add up. Up to 5 cents (5 yen) is a rounding: it posts;
- an invoice number of more than 30 characters, more than 400 lines, a price with more than 6 decimals;
- another currency than the receipt, no rate, or receipts with different rates.

### A tick that is used up

Once a file was taken back, its invoice was cancelled, or the row said `BY HAND` or `IN AUTOCOUNT` while `approve` was ticked,
**nothing is sent until one check has seen `approve` unticked.** The row says so. Untick `approve`, wait until `posting_note`
changes (the check at :50), then tick again. A bill that was stopped does not go out when only `undo` or `set_aside` is unticked, nor after
a quick untick and tick of `approve` between two checks. The proof is the mark in `sent_at`, which names the approval that ended: without
it a bill that was stopped is not sent again, also when the cell was emptied or Google refused to write the row.

**Before anyone moves or deletes a queue file of a stock bill** (`sb-....json` in `approved/`, `undo/` or `results/`):

1. Untick `approve` and wait for `WITHDRAWN` (the check at :50). A row that says `POSTED`, `CANCELLED`, `WAITS`, `BY HAND` with `left to staff`
   in `sent_at`, or nothing, keeps its word: there wait until one check has run.
2. Wait until the poster's own queue folder has the changed file too. Then move or delete, and leave `approve` unticked.

With two files of one name (`SB_QUEUE_TWICE`) the row cannot say `WITHDRAWN`: see [When it stops](#when-it-stops).

**When its file in `approved/` was deleted or moved,** the row goes by its own cells. While it says `SENT`, `HELD`, `DRY RUN` or `NOT SENT`,
nobody stopped the bill, and the next check sends it once more. With any other word beside a filled `sent_at`, it asks for a new tick.

**Do not empty or type over `posting` and `sent_at`.** Live steps 10 and L3 protect them. The check cannot always write them again:

- `BY HAND` stands in both cells (`left to staff` in `sent_at`), so emptying one of them sends nothing. Once **both** are empty and the reason
  is gone, nothing remembers that the bill was left to staff: with `approve` still ticked the next check **sends the bill**. The same goes
  for a stopped bill when both cells are empty and its file was deleted. Untick `approve` first.
- `unticked after ...` in `sent_at`, when `approve` is ticked again already: the new tick does not count, and the row asks for one more.

**A receipt that is put right** (`WAITS`): a bill that was not sent yet goes out with the next check under the tick it has, when the
`check_id` is still the approved one. Then the approver did not see what changed: the exchange rate, the tax code or the date of
the receipt, a discount on a receipt line, or a receipt line that was typed again. Another amount, unit, receipt or order gives a
new `check_id`, and the row asks for a new tick.

**Name of a supplier in the poster's settings.** The file calls a supplier by its creditor code in small letters: the key in
`stock_suppliers` for `400-X001` is `400-x001` (any sign but a letter, a digit, `-` or `_` becomes `-`). A supplier that is not
there is `HELD`.

**Do not delete a row that was sent.** Untick `approve` and wait for `WITHDRAWN` first: nobody takes the file of a deleted row back.

**Switching `post_approved` off again** stops new files and leaves the last words in the row. What was sent stays at the poster: to
stop that too, set the supplier to `off` there, or untick the bills first and wait for `WITHDRAWN`. **`undo` does nothing while it is
off,** and the row does not say so; the undo goes out when it is switched on again. So undo first, and wait for `CANCELLED`.
**Switch it off only after a check that ended without an alert.** Else, if a bill is set aside before the next check, its row closes and stays closed while its file can still be posted.

## The tab `Stock suppliers`

A new supplier is a new row here, not a change of the workflow.

| Column | Meaning |
| --- | --- |
| `supplier` | the name shown in `Stock bills` |
| `creditor_code` | the supplier's code in AutoCount |
| `currency` | the usual currency, like `USD` |
| `file_name_contains` | only files with this text in their name. Several with a bar between them (`INV#|Invoice`). Empty = all |
| `folder_id` | the supplier's folder in the shared drive, as id or web address. Folders inside it count too |
| `printed_name` | a part of the name printed on the bill. Several with a bar between them. Empty = the row says so when a bill prints another name than `supplier` |
| `tax_expected` | `yes` for a supplier who charges GST, `no` for an overseas one |
| `active` | `yes` to use the row |

- The supplier is found by the printed name and by the folder. When both are known they must fit, else `NO SUPPLIER`.
- An Excel file usually prints no name. In the inbox it is then found by `file_name_contains`.
- One supplier may have two rows (two folders). Everything but folder and file name must then be the same.
- A file keeps the place it had when it was read. Moving it later does not help a `NO SUPPLIER` row; the table does.

## Which files are picked up

PDF, `.xls` and `.xlsx` in a supplier's folder (with a fitting name) or anywhere in the inbox folder, new or changed in the
last 120 days and since the start date. Invoices dated before the start date get no row. Order confirmations and other
papers are skipped.

- The same content is read once, however often it was copied. What was read is saved as a small file in a private folder.
- Several copies of one invoice share one row. The lines come from the best one: Excel, then a PDF with text, then a scan.
  The total and the charges of an Excel invoice come from its PDF, when both have the same goods total. What the reader
  was not sure about there comes along, with the name of the file. Copies that do not say the same are named as a difference.
  What does not add up in a copy that is not used (its total, its piece count) is told too; how well such a copy could be
  read is not.
- **The newest version counts.** When a file is replaced or deleted in Drive, its old version counts no longer from the next
  hour. When no readable copy is left, the old reading is still compared and the row says so. Two versions that lie side by
  side both count: delete the one that is not valid. Moving a file inside the shared drive changes nothing. A file that is
  older than 120 days is not watched any more, unless it is replaced by a new version: that one counts.
- **A renamed file** shows its new name from the next hour, for 120 days. When the row names that file in its differences,
  the `check_id` changes with the name, so a tick has to be given again.
- A copy that cannot be read is named in the row of its invoice. Delete it, or replace it by a readable one, and the hint
  goes away. When a file of its row showed the invoice number, the row keeps that number and stays `CANNOT READ` until a
  readable copy comes. When its invoice is not known it has a `CANNOT READ` row of its own, which becomes `FILE GONE` then. That is
  also so when only a credit note has the number that stands in its name, or when the bill with that number is set aside or was
  finished more than 90 days ago (one day earlier already, so no file is missed in between).
- **A number that comes again after its bill is finished.** Nobody looks at a finished row (set aside, or in AutoCount for more
  than 90 days), so only the same bill joins it: date, currency, goods and total are the same wherever both show them. Any other
  bill with that number gets its own row, also a corrected version of the finished one, and also when the number in the finished
  row was emptied by hand.
- **Why there are two rows** stands in the `note` of the open one, beside any other note: "Another row with this number was set
  aside (2026-12-10, USD 50.00). Look at it before this one is approved or keyed." or "... is in AutoCount as PI-000001 (...)".
  The brackets hold what the other row shows, with its supplier when that is another name (the one before a rename). When its
  `invoice_no` was typed over or is empty, they say so first: "(it shows 70009, 2026-12-10, USD 50.00)" or "(it shows no
  number, ...)". The tick is not stopped: the approver decides whether it is the same bill once more. The note goes when the old row is put back.
- **A number that comes again while its bill is still open** joins the row. When the dates, the goods or the totals of the two
  files differ, the row says so as a difference. If it is another bill, key it by hand: this tab has one open row per number.
- **When a supplier is renamed** in `Stock suppliers`, the next check writes the new name into its open rows. A new bill that
  comes before that check is placed by what the files of those rows say, so another supplier's bill with the same number never
  joins them. A finished row keeps the old name: a copy of its bill in a new file then gets a row of its own, and the note says why. An
  open row also gets a second one when no saved reading that says whose bill it is could be opened. Set one of the two aside.
- **When a locked file is replaced by a readable one,** the bill in it says where it belongs. It stays in the row it was in only
  when it is that bill: another supplier, or another name printed on it, gives it a row of its own.
- **A corrected invoice** takes over the `CANNOT READ` row with its number. That also works after the supplier was renamed in
  `Stock suppliers`, and when the first file came from the inbox and nobody knew its supplier. A file of the old row that still
  cannot be read is named in the differences: look at it, it could be another supplier's.
- **What can be left over:** the old `CANNOT READ` row stays beside the corrected invoice when the two show another date or
  currency, when the old row was set aside, or when nobody knows the supplier of the corrected invoice either and it is not the
  same file with new content. Look at both, then tick `set_aside` in the old row. A readable bill never goes into a row that was
  set aside while nobody could read it.
- **Two bills with one number from suppliers that nobody knows** stay two rows, unless they print the same name or the same
  date. Complete `Stock suppliers`; when both were the same bill, set one row aside.
- A bill longer than about 190,000 characters is not kept: `CANNOT READ`.

## How a bill is compared

**Finding the receipts**, in this order. More than one possible answer, or none, is `CANNOT MATCH`.

1. An AutoCount purchase invoice with this supplier invoice number: the receipts it was made from.
2. The numbers typed in `use_receipts`.
3. Numbers printed on the bill (invoice, order, confirmation) that equal a receipt's or an order's number or reference.
   Through an order: the one receipt of it that is not billed yet. That is also how the bill of a second delivery is found
   when its number was noted on the first receipt only, and that one is billed already. The row then names the billed receipt,
   because the bill of the first delivery under a new number looks the same.
4. The only receipt of this supplier that is not fully billed and shares items with the bill, when it holds at least half
   of the bill's items.

**Finding the item:** barcode, then the supplier's item number inside AutoCount's item code or description, narrowed by
colour and size. When only the style fits, the whole style is compared and the row says "compared by style only".

**Bills that share a receipt.** After each bill was compared on its own, all open bills of a supplier are looked at together.
When they bill more units of an item than their receipts have left, or the same freight line, every one of them says so and
names the others. An earlier tick on one of them then stops counting. Part bills that fit together stay quiet. A bill that
AutoCount already has is taken off the receipt first, so it does not count twice. A bill that is set aside does not count.

**The differences:**

| Group | What it lists |
| --- | --- |
| Units | billed, received and ordered units of an item that are not the same. Free units count as received. Units that another invoice already bills are taken off. Open bills that together bill more than a receipt has left. An item on several lines is always named |
| Price | the price after discount against the receipt and the order, when more than half a cent (half a yen) apart |
| Items | not on the order; not found in AutoCount (and since when, when the item list is older than 48 hours: then look the item up in AutoCount); ordered but neither billed nor received |
| Money | another currency; freight or a charge that is not on the receipt; a discount on the whole bill; GST taken out of an overseas receipt; wrong or missing GST on a local bill; another total ("rounding" up to 5 cents or 5 yen, still listed). GST on a local bill may be up to 5 cents off: that is not listed |
| Trust | a number of the bill also stands on another receipt that is billed already (it may be the same bill again under a new number; what is billed after this bill was keyed does not count); the order was made after the bill; no order; no number on the bill names the receipt, only the items fit; an order number that is unknown in AutoCount (any unknown number, when only the items fit); compared by style only; copies that differ or cannot be read; no copy left in Drive; the same invoice in two rows; another company's name on the bill, when `printed_name` is empty; another bill on the same receipt that could not be compared this time; a scan; what the reader was not sure about; keyed in AutoCount, but not the same |

**Before a bill can be compared** (`CANNOT MATCH`, `WAITING FOR GOODS`, `NO SUPPLIER`, `BY HAND`, or a new bill while AutoCount's
data is too old) the differences name only what its other files say: copies with another date, goods or total, and what nobody
can read beside it, a part of its file, which may hold another bill, or a copy of it.

**An item on two lines with the same units and two prices** (a jacket billed as shell and lining) counts its units once
when what arrived or was ordered says so. The prices are then added up. The row always says what was done.

**Freight and charges** are looked up on the receipt by their amount. Only a line that is no goods counts: its code is not in
the item list (which holds stock items only) and it has one piece.

**What it cannot see**

- Two suppliers' items that share a number in their descriptions: the colour, size and the receipts narrow it, no more.
- A receipt that was counted wrong. The check believes AutoCount.
- An order that was typed from the bill itself: it always agrees. The row only says when the order is younger.
- Goods sent back to a supplier. AutoCount's purchase file stops while there is a goods return (see the
  [AR/AP runbook](autocount2-automation/arap_aging_runbook.md), "Purchase documents"), so the rows then say from when the
  data is and nothing is compared.
- An Excel sheet with misleading headings: these workflows send no layout to the reader. Such a file is `CANNOT READ`, or
  shows wrong prices as differences.
- An item that was just made in AutoCount and stands on no order or receipt: the item list comes once an hour. Until that
  file is new, one piece of such an item could also pass as the freight, when its price is exactly the freight.
- A freight code that AutoCount keeps as a stock item: the freight then always shows as "not on" the receipt.

**An AutoCount file older than 3 hours** gives no new comparison and accepts no tick. Each row's note says
"AutoCount data from <time>, not compared since". A file dated more than 10 minutes ahead is refused (`SB_AC_FILE`).

## Live steps

Nothing here is done yet. Each step needs the owner's OK. Real names, prices and file ids stay in the private store.

1. **Before anything else:**
   - AP Bills - Read Invoice, AP Approvals - Save Queue File and XB Ops Alert Email are imported, connected and **published**.
     n8n refuses to publish a workflow while one that it calls is not published.
   - Those three are the merged versions: download each from n8n and compare its steps, settings and links with the file in
     `n8n-workflows/` on `main`. Only ids, logins and the values of the settings steps may differ. Import the merged file when
     anything else does. **Keep each download** in the private store: it is the way back, and other workflows call these
     three too.
   - The two exports ran in a closed copy of our n8n version (no network, made-up data): each of the three calls once good
     and once failing, a call to a workflow that is not published, a packed file of real size and one that is cut off, and a
     Drive list of two pages. The offline tests stand in for n8n there, so this must be seen once.
     **Done on 24 Dec 2026 with n8n 3.6.4.** Do it again when a step that calls Google or another workflow changes.
   - `ac2_purchase_documents_latest.json.gz` arrives every hour ([AR/AP runbook](autocount2-automation/arap_aging_runbook.md), step PD1)
     and `stock_item_index.json.gz` too.
2. **Private folder for readings.** Make an empty folder in Drive. It will hold purchase prices, so check who can open it.
   digital@ needs edit rights there, and read rights on the shared drive.
3. **Trial Sheet.** Make a new Google Sheet, not the real one, with the tabs `Stock bills` and `Stock suppliers` and their
   headings, all 34 of `Stock bills`. Set `approve`, `set_aside` and `undo` as tick boxes: a typed "yes" or "x" does nothing. Fill `Stock suppliers`, but leave `folder_id` empty.
4. **Trial inbox.** Make an empty folder in the shared drive and copy the trial bills of the private plan into it.
5. **Import both exports.** They arrive unpublished. Connect the Google Drive login of digital@ to every HTTP step, and set
   the ids in the settings step and in the three steps that call another workflow. For the trial use the trial Sheet, the
   trial inbox, and a start date before the oldest trial bill. Then read both back: download them from n8n and compare them
   with the files in `n8n-workflows/`. Only ids, logins and settings may differ, and both must still be unpublished.
6. **Find:** open Stock Bills - Find New Invoices and click Execute. Ten files are read in one run; repeat until no row is added.
   This is the step that costs AI calls (PDFs only). Check by eye:
   - [ ] one row per invoice, also for the bills that lie there as PDF and Excel
   - [ ] currency, goods, freight, tax and total are what the paper says
   - [ ] a second run adds nothing
7. **Compare:** open the check (`post_approved` is `off`) and click Execute. For each row, open the bill, the order and the receipt in AutoCount:
   - [ ] the receipts named in the row are the right ones, or the row says `CANNOT MATCH`
   - [ ] every difference in the row is real, and every difference you find by hand is in the row
   - [ ] a bill that is already keyed says so, with its number
   - [ ] a bill that is known to agree has no difference, or only "rounding"
   - [ ] two part bills of one delivery stay quiet when they fit, and name each other when they do not
   - [ ] set a row aside and add a copy of its bill with another date: a second row, and its note names the one set aside
   - [ ] empty the `invoice_no` of that set-aside row and run both workflows: no new row, and the note stays
   - [ ] a locked PDF beside a credit note of the same number has its own `CANNOT READ` row
8. **Approve:** in one `CHECK` row copy `check_id` into `approved_check`, tick `approve` and run the check:
   - [ ] `APPROVED`
   - [ ] change one character of `approved_check` and run again: `CHECK`, and the note asks for a new tick
   - [ ] sort the tab by another column and run again: every row still holds its own result
   - [ ] type another number over one `invoice_no` and run again: one alert email with `SB_ROW_CHANGED`. Put the number back and
     run again: the row is as before
9. **Alert:** set a wrong purchase folder id and run the check. One alert email comes with `SB_AC_FILE_FIND`, the rows stay
   as they were. Put the right id back.
10. **Go live:** make the two tabs in the real Sheet, with the same headings and the three tick boxes (`approve`, `set_aside`,
    `undo`). In `Stock bills` [protect the columns of the workflow](#protect-the-columns-of-the-workflow). Fill `folder_id`, set the
    real Sheet, inbox and start date, empty the folder for readings, publish both workflows. Look at the first real row together with
    the approver.

### Protect the columns of the workflow

In the tab `Stock bills`, as `AP approvals` has it (Data, Protect sheets and ranges). `posting` and `sent_at` remember that a bill was
stopped: once a person empties them, it can be sent again.

- Leave the five columns of people and of the page open: `approve`, `approved_check`, `use_receipts`, `set_aside`, `undo`.
- Protect row 1 and, as whole columns, **all other headings of the workflow (29)**, so that only digital@ can edit them. Choose "Restrict who can
  edit this range", not "Show a warning".
- The workflows write as digital@, so they go on as before. Check that the Google login in both workflows is digital@.
- Staff can no longer sort the tab: they use a filter view (Data, Filter views).
- Where this page says to put back or type a value in one of these columns, or to delete a copied row, do it as digital@.
- *Read back:* the protected ranges, each with digital@ as its only editor. Another account that may edit the Sheet can tick `approve`, and
  is refused in `posting`.

### Live steps of the hand-over

The numbers go on from the poster's own list ([L1, L2 and L4](../autocount-ap-poster/README.md#live-steps)). Each has its own OK.

**L3, the new Compare, `post_approved` off** (nothing is handed over)

1. When the tab `Stock bills` was made before this change: keep a copy of the Sheet, then add the headings `undo`, `posting`,
   `posting_note` and `sent_at` at the right end, and make `undo` a tick box. Do this **before** both workflows are updated:
   without the headings they stop with `SB_SHEET_COLUMNS`. Older copies ignore extra columns.
   Then [protect the columns of the workflow](#protect-the-columns-of-the-workflow), also when step 10 did it before: `posting`,
   `posting_note` and `sent_at` are new.
2. Back up both live workflows, then update both from the merged exports (they share the code). Keep `post_approved` `off`. Fill in
   the three folder ids (`approved_folder_id`, `undo_folder_id`, `results_folder_id`: the folders that AP Approvals uses), the
   Google login on the ten HTTP steps, and the id of AP Approvals - Save Queue File in the step Save Queue File.
3. *Proof:* one run by hand ends well and writes a new `checked_at` into the protected column; every row as before, the new cells empty, no
   new file in `approved/`.
4. *Undo:* put the two downloads back. The four columns and the protection can stay.

**L3b, trial of the files** (trial Sheet and three empty trial folders, never the poster's own)

Use a **second copy of Compare**, not the live one: import the merged export once more, name it `TRIAL Stock Bills - Compare`, leave it
unpublished and start it by hand. Only this copy gets the ids of the trial Sheet of step 3 (with the four new headings) and of the
trial folders. The live copy keeps its settings.

- [ ] `post_approved` `on`, run Compare: bills that stay by hand say `BY HAND` with a reason you agree with; the others say nothing
- [ ] approve one: one file in `approved/`, `SENT`. Run again: no change
- [ ] open the file: the receipt lines, freight and totals are those of the bill
- [ ] untick: `WITHDRAWN`, and the file holds `"withdrawn": true`
- [ ] take a folder id away: the run ends with `SB_SETTINGS`. Put it back
- [ ] run once with no file in the three folders, and once with files in all three
- [ ] at the end: archive the trial copy, open the live Compare and see that it has the real Sheet and folders and `post_approved` `off`

**L5, `post_approved` on, the poster still in dry run** (after L4)

1. Look at the rows that say `APPROVED` now: all of them are sent with the first run. Untick those that staff are about to key.
2. Set the real folder ids and `post_approved` `on`.
3. *Proof:* over some days `DRY RUN` says "would be posted" for the bills that staff key without a change, and gives the right
   reason for the others.
4. *Undo:* `post_approved` `off`.

**L6, the first real bill** (owner's OK, for one bill)

After L5 every approved bill of a supplier already has its file at the poster, and the poster posts one bill **per run**, every 15
minutes. So the other bills go first:

1. Choose the supplier and the one bill.
2. Untick `approve` on **every other** approved bill of that supplier that is **not in AutoCount yet**, **also on one that says `WAITS` or
   `BY HAND`**: a bill that waits is sent by itself as soon as its receipt is put right. Then wait for the check at :50:
   - a bill that was sent (`SENT`, `HELD`, `DRY RUN`, `NOT POSTED`, or `BY HAND` with a time in `sent_at`) changes to `WITHDRAWN`. Wait until
     the poster's own queue folder has these files too;
   - a bill that was never sent keeps `WAITS`, or says nothing. It never says `WITHDRAWN`: do not wait for that;
   - in each of these `sent_at` is now empty or starts with `unticked after`: the check has seen it;
   - `BY HAND` with `left to staff` in `sent_at` has no valid file at the poster: there is nothing to wait for. It stays as it is while
     its reason stands.

   **Leave the bills alone that staff keyed during the trial** (`status` says `IN AUTOCOUNT`). Their files were taken back in the hour the
   check found the invoice, so the poster leaves them. Such a row keeps `DRY RUN` and the old time in `sent_at` for good, also when `approve`
   is unticked, so do not wait for a change there. One that staff keyed before its trial answer was read has an empty `posting`.
3. Look once more at the bills of this supplier that are not in AutoCount yet: only the chosen one has `approve` ticked, and only it says
   `DRY RUN`, `HELD` or `SENT`. Nobody ticks another one until step 5 is done.
4. Set the supplier to `mode` `post` in the poster.
5. *Proof:* one invoice, equal to the paper line by line. Then set the supplier back to `dry_run`, before
   another bill is ticked.
6. Try the undo on a bill that may be cancelled: its invoice keeps the number for good, and the bill is keyed by hand with an ending
   such as `-R1`.
7. *Undo:* the supplier back to `dry_run`, then `undo` on the row. It works in that `mode`, but waits while the poster's own
   setting `dry_run` is true.

**L7, supplier by supplier** (owner's OK for each): accounts confirm the first invoices. Then set the next supplier to `post`. **All
approved bills of that supplier post then, one per run, without a new tick.** Look at them first, and untick those that must not go.

**Undo of the bill check itself:** unpublish both workflows. Then hide or delete the two tabs, and delete the two workflows and the folder for
readings if they are not wanted. When one of the three called workflows was imported anew in step 1, import the download
that was kept there again, over the same workflow, publish it, and compare it once more: ids, logins and settings must be
back as they were. AutoCount and the supplier files were never touched.

## When it stops

One alert email per failed run (system `CONSIGN-INV`, fixed codes only: no supplier, number or amount). The next hourly run
goes on by itself; no bill is lost, because its file is still in Drive.

The same alert is emailed once in 60 minutes. Each of the two workflows has its own name in the alert key
(`stock_bills:find_new_invoices:<code>`, `stock_bills:compare:<code>`), so when one cause stops both, two emails come: one says
that new bills are not found, the other that the rows keep their last result.

| Code | What to do |
| --- | --- |
| `SB_SETTINGS` | a value in the settings step is missing or still a placeholder |
| `SB_SHEET_READ`, `SB_SHEET_WRITE` | Google did not answer, or the login lost access. Look again after an hour |
| `SB_SHEET_COLUMNS` | a heading is missing, renamed or doubled. Restore it |
| `SB_ROW_NOT_EMPTY` | something is typed under the last row. Move it to another tab |
| `SB_ROW_ID_TWICE` | a row was copied. Delete the copy (keep the row with the tick). Neither is updated until then |
| `SB_ROW_ID_TAKEN` | a new bill would get the id of another row, so it has no row yet. Either someone changed that row's supplier, document or invoice number (restore it from version history), or the row is there twice (delete the copy). Told every hour until the bill has a row. When `Stock suppliers` was just corrected, the next hour puts it right |
| `SB_ROWS_MOVED` | someone sorted the Sheet in the second it was written. The next hour puts results right. Compare with version history if a row looks wrong |
| `SB_DRIVE_LIST` | Google Drive gave no complete list. Look again after an hour |
| `SB_FILE_NOT_READ` | for 6 hours a new file could not be read, or its reading could not be saved: the AI service or Google Drive is down, or one of the two workflows is not published. See the runs of AP Bills - Read Invoice and AP Approvals - Save Queue File. Told once, then once a day at 09:00 |
| `SB_READING_MISSING` | a saved reading could not be opened. When it was deleted, the bill is read again within the hour, if its file is not older than 120 days. For an older one restore the reading from Drive's bin |
| `SB_ROW_CHANGED` | someone changed or emptied the `invoice_no` of a row, or changed its `document`. Its note says so. Restore the value from version history: the row then goes on by itself. When it does not, the bill has another row by now: tick `set_aside` in this one. The other rows are compared as usual |
| `SB_AC_FILE_FIND` | a file of AutoCount is not in its folder, or is there twice |
| `SB_AC_FILE_DOWNLOAD`, `SB_AC_FILE` | the file is damaged, cut off, empty or without a date, or dated in the future (check the clock of the AutoCount server). The next export writes a new one |
| `SB_STEP_NOT_RUN` | n8n could not run one of its Code steps: none was free within a minute, it took too long or the memory was full. The run stopped there and nothing wrong was written. The next hour does it again. When it goes on, look at the memory of the n8n server and restart n8n |
| `unexpected_error` | a step failed without a code of its own. A packed AutoCount file that cannot be unpacked at all gives this one, from the step Unpack File: the next export puts it right. The same when n8n could not run the step before it, Name As Packed File: the next hour does it again. Else open the run named in the email |
| `SB_QUEUE_LIST` | Google Drive gave no complete list of the poster's folders. No row was updated. Look again after an hour |
| `SB_QUEUE_READ` | a file of the poster's folders could not be read. When Google gave no answer at all, no row was updated in that run. That row waits, or says that its answer could not be read. A tick that goes away is still passed on when only the answer is damaged. A row that is set aside stays open until its files can be read. When it stays, look at the poster's runs |
| `SB_QUEUE_SAVE` | a file for the poster could not be saved. The row says `NOT SENT` or `NOT TAKEN BACK`. The next check tries again. See the runs of AP Approvals - Save Queue File |
| `SB_QUEUE_TWICE` | two files with the same name lie in one of the poster's folders. The row is left alone until one is gone: move only the older one out, never both. To stop the bill, do that first, then untick `approve` and wait for `WITHDRAWN` |
| `SB_AC_FILE_OLD` | the purchase file is older than 3 hours. See the AC2 ARAP Aging task and its `purchase_documents_problem`. Told once, then once a day at 09:00 |

## Offline checks

```text
python n8n-workflows/scripts/generate_stock_bills_code.py --check
python -m unittest tests.test_stock_bills_workflows
python -m unittest tests.test_stock_bills_handover
```

After a change in `xb_stock_bills.js`, run the generator without `--check`. It also copies the block "decimal" of
`xb_bill_reader.js` and "hash" of `xb_ap_approvals.js`: edit those in their own files.
