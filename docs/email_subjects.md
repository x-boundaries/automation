# Email subjects

Every email the automations send through n8n has a subject in one style (owner, 23 Dec 2026):

`[ System Name ] What Happened in Plain Words`

For example `[ XB Heartbeat ] Server PC Is Running, 24 Dec 2026` or `[ Stock Export ] Drive Copy Not Updated`.

Live since 24 Dec 2026 ([live steps](#live-steps)). Older emails keep the older style, `[XB alert] ...`. EnergyGrid's bill emails have it since 26 Dec 2026 ([EnergyGrid](#energygrid)).

## The style

- **System name:** a plain name from the one list below, with a space inside each bracket. No codes.
- **Words:** what happened, in title case. Small words (a, and, for, of, the, to ...) stay small unless they come first or after a colon. `icebreaker` and `n8n` always stay small. A word that already has a capital stays as it is.
- **Test emails:** accounts and sales notices in test mode have `Test` in the bracket: `[ Accounts Test ] ...`.
- **Codes:** never in the subject. They stay in the small print on the last line of the email. An alert also has its severity there (`| ERROR |` or `| WARN |`). The daily health, heartbeat, member daily summary and accounts or sales emails, and the heartbeat script's own two emails, have no severity there: read their subject.
- **Unknown names:** a system, notice or problem that is not in the list still reads well. A new system `NEW-JOB` shows as `[ New Job ]`. A new problem code shows as "Something Failed", "Needs a Look" or "Update", by its severity. That says little, so a test fails when a workflow can raise such a code: give it words in `XB_KEY_WORDS`.

## Where it is made

One block of code, `subject`, in `n8n-workflows/shared/xb_email_render.js`. It holds the only name list and all the wording. `python n8n-workflows/scripts/generate_email_render.py` copies it into the two workflows that send email:

- `XB Ops Alert Email`: alerts, the daily member summary, the daily health check, the heartbeat.
- `XB Accounts Notice Email`: accounts, AP approval, consignment, sales, stock and item import notices.

The workflows that call them send the same titles and codes as before. Folding repeats, the flood limit, duplicate checks and the email logs use the system and key, never the subject.

To add or rename a system, edit `XB_NAMES` in that block, run the generator, and add the expected subject to `tests/email_subjects.py`. If the name `XB Heartbeat` or its words ever change, update the [heartbeat script](../apps-script/xb_heartbeat_watch/README.md) first: it looks for that exact subject.

## Names, and what the older style becomes

Some runbooks still quote the older style. No email has it any more, except the ones [below](#emails-with-another-subject). Read them with this table.

| Older style | New style |
| --- | --- |
| `[XB alert] Stock export: ...`, `[XB alert] AC2-STOCK ...` | `[ Stock Export ] ...` |
| `[XB alert] AR/AP export: ...`, `[XB alert] AC2-ARAP ...` | `[ AR/AP Export ] ...` |
| `[XB alert] Sales extract: ...`, `[XB alert] AC2-SALES ...` | `[ Sales Extract ] ...` |
| `[XB alert] AC2-SALES ERROR sales_weekly_held:...` | `[ Weekly Sales ] Email Not Sent` |
| `[XB alert] AC2-SALES ERROR sales_monthly_held:...` | `[ Monthly Sales ] Email Not Sent` |
| `[XB alert] Member sync: ...` | `[ Member Sync ] ...` |
| `[XB daily] MEMBER-SYNC CLEAN`, `WARN` or `STOP`, then the date | `[ Member Sync ] Daily Check OK`, `Daily Check Needs a Look` or `Daily Check Stopped`, then the date |
| `[XB alert] Member discounts: ...` | `[ Member Discounts ] ...` |
| `[XB alert] XT till status: ...` | `[ XT Till Status ] ...` |
| `[XB alert] XT trip codes: ...` | `[ XT Trip Codes ] ...` |
| `[XB alert] Kit tags: ...` | `[ Kit Tags ] ...` |
| `[XB alert] ENERGYGRID ...`, `[XB alert] EnergyGrid: ...` | `[ EnergyGrid ] ...` |
| `[XB alert] <portal> needs you to sign in again` | `[ Courier Statements ] <Portal> Needs You to Sign in Again` |
| (new) a statement could not be copied to the shared drive | `[ Courier Statements ] <Portal> Statement Not Copied to the Shared Drive` |
| `[XB alert] SIMBA-INV ...` | `[ SIMBA Bills ] ...` |
| `[XB alert] TC-NOTICE ...` | `[ Town Council Notices ] ...` |
| `[XB alert] CONSIGN-INV ...`, `[XB accounts] Invoice check ...` | `[ Consignment Check ] ...` |
| `[XB health] ...` | `[ Daily Health ] ...` |
| `[XB heartbeat] OK <date>` | `[ XB Heartbeat ] Server PC Is Running, <day>` |
| `[XB accounts] Overdue customers <date>` | `[ Accounts ] Overdue Customers, Week of <day>` |
| `[XB accounts] Supplier payment due <date>` | `[ Accounts ] Supplier Payments Due, <day>` |
| `[XB accounts] Invoices to approve ...`, `Invoice posting ...` | `[ AP Approvals ] ...` |
| `[XB accounts TEST] Intake trial copy ...` | `[ SIMBA Bills Test ] ...`, `[ Town Council Notices Test ] ...` or `[ Consignment Check Test ] ...` |
| `[XB sales] Weekly sales ...`, `Monthly sales ...` | `[ Weekly Sales ] ...`, `[ Monthly Sales ] ...` |
| (new) the monthly stock issue email, and its alert | `[ Monthly Stock Issues ] ...`, `[ Monthly Stock Issues ] Email Not Sent` |
| (new) the marketplace job: a changed figure, files it could not use, or a stop | `[ Marketplace Net Sales ] ...` |
| (new) monthly files of Shopee and Lazada that are missing, once a day (not live: [marketplace_month_files.md](marketplace_month_files.md#live-steps)) | `[ Marketplace Net Sales ] 5 Monthly Files to Do for Dec 2026` |
| (new) a monthly file that is in and has something the job does not know, or does not add up, once (the same live steps) | `[ Marketplace Net Sales ] 1 Monthly File to Check for Dec 2026` |
| (new) the website checks: a web order cancelled without stock, a high-risk order, unusual checkouts, days without an order, prices that clash with the member discount, big markdowns on some sizes only, the website down or back, or a check that did not run | `[ Website Checks ] ...` |
| (new) the weekly restock email, and its alert | `[ Weekly Restock ] ...`, `[ Weekly Restock ] Email Not Sent` |
| (new) new stock items from the stock master sheet, and the alerts of that import (not live: [item_sheet_reader.md](item_sheet_reader.md#live-steps)) | `[ Item Import ] 2 New Items, 1 Held`, `[ Item Import ] ...` |
| (new) items in stock that the web shops do not sell, and new items to set up (not live: [auto_sync_list_runbook.md](autocount2-automation/auto_sync_list_runbook.md#switch-on)) | `[ Auto Sync List ] 4 Items in Stock Not on Auto-sync`, `[ Auto Sync List ] 1 Item in Stock Switched Off`, `[ Auto Sync List ] New Items to Set Up`, `[ Auto Sync List ] 9 Items in Stock to Add in SiteGiant`, `[ Auto Sync List ] 1 Shop Link to Check in SiteGiant`, `[ Auto Sync List ] Order Lines Could Not Be Read`, `[ Auto Sync List ] SiteGiant Codes to Correct`, `[ Auto Sync List ] The Places of the Shops Changed`, `[ Auto Sync List ] Please Refresh the SiteGiant Products` |

## What the subject says for a code

An alert without a `report` has only a code. These words are in the repository and wait for step D4 of [the look of the emails](email_design.md#live-steps); until then the last column is what arrives.

| Code | Subject | Until D4 |
| --- | --- | --- |
| `year_folder_2027_folder_missing` (Town Council, SIMBA) | `[ Town Council Notices ] Not Filed Yet: The 2027 Folder Is Missing` | `Needs a Look` |
| the same with `folder_twice`, `folder_read_only` or `parent_not_open` | `... The 2027 Folder Is There Twice`, `... The 2027 Folder Is Read-only`, `... The Main Folder Cannot Be Opened` | `Needs a Look` |
| `waiting_label_stayed` | `[ SIMBA Bills ] Emails Handled, but a Waiting Label Was Not Removed` | `Something Failed` or `Run Failed` |
| `stock_bills:compare:...` | `[ Stock Bills ] Hourly Check Has Problems` | `[ Consignment Check ] Something Failed` |
| `stock_bills:find_new_invoices:...` | `[ Stock Bills ] Finding New Bills Has Problems` | `[ Consignment Check ] Something Failed` |
| `item_import:read:ii_headings` | `[ Item Import ] Sheet Not Read: A Heading Is Missing or There Twice` | not sent yet |
| any other `item_import:read:...` | `[ Item Import ] Reading the Sheet Stopped` | not sent yet |
| `item_import:mail:results_old` | `[ Item Import ] No New Result for 45 Minutes` | not sent yet |
| `item_import:mail:results_missing`, `item_import:mail:results_damaged` | `[ Item Import ] Result File Missing or Not Readable` | not sent yet |
| `item_import:mail:poster_...` | `[ Item Import ] The Import Has Problems` | not sent yet |
| any other `item_import:mail:...` | `[ Item Import ] Email Not Sent` | not sent yet |
| any other `item_import:...` | `[ Item Import ] A Run Broke Off` | not sent yet |
| any alert, when n8n could not run the steps that decide its subject | `[ Automation Alerts ] Alert Sent Without Its Layout, Needs a Look` | no email |

## Emails with another subject

`tests/test_xb_email_subjects.py` reads every workflow and script here that sends an email and fails when a subject has another style. The exceptions are in its `EXCEPTIONS` list, each with its reason:

- **Member welcome email:** it goes to a customer, who reads a greeting. Not live.

## EnergyGrid

The bill emails (`energygrid_owner_email`) have this style **live since 26 Dec 2026, 16:04 SGT**. An email from before that keeps its older subject. Not seen yet: the first real bill email in the new style. Runbook: [Claude-free daily run](../energygrid-bill-downloader/docs/native_daily_claude_free.md).

| When | Subject | Without the month |
| --- | --- | --- |
| A bill is filed | `[ EnergyGrid ] EB Bill Filed, Sep 2026` | `[ EnergyGrid ] EB Bill Filed` |
| A bill needs a person | `[ EnergyGrid ] Tenant Bill Needs Attention` | the same |
| A held bill is released | `[ EnergyGrid ] EB Bill Hold Released, Sep 2026` | `[ EnergyGrid ] EB Bill Hold Released` |

Each kind comes for both bills, `EB Bill` and `Tenant Bill`. The month is left out in two cases:

- The file name does not start with a clear month.
- n8n could not run the step that draws the email (`Draw Email`). The email is then plain text only, and that step needs a look.

The alerts of the EnergyGrid run monitor go through `XB Ops Alert Email` and have the style since 24 Dec 2026.

## Live steps

Readers first, then senders. Everything that looks for a subject must accept both styles before a sender changes.

For each n8n step (L3 to L5): read the live workflow, compare it with the last known export, save a backup under `C:\XB\backups\n8n\`, change it through the local API with every live setting and address kept as it is, publish, read it back and compare. Avoid 07:00 to 09:30 and the quarter hours.

- [x] **L1, owner:** done 24 Dec 2026. Update the heartbeat script and its copy ([steps](../apps-script/xb_heartbeat_watch/README.md#updating-the-script-about-5-minutes)). In Gmail, open **Settings**, **Filters and Blocked Addresses**, and look for a filter that mentions `[XB`. If there is one, tell Claude.
- [x] **L2, controller:** done 24 Dec 2026, 11:17. The daily inbox check reads both styles. An email is a problem if its last line has `| ERROR |` or `| WARN |`, or if its subject has one of these: `Needs a Look`, `Need a Look`, `Needs a Check`, `Needs Attention`, `Not Sent`, `Missing`, `Stopped`, `No Heartbeat`, `Not Set Up`. The last line alone is not enough: the health, summary and heartbeat script emails have no severity there.
- [x] **L3, after L1 and L2:** done 24 Dec 2026, 11:42. Update `XB Ops Alert Email`.
- [x] **L4, same sitting as L3:** done 24 Dec 2026. Update `XB Daily Health` (the Monday rule's wording). If another update of that workflow is waiting, do that one first or both together.
- [x] **L5, after L2, on a weekday afternoon:** done 24 Dec 2026, 14:07. Update `XB Accounts Notice Email`. Keep `test_mode`, `live_kinds` and every address exactly as they are live. **Who gets the reports today:** nobody but the operations inbox. All six addresses in `Notice Settings` are still that inbox, also for kinds that are listed in `live_kinds`. The accounts lead, the director and the sales lead get nothing until their addresses are filled in, and that needs the owner's OK.
- [ ] **L6, proof:** the hand run passed on 24 Dec 2026, and the 07:00 heartbeat, its filing by the script and the health email on 25 Dec 2026. Still open: the first Monday reports, 28 Dec 2026. Straight after L3, run `XB Heartbeat` once by hand. Check the subject and its `sent` row in `xb_alert_email_log`. Straight away, search Gmail for `subject:"XB heartbeat" newer_than:3d`, the search the script uses. It must find this new email. If it does not, undo L3 the same day, before 07:00 the next morning: a 07:00 heartbeat that the script cannot find makes it send a false "No Heartbeat" email at 09:00. The next morning, look for the 07:00 heartbeat itself, by its time, under its label. No "No Heartbeat" email at 09:00 is not enough proof that day: the hand run is less than 25 hours old, so it counts as a heartbeat even if the server PC stopped overnight. Then check the next health email and the next Monday reports.

The other workflows in the same change only have new wording in their notes. They need no live update.

**Undo:** put the backup of that one workflow back, publish, read back. The heartbeat script and the inbox check accept both styles, so an undo needs nothing from the owner.
