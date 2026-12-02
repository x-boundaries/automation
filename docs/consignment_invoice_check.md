# Consignment invoice check

Checks each consignment supplier's monthly invoice against our sales report for the same supplier and month, files the invoice in the supplier's Drive folder and tells accounts the result. Workflow export: [`n8n-workflows/consignment_invoice_check.workflow.json`](../n8n-workflows/consignment_invoice_check.workflow.json), live name `Consignment Invoices - Check Against Sales Report`.

Status: built and tested offline only. Not imported, not active. Each live step below needs its own owner OK.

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
   - invoice date on or after the date of our report email; SGD only.
   When the invoice lines cannot be read reliably, only the totals are compared and the note says so.
5. Result:
   - `MATCH`: ready to key into AutoCount (transfer the sold lines of the supplier's Purchase Consignment to a Purchase Invoice).
   - `MISMATCH`: the note lists what differs, item by item; check with the supplier first.
   - `CANNOT_CHECK`: the note says why (a scan with no text, a locked PDF, an invoice layout it does not know, report columns not found, no report in the thread...); check by hand.
6. It stores in the supplier's Drive folder the invoice PDF, `<MON YYYY> - <Supplier> - Invoice <number>.pdf`, and a plain-text check note, `... - <RESULT>.txt`, reads both back and checks them, then sends one result to accounts through `XB Accounts Notice Email`.

It never writes AutoCount, never changes, labels or sends an email itself, never deletes a Drive file and never stores the sales report.

### Duplicates

The Drive file properties of the stored files are the record (no extra table):

- The same invoice PDF again (same supplier, invoice number and SHA-256): nothing is stored. The accounts notice is asked for again with the ref stored on the filed check note; `XB Accounts Notice Email` holds it as `NOTICE_DUPLICATE` when it was sent in the last 30 days, so accounts get one email. If the earlier run stopped before the notice went out, this sends it. If a new check of the same PDF gives another result than the filed note (for example after a settings change), the notice keeps the filed result and asks to read the filed note.
- The invoice PDF stored but no check note (a run stopped between the two uploads): the check note only, with the same ref.
- Filed before with `CANNOT_CHECK`, and readable now: a new check note only.
- A different PDF with an invoice number already filed for the supplier (any month): filed as `(2)`, `(3)`... and the result is `MISMATCH` with "This invoice number was already filed for this supplier with a different PDF".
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
  - `report_columns`: the header names of our sales report, tried in order for each role. `qty`, `unit_cost` and one of `code` or `description` are required. A report whose headers match none of them gives `CANNOT_CHECK`, and the note lists the headers it saw, so the setting can be corrected.
- `internal_domain`: our own email domain (the report sender).
- `forwarder_addresses`: colleagues whose forward of a supplier's invoice is accepted (may be empty). A forward must quote the supplier's address and the same subject, and is marked "from a forward".
- `gst_rate`: `0.09`.

Settings that are still placeholders or not valid stop the run with an error alert; nothing is filed.

## Accounts notice (the XB Accounts Notice Email sub-workflow)

The check calls `XB Accounts Notice Email` once per filed result with exactly four fields:

```json
{
  "kind": "CONSIGN_MATCH",
  "ref": "consign:Example_Consignor-INV-0042",
  "short": "Example Consignor OCT 2026 invoice ...042: MATCH",
  "lines": [
    "Consignment invoice check: MATCH",
    "Supplier: Example Consignor. Sales month: OCT 2026.",
    "Invoice number: INV-0042. Invoice date: 2026-11-05. Due date: 2026-11-12.",
    "Next step: Ready to key into AutoCount: ...",
    "Amounts and the item-by-item comparison are in the check note in Drive.",
    "Check note: https://drive.google.com/file/d/<file id>/view",
    "Invoice PDF: https://drive.google.com/file/d/<file id>/view"
  ]
}
```

- `kind`: `CONSIGN_MATCH` for `MATCH`; `CONSIGN_REVIEW` for `MISMATCH` and `CANNOT_CHECK` (the notice service copies the boss on these).
- `ref`: the notice service's duplicate key, `consign:<supplier>-<invoice number>` with any character outside `A-Z a-z 0-9 _ . + -` turned into `_` (so `Example Consignor` becomes `Example_Consignor`). A note-only email uses `consign:<supplier>-gmail-<Gmail message id>`. Two cases add a suffix so the notice is not held as a duplicate: a later PDF with an invoice number already filed (`-c2`, `-c3`...) and a new check after an earlier `CANNOT_CHECK` (`-r1`). The supplier part is cut at 30 characters. A ref longer than 80 characters (the notice service's limit) keeps the start of the invoice number plus `_` and 12 characters of its SHA-256, so two long numbers never share a ref. Both stored files carry the ref (`consignRef`), and a later run of the same email reuses it.
- `short`: the subject tail: supplier, sales month, the invoice number's last 3 characters and the result.
- `lines`: fixed wording made by this workflow: the result, supplier and month, invoice number and dates, the next step, what differs or why it could not be checked (plain sentences), notes such as "from a forward", and the links to the two Drive files. No amounts and no item lines: those stay in the Drive check note.
- Answer: `{ "outcome": "sent" | "held" | "rejected" | "send_failed", "reason": ... }`. `sent`, or `held` with reason `NOTICE_DUPLICATE` (this notice was already sent), counts as done. Anything else (`held` `NOTICE_FLOOD`, `rejected`, `send_failed`, no answer) stops the run with the error alert `consign_notice_failed`: the files are in Drive, but accounts were not told.
- The notice service owns the recipients, the subject label and test mode.

## Live steps

Each step needs its own owner OK, in this order.

| Step | Who | What |
| --- | --- | --- |
| B-H0 | Purchasing | Add the intake mailbox to cc on every `<Supplier> Sales Report <Mon YYYY>` email, starting with the next monthly report. |
| B-H1 | Purchasing (Drive) | Create the supplier's `Purchase Invoice` folder in the purchasing shared drive, and give its id for the settings. |
| B-L1 | Agent | Import this workflow into n8n, inactive. |
| B-L2 | Owner, then agent | Bind the Gmail (intake mailbox) and Google Drive credentials and fill in the settings. |
| B-L3 | Agent | Import `XB Accounts Notice Email` inactive and bind it, then put its id in `Send Result To Accounts`, and the `XB Ops Alert Email` id in `Send Ops Alert`. |
| B-L4 | Agent | One manual run on a real supplier thread, with the accounts notice sent to the owner only. Check the two Drive files and the note. |
| B-L5 | Owner | Activate the check and the accounts notice (first real recipients: the accounts inbox and the boss). |

## When it stops

The run stops, with one email to the operations inbox through `XB Ops Alert Email` (subject `[XB alert] CONSIGN-INV ERROR <key>`), when:

| Key | Meaning | What to do |
| --- | --- | --- |
| `consign_settings_invalid` | The settings are missing, still placeholders, or not valid. | Fix `Supplier Settings` (the n8n execution shows which field). |
| `consign_gmail_read_failed` | The thread could not be read from Gmail (or the ids in `Email To Run Again` are wrong). | Check the Gmail credential, then run the email again. |
| `consign_gmail_attachment_failed` | An attachment could not be downloaded. | Same as above. |
| `consign_drive_search_failed` | Drive could not be searched for earlier copies. | Check the Drive credential and the folder id, then run the email again. |
| `consign_drive_upload_failed` | A file could not be uploaded. | Check the folder access, then run the email again. A file stored before the stop is reused, not stored twice. |
| `consign_drive_verify_failed` | A stored file did not match what was sent. | Look at the folder; remove a damaged copy by hand, then run the email again. |
| `consign_too_many_copies` | More than 9 PDFs for one invoice number. | Clean up the folder by hand. |
| `consign_notice_failed` | Files are in Drive, but the accounts email was not sent (or was held by the flood cap, or refused). | Fix `XB Accounts Notice Email` (or wait a day after a flood hold), then run the email again: nothing is filed twice and the notice is sent. |
| `unexpected_error` | Anything else. | Open the failed execution. |

The alert carries only the key, the last 3 characters of the Gmail message id and the n8n execution id; never an amount, a supplier or an invoice number. Failed executions are kept; successful ones are not.

### Run one email again

The Gmail trigger has already moved past a stopped email, so it is not picked up again by itself. Do not use n8n's "Retry" on the failed execution: every error goes through the alert, so a retry only repeats `End Run As Failed`. After the fix:

1. Open the failed execution (failed executions are kept) and click its first node, `Watch Mailbox For Sales Report Emails`. Copy the email's `id` and `threadId`.
2. Open the workflow and put them in `Email To Run Again` (fields `id` and `threadId`).
3. Click `Execute workflow` on `Run Again For One Email`. It runs the same steps for that one email.
4. Put the two placeholders back (`REPLACE_WITH_GMAIL_MESSAGE_ID`, `REPLACE_WITH_GMAIL_THREAD_ID`) and save.

Running an email again is safe: the Drive records stop a second copy, and the accounts notice is asked for again with the same ref, so `XB Accounts Notice Email` sends it only if it was not sent in the last 30 days.

## Tests

`python -m unittest tests.test_consignment_invoice_check_workflow` runs the committed Code nodes with fake suppliers, fake invoice numbers and invoice text in the `xero_v1` layout. CI runs it in `.github/workflows/consignment-invoice-check-tests.yml`, with the offline workflow validator.
