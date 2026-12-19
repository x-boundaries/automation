"""#268 not-yet-proven list: a codes-only file of each write tool's real, read-back writes, for the daily health check.

The scheduled task ``\\XB\\XB-WriteProof`` on the AC2 VM runs ``run --config <settings>`` every hour. For each of
the four write tools it:

1. reads the tool's own config (read only) for its ``state_root``, its book and its write switch;
2. opens the tool's ledger in its state root **read only**: SQLite ``mode=ro`` and ``PRAGMA query_only=ON``, no
   lock file of any tool (not its own, not the shared type move lock) and never a copy. A ledger of another
   version or another tool is not read (``ledger_not_recognised``);
3. counts the writes the tool itself settled as ``DONE`` and that still stand, by kind, with the time of each
   (the newest MAX_TIMES only). Member core and member removals set ``DONE`` only after reading the AutoCount
   record back; member tags and XT set it on Shopify's own reply to the write showing the new tag or limit (a
   separate read only settles a write whose reply was unclear). A write the tool later put back (a removal
   with a ``DONE`` restore, an XT limit with a later ``DONE`` undo on the same code) does not stand and is not
   counted; the restore or undo counts as its own kind.

It then writes one ``write_proof_status.json`` into the status folder (a Drive-synced folder that reaches the
server PC), in place, never by a rename (the exporters' ``publish_verified``, as the removals status wrapper
does). The daily health check reads it and lists each switched-on tool whose proof is not met yet.

The file holds tool ids, closed codes, kinds, counts and times only: never a MemberNo (full or masked), a
customer, order or code id, a code name, a ref, a name, a phone or a path. A tool that cannot be read is
written with its closed ``read`` code and no actions, so the daily email shows "can't read", never "proven".

This tool is separate from every write tool: it imports none of them, takes none of their locks and runs in its
own task, so a failure here can never stop or change a write run. A run that cannot write the file exits 1 and
the file goes stale, which the daily health check also shows as "can't read".

Commands::

    python directlocal\\xb_write_proof_status.py check-config --config <settings>
    python directlocal\\xb_write_proof_status.py run --config <settings>

Exit codes: 0 written (or settings fine), 1 the file could not be written, 2 settings refused. One JSON line on
stdout with closed codes only. Standard library, plus the exporters' Drive-safe writer from ``scripts/`` (loaded
only to write the file).
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Mapping

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"  # holds the exporters' Drive-safe writer (see drive_writer)

SETTINGS_SCHEMA = "xb.directlocal.write_proof.settings.v1"
STATUS_SCHEMA = "xb.directlocal.write_proof.status.v1"
STATUS_NAME = "write_proof_status.json"
TEMP_TAG = "write"
SGT = timezone(timedelta(hours=8))
MAX_TIMES = 20  # newest times kept per kind; the daily health check's rules ask for at most this many
COUNT_MAX = 10 ** 6
CONFIG_MAX_BYTES = 1024 * 1024
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
LEDGER_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
WRITTEN_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")

# Closed per-tool read codes. Only `ok` carries a book, a switch and actions.
READ_CODES = ("ok", "not_configured", "config_unreadable", "ledger_missing", "ledger_unreadable",
              "ledger_not_recognised")
BOOKS = {"AED_XBOUNDARIES": "live", "AED_TESTINGAPI": "test"}


class ToolSpec:
    """One write tool: its ledger file, the ledger versions and meta tool name it is read at, the config keys of
    its write switch, its kinds and the one pinned read-only query (rows of kind, settled time)."""

    def __init__(self, ledger_file: str, versions: tuple[int, ...], meta_tool: str, switch_keys: tuple[str, ...],
                 kinds: tuple[str, ...], query: str) -> None:
        self.ledger_file = ledger_file
        self.versions = versions
        self.meta_tool = meta_tool
        self.switch_keys = switch_keys
        self.kinds = kinds
        self.query = query


# The tools' own names and versions are pinned against their sources by tests/test_write_proof_status.py.
TOOLS: dict[str, ToolSpec] = {
    # Member core (#268): an upgrade to MEMBER or an extend of a MEMBER expiry, DONE only after the read-back of
    # the saved member (post_last_modified_local is then set: a CHECK of the ledger).
    "member_core": ToolSpec(
        "member_benefits.sqlite3", (2,), "xb268_member_benefits", ("benefits_write_enabled",), ("upgrade", "extend"),
        "SELECT kind, updated_at FROM writes WHERE state = 'DONE'"),
    # Member tags (#268 C1/D): a Shopify tag added or removed, DONE only once the write was confirmed.
    "member_tags": ToolSpec(
        "member_tags.sqlite3", (1,), "xb268_member_tags", ("tags_write_enabled",), ("add", "remove"),
        "SELECT op, updated_at FROM tag_writes WHERE state = 'DONE'"),
    # Member removals (#268 E): an expire or a revoke to GUEST, and an undo (restore), each DONE after its
    # read-back (a CHECK of the ledger). Only a standing removal counts: one with a DONE restore was put back
    # (the ledger's own undo_list view rule, written out here so no view of the tool is relied on).
    "member_removals": ToolSpec(
        "member_removals.sqlite3", (2,), "xb268_member_removals", ("expire_write_enabled", "revoke_write_enabled"),
        ("expire", "revoke", "restore"),
        "SELECT r.kind, r.updated_at FROM removals r WHERE r.state = 'DONE' "
        "AND NOT EXISTS (SELECT 1 FROM restores s WHERE s.removal_id = r.removal_id AND s.state = 'DONE') "
        "UNION ALL SELECT 'restore', updated_at FROM restores WHERE state = 'DONE'"),
    # XT till status (#355): a code's Shopify use limit lowered or raised, a code closed, or a limit put back by
    # undo-shopify. A limit with no earlier value was 3 (the tool's own rule). A limit set to the same value
    # is no kind and is not counted. Only a standing limit counts: undo-shopify puts a code back to the limit
    # the tool first found, so a later DONE undo_limit on the same code (by rowid, the tool's own write order)
    # undoes every earlier limit write on it. A close stands (undo never reopens a code).
    "xt_till": ToolSpec(
        "xt_till_status.sqlite3", (1, 2), "xb355_xt_till_status", ("shopify_write_enabled",),
        ("limit_lowered", "limit_raised", "closed", "undo"),
        "SELECT CASE WHEN w.op = 'close' THEN 'closed' WHEN w.op = 'undo_limit' THEN 'undo' "
        "WHEN w.value_after < COALESCE(w.value_before, 3) THEN 'limit_lowered' "
        "WHEN w.value_after > COALESCE(w.value_before, 3) THEN 'limit_raised' ELSE 'limit_same' END, w.updated_at "
        "FROM code_writes w WHERE w.state = 'DONE' "
        "AND NOT (w.op = 'limit' AND EXISTS (SELECT 1 FROM code_writes u WHERE u.code_gid = w.code_gid "
        "AND u.op = 'undo_limit' AND u.state = 'DONE' AND u.rowid > w.rowid))"),
}
TOOL_IDS = tuple(TOOLS)
STATUS_KEYS = ("schema", "written_at", "tools")
TOOL_KEYS = ("read", "book", "write_switch", "actions")
KIND_KEYS = ("count", "first_at", "times")


class ProofError(Exception):
    """A refusal with a fixed code (never a path or value)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise ProofError(code)


# --------------------------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------------------------

def _absolute(value: Any) -> bool:
    """A local absolute path. Windows rules apply on any host, so the settings check the same everywhere."""
    if not isinstance(value, str) or value == "" or "REPLACE" in value or value.startswith(("\\\\", "//")):
        return False
    path = PureWindowsPath(value) if PureWindowsPath(value).is_absolute() else Path(value)
    return path.is_absolute() and ".." not in path.parts


def parse_settings(raw: Any) -> dict[str, Any]:
    """{status_dir, tool_configs}: every value checked, a closed code on the first problem."""

    _require(isinstance(raw, dict) and set(raw) - {"_comment"} == {"schema", "status_dir", "tool_configs"},
             "settings_keys")
    _require(raw["schema"] == SETTINGS_SCHEMA, "settings_schema")
    _require(_absolute(raw["status_dir"]), "settings_status_dir_invalid")
    configs = raw["tool_configs"]
    _require(isinstance(configs, dict) and set(configs) == set(TOOL_IDS), "settings_tool_configs_keys")
    for value in configs.values():
        _require(value is None or _absolute(value), "settings_tool_config_invalid")
    return {"status_dir": raw["status_dir"], "tool_configs": dict(configs)}


def load_settings(path: str | Path) -> dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        raise ProofError("settings_unreadable") from None
    return parse_settings(raw)


def read_tool_config(path: str | None) -> tuple[str, dict[str, Any] | None]:
    """(read code, {state_root, book, write_switch}) from a tool's own config, read only."""

    if path is None:
        return "not_configured", None
    try:
        data = Path(path).read_bytes()
        _require(len(data) <= CONFIG_MAX_BYTES, "config_unreadable")
        config = json.loads(data.decode("utf-8"))
    except (OSError, ValueError, RecursionError, ProofError):
        return "config_unreadable", None
    if not isinstance(config, dict) or not isinstance(config.get("state_root"), str) or config["state_root"] == "":
        return "config_unreadable", None
    return "ok", {"state_root": config["state_root"], "book": config.get("autocount_book"), "config": config}


def write_switch(spec: ToolSpec, config: Mapping[str, Any]) -> bool | None:
    """True when any of the tool's write switches is on, False when all are off, None when one is not a bool."""

    values = [config.get(key) for key in spec.switch_keys]
    if not all(isinstance(value, bool) for value in values):
        return None
    return any(values)


# --------------------------------------------------------------------------------------------
# Reading a ledger (read only)
# --------------------------------------------------------------------------------------------

def sidecars(path: Path) -> tuple[bool, bool]:
    """(a write-ahead log is there, a rollback journal is there) next to the ledger."""

    return Path(str(path) + "-wal").exists(), Path(str(path) + "-journal").exists()


def file_mark(path: Path) -> tuple[int, int]:
    found = path.stat()
    return found.st_size, found.st_mtime_ns


def open_ledger(path: Path, immutable: bool) -> sqlite3.Connection:
    """The ledger opened read only: ``mode=ro`` (SQLite refuses every write and never creates the file) and
    ``query_only`` (refuses every write statement as well). No lock file is taken.

    The tools keep their ledgers in WAL mode, and a plain read-only open of a WAL ledger that no tool has open
    creates SQLite's ``-wal`` and ``-shm`` files in the private state root and leaves them there (a read-only
    connection may not remove them). So an idle ledger (no ``-wal``, no ``-journal``) is opened ``immutable``:
    no lock and no file at all; ``read_ledger`` checks that no tool wrote to it during the read. A ledger a tool
    has open (its ``-wal`` and ``-shm`` are there already) is opened with SQLite's normal read locks, which
    see the tool's committed writes and create nothing new."""

    conn = sqlite3.connect(path.resolve().as_uri() + ("?mode=ro&immutable=1" if immutable else "?mode=ro"),
                           uri=True, timeout=5)
    try:
        conn.execute("PRAGMA query_only=ON")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def sgt_minute(value: Any) -> str:
    """A ledger time (UTC, ``...Z``) as Singapore time to the minute, or ProofError."""

    _require(isinstance(value, str) and LEDGER_TIME_RE.fullmatch(value) is not None, "ledger_unreadable")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ProofError("ledger_unreadable") from None
    return parsed.astimezone(SGT).strftime("%Y-%m-%dT%H:%M")


def summarise(spec: ToolSpec, rows: list[tuple[Any, Any]]) -> dict[str, dict[str, Any]]:
    """{kind: {count, first_at, times}} for every kind of the tool; rows of no known kind are not counted."""

    times: dict[str, list[str]] = {kind: [] for kind in spec.kinds}
    for kind, at in rows:
        if kind in times:
            times[kind].append(sgt_minute(at))
    actions = {}
    for kind, found in times.items():
        found.sort(reverse=True)
        actions[kind] = {"count": min(len(found), COUNT_MAX), "first_at": found[-1] if found else None,
                         "times": found[:MAX_TIMES]}
    return actions


def read_ledger(spec: ToolSpec, state_root: str) -> tuple[str, dict[str, Any] | None, str | None]:
    """(read code, actions, book code) for one tool's ledger."""

    path = Path(state_root) / spec.ledger_file
    for _attempt in range(2):
        if not path.is_file():
            return "ledger_missing", None, None
        try:
            idle = sidecars(path) == (False, False)
            before = file_mark(path)
            code, actions, book = _read_open_ledger(spec, path, idle)
            # An immutable read is only good if no tool opened or wrote the ledger meanwhile. Otherwise read
            # once more, now with the normal read locks; a second change in a row is reported, never guessed.
            if not idle or (sidecars(path) == (False, False) and file_mark(path) == before):
                return code, actions, book
        except OSError:
            return "ledger_unreadable", None, None
    return "ledger_unreadable", None, None


def _read_open_ledger(spec: ToolSpec, path: Path, immutable: bool) -> tuple[str, dict[str, Any] | None, str | None]:
    try:
        conn = open_ledger(path, immutable)
    except sqlite3.Error:
        return "ledger_unreadable", None, None
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in spec.versions:
            return "ledger_not_recognised", None, None
        meta = conn.execute("SELECT tool, autocount_book FROM meta WHERE id = 1").fetchone()
        if meta is None or meta[0] != spec.meta_tool or meta[1] not in BOOKS:
            return "ledger_not_recognised", None, None
        rows = conn.execute(spec.query).fetchall()
        return "ok", summarise(spec, rows), BOOKS[meta[1]]
    except sqlite3.Error:
        return "ledger_unreadable", None, None
    except ProofError as exc:
        return exc.code, None, None
    finally:
        conn.close()


def read_tool(tool: str, config_path: str | None) -> dict[str, Any]:
    spec = TOOLS[tool]
    code, config = read_tool_config(config_path)
    if code != "ok":
        return {"read": code, "book": None, "write_switch": None, "actions": None}
    code, actions, book = read_ledger(spec, config["state_root"])
    if code != "ok":
        return {"read": code, "book": None, "write_switch": None, "actions": None}
    return {"read": "ok", "book": book, "write_switch": write_switch(spec, config["config"]), "actions": actions}


# --------------------------------------------------------------------------------------------
# The status file
# --------------------------------------------------------------------------------------------

def build_status(tools: Mapping[str, Mapping[str, Any]], written: datetime) -> dict[str, Any]:
    status = {"schema": STATUS_SCHEMA, "written_at": written.astimezone(SGT).replace(microsecond=0).isoformat(),
              "tools": {tool: dict(tools[tool]) for tool in TOOL_IDS}}
    check_status(status)
    return status


def _whole(value: Any, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= high


def check_status(status: Any) -> None:
    """The closed status-file contract (the daily health check reads the same shape, default-deny)."""

    _require(isinstance(status, dict) and list(status) == list(STATUS_KEYS), "status_keys_invalid")
    _require(status["schema"] == STATUS_SCHEMA, "status_schema_invalid")
    _require(isinstance(status["written_at"], str) and WRITTEN_RE.fullmatch(status["written_at"]) is not None,
             "status_written_at_invalid")
    tools = status["tools"]
    _require(isinstance(tools, dict) and list(tools) == list(TOOL_IDS), "status_tools_invalid")
    for tool, entry in tools.items():
        _require(isinstance(entry, dict) and list(entry) == list(TOOL_KEYS), "status_tool_invalid")
        _require(entry["read"] in READ_CODES, "status_tool_invalid")
        if entry["read"] != "ok":
            _require(entry["book"] is None and entry["write_switch"] is None and entry["actions"] is None,
                     "status_tool_invalid")
            continue
        _require(entry["book"] in BOOKS.values(), "status_tool_invalid")
        _require(entry["write_switch"] is None or isinstance(entry["write_switch"], bool), "status_tool_invalid")
        actions = entry["actions"]
        _require(isinstance(actions, dict) and list(actions) == list(TOOLS[tool].kinds), "status_actions_invalid")
        for block in actions.values():
            _require(isinstance(block, dict) and list(block) == list(KIND_KEYS), "status_actions_invalid")
            times = block["times"]
            _require(_whole(block["count"], COUNT_MAX) and isinstance(times, list)
                     and len(times) == min(block["count"], MAX_TIMES), "status_actions_invalid")
            _require(all(isinstance(t, str) and TIME_RE.fullmatch(t) is not None for t in times)
                     and times == sorted(times, reverse=True), "status_actions_invalid")
            first = block["first_at"]
            _require((first is None) == (block["count"] == 0), "status_actions_invalid")
            _require(first is None or (TIME_RE.fullmatch(first) is not None and first <= times[-1]),
                     "status_actions_invalid")


def state_roots(settings: Mapping[str, Any]) -> list[Path]:
    roots = []
    for path in settings["tool_configs"].values():
        code, config = read_tool_config(path)
        if code == "ok":
            try:
                roots.append(Path(config["state_root"]).resolve())
            except (OSError, ValueError):
                continue
    return roots


def drive_writer() -> Any:
    """The exporters' Drive-safe writer (``scripts/autocount_stock_balance_hourly.py``: ``publish_verified``)."""

    if str(SCRIPTS) not in sys.path:
        sys.path.append(str(SCRIPTS))
    import autocount_stock_balance_hourly as stock

    return stock


class StatusFolder:
    """Owns the status folder: an existing absolute folder outside every tool's state root (the private ledger
    folders), written in place only. Drive keeps every file a rename replaces as a stray numbered copy, so the
    file goes through ``publish_verified`` (a verified temp, then the same bytes into the existing file)."""

    def __init__(self, settings: Mapping[str, Any], writer: Callable[[], Any] = drive_writer) -> None:
        self.folder = Path(settings["status_dir"])
        self.settings = settings
        self.writer = writer

    def check(self) -> Path:
        _require(self.folder.is_absolute() and self.folder.is_dir(), "status_dir_invalid")
        resolved = self.folder.resolve()
        for root in state_roots(self.settings):
            _require(not (resolved == root or root in resolved.parents), "status_dir_invalid")
        return resolved

    def write(self, status: Mapping[str, Any]) -> None:
        check_status(status)
        folder = self.check()
        target = folder / STATUS_NAME
        temp = folder / (".%s.%s.tmp" % (STATUS_NAME, TEMP_TAG))
        data = (json.dumps(status, indent=2) + "\n").encode("utf-8")
        try:
            temp.unlink(missing_ok=True)  # a temp left by a stopped run would block the exclusive create
            self.writer().publish_verified(target, data, TEMP_TAG)
        except OSError:
            raise ProofError("write_failed") from None


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------

class ProofRun:
    """One run: read every tool (each failure kept as its own read code), then write the file."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None,
                 folder_factory: Callable[[Mapping[str, Any]], StatusFolder] = StatusFolder) -> None:
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.folder_factory = folder_factory

    def run(self, settings: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        tools = {}
        for tool in TOOL_IDS:
            try:
                tools[tool] = read_tool(tool, settings["tool_configs"][tool])
            except Exception:  # noqa: BLE001 - one tool's surprise never hides the others
                tools[tool] = {"read": "ledger_unreadable", "book": None, "write_switch": None, "actions": None}
        reads = {tool: tools[tool]["read"] for tool in TOOL_IDS}
        try:
            self.folder_factory(settings).write(build_status(tools, self.clock()))
        except ProofError as exc:
            code = exc.code if exc.code in ("status_dir_invalid", "write_failed") else "internal_error"
            return 1, {"status": "not_written", "code": code, "tools": reads}
        except Exception:  # noqa: BLE001 - a bug gives one closed code, never a traceback or a path
            return 1, {"status": "not_written", "code": "internal_error", "tools": reads}
        return 0, {"status": "written", "tools": reads}


def main(argv: list[str] | None = None, *, out: Any = None, run: ProofRun | None = None) -> int:
    out = out or sys.stdout
    parser = argparse.ArgumentParser(description="#268 codes-only proof file of the write tools' read-back writes")
    parser.add_argument("command", choices=("check-config", "run"))
    parser.add_argument("--config", required=True,
                        help="this tool's settings (see config/write_proof_status.example.json)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config)
    except ProofError as exc:
        out.write(json.dumps({"status": "refused", "code": exc.code}) + "\n")
        return 2
    if args.command == "check-config":
        # Reads only: each tool config's read code, and the status folder checked as a run checks it (an
        # existing folder outside every tool's state root). No ledger is opened and nothing is written.
        reads = {tool: read_tool_config(settings["tool_configs"][tool])[0] for tool in TOOL_IDS}
        try:
            StatusFolder(settings).check()
            folder = "ok"
        except ProofError as exc:
            folder = exc.code
        status = "ok" if folder == "ok" else "refused"
        out.write(json.dumps({"status": status, "status_dir": folder, "tool_configs": reads}, sort_keys=True) + "\n")
        return 0 if status == "ok" else 2
    code, summary = (run or ProofRun()).run(settings)
    out.write(json.dumps(summary, sort_keys=True) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
