"""Offline tests of the read-only daily health checker (#325 H1): settings, rules, pauses and
expiry, records, the one POST, privacy, and the installer dry run.

Nothing here reads Task Scheduler, Drive, Credential Manager or n8n: every reader and the poster are
replaced by fakes, and the installer runs only with -DryRun and a test-only task name. Fake data only.
"""

import copy
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import xb_daily_health as health  # noqa: E402

SCRIPT = ROOT / "scripts" / "xb_daily_health.py"
INSTALLER = ROOT / "scripts" / "install_daily_health_task.ps1"
EXAMPLE = ROOT / "config" / "daily_health.example.json"
RUNBOOK = ROOT / "docs" / "daily_health_check.md"
REMOVALS_FIXTURE = ROOT / "tests" / "fixtures" / "member_removals_status.fake.fixture"
COURIER_FIXTURE = ROOT / "tests" / "fixtures" / "courier_statements_status.fake.fixture"
COURIER_PACKAGE = ROOT / "courier-statement-downloader"
POSTER_FIXTURE = ROOT / "tests" / "fixtures" / "ap_poster_status.fake.fixture"
ITEM_POSTER_FIXTURE = ROOT / "tests" / "fixtures" / "item_poster_status.fake.fixture"
MEMBER_WATCH_FIXTURE = ROOT / "tests" / "fixtures" / "member_watch_status.fake.fixture"
AUTO_SYNC_FIXTURE = ROOT / "tests" / "fixtures" / "auto_sync_list_status.fake.fixture"
TASK_RUN_FIXTURE = ROOT / "tests" / "fixtures" / "task_run_status.fake.fixture"
PROOF_FIXTURE = ROOT / "tests" / "fixtures" / "write_proof_status.fake.fixture"
PROOF_WRITER = ROOT / "directlocal" / "xb_write_proof_status.py"
SGT = health.SGT
NOW = datetime(2026, 11, 19, 7, 30, tzinfo=SGT)  # a Thursday
SECRET = "FAKE-HEALTH-SECRET-0001"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def raw_settings(tmp, **overrides):
    raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    raw.update(record_dir=str(Path(tmp) / "records"), drive_root=str(Path(tmp) / "drive"),
               stock_folder=str(Path(tmp) / "drive" / "stock"), arap_folder=str(Path(tmp) / "drive" / "arap"),
               sales_folder=str(Path(tmp) / "drive" / "sales"), removals_folder=str(Path(tmp) / "drive" / "removals"),
               courier_folder=str(Path(tmp) / "courier" / "state"),
               marketplace_folder=str(Path(tmp) / "marketplace" / "daily"),
               sales_checks_folder=str(Path(tmp) / "sales_checks"),
               monthly_files_folder=str(Path(tmp) / "monthly_files"),
               ap_poster_folder=str(Path(tmp) / "drive" / "ap_poster"),
               item_poster_folder=str(Path(tmp) / "drive" / "item_queue" / "status"),
               auto_sync_folder=str(Path(tmp) / "drive" / "auto_sync"), mirror_log_dir=str(Path(tmp) / "mirror"),
               member_sync_folder=str(Path(tmp) / "drive" / "member_sync"),
               member_core_folder=str(Path(tmp) / "drive" / "member_core"),
               member_tags_folder=str(Path(tmp) / "drive" / "member_tags"),
               xt_till_status_folder=str(Path(tmp) / "drive" / "xt_till_status"),
               member_watch_folder=str(Path(tmp) / "drive" / "member_watch"),
               n8n_backup_folder=str(Path(tmp) / "n8n_backups"))
    raw["tasks"] = {"energygrid_daily_bills": "Example Bills Task", "energygrid_retention": "Example Retention Task",
                    "drive_mirror": "XB Drive Mirror of main (weekly)", "checker": "XB-DailyHealth",
                    "sales_weekly": "XB-SalesWeekly", "stock_issues_monthly": "XB-StockIssuesMonthly",
                    "restock_list": "XB-RestockList"}
    raw["send"] = dict(raw["send"], webhook_url="http://127.0.0.1:5678/webhook/test-health-path-0001",
                       secret_credential_target="XB test health target")
    # The optional proof block (#268) only where a test passes one: the other tests keep the event as before.
    raw.pop("proof")
    raw.update(overrides)
    return raw


def settings(tmp="C:\\fake-root", **overrides):
    return health.parse_settings(raw_settings(tmp, **overrides), NOW)


def task(name, state="Ready", last_run="2026-11-18T11:30", last_result=0):
    return {"name": name, "state": state, "last_run": last_run, "last_result": last_result}


def healthy_obs():
    return {
        "tasks": [task("Example Bills Task"), task("Example Retention Task", last_run="2026-11-18T19:30"),
                  task("XB Drive Mirror of main (weekly)", last_run="2026-11-15T03:00"),
                  task("XB-DailyHealth", state="Running", last_run="2026-11-19T07:30", last_result=0x41301),
                  # #292 row 52: Monday's last run, yesterday's last run and this morning's 07:15 run.
                  task("XB-SalesWeekly", last_run="2026-11-16T12:00"),
                  task("XB-StockIssuesMonthly", last_run="2026-11-18T12:00"),
                  task("XB-RestockList", last_run="2026-11-19T07:15")],
        "stock_status": {"status": "success", "started_at": "2026-11-19T07:00:05+08:00",
                         "finished_at": "2026-11-19T07:03:10+08:00", "delivery_status": "handed_to_drive_sync_folder",
                         "daily_close_status": "not_due", "analysis_failure_class": None, "alert_status": "no_alert"},
        "stock_manifest": {"finished_at": "2026-11-19T07:03:09+08:00"},
        "arap_status": {"status": "success", "started_at": "2026-11-19T06:30:04+08:00",
                        "finished_at": "2026-11-19T06:31:00+08:00", "delivery_status": "handed_to_drive_sync_folder"},
        "arap_manifest": {"finished_at": "2026-11-19T06:31:00+08:00"},
        # The nightly sales extract (02:40) as it writes its finance folder: the manifest has no
        # finished_at, only the data time as_of_local (naive SGT, the SQL Server clock).
        "sales_status": {"status": "success", "started_at": "2026-11-19T02:40:01.990825+08:00",
                         "finished_at": "2026-11-19T02:40:11.192742+08:00", "as_of_local": "2026-11-19T02:40:02",
                         "delivery_status": "handed_to_drive_sync_folder", "alert_status": "disabled"},
        "sales_manifest": {"status": "success", "started_at": "2026-11-19T02:40:01.990825+08:00",
                           "as_of_local": "2026-11-19T02:40:02",
                           # #520 row 11a: when each SiteGiant channel's newest invoice was created.
                           "data_checks": {"channel_last_invoice": {
                               "shopee": "2026-11-18T22:10:00", "lazada": "2026-11-18T15:00:00",
                               "shopify": "2026-11-18T19:45:00"}}},
        "mirror_status": {"status": "ok"},
        "drive_root_ok": True,
        # The member removals wrapper's status file after the 07:10 hourly run (the R1 shared fixture).
        "member_removals_status": removals_status(),
        # The courier downloader's status file after yesterday's 09:30 daily run (the shared fixture).
        "courier_statements_status": courier_status(),
        # The marketplace job's status file after this morning's 06:15 run.
        "marketplace_net_sales_status": marketplace_status(),
        # The sales checks' status file after this morning's 05:45 run.
        "sales_checks_status": sales_checks_status(),
        "monthly_files_status": monthly_files_status(),
        # The AP poster's status file after its 07:20 run (the shared fixture as a clean run, no hold).
        "ap_poster_status": poster_status(),
        # The item poster's status file after its 07:27 run (the shared fixture).
        "item_poster_status": item_poster_status(),
        # The auto-sync list's status file after its 06:55 run (the shared fixture, moved to this day).
        "auto_sync_list_status": auto_sync_status(),
        # #325 row 3: the VM jobs' did-it-run files (the shared fixture): the member sync and member core after
        # their 07:15 runs, the member tags after its 06:11 run, the XT till status after last night's 22:20 run.
        "member_sync_status": task_run_status("member_sync", "2026-11-19T07:15:40+08:00", mode="run"),
        "member_core_status": task_run_status("member_core", "2026-11-19T07:16:02+08:00"),
        "member_tags_status": task_run_status("member_tags", "2026-11-19T06:11:42+08:00"),
        "xt_till_status_status": task_run_status("xt_till_status", "2026-11-18T22:21:09+08:00"),
        # The weekly member check's status file after Monday's 06:20 run (the shared fixture, moved to this week).
        "member_watch_status": member_watch_status(),
        # #325 row 4: the newest n8n backup zip, written at 03:03 by the backup task.
        "n8n_backup_newest": datetime(2026, 11, 19, 3, 3, tzinfo=SGT),
    }


def task_run_status(job, finished_at, **changes):
    """The shared did-it-run fixture (the VM task-run wrapper's exact contract) for one job."""

    return dict(json.loads(TASK_RUN_FIXTURE.read_text(encoding="utf-8")), job=job, finished_at=finished_at, **changes)


def member_watch_status(day="2026-11-16", **changes):
    """The shared fixture, moved to a day: what directlocal/xb_member_watch_status.py writes after a good run."""

    good = json.loads(MEMBER_WATCH_FIXTURE.read_text(encoding="utf-8"))
    good.update(finished_at=day + "T06:21:40+08:00", pairs=dict(good["pairs"], compared_at=day + "T05:00"))
    return {**good, **changes}


def item_poster_status(**changes):
    """The shared fixture: what autocount-item-poster/xb_item_poster.py writes at the end of a run without a problem."""

    return {**json.loads(ITEM_POSTER_FIXTURE.read_text(encoding="utf-8")), **changes}


def auto_sync_status(**changes):
    """The shared fixture, moved to this morning: what scripts/autocount_auto_sync_list.py writes after a good run."""

    return {**json.loads(AUTO_SYNC_FIXTURE.read_text(encoding="utf-8")), "finished_at": "2026-11-19T06:55:11+08:00", "list_of": "2026-11-19", **changes}


def marketplace_status(**changes):
    """What scripts/marketplace_daily.py writes on a morning without a visit; the last one was on Monday."""

    return {"schema": "xb.marketplace_daily.status.v1", "finished_at": "2026-11-19T06:15:20+08:00", "code": "nothing_due", "exit": 0,
            "failed_mornings": 0, "good_set_of": "2026-11-16", "sign_in_needed": False, "emails_waiting": 0, "old_files_left": False, **changes}


def sales_checks_status(**changes):
    """What scripts/sales_checks_daily.py writes on a normal morning."""

    return {"schema": "xb.sales_checks.status.v1", "finished_at": "2026-11-19T05:45:00+08:00", "code": "done", "exit": 0, "list_of": "2026-11-19",
            "no_list_since": None, "orders": 12, "to_put_right": 9, "new_to_put_right": 0, "not_explained": 0, "new_not_explained": 0, "lines_without_cost": 1, **changes}


def monthly_files_status(**changes):
    """What scripts/marketplace_month_job.py writes on a morning with two files missing, before the email of the day."""

    return {"schema": "xb.marketplace_month_job.status.v1", "finished_at": "2026-11-19T07:25:12+08:00", "code": "done", "exit": 0,
            "files_to_do": 2, "reminder": "not_yet", "unsent_of": None, **changes}


def courier_status(**changes):
    """The shared courier fixture (the downloader's StatusFile contract): yesterday's 09:31 run, October filed,
    changed by top-level keys."""

    return dict(json.loads(COURIER_FIXTURE.read_text(encoding="utf-8")), **changes)


def removals_status(**changes):
    """The shared R1 fixture (the VM wrapper's exact contract), finished at 07:10 on the check day, changed by
    top-level keys or, for a digest block, ``<block>__<key>=n`` (for example ``open__held=1``)."""

    status = json.loads(REMOVALS_FIXTURE.read_text(encoding="utf-8"))
    status["finished_at"] = "2026-11-19T07:10:04+08:00"
    for key, value in changes.items():
        if "__" in key:
            block, name = key.split("__")
            status[block][name] = value
        else:
            status[key] = value
    return status


def record(day, verdicts, send_status="posted"):
    jobs = [{"job": job, "verdict": verdict} for job, verdict in verdicts.items()]
    return {"schema": health.RECORD_SCHEMA, "date": day, "event": {"jobs": jobs}, "send_status": send_status}


def entry(event, job):
    return next(e for e in event["jobs"] if e["job"] == job)


def judge(obs=None, records=None, now=NOW, **overrides):
    return health.judge(settings(**overrides), obs or healthy_obs(), records or {}, now)


class SettingsTests(unittest.TestCase):
    def test_example_is_complete_but_refused_until_its_placeholders_are_set(self):
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(set(raw) - {"_comment"}, health.SETTINGS_KEYS | health.OPTIONAL_SETTINGS_KEYS)
        self.assertEqual(set(raw["expected"]), set(health.JOBS))
        self.assertEqual(set(raw["thresholds"]), set(health.THRESHOLDS))
        for name, value in raw["thresholds"].items():
            self.assertEqual(value, health.THRESHOLDS[name][0], name)
        # Brief, 18 Nov 2026: the AR/AP hourly task is registered, so V6 starts `on`.
        self.assertEqual(raw["expected"]["arap_export"], "on")
        for job in ("member_tags", "simba_intake"):
            self.assertEqual(raw["expected"][job], "not_installed", job)
        with self.assertRaises(health.SettingsError) as caught:
            health.parse_settings(raw, NOW)
        self.assertEqual(caught.exception.code, "settings_drive_root_invalid")

    def test_fake_complete_settings_are_accepted(self):
        parsed = settings()
        self.assertEqual(parsed["thresholds"]["stock_fail_age"], 180)
        self.assertEqual(parsed["send"]["timeout_seconds"], 10)

    def test_every_broken_value_has_its_own_code(self):
        def bad(code, mutate):
            raw = raw_settings("C:\\fake-root")
            mutate(raw)
            with self.subTest(code=code):
                with self.assertRaises(health.SettingsError) as caught:
                    health.parse_settings(raw, NOW)
                self.assertEqual(caught.exception.code, code)

        bad("settings_keys", lambda r: r.update(extra=1))
        bad("settings_schema", lambda r: r.update(schema="xb.daily_health.settings.v0"))
        bad("settings_record_dir_invalid", lambda r: r.update(record_dir="records"))
        bad("settings_record_dir_invalid", lambda r: r.update(record_dir="\\\\server\\share\\x"))
        bad("settings_task_path_invalid", lambda r: r.update(task_path="\\XB'; Stop-Computer; '\\"))
        bad("settings_tasks_keys", lambda r: r["tasks"].pop("checker"))
        bad("settings_task_name_invalid", lambda r: r["tasks"].update(checker="REPLACE-WITH-X"))
        bad("settings_known_tasks_invalid", lambda r: r.update(known_tasks=["bad;name"]))
        bad("settings_expected_keys", lambda r: r["expected"].pop("checker"))
        bad("settings_expected_value", lambda r: r["expected"].update(checker="maybe"))
        bad("settings_thresholds_keys", lambda r: r["thresholds"].update(unknown=1))
        bad("settings_threshold_invalid", lambda r: r["thresholds"].update(stock_warn_age=5))
        bad("settings_threshold_order", lambda r: r["thresholds"].update(stock_warn_age=200, stock_fail_age=180))
        bad("settings_pause_job", lambda r: r.update(pauses=[{"job": "x", "until": "2026-11-20T18:00",
                                                              "reason_code": "sitting"}]))
        bad("settings_pause_reason", lambda r: r.update(pauses=[{"job": "checker", "until": "2026-11-20T18:00",
                                                                 "reason_code": "because"}]))
        bad("settings_pause_until", lambda r: r.update(pauses=[{"job": "checker", "until": "2026-11-20 18:00",
                                                                "reason_code": "sitting"}]))
        bad("settings_pause_too_long", lambda r: r.update(pauses=[{"job": "checker", "until": "2026-11-26T08:00",
                                                                   "reason_code": "sitting"}]))
        # The secret travels in the request: the webhook must be loopback, plain http, /webhook/ only.
        for url in ("https://n8n.example.com/webhook/test-health-path-0001",
                    "http://192.168.1.20:5678/webhook/test-health-path-0001",
                    "http://127.0.0.1:5678/webhook-test/test-health-path-0001",
                    "http://127.0.0.1:5678/webhook/REPLACE-WITH-PRIVATE-PATH",
                    "http://127.0.0.1.example.com:5678/webhook/test-health-path-0001"):
            bad("settings_send_url_invalid", lambda r, url=url: r["send"].update(webhook_url=url))
        bad("settings_send_header_invalid", lambda r: r["send"].update(auth_header_name="Content-Type"))
        bad("settings_send_target_invalid", lambda r: r["send"].update(secret_credential_target="REPLACE-WITH-X"))
        bad("settings_send_timeout_invalid", lambda r: r["send"].update(timeout_seconds=30))

    def test_member_sync_summary_is_not_a_job_any_more(self):
        # Owner, 6 Dec 2026: the member-sync daily summary is out of the health check. Settings that still
        # name it (the live file before its edit) are refused loudly rather than half-read.
        self.assertNotIn("member_sync_summary", health.JOBS)
        self.assertNotIn("member_sync_summary", health.N8N_JOBS)
        self.assertNotIn("member_sync_summary", health.REASONS)
        self.assertEqual(health.N8N_JOBS, ("n8n_workflows", "simba_intake", "item_import", "website_checks"))
        legacy = raw_settings("C:\\fake-root")
        legacy["expected"]["member_sync_summary"] = "on"
        with self.assertRaises(health.SettingsError) as caught:
            health.parse_settings(legacy, NOW)
        self.assertEqual(caught.exception.code, "settings_expected_keys")
        paused = raw_settings("C:\\fake-root", pauses=[{"job": "member_sync_summary", "until": "2026-11-20T18:00",
                                                        "reason_code": "sitting"}])
        with self.assertRaises(health.SettingsError) as caught:
            health.parse_settings(paused, NOW)
        self.assertEqual(caught.exception.code, "settings_pause_job")

    def test_a_pause_up_to_seven_days_ahead_is_accepted(self):
        parsed = settings(pauses=[{"job": "checker", "until": "2026-11-26T07:30", "reason_code": "vm_work"}])
        self.assertEqual(parsed["pauses"][0]["until"], datetime(2026, 11, 26, 7, 30, tzinfo=SGT))


class RuleTests(unittest.TestCase):
    def test_a_healthy_morning_is_all_ok_and_n8n_jobs_are_left_to_n8n(self):
        event = judge()
        # 18 jobs: every job but the member-sync daily summary (owner, 6 Dec 2026), plus the nightly sales
        # extract and its alert route (#246 L8-D), plus the member removals task (#268 R2), plus the courier
        # statement downloader (#342 S2), plus the AP poster (#117 AUTOPOST S3), plus the member sync, member core
        # and XT till status did-it-run checks and the n8n backup age (#325 rows 3 and 4), plus the SiteGiant
        # orders into AutoCount (#520 row 11a), plus the three report jobs of this PC (#292 row 52) the
        # marketplace job (#520 row 90) and the sales checks (#520 row 98), plus the website checks (#325 row 49), plus the item
        # poster and the item import workflows (#546 row 64), plus the auto-sync list (#546 rows 3, 82 and 85), plus the
        # weekly member check (#268 rows 145 and 185), plus the month job (#520 row 224): 34 jobs.
        self.assertEqual([e["job"] for e in event["jobs"]], [
            "member_sync", "member_core", "member_tags", "member_removals", "xt_till_status", "member_watch", "ac2_stock_export",
            "stock_alert_route", "arap_export", "arap_alert_route", "ac2_sales_export", "sales_alert_route",
            "sitegiant_orders", "ap_poster", "item_poster", "auto_sync_list", "sales_weekly", "stock_issues_monthly", "restock_list", "marketplace_net_sales",
            "sales_checks", "monthly_files", "energygrid_daily_bills", "energygrid_retention", "courier_statements", "drive_mirror", "n8n_backup",
            "n8n_workflows", "simba_intake", "item_import", "website_checks", "server_tasks", "checker", "drive_folder"])
        self.assertEqual(event["schema"], "xb.daily_health.v1")
        self.assertEqual((event["date"], event["checked_at"]), ("2026-11-19", "2026-11-19T07:30+08:00"))
        self.assertEqual([e["job"] for e in event["jobs"]], list(health.JOBS))
        self.assertEqual(event["notes"], [])
        for e in event["jobs"]:
            with self.subTest(job=e["job"]):
                if e["job"] in ("member_sync", "member_core", "member_tags", "member_removals", "xt_till_status", "member_watch",
                                "simba_intake", "item_import", "item_poster", "auto_sync_list", "website_checks", "sales_alert_route", "sitegiant_orders", "courier_statements", "ap_poster", "marketplace_net_sales", "sales_checks", "monthly_files",
                                "n8n_backup", "sales_weekly", "stock_issues_monthly", "restock_list"):
                    self.assertEqual((e["state"], e["verdict"]), ("not_installed", "NA"))
                elif e["job"] == "n8n_workflows":
                    self.assertEqual((e["state"], e["verdict"]), ("on", "N8N"))
                else:
                    self.assertEqual((e["state"], e["verdict"], e["reasons"], e["since"]), ("on", "OK", [], None))
        self.assertEqual(health.worst(event), "OK")

    def stock(self, **changes):
        obs = healthy_obs()
        obs["stock_status"] = dict(obs["stock_status"], **changes)
        return entry(judge(obs), "ac2_stock_export")

    def test_stock_export_rules(self):
        cases = [
            ({"finished_at": "2026-11-19T06:15:00+08:00"}, "WARN", ["last_run_old"]),
            ({"finished_at": "2026-11-19T04:29:00+08:00"}, "FAIL", ["last_run_too_old"]),
            ({"delivery_status": "verify_failed"}, "WARN", ["delivery_failed"]),
            ({"delivery_status": "copy_failed"}, "WARN", ["delivery_failed"]),
            ({"daily_close_status": "failed"}, "WARN", ["daily_close_failed"]),
            ({"analysis_failure_class": "analysis_read_failed"}, "WARN", ["analysis_failed"]),
            ({"analysis_failure_class": "analysis_publish_failed"}, "WARN", ["analysis_failed"]),
            # A purchasing-only failure: the buying files still publish, so analysis_failure_class stays null.
            ({"analysis_failure_class": None, "analysis_purchasing_status": "failed",
              "analysis_purchasing_failure_class": "purchasing_read_failed"}, "WARN", ["analysis_failed"]),
            ({"analysis_failure_class": None, "analysis_purchasing_status": "failed",
              "analysis_purchasing_failure_class": "purchasing_build_failed"}, "WARN", ["analysis_failed"]),
            # A consignment-only failure (#197): same rule.
            ({"analysis_failure_class": None, "analysis_consignment_status": "failed",
              "analysis_consignment_failure_class": "consignment_record_failed"}, "WARN", ["analysis_failed"]),
            # Both set: one reason, never two.
            ({"analysis_failure_class": "analysis_read_failed", "analysis_purchasing_status": "failed",
              "analysis_purchasing_failure_class": "purchasing_read_failed"}, "WARN", ["analysis_failed"]),
            ({"started_at": "2026-11-19T06:55:00+08:00"}, "WARN", ["run_slow"]),  # 8 min 10 s
            ({"started_at": "2026-11-19T06:50:00+08:00"}, "FAIL", ["run_too_slow"]),  # 13 min 10 s
            ({"status": "failed", "finished_at": None, "started_at": "2026-11-19T07:00:05+08:00"}, "WARN", ["run_failed"]),
        ]
        for changes, verdict, reasons in cases:
            with self.subTest(changes=changes):
                e = self.stock(**changes)
                self.assertEqual((e["verdict"], e["reasons"]), (verdict, reasons))
                self.assertEqual(e["since"], "2026-11-19")
        e = self.stock(finished_at="2026-11-18T23:30:00+08:00", started_at="2026-11-18T23:27:00+08:00")
        self.assertEqual((e["verdict"], e["reasons"], e["age_min"]), ("FAIL", ["last_run_too_old"], 480))

    def test_stock_purchasing_published_or_off_is_ok(self):
        # Purchasing published, and purchasing off (no purchasing keys in the status file at all).
        published = self.stock(analysis_failure_class=None, analysis_purchasing_status="published",
                               analysis_purchasing_failure_class=None)
        self.assertEqual((published["verdict"], published["reasons"]), ("OK", []))
        obs = healthy_obs()
        self.assertNotIn("analysis_purchasing_status", obs["stock_status"])
        off = entry(judge(obs), "ac2_stock_export")
        self.assertEqual((off["verdict"], off["reasons"]), ("OK", []))

    def test_stock_failed_run_depends_on_the_last_good_manifest(self):
        obs = healthy_obs()
        obs["stock_status"] = dict(obs["stock_status"], status="failed")
        obs["stock_manifest"] = {"finished_at": "2026-11-19T04:00:00+08:00"}
        self.assertEqual(entry(judge(obs), "ac2_stock_export")["reasons"], ["manifest_too_old"])
        obs["stock_manifest"] = None
        self.assertEqual(entry(judge(obs), "ac2_stock_export")["reasons"], ["manifest_missing"])
        obs["stock_status"] = None
        e = entry(judge(obs), "ac2_stock_export")
        self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", ["status_missing"]))
        # A missing file is the export's FAIL, never a second line for the alert route.
        self.assertEqual(entry(judge(obs), "stock_alert_route")["verdict"], "OK")

    def test_fail_reasons_come_first_and_at_most_six_are_sent(self):
        e = self.stock(finished_at="2026-11-19T03:00:00+08:00", started_at="2026-11-19T02:40:00+08:00",
                       delivery_status="copy_failed", daily_close_status="failed",
                       analysis_failure_class="x", status="failed")
        self.assertEqual(e["verdict"], "FAIL")
        self.assertEqual(e["reasons"][:2], ["last_run_too_old", "run_too_slow"])
        self.assertLessEqual(len(e["reasons"]), 6)
        levels = health.REASONS["ac2_stock_export"]
        seen_warn = False
        for reason in e["reasons"]:
            seen_warn = seen_warn or levels[reason] == "WARN"
            self.assertFalse(seen_warn and levels[reason] == "FAIL")

    def test_alert_route_rules(self):
        for status, reason in (("send_failed", "alert_send_failed"), ("secret_unavailable", "alert_secret_unavailable"),
                               ("error", "alert_error")):
            obs = healthy_obs()
            obs["stock_status"]["alert_status"] = status
            e = entry(judge(obs), "stock_alert_route")
            self.assertEqual((e["verdict"], e["reasons"]), ("WARN", [reason]))
        for status in ("no_alert", "sent", "suppressed", "disabled", None):
            obs = healthy_obs()
            obs["stock_status"]["alert_status"] = status
            self.assertEqual(entry(judge(obs), "stock_alert_route")["verdict"], "OK", status)

    def test_arap_alert_route_rules(self):
        # #321 L3: the same closed rule as the stock route, read from the AR/AP status file only.
        for status, reason in (("send_failed", "alert_send_failed"), ("secret_unavailable", "alert_secret_unavailable"),
                               ("error", "alert_error")):
            obs = healthy_obs()
            obs["arap_status"]["alert_status"] = status
            e = entry(judge(obs), "arap_alert_route")
            self.assertEqual((e["verdict"], e["reasons"], e["since"]), ("WARN", [reason], "2026-11-19"))
            # An AR/AP alert outcome never reaches the stock route.
            self.assertEqual(entry(judge(obs), "stock_alert_route")["verdict"], "OK")
        obs = healthy_obs()
        obs["stock_status"]["alert_status"] = "send_failed"
        self.assertEqual(entry(judge(obs), "arap_alert_route")["verdict"], "OK")
        # `suppressed` is the steady state after the one-time AP notice: fine (PR #331 G2 note).
        for status in ("no_alert", "sent", "suppressed", "disabled", "skipped_config", None):
            obs = healthy_obs()
            obs["arap_status"]["alert_status"] = status
            self.assertEqual(entry(judge(obs), "arap_alert_route")["verdict"], "OK", status)
        # A missing AR/AP status file is the export's FAIL, never a second line for the alert route.
        obs = healthy_obs()
        obs["arap_status"] = None
        self.assertEqual(entry(judge(obs), "arap_export")["verdict"], "FAIL")
        self.assertEqual(entry(judge(obs), "arap_alert_route")["verdict"], "OK")
        # Switched off in the settings, it is not judged.
        obs = healthy_obs()
        obs["arap_status"]["alert_status"] = "error"
        expected = dict(json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"], arap_alert_route="off")
        e = entry(health.judge(settings(expected=expected), obs, {}, NOW), "arap_alert_route")
        self.assertEqual((e["state"], e["verdict"], e["reasons"]), ("off", "NA", []))

    def test_arap_tracker_weekly_and_reminder_failures_warn_under_the_export(self):
        # #321 accounts notices H: each failure code of the export's own steps is a WARN on the AR/AP
        # export line, naming the step; it never changes the run's own verdict to FAIL.
        cases = (
            ("tracker_status", "failed", "tracker_failed"),
            ("tracker_status", "error", "tracker_failed"),
            ("tracker_status", "delivery_failed", "tracker_delivery_failed"),
            ("summary_status", "send_failed", "weekly_send_failed"),
            ("summary_status", "secret_unavailable", "weekly_secret_unavailable"),
            ("summary_status", "error", "weekly_error"),
            ("reminder_status", "secret_unavailable", "ap_reminder_secret_unavailable"),
            ("reminder_status", "state_unreadable", "ap_reminder_state_unreadable"),
            *(("ap_lists_status", value, "ap_lists_failed")
              for value in ("read_failed", "not_usable", "write_failed", "delivery_failed", "error")),
        )
        for key, value, reason in cases:
            obs = healthy_obs()
            obs["arap_status"][key] = value
            e = entry(judge(obs), "arap_export")
            self.assertEqual((e["verdict"], e["reasons"], e["since"]), ("WARN", [reason], "2026-11-19"), value)
            self.assertEqual(entry(judge(obs), "arap_alert_route")["verdict"], "OK")
        # A send that failed or broke also leaves yesterday without a reminder: both are named.
        for value, reason in (("send_failed", "ap_reminder_send_failed"), ("error", "ap_reminder_error")):
            obs = healthy_obs()
            obs["arap_status"].update(reminder_status=value, reminder_last_sent_day="2026-11-17")
            e = entry(judge(obs), "arap_export")
            self.assertEqual((e["verdict"], e["reasons"]), ("WARN", [reason, "ap_reminder_missed"]))
        # Several at once, in a fixed order, at most six.
        obs = healthy_obs()
        obs["arap_status"].update(status="failed", tracker_status="error", summary_status="secret_unavailable",
                                  reminder_status="state_unreadable")
        e = entry(judge(obs), "arap_export")
        self.assertEqual(e["reasons"], ["run_failed", "tracker_failed", "weekly_secret_unavailable",
                                        "ap_reminder_state_unreadable"])

    def test_arap_business_outcomes_and_an_older_exporter_are_ok(self):
        fine = {
            "tracker_status": ("disabled", "updated", "skipped_failed_run", "skipped_config_invalid", None),
            "summary_status": ("disabled", "not_due", "sent", "skipped_tracker_failed", "skipped_failed_run",
                               "skipped_config_invalid", None),
            "reminder_status": ("disabled", "skipped_failed_run", "skipped_config_invalid", None),
            "ap_lists_status": ("disabled", "updated", "skipped_locked", "skipped_config_invalid", None),
        }
        for key, values in fine.items():
            for value in values:
                obs = healthy_obs()
                obs["arap_status"][key] = value
                self.assertEqual(entry(judge(obs), "arap_export")["verdict"], "OK", (key, value))
        # A reminder that is on: fine while the last one went out yesterday or today (the 06:30 run
        # before the 07:30 check is always not_due).
        for status, day in (("not_due", "2026-11-18"), ("not_due", "2026-11-19"), ("sent", "2026-11-19")):
            obs = healthy_obs()
            obs["arap_status"].update(reminder_status=status, reminder_last_sent_day=day)
            self.assertEqual(entry(judge(obs), "arap_export")["verdict"], "OK", (status, day))

    def test_a_day_without_an_ap_reminder_warns_the_next_morning(self):
        for day in ("2026-11-17", None, "", "not a date", 20261118):
            obs = healthy_obs()
            obs["arap_status"].update(reminder_status="not_due", reminder_last_sent_day=day)
            e = entry(judge(obs), "arap_export")
            self.assertEqual((e["verdict"], e["reasons"]), ("WARN", ["ap_reminder_missed"]), day)
        # Judged by the check's own SGT day: at 00:10 on the 20th, the 19th's reminder counts as yesterday.
        obs = healthy_obs()
        obs["arap_status"].update(reminder_status="not_due", reminder_last_sent_day="2026-11-19",
                                  finished_at="2026-11-20T00:05:00+08:00", started_at="2026-11-20T00:04:00+08:00")
        late = datetime(2026, 11, 20, 0, 10, tzinfo=SGT)
        self.assertEqual(entry(judge(obs, now=late), "arap_export")["reasons"], [])
        # Off in the export's settings: never judged, whatever the state says.
        obs = healthy_obs()
        obs["arap_status"].update(reminder_status="disabled", reminder_last_sent_day="2026-01-01")
        self.assertEqual(entry(judge(obs), "arap_export")["verdict"], "OK")

    def test_job_list_puts_the_arap_route_right_after_the_arap_export(self):
        jobs = list(health.JOBS)
        self.assertEqual(len(jobs), 34)
        self.assertEqual(jobs.index("arap_alert_route"), jobs.index("arap_export") + 1)
        self.assertEqual(health.REASONS["arap_alert_route"], health.REASONS["stock_alert_route"])

    def test_arap_export_rules(self):
        cases = [
            ({"finished_at": "2026-11-19T05:50:00+08:00"}, "WARN", ["last_run_old"]),
            ({"finished_at": "2026-11-19T04:20:00+08:00"}, "FAIL", ["last_run_too_old"]),
            ({"status": "failed"}, "WARN", ["run_failed"]),
            ({"delivery_status": "copy_failed"}, "WARN", ["delivery_failed"]),
            # Stock-only rules never apply to AR/AP.
            ({"daily_close_status": "failed", "analysis_failure_class": "x", "started_at": "2026-11-19T06:00:00+08:00"},
             "OK", []),
        ]
        for changes, verdict, reasons in cases:
            obs = healthy_obs()
            obs["arap_status"] = dict(obs["arap_status"], **changes)
            e = entry(judge(obs), "arap_export")
            self.assertEqual((e["verdict"], e["reasons"]), (verdict, reasons), changes)

    def task_entry(self, job, name, **changes):
        obs = healthy_obs()
        obs["tasks"] = [dict(t, **changes) if t["name"] == name else t for t in obs["tasks"]]
        return entry(judge(obs), job)

    def test_energygrid_tasks_are_liveness_only(self):
        bills = "Example Bills Task"
        cases = [
            ({"last_result": 1}, "WARN", ["task_result_nonzero"], 1),
            ({"last_run": "2026-11-18T05:00"}, "WARN", ["last_run_old"], None),
            ({"last_run": "2026-11-17T05:00"}, "FAIL", ["last_run_too_old"], None),
            ({"state": "Disabled"}, "FAIL", ["task_disabled"], None),
            ({"last_run": "1999-11-30T00:00", "last_result": 0x41303}, "FAIL", ["last_run_too_old"], None),
            ({"last_result": 0x41301}, "OK", [], None),
            ({"last_result": 0x8007052E}, "WARN", ["task_result_nonzero"], 0x8007052E),
        ]
        for changes, verdict, reasons, exit_code in cases:
            e = self.task_entry("energygrid_daily_bills", bills, **changes)
            self.assertEqual((e["verdict"], e["reasons"], e["exit"]), (verdict, reasons, exit_code), changes)
        retention = "Example Retention Task"
        for result, reason in ((20, "retention_held"), (64, "retention_refused"), (5, "task_result_nonzero")):
            e = self.task_entry("energygrid_retention", retention, last_result=result)
            self.assertEqual((e["verdict"], e["reasons"], e["exit"]), ("WARN", [reason], result))
        obs = healthy_obs()
        obs["tasks"] = [t for t in obs["tasks"] if t["name"] != bills]
        self.assertEqual(entry(judge(obs), "energygrid_daily_bills")["reasons"], ["task_missing"])

    def test_drive_mirror_rules(self):
        name = "XB Drive Mirror of main (weekly)"
        for result, verdict, reason in ((4, "WARN", "mirror_fetch_failed"), (7, "WARN", "mirror_locked"),
                                        (1, "FAIL", "mirror_failed"), (2, "FAIL", "mirror_failed"),
                                        (3, "FAIL", "mirror_failed"), (5, "FAIL", "mirror_failed"),
                                        (6, "FAIL", "mirror_failed"), (9, "WARN", "task_result_nonzero")):
            e = self.task_entry("drive_mirror", name, last_result=result)
            self.assertEqual((e["verdict"], e["reasons"], e["exit"]), (verdict, [reason], result), result)
        e = self.task_entry("drive_mirror", name, last_run="2026-11-10T03:00")
        self.assertEqual(e["reasons"], ["last_run_old"])
        e = self.task_entry("drive_mirror", name, last_run="2026-11-03T03:00")
        self.assertEqual(e["reasons"], ["last_run_too_old"])
        obs = healthy_obs()
        obs["mirror_status"] = {"status": "running"}
        self.assertEqual(entry(judge(obs), "drive_mirror")["reasons"], ["mirror_stuck_running"])
        obs["tasks"] = [dict(t, state="Running") if t["name"] == name else t for t in obs["tasks"]]
        self.assertEqual(entry(judge(obs), "drive_mirror")["verdict"], "OK")

    def test_task_scheduler_unreadable_is_a_warning_on_every_task_job(self):
        obs = healthy_obs()
        obs["tasks"] = None
        event = judge(obs)
        for job in ("energygrid_daily_bills", "energygrid_retention", "drive_mirror", "server_tasks"):
            self.assertEqual((entry(event, job)["verdict"], entry(event, job)["reasons"]), ("WARN", ["task_query_failed"]))

    def test_unknown_server_task_is_counted_never_named(self):
        obs = healthy_obs()
        obs["tasks"] += [task("Fake New Job A"), task("Fake New Job B"), task("Known Old Job")]
        event = judge(obs, known_tasks=["known old job"])
        e = entry(event, "server_tasks")
        self.assertEqual((e["verdict"], e["reasons"], e["count"]), ("WARN", ["unknown_task"], 2))
        self.assertNotIn("Fake New Job", json.dumps(event))

    def test_drive_folder_and_checker(self):
        obs = healthy_obs()
        obs["drive_root_ok"] = False
        self.assertEqual(entry(judge(obs), "drive_folder")["reasons"], ["folder_missing"])
        records = {"2026-11-18": record("2026-11-18", {}, send_status="failed")}
        e = entry(judge(records=records), "checker")
        self.assertEqual((e["verdict"], e["reasons"]), ("WARN", ["previous_send_failed"]))
        for status in ("posted", "not_sent", "disabled"):
            records = {"2026-11-18": record("2026-11-18", {}, send_status=status)}
            self.assertEqual(entry(judge(records=records), "checker")["verdict"], "OK", status)
        # Only yesterday counts: a failure two days ago is old news.
        records = {"2026-11-17": record("2026-11-17", {}, send_status="failed")}
        self.assertEqual(entry(judge(records=records), "checker")["verdict"], "OK")

    def test_vm_or_drive_down_note(self):
        obs = healthy_obs()
        obs["stock_status"]["finished_at"] = "2026-11-18T23:30:00+08:00"
        obs["arap_status"]["finished_at"] = "2026-11-18T23:01:00+08:00"
        self.assertEqual(judge(obs)["notes"], ["vm_or_drive_down"])
        obs["arap_status"]["finished_at"] = "2026-11-18T20:00:00+08:00"  # 3.5 h apart: not "similar"
        self.assertEqual(judge(obs)["notes"], [])
        obs["arap_status"]["finished_at"] = "2026-11-19T06:31:00+08:00"  # AR/AP fresh
        self.assertEqual(judge(obs)["notes"], [])
        obs["arap_status"]["finished_at"] = "2026-11-18T23:01:00+08:00"
        expected = dict(raw_settings("C:\\fake-root")["expected"], arap_export="not_installed")
        self.assertEqual(judge(obs, expected=expected)["notes"], [])

    def test_since_comes_from_consecutive_own_records(self):
        obs = healthy_obs()
        obs["tasks"] = [dict(t, last_result=4) if t["name"].startswith("XB Drive Mirror") else t for t in obs["tasks"]]
        records = {d: record(d, {"drive_mirror": v}) for d, v in
                   (("2026-11-18", "WARN"), ("2026-11-17", "FAIL"), ("2026-11-16", "WARN"), ("2026-11-14", "WARN"))}
        self.assertEqual(entry(judge(obs, records), "drive_mirror")["since"], "2026-11-16")
        records["2026-11-17"] = record("2026-11-17", {"drive_mirror": "OK"})
        self.assertEqual(entry(judge(obs, records), "drive_mirror")["since"], "2026-11-18")
        self.assertEqual(entry(judge(obs, {}), "drive_mirror")["since"], "2026-11-19")


def sales_judge(now=NOW, expected=None, **changes):
    """The event with the sales pair changed: `status`/`manifest` replace the dicts (None = file missing),
    `status_changes`/`manifest_changes` update them."""

    obs = healthy_obs()
    for key, name in (("status", "sales_status"), ("manifest", "sales_manifest")):
        if key in changes:
            obs[name] = changes[key]
        if obs[name] is not None:
            obs[name].update(changes.get(key + "_changes", {}))
    overrides = {"expected": expected} if expected else {}
    return health.judge(settings(**overrides), obs, {}, now)


def problems(event):
    return [(e["job"], e["verdict"], e["reasons"]) for e in event["jobs"] if e["verdict"] in ("WARN", "FAIL")]


CHANNEL_TIMES = {"shopee": "2026-11-18T22:10:00", "lazada": "2026-11-18T15:00:00", "shopify": "2026-11-18T19:45:00"}


def quiet_judge(now=NOW, thresholds=None, pauses=None, expected="on", block=CHANNEL_TIMES, as_of="2026-11-19T02:40:02",
                records=None, **times):
    """The event with the SiteGiant job `expected`, the sales read at `as_of` and channel times changed by name.
    ``block=None`` leaves the manifest without the channel times (an export before this change)."""

    raw = raw_settings("C:\\fake-root", pauses=pauses or [])
    raw["expected"]["sitegiant_orders"] = expected
    raw["thresholds"].update(thresholds or {})
    obs = healthy_obs()
    obs["sales_manifest"] = {"as_of_local": as_of, "data_checks": (
        {} if block is None else {"channel_last_invoice": dict(block, **times)})}
    return health.judge(health.parse_settings(raw, now), obs, records or {}, now)


def replay_quiet_days(channel, days, first_day, limit=None):
    """Replay a channel's daily arrivals (one count per day from ``first_day``) through the real rule: every night's
    02:40 read, judged at 07:30, with the hardest case for a false alarm (the last day that had an invoice had
    only one, at 00:00). Returns the mornings that warn. The day before ``first_day`` counts as one with an invoice."""

    last, warned = datetime.combine(first_day - timedelta(days=1), datetime.min.time()), []
    for offset in range(1, len(days) + 1):
        if days[offset - 1]:
            last = datetime.combine(first_day + timedelta(days=offset - 1), datetime.min.time())
        read = datetime.combine(first_day + timedelta(days=offset), datetime.min.time()) + timedelta(hours=2, minutes=40)
        fresh = {name: read.isoformat() for name in CHANNEL_TIMES}
        event = quiet_judge(now=(read + timedelta(hours=4, minutes=50)).replace(tzinfo=SGT), as_of=read.isoformat(),
                            block=dict(fresh, **{channel: last.isoformat()}),
                            thresholds={channel + "_quiet_age": limit} if limit else None)
        if entry(event, "sitegiant_orders")["reasons"]:
            warned.append(read.date())
    return warned


class SiteGiantOrdersTests(unittest.TestCase):
    """#520 row 11a: SiteGiant posts Shopee, Lazada and Shopify orders into AutoCount; one channel going quiet is a
    WARN, judged on when its newest invoice was created, measured at the time of the night read."""

    def job(self, **changes):
        return entry(quiet_judge(**changes), "sitegiant_orders")

    def test_a_normal_night_is_ok_and_checked(self):
        event = quiet_judge()
        self.assertEqual((entry(event, "sitegiant_orders")["verdict"], event["quiet_channels"]), ("OK", []))
        self.assertEqual(problems(event), [])

    def test_one_quiet_channel_warns_with_its_hours_and_date(self):
        # Read 19 Nov 02:40:02. Lazada's newest invoice was created 97 h before it; its limit is 96 h.
        event = quiet_judge(lazada="2026-11-15T01:40:00")
        self.assertEqual(problems(event), [("sitegiant_orders", "WARN", ["lazada_quiet"])])
        self.assertEqual(event["quiet_channels"], [{"channel": "lazada", "hours": 97, "last_on": "2026-11-15"}])
        self.assertEqual(entry(event, "sitegiant_orders")["since"], "2026-11-19")

    def test_each_limit_is_more_than_not_at_least(self):
        read = datetime(2026, 11, 19, 2, 40, 2)
        for channel, hours in (("shopee", 48), ("lazada", 96), ("shopify", 72)):
            self.assertEqual(health.THRESHOLDS[channel + "_quiet_age"][0], hours * 60, channel)
            at = (read - timedelta(hours=hours)).isoformat()
            over = (read - timedelta(hours=hours, seconds=1)).isoformat()
            self.assertEqual(self.job(**{channel: at})["reasons"], [], channel)
            self.assertEqual(self.job(**{channel: over})["reasons"], [channel + "_quiet"], channel)

    def test_the_age_is_measured_at_the_read_not_at_the_check(self):
        # 47 h before the read, 52 h before the 07:30 check: the invoices of the morning are not read yet.
        self.assertEqual(self.job(shopee="2026-11-17T03:40:02")["reasons"], [])

    def test_all_channels_quiet_is_one_job_with_every_channel(self):
        old = "2026-11-10T09:00:00"
        event = quiet_judge(shopee=old, lazada=old, shopify=old)
        self.assertEqual(problems(event), [("sitegiant_orders", "WARN", ["shopee_quiet", "lazada_quiet", "shopify_quiet"])])
        self.assertEqual([q["channel"] for q in event["quiet_channels"]], ["shopee", "lazada", "shopify"])

    def test_old_or_missing_sales_data_is_the_exports_problem_only(self):
        old = "2026-11-10T09:00:00"
        event = quiet_judge(as_of="2026-11-18T01:30:00", shopee=old)  # 30 h old
        self.assertEqual(problems(event), [("ac2_sales_export", "WARN", ["data_old"])])
        self.assertIsNone(event["quiet_channels"])  # not checked, and the event says so
        event = quiet_judge(as_of=None, shopee=old)
        self.assertEqual(problems(event), [("ac2_sales_export", "FAIL", ["data_missing"])])
        self.assertIsNone(event["quiet_channels"])
        obs = dict(healthy_obs(), sales_manifest=None)
        on = dict(json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"], sitegiant_orders="on")
        self.assertIsNone(health.judge(settings(expected=on), obs, {}, NOW)["quiet_channels"])

    def test_missing_channel_times_warn(self):
        self.assertEqual(self.job(block=None)["reasons"], ["channel_dates_missing"])  # the VM clone is not repinned
        for value in (None, "", "not a time", 20261118):
            event = quiet_judge(shopify=value)
            self.assertEqual(problems(event), [("sitegiant_orders", "WARN", ["channel_dates_missing"])], value)
            self.assertEqual(event["quiet_channels"], [])
        event = quiet_judge(shopify=None, shopee="2026-11-10T09:00:00")
        self.assertEqual(entry(event, "sitegiant_orders")["reasons"], ["shopee_quiet", "channel_dates_missing"])
        for block in ([], "x", {"shopee": CHANNEL_TIMES["shopee"]}):
            obs = healthy_obs()
            obs["sales_manifest"]["data_checks"] = {"channel_last_invoice": block}
            on = dict(json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"], sitegiant_orders="on")
            event = health.judge(settings(expected=on), obs, {}, NOW)
            self.assertEqual(entry(event, "sitegiant_orders")["reasons"], ["channel_dates_missing"], block)

    def test_a_created_time_after_the_read_is_no_time(self):
        """#520 row 16: a wrong clock must not hide a stopped channel. Up to an hour ahead of the read is clock drift."""

        read = datetime(2026, 11, 19, 2, 40, 2)
        for channel in CHANNEL_TIMES:
            at = (read + timedelta(hours=1)).isoformat()
            self.assertEqual(self.job(**{channel: at})["reasons"], [], channel)
            for ahead in (timedelta(hours=1, seconds=1), timedelta(days=400)):
                event = quiet_judge(**{channel: (read + ahead).isoformat()})
                self.assertEqual(problems(event), [("sitegiant_orders", "WARN", ["channel_dates_missing"])], channel)
                self.assertEqual(event["quiet_channels"], [])

    def test_a_paused_or_off_sales_export_leaves_the_channels_unchecked(self):
        """#520 row 15: nobody reads new invoices while the sales export is paused or off, so this job takes over the
        export's state instead of staying OK (or going quiet) on old data."""

        def judged(expected="on", pauses=(), **times):
            raw = raw_settings("C:\\fake-root", pauses=list(pauses))
            raw["expected"].update(ac2_sales_export=expected, sitegiant_orders="on")
            obs = healthy_obs()
            obs["sales_manifest"]["data_checks"]["channel_last_invoice"].update(times)
            event = health.judge(health.parse_settings(raw, NOW), obs, {}, NOW)
            e = entry(event, "sitegiant_orders")
            self.assertEqual((e["reasons"], e["age_min"], e["since"]), ([], None, None))
            self.assertIsNone(event["quiet_channels"])
            return e["state"], e["verdict"], e["until"], e["pause_reason"]

        pause = {"job": "ac2_sales_export", "until": "2026-11-22T07:30", "reason_code": "vm_work"}
        for times in ({}, {"shopee": "2026-11-10T09:00:00"}):
            self.assertEqual(judged(pauses=[pause], **times), ("paused", "NA", "2026-11-22T07:30", "vm_work"))
            self.assertEqual(judged("off", **times), ("off", "NA", None, None))
            self.assertEqual(judged("not_installed", **times), ("not_installed", "NA", None, None))
        # The job's own pause is shown as its own.
        own = {"job": "sitegiant_orders", "until": "2026-11-20T18:00", "reason_code": "owner_request"}
        self.assertEqual(judged(pauses=[pause, own]), ("paused", "NA", "2026-11-20T18:00", "owner_request"))
        # Once the export's pause has run out, the channels are checked again.
        event = quiet_judge(pauses=[dict(pause, until="2026-11-19T07:00")], lazada="2026-11-10T09:00:00")
        self.assertEqual(problems(event), [("sitegiant_orders", "WARN", ["lazada_quiet"])])

    def test_not_installed_and_paused_are_not_judged(self):
        old = "2026-11-10T09:00:00"
        event = quiet_judge(expected="not_installed", shopee=old)
        e = entry(event, "sitegiant_orders")
        self.assertEqual((e["state"], e["verdict"], event["quiet_channels"]), ("not_installed", "NA", None))
        pause = {"job": "sitegiant_orders", "until": "2026-11-22T07:30", "reason_code": "maintenance"}
        event = quiet_judge(pauses=[pause], shopee=old)
        self.assertEqual((entry(event, "sitegiant_orders")["state"], event["quiet_channels"]), ("paused", None))
        event = quiet_judge(pauses=[dict(pause, until="2026-11-18T07:30")], shopee=old)
        self.assertEqual(problems(event), [("sitegiant_orders", "FAIL", ["pause_expired", "shopee_quiet"])])
        self.assertEqual([q["channel"] for q in event["quiet_channels"]], ["shopee"])

    def test_settings_need_the_job_and_limits_in_range(self):
        def refused(mutate):
            raw = raw_settings("C:\\fake-root")
            mutate(raw)
            with self.assertRaises(health.SettingsError) as caught:
                health.parse_settings(raw, NOW)
            return caught.exception.code

        self.assertEqual(refused(lambda r: r["expected"].pop("sitegiant_orders")), "settings_expected_keys")
        for hours in (12, 300):
            self.assertEqual(refused(lambda r: r["thresholds"].update(lazada_quiet_age=hours * 60)),
                             "settings_threshold_invalid", hours)
        self.assertEqual(json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"]["sitegiant_orders"],
                         "not_installed")

    def test_normal_gaps_never_warn_over_sixty_days(self):
        """Fake days (1 = some invoices, 0 = none) with the same longest gaps as the read-only 60-day check of
        22 Dec 2026: Shopee has an invoice every day, Shopify misses single days, Lazada up to 2 days in a row."""

        first = date(2026, 9, 1)
        shopee = [1] * 60
        shopify = [0 if day in (9, 30, 48) else 1 for day in range(60)]
        lazada = [0 if day in (5, 6, 14, 20, 21, 27, 36, 43, 50, 57) else 1 for day in range(60)]
        for channel, days in (("shopee", shopee), ("shopify", shopify), ("lazada", lazada)):
            self.assertEqual(replay_quiet_days(channel, days, first), [], channel)
        # One 48 h limit for all, the first idea, would cry wolf on both.
        for channel, days in (("shopify", shopify), ("lazada", lazada)):
            self.assertNotEqual(replay_quiet_days(channel, days, first, limit=48 * 60), [], channel)

    def test_a_channel_that_stops_warns_within_days(self):
        # Invoices up to 9 Sep, then none: the first morning each channel warns when its last invoice came at 00:00
        # (one morning later when it came late that day), and every morning after it.
        first = date(2026, 9, 1)
        for channel, morning in (("shopee", date(2026, 9, 11)), ("shopify", date(2026, 9, 12)),
                                 ("lazada", date(2026, 9, 13))):
            warned = replay_quiet_days(channel, [1] * 9 + [0] * 8, first)
            self.assertEqual(warned[0], morning, channel)
            self.assertEqual(len(warned), (date(2026, 9, 19) - morning).days, channel)


class SalesExportTests(unittest.TestCase):
    """#246 L8-D: the nightly AC2 sales extract (02:40), judged on the sales manifest's data time."""

    def test_a_good_night_is_silent(self):
        event = sales_judge()
        e = entry(event, "ac2_sales_export")
        # 07:30 - 02:40:02 = 4 h 49 min.
        self.assertEqual((e["state"], e["verdict"], e["reasons"], e["since"], e["age_min"]), ("on", "OK", [], None, 289))
        self.assertEqual(health.worst(event), "OK")
        self.assertEqual(problems(event), [])

    def test_the_27_hour_rule_on_the_manifest_data_time(self):
        cases = (
            ("2026-11-18T04:30:00", "OK", [], 1620),              # exactly 27 h: still fine
            ("2026-11-18T04:29:00", "WARN", ["data_old"], 1621),  # last night's run is missing
            ("2026-11-17T04:30:00", "WARN", ["data_old"], 3060),  # exactly 51 h
            ("2026-11-17T04:29:00", "FAIL", ["data_too_old"], 3061),  # two nights missing
            ("2026-11-19T02:40:02+08:00", "OK", [], 289),         # an offset is read too
            ("2026-11-19T07:45:00", "OK", [], 0),                 # a clock ahead never goes negative
        )
        for as_of, verdict, reasons, age in cases:
            e = entry(sales_judge(manifest_changes={"as_of_local": as_of}), "ac2_sales_export")
            self.assertEqual((e["verdict"], e["reasons"], e["age_min"]), (verdict, reasons, age), as_of)

    def test_a_missed_night_raises_exactly_one_problem(self):
        # The VM was off at 02:40 (or the task disabled): both files still say the night before.
        old = {"started_at": "2026-11-18T02:40:01+08:00", "finished_at": "2026-11-18T02:40:11+08:00",
               "as_of_local": "2026-11-18T02:40:02"}
        event = sales_judge(status_changes=old, manifest_changes=old)
        self.assertEqual(problems(event), [("ac2_sales_export", "WARN", ["data_old"])])
        self.assertEqual(entry(event, "ac2_sales_export")["since"], "2026-11-19")
        self.assertEqual(health.worst(event), "WARN")
        # A second missed night is a FAIL, still one line.
        older = {k: v.replace("2026-11-18", "2026-11-17") for k, v in old.items()}
        event = sales_judge(status_changes=older, manifest_changes=older)
        self.assertEqual(problems(event), [("ac2_sales_export", "FAIL", ["data_too_old"])])

    def test_a_failed_night_names_why(self):
        # A failed run rewrites the status file but not the manifest (nothing is published).
        failed = {"status": "failed", "failure_class": "build_failed", "build_failure_class": "unknown_fee_item",
                  "delivery_status": "skipped_failed_run"}
        event = sales_judge(status_changes=failed, manifest_changes={"as_of_local": "2026-11-18T02:40:02"})
        self.assertEqual(problems(event), [("ac2_sales_export", "WARN", ["data_old", "run_failed"])])

    def test_delivery_failures_including_a_missing_folder(self):
        for value in ("folder_missing", "verify_failed", "copy_failed"):
            e = entry(sales_judge(status_changes={"delivery_status": value}), "ac2_sales_export")
            self.assertEqual((e["verdict"], e["reasons"]), ("WARN", ["delivery_failed"]), value)
        for value in ("handed_to_drive_sync_folder", "not_configured", "skipped_failed_run", None):
            e = entry(sales_judge(status_changes={"delivery_status": value}), "ac2_sales_export")
            self.assertEqual(e["verdict"], "OK", value)

    def test_missing_or_unreadable_files_fail_once(self):
        # No status file (never delivered, or unreadable): one FAIL; the manifest is not judged as well.
        self.assertEqual(problems(sales_judge(status=None)), [("ac2_sales_export", "FAIL", ["status_missing"])])
        # A status file but no manifest, or a manifest without a usable data time.
        for manifest in (None, {}, {"as_of_local": None}, {"as_of_local": "not a time"}, {"as_of_local": 20261119},
                         {"as_of_local": "1999-01-01T00:00:00"}):
            event = sales_judge(manifest=manifest)
            self.assertEqual(problems(event), [("ac2_sales_export", "FAIL", ["data_missing"])], manifest)
            self.assertIsNone(entry(event, "ac2_sales_export")["age_min"])

    def test_the_sales_alert_route(self):
        on = dict(json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"], sales_alert_route="on")
        for status, reason in (("send_failed", "alert_send_failed"), ("secret_unavailable", "alert_secret_unavailable"),
                               ("error", "alert_error")):
            event = sales_judge(expected=on, status_changes={"alert_status": status})
            self.assertEqual(problems(event), [("sales_alert_route", "WARN", [reason])], status)
            # Before its live step (the example's not_installed) it is not judged at all.
            e = entry(sales_judge(status_changes={"alert_status": status}), "sales_alert_route")
            self.assertEqual((e["state"], e["verdict"], e["reasons"]), ("not_installed", "NA", []))
        for status in ("no_alert", "sent", "suppressed", "disabled", "skipped_config_invalid", None):
            event = sales_judge(expected=on, status_changes={"alert_status": status})
            self.assertEqual(entry(event, "sales_alert_route")["verdict"], "OK", status)
        # A missing status file is the export's FAIL only; the other routes never read the sales file.
        self.assertEqual(problems(sales_judge(expected=on, status=None)),
                         [("ac2_sales_export", "FAIL", ["status_missing"])])
        obs = healthy_obs()
        obs["stock_status"]["alert_status"] = "error"
        self.assertEqual(entry(health.judge(settings(expected=on), obs, {}, NOW), "sales_alert_route")["verdict"], "OK")
        self.assertEqual(health.REASONS["sales_alert_route"], health.REASONS["stock_alert_route"])

    def test_settings_need_the_sales_folder_and_both_jobs(self):
        def refused(mutate):
            raw = raw_settings("C:\\fake-root")
            mutate(raw)
            with self.assertRaises(health.SettingsError) as caught:
                health.parse_settings(raw, NOW)
            return caught.exception.code

        # The live settings file before its edit is refused loudly, not half-read (live step HS1 edits it).
        self.assertEqual(refused(lambda r: r.pop("sales_folder")), "settings_keys")
        self.assertEqual(refused(lambda r: r["expected"].pop("ac2_sales_export")), "settings_expected_keys")
        self.assertEqual(refused(lambda r: r["expected"].pop("sales_alert_route")), "settings_expected_keys")
        self.assertEqual(refused(lambda r: r.update(sales_folder="G:\\My Drive\\REPLACE-WITH-X")),
                         "settings_sales_folder_invalid")
        self.assertEqual(refused(lambda r: r.update(sales_folder="sales")), "settings_sales_folder_invalid")
        self.assertEqual(refused(lambda r: r["thresholds"].update(sales_warn_age=3060, sales_fail_age=1620)),
                         "settings_threshold_order")
        self.assertEqual(settings()["thresholds"]["sales_warn_age"], 27 * 60)
        self.assertEqual(settings()["thresholds"]["sales_fail_age"], 51 * 60)
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual((raw["expected"]["ac2_sales_export"], raw["expected"]["sales_alert_route"]),
                         ("on", "not_installed"))

    def test_observe_reads_the_pair_from_the_sales_folder_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            parsed = settings(tmp)
            for name, folder in (("stock", "stock_folder"), ("arap", "arap_folder"), ("sales", "sales_folder")):
                Path(parsed[folder]).mkdir(parents=True)
                for file in (health.STATUS_FILE, health.MANIFEST_FILE):
                    (Path(parsed[folder]) / file).write_text(json.dumps({"from": name, "file": file}), encoding="utf-8")
            obs = health.observe(parsed, task_reader=lambda path: [])
        self.assertEqual(obs["sales_status"], {"from": "sales", "file": "last_run_status.json"})
        self.assertEqual(obs["sales_manifest"], {"from": "sales", "file": "latest_manifest.json"})
        self.assertEqual(obs["stock_status"]["from"], "stock")

    def test_files_written_by_the_real_sales_extract(self):
        # The real extract (its tests' fake SQL source, the real builder) writes a finance folder; the checker
        # reads that folder as it is. Needs tzdata, as the sales extract's own tests do.
        sys.path.insert(0, str(ROOT / "tests"))
        import test_autocount_sales_extract as sx  # noqa: E402 - the extract's own fake source and settings

        with tempfile.TemporaryDirectory() as tmp:
            finance = Path(tmp) / "finance"
            finance.mkdir()
            extract = sx.settings_for(tmp, finance_delivery_root=str(finance), sales_delivery_root=None)
            parsed = settings(tmp, sales_folder=str(finance))
            limits = parsed["thresholds"]
            night = datetime(2026, 12, 1, 2, 40, tzinfo=SGT)
            self.assertEqual(sx.run(extract, sx.FakeSource(now=night))["status"], "success")
            obs = health.observe(parsed, task_reader=lambda path: [])
            e = health.judge_sales_export(obs["sales_status"], obs["sales_manifest"], night + timedelta(hours=5), limits)
            self.assertEqual((e["verdict"], e["reasons"], e["age_min"]), ("OK", [], 300))
            # The next night the builder stops (an unlisted fee item alone on its document): nothing is
            # published, the status file says failed, and the 07:30 check names both.
            source = sx.FakeSource(now=night + timedelta(days=1))
            source.rows.append(dict(source.rows[0], DocNo="IV-2610-0999", DocKey=999999, OrderId="5999",
                                    MpOrderId="261001ZZTEST99", ItemCode="ZF999", ItemDescription="New Fee",
                                    ItemGroup="FAKE-FEE-GROUP", SubTotal=sx.Decimal("-1.00"), Cost=sx.Decimal(0),
                                    Qty=sx.Decimal(1)))
            self.assertEqual(sx.run(extract, source)["status"], "failed")
            obs = health.observe(parsed, task_reader=lambda path: [])
            e = health.judge_sales_export(obs["sales_status"], obs["sales_manifest"],
                                          night + timedelta(days=1, hours=5), limits)
            self.assertEqual((e["verdict"], e["reasons"], e["age_min"]), ("WARN", ["data_old", "run_failed"], 1740))


def removals_on():
    return dict(json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"], member_removals="on")


def removals_judge(status=None, now=NOW, expected=None, pauses=None, records=None, **thresholds):
    """The event with the member removals job `on` (unless `expected` says otherwise) and its status file
    replaced by `status` (`None` keeps the healthy one; MISSING means no file)."""

    obs = healthy_obs()
    if status is MISSING:
        obs["member_removals_status"] = None
    elif status is not None:
        obs["member_removals_status"] = status
    overrides = {"expected": expected or removals_on()}
    if pauses is not None:
        overrides["pauses"] = pauses
    if thresholds:
        overrides["thresholds"] = thresholds
    return health.judge(settings(**overrides), obs, records or {}, now)


MISSING = object()


class MemberRemovalsTests(unittest.TestCase):
    """#268 R2: the hourly member removals task on the AC2 VM, judged from the codes-only status file its
    wrapper (directlocal/xb_member_removals_status.py, R1) writes into a Drive folder."""

    def removals(self, status=None, **kwargs):
        return entry(removals_judge(status, **kwargs), "member_removals")

    def test_a_clean_hourly_run_is_silent(self):
        event = removals_judge()
        e = entry(event, "member_removals")
        # 07:30 - 07:10:04 = 19 min.
        self.assertEqual((e["state"], e["verdict"], e["reasons"], e["since"], e["age_min"], e["count"], e["detail"]),
                         ("on", "OK", [], None, 19, None, None))
        self.assertEqual(health.worst(event), "OK")
        self.assertEqual(problems(event), [])
        # An observe-mode run with alerts but no person case (exit 3), switches on, removals done: still silent.
        busy = removals_status(result="completed_with_alerts", exit=3, mode="apply", expire_write_enabled=True,
                               removals_24h__expired=3, alerts_24h__write_uncertain=1)
        self.assertEqual(self.removals(busy)["verdict"], "OK")

    def test_every_fail_and_warn_reason_from_the_fixture(self):
        cases = (
            # FAIL
            ("status_missing", MISSING, "FAIL", None, None),
            ("last_run_too_old", removals_status(finished_at="2026-11-18T05:29:00+08:00"), "FAIL", None, None),
            ("run_refused", removals_status(result="refused", exit=2, refusal_code="removal_uncertain_unresolved"),
             "FAIL", None, "removal_uncertain_unresolved"),
            ("run_crashed", removals_status(result="stopped_at_limit", exit=1), "FAIL", None, None),
            ("writes_open", removals_status(open__uncertain=1), "FAIL", None, None),
            # WARN
            ("last_run_old", removals_status(finished_at="2026-11-19T04:29:00+08:00"), "WARN", None, None),
            ("needs_person", removals_status(alerts_24h__revoke_needs_person=2), "WARN", 2, None),
            ("run_problems", removals_status(alerts_24h__clock_mismatch=1), "WARN", None, None),
            ("removal_surge", removals_status(alerts_24h__removal_surge=1), "WARN", None, None),
            ("paused_by_stop_file", removals_status(run_stopped="stop_file_present"), "WARN", None, None),
        )
        for reason, status, verdict, count, detail in cases:
            with self.subTest(reason=reason):
                event = removals_judge(status)
                e = entry(event, "member_removals")
                self.assertEqual((e["verdict"], e["reasons"], e["count"], e["detail"]), (verdict, [reason], count, detail))
                self.assertEqual(e["since"], "2026-11-19")
                self.assertEqual(problems(event), [("member_removals", verdict, [reason])])
        # Every reason of the job is covered above (pause_expired has its own test).
        self.assertEqual({c[0] for c in cases} | {"pause_expired"}, set(health.REASONS["member_removals"]))

    def test_status_missing_covers_any_file_that_is_not_the_contract(self):
        def without(key):
            status = removals_status()
            status.pop(key)
            return status

        bad = (
            [], "text", {}, without("digest_ok"), dict(removals_status(), extra=1),
            removals_status(schema="xb.directlocal.member_removals.status.v0"),
            removals_status(finished_at="2026-11-19T07:10:04"),           # no offset
            removals_status(finished_at="2026-11-19T07:10:04Z"),
            removals_status(mode="write"), removals_status(result="exploded"), removals_status(exit="0"),
            removals_status(exit=True), removals_status(expire_write_enabled="yes"),
            removals_status(result="refused", exit=2, refusal_code=None),      # refused without its code
            removals_status(result="refused", exit=2, refusal_code="Removal Uncertain"),
            removals_status(result="refused", exit=2, refusal_code="member_12345678"),  # 4+ digits
            removals_status(exit=2),                                            # exit 2 but not refused
            removals_status(refusal_code="removal_uncertain_unresolved"),       # code without a refusal
            removals_status(result="crashed", exit=1, run_stopped="writer_busy"),
            removals_status(digest_ok=False),                                   # blocks must then be null
            removals_status(open__uncertain=-1), removals_status(open__held=1.5), removals_status(open__held=True),
            removals_status(alerts_24h__new_code=1), removals_status(runs_24h=None),
            dict(removals_status(), alerts_24h={k: 0 for k in health.MemberRemovalsRules.alert_keys[:-1]}),
        )
        for status in bad:
            with self.subTest(status=status if not isinstance(status, dict) else sorted(status)[:3]):
                e = self.removals(status)
                self.assertEqual((e["verdict"], e["reasons"], e["age_min"], e["detail"]), ("FAIL", ["status_missing"], None, None))

    def test_run_results(self):
        for result, exit_code in (("stopped_at_limit", 1), ("not_started", 1), ("no_answer", 0), ("no_answer", 3),
                                  ("crashed", 1), ("crashed", 4294967295), ("crashed", -1)):
            e = self.removals(removals_status(result=result, exit=exit_code))
            self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", ["run_crashed"]), (result, exit_code))
        # The tool's own stop codes (writer busy, an unclear write) are not judged here; writer_busy_again is.
        for stopped in ("writer_busy", "uncertain:writer_timeout_exit_unconfirmed"):
            self.assertEqual(self.removals(removals_status(run_stopped=stopped))["verdict"], "OK", stopped)
        # Except its STOP file (#325 row 13): the task runs but removes nobody until the file is gone.
        e = self.removals(removals_status(run_stopped="stop_file_present"))
        self.assertEqual((e["verdict"], e["reasons"]), ("WARN", ["paused_by_stop_file"]))
        # Also when the 24-hour digest did not answer.
        unread = dict.fromkeys(health.MemberRemovalsRules.blocks)
        e = self.removals(removals_status(run_stopped="stop_file_present", digest_ok=False, **unread))
        self.assertEqual(e["reasons"], ["run_problems", "paused_by_stop_file"])
        # Any well-formed refusal code goes out as the detail of run_refused, and only there.
        for code in ("member_core_ledger_missing", "removals_rule_settings_changed", "bridge_failed:login_timeout",
                     "unreadable_refusal"):
            e = self.removals(removals_status(result="refused", exit=2, refusal_code=code))
            self.assertEqual((e["reasons"], e["detail"]), (["run_refused"], code))

    def test_every_needs_person_code_is_one_warn_with_the_member_count(self):
        for code in health.MemberRemovalsRules.needs_person:
            e = self.removals(removals_status(**{"alerts_24h__" + code: 1}))
            self.assertEqual((e["verdict"], e["reasons"], e["count"]), ("WARN", ["needs_person"], 1), code)
        status = removals_status(alerts_24h__expiry_unreadable=2, alerts_24h__refund_on_extend=3)
        self.assertEqual(self.removals(status)["count"], 5)
        # Counts are of new cases in the last 24 h, so a case shows on one morning only: the next day's
        # status no longer counts it.
        self.assertEqual(self.removals(removals_status())["verdict"], "OK")

    def test_every_run_problem(self):
        cases = [removals_status(**{"alerts_24h__" + code: 1}) for code in ("clock_mismatch", "member_reads_capped",
                                                                             "writer_busy_again", "unknown")]
        cases.append(removals_status(runs_24h__unfinished=1))
        null_blocks = {"runs_24h": None, "removals_24h": None, "open": None, "alerts_24h": None}
        cases.append(removals_status(digest_ok=False, **null_blocks))
        for status in cases:
            e = self.removals(status)
            self.assertEqual((e["verdict"], e["reasons"]), ("WARN", ["run_problems"]))
        # Without the digest only the run itself and its age are judged.
        e = self.removals(removals_status(digest_ok=False, result="refused", exit=2,
                                          refusal_code="member_core_ledger_missing", **null_blocks))
        self.assertEqual((e["verdict"], e["reasons"], e["detail"]),
                         ("FAIL", ["run_refused", "run_problems"], "member_core_ledger_missing"))

    def test_open_writes_fail_until_resolved(self):
        for change in ({"open__uncertain": 1}, {"open__held": 2}, {"open__uncertain": 1, "open__held": 1}):
            e = self.removals(removals_status(**change))
            self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", ["writes_open"]), change)
            # A run its STOP file ended says both: the pause never hides the open write (#325 row 15).
            e = self.removals(removals_status(run_stopped="stop_file_present", **change))
            self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", ["writes_open", "paused_by_stop_file"]), change)

    def test_worst_case_keeps_the_fail_reasons_and_their_detail(self):
        status = removals_status(finished_at="2026-11-18T01:00:00+08:00", result="refused", exit=2,
                                 refusal_code="removal_held_rows_present", open__held=1,
                                 alerts_24h__revoke_link_voided=1, alerts_24h__unknown=1, alerts_24h__removal_surge=1)
        pauses = [{"job": "member_removals", "until": "2026-11-18T18:00", "reason_code": "vm_work"}]
        e = self.removals(status, pauses=pauses)
        # 7 reasons, cut to the event's 6: every FAIL first, so the refusal and its code always stay.
        self.assertEqual(e["reasons"], ["pause_expired", "last_run_too_old", "run_refused", "writes_open",
                                        "needs_person", "run_problems"])
        self.assertEqual((e["verdict"], e["detail"], e["count"]), ("FAIL", "removal_held_rows_present", 1))

    def test_thresholds_can_be_overridden(self):
        status = removals_status(finished_at="2026-11-19T05:30:00+08:00")  # 120 min old
        self.assertEqual(self.removals(status)["verdict"], "OK")
        self.assertEqual(self.removals(status, removals_warn_age=90)["reasons"], ["last_run_old"])
        older = removals_status(finished_at="2026-11-19T05:29:00+08:00")  # 121 min old
        self.assertEqual(self.removals(older, removals_warn_age=60, removals_fail_age=120)["reasons"],
                         ["last_run_too_old"])
        self.assertEqual((settings()["thresholds"]["removals_warn_age"], settings()["thresholds"]["removals_fail_age"]),
                         (180, 1560))
        # Exactly at a threshold is still fine; one minute over is not.
        self.assertEqual(self.removals(removals_status(finished_at="2026-11-19T04:30:00+08:00"))["verdict"], "OK")
        self.assertEqual(self.removals(removals_status(finished_at="2026-11-18T05:30:00+08:00"))["reasons"],
                         ["last_run_old"])
        for bad in ({"removals_warn_age": 30}, {"removals_fail_age": 99999},
                    {"removals_warn_age": 600, "removals_fail_age": 600}):
            raw = raw_settings("C:\\fake-root")
            raw["thresholds"].update(bad)
            with self.assertRaises(health.SettingsError, msg=bad):
                health.parse_settings(raw, NOW)

    def test_not_installed_off_and_paused_show_no_problem(self):
        broken = removals_status(result="refused", exit=2, refusal_code="removal_uncertain_unresolved", open__held=1)
        for state in ("not_installed", "off"):
            event = removals_judge(broken, expected=dict(removals_on(), member_removals=state))
            e = entry(event, "member_removals")
            self.assertEqual((e["state"], e["verdict"], e["reasons"], e["detail"], e["since"]), (state, "NA", [], None, None))
            self.assertEqual(problems(event), [])
        # The example settings start the job not_installed: before live step HR1 it is never judged.
        self.assertEqual(json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"]["member_removals"], "not_installed")
        event = removals_judge(MISSING, expected=json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"])
        self.assertEqual(entry(event, "member_removals")["verdict"], "NA")
        pauses = [{"job": "member_removals", "until": "2026-11-20T18:00", "reason_code": "vm_work"}]
        event = removals_judge(broken, pauses=pauses)
        e = entry(event, "member_removals")
        self.assertEqual((e["state"], e["verdict"], e["reasons"], e["detail"], e["until"], e["pause_reason"]),
                         ("paused", "NA", [], None, "2026-11-20T18:00", "vm_work"))
        self.assertEqual(problems(event), [])

    def test_since_repeats_from_the_checkers_own_records(self):
        records = {d: record(d, {"member_removals": "FAIL"}) for d in ("2026-11-17", "2026-11-18")}
        e = self.removals(removals_status(open__held=1), records=records)
        self.assertEqual((e["verdict"], e["since"]), ("FAIL", "2026-11-17"))

    def test_settings_need_the_removals_folder_and_the_job(self):
        def refused(mutate):
            raw = raw_settings("C:\\fake-root")
            mutate(raw)
            with self.assertRaises(health.SettingsError) as caught:
                health.parse_settings(raw, NOW)
            return caught.exception.code

        # The live settings file before step HR1 is refused loudly, not half-read.
        self.assertEqual(refused(lambda r: r.pop("removals_folder")), "settings_keys")
        self.assertEqual(refused(lambda r: r["expected"].pop("member_removals")), "settings_expected_keys")
        self.assertEqual(refused(lambda r: r.update(removals_folder="G:\\My Drive\\REPLACE-WITH-X")),
                         "settings_removals_folder_invalid")
        self.assertEqual(refused(lambda r: r.update(removals_folder="removals")), "settings_removals_folder_invalid")
        self.assertEqual(refused(lambda r: r["expected"].update(member_removals="maybe")), "settings_expected_value")

    def test_observe_reads_the_status_file_from_the_removals_folder_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            parsed = settings(tmp)
            for name, folder in (("stock", "stock_folder"), ("removals", "removals_folder")):
                Path(parsed[folder]).mkdir(parents=True)
                (Path(parsed[folder]) / health.STATUS_FILE).write_text(json.dumps({"from": name}), encoding="utf-8")
            obs = health.observe(parsed, task_reader=lambda path: [])
        self.assertEqual(obs["member_removals_status"], {"from": "removals"})
        self.assertEqual(obs["stock_status"], {"from": "stock"})

    def test_the_contract_is_the_vm_wrappers_own(self):
        # The checker holds its own copy of the R1 contract (the server never imports VM code at run time);
        # this pins the copy to the wrapper's lists and to the shared fixture.
        sys.path.insert(0, str(ROOT / "directlocal"))
        import xb_member_removals_status as ws  # noqa: E402

        rules = health.MemberRemovalsRules
        self.assertEqual(rules.schema, ws.STATUS_SCHEMA)
        self.assertEqual(rules.keys, ws.STATUS_KEYS)
        self.assertEqual(rules.results, ws.RESULTS)
        self.assertEqual(rules.needs_person, ws.NEEDS_PERSON_ALERTS)
        self.assertEqual(rules.run_alerts, ws.RUN_PROBLEM_ALERTS)
        self.assertEqual(rules.write_alerts, ws.WRITE_ALERTS)
        self.assertEqual(rules.surge, ws.SURGE_ALERTS)
        self.assertEqual(rules.alert_keys, ws.ALERTS_KEYS)
        self.assertEqual(rules.blocks, {"runs_24h": ws.RUNS_KEYS, "removals_24h": ws.REMOVALS_KEYS,
                                        "open": ws.OPEN_KEYS, "alerts_24h": ws.ALERTS_KEYS})
        self.assertEqual(set(rules.crashed) | {"completed", "completed_with_alerts", "refused"}, set(ws.RESULTS))
        fixture = json.loads(REMOVALS_FIXTURE.read_text(encoding="utf-8"))
        ws.check_status(fixture)
        self.assertTrue(rules().valid(fixture))

    def test_status_files_written_by_the_real_wrapper(self):
        # The real R1 wrapper (its run, judge, digest view and folder writer) with a fake child process writes
        # the file; the checker reads that folder as it is.
        sys.path.insert(0, str(ROOT / "directlocal"))
        import xb_member_removals_status as ws  # noqa: E402

        def runner_for(exit_code, answer, digest):
            def runner(argv, timeout):
                if "digest" in argv:
                    return 0, json.dumps(digest) + "\n", ""
                if "check-config" in argv:
                    return 0, json.dumps({"status": "ok", "expire_write_enabled": False,
                                          "revoke_write_enabled": False}) + "\n", ""
                return exit_code, json.dumps(answer) + "\n", ""
            return runner

        clean = {"status": "ok", "runs": {"completed": 24, "unfinished": 0}, "window": {}, "open": {},
                 "alerts": {}, "alert_refs": []}
        cases = (
            (0, {"status": "ok", "stopped": None}, clean, "OK", [], None, None),
            (2, {"status": "refused", "code": "removal_uncertain_unresolved"}, clean, "FAIL", ["run_refused"],
             None, "removal_uncertain_unresolved"),
            (3, {"status": "ok", "stopped": None},
             dict(clean, alerts={"refund_on_extend": 1, "some_new_code": 2},
                  alert_refs=[{"code": "refund_on_extend", "ref": "r-fake-001"}]),
             "WARN", ["needs_person", "run_problems"], 1, None),
            (0, {"status": "ok", "stopped": None}, dict(clean, open={"uncertain_writes": 1, "held_writes": 0}),
             "FAIL", ["writes_open"], None, None),
            (0, {"status": "ok"}, {"status": "refused", "code": "ledger_locked"}, "WARN", ["run_problems"], None, None),
            (7, {}, clean, "FAIL", ["run_crashed"], None, None),
        )
        for exit_code, answer, digest, verdict, reasons, count, detail in cases:
            with self.subTest(exit=exit_code, verdict=verdict, reasons=reasons):
                with tempfile.TemporaryDirectory() as tmp:
                    parsed = settings(tmp)
                    folder = Path(parsed["removals_folder"])
                    folder.mkdir(parents=True)
                    run = ws.RemovalsStatusRun(runner=runner_for(exit_code, answer, digest),
                                               clock=lambda: NOW - timedelta(minutes=20), stdout=io.StringIO(),
                                               stderr=io.StringIO(), python="python")
                    run.run(str(Path(tmp) / "fake-removals-config.json"), apply=False, status_dir=str(folder))
                    obs = dict(healthy_obs(), member_removals_status=health.observe(
                        parsed, task_reader=lambda path: [])["member_removals_status"])
                    e = entry(health.judge(settings(expected=removals_on()), obs, {}, NOW), "member_removals")
                self.assertEqual((e["verdict"], e["reasons"], e["count"], e["detail"], e["age_min"]),
                                 (verdict, reasons, count, detail, 20))


def courier_on():
    return dict(json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"], courier_statements="on")


def courier_copy_status(waiting, **changes):
    """The status file while a shared drive folder is set: `waiting` months are not in it yet."""

    return {**courier_status(schema="xb.courier_statements.status.v2"), "copies_waiting": waiting, **changes}


def courier_judge(status=None, now=NOW, expected=None, pauses=None, records=None, **thresholds):
    """The event with the courier job `on` (unless `expected` says otherwise) and its status file replaced by
    `status` (`None` keeps the healthy one; MISSING means no file)."""

    obs = healthy_obs()
    if status is MISSING:
        obs["courier_statements_status"] = None
    elif status is not None:
        obs["courier_statements_status"] = status
    overrides = {"expected": expected or courier_on()}
    if pauses is not None:
        overrides["pauses"] = pauses
    if thresholds:
        overrides["thresholds"] = thresholds
    return health.judge(settings(**overrides), obs, records or {}, now)


def courier_package():
    """The real downloader package (no browser is started: every portal here is a fake)."""

    if str(COURIER_PACKAGE) not in sys.path:
        sys.path.append(str(COURIER_PACKAGE))
    import courier_statement_downloader.errors as errors  # noqa: E402
    import courier_statement_downloader.files as files  # noqa: E402
    import courier_statement_downloader.run as run  # noqa: E402
    import courier_statement_downloader.status as status  # noqa: E402
    import courier_statement_downloader.config as config  # noqa: E402
    return errors, files, run, status, config


class MarketplaceNetSalesTests(unittest.TestCase):
    """#520 row 90: the marketplace job's morning run, from its own status file."""

    def shown(self, status, now=NOW):
        obs = dict(healthy_obs(), marketplace_net_sales_status=status)
        e = entry(judge(obs, now=now, expected=dict(settings()["expected"], marketplace_net_sales="on")), "marketplace_net_sales")
        return e["verdict"], e["reasons"], e["detail"], e["count"]

    def test_a_normal_morning_is_silent(self):
        self.assertEqual(self.shown(marketplace_status()), ("OK", [], None, 3))
        self.assertEqual(self.shown(marketplace_status(code="done", good_set_of="2026-11-19")), ("OK", [], None, 0))

    def test_each_thing_that_is_wrong(self):
        for changes, verdict, reason, detail, count in (
                ({"code": "rows_differ", "exit": 1, "failed_mornings": 1}, "WARN", "run_failed", "rows_differ", 3),
                ({"code": "internal_error", "exit": 3, "good_set_of": None}, "WARN", "run_failed", "internal_error", None),
                ({"emails_waiting": 2}, "WARN", "alert_send_failed", None, 3),
                ({"old_files_left": True}, "WARN", "old_files_left", None, 3),
                ({"sign_in_needed": True}, "FAIL", "sign_in_needed", None, 3),
                ({"finished_at": "2026-11-18T06:15:20+08:00"}, "WARN", "last_run_old", None, 3),  # this morning's run is missing
                ({"finished_at": "2026-11-17T06:15:20+08:00"}, "FAIL", "last_run_too_old", None, 3)):
            self.assertEqual(self.shown(marketplace_status(**changes)), (verdict, [reason], detail, count), changes)

    def test_no_new_set_for_more_than_a_week(self):
        """Monday's visit without a set shows on the Wednesday, and a second one is a FAIL."""

        for good, verdict, reasons in (("2026-11-11", "OK", []), ("2026-11-10", "WARN", ["good_set_old"]), ("2026-11-04", "WARN", ["good_set_old"]),
                                       ("2026-11-03", "FAIL", ["good_set_too_old"])):
            self.assertEqual(self.shown(marketplace_status(code="no_new_files", good_set_of=good))[:2], (verdict, reasons), good)

    def test_everything_at_once_keeps_the_code(self):
        worst = marketplace_status(code="hub_missing", exit=1, good_set_of="2026-01-05", sign_in_needed=True, emails_waiting=1, old_files_left=True,
                                   finished_at="2026-11-01T06:15:00+08:00")
        verdict, reasons, detail, _ = self.shown(worst)
        self.assertEqual((verdict, len(reasons), detail), ("FAIL", health.MAX_REASONS, "hub_missing"))

    def test_a_file_that_is_not_the_contract_is_no_status(self):
        for bad in (None, [], {}, {**marketplace_status(), "order": "x"}, *(marketplace_status(**change) for change in (
                {"schema": "x"}, {"finished_at": "2026-11-19T06:15:20"}, {"code": "Rows differ"}, {"code": 1}, {"exit": 9}, {"exit": True}, {"good_set_of": "2026-02-30"},
                {"good_set_of": "20261116"}, {"sign_in_needed": 0}, {"emails_waiting": -1}, {"emails_waiting": "1"}, {"old_files_left": None}, {"failed_mornings": None}))):
            self.assertEqual(self.shown(bad)[:2], ("FAIL", ["status_missing"]), bad)

    def test_the_job_writes_what_is_read_here(self):
        """The real file of the real job, for a good morning and one that fails."""

        sys.path.insert(0, str(ROOT / "tests"))
        import test_marketplace_daily as own  # noqa: E402 - the job with its made-up data

        case = own.DailyCase()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.started()
        case.pull("2026-12-14")
        for day, code, verdict in (("2026-12-14", "done", "OK"), ("2026-12-21", "last_run_damaged", "WARN")):
            case.morning(day, code)
            status = case.daily_status()
            now = datetime.fromisoformat(status["finished_at"]) + timedelta(minutes=75)
            self.assertEqual(self.shown(status, now)[0], verdict)
            if code == "done":
                (case.dir / "work" / "runs" / case.runs()[-1] / "run.json").unlink()


class SalesChecksTests(unittest.TestCase):
    """#520 rows 98 and 168: the nightly check of AutoCount's Shopify sales, from its own status file."""

    def shown(self, status, now=NOW):
        obs = dict(healthy_obs(), sales_checks_status=status)
        e = entry(judge(obs, now=now, expected=dict(settings()["expected"], sales_checks="on")), "sales_checks")
        return e["verdict"], e["reasons"], e["detail"], e["count"]

    def test_a_normal_morning_carries_the_count_of_new_orders(self):
        self.assertEqual(self.shown(sales_checks_status()), ("OK", [], None, 0))
        self.assertEqual(self.shown(sales_checks_status(new_to_put_right=3)), ("OK", [], None, 3))

    def test_each_thing_that_is_wrong(self):
        for changes, verdict, reasons, detail, count in (
                ({"code": "does_not_add_up", "exit": 1, "list_of": "2026-11-18"}, "WARN", ["run_failed"], "does_not_add_up", 0),
                ({"code": "key_missing", "exit": 1, "list_of": None, "no_list_since": "2026-11-16", "orders": 0}, "WARN", ["run_failed"], "key_missing", None),  # the Hub has no list at all
                ({"code": "key_missing", "exit": 1, "list_of": None, "no_list_since": "2026-11-15", "orders": 0}, "FAIL", ["list_too_old", "run_failed"], "key_missing", None),  # row 215: for more than three days
                ({"new_not_explained": 2, "not_explained": 5, "new_to_put_right": 4}, "WARN", ["order_not_explained"], None, 2),
                ({"not_explained": 5}, "OK", [], None, 0),  # seen for a week already
                ({"code": "shopify_not_reached", "exit": 1, "list_of": "2026-11-16"}, "WARN", ["run_failed"], "shopify_not_reached", 0),
                ({"code": "shopify_not_reached", "exit": 1, "list_of": "2026-11-15", "new_not_explained": 1}, "FAIL", ["list_too_old", "run_failed"], "shopify_not_reached", 4),
                ({"finished_at": "2026-11-18T05:45:00+08:00"}, "WARN", ["last_run_old"], None, 0),  # this morning's run is missing
                ({"finished_at": "2026-11-17T05:45:00+08:00"}, "FAIL", ["last_run_too_old"], None, 0)):
            self.assertEqual(self.shown(sales_checks_status(**changes)), (verdict, reasons, detail, count), changes)

    def test_a_file_that_is_not_the_contract_is_no_status(self):
        for bad in (None, [], {}, {**sales_checks_status(), "order": "x"}, *(sales_checks_status(**change) for change in (
                {"schema": "x"}, {"finished_at": "2026-11-19T05:45:00"}, {"code": "Not done"}, {"code": 1}, {"exit": 9}, {"exit": True}, {"list_of": "2026-02-30"},
                {"list_of": None}, {"list_of": None, "no_list_since": "2026-11-15"}, {"code": "key_missing", "exit": 1, "list_of": None},
                {"code": "key_missing", "exit": 1, "list_of": None, "no_list_since": "2026-02-30"}, {"code": "key_missing", "exit": 1, "no_list_since": "2026-11-15"}, {"orders": -1}, {"to_put_right": "1"}, {"new_to_put_right": None}, {"new_not_explained": True}, {"lines_without_cost": 1.5}))):
            self.assertEqual(self.shown(bad)[:2], ("FAIL", ["status_missing"]), bad)

    def test_the_job_writes_what_is_read_here(self):
        """The real file of the real job, for a good night and one that fails."""

        sys.path.insert(0, str(ROOT / "tests"))
        import test_sales_checks_daily as own  # noqa: E402 - the job with its made-up shop

        case = own.ChecksCase()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.refunded_twice(day="2026-12-18", back="2026-12-22")
        now = datetime(2026, 12, 27, 7, 30, tzinfo=SGT)
        case.job(expect="done")
        self.assertEqual(self.shown(case.status(), now), ("OK", [], None, 1))
        case.shop.rights = ("read_orders",)
        case.job(expect="shopify_rights_differ")
        self.assertEqual(self.shown(case.status(), now), ("WARN", ["run_failed"], "shopify_rights_differ", 1))

    def test_no_list_for_more_than_three_days_fails(self):
        """#520 row 215: the finance folder is away night after night, and the job itself runs well up to the copy."""

        sys.path.insert(0, str(ROOT / "tests"))
        import test_sales_checks_daily as own  # noqa: E402

        case = own.ChecksCase()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.job(expect="done", day="2026-12-20")
        case.settings["list_file"] = str(case.dir / "gone" / own.checks.LIST_FILE)
        for day, verdict, reasons in ((21, "WARN", ["run_failed"]), (23, "WARN", ["run_failed"]), (24, "FAIL", ["list_too_old", "run_failed"]), (27, "FAIL", ["list_too_old", "run_failed"])):
            case.job(expect="list_not_copied", day=f"2026-12-{day}")
            self.assertEqual(self.shown(case.status(), datetime(2026, 12, day, 7, 30, tzinfo=SGT)), (verdict, reasons, "list_not_copied", None), day)

    def test_every_code_of_the_job_can_be_shown(self):
        import sales_checks_daily as checks  # noqa: E402

        for code in checks.CODES:
            self.assertTrue(health.is_detail_code(code) and health.SalesChecksRules.code_re.fullmatch(code), code)


class MonthlyFilesTests(unittest.TestCase):
    """#520 row 224: the month job, from its own status file."""

    def shown(self, status, now=NOW):
        obs = dict(healthy_obs(), monthly_files_status=status)
        e = entry(judge(obs, now=now, expected=dict(settings()["expected"], monthly_files="on")), "monthly_files")
        return e["verdict"], e["reasons"], e["detail"]

    def test_a_missing_file_is_no_problem_of_the_job(self):
        """Its own email asks for the file, so the health email does not."""
        for changes in ({}, {"files_to_do": 0, "reminder": "nothing_missing"}, {"reminder": "sent", "exit": 1}, {"reminder": "off"}):
            self.assertEqual(self.shown(monthly_files_status(**changes)), ("OK", [], None), changes)

    def test_each_thing_that_is_wrong(self):
        for changes, verdict, reasons, detail in (
                *(({"code": code, "exit": 2, "files_to_do": None}, "WARN", ["run_failed"], code) for code in ("stopped", "pc_problem", "internal_error")),
                ({"unsent_of": "2026-11-18"}, "WARN", ["alert_send_failed"], None),
                ({"finished_at": "2026-11-19T06:20:00+08:00"}, "WARN", ["last_run_old"], None),
                ({"finished_at": "2026-11-18T05:20:00+08:00"}, "FAIL", ["last_run_too_old"], None)):
            self.assertEqual(self.shown(monthly_files_status(**changes)), (verdict, reasons, detail), changes)

    def test_a_file_that_is_not_the_contract_is_no_status(self):
        for bad in (None, [], {}, {**monthly_files_status(), "file": "x"}, *(monthly_files_status(**change) for change in (
                {"schema": "x"}, {"finished_at": "2026-11-19T07:25:12"}, {"code": "other"}, {"code": "other", "exit": 2}, {"code": None}, {"exit": 3}, {"exit": 2}, {"code": "stopped"}, {"exit": True},
                {"files_to_do": -1}, {"files_to_do": "2"}, {"reminder": "x"}, {"unsent_of": "2026-02-30"}, {"unsent_of": 1}))):
            self.assertEqual(self.shown(bad)[:2], ("FAIL", ["status_missing"]), bad)

    def test_the_job_writes_what_is_read_here(self):
        """The real file of the real job: a good look, an email that n8n did not take, and a look that stopped."""

        sys.path.insert(0, str(ROOT / "tests"))
        import marketplace_month_job as job  # noqa: E402
        import test_marketplace_month_job as own  # noqa: E402

        case = own.JobCase()
        case.setUp()
        self.addCleanup(case.doCleanups)
        now = own.MONDAY.replace(tzinfo=SGT)
        self.assertEqual(self.shown(case.job(), now), ("OK", [], None))
        case.answers = [502]
        self.assertEqual(self.shown(case.job(own.MONDAY + timedelta(days=1)), now + timedelta(days=1)), ("WARN", ["alert_send_failed"], None))
        case.upload.rename(case.dir / "away")
        self.assertEqual(self.shown(case.job(own.MONDAY + timedelta(days=1), expect=2), now + timedelta(days=1)), ("WARN", ["run_failed", "alert_send_failed"], "stopped"))
        rules = health.MonthlyFilesRules
        self.assertEqual((set(rules.codes), set(rules.reminders)), ({job.DONE, job.STOPPED, job.PC_PROBLEM, job.INTERNAL_ERROR}, {job.OFF, job.NOTHING_MISSING, job.NOT_YET, job.SENT, job.FAILED}))


class ItemPosterTests(unittest.TestCase):
    """#546 row 64: the item poster's 15-minute task on the AC2 VM, from its own codes-only status file."""

    def event(self, status, now=NOW, state="on", **kwargs):
        return judge(dict(healthy_obs(), item_poster_status=status), now=now, expected=dict(settings()["expected"], item_poster=state), **kwargs)

    def shown(self, status, now=NOW):
        e = entry(self.event(status, now), "item_poster")
        return e["verdict"], e["reasons"], e["detail"]

    def test_each_thing_that_is_wrong(self):
        for changes, verdict, reasons, detail in (
                ({}, "OK", [], None),
                ({"dry_run": True}, "OK", [], None),
                ({"book_live": False}, "OK", [], None),
                ({"finished_at": "2026-11-19T06:45:00+08:00"}, "OK", [], None),  # 45 minutes: three runs
                ({"finished_at": "2026-11-19T06:42:00+08:00"}, "WARN", ["last_run_old"], None),
                ({"finished_at": "2026-11-19T05:27:00+08:00"}, "FAIL", ["last_run_too_old"], None),
                ({"result": "stopped"}, "WARN", ["stopped"], None),
                ({"result": "stopped", "code": "rows_file_too_old"}, "WARN", ["stopped", "run_problem"], "rows_file_too_old"),
                ({"result": "attention", "code": "ac2_login_refused"}, "WARN", ["run_problem"], "ac2_login_refused"),
                ({"result": "attention", "code": "check_first", "finished_at": "2026-11-18T05:27:00+08:00"}, "FAIL", ["last_run_too_old", "run_problem"], "check_first")):
            self.assertEqual(self.shown(item_poster_status(**changes)), (verdict, reasons, detail), changes)

    def test_a_file_that_is_not_the_contract_is_no_status(self):
        good = item_poster_status()
        for bad in (None, [], {}, {**good, "item_code": "x"}, {k: v for k, v in good.items() if k != "dry_run"}, *(item_poster_status(**change) for change in (
                {"schema": "x"}, {"finished_at": "2026-11-19T07:27:41"}, {"finished_at": None}, {"book_live": 1}, {"dry_run": None}, {"result": "done"}, {"result": ["ok"]},
                {"code": "rows_file_too_old"}, {"result": "attention"}, {"result": "attention", "code": "Login failed"}, {"result": "attention", "code": 5},
                {"result": "attention", "code": ""}, {"result": "attention", "code": "item_10042"}, {"result": "attention", "code": "x" * 61}))):
            self.assertEqual(self.shown(bad)[:2], ("FAIL", ["status_missing"]), bad)

    def test_the_poster_writes_what_is_read_here(self):
        """The real file of the real tool: a good run, a problem, a STOP file, and a tool that then stands still."""

        sys.path.insert(0, str(ROOT / "tests"))
        import test_autocount_item_poster as own  # noqa: E402 - the tool with its made-up book

        case = own.PosterCase()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.start()

        def shown(minutes=3):
            return self.shown(json.loads((case.tmp / "queue" / "status" / health.STATUS_FILE).read_text(encoding="ascii")), case.now + timedelta(minutes=minutes))

        case.run_twice(own.row(1))
        self.assertEqual(shown(), ("OK", [], None))
        self.assertEqual(shown(50), ("WARN", ["last_run_old"], None))
        self.assertEqual(shown(125), ("FAIL", ["last_run_too_old"], None))
        case.later(61)  # nobody reads the sheet any more
        case.main("run")
        self.assertEqual(shown(), ("WARN", ["run_problem"], "rows_file_too_old"))
        (case.tmp / "state" / "STOP").touch()
        case.main("run")
        self.assertEqual(shown(), ("WARN", ["stopped"], None))

    def test_nothing_is_said_before_the_switch_on(self):
        self.assertEqual((settings()["expected"]["item_poster"], settings()["expected"]["item_import"]), ("not_installed", "not_installed"))
        for state in ("not_installed", "off"):
            event = self.event(None, state=state)
            self.assertEqual((entry(event, "item_poster")["verdict"], problems(event)), ("NA", []))
        self.assertEqual(problems(self.event(None)), [("item_poster", "FAIL", ["status_missing"])])

    def test_the_settings_need_the_folder_and_both_jobs(self):
        def refused(mutate):
            raw = raw_settings("C:\\fake-root")
            mutate(raw)
            with self.assertRaises(health.SettingsError) as caught:
                health.parse_settings(raw, NOW)
            return caught.exception.code

        self.assertEqual(refused(lambda r: r.pop("item_poster_folder")), "settings_keys")
        self.assertEqual(refused(lambda r: r.update(item_poster_folder="status")), "settings_item_poster_folder_invalid")
        for job in ("item_poster", "item_import"):
            self.assertEqual(refused(lambda r: r["expected"].pop(job)), "settings_expected_keys")

    def test_only_its_status_file_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            parsed = settings(tmp)
            Path(parsed["item_poster_folder"]).mkdir(parents=True)
            (Path(parsed["item_poster_folder"]) / health.STATUS_FILE).write_text(json.dumps({"from": "items"}), encoding="utf-8")
            obs = health.observe(parsed, task_reader=lambda path: [])
        self.assertEqual((obs["item_poster_status"], obs["ap_poster_status"]), ({"from": "items"}, None))


class AutoSyncListTests(unittest.TestCase):
    """#546 rows 3, 82 and 85: the daily list of items that need auto-sync, from its own codes-only status file."""

    FAILED = {"code": "source_error", "exit": 1, "email": "run_failed", "source": None, "in_stock": None, "no_stock": None, "no_item": None}

    def event(self, status, now=NOW, state="on"):
        return judge(dict(healthy_obs(), auto_sync_list_status=status), now=now, expected=dict(settings()["expected"], auto_sync_list=state))

    def shown(self, status, now=NOW):
        e = entry(self.event(status, now), "auto_sync_list")
        return e["verdict"], e["reasons"], e["detail"], e["count"]

    def test_each_thing_that_is_wrong(self):
        failed = {**self.FAILED, "list_of": "2026-11-16"}
        for changes, want in (
                ({}, ("OK", [], None, 0)),
                ({"email": "nothing_to_tell", "source": "old"}, ("OK", [], None, 0)),  # an old source is told by its own email
                (failed, ("WARN", ["run_failed"], "source_error", 3)),
                ({**failed, "list_of": None}, ("WARN", ["run_failed"], "source_error", None)),
                ({"code": "delivery_failed", "exit": 1, "list_of": "2026-11-18"}, ("WARN", ["run_failed"], "delivery_failed", 1)),
                *(({"email": email}, ("WARN", ["alert_send_failed"], None, 0)) for email in ("disabled", "no_send", "send_failed", "secret_unavailable", "error")),
                ({"finished_at": "2026-11-18T07:30:00+08:00", "list_of": "2026-11-18"}, ("OK", [], None, 1)),
                ({"finished_at": "2026-11-18T06:55:11+08:00", "list_of": "2026-11-18"}, ("WARN", ["last_run_old"], None, 1)),
                ({"finished_at": "2026-11-17T06:55:11+08:00", "list_of": "2026-11-17"}, ("FAIL", ["last_run_too_old"], None, 2))):
            self.assertEqual(self.shown(auto_sync_status(**changes)), want, changes)

    def test_a_file_that_is_not_the_contract_is_no_status(self):
        good = auto_sync_status()
        for bad in (None, [], {}, {**good, "item": "x"}, {k: v for k, v in good.items() if k != "source"}, *(auto_sync_status(**change) for change in (
                {"schema": "x"}, {"finished_at": "2026-11-19T06:55:11"}, {"code": "failed"}, {"exit": 1}, {"exit": "0"}, {"code": 5}, {"email": "maybe"}, {"email": None},
                {"email": "run_failed"}, {"source": "stale"}, {"source": None}, {"in_stock": None}, {"no_stock": -1}, {"no_item": 1.5}, {"list_of": None},
                {"list_of": "19 Nov"}, {"list_of": 20261119}, {**self.FAILED, "in_stock": 1}, {**self.FAILED, "code": "Login failed for X"}))):
            self.assertEqual(self.shown(bad)[:2], ("FAIL", ["status_missing"]), bad)

    def test_the_job_writes_what_is_read_here(self):
        """The real file of the real job: a good run, a failed read, a lost email, and a job that then stands still."""

        sys.path.insert(0, str(ROOT / "tests"))
        import test_autocount_auto_sync_list as own  # noqa: E402 - the job with its made-up book

        case = own.JobCase()
        case.setUp()
        self.addCleanup(case.doCleanups)

        def shown(day, minutes=40):
            return self.shown(case.file(health.STATUS_FILE), own.DAY_1 + timedelta(days=day - 1, minutes=minutes))

        case.book.item("JKT-1", stock={"HQ": 1})
        case.run_day(1)
        self.assertEqual(shown(1), ("OK", [], None, 0))
        self.assertEqual(shown(2), ("WARN", ["last_run_old"], None, 1))
        self.assertEqual(shown(3), ("FAIL", ["last_run_too_old"], None, 2))
        case.book.fail = [own.stock.SourceReadError("SQL read failed")]
        case.run_day(2)
        self.assertEqual(shown(2), ("WARN", ["run_failed"], "source_error", 1))
        case.book.item("JKT-2", stock={"HQ": 1})
        case.answer = 502
        case.run_day(3)
        self.assertEqual(shown(3), ("WARN", ["alert_send_failed"], None, 0))
        self.assertEqual(set(own.job.EMAIL_CODES), set(health.AutoSyncListRules.emails))
        for code in own.job.FAILURE_CLASSES:
            self.assertTrue(health.is_detail_code(code) and health.AutoSyncListRules.code_re.fullmatch(code), code)

    def test_nothing_is_said_before_the_switch_on(self):
        self.assertEqual(settings()["expected"]["auto_sync_list"], "not_installed")
        for state in ("not_installed", "off"):
            event = self.event(None, state=state)
            self.assertEqual((entry(event, "auto_sync_list")["verdict"], problems(event)), ("NA", []))
        self.assertEqual(problems(self.event(None)), [("auto_sync_list", "FAIL", ["status_missing"])])

    def test_the_settings_need_the_folder_and_the_job(self):
        def refused(mutate):
            raw = raw_settings("C:\\fake-root")
            mutate(raw)
            with self.assertRaises(health.SettingsError) as caught:
                health.parse_settings(raw, NOW)
            return caught.exception.code

        self.assertEqual(refused(lambda r: r.pop("auto_sync_folder")), "settings_keys")
        self.assertEqual(refused(lambda r: r.update(auto_sync_folder="list")), "settings_auto_sync_folder_invalid")
        self.assertEqual(refused(lambda r: r["expected"].pop("auto_sync_list")), "settings_expected_keys")

    def test_only_its_status_file_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            parsed = settings(tmp)
            Path(parsed["auto_sync_folder"]).mkdir(parents=True)
            (Path(parsed["auto_sync_folder"]) / health.STATUS_FILE).write_text(json.dumps({"from": "list"}), encoding="utf-8")
            obs = health.observe(parsed, task_reader=lambda path: [])
        self.assertEqual((obs["auto_sync_list_status"], obs["item_poster_status"]), ({"from": "list"}, None))


class MemberWatchTests(unittest.TestCase):
    """#268 rows 145 and 185: the weekly member check, from its own codes-only status file."""

    MONDAY = datetime(2026, 11, 23, 7, 30, tzinfo=SGT)

    def event(self, status, now=MONDAY, state="on", **settings_too):
        return judge(dict(healthy_obs(), member_watch_status=status), now=now, expected=dict(settings()["expected"], member_watch=state), **settings_too)

    def shown(self, status, now=MONDAY):
        e = entry(self.event(status, now), "member_watch")
        return e["verdict"], e["reasons"], e["detail"]

    def test_each_thing_that_is_wrong(self):
        good = member_watch_status("2026-11-23")
        failed = {"count": None, "count_code": "shopify_transport_failed"}
        for status, want in (
                (good, ("OK", [], None)),  # whom to look at is a list, not a problem of the job
                ({**good, **failed}, ("WARN", ["run_failed"], "shopify_transport_failed")),
                ({**good, "pairs": None, "pairs_code": "sync_ledger_missing"}, ("WARN", ["run_failed"], "sync_ledger_missing")),
                ({**good, "pairs": dict(good["pairs"], compared_at="2026-11-22T05:00")}, ("OK", [], None)),
                ({**good, "pairs": dict(good["pairs"], compared_at="2026-11-21T05:00")}, ("WARN", ["comparison_old"], None)),
                ({**good, "pairs": dict(good["pairs"], compared_at=None, to_look_at=0, listed=[])}, ("WARN", ["comparison_old"], None)),
                (member_watch_status("2026-11-16"), ("WARN", ["last_run_old"], None)),  # this morning's run is missing
                (member_watch_status("2026-11-09"), ("FAIL", ["last_run_too_old"], None))):
            self.assertEqual(self.shown(status), want, status)
        self.assertEqual(self.shown(good, datetime(2026, 11, 29, 7, 30, tzinfo=SGT)), ("OK", [], None))  # until the next Monday

    def test_the_list_goes_out_once_in_the_first_check_after_the_run(self):
        good = member_watch_status("2026-11-23")
        self.assertEqual(self.event(good)["member_watch"], {
            "pairs": 3, "listed": good["pairs"]["listed"], "customers": 4, "linked_twice": 1,
            "classes": [{"code": "backfill_no_phone", "count": 3}, {"code": "gap", "count": 1}]})
        for day in range(24, 30):
            self.assertNotIn("member_watch", self.event(good, datetime(2026, 11, day, 7, 30, tzinfo=SGT)))
        late = {**good, "finished_at": "2026-11-23T10:05:00+08:00"}  # the server was off on Monday morning
        self.assertIn("member_watch", self.event(late, datetime(2026, 11, 24, 7, 30, tzinfo=SGT)))
        self.assertNotIn("member_watch", self.event(None))
        self.assertNotIn("member_watch", self.event(good, state="off"))
        pause = [{"job": "member_watch", "until": "2026-11-24T09:00", "reason_code": "maintenance"}]
        self.assertNotIn("member_watch", self.event(good, pauses=pause))
        one_part = self.event({**good, "pairs": None, "pairs_code": "sync_ledger_missing"})["member_watch"]
        self.assertEqual((one_part["pairs"], one_part["listed"], one_part["customers"]), (0, [], 4))

    def test_a_file_that_is_not_the_contract_is_no_status(self):
        good = member_watch_status("2026-11-23")

        def part(name, **changes):
            return {**good, name: {**good[name], **changes}}
        first = good["pairs"]["listed"][0]
        for bad in (None, [], {}, {**good, "name": "x"}, {k: v for k, v in good.items() if k != "count"}, {**good, "schema": "x"},
                    {**good, "finished_at": "2026-11-23T06:15:00"}, {**good, "finished_at": 5}, {**good, "pairs": None}, {**good, "count": None},
                    {**good, "pairs_code": "failed"}, {**good, "pairs_code": "12345678", "pairs": None}, {**good, "count_code": None, "count": None},
                    part("pairs", to_look_at=2), part("pairs", compared=-1), part("pairs", compared_at="today"), part("pairs", compared_at="2026-13-40T05:00"),
                    part("pairs", listed=None), part("pairs", listed=[first, first, {**first, "customer": "1001"}]),
                    part("pairs", listed=[first, first, {**first, "member": "4567"}]), part("pairs", listed=[first, first, {**first, "differs": []}]),
                    part("pairs", listed=[first, first, {**first, "differs": ["email", "phone"]}]), part("pairs", listed=[first, first, {**first, "ref": "x"}]),
                    part("count", classes={"gap": 3}), part("count", classes={"other": 4}), part("count", classes={"gap": 4, "backfill_no_name": 0}),
                    part("count", linked_twice=True), part("count", extra=1)):
            self.assertEqual(self.shown(bad)[:2], ("FAIL", ["status_missing"]), bad)

    def test_the_closed_lists_are_the_writers(self):
        sys.path.insert(0, str(ROOT / "directlocal"))
        import xb_member_match  # noqa: E402
        import xb_member_watch_status as writer  # noqa: E402

        rules = health.MemberWatchRules
        self.assertEqual((rules.schema, rules.classes, rules.differs, rules.max_listed),
                         (writer.STATUS_SCHEMA, writer.CLASSES, xb_member_match.PAIR_DIFFERS, writer.MAX_LISTED))

    def test_nothing_is_said_before_the_switch_on(self):
        self.assertEqual(settings()["expected"]["member_watch"], "not_installed")
        event = self.event(None, state="not_installed")
        self.assertEqual((entry(event, "member_watch")["verdict"], entry(event, "member_watch")["reasons"]), ("NA", []))

    def test_the_settings_need_the_folder_and_only_the_status_file_is_read(self):
        for mutate, code in ((lambda r: r.pop("member_watch_folder"), "settings_keys"),
                             (lambda r: r.update(member_watch_folder="watch"), "settings_member_watch_folder_invalid"),
                             (lambda r: r["expected"].pop("member_watch"), "settings_expected_keys")):
            raw = raw_settings("C:\\fake-root")
            mutate(raw)
            with self.assertRaises(health.SettingsError) as caught:
                health.parse_settings(raw, NOW)
            self.assertEqual(caught.exception.code, code)
        with tempfile.TemporaryDirectory() as tmp:
            parsed = settings(tmp)
            Path(parsed["member_watch_folder"]).mkdir(parents=True)
            (Path(parsed["member_watch_folder"]) / health.STATUS_FILE).write_text(json.dumps({"from": "watch"}), encoding="utf-8")
            obs = health.observe(parsed, task_reader=lambda path: [])
        self.assertEqual((obs["member_watch_status"], obs["member_sync_status"]), ({"from": "watch"}, None))


class CourierStatementsTests(unittest.TestCase):
    """#342 S2: the courier statement downloader's daily run on this PC, judged from the codes-only status file
    its run writes into its state folder (courier_statement_downloader/status.py)."""

    def courier(self, status=None, **kwargs):
        return entry(courier_judge(status, **kwargs), "courier_statements")

    def test_a_normal_morning_is_silent(self):
        event = courier_judge()
        e = entry(event, "courier_statements")
        # 07:30 on the 19th - 09:31:07 on the 18th = 21 h 58 min; October (last month) is filed.
        self.assertEqual((e["state"], e["verdict"], e["reasons"], e["since"], e["age_min"], e["count"], e["detail"]),
                         ("on", "OK", [], None, 1318, None, None))
        self.assertEqual(problems(event), [])
        # Nothing due, a keep-alive visit, a download, last month already filed, or not listed yet before the
        # 12th: all silent.
        for code, action, exit_code in (("LL_NOTHING_DUE", "none", 0), ("LL_OK", "download", 0),
                                        ("LL_ALREADY_FILED", "download", 0), ("LL_RUN_IN_PROGRESS", "none", 40)):
            self.assertEqual(self.courier(courier_status(code=code, action=action, exit=exit_code))["verdict"], "OK",
                             code)
        early = datetime(2026, 11, 12, 7, 30, tzinfo=SGT)
        not_yet = courier_status(finished_at="2026-11-11T09:31:07+08:00", code="LL_NOT_YET_AVAILABLE",
                                 action="download", exit=10, last_filed_month="2026-09")
        self.assertEqual(self.courier(not_yet, now=early)["verdict"], "OK")

    def test_every_fail_and_warn_reason_from_the_fixture(self):
        cases = (
            # FAIL
            ("status_missing", MISSING, "FAIL", None, None),
            ("last_run_too_old", courier_status(finished_at="2026-11-17T05:29:00+08:00"), "FAIL", None, None),
            ("run_stopped", courier_status(code="LL_LAYOUT_DRIFT", action="download", exit=30), "FAIL", None,
             "ll_layout_drift"),
            ("statement_missing", courier_status(last_filed_month="2026-09"), "FAIL", None, None),
            # WARN
            ("last_run_old", courier_status(finished_at="2026-11-18T05:29:00+08:00"), "WARN", None, None),
            ("sign_in_needed", courier_status(code="LL_SIGN_IN_NEEDED", action="latched", exit=20), "WARN", None,
             None),
            ("months_missed", courier_status(missed_months=2), "WARN", 2, None),
            ("copy_failed", courier_copy_status(2, code="LL_COPY_FAILED", action="download", exit=30), "WARN", None,
             None),
        )
        for reason, status, verdict, count, detail in cases:
            with self.subTest(reason=reason):
                event = courier_judge(status)
                e = entry(event, "courier_statements")
                self.assertEqual((e["verdict"], e["reasons"], e["count"], e["detail"]), (verdict, [reason], count, detail))
                self.assertEqual(e["since"], "2026-11-19")
                self.assertEqual(problems(event), [("courier_statements", verdict, [reason])])
        # Every reason of the job is covered above (pause_expired has its own test).
        self.assertEqual({c[0] for c in cases} | {"pause_expired"}, set(health.REASONS["courier_statements"]))

    def test_the_copy_to_the_shared_drive_is_judged_only_from_the_status_that_carries_it(self):
        self.assertEqual(self.courier(courier_copy_status(0))["verdict"], "OK")
        # The run stopped for its own reason and a copy waits too: both show, the stop's code kept.
        e = self.courier(courier_copy_status(1, code="LL_LAYOUT_DRIFT", action="download", exit=30))
        self.assertEqual((e["verdict"], e["reasons"], e["detail"]),
                         ("FAIL", ["run_stopped", "copy_failed"], "ll_layout_drift"))
        # A failed copy with no waiting month, or in a file without the count, is not the downloader's shape.
        bad = [courier_copy_status(n) for n in (-1, 121, 1.5, True, None, "0")]
        bad += [courier_copy_status(0, code="LL_COPY_FAILED", exit=30), courier_status(code="LL_COPY_FAILED", exit=30),
                courier_copy_status(0, schema="xb.courier_statements.status.v1"),
                courier_status(schema="xb.courier_statements.status.v2")]
        for status in bad:
            with self.subTest(status=sorted(status.items(), key=str)):
                self.assertEqual(self.courier(status)["reasons"], ["status_missing"])

    def test_status_missing_covers_any_file_that_is_not_the_contract(self):
        def without(key):
            status = courier_status()
            status.pop(key)
            return status

        bad = (
            [], "text", {}, without("missed_months"), dict(courier_status(), extra=1),
            courier_status(schema="xb.courier_statements.status.v0"),
            courier_status(finished_at="2026-11-18T09:31:07"),                 # no offset
            courier_status(finished_at="2026-11-18T09:31:07Z"),
            courier_status(finished_at="2026-11-18T01:31:07+00:00"),           # not Singapore time
            courier_status(action="list"), courier_status(code="LL_SOMETHING_NEW"),
            courier_status(exit=30),                                            # exit not the code's own
            courier_status(code="LL_LAYOUT_DRIFT", exit=0),
            courier_status(exit="0"), courier_status(exit=True), courier_status(exit=-1),
            courier_status(keep_alive_only="no"), courier_status(keep_alive_only=None),
            courier_status(last_filed_month="2026-13"), courier_status(last_filed_month="2026-1"),
            courier_status(last_filed_month=202610), courier_status(last_filed_month="2026-10-01"),
            courier_status(missed_months=-1), courier_status(missed_months=1.5), courier_status(missed_months=True),
            courier_status(missed_months=121), courier_status(missed_months=None),
        )
        for status in bad:
            with self.subTest(status=status if not isinstance(status, dict) else sorted(status.items())[:4]):
                e = self.courier(status)
                self.assertEqual((e["verdict"], e["reasons"], e["age_min"], e["detail"], e["count"]),
                                 ("FAIL", ["status_missing"], None, None, None))

    def test_every_stopped_code_goes_out_as_the_detail(self):
        errors, _, _, _, _ = courier_package()
        # A failed copy has its own row (copy_failed): the statement is filed on this PC.
        stopped = [code for code, (exit_code, _) in errors.CODES.items()
                   if exit_code in (2, 30) and code != "LL_COPY_FAILED"]
        self.assertEqual(sorted(stopped), sorted([
            "LL_CONFIG_INVALID", "LL_BROWSER_UNAVAILABLE", "LL_LAYOUT_DRIFT", "LL_FILE_INVALID", "LL_GUARD_BLOCKED",
            "LL_DUPLICATE_CONFLICT", "LL_STATE_ERROR", "LL_UNEXPECTED_ERROR"]))
        for code in stopped:
            e = self.courier(courier_status(code=code, action="download", exit=errors.CODES[code][0]))
            self.assertEqual((e["verdict"], e["reasons"], e["detail"]), ("FAIL", ["run_stopped"], code.lower()), code)
            self.assertTrue(health.is_detail_code(e["detail"]), code)
        # A wrong-account latch is a sign-in too.
        e = self.courier(courier_status(code="LL_WRONG_ACCOUNT", action="download", exit=20))
        self.assertEqual((e["verdict"], e["reasons"], e["detail"]), ("WARN", ["sign_in_needed"], None))

    def test_last_months_statement_is_due_after_the_12th(self):
        def at(day, last, **changes):
            now = datetime(day.year, day.month, day.day, 7, 30, tzinfo=SGT)
            finished = (now - timedelta(hours=22)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
            return self.courier(courier_status(finished_at=finished, last_filed_month=last, **changes), now=now)

        # The 12th still waits (the portal may release late); the 13th does not.
        self.assertEqual(at(date(2026, 12, 12), "2026-10")["reasons"], [])
        self.assertEqual(at(date(2026, 12, 13), "2026-10")["reasons"], ["statement_missing"])
        self.assertEqual(at(date(2026, 12, 13), "2026-11")["reasons"], [])
        self.assertEqual(at(date(2026, 12, 13), None)["reasons"], ["statement_missing"])
        # Across the year end: in January, December is last month.
        self.assertEqual(at(date(2027, 1, 13), "2026-11")["reasons"], ["statement_missing"])
        self.assertEqual(at(date(2027, 1, 13), "2026-12")["reasons"], [])
        self.assertEqual(at(date(2027, 1, 2), "2026-10")["reasons"], [])
        # While the downloader only keeps the sign-in alive (live step L3), no statement is expected.
        self.assertEqual(at(date(2026, 12, 20), None, keep_alive_only=True)["reasons"], [])
        # A stop and a missing month show together, the stop's code kept.
        e = at(date(2026, 12, 13), "2026-10", code="LL_NOT_YET_AVAILABLE", action="download", exit=10)
        self.assertEqual((e["verdict"], e["reasons"], e["detail"]), ("FAIL", ["statement_missing"], None))

    def test_worst_case_keeps_the_fail_reasons_and_their_detail(self):
        status = courier_status(finished_at="2026-11-16T09:31:07+08:00", code="LL_GUARD_BLOCKED", action="download",
                                exit=30, last_filed_month="2026-08", missed_months=3)
        pauses = [{"job": "courier_statements", "until": "2026-11-18T18:00", "reason_code": "maintenance"}]
        e = self.courier(status, pauses=pauses)
        self.assertEqual(e["reasons"], ["pause_expired", "last_run_too_old", "run_stopped", "statement_missing",
                                        "months_missed"])
        self.assertEqual((e["verdict"], e["detail"], e["count"]), ("FAIL", "ll_guard_blocked", 3))

    def test_thresholds_can_be_overridden(self):
        self.assertEqual((settings()["thresholds"]["courier_warn_age"], settings()["thresholds"]["courier_fail_age"]),
                         (1560, 3000))
        # Exactly at a threshold is still fine; one minute over is not.
        self.assertEqual(self.courier(courier_status(finished_at="2026-11-18T05:30:00+08:00"))["verdict"], "OK")
        self.assertEqual(self.courier(courier_status(finished_at="2026-11-17T05:30:00+08:00"))["reasons"],
                         ["last_run_old"])
        self.assertEqual(self.courier(courier_status(), courier_warn_age=600)["reasons"], ["last_run_old"])
        self.assertEqual(self.courier(courier_status(), courier_warn_age=600, courier_fail_age=1200)["reasons"],
                         ["last_run_too_old"])
        for bad in ({"courier_warn_age": 30}, {"courier_fail_age": 99999},
                    {"courier_warn_age": 1600, "courier_fail_age": 1600}):
            raw = raw_settings("C:\\fake-root")
            raw["thresholds"].update(bad)
            with self.assertRaises(health.SettingsError, msg=bad):
                health.parse_settings(raw, NOW)

    def test_not_installed_off_and_paused_show_no_problem(self):
        broken = courier_status(code="LL_LAYOUT_DRIFT", action="download", exit=30, last_filed_month=None)
        for state in ("not_installed", "off"):
            event = courier_judge(broken, expected=dict(courier_on(), courier_statements=state))
            e = entry(event, "courier_statements")
            self.assertEqual((e["state"], e["verdict"], e["reasons"], e["detail"], e["since"]),
                             (state, "NA", [], None, None))
            self.assertEqual(problems(event), [])
        # The example settings start the job not_installed: merging changes nothing until its live step.
        example = json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"]
        self.assertEqual(example["courier_statements"], "not_installed")
        self.assertEqual(entry(courier_judge(MISSING, expected=example), "courier_statements")["verdict"], "NA")
        pauses = [{"job": "courier_statements", "until": "2026-11-20T18:00", "reason_code": "maintenance"}]
        e = self.courier(broken, pauses=pauses)
        self.assertEqual((e["state"], e["verdict"], e["reasons"], e["until"], e["pause_reason"]),
                         ("paused", "NA", [], "2026-11-20T18:00", "maintenance"))

    def test_since_repeats_from_the_checkers_own_records(self):
        records = {d: record(d, {"courier_statements": "FAIL"}) for d in ("2026-11-17", "2026-11-18")}
        e = self.courier(courier_status(last_filed_month="2026-09"), records=records)
        self.assertEqual((e["verdict"], e["since"]), ("FAIL", "2026-11-17"))

    def test_settings_need_the_courier_folder_and_the_job(self):
        def refused(mutate):
            raw = raw_settings("C:\\fake-root")
            mutate(raw)
            with self.assertRaises(health.SettingsError) as caught:
                health.parse_settings(raw, NOW)
            return caught.exception.code

        # The live settings file from before this change is refused loudly, not half-read (HR1's lesson: every
        # key is needed even while the job is not_installed).
        self.assertEqual(refused(lambda r: r.pop("courier_folder")), "settings_keys")
        self.assertEqual(refused(lambda r: r["expected"].pop("courier_statements")), "settings_expected_keys")
        self.assertEqual(refused(lambda r: r.update(courier_folder="C:\\REPLACE-WITH-COURIER-STATE-FOLDER")),
                         "settings_courier_folder_invalid")
        self.assertEqual(refused(lambda r: r.update(courier_folder="state")), "settings_courier_folder_invalid")
        self.assertEqual(refused(lambda r: r.update(courier_folder="\\\\server\\share\\state")),
                         "settings_courier_folder_invalid")
        self.assertEqual(refused(lambda r: r["expected"].update(courier_statements="maybe")),
                         "settings_expected_value")

    def test_observe_reads_the_status_file_from_the_courier_folder_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            parsed = settings(tmp)
            for name, folder in (("removals", "removals_folder"), ("courier", "courier_folder")):
                Path(parsed[folder]).mkdir(parents=True)
                (Path(parsed[folder]) / health.STATUS_FILE).write_text(json.dumps({"from": name}), encoding="utf-8")
            obs = health.observe(parsed, task_reader=lambda path: [])
        self.assertEqual(obs["courier_statements_status"], {"from": "courier"})
        self.assertEqual(obs["member_removals_status"], {"from": "removals"})

    def test_the_contract_is_the_downloaders_own(self):
        # The checker holds its own copy of the downloader's status contract (the checker never imports the
        # downloader at run time); this pins the copy to the downloader's lists and to the shared fixture.
        errors, files, _, status, _ = courier_package()
        rules = health.CourierStatementsRules
        self.assertEqual(rules.schema, status.STATUS_SCHEMA)
        self.assertEqual(rules.keys, status.STATUS_KEYS)
        self.assertEqual(rules.schema_copy, status.STATUS_SCHEMA_COPY)
        self.assertEqual(rules.keys + ("copies_waiting",), status.STATUS_KEYS_COPY)
        self.assertEqual(rules.actions, status.ACTIONS)
        self.assertEqual(rules.codes, {code: exit_code for code, (exit_code, _) in errors.CODES.items()})
        self.assertEqual(rules.sign_in, errors.LATCH_CODES)
        self.assertEqual(rules.statement_due_after_day, files.ALERT_AFTER_DAY)
        self.assertEqual(rules.missed_max, status.MISSED_MAX)
        self.assertEqual(health.STATUS_FILE, status.STATUS_FILENAME)
        fixture = json.loads(COURIER_FIXTURE.read_text(encoding="utf-8"))
        self.assertTrue(rules().valid(fixture))
        built = status.build_status(finished_at=datetime(2026, 11, 18, 9, 31, 7, tzinfo=SGT), action="keep_alive",
                                    code="LL_OK", keep_alive_only=False, last_filed_month="2026-10", missed_months=0)
        self.assertEqual(built, fixture)

    def test_status_files_written_by_the_real_daily_run(self):
        # The real downloader (its daily run, store, catch-up and StatusFile) with a fake portal and a fake saved
        # sign-in writes the file into its state folder; the checker reads that folder as it is.
        _, _, run, status, config = courier_package()

        class SignedIn:
            def acl_problem(self):
                return None

            def has_sign_in(self):
                return True

        class Portal:
            def __init__(self, months, stop=None):
                self.months, self.stop = months, stop

            def factory(self, cfg, guard):
                self.cfg = cfg
                return self

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def open_session(self):
                if self.stop:
                    raise run.CourierError(*self.stop)
                return {"match": True, "masked": self.cfg.masked_account}

            def keep_alive(self):
                pass

            def list_statements(self):
                return list(self.months)

            def download(self, month, kind):
                if kind == "summary":
                    return b"%PDF-1.4\n% fake statement " + month.encode("ascii") + b"\n%%EOF\n", False
                return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 1528, False

        class Silent:
            def send(self, payload):
                return "disabled"

        cases = (
            # (run day, months listed, stop, health check time, verdict, reasons, detail, count)
            (date(2026, 11, 3), ("2026-10",), None, datetime(2026, 11, 4, 7, 30, tzinfo=SGT), "OK", [], None, None),
            (date(2026, 11, 13), ("2026-09",), None, datetime(2026, 11, 14, 7, 30, tzinfo=SGT), "FAIL",
             ["statement_missing"], None, None),
            (date(2026, 11, 3), ("2026-10",), ("LL_SIGN_IN_NEEDED", "login_page"),
             datetime(2026, 11, 4, 7, 30, tzinfo=SGT), "WARN", ["sign_in_needed"], None, None),
            (date(2026, 11, 3), ("2026-10",), ("LL_LAYOUT_DRIFT", ""), datetime(2026, 11, 4, 7, 30, tzinfo=SGT),
             "FAIL", ["run_stopped"], "ll_layout_drift", None),
            (date(2026, 11, 3), ("2026-10", "2026-08"), None, datetime(2026, 11, 4, 7, 30, tzinfo=SGT), "WARN",
             ["months_missed"], None, 1),
            # The shared drive folder is set but not there (Google Drive is not running on this PC).
            (date(2026, 11, 3), ("2026-10",), "no shared drive", datetime(2026, 11, 4, 7, 30, tzinfo=SGT), "WARN",
             ["copy_failed"], None, None),
        )
        for day, months, stop, check_at, verdict, reasons, detail, count in cases:
            with self.subTest(day=day, months=months, stop=stop), tempfile.TemporaryDirectory() as tmp:
                parsed = settings(tmp)
                state = Path(parsed["courier_folder"])
                cfg = config.parse_config({
                    "schema": "courier-statement-config/v2",
                    "portal": {"name": "Courier", "base_url": "https://portal.example.com",
                               "statements_path": "/settings/statements", "login_paths": ["/login"]},
                    "guard": {"writes": [{"purpose": "refresh", "method": "POST", "host": "portal.example.com",
                                          "path": "/index.php/", "operations": ["_m=refresh_token"]}],
                              "download_paths": ["/files/{id}"]},
                    "session": {"profile_dir": str(Path(tmp) / "courier" / "profile")},
                    "account": {"expected_sha256": "0" * 64, "masked": "***ltd",
                                "source": {"operation": "_m=get_corporate", "field": "data.corp_name"}},
                    "alert": {"enabled": False},
                    "selectors": {k: "#" + k for k in ("logged_in", "statement_row", "row_month",
                                                        "summary_download", "breakdown_download")},
                    "files": {"label": "Courier"},
                    "paths": {"state_dir": str(state), "staging_dir": str(Path(tmp) / "courier" / "staging"),
                              **({"drive_dir": str(Path(tmp) / "gone")} if stop == "no shared drive" else {})},
                })
                if count:  # August was filed long ago; September is no longer listed
                    store = run.StatementStore(cfg.state_dir, cfg.staging_dir)
                    portal = Portal(months)
                    for kind in ("summary", "breakdown"):
                        data, _ = portal.download("2026-08", kind)
                        store.stage("2026-08", kind, "2026-08 %s" % kind, data)
                finished = check_at - timedelta(hours=22)
                result = run.run_command(cfg, "run", today=day, portal_factory=Portal(months, stop if isinstance(stop, tuple) else None).factory,
                                         alert_sender=Silent(), profile=SignedIn(),
                                         status_file=status.StatusFile(state, clock=lambda f=finished: f))
                self.assertNotIn("status_file", result)
                obs = dict(healthy_obs(), courier_statements_status=health.observe(
                    parsed, task_reader=lambda path: [])["courier_statements_status"])
                e = entry(health.judge(settings(tmp, expected=courier_on()), obs, {}, check_at), "courier_statements")
            self.assertEqual((e["verdict"], e["reasons"], e["detail"], e["count"], e["age_min"]),
                             (verdict, reasons, detail, count, 22 * 60))


# --------------------------------------------------------------------------------------------- #
# #117 AUTOPOST S3: the AP poster's codes-only status file (written by `xb_ap_poster.py run --status-dir`)
# --------------------------------------------------------------------------------------------- #

def poster_status(**changes):
    """The shared AP poster fixture (the poster's status contract, #117 AUTOPOST S2) as a clean run that finished at
    07:20 on the check day with no hold, changed by top-level keys or ``<block>__<key>=n`` (for example
    ``attention__undo_failed=1``)."""

    status = json.loads(POSTER_FIXTURE.read_text(encoding="utf-8"))
    status.update(finished_at="2026-11-19T07:20:41+08:00", exit=0, result="ok", login_hold=None)
    status["attention"]["ac2_login_refused"] = 0
    status["rows"]["waiting_login"] = 0
    for key, value in changes.items():
        if "__" in key:
            block, name = key.split("__")
            status[block][name] = value
        else:
            status[key] = value
    return status


def poster_failed(exit_code=2, **changes):
    """A run that failed (`run_failed`, an unreadable audit or a crash): the poster leaves no rows and no hold."""

    return poster_status(exit=exit_code, result="failed", rows=None, attention__run_failed=1, **changes)


def poster_on():
    return dict(json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"], ap_poster="on")


def poster_judge(status=None, now=NOW, expected=None, pauses=None, records=None, **thresholds):
    """The event with the AP poster job `on` (unless `expected` says otherwise) and its status file replaced by
    `status` (`None` keeps the healthy one; MISSING means no file)."""

    obs = healthy_obs()
    if status is MISSING:
        obs["ap_poster_status"] = None
    elif status is not None:
        obs["ap_poster_status"] = status
    overrides = {"expected": expected or poster_on()}
    if pauses is not None:
        overrides["pauses"] = pauses
    if thresholds:
        overrides["thresholds"] = thresholds
    return health.judge(settings(**overrides), obs, records or {}, now)


# Each AP poster reason (G0 plan 4.4 and the G2 S1 notes F3/F4), as the checker judges it from the status file.
POSTER_REASON_STATUS = {
    "status_missing": MISSING,
    "last_run_too_old": poster_status(finished_at="2026-11-19T05:29:00+08:00"),
    "run_failed": poster_failed(),
    # The night retry at 00:05 was refused too (licence full, or AutoCount left open overnight).
    "login_refused_night": poster_status(exit=2, result="attention", attention__ac2_login_refused=2,
                                         login_hold={"since": "2026-11-18", "night_failures": 1},
                                         rows__waiting_login=2),
    # G2 S1 F4: the night run failed before any login (credential unreadable), so it used up that night with
    # night_failures 0; the later night runs make no call, and the hold from yesterday is still set at 07:30.
    "login_hold_overnight": poster_status(exit=2, result="attention", attention__ac2_login_refused=2,
                                          login_hold={"since": "2026-11-18", "night_failures": 0},
                                          rows__waiting_login=2),
    "readback_mismatch": poster_status(exit=2, result="attention", attention__readback_mismatch=1),
    "posted_after_bridge_error": poster_status(exit=2, result="attention", attention__posted_after_bridge_error=1),
    "more_than_one_pi_with_marker": poster_status(exit=2, result="attention",
                                                  attention__more_than_one_pi_with_marker=1),
    "undo_failed": poster_status(exit=2, result="attention", attention__undo_failed=1),
    "last_run_old": poster_status(finished_at="2026-11-19T06:34:00+08:00"),
    "stopped": poster_status(exit=3, result="stopped"),
    "poster_locked": poster_status(exit=4, result="locked", rows=None),
    "poster_problems": poster_status(exit=2, result="attention", attention__bridge_timeout=1),
}


class ApPosterTests(unittest.TestCase):
    """#117 AUTOPOST S3: the AP poster's 15-minute VM task, judged from the codes-only status file each run leaves in
    its Drive-synced status folder (G0 plan 4.4; the writer is slice S2)."""

    def poster(self, status=None, **kwargs):
        return entry(poster_judge(status, **kwargs), "ap_poster")

    def test_a_clean_run_is_silent(self):
        event = poster_judge()
        e = entry(event, "ap_poster")
        self.assertEqual((e["state"], e["verdict"], e["reasons"], e["age_min"], e["count"], e["detail"], e["since"]),
                         ("on", "OK", [], 9, None, None, None))
        self.assertEqual(problems(event), [])
        # The dry-run soak on the live book (switch-on step 4) and the test book are runs like any other.
        self.assertEqual(self.poster(poster_status(dry_run=True, rows__dry_run=3))["verdict"], "OK")
        self.assertEqual(self.poster(poster_status(book_live=False))["verdict"], "OK")

    def test_a_daytime_hold_waiting_for_tonight_sends_nothing(self):
        # G0 plan 4.4 (owner: email only on errors to fix): a refused login by day sets the hold; the rows wait for
        # the night retry, which heals it by itself. The shared fixture is that state on its own day.
        fixture = json.loads(POSTER_FIXTURE.read_text(encoding="utf-8"))
        e = self.poster(fixture, now=datetime(2027, 1, 10, 14, 30, tzinfo=SGT))
        self.assertEqual((e["verdict"], e["reasons"]), ("OK", []))
        # The same on the check day, also with a dry-run undo and crash recoveries.
        held = poster_status(exit=2, result="attention", attention__ac2_login_refused=3,
                             attention__undo_waiting_dry_run=1, attention__post_recovered_after_crash=1,
                             attention__cancel_recovered_after_crash=1,
                             login_hold={"since": "2026-11-19", "night_failures": 0}, rows__waiting_login=3)
        e = self.poster(held)
        self.assertEqual((e["verdict"], e["reasons"]), ("OK", []))

    def test_every_fail_and_warn_reason(self):
        for reason, status in POSTER_REASON_STATUS.items():
            with self.subTest(reason=reason):
                event = poster_judge(status)
                e = entry(event, "ap_poster")
                verdict = health.REASONS["ap_poster"][reason]
                self.assertEqual((e["verdict"], e["reasons"]), (verdict, [reason]))
                self.assertEqual(problems(event), [("ap_poster", verdict, [reason])])
        self.assertEqual(set(POSTER_REASON_STATUS) | {"pause_expired"}, set(health.REASONS["ap_poster"]))
        # G0 plan 4.4 verdicts, plus the builder's picks for the codes the plan left open (S3 builder note).
        fail = {r for r, v in health.REASONS["ap_poster"].items() if v == "FAIL"}
        self.assertEqual(fail, {"pause_expired", "status_missing", "last_run_too_old", "run_failed",
                                "login_refused_night", "login_hold_overnight", "readback_mismatch",
                                "posted_after_bridge_error", "more_than_one_pi_with_marker", "undo_failed"})

    def test_a_refusal_at_the_night_retry_counts_its_night_failures(self):
        # The count is the night failures since the hold was set: one per night the retry was refused.
        for nights in (1, 2, 7):
            e = self.poster(poster_status(exit=2, result="attention", attention__ac2_login_refused=1,
                                          login_hold={"since": "2026-11-12", "night_failures": nights}))
            self.assertEqual((e["verdict"], e["reasons"], e["count"]), ("FAIL", ["login_refused_night"], nights))
        # A first refusal inside tonight's window (no hold before it) is that night's failure too.
        e = self.poster(poster_status(exit=2, result="attention", attention__ac2_login_refused=1,
                                      login_hold={"since": "2026-11-19", "night_failures": 1}))
        self.assertEqual((e["verdict"], e["reasons"], e["count"]), ("FAIL", ["login_refused_night"], 1))

    def test_a_failed_run_fails_with_or_without_a_hold(self):
        # G2 S1 F4: a run that failed (for example the credential could not be read) is a FAIL every time, also
        # while a hold waits for the night; S2 writes no hold or rows for it.
        for exit_code in (1, 2):
            self.assertEqual(self.poster(poster_failed(exit_code))["reasons"], ["run_failed"])
        # The night run failed before the login, the 00:20 run waits: the hold from yesterday is still set.
        e = self.poster(POSTER_REASON_STATUS["login_hold_overnight"])
        self.assertEqual((e["verdict"], e["reasons"], e["count"]), ("FAIL", ["login_hold_overnight"], None))
        # A hold set today (by day) has not met a night yet.
        today = poster_status(exit=2, result="attention", attention__ac2_login_refused=1,
                              login_hold={"since": "2026-11-19", "night_failures": 0})
        self.assertEqual(self.poster(today)["verdict"], "OK")
        # The hold is judged on the check day, not the run day: a status file that stopped growing still shows it.
        old = poster_status(finished_at="2026-11-18T23:50:00+08:00", exit=2, result="attention",
                            attention__ac2_login_refused=1, login_hold={"since": "2026-11-18", "night_failures": 0})
        self.assertEqual(self.poster(old)["reasons"], ["last_run_too_old", "login_hold_overnight"])

    def test_problems_of_the_last_24_hours_still_count_after_a_clean_run(self):
        # The poster counts each attention code over the runs of the 24 h before finished_at (Controller pick A,
        # 15 Dec 2026): the task runs every 15 minutes, so a daytime problem must outlive the clean runs after it
        # until 07:30. A run that failed earlier in the day therefore shows on a clean last run too.
        e = self.poster(poster_status(attention__run_failed=2))
        self.assertEqual((e["verdict"], e["reasons"], e["count"]), ("FAIL", ["run_failed"], None))
        e = self.poster(poster_status(attention__readback_mismatch=1, attention__bridge_timeout=3))
        self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", ["readback_mismatch", "poster_problems"]))
        e = self.poster(poster_status(attention__ac2_login_refused=4))
        self.assertEqual((e["verdict"], e["reasons"]), ("OK", []))

    def test_every_attention_code_has_a_decision(self):
        # The poster's closed attention codes (the shared fixture's keys) each lead to one FAIL reason, the WARN
        # poster_problems, or nothing (self-healing or expected). A new code on the writer side fails here first.
        codes = list(json.loads(POSTER_FIXTURE.read_text(encoding="utf-8"))["attention"])
        rules = health.ApPosterRules
        self.assertEqual(list(rules.attention_codes), codes)
        groups = (set(rules.fail_codes), set(rules.problem_codes), set(rules.quiet_codes), {"run_failed"})
        self.assertEqual(set().union(*groups), set(codes))
        self.assertEqual(sum(len(g) for g in groups), len(codes))
        for code in codes:
            if code == "run_failed":
                continue
            with self.subTest(code=code):
                e = self.poster(poster_status(exit=2, result="attention", **{"attention__" + code: 1}))
                if code in rules.quiet_codes:
                    self.assertEqual((e["verdict"], e["reasons"]), ("OK", []))
                elif code in rules.problem_codes:
                    self.assertEqual((e["verdict"], e["reasons"]), ("WARN", ["poster_problems"]))
                else:
                    self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", [rules.fail_codes[code]]))
        self.assertEqual(rules.fail_codes["undo_readback_mismatch"], "readback_mismatch")
        self.assertIn("unknown", rules.problem_codes)
        self.assertEqual(set(rules.quiet_codes), {"ac2_login_refused", "post_recovered_after_crash",
                                                  "cancel_recovered_after_crash", "undo_waiting_dry_run"})

    def test_status_missing_covers_any_file_that_is_not_the_contract(self):
        def without(key):
            status = poster_status()
            status.pop(key)
            return status

        def attention_without(code):
            status = poster_status()
            status["attention"].pop(code)
            return status

        hold = {"since": "2026-11-19", "night_failures": 0}
        shapes = [
            MISSING, [], "text", {}, without("rows"), without("login_hold"), dict(poster_status(), extra=1),
            poster_status(schema="xb.ap_poster.status.v0"),
            poster_status(finished_at="2026-11-19T07:20:41"),                    # no offset
            poster_status(finished_at="2026-11-19T07:20:41Z"),
            poster_status(finished_at="2026-11-18T23:20:41+00:00"),              # not Singapore time
            poster_status(finished_at="2026-11-19T07:20:41.5+08:00"),
            poster_status(book_live="true"), poster_status(book_live=None), poster_status(dry_run=0),
            poster_status(result="done"), poster_status(exit=2),                 # exit not the result's own
            poster_status(exit=True), poster_status(exit="0"), poster_status(exit=0.0),
            poster_status(exit=3, result="locked", rows=None),
            poster_status(exit=2, result="failed", rows=None),                  # failed without run_failed
            poster_status(attention__undo_failed=-1), poster_status(attention__undo_failed=True),
            poster_status(attention__undo_failed=1.0), poster_status(attention__undo_failed=10 ** 6 + 1),
            poster_status(attention__undo_failed="1"),
            attention_without("unknown"), poster_status(attention__brand_new_code=1), poster_status(attention=[]),
            poster_status(rows=None),                                           # an ok run always has its rows
            poster_status(rows__held_auto=-1), poster_status(rows__posted_24h=None), poster_status(rows__extra=0),
            poster_status(rows=[]),
            poster_status(login_hold=dict(hold, extra=1)), poster_status(login_hold={"since": "2026-11-19"}),
            poster_status(login_hold=dict(hold, since="19 Nov")), poster_status(login_hold=dict(hold, since=None)),
            poster_status(login_hold=dict(hold, since="2026-11-19T00:05")),
            poster_status(login_hold=dict(hold, since="2026-02-30")),            # no such day
            poster_status(login_hold=dict(hold, night_failures=-1)),
            poster_status(login_hold=dict(hold, night_failures=True)), poster_status(login_hold=[]),
            poster_status(exit=4, result="locked", rows=None, login_hold=hold),  # a hold needs the ledger's rows
        ]
        for status in shapes:
            with self.subTest(status=str(status)[:90]):
                e = self.poster(status)
                self.assertEqual((e["verdict"], e["reasons"], e["age_min"]), ("FAIL", ["status_missing"], None))

    def test_worst_case_keeps_the_fail_reasons_first(self):
        status = poster_failed(finished_at="2026-11-18T07:00:00+08:00", attention__readback_mismatch=1,
                               attention__posted_after_bridge_error=1, attention__more_than_one_pi_with_marker=1,
                               attention__undo_failed=1, attention__bridge_no_answer=1)
        pauses = [{"job": "ap_poster", "until": "2026-11-18T18:00", "reason_code": "maintenance"}]
        e = self.poster(status, pauses=pauses)
        self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", [
            "pause_expired", "last_run_too_old", "run_failed", "readback_mismatch", "posted_after_bridge_error",
            "more_than_one_pi_with_marker"]))
        self.assertEqual(len(e["reasons"]), health.MAX_REASONS)

    def test_thresholds_can_be_overridden(self):
        self.assertEqual((settings()["thresholds"]["ap_poster_warn_age"], settings()["thresholds"]["ap_poster_fail_age"]),
                         (45, 120))
        # Runs at :05, :20, :35 and :50: two missed runs are still fine, three are a WARN, eight a FAIL.
        self.assertEqual(self.poster(poster_status(finished_at="2026-11-19T06:45:00+08:00"))["verdict"], "OK")
        self.assertEqual(self.poster(poster_status(finished_at="2026-11-19T05:30:00+08:00"))["reasons"],
                         ["last_run_old"])
        self.assertEqual(self.poster(poster_status(), ap_poster_warn_age=5)["reasons"], ["last_run_old"])
        self.assertEqual(self.poster(poster_status(finished_at="2026-11-19T07:00:00+08:00"), ap_poster_warn_age=5,
                                     ap_poster_fail_age=20)["reasons"], ["last_run_too_old"])
        for bad in ({"ap_poster_warn_age": 4}, {"ap_poster_fail_age": 14}, {"ap_poster_fail_age": 1441},
                    {"ap_poster_warn_age": 120, "ap_poster_fail_age": 120}):
            with self.subTest(bad=bad), self.assertRaises(health.SettingsError):
                settings(thresholds=bad)

    def test_not_installed_off_and_paused_show_no_problem(self):
        broken = poster_failed()
        for state in ("not_installed", "off"):
            event = poster_judge(broken, expected=dict(poster_on(), ap_poster=state))
            e = entry(event, "ap_poster")
            self.assertEqual((e["state"], e["verdict"], e["reasons"], e["since"]), (state, "NA", [], None))
            self.assertEqual(problems(event), [])
        # The example settings start the job not_installed: merging changes nothing until switch-on step 5.
        example = json.loads(EXAMPLE.read_text(encoding="utf-8"))["expected"]
        self.assertEqual(example["ap_poster"], "not_installed")
        self.assertEqual(entry(poster_judge(MISSING, expected=example), "ap_poster")["verdict"], "NA")
        pauses = [{"job": "ap_poster", "until": "2026-11-20T18:00", "reason_code": "vm_work"}]
        e = self.poster(broken, pauses=pauses)
        self.assertEqual((e["state"], e["verdict"], e["reasons"], e["until"], e["pause_reason"]),
                         ("paused", "NA", [], "2026-11-20T18:00", "vm_work"))

    def test_since_repeats_from_the_checkers_own_records(self):
        records = {d: record(d, {"ap_poster": "FAIL"}) for d in ("2026-11-17", "2026-11-18")}
        e = self.poster(POSTER_REASON_STATUS["login_refused_night"], records=records)
        self.assertEqual((e["verdict"], e["since"]), ("FAIL", "2026-11-17"))

    def test_settings_need_the_poster_folder_and_the_job(self):
        def refused(mutate):
            raw = raw_settings("C:\\fake-root")
            mutate(raw)
            with self.assertRaises(health.SettingsError) as caught:
                health.parse_settings(raw, NOW)
            return caught.exception.code

        # G0 plan 8.4.v: a settings file from before this change is refused loudly, so the keys and the checker
        # ship in one step (every key is needed even while the job is not_installed).
        self.assertEqual(refused(lambda r: r.pop("ap_poster_folder")), "settings_keys")
        self.assertEqual(refused(lambda r: r["expected"].pop("ap_poster")), "settings_expected_keys")
        self.assertEqual(refused(lambda r: r.update(ap_poster_folder="G:\\My Drive\\REPLACE-WITH-AP-POSTER-STATUS")),
                         "settings_ap_poster_folder_invalid")
        self.assertEqual(refused(lambda r: r.update(ap_poster_folder="status")), "settings_ap_poster_folder_invalid")
        self.assertEqual(refused(lambda r: r.update(ap_poster_folder="\\\\server\\share\\status")),
                         "settings_ap_poster_folder_invalid")
        self.assertEqual(refused(lambda r: r["expected"].update(ap_poster="maybe")), "settings_expected_value")

    def test_observe_reads_the_status_file_from_the_poster_folder_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            parsed = settings(tmp)
            for name, folder in (("removals", "removals_folder"), ("courier", "courier_folder"),
                                 ("poster", "ap_poster_folder")):
                Path(parsed[folder]).mkdir(parents=True)
                (Path(parsed[folder]) / health.STATUS_FILE).write_text(json.dumps({"from": name}), encoding="utf-8")
            obs = health.observe(parsed, task_reader=lambda path: [])
        self.assertEqual(obs["ap_poster_status"], {"from": "poster"})
        self.assertEqual(obs["courier_statements_status"], {"from": "courier"})
        self.assertEqual(obs["member_removals_status"], {"from": "removals"})

    def test_the_contract_is_the_shared_fixture(self):
        # The checker holds its own copy of the poster's status contract and never imports the poster. Both sides
        # pin to the same fixture: the poster's tests check its writer against it (S2), this test checks the reader.
        fixture = json.loads(POSTER_FIXTURE.read_text(encoding="utf-8"))
        rules = health.ApPosterRules
        self.assertTrue(rules().valid(fixture))
        self.assertEqual(rules.schema, fixture["schema"])
        self.assertEqual(rules.keys, tuple(fixture))
        self.assertEqual(rules.row_keys, tuple(fixture["rows"]))
        self.assertEqual(rules.hold_keys, tuple(fixture["login_hold"]))
        self.assertEqual(health.STATUS_FILE, "last_run_status.json")
        self.assertEqual(set(rules.results), {"ok", "attention", "stopped", "locked", "failed"})
        # Every valid result and exit pair, and only those (the poster's exit codes 0-4).
        for result, exits in rules.results.items():
            for exit_code in range(0, 6):
                changes = {"result": result, "exit": exit_code}
                if result in ("locked", "failed"):
                    changes["rows"] = None
                if result == "failed":
                    changes["attention__run_failed"] = 1
                with self.subTest(result=result, exit=exit_code):
                    self.assertEqual(rules().valid(poster_status(**changes)), exit_code in exits)
        self.assertEqual(rules.results, {"ok": (0,), "attention": (2,), "stopped": (3,), "locked": (4,),
                                         "failed": (1, 2)})


REPORT_TASKS = {"sales_weekly": "XB-SalesWeekly", "stock_issues_monthly": "XB-StockIssuesMonthly",
                "restock_list": "XB-RestockList"}


def report_judge(changes=None, now=NOW, expected=None, records=None, pauses=None, gone=()):
    """The event with the three report jobs switched on; `changes` is {job: what its task shows}."""

    obs = healthy_obs()
    by_name = {REPORT_TASKS[job]: change for job, change in (changes or {}).items()}
    obs["tasks"] = [dict(t, **by_name.get(t["name"], {})) for t in obs["tasks"]
                    if t["name"] not in [REPORT_TASKS[job] for job in gone]]
    on = dict(settings()["expected"], **dict.fromkeys(REPORT_TASKS, "on"))
    parsed = settings(expected=dict(on, **(expected or {})))
    # The pauses are placed against `now`, which a test may move.
    parsed["pauses"] = [dict(p, until=datetime.fromisoformat(p["until"]).replace(tzinfo=SGT)) for p in pauses or []]
    return health.judge(parsed, obs, records or {}, now)


def not_on(day, state="not_installed", jobs=tuple(REPORT_TASKS)):
    """The checker's own record of a morning on which these jobs were not switched on."""

    kept = record(day, dict.fromkeys(jobs, "NA"))
    for e in kept["event"]["jobs"]:
        e["state"] = state
    return {day: kept}


class ReportJobTests(unittest.TestCase):
    """#292 row 52: the weekly sales job, the monthly stock issue job and the restock job did not run."""

    def shown(self, event, job):
        e = entry(event, job)
        return e["verdict"], e["reasons"], next((m["due"] for m in event["missed_runs"] if m["job"] == job), None)

    def test_a_week_in_which_everything_ran_is_silent(self):
        event = report_judge()
        for job in REPORT_TASKS:
            self.assertEqual(self.shown(event, job), ("OK", [], None), job)
        self.assertEqual(event["missed_runs"], [])

    def test_a_run_that_did_not_happen_is_named_with_the_time_it_was_due(self):
        event = report_judge({"sales_weekly": {"last_run": "2026-11-09T12:00"},
                              "stock_issues_monthly": {"last_run": "2026-11-17T12:00"},
                              "restock_list": {"last_run": "2026-11-18T22:15"}})
        for job, due in (("sales_weekly", "2026-11-16T09:00"), ("stock_issues_monthly", "2026-11-18T09:00"),
                         ("restock_list", "2026-11-19T05:15")):
            self.assertEqual(self.shown(event, job), ("FAIL", ["run_missed"], due), job)
            self.assertEqual(entry(event, job)["since"], "2026-11-19")
        self.assertEqual([m["job"] for m in event["missed_runs"]], list(REPORT_TASKS))

    def test_a_job_that_never_ran_is_missed_too(self):
        event = report_judge({"sales_weekly": {"last_run": "1999-11-30T00:00", "last_result": 0x41303}})
        self.assertEqual(self.shown(event, "sales_weekly"), ("FAIL", ["run_missed"], "2026-11-16T09:00"))
        self.assertIsNone(entry(event, "sales_weekly")["age_min"])

    def test_each_time_a_run_is_due(self):
        jobs = {job.job: job for job in health.REPORT_JOBS}
        self.assertEqual(set(jobs), set(REPORT_TASKS))
        cases = (
            # Monday 07:30: this week's run is still to come, so last Monday's counts.
            ("sales_weekly", "2026-11-23T07:30", "2026-11-16T09:00"),
            ("sales_weekly", "2026-11-24T07:30", "2026-11-23T09:00"),
            ("sales_weekly", "2026-11-23T09:59", "2026-11-16T09:00"),
            ("sales_weekly", "2026-11-23T10:00", "2026-11-23T09:00"),
            ("sales_weekly", "2027-01-05T07:30", "2027-01-04T09:00"),
            ("stock_issues_monthly", "2027-01-01T07:30", "2026-12-31T09:00"),
            ("stock_issues_monthly", "2027-01-02T07:30", "2027-01-01T09:00"),
            # The hourly job may miss two runs in a row before it is reported.
            ("restock_list", "2026-11-19T07:30", "2026-11-19T05:15"),
            ("restock_list", "2026-11-19T07:14", "2026-11-19T04:15"),
            ("restock_list", "2026-11-19T01:00", "2026-11-18T22:15"),
        )
        for job, now, due in cases:
            found = jobs[job].due(datetime.fromisoformat(now).replace(tzinfo=SGT))
            self.assertEqual(found.strftime("%Y-%m-%dT%H:%M"), due, (job, now))

    def test_a_run_that_comes_late_clears_it(self):
        # Off all Monday, started on Wednesday at 14:05.
        event = report_judge({"sales_weekly": {"last_run": "2026-11-18T14:05"},
                              "stock_issues_monthly": {"last_run": "2026-11-19T07:21"},
                              "restock_list": {"last_run": "2026-11-19T07:21"}})
        self.assertEqual([self.shown(event, job) for job in REPORT_TASKS], [("OK", [], None)] * 3)
        # On time to the minute: Task Scheduler's time is cut to the minute.
        event = report_judge({"sales_weekly": {"last_run": "2026-11-16T09:00"}})
        self.assertEqual(self.shown(event, "sales_weekly"), ("OK", [], None))

    def test_a_job_that_is_switched_off_or_gone(self):
        event = report_judge({"sales_weekly": {"state": "Disabled"},
                              "restock_list": {"state": "Disabled", "last_run": "2026-11-17T09:15"}},
                             gone=["stock_issues_monthly"])
        self.assertEqual(self.shown(event, "sales_weekly"), ("FAIL", ["task_disabled"], None))
        self.assertEqual(self.shown(event, "restock_list"), ("FAIL", ["task_disabled", "run_missed"], "2026-11-19T05:15"))
        self.assertEqual(self.shown(event, "stock_issues_monthly"), ("FAIL", ["task_missing"], None))

    def test_a_run_that_crashed(self):
        for result in (1, 2, 3, 4, 0x41306, 0xC000013A):
            event = report_judge({"sales_weekly": {"last_result": result}})
            self.assertEqual(self.shown(event, "sales_weekly"), ("WARN", ["task_result_nonzero"], None), result)
            self.assertEqual(entry(event, "sales_weekly")["exit"], result)
        # "Running" beside a task that is not running: the PC went off in the middle of the run.
        event = report_judge({"sales_weekly": {"last_result": 0x41301}})
        self.assertEqual(self.shown(event, "sales_weekly"), ("WARN", ["task_result_nonzero"], None))
        event = report_judge({"restock_list": {"last_result": 0x41301, "state": "Running"}})
        self.assertEqual(self.shown(event, "restock_list"), ("OK", [], None))

    def test_a_restock_job_that_was_off_on_monday_and_runs_again(self):
        """It runs every hour, so its last run is fresh; only its own result says that the Monday email was missed."""

        event = report_judge({"restock_list": {"last_result": 4}})
        self.assertEqual(self.shown(event, "restock_list"), ("FAIL", ["monday_missed"], None))
        import restock_list
        self.assertEqual(health.RESTOCK_MONDAY_MISSED, restock_list.EXIT_MONDAY_MISSED)

    def test_a_job_that_is_not_switched_on_yet_is_not_missed(self):
        never = {job: {"state": "Disabled", "last_run": "1999-11-30T00:00", "last_result": 0x41303} for job in REPORT_TASKS}
        for state in ("not_installed", "off"):
            event = report_judge(never, expected=dict.fromkeys(REPORT_TASKS, state))
            self.assertEqual([self.shown(event, job) for job in REPORT_TASKS], [("NA", [], None)] * 3)
            self.assertEqual(event["missed_runs"], [])

    def test_only_runs_due_after_the_switch_on_day_count(self):
        never = {"last_run": "1999-11-30T00:00", "last_result": 0x41303}
        jobs = dict.fromkeys(REPORT_TASKS, never)
        # Switched on yesterday, after the check: only the hourly job was due since.
        event = report_judge(jobs, records=not_on("2026-11-18"))
        self.assertEqual([self.shown(event, job)[1] for job in REPORT_TASKS], [[], [], ["run_missed"]])
        # The same when the checker did not know the job yet, or had it `off`.
        for records in ({"2026-11-18": record("2026-11-18", {"ac2_stock_export": "OK"})}, not_on("2026-11-18", "off")):
            event = report_judge(jobs, records=records)
            self.assertEqual([self.shown(event, job)[1] for job in REPORT_TASKS], [[], [], ["run_missed"]])
        # Switched on last Sunday: Monday's run was due.
        event = report_judge(jobs, records=not_on("2026-11-15"))
        self.assertEqual(self.shown(event, "sales_weekly"), ("FAIL", ["run_missed"], "2026-11-16T09:00"))
        # A morning with a broken record says nothing about the switch.
        event = report_judge(jobs, records={"2026-11-18": dict(record("2026-11-18", {}), event=None)})
        self.assertEqual(self.shown(event, "sales_weekly")[1], ["run_missed"])

    def test_a_pause_hides_it_and_a_pause_that_ran_out_does_not(self):
        off = {"sales_weekly": {"last_run": "2026-11-09T12:00"}}
        pause = {"job": "sales_weekly", "until": "2026-11-20T18:00", "reason_code": "maintenance"}
        event = report_judge(off, pauses=[pause])
        self.assertEqual(self.shown(event, "sales_weekly"), ("NA", [], None))
        event = report_judge(off, pauses=[dict(pause, until="2026-11-18T18:00")])
        self.assertEqual(self.shown(event, "sales_weekly"), ("FAIL", ["pause_expired", "run_missed"], "2026-11-16T09:00"))

    def test_task_scheduler_that_cannot_be_read_is_a_warning(self):
        obs = dict(healthy_obs(), tasks=None)
        event = judge(obs, expected=dict(settings()["expected"], **dict.fromkeys(REPORT_TASKS, "on")))
        for job in REPORT_TASKS:
            self.assertEqual(self.shown(event, job), ("WARN", ["task_query_failed"], None))

    def test_the_due_times_are_the_installers_own(self):
        """A job moved to another time in its installer must move here too."""

        def installer(name):
            return (ROOT / "scripts" / ("install_%s_task.ps1" % name)).read_text(encoding="utf-8")

        nine = "$startAt = (Get-Date).Date.AddHours(9)"
        weekly, monthly, restock = (installer(name) for name in REPORT_TASKS)
        self.assertIn(nine, weekly)
        self.assertIn("-Weekly -DaysOfWeek Monday -At $startAt", weekly)
        self.assertIn(nine, monthly)
        self.assertIn("-Daily -At $startAt", monthly)
        self.assertIn("$startAt = (Get-Date).Date.AddMinutes(15)", restock)
        self.assertIn("-RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Hours 23", restock)
        example = json.loads(EXAMPLE.read_text(encoding="utf-8"))["tasks"]
        for job, text in zip(REPORT_TASKS, (weekly, monthly, restock)):
            self.assertIn('[string]$TaskName = "%s"' % example[job], text)


class PauseTests(unittest.TestCase):
    def broken_stock(self):
        obs = healthy_obs()
        obs["stock_status"]["finished_at"] = "2026-11-18T20:00:00+08:00"
        return obs

    def test_an_active_pause_is_one_info_state_never_a_warning(self):
        pauses = [{"job": "ac2_stock_export", "until": "2026-11-20T18:00", "reason_code": "sitting"}]
        e = entry(judge(self.broken_stock(), pauses=pauses), "ac2_stock_export")
        self.assertEqual((e["state"], e["verdict"], e["reasons"]), ("paused", "NA", []))
        self.assertEqual((e["until"], e["pause_reason"], e["since"]), ("2026-11-20T18:00", "sitting", None))
        # Two pauses: the later end is shown.
        pauses.append({"job": "ac2_stock_export", "until": "2026-11-21T09:00", "reason_code": "vm_work"})
        e = entry(judge(self.broken_stock(), pauses=pauses), "ac2_stock_export")
        self.assertEqual((e["until"], e["pause_reason"]), ("2026-11-21T09:00", "vm_work"))
        # n8n-judged jobs can be paused too.
        expected = dict(raw_settings("C:\\fake-root")["expected"], member_tags="on")
        e = entry(judge(expected=expected, pauses=[{"job": "member_tags", "until": "2026-11-19T12:00",
                                                    "reason_code": "maintenance"}]), "member_tags")
        self.assertEqual((e["state"], e["verdict"]), ("paused", "NA"))

    def test_an_expired_pause_on_a_job_that_is_still_down_is_a_fail(self):
        pauses = [{"job": "ac2_stock_export", "until": "2026-11-19T06:00", "reason_code": "sitting"}]
        e = entry(judge(self.broken_stock(), pauses=pauses), "ac2_stock_export")
        self.assertEqual((e["state"], e["verdict"]), ("on", "FAIL"))
        self.assertEqual(e["reasons"], ["pause_expired", "last_run_too_old"])
        # A WARN job with an expired pause is a FAIL too.
        obs = healthy_obs()
        obs["stock_status"]["delivery_status"] = "copy_failed"
        e = entry(judge(obs, pauses=pauses), "ac2_stock_export")
        self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", ["pause_expired", "delivery_failed"]))

    def test_an_expired_pause_on_a_healthy_job_or_an_old_pause_changes_nothing(self):
        pauses = [{"job": "ac2_stock_export", "until": "2026-11-19T06:00", "reason_code": "sitting"}]
        self.assertEqual(entry(judge(pauses=pauses), "ac2_stock_export")["verdict"], "OK")
        old = [{"job": "ac2_stock_export", "until": "2026-11-11T06:00", "reason_code": "sitting"}]
        e = entry(judge(self.broken_stock(), pauses=old), "ac2_stock_export")
        self.assertEqual(e["reasons"], ["last_run_too_old"])

    def test_off_and_not_installed_jobs_are_never_judged(self):
        expected = {job: "off" for job in health.JOBS}
        expected["ac2_stock_export"] = "not_installed"
        obs = self.broken_stock()
        obs["tasks"] = None
        event = judge(obs, expected=expected)
        for e in event["jobs"]:
            self.assertEqual(e["verdict"], "NA", e["job"])
            self.assertEqual(e["reasons"], [], e["job"])
        self.assertEqual(health.worst(event), "OK")


class PrivacyTests(unittest.TestCase):
    EVENT_KEYS = {"schema", "date", "checked_at", "jobs", "notes", "quiet_channels", "missed_runs"}
    ENTRY_KEYS = {"job", "state", "verdict", "reasons", "since", "until", "pause_reason", "age_min", "exit", "count",
                  "detail"}

    def worst_case_event(self):
        obs = healthy_obs()
        obs["tasks"] = [task("Example Bills Task", state="Disabled", last_result=0x8007052E),
                        task("Fake Secret-Named Task 0001")]
        obs["stock_status"] = dict(obs["stock_status"], status="failed", alert_status="send_failed",
                                   failure_class="ledger_mismatch", hourly_folder="C:\\private\\fake\\folder",
                                   message="FAKE free text that must never travel")
        obs["mirror_status"] = {"status": "running", "message": "FAKE free text", "commit": "f" * 40}
        obs["drive_root_ok"] = False
        pauses = [{"job": "arap_export", "until": "2026-11-20T18:00", "reason_code": "sitting"}]
        return judge(obs, pauses=pauses)

    def test_the_event_is_closed_codes_counts_and_dates_only(self):
        event = self.worst_case_event()
        self.assertEqual(set(event), self.EVENT_KEYS)
        text = json.dumps(event)
        for leak in ("Example Bills Task", "Secret-Named", "private", "FAKE free text", "ledger_mismatch", "f" * 40,
                     "XB Drive Mirror", "XB-DailyHealth", "C:\\\\", "fake-root"):
            self.assertNotIn(leak, text)
        self.assertEqual(EMAIL_RE.findall(text), [])
        for e in event["jobs"]:
            self.assertEqual(set(e), self.ENTRY_KEYS)
            self.assertIn(e["job"], health.JOBS)
            for reason in e["reasons"]:
                self.assertIn(reason, health.REASONS[e["job"]])
            for key in ("age_min", "exit", "count"):
                self.assertTrue(e[key] is None or (isinstance(e[key], int) and e[key] >= 0), (e["job"], key))
            for key in ("since", "until"):
                self.assertTrue(e[key] is None or re.fullmatch(r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2})?", e[key]), e[key])
            # Only a refused removals run carries a detail code (#268 R2).
            if e["detail"] is not None:
                self.assertEqual((e["job"], "run_refused" in e["reasons"]), ("member_removals", True))
                self.assertTrue(health.is_detail_code(e["detail"]), e["detail"])
        self.assertRegex(text, r"^[\x20-\x7E]+$")

    def test_the_task_query_is_read_only_and_cannot_be_injected(self):
        script = health.task_query_script("\\XB\\")
        cmdlets = set(re.findall(r"\b([A-Z][A-Za-z]+-[A-Z][A-Za-z]+)\b", script))
        self.assertEqual(cmdlets, {"Get-ScheduledTask", "Get-ScheduledTaskInfo", "ForEach-Object", "ConvertTo-Json"})
        for verb in ("Set-", "Start-", "Stop-", "Enable-", "Disable-", "Register-", "Unregister-", "Remove-", "New-"):
            self.assertNotIn(verb, script)
        for bad in ("\\XB'; Stop-Computer; '\\", "XB", "\\XB", "\\..\\"):
            with self.assertRaises(ValueError):
                health.task_query_script(bad)

    def test_task_reader_parses_one_or_many_rows_and_fails_closed(self):
        one = json.dumps({"name": "A", "state": "Ready", "last_run": "2026-11-18T11:30", "last_result": 0})
        self.assertEqual(len(health.read_tasks("\\XB\\", lambda s, t: (0, one))), 1)
        many = json.dumps([json.loads(one), dict(json.loads(one), name="B", last_run=None)])
        self.assertEqual([t["name"] for t in health.read_tasks("\\XB\\", lambda s, t: (0, many))], ["A", "B"])
        self.assertEqual(health.read_tasks("\\XB\\", lambda s, t: (0, "[]")), [])
        for runner in (lambda s, t: (1, one), lambda s, t: (0, "not json"), lambda s, t: (0, '"x"'),
                       lambda s, t: (0, '[{"state": "Ready"}]')):
            self.assertIsNone(health.read_tasks("\\XB\\", runner))

        def boom(script, timeout):
            raise subprocess.TimeoutExpired("powershell", timeout)

        self.assertIsNone(health.read_tasks("\\XB\\", boom))


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.settings = health.parse_settings(raw_settings(self.tmp), NOW)
        self.posts = []

    def poster(self, status=200, error=None):
        def post(url, headers, body, timeout):
            self.posts.append((url, dict(headers), body, timeout))
            if error:
                raise error
            return status
        return post

    def run_check(self, poster=None, cred=lambda target: SECRET, no_send=False, obs=None):
        return health.run(self.settings, NOW, no_send=no_send, observer=lambda s: obs or healthy_obs(),
                          cred_reader=cred, poster=poster or self.poster())

    def test_one_post_to_the_loopback_hook_and_a_record_without_the_secret(self):
        result = self.run_check()
        self.assertEqual((result["send_status"], result["http_status"], result["send_error"]), ("posted", 200, None))
        (url, headers, body, timeout), = self.posts
        self.assertEqual(url, "http://127.0.0.1:5678/webhook/test-health-path-0001")
        self.assertEqual(headers["X-XB-Health-Auth"], SECRET)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(timeout, 10)
        self.assertEqual(json.loads(body), result["event"])
        path = Path(self.tmp) / "records" / "health_2026-11-19.json"
        saved = path.read_text(encoding="utf-8")
        self.assertNotIn(SECRET, saved)
        self.assertEqual(json.loads(saved)["send_status"], "posted")
        self.assertEqual([p.name for p in path.parent.iterdir()], ["health_2026-11-19.json"])

    def test_every_send_failure_is_recorded_and_never_raised(self):
        cases = [
            (dict(poster=self.poster(500)), ("failed", 500, "http_status")),
            (dict(poster=self.poster(400)), ("failed", 400, "http_status")),
            (dict(poster=self.poster(error=OSError("refused"))), ("failed", None, "no_answer")),
            (dict(poster=self.poster(error=ValueError("odd"))), ("failed", None, "post_error")),
            (dict(cred=lambda t: (_ for _ in ()).throw(health.CredentialUnavailable())), ("failed", None, "secret_unavailable")),
            (dict(no_send=True), ("not_sent", None, None)),
        ]
        for kwargs, expected in cases:
            result = self.run_check(**kwargs)
            self.assertEqual((result["send_status"], result["http_status"], result["send_error"]), expected, kwargs)
        self.settings["send"]["enabled"] = False
        self.assertEqual(self.run_check()["send_status"], "disabled")

    def test_no_send_posts_nothing(self):
        self.run_check(no_send=True)
        self.assertEqual(self.posts, [])

    def test_yesterdays_failed_post_shows_today(self):
        records = Path(self.tmp) / "records"
        records.mkdir()
        (records / "health_2026-11-18.json").write_text(json.dumps(
            {"schema": health.RECORD_SCHEMA, "date": "2026-11-18", "event": {"jobs": []}, "send_status": "failed"}),
            encoding="utf-8")
        # A record whose content claims another date is ignored.
        (records / "health_2026-11-17.json").write_text(json.dumps(
            {"schema": health.RECORD_SCHEMA, "date": "2026-11-01", "event": {"jobs": []}, "send_status": "failed"}),
            encoding="utf-8")
        result = self.run_check()
        self.assertEqual(entry(result["event"], "checker")["reasons"], ["previous_send_failed"])
        self.assertEqual(set(health.read_records(records, date(2026, 11, 19))), {"2026-11-18"})

    def test_main_check_settings_and_run(self):
        config = Path(self.tmp) / "daily_health.local.json"
        config.write_text(json.dumps(raw_settings(self.tmp)), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = health.main(["check-settings", "--config", str(config)], now=NOW)
        self.assertEqual((code, json.loads(out.getvalue())), (0, {"ok": True}))
        out = io.StringIO()
        with redirect_stdout(out):
            code = health.main(["run", "--config", str(config)], now=NOW, observer=lambda s: healthy_obs(),
                               cred_reader=lambda t: SECRET, poster=self.poster())
        self.assertEqual(code, 0)
        line = json.loads(out.getvalue())
        self.assertEqual((line["date"], line["worst"], line["send_status"]), ("2026-11-19", "OK", "posted"))
        self.assertNotIn(SECRET, out.getvalue())
        # Broken settings: exit 2 with a code, and nothing is posted or written.
        self.posts.clear()
        config.write_text(json.dumps(raw_settings(self.tmp, schema="nope")), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = health.main(["run", "--config", str(config)], now=NOW, poster=self.poster())
        self.assertEqual((code, json.loads(out.getvalue())), (2, {"ok": False, "code": "settings_schema"}))
        self.assertEqual(self.posts, [])
        out = io.StringIO()
        with redirect_stdout(out):
            code = health.main(["check-settings", "--config", str(Path(self.tmp) / "missing.json")], now=NOW)
        self.assertEqual((code, json.loads(out.getvalue())), (2, {"ok": False, "code": "settings_unreadable"}))


class PostTests(unittest.TestCase):
    """G2 F2 (mutation M14): the real post_event, not a fake poster: the timeout reaches the socket,
    there is one attempt only, and no proxy or redirect is followed."""

    URL = "http://127.0.0.1:5678/webhook/test-health-path-0001"

    def fake_opener(self, answer):
        calls = []

        class Response:
            status = 202

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class Opener:
            def open(self, request, *args, **kwargs):
                calls.append({"args": args, "kwargs": kwargs, "url": request.full_url, "method": request.get_method()})
                if isinstance(answer, BaseException):
                    raise answer
                return Response()

        handlers = []

        def build_opener(*given):
            handlers.extend(given)
            return Opener()

        return build_opener, calls, handlers

    def post(self, answer, timeout=10):
        build, calls, handlers = self.fake_opener(answer)
        with mock.patch.object(health.urllib.request, "build_opener", build):
            try:
                result = health.post_event(self.URL, {"X-XB-Health-Auth": SECRET}, b"{}", timeout)
            except OSError as exc:
                result = exc
        return result, calls, handlers

    def test_the_timeout_reaches_the_one_open_call(self):
        for timeout in (5, 10):
            result, calls, handlers = self.post(None, timeout)
            self.assertEqual(result, 202)
            self.assertEqual(len(calls), 1, "exactly one attempt")
            self.assertEqual(calls[0]["kwargs"], {"timeout": timeout})
            self.assertEqual(calls[0]["args"], ())
            self.assertEqual((calls[0]["url"], calls[0]["method"]), (self.URL, "POST"))
            # No proxy (an empty ProxyHandler) and redirects refused.
            proxies = [h for h in handlers if isinstance(h, health.urllib.request.ProxyHandler)]
            self.assertEqual(len(proxies), 1)
            self.assertEqual(proxies[0].proxies, {})
            self.assertTrue(any(isinstance(h, health._RefuseRedirect) for h in handlers))

    def test_no_answer_is_one_attempt_and_an_oserror(self):
        for error in (health.urllib.error.URLError("timed out"), TimeoutError("timed out"), ConnectionRefusedError()):
            result, calls, _ = self.post(error)
            self.assertIsInstance(result, OSError)
            self.assertEqual(len(calls), 1, "no retry")

    def test_the_run_posts_once_with_the_design_timeout_even_when_n8n_does_not_answer(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        parsed = health.parse_settings(raw_settings(tmp), NOW)
        self.assertEqual(parsed["send"]["timeout_seconds"], 10)  # design: 10 s
        build, calls, _ = self.fake_opener(health.urllib.error.URLError("timed out"))
        with mock.patch.object(health.urllib.request, "build_opener", build):
            result = health.run(parsed, NOW, no_send=False, observer=lambda s: healthy_obs(),
                                cred_reader=lambda target: SECRET)
        self.assertEqual((result["send_status"], result["send_error"]), ("failed", "no_answer"))
        self.assertEqual(len(calls), 1, "one POST, no retry")
        self.assertEqual(calls[0]["kwargs"], {"timeout": 10})

    def test_the_timeout_cannot_be_raised_past_the_design_value(self):
        for value in (11, 30, 0, 4, True, "10"):
            raw = raw_settings("C:\\fake-root")
            raw["send"]["timeout_seconds"] = value
            with self.assertRaises(health.SettingsError, msg=value) as caught:
                health.parse_settings(raw, NOW)
            self.assertEqual(caught.exception.code, "settings_send_timeout_invalid")
        example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(example["send"]["timeout_seconds"], 10)

    def test_a_silent_loopback_server_is_cut_off_by_the_timeout(self):
        # A real socket on 127.0.0.1 that accepts and never answers: without the timeout the call
        # would hang until the server closes; with it, an OSError comes back in about one second.
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)
        accepted = []

        def accept():
            try:
                conn, _ = server.accept()
                accepted.append(conn)
                time.sleep(6)
                conn.close()
            except OSError:
                pass

        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        url = "http://127.0.0.1:%d/webhook/test-health-path-0001" % server.getsockname()[1]
        started = time.monotonic()
        with self.assertRaises(OSError):
            health.post_event(url, {"X-XB-Health-Auth": SECRET}, b"{}", 1)
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(len(accepted), 1, "one connection, no retry")


class FailSafeTests(unittest.TestCase):
    """G2 L5: an unexpected error in a run still exits 0 with one closed code and no detail."""

    def test_unexpected_error_exits_0_with_internal_error(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        config = Path(tmp) / "daily_health.local.json"
        config.write_text(json.dumps(raw_settings(tmp)), encoding="utf-8")

        def broken(settings):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "FAKE detail C:\\private\\path")

        out = io.StringIO()
        with redirect_stdout(out):
            code = health.main(["run", "--config", str(config)], now=NOW, observer=broken)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()), {"ok": False, "code": "internal_error"})
        self.assertNotIn("private", out.getvalue())
        for error in (KeyError("x"), ValueError("x"), RuntimeError("x")):
            out = io.StringIO()
            with redirect_stdout(out):
                code = health.main(["run", "--config", str(config)], now=NOW,
                                   observer=lambda s, error=error: (_ for _ in ()).throw(error))
            self.assertEqual((code, json.loads(out.getvalue())), (0, {"ok": False, "code": "internal_error"}))
        # A record folder that cannot be written keeps its own code.
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(health, "write_record", side_effect=PermissionError()):
            code = health.main(["run", "--config", str(config), "--no-send"], now=NOW,
                               observer=lambda s: healthy_obs())
        self.assertEqual((code, json.loads(out.getvalue())), (0, {"ok": False, "code": "record_write_failed"}))


class StaticTests(unittest.TestCase):
    def test_script_never_writes_outside_its_record_folder_or_sends_mail_itself(self):
        text = SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("smtplib", "telegram", "api.telegram", "gmail", "Register-ScheduledTask", "Start-ScheduledTask",
                          "Disable-ScheduledTask", "shell=True", "os.system", "requests"):
            self.assertNotIn(forbidden, text, forbidden)
        self.assertEqual(text.count("os.replace("), 1)
        self.assertEqual(text.count("post_event("), 1)  # defined once; called only through the poster hook

    def test_files_are_free_of_real_addresses(self):
        for path in (SCRIPT, INSTALLER, EXAMPLE, RUNBOOK, Path(__file__)):
            text = path.read_text(encoding="utf-8")
            emails = [e for e in EMAIL_RE.findall(text) if not e.endswith("example.com")]
            self.assertEqual(emails, [], path.name)

    def test_runbook_names_the_rules_pauses_off_switch_and_monday_rule(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        for phrase in ("No `[ Daily Health ]` email on a Monday by 09:00 means the checker is down: tell Claude.",
                       "Disable-ScheduledTask -TaskPath '\\XB\\' -TaskName 'XB-DailyHealth'", "pause_expired",
                       "set `expected: on`", "xb_health_runs", "HEALTH SENDER UPDATE", "HEALTH CREDENTIALS",
                       "HEALTH N8N IMPORT", "HEALTH TEST EMAIL", "HEALTH TASK"):
            self.assertIn(phrase, text)
        for job in health.JOBS:
            self.assertIn("`%s`" % job, text)

    def test_runbook_describes_the_table_first_email_and_its_order(self):
        # #117 email tables E2: the owner reads the runbook for what the email looks like and when its live step may
        # run; a sender without report support would refuse every health email (OPS_ALERT_KEYS).
        text = RUNBOOK.read_text(encoding="utf-8")
        for phrase in ("## Email layout (table-first email)",
                       "`[ Daily Health ] 2 of 12 Jobs Need a Look, Thu 19 Nov`",
                       "`[ Daily Health ] All 12 Jobs OK, Mon 23 Nov`",
                       "**Table** `Job | Status | Since | What is wrong`",
                       "`Forward this email to Claude.` once",
                       "**Small print**: one note with the paused jobs, the jobs not watched and the Monday rule.",
                       "(`email_text_only`, with a count",
                       "**Read Text-Only Emails**",
                       "**Order: only after the table-first update of `XB Ops Alert Email` (table-first email, step E1) "
                       "is live.**",
                       "\"HEALTH EMAIL TABLES\""):
            self.assertIn(phrase, text)
        self.assertNotIn("[XB health]", text)


class InstallerStaticTests(unittest.TestCase):
    def setUp(self):
        self.text = INSTALLER.read_text(encoding="utf-8")
        self.code = "\n".join(line for line in self.text.splitlines() if not line.lstrip().startswith("#"))

    def test_task_shape(self):
        self.assertIn("SEPARATE OWNER OK", self.text)
        self.assertIn('[string]$TaskName = "XB-DailyHealth"', self.code)
        self.assertIn('[string]$TaskPath = "\\XB\\"', self.code)
        self.assertIn("New-ScheduledTaskTrigger -Daily -At $startAt", self.code)
        self.assertIn("(Get-Date).Date.AddHours(7).AddMinutes(30)", self.code)
        self.assertIn("-ExecutionTimeLimit (New-TimeSpan -Minutes 5)", self.code)
        self.assertIn("-MultipleInstances IgnoreNew", self.code)
        self.assertIn("-StartWhenAvailable", self.code)
        self.assertIn("-LogonType Interactive", self.code)
        self.assertIn("-RunLevel Limited", self.code)
        self.assertIn('run --config', self.code)
        self.assertNotIn("-Force", self.code)
        self.assertNotIn("--no-send", self.code)

    def test_dry_run_is_the_default_and_comes_before_register(self):
        self.assertIn("if ($DryRun -or -not $Register) {", self.code)
        self.assertLess(self.code.index("if ($DryRun -or -not $Register) {"), self.code.index("Register-ScheduledTask `"))
        self.assertLess(self.code.index("check-settings"), self.code.index("if ($DryRun -or -not $Register) {"))
        self.assertEqual(self.code.count("Register-ScheduledTask"), 1)
        # Windows PowerShell 5.1: $PSScriptRoot is resolved in the body, never in a param() default.
        param_block = self.code[self.code.index("param("):self.code.index("$ErrorActionPreference")]
        self.assertNotIn("$PSScriptRoot", param_block)
        self.assertIn('$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path', self.code)

    def test_parses_when_powershell_available(self):
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if shell is None:
            self.skipTest("PowerShell is not installed")
        command = ("$e = $null; [System.Management.Automation.Language.Parser]::ParseFile("
                   "$env:XB_HEALTH_INSTALLER, [ref]$null, [ref]$e) | Out-Null; "
                   "if (@($e).Count -gt 0) { $e | ForEach-Object { $_.Message }; exit 1 }")
        env = dict(os.environ, XB_HEALTH_INSTALLER=str(INSTALLER))
        done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True,
                              text=True, timeout=120, env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


class InstallerPowerShell51Tests(unittest.TestCase):
    """Runs the installer under Windows PowerShell 5.1 with -File and -DryRun only.

    -DryRun stops before Register-ScheduledTask and the task name is test-only, so nothing is ever
    registered. Fake user name and fake settings in a temporary folder only.
    """

    TASK_NAME = "XB daily health installer test (never registered)"

    def setUp(self):
        if os.name != "nt":
            self.skipTest("Windows PowerShell 5.1 runs only on Windows")
        self.shell = shutil.which("powershell")
        if self.shell is None:
            self.skipTest("Windows PowerShell is not installed")
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config = Path(self.tmp) / "daily_health.local.json"
        # Pauses far ahead would go stale; this settings file has none, so it stays valid.
        self.config.write_text(json.dumps(raw_settings(self.tmp)), encoding="utf-8")

    def run_installer(self, *extra, config=None):
        args = [self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(INSTALLER),
                "-PythonExe", sys.executable, "-UserId", "EXAMPLE-PC\\example-user", "-TaskName", self.TASK_NAME,
                "-ConfigPath", str(config or self.config), "-DryRun", *extra]
        done = subprocess.run(args, capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout + done.stderr

    def test_runs_under_windows_powershell_5_1(self):
        done = subprocess.run([self.shell, "-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.Major"],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.stdout.strip(), "5", done.stdout + done.stderr)

    def test_dry_run_finds_this_clone_and_checks_the_settings(self):
        code, out = self.run_installer()
        self.assertEqual(code, 0, out)
        self.assertIn("Dry run: would register \\XB\\" + self.TASK_NAME, out)
        self.assertIn("Repo root: " + str(ROOT), out)
        self.assertIn('Settings check: {"ok": true}', out)
        self.assertIn("Nothing was registered.", out)

    def test_dry_run_wins_over_register(self):
        code, out = self.run_installer("-Register")
        self.assertEqual(code, 0, out)
        self.assertIn("Nothing was registered.", out)

    def test_example_settings_are_refused_before_anything_else(self):
        code, out = self.run_installer(config=EXAMPLE)
        self.assertNotEqual(code, 0, out)
        self.assertIn("Settings check failed", out)
        self.assertIn("settings_drive_root_invalid", out)
        self.assertNotIn("Dry run:", out)

    def test_bad_task_path_is_refused(self):
        for bad in ("\\", "XB", "\\XB", "\\X;B\\", "\\..\\"):
            with self.subTest(task_path=bad):
                code, out = self.run_installer("-TaskPath", bad)
                self.assertNotEqual(code, 0, out)
                self.assertIn("TaskPath must look like", out)
                self.assertNotIn("Dry run:", out)


# --------------------------------------------------------------------------------------------- #
# #325 rows 1-4 (whole-system review, 19 Dec 2026)
# --------------------------------------------------------------------------------------------- #

sys.path.insert(0, str(ROOT / "directlocal"))
import xb_task_run_status as task_run  # noqa: E402  (the VM wrapper: its contract is pinned against the checker's)

VM_JOBS = ("member_sync", "member_core", "member_tags", "xt_till_status")


class GapsRunTests(unittest.TestCase):
    """Rows 1 and 2: a test run keeps the 07:30 record, and one bounded retry covers the Drive start-up race."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.settings = health.parse_settings(raw_settings(self.tmp), NOW)
        self.sleeps = []
        self.records = Path(self.tmp) / "records"

    def run_check(self, observer, now=NOW, no_send=False):
        return health.run(self.settings, now, no_send=no_send, observer=observer, cred_reader=lambda t: SECRET,
                          poster=lambda url, headers, body, timeout: 200, sleeper=self.sleeps.append)

    def test_a_test_run_after_0730_never_overwrites_the_real_record(self):
        """The 18 Dec 2026 case: the 07:30 run found the Drive folder unreadable (FAIL); a `run --no-send` at
        08:06 judged all OK and overwrote that morning's record, so the FAIL was gone from the history."""
        down = dict(healthy_obs(), drive_root_ok=False)
        self.run_check(lambda s: down)
        real = self.records / "health_2026-11-19.json"
        before = real.read_bytes()
        self.assertEqual(json.loads(before)["send_status"], "posted")
        self.run_check(lambda s: healthy_obs(), now=NOW + timedelta(minutes=36), no_send=True)
        self.assertEqual(real.read_bytes(), before)
        self.assertEqual(health.worst(json.loads(before)["event"]), "FAIL")
        manual = json.loads((self.records / "health_2026-11-19.manual.json").read_text(encoding="utf-8"))
        self.assertEqual(manual["send_status"], "not_sent")
        self.assertEqual(entry(manual["event"], "drive_folder")["verdict"], "OK")
        # The test run's own file is never read back as a day's record (Since, yesterday's send).
        self.assertEqual(set(health.read_records(self.records, date(2026, 11, 20))), {"2026-11-19"})
        self.assertEqual(health.read_records(self.records, date(2026, 11, 20))["2026-11-19"]["send_status"], "posted")

    def test_a_test_run_on_a_day_without_a_real_record_still_writes_only_its_own_file(self):
        self.run_check(lambda s: healthy_obs(), no_send=True)
        self.assertEqual(sorted(p.name for p in self.records.iterdir()), ["health_2026-11-19.manual.json"])

    def test_the_drive_start_up_race_is_read_again_once(self):
        """18 Dec 2026: Google Drive's helper started 3 s after the checker, so the Drive folder and every
        Drive status file read as missing for a moment."""
        calls = []

        def observer(s):
            calls.append(1)
            if len(calls) == 1:
                obs = dict(healthy_obs(), drive_root_ok=False)
                for key in ("stock_status", "stock_manifest", "arap_status", "arap_manifest", "sales_status",
                            "sales_manifest"):
                    obs[key] = None
                return obs
            return healthy_obs()

        result = self.run_check(observer)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.sleeps, [health.DRIVE_RETRY_SECONDS])
        self.assertEqual(health.worst(result["event"]), "OK")

    def test_the_retry_is_bounded_to_one(self):
        calls = []

        def observer(s):
            calls.append(1)
            return dict(healthy_obs(), drive_root_ok=False, stock_status=None)

        result = self.run_check(observer)
        self.assertEqual((len(calls), self.sleeps), (2, [health.DRIVE_RETRY_SECONDS]))
        self.assertEqual(entry(result["event"], "drive_folder")["reasons"], ["folder_missing"])
        self.assertEqual(entry(result["event"], "ac2_stock_export")["reasons"], ["status_missing"])
        self.assertLessEqual(health.DRIVE_RETRY_SECONDS, 90)  # two reads still fit the task's PT5M limit

    def test_no_retry_when_drive_reads_are_fine_or_only_unwatched_files_are_missing(self):
        calls = []

        def observer(s):
            calls.append(1)
            # Every job here but these is on: member removals is not installed (its folder may not exist yet), and
            # the courier folder and the mirror log are local, not Drive.
            return dict(healthy_obs(), member_removals_status=None, courier_statements_status=None, mirror_status=None,
                        ap_poster_status=None, member_sync_status=None)

        self.run_check(observer)
        self.assertEqual((len(calls), self.sleeps), (1, []))

    def test_a_missing_drive_file_of_a_watched_vm_job_is_read_again(self):
        self.settings["expected"]["member_sync"] = "on"
        calls = []

        def observer(s):
            calls.append(1)
            return dict(healthy_obs(), member_sync_status=None) if len(calls) == 1 else healthy_obs()

        result = self.run_check(observer)
        self.assertEqual(len(calls), 2)
        self.assertEqual(entry(result["event"], "member_sync")["verdict"], "OK")


def vm_judge(job, status, now=NOW, expected="on", records=None, **thresholds):
    raw = raw_settings("C:\\fake-root")
    raw["expected"][job] = expected
    raw["thresholds"].update(thresholds)
    obs = dict(healthy_obs(), **{job + "_status": status})
    return entry(health.judge(health.parse_settings(raw, now), obs, records or {}, now), job)


class VmJobRunTests(unittest.TestCase):
    """Row 3: did-it-run checks for the member sync, member core, member tags and XT till status."""

    def test_the_four_vm_jobs_are_checker_jobs_and_member_tags_left_the_switched_off_summary(self):
        for job in VM_JOBS:
            self.assertIn(job, health.JOBS)
            self.assertNotIn(job, health.N8N_JOBS)
        self.assertEqual(health.N8N_JOBS, ("n8n_workflows", "simba_intake", "item_import", "website_checks"))
        example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        for job in VM_JOBS:
            self.assertEqual(example["expected"][job], "not_installed")
        runbook = RUNBOOK.read_text(encoding="utf-8")
        self.assertNotIn("the #288 summary (its own email); OK when `on`", runbook)

    def test_a_fresh_file_is_ok_for_each_job(self):
        for job in VM_JOBS:
            with self.subTest(job=job):
                e = vm_judge(job, healthy_obs()[job + "_status"])
                self.assertEqual((e["verdict"], e["reasons"]), ("OK", []))
                self.assertIsInstance(e["age_min"], int)

    def test_the_xt_till_status_morning_gap_is_normal(self):
        """XT till status runs hourly 10:20 to 22:20, so at 07:30 a healthy file is about 9 h old."""
        e = vm_judge("xt_till_status", task_run_status("xt_till_status", "2026-11-18T22:21:09+08:00"))
        self.assertEqual(e["verdict"], "OK")
        e = vm_judge("xt_till_status", task_run_status("xt_till_status", "2026-11-18T19:20:09+08:00"))
        self.assertEqual(e["reasons"], ["last_run_old"])

    def test_stale_files_warn_then_fail(self):
        cases = {
            "member_sync": ("2026-11-19T06:20:00+08:00", "2026-11-18T05:00:00+08:00"),
            "member_core": ("2026-11-19T06:20:00+08:00", "2026-11-18T05:00:00+08:00"),
            "member_tags": ("2026-11-19T01:00:00+08:00", "2026-11-18T05:00:00+08:00"),
            "xt_till_status": ("2026-11-18T19:00:00+08:00", "2026-11-18T05:00:00+08:00"),
        }
        for job, (old, too_old) in cases.items():
            with self.subTest(job=job):
                mode = "run" if job == "member_sync" else "observe"
                e = vm_judge(job, task_run_status(job, old, mode=mode))
                self.assertEqual((e["verdict"], e["reasons"]), ("WARN", ["last_run_old"]))
                e = vm_judge(job, task_run_status(job, too_old, mode=mode))
                self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", ["last_run_too_old"]))

    def test_missing_or_foreign_files_are_status_missing(self):
        good = healthy_obs()["member_tags_status"]
        for bad in (None, {}, dict(good, job="member_core"), dict(good, schema="x"), dict(good, extra=1),
                    dict(good, exit=2), dict(good, result="refused"), dict(good, mode="run"),
                    dict(good, finished_at="2026-11-19 06:11:42"), dict(good, refusal_code="writer_busy"),
                    dict(good, result="refused", exit=2, refusal_code="member 12345678")):
            with self.subTest(bad=bad):
                e = vm_judge("member_tags", bad)
                self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", ["status_missing"]))

    def test_the_last_run_result(self):
        e = vm_judge("member_core", task_run_status("member_core", "2026-11-19T07:16:02+08:00", result="refused", exit=2,
                                                     refusal_code="benefits_config_invalid"))
        self.assertEqual((e["verdict"], e["reasons"], e["detail"]), ("WARN", ["last_run_refused"], None))
        for result, code in (("crashed", 1), ("stopped_at_limit", 1), ("no_answer", 0), ("not_started", 1)):
            with self.subTest(result=result):
                e = vm_judge("member_core", task_run_status("member_core", "2026-11-19T07:16:02+08:00", result=result,
                                                             exit=code))
                self.assertEqual((e["verdict"], e["reasons"]), ("WARN", ["last_run_failed"]))
        e = vm_judge("member_tags", task_run_status("member_tags", "2026-11-19T06:11:42+08:00",
                                                     result="completed_with_alerts", exit=3, run_stopped="writer_busy"))
        self.assertEqual(e["verdict"], "OK")
        # G2 r1 L1 on PR 541: an XT till run that found the run before still holding the ledger did nothing and
        # exited 0 (#508); it is not a failed run. Only the XT till job says busy, and only with exit 0.
        e = vm_judge("xt_till_status", task_run_status("xt_till_status", "2026-11-18T22:21:09+08:00", result="busy",
                                                       busy_since="2026-11-18T22:21:09+08:00"))
        self.assertEqual((e["verdict"], e["reasons"]), ("OK", []))
        for job, exit_code in (("member_core", 0), ("xt_till_status", 3)):
            with self.subTest(job=job, exit=exit_code):
                e = vm_judge(job, task_run_status(job, "2026-11-19T07:16:02+08:00", result="busy", exit=exit_code,
                                                  busy_since="2026-11-19T07:16:02+08:00"))
                self.assertEqual((e["verdict"], e["reasons"]), ("FAIL", ["status_missing"]))

    def test_a_run_ended_by_its_stop_file_shows_as_paused(self):
        """#325 row 13: the tool finished (exit 0, or 3 with an alert) but wrote nothing, so it is not OK."""

        for job in VM_JOBS:
            good = healthy_obs()[job + "_status"]
            for result, code in (("completed", 0), ("completed_with_alerts", 3)):
                with self.subTest(job=job, result=result):
                    e = vm_judge(job, dict(good, result=result, exit=code, run_stopped="stop_file_present"))
                    self.assertEqual((e["verdict"], e["reasons"]), ("WARN", ["paused_by_stop_file"]))
        # An old file still says so next to its age; any other stop code is the tool's own alert.
        old = task_run_status("member_core", "2026-11-18T05:00:00+08:00", run_stopped="stop_file_present")
        self.assertEqual(vm_judge("member_core", old)["reasons"], ["last_run_too_old", "paused_by_stop_file"])
        other = task_run_status("member_core", "2026-11-19T07:16:02+08:00", run_stopped="write_uncertain")
        self.assertEqual(vm_judge("member_core", other)["verdict"], "OK")

    def test_a_ledger_held_past_a_few_hours_warns(self):
        """Row 8: every run since `busy_since` found the XT till ledger held by another command."""
        def busy(since, finished="2026-11-18T22:20:09+08:00"):
            e = vm_judge("xt_till_status", task_run_status("xt_till_status", finished, result="busy", busy_since=since))
            return e["verdict"], e["reasons"], e["count"]

        self.assertEqual(busy("2026-11-18T20:20:07+08:00"), ("OK", [], None))
        # Four hourly runs in a row, a few seconds short of 3 h apart, count as 3 h.
        self.assertEqual(busy("2026-11-18T19:20:11+08:00"), ("WARN", ["ledger_held"], 3))
        self.assertEqual(busy("2026-11-18T10:20:07+08:00"), ("WARN", ["ledger_held"], 12))
        self.assertEqual(busy("2020-01-01T10:20:07+08:00")[2], 9999)  # n8n accepts at most 10000
        for bad in (None, "", 7, "2026-11-18T22:20:10+08:00", "2026-11-18 19:20:11", "2026-02-31T19:20:11+08:00"):
            with self.subTest(busy_since=bad):
                self.assertEqual(busy(bad)[1], ["status_missing"])
        e = vm_judge("xt_till_status", task_run_status("xt_till_status", "2026-11-18T22:20:09+08:00",
                                                       busy_since="2026-11-18T19:20:11+08:00"))
        self.assertEqual(e["reasons"], ["status_missing"])  # only a busy run says since when

    def test_not_installed_jobs_are_not_judged(self):
        e = vm_judge("member_sync", None, expected="not_installed")
        self.assertEqual((e["state"], e["verdict"]), ("not_installed", "NA"))

    def test_the_checker_and_the_wrapper_share_one_contract(self):
        fixture = json.loads(TASK_RUN_FIXTURE.read_text(encoding="utf-8"))
        task_run.check_status(fixture)
        rules = health.TaskRunRules("member_tags")
        self.assertTrue(rules.valid(fixture))
        self.assertEqual(health.TaskRunRules.keys, task_run.STATUS_KEYS)
        self.assertEqual(health.TaskRunRules.schema, task_run.STATUS_SCHEMA)
        self.assertEqual(health.TaskRunRules.results, task_run.RESULTS)
        self.assertEqual(health.TaskRunRules.busy_jobs, tuple(j for j in VM_JOBS if task_run.JOBS[j].busy))
        self.assertEqual({job: health.TaskRunRules.modes[job] for job in VM_JOBS},
                         {job: task_run.JOBS[job].modes for job in VM_JOBS})
        hostile = [dict(fixture, exit=True), dict(fixture, exit=2), dict(fixture, mode="apply", job="member_sync"),
                   dict(fixture, run_stopped="1234x"), dict(fixture, result="completed", run_stopped=["x"])]
        for bad in hostile:
            with self.subTest(bad=bad):
                self.assertFalse(rules.valid(bad))
                with self.assertRaises(task_run.removals.StatusError):
                    task_run.check_status(bad)


class N8nBackupTests(unittest.TestCase):
    """Row 4: WARN when the newest n8n backup zip is older than 26 h."""

    def judge(self, newest, expected="on"):
        raw = raw_settings("C:\\fake-root")
        raw["expected"]["n8n_backup"] = expected
        obs = dict(healthy_obs(), n8n_backup_newest=newest)
        return entry(health.judge(health.parse_settings(raw, NOW), obs, {}, NOW), "n8n_backup")

    def test_age_rules(self):
        e = self.judge(datetime(2026, 11, 19, 3, 3, tzinfo=SGT))
        self.assertEqual((e["verdict"], e["reasons"], e["age_min"]), ("OK", [], 267))
        e = self.judge(datetime(2026, 11, 18, 5, 29, tzinfo=SGT))
        self.assertEqual((e["verdict"], e["reasons"]), ("WARN", ["backup_old"]))
        e = self.judge(None)
        self.assertEqual((e["verdict"], e["reasons"], e["age_min"]), ("WARN", ["backup_missing"], None))
        self.assertEqual(health.THRESHOLDS["n8n_backup_warn_age"][0], 26 * 60)
        self.assertEqual(set(health.REASONS["n8n_backup"].values()) - {health.FAIL}, {health.WARN})
        self.assertEqual(self.judge(None, expected="not_installed")["verdict"], "NA")

    def test_the_reader_lists_zip_names_only(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.assertIsNone(health.newest_zip_time(tmp / "missing"))
        self.assertIsNone(health.newest_zip_time(tmp))
        for name, stamp in (("n8n-backup-1.zip", 1700000000), ("n8n-backup-2.ZIP", 1700003600),
                            ("notes.txt", 1700090000)):
            (tmp / name).write_bytes(b"fake")
            os.utime(tmp / name, (stamp, stamp))
        (tmp / "folder.zip").mkdir()
        os.utime(tmp / "folder.zip", (1700099999, 1700099999))
        self.assertEqual(health.newest_zip_time(tmp), datetime.fromtimestamp(1700003600, SGT))
        obs = health.observe(health.parse_settings(raw_settings(str(tmp), n8n_backup_folder=str(tmp)), NOW),
                             task_reader=lambda p: [], json_reader=lambda p: None, is_dir=lambda p: True)
        self.assertEqual(obs["n8n_backup_newest"], datetime.fromtimestamp(1700003600, SGT))

    def test_the_reader_looks_inside_the_dated_subfolders_of_the_backup_job(self):
        """Row 10 (live step HG2, 22 Dec 2026): the backup job puts each zip in its own dated subfolder."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)

        def write(path, stamp, data=b"fake"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            os.utime(path, (stamp, stamp))

        def verdict():
            now = datetime.fromtimestamp(1700100000, SGT)
            raw = raw_settings(str(tmp), n8n_backup_folder=str(tmp))
            raw["expected"]["n8n_backup"] = "on"
            obs = dict(healthy_obs(), n8n_backup_newest=health.newest_zip_time(tmp))
            e = entry(health.judge(health.parse_settings(raw, now), obs, {}, now), "n8n_backup")
            return e["verdict"], e["reasons"]

        (tmp / "n8n-production-20231116-0300").mkdir()  # a run that made its folder but no zip
        self.assertEqual(verdict(), ("WARN", ["backup_missing"]))
        write(tmp / "n8n-production-20231116-0300" / "n8n-production-20231116-0300.zip", 1700090000, b"")  # an empty zip
        write(tmp / "n8n-production-20231116-0300" / "notes.txt", 1700090000)
        write(tmp / "n8n-production-20231116-0300" / "deeper" / "other.zip", 1700090000)  # one level down only
        self.assertEqual(verdict(), ("WARN", ["backup_missing"]))
        write(tmp / "n8n-production-20231113-0300" / "n8n-production-20231113-0300.zip", 1700000000)
        self.assertEqual(verdict(), ("WARN", ["backup_old"]))
        write(tmp / "n8n-production-20231115-0300" / "n8n-production-20231115-0300.zip", 1700080000)
        self.assertEqual(health.newest_zip_time(tmp), datetime.fromtimestamp(1700080000, SGT))
        self.assertEqual(verdict(), ("OK", []))

    def test_an_empty_zip_alone_in_its_dated_folder_is_not_a_backup(self):
        """#325 row 14: nothing lies beside the zip, so only its size shows that it is no backup."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)

        def backup(day, stamp, data):
            path = tmp / ("n8n-production-202311%s-0300" % day) / ("n8n-production-202311%s-0300.zip" % day)
            path.parent.mkdir()
            path.write_bytes(data)
            os.utime(path, (stamp, stamp))

        backup("16", 1700090000, b"")
        self.assertIsNone(health.newest_zip_time(tmp))
        backup("15", 1700000000, b"fake")
        self.assertEqual(health.newest_zip_time(tmp), datetime.fromtimestamp(1700000000, SGT))  # the last good one

    def test_a_zip_left_by_a_run_that_failed_partway_is_not_a_backup(self):
        """Row 11: the job deletes its source files only once the zip is complete, so a zip that still has them (or
        anything else) beside it in its dated subfolder is a broken one, whatever its size."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)

        def run_folder(day, stamp, *left_over):
            folder = tmp / ("n8n-production-202311%s-0300" % day)
            folder.mkdir()
            for name in (folder.name + ".zip",) + left_over:
                (folder / name).write_bytes(b"fake" * 30)
                os.utime(folder / name, (stamp, stamp))
            return folder

        sources = ("backup.log", "database.sql", "restore-manifest.json")
        broken = run_folder("16", 1700090000, *sources)
        self.assertIsNone(health.newest_zip_time(tmp))
        good = run_folder("15", 1700000000)
        self.assertEqual(health.newest_zip_time(tmp), datetime.fromtimestamp(1700000000, SGT))  # the last good one
        (good / "extra").mkdir()  # a folder beside the zip is a leftover too
        self.assertIsNone(health.newest_zip_time(tmp))
        for name in sources:
            (broken / name).unlink()
        self.assertEqual(health.newest_zip_time(tmp), datetime.fromtimestamp(1700090000, SGT))


# --------------------------------------------------------------------------------------------- #
# The not-yet-proven list (#268, owner decision INT-AUT268-B4-DAILY)
# --------------------------------------------------------------------------------------------- #

PROOF_NOW = datetime(2026, 12, 19, 7, 30, tzinfo=SGT)  # the first morning after the 18 Dec switch-ons


def proof_raw(tmp="C:\\fake-root", stale_hours=6, **tools):
    """The example's proof block with a fake folder; ``tools`` replaces whole tool entries (None drops one)."""

    raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))["proof"]
    raw = dict(raw, folder=str(Path(tmp) / "drive" / "write_proof"), stale_hours=stale_hours)
    for tool, entry in tools.items():
        if entry is None:
            raw["tools"].pop(tool)
        else:
            raw["tools"][tool] = dict(raw["tools"][tool], **entry)
    return raw


def proof_status(written_at="2026-12-19T07:25:03+08:00", **tools):
    """The shared fixture (the VM writer's contract), with ``tools`` entries changed: a dict of top-level keys,
    plus ``actions`` given as {kind: [SGT minutes]} (newest first is not needed)."""

    status = json.loads(PROOF_FIXTURE.read_text(encoding="utf-8"))
    status["written_at"] = written_at
    for tool, changes in tools.items():
        changes = dict(changes)
        actions = changes.get("actions")
        if isinstance(actions, dict):
            changes.pop("actions")
        status["tools"][tool].update(changes)
        if isinstance(actions, dict):
            for kind, times in actions.items():
                times = sorted(times, reverse=True)
                status["tools"][tool]["actions"][kind] = {"count": len(times), "first_at": times[-1] if times else None,
                                                          "times": times[:20]}
    return status


def unread(tool_status, code):
    return dict(tool_status, read=code, book=None, write_switch=None, actions=None)


def proof_settings(raw_proof, tmp="C:\\fake-root", now=PROOF_NOW):
    return health.parse_settings(raw_settings(tmp, proof=raw_proof), now)


def proof_event(status, now=PROOF_NOW, **tools):
    obs = dict(healthy_obs(), proof_status=status)
    return health.judge(proof_settings(proof_raw(**tools)), obs, {}, now)


def listed(event):
    return {entry["tool"]: entry for entry in event["proof"]}


class WriteProofTests(unittest.TestCase):
    def test_no_real_action_part_way_and_proven(self):
        # Fixture: member core 1 upgrade (of 3) since 18 Dec 23:07, tags 10 adds (pilot) with no switch-on date,
        # removals switch off and nothing done, XT 1 lowered limit at its 22:27 switch-on.
        status = proof_status(xt_till={"actions": {"limit_lowered": []}})
        event = proof_event(status)  # the example's proof_from: the minute after the read-back
        entries = listed(event)
        self.assertEqual(list(entries), ["member_core", "member_tags", "xt_till"])  # removals: not switched on
        # Part-way: 1 of 3.
        self.assertEqual(entries["member_core"], {
            "tool": "member_core", "read": "ok", "since": "2026-12-18", "days": 1, "last_kind": "upgrade",
            "last_at": "2026-12-18", "needs": [{"kinds": ["upgrade", "extend"], "min": 3, "have": 1}]})
        # No real action yet, switch on.
        self.assertEqual(entries["xt_till"]["needs"], [{"kinds": ["limit_lowered"], "min": 1, "have": 0}])
        self.assertEqual((entries["xt_till"]["last_kind"], entries["xt_till"]["last_at"]), (None, None))
        # Tags: adds met; T4, T5 hand checks and a real removal still needed; since the first pilot add.
        self.assertEqual(entries["member_tags"]["needs"], [{"check": "tags_t4_normal_cap"},
                                                           {"check": "tags_t5_segment_check"},
                                                           {"kinds": ["remove"], "min": 1, "have": 0}])
        self.assertEqual((entries["member_tags"]["since"], entries["member_tags"]["days"]), ("2026-12-10", 9))
        self.assertEqual(entries["member_tags"]["last_kind"], "add")
        # Proven: 3 core writes after the switch-on, a later lowered limit: both leave the list.
        status = proof_status(member_core={"actions": {"upgrade": ["2026-12-18T23:07", "2026-12-19T00:15"],
                                                       "extend": ["2026-12-19T01:00"]}},
                              xt_till={"actions": {"limit_lowered": ["2026-12-18T22:27", "2026-12-19T00:27"]}})
        self.assertEqual(list(listed(proof_event(status))), ["member_tags"])

    def test_proof_counts_only_after_its_start(self):
        # XT: the 22:27 read-back write is the switch-on itself, not the further lowered limit the owner asked for,
        # so proof_from is the minute after it.
        status = proof_status()
        # Without proof_from, counted from the switch-on minute itself.
        self.assertNotIn("xt_till", listed(proof_event(status, xt_till={"proof_from": None})))
        event = proof_event(status)  # the example's proof_from: the minute after the read-back
        self.assertEqual(listed(event)["xt_till"]["needs"], [{"kinds": ["limit_lowered"], "min": 1, "have": 0}])
        self.assertEqual(listed(event)["xt_till"]["last_at"], "2026-12-18")
        # Core: a write before the switch-on (an earlier hand pilot) is not counted toward its 3.
        status = proof_status(member_core={"actions": {"upgrade": ["2026-12-18T20:00", "2026-12-18T23:30",
                                                                   "2026-12-19T00:30"]}})
        self.assertEqual(listed(proof_event(status))["member_core"]["needs"][0]["have"], 2)

    def test_hand_checks_leave_only_when_the_settings_record_them(self):
        status = proof_status(member_tags={"actions": {"remove": ["2026-12-15T10:00"]}})
        entries = listed(proof_event(status))
        self.assertEqual(entries["member_tags"]["needs"], [{"check": "tags_t4_normal_cap"},
                                                           {"check": "tags_t5_segment_check"}])
        event = proof_event(status, member_tags={"checks_done": ["tags_t4_normal_cap", "tags_t5_segment_check"]})
        self.assertNotIn("member_tags", listed(event))

    def test_missing_proof_file_lists_every_tool_as_cant_read(self):
        event = proof_event(None)
        entries = listed(event)
        self.assertEqual(list(entries), list(health.PROOF_TOOLS))
        for entry in entries.values():
            self.assertEqual(entry["read"], "file_missing")
            self.assertEqual((entry["last_kind"], entry["last_at"]), (None, None))
            self.assertTrue(entry["needs"])
            self.assertTrue(all(need.get("have", None) is None for need in entry["needs"]))
        self.assertEqual(entries["member_core"]["since"], "2026-12-18")

    def test_stale_and_invalid_files_are_cant_read_never_proven(self):
        proven = proof_status(member_core={"actions": {"upgrade": ["2026-12-18T23:10", "2026-12-18T23:20",
                                                                   "2026-12-18T23:30"]}})
        stale = dict(proven, written_at="2026-12-19T01:25:03+08:00")  # 6 h 05 min old
        self.assertEqual(listed(proof_event(stale))["member_core"]["read"], "file_stale")
        self.assertNotIn("member_core", listed(proof_event(dict(proven, written_at="2026-12-19T01:31:00+08:00"))))
        future = dict(proven, written_at="2026-12-19T09:31:00+08:00")
        self.assertEqual(listed(proof_event(future))["member_core"]["read"], "file_stale")
        for broken in (dict(proven, schema="xb.other"), dict(proven, extra=1), {"tools": {}},
                       proof_status(member_core={"read": "proven"}), proof_status(member_core={"book": "other"}),
                       "not a dict"):
            entries = listed(proof_event(broken))
            self.assertEqual({entry["read"] for entry in entries.values()}, {"file_invalid"}, broken)
            self.assertIn("member_core", entries)
        self.assertEqual(listed(proof_event(stale, stale_hours=12)), {
            tool: entry for tool, entry in listed(proof_event(stale, stale_hours=12)).items()})
        self.assertNotIn("member_core", listed(proof_event(stale, stale_hours=12)))

    def test_a_write_dated_after_the_check_day_makes_the_file_untrusted(self):
        # A wrong VM clock: never proof, and a future day in the event would make n8n refuse the whole email.
        status = proof_status(member_core={"actions": {"upgrade": ["2026-12-18T23:07", "2026-12-19T09:00",
                                                                   "2026-12-20T09:00"]}})
        entries = listed(proof_event(status))
        self.assertEqual({entry["read"] for entry in entries.values()}, {"file_invalid"})
        self.assertEqual(list(entries), list(health.PROOF_TOOLS))

    def test_a_switch_on_after_the_check_is_refused(self):
        with self.assertRaises(health.SettingsError) as caught:
            health.parse_settings(raw_settings("C:\\fake-root", proof=proof_raw(
                member_tags={"switched_on": "2026-12-19T07:31"})), PROOF_NOW)
        self.assertEqual(caught.exception.code, "settings_proof_time_invalid")
        health.parse_settings(raw_settings("C:\\fake-root", proof=proof_raw(
            member_tags={"switched_on": "2026-12-19T07:30"})), PROOF_NOW)

    def test_a_tool_the_writer_could_not_read_is_cant_read(self):
        base = proof_status()
        for code in ("ledger_missing", "ledger_unreadable", "ledger_not_recognised", "config_unreadable",
                     "not_configured"):
            status = proof_status(member_removals=unread(base["tools"]["member_removals"], code))
            entry = listed(proof_event(status))["member_removals"]
            self.assertEqual(entry["read"], code)
            self.assertEqual(entry["needs"], [{"kinds": ["expire"], "min": 1, "have": None},
                                              {"kinds": ["revoke"], "min": 1, "have": None}])
            self.assertEqual((entry["since"], entry["days"]), (None, None))

    def test_a_test_book_ledger_is_never_proof(self):
        status = proof_status(member_core={"book": "test", "actions": {"upgrade": ["2026-12-19T00:01",
                                                                                   "2026-12-19T00:02",
                                                                                   "2026-12-19T00:03"]}})
        entry = listed(proof_event(status))["member_core"]
        self.assertEqual(entry["read"], "test_book")
        self.assertEqual(entry["needs"][0]["have"], None)

    def test_switched_on_by_the_write_switch_alone(self):
        status = proof_status(member_removals={"write_switch": True})
        entry = listed(proof_event(status))["member_removals"]
        self.assertEqual((entry["since"], entry["days"], entry["last_kind"]), (None, None, None))
        self.assertEqual([need["have"] for need in entry["needs"]], [0, 0])

    def test_a_tool_not_in_the_settings_is_never_listed(self):
        event = proof_event(None, member_tags=None, member_removals=None)
        self.assertEqual(list(listed(event)), ["member_core", "xt_till"])

    def test_config_rules_replace_the_defaults(self):
        status = proof_status()
        event = proof_event(status, member_core={"rules": [{"kinds": ["upgrade"], "min": 1}]},
                            xt_till={"proof_from": None, "rules": [{"kinds": ["limit_lowered", "closed"], "min": 2}]})
        # Core: its 1 upgrade at the switch-on minute meets a rule of 1; XT: 1 of 2.
        entries = listed(event)
        self.assertNotIn("member_core", entries)
        self.assertEqual(entries["xt_till"]["needs"], [{"kinds": ["limit_lowered", "closed"], "min": 2, "have": 1}])

    def test_the_list_never_changes_a_verdict(self):
        plain = judge(now=PROOF_NOW)
        with_proof = proof_event(None)
        self.assertNotIn("proof", plain)
        self.assertEqual(plain["jobs"], with_proof["jobs"])
        self.assertEqual(health.worst(plain), health.worst(with_proof))

    def test_observe_reads_the_file_from_the_proof_folder_only_when_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "drive" / "write_proof"
            folder.mkdir(parents=True)
            (folder / health.PROOF_FILE).write_text(json.dumps(proof_status()), encoding="utf-8")
            parsed = proof_settings(proof_raw(tmp), tmp)
            obs = health.observe(parsed, task_reader=lambda path: [])
            self.assertEqual(obs["proof_status"], proof_status())
            self.assertNotIn("proof_status", health.observe(settings(tmp), task_reader=lambda path: []))

    def test_proof_settings_refusals(self):
        def bad(code, **changes):
            raw = proof_raw()
            for key, value in changes.items():
                if key == "tool":
                    raw["tools"]["member_core"] = dict(raw["tools"]["member_core"], **value)
                elif key == "tools":
                    raw["tools"] = value
                else:
                    raw[key] = value
            with self.subTest(code=code, changes=changes):
                with self.assertRaises(health.SettingsError) as caught:
                    proof_settings(raw)
                self.assertEqual(caught.exception.code, code)

        bad("settings_proof_folder_invalid", folder="G:\\My Drive\\REPLACE-WITH-WRITE-PROOF-FOLDER")
        bad("settings_proof_folder_invalid", folder="relative\\folder")
        bad("settings_proof_stale_hours_invalid", stale_hours=1)
        bad("settings_proof_stale_hours_invalid", stale_hours=73)
        bad("settings_proof_tools_invalid", tools={})
        bad("settings_proof_tools_invalid", tools={"member_sync": {}})
        bad("settings_proof_tool_keys", tool={"extra": 1})
        bad("settings_proof_time_invalid", tool={"switched_on": "2026-12-18 23:07"})
        bad("settings_proof_time_invalid", tool={"proof_from": "2026-02-30T10:00"})
        bad("settings_proof_rule_invalid", tool={"rules": []})
        bad("settings_proof_rule_invalid", tool={"rules": [{"kinds": ["add"], "min": 1}]})  # not a core kind
        bad("settings_proof_rule_invalid", tool={"rules": [{"kinds": ["upgrade"], "min": 21}]})
        bad("settings_proof_rule_invalid", tool={"rules": [{"kinds": ["upgrade"], "min": 0}]})
        bad("settings_proof_rule_invalid", tool={"rules": [{"check": "Check T5"}]})
        bad("settings_proof_rule_invalid", tool={"rules": [{"check": "member_6590001234"}]})
        bad("settings_proof_rule_invalid", tool={"rules": [{"check": "a"}, {"check": "a"}]})
        # G2 L1 (PR 536): hand checks only, done or not, are refused (no needs left when the file is unread).
        bad("settings_proof_rule_invalid", tool={"rules": [{"check": "seven_clean_days"}],
                                                 "checks_done": ["seven_clean_days"]})
        bad("settings_proof_rule_invalid", tool={"rules": [{"check": "seven_clean_days"}]})
        bad("settings_proof_checks_done_invalid", tool={"checks_done": ["tags_t5_segment_check"]})
        raw = raw_settings("C:\\fake-root", proof=proof_raw())
        raw["proof"]["extra"] = 1
        with self.assertRaises(health.SettingsError) as caught:
            health.parse_settings(raw, NOW)
        self.assertEqual(caught.exception.code, "settings_proof_keys")

    def test_settings_without_proof_behave_as_before(self):
        self.assertIsNone(settings()["proof"])
        self.assertNotIn("proof", judge())

    def test_event_proof_holds_codes_and_numbers_only(self):
        event = proof_event(proof_status())
        text = json.dumps(event["proof"])
        without_dates = re.sub(r"\d{4}-\d{2}-\d{2}", "", text)
        self.assertIsNone(re.search(r"\d{4}", without_dates))
        self.assertIsNone(EMAIL_RE.search(text))


class WriteProofContractTests(unittest.TestCase):
    """The checker's copy of the VM writer's contract, pinned to the writer and the shared fixture."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "directlocal"))
        import xb_write_proof_status as writer
        cls.writer = writer

    def test_kinds_reads_and_names_match_the_writer(self):
        self.assertEqual(health.PROOF_KINDS, {tool: spec.kinds for tool, spec in self.writer.TOOLS.items()})
        self.assertEqual(health.PROOF_TOOL_READS, self.writer.READ_CODES)
        self.assertEqual((health.PROOF_FILE, health.PROOF_SCHEMA), (self.writer.STATUS_NAME, self.writer.STATUS_SCHEMA))
        self.assertEqual(health.PROOF_MAX_TIMES, self.writer.MAX_TIMES)
        for rules in health.PROOF_DEFAULT_RULES.values():
            for rule in rules:
                self.assertLessEqual(rule.get("min", 1), self.writer.MAX_TIMES)

    def test_both_sides_accept_the_fixture_and_refuse_the_same_shapes(self):
        good = proof_status()
        self.writer.check_status(good)
        self.assertTrue(health.WriteProof.valid(good))
        broken = []
        for change in (lambda s: s.update(extra=1), lambda s: s.update(schema="x"),
                       lambda s: s.update(written_at="2026-12-19T07:25:03Z"),
                       lambda s: s["tools"].pop("xt_till"),
                       lambda s: s["tools"]["member_core"].update(read="proven"),
                       lambda s: s["tools"]["member_core"].update(book="other"),
                       lambda s: s["tools"]["member_core"].update(write_switch="yes"),
                       lambda s: s["tools"]["member_core"]["actions"].update(member_no={"count": 0, "first_at": None,
                                                                                         "times": []}),
                       lambda s: s["tools"]["member_core"]["actions"]["upgrade"].update(count=2),
                       lambda s: s["tools"]["member_core"]["actions"]["upgrade"].update(first_at=None),
                       lambda s: s["tools"]["member_core"]["actions"]["upgrade"].update(times=["18 Dec"]),
                       lambda s: s["tools"]["member_tags"]["actions"]["add"]["times"].reverse(),
                       lambda s: s["tools"]["member_removals"].update(read="ledger_missing")):
            status = copy.deepcopy(good)
            change(status)
            broken.append(status)
        for status in broken:
            with self.subTest(status=status):
                self.assertFalse(health.WriteProof.valid(status))
                with self.assertRaises(self.writer.ProofError):
                    self.writer.check_status(status)


if __name__ == "__main__":
    unittest.main()
