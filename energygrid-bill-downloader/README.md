# Energy@Grid daily bill downloader

**Status (25 Dec 2026):** the [Claude-free daily run](docs/native_daily_claude_free.md) is live every day at
11:30 SGT on the owner PC, for EB Bills and Tenant Bills, since 19 Oct 2026. The daily
[clean-up of old run records](docs/run_log_retention.md) is live at 19:30 SGT since 20 Oct 2026. The other daily
paths below (browser, direct HTTP, native connector, dual-stream v3) are earlier designs, and no scheduled task starts
them; the live run reuses their direct-HTTP and browser code to fetch the bills.

Deterministic Windows downloader for the Energy@Grid tenant portal. The normal
runtime is Python 3.14.x plus pinned Playwright and a freshly created browser
context. It inventories the complete available bill list, validates PDFs, and
publishes each new bill exactly once to a private archive.

This project is intentionally self-contained under this directory. It does not
add AutoCount integration or recurring LLM use. The legacy browser source uses
the selectors in `energygrid_bill_downloader/portal.py`; all tests use local
synthetic sources. The dual-stream v2 repository path includes a bounded direct
HTTP adapter and optional loopback email delivery, but requires no runtime n8n
dependency; its inactive workflow export lives at the repository root.

## Direct-HTTP MVP daily path (DL-XB-199 G3-101)

The Owner-fixed MVP daily path is deterministic direct HTTP: one LIST for the
privately configured X-Boundaries tenant identifier, then a FETCH of each listed
bill that is not already archived, the existing PDF validation, no-replace
publication and state reconciliation, and a privacy-minimal loopback alert on a
terminal failure. It uses no browser, no Playwright, no AI and no fallback, and
never enumerates tenants. Select it with `"source": "direct_http"` in the private
configuration (shape: `config/energygrid.direct_http.example.json`, placeholders
only); the endpoint identity and tenant identifier stay in that private file and
never reach a log, stdout or alert. A broken HTTP contract fails closed with a
bounded `EG_HTTP_*` / `EG_INVENTORY_*` reference and an alert, and the case is
reopened for scoped discovery. Details, the fail-closed reference table, the
single-run lock and the alert contract are in `docs/runbook.md`.

The browser source below remains the legacy default when `source` is absent.

## Dual-stream v4 native connector UAT path (EnergyGrid #226 V3 G1)

`python -m energygrid_bill_downloader.native_cli` drives the v4 Core through a stepwise protocol in
which a Claude session performs the native Google Drive and Gmail connector calls and the Core seals,
verifies and records each one. It was used until 19 Oct 2026, and the Claude-free daily run replaced it; see
`docs/native_connector_bridge.md`.

## Claude-free daily run (EnergyGrid #226 V3 G1)

`python -m energygrid_bill_downloader.native_cli daily --config <private native config with daily>` runs
the same v4 Core with no model: acquire, the Core-written Google Drive for desktop copy verified by
Google's own SHA-256 through an authenticated loopback n8n Drive Verify workflow, at most one owner email
per notification through n8n, then status. A Windows task runs it through the locked, no-argument
`runtime/scheduler/egdaily.ps1.template`. Live since 19 Oct 2026. See `docs/native_daily_claude_free.md`.

Run-evidence retention (#257): `runtime/maintenance/energygrid_retention.py` keeps clean daily run folders
for 90 complete SGT days, then prunes only independently proven clean runs. It archives every incident
privately with SHA-256 readback and rotates `egdaily.log` without truncating it. Dry run by default; the
task template ships disabled. Live on the owner PC since 20 Oct 2026, with `-Apply`. See `docs/run_log_retention.md`.

## Dual-stream v3 path (EnergyGrid #226 G3)

The `energygrid.runtime.v3` configuration separates `EB_BILL` and `TENANT_BILL`.
Daily work is a planned sequence of deterministic core commands sequenced by
the bounded Claude supervisor: `acquire` (complete inventory, one unique latest
per stream, canonical PDF below `EB Bill/` or `Tenant Bill/`, never a backfill),
`drive-intent`, `drive-upload` / `drive-reconcile` (exact bytes to Google Drive
through the inactive n8n "EnergyGrid - Drive Upload" workflow using one
pre-generated Drive file ID per operation) and `deliver` (email only after
`DRIVE_VERIFIED`). `DRIVE_VERIFIED` requires the reserved file ID, folder,
canonical name, MIME type, the exact seven appProperties, size and a SHA-256 or
MD5+size checksum read back from Google; size alone or an HTTP 200 never counts.
Google Drive for desktop and filesystem `DRIVE_STAGED` are retired; historical
`DRIVE_STAGED` rows are preserved and frozen. The combined v2 `run`/`list` is
retired. See [the v3 contract](docs/v3_claude_n8n_drive_contract.md).

Tenant Bill production admission remains `UNBOUND` pending accepted #227
evidence. No endpoint, discriminator, or date format is inferred. The committed
`config/energygrid.dual_stream.example.json` is an inert v3 shape with both
streams and both Drive folder bindings unbound and all private paths as
examples.

Email dispatch is backed by SQLite. The runner durably creates `PENDING_SEND`
and atomically writes a one-time dispatch marker before its single webhook
request. A crash, timeout, invalid response, or lost result becomes
`DELIVERY_OUTCOME_UNCERTAIN`; ordinary runs never resend that invoice. The n8n
Data Table is secondary evidence and does not provide transactional uniqueness
or send permission. See the [EnergyGrid runbook](docs/runbook.md) and the
[inactive invoice-delivery workflow notes](../n8n-workflows/README.md).

`migrate-state` plans are read-only unless `--apply` is explicitly supplied.
With a v3 config it migrates v1 or v2 state to v3 in one backed-up transaction.
Any migration of a real private database and any classification of historical
PDFs require a separate reviewed handoff; repository tests use synthetic data
only. The 08:00 +08:00 Scheduler XML remains disabled. Repository changes do
not register a task, contact Energy@Grid, stage real files, import a workflow,
or send email.

## Install and configure

Use a dedicated Python 3.14.x environment. Install the pinned package and
provision Chromium separately with the official Playwright mechanism:

```powershell
python -m pip install --requirement requirements.txt
python -m playwright install chromium
```

Copy `config/energygrid.example.json` to a private path outside the checkout.
The final PDF archive may be outside the checkout or under the checkout-relative
private root `_MandarinGallery\`. SQLite state, temporary downloads, logs, and
browser cache must be absolute paths outside the checkout and must not overlap.
The archive and temp root must be on the same local Windows volume. The archive directory must exist before a run; the program creates only private runtime parents.
Set `account_identity` in the private JSON to the exact intended tenant/account
identity. It is operational configuration, not a credential: it is required,
is not a CLI option, is never written to logs, and must remain outside this
repository. The committed example contains only a replace-me placeholder.

Inject `ENERGYGRID_USERNAME` and `ENERGYGRID_PASSWORD` only at runtime through
an approved host mechanism. They are never accepted as CLI arguments, stored in
the config, or written to logs. Do not use a persistent browser profile or
`storage_state` file.

## CLI

Run a reconciliation or a non-downloading inventory from this directory:

```powershell
python -m energygrid_bill_downloader run --config <EXTERNAL_CONFIG_JSON>
python -m energygrid_bill_downloader list --config <EXTERNAL_CONFIG_JSON>
python -m energygrid_bill_downloader list --config <EXTERNAL_CONFIG_JSON> --headed
```

Supported overrides are `--archive-root`, `--state-path`, `--temp-root`,
`--log-root`, `--timeout-seconds`, `--max-attempts`, and `--headed`. The CLI has
no browser-install, profile, credential, or live-debug options.

Exit `0` means `NO_NEW_BILLS`, `DOWNLOADED`, or `ALREADY_PRESENT`; `10` means a
retryable network/download failure; `20` means action is required for login,
layout, PDF, archive, or state; `64` means invalid CLI/configuration or a
missing runtime dependency. `NO_NEW_BILLS` means the complete portal inventory
reconciled without new publication, not that the portal contained zero bills.

## Runtime contract

- A fresh browser context is created for every run and closed on exit.
- Credentials are read only from `ENERGYGRID_USERNAME` and
  `ENERGYGRID_PASSWORD`; cookies, session storage, headers, traces, screenshots,
  and persistent profiles are not retained.
- The portal filename is the identity after NFC normalization and casefolding.
  A duplicate normalized filename or unsafe Windows filename fails closed.
- SQLite outside the checkout is the durable manifest. It stores filename
  identity, first/last discovery time, archive time, byte size, SHA-256, status,
  error class/time, attempt count, and completion source; it stores no PDF data.
- A download is saved below an owned UUID-shaped temp directory, checked for a
  non-empty `%PDF-` header and terminal `%%EOF`, hashed, and moved with
  Windows `MoveFileExW` without replacement. The final file is revalidated
  before the manifest is committed.
- The program never silently overwrites a different existing file. It removes
  only owned temp directories after successful cleanup checks.

## Runtime layer

The operational layer that starts this application on the production Windows host is
source-controlled under `runtime/`, and `runtime/README.md` is its directory-level
contract: the deployed package, the launcher parameter surface, the exit bands, the
launcher-root entry classes, the installation transaction, and the launcher-root write
authority.

The "approved host mechanism" the credential paragraph above refers to is now the
source-controlled DPAPI import in `runtime/launcher_lib.ps1`. That behaviour is written
down rather than assumed, so no application behaviour changes: the application still reads
only `ENERGYGRID_USERNAME` and `ENERGYGRID_PASSWORD` from its environment. The private
credential artefact, its path, and the identity it is bound to stay on the host and are
never committed.

## Tests

The suite is standard-library `unittest` plus browser-backed tests against a
local `ThreadingHTTPServer` fixture. The direct-HTTP path is covered by
`tests/test_direct_http.py` against a loopback synthetic bill service that plants
canary values and asserts none reaches a log, stdout or alert. It requires no Energy@Grid credentials or
authenticated network call:

```powershell
python -m unittest discover -s tests -v
```

The fixture covers successful and failed login, pagination, empty inventory,
idempotency, duplicate/unsafe identities, failed and malformed downloads,
publication conflicts, state/file disagreement, temp recovery, selector drift,
and log redaction. CI installs Chromium and runs this suite on Windows only.

## Controlled live handoff

The repository implementation does not contact the live portal, create the
eventual archive, provision a host, install a browser on a host, or register a
Task Scheduler job. Before unattended scheduling, a separately approved
validation must run a headed `list`, confirm the observed selectors and complete
pagination, perform a controlled download/backfill, verify idempotency, and
review private archive/state/log results. The scheduler file is an inert design
template only; it contains no account, password, start time, or secret-loading
implementation.
