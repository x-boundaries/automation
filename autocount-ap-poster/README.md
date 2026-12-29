# AutoCount AP poster (consignment invoices and stock bills)

Status (24 Dec 2026): **installed in dry run, posts nothing.** The task runs every 15 minutes on the AutoCount server since 16 Dec 2026, reads the queue and writes nothing to AutoCount; the daily health check watches it. Proven offline with fake data, and end to end on the test book `AED_TESTINGAPI` in December 2026 (a post, its read-back, an undo, the refusals). Nothing posts into the live book until the switch-on holds at the end of this page are cleared, each with its own owner OK.

It handles two kinds of approved supplier invoice:
- **Consignment invoices**, made from the supplier's Purchase Consignment. Most of this page describes these.
- **Stock bills**, made from goods receipts: [Stock bills](#stock-bills) says what differs. Built, tested offline only, and off: no supplier is set up for it, and the check that writes these files has its hand-over switched off.

## What it does

When accounts approve a consignment supplier invoice (Brimag first, Hermes later), this poster creates the AutoCount **Purchase Invoice** for it by **transferring the sold lines from the supplier's open Purchase Consignment** (PC to PI). That is how accounts key it by hand today: stock leaves consignment and the amount owed is raised.

```
consignment check (n8n) -- MATCH --> approval Sheet row (WAITING)
approver ticks Approve  --> n8n writes approved/<row_id>.json
this poster (AutoCount server, every 15 min) --> PI in AutoCount --> results/<row_id>.json
n8n reads results/      --> Sheet status POSTED / HELD / CANCELLED / DRY_RUN
approver ticks Undo     --> n8n writes undo/<row_id>.json --> poster cancels the PI
```

- Who starts it: a Windows scheduled task on the AutoCount server (installed later, at switch-on; not part of this build).
- Inputs: the queue folder (a private Drive folder the server syncs) and read-only SQL reads of the AutoCount book.
- Main actions: checks every guard, then (only when switched on) creates one PI per approved invoice, reads it back by SQL, and cancels a PI when an undo is ticked.
- Outputs: one result file per row, and `audit.jsonl` in the private state folder on the server.
- Who acts on problems: accounts see HELD rows with a reason in the Sheet; errors in the run itself need the automation owner (see Failure and recovery).

Expense bills (utilities, telco, Town Council, courier) are **out of scope**: AutoCount is not used for them today.

## Safety

- **Dry run is the default.** In dry run the poster never opens an AutoCount session: it runs read-only SELECTs only and writes a `DRY_RUN` result saying whether a real run would post or hold, and why.
- **Kill switch:** a file named `STOP` in the state folder stops every run before anything is read.
- **Book:** only `AED_TESTINGAPI`, or the live book `AED_XBOUNDARIES` when `live_ok` is true. Any other name is refused, in the settings reader and again in the bridge.
- **Per-supplier switch** `enabled` (default false) and **`from_date`** (default 2027-01-01): an invoice dated before it is held, enforced only once the supplier is switched on (dry run reports it).
- **Its own AutoCount user** (`AUTOPOST`, limited rights). The poster refuses `sa` and refuses a user who is in the `ADMINS` group. The password lives in Windows Credential Manager on the server, never in a file.
- **Writes only on the qualified build:** the sha256 of `AutoCount.dll`, `AutoCount.Invoicing.dll` and `AutoCount.Purchase.dll` must match the pins in the settings, so an AutoCount update stops posting until it is proven again.
- **A refused AutoCount login waits for the night** (`ac2_login_refused`): when AutoCount refuses the poster's login (no free licence seat, or a wrong password or an inactive user, which give the same answer), the run makes no further AutoCount call, keeps every approval and undo, and exits 2. From then on only a run that starts between 00:00 and 00:59 SGT logs in, once a night; see Failure and recovery.
- **No new AutoCount call after `run_budget_seconds`** (default 240) of a run, so a run that starts at :05 has finished before member sync's busy :15. What is left waits for the next run.
- **Its SQL reads check who they are first.** Before any other query on a connection, the poster reads its own login, book and roles: `sa` is always refused, another book is refused, and a `sysadmin` or `db_owner` login is refused unless `sql.identity.allow_privileged_identity` is true (the same rule as the stock, AR/AP and sales extracts).
- **It only ever opens a purchase invoice.** The bridge knows one AutoCount command, `PurchaseInvoiceCommand`; a test pins that. It never opens an order, a receipt or a stock document.
- **Read-back by SQL is the truth.** Every PI carries a marker `AUTO-<12 hex>` in `RefNo2`. After a post, the poster looks for that marker by SELECT: found means posted, not found means not posted, whatever the bridge said.
- **Nothing is deleted.** Undo cancels the PI (AutoCount keeps it, marked cancelled). The poster never edits or deletes an approved or undo file.

### Guards (all must pass, else the row is HELD with the reason)

| Reason code | Rule |
| --- | --- |
| `supplier_not_configured` | the file's `supplier` is a key in the settings |
| `check_result_not_match` | the consignment check said `MATCH` |
| `invoice_no_too_long` | the supplier invoice number has at most 30 characters, which is what AutoCount stores. The approval workflow takes 40 and marks a consignment invoice over 30 before anyone ticks it: accounts key that bill by hand |
| `lines_do_not_add_to_subtotal` | qty x unit cost of the lines = subtotal, within S$0.05 |
| `subtotal_plus_tax_not_total` | subtotal + tax = total, within S$0.01 |
| `tax_on_non_gst_supplier` | tax is 0 when the supplier's tax code is `NR` |
| `before_from_date` | invoice date on or after `from_date` (only when switched on) |
| `invoice_date_in_future` | invoice date not after today |
| `creditor_not_found`, `creditor_inactive` | the mapped creditor exists and is active |
| `supplier_invoice_no_used` | no live PI or AP invoice of that creditor has this supplier invoice number (AutoCount also refuses duplicates itself) |
| `supplier_invoice_no_used_by_cancelled` | no cancelled PI or AP invoice of that creditor has it either: AutoCount refuses at `Save` a number that a cancelled document still holds (test-book proof, December 2026), so the row is held before any AutoCount call. Checked only when no live document holds it |
| `marker_already_used` | no live PI carries this row's marker |
| `line_item_not_on_pc` | every line's item code is on an open PC of the creditor |
| `line_unit_cost_not_pc_price` | the PC unit price equals the invoice unit cost, within S$0.01 |
| `pc_tax_code_mismatch` | the PC line's tax code equals the supplier's `tax_code` (when set) |
| `pc_uom_missing` | the PC line has a unit of measure (AutoCount's transfer call needs it) |
| `pc_price_too_precise`, `pc_qty_too_precise` | the PC unit price needs at most 6 decimals and each quantity taken from a PC line at most 4, which is what the bridge accepts. AutoCount stores 8 decimals (`10.00000000`); the poster sends them without trailing zeros (`10`) and never rounds |
| `pc_qty_not_enough` | enough quantity remains on the PC lines (oldest PC first; remaining = PC qty minus the larger of AutoCount's own counter and the live PI transfers) |
| `bill_cannot_be_judged` | every value the guards need can be read (for example, no empty quantity on a PC line). Holds only this row, with `retry: "new_tick"`; the run says it needs attention (exit 2), and the daily health email shows `poster_problems` |

No amount cap: a person approves each invoice, and the PC caps both quantity and price.

## The file contract (what the approval workflow writes and reads)

All files are UTF-8 JSON. `<row_id>` matches `^[a-z0-9][a-z0-9_-]{7,63}$` and equals the file name without `.json`. Amounts and quantities are **strings** (no floats). Example values below are fake.

### `approved/<row_id>.json` (written by n8n when Approve is ticked)

```json
{
  "schema": "xb.ap_posting.approved.v1",
  "row_id": "consign-ex000001",
  "approved_at": "2027-01-09T09:00:00+08:00",
  "payload": {
    "supplier": "brimag",
    "creditor_name": "Example Supplier Pte Ltd",
    "invoice_no": "INV-EX-0001",
    "invoice_date": "2027-01-05",
    "due_date": "2027-01-12",
    "currency": "SGD",
    "check_result": "MATCH",
    "lines": [
      {"item_code": "ITEMA01", "description": "Example tent", "qty": "2", "unit_cost": "10.00"}
    ],
    "subtotal": "20.00",
    "tax": "0.00",
    "total": "20.00",
    "pdf_sha256": "<64 hex>",
    "drive_link": "https://example.com/file"
  },
  "payload_sha256": "<64 hex>"
}
```

- `payload` is the `pending/<row_id>.json` payload, copied unchanged. `item_code` is **our** AutoCount item code (from our sales report), not the supplier's.
- `payload_sha256` = sha256 of the canonical form of `payload`: keys sorted at every level, no whitespace (`,` and `:` separators), UTF-8, non-ASCII characters written as is (not `\u` escaped). A mismatch holds the row (`approval_payload_sha256_mismatch`).
- `approved_at` (with a time zone) identifies the approval. Each approval is posted at most once. After an undo, a **new tick** (new `approved_at`) is needed to post the row again.
- **Which holds are retried:** a guard hold (the table above) is checked again on every run, and the approval posts by itself once the cause is fixed (result `retry: "auto"`). A refused AutoCount login (`ac2_login_refused`, also `retry: "auto"`) is tried again by itself at the night retry, 00:00-00:59 SGT, with no new tick; approvals ticked while it waits wait for that night too. A post that was tried and not made (AutoCount or the bridge refused it, the bridge gave no answer, or the post could not be confirmed) is never tried again for that approval, nor is an approval whose file changed after the tick (`approval_changed_after_tick`) or that could not be judged (`bill_cannot_be_judged`): the result says `retry: "new_tick"`, and only a new tick tries again. The approval workflow then tells staff to clear Approve, which puts the row back to WAITING for a new Approve, and its daily email lists the row as `Not posted`, not `Held`.
- **Undo, then post again:** cancelling a PI cancels its AP invoice too, but both keep the supplier invoice number, and AutoCount refuses that number again. So the approval workflow keeps the row `CANCELLED` (it offers no new Approve), and any new approval of the same invoice is held with `supplier_invoice_no_used_by_cancelled` and never reaches AutoCount. To re-enter the invoice, accounts key it into AutoCount by hand with a suffix on the supplier invoice number (for example `-R1`), and the automation owner drops the row (Failure and recovery, "Drop a row for good").
- A tick the poster first sees while the row is `POSTED` is **used up**: it is answered (`POSTED`, with its `approved_at`) and never posts later, even after an undo. Only a tick made after the undo is taken as a new approval (and held, as above, while a cancelled document keeps its supplier invoice number).
- Keys are closed: an unknown key holds the row (`approval_payload_keys_invalid`). Currency must be `SGD`.

### `undo/<row_id>.json` (written by n8n when Undo is ticked on a POSTED row)

```json
{"schema": "xb.ap_posting.undo.v1", "row_id": "consign-ex000001", "requested_at": "2027-01-10T09:30:00+08:00"}
```

Each `requested_at` is acted on once. An undo for a row that is not posted is ignored (audit only). Undo waits while the poster is in dry run, while a refused login waits for the night retry (the undo is not used up, and the row's result file is left as it was before that undo, the post's answer or an earlier undo's, so the Sheet keeps the row `UNDO_REQUESTED`), and when the run budget is spent.

### `results/<row_id>.json` (written by the poster; n8n copies it into the Sheet)

```json
{
  "schema": "xb.ap_posting.result.v1",
  "row_id": "consign-ex000001",
  "status": "POSTED",
  "ac2_doc_no": "PI-EXAMPLE",
  "reason": null,
  "book": "AED_TESTINGAPI",
  "dry_run": false,
  "payload_sha256": "<64 hex>",
  "approved_at": "2027-01-09T09:00:00+08:00",
  "at": "2027-01-10T10:00:05+08:00"
}
```

Each result names the tick it answers, so the approval workflow can tell a fresh answer from an old one:
- `approved_at`: the approval the latest post or hold answer answers. A refused file (`approval_*` hold reasons) is answered on the tick it names, so its reason reaches the Sheet too. It is null only when the file names no tick for its row, twice in a row, and the row has no other answer.
- `requested_at`: present only when the latest answer is to an undo (`CANCELLED`, an `undo_*` reason on `POSTED`, or an undo for a row that was not posted). A later approval answer drops it.
- `retry` (on `HELD` only): `auto` or `new_tick`, as in "Which holds are retried" above, or `by_hand` (stock bills only: accounts key this bill themselves).
- `approved_file_unreadable` (only while it is true, never on `POSTED`): the code of the approved file, when the poster could not read it twice in a row. It stays while the file is missing from the poster's folder after that, until a file for the row reads again. The rest of the answer stays the answer to `approved_at`. Every run that finds the file and tries again writes a new `at`, so a reader takes it for the current tick only when `at` is later than that tick.
- A reader takes a result only when the key matches the row's current approval or undo, and ignores keys it does not know.

| `status` | Meaning | `reason` |
| --- | --- | --- |
| `DRY_RUN` | Nothing written. `would` is `post` or `hold`. | why it would be held, comma-separated |
| `HELD` | Not posted. `retry: "auto"`: fix the cause and the poster posts it by itself on a later run. `retry: "new_tick"`: fix the cause, then clear Approve and tick it again. | `auto`: the guard codes above, and `ac2_login_refused` (AutoCount refused the login; tried again at the night retry). `new_tick`: a post tried and not made (`ac2_refused_*`, `ac2_call_failed`, `autocount_build_not_qualified`, `sdk_surface_*`, `transfer_result_mismatch`, `bridge_failed`, `bridge_no_answer`, `post_unconfirmed`, and the bridge's other codes), or `approval_changed_after_tick` |
| `POSTED` | The PI exists; `ac2_doc_no` is its number. | normally null; `readback_mismatch_*` or `posted_after_bridge_error` need a person to check the PI; `undo_*` means an undo was refused and the PI is still live |
| `CANCELLED` | The PI was cancelled by an undo. | normally null; `undo_readback_pc_transfered_qty` means the cancel did not give the PC lines back exactly what the PI took, and `undo_readback_unreadable` that this could not be compared; both need a person |

When the last post or undo was tried and not made, the file also carries `detail`: where it stopped (`stage`) and what the bridge could name, as in:

```json
"detail": {"stage": "before_save", "step": "PurchaseInvoice.PartialTransfer", "call": "PurchaseInvoice.PartialTransfer",
           "exception_type": "System.IO.FileLoadException", "load_exception_type": "System.IO.FileLoadException",
           "assembly": "Example.Dependency, Version=1.2.3.4", "hresult": "0x80131040"}
```

- `step` is the last step the bridge reached (from its answer, else the last step it named on its error output).
- When the error is not one of the bridge's own codes (reason `bridge_failed`), `exception_type` is the .NET type name and `at` is the bridge script line that threw, as file name and line number (`ac2_ap_poster_bridge.ps1:512`).
- For `transfer_result_mismatch`, the first check that failed:
  - `check_field`: `FromDocType`, `FromDocNo`, `FromDocDtlKey`, `ItemCode`, `Qty`, `UnitPrice`, or `row_count`; for a stock bill also `UOM`, `TaxCode`, `CurrencyCode`, `CurrencyRate`, `InclusiveTax`, `Tax`, `FinalTotal`;
  - `check_problem`: `empty`, `unreadable` or `differs`;
  - `check_line`: the plan line, counted from 1.
  For `row_count`, it gives `rows_found` and `rows_expected` instead. The lines are checked before the row count, so an extra row still shows that every planned line arrived.
- For an AutoCount refusal (`ac2_refused_*`), `refusal_hints` names which fixed topics AutoCount's message mentioned, comma-separated in this order: `supplier_invoice_no`, `duplicate`, `cancelled`, `period_closed`, `access_right`, `credit_limit`, `quantity`, `stock`, `date`; or `none`. The bridge matches the message against a fixed pattern per topic and passes on only these names, never the message.

These fields are step, type, call, check, hint and assembly names, line numbers, row counts and an HRESULT only, each kept only when it matches a strict pattern. A path is cut to its file name, and vendor messages never appear. The same `detail` is in the audit's `post_not_made` or `cancel_not_made` line.

For `ac2_login_refused` on the row whose post met the refusal, `detail` is `{"stage": "login", "step": "Bridge.Login", "code": "autocount_session_initialization_failed"}`; rows held behind it have no `detail`.

When the bridge gave no answer at all (reason `bridge_no_answer`), `detail` says how it ended instead:
- `stage`: `bridge_crashed` (it exited with an error and no answer), `bridge_output_unreadable` or `bridge_timeout`;
- `exit_code`: the process exit code in hex (`0xC00000FD` is a stack overflow);
- `last_step`: the last step the bridge named on its error output before it stopped, such as `PurchaseInvoice.PartialTransfer`. The bridge writes only fixed step names there.

The file is written in place, never by a rename: a temporary copy beside it must re-read to the same bytes, then those bytes go into the existing file, which must re-read to them, and the copy is removed (the stock and AR/AP exporters' own writer, `publish_verified` in `scripts/autocount_stock_balance_hourly.py`). Drive for desktop keeps every file a rename replaces as a parentless numbered copy in the My Drive root. A write that fails leaves the old file and fails the run (`result_write_failed`). The poster rewrites it only when something changed (a new answered `approved_at` or `requested_at` counts, even with the same status and reason), and rewrites a missing one.

## Settings

A private JSON file on the server (template: [settings.example.json](settings.example.json); never committed with real values).

| Key | Meaning |
| --- | --- |
| `book` | `AED_TESTINGAPI` or `AED_XBOUNDARIES` |
| `live_ok` | must be true for the live book, and false for the test book |
| `dry_run` | default true |
| `from_date` | default `2027-01-01` |
| `max_posts_per_run` | default 10 (1-50) |
| `max_stock_posts_per_run` | default 1 (1-50): stock bills posted in one run; they count towards `max_posts_per_run` too |
| `run_budget_seconds` | default 240 (60-840): no new AutoCount call after this many seconds of a run; the rest waits for the next run (`post_deferred` or `undo_waiting`, reason `run_budget`) |
| `queue_root` | folder holding `approved/`, `undo/` and `results/`: the `AP posting queue` folder as Drive for desktop shows it on the server, `<automation folder in the company shared drive>\AP Bills to AutoCount\AP posting queue` (a new folder since 24 Dec 2026; the old one in My Drive is no longer read) |
| `state_root` | private local folder: `audit.jsonl`, `poster.lock`, `claims/`, `STOP` |
| `ac2.assembly_root` | AutoCount 2.2 program folder |
| `ac2.server` | AutoCount SQL instance as AutoCount names it |
| `ac2.credential_target` | Windows Credential Manager entry (generic) holding the `AUTOPOST` user and password |
| `ac2.assembly_pins` | sha256 of the three DLLs; required once any write is possible (from `probe`) |
| `ac2.expected_rights` | the exact list of AutoCount right IDs (CmdIDs) the posting user should hold; read by `check-rights` |
| `sql` | read-only connection (`ApplicationIntent=ReadOnly`): `server`, `odbc_driver`, `encrypt`, `trust_server_certificate`, `query_timeout_seconds`, `identity` |
| `sql.identity.auth_mode` | `windows_integrated` (default: the task's Windows login) or `sql_login` |
| `sql.identity.sql_login`, `sql.identity.credential_target` | `sql_login` only: the SQL login (the read-only `xb_ac2_readonly`, once it has been set up for the readers; `sa` is refused here and at every connection) and the Windows Credential Manager entry holding its password, read in memory only |
| `sql.identity.allow_privileged_identity` | default false: a connection whose login is `sysadmin` or `db_owner` (or SQL Server cannot tell) is refused (`sql_identity_privileged`). Set true only while the reads still use the task's Windows login and it is an administrator |
| `stock_suppliers.<key>` | a supplier of stock bills: see [Stock bills](#stock-bills) |
| `suppliers.<key>` | `enabled`, full `creditor_code`, `tax_code` (Brimag `NR`, confirmed by the accountant), PI `description` |

## Commands

Run with the server's Python from a pinned clone:

```
python autocount-ap-poster\xb_ap_poster.py <command> --settings <path>
```

| Command | Does | Writes |
| --- | --- | --- |
| `check-config` | validates the settings and prints a masked summary; fails with `queue_root_missing` (or `queue_<sub>_folder_missing`) when the server cannot see `queue_root` and its three subfolders | nothing |
| `probe` | lists the AutoCount SDK members the bridge needs and the DLL hashes; `supported: true` when every call has a shape the bridge can make, and `stock.supported` the same for what a stock bill needs on top | nothing (no login) |
| `check-schema` | proves every table column the SELECTs use exists in the book and is readable by the poster's login (including `DocTransfer`) | nothing |
| `check-rights --user <id>` | the user's granted AutoCount rights (its own and its groups', `AccessRight.CmdID`) must be exactly `ac2.expected_rights`; it must be in a group and not in `ADMINS` | nothing |
| `session-smoke` | logs in as the posting user and runs the session a post uses up to `PurchaseInvoiceCommand.Create` (pins, login, book check), then finds the transfer and save calls; no `AddNew`, no `Save`. Prints `steps` reached and, on failure, the same `detail` as a held post. Works with `dry_run` on | nothing in the book (AutoCount may note the login itself) |
| `transfer-preview --row-id <row_id>` | for a stock bill it also prints the currency, rate, GST tick, tax and total AutoCount worked out (`figures`). Test book only, with `dry_run` on or off: for one approved row whose guards all pass, the bridge runs a post's own steps (`AddNew`, header and marker, `PartialTransfer` per line) and its pre-save check, then stops. No claim and no `Save`: AutoCount drops the unsaved document. Prints the check's answer (`ok`, `header_ok`, `problem`), the row counts, the detail column names that may hold the source line (`source_columns`) and, per transferred row: the item code's last 3 characters, quantity, unit price, source type and line key, the plan line its source key names (`plan_line`, empty while the key is), which checked cells are empty, which source columns are filled, and the number in each filled numeric source column (`numbers`). A row a post would hold gets `row_would_hold` with its reasons, and the bridge is not started | nothing in the book (AutoCount may note the login itself) |
| `counts` | PI and AP invoice row counts (to prove a dry run wrote nothing) | nothing |
| `run [--status-dir <folder>]` | one poster run; with `--status-dir`, then `last_run_status.json` in that folder (Status file, below) | results, audit, the status file; AutoCount only when switched on |
| `status` | the ledger's view of each row, and `login_hold` (`since`, `night_failures`, `night_try`) or null | nothing |
| `proof-native-duplicate --row-id <id>` | test book only: posts an approval whose only failing guard is the duplicate supplier invoice number, to prove AutoCount refuses it too | test book |

`session-smoke`, `transfer-preview` and `proof-native-duplicate` are run by hand and log in whether or not a refused login is waiting for the night.

Exit codes: 0 fine; 1 bad settings or arguments; 2 needs attention (see `attention` in the output and the audit); 3 stopped by `STOP`; 4 another run holds the lock.

## Status file (for the daily health check)

`run --status-dir <folder>` writes `last_run_status.json` into that folder after every run, however the run ended: fine, needing attention, stopped, locked out, failed, or an unexpected error (that one is first recorded in the audit as `run_failed` with reason `unexpected_error` and a `run_end`, so the statuses of the next 24 hours count it, then raised as before; its text is never written). The scheduled task passes a Drive-synced folder, so the daily health check on the server PC can read it. The file is written in place through the same writer as the result files, never by a rename. Schema `xb.ap_poster.status.v1`; the shared example is [tests/fixtures/ap_poster_status.fake.fixture](../tests/fixtures/ap_poster_status.fake.fixture). It holds closed keys, codes and counts only: never a row id, supplier, creditor, invoice number, amount or path.

| Key | Meaning |
| --- | --- |
| `schema`, `finished_at` | the schema, and when the run ended (SGT, `+08:00`) |
| `book_live`, `dry_run` | whether the settings name the live book; the settings' `dry_run` |
| `exit`, `result` | the run's exit code, and `ok` (0), `attention` (2), `stopped` (3, the `STOP` file), `locked` (4, another run holds the lock) or `failed` (the run failed: `run_failed`, an unreadable audit, or an unexpected error, exit 1) |
| `attention` | every code below, each with how many runs of the 24 hours up to `finished_at` raised it (this run included; from the audit's `run_end` lines, plus `run_failed` for a run that failed), so a problem at 10:00 still shows at the next morning's health check after many clean runs: `ac2_login_refused`, `run_failed`, `readback_mismatch`, `undo_readback_mismatch`, `posted_after_bridge_error`, `more_than_one_pi_with_marker`, `post_recovered_after_crash`, `cancel_recovered_after_crash`, `bridge_no_answer`, `bridge_timeout`, `bridge_output_unreadable`, `post_unconfirmed`, `autocount_build_not_qualified`, `undo_failed`, `undo_pi_not_ours`, `undo_waiting_dry_run`, and `unknown` for any other code (a bridge error code, an unreadable queue file); the audit's `run_end` line has the codes themselves |
| `login_hold` | null, or `since` (the date of the refused login that set it) and `night_failures` (refusals at the night retry since then) |
| `rows` | `held_auto` (held by a check, tried again by itself), `held_new_tick` (not posted: waits for a new tick, or for accounts to key a stock bill by hand), `waiting_login` (held by a refused login until the night retry), `posted_24h` (PIs posted in the last 24 hours), `dry_run` (dry-run answers) |

`rows` and `login_hold` are both null when the run could not read its audit (`locked`, or `failed` before reading it), so a null `login_hold` means "no hold" only when `rows` is not null. `attention` then holds this run's own codes only (a `failed` run always counts `run_failed`).

The status file never changes the run: the run goes first, and the poster then writes one line to stderr, `{"ap_poster_status": "written"}`, or instead of `written`: `status_dir_invalid` (the folder is not an existing full path, or it is the state or queue folder or inside one), `write_failed` or `internal_error`. A run with bad settings (exit 1) writes no status file; the health check then sees the file grow old. `--status-dir` goes with `run` only (`status_dir_run_only` otherwise).

## Scheduled task

[scripts/install_autocount_ap_poster_task.ps1](../scripts/install_autocount_ap_poster_task.ps1) registers `\XB\XB-APPoster`: `python autocount-ap-poster\xb_ap_poster.py run --settings <live settings> --status-dir <status folder>` from a pinned clone.

- **When:** one trigger, a one-time start at 00:05 that repeats every 15 minutes with no end: runs start at :05, :20, :35 and :50, away from member sync (:00, :15, :30, :45) and member tags (:11). The 00:05 run is the night login retry. `-OffsetMinutes` moves the 5 (1 to 14, never 11).
- **How:** IgnoreNew (a start is skipped while a run is still going), a 10-minute limit, LeastPrivilege, LogonType Password as the Windows account that holds the `AUTOPOST` and SQL reader credential entries (hold 5).
- **Dry run by default:** without `-Register` it checks everything and prints the exact task XML; it reads nothing from Task Scheduler. It checks the settings with the task's own `python.exe` (`check-config`), refuses the live book with `dry_run` false (posting is switched on later, in the settings), refuses a status folder that is the state or queue folder or inside one, and refuses a name other than `XB-APPoster` or `XB-APPoster-<word>` (for example `XB-APPoster-Test` for the test book). `-Register` also needs a pinned clone, refuses a task that already exists, and asks for the account's Windows password (straight to Task Scheduler).
- **Upgrades:** a new pinned clone, then [scripts/xb_repoint_task_clone.ps1](../scripts/xb_repoint_task_clone.ps1) re-points the task (dry run first; `-Apply` with the owner's OK). The settings and state folders stay where they are.
- **Off switch:** `Disable-ScheduledTask -TaskPath \XB\ -TaskName XB-APPoster`. For an instant stop, the `STOP` file.

## Failure and recovery

- **A run fails** (SQL down, credential missing): exit 2, `run_failed` in the audit, nothing half-done. Fix the cause; the next run carries on. An unexpected error (a bug) exits 1 with Python's error after the same `run_failed` (reason `unexpected_error`).
- **AutoCount refuses the login** (`ac2_login_refused`; no free licence seat, or a wrong password or an inactive `AUTOPOST`, which AutoCount answers alike). Nothing reaches AutoCount before the login, so nothing is half-done.
  - The run stops calling AutoCount: the approval that met the refusal and every approval behind it are `HELD` `ac2_login_refused` with `retry: "auto"`, and undos wait. Exit 2.
  - A login hold is set (`login_refused` in the audit). While it is set, a run by day makes no login and adds no audit line per row; an approval ticked meanwhile waits for the night too.
  - The night retry: the first run that starts between 00:00 and 00:59 SGT (normally 00:05) logs `night_try` and runs normally. A login that works logs `login_ok` and clears the hold, and the held rows post by themselves with no new tick. A refusal there counts one night failure (`status` shows `night_failures`), and no other run that night tries again.
  - A run with nothing for AutoCount to do clears the hold (`login_hold_cleared`, `no_work`). A dry run never logs in and leaves the hold as it is.
  - A refusal that keeps coming back at night means AutoCount clients left open overnight, the licence count, or the `AUTOPOST` user or its stored password: check those, then wait for the next night. `session-smoke` run by hand proves the login works now, but it does not clear the hold: the rows still wait for the night retry.
- **The SQL identity is refused** (`sql_identity_sa_refused`, `sql_identity_privileged`, `sql_identity_login_mismatch`, `sql_book_identity_mismatch`, `sql_identity_unreadable`): every command that reads SQL stops before any other query. Point `sql.identity` at the read-only login, or, while the reads still use the Windows login, set `allow_privileged_identity` true. `sql_credential_missing` or `sql_credential_unreadable`: store the `credential_target` entry for the Windows account the task runs as.
- **The server dies mid-post:** the audit holds a `post_intent` with the whole plan of the post (lines, quantities, prices, a stock bill's figures), so a post found after a crash gets the same full read-back as any other. The audit therefore holds prices: leave the field `plan` out when you copy its lines anywhere. `readback_plan_missing` means the plan of a post from an older version was not stored: check that PI by hand. The next run after the intent's deadline (bridge timeout + 60 s) looks for the marker by SQL: found = recorded as posted (and flagged for a check), not found = released and posted again normally.
- **The server dies during an undo:** the audit's `cancel_intent` holds the counters of the source lines from just before the cancel. The next run after the deadline looks at the PI: cancelled = recorded, with the same check of the counters as any other undo (`undo_readback_mismatch` when they did not come back); not cancelled = tried again. `undo_readback_unreadable`: the counters could not be compared, for example because an older version wrote the `cancel_intent`. Look at the source lines by hand.
- **An approved file cannot be read** (cut short while Drive still writes it, for example): what is on record for the row stays, answer and reason included, and the same tick with other content is still refused. The first such run writes `approval_unreadable` in the audit and raises no alert. From the second run in a row it raises one (exit 2, counted under `unknown`) until the file reads again or is gone from the folder. A row without any answer yet follows the same rule: no answer in the first run, and from the second run in a row the alert and `HELD` with the file's code. So does a bill whose post was released because the server died mid-post. **The file is then gone from `approved/`:** the bill stays named and held, without a further alert from the poster, also after a restart (the state is the `approval_unreadable` line in the audit). Only a file that reads again ends it: the approval, or, for a stock bill, the approval taken back. **Which bill it is:** `status` shows `approved_file_unreadable` on it (on a posted bill too, whose answer does not change), and its result file has the same key, also when the bill has an earlier answer because it was refused and ticked again. A stock bill then says `HELD` ("the poster cannot read the file of this approval"). On a consignment row Sync writes the same and sends `AP_APPROVED_FILE_UNREADABLE` once. Look at Google Drive on the server: does the file open there? Once it reads, the same tick posts; no new tick is needed.
- **A person bills the same goods while the poster works:** the source lines are read once to judge and plan, and looked at once more right before the post. If a counter moved in between, nothing is posted (`post_deferred`, `source_line_moved` in the audit), and the next run judges the row afresh. A person who saves during the post itself, unless AutoCount refuses one of the two, gives `readback_mismatch_pc_transfered_qty` (stock bills: `readback_mismatch_receipt_transfered_qty`): the goods may be billed twice, so accounts compare the two PIs.
- **`readback_mismatch_unreadable`:** the PI was made, but a value in it could not be read back (an empty quantity, for example). Check that PI by hand.
- **`audit.jsonl` ends with a partial line** (power cut during a write): the poster stops with `audit_tail_invalid`. Move the file aside, keep it, remove the partial last line in a copy, put the copy back, run again.
- **An AutoCount update:** the pins no longer match, every write stops with `autocount_build_not_qualified` (exit 2). Rerun `probe` and the test-book proof, then update the pins. The rows held meanwhile carry `retry: "new_tick"` and are not retried by themselves: once the pins are updated, ask accounts to clear Approve on each of them and tick it again (the Sheet note says the same).
- **Drop a row for good** (for example an invoice re-keyed by hand after an undo): with no run going (no `poster.lock`), delete `approved/<row_id>.json` and any `undo/<row_id>.json` from the queue folder, then delete the row from the `AP approvals` Sheet. The `pending/` and `results/` files may stay: the sync reads them only for rows in the Sheet. The ledger keeps the row's history, and the poster rewrites its last `results/<row_id>.json` if that file is missing, which is harmless.
  - **A stock bill** (`sb-....json`) is dropped with a tick in `set_aside`; its row and its files stay. If its files must go: first untick `approve` in the tab `Stock bills` and wait for `WITHDRAWN` ([which rows keep their word](../docs/stock_bills.md#a-tick-that-is-used-up)), and leave the row: a deleted one comes back while its bill is in Drive.
- **Stop everything now:** create `STOP` in the state folder. Delete it to resume.
- **Old claim files in `claims/`** (`fence-<32 hex>.claim`, zero bytes): one is left by every post or cancel that reached `Save` or `CancelDocument`, made or refused. They are harmless: every post or cancel uses a new random fence, and a claim blocks only a second call for its own fence. They may be removed only when no run is going (no `poster.lock`) and the audit has no open `post_intent` or `cancel_intent` (each is followed by its outcome line); keep the audit itself.

## Bridge

The login, the DLL pins, the fence and deadline gate and the error codes are in `ac2_bridge_common.ps1`, which the [item probe](../docs/autocount2-automation/item_create_runbook.md)'s bridge loads too: a change there needs both test suites.

[ac2_ap_poster_bridge.ps1](ac2_ap_poster_bridge.ps1) is the only code that calls the AutoCount SDK, one operation per process (`probe`, `post`, `cancel`, `smoke`, `preview`). It logs in through the reviewed member-gateway adapter (`scripts/ac2_member_gateway_autocount_adapter.ps1`, unchanged). Calls into the SDK are matched by parameter name, and an overload is called only when its parameters take exactly the values the bridge supplies (an unknown or missing parameter, or a supplied value left unused, rules it out). On AutoCount 2.2.29.41 this picks:
- `PartialTransfer(TransferFrom.PurchaseConsignment, PC document number, item code, PC line UOM, quantity, FOC 0, PC line key)`, or `TransferFrom.GoodsReceiveNote` with the receipt's number and line key for a stock bill;
- `AddDetail()` for a stock bill's freight or other charge;
- `CancelDocument(document key, user)`, or else `Edit(document key)` then the document's own `CancelDocument(user)` and `Save()`.

`probe` reports the exact overload each call resolved to (`resolved`). The PI has no public `RefNo2` property, so the marker is written to and read from the `RefNo2` column of the PI's master row (`DataTableMaster`). Before `Save`, the bridge checks the transferred rows are exactly the plan, in order: row N answers plan line N and must come from the planned PC (`FromDocNo`, type `PG`) with the planned item, quantity and unit price, and there must be no extra row. It also checks the header kept the creditor, supplier invoice number and marker. AutoCount 2.2 never fills `FromDocDtlKey` on a transfer from a PC, before or after `Save` (VM proofs rounds 8 and 9), so an empty source key is allowed there; a key that is there must be the planned PC line. An empty cell elsewhere is a mismatch, and the answer names the field and plan line (or the row counts). After `Save`, SQL proves each PI line is tied to exactly its planned PC line. AutoCount keeps that link in `DocTransfer` (one row per transferred line: `FromDocType` `PG`, `FromDocKey`, `FromDocDtlKey`, then `ToDocType` `PI`, `ToDocKey`, `ToDocDtlKey`, `Qty`), not in `PIDTL`. The read-back runs every check and names each one that fails, once each, in the result's `reason` (comma-separated `readback_mismatch_*`):

- `creditor`, `supplier_invoice_no`, `marker`, `doc_date`: the PI head;
- `line_not_from_pc`: a PI line whose `FromDocType` is not `PG`;
- `line_link`: a PI line without exactly one `DocTransfer` row from a PC line for its own quantity, or a `DocTransfer` row for a line not on the PI;
- `lines`: the PI lines, each taken with its linked PC document and line, item and quantity, are not exactly the plan;
- `unit_price`: once the lines match, a price differs by more than 0.01;
- `tax_code`: a PI line's tax code is not its linked PC line's;
- `pc_transfered_qty`: a PC line's `TransferedQty` did not grow by exactly the planned quantity since just before the post.

After an undo, the PI's `DocTransfer` rows stay (AutoCount keeps them), so the read-back checks that each PC line's `TransferedQty` fell by exactly what those rows took (`undo_readback_pc_transfered_qty` otherwise). The live-PI quantity on a PC line (used by `pc_qty_not_enough`) is the sum of `DocTransfer` rows to PIs that are not cancelled.

For a stock bill the read-back checks more: see [Stock bills](#stock-bills).

A claim file is created right before `Save` or `CancelDocument`, so a repeated fence can never save twice. Vendor messages never leave the process: only fixed codes, the call that failed, the .NET exception type name and, for an AutoCount refusal, the fixed hint names its message matched. When an assembly would not load, the bridge also gives its name and version (or bare file name), the HRESULT, and the type of what stopped it.

**Loading AutoCount's assemblies.** `Accounting.exe` has binding redirects in its own config; `powershell.exe` has none. So the bridge registers one resolver, before login, for both `probe` and the session. It serves any version of a name the AutoCount folder holds from that folder.
- It is compiled C#, never a PowerShell scriptblock. A scriptblock handler needs PowerShell's own resources. Once AutoCount's login has set a UI culture other than PowerShell's neutral one, a load the folder cannot serve runs the scriptblock, its resource lookup fails to bind and runs it again, and the process dies of a stack overflow. The member sync hit the same failure and uses the same cure.
- On every resolve it first sets the thread's UI culture back to that neutral one, so the member adapter's handler, still registered during login, is safe too. It never re-enters on one thread, returns nothing at once for a name the folder does not hold, and never throws.
- A `CefSharp.*` name missing from the folder itself is looked for in the folder's `x64\` or `x86\` subfolder, whichever matches the bridge process's CPU type. CefSharp keeps its per-CPU assemblies there (`CefSharp.Core.Runtime`), and `Accounting.exe` picks one the same way at start-up. Nothing outside the AutoCount folder is ever loaded.
- The member adapter's own handler reads a variable of the function that registered it, so once that function has returned, a load that reaches it fails as a `FileLoadException`. The bridge removes that handler right after login.
- `probe` reports `dependencies`: every assembly the AutoCount assemblies reference is loaded the same way, and each one that will not load is listed (name, HRESULT, exception types). This is read only, with no login.

AutoCount's own SDK connects to SQL Server with its built-in admin login whichever AutoCount user logs in (as for the member tools). The poster never uses or changes that login; its own reads use the login `sql.identity` names, checked as above.

## Stock bills

A stock bill is a supplier's invoice for goods we received. The poster makes its Purchase Invoice from the lines of the goods receipts (GR to PI), so AutoCount knows those receipts are billed and stock does not move a second time. The stock bill check ([docs/stock_bills.md](../docs/stock_bills.md)) compares the bill with the receipts, accounts approve it, and the approved file names the exact receipt lines. The poster chooses nothing itself: it reads those lines again and posts only if they still give the bill's own totals.

**Today:** the poster can read these files, judge them and post them. The check writes them only while its setting `post_approved` is `on` ([the hand-over](../docs/stock_bills.md#handing-approved-bills-to-the-poster)). It is off, and no supplier is set up.

### Settings of a supplier (`stock_suppliers.<key>`)

`<key>` is the creditor code in small letters, as the check writes it: `400-s001` for `400-S001`.

| Key | Meaning |
| --- | --- |
| `mode` | `off` (default): every bill is held. `dry_run`: each bill is judged and the answer says what would happen. `post`: posted. The settings' `dry_run: true` stops everything, whatever the mode |
| `creditor_code` | full creditor code; must equal the one in the file, so a change in the Sheet alone can never open a new supplier |
| `from_date` | bills dated before it are held |
| `tax_treatment` | `none` (no GST), `added` (GST on top) or `included` (GST inside the prices); must equal the one in the file |
| `freight_item`, `other_charge_item` | the AutoCount item that carries freight or another charge. It must be active and **without stock control**: a stock item added to a PI moves stock. Left out: a bill with such a charge is held |
| `description` | PI description, default `Supplier invoice` |

### The approved file (`xb.ap_posting.approved.v3`)

Same folder, hash and rules as the consignment file, with these keys (fake values):

```json
{
  "schema": "xb.ap_posting.approved.v3",
  "kind": "stock_pi",
  "row_id": "sb-ex0000000001",
  "check_id": "<id of the check this approval belongs to>",
  "approved_at": "2027-01-09T09:00:00+08:00",
  "payload": {
    "supplier": "400-s001",
    "creditor_code": "400-S001",
    "invoice_no": "EX-70001",
    "invoice_date": "2027-01-05",
    "currency": "USD",
    "tax_treatment": "none",
    "item_match": "exact",
    "lines": [
      {"receipt_no": "GR-EX01", "receipt_key": 501, "line_key": 5011, "item_code": "ITEMS01", "uom": "UNIT", "qty": "4", "unit_price": "12.5"}
    ],
    "charges": [{"kind": "freight", "amount": "8.00"}],
    "goods_total": "50.00",
    "charges_total": "8.00",
    "tax_total": "0.00",
    "total": "58.00"
  },
  "payload_sha256": "<64 hex>"
}
```

- `lines`: what the bill bills of each receipt line, with the item, unit and price **AutoCount has on the receipt**. A bill line that is on no receipt carries null in the three receipt fields and is held.
- `item_match`: `exact` when the check matched the bill's own item codes, `style` when it could only match styles (no size or colour on the bill). A `style` bill posts only when it takes whole receipts.
- `charges[].kind`: `freight`, `other` or `discount` (held). At most 20 charges and 400 lines.
- `withdrawn: true` (optional): the tick or the check is gone. This approval never posts, also when the mark disappears again.

### What the PI gets

- Supplier invoice number and date of the bill, currency of the bill, **exchange rate of the receipt**, and the GST tick from the supplier's treatment. AutoCount's own defaults for the supplier are overwritten.
- One line per receipt line, transferred, with the receipt's price and tax code. One added line per charge, quantity 1.
- Before `Save` the bridge compares AutoCount's own currency, rate, GST tick, tax and total with the bill. Tax and total may be off by rounding: 0.05, or 5 in a currency without cents (JPY, KRW, VND). Without GST the tax must be exactly 0. Anything else stops before `Save` (`transfer_result_mismatch`).

### Why a stock bill is held

`by_hand`: accounts key this bill in AutoCount. `new_tick`: a person corrects something, then approves again. `auto`: posts by itself once fixed. With several reasons the strictest answer wins.

| Retry | Reason | Meaning |
| --- | --- | --- |
| `by_hand` | `bill_differs_from_receipt`, `bill_line_not_on_receipt` | the bill's goods are not what was received |
| `by_hand` | `part_of_receipt_not_exact` | a `style` bill for part of a receipt: which lines it means is a guess |
| `by_hand` | `totals_do_not_fit`, `gst_does_not_fit` | the bill's own figures do not add up, or its GST is not the receipt's |
| `by_hand` | `whole_bill_discount`, `credit_note` | not built |
| `by_hand` | `receipt_free_quantity`, `receipt_line_discount`, `receipt_too_precise`, `receipt_other_supplier` | the receipt holds something the poster does not transfer, or belongs to another supplier |
| `by_hand` | `receipt_already_billed` | another invoice took these goods, by AutoCount's counter or by its live invoices |
| `by_hand` | `supplier_invoice_no_used`, `supplier_invoice_no_used_by_cancelled` | the supplier's number is on an invoice already, in any spelling (`INV#70001` and `70001` are the same) |
| `by_hand` | `looks_like_another_invoice` | a live PI of the supplier has the same currency and total, dated within 60 days |
| `by_hand` | `marker_already_used` | this row has a live PI |
| `by_hand` | `currency_differs`, `currency_rate_invalid`, `currency_rates_differ` | the receipts have another currency, no believable rate, or different rates |
| `by_hand` | `invoice_no_too_long`, `invoice_no_unusable`, `too_many_lines` | over 30 characters, no letter or digit, over 400 lines |
| `new_tick` | `receipt_has_gst`, `receipt_tax_code_wrong`, `receipt_inclusive_wrong` | the receipt's GST does not fit the supplier, so the goods have the wrong cost. A person corrects the **receipt** first; the poster never does |
| `new_tick` | `receipt_changed`, `receipt_cancelled`, `receipt_line_gone`, `billed_more_than_received` | the receipt is not what it was at the check |
| `new_tick` | `creditor_not_the_suppliers`, `tax_treatment_not_the_suppliers` | the file and the settings disagree |
| `new_tick` | `approval_withdrawn` | the tick was taken away before the post |
| `new_tick` | `bill_cannot_be_judged` | a value on the receipt cannot be read, for example a text line without a quantity, or a line without a price |
| `auto` | `supplier_not_configured`, `stock_supplier_off`, `creditor_not_found`, `creditor_inactive`, `before_from_date`, `invoice_date_in_future` | as for consignment |
| `auto` | `charge_item_not_set`, `charge_item_not_usable` | no item is named for this charge, or it is missing, inactive or a stock item |

### Read-back and undo

After a post, besides the checks a consignment PI gets (with `line_not_from_receipt` and `receipt_transfered_qty` in place of the `pc` names), each of these has its own `readback_mismatch_*`: `currency`, `currency_rate`, `inclusive`, `tax`, `total`, `charges`, `stock_movement` (the PI moved stock) and `ap_invoice` (not exactly one live A/P invoice with the PI's currency, rate and total). A `POSTED` row with reason `rounding_difference` is fine: the total is within the limit but not to the cent.

Undo cancels the PI and proves that each receipt line's counter came back (`undo_readback_receipt_transfered_qty` otherwise) and that the A/P invoice is cancelled too (`undo_readback_ap_invoice`). An undo that arrives before the bill is posted is refused; to stop such a bill, take the tick away. As for consignment, a cancelled PI keeps its supplier invoice number.

### Live steps

Each step has its own OK. The numbers are those of the plan.

**L1, test book `AED_TESTINGAPI` only** (owner's OK for test-book writes)
1. Back up the test book. Put a pinned clone of merged main beside the running one, with its own settings file, state folder and queue folder.
2. In AutoCount's test book give `AUTOPOST` the right `INV_PURCHASE_PI_XFER_GR` and add it to `ac2.expected_rights` in the test settings.
3. Run `check-config`, `check-schema`, `check-rights --user AUTOPOST`, then `probe`.
4. *Proof:* all answer ok; `probe` shows `supported` and `stock.supported` true.
5. *Undo:* take the right away, restore the backup, delete the test clone and folders.

**L2, the proof in the test book** (same OK): approved files are made by hand, one bill at a time, each first with `transfer-preview`.

| Try | Expected |
| --- | --- |
| **First of all:** a new receipt without a tax code, `none`, `transfer-preview` only. No such receipt exists in the live book (every line has `TX`), so how AutoCount stores "no code" is not known | the receipt line's `TaxCode` is empty (NULL or an empty text) and its tax 0; the preview shows `problem` null, tax 0 and the bill's total, for the receipt lines and the freight line. Anything else is held (`receipt_has_gst`, or `check_field` `TaxCode`): stop there and report what AutoCount stored |
| A bill staff keyed, repeated under a test number after cancelling theirs (USD, EUR, and the longest JPY one) | head, lines, tax, total and A/P invoice equal theirs; note how long the longest takes |
| A receipt without GST, `none`; a local bill, `added`; one `included` | tax and total are the bill's |
| Freight | an extra line on the account that accounts expect, no stock movement |
| 4 of 10, then the other 6, then once more | receipt counters 4, then 10; the third is `receipt_already_billed` |
| More than was received (T9): first with an approved file; then by hand, a person pulls the same receipt line into a second PI for more than is left | ours: `billed_more_than_received`. **Write down what AutoCount itself does: refuse, ask, or save.** If it saves, only the alert after the post protects against a person who bills in the same minute |
| GST taken out of a saved receipt (T12): a receipt with `TX` for a `none` supplier, then a person clears the tax on that receipt and approves again | first `receipt_has_gst`. **Write down whether AutoCount allows the change, and whether the stock cost follows.** If not, overseas bills can only post from receipts made without GST |
| A person keys the receipt first | held |
| The program stopped right before and right after `Save` | one PI in the end, with a full read-back |
| Undo | counters back, A/P invoice cancelled; can a person change the number on the cancelled PI? |
| The program stopped right after the cancel of an undo | the first run after the deadline (bridge timeout + 60 s) says `CANCELLED`: counters back, and no `undo_readback_*`. That run ends with exit 2, `cancel_recovered_after_crash` |

- *Proof:* every try as expected, no `readback_mismatch_*`, and stock balances, orders and receipts otherwise the same before and after.
- *Undo:* undo files for the test PIs, or restore the backup.

**Which part first:** the poster (L4), then the workflows: Sync ([step 4.1](../docs/ap_approvals.md)) and the stock bill check (L5). The workflows show an unreadable file only when the poster names it (`approved_file_unreadable`). Any mix is safe, because no part posts differently: an older poster names nothing, so the rows say what they said before; an older stock bill check ignores the key; an older Sync sends `AP_RESULT_KEY_MISMATCH` for such a row until it is updated.

**L4, live server, dry run** (owner's OK: it adds a right on the live book). L3, L5, L6 and L7 are in the runbook of the check ([live steps of the hand-over](../docs/stock_bills.md#live-steps-of-the-hand-over)).
1. Note `counts`. Re-point the task to the new pinned clone ([Scheduled task](#scheduled-task), Upgrades).
2. In one go: add the first suppliers with `mode` `dry_run`; give `AUTOPOST` the right `INV_PURCHASE_PI_XFER_GR` in the live book; add it to `ac2.expected_rights`.
3. Run `check-config`, `check-schema`, `check-rights --user AUTOPOST`, `probe`, `session-smoke`.
4. *Proof:* all ok, `probe` shows `stock.supported` true (it also answers ok when only consignment is supported), the next run's `last_run_status.json` is `ok`, `counts` has not moved because of the poster, and an approved stock bill gets `DRY_RUN`.
5. *Undo:* point the task back to the old clone, put the old settings back, take the right away.

Posting a first real bill is a later step with its own OK, one supplier at a time. The `STOP` file and undo work as for consignment.

## Switch-on holds (each needs its own owner step)

1. **Test-book proof passed** on `AED_TESTINGAPI`: PC to PI partial transfer, read-back by SELECT, cancel (and whether the PC quantities come back), AutoCount's duplicate refusal, a dry run that writes nothing.
2. **AutoCount licence:** the owner accepted the seat risk on 15 Dec 2026, and the dealer is not asked. `AUTOPOST` takes its own seat for a few seconds per post or cancel (one login each). A refused login waits for the night retry (Failure and recovery). The poster never reuses an `ADMINS` login.
3. **Invoice approval workflow** (built separately) merged and set up, writing this file contract. On the server:
   - the Google account that Drive for desktop uses there can see `AP Bills to AutoCount` in the company shared drive (the approvals Sheet, the `AP posting queue` folder and the status folder `ap_poster_status` sit there);
   - the live settings' `queue_root` is `<automation folder in the company shared drive>\AP Bills to AutoCount\AP posting queue`, not an old My Drive path;
   - `check-config` with the live settings answers `ok` (a `queue_root_missing` answer means a wrong path or a folder the server's Drive account cannot see);
   - the live `AP Approvals - Sync Ticks And Results`, `AP Approvals - Daily Notices` and `XB Accounts Notice Email` run the merged exports ([docs/ap_approvals.md](../docs/ap_approvals.md), Live steps 4.1, read back again at step 5). The copies imported on 10 Dec 2026 run older code, which tells staff that a refused approval (`retry: "new_tick"`) is tried again by itself.
4. **Brimag goes live on tax code `NR`** (the accountant's answer, 10 Dec 2026): the live settings carry `suppliers.brimag.tax_code` `NR`, and Brimag's live PC lines carry `NR` (otherwise every row holds with `pc_tax_code_mismatch`). The accountant still confirms the creditor terms. The test proof runs on `TX`, the test PC's tax code.
5. **Live user:** done 15 Dec 2026. `AUTOPOST` is in its own group only (not `ADMINS`), with the 11 rights the test-book proof needed; `check-rights` and `session-smoke` answered ok. Its credential entry is stored for the Windows account that will run the scheduled task, so the task at hold 6 runs as that account (another account would need the entry stored again).
   - The rights are what the test-book proof used (the test book had a broad PI set for the proof); the live settings' `ac2.expected_rights` hold that list, and `check-rights` proves the live user holds exactly it.
6. **Scheduled task** installed on the server from a pinned clone (Scheduled task, above), writing the status file into a Drive-synced folder, and the daily health check's `ap_poster` job reading it, so a run failure or a refused night retry reaches the 07:30 health email and from there the ops alert email. The health job is live since 16 Dec 2026.
7. Owner phrase **"OK AP posting on Brimag"**: settings `book` live, `live_ok` true, `dry_run` false, Brimag `enabled` true, `from_date` 2027-01-01.

## Switch-on, in order

Each step with an owner phrase or a VM change needs the owner's OK at that time. [docs/ap_approvals.md](../docs/ap_approvals.md) live steps 4 and 5 are the approval side of steps 2 and 6 here.

1. **Code merged:** the refused-login hold and night retry, the approval page wording, this status file and installer, and the health job `ap_poster`. The backup restore test has passed (planned separately).
2. **"OK AP approvals on"** ([docs/ap_approvals.md](../docs/ap_approvals.md) live step 4, including 4.1: the live Sync, Daily Notices and notice email updated from the merged exports, so the held-by-login wording is live).
3. **On the server:** a pinned clone of merged main, and the live settings:
   - `book` `AED_XBOUNDARIES`, `live_ok` true, **`dry_run` true**;
   - `ac2.credential_target` `XB-AC2-APPoster`, `ac2.assembly_pins` from `probe`, `ac2.expected_rights` the 11 rights (hold 5);
   - `sql.identity` the read-only login `xb_ac2_readonly` (`sql_login`, its Credential Manager entry);
   - Brimag `tax_code` `NR`, `enabled` false; `from_date` 2027-01-01; `run_budget_seconds` 240.

   Then, with that settings file: `check-config` (the server sees the queue folders), `check-schema`, `check-rights --user AUTOPOST`, `probe` (pins), `session-smoke` (one login) and `counts` (note the numbers).
4. **Install the task** (hold 6) with `-StatusDir` the Drive-synced status folder: the installer's dry run, then `-Register`, then one `Start-ScheduledTask` and a look at `last_run_status.json` (`result` `ok`, `dry_run` true). This is a **dry-run soak on the live book**: the poster never logs in, and each real approval gets a `DRY_RUN` row saying it would post or hold. Before any write it proves on the live book the creditor mapping, the `NR` tax code on the live PC lines (else `pc_tax_code_mismatch`, hold 4) and the PC quantities and prices. Wanted before step 6: at least one Brimag row `would: post`, and `counts` unchanged.
5. **Server PC health settings:** add the `ap_poster` status folder and its `expected` block to the health settings **in the same step as** deploying the health checker that knows the job. The checker wants exact key sets: a checker without the keys in its settings stops at `settings_keys`, and the 07:30 run then fails into the 08:15 dead-man email. Then switch the job on and read back one health run.
6. **"OK AP posting on Brimag"** (hold 7) together with **"OK AP approvals go-live"** (ap_approvals live step 5): in the settings `dry_run` false and Brimag `enabled` true (no reinstall: the task reads the settings on every run). Watch the first post: `counts` +1, result `POSTED`, no `readback_mismatch_*`, `last_run_status.json` `result` `ok`; accounts open the PI in AutoCount and confirm it.
7. **Rollback, any time:** create `STOP` in the state folder (instant), or set `dry_run` true; disable the task; undo posted rows from the Sheet. Approvals already in the queue wait; nothing is lost.

Notes for go-live:
- **Invoices dated before `from_date`** (2027-01-01) are held `before_from_date` for good: with a December go-live, Brimag invoices dated December 2026 are keyed by hand. Tell accounts.
- **Seat release is not proven at seat level.** Member sync has logged in through the SDK about 100 times a day for weeks with no licence lockout reported, so a finished SDK process most likely frees its seat (an inference, not a proof). `AUTOPOST` is its own user and takes its own seat for a few seconds per post. The night retry and its health alert are the backstop; if it fires, the likely causes are AutoCount left open overnight on a PC, or the licence count.

## Tests

- `python -m unittest tests.test_autocount_ap_poster` (any OS): decision matrix, guards, crash recovery, undo, the refused-login hold and night retry (a table of every hold state, run time and answer), the run budget, the SQL identity check, settings, file contract, and the status file (closed keys, no row data, every run outcome, a folder that cannot be used never changing the run). Stock bills: one case per hold with its retry answer, every read-back alert with and without a crash (posts and undos), an approved file that cannot be read for a run or for good, also the very first one, the SELECT texts on made-up tables, and who may do what in which state (every cell of the table once).
- `python -m unittest tests.test_autocount_ap_poster_installer_ps` (Windows PowerShell 5.1): the task installer's dry run only (the trigger, limits and account settings in the printed XML, the offset and name rules, the live book refused with `dry_run` false, the status folder rules), and proof that the dry run never loads Task Scheduler's module. Nothing is ever registered.
- `python -m unittest tests.test_autocount_ap_poster_bridge_ps` (Windows PowerShell 5.1): the bridge with compiled stand-in SDK classes, including the real session path (login through the member adapter, pins, book check, post, the read-only session smoke and the transfer preview, and a refused login that stops at `Bridge.Login` before any claim) against a stand-in AutoCount folder whose assemblies need a version redirect.
- CI: `.github/workflows/autocount-ap-poster-tests.yml`.
