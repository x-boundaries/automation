"""The item poster's task installer (#546 slice N1) under Windows PowerShell 5.1.

Dry-run behaviour only (the default: no -Register). Nothing is registered: the dry run reads nothing from Task Scheduler,
Register-ScheduledTask is never reached and no stand-in is used. Fake data only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _item_poster_support import settings  # noqa: E402
from _item_probe_support import ROOT, powershell  # noqa: E402

INSTALLER = ROOT / "scripts" / "install_autocount_item_poster_task.ps1"
NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
TEST_TASK = "XB-ItemPoster-InstallerTest"


@unittest.skipUnless(powershell(), "Windows PowerShell 5.1 is not installed")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xb-item-installer-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for sub in ("rows", "results", "status"):
            (self.tmp / "queue" / sub).mkdir(parents=True)
        self.settings = self.tmp / "item_poster.json"
        self.write_settings(dry_run=True)

    def write_settings(self, **over) -> None:
        self.settings.write_text(json.dumps(settings(self.tmp, **over)), encoding="utf-8")

    def install(self, *extra: str, name: str = TEST_TASK, python: str = sys.executable) -> tuple[int, str]:
        proc = subprocess.run([powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(INSTALLER),
                               "-UserId", "EXAMPLE-PC\\example-user", "-SettingsPath", str(self.settings), "-PythonExe", python, "-TaskName", name, *extra],
                              capture_output=True, timeout=180, check=False)
        return proc.returncode, (proc.stdout + proc.stderr).decode("utf-8", "replace")

    def assert_refused(self, words: str, *extra: str, **kw) -> None:
        code, out = self.install(*extra, **kw)
        self.assertNotEqual(code, 0)
        self.assertIn(words, " ".join(out.split()))
        self.assertNotIn("Task XML:", out)

    @staticmethod
    def task(output: str) -> ElementTree.Element:
        return ElementTree.fromstring(output.split("Task XML:", 1)[1].split("Nothing was registered.", 1)[0].strip().replace('encoding="UTF-16"', ""))

    def test_the_default_is_a_dry_run_every_15_minutes_from_0012(self):
        code, out = self.install()
        self.assertEqual(code, 0, out)
        self.assertIn("Dry run (the default): would register \\XB\\" + TEST_TASK, out)
        self.assertIn("Book AED_TESTINGAPI; dry_run true; every 15 minutes from 00:12, no end", out)
        self.assertIn("Nothing was registered.", out)
        task = self.task(out)
        triggers = list(task.find(f"{NS}Triggers"))
        self.assertEqual([t.tag for t in triggers], [f"{NS}TimeTrigger"], "one trigger only: no double start")
        self.assertRegex(triggers[0].findtext(f"{NS}StartBoundary"), r"\A\d{4}-\d{2}-\d{2}T00:12:00\Z")
        self.assertEqual(triggers[0].findtext(f"{NS}Repetition/{NS}Interval"), "PT15M")
        self.assertIsNone(triggers[0].find(f"{NS}Repetition/{NS}Duration"), "repeats with no end")
        self.assertEqual([task.findtext(f"{NS}Settings/{NS}{n}") for n in ("MultipleInstancesPolicy", "ExecutionTimeLimit")], ["IgnoreNew", "PT10M"])
        self.assertEqual([task.findtext(f"{NS}Principals/{NS}Principal/{NS}{n}") for n in ("LogonType", "RunLevel")], ["Password", "LeastPrivilege"])
        # PS 5.1 may print a temp path in its 8.3 short form, so the files are compared, not the texts.
        match = re.fullmatch(r'"([^"]+)" run --settings "([^"]+)"', task.findtext(f"{NS}Actions/{NS}Exec/{NS}Arguments"))
        self.assertTrue(os.path.samefile(match.group(1), ROOT / "autocount-item-poster" / "xb_item_poster.py"))
        self.assertTrue(os.path.samefile(match.group(2), self.settings))

    def test_every_task_scheduler_call_comes_after_the_dry_runs_exit(self):
        source = INSTALLER.read_text(encoding="utf-8")
        dry = source.index("if (-not $Register) {")
        for call in ("Get-ScheduledTask -TaskName", "$credential = Get-Credential", "Register-ScheduledTask -TaskName"):
            self.assertEqual(source.count(call), 1)
            self.assertLess(source.index("exit 0", dry), source.index(call))

    def test_the_minutes_of_other_tasks_are_refused(self):
        code, out = self.install("-OffsetMinutes", "13")
        self.assertIn("from 00:13", out)
        for offset in ("0", "5", "7", "11", "15"):
            with self.subTest(offset=offset):
                self.assert_refused("OffsetMinutes must be from 1 to 14 and not 5, 7 or 11", "-OffsetMinutes", offset)

    def test_name_folder_and_logon_are_pinned(self):
        for name in ("XB-APPoster", "XB-ItemPosterX", "xb-itemposter", "XB-ItemPoster-"):
            with self.subTest(name=name):
                self.assert_refused("TaskName must be XB-ItemPoster", name=name)
        self.assert_refused("LogonType must be Password", "-LogonType", "S4U")
        self.assert_refused("TaskPath is pinned to \\XB\\", "-TaskPath", "\\")

    def test_the_live_book_is_installed_in_dry_run_only(self):
        live = {"book": "AED_XBOUNDARIES", "live_ok": True}
        self.write_settings(**live, dry_run=False)
        self.assert_refused("The live book with dry_run false is refused")
        self.write_settings(**live, dry_run=True)
        code, out = self.install()
        self.assertEqual(code, 0, out)
        self.assertIn("Book AED_XBOUNDARIES; dry_run true;", out)

    def test_settings_and_python_are_checked_first(self):
        (self.tmp / "queue" / "rows").rmdir()
        self.assert_refused("refused by check-config")
        self.assert_refused("PythonExe must be the full path", python="python.exe")

    def test_a_task_that_is_there_is_never_replaced(self):
        # The guard's own lines, run with a task found: nothing of Task Scheduler is called or stood in for.
        source = INSTALLER.read_text(encoding="utf-8")
        lookup = source.index("$existing = Get-ScheduledTask -TaskName $TaskName")
        guard = source[source.index("\n", lookup):source.index("# Password logon", lookup)]
        self.assertLess(source.index("# Password logon"), source.index("Register-ScheduledTask -TaskName"))
        for found, ends in (("'a task'", False), ("$null", True)):
            proc = subprocess.run([powershell(), "-NoProfile", "-NonInteractive", "-Command", f"$ErrorActionPreference = 'Stop'; $TaskPath = '\\XB\\'; $existing = {found}\n{guard}\n'went on'"],
                                  capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual("went on" in proc.stdout, ends, proc.stderr)
            self.assertEqual("already exists" in proc.stderr, not ends)

    def test_registering_from_a_folder_that_is_no_pinned_clone_is_refused(self):
        # This checkout is never a pinned clone, so the run ends at that check, before Task Scheduler is asked anything.
        code, out = self.install("-Register")
        self.assertNotEqual(code, 0)
        self.assertIn("pinned clone", out)
        source = INSTALLER.read_text(encoding="utf-8")
        self.assertLess(source.index("Assert-XbPinnedClone $pinProblem"), source.index("Get-ScheduledTask -TaskName"))


if __name__ == "__main__":
    unittest.main()
