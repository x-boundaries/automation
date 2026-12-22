"""#325 row 3: a VM job's run with a codes-only "did it run?" status file for the daily health check.

The member sync, member core, member tags and XT till status tasks on the AC2 VM send an error email
only when a run starts and fails. A task that is disabled, stuck or never starts sends nothing. So
each of these tasks runs this file in place of its own tool (same interpreter, same config), and this
file leaves one closed ``last_run_status.json`` in a Drive-synced folder after every run. The daily
health check on the server PC reads it and WARNs when it grows old (``docs/daily_health_check.md``).

It reuses the member removals status pattern (``xb_member_removals_status.py``): the same child run,
the same result codes and the same Drive-safe in-place writer (``StatusFolder``). Each job's answer is
read by that tool's own output contract (``judge_run`` below; JOBS names the words): the member sync
says ``completed`` or ``completed_with_alerts``, the member core, member tags and XT till status say
``ok``, and only the XT till status says ``busy`` (exit 0: another command of the tool, for example an
``add-use`` by hand or one that hangs, held its ledger, so nothing was done, #508; the hourly run of the
hour before is stopped long before the next one starts). Usage (the installers build this exact argument list)::

    xb_task_run_status.py <job> --config <live config> --status-dir <folder> [--mode observe|apply]

It:

1. runs the job's own tool (JOBS below, a closed table: the job name picks the script and its
   command, nothing else can be run) as a child process and passes its output through unchanged;
2. stops that child after the job's ``timeout`` seconds, before the task's own time limit, so a long run
   ends the way the task limit ended it before, and the run is reported;
3. writes ``last_run_status.json`` into the status folder in place (never by a rename);
4. exits with the child's own exit code (1 when the run had to be stopped or could not start), so
   the task's last result means what it meant before.

The status file can never stop or change the run: the run goes first, and a missing or refused folder
or a failed write only changes the one status line this file writes to stderr. The folder must exist
and must not be inside any ``*state_root`` folder named in the config (the private ledgers).

The status file (schema ``xb.directlocal.task_run.status.v1``; the shared example is
``tests/fixtures/task_run_status.fake.fixture``) holds, in this order: ``schema``, ``job``,
``finished_at`` (Singapore time, ISO 8601 with offset), ``mode`` (``run`` for the member sync, else
``observe`` or ``apply``), ``result`` (one of RESULTS: the removals wrapper's, plus ``busy``), ``exit``,
``refusal_code`` (the closed code of a refused run, else null), ``run_stopped`` (the run's own
stop code, else null) and ``busy_since`` (a ``busy`` run only, else null: when the first of the busy runs in
a row finished, carried over from the last status file, so the health check sees how long the ledger has
been held). Closed codes only: never a MemberNo, a name, a phone, a customer reference or
a path.

Standard library, plus the removals status wrapper (its sibling) and, only to write the file, the
exporters' Drive-safe writer from ``scripts/``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, TextIO

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import xb_member_removals_status as removals  # noqa: E402  (the shared pattern: judge_run, StatusFolder)

STATUS_SCHEMA = "xb.directlocal.task_run.status.v1"
STATUS_KEYS = ("schema", "job", "finished_at", "mode", "result", "exit", "refusal_code", "run_stopped", "busy_since")
# The removals wrapper's results, plus "busy": an XT till status run that found another command holding its
# ledger and did nothing (exit 0). It is not a failed run; the next hourly run tries again.
RESULTS = (*removals.RESULTS, "busy")
STATE_ROOT_SUFFIX = "state_root"
WRITE_STATUSES = ("written", "status_dir_invalid", "write_failed", "internal_error")


class Job:
    """One VM job: the script it runs (a sibling file), the modes it takes, how long a run may take and the
    tool's own words in its last JSON line. ``timeout`` leaves 15 to 60 seconds before the task's own
    ExecutionTimeLimit for the status write. ``completed`` holds the ``status`` values of a finished run (exit
    0 or 3), ``busy`` those of a run that found its ledger held (exit 0 only); any other word is
    no answer (default-deny)."""

    def __init__(self, name: str, script: str, modes: tuple[str, ...], timeout: int, task_limit: int, *,
                 completed: tuple[str, ...] = ("ok",), busy: tuple[str, ...] = ()) -> None:
        self.name = name
        self.script = HERE / script
        self.modes = modes
        self.timeout = timeout
        self.task_limit = task_limit
        self.completed = completed
        self.busy = busy

    def argv(self, python: str, mode: str, config: str) -> list[str]:
        if mode == "run":  # the member sync: through its errors-only alert wrapper, as the task ran it before
            return [python, str(self.script), "run", "--config", config, "--direction", "both"]
        return [python, str(self.script), mode, "--config", config]


JOBS: dict[str, Job] = {
    # \XB\XB-MemberSync, every 15 min, PT10M. Its alert wrapper stops the sync at 520 s and then reads a
    # digest (30 s) and posts (at most 20 s), or reads the missed matches and posts twice: all done by 570 s.
    # So this child gets 585 s: 15 s of room for it, and 15 s for the status write before 600 s.
    # The alert wrapper passes the sync's run summary through: "completed" or "completed_with_alerts".
    "member_sync": Job("member_sync", "xb_member_sync_alert.py", ("run",), 585, 600,
                       completed=("completed", "completed_with_alerts")),
    # \XB\XB-MemberBenefits (the member core), every 15 min, PT10M.
    "member_core": Job("member_core", "xb_member_benefits.py", ("observe", "apply"), 560, 600),
    # \XB\XB-MemberTags, every 1 to 4 h, PT20M.
    "member_tags": Job("member_tags", "xb_member_tags.py", ("observe", "apply"), 1140, 1200),
    # \XB\XB-XtTillStatus, hourly 10:20 to 22:20, PT15M. It prints "busy" (exit 0) when another
    # command holds the ledger (#508); its own run of the hour before was stopped at the latest after 15 min.
    "xt_till_status": Job("xt_till_status", "xb_xt_till_status.py", ("observe", "apply"), 840, 900, busy=("busy",)),
}


def judge_run(job: Job, exit_code: int | None, answer: Any, *, started: bool = True) -> dict[str, Any]:
    """{result, exit, refusal_code, run_stopped} of one run, reading the answer by the job's own words. The
    removals reader judges everything else alike (refused, crashed, stopped at the limit, not started)."""

    status = answer.get("status") if isinstance(answer, dict) else None
    if started and exit_code == 0 and status in job.busy:
        return {"result": "busy", "exit": 0, "refusal_code": None, "run_stopped": None}
    if exit_code in (0, 3):
        # The removals reader's word for a finished run is "ok"; give it only this tool's own finished words.
        finished = status in job.completed
        answer = {"status": "ok", "stopped": answer.get("stopped")} if finished else None
    return removals.judge_run(exit_code, answer, started=started)


def check_status(status: Any) -> None:
    """The closed status-file contract (the daily health check reads the same shape)."""

    require = removals._require
    require(isinstance(status, dict) and list(status) == list(STATUS_KEYS), "status_keys_invalid")
    require(status["schema"] == STATUS_SCHEMA, "status_schema_invalid")
    require(status["job"] in JOBS, "status_job_invalid")
    require(isinstance(status["finished_at"], str) and removals.FINISHED_RE.fullmatch(status["finished_at"]) is not None,
            "status_finished_at_invalid")
    require(status["mode"] in JOBS[status["job"]].modes, "status_mode_invalid")
    require(status["result"] in RESULTS, "status_result_invalid")
    require(status["result"] != "busy" or (JOBS[status["job"]].busy and status["exit"] == 0), "status_result_invalid")
    exit_code = status["exit"]
    require(isinstance(exit_code, int) and not isinstance(exit_code, bool)
            and removals.EXIT_CODE_MIN <= exit_code <= removals.EXIT_CODE_MAX, "status_exit_invalid")
    require((exit_code == 2) == (status["result"] == "refused"), "status_exit_invalid")
    refusal = status["refusal_code"]
    require((refusal is not None) == (status["result"] == "refused"), "status_refusal_invalid")
    require(refusal is None or removals._is_code(refusal), "status_refusal_invalid")
    stopped = status["run_stopped"]
    require(stopped is None or (status["result"] in ("completed", "completed_with_alerts") and removals._is_code(stopped)),
            "status_run_stopped_invalid")
    since = status["busy_since"]
    require((since is not None) == (status["result"] == "busy"), "status_busy_since_invalid")
    require(since is None or (isinstance(since, str) and removals.FINISHED_RE.fullmatch(since) is not None
                              and _is_time(since) and since <= status["finished_at"]), "status_busy_since_invalid")


def _is_time(text: str) -> bool:
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return True


def build_status(*, job: str, finished: datetime, mode: str, run: Mapping[str, Any],
                 last: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The status of one run. ``last`` is the status file of the run before (checked, or None): while it was
    busy too, a busy run keeps its ``busy_since``, unless that is ahead of this run's clock."""

    finished_at = finished.astimezone(removals.SGT).replace(microsecond=0).isoformat()
    busy_since = None
    if run["result"] == "busy":
        carried = last["busy_since"] if last is not None and last["job"] == job else None
        busy_since = carried if carried is not None and carried <= finished_at else finished_at
    status = {
        "schema": STATUS_SCHEMA, "job": job, "finished_at": finished_at,
        "mode": mode, "result": run["result"], "exit": run["exit"], "refusal_code": run["refusal_code"],
        "run_stopped": run["run_stopped"], "busy_since": busy_since,
    }
    check_status(status)
    return status


def state_roots(config: str | Path) -> list[Path] | None:
    """Every ``*state_root`` folder the config names (read only), or None when the config cannot be read."""

    try:
        value = json.loads(Path(config).read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    roots = []
    for key, root in value.items():
        if isinstance(key, str) and key.endswith(STATE_ROOT_SUFFIX) and isinstance(root, str) and root:
            try:
                roots.append(Path(root).resolve())
            except (OSError, ValueError):
                return None
    return roots


class TaskStatusFolder(removals.StatusFolder):
    """The removals writer (verified temp, then the same bytes into the existing file; never a rename),
    with this file's contract, checked against every state root of the config. A config that cannot be
    read refuses the folder (default-deny): the run itself already went first."""

    def check(self) -> Path:
        removals._require(self.folder.is_absolute() and self.folder.is_dir(), "status_dir_invalid")
        resolved = self.folder.resolve()
        roots = state_roots(self.config)
        removals._require(roots is not None, "status_dir_invalid")
        for root in roots:
            removals._require(not (resolved == root or root in resolved.parents), "status_dir_invalid")
        return resolved

    def check_contract(self, status: Mapping[str, Any]) -> None:
        check_status(status)

    def last(self) -> dict[str, Any] | None:
        """The status file as the run before left it, or None when there is none or it is not this contract."""

        try:
            status = json.loads((self.folder / removals.STATUS_NAME).read_bytes().decode("utf-8"))
            check_status(status)
        except (OSError, ValueError, RecursionError, removals.StatusError):
            return None
        return status


Runner = Callable[[list[str], int], "tuple[int | None, str, str]"]


class TaskRunStatus:
    """One scheduled run: the job's tool first, then the status file. The child's output and exit code are
    passed through whatever happens to the status file."""

    def __init__(self, *, runner: Runner = removals.run_child, clock: Callable[[], datetime] | None = None,
                 folder_factory: Callable[[str, str], TaskStatusFolder] = TaskStatusFolder,
                 stdout: TextIO | None = None, stderr: TextIO | None = None, python: str | None = None) -> None:
        self.runner = runner
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.folder_factory = folder_factory
        self.stdout = stdout or sys.stdout
        self.stderr = stderr or sys.stderr
        self.python = python or sys.executable

    def run(self, job_name: str, config: str, *, mode: str, status_dir: str) -> int:
        job = JOBS[job_name]
        started = True
        try:
            exit_code, out, err = self.runner(job.argv(self.python, mode, config), job.timeout)
        except (OSError, subprocess.SubprocessError, ValueError):
            started, exit_code, out, err = False, None, "", ""
        self.stdout.write(out)
        self.stderr.write(err)
        judged = judge_run(job, exit_code, removals.last_json(out), started=started)
        try:
            folder = self.folder_factory(status_dir, config)
            folder.write(build_status(job=job_name, finished=self.clock(), mode=mode, run=judged, last=folder.last()))
            line = "written"
        except removals.StatusError as exc:
            line = exc.code if exc.code in WRITE_STATUSES else "internal_error"
        except Exception:  # noqa: BLE001 - a status bug must never change the run's result
            line = "internal_error"
        self.stderr.write(json.dumps({"task_run_status": line}, sort_keys=True) + "\n")
        return judged["exit"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="#325 a VM job's run with a codes-only status file for the daily health check")
    parser.add_argument("job", choices=tuple(JOBS))
    parser.add_argument("--config", required=True, help="the job's own config (passed to its tool unchanged)")
    parser.add_argument("--status-dir", required=True, help="the Drive-synced folder that gets last_run_status.json")
    parser.add_argument("--mode", default=None, help="observe or apply (member core, tags, XT till status); none for the member sync")
    args = parser.parse_args(argv)
    job = JOBS[args.job]
    mode = args.mode if args.mode is not None else job.modes[0]
    if mode not in job.modes:
        parser.error("mode %s is not one of %s for %s" % (mode, ", ".join(job.modes), args.job))
    return TaskRunStatus().run(args.job, args.config, mode=mode, status_dir=args.status_dir)


if __name__ == "__main__":
    raise SystemExit(main())
