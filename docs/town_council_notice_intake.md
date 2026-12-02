# Town Council notice intake: email to Google Drive

Export: [`n8n-workflows/town_council_notice_intake.workflow.json`](../n8n-workflows/town_council_notice_intake.workflow.json), live name `Town Council Notices - Email To Drive`.

This repository copy is inactive. It is not imported, activated or run anywhere. Each live step below needs the owner's own OK.

## What it does

Once a month the Town Council emails a Service and Conservancy Charges (S&CC) tax invoice as an attached PDF. The PDF is password-protected by the Town Council; the password rule comes in a second email a minute later. The workflow files the attached PDF, exactly as received, in a Google Drive folder. Anything it cannot prove gets a short note in a review folder for a person.

- **When it runs:** the Gmail Trigger checks the intake mailbox every minute for the subject `Monthly E Notice from Tanjong Pagar Town Council` with an attached file. It only sees mail that arrives after activation; older notices are not back-filled. Mail in Spam or Trash is not seen.
- **What it reads:** the whole email (headers to prove the sender, the text only to read the month) and the one attached PDF.
- **What it changes:** it creates one file per notice in Google Drive. It never changes, labels, moves or deletes email, and never edits or deletes Drive files. It sends no email except an error alert to the operations inbox.
- **Password:** none. The PDF stays password-protected; no password, reference number or rule is stored or used. Accounts staff open it with the rule from the Town Council's second email.
- **No AI:** every decision is fixed code in the workflow.

## How each email is decided

| Email | Result |
| --- | --- |
| From the Town Council address in settings, Gmail shows `dmarc=pass` for its domain, one attached PDF of 1 KB to 5 MB | Filed in the notice folder as `NOV 2026 - Town Council - S&CC Tax Invoice - <original file name>.pdf` |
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
| `step_failed` | Any other step stopped on an unexpected error. |

The alert goes to the operations inbox only. Review notes are business outcomes, not errors, so they send no email.

Some failures never start a run, so they cannot send `TC-NOTICE`: the Gmail Trigger cannot poll (for example the Gmail credential stopped refreshing), the alert itself cannot be sent, or the workflow was switched off. The daily health check covers these once live step A-L5 binds it: its `WATCH` entry `REPLACE_WITH_TC_NOTICE_WORKFLOW_ID` (label `Town Council notices`, `errors: true`) counts this workflow's failed executions of the last 24 hours (WARN) and reports it inactive or missing (FAIL) the next morning. See [daily_health_check.md](daily_health_check.md).

### Recovery

The Gmail Trigger does not offer an email again after a failed run, and a failure on one email also stops the rest of that minute's emails.

1. Open the failed execution in n8n and read the error on the red node. Each message starts with its code (for example `TC_DRIVE_SEARCH_FAILED:`) and says what to check.
2. Fix the cause (for example reconnect the Google credential, or fill in Intake Settings).
3. File the notice by hand: find the email in Gmail, save its PDF in the notice folder as `<MON YYYY> - Town Council - S&CC Tax Invoice - <original file name>.pdf`. If the read-back failed, first check the folder for a half-stored copy.
4. Delete the failed execution once the email is handled: it holds that email's content.

## Settings (in the local import copy only, never committed)

| Setting | Node | What to put |
| --- | --- | --- |
| `tc_sender` | Intake Settings | The Town Council's sending address, one address. Placeholder `REPLACE_WITH_TC_SENDER`. |
| `forwarder_addresses` | Intake Settings | Internal addresses allowed to forward a notice, separated by `;`, commas or new lines. Placeholder `REPLACE_WITH_FORWARDER_ADDRESSES`; left as the placeholder, every forward goes to review. |
| `notice_folder_id` | Intake Settings | Drive folder for filed notices. Placeholder `REPLACE_WITH_TC_FOLDER_ID`. |
| `review_folder_id` | Intake Settings | A different Drive folder for review notes. Placeholder `REPLACE_WITH_TC_REVIEW_FOLDER_ID`. |
| Workflow | Send Failure Alert | The n8n id of `XB Ops Alert Email`. Placeholder `REPLACE_WITH_OPS_ALERT_EMAIL_WORKFLOW_ID`. |

The run refuses to start (alert code `settings`) while `tc_sender`, `notice_folder_id` or `review_folder_id` is a placeholder, or when the two folders are the same. Every Drive call uses `supportsAllDrives=false`, so both folders must be in **My Drive** (a folder shared from another person's My Drive is fine), and the Google account behind the n8n Drive credential must be able to add files to them. Default folders: a `Town Council` subfolder of the utilities folder where the EnergyGrid bills are filed, and a `Needs review` subfolder inside it.

Credentials, bound in n8n only: Gmail OAuth2 (the intake mailbox) on `Watch Mailbox For Town Council Notices`, `Fetch Full Email` and `Fetch Notice Attachment`; Google Drive OAuth2 on `Look For Existing Copy In Drive`, `Start Drive Upload`, `Upload File Bytes` and `Read Back Stored File`.

## Live steps

Each step is its own owner OK, in this order. The words in quotes are what the owner says.

1. **A-H0 (a person, no agent):** someone with access to the info@ mailbox sets an automatic forward of mail from the Town Council sender to the intake mailbox, keeping a copy in info@. The owner says "TC forward set".
2. **A-L1 "OK import Town Council intake inactive":** import this export into n8n, inactive, MCP access off.
3. **A-L2 "OK bind Town Council intake":** create the `Town Council` and `Needs review` folders if missing, bind the Gmail and Drive credentials, fill Intake Settings and the Send Failure Alert workflow id in the import copy only, and check that the Drive credential can add files to both folders. Still inactive.
4. **A-L3 "OK re-import XB Ops Alert Email with TC-NOTICE":** back up the live `XB Ops Alert Email`, re-import it from this repository so it accepts `TC-NOTICE`, keep its bindings and published state.
5. **A-L4 "OK activate Town Council intake":** activate. The first real run is the next notice (around the 10th of the month). Pass: one file with the right name, folder, description and properties, and no alert.
6. **A-L5 "OK bind Town Council intake in daily health":** after A-L4, back up the live `XB Daily Health`, update it from the merged export (keeping every private value) if it does not yet have the `Town Council notices` entry, and set `REPLACE_WITH_TC_NOTICE_WORKFLOW_ID` to this workflow's id. Publish and read back. From the next morning an inactive or missing intake is a FAIL and its failed runs are a WARN.

## Acceptance checks still to do with real mail

These cannot be proven offline:

- The automatically forwarded notice reaches the intake mailbox with `dmarc=pass` for the Town Council's domain in Gmail's top `Authentication-Results`. If not, every notice lands in review with "Gmail could not confirm it really came from the Town Council"; then list info@ as a forwarder (if the forward arrives from info@) or fix the forward.
- The attachment is `application/pdf` and the email text holds "Tax Invoice for the month of <Mon YYYY>".
- Drive returns `sha256Checksum` and `description` on read-back.
- n8n behaves as the workflow assumes: `$('Node').first()` returns the current loop iteration's data, the Crypto node passes the PDF through, and a Code node's error output carries the thrown message as `error`.

## Not covered

- Back-filling notices that arrived before activation.
- Opening or decrypting the PDF, or reading any amount from it.
- Reminding anyone when a month's notice is missing (a later check, once an accounts email route exists).
