"""Every Hub and marketplace file starts the workflows that test it (#211 row 22).

The workflows below name the files of the Performance Hub and of the marketplace tool by path
pattern, so a new file changes no workflow file. This check reads every file name of the
repository, picks the ones of those two areas, and fails with the name of each one that no pattern
of its workflows covers: a page part in another folder, or a test whose name does not start as the
patterns expect. It also fails when an area's file is listed one by one again.

.github/workflows/ci-area-files.yml runs it on every pull request, because a workflow with a path
filter does not start for the file its filter misses. The Windows suite runs it too. Files only:
no YAML library, no network.
"""

import re
import subprocess
import unittest
from pathlib import Path
from typing import NamedTuple


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
OWN_WORKFLOW = WORKFLOWS / "ci-area-files.yml"
WINDOWS = "windows-full-suite.yml"
CREATE_UAT = "member-create-uat-tests.yml"
MARKETPLACE = "marketplace-match-tests.yml"
PATHS_HEAD = "\n  pull_request:\n    paths:\n"
PATH_ENTRY = re.compile(r'      - "([A-Za-z0-9_./*-]+)"')
MARKETPLACE_RUN = re.compile(r'(?m)^        run: python -m unittest discover -s tests -p "([^"]+)" -v$')


class Area(NamedTuple):
    """Files whose path has ``word`` in it, outside ``skip``, and the workflows they must start."""

    name: str
    word: re.Pattern
    skip: tuple
    workflows: tuple


# "hub" as a word of its own: hub_words.js, hubWords.js and performance-hub.html, not GitHub.
HUB = re.compile(r"(?<![A-Za-z])(?:hub|Hub|HUB)(?![a-z])")
MARKET = re.compile(r"marketplace", re.IGNORECASE)
# Workflow files start the Windows suite by its own rule. The Hub's marketplace view is a Hub file.
# Documents and example settings of the marketplace tool start only its own Linux job.
HUB_OWN = ("dashboards/hub/", "tests/test_hub_", "tests/fixtures/hub_")
AREAS = (
    Area("Hub", HUB, (".github/", "docs/"), (WINDOWS, CREATE_UAT)),
    Area("marketplace", MARKET, (".github/", *HUB_OWN), (MARKETPLACE,)),
    Area("marketplace", MARKET, (".github/", "docs/", "config/"), (WINDOWS, CREATE_UAT)),
)


def trigger_paths(text):
    """The pull request path entries of a workflow file; any line it cannot read is an error."""
    if text.count(PATHS_HEAD) != 1:
        raise AssertionError("expected one pull_request path list")
    entries = []
    for line in text.split(PATHS_HEAD, 1)[1].splitlines():
        if re.match(r"  [a-z]", line):
            return entries
        if line.startswith("      #"):
            continue
        entry = PATH_ENTRY.fullmatch(line)
        if not entry:
            raise AssertionError("not a path or comment line: %r" % line)
        entries.append(entry.group(1))
    raise AssertionError("the path list does not end")


def covers(pattern, path):
    """GitHub's path filter: ``*`` stops at a slash, ``**`` does not."""
    wild = {"*": "[^/]*", "**": ".*"}
    parts = re.split(r"(\*\*|\*)", pattern)
    return re.fullmatch("".join(wild.get(part, re.escape(part)) for part in parts), path) is not None


def area_problems(files, workflows, areas=AREAS):
    """What the path lists miss. ``files`` are repository paths; ``workflows`` maps a file name to its text."""
    problems = set()
    for area in areas:
        mine = [path for path in files if area.word.search(path) and not path.startswith(area.skip)]
        for name in area.workflows:
            patterns = trigger_paths(workflows[name])
            for path in mine:
                if not any(covers(pattern, path) for pattern in patterns):
                    problems.add("%s file %s is covered by no path pattern of %s" % (area.name, path, name))
            for pattern in patterns:
                if area.word.search(pattern) and "*" not in pattern and not pattern.startswith(".github/"):
                    problems.add("%s lists the %s file %s by itself, not by pattern" % (name, area.name, pattern))
    return sorted(problems)


def repository_files():
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    return sorted({path for path in listed.split("\0") if path and (ROOT / path).is_file()})


class CiAreaFilesTests(unittest.TestCase):
    def setUp(self):
        self.workflows = {name: (WORKFLOWS / name).read_text(encoding="utf-8") for name in (WINDOWS, CREATE_UAT, MARKETPLACE)}
        self.files = repository_files()

    def test_every_hub_and_marketplace_file_is_covered_by_a_pattern(self):
        # Both areas are really read: a page or script file and a test of each.
        for known in (
            "dashboards/hub/hub_metrics.js",
            "tests/test_hub_metrics.py",
            "scripts/marketplace_weekly.py",
            "tests/test_marketplace_weekly.py",
        ):
            self.assertIn(known, self.files)
        self.assertEqual(area_problems(self.files, self.workflows), [])

    def test_a_new_file_needs_no_change_in_a_workflow_file(self):
        new = [
            "dashboards/hub/hub_new_view.js",
            "dashboards/hub/hub_new_view.css",
            "dashboards/hub/parts/new_view.js",
            "tests/test_hub_new_view.py",
            "tests/fixtures/hub_new_view.fake.fixture",
            "scripts/marketplace_new_reader.py",
            "scripts/install_marketplace_new_task.ps1",
            "config/marketplace_new.example.json",
            "docs/marketplace_new.md",
            "n8n-workflows/marketplace_new_alert.workflow.json",
            "tests/test_marketplace_new_reader.py",
            "tests/fixtures/marketplace_new.fake.fixture",
        ]
        self.assertEqual(area_problems(new, self.workflows), [])

    def test_a_file_no_pattern_covers_is_named(self):
        for path, workflows in (
            ("dashboards/hub_two/page.js", (WINDOWS, CREATE_UAT)),
            ("dashboards/shared/hubMenu.js", (WINDOWS, CREATE_UAT)),
            ("scripts/build_performance-hub.py", (WINDOWS, CREATE_UAT)),
            ("tests/test_performance_hub.py", (WINDOWS, CREATE_UAT)),
            ("tests/hub/test_hub_words.py", (WINDOWS, CREATE_UAT)),
            ("scripts/shopee_marketplace.py", (WINDOWS, CREATE_UAT, MARKETPLACE)),
            ("tests/test_weekly_marketplace.py", (WINDOWS, CREATE_UAT, MARKETPLACE)),
            ("config/shopee_marketplace.example.json", (MARKETPLACE,)),
        ):
            word = "marketplace" if "marketplace" in path else "Hub"
            self.assertEqual(
                area_problems([path], self.workflows),
                sorted("%s file %s is covered by no path pattern of %s" % (word, path, name) for name in workflows),
            )
        # Names that only look like the Hub's.
        lookalikes = ["scripts/github_labels.py", "scripts/hubspot.py", ".github/hub.json"]
        self.assertEqual(area_problems(lookalikes, self.workflows), [])

    def test_a_dropped_pattern_or_a_file_listed_by_itself_fails(self):
        for name, line, path in (
            (WINDOWS, '      - "dashboards/hub/*"\n', "Hub file dashboards/hub/hub_words.js"),
            (WINDOWS, '      - "tests/test_marketplace_*.py"\n', "marketplace file tests/test_marketplace_weekly.py"),
            (CREATE_UAT, '      - "tests/test_hub_*.py"\n', "Hub file tests/test_hub_words.py"),
            (CREATE_UAT, '      - "scripts/marketplace_*.py"\n', "marketplace file scripts/marketplace_weekly.py"),
            (MARKETPLACE, '      - "tests/test_marketplace_*.py"\n', "marketplace file tests/test_marketplace_weekly.py"),
        ):
            self.assertEqual(self.workflows[name].count(line), 1, (name, line))
            dropped = {**self.workflows, name: self.workflows[name].replace(line, "")}
            self.assertIn("%s is covered by no path pattern of %s" % (path, name), area_problems(self.files, dropped))
        alone = self.workflows[WINDOWS].replace(PATHS_HEAD, PATHS_HEAD + '      - "dashboards/hub/hub_words.js"\n')
        self.assertEqual(
            area_problems([], {**self.workflows, WINDOWS: alone}),
            ["%s lists the Hub file dashboards/hub/hub_words.js by itself, not by pattern" % WINDOWS],
        )

    def test_patterns_match_as_github_matches_them(self):
        for pattern, path, wanted in (
            ("dashboards/hub/*", "dashboards/hub/hub_words.js", True),
            ("dashboards/hub/*", "dashboards/hub/parts/words.js", False),
            ("dashboards/hub/*", "dashboards/hub_two/words.js", False),
            ("dashboards/hub/**", "dashboards/hub/parts/more/words.js", True),
            ("tests/test_hub_*.py", "tests/test_hub_words.py", True),
            ("tests/test_hub_*.py", "tests/test_hub_words.pyc", False),
            ("tests/test_hub_*.py", "more/tests/test_hub_words.py", False),
            ("a.b", "axb", False),
        ):
            self.assertIs(covers(pattern, path), wanted, (pattern, path))
        # An exclusion, a list written another way or a list without an end is refused, never read as harmless.
        head = "on:" + PATHS_HEAD
        self.assertEqual(trigger_paths(head + '      # note\n      - "a/*"\n  workflow_dispatch:\n'), ["a/*"])
        for body in (
            '      - "!a/*"\n  push:\n',
            "      - a/*\n  push:\n",
            '    branches: ["x"]\n  push:\n',
            '      - "a/*"\n',
        ):
            with self.assertRaises(AssertionError, msg=body):
                trigger_paths(head + body)

    def test_the_marketplace_job_runs_the_tests_its_pattern_names(self):
        text = self.workflows[MARKETPLACE]
        runs = MARKETPLACE_RUN.findall(text)
        self.assertEqual(len(runs), 1)
        self.assertEqual(text.count("unittest"), 1)
        # A test file that starts the job is a file the job runs.
        self.assertIn("tests/" + runs[0], trigger_paths(text))
        self.assertTrue(list((ROOT / "tests").glob(runs[0])))
        for masked in ("continue-on-error", "||", " if:"):
            self.assertNotIn(masked, text.split("\njobs:\n", 1)[1].replace("head.sha || github.sha", ""), masked)

    def test_the_check_runs_on_every_pull_request(self):
        text = OWN_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("\non:\n  pull_request:\n\npermissions:\n  contents: read\n\njobs:\n  area-files:\n", text)
        self.assertTrue(text.endswith("        run: python -m unittest tests.test_ci_area_files -v\n"))
        keys = [line.strip().removeprefix("- ") for line in text.splitlines() if not line.lstrip().startswith("#")]
        for masked in ("if:", "paths", "branches", "types", "continue-on-error"):
            self.assertFalse([key for key in keys if key.startswith(masked)], masked)
        self.assertNotIn("||", text)
        self.assertNotIn("secrets.", text)
        for action in re.findall(r"uses: (.+)", text):
            self.assertRegex(action, r"^actions/[a-z-]+@[0-9a-f]{40} # v[0-9.]+$")


if __name__ == "__main__":
    unittest.main()
