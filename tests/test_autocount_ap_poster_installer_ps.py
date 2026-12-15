"""AutoCount AP poster task installer (#117 AUTOPOST S2) under Windows PowerShell 5.1.

Dry-run behaviour only (the default: no -Register). Nothing is registered: the dry run reads nothing from
Task Scheduler, Register-ScheduledTask is never reached and no stand-in is used (PS 5.1 module-shadow
pitfall). Fake data only.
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
INSTALLER = ROOT / "scripts" / "install_autocount_ap_poster_task.ps1"
POSTER = ROOT / "autocount-ap-poster" / "xb_ap_poster.py"
NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
TEST_TASK = "XB-APPoster-InstallerTest"


def powershell() -> str | None:
    found = shutil.which("powershell")
    # CI sets XB_AP_BRIDGE_TESTS_REQUIRED so a runner without Windows PowerShell fails instead of skipping.
    if not found and os.environ.get("XB_AP_BRIDGE_TESTS_REQUIRED") == "1":
        raise RuntimeError("Windows PowerShell 5.1 is required for the installer tests")
    return found


@unittest.skipUnless(powershell(), "Windows PowerShell 5.1 is not installed")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-ap-installer-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.queue = self.temp / "queue"
        for sub in ("approved", "undo", "results"):
            (self.queue / sub).mkdir(parents=True)
        self.state = self.temp / "state"
        self.status_dir = self.temp / "drive" / "ap_poster_status"
        self.status_dir.mkdir(parents=True)
        self.settings = self.temp / "ap_poster.json"
        self.write_settings()

    def write_settings(self, **over) -> None:
        value = json.loads((ROOT / "autocount-ap-poster" / "settings.example.json").read_text(encoding="utf-8"))
        value["queue_root"] = str(self.queue)
        value["state_root"] = str(self.state)
        value["ac2"]["assembly_pins"] = {name: "a" * 64 for name in ("AutoCount.dll", "AutoCount.Invoicing.dll", "AutoCount.Purchase.dll")}
        value.update(over)
        self.settings.write_text(json.dumps(value), encoding="utf-8")

    def run_installer(self, *extra: str, status_dir: str | None = None, task_name: str = TEST_TASK, python: str | None = None):
        command = [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(INSTALLER),
                   "-UserId", "EXAMPLE-PC\\example-user", "-SettingsPath", str(self.settings), "-PythonExe", python or sys.executable,
                   "-StatusDir", str(self.status_dir) if status_dir is None else status_dir, "-TaskName", task_name, *extra]
        proc = subprocess.run(command, capture_output=True, timeout=180, check=False)
        return proc.returncode, proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")

    @staticmethod
    def task_xml(output: str) -> ElementTree.Element:
        text = output.split("Task XML:", 1)[1].split("Nothing was registered.", 1)[0].strip()
        return ElementTree.fromstring(text.replace('encoding="UTF-16"', ""))

    def action_paths(self, arguments: str) -> tuple[str, str, str]:
        """The poster, settings and status folder of the action. Compared by file identity: PS 5.1 may print a
        temp path in its 8.3 short form (CI runners: RUNNER~1)."""
        match = re.fullmatch(r'"([^"]+)" run --settings "([^"]+)" --status-dir "([^"]+)"', arguments)
        self.assertIsNotNone(match, arguments)
        return match.group(1), match.group(2), match.group(3)

    def test_default_is_a_dry_run_every_15_minutes_from_0005(self):
        code, out = self.run_installer()
        self.assertEqual(code, 0, out)
        self.assertIn("Dry run (the default): would register \\XB\\" + TEST_TASK, out)
        self.assertIn("Book AED_TESTINGAPI; dry_run true; every 15 minutes from 00:05, no end", out)
        self.assertIn("Status file: last_run_status.json in the status folder", out)
        self.assertIn("Nothing was registered.", out)
        task = self.task_xml(out)
        self.assertEqual(task.findtext(f"{NS}RegistrationInfo/{NS}URI"), "\\XB\\" + TEST_TASK)
        triggers = list(task.find(f"{NS}Triggers"))
        self.assertEqual([t.tag for t in triggers], [f"{NS}TimeTrigger"], "one trigger only: no daily trigger, no double start")
        trigger = triggers[0]
        self.assertRegex(trigger.findtext(f"{NS}StartBoundary"), r"\A\d{4}-\d{2}-\d{2}T00:05:00\Z")
        self.assertEqual((trigger.findtext(f"{NS}Repetition/{NS}Interval"), trigger.findtext(f"{NS}Repetition/{NS}StopAtDurationEnd")),
                         ("PT15M", "false"))
        self.assertIsNone(trigger.find(f"{NS}Repetition/{NS}Duration"), "repeats with no end")
        settings = task.find(f"{NS}Settings")
        self.assertEqual((settings.findtext(f"{NS}MultipleInstancesPolicy"), settings.findtext(f"{NS}ExecutionTimeLimit"),
                          settings.findtext(f"{NS}Enabled")), ("IgnoreNew", "PT10M", "true"))
        principal = task.find(f"{NS}Principals/{NS}Principal")
        self.assertEqual((principal.findtext(f"{NS}UserId"), principal.findtext(f"{NS}LogonType"), principal.findtext(f"{NS}RunLevel")),
                         ("EXAMPLE-PC\\example-user", "Password", "LeastPrivilege"))
        actions = list(task.find(f"{NS}Actions"))
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].findtext(f"{NS}Command"), sys.executable)
        poster, settings_path, status_dir = self.action_paths(actions[0].findtext(f"{NS}Arguments"))
        self.assertTrue(os.path.samefile(poster, POSTER))
        self.assertTrue(os.path.samefile(settings_path, self.settings))
        self.assertTrue(os.path.samefile(status_dir, self.status_dir))
        self.assertTrue(os.path.samefile(actions[0].findtext(f"{NS}WorkingDirectory"), ROOT))

    def test_the_dry_run_never_touches_task_scheduler(self):
        """Run in one session, then ask whether the ScheduledTasks module was loaded: a dry run that read or
        wrote Task Scheduler would have loaded it."""
        wrapper = self.temp / "probe.ps1"
        wrapper.write_text(
            "param([string]$Installer, [string]$SettingsPath, [string]$PythonExe, [string]$StatusDir)\n"
            "& $Installer -UserId 'EXAMPLE-PC\\example-user' -SettingsPath $SettingsPath -PythonExe $PythonExe -StatusDir $StatusDir"
            f" -TaskName '{TEST_TASK}' | Out-Null\n"
            "Write-Output \"installer_exit=$LASTEXITCODE\"\n"
            "if (Get-Module ScheduledTasks) { Write-Output 'scheduledtasks=loaded' } else { Write-Output 'scheduledtasks=not_loaded' }\n",
            encoding="utf-8")
        proc = subprocess.run([powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(wrapper),
                               "-Installer", str(INSTALLER), "-SettingsPath", str(self.settings), "-PythonExe", sys.executable,
                               "-StatusDir", str(self.status_dir)], capture_output=True, timeout=180, check=False)
        out = proc.stdout.decode("utf-8", "replace")
        self.assertIn("installer_exit=0", out, out + proc.stderr.decode("utf-8", "replace"))
        self.assertIn("scheduledtasks=not_loaded", out)
        # and every Task Scheduler call sits after the dry run's exit
        source = INSTALLER.read_text(encoding="utf-8")
        dry = source.index("if (-not $Register) {")
        for call in ("Get-ScheduledTask -TaskName", "$credential = Get-Credential", "Register-ScheduledTask -TaskName"):
            self.assertLess(dry, source.index(call), call)
        self.assertEqual(source.count("Register-ScheduledTask"), 1)
        self.assertEqual(source.count("Get-ScheduledTask"), 1)

    def test_offset_minutes(self):
        for offset, start in (("1", "00:01:00"), ("7", "00:07:00"), ("14", "00:14:00")):
            with self.subTest(offset=offset):
                code, out = self.run_installer("-OffsetMinutes", offset)
                self.assertEqual(code, 0, out)
                self.assertTrue(self.task_xml(out).findtext(f"{NS}Triggers/{NS}TimeTrigger/{NS}StartBoundary").endswith("T" + start))
        for offset in ("0", "11", "15", "-5", "60"):
            with self.subTest(offset=offset):
                code, out = self.run_installer("-OffsetMinutes", offset)
                self.assertNotEqual(code, 0)
                self.assertIn("OffsetMinutes must be from 1 to 14 and not 11", out)
                self.assertNotIn("Task XML:", out)

    def test_task_name_logon_and_folder_are_pinned(self):
        code, out = self.run_installer(task_name="XB-APPoster-Test")
        self.assertEqual(code, 0, out)
        for name in ("XB-MemberSync", "XB-MemberTags", "Other", "XB-APPosterX", "XB-APPoster-te st", "xb-apposter", "XB-APPoster-"):
            with self.subTest(name=name):
                code, out = self.run_installer(task_name=name)
                self.assertNotEqual(code, 0)
                self.assertIn("TaskName must be XB-APPoster", out)
        code, out = self.run_installer("-LogonType", "S4U")
        self.assertNotEqual(code, 0)
        self.assertIn("LogonType must be Password", out)
        for path in ("\\", "\\xb\\", "\\XB\\Other\\"):
            with self.subTest(path=path):
                code, out = self.run_installer("-TaskPath", path)
                self.assertNotEqual(code, 0)
                self.assertIn("TaskPath is pinned to \\XB\\", out)

    def test_the_live_book_is_installed_in_dry_run_only(self):
        self.write_settings(book="AED_XBOUNDARIES", live_ok=True, dry_run=False)
        code, out = self.run_installer()
        self.assertNotEqual(code, 0)
        self.assertIn("The live book with dry_run false is refused", out)
        self.assertNotIn("Task XML:", out)
        self.write_settings(book="AED_XBOUNDARIES", live_ok=True, dry_run=True)
        code, out = self.run_installer()
        self.assertEqual(code, 0, out)
        self.assertIn("Book AED_XBOUNDARIES; dry_run true;", out)
        # the test book may be installed posting (agent UAT of the night retry)
        self.write_settings(dry_run=False)
        code, out = self.run_installer()
        self.assertEqual(code, 0, out)
        self.assertIn("Book AED_TESTINGAPI; dry_run false;", out)

    def test_settings_and_python_are_checked_first(self):
        shutil.rmtree(self.queue / "undo")
        code, out = self.run_installer()
        self.assertNotEqual(code, 0)
        self.assertIn("refused by check-config", out)
        (self.queue / "undo").mkdir()
        self.settings.write_text(json.dumps({"schema": "xb.ap_poster.settings.v1"}), encoding="utf-8")
        code, out = self.run_installer()
        self.assertNotEqual(code, 0)
        self.assertIn("refused by check-config", out)
        self.write_settings()
        code, out = self.run_installer(python="python.exe")
        self.assertNotEqual(code, 0)
        self.assertIn("PythonExe must be the full path", out)

    def test_status_folder_is_passed_to_the_poster(self):
        """The trailing \\ of a folder never reaches the task argument (it would escape the closing quote), and
        a folder path with spaces stays one argument."""
        spaced = self.temp / "My Drive" / "ap poster status"
        spaced.mkdir(parents=True)
        for given, expected in ((str(self.status_dir) + "\\", self.status_dir), (str(spaced), spaced), (str(spaced) + "\\", spaced)):
            with self.subTest(given=given):
                code, out = self.run_installer(status_dir=given)
                self.assertEqual(code, 0, out)
                arguments = self.task_xml(out).findtext(f"{NS}Actions/{NS}Exec/{NS}Arguments")
                self.assertNotIn('\\"', arguments)
                status_dir = self.action_paths(arguments)[2]
                self.assertTrue(os.path.samefile(status_dir, expected), arguments)

    def test_status_folder_refusals(self):
        self.state.mkdir()
        inside_state = self.state / "health"
        inside_state.mkdir()
        drive_root = str(Path(sys.executable).anchor)
        cases = [
            (str(self.temp / "missing"), "StatusDir must be the full path to an existing folder"),
            ("relative-status-folder", "StatusDir must be the full path to an existing folder"),
            (str(self.settings), "StatusDir must be the full path to an existing folder"),
            (drive_root, "StatusDir may not be a drive root"),
            (str(self.state), "may not be the poster's state_root or a folder inside it"),
            (str(inside_state), "may not be the poster's state_root or a folder inside it"),
            (str(inside_state).upper(), "may not be the poster's state_root or a folder inside it"),
            (str(self.queue), "may not be the poster's queue_root or a folder inside it"),
            (str(self.queue / "results") + "\\", "may not be the poster's queue_root or a folder inside it"),
            # What powershell -File passes for -StatusDir "C:\folder\" (the \" became a literal quote).
            (str(self.status_dir) + '"', "StatusDir has a character a folder path cannot have"),
        ]
        for given, message in cases:
            with self.subTest(given=given):
                code, out = self.run_installer(status_dir=given)
                self.assertNotEqual(code, 0)
                self.assertIn(message, out)
                self.assertNotIn("Task XML:", out)


if __name__ == "__main__":
    unittest.main()
