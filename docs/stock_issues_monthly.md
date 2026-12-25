# Monthly stock issue email

On the 1st of each month, one email reports the stock issues of the month that just closed: units by reason, brand, model and location, straight from AutoCount. It goes to the owner first.

**Status:** built, not live. No task is installed, the workflow is not in n8n, and the files it reads are not published yet (see [Live steps](#live-steps)). This page holds no real figures, names or codes.

## What it does

| Part | What | Where |
| --- | --- | --- |
| The month's file | The nightly AutoCount export writes `stock_issues_<YYYY-MM>.json.gz` once, just after the month ends, and lists it in `analysis_manifest.json` ([data guide](autocount2-automation/AC2_DATA_GUIDE.md#consignment-and-stock-issue-months)) | AutoCount server, then Google Drive |
| The task | `\XB\XB-StockIssuesMonthly` runs [`scripts/stock_issues_monthly.py`](../scripts/stock_issues_monthly.py) every day at 09:00, 10:00, 11:00 and 12:00. It reads the two files from the Drive folder, checks them and builds the email. Once the month's email has gone it does nothing until the next month | Server PC |
| The send workflow | `Stock Issues Monthly - Send` ([export](../n8n-workflows/stock_issues_monthly_send.workflow.json)) checks what the task posts and hands it on | n8n on the server PC |
| The email | `XB Accounts Notice Email` sends the report (kind `STOCK_ISSUES_MONTHLY`, role OWNER); `XB Ops Alert Email` sends the alert when there is no report | n8n |

The task only reads the Drive files. It never opens AutoCount and never sends an email itself.

## The email

Subject: `[ Monthly Stock Issues Test ] Dec 2026: 123 Units in 45 Documents` while in test, the same without `Test` once live ([email subjects](email_subjects.md)).

- **Top line:** units, documents, items and how many of the units were consignment stock.
- **By reason, by brand, by model, by location:** the 23 largest rows, then one row for the rest and a Total. Every table adds up to the same units, except By reason's documents, which add up to the month's documents.
- **By model:** the items of one AutoCount model (the item class) under one brand are one row, with every reason and its units. The style code is the small print. An item with no model is its own row, by its description and item code.

### Definitions

| Word | Meaning |
| --- | --- |
| Units | Quantity on stock issue lines dated in the month, in the item's base unit. A line that puts stock back counts as minus |
| Documents | Stock issues dated in the month. Cancelled ones are left out |
| Reason | AutoCount has no reason field. The nightly export looks for words from its list in the issue's description (for example "exchange", "gift") and stores only the resulting reason, never the text |
| Other | The description has text, but no word on the list |
| No reason | The description is blank |
| No brand | The item has no brand in AutoCount |
| Brand name not shown, Name not shown | AutoCount has a name, but nothing of it is left in plain letters. A model then takes its description or item code where it can |
| Consignment units | Units of items that belong to a consignment supplier |

The month's file is written once and never rewritten. An issue that is keyed, changed or cancelled after that moment (the email gives the time) is not in this or any later report. Correct figures after that come from AutoCount.

A month with no stock issue at all still sends an email: `Dec 2026: no stock issues, please check`, marked WARN. It is a true zero from a good file, but unusual enough to look at.

## The checks (all or nothing)

The email goes only when all of these hold. Otherwise nobody gets figures.

1. The manifest is there, readable, and lists the month's file once.
2. The file's bytes match the hash in the manifest.
3. The file is in the expected form, is for the right month, covers it to the last day, and was built after the month ended.
4. The rows add up to the file's own counts (rows, items, documents, units), and those match the manifest.
5. The built report passes the same check the sender applies.

## A held month

When a check fails the month is held. The task tries again every hour to 12:00, and again every day until the month ends. From 12:00 on the 1st, each cause (code and part) sends one alert: `[ Monthly Stock Issues ] Email Not Sent`. It names the last day the task will try. A month still held in the last three days before it is given up sends each cause once more. The alert's last line reads `Code: <hold code> | Part: <part> | Run: <run id>`. The email goes by itself on the first run that finds good files.

| Code | Part | Usual cause | Do |
| --- | --- | --- | --- |
| `files_missing` | `manifest`, `month_file` | Google Drive has not synced, or the nightly export did not write the month | Check Google Drive for desktop on the server PC, then the stock export's own alerts |
| `stale_data` | `manifest`, `month_file` | The nightly export has not finished a run since the month ended | Check the stock export's own alerts |
| `unreadable` | `manifest`, `month_file` | A half-synced or damaged copy, or a file in a form this version does not know | Wait for the next sync. If it repeats, report it to the automation programme with the run id |
| `unreadable` | `state` | The task cannot read its own note of what it already sent (`stock_issues_monthly_state.json` in the record folder). It sends no report, so nothing goes twice. The alert comes once a day, from the 12:00 run (a run by hand after 12:00 sends another) | Look at the file. Move it aside only if that month's email has not arrived |
| `tie_out` | `month_file` | The file does not match the manifest, or its rows do not add up: usually a sync caught half-way | Wait for the next sync. If it repeats, report it with the run id |
| `report_invalid` | `report` | The built email did not pass the check: a bug | Report it with the run id |

If the month ends before it is fixed, that month's email is never sent: for December, the last try is 31 January at 12:00. The figures stay in the month's file.

Other problems:

| You see | Means | Do |
| --- | --- | --- |
| No email and no alert by 13:00 on the 1st | The task did not run, or n8n is down. Once `stock_issues_monthly` is `on` in the daily health settings, the next 07:30 health email says so too ([report jobs that did not run](daily_health_check.md#report-jobs-that-did-not-run)) | Check the task in Task Scheduler, then n8n. Start the late run through the task: `Start-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-StockIssuesMonthly'` |
| Daily health counts a failed email, and `xb_alert_email_log` has a `STOCK-ISSUES` row | The send workflow could not hand the report to a sender: `call_failed` (a sender is unpublished) or `rejected` (a sender does not know this kind yet) | Publish or update the sender. The task tries again |

## Settings

Copy [`config/stock_issues_monthly.example.json`](../config/stock_issues_monthly.example.json) to a private folder outside every repository.

| Key | Value |
| --- | --- |
| `stock_folder` | The Drive folder that holds `analysis_manifest.json` and the month files |
| `record_dir` | A private folder for the state file and one record per month (the record holds that month's figures) |
| `final_attempt_hour` | `12`: from this hour on the 1st, a held month sends its alert |
| `send.enabled` | `false` until the live step below. While false, runs check and record but post nothing |
| `send.webhook_url` | `http://127.0.0.1:5678/webhook/<private path>` |
| `send.auth_header_name` | The header name of the n8n Header Auth credential |
| `send.secret_credential_target` | The Windows Credential Manager entry with its secret. The secret is never in the file or on screen |

## Commands

Each prints one line of codes, never figures (`check` also prints the subject line).

| Command | Does |
| --- | --- |
| `stock_issues_monthly.py check-settings --config <file>` | Checks the settings file only |
| `stock_issues_monthly.py check --config <file> [--write-event <private file>]` | Reads and checks, sends and records nothing. `--write-event` saves the built email data for a look |
| `stock_issues_monthly.py run --config <file> [--month <YYYY-MM>]` | What the task does. `--month` accepts last month only |

Exit codes: 0 done (sent, already sent or held), 1 the post failed or the report did not pass its check, 2 settings refused, 3 internal error.

## Live steps

Each step needs its own owner OK through the Controller. Nothing here has been run.

| Step | Do | Check | Undo |
| --- | --- | --- | --- |
| 0 | Wait until the nightly export publishes the consignment and stock issue month files and Drive holds the first `stock_issues_<YYYY-MM>.json.gz`. Without it every month is held | The file is in the manifest | - |
| 1 | **The senders:** back up the live `XB Accounts Notice Email` and `XB Ops Alert Email` with their sha256, check them for drift, then update both from the merged exports, keeping every private value, `test_mode`, `live_kinds` and the credential, and adding the export's `buying_lead` setting to `Notice Settings` as its placeholder (without it the sender refuses every email). Publish | Read back: only the new kinds, their names, that setting and the notes differ. `STOCK_ISSUES_MONTHLY` is not in `live_kinds` | Restore the backups |
| 2 | **The send workflow:** fill `REPLACE_WITH_STOCK_ISSUES_WEBHOOK_PATH`, `REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID`, `REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID` and `REPLACE_WITH_ALERT_LOG_TABLE_ID` in a private import copy, import it inactive, bind the Header Auth credential, publish | Inactive on import, no saved executions, not available in MCP. The webhook answers after publishing | Unpublish it |
| 3 | **The task, off:** make a pinned clone of the merge commit and the private settings file (`send.enabled` false). Run `install_stock_issues_monthly_task.ps1 -DryRun`, then without it. First do step HJ1 of the [daily health check](daily_health_check.md#report-jobs-that-did-not-run), which adds this task to its settings as `not_installed` | The task is there and Disabled. `check` prints `send` | `Unregister-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-StockIssuesMonthly'` |
| 4 | **First email, by hand:** set `send.enabled` to true and `run` once | One `[ Monthly Stock Issues Test ]` email in the owner's inbox, one `ACCOUNTS-TEST` `sent` row. A second `run` prints `already_sent` | Set `send.enabled` to false |
| 5 | **Switch on:** enable the task, and set `stock_issues_monthly` to `on` in the daily health settings the same day (step HJ2 there) | On the next 1st the email arrives after 09:00 | `Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-StockIssuesMonthly'`, and set `stock_issues_monthly` back to `not_installed` |
| 6 | **Out of test:** when the owner is happy, fill `owner` in the sender's settings if it is still a placeholder and add `STOCK_ISSUES_MONTHLY` to `live_kinds` | The next subject has no `Test` | Take it out of `live_kinds` |

Anyone besides the owner needs a code change to the kind's roles in `XB Accounts Notice Email` and the owner's OK. The installer refuses a task that already exists; move it to a newer version with `scripts/xb_repoint_task_clone.ps1`.

## Privacy

Units only: the month file holds no price, cost, document number, supplier invoice or issue text. The email names brands, models and locations, so it stays inside the company. n8n saves no execution of the send workflow. The settings, state and record files stay on the server PC, outside every repository.
