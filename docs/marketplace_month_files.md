# Shopee and Lazada: the five files of each month

Each month one person saves five files from the seller sites. They show what Shopee and Lazada paid us, and the accountant needs them to match the payouts with the bank statement. The first month is December 2026.

- **When:** from the 3rd to the 7th of the next month. Not earlier: Lazada pays for the last day of the month one day later
- **How long:** about 25 minutes the first time
- **Login:** your own Seller Centre login. No program signs in for you

[Part 1](#part-1-save-the-files) is for the person who saves the files, [part 2](#part-2-the-list-of-payouts) for the accountant, [part 3](#part-3-the-check) for whoever starts the check.

## Part 1: save the files

### Three rules

1. **Do not open and save a file in Excel.** Excel rounds the long order numbers. To look inside, open a copy.
2. **Keep the names of the table.** The check finds the files by their names.
3. **Never put a bank statement in this folder.**

### December 2026

| # | Where | Dates to choose | Name of the file | Folder |
| --- | --- | --- | --- | --- |
| 1 | Shopee: **Finance > My Income**, part **Income Statements**, **More** | Month: December 2026, then **Download** | `monthly_report_20261201.pdf` | `Shopee` |
| 2 | Shopee: **Finance > My Income > Released** | 25 November to 31 December 2026, then **Export** | `Income.released.sg.20261125_20261231.xlsx` | `Shopee` |
| 3 | Shopee: **Finance > My Balance > Transactions** | 25 November to 31 December 2026, then **Export** | `my_balance_transaction_report.shopee.20261125_20261231.xlsx` | `Shopee` |
| 4 | Lazada: **Finance > My Income > Income Overview > Released** | 1 to 31 December 2026, then **Download > Order details** | `Lazada_IncomeReport_Dec2026.csv` | `Lazada` |
| 5 | Lazada: **Finance > My Balance** | **25 November 2026 to 2 January 2027**, then **Export > Transactions details** | `Lazada_MyBalance_Dec2026.xlsx` | `Lazada` |

Both folders are in `Automation Source Data/Marketplace`.

- **Shopee** is at [seller.shopee.sg](https://seller.shopee.sg). It names the files itself. It may ask for your password again.
- **Lazada** is at [sellercenter.lazada.sg](https://sellercenter.lazada.sg). Give the files the names above, and keep the ending Lazada gives, `.csv` or `.xlsx`.
- **Why 25 November for Shopee:** the files we have end on that day, and their last day is not whole.
- **Why file 5 is longer than the month:** Lazada pays each day's sales into the balance on the next day, so the money of 31 December arrives on 1 January. And the check needs a line from before the month, or from its first day, to know that nothing is cut off.

### Every month after that

- **Files 1 to 4:** from the first to the last day of the month.
- **File 5:** from the 25th of the month before to the 2nd of the next month. The name still has the month itself, as in `Lazada_MyBalance_Jan2027.xlsx`.

### The five screens

The two Lazada screens are from a guide of another country, so the words can be a little different. **On 4 January, take one screenshot of each screen** before you press the last button. Cover names of buyers and bank account numbers. When a button is not there, take a screenshot too and tell us.

1. **Shopee, Income Statements**

   > SCREENSHOT 1 GOES HERE (January 2027): the list of months, with Download

2. **Shopee, Released**

   > SCREENSHOT 2 GOES HERE (January 2027): the two dates and Export

3. **Shopee, My Balance**

   > SCREENSHOT 3 GOES HERE (January 2027): the two dates and Export

4. **Lazada, Income Overview**

   > SCREENSHOT 4 GOES HERE (January 2027): the dates, Download and Order details

5. **Lazada, My Balance**

   > SCREENSHOT 5 GOES HERE (January 2027): the dates, Export and Transactions details

### When a file has to be saved again

Save it with the same name. When the old one is still there and the new one ends in ` (1)`, leave both: the newest counts, and the check names the one it did not use.

## Part 2: the list of payouts

The check makes `<month>_XB_Marketplace_Payouts_v1.csv`, for example `2026-12_XB_Marketplace_Payouts_v1.csv`. It has one line for each time Shopee or Lazada sent money to the bank.

| Column | Who fills it |
| --- | --- |
| Date, Platform, Reference, Amount per platform | The check |
| Amount per bank, Difference, Matched (Y/N) | The accountant |

- **A list is never written over.** When a withdrawal is new, changed or gone, there is a new list with `_v2`, and the screen names every one of them. Go on in the newest list and copy what you typed for the lines that are the same.
- **When only a line without an amount changes,** for example because Shopee's PDF came a day later, the list stays as it is, and the screen says what is not sure now.
- **A minus amount** is a Shopee withdrawal that came back into the balance. How Lazada shows one is not known yet, so the check stops at it.
- **A line without an amount** says what is not sure:

| Reference starts with | What it means |
| --- | --- |
| `NOT IN THIS LIST` | The withdrawals of this platform are not here, and why, for example because a file is missing |
| `NOT COMPLETE` | The platform has a new kind of line, which may be a withdrawal too |
| `NOT PROVEN YET` | The withdrawals are here, but the month's total is not checked or does not add up |

## Part 3: the check

`scripts/marketplace_month_files.py` is started by hand, on the server PC. It has no schedule, sends no email and never changes one of the five files.

Only look, and write nothing:

```powershell
python scripts\marketplace_month_files.py --month 2026-12 --folder "<path>\Automation Source Data\Marketplace"
```

Look, and make the list. `--records` is a private folder in the backup. It keeps days, sums and withdrawals, so that the next reading can say what changed. It has no order numbers:

```powershell
python scripts\marketplace_month_files.py --month 2026-12 --folder "<path>\Automation Source Data\Marketplace" --list-to "<path>\Automation Source Data\Marketplace" --records C:\private\marketplace_months
```

| Check | OK means |
| --- | --- |
| Monthly statement and balance list | The total in Shopee's PDF is the order income of the balance list, to the cent |
| Income file and balance list, day by day | Both have the same order income on every day of the month |
| Every order | For each Shopee order, price, vouchers and fees add up to what was paid out |
| The balance | Start + order income + other lines - top-ups - withdrawals = end, with no line missing |
| Daily statements and My Balance | Each of Lazada's daily statements arrived in the balance in full, and nothing arrived without a statement |

| Word | What to do |
| --- | --- |
| `OK` | Nothing |
| `NOT CHECKED` | The words behind it say why: a file is missing or has something nobody has seen, or days are not covered. It is never counted as OK |
| `DOES NOT ADD UP` | Do not close the month. Save the files of that platform again. When it stays, look at the day it names |

Exit codes: 0 everything OK, 1 something does not add up, 2 not everything was checked, or stopped.

- **New fees, other rates and changed files** are found by [the checks on the files](marketplace_checks.md), which read the same folder.
- **Read a month again whenever files were saved again.** The same command says what changed for each day, and makes a new list only when a withdrawal is new, changed or gone. When a platform could be read last time and not now, nothing is written.
- **The last day of the Shopee files** counts only when the PDF has the same total. The PDF is made after the month has ended. It proves the order income only: a withdrawal late on the last evening is missing when the balance list was saved before the month was over. So save from the 3rd.
- **`My Balance starts on` or `ends on`** (file 5): save it again with the dates of part 1.
- **The PDF** is read with `pdftotext`, which comes with Git for Windows. Without it the total is `NOT CHECKED`.
- **`nobody has seen these headings yet`** (file 5): nobody had saved a My Balance list from Lazada when this was built, so its headings are assumed. Any other heading stops the check, because it could say that a line does not count, such as a failed withdrawal. In `scripts/marketplace_statements.py`, put the real headings into `LAZADA_BALANCE_COLUMNS`, the real words for a payment and a withdrawal into `LAZADA_BALANCE_KINDS`, and a heading that changes nothing into `LAZADA_BALANCE_NOT_NEEDED`, after someone has looked at what it holds.
- **`a withdrawal without a minus`** (file 5): look in Lazada whether this is money to the bank or money that came back, before the reader is changed.
