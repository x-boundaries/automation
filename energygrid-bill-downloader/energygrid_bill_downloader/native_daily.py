"""The daily run of the EnergyGrid native Core (#226 V3 G1, Web #226:6233858196).

    python -m energygrid_bill_downloader.native_cli daily --config <private native config with `daily`>

The run drives the Core functions in one fixed order, with no model in the loop:

    new run folder -> acquire -> acquire.json
    bounded loop of `next_step`:
        DRIVE_PRECHECK           Drive Verify listing -> drive_seal (the Core writes the synced file)
                                 -> poll Drive Verify -> drive_record once Google's SHA-256 matches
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

    def listing(self) -> dict | None:
        """One Drive Verify answer recorded as Core evidence, or None (unavailable or refused)."""
        nonce = bridge.new_nonce()
        answer = self.client.post(loopback.VERIFY_PATH, {"schema": bridge.LISTING_REQUEST_SCHEMA, "nonce": nonce},
                                  loopback.VERIFY_TIMEOUT_SECONDS)
        if answer.outcome != loopback.OK:
            self.note("drive-verify", "UNAVAILABLE", support_ref=answer.support_ref or "EG_DAILY_VERIFY_UNAVAILABLE",
                      http_status=answer.status)
            return None
        try:
            return bridge.record_remote_listing(self.cfg, nonce, answer.body, bridge._iso(self.now()))
        except AppError as exc:
            self.note("drive-verify", "REFUSED", support_ref=getattr(exc, "support_ref", None))
            return None

    def await_verified(self, intent_id: str, title: str, stream: str) -> None:
        """Bounded poll after a seal (or for a sealed-but-unrecorded upload): record once Google's SHA-256
        and the local mirror match. It can end without a record (duplicates, or the window ended): the intent
        then stays as it is, and the next run offers it again."""
        window_end = min(self.deadline_ms, self.now() + self.cfg.daily.verify_window_minutes * 60_000)
        polls = 0
        while True:
            polls += 1
            listing = self.listing()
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
        intent_id, stream, title = step["intent_id"], step["stream"], step["display_filename"]
        listing = self.listing()
        if listing is None:
            return
        evidence = {"listing_nonce": listing["nonce"]}
        sealed = self.core("drive-seal", bridge.drive_seal, self.state, self.cfg, intent_id, evidence,
                           run_id=self.run_id, now_ms=self.now())
        outcome = sealed["outcome"]
        self.note("drive-seal", outcome, stream=stream, intent_id=intent_id, support_ref=sealed.get("support_ref"))
        if outcome == "SEALED":
            self.await_verified(intent_id, title, stream)
        elif outcome == "RECONCILE":
            adopted = self.core("drive-adopt", bridge.drive_adopt, self.state, self.cfg, intent_id, evidence,
                                run_id=self.run_id, now_ms=self.now())
            self.note("drive-adopt", adopted["outcome"], stream=stream, intent_id=intent_id,
                      support_ref=adopted.get("support_ref"))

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
                self.await_verified(step["intent_id"], step["display_filename"], step["stream"])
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


def probe_email(cfg: bridge.NativeConfig, client: Any) -> str:
    """READY only when n8n is healthy, the Owner Email workflow answers the PROBE (no send) with the echoed
    nonce, its sender credential's account equals `gmail.account` and its fixed recipient hashes to the
    configured one. Otherwise a closed reference; nothing is sealed."""
    if not client.health():
        return "EG_DAILY_N8N_UNHEALTHY"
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
    return "READY" if ok else "EG_DAILY_EMAIL_PROBE_FAILED"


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
            status = bridge.status(state, cfg, clock.now_ms())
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


def preflight(cfg: bridge.NativeConfig, *, client: Any = None, now_ms: int | None = None) -> dict:
    """Stateful cutover check (docs/native_daily_claude_free.md section 8). It does not latch, but it is not
    read-only: it may create the provenance remote-verification tables, writes one listing file and one
    `drive_remote_listing` row, and runs two live n8n executions (an Owner Email PROBE and Drive Verify)."""
    import sqlite3

    from .native_notify import store_path
    from .state import StateV4Store

    if cfg.daily is None:
        raise bridge.NativeRefusal("EG_DAILY_CONFIG_REQUIRED")
    client = client or client_for(cfg)
    now_ms = now_ms if now_ms is not None else Clock().now_ms()
    checks: dict[str, str] = {}
    with StateV4Store(cfg.state_path) as state:
        verified = []
        for stream in bridge.STREAM_LABELS:
            rows = [row for row in state.invoices_for_stream(stream)
                    if state.intents_for_invoice(row["invoice_key"])["DRIVE_UPLOAD"]["state"] == "VERIFIED"]
            verified.extend(rows)
            checks[f"latest_verified_{stream}"] = "PRESENT" if rows else "NONE"
        latest = {stream: [row for row in verified if row["stream"] == stream][-1:] for stream in bridge.STREAM_LABELS}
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
    verdict = probe_email(cfg, client)
    checks["owner_email_probe"] = "PASS" if verdict == "READY" else "HOLD_" + verdict
    nonce = bridge.new_nonce()
    answer = client.post(loopback.VERIFY_PATH, {"schema": bridge.LISTING_REQUEST_SCHEMA, "nonce": nonce},
                         loopback.VERIFY_TIMEOUT_SECONDS)
    listing = None
    if answer.outcome == loopback.OK:
        try:
            listing = bridge.record_remote_listing(cfg, nonce, answer.body, bridge._iso(now_ms))
        except AppError as exc:
            checks["drive_verify"] = "HOLD_" + str(getattr(exc, "support_ref", "EG_DRIVE_LISTING_INVALID"))
    else:
        checks["drive_verify"] = "HOLD_" + str(answer.support_ref or answer.status)
    if listing is not None:
        checks["drive_verify"] = "PASS"
        for stream, rows in latest.items():
            if not rows:
                continue
            occupants = bridge.name_occupants(listing, rows[0]["display_filename"])
            verdict = bridge.remote_verdict(cfg, rows[0], occupants[0]) if len(occupants) == 1 else "NOT_UNIQUE"
            checks[f"google_sha256_{stream}"] = "PASS" if verdict == "MATCH" else "HOLD_" + verdict
    holds = sorted(name for name, value in checks.items() if value.startswith("HOLD"))
    return bridge._result("daily-preflight", "PASS" if not holds else "HOLD",
                          bridge.EXIT_OK if not holds else bridge.EXIT_HOLD, schema_detail=PREFLIGHT_SCHEMA,
                          checks=checks, holds=holds, listing_nonce=listing["nonce"] if listing else None)
