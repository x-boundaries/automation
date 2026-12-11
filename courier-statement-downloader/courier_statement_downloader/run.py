"""StatementRun: one run of the downloader, in a fixed effect order.

lock -> already-filed check -> login-stop check -> credentials -> login ->
list -> download -> validate (all) -> guard check -> stage -> record. Each run
makes at most one login attempt. After a refused login, one-time code or bot
check, or any other result than LL_OK once the login was submitted, no further
login is tried on the same Singapore day. The login record is written to disk
before the submit click, so a run that is killed or crashes after it still
counts as a submitted login with no clean result.
"""

from __future__ import annotations

from datetime import date
import os
from typing import Callable, Mapping, MutableMapping

from .config import Config
from .errors import CODES, CourierError
from .files import KINDS, FileInvalid, alert_due, previous_month, statement_filename, validate_statement
from .guard import ReadOnlyGuard
from .portal import Credentials, PlaywrightPortal
from .store import RunLock, StatementStore, sha256_hex

USERNAME_VARIABLE = "COURIER_PORTAL_USERNAME"
PASSWORD_VARIABLE = "COURIER_PORTAL_PASSWORD"

PortalFactory = Callable[[Config, ReadOnlyGuard, Credentials, bool], object]
# Log in once and stop on the page after the login, recording every request as
# a shape; used to find the login request of a portal before it is pinned.
CAPTURE_COMMAND = "capture-shapes"


def take_credentials(environ: MutableMapping[str, str]) -> Credentials | None:
    """Read the login from the environment and remove it there at once, so the
    browser and its driver processes never inherit it. None when not set."""

    username = environ.pop(USERNAME_VARIABLE, "") or ""
    password = environ.pop(PASSWORD_VARIABLE, "") or ""
    if not username.strip() or not password:
        return None
    return Credentials(username.strip(), password)


class StatementRun:
    def __init__(
        self,
        config: Config,
        *,
        today: date,
        environ: MutableMapping[str, str] | None = None,
        portal_factory: PortalFactory = PlaywrightPortal,
        headed: bool = False,
        shapes: bool = False,
    ) -> None:
        self._config = config
        self._shapes = shapes
        self._today = today
        self._environ = os.environ if environ is None else environ
        self._portal_factory = portal_factory
        self._headed = headed
        self._guard = config.build_guard()
        self._credentials = take_credentials(self._environ)
        self._login_attempt: int | None = None

    def execute(self, command: str, month: str | None = None) -> dict[str, object]:
        result: dict[str, object] = {"command": command}
        if command == CAPTURE_COMMAND:
            self._guard = self._config.build_guard(capture_login=True)
        if command == "download":
            result["month"] = month or previous_month(self._today)
        try:
            with RunLock(self._config.state_dir):
                store = StatementStore(self._config.state_dir, self._config.staging_dir)
                try:
                    code = self._locked(store, command, result)
                except CourierError as error:
                    code = error.code
                    if error.drift is not None:  # LL_LAYOUT_DRIFT from the portal: key + counts only
                        result["drift"] = error.drift
                    if code == "LL_NOT_YET_AVAILABLE":
                        result["alert_due"] = alert_due(self._today)
                except Exception as exc:
                    # Fail closed with a coded result; the type name only, never its text.
                    code = "LL_UNEXPECTED_ERROR"
                    result["detail"] = type(exc).__name__
                if self._login_attempt is not None:
                    store.finish_login(self._login_attempt, code)
                else:
                    store.record_attempt(self._today, command, result.get("month"), code)
        except CourierError as error:
            # Lock busy or state unusable: nothing else was touched.
            code = error.code
        result["code"] = code
        result["message"] = CODES[code][1]
        result["exit_status"] = CODES[code][0]
        result["guard"] = self._guard.summary()
        if self._shapes or command == CAPTURE_COMMAND:
            result["shapes"] = self._guard.shape_log()
        return result

    def _locked(self, store: StatementStore, command: str, result: dict[str, object]) -> str:
        month = result.get("month")
        if command != CAPTURE_COMMAND and not self._config.has_login_write:
            raise CourierError("LL_CONFIG_INVALID", "guard.writes needs the login entry")
        if command == "download":
            filed = store.filed(month)
            if all(kind in filed for kind in KINDS):
                result["files"] = [dict(kind=k, status="already_filed", **filed[k]) for k in KINDS]
                return "LL_ALREADY_FILED"
        stopped = store.login_stopped_today(self._today)
        if stopped:
            result["detail"] = "login stopped earlier today"
            raise CourierError(stopped, "login stopped earlier today")
        if self._credentials is None:
            raise CourierError("LL_CREDENTIALS_MISSING")

        with self._portal_factory(self._config, self._guard, self._credentials, self._headed) as portal:
            def before_submit() -> None:
                self._login_attempt = store.begin_login(self._today, command, month)

            portal.before_submit = before_submit
            try:
                portal.login()
            finally:
                # After a submit: how the login was decided (a fixed reason, the
                # answer's status and masked result fields, marker counts).
                report = getattr(portal, "login_report", None)
                if report is not None:
                    result["login"] = report
            if command == CAPTURE_COMMAND:
                portal.wait_for_landing()
                return "LL_OK"
            months = portal.list_statements()
            if command == "list":
                filed_months = store.filed_months()
                result["months"] = [{"month": m, "filed": sorted(filed_months.get(m, []))} for m in months]
                return "LL_OK"
            if month not in months:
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

        # Last check before anything is filed: no refusal may have happened at all.
        if self._guard.violations:
            raise CourierError("LL_GUARD_BLOCKED", self._guard.violations[0].reason)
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


def run_command(
    config: Config,
    command: str,
    *,
    today: date,
    month: str | None = None,
    environ: MutableMapping[str, str] | None = None,
    portal_factory: PortalFactory = PlaywrightPortal,
    headed: bool = False,
    shapes: bool = False,
) -> Mapping[str, object]:
    return StatementRun(config, today=today, environ=environ, portal_factory=portal_factory,
                        headed=headed, shapes=shapes).execute(command, month)
