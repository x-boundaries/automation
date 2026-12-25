# Checked order list: how to use it

You drop the supplier's confirmed order in a folder. About 10 minutes later there is an Excel file with the lines ready to paste into AutoCount's purchase order screen, and a list of what to look at first. You still paste, check and save the order yourself.

## Steps

1. **Save the confirmed order** as Excel (.xlsx) or CSV. Do not change the headings.
2. **Drop it in the supplier's own folder**, inside the order folder.
3. **Wait about 10 minutes**, then open the folder **Checked** beside it. Your result is `<your file> - checked.xlsx`.
4. **Read the sheet Summary.** The lines at the top say whether everything is in the list. Compare lines, units and total with the supplier's own order, and look at **What was read** for sheets and rows that were left out.
5. **Go through the sheet Check first.** New items stand at the top, then big price changes, then the rest. Each line says why it is there.
6. **In AutoCount**, make a new purchase order and choose the supplier. Paste the lines of the sheet **Ready to paste** into the order lines. When the file holds several order numbers, there is one sheet for each: make one order per sheet.
7. **Before you save**, compare lines, units and total with the Summary. For an overseas order the tax must be 0.

As long as one of the red lines at the top of the Summary says that the column order has not been tried in AutoCount, compare every column after you paste. Until that test is done it is also not known whether the heading row must be copied too: try the lines without it first, and check that the first line arrived.

## What the Summary can say

| It says | Do |
| --- | --- |
| All ... lines are in the paste list | Paste them |
| PARTS OF THE FILE WERE NOT READ | Look under What was read. Open each sheet and row it names in your file. If there are order lines there, move them to the sheet that was read, or drop them as a file of their own |
| THE PASTE LIST IS NOT COMPLETE | Some lines are missing from it. Sort them out in Check first, or type them in by hand |
| THE TOTAL DIFFERS FROM THE SUPPLIER'S OWN | Do not save the order yet. Look for a missing or changed line in the supplier's file |
| PRICES WERE NOT COMPARED | Compare the prices with the last order yourself |
| NOT CHECKED | Do what the line below it says, for example put a heading back. The file is tried again by itself |
| NOT CHECKED YET | AutoCount's own list is too old right now, or the file is open somewhere. Close it and wait: it is tried again by itself. Still there tomorrow? Tell the automation team |
| Hidden rows that are lines too | These rows are hidden in the file but they are in the list. Check that they belong to the order |
| Taken per unit of AutoCount | Does the supplier count in boxes or sets? Then correct quantity and price first |

## What Check first can say

| Reason | Do |
| --- | --- |
| New item | Make the item in AutoCount first. If it is there but switched off, ask before you switch it on |
| Price up, or price down | The line **is** in the paste list, in yellow. Check the price against the order, and ask the supplier if you did not expect it |
| Not the same as AutoCount's code | A blank, a zero or a capital differs. Correct the code in the file if it is that item |
| The barcode was shortened by Excel | Type the whole barcode in a cell with the format Text |
| The same item is on two rows | Make it one line, or type both in by hand |
| The quantity or the price is not a number above zero | Correct it with the supplier's order beside you. "a date" means that Excel changed what was typed: set the cell to the format Number and type it again. "thousands or decimals?" means that 1.250 can be read in two ways: type 1250 or 1.25 |
| The row has more cells than the heading row | A comma inside a number moved the cells. Correct the row, or drop an Excel file instead |
| The currency is another one | Ask the supplier, or drop the file in the right folder |
| Two items in AutoCount fit, or the item is switched off | Ask who looks after the items in AutoCount |

## Good to know

- **Something changed?** Correct your file and save it in the same place. A new result replaces the old one within about 10 minutes, and so it does when the sheet Summary is gone from it. Keep your own notes somewhere else.
- **A new item was just made in AutoCount?** Wait for the next full hour, then delete the result file. A new one is made.
- **Items are found by barcode or item code only**, never by name.
- **A PDF or a scan cannot be read.** Ask the supplier for the Excel file.
- **The files hold purchase prices.** Do not share the folder.
