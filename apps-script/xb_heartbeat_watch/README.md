# XB heartbeat watch (Apps Script)

The off-PC check of the server PC (owner decision INT-AUT325-001, 19 Dec 2026).

- **What it is for:** n8n on the server PC sends one small email every day at 07:00 SGT, subject `[XB heartbeat] OK <YYYY-MM-DD>` (workflow `XB Heartbeat`, [n8n-workflows/xb_heartbeat.workflow.json](../../n8n-workflows/xb_heartbeat.workflow.json), sent through `XB Ops Alert Email`). If the server PC is off, n8n has stopped or the sender is broken, nothing on the PC can say so. This script runs in Google's cloud, in the owner's own account, so it still works when the PC is down.
- **What starts it:** a daily time trigger at about 09:00 SGT (made by `installDailyTrigger`).
- **What it does:** `checkHeartbeat` looks for heartbeat emails from the last 3 days.
  - A heartbeat from the last 25 hours: it files every heartbeat thread away (label `XB heartbeat`, archived, marked read) and sends nothing. The owner's inbox never shows heartbeats.
  - None: it sends one email to the same account, subject `[XB heartbeat watch] MISSING: no heartbeat from the server PC`, with the time of the last heartbeat it saw.
- **Inputs and outputs:** the mailbox only; labels on heartbeat threads and at most one email a day. No address is written in the script: the alert goes to the account the script runs in.
- **Who acts:** the owner forwards a MISSING email to Claude. Claude's first look: is the server PC on, is n8n running (`http://127.0.0.1:5678` on the PC), is `XB Heartbeat` active, and did `XB Ops Alert Email` log a `send_failed` row in `xb_alert_email_log`.
- **Which account:** the Google account that receives `XB Ops Alert Email` (its one recipient). The script only sees that mailbox.

## Owner setup (one time, about 5 minutes)

This is live step HB3 in [docs/daily_health_check.md](../../docs/daily_health_check.md). Do it after `XB Heartbeat` is active and the first `[XB heartbeat] OK` email has arrived.

1. Sign in to the Google account that receives the XB alert emails, then open <https://script.google.com> and choose **New project**.
2. Name the project `XB heartbeat watch`.
3. Delete the sample code in `Code.gs` and paste the whole of [Code.js](Code.js) from this folder. Save.
4. In the function list at the top choose `installDailyTrigger`, then **Run**.
5. Google asks for permission once: choose the account, then **Allow** (it reads Gmail, adds a label, sends an email to this account, and runs on a timer). If Google first says it has not verified the app, choose **Advanced**, then **Go to XB heartbeat watch**: it is your own script.
6. In the function list choose `checkHeartbeat`, then **Run**. The execution log shows `ok`, and the heartbeat email moves out of the inbox into the label `XB heartbeat`.

To stop it: in the project, open **Triggers** (the clock icon) and delete the `checkHeartbeat` trigger.

## Tests

`node --test apps-script/xb_heartbeat_watch/tests/heartbeat_watch.test.cjs` runs the script on a fake mailbox (no Google account). `tests/test_xb_heartbeat_workflow.py` runs the same tests in the repository suite and checks that the subject the sender writes is the one this script watches.
