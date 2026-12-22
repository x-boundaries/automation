"""#268 slice E: the member removals run with a codes-only status file for the daily health check.

The scheduled task ``\\XB\\XB-MemberRemovals`` runs this file in place of ``xb_member_removals.py``,
with the same arguments plus ``--status-dir`` (``scheduled --config <live config> --status-dir
<folder> [--apply]``). It:

1. runs ``xb_member_removals.py scheduled [--apply]`` (the sibling file, unchanged) as a child
   process with the same interpreter and config, and passes its output through unchanged;
2. stops that child after RUN_TIMEOUT_SECONDS, before the task's own 10-minute limit, so a long
   run ends the way the task limit ended it before (an open write stays UNCERTAIN and the next
   write run refuses until ``resolve``; nothing is re-sent), and the run is reported;
3. runs ``xb_member_removals.py digest --hours 24`` (read only: no lock, no login, no write) and
   ``check-config`` (no login, no ledger) for the two write switches;
4. writes ``last_run_status.json`` into the status folder in place, never by a rename (a verified
   temp file, then the same bytes into the existing file; see ``StatusFolder``). The daily
   health check on the server PC reads it through Drive, as it reads the stock and AR/AP
   exports' status files. Closed keys and codes and counts only: never a MemberNo (full or
   masked), a keyed ``r-``/``m-``/``o-`` ref, a name or a path;
5. exits with the removals tool's own exit code (1 when the run had to be stopped or could not
   start), so the task's last result means what it meant before.

The status file can never stop or change the removals run: the run goes first, whatever the
status folder is, and a missing or refused folder or a failed write only changes the one status
line this file writes to stderr. The folder must exist and must not be inside the removals state
root (the private ledger folder).

The status file (schema ``xb.directlocal.member_removals.status.v1``; the shared example is
``tests/fixtures/member_removals_status.fake.fixture``) holds, in this order:

- ``schema``, ``finished_at`` (Singapore time, ISO 8601 with offset), ``mode`` (observe or apply);
- ``expire_write_enabled``, ``revoke_write_enabled``: the switches from ``check-config``, or null
  when it refused or did not answer;
- ``result``: one of RESULTS (below); ``exit``: this file's own exit code;
- ``refusal_code``: the closed code of a refused run (``unreadable_refusal`` when the answer had
  none), else null;
- ``run_stopped``: the run's own stop code (for example ``stop_file_present``, ``writer_busy``,
  ``uncertain:writer_timeout_exit_unconfirmed``), else null;
- ``digest_ok``: whether the 24-hour digest answered. When false the four digest blocks are null:
  ``runs_24h`` {completed, unfinished}; ``removals_24h`` {expired, revoked, restored};
  ``open`` {uncertain, held}; ``alerts_24h``: every code of ALERT_CODES plus ``unknown``, each a
  count of new cases in the last 24 hours. A per-member alert counts the members it named (the
  tool raises it once per member and problem); any other alert counts the runs that raised it.
  An alert code not in ALERT_CODES is counted under ``unknown`` (default-deny).

Standard library, plus the exporters' Drive-safe writer from ``scripts/`` (loaded only to write the
status file).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, TextIO

HERE = Path(__file__).resolve().parent
ENGINE_SCRIPT = HERE / "xb_member_removals.py"
SCRIPTS = HERE.parent / "scripts"  # holds the exporters' Drive-safe writer (see drive_writer)

STATUS_SCHEMA = "xb.directlocal.member_removals.status.v1"
STATUS_NAME = "last_run_status.json"
TEMP_TAG = "write"  # the writer's temp is ".last_run_status.json.write.tmp" beside the file
SGT = timezone(timedelta(hours=8))

# The task stops a run at 10 minutes (PT10M). The child is stopped first, and the digest and
# check-config still fit before the task limit: 520 + 30 + 20 = 570 seconds.
RUN_TIMEOUT_SECONDS = 520
DIGEST_TIMEOUT_SECONDS = 30
CHECK_TIMEOUT_SECONDS = 20
DIGEST_HOURS = 24
EXIT_STOPPED = 1  # stopped at RUN_TIMEOUT_SECONDS, or the child could not start: "operator must look"

RESULTS = (
    "completed",              # exit 0 with the tool's result line
    "completed_with_alerts",  # exit 3 with the tool's result line
    "refused",                # exit 2: refused before any write, or stopped by an AutoCount bridge failure
    "stopped_at_limit",       # stopped after RUN_TIMEOUT_SECONDS
    "no_answer",              # exit 0 or 3 without the tool's result line
    "crashed",                # any other exit code (an unexpected error)
    "not_started",            # the child could not be started
)

# The alerts the removals tool raises in a scheduled run, by kind (closed lists; the tool's own
# codes, pinned against its source by a test). The daily health check decides what each means.
NEEDS_PERSON_ALERTS = (
    "expiry_unreadable", "member_no_unsupported", "active_flag_unexpected", "revoke_needs_person",
    "revoke_member_changed", "revoke_link_voided", "refund_on_extend", "removal_held_released",
)
RUN_PROBLEM_ALERTS = ("clock_mismatch", "member_reads_capped", "writer_busy_again")
WRITE_ALERTS = ("write_uncertain", "write_held", "restore_uncertain", "restore_held")
SURGE_ALERTS = ("removal_surge",)
ALERT_CODES = NEEDS_PERSON_ALERTS + RUN_PROBLEM_ALERTS + WRITE_ALERTS + SURGE_ALERTS
# Alerts raised once per member and problem, each carrying a keyed ref in the digest: counted per
# member (the digest's alert refs). Every other code is counted per run.
PER_MEMBER_ALERTS = NEEDS_PERSON_ALERTS + WRITE_ALERTS
UNKNOWN_ALERT = "unknown"

STATUS_KEYS = ("schema", "finished_at", "mode", "expire_write_enabled", "revoke_write_enabled", "result", "exit",
               "refusal_code", "run_stopped", "digest_ok", "runs_24h", "removals_24h", "open", "alerts_24h")
RUNS_KEYS = ("completed", "unfinished")
REMOVALS_KEYS = ("expired", "revoked", "restored")
OPEN_KEYS = ("uncertain", "held")
ALERTS_KEYS = ALERT_CODES + (UNKNOWN_ALERT,)
UNREADABLE_REFUSAL = "unreadable_refusal"
UNREADABLE_STOP = "unreadable_stop"
# The removals tool's own code rule (closed codes, a bridge code may carry ":<detail code>").
CODE_RE = re.compile(r"^[a-z0-9_:.-]{1,80}$")
DIGITS_RE = re.compile(r"[0-9]{4}")
FINISHED_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")
COUNT_MAX = 10 ** 6
EXIT_CODE_MIN, EXIT_CODE_MAX = -(2 ** 31), 2 ** 32 - 1

# The one status line on stderr (closed values).
WRITE_STATUSES = ("written", "status_dir_invalid", "write_failed", "internal_error")


class StatusError(Exception):
    """A refusal with a fixed code (never a path or value)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise StatusError(code)


# --------------------------------------------------------------------------------------------
# Reading the removals tool's answers (pure)
# --------------------------------------------------------------------------------------------

def last_json(text: str) -> Any:
    """The last JSON object line of a child's output, or None."""

    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except (ValueError, RecursionError):
                return None
    return None


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= COUNT_MAX else 0


def _is_code(value: Any) -> bool:
    """A closed code. A run of 4 or more digits is never one (it could be part of a MemberNo); the
    removals tool's own codes have none."""

    return isinstance(value, str) and CODE_RE.fullmatch(value) is not None and DIGITS_RE.search(value) is None


def _code(value: Any, fallback: str) -> str:
    return value if _is_code(value) else fallback


def judge_run(exit_code: int | None, answer: Any, *, started: bool = True) -> dict[str, Any]:
    """{result, exit, refusal_code, run_stopped} of one ``scheduled`` child."""

    if not started:
        return {"result": "not_started", "exit": EXIT_STOPPED, "refusal_code": None, "run_stopped": None}
    if exit_code is None:
        return {"result": "stopped_at_limit", "exit": EXIT_STOPPED, "refusal_code": None, "run_stopped": None}
    exit_value = exit_code if EXIT_CODE_MIN <= exit_code <= EXIT_CODE_MAX else EXIT_STOPPED
    if exit_code == 2:
        refusal = answer.get("code") if isinstance(answer, dict) and answer.get("status") == "refused" else None
        return {"result": "refused", "exit": 2, "refusal_code": _code(refusal, UNREADABLE_REFUSAL), "run_stopped": None}
    if exit_code not in (0, 3):
        return {"result": "crashed", "exit": exit_value, "refusal_code": None, "run_stopped": None}
    if not isinstance(answer, dict) or answer.get("status") != "ok":
        return {"result": "no_answer", "exit": exit_code, "refusal_code": None, "run_stopped": None}
    stopped = answer.get("stopped")
    return {"result": "completed" if exit_code == 0 else "completed_with_alerts", "exit": exit_code, "refusal_code": None,
            "run_stopped": None if stopped is None else _code(stopped, UNREADABLE_STOP)}


def switches_view(answer: Any) -> dict[str, Any]:
    """The two write switches from ``check-config``, or null each when it did not answer ok."""

    ok = isinstance(answer, dict) and answer.get("status") == "ok"
    view = {}
    for key in ("expire_write_enabled", "revoke_write_enabled"):
        value = answer.get(key) if ok else None
        view[key] = value if isinstance(value, bool) else None
    return view


def digest_view(digest: Any) -> dict[str, Any]:
    """The four digest blocks from ``digest --hours 24``, or digest_ok false and null blocks."""

    if not isinstance(digest, dict) or digest.get("status") != "ok":
        return {"digest_ok": False, "runs_24h": None, "removals_24h": None, "open": None, "alerts_24h": None}
    runs = digest.get("runs") if isinstance(digest.get("runs"), dict) else {}
    window = digest.get("window") if isinstance(digest.get("window"), dict) else {}
    open_ = digest.get("open") if isinstance(digest.get("open"), dict) else {}
    run_counts = digest.get("alerts") if isinstance(digest.get("alerts"), dict) else {}
    refs = digest.get("alert_refs") if isinstance(digest.get("alert_refs"), list) else []
    member_counts: dict[str, int] = {}
    for entry in refs:
        code = entry.get("code") if isinstance(entry, dict) else None
        if isinstance(code, str):
            member_counts[code] = member_counts.get(code, 0) + 1
    alerts = {key: 0 for key in ALERTS_KEYS}
    for code, number in run_counts.items():
        if not isinstance(code, str):
            continue
        number = _count(number)
        if code in PER_MEMBER_ALERTS:
            number = max(number, member_counts.get(code, 0))
        key = code if code in ALERT_CODES else UNKNOWN_ALERT
        alerts[key] = min(alerts[key] + number, COUNT_MAX)
    return {
        "digest_ok": True,
        "runs_24h": {"completed": _count(runs.get("completed")), "unfinished": _count(runs.get("unfinished"))},
        "removals_24h": {key: _count(window.get(key)) for key in REMOVALS_KEYS},
        "open": {"uncertain": _count(open_.get("uncertain_writes")), "held": _count(open_.get("held_writes"))},
        "alerts_24h": alerts,
    }


def build_status(*, finished: datetime, apply: bool, run: Mapping[str, Any], switches: Mapping[str, Any],
                 digest: Mapping[str, Any]) -> dict[str, Any]:
    status = {
        "schema": STATUS_SCHEMA,
        "finished_at": finished.astimezone(SGT).replace(microsecond=0).isoformat(),
        "mode": "apply" if apply else "observe",
        "expire_write_enabled": switches["expire_write_enabled"],
        "revoke_write_enabled": switches["revoke_write_enabled"],
        "result": run["result"], "exit": run["exit"], "refusal_code": run["refusal_code"], "run_stopped": run["run_stopped"],
        "digest_ok": digest["digest_ok"], "runs_24h": digest["runs_24h"], "removals_24h": digest["removals_24h"],
        "open": digest["open"], "alerts_24h": digest["alerts_24h"],
    }
    check_status(status)
    return status


def _counts_block(value: Any, keys: tuple[str, ...], code: str) -> None:
    _require(isinstance(value, dict) and list(value) == list(keys), code)
    _require(all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= COUNT_MAX for n in value.values()), code)


def check_status(status: Any) -> None:
    """The closed status-file contract (the daily health check reads the same shape)."""

    _require(isinstance(status, dict) and list(status) == list(STATUS_KEYS), "status_keys_invalid")
    _require(status["schema"] == STATUS_SCHEMA, "status_schema_invalid")
    _require(isinstance(status["finished_at"], str) and FINISHED_RE.fullmatch(status["finished_at"]) is not None,
             "status_finished_at_invalid")
    _require(status["mode"] in ("observe", "apply"), "status_mode_invalid")
    for key in ("expire_write_enabled", "revoke_write_enabled"):
        _require(status[key] is None or isinstance(status[key], bool), "status_switch_invalid")
    _require(status["result"] in RESULTS, "status_result_invalid")
    exit_code = status["exit"]
    _require(isinstance(exit_code, int) and not isinstance(exit_code, bool) and EXIT_CODE_MIN <= exit_code <= EXIT_CODE_MAX,
             "status_exit_invalid")
    _require((exit_code == 2) == (status["result"] == "refused"), "status_exit_invalid")
    refusal = status["refusal_code"]
    _require((refusal is not None) == (status["result"] == "refused"), "status_refusal_invalid")
    _require(refusal is None or _is_code(refusal), "status_refusal_invalid")
    stopped = status["run_stopped"]
    _require(stopped is None or (status["result"] in ("completed", "completed_with_alerts") and _is_code(stopped)),
             "status_run_stopped_invalid")
    _require(isinstance(status["digest_ok"], bool), "status_digest_ok_invalid")
    blocks = (("runs_24h", RUNS_KEYS), ("removals_24h", REMOVALS_KEYS), ("open", OPEN_KEYS), ("alerts_24h", ALERTS_KEYS))
    for key, keys in blocks:
        if status["digest_ok"]:
            _counts_block(status[key], keys, "status_%s_invalid" % key)
        else:
            _require(status[key] is None, "status_%s_invalid" % key)


# --------------------------------------------------------------------------------------------
# The status folder
# --------------------------------------------------------------------------------------------

def removals_state_root(config: str | Path) -> Path | None:
    """The removals config's ``state_root`` (read only), or None when it cannot be read."""

    try:
        root = json.loads(Path(config).read_bytes().decode("utf-8"))["state_root"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    if not isinstance(root, str) or root == "":
        return None
    try:
        return Path(root).resolve()
    except (OSError, ValueError):
        return None


def drive_writer() -> Any:
    """The exporters' Drive-safe writer (``scripts/autocount_stock_balance_hourly.py``:
    ``publish_verified``), loaded only when the status file is written, so a problem loading it can
    never stop the removals run: it only gives the ``internal_error`` status line."""

    if str(SCRIPTS) not in sys.path:
        sys.path.append(str(SCRIPTS))
    import autocount_stock_balance_hourly as stock

    return stock


class StatusFolder:
    """Owns the status folder: checked before every write, written in place only (never a rename).

    The folder is a Drive for desktop folder, and Drive keeps every file a rename replaces as a
    parentless numbered copy in the My Drive root (#117, 6 Dec 2026). So the file goes through the
    exporters' ``publish_verified``: a temp beside it that must re-read to the bytes' hash, then the
    same bytes written into the existing file (open for update, truncate, fsync: the same file and
    Drive file ID), re-read to the hash, then the temp removed. Any failure removes the temp; a
    failure before the target write leaves the old file as it was."""

    def __init__(self, folder: str | Path, config: str | Path) -> None:
        self.folder = Path(folder)
        self.config = config

    def check(self) -> Path:
        """The folder must be an existing absolute folder outside the removals state root."""

        _require(self.folder.is_absolute() and self.folder.is_dir(), "status_dir_invalid")
        resolved = self.folder.resolve()
        root = removals_state_root(self.config)
        _require(root is None or not (resolved == root or root in resolved.parents), "status_dir_invalid")
        return resolved

    def check_contract(self, status: Mapping[str, Any]) -> None:
        """The status-file contract this folder writes (#325: the generic task-run wrapper reuses this
        writer with its own contract)."""

        check_status(status)

    def write(self, status: Mapping[str, Any]) -> None:
        self.check_contract(status)
        folder = self.check()
        writer = drive_writer()
        target = folder / STATUS_NAME
        temp = folder / (".%s.%s.tmp" % (STATUS_NAME, TEMP_TAG))
        data = (json.dumps(status, indent=2) + "\n").encode("utf-8")
        try:
            temp.unlink(missing_ok=True)  # a temp left by a run stopped mid-write would block the exclusive create
            writer.publish_verified(target, data, TEMP_TAG)
        except OSError:
            raise StatusError("write_failed") from None


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------

def run_child(argv: list[str], timeout: int) -> tuple[int | None, str, str]:
    """One child, no shell. Returns (exit code or None when stopped at the timeout, stdout, stderr).
    On a timeout the child is stopped (TerminateProcess on Windows, as the task limit did)."""

    try:
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              shell=False, check=False)
    except subprocess.TimeoutExpired as exc:
        return None, _text(exc.stdout), _text(exc.stderr)
    return done.returncode, done.stdout or "", done.stderr or ""


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value or ""


Runner = Callable[[list[str], int], "tuple[int | None, str, str]"]


class RemovalsStatusRun:
    """One scheduled run: the removals child first, then the read-only answers, then the status
    file. The child's output and exit code are passed through whatever happens to the status file."""

    def __init__(self, *, runner: Runner = run_child, clock: Callable[[], datetime] | None = None,
                 folder_factory: Callable[[str, str], StatusFolder] = StatusFolder,
                 stdout: TextIO | None = None, stderr: TextIO | None = None, python: str | None = None) -> None:
        self.runner = runner
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.folder_factory = folder_factory
        self.stdout = stdout or sys.stdout
        self.stderr = stderr or sys.stderr
        self.python = python or sys.executable

    def engine_argv(self, command: str, config: str, *extra: str) -> list[str]:
        return [self.python, str(ENGINE_SCRIPT), command, "--config", config, *extra]

    def _answer(self, argv: list[str], timeout: int) -> Any:
        """A read-only child's last JSON line when it exits 0, else None. Its output is not shown."""

        try:
            code, out, _ = self.runner(argv, timeout)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        return last_json(out) if code == 0 else None

    def run(self, config: str, *, apply: bool, status_dir: str) -> int:
        argv = self.engine_argv("scheduled", config, *(["--apply"] if apply else []))
        started = True
        try:
            exit_code, out, err = self.runner(argv, RUN_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError, ValueError):
            started, exit_code, out, err = False, None, "", ""
        self.stdout.write(out)
        self.stderr.write(err)
        judged = judge_run(exit_code, last_json(out), started=started)
        try:
            digest = digest_view(self._answer(self.engine_argv("digest", config, "--hours", str(DIGEST_HOURS)), DIGEST_TIMEOUT_SECONDS))
            switches = switches_view(self._answer(self.engine_argv("check-config", config), CHECK_TIMEOUT_SECONDS))
            status = build_status(finished=self.clock(), apply=apply, run=judged, switches=switches, digest=digest)
            self.folder_factory(status_dir, config).write(status)
            line = "written"
        except StatusError as exc:
            line = exc.code if exc.code in WRITE_STATUSES else "internal_error"
        except Exception:  # noqa: BLE001 - a status bug must never change the removals result
            line = "internal_error"
        self.stderr.write(json.dumps({"member_removals_status": line}, sort_keys=True) + "\n")
        return judged["exit"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="#268 member removals run with a codes-only status file for the daily health check")
    parser.add_argument("command", choices=("scheduled",))
    parser.add_argument("--config", required=True, help="the removals config (passed to xb_member_removals.py unchanged)")
    parser.add_argument("--status-dir", required=True, help="the Drive-synced folder that gets last_run_status.json")
    parser.add_argument("--apply", action="store_true", help="passed to xb_member_removals.py scheduled (needs a write switch)")
    args = parser.parse_args(argv)
    return RemovalsStatusRun().run(args.config, apply=args.apply, status_dir=args.status_dir)


if __name__ == "__main__":
    raise SystemExit(main())
