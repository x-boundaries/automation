# Daily health check (#325)

One email when any scheduled job fails silently. A read-only checker on the server PC runs at 07:30 SGT, judges every watched job OK, WARN or FAIL, and posts one codes-only event on loopback to the n8n workflow `XB Daily Health`. That workflow adds the n8n facts and mails the owner through the shared sender `XB Ops Alert Email`. No email when all is well, except the Monday heartbeat and the morning after a health email that could not be sent.

**Email only** (#288, owner 19 Nov 2026: "remove all telegram notifications"). Nothing in the health check uses Telegram.

- Checker: [`scripts/xb_daily_health.py`](../scripts/xb_daily_health.py) (read-only).
- Settings: `config/daily_health.local.json` on the server PC (git-ignored), copied from [`config/daily_health.example.json`](../config/daily_health.example.json).
- Installer: [`scripts/install_daily_health_task.ps1`](../scripts/install_daily_health_task.ps1) (dry run by default).
- n8n workflow: [`n8n-workflows/xb_daily_health.workflow.json`](../n8n-workflows/xb_daily_health.workflow.json) (live name `XB Daily Health`).
- Sender: [`n8n-workflows/ops_alert_email.workflow.json`](../n8n-workflows/ops_alert_email.workflow.json), system `HEALTH`, key `daily_health`.
- Tests: [`tests/test_xb_daily_health.py`](../tests/test_xb_daily_health.py) and [`tests/test_xb_daily_health_workflow.py`](../tests/test_xb_daily_health_workflow.py) (offline, fake data).

Building this changes nothing live. Every live step (section "Live steps") needs its own owner OK.

## Owner rule (printed in every email)

**No `[XB health]` email on a Monday by 09:00 means the checker is down: tell Claude.**

The Gmail filter is `[XB health]`. The subject carries the date, so a FAIL never hides in an old OK thread:

- `[XB health] 2 of 12 jobs need a look, Thu 19 Nov`: one or more jobs are WARN or FAIL (the status badge inside says which is worst).
- `[XB health] 1 of 12 jobs needs a look, Thu 19 Nov`: the same for one job.
- `[XB health] All 12 jobs OK, Mon 23 Nov`: Monday heartbeat, all 12 watched jobs OK.
- `[XB health] FAIL 1 jobs 2026-11-19`: the 08:15 dead-man, the 08:15 retry and the broken-check email keep this older line-only form.

## Email layout (table-first email)

The 07:30 email is table-first: the outcome first, one row per problem, the detail last. It is a `report` for `XB Ops Alert Email` (built with the shared `xbBrief` helper), so the sender lays it out and checks it.

- **Title** (also the subject after `[XB health] `): `<n> of <m> jobs need a look, <Day d Mon>` or `All <m> jobs OK, <Day d Mon>`. Status badge: the worst verdict (`FAIL`, `WARN` or `OK`), with the check time (`Thu 19 Nov 2026, 07:30 SGT`).
- **Headline**: which jobs failed and which need a look; the VM or Drive note first when both AC2 exports stopped.
- **Table** `Job | Status | Since | What is wrong`: one row per FAIL job (first), then per WARN job, each with its reasons as one sentence; then one OK row, `<n> other jobs`, naming the OK jobs (cut to `and N more` past 120 characters); then `Yesterday's email` (`INFO`) when yesterday's email could not be sent, and on Mondays `Checks this week` (`INFO`, how many of the last 7 daily checks ran).
- **Next** (WARN and FAIL only): `Forward this email to Claude.` once, in the Next box.
- **Small print**: one note with the paused jobs, the jobs not watched and the Monday rule. Over 200 characters the names drop their detail, then become counts; the rule is always whole.
- **Text-only fallback**: the `lines` keep the same rows, one per line (`- AC2 hourly stock export | FAIL | 19 Nov | No new run for 8 h (last 18 Nov 23:30)`), the Next line, and the paused, not-watched and Monday-rule lines in full. The sender sends them alone when the layout cannot be built, and logs `render_failed`; the next morning's check counts those emails (WARN `email_text_only` under `n8n_workflows`).

## When the owner forwards a health email

Owner rule (21 Nov 2026): the owner is emailed only about errors to fix, and the owner's only action is to tell Claude (#288, 22 Nov 2026). The 07:30 email carries that once, as its Next line `Forward this email to Claude.`; each row keeps its job label, reason text, codes and counts. The 08:15 dead-man FAIL, the 08:15 retry and the `Build Broken-Check Email` FAIL are line-only and end each problem line with `Next: forward this email to Claude.` Nothing sends the owner to n8n, the server PC, the VM or a runbook.

Claude's first look per job (these were the email's old `Next:` texts):

| Job id | First look |
| --- | --- |
| `member_tags` | The member sync daily summary. |
| `member_removals` | A read-only VM prompt for the AC2 server: `xb_member_removals.py status`, `digest --hours 24` and, for an open or held write or a hand-check case, `undo-list --show` on the VM screen only (never copied out). Then either a hand-fix list for staff (inside the company only) or the `resolve` / `release-held` step with the owner's OK words ([member_removals_runbook.md](autocount2-automation/member_removals_runbook.md), "Alerts and who acts"). For `status_missing` or an old run: the task `\XB\XB-MemberRemovals` on the VM and its status folder in Drive. |
| `ac2_stock_export` | The AC2 VM is on and signed in, then Task Scheduler "XB AC2 Hourly Stock Balance" ([stock_balance_hourly_runbook.md](autocount2-automation/stock_balance_hourly_runbook.md), "Failure classes"). |
| `stock_alert_route` | The stock alert workflow in n8n and its webhook secret on the VM ([stock_balance_hourly_runbook.md](autocount2-automation/stock_balance_hourly_runbook.md), "Error alerts"). |
| `arap_export` | The AC2 VM is on, then its AR/AP aging task ([arap_aging_runbook.md](autocount2-automation/arap_aging_runbook.md)). |
| `arap_alert_route` | The AR/AP alert workflow in n8n and its webhook secret on the VM ([arap_aging_runbook.md](autocount2-automation/arap_aging_runbook.md), "A3: error alerts"). |
| `ac2_sales_export` | The finance folder's `last_run_status.json` (`status`, `failure_class`, `build_failure_class`, `delivery`); if it is also old, the AC2 VM is on and its task "AC2 Sales Extract" ran at 02:40 ([sales_extract_runbook.md](autocount2-automation/sales_extract_runbook.md), "Failure classes"). |
| `sales_alert_route` | The sales alert workflow `AC2 Sales Extract - Error Alert` in n8n and its webhook secret on the VM ([sales_extract_runbook.md](autocount2-automation/sales_extract_runbook.md), "Error alerts"). |
| `ap_poster` | A read-only VM prompt for the AC2 server: the poster's `status` command (each row's ledger view and `login_hold`) and the last 24 h of lines in its `audit.jsonl` ([AP poster README](../autocount-ap-poster/README.md), "Failure and recovery"). `login_refused_night`: AutoCount clients left open overnight, the licence count, or the `AUTOPOST` user or its stored password; once fixed, the held rows post by themselves after the next night retry that logs in. `login_hold_overnight`: the night run failed first or did not run (read that run's cause). `readback_mismatch`, `posted_after_bridge_error`, `more_than_one_pi_with_marker`, `undo_failed`: accounts check that PI in AutoCount by hand; if in doubt, create `STOP` in the state folder first. `stopped`: the `STOP` file in the state folder is still there; it is deleted only once the reason it was made is closed. `poster_locked`: a run found `poster.lock` held. The task cannot cause this itself (IgnoreNew, and a 10-minute limit stops a hung run), so a hand-run poster command or a second task uses the same state folder; find and stop it. `poster_problems`: the bridge and undo codes in the audit lines of the last 24 h. For `status_missing` or an old run: the task `\XB\XB-APPoster` on the VM and its status folder in Drive. |
| `energygrid_daily_bills` | Its task in Task Scheduler on the server PC (EnergyGrid runbook; its own email monitor still runs). |
| `energygrid_retention` | Its task and retention report on the server PC (EnergyGrid runbook). |
| `courier_statements` | `session-info` on the server PC (no portal visit; [courier_statement_runbook.md](courier_statement_runbook.md), "Day-to-day checks"), then that runbook's table for the code on the row. `sign_in_needed`: the owner signs in with the desktop shortcut (the courier's own email asked for it once). `run_stopped`: a builder reads the stop code before the next 09:30 run, and disables the task if it repeats. `statement_missing`: last month's statement is still not filed after the 12th; check whether the portal lists it (a supervised `list`, with the owner's OK) or download it by hand. `months_missed`: the email gives a count only, and most counted months are no longer listed; check what the portal still lists with a supervised `list` (with the owner's OK) and download any listed month by hand. For `status_missing` or an old run: the task `\XB\Courier Statements` and its state folder. |
| `drive_mirror` | Nothing if the next Sunday run passes; otherwise [drive_mirror_runbook.md](drive_mirror_runbook.md). |
| `n8n_workflows` | The workflows named, through the local n8n API (this runbook, section "Rules"). For `error_runs`, read the `energygrid_monitor_error_log` rows first: a row with workflow `1` and execution `231` is n8n's editor test sample, not a real failure (the #288 editor-sample fix stops writing it once it is live). |
| `simba_intake` | The SIMBA invoice workflows in n8n ([simba_invoice_intake.md](simba_invoice_intake.md)). |
| `server_tasks` | Add the task to the daily health settings or remove it (section "Jobs"). |
| `checker` | The server PC is on, and Task Scheduler "XB-DailyHealth" (section "How it works"). |
| `drive_folder` | Google Drive for desktop is running and signed in on the server PC. |

## How it works

1. **07:30, server PC.** Task `\XB\XB-DailyHealth` runs `xb_daily_health.py run`. It reads:
   - Task Scheduler folder `\XB\` on the server PC (`Get-ScheduledTask` and `Get-ScheduledTaskInfo` only);
   - the AC2 VM's `last_run_status.json` and `latest_manifest.json` for the hourly stock export, the AR/AP aging export and the nightly sales extract (its finance folder), which already reach this PC through Google Drive for desktop. From the sales manifest only its data time (`as_of_local`) is used; no figure is copied anywhere;
   - the member removals task's codes-only `last_run_status.json` in its own Drive status folder (written by the VM wrapper after every hourly run; counts and closed codes only, no member data);
   - the courier statement downloader's codes-only `last_run_status.json` in its local state folder (written by its daily run on this PC; a result code, a month and a count only, no account or file name);
   - the AP poster's codes-only `last_run_status.json` in its own Drive status folder (written by the poster on the AC2 VM after every run, `run --status-dir`; closed codes and counts only, no row id, supplier, invoice number, amount or path);
   - the Drive mirror's `last_run_status.json` in its log folder;
   - its own records of the last 14 days.
2. It judges each job (section "Rules"), writes `health_<date>.json` (codes, counts and dates only) into `record_dir`, and POSTs one `xb.daily_health.v1` event to `http://127.0.0.1:5678/webhook/<private path>` with the Header Auth secret from Windows Credential Manager. One POST, 10 s timeout, no retry, no proxy, no redirect. It always exits 0; only broken settings exit 2.
3. **n8n, `XB Daily Health`.** Header Auth on the webhook; a request carrying Cloudflare or proxy headers gets 404; the Code node checks the closed schema (anything else: 400 with a `HEALTH_*` code) and answers 200 `accepted`. Then it reads, with the n8n API credential, the workflow list and the error runs of the last 24 h; reads the `send_failed` rows of every system from the last 24 h in `xb_alert_email_log`; reads the run monitor's failure rows in `energygrid_monitor_error_log`; reads the `KIT-RETAG` and `XT-CODES` `ERROR` rows from the last 24 h in `xb_alert_email_log`; reads the `render_failed` rows (emails that went out text-only) in `xb_alert_email_log`; reads recent `xb_health_runs` rows; judges the n8n-side jobs; builds the table-first email and its text-only lines from fixed English templates (section "Email layout"); calls `XB Ops Alert Email` when the result is not OK, on a Monday, or when yesterday's health email could not be sent; and writes one `xb_health_runs` row.
4. **Email not sent** (`send_failed` when Gmail is down or the credential expired; also `rejected`, `error`, `call_failed` or an unknown answer from the sender): the `xb_health_runs` row records the outcome and the sender's code (for example `gmail_error` or `OPS_ALERT_SHORT`). Nothing else happens at 07:30.
5. **08:15, n8n dead-man and retry.**
   - No `check` row for today in `xb_health_runs`: n8n mails `[XB health] FAIL 1 jobs <date>`: "the health checker did not report today".
   - Today's due email was not sent (every `check` row today has one of the failed outcomes above) and there is no `retry` row yet: n8n sends it **once** more, `[XB health] <verdict> <n> jobs <date>`, rebuilt from the row: `The 07:30 health email could not be sent (send_failed). This is the 08:15 retry.`, the FAIL and WARN job labels (each line ending `Next: forward this email to Claude.`), and `Full detail: health_<date>.json on the server PC.` It logs a `retry` row. Never for `sent` or `not_due` (an OK weekday), and never twice.
6. **Next morning.** If yesterday's email went out neither at 07:30 nor at the 08:15 retry, today's email is sent even on an OK weekday, with the line `Yesterday's health email could not be sent (send_failed at 07:30 and 08:15).` (or `... at 07:30; the 08:15 retry did not run).`). It is not retried again.
7. **Health check broken.** If `Judge And Build Email` or `Decide Dead-Man` itself fails, `Build Broken-Check Email` (fixed values) sends `[XB health] FAIL 1 jobs <date>`: "the health check could not be built today" and "n8n XB Daily Health failed before the email". Its row has `kind: check` from the 07:30 path (so the dead-man does not mail twice) and `kind: deadman` from the 08:15 path. Only a Code step is broken, not Gmail, so this email normally goes out.

Python never sends email itself: that would copy a credential out of n8n.

## Jobs

`expected` in the settings file says, per job, `on` (checked), `off` (on purpose, not checked) or `not_installed` (not live yet). Jobs that are not `on` are listed under "Not watched" in every email, so a forgotten switch-on shows up on the next Monday at the latest.

| Job id | Line label | Judged by | Starts as |
| --- | --- | --- | --- |
| `member_tags` | Member tags | the #288 summary (its own email); OK when `on` | `not_installed` |
| `member_removals` | Member removals | checker: the removals status file in its Drive status folder | `not_installed`; set to `on` only at step HR1b, after the removals install X2 (the status file reaches this PC) |
| `ac2_stock_export` | AC2 hourly stock export | checker: stock status pair on Drive | `on` |
| `stock_alert_route` | Stock alert route | checker: `alert_status` in the stock status file | `on` |
| `arap_export` | AR/AP export | checker: AR/AP status pair on Drive | `on` |
| `arap_alert_route` | AR/AP alert route | checker: `alert_status` in the AR/AP status file (#321 L3) | `on` |
| `ac2_sales_export` | AC2 nightly sales export | checker: the sales status pair in the finance folder | `on` |
| `sales_alert_route` | Sales alert route | checker: `alert_status` in the sales status file | `not_installed`; set to `on` only at step HS2, after the sales extract runbook's step E5 (the alert is active); in the planned order, after E6 |
| `ap_poster` | AP poster | checker: the AP poster's status file in its Drive status folder | `not_installed`; set to `on` only at step HP2, after the poster's switch-on step 4 (the task is installed with `--status-dir` and its first run wrote the file) |
| `energygrid_daily_bills` | EnergyGrid daily bills | checker: its server task (liveness only) | `on` |
| `energygrid_retention` | EnergyGrid retention | checker: its server task (liveness only) | `on` |
| `courier_statements` | Courier statements | checker: the courier downloader's status file in its state folder on this PC | `not_installed`; set to `on` only at step HC2, after the courier runbook's step L3 (the daily task is installed and its first run wrote the file) |
| `drive_mirror` | Drive mirror | checker: its server task and status file | `on` |
| `n8n_workflows` | n8n workflows | n8n: expected workflows active, error runs, alert emails not sent | `on` |
| `simba_intake` | SIMBA intake | n8n: the SIMBA workflows active, error runs | `not_installed` |
| `server_tasks` | Server task list | checker: tasks in `\XB\` that the settings do not name | `on` |
| `checker` | Health checker | checker: yesterday's POST; n8n dead-man | `on` |
| `drive_folder` | Drive folder | checker: the Drive report folder is reachable | `on` |

The member jobs (sync, member core, tags) are judged by the #288 member-sync daily summary on the VM, not here. The health check does not watch the summary itself: the owner took it out on 6 Dec 2026 (it had FAILed every morning since the VM's summary post stopped after 1 Dec). See "Member-sync summary taken out" below.

**Go-live line.** Every go-live checklist gets one more line: "set `expected: on` for `<job id>` in the daily health settings". When a new server task is registered in `\XB\`, either give it a job or add its name to `known_tasks`; otherwise it shows as WARN `unknown_task`.

## Rules

The check runs at 07:30 SGT; ages are measured at check time. Thresholds are in the settings file (`thresholds`, minutes); these are the defaults. Each job gets the worst level of its reasons; the subject word is the worst of all jobs.

| Job | WARN | FAIL |
| --- | --- | --- |
| AC2 hourly stock export | last run over 70 min ago (`last_run_old`); last run failed but the last good `latest_manifest.json` is under 3 h old (`run_failed`); `delivery_status` `verify_failed` or `copy_failed` (`delivery_failed`); `daily_close_status` `failed` (`daily_close_failed`); `analysis_failure_class` set or `analysis_purchasing_status` `failed` (`analysis_failed`; a purchasing-only failure still publishes the buying files and leaves `analysis_failure_class` empty); run over 7.5 min (`run_slow`) | last run over 3 h ago (`last_run_too_old`); failed and the good manifest over 3 h old or missing (`manifest_too_old`, `manifest_missing`); run over 12 min, 80 % of `PT15M` (`run_too_slow`); status file missing or unreadable (`status_missing`) |
| Stock alert route | `alert_status` `send_failed`, `secret_unavailable` or `error` | none |
| AC2 nightly sales export | the sales figures are more than 27 h old: `as_of_local` in the finance folder's `latest_manifest.json`, the same rule as the [AC2 data guide](autocount2-automation/AC2_DATA_GUIDE.md#7-sales-and-margin) (`data_old`: last night did not publish); the last run failed (`run_failed`: `status` is not `success`; nothing was published, the previous figures stay); `delivery_status` `folder_missing`, `verify_failed` or `copy_failed` (`delivery_failed`) | the sales figures are more than 51 h old, two nights (`data_too_old`); the manifest is missing or has no readable `as_of_local` (`data_missing`); status file missing or unreadable (`status_missing`, judged alone) |
| Sales alert route | `alert_status` `send_failed`, `secret_unavailable` or `error` (the same values; `disabled`, the state until the alert is live, is fine) | none |
| AR/AP alert route | `alert_status` `send_failed`, `secret_unavailable` or `error` (the same values; `suppressed`, the steady state after the one-time AP notice, is fine) | none |
| AR/AP export | last run over 90 min ago; failed with a good manifest under 3 h old; delivery `verify_failed` or `copy_failed`; the export's own steps (AR/AP accounts notices, slice H): `tracker_status` `failed` or `error` (`tracker_failed`) or `delivery_failed` (`tracker_delivery_failed`); `summary_status` `send_failed`, `secret_unavailable` or `error` (`weekly_send_failed`, `weekly_secret_unavailable`, `weekly_error`; the weekly retries every hour for the rest of its week, so a failure is still there at 07:30); `reminder_status` `send_failed`, `secret_unavailable`, `state_unreadable` or `error` (`ap_reminder_*`); a reminder that is on (`not_due`, `sent`, `send_failed`, `error`) whose `reminder_last_sent_day` is before yesterday or missing (`ap_reminder_missed`: the 06:30 run is always before the 09:00 send hour, so a failed day shows only this way). `disabled`, `updated`, `not_due`, `sent`, the `skipped_*` codes and a missing key (an older exporter) are fine | last run over 3 h ago; good manifest over 3 h old or missing; status file missing |
| EnergyGrid daily bills | last result not 0 (`task_result_nonzero`); last run over 26 h ago | task Disabled without a pause (`task_disabled`); last run over 50 h ago; task missing |
| EnergyGrid retention | exit 20 (`retention_held`) or 64 (`retention_refused`); other non-zero result; last run over 26 h ago | Disabled without a pause; last run over 50 h ago; task missing |
| Drive mirror | exit 4 `FETCH_FAILED` (`mirror_fetch_failed`) or 7 `LOCKED` (`mirror_locked`); status file stuck at `running` while the task is not running (`mirror_stuck_running`); last run over 8 days ago | exit 1, 2, 3, 5 or 6 (`mirror_failed`); Disabled without a pause; last run over 15 days ago; task missing |
| Member removals | last run over 3 h ago (`last_run_old`; the task runs hourly); new per-member cases in the last 24 h that a person must check (`needs_person`, with a count: `expiry_unreadable`, `member_no_unsupported`, `active_flag_unexpected`, `revoke_needs_person`, `revoke_member_changed`, `revoke_link_voided`, `refund_on_extend`, `removal_held_released`; each case is counted on one morning only); run problems in the last 24 h (`run_problems`: an unfinished run, `clock_mismatch`, `member_reads_capped`, `writer_busy_again`, an alert code the VM wrapper did not know (`unknown`), or the 24-hour digest did not answer); the surge stop was hit (`removal_surge`: more members due than one run may move, so a batch plan is needed) | status file missing, unreadable or not exactly the wrapper's shape (`status_missing`, judged alone); last run over 26 h ago (`last_run_too_old`: task disabled, VM down or the wrapper broken); the last run was refused (`run_refused`, exit 2; its closed refusal code, for example `removal_uncertain_unresolved`, is shown on the row); the last run crashed, could not start, ended without its result line or was stopped at the wrapper's time limit (`run_crashed`); an unclear or held write is open (`writes_open`: every write run stays stopped until `resolve` or `release-held`) |
| AP poster | last run over 45 min ago (`last_run_old`; the task runs every 15 minutes); the `STOP` file is on, so it posts nothing (`stopped`); the last run found another run holding the lock (`poster_locked`); an AutoCount call or an undo had a problem in the last 24 h (`poster_problems`: `bridge_no_answer`, `bridge_timeout`, `bridge_output_unreadable`, `post_unconfirmed`, `autocount_build_not_qualified`, `undo_pi_not_ours`, or a code the poster did not know, `unknown`). A daytime refused login waiting for tonight's retry is OK (it heals itself), and so are `ac2_login_refused`, `post_recovered_after_crash`, `cancel_recovered_after_crash` and `undo_waiting_dry_run` | status file missing, unreadable or not exactly the poster's shape (`status_missing`, judged alone); last run over 120 min ago (`last_run_too_old`: task disabled, VM down, bad settings or the status folder not syncing); a run failed in the last 24 h, the last run or an earlier one (`run_failed`; the approvals wait in the queue); the night retry was refused too (`login_refused_night`, with the number of nights); a refused login from an earlier day is still waiting, so the night retry did not run or failed first (`login_hold_overnight`); in the last 24 h, a posted or undone PI did not read back as expected (`readback_mismatch`, also for `undo_readback_mismatch`), a PI was posted although AutoCount answered with an error (`posted_after_bridge_error`), more than one PI carries the same marker (`more_than_one_pi_with_marker`) or an undo failed (`undo_failed`) |
| Courier statements | last run over 26 h ago (`last_run_old`; the daily run at 09:30 writes the file every day, also when nothing is due); the bot needs the owner to sign in again (`sign_in_needed`: result `LL_SIGN_IN_NEEDED` or `LL_WRONG_ACCOUNT`; the bot stopped visiting and the courier's own alert sent one email; repeated every morning until the owner signs in); months the portal no longer lists were not filed (`months_missed`, with a count; usually on one morning only, but the same count repeats each morning while runs end `LL_NOT_YET_AVAILABLE` or stop after the gap is worked out, because the catch-up start moves only when a newer month is filed) | status file missing, unreadable or not exactly the downloader's shape (`status_missing`, judged alone); last run over 50 h ago (`last_run_too_old`: task disabled, PC asleep or the run cannot use its state folder); the last run stopped without filing or could not start (`run_stopped`: exit 30 or 2, for example `LL_LAYOUT_DRIFT`, `LL_GUARD_BLOCKED`, `LL_FILE_INVALID`, `LL_BROWSER_UNAVAILABLE`; the code is shown on the row in lower case); after the 12th, last month's statement is still not filed (`statement_missing`; not judged while the downloader is set to keep-alive visits only, live step L3) |
| Server task list | a task in `\XB\` that is neither a job's task nor in `known_tasks` (`unknown_task`, with a count) | none |
| Health checker | yesterday's own record says its POST failed (`previous_send_failed`) | the 08:15 dead-man found no report today (`checker_missing`) |
| Drive folder | none | the Drive report folder is not reachable on the server PC (`folder_missing`) |
| n8n workflows, SIMBA intake | failed runs in the last 24 h (`error_runs`, with a count): saved error runs for workflows that keep them (SIMBA), and for the EnergyGrid run monitor, which keeps none, every row of `energygrid_monitor_error_log` (at most 250 are read, so `250` means 250 or more); that table could not be read (`error_log_read_failed`); the n8n API could not be read (`n8n_api_failed`); a workflow ID still a placeholder (`not_configured`; not for the kit re-tagger or the XT trip codes before their live steps) | an expected workflow inactive (`workflow_inactive`) or not found (`workflow_missing`), including `EnergyGrid - Monitor Error Log` and, once bound, the kit re-tagger and the XT trip codes; the run monitor no longer linked to its error log (`error_log_unlinked`: its `errorWorkflow` is not the error log or `saveDataErrorExecution` is not `none`; checked only once the error log's `WATCH` ID is set) |
| n8n workflows only | `send_failed` rows of any system in `xb_alert_email_log` in the 24 h before the check (`alert_email_failed`, with a count): a real-time alert (stock, AR/AP, EnergyGrid) or a health email that could not be sent shows the next morning; `KIT-RETAG` `ERROR` rows in the same window (`kit_retag_errors`, with a count; each kit re-tagger error path sends exactly one); `XT-CODES` `ERROR` rows in the same window (`xt_code_errors`, with a count; the XT trip discount codes workflow emails each problem key at most once a Singapore day); sent `render_failed` rows in the same window (`email_text_only`, with a count: alert or health emails whose layout could not be built went out as plain text, read by `Read Text-Only Emails`); the log could not be read (`alert_log_read_failed`) | none |

- Task Scheduler results 0x41300-0x41303 (ready, running, disabled, not run yet) are states, not failed runs. A task that has never run counts as "last run too old".
- If Task Scheduler cannot be read at all, the task jobs and the server task list get WARN `task_query_failed`.
- **VM or Drive down:** when the stock and AR/AP exports are both stale by more than 3 h with ages within 90 min of each other, the email's headline starts with "The AC2 VM or its Google Drive sync looks down (stock and AR/AP exports both stopped)." It is a note, not an extra job.
- **Repeats:** a problem that lasts is mailed every morning until it clears. Each row's Since column gives the date it started: the checker works it out from its own last 14 records, n8n from `xb_health_runs` for the n8n-side jobs.
- The existing real-time alerts (the stock alert, the AR/AP alert, the EnergyGrid monitor) are not replaced and still fire as before, by email.

## Pauses

A planned stop that lasts past 07:30 goes into `pauses` in the settings file:

```json
"pauses": [
  { "job": "ac2_stock_export", "until": "2026-11-20T18:00", "reason_code": "sitting" }
]
```

- `until` is SGT, `YYYY-MM-DDTHH:MM`, at most 7 days after the check (a longer one makes the settings invalid). `reason_code` is one of `sitting`, `maintenance`, `vm_work`, `owner_request`.
- While a pause runs, the job is listed once as "Paused: <job> until <date> <time> (<reason>)". No WARN or FAIL.
- When a pause has run out (within the last 7 days) and the job is still not OK: FAIL `pause_expired`, with the job's own reasons after it.
- An n8n-judged job (member tags, n8n workflows, SIMBA intake) can be paused the same way; after the pause it is judged normally (no `pause_expired`).
- **Who adds a pause:** the Controller (Work Claude on the server PC). It adds one whenever it hands the owner a VM or server sitting prompt that disables a task past 07:30, and adds the matching removal to that prompt's rollback.
- Short pauses need nothing: the check runs once, at 07:30, so an evening sitting that re-enables its task before morning never alarms.

## Who watches the watcher

1. **Monday heartbeat.** Every Monday the 07:30 run sends an email even when all is well. Its OK row names the jobs watched, its small print the jobs not watched, and its `Checks this week` row how many of the last 7 daily checks ran (from `xb_health_runs`). If Monday already has a WARN or FAIL, that email is the heartbeat and carries the same week row.
2. **Dead-man, 08:15.** No `check` row for today in `xb_health_runs`: `[XB health] FAIL 1 jobs <date>`. It covers a dead checker task, a sleeping PC or a broken webhook while n8n is up.
3. **Gmail or the sender down for a short while:** the 08:15 retry, then the next-morning line ("How it works", items 5 and 6). A failed real-time alert shows the next morning as `alert_email_failed`.
4. **Blind spot (email only, accepted):** every email leaves through one n8n workflow (`XB Ops Alert Email`), one Gmail credential, n8n and the server PC. If any of these **stays** broken (OAuth consent revoked, token expired, the sender broken, a Google outage longer than a day, n8n down, the PC off), **nothing arrives at all**: no health email, no stock, AR/AP, EnergyGrid or member alert, and no retry. The only signal is the **missing Monday `[XB health]` email**: up to 7 days (about 8 if the failure starts just after a Monday email). The owner kept the Monday-only heartbeat (#288 Q3 = (i), 20 Nov 2026; first set 18 Nov 2026, #325 Q4): the OK email is not sent daily. Before #288, Telegram covered the Gmail-only case; that cover is gone by the owner's choice.
5. **VM down:** the stock and AR/AP exports go stale: FAIL lines plus the "AC2 VM or Google Drive sync looks down" line, all sent from the server.

## Event (checker to n8n)

`xb.daily_health.v1`, closed. Keys exactly `schema`, `date` (SGT), `checked_at` (`YYYY-MM-DDTHH:MM+08:00`, at most 60 min from n8n's clock), `jobs`, `notes`.

- `jobs`: all 18 jobs, in the order of the Jobs table, each with exactly `job`, `state` (`on`, `off`, `not_installed`, `paused`), `verdict` (`OK`, `WARN`, `FAIL`; `N8N` for an n8n-judged job that is `on`; `NA` when not `on`), `reasons` (0-6 closed codes of that job; the verdict must equal their worst level), `since` (a date for WARN and FAIL, else `null`), `until` and `pause_reason` (paused jobs only), `age_min`, `exit`, `count` (whole numbers or `null`), and `detail`.
- `detail`: `null`, except on `member_removals` when its reasons include `run_refused` (the refused run's closed code) and on `courier_statements` when its reasons include `run_stopped` (the stopped run's result code in lower case, for example `ll_layout_drift`); always in the VM tools' code form (lower case, digits and `_:.-`, at most 80 characters, never 4 digits in a row, so never part of a member number). n8n refuses a missing, malformed or misplaced detail (`HEALTH_DETAIL`).
- `notes`: `[]` or `["vm_or_drive_down"]`.

No task name, path, host name, message, address or business value is in the event. n8n refuses any other key or value.

## Settings file

`config/daily_health.local.json` on the server PC, copied from the example. Every `REPLACE-...` value is set privately and never committed; the checker refuses a settings file that still holds one.

| Key | Value |
| --- | --- |
| `record_dir` | Private local folder for `health_<date>.json` records. |
| `drive_root` | The Drive report folder on the server PC (the `drive_folder` job). |
| `stock_folder`, `arap_folder`, `sales_folder` | The Drive folders that hold each export's `last_run_status.json` and `latest_manifest.json`. For the sales extract this is its **finance** folder (`AC2 Sales Margin - finance (cost)`): only there does the job write its manifest and status. The checker reads the data time and status codes only. |
| `removals_folder` | The Drive-synced status folder the member removals task writes its `last_run_status.json` into (its installer's `-StatusDir` on the VM, as this PC sees it). Required even while `member_removals` is `not_installed`: until the task is installed, set it to the planned folder path (the folder need not exist yet). |
| `courier_folder` | The courier downloader's state folder on this PC (`paths.state_dir` in its private `courier.local.json`), where its daily run writes `last_run_status.json`. An absolute local path with no `REPLACE`; it need not exist yet. Required even while `courier_statements` is `not_installed`. |
| `ap_poster_folder` | The Drive-synced status folder the AP poster writes its `last_run_status.json` into (the installer's `--status-dir` on the VM, as this PC sees it). Required even while `ap_poster` is `not_installed`: until the task is installed, set it to the planned folder path (the folder need not exist yet). |
| `mirror_log_dir` | The Drive mirror's `log_dir` (its `last_run_status.json`). |
| `task_path` | `\XB\`. |
| `tasks` | The Task Scheduler names of `energygrid_daily_bills`, `energygrid_retention`, `drive_mirror` and `checker`. |
| `known_tasks` | Other task names in `\XB\` that are known and not watched (not `unknown_task`). |
| `expected` | `on`, `off` or `not_installed` for each of the 18 jobs. A key for any other job (for example the removed `member_sync_summary`) makes the settings invalid (`settings_expected_keys`, exit 2). |
| `thresholds` | Optional overrides, minutes (see the example for names and defaults; the member removals pair is `removals_warn_age` 180 and `removals_fail_age` 1560, the courier pair `courier_warn_age` 1560 and `courier_fail_age` 3000, the AP poster pair `ap_poster_warn_age` 45 and `ap_poster_fail_age` 120). |
| `pauses` | Planned pauses (above). |
| `send` | `enabled`; `webhook_url` (`http://127.0.0.1:<port>/webhook/<path>` only: the request carries the secret, so it never leaves the PC); `auth_header_name` (the Header Auth credential's header name); `secret_credential_target` (the Windows Credential Manager generic credential that holds the secret); `timeout_seconds` (5-10). |

**Every key must be there, for every job, whatever its state.** The checker wants the exact key set of the merged example, including `removals_folder` and one `expected` key per job (`member_removals` among them), even while a job is `not_installed`. A missing top-level key such as `removals_folder` fails `check-settings` with `settings_keys` (exit 2); a missing `expected` key fails it with `settings_expected_keys`. So when the checker gains a job, its keys go into the live settings in the same sitting as the clone update, with `not_installed` if the job is not live yet; otherwise the next 07:30 run stops and the 08:15 dead-man mails a FAIL. Step HR1 found this on 15 Dec 2026 (see [Member removals](#member-removals)).

Commands (read-only):

```powershell
python scripts\xb_daily_health.py check-settings --config config\daily_health.local.json
python scripts\xb_daily_health.py run --config config\daily_health.local.json --no-send
```

`--no-send` judges and writes today's record (send status `not_sent`) and prints one codes-only summary line; it posts nothing. `run` exits 0 in every case except broken settings (2): a record that cannot be written prints `{"ok": false, "code": "record_write_failed"}`, and any unexpected error prints `{"ok": false, "code": "internal_error"}` with no detail. The 08:15 dead-man then reports the missing check.

## n8n Data Table `xb_health_runs`

One row per check, per dead-man email and per 08:15 retry. n8n adds `id`, `createdAt` and `updatedAt` itself.

| Column | Type | Value |
| --- | --- | --- |
| `date` | string | The check date, SGT, `YYYY-MM-DD`. |
| `kind` | string | `check` (the 07:30 event, or the broken-check email from that path), `deadman` (the 08:15 email) or `retry` (the 08:15 retry of a failed 07:30 email). |
| `verdict` | string | `OK`, `WARN` or `FAIL`. |
| `watched` | number | Jobs `on` or paused. |
| `problems` | number | Jobs WARN or FAIL. |
| `fail_jobs`, `warn_jobs` | string | Comma-separated job ids (used for "since" on the n8n-side jobs). |
| `email` | string | `sent`, `not_due` (OK and not Monday), `send_failed`, `rejected`, `error`, `call_failed` (the sender call itself failed) or `unknown`. |
| `code` | string | The sender's closed code (for example `gmail_error`), or empty. |
| `logged_at` | string | ISO-8601 UTC. |

The table grows by one to three rows a day. No clean-up is built.

## Off switch

```powershell
Disable-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-DailyHealth'
```

Then deactivate `XB Daily Health` in n8n (or the dead-man mails a FAIL at 08:15 every day). Nothing else is touched. To remove the task for a re-install: `Unregister-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-DailyHealth'` (owner OK).

## Install

1. Copy `config\daily_health.example.json` to `config\daily_health.local.json` and set the private values.
2. Create the Windows Credential Manager generic credential named in `secret_credential_target`, holding the same secret as the n8n Header Auth credential (by hand on the server PC; never in a file, a prompt or a log).
3. `check-settings`, then `run --no-send` once (read-only).
4. Dry run of the installer (the default; nothing is registered):

   ```powershell
   powershell -NoProfile -File scripts\install_daily_health_task.ps1 -PythonExe "<full path to python.exe>" -UserId "<the EnergyGrid task user>"
   ```

5. With the owner's OK, the same command with `-Register`. Settings: daily 07:30, `PT5M`, `IgnoreNew`, `StartWhenAvailable`, Interactive logon, `RunLevel Limited`.

## Live steps (H1)

Each step needs its own owner OK; server PC and n8n only, nothing on the VM. All n8n calls use the local API `http://127.0.0.1:5678/api/v1`. Prerequisite: `XB Ops Alert Email` and `xb_alert_email_log` are live (#288 slice 1).

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| L1 | Re-import the updated `XB Ops Alert Email` (system `HEALTH`) from the merged export, keeping its private values (local `.tmp` copy, read back). Before the update, back up the live workflow and diff it node by node against the pre-PR export: any drift beyond the known private values (recipient, table ID, Gmail credential binding) stops the step. | "HEALTH SENDER UPDATE" | Re-apply the backup taken from the live read; read back. |
| L2 | Create Data Table `xb_health_runs` (columns above); create a new n8n API key and its `n8nApi` credential; create a new Header Auth credential (and the matching Credential Manager entry). | "HEALTH CREDENTIALS" | Delete the empty `xb_health_runs` table; delete the new `n8nApi` and Header Auth credentials; revoke the new API key; the owner deletes the Credential Manager entry. |
| L3 | Import `XB Daily Health` inactive; set the webhook path, the `WATCH` workflow IDs, both table IDs and the sender workflow ID; bind Header Auth and `n8nApi`; read the workflow back, including `List Workflows` and `List Error Runs` in the editor. Also one read-only GET of `/api/v1/workflows` on the local API: published workflows must report `active: true` on this n8n version (the judge reads that field; otherwise every watched workflow shows FAIL `workflow_inactive`). | "HEALTH N8N IMPORT" | Archive or delete the inactive `XB Daily Health` (never active; nothing calls it). |
| L4 | Server: write the private settings, then `check-settings` and `run --no-send` once. | none (read-only) | Delete `config\daily_health.local.json` and the one `health_<date>.json` record if wanted. |
| L5 | One test send: activate `XB Daily Health`, then run the checker once by hand. An all-OK weekday sends no email by design, so run it on a Monday (heartbeat) or expect only an `xb_health_runs` row. Read back through the local API that `XB Daily Health` now reports `active: true`. Activation also arms the 08:15 dead-man: do L6 in the same sitting, or deactivate again. | "HEALTH TEST EMAIL" | Deactivate `XB Daily Health`. The one test email cannot be recalled. |
| L6 | Register `\XB\XB-DailyHealth` (installer dry run first). | "HEALTH TASK" | `Disable-ScheduledTask` (off switch), or `Unregister-ScheduledTask -TaskPath '\XB\' -TaskName 'XB-DailyHealth'` with the owner's OK. |
| L7 | Observe 7 mornings and the first Monday heartbeat; then retire the desktop reminder for the manual #155 check. | none (records) | None (records only). |

### Email-only update of the live workflow (#288 step H1)

The live `XB Daily Health` was installed with two Telegram nodes; this export (#288 T2 and #321 L3) replaces them. It also changes the event: the checker now sends **14** jobs (the new `arap_alert_route`), and `Validate Health Event` accepts only 14. So the server checker, its settings and the n8n workflow change **in one sitting**, between 08:15 and the next 07:30. Otherwise the old workflow refuses the new event (`HEALTH_JOBS`, 400) or the new checker refuses the old settings (`settings_expected_keys`, exit 2); either way no `check` row is written and the 08:15 dead-man mails a FAIL.

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| H1 | Back up the live `XB Daily Health` and diff it node by node against the pre-PR export: drift beyond the known private values stops the step. Update it in place from the merged export through the local API, keeping every private value (local `.tmp` copy): the webhook path, both table IDs (`Read Failed Alert Emails` uses the alert log table), the sender workflow ID and the `WATCH` IDs, including the new `REPLACE_WITH_ARAP_ALERT_WORKFLOW_ID` (`AC2 ARAP Export - Error Alert`) and the member sync summary. The Telegram nodes and their binding go. Publish and read back. In the same sitting: bring the clone the task runs from to the merged main, add `"arap_alert_route": "on"` to `expected` in `config\daily_health.local.json`, then `check-settings` and `run --no-send`. | "HEALTH NO TELEGRAM" | Re-apply the backup and return the clone and the settings to the previous version, together. |
| H2 | Observe the next Monday heartbeat, and a `retry` row only if a failure happens. | none (records) | None. |

### AR/AP tracker, weekly and reminder codes (AR/AP accounts notices, slice H)

The checker now names the AR/AP export's tracker, weekly summary and AP due reminder failures (table above), and `Validate Health Event` accepts those ten reason codes under `arap_export` (the job list stays 14). The live workflow refuses an event with a code it does not know (`HEALTH_REASONS`, 400; the 08:15 dead-man then mails a FAIL), so the workflow is updated **first** and the checker's clone right after, in one sitting between 08:15 and the next 07:30. The settings file does not change. Do HA1 only when the VM's exporter writes `reminder_last_sent_day` (this change) or its reminder is off: an exporter with the reminder on but without that key would show `ap_reminder_missed` every morning. An exporter older than the reminder writes neither, so nothing is judged.

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| HA1 | Back up the live `XB Daily Health` and diff it node by node against the pre-PR export: drift beyond the known private values stops the step. Update it in place from the merged export through the local API, keeping every private value (webhook path, table IDs, sender workflow ID, `WATCH` IDs); only `Validate Health Event` and `Judge And Build Email` change. Publish and read back. Then bring the clone the task runs from to the merged main and run `check-settings` and `run --no-send`. | "HEALTH ARAP CODES" | Re-apply the backup and return the clone to the previous commit, together. |

### Run monitor error log (#288 option (c), owner 20 Nov 2026)

The EnergyGrid run monitor saves no failed executions any more (a rejected report's saved execution would keep its webhook token). Its error workflow `EnergyGrid - Monitor Error Log` writes one closed-code row per failed run to the Data Table `energygrid_monitor_error_log` (`workflow_id`, `execution_id`, `failed_node`, `code`, `mode`, `failed_at`; design and source proof in the [monitor package README](../n8n-workflows/energygrid_local_failure_monitor/README.md#failed-runs-the-error-log-288-option-c-owner-20-nov-2026)). This export reads that table in `Read Monitor Error Log` (newest 250 rows, read only) and counts **every** row of the 24 h before the check as `error_runs` (fix1 L1: the table is the monitor's alone, so a row whose `workflow_id` fell back to `unknown` counts too). The read returns at most 250 rows, so a count of **250 means 250 or more** (fix1 L3): a broken 5-minute path writes up to 288 a day; it is still the same WARN. In `WATCH` the monitor is now `errors: false, error_log: true`, and the error log workflow has its own entry (`REPLACE_WITH_ENERGYGRID_MONITOR_ERROR_LOG_WORKFLOW_ID`, `is_error_log: true`), so an inactive or missing error log workflow is a FAIL. Only the count reaches the email, never a code or node name.

**Link check (fix1 L2).** A re-import from an export or an editor change can clear the monitor's `errorWorkflow` or turn failed-run saving back on; then failures would leave no row and this check would stay OK. So, from the `List Workflows` answer it already reads (the n8n API lists each workflow's `settings`), the judge checks that the monitor has `errorWorkflow` = the error log's `WATCH` ID and `saveDataErrorExecution` = `none`. Otherwise: FAIL `n8n workflows: EnergyGrid monitor is no longer linked to its error log; ask Claude to check`. The check only runs once the error log's `WATCH` ID is set (not `''`, not its placeholder), so it cannot fire before M5; it is skipped when the monitor itself is missing (that is `workflow_missing`) or the API could not be read. Fix: re-apply M4 (the monitor's two settings), then read back.

### Kit re-tagger (#341 fix1 LATER, folded in here)

The kit re-tagger saves no executions (its token is in item data), so n8n cannot count its failures. Two checks cover it under the n8n workflows job:

- `WATCH` entry `{ id: 'REPLACE_WITH_KIT_RETAGGER_WORKFLOW_ID', label: 'kit re-tagger', errors: false, bind_later: true }`. While the ID is still its placeholder the entry is skipped, like `''`: no `not_configured` WARN and no `workflow_missing`. The owner binds it at the kits live step (the kit re-tagger runbook, "Daily health"); from then on an inactive or missing kit re-tagger is a FAIL.
- `Read Kit Re-tagger Errors` reads the `KIT-RETAG` `ERROR` rows of `xb_alert_email_log` (newest 250, read only; the same table ID as `Read Failed Alert Emails`). Each of its error paths sends exactly one such alert, so the rows of the 24 h before the check are a count of its errors: WARN `n8n workflows: N kit re-tagger error alert(s) in the last 24 h (see xb_alert_email_log)`. A failed read is the existing `alert_log_read_failed` WARN. Only the count reaches the email. This needs no ID and stays at 0 until the kit re-tagger runs.

Live order: the monitor package's steps M1-M4 first (table, error workflow, synthetic test on a copy, monitor settings), then this step. Each needs its own owner OK.

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| M5 | Back up the live `XB Daily Health` and diff it node by node against the pre-PR export: drift beyond the known private values stops the step. Update it in place from the merged export through the local API, keeping every private value (webhook path, table IDs, sender workflow ID, `WATCH` IDs), and set the new values: `Read Monitor Error Log` -> the `energygrid_monitor_error_log` table ID; `Read Kit Re-tagger Errors` -> the `xb_alert_email_log` table ID (the same as `Read Failed Alert Emails`); `WATCH` -> the error log workflow ID. Leave `REPLACE_WITH_KIT_RETAGGER_WORKFLOW_ID` as it is unless the kit re-tagger is already live. Read back that the live monitor already has the M4 settings, or the first check will FAIL `error_log_unlinked`. Publish and read back. The checker event is unchanged, so the server checker and its settings stay as they are. | "HEALTH ERROR LOG" | Re-apply the backup; read back. |

### XT trip discount codes (#355)

The XT trip discount codes workflow saves no executions (its token and travellers' emails are in item data), so n8n cannot count its failures. Two checks cover it under the n8n workflows job, the same way as the kit re-tagger:

- `WATCH` entry `{ id: 'REPLACE_WITH_XT_CODES_WORKFLOW_ID', label: 'XT trip codes', errors: false, bind_later: true }`. While the ID is still its placeholder the entry is skipped, like `''`. The owner binds it at that workflow's activation step ([xt_trip_discount_codes.md](xt_trip_discount_codes.md), step X7); from then on an inactive or missing XT trip codes workflow is a FAIL.
- `Read XT Code Errors` reads the `XT-CODES` `ERROR` rows of `xb_alert_email_log` (newest 250, read only; the same table ID as `Read Failed Alert Emails`). The workflow runs every 15 minutes (from its runbook step X9; daily 10:00 SGT before) and emails each problem key at most once a Singapore day, so the rows of the 24 h before the check count its problems, not its runs: WARN `n8n workflows: N XT trip code error alert(s) in the last 24 h (see xb_alert_email_log)`. A failed read is the existing `alert_log_read_failed` WARN. Row problems for the consultant (`NEEDS_*`, `CHECK_*`, `CONFLICT`) stay in the intake sheet and never count. This needs no ID and stays at 0 until the workflow runs.
- First look when the owner forwards it: run the workflow by hand with `DRY_RUN` on and read the plan ([xt_trip_discount_codes.md](xt_trip_discount_codes.md), "Troubleshooting").

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| H-XT | Back up the live `XB Daily Health` and diff it node by node against the pre-PR export: drift beyond the known private values stops the step. Update it in place from the merged export through the local API, keeping every private value (webhook path, table IDs, sender workflow ID, `WATCH` IDs), and set `Read XT Code Errors` -> the `xb_alert_email_log` table ID (the same as `Read Failed Alert Emails`). Leave `REPLACE_WITH_XT_CODES_WORKFLOW_ID` as it is: it is bound at step X7. Publish and read back. The checker event is unchanged. | "OK XT CODES SENDER AND HEALTH" (part of step X2) | Re-apply the backup; read back. |

### Town Council notice intake

The Town Council notice intake keeps its failed executions (`saveDataErrorExecution: all`), so n8n can count them. Inside a run it sends its own `TC-NOTICE` alert. This check adds two failures that never reach that path: its alert could not be sent (the run fails and is counted), or the workflow was switched off or removed.

Not covered here: a failed Gmail poll (for example a Gmail credential that stopped refreshing). With n8n's Gmail Trigger it is only logged on the n8n server; no execution is saved, so there is nothing to count. The intake's own monthly check on the 18th covers it: no notice this month gives a `TC-NOTICE` alert `no_notice_this_month` ([town_council_notice_intake.md](town_council_notice_intake.md), "Missing notice").

- `WATCH` entry `{ id: 'REPLACE_WITH_TC_NOTICE_WORKFLOW_ID', label: 'Town Council notices', errors: true, bind_later: true }`. While the ID is still its placeholder the entry is skipped, like `''`. The owner binds it after activation ([town_council_notice_intake.md](town_council_notice_intake.md), step A-L5); from then on an inactive or missing intake is a FAIL, and its failed runs of the 24 h before the check are counted in the `n8n workflows: N failed run(s) in the last 24 h` WARN.
- First look when the owner forwards it: open the intake's failed executions in n8n and read the red node ([town_council_notice_intake.md](town_council_notice_intake.md), "Recovery").

### Consignment invoice check

The consignment invoice check keeps its failed executions (`saveDataErrorExecution: all`), so n8n can count them. Inside a run it sends its own `CONSIGN-INV` alert; a Gmail label or trial copy problem also ends its run as failed, after the batch, with one alert. This check adds the failures that never reach that path: its alert could not be sent (the run fails and is counted), or the workflow was switched off or removed.

- `WATCH` entry `{ id: 'REPLACE_WITH_CONSIGN_CHECK_WORKFLOW_ID', label: 'consignment invoice check', errors: true, bind_later: true }`. While the ID is still its placeholder the entry is skipped, like `''`. It is bound at the intakes go-live step S8 ("OK invoice intakes on", [consignment_invoice_check.md](consignment_invoice_check.md), "Live steps"), together with the Town Council entry; from then on an inactive or missing check is a FAIL, and its failed runs of the 24 h before the check are counted in the `n8n workflows: N failed run(s) in the last 24 h` WARN. Order: until the daily health step HS1 (from the change that makes the daily health check watch the nightly AC2 sales extract) is done, nothing may update the live `XB Daily Health` from main. So either set this id in place in the live copy's existing `WATCH` list (no re-import), or wait until HS1 is done.
- Not covered here, as for Town Council: a failed Gmail poll is only logged on the n8n server.
- First look when the owner forwards it: open the check's failed executions in n8n and read the red node ([consignment_invoice_check.md](consignment_invoice_check.md), "When it stops").

### Member-sync summary taken out (owner, 6 Dec 2026)

The owner asked for the member-sync daily summary to come out of the health check: it had FAILed `summary_missing` every morning since 2 Dec, after the VM's 06:40 summary post stopped. The job `member_sync_summary` is gone from the checker, the settings, `Validate Health Event`, `Judge And Build Email` (its `WATCH` entry, labels, reason codes and sentences) and `Decide Dead-Man`, and the `Read Alert Log` node (it read only the `MEMBER-SYNC` `daily_summary` rows) is removed. The other 13 jobs are unchanged. The member sync itself, the VM summary task and the `Member Sync - Daily Summary` workflow are not changed by this export; switching those off is a separate owner decision.

The event changes again (**13** jobs), so the checker, its settings and the n8n workflow change **in one sitting**, between 08:15 and the next 07:30 (the same reason as H1: `HEALTH_JOBS` 400 or `settings_expected_keys` exit 2 otherwise, and the 08:15 dead-man mails a FAIL). A `xb_health_runs` row written before the change may still name `member_sync_summary`; the 08:15 retry drops that unknown id.

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| HM1 | Back up the live `XB Daily Health` and diff it node by node against the pre-PR export: drift beyond the known private values stops the step. Update it in place from the merged export through the local API, keeping every private value (webhook path, table IDs, sender workflow ID, the other `WATCH` IDs); the member sync summary `WATCH` entry and `Read Alert Log` go. Publish and read back. In the same sitting: bring the clone the task runs from to the merged main, remove the `member_sync_summary` key from `expected` in `config\daily_health.local.json` (backup first), then `check-settings` and `run --no-send`. | "HEALTH DROP MEMBER SUMMARY" | Re-apply the backup and return the clone and the settings to the previous version, together. |

### AC2 nightly sales extract

A failed or missed sales night (02:40) used to alert nobody, so the XB Performance Hub and the finance dashboard could show old sales figures without anyone being told. The checker now judges the sales extract like the stock and AR/AP exports (`ac2_sales_export`, rules above), and its own alert route (`sales_alert_route`) once that alert is live. `Judge And Build Email` also gets a `WATCH` entry for `AC2 Sales Extract - Error Alert` (`REPLACE_WITH_SALES_ALERT_WORKFLOW_ID`, `bind_later`: skipped until bound).

The event changes again (**15** jobs) and the settings gain `sales_folder` and two `expected` keys, so the checker, its settings and the n8n workflow change **in one sitting**, between 08:15 and the next 07:30 (the same reason as H1: `HEALTH_JOBS` 400 or `settings_keys` / `settings_expected_keys` exit 2 otherwise, and the 08:15 dead-man mails a FAIL). HS1 does not need the sales alert to be live; HS2 follows the sales extract runbook's alert steps.

**Bind the sales alert in `WATCH` only at step HS2, after the sales extract runbook's step E5 (the alert is active); in the planned order, after E6.** A bound but inactive alert gives a false `FAIL n8n workflows: inactive: AC2 sales alert` in the morning email.

**Until HS1 is done, no other step updates the live `XB Daily Health` from `main`.** Once this change is on `main`, the export's `Validate Health Event` wants 15 jobs, while the live checker still sends 13 until HS1: an update from `main` before HS1 makes every morning's event fail with `HEALTH_JOBS` (no health email, and the 08:15 dead-man mails a FAIL each day). In that window, a step that only binds its own `WATCH` ID edits that one entry in place in the live workflow, or waits for HS1 (which then carries it). Run HS1 soon after the merge.

Prerequisite for HS1: Google Drive for desktop on the server PC shows the finance folder `AC2 Sales Margin - finance (cost)` with its `latest_manifest.json` (it did on 8 Dec 2026). If it does not, HS1 stops: the check would FAIL `status_missing` every morning.

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| HS1 | **n8n first.** Back up the live `XB Daily Health` (full GET through the local API into a git-ignored `.n8n-workflow-backups/` copy) and diff it node by node against the pre-PR export: drift beyond the known private values stops the step. Update it in place from the merged export through the local API, keeping every private value (webhook path, table IDs, sender workflow ID, the other `WATCH` IDs); leave `REPLACE_WITH_SALES_ALERT_WORKFLOW_ID` as it is (it is bound only at step HS2, after the sales extract runbook's step E5 (the alert is active); in the planned order, after E6). Only `Validate Health Event`, `Judge And Build Email`, `Decide Dead-Man` and the `Setup` note change. Publish, then read back: `activeVersionId` equals `versionId`, and the changed Code nodes equal the merged export's apart from the private values. **Then the server, same sitting:** back up `config\daily_health.local.json`; bring the clone the task runs from to the merged main; add `"sales_folder"` (the finance folder's path on this PC), `"ac2_sales_export": "on"` and `"sales_alert_route": "not_installed"` to the settings; then `check-settings` and `run --no-send`, and read the summary line: `ac2_sales_export` must be `OK` on a normal morning. | "HEALTH SALES WATCH" | Re-apply the n8n backup, return the clone to the previous commit and restore the settings backup, together; then `check-settings`. |
| HS2 | After the sales extract runbook's step E5 has passed (the alert is active; in the planned order, after E6): set `REPLACE_WITH_SALES_ALERT_WORKFLOW_ID` in the live `Judge And Build Email` `WATCH` to the live `AC2 Sales Extract - Error Alert` ID (backup, diff, update in place, publish, read back as in HS1), and `"sales_alert_route": "on"` in `config\daily_health.local.json`; `check-settings` and `run --no-send`. | "HEALTH SALES ALERT ROUTE" | Re-apply the n8n backup; set `sales_alert_route` back to `not_installed`. |
| HS3 | Observe the next two mornings (records only): `ac2_sales_export` `OK` in `health_<date>.json`, no `HEALTH_*` rejection, no dead-man FAIL. Then, in a LIGHT PR, change the README's "AC2 sales and margin" errors line and the AC2 data guide's rule 3 sales note from "built, not live yet" to live (and update the guide's Drive copy). | none (records) | None. |

What the owner sees afterwards: nothing on a good night. A missed or failed night gives one row in the 07:30 health email, for example `AC2 nightly sales export | WARN | 19 Nov | The sales figures are 29 h old (read 18 Nov 02:40)` (with `; the last run failed (...)` added when the run failed), repeated each morning until a good night, and FAIL after two nights.

### Table-first email

`Judge And Build Email` now builds the `report` described in "Email layout", and `Send Health Email` passes it to the sender as a sixth field. A new read node, **Read Text-Only Emails**, reads the `render_failed` rows of `xb_alert_email_log` (newest 250, read only; the same table ID as `Read Failed Alert Emails`) for the `email_text_only` WARN. The checker event, the settings, the verdict rules, the Monday heartbeat and the `xb_health_runs` rows do not change, so the server checker stays as it is. The dead-man, retry and broken-check emails stay line-only.

**Order: only after the table-first update of `XB Ops Alert Email` (table-first email, step E1) is live.** The older live sender refuses a sixth field (`OPS_ALERT_KEYS`), so every health email would be rejected.

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| HE1 | Back up the live `XB Daily Health` (full GET through the local API into a git-ignored `.n8n-workflow-backups/` copy, with its sha256) and diff it node by node against the pre-PR export: drift beyond the known private values stops the step. Update it in place from the merged export through the local API (PUT of name, nodes, connections and settings), keeping every private value (webhook path, table IDs, sender workflow ID, `WATCH` IDs), and set `Read Text-Only Emails` -> the `xb_alert_email_log` table ID (the same as `Read Failed Alert Emails`). Then POST `/activate` and read back: `active` true, `activeVersionId` equals `versionId`, `Read Text-Only Emails` present, and `Judge And Build Email` equal to the merged export's apart from the private values. | "HEALTH EMAIL TABLES" | Re-apply the backup (PUT, then POST `/activate`); read back. |

### Member removals

The hourly member removals task on the AC2 VM (`\XB\XB-MemberRemovals`) runs through a status wrapper that writes a codes-only `last_run_status.json` into a Drive-synced folder of its own after every run ([member removals runbook](autocount2-automation/member_removals_runbook.md), "Alerts and who acts"). The checker now judges it as the job `member_removals` (rules above). The reader is generic (one status file per job, per-job rules), so a later job of this kind, such as a member-sync status, is one more job entry.

The event changes again (**16** jobs, and every job entry gains `detail`), and the settings gain `removals_folder`, one `expected` key and two optional thresholds, so the checker, its settings and the n8n workflow change **in one sitting**, between 08:15 and the next 07:30 (`HEALTH_JOBS` or `HEALTH_ENTRY_KEYS` 400, or `settings_keys` / `settings_expected_keys` exit 2 otherwise, and the 08:15 dead-man mails a FAIL). Only `Validate Health Event`, `Judge And Build Email`, `Decide Dead-Man` and the `Start Here` note change; the checker event otherwise, the email layout and the `xb_health_runs` rows stay as they are. HS1 and HE1 went live on 14 Dec 2026 from main at dbe0ff6; the export is unchanged between that commit and this change's base, so the drift check compares the live workflow against the export at dbe0ff6.

**HR1 ran on 15 Dec 2026 with `member_removals: not_installed`.** The removals install X2 was not done yet, so there was no status file, and switching the job `on` would have failed `status_missing` every morning. HR1 therefore updated the live workflow and the clone, and added both new settings keys with `"removals_folder"` set to the planned status folder and `"member_removals": "not_installed"`. Both keys were needed even with the job not installed: the live settings without them failed `check-settings` with `settings_keys` (see [Settings file](#settings-file)), which would have stopped the next 07:30 run. After HR1 the live `XB Daily Health` matched the export at that commit (87b50da, the same as f3414c8's) apart from its private values. Once the courier statements change (below) is on `main`, its rule applies: until HC1 is done, no step updates the live workflow from `main` (see "Until HC1 is done" under Courier statements). The "Member removals" row shows `NA` until HR1b switches it `on`.

Prerequisites for HR1b: the removals install X2 is done and the status folder's `last_run_status.json` is visible on this PC through Google Drive for desktop (`schema` `xb.directlocal.member_removals.status.v1`, `finished_at` within the last hour). If the file is not there, HR1b stops: the job would FAIL `status_missing` every morning.

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| HR1 | **n8n first.** (1) Back up the live `XB Daily Health`: a full GET through the local API (`http://127.0.0.1:5678/api/v1` only) into a private, git-ignored backup folder, with its sha256 and `versionId`. (2) Drift check: diff it node by node by name against the export at dbe0ff6 (node ids and positions ignored; Code nodes line by line); only the known private values may differ (webhook path and `webhookId`, the table IDs, the sender workflow ID, the `WATCH` IDs, credential bindings, defaults n8n drops, sticky sizes); anything else stops the step. (3) Private import copy: the merged export with every live private value carried in and the live node ids and positions kept, saved next to the backup (never in a git folder). Leave the `bind_later` placeholders that are still unbound as they are. (4) PUT `{name, nodes, connections, settings}` (never `staticData`), only if `versionId` is unchanged since the backup; then POST `/activate`. (5) Read back: `active` true, `activeVersionId` equals the new `versionId`, the stored nodes, connections and name equal what was sent, settings and `staticData` equal the backup, and the sha256 of each changed Code node (`Validate Health Event`, `Judge And Build Email` with the private `WATCH` IDs put back as placeholders, `Decide Dead-Man`) equals the merged export's. **Then the server, same sitting:** (6) back up `config\daily_health.local.json` (sha256) and today's `health_<date>.json`; (7) bring the clone the task runs from to the merged main; (8) add `"removals_folder"` (the planned status folder's path on this PC) and `"member_removals": "not_installed"` to `expected`, both keys even though the job is not installed; (9) `check-settings` (`{"ok": true}`), then `run --no-send` and read the summary line: `member_removals` `NA`, every other job as in that morning's record. **Done 15 Dec 2026.** | "HEALTH REMOVALS ON" | Re-apply the n8n backup (PUT, then POST `/activate`; read back), return the clone to the previous commit and restore the settings backup, together; then `check-settings`. |
| HR1b | After the removals install X2 (prerequisites above). Server only, no n8n change (the workflow already takes 16 jobs): back up `config\daily_health.local.json`; check that `removals_folder` is the real status folder's path on this PC and correct it if not; set `expected.member_removals` from `not_installed` to `on`; `check-settings` (`{"ok": true}`), then `run --no-send`: `member_removals` must be `OK` on a normal morning, or show the row the status file calls for. | "HEALTH REMOVALS LIVE" | Restore the settings backup (`member_removals` back to `not_installed`); then `check-settings`. |
| HR2 | Observe the mornings after HR1 (records only): no `HEALTH_*` rejection and no dead-man FAIL in `health_<date>.json`; `member_removals` `NA` until HR1b, then `OK`. Three clean mornings after HR1b, with `member_removals` `OK`, are the "3 clean health mornings" the removals expire pilot X4 waits for. | none (records) | None. |

What the owner sees afterwards: nothing on a normal day; on Mondays "Member removals" is one of the OK jobs. A problem gives one row in the 07:30 email, for example `Member removals | FAIL | 22 Dec | The last run was refused (removal_uncertain_unresolved)` (repeated every morning until fixed) or `Member removals | WARN | 22 Dec | 2 member(s) need a hand check (new in the last 24 h)` (that morning only). No name, member number or decision is ever in the email.

### Courier statements

The courier statement downloader ([courier statement runbook](courier_statement_runbook.md)) runs on this PC as the task `\XB\Courier Statements` (09:30). Its own alert covers only a needed sign-in, and only once that alert is live (courier step L5); a run that stops for any other reason, a month the portal stopped listing, or a statement still missing after the 12th reached nobody. Its daily run now writes a codes-only `last_run_status.json` into its state folder after every daily run (`courier_statement_downloader/status.py`: schema `xb.courier_statements.status.v1`, the result code and its exit status, what the run chose, the keep-alive-only switch, the newest fully filed month and a count of missed months; no account, file name, path or portal text). Runs by hand (`keep-alive`, `list`, `download`) and a run that found the lock busy leave the file as it was. A run that cannot use its state folder writes nothing, so the file grows old (`last_run_old`, then `last_run_too_old`). The checker judges it as the job `courier_statements` with the same generic status-file reader as the member removals job (rules above).

Before this change the downloader wrote no status file: only its SQLite state (`courier_state.sqlite3`: filed months, sign-ins and latches, alert outcomes, one row per run), the staged statement files, and one JSON line on standard output that the scheduled task does not keep. The task's last result in Task Scheduler gives only an exit status, not the month.

The event changes again (**17** jobs), and the settings gain `courier_folder`, one `expected` key and two optional thresholds, so the checker, its settings and the n8n workflow change **in one sitting**, between 08:15 and the next 07:30 (`HEALTH_JOBS` 400 or `settings_keys` / `settings_expected_keys` exit 2 otherwise, and the 08:15 dead-man mails a FAIL). Only `Validate Health Event`, `Judge And Build Email`, `Decide Dead-Man` and the `Start Here` note change. HR1 is live (15 Dec 2026, at 87b50da); its export equals the export at f3414c8, and the export is unchanged between that commit and this change's base, so the drift check compares the live workflow against the export at f3414c8. This change merged at 4a80a01; once the AP poster change (below) is on `main` too, HC1 takes the export and the clone at 4a80a01, not a later `main` (a later export wants 18 jobs).

**Until HC1 is done, no other step updates the live `XB Daily Health` from `main`.** Once this change is on `main`, the export's `Validate Health Event` wants 17 jobs, while the live checker still sends 16: an update from `main` alone makes every morning's event fail with `HEALTH_JOBS` (no health email, and the 08:15 dead-man mails a FAIL each day). A step that only binds its own `WATCH` ID in that window edits that one entry in place in the live workflow, or waits for HC1.

HC1 needs nothing from the courier: the job stays `not_installed`, so the checker never judges the folder (it reads `last_run_status.json` there read-only on every run; a missing file or folder is fine). HC2 waits for the courier runbook's step L3 (the daily task installed from a pinned clone at this change's merge commit or later, run once by hand, and its `last_run_status.json` in the state folder). A clone older than this change has no status writer, so its runs leave no file and HC2 cannot pass. When the courier task is installed in `\XB\` (step L3), its name must be in `known_tasks` the same day, or the next morning shows WARN `unknown_task`; HC2 does that if L3 and HC2 fall on the same day, otherwise L3 adds it.

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| HC1 | **n8n first.** (1) Back up the live `XB Daily Health`: a full GET through the local API (`http://127.0.0.1:5678/api/v1` only) into a private, git-ignored backup folder, with its sha256 and `versionId`. (2) Drift check: diff it node by node by name against the export at f3414c8 (node ids and positions ignored; Code nodes line by line); only the known private values may differ (webhook path and `webhookId`, the table IDs, the sender workflow ID, the `WATCH` IDs, credential bindings, defaults n8n drops, sticky sizes); anything else stops the step. (3) Private import copy: the merged export with every live private value carried in and the live node ids and positions kept, saved next to the backup (never in a git folder). Leave the `bind_later` placeholders that are still unbound as they are. (4) PUT `{name, nodes, connections, settings}` (never `staticData`), only if `versionId` is unchanged since the backup; then POST `/activate`. (5) Read back: `active` true, `activeVersionId` equals the new `versionId`, the stored nodes, connections and name equal what was sent, settings and `staticData` equal the backup, and the sha256 of each changed Code node (`Validate Health Event`, `Judge And Build Email` with the private `WATCH` IDs put back as placeholders, `Decide Dead-Man`) equals the merged export's. **Then the server, same sitting:** (6) back up `config\daily_health.local.json` (sha256) and today's `health_<date>.json`; (7) bring the clone the task runs from to this change's merge commit (named in the step's report), not a later `main`, so no later health change rides along; (8) add `"courier_folder"` (the planned courier state folder, the same path the courier runbook's step P0 puts in `paths.state_dir`; it need not exist yet) and `"courier_statements": "not_installed"` to `expected`; (9) `check-settings` (`{"ok": true}`), then `run --no-send` and read the summary line: `courier_statements` `NA`, every other job as in that morning's record. | "HEALTH COURIER ROW" | Re-apply the n8n backup (PUT, then POST `/activate`; read back), return the clone to the previous commit and restore the settings backup, together; then `check-settings`. |
| HC2 | After the courier runbook's step L3 (task installed from a pinned clone at this change's merge commit or later, run once by hand): confirm `last_run_status.json` is in the folder named by `courier_folder` (`schema` `xb.courier_statements.status.v1`, `finished_at` from that run). Back up the settings (sha256); set `"courier_statements": "on"` and make sure `known_tasks` holds `Courier Statements`; `check-settings`, then `run --no-send`: `courier_statements` must be `OK` (or show the row the file calls for). While the downloader is keep-alive only (L3 to L6), only the age, a sign-in and a stopped run are judged; from L6 a statement still missing after the 12th is judged too. No n8n change. | "HEALTH COURIER ON" | Restore the settings backup (`courier_statements` back to `not_installed`); `check-settings`. |
| HC3 | Observe the next three mornings (records only): `courier_statements` `OK` in `health_<date>.json`, no `HEALTH_*` rejection, no dead-man FAIL. | none (records) | None. |

What the owner sees afterwards: nothing on a normal day; on Mondays "Courier statements" is one of the OK jobs. A problem gives one row in the 07:30 email, for example `Courier statements | FAIL | 13 Jan | Last month's statement is still not filed after the 12th` or `Courier statements | WARN | 4 Jan | The courier portal needs the owner to sign in again (the bot stopped visiting)`, repeated every morning until fixed. No account, amount or file name is ever in the email.

### AP poster

The AP poster ([AP poster README](../autocount-ap-poster/README.md)) runs on the AC2 VM as the task `\XB\XB-APPoster` (every 15 minutes) and turns ticked AP approvals into AutoCount purchase invoices. It sends no alert of its own. With `run --status-dir <folder>` it now writes a codes-only `last_run_status.json` into a Drive-synced folder after every run, however the run ended (schema `xb.ap_poster.status.v1`: when the run finished, whether the book is live and the run dry, the exit code and its result, for each attention code, how many runs of the 24 h before it raised it, the refused-login hold with its start date and night failures, and five row counts; no row id, supplier, invoice number, amount or path). The shared example is [tests/fixtures/ap_poster_status.fake.fixture](../tests/fixtures/ap_poster_status.fake.fixture); the poster and this checker are both tested against it. The checker judges it as the job `ap_poster` with the same generic status-file reader as the member removals job (rules above).

- **Refused login (no free AutoCount seat):** the poster holds the rows and retries once in the night (00:00-00:59 SGT). By day that is OK and sends nothing: it heals itself. A refusal at the night retry is a FAIL the next morning (`login_refused_night`, with the number of nights), and so is a hold from an earlier day that the night never retried (`login_hold_overnight`: the night run failed first or did not run).
- **Last 24 h:** each attention count covers the runs of the 24 h before the file's `finished_at`, not only the last run. The task runs every 15 minutes, so a daytime problem (for example a PI that did not read back, or a failed run) is still in the file at 07:30 after the clean runs that followed it, so it shows in the next 07:30 email. A run that could not read its audit (locked out, or failed before reading it) writes its own codes only.
- A run with bad settings (exit 1) writes no file, so the file grows old (`last_run_old`, then `last_run_too_old`).

The event changes again (**18** jobs), and the settings gain `ap_poster_folder`, one `expected` key and two optional thresholds, so the checker, its settings and the n8n workflow change **in one sitting**, between 08:15 and the next 07:30 (`HEALTH_JOBS` 400 or `settings_keys` / `settings_expected_keys` exit 2 otherwise, and the 08:15 dead-man mails a FAIL). Only `Validate Health Event`, `Judge And Build Email` and `Decide Dead-Man` change. `Judge And Build Email` also gains a middle form for the small-print note: when the full note is too long, the paused jobs keep their names and the jobs not watched become a count.

**Until HP1 is done, no other step updates the live `XB Daily Health` from `main`.** Once this change is on `main`, the export's `Validate Health Event` wants 18 jobs, while the live checker still sends 17 (or 16 before HC1): an update from `main` alone makes every morning's event fail with `HEALTH_JOBS`. A step that only binds its own `WATCH` ID in that window edits that one entry in place in the live workflow, or waits for HP1.

**Order with HC1.** HP1 runs after HC1. If HC1 is not done yet, do HC1 first as written (export and clone at 4a80a01), then HP1; the drift check of HP1 compares against the export at 4a80a01. HP1 needs nothing from the VM: the job stays `not_installed`, so a missing status file or folder is fine. HP2 waits for the poster's switch-on step 4 (the task installed with `--status-dir` from a pinned clone that has the status writer, run once by hand, and its `last_run_status.json` visible on this PC).

| # | Step | OK words | Rollback |
| --- | --- | --- | --- |
| HP1 | **n8n first.** (1) Back up the live `XB Daily Health`: a full GET through the local API (`http://127.0.0.1:5678/api/v1` only) into a private, git-ignored backup folder, with its sha256 and `versionId`. (2) Drift check: diff it node by node by name against the export at 4a80a01 (node ids and positions ignored; Code nodes line by line); only the known private values may differ (webhook path and `webhookId`, the table IDs, the sender workflow ID, the `WATCH` IDs, credential bindings, defaults n8n drops, sticky sizes); anything else stops the step. (3) Private import copy: the merged export with every live private value carried in and the live node ids and positions kept, saved next to the backup (never in a git folder). Leave the `bind_later` placeholders that are still unbound as they are. (4) PUT `{name, nodes, connections, settings}` (never `staticData`), only if `versionId` is unchanged since the backup; then POST `/activate`. (5) Read back: `active` true, `activeVersionId` equals the new `versionId`, the stored nodes, connections and name equal what was sent, settings and `staticData` equal the backup, and the sha256 of each changed Code node (`Validate Health Event`, `Judge And Build Email` with the private `WATCH` IDs put back as placeholders, `Decide Dead-Man`) equals the merged export's. **Then the server, same sitting:** (6) back up `config\daily_health.local.json` (sha256) and today's `health_<date>.json`; (7) bring the clone the task runs from to this change's merge commit (named in the step's report), not a later `main`; (8) add `"ap_poster_folder"` (the planned status folder's path on this PC, the folder the poster's installer will get as `--status-dir`; it need not exist yet) and `"ap_poster": "not_installed"` to `expected`, both keys even though the job is not installed; (9) `check-settings` (`{"ok": true}`), then `run --no-send` and read the summary line: `ap_poster` `NA`, every other job as in that morning's record. | "HEALTH AP POSTER ROW" | Re-apply the n8n backup (PUT, then POST `/activate`; read back), return the clone to the previous commit and restore the settings backup, together; then `check-settings`. |
| HP2 | After the poster's switch-on step 4 (prerequisites above): confirm `last_run_status.json` is in the folder named by `ap_poster_folder` (`schema` `xb.ap_poster.status.v1`, `finished_at` within the last 30 minutes). Back up the settings (sha256); correct `ap_poster_folder` if the real folder differs; set `"ap_poster": "on"`; `check-settings`, then `run --no-send`: `ap_poster` must be `OK` (or show the row the file calls for). No n8n change. | "HEALTH AP POSTER ON" | Restore the settings backup (`ap_poster` back to `not_installed`); `check-settings`. |
| HP3 | Observe the next three mornings (records only): `ap_poster` `OK` in `health_<date>.json`, no `HEALTH_*` rejection, no dead-man FAIL. | none (records) | None. |

What the owner sees afterwards: nothing on a normal day, and nothing for a daytime seat refusal that the night retry clears; on Mondays "AP poster" is one of the OK jobs. A problem gives one row in the 07:30 email, for example `AP poster | FAIL | 22 Dec | AutoCount refused the login at the night retry (1 night(s)): licence full, or AutoCount left open overnight` or `AP poster | WARN | 22 Dec | Its STOP file is on, so it posts nothing`, repeated every morning until fixed. No supplier, invoice number or amount is ever in the email.

## Privacy

- Event and records: job ids, closed codes, whole numbers and dates only (the one `detail` is a closed refusal or result code in the VM tools' code form). No names, phones, emails, member numbers, customer ids, paths, host names, item codes or amounts.
- Email rows and lines are written in n8n from fixed templates; the only other text is the fixed workflow labels in the `WATCH` settings of `Judge And Build Email`.
- Credentials: Gmail stays in `XB Ops Alert Email` (reused, never copied; the health workflow has no Gmail node). No Telegram node or credential. The n8n API key lives only in an n8n `n8nApi` credential. The webhook secret is a Header Auth credential in n8n and a Credential Manager entry on the server PC.
- `XB Daily Health` saves no executions (the webhook item holds the Header Auth secret).
- The recipient is set only in `XB Ops Alert Email`, privately, at #288 slice 1.
