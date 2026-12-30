"""The native Core of the EnergyGrid daily run on the v4 state (#226 V3 G1).

`native_daily` drives these steps; this module decides, writes and verifies.

Core success for a stream is "archived and verified in Drive" (Web #226:6168033136).
Email is optional owner feedback in native_notify.py and never gates Drive work.

    acquire         portal -> archive -> admission -> named archive copy
    next_step       plan one Drive step (or one notification); no seal
    drive_seal      name free in a complete Drive listing -> seal -> write the synced file
                    one same-name file -> RECONCILE (no state change)
    drive_record    Google's SHA-256 + local mirror -> VERIFIED, else REJECTED or a later retry
    drive_adopt     the existing same-name file, exact bytes -> VERIFIED with no upload
    hold_release    operator only: one audited release of a held upload

The Core writes the PDF into the folder of the bill's own year, which Google Drive for desktop syncs. The year is
the one in front of the file name. The Core never makes a folder: a bill whose folder is not ready waits.
Every Drive step names a listing that this Core recorded from Drive Verify (n8n); nothing a caller
says about Drive is taken as evidence.

Authority stays in SQLite (StateV4Store). Every write is lease-fenced. A seal is durable
before the file is written. A crash after a seal leaves DISPATCHED, which the next run's
`acquire` or `next_step` turns into UNKNOWN; UNKNOWN is never written again and is resolved only by a late
VERIFIED receipt with the exact archive SHA-256. Files under the private outbox are evidence,
never authority.

The module imports no network, Google or process code. The CLI builds the real
portal adapters separately.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import stat
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .errors import AppError, ConfigError, OfflineV4Error
from .publication import ensure_no_reparse_components, validate_pdf

NATIVE_CONFIG_SCHEMA = "energygrid.native.v4.config.v1"
NATIVE_RESULT_SCHEMA = "energygrid.native.v4.result.v1"
MODE_UAT_SYNTHETIC = "UAT_SYNTHETIC"
MODE_UAT_PORTAL = "UAT_PORTAL"
# Production mode is deliberately absent: unattended production delivery needs its own authority.
NATIVE_MODES = (MODE_UAT_SYNTHETIC, MODE_UAT_PORTAL)
OWNER_TOKEN = "native-bridge"
LEASE_TTL_MS = 600_000
PDF_MIME = "application/pdf"
STREAM_LABELS = {"EB_BILL": "EB Bill", "TENANT_BILL": "Tenant Bill"}
MAX_RECIPIENTS = 5
MAX_EFFECT_CEILING = 20
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,63}", re.ASCII)
_DRIVE_ID_RE = re.compile(r"[A-Za-z0-9_-]{10,200}", re.ASCII)
_PROVIDER_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,200}", re.ASCII)
_INTENT_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,128}", re.ASCII)
YEAR_MARK = "{YYYY}"
_YEAR_RE = re.compile(r"20[0-9]{2}", re.ASCII)
_FOLDER_NAME_RE = re.compile(r"[A-Za-z0-9 ._()&+,-]+", re.ASCII)

# Exit codes follow the v3 core contract: 0 done or nothing to do, 10 retryable,
# 20 HOLD or uncertainty recorded, 64 refused with no state change.
EXIT_OK, EXIT_RETRY, EXIT_HOLD, EXIT_REFUSED = 0, 10, 20, 64
CEILING_LIFETIME, CEILING_PER_PERIOD = "LIFETIME", "PER_PERIOD"
MAX_CEILING_PERIOD_DAYS = 31


class NativeRefusal(OfflineV4Error):
    """A bridge refusal: nothing was written to SQLite."""

    def __init__(self, support_ref: str, exit_code: int = EXIT_REFUSED) -> None:
        super().__init__(support_ref, status="REFUSED", exit_code=exit_code)
        self.support_ref = support_ref


# ---------------------------------------------------------------------------
# Configuration (private, outside Git)
# ---------------------------------------------------------------------------


DRIVE_LOCAL_SYNC = "LOCAL_SYNC"


@dataclass(frozen=True)
class NativeDriveSettings:
    """Where the bills of both streams go: into the folder of their own year, below one parent folder."""

    parent_folder_id: str = field(repr=False)
    # The way down from the parent: 1 to 4 folder names with "/" between them and {YYYY} for the year.
    year_folder_path: str = field(repr=False)
    # The local folder Google Drive for desktop keeps in sync with the parent folder.
    synced_parent_folder: Path = field(repr=False)
    # Bills up to and including this year lie in the parent folder itself; None: every year has its folder.
    bills_in_parent_until_year: str | None


@dataclass(frozen=True)
class NativeGmailSettings:
    """Owner notifications. `account` is the expected sender (the account's default send-as address);
    `to` is exactly one private recipient. The email never carries the PDF."""

    account: str = field(repr=False)
    to: tuple[str, ...] = field(repr=False)
    subject_prefix: str = field(repr=False)


DAILY_SCHEMA = "energygrid.native_daily.v1"
_HEADER_NAME_RE = re.compile(r"X-[A-Za-z0-9-]{1,60}", re.ASCII)


@dataclass(frozen=True)
class NativeDailySettings:
    """The daily run (docs/native_daily_claude_free.md section 2). n8n is on 127.0.0.1;
    the webhook paths are fixed in n8n_loopback. The token file holds the existing monitor Header Auth
    value (C1)."""

    runs_root: Path = field(repr=False)
    drive_reader_account: str = field(repr=False)
    n8n_port: int
    token_file: Path = field(repr=False)
    header_name: str
    verify_window_minutes: int
    verify_poll_seconds: int
    run_deadline_minutes: int


@dataclass(frozen=True)
class NativeConfig:
    mode: str
    state_path: Path = field(repr=False)
    archive_root: Path = field(repr=False)
    temp_root: Path = field(repr=False)
    outbox_root: Path = field(repr=False)
    # User-facing archive: <root>/<EB Bill|Tenant Bill>/MMM YYYY - EnergyGrid - <label> - <portal filename>.pdf.
    # archive_root keeps the frozen internal v4 identity <EB Bill|Tenant Bill>/YYYY-MM-DD.pdf.
    named_archive_root: Path = field(repr=False)
    drive: NativeDriveSettings = field(repr=False)
    gmail: NativeGmailSettings = field(repr=False)
    max_drive_uploads: int
    max_gmail_sends: int
    synthetic_root: Path | None = field(default=None, repr=False)
    portal_config_path: Path | None = field(default=None, repr=False)
    inventory_ceiling: int = 200
    # P-4: LIFETIME (the UAT default: counts over the database's life) or PER_PERIOD (UTC calendar
    # buckets of ceiling_period_days days anchored at the Unix epoch).
    ceiling_mode: str = "LIFETIME"
    ceiling_period_days: int | None = None
    # UAT_PORTAL only, optional: the private Tenant Bill source config (tenant_source.py). Absent = UNBOUND.
    tenant_config_path: Path | None = field(default=None, repr=False)
    # The daily run. Only the commands that never touch Drive (init-uat, acquire, status) work without it.
    daily: NativeDailySettings | None = field(default=None, repr=False)


def _closed(value: Any, keys: set[str], label: str) -> dict[str, Any]:
    if type(value) is not dict or set(value) != keys:
        raise ConfigError(f"{label} has an invalid shape")
    return value


def _text(value: Any, label: str, *, max_length: int = 512) -> str:
    if type(value) is not str or not value or value != value.strip() or len(value) > max_length or not value.isprintable():
        raise ConfigError(f"{label} is invalid")
    return value


def _email(value: Any, label: str) -> str:
    text = _text(value, label, max_length=320)
    if not _EMAIL_RE.fullmatch(text):
        raise ConfigError(f"{label} is not a plain email address")
    return text


def _roots(checkout_root: Path | tuple[Path, ...] | None) -> tuple[Path, ...]:
    if checkout_root is None:
        return ()
    return (checkout_root,) if isinstance(checkout_root, Path) else tuple(checkout_root)


def _private_path(value: Any, label: str, checkout_root: Path | tuple[Path, ...] | None) -> Path:
    text = _text(value, label, max_length=1024)
    path = Path(text)
    if not path.is_absolute() or text.startswith("\\\\") or text.startswith("//"):
        raise ConfigError(f"{label} must be an absolute local path (no UNC)")
    ensure_no_reparse_components(path)
    # Resolved comparison, so 8.3 short names and `..` cannot hide a checkout path.
    resolved = path.resolve(strict=False)
    for root in _roots(checkout_root):
        root = root.resolve(strict=False)
        if resolved == root or root in resolved.parents:
            # Private bills, payloads and state must never live in a Git checkout.
            raise ConfigError(f"{label} must be outside the repository checkout")
    return path


def _drive_settings(value: Any, checkout_root: Path | tuple[Path, ...] | None) -> NativeDriveSettings:
    raw = _closed(value, {"account", "mode", "parent_folder_id", "year_folder_path", "synced_parent_folder",
                          "bills_in_parent_until_year"}, "drive")
    if raw["mode"] != DRIVE_LOCAL_SYNC:
        raise ConfigError("drive.mode must be LOCAL_SYNC")
    _email(raw["account"], "drive.account")  # for whoever reads the config: the owner of the Drive folder
    parent, path, until = raw["parent_folder_id"], raw["year_folder_path"], raw["bills_in_parent_until_year"]
    if type(parent) is not str or not _DRIVE_ID_RE.fullmatch(parent):
        raise ConfigError("drive.parent_folder_id is invalid")
    # The rule of Drive Verify (Plan Year Folder), and no name that Windows would change: it drops an end dot.
    names = path.split("/") if type(path) is str else []
    if (not 1 <= len(names) <= 4 or len(path) > 120 or YEAR_MARK not in path
            or not all(_FOLDER_NAME_RE.fullmatch(name.replace(YEAR_MARK, "2027")) and name == name.strip()
                       and not name.endswith(".") for name in names)):
        raise ConfigError("drive.year_folder_path must be 1 to 4 plain folder names with {YYYY} for the year")
    if until is not None and not is_year(until):
        raise ConfigError("drive.bills_in_parent_until_year must be a year as text, or null")
    return NativeDriveSettings(
        parent_folder_id=parent, year_folder_path=path, bills_in_parent_until_year=until,
        synced_parent_folder=_private_path(raw["synced_parent_folder"], "drive.synced_parent_folder", checkout_root))


def _ceiling(value: Any, label: str) -> int:
    if type(value) is not int or not 0 <= value <= MAX_EFFECT_CEILING:
        raise ConfigError(f"{label} must be an integer from 0 to {MAX_EFFECT_CEILING}")
    return value


def load_native_config(raw: Any, *, checkout_root: Path | tuple[Path, ...] | None) -> NativeConfig:
    """Load the closed native bridge config. No key is optional and no value is coerced."""
    common = {"schema", "mode", "state_path", "archive_root", "named_archive_root", "temp_root", "outbox_root",
              "drive", "gmail", "effect_ceiling"}
    if type(raw) is not dict or raw.get("schema") != NATIVE_CONFIG_SCHEMA:
        raise ConfigError("native config schema is invalid")
    mode = raw.get("mode")
    # `daily` is optional in both modes: only the commands that never touch Drive work without it.
    common = common | ({"daily"} & set(raw)) if type(raw) is dict else common
    if mode == MODE_UAT_SYNTHETIC:
        data = _closed(raw, common | {"synthetic_root"}, "native config")
    elif mode == MODE_UAT_PORTAL:
        # The Tenant source is the one optional key: present binds Tenant Bill, absent leaves it UNBOUND.
        portal_keys = common | {"portal_config_path"}
        data = _closed(raw, portal_keys | ({"tenant_config_path"} & set(raw)), "native config")
    else:
        raise ConfigError("native config mode must be UAT_SYNTHETIC or UAT_PORTAL")
    paths = {name: _private_path(data[name], name, checkout_root)
             for name in ("state_path", "archive_root", "named_archive_root", "temp_root", "outbox_root")}
    internal = paths["archive_root"].resolve(strict=False)
    named = paths["named_archive_root"].resolve(strict=False)
    if internal == named or internal in named.parents or named in internal.parents:
        raise ConfigError("named_archive_root must be separate from archive_root")
    drive = _drive_settings(data["drive"], checkout_root)
    gmail_raw = _closed(data["gmail"], {"account", "to", "subject_prefix", "attach_pdf"}, "gmail")
    to = gmail_raw["to"]
    if type(to) is not list or len(to) != 1:
        raise ConfigError("gmail.to must list exactly one recipient")
    recipients = tuple(_email(item, "gmail.to") for item in to)
    subject_prefix = _text(gmail_raw["subject_prefix"], "gmail.subject_prefix", max_length=60)
    if gmail_raw["attach_pdf"] is not False:
        raise ConfigError("gmail.attach_pdf must be false")
    ceiling_raw = data["effect_ceiling"]
    ceiling_mode = ceiling_raw.get("mode", CEILING_LIFETIME) if type(ceiling_raw) is dict else None
    if ceiling_mode == CEILING_PER_PERIOD:
        ceiling = _closed(ceiling_raw, {"mode", "period_days", "drive_uploads", "gmail_sends"}, "effect_ceiling")
        period_days = ceiling["period_days"]
        if type(period_days) is not int or not 1 <= period_days <= MAX_CEILING_PERIOD_DAYS:
            raise ConfigError(f"effect_ceiling.period_days must be an integer from 1 to {MAX_CEILING_PERIOD_DAYS}")
    elif ceiling_mode == CEILING_LIFETIME:
        keys = {"drive_uploads", "gmail_sends"} | ({"mode"} & set(ceiling_raw))
        ceiling = _closed(ceiling_raw, keys, "effect_ceiling")
        period_days = None
    else:
        raise ConfigError("effect_ceiling.mode must be LIFETIME or PER_PERIOD")
    synthetic_root = portal_config = tenant_config = None
    if mode == MODE_UAT_SYNTHETIC:
        synthetic_root = _private_path(data["synthetic_root"], "synthetic_root", checkout_root)
    else:
        portal_config = _private_path(data["portal_config_path"], "portal_config_path", checkout_root)
        if "tenant_config_path" in data:
            tenant_config = _private_path(data["tenant_config_path"], "tenant_config_path", checkout_root)
    daily = None
    if "daily" in data:
        daily = _daily_settings(data["daily"], checkout_root)
    return NativeConfig(
        mode=mode,
        drive=drive,
        gmail=NativeGmailSettings(
            account=_email(gmail_raw["account"], "gmail.account"), to=recipients, subject_prefix=subject_prefix,
        ),
        max_drive_uploads=_ceiling(ceiling["drive_uploads"], "effect_ceiling.drive_uploads"),
        max_gmail_sends=_ceiling(ceiling["gmail_sends"], "effect_ceiling.gmail_sends"),
        ceiling_mode=ceiling_mode,
        ceiling_period_days=period_days,
        synthetic_root=synthetic_root,
        portal_config_path=portal_config,
        tenant_config_path=tenant_config,
        daily=daily,
        **paths,
    )


def _bounded_int(value: Any, label: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(f"{label} must be an integer from {low} to {high}")
    return value


def _daily_settings(value: Any, checkout_root: Path | tuple[Path, ...] | None) -> NativeDailySettings:
    raw = _closed(value, {"schema", "runs_root", "drive_reader_account", "n8n", "verify_window_minutes",
                          "verify_poll_seconds", "run_deadline_minutes"}, "daily")
    if raw["schema"] != DAILY_SCHEMA:
        raise ConfigError("daily.schema is invalid")
    n8n = _closed(raw["n8n"], {"port", "token_file", "header_name"}, "daily.n8n")
    header = n8n["header_name"]
    if type(header) is not str or not _HEADER_NAME_RE.fullmatch(header):
        raise ConfigError("daily.n8n.header_name is invalid")
    window = _bounded_int(raw["verify_window_minutes"], "daily.verify_window_minutes", 1, 60)
    deadline = _bounded_int(raw["run_deadline_minutes"], "daily.run_deadline_minutes", 10, 150)
    if window >= deadline:
        raise ConfigError("daily.verify_window_minutes must be shorter than daily.run_deadline_minutes")
    return NativeDailySettings(
        runs_root=_private_path(raw["runs_root"], "daily.runs_root", checkout_root),
        drive_reader_account=_email(raw["drive_reader_account"], "daily.drive_reader_account"),
        n8n_port=_bounded_int(n8n["port"], "daily.n8n.port", 1, 65535),
        token_file=_private_path(n8n["token_file"], "daily.n8n.token_file", checkout_root),
        header_name=header,
        verify_window_minutes=window,
        verify_poll_seconds=_bounded_int(raw["verify_poll_seconds"], "daily.verify_poll_seconds", 15, 300),
        run_deadline_minutes=deadline,
    )


# ---------------------------------------------------------------------------
# Synthetic UAT portal (local files only)
# ---------------------------------------------------------------------------

SYNTHETIC_NAMESPACE = "UAT-SYNTHETIC-ENERGYGRID"
SYNTHETIC_EVIDENCE = "EG_UAT_SYNTHETIC_SOURCE"


class SyntheticPortalAdapter:
    """Serves synthetic PDFs from `<synthetic_root>/<STREAM>/` per `inventory.json`. No network.

    inventory.json: {"EB_BILL": [{"filename": "...pdf", "date": "YYYY-MM-DD"}], "TENANT_BILL": [...]}
    """

    def __init__(self, root: Path, stream: str) -> None:
        from .invoice import Stream

        self._root = root
        self._stream = Stream(stream)
        self._issued: tuple = ()
        self.inventory_calls = 0
        self.acquire_calls = 0

    def inventory(self, safety_ceiling: int):
        from .errors import SourceContractError
        from .invoice import DATE_PROFILE_ISO_V1, Candidate, InventorySnapshot

        self.inventory_calls += 1
        self._issued = ()
        try:
            listing = json.loads((self._root / "inventory.json").read_text(encoding="utf-8"))[self._stream.value]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise SourceContractError("EG_UAT_SYNTHETIC_INVENTORY_INVALID") from exc
        if type(listing) is not list or len(listing) > safety_ceiling:
            raise SourceContractError("EG_UAT_SYNTHETIC_INVENTORY_INVALID")
        candidates = tuple(
            Candidate.create(
                stream=self._stream, source_namespace=SYNTHETIC_NAMESPACE, source_filename=item["filename"],
                raw_date=item["date"], date_profile=DATE_PROFILE_ISO_V1, evidence_ref=SYNTHETIC_EVIDENCE,
                fetch_handle={"filename": item["filename"]},
            )
            for item in listing
        )
        self._issued = candidates
        return InventorySnapshot(
            stream=self._stream, source_namespace=SYNTHETIC_NAMESPACE, date_profile=DATE_PROFILE_ISO_V1,
            completeness_witness="EG_UAT_SYNTHETIC_COMPLETE", candidates=candidates,
        )

    def acquire(self, candidate, destination: Path) -> str:
        from .errors import SourceContractError

        if not any(candidate is issued for issued in self._issued):
            raise SourceContractError("EG_FETCH_HANDLE_INVALID")
        self.acquire_calls += 1
        source = self._root / self._stream.value / candidate.source_filename
        try:
            destination.write_bytes(source.read_bytes())
        except OSError as exc:
            raise SourceContractError("EG_UAT_SYNTHETIC_ARTIFACT_MISSING") from exc
        return candidate.source_filename


def synthetic_pdf(label: str) -> bytes:
    """A small valid synthetic PDF. It carries no private data."""
    text = f"EnergyGrid UAT synthetic invoice {label}. Not a real bill."
    stream = f"BT /F1 12 Tf 50 750 Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    return bytes(out)


def write_synthetic_fixture(root: Path, listing: dict[str, list[tuple[str, str]]]) -> None:
    """Create a synthetic UAT portal under `root`: inventory.json plus one PDF per entry."""
    inventory: dict[str, list[dict[str, str]]] = {}
    for stream in ("EB_BILL", "TENANT_BILL"):
        folder = root / stream
        folder.mkdir(parents=True, exist_ok=True)
        inventory[stream] = []
        for filename, day in listing.get(stream, []):
            date.fromisoformat(day)
            if type(filename) is not str or Path(filename).name != filename or filename in ("", ".", ".."):
                raise ConfigError("synthetic listing filename must be a plain file name")
            (folder / filename).write_bytes(synthetic_pdf(f"{stream} {day} {filename}"))
            inventory[stream].append({"filename": filename, "date": day})
    (root / "inventory.json").write_text(json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Bridge session helpers
# ---------------------------------------------------------------------------


def _iso(now_ms: int) -> str:
    return datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ms_from_iso(value: str) -> int:
    """Inverse of _iso (second precision, UTC)."""
    parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return int(parsed.timestamp()) * 1000


def new_run_id() -> str:
    return str(uuid.uuid4())


@contextlib.contextmanager
def _session(state, now_ms: int, cfg: NativeConfig) -> Iterator[None]:
    """Hold the v4 lease for one bridge command. A held lease refuses with exit 10 and no mutation.

    A version-5 state is first checked against the dependent-store history bound at its switch
    (verify_history); a mismatch refuses before the lease is taken, so nothing is written."""
    verify_history(state, cfg)
    state.acquire_lease(OWNER_TOKEN, now_ms=now_ms, ttl_ms=LEASE_TTL_MS)
    try:
        yield
    finally:
        state.release_lease(OWNER_TOKEN)


def _check_intent_id(intent_id: Any) -> str:
    if type(intent_id) is not str or not _INTENT_ID_RE.fullmatch(intent_id):
        raise NativeRefusal("EG_NATIVE_INTENT_ID_INVALID")
    return intent_id


def _outbox(cfg: NativeConfig) -> Path:
    ensure_no_reparse_components(cfg.outbox_root)
    cfg.outbox_root.mkdir(parents=True, exist_ok=True)
    return cfg.outbox_root


def _write_json_once(path: Path, document: dict) -> None:
    """Write-once evidence: an existing file is never replaced."""
    with open(path, "x", encoding="utf-8") as handle:
        json.dump(document, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def load_evidence(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise NativeRefusal("EG_NATIVE_EVIDENCE_MISSING") from None
    except (OSError, ValueError):
        raise NativeRefusal("EG_NATIVE_EVIDENCE_UNREADABLE") from None
    if type(value) is not dict:
        raise NativeRefusal("EG_NATIVE_EVIDENCE_UNREADABLE")
    return value


def _invoice_for_intent(state, intent_id: str) -> tuple[dict, dict]:
    intent = state.intent(intent_id)
    if intent is None:
        raise NativeRefusal("EG_NATIVE_INTENT_UNKNOWN")
    rows = [row for stream in STREAM_LABELS for row in state.invoices_for_stream(stream)
            if row["invoice_key"] == intent["invoice_key"]]
    if len(rows) != 1:
        raise NativeRefusal("EG_NATIVE_INTENT_UNKNOWN")
    return intent, rows[0]


def drive_stream_step(state, stream: str) -> tuple[str, str | None, dict | None, dict | None]:
    """Plan one stream's next Drive step: (STEP | BLOCKED | IDLE, support_ref, invoice, intent).

    Core success is Drive only, so the v4 GMAIL_SEND intents are not used by the bridge. Invoices
    are taken oldest first; a HOLD, UNKNOWN or in-flight Drive intent blocks only its own stream.
    """
    for invoice in state.invoices_for_stream(stream):
        drive = state.intents_for_invoice(invoice["invoice_key"])["DRIVE_UPLOAD"]
        if drive["state"] == "VERIFIED":
            continue
        if drive["state"] == "PENDING":
            return "STEP", None, invoice, drive
        if drive["state"] == "DISPATCHED":
            return "BLOCKED", "EG_V4_INTENT_IN_FLIGHT", None, None
        return "BLOCKED", drive["support_ref"] or "EG_V4_INTENT_HELD", None, None
    return "IDLE", None, None, None


def _archive_matches(cfg: NativeConfig, invoice: dict) -> bool:
    """Read-only re-check that the archived bytes still are the admitted invoice (no state change)."""
    path = cfg.archive_root / invoice["archive_relpath"]
    try:
        ensure_no_reparse_components(path)
        payload = path.read_bytes()
    except (AppError, OSError):
        return False
    return hashlib.sha256(payload).hexdigest() == invoice["sha256"] and len(payload) == invoice["byte_size"]


def reconcile_candidate(state, cfg: NativeConfig, stream: str) -> tuple[dict, dict] | None:
    """P-3: the head-of-stream Drive intent that was sealed but never recorded, if it can be
    reconciled read-only: DISPATCHED or UNKNOWN, a sealed dispatch row, archive bytes still equal to
    the Core hash, and the local mirror holding exactly those bytes. Reads only.

    Only the oldest unresolved invoice of the stream is considered (FIFO), so a HOLD ahead of it is
    never skipped. The daily run then waits for the file in Drive and records it late; nothing is
    re-sealed, rewritten, re-uploaded or re-sent.
    """
    for invoice in state.invoices_for_stream(stream):
        drive = state.intents_for_invoice(invoice["invoice_key"])["DRIVE_UPLOAD"]
        if drive["state"] == "VERIFIED":
            continue
        if (drive["state"] in ("DISPATCHED", "UNKNOWN") and state.dispatch_row(drive["intent_id"]) is not None
                and _archive_matches(cfg, invoice) and _local_mirror_verdict(cfg, invoice) is True):
            return invoice, drive
        return None
    return None


def waiting_uploads(state, cfg: NativeConfig, tried: frozenset[str] = frozenset()) -> dict[str, tuple[dict, dict]]:
    """Each stream's upload that is written but not recorded, can still be checked and is not in `tried`,
    as {stream: (invoice, intent)}. Reads only."""
    found = {stream: reconcile_candidate(state, cfg, stream) for stream in STREAM_LABELS}
    return {stream: pair for stream, pair in found.items() if pair is not None and pair[1]["intent_id"] not in tried}


def _intent_ids(uploads: dict[str, tuple[dict, dict]]) -> frozenset[str]:
    return frozenset(intent["intent_id"] for _invoice, intent in uploads.values())


def _current_step(state, intent_id: str, action: str) -> tuple[dict, dict]:
    """The intent must be PENDING and be exactly the next planned Drive step of its stream (FIFO)."""
    intent, invoice = _invoice_for_intent(state, intent_id)
    if intent["action"] != action or action != "DRIVE_UPLOAD":
        raise NativeRefusal("EG_NATIVE_ACTION_MISMATCH")
    if intent["state"] != "PENDING":
        raise NativeRefusal("EG_NATIVE_INTENT_NOT_PENDING")
    kind, _ref, _invoice, planned = drive_stream_step(state, invoice["stream"])
    if kind != "STEP" or planned["intent_id"] != intent_id:
        raise NativeRefusal("EG_NATIVE_STEP_NOT_PLANNED")
    return intent, invoice


def _verified_payload(state, cfg: NativeConfig, intent_id: str, invoice: dict, run_id: str, now_iso: str) -> bytes | None:
    """Re-check the archived bytes immediately before any seal. A failure HOLDs the PENDING intent."""
    path = cfg.archive_root / invoice["archive_relpath"]
    try:
        ensure_no_reparse_components(path)
        info = validate_pdf(path)
        payload = path.read_bytes()
    except (AppError, OSError):
        state.hold_pending(intent_id, support_ref="EG_V4_ARCHIVE_UNREADABLE", run_id=run_id, now_iso=now_iso)
        return None
    digest = hashlib.sha256(payload).hexdigest()
    if digest != invoice["sha256"] or info.sha256 != digest or len(payload) != invoice["byte_size"]:
        state.hold_pending(intent_id, support_ref="EG_V4_ARCHIVE_IDENTITY_CHANGED", run_id=run_id, now_iso=now_iso)
        return None
    return payload


def named_archive_path(cfg: NativeConfig, invoice: dict) -> Path:
    return cfg.named_archive_root / STREAM_LABELS[invoice["stream"]] / invoice["display_filename"]


def _named_archive_state(cfg: NativeConfig, invoice: dict) -> str:
    """Read only: PRESENT (exact bytes), MISSING or CONFLICT."""
    return _file_state(named_archive_path(cfg, invoice), invoice)


def is_year(value: Any) -> bool:
    """A year as Drive Verify takes it: text of four digits that starts with 20."""
    return type(value) is str and _YEAR_RE.fullmatch(value) is not None


def folder_year(cfg: NativeConfig, year: str) -> str | None:
    """The year whose folder takes the bills of `year`, or None: they lie in the parent folder itself."""
    until = cfg.drive.bills_in_parent_until_year
    return None if until is not None and year <= until else year


def bill_folder_year(cfg: NativeConfig, invoice: dict) -> str | None:
    """`folder_year` of one bill. Its year is the one in front of its file name: both come from the stored
    invoice date, never from the day the bill arrives."""
    return folder_year(cfg, invoice["invoice_date"][:4])


def year_sync_folder(cfg: NativeConfig, year: str | None) -> Path:
    """The synced folder of a year, or the synced parent folder itself (None). It is never made here: a person makes
    it in Google Drive."""
    parent = cfg.drive.synced_parent_folder
    return parent if year is None else parent.joinpath(*cfg.drive.year_folder_path.replace(YEAR_MARK, year).split("/"))


def sync_folder(cfg: NativeConfig, invoice: dict) -> Path:
    """The synced folder this bill belongs in."""
    return year_sync_folder(cfg, bill_folder_year(cfg, invoice))


def sync_path(cfg: NativeConfig, invoice: dict) -> Path:
    return sync_folder(cfg, invoice) / invoice["display_filename"]


def _file_state(path: Path, invoice: dict) -> str:
    """Read only: PRESENT (the exact archive bytes), MISSING or CONFLICT."""
    try:
        ensure_no_reparse_components(path)
        data = path.read_bytes()
    except FileNotFoundError:
        return "MISSING"
    except (AppError, OSError):
        return "CONFLICT"
    same = hashlib.sha256(data).hexdigest() == invoice["sha256"] and len(data) == invoice["byte_size"]
    return "PRESENT" if same else "CONFLICT"


def _local_mirror_verdict(cfg: NativeConfig, invoice: dict) -> bool | None:
    """The Drive file's local mirror holds the exact archive bytes (True), other bytes
    (False), or is not there yet (None). Drive for desktop serves it from the synced copy."""
    state = _file_state(sync_path(cfg, invoice), invoice)
    return None if state == "MISSING" else state == "PRESENT"


STAGE_PREFIX = ".eg-stage-"
STAGE_SUFFIX = ".part"
_STAGE_NAME_RE = re.compile(r"\.eg-stage-[0-9a-f]{32}\.part", re.ASCII)


def sync_folder_problem(folder: Path) -> str | None:
    """None when a synced folder can be written now; otherwise a closed reference. Reads only.

    Absent (Drive for desktop not mounted), not a directory, or containing a reparse point in its
    path: no seal may happen (P-2), and nothing is ever written outside the configured folder.
    """
    try:
        ensure_no_reparse_components(folder)
        metadata = folder.lstat()
    except FileNotFoundError:
        return "EG_NATIVE_SYNC_FOLDER_UNAVAILABLE"
    except (AppError, OSError):
        return "EG_NATIVE_SYNC_FOLDER_UNSAFE"
    if not stat.S_ISDIR(metadata.st_mode):
        return "EG_NATIVE_SYNC_FOLDER_UNAVAILABLE"
    return None


def clean_stale_stages(folder: Path) -> int:
    """Remove staging files a crashed run left behind. Only exact Core staging names are touched.

    Callers hold the v4 lease, so no live writer owns one of these files.
    """
    removed = 0
    try:
        ensure_no_reparse_components(folder)
        entries = list(folder.iterdir())
    except (AppError, OSError):
        return 0
    for entry in entries:
        if not _STAGE_NAME_RE.fullmatch(entry.name):
            continue
        try:
            if stat.S_ISREG(entry.lstat().st_mode):
                entry.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def publish_staged(folder: Path, name: str, payload: bytes) -> None:
    """Publish `payload` as `folder/name` in one step, never replacing a file (H-4).

    The bytes are first written and flushed to disk under a Core staging name in the same folder,
    then moved to the final name with MoveFileExW (no replace, write-through). A crash or error at
    any point leaves no partial file under the final name; the staging file is removed here or by
    `clean_stale_stages` on the next run. Raises on failure; the caller re-judges the final name.
    """
    from .publication import publish_no_replace

    ensure_no_reparse_components(folder)
    staged = folder / f"{STAGE_PREFIX}{uuid.uuid4().hex}{STAGE_SUFFIX}"
    try:
        with open(staged, "xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        publish_no_replace(staged, folder / name)
    finally:
        with contextlib.suppress(OSError):
            staged.unlink()


def _write_sync_file(cfg: NativeConfig, invoice: dict, payload: bytes) -> bool:
    """Publish the file once in the synced folder (staged, atomic, never overwrite)."""
    path = sync_path(cfg, invoice)
    try:
        publish_staged(path.parent, path.name, payload)
    except (AppError, OSError):
        return _file_state(path, invoice) == "PRESENT"
    return _file_state(path, invoice) == "PRESENT"


def _ensure_named_archive(state, cfg: NativeConfig, invoice: dict, drive_intent_id: str, payload: bytes,
                          run_id: str, now_iso: str) -> tuple[str, str | None]:
    """Publish the user-facing copy once, never overwriting. Returns (status, support_ref).

    PRESENT: the copy holds the exact archive bytes. HOLD: a different file already has that name, so
    the PENDING Drive intent is held (no Drive or Gmail effect for the invoice). UNAVAILABLE: a transient
    I/O failure; nothing was written to SQLite and a later call may succeed.
    """
    from .publication import publish_no_replace

    status = _named_archive_state(cfg, invoice)
    if status == "PRESENT":
        return "PRESENT", None
    if status == "MISSING":
        path = named_archive_path(cfg, invoice)
        temporary = path.with_name(f".eg-named-{uuid.uuid4().hex}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            ensure_no_reparse_components(path.parent)
            with open(temporary, "xb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            publish_no_replace(temporary, path)
        except (AppError, OSError):
            with contextlib.suppress(OSError):
                temporary.unlink()
            # The destination may have appeared meanwhile; re-judge it below without overwriting.
        status = _named_archive_state(cfg, invoice)
        if status == "PRESENT":
            return "PRESENT", None
        if status == "MISSING":
            return "UNAVAILABLE", "EG_NATIVE_NAMED_ARCHIVE_UNAVAILABLE"
    state.hold_pending(drive_intent_id, support_ref="EG_NATIVE_NAMED_ARCHIVE_CONFLICT", run_id=run_id, now_iso=now_iso)
    return "HOLD", "EG_NATIVE_NAMED_ARCHIVE_CONFLICT"


def ceiling_period(cfg: NativeConfig, now_ms: int) -> tuple[str, str | None]:
    """(period key, period start ISO) for the effect ceilings (P-4). LIFETIME: ("LIFETIME", None).

    PER_PERIOD buckets are whole UTC days counted from the Unix epoch, period_days long, so the
    boundary is deterministic: no local time zone, no DST and no wall-clock reset moves it.
    """
    if cfg.ceiling_mode != CEILING_PER_PERIOD:
        return CEILING_LIFETIME, None
    day = now_ms // 86_400_000
    bucket = day // cfg.ceiling_period_days
    start_ms = bucket * cfg.ceiling_period_days * 86_400_000
    start = _iso(start_ms)
    return f"P{cfg.ceiling_period_days}D-{start[:10]}", start


def drive_dispatches_counted(state, cfg: NativeConfig, now_ms: int) -> int:
    """Sealed Drive dispatches that count against the ceiling now. A sealed dispatch counts whether or
    not it later succeeded, so a possibly-made effect is never forgotten."""
    _key, start = ceiling_period(cfg, now_ms)
    if start is None:
        return state.dispatch_count("DRIVE_UPLOAD")
    return state.dispatch_count_since("DRIVE_UPLOAD", start)


def _at_ceiling(state, cfg: NativeConfig, action: str, now_ms: int) -> bool:
    return drive_dispatches_counted(state, cfg, now_ms) >= cfg.max_drive_uploads


def _check_ceiling(state, cfg: NativeConfig, action: str, now_ms: int) -> None:
    if _at_ceiling(state, cfg, action, now_ms):
        raise NativeRefusal("EG_NATIVE_EFFECT_CEILING_REACHED")


def verified_drive_file_id(state, invoice: dict) -> str | None:
    """The file id of the invoice's VERIFIED Drive upload, from the Core receipt."""
    drive_intent = state.intents_for_invoice(invoice["invoice_key"])["DRIVE_UPLOAD"]
    if drive_intent["state"] != "VERIFIED":
        return None
    reference = state.verified_provider_ref(drive_intent["intent_id"])
    if type(reference) is not str or not reference.startswith("gdrive:"):
        return None
    file_id = reference[len("gdrive:"):]
    return file_id if _PROVIDER_ID_RE.fullmatch(file_id) else None


def _notification_store(cfg: NativeConfig):
    from .native_notify import NotificationStore, store_path

    return NotificationStore(store_path(cfg))


def _sweep_notifications(state, cfg: NativeConfig, now_iso: str) -> None:
    """Record the success or failure notifications the current Drive state calls for (idempotent)."""
    from . import native_notify

    with _notification_store(cfg) as store:
        native_notify.sweep(state, store, now_iso, unchecked=_intent_ids(waiting_uploads(state, cfg)))


# ---------------------------------------------------------------------------
# Hash provenance (H-3)
#
# A Drive receipt's provider_sha256 must equal the Core hash for a VERIFIED state (v4 trigger). That
# value comes from the synced local mirror, not from bytes Drive returned. This Core-owned,
# append-only store says which method produced each verification. The schema also allows the method
# of the first test uploads (PROVIDER_READBACK_SHA256): those rows stay readable, no code writes it.
# Receipts recorded before the store existed are reported as UNRECORDED_LEGACY and never relabelled.
# ---------------------------------------------------------------------------

HASH_LOCAL_MIRROR = "LOCAL_MIRROR_SHA256"
HASH_UNRECORDED = "UNRECORDED_LEGACY"
_PROVENANCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS drive_hash_provenance (
  intent_id TEXT PRIMARY KEY CHECK (length(intent_id) BETWEEN 8 AND 128),
  method TEXT NOT NULL CHECK (method IN ('LOCAL_MIRROR_SHA256','PROVIDER_READBACK_SHA256')),
  sha256 TEXT NOT NULL CHECK (length(sha256)=64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  provider_ref TEXT NOT NULL CHECK (length(provider_ref) BETWEEN 1 AND 128),
  recorded_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS drive_hash_provenance_no_update BEFORE UPDATE ON drive_hash_provenance
BEGIN SELECT RAISE(ABORT,'EG_NATIVE_PROVENANCE_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS drive_hash_provenance_no_delete BEFORE DELETE ON drive_hash_provenance
BEGIN SELECT RAISE(ABORT,'EG_NATIVE_PROVENANCE_IMMUTABLE'); END;
CREATE TABLE IF NOT EXISTS drive_remote_listing (
  nonce TEXT PRIMARY KEY CHECK (length(nonce)=32 AND nonce NOT GLOB '*[^0-9a-f]*'),
  folder_id TEXT NOT NULL CHECK (length(folder_id) BETWEEN 10 AND 200),
  listing_sha256 TEXT NOT NULL CHECK (length(listing_sha256)=64 AND listing_sha256 NOT GLOB '*[^0-9a-f]*'),
  file_count INTEGER NOT NULL CHECK (file_count >= 0),
  obtained_at TEXT NOT NULL CHECK (length(obtained_at)=20)
);
CREATE TABLE IF NOT EXISTS drive_remote_attestation (
  intent_id TEXT PRIMARY KEY CHECK (length(intent_id) BETWEEN 8 AND 128),
  file_id TEXT NOT NULL CHECK (length(file_id) BETWEEN 1 AND 200),
  sha256 TEXT NOT NULL CHECK (length(sha256)=64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  byte_size INTEGER NOT NULL CHECK (byte_size > 0),
  listing_nonce TEXT NOT NULL REFERENCES drive_remote_listing(nonce),
  recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS remote_verify_policy (
  policy TEXT PRIMARY KEY CHECK (policy='GOOGLE_SHA256_REQUIRED'),
  latched_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS drive_remote_listing_no_update BEFORE UPDATE ON drive_remote_listing
BEGIN SELECT RAISE(ABORT,'EG_NATIVE_PROVENANCE_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS drive_remote_listing_no_delete BEFORE DELETE ON drive_remote_listing
BEGIN SELECT RAISE(ABORT,'EG_NATIVE_PROVENANCE_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS drive_remote_attestation_no_update BEFORE UPDATE ON drive_remote_attestation
BEGIN SELECT RAISE(ABORT,'EG_NATIVE_PROVENANCE_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS drive_remote_attestation_no_delete BEFORE DELETE ON drive_remote_attestation
BEGIN SELECT RAISE(ABORT,'EG_NATIVE_PROVENANCE_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS remote_verify_policy_no_update BEFORE UPDATE ON remote_verify_policy
BEGIN SELECT RAISE(ABORT,'EG_NATIVE_PROVENANCE_IMMUTABLE'); END;
CREATE TRIGGER IF NOT EXISTS remote_verify_policy_no_delete BEFORE DELETE ON remote_verify_policy
BEGIN SELECT RAISE(ABORT,'EG_NATIVE_PROVENANCE_IMMUTABLE'); END;
"""


def provenance_path(cfg: NativeConfig) -> Path:
    return cfg.state_path.with_name(cfg.state_path.stem + ".provenance.sqlite")


@contextlib.contextmanager
def _provenance(cfg: NativeConfig, *, create: bool) -> Iterator[Any]:
    path = provenance_path(cfg)
    if not create and not path.exists():
        yield None
        return
    connection = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    try:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        connection.executescript(_PROVENANCE_SCHEMA)
        yield connection
    finally:
        connection.close()


def _record_provenance(cfg: NativeConfig, intent_id: str, method: str, sha256: str, provider_ref: str,
                       now_iso: str) -> None:
    """Write-once: the first method recorded for an intent stands. Called before the receipt, so a
    crash between the two leaves an honest label for a receipt that may follow."""
    with _provenance(cfg, create=True) as connection:
        connection.execute(
            "INSERT OR IGNORE INTO drive_hash_provenance (intent_id, method, sha256, provider_ref, recorded_at) "
            "VALUES (?,?,?,?,?)",
            (intent_id, method, sha256, provider_ref, now_iso),
        )


def hash_provenance(cfg: NativeConfig | None, intent_id: str) -> str:
    """The recorded verification method for an intent, or UNRECORDED_LEGACY. Reads only."""
    if cfg is None:
        return HASH_UNRECORDED
    with _provenance(cfg, create=False) as connection:
        if connection is None:
            return HASH_UNRECORDED
        row = connection.execute("SELECT method FROM drive_hash_provenance WHERE intent_id=?", (intent_id,)).fetchone()
    return row[0] if row is not None else HASH_UNRECORDED


# ---------------------------------------------------------------------------
# Google-side verification (C2, C3)
#
# Drive Verify (n8n) lists one folder completely and returns Google's own metadata, including
# sha256Checksum: the folder of the year that the question names, or the parent folder itself when the
# question names no year (bills_in_parent_until_year). No question can name a folder. The Core alone
# decides: a listing is recorded write-once (outbox file
# plus a digest row) and every Drive step names it by nonce, so no step trusts a caller's word.
# VERIFIED needs Google's SHA-256 equal to the Core hash plus the exact local mirror; md5 or size
# alone never verify. This code has no other way to file a bill. An older installed copy has one, so
# the daily run still latches the policy in the provenance store: such a copy, pointed at this state
# again, refuses to file a bill without Google's SHA-256.
# ---------------------------------------------------------------------------

REMOTE_POLICY = "GOOGLE_SHA256_REQUIRED"
REMOTE_ATTESTED = "GOOGLE_SHA256"
LISTING_REQUEST_SCHEMA = "energygrid.drive_verify.request.v1"
LISTING_RESPONSE_SCHEMA = "energygrid.drive_verify.response.v1"
YEAR_REQUEST_SCHEMA = "energygrid.drive_verify.request.v2"
YEAR_RESPONSE_SCHEMA = "energygrid.drive_verify.response.v2"
# Why the folder of a year is not ready (docs/native_daily_claude_free.md section 3.4). A fault at Google is never one.
YEAR_FOLDER_CAUSES = frozenset({"PARENT_NOT_OPEN", "FOLDER_MISSING", "FOLDER_TWICE", "FOLDER_READ_ONLY"})
MAX_LISTING_FILES = 5000
MAX_LISTING_PAGES = 20
# A precheck or adoption listing older than this is stale; a record listing must postdate the seal.
LISTING_FRESH_MS = 15 * 60_000
_NONCE_RE = re.compile(r"[0-9a-f]{32}", re.ASCII)
_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
_LISTING_FILE_KEYS = {"id", "name", "mimeType", "parents", "size", "sha256Checksum", "md5Checksum", "trashed",
                      "shortcutDetails"}
_LISTING_KEYS = {"schema", "nonce", "folder_id", "reader_account", "complete", "pages", "incomplete_search",
                 "next_page_token_present", "files"}
_YEAR_KEYS = {"schema", "nonce", "year", "parent_folder_id", "year_folder_path", "reader_account", "folder_ready"}
_YEAR_READY_KEYS = _YEAR_KEYS | _LISTING_KEYS
_YEAR_NOT_READY_KEYS = _YEAR_KEYS | {"cause"}


class YearFolderNotReady(NativeRefusal):
    """Drive Verify's clear answer that the folder of a year cannot take a bill now. Nothing was recorded."""

    def __init__(self, cause: str, year: str) -> None:
        super().__init__(f"EG_DRIVE_YEAR_{cause}", exit_code=EXIT_RETRY)
        self.cause, self.year = cause, year


def new_nonce() -> str:
    return uuid.uuid4().hex


def listing_request(nonce: str, year: str | None) -> dict:
    """The question to Drive Verify: for the folder of `year`, or for the parent folder itself (None)."""
    if year is None:
        return {"schema": LISTING_REQUEST_SCHEMA, "nonce": nonce}
    return {"schema": YEAR_REQUEST_SCHEMA, "nonce": nonce, "year": year}


def remote_policy_latched(cfg: NativeConfig) -> bool:
    """True once this state has run with `daily` (append-only latch in the provenance store). Reads only."""
    with _provenance(cfg, create=False) as connection:
        if connection is None:
            return False
        return connection.execute("SELECT 1 FROM remote_verify_policy WHERE policy=?", (REMOTE_POLICY,)).fetchone() is not None


def latch_remote_policy(cfg: NativeConfig, now_iso: str) -> None:
    """Write-once: an older installed copy also needs Google-side verification on this state from now on."""
    with _provenance(cfg, create=True) as connection:
        connection.execute("INSERT OR IGNORE INTO remote_verify_policy (policy, latched_at) VALUES (?,?)",
                           (REMOTE_POLICY, now_iso))


def _listing_file(item: Any, folder: str) -> dict:
    if type(item) is not dict or not set(item) <= _LISTING_FILE_KEYS or not {"id", "name", "mimeType", "parents"} <= set(item):
        raise NativeRefusal("EG_DRIVE_LISTING_INVALID", exit_code=EXIT_RETRY)
    name, parents = item["name"], item["parents"]
    if (type(item["id"]) is not str or not _PROVIDER_ID_RE.fullmatch(item["id"])
            or type(name) is not str or not 1 <= len(name) <= 1024 or type(item["mimeType"]) is not str
            or type(parents) is not list or not all(type(parent) is str for parent in parents) or folder not in parents):
        raise NativeRefusal("EG_DRIVE_LISTING_INVALID", exit_code=EXIT_RETRY)
    if "size" in item and (type(item["size"]) is not str or not item["size"].isdigit()):
        raise NativeRefusal("EG_DRIVE_LISTING_INVALID", exit_code=EXIT_RETRY)
    if "sha256Checksum" in item and (type(item["sha256Checksum"]) is not str
                                     or not _SHA256_RE.fullmatch(item["sha256Checksum"])):
        raise NativeRefusal("EG_DRIVE_LISTING_INVALID", exit_code=EXIT_RETRY)
    if "trashed" in item and type(item["trashed"]) is not bool:
        raise NativeRefusal("EG_DRIVE_LISTING_INVALID", exit_code=EXIT_RETRY)
    return item


def _listing_path(cfg: NativeConfig, nonce: str) -> Path:
    return _outbox(cfg) / f"{nonce}.drive-listing.json"


def _answered_folder(cfg: NativeConfig, year: str | None, response: Any) -> str:
    """The id of the folder an answer lists, once its shape fits the question and its settings are ours."""
    invalid = NativeRefusal("EG_DRIVE_LISTING_INVALID", exit_code=EXIT_RETRY)
    if type(response) is not dict:
        raise invalid
    if year is None:
        if (set(response) != _LISTING_KEYS or response["schema"] != LISTING_RESPONSE_SCHEMA
                or response["folder_id"] != cfg.drive.parent_folder_id):
            raise invalid
        return response["folder_id"]
    ready = response.get("folder_ready")
    if (type(ready) is not bool or set(response) != (_YEAR_READY_KEYS if ready else _YEAR_NOT_READY_KEYS)
            or response["schema"] != YEAR_RESPONSE_SCHEMA or response["year"] != year
            or response["parent_folder_id"] != cfg.drive.parent_folder_id
            or response["year_folder_path"] != cfg.drive.year_folder_path):
        raise invalid
    if not ready:
        if type(response["cause"]) is not str or response["cause"] not in YEAR_FOLDER_CAUSES:
            raise invalid
        return ""
    if type(response["folder_id"]) is not str or not _DRIVE_ID_RE.fullmatch(response["folder_id"]):
        raise invalid
    return response["folder_id"]


def record_remote_listing(cfg: NativeConfig, nonce: str, response: Any, now_iso: str, *, year: str | None) -> dict:
    """Accept one Drive Verify answer to `listing_request(nonce, year)` and record it write-once. Returns the listing.

    Refused (EXIT_RETRY, nothing recorded) unless it is complete, echoes the nonce and the year, names the
    configured folders and the configured reader account, and every file is well-formed and in the folder.
    Raises YearFolderNotReady when the answer says clearly that the folder of the year is not ready."""
    if cfg.daily is None or type(nonce) is not str or not _NONCE_RE.fullmatch(nonce):
        raise NativeRefusal("EG_DRIVE_LISTING_INVALID")
    folder = _answered_folder(cfg, year, response)
    reader = response["reader_account"]
    if (response["nonce"] != nonce or type(reader) is not str
            or reader.lower() != cfg.daily.drive_reader_account.lower()):
        raise NativeRefusal("EG_DRIVE_LISTING_INVALID", exit_code=EXIT_RETRY)
    if year is not None and not response["folder_ready"]:
        raise YearFolderNotReady(response["cause"], year)
    files, pages = response["files"], response["pages"]
    if (type(pages) is not int or not 1 <= pages <= MAX_LISTING_PAGES
            or type(files) is not list or len(files) > MAX_LISTING_FILES):
        raise NativeRefusal("EG_DRIVE_LISTING_INVALID", exit_code=EXIT_RETRY)
    if (response["complete"] is not True or response["incomplete_search"] is not False
            or response["next_page_token_present"] is not False):
        # An incomplete listing can never prove absence or uniqueness.
        raise NativeRefusal("EG_DRIVE_LISTING_INCOMPLETE", exit_code=EXIT_RETRY)
    listing = {"schema": response["schema"], "nonce": nonce, "folder_id": folder, "year": year,
               "parent_folder_id": cfg.drive.parent_folder_id, "year_folder_path": cfg.drive.year_folder_path,
               "files": [_listing_file(item, folder) for item in files], "obtained_at": now_iso}
    data = json.dumps(listing, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    path = _listing_path(cfg, nonce)
    with open(path, "xb") as handle:  # a nonce is used once; an existing file is never replaced
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    with _provenance(cfg, create=True) as connection:
        connection.execute(
            "INSERT INTO drive_remote_listing (nonce, folder_id, listing_sha256, file_count, obtained_at) "
            "VALUES (?,?,?,?,?)", (nonce, folder, digest, len(files), now_iso))
    return listing


def load_remote_listing(cfg: NativeConfig, nonce: Any) -> dict:
    """A listing this Core recorded: the outbox file must still hash to its recorded digest. Reads only."""
    if type(nonce) is not str or not _NONCE_RE.fullmatch(nonce):
        raise NativeRefusal("EG_DRIVE_LISTING_UNKNOWN")
    with _provenance(cfg, create=False) as connection:
        row = None if connection is None else connection.execute(
            "SELECT folder_id, listing_sha256, obtained_at FROM drive_remote_listing WHERE nonce=?", (nonce,)).fetchone()
    if row is None:
        raise NativeRefusal("EG_DRIVE_LISTING_UNKNOWN")
    try:
        path = cfg.outbox_root / f"{nonce}.drive-listing.json"
        ensure_no_reparse_components(path)
        data = path.read_bytes()
    except (AppError, OSError):
        raise NativeRefusal("EG_DRIVE_LISTING_UNKNOWN") from None
    if hashlib.sha256(data).hexdigest() != row[1]:
        raise NativeRefusal("EG_DRIVE_LISTING_TAMPERED")
    listing = json.loads(data.decode("utf-8"))
    if listing.get("nonce") != nonce or listing.get("folder_id") != row[0] or listing.get("obtained_at") != row[2]:
        raise NativeRefusal("EG_DRIVE_LISTING_TAMPERED")
    return listing


def name_occupants(listing: dict, title: str) -> list[dict]:
    """Every listed file whose name has the invoice's display key (NFC, casefold): shortcuts, other types
    and other letter cases occupy the name too."""
    from .naming import display_key

    key = display_key(title)
    return [item for item in listing["files"] if display_key(item["name"]) == key]


def remote_verdict(invoice: dict, item: dict, folder: str) -> str:
    """Google's view of the one occupant of a listing's `folder`: MATCH, PENDING (no SHA-256 or size yet) or MISMATCH."""
    if (item["name"] != invoice["display_filename"] or item["parents"] != [folder] or item["mimeType"] != PDF_MIME
            or item.get("trashed") is True or "shortcutDetails" in item):
        return "MISMATCH"
    sha, size = item.get("sha256Checksum"), item.get("size")
    if sha is None or size is None:
        return "PENDING"
    return "MATCH" if sha == invoice["sha256"] and size == str(invoice["byte_size"]) else "MISMATCH"


def _listing_evidence(cfg: NativeConfig, evidence: dict, keys: set[str], invoice: dict, *, now_ms: int,
                      not_before_iso: str | None = None) -> dict:
    """The recorded listing named by the evidence, which has exactly `keys`, of the folder this bill belongs in.
    Fresh for a precheck or adoption; obtained at or after the seal for a record or late release."""
    if type(evidence) is not dict or set(evidence) != keys:
        raise NativeRefusal("EG_DRIVE_REMOTE_VERIFY_REQUIRED")
    listing = load_remote_listing(cfg, evidence.get("listing_nonce"))
    drive = cfg.drive
    if (listing.get("year") != bill_folder_year(cfg, invoice) or listing.get("parent_folder_id") != drive.parent_folder_id
            or listing.get("year_folder_path") != drive.year_folder_path):
        raise NativeRefusal("EG_DRIVE_LISTING_FOLDER_MISMATCH")
    obtained = ms_from_iso(listing["obtained_at"])
    if not_before_iso is None:
        if not now_ms - LISTING_FRESH_MS <= obtained <= now_ms + 120_000:
            raise NativeRefusal("EG_DRIVE_LISTING_STALE", exit_code=EXIT_RETRY)
    elif obtained < ms_from_iso(not_before_iso):
        raise NativeRefusal("EG_DRIVE_LISTING_BEFORE_SEAL", exit_code=EXIT_RETRY)
    return listing


def _record_remote_attestation(cfg: NativeConfig, intent_id: str, item: dict, invoice: dict, nonce: str,
                               now_iso: str) -> None:
    """Write-once, before the provenance row and the receipt: Google's SHA-256 for this intent's file."""
    with _provenance(cfg, create=True) as connection:
        existing = connection.execute(
            "SELECT file_id, sha256 FROM drive_remote_attestation WHERE intent_id=?", (intent_id,)).fetchone()
        if existing is not None:
            if tuple(existing) != (item["id"], invoice["sha256"]):
                raise NativeRefusal("EG_DRIVE_REMOTE_ATTESTATION_CONFLICT")
            return
        connection.execute(
            "INSERT INTO drive_remote_attestation (intent_id, file_id, sha256, byte_size, listing_nonce, recorded_at) "
            "VALUES (?,?,?,?,?,?)", (intent_id, item["id"], invoice["sha256"], invoice["byte_size"], nonce, now_iso))


def remote_attestation(cfg: NativeConfig | None, intent_id: str) -> str | None:
    """GOOGLE_SHA256 when a Google-side attestation exists for the intent, else None. Reads only."""
    if cfg is None:
        return None
    with _provenance(cfg, create=False) as connection:
        if connection is None:
            return None
        row = connection.execute("SELECT 1 FROM drive_remote_attestation WHERE intent_id=?", (intent_id,)).fetchone()
    return REMOTE_ATTESTED if row is not None else None


# ---------------------------------------------------------------------------
# Dependent-store history across the P-7 v5 switch
#
# The notification, provenance and backfill stores are named after the state filename. The v5 switch
# keeps that filename and records, per store, whether it existed and a digest of the identity of
# every row it held then (energygrid_v5_history_binding). Rows are append-only in all three stores,
# so before any v5 command the first row_count rows (in insertion order) must still match. A store
# absent at the switch is legitimately absent (e.g. no H-3 provenance yet: UNRECORDED_LEGACY); a
# store present at the switch that is now missing, emptied or different is refused with no effect.
# ---------------------------------------------------------------------------

_HISTORY_QUERIES = {
    # store: (identity rows in insertion order, effect count among the first N rows or None)
    "NOTIFICATIONS": ("SELECT notification_id, dedup_key, kind, stream FROM notification ORDER BY seq LIMIT ?",
                      "SELECT COUNT(*) FROM (SELECT draft_id FROM notification ORDER BY seq LIMIT ?) "
                      "WHERE draft_id IS NOT NULL"),
    "PROVENANCE": ("SELECT intent_id, method, sha256, provider_ref FROM drive_hash_provenance ORDER BY rowid LIMIT ?",
                   None),
    "BACKFILL": ("SELECT display_key, stream, display_filename, invoice_date, sha256, byte_size FROM backfill "
                 "ORDER BY rowid LIMIT ?", None),
}


def history_paths(cfg: NativeConfig) -> dict[str, Path]:
    from .native_notify import store_path

    # BACKFILL: the ledger of the one manual backfill of older bills. No code writes it any more; its
    # history was bound at the switch, so it must still be there.
    backfill = cfg.state_path.with_name(cfg.state_path.stem + ".backfill.sqlite")
    return {"NOTIFICATIONS": store_path(cfg), "PROVENANCE": provenance_path(cfg), "BACKFILL": backfill}


@contextlib.contextmanager
def _existing_store(path: Path) -> Iterator[Any]:
    """An existing dependent store for reading, or None if absent; it is never created. It is opened
    read-write only so that SQLite rolls back a hot journal left by a crash, exactly as the store's
    own open would; nothing else is written. A non-regular or damaged store is refused."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise NativeRefusal("EG_V5_HISTORY_UNREADABLE")
    except FileNotFoundError:
        yield None
        return
    try:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, isolation_level=None,
                                     timeout=10)
    except sqlite3.Error:
        raise NativeRefusal("EG_V5_HISTORY_UNREADABLE") from None
    try:
        if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise NativeRefusal("EG_V5_HISTORY_UNREADABLE")
        yield connection
    except sqlite3.Error:
        raise NativeRefusal("EG_V5_HISTORY_UNREADABLE") from None
    finally:
        connection.close()


def _fingerprint(connection: Any, store: str, limit: int) -> tuple[int, int, str]:
    """(rows, effects, digest) over the identity of the first `limit` rows of a store (-1: all)."""
    rows_sql, effects_sql = _HISTORY_QUERIES[store]
    rows = connection.execute(rows_sql, (limit,)).fetchall()
    effects = int(connection.execute(effects_sql, (limit,)).fetchone()[0]) if effects_sql else 0
    digest = hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()
    return len(rows), effects, digest


def switch_history(cfg: NativeConfig):
    """The `history` callback of state.switch_hold_recovery_v5: validate and fingerprint every dependent
    store against the v4 state, read under the v4 write lock. Refuses with no file written:
    - history expected but missing: admitted invoices but no notification store;
    - a store that belongs to another state: a notification or provenance row naming an invoice or
      intent (with its hash) that this state does not have;
    - an owner email sealed with no recorded outcome (in flight)."""

    def history(reader) -> list[tuple]:
        paths = history_paths(cfg)
        invoices = {row[0] for row in reader.execute("SELECT invoice_key FROM energygrid_v4_invoice")}
        intents = {row[0]: row[1] for row in reader.execute(
            "SELECT intent_id, payload_sha256 FROM energygrid_v4_intent")}
        bound = []
        for store, path in paths.items():
            with _existing_store(path) as connection:
                if connection is None:
                    if store == "NOTIFICATIONS" and invoices:
                        raise NativeRefusal("EG_V5_HISTORY_MISSING")
                    bound.append((store, path.name, 0, 0, 0, hashlib.sha256(b"").hexdigest()))
                    continue
                try:
                    if store == "NOTIFICATIONS":
                        if connection.execute("SELECT 1 FROM notification WHERE state='SEALED'").fetchone():
                            raise NativeRefusal("EG_V5_OPERATION_IN_FLIGHT", exit_code=EXIT_RETRY)
                        keys = {row[0] for row in connection.execute(
                            "SELECT invoice_key FROM notification WHERE invoice_key IS NOT NULL")}
                        if not keys <= invoices:
                            raise NativeRefusal("EG_V5_HISTORY_MISMATCH")
                    elif store == "PROVENANCE":
                        for intent_id, sha256 in connection.execute("SELECT intent_id, sha256 FROM drive_hash_provenance"):
                            if intents.get(intent_id) != sha256:
                                raise NativeRefusal("EG_V5_HISTORY_MISMATCH")
                    rows, effects, digest = _fingerprint(connection, store, -1)
                except sqlite3.Error:
                    raise NativeRefusal("EG_V5_HISTORY_UNREADABLE") from None
                bound.append((store, path.name, 1, rows, effects, digest))
        return bound

    return history


def verify_history(state, cfg: NativeConfig) -> None:
    """Refuse a version-5 state whose dependent stores no longer hold the history bound at its switch,
    or whose store names no longer derive from the bound state filename. Reads only; v4 is unchanged."""
    bindings = state.history_bindings()
    if state.schema_version != 5:
        return
    if bindings.get("STATE", {}).get("filename") != cfg.state_path.name:
        raise NativeRefusal("EG_V5_STATE_REPOINTED")
    for store, path in history_paths(cfg).items():
        binding = bindings.get(store)
        if binding is None:
            raise NativeRefusal("EG_V5_HISTORY_BINDING_MISSING")
        if binding["filename"] != path.name:
            raise NativeRefusal("EG_V5_STATE_REPOINTED")
        if not binding["present"]:
            continue
        with _existing_store(path) as connection:
            if connection is None:
                raise NativeRefusal("EG_V5_HISTORY_MISSING")
            try:
                rows, effects, digest = _fingerprint(connection, store, binding["row_count"])
            except sqlite3.Error:
                raise NativeRefusal("EG_V5_HISTORY_MISSING") from None
        # Sealed sends never return to PENDING, so their count can only grow (Gmail ceiling and no resend).
        if (rows, digest) != (binding["row_count"], binding["digest"]) or effects < binding["effect_count"]:
            raise NativeRefusal("EG_V5_HISTORY_MISSING")
    # Provenance is always recorded before a verifying Drive receipt, so every one recorded since the
    # switch must still have its row: a store lost after the switch is never read as UNRECORDED_LEGACY.
    verified = state.verified_drive_receipts_after(bindings["STATE"]["row_count"])
    if verified:
        with _existing_store(provenance_path(cfg)) as connection:
            recorded = set() if connection is None else {
                row[0] for row in connection.execute("SELECT intent_id FROM drive_hash_provenance")}
        if not set(verified) <= recorded:
            raise NativeRefusal("EG_V5_HISTORY_MISSING")


def _result(command: str, outcome: str, exit_code: int, **fields: Any) -> dict:
    return {"schema": NATIVE_RESULT_SCHEMA, "command": command, "outcome": outcome, "exit_code": exit_code, **fields}


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def acquire(state, cfg: NativeConfig, adapters: dict[str, Any], *, run_id: str, now_ms: int) -> dict:
    """Recover, then admit the latest invoice of each stream. No provider effect."""
    from .reconcile import admit_latest_offline_v4

    now_iso = _iso(now_ms)
    with _session(state, now_ms, cfg):
        recovered = state.recover_unfinished(run_id, now_iso=now_iso)
        acquisition = admit_latest_offline_v4(
            adapters=adapters, state=state, archive_root=cfg.archive_root, temp_root=cfg.temp_root,
            run_id=run_id, now_iso=now_iso, inventory_ceiling=cfg.inventory_ceiling,
        )
        named: dict[str, list[dict]] = {}
        for stream in STREAM_LABELS:
            named[stream] = []
            for invoice in state.invoices_for_stream(stream):
                drive = state.intents_for_invoice(invoice["invoice_key"])["DRIVE_UPLOAD"]
                if drive["state"] != "PENDING":
                    named[stream].append({"display_filename": invoice["display_filename"],
                                          "named_archive": _named_archive_state(cfg, invoice)})
                    continue
                payload = _verified_payload(state, cfg, drive["intent_id"], invoice, run_id, now_iso)
                if payload is None:
                    outcome, reference = "HOLD", state.intent(drive["intent_id"])["support_ref"]
                else:
                    outcome, reference = _ensure_named_archive(state, cfg, invoice, drive["intent_id"], payload,
                                                               run_id, now_iso)
                named[stream].append({"display_filename": invoice["display_filename"],
                                      "named_archive": outcome, "support_ref": reference})
        from . import native_notify

        with _notification_store(cfg) as store:
            recovered_notifications = native_notify.recover(store, now_iso)
            created = native_notify.sweep(state, store, now_iso, acquisition,
                                          unchecked=_intent_ids(waiting_uploads(state, cfg)))
    return _result("acquire", "ACQUIRED", EXIT_OK, run_id=run_id, recovered_unknown=recovered,
                   recovered_notifications=recovered_notifications, notifications_created=created,
                   acquisition=acquisition, named_archive=named)


def _v4_rotated(streams: tuple[str, ...], cursor: str | None) -> list[str]:
    if cursor not in streams:
        return list(streams)
    index = streams.index(cursor) + 1
    return list(streams[index:]) + list(streams[:index])


def next_step(state, cfg: NativeConfig, *, run_id: str, now_ms: int, plan_notifications: bool = True,
              tried: frozenset[str] = frozenset()) -> dict:
    """Plan the next native step (no seal): a Drive step first, otherwise one pending notification.

    plan_notifications=False (daily run, owner email unavailable this run) leaves every notification
    PENDING and plans the next Drive reconcile instead, so an email outage never blocks Drive work.

    tried: the Drive intents that already had their one attempt in this run. They are not offered again,
    so a bill that cannot go on never hides the other stream's. An upload that still waits after its look
    is told to the owner, once."""
    from . import native_notify
    from .state import V4_STREAMS

    now_iso = _iso(now_ms)
    with _session(state, now_ms, cfg):
        recovered = state.recover_unfinished(run_id, now_iso=now_iso)
        waiting = waiting_uploads(state, cfg, tried)
        with _notification_store(cfg) as store:
            recovered_notifications = native_notify.recover(store, now_iso)
            native_notify.sweep(state, store, now_iso, unchecked=_intent_ids(waiting))
        plans = {stream: drive_stream_step(state, stream) for stream in V4_STREAMS}
        # A bill in `tried` counts for the ceiling: once that is reached, only this incident tells of it today.
        stepping = [stream for stream in _v4_rotated(V4_STREAMS, state.cursor()) if plans[stream][0] == "STEP"]
        drive_capped = bool(stepping) and _at_ceiling(state, cfg, "DRIVE_UPLOAD", now_ms)
        ready = [] if drive_capped else [stream for stream in stepping if plans[stream][3]["intent_id"] not in tried]
        if drive_capped:
            # P-4: visible, at most one owner incident per stream per ceiling period. No email is made about
            # the Gmail ceiling itself (that would be recursive); it is reported in status only.
            period_key, _start = ceiling_period(cfg, now_ms)
            with _notification_store(cfg) as store:
                native_notify.ceiling_incidents(store, stepping, period_key, now_iso)
        if ready:
            stream = ready[0]
            _kind, _ref, invoice, intent = plans[stream]
            intent_id = intent["intent_id"]
            payload = _verified_payload(state, cfg, intent_id, invoice, run_id, now_iso)
            if payload is None:
                return _result("next", "HOLD", EXIT_HOLD, run_id=run_id, intent_id=intent_id, stream=stream,
                               support_ref=state.intent(intent_id)["support_ref"])
            outcome, reference = _ensure_named_archive(state, cfg, invoice, intent_id, payload, run_id, now_iso)
            if outcome != "PRESENT":
                # Recovery may already have written, so a transient failure is a retry, never a 64 refusal.
                return _result("next", outcome if outcome == "HOLD" else "RETRY_LATER",
                               EXIT_HOLD if outcome == "HOLD" else EXIT_RETRY, run_id=run_id, intent_id=intent_id,
                               stream=stream, support_ref=reference)
            # The folder of the year is asked for in Drive first: while it is missing there, it is missing here too.
            problem = sync_folder_problem(cfg.drive.synced_parent_folder)
            if problem is not None:
                # P-2: no precheck that cannot be completed. No state change.
                return _result("next", "RETRY_LATER", EXIT_RETRY, run_id=run_id, intent_id=intent_id,
                               stream=stream, support_ref=problem)
            state.set_cursor(stream, now_iso=now_iso)
            return _result(
                "next", "DRIVE_PRECHECK", EXIT_OK, run_id=run_id, recovered_unknown=recovered, intent_id=intent_id,
                stream=stream, display_filename=invoice["display_filename"], folder_year=bill_folder_year(cfg, invoice),
            )
        packet = None
        if plan_notifications:
            with _notification_store(cfg) as store:
                packet = native_notify.plan(store, cfg, now_iso)
        reconcile = next(((stream, *waiting[stream]) for stream in _v4_rotated(V4_STREAMS, state.cursor())
                          if stream in waiting), None)
    common = {"run_id": run_id, "recovered_unknown": recovered, "recovered_notifications": recovered_notifications}
    if packet is not None and packet["outcome"] == "NOTIFY_DRAFT":
        return _result("next", "NOTIFY_DRAFT", EXIT_OK, **common, **{k: v for k, v in packet.items() if k != "outcome"})
    if reconcile is not None:
        stream, invoice, intent = reconcile
        return _result(
            "next", "DRIVE_RECONCILE_PENDING", EXIT_OK, **common, intent_id=intent["intent_id"], stream=stream,
            intent_state=intent["state"], display_filename=invoice["display_filename"],
            folder_year=bill_folder_year(cfg, invoice),
        )
    if drive_capped:
        outcome = "CEILING_REACHED"
    elif packet is not None:
        outcome = packet["outcome"]
    else:
        outcome = "IDLE"
    return _result("next", outcome, EXIT_OK, **common, streams=stream_report(state, cfg, now_ms))


def year_folder_wait(state, cfg: NativeConfig, intent_id: str, cause: str, *, run_id: str, now_ms: int) -> dict:
    """The folder of this bill's year is not ready in Google Drive. Nothing is written or sealed: the bill stays
    PENDING and the next run looks again. The owner is told once per bill and cause, also of a newer bill of the
    same stream: it queues behind this one and would otherwise wait in silence."""
    from . import native_notify

    intent_id = _check_intent_id(intent_id)
    with _session(state, now_ms, cfg):
        _intent, invoice = _current_step(state, intent_id, "DRIVE_UPLOAD")
        year, stream = bill_folder_year(cfg, invoice), invoice["stream"]
        if year is None or cause not in YEAR_FOLDER_CAUSES:
            raise NativeRefusal("EG_DRIVE_YEAR_CAUSE_INVALID")
        queue = [(row, state.intents_for_invoice(row["invoice_key"])["DRIVE_UPLOAD"])
                 for row in state.invoices_for_stream(stream)]
        with _notification_store(cfg) as store:
            native_notify.year_folder_incidents(
                store, [pair for pair in queue if pair[1]["state"] == "PENDING"], cause, year, _iso(now_ms))
    return _result("year-folder", "YEAR_FOLDER_WAIT", EXIT_OK, run_id=run_id, intent_id=intent_id, stream=stream,
                   support_ref=f"EG_DRIVE_YEAR_{cause}")


def drive_seal(state, cfg: NativeConfig, intent_id: str, evidence: dict, *, run_id: str, now_ms: int) -> dict:
    """Seal one Drive upload and write its file, after a complete listing shows that the name is free.

    evidence: {"listing_nonce": <a fresh listing this Core recorded>}.
    """
    intent_id = _check_intent_id(intent_id)
    now_iso = _iso(now_ms)
    with _session(state, now_ms, cfg):
        _intent, invoice = _current_step(state, intent_id, "DRIVE_UPLOAD")
        # C3: occupancy from a complete listing of the bill's folder; the Core alone applies the name rules.
        listing = _listing_evidence(cfg, evidence, {"listing_nonce"}, invoice, now_ms=now_ms)
        occupants = name_occupants(listing, invoice["display_filename"])
        _check_ceiling(state, cfg, "DRIVE_UPLOAD", now_ms)
        payload = _verified_payload(state, cfg, intent_id, invoice, run_id, now_iso)
        if payload is None:
            return _result("drive-seal", "HOLD", EXIT_HOLD, intent_id=intent_id,
                           support_ref=state.intent(intent_id)["support_ref"])
        outcome, reference = _ensure_named_archive(state, cfg, invoice, intent_id, payload, run_id, now_iso)
        if outcome == "UNAVAILABLE":
            raise NativeRefusal(reference)
        if outcome == "HOLD":
            return _result("drive-seal", "HOLD", EXIT_HOLD, intent_id=intent_id, support_ref=reference)
        if len(occupants) == 1:
            # A file with this name already exists (for example filed by hand). Never overwrite or
            # duplicate: drive_adopt takes it only if the bytes are identical.
            return _result("drive-seal", "RECONCILE", EXIT_OK, intent_id=intent_id)
        if occupants:
            # Several same-name files: never overwrite or guess. An operator decides.
            state.hold_pending(intent_id, support_ref="EG_NATIVE_DRIVE_NAME_OCCUPIED", run_id=run_id, now_iso=now_iso)
            return _result("drive-seal", "HOLD", EXIT_HOLD, intent_id=intent_id,
                           support_ref="EG_NATIVE_DRIVE_NAME_OCCUPIED")
        folder_path = sync_folder(cfg, invoice)
        problem = sync_folder_problem(folder_path)
        if problem is not None:
            # P-2: Drive for desktop not mounted, the folder of the year not on this PC yet, or an unsafe path.
            # No seal, no effect, no HOLD.
            return _result("drive-seal", "RETRY_LATER", EXIT_RETRY, intent_id=intent_id, support_ref=problem)
        clean_stale_stages(folder_path)
        if _local_mirror_verdict(cfg, invoice) is False:
            # A different local file already has this name: never overwrite it.
            state.hold_pending(intent_id, support_ref="EG_NATIVE_DRIVE_NAME_OCCUPIED", run_id=run_id, now_iso=now_iso)
            return _result("drive-seal", "HOLD", EXIT_HOLD, intent_id=intent_id,
                           support_ref="EG_NATIVE_DRIVE_NAME_OCCUPIED")
        state.assert_lease_held()
        state.seal_dispatch(intent_id, run_id=run_id, now_iso=now_iso)
        if not _write_sync_file(cfg, invoice, payload):
            # Sealed but nothing was written for Drive to pick up: fail closed, never retried.
            result = state.record_receipt(intent_id, outcome="REJECTED", provider_ref="gdrive:sync-write-failed",
                                          provider_sha256="", run_id=run_id, now_iso=now_iso)
            _sweep_notifications(state, cfg, now_iso)
            return _result("drive-seal", result, EXIT_HOLD, intent_id=intent_id,
                           support_ref="EG_NATIVE_DRIVE_SYNC_WRITE_FAILED")
    return _result("drive-seal", "SEALED", EXIT_OK, intent_id=intent_id)


def _dispatched_intent(state, intent_id: str, action: str) -> tuple[dict, dict]:
    intent, invoice = _invoice_for_intent(state, intent_id)
    if intent["action"] != action:
        raise NativeRefusal("EG_NATIVE_ACTION_MISMATCH")
    if intent["state"] not in ("DISPATCHED", "UNKNOWN", "VERIFIED", "HOLD") or state.dispatch_row(intent_id) is None:
        raise NativeRefusal("EG_NATIVE_NOT_DISPATCHED")
    return intent, invoice


def drive_record(state, cfg: NativeConfig, intent_id: str, evidence: dict, *, run_id: str, now_ms: int) -> dict:
    """Record the outcome of the one sealed upload.

    evidence: {"outcome": "CREATED", "listing_nonce": <a listing obtained at or after the seal>}.
    The file is taken from that listing. Nothing is written unless exactly one file occupies the name:
    none yet, or Google's SHA-256 not yet available, is a retry; two or more is refused for an operator.
    One occupant that is not exactly ours (or whose Google SHA-256 differs) is REJECTED. A match is
    VERIFIED only with the exact local mirror; the Google attestation is written before the provenance
    row and the receipt. The upload is never written again."""
    intent_id = _check_intent_id(intent_id)
    now_iso = _iso(now_ms)
    with _session(state, now_ms, cfg):
        _intent, invoice = _dispatched_intent(state, intent_id, "DRIVE_UPLOAD")
        if evidence.get("outcome") != "CREATED":
            # The Core wrote the synced file itself; there is no provider call to have been denied or lost.
            raise NativeRefusal("EG_DRIVE_REMOTE_OUTCOME_INVALID")
        sealed_at = state.dispatch_row(intent_id)["sealed_at_utc"]
        listing = _listing_evidence(cfg, evidence, {"outcome", "listing_nonce"}, invoice, now_ms=now_ms,
                                    not_before_iso=sealed_at)
        occupants = name_occupants(listing, invoice["display_filename"])
        if not occupants:
            raise NativeRefusal("EG_DRIVE_REMOTE_FILE_NOT_LISTED", exit_code=EXIT_RETRY)
        if len(occupants) > 1:
            raise NativeRefusal("EG_DRIVE_REMOTE_NAME_NOT_UNIQUE")
        item = occupants[0]
        provider_ref = "gdrive:" + item["id"]
        verdict = remote_verdict(invoice, item, listing["folder_id"])
        if verdict == "PENDING":
            raise NativeRefusal("EG_DRIVE_REMOTE_SHA256_UNAVAILABLE", exit_code=EXIT_RETRY)
        mirror = _local_mirror_verdict(cfg, invoice) if verdict == "MATCH" else False
        if mirror is None:
            raise NativeRefusal("EG_NATIVE_DRIVE_READBACK_REQUIRED")
        if verdict != "MATCH" or mirror is not True:
            result = state.record_receipt(intent_id, outcome="REJECTED", provider_ref=provider_ref, provider_sha256="",
                                          run_id=run_id, now_iso=now_iso)
            _sweep_notifications(state, cfg, now_iso)
            return _result("drive-record", result, EXIT_HOLD, intent_id=intent_id,
                           support_ref="EG_DRIVE_REMOTE_MISMATCH")
        _record_remote_attestation(cfg, intent_id, item, invoice, listing["nonce"], now_iso)
        _record_provenance(cfg, intent_id, HASH_LOCAL_MIRROR, invoice["sha256"], provider_ref, now_iso)
        result = state.record_receipt(intent_id, outcome="VERIFIED", provider_ref=provider_ref,
                                      provider_sha256=invoice["sha256"], run_id=run_id, now_iso=now_iso)
        _sweep_notifications(state, cfg, now_iso)
    return _result("drive-record", result, EXIT_OK if result in ("VERIFIED", "REPLAY") else EXIT_HOLD,
                   intent_id=intent_id, provider_ref=provider_ref, remote_attestation=REMOTE_ATTESTED)


def drive_adopt(state, cfg: NativeConfig, intent_id: str, evidence: dict, *, run_id: str, now_ms: int) -> dict:
    """Adopt the one existing same-name Drive file as this invoice's upload, only with identical bytes.

    evidence: {"listing_nonce": <a fresh listing this Core recorded>}. The file is adopted only when
    Google's SHA-256, its exact metadata and the local mirror all match: no upload, so no duplicate.
    Google's SHA-256 not yet available is a retry with no state change; anything else that differs
    HOLDs the intent and nothing is overwritten or renamed."""
    intent_id = _check_intent_id(intent_id)
    now_iso = _iso(now_ms)
    with _session(state, now_ms, cfg):
        _intent, invoice = _current_step(state, intent_id, "DRIVE_UPLOAD")
        listing = _listing_evidence(cfg, evidence, {"listing_nonce"}, invoice, now_ms=now_ms)
        occupants = name_occupants(listing, invoice["display_filename"])
        verdict = remote_verdict(invoice, occupants[0], listing["folder_id"]) if len(occupants) == 1 else "MISMATCH"
        if not occupants:
            # The name is free after all: nothing to adopt. `next` offers a fresh precheck.
            raise NativeRefusal("EG_DRIVE_REMOTE_FILE_NOT_LISTED", exit_code=EXIT_RETRY)
        if verdict == "PENDING":
            raise NativeRefusal("EG_DRIVE_REMOTE_SHA256_UNAVAILABLE", exit_code=EXIT_RETRY)
        payload = _verified_payload(state, cfg, intent_id, invoice, run_id, now_iso)
        if payload is None:
            return _result("drive-adopt", "HOLD", EXIT_HOLD, intent_id=intent_id,
                           support_ref=state.intent(intent_id)["support_ref"])
        outcome, reference = _ensure_named_archive(state, cfg, invoice, intent_id, payload, run_id, now_iso)
        if outcome == "UNAVAILABLE":
            raise NativeRefusal(reference)
        if outcome == "HOLD":
            return _result("drive-adopt", "HOLD", EXIT_HOLD, intent_id=intent_id, support_ref=reference)
        mirror = _local_mirror_verdict(cfg, invoice) if verdict == "MATCH" else False
        if mirror is None:
            raise NativeRefusal("EG_NATIVE_DRIVE_READBACK_REQUIRED", exit_code=EXIT_RETRY)
        if verdict != "MATCH" or mirror is not True:
            state.hold_pending(intent_id, support_ref="EG_NATIVE_DRIVE_NAME_OCCUPIED", run_id=run_id, now_iso=now_iso)
            return _result("drive-adopt", "HOLD", EXIT_HOLD, intent_id=intent_id, support_ref="EG_NATIVE_DRIVE_NAME_OCCUPIED")
        item = occupants[0]
        provider_ref = "gdrive:" + item["id"]
        state.assert_lease_held()
        _record_remote_attestation(cfg, intent_id, item, invoice, listing["nonce"], now_iso)
        _record_provenance(cfg, intent_id, HASH_LOCAL_MIRROR, invoice["sha256"], provider_ref, now_iso)
        state.seal_dispatch(intent_id, run_id=run_id, now_iso=now_iso)
        result = state.record_receipt(intent_id, outcome="VERIFIED", provider_ref=provider_ref,
                                      provider_sha256=invoice["sha256"], run_id=run_id, now_iso=now_iso)
        _sweep_notifications(state, cfg, now_iso)
    return _result("drive-adopt", "ADOPTED" if result == "VERIFIED" else result,
                   EXIT_OK if result == "VERIFIED" else EXIT_HOLD, intent_id=intent_id, provider_ref=provider_ref,
                   remote_attestation=REMOTE_ATTESTED)


def hold_release(state, cfg: NativeConfig, intent_id: str, evidence: dict, *, reason_code: str, operator: str,
                 run_id: str, now_ms: int) -> dict:
    """Operator-only audited release of one Drive HOLD (P-7). Needs a version-5 state database.

    evidence: {"mode": "NO_DISPATCH"}  -> PENDING, only if the intent was never dispatched; or
              {"mode": "LATE_EVIDENCE", "listing_nonce": <a listing obtained at or after the seal>}
              -> VERIFIED, only with the same proof as drive_record. No upload is ever made here.
    """
    intent_id = _check_intent_id(intent_id)
    now_iso = _iso(now_ms)
    if type(evidence) is not dict:
        raise NativeRefusal("EG_NATIVE_EVIDENCE_UNREADABLE")
    evidence_sha = hashlib.sha256(
        json.dumps({"intent_id": intent_id, "evidence": evidence}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    with _session(state, now_ms, cfg):
        if state.schema_version != 5:
            raise NativeRefusal("EG_V5_SCHEMA_REQUIRED")
        intent, invoice = _invoice_for_intent(state, intent_id)
        if intent["action"] != "DRIVE_UPLOAD":
            raise NativeRefusal("EG_NATIVE_ACTION_MISMATCH")
        if intent["state"] != "HOLD":
            raise NativeRefusal("EG_V5_RELEASE_NOT_HOLD")
        mode = evidence.get("mode")
        if mode == "NO_DISPATCH":
            if reason_code == "LATE_EVIDENCE_VERIFIED" or state.dispatch_row(intent_id) is not None:
                raise NativeRefusal("EG_V5_RELEASE_AFTER_DISPATCH")
            result = state.hold_release(intent_id, to_state="PENDING", reason_code=reason_code, operator=operator,
                                        evidence_sha256=evidence_sha, run_id=run_id, now_iso=now_iso)
            # One owner notice, staged for the next daily run (never sent from here). The
            # sweep derives it from the audit row, so a crash right after the release is healed by the next run.
            _sweep_notifications(state, cfg, now_iso)
        elif mode == "LATE_EVIDENCE":
            if reason_code != "LATE_EVIDENCE_VERIFIED" or state.dispatch_row(intent_id) is None:
                raise NativeRefusal("EG_V5_RELEASE_WITHOUT_EVIDENCE")
            # C2: the same Google-side proof as drive_record, from a listing obtained after the seal.
            listing = _listing_evidence(cfg, evidence, {"mode", "listing_nonce"}, invoice, now_ms=now_ms,
                                        not_before_iso=state.dispatch_row(intent_id)["sealed_at_utc"])
            occupants = name_occupants(listing, invoice["display_filename"])
            if (len(occupants) != 1 or remote_verdict(invoice, occupants[0], listing["folder_id"]) != "MATCH"
                    or _local_mirror_verdict(cfg, invoice) is not True):
                raise NativeRefusal("EG_NATIVE_DRIVE_READBACK_REQUIRED")
            provider_ref = "gdrive:" + occupants[0]["id"]
            _record_remote_attestation(cfg, intent_id, occupants[0], invoice, listing["nonce"], now_iso)
            _record_provenance(cfg, intent_id, HASH_LOCAL_MIRROR, invoice["sha256"], provider_ref, now_iso)
            result = state.hold_release(intent_id, to_state="VERIFIED", reason_code=reason_code, operator=operator,
                                        evidence_sha256=evidence_sha, run_id=run_id, now_iso=now_iso,
                                        provider_ref=provider_ref, provider_sha256=invoice["sha256"])
            _sweep_notifications(state, cfg, now_iso)
        else:
            raise NativeRefusal("EG_V5_RELEASE_INVALID")
    return _result("hold-release", result, EXIT_OK, intent_id=intent_id, released_to=result,
                   evidence_sha256=evidence_sha)


def stream_report(state, cfg: NativeConfig | None = None, now_ms: int | None = None,
                  year_waits: dict[str, str] | None = None) -> dict[str, dict]:
    """Per-stream Core truth (Drive only), read only: DRAINED, PENDING (next step) or BLOCKED.

    A stream whose next Drive step is held back by the effect ceiling is BLOCKED with
    EG_NATIVE_EFFECT_CEILING_REACHED, not PENDING (P-4). So is one whose next bill is in `year_waits`
    ({intent: reference}): this run found the folder of its year not ready and told the owner."""
    import time

    from .state import V4_STREAMS

    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    capped = cfg is not None and _at_ceiling(state, cfg, "DRIVE_UPLOAD", now_ms)
    report: dict[str, dict] = {}
    for stream in V4_STREAMS:
        kind, reference, _invoice, intent = drive_stream_step(state, stream)
        if kind == "STEP" and intent["intent_id"] in (year_waits or {}):
            kind, reference = "BLOCKED", year_waits[intent["intent_id"]]
        elif kind == "STEP" and capped:
            kind, reference = "BLOCKED", "EG_NATIVE_EFFECT_CEILING_REACHED"
        detail = []
        for row in state.invoices_for_stream(stream):
            drive = state.intents_for_invoice(row["invoice_key"])["DRIVE_UPLOAD"]
            file_id = verified_drive_file_id(state, row)
            detail.append({
                "display_filename": row["display_filename"],
                "adopted_from_v3": row["predecessor_invoice_id"] is not None,
                "named_archive": _named_archive_state(cfg, row) if cfg is not None else None,
                "drive_upload": {"state": drive["state"], "support_ref": drive["support_ref"],
                                 "receipt": "gdrive:" + file_id if file_id else None,
                                 "hash_provenance": hash_provenance(cfg, drive["intent_id"])
                                 if drive["state"] == "VERIFIED" else None,
                                 "remote_attestation": remote_attestation(cfg, drive["intent_id"])
                                 if drive["state"] == "VERIFIED" else None},
            })
        report[stream] = {
            "state": {"STEP": "PENDING", "BLOCKED": "BLOCKED", "IDLE": "DRAINED"}[kind],
            "support_ref": reference if kind == "BLOCKED" else None,
            "admitted": len(detail),
            "delivered": [item["display_filename"] for item in detail if item["drive_upload"]["state"] == "VERIFIED"],
            "invoices": detail,
        }
    return report


def ceiling_report(state, cfg: NativeConfig, store, now_ms: int) -> dict:
    """Effect ceiling usage now (P-4). Reads only."""
    from . import native_notify

    period_key, start = ceiling_period(cfg, now_ms)
    drive_used = drive_dispatches_counted(state, cfg, now_ms)
    gmail_used = native_notify.sends_counted(store, cfg, _iso(now_ms))
    return {
        "mode": cfg.ceiling_mode, "period": period_key, "period_start": start,
        "drive_uploads": {"used": drive_used, "limit": cfg.max_drive_uploads,
                          "reached": drive_used >= cfg.max_drive_uploads},
        "gmail_sends": {"used": gmail_used, "limit": cfg.max_gmail_sends, "reached": gmail_used >= cfg.max_gmail_sends},
    }


def status(state, cfg: NativeConfig | None = None, now_ms: int | None = None,
           year_waits: dict[str, str] | None = None) -> dict:
    """Core outcome from Drive truth only; notifications are reported beside it and never change it."""
    import time

    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    report = stream_report(state, cfg, now_ms, year_waits)
    order = ("BLOCKED", "PENDING", "DRAINED")
    overall = min((row["state"] for row in report.values()), key=order.index)
    notifications = None
    if cfg is not None:
        from . import native_notify

        verify_history(state, cfg)
        with _notification_store(cfg) as store:
            notifications = native_notify.summary(store)
            gmail_dispatches = store.sealed_count()
            ceiling = ceiling_report(state, cfg, store, now_ms)
    else:
        gmail_dispatches = ceiling = None
    return _result(
        "status", overall, EXIT_OK if overall != "BLOCKED" else EXIT_HOLD, streams=report,
        notifications=notifications, ceiling=ceiling,
        effects={"drive_dispatches": state.dispatch_count("DRIVE_UPLOAD"), "gmail_dispatches": gmail_dispatches},
        remote_verify={"required": True} if cfg is not None else None,
    )
