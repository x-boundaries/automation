"""#325 row 3: the -StatusDir option of the member sync, member core, member tags and XT till status
installers, under Windows PowerShell 5.1, dry runs only (the default: no -Register). Nothing is
registered; Register-ScheduledTask is never reached and no stand-in is used (PS 5.1 module-shadow
pitfall). Fake account, temp folders and the example configs (test books) only.

With -StatusDir the task action runs directlocal/xb_task_run_status.py <job> with the same config
(and mode), so the daily health check sees a did-it-run file; a status folder inside a state root
of the config, a drive root or a missing folder is refused; without -StatusDir the action is the
tool itself, as before, and the dry run says the health check cannot see it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))

import xb_member_sync as sync  # noqa: E402
import xb_task_run_status as task_run  # noqa: E402

TASK_NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
TEST_BOOK = "AED_TESTINGAPI"


def member_sync_config(state_root: str) -> dict:
    return {
        "schema": sync.CONFIG_SCHEMA, "state_root": state_root, "autocount_book": TEST_BOOK,
        "shopify": {"store_gid": "gid://shopify/Shop/900000001", "shop_domain": "xb-sync-test.synthetic.invalid", "api_version": "2026-07",
                    "auth": {"method": "admin_api_access_token", "token_env": "XB_SHOPIFY_SYNC_TOKEN"}},
        "shopify_cutover_utc": "2026-11-01T00:00:00Z",
    }


def example_config(name: str):
    def build(state_root: str) -> dict:
        value = json.loads((ROOT / "config" / name).read_text(encoding="utf-8"))
        value["state_root"] = state_root
        return value
    return build


# job -> (installer, config builder, mode argument the task passes, or None for member sync)
INSTALLERS = {
    "member_sync": ("install_member_sync_task.ps1", member_sync_config, None),
    "member_core": ("install_member_benefits_task.ps1", example_config("member_benefits.example.json"), "observe"),
    "member_tags": ("install_member_tags_task.ps1", example_config("member_tags.example.json"), "observe"),
    "xt_till_status": ("install_xt_till_status_task.ps1", example_config("xt_till_status.example.json"), "observe"),
}


@unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell 5.1 is not installed")
class StatusDirInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-task-run-installer-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.state_root = self.temp / "state"
        self.state_root.mkdir()
        self.status_dir = self.temp / "drive" / "job_status"
        self.status_dir.mkdir(parents=True)

    def write_config(self, job: str, write_switch: str = "") -> Path:
        value = INSTALLERS[job][1](str(self.state_root))
        if write_switch:
            value[write_switch] = True
        config = self.temp / ("%s.json" % job)
        config.write_text(json.dumps(value), encoding="utf-8")
        return config

    def run_installer(self, job: str, *extra: str, write_switch: str = ""):
        installer = ROOT / "scripts" / INSTALLERS[job][0]
        command = [shutil.which("powershell"), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(installer),
                   "-UserId", "EXAMPLE-PC\\example-user", "-ConfigPath", str(self.write_config(job, write_switch)), "-PythonExe", sys.executable,
                   "-TaskName", "XB-TaskRunStatus-installer-test-never-registered", *extra]
        proc = subprocess.run(command, capture_output=True, timeout=180, check=False)
        return proc.returncode, proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")

    @staticmethod
    def action(output: str):
        text = output.split("Task XML:", 1)[1].split("Nothing was registered.", 1)[0].strip()
        exec_node = ElementTree.fromstring(text.replace('encoding="UTF-16"', "")).find(TASK_NS + "Actions/" + TASK_NS + "Exec")
        return exec_node.findtext(TASK_NS + "Command"), exec_node.findtext(TASK_NS + "Arguments")

    def test_status_dir_runs_the_job_through_the_wrapper_with_the_same_config_and_mode(self):
        for job, (_, _, mode) in INSTALLERS.items():
            with self.subTest(job=job):
                code, out = self.run_installer(job, "-StatusDir", str(self.status_dir))
                self.assertEqual(code, 0, out)
                command, arguments = self.action(out)
                self.assertEqual(Path(command), Path(sys.executable))
                tail = '' if mode is None else ' --mode %s' % mode
                match = re.fullmatch(r'"([^"]+)" %s --config "([^"]+)" --status-dir "([^"]+)"%s' % (job, re.escape(tail)), arguments)
                self.assertIsNotNone(match, arguments)
                self.assertTrue(Path(match.group(1)).samefile(ROOT / "directlocal" / "xb_task_run_status.py"))
                self.assertTrue(Path(match.group(2)).samefile(self.temp / ("%s.json" % job)))
                self.assertTrue(Path(match.group(3)).samefile(self.status_dir))
                self.assertIn("Status file: last_run_status.json", out)
                # The wrapper accepts exactly what the task passes.
                self.assertIn(job, task_run.JOBS)
                self.assertIn(mode or task_run.JOBS[job].modes[0], task_run.JOBS[job].modes)

    def test_apply_mode_reaches_the_wrapper(self):
        switches = {"member_core": "benefits_write_enabled", "member_tags": "tags_write_enabled", "xt_till_status": "shopify_write_enabled"}
        for job, switch in switches.items():
            with self.subTest(job=job):
                code, out = self.run_installer(job, "-StatusDir", str(self.status_dir), "-Mode", "apply", write_switch=switch)
                self.assertEqual(code, 0, out)
                self.assertTrue(self.action(out)[1].endswith(" --mode apply"), out)

    def test_without_status_dir_the_task_runs_the_tool_directly_and_says_so(self):
        tools = {"member_sync": "xb_member_sync_alert.py", "member_core": "xb_member_benefits.py",
                 "member_tags": "xb_member_tags.py", "xt_till_status": "xb_xt_till_status.py"}
        for job, tool in tools.items():
            with self.subTest(job=job):
                code, out = self.run_installer(job)
                self.assertEqual(code, 0, out)
                arguments = self.action(out)[1]
                self.assertNotIn("xb_task_run_status.py", arguments)
                self.assertIn("\\%s\"" % tool, arguments)
                self.assertIn("No -StatusDir: no status file", out)

    def test_status_folder_in_a_state_root_a_drive_root_or_missing_is_refused(self):
        inside = self.state_root / "status"
        inside.mkdir()
        cases = {
            "state root": (str(self.state_root), "may not be a state root"),
            "inside a state root": (str(inside), "may not be a state root"),
            "drive root": (self.temp.anchor, "may not be a drive root"),
            "missing": (str(self.temp / "missing"), "existing folder"),
            "relative": ("job_status", "existing folder"),
        }
        for job in INSTALLERS:
            for label, (folder, message) in cases.items():
                with self.subTest(job=job, case=label):
                    code, out = self.run_installer(job, "-StatusDir", folder)
                    self.assertNotEqual(code, 0, out)
                    self.assertIn(message, out)
                    self.assertNotIn("Task XML:", out)

    def test_member_sync_probe_refuses_a_status_dir(self):
        code, out = self.run_installer("member_sync", "-Probe", "-StatusDir", str(self.status_dir))
        self.assertNotEqual(code, 0, out)
        self.assertIn("-StatusDir is for the main task only", out)
        self.assertNotIn("Task XML:", out)


if __name__ == "__main__":
    unittest.main()
