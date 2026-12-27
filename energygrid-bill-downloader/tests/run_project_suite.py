"""Run one CI shard of the EnergyGrid project test suite.

Every module is discovered exactly as `python -m unittest discover -s tests` would.

CI sharding (#211): the synthetic-windows job is a matrix with one leg per shard. Each
named shard lists its modules; `rest` is every module no named shard lists, so a new test
module always lands in a leg. The named shards and `rest` partition the discovered modules.
"""
from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent

# Balanced from per-module timings on a hosted Windows runner (about 8 min a leg).
NAMED_SHARDS: dict[str, tuple[str, ...]] = {
    "runtime-launcher": ("test_runtime_launcher",),
    "portal-hardening": ("test_portal_synthetic", "test_production_hardening"),
    "http-daily": ("test_direct_http", "test_native_daily"),
    "bridge-state": ("test_native_bridge", "test_latest_bill_admission", "test_state_v4"),
}
REST_SHARD = "rest"
SHARDS = (*NAMED_SHARDS, REST_SHARD)


def module_names(start: Path = TESTS_DIR) -> list[str]:
    return sorted(path.stem for path in start.glob("test_*.py"))


def shard_modules(shard: str, start: Path = TESTS_DIR) -> list[str]:
    """Return the modules one shard runs; fail closed on an unknown or drifted shard map."""
    if shard not in SHARDS:
        raise SystemExit("unknown shard: " + shard)
    available = module_names(start)
    claimed = [name for names in NAMED_SHARDS.values() for name in names]
    duplicated = sorted({name for name in claimed if claimed.count(name) > 1})
    if duplicated:
        raise SystemExit("test module(s) in more than one shard: " + ", ".join(duplicated))
    missing = sorted(set(claimed).difference(available))
    if missing:
        raise SystemExit("shard module(s) not discovered: " + ", ".join(missing))
    if shard == REST_SHARD:
        return [name for name in available if name not in claimed]
    return sorted(NAMED_SHARDS[shard])


def build_suite(shard: str, start: Path = TESTS_DIR) -> unittest.TestSuite:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for name in shard_modules(shard, start):
        # Per-module discovery keeps discover's semantics, including import failures
        # reported as failing tests instead of being skipped.
        suite.addTests(loader.discover(str(start), pattern=name + ".py"))
    if suite.countTestCases() == 0:
        raise SystemExit("shard selected no tests: " + shard)
    return suite


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shard", choices=SHARDS, required=True)
    args = parser.parse_args(argv)
    # Run as a script, Python puts tests/ first on sys.path; `python -m unittest` from the
    # project folder puts the project folder there instead, which the package imports need.
    sys.path.insert(0, str(TESTS_DIR.parent))
    result = unittest.TextTestRunner(verbosity=2).run(build_suite(args.shard))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
