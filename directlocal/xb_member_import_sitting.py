"""#268 row 55: one sitting of the AutoCount member import, with the member tools held.

``xb_member_sync.py import-sitting`` runs the import's calls (``backfill-members``) back to back
and holds three scheduled tools for the whole sitting: the member sync, the member core and the
member tags tool. Nobody has to switch a scheduled task off or on.

**How the hold works.** Each tool takes a lock on its own lock file before it does anything, and
a run that finds the lock taken stops with ``ledger_locked_by_another_owner`` (exit 2): nothing
read, nothing written. The sitting takes those same three locks. So:

* it works with the clones the tasks run today; no tool has to change;
* the locks belong to this process. Windows (and Linux) drops them the moment the process is
  gone: after a normal end, a stop, an error, a crash, a closed window or a power cut;
* it is not a stop file. ``STOP`` files are a person's; the sitting never makes, changes or
  removes one, and a tool a person stopped stays stopped after the sitting.

**When it ends.** After the last call of a dry run. After an applied sitting that created a
customer, or that needs a person, it keeps holding until the customers are checked
(``import-sitting-end``), at most ``check_minutes``. A stop file of the import ends it at any
point, before the next member. The calls end after ``minutes``. A sitting that hangs (for example
a click in its window that freezes the output) is ended by its own watchdog, which only ends this
process: the locks go with it.

**How to see it.** ``import-sitting-status`` reads ``import_sitting.json`` in the sync's state
root and checks the sitting's own lock, so a file left by a crash is shown as ``left_behind``,
never as a hold.

Only ``xb_directlocal`` is imported: the member sync's alert wrapper reads ``sitting_status`` too.
Codes, counts and times only: never a name, phone, email or MemberNo. The customers made are
counted from the ledger, so the number is right also when a call never gave its answer.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import xb_directlocal as dl

SITTING_LOCK_FILE = "import_sitting.lock"
SITTING_FILE = "import_sitting.json"
SITTING_END_FILE = "import_sitting.end"  # holds the id of the sitting to end
SITTING_SCHEMA = "xb.directlocal.member_import.sitting.v1"
SITTING_ID_RE = re.compile(r"^sitting-[0-9a-f]{32}$")
LOCK_BUSY = "ledger_locked_by_another_owner"  # xb_directlocal._OwnerLock

DEFAULT_MINUTES, MAX_MINUTES = 120, 240
DEFAULT_CHECK_MINUTES, MAX_CHECK_MINUTES = 60, 120
# The longest a scheduled run may take is 20 minutes (the tags task's own limit), so a run that
# is under way when the sitting starts is always over by then.
WAIT_MINUTES = 25
WATCHDOG_GRACE_MINUTES = 10
POLL_SECONDS = 2.0

PHASE_WAITING, PHASE_CALLS, PHASE_CHECKS, PHASE_ENDED = "waiting", "calls", "checks", "ended"
END_ASKED, END_STOP_FILE, END_TIME = "ended_by_command", "stop_file_present", "sitting_time_up"
# A call that ends with one of these is followed by the next one; any other word ends the calls.
NEXT_CALL_CODES = frozenset({"backfill_lookup_budget_reached", "backfill_max_reached"})
EXIT_OPERATOR, EXIT_REFUSED, EXIT_WATCHDOG = 3, 2, 4


@dataclass(frozen=True)
class HeldTool:
    """One scheduled tool the sitting holds: its private root, its ledger (read only, to be sure
    this is the right folder) and the lock file every run of it takes."""

    name: str
    root: Path
    ledger_file: str
    tool: str
    lock_file: str

    def check(self, binding: tuple[str, str, str]) -> None:
        """The ledger is this tool's, for the same book, store and shop. A lock in a wrong folder
        would hold nothing."""

        path = self.root / self.ledger_file
        if not path.is_file():
            raise dl.DirectLocalError(f"import_sitting_{self.name}_ledger_missing")
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
            try:
                conn.execute("PRAGMA query_only=ON")
                row = conn.execute("SELECT tool, autocount_book, store_gid, shop_domain FROM meta WHERE id = 1").fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            raise dl.DirectLocalError(f"import_sitting_{self.name}_ledger_unreadable") from None
        if row is None or tuple(row) != (self.tool, *binding):
            raise dl.DirectLocalError(f"import_sitting_{self.name}_ledger_binding_mismatch")

    def lock(self) -> Any:
        return dl._OwnerLock(self.root / self.lock_file)


def _is_running(root: Path) -> bool:
    """Whether a sitting's process is alive: it holds its own lock for its whole life."""

    path = Path(root) / SITTING_LOCK_FILE
    if not path.is_file():
        return False
    try:
        lock = dl._OwnerLock(path)
    except dl.DirectLocalError:
        return True
    lock.release()
    return False


def _read_record(root: Path) -> dict[str, Any] | None:
    try:
        value = json.loads((Path(root) / SITTING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    ok = isinstance(value, dict) and value.get("schema") == SITTING_SCHEMA and SITTING_ID_RE.fullmatch(str(value.get("sitting_id")))
    return value if ok else None


def sitting_status(root: Path) -> dict[str, Any]:
    """What a person (or the alert wrapper) needs to know, read only. ``holding`` is true only
    while a live sitting has all three tools; ``left_behind`` is a record whose process is gone
    without having said so (a crash or a closed window): nothing is held then."""

    record = _read_record(root)
    running = _is_running(root)
    phase = record["phase"] if record is not None else None
    return {
        "status": "ok", "running": running, "holding": running and phase in (PHASE_CALLS, PHASE_CHECKS),
        "left_behind": not running and record is not None and phase != PHASE_ENDED,
        "sitting": {key: record.get(key) for key in ("sitting_id", "mode", "phase", "started_at", "held_from", "hold_until", "ended_at", "reason",
                                                     "calls", "created")} if record is not None else None,
    }


def request_end(root: Path) -> dict[str, Any]:
    """Ask the running sitting to let the tools go: before the next member, or at once while it
    waits for the checks."""

    record = _read_record(root)
    if not _is_running(root) or record is None or record["phase"] == PHASE_ENDED:
        raise dl.DirectLocalError("import_sitting_not_running")
    (Path(root) / SITTING_END_FILE).write_text(record["sitting_id"], encoding="utf-8")
    return {"status": "ok", "sitting_id": record["sitting_id"], "end_requested": True}


def _arm_watchdog(seconds: float) -> threading.Timer:
    timer = threading.Timer(seconds, os._exit, args=(EXIT_WATCHDOG,))
    timer.daemon = True
    timer.start()
    return timer


class ImportSitting:
    """One sitting. ``open_ledger`` opens the sync's ledger (and so takes the sync's lock);
    ``run_call(ledger, remaining, stop_reason)`` runs one import call and returns its result
    (``remaining``: customers this sitting may still create, None for no limit).
    ``count_created(since)`` counts the customers in the ledger made from that time on."""

    def __init__(self, root: Path, tools: Sequence[HeldTool], *, open_ledger: Callable[[], Any],
                 run_call: Callable[[Any, int | None, Callable[[], str | None]], Mapping[str, Any]], emit: Callable[[Mapping[str, Any]], None],
                 stop_requested: Callable[[], bool], operator_stops: Sequence[str], count_created: Callable[[str], int],
                 clock: Callable[[], datetime] = dl.utc_now,
                 monotonic: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 arm_watchdog: Callable[[float], Any] = _arm_watchdog):
        self.root = Path(root)
        self.tools = tuple(tools)
        self.open_ledger = open_ledger
        self.run_call = run_call
        self.emit = emit
        self.stop_requested = stop_requested
        self.operator_stops = frozenset(operator_stops)
        self.count_created = count_created
        self.clock = clock
        self.monotonic = monotonic
        self.sleep = sleep
        self.arm_watchdog = arm_watchdog
        self.record: dict[str, Any] = {}
        self._releases: list[Callable[[], None]] = []
        self._calls_until = 0.0

    # -- the hold ---------------------------------------------------------------

    def _take(self, take: Callable[[], Any], refusal: str, wait_until: float) -> Any:
        """One lock, waiting for a run that is under way (at most ``WAIT_MINUTES`` in all)."""

        while True:
            try:
                return take()
            except dl.DirectLocalError as exc:
                if exc.code != LOCK_BUSY:
                    raise
            if self._asked_to_end() is not None:
                raise dl.DirectLocalError("import_sitting_ended_while_waiting")
            if self.monotonic() >= wait_until:
                raise dl.DirectLocalError(refusal)
            self.sleep(POLL_SECONDS)

    def _hold(self, *, mode: str, minutes: int, check_minutes: int) -> Any:
        """The sitting's own lock, then the three tools; the sync last, so it is held the shortest."""

        now = self.monotonic()
        # The status command holds the sitting's own lock for an instant when it looks: a few seconds' patience.
        own = self._take(lambda: dl._OwnerLock(self.root / SITTING_LOCK_FILE), "import_sitting_already_running", now + 3 * POLL_SECONDS)
        self._releases.append(own.release)
        self.record = {"schema": SITTING_SCHEMA, "sitting_id": f"sitting-{uuid.uuid4().hex}", "mode": mode, "phase": PHASE_WAITING,
                       "started_at": self._stamp(), "held_from": None, "hold_until": None, "ended_at": None, "reason": None,
                       "calls": 0, "created": 0}
        self._write_record()
        wait_until = now + WAIT_MINUTES * 60
        for tool in self.tools:
            self._releases.append(self._take(tool.lock, f"import_sitting_{tool.name}_busy", wait_until).release)
        ledger = self._take(self.open_ledger, "import_sitting_member_sync_busy", wait_until)
        self._releases.append(ledger.close)
        self._calls_until = self.monotonic() + minutes * 60
        self.record["held_from"] = self._stamp()
        self._phase(PHASE_CALLS, minutes + (check_minutes if mode == "apply" else 0))
        return ledger

    def _release(self) -> None:
        """Every lock, whatever happens to one of them."""

        while self._releases:
            try:
                self._releases.pop()()
            except Exception:  # noqa: BLE001 - the others must still go; the process end frees this one
                pass

    # -- the record -------------------------------------------------------------

    def _stamp(self, minutes: int = 0) -> str:
        return dl.ts(self.clock().astimezone(timezone.utc) + timedelta(minutes=minutes))

    def _write_record(self) -> None:
        temp = self.root / (SITTING_FILE + ".tmp")
        temp.write_text(json.dumps(self.record, sort_keys=True), encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(temp, self.root / SITTING_FILE)
                return
            except PermissionError:  # Windows: another process is reading it this instant
                if attempt == 4:
                    raise
                time.sleep(0.1)

    def _phase(self, phase: str, minutes: int) -> None:
        self.record.update(phase=phase, hold_until=self._stamp(minutes))
        self._write_record()
        self._say("holding" if phase == PHASE_CALLS else "held_for_checks")

    def _say(self, status: str) -> None:
        self.emit({"schema": SITTING_SCHEMA, "status": status, **{key: self.record[key] for key in (
            "sitting_id", "mode", "hold_until", "calls", "created", "reason")}})

    # -- the end ----------------------------------------------------------------

    def _asked_to_end(self) -> str | None:
        if self.stop_requested():
            return END_STOP_FILE
        try:
            asked = (self.root / SITTING_END_FILE).read_text(encoding="utf-8")
        except (OSError, ValueError):
            return None
        return END_ASKED if asked == self.record.get("sitting_id") else None  # another sitting's request is not ours

    def _stop_reason(self) -> str | None:
        """Read before every member of a call."""

        return self._asked_to_end() or (END_TIME if self.monotonic() >= self._calls_until else None)

    # -- the sitting ------------------------------------------------------------

    def _count(self) -> int:
        """The customers this sitting has made: nothing else makes one while it holds the sync."""

        self.record["created"] = None  # unknown, never 0, if the ledger cannot be read
        self.record["created"] = self.count_created(self.record["held_from"]) if self.record["mode"] == "apply" else 0
        return self.record["created"]

    def _calls(self, ledger: Any, total: int | None) -> tuple[str, int]:
        """The calls, until one has nothing to follow it: (why they ended, exit code)."""

        while True:
            reason = self._stop_reason()
            if reason is not None:
                return reason, 0
            remaining = None if total is None else total - self.record["created"]
            if remaining is not None and remaining <= 0:
                return "sitting_total_reached", 0
            before = self.record["created"]
            try:
                result = self.run_call(ledger, remaining, self._stop_reason)
                self.emit(result)
                self.record["calls"] += 1
                created = self._count() - before
            except dl.DirectLocalError as exc:
                self.emit({"status": "refused", "code": exc.code})
                self._try_count()
                return exc.code, EXIT_REFUSED
            self._write_record()
            stopped = result["stopped"]
            if stopped in self.operator_stops:
                return stopped, EXIT_OPERATOR
            if result["complete"]:
                return "complete", 0
            if stopped not in NEXT_CALL_CODES or (stopped == "backfill_max_reached" and created == 0):
                return stopped or "call_not_complete", 0

    def _try_count(self) -> None:
        try:
            self._count()
        except dl.DirectLocalError:
            pass  # shown as unknown

    def _wait_for_checks(self, minutes: int) -> str:
        until = self.monotonic() + minutes * 60
        self._phase(PHASE_CHECKS, minutes)
        while True:
            reason = self._asked_to_end()
            if reason is not None:
                return reason
            if self.monotonic() >= until:
                return "check_time_up"
            self.sleep(POLL_SECONDS)

    def run(self, *, mode: str, minutes: int = DEFAULT_MINUTES, check_minutes: int = DEFAULT_CHECK_MINUTES, total: int | None = None) -> int:
        """The whole sitting. The tools are let go on every way out."""

        watchdog = self.arm_watchdog((WAIT_MINUTES + minutes + check_minutes + WATCHDOG_GRACE_MINUTES) * 60)
        reason, held = "interrupted", False
        try:
            ledger = self._hold(mode=mode, minutes=minutes, check_minutes=check_minutes)
            held = True
            reason, code = self._calls(ledger, total)
            if mode == "apply" and (self.record["created"] != 0 or code):
                self.record["reason"] = reason
                reason = self._wait_for_checks(check_minutes)
            return code
        except dl.DirectLocalError as exc:
            reason = exc.code
            raise
        finally:
            self._end(reason, held)
            watchdog.cancel()

    def _end(self, reason: str, held: bool) -> None:
        try:
            if held:
                self._try_count()  # a call that an error or Ctrl+C cut off gave no answer
            if self.record:
                self.record.update(phase=PHASE_ENDED, reason=reason, hold_until=None, ended_at=self._stamp())
                self._write_record()
                (self.root / SITTING_END_FILE).unlink(missing_ok=True)
        except OSError:
            pass  # the locks decide, not the record: it then shows as left behind
        finally:
            self._release()
        if held:
            self._say("released")
