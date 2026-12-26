# The look of the emails

Every alert, report and notice the automations send through n8n, and the two emails of the heartbeat watch script, share one look (owner decisions INT-AUT325-003 and INT-AUT325-004). This page says what it is, where it is made and how to put a change live.

**Live since 26 Dec 2026** in both n8n senders and the heartbeat script. A follow-up waits for [its live steps](#live-steps). EnergyGrid's bill emails have the same look, [from a workflow of their own](#energygrid).

## What the reader sees

- **Navy band:** the name of the system and what happened, a status badge (`FAIL`, `WARN`, `OK`, `TO DO` or `INFO`) and the time.
- **One bold line:** the point of the email.
- **Table:** one row per fact or problem.
- **Next box:** what to do, when there is something to do.
- **Small print:** codes, the runbook, then the last line with the system, severity and key.

The reports with numbered sections (weekly AR/AP summary, sales, stock) keep their own layout in the same colours and width.

| Screen | Width |
| --- | --- |
| Computer | Grows with the window up to 960px |
| Phone | Fills the screen, no side scrolling. Figure tiles stack |

Dates, times, amounts and bill numbers stay on one line, in the small print too (from step D4 on). A link, file path or long code may break.

**Wide tables:** an email cannot ask how wide the screen is, so each table is set for the smallest phone (360px). A table that fits keeps the normal size. A wider one is set closer, one step at a time: long codes may break, then less space between the columns, then smaller text, then the least space. It looks the same on a computer. Three amounts of up to `S$987,654.80` beside a short name stay whole on the smallest phone (from step D4 on; before it they break from S$100,000). Only a wider table than that may break an amount. The steps are `fit` in `XB_TOKENS`.

**Very long emails:** a drawing over 80,000 characters is made once more without the marks that keep figures on one line, so its tables still arrive. If that is too long as well, the plain text goes alone.

**Outlook:** the classic Windows app ignores the 960px limit, as it ignored the older 640px one, so an email fills its window there. The layout uses plain tables and nothing that Outlook needs to understand to show the text. It has not been tested in Outlook.

## Alerts that arrive as plain lines

A calling workflow needs no change. When it sends no `report`, the shared code draws its lines in the same table:

| Line | Becomes |
| --- | --- |
| The first line | The bold line |
| `Label: value` | A row |
| `SOME_CODE: help text` | A row, named in plain words. The code itself goes to the small print |
| `Heading:` with `- items` under it | One row with one line per item |
| `Next: ...` | The Next box |
| `What to do: docs/...`, `Code: ...`, `Execution: ...` | Small print |
| Any other sentence | A `Details` row |

An `ERROR` or `WARN` alert without a `Next:` line says "Forward this email to Claude."

Only the HTML part is drawn this way. The plain-text part, the subject, folding, the flood limit, the duplicate checks and the email logs do not depend on it.

## Where it is made

`n8n-workflows/shared/xb_email_render.js`, block `design` (all colours and sizes are in `XB_TOKENS`) and block `render` (the numbered reports and the message itself). `python n8n-workflows/scripts/generate_email_render.py` copies them into **Render Email** of `XB Ops Alert Email` and `XB Accounts Notice Email`, and the `design` block into the [heartbeat watch script](../apps-script/xb_heartbeat_watch/README.md). Edit the source, never a copy; a test fails when a copy differs.

`tests/test_xb_email_render.py` opens the emails in a browser at 360, 375, 412 and 1280px and checks the width, side scrolling and figures on one line. The examples are made up:

- **Plain lines:** `tests/email_alert_samples.py`.
- **Reports:** `tests/fixtures/email_reports.fake.fixture`, one for every alert title in `tests/email_subjects.py`, every notice kind that sends a report and the daily health email, as the workflow or script built it. A new title, notice kind or workflow that builds a report fails the test until it has one here.
- **Worst tables:** 40 tables at the limits of the report check, in shapes no email has yet.

## When n8n cannot run a step

n8n runs Code steps in a separate task runner. When that is busy or down, n8n does not report an error: it passes the step's **input** on as if it were the result. Both senders therefore act only on a result that was really given (from steps D4 and D5 on).

| Sender | What happens |
| --- | --- |
| `XB Ops Alert Email` | The alert still goes out, once, as plain text. **Choose Message** writes that email itself, without a Code step. If the subject was already decided, it is the usual one. If not, it is `[ Automation Alerts ] Alert Sent Without Its Layout, Needs a Look`, with the caller's own lines. The log row says `render_failed` |
| `XB Accounts Notice Email` | No email, because an unchecked notice must not reach staff. The answer is `send_failed` with `NOTICE_INTERNAL`, and **Log Not Handled** writes that row, so the caller tries again and the daily health check reports it |

- **Not checked for repeats:** an alert whose fold check could not run is sent each time it is called.
- **Heartbeat:** when the fault hits the 07:00 heartbeat before its subject is decided, it arrives with the subject above. The heartbeat script does not count it, so its "No Heartbeat" email may follow. Both say the same: n8n needs a look.
- **Not covered:** n8n itself stopped, or Gmail refusing the email. The heartbeat script and the log cover those.

`tests/test_email_sender_whole_runs.py` puts the fault at every Code step in turn, and at all of them together.

## EnergyGrid

The bill emails (`energygrid_owner_email`) go through a workflow of their own. Its step `Draw Email` holds its own copy of the drawing code, the blocks `design` and `render`. When that step cannot run, the email goes once as plain text.

- **From when:** the new look and [subjects](email_subjects.md#energygrid) are live since 26 Dec 2026, 16:04 SGT. Not seen yet: the first real bill email in the new look.
- **After a change of the drawing code:** EnergyGrid takes it over in a pull request of its own, because EnergyGrid files never share one with other work: `python tests/test_energygrid_owner_email_workflow.py --write-design`. Until then EnergyGrid's emails keep the drawing code they have and still go out. Its CI check `synthetic-windows (rest)` is red meanwhile on every pull request that starts it, also one that changes only `README.md` or `n8n-workflows/README.md`. So take it over at once.
- **One step behind now:** the copy lacks the small-print dates on one line and the extra table step for wide amounts. The EnergyGrid pull request after this change takes them over.

## Live steps

Avoid 07:00 to 09:30 and the quarter hours. Use the local API only, and keep every backup under `C:\XB\backups\n8n\`, outside every repository.

**Done, 26 Dec 2026:**

- [x] **D1, `XB Ops Alert Email`:** 14:26. Proven by a hand run of `XB Heartbeat`.
- [x] **D2, `XB Accounts Notice Email`:** 14:32. No test notice was sent; the next real notice is the proof.
- [x] **D3, the heartbeat script and its copy in `_etc`:** 14:37 ([steps, backup and undo](../apps-script/xb_heartbeat_watch/README.md#updating-the-script-about-5-minutes)).

**Still to look at:** the 07:00 heartbeat of 27 Dec 2026, by its time and label, and one email each in Gmail on a phone and in Outlook.

**Next: the plain email when a step cannot run, the words for vague codes, dates and amounts on one line.** Do D4 and check it before D5.

Live is the export at `201874f` with the **Render Email** code of `350445d`. The merged export has more than this change, so D4 and D5 also switch on:

| Workflow | Comes with it | Effect |
| --- | --- | --- |
| `XB Ops Alert Email` | The system `NET-SALES`, and the names "Marketplace Net Sales" and "Weekly Restock" | It accepts the marketplace job's alerts, which it refuses today |
| `XB Accounts Notice Email` | The kind `RESTOCK_WEEKLY`, the role and setting `buying_lead`, and the same two names | It accepts the weekly restock email. In test only, because the kind is not in `live_kinds` |

- [ ] **D4, `XB Ops Alert Email`:**
  1. **Back up:** full GET, its sha256, `active`, `versionId` and `activeVersionId`.
  2. **Drift check:** compare it node by node with the live base above. Only the recipient, the table id and the Gmail credential may differ. Anything else stops the step.
  3. **Prepare:** the merged export with the live values put in: the table id in the four Data Table steps, the credential on **Send Alert Email**, and the recipient in **two** steps, **Render Email** (`RECIPIENT`) and **Choose Message** (`To:`). Compare both with the backup by sha256. No `REPLACE_WITH_` may be left outside the notes.
  4. **Try the fault on a copy first:** import the prepared workflow as `XB Ops Alert Email - Trial`, not published, and switch **Render Email** and **Log Email Sent** off in it. A step that is off hands its input on, which is what the fault does. Run it once from the editor with a made-up alert (`HEALTH` is not allowed; for example `COURIER`, `WARN`, key `trial:1`). One plain email arrives, with the usual subject and the alert's lines. Without a log row the health check stays quiet. Then archive the copy.
  5. **Change:** `PUT` only if `versionId` is still the same, then `POST .../activate`.
  6. **Read back:** `active` is true, `activeVersionId` equals the new `versionId`, and the live workflow equals the prepared one. New: **Request Was Refused**, **Choose Message**. Gone: **Return Internal Error**. Changed code or values: **Validate Alert Request**, **Decide Fold Or Send**, **Hold Back Alert**, **Render Email**, **Send Alert Email**, **Log Email Sent**, **Log Send Failed**, **Return Sent**, **Return Send Failed** and the notes.
  7. **Proof:** run `XB Heartbeat` once by hand. The email has the navy band, an `OK` badge and the subject `[ XB Heartbeat ] Server PC Is Running, <day>`, and `xb_alert_email_log` has a `sent` row with an empty code. Search Gmail for `subject:"XB heartbeat" newer_than:3d`: it must find this email, or undo the same day, before 07:00. The next morning, look for the 07:00 email itself, by its time.
- [ ] **D5, `XB Accounts Notice Email`:** parts 1, 2, 3, 5 and 6 as in D4.
  - **Prepare:** every value of **Notice Settings** stays as it is live: `test_mode`, `live_kinds` and every address. `buying_lead` is new: add it and leave it at its placeholder, in the same update as the code, because the code refuses every notice while the setting is missing. The table id goes into **five** Data Table steps: **Log Not Handled** is new.
  - **Try the fault on a copy:** as in D4, with **Render Email** and **Log Not Handled** off and `test_mode` true in the copy. The answer is `send_failed` with `NOTICE_INTERNAL`, and no email arrives.
  - **Read back:** new are **Request Was Refused**, **Notice Was Held**, **Email Was Written** and **Log Not Handled**. Changed: **Notice Settings** (`buying_lead` only), **Validate Notice Request**, **Render Email** and the notes. `RESTOCK_WEEKLY` is not in `live_kinds`.
  - **Proof:** the next real notice, on time and in the usual look, with a `sent` row and an empty code.
- [ ] **D6, optional, the heartbeat script:** its copy of the design changed, but its two emails look the same. Take it over with the next change of that script.

D4 and D5 do not depend on each other.

**Undo of D4 or D5:** if nobody changed that workflow since, put its backup back (`PUT`, then `POST .../activate`) and read it back. If somebody did, take out only what the step brought. A workflow that sends `NET-SALES` alerts or restock emails must be switched off first, because the older sender refuses them. Emails already sent stay as they are.
