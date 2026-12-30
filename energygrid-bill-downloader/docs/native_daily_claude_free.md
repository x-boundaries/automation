# EnergyGrid Claude-free daily run (#226 V3 G1)

Status: source design and offline build for Web #226:6233858196 (owner-adopted Toolkit V3 three-role
governance). It carries the historic G1 discovery (#226:6233468958) and the C1-C9 design challenge
(#226:6233675384, Web adjudication #226:6233801525) into code. **It authorises no live effect.**

**Live state (29 Dec 2026):** live. Task `\XB\EnergyGrid Daily Bills Native` runs every day at 11:30 SGT since
19 Oct 2026 (section 10.2), since 29 Dec 2026, 12:53 SGT from the installed copy `6764b9b` (section 11.3). The copy
before it, `83a0762`, was installed on 25 Dec 2026 because the portal had changed its buttons, and the older copy
`298fed8` could not fetch the Tenant Bill that day. A run by hand the same evening fetched, filed and emailed that bill
once. Both newer copies read the old and the new portal page
([section 4b](native_connector_bridge.md#4b-tenant-bill-source-tenant_sourcepy) of the Core's page). New bills are filed
in Drive, checked by Google's SHA-256 and emailed once each, since 26 Dec 2026, 16:04 SGT in the shared email design
(section 11.1), and since 27 Dec 2026, 17:35 SGT with its newest drawing code (section 11.2).
The Claude task the daily run replaced is deleted. Sections 9 and 10 stay as the record of the switch-over.

**Still to come:** the next real bill, filed by the installed copy `6764b9b` with one email (section 11.3, step 6). The same
bill is the first one in the new email design (sections 11.1 and 11.2).

**Built, not live yet:** every bill goes into the folder of its own year (sections 2, 3.4 and 4.2). This page describes that
version. The live workflows and the installed copy `6764b9b` do not know years: until the live steps of sections 11.4 and
11.5 are done, every bill still goes into the one fixed folder, with the settings file `native.daily.json`.

## 1. Outcome

The normal daily run uses no model:

    Windows Task Scheduler (11:30 SGT, same interactive user)
      -> egdaily.ps1 (fixed paths, no arguments, admin-write locked)
      -> python -m energygrid_bill_downloader.native_cli daily --config <private native config>
           acquire (EB direct-HTTP, Tenant HTTP + Playwright render; latest only, no backfill)
           Drive steps: LOCAL_SYNC write by the Core, then Google-side verification through n8n
           owner email: at most one attempt per notification through n8n
           status
      -> egmonitor.cmd <run folder> (unchanged reporter; the run monitor alerts by email, #288 T1)

Every decision is made by the Core (`native_bridge.py`, `native_notify.py`). The daily runner
(`native_daily.py`) only drives its functions in a bounded loop and talks to two authenticated loopback n8n webhooks
through `n8n_loopback.py`. The v4 SQLite schema, the state path and every dependent store (notifications, provenance,
backfill) are unchanged and reused.

## 2. Daily configuration block

The private native config (`energygrid.native.v4.config.v1`) carries the key `daily`. Without it only `init-uat`,
`make-synthetic-fixture`, `acquire`, `status` and the operator commands of the Core's page work; nothing can be filed or
sent. The daily config is its **own file**, `runtime\config\native.daily.year-folders.json` (`native.daily.json` belongs to
the copies before the year folders):

```json
"daily": {
  "schema": "energygrid.native_daily.v1",
  "runs_root": "<absolute private path: EG_HOME\\data\\runs>",
  "drive_reader_account": "<the Google account the n8n Drive credential is bound to>",
  "n8n": {"port": 5678, "token_file": "<absolute private path>", "header_name": "X-EnergyGrid-Monitor-Key"},
  "verify_window_minutes": 20,
  "verify_poll_seconds": 60,
  "run_deadline_minutes": 75
}
```

The key `drive` says where the bills go, for both bill types:

```json
"drive": {
  "account": "<owner of the Drive folder>",
  "mode": "LOCAL_SYNC",
  "parent_folder_id": "<the folder that holds the folder of each year>",
  "year_folder_path": "{YYYY}",
  "synced_parent_folder": "<that same folder on this PC, as Drive for desktop shows it>",
  "bills_in_parent_until_year": "2026"
}
```

- `parent_folder_id` and `year_folder_path` must be the same as the two constants of **Plan Year Folder** in Drive Verify
  (section 3.4). An answer with others is refused.
- `bills_in_parent_until_year`: the last year whose bills lie loose in the parent folder. It is a year as text or `null`;
  anything else, or no such key, is refused at the start. A bill of a later year always goes through the question for its
  year, and never falls back to the parent folder when its folder is missing. It is `2026` for the live step
  ([section 11.5](#115-the-program-files-each-bill-in-the-folder-of-its-year-not-live-yet)), and `null` after
  [section 11.6](#116-later-the-setting-for-the-loose-bills-is-emptied). Do not change it at any other time.

Refusals at load (closed shape, nothing coerced):

- `drive.mode` must be `LOCAL_SYNC` and `gmail.attach_pdf` must be `false` (status-only mail). Both are refused with any
  other value in every config, with or without `daily`.
- `year_folder_path` is 1 to 4 plain folder names with `/` between them and `{YYYY}` for the year. `..`, a backslash, a
  drive letter and a name that ends in a dot or a blank are refused.
- The old keys `folder_ids` and `sync_folders` are refused, so this version cannot start with the settings of the one before.
- `verify_window_minutes` 1..60, `verify_poll_seconds` 15..300, `run_deadline_minutes` 10..150 and the
  window must fit inside the deadline. With an 11:30 start the run ends at about 12:45 at the latest, well before the
  monitor's 14:00 SGT deadline.
- `header_name` matches `X-[A-Za-z0-9-]{1,60}`; `port` 1..65535; paths are absolute, local and outside the
  checkout, as for every other native path.

The n8n host is fixed to `127.0.0.1` and the webhook paths are fixed in code:
`/webhook/xb-energygrid-drive-verify-v1` and `/webhook/xb-energygrid-owner-email-v1`. The client sends no
proxy-derived traffic (an empty proxy map), follows no redirect, bounds the response size and times out.
C1: both new webhooks reuse the existing `httpHeaderAuth` credential of the run monitor (same host
principal), so `token_file` is the monitor's token file and `header_name` its header.

## 3. Google-side verification (C2, C3)

### 3.1 Drive Verify wire contract

Request (exact keys):

```json
{"schema": "energygrid.drive_verify.request.v1", "nonce": "<32 lowercase hex>"}
```

The workflow takes **no** query input. Its folder id is fixed in the workflow. It runs Drive v3
`about.get?fields=user(emailAddress)` and `files.list` with
`q = '<folder>' in parents and trashed = false`, `supportsAllDrives=true`,
`includeItemsFromAllDrives=true`, `pageSize=1000` and
`fields=nextPageToken,incompleteSearch,files(id,name,mimeType,parents,size,sha256Checksum,md5Checksum,trashed,shortcutDetails)`,
following `nextPageToken` for at most 20 pages. Answer (HTTP 200):

```json
{"schema": "energygrid.drive_verify.response.v1", "nonce": "<echo>", "folder_id": "<fixed folder>",
 "reader_account": "<emailAddress>", "complete": true, "pages": 1, "incomplete_search": false,
 "next_page_token_present": false,
 "files": [{"id": "...", "name": "...", "mimeType": "application/pdf", "parents": ["<folder>"],
            "size": "48211", "sha256Checksum": "<hex>", "md5Checksum": "<hex>", "trashed": false}]}
```

`complete` is true only when the last page had no `nextPageToken` and no page reported
`incompleteSearch`. File objects are passed through as Google returned them (only the listed fields). Any
other status, a malformed body, a refused request (header auth) or a proxy-marked request (section 6) is
not a listing.

This is version 1: it lists the parent folder itself. The program asks it for a bill of a year up to
`bills_in_parent_until_year`; the installed copy `6764b9b` asks nothing else. Version 2 is in section 3.4.

### 3.2 What the Core accepts

`record_remote_listing` accepts a listing only with the exact schema, the echoed nonce, `folder_id` equal
to the configured folder, `reader_account` equal to `daily.drive_reader_account` (case-insensitive),
`complete: true`, `incomplete_search: false`, `next_page_token_present: false`, at least one page and
well-formed file entries whose `parents` contain the folder. An answer of version 2 must also echo the year and name the
parent folder and the way down of the settings. The recorded listing keeps all three, and a step refuses a listing of any
other place than the one its own bill belongs in (`EG_DRIVE_LISTING_FOLDER_MISMATCH`). It writes the canonical listing
write-once to the outbox (`<nonce>.drive-listing.json`) and appends a `drive_remote_listing` row (nonce, folder, listing
SHA-256, file count, time) to the provenance store. Later steps name the listing by nonce; the Core re-reads
the file and re-checks its digest, so no step trusts a listing that the Core did not record.

Name occupancy uses the case-insensitive display key: every file whose
name has the invoice's display key occupies the name, including a shortcut, a non-PDF or a different case.

| Occupants of the name | DRIVE_PRECHECK (`drive_seal`) | after the seal (`drive_record`) |
|---|---|---|
| 0 | seal, Core writes the synced file once | not there yet: pending (late-sync path) |
| 1 | `RECONCILE` (adopt only if exact) | exact checks below |
| 2 or more | HOLD `EG_NATIVE_DRIVE_NAME_OCCUPIED` | stop, record nothing; an operator decides |

A single occupant is **VERIFIED** only with all of: exact `name`, `parents == [folder]`,
`mimeType == application/pdf`, not trashed, no `shortcutDetails`, `size` equal to the Core byte size,
`sha256Checksum` present and equal to the Core archive SHA-256, and the local mirror holding exactly the
archive bytes. `md5Checksum` and size alone never verify. A missing `sha256Checksum` leaves the intent
pending (refusal, no state change), never VERIFIED. A present but different `sha256Checksum` is REJECTED
(HOLD). For `drive_record` the listing must have been obtained at or after the dispatch seal.

The Core writes the `drive_remote_attestation` row (intent, file id, Google SHA-256, size, listing nonce)
**before** the hash-provenance row and the VERIFIED receipt. A crash between them leaves an attestation
without a receipt, never a receipt without an attestation. The existing provenance `method` stays
`LOCAL_MIRROR_SHA256` (the CHECK constraint is unchanged and nothing is relabelled); `status` adds
`remote_attestation: GOOGLE_SHA256` beside it. The two receipts already VERIFIED on the UAT host keep their
labels (`UNRECORDED_LEGACY`) and are never re-attested.

### 3.3 Enforcement at every Core boundary

Google-side verification is **always required**. This source has no other way to file a bill:

- `drive_seal`, `drive_record`, `drive_adopt` and `hold-release LATE_EVIDENCE` accept only
  `{"listing_nonce": ...}` evidence (plus `outcome` for `drive_record`, `mode` for `hold-release`). Evidence of any
  other shape is refused with `EG_DRIVE_REMOTE_VERIFY_REQUIRED`.
- The operator command `drive-verify --year <YYYY>` obtains one listing, of the place where the bills of that year go,
  through the same client and records it.
- The daily run also writes an append-only `remote_verify_policy` row (`GOOGLE_SHA256_REQUIRED`) to the provenance
  store, the **latch**. It is there for an older installed copy: `83a0762` and `298fed8` still hold the old Claude
  route, and on a latched state they refuse to file a bill without Google's SHA-256.

The very first copy, `af84e547`, does not read the latch: offline proof (17 Oct 2026) on a state latched by `daily`,
with a config of the old route, it acquired a new EB bill and **sealed its upload on host-attested evidence**. Running
`af84e547` against a latched state therefore bypasses Google-side verification; it is not a rollback (section 9.2).

### 3.4 The folder of a year: version 2 of the question

Drive Verify also answers a question that carries the year of the bill. Request (exact keys):

```json
{"schema": "energygrid.drive_verify.request.v2", "nonce": "<32 lowercase hex>", "year": "2027"}
```

- `year` is text of four digits that starts with `20`. Any other key or value is refused as in version 1 (422), before any
  question to Google. **The question can never name a folder.**
- Two constants in **Plan Year Folder** say where the years are:
  - `YEARS_PARENT_FOLDER_ID`: the folder that holds the folder of each year.
  - `YEAR_FOLDER_PATH`: the way down from it, 1 to 4 folder names separated by `/`, with `{YYYY}` where the year goes.
    `{YYYY}` alone means that the years are directly in the parent folder.
  - Not filled in, or wrong: 500 `FAILED`, and Google is asked nothing. Version 1 goes on as before.
- The workflow opens the parent folder, does one search and walks down. Exactly one folder must match at every level. A
  folder of the same name elsewhere in Drive is never taken. The parent folder must be in My Drive, not in a shared drive.
- It only reads, with the same Google login. **It never makes a folder.**

Answer (HTTP 200) when the folder is ready. The last five keys mean the same as in version 1:

```json
{"schema": "energygrid.drive_verify.response.v2", "nonce": "<echo>", "year": "2027",
 "parent_folder_id": "<fixed parent>", "year_folder_path": "{YYYY}", "reader_account": "<emailAddress>",
 "folder_ready": true, "folder_id": "<folder of 2027>",
 "complete": true, "pages": 1, "incomplete_search": false, "next_page_token_present": false, "files": []}
```

When it is not ready, the answer (also HTTP 200) has `"folder_ready": false` and one `cause` in place of the last six keys:

| `cause` | What it means | What a person does in Google Drive |
|---|---|---|
| `PARENT_NOT_OPEN` | The folder that holds the years cannot be opened, is in the trash or is not a folder | Look where it is, and share it with the automation's Google account as Editor |
| `FOLDER_MISSING` | A folder on the way down is not there | Make it, with exactly the name of the way down |
| `FOLDER_TWICE` | Two or more folders on the way have the same name in the same place | Keep one, rename the one without the bills |
| `FOLDER_READ_ONLY` | The account may not add files to the folder of the year | Share it with that account as Editor |

**A fault at Google is never one of these causes.** No answer, asked too often, a login that ended, an incomplete search or
an answer in another shape: 502 `GOOGLE_UNAVAILABLE`. It says nothing about the folder, so the next run asks again. A 403
or 404 for the parent folder counts as `PARENT_NOT_OPEN` only with Google's own reason `insufficientFilePermissions` or
`notFound`.

**Which folder now (owner, 29 Dec 2026, INT-AUT244-002):** the parent is the folder the bills are filed in today, so the
way down is `{YYYY}` alone. If the folder that holds every year is shared later, only the two constants change.

- **There is no folder for 2026.** The bills of 2026 stay loose in the parent folder. A question for 2026 answers
  `FOLDER_MISSING`, and that is right.
- The program is installed only **after the bill for December 2026 is filed** (about 25 January 2027), and by
  19 February 2027, before the first bill of 2027 (about 25 February 2027).

**A late bill of 2026.** A bill of 2026 that comes in after the switch is filed as before: the setting
`bills_in_parent_until_year` is `2026`, so the program asks version 1 and puts it loose in the parent folder, with the usual
email. Nobody has to do anything, and no folder for 2026 is asked for or made.

- If a person has already put that same file there, the program takes it as filed and makes no second one.
- The daily run fetches only the **newest** bill of each type. A bill of 2026 that the portal shows only after a bill of 2027
  of the same type is not fetched at all, as before. A person files it, loose in the parent folder.

**How the program uses the year:**

- **The year of a bill** is the first four digits of its stored invoice date, the same date that gives the month and year in
  its file name. The day the bill arrives plays no part.
- **Folder ready:** the program writes the file into that folder on the PC and waits for Google's SHA-256, as before.
- **Folder ready in Drive, but not on the PC yet:** nothing is written and the bill stays `PENDING`. The next run looks again.
- **Folder not ready:** nothing is written or made. The bill waits, the owner gets one email with the year and what to do
  (section 4.2), and the other bill type goes on. Every run looks again. Once the folder is ready, the bill is filed by
  itself, the oldest one first. A new cause is told once more. A newer bill behind the waiting one gets its own email,
  with the year of the folder that both wait for.
- **File a waiting bill by hand only in the folder of its own year** (2026: the parent folder) and with its usual file
  name, **or leave it to the program.** Anywhere else the program does not see it and files it again: two copies.
- **A file that is written already is never written again,** also when its folder gets another name before Google has confirmed
  it. The owner is told once ([an upload that waits](#an-upload-that-waits)). When the folder has its old name again, the next
  run confirms the file.

## 4. Owner email through n8n (C4, C5)

### 4.1 Effect owner and at-most-once

The Core stays the only decider. For each PENDING notification:

1. **Probe** (no send): `{"schema": "energygrid.owner_email.request.v1", "mode": "PROBE", "nonce": ...}`.
   The answer must echo the nonce, report `ready: true`, name `sender_account` equal to `gmail.account`
   (case-insensitive; the workflow reads it from the sender credential's OpenID userinfo) and give
   `recipient_sha256` equal to the SHA-256 of the lower-cased configured recipient. The workflow's fixed
   recipient is therefore bound to the private config without the address leaving the PC. A failed probe
   seals nothing: the notification stays PENDING and is offered again next run. The answer also names the emails about
   a waiting bill (`waiting_emails`, one text per cause for a sample bill). Only `daily-preflight` compares them
   (section 8); the daily run does not look at them, so an older Owner Email still sends the other emails.
2. **Seal** (`seal_n8n`): a write-once outbox dispatch marker `<notification_id>.n8n-dispatch.json` is
   created exclusively, then in one transaction PENDING -> SEALED with `draft_id` set to a Core-minted
   dispatch id `egd-<32 hex>` and the seal-ledger row. A marker that already exists for a PENDING row
   (a restored store, or a crash between the two writes) moves it to HOLD
   (`EG_DAILY_EMAIL_DISPATCH_MARKER_EXISTS`) and nothing is sent.
3. **One POST** (`mode: SEND`), no retry, then `record` with typed evidence
   `{"transport": "N8N_OWNER_EMAIL", "outcome": ..., "draft_id": <dispatch id>, "message_id": ...}`:

| n8n answer | Core outcome |
|---|---|
| 200 `outcome: SENT`, echoed ids, valid `message_id` | SENT |
| 422 `outcome: REFUSED` (validation, render digest, claim refused; before any send) | DENIED -> HOLD |
| 401, 403 or 404 (Header Auth refused or no active webhook: the workflow never ran), or connection refused | DENIED -> HOLD |
| 409 `outcome: DUPLICATE` (the workflow already holds this notification id) | ERROR -> UNKNOWN |
| 502 `outcome: SEND_UNCERTAIN`, timeout, lost answer, any other status or body | ERROR / NO_RESPONSE -> UNKNOWN |

UNKNOWN and HOLD are never resent. A crash after the seal leaves SEALED, which the next run makes UNKNOWN.

Why this is genuinely at most once: concurrent or replayed Core runs cannot both seal (the v4 lease
serialises commands and the seal is a compare-and-set inside `BEGIN IMMEDIATE`). The POST happens only
after this process's own seal committed. A restored notification store is caught by the outbox marker. A
restore of both the store and the outbox is caught, sequentially, by the workflow's Data Table claim
(lookup, then insert, before the send). That claim is **secondary evidence only**: n8n Get and Insert
are not one atomic unique operation, so the workflow does not by itself guarantee uniqueness under
concurrent POSTs. Concurrent POSTs for one notification cannot come from the Core. Restoring Core state
from a backup is prohibited (`runbook.md`); `daily-preflight` re-checks the invariant before cutover.

`record` takes only an `egd-` row and only evidence with the `N8N_OWNER_EMAIL` transport. The first notices, from Oct
2026, hold a Gmail draft id instead: they stay readable, and `record` refuses them.

### 4.2 Owner Email wire contract

SEND request (exact keys; `null` where a field does not apply):

```json
{"schema": "energygrid.owner_email.request.v1", "mode": "SEND", "notification_id": "egn-<32 hex>",
 "dispatch_id": "egd-<32 hex>", "kind": "SUCCESS", "stream": "EB_BILL", "status_text": "PROCESSED",
 "support_ref": null, "display_filename": "AUG 2026 - EnergyGrid - EB Bill - x.pdf",
 "drive_file_id": "<id>", "render_sha256": "<hex>"}
```

- Closed vocabularies: `kind` SUCCESS|FAILURE, `stream` EB_BILL|TENANT_BILL, `status_text`
  `[A-Z][A-Z0-9_]{2,63}`, `support_ref` `EG_[A-Z0-9_]{2,72}`, `drive_file_id` `[A-Za-z0-9_-]{10,200}`,
  `display_filename` 1..255 printable characters with no control character, ending `.pdf`.
- SUCCESS needs `display_filename` and `drive_file_id` and has `support_ref: null`. FAILURE needs
  `support_ref` and has `drive_file_id: null`; `status_text: HOLD_RELEASED_NO_DISPATCH` also needs
  `display_filename`.
- The workflow renders subject and body from these fields with the same templates as
  `native_notify.message_for` and its fixed `SUBJECT_PREFIX`. `render_sha256` is the SHA-256 (hex) of the
  UTF-8 bytes `subject + "\n" + body`. A different digest is refused (422) before any send: the Core and the
  workflow must agree on every byte of that text.
- **What the owner sees:** after that check and the claim lookup, `Draw Email` puts the same facts into the
  shared email design ([the look of the emails](../../docs/email_design.md)). The agreed text goes along unchanged as
  the email's plain-text part. The subject and the laid-out part are made in the workflow, so a new look needs no
  change and no install of the Core:

  | Notification | Subject | Badge |
  |---|---|---|
  | Bill filed | `[ EnergyGrid ] EB Bill Filed, Aug 2026` | `OK` |
  | Needs attention | `[ EnergyGrid ] Tenant Bill Needs Attention` | `WARN` |
  | Hold released | `[ EnergyGrid ] EB Bill Hold Released, Aug 2026` | `INFO` |

  The month comes from the file name; a name in another form is shown without a month. Codes are in the small print.
- **A bill that waits for the folder of its year** is a FAILURE with the `status_text` `DRIVE_YEAR_<cause>_<year>`, for
  example `DRIVE_YEAR_FOLDER_MISSING_2027`, with a cause of section 3.4. The agreed text and the laid-out email then both say
  which year, and `Next:` says what to do in Google Drive. In the workflow the words are in `Validate Email Request` only;
  `Draw Email` takes them from there. A status in another form gets the general email.
- **These words need the newest workflow first.** A live Owner Email without them renders the general text, so it refuses such
  an email (422), which is then never sent. That is why the workflow goes live before the program (section 11.5).
- **Without the design:** if the page cannot be drawn, the agreed text goes alone with the same subject. If `Draw Email`
  fails or n8n cannot run it, `Choose Message` builds that plain email itself, with the subject without the month. So a
  plain email means that `Draw Email` needs a look. If there is no message at all, `Message Is Ready` answers 500, with
  no claim and no send.
- Recipient and sender are fixed in the workflow (`RECIPIENT`, and the account of the send's own credential), never
  taken from the request. The send is one call to the Gmail API with no retry. It is given up after 50 seconds, before
  the Core stops waiting (60 seconds), and then counts as uncertain. If n8n needs longer than that before the send, the
  Core records the notice as uncertain and the email can still arrive, once.

Responses carry `schema: energygrid.owner_email.response.v1`, `mode`, the echoed `notification_id` and
`dispatch_id`, `outcome` and, for SENT, `message_id`.

### 4.4 Workflow build notes (official n8n Skills 1.2.0)

Both exports were checked against the official `n8n-io/skills` 1.2.0 guidance (error handling, Data
Tables, node configuration, HTTP pagination, the lifecycle antipattern scan) and the n8n 2.39.10 node
sources. Deliberate choices:

- Every fallible node's error output is wired and every path ends in a Respond node with an explicit,
  cause-mapped code (4xx caller, 409 duplicate, 502 upstream, 500 internal).
- The read-only Google GETs retry at most 3 times (5 s apart). The Gmail send never retries and the claim
  writes do not retry: at most one attempt.
- No workflow-level error workflow is set: every failure answers the Core, which is the single owner of
  owner visibility (section 5). An error workflow would add a second notifier.
- Request validation and the template render stay in one Code node, as in this repository's other
  exports: closed-vocabulary checks across many fields plus the templates are not a single expression.
  Small answer builders are expression-driven Respond nodes, and the render check is an IF node.
- Data Table columns are camelCase (`notificationId`, `dispatchId`, `state`).
- The claim lookup (`Find Existing Claim`) continues on its one regular output with Always Output Data,
  so n8n 2.x and 3.0 route it the same way (#332 slice A). The Code node `Classify Claim Lookup`
  decides `new`, `duplicate` or `failed`; the IF `Claim Lookup Failed` answers 422 for `failed`, and only
  `new` reaches `Draw Email`, `Insert Claim` and the send. Before this, a lookup error could run both the 422
  answer and the send path on n8n 2.x.
- **A Code step n8n could not run** (no free runner, too slow, out of memory) does not use its error output: n8n hands the
  step's input on as if it were the result. `Choose Message` therefore takes only a message that is really there. It is
  an Edit Fields node, which needs no runner, and both outputs of `Draw Email` lead to it. At the other Code steps this
  fault sends nothing, or comes after the one send.
- `Draw Email` is a Code node with generated blocks of `n8n-workflows/shared/xb_email_render.js`, as in the two shared
  senders. EnergyGrid files ship in their own pull request, so the shared generator does not list this node: after a
  change of the design, run `python tests/test_energygrid_owner_email_workflow.py --write-design` in an EnergyGrid pull
  request. The test in this workflow's own CI fails while the copy is behind.
- The send is an HTTP Request node, as in the shared senders, because the Gmail node cannot send a plain-text and a
  laid-out part together.
- Not yet done (needs the instance): `validate_workflow` and `get_workflow_details` through the n8n MCP,
  and the import-time checks of the official lifecycle checklist. These run at the inactive import step.

### 4.3 Legacy history (C5)

- The two historic `SENT` notifications are never re-sent: `dedup_key` uniqueness plus the CAS states
  already guarantee it, and replay tests cover it.
- The v4 `GMAIL_SEND` intents (two legacy PENDING on the UAT host, and one per new invoice) are never read
  for dispatch by the Core or the daily runner. Tests cover it.
- `daily-preflight` requires notification PENDING = 0 and SEALED = 0 and a SUCCESS row for every VERIFIED
  invoice; otherwise it answers HOLD for an owner decision. It never deletes or suppresses a row. It is
  **stateful**, not read-only (section 8).

## 5. Failure visibility (C6)

The reporter and the monitor's rules are unchanged: the monitor alerts on a missing run
report by 14:00 SGT and on a bill still PENDING, and stays silent on FAILURE streams because the Core emails
them. A bill that waits for the folder of its year counts as such a stream (`BLOCKED`, `EG_DRIVE_YEAR_<cause>`), but only in a
run that has recorded its email; else it stays PENDING and the monitor tells. Since #288 T1 (20 Nov 2026) the monitor
sends its alerts by email through the shared `XB Ops Alert
Email` workflow (system `ENERGYGRID`), not Telegram: `[ EnergyGrid ] Daily Run Report Missing` and
`[ EnergyGrid ] EB Bill Still Pending` (or `Tenant Bill`), short table-first emails since 14 Dec 2026, with these
subjects since 24 Dec 2026.
The daily runner keeps that contract true:

- It **submits** the run report (the PowerShell script runs `egmonitor.cmd` once) only when no notification needs
  the owner's eye.
- It **withholds** the report when the run itself failed (refused acquire, unexpected error, deadline), when its next
  step was refused (`EG_DAILY_CORE_REFUSED`: another command of the bill program was busy, or the state file could not be
  written; the last entry in `steps` names it), or for one of these reasons at the end of the run:

  | Reason | What it means |
  |---|---|
  | `EG_DAILY_FAILURE_NOTICE_UNDELIVERED` | A failure email still waits: n8n email unavailable, probe failed, ceiling reached |
  | `EG_DAILY_FILED_NOTICE_UNDELIVERED` | A bill filed email already waited when this run began, and this run could not send it either |
  | `EG_DAILY_FAILURE_NOTICE_UNCERTAIN` | A failure email became UNKNOWN or HOLD in this run |
  | `EG_DAILY_FILED_NOTICE_UNCERTAIN` | A bill filed email became UNKNOWN or HOLD in this run |

  The unchanged monitor then raises its one missed-report email alert at 14:00 SGT. Nothing else sends a second message
  for the same run.
- An undelivered PENDING notification is retried by the next run (it was never sealed), and the report resumes once it
  is delivered. The first run whose bill filed email has to wait still reports a good day. Every later run is held back
  while the email waits, so the owner is told each day until it is out (exceptions below).
- After `EG_DAILY_FILED_NOTICE_UNDELIVERED` the bill is in Drive and its email is safe: nothing is lost. See `probe` in
  `daily.json`: `EG_DAILY_N8N_UNHEALTHY` means that n8n does not run, `EG_DAILY_EMAIL_PROBE_FAILED` that the workflow
  `EnergyGrid - Owner Email` is off, or that its Google sign-in has ended or is another account. Once that is repaired,
  the next run sends the email. An empty `probe` means that the run ended before its emails. The cause is
  `EG_DAILY_ACQUIRE_REFUSED` or `EG_DAILY_DEADLINE_REACHED` when `withheld_reasons` has one of them. Otherwise the last
  entry in `steps` names it, for example the email limit was reached.
- An email that became UNKNOWN or HOLD is never sent again and is told once: the next run reports as usual, with nothing
  to clear or repair. After `EG_DAILY_FILED_NOTICE_UNCERTAIN` the bill is in Drive. Only its email is in doubt: look for
  the file in the folder and for the email in the inbox.
- **A held-back report does not bring the 14:00 email in these cases:**
  - Another run of the same day submitted its report, before or after. The monitor counts one report a day, so a clean
    second run by hand before 14:00 hides the loss of the 11:30 run.
  - n8n missed two of its 5-minute checks in a row between 11:30 and 14:00 (a restart, a sleeping PC). The monitor then
    says nothing for the rest of that day.
  - n8n was not running between 11:10 and 11:30, or it was off across 14:00, or the PC was (accepted limit, unchanged
    owner choice). Back later that day, it still says nothing.
  - The Gmail sign-in in n8n has ended. The bill emails, the 14:00 email and the daily health email all use that one
    sign-in, so none of them goes out. The heartbeat watch, which runs outside the server PC, then emails the owner at
    about 09:00 each morning until it is repaired ([who watches the
    watcher](../../docs/daily_health_check.md#who-watches-the-watcher)).
- **So after a run by hand, read the `daily.json` of every run of that day**, not only the newest one:
  `withheld_reasons` names what was lost.
- **The second signal is the daily health email** at 07:30 the next morning. A run that held back its report ends with
  exit 20, and the health check then says that EnergyGrid's task ended with an error. It reads only the task's last
  result: a clean second run started in Task Scheduler hides the first one there too.

This uses the owner-selected email channel only: no owner notice goes to Telegram.

If the missed-report email arrives: check Task Scheduler's last result for the 11:30 task and the newest
run folder's `daily.json` (`withheld_reasons`), then the Core status. Never replay bill effects by hand.

### An upload that waits

An upload waits when its file is written to the synced folder, but Drive does not show it yet or Google gives no SHA-256.

- **Every run checks every waiting upload,** of both bill types, for up to `verify_window_minutes` each. One that stays
  stuck, or a bill that cannot be filed, does not hold up the other bill type.
- **On the first day nothing is told.** An upload that is only late is recorded by the next run, without an alarm.
- **When the next run still finds it waiting, the owner gets one email:** `[ EnergyGrid ] EB Bill Needs Attention` (or
  `Tenant Bill`), with `DRIVE_UPLOAD_UNKNOWN` in the small print. It is not sent again on later days. The check goes on
  each day, and the bill filed email follows once Google confirms the file. A run by hand counts as the next run.
- **What to do after that email:** look for the file in the Drive folder and at Drive for desktop on the server PC. Never
  upload or copy the bill by hand: a second file with the same name stops the check until one of them is gone.
- **If that email cannot go out,** the report is held back with `EG_DAILY_FAILURE_NOTICE_UNDELIVERED` (above).
- **Two stuck uploads take two windows** (40 minutes with the settings above), and up to four when a newer bill waits
  behind each of them. Keep `run_deadline_minutes` longer than two windows. A run that reaches its deadline holds its report
  back, and the next run goes on.

## 6. Non-public webhooks (C7)

Header Auth is required on both webhooks. Each workflow's first node after the webhook also refuses
(404, empty body) any request carrying `cf-ray`, `cf-connecting-ip`, `cf-ipcountry`, `x-forwarded-for`,
`x-forwarded-host` or `x-real-ip`. That is defence in depth only. It is **not** the non-public boundary.
The cutover requires one of:

- a validated, read-back Cloudflare rule on the remotely managed tunnel that refuses every request whose path
  **contains** `xb-energygrid-drive-verify-v1` or `xb-energygrid-owner-email-v1`, **case-insensitively**, on every
  tunnel hostname that reaches n8n (path regex `(?i)xb-energygrid-(drive-verify|owner-email)-v1`, service
  `http_status:404`, ordered before the n8n catch-all). A prefix rule anchored on `^/webhook...` is **not**
  enough: n8n routes `/WEBHOOK/...`, `/WEBHOOK-TEST/...` and `/Webhook-Waiting/...` case-insensitively, so
  case variants passed a case-sensitive Cloudflare rule and reached n8n (owner UAT, 18 Oct 2026); or
- a private-only listener or network for these paths.

Proof at cutover (section 9): a public request to each path is refused at Cloudflare and never reaches n8n,
and the same-PC authenticated positive control passes. The workflows save no executions, so "no execution
recorded" is not evidence on its own: the proof is the response fingerprint (Cloudflare's empty 404 versus
n8n's own JSON or HTML 404), with an unregistered control path that must reach n8n. The probe set covers the
canonical paths, `-test`/`-waiting`, trailing slash, query, suffix, upper and mixed case, percent-encoding,
repeated slashes, dot segments and backslash, both with the workflows inactive and active. The monitor webhook's own
exposure is a separate follow-up and is not changed here.

## 7. Scheduler and host (C8, C9)

- `runtime/scheduler/egdaily.ps1.template`: no parameters (any argument exits 64), fixed install paths, runs
  the venv Python with `-E -s -X utf8 -m energygrid_bill_downloader.native_cli daily --config
  runtime\config\native.daily.year-folders.json` (its own config file, section 2). It reads the one
  result line and runs `monitor\egmonitor.cmd <run folder>` once only when the line says
  `monitor_report: SUBMIT` and the folder is a direct `YYYYMMDD-HHMMSS` child of the runs root.
- `task-scheduler/energygrid_daily_native.task.example.xml`: disabled, one daily trigger at 11:30 +08:00,
  same interactive user (`InteractiveToken`, LeastPrivilege) because the Tenant DPAPI credential and Drive
  for desktop live in that session, `IgnoreNew`, `StartWhenAvailable`, a hard `PT2H` limit.
- The install proves the task action and principal, the locked no-argument script and the installed code
  (blob-verified), with negative controls showing that the standard user cannot modify the script, the app folder or the
  config.
- **Every executed file counts, including its parents** (G2 CB1, 18 Oct 2026). Locking the runner and app is
  not enough when the venv, its base CPython, Chromium or the monitor are user-writable, or when any parent
  folder can be renamed by the standard user (the folder could then be swapped for another tree at the same
  path). The production install therefore uses one admin-owned `EG_HOME` under `C:\Program Files\EnergyGrid`
  holding the runner, the app slot, the configs, a dedicated CPython (administrative MSI extraction of the
  signed release, no registration), a venv with hash-locked wheels, the Playwright Chromium and the monitor.
  Only its `data` folder (runs and the runner log) is writable by the task principal. State, archives and
  outbox stay at their own path (data, not code). Proof required at install: every installed item and every
  parent refuses write, delete, rename, WRITE_DAC and WRITE_OWNER for the non-elevated principal, and the
  interpreter's `sys.path` is closed inside the tree.

## 8. Commands

| Command | Effect |
|---|---|
| `daily` | The whole run (section 1). One JSON line with `run_dir` and `monitor_report`. Exit 0 done, 10 retry later, 20 HOLD/uncertainty/withheld, 64 refused. |
| `daily-preflight [--runner <egdaily.ps1>]` | **Stateful** cutover check (it does not latch): config, latch state, notification invariants (section 4.3), n8n health, the email probe, that the settings name the folders in use, and that no live part is older than this copy needs (both below). |
| `drive-verify --year <YYYY>` | Operator: obtain and record one listing of the place where the bills of that year go; prints its nonce and counts, and whether the place is the folder of the year or the parent folder. Folder not ready: `NOT_READY` with the cause, exit 10, nothing recorded. Stateful in the same way. |

**What `daily-preflight` proves about the folders.** It does not need a folder for 2026:

| Check | Passes when |
|---|---|
| `open_uploads` | No bill waits and no written file is unconfirmed |
| `drive_verify`, `drive_verify_<year>` | Drive Verify answers for the place of the last confirmed bills (the parent folder for 2026), and the folder for the bills of this year is ready. Before 2027 it asks for 2027 |
| `google_sha256_<stream>` | The last confirmed bill of that type is there once, with Google's SHA-256 **and the file id of its receipt**. The same file in another folder, or a copy of it, does not pass |
| `synced_file_<stream>` | The same bill is at the new path on this PC, with the same bytes |
| `synced_folder_<year>` | The folder for the bills of this year is on this PC too |

Together they show that the parent folder in the new settings, the one in Drive Verify (both versions of the question) and the
one on the PC are the folder the bills are filed in today.

**An older live part does not pass:**

| Live part | How it is caught |
|---|---|
| Owner Email | `owner_email_words`: its `waiting_emails` must be the texts of this copy, byte for byte. An older workflow names none. Another subject prefix is caught too: with it every email would be refused |
| Drive Verify | `drive_verify_<year>`: an older workflow refuses the question for a year. Another parent folder or way down is refused as well |
| Settings file | The settings of the version before are refused at the start (exit 64), and so are the new ones by the version before |
| `egdaily.ps1` | `runner`, only with `--runner <file>`: the file must start this copy with the settings file of this command. Without `--runner` it says `NOT_LOOKED_AT` |

The monitor and the task did not change for the year folders, so an older one cannot be in the way.

`daily-preflight` is not a read-only command. Against a state it can:

- create the provenance store's remote-verification tables and triggers if they are absent (additive SQLite
  schema in `<state>.provenance.sqlite`);
- write one listing file to the outbox and one `drive_remote_listing` row per folder it looks at (two around a new year);
- run live n8n executions: an Owner Email `PROBE` (no send) and one Drive Verify per folder (a live Google read).

Run it only against the production state under an explicit grant that names those effects (UAT step 7),
never under a read-only grant.

## 9. Cutover holds and order (each step needs its own grant)

Typed holds (none blocks the source PR or offline UAT):

- `C1_DRIVE_READ_CAPABILITY_UNPROVEN`: an existing Google credential must be proved (service Google, exact
  scope text, OAuth client Internal or In production, bound account via `about.get`, list access to the
  folder). n8n 2.39.10 supports `googleDriveOAuth2Api` with `customScopes` and a free-text scope on the
  generic `googleOAuth2Api`; reuse a qualifying credential, otherwise the smallest new binding is
  `drive.metadata.readonly` on the account that can read the folder (owner consent).
- `C1_OWNER_EMAIL_SEND_CAPABILITY_UNPROVEN`: the Gmail node at 2.39.10 accepts `gmailOAuth2` (or a service
  account) only. Reuse a `gmailOAuth2` credential whose account equals `gmail.account`; otherwise the smallest
  new binding is `gmail.send openid email` on that account (owner consent).
- `C7_NONPUBLIC_INGRESS_UNVERIFIED`: section 6.
- `C8_WORK_PROFILE_TASK_UNVERIFIED`: the WORK-profile Claude task is disabled and read back before the
  first `daily` against the production state; never two writers.
- `D1_POST_LATCH_ROLLBACK_POLICY_UNDECIDED`: the owner's recorded choice in section 9.3, before UAT step 9.
- Existing: production effect ceilings are not chosen (the daily needs `PER_PERIOD`), the n8n Data Table for
  the email claim must be created, image digests recorded.

### 9.1 Order (Web #226:6234979007 and #226:6235489184)

Source review and UAT preparation need **no merge and no scheduler activation**. The unmerged PR head is
installed in an isolated, inactive candidate slot beside `af84e54` and owner UAT runs on it. The fresh
final V3 G2 follows the owner's UAT acceptance. Merge, promotion and the 11:30 schedule come after that,
each with its own approval and read-back:

1. Owner-PC UAT on the exact candidate head (section 10, steps 1 to 9). The Windows task is not registered
   or enabled.
2. Owner UAT acceptance (an explicit statement, never inferred).
3. Fresh, independent final V3 G2 on the exact candidate.
4. Web: merge, then guarded promotion: install the reviewed commit (blob-verified; the candidate slot when
   it is the same tree), register the Windows task **disabled**, run it once by hand (expected IDLE, zero
   effects, monitor accepted), then enable at 11:30 and observe the next bill end to end.

Between UAT step 9 and the 11:30 enable nothing files bills on a schedule. When a bill is due, the owner
runs the attended `daily` of section 9.2, which is the same command the task will run.

### 9.2 Recovery after the latch (tested)

The first `daily` against a state writes the append-only latch (section 3.3), whatever its outcome,
including IDLE. The latch and the provenance rows cannot be updated or deleted (triggers) and are never cleared by
hand. The commands of the old Claude route no longer exist (section 3.3).

- **The recovery route is the native route itself.** If a run fails (scheduler, n8n, Google, Gmail),
  fix the cause and run `daily` once by hand: `egdaily.ps1` with no arguments, or the Windows task's Run.
  Offline proof `tests/test_native_daily.py::PostLatchRecoveryTests` covers this. New EB and Tenant bills
  found while Drive Verify is down are acquired and archived, but nothing is written to the synced folder,
  filed or emailed. Status says PENDING, so the unchanged monitor alerts. The old route's commands are unknown to the
  program and change nothing, and the latch stays. After the repair, one
  attended `daily` files each new bill once, VERIFIED by Google's SHA-256, with one email each. A further
  run makes zero effects. A listing without Google's SHA-256 never verifies a bill (md5 or size alone never
  do); the next run records it once Google reports it.
- **Never run a manual `daily` while the scheduled one is running** (G2 H2). Task Scheduler's `IgnoreNew`
  only stops a second *scheduled* instance, and the Core's v4 lease serialises each command, not the whole
  run. Two overlapping runs still file one Drive copy and send one success email, but the second can record a
  spurious FAILURE notice. Before a manual run, check that the task is not `Running` (Task Scheduler, or
  `Get-ScheduledTask -TaskPath '\XB\' -TaskName 'EnergyGrid Daily Bills Native'`), and that no newer run
  folder than the one you are recovering exists under the runs root.
- **Fail-closed limitation.** While Drive Verify cannot answer (n8n down, Drive credential revoked, Google
  unavailable), no new bill reaches the Drive folder or the owner email. No verification-preserving
  fallback route exists. The bill waits in the internal archive, visible to the monitor, until the native
  route is repaired.
- **The old Claude route is never resumed.** Its task is deleted and its commands are gone from this source. The first
  installed copy, `af84e547`, does not read the latch and is never run on this state (section 3.3).
- Never restore the state, the notification store, the provenance store or the outbox from a backup, and
  never re-seal or re-send by hand (`runbook.md`).

### 9.3 Rollback by phase and the owner decision `D1`

- **Before the first `daily` on the production state** (UAT steps 1 to 8): genuine rollback. Deactivate
  the two workflows, leave or remove the candidate slot and `native.daily.json`, and keep (or re-enable)
  the WORK-profile Claude task on the unchanged `af84e54` launcher. The only state additions are the
  stateful preflight's listing rows, tables and files, which `af84e547` never reads.
- **After it** (UAT step 9 onward): section 9.2. Disable the Windows task if one exists and deactivate the
  workflows only to stop the native route; nothing old resumes by itself (Web #226:6235489184).

`D1`, the owner's recorded choice before UAT step 9:

- (a) **Native-only recovery after the latch** (recommended). The WORK-profile Claude task retires from
  bill filing at UAT step 9. Recovery is fix-forward with the attended `daily`. During a Drive Verify outage
  the section 9.2 limitation applies. If final G2 later rejects the candidate, a return to `af84e547` is a
  new owner decision under (c), not an automatic rollback.
- (b) As (a), but UAT step 9 first runs against an isolated copy of the state in the candidate slot, so
  the production state stays unlatched until promotion. Copying private state needs its own grant.
- (c) Keep the Claude task as an emergency fallback after the latch, each use recorded in #226. No longer possible: the
  task and its commands are gone.

## 10. Owner UAT on the unmerged candidate (owner PC `DESKTOP-Q43QKQF`)

Each step names who acts and what it may change. Steps 1 to 3 change nothing live. Steps 4 to 5 had their own
owner grants. Web #226:6246056987 then replaced the per-step approvals with **one continuous, owner-authorised
UAT on an isolated state** (section 10.1). That authority does not cover the production-state steps 8 and 9,
the 11:30 schedule, Claude retirement or merge.

| Step | Who | Effect | Pass when |
|---|---|---|---|
| 1. Offline suite on the owner PC from the exact candidate head | G1 | none | all EnergyGrid suites green with the installed venv Python |
| 2. C1 read in the n8n UI: for each candidate existing credential, report service, exact scope text, OAuth client publishing status, and whether its account can open the flat folder (Drive) or equals the configured sender (Gmail) | owner | none (read only) | a Drive reader and a Gmail sender credential qualify, or the owner approves the smallest new one |
| 3. C7 read-back of the remotely managed Cloudflare tunnel's ingress rules for the n8n hostname | owner | none (read only) | the exact rule set is known |
| 4. Create the email claim Data Table; import both workflows **inactive**, with placeholders replaced and credentials bound in a local import copy | owner/G1 | n8n data and inactive workflows | the workflow JSON read back shows the bindings; MCP access stays off |
| 5. Add the Cloudflare path exclusion (section 6) | owner | Cloudflare | a public request to each path is refused at Cloudflare and n8n records no execution |
| 6. Install the candidate slot `app\<candidate head>` beside `af84e54` (blob-verified), render and lock `egdaily.ps1`, write the private `native.daily.json`; the classic `native.json` and the WORK task stay unchanged; register no Windows task | owner/G1 | host files | standard-user negative controls cannot modify script, app or configs; `af84e54` still loads `native.json` |
| 7. Activate both workflows, then `daily-preflight` (**stateful**: provenance tables, one listing row and file, n8n PROBE and Drive Verify executions; section 8) | owner/G1 | n8n activation, one Google read, additive local evidence | `PASS`: no PENDING or SEALED notice, both probes ready, Google SHA-256 matches the latest bill of each stream |
| 8. Record `D1` (section 9.3); disable the WORK-profile Claude task and read it back | owner | scheduler | `D1` recorded; disabled state read back |
| 9. One attended `daily` (run `egdaily.ps1` by hand; the first latch, section 9.2) | owner/G1 | one daily run (normally IDLE) | `daily.json` IDLE, zero Drive or email effects, monitor report accepted |

UAT acceptance is the owner's statement after step 9 (and after the first real bill, when the owner wants
that in UAT). Then: final fresh V3 G2, then section 9.1 item 4. Rollback before step 9 is section 9.3;
from step 9 onward it is section 9.2.

### 10.1 Continuous owner UAT on an isolated state (18 Oct 2026, Web #226:6246056987)

Candidate `37322b2` was installed in its own admin-locked slot beside `af84e54` (blob-verified). The locked
no-argument `runtime\egdaily.ps1` reads a `native.daily.json` that points **only** at an isolated UAT state, its
own archive, outbox and runs root, and a temporary UAT Drive subfolder. Ceilings: `LIFETIME`, 2 Drive uploads
and 2 owner emails. The classic `native.json`, `egnative.cmd` and the production state stayed byte-identical,
and the production state was never latched. Every run used the installed runner exactly as the Windows task
action would. No Windows task was registered.

| Run | Posture | Result |
|---|---|---|
| R1 | Drive Verify and Owner Email inactive | real EB and Tenant portal acquisition (latest bill each), archived; Drive Verify 404, nothing written to Drive, no email; status PENDING (the monitor would alert) |
| R2 | Drive Verify active, Owner Email inactive | each bill sealed, written once by the Core, VERIFIED by Google's SHA-256; PROBE failed, so both notifications stayed PENDING, nothing sent |
| R3 | both active | PROBE READY; exactly one SUCCESS email per bill (2 SENT, owner received both); DRAINED |
| R4 | replay | IDLE, zero Drive or email effects |

Independent readback: the UAT Drive folder holds exactly two PDFs, each with Google SHA-256 equal to the Core
archive and the synced bytes; the n8n claim table holds two SENT rows whose dispatch ids match the Core. The
runner refused an argument (exit 64), and it never submitted a UAT run folder to the production monitor
(`RUN_DIR_REFUSED`, because the UAT runs root is not the production runs root). Each run was classified by
the unchanged monitor reporter in `--dry-run` (no POST): R1 PENDING, R2 to R4 OK.

Found and fixed during UAT:

- `init-uat` failed (`IntegrityError`) when the Tenant source is configured: the legacy v2 stream table can bind
  only `DIRECT_HTTP_V1`. Tenant now stays UNBOUND there, as on the production state; the Core binds Tenant
  through `tenant_config_path` at acquire (`37322b2`, with a test).
- C7: the Cloudflare rule must be case-insensitive and unanchored (section 6). The owner changed it, and 54 of
  54 public variants were then refused at Cloudflare with the workflows inactive and active.

Correction (G2 H3): notification ids are deterministic per invoice, so the two UAT claim rows carry the
**same** ids as production's two historic SENT notices for the same AUG bills; they do not "never collide".
They are terminal and are kept on purpose as an extra duplicate barrier. Never delete them or re-send.

Decisions taken afterwards: the owner accepted the UAT (#226:6248016743) and kept the n8n Gmail credential's
account (the Drive and recipient account) as the production sender instead of the classic config's
`gmail.account`. The final G2 passed the source with cutover holds (#226:6248548156). CB1 was closed by the
protected runtime (section 7), the OAuth app is Internal (owner attestation), and the owner accepted the
default (broader) Drive and Gmail OAuth scopes for the first release (least-privilege narrowing is a later item).
The UAT Drive subfolder, UAT state and staging copies were removed to the recycle bin and Drive trash after
their evidence was archived privately (19 Oct 2026).

### 10.2 Production cutover (19 Oct 2026, owner grant #226:6251345304)

PR #253 merged as `2749a27` (tree identical to the reviewed head). The protected production
`native.daily.json` binds the original state, archive, outbox and flat folder, EB and Tenant, the accepted
sender and `PER_PERIOD` 1 day / 4 uploads / 6 emails, with `runs_root` = the protected `data\runs`. Both
workflows were activated; C7 (54 of 54 public variants refused) and C1 were re-proved and the stateful
`daily-preflight` passed with no hold. The WORK-account Claude routine was paused, then deleted by the owner.
Task `\XB\EnergyGrid Daily Bills Native` was registered disabled, one attended `daily` ran (IDLE, latch
`GOOGLE_SHA256_REQUIRED` written, real monitor report accepted), then the task was enabled at 11:30 SGT.
From here on, recovery is native-only fix-forward (section 9.2); the old route is never resumed.

## 11. Changes after the switch-over

The Core in use (`6764b9b`) and the one before it (`83a0762`) send the same request, and the older and the newer Owner
Email workflow accept it, so the workflow and the Core can change in either order. Never change either from 11:00 SGT
until the run of the day has ended (about 12:45 when it started at 11:30; later when the PC was off at that time): a bill
email that meets the workflow while it is being replaced can be refused, and is then never sent.

### 11.1 The owner email in the shared design (live since 26 Dec 2026, 16:04 SGT)

Only the workflow `EnergyGrid - Owner Email` changed. Still to come: the first real bill email in the new design, with
one `SENT` row in the claim table and `sent: 1` in `daily.json`. Never send a bill email again by hand to see it.

**Undo:** `PUT` the backup of 26 Dec 2026 (`C:\XB\backups\n8n\244-owner-email-20261226\`), `POST .../activate`, read it
back. A notification that waits goes out in either look, once.

**The next change of this workflow** goes through the local n8n API only, not from 07:00 to 09:30 or on a quarter hour:
try it on a separate n8n of the live version, back up, drift check, `PUT` only if `versionId` is still the same, activate,
read back, and one POST without the auth header, which must get 403 (404 means that the webhook is not registered).

The **drift check** compares the live workflow node by node with the last installed export. Anything not in this list
stops the step:

| May differ | Why |
|---|---|
| `SUBJECT_PREFIX`, `RECIPIENT`, the table ids, the credentials, any webhook id | Set in the live copy only |
| A setting that is missing live and has its default value in the export, or belongs to an option that is off; an empty `options` | A save in the n8n editor drops the first and adds the second |
| The size and place of notes and nodes | Looks only |
| `binaryMode: separate` in the workflow settings | n8n adds it; keep it as it is live |

A setting that is missing live counts as the default only after a look at the n8n node of that version.

### 11.2 The newer drawing code (n8n only, live since 27 Dec 2026, 17:35 SGT)

`Draw Email` has the newest shared drawing code. It keeps dates in the small print and wide amounts on one line, and a
folder path or number that ends a line ends its row there. No bill email has any of these today, so they look the same as
before.

Only the code of `Draw Email` changed. The live version is `ecfdcb7f...`, read back twice: the other steps, the links, the
settings and the logins equal the backup, the code equals the merged export, and a POST without the auth header got 403.
Still to come: the first real bill email with it (section 11.1 names the proof).

**Undo:** `python C:/XB/backups/n8n/244-draw-email-20261227/tools/draw.py undo` puts the version of 26 Dec 2026 back
(`f26a18b9...`). It has not been tried.

**This command does not look at the clock.** Never use it from 11:00 SGT until the run of the day has ended (about 12:45
when it started at 11:30; later when the PC was off at that time): a bill email that meets the workflow while it is being
replaced can be refused, and is then never sent.

The backup of section 11.1 is older: it brings back the plain email.

### 11.3 The copy in use, `6764b9b` (live since 29 Dec 2026, 12:53 SGT)

Steps 1 to 5 below are done. **Still to come: step 6**, the next real bill with one email.

**What it brought:**

- The copy no longer holds the old Claude route. The daily run, its settings file and its state files stay as they are.
- Two stricter checks of the portal's buttons. The owner sees no change.
- A lost bill filed email leads to the 14:00 email (section 5). An email lost before the install is not told again.
- A bill filed email that still waits after the next run leads to the 14:00 email too, every day until it is out
  (section 5 names the exceptions).
- A stuck upload no longer hides the other bill type's, and the owner hears of it once, after the check instead of before
  it ([an upload that waits](#an-upload-that-waits)).
- A run that is refused its next step leads to the 14:00 email the same day, whatever the reason (section 5).
- When a bill still waits and the other bill type takes the last upload of the limit, the owner gets the email about the
  limit the same day, not the next one.
- A bill that was released by hand and is held again gets a new `Needs Attention` email, once after each release.

It was one install, beside the copy before it (`83a0762`), with the owner's OK. The next install (section 11.5) goes the same
way, with one more difference in `egdaily.ps1`, and needs its own OK. Steps 2 and 4 and the undo need an administrator window; the owner accepts the Windows prompt. Never do it from
11:00 SGT until the run of the day has ended.

1. **Before:** the task `\XB\EnergyGrid Daily Bills Native` is not running. Note the SHA-256 of the installed `egdaily.ps1`
   and keep a copy of that file. On 29 Dec 2026: kept as `C:\XB\backups\energygrid-20261229\egdaily.ps1`, SHA-256
   `0E589172C8F3E2F025ACAD669D28A7DCE5F33FA38BD072602E9DA2E506DD4523`.
2. **Copy:** put the merged commit into `C:\Program Files\EnergyGrid\app\<full commit>`, with the locks of the folder
   beside it. Compare every file with Git's own hash. On 29 Dec 2026 all 20 files were equal.
3. **Check from the new copy:** `daily-preflight` with the live `native.daily.json` (section 8 names what it writes). Go on
   only with exit 0. A bill email that already waits stops it here. On 29 Dec 2026: exit 0, and no email waited.
4. **Switch:** render `egdaily.ps1` from the template with the new commit. It may differ from the installed one only by the
   commit and by comments. Replace it and keep its locks. The task, settings, state, clean-up script and monitor stay. The
   monitor's two files differ from this source by comments and help text only.
5. **First proof:** start the task once by hand on a day with nothing new, after the 11:30 run has reported. Expected in
   `daily.json`: one step `IDLE`, `monitor_report` is `SUBMIT`. Exit code 0. The run by hand on 29 Dec 2026, 12:53 SGT gave
   exactly this, with no email.
6. **Second proof (still to come):** the next real bill is in Drive with Google's SHA-256, with one email. Expected in
   January 2027.

**Undo:** copy the `egdaily.ps1` kept in step 1 over the installed one (it points at `83a0762`), and check that its SHA-256
is the one in step 1. Copy it, never move it: a moved file does not keep the locks. The state and notification files are the
same for both copies and need nothing. The undo was tried on a made-up folder only, not on the live one.
Leave the folder of `83a0762` until step 6 is done, and after an undo leave the one of `6764b9b` until the undo is proven.

### 11.4 Drive Verify finds the folder of a year (n8n only, not live yet)

The merged exports of `EnergyGrid - Drive Verify` and `EnergyGrid - Owner Email` can do more than the live copies (sections
3.4 and 4.2). The update changes nothing the owner sees: the installed program asks version 1 and gets the same answer, and
its emails keep their words. It can go in before the December 2026 bill. The program follows after that bill (section 11.5).

1. **Before:** not from 11:00 SGT until the run of the day has ended, not from 07:00 to 09:30, and not on a quarter hour.
   Go the way of section 11.1: local n8n API, a try on a separate n8n, both backups, drift check, `PUT` only on the same
   `versionId`, activate, read back, one POST without the auth header (403).
2. **Drive Verify:** all steps with the Google login use the one that is there now, also the four new ones
   (**Get Account For Year**, **Open Parent Folder**, **Look For Year Folder**, **List Year Folder**). No new right. Keep the
   live `FOLDER_ID`, and fill in the two constants of **Plan Year Folder**. The drift check may also find this id different.
3. **Owner Email:** the code of `Validate Email Request` and `Draw Email` and the note differ. The live subject prefix and
   recipient stand in the code of `Validate Email Request`: put them into the new code, then keep the table and logins. If an
   export from before the program's change is live already, update it again: that one does not have the plain text. The new
   answer to a `PROBE` has one more key (section 4.1). The installed program reads only the keys it knows, so it goes on.
4. **Proof that nothing changed:** the operator command `drive-verify` of the **installed** copy ends with exit 0.
5. **Proof of the new question:** one POST of version 2 on the server PC for 2027 (ready, with the list) and one for 2099
   (`FOLDER_MISSING`). Never print the token or the folder ids.
6. **To find out here:** whether Google tells a login that may only read if the account may add files. If the answer for 2027 is
   `FOLDER_READ_ONLY` or `GOOGLE_UNAVAILABLE` although the account is Editor, stop and report: that check then has to go.

**Undo:** put both backups back. As long as the program of section 11.5 is not installed, nothing depends on the update.

### 11.5 The program files each bill in the folder of its year (not live yet)

**When:** after the bills for December 2026 are filed (about 25 January 2027), and by 19 February 2027. Never from 11:00 SGT
until the run of the day has ended. It needs the owner's OK, and an administrator window for steps 3 and 5.

**The order is fixed:** first both workflows (section 11.4), then the program. The other way round, the program asks a question
that Drive Verify does not know, and an email about a missing folder is refused and never sent.

1. **Both workflows are live** in the version of the same merged commit. Compare the live code of `Validate Email Request` with
   the export: only the subject prefix and the recipient may differ. The pre-check of step 4 stops at an older one of either.
2. **Folders:** the folder `2027` is in the parent folder, in Drive and on the server PC. The program never makes it. The
   pre-check stops when it is missing in one of the two.
3. **Copy** the merged commit beside the installed one, as in section 11.3 (steps 1 and 2). Write
   `runtime\config\native.daily.year-folders.json` with the locks of the file beside it: the live `native.daily.json` with only
   the key `drive` changed (section 2). `parent_folder_id` is the `folder_ids` value of today, `synced_parent_folder` the
   `sync_folders` value of today. Leave `native.daily.json` as it is.
4. **Check from the new copy, with the new settings:** `daily-preflight`. Go on only with exit 0 (section 8 says what it
   proves). Then `drive-verify` with `--year 2026` (`RECORDED`, `PARENT_FOLDER`), `--year 2027` (`RECORDED`,
   `FOLDER_OF_THE_YEAR`) and `--year 2099` (`NOT_READY`, `EG_DRIVE_YEAR_FOLDER_MISSING`).
   - **A bill of January 2027 was filed before the install:** the installed copy put it loose in the parent folder, so
     `google_sha256_<stream>` and `synced_file_<stream>` hold. Move that file in Google Drive into the folder `2027`. Move it,
     do not copy or upload it: a moved file keeps its id. Wait until the PC shows it there, then run the pre-check again.
5. **Switch, one file:** render `egdaily.ps1` from the template with the new commit. It may differ from the installed one only
   by the commit, by comments and by the one `$Config` line with the new settings file. Keep the old file and its SHA-256.
   Then run the command of step 4 again with `--runner` and the installed `egdaily.ps1`: exit 0 and `runner` is `PASS`.
   Otherwise the task would start the wrong copy or the wrong settings: put the old file back and look why.
6. **First proof:** one run by hand on a day with nothing new, after the 11:30 run has reported: one step `IDLE`,
   `monitor_report` is `SUBMIT`, no email.
7. **Second proof:** the first bill of 2027 (about 25 February 2027) is in the folder `2027` with Google's SHA-256, with one email.

**Undo, one file:** copy the kept `egdaily.ps1` over the installed one and check its SHA-256. It names the old copy and
`native.daily.json`; the state files are the same for both.

**The undo ends with the first bill of 2027,** as soon as one waits or is filed. The old copy does not know years: it would put
that bill loose in the parent folder, or look for it there. From then on stop the task and repair forward.

### 11.6 Later: the setting for the loose bills is emptied

**When:** once the newest filed bill of **both** types is of 2027 (after about 25 February 2027). From then on the program
fetches no bill of 2026 any more (section 3.4). It is a live step of its own, with the owner's OK. Nothing is wrong if it waits.

**If no EB Bill comes any more,** the newest one stays a bill of 2026, and this step never becomes possible. Then the setting
stays `2026` and version 1 stays in Drive Verify. Nothing has to be done: the bills of later years are filed in their folders.

1. Copy `native.daily.year-folders.json` to a check file with the same locks, with `"bills_in_parent_until_year": null`.
2. Run `daily-preflight` of the installed copy with the check file. It holds as long as the newest filed bill of a type is of
   2026. Go on only with exit 0.
3. Put `null` into the live file, keep the old one with its SHA-256, and remove the check file. **Undo:** put the old one back.

**Version 1 of the question and `FOLDER_ID` stay in Drive Verify until this is done:** the program asks version 1 for the loose
bills. The later clean-up that takes them out waits for this step.
