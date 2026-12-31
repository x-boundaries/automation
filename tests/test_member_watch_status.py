"""#268 rows 145, 185 and 91: the weekly job (directlocal/xb_member_watch_status.py) and its installer.

The status file is made from the member sync's own reports over the fake worlds of its tests. Nothing here touches
AutoCount, Shopify, Drive, the network or Task Scheduler. Made-up members only.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT / "tests"))

import test_member_match_everybody as everybody  # noqa: E402
import test_member_sync as base  # noqa: E402
import xb_directlocal as dl  # noqa: E402
import xb_member_match as match  # noqa: E402
import xb_member_removals_status as removals  # noqa: E402
import xb_member_sync as sync  # noqa: E402
import xb_member_watch_status as watch  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "member_watch_status.fake.fixture"
INSTALLER = ROOT / "scripts" / "install_member_watch_task.ps1"
NOW = datetime(2027, 1, 10, 22, 16, 40, tzinfo=timezone.utc)
NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
TEST_TASK = "XB-MemberWatch-installer-test-never-registered"


def fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class FakeReader:
    """Both parts as the fixture has them, or an error for one."""

    def __init__(self, **failing) -> None:
        self.failing = failing

    def __call__(self, _config):
        return self

    def part(self, name):
        if name in self.failing:
            raise self.failing[name]
        return fixture()[name]

    def pairs(self):
        return self.part("pairs")

    def count(self):
        return self.part("count")


class StatusFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-member-watch-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.state, self.folder = self.temp / "state", self.temp / "drive" / "member_watch"
        self.state.mkdir()
        self.folder.mkdir(parents=True)
        self.config = self.temp / "member_sync.json"
        self.config.write_text(json.dumps(base.config_value(state_root=str(self.state))), encoding="utf-8")

    def run_job(self, reader=None, folder=None):
        code, summary = watch.run(str(self.config), str(folder or self.folder), reader=reader or FakeReader(), clock=lambda: NOW)
        file = Path(folder or self.folder) / removals.STATUS_NAME
        return code, summary, json.loads(file.read_text(encoding="utf-8")) if file.exists() else None

    def test_the_file_is_the_shared_example_written_in_place(self):
        self.assertEqual(self.run_job(), (0, {"status": "written", "pairs_code": "ok", "count_code": "ok"}, fixture()))
        file = self.folder / removals.STATUS_NAME
        self.assertEqual(file.read_bytes(), FIXTURE.read_bytes().replace(b"\r\n", b"\n"))
        before = os.stat(file).st_ino
        self.assertEqual(self.run_job()[0], 0)
        self.assertEqual((os.stat(file).st_ino, [p.name for p in self.folder.iterdir()]), (before, [removals.STATUS_NAME]))

    def test_a_part_that_fails_says_so_and_never_hides_the_other(self):
        for name, error, code in (("count", dl.DirectLocalError("shopify_transport_failed"), "shopify_transport_failed"),
                                  ("pairs", dl.DirectLocalError("sync_ledger_missing"), "sync_ledger_missing"),
                                  ("pairs", ValueError("12345678 is a phone"), "internal_error")):
            with self.subTest(name=name, code=code):
                other = {"count": "pairs", "pairs": "count"}[name]
                exit_code, _summary, status = self.run_job(FakeReader(**{name: error}))
                self.assertEqual((exit_code, status[name], status[name + "_code"], status[other]), (1, None, code, fixture()[other]))
                self.assertNotIn("12345678", json.dumps(status))
        exit_code, _summary, status = self.run_job(mock.Mock(side_effect=dl.DirectLocalError("sync_config_unreadable")))
        self.assertEqual((exit_code, status["pairs_code"], status["count_code"]), (1, "sync_config_unreadable", "sync_config_unreadable"))

    def test_a_folder_inside_a_private_folder_or_not_there_is_refused(self):
        inside = self.state / "health"
        inside.mkdir()
        for folder in (inside, self.state, self.temp / "missing"):
            with self.subTest(folder.name):
                self.assertEqual(self.run_job(folder=folder), (1, {"status": "not_written", "code": "status_dir_invalid", "pairs_code": "ok", "count_code": "ok"}, None))

    def test_only_the_closed_shape_is_ever_written(self):
        watch.check_status(fixture())

        def broken(change):
            value = fixture()
            change(value)
            return value
        for change in (lambda v: v.update(name="Alpha"), lambda v: v.pop("count"), lambda v: v.update(schema="x"), lambda v: v.update(finished_at="now"),
                       lambda v: v.update(count_code="failed"), lambda v: v.update(pairs=None), lambda v: v.update(pairs_code="12345678"),
                       lambda v: v["pairs"].update(to_look_at=2), lambda v: v["pairs"].update(compared=-1), lambda v: v["pairs"].update(compared_at="today"),
                       lambda v: v["pairs"]["listed"][0].update(customer="1001"), lambda v: v["pairs"]["listed"][0].update(member="4567"),
                       lambda v: v["pairs"]["listed"][0].update(differs=[]), lambda v: v["pairs"]["listed"][0].update(differs=["alpha@example.com"]),
                       lambda v: v["pairs"]["listed"][0].update(ref="c-1"), lambda v: v["count"]["classes"].update(gap=2),
                       lambda v: v["count"]["classes"].update(other=0), lambda v: v["count"].update(linked_twice=True)):
            with self.assertRaisesRegex(removals.StatusError, "status_invalid"):
                watch.check_status(broken(change))

    def test_check_config_reads_the_config_and_the_folder_only(self):
        def command(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.object(watch, "Reader", side_effect=AssertionError("read")):
                code = watch.main(list(argv))
            return code, json.loads(out.getvalue())
        good = ("check-config", "--config", str(self.config), "--status-dir")
        self.assertEqual(command(*good, str(self.folder)), (0, {"status": "ok"}))
        self.assertEqual(command(*good, str(self.state)), (2, {"status": "refused", "code": "status_dir_invalid"}))
        self.assertEqual(command("check-config", "--config", str(self.temp / "none.json"), "--status-dir", str(self.folder)),
                         (2, {"status": "refused", "code": "sync_config_unreadable"}))
        self.assertEqual(list(self.folder.iterdir()), [])


class FromTheReportsTests(everybody.EverybodyTestCase):
    """The two parts from the member sync's real reports, over its fake shop and fake book."""

    def test_the_pairs_of_the_morning_look(self):
        never = watch.pairs_part(sync.linked_pairs_report(self.temp, base.make_config(**self.settings()), claims=self.claims()))
        self.assertEqual((never["compared_at"], never["to_look_at"], never["listed"]), (None, 0, []))
        for n in range(1, 13):
            self.account(n, phone=base.plus(base.sg(n + 40)))
            self.member(base.sg(n), email_address=base.em(n))
            with self.ledger.tx() as conn:
                self.ledger.add_link(conn, base.gid(n), base.sg(n), "matched", "initial_link_member_no")
        self.at(5)
        part = watch.pairs_part(sync.linked_pairs_report(self.temp, base.make_config(**self.settings()), claims=self.claims()))
        self.assertEqual((part["compared"], part["to_look_at"], len(part["listed"])), (12, 12, watch.MAX_LISTED))
        self.assertTrue(part["compared_at"].endswith("T05:00"), part["compared_at"])
        self.assertIn({"customer": base.gid(1)[-3:], "member": base.sg(1)[-3:], "differs": ["phone"]}, part["listed"])
        self.assert_no_pii(part)
        watch.check_status({**fixture(), "pairs": part})

    def test_every_class_and_reason_is_known(self):
        self.assertEqual(set(watch.CLASSES) & set(sync.COVERAGE_NOBODY_LOOKS), set())
        self.assertEqual(match.PAIR_DIFFERS, ("phone", "email", "name", "birthday", "nothing_same", "second_person"))


class CountPartTests(base.CoverageTests):
    """The count of every class of the member sync's own test world."""

    def test_the_count_of_every_class(self):
        part = watch.count_part(self.report(self.every_class_world()))
        self.assertEqual((part["customers"], part["to_look_at"], sum(part["classes"].values()), part["linked_twice"]), (13, 7, 7, 2))
        watch.check_status({**fixture(), "count": part})


def load_tests(loader, _tests, _pattern):
    """The inherited tests of the member sync's own worlds run in their own modules, not once more here."""

    suite = unittest.TestSuite()
    for case in (StatusFileTests, FromTheReportsTests, CountPartTests, InstallerTests):
        suite.addTests(case(name) for name in loader.getTestCaseNames(case) if name in vars(case))
    return suite


@unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell 5.1 is not installed")
class InstallerTests(unittest.TestCase):
    """Dry runs only (the default: no -Register), as tests/test_write_proof_installer_ps.py. Nothing is registered."""

    def setUp(self):
        StatusFileTests.setUp(self)

    def run_installer(self, *extra: str, name: str = TEST_TASK, folder=None, python=None):
        command = [shutil.which("powershell"), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(INSTALLER),
                   "-UserId", "EXAMPLE-PC\\example-user", "-ConfigPath", str(self.config), "-StatusDir", str(folder or self.folder),
                   "-PythonExe", python or sys.executable, "-TaskName", name, *extra]
        proc = subprocess.run(command, capture_output=True, timeout=180, check=False)
        return proc.returncode, proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace")

    def test_default_is_a_dry_run_of_a_monday_task(self):
        code, out = self.run_installer("-Disabled")
        self.assertEqual(code, 0, out)
        self.assertIn("Nothing was registered.", out)
        task = ElementTree.fromstring(out.split("Task XML:", 1)[1].split("Nothing was registered.", 1)[0].strip().replace('encoding="UTF-16"', ""))
        trigger = task.find(f"{NS}Triggers/{NS}CalendarTrigger")
        self.assertTrue(trigger.findtext(f"{NS}StartBoundary").endswith("T06:15:00"))
        week = trigger.find(f"{NS}ScheduleByWeek")
        self.assertEqual((week.findtext(f"{NS}WeeksInterval"), [day.tag for day in week.find(f"{NS}DaysOfWeek")]), ("1", [f"{NS}Monday"]))
        settings = task.find(f"{NS}Settings")
        self.assertEqual([settings.findtext(NS + key) for key in ("MultipleInstancesPolicy", "ExecutionTimeLimit", "StartWhenAvailable", "Enabled")],
                         ["IgnoreNew", "PT30M", "true", "false"])
        principal = task.find(f"{NS}Principals/{NS}Principal")
        self.assertEqual((principal.findtext(f"{NS}LogonType"), principal.findtext(f"{NS}RunLevel")), ("Password", "LeastPrivilege"))
        arguments = task.findtext(f"{NS}Actions/{NS}Exec/{NS}Arguments")
        self.assertRegex(arguments, r'^"[^"]+xb_member_watch_status\.py" run --config "[^"]+" --status-dir "[^"]+"$')
        self.assertEqual((list(self.folder.iterdir()), list(self.state.iterdir())), ([], []))

    def test_refusals(self):
        for extra, message in ((dict(folder=self.state), "refused by check-config"), (dict(name="XB-MemberSync"), "another member tool's own task name"),
                               (dict(python="python"), "PythonExe must be the full path"), (("-TaskPath", "\\xb\\"), "TaskPath is pinned"),
                               (("-LogonType", "S4U"), "LogonType must be Password"), (("-StartTime", "05:10"), "StartTime must be")):
            with self.subTest(message):
                code, out = self.run_installer(**extra) if isinstance(extra, dict) else self.run_installer(*extra)
                self.assertNotEqual(code, 0)
                self.assertIn(message, " ".join(out.split()))
                self.assertNotIn("Task XML:", out)


if __name__ == "__main__":
    unittest.main()
