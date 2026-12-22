"""Drift guard for the member-create-uat workflow (#211).

The workflow runs only the Ubuntu focused job: its Windows legs moved to
.github/workflows/windows-full-suite.yml (#211 row 8), whose guard,
tests/test_windows_full_suite_ci.py, pins those legs and checks that its trigger paths
include this workflow's. This file is pinned whole the way tests/test_member_gateway_ci.py
pins that workflow: only the trigger path list and each action's full commit SHA (one pin
per action) are filled in from outside the pinned text.
"""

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


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_full_suite_runner():
    return _load("_run_ci_full_suite", FULL_SUITE_RUNNER)


# The member-gateway guard's pin helpers (path line and action pin formats).
_GATEWAY = _load("_member_gateway_ci_guard", GATEWAY_GUARD)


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

# The whole workflow file, pinned (#211 row 7, the member-gateway guard's method): a job or
# step condition, a quoted key, a timeout, a changed permission, concurrency, a new job or a
# command anywhere in the file fails the guard. @PATHS@ is the live pull_request path list
# (one quoted path or comment per line); @actions/NAME@ each action's full commit SHA and
# version comment.
PINNED_WORKFLOW = """\
name: member-create-uat-tests

# Focused CI for the single-member creation UAT deliverable.
#
# Windows is the authoritative target: the laptop development machine, the physical
# host, and the AutoCount VM are all Windows, and the runner's exclusive-create
# locking and PowerShell behaviour are Windows-oriented. The full repository suite and
# the PowerShell parse check run on Windows in windows-full-suite.yml, whose pull request
# paths include every path below, so "the Windows job" in the path notes means its legs
# (#211 row 8: one run of those legs when this and member-gateway-tests both trigger).
# This workflow runs only the portable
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
  ubuntu-focused:
    runs-on: ubuntu-latest
    steps:
      # Same literal-head binding as the Windows legs: never the merge ref.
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


class MemberCreateUatCiTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def _expected_workflow(self, text):
        """PINNED_WORKFLOW filled in with the live path list and action pins."""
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
        expected = PINNED_WORKFLOW.replace("@PATHS@", paths)
        self.assertEqual(set(pins), {"actions/checkout", "actions/setup-python"})
        for action, values in pins.items():
            # One pin per action: a Dependabot bump moves every use of an action together.
            self.assertEqual(len(values), 1, action)
            expected = expected.replace("@%s@" % action, values.pop())
        return expected

    def _assert_whole_workflow_pinned(self, text):
        self.assertEqual(text, self._expected_workflow(text))

    def test_whole_workflow_file_is_pinned(self):
        self._assert_whole_workflow_pinned(self.text)

    def test_whole_workflow_pin_rejects_drift(self):
        exact_head = "      - name: Assert literal exact-head checkout\n"
        checkout = _GATEWAY.USES_LINE.findall(self.text)[0]
        self.assertTrue(checkout.startswith("actions/checkout@"), checkout)
        sha = checkout.split("@", 1)[1].split(" ", 1)[0]
        other_sha = ("0" if sha[0] != "0" else "1") + sha[1:]
        ubuntu_run = "          python -m unittest tests.test_member_create_uat_contract"
        for mutated in (
            # A job-level skip, the wrong runner, a timeout, or a Windows leg back in this workflow
            # (#211 row 8: the legs run once, in windows-full-suite.yml).
            self.text.replace("  ubuntu-focused:\n    runs-on:", "  ubuntu-focused:\n    if: false\n    runs-on:", 1),
            self.text.replace("    runs-on: ubuntu-latest\n", "    runs-on: windows-latest\n", 1),
            self.text.replace("  ubuntu-focused:\n", "  ubuntu-focused:\n    timeout-minutes: 1\n", 1),
            self.text.replace(
                "\njobs:\n",
                "\njobs:\n  full-offline-regression:\n    runs-on: windows-latest\n    steps:\n"
                "      - run: python tests/_run_ci_full_suite.py --full-offline-leg 1\n\n",
                1,
            ),
            # A skipped or masked exact-head step, or the focused run narrowed, filtered or masked.
            self.text.replace(exact_head, exact_head + "        if: ${{ false }}\n", 1),
            self.text.replace(" tests.test_member_lookup_shared_folder_handoff\n", "\n", 1),
            self.text.replace(ubuntu_run, ubuntu_run.replace("unittest ", "unittest -k nothing "), 1),
            self.text.replace("        run: |\n          python -m unittest", "        continue-on-error: true\n        run: |\n          python -m unittest", 1),
            # A comment, a quoted key, a workflow-wide defaults block, a wider permission or none.
            self.text.replace("  ubuntu-focused:\n", "  # extra note\n  ubuntu-focused:\n", 1),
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
            self.text.replace("actions/setup-python@", "someone/setup-python@", 1),
        ):
            self.assertNotEqual(mutated, self.text)
            with self.assertRaises(AssertionError):
                self._assert_whole_workflow_pinned(mutated)
        # Free only where it must be: a Dependabot bump of every use of one action, or a new
        # trigger path or comment.
        for allowed in (
            self.text.replace(checkout, checkout.replace(sha, other_sha).rsplit(" # ", 1)[0] + " # v7.9.9"),
            self.text.replace('      - ".gitignore"\n', '      - ".gitignore"\n      - "scripts/new_member_tool.py"\n'),
            self.text.replace('      - ".gitignore"\n', '      - ".gitignore"\n      # A note on the next path.\n'),
        ):
            self.assertNotEqual(allowed, self.text)
            self._assert_whole_workflow_pinned(allowed)

    def test_old_shard_flag_is_refused(self):
        runner = _load_full_suite_runner()
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(
            runner.unittest.TestLoader, "discover", side_effect=AssertionError("must not discover")
        ):
            for argv in (["--shard", "rest"], ["--shard", "focused"], ["--shard=rest"]):
                self.assertEqual(runner.main(argv), 2, argv)


if __name__ == "__main__":
    unittest.main()
