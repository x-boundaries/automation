"""Drift guards for the windows-full-suite workflow (#211 rows 6, 8 and 9).

The repository's whole offline suite runs on Windows as legs in one workflow,
.github/workflows/windows-full-suite.yml, which runs when member-gateway-tests or
member-create-uat-tests would: its pull request paths are both of their lists, and its main
push paths are member-gateway-tests' list. So a pull request that touches both member areas
runs the legs once (row 8), and only this workflow reports the legs' check names (row 9).

The whole file is pinned the way tests/test_member_gateway_ci.py pins that workflow: only the
two path lists (checked against the two member workflows here), each action's full commit SHA
(one pin per action) and the runner's legs are filled in from outside the pinned text.
"""

import collections
import importlib.util
import re
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/windows-full-suite.yml"
GATEWAY_WORKFLOW = ROOT / ".github/workflows/member-gateway-tests.yml"
CREATE_UAT_WORKFLOW = ROOT / ".github/workflows/member-create-uat-tests.yml"
FULL_SUITE_RUNNER = ROOT / "tests/_run_ci_full_suite.py"
LIVE_IMPORT_MODULE = "test_import_n8n_workflows_live_dry_run"
FULL_OFFLINE_JOB = "full-offline-regression"
# This workflow and its guard trigger it too; neither member workflow needs to name them.
OWN_PATHS = (".github/workflows/windows-full-suite.yml", "tests/test_windows_full_suite_ci.py")
PATH_LINE = re.compile(r'      - "[A-Za-z0-9_./*-]+"|      # [ -~]*')
PATH_ENTRY = re.compile(r'(?m)^      - "([^"]+)"$')
USES_LINE = re.compile(r"(?m)^[ \t-]*uses:[ \t]*(.*?)[ \t]*$")
ACTION_PIN = re.compile(r"(actions/(?:checkout|setup-python))@[0-9a-f]{40} # v[0-9]+(?:\.[0-9]+)*")
BROAD_PATHS = ("**", "*", "scripts/**", "tests/**", "docs/**", "n8n-workflows/**", ".github/**")

PR_HEAD = "\n  pull_request:\n    paths:\n"
PUSH_HEAD = "\n  push:\n    branches:\n      - \"main\"\n    paths:\n"
PUSH_END = "\n  # Weekly run of every leg on main"


def _load_full_suite_runner():
    spec = importlib.util.spec_from_file_location("_run_ci_full_suite", FULL_SUITE_RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _ids(test)
        else:
            yield test.id()


def _legs(legs):
    return ", ".join(str(leg) for leg in legs)


def _job_legs(runner, job):
    return runner.full_offline_legs() if job == FULL_OFFLINE_JOB else runner.member_gateway_legs(job)


def _split_once(text, head, end):
    if text.count(head) != 1:
        raise AssertionError("expected one %r" % head)
    return text.split(head, 1)[1].split(end, 1)[0]


def _entries(block):
    return PATH_ENTRY.findall(block)


def gateway_paths(text):
    """(pull request, push) path entries of member-gateway-tests.yml."""
    pr = _entries(_split_once(text, PR_HEAD, "\n  push:\n"))
    push = _entries(_split_once(text, PUSH_HEAD, "\n  # Weekly run"))
    return pr, push


def create_uat_paths(text):
    """Pull request path entries of member-create-uat-tests.yml."""
    return _entries(_split_once(text, PR_HEAD, "\n  workflow_dispatch:\n"))


def trigger_blocks(text):
    """(pull request, push) path blocks of this workflow, each line a path or a comment."""
    pr = _split_once(text, PR_HEAD, "\n  push:\n") + "\n"
    push = _split_once(text, PUSH_HEAD, PUSH_END) + "\n"
    return pr, push


def path_problems(text, gateway_text, create_uat_text):
    """How this workflow's trigger paths differ from the two member workflows' lists."""
    problems = []
    pr_block, push_block = trigger_blocks(text)
    gateway_pr, gateway_push = gateway_paths(gateway_text)
    for name, block, wanted in (
        ("pull_request", pr_block, set(OWN_PATHS) | set(gateway_pr) | set(create_uat_paths(create_uat_text))),
        ("push", push_block, set(OWN_PATHS) | set(gateway_push)),
    ):
        for line in block.splitlines():
            if not PATH_LINE.fullmatch(line):
                problems.append("%s: not a path or comment line: %r" % (name, line))
        entries = _entries(block)
        duplicates = sorted(path for path, count in collections.Counter(entries).items() if count > 1)
        if duplicates:
            problems.append("%s: named twice: %s" % (name, duplicates))
        if sorted(wanted - set(entries)):
            problems.append("%s: missing %s" % (name, sorted(wanted - set(entries))))
        if sorted(set(entries) - wanted):
            problems.append("%s: not in either member workflow: %s" % (name, sorted(set(entries) - wanted)))
        broad = sorted(set(entries) & set(BROAD_PATHS))
        if broad:
            problems.append("%s: broad paths %s" % (name, broad))
    return problems


def render_paths(gateway_text, create_uat_text):
    """The two path blocks as the workflow writes them: this workflow's own paths, then the lists in order."""
    gateway_pr, gateway_push = gateway_paths(gateway_text)
    seen, union = set(OWN_PATHS), []
    for path in gateway_pr + create_uat_paths(create_uat_text):
        if path not in seen:
            seen.add(path)
            union.append(path)

    def lines(paths):
        return "".join('      - "%s"\n' % path for path in paths)

    pr = (
        "      # This workflow and its guard, then every member-gateway-tests path, then the\n"
        "      # member-create-uat-tests paths that list does not name. Those two files say why each\n"
        "      # path is there; tests/test_windows_full_suite_ci.py fails when this list drifts from them.\n"
        + lines(OWN_PATHS)
        + lines(union)
    )
    push = (
        "      # This workflow and its guard, then every member-gateway-tests path, as before the move.\n"
        + lines(OWN_PATHS)
        + lines(path for path in gateway_push if path not in OWN_PATHS)
    )
    return pr, push


# Each Windows job's test step: its name and command. The targeted jobs are the runner's
# MEMBER_GATEWAY_TARGETED_JOBS, run through the leg runner.
WINDOWS_TEST_STEPS = {
    "powershell-static": (
        "Run worker and adapter offline behavioral tests",
        "python tests/_ci_annotated_unittest.py --member-gateway-shard powershell-static ${{ matrix.leg }}",
    ),
    "powershell-worker-tooling": (
        "Run worker tooling offline tests",
        "python tests/_ci_annotated_unittest.py --member-gateway-shard powershell-worker-tooling ${{ matrix.leg }}",
    ),
    "bounded-import-security": (
        "Run bounded import security regressions",
        "python tests/_ci_annotated_unittest.py --member-gateway-shard bounded-import-security ${{ matrix.leg }}",
    ),
    FULL_OFFLINE_JOB: (
        "Run repository offline suite leg (every other module but the n8n live-import dry run)",
        "python tests/_run_ci_full_suite.py --full-offline-leg ${{ matrix.leg }}",
    ),
}

# A step only one job has, before its test step.
EXTRA_STEPS = {
    "powershell-static": """\
      - name: DirectLocal state-root ACL diagnostic (sanitised classes; never fails)
        shell: pwsh
        run: python tests/directlocal_acl_ci_diagnostic.py
""",
}

WINDOWS_JOB = """\
  @JOB@:
    runs-on: windows-latest
    strategy:
      fail-fast: false
      matrix:
        leg: [@LEGS@]
    steps:
      # Check out the LITERAL head commit, never the synthetic pull-request merge ref, so the
      # tree under test is exactly the reviewed commit. Pushes, the weekly run and manual runs
      # have no pull_request context and fall back to github.sha.
      - uses: @actions/checkout@
        with:
          ref: ${{ github.event.pull_request.head.sha || github.sha }}
          fetch-depth: 0
          persist-credentials: false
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
      - uses: @actions/setup-python@
        with:
          python-version: "3.12"
      - name: Install tzdata (Windows Python has no system zoneinfo database)
        shell: pwsh
        run: python -m pip install --quiet tzdata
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
@EXTRA@      - name: @STEP@
        shell: pwsh
        run: @RUN@
"""

# The whole workflow file, pinned: a job or step condition, a quoted key, a timeout, a changed
# permission, env, concurrency, matrix or command anywhere in the file fails the guard.
# @PR_PATHS@ and @PUSH_PATHS@ are the live path lists (checked by path_problems);
# @actions/NAME@ each action's full commit SHA and version comment; @WINDOWS_JOBS@ the jobs
# above, legs as tests/_run_ci_full_suite.py names them.
PINNED_WORKFLOW = """\
name: windows-full-suite

# The repository's whole offline test suite on Windows, as eleven parallel legs on one asserted
# exact head (#211). It runs when member-gateway-tests or member-create-uat-tests would run: its
# pull request paths are both of their path lists, so a pull request that touches both member
# areas runs these legs once, and only this workflow reports their check names (#211 rows 8
# and 9). Main pushes on the member-gateway paths, a weekly run and manual runs cover main, as
# member-gateway-tests did. No job contacts AutoCount, n8n, Google or any live system.
#
# tests/_run_ci_full_suite.py names every leg (each targeted job's last leg and
# full-offline-regression's last leg take the rest, so a new test or module always runs), and
# tests/test_windows_full_suite_ci.py pins this whole file, checks its path lists against the
# two member workflows and proves the legs run every accepted test exactly once.

on:
  pull_request:
    paths:
@PR_PATHS@  push:
    branches:
      - "main"
    paths:
@PUSH_PATHS@  # Weekly run of every leg on main, so tests outside the path filters cannot rot
  # unnoticed. 14:17 UTC Sunday is 22:17 SGT Sunday; minute 17 avoids the top-of-hour peak
  # when GitHub delays scheduled runs.
  schedule:
    - cron: "17 14 * * 0"
  workflow_dispatch:

# A new push to a pull request cancels that pull request's older run; pushes to main,
# the weekly run and manual runs each get their own group (run_id) and are never cancelled.
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}
  cancel-in-progress: ${{ startsWith(github.event_name, 'pull_request') && github.event.action != 'edited' }}

permissions:
  contents: read

env:
  PYTHONPATH: member_gateway/src

jobs:
  # Each targeted job runs its modules as two legs; full-offline-regression runs every other
  # module as five legs, in parallel with them, and skips only the targeted jobs' modules.
@WINDOWS_JOBS@"""


def render_workflow(runner, pr_paths, push_paths, pins):
    """The pinned text with the given path blocks, action pins ({action: uses value}) and the runner's legs."""
    jobs = "\n".join(
        WINDOWS_JOB.replace("@JOB@", job)
        .replace("@LEGS@", _legs(_job_legs(runner, job)))
        .replace("@EXTRA@", EXTRA_STEPS.get(job, ""))
        .replace("@STEP@", step)
        .replace("@RUN@", run)
        for job, (step, run) in WINDOWS_TEST_STEPS.items()
    )
    text = PINNED_WORKFLOW.replace("@WINDOWS_JOBS@", jobs).replace("@PR_PATHS@", pr_paths).replace("@PUSH_PATHS@", push_paths)
    for action, value in pins.items():
        text = text.replace("@%s@" % action, value)
    return text


def job_names(text):
    """Job ids of a workflow file (two-space keys under ``jobs:``)."""
    return re.findall(r"(?m)^  ([A-Za-z0-9_-]+):$", text.split("\njobs:\n", 1)[1])


class WindowsFullSuiteCiTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.gateway = GATEWAY_WORKFLOW.read_text(encoding="utf-8")
        self.create_uat = CREATE_UAT_WORKFLOW.read_text(encoding="utf-8")

    def _expected_workflow(self, text, runner):
        """PINNED_WORKFLOW filled in with the live path lists and action pins and the runner's legs."""
        # Every targeted job of the runner has its legs here, so none of its modules is skipped
        # by the full-offline legs and left unrun.
        self.assertEqual(set(WINDOWS_TEST_STEPS) - {FULL_OFFLINE_JOB}, set(runner.MEMBER_GATEWAY_TARGETED_JOBS))
        self.assertEqual(set(runner.MEMBER_GATEWAY_TARGETED_SHARDS), set(runner.MEMBER_GATEWAY_TARGETED_JOBS))
        pr_paths, push_paths = trigger_blocks(text)
        pins = {}
        for value in USES_LINE.findall(text):
            match = ACTION_PIN.fullmatch(value)
            self.assertIsNotNone(match, value)
            pins.setdefault(match.group(1), set()).add(value)
        self.assertEqual(set(pins), {"actions/checkout", "actions/setup-python"})
        for action, values in pins.items():
            # One pin per action: a Dependabot bump moves every use of an action together.
            self.assertEqual(len(values), 1, action)
        return render_workflow(runner, pr_paths, push_paths, {action: values.pop() for action, values in pins.items()})

    def _assert_whole_workflow_pinned(self, text, runner):
        self.assertEqual(text, self._expected_workflow(text, runner))

    def test_whole_workflow_file_is_pinned(self):
        self._assert_whole_workflow_pinned(self.text, _load_full_suite_runner())

    def test_trigger_paths_are_the_two_member_workflows_paths(self):
        self.assertEqual(path_problems(self.text, self.gateway, self.create_uat), [])
        # The workflow writes them in a fixed order, so a regenerated file has no diff noise.
        self.assertEqual(trigger_blocks(self.text), render_paths(self.gateway, self.create_uat))

    def test_trigger_path_check_rejects_drift(self):
        gateway_path = '      - "member_gateway/**"\n'
        create_uat_path = '      - "scripts/member_create_uat_*.py"\n'
        new_path = '      - "scripts/new_member_tool.py"\n'
        self.assertEqual(self.text.count(gateway_path), 2)
        self.assertEqual(self.text.count(create_uat_path), 1)
        pr_part, push_part = self.text.split("\n  push:\n", 1)
        for text, gateway, create_uat in (
            # A path dropped from this workflow, under pull request or push.
            (self.text.replace(gateway_path, "", 1), self.gateway, self.create_uat),
            (pr_part + "\n  push:\n" + push_part.replace(gateway_path, "", 1), self.gateway, self.create_uat),
            (self.text.replace(create_uat_path, "", 1), self.gateway, self.create_uat),
            # A path added to a member workflow and not here: the legs would miss its changes.
            (self.text, self.gateway.replace(gateway_path, gateway_path + new_path), self.create_uat),
            (self.text, self.gateway, self.create_uat.replace(create_uat_path, create_uat_path + new_path, 1)),
            # A create-uat-only path under push: main pushes stay on the member-gateway paths.
            (pr_part + "\n  push:\n" + push_part.replace(gateway_path, gateway_path + create_uat_path, 1), self.gateway, self.create_uat),
            # A path of neither, a path named twice, a broad path or a non-path line.
            (self.text.replace(gateway_path, gateway_path + new_path, 1), self.gateway, self.create_uat),
            (self.text.replace(create_uat_path, create_uat_path * 2, 1), self.gateway, self.create_uat),
            (self.text.replace(gateway_path, gateway_path + '      - "tests/**"\n', 1), self.gateway, self.create_uat),
            (self.text.replace(gateway_path, gateway_path + '    branches-ignore:\n      - "x"\n', 1), self.gateway, self.create_uat),
        ):
            self.assertNotEqual(path_problems(text, gateway, create_uat), [], (text != self.text, gateway != self.gateway))
        # Free: a new path in a member workflow and here, or a new comment.
        allowed = self.text.replace(create_uat_path, create_uat_path + new_path, 1)
        self.assertEqual(path_problems(allowed, self.gateway, self.create_uat.replace(create_uat_path, create_uat_path + new_path, 1)), [])
        self.assertEqual(path_problems(self.text.replace(gateway_path, gateway_path + "      # A note.\n", 1), self.gateway, self.create_uat), [])

    def test_whole_workflow_pin_rejects_drift(self):
        runner = _load_full_suite_runner()
        exact_head = "      - name: Assert literal exact-head checkout\n"
        checkout = USES_LINE.findall(self.text)[0]
        self.assertTrue(checkout.startswith("actions/checkout@"), checkout)
        sha = checkout.split("@", 1)[1].split(" ", 1)[0]
        other_sha = ("0" if sha[0] != "0" else "1") + sha[1:]
        static_run = WINDOWS_TEST_STEPS["powershell-static"][1]
        full_run = WINDOWS_TEST_STEPS[FULL_OFFLINE_JOB][1]
        tzdata = "python -m pip install --quiet tzdata"
        for mutated in (
            # Matrix drift: a dropped or extra leg, include, exclude, a limit or fail-fast.
            self.text.replace("        leg: [1, 2, 3, 4, 5]\n", "        leg: [1, 2, 3, 4]\n", 1),
            self.text.replace("        leg: [1, 2]\n", "        leg: [1]\n", 1),
            self.text.replace("        leg: [1, 2]\n", "        leg: [1, 2, 3]\n", 1),
            self.text.replace("        leg: [1, 2]\n", "        leg: [1, 2]\n        include:\n          - leg: 2\n", 1),
            self.text.replace("        leg: [1, 2, 3, 4, 5]\n", "        leg: [1, 2, 3, 4, 5]\n        exclude:\n          - leg: 5\n", 1),
            self.text.replace("      fail-fast: false\n", "      fail-fast: false\n      max-parallel: 1\n", 1),
            self.text.replace("      fail-fast: false\n", "      fail-fast: true\n", 1),
            # Job-level skips, the wrong runner, a timeout or a dependency that serialises the jobs.
            self.text.replace("  powershell-static:\n    runs-on:", "  powershell-static:\n    if: false\n    runs-on:", 1),
            self.text.replace("    runs-on: windows-latest\n", "    runs-on: ubuntu-latest\n", 1),
            self.text.replace("  bounded-import-security:\n", "  bounded-import-security:\n    timeout-minutes: 1\n", 1),
            self.text.replace("  full-offline-regression:\n    runs-on:", "  full-offline-regression:\n    needs: [powershell-static]\n    runs-on:", 1),
            self.text.replace("  full-offline-regression:\n    runs-on:", "  full-offline-regression:\n    continue-on-error: true\n    runs-on:", 1),
            self.text.replace("  powershell-static:\n    runs-on:", "  powershell-static:\n    env:\n      PYTHONWARNINGS: ignore\n    runs-on:", 1),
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
            # Moved from the member-gateway guard's Windows-job checks: a filtered or masked leg,
            # a masked test step, or another leg runner's arguments.
            self.text.replace(static_run, static_run + " -k nothing_matches", 1),
            self.text.replace(
                "      - name: " + WINDOWS_TEST_STEPS["powershell-worker-tooling"][0] + "\n",
                "      - name: " + WINDOWS_TEST_STEPS["powershell-worker-tooling"][0] + "\n        continue-on-error: true\n",
                1,
            ),
            self.text.replace(full_run, full_run + " --extra", 1),
            self.text.replace(full_run, full_run.replace("${{ matrix.leg }}", "5"), 1),
            # The ACL diagnostic dropped, or the tzdata install widened, changed or doubled.
            self.text.replace(EXTRA_STEPS["powershell-static"], "", 1),
            self.text.replace(tzdata, tzdata + " requests", 1),
            self.text.replace(tzdata, "python -m pip install tzdata", 1),
            self.text.replace(
                "        run: " + tzdata + "\n",
                "        run: " + tzdata + "\n      - name: Again\n        run: " + tzdata + "\n",
                1,
            ),
            # A comment, a quoted key, a workflow-wide defaults block, env, a wider permission or none.
            self.text.replace("  full-offline-regression:\n", "  # extra note\n  full-offline-regression:\n", 1),
            self.text.replace("    runs-on: windows-latest\n", '    "runs-on": windows-latest\n', 1),
            self.text.replace("\njobs:\n", "\ndefaults:\n  run:\n    shell: bash\n\njobs:\n", 1),
            self.text.replace("  PYTHONPATH: member_gateway/src\n", "  PYTHONPATH: member_gateway/src\n  PYTHONDONTWRITEBYTECODE: 1\n", 1),
            self.text.replace("          fetch-depth: 0\n", "          fetch-depth: 1\n", 1),
            self.text.replace("permissions:\n  contents: read\n", "permissions:\n  contents: write\n", 1),
            self.text.replace("permissions:\n  contents: read\n\n", "", 1),
            # Concurrency that cancels main runs, or no concurrency at all; the schedule changed.
            self.text.replace("github.event.pull_request.number || github.run_id", "github.ref", 1),
            self.text.replace("  cancel-in-progress: ${{ startsWith(github.event_name, 'pull_request') && github.event.action != 'edited' }}\n", "  cancel-in-progress: true\n", 1),
            self.text.replace("concurrency:\n  group: ${{ github.workflow }}-", "x-concurrency:\n  group: ${{ github.workflow }}-", 1),
            self.text.replace('    - cron: "17 14 * * 0"\n', '    - cron: "17 14 1 1 *"\n', 1),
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
            self.text.replace('      - "member_gateway/**"\n', '      - "member_gateway/**"\n      - "scripts/new_member_tool.py"\n'),
            self.text.replace('      - "member_gateway/**"\n', '      - "member_gateway/**"\n      # A note on the next path.\n'),
        ):
            self.assertNotEqual(allowed, self.text)
            self._assert_whole_workflow_pinned(allowed, runner)

    def test_only_this_workflow_runs_the_windows_legs(self):
        # Row 8: neither member workflow runs a Windows leg, so a pull request that triggers
        # both runs the legs once, here.
        for name, text in (("member-gateway-tests", self.gateway), ("member-create-uat-tests", self.create_uat)):
            self.assertNotIn("windows-latest", text, name)
            self.assertNotIn("--member-gateway-shard", text, name)
            self.assertNotIn("--full-offline-leg", text, name)
            self.assertNotIn("matrix", text, name)
        # Row 9: no check name of this workflow is also a check name of either member workflow,
        # so a green run of one can never stand in for the other's check.
        runner = _load_full_suite_runner()
        own = set()
        for job in job_names(self.text):
            own |= {"%s (%s)" % (job, leg) for leg in _job_legs(runner, job)}
        self.assertEqual(len(own), sum(len(_job_legs(runner, job)) for job in WINDOWS_TEST_STEPS))
        others = set(job_names(self.gateway)) | set(job_names(self.create_uat))
        self.assertEqual(sorted(others), ["existing-member-regression", "gateway-tests", "n8n-offline", "ubuntu-focused"])
        self.assertEqual(own & others, set())
        self.assertEqual(set(job_names(self.text)) & others, set())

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

    def test_ci_contains_no_live_or_mutating_operation(self):
        for forbidden in (
            r"\$\{\{\s*secrets\.",
            r"\bn8n_live\b",
            r"\bdocker(?:-compose)?\b",
            r"\bInvoke-RestMethod\b",
            r"\bdeploy(?:ment)?\b",
            r"\bnpm\s+install\b",
        ):
            self.assertIsNone(re.search(forbidden, self.text, re.IGNORECASE), forbidden)
        installs = re.findall(r"(?m)^.*\bpip\s+install\b.*$", self.text)
        self.assertEqual(installs, ["        run: python -m pip install --quiet tzdata"] * len(WINDOWS_TEST_STEPS))


if __name__ == "__main__":
    unittest.main()
