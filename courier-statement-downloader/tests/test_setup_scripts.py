"""The two owner scripts: the sign-in folder set-up and the daily task installer.

The installer runs only with -DryRun (nothing is registered). The set-up script
runs for real only with -ProfileOnly on a temporary folder, which proves the
access list it writes is one the downloader accepts. Nothing here opens a browser.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from courier_statement_downloader.profile import SessionProfile, windows_powershell_environment
from tests.test_config import filled_example

REPO = Path(__file__).resolve().parents[2]
SETUP = REPO / "scripts" / "setup_courier_session.ps1"
INSTALLER = REPO / "scripts" / "install_courier_statement_task.ps1"


def strip_ps_comments(text: str) -> str:
    code = re.sub(r"<#.*?#>", "", text, flags=re.S)
    return "\n".join(line for line in code.splitlines() if not line.lstrip().startswith("#"))


class ScriptTextTests(unittest.TestCase):
    def test_installer_registers_a_disabled_password_task_from_a_pinned_clone(self) -> None:
        text = INSTALLER.read_text(encoding="utf-8")
        INSTALLER.read_bytes().decode("ascii")
        code = strip_ps_comments(text)
        self.assertIn("separate owner OK", text)
        self.assertRegex(text, r'\[string\]\$TaskName = "Courier Statements"\s*,')
        self.assertIn('--config `"$ConfigPath`" run"', code)
        self.assertIn("-Disable", code)
        self.assertIn("Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath", code)
        self.assertIn("-MultipleInstances IgnoreNew", code)
        self.assertIn("-Password $credential.GetNetworkCredential().Password", code)
        self.assertNotIn("S4U", code)
        for absent in ("Enable-ScheduledTask -TaskName", "Start-ScheduledTask", "-Force", " show"):
            self.assertNotIn(absent, code, absent)
        dry = code.index("if ($DryRun)")
        for later in ("Register-ScheduledTask", "Get-Credential", "Assert-XbPinnedClone"):
            self.assertGreater(code.index(later), dry, later)

    def test_setup_changes_nothing_before_its_apply_switch(self) -> None:
        text = SETUP.read_text(encoding="utf-8")
        SETUP.read_bytes().decode("ascii")
        code = strip_ps_comments(text)
        self.assertIn("separate owner OK", text)
        gate = code.index("if (-not $Apply)")
        for later in ("New-Item -ItemType Directory", "Set-CourierProfileAcl -Path", "CreateShortcut(",
                      "Assert-XbPinnedClone $pinProblem"):
            self.assertGreater(code.index(later), gate, later)
        self.assertIn('{ "sign-in --no-run" } else { "sign-in" }', code)  # the shortcut opens the console
        self.assertIn('--config `"$ConfigPath`" $signInArgs"', code)
        self.assertIn("SetAccessRuleProtection($true, $false)", code)
        self.assertNotIn("Get-ChildItem", code)   # never lists the folder's contents
        for name in re.findall(r"^function ([\w-]+)", code, flags=re.M):
            self.assertRegex(name, r"\A[A-Z][a-z]+-[A-Za-z]+\Z", name)

    def test_both_parse_in_powershell(self) -> None:
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            self.skipTest("PowerShell is not available")
        for script in (SETUP, INSTALLER):
            command = ("$errs = $null; [System.Management.Automation.Language.Parser]::ParseFile('%s', [ref]$null,"
                       " [ref]$errs) | Out-Null; if (@($errs).Count -gt 0) { $errs | ForEach-Object"
                       " { Write-Output $_.Message }; exit 1 }") % str(script).replace("'", "''")
            done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", command],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


@unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell"), "Windows PowerShell 5.1 only")
class ScriptRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.profile = self.tmp / "session" / "profile"
        raw = filled_example()
        raw["session"]["profile_dir"] = str(self.profile)
        raw["paths"] = {"state_dir": str(self.tmp / "state"), "staging_dir": str(self.tmp / "staging")}
        self.config = self.tmp / "courier.local.json"
        self.config.write_text(json.dumps(raw), encoding="utf-8")

    def powershell(self, script: Path, *args: str) -> tuple[int, str]:
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", str(script), "-ConfigPath", str(self.config), "-PythonExe", sys.executable,
                               *args], capture_output=True, text=True, timeout=180, cwd=str(self.tmp),
                              env=windows_powershell_environment())  # as the owner starts it, not via pwsh 7
        return done.returncode, done.stdout + done.stderr

    def test_installer_dry_run_registers_nothing(self) -> None:
        code, out = self.powershell(INSTALLER, "-UserId", "EXAMPLE-PC\\example-user",
                                    "-TaskName", "XB courier installer test (never registered)", "-DryRun")
        self.assertEqual(code, 0, out)
        self.assertIn("Dry run: would register \\XB\\XB courier installer test (never registered) (disabled)", out)
        self.assertIn("Runs daily at 09:30, IgnoreNew, 30 minute limit, RunLevel Limited, LogonType Password.", out)
        self.assertIn("not a pinned clone", out)
        self.assertIn("Nothing was registered.", out)

    def test_installer_refuses_a_bad_time_or_config(self) -> None:
        code, out = self.powershell(INSTALLER, "-UserId", "EXAMPLE-PC\\example-user", "-RunTime", "9:30", "-DryRun")
        self.assertNotEqual(code, 0, out)
        self.assertIn("RunTime must be HH:MM", out)
        self.config.write_text("{}", encoding="utf-8")
        code, out = self.powershell(INSTALLER, "-UserId", "EXAMPLE-PC\\example-user", "-DryRun")
        self.assertNotEqual(code, 0, out)
        self.assertIn("The local config is not valid", out)
        self.assertNotIn("Dry run:", out)

    def test_setup_dry_run_changes_nothing(self) -> None:
        shortcuts = self.tmp / "desktop"
        shortcuts.mkdir()
        code, out = self.powershell(SETUP, "-ShortcutFolder", str(shortcuts))
        self.assertEqual(code, 0, out)
        self.assertIn("Sign-in folder: create it, then make it private", out)
        self.assertIn("Sign in to the courier.lnk (opens the sign-in console: sign-in).", out)
        self.assertIn("Nothing was changed.", out)
        self.assertFalse(self.profile.exists())
        self.assertEqual(list(shortcuts.iterdir()), [])
        code, out = self.powershell(SETUP, "-ShortcutFolder", str(shortcuts), "-NoCheckRun")
        self.assertIn("(opens the sign-in console: sign-in --no-run).", out)

    def test_acl_reader_works_when_started_from_powershell_7(self) -> None:
        # pwsh 7 hands its module path to a child powershell.exe; a PS7-only copy of the module that
        # holds Get-Acl must not make the downloader read a plain folder as "unreadable".
        from unittest import mock

        modules = self.tmp / "ps7-modules"
        manifest = modules / "Microsoft.PowerShell.Security" / "7.0.0.0"
        manifest.mkdir(parents=True)
        (manifest / "Microsoft.PowerShell.Security.psd1").write_text(
            "@{ ModuleVersion = '7.0.0.0'; PowerShellVersion = '7.0'; CompatiblePSEditions = @('Core');"
            " CmdletsToExport = @('Get-Acl', 'Set-Acl') }", encoding="ascii")
        self.profile.mkdir(parents=True)
        with mock.patch.dict(os.environ, {"PSModulePath": f"{modules};{os.environ.get('PSModulePath', '')}"}):
            self.assertEqual(SessionProfile(self.profile).acl_problem(), "inherited")

    def test_setup_apply_makes_a_folder_the_downloader_accepts(self) -> None:
        self.profile.mkdir(parents=True)
        self.assertEqual(SessionProfile(self.profile).acl_problem(), "inherited")  # a plain temp folder
        code, out = self.powershell(SETUP, "-ProfileOnly")
        self.assertIn("make it private (now: inherited)", out)
        self.assertEqual(SessionProfile(self.profile).acl_problem(), "inherited")  # dry run left it alone
        code, out = self.powershell(SETUP, "-ProfileOnly", "-Apply")
        self.assertEqual(code, 0, out)
        self.assertIn("Sign-in folder is private", out)
        self.assertIsNone(SessionProfile(self.profile).acl_problem())
        # a second run finds it private and leaves it so
        code, out = self.powershell(SETUP, "-ProfileOnly")
        self.assertIn("Sign-in folder: already private", out)

    def test_setup_apply_with_a_shortcut_needs_a_pinned_clone(self) -> None:
        shortcuts = self.tmp / "desktop"
        shortcuts.mkdir()
        code, out = self.powershell(SETUP, "-ShortcutFolder", str(shortcuts), "-Apply")
        self.assertNotEqual(code, 0, out)
        self.assertIn("pinned clone", out)
        self.assertFalse(self.profile.exists())
        self.assertEqual(list(shortcuts.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
