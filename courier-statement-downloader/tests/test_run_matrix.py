"""StatementRun closure matrix: command x state x portal behaviour, with a scripted portal.

Each row states the code, the action, how many portals were opened, which
files were downloaded, what is filed afterwards and how many alert events were
sent. Invariants on every row: nothing filed unless the result is LL_OK, no
portal while latched, at most one alert event per latch (a resend only when
the first was not delivered), and a latch only from a session stop.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest

from courier_statement_downloader.config import parse_config
from courier_statement_downloader.errors import CourierError
from courier_statement_downloader.guard import Decision
from courier_statement_downloader.run import CATCH_UP_LIMIT, catch_up_months, due_action, run_command
from courier_statement_downloader.store import RunLock, StatementStore
from tests.fixtures.fake_files import fake_html, fake_pdf, fake_xlsx
from tests.fixtures.session_fakes import RecordingSender, private_acl, private_profile

TODAY = date(2026, 12, 6)
NAMES = {
    "summary": "2026-11 Courier statement.pdf",
    "breakdown": "2026-11 Courier statement breakdown.xlsx",
}
STOP = ("LL_SIGN_IN_NEEDED", "session_refused")


@dataclass
class Script:
    session_error: tuple[str, str] | None = None  # raised by open_session (code, detail)
    keep_alive_error: tuple[str, str] | None = None
    list_error: str | None = None
    months: tuple[str, ...] = ("2026-11", "2026-10")
    download_error: str | None = None
    crash_in_list: bool = False         # an unexpected (non-coded) error after a clean session check
    silent_violation: bool = False      # the guard records a refusal during a download that still completes
    silent_login_page: bool = False     # the guard records a sign-in page load the portal did not raise on
    files: dict[str, bytes] = field(default_factory=lambda: {"summary": fake_pdf(), "breakdown": fake_xlsx()})


class ScriptedPortal:
    opened = 0
    sessions = 0
    keep_alives = 0
    downloads: list[str] = []
    fetched: list[tuple[str, str]] = []   # (month, kind), in download order

    def __init__(self, script: Script) -> None:
        self.script = script

    @classmethod
    def reset(cls) -> None:
        cls.opened = cls.sessions = cls.keep_alives = 0
        cls.downloads = []
        cls.fetched = []

    def factory(self, config, guard):
        ScriptedPortal.opened += 1
        self.config = config
        self.guard = guard
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def open_session(self) -> dict:
        ScriptedPortal.sessions += 1
        if self.script.session_error:
            raise CourierError(*self.script.session_error)
        return {"match": True, "masked": self.config.masked_account}

    def keep_alive(self) -> None:
        ScriptedPortal.keep_alives += 1
        if self.script.keep_alive_error:
            raise CourierError(*self.script.keep_alive_error)

    def list_statements(self) -> list[str]:
        if self.script.crash_in_list:
            # Error text can carry a URL; it must never reach the result.
            raise KeyError("synthetic crash at https://portal.example.com/x?token=fake-123")
        if self.script.list_error:
            raise CourierError(self.script.list_error)
        return list(self.script.months)

    def download(self, month: str, kind: str):
        ScriptedPortal.downloads.append(kind)
        ScriptedPortal.fetched.append((month, kind))
        if self.script.download_error:
            raise CourierError(self.script.download_error)
        if self.script.silent_violation:
            self.guard.record(self.guard.decide("POST", "https://api.example.com/api/v3/submit", navigation=False))
        if self.script.silent_login_page:
            self.guard.record(self.guard.decide("GET", "https://portal.example.com/login", navigation=True))
        return self.script.files[kind], False


def config_for(root: Path, drive_dir: Path | None = None, **session):
    return parse_config({
        "schema": "courier-statement-config/v2",
        "portal": {"name": "Courier", "base_url": "https://portal.example.com",
                   "statements_path": "/settings/statements", "login_paths": ["/login"]},
        "guard": {"writes": [{"purpose": "refresh", "method": "POST", "host": "portal.example.com",
                              "path": "/index.php/", "operations": ["_m=refresh_token"]}],
                  "download_paths": ["/files/{id}"]},
        "session": {"profile_dir": str(root / "profile"), **session},
        "account": {"expected_sha256": "0" * 64, "masked": "***ltd",
                    "source": {"operation": "_m=get_corporate", "field": "data.corp_name"}},
        "alert": {"enabled": False},
        "selectors": {k: "#" + k for k in ("logged_in", "statement_row", "row_month",
                                            "summary_download", "breakdown_download")},
        "files": {"label": "Courier"},
        "paths": {"state_dir": str(root / "state"), "staging_dir": str(root / "staging"),
                  **({"drive_dir": str(drive_dir)} if drive_dir else {})},
    })


def signed_in_profile(root: Path, acl: dict | None = None):
    (root / "profile" / "Default").mkdir(parents=True, exist_ok=True)
    return private_profile(root / "profile", acl)


# name: (command, pre-filed kinds, pre-state, script, today, code, action, opened, downloads, filed after, events)
ROWS = {
    # the daily run: what it chooses
    "run download day, not filed": ("run", (), None, Script(), TODAY, "LL_OK", "download", 1,
                                    ["summary", "breakdown"], {"summary", "breakdown"}, 0),
    "run download day, half filed": ("run", ("summary",), None, Script(), TODAY, "LL_OK", "download", 1,
                                     ["breakdown"], {"summary", "breakdown"}, 0),
    "run download day, filed, never visited": ("run", ("summary", "breakdown"), None, Script(), TODAY, "LL_OK",
                                               "keep_alive", 1, [], {"summary", "breakdown"}, 0),
    "run download day, filed, visited today": ("run", ("summary", "breakdown"), "alive@0", Script(), TODAY,
                                               "LL_NOTHING_DUE", "none", 0, [], {"summary", "breakdown"}, 0),
    "run filed, visited yesterday": ("run", ("summary", "breakdown"), "alive@1", Script(), TODAY, "LL_OK",
                                     "keep_alive", 1, [], {"summary", "breakdown"}, 0),
    "run the 1st, not filed": ("run", (), None, Script(), date(2026, 12, 1), "LL_OK", "keep_alive", 1, [], set(), 0),
    "run the 1st, visited today": ("run", (), "alive@0", Script(), date(2026, 12, 1), "LL_NOTHING_DUE", "none", 0,
                                   [], set(), 0),
    "run the 2nd, not filed": ("run", (), "alive@0", Script(), date(2026, 12, 2), "LL_OK", "download", 1,
                               ["summary", "breakdown"], {"summary", "breakdown"}, 0),
    "run not yet listed": ("run", (), None, Script(months=("2026-10",)), TODAY, "LL_NOT_YET_AVAILABLE", "download",
                           1, [], set(), 0),
    "run not yet listed after the 12th": ("run", (), None, Script(months=("2026-10",)), date(2026, 12, 13),
                                          "LL_NOT_YET_AVAILABLE", "download", 1, [], set(), 0),
    # session stops: latch and one event
    "run keep-alive sign-in page": ("run", ("summary", "breakdown"), None,
                                    Script(keep_alive_error=("LL_SIGN_IN_NEEDED", "login_page")), TODAY,
                                    "LL_SIGN_IN_NEEDED", "keep_alive", 1, [], {"summary", "breakdown"}, 1),
    "run session refused": ("run", (), None, Script(session_error=STOP), TODAY, "LL_SIGN_IN_NEEDED", "download", 1,
                            [], set(), 1),
    "run human check": ("run", (), None, Script(session_error=("LL_SIGN_IN_NEEDED", "human_check")), TODAY,
                        "LL_SIGN_IN_NEEDED", "download", 1, [], set(), 1),
    "run renewal refused": ("run", (), None, Script(session_error=("LL_SIGN_IN_NEEDED", "refresh_refused")), TODAY,
                            "LL_SIGN_IN_NEEDED", "download", 1, [], set(), 1),
    "run signed out": ("run", (), None, Script(session_error=("LL_SIGN_IN_NEEDED", "no_session")), TODAY,
                       "LL_SIGN_IN_NEEDED", "download", 1, [], set(), 1),
    "run unexpected answer": ("run", (), None, Script(session_error=("LL_SIGN_IN_NEEDED", "unexpected_response")),
                              TODAY, "LL_SIGN_IN_NEEDED", "download", 1, [], set(), 1),
    "run wrong account": ("run", (), None, Script(session_error=("LL_WRONG_ACCOUNT", "")), TODAY, "LL_WRONG_ACCOUNT",
                          "download", 1, [], set(), 1),
    "download sign-in page seen but not raised": ("download", (), None, Script(silent_login_page=True), TODAY,
                                                  "LL_SIGN_IN_NEEDED", "download", 1, ["summary", "breakdown"],
                                                  set(), 1),
    # latched: no portal, no new event
    "run latched": ("run", (), "latched", Script(), TODAY, "LL_SIGN_IN_NEEDED", "latched", 0, [], set(), 0),
    "keep-alive latched": ("keep-alive", (), "latched", Script(), TODAY, "LL_SIGN_IN_NEEDED", "latched", 0, [],
                           set(), 0),
    "list latched": ("list", (), "latched", Script(), TODAY, "LL_SIGN_IN_NEEDED", "latched", 0, [], set(), 0),
    "download latched": ("download", (), "latched", Script(), TODAY, "LL_SIGN_IN_NEEDED", "latched", 0, [], set(), 0),
    "run latched on wrong account": ("run", (), "latched-wrong", Script(), TODAY, "LL_WRONG_ACCOUNT", "latched", 0,
                                     [], set(), 0),
    "run latched, email not delivered": ("run", (), "latched-unsent", Script(), TODAY, "LL_SIGN_IN_NEEDED",
                                         "latched", 0, [], set(), 1),
    "run latched, send cut off": ("run", (), "latched-pending", Script(), TODAY, "LL_SIGN_IN_NEEDED", "latched", 0,
                                  [], set(), 1),
    "run latched, shown on screen only": ("run", (), "latched-shown", Script(), TODAY, "LL_SIGN_IN_NEEDED",
                                          "latched", 0, [], set(), 1),
    "run latched, alert switched off": ("run", (), "latched-disabled", Script(), TODAY, "LL_SIGN_IN_NEEDED",
                                        "latched", 0, [], set(), 0),
    "run signed in again after a latch": ("run", (), "latched+signed-in", Script(), TODAY, "LL_OK", "download", 1,
                                          ["summary", "breakdown"], {"summary", "breakdown"}, 0),
    # the profile: no browser without a private saved sign-in
    "run no profile folder": ("run", (), "no-profile", Script(), TODAY, "LL_SIGN_IN_NEEDED", "download", 0, [], set(),
                              1),
    "run profile never signed in": ("run", (), "empty-profile", Script(), TODAY, "LL_SIGN_IN_NEEDED", "download", 0,
                                    [], set(), 1),
    "run profile open to others": ("run", (), "acl-extra", Script(), TODAY, "LL_STATE_ERROR", "download", 0, [],
                                   set(), 0),
    "run profile inheriting": ("run", (), "acl-inherited", Script(), TODAY, "LL_STATE_ERROR", "download", 0, [],
                               set(), 0),
    # other failures: coded, no latch, no event
    "run drift": ("run", (), None, Script(list_error="LL_LAYOUT_DRIFT"), TODAY, "LL_LAYOUT_DRIFT", "download", 1, [],
                  set(), 0),
    "run account answer drift": ("run", (), None, Script(session_error=("LL_LAYOUT_DRIFT", "account_source")),
                                 TODAY, "LL_LAYOUT_DRIFT", "download", 1, [], set(), 0),
    "run guard": ("run", (), None, Script(download_error="LL_GUARD_BLOCKED"), TODAY, "LL_GUARD_BLOCKED", "download",
                  1, ["summary"], set(), 0),
    "run silent guard refusal": ("run", (), None, Script(silent_violation=True), TODAY, "LL_GUARD_BLOCKED",
                                 "download", 1, ["summary", "breakdown"], set(), 0),
    "run crash after the session check": ("run", (), None, Script(crash_in_list=True), TODAY, "LL_UNEXPECTED_ERROR",
                                          "download", 1, [], set(), 0),
    "run invalid summary": ("run", (), None, Script(files={"summary": fake_html(), "breakdown": fake_xlsx()}), TODAY,
                            "LL_FILE_INVALID", "download", 1, ["summary"], set(), 0),
    "run invalid breakdown": ("run", (), None, Script(files={"summary": fake_pdf(), "breakdown": fake_html()}), TODAY,
                              "LL_FILE_INVALID", "download", 1, ["summary", "breakdown"], set(), 0),
    "run staged file differs": ("run", (), "stray-file", Script(), TODAY, "LL_DUPLICATE_CONFLICT", "download", 1,
                                ["summary", "breakdown"], set(), 0),
    "run lock held": ("run", (), "locked", Script(), TODAY, "LL_RUN_IN_PROGRESS", None, 0, [], set(), 0),
    # by hand
    "keep-alive": ("keep-alive", (), "alive@0", Script(), TODAY, "LL_OK", "keep_alive", 1, [], set(), 0),
    "list": ("list", (), None, Script(), TODAY, "LL_OK", "list", 1, [], set(), 0),
    "list already filed": ("list", ("summary", "breakdown"), None, Script(), TODAY, "LL_OK", "list", 1, [],
                           {"summary", "breakdown"}, 0),
    "download already filed, no profile": ("download", ("summary", "breakdown"), "no-profile", Script(), TODAY,
                                           "LL_ALREADY_FILED", "download", 0, [], {"summary", "breakdown"}, 0),
}


def latch(store: StatementStore, code: str, reason: str, outcome: str | None) -> None:
    event = store.set_latch(code, reason, date(2026, 12, 4))
    if outcome:
        store.record_alert(event, outcome)


class RunMatrixTests(unittest.TestCase):
    def test_matrix(self) -> None:
        for name, row in ROWS.items():
            with self.subTest(row=name):
                self.run_row(*row)

    def run_row(self, command, pre_filed, pre_state, script, today, code, action, opened, downloads, filed_after,
                events):
        ScriptedPortal.reset()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = config_for(root)
            store = StatementStore(config.state_dir, config.staging_dir)
            profile = signed_in_profile(root)
            for kind in pre_filed:
                store.stage("2026-11", kind, NAMES[kind], script.files[kind])
            if pre_state and pre_state.startswith("alive@"):
                days = int(pre_state[6:])
                store.record_run(today - timedelta(days=days), "run", "keep_alive", None, "LL_OK", None, True)
            if pre_state == "latched":
                latch(store, *STOP, "sent")
            if pre_state == "latched-wrong":
                latch(store, "LL_WRONG_ACCOUNT", "wrong_account", "sent")
            if pre_state == "latched-unsent":
                latch(store, *STOP, "send_failed")
            if pre_state == "latched-pending":
                latch(store, *STOP, "pending")
            if pre_state == "latched-shown":
                latch(store, *STOP, "shown")
            if pre_state == "latched-disabled":
                latch(store, *STOP, "disabled")
            if pre_state == "latched+signed-in":
                latch(store, *STOP, "sent")
                store.record_sign_in(date(2026, 12, 5))
            if pre_state == "no-profile":
                profile = private_profile(root / "missing-profile")
            if pre_state == "empty-profile":
                (root / "empty").mkdir()
                profile = private_profile(root / "empty")
            if pre_state == "acl-extra":
                profile = signed_in_profile(root, private_acl(extra=[
                    {"sid": "S-1-5-32-545", "allow": True, "rights": 1179817, "inherited": False}]))
            if pre_state == "acl-inherited":
                profile = signed_in_profile(root, private_acl(protected=False))
            if pre_state == "stray-file":
                (config.staging_dir / NAMES["summary"]).write_bytes(fake_pdf("other"))
            portal = ScriptedPortal(script)
            sender = RecordingSender("sent")
            latch_before = store.latch()

            def run():
                return run_command(config, command, today=today, portal_factory=portal.factory,
                                   alert_sender=sender, profile=profile)

            if pre_state == "locked":
                with RunLock(config.state_dir):
                    result = run()
            else:
                result = run()

            self.assertEqual(result["code"], code)
            self.assertEqual(result.get("action"), action)
            self.assertEqual(ScriptedPortal.opened, opened)
            self.assertEqual(ScriptedPortal.downloads, downloads)
            self.assertEqual(set(store.filed("2026-11")), filed_after)
            self.assertEqual(len(sender.payloads), events)
            self.assertNotIn("fake-123", repr(result))
            if code not in ("LL_OK", "LL_ALREADY_FILED"):
                self.assertEqual(set(store.filed("2026-11")), set(pre_filed))
            if code == "LL_NOT_YET_AVAILABLE":
                self.assertEqual(result["alert_due"], today.day > 12)
            if code == "LL_UNEXPECTED_ERROR":
                self.assertEqual(result["detail"], "KeyError")
            if code == "LL_STATE_ERROR":
                self.assertEqual(result["detail"], "profile_acl")
                self.assertIn(result["acl"], ("extra_entry", "inherited"))
            if action == "latched":
                self.assertEqual(store.latch()["id"], latch_before["id"])  # no new latch
                self.assertEqual(result["latch"]["since"], "2026-12-04")
            elif code in ("LL_SIGN_IN_NEEDED", "LL_WRONG_ACCOUNT"):
                after = store.latch()
                self.assertEqual((after["code"], after["since"]), (code, today.isoformat()))
                self.assertEqual(result["alert"], "sent")
                self.assertEqual(sender.payloads[0]["code"], code)
                self.assertEqual(sender.payloads[0]["since"], today.isoformat())
                self.assertEqual((sender.payloads[0]["account"], sender.payloads[0]["portal"]), ("***ltd", "Courier"))
                if code == "LL_SIGN_IN_NEEDED":
                    self.assertEqual(result["reason"], after["reason"])
            elif pre_state != "locked":
                self.assertEqual(store.latch(), latch_before if action == "latched" else None)
            if command == "list" and code == "LL_OK":
                self.assertEqual([m["month"] for m in result["months"]], list(script.months))
            if action == "keep_alive" and opened:
                self.assertEqual(ScriptedPortal.keep_alives, 1)
                self.assertNotIn("months", result)
            if ScriptedPortal.sessions and code in ("LL_OK", "LL_NOT_YET_AVAILABLE"):
                self.assertEqual(result["account"], {"match": True, "masked": "***ltd"})


def file_month(store: StatementStore, month: str, kinds=("summary", "breakdown")) -> None:
    for kind in kinds:
        name = f"{month} Courier statement" + (".pdf" if kind == "summary" else " breakdown.xlsx")
        store.stage(month, kind, name, fake_pdf() if kind == "summary" else fake_xlsx())


class CatchUpTests(unittest.TestCase):
    """A stop that spans whole statement windows loses no statement: the next
    download fetches every listed, unfiled month, oldest first, with a cap."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config = config_for(self.root)
        self.store = StatementStore(self.config.state_dir, self.config.staging_dir)
        self.profile = signed_in_profile(self.root)
        ScriptedPortal.reset()

    def run_on(self, day: date, script: Script, **kwargs):
        return run_command(self.config, "run", today=day, portal_factory=ScriptedPortal(script).factory,
                           alert_sender=RecordingSender(), profile=self.profile, **kwargs)

    def test_a_stop_from_1_dec_to_5_feb_files_november_december_and_january(self) -> None:
        file_month(self.store, "2026-10")
        listed = Script(months=("2027-01", "2026-12", "2026-11", "2026-10", "2026-09"))
        stop = self.run_on(date(2026, 12, 1), Script(session_error=STOP))
        self.assertEqual(stop["code"], "LL_SIGN_IN_NEEDED")
        self.store.record_sign_in(date(2027, 2, 5))
        ScriptedPortal.reset()
        result = self.run_on(date(2027, 2, 5), listed, visit=True)
        self.assertEqual((result["code"], result["action"], result["month"]), ("LL_OK", "download", "2027-01"))
        self.assertEqual(ScriptedPortal.fetched, [(m, k) for m in ("2026-11", "2026-12", "2027-01")
                                                  for k in ("summary", "breakdown")])
        self.assertEqual(ScriptedPortal.opened, 1)
        for month in ("2026-11", "2026-12", "2027-01"):
            self.assertEqual(set(self.store.filed(month)), {"summary", "breakdown"}, month)
        self.assertEqual([(f["month"], f["kind"], f["status"]) for f in result["files"]],
                         [(m, k, "filed") for m in ("2026-11", "2026-12", "2027-01") for k in ("summary", "breakdown")])
        self.assertNotIn("missed", result)
        ScriptedPortal.reset()
        self.assertEqual(self.run_on(date(2027, 2, 5), listed)["code"], "LL_NOTHING_DUE")

    def test_the_months_chosen(self) -> None:
        self.assertEqual(catch_up_months(self.store, date(2027, 2, 5)), (["2027-01"], []))  # nothing filed yet
        file_month(self.store, "2026-11")
        file_month(self.store, "2026-12", kinds=("summary",))  # half filed: fetched again for the rest
        self.assertEqual(catch_up_months(self.store, date(2027, 2, 5)), (["2026-12", "2027-01"], []))
        self.assertEqual(catch_up_months(self.store, date(2026, 12, 6)), (["2026-11"], []))  # filed last month
        file_month(self.store, "2026-12")
        self.assertEqual(catch_up_months(self.store, date(2027, 2, 5)), (["2027-01"], []))

    def test_the_catch_up_is_capped_and_names_the_months_it_leaves_out(self) -> None:
        file_month(self.store, "2025-10")
        months, missed = catch_up_months(self.store, date(2027, 2, 5))
        self.assertEqual(len(months), CATCH_UP_LIMIT)
        self.assertEqual((months[0], months[-1]), ("2026-02", "2027-01"))
        self.assertEqual(missed, ["2025-11", "2025-12", "2026-01"])
        result = self.run_on(date(2027, 2, 5), Script(months=tuple(reversed(months))))
        self.assertEqual(result["code"], "LL_OK")
        self.assertEqual(result["missed"], missed)
        self.assertEqual(len(ScriptedPortal.fetched), 2 * CATCH_UP_LIMIT)

    def test_an_older_month_no_longer_listed_is_reported_and_the_rest_are_filed(self) -> None:
        file_month(self.store, "2026-10")
        result = self.run_on(date(2027, 2, 5), Script(months=("2027-01", "2026-12")))
        self.assertEqual((result["code"], result["missed"]), ("LL_OK", ["2026-11"]))
        self.assertEqual(sorted({m for m, _ in ScriptedPortal.fetched}), ["2026-12", "2027-01"])

    def test_last_month_not_out_yet_still_files_the_older_months(self) -> None:
        file_month(self.store, "2026-10")
        result = self.run_on(date(2027, 1, 3), Script(months=("2026-11", "2026-10")))
        self.assertEqual((result["code"], result["month"]), ("LL_NOT_YET_AVAILABLE", "2026-12"))
        self.assertEqual(set(self.store.filed("2026-11")), {"summary", "breakdown"})
        self.assertEqual(self.store.filed("2026-12"), {})
        self.assertEqual({f["month"] for f in result["files"]}, {"2026-11"})
        self.assertNotIn("missed", result)

    def test_a_bad_file_in_any_month_files_nothing(self) -> None:
        file_month(self.store, "2026-10")
        result = self.run_on(date(2027, 1, 3), Script(months=("2026-12", "2026-11"),
                                                      files={"summary": fake_pdf(), "breakdown": fake_html()}))
        self.assertEqual((result["code"], result["detail"]), ("LL_FILE_INVALID", "not a valid breakdown file"))
        self.assertEqual((self.store.filed("2026-11"), self.store.filed("2026-12")), ({}, {}))

    def test_download_by_hand_takes_one_month_only(self) -> None:
        file_month(self.store, "2026-10")
        result = run_command(self.config, "download", today=date(2027, 2, 5),
                             portal_factory=ScriptedPortal(Script(months=("2027-01", "2026-12"))).factory,
                             alert_sender=RecordingSender(), profile=self.profile)
        self.assertEqual((result["code"], result["month"]), ("LL_OK", "2027-01"))
        self.assertEqual({m for m, _ in ScriptedPortal.fetched}, {"2027-01"})


class LatchJourneyTests(unittest.TestCase):
    """The plan's journey: a stop, one email, silent days, a new sign-in, catch-up."""

    def test_one_email_then_silent_days_then_catch_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = config_for(root)
            store = StatementStore(config.state_dir, config.staging_dir)
            profile = signed_in_profile(root)
            sender = RecordingSender("sent")
            ScriptedPortal.reset()

            def run(day: date, script: Script):
                return run_command(config, "run", today=day, portal_factory=ScriptedPortal(script).factory,
                                   alert_sender=sender, profile=profile)

            self.assertEqual(run(date(2026, 12, 1), Script())["action"], "keep_alive")
            stop = run(date(2026, 12, 2), Script(session_error=STOP))
            self.assertEqual((stop["code"], stop["reason"], stop["alert"]), STOP + ("sent",))
            for day in (3, 4):
                quiet = run(date(2026, 12, day), Script())
                self.assertEqual((quiet["code"], quiet["action"]), ("LL_SIGN_IN_NEEDED", "latched"))
                self.assertNotIn("alert", quiet)
            self.assertEqual(ScriptedPortal.opened, 2)
            self.assertEqual(len(sender.payloads), 1)
            store.record_sign_in(date(2026, 12, 5))
            caught_up = run(date(2026, 12, 5), Script())
            self.assertEqual((caught_up["code"], caught_up["action"]), ("LL_OK", "download"))
            self.assertEqual(set(store.filed("2026-11")), {"summary", "breakdown"})
            self.assertEqual(run(date(2026, 12, 5), Script())["code"], "LL_NOTHING_DUE")
            self.assertEqual(len(sender.payloads), 1)

    def test_a_failed_send_is_retried_by_the_next_run_only_until_delivered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = config_for(root)
            profile = signed_in_profile(root)
            sender = RecordingSender("send_failed", "sent")
            ScriptedPortal.reset()

            def run(script: Script):
                return run_command(config, "run", today=TODAY, portal_factory=ScriptedPortal(script).factory,
                                   alert_sender=sender, profile=profile)

            self.assertEqual(run(Script(session_error=STOP))["alert"], "send_failed")
            self.assertEqual(run(Script())["alert"], "sent")
            self.assertNotIn("alert", run(Script()))
            self.assertEqual(len(sender.payloads), 2)
            self.assertEqual(sender.payloads[0], sender.payloads[1])  # the same event, the latch's own day
            self.assertEqual(ScriptedPortal.opened, 1)

    def test_check_days_spaces_the_keep_alive_visits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = config_for(root, check_days=3)
            store = StatementStore(config.state_dir, config.staging_dir)
            store.record_run(date(2026, 12, 1), "run", "keep_alive", None, "LL_OK", None, True)
            self.assertEqual(due_action(config, store, date(2026, 12, 1)), "none")  # the 1st: no download yet
            self.assertEqual(due_action(config, store, date(2026, 12, 2)), "download")
            only = config_for(root, check_days=3, keep_alive_only=True)
            self.assertEqual([due_action(only, store, date(2026, 12, d)) for d in (1, 2, 3, 4, 5)],
                             ["none", "none", "none", "keep_alive", "keep_alive"])
            self.assertEqual(due_action(only, store, date(2026, 12, 2), visit=True), "keep_alive")

    def test_keep_alive_only_never_downloads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = config_for(root, keep_alive_only=True)
            ScriptedPortal.reset()
            result = run_command(config, "run", today=TODAY, portal_factory=ScriptedPortal(Script()).factory,
                                 alert_sender=RecordingSender(), profile=signed_in_profile(root))
            self.assertEqual((result["code"], result["action"]), ("LL_OK", "keep_alive"))
            self.assertEqual(ScriptedPortal.downloads, [])

    def test_a_stop_that_is_not_a_session_stop_never_latches(self) -> None:
        for error in ("LL_LAYOUT_DRIFT", "LL_GUARD_BLOCKED", "LL_FILE_INVALID", "LL_BROWSER_UNAVAILABLE"):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                config = config_for(root)
                sender = RecordingSender()
                ScriptedPortal.reset()
                result = run_command(config, "run", today=TODAY,
                                     portal_factory=ScriptedPortal(Script(session_error=(error, ""))).factory,
                                     alert_sender=sender, profile=signed_in_profile(root))
                self.assertEqual(result["code"], error)
                self.assertIsNone(StatementStore(config.state_dir, config.staging_dir).latch())
                self.assertEqual(sender.payloads, [])


if __name__ == "__main__":
    unittest.main()
