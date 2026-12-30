# The look of the emails

Every alert, report and notice the automations send through n8n, and the two emails of the heartbeat watch script, share one look (owner decisions INT-AUT325-003 and INT-AUT325-004). This page says what it is, where it is made and how to put a change live.

**Live since 26 Dec 2026** in both n8n senders and the heartbeat script, with every follow-up of that day. The second try for a lost connection is live in both senders since 27 Dec 2026 ([D7 and D8](#live-steps)). EnergyGrid's bill emails have the same look, [from a workflow of their own](#energygrid).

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

Dates, times, amounts and bill numbers stay on one line, in the small print too. A link, file path or long code may break.

**Wide tables:** an email cannot ask how wide the screen is, so each table is set for the smallest phone (360px). A table that fits keeps the normal size. A wider one is set closer, one step at a time: long codes may break, then less space between the columns, then smaller text, then the least space. It looks the same on a computer. Three amounts of up to `S$987,654.80` beside a short name stay whole on the smallest phone. Only a wider table than that may break an amount. The steps are `fit` in `XB_TOKENS`.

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

A long line without an end mark goes on in the next line. A folder path or number after a colon ends its line, so it can be copied as it stands. A name with a word after the number (`2027 Example`) looks like a sentence that goes on: the caller puts an empty line after it, as the two bill intakes do.

An `ERROR` or `WARN` alert without a `Next:` line says "Forward this email to Claude." So an alert that asks its reader for something else says it in a `Next:` line, as the folder alert of the two bill intakes does. Under another label, such as `What to do:`, the email asks for two things.

Only the HTML part is drawn this way. The plain-text part, the subject, folding, the flood limit, the duplicate checks and the email logs do not depend on it.

## Where it is made

`n8n-workflows/shared/xb_email_render.js`, block `design` (all colours and sizes are in `XB_TOKENS`) and block `render` (the numbered reports and the message itself). `python n8n-workflows/scripts/generate_email_render.py` copies them into **Render Email** of `XB Ops Alert Email` and `XB Accounts Notice Email`, and the `design` block into the [heartbeat watch script](../apps-script/xb_heartbeat_watch/README.md). Edit the source, never a copy; a test fails when a copy differs.

The two All channels sales emails have a drawing of their own, the [scoreboard](sales_weekly.md#the-scoreboard): block `board`, with the channels' colours and its sizes in `XB_BOARD_TOKENS`, and its check, block `board-check`. Only `XB Accounts Notice Email` and `Sales Reports - Send` hold them, so no other email changes with them.

`tests/test_xb_email_render.py` opens the emails in a browser at 360, 375, 412 and 1280px and checks the width, side scrolling and figures on one line. The examples are made up:

- **Plain lines:** `tests/email_alert_samples.py`.
- **Reports:** `tests/fixtures/email_reports.fake.fixture`, one for every alert title in `tests/email_subjects.py`, every notice kind that sends a report and the daily health email, as the workflow or script built it. A new title, notice kind or workflow that builds a report fails the test until it has one here.
- **Worst tables:** 40 tables at the limits of the report check, in shapes no email has yet.

## When n8n cannot run a step

n8n runs Code steps in a separate task runner. When that is busy or down, n8n does not report an error: it passes the step's **input** on as if it were the result. Both senders therefore act only on a result that was really given.

| Sender | What happens |
| --- | --- |
| `XB Ops Alert Email` | The alert still goes out, once, as plain text. **Choose Message** writes that email itself, without a Code step. If the subject was already decided, it is the usual one. If not, it is `[ Automation Alerts ] Alert Sent Without Its Layout, Needs a Look`, with the caller's own lines. The log row says `render_failed` |
| `XB Accounts Notice Email` | No email, because an unchecked notice must not reach staff. The answer is `send_failed` with `NOTICE_INTERNAL`, and **Log Not Handled** writes that row, so the caller tries again and the daily health check reports it |

- **Not checked for repeats:** an alert whose fold check could not run is sent each time it is called.
- **Heartbeat:** when the fault hits the 07:00 heartbeat before its subject is decided, it arrives with the subject above. The heartbeat script does not count it, so its "No Heartbeat" email may follow. Both say the same: n8n needs a look.
- **Not covered:** n8n itself stopped, or Gmail refusing the email. The heartbeat script and the log cover those.

`tests/test_email_sender_whole_runs.py` puts the fault at every Code step in turn, and at all of them together.

## When Gmail cannot be reached

Both senders try again only when **no connection to Gmail was made**, because then nothing can have been sent. Every other failure is final, so one call never sends an email twice.

**An email can still come twice after `no_answer`:** Gmail may have taken it, but the caller hears `send_failed` and may call again later. That was so before the second try too. For an alert, twice is better than never.

| What happened | Reason in the log | Tried again |
| --- | --- | --- |
| The name lookup failed, or the connection was refused | `no_connection` | Yes, up to two more times |
| A timeout, or the line dropped | `no_answer` | No: Gmail may have the email |
| Gmail refused it | `http_<status>` | No |
| Anything else | `gmail_error` | No |

- **How long it waits:** 2 seconds each time, and only in the first 4 seconds, because the server jobs that wait for an answer give up after 10 (`timeout_seconds` in their settings; keep it at 10 or more). The heartbeat and the daily health email wait 30 seconds each time: nobody waits for those.
- **How n8n tells them apart:** the send step hands on n8n's error object. Its `httpCode` holds the network code (`ENOTFOUND`, `EAI_AGAIN`, `ECONNREFUSED`, ...) when no answer came, else the HTTP status. Read in the source of n8n 3.6.4, the live version: `HttpRequestV3.node.ts`, `legacy-request.ts` and `node-api.error.ts`. Check it again when n8n gets a new main version.
- **Leave the send step's own "Retry On Fail" off:** it repeats on every error, also after a timeout.

`tests/test_email_sender_whole_runs.py` plays each kind of failure through both workflows.

## EnergyGrid

The bill emails (`energygrid_owner_email`) go through a workflow of their own. Its step `Draw Email` holds its own copy of the drawing code, the blocks `design` and `render`. When that step cannot run, the email goes once as plain text.

- **From when:** the new look and [subjects](email_subjects.md#energygrid) are live since 26 Dec 2026, 16:04 SGT. Not seen yet: the first real bill email in the new look.
- **After a change of the drawing code:** EnergyGrid takes it over in a pull request of its own, because EnergyGrid files never share one with other work: `python tests/test_energygrid_owner_email_workflow.py --write-design`. Until then EnergyGrid's emails keep the drawing code they have and still go out. Its CI check `synthetic-windows (rest)` is red meanwhile on every pull request that starts it, also one that changes only `README.md` or `n8n-workflows/README.md`. So take it over at once.
- **The generator says so too:** it names that command as long as EnergyGrid's copy differs from the shared code.
- **In step now:** since 27 Dec 2026, 17:35 SGT, n8n runs the same drawing code for EnergyGrid as `XB Ops Alert Email`. Each later take-over needs a live step like that one: section 11.2 of [EnergyGrid's runbook](../energygrid-bill-downloader/docs/native_daily_claude_free.md).

## Live steps

Avoid 07:00 to 09:30 and the quarter hours. Use the local API only, and keep every backup under `C:\XB\backups\n8n\`, outside every repository.

**Done, 26 Dec 2026:**

- [x] **D1, `XB Ops Alert Email`:** 14:26. Proven by a hand run of `XB Heartbeat`.
- [x] **D2, `XB Accounts Notice Email`:** 14:32. No test notice was sent; the next real notice is the proof.
- [x] **D3, the heartbeat script and its copy in `_etc`:** 14:37 ([steps, backup and undo](../apps-script/xb_heartbeat_watch/README.md#updating-the-script-about-5-minutes)).

**Still to look at:** one email each in Gmail on a phone and in Outlook.

**Lost:** the 07:00 heartbeat of 27 Dec 2026. The send failed within 0.1 seconds, most likely at the name lookup: Windows had no free network port in that second. D7 is the answer to it.

**Done, 26 Dec 2026, evening: the plain email when a step cannot run, the words for vague codes, dates and amounts on one line.** Both live workflows equal the merged export, apart from the values set at import and the setting `binaryMode` of the alert sender (checked 27 Dec 2026).

- [x] **D4, `XB Ops Alert Email`:** 17:48. It also accepts the marketplace job's `NET-SALES` alerts since then.
- [x] **D5, `XB Accounts Notice Email`:** 17:54. It also accepts the weekly restock email since then, in test only: `RESTOCK_WEEKLY` is not in `live_kinds`.

**Done, 27 Dec 2026: a second try when no connection to Gmail was made, and a folder path that ends where it ends.** No calling workflow changed. The steps stay here for the next change of a sender.

- [ ] **The callers' time limits:** nearly done. Every one on record is 10 or more (27 Dec 2026). Not on record: the `alert` and `summary` of the AR/AP export. A job that is switched on later is read then. Read `timeout_seconds` (the number only) in the live settings of each server job below that is switched on. Read only.
  - **On the AutoCount server:** the stock export (`alert`), the AR/AP export (`alert`, `summary`, `reminder`), the sales extract (`alert`), the member discount check (`alert`), the XT till status (`alert`), the member sync (`send`, in its daily summary and its error alert).
  - **On the server PC:** the daily health check, the sales reports, the stock issue and restock emails (`send`), the marketplace job (`email`), the courier statement job (`alert`; without the setting its code waits 20).
  - **Pass:** every one is 10 or more. With less, a job can give up while the second try still goes out, and the same alert can come twice. Then set that job to 10 first, as a step of its own with its own OK.

- [x] **D7, `XB Ops Alert Email`:** 15:26. Both trials passed, and a hand run of `XB Heartbeat` sent one email at 15:32. Not seen yet: a lost connection followed by a send that works.
  1. **Back up:** full GET, its sha256, `active`, `versionId` and `activeVersionId`.
  2. **Drift check:** compare it step by step with the export that is live (`2a2ed83` before D7 and D8, `68fd234` since then). Only the recipient (in **Render Email** and **Choose Message**), the table id and the Gmail credential may differ. The live workflow setting `binaryMode` (`separate`), which the export does not have, is expected too. n8n also gives **Wait Before Next Try** a `webhookId` of its own when it saves the workflow; it is expected in the read-back, and nothing uses it, because the step waits for a time. Anything else stops the step.
  3. **Prepare:** the merged export with the live values put in: the setting `binaryMode`, the table id in the four Data Table steps, the credential on **Send Alert Email**, and the recipient in **Render Email** (`RECIPIENT`) and **Choose Message** (`To:`). Compare each with the backup by sha256. No `REPLACE_WITH_` may be left outside the notes.
  4. **Try the fault on a copy first:** import the prepared workflow as `XB Ops Alert Email - Trial`, not published. In the copy change the address in **Send Alert Email** to `https://gmail.invalid/` and switch **Log Send Failed** off. Keep the credential, so the copy takes the same way as a real send. No email and no token can leave it: a name that ends in `.invalid` never exists, so no connection is made. Pick the copy by its id, because an older archived one has the same name. Run it twice from the editor, with made-up alerts:
     - **As a server job:** `COURIER`, `WARN`, key `trial:1`, short `trial:1` (one word: with a space the sender refuses the alert, and the trial proves nothing). It ends in under 10 seconds.
     - **As the heartbeat:** `HEALTH`, `INFO`, key `heartbeat`, short `OK <today as YYYY-MM-DD>`, one line, no report. It takes about a minute.
     - **Pass, both times:** **Send Alert Email** ran three times, **Wait Before Next Try** twice, and the last answer is `send_failed` with `no_connection`. Then archive the copy.
  5. **Change:** `PUT` only if `versionId` is still the same, then `POST .../activate` at once: in n8n 3.6.4 the `PUT` alone already goes live.
  6. **Read back:** `active` is true, `activeVersionId` equals the new `versionId`, and the live workflow equals the prepared one, apart from that `webhookId`. New: **Try Sending Again**, **Wait Before Next Try**. Changed: **Classify Send Error**, **Render Email** (the drawing code) and the notes. `binaryMode` is still `separate`.
  7. **Proof:** run `XB Heartbeat` once by hand. One email arrives in the usual look, and `xb_alert_email_log` has one new `sent` row with an empty code. The next morning, look for the 07:00 email itself, by its time.
- [x] **D8, `XB Accounts Notice Email`:** 15:34. No test notice was sent; the next real notice is the proof. Parts 1, 2, 3, 5 and 6 as in D7, without a trial: the same steps decide there.
  - **Prepare:** every value of **Notice Settings** stays as it is live. The table id goes into every Data Table step (five at that time, six since **Find Same Notice** came), the credential on **Send Notice Email**.
  - **Proof:** the next real notice, on time, with one `sent` row and an empty code.
- [ ] **D6, optional, the heartbeat script:** its copy of the design changed, but its two emails look the same. Take it over with the next change of that script.

**Undo of D7 or D8:** if nobody changed that workflow since, put its backup back (`PUT`, then `POST .../activate`) and read it back. If somebody did, take out only what the step brought. Without the second try a moment without a connection loses that email again. Emails already sent stay as they are.

**Undo of D4 or D5:** the same, with the backup of 26 Dec 2026. A workflow that sends `NET-SALES` alerts or restock emails must be switched off first, because the older sender refuses them.

**Done, 27 Dec 2026, early evening: a folder name that stands alone.** The senders did not change.

- [x] **D9, the folder alert of the two bill intakes:** 18:31 to 18:36. An empty line after the folder name, in **Build Waiting Alert**. n8n holds the version of commit 794f90fc of both intakes and of SIMBA's error alert since then, all three switched off. Each folder alert was tried once on a small copy with a made-up bill, and nothing followed the folder name. The full trial of the two pages was not run. Undo: step 7 of each page.

**Next:**

- [ ] **D10, one thing to do in the folder alert of the two bill intakes:** "Next" asks for the folder, and no longer for the email to be forwarded, in **Build Waiting Alert**. Both intakes are switched off in n8n; it goes with their next live update, before the switch-on. Backup, drift check, update, read-back and undo: [SIMBA](simba_invoice_intake.md#live-update-to-this-version), [Town Council](town_council_notice_intake.md#live-update-to-this-version). The senders do not change.
