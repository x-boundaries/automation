# XB heartbeat watch (Apps Script)

The off-PC check of the server PC (owner decision INT-AUT325-001, 19 Dec 2026).

- **What it is for:** n8n on the server PC sends one small email every day at 07:00 SGT, subject `[ XB Heartbeat ] Server PC Is Running, 21 Dec 2026` (workflow `XB Heartbeat`, [n8n-workflows/xb_heartbeat.workflow.json](../../n8n-workflows/xb_heartbeat.workflow.json), sent through `XB Ops Alert Email`). If the server PC is off, n8n has stopped or the sender is broken, nothing on the PC can say so. This script runs in Google's cloud, in the owner's own account, so it still works when the PC is down.
- **What starts it:** a daily time trigger at about 09:00 SGT (made by `installDailyTrigger`).
- **What it does:** `checkHeartbeat` looks for heartbeat emails from the last 3 days. Only an email with the exact subject **and** from the expected sender counts (the older subject `[XB heartbeat] OK 2026-12-21` still counts, so the script can be updated before the sender); the same subject from any other address is ignored and left where it is.
  - A heartbeat from the last 25 hours: it files every heartbeat thread away (label `XB heartbeat`, archived, marked read) and sends nothing. The owner's inbox never shows heartbeats.
  - None: it sends one email to the same account, subject `[ XB Heartbeat Watch ] No Heartbeat from the Server PC`, with the time of the last heartbeat it saw. If emails with the heartbeat subject came from another address, it says how many.
  - Sender setting missing or not one address: it sends `[ XB Heartbeat Watch ] Not Set Up: Heartbeat Sender Missing` instead of checking.
- **Setting:** the script property `HEARTBEAT_SENDER`, the one address the heartbeat emails come from. The owner fills it in once; it stays in the Apps Script project, is never written in this repository, and survives pasting a newer script. If the sending Gmail account ever changes, change it here too.
- **Inputs and outputs:** the mailbox and that setting; labels on heartbeat threads and at most one email a day. No address is written in the script: the alert goes to the account the script runs in.
- **Who acts:** the owner forwards a "No Heartbeat" email to Claude. Claude's first look: is the server PC on, is n8n running (`http://127.0.0.1:5678` on the PC), is `XB Heartbeat` active, and did `XB Ops Alert Email` log a `send_failed` row in `xb_alert_email_log`.
- **Where it lives:** the script that runs, with its daily timer, is in the owner's own Drive (owner decision INT-AUT325-002). A copy of the same code sits in the shared drive folder `_etc` so the team can find it; the copy never gets a timer.
- **Which account:** the Google account that receives `XB Ops Alert Email` (its one recipient). The script only sees that mailbox.

## Owner setup (one time, about 5 minutes)

This is live step HB3 in [docs/daily_health_check.md](../../docs/daily_health_check.md). Do it after `XB Heartbeat` is active and the first `[ XB Heartbeat ]` email has arrived.

1. Sign in to the Google account that receives the XB alert emails, then open <https://script.google.com> and choose **New project**.
2. Name the project `XB heartbeat watch`.
3. Delete the sample code in `Code.gs` and paste the whole of [Code.js](Code.js) from this folder. Save.
4. Open one `[ XB Heartbeat ]` email in Gmail and copy the address it came from (the part between `<` and `>` next to the sender's name). In the project open **Project Settings** (the gear icon), scroll to **Script Properties**, choose **Add script property**, type `HEARTBEAT_SENDER` as the property and paste the address as the value, then **Save script properties**. Go back to the **Editor** (the `< >` icon).
5. In the function list at the top choose `installDailyTrigger`, then **Run**.
6. Google asks for permission once: choose the account, then **Allow** (it reads Gmail, adds a label, sends an email to this account, and runs on a timer). If Google first says it has not verified the app, choose **Advanced**, then **Go to XB heartbeat watch**: it is your own script.
7. In the function list choose `checkHeartbeat`, then **Run**. The heartbeat email moves out of the inbox into the label `XB heartbeat`, and no `[ XB Heartbeat Watch ]` email comes. If one does come, it says what to correct; run `checkHeartbeat` again after that.

## Updating the script (about 3 minutes)

After every change to [Code.js](Code.js), in this order. The setting `HEARTBEAT_SENDER` and the timer stay as they are.

**A. The script that runs (your own Drive)**

1. Open the project `XB heartbeat watch` in your own Drive.
2. Click into the code of `Code.gs`, press **Ctrl+A**, then paste the new code over it.
3. Press **Ctrl+S**.
4. In the function list at the top choose `checkHeartbeat`, then **Run**. No new email should come. If a `[ XB Heartbeat Watch ]` email does come, forward it to Claude.
5. Open **Triggers** (the clock icon). There must be exactly one line, `checkHeartbeat`. Do not run `installDailyTrigger` again.

**B. The copy (shared drive folder `_etc`)**

1. Open the copy of the project in `_etc` and paste the same code over it, as in A2.
2. Above the code, keep these lines as the first lines:

   ```js
   // COPY ONLY. This project does not run. The script that runs, with its timer, is in the owner's own Drive.
   // Never add a trigger here and never run installDailyTrigger here.
   ```

3. Press **Ctrl+S**. Do not run anything here. Its **Triggers** page must stay empty.

**Undo:** only while the heartbeat emails still have the older subject, `[XB heartbeat] OK ...`. In project A, open **Project history** (the clock with an arrow), choose the version before, and copy its code back.

If `[ XB Heartbeat ]` emails already arrive, undo the sender first ([undo steps](../../docs/email_subjects.md#live-steps)). The older code does not know the new subject, so it would send a false "missing" email every morning.

To stop it: in the project, open **Triggers** (the clock icon) and delete the `checkHeartbeat` trigger.

## Tests

`node --test apps-script/xb_heartbeat_watch/tests/heartbeat_watch.test.cjs` runs the script on a fake mailbox (no Google account). `tests/test_xb_heartbeat_workflow.py` runs the same tests in the repository suite and checks that the subject the sender writes is the one this script watches.
