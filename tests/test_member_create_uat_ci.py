"""Drift guards for the member-create-uat workflow's Windows legs (#211).

The workflow runs the full repository suite on Windows as the same legs as the
member-gateway workflow's Windows jobs (three targeted jobs of two legs each, and the
four full-offline-regression legs), so the whole file is pinned the same way
tests/test_member_gateway_ci.py pins that workflow: only the trigger path list, each
action's full commit SHA (one pin per action) and the runner's legs are filled in from
outside the pinned text.
"""

import collections
import contextlib
import importlib.util
import io
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/member-create-uat-tests.yml"
FULL_SUITE_RUNNER = ROOT / "tests/_run_ci_full_suite.py"
GATEWAY_GUARD = ROOT / "tests/test_member_gateway_ci.py"
LIVE_IMPORT_MODULE = "test_import_n8n_workflows_live_dry_run"
FULL_OFFLINE_JOB = "full-offline-regression"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_full_suite_runner():
    return _load("_run_ci_full_suite", FULL_SUITE_RUNNER)


# The member-gateway guard's pin helpers (path line, action pin and leg list formats).
_GATEWAY = _load("_member_gateway_ci_guard", GATEWAY_GUARD)


def _ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _ids(test)
        else:
            yield test.id()


# Each Windows job's test step: its name and command. The targeted jobs are the runner's
# MEMBER_GATEWAY_TARGETED_JOBS, run through the same leg runner as the member-gateway workflow.
WINDOWS_TEST_STEPS = {
    "powershell-static": (
        "Full repository test suite leg (powershell-static modules)",
        "python tests/_ci_annotated_unittest.py --member-gateway-shard powershell-static ${{ matrix.leg }}",
    ),
    "powershell-worker-tooling": (
        "Full repository test suite leg (worker deployment module)",
        "python tests/_ci_annotated_unittest.py --member-gateway-shard powershell-worker-tooling ${{ matrix.leg }}",
    ),
    "bounded-import-security": (
        "Full repository test suite leg (bounded import security modules)",
        "python tests/_ci_annotated_unittest.py --member-gateway-shard bounded-import-security ${{ matrix.leg }}",
    ),
    FULL_OFFLINE_JOB: (
        "Full repository test suite leg (every other module; excludes the Docker/n8n live-import module)",
        "python tests/_run_ci_full_suite.py --full-offline-leg ${{ matrix.leg }}",
    ),
}

PARSE_CHECK_WINDOWS = """\
      - name: PowerShell parse check (no execution)
        shell: pwsh
        run: |
          $files = @(
            "scripts/ac2_member_create_uat_runner.ps1",
            "scripts/member_create_uat_runner_lib.ps1",
            "scripts/ac2_member_expiry_capability_probe.ps1",
            "scripts/member_expiry_capability_probe_lib.ps1"
          )
          $failed = $false
          foreach ($f in $files) {
            $errs = $null
            [System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path $f), [ref]$null, [ref]$errs) | Out-Null
            if (@($errs).Count -gt 0) {
              Write-Host "Parse errors in $f"
              $errs | ForEach-Object { Write-Host $_.Message }
              $failed = $true
            } else {
              Write-Host "OK: $f"
            }
          }
          if ($failed) { exit 1 }
"""

EXACT_HEAD = """\
      - name: Assert literal exact-head checkout
        shell: bash
        env:
          EXPECTED_SHA: ${{ github.event.pull_request.head.sha || github.sha }}
        run: |
          ACTUAL_SHA="$(git rev-parse HEAD)"
          echo "expected: ${EXPECTED_SHA}"
          echo "actual:   ${ACTUAL_SHA}"
          if [ "${ACTUAL_SHA}" != "${EXPECTED_SHA}" ]; then
            echo "checked-out commit is not the literal event head"
            exit 1
          fi
"""

WINDOWS_JOB = (
    """\
  @JOB@:
    runs-on: windows-latest
    strategy:
      fail-fast: false
      matrix:
        leg: [@LEGS:@JOB@@]
    steps:
      # Check out the LITERAL head commit, never the synthetic pull-request merge ref, so the
      # tree under test is exactly the reviewed commit. On workflow_dispatch the pull_request
      # context is empty and this falls back to github.sha.
      - uses: @actions/checkout@
        with:
          ref: ${{ github.event.pull_request.head.sha || github.sha }}
"""
    + EXACT_HEAD
    + """\
      - uses: @actions/setup-python@
        with:
          python-version: "3.12"
      - name: Install tzdata (Windows Python has no system zoneinfo database)
        shell: pwsh
        run: python -m pip install --quiet tzdata
"""
    + PARSE_CHECK_WINDOWS
    + """\
      - name: @STEP@
        shell: pwsh
        run: @RUN@
"""
)

# The whole workflow file, pinned (#211 row 7, the member-gateway guard's method): a job or
# step condition, a quoted key, a timeout, a changed permission, concurrency, matrix or
# command anywhere in the file fails the guard. @PATHS@ is the live pull_request path list
# (one quoted path or comment per line); @actions/NAME@ each action's full commit SHA and
# version comment; @WINDOWS_JOBS@ the jobs above, legs as tests/_run_ci_full_suite.py names them.
PINNED_WORKFLOW = """\
name: member-create-uat-tests

# Focused CI for the single-member creation UAT deliverable.
#
# Windows is the authoritative target: the laptop development machine, the physical
# host, and the AutoCount VM are all Windows, and the runner's exclusive-create
# locking and PowerShell behaviour are Windows-oriented. Windows therefore runs the
# full repository suite, as parallel legs, plus a PowerShell parse check on every
# leg. Ubuntu runs only the portable
# focused create-UAT tests (pure Python plus the platform-neutral PowerShell library
# via pwsh) to prove cross-platform correctness of the portable components. No CI job
# contacts AutoCount, n8n, Google, or any live environment; the runner's AutoCount
# interaction is never executed here.

on:
  pull_request:
    paths:
@PATHS@  workflow_dispatch:

# A new push to a pull request cancels that pull request's older run; manual runs each get
# their own group (run_id) and are never cancelled.
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}
  cancel-in-progress: ${{ startsWith(github.event_name, 'pull_request') && github.event.action != 'edited' }}

permissions:
  contents: read

jobs:
  # The full repository suite runs on Windows as ten parallel legs on the same asserted exact
  # head (#211), split exactly as the member-gateway workflow's Windows jobs are:
  # tests/_run_ci_full_suite.py names every leg (each targeted job's last leg and
  # full-offline-regression's leg 4 take the rest, so a new test or module always runs),
  # tests/test_member_gateway_ci.py proves the legs together run every accepted test exactly
  # once, and tests/test_member_create_uat_ci.py pins this whole file to those legs.
@WINDOWS_JOBS@
  ubuntu-focused:
    runs-on: ubuntu-latest
    steps:
      # Same literal-head binding as the Windows jobs: never the merge ref.
      - uses: @actions/checkout@
        with:
          ref: ${{ github.event.pull_request.head.sha || github.sha }}
""" + EXACT_HEAD + """\
      - uses: @actions/setup-python@
        with:
          python-version: "3.12"
      - name: PowerShell parse check (no execution)
        shell: pwsh
        run: |
          $files = @(
            "scripts/ac2_member_create_uat_runner.ps1",
            "scripts/member_create_uat_runner_lib.ps1",
            "scripts/ac2_member_expiry_capability_probe.ps1",
            "scripts/member_expiry_capability_probe_lib.ps1"
          )
          $failed = $false
          foreach ($f in $files) {
            $errs = $null
            [System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path $f), [ref]$null, [ref]$errs) | Out-Null
            if (@($errs).Count -gt 0) { $failed = $true; Write-Host "Parse errors in $f" }
          }
          if ($failed) { exit 1 }
      - name: Focused create UAT and shared-folder handoff tests (portable components)
        env:
          # Amendment 9's POSIX trusted-parent contract refuses a device or mount transition
          # between the traversal anchor (`/`) and the decision store's state parent. Pinning the
          # temporary root to the workspace temp directory keeps every synthetic fixture on the
          # root filesystem, so the invariant is deterministic rather than dependent on whether
          # the runner image happens to mount /tmp separately.
          #
          # This must stay at STEP level: the `runner` context is not available in a job-level
          # `env` block, and using it there fails workflow validation before any job starts.
          TMPDIR: ${{ runner.temp }}
        run: |
          python -m unittest tests.test_member_create_uat_contract tests.test_member_create_uat_approval tests.test_member_create_uat_result_precheck tests.test_member_create_uat_runner_ps tests.test_ac2_member_expiry_capability_probe tests.test_member_lookup_shared_folder_handoff
"""


def _job_legs(runner, job):
    return runner.full_offline_legs() if job == FULL_OFFLINE_JOB else runner.member_gateway_legs(job)


class MemberCreateUatCiTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def _expected_workflow(self, text, runner):
        """PINNED_WORKFLOW filled in with the live path list and action pins and the runner's legs."""
        # Every targeted job of the runner has its legs here, so none of its modules is skipped
        # by the full-offline legs and left unrun.
        self.assertEqual(set(WINDOWS_TEST_STEPS) - {FULL_OFFLINE_JOB}, set(runner.MEMBER_GATEWAY_TARGETED_JOBS))
        self.assertEqual(set(runner.MEMBER_GATEWAY_TARGETED_SHARDS), set(runner.MEMBER_GATEWAY_TARGETED_JOBS))
        pr_head, dispatch = "\n  pull_request:\n    paths:\n", "\n  workflow_dispatch:\n"
        self.assertEqual(text.count(pr_head), 1)
        self.assertEqual(text.count(dispatch), 1)
        paths = text.split(pr_head, 1)[1].split(dispatch, 1)[0] + "\n"
        for line in paths.splitlines():
            self.assertIsNotNone(_GATEWAY.PATH_LINE.fullmatch(line), line)
        pins = {}
        for value in _GATEWAY.USES_LINE.findall(text):
            match = _GATEWAY.ACTION_PIN.fullmatch(value)
            self.assertIsNotNone(match, value)
            pins.setdefault(match.group(1), set()).add(value)
        jobs = "\n".join(
            WINDOWS_JOB.replace("@JOB@", job)
            .replace("@LEGS:%s@" % job, _GATEWAY._legs(_job_legs(runner, job)))
            .replace("@STEP@", step)
            .replace("@RUN@", run)
            for job, (step, run) in WINDOWS_TEST_STEPS.items()
        )
        expected = PINNED_WORKFLOW.replace("@PATHS@", paths).replace("@WINDOWS_JOBS@", jobs)
        self.assertEqual(set(pins), {"actions/checkout", "actions/setup-python"})
        for action, values in pins.items():
            # One pin per action: a Dependabot bump moves every use of an action together.
            self.assertEqual(len(values), 1, action)
            expected = expected.replace("@%s@" % action, values.pop())
        return expected

    def _assert_whole_workflow_pinned(self, text, runner):
        self.assertEqual(text, self._expected_workflow(text, runner))

    def test_whole_workflow_file_is_pinned(self):
        self._assert_whole_workflow_pinned(self.text, _load_full_suite_runner())

    def test_whole_workflow_pin_rejects_drift(self):
        runner = _load_full_suite_runner()
        exact_head = "      - name: Assert literal exact-head checkout\n"
        checkout = _GATEWAY.USES_LINE.findall(self.text)[0]
        self.assertTrue(checkout.startswith("actions/checkout@"), checkout)
        sha = checkout.split("@", 1)[1].split(" ", 1)[0]
        other_sha = ("0" if sha[0] != "0" else "1") + sha[1:]
        static_run = WINDOWS_TEST_STEPS["powershell-static"][1]
        full_run = WINDOWS_TEST_STEPS[FULL_OFFLINE_JOB][1]
        ubuntu_run = "          python -m unittest tests.test_member_create_uat_contract"
        for mutated in (
            # Matrix drift: a dropped or extra leg, include, exclude, a limit or fail-fast.
            self.text.replace("        leg: [1, 2, 3, 4]\n", "        leg: [1, 2, 3]\n", 1),
            self.text.replace("        leg: [1, 2]\n", "        leg: [1]\n", 1),
            self.text.replace("        leg: [1, 2]\n", "        leg: [1, 2, 3]\n", 1),
            self.text.replace("        leg: [1, 2]\n", "        leg: [1, 2]\n        include:\n          - leg: 2\n", 1),
            self.text.replace("        leg: [1, 2, 3, 4]\n", "        leg: [1, 2, 3, 4]\n        exclude:\n          - leg: 4\n", 1),
            self.text.replace("      fail-fast: false\n", "      fail-fast: false\n      max-parallel: 1\n", 1),
            self.text.replace("      fail-fast: false\n", "      fail-fast: true\n", 1),
            # Job-level skips, the wrong runner, a timeout or a dependency that serialises the jobs.
            self.text.replace("  powershell-static:\n    runs-on:", "  powershell-static:\n    if: false\n    runs-on:", 1),
            self.text.replace("    runs-on: windows-latest\n", "    runs-on: ubuntu-latest\n", 1),
            self.text.replace("  bounded-import-security:\n", "  bounded-import-security:\n    timeout-minutes: 1\n", 1),
            self.text.replace("  full-offline-regression:\n    runs-on:", "  full-offline-regression:\n    needs: [powershell-static]\n    runs-on:", 1),
            self.text.replace("  full-offline-regression:\n    runs-on:", "  full-offline-regression:\n    continue-on-error: true\n    runs-on:", 1),
            # A skipped, masked, narrowed or swapped test step, or a second test step.
            self.text.replace(exact_head, exact_head + "        if: ${{ false }}\n", 1),
            self.text.replace(static_run, static_run + "; exit 0", 1),
            self.text.replace(full_run, full_run + " || true", 1),
            self.text.replace(static_run, static_run.replace("${{ matrix.leg }}", "1"), 1),
            self.text.replace(full_run, "python tests/_run_ci_full_suite.py", 1),
            self.text.replace(static_run, WINDOWS_TEST_STEPS["bounded-import-security"][1], 1),
            self.text.replace(
                "        run: " + full_run + "\n",
                "        run: " + full_run + "\n      - name: Extra\n        run: python -m unittest tests.test_pii_guard\n",
                1,
            ),
            # The Ubuntu focused run narrowed, filtered or masked.
            self.text.replace(" tests.test_member_lookup_shared_folder_handoff\n", "\n", 1),
            self.text.replace(ubuntu_run, ubuntu_run.replace("unittest ", "unittest -k nothing "), 1),
            self.text.replace("        run: |\n          python -m unittest", "        continue-on-error: true\n        run: |\n          python -m unittest", 1),
            # A comment, a quoted key, a workflow-wide defaults block, a wider permission or none.
            self.text.replace("  full-offline-regression:\n", "  # extra note\n  full-offline-regression:\n", 1),
            self.text.replace("    runs-on: ubuntu-latest\n", '    "runs-on": ubuntu-latest\n', 1),
            self.text.replace("\njobs:\n", "\ndefaults:\n  run:\n    shell: bash\n\njobs:\n", 1),
            self.text.replace("permissions:\n  contents: read\n", "permissions:\n  contents: write\n", 1),
            self.text.replace("permissions:\n  contents: read\n\n", "", 1),
            # Concurrency that cancels manual runs, or no concurrency at all.
            self.text.replace("github.event.pull_request.number || github.run_id", "github.ref", 1),
            self.text.replace("  cancel-in-progress: ${{ startsWith(github.event_name, 'pull_request') && github.event.action != 'edited' }}\n", "  cancel-in-progress: true\n", 1),
            self.text.replace("concurrency:\n  group: ${{ github.workflow }}-", "x-concurrency:\n  group: ${{ github.workflow }}-", 1),
            # A non-path line among the trigger paths.
            self.text.replace('    paths:\n      - "scripts/member_create_uat_*.py"\n', '    paths:\n      - "scripts/member_create_uat_*.py"\n    branches-ignore:\n      - "x"\n', 1),
            # Action pins: a tag, a short SHA, another owner, or one use bumped alone.
            self.text.replace(checkout, "actions/checkout@v7", 1),
            self.text.replace(checkout, checkout.replace(sha, sha[:12]), 1),
            self.text.replace(checkout, checkout.replace("actions/checkout@", "someone/checkout@"), 1),
            self.text.replace(checkout, checkout.replace(sha, other_sha), 1),
        ):
            self.assertNotEqual(mutated, self.text)
            with self.assertRaises(AssertionError):
                self._assert_whole_workflow_pinned(mutated, runner)
        # The runner's legs and the pinned matrices must agree: an extra full-offline leg, an
        # extra targeted leg, or a new targeted job this workflow does not run all fail.
        with mock.patch.object(runner, "FULL_OFFLINE_SHARDS", (*runner.FULL_OFFLINE_SHARDS, ("x.Y",))), self.assertRaises(AssertionError):
            self._assert_whole_workflow_pinned(self.text, runner)
        third = {"powershell-static": (*runner.MEMBER_GATEWAY_TARGETED_SHARDS["powershell-static"], ("x.Y",))}
        with mock.patch.dict(runner.MEMBER_GATEWAY_TARGETED_SHARDS, third), self.assertRaises(AssertionError):
            self._assert_whole_workflow_pinned(self.text, runner)
        with mock.patch.dict(runner.MEMBER_GATEWAY_TARGETED_JOBS, {"job-x": ("test_x",)}), mock.patch.dict(
            runner.MEMBER_GATEWAY_TARGETED_SHARDS, {"job-x": ()}
        ), self.assertRaises(AssertionError):
            self._assert_whole_workflow_pinned(self.text, runner)
        # Free only where it must be: a Dependabot bump of every use of one action, or a new
        # trigger path or comment.
        for allowed in (
            self.text.replace(checkout, checkout.replace(sha, other_sha).rsplit(" # ", 1)[0] + " # v7.9.9"),
            self.text.replace('      - ".gitignore"\n', '      - ".gitignore"\n      - "scripts/new_member_tool.py"\n'),
            self.text.replace('      - ".gitignore"\n', '      - ".gitignore"\n      # A note on the next path.\n'),
        ):
            self.assertNotEqual(allowed, self.text)
            self._assert_whole_workflow_pinned(allowed, runner)

    def test_windows_legs_run_every_accepted_test_exactly_once(self):
        runner = _load_full_suite_runner()
        # Independent reference: a plain discover, minus the one environment-gated module.
        plain_loader = unittest.TestLoader()
        plain = [test_id for test_id in _ids(plain_loader.discover(str(ROOT / "tests"))) if test_id.split(".", 1)[0] != LIVE_IMPORT_MODULE]
        self.assertEqual(plain_loader.errors, [])
        self.assertTrue(plain)
        loader = unittest.TestLoader()
        accepted = runner.accepted_tests(loader.discover(str(runner.TESTS_DIR)))
        self.assertEqual(loader.errors, [])
        union = collections.Counter()
        for job in runner.MEMBER_GATEWAY_TARGETED_JOBS:
            # Loaded by module name, the way each targeted leg loads them.
            job_tests = list(runner._flatten(loader.loadTestsFromNames(runner.MEMBER_GATEWAY_TARGETED_JOBS[job])))
            for leg in runner.member_gateway_legs(job):
                selected, problems = runner.member_gateway_leg_tests(job_tests, job, leg)
                self.assertEqual(problems, [], (job, leg))
                self.assertTrue(selected, (job, leg))
                union.update(test.id() for test in selected)
        kept = runner.partition(accepted, runner.MEMBER_GATEWAY_TARGETED_MODULES)[0]
        for leg in runner.full_offline_legs():
            selected, problems = runner.leg_tests(kept, runner.FULL_OFFLINE_SHARDS, leg, FULL_OFFLINE_JOB)
            self.assertEqual(problems, [], leg)
            self.assertTrue(selected, leg)
            union.update(test.id() for test in selected)
        self.assertEqual(loader.errors, [])
        # No test file or test dropped, none run twice.
        self.assertEqual(union, collections.Counter(plain))
        self.assertEqual(max(union.values()), 1)

    def test_old_shard_flag_is_refused(self):
        runner = _load_full_suite_runner()
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(
            runner.unittest.TestLoader, "discover", side_effect=AssertionError("must not discover")
        ):
            for argv in (["--shard", "rest"], ["--shard", "focused"], ["--shard=rest"]):
                self.assertEqual(runner.main(argv), 2, argv)


if __name__ == "__main__":
    unittest.main()
