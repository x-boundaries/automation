"""Every subject the automations send, before and after the readable subjects (#325 row 16). Not a test module.

The words a caller hands to the two shared senders today, and the exact subject the sender must make of them. The
caller tests look their own titles up here (alert_subject), so a new or changed caller title fails until its subject
is written down; tests/test_xb_email_subjects.py runs every entry through the senders' committed nodes. Amounts, dates
and invoice endings are made up.
"""
import re


# system -> {report title from the caller: subject}. The old subject was "[XB alert] <title>".
ALERT_TITLES = {
    "AC2-STOCK": {
        "Stock export failed": "[ Stock Export ] Failed",
        "Stock export: Daily close not written": "[ Stock Export ] Daily Close Not Written",
        "Stock export: Drive copy not updated": "[ Stock Export ] Drive Copy Not Updated",
        "Stock export: Dashboard feed not published": "[ Stock Export ] Dashboard Feed Not Published",
        "Stock export: Item index not published": "[ Stock Export ] Item Index Not Published",
        "Stock export: Large balances to check": "[ Stock Export ] Large Balances to Check",
        "Stock export: Late ledger changes": "[ Stock Export ] Late Ledger Changes",
        "Stock export: Drive copy not updated and 2 more problems":
            "[ Stock Export ] Drive Copy Not Updated and 2 More Problems",
        "Stock export: Daily close not written and late ledger changes":
            "[ Stock Export ] Daily Close Not Written and Late Ledger Changes",
    },
    "AC2-ARAP": {
        "AR/AP export failed": "[ AR/AP Export ] Failed",
        "AR/AP export: Drive copy not updated": "[ AR/AP Export ] Drive Copy Not Updated",
        "AR/AP export: AP payments now recorded": "[ AR/AP Export ] AP Payments Now Recorded",
        "AR/AP export: Drive copy not updated and AP payments now recorded":
            "[ AR/AP Export ] Drive Copy Not Updated and AP Payments Now Recorded",
    },
    "AC2-SALES": {
        "Sales extract failed": "[ Sales Extract ] Failed",
        "Sales extract: Drive copy not updated": "[ Sales Extract ] Drive Copy Not Updated",
    },
    "MEMBER-SYNC": {
        "Member sync: missed matches still open (Monday reminder)":
            "[ Member Sync ] Missed Matches Still Open (Monday Reminder)",
        "Member sync: same mobile number, not linked": "[ Member Sync ] Same Mobile Number, Not Linked",
        "Member sync: almost the same mobile number, not linked": "[ Member Sync ] Almost the Same Mobile Number, Not Linked",
        "Member sync: maybe the same person, not linked": "[ Member Sync ] Maybe the Same Person, Not Linked",
        "Member sync: sign-up without a member": "[ Member Sync ] Sign-up Without a Member",
        "Member sync: linked member deleted in AutoCount": "[ Member Sync ] Linked Member Deleted in AutoCount",
        "Member sync refused to run": "[ Member Sync ] Refused to Run",
        "Member sync run took too long": "[ Member Sync ] Run Took Too Long",
        "Member sync ended on an error": "[ Member Sync ] Ended on an Error",
        "Member sync run gave no result": "[ Member Sync ] Run Gave No Result",
        "Member sync runs did not finish": "[ Member Sync ] Runs Did Not Finish",
        "Member sync has uncertain writes": "[ Member Sync ] Has Uncertain Writes",
        "Member sync found a possible duplicate member": "[ Member Sync ] Found a Possible Duplicate Member",
        "Member sync: member type missing in AutoCount": "[ Member Sync ] Member Type Missing in AutoCount",
        "Member sync: unexpected Shopify customer create": "[ Member Sync ] Unexpected Shopify Customer Create",
        "Member sync raised an unexpected alert": "[ Member Sync ] Raised an Unexpected Alert",
        "Member sync run log not readable": "[ Member Sync ] Run Log Not Readable",
        "Member sync missed-match list not readable": "[ Member Sync ] Missed-match List Not Readable",
    },
    "MEMBER-POS": {
        "Member discounts: receipts to check, Nov 2026": "[ Member Discounts ] Receipts to Check, Nov 2026",
        "Member discount check waiting for the till sync, Nov 2026":
            "[ Member Discounts ] Check Waiting for the Till Sync, Nov 2026",
        "Member discounts: receipts to check, Dec 2026": "[ Member Discounts ] Receipts to Check, Dec 2026",
        "Member discount check waiting for the till sync, Dec 2026":
            "[ Member Discounts ] Check Waiting for the Till Sync, Dec 2026",
        "Member discount check failed: Settings not valid": "[ Member Discounts ] Check Failed: Settings Not Valid",
        "Member discount check failed: Time zone not available":
            "[ Member Discounts ] Check Failed: Time Zone Not Available",
        "Member discount check failed: SQL login refused": "[ Member Discounts ] Check Failed: SQL Login Refused",
        "Member discount check failed: Saved password not readable":
            "[ Member Discounts ] Check Failed: Saved Password Not Readable",
        "Member discount check failed: Till database busy": "[ Member Discounts ] Check Failed: Till Database Busy",
        "Member discount check failed: Till data not read": "[ Member Discounts ] Check Failed: Till Data Not Read",
        "Member discount check failed: Run record not saved": "[ Member Discounts ] Check Failed: Run Record Not Saved",
        "Member discount check failed: Unexpected error": "[ Member Discounts ] Check Failed: Unexpected Error",
    },
    "AUTO-SYNC": {
        "3 items in stock not on auto-sync": "[ Auto Sync List ] 3 Items in Stock Not on Auto-sync",
        "4 items in stock not on auto-sync": "[ Auto Sync List ] 4 Items in Stock Not on Auto-sync",
        "100 items in stock not on auto-sync": "[ Auto Sync List ] 100 Items in Stock Not on Auto-sync",
        "2 items in stock switched off": "[ Auto Sync List ] 2 Items in Stock Switched Off",
        "9 items in stock to add in SiteGiant": "[ Auto Sync List ] 9 Items in Stock to Add in SiteGiant",
        "1 shop link to check in SiteGiant": "[ Auto Sync List ] 1 Shop Link to Check in SiteGiant",
        "order lines could not be read": "[ Auto Sync List ] Order Lines Could Not Be Read",
        "SiteGiant codes to correct": "[ Auto Sync List ] SiteGiant Codes to Correct",
        "the places of the shops changed": "[ Auto Sync List ] The Places of the Shops Changed",
        "new items to set up": "[ Auto Sync List ] New Items to Set Up",
        "please refresh the SiteGiant products": "[ Auto Sync List ] Please Refresh the SiteGiant Products",
    },
    "XT-TILL": {
        "XT till status: Server clocks more than 10 minutes apart":
            "[ XT Till Status ] Server Clocks More than 10 Minutes Apart",
        "XT till status: A closed code now counts fewer uses (a sale was voided)":
            "[ XT Till Status ] A Closed Code Now Counts Fewer Uses (a Sale Was Voided)",
        "XT till status: Traveller with a code has no AutoCount record":
            "[ XT Till Status ] Traveller with a Code Has No AutoCount Record",
        "XT till status: Use limit of a code changed in Shopify by someone":
            "[ XT Till Status ] Use Limit of a Code Changed in Shopify by Someone",
        "XT till status: Shopify account linked to more than one member number":
            "[ XT Till Status ] Shopify Account Linked to More than One Member Number",
        "XT till status: Member core has not confirmed the traveller type":
            "[ XT Till Status ] Member Core Has Not Confirmed the Traveller Type",
        "XT till status: Traveller phone is in AutoCount twice": "[ XT Till Status ] Traveller Phone Is in AutoCount Twice",
        "XT till status: A member type change saved but did not check out":
            "[ XT Till Status ] A Member Type Change Saved but Did Not Check Out",
        "XT till status: AutoCount helper refused to read or save a member":
            "[ XT Till Status ] AutoCount Helper Refused to Read or Save a Member",
        "XT till status: A member type change got no clear result":
            "[ XT Till Status ] A Member Type Change Got No Clear Result",
        "XT till status: An earlier unclear AutoCount change is not settled":
            "[ XT Till Status ] An Earlier Unclear AutoCount Change Is Not Settled",
        "XT till status: Type changes waiting grew two runs in a row":
            "[ XT Till Status ] Type Changes Waiting Grew Two Runs in a Row",
        "XT till status: A code was used more than 3 times": "[ XT Till Status ] A Code Was Used More than 3 Times",
        "XT till status: A shop till has not synced to AutoCount in time":
            "[ XT Till Status ] A Shop Till Has Not Synced to AutoCount in Time",
        "XT till status: STOP file found in the tool folder": "[ XT Till Status ] STOP File Found in the Tool Folder",
        "XT till status: Traveller tag on a customer the tool never tagged":
            "[ XT Till Status ] Traveller Tag on a Customer the Tool Never Tagged",
        "XT till status: Shopify app cannot write customers": "[ XT Till Status ] Shopify App Cannot Write Customers",
        "XT till status: A traveller tag change failed or got no clear answer":
            "[ XT Till Status ] A Traveller Tag Change Failed or Got No Clear Answer",
        "XT till status: Member type lock file is missing, not set up or not usable":
            "[ XT Till Status ] Member Type Lock File Is Missing, Not Set Up or Not Usable",
        "XT till status: Shopify refused a change to a code": "[ XT Till Status ] Shopify Refused a Change to a Code",
        "XT till status: A code change got no clear answer from Shopify":
            "[ XT Till Status ] A Code Change Got No Clear Answer from Shopify",
        "XT till status: An earlier unclear change: the code is not in Shopify":
            "[ XT Till Status ] An Earlier Unclear Change: The Code Is Not in Shopify",
        "XT till status: Another member tool was changing member types":
            "[ XT Till Status ] Another Member Tool Was Changing Member Types",
        "XT till status: More codes needed a change than the run limit":
            "[ XT Till Status ] More Codes Needed a Change than the Run Limit",
        "XT till status: Staff changed a traveller record the tool moved":
            "[ XT Till Status ] Staff Changed a Traveller Record the Tool Moved",
        "XT till status: A code named XT-INV is not the XT shape":
            "[ XT Till Status ] A Code Named XT-INV Is Not the XT Shape",
        "XT till status: Far more type changes needed than the trips explain":
            "[ XT Till Status ] Far More Type Changes Needed than the Trips Explain",
        "XT till status: Traveller type setting differs from earlier moves":
            "[ XT Till Status ] Traveller Type Setting Differs from Earlier Moves",
        "XT till status: Traveller member type not in AutoCount":
            "[ XT Till Status ] Traveller Member Type Not in AutoCount",
        "XT till status: Member already has the traveller type, not moved by the tool":
            "[ XT Till Status ] Member Already Has the Traveller Type, Not Moved by the Tool",
        "XT till status: Member has the traveller type but no live code":
            "[ XT Till Status ] Member Has the Traveller Type but No Live Code",
        "XT till status: Server clocks more than 10 minutes apart (+2 more)":
            "[ XT Till Status ] Server Clocks More than 10 Minutes Apart (+2 More)",
        "XT till status: run failed, Shopify not read": "[ XT Till Status ] Run Failed, Shopify Not Read",
        "XT till status: run failed, till sales not read": "[ XT Till Status ] Run Failed, Till Sales Not Read",
        "XT till status: run failed, SQL login refused": "[ XT Till Status ] Run Failed, SQL Login Refused",
        "XT till status: run failed, password not readable": "[ XT Till Status ] Run Failed, Password Not Readable",
        "XT till status: run failed, till database busy": "[ XT Till Status ] Run Failed, Till Database Busy",
        "XT till status: run failed, member links not readable": "[ XT Till Status ] Run Failed, Member Links Not Readable",
        "XT till status: run failed, record file refused": "[ XT Till Status ] Run Failed, Record File Refused",
        "XT till status: run failed, unexpected error": "[ XT Till Status ] Run Failed, Unexpected Error",
    },
    "XT-CODES": {
        "XT trip codes: run settings not valid": "[ XT Trip Codes ] Run Settings Not Valid",
        "XT trip codes: intake sheet not read": "[ XT Trip Codes ] Intake Sheet Not Read",
        "XT trip codes: intake sheet columns changed": "[ XT Trip Codes ] Intake Sheet Columns Changed",
        "XT trip codes: intake sheet too long": "[ XT Trip Codes ] Intake Sheet Too Long",
        "XT trip codes: Shopify sign-in failed": "[ XT Trip Codes ] Shopify Sign-in Failed",
        "XT trip codes: too many rows waiting": "[ XT Trip Codes ] Too Many Rows Waiting",
        "XT trip codes: codes over the limit of 30 a run": "[ XT Trip Codes ] Codes Over the Limit of 30 a Run",
        "XT trip codes: rows still HELD after two days": "[ XT Trip Codes ] Rows Still HELD After Two Days",
        "XT trip codes: day's count of travellers not readable": "[ XT Trip Codes ] Day's Count of Travellers Not Readable",
        "XT trip codes: rows not checked in Shopify": "[ XT Trip Codes ] Rows Not Checked in Shopify",
        "XT trip codes: new Shopify accounts not made or confirmed":
            "[ XT Trip Codes ] New Shopify Accounts Not Made or Confirmed",
        "XT trip codes: codes not made or updated": "[ XT Trip Codes ] Codes Not Made or Updated",
        "XT trip codes: rows moved in the sheet during the run": "[ XT Trip Codes ] Rows Moved in the Sheet During the Run",
        "XT trip codes: sheet not read again before writing": "[ XT Trip Codes ] Sheet Not Read Again Before Writing",
        "XT trip codes: row results not written back to the sheet":
            "[ XT Trip Codes ] Row Results Not Written Back to the Sheet",
        "XT trip codes: traveller phones not copied onto codes": "[ XT Trip Codes ] Traveller Phones Not Copied Onto Codes",
        "XT trip codes: traveller phone column not found": "[ XT Trip Codes ] Traveller Phone Column Not Found",
        "XT trip codes: too many code changes in one run": "[ XT Trip Codes ] Too Many Code Changes in One Run",
        "XT trip codes: codes not checked against the trip status and dates":
            "[ XT Trip Codes ] Codes Not Checked Against the Trip Status and Dates",
        "XT trip codes: code end dates not changed in Shopify": "[ XT Trip Codes ] Code End Dates Not Changed in Shopify",
        "XT trip codes: several run problems": "[ XT Trip Codes ] Several Run Problems",
        "XT trip codes: run stopped on an unexpected error": "[ XT Trip Codes ] Run Stopped on an Unexpected Error",
    },
    "KIT-RETAG": {
        "Kit tags: Shopify sign-in failed": "[ Kit Tags ] Shopify Sign-in Failed",
        "Kit tags: product list not read": "[ Kit Tags ] Product List Not Read",
        "Kit tags: product list incomplete": "[ Kit Tags ] Product List Incomplete",
        "Kit tags: run stopped, too many removals": "[ Kit Tags ] Run Stopped, Too Many Removals",
        "Kit tags: run stopped, many outside changes": "[ Kit Tags ] Run Stopped, Many Outside Changes",
        "Kit tags: product updates failed": "[ Kit Tags ] Product Updates Failed",
        "Kit tags: run stopped on an unexpected error": "[ Kit Tags ] Run Stopped on an Unexpected Error",
    },
    "ENERGYGRID": {
        "EnergyGrid EB Bill still pending": "[ EnergyGrid ] EB Bill Still Pending",
        "EnergyGrid Tenant Bill still pending": "[ EnergyGrid ] Tenant Bill Still Pending",
        "EnergyGrid daily run report missing": "[ EnergyGrid ] Daily Run Report Missing",
    },
    "COURIER": {
        "Courier needs you to sign in again": "[ Courier Statements ] Courier Needs You to Sign in Again",
        "NinjaVan needs you to sign in again": "[ Courier Statements ] NinjaVan Needs You to Sign in Again",
        # The sender drops words the bracket already says.
        "Courier statement not copied to the shared drive": "[ Courier Statements ] Not Copied to the Shared Drive",
        "NinjaVan statement not copied to the shared drive":
            "[ Courier Statements ] NinjaVan Statement Not Copied to the Shared Drive",
    },
    "NET-SALES": {
        "Confirmed figure changed": "[ Marketplace Net Sales ] Confirmed Figure Changed",
        "Many more orders without a reason": "[ Marketplace Net Sales ] Many More Orders Without a Reason",
        "SiteGiant files not used": "[ Marketplace Net Sales ] SiteGiant Files Not Used",
        "List of goods received not used": "[ Marketplace Net Sales ] List of Goods Received Not Used",
        "SiteGiant needs you to sign in again": "[ Marketplace Net Sales ] SiteGiant Needs You to Sign in Again",
        "Job stopped": "[ Marketplace Net Sales ] Job Stopped",
        "1 monthly file to do for Dec 2026": "[ Marketplace Net Sales ] 1 Monthly File to Do for Dec 2026",
        "5 monthly files to do for Dec 2026": "[ Marketplace Net Sales ] 5 Monthly Files to Do for Dec 2026",
        "Monthly files to do for 2 months": "[ Marketplace Net Sales ] Monthly Files to Do for 2 Months",
        "1 monthly file to check for Dec 2026": "[ Marketplace Net Sales ] 1 Monthly File to Check for Dec 2026",
        "Monthly files to check for 2 months": "[ Marketplace Net Sales ] Monthly Files to Check for 2 Months",
        "Test, nothing to do: Confirmed figure changed": "[ Marketplace Net Sales ] Test, Nothing to Do: Confirmed Figure Changed",
    },
    "WEBSITE": {
        "Web order #9001 cancelled, no stock": "[ Website Checks ] Web Order #9001 Cancelled, No Stock",
        "Web order #9001: item still on the website": "[ Website Checks ] Web Order #9001: Item Still on the Website",
        "Web order #9001: Shopify no longer shows it": "[ Website Checks ] Web Order #9001: Shopify No Longer Shows It",
        "No-stock check did not run": "[ Website Checks ] No-stock Check Did Not Run",
        "Web order #9001: high risk, do not send yet": "[ Website Checks ] Web Order #9001: High Risk, Do Not Send Yet",
        "Web order #9001: high risk, already sent": "[ Website Checks ] Web Order #9001: High Risk, Already Sent",
        "Unusual checkouts on 28 Dec 2026": "[ Website Checks ] Unusual Checkouts on 28 Dec 2026",
        "Two days with checkouts but no order": "[ Website Checks ] Two Days with Checkouts but No Order",
        "High-risk order check did not run": "[ Website Checks ] High-risk Order Check Did Not Run",
        "Checkout check did not run": "[ Website Checks ] Checkout Check Did Not Run",
        "Order and checkout checks did not run": "[ Website Checks ] Order and Checkout Checks Did Not Run",
        "Prices that clash with the member discount": "[ Website Checks ] Prices That Clash with the Member Discount",
        "Big markdowns on some sizes only": "[ Website Checks ] Big Markdowns on Some Sizes Only",
        "Small markdown check did not run": "[ Website Checks ] Small Markdown Check Did Not Run",
        "Website is down": "[ Website Checks ] Website Is Down",
        "Website is partly down": "[ Website Checks ] Website Is Partly Down",
        "Website is back": "[ Website Checks ] Website Is Back",
        "Site check did not run": "[ Website Checks ] Site Check Did Not Run",
    },
}

# (system, severity, key, short, subject) of an alert that carries a code and no report. The old subject was
# "[XB alert] <system> <severity> <short>".
ALERT_CODES = [
    ("AC2-SALES", "ERROR", "sales_weekly_held:stale_data", "sales_weekly_held:stale_data",
     "[ Weekly Sales ] Email Not Sent"),
    ("AC2-STOCK", "ERROR", "stock_issues_monthly_held:stale_data:manifest", "stock_issues_monthly_held:stale_data:manifest",
     "[ Monthly Stock Issues ] Email Not Sent"),
    ("AC2-STOCK", "ERROR", "restock_weekly_held:unreadable:levels", "restock_weekly_held:unreadable:levels",
     "[ Weekly Restock ] Email Not Sent"),
    ("AC2-SALES", "ERROR", "sales_monthly_held:tie_out", "sales_monthly_held:tie_out", "[ Monthly Sales ] Email Not Sent"),
    ("SIMBA-INV", "WARN", "needs_review_abc", "needs_review", "[ SIMBA Bills ] A Bill Needs a Check"),
    ("SIMBA-INV", "ERROR", "run_stopped_read_mail", "run_stopped", "[ SIMBA Bills ] Run Stopped"),
    ("SIMBA-INV", "ERROR", "after_filing_failed", "after_filing_failed",
     "[ SIMBA Bills ] Bill Filed, but a Later Step Failed"),
    ("TC-NOTICE", "ERROR", "no_notice_this_month", "no_notice_this_month",
     "[ Town Council Notices ] No Notice Received This Month"),
    ("TC-NOTICE", "ERROR", "run_failed:gmail_read_failed", "run_failed:gmail_read_failed",
     "[ Town Council Notices ] Run Failed"),
    ("TC-NOTICE", "ERROR", "run_failed:drive_upload_failed", "run_failed:drive_upload_failed",
     "[ Town Council Notices ] Run Failed"),
    ("TC-NOTICE", "ERROR", "run_failed:gmail_label_failed", "run_failed:gmail_label_failed",
     "[ Town Council Notices ] Filed, but the Gmail Label Failed"),
    ("TC-NOTICE", "ERROR", "run_failed:trial_copy_failed", "run_failed:trial_copy_failed",
     "[ Town Council Notices ] Filed, but the Trial Copy Failed"),
    ("CONSIGN-INV", "ERROR", "consign_drive_search_failed:0a1", "consign_drive_search_failed",
     "[ Consignment Check ] Run Failed"),
    ("CONSIGN-INV", "ERROR", "unexpected_error:0a1", "unexpected_error", "[ Consignment Check ] Run Failed"),
    ("CONSIGN-INV", "ERROR", "run_failed:gmail_label_failed:0a1", "run_failed:gmail_label_failed",
     "[ Consignment Check ] Filed, but the Gmail Label Failed"),
    ("CONSIGN-INV", "ERROR", "run_failed:trial_copy_failed:0a1", "run_failed:trial_copy_failed",
     "[ Consignment Check ] Filed, but the Trial Copy Failed"),
    ("CONSIGN-INV", "ERROR", "run_failed:approval_row_failed:0a1", "run_failed:approval_row_failed",
     "[ Consignment Check ] Filed, but the Approval Row Failed"),
    ("CONSIGN-INV", "ERROR", "ap_approvals:ap_changed_after_send:0a1.0b2", "ap_approvals:ap_changed_after_send:0a1.0b2",
     "[ AP Approvals ] Needs a Check"),
    ("CONSIGN-INV", "ERROR", "ap_approvals:ap_sheet_read_failed", "ap_approvals:ap_sheet_read_failed",
     "[ AP Approvals ] Needs a Check"),
    ("CONSIGN-INV", "ERROR", "ap_approvals:daily_notices:ap_step_not_run", "ap_approvals:ap_step_not_run",
     "[ AP Approvals ] Needs a Check"),
    ("TC-NOTICE", "WARN", "year_folder_2027_folder_missing", "year_folder_2027_folder_missing",
     "[ Town Council Notices ] Not Filed Yet: The 2027 Folder Is Missing"),
    ("SIMBA-INV", "WARN", "year_folder_2027_folder_twice", "year_folder_2027_folder_twice",
     "[ SIMBA Bills ] Not Filed Yet: The 2027 Folder Is There Twice"),
    ("TC-NOTICE", "WARN", "year_folder_2027_folder_read_only", "year_folder_2027_folder_read_only",
     "[ Town Council Notices ] Not Filed Yet: The 2027 Folder Is Read-only"),
    ("SIMBA-INV", "WARN", "year_folder_2027_parent_not_open", "year_folder_2027_parent_not_open",
     "[ SIMBA Bills ] Not Filed Yet: The Main Folder Cannot Be Opened"),
    ("SIMBA-INV", "ERROR", "waiting_label_stayed", "waiting_label_stayed",
     "[ SIMBA Bills ] Emails Handled, but a Waiting Label Was Not Removed"),
    ("TC-NOTICE", "ERROR", "run_failed:waiting_label_stayed:a1b", "run_failed:waiting_label_stayed",
     "[ Town Council Notices ] Emails Handled, but a Waiting Label Was Not Removed"),
    ("CONSIGN-INV", "ERROR", "stock_bills:compare:sb_rows_moved", "stock_bills:sb_rows_moved",
     "[ Stock Bills ] Hourly Check Has Problems"),
    ("CONSIGN-INV", "ERROR", "stock_bills:find_new_invoices:unexpected_error", "stock_bills:unexpected_error",
     "[ Stock Bills ] Finding New Bills Has Problems"),
    ("ITEM-IMPORT", "ERROR", "item_import:read:ii_headings", "item_import:sheet_reader",
     "[ Item Import ] Sheet Not Read: A Heading Is Missing or There Twice"),
    ("ITEM-IMPORT", "ERROR", "item_import:read:ii_sheet_read", "item_import:sheet_reader",
     "[ Item Import ] Reading the Sheet Stopped"),
    ("ITEM-IMPORT", "ERROR", "item_import:mail:results_old", "item_import:results",
     "[ Item Import ] No New Result for 45 Minutes"),
    ("ITEM-IMPORT", "ERROR", "item_import:mail:results_missing", "item_import:results",
     "[ Item Import ] Result File Missing or Not Readable"),
    ("ITEM-IMPORT", "WARN", "item_import:mail:poster_rows_file_too_old", "item_import:results",
     "[ Item Import ] The Import Has Problems"),
    ("ITEM-IMPORT", "ERROR", "item_import:mail:ii_email_send", "item_import:emails", "[ Item Import ] Email Not Sent"),
    ("ITEM-IMPORT", "ERROR", "item_import:read:broke_off_get_sheet_rows", "item_import:sheet_reader",
     "[ Item Import ] Reading the Sheet Stopped"),
    ("ITEM-IMPORT", "ERROR", "item_import:broke_off", "item_import:other", "[ Item Import ] A Run Broke Off"),
]

# (key, severity, short, report title or None, subject) of the HEALTH and daily summary emails.
DAILY = [
    ("heartbeat", "INFO", "OK 2026-12-23", None, "[ XB Heartbeat ] Server PC Is Running, 23 Dec 2026"),
    ("heartbeat", "INFO", "OK 2027-01-01", None, "[ XB Heartbeat ] Server PC Is Running, 1 Jan 2027"),
    ("daily_health", "INFO", "OK 12 jobs 2026-12-28", "All 12 jobs OK, Mon 28 Dec",
     "[ Daily Health ] All 12 Jobs OK, Mon 28 Dec"),
    ("daily_health", "ERROR", "FAIL 2 jobs 2026-12-24", "2 of 12 jobs need a look, Thu 24 Dec",
     "[ Daily Health ] 2 of 12 Jobs Need a Look, Thu 24 Dec"),
    ("daily_health", "WARN", "WARN 1 jobs 2026-12-24", "1 of 12 jobs needs a look, Thu 24 Dec",
     "[ Daily Health ] 1 of 12 Jobs Needs a Look, Thu 24 Dec"),
    ("daily_health", "INFO", "OK 12 jobs 2026-12-24", "All 12 jobs OK, 3 write tools not yet proven, Thu 24 Dec",
     "[ Daily Health ] All 12 Jobs OK, 3 Write Tools Not Yet Proven, Thu 24 Dec"),
    # The dead-man, retry and broken-check emails carry no report.
    ("daily_health", "ERROR", "FAIL 1 jobs 2026-12-24", None, "[ Daily Health ] 1 Job Needs a Look, 24 Dec 2026"),
    ("daily_health", "WARN", "WARN 2 jobs 2026-12-24", None, "[ Daily Health ] 2 Jobs Need a Look, 24 Dec 2026"),
    ("daily_health", "INFO", "OK 12 jobs 2026-12-24", None, "[ Daily Health ] All 12 Jobs OK, 24 Dec 2026"),
    ("daily_summary", "INFO", "CLEAN 2026-12-24", None, "[ Member Sync ] Daily Check OK, 24 Dec 2026"),
    ("daily_summary", "WARN", "WARN 2026-12-24", None, "[ Member Sync ] Daily Check Needs a Look, 24 Dec 2026"),
    ("daily_summary", "WARN", "STOP 2026-12-24", None, "[ Member Sync ] Daily Check Stopped, 24 Dec 2026"),
]

# (kind, short, subject in real mode) of a notice from XB Accounts Notice Email. In test mode the bracket says Test.
NOTICES = [
    ("AR_OVERDUE_WEEKLY", "2026-12-28", "[ Accounts ] Overdue Customers, Week of 28 Dec 2026"),
    ("AP_DUE", "2026-12-24", "[ Accounts ] Supplier Payments Due, 24 Dec 2026"),
    ("CONSIGN_MATCH", "icebreaker Nov 2026 invoice ...123: MATCH",
     "[ Consignment Check ] icebreaker Nov 2026 Invoice ...123: Matches"),
    ("CONSIGN_REVIEW", "icebreaker Nov 2026 invoice ...123: MISMATCH (totals only)",
     "[ Consignment Check ] icebreaker Nov 2026 Invoice ...123: Does Not Match, Please Review (Totals Only)"),
    ("CONSIGN_REVIEW", "icebreaker Nov 2026 invoice with no readable number: CANNOT_CHECK",
     "[ Consignment Check ] icebreaker Nov 2026 Invoice with No Readable Number: Not Checked, Please Review"),
    ("AP_APPROVE", "1 waiting", "[ AP Approvals ] 1 Invoice Waiting for Approval"),
    ("AP_APPROVE", "3 waiting, 1 no supplier", "[ AP Approvals ] 3 Invoices Waiting for Approval, 1 with No Supplier Match"),
    ("AP_APPROVE", "2 waiting, 1 to key by hand, 3 no supplier",
     "[ AP Approvals ] 2 Invoices Waiting for Approval, 1 to Key by Hand, 3 with No Supplier Match"),
    ("AP_APPROVE", "0 waiting, 1 to key by hand", "[ AP Approvals ] 0 Invoices Waiting for Approval, 1 to Key by Hand"),
    ("AP_POSTED", "2 posted, 1 held, 0 not posted, 0 cancelled, 0 dry run", "[ AP Approvals ] Posting Result: 2 Posted, 1 Held"),
    ("AP_POSTED", "0 posted, 0 held, 10 not posted, 0 cancelled, 1 dry run",
     "[ AP Approvals ] Posting Result: 10 Not Posted, 1 Dry Run"),
    ("SALES_WEEKLY_ALL", "All channels week to 20 Dec: S$12,341 net sales, +8.1%",
     "[ Weekly Sales ] All Channels Week to 20 Dec: S$12,341 Net Sales, +8.1%"),
    ("SALES_WEEKLY_JBM", "JBM store week to 20 Dec: no sales", "[ Weekly Sales ] JBM Store Week to 20 Dec: No Sales"),
    ("SALES_WEEKLY_MG", "MG store week to 20 Dec: S$7,700 net sales, +34.6%",
     "[ Weekly Sales ] MG Store Week to 20 Dec: S$7,700 Net Sales, +34.6%"),
    ("SALES_WEEKLY_SHOPIFY", "Shopify week to 20 Dec: S$850 net sales, +26.2%",
     "[ Weekly Sales ] Shopify Week to 20 Dec: S$850 Net Sales, +26.2%"),
    ("SALES_WEEKLY_MARKETPLACE", "Shopee and Lazada week to 20 Dec: S$1,218 net sales, -21.8%",
     "[ Weekly Sales ] Shopee and Lazada Week to 20 Dec: S$1,218 Net Sales, -21.8%"),
    ("SALES_MONTHLY_ALL", "All channels Dec 2026: S$12,341 net sales, +8.1%",
     "[ Monthly Sales ] All Channels Dec 2026: S$12,341 Net Sales, +8.1%"),
    ("STOCK_ISSUES_MONTHLY", "Dec 2026: 123 units in 45 documents",
     "[ Monthly Stock Issues ] Dec 2026: 123 Units in 45 Documents"),
    ("RESTOCK_WEEKLY", "28 Dec 2026: 63 to order, 45 to move", "[ Weekly Restock ] 28 Dec 2026: 63 to Order, 45 to Move"),
    ("RESTOCK_WEEKLY", "28 Dec 2026: nothing new to order or move", "[ Weekly Restock ] 28 Dec 2026: Nothing New to Order or Move"),
    ("RESTOCK_WEEKLY", "28 Dec 2026: nothing is low", "[ Weekly Restock ] 28 Dec 2026: Nothing Is Low"),
    ("ITEM_IMPORT", "2 new items, 1 to check, 3 held", "[ Item Import ] 2 New Items, 1 to Check, 3 Held"),
]

# (short, subject) of an intake trial copy (kind INTAKE_TRIAL), which is always a test email.
TRIALS = [
    ("SIMBA FILED DEC 2026", "[ SIMBA Bills Test ] Filed, Dec 2026"),
    ("SIMBA REVIEW month unknown", "[ SIMBA Bills Test ] Filed for Review, Month Unknown"),
    ("TC FILED DEC 2026", "[ Town Council Notices Test ] Filed, Dec 2026"),
    ("CONSIGN MATCH NOV 2026", "[ Consignment Check Test ] Matches, Nov 2026"),
    ("CONSIGN CANNOT_CHECK month unknown", "[ Consignment Check Test ] Not Checked, Please Review, Month Unknown"),
]


def alert_subject(system, title):
    """The subject of one caller's alert. A title that is not listed is a KeyError: write its subject down above."""
    more = re.search(r" \(\+(\d+) more\)$", title)  # the till status title counts its other problems: "... (+2 more)"
    if more:
        return "%s (+%s More)" % (ALERT_TITLES[system][title[:more.start()]], more.group(1))
    return ALERT_TITLES[system][title]


def in_test_mode(subject):
    """The same notice while its kind is in test mode: `[ Accounts ] ...` becomes `[ Accounts Test ] ...`."""
    return subject.replace(" ] ", " Test ] ", 1)
