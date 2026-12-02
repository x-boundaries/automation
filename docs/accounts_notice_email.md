# Accounts notice email

`XB Accounts Notice Email` ([`n8n-workflows/accounts_notice_email.workflow.json`](../n8n-workflows/accounts_notice_email.workflow.json)) is the shared n8n sub-workflow that emails staff about accounts. It is the only route allowed to do that: `XB Ops Alert Email` stays the operations-only route and is not widened.

- **What starts it:** another n8n workflow, through Execute Workflow. It has no webhook and no schedule.
- **Callers:** the weekly AR/AP summary and the AP due reminder (AR/AP accounts notices), the consignment invoice check, and later the Town Council missing-notice check.
- **Status:** built and off. Committing it imports, publishes, binds and sends nothing. Each live step below needs its own owner OK.

## The contract

### Input (exactly four keys)

| Key | Rule |
| --- | --- |
| `kind` | One of `AR_OVERDUE_WEEKLY`, `AP_DUE`, `AP_NOT_KEYED`, `CONSIGN_MATCH`, `CONSIGN_REVIEW`, `TC_MISSING`. |
| `ref` | The caller's idempotency key, `^[A-Za-z0-9_:.+-]{1,80}$`. Examples: `week:2026-12-07`, `apdue:2026-12-09`, `consign:<supplier>-<invoice no>`, `notkeyed:<supplier>-<invoice no>`, `tc:2027-01`. |
| `short` | The subject tail: 1-100 printable ASCII characters, not blank. |
| `lines` | The body: 1-40 strings of printable ASCII, each at most 300 characters, at most 6,000 characters joined. Rendered by the caller from fixed templates. |

Anything else is refused with no email and no log row:

| Reason | Meaning |
| --- | --- |
| `NOTICE_ITEM_COUNT` | The call carried more than one item. |
| `NOTICE_INPUT` | The item is not an object. |
| `NOTICE_KEYS` | A key is missing or extra (for example `to`: recipients are never taken from the input). |
| `NOTICE_KIND`, `NOTICE_REF`, `NOTICE_SHORT`, `NOTICE_LINES` | That field breaks its rule. |
| `NOTICE_SETTINGS` | `Notice Settings` is incomplete for this kind (see below). |

### Kinds and recipients

Recipients are roles, fixed per kind. Each role has one address, set only in the `Notice Settings` node of the live copy.

| kind | Subject label | To | Cc |
| --- | --- | --- | --- |
| `AR_OVERDUE_WEEKLY` | Overdue customers | DIRECTOR | ACCOUNTS_LEAD |
| `AP_DUE` | Supplier payment due | DIRECTOR | ACCOUNTS_LEAD |
| `AP_NOT_KEYED` | Not in AutoCount yet | ACCOUNTS_INBOX | ACCOUNTS_LEAD |
| `CONSIGN_MATCH` | Invoice check | ACCOUNTS_INBOX | - |
| `CONSIGN_REVIEW` | Invoice check - please review | ACCOUNTS_INBOX | DIRECTOR |
| `TC_MISSING` | Town Council notice missing | ACCOUNTS_INBOX | - |

Reply-To is always ACCOUNTS_INBOX, so a reply never lands in the mailbox of the account that sends (the existing n8n Gmail credential).

### Test mode and real mode

- **Test mode** (`test_mode` true, the import default): every kind goes only to `test_recipient` (the operations inbox). Subject `[XB accounts TEST] <label> <short>`. The first body line names the roles it would go to, for example `TEST: would go to DIRECTOR, cc ACCOUNTS_LEAD`: roles, never addresses. Only `test_recipient` must be set.
- **Real mode** (`test_mode` false): subject `[XB accounts] <label> <short>`. Every role the kind uses, plus ACCOUNTS_INBOX, must hold exactly one address; otherwise the notice is `rejected` `NOTICE_SETTINGS` and nothing is sent.
- Every body ends with a fixed footer: the kind and ref, and either "Replies go to the accounts inbox." or "Test mode: sent to the operations inbox only."

### Duplicates and flood

Settings in `Decide Send Or Hold`: `DEDUPE_DAYS = 30`, `KIND_CAP = 10`, `TOTAL_CAP = 25`.

- A `sent` row with the same `<kind>:<ref>` in the last 30 days: `held` `NOTICE_DUPLICATE`, no email.
- 10 `sent` of one kind, or 25 in all, in the last 24 hours: `held` `NOTICE_FLOOD`, no email.
- Test mode logs as system `ACCOUNTS-TEST` and real mode as `ACCOUNTS`; each reads only its own rows, so test emails never hold back real ones.
- The log read and the insert are not one atomic step: two calls in the same second can both send (one duplicate at worst). It reads the 500 newest rows of its system; more than 500 rows in 30 days could hide an older `sent` row.

### Answer

Exactly `{ outcome, reason }`. It never throws to the caller.

| outcome | reason | Caller treats it as |
| --- | --- | --- |
| `sent` | empty | done |
| `held` | `NOTICE_DUPLICATE` | done (already sent) |
| `held` | `NOTICE_FLOOD` | retry later |
| `send_failed` | `gmail_error` or `http_<status>` | retry later |
| `send_failed` | `NOTICE_LOG_READ_FAILED` (the log could not be read, so nothing was sent rather than risk a duplicate) | retry later |
| `send_failed` | `NOTICE_INTERNAL` (an unexpected Code node error; nothing was sent) | retry later |
| `rejected` | a `NOTICE_*` code above | a caller bug; retrying does not help |

Gmail has no automatic retry: a retry after a timeout can send twice.

### Log

One row per accepted notice in the shared Data Table `xb_alert_email_log`: system `ACCOUNTS` or `ACCOUNTS-TEST`, severity `INFO`, key `<kind>:<ref>`, outcome `sent`, `held` or `send_failed`, the reason code, `folded_count` 0, `sent_at`. No line text, amount or address. Schema: [ops_alert_email_log.md](ops_alert_email_log.md). The ops alert's own rules read only their own systems' rows, so these rows never affect operations alerts.

### Privacy

Lines carry customer and supplier names and amounts. They exist only in the email: the workflow saves no executions (success and error `none`), the log holds keys and codes only, and nothing here writes to Drive or the repository.

## Settings (`Notice Settings`, live copy only)

| Field | Committed value | Live value |
| --- | --- | --- |
| `test_mode` | `true` | `true` until the go-live step |
| `test_recipient` | `REPLACE_WITH_OPERATIONS_INBOX_EMAIL` | the operations inbox |
| `director` | `REPLACE_WITH_DIRECTOR_EMAIL` | set at the go-live step |
| `accounts_lead` | `REPLACE_WITH_ACCOUNTS_LEAD_EMAIL` | set at the go-live step |
| `accounts_inbox` | `REPLACE_WITH_ACCOUNTS_INBOX_EMAIL` | set at the go-live step |

The four Data Table nodes carry `REPLACE_WITH_ALERT_LOG_TABLE_ID`: the ID of the existing `xb_alert_email_log` (no new table, no schema change). Addresses and IDs are set in the local, git-ignored import copy under `.tmp/` or in the n8n editor, never in this repository, a PR, an issue or a mailbox file.

## Live steps (each needs its own owner OK through the Controller)

1. **Import (test mode).** Back up nothing (new workflow). Prepare the import copy under `.tmp/` with `test_recipient` and the table ID filled, `test_mode` true. Import inactive through the local API `http://127.0.0.1:5678/api/v1`. Bind the existing Gmail credential to `Send Notice Email`. Read back: name, inactive, MCP off, both save-data settings `none`, `test_mode` true.
2. **Publish** it so callers can run it (n8n 2.48.5: check whether Execute Workflow callers need the sub-workflow published; the ops alert was published).
3. **One test call** from the n8n editor with test input (for example kind `CONSIGN_MATCH`, ref `test:1`, short `TEST 1`, one fake line): one `[XB accounts TEST] Invoice check TEST 1` email reaches the operations inbox, with no Cc and Reply-To the operations inbox; one `ACCOUNTS-TEST` `sent` row in the log. A second identical call answers `held` `NOTICE_DUPLICATE`.
4. **Go live** (only after the test emails were seen): set `test_mode` false and fill `director`, `accounts_lead`, `accounts_inbox`; read back. Staff receive real notices from the next call.

## Rollback

- Back to test mode: set `test_mode` true (callers keep working; everything goes to the operations inbox again).
- Stop all accounts notices: unpublish (deactivate) the workflow. Callers then get an Execute Workflow error and answer it as their own failure; nothing reaches staff.
- The log rows stay; they hold no business data.

## Tests

[tests/test_accounts_notice_email_workflow.py](../tests/test_accounts_notice_email_workflow.py) runs the committed Code nodes offline with fake data: every kind in test and real mode, each refusal, the settings rules, duplicates, the flood caps, an unreadable log and the Gmail error code. `tests/test_ops_alert_email_workflow.py` proves `ACCOUNTS` rows never change an ops alert's fold or flood decision.
