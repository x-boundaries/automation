# Shopee and Lazada: the checks on the files

`scripts/marketplace_checks.py` reads the files of a month and the two months before it. It says when Shopee or Lazada charges something new, charges another rate, changes a file, or when money does not fit. Nothing is repaired: a person decides what each finding means.

It is started by hand on the server PC. It has no schedule, sends no email and changes no file it reads.

## What it reads

| What | Where it comes from |
| --- | --- |
| The five files of each month | [Saved by one person each month](marketplace_month_files.md) |
| SiteGiant's payment reports | The files of the weekly export visit |
| Earlier readings | The private `--records` folder of `marketplace_month_files.py` |
| The known fee names and rates | A private list, made like `config/marketplace_known_fees.example.json` |

## Start it

Only look, and write nothing:

```powershell
python scripts\marketplace_checks.py --month 2026-12 --folder "<path>\Automation Source Data\Marketplace" --known C:\private\marketplace_known_fees.json --records C:\private\marketplace_months --sitegiant <Shopee file> <Lazada file>
```

With `--out C:\private\marketplace_checks.json` the result is written to a file too. That file has order numbers, so it stays private. The screen has none.

## The checks

| Check | Something to look at |
| --- | --- |
| New or renamed fee | A charge with a name that is not on the list. When another name stopped within 14 days of it, the finding says that it is probably the new name of that one |
| Fee rates | 5 or more orders in the three months with a commission, payment fee or programme fee at no known rate |
| Changed file | A sheet or a column that is new or gone, or a day that now has another amount than in an earlier reading |
| Adds up | One of the [five checks of the month](marketplace_month_files.md#part-3-the-check) does not add up |
| Balance at the start | A month does not start with the balance that the month before ended with |
| Two sources | The platform's file and SiteGiant show another payout, for 5 or more orders or S$20.00 or more in a month |
| Share of a fee | In a whole week, affiliate commission took 3 points more of the sales than usual and at least S$300.00 more, or shipping 1.5 points and S$200.00 more. Usual is the middle of the six weeks before |

- **A rate** is the fee divided by the price less our own vouchers. For Shopee the price has the rebate that Shopee pays. For Lazada what Lazada adds to a voucher does not count, and each item is checked by itself when Lazada's own file is there.
- **A rate fits** when the fee is within 10 cents or 0.25% of the price. Orders under S$20.00 and orders with a refund are not compared.
- **Two sources** compares an order from its 40th day, because fees and returns come late. What Shopee booked after the payout is a known reason: SiteGiant shows only some of it.
- **Share of a fee** needs 20 orders in the week, and six whole weeks before it.

## What the words mean

| Word | What to do |
| --- | --- |
| `OK` | Nothing |
| `LOOK AT THIS` | Read the finding: it has the problem, the month, the platform and the money |
| `NOT CHECKED` | The words behind it say why, for example a missing file. It is never counted as OK |

Exit codes: 0 everything OK, 1 something to look at, 2 not everything was checked, or stopped.

## After a finding

1. **A new fee:** find out on the seller site what it is for. Then put its name on the private list. Month names, dates and numbers in a name do not count, but a rate (`5%`) and a cap (`$30`) do.
2. **A new name in Lazada's report:** `marketplace_statements.py` has to know what kind of fee it is, so that needs a change of the program. Until then the money of that month is `NOT CHECKED`.
3. **A new rate:** put it on the list with the first day of the orders that have it. When two rates are right at the same time, both stand in one step.
4. **A fee charged twice, or another amount than SiteGiant:** ask the platform. The order numbers are in the `--out` file.
5. **A changed column or sheet:** `marketplace_statements.py` or `marketplace_sitegiant.py` has to learn it first.
6. **Another balance or a changed day:** save the files of that platform again.

## Not checked yet

- **Lazada's balance at the start:** Lazada gives its balance list from January 2027 on, and nobody has seen one. The check says so until the list is there and shows the balance after each line.
- **Shopee's and Lazada's charges beside the orders, such as advertisements:** only those that go through the balance list are seen.
