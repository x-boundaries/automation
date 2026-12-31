"""#268 rows 145, 185 and 91: once a week, the members a person has to look at, for the Monday health email.

The scheduled task ``\\XB\\XB-MemberWatch`` on the AC2 VM runs ``run --config <member sync config> --status-dir
<folder>`` on Monday at 06:15, after the 05:00 look of the member sync. It reads, and changes nothing:

1. ``linked-pairs``: the linked pairs whose phone or email no longer match in Shopify and AutoCount, as the last
   05:00 look compared them (from the sync's own ledger; no login);
2. ``coverage``: every online customer who carries a member tag, counted by class (Shopify reads only).

It leaves out what a person looked at and left (``looked-at``), and writes one closed ``last_run_status.json`` into
the status folder (a Drive-synced folder that reaches the server PC), in place, never by a rename (the writer of the
other status files). The daily health check reads it. A part that could not be read carries its closed code and no
figures, so the email says that it failed, never that all is well.

The file (schema ``xb.directlocal.member_watch.status.v1``; shared example
``tests/fixtures/member_watch_status.fake.fixture``) holds closed codes, counts and, for at most MAX_LISTED pairs,
the last three characters of the customer number and of the member number: never a name, a phone, an email address,
a whole number, a keyed ref or a path. Exit 0 when both parts were read, 1 when one was not or the file could not be
written, 2 when the config or the folder is refused by ``check-config``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import xb_directlocal as dl  # noqa: E402
import xb_member_match as member_match  # noqa: E402
import xb_member_removals_status as removals  # noqa: E402  (the shared codes and Drive-safe writer)
import xb_member_sync as sync  # noqa: E402
import xb_task_run_status as task_run  # noqa: E402  (the folder that is outside every state root of the config)

STATUS_SCHEMA = "xb.directlocal.member_watch.status.v1"
SGT = timezone(timedelta(hours=8))
MAX_LISTED = 10  # pairs in the email; the rest is a number, and `linked-pairs` lists them on the server
# The classes of the count that a person looks at (every other one is linked, or the live sync's own work).
CLASSES = tuple(sorted(sync.BACKFILL_PERSON_CODES | {"claim_unlinked_not_linked", "gap", "legacy_not_linked"}))
STATUS_KEYS = ("schema", "finished_at", "pairs_code", "pairs", "count_code", "count")
PAIRS_KEYS = ("compared_at", "compared", "misspelt_domains", "looked_at", "to_look_at", "listed")
COUNT_KEYS = ("customers", "to_look_at", "classes", "looked_at", "linked_twice")
FINISHED_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00")
MINUTE_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
CUSTOMER_RE = re.compile(r"[0-9]{1,3}")
MEMBER_RE = re.compile(r"(?:[0-9A-Za-z]{3})?")


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= removals.COUNT_MAX


def check_status(status: Any) -> None:
    """The closed contract of the file (the daily health check reads the same shape, default-deny)."""

    def need(condition: bool) -> None:
        removals._require(condition, "status_invalid")

    need(isinstance(status, dict) and tuple(status) == STATUS_KEYS and status["schema"] == STATUS_SCHEMA)
    need(isinstance(status["finished_at"], str) and FINISHED_RE.fullmatch(status["finished_at"]) is not None)
    need(removals._is_code(status["pairs_code"]) and removals._is_code(status["count_code"]))
    pairs, count = status["pairs"], status["count"]
    need((pairs is None) == (status["pairs_code"] != "ok") and (count is None) == (status["count_code"] != "ok"))
    if pairs is not None:
        need(isinstance(pairs, dict) and tuple(pairs) == PAIRS_KEYS)
        need(pairs["compared_at"] is None or (isinstance(pairs["compared_at"], str) and MINUTE_RE.fullmatch(pairs["compared_at"]) is not None))
        need(all(_whole(pairs[key]) for key in PAIRS_KEYS[1:-1]))
        need(isinstance(pairs["listed"], list) and len(pairs["listed"]) == min(pairs["to_look_at"], MAX_LISTED))
        for entry in pairs["listed"]:
            need(isinstance(entry, dict) and tuple(entry) == ("customer", "member", "differs"))
            need(isinstance(entry["customer"], str) and CUSTOMER_RE.fullmatch(entry["customer"]) is not None)
            need(isinstance(entry["member"], str) and MEMBER_RE.fullmatch(entry["member"]) is not None)
            need(isinstance(entry["differs"], list) and entry["differs"] != []
                 and entry["differs"] == [code for code in member_match.PAIR_DIFFERS if code in entry["differs"]])
    if count is not None:
        need(isinstance(count, dict) and tuple(count) == COUNT_KEYS)
        need(all(_whole(count[key]) for key in COUNT_KEYS if key != "classes"))
        classes = count["classes"]
        need(isinstance(classes, dict) and tuple(classes) == tuple(code for code in CLASSES if code in classes))
        need(all(_whole(number) and number > 0 for number in classes.values()) and sum(classes.values()) == count["to_look_at"])


def pairs_part(report: Mapping[str, Any]) -> dict[str, Any]:
    """The figures of ``linked-pairs`` and its first pairs, last three characters only."""

    at = report["compared_at"]
    return {"compared_at": None if at is None else dl.parse_created_at(at).astimezone(SGT).strftime("%Y-%m-%dT%H:%M"),
            "compared": report["compared"], "misspelt_domains": report["misspelt_domains"], "looked_at": report["looked_at"],
            "to_look_at": report["to_look_at"],
            "listed": [{"customer": pair["customer_masked"].lstrip("*")[-3:], "member": pair["member_no_masked"].lstrip("*")[-3:],
                        "differs": list(pair["differs"])} for pair in report["pairs"][:MAX_LISTED]]}


def count_part(report: Mapping[str, Any]) -> dict[str, Any]:
    look = report["to_look_at"]
    return {"customers": report["shopify"]["tagged_total"], "to_look_at": look["customers"], "classes": dict(look["classes"]),
            "looked_at": look["looked_at"], "linked_twice": look["linked_twice"]}


class WatchFolder(task_run.TaskStatusFolder):
    def check_contract(self, status: Mapping[str, Any]) -> None:
        check_status(status)


class Reader:
    """The two read-only reports of the member sync, as its own commands give them."""

    def __init__(self, config: str) -> None:
        self.config = sync.load_config(config)
        self.root = dl.validate_state_root(self.config.state_root)
        dl.verify_private_state(self.root)

    def pairs(self) -> dict[str, Any]:
        return pairs_part(sync.linked_pairs_report(self.root, self.config, claims=sync.load_claim_links(self.config)))

    def count(self) -> dict[str, Any]:
        shopify = sync.build_read_only_shopify(self.config, self.root, environ=os.environ)
        return count_part(sync.coverage_report(self.root, self.config, shopify=shopify, claims=sync.load_claim_links(self.config)))


def read_part(reader: Callable[[], Any], name: str) -> tuple[str, dict[str, Any] | None]:
    """(closed code, figures): one part that fails never hides the other."""

    try:
        return "ok", getattr(reader(), name)()
    except dl.DirectLocalError as exc:
        return removals._code(exc.code, "internal_error"), None
    except Exception:  # noqa: BLE001 - one closed code in the file, never a traceback or a path
        return "internal_error", None


def run(config: str, status_dir: str, *, reader: Callable[[str], Any] = Reader, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        folder: Callable[..., WatchFolder] = WatchFolder) -> tuple[int, dict[str, Any]]:
    pairs_code, pairs = read_part(lambda: reader(config), "pairs")
    count_code, count = read_part(lambda: reader(config), "count")
    status = {"schema": STATUS_SCHEMA, "finished_at": clock().astimezone(SGT).replace(microsecond=0).isoformat(),
              "pairs_code": pairs_code, "pairs": pairs, "count_code": count_code, "count": count}
    summary = {"pairs_code": pairs_code, "count_code": count_code}
    try:
        folder(status_dir, config).write(status)
    except removals.StatusError as exc:
        return 1, {"status": "not_written", "code": exc.code, **summary}
    except Exception:  # noqa: BLE001 - as above
        return 1, {"status": "not_written", "code": "internal_error", **summary}
    return (0 if pairs_code == count_code == "ok" else 1), {"status": "written", **summary}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="#268: the weekly list of members to look at, codes and counts only")
    parser.add_argument("command", choices=("check-config", "run"))
    parser.add_argument("--config", required=True, help="the member sync's own live config (read only)")
    parser.add_argument("--status-dir", required=True, help="the Drive-synced folder that the daily health check reads")
    args = parser.parse_args(argv)
    if args.command == "check-config":
        # Reads only: the config and the folder, as a run checks them. No login, no ledger, nothing written.
        try:
            sync.load_config(args.config)
            WatchFolder(args.status_dir, args.config).check()
        except (dl.DirectLocalError, removals.StatusError) as exc:
            print(json.dumps({"status": "refused", "code": exc.code}))
            return 2
        print(json.dumps({"status": "ok"}))
        return 0
    code, summary = run(args.config, args.status_dir)
    print(json.dumps(summary, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
