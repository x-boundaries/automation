# AP approvals (approve before posting into AutoCount)

A consignment invoice that the consignment invoice check filed as `MATCH` gets one row in a private Google Sheet,
`AP approvals`. A person approves it there (or on the approval page); only then does the AutoCount AP poster on the
AutoCount server key it as a Purchase Invoice. The poster's answer comes back into the same row. Nothing is ever
posted without a tick, and this lane never touches AutoCount itself.

Status: **built, off**. Four inactive n8n exports, a change to the consignment check (switched off by its
`approval_rows` setting) and two new kinds in `XB Accounts Notice Email`. Every live step below needs its own owner
OK. The AutoCount AP poster is a separate lane (`autocount-ap-poster/`, its own switch-on holds).

```text
consignment check (MATCH) --> AP Approvals - Add Row --> Sheet row WAITING + pending/<row_id>.json
person ticks Approve      --> AP Approvals - Sync (every 15 min) --> approved/<row_id>.json, row APPROVED
AutoCount AP poster       --> results/<row_id>.json --> Sync copies it into the row: POSTED / HELD / CANCELLED / DRY_RUN
person ticks Undo (POSTED) --> Sync --> undo/<row_id>.json, row UNDO_REQUESTED --> poster cancels the PI
every day 09:00           --> AP Approvals - Daily Notices --> accounts: what waits, what was posted
```

## The workflows

| Export | Live name | Starts | Does |
| --- | --- | --- | --- |
| `n8n-workflows/ap_approvals_add_row.workflow.json` | AP Approvals - Add Row | called by the consignment check | checks the request against the poster's rules, saves `pending/<row_id>.json` (read back), writes the row under the last row (read back) |
| `n8n-workflows/ap_approvals_save_queue_file.workflow.json` | AP Approvals - Save Queue File | called by Add Row and Sync | creates or replaces one queue file by name in its folder, reads it back (name, folder, size, SHA-256) |
| `n8n-workflows/ap_approvals_sync.workflow.json` | AP Approvals - Sync Ticks And Results | every 15 minutes, or by hand | turns ticks into queue files and the poster's results into row statuses |
| `n8n-workflows/ap_approvals_daily_notices.workflow.json` | AP Approvals - Daily Notices | every day at 09:00, or by hand | sends `AP_APPROVE` and `AP_POSTED` through `XB Accounts Notice Email` |

All four use the Google Drive OAuth2 credential of the intake account (digital@) for Drive and for the Sheets API
(the Drive scope covers the Sheet's values; no separate Sheets credential). Errors go through `XB Ops Alert Email`
under the consignment check's system `CONSIGN-INV`, with keys starting `ap_approvals:`. The shared Sheet and hash
code lives in `n8n-workflows/shared/xb_ap_approvals.js`; `python n8n-workflows/scripts/generate_ap_approvals_code.py`
copies it into the Code nodes (edit the shared file, never a node).

## The Sheet `AP approvals`

One spreadsheet owned by digital@, one tab named `Approvals`. Row 1 holds these headers (exact text, any order:
columns are found by header name, so a moved column still works; a missing or doubled header stops the run):

| Column | Who writes it | What it holds |
| --- | --- | --- |
| `row_id` | automation | `consign-` + 16 hex characters of SHA-256 of the intake key: the same invoice always gets the same row. Never edit it. |
| `supplier` | automation | the supplier name from the consignment supplier table |
| `invoice_no`, `invoice_date`, `due_date` | automation | from the invoice (`due_date` may be empty) |
| `total` | automation | the invoice total, a decimal string such as `318.50` |
| `check_result` | automation | always `MATCH` |
| `pdf_link`, `check_note_link` | automation | Drive links to the filed invoice PDF and the check note |
| `approve` | people | checkbox: tick to approve this invoice for posting |
| `undo` | people | checkbox: tick on a `POSTED` row to cancel its PI |
| `status` | automation | `WAITING`, `APPROVED`, `UNDO_REQUESTED`, `DRY_RUN`, `HELD`, `POSTED`, `CANCELLED` |
| `status_at` | automation | when the status was last set (`YYYY-MM-DDTHH:MM:SS+08:00`) |
| `ac2_doc_no` | automation | the AutoCount PI number once posted |
| `note` | automation | what happened, in plain words, and what to do next |

The item lines (our item codes, quantities, unit costs) stay out of the Sheet: they are in the pending file.
Rows are matched by `row_id`, never by position. The protected columns stop staff from sorting the Sheet: use a
filter view (Data, Filter views) to sort or filter for yourself. People may add their own columns to the right; the
automation writes only `status`, `status_at`, `ac2_doc_no` and `note`, never the ticks.

### What each status means and what to do

| Status | Meaning | What a person does |
| --- | --- | --- |
| `WAITING` | checked as MATCH, not approved yet | open the PDF and check note, then tick **Approve** |
| `APPROVED` | the approved file is written; the poster picks it up on its next run | nothing (unticking Approve does not withdraw it) |
| `DRY_RUN` | the poster is in dry run: it says whether it would post or hold; nothing was posted | nothing; read the note |
| `HELD`, note `Held (...)` | a check failed before AutoCount was called (reason codes in the note); the poster keeps the approval and checks it again on every run | fix the cause (for example the supplier or item mapping in AutoCount): the poster then posts it by itself and the row turns `POSTED`. Ticking again changes nothing. To drop a held invoice for good, ask the automation owner |
| `HELD`, note `Held (ac2_login_refused)` | AutoCount refused the poster's login (no free seat, or the login failed). After that the poster makes no AutoCount login until its night run, just after midnight, so every approval waits for tonight | nothing: the poster tries it again by itself tonight. Ticking again changes nothing |
| `HELD`, note `Not posted (...)` | AutoCount or the poster's link to it refused this approval (for example a closed period, a credit limit, or an AutoCount update); the poster never tries this approval again | fix the cause (ask accounts if unsure), then clear **Approve**: at the next sync the row goes back to `WAITING` with the note `Ready to approve again (last try not posted: <reason codes>)`, and a new **Approve** sends it again |
| `POSTED` | the PI is in AutoCount (`ac2_doc_no`) | check it in AutoCount; tick **Undo** only to cancel it |
| `UNDO_REQUESTED` | the undo file is written; the poster cancels the PI on its next run | nothing |
| `CANCELLED` | the PI was cancelled by an undo (its AP invoice is cancelled with it); the row stays `CANCELLED` | AutoCount keeps the supplier invoice number on the cancelled PI and refuses it again, so the poster holds a new **Approve** of this row (`supplier_invoice_no_used_by_cancelled`). To re-enter the invoice, ask accounts to key it into AutoCount by hand with a suffix on the supplier invoice number (for example `-R1`), then ask the automation owner to drop the row |

A `POSTED` row whose undo was refused keeps `POSTED` with the note `Undo refused (<reason>)`: clear **Undo**, wait
until the note is back to `Posted into AutoCount.` (the next sync), then tick it again to retry. A box cleared and
ticked again between two syncs counts as never cleared. Ticking both boxes, or **Undo** on a row that is not posted, only sets a note.

## The queue files (the contract with the AutoCount AP poster)

A private Drive folder owned by digital@ with four subfolders, synced to the AutoCount server (the poster's
`queue_root`): `pending/`, `approved/`, `undo/`, `results/`. Contract: `autocount-ap-poster/README.md`, "The file
contract". The poster reads `approved/` and `undo/` and writes `results/`; n8n writes the other three and reads
`results/`.

- `pending/<row_id>.json` (Add Row): `{ schema: "xb.ap_posting.pending.v1", row_id, created_at, payload, payload_sha256 }`.
  The payload: `supplier` (the supplier key: the supplier name lowercased, other characters as `-`), `creditor_name`,
  `invoice_no`, `invoice_date`, `due_date` (left out when the invoice has none), `currency` `SGD`, `check_result`
  `MATCH`, `lines` (`item_code` = our AutoCount item code from our sales report, `description`, `qty`, `unit_cost`
  before GST), `subtotal`, `tax`, `total`, `pdf_sha256`, `drive_link`. Every amount and quantity is an exact decimal
  string. `payload_sha256` is SHA-256 of the canonical JSON (keys sorted, no whitespace).
- `approved/<row_id>.json` (Sync, on Approve): `{ schema: "xb.ap_posting.approved.v1", row_id, approved_at, payload,
  payload_sha256 }`, the stored payload unchanged. A new tick on a row back at `WAITING` (after a `Not posted` hold)
  writes a new `approved_at` (the poster posts each approval at most once).
- `undo/<row_id>.json` (Sync, on Undo of a `POSTED` row): `{ schema: "xb.ap_posting.undo.v1", row_id, requested_at }`.
- `results/<row_id>.json` (the poster): `status`, `ac2_doc_no`, `reason`, `at` and so on, plus the key of what it
  answers: `approved_at` (copied from the approved file) for a post, hold or dry-run answer, `requested_at` (copied
  from the undo file) for an undo answer (`CANCELLED`, or `POSTED` with an `undo_*` reason). A `HELD` answer also
  says `retry`: `auto` (note `Held (...)`) or `new_tick` (note `Not posted (...)`); a `HELD` answer without one of
  these is not copied (alert `AP_RESULT_FILE_INVALID`). Sync reads a result
  only when its file changed after the row's `status_at` (5 minutes of clock slack), together with the row's approved
  and undo files, and copies it only when its key is the one in those files now. A result with another key, or none
  (an older poster), is never copied: alert `AP_RESULT_KEY_MISMATCH`. An answer the row has already moved past waits
  (for example the `POSTED` answer while the row waits for its undo). `APPROVED`, `HELD`, `DRY_RUN` and `POSTED` rows
  take approval answers; `UNDO_REQUESTED`, `POSTED` and `CANCELLED` rows take undo answers. A new PI for a
  `CANCELLED` or `WAITING` row is never copied: alert `AP_RESULT_POSTED_AFTER_UNDO`.

Add Row refuses (answer `rejected`, nothing written) what the poster would refuse: an unknown key, a bad supplier
name or invoice number, more than 100 lines, a quantity or cost with more than 4 decimals, lines that do not add up
to the subtotal within S$0.05, or a subtotal plus tax that is not the total within S$0.01.

## Notices to accounts

Through `XB Accounts Notice Email` (the closed contract: docs/accounts_notice_email.md, AP approval notices). Each
notice is one table-first email: a status word, one top line, one table **Supplier / Invoice / Dated / Status** (up to
20 rows, then "And <n> more"), and a Next line that names the approval page (with its link) and the Sheet.

- `AP_APPROVE`, every day at 09:00 when rows are `WAITING`: title "<n> invoices to approve", status TO DO, one row per
  waiting invoice with a `WAITING` badge. Ref `apapprove:<date>`, so one per day.
- `AP_POSTED`, every day at 09:00 when the poster answered in the last 24 hours: title "Invoice posting, last 24
  hours", the counts as the top line, one row per answer: Posted (green, with the AutoCount number under the
  supplier), Held (amber: "Tried again by itself (<reason codes>)", or "Tried again tonight by itself, no action needed
  (ac2_login_refused)" when AutoCount refused the poster's login), Not posted (red: "Fix the cause, clear Approve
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
exactly `AP approvals` that the viewer can see, and the page reads only the fixed tab `Approvals`. Exactly one match
is read, after its row 1 is checked against the 15 headers; none, or more than one (each listed with a link), stops
with a plain message and reads nothing, so the page never guesses between copies. Keep one spreadsheet with that
exact title and share it with each approver (editor). A small **Use a different Sheet** link at the foot (also in
those messages) lets a viewer pick one Sheet by its link; that choice is kept in that browser only, the band says
"Sheet chosen by hand" while it is on, and **Find it automatically again** clears it. The page holds no Sheet id
and no invoice data: it reads the Sheet at view time through the viewer's own Google Sheets connector. It shows
waiting rows first (supplier, invoice, dates, total, links) with **Approve** per row and
**Approve all waiting** (a confirm dialog lists the rows), and **Undo** on posted rows (confirm dialog). Before each
write it reads the row again by `row_id`: a row that is no longer `WAITING` (approve) or `POSTED` (undo), or whose
total changed, is refused. It writes only the `approve` or `undo` cell, as the viewer, so the Sheet's version
history shows who approved. After writing it reads the Sheet back: if rows were sorted or moved during the write,
so that the tick landed on another invoice, it names that Sheet row and says to clear the box there. Without the
connector, or if a read fails, it says so and links the Sheet, where the same ticks work by hand. The page needs the
viewer's Google Drive connector (tool `search_files`), Google Sheets connector (tools `get_values` and
`update_values`) and edit access to the Sheet. Offline tests: `tests/test_ap_approval_page.py` (the real page in
headless Chrome behind fake connectors, fake rows only).

## When it stops

Every failure sends one `XB Ops Alert Email` (system `CONSIGN-INV`, key `ap_approvals:<code>`, row ids by their
last 3 characters only; never a supplier, invoice number or amount) and the run ends as failed. Ticks are not lost:
the next run that works acts on them.

| Code | Cause | What to do |
| --- | --- | --- |
| `AP_SETTINGS_INVALID` | an id in Approval Settings is missing or still a placeholder, or (Daily Notices) `page_url` is not a claude.ai link with a path of at most 80 characters | fill in Approval Settings |
| `AP_SHEET_COLUMNS` | a header in row 1 is missing, renamed or doubled | restore the header text |
| `AP_SHEET_READ_FAILED`, `AP_SHEET_WRITE_FAILED` | the Sheets API refused (sharing, credential) | check the Sheet is owned by or shared to digital@ and the credential works |
| `AP_SHEET_DUPLICATE_ROW` | two rows have the same `row_id` | delete the extra row (keep the one with the ticks) |
| `AP_ROW_ID_INVALID`, `AP_ROW_STATUS_UNKNOWN` | a `row_id` or `status` cell was edited by hand | restore it from version history |
| `AP_SHEET_TARGET_NOT_EMPTY` | the row under the last row has someone's text | clear that row or move the text |
| `AP_SHEET_ROW_MOVED`, `AP_SHEET_WRITE_NOT_READ_BACK` | rows moved while the sync wrote, or the protection blocks digital@ | check those rows; the next run sets them again |
| `AP_QUEUE_FILE_DUPLICATE` | two files with the same name in one queue folder | move the older one out of the folder |
| `AP_QUEUE_TOO_MANY_FILES` | more than 1000 files in the queue folders | archive old files of finished rows (`POSTED` or `CANCELLED` long ago) into a subfolder |
| `AP_DRIVE_*`, `AP_QUEUE_FILE_NOT_SAVED` | a Drive call or read-back failed | check Drive; the next run tries again |
| `AP_PENDING_MISSING`, `AP_PENDING_INVALID` | an approved row's stored invoice data is gone or damaged | delete that row (and any damaged pending file), then run its email again in the consignment check: the row and its pending file are added again |
| `AP_RESULT_FILE_INVALID` | a result file from the poster could not be read | check the poster on the AutoCount server |
| `AP_RESULT_KEY_MISMATCH` | a poster result does not echo the row's current approval or undo (an older poster, or a file changed by hand); nothing was copied | check that PI in AutoCount and the poster version; the alert repeats every run until the next answer arrives |
| `AP_RESULT_POSTED_AFTER_UNDO` | the poster posted a new PI for a row that was cancelled | check that PI in AutoCount and cancel it there if it is not wanted; tell the automation owner (the poster should never do this) |
| `AP_NOTICE_FAILED` | `XB Accounts Notice Email` did not send | check that workflow; tomorrow's run sends again |

### Approval row problems (from the consignment check)

The consignment check never stops a batch for an approval row. After the batch it sends one alert
`run_failed:approval_row_failed` naming each email (last 3 characters of the Gmail message id) and a code:

| Code | Cause | What to do |
| --- | --- | --- |
| `REPORT_HAS_NO_ITEM_CODES` | our sales report has no item code on every row | fix the report's item codes; post this invoice by hand |
| `REPORT_NUMBER_NOT_EXACT`, `REPORT_ITEM_CODE_INVALID`, `TOO_MANY_LINES` | the report's quantities, costs or codes cannot be posted exactly | post this invoice by hand |
| `AP_ROW_PAYLOAD_CHANGED` | the same invoice came again with different data | compare the pending file with the new check note; a person decides (delete the row and its pending file to add it again) |
| `AP_ROW_TOTAL`, `AP_ROW_LINES_NOT_SUBTOTAL` and other `AP_ROW_*` | the invoice data breaks a poster rule | post this invoice by hand |
| `AP_SHEET_*`, `AP_DRIVE_*`, `AP_PENDING_*` | as in the table above | fix the cause, then run that email again from Run Again For One Email |

Running the email again files nothing twice, sends no second notice, and adds the row once.

## Settings (in n8n only)

- **Approval Settings** in each workflow: `spreadsheet_id`, `sheet_tab` (`Approvals`), the folder ids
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
   published):
   1. update the live copies from the merged exports: `XB Accounts Notice Email` first (it rebuilds and checks the
      notices Daily Notices sends), then `AP Approvals - Sync Ticks And Results` and `AP Approvals - Daily Notices`.
      The copies imported in step 2 (10 Dec 2026) run older code: without this, a refused approval gets a note
      saying the poster tries it again, a `CANCELLED` row goes back to `WAITING`, the daily email promises a retry
      that never comes, and the notice email refuses the table-first notices (or the old notices, once it is
      updated alone). For each: back up first; keep every private value (settings, workflow ids), the credential
      bindings and the state (Sync and Daily Notices inactive; the notice email with its `test_mode` and
      `live_kinds`); read back that the Code nodes and notes match the export and nothing else changed. The notice
      email is published, so `PUT` it and then `POST /workflows/<id>/activate`, and read back `active` true and
      `activeVersionId` equal to the new `versionId`: after a `PUT` alone, callers keep running the old version and
      the first Daily Notices run fails with `AP_NOTICE_FAILED`. AP Approvals - Add Row and AP Approvals - Save Queue
      File need no update: Save Queue File's export has not changed since step 2, and Add Row's differs only in the
      shared `sheet` block's held-note helpers (`AP_NOTE_HELD`, `AP_NOTE_NOT_POSTED`, `apHeldNote`), which Add Row
      never calls;
   2. publish AP Approvals - Save Queue File, then AP Approvals - Add Row (skip any already published in step 2;
      both run only when called);
   3. activate Sync and Daily Notices;
   4. set `approval_rows` to `true` in the consignment check (and publish that change if the check is published);
   5. share the Sheet (editor) and the page to accounts@.

   Read back that all four AP workflows are published. The poster stays in dry run, so a tick gives `DRY_RUN` rows
   only. Read back after the next consignment email: one `WAITING` row, its pending file, no alert.
5. **"OK AP approvals go-live"** (together with the poster's own switch-on, step 6 of its
   [ordered switch-on](../autocount-ap-poster/README.md#switch-on-in-order)): first read back that the live Sync, Daily
   Notices and `XB Accounts Notice Email` still match the merged exports (step 4.1); if an export changed since,
   update that copy again the same way. When the notice code changed, update the notice email and Daily Notices
   together, back to back and not around 09:00: a sender on one version refuses notices built by the other. Then
   share the Sheet and the page to the director and the accounts lead; add `AP_APPROVE,AP_POSTED` to `live_kinds` of `XB Accounts Notice Email` so the notices go to
   accounts@ with the director and the accounts lead in cc. accounts@ files them under `Automation/Notices` (its
   Gmail filter).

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
notices (one table each, rebuilt and compared by the real `XB Accounts Notice Email` validator, bad shapes refused,
both parts rendered by the real Render Email) and the alerts through the real `XB Ops Alert Email`
validator, the real poster's result files (fake book and bridge) read by the real Sync and Daily Notices, and the consignment check's posting lines and approval row. `.github/workflows/ap-approvals-tests.yml`
runs it with the validator and the shared-code drift check.
