# Accounts notice email

`XB Accounts Notice Email` ([`n8n-workflows/accounts_notice_email.workflow.json`](../n8n-workflows/accounts_notice_email.workflow.json)) is the shared n8n sub-workflow that emails staff about accounts and sends the weekly sales reports. It is the only route allowed to do that: `XB Ops Alert Email` stays the operations-only route and is not widened.

- **What starts it:** another n8n workflow, through Execute Workflow. It has no webhook and no schedule.
- **Callers:** the weekly AR/AP summary and the AP due reminder (AR/AP accounts notices), the consignment invoice check, **Sales Weekly - Send Report** (the five weekly sales reports, [sales_weekly.md](sales_weekly.md)), and later the Town Council missing-notice check.
- **Status:** live in test mode. It was imported and published at weekly sales step W2, with `test_mode` true and no kind in `live_kinds`, so every notice goes as a TEST email to the operations inbox. Each further live step below needs its own owner OK.

## The contract

### Input

| Key | Rule |
| --- | --- |
| `kind` | The accounts family: `AR_OVERDUE_WEEKLY`, `AP_DUE`, `AP_NOT_KEYED`, `CONSIGN_MATCH`, `CONSIGN_REVIEW`, `TC_MISSING`. The sales family: `SALES_WEEKLY_SHOPIFY`, `SALES_WEEKLY_MG`, `SALES_WEEKLY_JBM`, `SALES_WEEKLY_MARKETPLACE`, `SALES_WEEKLY_ALL`. |
| `ref` | The caller's idempotency key, `^[A-Za-z0-9_:.+-]{1,80}$`. Examples: `week:2026-12-07`, `apdue:2026-12-09`, `consign:<supplier>-<invoice no>`, `notkeyed:<supplier>-<invoice no>`, `tc:2027-01`. |
| `short` | The subject tail: 1-100 printable ASCII characters, not blank. |
| `lines` | The body: 1-40 strings of printable ASCII, each at most 300 characters, at most 6,000 characters joined. Rendered by the caller from fixed templates. Required even with a `report`: it is the text-only fallback. |
| `report` | Optional (`null` or left out when the caller has none). A closed staff report for the polished layout; see [The report input](#the-report-input). |

Anything else is refused with no email and no log row:

| Reason | Meaning |
| --- | --- |
| `NOTICE_ITEM_COUNT` | The call carried more than one item. |
| `NOTICE_INPUT` | The item is not an object. |
| `NOTICE_KEYS` | A key is missing or extra (for example `to`: recipients are never taken from the input). |
| `NOTICE_KIND`, `NOTICE_REF`, `NOTICE_SHORT`, `NOTICE_LINES` | That field breaks its rule. |
| `NOTICE_REPORT_TYPE`, `NOTICE_REPORT_KEYS`, `NOTICE_REPORT_TEXT`, `NOTICE_REPORT_LIMIT`, `NOTICE_REPORT_VALUE` | The `report` has a wrong type, an unknown or missing key, a bad string, too many items, or a value outside its set (see below). |
| `NOTICE_SETTINGS` | `Notice Settings` is incomplete for this kind, or `live_kinds` is not a list of known kinds (see below). |

### The report input

A `report` is plain data: the sender decides every colour, size and layout from it, so a caller can never put markup, a link, an image or a recipient into the email.

| Field | Rule |
| --- | --- |
| `title`, `headline` | Text, 1-200 characters. |
| `period` | Text, 0-200 characters (for example `Week of Mon 7 Dec 2026`). |
| `kpis` | 0-4 figure tiles: `label` and `value` (1-60 characters), `tone` (`none`, `pos` good news in green, `neg` bad news in red), optional `delta` (starts with `+`, `-` or `=`, at most 40 characters; shown as a coloured pill) and `note` (at most 120). |
| `sections` | 1-6 numbered sections: `heading` (1-120), optional `intro` (at most 200), `kind`, `columns`, `rows`. |
| `kind` `table` | 1-4 `columns` (`label` 1-60 characters, `align` `left` or `right`); 1-25 `rows`, each with one cell per column. |
| `kind` `bullets` | No columns; 1-25 rows of one cell each. |
| a row | `cells` (each at most 120 characters, the first not blank), optional `tag` (a small grey code after the first cell, at most 40), `sub` (a grey second line, at most 200), `bar` (a share bar, a whole number 0-100, tables only), `style` (`none`, `item` indented, `muted` grey, `total` bold with a rule above, `band_red`, `band_amber`, `band_navy` coloured band headings) and `tones` (one per cell: `none`, `pos`, `neg`, `muted`). |
| `notes` | 0-4 lines, 1-200 characters, shown in a notes box. |

All text is printable ASCII, and the whole report is at most 60,000 characters of JSON. Anything else is `rejected` with a `NOTICE_REPORT_*` code and no email.

### Email format

Every notice is one message with a plain-text part and an HTML part, sent through the Gmail API `messages.send` call with the Gmail OAuth2 credential (the Gmail node cannot send a plain-text part alongside HTML).

- **With a `report`:** the HTML is the staff report layout (navy header band, headline, figure tiles, numbered tables with share bars and totals, notes, footer). The text part is rendered from the same report: headline, figures, numbered sections, notes and the fixed footer.
- **Without one:** the HTML lays the `lines` out with a headline, headings, lists and a footer; the text part is exactly the text the notice had before (head, lines, footer).
- **Test mode** puts the `TEST: would go to ...` line in a yellow banner at the top of both layouts, so the operations inbox previews the real look.
- **Fallback:** if the HTML cannot be built, or is over 80,000 characters (Gmail clips messages over about 102 KB), the notice is still sent, text-only, with the lines text. The log row and the answer then carry `render_failed`.
- Every caller string is HTML-escaped and only ever shown as text. The renderer has one source, [`n8n-workflows/shared/xb_email_render.js`](../n8n-workflows/shared/xb_email_render.js); `python n8n-workflows/scripts/generate_email_render.py` copies it into the **Validate Notice Request** and **Render Email** Code nodes, and a test fails if a copy differs. Edit the source, never the node.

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
| `SALES_WEEKLY_SHOPIFY`, `SALES_WEEKLY_MG`, `SALES_WEEKLY_JBM`, `SALES_WEEKLY_MARKETPLACE`, `SALES_WEEKLY_ALL` | Weekly sales | DIRECTOR, SALES_LEAD | OWNER |

| Family | Subject tag | Reply-To | Footer in real mode | Header band |
| --- | --- | --- | --- | --- |
| accounts | `[XB accounts]` | ACCOUNTS_INBOX | Replies go to the accounts inbox. | X-BOUNDARIES - ACCOUNTS |
| sales | `[XB sales]` | OWNER | Replies go to the owner. | X-BOUNDARIES - SALES |

Reply-To never points at the mailbox of the account that sends (the existing n8n Gmail credential).

### Test mode and real mode

A kind is sent for real only when `test_mode` is false **and** the kind is listed in `live_kinds`. So one family, or one kind, can go live while the others stay in test.

- **Test mode** (`test_mode` true, the import default, or the kind not in `live_kinds`): the notice goes only to `test_recipient` (the operations inbox, which is the owner's). Subject `[XB accounts TEST] <label> <short>` or `[XB sales TEST] <label> <short>`. The first body line names the roles it would go to, for example `TEST: would go to DIRECTOR, SALES_LEAD, cc OWNER`: roles, never addresses. Only `test_recipient` must be set.
- **Real mode** (`test_mode` false and the kind in `live_kinds`): subject `[XB accounts] <label> <short>` or `[XB sales] <label> <short>`. Every role the kind sends to, copies or replies to must hold exactly one address; otherwise the notice is `rejected` `NOTICE_SETTINGS` and nothing is sent.
- `live_kinds` is empty or a comma-separated list of kind names with no spaces (for example `AR_OVERDUE_WEEKLY,AP_DUE`). Any other value, or a name that is not a kind, is `rejected` `NOTICE_SETTINGS` for every call.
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
| `sent` | empty, or `render_failed` (sent text-only because the HTML could not be built) | done |
| `held` | `NOTICE_DUPLICATE` | done (already sent) |
| `held` | `NOTICE_FLOOD` | retry later |
| `send_failed` | `gmail_error` or `http_<status>`: a Gmail API error, or an error in `Render Email` itself (its error output goes through the same classifier; nothing was sent) | retry later |
| `send_failed` | `NOTICE_LOG_READ_FAILED` (the log could not be read, so nothing was sent rather than risk a duplicate) | retry later |
| `send_failed` | `NOTICE_INTERNAL` (an unexpected error in another Code node; nothing was sent) | retry later |
| `rejected` | a `NOTICE_*` code above | a caller bug; retrying does not help |

The send has no automatic retry: a retry after a timeout can send twice.

### Log

One row per accepted notice in the shared Data Table `xb_alert_email_log`: system `ACCOUNTS` or `ACCOUNTS-TEST`, severity `INFO`, key `<kind>:<ref>`, outcome `sent`, `held` or `send_failed`, the reason code (`render_failed` on a `sent` row that went text-only), `folded_count` 0, `sent_at`. No line text, amount or address. Schema: [ops_alert_email_log.md](ops_alert_email_log.md). The ops alert's own rules read only their own systems' rows, so these rows never affect operations alerts.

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
| `live_kinds` | empty | the kinds the owner has switched to real mode, comma-separated |
| `sales_lead` | `REPLACE_WITH_SALES_LEAD_EMAIL` | set when the first sales kind goes live |
| `owner` | `REPLACE_WITH_OWNER_EMAIL` | set when the first sales kind goes live |

The four Data Table nodes carry `REPLACE_WITH_ALERT_LOG_TABLE_ID`: the ID of the existing `xb_alert_email_log` (no new table, no schema change). Addresses and IDs are set in the local, git-ignored import copy under `.tmp/` or in the n8n editor, never in this repository, a PR, an issue or a mailbox file.

## Live steps (each needs its own owner OK through the Controller)

1. **Import (test mode).** Back up nothing (new workflow). Prepare the import copy under `.tmp/` with `test_recipient` and the table ID filled, `test_mode` true. Import inactive through the local API `http://127.0.0.1:5678/api/v1`. Bind the existing Gmail OAuth2 credential to `Send Notice Email` (an HTTP Request node, predefined credential type Gmail OAuth2; the same credential the Gmail node used). Read back: name, inactive, MCP off, both save-data settings `none`, `test_mode` true.
2. **Publish** it so callers can run it (n8n 2.48.5: check whether Execute Workflow callers need the sub-workflow published; the ops alert was published).
3. **One test call** from the n8n editor with test input (for example kind `CONSIGN_MATCH`, ref `test:1`, short `TEST 1`, one fake line): one `[XB accounts TEST] Invoice check TEST 1` email reaches the operations inbox, with no Cc and Reply-To the operations inbox; one `ACCOUNTS-TEST` `sent` row in the log, `code` empty. In Gmail, Show original lists a `text/plain` and a `text/html` part. A second identical call answers `held` `NOTICE_DUPLICATE`. A second test call with a fake `report` shows the report layout.
4. **Go live** (only after the test emails were seen): set `test_mode` false, fill `director`, `accounts_lead`, `accounts_inbox`, and list the accounts kinds being switched on in `live_kinds`; read back. Staff receive real notices of those kinds from the next call; every other kind stays in test.
5. **Sales kinds** (the weekly sales install, [sales_weekly.md](sales_weekly.md)): the update that adds them keeps `live_kinds` as it is and leaves `sales_lead` and `owner` as placeholders, so every sales report stays a `[XB sales TEST]` email to the operations inbox. Each sales kind goes live only by adding it to `live_kinds` (with `director`, `sales_lead` and `owner` filled), one owner OK per channel.

## Rollback

- Back to test mode: set `test_mode` true, or take a kind out of `live_kinds` (callers keep working; those notices go to the operations inbox again).
- Stop all accounts notices: unpublish (deactivate) the workflow. Callers then get an Execute Workflow error and answer it as their own failure; nothing reaches staff.
- A live copy updated to a newer version of this file: republish the backup taken before the update (see the live steps).
- The log rows stay; they hold no business data.

## Tests

[tests/test_accounts_notice_email_workflow.py](../tests/test_accounts_notice_email_workflow.py) runs the committed Code nodes offline with fake data: every kind in test and real mode, `live_kinds` (one family live while the other stays in test), each refusal (the `report` rules included), the settings rules, duplicates, the flood caps, an unreadable log, the error code, both email layouts and the text-only fallback. [tests/test_xb_email_render.py](../tests/test_xb_email_render.py) covers the shared renderer: HTML escaping, the line layout, the report check, the MIME message and that every copy matches the source. `tests/test_ops_alert_email_workflow.py` proves `ACCOUNTS` rows never change an ops alert's fold or flood decision.
