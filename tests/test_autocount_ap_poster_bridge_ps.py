"""AutoCount AP poster bridge (#117 G1-AP2) under Windows PowerShell 5.1.

The AutoCount SDK is replaced by small compiled C# fakes (never an AutoCount
type: the bridge refuses those in synthetic mode). Proves the gate order
(switch, book, fence, deadline, digest), the parameter-name call mapping,
the check of transferred lines BEFORE Save, the claim file, vendor errors as
fixed codes, and both cancel routes. Fake data only.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "autocount-ap-poster"))

import xb_ap_poster as ap  # noqa: E402

BRIDGE = ROOT / "autocount-ap-poster" / "ac2_ap_poster_bridge.ps1"

FAKES = r"""
using System;
using System.Data;
namespace XbApFake {
  public class FakeDuplicateSupplierDocumentException : Exception {
    public FakeDuplicateSupplierDocumentException() : base("example vendor text that must never leave the bridge") {}
  }
  public class FakePI {
    public string CreditorCode { get; set; }
    public DateTime DocDate { get; set; }
    public string SupplierInvoiceNo { get; set; }
    public string RefNo2 { get; set; }
    public string Description { get; set; }
    public string DocNo { get; set; }
    public long DocKey { get; set; }
    public DataTable DataTableDetail { get; private set; }
    public string Mode;
    public bool Cancelled;
    public FakePI(string mode) {
      Mode = mode; DocNo = "<<New>>";
      DataTableDetail = new DataTable();
      DataTableDetail.Columns.Add("ItemCode", typeof(string));
      DataTableDetail.Columns.Add("Qty", typeof(decimal));
      DataTableDetail.Columns.Add("UnitPrice", typeof(decimal));
      DataTableDetail.Columns.Add("FromDocType", typeof(string));
      DataTableDetail.Columns.Add("FromDocDtlKey", typeof(long));
    }
    public void PartialTransfer(string fromDocType, long fromDocKey, long fromDtlKey, decimal qty, decimal focQty) {
      DataRow r = DataTableDetail.NewRow();
      r["ItemCode"] = fromDtlKey == 11 ? "ITEMA01" : "ITEMB02";
      r["Qty"] = Mode == "badqty" ? qty + 1 : qty;
      r["UnitPrice"] = fromDtlKey == 11 ? 10.00m : 4.50m;
      r["FromDocType"] = fromDocType;
      r["FromDocDtlKey"] = fromDtlKey;
      DataTableDetail.Rows.Add(r);
      if (Mode == "header") { CreditorCode = "OTHER"; }
    }
    public void Save() {
      if (Mode == "dup") { throw new FakeDuplicateSupplierDocumentException(); }
      DocNo = "PI-EX900"; DocKey = 900;
    }
    public void CancelDocument(string userID) { Cancelled = true; }
  }
  public class OddPI {
    public string CreditorCode { get; set; }
    public DateTime DocDate { get; set; }
    public string SupplierInvoiceNo { get; set; }
    public string RefNo2 { get; set; }
    public string Description { get; set; }
    public void PartialTransfer(string fromDocType, long fromDocKey, long fromDtlKey, decimal qty, decimal focQty, bool mystery) { }
  }
  public class FakeCommand {
    public string Mode;
    public FakeCommand(string mode) { Mode = mode; }
    public object AddNew() { if (Mode == "odd") { return new OddPI(); } return new FakePI(Mode); }
    public void CancelDocument(long docKey, string userID) { if (Mode == "cancel_refused") { throw new InvalidOperationException("vendor text"); } }
  }
  public class EditOnlyCommand {
    public FakePI Doc;
    public EditOnlyCommand(string marker) { Doc = new FakePI("ok"); Doc.RefNo2 = marker; Doc.DocNo = "PI-EX900"; }
    public FakePI Edit(string docNo) { return Doc; }
  }
}
"""

HARNESS = r"""
param([string]$Mode, [string]$Operation, [string]$FenceId, [string]$ClaimDirectory, [string]$WriteDeadlineUtc, [string]$Bridge, [string]$Fakes, [string]$Marker)
Add-Type -TypeDefinition ([System.IO.File]::ReadAllText($Fakes)) -ReferencedAssemblies System.Data, System.Xml
if ($Mode -eq "edit_only") { $command = New-Object XbApFake.EditOnlyCommand -ArgumentList $Marker } else { $command = New-Object XbApFake.FakeCommand -ArgumentList $Mode }
$factory = { [pscustomobject]@{ XbApPosterSyntheticFake = ($Mode -ne "unmarked"); Command = $command; UserId = "AUTOPOST" } }.GetNewClosure()
& $Bridge -Operation $Operation -EnableProductionAdapter -FenceId $FenceId -ClaimDirectory $ClaimDirectory -WriteDeadlineUtc $WriteDeadlineUtc -SessionFactory $factory
exit $LASTEXITCODE
"""


def powershell() -> str | None:
    found = shutil.which("powershell")
    # CI sets XB_AP_BRIDGE_TESTS_REQUIRED so a runner without Windows PowerShell fails instead of skipping.
    if not found and os.environ.get("XB_AP_BRIDGE_TESTS_REQUIRED") == "1":
        raise RuntimeError("Windows PowerShell 5.1 is required for the bridge tests")
    return found


def post_payload(**over) -> dict:
    value = {"book": "AED_TESTINGAPI", "creditor_code": "400-X001", "doc_date": "2027-01-05", "supplier_invoice_no": "INV-EX-0001",
             "ref_no2": ap.marker_for("consign-ex000001"), "description": "Consignment invoice (auto)", "from_doc_type": "PG",
             "lines": [{"pc_doc_key": 1, "pc_doc_no": "PC-EX01", "pc_dtl_key": 11, "item_code": "ITEMA01", "qty": "2", "unit_price": "10.00"},
                       {"pc_doc_key": 1, "pc_doc_no": "PC-EX01", "pc_dtl_key": 12, "item_code": "ITEMB02", "qty": "5", "unit_price": "4.50"}]}
    value.update(over)
    return value


def request(fence: str, payload: dict, *, tamper: bool = False) -> dict:
    canonical = ap.canonical_bytes(payload).decode("utf-8")
    salt = "0" * 32
    digest = "sha256:" + ap.sha256_hex((salt + ":" + canonical).encode("utf-8"))
    if tamper:
        digest = "sha256:" + "f" * 64
    return {"fence_id": fence, "payload_canonical": canonical, "payload_digest": digest, "digest_salt": salt, "assembly_pins": {}}


@unittest.skipUnless(powershell(), "Windows PowerShell 5.1 is not installed")
class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="xb-ap-bridge-ps-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        (self.temp / "fakes.cs").write_text(FAKES, encoding="utf-8")
        (self.temp / "harness.ps1").write_text(HARNESS, encoding="utf-8")
        self.claims = self.temp / "claims"
        self.claims.mkdir()
        self.fence = "fence-" + "a" * 32

    def deadline(self, minutes=5) -> str:
        return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def harness(self, mode: str, operation: str, stdin: dict | None, *, deadline: str | None = None) -> tuple[int, dict]:
        args = [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.temp / "harness.ps1"),
                "-Mode", mode, "-Operation", operation, "-FenceId", self.fence, "-ClaimDirectory", str(self.claims),
                "-WriteDeadlineUtc", deadline or self.deadline(), "-Bridge", str(BRIDGE), "-Fakes", str(self.temp / "fakes.cs"),
                "-Marker", ap.marker_for("consign-ex000001")]
        body = (json.dumps(stdin) + "\n") if stdin is not None else "\n"
        proc = subprocess.run(args, input=body.encode("utf-8"), capture_output=True, timeout=180, check=False)
        out = proc.stdout.decode("utf-8", "replace")
        lines = [ln for ln in out.splitlines() if ln.strip().startswith("{")]
        self.assertTrue(lines, out + proc.stderr.decode("utf-8", "replace"))
        return proc.returncode, json.loads(lines[-1])

    def direct(self, *extra: str, stdin: str = "\n") -> tuple[int, dict]:
        args = [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(BRIDGE), *extra]
        proc = subprocess.run(args, input=stdin.encode("utf-8"), capture_output=True, timeout=180, check=False, env={"SystemRoot": "C:\\Windows", "PATH": ""})
        lines = [ln for ln in proc.stdout.decode("utf-8", "replace").splitlines() if ln.strip().startswith("{")]
        return proc.returncode, json.loads(lines[-1])

    def claim(self) -> Path:
        return self.claims / (self.fence + ".claim")

    def test_post_maps_parameters_by_name_checks_lines_then_saves(self):
        code, out = self.harness("ok", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out), (0, {"ok": True, "doc_no": "PI-EX900", "doc_key": 900}))
        self.assertTrue(self.claim().exists())

    def test_wrong_transferred_qty_stops_before_save(self):
        code, out = self.harness("badqty", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out["error"], out["stage"]), (1, "transfer_result_mismatch", "before_save"))
        self.assertFalse(self.claim().exists())

    def test_transfer_that_changes_the_header_stops_before_save(self):
        code, out = self.harness("header", "post", request(self.fence, post_payload()))
        self.assertEqual(out["error"], "transfer_changed_header")
        self.assertFalse(self.claim().exists())

    def test_unknown_transfer_overload_is_never_called(self):
        code, out = self.harness("odd", "post", request(self.fence, post_payload()))
        self.assertEqual(out["error"], "sdk_surface_transfer_unknown")
        self.assertFalse(self.claim().exists())

    def test_vendor_save_error_is_a_code_and_type_name_only(self):
        code, out = self.harness("dup", "post", request(self.fence, post_payload()))
        self.assertEqual((out["error"], out["stage"], out["exception_type"]), ("ac2_call_failed", "save", "XbApFake.FakeDuplicateSupplierDocumentException"))
        self.assertNotIn("example vendor text", json.dumps(out))
        self.assertTrue(self.claim().exists())

    def test_existing_claim_exits_3_without_save(self):
        self.claim().write_text("", encoding="ascii")
        code, out = self.harness("ok", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out["error"]), (3, "fence_already_claimed"))

    def test_gate_refusals(self):
        cases = [
            ("digest", lambda: self.harness("ok", "post", request(self.fence, post_payload(), tamper=True)), "payload_digest_mismatch"),
            ("fence", lambda: self.harness("ok", "post", request("fence-" + "b" * 32, post_payload())), "fence_binding_mismatch"),
            ("deadline", lambda: self.harness("ok", "post", request(self.fence, post_payload()), deadline="2020-01-01T00:00:00Z"), "writer_deadline_expired"),
            ("payload book", lambda: self.harness("ok", "post", request(self.fence, post_payload(book="AED_STAGINGAPI"))), "target_book_not_allowed"),
            ("live book", lambda: self.harness("ok", "post", request(self.fence, post_payload(book="AED_XBOUNDARIES"))), "target_book_not_allowed"),
            ("marker", lambda: self.harness("ok", "post", request(self.fence, post_payload(ref_no2="MANUAL"))), "post_request_invalid"),
            ("doc type", lambda: self.harness("ok", "post", request(self.fence, post_payload(from_doc_type="PO"))), "post_request_invalid"),
            ("extra key", lambda: self.harness("ok", "post", request(self.fence, {**post_payload(), "x": 1})), "post_request_invalid"),
            ("unmarked", lambda: self.harness("unmarked", "post", request(self.fence, post_payload())), "synthetic_session_marker_missing"),
        ]
        for name, call, code in cases:
            with self.subTest(name=name):
                _exit, out = call()
                self.assertEqual(out["error"], code)
                self.assertFalse(self.claim().exists())

    def test_real_mode_book_and_switch_refusals_before_stdin(self):
        base = ["-Operation", "post", "-FenceId", self.fence, "-ClaimDirectory", str(self.claims), "-WriteDeadlineUtc", self.deadline()]
        self.assertEqual(self.direct(*base, "-TargetBook", "AED_TESTINGAPI")[1]["error"], "autocount_adapter_disabled")
        self.assertEqual(self.direct(*base, "-EnableProductionAdapter")[1]["error"], "autocount_real_bridge_disabled")
        self.assertEqual(self.direct(*base, "-EnableProductionAdapter", "-TargetBook", "AED_XBOUNDARIES")[1]["error"], "target_book_not_allowed")
        self.assertEqual(self.direct(*base, "-EnableProductionAdapter", "-TargetBook", "AED_STAGINGAPI")[1]["error"], "target_book_not_allowed")
        # with -LiveOk the live book passes the book gate and stops at the next one (no environment, no session)
        stdin = json.dumps(request(self.fence, post_payload(book="AED_XBOUNDARIES"))) + "\n"
        out = self.direct(*base, "-EnableProductionAdapter", "-TargetBook", "AED_XBOUNDARIES", "-LiveOk", stdin=stdin)[1]
        self.assertEqual(out["error"], "book_environment_mismatch")

    def test_cancel_by_command_route(self):
        payload = {"book": "AED_TESTINGAPI", "doc_key": 900, "doc_no": "PI-EX900", "ref_no2": ap.marker_for("consign-ex000001")}
        code, out = self.harness("ok", "cancel", request(self.fence, payload))
        self.assertEqual((code, out), (0, {"ok": True, "route": "command"}))
        self.assertTrue(self.claim().exists())

    def test_cancel_refused_is_a_code(self):
        payload = {"book": "AED_TESTINGAPI", "doc_key": 900, "doc_no": "PI-EX900", "ref_no2": ap.marker_for("consign-ex000001")}
        code, out = self.harness("cancel_refused", "cancel", request(self.fence, payload))
        self.assertEqual((code, out["error"], out["exception_type"]), (1, "ac2_call_failed", "System.InvalidOperationException"))

    def test_cancel_by_document_route_checks_the_marker(self):
        payload = {"book": "AED_TESTINGAPI", "doc_key": 900, "doc_no": "PI-EX900", "ref_no2": ap.marker_for("consign-ex000001")}
        code, out = self.harness("edit_only", "cancel", request(self.fence, payload))
        self.assertEqual((code, out), (0, {"ok": True, "route": "document"}))
        other = dict(payload, ref_no2=ap.marker_for("consign-ex000002"))
        self.fence = "fence-" + "c" * 32
        code, out = self.harness("edit_only", "cancel", request(self.fence, other))
        self.assertEqual(out["error"], "cancel_not_our_pi")
        self.assertFalse(self.claim().exists())

    def test_probe_without_autocount_reports_missing_assembly(self):
        code, out = self.direct("-Operation", "probe", "-AcRoot", str(self.temp))
        self.assertEqual((code, out["error"]), (1, "autocount_assembly_missing"))

    def test_probe_reads_a_stand_in_sdk(self):
        """Stand-in DLLs with AutoCount's type names (never real AutoCount)."""

        root = self.temp / "ac"
        root.mkdir()
        build = self.temp / "build.ps1"
        build.write_text(PROBE_BUILD, encoding="utf-8")
        proc = subprocess.run([powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(build), "-Root", str(root)],
                              capture_output=True, timeout=180, check=False)
        self.assertEqual(proc.returncode, 0, proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace"))
        code, out = self.direct("-Operation", "probe", "-AcRoot", str(root))
        self.assertEqual(code, 0, out)
        self.assertTrue(out["supported"], out)
        self.assertEqual(sorted(out["assembly_sha256"]), sorted(ap.BRIDGE_ASSEMBLIES))
        self.assertTrue(all(ap.SHA_RE.match(v) for v in out["assembly_sha256"].values()))
        methods = out["types"]["AutoCount.Invoicing.Purchase.PurchaseInvoice.PurchaseInvoice"]["methods"]
        self.assertIn("PurchaseInvoice.PartialTransfer(System.String fromDocType, System.Int64 fromDocKey, System.Int64 fromDtlKey, System.Decimal qty, "
                      "System.Decimal focQty)", methods)


PROBE_BUILD = r"""
param([string]$Root)
$ErrorActionPreference = "Stop"
$core = Join-Path $Root "AutoCount.dll"
Add-Type -OutputAssembly $core -TypeDefinition 'namespace AutoCount.Authentication { public class UserSession {} } namespace AutoCount.Data { public class DBSetting {} }'
Add-Type -OutputAssembly (Join-Path $Root "AutoCount.Invoicing.dll") -TypeDefinition 'namespace AutoCount.Invoicing { public class Marker {} }'
$purchase = @'
using System;
using System.Data;
namespace AutoCount.Invoicing.Purchase.PurchaseInvoice {
  public class PurchaseInvoice {
    public string CreditorCode { get; set; }
    public DateTime DocDate { get; set; }
    public string SupplierInvoiceNo { get; set; }
    public string RefNo2 { get; set; }
    public string Description { get; set; }
    public string DocNo { get; set; }
    public long DocKey { get; set; }
    public DataTable DataTableDetail { get { return null; } }
    public void PartialTransfer(string fromDocType, long fromDocKey, long fromDtlKey, decimal qty, decimal focQty) {}
    public void Save() {}
  }
  public class PurchaseInvoiceCommand {
    public static PurchaseInvoiceCommand Create(AutoCount.Authentication.UserSession userSession, AutoCount.Data.DBSetting dbSetting) { return null; }
    public PurchaseInvoice AddNew() { return null; }
    public void CancelDocument(long docKey, string userID) {}
  }
}
'@
Add-Type -OutputAssembly (Join-Path $Root "AutoCount.Purchase.dll") -TypeDefinition $purchase -ReferencedAssemblies $core, System.Data, System.Xml
"""


if __name__ == "__main__":
    unittest.main()
