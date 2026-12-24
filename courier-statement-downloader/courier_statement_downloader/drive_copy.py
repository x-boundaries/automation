"""The copy of each filed statement into the shared drive folder.

The folder (``paths.drive_dir``, none by default) is one that Google Drive for
desktop syncs, so a copy is written straight under its final name, never by a
rename: Drive for desktop keeps every file a rename replaces as a stray copy.
(The stock exporter follows the same rule. Its writer is not imported here, so
that no change to the AutoCount scripts can stop this job.)

Rules:

* only filed statements are copied, and only while the staged file still has
  the hash it was filed with;
* a file already there with the same bytes counts as copied. A file with other
  bytes is never written, replaced or removed (``different_file``);
* every copy is read back by hash. One that does not match is taken away again
  and the next run starts over;
* a run killed half way leaves the start of the file. The state file says this
  job began it, so the next run completes it, and only it: the file must still
  be the start of the statement;
* the folder is never made (``folder_missing``): when Drive for desktop is not
  running, a made folder would be a local one nobody sees;
* once copied, a file belongs to the people who use the folder. Moving or
  deleting it there does not bring it back. A new ``paths.drive_dir`` gets
  every filed month.

Each file stands alone: one that fails never holds back the others.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from typing import BinaryIO, Callable

from .store import FiledStatement, StatementStore, sha256_hex

# Why a copy failed. A closed list: the alert email has one fixed plain line for each.
COPY_REASONS = ("folder_missing", "staged_file", "different_file", "write_failed", "readback_mismatch")


def write_all(handle: BinaryIO, data: bytes) -> None:
    """Make ``data`` the whole content of the open file, and wait until it is on disk."""

    handle.write(data)
    handle.truncate()
    handle.flush()
    os.fsync(handle.fileno())


class CopyFailed(Exception):
    """One file was not copied. ``begun``: a part this job wrote may still be there."""

    def __init__(self, reason: str, *, begun: bool = False) -> None:
        if reason not in COPY_REASONS:
            raise ValueError("unknown copy reason")
        self.reason = reason
        self.begun = begun
        super().__init__(reason)


class DriveFolder:
    """Owns the writes into the shared drive folder."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        # Names the folder in the state file without its path.
        self.key = hashlib.sha256(os.path.normcase(os.path.normpath(str(folder))).encode("utf-8")).hexdigest()

    def put(self, name: str, data: bytes, *, begun: bool, begin: Callable[[], None]) -> None:
        """Make sure ``name`` holds ``data``, or raise CopyFailed. ``begun``: an
        earlier run began this file and did not finish. ``begin`` is called
        just before a new file is made."""

        if not self._folder.is_dir():
            raise CopyFailed("folder_missing", begun=begun)
        target = self._folder / name
        try:
            there: bytes | None = target.read_bytes()
        except FileNotFoundError:
            there = None
        except OSError:
            raise CopyFailed("write_failed", begun=begun) from None
        if there == data:
            return
        if there is not None and not (begun and data.startswith(there)):
            raise CopyFailed("different_file")
        if there is None:
            begin()
        try:
            handle = open(target, "xb" if there is None else "r+b")
        except FileExistsError:   # someone else made the name first: theirs
            raise CopyFailed("different_file") from None
        except OSError:
            raise CopyFailed("write_failed", begun=begun) from None
        try:
            with handle:
                write_all(handle, data)
            matches = sha256_hex(target.read_bytes()) == sha256_hex(data)
        except OSError:
            raise CopyFailed("write_failed", begun=not self._taken_away(target)) from None
        if not matches:
            raise CopyFailed("readback_mismatch", begun=not self._taken_away(target))

    @staticmethod
    def _taken_away(target: Path) -> bool:
        """Remove the file this job has just made and written badly. False when it may still be there."""

        try:
            target.unlink(missing_ok=True)
        except OSError:
            return False
        return True


@dataclass(frozen=True)
class CopyResult:
    statement: FiledStatement
    reason: str | None = None   # None: copied


class StatementCopier:
    """Copies every filed statement the folder does not have yet, oldest month first."""

    def __init__(self, store: StatementStore, folder: DriveFolder) -> None:
        self._store = store
        self._folder = folder

    def run(self) -> list[CopyResult]:
        return [self._copy(statement) for statement in self._store.uncopied(self._folder.key)]

    def _copy(self, statement: FiledStatement) -> CopyResult:
        store, key = self._store, self._folder.key
        try:
            data = self._staged(statement)
            self._folder.put(statement.filename, data, begun=statement.copy_begun,
                             begin=lambda: store.record_copy(key, statement, begun=True))
        except CopyFailed as failure:
            store.record_copy(key, statement, reason=failure.reason, begun=failure.begun)
            return CopyResult(statement, failure.reason)
        store.record_copy(key, statement, copied=True)
        return CopyResult(statement)

    def _staged(self, statement: FiledStatement) -> bytes:
        try:
            data = (self._store.staging_dir / statement.filename).read_bytes()
        except OSError:
            data = b""
        if sha256_hex(data) != statement.sha256:
            raise CopyFailed("staged_file", begun=statement.copy_begun)
        return data
