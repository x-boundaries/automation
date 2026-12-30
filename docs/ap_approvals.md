# AP approvals (approve before posting into AutoCount)

A consignment invoice that the consignment invoice check filed as `MATCH`, and (from v2) a supplier bill of a
known payable that the invoice reader filed, gets one row in a private Google Sheet, `AP approvals`. A person approves it there (or on the approval page); only then does the AutoCount AP poster on the
AutoCount server key it as a Purchase Invoice. The poster's answer comes back into the same row. Nothing is ever
posted without a tick, and this lane never touches AutoCount itself.

Status (27 Dec 2026): **set up, off**. In n8n, Add Row and Save Queue File are published (they run only when called);
Sync and Daily Notices are switched off. Since 27 Dec 2026 Save Queue File (14:55) and Add Row (17:14) are in their current
versions, so **Add Row takes supplier bills** (nothing sends it any yet), and **Refresh Lists runs every hour** at :45 (switched on
at 17:19). Sync and Daily Notices equalled the merged exports of 26 Dec 2026. The Sheet (with its version 2 tabs) and the queue folders are in
the company shared drive since 24 Dec 2026, where a made-up consignment invoice passed the whole flow in dry run. A supplier bill
cannot yet: the poster does not read bills. The approval page is
live in the shared dashboard design, with the supplier table, since 24 Dec 2026. No real bill has gone through. In this repository: five inactive n8n exports (v2 adds `AP Approvals - Refresh Lists` and the bill rows; its
own live steps are under [v2: supplier bills](#v2-supplier-bills)), a change to the consignment check (switched off by its
`approval_rows` setting) and two new kinds in `XB Accounts Notice Email`. Every live step below needs its own owner
OK. The AutoCount AP poster is a separate lane (`autocount-ap-poster/`, its own switch-on holds).

```text
consignment check (MATCH) --> AP Approvals - Add Row --> Sheet row WAITING + pending/<row_id>.json
invoice reader (bill, v2)  --> AP Approvals - Add Row --> supplier table --> row WAITING (codes filled) or NO_SUPPLIER
every hour at :45         --> AP Approvals - Refresh Lists --> Lists tab (AutoCount creditors, accounts, tax codes)
person ticks Approve      --> AP Approvals - Sync (every 15 min) --> approved/<row_id>.json, row APPROVED
AutoCount AP poster       --> results/<row_id>.json --> Sync copies it into the row: POSTED / HELD / CANCELLED / DRY_RUN
person ticks Undo (POSTED) --> Sync --> undo/<row_id>.json, row UNDO_REQUESTED --> poster cancels the PI
every day 09:00           --> AP Approvals - Daily Notices --> accounts: what waits, what was posted
```

## The workflows

| Export | Live name | Starts | Does |
| --- | --- | --- | --- |
| `n8n-workflows/ap_approvals_add_row.workflow.json` | AP Approvals - Add Row | called by the consignment check | checks the request against the poster's rules, saves `pending/<row_id>.json` (read back), writes the row under the last row (read back) |
| `n8n-workflows/ap_approvals_save_queue_file.workflow.json` | AP Approvals - Save Queue File | called by Add Row and Sync, the [stock bills](stock_bills.md) workflows and the [item sheet reader](item_sheet_reader.md) | creates or replaces one JSON file of at most 20 MB by name in its folder, reads it back (name, folder, size, SHA-256) |
| `n8n-workflows/ap_approvals_sync.workflow.json` | AP Approvals - Sync Ticks And Results | every 15 minutes, or by hand | turns ticks into queue files and the poster's results into row statuses |
| `n8n-workflows/ap_approvals_daily_notices.workflow.json` | AP Approvals - Daily Notices | every day at 09:00, or by hand | sends `AP_APPROVE` and `AP_POSTED` through `XB Accounts Notice Email` |
| `n8n-workflows/ap_approvals_refresh_lists.workflow.json` | AP Approvals - Refresh Lists | every hour at :45, or by hand | copies the AutoCount creditors, ordinary accounts and purchase tax codes from the AR/AP export folder into the `Lists` tab (read back) |

All five use the Google Drive OAuth2 credential of the intake account (digital@) for Drive and for the Sheets API
(the Drive scope covers the Sheet's values; no separate Sheets credential). Every Drive call includes shared drives, so
the queue folders and the AR/AP export folder may be in My Drive or in a shared drive; only the folder ids in Approval
Settings say which (the live copies: [Shared drives](#shared-drives-update-the-live-copies)). Errors go through `XB Ops Alert Email`
under the consignment check's system `CONSIGN-INV`, with keys starting `ap_approvals:`. The shared Sheet and hash
code lives in `n8n-workflows/shared/xb_ap_approvals.js`; `python n8n-workflows/scripts/generate_ap_approvals_code.py`
copies it into the Code nodes (edit the shared file, never a node).

## The Sheet `AP approvals`

One spreadsheet owned by digital@ with three tabs: `Approvals` (below), `Suppliers` and `Lists` (v2, see
[The Suppliers and Lists tabs](#the-suppliers-and-lists-tabs)). The `Approvals` tab: Row 1 holds these headers (exact text, any order:
columns are found by header name, so a moved column still works; a missing or doubled header stops the run):

| Column | Who writes it | What it holds |
| --- | --- | --- |
| `row_id` | automation | `consign-` + 16 hex characters of SHA-256 of the intake key: the same invoice always gets the same row. A bill (v2): its source (`energygrid`, `simba`, `courier`, `town_council`, `ap_inbox`) + `-` + 16 hex characters of SHA-256 of source, registration number (or sender when none) and the invoice number in capitals. Never edit it. |
| `supplier` | automation | the supplier name from the consignment supplier table |
| `invoice_no`, `invoice_date`, `due_date` | automation | from the invoice (`due_date` may be empty) |
| `total` | automation | the invoice total, a decimal string such as `318.50` |
| `check_result` | automation | `MATCH`, or `MATCH (totals only)` when the invoice's lines could not be read and only the totals were compared (consignment); a bill: what the reader found |
| `pdf_link`, `check_note_link` | automation | Drive links to the filed invoice PDF and the check note |
| `approve` | people | checkbox: tick to approve this invoice for posting |
| `undo` | people | checkbox: tick on a `POSTED` row to cancel its PI |
| `status` | automation | `WAITING`, `APPROVED`, `UNDO_REQUESTED`, `DRY_RUN`, `HELD`, `POSTED`, `CANCELLED`, `NO_SUPPLIER` (v2, bills only) |
| `status_at` | automation | when the status was last set (`YYYY-MM-DDTHH:MM:SS+08:00`). A bill that Sync opened keeps the time its codes came in, the same as in its note: when the two differ, Sync closes the row again |
| `ac2_doc_no` | automation | the AutoCount PI number once posted |
| `note` | automation | what happened, in plain words, and what to do next |
| `creditor_code`, `account_code`, `tax_code` (v2) | automation, then people | a bill's AutoCount creditor, expense account and tax code, filled from the supplier table when the row is added. People may change them while the row is `WAITING` with both boxes clear (on the approval page or in the Sheet); the approval takes them as they are at the tick. Empty on consignment rows. |
| `check_flags` (v2) | automation | what the reader found odd on a bill, comma-separated: `sums_off`, `gst_off`, `not_in_pdf`, `scanned`, `supplier_mismatch`, `date_odd`, `total_jump`. On a consignment invoice only `number_too_long`, from Add Row: the invoice number has more than 30 characters, so do not approve it; accounts key it by hand |

The item lines (our item codes, quantities, unit costs) stay out of the Sheet: they are in the pending file.
Rows are matched by `row_id`, never by position. The protected columns stop staff from sorting the Sheet: use a
filter view (Data, Filter views) to sort or filter for yourself. People may add their own columns to the right; the
automation writes only `status`, `status_at`, `ac2_doc_no` and `note` (and, on a `NO_SUPPLIER` bill whose supplier was
found, `supplier` and the codes that are empty), never the ticks. Format the three code columns as plain text (Format >
Number > Plain text), so a code such as `0100-000` keeps its leading zero.

### What each status means and what to do

| Status | Meaning | What a person does |
| --- | --- | --- |
| `WAITING` | checked as MATCH, or a bill with a supplier, not approved yet | open the PDF and check note (a bill: its codes and red flags), then tick **Approve** |
| `NO_SUPPLIER`, note `No matching supplier (no_mapping)` | a bill no supplier-table row matches; it cannot be approved, and a tick on it does nothing | add a supplier-table row (approval page: **Add to supplier table**). The next sync (within 15 minutes) fills in the codes, and the one after it moves the row to `WAITING` (about 30 minutes in all), both only while the two boxes are clear. The page says so and offers nothing to add in between |
| `NO_SUPPLIER`, note `Supplier found (...) at <time>: check the codes` | the row opens for **Approve** at the next sync (about 15 minutes), so nobody approves a bill whose codes were not in the row yet. A tick that this sync finds is refused; one set in the seconds while it opens the row counts, because the codes stood there already | nothing, or correct a code in the Sheet: Sync fills in empty code cells only, so a code that somebody typed stays. So does a code that came in before the supplier table was changed: the note then says `The supplier table says ...`, the approval page shows that code under the bill's codes, also while the row is `WAITING`, and the code is changed in the row |
| `NO_SUPPLIER`, note `Supplier found (...), but a box is ticked` | a box was ticked before the row was open. That tick is never sent | clear **Approve** and **Undo**. The row opens two syncs later (about 30 minutes) |
| `NO_SUPPLIER`, note `Supplier found (...), but another sync wrote in the row while it was opened` | syncs ran at the same time (one of them very slow, or started by hand), and the row was open for a moment with codes that nobody had looked at, or with a tick that was refused already. Such a tick is never sent | clear **Approve** if it is ticked. The row opens again within two syncs, with the codes that stand in it |
| `NO_SUPPLIER`, note `No matching supplier (creditor_missing)` | the supplier table sends the bill to a creditor that is not an active AutoCount creditor | ask accounts to create the creditor in AutoCount (it reaches the `Lists` tab within about an hour), or point the supplier-table row at the right creditor. Then as above |
| `APPROVED` | the approved file is written; the poster picks it up on its next run | nothing (unticking Approve does not withdraw it) |
| `DRY_RUN` | the poster is in dry run: it says whether it would post or hold; nothing was posted. The approval stays: once posting is on, the poster posts it without a new tick | nothing; read the note |
| `HELD`, note `Held (...)` | a check failed before AutoCount was called (reason codes in the note); the poster keeps the approval and checks it again on every run | fix the cause (for example the supplier or item mapping in AutoCount): the poster then posts it by itself and the row turns `POSTED`. Ticking again changes nothing. To drop a held invoice for good, ask the automation owner |
| `HELD`, note `Held (...)` with `invoice_no_too_long` | the supplier invoice number has more than 30 characters, the most AutoCount takes, so the poster can never post it | ask accounts to key the bill into AutoCount by hand, then ask the automation owner to drop the row. Ticking again changes nothing |
| `HELD`, note `Held (approved_file_unreadable)` | the poster could not read the approved file of this tick twice in a row, so nothing was posted. The row stays so when the file is then missing from the poster's folder. There was one alert, `AP_APPROVED_FILE_UNREADABLE` | nothing on the row: the poster tries again on every run and posts the invoice once it can read the file. The automation owner looks at Google Drive on the AutoCount server |
| `HELD`, note `Held (ac2_login_refused)` | AutoCount refused the poster's login (no free seat, or the login failed). After that the poster makes no AutoCount login until its night run, just after midnight, so every approval waits for tonight | nothing: the poster tries it again by itself tonight. Ticking again changes nothing |
| `HELD`, note `Not posted (...)` | AutoCount or the poster's link to it refused this approval (for example a closed period, a credit limit, or an AutoCount update); the poster never tries this approval again | fix the cause (ask accounts if unsure), then clear **Approve**: at the next sync the row goes back to `WAITING` with the note `Ready to approve again (last try not posted: <reason codes>)`, and a new **Approve** sends it again |
| `POSTED` | the PI is in AutoCount (`ac2_doc_no`) | check it in AutoCount; tick **Undo** only to cancel it |
| `UNDO_REQUESTED` | the undo file is written; the poster cancels the PI on its next run | nothing |
| `CANCELLED` | the PI was cancelled by an undo (its AP invoice is cancelled with it); the row stays `CANCELLED` | AutoCount keeps the supplier invoice number on the cancelled PI and refuses it again, so the poster holds a new **Approve** of this row (`supplier_invoice_no_used_by_cancelled`). To re-enter the invoice, ask accounts to key it into AutoCount by hand with a suffix on the supplier invoice number (for example `-R1`), then ask the automation owner to drop the row |

A `POSTED` row whose undo was refused keeps `POSTED` with the note `Undo refused (<reason>)`: clear **Undo**, wait
until the note is back to `Posted into AutoCount.` (the next sync), then tick it again to retry. A box cleared and
ticked again between two syncs counts as never cleared. Ticking both boxes, or **Undo** on a `WAITING` row, only sets a note.
**Undo** ticked on a row at `APPROVED`, `HELD` or `DRY_RUN` waits, without a note: Sync sends it at the first run after the row
turned `POSTED`. It can also be sent while the Sheet still shows one of these: when the bill was already posted but a save or
a Sheet write failed. Sync follows that undo like any other: the row turns `UNDO_REQUESTED`, then `CANCELLED`, or it goes back to
`POSTED` with its number when the poster refused the undo.

## The Suppliers and Lists tabs

v2 (owner decisions INT-AUT197-002 and -004). Each tab's row 1 holds its headers (exact text, any order).

`Suppliers` (the supplier table: which AutoCount creditor, account and tax code each kind of bill posts to; anyone
who can approve may edit it, on the approval page or in the Sheet; accounts create the creditors themselves in
AutoCount):

| Column | What it holds |
| --- | --- |
| `source` | `energygrid`, `simba`, `courier`, `town_council`, `ap_inbox` (the AP inbox Drive folder), or `consignment` |
| `match_value` | the registration number printed on the bill, or the sender address; compared without case or spaces. Empty: every bill of that source. An `ap_inbox` row must have one |
| `supplier_label` | the supplier name written into the Sheet row (2 to 60 characters) |
| `handling` | `post` for bills; `consignment` on the `consignment` rows, which only document the consignment path (they never change a consignment row) |
| `creditor_code`, `account_code`, `tax_code` | the AutoCount codes a bill gets when its row is added (`tax_code` for lines with GST) |
| `nontax_code` | the tax code for lines without GST. Optional, but a bill with such a line is not sent for posting until its row has one (note `Not sent for posting: ...`) |
| `note` | for people; never read |

A bill matches the rows of its source whose `match_value` equals its registration number or sender, or is empty.
Exactly one matching row: the bill gets its codes. None: `NO_SUPPLIER (no_mapping)`. Two or more: nothing is
written and the alert is `AP_SUPPLIER_AMBIGUOUS`. From Sync the alert also gives the bill's row id, last 3 characters
only; from Add Row it has the code only (the bill has no row yet). Neither names the supplier-table rows: look for the
rows of that source that match the bill. Remember that a bill carries both its sender and its registration number, so
a row that matches by sender and one that matches by registration number can both match it. A damaged row a bill would match gives
`AP_SUPPLIERS_INVALID`. Format the code columns as plain text here too.

`Lists` (written every hour at :45 by AP Approvals - Refresh Lists, never by people): `creditor_code`,
`creditor_name`, `creditor_active`, `account_code`, `account_name`, `account_type`, `account_active`, `tax_code`,
`tax_rate`, `tax_description`, `as_at`. The three lists sit side by side, one code per row, from three CSV files in
the AR/AP export folder (`ac2_folder_id`): `ap_parties_latest.csv` (code, name, active), `ac2_accounts_latest.csv`
(code, name, type, active) and `ac2_tax_codes_latest.csv` (code, rate, description), each found by exact name,
exactly one of each. The hourly AR/AP export on the AutoCount server writes all three
([Lists for AP approvals](autocount2-automation/arap_aging_runbook.md#lists-for-ap-approvals)): every creditor,
the ordinary accounts (no customer, supplier or header account) and the active purchase tax codes. A creditor counts as active only when
`creditor_active` is `TRUE`.

The `Lists` tab is what Add Row, Sync and the page check codes against. If its header is wrong, bills stop (no bill
row is added or approved; alert `AP_LISTS_COLUMNS`) while consignment rows carry on. But Add Row and Sync read the
`Approvals`, `Suppliers` and `Lists` tabs in one batch, so a missing or renamed `Suppliers` or `Lists` tab stops them
for every row, consignment included, with the alert `AP_SHEET_READ_FAILED`: put the tab back under its exact name.
(The page is different: it still approves consignment invoices without those tabs.)

## The queue files (the contract with the AutoCount AP poster)

A private Drive folder owned by digital@ with four subfolders, synced to the AutoCount server (the poster's
`queue_root`): `pending/`, `approved/`, `undo/`, `results/`. Contract: `autocount-ap-poster/README.md`, "The file
contract". The poster reads `approved/` and `undo/` and writes `results/`; n8n writes the other three and reads
`results/`.

- `pending/<row_id>.json` (Add Row): `{ schema: "xb.ap_posting.pending.v1", row_id, created_at, payload, payload_sha256 }`.
  The payload: `supplier` (the supplier key: the supplier name lowercased, other characters as `-`), `creditor_name`,
  `invoice_no`, `invoice_date`, `due_date` (left out when the invoice has none), `currency` `SGD`, `check_result`
  `MATCH`, `lines` (`item_code` = our AutoCount item code from our sales report, `description`, `qty`, `unit_cost`
  before GST), `subtotal`, `tax`, `total`, `pdf_sha256`, `drive_link`. The payload says `MATCH` also for a
  `MATCH (totals only)` row: that wording is for people, in the Sheet. Every amount and quantity is an exact decimal
  string. `payload_sha256` is SHA-256 of the canonical JSON (keys sorted, no whitespace).
- `pending/<row_id>.json` for a bill (v2): `{ schema: "xb.ap_posting.pending.v2", row_id, created_at, payload,
  payload_sha256 }`. The payload is the reader's bill request less its routing fields: `kind` `expense_ap`, `source`, `sender`, `reg_no`, `printed_supplier`, `invoice_no`, `invoice_date`, `due_date`, `currency` `SGD`,
  `lines` (`description`, `amount`, `taxable`), `subtotal`, `tax`, `total`, `pdf_sha256`, `check_flags` and the
  one `drive_link` (the bill's PDF). The codes are not in it: they live in the row until the tick.
- `approved/<row_id>.json` (Sync, on Approve): `{ schema: "xb.ap_posting.approved.v1", row_id, approved_at, payload,
  payload_sha256 }`, the stored payload unchanged. For a bill (v2): `{ schema: "xb.ap_posting.approved.v2", row_id,
  approved_at, kind: "expense_ap", codes: { creditor_code, account_code, tax_code, nontax_code }, payload,
  payload_sha256 }`: the stored payload unchanged, and the codes as they are in the row at the tick (plus the
  supplier table's `nontax_code`). A tick whose codes are not usable (not in the `Lists` tab, not active, or the
  supplier table no longer has exactly one row for the bill) writes nothing: the row stays `WAITING` with the note
  `Not sent for posting: <problem>. ...`. **That tick is used up:** the bill is never sent later by itself, even when
  the problem is fixed and Approve is still ticked. Clear Approve in the Sheet and wait for the note to change to
  `Ready to approve again (last tick not sent: ...)` (within about 15 minutes: Sync has to see the cleared box). Fix
  the problem (a code of the row on the page once Approve is clear, or in the Sheet, or in AutoCount; a supplier-table
  problem on the page's supplier table or in the `Suppliers` tab), then approve again. The same goes for a tick
  refused because the `Suppliers` or `Lists` tab could not be read. One exception: `the stored invoice data is missing
  or damaged` can be one passing Google error, so that tick stands and the next run tries it again. A new tick on a row back at `WAITING` (after a `Not posted` hold)
  writes a new `approved_at` (the poster posts each approval at most once).
- `undo/<row_id>.json` (Sync, on Undo of a `POSTED` row): `{ schema: "xb.ap_posting.undo.v1", row_id, requested_at }`.
- A save that was told as failed (alert `AP_QUEUE_FILE_NOT_SAVED`) leaves the row as it was, but the file may be there.
  The next Sync therefore looks at every approved or undo file that is newer than its row's status. An **empty** file was
  not sent: Sync writes it again if the box is still ticked. A file counts as empty only when Google lists it with size `0` and
  its download is empty too. A **whole** file counts as sent, because the poster acts on it:
  the row turns `APPROVED` or `UNDO_REQUESTED` with the file's own time, and then takes the poster's answer as usual. If the
  codes of the row or its box were changed since, the poster still acts on what was sent: the note says which codes were sent
  (also once the row is `POSTED`) and there is one alert, `AP_CHANGED_AFTER_SEND`. A file that cannot be read leaves its row
  alone: `AP_SENT_FILE_INVALID`.
- `results/<row_id>.json` (the poster): `status`, `ac2_doc_no`, `reason`, `at` and so on, plus the key of what it
  answers: `approved_at` (copied from the approved file) for a post, hold or dry-run answer, `requested_at` (copied
  from the undo file) for an undo answer (`CANCELLED`, or `POSTED` with an `undo_*` reason). A `HELD` answer also
  says `retry`: `auto` (note `Held (...)`) or `new_tick` (note `Not posted (...)`); a `HELD` answer without one of
  these is not copied (alert `AP_RESULT_FILE_INVALID`). Sync reads a result
  only when its file changed after the row's `status_at` (5 minutes of clock slack), together with the row's approved
  and undo files, and copies it only when its key is the one in those files now. A result with another key, or none
  (an older poster), is never copied: alert `AP_RESULT_KEY_MISMATCH`. One exception: a result with `approved_file_unreadable`
  whose `at` is later than the row's tick says that the poster cannot read the file of that tick, so the row turns `HELD` with
  that reason. When the file reads again before the poster has dealt with it, the row goes back to `APPROVED`. An answer the row has already moved past waits
  (for example the `POSTED` answer while the row waits for its undo). `APPROVED`, `HELD`, `DRY_RUN` and `POSTED` rows
  take approval answers; `UNDO_REQUESTED`, `POSTED` and `CANCELLED` rows take undo answers. A bill's answers (approved v2)
  are read the same way as a consignment invoice's (approved v1). A new PI for a
  `CANCELLED` row, or for a `WAITING` row whose approval is older than its status, is never copied: alert
  `AP_RESULT_POSTED_AFTER_UNDO`.

Add Row refuses (answer `rejected`, nothing written) what the poster would refuse. For a bill (v2, input `kind`
`expense_ap`): an unknown key, kind, source or currency, a bad sender, registration number or printed supplier name,
an unknown flag, more than 50 lines, a line without `description`, `amount` or `taxable`, lines that do not add up,
or links that are not Drive links. For a consignment invoice: an unknown key, a bad supplier
name or invoice number, more than 100 lines, a quantity or cost with more than 4 decimals, lines that do not add up
to the subtotal within S$0.05, or a subtotal plus tax that is not the total within S$0.01.
A consignment invoice number of 31 to 40 characters is added and marked, because AutoCount takes 30: `number_too_long` in
`check_flags` (a red mark on the approval page) and a note that starts with `Do not approve`. Rows added before this version
have no mark; the poster holds them, and the note then says the same. Over 40 characters is refused.

A consignment request with `check_result` `LOOK_ONLY` never writes anything: the consignment check sends it for an
invoice that was filed as `MATCH` but no longer checks as one. Add Row answers `exists` when the row is in the Sheet,
else `failed` with `AP_ROW_MISSING`.

## Notices to accounts

Through `XB Accounts Notice Email` (the closed contract: docs/accounts_notice_email.md, AP approval notices). Each
notice is one table-first email: a status word, one top line, a table **Supplier / Invoice / Dated / Status** (up to
20 rows, then "And <n> more"), and a Next line that names the approval page (with its link) and the Sheet. `AP_APPROVE` has
a second table when a waiting row is marked "Do not approve".

- `AP_APPROVE`, every day at 09:00 when rows are `WAITING` or `NO_SUPPLIER`: title "<n> invoices to approve", status
  TO DO, one row per waiting invoice with a `WAITING` badge, and (v2) one per `NO_SUPPLIER` bill with a `CHECK` badge
  and the line "No matching supplier: add a supplier-table row on the approval page" (or "...: the creditor is not in
  AutoCount yet (ask accounts)"). The title counts both. Ref `apapprove:<date>`, so one per day.
  - A waiting row with the mark `number_too_long` is not among those to approve. It stands in a second table, **Do not
    approve** (up to 10 rows), that asks accounts to key it into AutoCount by hand, and the title counts it as "to key by
    hand". The Next line then says "Tick Approve on the WAITING rows only", or, when nothing else waits, "Key them into
    AutoCount by hand".
- `AP_POSTED`, every day at 09:00 when the poster answered in the last 24 hours: title "Invoice posting, last 24
  hours", the counts as the top line, one row per answer: Posted (green, with the AutoCount number under the
  supplier), Held (amber: "Tried again by itself (<reason codes>)"; "Tried again tonight by itself, no action needed
  (ac2_login_refused)" when AutoCount refused the poster's login; "Accounts key it into AutoCount by hand" for
  `invoice_no_too_long`, and "... with a suffix on the number such as -R1" for `supplier_invoice_no_used_by_cancelled`,
  which the poster can never post), Not posted (red: "Fix the cause, clear Approve
  and tick it again (<reason codes>)": AutoCount or its link refused it), Cancelled, Dry run ("Would post" or "Would
  hold"). Status TO DO when anything was posted, held or not posted, else INFO. Ref `apposted:<date>`.

No amounts in either: they are on the page and in the Sheet. The invoice shows its last 3 characters only, and dates
are day-first (`5 Nov 2026`). Roles: to ACCOUNTS_INBOX, cc DIRECTOR and ACCOUNTS_LEAD. Until the go-live step both
kinds stay out of `live_kinds`, so they go as TEST emails to the operations inbox only. Both sides share one builder
(`n8n-workflows/shared/xb_ap_approvals.js`, block `notice`): the sender rebuilds each notice from its own facts and
refuses anything that is not identical, so the notice email and Daily Notices must run the same version of it.

## The approval page

A private claude.ai artifact (source `dashboards/ap_approvals/approval_page.html`; a copy is kept in the private
mailbox).
It finds the Sheet by itself: the viewer's own Google Drive connector (`search_files`) looks for spreadsheets titled
exactly `AP approvals` that the viewer can see, and the page reads only the fixed tabs `Approvals`, `Suppliers` and
`Lists`. Exactly one match is read, after its row 1 is checked against the 19 headers; none, or more than one (each listed with a link), stops
with a plain message and reads nothing, so the page never guesses between copies. Keep one spreadsheet with that
exact title and share it with each approver (editor). A small **Use a different Sheet** link at the foot (also in
those messages) lets a viewer pick one Sheet by its link; that choice is kept in that browser only, the band says
"Sheet chosen by hand" while it is on, and **Find it automatically again** clears it. The page holds no Sheet id
and no invoice data: it reads the Sheet at view time through the viewer's own Google Sheets connector. It shows
waiting rows first (supplier, invoice, dates, total, links) with **Approve** per row and
**Approve all** (a confirm dialog lists the rows), and **Undo** on posted rows (confirm dialog). Approve all
takes only the invoices on screen, and its button and confirmation say how many a filter hides. It leaves out an invoice
marked `number_too_long` and does not count it: such a row says **Do not approve** and has no Approve button, because accounts key it by hand. Before each
write it reads the row again by `row_id`: a row that is no longer `WAITING` (approve) or `POSTED` (undo), or whose
total changed, is refused. It writes only the `approve` or `undo` cell, as the viewer, so the Sheet's version
history shows who approved. After writing it reads the Sheet back: if rows were sorted or moved during the write,
so that the tick landed on another invoice, it names that Sheet row and says to clear the box there. Without the
connector, or if a read fails, it says so and links the Sheet, where the same ticks work by hand. The page needs the
viewer's Google Drive connector (tool `search_files`), Google Sheets connector (tools `get_values` and
`update_values`) and edit access to the Sheet. Offline tests: `tests/test_ap_approval_page.py` (the real page in
headless Chrome behind fake connectors, fake rows only).

v2 adds, for bills:

- A **No matching supplier** section first (and a red count tile): `NO_SUPPLIER` bills, with no Approve button.
  `no_mapping`: **Add to supplier table** opens a form filled from the bill (source, the registration number or
  sender from the note, the supplier name); the creditor, account and tax codes are chosen from the `Lists` tab
  (active codes only). `creditor_missing`: **Change the creditor** on its one matching supplier-table row, or ask
  accounts to create it. Once the supplier-table row is right, the bill shows when **Approve** opens instead (two syncs,
  about 30 minutes) and offers nothing to add.
- On each waiting bill: three drop-downs (creditor, account, tax code). A change re-reads the row and writes that one
  cell only while the row is `WAITING` with both boxes clear and the cell is unchanged since the page read it. A
  code that is not in the list or not active is shown as "(not usable)" and blocks Approve. A bill whose last tick
  was not sent shows "Not sent" while Approve is ticked, and its Approve button opens only after the next sync has seen
  the cleared box (a tick before that would never be sent). The reader's flags show
  as red chips. Under the codes, "The supplier table has another code" names each code that the supplier table had instead
  when the bill was opened, as long as the row of that supplier still has it and the bill does not: look at it before you
  approve. The page takes a row for that supplier's when it has the supplier's name or the creditor of the bill; when no row
  has either, any row of the same kind of bill with that code counts. **Look at the supplier table yourself** in two cases the
  page does not show: a code was put there after the bill was opened, or a row got both a new name and another creditor while
  another row has the old name or the old creditor.
- Approve on a bill also refuses when any of its three codes changed since the page read it ("its AutoCount codes
  changed since you looked"). **Approve all** leaves out bills whose codes are not usable.
- A **Supplier table** section lists every row (with what is wrong with it), with **Edit** on `post` rows and **Add
  a supplier row**. Saving re-reads the tab and refuses when the edited row changed since the form opened, or when
  another row of the same source would match the same bills (that would stop them: `AP_SUPPLIER_AMBIGUOUS`). A row
  that matches by sender and one that matches by registration number clash on a bill that carries both: with the same
  creditor the page refuses the second row, with another creditor it names the other rows and saves only after a yes
  that they are different suppliers. It
  writes only that row's supplier-table cells (other cells untouched), under the last row for an add, then reads
  them back. Text starting with `=`, `+` or `@` is refused.
- A bill that was sent with other codes than its row shows now says **Sent with other codes** and names them, in the Posted
  view and in Held and other. It reads them from the row's note, so a code put back since is left out.
- If the `Suppliers` or `Lists` tab cannot be read, the page says so, bills cannot be changed or approved there, and
  consignment invoices still can.

## When it stops

Every failure sends one `XB Ops Alert Email` (system `CONSIGN-INV`, key `ap_approvals:<code>`, row ids by their
last 3 characters only; never a supplier, invoice number or amount) and the run ends as failed.
With more than 8 kinds of problem at once the email has one line of help for each; the table below has the rest.
`XB Ops Alert Email` sends the same key once in 60 minutes. Daily Notices and Refresh Lists therefore have their own name in
the key (`ap_approvals:daily_notices:<code>`, `ap_approvals:refresh_lists:<code>`): an alert of Sync for the same cause does
not hold theirs back. A problem that is told only once (`AP_APPROVED_FILE_UNREADABLE`, `AP_CHANGED_AFTER_SEND`,
`AP_SHEET_ROW_MOVED`, `AP_SHEET_WRITE_NOT_READ_BACK`) therefore has its rows in the key (`ap_approvals:<code>:<last 3>`), and so
does a run of Sync that stopped after it found problems. After 10 emails in an hour for `CONSIGN-INV` there is one "too many
alerts" email and no more: then look in n8n at every failed run of that hour. Ticks are not lost:
the next run that works acts on them. Only a tick that Sync refused with the note `Not sent for posting: ...` needs a
new one (see [the queue files](#the-queue-files-the-contract-with-the-autocount-ap-poster)).

| Code | Cause | What to do |
| --- | --- | --- |
| `AP_SETTINGS_INVALID` | an id in Approval Settings is missing or still a placeholder, or (Daily Notices) `page_url` is not a claude.ai link with a path of at most 80 characters | fill in Approval Settings |
| `AP_SHEET_COLUMNS` | a header in row 1 is missing, renamed or doubled | restore the header text |
| `AP_SHEET_READ_FAILED`, `AP_SHEET_WRITE_FAILED` | the Sheets API refused (sharing, credential), or (v2) the `Suppliers` or `Lists` tab is missing or renamed, which stops every row | check the Sheet is owned by or shared to digital@ and the credential works, and that both tabs are there under their exact names |
| `AP_SHEET_DUPLICATE_ROW` | two rows have the same `row_id` | delete the extra row (keep the one with the ticks) |
| `AP_SHEET_TOO_LONG` | the `Approvals` tab has more than 2000 rows under the header, counted down to the last row that holds anything (an unticked checkbox counts). Add Row, Sync and Daily Notices all stop, and none of them changes anything | as digital@, first delete spare empty rows below the last invoice (leave about 200 for new ones). If that is not enough, move the oldest finished rows (`POSTED` or `CANCELLED` long ago) to another tab and delete the rows they leave. Never move a row that is not finished. A moved row can no longer be undone from the Sheet, and running its email again would add it as a new row. Then Sync goes on by itself; run again the email of any invoice that was not added meanwhile |
| `AP_ROW_ID_INVALID`, `AP_ROW_STATUS_UNKNOWN` | a `row_id` or `status` cell was edited by hand | restore it from version history |
| `AP_SHEET_TARGET_NOT_EMPTY` | the row under the last row has someone's text | clear that row or move the text |
| `AP_SHEET_ROW_MOVED`, `AP_SHEET_WRITE_NOT_READ_BACK` | rows moved while the sync wrote, or the protection blocks digital@ | check those rows; the next run sets them again |
| `AP_QUEUE_FILE_DUPLICATE` | two files with the same name in one queue folder | move the older one out of the folder. Never both: for a stock bill (`sb-....json`) see `SB_QUEUE_TWICE` in the [stock bills runbook](stock_bills.md#when-it-stops) |
| `AP_QUEUE_TOO_MANY_FILES` | more than 1000 files in the queue folders | archive old files of finished rows (`POSTED` or `CANCELLED` long ago) into a subfolder. **A stock bill** (`sb-....json`, tab `Stock bills`): first untick `approve` and wait for `WITHDRAWN`, else its old tick may send it again ([which rows keep their word](stock_bills.md#a-tick-that-is-used-up)) |
| `AP_DRIVE_SEARCH_INCOMPLETE` | Google answered a file search without looking in every drive, so "not found" proves nothing; the run stopped before it created, changed or copied any file | nothing at first: Sync and Refresh Lists try again on their next run; for a consignment invoice, run its email again (a **new** invoice shows `AP_PENDING_NOT_SAVED` instead, next line). If it keeps coming, tell the automation owner |
| `AP_PENDING_NOT_SAVED` | Add Row could not save a new invoice's queue file, so it added no row. It can mean an incomplete Google search or a wrong pending folder (a wrong id, or digital@ has no access to it): then no file was created either. It can also mean two files with that name, or an upload that failed or did not read back as sent (a file may then be left in `pending/`; the next good run fills that same file) | delete nothing. Check `pending_folder_id` and that digital@ can open the folder, then run that email again. If it comes back, tell the automation owner |
| `AP_PENDING_READ_FAILED` (Add Row) | the invoice already has its row, but its stored invoice file in `pending/` could not be read, or it is empty. Nothing was changed | delete nothing. Run that email again. If it comes back, tell the automation owner |
| `AP_SAVE_COUNT` (Sync) | Sync got back fewer or more answers than the queue files it saved, so it cannot tell which file is stored. It changed no row in the Sheet; some files may be stored already | leave the ticks as they are: the next run tries again and uses a file that is already stored. If it comes back, tell the automation owner |
| `AP_DOWNLOAD_COUNT` (Sync) | Sync got back fewer or more answers than the queue files it asked Google Drive for: a call got no answer (for example a time-out), or an answer was lost. It is not about access to the folders: when Google refuses a file, that is an answer, and other codes report it (`AP_PENDING_INVALID`, `AP_RESULT_FILE_INVALID`, `AP_RESULT_KEY_MISMATCH`). It saved no file and changed no row | leave the ticks as they are: the next run tries again. If it comes back, tell the automation owner |
| `AP_LISTS_DOWNLOAD_COUNT` (v2, Refresh Lists) | Refresh Lists did not get back exactly three answers for the three AutoCount list files: a call got no answer (for example a time-out), or an answer was lost. It is not about access to the folder: a file Google refuses gives `AP_DRIVE_DOWNLOAD_FAILED`. It wrote nothing: the `Lists` tab keeps its last good copy | nothing at first: the next hour tries again. If it comes back, tell the automation owner |
| `AP_STEP_NOT_RUN` (from Save Queue File) | n8n could not run one of its Code steps: none was free within a minute, it took too long or the memory was full. The answer is `failed`, but there may be an empty file with that name by now, or the right file that nobody checked. **The poster acts on the right file**, so do not take this for "not sent" | leave the row and its codes as they are until the next Sync (15 minutes). It looks at the file: an empty one is sent again, a whole one counts as sent. To stop an approval, do not only clear the box: wait for `POSTED`, then tick **Undo**. When it goes on, look at the memory of the n8n server and restart n8n. It has no alert of its own: Sync tells it as `AP_QUEUE_FILE_NOT_SAVED`, Add Row as `AP_PENDING_NOT_SAVED` for a new invoice |
| `AP_STEP_NOT_RUN` (from Add Row) | the same, in Add Row. The answer is `failed`; the stored file, or the row too, may be there already | run that email again: it adds the row, or finds it (`exists`). Nothing is added twice |
| `AP_STEP_NOT_RUN` (Sync, Daily Notices, Refresh Lists) | the same, in one of these. The run stopped there and wrote nothing it was not sure of. Sync names the problems it had found by then in the same alert | nothing at first: the next run goes on, and ticks stay. Daily Notices sends an alert of its own, which says whether a notice may have gone out: look in the accounts inbox. When none went out, that day's list and answers do not come later: look at the approval page. If it comes back, look at the memory of the n8n server and restart n8n |
| `AP_DRIVE_*` (any other), `AP_QUEUE_FILE_NOT_SAVED` | a Drive call or read-back failed (for a folder just moved: a wrong folder id, or digital@ has no access to it) | check Drive and the folder ids; the next run looks at the file: an empty or missing one is sent again, a whole one counts as sent. If Approve or Undo was cleared after an empty file was left, nothing is sent; the empty file stays in `approved/` or `undo/` and can be deleted |
| `AP_CHANGED_AFTER_SEND` | the save of a tick was told as failed although its file was in Drive (or two Syncs ran at the same time and the slower one wrote over the row, for example a run by hand beside the scheduled one), and the codes of the row or its box were changed before the next Sync. The poster acts on what was sent | read the note of the row: it says what was sent. If that is right, nothing (put the codes of the row back if you want them to match). If it is wrong: for a post, wait for `POSTED`, then tick **Undo**, or ask accounts to correct it in AutoCount. An undo that was sent cannot be called back: a cancelled invoice is keyed in again by hand |
| `AP_SENT_FILE_INVALID` | an approved or undo file is newer than its row, but Sync could not read it: Google did not give it this once (a passing error, also for a file it lists with size `0`), or it is damaged. The row was left as it is and nothing was written | nothing at first: the next run (15 minutes) reads it again. If it comes back, open the file. If it is damaged, check that the invoice is not in AutoCount, then delete that file: the next run sends the tick again |
| `AP_PENDING_MISSING` | the stored invoice file of a ticked row, or of a `NO_SUPPLIER` bill, is not in `pending/`. In Sync it can also be there twice: `AP_QUEUE_FILE_DUPLICATE` then comes with it | delete nothing at first. Check the row's status: a row that is approved or posted (`APPROVED`, `UNDO_REQUESTED`, `HELD`, `DRY_RUN`, `POSTED` or `CANCELLED` now or before) must stay, so tell the automation owner. Then check `pending_folder_id` and that digital@ can open that folder: with a wrong folder every file looks missing. If the file is there twice, move the older one out and leave the row. Only if the file is really gone and the row was never approved, delete that row, then run its email again (a consignment invoice: in the consignment check): the row and its pending file are added again. Running it again while the row is there changes nothing |
| `AP_PENDING_INVALID` | Sync could not use the stored invoice file of a ticked row, or of a `NO_SUPPLIER` bill. Either Google did not give the file this once (a passing error), or the file is damaged. Nothing was sent for posting. (From Add Row the file was read, so it is damaged) | from Sync, delete nothing at first: leave the tick and look at the row again after the next run (15 minutes). After a passing Google error, that run approves the ticked row by itself. If the row still says `Not sent for posting: the stored invoice data is missing or damaged` (or the bill's alert keeps coming), check that digital@ can open its file in `pending/`. If it opens, it is damaged: delete that row and that file, then run its email again (a consignment invoice: in the consignment check): both are added again |
| `AP_RESULT_FILE_INVALID` | a result file from the poster could not be used: Google did not give it this once (a passing error), or the file is damaged. Nothing was copied | nothing at first: the next run (15 minutes) reads it again. If the alert comes back, check the poster on the AutoCount server |
| `AP_APPROVED_FILE_UNREADABLE` | the poster could not read the approved file of this row twice in a row. Nothing was posted, and the row says `HELD`. Told once; the daily health email shows `poster_problems` until the file reads or is gone from the server's folder. The row stays `HELD` until it reads | on the AutoCount server, look whether Google Drive runs and whether the file is in `approved/` and opens. Once it reads, the poster goes on by itself with the same tick. Never copy or write the file by hand |
| `AP_RESULT_KEY_MISMATCH` | a poster result does not echo the row's current approval or undo (an older poster, or a file changed by hand), or Google did not give the row's approved or undo file this once (a passing error); nothing was copied. On a bill's row it can also be a poster that does not read bills yet: it holds the approved file with `approval_shape_invalid` and, in versions before stock bills, names no approval (newer ones name it, so the row shows the reason) | nothing at first: after a passing error the next run copies it. If the alert comes back, check that PI in AutoCount and the poster version (a bill needs the poster of step 2 under [v2: supplier bills](#v2-supplier-bills)); the alert repeats every run until the next answer arrives |
| `AP_RESULT_POSTED_AFTER_UNDO` | the poster posted a new PI for a row that was cancelled | check that PI in AutoCount and cancel it there if it is not wanted; tell the automation owner (the poster should never do this) |
| `AP_NOTICE_FAILED` | `XB Accounts Notice Email` did not send | check that workflow; tomorrow's run sends again |
| `AP_SUPPLIER_AMBIGUOUS` (v2) | two or more supplier-table rows match one bill; nothing was written for it | change or clear the extra row (give each a different `match_value`) |
| `AP_SUPPLIERS_INVALID` (v2) | a supplier-table row a bill would match is damaged (unknown source or handling, a bad code, an `ap_inbox` row without `match_value`) | fix that row; the page lists it with "Fix: ..." |
| `AP_SUPPLIERS_COLUMNS`, `AP_LISTS_COLUMNS` (v2) | a header in row 1 of the `Suppliers` or `Lists` tab is missing, renamed or doubled, or that tab has more than 2000 rows under the header, counted down to the last row that holds anything; bills stop, consignment rows carry on | restore the header text, or delete the spare rows (on the `Lists` tab also anything typed below the lists). Then clear and tick again each bill with the note `Not sent for posting: ...` |
| `AP_LISTS_FILE_MISSING`, `AP_LISTS_FILE_DUPLICATE` (v2, Refresh Lists) | an AutoCount list file is not in the AR/AP export folder, or is there twice | check `ap_lists_status` of the AR/AP export (its runbook, "Lists for AP approvals"); the `Lists` tab keeps its last good copy |
| `AP_LISTS_FILE_INVALID`, `AP_LISTS_TOO_LONG` (v2, Refresh Lists) | a list file has the wrong columns, a bad code, or more rows than the tab may hold | check the AutoCount list export; nothing was written |
| `AP_LISTS_FILE_EMPTY` (v2, Refresh Lists) | a list file holds only its header row. Written, it would empty that list, and every bill would stop | nothing was written: the `Lists` tab keeps its last good copy, and the next hour tries again. If it comes back, check the AR/AP export ([Lists for AP approvals](autocount2-automation/arap_aging_runbook.md#lists-for-ap-approvals)) |
| `AP_LISTS_STALE` (v2, Refresh Lists) | the oldest of the three AutoCount list files was last written more than 3 hours ago, so an export on the AutoCount server has stopped (it writes all three every hour). The lists were still written to the `Lists` tab, but a new creditor, account or tax code may be missing from them. It comes every hour until the file is fresh | check the AR/AP export: its last run, and `ap_lists_status` ([Lists for AP approvals](autocount2-automation/arap_aging_runbook.md#lists-for-ap-approvals)). Bills can still be approved with the codes that are there |
| `AP_LISTS_NOT_READ_BACK` (v2, Refresh Lists) | the `Lists` tab did not read back as written | check the tab's protection (only digital@ edits it); the next hour writes it again |
| `unexpected_error` at the end of the alert's key (no `AP_...` code) | the run stopped on an error without a code of its own, for example Google or n8n did not answer at all. The alert gives the n8n execution number | nothing at first: the next run tries again, and ticks stay. If it comes back, tell the automation owner, who opens that execution in n8n |

### Approval row problems (from the consignment check)

The consignment check never stops a batch for an approval row. After the batch it sends one alert
`run_failed:approval_row_failed` naming each email (last 3 characters of the Gmail message id) and a code:

| Code | Cause | What to do |
| --- | --- | --- |
| `REPORT_HAS_NO_ITEM_CODES` | our sales report has no item code on every row | fix the report's item codes; post this invoice by hand |
| `REPORT_NUMBER_NOT_EXACT`, `REPORT_ITEM_CODE_INVALID`, `TOO_MANY_LINES` | the report's quantities, costs or codes cannot be posted exactly | post this invoice by hand |
| `AP_ROW_PAYLOAD_CHANGED` | the same invoice came again with different data | compare the pending file with the new check note; a person decides (delete the row and its pending file to add it again) |
| `AP_ROW_MISSING` | the invoice was filed as `MATCH`, but it has no approval row, and a new check of it is no longer a `MATCH` (for example a price was changed), so the row cannot be added by itself | open the filed check note and the invoice PDF. If the `MATCH` was right, post this invoice by hand; if not, ask the supplier |
| `AP_ROW_NOT_MATCH` | AP Approvals - Add Row in n8n is older than the consignment check: it does not know `MATCH (totals only)` or `LOOK_ONLY`. It added no row | update Add Row (v2, step 4), then run that email again. Until then, post a totals-only invoice by hand |
| `AP_STEP_NOT_RUN` | n8n could not run a step of Add Row, so nobody checked whether the row is there | run that email again: it adds the row, or finds it |
| `AP_ROW_TOTAL`, `AP_ROW_LINES_NOT_SUBTOTAL` and other `AP_ROW_*` | the invoice data breaks a poster rule | post this invoice by hand |
| `AP_SHEET_*`, `AP_DRIVE_*`, `AP_PENDING_*` | as in the table above (for a new invoice, most Drive problems show as `AP_PENDING_NOT_SAVED`) | fix the cause, then run that email again from Run Again For One Email |

Running the email again files nothing twice, sends no second notice, and adds the row once.

## Settings (in n8n only)

- **Approval Settings** in each workflow: `spreadsheet_id`, `sheet_tab` (`Approvals`), (v2, Add Row and Sync)
  `suppliers_tab` (`Suppliers`) and `lists_tab` (`Lists`), (Refresh Lists) `lists_tab` and `ac2_folder_id` (the AR/AP
  export folder, `REPLACE_WITH_AC2_ARAP_LATEST_FOLDER_ID`), the folder ids
  (`pending_folder_id`; Sync also `approved_folder_id`, `undo_folder_id`, `results_folder_id`), and for Daily Notices
  `page_url` (the approval page link, `https://claude.ai/` and a path of at most 80 characters, so it fits the
  notices' Next line; or empty).
- **Consignment check `Supplier Settings`**: `approval_rows` (committed `false`). `Add Approval Row` gets the id of
  AP Approvals - Add Row.
- **Workflow ids**: Add Row and Sync call AP Approvals - Save Queue File; Sync and Daily Notices call `XB Ops Alert
  Email`; Daily Notices calls `XB Accounts Notice Email`.

## Live steps (each needs its own owner OK through the Controller; not run by the builder)

1. **"OK AP approvals setup"**: as digital@, create the spreadsheet `AP approvals` (tab `Approvals`, the 15 headers
   in row 1). Format `approve` and `undo` as checkboxes through Data validation (Data > Data validation > Checkbox)
   on the whole columns below row 1. Protect row 1 and the automation columns (`row_id` to `check_note_link` and
   `status` to `note`) so only digital@ can edit them. Create the private Drive folder `AP posting queue` with the four
   subfolders. Read back: headers, the checkbox rule, the protected ranges, the folder ids.
2. **Same phrase**: import the four exports inactive; fill in Approval Settings; bind the digital@ Google Drive
   credential to every HTTP node; set the workflow ids. Update `XB Accounts Notice Email` from the merged export
   (back up first; keep every private value, `test_mode`, `live_kinds` and the published state; the diff is the two
   kinds and their check only). Update the consignment check from the merged export with `approval_rows` still
   `false`. Read back each workflow (inactive, bound, no placeholder left). If the consignment check is already
   published at this point (switched on by the invoice intakes go-live), publish Save Queue File and then Add Row
   first, as in step 4, before updating it: n8n refuses to publish a workflow whose Execute Workflow target is not
   published, even while `approval_rows` is `false`.
3. **Same phrase**: publish the approval page privately (it holds no Sheet id: it finds the `AP approvals` Sheet in
   each viewer's Google Drive); open it as digital@ and check it finds the Sheet by itself and lists the empty Sheet.
   Put its link in Daily Notices `page_url`.
4. **"OK AP approvals on"**, in this order (n8n refuses to publish a workflow whose Execute Workflow target is not
   published). **Before 4.1, two things must be done:** the version 2 Sheet step ("OK AP approvals v2 sheet", step 1 of
   [v2: supplier bills](#v2-supplier-bills)), because the merged Sync reads the `Suppliers` and `Lists` tabs and without
   them every run stops with `AP_SHEET_READ_FAILED`; and [the update of Save Queue File and Add
   Row](#shared-drives-update-the-live-copies), because the older Save Queue File cannot save any file. Read back that
   both tabs are there under their exact names, with their headers. Then:
   1. update the live copies from the merged exports: `XB Accounts Notice Email` first (it rebuilds and checks the
      notices Daily Notices sends), then `AP Approvals - Sync Ticks And Results` and `AP Approvals - Daily Notices`.
      The copies imported in step 2 (10 Dec 2026) run older code: without this, a refused approval gets a note saying
      the poster tries it again, a `CANCELLED` row goes back to `WAITING`, the daily email promises a retry that never
      comes, and the notice email refuses the table-first notices (or the old notices, once it is updated alone). In
      Sync's Approval Settings add `suppliers_tab` (`Suppliers`) and `lists_tab` (`Lists`): the older copy has
      neither, and without them it stops with `AP_SETTINGS_INVALID`. For each: back up first; keep every private value
      (settings, workflow ids), the credential bindings and the state (Sync and Daily Notices inactive; the notice
      email with its `test_mode` and `live_kinds`); read back that the Code nodes, the notes and, in Sync,
      the HTTP steps (all their parameters; `Download Queue File` has `outputPropertyName` `body`) match the export and
      nothing else changed. The notice email is published, so `PUT` it and then `POST /workflows/<id>/activate`, and
      read back `active` true and `activeVersionId` equal to the new `versionId`: after a `PUT` alone, callers keep
      running the old version and the first Daily Notices run fails with `AP_NOTICE_FAILED`. AP Approvals - Save Queue
      File and the Drive steps of AP Approvals - Add Row have their own update (above, before 4.1). The rest of Add
      Row's newer export is v2 (its own steps below) and the held-note helpers, which Add Row never calls;
   2. publish AP Approvals - Save Queue File, then AP Approvals - Add Row (skip any already published in step 2;
      both run only when called);
   3. activate Sync and Daily Notices;
   4. set `approval_rows` to `true` in the consignment check (and publish that change if the check is published). With
      an Add Row from before `MATCH (totals only)` and `LOOK_ONLY` (it gets them with the v2 update below), such an
      invoice gets no row and an alert with `AP_ROW_NOT_MATCH`; every other `MATCH` works;
   5. share the Sheet (editor) and the page to accounts@.

   Read back that all four AP workflows are published. The poster stays in dry run, so a tick gives `DRY_RUN` rows
   only. Read back after the next consignment email: one `WAITING` row, its pending file, no alert.
5. **"OK AP approvals go-live"** (together with the poster's own switch-on, step 6 of its
   [ordered switch-on](../autocount-ap-poster/README.md#switch-on-in-order)): first read back that the live Sync, Daily
   Notices and `XB Accounts Notice Email` still match the merged exports (step 4.1); if an export changed since,
   update that copy again the same way. Look for bills that were [ticked too early](#before-posting-is-switched-on-for-bills).
   When the notice code changed, update the notice email and Daily Notices
   together, back to back and not around 09:00: a sender on one version refuses notices built by the other. Then
   share the Sheet and the page to the director and the accounts lead; add `AP_APPROVE,AP_POSTED` to `live_kinds` of `XB Accounts Notice Email` so the notices go to
   accounts@ with the director and the accounts lead in cc. accounts@ files them under `Automation/Notices` (its
   Gmail filter).

### v2: supplier bills

Plan r2 (slices R1 to R5). Readers go live before writers: nothing writes a v2 bill row until every reader of it
(the page, the poster, Sync, Daily Notices and the notice email) reads v2, and the v2 writers fire only on an
`expense_ap` request, which only the reader (R5) sends. Each step needs its own owner OK through the Controller.

1. **"OK AP approvals v2 sheet"** (done already if "OK AP approvals on" has been run: it comes before step 4.1 there): as
   digital@, add the four new headers (`creditor_code`, `account_code`,
   `tax_code`, `check_flags`) to the right of `note` in `Approvals`; add the tabs `Suppliers` and `Lists` with their
   headers; format every code column as plain text; protect `Lists` and the new `check_flags` column so only
   digital@ edits them (leave the three code columns and `Suppliers` editable by approvers). Add the known payables
   to `Suppliers` with accounts (`handling` `post`), and the `consignment` rows (`handling` `consignment`). Read back
   the headers and protections. Safe on its own: v1 readers find columns by name and ignore the extra columns and
   tabs.
2. **The poster (R4)**, not built yet: its own switch-on steps; it must accept `xb.ap_posting.approved.v2` before any bill can be
   ticked. A bill that is ticked earlier is posted later without a new tick, so do [this check](#before-posting-is-switched-on-for-bills)
   before posting is switched on for bills.
3. **Done 24 Dec 2026. "OK AP approvals v2 page"**: republish the approval page from the merged source to the same link; open it as
   digital@ and check it reads all three tabs.
4. **"OK AP approvals v2 workflows"**, in this order, each backed up first and read back after (private values,
   bindings and published state kept; Code nodes match the export):
   1. **done, imported on 23 Dec 2026, on since 27 Dec 2026, 17:19:** import AP Approvals - Refresh Lists inactive (after step AL1 of the AR/AP runbook: the export writes its files); fill in
      its Approval Settings; bind the credential; set its error alert workflow id; run it once by hand and read
      back the `Lists` tab; then activate it;
   2. update `XB Accounts Notice Email` and AP Approvals - Daily Notices together, back to back and not around
      09:00 (the notice check now knows `NO_SUPPLIER`);
   3. **done 27 Dec 2026:** update AP Approvals - Add Row (re-publish it; add `suppliers_tab` and `lists_tab` to its settings), as in [its own
      step below](#a-step-n8n-cannot-run-update-the-live-add-row), which may be done before 4.1;
   4. update AP Approvals - Sync Ticks And Results (same settings), if step 4.1 of the live steps has not done it.
5. **The reader (R5)** last: its own switch-on, which is the first time an `expense_ap` request is sent.

Rollback for v2: deactivate Refresh Lists, and stop the reader (R5) from calling Add Row. Bill rows already in the
Sheet stay; the v1 copies of Add Row, Sync, Daily Notices and the notice email (the step 4 backups) do not know
`NO_SUPPLIER` or approved v2, so re-apply them only after the bill rows are finished.

### Before posting is switched on for bills

**A bill that is ticked too early is posted later without a new tick.** Sync writes its approved file, and the poster looks at that
file on every run. Clearing **Approve** does not take it back. Until posting is on for bills, its row shows one of these:

| The poster | The row of a ticked bill |
| --- | --- |
| does not read bills yet (the one in this repository now) | `HELD`, note `Held (approval_shape_invalid)` |
| is older than the stock bills | `APPROVED`, with the alert `AP_RESULT_KEY_MISMATCH` on every run |
| reads bills, in dry run | `DRY_RUN` |

So check this first, each time posting is switched on for bills: before a poster that reads bills starts with posting on, and before
the dry run ends.

1. In the `Approvals` tab, look at every row whose `row_id` does not start with `consign-`. None may be `APPROVED`, `HELD` or
   `DRY_RUN`, and none may be `WAITING` with **Approve** ticked.
2. In the folder `approved/`, look at every file whose name does not start with `consign-` or `sb-` (`sb-` is a stock bill, with
   [its own rules](stock_bills.md#a-tick-that-is-used-up)). There may be none, except for a row that is `POSTED`,
   `UNDO_REQUESTED` or `CANCELLED`: leave those alone, with their files. The file counts, not the Sheet: the poster acts on it also
   when its row is gone.
3. For each bill you find, a person looks at it again, with its PDF and the codes in its approved file (no file yet:
   the codes in its row). The poster posts with those in the file; the row may show others by now. A wrong code there means: drop
   the row.
   - **It may be posted:** leave it. The poster posts it by itself once its checks pass.
   - **It may not, or nobody is sure:** when its row is still `WAITING`, clear **Approve** and look at the folder again after the next
     sync. Otherwise [drop the row for good](../autocount-ap-poster/README.md#failure-and-recovery) ("Drop a row for good": its approved
     file, then its row). When the bill is sent to Add Row again later, it gets a new row that needs its own tick.

Never key such a bill into AutoCount by hand while its approved file is there: drop the row first.

### Update the live Sync and Refresh Lists (poster answers for bills, empty list files)

One live step for two workflows. **The update is done, the proof for Sync (5 below) is not.** Refresh Lists was imported on 23 Dec 2026,
equalled the merged export on 26 Dec 2026 and has run every hour since 27 Dec 2026. Sync equalled it on 26 Dec 2026 and is off; newer
changes come with step 4.1 of the live steps. Sync must have it **before the poster's step for bills** (step 2 of [v2](#v2-supplier-bills)). What it brings:

- **Sync** copies the poster's answers to an approved bill into its row. The older copy knows only approved v1, so each
  answer to a bill gives `AP_RESULT_KEY_MISMATCH`, the row stays `APPROVED` without its AutoCount number, and Undo does
  nothing. Its alert email also says to wait for the next run first, as the table above does, and stays short enough to be
  sent when many problems come together.
- **Refresh Lists** refuses a list file that holds only its header row (`AP_LISTS_FILE_EMPTY`).

| Workflow | Steps to take from the merged export |
| --- | --- |
| AP Approvals - Sync Ticks And Results | `Decide Changes`, `Report Problems` |
| AP Approvals - Refresh Lists | `Build Lists Update` and the note `Start Here`; for the copy imported on 23 Dec 2026 also `Pick AC2 Files`, `Check Lists Written`, `Build Error Alert` (the `AP_LISTS_STALE` alert) and the note `Required manual configuration` |

1. **Check first (read only).** Write down each workflow's `versionId` and whether it is active. Compare each with the
   export it was last updated from (the private report of that update names it): only the private values (Approval Settings,
   workflow ids) and the credential bindings may differ. Then compare it with the merged export: only the steps in the
   table may differ besides those. Anything else: stop and report.
2. **Back up.** Export both live workflows with the date in the file name, outside this repository.
3. **Update** each one with a `PUT`: replace the whole `parameters` of the steps in the table and nothing else. Keep each
   step's id, the credentials, settings, workflow ids and connections. A workflow that is off stays off: this step switches
   nothing on. If one is already on, also `POST /workflows/<id>/activate`, or it keeps running the old version.
4. **Read back** each workflow: active or not as before (when on, `activeVersionId` equals the new `versionId`), every step in
   the table equals the merged export, and nothing else differs from the backup.
5. **Prove it.** Refresh Lists: its first run by hand (step 4.1 of [v2](#v2-supplier-bills)) writes the three lists. Sync: with the poster that
   reads bills in **dry run**, one made-up bill ticked Approve turns `DRY_RUN` after the poster's run and the next sync, with
   no alert. The poster alone is not enough. The bill also needs:
   - Refresh Lists on, so that the `Lists` tab holds the codes ([v2](#v2-supplier-bills) step 4.1, done);
   - the Add Row that takes bills ([v2](#v2-supplier-bills) step 4.3, done), called with the made-up bill as in [its own
     step](#a-step-n8n-cannot-run-update-the-live-add-row);
   - a row for it in the `Suppliers` tab, made before the bill is sent: `source` `ap_inbox`, `match_value` its made-up registration
     number, `supplier_label` a made-up name, `handling` `post`, and codes that are active in the `Lists` tab. Without that row the
     bill stays `NO_SUPPLIER` and cannot be approved. Without the label Add Row stops with `AP_SUPPLIERS_INVALID`.

   The owner's test (tick a made-up bill and see the answer in its row) needs the same. Then clean up as in step 5 of [When the queue
   folders move](#when-the-queue-folders-move-into-a-shared-drive), and delete the made-up row in the `Suppliers` tab too.
   Until that poster is installed, only the read-back can be done.

**Undo:** `PUT` the backup of the workflow concerned and read it back as in step 4 (activate it again only if it was on). With
the older Sync, answers to bills are refused again: the poster's result files stay, and are copied once the new Sync is back.

### Shared drives: update the live copies

One live step brings three fixes to the copies imported in step 2:

- **Saving a queue file.** The older Save Queue File sends the file as text, and n8n's HTTP step drops the line break at
  the end of a JSON text (checked in n8n's source at 2.48.5 and 3.6.4). The stored file is then one byte shorter than
  the text that was hashed, so `Check File Saved` refuses it and every new invoice ends as `AP_PENDING_NOT_SAVED` with no
  row. The merged copy sends the hashed bytes themselves. The check is unchanged. Sync saves its approved and undo files
  through the same workflow, so this one update covers both.
- **Shared drives.** The older copies do not tell Google to include shared drives. Google then leaves out the files of a
  folder in a shared drive and answers "not found" for them.
- **Reading a stored file.** `Download Pending File` asks for the file as text, and n8n's HTTP step puts a text answer in
  the field `data` unless the step names another one (checked in n8n's source at 3.6.4). The next step reads `body`, so
  in the older Add Row the same invoice sent again ends as `failed` with `AP_PENDING_READ_FAILED` (run 2 below), and
  nothing is written. The merged step names the field `body`.

Do this step **before** "OK AP approvals on" and before any AP folder moves into a shared drive. It is safe to do early:
nothing calls these workflows until `approval_rows` is `true` or Sync is on.

Two workflows are live (published, run only when called): AP Approvals - Save Queue File and AP Approvals - Add Row.

**Never import the whole Add Row export here:** it is v2 and reads the `Suppliers` and `Lists` tabs, so before the v2
sheet step every row would stop with `AP_SHEET_READ_FAILED`. Replace only the steps in the table.

| Workflow | Steps to take from the merged export |
| --- | --- |
| AP Approvals - Save Queue File | `Validate Save Request`, `Find File By Name`, `Decide Create Or Update`, `Create Empty File`, `Keep New File Id`, `Write File Content`, `Read File Back`, and the note `Start Here` |
| AP Approvals - Add Row | `Look For Pending File`, `Pick Pending File`, `Download Pending File`, and the note `Start Here` |

1. **Check first (read only).** `approval_rows` is `false` in the consignment check, Sync is off, the `pending/` folder
   and the Sheet have no made-up row left from an earlier try. In both workflows the steps in the table match the merged
   export except for these three changes: the shared-drive parameters, `incompleteSearch` and its stop, and the note's text;
   in Add Row, `outputPropertyName` `body` in the response options of `Download Pending File`; and, in Save Queue File,
   the file carried as `binary` instead of `content` in the three Code steps, and `Write File Content` sending `binaryData` (field `file`) instead of `raw`. Anything else that differs: stop and report.
2. **Back up.** Export both live workflows with the date in the file name, outside this repository.
3. **Update** Save Queue File, then Add Row: replace the whole `parameters` of the steps in the table and nothing else (do
   not merge them: the old `rawContentType` and `body` of `Write File Content` must be gone). Keep
   each step's id and credential, all settings, workflow ids and connections. Both are published, so `PUT` each one and
   then `POST /workflows/<id>/activate`: after a `PUT` alone, callers keep running the old version.
4. **Read back** each workflow: `active` is true, `activeVersionId` equals the new `versionId`, every step in the table
   equals the merged export, and nothing else differs from the backup.
5. **One made-up row.** Make a throwaway workflow with a manual trigger and one Execute Workflow step that calls Add Row
   with made-up data (supplier `Example Consignor`, invoice number `TEST-SHARED-0001`, the other fields as in
   `row_request()` of the test file). Never use a real invoice. Run it three times:

   | Run | Do first | Must give |
   | --- | --- | --- |
   | 1 | - | `added`; one `WAITING` row; one file in `pending/`, whose last byte is a line break |
   | 2 | - | `exists`; still one row and one file |
   | 3 | delete the made-up row from the Sheet, leave its file | `added`; one row; still **one** file, with the **same file id** as in run 1 |

   Run 3 proves that a file is updated in place and not doubled. Do not tick Approve. Any other answer: stop, clean up
   (step 6), undo (below) and report.
6. **Clean up.** Delete the made-up row, move its file to the bin (that file only, by its id), and archive the throwaway
   workflow. Read back that the Sheet and `pending/` are empty of made-up data.

The other AP workflows need no step here. Sync is off and has had these fixes since 24 Dec 2026; compare it with the
merged export again before it is switched on (step 4.1 of the live steps). Refresh Lists, imported on 23 Dec 2026, equalled the merged
export on 26 Dec 2026 and is on since 27 Dec 2026. Daily Notices makes no Drive call.

**Undo:** `PUT` both backups and activate each again, Add Row first, then read back as in step 4. The older Save Queue
File cannot save a file, so after this undo keep `approval_rows` `false` and Sync off.

### A step n8n cannot run: update the live Save Queue File and Sync

When n8n cannot run a Code step, that step hands on what it was given, without an error. The older copy then answers
`rejected` without a reason, or hands Google's own answer to the caller. The merged copy answers `failed` with
`AP_STEP_NOT_RUN`. Do this step after [Shared drives](#shared-drives-update-the-live-copies). It adds two steps and changes
connections, so this time the connections are replaced too.

| What | Steps |
| --- | --- |
| New | `File Is Ready`, `Return Saved` |
| New `parameters` | `Return Rejected`, `Return Failed`, and the note `Start Here` |
| New connections | `File Already There`, `Keep New File Id` and `Check File Saved` |
| New place on the canvas only | the steps to the right of `File Is Ready` |

1. **Check first (read only).** Read the live workflow: it is published, and it equals the export from before this change in
   everything but ids, credentials and the workflow's own settings. Anything else that differs: stop and report. No run of it
   is going on, and none of its callers is due in the next minutes (Sync runs every 15 minutes once it is on).
2. **Back up.** Export the live workflow with the date in the file name, outside this repository, and read the copy back.
3. **Update.** Build the new version from the backup: the steps, connections and places of the merged export, with the ids and
   Google Drive credentials the live steps have. Keep the workflow id, name and settings. `PUT` it, then
   `POST /workflows/<id>/activate`: after a `PUT` alone, callers keep running the old version.
4. **Read back.** `active` is true and `activeVersionId` equals the new `versionId`. Every step and connection equals the
   merged export, every Google Drive step has its credential, and nothing else differs from the backup.
5. **One made-up file.** Make a throwaway workflow with a manual trigger and one Execute Workflow step that calls Save Queue
   File with a made-up file name and text, in a throwaway folder and never in a queue folder. Run it twice: both answers are
   `saved` with the **same** file id, and the folder holds one file with the text of the second run.
6. **Clean up.** Move that file and folder to the bin (by their ids) and archive the throwaway workflow.

**Undo:** `PUT` the backup, activate, and read back as in step 4. The older copy saves files as before.

**Then Sync**, before it is switched on: the older copy takes any newer file for sent, also an empty one. It leaves a row at
`APPROVED` for good when an undo was sent before the row said `POSTED`, and it can end well although a step did not run. This
time steps and connections change:

| What | Steps |
| --- | --- |
| New | `Alert Is Ready` (between `Report Problems` and `Send Ops Alert`; it also goes to `Build Error Alert`) |
| New `parameters` | `List Queue Files`, `Plan Sync`, `One Item Per Download`, `Anything To Download`, `Decide Changes`, `One Item Per File Write`, `Anything To Write`, `Build Sheet Update`, `Anything To Update`, `Report Problems`, `Build Error Alert` and the note `Start Here` |
| New setting | `Build Error Alert`: Execute Once |

1. **Check first (read only).** Sync is off, and it equals the export it was last updated from in everything but ids,
   credentials, the values in `Approval Settings` and the workflow's own settings. Anything else that differs: stop and report.
2. **Back up.** Export it with the date in the file name, outside this repository, and read the copy back.
3. **Update.** Build the new version from the backup: the steps, connections and places of the merged export, with the ids,
   credentials, called workflow ids and `Approval Settings` values of the live copy. `PUT` it. Do not activate it.
4. **Read back.** It is still off, every step and connection equals the merged export, and nothing else differs from the backup.
5. **At the trial of Sync, one empty file.** On a made-up row, put an empty `<row_id>.json` into `approved/` after the row was
   added, tick Approve and run Sync by hand: the file is filled and the row turns `APPROVED`. This also shows whether Google
   names the size `0`; Sync works either way.

**Undo:** `PUT` the backup and read back. Leave Sync off until the merged copy is in.

### A step n8n cannot run: update the live Add Row

`Add Row` is published, so this is a live step of its own. Do it after Save Queue File. When n8n cannot run a step, the older
copy can answer `rejected` without a reason, or hand Google's own answer to the caller. The merged copy answers `failed` with
`AP_STEP_NOT_RUN` and writes no row from a step that gave nothing. Its good answers stay as they were, with one more field:
`status` is there for every caller, and empty for a consignment invoice.

**Done on 27 Dec 2026, 17:14:** updated, tried with six made-up requests, and cleaned up. What follows is how it was done.

**The live copy was version 1 before that:** the first export, with the three Drive steps and the note of [Shared
drives](#shared-drives-update-the-live-copies). So this one step is also step 4.3 of [v2: supplier bills](#v2-supplier-bills):
do not do that one again. It may be done before 4.1 there. An empty `Lists` tab does not stop consignment invoices, and nothing
sends supplier bills yet. Save Queue File was updated on 27 Dec 2026.

**The start step changes too.** n8n drops a field that the start step does not declare, without an error, and gives `null` for a
declared one the caller does not send. The start step now declares the six fields only a bill sends (`kind`, `sender`, `reg_no`,
`printed_supplier`, `currency`, `check_flags`), and `Validate Row Request` takes `null` for not sent. **The two go live in the same
`PUT`:** with only the start step new, every consignment invoice is refused (`AP_ROW_KEYS`); with only the check new, every bill is
refused. Build the new version from the merged export, never from a copy prepared before this change. n8n also hands on every other
field of the caller's item, so a field there with one of the 20 names reaches Add Row even when it is not mapped.

| What | Steps |
| --- | --- |
| New | `Sheet Was Checked`, `Payload Is Stored`, `Return Answer` |
| New `parameters` | `When Called By Another Workflow` (20 fields, 14 before), `Approval Settings` (adds `suppliers_tab` and `lists_tab`), `Validate Row Request`, `Return Rejected`, `Read Approval Sheet`, `Find Existing Row`, `Compare Pending File`, `Check Row Added`, `Return Failed` and the note `Start Here` |
| New connections | `Find Existing Row`, `Check Pending Saved`, `Compare Pending File` and `Check Row Added` |
| New place on the canvas only | `Row Already There` and the steps to the right of it |

1. **Check first (read only).** It is published, it is version 1 as above, and from the merged export it differs only in the
   table, ids, credentials, the values in `Approval Settings`, the called workflow id in `Save Pending File` and the
   workflow's own settings. The Sheet has its `Suppliers` and `Lists` tabs with their headers, and the four v2 headers in
   `Approvals`. No run of it is going on. Anything else: stop and report.
2. **Back up, update and read back** as in steps 2 to 4 of Save Queue File above: `PUT`, then `POST /workflows/<id>/activate`.
   Keep the values in `Approval Settings` and the called workflow id too, and add `suppliers_tab` (`Suppliers`) and `lists_tab`
   (`Lists`).
3. **One made-up row of each kind.** Sync and Daily Notices are off. Make a throwaway workflow with a manual trigger and Execute
   Workflow steps that call Add Row. Each step maps only the fields of its own kind; a field of the other kind is left out, not
   filled with an empty text. Never use a real invoice, and do not tick Approve.
   - Consignment invoice: the 14 fields of `row_request()` in the test file, invoice number `TEST-ADDROW-0001`, intake key
     `TEST-ADDROW-0001`.
   - Supplier bill: the 17 fields of `bill_request()`, with source `ap_inbox`, invoice number `TEST-ADDROW-0002` and check flag
     `scanned`. Use `ap_inbox`: no supplier-table row names the made-up registration number, so the bill can never be approved. Another
     source could match a real supplier row.

   | Run | Must give |
   | --- | --- |
   | 1. the consignment invoice | `added`; one row, `WAITING`, `check_result` `MATCH`, the three code cells and `check_flags` empty; one file in `pending/` with schema `xb.ap_posting.pending.v1` |
   | 2. the same again | `exists`; still one row and one file |
   | 3. the bill | `added` with `status` `NO_SUPPLIER`; one more row: `supplier` is the printed supplier, `check_result` `READ`, `check_flags` `scanned`, and a note that starts `No matching supplier (no_mapping)` and names the registration number and the sender; one more file, schema `xb.ap_posting.pending.v2`, whose payload has `kind`, `sender`, `reg_no`, `printed_supplier` and `currency` as sent |
   | 4. the same bill again | `exists`; still two rows and two files |
   | 5. the consignment invoice with a total of three decimals | `rejected`, `AP_ROW_AMOUNT`; nothing new |
   | 6. the bill in `USD` | `rejected`, `AP_ROW_CURRENCY`; nothing new |

   Any other answer: stop, clean up, undo and report.
4. **Clean up.** Delete the two made-up rows (find them by `row_id`), move their two files to the bin by id and archive the throwaway
   workflow. The Drive connector may refuse a file that n8n made: then bin it in Drive itself. Read back that the Sheet and
   `pending/` hold no made-up data.
5. **Then switch on Refresh Lists,** when the owner's OK names it too. Its live copy equalled the merged export on 27 Dec 2026 (ids,
   credentials and private values apart). Compare it again: when it differs, stop and do [its own
   update](#a-step-n8n-cannot-run-update-daily-notices-and-refresh-lists) first. Activate it, wait for its run at :45, and read the
   `Lists` tab: creditors, accounts and tax codes are there, `as_at` is the time of the oldest of the three list files (under 3 hours old), and there was no alert.

**Undo Add Row:** `PUT` the backup, activate it, and read back: the start step and the check go back together. The older copy adds
rows as before, but only for consignment invoices: version 1 does not know supplier bills, `MATCH (totals only)` or `LOOK_ONLY`.
**Undo Refresh Lists:** deactivate it and read back that it is off. The lists it wrote stay and do no harm.

### A step n8n cannot run: update Daily Notices and Refresh Lists

Daily Notices is switched off: do this before it is switched on. Refresh Lists had it already when it was switched on, on 27 Dec 2026.
The older copies end well when their last check did
not run, and Daily Notices then says nothing about a notice nobody confirmed.

| Workflow | New steps | New `parameters` |
| --- | --- | --- |
| Daily Notices | `Notice Is Ready`, `Notices Were Checked` | `Build Error Alert` (also Execute Once), the note `Start Here` |
| Refresh Lists | `Lists Are Ready`, `Lists Were Checked` | `Build Lists Update`, `Build Error Alert` (also Execute Once), the note `Start Here` |

Check, back up, update and read back each one as in steps 1 to 4 of Sync above. **Undo:** `PUT` its backup and read back.

### Mark an invoice number that AutoCount cannot hold

Add Row marks a consignment invoice whose number has more than 30 characters, and Sync says that accounts key it by hand. Before
the first real consignment row. The order does not matter: an older page shows the mark as `number_too_long`.

| What | New `parameters`, nothing else |
| --- | --- |
| Add Row (published) | `Validate Row Request` |
| Sync (off) | `Decide Changes`; it comes with step 4.1 when that is still to be done |
| Approval page | publish it again, as in the next section |

1. Check, back up, update and read back each workflow as in steps 1 to 4 of Save Queue File above.
2. Send the made-up consignment invoice of run 1 above with an invoice number of 31 characters. Must give: `added`, a row `WAITING`
   with `check_flags` `number_too_long` and a note that starts `Do not approve`. Clean up as there.

**Undo:** `PUT` the backups, activate Add Row, and read back.

### Update the daily emails: a bill that accounts key by hand

The two daily emails no longer say "Tried again by itself" for a bill that accounts must key by hand, and a marked invoice
stands in its own table. The email sender checks these words, so both workflows are updated **together, back to back and not
around 09:00**. Before Daily Notices is switched on.

| What | New `parameters`, nothing else |
| --- | --- |
| `XB Accounts Notice Email` (published) | `Validate Notice Request` |
| Daily Notices (off) | `Build Daily Notices`; it comes with step 4.1 when that is still to be done |

Check, back up, update and read back each as in steps 1 to 4 of Save Queue File above. **Undo:** `PUT` both backups, activate
`XB Accounts Notice Email`, and read back.

### Update Sync: an approved file that the poster cannot read

The row then says so, and one alert names it. Before the poster posts anything. **The poster first** (its step
[L4](../autocount-ap-poster/README.md#live-steps)), then this: until the poster names such a file, Sync works as before.

| What | New `parameters`, nothing else |
| --- | --- |
| Sync (off) | `Decide Changes`, `Report Problems`; they come with step 4.1 when that is still to be done |

Check, back up, update and read back as in steps 1 to 4 of Sync above. **Undo:** `PUT` the backup and read back.

### Publish the approval page with the codes that were sent

The page in this repository shows **Sent with other codes** on a posted, approved or held bill whose note says so, and its
**Approve all** leaves out an invoice marked `number_too_long`, which has no **Approve** button either. The published page does none of this yet. This is one live step: take a copy of the published version, publish the built page to the same
link ([the two pages](arap_pages.md)), and look at the Posted view. It needs no change of the Sheet or of a workflow.
**Undo:** publish the copy of the older version again.

### When the queue folders move into a shared drive

Only after the step above has passed and Sync has been updated (step 4.1). Keep `approval_rows` `false` and Sync off until
these checks pass. A wrong or unreachable folder stops with an `AP_DRIVE_*` code (`AP_PENDING_NOT_SAVED` for a new
invoice), and nothing is written to the old folder instead. But a result file that Google does not show to digital@ gives
**no alert**: the row just stays `APPROVED`. So the result files are checked too.

1. **Write down the old folder ids** (Add Row: `pending_folder_id`; Sync: `pending_folder_id`, `approved_folder_id`,
   `undo_folder_id`, `results_folder_id`) in the private report, and back up both workflows.
2. **Put in the new ids:** one in Add Row, then publish it again; four in Sync (it stays off). Read back all five: Add
   Row's equals Sync's `pending_folder_id`, and Sync's four are the ids of the new `pending`, `approved`, `undo` and
   `results` folders. No test here writes an undo file, so compare that id with its folder by hand. The poster's
   `queue_root` must point at the same new folder (its own step on the AutoCount server).
3. **Add Row:** repeat step 5 above there. Leave the made-up row and its file for the next check. If a run gives any
   other answer: stop, clean up (step 5 here), then do the **undo of the move** below, not the undo of the live update
   above: that one brings back workflow versions that cannot save a file. Then report.
4. **Sync, only while the poster is in dry run** (`dry_run` true in its settings; never tick a made-up row otherwise):

   | Do | Must give |
   | --- | --- |
   | tick Approve on the made-up row, run Sync by hand | row `APPROVED`; one file in the new `approved/` |
   | wait for the poster's next dry run, then run Sync by hand again | a file in the new `results/`; row `DRY_RUN` with the poster's note (a hold is fine: the supplier is made up) |

   Still `APPROVED` while the file is in `results/`: Sync cannot see it. Stop, clean up (step 5) and undo the move
   (below). If the poster does not run yet, this check waits, and Sync stays off until it has passed.
5. **Clean up** as in step 6 above, also the made-up row's files in `approved/` and `results/` (each by its id). If the
   poster has answered the made-up row, its next run writes `results/<row_id>.json` once more, because it keeps the row in
   its own ledger. That is harmless: Sync reads a result file only for a row in the Sheet. Leave that file there.
6. **When the AR/AP export folder moves:** put its new id in Refresh Lists (`ac2_folder_id`), run it once by hand and read
   back that `as_at` in the `Lists` tab is new.

**Undo of the move:** switch Sync off if it is on. Check that no file waits in the new folders; one that does is moved back
by hand first (not the made-up row's: those go to the bin, and a result file the poster wrote again may stay). For a stock
bill (`sb-....json`) first untick `approve` in its row and wait for `WITHDRAWN` ([why](stock_bills.md#a-tick-that-is-used-up)).
Put back the old id in Add Row and publish it again, put back **all four** old ids in Sync, and set the poster's `queue_root` back. Read back the five ids. If Refresh Lists was changed, put its old id back too.

### Rollback

- Stop: deactivate Sync and Daily Notices, and set `approval_rows` to `false`. Ticks then wait; nothing new is
  written to `approved/` or `undo/`. Leave Save Queue File and Add Row published: they run only when called, and
  the consignment check cannot be published again while Add Row is not.
- The Sheet, the queue files and the page hold no secrets and are kept; delete them only on the owner's OK.
- `XB Accounts Notice Email`: re-apply its backup (the new kinds are unused while the notices are off). Sync and
  Daily Notices: re-apply the step 4.1 backups, inactive.

## Tests

[tests/test_ap_approvals_workflows.py](../tests/test_ap_approvals_workflows.py) runs the committed Code nodes offline
with fake rows: the pending and approved files against the poster's file contract (canonical SHA-256 matches
Python's), duplicate `row_id`, a stale tick, undo on a row that is not posted, a result file for an unknown or
invalid row, moved columns, a row moved during the write, every result status, results matched to the approval or
undo they answer (a re-held approval, a retried undo, a posting after an undo), re-arming, the undo flow, the daily
notices (their tables, rebuilt and compared by the real `XB Accounts Notice Email` validator, bad shapes refused,
both parts rendered by the real Render Email) and the alerts through the real `XB Ops Alert Email`
validator, the real poster's result files (fake book and bridge) read by the real Sync and Daily Notices, and the consignment check's posting lines and approval row. v2: bill rows (no mapping gives `NO_SUPPLIER`, a
tick on it is refused and writes no file; a mapping gives `WAITING` with the codes; a changed account at the tick goes
into approved v2; two matching rows alert and write nothing; consignment unchanged), the supplier table moving a row
from `NO_SUPPLIER` to `WAITING` one sync after its codes came in, a typed code that stays, two syncs that open and fill in one row or refuse its tick, a tick set meanwhile that is never sent, a refused tick that is never sent later, an
approval that a slower Sync at the same time wrote over, the `NO_SUPPLIER` notice rows, and Refresh
Lists (old files and files with only a header row included). Bills answered by the poster: each answer to an approved v2 file is
copied, then Undo and a new tick work, and an answer to another approval is still refused. The page tests add the bill
sections in headless Chrome: add a mapping, change a code then approve, a row changed under the page refused, a sender row
and a registration row that clash, a refused tick, a
`NO_SUPPLIER` bill with no Approve, missing tabs. Shared drives: every Drive call carries the shared-drive parameters, and
the four workflows that call Drive run step by step against a fake Drive, with the folders in a shared drive and in My
Drive (a queue file is created once and then updated in place; an incomplete search creates nothing and gives
`AP_DRIVE_SEARCH_INCOMPLETE`). HTTP answers: a test gives only what Google sends, and a pretend HTTP step puts it in the
field n8n 3.6.4 would, from the committed step's own response settings. Stored bytes: each upload is sent the way n8n's HTTP step really sends it, and the pending,
approved and undo files that Drive stores must equal the hashed text byte for byte and be read by the real poster. `.github/workflows/ap-approvals-tests.yml`
runs it with the validator and the shared-code drift check.
