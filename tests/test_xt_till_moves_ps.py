"""#355 slice S2: the XT till status tool's PowerShell child under real
PowerShell.

Synthetic only: a marked fake host (same marker rule as the other bridge
tests) whose MemberCommand updates members in place, creates new ones through
NewMember, and records which columns each SaveMember changed; its DBSetting
answers the book guard's pinned reads. No AutoCount assembly, login, account
book or network. Fake data only (example.com, fake 9-digit numbers).

The profile's three writes are proven at the write boundary: MEMBER is never a
source or a target, the traveller type is never MEMBER, GUEST or Default, on
and off assign only MemberType, a create uses the #155 sync's field rules, and
every staff-win skip happens before the claim file.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "directlocal"))
sys.path.insert(0, str(ROOT / "tests"))

import xb_directlocal as dl  # noqa: E402
import xb_xt_till_moves as mv  # noqa: E402
from test_directlocal_bridge_ps import powershell  # noqa: E402

BRIDGE = ROOT / "scripts" / "ac2_xt_till_status_bridge.ps1"
LIBRARY = ROOT / "scripts" / "ac2_xt_till_status.ps1"
TYPE_MOVE_LIBRARY = ROOT / "scripts" / "ac2_member_type_move.ps1"
SYNC_MEMBER = ROOT / "scripts" / "ac2_member_sync_member.ps1"
GUARD = ROOT / "scripts" / "ac2_directlocal_book_guard.ps1"
ADAPTER = ROOT / "scripts" / "ac2_member_gateway_autocount_adapter.ps1"
LIVE_BOOK = "AED_XBOUNDARIES"
TEST_BOOK = "AED_TESTINGAPI"
PINNED_HOST = "DESKTOP-4I042L6"
XT = "TREKKERS"
LM = "2026-10-01T09:00:00.000"
SERVER_NOW = "2026-12-06T12:00:00"
PERIOD = "xp-" + "a" * 32

XT_FAKE_HOST = r"""
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Bridge,
    [Parameter(Mandatory)][string]$StateFile,
    [Parameter(Mandatory)][string]$Operation,
    [switch]$EnableProductionAdapter,
    [string]$FenceId,
    [string]$ClaimDirectory,
    [string]$WriteDeadlineUtc,
    [ValidateSet("marked", "unmarked")][string]$HostMode = "marked"
)
$ErrorActionPreference = "Stop"
$fields = @("MemberNo", "MemberType", "Name", "MobilePhone", "EmailAddress", "DOB", "RegisterDate", "ExpiryDate", "OpeningPoints", "IsActive", "Individual", "LastModified", "LastModifiedUserID")
$dateFields = @("DOB", "RegisterDate", "ExpiryDate", "LastModified")
$inv = [Globalization.CultureInfo]::InvariantCulture
function Read-FakeState { return ([IO.File]::ReadAllText($StateFile) | ConvertFrom-Json) }
function Save-FakeState($State) { [IO.File]::WriteAllText($StateFile, ($State | ConvertTo-Json -Depth 8 -Compress)) }
function ConvertTo-FakeDate([string]$Text) {
    foreach ($format in @("yyyy-MM-ddTHH:mm:ss.fff", "yyyy-MM-ddTHH:mm:ss", "yyyy-MM-dd")) {
        $parsed = [datetime]::MinValue
        if ([datetime]::TryParseExact($Text, $format, $inv, [Globalization.DateTimeStyles]::None, [ref]$parsed)) { return $parsed }
    }
    throw "fake date"
}
function New-FakeEntity($Record) {
    $table = New-Object System.Data.DataTable
    foreach ($f in $fields) { [void]$table.Columns.Add($f, [object]) }
    $row = $table.NewRow()
    foreach ($f in $fields) {
        $row[$f] = [DBNull]::Value
        if ($null -ne $Record) {
            $p = $Record.PSObject.Properties[$f]
            if ($null -ne $p -and $null -ne $p.Value) { $row[$f] = $(if ($dateFields -contains $f) { ConvertTo-FakeDate ([string]$p.Value) } else { $p.Value }) }
        }
    }
    [void]$table.Rows.Add($row)
    $table.AcceptChanges()
    return [pscustomobject]@{ Row = $row }
}
function ConvertTo-FakeText($Value) {
    if ($Value -is [DBNull] -or $null -eq $Value) { return $null }
    if ($Value -is [datetime]) { return $Value.ToString("yyyy-MM-ddTHH:mm:ss.fff", $inv) }
    return [string]$Value
}
$command = [pscustomobject]@{ Name = "fake" }
$command | Add-Member -MemberType ScriptMethod -Name GetMember -Value {
    param([string]$MemberNo)
    $s = Read-FakeState
    $s.gets = [int]$s.gets + 1
    Save-FakeState $s
    $found = @(@($s.members) | Where-Object { $null -ne $_ -and $_.MemberNo -ceq $MemberNo })
    if ($found.Count -eq 0) { return $null }
    return (New-FakeEntity $found[0])
}
$command | Add-Member -MemberType ScriptMethod -Name NewMember -Value {
    param([bool]$Unused)
    $s = Read-FakeState
    $s.news = [int]$s.news + 1
    Save-FakeState $s
    return (New-FakeEntity $null)
}
$command | Add-Member -MemberType ScriptMethod -Name SaveMember -Value {
    param($Entity)
    $s = Read-FakeState
    if ($s.save_throws) { throw "vendor failure for Fake Member 1" }
    $row = $Entity.Row
    $written = @()
    foreach ($f in $fields) {
        $old = $row[$f, [System.Data.DataRowVersion]::Original]
        $new = $row[$f]
        if (-not [object]::Equals($old, $new)) { $written += $f }
    }
    $s.written = @($s.written) + @(,@($written))
    $members = @()
    $hit = $false
    foreach ($m in @($s.members)) {
        if ($null -ne $m -and $m.MemberNo -ceq [string]$row["MemberNo"]) {
            $hit = $true
            foreach ($f in $written) { $m.$f = ConvertTo-FakeText $row[$f] }
            $m.LastModified = (ConvertTo-FakeDate ([string]$m.LastModified)).AddSeconds(1).AddMilliseconds(7).ToString("yyyy-MM-ddTHH:mm:ss.fff", $inv)
            $m.LastModifiedUserID = "FAKEUSER"
            if ($s.save_mutates) { $m.($s.save_mutates) = "changed by the fake" }
            if ($s.save_wrong_type) { $m.MemberType = "Default" }
        }
        if ($null -ne $m) { $members += $m }
    }
    if (-not $hit) {
        $rec = [ordered]@{}
        foreach ($f in $fields) { $rec[$f] = ConvertTo-FakeText $row[$f] }
        $rec.LastModified = "2026-12-06T10:00:00.000"
        $rec.LastModifiedUserID = "FAKEUSER"
        if ($s.save_wrong_type) { $rec.MemberType = "Default" }
        $members += [pscustomobject]$rec
    }
    $s.members = $members
    $s.saves = [int]$s.saves + 1
    Save-FakeState $s
    if ([int]$s.hang_after_save_ms -gt 0) { Start-Sleep -Milliseconds ([int]$s.hang_after_save_ms) }
}
$db = [pscustomobject]@{ Name = "fake-db" }
$db | Add-Member -MemberType ScriptMethod -Name ExecuteScalar -Value {
    param([string]$Sql, [object[]]$Params)
    $s = Read-FakeState
    $s.sql = @($s.sql) + @($Sql)
    Save-FakeState $s
    if ($s.db_throws) { throw "vendor sql failure" }
    if ($Sql -like "*FROM MemberType WHERE*") { return [long]@($s.member_types | Where-Object { [string]::Equals([string]$_, [string]$Params[0], [StringComparison]::Ordinal) }).Count }
    if ($Sql -like "*GETDATE()*") { return [string]$s.server_now }
    if ($Sql -like "*FROM SyncRegistration*") { return $null }
    if ($Sql -like "*FROM ChangeCount*") { return [long]0 }
    throw "unexpected sql"
}
$factory = { param($Session) return $command }.GetNewClosure()
$marked = ($HostMode -ne "unmarked")
$sessionFactory = { [pscustomobject]@{ UserSession = "fake"; DBSetting = $db; MemberCommandFactory = $factory; XbDirectLocalSyntheticFake = $marked } }.GetNewClosure()
& $Bridge -Operation $Operation -EnableProductionAdapter:$EnableProductionAdapter -FenceId $FenceId -ClaimDirectory $ClaimDirectory -WriteDeadlineUtc $WriteDeadlineUtc -SessionFactory $sessionFactory
exit $LASTEXITCODE
"""


def fake_no(n: int) -> str:
    """A fake 9-digit member number (never a real one)."""
    return f"9{n:08d}"


def member(n: int, *, member_type: str = "GUEST", last_modified: str = LM) -> dict:
    return {
        "MemberNo": fake_no(n), "MemberType": member_type, "Name": f"Fake Member {n}", "MobilePhone": fake_no(n),
        "EmailAddress": f"fake{n}@example.com", "DOB": None, "RegisterDate": "2026-07-01T00:00:00.000", "ExpiryDate": None,
        "OpeningPoints": "0", "IsActive": "T", "Individual": "T", "LastModified": last_modified, "LastModifiedUserID": "STAFF",
    }


def payload(n: int, kind: str = "on", **extra) -> dict:
    value = {key: None for key in mv.PAYLOAD_KEYS}
    value.update({"kind": kind, "member_no": fake_no(n), "xt_member_type": XT, "salt": "c3" * 16})
    if kind == "on":
        value.update(from_type="GUEST", to_type=XT, expected_last_modified_local=LM)
    elif kind == "off":
        value.update(from_type=XT, to_type="GUEST", period_id=PERIOD)
    else:
        value.update(to_type=XT, alt_member_no=f"{n:08d}"[-8:], name=f"Fake Traveller {n}", mobile_phone=fake_no(n),
                     email_address=f"traveller{n}@example.com", register_date="2026-12-06")
    value.update(extra)
    return value


class StaticTests(unittest.TestCase):
    def test_on_and_off_assign_member_type_only_and_create_reuses_the_sync(self):
        text = LIBRARY.read_text(encoding="utf-8")
        code = re.sub(r"#.*", "", text)
        self.assertEqual(code.count(".SaveMember("), 1)
        self.assertEqual(re.findall(r"Set-XbAutoCountMemberRowValue[^\n]*", code),
                         ['Set-XbAutoCountMemberRowValue -Row $row -Field "MemberType" -Value $toType'])
        self.assertNotRegex(code, r'\$row\[\s*"[A-Za-z]+"\s*\]\s*=')
        self.assertEqual(code.count("New-XbSyncAutoCountMember "), 1)  # the create: the #155 sync's rules, unchanged
        self.assertNotIn("NewMember(", code)
        self.assertIn('$script:XbXtNonMemberTypes = @("GUEST", "Default")', text)
        self.assertIn('$script:XbXtReservedTypes = @("member", "guest", "default")', text)
        self.assertIn('$script:XbXtProfile = "xt_status_p1"', text)
        bridge = re.sub(r"#.*", "", BRIDGE.read_text(encoding="utf-8"))
        self.assertNotIn(".SaveMember(", bridge)
        self.assertNotIn("NewMember", bridge)
        self.assertNotIn("Remove", code + bridge)
        # Every claim precedes its one write, after every skip.
        for name in ("Invoke-XbXtMove", "Invoke-XbXtCreate"):
            body = code.split(f"function {name} ", 1)[1].split("\nfunction ", 1)[0]
            claim = body.index("New-XbXtClaim ")
            self.assertGreater(body.index(".SaveMember(" if name == "Invoke-XbXtMove" else "New-XbSyncAutoCountMember "), claim)
            self.assertNotIn('status = "skipped"', body[claim:])

    def test_no_sql_of_its_own(self):
        code = re.sub(r"#.*", "", LIBRARY.read_text(encoding="utf-8") + BRIDGE.read_text(encoding="utf-8"))
        for word in ("ExecuteScalar", "Get-XbTmScalar", "Get-XbMxScalar", "Get-XbDlScalar", "SELECT", "UPDATE"):
            self.assertNotIn(word, code)

    def test_payload_keys_and_codes_match_the_parent(self):
        bridge = BRIDGE.read_text(encoding="utf-8")
        keys = re.search(r'\$script:XbXtSaveKeys = @\(([^)]*)\)', bridge, re.S).group(1)
        self.assertEqual(tuple(re.findall(r'"([a-z_]+)"', keys)), mv.PAYLOAD_KEYS)
        found = set()
        for path in (LIBRARY, BRIDGE):
            found |= set(re.findall(r'throw\s+"([a-z0-9_]{1,64})"', path.read_text(encoding="utf-8")))
        self.assertLessEqual(found, mv.CHILD_ERROR_CODES)
        skips = set(re.findall(r'code = "([a-z_]+)"', LIBRARY.read_text(encoding="utf-8")))
        self.assertEqual(skips, mv.SKIP_CODES)

    def test_other_entry_points_do_not_offer_the_xt_operations(self):
        for name in ("ac2_member_type_move_bridge.ps1", "ac2_member_type_move.ps1", "ac2_directlocal_member_bridge.ps1", "ac2_member_sync_member.ps1",
                     "ac2_member_benefits_bridge.ps1", "ac2_member_benefits.ps1", "ac2_member_removals_bridge.ps1", "ac2_member_removals.ps1"):
            text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
            self.assertNotIn("xt-save", text)
            self.assertNotIn("xt_status_p1", text)

    def test_sources_stay_ascii(self):
        for path in (LIBRARY, BRIDGE, GUARD, Path(__file__)):
            path.read_bytes().decode("ascii")


XT_GUARD_HARNESS = r"""
$ErrorActionPreference = "Stop"
. $args[0]
. $args[1]
$doc = ConvertFrom-Json -InputObject (Get-Content -LiteralPath $args[2] -Raw -Encoding UTF8)
function Try-Code([scriptblock]$Block) { try { [void](& $Block); return "ok" } catch { return [string]$_.Exception.Message } }
$results = @()
foreach ($c in @($doc.cases)) {
    if ([string]$c.kind -eq "book_not_yet") { $results += Try-Code { Assert-XbDlAuthorisedBook -Book $c.book -Operation $c.operation -ProfileNotYetRead } }
    else { $results += Try-Code { Assert-XbDlAuthorisedBook -Book $c.book -Operation $c.operation -PayloadProfile $c.profile } }
}
[Console]::Out.WriteLine((ConvertTo-Json -InputObject @($results) -Compress))
"""


@unittest.skipUnless(powershell(), "no PowerShell executable available")
class GuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-xt-guard-"))
        self.addCleanup(shutil.rmtree, self.temp, True)

    def test_live_book_admits_each_xt_operation_only_with_its_own_profile(self):
        cases, expected = [], []

        def add(case, want):
            cases.append({"kind": "book", **case})
            expected.append(want)
        for op in ("xt-member", "xt-save"):
            add({"book": LIVE_BOOK, "operation": op, "profile": "xt_status_p1"}, "ok")
            for profile in (None, "", "sync_p1", "type_move_p1", "benefit_p1", "benefit_x1", "benefit_x1r", "XT_STATUS_P1", "xt_status_p1 ", "xt_status_p2"):
                add({"book": LIVE_BOOK, "operation": op, "profile": profile}, "production_book_not_authorised")
            add({"book": TEST_BOOK, "operation": op, "profile": "xt_status_p1"}, "ok")
            cases.append({"kind": "book_not_yet", "book": LIVE_BOOK, "operation": op})
            expected.append("production_book_not_authorised")
        for op in ("write-once", "type-move-save", "benefit-save", "removal-save", "removal-restore", "XT-Save", "xt_save", "xt-delete", "xt-save "):
            add({"book": LIVE_BOOK, "operation": op, "profile": "xt_status_p1"}, "production_book_not_authorised")
        add({"book": LIVE_BOOK, "operation": "removal-save", "profile": "benefit_x1"}, "ok")  # unchanged
        add({"book": LIVE_BOOK, "operation": "write-once", "profile": "sync_p1"}, "ok")
        add({"book": "aed_xboundaries", "operation": "xt-save", "profile": "xt_status_p1"}, "target_book_not_authorised")
        (self.temp / "harness.ps1").write_text(XT_GUARD_HARNESS, encoding="utf-8")
        (self.temp / "cases.json").write_text(json.dumps({"cases": cases}), encoding="utf-8")
        proc = subprocess.run([powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.temp / "harness.ps1"),
                               str(ADAPTER), str(GUARD), str(self.temp / "cases.json")], capture_output=True, timeout=180, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace")[-2000:])
        results = json.loads(proc.stdout.decode("utf-8").strip().splitlines()[-1])
        self.assertEqual(len(results), len(cases))
        for case, got, want in zip(cases, results, expected):
            with self.subTest(case=case):
                self.assertEqual(got, want)


@unittest.skipUnless(powershell(), "no PowerShell executable available")
class XtBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-xt-bridge-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.host = self.temp / "fake_xt_host.ps1"
        self.host.write_text(XT_FAKE_HOST, encoding="utf-8")
        self.state = self.temp / "fake_autocount.json"
        self.claims = self.temp / "claims"
        self.claims.mkdir()
        self.set_state()

    def set_state(self, **overrides):
        state = {"members": [], "saves": 0, "gets": 0, "news": 0, "written": [], "sql": [], "db_throws": False, "save_throws": False,
                 "save_mutates": None, "save_wrong_type": False, "hang_after_save_ms": 0,
                 "member_types": ["Default", "MEMBER", "GUEST", XT], "server_now": SERVER_NOW}
        state.update(overrides)
        self.state.write_text(json.dumps(state), encoding="utf-8")

    def fake(self) -> dict:
        return json.loads(self.state.read_text(encoding="utf-8-sig"))

    def command(self, host_mode: str = "marked") -> list[str]:
        return [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.host),
                "-Bridge", str(BRIDGE), "-StateFile", str(self.state), "-HostMode", host_mode]

    def run_bridge(self, operation: str, stdin, *extra: str, host_mode: str = "marked", switch: bool = True):
        args = self.command(host_mode) + ["-Operation", operation] + (["-EnableProductionAdapter"] if switch else []) + list(extra)
        body = stdin if isinstance(stdin, str) else json.dumps(stdin)
        proc = subprocess.run(args, input=(body + "\n").encode("ascii"), capture_output=True, timeout=120, check=False)
        out = proc.stdout.decode("utf-8", "replace").strip().splitlines()
        return proc.returncode, (json.loads(out[-1]) if out else None), proc

    @staticmethod
    def save_request(fence: str, value: dict) -> dict:
        text = dl.canonical_payload(value)
        salt = "5a" * 16
        return {"fence_id": fence, "payload_canonical": text, "payload_digest": dl.payload_digest(salt, text), "digest_salt": salt}

    def save_args(self, fence: str, seconds: int = 60) -> list[str]:
        deadline = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return ["-FenceId", fence, "-ClaimDirectory", str(self.claims), "-WriteDeadlineUtc", deadline]

    def save(self, index: int, value: dict, request: dict | None = None):
        fence = "fence-" + f"{index:032x}"
        return (*self.run_bridge("xt-save", request or self.save_request(fence, value), *self.save_args(fence)), fence)

    def client(self, deadline_seconds: int = 60) -> mv.XtBridgeClient:
        return mv.XtBridgeClient(self.command(), autocount_book=None, claims=self.claims, deadline_seconds=deadline_seconds)

    def claim(self, fence: str) -> Path:
        return self.claims / f"{fence}.claim"

    def by_no(self, n: int) -> dict:
        return next(m for m in self.fake()["members"] if m["MemberNo"] == fake_no(n))

    def test_on_and_off_write_member_type_only_and_read_back(self):
        self.set_state(members=[member(1), member(2, member_type="Default"), member(3, member_type=XT)])
        for n, value, after in ((1, payload(1), XT), (2, payload(2, from_type="Default"), XT), (3, payload(3, "off"), "GUEST")):
            with self.subTest(n=n):
                code, out, _, fence = self.save(n, value)
                self.assertEqual(code, 0, out)
                self.assertEqual({k: out[k] for k in ("status", "save_invocation_count", "readback_found", "readback_type_match", "fields_unchanged",
                                                      "outbound_queue_changed")},
                                 {"status": "saved", "save_invocation_count": 1, "readback_found": True, "readback_type_match": True,
                                  "fields_unchanged": True, "outbound_queue_changed": False})
                self.assertEqual(out["post_last_modified_local"], "2026-10-01T09:00:01.007")
                self.assertTrue(self.claim(fence).exists())
                self.assertEqual(self.by_no(n)["MemberType"], after)
        self.assertEqual(self.fake()["written"], [["MemberType"]] * 3)

    def test_create_uses_the_sync_field_rules(self):
        code, out, _, fence = self.save(4, payload(4, "create"))
        self.assertEqual(code, 0, out)
        self.assertEqual((out["status"], out["readback_found"], out["readback_type_match"], out["fields_unchanged"], out["post_last_modified_local"]),
                         ("saved", True, True, True, "2026-12-06T10:00:00.000"))
        self.assertTrue(self.claim(fence).exists())
        made = self.by_no(4)
        self.assertEqual({k: made[k] for k in ("MemberType", "Name", "MobilePhone", "EmailAddress", "DOB", "RegisterDate", "ExpiryDate", "OpeningPoints",
                                               "IsActive", "Individual")},
                         {"MemberType": XT, "Name": "Fake Traveller 4", "MobilePhone": fake_no(4), "EmailAddress": "traveller4@example.com", "DOB": None,
                          "RegisterDate": "2026-12-06T00:00:00.000", "ExpiryDate": None, "OpeningPoints": "0", "IsActive": "T", "Individual": "T"})
        self.assertEqual(self.fake()["news"], 1)

    def test_boundary_refuses_every_other_move_before_any_session(self):
        self.set_state(members=[member(1, member_type="MEMBER"), member(2, member_type=XT)])
        refused = (
            (payload(1, from_type="MEMBER"), "xt_type_not_allowed"),
            (payload(1, to_type="MEMBER"), "xt_type_not_allowed"),
            (payload(1, from_type=" member "), "xt_type_not_allowed"),
            (payload(2, "off", to_type="MEMBER"), "xt_type_not_allowed"),
            (payload(2, "off", to_type=XT), "xt_type_not_allowed"),
            (payload(1, from_type=XT), "xt_type_not_allowed"),
            (payload(1, xt_member_type="MEMBER", to_type="MEMBER"), "xt_type_not_allowed"),
            (payload(1, xt_member_type="Guest", to_type="Guest"), "xt_type_not_allowed"),
            (payload(1, xt_member_type="default", to_type="default"), "xt_type_not_allowed"),
            (payload(1, xt_member_type="TREK KERS", to_type="TREK KERS"), "xt_type_not_allowed"),
            (payload(4, "create", to_type="MEMBER"), "xt_type_not_allowed"),
            (payload(4, "create", from_type="GUEST"), "xt_type_not_allowed"),
            (payload(1, kind="delete"), "xt_request_invalid"),
            (payload(1, expected_last_modified_local="2026-10-01"), "xt_request_invalid"),
            (payload(1, period_id=PERIOD), "xt_request_invalid"),
            (payload(2, "off", period_id="xp-bad"), "xt_request_invalid"),
            (payload(2, "off", expected_last_modified_local=LM), "xt_request_invalid"),
            (payload(1, name="Fake"), "xt_request_invalid"),
            (payload(4, "create", name="   "), "xt_request_invalid"),
            (payload(4, "create", name="x" * 201), "xt_request_invalid"),
            (payload(4, "create", email_address="a\nb@example.com"), "xt_request_invalid"),
            (payload(4, "create", register_date="06/12/2026"), "xt_request_invalid"),
            (payload(4, "create", alt_member_no=fake_no(4)), "xt_request_invalid"),
            (payload(4, "create", alt_member_no="bad no"), "member_no_invalid"),
            (payload(1, member_no="bad no"), "member_no_invalid"),
            (payload(1, salt="x"), "xt_request_invalid"),
            ({**payload(1), "extra": 1}, "xt_request_invalid"),
        )
        for i, (value, error) in enumerate(refused, start=1):
            with self.subTest(value=value):
                code, out, _, fence = self.save(100 + i, value)
                self.assertEqual((code, out), (1, {"error": error}))
                self.assertFalse(self.claim(fence).exists())
        state = self.fake()
        self.assertEqual((state["gets"], state["saves"], state["news"], state["sql"]), (0, 0, 0, []))
        self.assertEqual([m["MemberType"] for m in state["members"]], ["MEMBER", XT])

    def test_staff_win_skips_are_before_the_claim(self):
        self.set_state(members=[member(1, member_type="MEMBER"), member(2, last_modified="2026-11-30T08:00:00.000"), member(3, member_type="MEMBER"),
                                member(5, member_type="GUEST"), {**member(7), "MemberNo": "00000006"}])
        for n, value, skip in ((1, payload(1), "type_changed_since_read"), (2, payload(2), "changed_since_read"), (9, payload(9), "member_not_found"),
                               (3, payload(3, "off"), "type_not_xt_now"), (5, payload(5, "off"), "type_not_xt_now"),
                               (5, payload(5, "create"), "member_no_taken"), (6, payload(6, "create", alt_member_no="00000006"), "member_no_taken")):
            with self.subTest(n=n, kind=value["kind"]):
                code, out, _, fence = self.save(200 + n + len(value["kind"]), value)
                self.assertEqual((code, out), (0, {"status": "skipped", "code": skip}))
                self.assertFalse(self.claim(fence).exists())
        state = self.fake()
        self.assertEqual((state["saves"], state["news"]), (0, 0))
        self.assertEqual(state["members"][0]["MemberType"], "MEMBER")  # never stripped

    def test_types_must_exist_before_any_write(self):
        self.set_state(members=[member(1)], member_types=["Default", "MEMBER", "GUEST"])
        for n, value in ((1, payload(1)), (4, payload(4, "create"))):
            code, out, _, fence = self.save(300 + n, value)
            self.assertEqual((code, out), (1, {"error": "member_type_unknown"}))
            self.assertFalse(self.claim(fence).exists())
        self.assertEqual((self.fake()["saves"], self.fake()["news"]), (0, 0))

    def test_read_back_mismatches_name_columns_only(self):
        self.set_state(members=[member(1)], save_mutates="EmailAddress")
        code, out, _, _ = self.save(401, payload(1))
        self.assertEqual(code, 0, out)
        self.assertEqual((out["readback_type_match"], out["fields_unchanged"], out["changed_fields"]), (True, False, ["EmailAddress"]))
        self.assertNotIn("example.com", json.dumps(out))
        self.set_state(members=[member(1)], save_wrong_type=True)
        code, out, _, _ = self.save(402, payload(1))
        self.assertEqual((out["readback_type_match"], out["fields_unchanged"]), (False, True))
        self.set_state(save_wrong_type=True)
        code, out, _, _ = self.save(403, payload(4, "create"))
        self.assertEqual((out["readback_type_match"], out["fields_unchanged"]), (False, False))

    def test_fence_binding_and_payload_digest_are_checked_before_any_session(self):
        self.set_state(members=[member(1)])
        fence = "fence-" + "1" * 32
        good = self.save_request(fence, payload(1))
        for request, error in (({**good, "fence_id": "fence-" + "2" * 32}, "fence_binding_mismatch"),
                               ({**good, "payload_digest": "sha256:" + "0" * 64}, "payload_digest_mismatch"),
                               ({**good, "payload_canonical": good["payload_canonical"].replace("GUEST", "Default")}, "payload_digest_mismatch"),
                               ({**good, "extra": 1}, "xt_request_invalid")):
            with self.subTest(error=error):
                code, out, _ = self.run_bridge("xt-save", request, *self.save_args(fence))
                self.assertEqual((code, out), (1, {"error": error}))
        code, out, _ = self.run_bridge("xt-save", good, "-FenceId", "fence-bad", "-ClaimDirectory", str(self.claims), "-WriteDeadlineUtc", "2026-12-06T00:00:00Z")
        self.assertEqual(out, {"error": "fence_id_invalid"})
        code, out, _ = self.run_bridge("xt-save", good, "-FenceId", fence, "-ClaimDirectory", str(self.claims), "-WriteDeadlineUtc", "2020-01-01T00:00:00Z")
        self.assertEqual(out, {"error": "writer_deadline_expired"})
        far = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        code, out, _ = self.run_bridge("xt-save", good, "-FenceId", fence, "-ClaimDirectory", str(self.claims), "-WriteDeadlineUtc", far)
        self.assertEqual(out, {"error": "writer_deadline_invalid"})
        code, out, _ = self.run_bridge("xt-save", good, *self.save_args(fence), switch=False)
        self.assertEqual(out, {"error": "autocount_adapter_disabled"})
        self.assertEqual((self.fake()["gets"], self.fake()["saves"]), (0, 0))

    def test_save_exception_after_the_claim_keeps_vendor_text_inside(self):
        self.set_state(members=[member(1)], save_throws=True)
        code, out, proc, fence = self.save(501, payload(1))
        self.assertEqual((code, out), (1, {"error": "bridge_failed"}))
        self.assertTrue(self.claim(fence).exists())
        self.assertNotIn(b"Fake Member", proc.stdout)

    def test_existing_claim_exits_3_without_a_save(self):
        self.set_state(members=[member(1)])
        fence = "fence-" + f"{601:032x}"
        self.claim(fence).write_text("{}", encoding="ascii")
        code, out, _, _ = self.save(601, payload(1))
        self.assertEqual((code, out), (3, {"error": "fence_already_claimed"}))
        self.assertEqual(self.fake()["saves"], 0)

    def test_member_read_and_refusals(self):
        self.set_state(members=[member(1, member_type=XT)])
        code, out, _ = self.run_bridge("xt-member", {"member_no": fake_no(1), "salt": "1" * 32})
        self.assertEqual(code, 0, out)
        self.assertEqual((out["found"], out["member_type"], out["last_modified_local"], out["server_now_local"]), (True, XT, LM, SERVER_NOW))
        self.assertRegex(out["fields_digest"], r"\Asha256:[0-9a-f]{64}\Z")
        self.assertNotIn("example.com", json.dumps(out))
        self.assertEqual(self.run_bridge("xt-member", {"member_no": fake_no(9), "salt": "1" * 32})[:2], (0, {"found": False, "server_now_local": SERVER_NOW}))
        self.assertEqual(self.run_bridge("xt-member", {"member_no": "bad no", "salt": "1" * 32})[:2], (1, {"error": "member_no_invalid"}))
        self.assertEqual(self.run_bridge("xt-member", {"member_no": fake_no(1), "salt": "x"})[:2], (1, {"error": "xt_request_invalid"}))
        self.assertEqual(self.run_bridge("xt-member", {"member_no": fake_no(1), "salt": "1" * 32, "name": "x"})[:2], (1, {"error": "xt_request_invalid"}))
        self.assertEqual(self.run_bridge("xt-member", {"member_no": fake_no(1), "salt": "1" * 32}, host_mode="unmarked")[:2],
                         (1, {"error": "synthetic_session_marker_missing"}))
        self.assertEqual(self.fake()["saves"], 0)

    def test_python_client_round_trip(self):
        self.set_state(members=[member(1)])
        client = self.client()
        read = client.member(fake_no(1), "1" * 32)
        self.assertEqual((read.found, read.member_type, read.last_modified_local, read.server_now_local), (True, "GUEST", LM, SERVER_NOW))
        deadline = (datetime.now(timezone.utc) + timedelta(seconds=60)).replace(microsecond=0)
        on = client.save(payload(1), move_id="xm-" + "1" * 32, xt_type=XT, deadline=deadline)
        self.assertEqual((on.state, on.code, on.post_last_modified_local), ("DONE", None, "2026-10-01T09:00:01.007"))
        self.assertEqual(client.member(fake_no(1), "1" * 32).member_type, XT)
        off = client.save(payload(1, "off"), move_id="xm-" + "2" * 32, xt_type=XT, deadline=deadline)
        self.assertEqual(off.state, "DONE")
        made = client.save(payload(4, "create"), move_id="xm-" + "3" * 32, xt_type=XT, deadline=deadline)
        self.assertEqual((made.state, made.code), ("DONE", None))
        again = client.save(payload(4, "create"), move_id="xm-" + "4" * 32, xt_type=XT, deadline=deadline)
        self.assertEqual((again.state, again.code), ("SKIPPED", "member_no_taken"))
        self.set_state(members=[member(1)], member_types=["Default", "MEMBER", "GUEST"])
        unknown = client.save(payload(1), move_id="xm-" + "5" * 32, xt_type=XT, deadline=deadline)
        self.assertEqual((unknown.state, unknown.code), ("NOT_WRITTEN", "member_type_unknown"))
        self.set_state(members=[member(1)], save_mutates="Name")
        held = client.save(payload(1), move_id="xm-" + "6" * 32, xt_type=XT, deadline=deadline)
        self.assertEqual((held.state, held.code, held.type_on_record, held.changed_fields), ("HELD", "readback_fields_changed", True, ("Name",)))
        with self.assertRaises(dl.DirectLocalError):
            client.save(payload(1, to_type="MEMBER"), move_id="xm-" + "7" * 32, xt_type=XT, deadline=deadline)  # Python refuses first

    def test_kill_after_save_resolves_by_read_back(self):
        self.set_state(members=[member(3)], hang_after_save_ms=60000)
        slow = self.client(deadline_seconds=30)
        deadline = (datetime.now(timezone.utc) + timedelta(seconds=30)).replace(microsecond=0)
        outcome = slow.save(payload(3, salt="d4" * 16), move_id="xm-" + "f" * 32, xt_type=XT, deadline=deadline)
        self.assertEqual(outcome.state, "UNCERTAIN")
        claim = json.loads((self.claims / ("fence-" + "f" * 32 + ".claim")).read_text(encoding="ascii"))
        now = slow.member(fake_no(3), "d4" * 16)
        self.assertEqual((now.member_type, now.fields_digest), (XT, claim["before_digest"]))
        self.assertEqual(self.fake()["saves"], 1)


def run_direct_offline(operation: str, stdin: dict, *extra: str, temp: Path, host: str = "XB-CI-NOT-THE-VM", switch: bool = True):
    """The real entry point, never able to log in: COMPUTERNAME is not the
    pinned host (or -AcRoot holds no assemblies). No credential env."""

    import os

    ac_root = temp / "no-autocount"
    ac_root.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in ("AC2_PROBE_USER_ID", "AC2_PROBE_PASSWORD", "XB_AC2_USER_ID", "XB_AC2_PASSWORD_ENV_VAR", "XB_AC2_SESSION_FACTORY", "XB_AC2_SYNC_PASSWORD")}
    env["COMPUTERNAME"] = host
    command = [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(BRIDGE),
               "-Operation", operation, *(["-EnableProductionAdapter"] if switch else []), "-AcRoot", str(ac_root), *extra]
    proc = subprocess.run(command, input=(json.dumps(stdin) + "\n").encode("ascii"), capture_output=True, timeout=120, check=False, env=env)
    lines = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    return proc.returncode, (json.loads(lines[-1]) if lines else None)


@unittest.skipUnless(powershell(), "no PowerShell executable available")
class RealEntryOfflineTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-xt-real-"))
        self.addCleanup(shutil.rmtree, self.temp, True)

    def test_without_a_session_source_nothing_runs(self):
        self.assertEqual(run_direct_offline("xt-member", {}, temp=self.temp), (1, {"error": "autocount_real_bridge_disabled"}))
        self.assertEqual(run_direct_offline("xt-member", {}, "-TargetBook", "AED_OTHER", temp=self.temp), (1, {"error": "target_book_not_authorised"}))

    def test_the_real_entry_is_inert_without_the_adapter_switch(self):
        request = {"member_no": fake_no(1), "salt": "1" * 32}
        self.assertEqual(run_direct_offline("xt-member", request, "-TargetBook", LIVE_BOOK, temp=self.temp, host=PINNED_HOST, switch=False),
                         (1, {"error": "autocount_adapter_disabled"}))

    def test_live_book_reaches_the_host_and_assembly_pins_only(self):
        request = {"member_no": fake_no(1), "salt": "1" * 32}
        self.assertEqual(run_direct_offline("xt-member", request, "-TargetBook", LIVE_BOOK, temp=self.temp), (1, {"error": "host_not_authorised"}))
        self.assertEqual(run_direct_offline("xt-member", request, "-TargetBook", LIVE_BOOK, temp=self.temp, host=PINNED_HOST),
                         (1, {"error": "autocount_build_not_qualified"}))


if __name__ == "__main__":
    unittest.main()
