"""#268 row 57: the email step's PowerShell child under real PowerShell.

Synthetic only: the member core tests' marked fake host, changed to keep a
cleared column as nothing (NULL) instead of an empty text. No AutoCount
assembly, login, account book or network. Fake data only (example.com, fake
9-digit numbers).

Proven here, at the write boundary: only EmailAddress is assigned, never over
an email that is there; a take-back clears only the exact email this tool
wrote; no email leaves the child or enters a claim or outcome file.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT / "tests"))

import test_member_benefits_ps as core_ps  # noqa: E402
import xb_directlocal as dl  # noqa: E402
import xb_member_benefits as bm  # noqa: E402
import xb_member_email_fill as ef  # noqa: E402

LIBRARY = ROOT / "scripts" / "ac2_member_email_fill.ps1"
LM = core_ps.LM
SALT = "c3" * 16
OURS = "signup1@example.com"
OPERATIONS = ("benefit-email-member", "benefit-email-save")
fake_no = core_ps.fake_no

_TEXT_ONLY = "else { [string]$value })"
assert core_ps.MB_FAKE_HOST.count(_TEXT_ONLY) == 1
FAKE_HOST = core_ps.MB_FAKE_HOST.replace(_TEXT_ONLY, "elseif ($value -is [System.DBNull]) { $null } else { [string]$value })").replace(
    'if ($s.save_wrong_type) { $m.MemberType = "GUEST" }', 'if ($s.save_wrong_type) { $m.EmailAddress = "other@example.com" }')


def member(n: int, email: str | None = None, **changes) -> dict:
    return {**core_ps.member(n), "EmailAddress": email, **changes}


def request(n: int = 1, *, kind: str = "fill", email: str | None = OURS, expected: str = LM, **extra) -> dict:
    return {"kind": kind, "member_no": fake_no(n), "email": email if kind == "fill" else None, "email_digest": ef.email_fingerprint(SALT, email or OURS),
            "expected_last_modified_local": expected, "salt": SALT, **extra}


class StaticTests(unittest.TestCase):
    def test_only_the_email_is_assigned_and_saved_once(self):
        text = LIBRARY.read_text(encoding="utf-8")
        self.assertEqual(text.count(".SaveMember("), 1)
        self.assertEqual(re.findall(r'Set-XbAutoCountMemberRowValue -Row \$row -Field "(\w+)"', text), ["EmailAddress"])
        self.assertEqual(text.count("Set-XbAutoCountMemberRowValue"), 1)
        self.assertNotRegex(text, r'\$row\[\s*"[A-Za-z]+"\s*\]\s*=')
        self.assertNotIn("ExecuteScalar", text)  # no SQL of its own
        self.assertNotIn("NewMember", text)

    def test_codes_and_the_profile_are_the_parents(self):
        text = LIBRARY.read_text(encoding="utf-8")
        self.assertLessEqual(set(re.findall(r'throw\s+"([a-z0-9_]{1,64})"', text)), bm.CHILD_ERROR_CODES)
        self.assertEqual(set(re.findall(r'code = "([a-z_]+)"', text)), ef.SAVE_SKIP_CODES)
        self.assertIn(f'$script:XbMeProfile = "{ef.PROFILE}"', text)

    def test_sources_stay_ascii(self):
        for path in (LIBRARY, Path(__file__)):
            path.read_bytes().decode("ascii")

    def test_no_other_entry_point_offers_the_email_operations(self):
        for path in sorted((ROOT / "scripts").glob("ac2_*.ps1")):
            if path.name not in ("ac2_member_benefits_bridge.ps1", "ac2_directlocal_book_guard.ps1"):
                self.assertNotIn("benefit-email", path.read_text(encoding="utf-8"), path.name)


class GuardTests(core_ps.GuardTests):
    """The real book guard: benefit_e1 and the two operations go together only."""

    # Only this class's own case; the member core's own cases run in its file.
    test_live_book_admits_the_benefits_operations_only_with_benefit_p1 = None
    test_only_the_pinned_text_reaches_execute_scalar = None

    def test_the_profile_and_the_two_operations_go_together_only(self):
        cases, expected = [], []

        def add(want, **case):
            cases.append({"kind": "book", "book": core_ps.LIVE_BOOK, **case})
            expected.append(want)
        for op in OPERATIONS:
            add("ok", operation=op, profile="benefit_e1")
            add("ok", operation=op, profile="benefit_e1", book=core_ps.TEST_BOOK)
            for profile in (None, "", "benefit_p1", "benefit_x1", "benefit_r1", "sync_p1", "type_move_p1", "BENEFIT_E1", "benefit_e1 "):
                add("production_book_not_authorised", operation=op, profile=profile)
            add("production_book_not_authorised", kind="book_not_yet", operation=op)
        for op in ("benefit-save", "benefit-scan", "benefit-member", "write-once", "type-move-save", "Benefit-Email-Save", "benefit-email-clear"):
            add("production_book_not_authorised", operation=op, profile="benefit_e1")
        add("ok", operation="benefit-save", profile="benefit_p1")
        results, _ = self.run_cases(cases)
        for case, got, want in zip(cases, results, expected):
            with self.subTest(case=case):
                self.assertEqual(got, want)


@unittest.skipUnless(core_ps.powershell(), "no PowerShell executable available")
class EmailBridgeTests(core_ps.BenefitsBridgeTests):
    def setUp(self):
        super().setUp()
        self.host.write_text(FAKE_HOST, encoding="utf-8")
        self.outputs: list[bytes] = []

    def tearDown(self):
        """No email in any output, claim or outcome file."""

        for data in [*self.outputs, *(path.read_bytes() for path in self.claims.iterdir())]:
            self.assertNotIn(b"@example.com", data)
            self.assertNotIn(b"signup", data)

    def run_bridge(self, *args, **kwargs):
        code, out, proc = super().run_bridge(*args, **kwargs)
        self.outputs += [proc.stdout, proc.stderr]
        return code, out, proc

    def save(self, index: int, value: dict):
        fence = "fence-" + f"{index:032x}"
        return (*self.run_bridge("benefit-email-save", self.save_request(fence, value), *self.save_args(fence)), fence)

    def claimed(self, fence: str) -> bool:
        return (self.claims / f"{fence}.claim").exists()

    def test_fill_then_take_back_changes_only_the_email(self):
        self.set_state(members=[member(1)])
        before = self.fake()["members"][0]
        code, out, _, fence = self.save(1, request())
        self.assertEqual((code, out["status"], out["readback_email_match"], out["fields_unchanged"], out["changed_fields"]), (0, "saved", True, True, []), out)
        after = self.fake()["members"][0]
        self.assertEqual(after["EmailAddress"], OURS)
        self.assertEqual({k for k in after if after[k] != before[k]}, {"EmailAddress", "LastModified", "LastModifiedUserID"})
        self.assertTrue(self.claimed(fence))
        code, out, _, _ = self.save(2, request(kind="take_back", expected=after["LastModified"]))
        self.assertEqual((code, out["status"], out["readback_email_match"], out["fields_unchanged"]), (0, "saved", True, True), out)
        state = self.fake()
        self.assertIsNone(state["members"][0]["EmailAddress"])  # nothing, never an empty text
        self.assertEqual((state["written"], state["saves"]), ([["EmailAddress"], ["EmailAddress"]], 2))

    def test_only_spaces_count_as_no_email(self):
        self.set_state(members=[member(1, "   ")])
        self.assertEqual(self.save(1, request())[1]["status"], "saved")

    def test_checks_just_before_the_save_leave_the_record_alone(self):
        later = "2026-11-18T05:00:00.123"
        cases = [
            (member(1, "staff@example.com"), request(), "email_not_blank_now"),
            (member(1, "staff@example.com", LastModified=later), request(), "email_not_blank_now"),
            (member(1, LastModified=later), request(), "changed_since_read"),
            (member(1, MemberType="Default"), request(), "type_not_in_scope_now"),
            (member(2), request(), "member_not_found"),
            (member(1, "staff@example.com"), request(kind="take_back"), "email_not_ours_now"),
            (member(1, OURS.upper()), request(kind="take_back"), "email_not_ours_now"),
            (member(1), request(kind="take_back"), "email_not_ours_now"),
            (member(1, OURS, LastModified=later), request(kind="take_back"), "changed_since_read"),
        ]
        for index, (record, value, skip) in enumerate(cases):
            with self.subTest(skip=skip, kind=value["kind"]):
                self.set_state(members=[record])
                code, out, _, fence = self.save(index + 1, value)
                self.assertEqual((code, out), (0, {"status": "skipped", "code": skip}))
                self.assertFalse(self.claimed(fence))
                state = self.fake()
                self.assertEqual((state["saves"], state["members"]), (0, [record]))

    def test_a_request_that_breaks_a_rule_is_refused_before_any_session(self):
        self.set_state(members=[member(1)])
        long = "x" * 200 + "@example.com"
        cases = [
            (request(kind="clear"), "benefit_email_not_allowed"),
            (request(kind="Fill"), "benefit_email_not_allowed"),
            (request(email_digest=ef.email_fingerprint(SALT, "other@example.com")), "benefit_email_not_allowed"),
            (request(email=long), "benefit_email_not_allowed"),
            (request(email="two words@example.com"), "benefit_email_not_allowed"),
            (request(email="no-at-sign"), "benefit_email_not_allowed"),
            ({**request(kind="take_back"), "email": OURS}, "benefit_email_not_allowed"),
            (request(salt="x"), "benefit_request_invalid"),
            (request(expected="yesterday"), "benefit_request_invalid"),
            (request(MemberType="MEMBER"), "benefit_request_invalid"),
            (core_ps.payload(1), "benefit_request_invalid"),  # an upgrade never travels as an email save
        ]
        for index, (value, error) in enumerate(cases):
            with self.subTest(error=error, keys=sorted(value)):
                code, out, _, fence = self.save(index + 1, value)
                self.assertEqual((code, out), (1, {"error": error}))
                self.assertFalse(self.claimed(fence))
        fence = "fence-" + "e" * 32
        self.assertEqual(self.run_bridge("benefit-save", self.save_request(fence, request()), *self.save_args(fence))[:2],
                         (1, {"error": "benefit_request_invalid"}))  # nor an email save as an upgrade
        state = self.fake()
        self.assertEqual((state["saves"], state["gets"], state["sql"]), (0, 0, []))

    def test_a_read_back_that_differs_is_held(self):
        for overrides, code_ in (({"save_mutates": "Name"}, "readback_fields_changed"), ({"save_wrong_type": True}, "readback_email_mismatch")):
            with self.subTest(code_):
                self.set_state(members=[member(1)], **overrides)
                code, out, proc, _ = self.save(len(self.outputs) + 1, request())
                run = dl.WriteRun(started=True, exit_code=code, stdout=proc.stdout.decode())
                outcome = bm.classify_save(run, claim_exists=True, readback=bm.EMAIL_READBACK, skip_codes=ef.SAVE_SKIP_CODES, refusals=ef.REFUSALS_BEFORE_CLAIM)
                self.assertEqual((outcome.state, outcome.code), ("HELD", code_), out)

    def test_the_read_gives_the_parents_fingerprint_and_never_the_email(self):
        self.set_state(members=[member(1, OURS), member(2), member(3, " ")])
        client = self.client()
        read = client.email_member(fake_no(1), SALT)
        self.assertEqual((read.found, read.member_type, read.is_active, read.email_blank, read.last_modified_local), (True, "GUEST", "T", False, LM))
        self.assertTrue(read.holds(ef.email_fingerprint(SALT, OURS)))
        for n in (2, 3):
            read = client.email_member(fake_no(n), SALT)
            self.assertEqual((read.email_blank, read.email_digest), (True, None))
        self.assertFalse(client.email_member(fake_no(9), SALT).found)
        self.run_bridge("benefit-email-member", {"member_no": fake_no(1), "salt": SALT})  # its output is checked in tearDown

    def test_the_real_client_writes_and_a_killed_child_is_settled_by_reading(self):
        self.set_state(members=[member(1)])
        started = []

        def send(client, write_id, seconds):
            deadline = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).replace(microsecond=0)
            return client.email_save(request(), move_id=write_id, deadline=deadline, on_started=lambda *child: started.append(child))
        self.assertEqual(send(self.client(), "write-" + "1" * 32, 60).state, "DONE")
        self.assertEqual(len(started), 1)
        self.set_state(members=[member(1)], hang_after_save_ms=60000)
        slow = self.client(deadline_seconds=30)
        self.assertEqual(send(slow, "write-" + "2" * 32, 30).state, "UNCERTAIN")
        claim = json.loads((self.claims / ("fence-" + "2" * 32 + ".claim")).read_text(encoding="ascii"))
        now = slow.email_member(fake_no(1), SALT)
        self.assertTrue(now.holds(ef.email_fingerprint(SALT, OURS)))
        self.assertEqual((now.fields_digest, self.fake()["saves"]), (claim["before_digest"], 1))

    def test_without_the_adapter_switch_nothing_runs(self):
        for operation in OPERATIONS:
            self.assertEqual(core_ps.run_direct_offline(operation, {}, "-TargetBook", core_ps.LIVE_BOOK, temp=self.temp, host=core_ps.PINNED_HOST, switch=False),
                             (1, {"error": "autocount_adapter_disabled"}))
            self.assertEqual(core_ps.run_direct_offline(operation, {}, temp=self.temp), (1, {"error": "autocount_real_bridge_disabled"}))

    def test_the_live_book_reaches_the_host_pin_with_the_email_profile(self):
        self.assertEqual(core_ps.run_direct_offline("benefit-email-member", {"member_no": fake_no(1), "salt": SALT}, "-TargetBook", core_ps.LIVE_BOOK, temp=self.temp),
                         (1, {"error": "host_not_authorised"}))


# The member core's own bridge cases run in their own file, not again here.
for _name in dir(core_ps.BenefitsBridgeTests):
    if _name.startswith("test_") and _name not in vars(EmailBridgeTests):
        setattr(EmailBridgeTests, _name, None)


if __name__ == "__main__":
    unittest.main()
