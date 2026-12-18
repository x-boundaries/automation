"""Run unittest modules and surface each failure/error as a GitHub annotation.

Same tests, same exit status as ``python -m unittest <names> -v``; it only adds
one ``::error`` line per failing test (test id plus the final traceback line)
so a red hosted run can be diagnosed from public check-run annotations. Tests
use synthetic data only; any Windows account SID is redacted anyway.

``--member-gateway-shard JOB LEG`` runs one leg of a member-gateway targeted
job's matrix instead (#211): it loads the job's modules by name, as the job
always has, keeps the leg's tests (``tests/_run_ci_full_suite.py`` names the
legs) and fails closed with exit 2 on an unknown job or leg, an empty leg, a
stale selector or a test that two legs select.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # repo root: import tests.* by name

_SID = re.compile(r"S-1-5-21-[0-9-]+")
SHARD_FLAG = "--member-gateway-shard"


def load_plan():
    """The leg manifest's home, loaded by file path the way its guard test loads it."""
    path = Path(__file__).resolve().with_name("_run_ci_full_suite.py")
    spec = importlib.util.spec_from_file_location("_run_ci_full_suite", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _annotation(text: str) -> str:
    return _SID.sub("S-1-5-21-<redacted>", text)[:300].replace("%", "%25").replace("\r", "").replace("\n", " ")


def run(suite: unittest.TestSuite) -> int:
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    for kind, items in (("FAIL", result.failures), ("ERROR", result.errors)):
        for test, trace in items[:25]:
            lines = [line.strip() for line in trace.strip().splitlines() if line.strip()]
            print(f"::error title={kind} {test.id()}::{_annotation(lines[-1] if lines else '')}")
    return 0 if result.wasSuccessful() else 1


def run_member_gateway_shard(argv: list[str], plan=None) -> int:
    plan = plan or load_plan()
    jobs = plan.MEMBER_GATEWAY_TARGETED_SHARDS
    if len(argv) != 2 or argv[0] not in jobs or argv[1] not in {str(leg) for leg in plan.member_gateway_legs(argv[0])}:
        print(f"CI shard: {SHARD_FLAG} takes JOB LEG, JOB one of {sorted(jobs)} and LEG one of its legs; got {argv}")
        return 2
    job, leg = argv[0], int(argv[1])
    modules = plan.MEMBER_GATEWAY_TARGETED_JOBS[job]
    tests = list(plan._flatten(unittest.defaultTestLoader.loadTestsFromNames(["tests." + module for module in modules])))
    selected, problems = plan.member_gateway_leg_tests(tests, job, leg)
    last = plan.member_gateway_legs(job)[-1]
    print(
        f"CI shard: {job} leg {leg} of {last}{' (rest)' if leg == last else ''} runs {len(selected)} of "
        f"{len(tests)} test(s) from {len(modules)} module(s); the other leg(s) run the rest on this exact head"
    )
    status = run(unittest.TestSuite(selected))
    if problems:
        for problem in problems:
            print(f"::error title=CI shard {job} leg {leg}::{_annotation(problem)}")
        print(f"CI shard: failing closed; {job} leg {leg}: {problems}")
        return 2
    return status


def main(names: list[str]) -> int:
    if names[:1] == [SHARD_FLAG]:
        return run_member_gateway_shard(names[1:])
    return run(unittest.defaultTestLoader.loadTestsFromNames(names))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
