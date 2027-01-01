# Item import: the sheet reader and its emails

Three n8n workflows around the [item poster](autocount2-automation/item_poster_runbook.md), which makes AutoCount items of the finished rows of the stock master sheet.

**Status: in n8n since 1 Jan 2027. The sheet reader and the emails are switched off; only the error alert is on.** Two readings by hand were right. Nothing on this page is switched on by a merge.

| Workflow | Starts | Does |
| --- | --- | --- |
| `Item Import - Read Stock Master Sheet` ([export](../n8n-workflows/item_sheet_reader.workflow.json)) | Every 15 minutes, at :03, :18, :33 and :48 | Reads the sheet and leaves the new rows in a file for the poster |
| `Item Import - Send Emails` ([export](../n8n-workflows/item_results_mail.workflow.json)) | Every 15 minutes, at :08, :23, :38 and :53 | Reads the poster's results and tells people what went in and what is held |
| `Item Import - Error Alert` ([export](../n8n-workflows/item_import_error_alert.workflow.json)) | When a run of one of the two above breaks off | Tells operations which workflow broke off, and at which step |

The poster itself runs on the AutoCount server at :12, :27, :42 and :57. All times are Singapore time. The first two workflows can also be run by hand.

**What they never do:** write to the sheet, write to AutoCount, or keep a run in n8n (the files hold cost prices).

## The sheet reader

1. It reads the heading row and finds the 18 AutoCount columns by their **exact headings**, small and capital letters and blanks too. Staff may move the columns, not rename them.
   - `ItemCode` must be on the sheet once. The other 17 are looked for from `ItemCode` on, because `UOM` and `Rate` are also in the staff's own part before it.
   - A heading that is missing or there twice stops the run. No file is written.
2. It reads those 18 columns and nothing else, and checks their headings again. A sheet with headings and not a single item code stops the run too: it must not look like a day without new products.
3. It leaves out every code that AutoCount has. That list is `stock_item_index.json.gz`, which the stock export writes every hour. An older list does no harm: the poster sees by itself that an item is there.
4. It writes `item_rows.json` in the poster's `rows` folder. Unfinished, doubled and wrong rows are in it too: the poster judges them.
   - The sheet's other rows go along in short: code, description, brand, style number, style name, size, colour and gender, without price and cost. With them the poster sees that a new row is [an item under another code](autocount2-automation/item_poster_runbook.md#the-same-item-under-another-code). With about 15,000 rows the file is about 3 MB.

**A service without stock control is handed over at every reading.** AutoCount's hourly item list names only items with stock control (and of the inactive ones only those with stock or a recent movement), so such a row looks new to the reader. The poster reads AutoCount itself, sees that the item is there, and makes nothing: the row is `EXISTS` or `DIFFERS`.

**A row that is still being typed waits.** The poster takes a row only when two readings, at least 10 minutes apart, show the same values. So a new row becomes an item about half an hour after the last change. **Tell staff: fill in size, colour, gender and style number together with the rest.** An item goes in without them when they are empty, and what is typed later does not reach AutoCount.

**Every row of the sheet, for the poster's `compare`:** set `by_hand_scope` in **Reader Settings** to `all`, run **Run Once By Hand**, and set it back to `new`. It writes `item_rows_all.json`, a file the poster's runs never read. The timer writes the new rows only, whatever the setting says.

## The emails

**After a run that made items**, one email `[ Item Import ] 2 New Items, 1 Held` lists:

- every new item, with its brand and retail price;
- items that were created but need a look in AutoCount;
- each style number that the poster added to AutoCount, once, with its first item, and with the other number when it is nearly the same as one ([when it does that](autocount2-automation/item_poster_runbook.md#a-new-style-number)). It is there also when that item was refused, and says so then;
- the held lines, with their row in the sheet and what to correct. Newly held lines are all there (up to 300); of the older ones at most 25, as far as the last part has room. The rest is counted.

**When a line is an item under another code** ([the rules](autocount2-automation/item_poster_runbook.md#the-same-item-under-another-code)):

- **It is the only line of the item, and the sheet had the item under another code before:** the code was changed, and the new item is made. It has a list of its own, `New items: the code was changed in the sheet`, with the old code and the stock that still stands under it. Two old codes are both named, each with its stock.
- **Another line of the item stands too, or the last digit of a barcode is wrong:** the line is held. The email names the other code with its row in the sheet and its stock, and says what to do. When the item has one line again, with the new code, it goes in by itself.

**A held line is emailed also when nothing was imported** (owner decision INT-AUT546-9, 30 Dec 2026), so that nobody waits for an item that will not come. A run with nothing new to say sends no email.

**A held line is told once for each reason.** Another edit of the row, a reading that shows the sheet empty or half, or fewer reasons than before tells nothing again. Neither does a line that was put right and is held again for a reason that was told before. A new reason does. Only an item that is in AutoCount starts afresh. The poster keeps count of that ([how](autocount2-automation/item_poster_runbook.md#resultsitem_resultsjson-written-by-this-tool)).

**No held line is lost.** It is left out only when its item is in AutoCount before the email goes. In every other case it is told from its event: because it is told once only, leaving it out would lose it for good. So after an outage an email may name a line that somebody corrected or deleted shortly before.

- **Never in it:** a cost price.
- **Dry run:** nothing is emailed. Only the problems below are told.
- **A long list** goes as several emails of at most 50 lines, `(1 of 2)`. The poster's events alone decide which line is in which part, so a second try after a stop has the same parts, whatever was corrected in the sheet meanwhile.
- **Once each:** the poster numbers its events. The workflow saves which numbers an email holds before it sends it. A second try after a stop sends the same parts under the same references, and the sender drops each one that went already. One case can send an email twice: Gmail took it and gave no answer ([when Gmail cannot be reached](email_design.md#when-gmail-cannot-be-reached)).
- **40 emails a day at most** (a limit of the sender for this email alone). Later items wait for the next day, without an alert.

**Changed items** come in a later version of the poster. The email has one list for each kind of line (`KINDS` in **Plan Emails**). An item with its old and new values is one more entry there. The results file already has a place for both values. Until then the workflow treats an event it does not know as a file it cannot read, so nothing is passed over in silence. **So this workflow and the poster go live from the same commit, this workflow first:** an older one stops at the first new style number.

### Who gets them

`XB Accounts Notice Email` decides that, for the kind `ITEM_IMPORT`:

- **The list:** a Google Sheet with a tab `Recipients` and the headings `notice` and `address`. Each row with `ITEM_IMPORT` under `notice` adds one address. The settings page of the Hub will keep this sheet; it is not built yet. Other columns, and rows for other emails, are left alone.
- **Only addresses at the owner's own domain** get the email, at most 20. Others are left out, and the small print of the email says how many and why.
- **No list yet** (`recipient_sheet` empty or never filled in): the owner alone gets it.
- **`recipient_sheet` is no sheet ID** (a whole link, a blank): the owner alone gets it, and the small print says so.
- **The list cannot be read, or has no usable address:** the owner alone gets it, and the small print says why.
- **Test mode:** only the operations inbox, as for every kind.

### Alerts to operations

`XB Ops Alert Email`, system `ITEM-IMPORT`:

| Subject | Meaning |
| --- | --- |
| `[ Item Import ] The Import Has Problems` | The poster stopped or needs a look. Its own words are in the email. Once for each problem |
| `[ Item Import ] No New Result for 45 Minutes` | The poster is not running, or its files do not reach the shared folder. Once a day until it runs again |
| `[ Item Import ] Result File Missing or Not Readable` | `item_results.json` is gone, damaged or in a newer form. Once a day |
| `[ Item Import ] Sheet Not Read: A Heading Is Missing or There Twice` | See below, `II_HEADINGS` |
| `[ Item Import ] Reading the Sheet Stopped`, `[ Item Import ] Email Not Sent` | See below |
| `[ Item Import ] A Run Broke Off` | A workflow with another name than these two has the error alert as its Error workflow, such as the test copy of live step 4 or a renamed workflow |

**When a run breaks off** without a word of its own, `Item Import - Error Alert` sends the alert: which of the two workflows, and its last step. A stop that already sent its alert is not told a second time.

### What the email workflow remembers

One row in the n8n Data Table `xb_item_email_state`. It holds numbers and times only, no items:

| Column | Type | Meaning |
| --- | --- | --- |
| `name` | string | Always `item_import` |
| `series` | string | The poster's series. With another one the numbers start again from 0 |
| `emailed_no` | number | Everything up to this event was emailed |
| `sending_no` | number | Where the email that is on its way ends. The same as `emailed_no` when none is |
| `alerted_no` | number | The poster's problems up to this event were told |
| `told_file` | string | Since when a missing, damaged or old results file was told, such as `old 2027-01-11T02:12:00.000Z`. Empty: the file is fine |
| `checked_at` | string | When the workflow last ran through, such as `2027-01-11T02:12:00.000Z`. It is saved at every run, also without an email. The [daily health check](daily_health_check.md#item-poster-and-item-import) reads it |

**A lost row** is no disaster: the items of the last 14 days are told once more, in one email.

## When it stops

Each stop sends one alert, nearly always with a code, and the run ends as failed. Google is asked three times, 5 seconds apart, before that. Both workflows try again 15 minutes later by themselves. The same alert comes at most once an hour.

| Code | Meaning | What to do |
| --- | --- | --- |
| `II_HEADINGS` | The email names the headings that are missing or there twice | Put the heading back in the sheet exactly as it was |
| `II_SHEET_CHANGED` | A column was moved while the sheet was read | Nothing, the next run reads it again |
| `II_NO_CODES` | The headings are there, and no row has an item code | Look whether the rows are still in the sheet. Its version history brings them back |
| `II_SHEET_READ` | Google did not give the sheet | With HTTP 403 or 404: is the sheet still shared with the login, and is the tab's name the same? |
| `II_TOO_MANY_ROWS` | More than 5,000 rows have a code that AutoCount lacks | Look for a wrong paste in the item code column |
| `II_ITEM_LIST_FIND`, `II_ITEM_LIST_DOWNLOAD`, `II_ITEM_LIST_READ` | AutoCount's item list is missing, there twice or damaged | Look at the hourly stock export. Without the list every row would look new, so nothing is written |
| `II_ROWS_FILE_SAVE` | The rows file could not be saved | The words after the code are the answer of `AP Approvals - Save Queue File` ([its codes](ap_approvals.md)) |
| `II_SETTINGS` | `by_hand_scope` is neither `new` nor `all` | Correct the setting |
| `II_RESULTS_FIND`, `II_RESULTS_DOWNLOAD` | Google did not give the results file, or there are two of it | With two files: move the older one out of the folder |
| `II_STATE_READ`, `II_STATE_SAVE` | The Data Table could not be read or written, or has two rows for `item_import`. No email goes without it | Look whether the table and its columns are there. With two rows: delete the one with the lower numbers |
| `II_EMAIL_SEND` | The sender refused the email or could not send it | The reason is in `xb_alert_email_log`. The same email is tried at every check |
| No code, only `Last step` | A run broke off, and `Item Import - Error Alert` told it | Open the workflow in n8n and look at that step. No run is kept, so run it by hand to see the error. When the step is not known, n8n stopped or restarted: the next run goes on by itself |
| `II_STEP_NOT_RUN` | n8n could not run a step | Nothing, unless it stays: then look at the memory of the server PC |

**Switch it off:** unpublish the workflow in n8n. The reader off: the poster says `rows_file_too_old` after an hour, and makes nothing. The emails off: nothing is lost for 14 days, because the poster keeps its events that long. What waited goes out when they are on again.

## Live steps

Each step needs the owner's OK. They belong between steps 6 and 11 of the [item poster](autocount2-automation/item_poster_runbook.md#on-the-live-book). For a live workflow: read it, compare it with the last known export, save a backup under `C:\XB\backups\n8n\`, change only the steps named here, keep every private value and credential, publish, and read back that `activeVersionId` is the new `versionId`.

1. **Update the three workflows that the new ones call** (no change for their other callers):
   - `XB Ops Alert Email`: the system `ITEM-IMPORT` and its words.
   - `XB Accounts Notice Email`: [its step 15](accounts_notice_email.md#live-steps-each-needs-its-own-owner-ok-through-the-controller). `ITEM_IMPORT` stays out of `live_kinds`, so its emails go to the operations inbox.
   - `AP Approvals - Save Queue File`: only **Validate Save Request** and the note. It takes files up to 20 MB instead of 200 KB. Read back with one made-up AP file.
   - The two website check workflows hold a copy of the sender's list of systems. Their live copies take the new name at their next update; until then only a web order's text with the words `ITEM-IMPORT` in it could stop one of their alerts.
   - **Undo:** first switch off the reader and the emails, if they are on: the older versions refuse their emails and alerts, so a stop would be silent. Then put the backup back and publish it.
2. **The folders and the table.** The poster's queue folder has `rows`, `results` and `status`. The first two hold cost prices: share them only with the two tools' accounts and people who may see cost prices. `status` holds one small file without items, for the daily health check. Make the Data Table `xb_item_email_state` with the seven columns above.
   - **Undo:** delete the empty table.
3. **Import the three workflows, switched off.** Fill the placeholders in a private copy and bind the Google Drive OAuth2 login of the intake account.
   - First the error alert: `REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID`. Publish it: n8n takes only a published workflow as an Error workflow. It does nothing until a run of a workflow that names it breaks off.
   - Its ID goes into both others, as `REPLACE_WITH_ITEM_IMPORT_ERROR_ALERT_WORKFLOW_ID` (in n8n: Settings, Error workflow).
   - Reader: `REPLACE_WITH_STOCK_MASTER_SPREADSHEET_ID`, `REPLACE_WITH_STOCK_MASTER_TAB_NAME`, `REPLACE_WITH_ITEM_ROWS_FOLDER_ID`, `REPLACE_WITH_AC2_STOCK_BALANCE_FOLDER_ID`, `REPLACE_WITH_AP_APPROVALS_SAVE_QUEUE_FILE_WORKFLOW_ID`, `REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID`.
   - Emails: `REPLACE_WITH_ITEM_RESULTS_FOLDER_ID`, `REPLACE_WITH_ITEM_EMAIL_STATE_TABLE_ID`, `REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID`, `REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID`.
   - **Read back:** the reader and the emails inactive, the error alert active, no saved runs, not available in MCP, and `errorWorkflow` of both is the error alert's ID.
   - **Undo:** unpublish the error alert and delete the three workflows.
4. **Let a small test copy break off,** so that the error alert is seen to work in the live n8n before the other two need it.
   - Make a workflow `Item Import - Error Alert Test` with two steps: a Schedule Trigger, every minute, and behind it a **Stop and Error** named `Break Off On Purpose`. Do not name it `End Run As Failed`: the error alert takes that as told already and sends nothing.
   - In its settings: Error workflow is `Item Import - Error Alert`, no saved runs, not available in MCP.
   - Publish it, wait for its timer, and unpublish it after two or three minutes. A run by hand proves nothing: n8n does not start the Error workflow for it.
   - **Read back:** exactly one email in the operations inbox, `[ Item Import ] A Run Broke Off`, with `Last step: Break Off On Purpose`. In `xb_alert_email_log`, the key `item_import:broke_off_break_off_on_purpose` has one row `sent`; those of the later minutes are `folded`.
   - **No email:** go no further. Look whether the error alert is published, whether the copy's Error workflow is its ID, and whether the log has a `send_failed` row.
   - Then delete the copy.
   - **Undo:** unpublish and delete the copy. Nothing else was changed; the rows in the log stay.
5. **Read the live sheet once, by hand.** Run the reader by hand.
   - **Read back:** `item_rows.json` is there. Compare its number of rows with the sheet's codes that AutoCount lacks, and three rows by eye. The sheet's version history shows no change. Note how long the run took.
   - Then once with `by_hand_scope` `all`, for step 7 of the poster. Set it back to `new`.
   - **Undo:** delete the two files.
6. **Switch the reader on**, before the poster's dry run (its step 9).
   - **Read back:** `read_at` in the poster's results is never older than 20 minutes.
   - The poster's step 8 (the older rows) needs a rows file younger than an hour. With the reader still off, run it by hand right before that step, with `by_hand_scope` `new`.
   - **Undo:** unpublish it.
7. **Switch the emails on**, with the poster in dry run and `ITEM_IMPORT` in test mode.
   - **Read back:** no item email. The state row has the poster's series. Stop the poster's task for an hour: one alert comes, and no second one.
   - **Undo:** unpublish it.
8. **Real emails to the owner.** After the poster's first real items (its step 11) and one test email that is right: add `ITEM_IMPORT` to `live_kinds`.
   - **Undo:** take it out of `live_kinds`.
9. **The list of people**, when the Hub's settings page keeps it: share that sheet with the login, set `recipient_sheet` in the live copy and bind the Google login to **Read Recipient List**.
   - **Read back:** the next email goes to exactly the people on the list, and its small print names no problem.
   - **Undo:** set `recipient_sheet` back to empty. The owner alone gets the email again.
10. **The daily health check**, after step 7: [its own live steps](daily_health_check.md#item-poster-and-item-import). It is the only one that tells that n8n does not start these workflows at all. Until then its email counts both among the jobs that are not watched.

## Tests

[tests/test_item_sheet_reader_workflow.py](../tests/test_item_sheet_reader_workflow.py) and [tests/test_item_results_mail_workflow.py](../tests/test_item_results_mail_workflow.py) walk the exports step by step against a made-up sheet, Drive and Data Table, with the real senders, the real `Save Queue File` and the poster's own code on both sides. They break every Google call, table access and Code step in turn. No n8n, Google or AutoCount is used.
