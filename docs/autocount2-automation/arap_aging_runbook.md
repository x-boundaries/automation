# AC2 AR/AP aging export (latest snapshot only) runbook

Issue: #321 (slice A1, offline build). Script: `scripts/autocount_arap_aging.py`. Settings example:
`config/autocount_arap_aging.example.json`. Owner-run live check:
`sql/autocount2/arap_aging_live_check.readonly.template.sql`. Tests:
`tests/test_autocount_arap_aging.py`. Fake feed for the tracker build (B1):
`tests/fixtures/arap_dashboard_feed.fake.fixture` (JSON content; the repo allows no `*.json` file
under `tests/`).

**Status (24 Dec 2026):** live. The hourly task `\XB\AC2 ARAP Aging` runs on the AC2 server from the
pinned clone `automation-arap-a67f552` and writes to `Finance/AC2 ARAP Aging (latest)` in the company
shared drive `Automation Source Data` (moved there from the owner's My Drive on 23 Dec 2026).

- **On:** the export (checked against AutoCount's own aging reports on 18 Nov 2026), the error emails,
  the tracker files, and since 18 Dec 2026 the weekly summary and the daily AP due reminder.
- **Who gets the two accounts emails:** only the owner's mailbox for now. Real recipients wait for the
  AR clean-up and the owner's OK.
- **Built, not switched on:** the two lists for AP approvals (`ap_lists.enabled`) and the purchase documents file
  (`purchase_documents.enabled`).
- **"Built offline", "off by default" and "ships inactive" below** describe the code and the exports in
  this repository, not the server. The live steps stay as the record.

## What it does

Once an hour (at minute `schedule.run_minute`, default 30) the job reads AutoCount 2's debtor (AR)
and creditor (AP) documents, their knock-offs and the debtor/creditor masters **read-only**, and
replaces one "latest" set of files. Only the latest picture is kept: no hourly folders, no daily
files, no history and no retention or prune settings (owner, 17 Nov 2026: "extract and replace
every hr").

- **Extract everything.** Every open document is exported with its document date, due date, type,
  currency, document and local amounts, and both aging bases. Filters (post-dated, zero balance,
  online-shop customer, start dates) are flags or tracker-page settings, never export filters.
- **Start dates live in the tracker page**, not here (owner, 17 Nov 2026: "actually make it a page
  thing. we just take in all info for exporter to make it robust"). Every total in the feed covers
  every open item; the page computes its own in-scope totals from the item rows.
- AutoCount is never written. The job only reads, checks and copies files.

## Read path and safety

- Fixed `SELECT` texts only, no parameters, no comments, no `;`. Their SHA-256 hashes are in the
  manifest (`source.queries_sha256`) and pinned in the tests, so any change is reviewed.
- One connection per attempt, `READ COMMITTED`, `SET LOCK_TIMEOUT` (`read.lock_timeout_ms`), query
  timeout (`read.query_timeout_seconds`), no `NOLOCK`.
- The identity is checked on every connection before any business query (the stock exporter's
  `check_identity`): the `sa` login is always refused; sysadmin or db_owner only with
  `identity.allow_privileged_identity: true`; `DB_NAME()` must equal `source.expected_database`; the
  `AUTOCOUNT_EXPECTED_SQL_*` environment values must match.
- **Stable read.** All reads sit inside one `dbo.ChangeCount` window over `ARInvoice`, `ARDN`,
  `ARCN`, `ARPayment`, `ARDeposit`, `ARRefund`, `ARAPContra`, `APInvoice`, `APDN`, `APCN`,
  `APPayment`, `APDeposit`, `APRefund`, `Debtor`, `Creditor`. If any of those counter rows is missing
  or doubled, the business reads run twice and must give the same row counts and per-column control
  sums (`read_mode: double_read` in the manifest). Otherwise the run retries up to
  `read.max_attempts`, then fails `unstable_snapshot`.

### Sources (from the VM read-only check, 17 Nov 2026)

| Kind | AR | AP | Open when | Amounts |
| --- | --- | --- | --- | --- |
| Invoice | `ARInvoice` (IV) | `APInvoice` (PI) | stored `Outstanding` <> 0 | `NetTotal`, `PaymentAmt`, `Outstanding`; local `LocalNetTotal - LocalPaymentAmt` |
| Debit note (guess, off) | `ARDN` (DN) | `APDN` (SD) | same as invoice | same as invoice |
| Credit note | `ARCN` (CN) | `APCN` (SC) | `NetTotal - KnockOffAmt - RefundAmt` <> 0 | negative; local = unapplied x `CurrencyRate` |
| Payment | `ARPayment` (PM) | `APPayment` (PV) | `PaymentAmt - KnockOffAmt - RefundAmt` <> 0 | negative; local = `LocalUnappliedAmount` |
| Deposit (guess, off) | `ARDeposit` (DP) | `APDeposit` (DP) | stored `Outstanding` <> 0 | negative; local = outstanding x `ToHomeRate` |

Cancelled documents (`Cancelled = 'T'`) are excluded. A flag column holding anything other than
`T` or `F` fails the run (`source_error`).

**Outstanding check (fails closed).** For every non-cancelled invoice (and debit note, when on),
stored `Outstanding` must equal `NetTotal` minus the knock-offs from non-cancelled payments
(`Amount + DiscountAmt`), credit notes and contras. A difference, or a knock-off line pointing at a
document that does not exist, fails the run `outstanding_mismatch` (counts only). The last knock-off
date is the latest paying document's date (AutoCount has no knock-off date column; the VM check found
`GainLossDate` equal to it on every row). Whether `DiscountAmt` reduces the invoice is proven at V3
(the book has no discounts today).

**Unapplied credits.** Unapplied payments, credit notes and deposits are their own rows with
negative amounts (`unapplied: true`, buckets `unapplied`). They are never netted against invoices.

**Guess sources.** Columns the VM check could only guess sit behind `guess_sources.*`, all off by
default: `ar_debit_notes`, `ap_debit_notes`, `ar_deposits`, `ap_deposits`, `payment_home_rate`
(`ToHomeRate` as the payment's `currency_rate`) and `payment_handover_date` (`HandOverDate` as
`cheque_date`). An open row of a source that is off is counted (`guess_rows_skipped`) and warned
about, never exported. Turn one on only after the V3 compare shows it matches the menu.

**Knock-off target types (`knockoff_target_types`).** Each knock-off line names the type of the
document it pays (`KnockOffDocType`). Only `RI` -> AR invoice is proven (the only code in the book).
Any other code fails the run `unknown_knockoff_target` until it is mapped, for example when the
first AP payment or AR debit note is knocked off. Fix: run step 2 of the live-check SQL, confirm
which document type the new code points at, add it (for example `"ap": {"<code>": "PI"}`), then
re-run V1 and V2.

### `ap_payments_recorded`

AutoCount holds supplier invoices only today (no AP payments, credit notes or knock-offs), so every
AP invoice reads unpaid. The feed and the manifest carry `ap_payments_recorded`:

- `false` while the book has no non-cancelled AP payment and no AP knock-off line;
- **turns `true` on the first run that sees a non-cancelled `APPayment` row or any AP knock-off
  line** (`APPaymentKnockOff`, `APCNKnockOff` or `APContraKnockOff`).

When it turns `true`: check the AP knock-off codes (`knockoff_target_types.ap`), then run a V3 compare
of the creditor side before relying on AP figures. The tracker shows a banner while it is `false`.

**In plain words: what happens when staff start keying supplier payments.**

- The first supplier payment that is knocked off against an invoice in AutoCount **stops the whole
  export, AR included**. Every run then fails `unknown_knockoff_target`, publishes nothing, and the
  AR/AP page keeps showing the last good hour (it goes stale).
- It stays stopped until a short VM step, **with the owner's OK**, maps the one new knock-off code
  in `knockoff_target_types.ap`:
  1. VM Claude runs step 2 of the live-check SQL (read-only) and sees which code the new AP
     knock-off lines use.
  2. VM Claude adds that code to the VM's local settings.
  3. VM Claude reruns V1 and V2.
- Because the run that first sees an AP knock-off publishes nothing, **`ap_payments_recorded` is
  published `true` only after that mapping**.
- A supplier payment keyed without a knock-off does not stop the export. It shows as an unapplied
  AP credit and turns `ap_payments_recorded` true on the next run.

## Settings

Copy the example to `config/autocount_arap_aging.local.json` on the VM (gitignored, never committed).
Unknown keys, bad values, a missing `source.expected_database`, or `schedule.frequency` other than
`hourly` fail validation before any read.

| Setting | Default | Meaning |
| --- | --- | --- |
| `schedule.run_minute` | `30` | Minute past each hour (clear of the stock export at :00). |
| `stale_after_minutes` | `70` | `--check-latest` and the feed's stale badge. |
| `source.*`, `identity.*`, `read.*` | as stock | Same meaning and checks as the stock exporter. |
| `output.archive_root` | required | Local folder on the VM (latest set, status, lock). |
| `output.delivery_root` | `null` | Drive for desktop folder; `null` until A2. |
| `aging.boundaries` | `[0,30,60,90,120]` | Bucket edges in days, both bases; labels `current`, `1-30` ... `over_120`. |
| `parties.online_shop_debtor_codes` | `[]` | Debtor codes flagged `online_shop` (real codes only in the VM file). |
| `knockoff_target_types` | `{"ar": {"RI": "IV"}, "ap": {}}` | See above. |
| `guess_sources.*` | all `false` | See above. |
| `reconciled_on` | `null` | Date the last V3 compare passed; the tracker shows "not yet proven" while null. |
| `alert.*` | off | Error alerts (A3): same keys, defaults and checks as the stock export's `alert` block. See "A3: error alerts". |
| `tracker.*`, `summary.*` | off | Per-party tracker files and the weekly summary email. See "Tracker and weekly summary". |
| `ap_scope.*` | none | Which suppliers the emails name: a list of codes or `"all"`. See "Supplier scope". |
| `reminder.*` | off | The daily AP due reminder. See "AP due reminder". |
| `ap_lists.enabled` | `false` | The accounts and tax code lists of AP approvals. See "Lists for AP approvals". |
| `purchase_documents.enabled` | `false` | Orders, receipts and purchase invoices line by line, with prices. See "Purchase documents for the bill check". |

## Outputs (all replaced together, every successful run)

| File | One row per | Notes |
| --- | --- | --- |
| `ar_open_items_latest.csv`, `ap_open_items_latest.csv` | open document | `as_at_local, side, party_code, party_name, doc_type, doc_no, doc_date, due_date, terms, currency, currency_rate, original_doc, original_local, knocked_off_doc, knocked_off_local, outstanding_doc, outstanding_local, last_knockoff_date, unapplied, post_dated, cheque_date, days_past_due, days_since_doc, bucket_due, bucket_doc, agent, description, ref` |
| `ar_parties_latest.csv`, `ap_parties_latest.csv` | every debtor / creditor (active, inactive, zero balance) | master fields, `active`, `online_shop`, `outstanding`, `overdue`, `unapplied`, `due_<bucket>` and `doc_<bucket>` totals, `docs_open`, `oldest_open_doc_date`, `oldest_overdue_days`, `last_payment_date`, `last_payment_amount` |
| `arap_dashboard_feed.json.gz` | the run | schema `xb.ac2.arap_dashboard_feed` v1 (below) |
| `latest_manifest.json` | the run | status, counts, check counts, file hashes, query hashes, identity flags, warnings; moved last |
| `last_run_status.json` | every run, failed or not | status, failure class, message (counts only), delivery status, next run, `alert_status`, `tracker_status`, `summary_status`, `ap_lists_status`, `purchase_documents_status` |

With `tracker.enabled`, two more files sit beside the set (`ar_tracker_latest.csv`,
`ap_tracker_latest.csv`, archive and Drive) and `arap_tracker_state.json` in the archive root only.
They are written after the set and are not in the manifest; see "Tracker and weekly summary".
With `ap_lists.enabled`, `ac2_accounts_latest.csv` and `ac2_tax_codes_latest.csv` sit there too, also
outside the manifest; see "Lists for AP approvals". With `purchase_documents.enabled`,
`ac2_purchase_documents_latest.json.gz` does too; see "Purchase documents for the bill check".

- Amounts are local currency (SGD) unless named `_doc`; credits are negative. `days_past_due` is
  from the due date (document date when no due date); `days_since_doc` from the document date.
  Buckets cover invoices and debit notes; unapplied credits are their own figure, so on both bases
  `sum(buckets) + unapplied = outstanding`.
- `post_dated` is true for a payment dated after the run date (the book has no post-dated cheque
  flag; none exist today). It is a flag, not a filter.
- CSVs go through `safe_csv_row` (formula cells neutralised); amounts stay numeric. UTF-8 with BOM.

### Feed keys (`xb.ac2.arap_dashboard_feed` v1, pinned by the tests)

`schema, schema_version, job, run_id, as_at_local, generated_at, timezone, cadence_minutes,
next_run_local, stale_after_minutes, currency_local, aging{bases, boundaries, bucket_labels},
reconciled_on, ap_payments_recorded, ar, ap, health{status, failure_class, self_checks, counts}`

- `ar` / `ap`: `totals{outstanding, overdue, unapplied, by_bucket_due[], by_bucket_doc[],
  parties_open, docs_open}`, `parties[]{code, name, type, terms, currency, credit_limit,
  flags{active, online_shop}, outstanding, overdue, unapplied, by_bucket_due[], by_bucket_doc[],
  docs_open, oldest_open_doc_date, oldest_overdue_days, last_payment_date, last_payment_amount}`,
  `docs[]{side, party, type, doc_no, doc_date, due_date, currency, original_doc, outstanding_doc,
  outstanding, days_past_due, days_since_doc, bucket_due, bucket_doc, flags{post_dated, unapplied}}`.
- `ap.schedule{week_starts, overdue, this_week, next_week, later}`: each band `{total,
  parties[{code, amount}]}` from AP invoice due dates; weeks run Monday to Sunday, local time.
- Not in the feed: `history`, `closed_since_prev`, start dates.

### Publish rules

- Every file of the set is written to a temp name, re-read and hash-checked before any target is
  written (the stock exporter's `publish_verified_set`); the manifest is written last. The archive
  set is published first; only then the same set goes to `delivery_root`.
- Each target is written **in place** (opened for update, overwritten, cut to length, fsynced,
  re-read and hashed), never renamed over; a missing file is created. Google Drive for desktop
  keeps a renamed-over file as a stray `name (n)` copy in the My Drive root, which the old
  `os.replace` method left on every run (Dec 2026). A target that does not re-read to its
  hash gives `verify_failed`; there is no fallback to a rename. `last_run_status.json` is written
  the same way. See the stock runbook's
  [Drive delivery](stock_balance_hourly_runbook.md#outputs-and-folder-layout) for what a reader
  can see during a write.
- A failed run publishes nothing and leaves the previous set in place (labelled by its own
  `as_at_local`); `last_run_status.json` records the failure in both folders.
- The job never deletes anything in `delivery_root` (only its own temp files on a failed copy).
- Exit codes: `0` success (delivered or no delivery set), `1` failed run or failed delivery;
  `--check-latest`: `0` fresh, `2` stale, `3` missing or invalid.

### Self-checks (fail closed: nothing published, counts only)

`row_identity` (original - knocked off = outstanding, credits negative), `party_totals` (each
party's items add up to its totals, and parties to the side total), `buckets` (both bases),
`ap_schedule` (bands add up to the AP invoice total), `feed_matches_csv` (the rendered CSVs re-read
to the feed totals and counts, to the cent).

## Failure classes

| Class | Meaning | Action |
| --- | --- | --- |
| `config_invalid` / `timezone_unavailable` | settings rejected before any read | fix the local settings; V1 |
| `already_running` / `stale_lock` | another run holds `.ac2_arap.lock` | wait; if stale, check no run is active, then remove the lock |
| `identity_refused` / `credential_unavailable` | identity or database pin check failed | check the task account and settings |
| `lock_timeout` / `unstable_snapshot` | AutoCount busy or data changing on every attempt | next hour normally recovers |
| `source_error` | SQL error or unexpected column value | check the VM; rerun V2 |
| `outstanding_mismatch` | stored outstanding disagrees with knock-offs, or an orphan knock-off | VM Claude investigates read-only (live-check step 3) |
| `unknown_knockoff_target` | a knock-off code not in `knockoff_target_types` | map it (above) |
| `self_check_failed` | a self-check failed, or an item names a party missing from the master | report to the build gate with the counts |
| `latest_publish_failed` | the archive set could not be written | check disk space and folder rights |
| `internal_error` | unexpected error | report with the run id |

Delivery results (`delivery_status`): `not_configured`, `handed_to_drive_sync_folder`,
`verify_failed`, `copy_failed`, `skipped_failed_run`.

## Privacy

- The CSVs and the feed hold customer and supplier names, codes and amounts (confidential financial
  data). They live only in the VM archive folder and one Drive folder.
- **Drive folder (A2): `Finance/AC2 ARAP Aging (latest)` in the company shared drive (since 23 Dec
  2026).** Who can open it is the owner's decision; never "anyone with the link". The tracker (B1)
  reads it through the owner's own Drive connector and is owner-only.
- Console output, `latest_manifest.json` and `last_run_status.json` carry counts, hashes and flags
  only: no party names or codes, no document numbers, no amounts.
- Never sent to an API, never committed. Alerts (A3) carry closed codes only (failure
  class, delivery status, condition names and the `ap_payments_recorded` flag).
- **One exception, off by default:** the weekly summary email (`summary.enabled`) carries overdue
  customers' and due suppliers' codes, names and amounts to the operations inbox. Switching it on
  is the owner's decision (step W4 in "Tracker and weekly summary").

## Read identity

The same pairs as the stock task: `windows_integrated` with `schedule.logon_type: S4U` (the owner's
Windows account; set `identity.allow_privileged_identity: true` only if that account is sysadmin, as
for stock), or `sql_login` with `Password` and a Credential Manager target. `sa` is never allowed. A
SELECT-only login for both jobs is a later, shared change.

## VM proof steps (each with its own owner OK; VM Claude, read-only)

**V1 - settings check.** Copy the example to `config\autocount_arap_aging.local.json`, set
`source.server`, `source.expected_database` (`AED_XBOUNDARIES`), `output.archive_root` and the real
online-shop debtor code(s); keep `delivery_root: null`. Run:

```
python scripts\autocount_arap_aging.py --config config\autocount_arap_aging.local.json --dry-run-config
```

Pass: `"status": "valid"`, `run_minute` 30. Nothing is read from SQL.

**V2 - one manual run, local only.** With `delivery_root: null`, at a quiet time clear of :00 and
of 22:55-23:45 SGT:

```
python scripts\autocount_arap_aging.py --config config\autocount_arap_aging.local.json
```

Pass: exit 0, `read_mode` `change_count`, the six files plus `last_run_status.json` in the archive
root and nothing else, check counts zero, `ap_payments_recorded` false. Record counts, feed size
and run time in the private mailbox only. Then run `--check-latest` (expect 0).

**V3 - reconciliation with the menus.** Staff run the **Debtor Aging Report** and the
**Creditor Aging Report** with their usual options (as-at today, their aging format and basis,
currency option), and save them (Excel or PDF) privately on the VM. Run the live-check SQL once (V3 OK
covers it). VM Claude compares to the cent, on the matching basis (`due_*` or `doc_*` columns) and
filters (online-shop flag, zero balance, post-dated): per debtor and per creditor total outstanding
and each bucket, unapplied totals, plus 10 sample documents each side. The menu buckets are calendar
months by document date with credits netted in, not the export's 30-day columns: recompute them from
the item rows on the compare side (see "What happens next"). Private mailbox record only.
Pass: set `reconciled_on` to that date. One fix round; if it still does not match, write the r1
A1-b fallback note (AutoCount's own aging classes, nightly) for the Controller.

## A2: hourly task

Task `\XB\AC2 ARAP Aging`, registered by `scripts/install_autocount_arap_aging_task.ps1` (a copy of
the stock installer pattern). Not run by the build.

What the installer registers:

- One trigger: a one-time start at 00:00 + `schedule.run_minute` (default 30) that repeats every hour
  with no end. No daily trigger, so no minute is started twice.
- `MultipleInstances IgnoreNew`, 15 minute limit (the shared lock rules assume it), `RunLevel Limited`,
  start when available.
- The action runs `scripts\autocount_arap_aging.py --config <settings>` with the full `python.exe` path
  given, in the clone the installer sits in.
- The minute and the logon type come from the exporter's own `--dry-run-config`, run with that same
  `python.exe`: `windows_integrated` gives `S4U` (no stored password), `sql_login` gives `Password`
  (Windows password prompt). Any other pair, or invalid settings, is refused before anything is built.
- It refuses if a task with the same name is already in `\XB\` or in the Task Scheduler root. It never
  replaces, moves or removes a task.

**Schedule on the VM.** `\XB\XB-MemberSync` runs at :00/:15/:30/:45; the member core at
:07/:22/:37/:52; stock at :00; ARAP at :30.

The :30 overlap with MemberSync is fine: the two jobs hold separate locks, ARAP only reads (direct
SQL) and fails closed on `lock_timeout` / `unstable_snapshot`, and a failed run keeps the previous
published set. Stock has shared :00 with MemberSync the same way.

### VM steps (VM Claude; elevated Windows PowerShell 5.1, no transcript, from the clone root)

1. **Dry run (reads no data, registers nothing).** Check that the `AUTOCOUNT_EXPECTED_SQL_LOGIN` /
   `_USER` / `_DATABASE` environment values are set for the task's Windows account (user or machine
   level); the job fails closed without them. If it is the account that runs the stock task, they are
   already set.

   ```
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autocount_arap_aging_task.ps1 -UserId <Windows account> -ConfigPath <full path to config\autocount_arap_aging.local.json> -PythonExe <full path to python.exe> -DryRun
   ```

   Pass: `Dry run: would register \XB\AC2 ARAP Aging`, `minute 30`, the expected logon type,
   `Trigger: one trigger, starts 00:30, repeats every PT1H, no end`, `Nothing was registered.`
   It checks `pyodbc` and runs `--dry-run-config`; it reads no data and asks for no password.
2. **Register (needs the owner's OK).** Run the same command without `-DryRun`, at a minute clear
   of :30. For the `Password` pair it then prompts for the Windows password.
3. **Check what was registered.**
   `Get-ScheduledTask -TaskPath "\XB\" -TaskName "AC2 ARAP Aging"` shows it `Ready`, and
   `(Get-ScheduledTask -TaskPath "\XB\" -TaskName "AC2 ARAP Aging").Triggers[0].Repetition` shows
   `Interval PT1H` and an empty `Duration`.
4. **First run.** Note `finished_at` in `<archive_root>\last_run_status.json`, then either wait for the
   next :30 or run `Start-ScheduledTask -TaskPath "\XB\" -TaskName "AC2 ARAP Aging"` at once. Wait
   until `Get-ScheduledTaskInfo -TaskPath "\XB\" -TaskName "AC2 ARAP Aging"` shows a new
   `LastRunTime`, `LastTaskResult` 0, and the task is no longer running (at most 15 minutes).
   Pass only if `last_run_status.json` is newer than the noted value and shows `status: success`
   and `delivery_status: handed_to_drive_sync_folder`, in the archive root and in `delivery_root`.
5. **Freshness check.** Use the task's own full `python.exe` path (the `-PythonExe` value), not bare
   `python`: a `PATH` Python without `tzdata` gives a false exit 3.

   ```
   <full path to python.exe> scripts\autocount_arap_aging.py --config config\autocount_arap_aging.local.json --check-latest
   ```

   Pass: exit 0 (fresh). Record the result, counts only, in the private mailbox.

### Off switch

`Disable-ScheduledTask -TaskPath "\XB\" -TaskName "AC2 ARAP Aging"` stops the hourly runs at once
and keeps the task and the last published set (`Enable-ScheduledTask` turns it back on). If step 4
fails, disable the task straight away and report the `failure_class`. Removing the task
(`Unregister-ScheduledTask`) is a separate owner-approved step.

## A3: error alerts

Built offline, **off by default** (`alert.webhook_enabled: false`); the n8n workflow ships inactive.
A copy of the stock export's alert path ([stock runbook, "Error alerts"](stock_balance_hourly_runbook.md#error-alerts-email-through-n8n)):
the same settings, secret handling, de-duplication rule, one bounded POST and `alert_status` values,
reusing the stock exporter's helpers. Every live step below needs its own owner OK.

How it works:

1. At the end of every run, just before `last_run_status.json` is written (still under the lock), the
   exporter works out which conditions the run raises, from the same values it writes to the status.
2. With alerts on, it checks the shared secret is readable (every run; nothing is sent for that) and,
   if the de-duplication rule says so, POSTs **one** sanitized `xb.ac2.arap_alert.v1` event to
   `alert.webhook_url`: one attempt, `alert.timeout_seconds` per socket operation, no proxy, no
   redirect, the secret in the `alert.auth_header_name` header, `User-Agent: xb-ac2-arap-alert/1`.
   Only the answer's status is used.
3. The n8n workflow `AC2 ARAP Export - Error Alert`
   ([`n8n-workflows/ac2_arap_alert.workflow.json`](../../n8n-workflows/ac2_arap_alert.workflow.json))
   checks its own Header Auth secret, rejects any event outside the strict schema (400, `ARAP_ALERT_*`),
   and calls the shared `XB Ops Alert Email` sub-workflow with system **`AC2-ARAP`** (its own system,
   apart from `AC2-STOCK`: its own fold keys and flood cap). Answers: 200 sent or folded, 400
   rejected, 403 wrong or missing secret, 404 inactive or wrong path, 500 unexpected error, 502 email
   send failed.
4. The outcome is written as `alert_status` and `alert_http_status` (the answer's HTTP status, or
   `null` when no POST was made or there was no usable answer) in `last_run_status.json`, in the
   archive root and in `delivery_root`. **An alert, sent or lost, never changes the run's status,
   exit code or the latest set.** There are no hourly folders, so there is no per-run alert record:
   `last_run_status.json` shows the latest run only.

### Conditions

| Condition | Raised when (in `last_run_status.json`) | Severity | Repeat |
| --- | --- | --- | --- |
| `run_failed` | `status: failed`, any `failure_class`. A failed run raises only this one. | ERROR | daily while it lasts |
| `delivery_failed` | `delivery_status: verify_failed` or `copy_failed` (Drive kept the previous set) | ERROR | daily while it lasts |
| `ap_payments_recorded` | `ap_payments_recorded: true` on a successful run (see "`ap_payments_recorded`") | WARN | **once**: a notice, never repeated daily |

`run_failed` is keyed by its failure class, so a different failure is a new alert. Not alerted
(accepted gaps, as for stock): a run that never starts (VM off, task disabled: the daily health check
and the tracker's stale badge show it); `config_invalid` and `timezone_unavailable` from loading the
settings (`alert_status: skipped_config_invalid`); `--check-latest` and `--dry-run-config`.

The AP notice: the first knock-off of a supplier payment fails the run `unknown_knockoff_target`
(a `run_failed` alert, daily until the code is mapped). A supplier payment keyed without a knock-off,
or the first successful run after the mapping, turns `ap_payments_recorded` true and sends the WARN
notice once. It is not repeated while the flag stays true; if the flag ever turns false and back,
it is sent again.

### De-duplication rule (the stock rule)

- State: `alert_state.json` in `archive_root` (schema `xb.ac2.arap_alert_state.v1`, local only, never
  in Drive). It appears only once alerts are on; with alerts off the archive root holds only the latest
  set, `last_run_status.json` and the lock, as before.
- **Send** when an active key is new, or was last sent `alert.repeat_hours` (24) or more ago (except
  the AP notice, above). The email lists every active condition and every active key's time is reset.
- **Suppress** otherwise (`alert_status: suppressed`). A cleared key is dropped, so a recurrence is new;
  recovery sends nothing. A failed run keeps `delivery_failed` and the AP notice with their times.
- A failed send leaves the state as it was: the next hour tries again (at most one POST an hour).

### Event (schema `xb.ac2.arap_alert.v1`)

Exactly these keys: `schema`, `event` (`ac2_arap_alert`), `run_id`, `run_hour_local` (the run's hour,
for example `2026-11-19T14:00:00+08:00`), `alert_kind` (`new` or `repeat`), `status`, `failure_class`
(`null` on success, `unknown` for a class outside the list), `conditions`, `delivery_status`,
`ap_payments_recorded` (`true`/`false` on success, `null` on a failed run). **No party name or code,
document number, amount, count, path, message, host or login.**

The email (table-first, email tables step E3a; live since 14 Dec 2026) has the outcome as its subject: `[XB alert] AR/AP export failed`, `[XB alert] AR/AP export:
Drive copy not updated`, `... AP payments now recorded`, or `... Drive copy not updated and AP payments
now recorded`. No time, run id or reminder word, so repeats of one problem share one Gmail thread. The
body is one table row per problem, a Next line and one small-print line with the codes. Before E3a goes
live the subject is `[XB alert] AC2-ARAP ERROR run_failed:<failure_class>` or the conditions joined by `+`.
Example plain-text part (fake values; the HTML part shows the same rows as a table):

```text
Subject: [XB alert] AR/AP export failed

AR/AP EXPORT FAILED
FAIL | 19 Nov 2026 14:30 SGT

The 14:00 AR/AP run on 19 Nov 2026 failed. Nothing new was published.

What | Status | Count | Action
- Hourly AR/AP export | FAIL | - | Nothing new published; Drive keeps the last good set

Next: Forward this email to Claude.

--
Run 0123abcd | hour 2026-11-19 14:00 UTC+08:00 | failure outstanding_mismatch | runbook arap_aging_runbook.md, Failure classes
AC2-ARAP | ERROR | run_failed:outstanding_mismatch | XB automation: repeats within 60 minutes are folded
```

`alert_status` values are the stock export's: `disabled`, `no_alert`, `suppressed`, `sent`,
`send_failed`, `secret_unavailable`, `error`, `skipped_config_invalid` (meanings in the stock runbook,
"alert_status values").

### The secret on the VM: an environment variable, not Credential Manager

The task `\XB\AC2 ARAP Aging` runs with logon type **S4U** (pair `windows_integrated`), and an S4U
task cannot read Windows Credential Manager. The settings check therefore refuses
`alert.secret_credential_target` with S4U (the stock rule). The secret goes in a **user environment
variable** of the task's Windows account, `XB_AC2_ARAP_ALERT_SECRET`, exactly as the stock alert's
`XB_AC2_STOCK_ALERT_SECRET`. Use a **new** secret: never the stock alert's. A Credential Manager
target applies only if the task ever moves to the `Password` pair.

### Live steps (E1-E6)

Each step needs its own owner OK, given with its OK words. n8n steps run on the server PC through the
local API `http://127.0.0.1:5678/api/v1` only; VM steps run as the task's Windows account. Results go
to the private mailbox only: never the secret, the webhook path or the operations inbox address.
Prerequisite: `XB Ops Alert Email` and `xb_alert_email_log` are live (#288).

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| E1 | **Re-import the sender** `XB Ops Alert Email` (system `AC2-ARAP`) from the merged export, keeping its private values (local `.tmp` copy, read back). Before the update, back up the live workflow and diff it node by node against the export it was last imported from (the #325 H1 version): any drift beyond the known private values (recipient, table ID, Gmail credential binding) stops the step. Read back: `'AC2-ARAP'` is in `Validate Alert Request`, and the workflow is still published. | "ARAP SENDER UPDATE" | Re-apply the backup taken from the live read; read back. |
| E2 | **Secret and credential.** The owner generates a new random secret and keeps it (never in chat, the repo or a mailbox file). On the server PC: create a new Header Auth credential, header name `X-XB-Alert-Token`, value = that secret. On the VM, signed in as the task's account, store it without echoing it (paste with a **right-click**; Ctrl+V at `Read-Host` stores a control character): `$s = Read-Host -AsSecureString "Alert secret"` then `[Environment]::SetEnvironmentVariable("XB_AC2_ARAP_ALERT_SECRET", [System.Net.NetworkCredential]::new("", $s).Password, "User")`. | "ARAP ALERT SECRET" | Delete the new Header Auth credential; `[Environment]::SetEnvironmentVariable("XB_AC2_ARAP_ALERT_SECRET", $null, "User")` on the VM. |
| E3 | **Import inactive** `ac2_arap_alert.workflow.json` as a new workflow. In the local import copy only: replace `REPLACE_WITH_ARAP_ALERT_WEBHOOK_PATH` with a new private, unguessable path (not the stock alert's) and `REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID` with the sender's ID; bind the E2 Header Auth credential on the webhook. Read back: inactive, MCP off, no saved executions, the path and IDs set, the credential bound. | "ARAP N8N IMPORT" | Archive or delete the inactive `AC2 ARAP Export - Error Alert` (never active; nothing calls it). |
| E4 | **Test event** (sends one email). In the editor, listen for a test event; from the server PC POST the fake event below to `http://127.0.0.1:5678/webhook-test/<private path>` with the secret header. Pass: one email `[XB alert] AR/AP export failed` (before email tables step E3a: `[XB alert] AC2-ARAP ERROR run_failed:internal_error`) with the row "Hourly AR/AP export \| FAIL" and "Run 00000000" in the small print, one `sent` row with system `AC2-ARAP` in `xb_alert_email_log`; the same event with an extra key answers 400 and sends nothing; without the header 403. | "ARAP TEST EMAIL" | None needed (nothing is active). The one test email cannot be recalled. |
| E5 | **Activate** `AC2 ARAP Export - Error Alert`; read back `active: true` through the local API. | "ARAP ALERT ACTIVATE" | Deactivate it. The VM then gets 404 and records `send_failed` for any problem hour; runs and exit codes are unchanged. |
| E6 | **VM: update the clone and switch alerts on.** At a minute clear of :30, `git pull` the merged `main` in the VM clone the task runs from (the task action is unchanged). Add `"alert": {"webhook_enabled": true, "webhook_url": "https://<n8n host>/webhook/<private path>", "secret_env_var": "XB_AC2_ARAP_ALERT_SECRET"}` to `config\autocount_arap_aging.local.json` (other keys default), open a **new** PowerShell window and run `--dry-run-config` with the task's `python.exe` (pass: `"status": "valid"`). Then wait for the next scheduled :30 run. Pass: `last_run_status.json` shows `status: success` and `alert_status: no_alert` with `alert_http_status: null`. Because the secret is checked on every run, `no_alert` proves the S4U task sees the variable; `secret_unavailable` means it does not. | "ARAP ALERTS ON" | Set `alert.webhook_enabled` back to `false` (the next run shows `disabled`); optionally delete `alert_state.json` in the archive root. To roll the code back as well, first remove the `alert` block from the local settings (the older version refuses it as an unknown key), then check out the previous commit in the VM clone. |

Fake test event for E4:

```json
{"schema": "xb.ac2.arap_alert.v1", "event": "ac2_arap_alert", "run_id": "00000000000000000000000000000000", "run_hour_local": "2026-11-19T14:00:00+08:00", "alert_kind": "new", "status": "failed", "failure_class": "internal_error", "conditions": ["run_failed"], "delivery_status": "skipped_failed_run", "ap_payments_recorded": null}
```

Optional, with its own OK ("ARAP FORCED FAILURE"): one forced-failure run, as the stock A4. In a new
window as the task's account, at a minute clear of :30, set only that window's
`$env:AUTOCOUNT_EXPECTED_SQL_DATABASE = "ALERT_TEST_WRONG_BOOK"` and run the normal command. It stops
at the identity check before any business query (`identity_refused`), keeps the published set, and
writes a failed `last_run_status.json` (Drive shows `failed` until the next hourly run). Pass: one
email `[XB alert] AR/AP export failed` with "failure identity_refused" in the small print (before email tables step
E3a: `[XB alert] AC2-ARAP ERROR run_failed:identity_refused`) and `alert_status: sent`,
`alert_http_status: 200`. The next scheduled run must read `success` and `no_alert`.

If a send fails: a 403 from Cloudflare (not n8n) means its bot protection blocked the request; n8n's
own 403 means a missing or wrong secret; 404 means the workflow is inactive or the path is wrong; 502
means the email send failed (the `send_failed` row in `xb_alert_email_log` has the code); 500 with no
log row means the sub-workflow call failed (for example it lacks `AC2-ARAP`: redo E1).

## Tracker and weekly summary

Built offline (owner, 1 Dec 2026: "we probably need to add in tracking and
notifications feature as well. but of course they only work after cleanup, so maybe we need to
leave notifications disabled first"). Code: `scripts/autocount_arap_tracking.py`, called by the
hourly export. Tests: `tests/test_autocount_arap_tracking.py`. Both parts are **off by default**
(`tracker.enabled: false`, `summary.enabled: false`): with the old settings a run writes the same
data files as before; `last_run_status.json` gains three closed codes (below), and
`latest_manifest.json` `source.settings_sha256` changes once, because the checked settings now
include the two off blocks (nothing reads that value).

**Older code refuses these settings.** Code without this change (for example the clone the task ran
from on 1 Dec 2026, `automation-arap-534d9a0`) rejects any `tracker` or `summary` block, even
`{"enabled": false}`, and then every hourly run fails as invalid settings. So the task must run this
code before either block goes into its settings file, and both blocks must come out before the task
goes back to older code (step T1 below).

### What the tracker does (`tracker.enabled: true`)

After the latest set is published, from the run's own feed (no extra AutoCount read):

1. **Weekly snapshot.** The first successful run of each Monday-to-Sunday week stores every open
   party's `outstanding` and `overdue` in `arap_tracker_state.json` in `archive_root` (local only,
   never in Drive, like `alert_state.json`). The last 13 weeks are kept; later runs that week do
   not change it.
2. **Tracker files.** `ar_tracker_latest.csv` and `ap_tracker_latest.csv` are written to
   `archive_root` and then to `delivery_root` (verified copy, like the latest set). One row per
   customer or supplier with anything open now, or in the compared week, most overdue first:

   `as_at_local, side, party_code, party_name, active, online_shop, terms, currency, credit_limit,
   outstanding, overdue, unapplied, oldest_overdue_days, docs_open, last_payment_date,
   last_payment_amount, compared_with_as_at, outstanding_then, overdue_then, outstanding_change,
   overdue_change` and, AP only, `due_overdue, due_this_week, due_next_week` (from `ap.schedule`).

   "Then" is the snapshot of the latest earlier week (normally last Monday's first run, at about
   00:30); `compared_with_as_at` names it, and the comparison columns are blank in the first week.
   A party whose overdue invoices were paid since then still has a row, with its change.
3. **`tracker_status`** in `last_run_status.json`: `disabled`, `updated`, `delivery_failed` (archive
   written, Drive copy failed; the next run tries again), `failed` (the archive files or the state
   could not be written), `error` (unexpected; report with the run id), `skipped_failed_run`,
   `skipped_config_invalid`. **It never changes the run's status, exit code or the latest set.**

### What the weekly summary does (`summary.enabled: true`, needs the tracker)

- **When:** from `summary.send_weekday` (1 = Monday) at `summary.send_hour` (9), on the first
  successful hourly run; if that send fails, the next hourly run tries again, through the end of
  that week (at most one POST an hour, at most one email a week).
- **What:** one POST of `xb.ac2.arap_weekly_summary.v2` (`schema`, `event`, `run_id`, `week_start`,
  `lines`, `report`) to its own n8n workflow `AC2 ARAP Export - Weekly Summary`
  ([`n8n-workflows/ac2_arap_weekly_summary.workflow.json`](../../n8n-workflows/ac2_arap_weekly_summary.workflow.json)),
  which checks it and sends one email through `XB Accounts Notice Email`
  ([accounts_notice_email.md](../accounts_notice_email.md); kind `AR_OVERDUE_WEEKLY`, ref
  `week:<week start>`): subject `[XB accounts] Overdue customers <week start>`, to the director cc the
  accounts lead, Reply-To the accounts inbox. While that sub-workflow is in test mode (until the
  owner's "ACCOUNTS NOTICES LIVE"), it goes only to the operations inbox as `[XB accounts TEST] ...`.
- **Email body** (fixed English lines, printable ASCII, cut to the accounts notice's 40 lines /
  6,000 characters with "+K more: see <file>"):
  - customers: total overdue, number of customers and the change since the compared week; then
    each customer overdue at least `summary.ar_overdue_min_amount` (S$500), largest first, with
    days overdue, last payment and change (at most `summary.max_parties`, 8). A customer that was
    not overdue in the compared week is marked `(new)`. Online-shop customers are left out of the
    list and the totals.
  - suppliers: only the selected suppliers ("Supplier scope" below), per invoice: overdue, due this
    week and due next week, each band with its total, then supplier code and name, document number,
    amount in S$ (and in the invoice currency when it is not SGD) and due date. With no supplier
    selected (the default) the email says "Supplier payments: none selected yet." and names no
    supplier. A selected supplier with no open invoice in the scope gets "no invoice keyed in
    AutoCount, so the amount due is unknown" (supplier payments are not keyed, so no open invoice
    means none keyed); when no selected supplier has one, that replaces the three bands, so the email
    never reads as "nothing due". With `ap_scope.creditors` `"all"` the heading says "all suppliers"
    and one line replaces that per-supplier list ("Supplier scope" below).
  - at the end, while `ap_payments_recorded` is false and suppliers are selected: "No supplier
    payments are keyed in AutoCount yet, so every invoice reads unpaid."; then one note: "Not yet
    checked against the AutoCount aging menus." (only while `reconciled_on` is null), then where the
    detail lives (the two tracker CSVs on Drive and this runbook).
- **Report** (`report`, the same figures in the staff report layout; the email shows it as HTML and
  keeps the lines as its plain-text part): figure tiles (customers overdue and the change, customers
  with overdue, and with suppliers selected: suppliers overdue and due this week), the customers table
  (name, code, overdue, change, a bar for each customer's share of all overdue, then "+K more", the
  customers under the threshold and the total), the selected suppliers' invoices by due-date band, the
  selected suppliers with no invoice keyed, and one note in the small print (the same note as the
  lines). The report carries the `INFO` status, so the email is table-first: the "unpaid" sentence
  sits in the suppliers' section intro, money is written `S$1,234.00` (sign in front) under
  `Overdue (S$)` and `Amount (S$)` columns, and the title keeps the week's date ("Weekly AR/AP
  summary, week of 23 Nov 2026"). Both come from one set of figures
  (`summary_facts`), so totals, counts and changes always match. Lists are cut to the sender's report
  limits (25 rows a section) with "+K more" rows. The n8n workflow checks it with the sender's own
  closed report check and still accepts the older `v1` event (no `report`). Remove that `v1` path
  only once the VM has sent a `v2` summary and the rollback window to pre-v2 exporter code is closed (owner: the automation programme Controller; tracked as a follow-up in the automation programme issue).
- **Privacy:** unlike the error alert, this email carries customer and supplier codes, names and
  amounts. The n8n workflows save no executions and the accounts notice log holds keys and codes
  only. Names are folded to plain ASCII and an alert system's name inside a party name is
  lower-cased.
- **`summary_status`** in `last_run_status.json`: `disabled`, `not_due`, `sent`, `send_failed`,
  `secret_unavailable` (checked every hour, like the alert secret), `skipped_tracker_failed`,
  `skipped_failed_run`, `skipped_config_invalid`, `error`; `summary_http_status` is the answer's
  status or `null`. It never changes the run's status or exit code.

| Setting | Default | Meaning |
| --- | --- | --- |
| `tracker.enabled` | `false` | Weekly snapshots and the two tracker CSVs. |
| `summary.enabled` | `false` | The weekly email. Needs `tracker.enabled`, `summary.webhook_url` and a secret source. |
| `summary.send_weekday` / `summary.send_hour` | `1` / `9` | ISO weekday (1 = Monday) and local hour from which the week's email is due. |
| `summary.ar_overdue_min_amount` | `500` | Customers overdue at least this (SGD) are listed by name. |
| `summary.max_parties` | `8` | Most parties per list (1-20); the email is shortened further if needed to fit. |
| `summary.webhook_url`, `auth_header_name`, `secret_env_var`, `secret_credential_target`, `timeout_seconds` | as `alert` | Same checks as the alert block (https only, no credentials in the URL, one secret source, Credential Manager only with the `Password` logon). The URL must differ from `alert.webhook_url`. The alert's secret variable `XB_AC2_ARAP_ALERT_SECRET` and Header Auth credential may be reused (same VM job, same receiver). |

### Live steps (each with its own owner OK)

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| T1 | **VM: new pinned clone, re-point, then tracker on (summary stays off).** Four steps in this order; see "Step T1" below. The re-point is part of this one OK. | "ARAP TRACKER ON" | In reverse order: remove the `tracker` and `summary` blocks first, then re-point back (see "Step T1"). |
| W1 | **n8n: import inactive** `ac2_arap_weekly_summary.workflow.json` (after the AR clean-up). In the local import copy only: a new private path for `REPLACE_WITH_ARAP_SUMMARY_WEBHOOK_PATH`, the `XB Accounts Notice Email` ID for `REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID` (import that first, in test mode); bind the AR/AP alert's Header Auth credential. Read back: inactive, MCP off, no saved executions. | "ARAP SUMMARY IMPORT" | Archive or delete the inactive workflow. |
| W2 | **n8n: test event** (sends one email). Listen for a test event and POST a fake event (fake codes and names, a Monday `week_start`, first line `Weekly AR/AP summary, week of <that Monday> (test)`) to `http://127.0.0.1:5678/webhook-test/<private path>` with the secret header. Pass: one `[XB accounts TEST] Overdue customers <date>` email to the operations inbox and one `ACCOUNTS-TEST` `sent` row in `xb_alert_email_log`; an extra key answers 400. | "ARAP SUMMARY TEST" | None needed. |
| W3 | **n8n: activate**; read back `active: true`. | "ARAP SUMMARY ACTIVATE" | Deactivate it (the VM then records `send_failed`). |
| W4 | **VM: summary on** (the one setting change). Add to `summary`: `"enabled": true`, `"webhook_url": "https://<n8n host>/webhook/<private path>"`, `"secret_env_var": "XB_AC2_ARAP_ALERT_SECRET"`; run `--dry-run-config` (pass: `"summary_enabled": true`); the next hourly run must show `summary_status: not_due` (or `sent` on the send day). Then, on the first send day after 10:00, `last_run_status.json` must show `summary_status: sent`; any other code means the email did not go out (`summary_http_status` gives the answer). | "ARAP SUMMARY ON" | Set `summary.enabled` back to `false` (the URL and secret may stay; nothing is sent). Before any re-point to older code, remove both blocks as in "Step T1". |

### Step T1: new pinned clone, re-point, then tracker on

The task runs from a pinned clone (root README), so merging this change does not reach it. Follow
"Update one job" in the [pinned clones runbook](vm_pinned_clones_runbook.md): Windows PowerShell 5.1
as administrator, from `C:\XB\vm-work`; never the AutoCount `sa` login. Write down the absolute
settings path from the task's `--config` argument (on 1 Dec 2026:
`C:\XB\automation-arap\config\autocount_arap_aging.local.json`) and use it in every step: a relative
`config\...` path inside a pinned clone is not the live settings file, and nothing is ever copied
into a pinned clone.

1. **New clone.** Make `C:\XB\golive\automation-arap-<sha7>` at the approved merge commit and check it
   (runbook steps 2-3). Run `--dry-run-config` from the new clone with the task's `python.exe` and the
   absolute settings path. Pass: `"status": "valid"`, `"tracker_enabled": false`,
   `"summary_enabled": false`. The new clone also brings every other change merged since the old
   clone's commit (for example the shared `autocount_stock_balance_hourly.py` module); only this task
   runs from it.
2. **Re-point.** Dry run `xb_repoint_task_clone.ps1 -TaskName "AC2 ARAP Aging" -NewRepoRoot <new clone>`
   (only the script path and the folder change), then apply it with
   `-BackupDir C:\XB\vm-work\task-backups -Apply` between :36 and :50, and prove the printed rollback
   line plans back to the old action (runbook steps 5-6). `-Apply` needs an elevated PowerShell
   (on 1 Dec 2026 the VM chat's was not, so the owner ran it in an Administrator window). Keep the
   old clone.
3. **One green run, tracker still off.** At the next :30: Task Scheduler's last result `0`, and
   `last_run_status.json` shows `status: success`, `tracker_status: disabled`,
   `summary_status: disabled`.
4. **Only then, tracker on.** Between :36 and :50, back up the settings file, add
   `"tracker": {"enabled": true}` to it, and run `--dry-run-config` from the new clone. Pass:
   `"status": "valid"`, `"tracker_enabled": true`, `"summary_enabled": false`. At the next :30:
   `status: success`, `tracker_status: updated`, `summary_status: disabled`, and both tracker CSVs in
   the archive root and the Drive folder.

**Rollback, always in this order:**

1. **Tracker off on the new code:** remove the `tracker` and `summary` blocks from the settings file
   (or restore the backup from step 4), and run `--dry-run-config` from the new clone. Setting
   `"enabled": false` is enough only while the task stays on this code; the tracker files stay until
   removed by hand.
2. **Then, if needed, back to the old code:** re-point to the old clone as in the pinned clones
   runbook's "Roll back". Never re-point to older code while either block is still in the settings
   file: every run would fail as invalid settings.

### Supplier scope (`ap_scope`)

AutoCount records no supplier payments, so every older supplier invoice reads unpaid; listing them
to the director would be wrong. The emails therefore name only:

- suppliers whose creditor code is in `ap_scope.creditors` (a list of up to 50 codes; real codes
  only in the VM settings file; empty by default, so no supplier is named), or every supplier when
  `ap_scope.creditors` is the word `"all"` (every creditor in each export, so a supplier added to
  AutoCount later is included without a settings change), and
- their open invoices dated on or after `ap_scope.from_doc_date` (`YYYY-MM-DD`, or `null` for all).

With `"all"`, most suppliers have no invoice in the scope, so the weekly does not name each of them
as "amount due unknown": one line says "All suppliers are included; suppliers with no invoice ...
keyed in AutoCount are not listed." (or, when no supplier has one, "All suppliers are included, but
no invoice ... is keyed in AutoCount, so no amount due is known."). The AP due reminder works the
same with a list or `"all"`: each invoice in the scope once, at most 24 per email.

Move `ap_scope.from_doc_date` only forward. Moving it back (or to `null`) brings older invoices,
which all read unpaid, into both emails at once: the reminder lists each of them as "was due" (24 a
day until done), and its `keyed` list carries every one; above 1000 selected open invoices
(`KEYED_MAX`) the reminder sends nothing and reports `reminder_status: error` until the scope is
narrowed.

The export, the feed and the tracker CSVs still carry every supplier and invoice: the scope decides
only what the emails mention (owner, 17 Nov 2026: start dates are not export filters).

## AP due reminder

Built offline (AR/AP accounts notices, slice B3a). Code: `ApDueReminder` in
`scripts/autocount_arap_tracking.py`, called by the hourly export after the tracker. **Off by
default** (`reminder.enabled: false`).

- **When:** every day from `reminder.send_hour` (9), on the first successful hourly run; if the send
  fails, the next hourly run tries again that day. The POST goes every day, even with nothing to
  list (the daily heartbeat).
- **What:** one POST of `xb.ac2.ap_due_reminder.v2` (`schema`, `event`, `run_id`, `day`, `lines`,
  `keyed`, `report`) to its own n8n workflow `AC2 AP Due Reminder`
  ([`n8n-workflows/accounts_reminder.workflow.json`](../../n8n-workflows/accounts_reminder.workflow.json)),
  which sends the lines and the report through `XB Accounts Notice Email` (kind `AP_DUE`, ref
  `apdue:<day>`): subject `[XB accounts] Supplier payment due <day>`, to the director cc the
  accounts lead. Empty lines: no email (and `report` is `null`).
- **Report** (`report`, the email's HTML; the lines stay its plain-text part): a table-first `TO DO`
  report titled "N supplier invoice(s) to pay, <day>" (for example "3 supplier invoices to pay,
  Sat 21 Nov 2026"), the total in the headline ("S$1,440.00 in all; 1 already past its due date."),
  one table with one row per invoice (Supplier with its code as a tag, Invoice, Due, Amount (S$); a
  due date already past is amber and reads "..., past due"; a foreign-currency invoice shows its own
  amount under the row), a "+K more in the next email" row when the list is cut, the next step "Pay
  or schedule each invoice. If one is already paid, ignore its row." and one note: when an invoice is
  listed and this runbook. The n8n workflow checks it with the sender's own closed report check
  (`AP_REMINDER_REPORT` otherwise) and still accepts the older `v1` event (no `report`, sent as lines
  only). Remove that `v1` path only once the VM has sent a `v2` reminder and the rollback window to
  pre-v2 exporter code is closed (owner: the automation programme Controller; tracked as a follow-up
  in the automation programme issue).
- **Which invoices:** each open invoice of the selected suppliers ("Supplier scope") on the day it is
  `reminder.lead_working_days` (3) working days before its due date. Weekends and the dates in
  `reminder.public_holidays` are not working days. An invoice keyed later than that (or already
  overdue) is listed on the next run, as "due" or "was due". Each invoice is listed **once, ever**
  (AutoCount cannot tell us it was paid). At most 24 per email; the rest follow the next day.
- **`keyed`:** every selected open invoice as `creditor`, `doc_no` and `ref` (the supplier's own
  reference, AutoCount `RefNo2`), for the later not-keyed check. Not emailed.
- **State:** `arap_reminder_state.json` in `archive_root` (local only): each reminded invoice
  (`creditor|doc_no`) with the day, and the last day sent. Invoices are marked only after a 2xx
  answer. **An unreadable state sends nothing** (`state_unreadable`), so a lost or damaged file can
  never list every invoice again; fix or remove the file by hand (removing it lists every open
  selected invoice once more).
- **`reminder_status`** in `last_run_status.json`: `disabled`, `not_due`, `sent`, `send_failed`,
  `secret_unavailable`, `state_unreadable`, `skipped_failed_run`, `skipped_config_invalid`, `error`;
  `reminder_http_status` is the answer's status or `null`; `reminder_last_sent_day` is the day of the
  last reminder that went out (`null` when there is none or the state cannot be read), which the daily
  health check reads (the 07:30 check runs before the send hour). None of them changes the run's
  status, exit code or the latest set.

| Setting | Default | Meaning |
| --- | --- | --- |
| `ap_scope.creditors` | `[]` | Creditor codes the emails may name (up to 50), or `"all"` for every creditor in each export. `--dry-run-config` shows the count of codes or `"all"` as `ap_scope_creditors`. |
| `ap_scope.from_doc_date` | `null` | First invoice date the emails mention. |
| `reminder.enabled` | `false` | The daily reminder. Needs `ap_scope.creditors`, `reminder.webhook_url` and a secret source. |
| `reminder.send_hour` | `9` | Local hour from which the day's reminder is due. |
| `reminder.lead_working_days` | `3` | Working days before the due date (0-20). |
| `reminder.public_holidays` | `[]` | Singapore public holidays, `YYYY-MM-DD`. Extend it every year. |
| `reminder.webhook_url`, `auth_header_name`, `secret_env_var`, `secret_credential_target`, `timeout_seconds` | as `alert` | Same checks as the alert block. The URL must differ from the alert's and the summary's. The alert's secret variable and Header Auth credential may be reused. |

**Older code refuses these settings.** Code without this change rejects an `ap_scope` or `reminder`
block (even `{"enabled": false}`), and every hourly run then fails as invalid settings. Add the blocks
only after the task runs this code, and remove them before any re-point to older code. Code from
before `"all"` was added also rejects `ap_scope.creditors` `"all"` the same way: replace it with a
list (or remove both blocks) before re-pointing to such code.

### Accounts notices live steps (each with its own owner OK, through the Controller)

L1 does W1-W3 above together with the reminder: the weekly summary now goes through `XB Accounts
Notice Email`. The step prompts with their exact OK words are private (mailbox).

L1 runs before L2: the updated webhook accepts both the older `v1` event and `v2` (with `report`), and
the VM sends `v2` only after L2 moves it to code with the report. Re-pointing the VM back to older
code (it sends `v1`) is safe while the webhook still accepts `v1`, so the `v1` path stays until the
rollback window is closed.

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| L1 | **n8n (server PC):** import `XB Accounts Notice Email` in test mode (its own runbook); back up and re-import the weekly summary workflow; import `AC2 AP Due Reminder` with a new private path and the AR/AP alert's Header Auth credential; activate both; one test POST to each (two `[XB accounts TEST]` emails to the operations inbox). | "ACCOUNTS NOTICES SERVER" | Re-apply the summary backup; deactivate the two new workflows. |
| L2 | **VM:** new pinned clone at the merge commit and re-point ("Step T1" pattern), one green run, then add `ap_scope` (the selected creditor codes or `"all"`, `from_doc_date`) and `reminder` (enabled, the new path, `XB_AC2_ARAP_ALERT_SECRET`, the public holidays); `--dry-run-config` (`reminder_enabled: true`, `ap_scope_creditors` > 0 or `"all"`); next runs show `reminder_status` `sent` or `not_due`. | "ACCOUNTS NOTICES VM" | Remove the `ap_scope` and `reminder` blocks first, then re-point back. |
| L3 | **n8n:** after the owner has seen at least two TEST weeklies and one TEST reminder: `XB Accounts Notice Email` to real mode: `test_mode` false, the director, accounts lead and accounts inbox addresses, and the accounts kinds going live listed in `live_kinds` (for example `AR_OVERDUE_WEEKLY,AP_DUE`; a kind not listed stays a TEST email to the operations inbox). | "ACCOUNTS NOTICES LIVE" | Set `test_mode` back to `true`, or take the kinds out of `live_kinds`. |

**The reminder report (`v2`) goes in the same order:** first back up, update and publish `AC2 AP
Due Reminder` on the server PC (it then accepts `v1` and `v2`), then move the VM's pinned clone to
the code that sends `v2`. Both stay in test mode. Rollback: re-point the VM first, then re-apply the
workflow backup. The step prompts are private (mailbox).

## Lists for AP approvals

Two small files that fill the account and tax code choices of the AP approvals sheet. The n8n
workflow AP Approvals - Refresh Lists reads them, with `ap_parties_latest.csv`, every hour at :45
([AP approvals](../ap_approvals.md)). Code: `scripts/autocount_ap_lists.py`, a step of the
hourly export after its files and emails. **Off by default** (`ap_lists.enabled: false`).

| File | One row per | Columns |
| --- | --- | --- |
| `ac2_accounts_latest.csv` | ordinary account (`GLMast`): no customer (`Debtor`), supplier (`Creditor`) or header account (one that another account sits under) | `as_at_local, code, name, type, active` |
| `ac2_tax_codes_latest.csv` | active purchase tax code (`TaxCode` with `SupplyPurchase` `P` and `IsActive` `T`) | `as_at_local, code, rate, description` |

- **`active` is always `true`:** AutoCount has no active mark for an account. An account that should
  not be used any more stays in the list until it is deleted in AutoCount.
- `type` is the account type's name (its code when it has none). `rate` is a percentage: `9` means 9%.
- **It never holds up the AR/AP files or emails.** The step runs after all of them, on its own
  connection with shorter limits (15 s a query, 5 s for a lock, two tries), and never changes the run's
  status or exit code. It also runs after a failed AR/AP run, but not without the run lock.
- **It never publishes an empty or doubtful list.** Each list is read twice and must be the same both
  times (`dbo.ChangeCount` is not used: nobody has proved that it moves with `GLMast`). An empty list,
  a code that is empty, repeated or not plain ASCII, or an unknown mark stops both files. The last good
  files then stay, and the next hour tries again.
- **After a failed copy to the drive, a list there can be damaged until the next good run.** Both files are
  prepared before either is replaced, but each is then written over in place, so a write that stops halfway
  (`delivery_failed`) can leave a new, an old or a half-written file. The next good run writes both again.
  Until then do not use the drive files by hand; the archive copy is the good one.
- **`ap_lists_status`** in `last_run_status.json`: `disabled`, `updated`, `read_failed` (AutoCount could
  not be read, or the lists kept changing), `not_usable` (a list failed the checks above),
  `write_failed` (archive), `delivery_failed` (archive written, Drive copy failed: see above), `error`
  (unexpected; report with the run id), `skipped_locked`, `skipped_config_invalid`.
  `ap_lists_rows` holds the two row counts after `updated`, else `null`.
- **How a problem is noticed:** the 07:30 daily health email shows a WARN on the AR/AP export line
  (`ap_lists_failed`), once step HA2 of the [daily health check](../daily_health_check.md) is live. The
  approval page also shows "AutoCount lists as at ...", the time of the oldest of the three files, and
  Refresh Lists sends an alert (`AP_LISTS_STALE`) when that file is more than 3 hours old.

### Step AL1: switch the lists on (needs the owner's OK)

Do step HA2 of the daily health check first, so that a problem is reported from the first day.

1. **New clone and re-point.** Steps 1 and 2 of "Step T1", at the approved merge commit, but not that
   step's pass values for the tracker and the weekly summary: they date from before both were on.
   Instead, first run `--dry-run-config` from the clone the task runs from now (the task's `python.exe`
   and the absolute settings path) and keep the answer. Then run it from the new clone. Pass:
   `"status": "valid"` and the same settings as in the first answer (`tracker_enabled`, `summary_enabled`,
   `reminder_enabled`, `ap_scope_creditors`, the schedule and the sign-in), plus `"ap_lists_enabled": false`.
   Two lines differ because the code is newer: `settings_sha256`, and `queries_sha256`, which gains
   `ap_list_accounts` and `ap_list_tax_codes`. A clone that also holds the purchase documents step shows
   `"purchase_documents_enabled": false` and eight more reads (`purchase_*`): expected too, unless the old
   clone had them already. Any other difference: stop before the re-point. The
   re-point needs an Administrator window; it asks for no password. The settings file does not change yet.
2. **One run by hand, straight after,** at a minute clear of :30:
   `Start-ScheduledTask -TaskPath "\XB\" -TaskName "AC2 ARAP Aging"`. Pass: last result `0`,
   `status: success`, `delivery_status: handed_to_drive_sync_folder`, `ap_lists_status: disabled`.
3. **Lists on.** Between :36 and :50, back up the settings file, add `"ap_lists": {"enabled": true}` and
   run `--dry-run-config` from the new clone. Pass: `"status": "valid"`, `"ap_lists_enabled": true`.
4. **Second run by hand.** Pass: as in 2, but `ap_lists_status: updated`, and `ap_lists_rows` equals the
   counts of the read-only check (23 Dec 2026: 123 accounts, 5 tax codes; a later change in AutoCount
   moves them). Both files are in the archive root and in the Drive folder, once each.
5. **The reader.** Run AP Approvals - Refresh Lists once by hand
   ([its step](../ap_approvals.md#v2-supplier-bills)) and read back the `Lists` tab: the same counts.

**Undo, in this order:** remove the `ap_lists` block (or restore the settings backup) and run
`--dry-run-config`; only then, if needed, re-point to the old clone. Older code refuses the block, and
every hourly run would fail. If Refresh Lists is on, switch it off first. The two files stay in the
folder and grow old; leave them, because Refresh Lists stops when one is missing.

## Purchase documents for the bill check

One private file with the purchase orders, goods received notes and purchase invoices of AutoCount, line by
line and **with purchase prices**. The check of supplier bills ([stock bills](../stock_bills.md), built, off) compares a supplier's bill with
it. Code: `scripts/autocount_purchase_documents.py`, the last step of the hourly export. **Off by default**
(`purchase_documents.enabled: false`).

`ac2_purchase_documents_latest.json.gz` sits beside the AR/AP files (archive and Drive), outside the manifest.
Schema `xb.ac2.purchase_documents` version 1: `as_at_local`, `from_day`, `counts`, `orders`, `receipts`,
`invoices`.

| Part | Fields |
| --- | --- |
| every document | `key, number, day, supplier_code, currency, rate, tax_inclusive, supplier_reference, reference, lines` |
| `supplier_reference` | the supplier's own number: invoice number on a purchase invoice, delivery number on a receipt, always empty on an order. `reference` is AutoCount's `Ref` on all three |
| orders also | `description` (the text in the order's header) |
| invoices also | `supplier_delivery` (the supplier's delivery number) |
| every line | `key, item, quantity, free_quantity, unit, unit_price, discount, amount, amount_before_tax, tax_code, tax_amount` |
| order lines also | `received`, `received_free`: AutoCount's own count of units received or billed straight from the order |
| receipt lines also | `sources`, and `billed`, `billed_free`: units on purchase invoices that are not cancelled, also invoices too old to be in the file |
| invoice lines also | `sources` |
| `sources` | each line this line was made from: `kind` (`PO`, `GR` or another AutoCount code, see below), `key` (the document), `line`, `quantity`, `free_quantity` |

- **Match by receipt and line, never by order number alone.** A bill can cover several receipts and orders,
  or part of one receipt line. `sources` says so line by line (from `dbo.DocTransfer`, by key).
- **Units that arrived are `quantity` plus `free_quantity`.** AutoCount keeps free units apart (12 for the price
  of 10 is 10 and 2), on the lines and on the links. A check that looks at `quantity` alone says "billed but not
  received" for goods that did arrive.
- **Goods sent back to a supplier stop the file.** They are not in it, so their receipt would look as if the goods
  were still here. The file is not published while there is a purchase return of the last 400 days, or an older one
  of goods in the file, that is not cancelled; nor when a receipt or bill in the file was made into another kind of
  document, such as a goods return (there a cancelled one counts too). A goods return keyed without a link to its
  receipt is not seen. There were no purchase returns on 23 Dec 2026. The first one needs a change here first: show
  returns in the file.
- **Compare a bill with `amount`** (`SubTotal`, the amount as keyed). `amount_before_tax` is lower when
  AutoCount took tax out of the price (`tax_inclusive`), which is wrong for an overseas bill.
- Amounts, quantities and rates are text (`"94.5"`), in the document's own currency. An unknown value is empty.
- **Which documents:** the last 400 days (`from_day`), and older receipts and orders that a newer document was
  made from. Cancelled documents are left out. `counts.links_without_document` should be 0: a line made from an
  order, receipt or invoice that is not in the file.
- **A bill made from a purchase consignment has a source of kind `PG`.** That document is not in the file, and
  `links_without_document` does not count it. Treat such a line as "source not in the file", not as "no receipt".
- No supplier name, contact, user or customer data is read.
- **It never holds up the AR/AP files, emails or status.** The step runs after all of them and after
  `last_run_status.json` is saved (with `running`), on its own connection (15 s a query, 5 s for a lock, two
  tries). Connecting and reading may take 120 seconds together; then the run goes on without an answer. It
  never changes the run's status or exit code. It also runs after a failed AR/AP run, not without the run lock.
- **It never publishes empty or odd data.** Everything is read twice and must be the same both times. When the
  data cannot be read or used, the last good file stays in both folders, and the next hour tries again. Check the
  file's own `as_at_local`.
- **A write that stops halfway can leave a damaged file** until the next good run. The archive is written first, then
  the drive. After `write_failed` the archive copy can be damaged, and the drive copy is the last good one. After
  `delivery_failed` it is the other way round: the drive copy can be damaged, and the archive copy is good and new.
- **`purchase_documents_status`** in `last_run_status.json`: `disabled`, `updated`, `read_failed` (AutoCount
  could not be read, a table or column is missing, or the documents kept changing), `timed_out` (no answer in
  120 seconds), `not_usable` (see the next key), `write_failed` (archive), `delivery_failed` (Drive), `error`
  (unexpected; report with the run id), `skipped_locked`, `skipped_config_invalid`. `running` stays there when the
  run was stopped halfway. It can also stay when this step went well but the status could not be saved a second time,
  for example because the drive program held the file: the file's own `as_at_local` then shows the new time.
- **`purchase_documents_problem`** after `not_usable`: `empty` (no lines for orders, receipts or invoices),
  `odd_value` (a number, date, document number or tax mark that is not one), `repeated_key`,
  `line_without_document`, `goods_returned` (goods sent back to a supplier, see above). `purchase_documents_counts` holds the counts after `updated`, else `null`.
- **How a problem is noticed:** only in `last_run_status.json` today. The daily health check does not look at
  these keys until the bill check's own slice adds that.

### Step PD1: switch the file on (needs the owner's OK)

The file adds purchase prices to the AR/AP folder. First check who can open that folder: only people the owner
has agreed may see purchase prices.

1. **Columns (read only).** In SQL Server, as the task's own login, never `sa`:
   `SELECT TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = 'dbo' AND TABLE_NAME IN
   ('PO', 'PODTL', 'GR', 'GRDTL', 'PI', 'PIDTL', 'PR', 'DocTransfer') ORDER BY TABLE_NAME, COLUMN_NAME`.
   Pass: every column named in `QUERIES` of `scripts/autocount_purchase_documents.py` is listed. A missing one:
   stop, the file would stay at `read_failed`. Then run the text of `purchase_returns` from `QUERIES`. Pass: no
   rows. Any row: stop, the file would stay at `not_usable` with `goods_returned`.
2. **New clone and re-point.** As step 1 of "Step AL1", at the approved merge commit: compare `--dry-run-config`
   from the old and the new clone. Pass: the same settings, plus `"purchase_documents_enabled": false`. Only
   `settings_sha256` and `queries_sha256` differ (eight new `purchase_*` reads). If step AL1 was not done yet,
   `"ap_lists_enabled": false` and its two reads (`ap_list_accounts`, `ap_list_tax_codes`) are new as well. If the
   clone from AL1 already has the purchase documents step, there may be nothing new. Any other difference: stop
   before the re-point.
3. **One run by hand, straight after,** at a minute clear of :30:
   `Start-ScheduledTask -TaskPath "\XB\" -TaskName "AC2 ARAP Aging"`. Pass: last result `0`, `status: success`,
   `delivery_status: handed_to_drive_sync_folder`, `purchase_documents_status: disabled`.
4. **File on.** Between :36 and :50, back up the settings file, add `"purchase_documents": {"enabled": true}` and
   run `--dry-run-config` from the new clone. Pass: `"status": "valid"`, `"purchase_documents_enabled": true`.
5. **Second run by hand.** Pass: as in 3, but `purchase_documents_status: updated`,
   `links_without_document: 0`, and the run took less than a minute longer than in 3. The file is in the archive
   root and in the Drive folder, once each.
6. **Compare with AutoCount.** Open three purchase invoices on screen: one that covers several receipts, one that
   bills part of a receipt, and one in another currency. Pass: number, supplier invoice number, lines, prices and
   amounts are the same in the file, and `sources` names the receipts shown in AutoCount. Keep the figures in the
   private store.

**Undo, in this order:** remove the `purchase_documents` block (or restore the settings backup) and run
`--dry-run-config`; only then, if needed, re-point to the old clone. Older code refuses the block, and every
hourly run would fail. The file stays in both folders and grows old: move it out of the Drive folder if the
prices should not stay there.

## What happens next

- **Done (18 Nov 2026):** the hourly task `\XB\AC2 ARAP Aging` is registered on the VM, and V3 passed
  with `reconciled_on` 2026-11-18.
- **V3 finding, month buckets.** AutoCount's Debtor and Creditor Aging menus age by **document date in
  calendar months** (current month, then 1, 2, 3, 4 months, then 5 and over), with credits (receipts,
  credit notes) netted into the buckets. The export's own bucket columns (`due_*`, `doc_*`) are
  30-day steps (`aging.boundaries`) with unapplied credits kept apart, so they cannot equal the menu
  buckets. V3 compared buckets by recomputing month buckets from the export's item rows, on the
  compare side only. No code or settings changed.
- **Open owner decision:** whether the exporter or the tracker should also give month buckets that
  match the menus. Not built; until then a V3 rerun compares buckets the same way.
- **Done:** error alerts (A3, above) are live.
- **Done:** the tracker files are live, and since 18 Dec 2026 the weekly summary and the AP due reminder
  send real emails to the owner's mailbox only.
- **Next:** the AR clean-up, then the owner names the real recipients of the two emails.
- **Daily health (accounts notices H):** the daily health check WARNs on a tracker, summary or
  reminder failure code (`failed`, `error`, `delivery_failed`, `send_failed`, `secret_unavailable`,
  `state_unreadable`) and on a day without a reminder (`ap_reminder_missed`), live since 7 Dec 2026
  ([daily health check](../daily_health_check.md)).

## Not in this slice

The daily health check job for the ARAP alert route is built separately: `arap_alert_route` (#321 L3, in the daily health check PR for #288 T2; see docs/daily_health_check.md). It goes live with the health step H1.
POST_SHIP: move the helpers shared with the stock exporter (connection string builder, lock, alert
step) into one module.
