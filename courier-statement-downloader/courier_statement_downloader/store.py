"""StatementStore: local state, no-replace staging and the single-run lock.

State lives in SQLite in the private state folder. Staged files are written
to a temporary name and then hard-linked to their final name, which fails if
the name exists, so a filed statement is never overwritten. A second copy of a
month with different bytes is kept under ``_review`` and reported as
LL_DUPLICATE_CONFLICT.
"""

from __future__ import annotations

import contextlib
from datetime import date, datetime, timezone
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3

from .errors import CourierError

LOCK_FILENAME = "courier.run.lock"
STATE_FILENAME = "courier_state.sqlite3"
REVIEW_FOLDER = "_review"
# Results that mean a person must look before the bot logs in again. After one
# of these the bot does not try the login again on the same Singapore day. The
# same holds for ANY result other than LL_OK once the login was submitted: an
# unclear outcome may have sent a one-time code, so it is never retried at once.
LOGIN_STOP_CODES = ("LL_LOGIN_FAILED", "LL_OTP_REQUIRED", "LL_CAPTCHA")
# Written, and synced to disk, just before the bot clicks submit; replaced by
# the run's real result when the run ends. A run that is killed or crashes
# leaves this code behind, so the day's login stays used.
LOGIN_PENDING_CODE = "LL_RUN_INTERRUPTED"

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
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    command TEXT NOT NULL,
    month TEXT,
    code TEXT NOT NULL,
    login_submitted INTEGER NOT NULL DEFAULT 0,
    at TEXT NOT NULL
);
"""


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
            # Every commit is flushed to disk before it returns (the login
            # record must survive a kill or power cut straight after it).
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

    def login_stopped_today(self, day: date) -> str | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT code FROM attempts WHERE day = ? AND (code IN (?, ?, ?)"
                " OR (login_submitted = 1 AND code != 'LL_OK')) ORDER BY id DESC LIMIT 1",
                (day.isoformat(), *LOGIN_STOP_CODES),
            ).fetchone()
        return row[0] if row else None

    # --- writes ----------------------------------------------------------

    def record_attempt(self, day: date, command: str, month: str | None, code: str) -> None:
        """The result of a run that never submitted the login."""
        with self._connect() as db:
            db.execute(
                "INSERT INTO attempts (day, command, month, code, login_submitted, at) VALUES (?, ?, ?, ?, 0, ?)",
                (day.isoformat(), command, month, code, _now()),
            )

    def begin_login(self, day: date, command: str, month: str | None) -> int:
        """Record, on disk, that the login is about to be submitted. Returns the
        row to finish; until it is finished the day's login counts as used."""
        with self._connect() as db:
            cursor = db.execute(
                "INSERT INTO attempts (day, command, month, code, login_submitted, at) VALUES (?, ?, ?, ?, 1, ?)",
                (day.isoformat(), command, month, LOGIN_PENDING_CODE, _now()),
            )
            return int(cursor.lastrowid)

    def finish_login(self, attempt_id: int, code: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE attempts SET code = ?, at = ? WHERE id = ?", (code, _now(), attempt_id))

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
