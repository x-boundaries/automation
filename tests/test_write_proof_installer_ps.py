"""#268 write-proof task installer under Windows PowerShell 5.1.

Dry-run behaviour only (the default: no -Register). Nothing is registered: Register-ScheduledTask is
never reached and never stood in for (PS 5.1 module-shadow pitfall). The one stand-in is a read: the
"already exists" test answers Get-ScheduledTask, the first ScheduledTasks command the installer calls, so
no module has loaded to replace it; if one did, the real read finds no such task and the test fails loudly.
Fake data only.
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

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install_write_proof_task.ps1"
WRITER = ROOT / "directlocal" / "xb_write_proof_status.py"
NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
TEST_TASK = "XB-WriteProof-installer-test-never-registered"


@unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell 5.1 is not installed")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-write-proof-installer-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.state_root = self.temp / "core_state"
        self.state_root.mkdir()
        self.core = self.temp / "member_benefits.json"
        self.core.write_text(json.dumps({"state_root": str(self.state_root), "autocount_book": "AED_TESTINGAPI",
                                         "benefits_write_enabled": False}), encoding="utf-8")
        self.status_dir = self.temp / "drive" / "write_proof"
        self.status_dir.mkdir(parents=True)
        self.settings = self.temp / "write_proof_status.json"
        self.write_settings()

    def write_settings(self, status_dir: Path | None = None) -> None:
        value = json.loads((ROOT / "config" / "write_proof_status.example.json").read_text(encoding="utf-8"))
        value["status_dir"] = str(status_dir or self.status_dir)
        value["tool_configs"] = {"member_core": str(self.core), "member_tags": None, "member_removals": None,
                                 "xt_till": None}
        self.settings.write_text(json.dumps(value), encoding="utf-8")

    def run_installer(self, *extra: str, task_name: str = TEST_TASK, settings: str | None = None,
                      python: str | None = None):
        command = [shutil.which("powershell"), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                   "-File", str(INSTALLER), "-UserId", "EXAMPLE-PC\\example-user",
                   "-SettingsPath", settings or str(self.settings), "-PythonExe", python or sys.executable,
                   "-TaskName", task_name, *extra]
        proc = subprocess.run(command, capture_output=True, timeout=180, check=False)
        return proc.returncode, proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")

    @staticmethod
    def task_xml(output: str) -> ElementTree.Element:
        text = output.split("Task XML:", 1)[1].split("Nothing was registered.", 1)[0].strip()
        return ElementTree.fromstring(text.replace('encoding="UTF-16"', ""))

    def test_default_is_an_hourly_dry_run_at_25(self):
        code, out = self.run_installer()
        self.assertEqual(code, 0, out)
        self.assertIn("Dry run (the default): would register \\XB\\" + TEST_TASK, out)
        self.assertIn("Tool configs: member_core ok, member_tags not_configured, member_removals not_configured, "
                      "xt_till not_configured. Status folder ok.", out)
        self.assertIn("Nothing was registered.", out)
        task = self.task_xml(out)
        trigger = task.find(f"{NS}Triggers/{NS}TimeTrigger")
        self.assertEqual(trigger.findtext(f"{NS}Repetition/{NS}Interval"), "PT1H")
        self.assertTrue(trigger.findtext(f"{NS}StartBoundary").endswith("T00:25:00"))
        settings = task.find(f"{NS}Settings")
        self.assertEqual((settings.findtext(f"{NS}MultipleInstancesPolicy"), settings.findtext(f"{NS}ExecutionTimeLimit"),
                          settings.findtext(f"{NS}Enabled")), ("IgnoreNew", "PT5M", "true"))
        principal = task.find(f"{NS}Principals/{NS}Principal")
        self.assertEqual((principal.findtext(f"{NS}LogonType"), principal.findtext(f"{NS}RunLevel")),
                         ("Password", "LeastPrivilege"))
        arguments = task.findtext(f"{NS}Actions/{NS}Exec/{NS}Arguments")
        match = re.fullmatch(r'"([^"]+)" run --config "([^"]+)"', arguments)
        self.assertIsNotNone(match, arguments)
        # Compared by file identity: PS 5.1 may print a temp path in its 8.3 short form (CI runners: RUNNER~1).
        self.assertTrue(os.path.samefile(match.group(1), WRITER))
        self.assertTrue(os.path.samefile(match.group(2), self.settings))
        self.assertEqual(task.findtext(f"{NS}Actions/{NS}Exec/{NS}Command"), sys.executable)
        # The dry run wrote nothing: no proof file, and the tool's state root is still empty.
        self.assertEqual((list(self.status_dir.iterdir()), list(self.state_root.iterdir())), ([], []))
        source = INSTALLER.read_text(encoding="utf-8")
        dry = source.index("if (-not $Register) {")
        self.assertLess(dry, source.index("$credential = Get-Credential"))
        self.assertLess(dry, source.index("Register-ScheduledTask -TaskName"))
        self.assertEqual(source.count("Register-ScheduledTask -TaskName"), 1)

    def run_with_existing_task(self, existing: str, task_name: str):
        """The installer run from a wrapper whose Get-ScheduledTask stand-in reports one task, ``existing``
        in \\XB\\, as already there (a read only: nothing is registered or changed)."""

        def quoted(value: str) -> str:
            return "'" + value.replace("'", "''") + "'"

        wrapper = self.temp / "existing_task_wrapper.ps1"
        wrapper.write_text("\n".join([
            "function Get-ScheduledTask {",
            "    [CmdletBinding()] param([string]$TaskName, [string]$TaskPath)",
            "    if ($TaskName -ceq " + quoted(existing) + " -and $TaskPath -ceq '\\XB\\') {",
            "        return [pscustomobject]@{ TaskName = $TaskName; TaskPath = $TaskPath }",
            "    }",
            "    return $null",
            "}",
            "& " + quoted(str(INSTALLER)) + " -UserId 'EXAMPLE-PC\\example-user' -SettingsPath " + quoted(str(self.settings))
            + " -PythonExe " + quoted(sys.executable) + " -TaskName " + quoted(task_name),
            "exit $LASTEXITCODE",
        ]), encoding="utf-8")
        command = [shutil.which("powershell"), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                   "-File", str(wrapper)]
        proc = subprocess.run(command, capture_output=True, timeout=180, check=False)
        return proc.returncode, proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")

    def test_an_existing_task_is_never_replaced(self):
        # #268 row 18 (PR 536 G2 L5): a task of that name already in \XB\ stops the installer before any
        # task XML or credential prompt, in a dry run too. Another name goes on to the dry run, so the refusal
        # comes from the found task, not from the wrapper.
        code, out = self.run_with_existing_task(TEST_TASK, TEST_TASK)
        self.assertNotEqual(code, 0, out)
        self.assertIn("Refusing: a scheduled task with this name already exists in \\XB\\. It is never replaced by this "
                      "installer.", out)
        self.assertNotIn("Task XML:", out)
        self.assertNotIn("Dry run", out)
        code, out = self.run_with_existing_task(TEST_TASK + "-other", TEST_TASK)
        self.assertEqual(code, 0, out)
        self.assertIn("Nothing was registered.", out)
        self.assertEqual(list(self.status_dir.iterdir()), [])

    def test_disabled_and_offset(self):
        code, out = self.run_installer("-Disabled", "-OffsetMinutes", "33")
        self.assertEqual(code, 0, out)
        task = self.task_xml(out)
        self.assertEqual(task.findtext(f"{NS}Settings/{NS}Enabled"), "false")
        self.assertTrue(task.findtext(f"{NS}Triggers/{NS}TimeTrigger/{NS}StartBoundary").endswith("T00:33:00"))

    def test_status_folder_refused_by_check_config(self):
        for folder in (self.temp / "missing", self.state_root, self.state_root / "health"):
            if folder.name == "health":
                folder.mkdir()
            with self.subTest(folder=folder.name):
                self.write_settings(folder)
                code, out = self.run_installer()
                self.assertNotEqual(code, 0)
                self.assertIn("The settings are refused by check-config", out)
                self.assertNotIn("Task XML:", out)

    def test_refusals(self):
        cases = [
            (("-LogonType", "S4U"), "LogonType must be Password"),
            (("-TaskPath", "\\xb\\"), "TaskPath is pinned"),
            (("-OffsetMinutes", "19"), "OffsetMinutes must be"),
            (("-OffsetMinutes", "36"), "OffsetMinutes must be"),
            ({"settings": str(self.temp / "missing.json")}, "Settings file not found"),
            ({"python": "python"}, "PythonExe must be the full path"),
        ]
        for extra, message in cases:
            with self.subTest(extra=extra):
                code, out = self.run_installer(**extra) if isinstance(extra, dict) else self.run_installer(*extra)
                self.assertNotEqual(code, 0)
                self.assertIn(message, out)
                self.assertNotIn("Task XML:", out)
        for name in ("XB-MemberSync", "XB-MemberBenefits", "XB-MemberTags", "XB-MemberRemovals", "XB-XtTillStatus"):
            with self.subTest(name=name):
                code, out = self.run_installer(task_name=name)
                self.assertNotEqual(code, 0)
                self.assertIn("may not be a write tool's own task name", out)


if __name__ == "__main__":
    unittest.main()
