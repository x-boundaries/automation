"""#155: the member sync run with an errors-only alert (owner, 6 Dec 2026).

The scheduled task ``\\XB\\XB-MemberSync`` runs this file in place of ``xb_member_sync.py``,
with the same arguments (``run --config <live config> --direction both``). It:

1. runs ``xb_member_sync.py run`` (the sibling file, unchanged) as a child process with the same
   interpreter, arguments and environment, and passes its output through unchanged;
2. stops that child after RUN_TIMEOUT_SECONDS, before the task's own 10-minute limit, so a long
   run ends the same way the task limit ended it before (an open write stays UNCERTAIN and holds
   its customer; nothing is re-sent), and the run is reported;
3. after a completed run only, runs ``xb_member_sync.py digest --hours 1`` (read-only: no lock,
   no login, no write) for runs that did not finish and open uncertain writes;
4. when something needs fixing, POSTs one closed, codes-only ``xb.member_sync.error_alert.v1``
   event to the n8n workflow ``Member Sync - Error Alert``, which emails it through the shared
   ``XB Ops Alert Email`` sub-workflow (system MEMBER-SYNC). Each problem is sent at most once
   per Singapore day (``member_sync_error_alert_state.json`` in its own output folder);
5. #268 row 23 (owner INT-AUT268-008, 22 Dec 2026): after a completed run, when the task's time
   allows, reads the open missed matches (``xb_member_sync.py missed-matches``, read-only) and
   POSTs one closed ``xb.member_sync.missed_match.v1`` event to the same webhook for the cases
   not sent before (once, on the day each is found), and on Mondays one reminder of every open
   case (``member_sync_missed_match_state.json`` in the same output folder). No open case, no
   email. A missed match is a sign-up and an AutoCount member with the same phone MemberNo that
   the sync did not link: the owner replies LINK (``link-pair``) or NOT SAME
   (``dismiss-missed-match``). The list also takes the questions of the matching rule (#268 row 82,
   ``xb_member_match.py``): an online customer and a member that may be one person; and a sign-up
   that got no member because its mobile is on somebody else's (row 83). The sync writes both only with its setting ``match_rule_enabled`` on;
   A run refused because a live import sitting holds the sync on purpose (#268 row 55,
   ``xb_member_import_sitting.py``) sends nothing;
6. exits with the sync's own exit code (1 when the run had to be stopped), so the task's last
   result means what it meant before.

Errors only: a clean run, and a run whose only alerts are staff matters (the closed list
STAFF_ALERTS and STAFF_ALERT_PREFIXES below, for example ``waiting_for_staff`` or
``no_phone_sign_up_needs_staff``), sends nothing. Default-deny: every other alert code, including
one added to the sync later, is emailed as ``alert_unexpected`` with its code. Emailed (closed
list, in email order): ALERT_CODES below.

The alert can never stop or change the sync: the sync runs first, whatever the alert settings
say; a missing or refused settings file, a folder that cannot be written, a missing secret or a
failed POST only change the one status line this file writes to stderr. The settings file is
``member_sync_error_alert.json`` in the same folder as the sync config (no new key in the sync
config, which every member tool reads). The event carries closed codes, two counts, the run's
exit code and the time only: never a name, phone, email, MemberNo, customer reference or path.

Standard library only. The POST and the Credential Manager reader are the daily summary's
(``xb_member_sync_daily_summary.py``), imported only after the sync has run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

HERE = Path(__file__).resolve().parent
SYNC_SCRIPT = HERE / "xb_member_sync.py"
DIRECTIONS = ("both", "shopify_to_ac2", "ac2_to_shopify")

SETTINGS_NAME = "member_sync_error_alert.json"
SETTINGS_SCHEMA = "xb.member_sync.error_alert.settings.v1"
STATE_NAME = "member_sync_error_alert_state.json"
STATE_SCHEMA = "xb.member_sync.error_alert.state.v1"
EVENT_SCHEMA = "xb.member_sync.error_alert.v1"
EVENT_NAME = "member_sync_error_alert"
USER_AGENT = "xb-member-sync-error-alert/1"
SGT = timezone(timedelta(hours=8))

# The task stops a run at 10 minutes (PT10M). The child is stopped first, and the digest and the
# POST still fit before the task limit: 520 + 30 + 20 = 570 seconds.
RUN_TIMEOUT_SECONDS = 520
DIGEST_TIMEOUT_SECONDS = 30
SEND_TIMEOUT_MAX = 20
DIGEST_HOURS = 1
# #268 row 23: the missed-match read and its POST run only when they still fit inside the task
# limit, with a margin; a run too long for them leaves the cases for the next run (15 minutes on).
# #325 row 6: the margin ends this path at 570 seconds too, 15 before the did-it-run wrapper
# (xb_task_run_status.py) stops this file, so that stop never cuts off an email.
TASK_LIMIT_SECONDS = 600
TASK_MARGIN_SECONDS = 30
MISSED_TIMEOUT_SECONDS = 15
EXIT_STOPPED = 1  # the run was stopped by RUN_TIMEOUT_SECONDS (the task's own "operator must look")

# Emailed problems, in email order. Owner, 6 Dec 2026: errors to fix only, codes only, at most
# once per problem per Singapore day (a refusal per refusal code, an unexpected alert per alert code).
ALERT_CODES = (
    "sync_refused",               # exit 2: the sync refused (AutoCount login or read, credential, config, ledger ...)
    "sync_timed_out",             # stopped after RUN_TIMEOUT_SECONDS
    "sync_crashed",               # exit code other than 0, 2 or 3 (an unexpected error)
    "sync_no_answer",             # exit 0 or 3 without its result line
    "runs_unfinished",            # the digest: runs of the last hour that did not finish
    "uncertain_writes",           # the digest: open UNCERTAIN writes (each holds its customer)
    "possible_duplicate_member",  # the alert, any count
    "member_type_unknown",        # the alert: every create is refused until fixed
    "shopify_write",              # a Shopify create while creates are off, or an uncertain one
    "alert_unexpected",           # any run alert that is not a staff matter (default-deny), with its code
    "digest_failed",              # the digest after a completed run refused or did not answer
    "missed_matches_failed",      # #268 row 23: the missed-match list after a completed run refused, did not answer or held a case that does not fit
)
# Run alerts emailed under their own code (above).
OWN_CODE_ALERTS = ("possible_duplicate_member", "member_type_unknown")
# Staff matters, never emailed (closed list; Controller, 7 Dec 2026: default-deny). The daily summary's
# EXPECTED_ALERTS plus the staff-level alerts the owner's errors-only rule leaves to staff (G0 F8).
STAFF_ALERTS = (
    "waiting_for_staff", "created_after_wait", "no_phone_sign_up_needs_staff", "max_writes_per_run_reached",
    "shopify_pending_backlog", "ac2_pending_would_create_backlog", "customer_held_by_open_write", "create_rate_capped",
)
STAFF_ALERT_PREFIXES = ("memberno_",)
# #268 row 23: run alerts whose pair the sync keeps as a missed-match case, emailed by the
# missed-match route below (the ``memberno_`` ones above are kept there too).
MISSED_MATCH_ALERTS = ("created_time_missing",)
UNEXPECTED_MAX = 5  # codes per email; the rest go out at the next run (they are not marked sent)
SHOPIFY_CREATED = "shopify_customer_created"
SHOPIFY_UNCERTAIN = "shopify_create_uncertain"
COMPLETED = ("completed", "completed_with_alerts")
UNREADABLE_REFUSAL = "unreadable_refusal"
UNREADABLE_ALERT = "unreadable_alert"
# The sync's own code rule (xb_directlocal.CODE_RE), e.g. bridge_read_failed:autocount_login_rejected.
CODE_RE = re.compile(r"^[a-z0-9_:.-]{1,80}$")
URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/webhook/[A-Za-z0-9_/-]{1,200}$")
HEADER_RE = re.compile(r"^X-[A-Za-z0-9-]{1,60}$")  # X- only: never a reserved name
CREDENTIAL_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,127}$")
EVENT_KEYS = ("schema", "event", "run_day_local", "run_time_local", "codes", "refusal_code", "exit_code",
              "runs_unfinished", "uncertain_writes", "unexpected_alerts")
COUNT_MAX = 10 ** 6
EXIT_CODE_MIN, EXIT_CODE_MAX = -(2 ** 31), 2 ** 32 - 1

# The one status line on stderr (closed values).
ALERT_STATUSES = ("none", "already_sent_today", "sent", "send_failed", "secret_unavailable", "disabled",
                  "settings_missing", "settings_refused", "output_dir_invalid", "state_write_failed", "internal_error")


class AlertError(Exception):
    """A refusal of the alert settings with a fixed code (never a path, value or secret)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise AlertError(code)


# --------------------------------------------------------------------------------------------
# Settings (the sibling file of the sync config)
# --------------------------------------------------------------------------------------------

def settings_path(sync_config: str | Path) -> Path:
    return Path(sync_config).with_name(SETTINGS_NAME)


def parse_settings(value: Any) -> dict[str, Any]:
    """Structural check only: no file, network or process is touched."""

    _require(isinstance(value, dict) and set(value) == {"schema", "output_dir", "send"}, "settings_keys_invalid")
    _require(value["schema"] == SETTINGS_SCHEMA, "settings_schema_invalid")
    out = value["output_dir"]
    _require(isinstance(out, str) and out == out.strip() and out != "" and ".." not in Path(out).parts
             and Path(out).is_absolute(), "settings_output_dir_invalid")
    send = value["send"]
    _require(isinstance(send, dict) and set(send) == {"enabled", "webhook_url", "auth_header_name", "secret_credential_target",
                                                       "timeout_seconds"}, "settings_send_keys_invalid")
    _require(isinstance(send["enabled"], bool), "settings_send_enabled_invalid")
    _require(isinstance(send["webhook_url"], str) and URL_RE.fullmatch(send["webhook_url"]) is not None, "settings_send_url_invalid")
    _require(not send["enabled"] or "REPLACE_WITH_" not in send["webhook_url"], "settings_send_url_placeholder")
    _require(isinstance(send["auth_header_name"], str) and HEADER_RE.fullmatch(send["auth_header_name"]) is not None,
             "settings_send_header_invalid")
    _require(isinstance(send["secret_credential_target"], str)
             and CREDENTIAL_TARGET_RE.fullmatch(send["secret_credential_target"]) is not None, "settings_send_target_invalid")
    timeout = send["timeout_seconds"]
    _require(isinstance(timeout, int) and not isinstance(timeout, bool) and 5 <= timeout <= SEND_TIMEOUT_MAX,
             "settings_send_timeout_invalid")
    return {"output_dir": out, "send": dict(send)}


def load_settings(sync_config: str | Path) -> dict[str, Any]:
    path = settings_path(sync_config)
    if not path.is_file():
        raise AlertError("settings_missing")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise AlertError("settings_unreadable") from None
    return parse_settings(raw)


def sync_state_root(sync_config: str | Path) -> Path | None:
    """The sync config's ``state_root`` (read only), or None when it cannot be read."""

    try:
        root = json.loads(Path(sync_config).read_bytes().decode("utf-8"))["state_root"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    if not isinstance(root, str) or root == "":
        return None
    try:
        return Path(root).resolve()
    except (OSError, ValueError):
        return None


def check_output_dir(settings: Mapping[str, Any], sync_config: str | Path) -> Path:
    """The state folder must exist and must not be inside the sync's private state root."""

    out = Path(settings["output_dir"])
    _require(out.is_dir(), "output_dir_invalid")
    resolved = out.resolve()
    root = sync_state_root(sync_config)
    _require(root is None or not (resolved == root or root in resolved.parents), "output_dir_invalid")
    return resolved


# --------------------------------------------------------------------------------------------
# The sync child and the judgement
# --------------------------------------------------------------------------------------------

def run_child(argv: list[str], timeout: int) -> tuple[int | None, str, str]:
    """One child, no shell. Returns (exit code or None when stopped at the timeout, stdout, stderr).
    On a timeout the child is stopped (TerminateProcess on Windows, as the task limit did)."""

    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, shell=False, check=False)
    except subprocess.TimeoutExpired as exc:
        return None, _text(exc.stdout), _text(exc.stderr)
    return done.returncode, done.stdout or "", done.stderr or ""


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value or ""


def last_json(text: str) -> Any:
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                return None
    return None


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= COUNT_MAX else 0


def is_staff_or_own(alert: Any) -> bool:
    """A staff matter (never emailed) or an alert emailed under its own code."""

    return isinstance(alert, str) and (alert in STAFF_ALERTS or alert in OWN_CODE_ALERTS or alert in MISSED_MATCH_ALERTS
                                       or alert.startswith(STAFF_ALERT_PREFIXES))


def unexpected_code(alert: Any) -> str:
    return alert if isinstance(alert, str) and CODE_RE.fullmatch(alert) else UNREADABLE_ALERT


def judge_run(exit_code: int | None, answer: Any) -> dict[str, Any]:
    """The problems a run shows by itself: {code: detail}. Empty for a clean run, and for a run
    whose only alerts are staff matters."""

    if exit_code is None:
        return {"sync_timed_out": None}
    if exit_code == 2:
        refusal = answer.get("code") if isinstance(answer, dict) and answer.get("status") == "refused" else None
        return {"sync_refused": refusal if isinstance(refusal, str) and CODE_RE.fullmatch(refusal) else UNREADABLE_REFUSAL}
    if exit_code not in (0, 3):
        return {"sync_crashed": exit_code if EXIT_CODE_MIN <= exit_code <= EXIT_CODE_MAX else -1}
    if not isinstance(answer, dict) or answer.get("status") not in COMPLETED:
        return {"sync_no_answer": None}
    found: dict[str, Any] = {}
    alerts = answer.get("alerts") if isinstance(answer.get("alerts"), list) else []
    for code in OWN_CODE_ALERTS:
        if code in alerts:
            found[code] = None
    unexpected = sorted({unexpected_code(a) for a in alerts if not is_staff_or_own(a)})
    if unexpected:
        found["alert_unexpected"] = unexpected
    counts = answer.get("counts") if isinstance(answer.get("counts"), dict) else {}
    created, uncertain = _count(counts.get(SHOPIFY_CREATED)), _count(counts.get(SHOPIFY_UNCERTAIN))
    if uncertain > 0 or (created > 0 and answer.get("shopify_create_enabled") is not True):
        found["shopify_write"] = None
    return found


def held_by_import(problems: Mapping[str, Any], sync_config: str | Path) -> bool:
    """#268 row 55: the run was refused only because a live import sitting holds the sync on purpose.
    Default-deny: any other refusal, a sitting that is not alive or anything unreadable is a problem
    as before. The sitting ends by itself (its own time limit), so this cannot hide a stuck lock."""

    try:
        import xb_member_import_sitting as sitting

        root = sync_state_root(sync_config)
        return dict(problems) == {"sync_refused": sitting.LOCK_BUSY} and root is not None and sitting.sitting_status(root)["holding"]
    except Exception:  # noqa: BLE001 - when in doubt, the email goes out
        return False


def judge_digest(digest: Any) -> dict[str, Any]:
    """The digest of the last hour, read after a completed run: {code: count}."""

    if not isinstance(digest, dict) or digest.get("status") != "ok":
        return {"digest_failed": None}
    found: dict[str, Any] = {}
    runs = digest.get("runs") if isinstance(digest.get("runs"), dict) else {}
    open_ = digest.get("open") if isinstance(digest.get("open"), dict) else {}
    if _count(runs.get("unfinished")) > 0:
        found["runs_unfinished"] = _count(runs.get("unfinished"))
    if _count(open_.get("uncertain_writes")) > 0:
        found["uncertain_writes"] = _count(open_.get("uncertain_writes"))
    return found


def dedupe_keys(code: str, detail: Any) -> list[str]:
    """Once per day per key: a refusal counts per refusal code, an unexpected alert per alert code."""

    if code == "sync_refused":
        return ["sync_refused:" + detail]
    if code == "alert_unexpected":
        return ["alert_unexpected:" + alert for alert in detail]
    return [code]


def not_yet_sent(problems: Mapping[str, Any], sent: list[str]) -> dict[str, Any]:
    """The problems (and unexpected alert codes, at most UNEXPECTED_MAX) not sent yet today."""

    new: dict[str, Any] = {}
    for code, detail in problems.items():
        if code == "alert_unexpected":
            fresh = [alert for alert in detail if "alert_unexpected:" + alert not in sent][:UNEXPECTED_MAX]
            if fresh:
                new[code] = fresh
        elif dedupe_keys(code, detail)[0] not in sent:
            new[code] = detail
    return new


# --------------------------------------------------------------------------------------------
# The event
# --------------------------------------------------------------------------------------------

def build_event(problems: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    local = now.astimezone(SGT)
    codes = [code for code in ALERT_CODES if code in problems]
    event = {
        "schema": EVENT_SCHEMA, "event": EVENT_NAME,
        "run_day_local": local.strftime("%Y-%m-%d"), "run_time_local": local.strftime("%H:%M"),
        "codes": codes,
        "refusal_code": problems.get("sync_refused"),
        "exit_code": problems.get("sync_crashed"),
        "runs_unfinished": problems.get("runs_unfinished"),
        "uncertain_writes": problems.get("uncertain_writes"),
        "unexpected_alerts": problems.get("alert_unexpected"),
    }
    check_event(event)
    return event


def check_event(event: Mapping[str, Any]) -> None:
    """The same closed contract the n8n workflow checks, before anything is sent."""

    _require(list(event) == list(EVENT_KEYS), "event_keys_invalid")
    _require(event["schema"] == EVENT_SCHEMA and event["event"] == EVENT_NAME, "event_schema_invalid")
    _require(isinstance(event["run_day_local"], str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", event["run_day_local"]) is not None,
             "event_day_invalid")
    _require(isinstance(event["run_time_local"], str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", event["run_time_local"]) is not None,
             "event_time_invalid")
    codes = event["codes"]
    _require(isinstance(codes, list) and 1 <= len(codes) and codes == [c for c in ALERT_CODES if c in codes], "event_codes_invalid")
    refusal = event["refusal_code"]
    _require((refusal is not None) == ("sync_refused" in codes), "event_refusal_invalid")
    _require(refusal is None or (isinstance(refusal, str) and CODE_RE.fullmatch(refusal) is not None), "event_refusal_invalid")
    exit_code = event["exit_code"]
    _require((exit_code is not None) == ("sync_crashed" in codes), "event_exit_code_invalid")
    _require(exit_code is None or (isinstance(exit_code, int) and not isinstance(exit_code, bool)
                                   and EXIT_CODE_MIN <= exit_code <= EXIT_CODE_MAX), "event_exit_code_invalid")
    for key in ("runs_unfinished", "uncertain_writes"):
        number = event[key]
        _require((number is not None) == (key in codes), "event_%s_invalid" % key)
        _require(number is None or (isinstance(number, int) and not isinstance(number, bool) and 1 <= number <= COUNT_MAX),
                 "event_%s_invalid" % key)
    unexpected = event["unexpected_alerts"]
    _require((unexpected is not None) == ("alert_unexpected" in codes), "event_unexpected_alerts_invalid")
    _require(unexpected is None or (isinstance(unexpected, list) and 1 <= len(unexpected) <= UNEXPECTED_MAX
                                    and all(isinstance(a, str) and CODE_RE.fullmatch(a) is not None for a in unexpected)
                                    and unexpected == sorted(set(unexpected))), "event_unexpected_alerts_invalid")


# --------------------------------------------------------------------------------------------
# Once per day (the state file in the output folder)
# --------------------------------------------------------------------------------------------

def read_sent(out_dir: Path, day: str) -> list[str]:
    try:
        state = json.loads((out_dir / STATE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(state, dict) or state.get("schema") != STATE_SCHEMA or state.get("day") != day:
        return []
    sent = state.get("sent")
    return [key for key in sent if isinstance(key, str)] if isinstance(sent, list) else []


def write_state(out_dir: Path, day: str, sent: list[str], last: Mapping[str, Any]) -> None:
    """Temp file then replace, inside the output folder only (a local VM folder)."""

    target = out_dir / STATE_NAME
    temp = target.with_name(target.name + ".tmp")
    state = {"schema": STATE_SCHEMA, "day": day, "sent": sorted(set(sent)), "last": dict(last)}
    try:
        temp.unlink(missing_ok=True)
        with open(temp, "x", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
        os.replace(temp, target)
    except OSError:
        raise AlertError("state_write_failed") from None


# --------------------------------------------------------------------------------------------
# #268 row 23: missed matches (owner INT-AUT268-008, 22 Dec 2026)
# --------------------------------------------------------------------------------------------

MISSED_STATE_NAME = "member_sync_missed_match_state.json"
MISSED_STATE_SCHEMA = "xb.member_sync.missed_match.state.v1"
MISSED_EVENT_SCHEMA = "xb.member_sync.missed_match.v1"
MISSED_EVENT_NAME = "member_sync_missed_match"
MISSED_EVENT_KEYS = ("schema", "event", "kind", "run_day_local", "run_time_local", "open_count", "more", "cases")
MISSED_KINDS = ("new", "monday")
# One case as ``xb_member_sync.py missed-matches`` prints it, and as the event carries it.
MISSED_CASE_KEYS = ("case_ref", "member_ref", "customer_masked", "member_no_masked", "code", "signed_up_day",
                    "member_created_day", "names_match", "found_day")
NEAR_NUMBER_CODE = "memberno_one_slip_away"
# #268 row 82: the questions of the matching rule (xb_member_match.QUESTION_CODES; a test keeps the lists
# equal). Accepted here and in the n8n workflow before anything writes one.
MATCH_CODES = ("match_other_mobile", "match_near_mobile_other_name", "match_name_unsure", "match_same_mobile_other_name",
               "match_same_mobile_other_email", "match_near_mobile", "match_other_birthday", "match_email_unclear",
               "match_second_candidate", "match_record_not_active", "match_record_ours", "match_linked_record_gone")
# #268 row 83: about one person, not a pair: a sign-up that got no member (the owner replies DONE).
NO_MEMBER_CODE = "sign_up_without_member"
# #268 row 151: a linked member that is gone from AutoCount. Named in one email, never again on a Monday.
GONE_MEMBER_CODE = "linked_member_deleted"
MISSED_CODES = ("memberno_exists_outside_window", "created_time_missing", "memberno_conflict", NEAR_NUMBER_CODE, *MATCH_CODES, NO_MEMBER_CODE, GONE_MEMBER_CODE)
MISSED_CASES_MAX = 10  # cases per email; the rest are counted (``more``) and go out at the next run
MISSED_ANNOUNCED_MAX = 5000
REF_RE = {"case_ref": re.compile(r"^c-[0-9a-f]{20}$"), "member_ref": re.compile(r"^m-[0-9a-f]{20}$")}
MASKED_RE = {"customer_masked": re.compile(r"^\*{3,}[0-9]{3}$"), "member_no_masked": re.compile(r"^\*{3,17}(?:[0-9A-Za-z]{3})?$")}
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MISSED_STATUSES = ("none", "sent", "send_failed", "secret_unavailable", "disabled", "settings_missing", "settings_refused",
                   "output_dir_invalid", "state_write_failed", "internal_error", "skipped_not_completed", "skipped_no_time")


def check_case(case: Any) -> bool:
    """The closed case shape: keyed refs, masked numbers, days, a yes or no. Never a name, phone,
    email, customer GID or full MemberNo."""

    if not isinstance(case, dict) or list(case) != list(MISSED_CASE_KEYS):
        return False
    return (all(isinstance(case[k], str) and REF_RE[k].fullmatch(case[k]) for k in REF_RE)
            and all(isinstance(case[k], str) and MASKED_RE[k].fullmatch(case[k]) for k in MASKED_RE)
            and case["code"] in MISSED_CODES and isinstance(case["names_match"], bool)
            and isinstance(case["found_day"], str) and DAY_RE.fullmatch(case["found_day"]) is not None
            and all(case[k] is None or (isinstance(case[k], str) and DAY_RE.fullmatch(case[k]) is not None)
                    for k in ("signed_up_day", "member_created_day")))


def judge_missed_matches(answer: Any) -> dict[str, Any] | None:
    """The open cases from ``missed-matches`` ({"open_count", "cases", "refused"}), or None when the
    list did not answer or does not fit the closed shape. A case that does not fit is left out and
    counted (``refused``), so it never holds back the others. Either way ``missed_matches_failed``
    is emailed."""

    if not isinstance(answer, dict) or answer.get("status") != "ok" or not isinstance(answer.get("open"), list):
        return None
    cases = [{key: case[key] for key in MISSED_CASE_KEYS} for case in answer["open"] if isinstance(case, dict) and set(case) == set(MISSED_CASE_KEYS)]
    cases = [case for case in cases if check_case(case)]
    count = answer.get("open_count")
    if not isinstance(count, int) or isinstance(count, bool) or not len(answer["open"]) <= count <= COUNT_MAX:
        return None
    if len({case["case_ref"] for case in cases}) != len(cases):
        return None
    return {"open_count": count, "cases": cases, "refused": len(answer["open"]) - len(cases)}


def build_missed_event(kind: str, cases: list[dict[str, Any]], *, more: int, open_count: int, now: datetime) -> dict[str, Any]:
    local = now.astimezone(SGT)
    event = {"schema": MISSED_EVENT_SCHEMA, "event": MISSED_EVENT_NAME, "kind": kind,
             "run_day_local": local.strftime("%Y-%m-%d"), "run_time_local": local.strftime("%H:%M"),
             "open_count": open_count, "more": more, "cases": [dict(case) for case in cases]}
    check_missed_event(event)
    return event


def check_missed_event(event: Mapping[str, Any]) -> None:
    """The same closed contract the n8n workflow checks, before anything is sent."""

    _require(list(event) == list(MISSED_EVENT_KEYS), "missed_event_keys_invalid")
    _require(event["schema"] == MISSED_EVENT_SCHEMA and event["event"] == MISSED_EVENT_NAME, "missed_event_schema_invalid")
    _require(event["kind"] in MISSED_KINDS, "missed_event_kind_invalid")
    _require(isinstance(event["run_day_local"], str) and DAY_RE.fullmatch(event["run_day_local"]) is not None, "missed_event_day_invalid")
    _require(isinstance(event["run_time_local"], str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", event["run_time_local"]) is not None,
             "missed_event_time_invalid")
    cases = event["cases"]
    _require(isinstance(cases, list) and 1 <= len(cases) <= MISSED_CASES_MAX and all(check_case(c) for c in cases)
             and len({c["case_ref"] for c in cases}) == len(cases), "missed_event_cases_invalid")
    for key in ("open_count", "more"):
        _require(isinstance(event[key], int) and not isinstance(event[key], bool) and 0 <= event[key] <= COUNT_MAX,
                 "missed_event_%s_invalid" % key)
    _require(len(cases) + event["more"] <= event["open_count"], "missed_event_more_invalid")


def read_missed_state(out_dir: Path) -> dict[str, Any]:
    try:
        state = json.loads((out_dir / MISSED_STATE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = None
    if not isinstance(state, dict) or state.get("schema") != MISSED_STATE_SCHEMA:
        return {"announced": [], "monday": None, "unanswered": None}
    announced = state.get("announced")
    monday = state.get("monday")
    unanswered = state.get("unanswered")
    if not (isinstance(unanswered, dict) and isinstance(unanswered.get("email"), str) and isinstance(unanswered.get("cases"), list)):
        unanswered = None
    return {"announced": [r for r in announced if isinstance(r, str)] if isinstance(announced, list) else [],
            "monday": monday if isinstance(monday, str) and DAY_RE.fullmatch(monday) else None, "unanswered": unanswered}


def write_missed_state(out_dir: Path, announced: list[str], monday: str | None, last: Mapping[str, Any],
                       unanswered: Mapping[str, Any] | None = None) -> None:
    """Temp file then replace, inside the output folder only (as the error alert's state).
    ``unanswered``: the last email that got no 200 (which email, its case refs)."""

    target = out_dir / MISSED_STATE_NAME
    temp = target.with_name(target.name + ".tmp")
    state = {"schema": MISSED_STATE_SCHEMA, "announced": sorted(set(announced))[-MISSED_ANNOUNCED_MAX:], "monday": monday,
             "last": dict(last), "unanswered": dict(unanswered) if unanswered else None}
    try:
        temp.unlink(missing_ok=True)
        with open(temp, "x", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
        os.replace(temp, target)
    except OSError:
        raise AlertError("state_write_failed") from None


def post_event(send: Mapping[str, Any], event: Mapping[str, Any], cred_reader: Callable[[str], str] | None,
               poster: Callable[[str, Mapping[str, str], bytes, int], int] | None) -> tuple[str, int | None]:
    """One POST of a checked event: ("sent", 200) only on n8n's "sent" answer."""

    if cred_reader is None or poster is None:
        import xb_member_sync_daily_summary as summary  # the summary's reviewed POST and secret reader

        cred_reader = cred_reader or summary.read_credential_secret
        poster = poster or summary.post_event
    try:
        secret = cred_reader(send["secret_credential_target"])
    except Exception:  # noqa: BLE001 - any credential failure is the same closed outcome
        return "secret_unavailable", None
    body = json.dumps(event, separators=(",", ":"), sort_keys=True).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT, send["auth_header_name"]: secret}
    try:
        status = poster(send["webhook_url"], headers, body, send["timeout_seconds"])
    except Exception:  # noqa: BLE001 - network, TLS or timeout: no answer from n8n
        status = None
    finally:
        secret = ""
        headers.clear()
    http_status = status if isinstance(status, int) and not isinstance(status, bool) else None
    return ("sent" if http_status == 200 else "send_failed"), http_status


def missed_after_run(open_cases: Mapping[str, Any], sync_config: str, *, now: datetime,
                     cred_reader: Callable[[str], str] | None = None,
                     poster: Callable[[str, Mapping[str, str], bytes, int], int] | None = None) -> tuple[str, int | None]:
    """(status, HTTP status). Never raises. New cases go out once, on the day each is found (the
    right number that takes a near number's place is a new case); on a Monday one reminder lists
    every open case, once that day, but for a deleted member that was emailed before (row 151). A case leaves the state when it is no longer open (linked or
    dismissed). No open case, no email. #268 row 74: after a POST without a 200 the email may still
    have gone out, and the sender answers 200 to a repeat within 60 minutes without mailing it. So
    the retry carries the same cases only; a case found since goes in the next email."""

    out_dir: Path | None = None
    local = now.astimezone(SGT)
    day = local.strftime("%Y-%m-%d")
    cases = list(open_cases["cases"]) if isinstance(open_cases, Mapping) else []
    keys = {case["case_ref"] for case in cases}
    state: dict[str, Any] = {"announced": [], "monday": None, "unanswered": None}

    def finish(result: str, http_status: int | None = None, announced: list[str] | None = None,
               monday: str | None = None) -> tuple[str, int | None]:
        if out_dir is None:
            return result, http_status
        last = {"at": local.strftime("%Y-%m-%dT%H:%M"), "status": result, "http_status": http_status, "open_cases": len(cases)}
        try:
            write_missed_state(out_dir, [k for k in state["announced"] if k in keys] + (announced or []), monday or state["monday"], last,
                               state["unanswered"])
        except AlertError:
            return "state_write_failed", http_status
        return result, http_status

    try:
        if not cases:
            return "none", None
        try:
            settings = load_settings(sync_config)
        except AlertError as exc:
            return ("settings_missing" if exc.code == "settings_missing" else "settings_refused"), None
        try:
            out_dir = check_output_dir(settings, sync_config)
        except AlertError:
            return "output_dir_invalid", None
        state = read_missed_state(out_dir)
        new = [case for case in cases if case["case_ref"] not in state["announced"]]
        told = [case for case in cases if case["code"] == GONE_MEMBER_CODE and case not in new]
        due = [case for case in cases if case not in told]
        monday = local.weekday() == 0 and state["monday"] != day and any(case["code"] != GONE_MEMBER_CODE for case in due)
        if not new and not monday:
            return finish("none")
        if not settings["send"]["enabled"]:
            return finish("disabled")
        pool, email = (due, f"monday:{day}") if monday else (new, "new")
        before = state["unanswered"]["cases"] if state["unanswered"] and state["unanswered"]["email"] == email else []
        listed = [case for case in pool if case["case_ref"] in before] or pool[:MISSED_CASES_MAX]
        event = build_missed_event("monday" if monday else "new", listed, more=len(pool) - len(listed),
                                   open_count=max(len(cases), int(open_cases["open_count"])) - len(told), now=now)
        result, http_status = post_event(settings["send"], event, cred_reader, poster)
        refs = [case["case_ref"] for case in listed]
        if result == "sent":
            state["unanswered"] = None
            return finish("sent", http_status, refs, day if monday else None)
        if result == "send_failed":
            state["unanswered"] = {"email": email, "cases": refs}
        return finish(result, http_status)
    except Exception:  # noqa: BLE001 - a missed-match bug must never change the sync's result
        try:
            return finish("internal_error")
        except Exception:  # noqa: BLE001
            return "internal_error", None


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------

def alert_after_run(problems: Mapping[str, Any], sync_config: str, *, now: datetime,
                    cred_reader: Callable[[str], str] | None = None,
                    poster: Callable[[str, Mapping[str, str], bytes, int], int] | None = None) -> tuple[str, int | None]:
    """(alert status, HTTP status). Never raises. Once the output folder is known, every outcome is
    kept as ``last`` in the state file (time, status, HTTP status, codes), so a broken alert route
    leaves a trace on the VM; before that (settings missing or refused, folder invalid) only the
    status line on stderr says so."""

    out_dir: Path | None = None
    day = now.astimezone(SGT).strftime("%Y-%m-%d")
    sent: list[str] = []
    codes = [code for code in ALERT_CODES if code in problems]

    def finish(result: str, http_status: int | None = None, keys: list[str] | None = None) -> tuple[str, int | None]:
        if out_dir is None:
            return result, http_status
        last = {"at": now.astimezone(SGT).strftime("%Y-%m-%dT%H:%M"), "status": result, "http_status": http_status,
                "codes": codes}
        try:
            write_state(out_dir, day, sent + (keys or []), last)
        except AlertError:
            return "state_write_failed", http_status
        return result, http_status

    try:
        if not problems:
            return "none", None
        try:
            settings = load_settings(sync_config)
        except AlertError as exc:
            return ("settings_missing" if exc.code == "settings_missing" else "settings_refused"), None
        try:
            out_dir = check_output_dir(settings, sync_config)
        except AlertError:
            return "output_dir_invalid", None
        sent = read_sent(out_dir, day)
        new = not_yet_sent(problems, sent)
        if not new:
            return finish("already_sent_today")
        send = settings["send"]
        if not send["enabled"]:
            return finish("disabled")
        event = build_event(new, now)
        result, http_status = post_event(send, event, cred_reader, poster)
        if result == "sent":  # only n8n's "sent" answer marks the problems sent; 400, 500, 502 or none do not
            return finish("sent", http_status, [key for code, detail in new.items() for key in dedupe_keys(code, detail)])
        return finish(result, http_status)
    except Exception:  # noqa: BLE001 - an alert bug must never change the sync's result
        try:
            return finish("internal_error")
        except Exception:  # noqa: BLE001
            return "internal_error", None


def run(sync_config: str, direction: str, *, now: Callable[[], datetime] | None = None,
        runner: Callable[[list[str], int], tuple[int | None, str, str]] | None = None,
        cred_reader: Callable[[str], str] | None = None,
        poster: Callable[[str, Mapping[str, str], bytes, int], int] | None = None,
        stdout: Any = None, stderr: Any = None, clock: Callable[[], float] | None = None) -> int:
    runner = runner or run_child
    now = now or (lambda: datetime.now(timezone.utc))
    clock = clock or time.monotonic
    started = clock()
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    argv = [sys.executable, str(SYNC_SCRIPT), "run", "--config", sync_config, "--direction", direction]
    try:
        exit_code, out, err = runner(argv, RUN_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError, ValueError):
        exit_code, out, err = -1, "", ""  # the child could not start: reported as a crash
    stdout.write(out)
    stderr.write(err)
    problems = dict(judge_run(exit_code, last_json(out)))
    if held_by_import(problems, sync_config):
        problems = {}
        stderr.write(json.dumps({"member_sync_held": "import_sitting"}) + "\n")
    completed = exit_code in (0, 3) and "sync_no_answer" not in problems
    if completed:
        try:
            digest_code, digest_out, _ = runner([sys.executable, str(SYNC_SCRIPT), "digest", "--config", sync_config,
                                                 "--hours", str(DIGEST_HOURS)], DIGEST_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError, ValueError):
            digest_code, digest_out = None, ""
        problems.update(judge_digest(last_json(digest_out) if digest_code == 0 else None))
    cases: dict[str, Any] | None = None
    missed: tuple[str, int | None] = ("skipped_not_completed", None)
    if completed:
        # Room for this read, the error POST and the missed-match POST before the task limit?
        if clock() - started + MISSED_TIMEOUT_SECONDS + 2 * SEND_TIMEOUT_MAX <= TASK_LIMIT_SECONDS - TASK_MARGIN_SECONDS:
            try:
                missed_code, missed_out, _ = runner([sys.executable, str(SYNC_SCRIPT), "missed-matches", "--config", sync_config],
                                                    MISSED_TIMEOUT_SECONDS)
            except (OSError, subprocess.SubprocessError, ValueError):
                missed_code, missed_out = None, ""
            cases = judge_missed_matches(last_json(missed_out) if missed_code == 0 else None)
            if cases is None or cases["refused"]:
                problems["missed_matches_failed"] = None
        else:
            missed = ("skipped_no_time", None)
    status, http_status = alert_after_run(problems, sync_config, now=now(), cred_reader=cred_reader, poster=poster)
    if cases is not None:
        missed = missed_after_run(cases, sync_config, now=now(), cred_reader=cred_reader, poster=poster)
    stderr.write(json.dumps({"member_sync_missed_match": missed[0], "http_status": missed[1],
                             "open_cases": cases["open_count"] if cases is not None else None}, sort_keys=True, separators=(",", ":")) + "\n")
    line = {"member_sync_error_alert": status, "http_status": http_status, "codes": [c for c in ALERT_CODES if c in problems]}
    stderr.write(json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n")
    return EXIT_STOPPED if exit_code is None else exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="#155 member sync run with an errors-only alert")
    parser.add_argument("command", choices=("run", "check-settings"))
    parser.add_argument("--config", required=True, help="the live sync config (the alert settings sit next to it)")
    parser.add_argument("--direction", default="both", choices=DIRECTIONS)
    args = parser.parse_args(argv)
    if args.command == "check-settings":
        try:
            settings = load_settings(args.config)
            check_output_dir(settings, args.config)
        except AlertError as exc:
            sys.stdout.write(json.dumps({"status": "refused", "code": exc.code}, sort_keys=True) + "\n")
            return 2
        sys.stdout.write(json.dumps({"status": "ok", "send_enabled": settings["send"]["enabled"]}, sort_keys=True) + "\n")
        return 0
    return run(args.config, args.direction)


if __name__ == "__main__":
    raise SystemExit(main())
