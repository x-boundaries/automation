# Checked order list: how to use it

You drop the supplier's confirmed order in a folder. About 10 minutes later there is an Excel file with the lines ready to paste into AutoCount's purchase order screen, and a list of what to look at first. You still paste, check and save the order yourself.

## Steps

1. **Save the confirmed order** as Excel (.xlsx) or CSV. Do not change the headings.
2. **Drop it in the supplier's own folder**, inside the order folder.
3. **Wait about 10 minutes**, then open the folder **Checked** beside it. Your result is `<your file> - checked.xlsx`.
4. **Read the sheet Summary.** The first lines say whether everything is in the list. Compare lines, units and total with the supplier's own order.
5. **Go through the sheet Check first.** New items stand at the top, then price rises, then the rest. Each line says why it is there.
6. **In AutoCount**, make a new purchase order and choose the supplier. Paste the lines of the sheet **Ready to paste** into the order lines. When the file holds several order numbers, there is one sheet for each: make one order per sheet.
7. **Before you save**, compare lines, units and total with the Summary. For an overseas order the tax must be 0.

Until the first line of the Summary stops saying that the column order has not been tried in AutoCount, compare every column after you paste.

## What the Summary can say

| It says | Do |
| --- | --- |
| All ... lines are in the paste list | Paste them |
| THE PASTE LIST IS NOT COMPLETE | Some lines are missing from it. Sort them out in Check first, or type them in by hand |
| THE TOTAL DIFFERS FROM THE SUPPLIER'S OWN | Do not save the order yet. Look for a missing or changed line in the supplier's file |
| PRICES WERE NOT COMPARED | Compare the prices with the last order yourself |
| NOT CHECKED | Do what the line below it says, for example put a heading back. The file is tried again by itself |
| NOT CHECKED YET | AutoCount's own list is too old right now. Wait: it is tried again by itself. Still there tomorrow? Tell the automation team |

## What Check first can say

| Reason | Do |
| --- | --- |
| New item | Make the item in AutoCount first. If it is there but switched off, ask before you switch it on |
| Price up | The line **is** in the paste list, in yellow. Ask the supplier if you did not expect it |
| Not the same as AutoCount's code | A blank, a zero or a capital differs. Correct the code in the file if it is that item |
| The barcode was shortened by Excel | Type the whole barcode in a cell with the format Text |
| The same item is on two rows | Make it one line, or type both in by hand |
| The quantity or the price is not a number above zero | Correct it with the supplier's order beside you |
| The currency is another one | Ask the supplier, or drop the file in the right folder |
| Two items in AutoCount fit, or the item is switched off | Ask who looks after the items in AutoCount |

## Good to know

- **Something changed?** Correct your file and save it in the same place. A new result replaces the old one within about 10 minutes, so keep your own notes somewhere else.
- **A new item was just made in AutoCount?** Wait for the next full hour, then delete the result file. A new one is made.
- **Items are found by barcode or item code only**, never by name.
- **A PDF or a scan cannot be read.** Ask the supplier for the Excel file.
- **The files hold purchase prices.** Do not share the folder.
