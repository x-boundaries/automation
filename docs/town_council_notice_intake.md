# Town Council notice intake: email to Google Drive

Export: [`n8n-workflows/town_council_notice_intake.workflow.json`](../n8n-workflows/town_council_notice_intake.workflow.json), live name `Town Council Notices - Email To Drive`.

This repository copy is inactive and holds no login or private value. n8n has an inactive import with its settings filled in; it still needs the Gmail credential and this newer version. Each live step below needs the owner's own OK.

## What it does

Once a month the Town Council emails a Service and Conservancy Charges (S&CC) tax invoice as an attached PDF. The PDF is password-protected by the Town Council; the password rule comes in a second email a minute later. The workflow files the attached PDF, exactly as received, in a Google Drive folder. Anything it cannot prove gets a short note in a review folder for a person.

- **When it runs:** the Gmail Trigger checks the intake mailbox every minute for the subject `Monthly E Notice from Tanjong Pagar Town Council` with an attached file. It only sees mail that arrives after activation; older notices are not back-filled. Mail in Spam or Trash is not seen.
- **What it reads:** the whole email (headers to prove the sender, the text only to read the month) and the one attached PDF.
- **What it changes:** it creates one file per notice in Google Drive. After filing it gives the email Gmail labels and archives it only when the PDF itself was filed (see "After filing"). It never marks email read, deletes or trashes it, or removes another label, and never edits or deletes Drive files. It sends no email except the owner's trial copy (while `trial_copy` is true) and an error alert, both to the operations inbox.
- **Password:** none. The PDF stays password-protected; no password, reference number or rule is stored or used. Accounts staff open it with the rule from the Town Council's second email.
- **Monthly check:** on the 18th of each month at 09:00 SGT a separate Schedule Trigger looks in Drive for any notice or review note this workflow stored since the 1st (Singapore time). If there is none it sends one `TC-NOTICE` alert (see "Missing notice" below). It reads no email and stores nothing.
- **No AI:** every decision is fixed code in the workflow.

## How each email is decided

| Email | Result |
| --- | --- |
| From the Town Council address in settings, Gmail shows `dmarc=pass` for its domain, one attached PDF of 1 KB to 5 MB | Filed in the notice folder as `Nov 2026 - Town Council - S&CC Tax Invoice - <original file name>.pdf` |
| Forwarded (or sent) by an address on the forwarder list, Gmail shows `dmarc=pass` for that address's own domain, one attached PDF | Filed the same way |
| Says it is from the Town Council but Gmail cannot prove it | Review note (it may be fake) |
| From an address that is neither the Town Council address nor on the forwarder list, or a listed forwarder that Gmail cannot prove | Review note |
| Two or more attached files, a file that is not a PDF (name or type), under 1 KB or over 5 MB, or bytes that do not start with `%PDF-` | Review note |
| The separate password email, or any mail without an attached file | Ignored |
| Another subject | Ignored |

An inline signature image (an `image/*` part with a `Content-ID` or an inline disposition, as Outlook adds to forwards) does not count as an attached file.

The month comes from "Tax Invoice for the month of Nov 2026" in the email (the quoted text of a forward counts). If it is missing or appears with two different months, the month of the email date (Singapore time) is used and the name ends `... (month from email date).pdf`.

A review note is named `Needs review - <YYYY-MM-DD> - Town Council notice.txt` (the date the email arrived). It says why the email was not filed, its Gmail message id and how to find it in Gmail (`rfc822msgid:...`). It never copies the email text, the attachment or its name. The `Message-ID` header is written by the sender, so it is copied only when it has the strict shape `<left@right>` (printable characters, no spaces, at most 250 long); otherwise the note says `rfc822msgid:unknown`.

Each filed PDF gets the Drive description "Password-protected by the Town Council. Password rule: see the Town Council's second email of the same day."

### Proving the sender

Only Gmail's own top `Authentication-Results` header (from `mx.google.com`) counts; anything lower down could have been written by the sender. It must show exactly one DMARC result, and it must be a pass for the sender's own domain (a failing result is never outvoted).

- **Direct or auto-forwarded mail:** the single `From` address is the `tc_sender` in settings and DMARC passes for its domain. An automatic forward that keeps the Town Council's DKIM signature passes; one that breaks it lands in review.
- **A manual forward by staff:** the single `From` address is on `forwarder_addresses` and DMARC passes for that address's domain. A manual forward cannot prove the Town Council sent the PDF. That is accepted here because nothing is paid or keyed from it: the file only lands in one fixed folder under a fixed name.

### Duplicates

Every stored file carries Drive properties: `tcNoticeKey`, `tcStatus` (`FILED` or `REVIEW`), `tcGmailId`, and for filed PDFs `tcSha256` and `tcMonth`. The key of a filed PDF is `<YYYY-MM>-<first 16 characters of its SHA-256>`; a review note's key is `review-<Gmail message id>`. Before storing, the workflow searches Drive:

- the same PDF is filed once, however many times it is forwarded;
- a different PDF for a month that already has a filed notice (a corrected notice) is filed again with ` (2)`, ` (3)` ... in the name, and no email is sent about it;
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
- **Duplicates:** an email whose PDF or review note is already in Drive (`ALREADY_FILED` or `ALREADY_IN_DRIVE`) stores nothing, so it gets no labels, no archive and no trial copy. Label it by hand if wanted.
- **A problem here never stops the batch.** A failed label list, label create, modify call or unconfirmed answer is noted as a label problem; a trial copy that is not `sent` (or held as `NOTICE_DUPLICATE`) is noted as a trial copy problem. The other emails of the check carry on. After the batch, `Report Problems After Filing` sends one `TC-NOTICE` alert and the run ends as failed:

| Key | Meaning |
| --- | --- |
| `run_failed:gmail_label_failed` | At least one email was filed but not labelled or archived (a trial copy problem may be listed too). |
| `run_failed:trial_copy_failed` | Every email was labelled, but at least one trial copy was not sent. |

The alert lists the affected Gmail message ids by their last 3 characters only (at most 10, then "and N more"). What to do: nothing needs filing again. Label those emails by hand in the intake mailbox (archive only the ones filed without review), then check the intake mailbox Gmail credential (it needs the `gmail.modify` and `gmail.labels` scopes, which n8n's Gmail OAuth2 credential asks for at sign-in) and `XB Accounts Notice Email` (does it accept `INTAKE_TRIAL`?).

## Failures

A Gmail or Drive step that fails after its retries, a setting still left as `REPLACE_WITH_...`, an incomplete duplicate check, an upload that is not confirmed or a read-back mismatch stops the run. The workflow then:

1. sends one alert through the shared `XB Ops Alert Email` sub-workflow: system `TC-NOTICE`, severity `ERROR`, subject `[XB alert] TC-NOTICE ERROR run_failed:<code>`, fixed lines only (no amounts, no reference number, no email text);
2. ends the run as failed. Failed executions are kept (`saveDataErrorExecution: all`); successful runs keep no email data.

| Code | Meaning |
| --- | --- |
| `settings` | Intake Settings is not filled in correctly: a `REPLACE_WITH_...` value is left, `review_folder_id` equals `notice_folder_id`, or an address is not valid. |
| `gmail_read_failed` | Gmail did not return the email. |
| `attachment_read_failed` | Gmail did not return the attached PDF. |
| `drive_search_failed` | The Drive duplicate check failed or was incomplete. Nothing was filed for that email. |
| `drive_upload_failed` | Drive did not open or confirm the upload, or the file could not be read back. |
| `drive_readback_mismatch` | The stored file does not match what was sent. |
| `internal_fault` | The PDF and its fingerprint did not arrive together (`Keep PDF With Fingerprint`, or the check after it). A fault in the workflow, not in the email: report it. Nothing was filed for that email. |
| `step_failed` | Any other step stopped on an unexpected error. |
| `monthly_check_failed` | The monthly check on the 18th could not search Drive (`TC_MONTHLY_CHECK_FAILED`). |

The monthly check has one more alert, with the key `no_notice_this_month` (code `TC_NO_NOTICE_THIS_MONTH`): by the 18th, no notice was filed and no review note was written this month. Its lines name the likely causes and point to "Missing notice" below.

The alert goes to the operations inbox only. Review notes are business outcomes, not errors, so they send no email.

Some failures never reach a run's own alert:

- **A failed Gmail poll** (for example the Gmail credential stopped refreshing): n8n's Gmail Trigger only logs it on the n8n server. No run starts, no execution is saved and no alert is sent, so neither this workflow nor the daily health check can see it at the time. The monthly check on the 18th catches its effect: no notice this month gives `TC_NO_NOTICE_THIS_MONTH`. The same check catches a stopped info@ forward and a changed Town Council subject or sender.
- **The alert itself cannot be sent**, or **the workflow was switched off**: the daily health check covers these once live step A-L5 binds it. Its `WATCH` entry `REPLACE_WITH_TC_NOTICE_WORKFLOW_ID` (label `Town Council notices`, `errors: true`) counts this workflow's failed executions of the last 24 hours (WARN) and reports it inactive or missing (FAIL) the next morning. See [daily_health_check.md](daily_health_check.md).

### Recovery

The Gmail Trigger does not offer an email again after a failed run, and a failure on one email also stops the rest of that minute's emails.

1. Open the failed execution in n8n and read the error on the red node. Each message starts with its code (for example `TC_DRIVE_SEARCH_FAILED:`) and says what to check.
2. Fix the cause (for example reconnect the Google credential, or fill in Intake Settings).
3. In the failed execution, click its first node (`Watch Mailbox For Town Council Notices`) and copy the email's `id`. Open the workflow, put it in `Email To Run Again`, and click `Execute workflow` on `Run Again For One Email`. It runs the same steps for that one email, and a notice already in Drive is not stored twice. If the read-back had failed, first look in the folder for a half-stored copy and remove it. Repeat for any other email of the same minute.
4. Put the placeholder back (`REPLACE_WITH_GMAIL_MESSAGE_ID`) and save.
5. Only if running it again is not possible, file the notice by hand: save its PDF in the notice folder as `<Mon YYYY> - Town Council - S&CC Tax Invoice - <original file name>.pdf`.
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
| `notice_folder_id` | Intake Settings | Drive folder for filed notices. Placeholder `REPLACE_WITH_TC_FOLDER_ID`. |
| `review_folder_id` | Intake Settings | A different Drive folder for review notes. Placeholder `REPLACE_WITH_TC_REVIEW_FOLDER_ID`. |
| `gmail_label` | Intake Settings | Gmail label name for every Town Council email this workflow stored something for. Committed value `Automation/Town Council` (not private). |
| `review_label` | Intake Settings | Gmail label name added to an email that got a review note. Committed value `Automation/Needs review`; must differ from `gmail_label`. |
| `trial_copy` | Intake Settings | `true` (committed) sends the owner one `INTAKE_TRIAL` copy per email acted on; `false` stops the copies. |
| Workflow | Send Failure Alert | The n8n id of `XB Ops Alert Email`. Placeholder `REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID`. |
| Workflow | Send Trial Copy | The n8n id of `XB Accounts Notice Email`. Placeholder `REPLACE_WITH_ACCOUNTS_NOTICE_EMAIL_WORKFLOW_ID`. |

The run refuses to start (alert code `settings`) while `tc_sender`, `notice_folder_id` or `review_folder_id` is a placeholder, or when the two folders are the same, a label name is not a plain Gmail label name (letters, digits, spaces, `&._()-` and `/` between parts), the two labels are the same, or `trial_copy` is not true or false. Every Drive call uses `supportsAllDrives=false`, so both folders must be in **My Drive** (a folder shared from another person's My Drive is fine), and the Google account behind the n8n Drive credential must be able to add files to them. Default folders: a `Town Council` subfolder of the utilities folder where the EnergyGrid bills are filed, and a `Needs review` subfolder inside it.

Credentials, bound in n8n only: Gmail OAuth2 (the intake mailbox) on `Watch Mailbox For Town Council Notices`, `Fetch Full Email`, `Fetch Notice Attachment`, `List Mailbox Labels`, `Create Gmail Label` and `Label And Archive Email`; Google Drive OAuth2 on `Look For Existing Copy In Drive`, `Start Drive Upload`, `Upload File Bytes`, `Read Back Stored File` and `Look For This Month's Notice In Drive` (the monthly check).

## Live steps

Each step is its own owner OK, in this order. The words in quotes are what the owner says.

1. **A-H0 (a person, no agent):** someone with access to the info@ mailbox sets an automatic forward of mail from the Town Council sender to the intake mailbox, keeping a copy in info@. The owner says "TC forward set".
2. **A-L1 "OK import Town Council intake inactive":** import this export into n8n, inactive, MCP access off.
3. **A-L2 "OK bind Town Council intake":** create the `Town Council` and `Needs review` folders if missing, bind the Gmail and Drive credentials (the Drive credential on five nodes, including the monthly check's `Look For This Month's Notice In Drive`), fill Intake Settings and the Send Failure Alert workflow id in the import copy only, and check that the Drive credential can add files to both folders. Still inactive.
4. **A-L3 "OK re-import XB Ops Alert Email with TC-NOTICE":** back up the live `XB Ops Alert Email`, re-import it from this repository so it accepts `TC-NOTICE`, keep its bindings and published state.
5. **A-L4 "OK activate Town Council intake":** activate. The first real run is the next notice (around the 10th of the month). Pass: one file with the right name, folder, description and properties, and no alert.
6. **A-L5 "OK bind Town Council intake in daily health":** after A-L4, back up the live `XB Daily Health`, update it from the merged export (keeping every private value) if it does not yet have the `Town Council notices` entry, and set `REPLACE_WITH_TC_NOTICE_WORKFLOW_ID` to this workflow's id. Publish and read back. From the next morning an inactive or missing intake is a FAIL and its failed runs are a WARN.

### Go-live with the other invoice intakes

The intake mailbox is the operations inbox today; the accounts inbox may take over later. The go-live executor adds these to its steps (owner phrase "OK Town Council intake on"):

- **S0:** the intake mailbox's Gmail credential exists (name and type), and the live `XB Accounts Notice Email` accepts `INTAKE_TRIAL` and `XB Ops Alert Email` accepts `TC-NOTICE`. Both did on 24 Dec 2026, so S0b and A-L3 are done; repeat them only if this check fails.
- **S0b (done; only if S0 fails):** back up the live `XB Accounts Notice Email` and update it from the merged export so it accepts `INTAKE_TRIAL`, keeping every private value, `test_mode`, `live_kinds` and its published state. Read back: the diff is the kind list, its checks and the two notes only (see [accounts_notice_email.md](accounts_notice_email.md), "Live steps" step 6). Rollback: restore the backup.
- **Trial:** the [trial with test copies](simba_invoice_intake.md#trial-with-test-copies), undone before the switch-on.
- **S2 / S5:** update the inactive import from the merged export (51 nodes), keeping its settings and credentials. Intake Settings `trial_copy` = true, `gmail_label` = `Automation/Town Council`, `review_label` = `Automation/Needs review`; the intake mailbox's Gmail credential on every Gmail node, the label nodes included (`List Mailbox Labels`, `Create Gmail Label`, `Label And Archive Email`); `Send Trial Copy` gets the id of `XB Accounts Notice Email`.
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

## Not covered

- Back-filling notices that arrived before activation.
- Opening or decrypting the PDF, or reading any amount from it.
- Reminding accounts staff when a month's notice is missing: the monthly check alerts the operations inbox only, until an accounts email route exists.
