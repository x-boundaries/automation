"""Daily health checker on the server PC (#325 slice H1).

Read-only. Once a day (task ``\\XB\\XB-DailyHealth``, 07:30 SGT) it reads:

- the server's own Task Scheduler folder ``\\XB\\`` (``Get-ScheduledTask`` / ``Get-ScheduledTaskInfo``
  through Windows PowerShell; nothing is started, stopped or changed). The weekly sales job, the monthly stock issue
  job and the restock job are judged from it alone (#292 row 52: did the run that was last due happen?);
- the AC2 VM's status files that already reach this PC through Google Drive for desktop: the hourly
  stock export, the AR/AP aging export and the nightly sales extract (its finance folder), each a
  ``last_run_status.json`` + ``latest_manifest.json`` pair (from the sales manifest only its data time,
  ``as_of_local``, and when each SiteGiant channel's newest invoice was created are read: no figure leaves the file);
- the member removals task's codes-only ``last_run_status.json`` (#268), written by the VM wrapper
  ``directlocal/xb_member_removals_status.py`` into its own Drive-synced folder (no member data in it);
- the courier statement downloader's codes-only ``last_run_status.json`` (#342), written by its daily run into
  its local state folder on this PC (no account, file name or portal text in it);
- the marketplace job's codes-only ``last_run_status.json`` (#520), written every morning by ``marketplace_daily.py``
  into its local work folder on this PC (no order, figure or path in it);
- the sales checks' codes-only ``last_run_status.json`` (#520), written every night by ``sales_checks_daily.py`` into
  its local work folder on this PC (no order number, amount or path in it);
- the month job's codes-only ``last_run_status.json`` (#520), written every few minutes by ``marketplace_month_job.py``
  into its local work folder on this PC (no file name, amount or path in it);
- the AP poster's codes-only ``last_run_status.json`` (#117 AUTOPOST), written by each 15-minute run of its VM task
  into its own Drive-synced folder (no row id, supplier, invoice number, amount or path in it);
- the item poster's codes-only ``last_run_status.json`` (#546), written by each 15-minute run of its VM task into the
  ``status`` folder of its Drive-synced queue (no item, price or path in it; the results beside it are never opened);
- the auto-sync list's codes-only ``last_run_status.json`` (#546), written by its daily VM task into its own
  Drive-synced folder (no item code or name in it; the list beside it is never opened);
- the weekly Drive mirror's ``last_run_status.json`` in its local log folder;
- the weekly member check's codes-only ``last_run_status.json`` (#268), written every Monday by
  ``directlocal/xb_member_watch_status.py`` into its own Drive-synced folder (counts, closed codes and the last three
  characters of at most ten pairs of numbers; no name, phone or email in it);
- the "did it run?" ``last_run_status.json`` of the member sync, member core, member tags and XT till status tasks
  (#325 row 3), each written by the VM wrapper ``directlocal/xb_task_run_status.py`` into its own Drive-synced folder
  after every run (the job, its result code and exit code only);
- the modification time of the newest ``*.zip`` in the n8n backup folder on this PC or in one of its dated
  subfolders (#325 rows 4, 10 and 11; names, sizes and times
  only, no zip is opened);
- when the settings have a ``proof`` block (#268 not-yet-proven list): the codes-only ``write_proof_status.json``
  that the VM proof writer ``directlocal/xb_write_proof_status.py`` puts into its own Drive-synced folder every hour
  (each write tool's read-back writes as counts, kinds and times; no member data);
- its own records of the last 14 days (``health_<date>.json``).

It judges each job OK, WARN or FAIL by the rules in ``docs/daily_health_check.md``, writes
``health_<date>.json`` (codes, counts and dates only) into a private local folder, and POSTs one
closed, codes-only ``xb.daily_health.v1`` event to the loopback webhook of the n8n workflow
``XB Daily Health`` (10 s timeout, no retry, no proxy, no redirect). That workflow adds the n8n facts,
writes the email lines from fixed templates and sends the email through ``XB Ops Alert Email``.

The event carries job ids from a fixed list, closed reason codes, whole numbers and dates. It never
carries a task name, a path, a host name, a message or any business data. The webhook secret is read
from Windows Credential Manager by target name; it is never printed, logged or written.

Commands::

    python scripts/xb_daily_health.py check-settings --config config/daily_health.local.json
    python scripts/xb_daily_health.py run --config config/daily_health.local.json [--no-send]

``run`` always exits 0, also when the POST fails (the record says ``failed`` and the next day's
check reports ``previous_send_failed``). Only broken settings exit 2, with a reason code on stdout.
``run --no-send`` (a test run by hand) writes its own ``health_<date>.manual.json`` and never the day's
``health_<date>.json``, so a test run can never replace the 07:30 result (#325 row 1). When a Drive read that a
watched job needs comes back missing, the checker waits DRIVE_RETRY_SECONDS and reads everything once more
(#325 row 2: Google Drive for desktop can still be starting at 07:30).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

# Singapore has no daylight saving time, so a fixed offset needs no time zone database.
SGT = timezone(timedelta(hours=8))

EVENT_SCHEMA = "xb.daily_health.v1"
SETTINGS_SCHEMA = "xb.daily_health.settings.v1"
RECORD_SCHEMA = "xb.daily_health.record.v1"
EXIT_OK = 0
EXIT_SETTINGS = 2

# Every job the health check knows, in email order. The n8n workflow holds the same list.
# The member-sync daily summary is not watched (owner, 6 Dec 2026: taken out of the health check).
JOBS = (
    "member_sync",
    "member_core",
    "member_tags",
    "member_removals",
    "xt_till_status",
    "member_watch",
    "ac2_stock_export",
    "stock_alert_route",
    "arap_export",
    "arap_alert_route",
    "ac2_sales_export",
    "sales_alert_route",
    "sitegiant_orders",
    "ap_poster",
    "item_poster",
    "auto_sync_list",
    "sales_weekly",
    "stock_issues_monthly",
    "restock_list",
    "marketplace_net_sales",
    "sales_checks",
    "monthly_files",
    "energygrid_daily_bills",
    "energygrid_retention",
    "courier_statements",
    "drive_mirror",
    "n8n_backup",
    "n8n_workflows",
    "simba_intake",
    "item_import",
    "website_checks",
    "server_tasks",
    "checker",
    "drive_folder",
)
# Judged inside n8n (the checker cannot see them): the event marks them "N8N". Member tags left this list in #325
# row 3: it was "judged" by the member-sync daily summary, which the owner switched off on 6 Dec 2026.
N8N_JOBS = ("n8n_workflows", "simba_intake", "item_import", "website_checks")
EXPECTED_VALUES = ("on", "off", "not_installed")
PAUSE_REASONS = ("sitting", "maintenance", "vm_work", "owner_request")
PAUSE_MAX_DAYS = 7
EXPIRED_PAUSE_LOOKBACK_DAYS = 7
RECORD_LOOKBACK_DAYS = 14
WARN, FAIL = "WARN", "FAIL"

# Closed reason codes per checker-judged job, with the verdict each one gives.
REASONS: dict[str, dict[str, str]] = {
    "ac2_stock_export": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL, "manifest_missing": FAIL,
        "manifest_too_old": FAIL, "run_too_slow": FAIL, "last_run_old": WARN, "run_failed": WARN,
        "delivery_failed": WARN, "daily_close_failed": WARN, "analysis_failed": WARN, "run_slow": WARN,
    },
    "stock_alert_route": {
        "pause_expired": FAIL, "alert_send_failed": WARN, "alert_secret_unavailable": WARN, "alert_error": WARN,
    },
    "arap_export": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL, "manifest_missing": FAIL,
        "manifest_too_old": FAIL, "last_run_old": WARN, "run_failed": WARN, "delivery_failed": WARN,
        # #321 accounts notices H: the export's own tracker, weekly summary and AP due reminder steps.
        "tracker_failed": WARN, "tracker_delivery_failed": WARN, "weekly_send_failed": WARN,
        "weekly_secret_unavailable": WARN, "weekly_error": WARN, "ap_reminder_send_failed": WARN,
        "ap_reminder_secret_unavailable": WARN, "ap_reminder_state_unreadable": WARN, "ap_reminder_error": WARN,
        "ap_reminder_missed": WARN,
        # #197: the account and tax code lists of AP approvals.
        "ap_lists_failed": WARN,
    },
    # #321 L3: the AR/AP alert route, judged exactly like the stock alert route.
    "arap_alert_route": {
        "pause_expired": FAIL, "alert_send_failed": WARN, "alert_secret_unavailable": WARN, "alert_error": WARN,
    },
    # #246 L8-D: the nightly AC2 sales extract (02:40). Judged on the data time of the sales manifest in the
    # finance folder (the file the Hub and the finance dashboard read), so a night that never ran, failed or
    # did not reach Drive shows the next morning. A failed night alerts by itself only once AC2-SALES is on.
    "ac2_sales_export": {
        "pause_expired": FAIL, "status_missing": FAIL, "data_missing": FAIL, "data_too_old": FAIL,
        "data_old": WARN, "run_failed": WARN, "delivery_failed": WARN,
    },
    # The sales extract's own alert route (AC2-SALES), judged exactly like the stock alert route.
    "sales_alert_route": {
        "pause_expired": FAIL, "alert_send_failed": WARN, "alert_secret_unavailable": WARN, "alert_error": WARN,
    },
    # #520 row 11a: a sales channel SiteGiant posts into AutoCount went quiet (see SiteGiantOrders below).
    "sitegiant_orders": {
        "pause_expired": FAIL, "shopee_quiet": WARN, "lazada_quiet": WARN, "shopify_quiet": WARN,
        "channel_dates_missing": WARN,
    },
    # #117 AUTOPOST S3: the AP poster's 15-minute task on the AC2 VM, judged from its codes-only status file (see
    # ApPosterRules below). A refused login by day waits for the night retry and heals by itself (no reason); a
    # refusal at the night retry, or a hold still set after a night, repeats every morning until it clears.
    "ap_poster": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL, "run_failed": FAIL,
        "login_refused_night": FAIL, "login_hold_overnight": FAIL, "readback_mismatch": FAIL,
        "posted_after_bridge_error": FAIL, "more_than_one_pi_with_marker": FAIL, "undo_failed": FAIL,
        "last_run_old": WARN, "stopped": WARN, "poster_locked": WARN, "poster_problems": WARN,
    },
    # #546 row 64: the item poster's 15-minute task on the AC2 VM, judged from its codes-only status file (see
    # ItemPosterRules below). The item import emails tell what is wrong with it; these also say that it stands still.
    "item_poster": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL,
        "last_run_old": WARN, "stopped": WARN, "run_problem": WARN,
    },
    # #546 rows 3, 82 and 85: the daily list of items that need auto-sync, from its codes-only status file (see
    # AutoSyncListRules below). What is on the list is in its own email; this says that it could not be made or told.
    "auto_sync_list": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL,
        "last_run_old": WARN, "run_failed": WARN, "alert_send_failed": WARN,
    },
    # #292 row 52: the report jobs on this PC (see ReportJob below). Each sends its own alert when it runs and finds bad
    # data; these say that it did not run at all, or that its last run crashed or could not deliver.
    **{job: {"pause_expired": FAIL, "task_missing": FAIL, "task_disabled": FAIL, "run_missed": FAIL,
             # The restock job was off on Monday morning, so that week's email did not go out.
             **({"monday_missed": FAIL} if job == "restock_list" else {}),
             "task_query_failed": WARN, "task_result_nonzero": WARN}
       for job in ("sales_weekly", "stock_issues_monthly", "restock_list")},
    # #520 row 90: the marketplace job's morning run on this PC, judged from its codes-only status file (see
    # MarketplaceNetSalesRules below). It emails what a person must do; these say that it stands still or could not tell.
    "marketplace_net_sales": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL, "sign_in_needed": FAIL,
        "good_set_too_old": FAIL, "last_run_old": WARN, "run_failed": WARN, "good_set_old": WARN,
        "alert_send_failed": WARN, "old_files_left": WARN,
    },
    # #520 rows 98 and 168: the nightly check of AutoCount's Shopify sales against Shopify, judged from its codes-only
    # status file (see SalesChecksRules below). An order with a known reason is a count in the email, not a problem.
    "sales_checks": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL, "list_too_old": FAIL,
        "last_run_old": WARN, "run_failed": WARN, "order_not_explained": WARN,
    },
    # #520 row 224: the job that files the monthly files of Shopee and Lazada and asks for the missing ones, judged from
    # its codes-only status file (see MonthlyFilesRules below). Its own email names the files, so this row never does.
    "monthly_files": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL,
        "last_run_old": WARN, "run_failed": WARN, "alert_send_failed": WARN,
    },
    "energygrid_daily_bills": {
        "pause_expired": FAIL, "task_missing": FAIL, "task_disabled": FAIL, "last_run_too_old": FAIL,
        "task_query_failed": WARN, "task_result_nonzero": WARN, "last_run_old": WARN,
    },
    "energygrid_retention": {
        "pause_expired": FAIL, "task_missing": FAIL, "task_disabled": FAIL, "last_run_too_old": FAIL,
        "task_query_failed": WARN, "retention_held": WARN, "retention_refused": WARN, "task_result_nonzero": WARN,
        "last_run_old": WARN,
    },
    "drive_mirror": {
        "pause_expired": FAIL, "task_missing": FAIL, "task_disabled": FAIL, "mirror_failed": FAIL,
        "last_run_too_old": FAIL, "task_query_failed": WARN, "mirror_fetch_failed": WARN, "mirror_locked": WARN,
        "mirror_stuck_running": WARN, "task_result_nonzero": WARN, "last_run_old": WARN,
    },
    # #268 R2: the hourly member removals task on the AC2 VM, judged from its codes-only status file (see
    # MemberRemovalsRules below). FAIL repeats every morning until fixed; needs_person counts new cases of the
    # last 24 h only, so each case shows once.
    "member_removals": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL, "run_refused": FAIL,
        "run_crashed": FAIL, "writes_open": FAIL, "last_run_old": WARN, "needs_person": WARN, "run_problems": WARN,
        "removal_surge": WARN, "paused_by_stop_file": WARN,
    },
    # #268 rows 145 and 185: the weekly check of the members on the AC2 VM, Monday 06:20 (see MemberWatchRules below).
    # Whom a person has to look at is a list in the email, not a problem of the job.
    "member_watch": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL, "last_run_old": WARN, "run_failed": WARN,
        "comparison_old": WARN,
    },
    # #342 S2: the courier statement downloader's daily run on this PC, judged from its codes-only status file
    # (see CourierStatementsRules below). A stopped run or a statement still missing after the 12th repeats every
    # morning until fixed; a needed sign-in repeats until the owner signs in; months_missed shows once.
    "courier_statements": {
        "pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL, "run_stopped": FAIL,
        "statement_missing": FAIL, "last_run_old": WARN, "sign_in_needed": WARN, "months_missed": WARN,
        # #342 row 6: a filed statement is not in the shared drive folder yet; repeats until the copy is there.
        "copy_failed": WARN,
    },
    # #325 row 3: the VM jobs' did-it-run files (see TaskRunRules below). Their own error emails cover a run that
    # starts and fails; these catch a task that stopped running (disabled, stuck, VM clock, wrapper broken).
    **{job: {"pause_expired": FAIL, "status_missing": FAIL, "last_run_too_old": FAIL, "last_run_old": WARN,
             "last_run_refused": WARN, "last_run_failed": WARN,
             # #325 row 13: its STOP file ended the last run, so the task runs but writes nothing.
             "paused_by_stop_file": WARN,
             # #325 row 8: another command has held the XT till ledger for hours, so no run did anything.
             **({"ledger_held": WARN} if job == "xt_till_status" else {})}
       for job in ("member_sync", "member_core", "member_tags", "xt_till_status")},
    # #325 row 4: the newest n8n backup zip on this PC (WARN only, by the row).
    "n8n_backup": {"pause_expired": FAIL, "backup_missing": WARN, "backup_old": WARN},
    "server_tasks": {"pause_expired": FAIL, "task_query_failed": WARN, "unknown_task": WARN},
    "checker": {"pause_expired": FAIL, "previous_send_failed": WARN},
    "drive_folder": {"pause_expired": FAIL, "folder_missing": FAIL},
}
# The stop code (``run_stopped``) the VM member and till tools give a run that their STOP file ended (#325 row 13).
STOP_FILE_CODE = "stop_file_present"
# A job that only reads what another job fetched: while that export is paused or off, nothing new is read, so this
# job is not checked either and shows the export's own state (#520 row 15).
FED_BY = {"sitegiant_orders": "ac2_sales_export"}
MAX_REASONS = 6
# A job may carry one `detail` code that explains one of its reasons (the n8n workflow holds the same map):
# the closed refusal code of a refused removals run, for example `removal_uncertain_unresolved`, or the
# closed result code of a stopped courier run in lower case, for example `ll_layout_drift`, or the result code of
# the last run of the marketplace job, the sales checks, the month job or the auto-sync list, for example `rows_differ`, or the first problem of the item
# poster's last run, for example `rows_file_too_old`. Every other
# entry carries null. The code follows the VM tools' own code rule (DETAIL_RE): lower case, digits, `_:.-`,
# at most 80 characters and never a run of 4 digits (that could be part of a member number).
DETAIL_REASONS = {"member_removals": "run_refused", "courier_statements": "run_stopped", "marketplace_net_sales": "run_failed",
                  "sales_checks": "run_failed", "monthly_files": "run_failed", "item_poster": "run_problem", "auto_sync_list": "run_failed",
                  "member_watch": "run_failed"}
DETAIL_RE = re.compile(r"^[a-z0-9_:.-]{1,80}$")
DIGITS_RE = re.compile(r"[0-9]{4}")

# Default thresholds in minutes (design section 3.2). Settings may override each within its range.
THRESHOLDS: dict[str, tuple[int, int, int]] = {
    # name: (default, low, high)
    "stock_warn_age": (70, 30, 600),
    "stock_fail_age": (180, 60, 1440),
    "stock_manifest_fail_age": (180, 60, 1440),
    "stock_warn_run_seconds": (450, 60, 900),
    "stock_fail_run_seconds": (720, 60, 900),
    "arap_warn_age": (90, 30, 600),
    "arap_fail_age": (180, 60, 1440),
    "arap_manifest_fail_age": (180, 60, 1440),
    "vm_down_similar_age": (90, 10, 600),
    # The sales extract runs once a night: data over 27 h old means last night's run is missing (WARN);
    # over 51 h, two nights (FAIL).
    "sales_warn_age": (27 * 60, 60, 7 * 1440),
    "sales_fail_age": (51 * 60, 60, 7 * 1440),
    # #520 row 11a: no new invoice for longer than this, at the time of the night read, means the channel is quiet.
    # Each leaves room for the longest normal gap of the 60 days to 21 Dec 2026 (whole days with no new invoice:
    # Shopee 0, Shopify 1, Lazada 2, which at the 02:40 read is at most 27, 51 and 75 h).
    "shopee_quiet_age": (48 * 60, 1440, 10080),
    "lazada_quiet_age": (96 * 60, 1440, 10080),
    "shopify_quiet_age": (72 * 60, 1440, 10080),
    "energygrid_bills_warn_age": (26 * 60, 60, 7 * 1440),
    "energygrid_bills_fail_age": (50 * 60, 60, 7 * 1440),
    "energygrid_retention_warn_age": (26 * 60, 60, 7 * 1440),
    "energygrid_retention_fail_age": (50 * 60, 60, 7 * 1440),
    "mirror_warn_age": (8 * 1440, 1440, 30 * 1440),
    "mirror_fail_age": (15 * 1440, 1440, 60 * 1440),
    # The member removals task runs hourly: no new status for over 3 h is a WARN, over 26 h (a whole day,
    # task disabled, VM down, wrapper broken) a FAIL.
    "removals_warn_age": (180, 60, 1440),
    "removals_fail_age": (26 * 60, 120, 7 * 1440),
    # The courier daily run starts at 09:30 and writes its status file every day (also when nothing is due),
    # so at 07:30 a healthy file is about 22 h old: over 26 h means yesterday's run is missing, over 50 h two.
    "courier_warn_age": (26 * 60, 60, 7 * 1440),
    "courier_fail_age": (50 * 60, 120, 14 * 1440),
    # The marketplace job starts at 06:15 every day, so at 07:30 its file is an hour old: over 24 h means this
    # morning's run is missing, over 48 h two.
    "marketplace_warn_age": (24 * 60, 60, 7 * 1440),
    "marketplace_fail_age": (48 * 60, 120, 14 * 1440),
    # The sales checks start at 05:45 every day: the same two ages.
    "sales_checks_warn_age": (24 * 60, 60, 7 * 1440),
    "sales_checks_fail_age": (48 * 60, 120, 14 * 1440),
    # The month job runs every 5 minutes from 07:00: over 1 h without a run is a WARN. After a night that the PC was off
    # the first run comes with the sign-in. Over 26 h (a whole day) is a FAIL.
    "monthly_files_warn_age": (60, 20, 1440),
    "monthly_files_fail_age": (26 * 60, 120, 7 * 1440),
    # The AP poster runs at :05, :20, :35 and :50 and writes its status file after every run: no new file for over
    # 45 min (three runs missed) is a WARN, over 2 h a FAIL.
    "ap_poster_warn_age": (45, 5, 600),
    "ap_poster_fail_age": (120, 15, 1440),
    # The item poster runs at :12, :27, :42 and :57 and writes its status file at the end of every run: the same two ages.
    "item_poster_warn_age": (45, 5, 600),
    "item_poster_fail_age": (120, 15, 1440),
    # The auto-sync list is made at 06:55 every day: over 24 h this morning's run is missing, over 48 h two.
    "auto_sync_warn_age": (24 * 60, 60, 7 * 1440),
    "auto_sync_fail_age": (48 * 60, 120, 14 * 1440),
    # #325 row 3. The member sync and the member core run every 15 minutes: no new file for over 1 h (four runs)
    # is a WARN. The member tags run every 1 to 4 h (its installer's -IntervalMinutes): over 6 h. The XT till
    # status runs hourly 10:20 to 22:20, so at 07:30 a healthy file is about 9 h old: over 11 h means the last
    # evening runs are missing. Every one of them: over 26 h (a whole day) is a FAIL.
    "member_sync_warn_age": (60, 20, 1440),
    "member_sync_fail_age": (26 * 60, 120, 7 * 1440),
    "member_core_warn_age": (60, 20, 1440),
    "member_core_fail_age": (26 * 60, 120, 7 * 1440),
    "member_tags_warn_age": (360, 60, 1440),
    "member_tags_fail_age": (26 * 60, 120, 7 * 1440),
    "xt_till_warn_age": (660, 60, 1440),
    "xt_till_fail_age": (26 * 60, 120, 7 * 1440),
    # The weekly member check runs on Monday at 06:20: at 07:30 on Monday a file of last week is over 7 days old.
    "member_watch_warn_age": (7 * 1440, 1440, 30 * 1440),
    "member_watch_fail_age": (14 * 1440, 2880, 60 * 1440),
    # #325 row 4: the n8n backup runs nightly; its newest zip over 26 h old is a WARN.
    "n8n_backup_warn_age": (26 * 60, 60, 7 * 1440),
}
WARN_FAIL_PAIRS = (
    ("stock_warn_age", "stock_fail_age"), ("stock_warn_run_seconds", "stock_fail_run_seconds"),
    ("arap_warn_age", "arap_fail_age"), ("sales_warn_age", "sales_fail_age"),
    ("energygrid_bills_warn_age", "energygrid_bills_fail_age"),
    ("energygrid_retention_warn_age", "energygrid_retention_fail_age"), ("mirror_warn_age", "mirror_fail_age"),
    ("removals_warn_age", "removals_fail_age"), ("courier_warn_age", "courier_fail_age"),
    ("marketplace_warn_age", "marketplace_fail_age"), ("sales_checks_warn_age", "sales_checks_fail_age"),
    ("monthly_files_warn_age", "monthly_files_fail_age"),
    ("ap_poster_warn_age", "ap_poster_fail_age"), ("item_poster_warn_age", "item_poster_fail_age"),
    ("auto_sync_warn_age", "auto_sync_fail_age"),
    ("member_sync_warn_age", "member_sync_fail_age"),
    ("member_core_warn_age", "member_core_fail_age"), ("member_tags_warn_age", "member_tags_fail_age"),
    ("xt_till_warn_age", "xt_till_fail_age"), ("member_watch_warn_age", "member_watch_fail_age"),
)
# #325 row 2: the wait before the one re-read when a Drive read that a watched job needs came back missing (Google
# Drive for desktop still starting at 07:30, 18 Dec 2026). Two reads and this wait fit the task's PT5M limit.
DRIVE_RETRY_SECONDS = 60

# Task Scheduler result codes that are a state, not a failed run.
TASK_INFO_RESULTS = (
    0x41300,  # ready
    0x41301,  # running
    0x41302,  # disabled
    0x41303,  # has not run yet
)
TASK_RUNNING = 0x41301
RETENTION_HELD, RETENTION_REFUSED = 20, 64
RESTOCK_MONDAY_MISSED = 4  # scripts/restock_list.py EXIT_MONDAY_MISSED
MIRROR_WARN_EXITS = {4: "mirror_fetch_failed", 7: "mirror_locked"}
MIRROR_FAIL_EXITS = (1, 2, 3, 5, 6)
# alert_status values that mean an alert did not reach n8n. The stock and the AR/AP exporters write the
# same values (`suppressed`, `no_alert`, `sent`, `disabled` and `skipped_config` are fine).
ALERT_REASONS = {"send_failed": "alert_send_failed", "secret_unavailable": "alert_secret_unavailable",
                 "error": "alert_error"}
DELIVERY_FAILURES = ("verify_failed", "copy_failed")
# The sales extract also reports a delivery folder that does not exist (Drive for desktop not running).
SALES_DELIVERY_FAILURES = DELIVERY_FAILURES + ("folder_missing",)
# The AR/AP export's own steps (#321 accounts notices H): a failure code in last_run_status.json -> the
# arap_export reason. Every other value (disabled, updated, not_due, sent, skipped_*) or a missing key
# (older exporter) is fine: a skipped step follows a failure that has its own reason.
ARAP_STEP_REASONS = (
    ("tracker_status", {"failed": "tracker_failed", "error": "tracker_failed",
                        "delivery_failed": "tracker_delivery_failed"}),
    ("summary_status", {"send_failed": "weekly_send_failed", "secret_unavailable": "weekly_secret_unavailable",
                        "error": "weekly_error"}),
    ("reminder_status", {"send_failed": "ap_reminder_send_failed",
                         "secret_unavailable": "ap_reminder_secret_unavailable",
                         "state_unreadable": "ap_reminder_state_unreadable", "error": "ap_reminder_error"}),
    ("ap_lists_status", dict.fromkeys(
        ("read_failed", "not_usable", "write_failed", "delivery_failed", "error"), "ap_lists_failed")),
)
# reminder_status values of a reminder that is on and read its state: then the last reminder must have
# gone out yesterday or today. The 07:30 check reads a run before the send hour (always not_due), so a
# failed day shows only here.
REMINDER_RAN = ("not_due", "sent", "send_failed", "error")
STATUS_FILE = "last_run_status.json"
MANIFEST_FILE = "latest_manifest.json"
MAX_JSON_BYTES = 1024 * 1024
TASK_QUERY_TIMEOUT = 60
EXIT_MAX = 0xFFFFFFFF
AGE_MAX = 1000000
COUNT_MAX = 10000

SETTINGS_KEYS = {"schema", "record_dir", "drive_root", "stock_folder", "arap_folder", "sales_folder",
                 "removals_folder", "courier_folder", "marketplace_folder", "sales_checks_folder", "monthly_files_folder", "ap_poster_folder", "item_poster_folder", "auto_sync_folder", "mirror_log_dir", "member_sync_folder",
                 "member_core_folder", "member_tags_folder", "xt_till_status_folder", "member_watch_folder", "n8n_backup_folder", "task_path",
                 "tasks", "known_tasks", "expected", "thresholds", "pauses", "send"}
FOLDER_KEYS = ("record_dir", "drive_root", "stock_folder", "arap_folder", "sales_folder", "removals_folder",
               "courier_folder", "marketplace_folder", "sales_checks_folder", "monthly_files_folder", "ap_poster_folder", "item_poster_folder", "auto_sync_folder", "mirror_log_dir", "member_sync_folder", "member_core_folder",
               "member_tags_folder", "xt_till_status_folder", "member_watch_folder", "n8n_backup_folder")
# Optional settings blocks: without them the checker behaves exactly as before.
OPTIONAL_SETTINGS_KEYS = {"proof"}
TASK_KEYS = ("energygrid_daily_bills", "energygrid_retention", "drive_mirror", "checker", "sales_weekly",
             "stock_issues_monthly", "restock_list")
SEND_KEYS = {"enabled", "webhook_url", "auth_header_name", "secret_credential_target", "timeout_seconds"}
PAUSE_KEYS = {"job", "until", "reason_code"}
TASK_PATH_RE = re.compile(r"^(\\[A-Za-z0-9_-][A-Za-z0-9 _-]*)+\\$")
TASK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ()._-]{0,127}$")
# Loopback only: the request carries the webhook secret, so it must never leave this PC.
WEBHOOK_RE = re.compile(r"^http://(127\.0\.0\.1|localhost):[0-9]{2,5}/webhook/[A-Za-z0-9_-]{8,128}$")
HEADER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
RESERVED_HEADERS = ("content-type", "content-length", "host", "user-agent", "connection", "transfer-encoding")
CREDENTIAL_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,127}$")
UNTIL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
PLACEHOLDER = "REPLACE"
USER_AGENT = "xb-daily-health/1"


class SettingsError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise SettingsError(code)


def _absolute(value: Any, code: str) -> str:
    _require(isinstance(value, str) and bool(value) and PLACEHOLDER not in value, code)
    _require(os.path.isabs(value) and not value.startswith("\\\\") and ".." not in Path(value).parts, code)
    return value


def parse_settings(raw: Any, now: datetime) -> dict[str, Any]:
    """Check every value; raise SettingsError with a closed code on the first problem."""

    _require(isinstance(raw, dict), "settings_not_object")
    keys = set(raw) - {"_comment"}
    _require(SETTINGS_KEYS <= keys <= SETTINGS_KEYS | OPTIONAL_SETTINGS_KEYS, "settings_keys")
    _require(raw["schema"] == SETTINGS_SCHEMA, "settings_schema")
    settings: dict[str, Any] = {key: _absolute(raw[key], "settings_%s_invalid" % key) for key in FOLDER_KEYS}

    task_path = raw["task_path"]
    _require(isinstance(task_path, str) and TASK_PATH_RE.fullmatch(task_path) is not None, "settings_task_path_invalid")
    settings["task_path"] = task_path

    tasks = raw["tasks"]
    _require(isinstance(tasks, dict) and set(tasks) == set(TASK_KEYS), "settings_tasks_keys")
    for name in tasks.values():
        _require(isinstance(name, str) and TASK_NAME_RE.fullmatch(name) is not None and PLACEHOLDER not in name,
                 "settings_task_name_invalid")
    settings["tasks"] = dict(tasks)

    known = raw["known_tasks"]
    _require(isinstance(known, list) and len(known) <= 50, "settings_known_tasks_invalid")
    for name in known:
        _require(isinstance(name, str) and TASK_NAME_RE.fullmatch(name) is not None and PLACEHOLDER not in name,
                 "settings_known_tasks_invalid")
    settings["known_tasks"] = list(known)

    expected = raw["expected"]
    _require(isinstance(expected, dict) and set(expected) == set(JOBS), "settings_expected_keys")
    _require(all(value in EXPECTED_VALUES for value in expected.values()), "settings_expected_value")
    settings["expected"] = dict(expected)

    thresholds = raw["thresholds"]
    _require(isinstance(thresholds, dict) and set(thresholds) <= set(THRESHOLDS), "settings_thresholds_keys")
    merged = {name: default for name, (default, _, _) in THRESHOLDS.items()}
    for name, value in thresholds.items():
        _, low, high = THRESHOLDS[name]
        _require(isinstance(value, int) and not isinstance(value, bool) and low <= value <= high,
                 "settings_threshold_invalid")
        merged[name] = value
    for warn, fail in WARN_FAIL_PAIRS:
        _require(merged[warn] < merged[fail], "settings_threshold_order")
    settings["thresholds"] = merged

    pauses = raw["pauses"]
    _require(isinstance(pauses, list) and len(pauses) <= 20, "settings_pauses_invalid")
    parsed_pauses = []
    for pause in pauses:
        _require(isinstance(pause, dict) and set(pause) == PAUSE_KEYS, "settings_pause_keys")
        _require(pause["job"] in JOBS, "settings_pause_job")
        _require(pause["reason_code"] in PAUSE_REASONS, "settings_pause_reason")
        until_text = pause["until"]
        _require(isinstance(until_text, str) and UNTIL_RE.fullmatch(until_text) is not None, "settings_pause_until")
        try:
            until = datetime.strptime(until_text, "%Y-%m-%dT%H:%M").replace(tzinfo=SGT)
        except ValueError:
            raise SettingsError("settings_pause_until") from None
        # A pause may reach at most 7 days ahead of this check (design section 3.4).
        _require(until <= now + timedelta(days=PAUSE_MAX_DAYS), "settings_pause_too_long")
        parsed_pauses.append({"job": pause["job"], "until": until, "reason_code": pause["reason_code"]})
    settings["pauses"] = parsed_pauses

    send = raw["send"]
    _require(isinstance(send, dict) and set(send) == SEND_KEYS, "settings_send_keys")
    _require(isinstance(send["enabled"], bool), "settings_send_enabled")
    _require(isinstance(send["webhook_url"], str) and WEBHOOK_RE.fullmatch(send["webhook_url"]) is not None
             and PLACEHOLDER not in send["webhook_url"], "settings_send_url_invalid")
    header = send["auth_header_name"]
    _require(isinstance(header, str) and HEADER_RE.fullmatch(header) is not None
             and header.lower() not in RESERVED_HEADERS, "settings_send_header_invalid")
    target = send["secret_credential_target"]
    _require(isinstance(target, str) and CREDENTIAL_TARGET_RE.fullmatch(target) is not None
             and PLACEHOLDER not in target, "settings_send_target_invalid")
    timeout = send["timeout_seconds"]
    _require(isinstance(timeout, int) and not isinstance(timeout, bool) and 5 <= timeout <= 10,
             "settings_send_timeout_invalid")
    settings["send"] = dict(send)
    settings["proof"] = WriteProof.parse(raw["proof"], now) if "proof" in raw else None
    return settings


def load_settings(path: str | Path, now: datetime) -> dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        raise SettingsError("settings_unreadable") from None
    return parse_settings(raw, now)


# --------------------------------------------------------------------------------------------- #
# Reading (all read-only)
# --------------------------------------------------------------------------------------------- #

def task_query_script(task_path: str) -> str:
    """Read only: every task directly in ``task_path``. No other cmdlet may appear (static test)."""

    if TASK_PATH_RE.fullmatch(task_path) is None:  # also refuses quotes, so nothing can be injected
        raise ValueError("task_path")
    return (
        "$ErrorActionPreference = 'Stop'; "
        "$c = [Globalization.CultureInfo]::InvariantCulture; "
        "$rows = @(Get-ScheduledTask -TaskPath '%s' | ForEach-Object { "
        "$i = $_ | Get-ScheduledTaskInfo; "
        "[pscustomobject]@{ "
        "name = [string]$_.TaskName; "
        "state = [string]$_.State; "
        "last_run = $(if ($i.LastRunTime) { $i.LastRunTime.ToString('yyyy-MM-ddTHH:mm', $c) } else { $null }); "
        "last_result = [int64]$i.LastTaskResult "
        "} }); "
        "ConvertTo-Json -InputObject $rows -Compress"
    ) % task_path


def run_powershell(script: str, timeout: int) -> tuple[int, str]:
    shell = shutil.which("powershell")
    if shell is None:
        return 1, ""
    done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                          text=True, timeout=timeout, shell=False, check=False)
    return done.returncode, done.stdout


def read_tasks(task_path: str, runner: Callable[[str, int], tuple[int, str]] = run_powershell) -> list[dict[str, Any]] | None:
    """The tasks in the folder, or None when Task Scheduler could not be read."""

    try:
        code, out = runner(task_query_script(task_path), TASK_QUERY_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    if code != 0:
        return None
    try:
        rows = json.loads(out.strip() or "null")
    except ValueError:
        return None
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        return None
    tasks = []
    for row in rows:
        if not (isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("state"), str)):
            return None
        result = row.get("last_result")
        tasks.append({"name": row["name"], "state": row["state"],
                      "last_run": row.get("last_run") if isinstance(row.get("last_run"), str) else None,
                      "last_result": result if isinstance(result, int) and not isinstance(result, bool) else None})
    return tasks


def read_json_file(path: Path) -> dict[str, Any] | None:
    try:
        if path.stat().st_size > MAX_JSON_BYTES:
            return None
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def newest_zip_time(folder: str | Path) -> datetime | None:
    """The modification time of the newest finished ``*.zip`` file in ``folder`` or one level down (#325 rows 4 and
    10: the backup job puts each zip in its own dated subfolder), or None when the folder cannot be listed or holds
    none. An empty file is not a backup, and neither is a zip with anything beside it in its subfolder (row 11): the
    job deletes its source files only once the zip is complete, so a run that failed partway leaves both. Names,
    sizes and times only: no file is opened."""

    def entries(path: str | Path) -> list[os.DirEntry[str]]:
        try:
            with os.scandir(path) as found:
                return list(found)
        except OSError:
            return []  # a folder that cannot be listed adds nothing: no zip found at all is a WARN

    def stamp(item: os.DirEntry[str]) -> list[float]:
        try:
            if not (item.name.lower().endswith(".zip") and item.is_file(follow_symlinks=False)):
                return []
            info = item.stat(follow_symlinks=False)
        except OSError:
            return []
        return [info.st_mtime] if info.st_size else []

    stamps = []
    for item in entries(folder):
        try:
            is_folder = item.is_dir(follow_symlinks=False)
        except OSError:
            continue
        inside = entries(item.path) if is_folder else [item]
        stamps += stamp(inside[0]) if len(inside) == 1 else []
    return datetime.fromtimestamp(max(stamps), SGT) if stamps else None


def observe(settings: Mapping[str, Any], *, task_reader: Callable[[str], list[dict[str, Any]] | None] = read_tasks,
            json_reader: Callable[[Path], dict[str, Any] | None] = read_json_file,
            is_dir: Callable[[str], bool] = os.path.isdir,
            zip_reader: Callable[[str], datetime | None] = newest_zip_time) -> dict[str, Any]:
    stock, arap, sales = Path(settings["stock_folder"]), Path(settings["arap_folder"]), Path(settings["sales_folder"])
    return {
        "tasks": task_reader(settings["task_path"]),
        "stock_status": json_reader(stock / STATUS_FILE),
        "stock_manifest": json_reader(stock / MANIFEST_FILE),
        "arap_status": json_reader(arap / STATUS_FILE),
        "arap_manifest": json_reader(arap / MANIFEST_FILE),
        "sales_status": json_reader(sales / STATUS_FILE),
        "sales_manifest": json_reader(sales / MANIFEST_FILE),
        "mirror_status": json_reader(Path(settings["mirror_log_dir"]) / STATUS_FILE),
        "drive_root_ok": bool(is_dir(settings["drive_root"])),
        "n8n_backup_newest": zip_reader(settings["n8n_backup_folder"]),
        **{job.obs_key: job.read(settings, json_reader) for job in STATUS_FILE_JOBS},
        **({"proof_status": json_reader(Path(settings["proof"]["folder"]) / PROOF_FILE)}
           if settings.get("proof") else {}),
    }


# The reads that come through Google Drive for desktop, by the job that needs each (#325 row 2). The courier
# folder, the mirror log and the n8n backup folder are local to this PC, so a missing one is never retried.
DRIVE_READS = {"drive_folder": "drive_root_ok", "ac2_stock_export": "stock_status", "arap_export": "arap_status",
               "ac2_sales_export": "sales_status"}


def drive_read_missing(settings: Mapping[str, Any], obs: Mapping[str, Any]) -> bool:
    """A Drive read that a watched (``on``) job needs came back missing."""

    reads = dict(DRIVE_READS, **{job.job: job.obs_key for job in STATUS_FILE_JOBS if job.drive})
    return any(settings["expected"][job] == "on" and not obs[key] for job, key in reads.items())


def observe_with_retry(settings: Mapping[str, Any], observer: Callable[..., dict[str, Any]],
                       sleeper: Callable[[float], None]) -> dict[str, Any]:
    """One bounded retry (#325 row 2): when a Drive read a watched job needs is missing, wait DRIVE_RETRY_SECONDS
    and read everything once more; the second reading is judged, whatever it holds."""

    obs = observer(settings)
    if drive_read_missing(settings, obs):
        sleeper(DRIVE_RETRY_SECONDS)
        obs = observer(settings)
    return obs


def read_records(record_dir: str | Path, today: date,
                 json_reader: Callable[[Path], dict[str, Any] | None] = read_json_file) -> dict[str, dict[str, Any]]:
    """This checker's own records of the last 14 days before ``today``, by date."""

    records = {}
    for back in range(1, RECORD_LOOKBACK_DAYS + 1):
        day = (today - timedelta(days=back)).isoformat()
        record = json_reader(Path(record_dir) / ("health_%s.json" % day))
        if record and record.get("schema") == RECORD_SCHEMA and record.get("date") == day:
            records[day] = record
    return records


# --------------------------------------------------------------------------------------------- #
# Judging (pure)
# --------------------------------------------------------------------------------------------- #

def parse_time(value: Any) -> datetime | None:
    """ISO-8601 with an offset, or a naive local time (the server PC and the VM run on SGT)."""

    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SGT)
    if parsed.year < 2000:  # Task Scheduler's "never ran" date
        return None
    return parsed


def age_minutes(then: datetime | None, now: datetime) -> int | None:
    if then is None:
        return None
    return min(AGE_MAX, max(0, int((now - then).total_seconds() // 60)))


def _job(job: str, state: str, verdict: str, reasons: list[str] | None = None, *, age: int | None = None,
         exit_code: int | None = None, count: int | None = None, detail: str | None = None) -> dict[str, Any]:
    return {"job": job, "state": state, "verdict": verdict, "reasons": list(reasons or []), "since": None,
            "until": None, "pause_reason": None, "age_min": age, "exit": exit_code, "count": count, "detail": detail}


def is_detail_code(value: Any) -> bool:
    return isinstance(value, str) and DETAIL_RE.fullmatch(value) is not None and DIGITS_RE.search(value) is None


def is_whole(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _judged(job: str, reasons: list[str], *, detail: str | None = None, **figures: Any) -> dict[str, Any]:
    levels = REASONS[job]
    unique = list(dict.fromkeys(reasons))
    order = list(levels)
    unique.sort(key=lambda reason: (0 if levels[reason] == FAIL else 1, order.index(reason)))
    if not unique:
        return _job(job, "on", "OK", [], **figures)
    verdict = FAIL if levels[unique[0]] == FAIL else WARN
    kept = unique[:MAX_REASONS]
    # The detail goes out only with the one reason it explains, and only as a well-formed code.
    if not (DETAIL_REASONS.get(job) in kept and is_detail_code(detail)):
        detail = None
    return _job(job, "on", verdict, kept, detail=detail, **figures)


def judge_export(job: str, status: Mapping[str, Any] | None, manifest: Mapping[str, Any] | None,
                 now: datetime, limits: Mapping[str, int], prefix: str) -> dict[str, Any]:
    """The AC2 hourly stock export (prefix ``stock``) or the AR/AP aging export (prefix ``arap``)."""

    if status is None:
        return _judged(job, ["status_missing"])
    finished, started = parse_time(status.get("finished_at")), parse_time(status.get("started_at"))
    last = finished or started
    if last is None:
        return _judged(job, ["status_missing"])
    reasons = []
    age = age_minutes(last, now)
    if age > limits[prefix + "_fail_age"]:
        reasons.append("last_run_too_old")
    elif age > limits[prefix + "_warn_age"]:
        reasons.append("last_run_old")
    if status.get("status") != "success":
        manifest_time = parse_time((manifest or {}).get("finished_at"))
        if manifest_time is None:
            reasons.append("manifest_missing")
        elif age_minutes(manifest_time, now) > limits[prefix + "_manifest_fail_age"]:
            reasons.append("manifest_too_old")
        else:
            reasons.append("run_failed")
    if status.get("delivery_status") in DELIVERY_FAILURES:
        reasons.append("delivery_failed")
    if prefix == "arap":
        reasons += arap_step_reasons(status, now)
    if prefix == "stock":
        if status.get("daily_close_status") == "failed":
            reasons.append("daily_close_failed")
        # The analysis set failed, or only its purchasing (#292) or consignment (#197) block did: such a
        # failure still publishes the buying files, so it leaves analysis_failure_class null.
        if (status.get("analysis_failure_class") not in (None, "")
                or status.get("analysis_purchasing_status") == "failed"
                or status.get("analysis_consignment_status") == "failed"):
            reasons.append("analysis_failed")
        if finished is not None and started is not None:
            seconds = (finished - started).total_seconds()
            if seconds > limits["stock_fail_run_seconds"]:
                reasons.append("run_too_slow")
            elif seconds > limits["stock_warn_run_seconds"]:
                reasons.append("run_slow")
    return _judged(job, reasons, age=age)


def arap_step_reasons(status: Mapping[str, Any], now: datetime) -> list[str]:
    """The AR/AP export's tracker, weekly summary and AP due reminder failures (#321 accounts notices H)."""

    reasons = [codes[status[key]] for key, codes in ARAP_STEP_REASONS
               if isinstance(status.get(key), str) and status[key] in codes]
    if status.get("reminder_status") in REMINDER_RAN:
        yesterday = (now.astimezone(SGT).date() - timedelta(days=1)).isoformat()
        last = status.get("reminder_last_sent_day")
        if not (isinstance(last, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", last) and last >= yesterday):
            reasons.append("ap_reminder_missed")
    return reasons


def judge_sales_export(status: Mapping[str, Any] | None, manifest: Mapping[str, Any] | None, now: datetime,
                       limits: Mapping[str, int]) -> dict[str, Any]:
    """The nightly AC2 sales extract (#246 L8-D). The age is the sales manifest's data time
    (``as_of_local``, the SQL Server clock of the read): the manifest is written only by a good night
    that reached the finance folder, so its age alone covers a night that never ran (VM off, task
    disabled), failed or was not delivered. The status file adds why (``run_failed``,
    ``delivery_failed``)."""

    job = "ac2_sales_export"
    if status is None:
        return _judged(job, ["status_missing"])
    reasons = []
    age = age_minutes(parse_time((manifest or {}).get("as_of_local")), now)
    if age is None:
        reasons.append("data_missing")
    elif age > limits["sales_fail_age"]:
        reasons.append("data_too_old")
    elif age > limits["sales_warn_age"]:
        reasons.append("data_old")
    if status.get("status") != "success":
        reasons.append("run_failed")
    if status.get("delivery_status") in SALES_DELIVERY_FAILURES:
        reasons.append("delivery_failed")
    return _judged(job, reasons, age=age)


class SiteGiantOrders:
    """SiteGiant posts the Shopee, Lazada and Shopify orders into AutoCount as invoices (#520 row 11a). Judged from
    the sales manifest's ``data_checks.channel_last_invoice`` (when each channel's newest invoice was created): a
    channel is quiet when that is longer before the night read (``as_of_local``) than its own limit. A created time
    more than an hour after the read (a wrong clock) is no time at all (#520 row 16): it would hide a stop until that
    date. With no sales data, or data older than ``sales_warn_age``, nothing is checked: ``ac2_sales_export`` already
    reports that. While that export is paused or off, the job shows the export's state instead (FED_BY)."""

    job = "sitegiant_orders"
    max_ahead = timedelta(hours=1)
    channels = ("shopee", "lazada", "shopify")

    @classmethod
    def judge(cls, manifest: Mapping[str, Any] | None, now: datetime,
              limits: Mapping[str, int]) -> tuple[dict[str, Any], list[dict[str, Any]] | None]:
        """The job's entry and the event's ``quiet_channels``: one item per quiet channel, None = not checked."""

        manifest = manifest or {}
        read_at = parse_time(manifest.get("as_of_local"))
        age = age_minutes(read_at, now)
        if age is None or age > limits["sales_warn_age"]:
            return _judged(cls.job, []), None
        checks = manifest.get("data_checks")
        times = checks.get("channel_last_invoice") if isinstance(checks, dict) else None
        reasons, quiet = [], []
        for channel in cls.channels:
            last = parse_time(times.get(channel)) if isinstance(times, dict) else None
            if last is None or last - read_at > cls.max_ahead:
                reasons.append("channel_dates_missing")
            elif read_at - last > timedelta(minutes=limits[channel + "_quiet_age"]):
                reasons.append(channel + "_quiet")
                quiet.append({"channel": channel, "hours": age_minutes(last, read_at) // 60,
                              "last_on": last.astimezone(SGT).date().isoformat()})
        return _judged(cls.job, reasons), quiet


def judge_alert_route(job: str, status: Mapping[str, Any] | None) -> dict[str, Any]:
    """An export's alert route (``stock_alert_route`` or ``arap_alert_route``), from ``alert_status`` in
    that export's status file. A missing file is the export's FAIL, not this job's."""

    reason = ALERT_REASONS.get((status or {}).get("alert_status"))
    return _judged(job, [reason] if reason else [])


# --------------------------------------------------------------------------------------------- #
# Jobs judged from one codes-only status file (#268 R2)
# --------------------------------------------------------------------------------------------- #

class MemberRemovalsRules:
    """The closed status file of the hourly member removals task (``\\XB\\XB-MemberRemovals`` on the AC2 VM),
    written by ``directlocal/xb_member_removals_status.py`` after every run (schema
    ``xb.directlocal.member_removals.status.v1``; shared fake example
    ``tests/fixtures/member_removals_status.fake.fixture``). Default-deny: a file that is not exactly that
    shape is ``status_missing``, and an alert code the VM side did not know is counted there under ``unknown``,
    which is a run problem here. Only codes and counts are read; the file holds no member data."""

    schema = "xb.directlocal.member_removals.status.v1"
    keys = ("schema", "finished_at", "mode", "expire_write_enabled", "revoke_write_enabled", "result", "exit",
            "refusal_code", "run_stopped", "digest_ok", "runs_24h", "removals_24h", "open", "alerts_24h")
    results = ("completed", "completed_with_alerts", "refused", "stopped_at_limit", "no_answer", "crashed",
               "not_started")
    # A run that did not end with the tool's own answer: stopped at the wrapper's time limit, could not start,
    # ended without its result line, or exited with a code other than 0, 2 or 3.
    crashed = ("stopped_at_limit", "no_answer", "crashed", "not_started")
    # Per-member cases a person must look at (each raised once per member and problem by the tool).
    needs_person = ("expiry_unreadable", "member_no_unsupported", "active_flag_unexpected", "revoke_needs_person",
                    "revoke_member_changed", "revoke_link_voided", "refund_on_extend", "removal_held_released")
    # Run problems: the three known codes, plus `unknown` (an alert code the VM side did not know).
    run_alerts = ("clock_mismatch", "member_reads_capped", "writer_busy_again")
    # An unclear or held write: shown by `open` (writes_open) while it is still open, so not counted again.
    write_alerts = ("write_uncertain", "write_held", "restore_uncertain", "restore_held")
    surge = ("removal_surge",)
    alert_keys = needs_person + run_alerts + write_alerts + surge + ("unknown",)
    blocks = {"runs_24h": ("completed", "unfinished"), "removals_24h": ("expired", "revoked", "restored"),
              "open": ("uncertain", "held"), "alerts_24h": alert_keys}
    finished_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
    count_max = 10 ** 6
    exit_min, exit_max = -(2 ** 31), 2 ** 32 - 1

    _whole = staticmethod(is_whole)

    def valid(self, status: Any) -> bool:
        """Exactly the VM wrapper's contract (its check_status), else False."""

        if not (isinstance(status, dict) and set(status) == set(self.keys) and status["schema"] == self.schema):
            return False
        if not (isinstance(status["finished_at"], str) and self.finished_re.fullmatch(status["finished_at"])):
            return False
        if status["mode"] not in ("observe", "apply") or status["result"] not in self.results:
            return False
        if not all(status[key] is None or isinstance(status[key], bool)
                   for key in ("expire_write_enabled", "revoke_write_enabled")):
            return False
        if not self._whole(status["exit"], self.exit_min, self.exit_max):
            return False
        refused = status["result"] == "refused"
        if (status["exit"] == 2) != refused or (status["refusal_code"] is not None) != refused:
            return False
        if refused and not is_detail_code(status["refusal_code"]):
            return False
        stopped = status["run_stopped"]
        if stopped is not None and not (status["result"] in ("completed", "completed_with_alerts")
                                        and is_detail_code(stopped)):
            return False
        if not isinstance(status["digest_ok"], bool):
            return False
        for key, names in self.blocks.items():
            block = status[key]
            if not status["digest_ok"]:
                if block is not None:
                    return False
            elif not (isinstance(block, dict) and set(block) == set(names)
                      and all(self._whole(n, 0, self.count_max) for n in block.values())):
                return False
        return True

    def reasons(self, status: Mapping[str, Any], now: datetime) -> tuple[list[str], dict[str, Any]]:
        """The job's own reasons (the reader adds the age reasons) and its figures."""

        reasons: list[str] = []
        if status["result"] == "refused":
            reasons.append("run_refused")
        elif status["result"] in self.crashed:
            reasons.append("run_crashed")
        if status["run_stopped"] == STOP_FILE_CODE:
            reasons.append("paused_by_stop_file")
        if not status["digest_ok"]:
            # The 24-hour digest did not answer: nothing below can be judged, and that is a run problem.
            return reasons + ["run_problems"], {"detail": status["refusal_code"]}
        alerts = status["alerts_24h"]
        if status["open"]["uncertain"] or status["open"]["held"]:
            reasons.append("writes_open")
        people = sum(alerts[code] for code in self.needs_person)
        if people:
            reasons.append("needs_person")
        if status["runs_24h"]["unfinished"] or any(alerts[code] for code in self.run_alerts + ("unknown",)):
            reasons.append("run_problems")
        if any(alerts[code] for code in self.surge):
            reasons.append("removal_surge")
        return reasons, {"detail": status["refusal_code"], "count": min(people, COUNT_MAX) if people else None}


class CourierStatementsRules:
    """The closed status file of the courier statement downloader's daily run (``\\XB\\Courier Statements`` on
    this PC, 09:30), written by ``courier_statement_downloader/status.py`` into its state folder after every
    daily run (schema ``xb.courier_statements.status.v1``; shared fake example
    ``tests/fixtures/courier_statements_status.fake.fixture``). Default-deny: a file that is not exactly that
    shape, or whose exit status does not match its code, is ``status_missing``. While the downloader has a shared
    drive folder to copy to, its file is schema v2: v1 plus ``copies_waiting``, the filed months not copied yet.
    Only codes, a month and counts are read; the file holds no account, file name or portal text."""

    schema = "xb.courier_statements.status.v1"
    keys = ("schema", "finished_at", "action", "code", "exit", "keep_alive_only", "last_filed_month",
            "missed_months")
    schema_copy = "xb.courier_statements.status.v2"
    copy_code = "LL_COPY_FAILED"   # the portal step was fine, a copy failed: never without a waiting month
    actions = ("none", "download", "keep_alive", "latched")
    # Every result code of the downloader and its exit status (its errors.CODES; a test pins this copy).
    codes = {
        "LL_OK": 0, "LL_ALREADY_FILED": 0, "LL_NOTHING_DUE": 0, "LL_CONFIG_INVALID": 2, "LL_BROWSER_UNAVAILABLE": 2,
        "LL_SIGN_IN_NEEDED": 20, "LL_WRONG_ACCOUNT": 20, "LL_LAYOUT_DRIFT": 30, "LL_NOT_YET_AVAILABLE": 10,
        "LL_FILE_INVALID": 30, "LL_GUARD_BLOCKED": 30, "LL_DUPLICATE_CONFLICT": 30, "LL_RUN_IN_PROGRESS": 40,
        "LL_STATE_ERROR": 30, "LL_UNEXPECTED_ERROR": 30, "LL_COPY_FAILED": 30,
    }
    # The bot stopped and opens the portal again only after the owner signs in (one courier email says so).
    sign_in = ("LL_SIGN_IN_NEEDED", "LL_WRONG_ACCOUNT")
    # Stopped without filing (exit 30) or a set-up problem on this PC (exit 2): a builder looks.
    stopped_exits = (2, 30)
    # Last month's statement is looked for from the 2nd; still not filed after the 12th is a problem
    # (the downloader's own ALERT_AFTER_DAY).
    statement_due_after_day = 12
    finished_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
    month_re = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
    missed_max = 120

    def valid(self, status: Any) -> bool:
        """Exactly the downloader's StatusFile contract, else False."""

        if not isinstance(status, dict):
            return False
        copies = "copies_waiting" in status
        if not (set(status) == set(self.keys) | ({"copies_waiting"} if copies else set())
                and status["schema"] == (self.schema_copy if copies else self.schema)):
            return False
        if copies and not is_whole(status["copies_waiting"], 0, self.missed_max):
            return False
        if status["code"] == self.copy_code and not status.get("copies_waiting"):
            return False
        if not (isinstance(status["finished_at"], str) and self.finished_re.fullmatch(status["finished_at"])):
            return False
        if status["action"] not in self.actions or status["code"] not in self.codes:
            return False
        if not (is_whole(status["exit"], 0, 255) and status["exit"] == self.codes[status["code"]]):
            return False
        if not isinstance(status["keep_alive_only"], bool):
            return False
        last = status["last_filed_month"]
        if last is not None and not (isinstance(last, str) and self.month_re.fullmatch(last)):
            return False
        return is_whole(status["missed_months"], 0, self.missed_max)

    @staticmethod
    def previous_month(today: date) -> str:
        last = today.replace(day=1) - timedelta(days=1)
        return "%04d-%02d" % (last.year, last.month)

    def reasons(self, status: Mapping[str, Any], now: datetime) -> tuple[list[str], dict[str, Any]]:
        """The job's own reasons (the reader adds the age reasons) and its figures."""

        reasons: list[str] = []
        detail = None
        if status["exit"] in self.stopped_exits and status["code"] != self.copy_code:
            reasons.append("run_stopped")
            detail = status["code"].lower()
        today = now.astimezone(SGT).date()
        # Judged on the check day, not the run day, so a run that stopped writing still shows the month.
        # Not while the downloader is set to keep-alive visits only (live step L3): it downloads nothing then.
        if not status["keep_alive_only"] and today.day > self.statement_due_after_day:
            last = status["last_filed_month"]
            if last is None or last < self.previous_month(today):
                reasons.append("statement_missing")
        if status["code"] in self.sign_in:
            reasons.append("sign_in_needed")
        missed = status["missed_months"]
        if missed:
            reasons.append("months_missed")
        if status.get("copies_waiting"):
            reasons.append("copy_failed")
        return reasons, {"detail": detail, "count": missed or None}


class ApPosterRules:
    """The closed status file of the AP poster's VM task (``\\XB\\XB-APPoster`` on the AC2 VM, every 15 minutes),
    written by ``autocount-ap-poster/xb_ap_poster.py run --status-dir`` after every run (schema
    ``xb.ap_poster.status.v1``; shared fake example ``tests/fixtures/ap_poster_status.fake.fixture``, which the
    poster's own tests also check its writer against). Default-deny: a file that is not exactly that shape is
    ``status_missing``, and an attention code the poster did not know arrives counted under ``unknown``. Only codes,
    counts, flags and one date are read; the file holds no row id, supplier, invoice number, amount or path."""

    schema = "xb.ap_poster.status.v1"
    keys = ("schema", "finished_at", "book_live", "dry_run", "exit", "result", "attention", "login_hold", "rows")
    # The run's result and the poster exit codes it may carry (0 ok, 1 usage, 2 attention, 3 STOP file, 4 locked).
    results = {"ok": (0,), "attention": (2,), "stopped": (3,), "locked": (4,), "failed": (1, 2)}
    attention_codes = (
        "ac2_login_refused", "run_failed", "readback_mismatch", "undo_readback_mismatch", "posted_after_bridge_error",
        "more_than_one_pi_with_marker", "post_recovered_after_crash", "cancel_recovered_after_crash",
        "bridge_no_answer", "bridge_timeout", "bridge_output_unreadable", "post_unconfirmed",
        "autocount_build_not_qualified", "undo_failed", "undo_pi_not_ours", "undo_waiting_dry_run", "unknown",
    )
    # Each attention count is the number of runs in the 24 h before finished_at that raised the code (a failed run
    # counts under `run_failed`), so a daytime problem is still there at 07:30 after the clean runs that followed it.
    # Every attention code has one decision (`run_failed` is always FAIL). What AutoCount holds may not
    # be what was meant, or an undo did not happen: a person checks it (FAIL).
    fail_codes = {"readback_mismatch": "readback_mismatch", "undo_readback_mismatch": "readback_mismatch",
                  "posted_after_bridge_error": "posted_after_bridge_error",
                  "more_than_one_pi_with_marker": "more_than_one_pi_with_marker", "undo_failed": "undo_failed"}
    # An AutoCount call that went wrong, an AutoCount build the poster does not know, an undo of a PI it did not
    # post, or a code the poster did not know (WARN poster_problems).
    problem_codes = ("bridge_no_answer", "bridge_timeout", "bridge_output_unreadable", "post_unconfirmed",
                     "autocount_build_not_qualified", "undo_pi_not_ours", "unknown")
    # Healed or expected by itself: a refused login by day (the rows wait for the night retry; a refusal at the
    # night retry shows through login_hold), a post or cancel recovered after a crash, an undo waiting in a dry run.
    quiet_codes = ("ac2_login_refused", "post_recovered_after_crash", "cancel_recovered_after_crash",
                   "undo_waiting_dry_run")
    row_keys = ("held_auto", "held_new_tick", "waiting_login", "posted_24h", "dry_run")
    hold_keys = ("since", "night_failures")
    finished_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
    date_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    count_max = 10 ** 6

    def _counts(self, block: Any, names: tuple[str, ...]) -> bool:
        return (isinstance(block, dict) and set(block) == set(names)
                and all(is_whole(n, 0, self.count_max) for n in block.values()))

    def _date(self, value: Any) -> bool:
        if not (isinstance(value, str) and self.date_re.fullmatch(value)):
            return False
        try:
            date.fromisoformat(value)
        except ValueError:
            return False
        return True

    def valid(self, status: Any) -> bool:
        """Exactly the poster's status contract (its check_status), else False."""

        if not (isinstance(status, dict) and set(status) == set(self.keys) and status["schema"] == self.schema):
            return False
        if not (isinstance(status["finished_at"], str) and self.finished_re.fullmatch(status["finished_at"])):
            return False
        if not (isinstance(status["book_live"], bool) and isinstance(status["dry_run"], bool)):
            return False
        result = status["result"]
        if not (isinstance(result, str) and result in self.results and is_whole(status["exit"], 0, 255)
                and status["exit"] in self.results[result]):
            return False
        attention = status["attention"]
        if not self._counts(attention, self.attention_codes) or (result == "failed" and not attention["run_failed"]):
            return False
        rows, hold = status["rows"], status["login_hold"]
        if rows is None:
            if result not in ("locked", "failed"):  # only a run that never read its ledger leaves no rows
                return False
        elif not self._counts(rows, self.row_keys):
            return False
        if hold is None:
            return True
        return (rows is not None and isinstance(hold, dict) and set(hold) == set(self.hold_keys)
                and self._date(hold["since"]) and is_whole(hold["night_failures"], 0, self.count_max))

    def reasons(self, status: Mapping[str, Any], now: datetime) -> tuple[list[str], dict[str, Any]]:
        """The job's own reasons (the reader adds the age reasons) and its figures."""

        reasons: list[str] = []
        result, attention, hold = status["result"], status["attention"], status["login_hold"]
        if attention["run_failed"]:
            # The last run or another run of the last 24 h failed (a failed last run always counts itself). Also
            # while a login hold waits for the night (G2 S1 F4): a failed run is always a FAIL.
            reasons.append("run_failed")
        count = None
        if hold is not None:
            today = now.astimezone(SGT).date().isoformat()
            if hold["night_failures"]:
                # The night retry was refused too: licence full, or AutoCount left open overnight.
                reasons.append("login_refused_night")
                count = min(hold["night_failures"], COUNT_MAX)
            elif hold["since"] < today:
                # A night has passed since the refusal and the hold is still set: that night's run failed before
                # its login (G2 S1 F4) or did not run. Judged on the check day, not the run day.
                reasons.append("login_hold_overnight")
        reasons += [reason for code, reason in self.fail_codes.items() if attention[code]]
        if result == "stopped":
            reasons.append("stopped")
        elif result == "locked":
            reasons.append("poster_locked")
        if any(attention[code] for code in self.problem_codes):
            reasons.append("poster_problems")
        return reasons, {"count": count}


class ItemPosterRules:
    """The closed status file of the item poster's VM task (``\\XB\\XB-ItemPoster`` on the AC2 VM, every 15 minutes),
    written by ``autocount-item-poster/xb_item_poster.py`` at the end of every run (schema ``xb.item_poster.status.v1``;
    shared fake example ``tests/fixtures/item_poster_status.fake.fixture``, which the poster's own tests also check its
    writer against). Default-deny: a file that is not exactly that shape is ``status_missing``. It holds one result, one
    code and two flags; the poster's results file, which has cost prices, is never opened."""

    schema = "xb.item_poster.status.v1"
    keys = ("schema", "finished_at", "book_live", "dry_run", "result", "code")
    results = ("ok", "attention", "stopped")
    finished_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
    code_re = re.compile(r"^[a-z0-9_]{1,60}$")

    def valid(self, status: Any) -> bool:
        """Exactly the poster's status contract, else False."""

        if not (isinstance(status, dict) and set(status) == set(self.keys) and status["schema"] == self.schema):
            return False
        if not (isinstance(status["finished_at"], str) and self.finished_re.fullmatch(status["finished_at"])
                and isinstance(status["book_live"], bool) and isinstance(status["dry_run"], bool)):
            return False
        result, code = status["result"], status["code"]
        if result not in self.results:
            return False
        if code is None:
            return result != "attention"  # a run that needs a look says why
        return result != "ok" and isinstance(code, str) and bool(self.code_re.fullmatch(code)) and is_detail_code(code)

    def reasons(self, status: Mapping[str, Any], now: datetime) -> tuple[list[str], dict[str, Any]]:
        """The job's own reasons (the reader adds the age reasons); `detail` is the first problem of the run."""

        found = {"stopped": status["result"] == "stopped", "run_problem": status["code"] is not None}
        return [reason for reason, holds in found.items() if holds], {"detail": status["code"]}


class AutoSyncListRules:
    """The closed status file of the daily auto-sync list (``\\XB\\XB Auto-sync List`` on the AC2 VM, 06:55), written by
    ``scripts/autocount_auto_sync_list.py`` after every run (schema ``xb.ac2.auto_sync_list_status.v1``; shared fake
    example ``tests/fixtures/auto_sync_list_status.fake.fixture``, which the job's own tests also check its writer
    against). Default-deny: a file that is not exactly that shape is ``status_missing``. Codes, a day and counts only."""

    schema = "xb.ac2.auto_sync_list_status.v1"
    counts = ("in_stock", "no_stock", "no_item")
    keys = {"schema", "finished_at", "code", "exit", "list_of", "email", "source", *counts}
    # What the job says about its email. Not told: every one but the first two; after a failed run there was none to send.
    emails = ("sent", "nothing_to_tell", "disabled", "no_send", "send_failed", "secret_unavailable", "error", "run_failed")
    finished_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
    code_re = re.compile(r"^[a-z_]{1,40}$")

    def valid(self, status: Any) -> bool:
        """Exactly the job's own contract, else False."""

        if not (isinstance(status, dict) and set(status) == self.keys and status["schema"] == self.schema):
            return False
        if not (isinstance(status["finished_at"], str) and self.finished_re.fullmatch(status["finished_at"])
                and isinstance(status["code"], str) and self.code_re.fullmatch(status["code"])
                and is_whole(status["exit"], 0, 1) and (status["code"] == "ok") == (status["exit"] == 0)):
            return False
        if status["email"] not in self.emails or status["source"] not in ("fresh", "old", "unknown", None):
            return False
        # A run that read AutoCount has all its figures and the state of its source; a failed read has none of them.
        read = status["source"] is not None
        if not all(is_whole(status[key], 0, 999999) if read else status[key] is None for key in self.counts):
            return False
        if status["exit"] == 0 and (not read or status["list_of"] is None or status["email"] == "run_failed"):
            return False
        try:
            return status["list_of"] is None or date.fromisoformat(status["list_of"]).isoformat() == status["list_of"]
        except (TypeError, ValueError):
            return False

    def reasons(self, status: Mapping[str, Any], now: datetime) -> tuple[list[str], dict[str, Any]]:
        """The job's own reasons (the reader adds the age reasons). `count` is the age in days of the last good list, and
        None when there never was one."""

        found = {"run_failed": status["exit"] != 0,
                 "alert_send_failed": status["email"] not in ("sent", "nothing_to_tell", "run_failed")}
        days = None if status["list_of"] is None else (now.astimezone(SGT).date() - date.fromisoformat(status["list_of"])).days
        return [reason for reason, holds in found.items() if holds], {
            "detail": status["code"], "count": None if days is None else min(max(days, 0), COUNT_MAX)}


class TaskRunRules:
    """The closed did-it-run file of one VM job (#325 row 3): the member sync, member core, member tags or XT till
    status task on the AC2 VM, written by ``directlocal/xb_task_run_status.py`` after every run (schema
    ``xb.directlocal.task_run.status.v1``; shared fake example ``tests/fixtures/task_run_status.fake.fixture``, which
    the wrapper's own tests also check). Default-deny: a file that is not exactly that shape, or names another job,
    is ``status_missing``. Only the job, its closed codes and its times are read. The reader adds the age
    reasons; this adds the last run's result. A refused or crashed run already sends that job's own error email,
    so both are WARN here (they repeat each morning only while the last run still ends that way). ``busy`` (XT till
    status only, exit 0) is a run that found another command of the tool holding its ledger and did nothing (the
    hourly run of the hour before is stopped long before the next one). The next run tries again, so it is not a
    failed run (OK), until every run for about 3 hours was busy (``busy_since``): then ``ledger_held``. A finished
    run that the tool's STOP file ended (``run_stopped``) wrote nothing more: ``paused_by_stop_file`` (#325 row 13)."""

    schema = "xb.directlocal.task_run.status.v1"
    keys = ("schema", "job", "finished_at", "mode", "result", "exit", "refusal_code", "run_stopped", "busy_since")
    results = ("completed", "completed_with_alerts", "refused", "stopped_at_limit", "no_answer", "crashed",
               "not_started", "busy")
    failed = ("stopped_at_limit", "no_answer", "crashed", "not_started")
    busy_jobs = ("xt_till_status",)
    held_warn_minutes = 170  # 3 h of hourly runs, less 10 min because no run ends at exactly the same minute
    modes = {"member_sync": ("run",), "member_core": ("observe", "apply"), "member_tags": ("observe", "apply"),
             "xt_till_status": ("observe", "apply")}
    finished_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
    exit_min, exit_max = -(2 ** 31), 2 ** 32 - 1

    def __init__(self, job: str) -> None:
        self.job = job

    def valid(self, status: Any) -> bool:
        """Exactly the VM wrapper's contract (its check_status) for this job, else False."""

        if not (isinstance(status, dict) and list(status) == list(self.keys) and status["schema"] == self.schema
                and status["job"] == self.job):
            return False
        if not (isinstance(status["finished_at"], str) and self.finished_re.fullmatch(status["finished_at"])):
            return False
        if status["mode"] not in self.modes[self.job] or status["result"] not in self.results:
            return False
        if not is_whole(status["exit"], self.exit_min, self.exit_max):
            return False
        if status["result"] == "busy" and (self.job not in self.busy_jobs or status["exit"] != 0):
            return False
        since = status["busy_since"]
        if (since is not None) != (status["result"] == "busy"):
            return False
        if since is not None and not (isinstance(since, str) and self.finished_re.fullmatch(since)
                                      and parse_time(since) is not None and since <= status["finished_at"]):
            return False
        refused = status["result"] == "refused"
        if (status["exit"] == 2) != refused or (status["refusal_code"] is not None) != refused:
            return False
        if refused and not is_detail_code(status["refusal_code"]):
            return False
        stopped = status["run_stopped"]
        return stopped is None or (status["result"] in ("completed", "completed_with_alerts") and is_detail_code(stopped))

    def reasons(self, status: Mapping[str, Any], now: datetime) -> tuple[list[str], dict[str, Any]]:
        if status["result"] == "refused":
            return ["last_run_refused"], {}
        if status["result"] in self.failed:
            return ["last_run_failed"], {}
        if status["result"] == "busy":
            held = age_minutes(parse_time(status["busy_since"]), parse_time(status["finished_at"]))
            if held is not None and held >= self.held_warn_minutes:
                return ["ledger_held"], {"count": min(round(held / 60), 9999)}  # whole hours; n8n takes up to 10000
        return (["paused_by_stop_file"] if status["run_stopped"] == STOP_FILE_CODE else []), {}


class MarketplaceNetSalesRules:
    """The closed status file of the marketplace job (``\\XB\\Marketplace Net Sales`` on this PC, 06:15), written by
    ``scripts/marketplace_daily.py`` after every morning (schema ``xb.marketplace_daily.status.v1``). Default-deny: a
    file that is not exactly that shape is ``status_missing``. Codes, days and counts only."""

    schema = "xb.marketplace_daily.status.v1"
    keys = {"schema", "finished_at", "code", "exit", "failed_mornings", "good_set_of", "sign_in_needed", "emails_waiting",
            "old_files_left"}
    finished_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
    code_re = re.compile(r"^[a-z_]{1,40}$")
    # A visit is due every Monday: one week without a new set is a WARN on the second day after, two are a FAIL.
    good_set_warn_days, good_set_fail_days = 8, 15

    def valid(self, status: Any) -> bool:
        """Exactly the job's own contract, else False."""

        if not (isinstance(status, dict) and set(status) == self.keys and status["schema"] == self.schema):
            return False
        if not (isinstance(status["finished_at"], str) and self.finished_re.fullmatch(status["finished_at"])
                and isinstance(status["code"], str) and self.code_re.fullmatch(status["code"])):
            return False
        good = status["good_set_of"]
        if good is not None and (not isinstance(good, str) or self._day(good) is None):
            return False
        return (is_whole(status["exit"], 0, 3) and is_whole(status["failed_mornings"], 0, 9999)
                and is_whole(status["emails_waiting"], 0, 9999)
                and all(isinstance(status[key], bool) for key in ("sign_in_needed", "old_files_left")))

    @staticmethod
    def _day(text: str) -> date | None:
        try:
            return date.fromisoformat(text) if len(text) == 10 else None
        except ValueError:
            return None

    def reasons(self, status: Mapping[str, Any], now: datetime) -> tuple[list[str], dict[str, Any]]:
        """The job's own reasons (the reader adds the age reasons); `count` is how many days old the last good set is."""

        good = status["good_set_of"]
        days = None if good is None else min(max((now.astimezone(SGT).date() - self._day(good)).days, 0), COUNT_MAX)
        late = days is not None and ("good_set_too_old" if days > self.good_set_fail_days
                                     else "good_set_old" if days > self.good_set_warn_days else None)
        found = {"run_failed": status["exit"] != 0, "sign_in_needed": status["sign_in_needed"],
                 "alert_send_failed": status["emails_waiting"], "old_files_left": status["old_files_left"]}
        return [reason for reason, holds in found.items() if holds] + ([late] if late else []), {"detail": status["code"], "count": days}


class SalesChecksRules:
    """The closed status file of the nightly sales checks (``\\XB\\Sales Checks`` on this PC, 05:45), written by
    ``scripts/sales_checks_daily.py`` after every run (schema ``xb.sales_checks.status.v1``). Default-deny: a file that
    is not exactly that shape is ``status_missing``. Codes, days and counts only: no order number and no amount."""

    schema = "xb.sales_checks.status.v1"
    counts = ("orders", "to_put_right", "new_to_put_right", "not_explained", "new_not_explained", "lines_without_cost")
    keys = {"schema", "finished_at", "code", "exit", "list_of", "no_list_since", *counts}
    finished_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
    code_re = re.compile(r"^[a-z_]{1,40}$")
    # The Performance Hub uses the last good list for three days, then shows AutoCount's own Shopify sales again.
    list_days = 3

    def valid(self, status: Any) -> bool:
        """Exactly the job's own contract, else False."""

        if not (isinstance(status, dict) and set(status) == self.keys and status["schema"] == self.schema):
            return False
        if not (isinstance(status["finished_at"], str) and self.finished_re.fullmatch(status["finished_at"])
                and isinstance(status["code"], str) and self.code_re.fullmatch(status["code"])):
            return False
        if not (is_whole(status["exit"], 0, 3) and all(is_whole(status[key], 0, 999999) for key in self.counts)):
            return False
        if (status["list_of"] is None) == (status["no_list_since"] is None):
            return False  # the Hub has a list, or none since a day
        if status["list_of"] is None and status["exit"] == 0:
            return False  # a run that ended well made a list
        day = status["list_of"] or status["no_list_since"]
        try:
            return date.fromisoformat(day).isoformat() == day
        except (TypeError, ValueError):
            return False

    def reasons(self, status: Mapping[str, Any], now: datetime) -> tuple[list[str], dict[str, Any]]:
        """The job's own reasons (the reader adds the age reasons). `count` belongs to the first of these that holds: the
        days since the last good list, the new orders nobody can explain, the new orders to put right in AutoCount. It is
        None when the Performance Hub has no list at all. Then `no_list_since` says for how long."""

        days = (now.astimezone(SGT).date() - date.fromisoformat(status["list_of"] or status["no_list_since"])).days
        found = {"list_too_old": days > self.list_days, "run_failed": status["exit"] != 0,
                 "order_not_explained": days <= self.list_days and status["new_not_explained"] > 0}
        count = days if found["list_too_old"] else status["new_not_explained"] if found["order_not_explained"] else status["new_to_put_right"]
        return [reason for reason, holds in found.items() if holds], {
            "detail": status["code"], "count": None if status["list_of"] is None else min(count, COUNT_MAX)}


class MonthlyFilesRules:
    """The closed status file of the month job (``\\XB\\XB-MonthlyFiles`` on this PC, every 5 minutes by day and every 15
    minutes at night), written by ``scripts/marketplace_month_job.py`` after every run (schema
    ``xb.marketplace_month_job.status.v1``). Default-deny: a file that is not exactly that shape is ``status_missing``.
    Codes, a day and a count only."""

    schema = "xb.marketplace_month_job.status.v1"
    keys = {"schema", "finished_at", "code", "exit", "files_to_do", "reminder", "unsent_of"}
    finished_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
    codes = ("done", "stopped", "pc_problem", "internal_error")
    reminders = ("off", "nothing_missing", "not_yet", "sent", "failed")

    def valid(self, status: Any) -> bool:
        """Exactly the job's own contract, else False."""

        if not (isinstance(status, dict) and set(status) == self.keys and status["schema"] == self.schema):
            return False
        if not (isinstance(status["finished_at"], str) and self.finished_re.fullmatch(status["finished_at"])
                and status["code"] in self.codes and status["reminder"] in self.reminders):
            return False
        if not (is_whole(status["exit"], 0, 2) and (status["code"] == "done") == (status["exit"] < 2)):
            return False
        if status["files_to_do"] is not None and not is_whole(status["files_to_do"], 0, 9999):
            return False
        day = status["unsent_of"]
        try:
            return day is None or date.fromisoformat(day).isoformat() == day
        except (TypeError, ValueError):
            return False

    def reasons(self, status: Mapping[str, Any], now: datetime) -> tuple[list[str], dict[str, Any]]:
        """The job's own reasons (the reader adds the age reasons)."""

        found = {"run_failed": status["code"] != "done", "alert_send_failed": status["unsent_of"] is not None}
        return [reason for reason, holds in found.items() if holds], {"detail": status["code"]}


class MemberWatchRules:
    """The closed status file of the weekly member check (``\\XB\\XB-MemberWatch`` on the AC2 VM, Monday 06:20), written
    by ``directlocal/xb_member_watch_status.py`` (schema ``xb.directlocal.member_watch.status.v1``; shared fake example
    ``tests/fixtures/member_watch_status.fake.fixture``, which the job's own tests also check its writer against).
    Default-deny: a file that is not exactly that shape is ``status_missing``."""

    schema = "xb.directlocal.member_watch.status.v1"
    # The writer's closed lists (pinned by tests/test_xb_daily_health.py).
    differs = ("phone", "email", "name", "birthday", "nothing_same", "second_person")
    classes = ("backfill_claim_pair_unlinked", "backfill_legacy_needs_person", "backfill_member_linked_elsewhere",
               "backfill_member_no_phone_differs", "backfill_memberno_conflict", "backfill_no_name", "backfill_no_phone",
               "backfill_phone_invalid", "backfill_phone_on_multiple_records", "backfill_shared_phone",
               "backfill_signup_time_missing", "backfill_text_unstorable", "claim_unlinked_not_linked", "gap", "legacy_not_linked")
    max_listed = 10
    count_max = 10 ** 6
    list_max_age = 1440  # minutes: a list is in the first email after its run, so once
    comparison_max_hours = 36  # the member sync compares the pairs every morning at 05:00
    finished_re = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00")
    customer_re = re.compile(r"[0-9]{1,3}")
    member_re = re.compile(r"(?:[0-9A-Za-z]{3})?")

    def _whole(self, block: Mapping[str, Any], keys: tuple[str, ...]) -> bool:
        return all(is_whole(block[key], 0, self.count_max) for key in keys)

    def _pair(self, entry: Any) -> bool:
        return (isinstance(entry, dict) and set(entry) == {"customer", "member", "differs"}
                and isinstance(entry["customer"], str) and self.customer_re.fullmatch(entry["customer"]) is not None
                and isinstance(entry["member"], str) and self.member_re.fullmatch(entry["member"]) is not None
                and isinstance(entry["differs"], list) and entry["differs"] != []
                and entry["differs"] == [code for code in self.differs if code in entry["differs"]])

    def _pairs(self, block: Any) -> bool:
        return (isinstance(block, dict) and set(block) == {"compared_at", "compared", "misspelt_domains", "looked_at", "to_look_at", "listed"}
                and self._whole(block, ("compared", "misspelt_domains", "looked_at", "to_look_at"))
                and (block["compared_at"] is None or (isinstance(block["compared_at"], str) and UNTIL_RE.fullmatch(block["compared_at"]) is not None
                                                      and parse_time(block["compared_at"]) is not None))
                and isinstance(block["listed"], list) and len(block["listed"]) == min(block["to_look_at"], self.max_listed)
                and all(self._pair(entry) for entry in block["listed"]))

    def _count(self, block: Any) -> bool:
        return (isinstance(block, dict) and set(block) == {"customers", "to_look_at", "classes", "looked_at", "linked_twice"}
                and self._whole(block, ("customers", "to_look_at", "looked_at", "linked_twice"))
                and isinstance(block["classes"], dict) and set(block["classes"]) <= set(self.classes)
                and all(is_whole(number, 1, self.count_max) for number in block["classes"].values())
                and sum(block["classes"].values()) == block["to_look_at"])

    def valid(self, status: Any) -> bool:
        """Exactly the writer's own contract, else False."""

        if not (isinstance(status, dict) and set(status) == {"schema", "finished_at", "pairs_code", "pairs", "count_code", "count"}
                and status["schema"] == self.schema and isinstance(status["finished_at"], str)
                and self.finished_re.fullmatch(status["finished_at"]) and parse_time(status["finished_at"]) is not None
                and is_detail_code(status["pairs_code"]) and is_detail_code(status["count_code"])):
            return False
        return all(check(status[key]) if status[key + "_code"] == "ok" else status[key] is None
                   for key, check in (("pairs", self._pairs), ("count", self._count)))

    def reasons(self, status: Mapping[str, Any], now: datetime) -> tuple[list[str], dict[str, Any]]:
        """The job's own reasons (the reader adds the age reasons). ``comparison_old``: the 05:00 look has not compared
        the pairs, so the list of the pairs may be out of date or was never made."""

        failed = next((status[key] for key in ("count_code", "pairs_code") if status[key] != "ok"), None)
        found = []
        if failed is not None:
            found.append("run_failed")
        if status["pairs"] is not None:
            compared = parse_time(status["pairs"]["compared_at"])
            if compared is None or parse_time(status["finished_at"]) - compared > timedelta(hours=self.comparison_max_hours):
                found.append("comparison_old")
        return found, {"detail": failed}

    @classmethod
    def to_look_at(cls, entry: Mapping[str, Any], status: Any) -> dict[str, Any] | None:
        """The event's ``member_watch``: whom a person has to look at, in the first check after a run, so on Monday. None
        on every other day, and while the job is not on or its file cannot be used."""

        if entry["age_min"] is None or entry["age_min"] >= cls.list_max_age:  # only a job that is on has an age
            return None
        pairs, count = status["pairs"] or {}, status["count"] or {}
        return {"pairs": pairs.get("to_look_at", 0), "listed": [dict(pair) for pair in pairs.get("listed", [])],
                "customers": count.get("to_look_at", 0), "linked_twice": count.get("linked_twice", 0),
                "classes": [{"code": code, "count": count["classes"][code]} for code in cls.classes if code in count.get("classes", {})]}


class StatusFileJob:
    """A job judged from one closed, codes-only ``last_run_status.json`` that a VM task writes into its own
    Drive-synced folder (settings key ``folder_key``). The reader owns what every such job shares: the file is
    missing, unreadable or not the job's contract (FAIL ``status_missing``, judged alone), and the age of its
    ``finished_at`` (``last_run_old`` / ``last_run_too_old`` against the job's two thresholds). The job's
    ``rules`` own the rest: ``valid(status)`` and ``reasons(status, now)``. The folder may be Drive-synced from
    the VM (member removals) or local on this PC (courier statements). A later job of this kind (for example
    the member sync) is one more entry in STATUS_FILE_JOBS with its own rules object."""

    def __init__(self, job: str, folder_key: str, warn_key: str, fail_key: str, rules: Any, *,
                 drive: bool = True) -> None:
        self.job = job
        self.drive = drive  # the folder comes through Google Drive for desktop (#325 row 2: one re-read)
        self.folder_key = folder_key
        self.warn_key = warn_key
        self.fail_key = fail_key
        self.rules = rules
        self.obs_key = job + "_status"

    def read(self, settings: Mapping[str, Any],
             json_reader: Callable[[Path], dict[str, Any] | None]) -> dict[str, Any] | None:
        return json_reader(Path(settings[self.folder_key]) / STATUS_FILE)

    def judge(self, status: Any, now: datetime, limits: Mapping[str, int]) -> dict[str, Any]:
        if not self.rules.valid(status):
            return _judged(self.job, ["status_missing"])
        age = age_minutes(parse_time(status["finished_at"]), now)
        reasons = []
        if age is None or age > limits[self.fail_key]:
            reasons.append("last_run_too_old")
        elif age > limits[self.warn_key]:
            reasons.append("last_run_old")
        own, figures = self.rules.reasons(status, now)
        return _judged(self.job, reasons + own, age=age, **figures)


STATUS_FILE_JOBS = (
    StatusFileJob("member_removals", "removals_folder", "removals_warn_age", "removals_fail_age",
                  MemberRemovalsRules()),
    StatusFileJob("courier_statements", "courier_folder", "courier_warn_age", "courier_fail_age",
                  CourierStatementsRules(), drive=False),
    StatusFileJob("marketplace_net_sales", "marketplace_folder", "marketplace_warn_age", "marketplace_fail_age",
                  MarketplaceNetSalesRules(), drive=False),
    StatusFileJob("sales_checks", "sales_checks_folder", "sales_checks_warn_age", "sales_checks_fail_age",
                  SalesChecksRules(), drive=False),
    StatusFileJob("monthly_files", "monthly_files_folder", "monthly_files_warn_age", "monthly_files_fail_age",
                  MonthlyFilesRules(), drive=False),
    StatusFileJob("ap_poster", "ap_poster_folder", "ap_poster_warn_age", "ap_poster_fail_age", ApPosterRules()),
    StatusFileJob("item_poster", "item_poster_folder", "item_poster_warn_age", "item_poster_fail_age", ItemPosterRules()),
    StatusFileJob("auto_sync_list", "auto_sync_folder", "auto_sync_warn_age", "auto_sync_fail_age", AutoSyncListRules()),
    # #325 row 3: the VM jobs' did-it-run files.
    StatusFileJob("member_sync", "member_sync_folder", "member_sync_warn_age", "member_sync_fail_age",
                  TaskRunRules("member_sync")),
    StatusFileJob("member_core", "member_core_folder", "member_core_warn_age", "member_core_fail_age",
                  TaskRunRules("member_core")),
    StatusFileJob("member_tags", "member_tags_folder", "member_tags_warn_age", "member_tags_fail_age",
                  TaskRunRules("member_tags")),
    StatusFileJob("xt_till_status", "xt_till_status_folder", "xt_till_warn_age", "xt_till_fail_age",
                  TaskRunRules("xt_till_status")),
    StatusFileJob("member_watch", "member_watch_folder", "member_watch_warn_age", "member_watch_fail_age", MemberWatchRules()),
)


def judge_n8n_backup(newest: datetime | None, now: datetime, limits: Mapping[str, int]) -> dict[str, Any]:
    """The newest finished n8n backup zip on this PC (#325 row 4): missing or over 26 h old is a WARN."""

    if newest is None:
        return _judged("n8n_backup", ["backup_missing"])
    age = age_minutes(newest, now)
    return _judged("n8n_backup", ["backup_old"] if age > limits["n8n_backup_warn_age"] else [], age=age)


# --------------------------------------------------------------------------------------------- #
# The not-yet-proven list (#268, owner decision INT-AUT268-B4-DAILY, 18 Dec 2026)
# --------------------------------------------------------------------------------------------- #

PROOF_FILE = "write_proof_status.json"
PROOF_SCHEMA = "xb.directlocal.write_proof.status.v1"
# The write tools and their kinds, in email order: the VM proof writer's closed lists
# (directlocal/xb_write_proof_status.py TOOLS; pinned by tests/test_xb_daily_health.py).
PROOF_KINDS: dict[str, tuple[str, ...]] = {
    "member_core": ("upgrade", "extend"),
    "member_tags": ("add", "remove"),
    "member_removals": ("expire", "revoke", "restore"),
    "xt_till": ("limit_lowered", "limit_raised", "closed", "undo"),
}
PROOF_TOOLS = tuple(PROOF_KINDS)
PROOF_TOOL_READS = ("ok", "not_configured", "config_unreadable", "ledger_missing", "ledger_unreadable",
                    "ledger_not_recognised")
# Why a tool's proof cannot be read here: the whole file (missing, stale, not the contract), one of the writer's
# per-tool codes, or a ledger of the AutoCount test book (its writes are never proof).
PROOF_FILE_READS = ("file_missing", "file_stale", "file_invalid")
PROOF_READS = ("ok",) + PROOF_FILE_READS + PROOF_TOOL_READS[1:] + ("test_book",)
PROOF_MAX_TIMES = 20  # the writer keeps the newest 20 times per kind, so a rule asks for at most 20
PROOF_MAX_RULES = 6
PROOF_STALE_HOURS = (6, 2, 72)  # default, low, high: the writer runs hourly
CHECK_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
PROOF_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
PROOF_WRITTEN_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
# Default proof rules per tool (owner, 18 Dec 2026). A rule is either real read-back writes, {"kinds": [...],
# "min": n} (any of the kinds counts), or a hand check, {"check": code}, met only once the settings list it in the
# tool's checks_done (a step no ledger records, for example the tags runbook's T5 segment size check). Each tool
# needs at least one writes rule (hand checks alone are refused: see WriteProof.parse). A writes
# rule counts the writes at or after the tool's ``proof_from`` minute (default: its ``switched_on``; both null:
# every write).
PROOF_DEFAULT_RULES: dict[str, list[dict[str, Any]]] = {
    "member_core": [{"kinds": ["upgrade", "extend"], "min": 3}],
    "member_tags": [{"kinds": ["add"], "min": 1}, {"check": "tags_t4_normal_cap"},
                    {"check": "tags_t5_segment_check"}, {"kinds": ["remove"], "min": 1}],
    "member_removals": [{"kinds": ["expire"], "min": 1}, {"kinds": ["revoke"], "min": 1}],
    "xt_till": [{"kinds": ["limit_lowered"], "min": 1}],
}
PROOF_TOOL_KEYS = {"switched_on", "proof_from", "rules", "checks_done"}


class WriteProof:
    """The not-yet-proven list: each switched-on write tool whose proof is not met yet, from the VM proof
    writer's codes-only file. Default-deny: a file that is missing, older than ``stale_hours`` or not exactly the
    writer's contract makes every listed tool "can't read" (``file_*``); a tool the writer could not read, or a
    test-book ledger, is "can't read" with its own code. A tool is never dropped as proven unless its own
    ledger was read now and every rule is met. Pure: no I/O (``observe`` reads the file)."""

    @staticmethod
    def _rule(rule: Any, tool: str) -> dict[str, Any]:
        _require(isinstance(rule, dict), "settings_proof_rule_invalid")
        if set(rule) == {"check"}:
            _require(isinstance(rule["check"], str) and CHECK_RE.fullmatch(rule["check"]) is not None
                     and DIGITS_RE.search(rule["check"]) is None, "settings_proof_rule_invalid")
            return {"check": rule["check"]}
        _require(set(rule) == {"kinds", "min"}, "settings_proof_rule_invalid")
        kinds = rule["kinds"]
        _require(isinstance(kinds, list) and kinds and len(set(kinds)) == len(kinds)
                 and all(kind in PROOF_KINDS[tool] for kind in kinds), "settings_proof_rule_invalid")
        _require(is_whole(rule["min"], 1, PROOF_MAX_TIMES), "settings_proof_rule_invalid")
        return {"kinds": [kind for kind in PROOF_KINDS[tool] if kind in kinds], "min": rule["min"]}

    @staticmethod
    def _minute(value: Any, now: datetime) -> str | None:
        """A Singapore minute, never after this check (a later date would put a future day in the event, which
        the n8n workflow refuses as a whole: no email at all)."""

        if value is None:
            return None
        _require(isinstance(value, str) and UNTIL_RE.fullmatch(value) is not None, "settings_proof_time_invalid")
        try:
            at = datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=SGT)
        except ValueError:
            raise SettingsError("settings_proof_time_invalid") from None
        _require(at <= now, "settings_proof_time_invalid")
        return value

    @classmethod
    def parse(cls, raw: Any, now: datetime) -> dict[str, Any]:
        _require(isinstance(raw, dict) and set(raw) == {"folder", "stale_hours", "tools"}, "settings_proof_keys")
        folder = _absolute(raw["folder"], "settings_proof_folder_invalid")
        _, low, high = PROOF_STALE_HOURS
        _require(is_whole(raw["stale_hours"], low, high), "settings_proof_stale_hours_invalid")
        tools = raw["tools"]
        _require(isinstance(tools, dict) and tools and set(tools) <= set(PROOF_TOOLS), "settings_proof_tools_invalid")
        parsed = {}
        for tool in PROOF_TOOLS:
            if tool not in tools:
                continue
            entry = tools[tool]
            _require(isinstance(entry, dict) and set(entry) == PROOF_TOOL_KEYS, "settings_proof_tool_keys")
            rules = entry["rules"]
            if rules is None:
                rules = PROOF_DEFAULT_RULES[tool]
            _require(isinstance(rules, list) and 1 <= len(rules) <= PROOF_MAX_RULES, "settings_proof_rule_invalid")
            rules = [cls._rule(rule, tool) for rule in rules]
            # At least one writes rule: a tool of hand checks only, all done, would be listed with no needs when
            # the proof file cannot be read, and the n8n workflow refuses that event (HEALTH_PROOF): no email.
            _require(any("kinds" in rule for rule in rules), "settings_proof_rule_invalid")
            checks = [rule["check"] for rule in rules if "check" in rule]
            _require(len(set(checks)) == len(checks), "settings_proof_rule_invalid")
            done = entry["checks_done"]
            _require(isinstance(done, list) and len(set(done)) == len(done) and all(c in checks for c in done),
                     "settings_proof_checks_done_invalid")
            switched_on = cls._minute(entry["switched_on"], now)
            proof_from = cls._minute(entry["proof_from"], now)
            parsed[tool] = {"switched_on": switched_on, "proof_from": proof_from or switched_on, "rules": rules,
                            "checks_done": list(done)}
        return {"folder": folder, "stale_hours": raw["stale_hours"], "tools": parsed}

    # ---- the writer's file (a copy of its check_status: tests pin both to the shared fixture) ---- #

    @staticmethod
    def _valid_kind(block: Any) -> bool:
        if not (isinstance(block, dict) and list(block) == ["count", "first_at", "times"]):
            return False
        count, first, times = block["count"], block["first_at"], block["times"]
        if not (is_whole(count, 0, 10 ** 6) and isinstance(times, list) and len(times) == min(count, PROOF_MAX_TIMES)):
            return False
        if not (all(isinstance(t, str) and PROOF_TIME_RE.fullmatch(t) for t in times)
                and times == sorted(times, reverse=True)):
            return False
        if (first is None) != (count == 0):
            return False
        return first is None or (isinstance(first, str) and PROOF_TIME_RE.fullmatch(first) is not None
                                 and first <= times[-1])

    @classmethod
    def valid(cls, status: Any) -> bool:
        if not (isinstance(status, dict) and list(status) == ["schema", "written_at", "tools"]
                and status["schema"] == PROOF_SCHEMA):
            return False
        if not (isinstance(status["written_at"], str) and PROOF_WRITTEN_RE.fullmatch(status["written_at"])):
            return False
        tools = status["tools"]
        if not (isinstance(tools, dict) and list(tools) == list(PROOF_TOOLS)):
            return False
        for tool, entry in tools.items():
            if not (isinstance(entry, dict) and list(entry) == ["read", "book", "write_switch", "actions"]
                    and entry["read"] in PROOF_TOOL_READS):
                return False
            if entry["read"] != "ok":
                if not (entry["book"] is None and entry["write_switch"] is None and entry["actions"] is None):
                    return False
                continue
            if entry["book"] not in ("live", "test") or not (entry["write_switch"] is None
                                                             or isinstance(entry["write_switch"], bool)):
                return False
            actions = entry["actions"]
            if not (isinstance(actions, dict) and list(actions) == list(PROOF_KINDS[tool])
                    and all(cls._valid_kind(block) for block in actions.values())):
                return False
        return True

    # ---- judging ---- #

    @staticmethod
    def _needs(rules: list[dict[str, Any]], have_of: Callable[[dict[str, Any]], int | None],
               done: list[str]) -> list[dict[str, Any]]:
        needs = []
        for rule in rules:
            if "check" in rule:
                if rule["check"] not in done:
                    needs.append({"check": rule["check"]})
                continue
            have = have_of(rule)
            if have is None or have < rule["min"]:
                needs.append({"kinds": list(rule["kinds"]), "min": rule["min"], "have": have})
        return needs

    @staticmethod
    def _days(today: date, since: str | None) -> int | None:
        if since is None:
            return None
        return max(0, (today - date.fromisoformat(since)).days)

    @classmethod
    def judge(cls, proof: Mapping[str, Any], status: Any, now: datetime) -> list[dict[str, Any]]:
        """The event's ``proof`` list: one entry per listed tool that is not proven, in PROOF_TOOLS order."""

        today = now.date()
        if status is None:
            file_read = "file_missing"
        elif not cls.valid(status):
            file_read = "file_invalid"
        else:
            written = parse_time(status["written_at"])
            age = None if written is None else (now - written).total_seconds()
            file_read = "file_stale" if age is None or age > proof["stale_hours"] * 3600 or age < -3600 else None
            # A write dated after today (a wrong VM clock) is not proof, and a future day would make the n8n
            # workflow refuse the whole event: the file is not trusted at all.
            if file_read is None and any(
                    time[:10] > today.isoformat() for entry in status["tools"].values() if entry["actions"]
                    for block in entry["actions"].values() for time in block["times"] + [block["first_at"] or ""]):
                file_read = "file_invalid"
        listed = []
        for tool, rules in proof["tools"].items():
            on_day = rules["switched_on"][:10] if rules["switched_on"] else None
            entry = {"tool": tool, "read": "ok", "since": on_day, "days": cls._days(today, on_day),
                     "last_kind": None, "last_at": None, "needs": []}
            tool_status = None if file_read else status["tools"][tool]
            read = file_read or tool_status["read"]
            if read == "ok" and tool_status["book"] != "live":
                read = "test_book"
            if read != "ok":
                entry["read"] = read
                entry["needs"] = cls._needs(rules["rules"], lambda rule: None, rules["checks_done"])
                listed.append(entry)
                continue
            actions = tool_status["actions"]
            frm = rules["proof_from"]

            def have_of(rule: dict[str, Any]) -> int:
                if frm is None:
                    return sum(actions[kind]["count"] for kind in rule["kinds"])
                return sum(len([t for t in actions[kind]["times"] if t >= frm]) for kind in rule["kinds"])

            any_action = any(block["count"] for block in actions.values())
            if not (tool_status["write_switch"] is True or any_action or rules["switched_on"]):
                continue  # not switched on: nothing to prove yet
            needs = cls._needs(rules["rules"], have_of, rules["checks_done"])
            if not needs:
                continue  # proven: it leaves the list
            newest = max(((block["times"][0], kind) for kind, block in actions.items() if block["times"]),
                         default=None)
            firsts = [block["first_at"] for block in actions.values() if block["first_at"]]
            if entry["since"] is None and firsts:
                entry["since"] = min(firsts)[:10]
                entry["days"] = cls._days(today, entry["since"])
            if newest:
                entry["last_at"], entry["last_kind"] = newest[0][:10], newest[1]
            entry["needs"] = needs
            listed.append(entry)
        return listed


def _find_task(tasks: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    for task in tasks:
        if task["name"].casefold() == name.casefold():
            return task
    return None


def judge_task(job: str, name: str, tasks: list[dict[str, Any]] | None, now: datetime, warn_age: int,
               fail_age: int, mirror_status: Mapping[str, Any] | None = None) -> dict[str, Any]:
    if tasks is None:
        return _judged(job, ["task_query_failed"])
    task = _find_task(tasks, name)
    if task is None:
        return _judged(job, ["task_missing"])
    reasons = []
    if task["state"] == "Disabled":
        reasons.append("task_disabled")
    age = age_minutes(parse_time(task["last_run"]), now)
    if age is None or age > fail_age:
        reasons.append("last_run_too_old")
    elif age > warn_age:
        reasons.append("last_run_old")
    result = task["last_result"]
    exit_code = None
    if result is not None and result != 0 and result not in TASK_INFO_RESULTS:
        exit_code = result & EXIT_MAX
        if job == "energygrid_retention" and result == RETENTION_HELD:
            reasons.append("retention_held")
        elif job == "energygrid_retention" and result == RETENTION_REFUSED:
            reasons.append("retention_refused")
        elif job == "drive_mirror" and result in MIRROR_WARN_EXITS:
            reasons.append(MIRROR_WARN_EXITS[result])
        elif job == "drive_mirror" and result in MIRROR_FAIL_EXITS:
            reasons.append("mirror_failed")
        else:
            reasons.append("task_result_nonzero")
    if job == "drive_mirror" and (mirror_status or {}).get("status") == "running" and task["state"] != "Running":
        reasons.append("mirror_stuck_running")
    return _judged(job, reasons, age=age, exit_code=exit_code)


class ReportJob:
    """A report job of this PC (#292 row 52), judged from its task: did the run that was last due happen? `weekday`
    (0 is Monday) and `hour` None mean any day and every hour. A run counts from its start time, so a late one clears
    the miss. A run is due only once `grace` minutes have passed: Windows starts a task that it missed up to some
    minutes after the PC is back, and the hourly job may miss two runs in a row."""

    def __init__(self, job: str, *, minute: int, hour: int | None = None, weekday: int | None = None, grace: int = 60) -> None:
        self.job = job
        self.minute = minute
        self.hour = hour
        self.weekday = weekday
        self.grace = grace

    def due(self, now: datetime) -> datetime:
        """The start time of the newest run that should have happened by now."""

        latest = now.astimezone(SGT) - timedelta(minutes=self.grace)
        slot = latest.replace(minute=self.minute, second=0, microsecond=0)
        if self.hour is None:
            return slot if slot <= latest else slot - timedelta(hours=1)
        slot = slot.replace(hour=self.hour)
        if slot > latest:
            slot -= timedelta(days=1)
        return slot if self.weekday is None else slot - timedelta(days=(slot.weekday() - self.weekday) % 7)

    def last_day_not_on(self, records: Mapping[str, Mapping[str, Any]]) -> str:
        """The last morning on which this checker did not watch the job yet ("" when none is known). A run due up to
        the end of that day is not missed: the job was switched on later that day, or not at all."""

        days = []
        for day, kept in records.items():
            entries = [e for e in (kept.get("event") or {}).get("jobs") or [] if isinstance(e, dict)]
            own = next((e for e in entries if e.get("job") == self.job), {"state": "off"})
            if entries and own.get("state") in ("off", "not_installed"):
                days.append(day)
        return max(days, default="")

    def judge(self, name: str, tasks: list[dict[str, Any]] | None, now: datetime,
              records: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        if tasks is None:
            return _judged(self.job, ["task_query_failed"])
        task = _find_task(tasks, name)
        if task is None:
            return _judged(self.job, ["task_missing"])
        reasons = ["task_disabled"] if task["state"] == "Disabled" else []
        last, due = parse_time(task["last_run"]), self.due(now)
        if due.date().isoformat() > self.last_day_not_on(records) and (last is None or last < due):
            reasons.append("run_missed")
        result, exit_code = task["last_result"], None
        # "Running" beside a task that is not running is a run that was cut off (the PC lost power).
        cut_off = result == TASK_RUNNING and task["state"] != "Running"
        if result and (cut_off or result not in TASK_INFO_RESULTS):
            exit_code = result & EXIT_MAX
            monday = self.job == "restock_list" and result == RESTOCK_MONDAY_MISSED
            reasons.append("monday_missed" if monday else "task_result_nonzero")
        return _judged(self.job, reasons, age=age_minutes(last, now), exit_code=exit_code)


# The start times are the installers' own (a test compares them).
REPORT_JOBS = (
    ReportJob("sales_weekly", weekday=0, hour=9, minute=0),
    ReportJob("stock_issues_monthly", hour=9, minute=0),
    ReportJob("restock_list", minute=15, grace=120),
)


def judge_server_tasks(tasks: list[dict[str, Any]] | None, settings: Mapping[str, Any]) -> dict[str, Any]:
    if tasks is None:
        return _judged("server_tasks", ["task_query_failed"])
    known = {name.casefold() for name in list(settings["tasks"].values()) + settings["known_tasks"]}
    unknown = sum(1 for task in tasks if task["name"].casefold() not in known)
    return _judged("server_tasks", ["unknown_task"] if unknown else [], count=min(unknown, COUNT_MAX))


def judge_checker(records: Mapping[str, Mapping[str, Any]], today: date) -> dict[str, Any]:
    yesterday = records.get((today - timedelta(days=1)).isoformat())
    failed = bool(yesterday) and yesterday.get("send_status") == "failed"
    return _judged("checker", ["previous_send_failed"] if failed else [])


def _since(job: str, today: date, records: Mapping[str, Mapping[str, Any]]) -> str:
    """The first day of the current run of WARN/FAIL days for this job, from the checker's own
    records (consecutive days only; a missing record ends the run)."""

    since = today
    for back in range(1, RECORD_LOOKBACK_DAYS + 1):
        day = today - timedelta(days=back)
        record = records.get(day.isoformat())
        entries = ((record or {}).get("event") or {}).get("jobs") or []
        entry = next((e for e in entries if isinstance(e, dict) and e.get("job") == job), None)
        if not entry or entry.get("verdict") not in (WARN, FAIL):
            break
        since = day
    return since.isoformat()


def _not_watched(job: str, settings: Mapping[str, Any], now: datetime) -> dict[str, Any] | None:
    """The job's entry while the settings keep it off, not installed or paused (the longest pause), else None."""

    expected = settings["expected"][job]
    if expected != "on":
        return _job(job, expected, "NA")
    active = [p for p in settings["pauses"] if p["job"] == job and p["until"] > now]
    if not active:
        return None
    pause = max(active, key=lambda p: p["until"])
    return dict(_job(job, "paused", "NA"), until=pause["until"].strftime("%Y-%m-%dT%H:%M"),
                pause_reason=pause["reason_code"])


def judge(settings: Mapping[str, Any], obs: Mapping[str, Any], records: Mapping[str, Mapping[str, Any]],
          now: datetime) -> dict[str, Any]:
    """Build the closed ``xb.daily_health.v1`` event from the observations. Pure."""

    now = now.astimezone(SGT)
    today = now.date()
    limits = settings["thresholds"]
    tasks = obs["tasks"]
    names = settings["tasks"]
    sitegiant, quiet_channels = SiteGiantOrders.judge(obs["sales_manifest"], now, limits)
    judged = {
        "ac2_stock_export": judge_export("ac2_stock_export", obs["stock_status"], obs["stock_manifest"], now,
                                         limits, "stock"),
        "stock_alert_route": judge_alert_route("stock_alert_route", obs["stock_status"]),
        "arap_export": judge_export("arap_export", obs["arap_status"], obs["arap_manifest"], now, limits, "arap"),
        "arap_alert_route": judge_alert_route("arap_alert_route", obs["arap_status"]),
        "ac2_sales_export": judge_sales_export(obs["sales_status"], obs["sales_manifest"], now, limits),
        "sales_alert_route": judge_alert_route("sales_alert_route", obs["sales_status"]),
        "sitegiant_orders": sitegiant,
        "energygrid_daily_bills": judge_task("energygrid_daily_bills", names["energygrid_daily_bills"], tasks, now,
                                             limits["energygrid_bills_warn_age"], limits["energygrid_bills_fail_age"]),
        "energygrid_retention": judge_task("energygrid_retention", names["energygrid_retention"], tasks, now,
                                           limits["energygrid_retention_warn_age"],
                                           limits["energygrid_retention_fail_age"]),
        "drive_mirror": judge_task("drive_mirror", names["drive_mirror"], tasks, now, limits["mirror_warn_age"],
                                   limits["mirror_fail_age"], obs["mirror_status"]),
        **{job.job: job.judge(names[job.job], tasks, now, records) for job in REPORT_JOBS},
        "server_tasks": judge_server_tasks(tasks, settings),
        "checker": judge_checker(records, today),
        "drive_folder": _judged("drive_folder", [] if obs["drive_root_ok"] else ["folder_missing"]),
        "n8n_backup": judge_n8n_backup(obs["n8n_backup_newest"], now, limits),
        **{job.job: job.judge(obs[job.obs_key], now, limits) for job in STATUS_FILE_JOBS},
    }
    jobs = []
    for job in JOBS:
        entry = _not_watched(job, settings, now)
        if entry is None and job in FED_BY:
            source = _not_watched(FED_BY[job], settings, now)
            entry = dict(source, job=job) if source else None
        if entry is None and job in N8N_JOBS:
            entry = _job(job, "on", "N8N")
        elif entry is None:
            entry = judged[job]
            expired = [p for p in settings["pauses"]
                       if p["job"] == job and now - p["until"] <= timedelta(days=EXPIRED_PAUSE_LOOKBACK_DAYS)]
            if expired and entry["verdict"] != "OK":
                entry = _judged(job, ["pause_expired"] + entry["reasons"], age=entry["age_min"],
                                exit_code=entry["exit"], count=entry["count"], detail=entry["detail"])
            if entry["verdict"] != "OK":
                entry["since"] = _since(job, today, records)
        jobs.append(entry)

    notes = []
    by_job = {entry["job"]: entry for entry in jobs}
    stock, arap = by_job["ac2_stock_export"], by_job["arap_export"]
    if stock["state"] == "on" and arap["state"] == "on" and stock["age_min"] is not None \
            and arap["age_min"] is not None and min(stock["age_min"], arap["age_min"]) > limits["stock_fail_age"] \
            and abs(stock["age_min"] - arap["age_min"]) <= limits["vm_down_similar_age"]:
        notes.append("vm_or_drive_down")
    # When each missed run was due, one item per `run_missed` reason in the order of the jobs.
    missed_runs = [{"job": job.job, "due": job.due(now).strftime("%Y-%m-%dT%H:%M")} for job in REPORT_JOBS
                   if "run_missed" in by_job[job.job]["reasons"]]
    event = {"schema": EVENT_SCHEMA, "date": today.isoformat(), "checked_at": now.strftime("%Y-%m-%dT%H:%M+08:00"),
             "jobs": jobs, "notes": notes, "missed_runs": missed_runs,
             "quiet_channels": quiet_channels if by_job["sitegiant_orders"]["state"] == "on" else None}
    to_look_at = MemberWatchRules.to_look_at(by_job["member_watch"], obs["member_watch_status"])
    if to_look_at is not None:
        event["member_watch"] = to_look_at
    if settings.get("proof"):
        # INFO only: the list never changes a job's verdict (a tool's own problems are its own job's row).
        event["proof"] = WriteProof.judge(settings["proof"], obs.get("proof_status"), now)
    return event


def worst(event: Mapping[str, Any]) -> str:
    verdicts = {entry["verdict"] for entry in event["jobs"]}
    return FAIL if FAIL in verdicts else (WARN if WARN in verdicts else "OK")


# --------------------------------------------------------------------------------------------- #
# Sending and recording
# --------------------------------------------------------------------------------------------- #

class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # noqa: D401 - urllib hook
        return None


def post_event(url: str, headers: Mapping[str, str], body: bytes, timeout: int) -> int:
    """POST once: no proxy, no redirect, no retry. Returns the HTTP status; raises OSError when
    there is no answer. The response body is never read."""

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RefuseRedirect())
    request = urllib.request.Request(url, data=body, method="POST", headers=dict(headers))
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code
    with response:
        return response.status


class CredentialUnavailable(Exception):
    pass


def read_credential_bytes(target: str) -> bytes:
    """What Windows Credential Manager keeps for this generic credential (CredReadW). Only the
    value is returned; it is never printed, logged or written."""

    if os.name != "nt":
        raise CredentialUnavailable()
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR), ("LastWritten", FILETIME), ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    cred_read = advapi32.CredReadW
    cred_read.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
    cred_read.restype = wintypes.BOOL
    cred_free = advapi32.CredFree
    cred_free.argtypes = [ctypes.c_void_p]
    pointer = ctypes.POINTER(CREDENTIALW)()
    if not cred_read(target, 1, 0, ctypes.byref(pointer)):  # 1: CRED_TYPE_GENERIC
        raise CredentialUnavailable()
    try:
        return ctypes.string_at(pointer.contents.CredentialBlob, pointer.contents.CredentialBlobSize)
    finally:
        cred_free(pointer)


def read_credential_secret(target: str) -> str:
    """The secret of a credential that Windows' own tools wrote (UTF-16)."""

    try:
        secret = read_credential_bytes(target).decode("utf-16-le")
    except UnicodeDecodeError:
        raise CredentialUnavailable() from None
    if not secret:
        raise CredentialUnavailable()
    return secret


def send_event(event: Mapping[str, Any], send: Mapping[str, Any], *, cred_reader: Callable[[str], str],
               poster: Callable[[str, Mapping[str, str], bytes, int], int]) -> tuple[str, int | None, str | None]:
    """(send_status, http_status, send_error). Never raises."""

    try:
        secret = cred_reader(send["secret_credential_target"])
    except CredentialUnavailable:
        return "failed", None, "secret_unavailable"
    except Exception:  # noqa: BLE001 - any credential failure is one closed code
        return "failed", None, "secret_unavailable"
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT, send["auth_header_name"]: secret}
    body = json.dumps(event, separators=(",", ":"), sort_keys=True).encode("ascii")
    try:
        status = poster(send["webhook_url"], headers, body, send["timeout_seconds"])
    except OSError:
        return "failed", None, "no_answer"
    except Exception:  # noqa: BLE001 - never fail the task over the POST
        return "failed", None, "post_error"
    if 200 <= status < 300:
        return "posted", status, None
    return "failed", status, "http_status"


def record_name(day: str, *, manual: bool) -> str:
    """The day's record, or a test run's own file (#325 row 1: never the day's record, which read_records reads)."""

    return ("health_%s.manual.json" if manual else "health_%s.json") % day


def write_record(record_dir: str | Path, record: Mapping[str, Any], *, manual: bool = False) -> Path:
    folder = Path(record_dir)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / record_name(record["date"], manual=manual)
    handle, temp = tempfile.mkstemp(prefix=".health_", suffix=".tmp", dir=str(folder))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temp, target)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return target


def run(settings: Mapping[str, Any], now: datetime, *, no_send: bool, observer: Callable[..., dict[str, Any]] = observe,
        record_reader: Callable[..., dict[str, dict[str, Any]]] = read_records,
        cred_reader: Callable[[str], str] = read_credential_secret,
        poster: Callable[[str, Mapping[str, str], bytes, int], int] = post_event,
        sleeper: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    now = now.astimezone(SGT)
    records = record_reader(settings["record_dir"], now.date())
    event = judge(settings, observe_with_retry(settings, observer, sleeper), records, now)
    if no_send:
        send_status, http_status, send_error = "not_sent", None, None
    elif not settings["send"]["enabled"]:
        send_status, http_status, send_error = "disabled", None, None
    else:
        send_status, http_status, send_error = send_event(event, settings["send"], cred_reader=cred_reader,
                                                          poster=poster)
    record = {"schema": RECORD_SCHEMA, "date": event["date"], "checked_at": event["checked_at"], "event": event,
              "send_status": send_status, "http_status": http_status, "send_error": send_error}
    # A test run (--no-send) writes its own file: it never replaces the 07:30 record (#325 row 1, 18 Dec 2026).
    write_record(settings["record_dir"], record, manual=no_send)
    return record


def summary_line(record: Mapping[str, Any]) -> str:
    event = record["event"]
    return json.dumps({"date": event["date"], "worst": worst(event), "send_status": record["send_status"],
                       "jobs": {entry["job"]: entry["verdict"] for entry in event["jobs"]},
                       "notes": event["notes"]}, separators=(",", ":"))


def main(argv: list[str] | None = None, *, now: datetime | None = None, **hooks: Any) -> int:
    parser = argparse.ArgumentParser(description="Read-only daily health checker (#325).")
    parser.add_argument("command", choices=("check-settings", "run"))
    parser.add_argument("--config", required=True)
    parser.add_argument("--no-send", action="store_true",
                        help="a test run: judge and write health_<date>.manual.json (never the day's record); no POST")
    args = parser.parse_args(argv)
    now = (now or datetime.now(SGT)).astimezone(SGT)
    try:
        settings = load_settings(args.config, now)
    except SettingsError as exc:
        print(json.dumps({"ok": False, "code": exc.code}))
        return EXIT_SETTINGS
    if args.command == "check-settings":
        print(json.dumps({"ok": True}))
        return EXIT_OK
    try:
        record = run(settings, now, no_send=args.no_send, **hooks)
    except OSError:
        # The record folder could not be written. Nothing else is at stake; the n8n dead-man
        # reports a missing check at 08:15.
        print(json.dumps({"ok": False, "code": "record_write_failed"}))
        return EXIT_OK
    except Exception:  # noqa: BLE001 - fail safe: a bug never fails the task or prints a traceback
        # Anything unexpected (for example odd PowerShell output) still exits 0 with one closed code
        # and no detail, so no path or message reaches the task log. The dead-man reports the missing
        # check at 08:15.
        print(json.dumps({"ok": False, "code": "internal_error"}))
        return EXIT_OK
    print(summary_line(record))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
