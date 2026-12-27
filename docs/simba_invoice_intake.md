# SIMBA invoice intake: email to Google Drive

Tracking: #244 (child of #117). Exports: [`n8n-workflows/simba_invoice_intake.workflow.json`](../n8n-workflows/simba_invoice_intake.workflow.json) (live name `SIMBA Invoices - Email To Drive`) and its error workflow [`n8n-workflows/simba_invoice_intake_error_alert.workflow.json`](../n8n-workflows/simba_invoice_intake_error_alert.workflow.json) (live name `SIMBA Invoices - Error Alert`).

These repository copies are inactive and hold no login or private value. **Status (25 Dec 2026):** built, off. Since 25 Dec 2026 n8n holds the version of commit 40112ae (year folders, oldest first, one stopped email does not stop the others, a stored copy is checked before it counts), switched off; a trial with test copies of that version passed the same day. This repository copy is newer (another email about a filed bill is archived only when its PDF is the same, a folder alert names the whole path and keeps the folder name on a line of its own, each new email that stops gets its own alert): the [live update](#live-update-to-this-version) brings the workflow and its error alert to it, together. n8n's copy has its logins and settings except the parent folder and year path, and refuses to run until those two are filled. The older pair (with Telegram alerts) is still in n8n, off; the live steps remove it. Import, credential binding, folder, account and alert setup, and activation each need the owner's separate approval ([Live steps](#live-steps-replace-the-old-simba-pair-s9-s10)).

## What it does

SIMBA sends each invoice as an email with a link, not an attachment. The workflow watches the intake mailbox, reads each SIMBA invoice email (oldest first), downloads the invoice PDF, checks the PDF is our bill, and stores it in Google Drive, in the folder of the bill's own year, with Broadband or Mobile in the name. Anything it cannot prove goes to a review folder for a person, with a review alert email. After the file is stored, the email gets Gmail labels saying what happened, and a filed email is archived.

- **When it runs:** the Gmail Trigger checks the mailbox every minute. It only sees mail that arrives after activation; older invoices are not back-filled. Mail in Spam or Trash, and mail the intake mailbox sent itself, is not seen. Separately, a daily run at 08:00 SGT checks the mailbox (see "Failures") and takes up bills that wait for their year folder (see [Year folders](#year-folders)).
- **What it reads:** emails from `bills@my.simba.sg`, or with "SIMBA Invoice" in the subject (this also catches forwarded copies), and the text of the downloaded invoice PDF. <!-- personal-data-guard: allow SIMBA's published billing sender address, not a person -->
- **What it changes:** it creates one file per invoice in Google Drive; adds Gmail labels to that email by name (`Automation/SIMBA`, plus `Automation/Needs review` when a person must check it), creating a label that does not exist yet; archives a filed email (removes only the `INBOX` label); sends one alert email through the shared `XB Ops Alert Email` (system `SIMBA-INV`) for anything needing review, waiting for its year folder, or failing; and, while `trial_copy` is on, sends one trial copy (`INTAKE_TRIAL`) to the operations inbox through `XB Accounts Notice Email`. It never sends email to anyone else, never deletes, trashes or marks email read, never removes any other label except its own waiting label, never archives a review email, and never edits or deletes Drive files.
- **No AI:** every decision is fixed code in the workflow. No language model reads the email or the PDF, so hidden instructions in an email, link or PDF ("prompt injection") have nothing to act on; they are just text that fails or passes fixed checks.

## How each email is decided

| Email | Result | Gmail labels (archive) | Alert email |
| --- | --- | --- | --- |
| Genuine SIMBA email, subject containing "SIMBA Invoice", addressed `To` the intake mailbox, with one invoice number, one "Issued On" date and one PDF link; the PDF shows that invoice number and exactly one of our account numbers | PDF filed in the folder of the bill's year as `Oct 2026 - SIMBA Broadband Invoice S0000000000.pdf` (or `Mobile`) | `Automation/SIMBA` (archived) | none |
| Same as the first row, but the folder of the bill's year is not ready | Nothing stored; tried again every morning | `Automation/SIMBA/Waiting for year folder` only (stays in the inbox) | waiting alert |
| Same as the first row, but the PDF does not show the invoice number, shows none of our account numbers, shows both a broadband and a mobile one, or its text cannot be read | PDF filed in the review folder | `Automation/SIMBA` + `Automation/Needs review` (stays in the inbox) | review alert |
| Genuine SIMBA email addressed to someone else, or with several `To` lines or more than one `Cc` line | Review folder (it may be someone else's bill) | `Automation/SIMBA` + `Automation/Needs review` (stays in the inbox) | review alert |
| Genuine SIMBA email whose subject does not say "SIMBA Invoice" | Review folder | `Automation/SIMBA` + `Automation/Needs review` (stays in the inbox) | review alert |
| Says it is from SIMBA but Gmail cannot prove it | Review folder (it may be fake) | `Automation/SIMBA` + `Automation/Needs review` (stays in the inbox) | review alert |
| A forwarded copy (Apple Mail "Fwd:" or Outlook "FW:") | Review folder | `Automation/SIMBA` + `Automation/Needs review` (stays in the inbox) | review alert |
| Missing or repeated invoice number, date or PDF link, or an attached file | Review folder | `Automation/SIMBA` + `Automation/Needs review` (stays in the inbox) | review alert |
| PDF cannot be downloaded, is not a real PDF, is over 10 MB, or carries active content | Review folder, as a text note (the PDF is not stored) | `Automation/SIMBA` + `Automation/Needs review` (stays in the inbox) | review alert |
| Invoice already filed from this same email, or from another one with the very same PDF, and this is SIMBA's own email or a forwarded copy of it | Nothing new stored | `Automation/SIMBA` (archived) | none |
| Invoice already filed from another email, and this one cannot be filed by itself (a forward, or something is missing): its PDF is a different one, could not be downloaded or checked, or a file other than a picture is attached | PDF or note in the review folder, unless it is there already | `Automation/SIMBA` + `Automation/Needs review` (stays in the inbox) | review alert |
| Invoice already filed with the same PDF, but this email only claims to be from SIMBA; or a review copy is already stored | Nothing new stored | `Automation/SIMBA` + `Automation/Needs review` (stays in the inbox) | review alert |
| A GitHub notification that quotes a SIMBA bill (one `From` address at `github.com`) | Ignored | none | none |
| A colleague's reply that only quotes a SIMBA bill: one `From` address in the same domain as an `intake_recipients` address, subject starting `Re:`, no attached file except pictures (a signature logo) | Ignored. **To hand over a bill, forward it; a reply is ignored** | none | none |
| Not a SIMBA invoice | Ignored | none | none |

Review items go to the **review folder**, a subfolder of the parent folder (`bills_parent_folder_id`) named by `review_folder_name` (default `SIMBA Needs Review`). The workflow finds it by a private Drive app property it set itself (`simbaReviewFolder=1`), so a same-named folder made by someone else is never used. If there is none (for example because it was deleted after the last review), the next review item creates it; if there are several, the oldest is used. A failed search or create stops that email and ends in a failure alert. Filed invoices never touch it. Review items are named `Needs review - ... .pdf` when a safe PDF was downloaded, or `Needs review - ... .txt` for a note. The note says why the email was not filed and how to find it in Gmail. It never copies the PDF link, the amount, an account number or the email body.

The month in the name and the year folder come from the email's `Issued On: DD-Mon-YYYY` line, not from the send time. The invoice amount is never read or used.

**The first real bill may land in review.** One real SIMBA PDF, a broadband bill, passed the PDF checks below (trial of 25 Dec 2026); a mobile bill has not been seen, so the checks are deliberately small. If the first bill goes to review with a `PDF_...` reason, compare its text with the rules and adjust the account numbers in n8n, or the rules in this repository.

### Proving the email is from SIMBA

Only Gmail's own top `Authentication-Results` header (from `mx.google.com`) counts; anything lower down could have been written by the sender. It must show both:

- SIMBA's domain passing: exactly one DMARC result, and it is `dmarc=pass header.from=my.simba.sg` (a failing result is never outvoted); and
- delivery through Amazon SES: a passing DKIM signature by `amazonses.com`, or SPF passing for an `amazonses.com` sender.

The `From` header must be exactly `bills@my.simba.sg`, and there must be exactly one `Subject` header containing "SIMBA Invoice" (any case). Manual forwards hide SIMBA's own checks, so they always go to review. Gmail's own server-side forwarding keeps SIMBA's DKIM signature and can pass. <!-- personal-data-guard: allow SIMBA's published billing sender address, not a person -->

### Recipient check

A genuine SIMBA bill is filed only when SIMBA addressed it to us. The `intake_recipients` setting in **Intake Settings** lists the address or addresses SIMBA sends our bills to, separated by new lines, commas or semicolons. Normally that is just the intake mailbox. Plus-addresses are not matched automatically; list each exact address.

The check reads only the `To` header of a genuine SIMBA email. The email must have exactly one `To` line, containing a listed address, and at most one `Cc` line. Only the mailbox address counts, never a display name: in `"intake@example.com" <someone@example.com>` the address is `someone@example.com`. `Cc`, `Delivered-To` and `X-Original-To` are never used, because anyone who receives a genuine SIMBA bill could resend it to the intake mailbox with one of those headers added. SIMBA's DKIM signature normally covers `To`.

If SIMBA mail reaches the intake mailbox by Gmail server-side auto-forwarding from another mailbox (a forwarding filter in that mailbox, not a manual forward), `To` still shows the address SIMBA billed; list it in `intake_recipients` too (in n8n only, never in this repository). Gmail's server-side forward keeps the message and SIMBA's DKIM signatures intact, so DMARC still passes on SIMBA's own signature even though SPF no longer matches Amazon SES; the From and Subject are unchanged, so it is checked like a direct email. This holds only if SIMBA signs with its own domain; if the first forwarded bill shows `dmarc=fail`, point the workflow's Gmail credential at the billed mailbox instead. An entry that is not an email address stops the run until the setting is fixed.

### PDF content check: our account, broadband or mobile

After a safe PDF is downloaded, n8n's built-in **Extract From File** node (PDF to text) reads its text, and **Check Invoice PDF** applies plain text matching. There is no AI and no paid service. The PDF is never opened in a viewer or run.

- `broadband_account_numbers` and `mobile_account_numbers` in **Intake Settings** list our SIMBA account numbers as printed on the bill (more than one allowed, separated by new lines, commas or semicolons). They live only in n8n, never in this repository. Spaces and dashes are ignored on both sides, so `MB-000 000` matches `MB000000`. Each entry must be 5 to 30 letters or digits, and no number may be in both lists.
- The PDF must show the email's invoice number, and exactly one of our account numbers. A longer number that merely contains ours does not count.
- The matched account gives the bill type, which goes in the file name and in the Drive property `simbaBillType`.
- Anything else goes to review with the PDF and a reason: `PDF_INVOICE_NUMBER_MISMATCH`, `PDF_ACCOUNT_NOT_OURS` (another customer's bill sent to us), `PDF_ACCOUNT_UNCLEAR` (both types) or `PDF_TEXT_UNREADABLE` (for example a scanned image, or an extraction error).

### The PDF link, and malicious content

The invoice link goes through Amazon SES click tracking (`*.awstrack.me`). The real PDF address is written, URL-encoded, inside the tracking link. The workflow reads it out of the link and downloads from `https://billing-invoice-pdf.amdocs-dbs.com/.../pdf` directly, so the tracker is never called and no "click" is recorded.

- **Host allowlist:** only that exact host over HTTPS on the default port, with a path ending in `/pdf`, is accepted. n8n's Code steps have no web address reader (`URL`), so the link is taken apart with plain text matching; one with a login name, another port, a space, a backslash, a broken `%` code or a `.` or `..` step is refused. Any other link is ignored and the email goes to review with `NO_PDF_LINK`. Redirects are never followed, so a redirect to any other host (or the same host) fails the download and goes to review.
- **Size and type:** the download must start with `%PDF-` and be at most 10 MB. The size is checked after the download (n8n's HTTP node has no download limit), so a larger file is held in memory briefly and then refused; only the allowlisted host is ever fetched.
- **Active content:** a PDF containing `/JavaScript`, `/JS`, `/Launch`, `/EmbeddedFile(s)`, `/AA` (automatic actions), `/XFA`, `/RichMedia`, `/GoToR`, `/GoToE`, `/SubmitForm`, `/ImportData` or an `/OpenAction` that is not just a page view (`/OpenAction [ ... ]`) is refused. Names hidden with `#xx` escapes are decoded first. Stream data (`stream ... endstream`) is skipped, because page content or image bytes can look like a key by chance. A refused PDF is not stored, not read and not opened; the invoice goes to review as a note (`PDF_ACTIVE_CONTENT`) with an alert. Limits: the scan does not look inside any object stream (`/ObjStm`), compressed or not, and fake `stream` / `endstream` markers placed inside comments or strings can hide keys from it. The scan is a tripwire for unexpected content from SIMBA's own bill host, not a defence against a file crafted to evade it; a parser-based PDF sanitiser is `POST_SHIP`, and only worth adding if the PDF source becomes less trusted. The PDF is still never executed; n8n only extracts its text. **Minimum n8n version: 1.98.0**, the first release whose PDF library (pdf.js 5.3.31) includes the fix for CVE-2024-4367; older n8n bundles pdf.js 2.16.105. Keep n8n updated for later PDF library fixes.
- **Prompt injection:** nothing in the email, link or PDF is given to an AI model, so hidden text cannot instruct anything.

The PDF address of a real bill worked without a SIMBA login (trials of 24 and 25 Dec 2026). For how long it works is **not known**. Once it stops, the invoice lands in review as a note and a person downloads the PDF from SIMBA.

### Duplicates

Each stored file carries Drive properties: `simbaIntakeKey` (the invoice number, or `gmail-<message id>` when there is none), `simbaStatus` (`FILED` or `REVIEW`), `simbaGmailId`, `simbaBillType` (`BROADBAND` or `MOBILE`, when the PDF check passed) and, for PDFs, `simbaSha256`. Before storing, the workflow searches Drive for the same key:

- an email whose invoice was filed from that same email is never filed twice;
- SIMBA can send a bill again with the same invoice number. When the filed copy came from another email, the new email's PDF is downloaded and checked too: the same PDF is not filed again, and a different one (a corrected bill) is filed next to the first with ` (2)`, ` (3)` ... in the name. If that PDF cannot be downloaded or checked, nothing is stored and the review alert says so. No email is sent about a corrected bill that was filed.
- an email that cannot be filed by itself (a **forward**, or SIMBA's own email with something missing) about an invoice filed from another email is compared too. Only the very same PDF is archived as a copy. Anything else goes to review with an alert, never into the archive without a word:
  - `PDF_DIFFERS_FROM_FILED`: its PDF is not the filed one, so it may be a corrected bill. The PDF is kept in the review folder, also when an older review copy of that invoice is there (then with ` (2)` in the name), because its link may stop working;
  - `PDF_NOT_COMPARED`: there is no PDF to compare (no link, or the download or its check failed), or a file other than a picture is attached. The workflow never opens an attached file, so a person compares it with the filed bill. Anything in the email that is not text, a container or a picture counts as an attached file, also without a name, and so does a part nested too deep to read;
- a stored PDF counts only when Google's checksum of the file equals the fingerprint kept with it. So a copy that Google stored but the workflow could not check (the run stopped after the upload) is checked by the next run: a sound copy counts, and next to any other one the bill is stored again, under the same name. A person then puts the bad copy in the bin (see [When an email could not be handled](#when-an-email-could-not-be-handled));
- the same review copy is never stored twice, so a thread that keeps forwarding one invoice that is not filed produces one review item. If the review folder is deleted by the Google account behind the n8n Drive credential (which owns the review copies), they go to the trash and this check ignores them, so a later email for an invoice that was only reviewed can produce a new review item. Deleted by anyone else, the copies are only removed from view, not trashed, so they still count and no second review copy is stored;
- a genuine SIMBA email still gets filed when only a review copy of that invoice exists. Delete the review copy by hand. If that filing then falls back to review (for example the PDF download fails), no second review copy is stored.

An email whose invoice is already in Drive is still labelled: `Automation/SIMBA` (and archived) when the invoice is filed and the email is SIMBA's own (or a forward of it), otherwise `Automation/SIMBA` and `Automation/Needs review`, as above. Adding a label the email already has, or archiving an archived email, changes nothing.

Emails are handled one at a time, so two emails for the same invoice in the same poll should not both be stored. That relies on Drive's property search seeing a file straight after its upload, and on poll runs not overlapping; both are acceptance checks below. If either fails, the same invoice can be filed twice, which a person then removes by hand.

### Checking what was stored

After each upload the workflow reads the file back from Drive and checks its name, folder, size, properties and, for PDFs, Google's SHA-256 checksum against the downloaded bytes. Only then does the Gmail step start (see [Gmail labels and archive](#gmail-labels-and-archive)).

## Year folders

Each bill goes into the folder of its **own** year. The year comes from the "Issued On" date in the email, never from the day the email arrives: a December bill that comes in January goes into December's year.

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
2. the email gets the label `Automation/SIMBA/Waiting for year folder` and nothing else. It stays in the inbox, and no trial copy is sent;
3. one `WARN` alert says what to do. Its key is `year_folder_<year>_<cause>`, so several bills waiting for one folder give one email.

| Cause | What a person does |
| --- | --- |
| `folder_missing` | The alert names the whole path, for example `2027/Bills`. Create every folder of it that is not there yet, inside the parent folder, in one go. |
| `folder_twice` | Keep one folder and rename the other. |
| `folder_read_only` | Give the workflow's Google account Editor access to the folder. |
| `parent_not_open` | Share the parent folder with that account as Editor, or correct `bills_parent_folder_id`. |

Every morning at 08:00 SGT the workflow takes the emails with that label (at most 100) through the same steps again. A filed bill gets its normal labels, is archived and loses the waiting label. While the folder is still not ready, one alert comes each morning. SIMBA's PDF link may stop working while a bill waits (how long it lasts is not known). The bill then goes to review as a note, with a review alert, and a person downloads the PDF from SIMBA.

- **Oldest first:** the emails of one look, waiting or new, are handled in the order they arrived.
- **One that cannot be handled does not stop the others.** It keeps the waiting label and is tried again the next morning. So does an email that was filed but did not get its labels or its archive step: the next morning puts that right and stores nothing twice.
- **Hand an email in again:** put the label `Automation/SIMBA/Waiting for year folder` on it in Gmail. The next morning the workflow handles it like a new one; a bill already in Drive is not stored twice.
- **Filed a waiting bill by hand?** Take the label `Automation/SIMBA/Waiting for year folder` off its email. The workflow does not know a file that a person saved, so with the label on it files a second copy once the folder is ready.
- **A Google fault is not a missing folder.** If Drive does not answer or gives an incomplete list, that email stops and the run ends in the failure alert, as for any other Drive step. The same happens when the email could not be labelled as waiting or the alert was not sent.
- **Already filed** still works across years and folders: the duplicate check looks for the bill's own mark in the whole Drive, not in one folder. A bill filed before this change counts too.

### Every January

A person creates the new year's folder (and any folder inside it that `year_folder_path` names) in the parent folder. Nothing in n8n changes. If it is forgotten, the first bill of the new year waits and an alert says so.

### Live update to this version

Its own live step, with the owner's OK, while the workflow is switched off. `SIMBA Invoices - Error Alert` is updated in the same step: it reads the messages this version writes (an older one still alerts, but names no emails). Folder ids and names go in the private report only.

1. **Look first:** in Drive, note the parent folder, the exact name of each level down to this year's folder, and that the n8n Drive account has Editor access to the parent. If it does not, the folder's owner shares it first.
2. **Back up** the live `SIMBA Invoices - Email To Drive` and `SIMBA Invoices - Error Alert` (n8n's local API) and note each sha256.
3. **Drift check:** compare each backup with the export it was last updated from (commit 40112ae since 25 Dec 2026). Only the settings, credentials, sub-workflow ids and error workflow may differ. Anything else: stop and report.
4. **Update** both from the merged exports, still inactive. Carry over every setting that still exists, the credentials and the sub-workflow ids, and fill `bills_parent_folder_id` and `year_folder_path`. The version n8n holds already has the bindings below, and the newer rules need none. Only an older copy needs them bound now:
   - Gmail credential: `Make Waiting Label`, `Read Labels For Waiting Bill`, `Put On Waiting Label`, `List Labels For Daily Look`, `List Waiting Emails`, `Take Off Waiting Label`.
   - Drive credential: `Open Parent Folder`, `Look For Year Folder`.
   - The `XB Ops Alert Email` id: `Send Waiting Alert`.
5. **Read back:** the difference from the export is those settings, credentials and ids only, and both workflows are still inactive. In the code of **Build Waiting Alert**, the line after "What to do" is an empty one (`''`).
6. **Trial** with [test copies](#trial-with-test-copies). A SIMBA bill forwarded by hand always goes to review, so this trial shows only that: the PDF itself, named `Needs review - ... .pdf`, in the review folder made inside the test parent folder, one review alert and one trial copy email. Only when the PDF can no longer be downloaded is it a note (`.txt`) instead. The trial copy of an email that had one in the last 30 days is held as a duplicate, which is right (for the test email of 24 Dec 2026: until about 23 January 2027). This trial passed on 25 Dec 2026 for the version of commit 40112ae. The year folder steps are the same in both intakes, and the [Town Council trial](town_council_notice_intake.md#live-update-to-this-version) proves them. The first bill sent straight to the intake mailbox proves SIMBA's own filing.
7. **Put back:** restore both backups from step 2 and read them back. Files already stored stay where they are. File by hand any bill that still waits, and take the waiting label off its email.

## Gmail labels and archive

- **Labels by name.** `source_label_name` (default `Automation/SIMBA`) and `review_label_name` (default `Automation/Needs review`) in **Intake Settings** hold label **names**, never ids. For each email the workflow lists the mailbox's labels (`List Gmail Labels`), matches the names exactly, ignoring case as Gmail does, and creates any that are missing (`Create Gmail Label`, shown in the label list). A recreated label is simply found again; there are no ids to copy. Two labels matching one name, a name that is a Gmail system label, a list that fails or a create that fails stop the Gmail step for that email (see "After filing failed").
- **Which labels.** Every SIMBA invoice email the workflow acts on gets `Automation/SIMBA`. A review outcome also gets `Automation/Needs review`.
- **Archive rule.** Only a **filed** email is archived, and only after its labels are on: `Archive SIMBA Email` removes the `INBOX` label from that one message. A review email is never archived: it stays in the inbox with `Automation/Needs review` because a person must act. The workflow never marks email read, never deletes or trashes it and never removes any other label, except its own waiting label once a bill no longer waits.
- **Checked.** Gmail's answer to each change is checked: every label is on the message and, for a filed email, `INBOX` is gone.
- **Never undoes filing.** A label or archive failure leaves the file in Drive. The email stays in the inbox (a label failure skips the archive), the rest of the batch carries on, and the run fails at the end (see "After filing failed").
- **Gmail permission.** The Gmail credential needs `gmail.modify` (read, add labels, archive) and `gmail.labels` (list and create labels). n8n's built-in Gmail OAuth2 credential asks for both at sign-in; check the Google consent screen lists them.

### Needs review

A review alert email (`[XB alert] SIMBA-INV WARN needs_review`) means a person must look at one SIMBA bill. It lists the reason codes, the last 3 characters of the invoice number and of the Gmail message id, the month, and whether a review copy is in Drive. Open the review folder in Drive and the `Automation/Needs review` label in Gmail, decide, file the bill by hand if it is ours (with `PDF_DIFFERS_FROM_FILED` or `PDF_NOT_COMPARED`: compare it with the filed bill first, and file it only when it is a corrected one), then remove the `Automation/Needs review` label and archive the email. Repeats of the same email within 60 minutes are folded by `XB Ops Alert Email`.

## Alerts and the trial copy

- **Review alert** (from the main workflow, `Send Review Alert`): every email that gets `Automation/Needs review` sends one `WARN` alert through `XB Ops Alert Email` (system `SIMBA-INV`, key `needs_review_<last 3 of the Gmail id>`). It never includes an address, link, amount, account number, full invoice number or email text.
- **Waiting alert** (`Send Waiting Alert`): a bill whose year folder is not ready sends one `WARN` alert, key `year_folder_<year>_<cause>` (see [Year folders](#year-folders)).
- **Failure alert** (from `SIMBA Invoices - Error Alert`): when the main workflow fails on its own, n8n runs the error workflow, which sends one `ERROR` alert through `XB Ops Alert Email` (system `SIMBA-INV`): the workflow name, the step it stopped at, the execution number and link, and the time. The error message is left out because it can quote data; open the execution in n8n to read it. The exceptions are the fixed codes that `Report Failures` writes after the last email (`SIMBA_EMAILS_STOPPED`, `SIMBA_AFTER_FILING_FAILED`, `SIMBA_WAITING_LABEL_STAYED`): their counts, step names and Gmail id endings are copied when they match a strict pattern, so the alert names each email that was not handled and the step it stopped at. `XB Ops Alert Email` holds back a repeat of the same key for 60 minutes, so the key ends in the id endings of the new emails: two new bills that fail for the same cause within the hour give two alerts. An alert that names no email ends in the execution number instead. Emails of the morning look share one key, because they are tried again by themselves. The cap of 10 alert emails an hour for this system still holds. If the alert email is not sent, the error workflow fails too, so it stays visible in n8n. **The error workflow must be published (active):** n8n runs only the published version of an error workflow, and an unpublished one sends nothing. It does not run for manual editor runs.
- The error workflow must be selected in the main workflow's **Settings > Error workflow**, in the n8n editor's settings panel, after the error workflow is published (n8n may refuse to select an unpublished one). Its n8n ID only exists after import, so it is set in n8n, never in this repository.
- **Why `SIMBA-INV` and not `SIMBA`:** `XB Ops Alert Email` refuses any email that names another system, and the daily health email names the job "SIMBA intake". A system called plain `SIMBA` would make it refuse that health email.
- **Trial copy** (owner, 8 Dec 2026): while `trial_copy` is `true` (the import value), every SIMBA invoice email the workflow acts on (filed or review, new file or already in Drive) sends one `INTAKE_TRIAL` notice through `XB Accounts Notice Email`, which always sends that kind to its test recipient, the operations inbox, never to staff. Contract (`Build Trial Copy`, shape fixed by `XB Accounts Notice Email`, which rejects anything else and sends nothing): `kind` `INTAKE_TRIAL`; `ref` `trial:simba-<full Gmail message id>` (one copy per email: the notice's duplicate check holds a repeat as `NOTICE_DUPLICATE`, which counts as done); `short` `SIMBA <FILED|REVIEW> <MON YYYY>` (for example `SIMBA FILED NOV 2026`) or `SIMBA <FILED|REVIEW> month unknown`; exactly six `lines`: `Source: SIMBA`, `Result: <FILED|REVIEW>`, `Month: <MON YYYY|unknown>`, `Invoice number: ...<last 1-3 letters or digits>` (or `none`), `Drive file: https://drive.google.com/file/d/<id>/view` for a new file (or `none` when nothing new was stored), `Gmail message: ...<last 3 of the id>`. No amounts, addresses or email text; the Gmail state is not in the copy (a label or archive failure fails the run instead). Ignored emails send nothing. To stop the copies, set `trial_copy` to `false` in **Intake Settings** (a settings-only live edit, owner phrase "OK stop intake trial copies").
- The `INTAKE_TRIAL` kind is added to `XB Accounts Notice Email` by the Town Council and consignment lane; until it is live there, each trial copy is refused (`NOTICE_KIND`) and the run fails at the end. So the SIMBA intake goes live only after that update ([Live steps](#live-steps-replace-the-old-simba-pair-s9-s10)).

## Failures

An email that cannot be handled (`Fetch Full Email` refused, Drive unavailable, duplicate check incomplete, upload not confirmed, read-back mismatch, a wrong setting) stops there, is noted, and the next email is handled. After the last one **Report Failures** fails the run, and the error workflow sends one failure alert that names each stopped email. **A step n8n could not run** (its task runner is busy, too slow or out of memory) does not show as an error: n8n hands that step's input on to the next one. So each step acts only on a result it was really given, and an email that comes back without one is named as stopped `at an unknown step`. If the runner stays down, the steps that build the alerts cannot run either: then only the failed execution shows it. A step that serves the whole run stops it at once: `Check Mailbox Access`, the three steps that look for waiting emails, `Oldest Email First`, `Find Emails No Longer Waiting`, and the steps that note or report a failure (`Note Stopped Email`, `Note Label Failure`, `Note Archive Failure`, `Report Failures`). That alert cannot name the emails, so its key ends in the execution number: two such runs within the hour give two alerts. Open each execution to see its emails. The workflow keeps failed executions (`saveDataErrorExecution: all`) so the failure is visible in n8n's Executions list; successful runs keep no email data. A kept failed execution contains that email's content, including the PDF link and, if the PDF was downloaded, the PDF itself (even one refused for active content); it stays in the owner's n8n only; delete it once the email is handled.

**Gmail Trigger poll failures are different.** A failed Gmail Trigger poll creates no execution and no alert: n8n catches the error and only writes it to the n8n server log. So an expired or revoked Gmail credential, or lost mailbox access, would silently stop all filing. The **Daily mailbox check** closes that gap: every day at 08:00 SGT, `Check Mailbox Access` reads the mailbox's message count with the same Gmail credential as the trigger (no email is opened). It has no error output, so if the read fails the run fails and the error workflow sends the failure alert email. A Gmail credential problem is therefore found within a day. If that alert arrives, reconnect the Gmail credential, then search Gmail for SIMBA bills since the last filed one and file any that were missed by hand.

### After filing failed

A **label**, **archive**, **review alert** or **trial copy** failure never stops or undoes filing. The Gmail reads and changes retry three times; if one still fails, the email is noted, the rest of the batch carries on, and at the end **Report Failures** fails the run with `SIMBA_AFTER_FILING_FAILED`, the count of each kind of failure and the last 3 characters of each Gmail message id. The error workflow then sends one alert for that run (`[XB alert] SIMBA-INV ERROR after_filing_failed`). What to do:

1. Open the failed execution in n8n (failed runs are kept); `Email Done` on each email shows a fixed code (`mailbox_code`, `alert_code`, `trial_code`).
2. Label failure (`label_list_failed`, `label_name_unclear`, `label_name_is_system`, `label_create_failed`, `label_add_failed`, `label_not_confirmed`): check the Gmail credential and the two label names, then add the labels by hand. Archive failure: archive the filed email by hand. When the email came from the morning look, do neither: it keeps its waiting label, and the next morning labels and archives it by itself (the alert says so). Review alert failure: check `XB Ops Alert Email` is published and its id is on `Send Review Alert`, then read the review folder. Trial copy failure: check `XB Accounts Notice Email` accepts `INTAKE_TRIAL` and its id is on `Send Trial Copy`, or set `trial_copy` to `false`.

### When an email could not be handled

The alert (`[XB alert] SIMBA-INV ERROR run_stopped`) names each email by the last 3 characters of its Gmail id, with the step it stopped at. The other emails of that run were handled.

1. Open the failed execution in n8n, click the step the alert names and read the message on its **Error** output. It says what to check. A failure of `Check Mailbox Access` is red itself and means the Gmail credential needs reconnecting (see above).
2. Fix the cause (for example reconnect the Google credential).
3. **An email of the morning look** needs nothing more: it keeps its waiting label and is tried again the next morning. **A new email** is not offered again by the Gmail Trigger: put the label `Automation/SIMBA/Waiting for year folder` on it in Gmail, and the next morning's run handles it. Or handle it by hand: download the invoice PDF from SIMBA, save it in the folder of the bill's year with the naming above, add the labels (archive it if filed), and take the waiting label off if it is there. If it stopped after the upload (`Upload File Bytes`, `Read Back Stored File` or `Verify Stored File`), a copy may be in the folder already. The next run checks it: a sound copy counts as filed, and next to a bad one it stores the bill again. **To remove a half-stored copy, put it in the bin with the Google account of the workflow.** Taking it out of the folder with another account is not enough: Drive then still holds the file, and a sound copy still counts as filed.

An alert `waiting_label_stayed` needs nothing: every email was handled, and the next morning takes the label off.

## Setup (owner, each step separately approved)

1. Get SIMBA's bills (broadband and mobile) into the intake mailbox without a manual forward: either change the bill email in SIMBA My Account to the intake mailbox, or to another of our mailboxes that forwards them with a Gmail forwarding filter (server-side, so SIMBA's signature stays intact; the Workspace admin must allow automatic forwarding). List the billed address in `intake_recipients`. Until then, manual forwards all go to review.
2. Folders: set `bills_parent_folder_id` and `year_folder_path` as in [Year folders](#year-folders). SIMBA invoices share the bills folder the EnergyGrid bills are filed in (owner decision, #226), now one per year. The review folder is created inside the parent folder on the first review item, so there is no separate folder to set up; it can be deleted after each review. Every Drive call uses `supportsAllDrives=false`, so check before activation that the parent folder is in **My Drive** (not a shared drive) and that the Google account behind the n8n Drive credential can add files and folders to it (writer access is enough, even when someone else owns the folder). Otherwise uploads fail loudly.
3. Labels: nothing to set up. The workflow finds `Automation/SIMBA`, `Automation/Needs review` and `Automation/SIMBA/Waiting for year folder` by name and creates them on first use. To use other names, change `source_label_name`, `review_label_name` and `waiting_label_name`.
4. In n8n, use the Gmail OAuth2 credential of the intake mailbox and a Google Drive OAuth2 credential. Bind them in a local import copy: the one Gmail credential to `Watch Mailbox For SIMBA Emails`, `Fetch Full Email`, `Check Mailbox Access`, `List Gmail Labels`, `Create Gmail Label`, `Label SIMBA Email`, `Archive SIMBA Email` and the six waiting-label steps listed in [Year folders](#live-update-to-this-version) (the daily check is only meaningful on the same credential as the trigger); Drive to the eight Drive nodes (`Look For Existing Copy In Drive`, `Open Parent Folder`, `Look For Year Folder`, `Find Review Folder`, `Create Review Folder`, `Start Drive Upload`, `Upload File Bytes`, `Read Back Stored File`). Set the workflow of `Send Review Alert` and `Send Waiting Alert` (and, in the error workflow, `Send Error Alert`) to the id of `XB Ops Alert Email`, and of `Send Trial Copy` to the id of `XB Accounts Notice Email`. Never commit the bound copies.
5. In the local import copy, fill **Intake Settings**: `bills_parent_folder_id`, `year_folder_path`, optionally `review_folder_name` (default `SIMBA Needs Review`), `intake_recipients` (the intake mailbox address, plus any mailbox that auto-forwards SIMBA bills to it), `broadband_account_numbers`, `mobile_account_numbers` (from a real bill or SIMBA My Account), optionally `source_label_name`, `review_label_name` and `waiting_label_name` (defaults above), and `trial_copy` (`true` while on trial). The workflow refuses to run while any setting is still a `REPLACE_WITH_...` placeholder, if two label names are the same (ignoring case) or not plain names, if `year_folder_path` has no `{YYYY}` or is not a plain path, if `trial_copy` is not `true` or `false`, or if an account number is malformed or in both lists.
6. Use n8n 1.98.0 or later (see "The PDF link, and malicious content"). `XB Ops Alert Email` must accept the system `SIMBA-INV`, and `XB Accounts Notice Email` the kind `INTAKE_TRIAL`, first (Live steps, S9a). Import both inactive.
7. Run the [trial with test copies](#trial-with-test-copies), then the real-mail checks below.
8. Activation, only after the owner approves: publish `SIMBA Invoices - Error Alert` first (or together with the main workflow). Then, in the main workflow's settings panel, set **Error workflow** to `SIMBA Invoices - Error Alert`, and publish `SIMBA Invoices - Email To Drive`. Confirm one real failure alert: create a throwaway workflow named `SIMBA Error Alert Test` with a Schedule Trigger every 1 minute and a Stop and Error node, set its **Error workflow** to `SIMBA Invoices - Error Alert`, and publish it until one SIMBA-INV failure alert email arrives. Unpublish it as soon as the first alert arrives, or after 5 minutes at most; no alert within 5 minutes is a FAIL. The expected alert email (`[XB alert] SIMBA-INV ERROR run_stopped`) starts `SIMBA invoice intake failed.` and names `SIMBA Error Alert Test` as the workflow. If none arrives, check that both workflows and `XB Ops Alert Email` are published and the error workflow's **Settings > This workflow can be called by** (caller policy) allows the throwaway workflow. Then delete the throwaway workflow and its failed executions.

## Acceptance checks still to do with real mail

These cannot be proven offline:

- A real SIMBA email delivered directly shows the expected `Authentication-Results` (SIMBA domain plus Amazon SES). If not, every invoice lands in review with "Gmail could not confirm it really came from SIMBA".
- A real **mobile** PDF passes the content check (a broadband one did, 25 Dec 2026): Extract From File returns its text, the text shows the invoice number and exactly one of our account numbers, and the right bill type appears in the name. If not, tune the account numbers or the rules.
- The real mobile PDF passes the active-content check too. A real SIMBA PDF with, for example, an automatic action would land in review with `PDF_ACTIVE_CONTENT`; report it before changing the rule.
- The intake mailbox address appears in the single `To` line of directly delivered (or auto-forwarded) SIMBA mail.
- The `DKIM-Signature` header of a direct SIMBA email lists `To` in its `h=` tag, so the recipient check relies on a signed header.
- SIMBA's HTML does not carry its logo as an inline image part. Any part with a file name counts as an unexpected attachment, so an inline logo would send every invoice to review.
- SIMBA gives the same PDF, byte for byte, each time one bill is downloaded. If not, a second email about a filed bill counts as a different PDF: SIMBA's own is filed as ` (2)`, a forward goes to review. Nothing is lost, but each needs a look.
- Drive's property search shows a newly uploaded file straight away. If two emails for one invoice arrive in one poll and both are filed, the duplicate check lagged; report it.
- The daily mailbox check runs once a day on the same Gmail credential as the trigger, and a failure of it reaches the error workflow (observe after activation, for example from the first 08:00 run's execution).
- A redirect answer from the PDF host (with redirects off) reaches the download error output, which sends the invoice to review.
- Checked in a separate n8n 3.6.4 with made-up mail (24 Dec 2026): `$('Node').first()` gives the current email's data, and `Keep PDF With Fingerprint` puts the PDF back after the Crypto step, which leaves the file behind. Two made-up bills in one check were each filed once, labelled and archived; the same bills again stored nothing new.
- Checked in a separate n8n 3.6.4 with made-up mail and no network (24 Dec 2026): a December bill went into its year's folder while a January bill waited for its missing one, with one alert. Nothing was stored while the folder was missing. Once it existed, the next look filed the bill in its own year and took the waiting label off; the same mail again stored nothing new. The rules added since then (oldest first, one stopped email, a copy that could not be checked, comparing another email about a filed bill) are proven offline only, on whole runs with made-up answers.
- Checked in n8n itself with test copies of the version of commit 40112ae and a test folder in real Drive (25 Dec 2026): a forwarded bill's PDF was downloaded, checked and stored for review with one alert; the same email again stored nothing. The Town Council copy proved the year folder steps. Still to see: the real parent folder opens for the n8n account.
- A poll with two or more SIMBA emails stores each one once (the one-at-a-time loop).
- Drive returns `sha256Checksum` on read-back for the uploaded PDF.
- The filed email carries `Automation/SIMBA` and is archived, and nothing else about it changed: read state unchanged, no other label added or removed. A review email carries both labels and stays in the inbox. The labels are created on first use and found (not created again) on the next email. A second run on the same email stores nothing and adds nothing.
- Each email acted on sends one `INTAKE_TRIAL` trial copy to the operations inbox, with the Drive link of a new file and no amount.
- A review outcome sends one `SIMBA-INV` review alert email with no address or account number. A real failure alert needs the error workflow published, so it is confirmed at activation (Setup step 8).

The malicious-PDF refusal is proven with synthetic PDFs in the offline tests only; never test it with a real malicious file.

## Not covered

- Back-filling invoices that arrived before activation.
- Billing period and due date: SIMBA's emails state neither.
- Original PDF file name: the stored name is built from the issue month, bill type and invoice number.
- Active-content keys inside PDF object streams or hidden behind fake stream markers, and files crafted to evade the scan (see "The PDF link, and malicious content").

## Trial with test copies

For SIMBA, the [Town Council intake](town_council_notice_intake.md) and the [consignment invoice check](consignment_invoice_check.md). Owner phrase **"OK intake trial with test copies"**. It handles one old email per intake, in a test folder with trial labels, and is then undone completely. The live workflows, folders and labels are never touched.

1. **Note the test email's state** (its labels, and whether it is in the inbox) for the undo.
2. **Make a test folder** in the Drive account's own My Drive (and a review folder inside it for the Town Council). It is the parent folder of the test. The folder to put in it is the one for the year **of the test bill**, by the path you set.
3. **Import a copy** named `TEST - ...`, inactive. Take out its mailbox trigger and its daily or monthly timer, so it can never read other mail. The start is a temporary Schedule Trigger every 2 minutes, wired to a step holding the test email's `id` (`Email To Run Again` for the Town Council and, with `threadId`, the consignment check; a new Edit Fields step for SIMBA), wired to the settings step.
4. **Fill it in:** the credentials and the two sender ids as for the live copy; the test folder(s); label names of its own (`Automation/trial/SIMBA`, `Automation/trial/Needs review`, `Automation/trial/Waiting` and so on); `trial_copy` true. A test email forwarded by a colleague needs that address on the forwarder list (Town Council, consignment check).
5. **Publish, wait for two runs, unpublish.** Run 1 stores the file or review note, sets the trial labels and sends one trial copy. Run 2 is the same email again: it stores nothing.
6. **Undo, in this order:** delete the test copies; take the trial labels off the email and put it back in the inbox if it was there; delete the trial labels; move the test files and folder to the bin **before the live workflow meets the same bill** (its duplicate check searches all of Drive but skips the bin). Read every item back against step 1.

- **What stays:** the test emails and their rows in the email logs. An `INTAKE_TRIAL` copy for the same email is not sent again for 30 days.
- **What it cannot prove:** SIMBA's filing path. A bill forwarded by hand always goes to review, so only the first bill sent straight to the intake mailbox proves it.

## Live steps: replace the old SIMBA pair (S9, S10)

Owner phrase **"OK SIMBA intake on"**, run by an executor from a fresh read-only clone of `main` at a commit holding this intake **and** the Town Council and consignment lane (which adds `INTAKE_TRIAL` to `XB Accounts Notice Email`). The old pair in n8n (an earlier import of this design, with Telegram alerts) is replaced, so there is never more than one SIMBA intake. Rules: n8n's local API only; back up before every change to an existing workflow that stays (sha256 in the private report); the old SIMBA pair is deleted without a backup (owner, 8 Dec 2026: it was never really tested); read back after every write and stop at the first mismatch; no manual or test run of the live intake itself (it reads real mail and writes Drive): a trial uses [test copies](#trial-with-test-copies) and is undone first. The intake mailbox is the operations inbox today; moving to the accounts inbox later means a new Gmail credential and `intake_recipients`, nothing else.

- **S9a, shared senders:** first check whether the live `XB Ops Alert Email` accepts `SIMBA-INV` and the live `XB Accounts Notice Email` accepts `INTAKE_TRIAL`. If both do, change nothing (copying one step of a newer export into them would mix two versions). Only if not: back up `XB Ops Alert Email` and update only its `Validate Alert Request` code and `Start Here` note from the merged export, so it accepts the system `SIMBA-INV`; keep its recipient, Data Table ids, credential and published state. Read back: the diff is the `SYSTEMS` line, its comment and the note. Check that `XB Accounts Notice Email` accepts `INTAKE_TRIAL` (its own lane's step); if not, stop.
**Where this stands (25 Dec 2026):** S9a to S9c are done, and the new pair in n8n has the version of commit 40112ae, switched off, next to the old pair. Its parent folder and year path are still to be filled. Do not import it again: that would make a second new pair. Next, in this order: [Live update to this version](#live-update-to-this-version) on the new pair, then S9d and S10.

- **S9b, new pair in (done; only for a fresh n8n without the new pair):** import both merged exports inactive (77 and 5 nodes, no credentials, `staticData` null, MCP access off). The old pair has the same names, so note the new ids. Bind: the intake mailbox's Gmail credential on the thirteen Gmail nodes of Setup step 4; the Drive credential on the eight Drive nodes; the `XB Ops Alert Email` id on `Send Review Alert`, on `Send Waiting Alert` and on the error workflow's `Send Error Alert`; the `XB Accounts Notice Email` id on `Send Trial Copy`.
- **S9c, settings (done; goes with S9b):** read (do not save) the old `SIMBA Invoices - Email To Drive` **Intake Settings** and copy `review_folder_name`, `broadband_account_numbers` and `mobile_account_numbers` (compare by sha256). Set `bills_parent_folder_id` and `year_folder_path` as in [Year folders](#year-folders). Do **not** copy the old `invoice_folder_id`, `filed_label_id`, `review_label_id` or `telegram_chat_id`: they no longer exist. Keep the label names at their defaults (`Automation/SIMBA`, `Automation/Needs review`, `Automation/SIMBA/Waiting for year folder`). Set `intake_recipients` to the intake mailbox's address (plus any mailbox that auto-forwards bills to it) and `trial_copy` to `true`. Read back: the diff against the export is credentials, the four workflow ids and these settings only.
- **S9d, old pair out:** only after the live update reads back right, so the settings are never held in one place only. Check both old workflows (by id: `SIMBA Invoices - Email To Drive`, `SIMBA Invoices - Error Alert`) are inactive; delete both, with no backup (owner ruling, 8 Dec 2026; the owner phrase names this).
- **S10, switch on:** publish `SIMBA Invoices - Error Alert`, set it as the main workflow's **Error workflow**, publish `SIMBA Invoices - Email To Drive` (n8n 3.6.4: the API call is `publish`, `activate` is its old name; the trigger is registered after the call returns, so wait, then read back `active` true for both). Run the throwaway failure-alert check of Setup step 8. Then back up `XB Daily Health`, set the two SIMBA workflow ids in its `simba_intake` entries by a minimal edit, publish, and read back that only those ids changed. Last, set `simba_intake` to `on` in the server PC's health settings ([daily_health_check.md](daily_health_check.md)): while it says `not_installed`, the new ids are not watched. Back up that file first, change the one word, and run its settings check.
- **Pass:** the next real SIMBA bill is filed in the folder of its year, labelled `Automation/SIMBA` and archived in the intake mailbox, with one `INTAKE_TRIAL` email in the operations inbox and no alert.
- **Rollback:** deactivate the new pair (keeps it and its bindings); restore `XB Ops Alert Email` from its backup only if S9a misbehaves; the old pair is gone (no backup by the owner's ruling): to go back, keep the new pair off and file SIMBA bills by hand.
