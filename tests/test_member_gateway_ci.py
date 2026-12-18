import contextlib
import importlib.util
import io
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/member-gateway-tests.yml"
FULL_SUITE_RUNNER = ROOT / "tests/_run_ci_full_suite.py"
ANNOTATED_RUNNER = ROOT / "tests/_ci_annotated_unittest.py"
MATRIX_LEG = chr(36) + "{{ matrix.leg }}"
FULL_SUITE_COMMAND = "python tests/_run_ci_full_suite.py --full-offline-leg " + MATRIX_LEG


def _load_full_suite_runner():
    spec = importlib.util.spec_from_file_location("_run_ci_full_suite", FULL_SUITE_RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_annotated_runner():
    spec = importlib.util.spec_from_file_location("_ci_annotated_unittest", ANNOTATED_RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _leg_command(job):
    return "python tests/_ci_annotated_unittest.py --member-gateway-shard %s %s" % (job, MATRIX_LEG)


def _targeted_test_steps(runner):
    """Exact text of each targeted job's one test step: its matrix leg, no filter, condition or trailing command."""
    names = {
        "powershell-static": "Run worker and adapter offline behavioral tests",
        "powershell-worker-tooling": "Run worker tooling offline tests",
        "bounded-import-security": "Run bounded import security regressions",
    }
    return {job: {step: "run: " + _leg_command(job)} for job, step in names.items()}


def _legs(legs):
    return ", ".join(str(leg) for leg in legs)


def _matrix_block(legs):
    """Exact matrix of a sharded job: the runner's legs, no include, exclude or limit."""
    return "    runs-on: windows-latest\n    strategy:\n      fail-fast: false\n      matrix:\n        leg: [%s]\n    steps:\n" % _legs(legs)


# The whole workflow file, pinned (#211 row 4, PR 529 G2 L1): a step or job condition, an
# env or defaults block, a comment or a quoted key anywhere in the file fails the guard, not
# only inside the parts a job parser reads. Three things are filled in from outside this text:
# @PATHS@, the trigger path list (the same list under pull_request and push, one quoted path
# or comment per line); @actions/NAME@, each action's full commit SHA and version comment as
# the live file has them (one pin per action, so a Dependabot SHA bump passes); and
# @LEGS:JOB@, each matrix's legs as tests/_run_ci_full_suite.py names them. Any other change
# to the workflow is a change to this text too.
PINNED_WORKFLOW = """\
name: member-gateway-tests

on:
  pull_request:
    paths:
@PATHS@  push:
    branches:
      - "main"
    paths:
@PATHS@  # Weekly run of every job on main, so tests outside the path filters cannot
  # rot unnoticed. 14:17 UTC Sunday is 22:17 SGT Sunday; minute 17 avoids the
  # top-of-hour peak when GitHub delays scheduled runs.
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
  gateway-tests:
    runs-on: ubuntu-latest
    steps:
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
          test "${ACTUAL_SHA}" = "${EXPECTED_SHA}"
      - uses: @actions/setup-python@
        with:
          python-version: "3.12"
      - name: Install pinned Shopify protected-payload AEAD (PyCA cryptography)
        shell: bash
        run: python -m pip install --quiet "cryptography==46.0.7"
      - name: Compile and run gateway contracts
        shell: bash
        run: |
          python -m compileall -q member_gateway/src member_gateway/tests
          python -m unittest discover -s member_gateway/tests -p "test_*.py" -v
      - name: Run offline repository/static/privacy checks
        shell: bash
        run: |
          python -m unittest tests.test_member_gateway_n8n tests.test_member_gateway_ci tests.test_member_gateway_privacy tests.test_member_gateway_worker_static tests.test_member_directlocal tests.test_member_directlocal_realcore tests.test_member_directlocal_poller tests.test_member_sync tests.test_member_sync_forms_watch tests.test_member_type_move tests.test_member_benefits tests.test_member_removals tests.test_member_removals_status tests.test_write_proof_status tests.test_member_tags tests.test_xt_till_status tests.test_xt_till_moves -v
      - name: Check whitespace
        shell: bash
        run: git diff --check HEAD^ HEAD

  # Each targeted Windows job below runs as two parallel legs (#211): tests/_run_ci_full_suite.py
  # names each leg's tests, the last leg takes the rest, and tests/test_member_gateway_ci.py
  # proves the legs run every test of the job's modules exactly once.
  powershell-static:
    runs-on: windows-latest
    strategy:
      fail-fast: false
      matrix:
        leg: [@LEGS:powershell-static@]
    steps:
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
          test "${ACTUAL_SHA}" = "${EXPECTED_SHA}"
      - uses: @actions/setup-python@
        with:
          python-version: "3.12"
      - name: DirectLocal state-root ACL diagnostic (sanitised classes; never fails)
        shell: pwsh
        run: python tests/directlocal_acl_ci_diagnostic.py
      - name: Run worker and adapter offline behavioral tests
        shell: pwsh
        run: python tests/_ci_annotated_unittest.py --member-gateway-shard powershell-static ${{ matrix.leg }}

  powershell-worker-tooling:
    # The worker tooling module is the largest single module, so it runs in its own
    # parallel job instead of serially inside powershell-static (#211).
    runs-on: windows-latest
    strategy:
      fail-fast: false
      matrix:
        leg: [@LEGS:powershell-worker-tooling@]
    steps:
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
          test "${ACTUAL_SHA}" = "${EXPECTED_SHA}"
      - uses: @actions/setup-python@
        with:
          python-version: "3.12"
      - name: Run worker tooling offline tests
        shell: pwsh
        run: python tests/_ci_annotated_unittest.py --member-gateway-shard powershell-worker-tooling ${{ matrix.leg }}

  bounded-import-security:
    runs-on: windows-latest
    strategy:
      fail-fast: false
      matrix:
        leg: [@LEGS:bounded-import-security@]
    steps:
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
          test "${ACTUAL_SHA}" = "${EXPECTED_SHA}"
      - uses: @actions/setup-python@
        with:
          python-version: "3.12"
      - name: Run bounded import security regressions
        shell: pwsh
        run: python tests/_ci_annotated_unittest.py --member-gateway-shard bounded-import-security ${{ matrix.leg }}

  n8n-offline:
    runs-on: ubuntu-latest
    steps:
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
          test "${ACTUAL_SHA}" = "${EXPECTED_SHA}"
      - uses: @actions/setup-node@
        with:
          node-version: "20"
      - name: Validate repository n8n exports offline
        shell: bash
        run: node n8n-workflows/scripts/validate-n8n-workflows.cjs
      - uses: @actions/setup-python@
        with:
          python-version: "3.12"
      - name: Validate inactive export shape
        shell: bash
        run: python -m unittest tests.test_member_gateway_n8n -v

  existing-member-regression:
    runs-on: ubuntu-latest
    steps:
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
          test "${ACTUAL_SHA}" = "${EXPECTED_SHA}"
      - uses: @actions/setup-python@
        with:
          python-version: "3.12"
      - name: Run relevant synthetic member regression tests
        shell: bash
        run: |
          python -m unittest             tests.test_member_intake_validate             tests.test_member_intake_decision_review             tests.test_member_create_uat_contract             tests.test_member_create_uat_result_precheck             tests.test_member_create_uat_n8n_mapping             tests.test_member_intake_n8n_dry_run_docs

  # Runs in parallel with the targeted jobs, as four legs. Each leg skips only the modules
  # that the windows-latest powershell-static, powershell-worker-tooling and
  # bounded-import-security legs run on the same asserted exact head;
  # tests/_run_ci_full_suite.py names legs 1-3, leg 4 takes the rest, and
  # tests/test_member_gateway_ci.py proves every accepted test runs exactly once.
  full-offline-regression:
    runs-on: windows-latest
    strategy:
      fail-fast: false
      matrix:
        leg: [@LEGS:full-offline-regression@]
    steps:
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
          test "${ACTUAL_SHA}" = "${EXPECTED_SHA}"
      - uses: @actions/setup-python@
        with:
          python-version: "3.12"
      - name: Install tzdata (Windows Python has no system zoneinfo database)
        shell: pwsh
        run: python -m pip install --quiet tzdata
      - name: Run repository offline suite
        shell: bash
        run: python tests/_run_ci_full_suite.py --full-offline-leg ${{ matrix.leg }}
"""
PATH_LINE = re.compile(r'      - "[A-Za-z0-9_./*-]+"|      # [ -~]*')
USES_LINE = re.compile(r"(?m)^[ \t-]*uses:[ \t]*(.*?)[ \t]*$")
ACTION_PIN = re.compile(r"(actions/(?:checkout|setup-python|setup-node))@[0-9a-f]{40} # v[0-9]+(?:\.[0-9]+)*")


def _fake_tests(*test_ids):
    """Stand-ins with only the ``id()`` that leg selection reads."""
    return [types.SimpleNamespace(id=lambda value=test_id: value) for test_id in test_ids]


def _job_block(text, name):
    block = text.split("\n  " + name + ":\n", 1)[1]
    following = re.search(r"\n  [a-z0-9-]+:\n", block)
    return block[: following.start()] if following else block


class MemberGatewayCiTests(unittest.TestCase):
    TZDATA_COMMAND = "python -m pip install --quiet tzdata"
    # The only other permitted install: the exact-pinned PyCA AEAD used by the
    # Shopify M1 protected payload, in the gateway-tests job only.
    CRYPTO_COMMAND = 'python -m pip install --quiet "cryptography==46.0.7"'

    def _assert_exact_crypto_allowance(self, text):
        job = text.split("  gateway-tests:", 1)[1].split("\n  powershell-static:", 1)[0]
        line = "        run: " + self.CRYPTO_COMMAND
        self.assertEqual(text.count(self.CRYPTO_COMMAND), 1)
        self.assertEqual(job.count(line), 1)
        self.assertLess(job.index("      - uses: actions/setup-python@"), job.index(line))
        self.assertLess(job.index(line), job.index("python -m unittest discover -s member_gateway/tests"))

    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def _assert_exact_tzdata_allowance(self, text):
        job = text.split("  full-offline-regression:", 1)[1]
        command_line = re.compile(r"(?m)^[ \t]*run:[ \t]*" + re.escape(self.TZDATA_COMMAND) + r"[ \t]*$")
        self.assertEqual(command_line.findall(job), ["        run: " + self.TZDATA_COMMAND])
        setup_index = job.index("      - uses: actions/setup-python@")
        install_index = job.index("        run: " + self.TZDATA_COMMAND)
        suite_index = job.index("run: python tests/_run_ci_full_suite.py")
        self.assertLess(setup_index, install_index)
        self.assertLess(install_index, suite_index)
        remaining = text.replace("        run: " + self.TZDATA_COMMAND, "", 1)
        self._assert_exact_crypto_allowance(text)
        remaining = remaining.replace("        run: " + self.CRYPTO_COMMAND, "", 1)
        self.assertIsNone(re.search(r"\bpip\s+install\b", remaining, re.IGNORECASE))

    def test_workflow_has_narrow_triggers_and_read_only_permissions(self):
        self.assertIn("pull_request:", self.text)
        self.assertIn("push:", self.text)
        self.assertIn("workflow_dispatch:", self.text)
        self.assertIn("permissions:\n  contents: read", self.text)
        for broad_path in (
            '"scripts/**"',
            '"tests/**"',
            '"n8n-workflows/**"',
            '"docs/**"',
            '"**"',
        ):
            self.assertNotIn(broad_path, self.text)
        self.assertIn('"member_gateway/**"', self.text)
        for required_path in (
            '"schemas/member_gateway_source_cursor.v1.schema.json"',
            '"schemas/member_gateway_operator_status.v1.schema.json"',
            '"schemas/member_gateway_operator_reconciliation.v1.schema.json"',
            '"member_gateway/migrations/0004_forms_ingest_cursor.sql"',
            # #316 G2 L1: the validator job reads the repo-root policy file, so a policy-only change runs it.
            '"n8n-workflow-policy.json"',
        ):
            self.assertEqual(self.text.count(required_path), 2, required_path)

    def test_full_suite_runner_triggers_ci_and_runs_weekly(self):
        self.assertEqual(self.text.count('      - "tests/_run_ci_full_suite.py"\n'), 2)
        on_block = self.text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        # Sunday 14:17 UTC is Sunday 22:17 SGT; one schedule only, alongside manual dispatch.
        self.assertEqual(re.findall(r"(?m)^    - cron: (.+)$", on_block), ['"17 14 * * 0"'])
        self.assertEqual(self.text.count("cron:"), 1)
        self.assertIn("\n  schedule:\n    - cron:", on_block)
        self.assertIn("\n  workflow_dispatch:\n", on_block)

    def test_every_checkout_binds_to_literal_event_head(self):
        head_ref = chr(36) + "{{ github.event.pull_request.head.sha || github.sha }}"
        self.assertGreaterEqual(self.text.count("ref: " + head_ref), 4)
        self.assertGreaterEqual(self.text.count("git rev-parse HEAD"), 4)
        self.assertGreaterEqual(self.text.count("EXPECTED_SHA"), 4)
        self.assertIn("fetch-depth: 0", self.text)
        self.assertIn("persist-credentials: false", self.text)

    def test_windows_full_offline_regression_provisions_tzdata_before_suite(self):
        self._assert_exact_tzdata_allowance(self.text)

    def test_bounded_import_security_job_is_exact_offline_gate(self):
        self.assertEqual(self.text.count("run: " + _leg_command("bounded-import-security")), 1)
        job = self.text.split("  bounded-import-security:\n", 1)[1].split("\n  n8n-offline:", 1)[0]
        self.assertIn("runs-on: windows-latest", job)
        self.assertIn("ref: ${{ github.event.pull_request.head.sha || github.sha }}", job)
        self.assertIn("persist-credentials: false", job)
        self.assertIn("shell: pwsh", job)
        self.assertNotIn("secrets.", job)
        self.assertNotIn("docker", job.lower())
        self.assertNotIn("import:workflow", job)

    def _assert_parallel_full_suite_skips_only_targeted_windows_modules(self, text, runner):
        self.assertNotIn("needs:", text)
        full = _job_block(text, "full-offline-regression")
        self.assertEqual(text.count("run: python tests/_run_ci_full_suite.py"), 1)
        self.assertEqual(full.count("        run: " + FULL_SUITE_COMMAND + "\n"), 1)
        self.assertEqual(
            set(runner.MEMBER_GATEWAY_TARGETED_JOBS),
            {"powershell-static", "powershell-worker-tooling", "bounded-import-security"},
        )
        for name in ("full-offline-regression", *runner.MEMBER_GATEWAY_TARGETED_JOBS):
            job = _job_block(text, name)
            # Same OS, interpreter and asserted exact head as the parallel full suite.
            self.assertIn("    runs-on: windows-latest\n", job, name)
            self.assertIn('          python-version: "3.12"\n', job, name)
            self.assertIn("ref: ${{ github.event.pull_request.head.sha || github.sha }}", job, name)
            self.assertIn('test "${ACTUAL_SHA}" = "${EXPECTED_SHA}"', job, name)
            self.assertNotIn("continue-on-error", job, name)
            self.assertNotIn("\n    if:", job, name)
        self.assertEqual(set(runner.MEMBER_GATEWAY_TARGETED_SHARDS), set(runner.MEMBER_GATEWAY_TARGETED_JOBS))
        for name in runner.MEMBER_GATEWAY_TARGETED_JOBS:
            job = _job_block(text, name)
            # The runner owns each job's module list and legs: the job names no module itself,
            # and its matrix lists exactly the runner's legs.
            self.assertEqual(re.findall(r"\btests\.test_\w+", job), [], name)
            self.assertEqual(job.count("strategy:"), 1, name)
            self.assertIn(_matrix_block(runner.member_gateway_legs(name)), job, name)
            self.assertEqual(job.count("matrix.leg"), 1, name)
            for word in ("include", "exclude", "max-parallel", "fail-fast: true"):
                self.assertNotIn(word, job, name)
        # The full suite's legs: the runner's legs, one leg command, no include, exclude or limit.
        self.assertEqual(full.count("strategy:"), 1)
        self.assertIn(_matrix_block(runner.full_offline_legs()), full)
        self.assertEqual(full.count("matrix.leg"), 1)
        for word in ("include", "exclude", "max-parallel", "fail-fast: true"):
            self.assertNotIn(word, full)
        self.assertEqual(len(runner.MEMBER_GATEWAY_TARGETED_MODULES), sum(map(len, runner.MEMBER_GATEWAY_TARGETED_JOBS.values())))
        self.assertEqual(set(_targeted_test_steps(runner)), set(runner.MEMBER_GATEWAY_TARGETED_JOBS))
        for name, steps in _targeted_test_steps(runner).items():
            job = _job_block(text, name)
            self.assertEqual(job.count("      - name: Run "), len(steps), name)
            for step_name, run in steps.items():
                marker = "      - name: " + step_name + "\n"
                self.assertEqual(job.count(marker), 1, step_name)
                step = marker + job.split(marker, 1)[1].split("\n      - ", 1)[0].rstrip("\n")
                self.assertEqual(step, marker + "        shell: pwsh\n        " + run, step_name)

    def test_full_suite_runs_in_parallel_and_skips_only_targeted_windows_modules(self):
        self._assert_parallel_full_suite_skips_only_targeted_windows_modules(self.text, _load_full_suite_runner())

    def test_parallel_full_suite_guard_rejects_drift(self):
        runner = _load_full_suite_runner()
        ps_job = _job_block(self.text, "powershell-static")
        tooling_job = _job_block(self.text, "powershell-worker-tooling")
        bounded_job = _job_block(self.text, "bounded-import-security")
        tooling_run = _leg_command("powershell-worker-tooling")
        bounded_run = _leg_command("bounded-import-security")
        legs = "        leg: [1, 2]\n"
        for mutated in (
            # Every leg runs the same leg, or another job's legs, or a narrowed or hidden run.
            self.text.replace(tooling_run, tooling_run.replace(MATRIX_LEG, "1"), 1),
            self.text.replace(bounded_run, _leg_command("powershell-static"), 1),
            self.text.replace(tooling_run, "python tests/_ci_annotated_unittest.py tests.test_member_gateway_worker_deployment", 1),
            self.text.replace(tooling_run, tooling_run + "; exit 0", 1),
            self.text.replace(tooling_run, tooling_run + " || true", 1),
            self.text.replace(tooling_run, tooling_run + " -k nothing_matches", 1),
            self.text.replace(
                "      - name: Run worker tooling offline tests\n",
                "      - name: Run worker tooling offline tests\n        if: ${{ false }}\n",
                1,
            ),
            self.text.replace(
                "      - name: Run worker tooling offline tests\n",
                "      - name: Run worker tooling offline tests\n        continue-on-error: true\n",
                1,
            ),
            self.text.replace(
                "      - name: Run worker and adapter offline behavioral tests\n",
                "      - name: Run worker and adapter offline behavioral tests\n        if: ${{ false }}\n",
                1,
            ),
            # A second test step: the old per-module run beside the leg.
            self.text.replace(
                bounded_job,
                bounded_job.rstrip("\n")
                + "\n      - name: Run welcome-email bounded import security regressions\n        shell: pwsh\n"
                + "        run: python -m unittest tests.test_member_welcome_email_bounded_import_security -v\n",
                1,
            ),
            # Job-level skips, the wrong runner, or a dependency that serialises the jobs.
            self.text.replace(tooling_job, tooling_job.replace("    runs-on: windows-latest\n", "    if: false\n    runs-on: windows-latest\n", 1), 1),
            self.text.replace(tooling_job, tooling_job.replace("runs-on: windows-latest", "runs-on: ubuntu-latest"), 1),
            self.text.replace(ps_job, ps_job.replace("runs-on: windows-latest", "runs-on: ubuntu-latest"), 1),
            self.text.replace("    runs-on: windows-latest\n    strategy:", "    runs-on: windows-latest\n    needs: [powershell-static]\n    strategy:", 1),
            # Matrix drift: a dropped or extra leg, exclude, include, a limit or fail-fast.
            self.text.replace(tooling_job, tooling_job.replace(legs, "        leg: [1]\n", 1), 1),
            self.text.replace(tooling_job, tooling_job.replace(legs, "        leg: [1, 2, 3]\n", 1), 1),
            self.text.replace(bounded_job, bounded_job.replace(legs, legs + "        exclude:\n          - leg: 2\n", 1), 1),
            self.text.replace(bounded_job, bounded_job.replace(legs, legs + "        include:\n          - leg: 2\n", 1), 1),
            self.text.replace(ps_job, ps_job.replace("      fail-fast: false\n", "      fail-fast: false\n      max-parallel: 1\n", 1), 1),
            self.text.replace(ps_job, ps_job.replace("      fail-fast: false\n", "      fail-fast: true\n", 1), 1),
            self.text.replace(tooling_job, tooling_job.replace("    strategy:\n      fail-fast: false\n      matrix:\n" + legs, "", 1), 1),
            self.text.replace(FULL_SUITE_COMMAND, FULL_SUITE_COMMAND + " --extra", 1),
            # The full suite's legs: a dropped leg, every leg running one leg, or the unsplit suite.
            self.text.replace("        leg: [1, 2, 3, 4]\n", "        leg: [1, 2, 3]\n", 1),
            self.text.replace(FULL_SUITE_COMMAND, FULL_SUITE_COMMAND.replace(MATRIX_LEG, "4"), 1),
            self.text.replace(FULL_SUITE_COMMAND, "python tests/_run_ci_full_suite.py", 1),
            self.text.replace("        leg: [1, 2, 3, 4]\n", "        leg: [1, 2, 3, 4]\n        exclude:\n          - leg: 4\n", 1),
        ):
            self.assertNotEqual(mutated, self.text)
            with self.assertRaises(AssertionError):
                self._assert_parallel_full_suite_skips_only_targeted_windows_modules(mutated, runner)
        # The runner's legs and the matrix must agree: a third leg in the runner alone fails.
        third = {"powershell-worker-tooling": (*runner.MEMBER_GATEWAY_TARGETED_SHARDS["powershell-worker-tooling"], ("x.Y",))}
        with mock.patch.dict(runner.MEMBER_GATEWAY_TARGETED_SHARDS, third), self.assertRaises(AssertionError):
            self._assert_parallel_full_suite_skips_only_targeted_windows_modules(self.text, runner)
        with mock.patch.object(runner, "FULL_OFFLINE_SHARDS", (*runner.FULL_OFFLINE_SHARDS, ("x.Y",))), self.assertRaises(AssertionError):
            self._assert_parallel_full_suite_skips_only_targeted_windows_modules(self.text, runner)

    def _expected_workflow(self, text, runner):
        """PINNED_WORKFLOW filled in with the live path list and action pins and the runner's legs."""
        pr_head, push_head = "\n  pull_request:\n    paths:\n", "\n  push:\n"
        self.assertEqual(text.count(pr_head), 1)
        self.assertEqual(text.count(push_head), 1)
        paths = text.split(pr_head, 1)[1].split(push_head, 1)[0] + "\n"
        for line in paths.splitlines():
            self.assertIsNotNone(PATH_LINE.fullmatch(line), line)
        pins = {}
        for value in USES_LINE.findall(text):
            match = ACTION_PIN.fullmatch(value)
            self.assertIsNotNone(match, value)
            pins.setdefault(match.group(1), set()).add(value)
        expected = PINNED_WORKFLOW.replace("@PATHS@", paths)
        for action, values in pins.items():
            # One pin per action: a Dependabot bump moves every use of an action together.
            self.assertEqual(len(values), 1, action)
            expected = expected.replace("@%s@" % action, values.pop())
        for job in runner.MEMBER_GATEWAY_TARGETED_SHARDS:
            expected = expected.replace("@LEGS:%s@" % job, _legs(runner.member_gateway_legs(job)))
        return expected.replace("@LEGS:full-offline-regression@", _legs(runner.full_offline_legs()))

    def _assert_whole_workflow_pinned(self, text, runner):
        self.assertEqual(text, self._expected_workflow(text, runner))

    def test_whole_workflow_file_is_pinned(self):
        self._assert_whole_workflow_pinned(self.text, _load_full_suite_runner())

    def test_whole_workflow_pin_rejects_drift_outside_jobs_and_steps(self):
        runner = _load_full_suite_runner()
        exact_head = "      - name: Assert literal exact-head checkout\n"
        checkout = USES_LINE.findall(self.text)[0]
        self.assertTrue(checkout.startswith("actions/checkout@"), checkout)
        sha = checkout.split("@", 1)[1].split(" ", 1)[0]
        other_sha = ("0" if sha[0] != "0" else "1") + sha[1:]
        for mutated in (
            # PR 529 G2 L1: a step-level condition on the exact-head step, a job env above
            # runs-on, and a workflow-wide defaults block.
            self.text.replace(exact_head, exact_head + "        if: ${{ false }}\n", 1),
            self.text.replace("  powershell-static:\n    runs-on:", "  powershell-static:\n    env:\n      PYTHONWARNINGS: ignore\n    runs-on:", 1),
            self.text.replace("\njobs:\n", "\ndefaults:\n  run:\n    shell: bash\n\njobs:\n", 1),
            # A comment, a quoted key, a timeout, a wider permission, a changed env or checkout.
            self.text.replace("  full-offline-regression:\n", "  # extra note\n  full-offline-regression:\n", 1),
            self.text.replace("    runs-on: ubuntu-latest\n", '    "runs-on": ubuntu-latest\n', 1),
            self.text.replace("  bounded-import-security:\n", "  bounded-import-security:\n    timeout-minutes: 1\n", 1),
            self.text.replace("permissions:\n  contents: read\n", "permissions:\n  contents: write\n", 1),
            self.text.replace("  PYTHONPATH: member_gateway/src\n", "  PYTHONPATH: member_gateway/src\n  PYTHONDONTWRITEBYTECODE: 1\n", 1),
            self.text.replace("          fetch-depth: 0\n", "          fetch-depth: 1\n", 1),
            # Concurrency that cancels main runs, or no concurrency at all.
            self.text.replace("github.event.pull_request.number || github.run_id", "github.ref", 1),
            self.text.replace("  cancel-in-progress: ${{ startsWith(github.event_name, 'pull_request') && github.event.action != 'edited' }}\n", "  cancel-in-progress: true\n", 1),
            # A trigger path in one list only, or a non-path line among the paths.
            self.text.replace('    paths:\n      - "member_gateway/**"\n', '    paths:\n      - "member_gateway/**"\n      - "extra/x.py"\n', 1),
            self.text.replace('    paths:\n      - "member_gateway/**"\n', '    paths:\n      - "member_gateway/**"\n    branches-ignore:\n      - "x"\n', 1),
            # Action pins: a tag, a short SHA, another owner, or one use bumped alone.
            self.text.replace(checkout, "actions/checkout@v7", 1),
            self.text.replace(checkout, checkout.replace(sha, sha[:12]), 1),
            self.text.replace(checkout, checkout.replace("actions/checkout@", "someone/checkout@"), 1),
            self.text.replace(checkout, checkout.replace(sha, other_sha), 1),
            # The full suite's legs.
            self.text.replace("        leg: [1, 2, 3, 4]\n", "        leg: [1, 2, 3]\n", 1),
            self.text.replace(FULL_SUITE_COMMAND, FULL_SUITE_COMMAND + " || true", 1),
        ):
            self.assertNotEqual(mutated, self.text)
            with self.assertRaises(AssertionError):
                self._assert_whole_workflow_pinned(mutated, runner)
        # The runner's legs and the pinned matrix must agree.
        with mock.patch.object(runner, "FULL_OFFLINE_SHARDS", (*runner.FULL_OFFLINE_SHARDS, ("x.Y",))), self.assertRaises(AssertionError):
            self._assert_whole_workflow_pinned(self.text, runner)
        # Free only where it must be: a Dependabot bump of every use of one action, or a new
        # trigger path or comment in both lists, still passes.
        for allowed in (
            self.text.replace(checkout, checkout.replace(sha, other_sha).rsplit(" # ", 1)[0] + " # v7.9.9"),
            self.text.replace('      - "member_gateway/**"\n', '      - "member_gateway/**"\n      - "scripts/new_member_tool.py"\n'),
            self.text.replace('      - "member_gateway/**"\n', '      - "member_gateway/**"\n      # A note on the next path.\n'),
        ):
            self.assertNotEqual(allowed, self.text)
            self._assert_whole_workflow_pinned(allowed, runner)

    def test_shard_union_equals_accepted_original_test_set(self):
        runner = _load_full_suite_runner()
        loader = unittest.TestLoader()
        discovered = loader.discover(str(runner.TESTS_DIR))
        self.assertEqual(loader.errors, [])
        accepted_ids = {test.id() for test in runner.accepted_tests(discovered)}
        self.assertFalse(any("test_import_n8n_workflows_live_dry_run" in test_id for test_id in accepted_ids))
        kept, skipped = runner.partition(runner.accepted_tests(discovered), runner.MEMBER_GATEWAY_TARGETED_MODULES)
        kept_ids = {test.id() for test in kept}
        targeted_ids = set()
        for name, modules in runner.MEMBER_GATEWAY_TARGETED_JOBS.items():
            # Loaded independently, by module name, the way each leg of the job loads them.
            job_tests = list(runner._flatten(loader.loadTestsFromNames(modules)))
            job_ids = [test.id() for test in job_tests]
            self.assertEqual(len(job_ids), len(set(job_ids)), name)
            self.assertEqual({test_id.split(".", 1)[0] for test_id in job_ids}, set(modules), name)
            ran = []
            for leg in runner.member_gateway_legs(name):
                selected, problems = runner.member_gateway_leg_tests(job_tests, name, leg)
                self.assertEqual(problems, [], (name, leg))
                self.assertTrue(selected, (name, leg))
                ran.extend(test.id() for test in selected)
            # Every test of the job's modules runs in exactly one leg: none in no leg, none in two.
            self.assertEqual(sorted(ran), sorted(job_ids), name)
            targeted_ids |= set(job_ids)
        self.assertEqual(loader.errors, [])
        self.assertEqual(kept_ids & targeted_ids, set())
        self.assertEqual(kept_ids | targeted_ids, accepted_ids)
        self.assertEqual({test.id() for test in skipped}, targeted_ids)
        # The full suite's legs run every remaining test exactly once: none in no leg, none in two.
        self.assertEqual(len(kept_ids), len(kept))
        ran = []
        for leg in runner.full_offline_legs():
            selected, problems = runner.leg_tests(kept, runner.FULL_OFFLINE_SHARDS, leg, "full-offline-regression")
            self.assertEqual(problems, [], leg)
            self.assertTrue(selected, leg)
            ran.extend(test.id() for test in selected)
        self.assertEqual(sorted(ran), sorted(kept_ids))

    def test_leg_selection_sends_unnamed_tests_to_rest_and_fails_closed(self):
        runner = _load_full_suite_runner()
        tests = _fake_tests(
            "tests.mod_a.Alpha.test_a",
            "tests.mod_a.Alpha.test_b",
            "tests.mod_a.Alphabet.test_c",
            "mod_b.Beta.test_new",
            "unittest.loader._FailedTest.tests.mod_c",
        )

        def legs(shards, leg):
            with mock.patch.dict(runner.MEMBER_GATEWAY_TARGETED_SHARDS, {"job-x": shards}):
                self.assertEqual(runner.member_gateway_legs("job-x"), tuple(range(1, len(shards) + 2)))
                selected, problems = runner.member_gateway_leg_tests(tests, "job-x", leg)
            return [test.id() for test in selected], problems

        # A class selector stops at the dot; a new test, class, module or failed import goes to rest.
        self.assertEqual(legs((("mod_a.Alpha",),), 1), (["tests.mod_a.Alpha.test_a", "tests.mod_a.Alpha.test_b"], []))
        self.assertEqual(
            legs((("mod_a.Alpha",),), 2),
            (["tests.mod_a.Alphabet.test_c", "mod_b.Beta.test_new", "unittest.loader._FailedTest.tests.mod_c"], []),
        )
        # A stale selector, a test two legs select, or an empty leg fails closed in every leg.
        for leg in (1, 2):
            self.assertIn("selector(s) matching no test: ['mod_a.Alph']", legs((("mod_a.Alph",),), leg)[1])
        for leg in (1, 2, 3):
            problems = legs((("mod_a",), ("mod_a.Alpha.test_a",)), leg)[1]
            self.assertIn("mod_a.Alpha.test_a is selected by more than one leg: [1, 2]", problems)
        self.assertIn("leg 1 of job-x selects no test", legs((("mod_z",),), 1)[1])

    def test_leg_runner_runs_one_leg_and_fails_closed(self):
        runner = _load_full_suite_runner()
        annotated = _load_annotated_runner()
        import tests as tests_package

        fake = types.ModuleType("tests.test_xb211_fake_legs")

        class Alpha(unittest.TestCase):
            def test_a(self):
                pass

        class Beta(unittest.TestCase):
            def test_b(self):
                pass

            def test_c(self):
                self.fail("xb211 rest leg failure")

        for case in (Alpha, Beta):
            case.__module__, case.__qualname__ = fake.__name__, case.__name__
            setattr(fake, case.__name__, case)
        jobs = {"job-x": ("test_xb211_fake_legs",)}

        def run(argv, shards=(("test_xb211_fake_legs.Alpha",),)):
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.dict(sys.modules, {fake.__name__: fake}), mock.patch.object(
                tests_package, "test_xb211_fake_legs", fake, create=True
            ), mock.patch.dict(runner.MEMBER_GATEWAY_TARGETED_JOBS, jobs), mock.patch.dict(
                runner.MEMBER_GATEWAY_TARGETED_SHARDS, {"job-x": shards}
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = annotated.run_member_gateway_shard(argv, runner)
            return code, stdout.getvalue(), stderr.getvalue()

        code, stdout, stderr = run(["job-x", "1"])
        self.assertEqual(code, 0)
        self.assertIn("CI shard: job-x leg 1 of 2 runs 1 of 3 test(s) from 1 module(s)", stdout)
        self.assertIn("Ran 1 test", stderr)
        code, stdout, stderr = run(["job-x", "2"])
        self.assertEqual(code, 1)
        self.assertIn("leg 2 of 2 (rest) runs 2 of 3", stdout)
        self.assertIn("::error title=FAIL tests.test_xb211_fake_legs.Beta.test_c::", stdout)
        # A stale selector fails closed after the leg has run, so the log stays useful.
        code, stdout, stderr = run(["job-x", "2"], shards=(("test_xb211_fake_legs.Gone",),))
        self.assertEqual(code, 2)
        self.assertIn("Ran 3 tests", stderr)
        self.assertIn("failing closed", stdout)
        for argv in (["job-x"], ["job-x", "0"], ["job-x", "3"], ["job-x", "1", "2"], ["job-y", "1"], ["job-x", "rest"]):
            self.assertEqual(run(argv)[0], 2, argv)
        # The real CLI routes the flag to the leg runner and refuses an unknown job or leg.
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(annotated.main([annotated.SHARD_FLAG, "no-such-job", "1"]), 2)
            self.assertEqual(annotated.main([annotated.SHARD_FLAG, "powershell-static", "3"]), 2)

    def test_full_suite_runner_fails_closed_on_unknown_argument_or_missing_module(self):
        runner = _load_full_suite_runner()
        trivial = unittest.TestSuite([unittest.FunctionTestCase(lambda: None)])
        flag = runner.FULL_OFFLINE_LEG_FLAG
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            # The unsplit flag is gone: it would run every leg's tests in one job.
            for argv in (["--skip-everything"], ["--skip-member-gateway-targeted"], [flag], [flag, "0"], [flag, "rest"], [flag, "1", "2"]):
                self.assertEqual(runner.main(argv), 2, argv)
            self.assertEqual(runner.main([flag, str(runner.full_offline_legs()[-1] + 1)]), 2)
            with mock.patch.object(runner.unittest.TestLoader, "discover", return_value=trivial):
                self.assertEqual(runner.main([]), 0)
                # No targeted module and no named-leg module contributed a test.
                self.assertEqual(runner.main([flag, str(runner.full_offline_legs()[-1])]), 2)

    def _run_fake_full_offline_leg(self, files, shards, leg):
        """(exit code, stdout, stderr) of one full-offline leg over fake test modules in a temp folder."""
        runner = _load_full_suite_runner()
        stdout, stderr = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in files.items():
                Path(tmp, name + ".py").write_text(body, encoding="utf-8")
            saved_path = list(sys.path)
            try:
                with mock.patch.object(runner, "TESTS_DIR", Path(tmp)), mock.patch.object(
                    runner, "MEMBER_GATEWAY_TARGETED_MODULES", frozenset({"test_xb211_fake_targeted"})
                ), mock.patch.object(runner, "FULL_OFFLINE_SHARDS", shards), contextlib.redirect_stdout(
                    stdout
                ), contextlib.redirect_stderr(stderr):
                    code = runner.main([runner.FULL_OFFLINE_LEG_FLAG, str(leg)])
            finally:
                sys.path[:] = saved_path
                for name in files:
                    sys.modules.pop(name, None)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_full_offline_leg_runs_only_its_tests_and_fails_closed(self):
        case = "import unittest\n\n\nclass Case(unittest.TestCase):\n    def test_%s(self):\n        %s\n"
        files = {
            "test_xb211_fake_targeted": case % ("targeted", "pass"),
            "test_xb211_fake_a": case % ("a", "pass"),
            "test_xb211_fake_b": case % ("b", "self.fail('xb211 rest leg failure')"),
        }
        shards = (("test_xb211_fake_a",),)
        code, stdout, stderr = self._run_fake_full_offline_leg(files, shards, 1)
        self.assertEqual(code, 0, stdout)
        self.assertIn("leg 1 of 2 runs 1 of 2 test(s) in 1 module(s)", stdout)
        self.assertIn("skipped 1 test(s) in 1 module(s)", stdout)
        self.assertIn("Ran 1 test", stderr)
        self.assertIn('seconds per module, slowest first: {"test_xb211_fake_a": ', stdout)
        # The rest leg runs every other test, and its failure fails the leg.
        code, stdout, stderr = self._run_fake_full_offline_leg(files, shards, 2)
        self.assertEqual(code, 1)
        self.assertIn("leg 2 of 2 (rest) runs 1 of 2", stdout)
        self.assertIn("xb211 rest leg failure", stderr)
        # A stale selector fails closed after the leg has run, so the log stays useful.
        code, stdout, stderr = self._run_fake_full_offline_leg(files, (("test_xb211_fake_gone",),), 2)
        self.assertEqual(code, 2)
        self.assertIn("Ran 2 tests", stderr)
        self.assertIn("failing closed", stdout)

    def test_full_suite_runner_reports_targeted_import_failure_and_still_fails_closed(self):
        files = {
            "test_xb211_fake_targeted": 'raise ImportError("xb211 targeted import boom")\n',
            "test_xb211_fake_remainder": "import unittest\n\n\nclass Remainder(unittest.TestCase):\n    def test_ok(self):\n        pass\n",
        }
        code, stdout, stderr = self._run_fake_full_offline_leg(files, (), 1)
        self.assertEqual(code, 2)
        self.assertIn("xb211 targeted import boom", stdout)
        self.assertIn("failing closed", stdout)
        # The remainder (and the failed import itself) still ran before failing closed.
        self.assertIn("Ran 2 tests", stderr)

    def test_bounded_import_files_are_narrowly_triggered(self):
        for required_path in (
            '"config/member_forms_gateway_bounded_import.v2.template.json"',
            '"n8n-workflows/scripts/import-member-forms-gateway-bounded.ps1"',
            '"scripts/install_ac2_member_gateway_worker.ps1"',
            '"scripts/launch_ac2_member_gateway_worker.ps1"',
            '"scripts/test_ac2_member_gateway_autocount_dependencies.ps1"',
            '"tests/test_member_gateway_worker_deployment.py"',
            '"tests/test_member_gateway_bounded_import_security.py"',
        ):
            self.assertEqual(self.text.count(required_path), 2, required_path)

    def test_worker_production_example_is_narrowly_triggered(self):
        required_path = '"config/ac2_member_gateway_worker.production.example.json"'
        self.assertEqual(self.text.count(required_path), 2, required_path)

    def test_crypto_allowance_is_exact_pinned_and_gateway_job_only(self):
        self._assert_exact_crypto_allowance(self.text)
        for mutated in (
            self.text.replace("cryptography==46.0.7", "cryptography", 1),
            self.text.replace("cryptography==46.0.7", "cryptography==46.0.7 requests", 1),
            self.text.replace("  full-offline-regression:\n", "  another-job:\n    steps:\n      - run: " + self.CRYPTO_COMMAND + "\n\n  full-offline-regression:\n", 1),
        ):
            with self.assertRaises(AssertionError):
                self._assert_exact_tzdata_allowance(mutated)

    def test_tzdata_allowance_rejects_appended_package(self):
        mutated = self.text.replace(self.TZDATA_COMMAND, self.TZDATA_COMMAND + " requests", 1)
        with self.assertRaises(AssertionError):
            self._assert_exact_tzdata_allowance(mutated)

    def test_tzdata_allowance_rejects_second_install(self):
        mutated = self.text.replace(
            "  full-offline-regression:\n",
            "  gateway-tests:\n    steps:\n      - run: " + self.TZDATA_COMMAND + "\n\n  full-offline-regression:\n",
            1,
        )
        with self.assertRaises(AssertionError):
            self._assert_exact_tzdata_allowance(mutated)

    def test_tzdata_allowance_rejects_install_in_another_job(self):
        mutated = self.text.replace(
            "  full-offline-regression:\n",
            "  another-job:\n    steps:\n      - run: " + self.TZDATA_COMMAND + "\n\n  full-offline-regression:\n",
            1,
        )
        with self.assertRaises(AssertionError):
            self._assert_exact_tzdata_allowance(mutated)

    def test_tzdata_allowance_rejects_altered_authorised_command(self):
        mutated = self.text.replace(self.TZDATA_COMMAND, "python -m pip install tzdata", 1)
        with self.assertRaises(AssertionError):
            self._assert_exact_tzdata_allowance(mutated)

    def test_ci_contains_no_live_or_mutating_operation(self):
        for forbidden in (
            r"\$\{\{\s*secrets\.",
            r"\bn8n_live\b",
            r"\bdocker(?:-compose)?\b",
            r"\bInvoke-RestMethod\b",
            r"\bdeployment\b",
            r"\bdeploy(?:ment)?\b",
            r"\bnpm\s+install\b",
        ):
            self.assertIsNone(re.search(forbidden, self.text, re.IGNORECASE), forbidden)
        self._assert_exact_tzdata_allowance(self.text)
        self.assertIn("offline", self.text.lower())
        self.assertIn("member-gateway-tests.yml", self.text)


if __name__ == "__main__":
    unittest.main()
