"""StatementRun: one run of the downloader, in a fixed effect order.

lock -> latch check (no browser while latched; resend the latch's email only
if it was not delivered) -> choose the action -> profile checks -> open the
portal with the saved sign-in -> account check -> keep-alive, list or
download -> validate (all) -> guard check -> stage -> copy to the shared drive
folder (drive_copy.py) -> record -> the codes-only status file for the daily
health check (daily ``run`` only; status.py).

The copy needs no portal. ``run`` and ``download`` make it whatever the portal
step ended with (nothing due, latched, stopped), so a copy that failed is tried
again by the next run. It sends one alert per failed copy. A failed copy turns
a good or not-yet-listed run into LL_COPY_FAILED; any other stop keeps its code.

Actions:

* ``run`` (the daily task): on the 2nd of the month or later, while last
  month is not filed and ``session.keep_alive_only`` is off, download (the
  catch-up: every listed, unfiled month from the one after the newest filed
  month up to last month, oldest first, at most ``CATCH_UP_LIMIT``; with
  nothing filed yet, last month only); otherwise visit the statement page once (keep-alive) when the last good
  visit is ``session.check_days`` or more days ago; otherwise do nothing
  (LL_NOTHING_DUE, no browser).
* ``keep-alive``, ``list``, ``download``: by hand.

A LL_SIGN_IN_NEEDED or LL_WRONG_ACCOUNT stop sets the latch and sends one
email. The bot does not open the portal again until a person signs in.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Callable, Mapping

from .alert import WRONG_ACCOUNT_REASON, AlertSender, WebhookAlertSender, build_copy_payload, build_payload
from .config import Config
from .drive_copy import CopyResult, DriveFolder, StatementCopier
from .errors import CODES, EXIT_NOT_YET, EXIT_OK, LATCH_CODES, CourierError
from .files import (KINDS, FileInvalid, alert_due, month_key, previous_month, statement_filename,
                    validate_statement)
from .guard import ReadOnlyGuard
from .portal import PlaywrightPortal
from .profile import SessionProfile
from .status import StatusFile, build_status, newest_filed_month
from .store import ALERT_DONE, RunLock, StatementStore, sha256_hex

PortalFactory = Callable[[Config, ReadOnlyGuard], object]
COMMANDS = ("run", "keep-alive", "list", "download")
COPY_COMMANDS = ("run", "download")
FIRST_DOWNLOAD_DAY = 2   # last month's statement is looked for from the 2nd
CATCH_UP_LIMIT = 12      # at most this many months in one daily run (the portal lists about a year)


def _month_after(month: str) -> str:
    year, number = int(month[:4]), int(month[5:7])
    return month_key(year + number // 12, number % 12 + 1)


def catch_up_months(store: StatementStore, today: date) -> tuple[list[str], list[str]]:
    """The months the daily download fetches, oldest first, and the older
    months of the gap it leaves out (``missed``, beyond ``CATCH_UP_LIMIT``).

    From the month after the newest fully filed month up to last month, so a
    long stop loses no statement. With nothing filed yet: last month only."""

    last = previous_month(today)
    complete = [m for m, kinds in store.filed_months().items() if all(k in kinds for k in KINDS) and m < last]
    if not complete:
        return [last], []
    months = [_month_after(max(complete))]
    while months[-1] < last:
        months.append(_month_after(months[-1]))
    return months[-CATCH_UP_LIMIT:], months[:-CATCH_UP_LIMIT]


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
        status_file: StatusFile | None = None,
    ) -> None:
        self._config = config
        self._today = today
        self._portal_factory = portal_factory
        self._alert_sender = alert_sender or WebhookAlertSender(config.alert)
        self._profile = profile or SessionProfile(config.profile_dir)
        self._shapes = shapes
        self._status = status_file or StatusFile(config.state_dir)
        self._guard = config.build_guard()
        self._drive = DriveFolder(config.drive_dir) if config.drive_dir else None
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
                    elif code in ("LL_STATE_ERROR", "LL_FILE_INVALID") and reason:
                        result["detail"] = reason
                    if error.drift is not None:  # from the portal: key + counts only
                        result["drift"] = error.drift
                    if code == "LL_NOT_YET_AVAILABLE":
                        result["alert_due"] = alert_due(self._today)
                except Exception as exc:
                    # Fail closed with a coded result; the type name only, never its text.
                    code = "LL_UNEXPECTED_ERROR"
                    result["detail"] = type(exc).__name__
                if command in COPY_COMMANDS and self._drive is not None:
                    code = self._copy_step(store, self._drive, code, result)
                result["action"] = self._action
                store.record_run(self._today, command, self._action, result.get("month"), code, reason,
                                 self._alive, refused=self._guard.stop_shapes())
                if command == "run":
                    self._write_status(store, code, result)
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

    def _write_status(self, store: StatementStore, code: str, result: dict[str, object]) -> None:
        """The daily run's codes-only status file for the server's daily health check. Never changes the
        run's own code: when the file cannot be written, the old one grows old and the health check says so."""

        try:
            last_filed = newest_filed_month(store.filed_months())
            waiting = None if self._drive is None else len({s.month for s in store.uncopied(self._drive.key)})
            self._status.write(build_status(
                finished_at=self._status.now(), action=self._action, code=code,
                keep_alive_only=self._config.keep_alive_only, last_filed_month=last_filed,
                missed_months=len(result.get("missed") or ()), copies_waiting=waiting))
        except (CourierError, OSError):
            result["status_file"] = "write_failed"

    # --- the copy to the shared drive -------------------------------------

    def _copy_step(self, store: StatementStore, drive: DriveFolder, code: str, result: dict[str, object]) -> str:
        """Copy what the shared drive folder does not have yet. Returns the run's code."""

        good = CODES[code][0] in (EXIT_OK, EXIT_NOT_YET)
        try:
            outcomes = StatementCopier(store, drive).run()
            failed = [o for o in outcomes if o.reason]
            result["copy"] = {
                "copied": [{"month": o.statement.month, "kind": o.statement.kind} for o in outcomes if not o.reason],
                "failed": [{"month": o.statement.month, "kind": o.statement.kind, "reason": o.reason} for o in failed]}
            alert = self._send_copy_alert(store, drive, failed)
            if alert:
                result["copy"]["alert"] = alert
        except CourierError as error:
            result["copy_error"] = error.detail
            return error.code if good else code
        except Exception as exc:
            result["copy_error"] = type(exc).__name__   # the type name only, never its text
            return "LL_UNEXPECTED_ERROR" if good else code
        return "LL_COPY_FAILED" if failed and good else code

    def _send_copy_alert(self, store: StatementStore, drive: DriveFolder, failed: list[CopyResult]) -> str | None:
        """One event for the failed copies whose alert has not gone out yet."""

        new = [o for o in failed if o.statement.copy_alert not in ALERT_DONE]
        if not new:
            return None
        statements = [o.statement for o in new]
        reasons: dict[str, str] = {}
        for outcome in new:
            reasons.setdefault(outcome.statement.month, str(outcome.reason))   # one line a month: its first file's
        store.record_copy_alert(drive.key, statements, "pending")
        sent = self._alert_sender.send(build_copy_payload(list(reasons.items()), self._today, self._config.name))
        store.record_copy_alert(drive.key, statements, sent)
        return sent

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
        wanted: list[str] = []
        missed: list[str] = []
        if self._action == "download":
            if command == "run":
                wanted, missed = catch_up_months(store, self._today)
            else:
                wanted = [month or previous_month(self._today)]
            month = wanted[-1]
            result["month"] = month
            filed = store.filed(month)
            if len(wanted) == 1 and all(kind in filed for kind in KINDS):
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
            # Oldest first. An older month of the gap that is no longer listed
            # is reported as missed; last month not listed yet is
            # LL_NOT_YET_AVAILABLE, after any older listed months are filed.
            fetch = [m for m in wanted if m in months]
            missed += [m for m in wanted[:-1] if m not in months]
            if missed:
                result["missed"] = missed
            if not fetch:
                self._final_check()
                raise CourierError("LL_NOT_YET_AVAILABLE")
            filed_kinds = {m: store.filed(m) for m in fetch}
            downloaded: dict[tuple[str, str], tuple[str, bytes, bool]] = {}
            for fetch_month in fetch:
                for kind in KINDS:
                    if kind in filed_kinds[fetch_month]:
                        continue
                    data, server_month_checked = portal.download(fetch_month, kind)
                    try:
                        extension = validate_statement(kind, data)
                    except FileInvalid as exc:
                        raise CourierError("LL_FILE_INVALID", f"not a valid {kind} file") from exc
                    downloaded[(fetch_month, kind)] = (
                        statement_filename(fetch_month, kind, self._config.label, extension), data,
                        server_month_checked)

        # Last check before anything is filed: no sign of an ended session and
        # no refusal may have happened at all.
        self._final_check()
        files = []
        for fetch_month in fetch:
            for kind in KINDS:
                # one month: the result shape as before; a catch-up names each file's month
                entry: dict[str, object] = {"month": fetch_month} if len(wanted) > 1 else {}
                entry["kind"] = kind
                if (fetch_month, kind) in downloaded:
                    filename, data, server_month_checked = downloaded[(fetch_month, kind)]
                    status = store.stage(fetch_month, kind, filename, data)
                    entry.update(filename=filename, size=len(data), sha256=sha256_hex(data), status=status,
                                 server_month_checked=server_month_checked)
                else:
                    entry.update(status="already_filed", **filed_kinds[fetch_month][kind])
                files.append(entry)
        result["files"] = files
        if month not in fetch:
            raise CourierError("LL_NOT_YET_AVAILABLE")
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
    status_file: StatusFile | None = None,
) -> Mapping[str, object]:
    return StatementRun(config, today=today, portal_factory=portal_factory, alert_sender=alert_sender,
                        profile=profile, shapes=shapes, status_file=status_file).execute(command, month, visit=visit)
