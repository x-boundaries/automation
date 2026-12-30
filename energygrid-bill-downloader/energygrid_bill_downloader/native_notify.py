"""Owner notifications for the native bridge (#226 V3 G1, Web #226:6168033136 and :6168238127).

Email is optional owner feedback, never Core success. Core success for a stream is
"archived and verified in Drive" (native_bridge). This module sends at most one email
per event to one private recipient:

- SUCCESS: an invoice's Drive upload is VERIFIED (body carries the Drive link).
- FAILURE: an actionable incident, deduplicated: a Drive intent in HOLD or UNKNOWN (once
  per intent and state; an upload that can still be checked only after a check found it still
  waiting; a bill held again after an operator's release is a new incident), or a failed
  acquisition (once per incident; a stream that recovers closes it, and a later failure opens
  a new one).
- FAILURE (owner notice, P-7): an operator's audited `hold-release NO_DISPATCH`, once per
  release (derived from the v5 audit row, so it survives a crash after the release).
- FAILURE (the folder of a bill's year is not ready in Google Drive): once per bill and cause. It says
  which year and what a person does there.

Gmail's own failures never create notifications (no recursion), never block Drive work
or the other stream, and are never resent. A notification is PENDING until the daily run
SEALs it for its one POST to the Owner Email workflow. A crash or lost answer after the seal
becomes UNKNOWN; only a late SENT for the bound dispatch resolves it. Rows of the first runs
hold a Gmail draft id instead of a dispatch id: they stay as they are and are never sent again.

The store is a separate bridge-owned SQLite file next to the v4 state, so the reviewed
v4 schema is unchanged. Every step runs inside the v4 lease session of the Core.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterator

from .native_bridge import (
    EXIT_HOLD, EXIT_OK, STREAM_LABELS, NativeConfig, NativeRefusal, _PROVIDER_ID_RE, _outbox, _result,
    _write_json_once, ceiling_period, ms_from_iso,
)

KIND_SUCCESS, KIND_FAILURE = "SUCCESS", "FAILURE"
HOLD_RELEASED_STATUS, HOLD_RELEASED_REF = "HOLD_RELEASED_NO_DISPATCH", "EG_V5_HOLD_RELEASED"
STATES = ("PENDING", "SEALED", "SENT", "UNKNOWN", "HOLD")
HANDLED_ACQUISITION = frozenset({"ADMITTED", "ALREADY_ADMITTED", "PREDECESSOR_DELIVERED", "EMPTY"})
_NOTIFICATION_ID_RE = re.compile(r"egn-[0-9a-f]{32}", re.ASCII)
# Owner email through n8n (daily run): the Core mints the dispatch id it binds into `draft_id`.
DISPATCH_PREFIX = "egd-"
TRANSPORT_N8N = "N8N_OWNER_EMAIL"
EMAIL_REQUEST_SCHEMA = "energygrid.owner_email.request.v1"
EMAIL_RESPONSE_SCHEMA = "energygrid.owner_email.response.v1"
_DISPATCH_ID_RE = re.compile(r"egd-[0-9a-f]{32}", re.ASCII)
MARKER_HOLD_DISPATCH_ID = DISPATCH_PREFIX + "0" * 32
_STATUS_TEXT_RE = re.compile(r"[A-Z][A-Z0-9_]{2,63}", re.ASCII)
_SUPPORT_REF_RE = re.compile(r"EG_[A-Z0-9_]{2,72}", re.ASCII)
_DRIVE_FILE_ID_RE = re.compile(r"[A-Za-z0-9_-]{10,200}", re.ASCII)
# A bill that waits for the folder of its year: DRIVE_YEAR_<cause of Drive Verify>_<year>. The Owner Email workflow
# renders the same words; its render check refuses the email if one of the two changes alone.
_YEAR_STATUS_RE = re.compile(r"DRIVE_YEAR_([A-Z_]+)_(20[0-9]{2})", re.ASCII)
YEAR_FOLDER_WORDS = {  # cause: (what is wrong, what a person does in Google Drive)
    "PARENT_NOT_OPEN": (
        "the automation cannot open the Google Drive folder that holds the folder of each year.",
        "Check that this folder is still in Google Drive, and shared with the Google account of the automation as Editor."),
    "FOLDER_MISSING": (
        "its folder for {year} is not in Google Drive.",
        "Make the folder for {year} in Google Drive, in the folder that holds the years. If the other years have folders "
        "inside, make the same ones in it."),
    "FOLDER_TWICE": (
        "Google Drive has more than one folder for {year} with the same name.",
        "Keep one folder for {year} in Google Drive: rename the one without the bills."),
    "FOLDER_READ_ONLY": (
        "the automation may not add files to the folder for {year}.",
        "Share the folder for {year} in Google Drive with the Google account of the automation as Editor."),
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notification (
  notification_id TEXT PRIMARY KEY CHECK (notification_id GLOB 'egn-*'),
  dedup_key TEXT NOT NULL UNIQUE,
  seq INTEGER NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK (kind IN ('SUCCESS','FAILURE')),
  stream TEXT NOT NULL CHECK (stream IN ('EB_BILL','TENANT_BILL')),
  status_text TEXT NOT NULL,
  support_ref TEXT,
  display_filename TEXT,
  drive_file_id TEXT,
  invoice_key TEXT,
  sha256 TEXT,
  byte_size INTEGER,
  state TEXT NOT NULL CHECK (state IN ('PENDING','SEALED','SENT','UNKNOWN','HOLD')),
  draft_id TEXT,
  message_id TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  CHECK (state = 'PENDING' OR draft_id IS NOT NULL),
  CHECK (state != 'SENT' OR message_id IS NOT NULL)
);
CREATE TABLE IF NOT EXISTS acquisition_watch (
  stream TEXT PRIMARY KEY CHECK (stream IN ('EB_BILL','TENANT_BILL')),
  open_key TEXT,
  epoch INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS gmail_seal (
  notification_id TEXT PRIMARY KEY REFERENCES notification(notification_id),
  sealed_at TEXT NOT NULL CHECK (length(sealed_at) = 20)
);
CREATE TRIGGER IF NOT EXISTS gmail_seal_no_update BEFORE UPDATE ON gmail_seal
BEGIN SELECT RAISE(ABORT,'EG_NATIVE_SEAL_LEDGER_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS gmail_seal_no_delete BEFORE DELETE ON gmail_seal
BEGIN SELECT RAISE(ABORT,'EG_NATIVE_SEAL_LEDGER_IMMUTABLE'); END;
"""


def store_path(cfg: NativeConfig) -> Path:
    return cfg.state_path.with_name(cfg.state_path.stem + ".notifications.sqlite")


class NotificationStore:
    """Bridge-owned notification state. Transitions are compare-and-set inside BEGIN IMMEDIATE."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.connection: sqlite3.Connection | None = None

    def __enter__(self) -> "NotificationStore":
        conn = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=FULL")
        conn.executescript(_SCHEMA)
        self.connection = conn
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    @contextlib.contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        conn = self.connection
        assert conn is not None
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    def rows(self, where: str = "1=1", params: tuple = ()) -> list[dict]:
        assert self.connection is not None
        cursor = self.connection.execute(f"SELECT * FROM notification WHERE {where} ORDER BY seq", params)
        names = [item[0] for item in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]

    def row(self, notification_id: str) -> dict:
        if type(notification_id) is not str or not _NOTIFICATION_ID_RE.fullmatch(notification_id):
            raise NativeRefusal("EG_NATIVE_NOTIFICATION_ID_INVALID")
        found = self.rows("notification_id=?", (notification_id,))
        if not found:
            raise NativeRefusal("EG_NATIVE_NOTIFICATION_UNKNOWN")
        return found[0]

    def sealed_count(self) -> int:
        assert self.connection is not None
        return int(self.connection.execute("SELECT COUNT(*) FROM notification WHERE draft_id IS NOT NULL").fetchone()[0])

    def sealed_count_since(self, since_iso: str) -> int:
        """Sealed sends that may fall in the period starting at `since_iso` (P-4). A seal recorded in the
        seal ledger counts by its seal time. An older seal with no ledger entry counts unless it is
        provably earlier (last updated before the period), so an earlier send is never forgotten."""
        assert self.connection is not None
        return int(self.connection.execute(
            "SELECT COUNT(*) FROM notification n LEFT JOIN gmail_seal g ON g.notification_id=n.notification_id "
            "WHERE n.draft_id IS NOT NULL AND ((g.sealed_at IS NOT NULL AND g.sealed_at >= ?) "
            "OR (g.sealed_at IS NULL AND n.updated_at >= ?))",
            (since_iso, since_iso),
        ).fetchone()[0])

    def _insert(self, conn: sqlite3.Connection, dedup_key: str, now_iso: str, **values: Any) -> bool:
        if conn.execute("SELECT 1 FROM notification WHERE dedup_key=?", (dedup_key,)).fetchone():
            return False
        seq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM notification").fetchone()[0])
        notification_id = "egn-" + hashlib.sha256(f"energygrid.notify\n{dedup_key}".encode()).hexdigest()[:32]
        columns = {"notification_id": notification_id, "dedup_key": dedup_key, "seq": seq, "state": "PENDING",
                   "created_at": now_iso, "updated_at": now_iso, **values}
        conn.execute(
            f"INSERT INTO notification ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
            tuple(columns.values()),
        )
        return True

    def _move(self, conn: sqlite3.Connection, notification_id: str, expected: tuple[str, ...], target: str,
              now_iso: str, **values: Any) -> None:
        sets = ", ".join(f"{name}=?" for name in ("state", "updated_at", *values))
        placeholders = ",".join("?" for _ in expected)
        changed = conn.execute(
            f"UPDATE notification SET {sets} WHERE notification_id=? AND state IN ({placeholders})",
            (target, now_iso, *values.values(), notification_id, *expected),
        ).rowcount
        if changed != 1:
            raise NativeRefusal("EG_NATIVE_NOTIFICATION_STATE_CHANGED")


# ---------------------------------------------------------------------------
# Event detection (idempotent; called under the bridge lease)
# ---------------------------------------------------------------------------


def recover(store: NotificationStore, now_iso: str) -> int:
    """A sealed notification with no recorded outcome becomes UNKNOWN. It is never resent."""
    with store.write() as conn:
        return conn.execute(
            "UPDATE notification SET state='UNKNOWN', updated_at=? WHERE state='SEALED'", (now_iso,)
        ).rowcount


def sweep(state, store: NotificationStore, now_iso: str, acquisition: dict | None = None, *,
          unchecked: frozenset[str]) -> int:
    """Create the notifications that current Core state calls for. Returns how many were created.

    unchecked: the waiting uploads this run still has to look for in Drive. The owner is not told of one
    before that look, because it may have arrived since."""
    from .native_bridge import verified_drive_file_id

    created = 0
    releases: dict[str, list[dict]] = {}
    for release in state.no_dispatch_releases():
        releases.setdefault(release["stream"], []).append(release)
    with store.write() as conn:
        for stream in STREAM_LABELS:
            for invoice in state.invoices_for_stream(stream):
                drive = state.intents_for_invoice(invoice["invoice_key"])["DRIVE_UPLOAD"]
                if drive["state"] == "VERIFIED":
                    file_id = verified_drive_file_id(state, invoice)
                    if file_id is not None:
                        created += store._insert(
                            conn, f"SUCCESS|{invoice['invoice_key']}", now_iso, kind=KIND_SUCCESS, stream=stream,
                            status_text="PROCESSED", display_filename=invoice["display_filename"],
                            drive_file_id=file_id, invoice_key=invoice["invoice_key"], sha256=invoice["sha256"],
                            byte_size=invoice["byte_size"],
                        )
                elif drive["state"] in ("HOLD", "UNKNOWN") and drive["intent_id"] not in unchecked:
                    incident = f"INTENT|{drive['intent_id']}|{drive['state']}"
                    released = sum(row["intent_id"] == drive["intent_id"] for row in releases.get(stream, ()))
                    if drive["state"] == "HOLD" and released:
                        incident += f"|{released}"  # held again after an operator's release: a new incident
                    created += store._insert(
                        conn, incident, now_iso, kind=KIND_FAILURE,
                        stream=stream, status_text=f"DRIVE_UPLOAD_{drive['state']}",
                        support_ref=drive["support_ref"] or "EG_V4_INTENT_HELD",
                    )
            for release in releases.get(stream, ()):
                created += store._insert(
                    conn, f"HOLD_RELEASE|{release['intent_id']}|{release['from_version']}", now_iso,
                    kind=KIND_FAILURE, stream=stream, status_text=HOLD_RELEASED_STATUS, support_ref=HOLD_RELEASED_REF,
                    display_filename=release["display_filename"],
                )
            if acquisition is None or stream not in acquisition:
                continue
            status = acquisition[stream]["status"]
            watch = conn.execute("SELECT open_key, epoch FROM acquisition_watch WHERE stream=?", (stream,)).fetchone()
            open_key, epoch = (watch[0], watch[1]) if watch else (None, 0)
            if status in HANDLED_ACQUISITION:
                key = None
            else:
                key = f"{status}|{acquisition[stream].get('support_ref') or ''}"
                if key != open_key:
                    epoch += 1
                    created += store._insert(
                        conn, f"ACQUISITION|{stream}|{epoch}|{key}", now_iso, kind=KIND_FAILURE, stream=stream,
                        status_text=f"ACQUISITION_{status}",
                        support_ref=acquisition[stream].get("support_ref") or "EG_NATIVE_ACQUISITION_FAILED",
                    )
            conn.execute(
                "INSERT INTO acquisition_watch (stream, open_key, epoch) VALUES (?,?,?) "
                "ON CONFLICT(stream) DO UPDATE SET open_key=excluded.open_key, epoch=excluded.epoch",
                (stream, key, epoch),
            )
    return created


# ---------------------------------------------------------------------------
# Message content (fixed, non-sensitive, generated by the Core)
# ---------------------------------------------------------------------------


def drive_link(file_id: str) -> str:
    return f"https://drive.google.com/file/d/{file_id}/view"


def message_for(cfg: NativeConfig, row: dict) -> tuple[str, str]:
    label = STREAM_LABELS[row["stream"]]
    prefix = cfg.gmail.subject_prefix
    if row["kind"] == KIND_SUCCESS:
        subject = f"{prefix}: {label} processed - {row['display_filename']}"
        body = (f"EnergyGrid processed a new {label}.\n"
                f"File: {row['display_filename']}\n"
                f"Google Drive: {drive_link(row['drive_file_id'])}\n")
    elif row["status_text"] == HOLD_RELEASED_STATUS:
        subject = f"{prefix}: {label} hold released - {row['support_ref']}"
        body = (f"An operator released a held {label} upload that was never sent to Google Drive.\n"
                f"File: {row['display_filename']}\n"
                f"Status: {row['status_text']}\n"
                f"Reference: {row['support_ref']}\n"
                "The next scheduled run tries it again; it is never uploaded twice. "
                "Check the EnergyGrid status report.\n")
    elif (waits := _YEAR_STATUS_RE.fullmatch(row["status_text"])) and waits[1] in YEAR_FOLDER_WORDS:
        problem, what_to_do = (words.format(year=waits[2]) for words in YEAR_FOLDER_WORDS[waits[1]])
        subject = f"{prefix}: {label} needs attention - {row['support_ref']}"
        body = (f"The {label} for {waits[2]} waits: {problem}\n"
                f"Next: {what_to_do}\n"
                "Nothing is lost. The daily run looks again every day. Once this is put right, it files the bill by "
                "itself. It is never uploaded twice.\n"
                f"Status: {row['status_text']}\n"
                f"Reference: {row['support_ref']}\n")
    else:
        subject = f"{prefix}: {label} needs attention - {row['support_ref']}"
        body = (f"EnergyGrid could not complete the {label} stream.\n"
                f"Status: {row['status_text']}\n"
                f"Reference: {row['support_ref']}\n"
                "Uncertain uploads are never retried automatically. Check the EnergyGrid status report.\n")
    return subject, body


def render_sha256(cfg: NativeConfig, row: dict) -> str:
    """SHA-256 of `subject + "\\n" + body` (UTF-8): the exact message the n8n workflow must render."""
    subject, body = message_for(cfg, row)
    return hashlib.sha256(f"{subject}\n{body}".encode("utf-8")).hexdigest()


def _plain_name(value: Any) -> bool:
    return (type(value) is str and 1 <= len(value) <= 255 and value.isprintable() and value.lower().endswith(".pdf")
            and not any(ord(char) < 32 or ord(char) == 127 for char in value))


def email_request(cfg: NativeConfig, row: dict) -> dict:
    """The closed SEND request for one SEALED n8n notification (docs/native_daily_claude_free.md 4.2).

    Refuses (no send) any row whose fields fall outside the workflow's closed vocabulary, so the Core
    never asks n8n to render something it would refuse."""
    dispatch_id = row["draft_id"]
    success = row["kind"] == KIND_SUCCESS
    released = row["status_text"] == HOLD_RELEASED_STATUS
    valid = (
        type(dispatch_id) is str and _DISPATCH_ID_RE.fullmatch(dispatch_id) is not None
        and row["kind"] in (KIND_SUCCESS, KIND_FAILURE) and row["stream"] in STREAM_LABELS
        and type(row["status_text"]) is str and _STATUS_TEXT_RE.fullmatch(row["status_text"]) is not None
        and (row["support_ref"] is None if success else
             type(row["support_ref"]) is str and _SUPPORT_REF_RE.fullmatch(row["support_ref"]) is not None)
        and (type(row["drive_file_id"]) is str and _DRIVE_FILE_ID_RE.fullmatch(row["drive_file_id"]) is not None
             if success else row["drive_file_id"] is None)
        and (_plain_name(row["display_filename"]) if success or released else True)
    )
    if not valid:
        raise NativeRefusal("EG_DAILY_EMAIL_FIELDS_INVALID")
    display = row["display_filename"] if success or released else None
    return {
        "schema": EMAIL_REQUEST_SCHEMA, "mode": "SEND", "notification_id": row["notification_id"],
        "dispatch_id": dispatch_id, "kind": row["kind"], "stream": row["stream"], "status_text": row["status_text"],
        "support_ref": row["support_ref"], "display_filename": display, "drive_file_id": row["drive_file_id"],
        "render_sha256": render_sha256(cfg, row),
    }


def _dispatch_marker(cfg: NativeConfig, notification_id: str) -> Path:
    return _outbox(cfg) / f"{notification_id}.n8n-dispatch.json"


def seal_n8n(store: NotificationStore, cfg: NativeConfig, notification_id: str, now_iso: str) -> dict:
    """SEAL one PENDING notification for the single n8n POST (C4). Returns the SEND request.

    1. A write-once outbox dispatch marker is created exclusively. If one already exists for a PENDING
       row (a restored store, or a crash between the two writes), the row goes to HOLD and nothing is
       ever sent for it.
    2. One transaction: PENDING -> SEALED with the Core-minted dispatch id bound into `draft_id`, plus
       the seal-ledger row. Only the process whose seal committed may POST.
    """
    import uuid

    if cfg.daily is None:
        raise NativeRefusal("EG_DAILY_CONFIG_REQUIRED")
    row = store.row(notification_id)
    if row["state"] != "PENDING":
        raise NativeRefusal("EG_NATIVE_NOTIFICATION_NOT_PENDING")
    if sends_counted(store, cfg, now_iso) >= cfg.max_gmail_sends:
        raise NativeRefusal("EG_NATIVE_EFFECT_CEILING_REACHED")
    dispatch_id = DISPATCH_PREFIX + uuid.uuid4().hex
    request = email_request(cfg, {**row, "draft_id": dispatch_id})
    marker = {"notification_id": notification_id, "dispatch_id": dispatch_id,
              "render_sha256": request["render_sha256"], "sealed_at": now_iso}
    try:
        _write_json_once(_dispatch_marker(cfg, notification_id), marker)
    except FileExistsError:
        # HOLD needs a bound id: the reserved all-zero dispatch id, which uuid4 never mints.
        with store.write() as conn:
            store._move(conn, notification_id, ("PENDING",), "HOLD", now_iso, draft_id=MARKER_HOLD_DISPATCH_ID)
        raise NativeRefusal("EG_DAILY_EMAIL_DISPATCH_MARKER_EXISTS", exit_code=EXIT_HOLD) from None
    with store.write() as conn:
        store._move(conn, notification_id, ("PENDING",), "SEALED", now_iso, draft_id=dispatch_id)
        conn.execute("INSERT INTO gmail_seal (notification_id, sealed_at) VALUES (?,?)", (notification_id, now_iso))
    return request


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def sends_counted(store: NotificationStore, cfg: NativeConfig, now_iso: str) -> int:
    """Sealed Gmail sends that count against the ceiling now (LIFETIME or the current PER_PERIOD)."""
    _key, start = ceiling_period(cfg, ms_from_iso(now_iso))
    return store.sealed_count() if start is None else store.sealed_count_since(start)


def ceiling_incidents(store: NotificationStore, streams: list[str], period_key: str, now_iso: str) -> int:
    """One FAILURE notification per stream per ceiling period when the Drive ceiling blocks its work.
    The Gmail ceiling never creates a notification (sending one could only hit the same ceiling)."""
    created = 0
    with store.write() as conn:
        for stream in streams:
            created += store._insert(
                conn, f"CEILING|DRIVE_UPLOAD|{stream}|{period_key}", now_iso, kind=KIND_FAILURE, stream=stream,
                status_text="DRIVE_CEILING_REACHED", support_ref="EG_NATIVE_EFFECT_CEILING_REACHED",
            )
    return created


def _year_folder_status(cause: str, year: str) -> dict[str, str]:
    return {"status_text": f"DRIVE_YEAR_{cause}_{year}", "support_ref": f"EG_DRIVE_YEAR_{cause}"}


def waiting_emails(cfg: NativeConfig) -> dict[str, str]:
    """The email of every cause for one sample bill, as Owner Email's PROBE names them (`waiting_emails`): the same
    text that the render check compares. The daily cutover check alone asks for them."""
    return {cause: "\n".join(message_for(cfg, {"kind": KIND_FAILURE, "stream": "EB_BILL", **_year_folder_status(cause, "2027")}))
            for cause in YEAR_FOLDER_WORDS}


def year_folder_incidents(store: NotificationStore, bills: list[tuple[dict, dict]], cause: str, year: str,
                          now_iso: str) -> int:
    """One FAILURE notification per waiting (invoice, Drive intent) and cause: the folder for `year` is not ready."""
    created = 0
    with store.write() as conn:
        for invoice, intent in bills:
            created += store._insert(
                conn, f"YEAR_FOLDER|{intent['intent_id']}|{cause}|{year}", now_iso, kind=KIND_FAILURE,
                stream=invoice["stream"], display_filename=invoice["display_filename"], **_year_folder_status(cause, year),
            )
    return created


def plan(store: NotificationStore, cfg: NativeConfig, now_iso: str) -> dict | None:
    """The oldest PENDING notification to send next, or None. Writes nothing."""
    pending = store.rows("state='PENDING'")
    if not pending:
        return None
    if sends_counted(store, cfg, now_iso) >= cfg.max_gmail_sends:
        return {"outcome": "NOTIFY_CEILING_REACHED", "pending_notifications": len(pending)}
    row = pending[0]
    return {"outcome": "NOTIFY_DRAFT", "notification_id": row["notification_id"], "kind": row["kind"],
            "stream": row["stream"]}


def record(store: NotificationStore, notification_id: str, evidence: dict, now_iso: str) -> dict:
    """Record the outcome of the one POST of the bound dispatch.

    evidence: {"transport": "N8N_OWNER_EMAIL", "outcome": "SENT" | "DENIED" | "ERROR" | "NO_RESPONSE",
               "draft_id": <the dispatch id>, "message_id"}
    SENT for the bound dispatch: SENT (also resolves UNKNOWN). DENIED: HOLD. ERROR/NO_RESPONSE: UNKNOWN.
    Never resent, and a Gmail failure never notifies about itself.
    """
    row = store.row(notification_id)
    outcome = evidence.get("outcome")
    if outcome not in ("SENT", "DENIED", "ERROR", "NO_RESPONSE"):
        raise NativeRefusal("EG_NATIVE_OUTCOME_INVALID")
    if row["state"] == "PENDING":
        raise NativeRefusal("EG_NATIVE_NOT_DISPATCHED")
    # Typed transport: only an n8n dispatch (egd- id) is recorded, and only with n8n transport evidence.
    # That evidence never resolves a row that was sent from a Gmail draft.
    if not str(row["draft_id"]).startswith(DISPATCH_PREFIX) or evidence.get("transport") != TRANSPORT_N8N:
        raise NativeRefusal("EG_NATIVE_TRANSPORT_MISMATCH")
    if outcome == "SENT":
        message_id = evidence.get("message_id")
        if evidence.get("draft_id") != row["draft_id"]:
            raise NativeRefusal("EG_NATIVE_DRAFT_NOT_BOUND")
        if type(message_id) is not str or not _PROVIDER_ID_RE.fullmatch(message_id):
            raise NativeRefusal("EG_NATIVE_GMAIL_EVIDENCE_INVALID")
        if row["state"] == "SENT":
            if row["message_id"] == message_id:
                return _result("notify-record", "REPLAY", EXIT_OK, notification_id=notification_id)
            raise NativeRefusal("EG_NATIVE_NOTIFICATION_CONFLICT")
        if row["state"] not in ("SEALED", "UNKNOWN"):
            raise NativeRefusal("EG_NATIVE_NOTIFICATION_CONFLICT")
        with store.write() as conn:
            store._move(conn, notification_id, ("SEALED", "UNKNOWN"), "SENT", now_iso, message_id=message_id)
        return _result("notify-record", "SENT", EXIT_OK, notification_id=notification_id)
    target = "HOLD" if outcome == "DENIED" else "UNKNOWN"
    if row["state"] == target:
        return _result("notify-record", "REPLAY", EXIT_HOLD, notification_id=notification_id)
    if row["state"] != "SEALED":
        raise NativeRefusal("EG_NATIVE_NOTIFICATION_CONFLICT")
    with store.write() as conn:
        store._move(conn, notification_id, ("SEALED",), target, now_iso)
    return _result("notify-record", target, EXIT_HOLD, notification_id=notification_id)


def summary(store: NotificationStore) -> dict:
    rows = store.rows()
    counts = {name: sum(1 for row in rows if row["state"] == name) for name in STATES}
    return {
        "counts": counts,
        "items": [{"kind": row["kind"], "stream": row["stream"], "state": row["state"],
                   "status": row["status_text"], "support_ref": row["support_ref"],
                   "display_filename": row["display_filename"]} for row in rows],
    }
