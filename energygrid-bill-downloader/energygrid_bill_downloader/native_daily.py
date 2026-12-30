"""The daily run of the EnergyGrid native Core (#226 V3 G1, Web #226:6233858196).

    python -m energygrid_bill_downloader.native_cli daily --config <private native config with `daily`>

The run drives the Core functions in one fixed order, with no model in the loop:

    new run folder -> acquire -> acquire.json
    bounded loop of `next_step`:
        DRIVE_PRECHECK           Drive Verify listing of the folder of the bill's year -> drive_seal (the Core
                                 writes the synced file) -> poll Drive Verify -> drive_record once Google's
                                 SHA-256 matches. Folder not ready: nothing is written, the owner is told once
        RECONCILE (from seal)    drive_adopt with the same listing (exact bytes only)
        DRIVE_RECONCILE_PENDING  the same bounded poll for an earlier run's sealed-but-unrecorded upload
        NOTIFY_DRAFT             one PROBE, then seal_n8n -> one POST -> record
    status -> status.json -> daily.json, and one result line

Each bill gets one attempt per run. One that cannot go on is left for the next run, and the loop goes on
with the other bill type, so a stuck upload never hides the other one.

Every decision stays in the Core: this module never marks anything VERIFIED or SENT itself, never
retries a seal or a send, and never reads the v4 GMAIL_SEND intents. Drive Verify answers become
evidence only through `native_bridge.record_remote_listing`.

Failure visibility (C6, docs/native_daily_claude_free.md section 5): the result line says
`monitor_report: SUBMIT` only when every FAILURE notification this run called for was delivered, no bill filed
email that waited before this run still waits, no owner email of any kind was lost in this run (UNKNOWN or
HOLD) and the run itself completed. Otherwise it says WITHHELD, the scheduler script does not run the unchanged
monitor reporter, and the unchanged n8n monitor raises its one missed-report alert at 14:00 SGT.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import native_bridge as bridge
from . import native_notify as notify
from . import n8n_loopback as loopback
from .errors import AppError

DAILY_RESULT_SCHEMA = "energygrid.native_daily.result.v1"
DAILY_EVIDENCE_SCHEMA = "energygrid.native_daily.run.v1"
PREFLIGHT_SCHEMA = "energygrid.native_daily.preflight.v1"
RUN_DIR_FORMAT = "%Y%m%d-%H%M%S"
MAX_STEPS = 40
SUBMIT, WITHHELD = "SUBMIT", "WITHHELD"
CODE_ROOT = Path(__file__).resolve().parents[1]  # this copy of the program, as egdaily.ps1 names it
# drive_record / drive_adopt refusals that mean "not yet": the poll waits and asks again.
_RETRY_REFS = frozenset({
    "EG_DRIVE_REMOTE_FILE_NOT_LISTED", "EG_DRIVE_REMOTE_SHA256_UNAVAILABLE", "EG_NATIVE_DRIVE_READBACK_REQUIRED",
    "EG_DRIVE_LISTING_BEFORE_SEAL", "EG_DRIVE_LISTING_STALE",
})


class Clock:
    """Real time. Tests inject a fake whose sleep advances the clock."""

    def now_ms(self) -> int:
        return time.time_ns() // 1_000_000

    def local_now(self) -> datetime:
        return datetime.now()  # naive local time: the same clock as the monitor

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def client_for(cfg: bridge.NativeConfig) -> loopback.LoopbackClient:
    assert cfg.daily is not None
    return loopback.LoopbackClient(cfg.daily.n8n_port, cfg.daily.token_file, cfg.daily.header_name)


def ask_drive_verify(cfg: bridge.NativeConfig, client: Any, year: str | None, now_iso: str) -> tuple[dict | None, dict]:
    """One question to Drive Verify, for the folder of `year` or for the parent folder itself (None).

    Returns (the listing, recorded as Core evidence, {}) or (None, why not): UNAVAILABLE (no clear answer), REFUSED
    (an answer the Core does not accept) or NOT_READY (the folder of the year is not ready, with its cause)."""
    nonce = bridge.new_nonce()
    answer = client.post(loopback.VERIFY_PATH, bridge.listing_request(nonce, year), loopback.VERIFY_TIMEOUT_SECONDS)
    if answer.outcome != loopback.OK:
        return None, {"outcome": "UNAVAILABLE", "support_ref": answer.support_ref or "EG_DAILY_VERIFY_UNAVAILABLE",
                      "http_status": answer.status}
    try:
        return bridge.record_remote_listing(cfg, nonce, answer.body, now_iso, year=year), {}
    except bridge.YearFolderNotReady as exc:
        return None, {"outcome": "NOT_READY", "support_ref": exc.support_ref, "cause": exc.cause, "year": exc.year}
    except AppError as exc:
        return None, {"outcome": "REFUSED", "support_ref": getattr(exc, "support_ref", None)}


def _line(result: dict) -> bytes:
    return (json.dumps(result, sort_keys=True) + "\n").encode("utf-8")


def _write_once(path: Path, data: bytes) -> None:
    with open(path, "xb") as handle:
        handle.write(data)
        handle.flush()


def _refusal(command: str, exc: AppError) -> dict:
    support_ref = getattr(exc, "support_ref", None) or "EG_NATIVE_REFUSED"
    exit_code = exc.exit_code if exc.exit_code in (10, 20, 64) else 64
    return bridge._result(command, "REFUSED" if exit_code == 64 else exc.status, exit_code, support_ref=support_ref,
                          error_class=type(exc).__name__)


class DailyRun:
    """One daily run. Holds no lease between Core commands; each Core command takes its own."""

    def __init__(self, cfg: bridge.NativeConfig, state, client: Any, clock: Clock) -> None:
        assert cfg.daily is not None
        self.cfg, self.state, self.client, self.clock = cfg, state, client, clock
        self.run_id = bridge.new_run_id()
        self.deadline_ms = clock.now_ms() + cfg.daily.run_deadline_minutes * 60_000
        self.steps: list[dict] = []
        self.withheld: list[str] = []
        self.email: dict[str, Any] = {"probe": None, "sent": 0, "uncertain": 0, "held": 0}
        self.email_ready: bool | None = None
        self.tried: set[str] = set()  # Drive intents that had their one attempt in this run
        self.year_waits: dict[str, str] = {}  # {Drive intent: reference}: the folder of its year is not ready

    # -- small helpers -----------------------------------------------------

    def now(self) -> int:
        return self.clock.now_ms()

    def note(self, kind: str, outcome: str, **fields: Any) -> None:
        self.steps.append({"step": kind, "outcome": outcome, **{k: v for k, v in fields.items() if v is not None}})

    def withhold(self, reason: str) -> None:
        if reason not in self.withheld:
            self.withheld.append(reason)

    def core(self, command: str, function: Callable[..., dict], *args: Any, **kwargs: Any) -> dict:
        """Run one Core command; a closed refusal comes back as its CLI-shaped result."""
        try:
            return function(*args, **kwargs)
        except AppError as exc:
            return _refusal(command, exc)

    # -- Drive Verify --------------------------------------------------------

    def ask(self, year: str | None) -> tuple[dict | None, dict]:
        """`ask_drive_verify`, with a note of every answer that is not a listing."""
        listing, problem = ask_drive_verify(self.cfg, self.client, year, bridge._iso(self.now()))
        if listing is None:
            self.note("drive-verify", **problem)
        return listing, problem

    def await_verified(self, step: dict) -> None:
        """Bounded poll after a seal (or for a sealed-but-unrecorded upload): record once Google's SHA-256
        and the local mirror match. It can end without a record (duplicates, or the window ended): the intent
        then stays as it is, and the next run offers it again. A folder of the year that is no longer ready counts as
        "not there yet": the file is written, so nothing but the look goes on."""
        intent_id, title, stream = step["intent_id"], step["display_filename"], step["stream"]
        window_end = min(self.deadline_ms, self.now() + self.cfg.daily.verify_window_minutes * 60_000)
        polls = 0
        while True:
            polls += 1
            listing, _problem = self.ask(step["folder_year"])
            if listing is not None:
                occupants = bridge.name_occupants(listing, title)
                if len(occupants) > 1:
                    # Never record, adopt or touch anything; an operator decides.
                    self.note("drive-await", "DUPLICATE_NAME", stream=stream, intent_id=intent_id,
                              support_ref="EG_DAILY_DRIVE_DUPLICATE_NAME", polls=polls)
                    return
                if occupants:
                    result = self.core("drive-record", bridge.drive_record, self.state, self.cfg, intent_id,
                                       {"outcome": "CREATED", "listing_nonce": listing["nonce"]},
                                       run_id=self.run_id, now_ms=self.now())
                    if result.get("support_ref") not in _RETRY_REFS:
                        self.note("drive-record", result["outcome"], stream=stream, intent_id=intent_id,
                                  support_ref=result.get("support_ref"), polls=polls)
                        return
            if self.now() + self.cfg.daily.verify_poll_seconds * 1000 > window_end:
                # Late sync: the intent stays as it is; the next run offers DRIVE_RECONCILE_PENDING.
                self.note("drive-await", "SYNC_PENDING", stream=stream, intent_id=intent_id,
                          support_ref="EG_DAILY_DRIVE_SYNC_PENDING", polls=polls)
                return
            self.clock.sleep(self.cfg.daily.verify_poll_seconds)

    def precheck(self, step: dict) -> None:
        """DRIVE_PRECHECK: file one bill. Whatever stops it, the bill stays as it is for the next run."""
        intent_id, stream = step["intent_id"], step["stream"]
        listing, problem = self.ask(step["folder_year"])
        if listing is None:
            if problem["outcome"] == "NOT_READY":
                self.tell_year_folder(step, problem["cause"])
            return
        evidence = {"listing_nonce": listing["nonce"]}
        sealed = self.core("drive-seal", bridge.drive_seal, self.state, self.cfg, intent_id, evidence,
                           run_id=self.run_id, now_ms=self.now())
        outcome = sealed["outcome"]
        self.note("drive-seal", outcome, stream=stream, intent_id=intent_id, support_ref=sealed.get("support_ref"))
        if outcome == "SEALED":
            self.await_verified(step)
        elif outcome == "RECONCILE":
            adopted = self.core("drive-adopt", bridge.drive_adopt, self.state, self.cfg, intent_id, evidence,
                                run_id=self.run_id, now_ms=self.now())
            self.note("drive-adopt", adopted["outcome"], stream=stream, intent_id=intent_id,
                      support_ref=adopted.get("support_ref"))

    def tell_year_folder(self, step: dict, cause: str) -> None:
        """The bill waits for the folder of its year. Only once its email is recorded does the report call it
        BLOCKED, so that the monitor leaves it to that email; else it stays PENDING and the monitor tells."""
        told = self.core("year-folder", bridge.year_folder_wait, self.state, self.cfg, step["intent_id"], cause,
                         run_id=self.run_id, now_ms=self.now())
        self.note("year-folder", told["outcome"], stream=step["stream"], intent_id=step["intent_id"],
                  support_ref=told.get("support_ref"))
        if told["outcome"] == "YEAR_FOLDER_WAIT":
            self.year_waits[step["intent_id"]] = told["support_ref"]

    # -- owner email ---------------------------------------------------------

    def probe(self) -> bool:
        """One PROBE per run (no send)."""
        verdict = probe_email(self.cfg, self.client)
        self.email["probe"] = verdict
        return verdict == "READY"

    def send(self, notification_id: str) -> None:
        """Seal, one POST, record: inside one lease session."""
        from .native_notify import NotificationStore, store_path

        now_iso = bridge._iso(self.now())
        try:
            with bridge._session(self.state, self.now(), self.cfg), NotificationStore(store_path(self.cfg)) as store:
                request = notify.seal_n8n(store, self.cfg, notification_id, now_iso)
                answer = self.client.post(loopback.EMAIL_PATH, request, loopback.EMAIL_TIMEOUT_SECONDS)
                evidence = email_evidence(request, answer)
                recorded = notify.record(store, notification_id, evidence, bridge._iso(self.now()))
        except AppError as exc:
            result = _refusal("notify-n8n", exc)
            self.note("notify", result["outcome"], notification_id=notification_id, support_ref=result["support_ref"])
            if result["support_ref"] == "EG_DAILY_EMAIL_DISPATCH_MARKER_EXISTS":
                self.email["held"] += 1
            return
        key = {"SENT": "sent", "UNKNOWN": "uncertain", "HOLD": "held"}.get(recorded["outcome"])
        if key:
            self.email[key] += 1
        self.note("notify", recorded["outcome"], notification_id=notification_id,
                  support_ref=evidence.get("support_ref"))

    # -- the loop ------------------------------------------------------------

    def loop(self) -> None:
        for _ in range(MAX_STEPS):
            if self.now() >= self.deadline_ms:
                self.withhold("EG_DAILY_DEADLINE_REACHED")
                return
            step = self.core("next", bridge.next_step, self.state, self.cfg, run_id=self.run_id, now_ms=self.now(),
                             plan_notifications=self.email_ready is not False, tried=frozenset(self.tried))
            outcome = step["outcome"]
            if outcome == "DRIVE_PRECHECK":
                self.tried.add(step["intent_id"])
                self.precheck(step)
            elif outcome == "DRIVE_RECONCILE_PENDING":
                self.tried.add(step["intent_id"])
                self.await_verified(step)
            elif outcome == "RETRY_LATER":
                # This bill cannot start now (no named copy, or no synced folder). The other one may.
                self.tried.add(step["intent_id"])
                self.note("next", outcome, stream=step["stream"], support_ref=step["support_ref"])
            elif outcome == "NOTIFY_DRAFT":
                if self.email_ready is None:
                    self.email_ready = self.probe()
                if self.email_ready:
                    self.send(step["notification_id"])
                # Not ready: the next `next_step` leaves notifications PENDING and plans Drive work only.
            elif outcome == "HOLD":
                self.note("next", "HOLD", stream=step.get("stream"), support_ref=step.get("support_ref"))
            else:
                # Nothing left to do (IDLE, CEILING_REACHED, NOTIFY_CEILING_REACHED) is a good end. Every other
                # answer is a refusal (another command at work, the state file cannot be written): bills may be
                # left unchecked with nobody told. The exit code decides, so no refusal has to be listed here.
                self.note("next", outcome, stream=step.get("stream"), support_ref=step.get("support_ref"))
                if step["exit_code"] != bridge.EXIT_OK:
                    self.withhold("EG_DAILY_CORE_REFUSED")
                return
        self.withhold("EG_DAILY_STEP_LIMIT_REACHED")


def ask_owner_email(cfg: bridge.NativeConfig, client: Any) -> tuple[str, Any]:
    """The PROBE of Owner Email: (verdict, answer). READY only when n8n is healthy, the Owner Email workflow answers the PROBE (no send) with the echoed
    nonce, its sender credential's account equals `gmail.account` and its fixed recipient hashes to the
    configured one. Otherwise a closed reference; nothing is sealed."""
    if not client.health():
        return "EG_DAILY_N8N_UNHEALTHY", None
    nonce = bridge.new_nonce()
    answer = client.post(loopback.EMAIL_PATH, {"schema": notify.EMAIL_REQUEST_SCHEMA, "mode": "PROBE", "nonce": nonce},
                         loopback.EMAIL_TIMEOUT_SECONDS)
    body = answer.body
    recipient = hashlib.sha256(cfg.gmail.to[0].lower().encode("utf-8")).hexdigest()
    ok = (answer.outcome == loopback.OK and type(body) is dict
          and body.get("schema") == notify.EMAIL_RESPONSE_SCHEMA and body.get("mode") == "PROBE"
          and body.get("nonce") == nonce and body.get("ready") is True
          and type(body.get("sender_account")) is str and body["sender_account"].lower() == cfg.gmail.account.lower()
          and body.get("recipient_sha256") == recipient)
    return "READY" if ok else "EG_DAILY_EMAIL_PROBE_FAILED", body


def probe_email(cfg: bridge.NativeConfig, client: Any) -> str:
    """The verdict of `ask_owner_email`. The daily run needs no more, so an older Owner Email still sends."""
    return ask_owner_email(cfg, client)[0]


def _runner_starts(runner: Path, code: Path, config: Path) -> bool:
    """Whether a rendered `egdaily.ps1` starts the copy in `code` with the settings in `config`. Reads only."""
    try:
        text = runner.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return False
    found = [re.findall(pattern + r"'([^'\r\n]+)'[ \t\r]*$", text, re.MULTILINE) for pattern in (
        r"^\$EgHome = ", r"^\$Code = Join-Path \$EgHome ", r"^\$Config = Join-Path \$EgHome ")]
    if any(len(values) != 1 for values in found):
        return False
    home, *named = (values[0].replace("\\", "/") for values in found)
    return [os.path.normcase(os.path.realpath(Path(home) / name)) for name in named] == [
        os.path.normcase(os.path.realpath(path)) for path in (code, config)]


def _notice_states(cfg: bridge.NativeConfig) -> dict[str, tuple[str, str]]:
    """Every owner notification as {id: (kind, state)}."""
    with notify.NotificationStore(notify.store_path(cfg)) as store:
        return {row["notification_id"]: (row["kind"], row["state"]) for row in store.rows()}


def _lost_kinds(before: dict[str, tuple[str, str]], after: dict[str, tuple[str, str]]) -> set[str]:
    """The kinds with an email that was lost in this run. An email lost in an earlier run is not lost again,
    so the owner is told once; it is never sent again and its state stays as it is."""
    return {notice[0] for nid, notice in after.items()
            if notice[1] in ("UNKNOWN", "HOLD", "SEALED") and before.get(nid) != notice}


def email_evidence(request: dict, answer: loopback.Answer) -> dict:
    """Map the one n8n answer to typed record evidence. Only an exact SENT echo is SENT; a closed refusal
    before any send, or no request at all, is DENIED (HOLD); everything else is uncertain (UNKNOWN)."""
    base = {"transport": notify.TRANSPORT_N8N, "draft_id": request["dispatch_id"]}
    body = answer.body if type(answer.body) is dict else {}
    echoed = (body.get("schema") == notify.EMAIL_RESPONSE_SCHEMA and body.get("mode") == "SEND"
              and body.get("notification_id") == request["notification_id"]
              and body.get("dispatch_id") == request["dispatch_id"])
    message_id = body.get("message_id")
    if (answer.outcome == loopback.OK and echoed and body.get("outcome") == "SENT" and type(message_id) is str
            and bridge._PROVIDER_ID_RE.fullmatch(message_id)):
        return {**base, "outcome": "SENT", "message_id": message_id}
    if answer.outcome == loopback.NOT_SENT:
        return {**base, "outcome": "DENIED", "support_ref": answer.support_ref}
    if answer.status == 422 and body.get("outcome") == "REFUSED" and body.get("schema") == notify.EMAIL_RESPONSE_SCHEMA:
        return {**base, "outcome": "DENIED", "support_ref": "EG_DAILY_EMAIL_REFUSED"}
    if answer.status in (401, 403, 404):
        # n8n refused the request before running the workflow (Header Auth mismatch is 401 per the official
        # n8n Skills; 403 was observed live for the monitor webhook) or no webhook is active (404).
        return {**base, "outcome": "DENIED", "support_ref": "EG_DAILY_EMAIL_WEBHOOK_REFUSED"}
    if answer.outcome == loopback.SENT_UNCERTAIN:
        return {**base, "outcome": "NO_RESPONSE", "support_ref": answer.support_ref}
    return {**base, "outcome": "ERROR", "support_ref": "EG_DAILY_EMAIL_OUTCOME_UNCERTAIN"}


def _new_run_dir(root: Path, now: datetime) -> Path:
    from .publication import ensure_no_reparse_components

    ensure_no_reparse_components(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / now.strftime(RUN_DIR_FORMAT)
    path.mkdir()  # never reuse a folder: one run, one report
    return path


def run(cfg: bridge.NativeConfig, adapters: Callable[[], dict], *, client: Any = None, clock: Clock | None = None) -> dict:
    """The whole daily run. `adapters` builds the portal adapters (called once, inside the run)."""
    from .state import StateV4Store

    if cfg.daily is None:
        raise bridge.NativeRefusal("EG_DAILY_CONFIG_REQUIRED")
    clock = clock or Clock()
    client = client or client_for(cfg)
    run_dir = _new_run_dir(cfg.daily.runs_root, clock.local_now())
    started = bridge._iso(clock.now_ms())
    bridge.latch_remote_policy(cfg, started)
    acquired: dict = {}
    status: dict = {}
    with StateV4Store(cfg.state_path) as state:
        daily = DailyRun(cfg, state, client, clock)
        before = _notice_states(cfg)
        try:
            acquired = bridge.acquire(state, cfg, adapters(), run_id=daily.run_id, now_ms=clock.now_ms())
        except AppError as exc:
            acquired = _refusal("acquire", exc)
        _write_once(run_dir / "acquire.json", _line(acquired))
        if acquired.get("outcome") == "ACQUIRED":
            daily.loop()
        else:
            daily.withhold("EG_DAILY_ACQUIRE_REFUSED")
        try:
            status = bridge.status(state, cfg, clock.now_ms(), daily.year_waits)
        except AppError as exc:
            status = _refusal("status", exc)
            daily.withhold("EG_DAILY_STATUS_REFUSED")
        _write_once(run_dir / "status.json", _line(status))
    after = _notice_states(cfg)
    if (notify.KIND_FAILURE, "PENDING") in after.values():
        daily.withhold("EG_DAILY_FAILURE_NOTICE_UNDELIVERED")
    waiting = (notify.KIND_SUCCESS, "PENDING")
    if any(before.get(nid) == notice == waiting for nid, notice in after.items()):
        # This run could not send it either. The first run is left out: the next one sends it as a rule.
        daily.withhold("EG_DAILY_FILED_NOTICE_UNDELIVERED")
    lost = _lost_kinds(before, after)
    if notify.KIND_FAILURE in lost:
        daily.withhold("EG_DAILY_FAILURE_NOTICE_UNCERTAIN")
    if notify.KIND_SUCCESS in lost:  # the bill is in Drive, but the owner did not hear of it
        daily.withhold("EG_DAILY_FILED_NOTICE_UNCERTAIN")
    report = WITHHELD if daily.withheld else SUBMIT
    evidence = {
        "schema": DAILY_EVIDENCE_SCHEMA, "run_id": daily.run_id, "started_at": started,
        "finished_at": bridge._iso(clock.now_ms()), "acquire_outcome": acquired.get("outcome"),
        "status_outcome": status.get("outcome"), "steps": daily.steps, "email": daily.email,
        "monitor_report": report, "withheld_reasons": daily.withheld,
    }
    _write_once(run_dir / "daily.json", (json.dumps(evidence, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    exit_code = bridge.EXIT_OK if report == SUBMIT else bridge.EXIT_HOLD
    return bridge._result("daily", "COMPLETED" if report == SUBMIT else "WITHHELD", exit_code,
                          run_dir=str(run_dir), monitor_report=report, withheld_reasons=daily.withheld,
                          status_outcome=status.get("outcome"))


def preflight(cfg: bridge.NativeConfig, *, client: Any = None, now_ms: int | None = None, runner: Path | None = None,
              config_path: Path | None = None) -> dict:
    """Stateful cutover check (docs/native_daily_claude_free.md section 8). It does not latch, but it is not
    read-only: it may create the provenance remote-verification tables, writes one listing file and one
    `drive_remote_listing` row per folder it looks at, and runs live n8n executions (an Owner Email PROBE and one
    Drive Verify per folder).

    It proves that the settings name the folders in use: no upload is open, the last confirmed bill of each stream is
    where the settings say, in Google Drive (SHA-256 and the file id of its receipt) and on this PC, and the folder
    for the bills of this year is ready, in Google Drive and on this PC.

    It also holds while a live part is older than this copy needs: Owner Email (its words for a waiting bill and its
    subject prefix), Drive Verify (the question for a year) and, when `runner` names the installed or the rendered
    `egdaily.ps1`, the copy and the settings (`config_path`) that it starts."""
    import sqlite3

    from .native_notify import store_path
    from .state import StateV4Store

    if cfg.daily is None:
        raise bridge.NativeRefusal("EG_DAILY_CONFIG_REQUIRED")
    client = client or client_for(cfg)
    now_ms = now_ms if now_ms is not None else Clock().now_ms()
    checks: dict[str, str] = {}
    with StateV4Store(cfg.state_path) as state:
        verified, open_uploads = [], 0
        for stream in bridge.STREAM_LABELS:
            rows = [row for row in state.invoices_for_stream(stream)
                    if state.intents_for_invoice(row["invoice_key"])["DRIVE_UPLOAD"]["state"] == "VERIFIED"]
            open_uploads += sum(state.intents_for_invoice(row["invoice_key"])["DRIVE_UPLOAD"]["state"]
                                in ("PENDING", "DISPATCHED", "UNKNOWN") for row in state.invoices_for_stream(stream))
            verified.extend(rows)
            checks[f"latest_verified_{stream}"] = "PRESENT" if rows else "NONE"
        checks["open_uploads"] = "PASS" if open_uploads == 0 else "HOLD_UPLOAD_OPEN"
        latest = {row["stream"]: (row, bridge.verified_drive_file_id(state, row)) for row in verified}  # the last one stands
        notifications_path = store_path(cfg)
        if not notifications_path.exists():
            checks["notification_history"] = "HOLD_MISSING" if verified else "PASS_EMPTY"
        else:
            connection = sqlite3.connect(notifications_path.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                counts = dict(connection.execute("SELECT state, COUNT(*) FROM notification GROUP BY state").fetchall())
                keys = {row[0] for row in connection.execute("SELECT dedup_key FROM notification")}
            finally:
                connection.close()
            in_flight = counts.get("PENDING", 0) + counts.get("SEALED", 0)
            missing_success = [row for row in verified if f"SUCCESS|{row['invoice_key']}" not in keys]
            checks["notification_in_flight"] = "PASS" if in_flight == 0 else "HOLD_PENDING_OR_SEALED"
            checks["notification_success_history"] = "PASS" if not missing_success else "HOLD_UNNOTIFIED_VERIFIED"
            checks["notification_sent"] = str(counts.get("SENT", 0))
        checks["legacy_gmail_send_pending"] = str(sum(
            1 for stream in bridge.STREAM_LABELS for row in state.invoices_for_stream(stream)
            if state.intents_for_invoice(row["invoice_key"]).get("GMAIL_SEND", {}).get("state") == "PENDING"))
    checks["remote_policy_latched"] = "YES" if bridge.remote_policy_latched(cfg) else "NO"
    checks["n8n_health"] = "PASS" if client.health() else "HOLD_UNHEALTHY"
    verdict, answer = ask_owner_email(cfg, client)
    checks["owner_email_probe"] = "PASS" if verdict == "READY" else "HOLD_" + verdict
    if verdict == "READY":
        # Else the email about a waiting bill would fail the render check and never go out.
        checks["owner_email_words"] = ("PASS" if answer.get("waiting_emails") == notify.waiting_emails(cfg)
                                       else "HOLD_OTHER_VERSION")
    checks["runner"] = ("NOT_LOOKED_AT" if runner is None or config_path is None
                        else "PASS" if _runner_starts(runner, CODE_ROOT, config_path) else "HOLD_OTHER_VERSION")
    # The folder the next bills need: of this year, or of the first year that has a folder of its own.
    until = cfg.drive.bills_in_parent_until_year
    this_year = str(max(datetime.fromtimestamp(now_ms / 1000).year, int(until) + 1 if until else 0))
    listings: dict[str | None, dict | None] = {}
    for year in [this_year, *(bridge.bill_folder_year(cfg, row) for row, _file_id in latest.values())]:
        if year in listings:
            continue
        listings[year], problem = ask_drive_verify(cfg, client, year, bridge._iso(now_ms))
        name = "drive_verify" if year is None else f"drive_verify_{year}"
        checks[name] = "PASS" if listings[year] is not None else "HOLD_" + str(
            problem.get("support_ref") or problem.get("http_status"))
    if listings[this_year] is not None:
        missing = bridge.sync_folder_problem(bridge.year_sync_folder(cfg, this_year))
        checks[f"synced_folder_{this_year}"] = "PASS" if missing is None else "HOLD_" + missing
    for stream, (row, file_id) in latest.items():
        listing = listings[bridge.bill_folder_year(cfg, row)]
        if listing is not None:
            occupants = bridge.name_occupants(listing, row["display_filename"])
            verdict = (bridge.remote_verdict(row, occupants[0], listing["folder_id"]) if len(occupants) == 1
                       else "NOT_UNIQUE" if occupants else "NOT_THERE")
            if verdict == "MATCH" and occupants[0]["id"] != file_id:
                verdict = "OTHER_FILE"
            checks[f"google_sha256_{stream}"] = "PASS" if verdict == "MATCH" else "HOLD_" + verdict
        mirror = bridge._local_mirror_verdict(cfg, row)
        checks[f"synced_file_{stream}"] = "PASS" if mirror else "HOLD_NOT_THERE" if mirror is None else "HOLD_DIFFERENT"
    holds = sorted(name for name, value in checks.items() if value.startswith("HOLD"))
    return bridge._result("daily-preflight", "PASS" if not holds else "HOLD",
                          bridge.EXIT_OK if not holds else bridge.EXIT_HOLD, schema_detail=PREFLIGHT_SCHEMA,
                          checks=checks, holds=holds)
