# The look of the emails

Every email the automations send through n8n, and the two emails of the heartbeat watch script, share one look (owner decisions INT-AUT325-003 and INT-AUT325-004). This page says what it is, where it is made and how to put a change live.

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

Dates, times, amounts and bill numbers stay on one line. A link, file path or long code may break.

**Wide tables:** an email cannot ask how wide the screen is, so each table is set for the smallest phone (360px). A table that fits keeps the normal size. A wider one is set closer, one step at a time: long codes may break, then less space between the columns, then smaller text. It looks the same on a computer. Only when nothing else is left, such as three amounts of a billion dollars side by side, may an amount break. The steps are `fit` in `XB_TOKENS`.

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

## Live steps

Nothing here has run yet. Avoid 07:00 to 09:30 and the quarter hours. Do D1 and check it before D2.

For D1 and D2: use the local API only, and keep the backup under `C:\XB\backups\n8n\`, outside every repository.

- [ ] **D1, `XB Ops Alert Email`:**
  1. **Back up:** full GET, its sha256, `active`, `versionId` and `activeVersionId`.
  2. **Drift check:** compare it node by node with the last installed export. Only the recipient, the table id and the Gmail credential may differ. Anything else stops the step.
  3. **Change:** in the backup copy, replace the code of **Render Email** with the merged export's, and put the live recipient back into `RECIPIENT`. Change nothing else. `PUT` it only if `versionId` is still the same, then `POST .../activate`.
  4. **Read back:** `active` is true, `activeVersionId` equals the new `versionId`, **Render Email** differs from the export only in the recipient, and every other node equals the backup.
  5. **Proof:** run `XB Heartbeat` once by hand. The email has the navy band and an `OK` badge, and `xb_alert_email_log` has a `sent` row with an empty code. `render_failed` there means the plain text went alone: undo. The next morning, look for the 07:00 email itself, by its time: the hand run also counts for the 09:00 check of the heartbeat script, so a quiet morning alone does not prove that the server PC ran overnight.
- [ ] **D2, `XB Accounts Notice Email`:** the same five parts. The settings, `test_mode`, `live_kinds`, every address, the table ids and the credential stay as they are live. Only the code of **Render Email** changes. **Proof:** the next real notice, or one test call with a kind that is not in `live_kinds`, so it reaches the operations inbox only.
- [ ] **D3, owner, by hand:** the heartbeat script and its copy in `_etc` ([steps, backup and undo](../apps-script/xb_heartbeat_watch/README.md#updating-the-script-about-5-minutes)). Any time from 10:00 to 23:00.

The three steps do not depend on each other: an older sender and a newer script work together, and the other way round.

**Undo:** D1 or D2: put the backup of that one workflow back (`PUT`, then `POST .../activate`) and read it back. D3: the undo steps in the script's README. Emails already sent stay as they are.
