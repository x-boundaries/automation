"""StatementRun: one run of the downloader, in a fixed effect order.

lock -> latch check (no browser while latched; resend the latch's email only
if it was not delivered) -> choose the action -> profile checks -> open the
portal with the saved sign-in -> account check -> keep-alive, list or
download -> validate (all) -> guard check -> stage -> record.

Actions:

* ``run`` (the daily task): on the 2nd of the month or later, while last
  month is not filed and ``session.keep_alive_only`` is off, download it;
  otherwise visit the statement page once (keep-alive) when the last good
  visit is ``session.check_days`` or more days ago; otherwise do nothing
  (LL_NOTHING_DUE, no browser).
* ``keep-alive``, ``list``, ``download``: by hand.

A LL_SIGN_IN_NEEDED or LL_WRONG_ACCOUNT stop sets the latch and sends one
email. The bot does not open the portal again until a person signs in.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Callable, Mapping

from .alert import WRONG_ACCOUNT_REASON, AlertSender, WebhookAlertSender, build_payload
from .config import Config
from .errors import CODES, LATCH_CODES, CourierError
from .files import KINDS, FileInvalid, alert_due, previous_month, statement_filename, validate_statement
from .guard import ReadOnlyGuard
from .portal import PlaywrightPortal
from .profile import SessionProfile
from .store import ALERT_DONE, RunLock, StatementStore, sha256_hex

PortalFactory = Callable[[Config, ReadOnlyGuard], object]
COMMANDS = ("run", "keep-alive", "list", "download")
FIRST_DOWNLOAD_DAY = 2   # last month's statement is looked for from the 2nd


def due_action(config: Config, store: StatementStore, today: date, *, visit: bool = False) -> str:
    """What the daily run does today: download, keep_alive or none.
    ``visit`` turns "none" into a keep-alive (the check right after a sign-in)."""

    if today.day >= FIRST_DOWNLOAD_DAY and not config.keep_alive_only:
        filed = store.filed(previous_month(today))
        if not all(kind in filed for kind in KINDS):
            return "download"
    last_alive = store.last_alive_day()
    if visit or last_alive is None or last_alive + timedelta(days=config.check_days) <= today:
        return "keep_alive"
    return "none"


class StatementRun:
    def __init__(
        self,
        config: Config,
        *,
        today: date,
        portal_factory: PortalFactory = PlaywrightPortal,
        alert_sender: AlertSender | None = None,
        profile: SessionProfile | None = None,
        shapes: bool = False,
    ) -> None:
        self._config = config
        self._today = today
        self._portal_factory = portal_factory
        self._alert_sender = alert_sender or WebhookAlertSender(config.alert)
        self._profile = profile or SessionProfile(config.profile_dir)
        self._shapes = shapes
        self._guard = config.build_guard()
        self._alive = False
        self._action = "none"

    def execute(self, command: str, month: str | None = None, *, visit: bool = False) -> dict[str, object]:
        """Run one command. ``visit`` (run only): visit the portal even when
        nothing is due, to check a new sign-in."""

        if command not in COMMANDS:
            raise ValueError("unknown command")
        result: dict[str, object] = {"command": command}
        try:
            with RunLock(self._config.state_dir):
                store = StatementStore(self._config.state_dir, self._config.staging_dir)
                reason = None
                try:
                    code = self._locked(store, command, month, visit, result)
                except CourierError as error:
                    code = error.code
                    reason = error.detail or None
                    if code in LATCH_CODES and self._action != "latched":
                        self._alive = False
                        result["alert"] = self._latch(store, code, reason)
                    if code == "LL_SIGN_IN_NEEDED":
                        result["reason"] = reason
                    elif code == "LL_STATE_ERROR" and reason:
                        result["detail"] = reason
                    if error.drift is not None:  # LL_LAYOUT_DRIFT from the portal: key + counts only
                        result["drift"] = error.drift
                    if code == "LL_NOT_YET_AVAILABLE":
                        result["alert_due"] = alert_due(self._today)
                except Exception as exc:
                    # Fail closed with a coded result; the type name only, never its text.
                    code = "LL_UNEXPECTED_ERROR"
                    result["detail"] = type(exc).__name__
                result["action"] = self._action
                store.record_run(self._today, command, self._action, result.get("month"), code, reason,
                                 self._alive)
        except CourierError as error:
            # Lock busy or state unusable: nothing else was touched.
            code = error.code
            if error.detail:
                result["detail"] = error.detail
        result["code"] = code
        result["message"] = CODES[code][1]
        result["exit_status"] = CODES[code][0]
        result["guard"] = self._guard.summary()
        if self._shapes:
            result["shapes"] = self._guard.shape_log()
        return result

    # --- latch and alert -------------------------------------------------

    def _latch(self, store: StatementStore, code: str, reason: str | None) -> str:
        reason = reason or WRONG_ACCOUNT_REASON
        event_id = store.set_latch(code, reason, self._today)
        return self._send_alert(store, event_id, code, reason, self._today)

    def _send_alert(self, store: StatementStore, event_id: int, code: str, reason: str, since: date) -> str:
        # "pending" first: a run killed mid-send leaves a not-delivered mark,
        # so the next run sends again (the alert path, never the portal).
        store.record_alert(event_id, "pending")
        payload = build_payload(code, reason, since, self._config.masked_account, self._config.name)
        outcome = self._alert_sender.send(payload)
        store.record_alert(event_id, outcome)
        return outcome

    def _latched(self, store: StatementStore, result: dict[str, object]) -> tuple[str, str] | None:
        latch = store.latch()
        if latch is None:
            return None
        self._action = "latched"
        code, reason = str(latch["code"]), str(latch["reason"])
        result["latch"] = {"code": code, "reason": reason, "since": latch["since"]}
        if store.alert_outcome(int(latch["id"])) not in ALERT_DONE:
            result["alert"] = self._send_alert(store, int(latch["id"]), code, reason,
                                               date.fromisoformat(str(latch["since"])))
        return code, reason

    # --- the run ---------------------------------------------------------

    def _locked(self, store: StatementStore, command: str, month: str | None, visit: bool,
                result: dict[str, object]) -> str:
        latched = self._latched(store, result)
        if latched is not None:
            code, reason = latched
            raise CourierError(code, reason if code == "LL_SIGN_IN_NEEDED" else "")

        if command == "run":
            self._action = due_action(self._config, store, self._today, visit=visit)
            if self._action == "none":
                return "LL_NOTHING_DUE"
        else:
            self._action = command.replace("-", "_")
        if self._action == "download":
            month = month or previous_month(self._today)
            result["month"] = month
            filed = store.filed(month)
            if all(kind in filed for kind in KINDS):
                result["files"] = [dict(kind=k, status="already_filed", **filed[k]) for k in KINDS]
                return "LL_ALREADY_FILED"

        self._check_profile(result)
        with self._portal_factory(self._config, self._guard) as portal:
            result["account"] = portal.open_session()
            self._alive = True
            if self._action == "keep_alive":
                portal.keep_alive()
                self._final_check()
                return "LL_OK"
            months = portal.list_statements()
            if self._action == "list":
                self._final_check()
                filed_months = store.filed_months()
                result["months"] = [{"month": m, "filed": sorted(filed_months.get(m, []))} for m in months]
                return "LL_OK"
            if month not in months:
                self._final_check()
                raise CourierError("LL_NOT_YET_AVAILABLE")
            filed = store.filed(month)
            downloaded: dict[str, tuple[str, bytes, bool]] = {}
            for kind in KINDS:
                if kind in filed:
                    continue
                data, server_month_checked = portal.download(month, kind)
                try:
                    extension = validate_statement(kind, data)
                except FileInvalid as exc:
                    raise CourierError("LL_FILE_INVALID", kind) from exc
                downloaded[kind] = (statement_filename(month, kind, self._config.label, extension), data,
                                    server_month_checked)

        # Last check before anything is filed: no sign of an ended session and
        # no refusal may have happened at all.
        self._final_check()
        files = []
        for kind in KINDS:
            if kind in downloaded:
                filename, data, server_month_checked = downloaded[kind]
                status = store.stage(month, kind, filename, data)
                files.append({"kind": kind, "filename": filename, "size": len(data),
                              "sha256": sha256_hex(data), "status": status,
                              "server_month_checked": server_month_checked})
            else:
                files.append(dict(kind=kind, status="already_filed", **filed[kind]))
        result["files"] = files
        return "LL_OK"

    def _check_profile(self, result: dict[str, object]) -> None:
        """No browser without a saved sign-in in a private folder."""

        problem = self._profile.acl_problem()
        if problem == "missing" or (problem is None and not self._profile.has_sign_in()):
            raise CourierError("LL_SIGN_IN_NEEDED", "no_session")
        if problem is not None:
            result["acl"] = problem
            raise CourierError("LL_STATE_ERROR", "profile_acl")

    def _final_check(self) -> None:
        if self._guard.captcha_seen:
            raise CourierError("LL_SIGN_IN_NEEDED", "human_check")
        if self._guard.login_page_seen:
            raise CourierError("LL_SIGN_IN_NEEDED", "login_page")
        if self._guard.refresh_refused:
            raise CourierError("LL_SIGN_IN_NEEDED", "refresh_refused")
        if self._guard.violations:
            raise CourierError("LL_GUARD_BLOCKED", self._guard.violations[0].reason)


def run_command(
    config: Config,
    command: str,
    *,
    today: date,
    month: str | None = None,
    visit: bool = False,
    portal_factory: PortalFactory = PlaywrightPortal,
    alert_sender: AlertSender | None = None,
    profile: SessionProfile | None = None,
    shapes: bool = False,
) -> Mapping[str, object]:
    return StatementRun(config, today=today, portal_factory=portal_factory, alert_sender=alert_sender,
                        profile=profile, shapes=shapes).execute(command, month, visit=visit)
