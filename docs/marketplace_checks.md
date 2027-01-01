# Shopee and Lazada: the checks on the files

`scripts/marketplace_checks.py` reads the files of a month and the two months before it. It says when Shopee or Lazada charges something new, charges another rate, changes a file, or when money does not fit. Nothing is repaired: a person decides what each finding means.

A check says `OK` only when it looked at everything in the table below. The words behind it say how much that was.

It is started by hand on the server PC. It has no schedule, sends no email and changes no file it reads.

## What it reads

| What | Where it comes from |
| --- | --- |
| The five files of each month | [Saved by one person each month](marketplace_month_files.md) |
| SiteGiant's payment reports | The files of the weekly export visit |
| Earlier readings | The private `--records` folder of `marketplace_month_files.py` |
| The known fee names and rates | A private list, made like `config/marketplace_known_fees.example.json`. It has every name that had money up to now |

## Start it

Only look, and write nothing:

```powershell
python scripts\marketplace_checks.py --month 2026-12 --folder "<path>\Automation Source Data\Marketplace" --known C:\private\marketplace_known_fees.json --records C:\private\marketplace_months --sitegiant <Shopee file> <Lazada file>
```

With `--out C:\private\marketplace_checks.json` the result is written to a file too. That file has order numbers, so it stays private. The screen has none.

## The checks

| Check | Something to look at |
| --- | --- |
| New or renamed fee | A charge with a name that is not on the list: in Shopee's balance list, the amount columns of its income file and the sheet `Service Fee Details`, and in Lazada's income report. A column that was always 0 and now has money counts too. When another name stopped within 14 days of it, the finding says that it is probably the new name of that one |
| Fee rates | 5 or more orders in the three months with a commission, payment fee or programme fee at no known rate |
| Changed file | A sheet or a column that is new or gone, or a day that now has another amount than in an earlier reading. SiteGiant's payment reports of all three months are looked at too |
| Adds up | One of the [five checks of the month](marketplace_month_files.md#part-3-the-check) does not add up |
| Balance at the start | A month does not start with the balance that the month before ended with |
| Two sources | The platform's file and SiteGiant show another payout, for 5 or more orders or S$20.00 or more in a month |
| Share of a fee | In a whole week, affiliate commission took 3 points more of the sales than usual and at least S$300.00 more, or shipping 1.5 points and S$200.00 more. Usual is the middle of the six weeks before |

- **A rate** is the fee divided by the price less our own vouchers. For Shopee the price has the rebate that Shopee pays. For Lazada what Lazada adds to a voucher does not count, and each item is checked by itself when Lazada's own file is there.
- **A rate fits** when the fee is within 10 cents or 0.25% of the price. Orders under S$20.00, orders with a refund and cancelled orders are not compared. The words behind the check count them.
- **Fee rates takes each order once:** from the platform's file, or from SiteGiant when that file does not have the whole price of the order.
- **Fee rates and Two sources are `OK` only** when the platform's file covers the month and SiteGiant's report was made after the month ended.
- **SiteGiant's Lazada report counts for a month only when it was made at least 5 days after the month ended**, so on the 5th of the next month or later. It has an order only once Lazada booked its price, up to 4 days after the order. Until then Fee rates, Two sources and Share of a fee say `NOT CHECKED`. The Shopee report has each order from its first day, so the 1st is enough.
- **A Shopee order that waits for its payout** makes Fee rates, Two sources and Share of a fee `NOT CHECKED`. SiteGiant shows its total from the first day, but no payout, fee or refund yet. Cancelled and lost orders do not wait. In a week with fewer than 20 orders nothing is compared, so there it does not matter.
- **An order counts in the month it was made.** One from before the first month counts in the month it was paid, for its programme names and its rates. Two sources and Share of a fee leave it out: the run of its own month looks at it.
- **A line that nobody knows on Shopee's sheet `Adjustment`** makes New or renamed fee, Fee rates, Adds up and Two sources `NOT CHECKED`, in the month of the line. In the month of its order too, but not for Adds up.
- **Two sources** compares an order from its 40th day, because fees and returns come late. What Shopee booked after the payout is a known reason: SiteGiant shows only some of it. An order that only SiteGiant shows as paid counts when Shopee's files go on to the day of SiteGiant's report.
- **Changed file** compares the days that an earlier reading had in full. The last day of an earlier file can be half a day, so it counts only when the total of that month was `OK` then. A list that was refused then, for example because a line was missing, is not compared at all. A day that no earlier reading had is `NOT CHECKED`. To compare it next time, run `marketplace_month_files.py` with `--records`.
- **Share of a fee** looks at the weeks that end in the month. It needs 20 orders in the week, and six whole weeks before it. Weeks with fewer orders are counted, not compared.

## What the words mean

| Word | What to do |
| --- | --- |
| `OK` | Nothing |
| `LOOK AT THIS` | Read the finding: it has the problem, the month, the platform and the money |
| `NOT CHECKED` | The words behind it say why, for example a missing file. It is never counted as OK |

Exit codes: 0 everything OK, 1 something to look at, 2 not everything was checked, or stopped.

## After a finding

1. **A new fee:** find out on the seller site what it is for. Then put its name on the private list, under the file it is in. Month names, dates and numbers in a name do not count, but a rate (`5%`) and a cap (`$30`) do.
2. **A name in Lazada's report that the program does not know:** `marketplace_statements.py` has to learn what kind of fee it is too. Until then `Adds up` says `NOT CHECKED` for that month. The same goes for a line of Shopee's sheet `Adjustment`: the private list does not help there.
3. **A new rate:** put it on the list with the first day of the orders that have it. When two rates are right at the same time, both stand in one step.
4. **A fee charged twice, or another amount than SiteGiant:** ask the platform. The order numbers are in the `--out` file.
5. **A changed column or sheet:** `marketplace_statements.py` or `marketplace_sitegiant.py` has to learn it first.
6. **Another balance or a changed day:** save the files of that platform again.

## Not checked yet

- **Lazada's balance at the start:** Lazada gives its balance list from January 2027 on, and nobody has seen one. The check says so until the list is there and shows the balance after each line.
- **Three quiet days in a row in Lazada's report** are not named as missing, because Lazada has no line on some days. With its balance list, `Adds up` shows a statement that is missing.
- **Lazada's lines in its balance list** are looked at by `Adds up`, not by `New or renamed fee`. A kind that nobody has seen is `NOT CHECKED` there.
- **The payout of an order that is paid more than two months late** is not compared with SiteGiant's: the run of its month says that it has no payout yet, and a later run looks only at its fees.
- **Days that SiteGiant's report leaves out:** the report does not say which days it covers. Export whole months.
- **Shopee's and Lazada's charges beside the orders, such as advertisements:** only those that go through the balance list are seen.
