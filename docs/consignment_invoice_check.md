# Consignment invoice check

Checks each consignment supplier's monthly invoice against our sales report for the same supplier and month, files the invoice in the supplier's Drive folder and tells accounts the result. Workflow export: [`n8n-workflows/consignment_invoice_check.workflow.json`](../n8n-workflows/consignment_invoice_check.workflow.json), live name `Consignment Invoices - Check Against Sales Report`.

Status (26 Dec 2026): in n8n, updated to this version on 26 Dec 2026, switched off. It cannot run yet: most settings and the ids of the workflows it calls are filled in, but its seven Gmail nodes have no Gmail credential, and the two price list steps have no Google Drive credential or price list file. It goes live with the other invoice intakes on the intake mailbox ([below](#go-live-with-the-other-invoice-intakes)), which is the operations inbox today. Each live step below needs its own owner OK. Prices from the price list ([below](#prices-from-the-price-list)) are built and not live yet: they stay off for a supplier until its row has `price_source`.

## What it does

1. Every month purchasing emails each consignment supplier a `<Supplier> Sales Report <Mon YYYY>` email (for example `Example Consignor Sales Report Oct 2026`) with the month's sell-through report as an .xlsx file, with the intake mailbox in cc.
2. The supplier replies to all in the same thread with its invoice PDF.
3. Every minute the workflow looks in the intake mailbox for new emails whose subject has `Sales Report` and an attachment. For each one it reads the whole Gmail thread and decides:
   - **Check**: an invoice reply from an address listed for the supplier, with one PDF. The report is our own earlier email in the thread (same subject, no `Re:`/`Fwd:`).
   - **Note only**: an invoice email that cannot be trusted or read safely (more than one PDF, the sender failed Gmail's check, an address not listed for the supplier, an unproven forward). Only a check note is filed; accounts are still told. An email from an address not listed for the supplier, or one that failed Gmail's sender check, counts only as a reply in a thread that holds our own sales report email; on its own it is ignored, so nobody outside can make a notice by sending a PDF with a `Sales Report` subject.
   - **Ignore**: the report email itself, staff replies, replies with no PDF and suppliers not in the settings. Nothing is filed and nobody is emailed.
4. It compares the invoice with the report:
   - per item: quantity equal, unit cost before GST within S$0.01 (items match by item code, or by description when the codes do not line up);
   - invoice subtotal against the report total within S$0.05;
   - GST: 9% of the subtotal (within S$0.05) only for a supplier set as GST-registered; no GST otherwise;
   - invoice date on or after the date of our report email (the first one in the thread sent after the month ended, when a corrected file followed); SGD only;
   - the report file is named for this vendor and month, and was emailed after its month ended ([The report file name](#the-report-file-name)).
   A supplier whose prices come from the price list is checked a little differently ([Prices from the price list](#prices-from-the-price-list)). When the invoice lines cannot be read reliably, only the totals are compared and the note says so.
5. Result:
   - `MATCH`: ready to key into AutoCount (transfer the sold lines of the supplier's Purchase Consignment to a Purchase Invoice).
   - `MISMATCH`: the note lists what differs, item by item; check with the supplier first.
   - `CANNOT_CHECK`: the note says why (a scan with no text, a locked PDF, an invoice layout it does not know, report columns not found, no report in the thread...); check by hand.
6. It stores in the supplier's Drive folder the invoice PDF, `<Mon YYYY> - <Supplier> - Invoice <number>.pdf`, and a plain-text check note, `... - <RESULT>.txt`, reads both back and checks them, then sends one result to accounts through `XB Accounts Notice Email`.

7. After accounts were told, it labels the supplier's invoice email in the intake mailbox, archives it only on `MATCH`, and (while `trial_copy` is true) sends the owner one trial copy. See "After filing".

8. With `approval_rows` true, an invoice filed as `MATCH` also gets one row in the `AP approvals` Sheet, where a person approves it for posting into AutoCount (see "AP approval row" and [ap_approvals.md](ap_approvals.md)).

### The report file name

The name must say which vendor and month the report is for, so a report of another vendor, another month or a month that is still open never passes:

- **As the Hub's Consignment page saves it:** `<Vendor> Sales Report <Mon YYYY>.xlsx`, for example `Example Consignor Sales Report Oct 2026.xlsx`. Keep that name. The vendor must be the supplier's `name`, or its `report_vendor` when that is set. Capitals, underscores and a browser's ` (1)` do not matter.
- **Named by hand:** exactly one month and year (`Oct 2026` or `October 2026`), and otherwise only words of the supplier's name, `sales` and `report`, for example `Consignor sales Oct 2026.xlsx`. Words that fit another supplier in the settings as well do not count. Once `Sales Report` comes just before the month, the full name must stand before it: `Consignor Sales Report Oct 2026.xlsx` is refused as another vendor's.
- **Sent after the month:** the report email must be dated on or after the 1st of the next month, Singapore time.
- **A report inside a colleague's forward:** the day of the forward does not count, only the day our report was first emailed. The check takes the earliest day it finds: our own report emails in the same Gmail thread, and our report email as the forward quotes it (`From:`, `Date:` or `Sent:`, `Subject:`, or `On <day>, <our address> wrote:`). So forward the whole conversation, with the earlier emails under it. When there is no such day, or it is in numbers only (`05/11/2026` could be two days), the result is `CANNOT_CHECK` (`REPORT_DATE_UNKNOWN`).

Anything else gives `CANNOT_CHECK` with the reason in the note. To correct it:

1. Send the supplier the right file in the same email thread, with the subject `<Supplier> Sales Report <Mon YYYY>` (no `Re:`).
2. Ask them to reply to that email with the same invoice. The check reads the latest report in the thread, and compares the invoice date with our first report email after the month ended, so the invoice needs no new date. Do not ask for a new PDF with the same number: that is a used number, and a `MISMATCH`.
3. Gmail may start a new thread for the corrected file. The check then sees only the later email, and the result is `MISMATCH` with "The invoice is dated before our sales report was emailed". If that is the only difference in the note, the bill is right: key it by hand. It gets no approval row.

**A report that went out before its month ended** cannot be put right by a new report file alone. The invoice was made from the early report, so its date is before the first report that counts, and the result stays `MISMATCH`. Either ask the supplier for a new invoice with a new number and a new date, made after the full month's report, or key the bill by hand. The new invoice is held too, because the first one was held for the same month ([Duplicates](#duplicates)): if nothing else differs in its note, key that one by hand, and only that one.

It never writes AutoCount (the approval row only waits for a person's tick), never sends an email itself, never marks email read, deletes or trashes it or removes another label, never touches our own sales report email or a colleague's forward, never deletes a Drive file and never stores the sales report.

### Duplicates

The Drive file properties of the stored files are the record (no extra table):

- The same invoice PDF again (same supplier, invoice number and SHA-256): nothing is stored. The accounts notice is asked for again with the ref stored on the filed check note; `XB Accounts Notice Email` holds it as `NOTICE_DUPLICATE` when it was sent in the last 30 days, so accounts get one email. If the earlier run stopped before the notice went out, this sends it. If a new check of the same PDF gives another result than the filed note (for example after a settings change), the notice keeps the filed result and asks to read the filed note.
- The invoice PDF stored but no check note (a run stopped between the two uploads): the check note only, with the same ref. The other way round (the note stored, its PDF not), both are stored again, so the same note can be there twice. If the result changed in between, the new note gets its own number.
- **A stored copy counts only when its checksum matches:** each file carries the fingerprint (SHA-256) of what was sent (`consignSha256` for the PDF, `consignNoteSha256` for the note), and Google's own checksum of the stored file must be the same. A half-stored or changed copy does not count as filed: the file is stored again under the same name, next to it. So do not edit a check note in Drive; write a remark somewhere else. Before you remove a damaged note by hand, run that bill again (Run Again For One Email), so that a good note is stored next to it. Without a newer note, an older `MATCH` could count again. After that the damaged copy may go.
- Filed before with `CANNOT_CHECK`, and readable now: a new check note only.
- **The newest note of a bill counts.** A new check that gives another result than the newest note is numbered: `-r1`, then `-r2`, and so on, at the end of the note's file name and of the email's ref. So accounts get an email for each new result, also when a `MATCH` becomes a `MISMATCH` because another bill of the month was held in between. An older `MATCH` never counts again, also when the newer note was not stored: the stored PDF keeps the number of that check, and the bill is checked again. The note and the email say what was before: "could not be checked then", or the earlier result, which no longer counts.
- **The same PDF held before under another name:** when the number could not be read once and could be read the other time, the PDF is filed twice. The note and the email then say "The same PDF was also filed with its number not read, and held for a person" (or "as invoice <number>"). Before keying it, look in AutoCount whether it was keyed by hand. The result does not change: a `MATCH` stays a `MATCH`, with its approval row, so look before you approve too.
- A different PDF with an invoice number already filed for the supplier (any month): filed as `(2)`, `(3)`... and the result is `MISMATCH` with "This invoice number was already filed for this supplier with a different PDF".
  This holds for every supplier, also when the second PDF was first `CANNOT_CHECK` and is checked again, or when its first run stopped halfway.
- **One `MATCH` per supplier and month:** when another invoice number of the supplier was already filed as `MATCH` for the same sales month, the result is `MISMATCH` with "Another invoice of this supplier (<number>) was already filed as MATCH for this sales month", because each `MATCH` covers the whole month's report. When the second bill differs in something else, or cannot be checked, the note and the email say this too. Do not key the second one. Ask the supplier which invoice counts. If it is the second one, key it by hand and do not approve the first one's row (or undo its posting).
- **A held bill holds the next bill of its month:** when another invoice number of the supplier was filed for the same sales month as `MISMATCH` or `CANNOT_CHECK`, a new invoice that would be a `MATCH` becomes `MISMATCH` (`MONTH_HAS_HELD_BILL`) with "Another invoice of this supplier (<number>) was filed for this sales month and held for a person, who may have keyed it by hand". The check cannot see what was keyed in AutoCount. First look there: if the held bill was keyed, do not key this one. If it was not, and nothing else differs in the note, key this one by hand. It gets no approval row. A bill that differs in something else, or cannot be checked, says this too.
- **Everything at once:** a repeated notice of a held bill names both a used invoice number and a month that has another bill, so it is complete even when it is the first email accounts get. The repeated notice of a filed `MATCH` keeps its text, whatever other bill came later.
- For a supplier on the price list, a filed `MISMATCH` or `CANNOT_CHECK` is checked again when the list changed since ([Correct a price and check again](#correct-a-price-and-check-again)).
- A note-only email is noted once per Gmail message; running it again asks for its notice again, as above.

## Settings (in n8n only)

All settings live in the `Supplier Settings` node of the live copy. Never commit real values.

- `suppliers`: a JSON list, one row per supplier:

  ```json
  [
    {
      "name": "Example Consignor",
      "sender_addresses": ["accounts@consignor.example.com"],
      "gst_registered": false,
      "invoice_layout": "xero_v1",
      "drive_folder_id": "FOLDER_ID_OF_SUPPLIER_PURCHASE_INVOICE",
      "gmail_label": "Automation/Example Consignor",
      "report_columns": {
        "code": ["Item Code", "Item No"],
        "description": ["Description"],
        "qty": ["Qty Sold", "Qty"],
        "unit_cost": ["Unit Cost", "Cost"]
      }
    }
  ]
  ```

  - `name` must be the supplier name exactly as it appears in the email subject (case does not matter).
  - `sender_addresses`: the supplier's own addresses that send invoices (at most 10, none at our own domain).
  - `gst_registered`: `true` only if the supplier charges GST.
  - `invoice_layout`: `xero_v1` for an invoice made in Xero (the only layout so far).
  - `drive_folder_id`: the supplier's `Purchase Invoice` folder (a shared drive is fine).
  - `gmail_label`: the Gmail label name for this supplier's invoice emails (for example `Automation/Example Consignor`). Letters, digits, spaces, `&._()-` and `/` between parts; it must differ from `review_label`.
  - `report_columns`: the header names of our sales report, tried in order for each role. `qty`, `unit_cost` and one of `code` or `description` are required. A report whose headers match none of them gives `CANNOT_CHECK`, and the note lists the headers it saw, so the setting can be corrected.
  - `report_vendor` (optional): the vendor name in the report's file name, when it is not `name`. The Hub writes the vendor's full name from AutoCount, so set it when the email subject uses a shorter one.
  - `price_source` (optional): `"price_list"` takes our unit prices from the price list. Leave it out for a report that has its own cost column: the check then works exactly as before.
- `price_list_file_id`: the id of the price list Sheet. Needed only while a supplier has `price_source`; otherwise the placeholder may stay.
- `internal_domain`: our own email domain (the report sender).
- `forwarder_addresses`: colleagues whose forward of a supplier's invoice is accepted (may be empty). A forward must quote the supplier's address and the same subject, and is marked "from a forward".
- `gst_rate`: `0.09`.
- `review_label`: the Gmail label name added to an invoice email that needs a person (`MISMATCH`, `CANNOT_CHECK`). Committed value `Automation/Needs review` (not private).
- `trial_copy`: `true` (committed) sends the owner one `INTAKE_TRIAL` copy per invoice email acted on; `false` stops the copies.
- `approval_rows`: `false` (committed). `true` adds one AP approval row per invoice filed as `MATCH` (owner phrase "OK AP approvals on", [ap_approvals.md](ap_approvals.md)).

Settings that are still placeholders or not valid stop every email of the run, with one error alert; nothing is filed.

## Prices from the price list

Built, not live yet. The vendor export of the XB Performance Hub's Consignment page has four columns (`SKU`, `Description`, `Description 2`, `Quantity`) and no cost, so for a supplier with `price_source` the check takes our unit price from the consignment price list.

### The price list

One Google Sheet named `Consignment Price List` in the private Drive folder `Report/Consignment Price List`, tab `Prices`. Row 1 holds the headers, in any order:

| Column | What goes in | Example (made up) |
| --- | --- | --- |
| `vendor` | the supplier name, as in the email subject and the settings (capitals do not matter) | `Example Consignor` |
| `sku` | our AutoCount item code | `FAKE0201` |
| `unit_price` | our unit price in SGD before GST: a plain number above 0, at most 4 decimals, no `S$` and no comma | `12.40` |
| `from_month` | the first sales month the price counts for, `YYYY-MM` | `2026-12` |
| `note` (optional) | for people; the check never reads it | `new season price` |

- Set the `sku` and `from_month` columns to **Plain text** (Format, Number, Plain text) before typing, or Google Sheets may turn them into numbers and dates.
- **A price change:** add a row with the new price and its first month. Keep the old row. A sales month uses the row with the latest `from_month` that is not after it, so an item has one price per month.
- The price must equal the unit price on the supplier's Purchase Consignment in AutoCount. If they differ, the check can pass, but the AutoCount AP poster holds the bill later (`line_unit_cost_not_pc_price`).
- The whole list is checked every time. A missing or doubled header, an empty `vendor` or `sku`, a price or month in another form, or the same vendor, item and month twice stops every email that needs the list with `consign_price_list_invalid`, and nothing is filed. This also holds for a row of another vendor.

### What the check does with it

- **Sales report:** the four headers above are the defaults, so the supplier row needs no `report_columns`. Headers you do set are used instead (`code`, `description`, `desc2`, `qty`). A cost column is never read.
- **Which invoice line is which item:** by our item code, then our Description 2 (often the supplier's own code), then the description. Codes are compared without capitals, spaces, hyphens and dots. When one step fits several items, the next step chooses among those. Items that still cannot be told apart are compared together if they have the same price, and the note says so. If their prices differ, the line stays unmatched and the result is `MISMATCH`. An item that some lines name clearly may not be billed for more units than we report, whatever the other lines say. Lines that could each be several items, and share some of them, are also checked together. If there are too many ways to join them (over 1,000), the result is `CANNOT_CHECK`.
- **What must agree:** the quantity of each item, the unit price of each invoice line within S$0.01 of the list, and the invoice subtotal within S$0.05 of our quantities at list prices. GST, dates and the other rules do not change.
- **An item without a price for the month:** `CANNOT_CHECK`. The check note names the items.
- **Where a list price goes:** only into the posting lines of an approval row, which go to the private queue file the AutoCount AP poster reads. It is never in the check note, an email, an alert or the `AP approvals` Sheet, because more people may open those. The note says "unit price differs from the price list" without the figure. As with everything a run reads, n8n keeps the data of a failed run, so that data can hold the list.

### Correct a price and check again

1. Correct the price list.
2. [Run the email again](#run-one-email-again).
3. The check sees that the list changed since the filed note. It files a new note ending in `-r1` (then `-r2`, and so on) and sends accounts a new notice. A `MATCH` then also gets its approval row.

- Any edit of the Sheet counts as a change, also one of another vendor. Without a change nothing new is filed.
- A filed `MATCH` stays a `MATCH`, whatever happens to the list later.
- An invoice number that was filed with two different PDFs stays a `MISMATCH`, also when a run stopped before its note was stored: a person decides which one counts.
- The invoice email keeps its `Automation/Needs review` label after a new `MATCH`, because the check never removes labels. Take it off by hand.

## Accounts notice (the XB Accounts Notice Email sub-workflow)

The check calls `XB Accounts Notice Email` once per filed result with exactly four fields:

```json
{
  "kind": "CONSIGN_MATCH",
  "ref": "consign:Example_Consignor-INV-0042",
  "short": "Example Consignor Oct 2026 invoice ...042: MATCH",
  "lines": [
    "Consignment invoice check: MATCH",
    "Supplier: Example Consignor. Sales month: Oct 2026.",
    "Invoice number: INV-0042. Invoice date: 2026-11-05. Due date: 2026-11-12.",
    "Next step: Ready to key into AutoCount: ...",
    "Amounts and the item-by-item comparison are in the check note in Drive.",
    "Check note: https://drive.google.com/file/d/<file id>/view",
    "Invoice PDF: https://drive.google.com/file/d/<file id>/view"
  ]
}
```

- `kind`: `CONSIGN_MATCH` for `MATCH`; `CONSIGN_REVIEW` for `MISMATCH` and `CANNOT_CHECK` (the notice service copies the boss on these).
- `ref`: the notice service's duplicate key, `consign:<supplier>-<invoice number>` with any character outside `A-Z a-z 0-9 _ . + -` turned into `_` (so `Example Consignor` becomes `Example_Consignor`). A note-only email uses `consign:<supplier>-gmail-<Gmail message id>`. Two cases add a suffix so the notice is not held as a duplicate: a later PDF with an invoice number already filed (`-c2`, `-c3`...) and a new check with another result than before, or with a changed price list (`-r1`, `-r2`...). Both can apply (`-c2-r1`). The supplier part is cut at 30 characters. A ref longer than 80 characters (the notice service's limit) keeps the start of the invoice number plus `_` and 12 characters of its SHA-256, so two long numbers never share a ref. Both stored files carry the ref (`consignRef`), and a later run of the same email reuses it.
- `short`: the subject tail: supplier, sales month, the invoice number's last 3 characters and the result.
- `lines`: fixed wording made by this workflow: the result, supplier and month, invoice number and dates, the next step, what differs or why it could not be checked (plain sentences), notes such as "from a forward", and the links to the two Drive files. No amounts and no item lines: those stay in the Drive check note.
- Answer: `{ "outcome": "sent" | "held" | "rejected" | "send_failed", "reason": ... }`. `sent`, or `held` with reason `NOTICE_DUPLICATE` (this notice was already sent), counts as done. Anything else (`held` `NOTICE_FLOOD`, `rejected`, `send_failed`, no answer) stops this email, and the error alert says `consign_notice_failed`: the files are in Drive, but accounts were not told.
- The notice service owns the recipients, the subject label and test mode.

## After filing

Once the accounts notice counts as done, the supplier's invoice email (the Gmail message that brought the invoice) gets its Gmail labels and, while `trial_copy` is true, the owner gets one trial copy. Filing and the accounts notice are already done, so nothing here can undo them.

| Result | Gmail labels | Archived (`INBOX` removed) |
| --- | --- | --- |
| `MATCH` | the supplier row's `gmail_label` | Yes |
| `MISMATCH` or `CANNOT_CHECK` | `gmail_label` and `review_label` (`Automation/Needs review`) | No: it stays in the inbox for a person |

- **Only the supplier's own invoice email.** Our sales report email in the same thread is never touched. A colleague's forward of an invoice (from our own domain) is not labelled or archived either (`Label This Email` skips it); its trial copy is still sent.
- **Labels by name:** settings hold names, never ids. Each email's run lists the mailbox's labels (`List Mailbox Labels`), matches each name (exactly, else the same name in another case), creates a missing one once (`Create Gmail Label`), then makes one modify call (`Label And Archive Email`) and checks Gmail's answer (`Check Labels Applied`). Running an email again labels it again, which changes nothing.
- **Never:** marks the email read, deletes or trashes it, or removes any label other than `INBOX` (and only on `MATCH`).
- **Trial copy:** one `INTAKE_TRIAL` email through `XB Accounts Notice Email` (`Send Trial Copy`). It always goes to that sub-workflow's test recipient (the operations inbox), whatever its `test_mode` or `live_kinds` say. Six fixed lines: source `CONSIGN`, the filed result, the sales month, the invoice number's last 3 characters, the Drive link of the invoice PDF (else the check note), and the Gmail message id (last 3 characters). No amounts, no supplier name. The ref is `trial:consign-<Gmail message id>`, so running the email again is held as `NOTICE_DUPLICATE` and counts as done. Contract: [accounts_notice_email.md](accounts_notice_email.md) (Intake trial copy).
- **A problem here never stops the batch.** A failed label list, label create, modify call or unconfirmed answer is noted as a label problem; a trial copy that is not `sent` (or held as `NOTICE_DUPLICATE`) is noted as a trial copy problem. The other emails carry on. After the batch, `Report Problems After Filing` sends one `CONSIGN-INV` alert and the run ends as failed. When an email stopped as well, the same alert lists both and has the key of [When it stops](#when-it-stops). Else the key is:

| Key | Meaning |
| --- | --- |
| `run_failed:gmail_label_failed` | At least one invoice email was filed and accounts were told, but it was not labelled or archived (a trial copy problem may be listed too). |
| `run_failed:trial_copy_failed` | Every email was labelled, but at least one trial copy was not sent. |
| `run_failed:approval_row_failed` | Every email was labelled and its trial copy sent, but at least one AP approval row was not added (each listed with a fixed code). |

The alert lists the affected Gmail message ids by their last 3 characters only (at most 10, then "and N more"). What to do: nothing needs filing again and accounts were told. Label those emails by hand in the intake mailbox (archive only the `MATCH` ones), then check the intake mailbox Gmail credential (it needs the `gmail.modify` and `gmail.labels` scopes, which n8n's Gmail OAuth2 credential asks for at sign-in) and `XB Accounts Notice Email` (does it accept `INTAKE_TRIAL`?). Running the email again with `Run Again For One Email` also redoes the labels and trial copy.

## AP approval row

After the trial copy, while `approval_rows` is true, `Plan Approval Row` asks AP Approvals - Add Row for one row in the `AP approvals` Sheet, for an invoice whose filed result is `MATCH` (this check and the filed check note agree). `Check Invoice` gives each `MATCH` its posting lines: one line per sales report row with our AutoCount item code, the quantity and the unit cost before GST as exact decimal strings. A report without an item code on every row, a quantity or cost with more than 4 decimals, or more than 100 rows gets no row (`posting_problem`).

- The same email again adds no second row (Add Row answers `exists`).
- When only the totals could be compared, the row's `check_result` says `MATCH (totals only)`, as the note and the email do.
- When an invoice was filed as `MATCH` but the check run again is no longer a `MATCH` (for example after a price change), no row is added from it. Add Row only looks whether the row is there; if it is not, the alert says so with `AP_ROW_MISSING`.
- A problem never stops the batch: it is noted on the email (`approval_problem` and a fixed code), and after the batch the alert `run_failed:approval_row_failed` lists it. What each code means and what to do: [ap_approvals.md](ap_approvals.md) (Approval row problems).
- Nothing reaches AutoCount here: the row waits for a person's tick in the Sheet or on the approval page.

## Live steps

Each step needs its own owner OK, in this order.

| Step | Who | What |
| --- | --- | --- |
| B-H0 | Purchasing | Add the intake mailbox to cc on every `<Supplier> Sales Report <Mon YYYY>` email, starting with the next monthly report. |
| B-H1 | Purchasing (Drive) | Create the supplier's `Purchase Invoice` folder in the purchasing shared drive, and give its id for the settings. |
| B-L1 | Agent | Import this workflow into n8n, inactive. |
| B-L2 | Owner, then agent | Bind the Gmail (intake mailbox) credential, on the label nodes too (`List Mailbox Labels`, `Create Gmail Label`, `Label And Archive Email`), and the Google Drive credentials, and fill in the settings. |
| B-L3 | Agent | Import `XB Accounts Notice Email` inactive and bind it, then put its id in `Send Result To Accounts` and `Send Trial Copy`, and the `XB Ops Alert Email` id in `Send Ops Alert`. |
| B-L4 | Agent | One manual run on a real supplier thread, with the accounts notice sent to the owner only. Check the two Drive files and the note. |
| B-L5 | Owner | Activate the check and the accounts notice (first real recipients: the accounts inbox and the boss). |

### Switch on the price list

Built, not live yet. Nothing here switches the check itself on: it stays inactive until the go-live below.

| Step | Who | What | Undo |
| --- | --- | --- | --- |
| P1 | Purchasing | Create the `Consignment Price List` Sheet with the layout above. Fill in the first month's prices, equal to the Purchase Consignment prices. | Edit or remove rows. |
| P2 | Agent | Back up the live inactive workflow, then update it from the merged export. Keep every live setting and credential. Bind the Google Drive credential on `Read Price List Details` and `Read Price List` too: the account must be able to open the Sheet. | Restore the backup. |
| P3 | Agent | In `Supplier Settings`, set `price_list_file_id`. In the supplier's row, add `"price_source": "price_list"` and take out `report_columns`, unless its report has other headers. If the vendor's full name in AutoCount (the Hub puts it in the file name) is not the supplier row's `name`, also add `"report_vendor": "<full name>"`: without it every report from the Hub gives `CANNOT_CHECK`. | Take `price_source` out again (and `report_vendor`, if you added it) and put the old `report_columns` back: the check then reads the report's cost column as before. |
| P4 | Agent | Read back and compare: the workflow is inactive, and only the merged change and these settings differ. | - |
| P5 | Agent | At step B-L4, the manual run is on a thread whose report is the Hub's vendor export. | - |

### Update the live check: alerts that name each email, and notes that were not stored

Do this before approval rows are switched on. The older copy tells only the first of two emails that fail for the same cause
within 60 minutes, and when a newer check note was not stored, an older `MATCH` can count in its place.

**Done on 26 Dec 2026, with the whole export.** The live copy was three merged versions behind. For another time, compare the
live copy with the merged export first. What differs, apart from the private values that step 1 names, decides:

| What differs | What to take |
| --- | --- |
| Only the `parameters` of `Decide What To File` and `Report Problems After Filing` | these two steps, and no connection, setting or credential |
| Anything more, because the live copy is an older version | **the whole merged export**: every step, connection and place on the canvas. Two steps alone would mix two versions |

1. **Check first (read only).** Read the live workflow and note whether it is active. It equals the export it was last updated
   from in everything but ids, credentials, called workflow ids, the workflow's own settings and the values in `Supplier Settings`
   and `Email To Run Again`. Anything else that differs: stop and report. No run of it is going on.
2. **Back up.** Export it with the date in the file name, outside this repository, and read the copy back.
3. **Update.** Two steps: build the new version from the backup, replace the whole `parameters` of the two steps with those of
   the merged export, and nothing else. Whole export: take its steps, connections and places, and keep the private values of
   step 1 from the backup, the workflow's name too. `PUT` it. Only if it was active: then `POST /workflows/<id>/activate`, because after a `PUT` alone the
   old version keeps running. If it was inactive, leave it inactive.
4. **Read back.** The two steps, or with the whole export every step and connection, equal the merged export apart from the
   private values. Those are the same as in the backup, nothing else changed, and it is active or inactive as before. If it is active, `activeVersionId` equals the new `versionId`.

**Undo:** `PUT` the backup, activate it only if it was active, and read back. Files stored meanwhile stay as they are: the older
copy ignores the extra number on a PDF. Keep `approval_rows` at `false` until the new copy is in again.

### Go-live with the other invoice intakes

The intake mailbox is the operations inbox today; the accounts inbox may take over later. The go-live executor adds these to its steps (owner phrase "OK invoice intakes on"):

- **S0:** the intake mailbox's Gmail credential exists (name and type), and the live `XB Accounts Notice Email` accepts `INTAKE_TRIAL`. It did on 24 Dec 2026, so S0b is done; repeat it only if this check fails.
- **S0b (done; only if S0 fails):** back up the live `XB Accounts Notice Email` and update it from the merged export so it accepts `INTAKE_TRIAL`, keeping every private value, `test_mode`, `live_kinds` and its published state. Read back: the diff is the kind list, its checks and the two notes only (see [accounts_notice_email.md](accounts_notice_email.md), "Live steps" step 6). Rollback: restore the backup.
- **Trial:** the [trial with test copies](simba_invoice_intake.md#trial-with-test-copies), undone before the switch-on.
- **S2 / S5:** update the inactive import from the merged export (67 nodes), keeping its settings and credentials. `Supplier Settings` `trial_copy` = true, `review_label` = `Automation/Needs review`, and each supplier row's `gmail_label` (for example `Automation/Example Consignor`); the intake mailbox's Gmail credential on every Gmail node, the label nodes included; `Send Trial Copy` gets the id of `XB Accounts Notice Email`.
- **S8:** the `XB Daily Health` entry `REPLACE_WITH_CONSIGN_CHECK_WORKFLOW_ID` (label `consignment invoice check`) gets this workflow's id. Set the id in place in the live copy's existing `WATCH` list (no re-import). A re-import of `XB Daily Health` from main needs the daily health step HS1 (watching the nightly AC2 sales extract) first; it looks done (24 Dec 2026), so confirm it before relying on that. See [daily_health_check.md](daily_health_check.md).
- **Pass:** one `INTAKE_TRIAL` email in the operations inbox per invoice email acted on; the supplier's invoice email is labelled in the intake mailbox, and archived on `MATCH`.

## When it stops

One email that fails stops alone. `Note Stopped Email` keeps its id and a fixed code, and the other emails of the run are handled as usual. After the last one, `Report Problems After Filing` sends one email to the operations inbox through `XB Ops Alert Email` (subject `[XB alert] CONSIGN-INV ERROR <key>`) that lists every stopped email with its cause, and the run ends as failed.

`XB Ops Alert Email` sends the same key once in 60 minutes. So the key is the cause and then the last 3 characters of each email's Gmail message id (at most 15), for example `consign_gmail_read_failed:0a1.0b2`: other emails that fail for the same cause within the hour are told in an email of their own, and the same emails again are not. After 10 emails in an hour for `CONSIGN-INV` (this check and AP approvals together) there is one "too many alerts" email and no more: then look in n8n at every failed run of that hour. The causes:

| Cause | Meaning | What to do |
| --- | --- | --- |
| `consign_settings_invalid` | The settings are missing, still placeholders, or not valid. | Fix `Supplier Settings` (the n8n execution shows which field). |
| `consign_gmail_read_failed` | The thread could not be read from Gmail (or the ids in `Email To Run Again` are wrong). | Check the Gmail credential, then run the email again. |
| `consign_gmail_attachment_failed` | An attachment could not be downloaded. | Same as above. |
| `consign_drive_search_failed` | Drive could not be searched for earlier copies. | Check the Drive credential and the folder id, then run the email again. |
| `consign_price_list_read_failed` | The price list could not be read (wrong id, no access, in the bin, or not a Google Sheet with a `Prices` tab). | Check `price_list_file_id` and that the Drive credential's account can open the Sheet, then run the email again. |
| `consign_price_list_invalid` | The price list has a damaged header or row. | Open the failed execution: the error names the row and the column. Correct the Sheet, then run the email again. |
| `consign_drive_upload_failed` | A file could not be uploaded. | Check the folder access, then run the email again. A file stored before the stop is reused, not stored twice. |
| `consign_drive_verify_failed` | A stored file did not match what was sent. | Run the email again first: good copies are stored next to the damaged ones. Then remove a damaged copy by hand. |
| `consign_too_many_copies` | More than 9 PDFs for one invoice number. | Clean up the folder by hand. |
| `consign_notice_failed` | Files are in Drive, but the accounts email was not sent (or was held by the flood cap, or refused). | Fix `XB Accounts Notice Email` (or wait a day after a flood hold), then run the email again: nothing is filed twice and the notice is sent. |
| `consign_internal_fault` | The invoice PDF and its fingerprint did not arrive together (`Keep Invoice With Fingerprint`). A fault in the workflow, not in the email; nothing was filed. | Report it; run the email again once it is corrected. |
| `consign_no_result` | A step gave no result: n8n could not run it (its task runner was busy, too slow or out of memory), or did not finish the email. | Run the email again. If it keeps coming, look at the memory of the server PC and at n8n's runner. |
| `unexpected_error` | Anything else. | Open the failed execution. |
| `run_failed:several_causes` | Several emails stopped, each for its own reason. | The alert names each cause; do what this table says for each. |

**When n8n cannot run a step.** n8n then hands that step's input to the next step as if it were the result. Every step here acts only on a result that was given, so such an email is never filed, told or labelled on a wrong basis: it is listed as `consign_no_result`, or it stops at the next step that needs the result. If this happens to one of the last small steps (`Note Label Problem`, `Note Trial Copy Problem`, `Note Approval Row Problem`, `Report Problems After Filing`), the run ends there in red without an alert email of its own. The daily health check reports a failed run of a workflow it watches; run all emails of that run again.

The alert carries only the keys and causes, the last 3 characters of each Gmail message id and the n8n execution id; never an amount, a supplier or an invoice number. Failed executions are kept; successful ones are not.

### Run one email again

The Gmail trigger has already moved past a stopped email, so it is not picked up again by itself. Do not use n8n's "Retry" on the failed execution: every error goes through the alert, so a retry only repeats `End Run As Failed`. After the fix:

1. Open the failed execution (failed executions are kept) and click its first node, `Watch Mailbox For Sales Report Emails`. It lists every email of that run: take the one whose `id` ends as the alert says, and copy its `id` and `threadId`. Several stopped emails are run again one by one.
2. Open the workflow and put them in `Email To Run Again` (fields `id` and `threadId`).
3. Click `Execute workflow` on `Run Again For One Email`. It runs the same steps for that one email.
4. Put the two placeholders back (`REPLACE_WITH_GMAIL_MESSAGE_ID`, `REPLACE_WITH_GMAIL_THREAD_ID`) and save.

Running an email again is safe: the Drive records stop a second copy, and the accounts notice is asked for again with the same ref, so `XB Accounts Notice Email` sends it only if it was not sent in the last 30 days.

## Tests

`python -m unittest tests.test_consignment_invoice_check_workflow` runs the committed Code nodes with fake suppliers, fake invoice numbers, a fake price list and invoice text in the `xero_v1` layout. `python -m unittest tests.test_intake_after_filing_chain` runs the after-filing steps (labels, archive, trial copy) of this check and the Town Council intake, with the trial copies checked by the real `XB Accounts Notice Email` validator and the alerts by the real `XB Ops Alert Email` validator. `python -m unittest tests.test_consignment_whole_runs` walks the whole workflow against a made-up mailbox, Drive, price list, accounts notice and approvals Sheet: each step that talks to Google fails once, and each Code step fails to run in turn. CI runs all three in `.github/workflows/consignment-invoice-check-tests.yml`, with the offline workflow validator. The posting lines and the approval row are covered by `tests/test_ap_approvals_workflows.py` (`.github/workflows/ap-approvals-tests.yml`).
