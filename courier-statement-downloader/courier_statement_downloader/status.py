"""StatusFile: the daily run's codes-only ``last_run_status.json`` (#342 S2).

After every daily run (command ``run``: the 09:30 task and the sign-in
console's check visit) the run writes one small JSON file into the state
folder, replacing the previous one in one step. The server's daily health
check (``scripts/xb_daily_health.py``, job ``courier_statements``) reads it
to catch a run that stopped, a sign-in the owner still has to make, a month
the portal no longer lists, or last month's statement still missing after
the 12th.

Closed shape, codes, counts and months only: no account, file name, path,
portal text, cookie or token. A run that could not use its state folder at
all writes nothing; the health check then sees the file grow old.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
from typing import Callable, Mapping

from .errors import CODES
from .files import KINDS, SGT

STATUS_SCHEMA = "xb.courier_statements.status.v1"
STATUS_FILENAME = "last_run_status.json"
STATUS_KEYS = ("schema", "finished_at", "action", "code", "exit", "keep_alive_only", "last_filed_month",
               "missed_months")
# What the daily run chose (run.due_action), or "latched" when it stopped at once on an open latch.
ACTIONS = ("none", "download", "keep_alive", "latched")
MISSED_MAX = 120


def newest_filed_month(filed: Mapping[str, list[str]]) -> str | None:
    """The newest month with every statement kind filed, or None."""

    complete = [month for month, kinds in filed.items() if all(kind in kinds for kind in KINDS)]
    return max(complete) if complete else None


def build_status(*, finished_at: datetime, action: str, code: str, keep_alive_only: bool,
                 last_filed_month: str | None, missed_months: int) -> dict[str, object]:
    if action not in ACTIONS or code not in CODES:
        raise ValueError("status value outside its closed list")
    return {
        "schema": STATUS_SCHEMA,
        "finished_at": finished_at.astimezone(SGT).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "action": action,
        "code": code,
        "exit": CODES[code][0],
        "keep_alive_only": bool(keep_alive_only),
        "last_filed_month": last_filed_month,
        "missed_months": max(0, min(int(missed_months), MISSED_MAX)),
    }


class StatusFile:
    """Owns ``<state_dir>/last_run_status.json``: written to a temporary name,
    then moved over the old file, so a reader never sees half a file."""

    def __init__(self, state_dir: Path, clock: Callable[[], datetime] | None = None) -> None:
        self.path = Path(state_dir) / STATUS_FILENAME
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def now(self) -> datetime:
        return self._clock()

    def write(self, status: Mapping[str, object]) -> None:
        """Raises OSError when the file cannot be written; the caller keeps the run's own result."""

        temp = self.path.with_name("." + secrets.token_hex(8) + ".status.tmp")
        try:
            with open(temp, "x", encoding="utf-8") as handle:
                json.dump(dict(status), handle, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self.path)
        finally:
            try:
                temp.unlink()
            except OSError:
                pass
