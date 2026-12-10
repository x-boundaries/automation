"""#355 slice S1: the XT till status installer under Windows PowerShell 5.1.

Dry-run behaviour only (the default and -DryRun: no -Register). Nothing is
registered; Register-ScheduledTask is never reached and no stand-in is used
(PS 5.1 ScheduledTasks module-shadow pitfall). Fake data only.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install_xt_till_status_task.ps1"
TASK_NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"


@unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell 5.1 is not installed")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-xt-installer-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.config = self.temp / "xt_till_status.json"
        self.write_config(False)

    def write_config(self, write_enabled: bool, **switches) -> None:
        value = json.loads((ROOT / "config" / "xt_till_status.example.json").read_text(encoding="utf-8"))
        value["shopify_write_enabled"] = write_enabled
        value.update(switches)
        self.config.write_text(json.dumps(value), encoding="utf-8")

    def run_installer(self, *extra: str, task_name: str = "XB-XtTillStatus-installer-test-never-registered"):
        command = [shutil.which("powershell"), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(INSTALLER),
                   "-UserId", "EXAMPLE-PC\\example-user", "-ConfigPath", str(self.config), "-PythonExe", sys.executable, "-TaskName", task_name, *extra]
        proc = subprocess.run(command, capture_output=True, timeout=180, check=False)
        return proc.returncode, proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")

    @staticmethod
    def task_xml(output: str):
        import xml.etree.ElementTree as ElementTree

        text = output.split("Task XML:", 1)[1].split("Nothing was registered.", 1)[0].strip()
        return ElementTree.fromstring(text.replace('encoding="UTF-16"', ""))

    def test_dry_run_is_observe_hourly_in_shop_hours(self):
        for extra in ((), ("-DryRun",)):
            code, out = self.run_installer(*extra)
            self.assertEqual(code, 0, out)
            self.assertIn("Nothing was registered.", out)
        ns = TASK_NS
        task = self.task_xml(out)
        trigger = task.find(f"{ns}Triggers/{ns}CalendarTrigger")
        self.assertEqual((trigger.findtext(f"{ns}Repetition/{ns}Interval"), trigger.findtext(f"{ns}Repetition/{ns}Duration")), ("PT1H", "PT12H5M"))
        self.assertTrue(trigger.findtext(f"{ns}StartBoundary").endswith("T10:20:00"))
        self.assertEqual(trigger.findtext(f"{ns}ScheduleByDay/{ns}DaysInterval"), "1")
        settings = task.find(f"{ns}Settings")
        self.assertEqual((settings.findtext(f"{ns}MultipleInstancesPolicy"), settings.findtext(f"{ns}ExecutionTimeLimit"), settings.findtext(f"{ns}Enabled")),
                         ("IgnoreNew", "PT15M", "true"))
        principal = task.find(f"{ns}Principals/{ns}Principal")
        self.assertEqual((principal.findtext(f"{ns}LogonType"), principal.findtext(f"{ns}RunLevel")), ("Password", "LeastPrivilege"))
        self.assertRegex(task.findtext(f"{ns}Actions/{ns}Exec/{ns}Arguments"), r'^"[^"]+\\directlocal\\xb_xt_till_status\.py" observe --config "[^"]+\\xt_till_status\.json"$')
        source = INSTALLER.read_text(encoding="utf-8")
        dry = source.index("if (-not $Register) {")
        self.assertLess(source.index("Get-ScheduledTask -TaskName $TaskName"), dry)
        self.assertLess(dry, source.index("$credential = Get-Credential"))
        self.assertLess(dry, source.index("Register-ScheduledTask -TaskName"))
        self.assertEqual(source.count("Register-ScheduledTask -TaskName"), 1)
        code, out = self.run_installer("-Disabled")
        self.assertEqual(self.task_xml(out).findtext(f"{ns}Settings/{ns}Enabled"), "false")

    def test_apply_needs_a_write_switch(self):
        """S1 code limits, the S2 tag switch or (since the member tools' slice S3) the AutoCount switch;
        a config check-config refuses (creates without the AutoCount switch) is refused here too."""
        code, out = self.run_installer("-Mode", "apply")
        self.assertNotEqual(code, 0)
        self.assertIn("Mode apply needs a write switch true", out)
        for switches in ({"write_enabled": True}, {"write_enabled": False, "tag_write_enabled": True},
                         {"write_enabled": False, "ac2_write_enabled": True}):
            with self.subTest(switches=switches):
                self.write_config(**switches)
                code, out = self.run_installer("-Mode", "apply")
                self.assertEqual(code, 0, out)
                self.assertRegex(self.task_xml(out).findtext(f"{TASK_NS}Actions/{TASK_NS}Exec/{TASK_NS}Arguments"), r'" apply --config "')
        self.write_config(False, create_enabled=True)
        code, out = self.run_installer("-Mode", "apply")
        self.assertNotEqual(code, 0)
        self.assertIn("refused by check-config", out)

    def test_refusals(self):
        cases = [
            (("-LogonType", "S4U"), "LogonType must be Password"),
            (("-Mode", "Apply"), "Mode must be observe or apply"),
            (("-Mode", "undo-shopify"), "Mode must be observe or apply"),
            (("-TaskPath", "\\xb\\"), "TaskPath is pinned"),
            (("-DryRun", "-Register"), "not both"),
        ]
        for extra, message in cases:
            with self.subTest(extra=extra):
                code, out = self.run_installer(*extra)
                self.assertNotEqual(code, 0)
                self.assertIn(message, out)
                self.assertNotIn("Task XML:", out)
        for name in ("XB-MemberSync", "XB-MemberTags", "XB-TypeMove-L5", "XB-MemberBenefits"):
            with self.subTest(name=name):
                code, out = self.run_installer(task_name=name)
                self.assertNotEqual(code, 0)
                self.assertIn("may not be a member tool's task name", out)

    def test_a_refused_config_is_refused(self):
        self.config.write_text(json.dumps({"schema": "xb.directlocal.member_tags.config.v1"}), encoding="utf-8")
        code, out = self.run_installer()
        self.assertNotEqual(code, 0)
        self.assertIn("refused by check-config", out)
        self.assertNotIn("Task XML:", out)


if __name__ == "__main__":
    unittest.main()
