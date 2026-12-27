"""One request of every kind that reaches the shared senders without a `report` (#325 row 28). Not a test module.

The lines are the wording today's callers build, with made-up ids, bills and dates. tests/test_xb_email_render.py runs
each one through the senders' committed nodes and checks the finished email.
"""
import re


def joined(html):
    """The html without those spans, so a sentence with a date in it can be looked up as one string."""
    return re.sub(r'<span style="(?:white-space:nowrap|overflow-wrap:anywhere;word-break:break-word)">(.*?)</span>', r"\1", html)

def ops(system, severity, key, short, lines):
    return {"fn": "ops", "request": {"system": system, "severity": severity, "key": key, "short": short,
                                     "lines": lines, "report": None}}


def accounts(kind, ref, short, lines):
    return {"fn": "accounts", "settings": {
        "test_mode": True, "live_kinds": "", "test_recipient": "ops@example.com", "director": "director@example.com",
        "accounts_lead": "accounts-lead@example.com", "accounts_inbox": "accounts@example.com",
        "sales_lead": "sales-lead@example.com", "owner": "owner@example.com", "buying_lead": "buying-lead@example.com"},
        "request": {"kind": kind, "ref": ref, "short": short, "lines": lines, "report": None}}


DRIVE = "https://drive.google.com/file/d/1FAKE_fake-FAKE_fake-FAKE_fake01/view"

SAMPLES = {
    "simba_review": ops("SIMBA-INV", "WARN", "needs_review_a1b", "needs_review", [
        "A SIMBA bill needs a person to check it.",
        "Reason: PDF_INVOICE_NUMBER_MISMATCH, SENDER_NOT_VERIFIED",
        "Invoice: ...123, month 2026-11",
        "Drive: review copy stored in the review folder",
        "Gmail: message ...a1b, labelled Needs review, left in the inbox.",
        'What to do: docs/simba_invoice_intake.md, "Needs review".']),
    "simba_waiting": ops("SIMBA-INV", "WARN", "year_folder_2027_folder_missing", "year_folder_2027_folder_missing", [
        "A SIMBA bill is not filed yet: the folder for 2027 is not ready. Nothing was stored.",
        "What to do: make every folder of this path that is not there yet, inside the parent folder, with exactly these names: 2027/Example Unit",
        "",
        "Bill month 2027-01. Gmail message ...a1b, labelled Waiting for folder, left in the inbox.",
        "Nothing else is needed. Waiting emails are looked at again every morning (08:00) and filed once the folder is ready.",
        'More: docs/simba_invoice_intake.md, "Year folders".']),
    "simba_error": ops("SIMBA-INV", "ERROR", "run_failed_step_failed", "run_failed_step_failed", [
        "The SIMBA bill intake stopped before it finished.",
        "Workflow: SIMBA - Invoice Intake",
        "Stopped at: Download Invoice PDF",
        "Execution: 20481",
        "Open: http://127.0.0.1:5678/workflow/fakeFakeFake0001/executions/20481",
        "Time: 2026-12-23 08:01:12 SGT",
        "Not handled: Gmail message ...a1b, stopped at Download Invoice PDF.",
        "What to do: fix the cause. These emails keep the waiting label, and the next morning tries them again by itself."]),
    "town_council": ops("TC-NOTICE", "ERROR", "run_failed:step_failed", "run_failed:step_failed", [
        "Town Council notice intake stopped: a step stopped on an unexpected error.",
        "It stopped before it handled any email. Nothing was filed or changed.",
        "What to do: open the failed execution in n8n (failed runs are kept) and fix the cause. If it was started by",
        "new emails, run each one again as described in docs/town_council_notice_intake.md (Recovery)."]),
    "stock_bills": ops("CONSIGN-INV", "ERROR", "stock_bills:compare:sb_rows_moved", "stock_bills:sb_rows_moved", [
        "The stock bill check finished with problems.",
        "SB_ROWS_MOVED: rows were sorted or changed while this run wrote to them; the next hourly check writes them again.",
        "SB_ROW_CHANGED: the invoice number or document of a row was changed by hand, so the row is not compared; restore it from version history.",
        "This check writes nothing to AutoCount itself. What to do: docs/stock_bills.md, When it stops."]),
    "ap_approvals": ops("CONSIGN-INV", "ERROR", "ap_approvals:ap_result_file_invalid", "ap_approvals:ap_result_file_invalid", [
        "AP approvals sync finished with problems. The rows named below were not acted on as ticked.",
        "AP_RESULT_FILE_INVALID (rows ending a1b, c2d): a result file from the AutoCount poster could not be used, so nothing was copied.",
        "Do nothing at first: after a passing Google error the next run (15 minutes) reads it again.",
        "If the alert comes back, check the poster on the AutoCount server.",
        "AP_SUPPLIER_AMBIGUOUS (rows ending e3f): two supplier-table rows match one bill; change or delete one of them in the Suppliers tab.",
        "Only approved files are ever posted. What to do: docs/ap_approvals.md, When it stops."]),
    "ap_reader": ops("CONSIGN-INV", "ERROR", "ap_approvals:read_invoice", "ap_approvals:read_invoice", [
        "Reading a supplier invoice stopped: the AI service did not answer.",
        "n8n execution 20482.",
        "Nothing was filed or changed. The same file can be read again. Help: docs/ap_bills_read_invoice.md."]),
    "consignment": ops("CONSIGN-INV", "ERROR", "consign_label_failed:a1b", "consign_label_failed", [
        "Consignment invoice check: every invoice in this check was filed and accounts were told, but a step after that did not finish.",
        "AP approval row not added for Gmail message(s) ending a1b (AP_ROW_MISSING).",
        "Approval rows: fix the cause named by the code (docs/ap_approvals.md, Approval row problems), then run",
        "that email again from Run Again For One Email. Nothing is filed or emailed twice, and the row is added once.",
        "AP_ROW_MISSING: the invoice was filed as MATCH but has no approval row, and a new check is no longer a",
        "MATCH, so running it again adds no row. Compare the two checks first."]),
    "weekly_sales_held": ops("AC2-SALES", "ERROR", "sales_weekly_held:2026-12-20", "sales_weekly_held:2026-12-20", [
        "The weekly sales emails for the week to 2026-12-20 were not sent: the Shopify figures are not complete.",
        "No sales email went to anyone for that week.",
        "",
        'Next: fix the cause, then run the weekly sales task by hand once (docs/sales_weekly.md, "A held week").',
        "",
        "Code: shopify_incomplete | Part: shopify | Run: 01234567"]),
    "member_summary": ops("MEMBER-SYNC", "WARN", "daily_summary", "STOP 2026-12-23", [
        "MEMBER-SYNC daily summary 2026-12-23: STOP (sync STOP, member core OK, tags OK)",
        "Sync STOP: uncertain_writes. Next: forward this email to Claude.",
        "Auto off (observe mode, nothing was switched): no action",
        "",
        "Sync task: state=Ready last_run=2026-12-23 06:45 last_result=0 next_run=2026-12-23 07:00 missed=0",
        "Runs 24h: completed=95 unfinished=1 duration max=41s median=12s",
        "Alerts 24h (runs): forms_flow_silent=3, uncertain_writes=1",
        "Members per type: TRAIL=812, SUMMIT=90",
        "",
        "Generated 2026-12-23 07:05 SGT. Record: daily_summary_2026-12-23.json on the VM.",
        'Runbook: docs/autocount2-automation/member_sync_phase1.md, section "Daily summary email (#288 slice 3)".']),
    "heartbeat": ops("HEALTH", "INFO", "heartbeat", "OK 2026-12-23", [
        "n8n is running on the server PC (Wed 23 Dec 2026, 07:00 SGT).",
        "This email is for the off-PC check only: the Apps Script in this mailbox files it away each morning."]),
    "consign_notice": accounts("CONSIGN_REVIEW", "consign:Example-INV-2026-0123",
                               "Example Brand Nov 2026 invoice ...123: MISMATCH", [
        "Consignment invoice check: MISMATCH",
        "Supplier: Example Brand. Sales month: Nov 2026.",
        "Invoice number: INV-2026-0123. Invoice date: 5 Dec 2026. Due date: 4 Jan 2027.",
        "Next step: compare the invoice with the check note, then ask the supplier for a corrected invoice.",
        "What differs:",
        " - One item has another quantity on the invoice.",
        " - The invoice total is not the report total.",
        "Amounts and the item-by-item comparison are in the check note in Drive.",
        "Check note: " + DRIVE]),
    "trial_copy": accounts("INTAKE_TRIAL", "trial:tc-0123456789abcdef", "TC FILED DEC 2026", [
        "Source: TC", "Result: FILED", "Month: DEC 2026", "Invoice number: none", "Drive file: " + DRIVE,
        "Gmail message: ...def"]),
}
