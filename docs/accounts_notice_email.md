# Accounts notice email

`XB Accounts Notice Email` ([`n8n-workflows/accounts_notice_email.workflow.json`](../n8n-workflows/accounts_notice_email.workflow.json)) is the shared n8n sub-workflow that emails staff about accounts and sends the weekly and monthly sales reports, the monthly stock issue email, the weekly restock email and the item import email. It is the only route allowed to do that: `XB Ops Alert Email` stays the operations-only route and is not widened.

- **What starts it:** another n8n workflow, through Execute Workflow. It has no webhook and no schedule.
- **Callers:** the weekly AR/AP summary and the AP due reminder (AR/AP accounts notices), the consignment invoice check, **Sales Reports - Send** (the weekly and monthly sales reports, [sales_weekly.md](sales_weekly.md)), **Stock Issues Monthly - Send** (the monthly stock issue email, built, not live: [stock_issues_monthly.md](stock_issues_monthly.md); and the [weekly restock email](#weekly-restock-email-restock_weekly), built, not live), **Item Import - Send Emails** ([the emails about new stock items](item_sheet_reader.md#the-emails), built, not live), the Town Council notice intake and the SIMBA invoice intake (trial copies only, see [Intake trial copy](#intake-trial-copy-intake_trial)), and AP Approvals - Daily Notices ([AP approval notices](#ap-approval-notices-ap_approve-ap_posted)).
- **Status (24 Dec 2026):** live. `test_mode` is false and seven kinds are in `live_kinds`: the weekly AR/AP summary and the AP due reminder (real emails since 18 Dec 2026) and the five weekly sales reports (since 19 Dec 2026). The owner's mailbox stands in for every recipient role until the owner names the real ones. A kind that is not there goes only to `test_recipient`, the operations inbox; no consignment, AP approval, monthly sales, stock issue or restock kind is live yet. It was first imported at weekly sales step W2, in test mode. Each further live step below needs its own owner OK.

## The contract

### Input

| Key | Rule |
| --- | --- |
| `kind` | The accounts family: `AR_OVERDUE_WEEKLY`, `AP_DUE`, `CONSIGN_MATCH`, `CONSIGN_REVIEW`, `AP_APPROVE`, `AP_POSTED`, and the test-only `INTAKE_TRIAL`. The sales family: `SALES_WEEKLY_SHOPIFY`, `SALES_WEEKLY_MG`, `SALES_WEEKLY_JBM`, `SALES_WEEKLY_MARKETPLACE`, `SALES_WEEKLY_ALL`, `SALES_MONTHLY_ALL`. The stock family: `STOCK_ISSUES_MONTHLY`, `RESTOCK_WEEKLY`, `ITEM_IMPORT`. |
| `ref` | The caller's idempotency key, `^[A-Za-z0-9_:.+-]{1,80}$`. Examples: `week:2026-12-07`, `apdue:2026-12-09`, `consign:<supplier>-<invoice no>`, `apapprove:2026-12-11`, `trial:<source>-<Gmail message id>`. |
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

A `report` is plain data: the sender decides every colour, size and layout from it, so a caller can never put markup, an image or a recipient into the email. The one link it can ask for is the button of a `board`, to a page on `https://claude.ai/`.

| Field | Rule |
| --- | --- |
| `title`, `headline` | Text, 1-200 characters. |
| `period` | Text, 0-200 characters (for example `Week of Mon 7 Dec 2026`). |
| `kpis` | 0-4 figure tiles: `label` and `value` (1-60 characters), `tone` (`none`, `pos` good news in green, `neg` bad news in red), optional `delta` (starts with `+`, `-` or `=`, at most 40 characters; shown as a coloured pill) and `note` (at most 120). |
| `sections` | 1-6 numbered sections: `heading` (1-120; may be blank in a table-first report, then no heading is shown), optional `intro` (at most 200), `kind`, `columns`, `rows`. |
| `kind` `table` | 1-6 `columns` (`label` 1-60 characters, `align` `left` or `right`, optional `badge` true: each cell of that column is blank or a status word `FAIL`, `WARN`, `OK`, `TO DO`, `INFO`, `CHECK` or `WAITING`, shown as a square badge); 1-25 `rows`, each with one cell per column. Number (right-aligned) and badge columns stay on one line; text columns wrap, so a table fits a phone. |
| `kind` `bullets` | No columns; 1-25 rows of one cell each. |
| a row | `cells` (each at most 120 characters, the first not blank), optional `tag` (a small grey code after the first cell, at most 40), `sub` (a grey second line, at most 200), `bar` (a share bar, a whole number 0-100, tables only), `style` (`none`, `item` indented, `muted` grey, `total` bold with a rule above, `band_red`, `band_amber`, `band_navy` coloured band headings) and `tones` (one per cell: `none`, `pos`, `neg`, `muted`, `warn` amber). |
| `notes` | 0-4 lines, 1-200 characters, shown in a notes box (0-2 lines in a table-first report, shown as small print). |
| `status` | Optional: `FAIL`, `WARN`, `OK`, `TO DO` or `INFO`. A report with a `status` is **table-first** (see Email format). Anything else is `NOTICE_REPORT_VALUE`. |
| `next` | Optional: one line, 1-200 characters, shown as the Next box and the text part's `Next:` line. |
| `board` | Optional: the drawing of the two All channels sales emails ([the scoreboard](sales_weekly.md#the-scoreboard)). The HTML then shows it instead of the tables; the text part keeps the tables. Closed too: names, amounts as text, whole numbers for the bars, colours by name. Its shape is `XB_BOARD.shapes` in the shared renderer. No other sender takes it (`NOTICE_REPORT_KEYS`). |

All text is printable ASCII, and the whole report is at most 60,000 characters of JSON. Anything else is `rejected` with a `NOTICE_REPORT_*` code and no email.

### Email format

Every notice is one message with a plain-text part and an HTML part, sent through the Gmail API `messages.send` call with the Gmail OAuth2 credential (the Gmail node cannot send a plain-text part alongside HTML).

- **With a table-first `report`** (it has a `status`): a navy band with the brand line, the title, the status badge and the period; the headline; figure tiles if any; the tables (a blank heading shows none); the Next box; then the notes and the footer as small print. The text part is built from the same report: `TITLE`, `STATUS | period`, headline, figures, the column labels and one `- a | b | c` line per row, `Next: ...`, `--`, the notes, the footer line. The subject and the recipients still come only from the kind, never from the report.
- **With any other `report`:** the HTML is the staff report layout (navy header band, headline, figure tiles, numbered tables with share bars and totals, notes, footer). The text part is rendered from the same report: headline, figures, numbered sections, notes and the fixed footer.
- **Without one:** the HTML draws the `lines` in the one email design ([email_design.md](email_design.md)): navy band, first line in bold, a What / Detail table, the Next box and small print; the text part is the head (in test mode), the lines and the one-line small print. Since the table-first change (email tables E1) that small print is one line instead of two.
- **Test mode** puts the `TEST: would go to ...` line in a yellow banner at the top of both layouts, so the operations inbox previews the real look.
- **Fallback:** if the HTML cannot be built, or is over 80,000 characters (Gmail clips messages over about 102 KB), the notice is still sent, text-only, with the lines text. The log row and the answer then carry `render_failed`.
- Every caller string is HTML-escaped and only ever shown as text. The renderer has one source, [`n8n-workflows/shared/xb_email_render.js`](../n8n-workflows/shared/xb_email_render.js); `python n8n-workflows/scripts/generate_email_render.py` copies it into the **Validate Notice Request** and **Render Email** Code nodes, and a test fails if a copy differs. Edit the source, never the node.

### Kinds and recipients

Recipients are roles, fixed per kind. Each role has one address, set only in the `Notice Settings` node of the live copy.

| kind | Subject label | To | Cc |
| --- | --- | --- | --- |
| `AR_OVERDUE_WEEKLY` | Overdue customers | DIRECTOR | ACCOUNTS_LEAD |
| `AP_DUE` | Supplier payment due | DIRECTOR | ACCOUNTS_LEAD |
| `CONSIGN_MATCH` | Invoice check | ACCOUNTS_INBOX | - |
| `CONSIGN_REVIEW` | Invoice check - please review | ACCOUNTS_INBOX | DIRECTOR |
| `AP_APPROVE` | Invoices to approve | ACCOUNTS_INBOX | DIRECTOR, ACCOUNTS_LEAD |
| `AP_POSTED` | Invoice posting | ACCOUNTS_INBOX | DIRECTOR, ACCOUNTS_LEAD |
| `INTAKE_TRIAL` | Intake trial copy | `test_recipient` only, always | - |
| `SALES_WEEKLY_SHOPIFY`, `SALES_WEEKLY_MG`, `SALES_WEEKLY_JBM`, `SALES_WEEKLY_MARKETPLACE`, `SALES_WEEKLY_ALL` | Weekly sales | DIRECTOR, SALES_LEAD | OWNER |
| `SALES_MONTHLY_ALL` | Monthly sales | DIRECTOR, SALES_LEAD | OWNER |
| `STOCK_ISSUES_MONTHLY` | Monthly stock issues | OWNER | none |
| `RESTOCK_WEEKLY` | Weekly restock | BUYING_LEAD | none |
| `ITEM_IMPORT` | Item import | The addresses on [its list](#the-list-of-addresses-item_import), else OWNER | none |

| Family | Reply-To | Small print in real mode (after `<kind> | <ref> | `) | Header band |
| --- | --- | --- | --- |
| accounts | ACCOUNTS_INBOX | Replies go to the accounts inbox. | X-BOUNDARIES - ACCOUNTS |
| sales | OWNER | Replies go to the owner. | X-BOUNDARIES - SALES |
| stock | OWNER | Replies go to the owner. | X-BOUNDARIES - STOCK |

Reply-To never points at the mailbox of the account that sends (the existing n8n Gmail credential).

### The list of addresses (`ITEM_IMPORT`)

Only this kind has a list, so that people can be added without a change in n8n. The other kinds never read it.

- **Where:** the Google Sheet of the setting `recipient_sheet`, tab `Recipients`, headings `notice` and `address`, each once in the first row. A row with `ITEM_IMPORT` under `notice` adds its address. Capital letters in an address do not matter.
- **Checked:** only single addresses at the same domain as the `owner` setting, at most 20. The small print says how many were left out, and why.
- **The owner alone** gets the email while there is no list, when `recipient_sheet` is no sheet ID (a whole link, a blank), when the list cannot be read within three tries, when a heading is missing or there twice, and when no address on it can be used. Except while there is no list, the small print says why.
- **In test mode** the list is not read: the email goes to the operations inbox.
- The input can still never name a recipient.

### Test mode and real mode

A kind is sent for real only when `test_mode` is false **and** the kind is listed in `live_kinds`. So one family, or one kind, can go live while the others stay in test.

- **Test mode** (`test_mode` true, the import default, or the kind not in `live_kinds`): the notice goes only to `test_recipient` (the operations inbox, which is the owner's). The subject has `Test` in the bracket (`[ Accounts Test ] ...`). The first body line names the roles it would go to, for example `TEST: would go to DIRECTOR, SALES_LEAD, cc OWNER`: roles, never addresses. Only `test_recipient` must be set.
- **Real mode** (`test_mode` false and the kind in `live_kinds`): the same subject without `Test` (names and words: [email subjects](email_subjects.md)). Every role the kind sends to, copies or replies to must hold exactly one address; otherwise the notice is `rejected` `NOTICE_SETTINGS` and nothing is sent.
- `live_kinds` is empty or a comma-separated list of kind names with no spaces (for example `AR_OVERDUE_WEEKLY,AP_DUE`). Any other value, or a name that is not a kind, is `rejected` `NOTICE_SETTINGS` for every call.
- `INTAKE_TRIAL` is test-only: it goes to `test_recipient` whatever `test_mode` and `live_kinds` say, and listing it in `live_kinds` is `rejected` `NOTICE_SETTINGS` for every call.
- Every body ends with one fixed small-print line: `<kind> | <ref> | ` and either "Replies go to the accounts inbox." ("Replies go to the owner." for sales and stock) or "Test mode: sent to the operations inbox only.", for example `AR_OVERDUE_WEEKLY | week:2026-12-07 | Replies go to the accounts inbox.`

### Intake trial copy (`INTAKE_TRIAL`)

While the supplier invoice intakes are trialled (owner, 8 Dec 2026), every intake run that acts on an email (files an invoice, writes a review note, or raises a consignment check result) sends the owner one short copy. Runs that ignore an email send nothing. The intake's `trial_copy` setting switches it on (true at go-live) and off (a settings-only live edit, owner phrase "OK stop intake trial copies").

- **Recipient:** always `test_recipient` (the operations inbox), even after `test_mode` is false, so it can never reach staff. Subject for example `[ SIMBA Bills Test ] Filed, Dec 2026`; first body line `TEST: intake trial copy, always sent to the operations inbox only`; logged as `ACCOUNTS-TEST`.
- **Closed shape** (anything else is `rejected` and nothing is sent):

| Field | Rule |
| --- | --- |
| `ref` | `trial:<tc, consign or simba>-<the full Gmail message id, lowercase hex>` (`NOTICE_REF`) |
| `short` | `<SOURCE> <RESULT> <MON YYYY>`, or `<SOURCE> <RESULT> month unknown`, matching lines 1-3 (`NOTICE_SHORT`) |
| `lines` | exactly six, in this order (`NOTICE_LINES`): `Source: TC` / `CONSIGN` / `SIMBA`; `Result: <RESULT>` (TC and SIMBA: `FILED` or `REVIEW`; CONSIGN: `MATCH`, `MISMATCH` or `CANNOT_CHECK`); `Month: <MON YYYY>` or `Month: unknown`; `Invoice number: ...<last 1-3 letters or digits>` or `Invoice number: none`; `Drive file: https://drive.google.com/file/d/<file id>/view` or `Drive file: none`; `Gmail message: ...<last 3 characters of the ref's message id>` |
| `report` | not allowed (`NOTICE_KEYS`); `null` is the same as none |

- No amount, address, supplier invoice text or email text can fit these lines.
- **Answer:** as every kind. The intakes treat `sent`, or `held` `NOTICE_DUPLICATE` (the same email run again), as done; anything else is a trial copy failure: the filing stays, and the run fails after the batch with one `TC-NOTICE` or `CONSIGN-INV` alert naming the Gmail message id's last 3 characters.

### AP approval notices (`AP_APPROVE`, `AP_POSTED`)

Sent once a day by AP Approvals - Daily Notices ([ap_approvals.md](ap_approvals.md)): `AP_APPROVE` when invoices wait for approval, `AP_POSTED` when the AutoCount AP poster answered in the last 24 hours. Both stay in test until the AP approvals go-live adds them to `live_kinds`.

Each is a **table-first report** with a fixed table, **Supplier / Invoice / Dated / Status**; `AP_APPROVE` has a second one, **Do not approve**, when a waiting invoice is marked so. The shape is closed: the check reads the request back into its facts (counts, date, time, page link and, per row, supplier, invoice last 3, date, status and the poster's codes or AutoCount number), rebuilds it with the same code Daily Notices builds it with (`apNoticeRequest`, block `notice` of [`n8n-workflows/shared/xb_ap_approvals.js`](../n8n-workflows/shared/xb_ap_approvals.js), copied into **Validate Notice Request** by `generate_ap_approvals_code.py`), and accepts it only when the rebuild is identical. Anything else is `rejected` and nothing is sent:

| Field | Rule |
| --- | --- |
| `ref` | `apapprove:<YYYY-MM-DD>` or `apposted:<YYYY-MM-DD>`, a real date (`NOTICE_REF`): one of each a day, a second is `held` `NOTICE_DUPLICATE` |
| `short` | `<n> waiting`, then `, <k> to key by hand` and `, <s> no supplier` when there are any, or `<p> posted, <h> held, <x> not posted, <c> cancelled, <d> dry run`, at least one (`NOTICE_SHORT`) |
| `report` | required (`NOTICE_KEYS` without one). `title` `<n> invoices to approve` (`1 invoice to approve`), with the others `<n> to approve, <k> to key by hand, <s> with no matching supplier`, with only marked ones `<k> invoices to key by hand`, or `Invoice posting, last 24 hours`; `status` `TO DO` (`AP_POSTED`: `INFO` when nothing was posted, held or not posted); `period` `<Ddd> <d Mon YYYY>, <HH:MM> SGT` of the ref's day; a fixed headline (`AP_POSTED`: `In the last 24 hours: <short>.`); no figures, no notes; one table with no heading, and for marked invoices a second one with the heading `Do not approve` and a fixed line that asks accounts to key them by hand. Rows: one per entry, at most 20 (10 in the second table), then a grey `And <m> more` row. Cells: supplier name (or `Unknown supplier`), `...<last 1-3 letters or digits>` (or `no number`), the invoice date day-first (`5 Nov 2026`, or `unknown`), and the status: a `WAITING` or `CHECK` badge (`AP_APPROVE`; amber `By hand` in the second table), or `Posted` (green, grey line `AutoCount <PI number>` when known), `Held` (amber, `Tried again by itself (<reason codes>)`, or `Tried again tonight by itself, no action needed (<reason codes>)` when the codes include `ac2_login_refused`, `Accounts key it into AutoCount by hand (<reason codes>)` with `invoice_no_too_long`, `Accounts key it by hand, with a suffix on the number such as -R1 (<reason codes>)` with `supplier_invoice_no_used_by_cancelled`; of more than 120 characters of codes only the one that decides these words is shown), `Not posted` (red, `Fix the cause, clear Approve and tick it again (<reason codes>)`; either can say `(see the note in the Sheet)`), `Cancelled`, `Dry run` (`Would post` or `Would hold`). `next`: `Tick Approve on the approval page or in the "AP approvals" Sheet: <link>` (with marked ones `Tick Approve on the WAITING rows only, on the approval page ...`, with only marked ones `Key them into AutoCount by hand. They are on the approval page ...`), or `Check posted invoices in AutoCount. Notes are on the approval page or in the "AP approvals" Sheet: <link>` (without a page link: `... in the "AP approvals" Sheet (Google Drive, Shared with me).`). Anything else: `NOTICE_REPORT_VALUE` (or a shared `NOTICE_REPORT_*` code) |
| `lines` | the text-only fallback, built from the same facts (`NOTICE_LINES`): `<title> (<status>, <period>)`, the headline, `Supplier \| Invoice \| Dated \| Status`, a table's heading and line when it has them, one `- <cells joined by " \| ">` line per row (with `: <grey line>` when it has one), `And <m> more.` when over 20, `Next: <next>` |

- No amount, address or free text can fit: the amounts are on the approval page and in the Sheet.
- The sender and Daily Notices must run the same `notice` block: an older sender refuses the new notices (`NOTICE_KEYS`), a newer one refuses the old lines-only notices. Update both together (live step 10).

### Weekly restock email (`RESTOCK_WEEKLY`)

Every Monday one email says what to order and what to move, in units. Staff type reorder levels in the stock master sheet: one for the total, and one for each place that wants its own. A size is low when its stock is at or below a level. An empty level is not watched. The restock job ([scripts/restock_list.py](../scripts/restock_list.py), runbook [restock_list.md](restock_list.md)) works out the list on the server PC every hour, and on Monday posts the email to **Stock Issues Monthly - Send**, the workflow that already sends the monthly stock issue email. That workflow checks it and hands it to this sender. Built, not live.

The workflow keeps its name because the monthly task's live steps, its runbook and the tests use it. Rename it only together with those.

- **Recipient:** BUYING_LEAD only, no Cc; replies go to OWNER. In test mode it goes to the operations inbox.
- **Subject:** `[ Weekly Restock ] 28 Dec 2026: 3 to Order, 2 to Move`.
- **Duplicate key:** `RESTOCK_WEEKLY:week:<Monday>`, so one week's email goes once.
- **A held week** sends no restock email. `XB Ops Alert Email` sends operations one alert, `[ Weekly Restock ] Email Not Sent` (system `AC2-STOCK`, key `restock_weekly_held:<hold code>:<part>`).

#### What the restock job sends

The first example is what the job builds from a made-up week, and [tests/test_restock_list.py](../tests/test_restock_list.py) fails when the two differ. [tests/test_stock_issues_monthly_send_workflow.py](../tests/test_stock_issues_monthly_send_workflow.py) sends both examples through the real workflow code. Every item, place and figure is made up.

One POST to the same webhook, with the same header and secret, as the monthly stock issue task. A week with an email:

```json
{
  "schema": "xb.restock_weekly.v1",
  "event": "restock_weekly",
  "run_id": "rw-20261228T081500-abc123",
  "week": "2026-12-28",
  "outcome": "send",
  "hold_code": null,
  "held_part": null,
  "notices": [{
    "kind": "RESTOCK_WEEKLY",
    "ref": "week:2026-12-28",
    "short": "28 Dec 2026: 3 to order, 2 to move",
    "lines": [
      "5 of the 6 items on the list are low (8 of 9 sizes).",
      "## Order, nothing on order yet",
      "- Example Camp Mug, Green; Stock 0; Level 4; Shops and online total: 0 of 4",
      "- Example Trail Jacket, Black; Stock 5; Level 26; Shops and online total: S 0 of 9; M 5 of 17",
      "- Example Wool Socks, Grey; Stock 5; Level 5; Shops and online total: M 5 of 5",
      "## Please fix in the stock master sheet",
      "- Row 12, Example marketplaces: the level is not a whole number",
      "## Notes",
      "- The total is the main store, the shops, online and goods on the way. Wholesale is not in it.",
      "- A place without a level is not watched. A place is never asked to give stock it needs for its own level."
    ],
    "report": {
      "title": "28 Dec 2026: 3 to order, 2 to move",
      "status": "TO DO",
      "period": "Stock at 08:00, Mon 28 Dec 2026 - units - AutoCount",
      "headline": "5 of the 6 items on the list are low (8 of 9 sizes).",
      "kpis": [],
      "sections": [
        {"heading": "Order, nothing on order yet", "kind": "table",
         "intro": "Stock is at or below the level, and moving stock does not solve it.",
         "columns": [{"label": "Item", "align": "left"}, {"label": "Stock", "align": "right"}, {"label": "Level", "align": "right"}],
         "rows": [
           {"cells": ["Example Camp Mug, Green", "0", "4"], "sub": "Shops and online total: 0 of 4"},
           {"cells": ["Example Trail Jacket, Black", "5", "26"], "sub": "Shops and online total: S 0 of 9; M 5 of 17", "tag": "New"},
           {"cells": ["Example Wool Socks, Grey", "5", "5"], "sub": "Shops and online total: M 5 of 5"}]},
        {"heading": "Order, already on order", "kind": "table",
         "columns": [{"label": "Item", "align": "left"}, {"label": "Stock", "align": "right"}, {"label": "Level", "align": "right"}, {"label": "On order", "align": "right"}],
         "rows": [
           {"cells": ["Example Wool Socks, Grey", "4", "6", "24"], "sub": "Example shop and website: L 4 of 6 (24 on order)"}]},
        {"heading": "Move stock", "kind": "table",
         "intro": "The place is low, and another place can spare enough.",
         "columns": [{"label": "Item", "align": "left"}, {"label": "Stock", "align": "right"}, {"label": "Level", "align": "right"}, {"label": "Can spare", "align": "right"}],
         "rows": [
           {"cells": ["Example Trail Jacket, Black", "1", "3", "7"], "sub": "To Example shop and website, from Example main store 6, Example marketplaces 1: L 1 of 3"},
           {"cells": ["Example Rain Shell, Blue", "2", "5", "10"], "sub": "To Example wholesale, from Example main store 10: M 2 of 5"}]},
        {"heading": "By place", "kind": "table",
         "intro": "Sizes at or below the place's own level.",
         "columns": [{"label": "Place", "align": "left"}, {"label": "Low", "align": "right"}, {"label": "Move", "align": "right"}, {"label": "Order", "align": "right"}],
         "rows": [
           {"cells": ["Example shop and website", "2", "1", "1"], "sub": "3 sizes watched"},
           {"cells": ["Example marketplaces", "1", "0", "0"], "sub": "3 sizes watched, 1 on the way"},
           {"cells": ["Example wholesale", "1", "1", "0"], "sub": "1 size watched"}]},
        {"heading": "Please fix in the stock master sheet", "kind": "bullets",
         "columns": [],
         "rows": [
           {"cells": ["Row 12, Example marketplaces: the level is not a whole number"]}]}
      ],
      "next": "Order the first list. Move what the Move stock list shows.",
      "notes": [
        "The total is the main store, the shops, online and goods on the way. Wholesale is not in it.",
        "A place without a level is not watched. A place is never asked to give stock it needs for its own level."
      ]
    }
  }]
}
```

A held week:

```json
{
  "schema": "xb.restock_weekly.v1",
  "event": "restock_weekly",
  "run_id": "rw-20261228T121500-abc123",
  "week": "2026-12-28",
  "outcome": "held",
  "hold_code": "unreadable",
  "held_part": "levels",
  "notices": []
}
```

All eight top-level keys are always there, and no others.

| Key | Rule |
| --- | --- |
| `run_id` | `rw-<YYYYMMDD>T<HHMMSS>-<6 of 0-9 a-f>` |
| `week` | The Monday of the current Singapore week, `YYYY-MM-DD`. Accepted from that Monday to its Sunday, so a run by hand later in the week works |
| `outcome` | `send`: exactly one notice, `hold_code` and `held_part` null. `held`: both filled, `notices` empty |
| `hold_code` | `files_missing`, `stale_data`, `unreadable`, `tie_out` or `report_invalid` |
| `held_part` | `stock` (the hourly stock files), `orders` (the open orders file), `levels` (the Reorder Level columns in the stock master sheet), `state` (the job's own record) or `report` (the built report) |
| notice | `kind` `RESTOCK_WEEKLY`, `ref` `week:<week>`, and `short`, `lines` and `report` as in [Input](#input) |

What goes in the notice:

| Field | Rule |
| --- | --- |
| `short` and the report's `title` | The same text: `<d Mon YYYY>: <n> to order, <m> to move`, counted in items (a style in one colour). `to order` is the first table, so units already on order do not count. Both numbers are always there when one of them is not 0. Else `<d Mon YYYY>: nothing new to order or move`, or `<d Mon YYYY>: nothing is low`. The counts are of everything, also when a table is cut |
| `headline` | How many of the items and sizes on the list are low, so lost levels show |
| `status` | `TO DO` when there is something to order or move, else `OK`. `WARN` when a table is cut, or when a level column that had levels last week has none now |
| `next` | `Order the first list.` and `Move what the Move stock list shows.`, each only when it applies, then `The full list is on the restock page.` when a table is cut. Left out when none applies |
| Tables | In this order, and an empty one is left out: **Order, nothing on order yet** (Item, Stock, Level), **Order, already on order** (also On order), **Move stock** (also Can spare). The lowest stock against its level comes first, so a cut table loses the least urgent |
| A row in them | One item and colour (at most 60 characters), and what it is low for: the total or one place. The figures are whole units, its low sizes added up. A size with nothing on order is always in the first table, also when another size of the same item is on order. A size low in total is listed under the total only |
| `sub` | At most 200 characters: the total or the place, then each size as `<size> <stock> of <level>`, with ` (<n> on order)` in the second table and ` (count needed)` when AutoCount shows less than zero. The Move table says `To <place>, from <place> <units>, ...`. Sizes that do not fit are counted: `and <n> more sizes` |
| `tag` | `New` when none of its sizes was low there in last week's email. Left out everywhere when last week had no email |
| Most rows | 20 in each table. With more, the last one says `And <n> more on the restock page` and its other cells are blank |
| By place | Always there: one row for each place with a level column (name at most 30 characters), counted in sizes. **Low** is **Move** plus **Order** plus what is on the way to it. `sub`: how many sizes it watches, or `No levels typed yet` |
| Bad cells | Last section, `Please fix in the stock master sheet`: bullets of at most 120 characters that name the row and the column, at most 10. With more, the last one says how many |
| `lines` | The text-only fallback, 1-40 lines: the headline, the first table with its `sub`, what to fix, and the notes |
| Never | A price, a cost, an address or a supplier's terms. Goods on order are shown, never added to stock. Text is plain ASCII, so a trademark sign or an accent is changed first |

These limits are lower than the shared report check, which does not enforce them. An email over 80,000 characters would lose its tables and go as plain `lines`. A test proves that the largest email within these limits keeps its tables. The job checks its own email against these rules before it sends it, and holds the week when one is broken ([restock_list.md](restock_list.md#the-email-checks-itself)).

What the job does with the answer:

| Answer | Meaning | The job |
| --- | --- | --- |
| 200 | Sent, already sent, or the held alert went | Marks the week, or that held cause, done |
| 503 | The send failed or was held back | Tries again at the next hour, up to the 12:15 run on Monday |
| 400, 422, 502, 500 | The event was refused, the sender refused it, the call failed, or an internal error | The same. 422 and 502 also leave a `STOCK-ISSUES` row in the log with the key above, which daily health counts |
| None | n8n did not answer | The same. Nothing is logged in n8n, so only the task's own error shows it |

The job posts a held event only from the last try on Monday (12:15): until then a held run just waits. A send that still fails at 12:15 raises no alert, because an alert would use the same route: the task then ends with an error every hour until the email is sent by hand. The alert tells the reader that the job tries hourly up to 12:15 on Monday, that it can be run by hand until Sunday, and to read "A held week" in `docs/restock_list.md`.

### Duplicates and flood

Settings in `Decide Send Or Hold`: `DEDUPE_DAYS = 30`, `KIND_CAP = 10`, `TOTAL_CAP = 25`.

- A `sent` row with the same `<kind>:<ref>` in the last 30 days: `held` `NOTICE_DUPLICATE`, no email.
- 10 `sent` of one kind, or 25 in all, in the last 24 hours: `held` `NOTICE_FLOOD`, no email. `ITEM_IMPORT` has its own limit of 40 (`OWN_CAP`) and does not count in the 25: it sends one email for each run that made items.
- Test mode logs as system `ACCOUNTS-TEST` and real mode as `ACCOUNTS`; each reads only its own rows, so test emails never hold back real ones.
- **The log is read twice.** **Read Recent Notices** takes the newest 1,000 rows of the system, for the flood. **Find Same Notice** asks for the `sent` rows of this very key, so a busy month never hides that a notice went already. When one of the two reads fails, nothing is sent (`NOTICE_LOG_READ_FAILED`).
- The log read and the insert are not one atomic step: two calls in the same second can both send (one duplicate at worst).

### Answer

Exactly `{ outcome, reason }`. It never throws to the caller.

| outcome | reason | Caller treats it as |
| --- | --- | --- |
| `sent` | empty, or `render_failed` (sent text-only because the HTML could not be built) | done |
| `held` | `NOTICE_DUPLICATE` | done (already sent) |
| `held` | `NOTICE_FLOOD` | retry later |
| `send_failed` | `no_connection`: no connection to Gmail on up to three tries, nothing was sent | retry later |
| `send_failed` | `no_answer` (no answer from Gmail, so the notice may have gone out), `http_<status>` (Gmail refused it) or `gmail_error` (anything else) | retry later |
| `send_failed` | `NOTICE_LOG_READ_FAILED` (the log could not be read, so nothing was sent rather than risk a duplicate) | retry later |
| `send_failed` | `NOTICE_INTERNAL` (a Code step gave no result: it stopped on an error, or n8n could not run it; nothing was sent, and the log has a row) | retry later |
| `rejected` | a `NOTICE_*` code above | a caller bug; retrying does not help |

The sender tries again by itself only when no connection to Gmail was made ([how](email_design.md#when-gmail-cannot-be-reached)). After `no_answer` it does not. When the caller then calls again, staff can get the notice twice, because Gmail may have taken the first one.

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
| `owner` | `REPLACE_WITH_OWNER_EMAIL` | set when the first sales or stock kind goes live |
| `buying_lead` | `REPLACE_WITH_BUYING_LEAD_EMAIL` | set when `RESTOCK_WEEKLY` goes live |
| `recipient_sheet` | `REPLACE_WITH_RECIPIENT_LIST_SPREADSHEET_ID` | optional: the sheet with the list of addresses for `ITEM_IMPORT`. Left as it is, empty or missing, the owner gets that email |

The five Data Table nodes carry `REPLACE_WITH_ALERT_LOG_TABLE_ID`: the ID of the existing `xb_alert_email_log` (no new table, no schema change). Addresses and IDs are set in the local, git-ignored import copy under `.tmp/` or in the n8n editor, never in this repository, a PR, an issue or a mailbox file.

## Live steps (each needs its own owner OK through the Controller)

1. **Import (test mode).** Back up nothing (new workflow). Prepare the import copy under `.tmp/` with `test_recipient` and the table ID filled, `test_mode` true. Import inactive through the local API `http://127.0.0.1:5678/api/v1`. Bind the existing Gmail OAuth2 credential to `Send Notice Email` (an HTTP Request node, predefined credential type Gmail OAuth2; the same credential the Gmail node used). Read back: name, inactive, MCP off, both save-data settings `none`, `test_mode` true.
2. **Publish** it so callers can run it (n8n 2.48.5: check whether Execute Workflow callers need the sub-workflow published; the ops alert was published).
3. **One test call** from the n8n editor with test input (for example kind `CONSIGN_MATCH`, ref `test:1`, short `TEST 1`, one fake line): one `[ Consignment Check Test ] TEST 1` email reaches the operations inbox, with no Cc and Reply-To the operations inbox; one `ACCOUNTS-TEST` `sent` row in the log, `code` empty. In Gmail, Show original lists a `text/plain` and a `text/html` part. A second identical call answers `held` `NOTICE_DUPLICATE`. A second test call with a fake `report` shows the report layout.
4. **Go live** (only after the test emails were seen): set `test_mode` false, fill `director`, `accounts_lead`, `accounts_inbox`, and list the accounts kinds being switched on in `live_kinds`; read back. Staff receive real notices of those kinds from the next call; every other kind stays in test.
5. **Sales kinds** (the weekly sales install, [sales_weekly.md](sales_weekly.md)): the update that adds them keeps `live_kinds` as it is and leaves `sales_lead` and `owner` as placeholders, so every sales report stays a `[ Weekly Sales Test ]` email to the operations inbox. Each sales kind goes live only by adding it to `live_kinds` (with `director`, `sales_lead` and `owner` filled), one owner OK per kind. `SALES_MONTHLY_ALL` is added by the monthly email's live step C1, in test mode, the same way.
6. **Intake trial copies** (executor step S0b of the intakes go-live, "OK invoice intakes setup"): back up the live copy, update it from the merged export so it accepts `INTAKE_TRIAL`, keeping every private value, `test_mode`, `live_kinds` and the published state; read back: the diff is the kind list, its checks and the two notes only. Rollback: re-apply the backup. Nothing else changes for the other kinds.
7. **AP approval notices** (step 2 of [ap_approvals.md](ap_approvals.md#live-steps-each-needs-its-own-owner-ok-through-the-controller-not-run-by-the-builder), "OK AP approvals setup"): back up the live copy, update it from the merged export so it accepts `AP_APPROVE` and `AP_POSTED`, keeping every private value, `test_mode`, `live_kinds` and the published state; read back: the diff is the two kinds, their check and the notes only. They go live only at "OK AP approvals go-live" (added to `live_kinds`). Rollback: re-apply the backup.
8. **AP approval notices, not posted** (step 4.1 of [ap_approvals.md](ap_approvals.md#live-steps-each-needs-its-own-owner-ok-through-the-controller-not-run-by-the-builder), "OK AP approvals on", before Daily Notices is updated): back up the live copy, update it from the merged export so `AP_POSTED` takes the `not posted` count, the `Not posted:` lines and the new last line (an approval AutoCount refused is never tried again by itself); keep every private value, `test_mode`, `live_kinds` and the credential; `PUT` it, then publish that version (`POST /workflows/<id>/activate`); read back: `active` true, `activeVersionId` equal to the new `versionId`, and the diff is the `AP_POSTED` check and its notes only. Rollback: `PUT` the backup and activate it again, while Daily Notices is off. (Folded into step 10 when E4 has merged by then.)
9. **Table-first email (email tables E1)**: back up the live copy (full GET, outside every repository, with its sha256; record `active`, `versionId`, `activeVersionId`); check it for drift against the export before E1 (only `Notice Settings` values, the table ids and the credential may differ). Take the backup and replace only the generated **Validate Notice Request** and **Render Email** code and the `Start Here` note with the merged export's (it accepts `status` and `next`, renders the table-first layout and cuts the footer to one small-print line); keep every private value, `test_mode`, `live_kinds` and the credential. `PUT` it, then `POST /workflows/<id>/activate`: a `PUT` alone saves a new version that callers do not run. Read back: `active` true, `activeVersionId` equal to the new `versionId`, the two Code nodes' sha256 equal to the export's, and no other difference from the backup. One test call from the editor with a `CONSIGN_MATCH` request that carries a table-first `report` (an `INTAKE_TRIAL` call cannot show the new layout: that kind refuses a report): one TEST email to the operations inbox in the new colours, with the status badge and table, ending in one small-print line. Then remove the pinned test data and leave the editor without saving; read back that `versionId` and `activeVersionId` are unchanged. Rollback: `PUT` the backup, activate it, read back `activeVersionId` = `versionId`; callers are unchanged.
10. **AP approval notices as tables (email tables E4)**, with AP Approvals - Daily Notices, as one step. If it runs before "OK AP approvals on", it is step 4.1 of [ap_approvals.md](ap_approvals.md#live-steps-each-needs-its-own-owner-ok-through-the-controller-not-run-by-the-builder) and needs nothing extra. Otherwise (Daily Notices already on), back up both, then, not around 09:00 and back to back: update this workflow's **Validate Notice Request** code and `Start Here` note from the merged export (`PUT`, `POST .../activate`, read back `activeVersionId` = `versionId` and the Code node's sha256); then update Daily Notices' **Build Daily Notices** code, **Send Accounts Notice** inputs (it now passes `report`) and `Start Here` note (`PUT`; it is active, so activate it again and read back the same way). Its `page_url` must be a claude.ai link with a path of at most 80 characters. Check first that `live_kinds` lists neither `AP_NOT_KEYED` nor `TC_MISSING` (both kinds are removed: a `live_kinds` that lists one refuses every call). Read back the next 09:00 run: one table-first TEST email per notice, no `AP_NOTICE_FAILED` alert. Rollback: re-apply both backups the same way, together.
11. **Monthly stock issue email** (step 1 of [stock_issues_monthly.md](stock_issues_monthly.md#live-steps)): back up the live copy, check it for drift, update it from the merged export so it accepts `STOCK_ISSUES_MONTHLY`, keeping every private value, `test_mode`, `live_kinds` and the credential, and adding the export's `buying_lead` setting (see step 12); publish; read back: the diff is the new kinds, their family and names, that setting, and the notes only. Rollback: re-apply the backup.
12. **Weekly restock email:** needs step 11, and the send workflow imported and published (step 2 of [stock_issues_monthly.md](stock_issues_monthly.md#live-steps)). If those have not run yet, do them from this version of the files and skip the rest of this step.
    - Back up three live workflows with their sha256 and check them for drift: this one, `XB Ops Alert Email` and `Stock Issues Monthly - Send`.
    - Update this one from the merged export. The new `buying_lead` setting and the new code must go in **one** update: the code refuses every kind (`NOTICE_SETTINGS`) while the setting is missing. Leave `buying_lead` as its placeholder. Keep every private value, `test_mode`, `live_kinds` and the credential.
    - Update `XB Ops Alert Email` (the two new names only), then `Stock Issues Monthly - Send` (its check and notes), keeping their private values and credentials. Publish each.
    - Read back: `active` true, `activeVersionId` equal to the new `versionId`, only those differences from the backups, and `RESTOCK_WEEKLY` not in `live_kinds`.
    - The first email is the restock job's own first run, by hand, in test mode (step 4 of [restock_list.md](restock_list.md#live-steps)). It goes live with its own owner OK (step 6 there): fill `buying_lead` and `owner`, and add `RESTOCK_WEEKLY` to `live_kinds`.
    - Rollback: re-apply the backups, `Stock Issues Monthly - Send` first.
13. **Wider emails in one design:** step D2 of [email_design.md](email_design.md#live-steps). Done 26 Dec 2026, 14:32.
14. **No email without a checked result:** step D5 of [email_design.md](email_design.md#live-steps). It also brings step 12's change of this workflow.
15. **Item import email** (step 1 of [item_sheet_reader.md](item_sheet_reader.md#live-steps)): back up the live copy with its sha256 and check it for drift. Update it from the merged export: the code of **Validate Notice Request**, **Decide Send Or Hold** and **Render Email**, the limit of 1,000 rows in **Read Recent Notices**, the four new steps **Find Same Notice**, **Kind Has A List**, **Read Recipient List** and **Choose Recipients** with their connections, and the two notes. **Find Same Notice** needs the ID of the same Data Table as the other log steps. Keep every private value, `test_mode`, `live_kinds` and the credentials. `recipient_sheet` may stay out: it is optional. Publish.
    - Read back: `active` true, `activeVersionId` equal to the new `versionId`, only those differences from the backup, and `ITEM_IMPORT` not in `live_kinds`. The next real notice of another kind arrives as before.
    - It goes live with its own owner OK (step 7 there), the list of addresses with another one (step 8 there).
    - Rollback: re-apply the backup, with **Item Import - Send Emails** switched off first, because the older sender refuses its kind.

## Rollback

- Back to test mode: set `test_mode` true, or take a kind out of `live_kinds` (callers keep working; those notices go to the operations inbox again).
- Stop all accounts notices: unpublish (deactivate) the workflow. Callers then get an Execute Workflow error and answer it as their own failure; nothing reaches staff.
- A live copy updated to a newer version of this file: republish the backup taken before the update (see the live steps).
- The log rows stay; they hold no business data.

## Tests

[tests/test_accounts_notice_email_workflow.py](../tests/test_accounts_notice_email_workflow.py) runs the committed Code nodes offline with fake data: every kind in test and real mode, `INTAKE_TRIAL` (always to the test recipient, its closed lines and short), `AP_APPROVE` and `AP_POSTED` (the table-first notices rebuilt from their facts, every refusal, the longest names, codes and page link, and the rendered email, in [tests/test_ap_approvals_workflows.py](../tests/test_ap_approvals_workflows.py)), the removed kinds `AP_NOT_KEYED` and `TC_MISSING` (refused, also in `live_kinds`), `live_kinds` (one family live while the other stays in test), each refusal (the `report` rules included), the table-first report (`status`, `next`, badge columns, hostile strings shown as text only, the kind's subject and roles kept, the test banner, the one-line small print), the settings rules, duplicates, the flood caps, an unreadable log, the error code, both email layouts and the text-only fallback. [tests/test_xb_email_render.py](../tests/test_xb_email_render.py) covers the shared renderer: HTML escaping, the line layout, the report check, the MIME message and that every copy matches the source. [tests/test_stock_issues_monthly_send_workflow.py](../tests/test_stock_issues_monthly_send_workflow.py) sends the two restock examples above, and events outside that agreement, through the send workflow and on into this sender. [tests/test_item_results_mail_workflow.py](../tests/test_item_results_mail_workflow.py) sends the item import emails through it: the list of addresses, a list that cannot be used, and the limit of its own. `tests/test_ops_alert_email_workflow.py` proves `ACCOUNTS` rows never change an ops alert's fold or flood decision.
