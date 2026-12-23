# AP Bills - Read Invoice

Reads one supplier invoice file and gives back one fixed form: who, which invoice, every line, freight, discount, tax
and total, plus a list of everything that does not add up. An Excel file is read by its column headings, without AI. A
PDF or a scan is read by the AI service. Every check is done by code, never by the AI.

Status: **built, off**. One inactive n8n export with no logins in it. It was never run in n8n and never called the AI
service. Real PDFs were not tried yet: that needs the AI login ([Before the first use](#before-the-first-use)).

```text
another workflow --> AP Bills - Read Invoice --> Excel: headings -------------------------> checks --> form
  (one Drive file)                          \--> PDF or scan: AI (cheaper model) --> checks --> form
                                                                   |-- a check fails: stronger model, once
```

It never writes to AutoCount, Google Drive or a Sheet, and it never moves or renames the file. The caller decides what
to do with the form. The planned caller is the stock bill check, which is not built yet.

## Files

| File | What it is |
| --- | --- |
| `n8n-workflows/ap_bills_read_invoice.workflow.json` | the workflow (sub-workflow, no trigger of its own) |
| `n8n-workflows/shared/xb_bill_reader.js` | the reading code. Edit it here, never in n8n |
| `n8n-workflows/scripts/generate_bill_reader_code.py` | copies that code into the workflow (`--check` in CI) |
| `tests/test_ap_bills_read_invoice_workflow.py` | runs the whole workflow offline with made-up invoices |

The Excel part (`xbReadSheet`, blocks `decimal` and `sheet`) knows nothing about invoices, so the shipment file import
can read the same supplier files with it.

## What goes in

| Input | Meaning |
| --- | --- |
| `file_id` | Google Drive id of one real file (PDF, .xlsx or .xls; not a Google Sheet) |
| `file_name` | its name, used only to compare the invoice number |
| `alert_on_failure` | send `false` only when the caller tries again and alerts by itself. Anything else means: send the alert |

Send one file per call.

## What comes out: `xb.bill_read.v1`

One form per invoice. **An Excel file with three invoice numbers gives three forms** with the same `file_id`. Amounts and
quantities are text with a decimal point (`"1234.50"`). An empty text means "not in the file": nothing is guessed.

| Field | Meaning |
| --- | --- |
| `outcome` | `read`, `cannot_read` (this file will never work as it is) or `failed` (a step was down: read it again later) |
| `reason` | why, when the outcome is not `read` (tables below) |
| `file_id`, `sha256` | the file and its fingerprint |
| `read_from` | `spreadsheet`, `text` (PDF with its own text) or `picture` (scan) |
| `document_type` | `invoice`, `credit_note` or `other` |
| `supplier_name`, `registration_no`, `invoice_no`, `invoice_date`, `due_date`, `currency` | the head of the invoice. Dates are `YYYY-MM-DD` |
| `references` | order and confirmation numbers, `{label, value}` |
| `lines` | `{no, supplier_item, barcode, description, colour, size, quantity, unit, unit_price, discount, amount}`. `discount` is money off the whole line. One item on two lines stays two lines |
| `charges` | `{kind, description, amount}`, kind `freight`, `insurance`, `handling` or `other` |
| `goods_total` | the sum of the line amounts, after line discounts |
| `discount_total` | money off the whole invoice. `0.00` when the printed discount only repeats the line discounts |
| `tax_amount`, `total`, `printed_pieces` | as printed. Excel files usually print no money total, so `total` is then empty |
| `printed` | the goods total and discount exactly as printed |
| `problems` | the codes below |
| `problem_details` | where: `{code, field, line}` |
| `model` | which AI model filled in the form (empty for Excel) |

Total check: goods - discount + charges + tax = total. Currencies are never converted.

### Problems (the form is still filled in)

| Code | Meaning |
| --- | --- |
| `line_sum_off` | a line is incomplete, quantity x price - discount is not its amount, the lines do not give the goods total, or a row could not be understood |
| `total_off` | goods, discount, charges and tax do not give the total, or a PDF has no total |
| `pieces_off` | the printed piece count differs from the lines |
| `not_in_pdf` | a number, date or reference in the form is not in the PDF's own text. The AI may have made it up |
| `file_name_differs` | the file name holds another number than the invoice |
| `scan` | a page is a picture, so nothing on it can be looked up: check every line by eye |
| `cut_off` | the AI's answer hit the length limit. It is never used in part, so the form is empty |
| `headings_unknown` | the Excel headings are not known, or one heading stands twice with different numbers |

Only in `problem_details`: `barcode_not_read` (a barcode was shortened or mistyped, so it is left empty) and
`more_sheets` (only the first sheet of the Excel file was read).

What the checks cannot see: a wrong description, colour, size or supplier name, and a wrong number that stands elsewhere
in the PDF and still adds up. A scan has only the sums. A person still compares the form with the invoice.

### `cannot_read` (no alert, a person must look)

| Reason | Meaning and what to do |
| --- | --- |
| `headings_unknown` | `problem_details` names the missing column. Add the supplier's heading to `XB_SHEET_HEADINGS` in the shared file, with a test |
| `invoice_number_missing`, `no_lines`, `several_currencies` | the Excel file has lines without an invoice number, no lines, or two currencies in one invoice |
| `file_locked_or_damaged` | open the file by hand and save a copy without the password |
| `not_excel_or_pdf`, `file_too_big` (over 20 MB), `too_many_pages` (over 100) | use another copy of the invoice |
| `several_invoices` | one PDF with more than one invoice: split it |
| `cut_off`, `ai_refused`, `ai_unusable` | neither model gave a usable form: key this one by hand |

### `failed` (one alert, try again later)

| Reason | Alert key |
| --- | --- |
| `drive`: the file could not be downloaded | `ap_approvals:bill_reader_drive` |
| `ai`: the AI service gave no answer, or both answers broke off | `ap_approvals:bill_reader_ai` |
| `reader`: the request was wrong or a step broke | `ap_approvals:bill_reader_reader` |

The alert goes through `XB Ops Alert Email` (system `CONSIGN-INV`). It carries fixed words only: no supplier, number,
amount or file name. If the alert itself cannot be sent, the run fails, so it shows in red in n8n.

## How an Excel file is read

- By heading name, never by position. Extra columns and moved columns do no harm. The accepted headings are listed in
  `XB_SHEET_HEADINGS`.
- By the stored value of the cell, not what Excel shows. A barcode shown as `4.58E+12` still has all its digits.
- A barcode counts only when its check digit is right.
- The same heading twice (a second, empty currency block) is fine while the second one is empty, zero or equal.
- A row with a quantity or amount but no item and no price is a total row, and is checked against the lines.

## How a PDF is read

- The PDF is sent to the AI service (Anthropic) with fixed instructions and a fixed form. The AI has no tools.
- `Ask AI` uses the cheaper model (`claude-haiku-5-5`). When a check fails, `Ask Stronger AI` asks
  `claude-sonnet-5-6` once, and the better form is kept. `scan` alone does not cause a second call.
- The answer limit is set to 64,000 tokens; a 200-line invoice needs roughly a third of that (estimate). An answer the
  service does not call finished is never used.
- The same Excel file always gives the same form. Two AI readings of one PDF can differ, so the caller should keep the
  form by `sha256` and not read an unchanged file again.
- The models and limits are in `Reader Settings`.

The calls are plain HTTP steps and not n8n's Anthropic step, because the check needs the service's own stop reason and
the strict form.

## Before the first use

Nothing here is done yet. Each step needs the owner's OK.

1. The owner creates an API key with a spend limit and enters it in n8n (credential type **Anthropic**). Supplier
   invoices with our purchase prices then go to the AI service: check its data terms first.
2. Import the export. It stays off; a sub-workflow is published only when its caller goes live.
3. Connect the Google Drive login to `Download File From Drive`, the Anthropic login to `Ask AI` and `Ask Stronger AI`,
   and set the id of XB Ops Alert Email in `Send Ops Alert`.
4. Private trial, read only: read the PDFs named in the private plan with a small test caller. Pass means every line,
   charge and total is right on all of them. Compare a scan with the Excel copy of the same invoice.
5. Check that a wrong file id gives one alert and the outcome `failed`.

To undo: remove the caller, then unpublish and delete the workflow. Nothing else was changed.

## When it stops

1. The alert names the step: `drive`, `ai` or `reader`.
2. In n8n, open the failed run of **the caller**, then this workflow's run. n8n keeps only failed runs here, so a form
   that came back as `failed` leaves no run behind; the alert is then the only trace.
3. `ai`: check the service's status page, the key and the spend limit. `drive`: check that the file still exists and the
   Drive login works.
4. Read the file again. Reading twice changes nothing.

## Offline checks

```powershell
python -m unittest tests.test_ap_bills_read_invoice_workflow -v
```

```powershell
python n8n-workflows/scripts/generate_bill_reader_code.py --check
```

```powershell
node n8n-workflows/scripts/validate-n8n-workflows.cjs
```
