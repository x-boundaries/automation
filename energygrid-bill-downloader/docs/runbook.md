# Energy@Grid bill downloader runbook

**Status (25 Dec 2026):** the [Claude-free daily run](native_daily_claude_free.md) is live every day at 11:30 SGT
since 19 Oct 2026, for EB Bills and Tenant Bills. The dual-stream v3 and v2, browser and direct-HTTP sections
below describe earlier daily paths that no scheduled task starts; the live run reuses their direct-HTTP and browser
code to fetch the bills.

This project is a deterministic, local Windows utility. Its legacy browser path
inventories the settled EB Bill results table; its direct-HTTP path uses a
bounded configured source. The repository-only dual-stream v2 successor adds
separate EB Bill and Tenant Bill seams, local Drive staging, and a one-shot
loopback email handoff. Tenant Bill remains unbound pending accepted #227
evidence. The project does not use recurring LLM calls or AutoCount.

## Repository and private runtime boundary

The checkout contains code, synthetic fixtures, tests, documentation, and example
configuration only. The final PDF archive may be outside the Git checkout or
under the checkout-relative private root `_MandarinGallery\`. SQLite state,
temporary downloads, logs, and the Playwright browser cache must be outside the
Git checkout and on the same local Windows volume as the archive. The program
rejects arbitrary in-checkout archive/runtime paths and overlapping paths.

The eventual archive target is an owner-controlled path such as
`C:\XB\_MandarinGallery\Utilities\EnergyGrid`. The example config is a shape
only; it is not a live configuration and contains no credential values.

## Claude-free daily run (#226 V3 G1)

The full contract is [native_daily_claude_free.md](native_daily_claude_free.md). Operator summary:

- Cadence: Windows Task Scheduler at 11:30 SGT (live since 19 Oct 2026; disabled template
  `task-scheduler/energygrid_daily_native.task.example.xml`, same interactive user) -> the installed,
  admin-write locked `runtime\egdaily.ps1` (no arguments) -> `native_cli daily` with its own
  `runtime\config\native.daily.json` -> one monitor report through the unchanged `egmonitor.cmd` when the
  run says `SUBMIT`. The classic `native.json` used by `egnative.cmd` is never edited (`af84e547` refuses a
  config with `daily`).
- Drive: the Core writes the synced copy; VERIFIED needs Google's own `sha256Checksum` from the n8n Drive
  Verify listing, exact metadata and the local mirror. md5 or size alone never verify. Once a state has
  run with `daily` (even an IDLE run), this code requires that verification under every config (latched);
  the installed `af84e547` code does not read the latch.
- Email: optional, at most one attempt per notification through the n8n Owner Email workflow; UNKNOWN and
  HOLD are never resent. An undelivered or uncertain FAILURE notice withholds the monitor report, so the
  monitor's 14:00 missed-report alert fires.
- Never restore the state file, the notification store or the outbox from a backup: the outbox dispatch
  markers and the n8n claim are what stop a second email, and a restore removes protection.
- Before the first `daily` against the production state, `native_cli daily-preflight` must answer PASS (no
  PENDING or SEALED notification, every VERIFIED bill already notified, n8n healthy, both probes and Google
  SHA-256 for the latest bills). It is **stateful**: it can add provenance tables, records one listing row
  and file, and runs live n8n PROBE and Drive Verify executions. Never run it under a read-only grant.
- Order: owner UAT on the unmerged candidate in an inactive slot, owner acceptance, fresh final V3 G2,
  then merge and promotion; no merge or 11:30 enable is needed for UAT (contract section 9.1).
- That order was completed on 19 Oct 2026, and the first `daily` has run, so only the fix-forward below applies.
- Rollback before the first `daily` on the production state: deactivate the two workflows and keep (or
  re-enable) the WORK-profile Claude task on the unchanged `af84e54` launcher. After it, the Claude task is
  **not** a rollback: recovery is fix-forward, running `daily` once by hand after the cause is fixed, and
  during a Drive Verify outage new bills wait unfiled and visible to the monitor (contract sections 9.2
  and 9.3, owner decision `D1`).

## Dual-stream v3 contract: Claude, n8n Google Drive, deterministic core (#226 G3)

The full contract is [v3_claude_n8n_drive_contract.md](v3_claude_n8n_drive_contract.md).
Operator summary:

- Cadence: Windows Task Scheduler (disabled template) -> `claude_supervisor.ps1` ->
  pinned standalone Claude Code CLI -> `egcore.cmd` (eleven exact commands) ->
  installed `launcher.ps1` -> Python core. Claude only sequences commands; business
  success comes from the supervisor's own final `status`.
- Drive: exact PDF bytes go to Google Drive through the inactive n8n
  "EnergyGrid - Drive Upload" workflow, credential type `googleDriveOAuth2Api`
  with `customScopes=true` and exactly `https://www.googleapis.com/auth/drive`.
  Every operation reserves one pre-generated file ID (`files.generateIds`), frozen
  in SQLite before any upload dispatch; every create and retry uses that ID.
- `DRIVE_VERIFIED` needs the reserved ID, folder, name, MIME, the exact seven
  appProperties, size and a SHA-256 (preferred) or MD5+size checksum. No checksum:
  HOLD `EG_DRIVE_VERIFICATION_UNAVAILABLE`. Email waits for `DRIVE_VERIFIED`.
- Uncertainty: a lost upload result becomes `DRIVE_UPLOAD_UNCERTAIN`; the next
  reconcile reads the reserved ID first, then both conflict searches. A retry is
  authorised only by the core, only in a later run, at most twice in total.
- Migration: `migrate-state` with a v3 config plans by default; `--apply` backs up,
  then migrates v1 or v2 to v3 in one transaction. Historical `DRIVE_STAGED` rows
  are preserved and frozen; an open `DRIVE_STAGE` operation holds the migration.
- Private setup (later, separate authority): Google credential binding, the manual
  "EnergyGrid - Drive Destination Setup" run, the private v3 config, `drive-bind
  --apply`, Drive and email Header Auth tokens, Claude install and DPAPI token
  custody, supervisor install, controlled E2E, then Scheduler registration (disabled).

## Dual-stream v2 repository contract (G3 #226/#228) - historical

#226 G3 supersedes the local Drive stage and the combined `run` below; this section
is retained as historical evidence. `config/energygrid.dual_stream.example.json`
is now the v3 shape. The earlier closed v2 shape had example paths
are examples, both source streams are `UNBOUND`, Drive is unbound, and its
loopback delivery path is a placeholder. Copying or editing the example does
not bind a source, Drive folder, webhook, or credential.

For every production-bound stream, a run must finish both stream inventory
attempts before any acquisition, archive, Drive, or email effect. Each complete
inventory must have one unique candidate on its maximum admitted ISO date; older
candidates are not backfilled. Archive names are deterministic:
`EB Bill/YYYY-MM-DD.pdf` and `Tenant Bill/YYYY-MM-DD.pdf`. The Tenant Bill
adapter stays `UNBOUND` until Web accepts a #227 terminal contract. Synthetic
same-family HTTP, distinct HTTP, and browser seams do not change production
admission.

The local Drive-for-desktop stage copies and verifies exact PDF bytes at the
canonical stream path. `DRIVE_STAGED` is the MVP sink result. It proves the
local mirrored copy and hash, not remote cloud confirmation.

Email uses an opaque delivery ID saved in SQLite. Before the only webhook POST,
SQLite stores `PENDING_SEND` and atomically sets a write-once dispatch marker.
After that marker, timeout, process failure, lost or malformed response, and
ambiguous acceptance become `DELIVERY_OUTCOME_UNCERTAIN`; ordinary Scheduler
runs never send again. `DELIVERED` also never sends again. The n8n Data Table is
secondary evidence; its Get and Insert are not atomic and do not authorise sends.
The inactive export accepts exactly one `metadata` text field and one validated
PDF field, stores no success/error execution payload, sends once with retry
disabled, records a bounded outcome, then responds.

The repository migration code and fixtures cover additive SQLite v2 migration
without reading or changing private live state. `migrate-state` defaults to a
read-only plan. The `--apply` option writes a local state database and is not
part of this repository-only handoff. The four historical PDFs remain
unclassified until a separate authority supplies private evidence; tests use
synthetic fixtures only. The Scheduler template stays disabled at 08:00
`+08:00`; no task is registered here.

The shared lower-case UUID RunId flows from the one-shot supervisor through the
launcher and Python metadata to the delivery webhook. The inactive workflow
contains no live webhook path, Header Auth binding, sender, recipient, SMTP
credential, Data Table ID, or instance ID. Import, credential binding,
activation, source contact, private-state migration, Drive staging, and email
remain separate actions requiring their own authority.

## Runtime prerequisites

- Windows host with Python 3.14.x.
- The `playwright` version pinned in `requirements.txt`, installed in the approved
  runtime. The live runtime may lag this pin until the owner approves a
  re-provision, which runs both install commands in the project README.
- Chromium provisioned separately with the official Playwright mechanism. The
  daily job does not install packages or browsers.
- An external JSON config copied from `config/energygrid.example.json` and
  adjusted to already-created private paths.
- Runtime-only `ENERGYGRID_USERNAME` and `ENERGYGRID_PASSWORD` environment
  values supplied by a later approved host mechanism. Values must not be stored
  in this repository, in the config JSON, in CLI arguments, or in logs.
- `account_identity` set in the private JSON to the exact intended tenant/account
  identity. It is required operational data, not a credential, and must not be
  passed on the CLI or written to logs.

The repository implementation does not provision a password manager profile,
browser profile, cookies, storage state, or scheduler credentials.

## Commands

From the project directory:

```powershell
python -m energygrid_bill_downloader run --config <EXTERNAL_CONFIG_JSON>
python -m energygrid_bill_downloader list --config <EXTERNAL_CONFIG_JSON>
python -m energygrid_bill_downloader list --config <EXTERNAL_CONFIG_JSON> --headed
python -m energygrid_bill_downloader login-diagnostic --config <EXTERNAL_CONFIG_JSON>
python -m energygrid_bill_downloader navigation-diagnostic --config <EXTERNAL_CONFIG_JSON>
python -m energygrid_bill_downloader download-preflight-diagnostic --config <EXTERNAL_CONFIG_JSON>
```

For `run` and `list` the only supported command-specific options are `--headed`,
private root overrides, `--timeout-seconds`, and `--max-attempts`. A normal `run`
downloads every listed row and then publishes what is new (see
[Download-first production path](#download-first-production-path)). `list`
performs login, the EB Bill tab selection, one Search and the inventory, but
never downloads and never writes state. Because an invoice's name exists only
once it is downloaded, `list` cannot know whether a listed bill is already
archived: any listed row therefore makes `list` report `ACTION_REQUIRED` (exit
`20`) with `present_count` `0`, rather than success. A live results table that
shows only its header is not `NO_NEW_BILLS`: it fails closed as
`PORTAL_LAYOUT_CHANGED` (`EG_NAV_RESULTS_HEADER_ONLY`) until a real empty-state
contract is separately evidenced. `NO_NEW_BILLS` is reported only when an
inventory is genuinely empty, which the live portal path currently never
produces.

`login-diagnostic` accepts `--config` and nothing else. It rejects `--headed`,
every private root override, and every timeout or attempt override, because its
headed mode and its bounds are fixed properties of the operation rather than
choices. It runs the canonical login sequence up to and including exactly one
real Login submit, observes a fixed allowlist of public-safe counts and booleans
for at most a further 60 seconds, and stops. It reaches no Billing Manager click,
EB Bill, account selection, Search, inventory, pagination, download, publication,
archive, or state behaviour, and it creates no state, log, temp, or archive
artefact. Its result is one JSON document with schema
`energygrid.login_diagnostic.v2`, carrying `status`, `classification`,
`authentication_outcome`, `navigation_status`, `submit_dispatched`,
`submit_outcome`, the pre- and post-submit observations, and
a bounded `support_ref` when the result is not complete.
`authentication_outcome` is exactly `AUTHENTICATED`, `REJECTED`, or
`AUTHENTICATION_UNPROVED`, and `navigation_status` is always `NOT_TESTED`
because the diagnostic never tests business navigation. The superseded
`energygrid.login_diagnostic.v1` identifier is historical only: it reads
evidence written by an earlier build and is never emitted now. It exits `0` only when an
authorised classification is positively established, `20` on any fail-closed or
insufficient-evidence result, and `64` on a configuration, dependency, or argument
contract failure; it never exits `10`.

Exit statuses:

- `0`: `NO_NEW_BILLS`, `DOWNLOADED`, or `ALREADY_PRESENT`.
- `10`: retryable network or download failure after bounded retries.
- `20`: login/layout/PDF/archive/state action is required.
- `64`: invalid CLI/configuration or missing runtime dependency.

The JSON console summary contains only the run identifier, aggregate counts,
status, and generic failure classes. Local JSONL logs contain the same
privacy-minimised operational fields. They do not contain credentials, cookies,
headers, tokens, PDF contents, or exact private filenames.

A run that ends on a caught application error appends exactly one terminal
`run_failed` event to the local JSONL before returning its usual status and exit
code. The event is evidence, not a new status, and carries only the run
identifier, the phase, the status, and a `support_ref` code. The code identifies
which checkpoint failed, so a `PORTAL_LAYOUT_CHANGED` run can be told apart at,
for example, `EG_LOGIN_SEMANTICS_ACTIVATION_NOT_APPEAR` (the accessibility gate
never appeared) versus `EG_LOGIN_POST_ACTIVATION_NOT_READY` (the gate opened but
the Login control was hidden or disabled). A failure this build does not
recognise records `APP_ERROR_UNCLASSIFIED`. The underlying exception text is
never written to the log, the console, or any filename, so quote the
`support_ref` when escalating rather than looking for a message.

Each step of the login sequence carries its own code, so a failed login is
attributable to portal navigation, the semantics activation dispatch, the Login
entry click, the username entry, the password entry, the login submission, or
the authenticated landing. A visible portal rejection still takes precedence
over all of them and records `EG_LOGIN_PORTAL_REJECTED`. Evidence written before
those steps were told apart records the retired
`EG_LOGIN_REQUIRED_CONTROL_UNRESOLVED` instead: no current build emits it, and it
narrows a failure only to that login sequence as a whole.

Authentication and business navigation are separate contracts, and their codes
say which one failed. A successful login means only that the authenticated
landing was positively proven, from the exact `EMS` witness together with an
exact zero count for every retained login control, accessibility gate and
rejection. Billing Manager is not part of that proof. A login that cannot prove
the landing records `EG_LOGIN_AUTHENTICATION_UNPROVED`. Evidence written while
Billing Manager was still treated as the login postcondition records the retired
`EG_LOGIN_BILLING_MANAGER_WAIT_FAILED`: no current build emits it.

Since DL-XB-199 the live portal serves one surface after login, and production
navigation never clicks EMS, Billing Manager, a link, or a tenant selector. It
selects the exact accessible `tab "EB Bill"` (zero clicks when it is already
selected; otherwise exactly one click, after which EB Bill must read selected and
`Tenant Bill` must not), proves exactly one visible configured account witness
outside the results table, resolves the exact `button "Search"` on the bounded
recovery ladder and clicks it exactly once, and then settles on exactly one role
`table`. A dispatch whose outcome is uncertain is terminal and is never retried.
The production navigation codes are:

| Code | What it means |
| --- | --- |
| `EG_NAV_EB_BILL_TAB_NOT_READY` | The exact EB Bill tab was absent (including a link-only EB Bill), duplicated, contradictory or never actionable. Nothing was clicked. |
| `EG_NAV_EB_BILL_TAB_DISPATCH_UNCERTAIN` | The one tab click raised; it is never sent again. |
| `EG_NAV_EB_BILL_TAB_UNPROVED` | The tab was clicked once but EB Bill selection never became proven, or was lost before inventory completed. |
| `EG_NAV_ACCOUNT_WITNESS_UNPROVED` / `EG_NAV_ACCOUNT_WITNESS_AMBIGUOUS` | The configured account text was not visible exactly once outside the results (absent, shown only inside rows, a different account shown, or shown more than once). Search was not clicked. |
| `EG_NAV_SEARCH_NOT_READY` / `EG_NAV_SEARCH_DISPATCH_UNCERTAIN` | Search never became ready, or its one click raised. |
| `EG_NAV_PAGE_TOPOLOGY` | The browser context did not hold exactly the one bound page. |
| `EG_NAV_RESULTS_UNSETTLED` | The results never settled into one role table with a header row and exactly one Download button per invoice row. |
| `EG_NAV_RESULTS_HEADER_ONLY` | The settled table had a header and no invoice rows. |
| `EG_NAV_RESULTS_PAGINATION_PRESENT` | A `Next page`, `Next`, `Previous page` or `Load more` button or link was present. It was never clicked. |
| `EG_NAV_RESULTS_ROWCOUNT_CONTRADICTORY` | The table's `aria-rowcount` contradicted the rendered rows. |
| `EG_NAV_RESULTS_ROW_IDENTITY_INVALID` | A row's private identity was empty, duplicated, oversized or unreadable. |
| `EG_NAV_RESULTS_SAFETY_CEILING` | More invoice rows than `inventory_safety_ceiling`. |
| `EG_NAV_RESULTS_INVENTORY_CONSUMED` | A second inventory was attempted on the same portal instance; Search is never re-sent. |

The historical link-route references `EG_NAV_BILLING_MANAGER_NOT_READY`,
`EG_NAV_BILLING_MANAGER_DISPATCH_UNCERTAIN`, `EG_NAV_EB_BILL_NOT_READY`,
`EG_NAV_EB_BILL_DISPATCH_UNCERTAIN` and `EG_NAV_RESULTS_ROUTE_UNPROVED` are
retired: they still read older evidence, and no current build emits them.
`EG_NAV_EMS_ENTRY_NOT_READY` and `EG_NAV_EMS_ENTRY_DISPATCH_UNCERTAIN` are now
reachable only from the separate `navigation-diagnostic`, which still observes
the historical EMS route and is deliberately unchanged; a production `run` or
`list` never records them.

`login-diagnostic` does not actuate EMS at all. It observes the surface after
the submit and stops there, and can never record any `EG_NAV_` code. Use it to
tell a credential or landing problem from a navigation problem: if the
diagnostic proves the landing but a `run` reports an `EG_NAV_` code, the
credentials are fine and the single surface itself has drifted.

`navigation-diagnostic` is a separate direct-Python, headed-only operation that
still observes the historical EMS / Billing Manager / EB Bill link route; it is
known to be stale against the live single surface and is not used by production
navigation. It
loads and validates the external config but does not run production preflight,
create a logger, clean temporary files, open StateStore, reconcile inventory,
download, publish, or invoke the normal `run` path. It calls the canonical
`login()` exactly once, requires one context page and one frame, allows one
exact actionable `button / EMS` click, and then observes only the fixed EMS,
Billing Manager, and EB Bill role/name pairs. Billing Manager and EB Bill are
never normally clicked. The operation uses one 60-second monotonic deadline
with checkpoints at 0, 250, 1000, 5000, 10000, 30000, and 45000 milliseconds;
each waiting yield is capped at 1000 milliseconds.

Every invocation that reaches the handler emits one
`energygrid.navigation_diagnostic.v1` JSON document. Its fixed public-safe
keys are `schema`, `status`, `result`, `authentication_proven`,
`ems_dispatch_attempted`, `ems_dispatch_uncertain`, `pre_ems`, and `post_ems`;
an action-required document also carries a bounded `support_ref`. The nested
evidence contains only capped page/frame and control counts, fixed roles and
names, visibility/enabled/trial-actionability booleans, route-changed,
same-origin, and existing EB Bill route-proof booleans. URLs, query strings,
portal text, customer/account values, exception text, cookies, tokens,
screenshots, traces, HAR, and storage state are never emitted. Invalid output
evidence is replaced by a fully unobserved `OUTPUT_REJECTED` document.

The direct diagnostic is not in the runtime launcher's `run | list |
login-diagnostic | download-preflight-diagnostic` allowlist. It is an
offline/controlled evidence tool only;
this implementation does not authorize a live portal session, production run,
retry, selector correction, deployment, or Scheduler action.

`download-preflight-diagnostic` (DL-XB-199 G2-083 / G3-084) is the fixed
headless no-Download pre-dispatch diagnostic. It accepts `--config` and nothing
else, and it is reachable through the runtime launcher as a fixed `-Command` so
the existing credential boundary is reused. It loads and validates the config,
performs the canonical login and the production inventory (one EB Bill tab
selection and one Search), and then runs the one shared production pre-dispatch
proof over every row in order, stopping at the first failing row. That proof is
the same code a production Download runs before its dispatch: the latch, the row
handle, the whole frozen surface re-proof on the bounded ladder, and the final
one-shot row-identity recheck. The diagnostic never clicks Download, never
enters a download wait, never clicks pagination, Tenant Bill, EMS, Billing
Manager or a link, takes no screenshot, trace, HAR or storage state, and never
retries. It does not run production preflight, create a logger, clean temporary
files, open StateStore, create a run directory or reconcile, so it creates no
state, log, temp or archive artefact. When every row passes, the portal latches
so it can never dispatch a Download afterwards.

It prints exactly one `energygrid.download_preflight_diagnostic.v2` JSON
document and nothing on stderr (the superseded
`energygrid.download_preflight_diagnostic.v1` is no longer emitted or
accepted). The keys are always `schema`, `status`,
`result`, `support_ref`, `download_dispatched` (always `false`),
`inventory_count`, `rows_passed` and `failure`. `result` is one of
`PREFLIGHT_ALL_ROWS_PASSED`, `PREFLIGHT_ROW_FAILED`, `CONFIGURATION_FAILED`,
`LOGIN_FAILED`, `INVENTORY_FAILED`, `INVENTORY_EMPTY`, `UNEXPECTED_FAILURE` or
`OUTPUT_REJECTED`. The two `PREFLIGHT_` results are a complete observation
(`status` `DIAGNOSTIC_COMPLETE`, exit `0`); everything else is `ACTION_REQUIRED`
with exit `20`, except `CONFIGURATION_FAILED` which exits `64`. It never exits
`10`. `support_ref` carries an existing bounded reference only for
`CONFIGURATION_FAILED`, `LOGIN_FAILED`, `INVENTORY_FAILED` and
`UNEXPECTED_FAILURE`, and is `null` otherwise. A failed row is described by
`failure`: `row_ordinal`, one of 36 closed `reason_code` values, its owning
`last_checkpoint` (one of `HANDLE`, `TOPOLOGY`, `TAB_STATE`, `ACCOUNT_WITNESS`,
`RESULTS_SURFACE`, `SNAPSHOT_COMPARE`, `CONTROL_RESOLVE`, `CONTROL_VISIBLE`,
`CONTROL_ENABLED`, `CONTROL_ACTIONABLE`, `ROW_IDENTITY_RECHECK`),
`window_expired` (true only when a bounded recovery window ran out),
`not_ready_looks`, a coarse `elapsed_bucket`, the Download `control` evidence
(`count_bucket`, `visible`, `enabled`, `trial_actionability`) and, only for
`SNAPSHOT_MISMATCH`, a `snapshot` comparison of booleans and one changed-row
count, and, only for `RESULTS_ROW_DOWNLOAD_COUNT`, a diagnostic-only
`surface_scan` (below). Row text, filenames, account text, URLs, digests and
exception text are never emitted. Invalid output is replaced by one fixed
`OUTPUT_REJECTED` document.

Schema `energygrid.download_preflight_diagnostic.v2` (DL-XB-199 G3-092)
supersedes `energygrid.download_preflight_diagnostic.v1`. The top-level
document keys are unchanged; the only change is the one additional `failure`
key `surface_scan`, which is `null` for every reason except
`RESULTS_ROW_DOWNLOAD_COUNT`. For that reason it is an exact closed object of
five keys:

- `offending_surface_row_ordinal`: the zero-based position, among the
  non-header role rows the whole-table surface scan saw at the final such look,
  of the row whose Download-control count was not exactly one; a plain integer
  `0 <= n < MAX_INVENTORY_CEILING`.
- `offending_download_count_bucket`: exactly integer `0` or string `>1`, never
  `1`.
- `surface_row_count_equal_frozen`: whether that look's role-row count equalled
  the frozen surface length.
- `offending_witness_looks`: how many consecutive tail looks saw the identical
  `(ordinal, bucket)` witness; a plain integer `1..not_ready_looks`.
- `offending_row_changed_between_looks`: true iff two looks that recorded this
  reason saw differing `(ordinal, bucket)` witnesses.

`row_ordinal` keeps its meaning: the zero-based inventory handle being proven.
`offending_surface_row_ordinal` is a different value on purpose, so
`row_ordinal` `1` with `offending_surface_row_ordinal` `3` is valid. The
enrichment is evidence only: it reuses the existing single Download-control
count read of each row and adds no Playwright read, click, wait or reorder, so
every predicate, check order, recovery window, latch and dispatch boundary is
unchanged. It carries only a bounded integer, a fixed bucket and booleans. The
validator is exact and closed: a missing, extra, mistyped (including a boolean
for an integer), out-of-range or wrongly placed value rejects the whole
document as `OUTPUT_REJECTED`, and a `v1` document or validator never admits a
`v2` document.

The launcher source admits the command, but an installed launcher keeps its
earlier allowlist until a separately authorised republish, re-admission and
`ValidateOnly` accept the new launcher bytes. Because the document is now `v2`,
any installed launcher, checkout or live-diagnostic bundle built for `v1`
(including its frozen result validator and classifier, which reject a `v2`
document) must be newly reviewed, rebuilt, republished and re-admitted before a
future live diagnostic. Committing it grants no live diagnostic, credential
use, deployment, retry or Scheduler authority.

### Future live-session diagnostic authority boundary

Any future live diagnostic requires a separate Web authority binding all of the
following before the process starts: the exact reviewed Repair-1 H/T/base (or
the exact merged authority), the exact reviewed diagnostic command, and exactly
one OS process/session. That authority is consumed at process start regardless
of success/failure/crash/interruption/configuration failure. One authority
permits at most one EMS dispatch, zero Billing Manager dispatches, zero EB Bill
dispatches, zero production `run` actions, and zero Scheduler action.

Evidence is limited to the fixed diagnostic schema. Do not collect or publish
screenshots, traces, HAR files, storage-state exports, raw URLs, portal text,
customer/private evidence, or any automatic retry under the same authority.
This documentation boundary grants no live authority; a later live session
must bind a new reviewed authority explicitly.

## Direct-HTTP MVP daily path (DL-XB-199 G3-101)

The Owner-fixed MVP daily path is deterministic direct HTTP. It uses no browser,
no Playwright, no AI and no fallback of any kind:

```text
Task Scheduler -> installed launcher.ps1 (-File) -> python -m energygrid_bill_downloader run
  -> LIST (configured tenant only) -> FETCH (listed, not-yet-archived bills only)
  -> PDF validation -> no-replace publication -> state -> privacy-minimal alert on failure
```

The legacy browser source (`source: browser`, the default when `source` is
absent) is unchanged and is not reachable from a `direct_http` run.

### Private configuration

`config/energygrid.direct_http.example.json` shows the shape with placeholders only.
The private copy sets `"source": "direct_http"` and a `direct_http` object with
exactly `list_url`, `fetch_url` and `tenant_id`. These are the private interface
identity: they live only in the host's private configuration and are never
logged, printed, alerted or committed. `tenant_id` is the Owner-supplied
X-Boundaries identifier from X-Boundaries' own account records. The runtime never
enumerates, searches or inspects any other tenant. `portal_url` and
`account_identity` are not used by this source.

The request bodies are fixed: LIST sends `{"tenant_id": <configured>}`; FETCH sends
`{"filename": <listed>, "tenant_id": <configured>}`. These field names are the
protocol vocabulary and must be confirmed against the private G2 evidence before
the first live `list` (see "Later live steps"). A wrong field name fails closed
(`EG_HTTP_LIST_REJECTED` or `EG_HTTP_STATUS_UNEXPECTED`); it never widens scope.

### Frozen contract and fail-closed references

A LIST response must be status 200, `Content-Type: application/json`, complete
framing (`Content-Length` or chunked), at most 4 MiB, valid JSON with no repeated
key, top-level exactly `{success, files}`, `success` exactly `true`, and a
non-empty `files` array no longer than `inventory_safety_ceiling`. Every row is
exactly `{date, filename, tenant_id}`, all strings, with `tenant_id` exactly equal
to the configured value. Filenames pass the existing Windows filename rules and
must end in `.pdf`; duplicate normalised names fail. A bill already recorded as
archived that is missing from the inventory fails the whole run before any FETCH.

A FETCH response must be status 200, correctly framed, non-empty, at most 32 MiB,
and pass the existing PDF validation before it leaves its owned temp directory.
Redirects are never followed and ambient proxies are ignored.

| Support reference | Meaning | Exit |
| --- | --- | --- |
| `EG_HTTP_LIST_REJECTED` | LIST answered with a bare message (the invalid-tenant shape) | 20 |
| `EG_HTTP_LIST_NOT_SUCCESS` | `success` was `false` | 20 |
| `EG_HTTP_LIST_SCHEMA_DRIFT` | top-level shape changed (including paging/cursor/total keys) | 20 |
| `EG_HTTP_LIST_ROW_SCHEMA_DRIFT` | a row's keys or value types changed | 20 |
| `EG_HTTP_LIST_TENANT_MISMATCH` | a row carried any other tenant identifier | 20 |
| `EG_HTTP_LIST_EMPTY` / `EG_HTTP_LIST_CEILING` | empty inventory / above the safety ceiling | 20 |
| `EG_HTTP_LIST_CONTENT_TYPE` / `EG_HTTP_LIST_MALFORMED_JSON` / `EG_HTTP_LIST_OVERSIZE` | LIST body contract broken | 20 |
| `EG_INVENTORY_FILENAME_UNSAFE` / `EG_INVENTORY_DUPLICATE_FILENAME` | listed name refused | 20 |
| `EG_INVENTORY_KNOWN_BILL_MISSING` | an archived bill disappeared from the inventory | 20 |
| `EG_HTTP_TLS_REFUSED` | certificate or TLS failure (identity drift; never retried) | 20 |
| `EG_HTTP_REDIRECT_REFUSED` / `EG_HTTP_STATUS_UNEXPECTED` | any 3xx; any 4xx except 429; 501/505; any non-200 2xx | 20 |
| `EG_HTTP_FRAMING_INCOMPLETE` / `EG_HTTP_FETCH_EMPTY` / `EG_HTTP_FETCH_OVERSIZE` | FETCH body contract broken | 20 |
| `EG_HTTP_TRANSPORT_EXHAUSTED` | connection error, timeout, 429 or 500/502/503/504 on every attempt | 10 |
| `EG_RUN_ALREADY_ACTIVE` | another run holds the single-run lock (`RUN_IN_PROGRESS`) | 10 |
| `EG_RUNTIME_FAILURE` | any unforeseen runtime failure (`RUNTIME_FAILURE`); nothing about it is printed | 20 |

Only the transport row is retried, at most `max_attempts` times per operation,
inside the source. Nothing is retried after a contract violation, a tenant
mismatch, an invalid filename, an invalid PDF or a ceiling breach. Retries rewrite
only an owned temp file, so they can never duplicate a publication.

### Acquisition, publication and rerun semantics

Phase 0 validates the whole inventory and decides which bills need a FETCH, and
writes nothing. Phase A fetches and validates every needed bill into its own owned
temp directory; the first failure stops dispatch and nothing is published or
recorded. Only after every needed bill is acquired does Phase B publish with the
existing no-replace move and record state. An existing archive file is never
fetched again: it is proven present (or a conflict) by the existing rules. An
immediate rerun therefore performs one LIST, zero FETCH and zero publication; it
may update `last_seen_at_utc`, exactly as the existing state contract does.

Direct-HTTP `list` requires a pre-existing compatible current-version state
database in a pre-existing state directory. Missing, unreadable, corrupt, older,
newer or incompatible state fails closed with `STATE_INCONSISTENT` (exit 20),
before any source request. WAL-format databases and `-wal`, `-shm` or `-journal`
companions are refused; list does not perform recovery or migration. SQLite is
opened with an encoded `mode=ro` URI, query-only access and memory temp storage.

`list` performs Phase 0 only and reports `pending_count` (exit 0 when nothing is
pending, 20 when a `run` would fetch). It never fetches, publishes, mutates the
archive or state records/schema, or traverses, cleans or creates the temp root.
Preflight creates no operational directories, including state, temp and the
optional browser-cache parent. The precise exceptions to "never writes" are
approved privacy-minimal logging (SafeLogger may create its approved log root),
stdout and process exit, and the existing non-blocking lock's open/lock/unlock/
descriptor-close operations. Its inert file may be created or persist only in
the pre-existing state directory. No list branch sends a failure notification.

Normal `run` retains writable preflight, state creation and accepted schema
initialisation/migration, stale owned-temp cleanup, acquisition, publication,
reconciliation, failure notifications and the existing retry/idempotency rules.

For final status-200 LIST and FETCH responses, the production HTTP parser admits
the whole raw header section before email parsing: exact CRLF records and an
explicit empty CRLF terminator, ASCII token field names immediately followed by
colon, no folding, and only SP, HTAB, visible ASCII or opaque obs-text values.
Only SP/HTAB are framing whitespace. Exactly one decimal Content-Length or one
case-insensitive `chunked` Transfer-Encoding is required. Duplicate, combined,
mixed or missing framing is rejected. Every parsed field must correspond in
order to the raw ledger, with only physical CRLF and leading post-colon SP/HTAB
removed; decoder state must match before any body read. Malformed final framing
closes the connection with terminal `EG_HTTP_FRAMING_INCOMPLETE`, without retry.
Interim `100 Continue` headers remain subject to the existing parser behavior;
the final 200 response must independently pass admission. Strict chunk framing
and the LIST 4 MiB / FETCH 32 MiB body ceilings remain in force.

### Single-run exclusion

`run` and `list` take a non-blocking OS lock on `energygrid.run.lock` in the
private state directory before touching the source, state, archive or temp root.
The kernel releases it when the process exits or dies, so there is no stale-lock
state to clean up; the file itself is inert. A second run exits 10 with
`RUN_IN_PROGRESS` and touches nothing. Task Scheduler's `IgnoreNew` covers
scheduled re-entry; the lock covers a manual run overlapping a scheduled one.

### Failure alert

**Dormant since #288 T1 (20 Nov 2026): it has no consumer.** The n8n alert ingress
it posted to (`energygrid_alert_ingress.workflow.json`) was retired, and every owner
notification is now email. Keep the private config's `alert` object unset (the same
holds for the legacy Claude supervisor's `alert` setting). The live daily path
(`native_cli daily`) never sends this alert; its failures reach the owner through the
Core's FAILURE emails and the run monitor (`native_daily_claude_free.md` section 5).
Removing the feature is a later EnergyGrid code round. The text below records how it
behaved.

When the private config carries an `alert` object, a failing `run` sends one POST
to a loopback-only URL (127.0.0.1, localhost or ::1), formerly consumed by the n8n
alert ingress. The `energygrid.alert.v1` payload carries only
`schema, event, timestamp, run_id, stage, status, support_ref, exit_code, counts,
attention_required`. An optional header credential is read from the environment
variable named by `alert.auth_token_env`; the value is never logged. Delivery is
one bounded attempt; the outcome is logged as `alert_delivered` or `alert_failed`
and never changes the run's status or exit code. `list` never alerts.

Not covered by this alert: a launcher preflight failure (exit 70) and a private
configuration that cannot be parsed (exit 64) happen before the application can
read its alert settings. Task Scheduler's last-run result records both; the Owner
must check it after any change to the host.

### Launcher preconditions that still apply

The launcher's position 10 is source-aware. `direct_http` requires its block and the four
path keys; `dual_stream` requires schema `energygrid.runtime.v2` and the top-level
`streams`, `drive`, and `delivery` blocks. The application owns nested config validation.
An absent `source` keeps the historical browser key set; any other value fails. The
launcher still requires the private browser cache (position 13) and the DPAPI credential
(positions 19-21), and injects the four process-scoped variables including the shared
RunId. The direct-HTTP and dual-stream application adapters do not read the browser
credential, but removing the launcher's established gates requires a separate Owner/Web
decision.

### Known MVP limitations (accepted or pending decision)

- `list_url` / `fetch_url` accept `http://` as well as `https://`, because the observed
  interface's scheme is private evidence; an `http://` endpoint carries the tenant
  identifier and bill bytes in clear text and skips TLS identity checking.
- Launcher preflight failures (exit 70) and configuration failures (exit 64) are not
  alerted; check Task Scheduler's last-run result.
- Whether Task Scheduler's `ExecutionTimeLimit` also terminates the Python child is
  unverified. An orphaned child would keep the run lock, and later starts would report
  `RUN_IN_PROGRESS` (alerted, without attention required) until it exits.
- (Historical, the ingress is retired.) The n8n ingress answered after Telegram (`responseMode: lastNode`); a Telegram send
  slower than the runtime's 5-second alert timeout is logged as `alert_failed` although it
  was delivered. The product result is unaffected either way.
- If the provider ever ages bills out of LIST, `EG_INVENTORY_KNOWN_BILL_MISSING` fails
  every run by design until the case is reopened.

### Breakage response

A fail-closed reference in the contract table means the interface changed. Do not
retry beyond the next scheduled run, do not edit the contract locally and do not
switch to the browser. Preserve the private archive, state and logs, and reopen the
EnergyGrid case for scoped DELTA discovery.

## Download-first production path

This section describes the legacy browser source (`source: browser`). The direct-HTTP
MVP path above does not use it.

DL-XB-199 (G2-076, as adjudicated by Web). A normal `run` works in two phases.

**Phase A -- acquire every row first.** The portal inventories the one settled
results table exactly once per run and returns opaque row handles that carry an
ordinal only: no filename, row text or digest. Rows are downloaded in table
order, each into its own owned temporary run directory. Before every Download
attempt, including every retry, the whole frozen surface is re-proven: one
page, EB Bill still selected, the account witness, no pagination sentinel, and
the exact ordered row snapshot. Row identity is a private per-session keyed
digest of each row's normalised accessible text; the text, the digest and the
key never leave the portal object. The invoice name is learned only from the
browser's suggested filename after a successful Download and is then validated
with the existing filename rules. No state row is written and nothing is
published until every row has been acquired and every normalised filename key
has proven unique.

- A positively observed browser download failure or save failure retries only
  that row, up to `max_attempts`.
- An uncertain dispatch -- the click raised, no download event before the
  timeout, a popup/new page, or EB Bill selection lost -- is a non-retryable
  `DOWNLOAD_FAILED`. The portal latches and no later row is dispatched.
- Any row reorder or text drift before a Download latches the portal
  (`PORTAL_LAYOUT_CHANGED`) with no later Download.
- A different suggested filename for the same row across attempts latches
  (`PORTAL_LAYOUT_CHANGED`).
- One terminal row stops all later dispatch and skips Phase B. The summary keeps
  `inventory_count` at every observed row, reports `downloaded_count` and
  `present_count` as `0`, and counts `failure_count` only for the row that
  actually failed; undispatched rows are not additional failures.
- An unsafe suggested filename, or two rows whose names normalise to the same
  filename key, fails the whole run before any state write or publication.
- Identical PDF bytes under different filename keys are both valid. There is no
  cross-key hash identity and no scan of other state rows.

**Phase B -- filename-keyed reconciliation.** Each acquisition is reconciled
with the existing rules: an existing valid archive counts as present and the
fresh download is discarded; a missing archive with a same-key recorded hash is
repaired only when the fresh hash matches (a mismatch stays `ARCHIVE_CONFLICT`
and keeps its evidence directory); a first-time name is published no-replace,
revalidated and recorded; an existing valid file without state becomes
`PRESENT_RECONCILED`. State schema v1 is unchanged.

A rerun therefore downloads every row again but publishes nothing new. For an
already `ARCHIVED` row it leaves `status`, `sha256`, `byte_size`,
`archived_at_utc` and `completion_source` unchanged; `last_seen_at_utc` may
advance under the existing observational bookkeeping. Every owned temporary run
directory is removed on success and on every failure or interruption, except
the one retained same-key repair conflict; a hard kill is covered by the
existing stale-temp cleanup.

Logs, summaries and errors carry fixed messages, statuses and counts only: never
row text, digests, keys, row handles, suggested filenames, account text, page
addresses, or invoice/customer/account values.

Each `invoice_failure` event additionally carries `row_ordinal` (the failing
row's bounded table ordinal) and, when the failure is a pre-dispatch proof
failure, `preflight_reason` and `preflight_checkpoint` from the same closed
36-reason / 11-checkpoint vocabulary as `download-preflight-diagnostic`
(DL-XB-199 G2-083). The fields are never required, so logs written by an earlier
build stay valid; every value is validated before it is logged and an invalid
value is omitted rather than coerced. Status, exit code, summary, `run_complete`
and `run_failed` are unchanged. The diagnostic-only `surface_scan` and its
fields never enter `invoice_failure` or any normal run log. Any strict external run-log collector that
rejects unknown keys must be updated to admit these fields before it is used on
a later run.

**Result completeness is a pre-Scheduler gate.** The pagination sentinels and
the `aria-rowcount` check are inspection-only safety guards for the currently
observed surface (four invoice rows, no pagination control). Their absence does
not prove that a larger future history cannot be virtualised, lazily rendered
or paged by another mechanism.

`PRE_SCHEDULER_RESULT_COMPLETENESS_EVIDENCE_REQUIRED=YES`

Normal Scheduler enablement stays blocked until Web accepts positive evidence
that the production inventory cannot silently omit invoices when history grows
beyond the observed rows. This does not block a separately authorised,
controlled production proof on the current surface.

## Controlled first validation

Before unattended scheduling, the owner must separately approve and perform the
following sequence:

1. Validate the private directories and browser provisioning on the Windows host;
   only the checkout-relative `_MandarinGallery\` archive exception is allowed,
   while state, temp, logs, and browser cache remain outside the checkout.
2. Inject runtime credentials through the approved host mechanism.
3. Run a headed `list` only, inspect the aggregate result, and confirm the login,
   EB Bill tab, account witness, Search, results-table, download-button and
   no-pagination contracts against the live portal. `list` downloads nothing, so
   it cannot confirm filenames. Where the login step itself is what needs
   evidence, `login-diagnostic` is the narrower first move: it stops at the
   submit and reports what the portal rendered.
4. Run a controlled `run` and inspect the resulting archive, state record, and
   aggregate logs. Confirm no existing file was overwritten and no owned
   temporary run directory remains.
5. Re-run `run` to verify semantic idempotency (every row downloaded again,
   nothing new published, archived integrity fields unchanged) and then
   reconcile any remaining history from the portal before scheduling.
6. Scheduling additionally requires the accepted result-completeness evidence
   described under [Download-first production path](#download-first-production-path).

The first controlled backfill should use the same complete-inventory `run`, not
a date cutoff. The observed portal history begins in May 2026; archive all
available safe PDFs, review conflicts and state/file disagreements, repeat the
run for idempotency, and schedule only after that review is complete.

Those steps are later live-system gates. This repository implementation run did
not contact the portal, use live credentials, download a bill, create the target
directory, provision Chromium, or create a Scheduled Task.

## Runtime launcher installation and validation

The source-controlled runtime layer lives under `runtime/`, and `runtime/README.md` is its
directory-level contract. Every mutating step below is a live-system action requiring
separate explicit current-turn approval. Describing a step here is not authority to perform
it.

### Deployment and update flow

1. The implementation pull request is reviewed and merged.
2. Under owner control, the deployed checkout is updated to the reviewed commit.
3. Run `install_or_update_launcher.ps1 -ValidateOnly` and inspect its JSON. It mutates
   nothing.
4. Obtain explicit current-turn owner approval for the mutating install, naming the launcher
   root and the operation.
5. Run the installer for real. It prepares and verifies every staging file with no
   destination mutation, classifies each destination, publishes the library before the entry
   script, publishes and reads back the manifest inside the same transaction, re-verifies the
   complete package, and only then accepts. Any pre-acceptance failure triggers
   installer-owned reverse-order rollback. On a clean host every member is absent and none of
   them uses `File.Replace`.
6. Run `launcher.ps1 -ValidateOnly` to confirm runtime binding, security expectations, and
   configuration reachability on the host, in a context equivalent to the unattended job.
7. Scheduling remains blocked. Task Scheduler registration, headed validation, and any live
   run each require their own separate approval.

Every subsequent update repeats steps 2 to 6. There is no in-place edit path, and no step in
which a human edits the installed launcher directly.

### Validating in a context equivalent to the unattended job

`launcher_root_not_writable_by_run_principal` is evaluated against the access token of the
process actually running the launcher. Validating from an elevated prompt, or under any
account other than the one the unattended job uses, therefore exercises a principal the job
will not use: such a run may legitimately fail, and a pass obtained that way proves nothing
about the job. Run step 6 under the same account and the same elevation state as the
scheduled job.

The operator supplies `-AuthorisedLauncherRootWriteSid` from the launcher root's intended
administrative ownership on that host, as one or more exact security identifier strings. It
is recorded with the other private deployment state, outside Git. This runbook names the
requirement and carries no value. The parameter is the only route by which the set reaches
the launcher: there is no default, no environment-variable form, and no file it is read
from.

A run principal holding `SeTakeOwnershipPrivilege` or `SeRestorePrivilege` fails that check
by construction, so `LocalSystem` is not a candidate unattended run principal for
`launcher.ps1`. The design does not require a dedicated account: separation by account and
separation by elevation within one account are both permitted deployments.

Both launcher-root write checks passing on the production host is owner-verified evidence
recorded against the implementation criteria. It is never a claim made by the offline test
suite, which cannot observe production host state.

### Migration from the current server-only launcher

Four concerns are kept separate and must not be confused with one another.

- **Installer transaction backup cleanup** is automatic and post-acceptance. The installer
  reaps only the preimage backups it created, only after the whole package has been accepted,
  and reports a bounded status if a redundant backup could not be removed.
- **Migration recovery holding** is an owner action. The recovery copy lives at an
  owner-controlled private location that resolves outside both the launcher root and the
  deployed checkout. It is never committed, this repository records no default or example
  value for it, and no committed script gains a parameter for it.
- **Launcher functional validation** is `launcher.ps1 -ValidateOnly` run against the real
  host, which is the first evidence that the new package actually functions. A byte-for-byte
  hash comparison of the installed members does not establish that.
- **Later separately authorised recovery-copy retirement or restoration** is a distinct
  gate. It is never an automatic consequence of a passing validation, and a failed validation
  is never automatically converted into an unreviewed rollback mutation.

The ordering matters more than the mechanism.

1. Under owner control, record the SHA-256 of the installed launcher and of the historical
   in-root rollback artefact, privately on the host.
2. The historical in-root rollback artefact predates the reserved residue contract and does
   not satisfy it, so it remains Class C and the launcher fails closed while it is present.
   That is the correct behaviour for an unrecognised file beside the launcher, and it is not a
   reason to widen the residue parser to accommodate one historical artefact.
3. Under a separate approval, create the recovery copy at the approved private holding path.
   Never overwrite an existing destination: an unexpectedly present destination means the
   holding path was not what the operator believed it was.
4. Re-read the external copy from disk, hash it, and confirm it equals the recorded
   accepted-preimage SHA-256 exactly. This verification happens **before** the in-root
   artefact is removed.
5. A copy that cannot be created or cannot be verified is treated as no copy at all. The
   migration then fails closed: the in-root artefact is left untouched, `launcher.ps1
   -ValidateOnly` is not run, and the sequence stops for owner attention.
6. Only after that positive verification, and only under a separate approval naming the
   artefact, may the in-root artefact be removed. Confirm it is absent afterwards.
7. Run `launcher.ps1 -ValidateOnly` and confirm every check passes. The verified external
   copy still exists throughout this step, and that is the point of the ordering.
8. Only after step 7 passes does the external copy become eligible for retirement. Removing
   it is a separate owner-controlled cleanup action. If step 7 fails, the sequence stops with
   the copy retained and nothing restored; any restoration requires separate owner authority
   that must first define the complete safe pre-migration topology it is restoring.

Retaining a verified copy preserves the option to recover. It performs no restoration and
asserts no automatic recovery.

## One-shot supervisor boundary

The repository-only one-shot supervisor is a separate Windows PowerShell 5.1 control
boundary. It has no live authority by itself and fixes the operation to `run`. Its mandatory
parameters are `LauncherPath`, `ExpectedLauncherSha256`,
`ExpectedLauncherLibrarySha256`, `ConfigPath`, `PythonExe`, `CheckoutRoot`,
`CredentialPath`, `BrowserCachePath`, `ExpectedBranch`,
`AuthorisedLauncherRootWriteSid[]`, `LogRoot`, `EvidenceRoot`, `RunId`, and
`TimeoutSeconds` (`1..3600`). Filesystem inputs are local absolute paths; UNC, device,
control-character, embedded-double-quote, invalid-hash, invalid-RunId and oversized
serialised inputs are rejected before launcher creation. The launcher must be the fixed
`launcher.ps1` identity beside `launcher_lib.ps1`, and both expected SHA-256 values are
verified before any process is created. The supervisor never opens the credential, parses
the private configuration, or executes the launcher during input validation.

Containment is creation-time containment: an unnamed Job Object is configured with
kill-on-job-close and no active-process, CPU, memory, breakaway or job-time ceiling. The
launcher is created suspended through `STARTUPINFOEX` and the Job Object attribute list,
before its initial thread can run. Standard input, output and error use three anonymous
pipes; only the three launcher-side stream handles are inherited. Supervisor drain workers
count bytes through fixed 64-KiB buffers and retain zero raw `stdout`/`stderr` bytes. A
resume is attempted exactly once, only after the create-new INTENT has been flushed with
`Flush(true)` and the control-state gate remains healthy. A failed or late durability
operation closes that gate and never reopens it.

`TimeoutSeconds` covers the contained launcher and descendant lifetime. Timeout,
interruption, resume anomaly, membership/configuration failure, or another post-create
infrastructure failure closes the gate, calls `TerminateJobObject` once with the fixed
termination code, and performs bounded accounting/reap. Polling is bounded to 100 ms;
there is no infinite wait. Reap is confirmed only by a successful final Job Object query
showing `ActiveProcesses == 0`; closing a handle or observing a launcher exit is not proof.
If terminal accounting cannot be established, the result remains `AMBIGUOUS`. No retry is
permitted.

The durable evidence pair is `<RunId>.intent.json` and `<RunId>.outcome.json`. Both are
UTF-8 without BOM, one JSON object plus LF, create-new, exclusive while written, and
flushed durably. OUTCOME carries the SHA-256 of the exact committed INTENT bytes, or null
when INTENT was not committed. Evidence contains only bounded control/accounting fields,
the positive application-child Boolean and observation elapsed milliseconds, byte counts,
reap state, launcher exit code, and the fixed start verdict. Raw stdout/stderr, credentials,
credential lengths, cookies, private command lines, private environment, private paths,
customer content and exception bodies are never published. Evidence retention is 30 days
pending separate operator disposition; the supervisor performs no cleanup.

Start verdicts are conservative. `NOT_STARTED_PROVEN` requires a durable pre-creation
rejection or the accepted launcher-only accounting predicate (`TotalProcesses == 1`,
baseline and terminal accounting valid, `ActiveProcesses == 0`, no positive application
observation, and no containment/evidence contradiction). `STARTED_PROVEN` requires a
positive local `Win32_Process` observation matching the live launcher parent, normalized
Python image and exact canonical application command line, consistent accounting with at
least one descendant, valid durable INTENT/OUTCOME and confirmed reap. Everything else is
`AMBIGUOUS`; a missed observer is not negative proof. Launcher exit 70, a launcher-failure
log, missing application log, or stream content alone never proves `NOT_STARTED_PROVEN`.

This section does not grant later authority. Repository implementation is separate from
deployment, Credential import, `ValidateOnly`, a REAL run, and Scheduler registration.
Each of those actions requires its own explicit current-turn authority and exact target;
the supervisor implementation supplies no retry or escalation path.

## Recovery guidance

`ARCHIVE_CONFLICT`, `STATE_INCONSISTENT`, `PORTAL_LAYOUT_CHANGED`, and
`ACTION_REQUIRED` are fail-closed states. Preserve the private archive, state
database, log, and any owned temporary run directory; diagnose the generic
support reference and inspect the local files under owner control before retrying.
The program only removes UUID-shaped operation directories that it owns under the
configured temporary root. It never cleans unrelated files.

If a bill is listed but the final file is missing while the manifest says it was
archived, the next controlled run (which downloads every row) repairs it only
when the newly validated content has the recorded SHA-256. A different content hash becomes
`ARCHIVE_CONFLICT`. If the final file exists without a state row, a valid PDF is
hashed and recorded as `PRESENT_RECONCILED`; an invalid file is not silently
replaced.

## Later Task Scheduler handoff

#226 G3: the template's action now runs the installed `claude_supervisor.ps1` with
`-File` and one private `-SettingsPath`; the task never invokes `launcher.ps1`,
Python or Claude directly. Success is the supervisor's exit 0, returned only when its
final deterministic `status` is terminal, has no outstanding uncertainty and is
`NO_WORK` or `COMPLETED`. The policy below is unchanged.

`task-scheduler/energygrid_daily.task.example.xml` is the inert, reviewed task shape
first introduced for the direct-HTTP MVP (DL-XB-199 G3-101): absolute Windows PowerShell 5.1 path,
the installed `launcher.ps1` through `-File` (which preserves the launcher's exit
code; a `-Command` wrapper reports 0 when the script cannot load), a non-elevated
`LeastPrivilege` run principal with a stored password so the DPAPI credential
import works, `MultipleInstancesPolicy` `IgnoreNew`, a hard `ExecutionTimeLimit`
of 30 minutes, `StartWhenAvailable`, and `Enabled=false`. `-AuthorisedLauncherRootWriteSid`
is passed as ONE comma-separated argument: `-File` binds it as a single string and
the launcher splits it. Before G3-101 that single string was refused, so every
multi-trustee set failed position 16 under the scheduled invocation.

`task-scheduler/register_task.example.ps1` is intentionally non-operational. A
separate current-turn approval is required before any scheduler registration,
account selection, environment-secret loading, or live headed validation.
Scheduler enablement is also blocked by
`PRE_SCHEDULER_RESULT_COMPLETENESS_EVIDENCE_REQUIRED=YES` until Web accepts the
result-completeness evidence.
