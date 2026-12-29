# Town Council notice intake: email to Google Drive

Export: [`n8n-workflows/town_council_notice_intake.workflow.json`](../n8n-workflows/town_council_notice_intake.workflow.json), live name `Town Council Notices - Email To Drive`.

**Status (29 Dec 2026):** built, off. This repository copy is inactive and holds no login or private value. Since 27 Dec 2026 n8n holds the version of commit 794f90fc, switched off. Of that version only the folder alert was tried in n8n (27 Dec 2026, passed). The full trial with test copies passed on 25 Dec 2026 for the version before it, so [run it again](simba_invoice_intake.md#trial-with-test-copies) before the switch-on. This repository copy is newer in one step, **Build Waiting Alert**: the alert about a folder that is not ready asks for one thing, in its "Next" line. The [live update](#live-update-to-this-version) brings it to n8n. n8n's copy has its logins and settings except the parent folder and year path, and refuses to run until those two are filled. Each live step below needs the owner's own OK.

## What it does

Once a month the Town Council emails a Service and Conservancy Charges (S&CC) tax invoice as an attached PDF. The PDF is password-protected by the Town Council; the password rule comes in a second email a minute later. The workflow files the attached PDF, exactly as received, in the Google Drive folder of the notice's own year. Anything it cannot prove gets a short note in a review folder for a person.

- **When it runs:** the Gmail Trigger checks the intake mailbox every minute for the subject `Monthly E Notice from Tanjong Pagar Town Council` with an attached file. It only sees mail that arrives after activation; older notices are not back-filled. Mail in Spam or Trash is not seen. Every morning at 08:30 SGT it also takes up notices that wait for their year folder (see [Year folders](#year-folders)).
- **What it reads:** the whole email (headers to prove the sender, the text only to read the month) and the one attached PDF.
- **What it changes:** it creates one file per notice in Google Drive. After filing it gives the email Gmail labels and archives it only when the PDF itself was filed (see "After filing"). It never marks email read, deletes or trashes it, or removes another label except its own waiting label, and never edits or deletes Drive files. It sends no email except the owner's trial copy (while `trial_copy` is true), a waiting alert and an error alert, all to the operations inbox.
- **Password:** none. The PDF stays password-protected; no password, reference number or rule is stored or used. Accounts staff open it with the rule from the Town Council's second email.
- **Monthly check:** on the 18th of each month at 09:00 SGT a separate Schedule Trigger looks in Drive for any notice or review note this workflow stored since the 1st (Singapore time). If there is none it sends one `TC-NOTICE` alert (see "Missing notice" below). It reads no email and stores nothing.
- **No AI:** every decision is fixed code in the workflow.

## How each email is decided

| Email | Result |
| --- | --- |
| From the Town Council address in settings, Gmail shows `dmarc=pass` for its domain, one attached PDF of 1 KB to 5 MB | Filed in the folder of the notice's year as `Nov 2026 - Town Council - S&CC Tax Invoice - <original file name>.pdf` |
| Forwarded (or sent) by an address on the forwarder list, Gmail shows `dmarc=pass` for that address's own domain, one attached PDF | Filed the same way |
| Either of the above, but the folder of the notice's year is not ready | Nothing stored; the email gets the label `Automation/Town Council/Waiting for year folder` and is tried again every morning |
| Either of the above, but the email does not say one clear month | Review note |
| Says it is from the Town Council but Gmail cannot prove it | Review note (it may be fake) |
| From an address that is neither the Town Council address nor on the forwarder list, or a listed forwarder that Gmail cannot prove | Review note |
| Two or more attached files, a file that is not a PDF (name or type), under 1 KB or over 5 MB, or bytes that do not start with `%PDF-` | Review note |
| The separate password email, or any mail without an attached file | Ignored |
| Another subject | Ignored |

An inline signature image (an `image/*` part with a `Content-ID` or an inline disposition, as Outlook adds to forwards) does not count as an attached file.

The month comes from "Tax Invoice for the month of Nov 2026" in the email (the quoted text of a forward counts). It also gives the year folder. If it is missing or appears with two different months, the notice goes to review and a person reads the month from the PDF. The day the email arrived never decides, because a December notice can arrive in January.

A review note is named `Needs review - <YYYY-MM-DD> - Town Council notice.txt` (the date the email arrived). It says why the email was not filed, its Gmail message id and how to find it in Gmail (`rfc822msgid:...`). It never copies the email text, the attachment or its name. The `Message-ID` header is written by the sender, so it is copied only when it has the strict shape `<left@right>` (printable characters, no spaces, at most 250 long); otherwise the note says `rfc822msgid:unknown`.

Each filed PDF gets the Drive description "Password-protected by the Town Council. Password rule: see the Town Council's second email of the same day."

### Proving the sender

Only Gmail's own top `Authentication-Results` header (from `mx.google.com`) counts; anything lower down could have been written by the sender. It must show exactly one DMARC result, and it must be a pass for the sender's own domain (a failing result is never outvoted).

- **Direct or auto-forwarded mail:** the single `From` address is the `tc_sender` in settings and DMARC passes for its domain. An automatic forward that keeps the Town Council's DKIM signature passes; one that breaks it lands in review.
- **A manual forward by staff:** the single `From` address is on `forwarder_addresses` and DMARC passes for that address's domain. A manual forward cannot prove the Town Council sent the PDF. That is accepted here because nothing is paid or keyed from it: the file only lands in the folder of its year under a fixed name.

### Duplicates

Every stored file carries Drive properties: `tcNoticeKey`, `tcStatus` (`FILED` or `REVIEW`), `tcGmailId`, and for filed PDFs `tcSha256` and `tcMonth`. The key of a filed PDF is `<YYYY-MM>-<first 16 characters of its SHA-256>`; a review note's key is `review-<Gmail message id>`. Before storing, the workflow searches Drive:

- the same PDF is filed once, however many times it is forwarded;
- a stored PDF counts only when Google's checksum of the file equals the fingerprint kept with it. So a copy that Google stored but the workflow could not check (the run stopped after the upload) is checked by the next run: a sound copy counts, and next to any other one the notice is stored again, under the same name. A person then puts the bad copy in the bin (see [Recovery](#recovery));
- a different PDF for a month that already has a filed notice (a corrected notice) is filed again with ` (2)`, ` (3)` ... in the name, and no email is sent about it. Emails are handled oldest first, so the first notice keeps the plain name, also when both waited for their year folder (only a correction that arrives after the folder was made, but before the morning look, is filed ahead of the first one);
- a review note is written once per email.

Emails are handled one at a time, so normally two copies in the same minute are filed once. Drive search is not guaranteed to show a file created seconds earlier, so on a rare occasion a second copy can still be filed (possibly under the same name). It is harmless: delete the extra copy.

### Checking what was stored

After each upload the workflow reads the file back from Drive and checks its name, folder, size, description, properties and, for PDFs, Google's SHA-256 checksum against the bytes received.

### After filing

Once a notice or a review note is stored and read back, the email in the intake mailbox gets its Gmail labels and, while `trial_copy` is true, the owner gets one trial copy. Filing is already done, so nothing here can undo it.

| Filed result | Gmail labels | Archived (`INBOX` removed) |
| --- | --- | --- |
| Notice filed (`FILED`) | `gmail_label` (`Automation/Town Council`) | Yes |
| Review note (`REVIEW`) | `gmail_label` and `review_label` (`Automation/Needs review`) | No: it stays in the inbox for a person |

- **Labels by name:** settings hold label names, never ids. Each email's run lists the mailbox's labels (`List Mailbox Labels`), matches each name (exactly, else the same name in another case), creates a missing one once (`Create Gmail Label`), then makes one modify call (`Label And Archive Email`) and checks Gmail's answer (`Check Labels Applied`).
- **Never:** marks the email read, deletes or trashes it, removes any label other than `INBOX` (and only when archiving), or labels any other email.
- **Trial copy:** one `INTAKE_TRIAL` email through `XB Accounts Notice Email` (`Send Trial Copy`). It always goes to that sub-workflow's test recipient (the operations inbox), whatever its `test_mode` or `live_kinds` say. Six fixed lines: source `TC`, result `FILED` or `REVIEW`, month, `Invoice number: none`, the Drive link of the stored file, and the Gmail message id (last 3 characters). No amounts. The month is in capitals there (`NOV 2026`): the sub-workflow accepts only that form. The ref is `trial:tc-<Gmail message id>`, so the same email run again is held as `NOTICE_DUPLICATE` and counts as done. Contract: [accounts_notice_email.md](accounts_notice_email.md) (Intake trial copy).
- **Duplicates:** an email whose PDF or review note is already in Drive (`ALREADY_FILED` or `ALREADY_IN_DRIVE`) stores nothing and gets no trial copy, but does get its labels and archive step: an earlier run may have stopped before them.
- **A problem here never stops the batch.** A failed label list, label create, modify call or unconfirmed answer is noted as a label problem; a trial copy that is not `sent` (or held as `NOTICE_DUPLICATE`) is noted as a trial copy problem. The other emails of the check carry on. After the batch, `Report Problems After Filing` sends one `TC-NOTICE` alert and the run ends as failed:

| Key | Meaning |
| --- | --- |
| `run_failed:gmail_label_failed` | At least one email was filed but not labelled or archived (a trial copy problem may be listed too). |
| `run_failed:trial_copy_failed` | Every email was labelled, but at least one trial copy was not sent. |
| `run_failed:waiting_label_stayed` | Every email was handled, but a waiting label could not be taken off. Nothing to do: the next morning takes it off by itself. |

The same alert also names emails that could not be handled at all (see [Failures](#failures)); their cause then gives the key. For new emails the key goes on with their id endings, for example `run_failed:gmail_label_failed:a02`.

The alert lists the affected Gmail message ids by their last 3 characters only (at most 10, then "and N more"). What to do: nothing needs filing again. Emails of the morning look keep their waiting label, and the next morning labels and archives them by itself (the alert says so). Label new emails by hand in the intake mailbox (archive only the ones filed without review). Then check the intake mailbox Gmail credential (it needs the `gmail.modify` and `gmail.labels` scopes, which n8n's Gmail OAuth2 credential asks for at sign-in) and `XB Accounts Notice Email` (does it accept `INTAKE_TRIAL`?).

## Year folders

Each bill goes into the folder of its **own** year. The year comes from "Tax Invoice for the month of ..." in the email, never from the day the email arrives: a December bill that comes in January goes into December's year.

### Settings and access

| Setting (Intake Settings) | What to put |
| --- | --- |
| `bills_parent_folder_id` | The Drive id of the one folder that holds the folder of every year. |
| `year_folder_path` | The way from that parent folder down to the folder of one year, with `{YYYY}` where the year goes. One name (`{YYYY}`), or up to four separated by `/`, for example `{YYYY}/Bills`. Letters, digits, spaces and `. _ ( ) & + , -` only. |

- The names must match the folders in Drive exactly, capital letters included.
- The Google account behind the n8n Drive credential needs **Editor** access to the parent folder itself, not only to one year inside it. Then a new year's folder is covered by itself.
- The parent folder must be in a My Drive (a folder shared from another person's My Drive is fine), not in a shared drive.
- The real folder names are private, so they are set in n8n only. This repository holds placeholders.

### When the folder is not ready

The workflow looks for the folder just before it stores the bill. If a folder on the way is missing, is there twice, cannot take new files, or the parent folder cannot be opened:

1. nothing is stored;
2. the email gets the label `Automation/Town Council/Waiting for year folder` and nothing else. It stays in the inbox, and no trial copy is sent;
3. one `WARN` alert says what to do, once, in its "Next" line. Its key is `year_folder_<year>_<cause>`, so several bills waiting for one folder give one email.

| Cause | What a person does |
| --- | --- |
| `folder_missing` | The alert names the whole path, for example `2027/Bills`. Create every folder of it that is not there yet, inside the parent folder, in one go. |
| `folder_twice` | Keep one folder and rename the other. |
| `folder_read_only` | Give the workflow's Google account Editor access to the folder. |
| `parent_not_open` | Share the parent folder with that account as Editor, or correct `bills_parent_folder_id`. |

Every morning at 08:30 SGT the workflow takes the emails with that label (at most 100) through the same steps again. A filed bill gets its normal labels, is archived and loses the waiting label. While the folder is still not ready, one alert comes each morning. The monthly check on the 18th may also alert while a notice waits, because nothing is in Drive yet.

- **Oldest first:** the emails of one look, waiting or new, are handled in the order they arrived.
- **One that cannot be handled does not stop the others.** It keeps the waiting label and is tried again the next morning. So does an email that was filed but did not get its labels or its archive step: the next morning puts that right and stores nothing twice.
- **Hand an email in again:** put the label `Automation/Town Council/Waiting for year folder` on it in Gmail. The next morning the workflow handles it like a new one; a bill already in Drive is not stored twice.
- **Filed a waiting bill by hand?** Take the label `Automation/Town Council/Waiting for year folder` off its email. The workflow does not know a file that a person saved, so with the label on it files a second copy once the folder is ready.
- **A Google fault is not a missing folder.** If Drive does not answer or gives an incomplete list, that email stops and the run ends in the failure alert, as for any other Drive step. The alert codes are `drive_search_failed`, `waiting_not_noted`, `waiting_look_failed` and `waiting_label_stayed`.
- **Already filed** still works across years and folders: the duplicate check looks for the bill's own mark in the whole Drive, not in one folder. A bill filed before this change counts too.

### Every January

A person creates the new year's folder (and any folder inside it that `year_folder_path` names) in the parent folder. Nothing in n8n changes. If it is forgotten, the first bill of the new year waits and an alert says so.

### Live update to this version

Its own live step, with the owner's OK, while the workflow is switched off. Folder ids and names go in the private report only.

1. **Look first:** in Drive, note the parent folder, the exact name of each level down to this year's folder, and that the n8n Drive account has Editor access to the parent. If it does not, the folder's owner shares it first.
2. **Back up** the live `Town Council Notices - Email To Drive` (n8n's local API) and note its sha256.
3. **Drift check:** compare the backup with the export it was last updated from (commit 794f90fc since 27 Dec 2026). Only the settings, credentials, sub-workflow ids, error workflow and n8n's own `webhookId` may differ. n8n also gives `List Waiting Emails` a `webhookId` of its own when it saves the workflow; that is expected, and nothing uses it. Anything else: stop and report.
4. **Update** from the merged export, still inactive. Carry over every setting that still exists, the credentials and the sub-workflow ids, and fill `bills_parent_folder_id` and `year_folder_path`. The version n8n holds already has the bindings below, and the newer rules need none. Only an older copy needs them bound now:
   - Gmail credential: `Make Waiting Label`, `Read Labels For Waiting Bill`, `Put On Waiting Label`, `List Labels For Daily Look`, `List Waiting Emails`, `Take Off Waiting Label`.
   - Drive credential: `Open Parent Folder`, `Look For Year Folder`.
   - The `XB Ops Alert Email` id: `Send Waiting Alert`.
5. **Read back:** the difference from the export is those settings, credentials and ids and n8n's own `webhookId` (step 3) only, and the workflow is still inactive. In the code of **Build Waiting Alert**, what to do starts with `'Next: '` and the line after it is an empty one (`''`).
6. **Trial** with [test copies](simba_invoice_intake.md#trial-with-test-copies): a test parent folder without the folder of the test notice's year first (the email waits, one alert; in that email "Next" asks for the folder, nothing follows the folder name, and nothing asks to forward the email), then with it (the notice is filed). The test copy has no daily timer, but its temporary timer hands the same email in again, which goes through the same steps. To see the waiting label come off, let one run start from `Intake Settings` without an email `id`, as the daily look does.
7. **Put back:** restore the backup from step 2 and read it back. Files already stored stay where they are. File by hand any notice that still waits, and take the waiting label off its email.

## Failures

A Gmail or Drive step that fails after its retries, a setting still left as `REPLACE_WITH_...`, an incomplete duplicate check, an upload that is not confirmed or a read-back mismatch stops that email: it is noted (`Note Stopped Email`) and the next email is handled. A step that serves the whole run (the look for waiting notices, `Oldest Email First`, the monthly check) stops it at once. When that is an unexpected error (`step_failed`), the alert names no email, so its key ends in the execution number (`run_failed:step_failed:<number>`): two such runs within the hour give two alerts. Open each execution to see its emails.

**A step n8n could not run** (its task runner is busy, too slow or out of memory) does not show as an error: n8n hands that step's input on to the next one. So each step acts only on a result it was really given, and an email without one is named in the alert (`no_result`). If the runner stays down, the steps that build the alert cannot run either: then only the failed execution shows it.

At the end the workflow:

1. sends one alert through the shared `XB Ops Alert Email` sub-workflow: system `TC-NOTICE`, severity `ERROR`, subject `[XB alert] TC-NOTICE ERROR run_failed:<code>`, fixed lines only: the last 3 characters of each stopped email's Gmail id with the cause, and what to do (no amounts, no reference number, no email text). Emails stopped by different causes share one alert, with the key `run_failed:several_causes`. `XB Ops Alert Email` holds back a repeat of the same key for 60 minutes, so the key ends in the id endings of the new emails (`run_failed:drive_search_failed:a02`): two new notices that fail for the same cause within the hour give two alerts. Emails of the morning look share one key, because they are tried again by themselves;
2. ends the run as failed. Failed executions are kept (`saveDataErrorExecution: all`); successful runs keep no email data.

| Code | Meaning |
| --- | --- |
| `settings` | Intake Settings is not filled in correctly: a `REPLACE_WITH_...` value is left, `review_folder_id` equals the parent folder or the folder of a year, `year_folder_path` has no `{YYYY}`, or an address is not valid. |
| `gmail_read_failed` | Gmail did not return the email. |
| `attachment_read_failed` | Gmail did not return the attached PDF. |
| `drive_search_failed` | A Drive search (the duplicate check, or the look for the year folder) failed or was incomplete. Nothing was filed for that email. |
| `drive_upload_failed` | Drive did not open or confirm the upload, or the file could not be read back. |
| `drive_readback_mismatch` | The stored file does not match what was sent. |
| `internal_fault` | The PDF and its fingerprint did not arrive together (`Keep PDF With Fingerprint`, or the check after it), or a notice reached the folder step without a month. A fault in the workflow, not in the email: report it. Nothing was filed for that email. |
| `no_result` | n8n could not run a step (its task runner was busy, too slow or out of memory), so there was no result to act on. The notice may be in Drive already; running the email again stores nothing twice. |
| `waiting_not_noted` | A notice has no year folder ready, and it could not be labelled as waiting or its alert was not sent. Nothing was filed: check the folder. An email that already had the waiting label is tried again the next morning; run a new one again. |
| `waiting_look_failed` | The 08:30 look for waiting notices could not read the mailbox. The next morning looks again. |
| `waiting_label_stayed` | The waiting label could not be taken off an email that no longer waits. Every email of that run was handled, so nothing needs filing or running again. The next morning takes the label off by itself. |
| `step_failed` | Any other step stopped on an unexpected error. |
| `monthly_check_failed` | The monthly check on the 18th could not search Drive, or gave no result (`TC_MONTHLY_CHECK_FAILED`). |

The monthly check has one more alert, with the key `no_notice_this_month` (code `TC_NO_NOTICE_THIS_MONTH`): by the 18th, no notice was filed and no review note was written this month. Its lines name the likely causes and point to "Missing notice" below.

The alert goes to the operations inbox only. Review notes are business outcomes, not errors, so they send no email. A notice that waits for its year folder sends a `WARN` alert (see [Year folders](#year-folders)).

Some failures never reach a run's own alert:

- **A failed Gmail poll** (for example the Gmail credential stopped refreshing): n8n's Gmail Trigger only logs it on the n8n server. No run starts, no execution is saved and no alert is sent, so neither this workflow nor the daily health check can see it at the time. The monthly check on the 18th catches its effect: no notice this month gives `TC_NO_NOTICE_THIS_MONTH`. The same check catches a stopped info@ forward and a changed Town Council subject or sender.
- **The alert itself cannot be sent**, or **the workflow was switched off**: the daily health check covers these once live step A-L5 binds it. Its `WATCH` entry `REPLACE_WITH_TC_NOTICE_WORKFLOW_ID` (label `Town Council notices`, `errors: true`) counts this workflow's failed executions of the last 24 hours (WARN) and reports it inactive or missing (FAIL) the next morning. See [daily_health_check.md](daily_health_check.md).

### Recovery

The alert names each email that was not handled by the last 3 characters of its Gmail id; the others of that run were handled. An email of the morning look keeps its waiting label and is tried again the next morning, so for that one fix the cause (steps 1 and 2) and stop there. The Gmail Trigger does not offer a new email again.

1. Open the failed execution in n8n, click `Note Stopped Email` and read the error on its input. Each message starts with its code (for example `TC_DRIVE_SEARCH_FAILED:`) and says what to check.
2. Fix the cause (for example reconnect the Google credential, or fill in Intake Settings).
3. In the failed execution, click its first node (`Watch Mailbox For Town Council Notices`) and copy the `id` of the email that ends in the 3 characters of the alert. Open the workflow, put it in `Email To Run Again`, and click `Execute workflow` on `Run Again For One Email`. It runs the same steps for that one email, and a notice already in Drive is not stored twice. If it stopped after the upload, a copy may be in the folder already. The next run checks it: a sound copy counts as filed, and next to a bad one it stores the notice again. **To remove a half-stored copy, put it in the bin with the Google account of the workflow.** Taking it out of the folder with another account is not enough: Drive then still holds the file, and a sound copy still counts as filed. Repeat for any other email the alert names.
4. Put the placeholder back (`REPLACE_WITH_GMAIL_MESSAGE_ID`) and save.
5. Only if running it again is not possible, file the notice by hand: save its PDF in the folder of the notice's year as `<Mon YYYY> - Town Council - S&CC Tax Invoice - <original file name>.pdf`, and take the waiting label off its email if it is there.
6. Delete the failed execution once the email is handled: it holds that email's content.

Do not use n8n's "Retry" on the failed execution: every error goes through the alert, so a retry only repeats `End Run As Failed`.

### Missing notice

The `no_notice_this_month` alert comes from the monthly check on the 18th.

1. Look in the intake mailbox (and Spam) for this month's `Monthly E Notice from Tanjong Pagar Town Council` email.
2. If it is there but was not filed: open the n8n server log or the workflow in n8n. A Gmail Trigger that cannot poll is only logged there. Reconnect the Gmail credential on `Watch Mailbox For Town Council Notices`, `Fetch Full Email` and `Fetch Notice Attachment`.
3. If it is not in the intake mailbox: check info@ and its automatic forward (step A-H0), and whether the Town Council changed its subject or sending address (then update the trigger filter or `tc_sender` through a reviewed change).
4. If the notice is simply late, nothing is wrong; it is filed when it arrives.
5. A notice the trigger has already passed by is not offered again: if you have its Gmail message id (for example from a failed execution), run it through `Run Again For One Email` ("Recovery" step 3); otherwise file it by hand ("Recovery" step 5).

## Settings (in the local import copy only, never committed)

| Setting | Node | What to put |
| --- | --- | --- |
| `tc_sender` | Intake Settings | The Town Council's sending address, one address. Placeholder `REPLACE_WITH_TC_SENDER`. |
| `forwarder_addresses` | Intake Settings | Internal addresses allowed to forward a notice, separated by `;`, commas or new lines. Placeholder `REPLACE_WITH_FORWARDER_ADDRESSES`; left as the placeholder, every forward goes to review. |
| `bills_parent_folder_id` | Intake Settings | Drive folder that holds the folder of every year (see [Year folders](#year-folders)). Placeholder `REPLACE_WITH_BILLS_PARENT_FOLDER_ID`. |
| `year_folder_path` | Intake Settings | The way from it to the folder of one year, for example `{YYYY}/Bills`. Placeholder `REPLACE_WITH_YEAR_FOLDER_PATH`. |
| `review_folder_id` | Intake Settings | One fixed Drive folder for review notes: not the parent folder and not the folder of a year. Placeholder `REPLACE_WITH_TC_REVIEW_FOLDER_ID`. |
| `gmail_label` | Intake Settings | Gmail label name for every Town Council email this workflow stored something for. Committed value `Automation/Town Council` (not private). |
| `review_label` | Intake Settings | Gmail label name added to an email that got a review note. Committed value `Automation/Needs review`; must differ from `gmail_label`. |
| `waiting_label` | Intake Settings | Gmail label name for a notice that waits for its year folder. Committed value `Automation/Town Council/Waiting for year folder`; must differ from the other two. |
| `trial_copy` | Intake Settings | `true` (committed) sends the owner one `INTAKE_TRIAL` copy per email acted on; `false` stops the copies. |
| Workflow | Send Failure Alert and Send Waiting Alert | The n8n id of `XB Ops Alert Email`. Placeholder `REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID`. |
| Workflow | Send Trial Copy | The n8n id of `XB Accounts Notice Email`. Placeholder `REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID`. |

The run refuses to start (alert code `settings`) while `tc_sender`, `bills_parent_folder_id`, `year_folder_path` or `review_folder_id` is a placeholder, or when the two folders are the same, `year_folder_path` is not a plain path with `{YYYY}` in it, a label name is not a plain Gmail label name (letters, digits, spaces, `&._()-` and `/` between parts), two labels are the same, or `trial_copy` is not true or false. Every Drive call uses `supportsAllDrives=false`, so both folders must be in **My Drive** (a folder shared from another person's My Drive is fine), and the Google account behind the n8n Drive credential must be able to add files to them. Default folders: a `Town Council` subfolder of each year's bills folder (the last name in `year_folder_path`), and one `Needs review` folder that stays the same every year.

Credentials, bound in n8n only: Gmail OAuth2 (the intake mailbox) on `Watch Mailbox For Town Council Notices`, `Fetch Full Email`, `Fetch Notice Attachment`, `List Mailbox Labels`, `Create Gmail Label`, `Label And Archive Email` and the six waiting-label steps listed in [Year folders](#live-update-to-this-version); Google Drive OAuth2 on `Look For Existing Copy In Drive`, `Open Parent Folder`, `Look For Year Folder`, `Start Drive Upload`, `Upload File Bytes`, `Read Back Stored File` and `Look For This Month's Notice In Drive` (the monthly check).

## Live steps

Each step is its own owner OK, in this order. The words in quotes are what the owner says.

1. **A-H0 (a person, no agent):** someone with access to the info@ mailbox sets an automatic forward of mail from the Town Council sender to the intake mailbox, keeping a copy in info@. The owner says "TC forward set".
2. **A-L1 "OK import Town Council intake inactive":** import this export into n8n, inactive, MCP access off.
3. **A-L2 "OK bind Town Council intake":** create this year's folder and the `Needs review` folder if missing, bind the Gmail and Drive credentials (the Drive credential on seven nodes, including the monthly check's `Look For This Month's Notice In Drive`), fill Intake Settings and the `XB Ops Alert Email` id (Send Failure Alert, Send Waiting Alert) in the import copy only, and check that the Drive credential can add files to both folders and open the parent folder. Still inactive.
4. **A-L3 "OK re-import XB Ops Alert Email with TC-NOTICE":** back up the live `XB Ops Alert Email`, re-import it from this repository so it accepts `TC-NOTICE`, keep its bindings and published state.
5. **A-L4 "OK activate Town Council intake":** activate. The first real run is the next notice (around the 10th of the month). Pass: one file with the right name, folder, description and properties, and no alert.
6. **A-L5 "OK bind Town Council intake in daily health":** after A-L4, back up the live `XB Daily Health`, update it from the merged export (keeping every private value) if it does not yet have the `Town Council notices` entry, and set `REPLACE_WITH_TC_NOTICE_WORKFLOW_ID` to this workflow's id. Publish and read back. From the next morning an inactive or missing intake is a FAIL and its failed runs are a WARN.

### Go-live with the other invoice intakes

The intake mailbox is the operations inbox today; the accounts inbox may take over later. The go-live executor adds these to its steps (owner phrase "OK Town Council intake on"):

- **S0:** the intake mailbox's Gmail credential exists (name and type), and the live `XB Accounts Notice Email` accepts `INTAKE_TRIAL` and `XB Ops Alert Email` accepts `TC-NOTICE`. Both did on 24 Dec 2026, so S0b and A-L3 are done; repeat them only if this check fails.
- **S0b (done; only if S0 fails):** back up the live `XB Accounts Notice Email` and update it from the merged export so it accepts `INTAKE_TRIAL`, keeping every private value, `test_mode`, `live_kinds` and its published state. Read back: the diff is the kind list, its checks and the two notes only (see [accounts_notice_email.md](accounts_notice_email.md), "Live steps" step 6). Rollback: restore the backup.
- **Trial:** the [trial with test copies](simba_invoice_intake.md#trial-with-test-copies), undone before the switch-on.
- **S2 / S5:** update the inactive import from the merged export (78 nodes), keeping its settings and credentials (what is new: [Year folders](#live-update-to-this-version)). Intake Settings `trial_copy` = true, `gmail_label` = `Automation/Town Council`, `review_label` = `Automation/Needs review`; the intake mailbox's Gmail credential on every Gmail node, the label nodes included (`List Mailbox Labels`, `Create Gmail Label`, `Label And Archive Email`); `Send Trial Copy` gets the id of `XB Accounts Notice Email`.
- **S8:** the daily health entries for this workflow and for the consignment check get their ids. Set the id in place in the live copy's existing `WATCH` list (no re-import). A re-import of `XB Daily Health` from main needs the daily health step HS1 (watching the nightly AC2 sales extract) first; it looks done (24 Dec 2026), so confirm it before relying on that.
- **Pass:** one `INTAKE_TRIAL` email in the operations inbox per email acted on; the email is labelled in the intake mailbox, and archived when filed.

## Acceptance checks still to do with real mail

These cannot be proven offline:

- The automatically forwarded notice reaches the intake mailbox with `dmarc=pass` for the Town Council's domain in Gmail's top `Authentication-Results`. If not, every notice lands in review with "Gmail could not confirm it really came from the Town Council"; then list info@ as a forwarder (if the forward arrives from info@) or fix the forward.
- The attachment is `application/pdf` and the email text holds "Tax Invoice for the month of <Mon YYYY>".
- Drive returns `sha256Checksum` and `description` on read-back.
- The intake mailbox's Gmail credential may list, create and apply labels: the first filed notice is labelled `Automation/Town Council` and archived, with no `run_failed:gmail_label_failed` alert.
- The first monthly check on the 18th after activation finds that month's notice (or its review note) and ends quietly, with no alert. If activation comes after the 10th, the first check may alert `no_notice_this_month` simply because that month's notice arrived before activation: then confirm it was filed by hand.
- Checked in a separate n8n 3.6.4 with made-up mail (24 Dec 2026): `$('Node').first()` gives the current email's data, and `Keep PDF With Fingerprint` puts the PDF back after the Crypto step, which leaves the file behind. A made-up notice was filed, labelled and archived; the same notice again, and `Run Again For One Email`, stored nothing new.
- Checked in a separate n8n 3.6.4 with made-up mail and no network (24 Dec 2026): a notice whose folder was missing waited, with one alert. Nothing was stored while the folder was missing. Once it existed, the next look filed the bill in its own year and took the waiting label off; the same mail again stored nothing new. The rules added since then (oldest first, one stopped email, a copy that could not be checked) are proven offline only, on whole runs with made-up answers.
- Checked in n8n itself with a test copy of the version it held then and a test folder in real Drive (25 Dec 2026): without the year folder the notice waited, with one alert; once the folder was there, the daily look filed it, archived the email and took the waiting label off; the same email again stored nothing. Still to see: the real parent folder opens for the n8n account.

## Not covered

- Back-filling notices that arrived before activation.
- Opening or decrypting the PDF, or reading any amount from it.
- Reminding accounts staff when a month's notice is missing: the monthly check alerts the operations inbox only, until an accounts email route exists.
