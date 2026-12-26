import contextlib
import importlib.util
import io
import json
import re
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/member-gateway-tests.yml"
FULL_SUITE_RUNNER = ROOT / "tests/_run_ci_full_suite.py"
ANNOTATED_RUNNER = ROOT / "tests/_ci_annotated_unittest.py"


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


# The whole workflow file, pinned (#211 row 4, PR 529 G2 L1): a step or job condition, an
# env or defaults block, a comment or a quoted key anywhere in the file fails the guard, not
# only inside the parts a job parser reads. Two things are filled in from outside this text:
# @PATHS@, the trigger path list (the same list under pull_request and push, one quoted path
# or comment per line); and @actions/NAME@, each action's full commit SHA and version comment
# as the live file has them (one pin per action, so a Dependabot SHA bump passes). Any other
# change to the workflow is a change to this text too. The Windows legs moved to
# windows-full-suite.yml (#211 row 8), pinned by tests/test_windows_full_suite_ci.py.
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
          python -m unittest tests.test_member_gateway_n8n tests.test_member_gateway_ci tests.test_member_gateway_privacy tests.test_member_gateway_worker_static tests.test_member_directlocal tests.test_member_directlocal_realcore tests.test_member_directlocal_poller tests.test_member_sync tests.test_member_match tests.test_member_match_rule tests.test_member_match_everybody tests.test_member_sync_forms_watch tests.test_member_import_sitting tests.test_member_type_move tests.test_member_benefits tests.test_member_email_fill tests.test_member_removals tests.test_member_removals_status tests.test_write_proof_status tests.test_member_tags tests.test_member_birthday_fill tests.test_xt_till_status tests.test_xt_till_moves -v
      - name: Check whitespace
        shell: bash
        run: git diff --check HEAD^ HEAD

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
"""
PATH_LINE = re.compile(r'      - "[A-Za-z0-9_./*-]+"|      # [ -~]*')
USES_LINE = re.compile(r"(?m)^[ \t-]*uses:[ \t]*(.*?)[ \t]*$")
ACTION_PIN = re.compile(r"(actions/(?:checkout|setup-python|setup-node))@[0-9a-f]{40} # v[0-9]+(?:\.[0-9]+)*")


def _fake_tests(*test_ids):
    """Stand-ins with only the ``id()`` that leg selection reads."""
    return [types.SimpleNamespace(id=lambda value=test_id: value) for test_id in test_ids]


class MemberGatewayCiTests(unittest.TestCase):
    # The only permitted install: the exact-pinned PyCA AEAD used by the
    # Shopify M1 protected payload, in the gateway-tests job only.
    CRYPTO_COMMAND = 'python -m pip install --quiet "cryptography==46.0.7"'

    def _assert_exact_crypto_allowance(self, text):
        job = text.split("  gateway-tests:", 1)[1].split("\n  n8n-offline:", 1)[0]
        line = "        run: " + self.CRYPTO_COMMAND
        self.assertEqual(text.count(self.CRYPTO_COMMAND), 1)
        self.assertEqual(job.count(line), 1)
        self.assertLess(job.index("      - uses: actions/setup-python@"), job.index(line))
        self.assertLess(job.index(line), job.index("python -m unittest discover -s member_gateway/tests"))

    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def _assert_exact_install_allowance(self, text):
        # The crypto pin is the only install: tzdata went with the Windows legs to
        # windows-full-suite.yml (#211 row 8).
        self._assert_exact_crypto_allowance(text)
        remaining = text.replace("        run: " + self.CRYPTO_COMMAND, "", 1)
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
        self.assertGreaterEqual(self.text.count("ref: " + head_ref), 3)
        self.assertGreaterEqual(self.text.count("git rev-parse HEAD"), 3)
        self.assertGreaterEqual(self.text.count("EXPECTED_SHA"), 3)
        self.assertIn("fetch-depth: 0", self.text)
        self.assertIn("persist-credentials: false", self.text)

    def _expected_workflow(self, text):
        """PINNED_WORKFLOW filled in with the live path list and action pins."""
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
        return expected

    def _assert_whole_workflow_pinned(self, text):
        self.assertEqual(text, self._expected_workflow(text))

    def test_whole_workflow_file_is_pinned(self):
        self._assert_whole_workflow_pinned(self.text)

    def test_whole_workflow_pin_rejects_drift_outside_jobs_and_steps(self):
        exact_head = "      - name: Assert literal exact-head checkout\n"
        checkout = USES_LINE.findall(self.text)[0]
        self.assertTrue(checkout.startswith("actions/checkout@"), checkout)
        sha = checkout.split("@", 1)[1].split(" ", 1)[0]
        other_sha = ("0" if sha[0] != "0" else "1") + sha[1:]
        for mutated in (
            # PR 529 G2 L1: a step-level condition on the exact-head step, a job env above
            # runs-on, and a workflow-wide defaults block.
            self.text.replace(exact_head, exact_head + "        if: ${{ false }}\n", 1),
            self.text.replace("  n8n-offline:\n    runs-on:", "  n8n-offline:\n    env:\n      PYTHONWARNINGS: ignore\n    runs-on:", 1),
            self.text.replace("\njobs:\n", "\ndefaults:\n  run:\n    shell: bash\n\njobs:\n", 1),
            # A comment, a quoted key, a timeout, a wider permission, a changed env or checkout.
            self.text.replace("  existing-member-regression:\n", "  # extra note\n  existing-member-regression:\n", 1),
            self.text.replace("    runs-on: ubuntu-latest\n", '    "runs-on": ubuntu-latest\n', 1),
            self.text.replace("  gateway-tests:\n", "  gateway-tests:\n    timeout-minutes: 1\n", 1),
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
            # A Windows leg back in this workflow (#211 row 8: the legs run once, in
            # windows-full-suite.yml), or a masked focused run.
            self.text.replace(
                "\njobs:\n",
                "\njobs:\n  full-offline-regression:\n    runs-on: windows-latest\n    steps:\n"
                "      - run: python tests/_run_ci_full_suite.py --full-offline-leg 1\n\n",
                1,
            ),
            self.text.replace("python -m unittest discover -s member_gateway/tests", "python -m unittest discover -s member_gateway/tests || true", 1),
        ):
            self.assertNotEqual(mutated, self.text)
            with self.assertRaises(AssertionError):
                self._assert_whole_workflow_pinned(mutated)
        # Free only where it must be: a Dependabot bump of every use of one action, or a new
        # trigger path or comment in both lists, still passes.
        for allowed in (
            self.text.replace(checkout, checkout.replace(sha, other_sha).rsplit(" # ", 1)[0] + " # v7.9.9"),
            self.text.replace('      - "member_gateway/**"\n', '      - "member_gateway/**"\n      - "scripts/new_member_tool.py"\n'),
            self.text.replace('      - "member_gateway/**"\n', '      - "member_gateway/**"\n      # A note on the next path.\n'),
        ):
            self.assertNotEqual(allowed, self.text)
            self._assert_whole_workflow_pinned(allowed)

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
            selected, problems = runner.full_offline_leg_tests(kept, leg)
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

    def _spread_legs(self, modules, shards):
        runner = _load_full_suite_runner()
        with mock.patch.object(runner, "FULL_OFFLINE_SHARDS", shards):
            return [runner.spread_leg(module) for module in modules]

    def test_a_new_module_goes_to_a_full_offline_leg_by_a_fixed_rule(self):
        # #211 row 22: a new test file changes neither the runner nor the workflow, moves no other
        # module, and new files spread over the legs instead of filling the last one.
        runner = _load_full_suite_runner()
        legs = runner.full_offline_legs()
        self.assertEqual(legs, tuple(range(1, len(runner.FULL_OFFLINE_SHARDS) + 1)))
        named = {selector.split(".", 1)[0] for selectors in runner.FULL_OFFLINE_SHARDS for selector in selectors}
        new = ["test_hub_new_view_%d" % number for number in range(140)]
        self.assertFalse(named & set(new))
        tests = _fake_tests(*("%s.Case.test_new" % module for module in new), "test_member_sync.Case.test_new", "unittest.loader._FailedTest.test_gone")
        where = {}
        for leg in legs:
            for test in runner.full_offline_leg_tests(tests, leg)[0]:
                self.assertNotIn(test.id(), where)
                where[test.id()] = leg
        self.assertEqual(len(where), len(tests))
        # A module a leg names stays there; the others go where the rule says, alone or together.
        self.assertEqual(where["test_member_sync.Case.test_new"], 1)
        for module in new:
            self.assertEqual(where["%s.Case.test_new" % module], runner.spread_leg(module))
        # Fixed numbers: a rule that differs per computer or run (hash()) would drop or repeat tests.
        self.assertEqual([runner.spread_leg(module) for module in ("test_hub_words", "test_marketplace_match", "test_hub_tables")], [7, 6, 7])
        counts = [list(where.values()).count(leg) for leg in legs]
        self.assertGreater(min(counts), 0)
        self.assertLess(max(counts), len(new) / 3)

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
                # No targeted module and none of the modules the legs name contributed a test.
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
        # The fixed rule gives the module neither leg names (b) to leg 2, the failed leg's.
        shards = (("test_xb211_fake_a",), ())
        self.assertEqual(self._spread_legs(("test_xb211_fake_b",), shards), [2])
        code, stdout, stderr = self._run_fake_full_offline_leg(files, shards, 1)
        self.assertEqual(code, 0, stdout)
        self.assertIn("leg 1 of 2 runs 1 of 2 test(s) in 1 module(s)", stdout)
        self.assertIn("skipped 1 test(s) in 1 module(s)", stdout)
        self.assertIn("Ran 1 test", stderr)
        self.assertIn('seconds per module, slowest first: {"test_xb211_fake_a": ', stdout)
        # A module no leg names runs in the leg the rule gives it, and its failure fails that leg.
        code, stdout, stderr = self._run_fake_full_offline_leg(files, shards, 2)
        self.assertEqual(code, 1)
        self.assertIn("leg 2 of 2 runs 1 of 2", stdout)
        self.assertIn("xb211 rest leg failure", stderr)
        # A stale selector fails closed after the leg has run, so the log stays useful.
        code, stdout, stderr = self._run_fake_full_offline_leg(files, (("test_xb211_fake_gone",),), 1)
        self.assertEqual(code, 2)
        self.assertIn("Ran 2 tests", stderr)
        self.assertIn("failing closed", stdout)

    def test_seconds_per_module_include_class_setup_and_teardown(self):
        # #211 row 6: the legs are rebalanced from these numbers, so a module whose time is
        # mostly setUpClass or tearDownClass must show it, not only its test bodies.
        slow = (
            "import time\nimport unittest\n\n\nclass Slow(unittest.TestCase):\n"
            "    @classmethod\n    def setUpClass(cls):\n        time.sleep(0.4)\n\n"
            "    @classmethod\n    def tearDownClass(cls):\n        time.sleep(0.4)\n\n"
            "    def test_quick(self):\n        pass\n"
        )
        quick = "import unittest\n\n\nclass Quick(unittest.TestCase):\n    def test_quick(self):\n        pass\n"
        files = {"test_xb211_fake_targeted": quick, "test_xb211_fake_slow": slow, "test_xb211_fake_quick": quick}
        code, stdout, _ = self._run_fake_full_offline_leg(files, (("test_xb211_fake_quick",), ("test_xb211_fake_slow",)), 2)
        self.assertEqual(code, 0, stdout)
        line = next(line for line in stdout.splitlines() if "seconds per module, slowest first: " in line)
        seconds = json.loads(line.split("slowest first: ", 1)[1])
        self.assertEqual(list(seconds), ["test_xb211_fake_slow"])
        self.assertGreaterEqual(seconds["test_xb211_fake_slow"], 0.8)

    def test_seconds_per_module_charge_fixtures_to_their_own_module(self):
        # #211 row 11: unittest runs a class's or module's teardown just before the next module's
        # first test, so it must not be charged to that next module. A fake clock that only the
        # fixtures and tests below move makes every module's seconds exact.
        clock = types.SimpleNamespace(now=0.0)

        def tick(seconds):
            clock.now += seconds

        clock.tick = tick
        fixtures = (
            "import unittest\nfrom xb211_fake_clock import tick\n\n\n"
            "def setUpModule():\n    tick(%d)\n\n\ndef tearDownModule():\n    tick(%d)\n\n\n"
            "class Case(unittest.TestCase):\n"
            "    @classmethod\n    def setUpClass(cls):\n        tick(%d)\n        %s\n\n"
            "    @classmethod\n    def tearDownClass(cls):\n        tick(%d)\n\n"
            "    def test_body(self):\n        tick(%d)\n"
        )
        files = {
            "test_xb211_fake_targeted": "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_t(self):\n        pass\n",
            "test_xb211_fake_a": fixtures % (1, 2, 4, "pass", 8, 16),
            # Its class setup fails, so its test never runs: the setup time is still its own.
            "test_xb211_fake_b": fixtures % (100, 200, 400, "raise RuntimeError('xb211 class setup boom')", 800, 1600),
            "test_xb211_fake_c": fixtures % (1000, 2000, 4000, "pass", 8000, 16000),
        }
        with mock.patch.dict(sys.modules, {"xb211_fake_clock": clock}), mock.patch.object(time, "perf_counter", lambda: clock.now):
            code, stdout, stderr = self._run_fake_full_offline_leg(files, ((),), 1)
        self.assertEqual(code, 1, stdout)
        self.assertIn("xb211 class setup boom", stderr)
        self.assertIn("Ran 2 tests", stderr)
        line = next(line for line in stdout.splitlines() if "seconds per module, slowest first: " in line)
        self.assertEqual(
            json.loads(line.split("slowest first: ", 1)[1]),
            {"test_xb211_fake_a": 31.0, "test_xb211_fake_b": 700.0, "test_xb211_fake_c": 31000.0},
        )

    def test_full_suite_runner_reports_targeted_import_failure_and_still_fails_closed(self):
        files = {
            "test_xb211_fake_targeted": 'raise ImportError("xb211 targeted import boom")\n',
            "test_xb211_fake_remainder": "import unittest\n\n\nclass Remainder(unittest.TestCase):\n    def test_ok(self):\n        pass\n",
        }
        code, stdout, stderr = self._run_fake_full_offline_leg(files, ((),), 1)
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
        self._assert_exact_install_allowance(self.text)
        tzdata = "python -m pip install --quiet tzdata"
        for mutated in (
            self.text.replace("cryptography==46.0.7", "cryptography", 1),
            self.text.replace("cryptography==46.0.7", "cryptography==46.0.7 requests", 1),
            self.text.replace("  n8n-offline:\n", "  another-job:\n    steps:\n      - run: " + self.CRYPTO_COMMAND + "\n\n  n8n-offline:\n", 1),
            # Any other install, tzdata included (it went with the Windows legs).
            self.text.replace("  n8n-offline:\n", "  another-job:\n    steps:\n      - run: " + tzdata + "\n\n  n8n-offline:\n", 1),
        ):
            self.assertNotEqual(mutated, self.text)
            with self.assertRaises(AssertionError):
                self._assert_exact_install_allowance(mutated)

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
        self._assert_exact_install_allowance(self.text)
        self.assertIn("offline", self.text.lower())
        self.assertIn("member-gateway-tests.yml", self.text)


if __name__ == "__main__":
    unittest.main()
