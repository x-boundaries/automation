"""StatementStore: local state, no-replace staging and the single-run lock.

State lives in SQLite in the private state folder. Staged files are written
to a temporary name and then hard-linked to their final name, which fails if
the name exists, so a filed statement is never overwritten. A second copy of a
month with different bytes is kept under ``_review`` and reported as
LL_DUPLICATE_CONFLICT.

Session state (times, codes and counts only, never a token):

* ``session_events``: each person's sign-in and each latch. The bot is latched
  while the newest event is a latch: every run then exits at once with that
  code, with no browser, until a new sign-in is recorded.
* ``alerts``: the one email of a latch (outcome sent, send_failed, disabled or shown;
  ``pending`` is written just before a send, so a crash mid-send is retried,
  and ``shown`` by the sign-in console, so the next daily run still emails).
* ``runs``: each run's day, action, code and whether the portal was opened and
  answered with a live session (``alive``), for the keep-alive spacing.
* ``refused_requests``: for a run the guard stopped, each request that stopped
  it: method, host, path shape and query keys, never a value or a body.
* ``copies``: for each shared drive folder (named by a hash of its path), which
  filed statement is there, or why the last try failed and whether its one
  alert went out (see drive_copy.py).

The ``attempts`` table of the old password-login version is left untouched in
an existing state file and no longer written.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
from typing import Iterable, Mapping

from .errors import CourierError
from .guard import STOP_SHAPE_KEYS, kept_shape

LOCK_FILENAME = "courier.run.lock"
STATE_FILENAME = "courier_state.sqlite3"
REVIEW_FOLDER = "_review"
# Alert outcomes. A latch's email counts as delivered once "sent"; "disabled"
# (the alert is switched off in the config) is final too. Anything else is sent
# again by the next run, never the portal. That includes "shown": a stop in the
# sign-in console's check is only on screen, and the console closes itself, so
# the person may never read it; the next daily run sends the one email.
ALERT_DONE = ("sent", "disabled")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS filed (
    month TEXT NOT NULL,
    kind TEXT NOT NULL,
    filename TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    filed_at TEXT NOT NULL,
    PRIMARY KEY (month, kind)
);
CREATE TABLE IF NOT EXISTS session_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('sign_in', 'latch')),
    code TEXT,
    reason TEXT,
    day TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    command TEXT NOT NULL,
    action TEXT NOT NULL,
    month TEXT,
    code TEXT NOT NULL,
    reason TEXT,
    alive INTEGER NOT NULL DEFAULT 0,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS refused_requests (
    run_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    reason TEXT NOT NULL,
    method TEXT NOT NULL,
    host TEXT NOT NULL,
    path TEXT NOT NULL,
    query TEXT NOT NULL,
    count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS copies (
    folder TEXT NOT NULL,
    month TEXT NOT NULL,
    kind TEXT NOT NULL,
    copied INTEGER NOT NULL DEFAULT 0,
    begun INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    alert TEXT,
    at TEXT NOT NULL,
    PRIMARY KEY (folder, month, kind)
);
"""


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class FiledStatement:
    """One filed statement file and where its copy to one shared drive folder stands."""

    month: str
    kind: str
    filename: str
    sha256: str
    copy_begun: bool = False         # an earlier run began this copy and may have left a part of it
    copy_reason: str | None = None   # why the last try failed; None before the first try
    copy_alert: str | None = None    # the outcome of its one alert


class RunLock:
    """OS byte-range lock on a fixed file; the kernel drops it when the process ends."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / LOCK_FILENAME
        self._fd: int | None = None

    def __enter__(self) -> "RunLock":
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            raise CourierError("LL_STATE_ERROR", "lock file") from exc
        try:
            _lock(fd)
        except OSError as exc:
            os.close(fd)
            if isinstance(exc, BlockingIOError) or _is_contention(exc):
                raise CourierError("LL_RUN_IN_PROGRESS") from None
            raise CourierError("LL_STATE_ERROR", "lock") from exc
        self._fd = fd
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            _unlock(fd)
        except OSError:
            pass
        finally:
            os.close(fd)


if os.name == "nt":
    import msvcrt

    def _lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

    def _is_contention(exc: OSError) -> bool:
        return exc.errno in {13, 36}

else:  # pragma: no cover - the production host is Windows
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)

    def _is_contention(exc: OSError) -> bool:
        return exc.errno in {11, 35}


class StatementStore:
    """Owns the state database and the staging folder."""

    def __init__(self, state_dir: Path, staging_dir: Path) -> None:
        self.state_dir = state_dir
        self.staging_dir = staging_dir
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            staging_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CourierError("LL_STATE_ERROR", "folders") from exc
        self._db_path = state_dir / STATE_FILENAME

    @contextlib.contextmanager
    def _connect(self):
        try:
            connection = sqlite3.connect(self._db_path)
        except sqlite3.Error as exc:
            raise CourierError("LL_STATE_ERROR", "database") from exc
        try:
            # Every commit is flushed to disk before it returns (a latch or a
            # pending alert must survive a kill or power cut straight after it).
            connection.execute("PRAGMA synchronous = FULL")
            connection.executescript(_SCHEMA)
            with connection:
                yield connection
        except sqlite3.Error as exc:
            raise CourierError("LL_STATE_ERROR", "database") from exc
        finally:
            connection.close()

    # --- reads -----------------------------------------------------------

    def filed(self, month: str) -> dict[str, dict[str, object]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT kind, filename, sha256, size FROM filed WHERE month = ?", (month,)
            ).fetchall()
        return {r[0]: {"filename": r[1], "sha256": r[2], "size": r[3]} for r in rows}

    def filed_months(self) -> dict[str, list[str]]:
        with self._connect() as db:
            rows = db.execute("SELECT month, kind FROM filed ORDER BY month, kind").fetchall()
        result: dict[str, list[str]] = {}
        for month, kind in rows:
            result.setdefault(month, []).append(kind)
        return result

    def uncopied(self, folder: str) -> list[FiledStatement]:
        """The filed statements ``folder`` does not have yet, oldest month first, summary first."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT f.month, f.kind, f.filename, f.sha256, COALESCE(c.begun, 0), c.reason, c.alert "
                "FROM filed f LEFT JOIN copies c ON c.folder = ? AND c.month = f.month AND c.kind = f.kind "
                "WHERE COALESCE(c.copied, 0) = 0 ORDER BY f.month, f.kind DESC", (folder,)).fetchall()
        return [FiledStatement(*row[:4], bool(row[4]), *row[5:]) for row in rows]

    def latch(self) -> dict[str, object] | None:
        """The open latch ({id, code, reason, since}), or None when the newest
        session event is a sign-in (or there is none)."""
        with self._connect() as db:
            row = db.execute(
                "SELECT id, kind, code, reason, day FROM session_events ORDER BY id DESC LIMIT 1").fetchone()
        if row is None or row[1] != "latch":
            return None
        return {"id": row[0], "code": row[2], "reason": row[3], "since": row[4]}

    def last_sign_in(self) -> str | None:
        """The day (Singapore) of the newest sign-in, or None."""
        with self._connect() as db:
            row = db.execute(
                "SELECT day FROM session_events WHERE kind = 'sign_in' ORDER BY id DESC LIMIT 1").fetchone()
        return row[0] if row else None

    def alert_outcome(self, event_id: int) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT outcome FROM alerts WHERE event_id = ? ORDER BY id DESC LIMIT 1",
                             (event_id,)).fetchone()
        return row[0] if row else None

    def last_alive_day(self) -> date | None:
        """The newest day a run found the session alive."""
        with self._connect() as db:
            row = db.execute("SELECT MAX(day) FROM runs WHERE alive = 1").fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None

    def last_guard_stop(self) -> dict[str, object] | None:
        """The newest run that kept a refused request: its day, code and the requests' shapes,
        masked as today's version masks them (an older version stored more of a path)."""
        columns = ", ".join(STOP_SHAPE_KEYS)
        with self._connect() as db:
            run = db.execute("SELECT id, day, code FROM runs WHERE id = (SELECT MAX(run_id) FROM refused_requests)"
                             ).fetchone()
            if run is None:
                return None
            rows = db.execute(f"SELECT {columns} FROM refused_requests WHERE run_id = ? ORDER BY rowid",
                              (run[0],)).fetchall()
        return {"day": run[1], "code": run[2], "requests": [kept_shape(dict(zip(STOP_SHAPE_KEYS, row))) for row in rows]}

    # --- writes ----------------------------------------------------------

    def record_sign_in(self, day: date) -> int:
        """A person signed in: this ends any latch."""
        return self._event("sign_in", None, None, day)

    def set_latch(self, code: str, reason: str, day: date) -> int:
        return self._event("latch", code, reason, day)

    def _event(self, kind: str, code: str | None, reason: str | None, day: date) -> int:
        with self._connect() as db:
            cursor = db.execute("INSERT INTO session_events (kind, code, reason, day, at) VALUES (?, ?, ?, ?, ?)",
                                (kind, code, reason, day.isoformat(), _now()))
            return int(cursor.lastrowid)

    def record_alert(self, event_id: int, outcome: str) -> None:
        with self._connect() as db:
            db.execute("INSERT INTO alerts (event_id, outcome, at) VALUES (?, ?, ?)", (event_id, outcome, _now()))

    def record_run(self, day: date, command: str, action: str, month: str | None, code: str,
                   reason: str | None, alive: bool, refused: Iterable[Mapping[str, object]] = ()) -> None:
        """``refused``: the shapes of the requests that stopped the run (ReadOnlyGuard.stop_shapes)."""
        with self._connect() as db:
            cursor = db.execute(
                "INSERT INTO runs (day, command, action, month, code, reason, alive, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (day.isoformat(), command, action, month, code, reason, 1 if alive else 0, _now()),
            )
            db.executemany(
                f"INSERT INTO refused_requests (run_id, {', '.join(STOP_SHAPE_KEYS)}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(cursor.lastrowid, *(shape[key] for key in STOP_SHAPE_KEYS)) for shape in refused])

    def record_copy(self, folder: str, statement: FiledStatement, *, copied: bool = False, begun: bool = False,
                    reason: str | None = None) -> None:
        """Where one copy stands now. Its alert outcome is kept until the copy succeeds, so a
        copy that keeps failing is alerted once."""
        with self._connect() as db:
            db.execute(
                "INSERT INTO copies (folder, month, kind, copied, begun, reason, at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (folder, month, kind) DO UPDATE SET copied = excluded.copied, begun = excluded.begun, "
                "reason = excluded.reason, at = excluded.at, alert = CASE excluded.copied WHEN 1 THEN NULL ELSE alert END",
                (folder, statement.month, statement.kind, int(copied), int(begun), reason, _now()))

    def record_copy_alert(self, folder: str, statements: Iterable[FiledStatement], outcome: str) -> None:
        with self._connect() as db:
            db.executemany("UPDATE copies SET alert = ? WHERE folder = ? AND month = ? AND kind = ?",
                           [(outcome, folder, s.month, s.kind) for s in statements])

    def stage(self, month: str, kind: str, filename: str, data: bytes) -> str:
        """File one statement. Returns 'filed' or 'already_filed'; never replaces."""

        digest = sha256_hex(data)
        existing = self.filed(month).get(kind)
        if existing is not None:
            if existing["sha256"] == digest:
                return "already_filed"
            self._keep_for_review(filename, digest, data)
            raise CourierError("LL_DUPLICATE_CONFLICT", kind)

        final = self.staging_dir / filename
        if final.exists():
            # A file with this name but no state row: a run ended between
            # staging and recording. Same bytes -> record it; else review.
            if sha256_hex(final.read_bytes()) != digest:
                self._keep_for_review(filename, digest, data)
                raise CourierError("LL_DUPLICATE_CONFLICT", kind)
        else:
            self._write_no_replace(final, data)
        with self._connect() as db:
            db.execute(
                "INSERT INTO filed (month, kind, filename, sha256, size, filed_at) VALUES (?, ?, ?, ?, ?, ?)",
                (month, kind, filename, digest, len(data), _now()),
            )
        return "filed"

    def _write_no_replace(self, final: Path, data: bytes) -> None:
        temp = final.with_name("." + secrets.token_hex(8) + ".part")
        try:
            with open(temp, "xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.link(temp, final)  # fails if final exists: never a replace
        except FileExistsError as exc:
            raise CourierError("LL_DUPLICATE_CONFLICT", "race") from exc
        except OSError as exc:
            raise CourierError("LL_STATE_ERROR", "staging") from exc
        finally:
            with contextlib.suppress(OSError):
                temp.unlink()

    def _keep_for_review(self, filename: str, digest: str, data: bytes) -> None:
        review = self.staging_dir / REVIEW_FOLDER
        stem, dot, ext = filename.rpartition(".")
        target = review / f"{stem} {digest[:12]}.{ext}"
        try:
            review.mkdir(exist_ok=True)
            if not target.exists():
                self._write_no_replace(target, data)
        except CourierError:
            pass  # the conflict itself is still reported


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
