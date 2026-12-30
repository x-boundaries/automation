# EnergyGrid v4: the Core behind the daily run (#226 V3 G1)

This page is the contract of the native Core (`native_bridge.py`, `native_notify.py`, `native_cli.py`): its commands,
its safety rules and the operator steps. The [daily run](native_daily_claude_free.md) drives it every day.

Until 19 Oct 2026 a Claude session drove the same Core through the Google Drive and Gmail connectors. That route, its
manual backfill of older bills and the direct upload mode are taken out of this source (December 2026). The history of
this page has their description.

The decisions behind these rules, all recorded on #226: the Core build (Web #226:6165246771), the user-facing archive
name (#226:6167661750), email is optional and Drive is Core success (#226:6168033136), and the success and failure
notices with one flat Drive folder (#226:6168238127).

## 1. Who does what

- The **Core** owns every decision: latest selection, admission, archive integrity, the dispatch seal, verification and
  the receipt. It writes the PDF into the folder of the bill's own year, which Google Drive for desktop syncs.
- The **daily run** (`native_daily.py`) calls the Core's steps in one fixed order and carries the answers of two n8n
  workflows. It decides nothing.

The v4 SQLite state machine and schema are unchanged. Notifications live in a separate Core-owned SQLite file next to
the state (`<state>.notifications.sqlite`).

## 2. What success means

- **Core success** for a stream: its latest invoice is archived and **verified in Drive**. `status`
  reports `DRAINED`, `PENDING` or `BLOCKED` per stream from Drive state only. The v4 `GMAIL_SEND`
  intents are not used by the Core.
- **Email** is optional owner feedback to exactly one private recipient. It never gates Drive work, never
  blocks the other stream or later invoices, is never resent automatically, and a Gmail failure never
  sends a notification about itself.
  - SUCCESS: once per invoice when its Drive upload is VERIFIED; the body carries the Drive link built
    from the Core receipt (`https://drive.google.com/file/d/<id>/view`).
  - FAILURE: once per incident: a Drive intent in HOLD or UNKNOWN (once per intent and state; a bill held
    again after a `hold-release` is a new incident), a failed acquisition (once until the stream acquires
    successfully again; a later failure is a new incident), or a bill that waits for the folder of its year (once per
    bill and cause).
    The body holds only the stream, a status word and the closed `EG_` support reference.
  - The email never carries the PDF.

## 3. Commands

`python -m energygrid_bill_downloader.native_cli <command> --config <private native config>`

Every command prints one JSON line. Exit codes: `0` done or nothing to do, `10` lease held or retry
later, `20` HOLD or uncertainty recorded, `64` refused with **no state change**. An unknown command, like those of the
old route, ends with exit `2` before any file is opened.

| Command | Effect |
|---|---|
| `daily`, `daily-preflight`, `drive-verify` | The daily run and its two helpers: [the daily guide, section 8](native_daily_claude_free.md#8-commands). |
| `init-uat` | Creates a fresh isolated v3 database and migrates it to v4. Refuses an existing state file and a non-empty outbox, archive or named archive. |
| `make-synthetic-fixture` | `UAT_SYNTHETIC` only: writes `inventory.json` and synthetic PDFs (two per stream). |
| `acquire` | Recover, admit the latest invoice of each stream (synthetic files or the real direct-HTTP portal), publish the user-facing named archive copy (section 5), and record any notifications. Nothing is filed or sent. |
| `status` | Per-stream Drive truth with receipts and named-archive state, the notification list, and dispatch counts. |
| `migrate-hold-recovery [--rollback B]` | Operator only (section 4d), scheduled task disabled. Switches the state database to version 5 under the **same filename**, keeping the v4 file as a read-only backup; `--rollback` restores that backup when no effect has happened since. |
| `hold-release --intent I --evidence F --reason R --operator O` | Operator only (section 4d), version-5 database only. Audited release of one Drive HOLD; `NO_DISPATCH` also stages one owner notice. |

## 4. The steps of a run

The daily run calls these functions of the Core. Each takes the state's lease on its own, and only a sealed step has an
effect outside the state.

| Step | What the Core does |
|---|---|
| `next_step` | Recovers what a crash left behind, then plans one step: a Drive step first (the streams take turns, oldest bill first), then the oldest waiting notification, then a second look at an upload that was sealed but never recorded (section 4c). A bill that already had its attempt in this run is not offered again. Never seals. Outcomes: `DRIVE_PRECHECK`, `NOTIFY_DRAFT`, `DRIVE_RECONCILE_PENDING`, `HOLD`, `RETRY_LATER` (also when the synced parent folder is unavailable), `CEILING_REACHED`, `NOTIFY_CEILING_REACHED`, `IDLE`. |
| `year_folder_wait` | Drive Verify says that the folder of the bill's year is not ready. Records one owner notice per waiting bill and cause. The bill stays PENDING: nothing is sealed, written or made. |
| `drive_seal` | Needs a complete listing of the folder of the bill's year; a listing of any other folder is refused. Name free: seals, then writes the synced file once. Exactly one file with the name: `RECONCILE`, nothing changed. Several: HOLD. |
| `drive_record` | Google's SHA-256, the exact metadata and the local mirror match: VERIFIED. A file that differs: REJECTED, HOLD. Not there yet or no SHA-256 yet: a retry. |
| `drive_adopt` | After `RECONCILE`: takes the file that is there as this bill's upload only when it is exactly the same. Otherwise HOLD; nothing is overwritten. |
| `seal_n8n`, `record` | One notification: sealed, sent once through n8n, and its outcome recorded. |

A crash or lost answer after a seal leaves the Drive intent `DISPATCHED` (or the notification `SEALED`). The next run
makes it `UNKNOWN`, which is never sent or written again. A later record with full evidence for the same object
resolves it (late receipt).

## 4c. Production hardening (Web #226:6186622535)

- **Synced folder unavailable (P-2).** Before any Drive seal, the synced folder of the bill's year must exist, be a directory and have no reparse point in its path.
  - The Core never makes that folder. `next_step` looks at the synced parent folder only: the folder of the year is asked for in Google Drive first.
  - Otherwise `next_step` and `drive_seal` answer `RETRY_LATER` (exit 10) with `EG_NATIVE_SYNC_FOLDER_UNAVAILABLE` or `EG_NATIVE_SYNC_FOLDER_UNSAFE`. Nothing is sealed, no effect is counted and there is no HOLD.
- **Staged publication (H-4).** The synced file is first written and flushed under a Core staging name (`.eg-stage-<32 hex>.part`) in the same folder.
  - They are then moved to the final name with `MoveFileExW` (no replace, write-through), so a crash never leaves a partial file under the final name.
  - A leftover staging file is removed by exact name at the next seal, under the lease.
  - A cross-volume move is refused.
- **Sealed but never recorded (P-3).** `next_step` offers `DRIVE_RECONCILE_PENDING` for the oldest unresolved Drive intent of a stream. All of these must hold:
  - it is `DISPATCHED` or `UNKNOWN` and has a sealed dispatch;
  - its archive still has the Core hash;
  - its local mirror holds exactly those bytes.

  The daily run waits for the file in Drive and records it late; only a VERIFIED late receipt advances it. Nothing is re-sealed, rewritten, re-uploaded or re-sent. The owner gets one `DRIVE_UPLOAD_UNKNOWN` incident, after a look that found it still waiting. Without the mirror nothing is offered: the stream stays BLOCKED, and that one incident is raised at once.
- **Effect ceilings (P-4).** `effect_ceiling` keeps its lifetime UAT meaning by default.
  - **Opt-in shape:** `{"mode": "PER_PERIOD", "period_days": 1..31, "drive_uploads": 0..20, "gmail_sends": 0..20}`. It counts per UTC bucket of `period_days` whole days from the Unix epoch, so no time zone, DST or wall-clock reset moves the boundary.
  - **What counts:** **sealed** actions, including any whose outcome is UNKNOWN or REJECTED. Drive counts come from the v4 dispatch table. Gmail counts come from an append-only seal ledger; an older seal with no ledger time counts unless it is provably earlier.
  - **Drive cap reached:** the held-back stream reports BLOCKED with `EG_NATIVE_EFFECT_CEILING_REACHED`, and the owner gets at most one `DRIVE_CEILING_REACHED` notification per stream per period. This includes a bill that already had its attempt in the same run.
  - **Gmail cap reached:** reported in `status.ceiling` only, never by email.
  - **Limits:** no production limit is chosen in this repository.
- **Hash provenance (H-3).** A Drive receipt's `provider_sha256` must equal the Core hash for VERIFIED (v4 trigger), so a Core-owned append-only store (`<state>.provenance.sqlite`) records how that hash was obtained: `LOCAL_MIRROR_SHA256`, from the synced local copy. Beside it, `remote_attestation: GOOGLE_SHA256` says that Google's own SHA-256 matched too. An old row can say `PROVIDER_READBACK_SHA256` (the bytes Drive returned); nothing writes it any more.

  `status` shows the method for each VERIFIED upload. Receipts recorded before the store existed show `UNRECORDED_LEGACY` and are never relabelled.
- **Tenant (H-2, H-5, H-6).**
  - The Invoice No. must appear as a whole token in the rendered PDF's text, decoded per text operator.
  - The credential reader runs `powershell.exe` from the Windows system directory (`GetSystemDirectoryW`), never via PATH.
  - The Tenant sign-in, list and browser portal URLs must be `https`.

## 4d. Audited HOLD recovery (P-7, operator only)

A v4 HOLD is terminal. Recovery needs the state database switched to version 5 by `migrate-hold-recovery`.

The configured `state_path` never changes. The notification store (`<state>.notifications.sqlite`, with the sent-email history and the Gmail ceiling count), the hash-provenance store (`<state>.provenance.sqlite`) and the ledger of the old manual backfill (`<state>.backfill.sqlite`) are named after it. A differently named state file would start all three empty, so earlier emails could be sent again, the Gmail ceiling would restart from zero and provenance would read `UNRECORDED_LEGACY`. Never repoint the configuration to a copy.

1. **Prepare.** Disable the scheduled task. Run `status` and check that nothing is in flight. A sealed upload or email with no recorded outcome refuses the switch (`EG_V5_OPERATION_IN_FLIGHT`); the next daily run records it as UNKNOWN first, and it is never resent.
2. **Switch** with `migrate-hold-recovery` (no other argument). In one command it:
   1. Takes the state file's SQLite write lock and checks it: COMPLETE_V4, no SQLite sidecar files, no live lease and no sealed upload without an outcome. The lock is held, with nothing written, until step 5.
   2. Checks each dependent store without creating or changing it (SQLite still rolls back a journal left by a crash, as any open does). A missing notification store for a state with admitted invoices refuses with `EG_V5_HISTORY_MISSING`. A store row naming an invoice or intent this state does not have refuses with `EG_V5_HISTORY_MISMATCH`. A sealed email without an outcome refuses with `EG_V5_OPERATION_IN_FLIGHT`. An absent provenance store is legitimate: older receipts stay `UNRECORDED_LEGACY` and are never relabelled.
   3. Copies the file under the lock into a new temporary file beside it.
   4. Migrates the copy in one transaction. It adds the append-only `hold_release` audit, the superset status guard and an immutable `history_binding` table. That table records the state filename, the v4 hash, the backup name, and for each store whether it existed plus a digest of every row it held.
   5. Checks that the copy's rows and the source bytes are unchanged. A changed source (`EG_V5_SOURCE_CHANGED`) removes this attempt's copy and leaves every other file as it was.
   6. Renames the v4 file to `<state>.v4-backup-<id>.bak`. Windows refuses the rename while any process has the file open (`EG_V5_SOURCE_IN_USE`, exit 10).
   7. Checks the backup still has the verified hash. If it changed, it is put back at its name and the switch is refused.
   8. Renames the v5 file to the state filename (never over a file), makes the backup read-only and reopens the result as version 5.

   The result names `v4_backup`. Keep it.
3. **Before every later command,** a version-5 state is verified before the lease is taken, so a refusal writes nothing and makes no effect:
   - **Filename:** it must be opened under its bound filename; another name refuses with `EG_V5_STATE_REPOINTED`, before any store is opened or created.
   - **Stores:** each store that existed at the switch must still exist and still hold the same first rows. Sent emails must not have returned to pending. Otherwise the command refuses with `EG_V5_HISTORY_MISSING`.
   - **Provenance:** every Drive upload verified since the switch must still have its provenance row, because provenance is always recorded before the receipt. A provenance store lost after the switch is therefore refused (`EG_V5_HISTORY_MISSING`), never read as `UNRECORDED_LEGACY`.
   - **Limit:** notification and backfill rows added after the switch are protected by their own stores, exactly as in version 4. Putting an older copy of a store back after the switch is not detected for those later rows.
4. **Release the HOLD** with `hold-release`. Each release writes one audit row bound to the HOLD's exact version, so it is one-time, and triggers re-check the same rules for any direct SQL write.
   - `{"mode": "NO_DISPATCH"}` returns a HOLD to PENDING only if the intent was never dispatched, never received a receipt and never passed through DISPATCHED, UNKNOWN or VERIFIED. It stages exactly one owner notice (`hold released`, reference `EG_V5_HOLD_RELEASED`) to the configured recipient. The next daily run sends it like any other notice; the operator command never sends it. It is derived from the audit row, so a crash right after the release is healed once by the next run.
   - `{"mode": "LATE_EVIDENCE", "listing_nonce": "..."}` with reason `LATE_EVIDENCE_VERIFIED` makes a dispatched HOLD VERIFIED only with the same proof as `drive_record`: Google's SHA-256, exact metadata and the exact local mirror. `drive-verify --year <year of the bill>` prints the nonce of a fresh listing. There is no new effect, and the normal success notification follows.
5. **Re-enable** the scheduled task. The next run is `IDLE` unless a released intent is now PENDING; such an intent is uploaded once.
6. **Rollback:** `migrate-hold-recovery --rollback <v4_backup path>`, with the task disabled. It undoes the switch only. It refuses in two cases:
   - `EG_V5_ROLLBACK_AFTER_DISPATCH`: the v5 file holds a dispatch or provider receipt that the backup lacks, so restoring would forget an effect.
   - `EG_V5_ROLLBACK_AFTER_RELEASE`: the v5 file holds a release audit row, which is append-only and is never erased.

   The v5 file must also name this exact backup and hash (`EG_V5_ROLLBACK_BACKUP_MISMATCH`), and be closed in every other process (`EG_V5_SOURCE_IN_USE`). If all checks pass:
   - one Windows `ReplaceFileW` step puts a hash-verified copy of the untouched backup at the state filename, so the name is never left empty;
   - the same step keeps the v5 file as `<state>.v5-retired-<id>.bak`;
   - the dependent stores are not touched.

   With no file at the state name, only an interrupted switch can be undone. That is a switch that stopped after step 2.6.
   - Every command refuses while the file is missing.
   - The rollback needs exactly one `<state>.v5-switch-<id>.tmp` copy that names this backup, and runs the same checks against it.
   - It renames that copy to `.consumed` before restoring, so the copy cannot authorise a second rollback.
   - Anything else is refused (`EG_V5_ROLLBACK_STATE_MISSING`), so an older backup can never be restored over later effects.

## 4b. Tenant Bill source (`tenant_source.py`)

The Tenant Bill sits in the main EMS portal, not the EB helper, and the portal has no server PDF: it
renders the bill in the browser. The owner chose an HTTP check with a browser only for the download.
Binding it is optional: `tenant_config_path` in a `UAT_PORTAL` config points at the private Tenant
config (`config/energygrid.tenant.example.json`); without it Tenant Bill stays UNBOUND.

- **Daily check (HTTP, no browser).** One sign-in with the stored credential, then one LIST call. The
  sign-in must succeed for an enabled account, and the private list claim must name that same user and one
  of its roles (`EG_TENANT_CLAIM_ACCOUNT_MISMATCH` otherwise). The list asks for one page larger than the
  inventory ceiling; the returned count must equal the rows returned (`EG_TENANT_LIST_INCOMPLETE`). Every
  row must belong to the configured tenant. Only `released` rows are candidates.
- **Identity and name.** The printed Invoice No. is the source identity (`<Invoice No>.pdf`); the invoice
  date is the first day of the billing cycle, so the name follows the billing month:
  `AUG 2026 - EnergyGrid - Tenant Bill - <Invoice No>.pdf`.
- **Render (only in `acquire`, only for an admitted bill).** A headless browser signs in through the
  reviewed login, opens the Tenant Bill tab and that row's preview, and saves the preview's own download
  (`bill.pdf`). The render must request exactly that row id (`EG_TENANT_RENDER_ROW_MISMATCH`), and the PDF
  text, read through its ToUnicode maps, must show the row's Invoice No. (`EG_TENANT_PDF_INVOICE_MISMATCH`).
  The render needs Playwright, so the run uses the runtime venv Python. A bill must be on
  the portal's first table page to be rendered (`EG_TENANT_RENDER_ROW_NOT_VISIBLE`).
- **Portal buttons.** The portal changed its page in December 2026, and both pages are read. The row's first
  button is an unnamed icon (old) or "view bill" (new); any other text, or a name that is only in the button's
  label, is refused with `EG_TENANT_RENDER_ROW_NOT_VISIBLE`. The preview's download is its one button named
  "Download". Only when the row's button was the old unnamed icon may it also be the right one of the lowest
  pair of unnamed icons, and only after 20 seconds without a "Download", inside the one deadline: until the
  preview opens, two icons of the table page could be taken for that pair. A preview with neither is refused with
  `EG_TENANT_RENDER_DOWNLOAD_UNEXPECTED`. If either reference comes back for a bill that is on the portal's
  first table page, look at the names of these two buttons first: the portal has probably changed them again.
- **Credential.** The existing DPAPI-protected credential file is read in memory by a child PowerShell
  process. The pair is never put in an environment variable, a command line, a file or a log, and the
  browser never inherits it.

All Tenant endpoints, the list claim, the service headers and the credential path are private
configuration. Failures use the closed `EG_TENANT_*` support references.

## 5. Filenames and destinations (owner requirement)

- The user-facing downloaded archive and the Drive title use the stored v4 display name `MMM YYYY - EnergyGrid - <EB Bill|Tenant Bill> - <original portal filename>`
  (owner naming decision, UAT Stage B), for example
  `AUG 2026 - EnergyGrid - EB Bill - 2026-08-26_ACCOUNT_00001.pdf`. The month is applied exactly once.
- User-facing archive: `<named_archive_root>/<EB Bill|Tenant Bill>/<display name>`, the exact
  archive bytes, published with no-replace semantics and re-hashed. An identical existing copy is kept; a
  different file at that name is never overwritten and HOLDs that invoice's Drive step
  (`EG_NATIVE_NAMED_ARCHIVE_CONFLICT`). A transient I/O failure is `RETRY_LATER`. It is a precondition of
  every Drive seal or adoption. The internal immutable `archive_root` identity stays `YYYY-MM-DD.pdf`.
- Drive: both bill types go into the folder of the bill's own year, below one parent folder. The year is the one in the
  display name, never the day of arrival. The settings can keep the bills up to a year in the parent folder itself
  ([the daily guide, section 3.4](native_daily_claude_free.md#34-the-folder-of-a-year-version-2-of-the-question)).
  No folder is created. Collisions are guarded by the precheck: a same-name file is adopted only when its
  bytes are identical; otherwise the invoice HOLDs and nothing is overwritten, renamed or duplicated.
- Google Drive for desktop syncs `drive.synced_parent_folder` with the parent folder. For a folder shared with the
  account, add it to My Drive as a shortcut; Drive for desktop then mirrors it under
  `G:\.shortcut-targets-by-id\<folder id>\<folder name>`. The Core creates the file there once (exclusive create, never
  overwrite), and Google's own sync client uploads it.

## 6. Trust model

- Nothing a caller says about Drive is evidence. Each Drive step names a listing that the Core itself recorded from the
  Drive Verify workflow, and VERIFIED needs Google's own SHA-256 ([the daily guide, section
  3](native_daily_claude_free.md#3-google-side-verification-c2-c3)).
- The bytes are written by the Core and uploaded by Google's sync client. The local mirror is hashed too, which relies
  on Drive for desktop serving the Drive copy.
- A later record with a different outcome for an already VERIFIED intent is kept as evidence and moves the intent to
  HOLD (v4 rule).

## 7. Configuration (`config/energygrid.native_uat.example.json`)

Closed shape, every key required. Paths (including `named_archive_root`) must be absolute, local (no
UNC), free of reparse points and outside the Git checkout (and the main checkout of a worktree). Modes:
`UAT_SYNTHETIC` (`synthetic_root`) or `UAT_PORTAL` (`portal_config_path`, the existing private dual-stream
config used to build the reviewed direct-HTTP adapters). `UAT_PORTAL` alone accepts one optional key,
`tenant_config_path` (section 4b), with the single-stream portal config only. There is no production mode. `gmail` is
`{account, to: [one recipient], subject_prefix, attach_pdf}` with `attach_pdf: false`, and `drive.mode` is `LOCAL_SYNC`; any other value is refused. The folder settings of `drive` are in [the daily guide, section 2](native_daily_claude_free.md#2-daily-configuration-block). `effect_ceiling` caps sealed Drive
dispatches and sealed notifications (0 to 20) for the whole database. The real recipient and folder IDs
belong only in the private config, never in this public repository.

## 8. Tests

- `tests/test_native_bridge.py`: the Core's steps, the way the daily run takes them, on fakes of n8n, Google Drive and
  Drive for desktop: both streams, newer bills, hand-filed files, crashes, wrong files, notifications, ceilings,
  settings and command line.
- `tests/test_native_daily.py`: the whole daily run, its listings, its emails and its reports.
- `tests/test_native_year_folders.py`: the folder of the bill's own year, the wait for it, the pre-check and `drive-verify`.
- `tests/test_latest_bill_admission.py`: which bill is the latest, and what is refused.
- `tests/test_production_hardening.py`: sections 4c and 4d.
