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
import re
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
  // Same member names and signatures as AutoCount 2.2.29.41 (VM probe, 9 Dec 2026).
  public enum TransferFrom { PurchaseRequest, RequestForQuotation, PurchaseOrder, PurchaseInvoice, GoodsReceiveNote, SalesOrder, PurchaseConsignment, PurchaseConsignmentReturn }
  public class FakeDuplicateSupplierDocumentException : Exception {
    public FakeDuplicateSupplierDocumentException() : base("example vendor text that must never leave the bridge") {}
  }
  public class WrongOverloadException : Exception {
    public WrongOverloadException() : base("the bridge called an overload it must not use") {}
  }
  public class FakePI {
    public string CreditorCode { get; set; }
    public DateTime DocDate { get; set; }
    public string SupplierInvoiceNo { get; set; }
    public string Description { get; set; }
    public string DocNo { get; set; }
    public long DocKey { get; set; }
    // No public RefNo2 property: the marker is the RefNo2 column of the master row.
    public DataTable DataTableMaster { get; private set; }
    public DataTable DataTableDetail { get; private set; }
    public string Mode;
    public bool Cancelled;
    public FakePI(string mode) {
      Mode = mode; DocNo = "<<New>>";
      DataTableMaster = new DataTable();
      DataTableMaster.Columns.Add("DocNo", typeof(string));
      if (mode != "no_marker_column") { DataTableMaster.Columns.Add("RefNo2", typeof(string)); }
      DataTableMaster.Rows.Add(DataTableMaster.NewRow());
      DataTableDetail = new DataTable();
      DataTableDetail.Columns.Add("ItemCode", typeof(string));
      DataTableDetail.Columns.Add("UOM", typeof(string));
      DataTableDetail.Columns.Add("Qty", typeof(decimal));
      DataTableDetail.Columns.Add("UnitPrice", typeof(decimal));
      DataTableDetail.Columns.Add("FromDocType", typeof(string));
      DataTableDetail.Columns.Add("FromDocNo", typeof(string));
      DataTableDetail.Columns.Add("FromDocDtlKey", typeof(long));
      DataTableDetail.Columns.Add("PendingTransferredQty", typeof(decimal));
    }
    // AutoCount 2.2 leaves FromDocDtlKey empty until Save (VM proof r8); the fake keeps the link aside and writes it at Save.
    private System.Collections.Generic.List<long> links = new System.Collections.Generic.List<long>();
    public void SetMarker(string value) { DataTableMaster.Rows[0]["RefNo2"] = value; }
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string itemCode, string uom, decimal qty, decimal focQty) {
      throw new WrongOverloadException();
    }
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string itemCode, string uom, decimal qty, decimal focQty, long fromDocDtlKey) {
      if (transferFrom != TransferFrom.PurchaseConsignment || transferFromDocNo != "PC-EX01" || uom != "UNIT" || focQty != 0m) { throw new WrongOverloadException(); }
      DataRow r = DataTableDetail.NewRow();
      r["ItemCode"] = itemCode;
      r["UOM"] = uom;
      r["Qty"] = Mode == "badqty" ? qty + 1 : qty;
      r["UnitPrice"] = Mode == "empty_price" ? (object)DBNull.Value : (fromDocDtlKey == 11 ? 10.00m : 4.50m);
      r["FromDocType"] = "PG";
      r["FromDocNo"] = Mode == "wrong_doc" ? "PC-EX99" : transferFromDocNo;
      r["PendingTransferredQty"] = qty;
      if (Mode == "wrong_key") { r["FromDocDtlKey"] = fromDocDtlKey + 1; }
      links.Add(fromDocDtlKey);
      DataTableDetail.Rows.Add(r);
      if (Mode == "extra_row" && fromDocDtlKey == 12) { DataTableDetail.Rows.Add(DataTableDetail.NewRow()); }
      if (Mode == "header") { CreditorCode = "OTHER"; }
      if (Mode == "marker_reset") { DataTableMaster.Rows[0]["RefNo2"] = DBNull.Value; }
    }
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string packageCode, decimal qty) { throw new WrongOverloadException(); }
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string packageCode, decimal qty, long fromDocDtlKey) { throw new WrongOverloadException(); }
    public void Save() {
      if (Mode == "dup") { throw new FakeDuplicateSupplierDocumentException(); }
      if (Mode == "refused_used") { throw new AutoCount.AppException("Supplier Invoice No. EX-SECRET-0011 already exists (Cancelled document PI-EX77)."); }
      if (Mode == "refused_plain") { throw new AutoCount.AppException("Something else entirely."); }
      for (int i = 0; i < links.Count; i++) { DataTableDetail.Rows[i]["FromDocDtlKey"] = links[i]; }
      DocNo = "PI-EX900"; DocKey = 900;
    }
    public void Save(bool saveAsDraft) { throw new WrongOverloadException(); }
    public void Edit() {}
    public void CancelDocument(string userID) { Cancelled = true; }
  }
  public class OddPI {
    public string CreditorCode { get; set; }
    public DateTime DocDate { get; set; }
    public string SupplierInvoiceNo { get; set; }
    public string Description { get; set; }
    public DataTable DataTableMaster { get; private set; }
    public OddPI() { DataTableMaster = new DataTable(); DataTableMaster.Columns.Add("RefNo2", typeof(string)); DataTableMaster.Rows.Add(DataTableMaster.NewRow()); }
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string itemCode, string uom, decimal qty, decimal focQty, long fromDocDtlKey, bool mystery) { }
  }
  // AutoCount's own number and text types: they take a plain value, and are not one.
  public struct DBNumber {
    private readonly decimal v; private DBNumber(decimal value) { v = value; }
    public static implicit operator DBNumber(decimal value) { return new DBNumber(value); }
    public static implicit operator decimal(DBNumber value) { return value.v; }
  }
  public struct DBText {
    private readonly string v; private DBText(string value) { v = value; }
    public static implicit operator DBText(string value) { return new DBText(value); }
    public static implicit operator string(DBText value) { return value.v; }
    public override string ToString() { return v; }
  }
  // One added line of a purchase invoice (AddDetail). As AutoCount does, setting the item fills in the item's own values.
  public class StockDetail {
    private readonly StockPI doc; private readonly DataRow row;
    public StockDetail(StockPI owner, DataRow newRow) { doc = owner; row = newRow; }
    public DBText ItemCode { set { row["ItemCode"] = (string)value; row["UOM"] = "BOX"; row["Qty"] = 1m; row["UnitPrice"] = 99m; row["TaxCode"] = doc.Mode == "stock_item_tax" ? (object)"ZR" : DBNull.Value; doc.Total(); } }
    public DBText UOM { set { row["UOM"] = (string)value; row["UnitPrice"] = 98m; doc.Total(); } }
    public DBNumber Qty { set { row["Qty"] = (decimal)value; doc.Total(); } }
    public DBNumber UnitPrice { set { row["UnitPrice"] = doc.Mode == "stock_charge_price" ? 7m : (decimal)value; doc.Total(); } }
    public DBText TaxCode { set { row["TaxCode"] = string.IsNullOrEmpty((string)value) ? (object)DBNull.Value : (string)value; doc.Total(); } }
  }
  // A purchase invoice made from goods receipts. Its figures are in the master row, worked out as lines come in.
  public class StockPI {
    public string Mode;
    public DBText CreditorCode { get { return (string)M["CreditorCode"]; } set { M["CreditorCode"] = (string)value; M["CurrencyCode"] = "EUR"; M["CurrencyRate"] = 1.5m; M["InclusiveTax"] = "T"; } }
    public DateTime DocDate { get; set; }
    public DBText SupplierInvoiceNo { get; set; }
    public DBText Description { get; set; }
    public DBText CurrencyCode { set { M["CurrencyCode"] = (string)value; M["CurrencyRate"] = 1.44m; } }
    public DBNumber CurrencyRate { set { M["CurrencyRate"] = (decimal)value; } }
    public bool InclusiveTax { set { M["InclusiveTax"] = value ? "T" : "F"; } }
    public string DocNo { get; set; }
    public long DocKey { get; set; }
    public DataTable DataTableMaster { get; private set; }
    public DataTable DataTableDetail { get; private set; }
    private DataRow M { get { return DataTableMaster.Rows[0]; } }
    public StockPI(string mode) {
      Mode = mode; DocNo = "<<New>>";
      DataTableMaster = new DataTable();
      foreach (string c in new[] { "RefNo2", "CreditorCode", "CurrencyCode", "InclusiveTax" }) { DataTableMaster.Columns.Add(c, typeof(string)); }
      foreach (string c in new[] { "CurrencyRate", "Tax", "FinalTotal" }) { if (mode != "stock_no_figures" || c != "Tax") { DataTableMaster.Columns.Add(c, typeof(decimal)); } }
      DataTableMaster.Rows.Add(DataTableMaster.NewRow());
      DataTableDetail = new DataTable();
      foreach (string c in new[] { "ItemCode", "UOM", "TaxCode", "FromDocType", "FromDocNo" }) { DataTableDetail.Columns.Add(c, typeof(string)); }
      DataTableDetail.Columns.Add("Qty", typeof(decimal)); DataTableDetail.Columns.Add("UnitPrice", typeof(decimal)); DataTableDetail.Columns.Add("FromDocDtlKey", typeof(long));
    }
    public void Total() {
      decimal sum = 0m, tax = 0m; bool inclusive = (string)M["InclusiveTax"] == "T";
      foreach (DataRow r in DataTableDetail.Rows) {
        if (r["Qty"] == DBNull.Value || r["UnitPrice"] == DBNull.Value) { continue; }
        decimal amount = Math.Round((decimal)r["Qty"] * (decimal)r["UnitPrice"], 2, MidpointRounding.AwayFromZero); sum += amount;
        if (r["TaxCode"] != DBNull.Value) { tax += Math.Round(inclusive ? amount * 9m / 109m : amount * 0.09m, 2, MidpointRounding.AwayFromZero); }
      }
      if (Mode == "stock_tax_off") { tax += 0.06m; }
      if (Mode == "stock_tax_within") { tax += 0.05m; }
      if (Mode != "stock_no_figures") { M["Tax"] = tax; }
      M["FinalTotal"] = sum + (inclusive ? 0m : tax) + (Mode == "stock_total_off" ? 0.06m : Mode == "stock_total_within" ? 0.05m : 0m);
    }
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string itemCode, string uom, decimal qty, decimal focQty, long fromDocDtlKey) {
      if (transferFrom != TransferFrom.GoodsReceiveNote || transferFromDocNo != "GR-EX01" || focQty != 0m) { throw new WrongOverloadException(); }
      DataRow r = DataTableDetail.NewRow();
      r["ItemCode"] = itemCode; r["UOM"] = uom; r["Qty"] = qty; r["UnitPrice"] = fromDocDtlKey % 2 == 1 ? 12.5m : 3.25m;
      r["TaxCode"] = Mode.StartsWith("stock_gst") ? (object)"TX" : DBNull.Value;
      r["FromDocType"] = Mode == "stock_not_from_receipt" ? "PO" : "GR"; r["FromDocNo"] = transferFromDocNo;
      DataTableDetail.Rows.Add(r);
      if (Mode == "stock_gst_tick_lost") { M["InclusiveTax"] = "F"; }
      if (Mode == "stock_rate_reset") { M["CurrencyRate"] = 1.36m; }
      if (Mode == "stock_currency_reset") { M["CurrencyCode"] = "EUR"; }
      Total();
    }
    public StockDetail AddDetail() {
      DataRow r = DataTableDetail.NewRow(); DataTableDetail.Rows.Add(r);
      if (Mode == "stock_charge_from_receipt") { r["FromDocType"] = "GR"; }
      return new StockDetail(this, r);
    }
    public void Save() { DocNo = "PI-EX901"; DocKey = 901; }
    public void Save(bool saveAsDraft) { throw new WrongOverloadException(); }
  }
  public class FakeCommand {
    public string Mode;
    public FakeCommand(string mode) { Mode = mode; }
    public object AddNew() {
      if (Mode == "odd") { return new OddPI(); }
      if (Mode.StartsWith("stock_")) { return new StockPI(Mode); }
      if (Mode == "no_doc") { return null; }
      if (Mode == "load_failed") { throw new System.IO.FileLoadException("vendor text", "Example.Dependency, Version=1.2.3.4, Culture=neutral, PublicKeyToken=null", new InvalidOperationException("inner vendor text")); }
      if (Mode == "load_failed_path") { throw new System.IO.FileLoadException("vendor text", "file:///C:/Users/someone/AppData/Example.Dependency.dll"); }
      return new FakePI(Mode);
    }
    public object AddNew(bool suppressFormulaException) { throw new WrongOverloadException(); }
    public void CancelDocument(long docKey, string userID) {
      if (Mode == "cancel_refused") { throw new InvalidOperationException("vendor text"); }
      if (docKey != 900 || userID != "AUTOPOST") { throw new WrongOverloadException(); }
    }
    public void CancelDocument(string docNo, string userID) { throw new WrongOverloadException(); }
    public FakePI Edit(long docKey) { throw new WrongOverloadException(); }
    public FakePI Edit(string docNo) { throw new WrongOverloadException(); }
  }
  public class EditOnlyCommand {
    public FakePI Doc;
    public EditOnlyCommand(string marker) { Doc = new FakePI("ok"); Doc.SetMarker(marker); Doc.DocNo = "PI-EX900"; }
    public FakePI Edit(long docKey) { if (docKey != 900) { throw new WrongOverloadException(); } return Doc; }
    public FakePI Edit(string docNo) { throw new WrongOverloadException(); }
    public FakePI View(long docKey) { throw new WrongOverloadException(); }
  }
}
namespace AutoCount {
  // VM proof r10: AutoCount refused a reposted supplier invoice number at Save with a bare AppException.
  public class AppException : Exception { public AppException(string message) : base(message) {} }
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
             "lines": [{"pc_doc_key": 1, "pc_doc_no": "PC-EX01", "pc_dtl_key": 11, "item_code": "ITEMA01", "uom": "UNIT", "qty": "2", "unit_price": "10.00"},
                       {"pc_doc_key": 1, "pc_doc_no": "PC-EX01", "pc_dtl_key": 12, "item_code": "ITEMB02", "uom": "UNIT", "qty": "5", "unit_price": "4.50"}]}
    value.update(over)
    return value


def stock_payload(figures: dict | None = None, **over) -> dict:
    value = {"book": "AED_TESTINGAPI", "creditor_code": "400-S001", "doc_date": "2027-01-05", "supplier_invoice_no": "EX-70001",
             "ref_no2": ap.marker_for("sb-ex0000000001"), "description": "Supplier invoice (auto)", "from_doc_type": "GR",
             "lines": [{"pc_doc_key": 501, "pc_doc_no": "GR-EX01", "pc_dtl_key": 5011, "item_code": "ITEMS01", "uom": "UNIT", "qty": "4", "unit_price": "12.5"},
                       {"pc_doc_key": 501, "pc_doc_no": "GR-EX01", "pc_dtl_key": 5012, "item_code": "ITEMS02", "uom": "UNIT", "qty": "10", "unit_price": "3.25"}],
             "figures": {"currency": "USD", "rate": "1.35", "inclusive": False, "tax_code": "", "tax_total": "0", "total": "90.5", "limit": "0.05",
                         "charges": [{"item_code": "X-FREIGHT", "uom": "UNIT", "amount": "8"}], **(figures or {})}}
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

    def direct(self, *extra: str, stdin: str = "\n", env: dict | None = None) -> tuple[int, dict]:
        args = [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(BRIDGE), *extra]
        proc = subprocess.run(args, input=stdin.encode("utf-8"), capture_output=True, timeout=180, check=False,
                              env={"SystemRoot": "C:\\Windows", "PATH": "", "TEMP": str(self.temp), "TMP": str(self.temp), **(env or {})})
        self.last_stderr = proc.stderr.decode("utf-8", "replace")
        lines = [ln for ln in proc.stdout.decode("utf-8", "replace").splitlines() if ln.strip().startswith("{")]
        self.assertTrue(lines, f"exit {proc.returncode}: " + proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace"))
        return proc.returncode, json.loads(lines[-1])

    def claim(self) -> Path:
        return self.claims / (self.fence + ".claim")

    def test_post_maps_parameters_by_name_checks_lines_then_saves(self):
        # The fake has AutoCount's four PartialTransfer overloads; every one but the
        # (TransferFrom, docNo, itemCode, uom, qty, focQty, fromDocDtlKey) overload throws.
        # The marker is written to and read back from the master row (no RefNo2 property).
        # As on AutoCount 2.2 (VM proof r8), each transferred row's FromDocDtlKey is empty until Save:
        # rows are matched to plan lines in order, and the poster proves the PC line link by SQL after Save.
        code, out = self.harness("ok", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out), (0, {"ok": True, "doc_no": "PI-EX900", "doc_key": 900}))
        self.assertTrue(self.claim().exists())

    def test_marker_lost_in_the_master_row_stops_before_save(self):
        code, out = self.harness("marker_reset", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out["error"]), (1, "transfer_changed_header"))
        self.assertFalse(self.claim().exists())

    def test_no_marker_column_stops_before_any_transfer(self):
        code, out = self.harness("no_marker_column", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out["error"], out["stage"]), (1, "sdk_surface_master_unknown", "before_save"))
        self.assertFalse(self.claim().exists())

    def test_wrong_transferred_qty_stops_before_save(self):
        code, out = self.harness("badqty", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out), (1, {"error": "transfer_result_mismatch", "stage": "before_save", "step": "Bridge.CheckTransfer",
                                           "check_field": "Qty", "check_problem": "differs", "check_line": "1"}))
        self.assertFalse(self.claim().exists())

    def test_a_transfer_mismatch_names_the_field_and_plan_line_or_the_row_counts(self):
        # VM proof r7: HELD transfer_result_mismatch at Bridge.CheckTransfer with nothing saying which check failed.
        mismatch = {"error": "transfer_result_mismatch", "stage": "before_save", "step": "Bridge.CheckTransfer"}
        # a source key, when there is one, must be the planned PC line; the row must come from the planned PC
        code, out = self.harness("wrong_key", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out), (1, dict(mismatch, check_field="FromDocDtlKey", check_problem="differs", check_line="1")))
        code, out = self.harness("wrong_doc", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out), (1, dict(mismatch, check_field="FromDocNo", check_problem="differs", check_line="1")))
        # every planned line arrived, plus one more row: the counts, checked after the lines
        code, out = self.harness("extra_row", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out), (1, dict(mismatch, check_field="row_count", check_problem="differs", rows_found="3", rows_expected="2")))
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

    def test_an_autocount_refusal_carries_fixed_hint_names_never_its_message(self):
        # VM proof r10: C7 was refused at Save with a bare AutoCount.AppException, so the cause had to be inferred.
        code, out = self.harness("refused_used", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out), (1, {"error": "ac2_refused_other", "stage": "save", "step": "PurchaseInvoice.Save",
                                           "exception_type": "AutoCount.AppException", "call": "PurchaseInvoice.Save",
                                           "refusal_hints": "supplier_invoice_no,duplicate,cancelled"}))
        for text in ("SECRET", "0011", "PI-EX77", "exists"):
            self.assertNotIn(text, json.dumps(out))
        # a message that matches no hint says so, still without its text (a new fence: the refusal left its claim)
        self.fence = "fence-" + "d" * 32
        code, out = self.harness("refused_plain", "post", request(self.fence, post_payload()))
        self.assertEqual((out["error"], out["refusal_hints"]), ("ac2_refused_other", "none"))
        self.assertNotIn("Something", json.dumps(out))
        # a call failure that is not an AutoCount refusal carries no hints
        self.fence = "fence-" + "e" * 32
        _code, out = self.harness("dup", "post", request(self.fence, post_payload()))
        self.assertNotIn("refusal_hints", out)

    def test_assembly_load_failure_names_the_call_and_assembly_only(self):
        # VM proof r4: FileLoadException before Save, and the call and assembly were unknown.
        code, out = self.harness("load_failed", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out), (1, {"error": "ac2_call_failed", "stage": "before_save", "step": "PurchaseInvoiceCommand.AddNew",
                                           "exception_type": "System.IO.FileLoadException",
                                           "call": "PurchaseInvoiceCommand.AddNew", "load_exception_type": "System.IO.FileLoadException",
                                           "assembly": "Example.Dependency, Version=1.2.3.4", "hresult": "0x80131621",
                                           "inner_exception_type": "System.InvalidOperationException"}))
        self.assertFalse(self.claim().exists())
        # A path is cut to its file name: a folder could hold a Windows user name.
        _code, out = self.harness("load_failed_path", "post", request(self.fence, post_payload()))
        self.assertEqual(out["assembly"], "Example.Dependency.dll")
        self.assertNotIn("someone", json.dumps(out))
        self.assertNotIn("vendor text", json.dumps(out))

    def test_an_error_that_is_not_a_code_names_its_step_type_and_line(self):
        # VM proof r6: an error outside every wrapped call answered only {"error": "bridge_failed", "stage": "before_save"}.
        code, out = self.harness("no_doc", "post", request(self.fence, post_payload()))
        source = BRIDGE.read_text(encoding="utf-8").splitlines()
        line = next(i for i, text in enumerate(source, 1) if text.strip() == "Set-XbApHeader -Doc $doc -Request $Request")
        self.assertEqual((code, out), (1, {"error": "bridge_failed", "stage": "before_save", "step": "PurchaseInvoiceCommand.AddNew",
                                           "exception_type": "System.Management.Automation.ParameterBindingValidationException",
                                           "at": f"ac2_ap_poster_bridge.ps1:{line}"}))
        self.assertFalse(self.claim().exists())

    def test_an_empty_detail_cell_is_a_mismatch_not_an_unnamed_failure(self):
        code, out = self.harness("empty_price", "post", request(self.fence, post_payload()))
        self.assertEqual((code, out), (1, {"error": "transfer_result_mismatch", "stage": "before_save", "step": "Bridge.CheckTransfer",
                                           "check_field": "UnitPrice", "check_problem": "empty", "check_line": "1"}))
        self.assertFalse(self.claim().exists())

    def test_transfer_preview_shows_the_rows_and_the_check_without_a_claim(self):
        stdin = {"assembly_pins": {}, "payload": post_payload()}
        code, out = self.harness("ok", "preview", stdin)
        # VM proof r8's shape: FromDocDtlKey empty before Save, everything else as planned. That is ok now.
        row = {"from_doc_type": "PG", "from_doc_dtl_key": None, "plan_line": None, "empty": ["FromDocDtlKey"],
               "filled": ["FromDocType", "FromDocNo", "PendingTransferredQty"]}
        self.assertEqual((code, out), (0, {"ok": True, "header_ok": True, "problem": None, "rows_expected": 2, "rows_found": 2,
                                           "source_columns": ["FromDocType", "FromDocNo", "FromDocDtlKey", "PendingTransferredQty"],
                                           "rows": [dict(row, row=1, item_last3="A01", qty="2", unit_price="10", numbers={"PendingTransferredQty": "2"}),
                                                    dict(row, row=2, item_last3="B02", qty="5", unit_price="4.5", numbers={"PendingTransferredQty": "5"})]}))
        code, out = self.harness("extra_row", "preview", stdin)
        self.assertEqual((code, out["ok"], out["problem"], out["rows_found"]),
                         (0, False, {"check_field": "row_count", "check_problem": "differs", "rows_found": "3", "rows_expected": "2"}, 3))
        self.assertEqual(out["rows"][2], {"row": 3, "item_last3": "", "qty": None, "unit_price": None, "from_doc_type": None, "from_doc_dtl_key": None,
                                          "plan_line": None, "empty": ["ItemCode", "Qty", "UnitPrice", "FromDocType", "FromDocNo", "FromDocDtlKey"],
                                          "filled": [], "numbers": {}})
        code, out = self.harness("header", "preview", stdin)
        self.assertEqual((code, out["ok"], out["header_ok"], out["problem"]), (0, False, False, None))
        self.assertEqual(list(self.claims.iterdir()), [])
        # the request is a post payload, checked as a post's is
        self.assertEqual(self.harness("ok", "preview", {"assembly_pins": {}, "payload": post_payload(from_doc_type="PO")})[1]["error"], "post_request_invalid")
        self.assertEqual(self.harness("ok", "preview", {"assembly_pins": {}})[1]["error"], "bridge_request_invalid")

    def test_an_invoice_of_400_lines_is_saved_and_one_more_is_refused(self):
        # The supplier invoices staff keyed have up to 264 lines. The bridge and the engine hold the same limit.
        line = post_payload()["lines"][1]
        code, out = self.harness("ok", "post", request(self.fence, post_payload(lines=[line] * ap.MAX_LINES)))
        self.assertEqual((ap.MAX_LINES, code, out.get("ok")), (400, 0, True), out)
        self.fence = "fence-" + "b" * 32
        code, out = self.harness("ok", "post", request(self.fence, post_payload(lines=[line] * (ap.MAX_LINES + 1))))
        self.assertEqual((code, out["error"]), (1, "post_request_invalid"))
        self.assertFalse(self.claim().exists())

    def test_a_stock_bill_is_made_from_its_receipt_lines_with_its_own_figures(self):
        # The stand-in fills in the supplier's currency, rate and GST tick, and the item's price and unit, as AutoCount does: the bill's values must win.
        code, out = self.harness("stock_ok", "post", request(self.fence, stock_payload()))
        self.assertEqual((code, out), (0, {"ok": True, "doc_no": "PI-EX901", "doc_key": 901}))
        self.assertTrue(self.claim().exists())
        row = {"plan_line": None, "from_doc_dtl_key": None, "filled": ["FromDocType", "FromDocNo"], "numbers": {}, "from_doc_type": "GR", "empty": ["FromDocDtlKey"]}
        charge = dict(row, from_doc_type=None, filled=[], empty=["FromDocType", "FromDocNo", "FromDocDtlKey"])
        code, out = self.harness("stock_item_tax", "preview", {"assembly_pins": {}, "payload": stock_payload()})
        self.assertEqual((code, out), (0, {
            "ok": True, "header_ok": True, "problem": None, "rows_expected": 3, "rows_found": 3, "source_columns": ["FromDocType", "FromDocNo", "FromDocDtlKey"],
            "rows": [dict(row, row=1, item_last3="S01", qty="4", unit_price="12.5"), dict(row, row=2, item_last3="S02", qty="10", unit_price="3.25"),
                     dict(charge, row=3, item_last3="GHT", qty="1", unit_price="8")],
            "figures": {"CurrencyCode": "USD", "CurrencyRate": "1.35", "InclusiveTax": "F", "Tax": "0", "FinalTotal": "90.5"}}))
        self.assertEqual(ap.preview_report(out)["figures"], out["figures"])

    def test_a_stock_bill_with_gst_included_or_added(self):
        for figures, seen in (({"inclusive": True, "tax_code": "TX", "tax_total": "7.47"}, ("T", "7.47", "90.5")),
                              ({"tax_code": "TX", "tax_total": "8.15", "total": "98.65"}, ("F", "8.15", "98.65"))):
            with self.subTest(figures=figures):
                _code, out = self.harness("stock_gst", "preview", {"assembly_pins": {}, "payload": stock_payload(figures)})
                self.assertEqual((out["ok"], out["problem"]), (True, None))
                self.assertEqual(tuple(out["figures"][name] for name in ("InclusiveTax", "Tax", "FinalTotal")), seen)

    def test_a_stock_bill_that_autocount_makes_differently_is_never_saved(self):
        gst = {"inclusive": True, "tax_code": "TX", "tax_total": "7.47"}
        cases = [("stock_gst_tick_lost", gst, "InclusiveTax", None), ("stock_rate_reset", {}, "CurrencyRate", None), ("stock_currency_reset", {}, "CurrencyCode", None),
                 ("stock_tax_off", {}, "Tax", None), ("stock_total_off", {}, "FinalTotal", None), ("stock_tax_within", {}, "Tax", None),
                 ("stock_gst", {}, "TaxCode", "1"), ("stock_ok", gst, "TaxCode", "1"), ("stock_not_from_receipt", {}, "FromDocType", "1"),
                 ("stock_charge_price", {}, "UnitPrice", "3"), ("stock_charge_from_receipt", {}, "FromDocType", "3"), ("stock_ok", {"total": "90.56"}, "FinalTotal", None)]
        for mode, figures, field, line in cases:
            with self.subTest(mode=mode, field=field):
                code, out = self.harness(mode, "post", request(self.fence, stock_payload(figures)))
                want = {"error": "transfer_result_mismatch", "stage": "before_save", "step": "Bridge.CheckTransfer", "check_field": field, "check_problem": "differs"}
                self.assertEqual((code, out), (1, {**want, **({"check_line": line} if line else {})}))
                self.assertEqual(ap.bridge_detail(out).get("check_field"), field)
                self.assertFalse(self.claim().exists())
        # exactly at the limit is within it, and a table without the figures is no reason to guess
        self.assertEqual(self.harness("stock_total_within", "post", request(self.fence, stock_payload()))[0], 0)
        self.fence = "fence-" + "b" * 32
        self.assertEqual(self.harness("stock_no_figures", "post", request(self.fence, stock_payload()))[1]["error"], "sdk_surface_figures_unknown")
        self.assertFalse(self.claim().exists())

    def test_the_bridge_takes_as_many_charges_as_the_poster_reads(self):
        charge = {"item_code": "X-FREIGHT", "uom": "UNIT", "amount": "8"}
        payload = stock_payload({"charges": [charge] * ap.MAX_CHARGES, "total": str(82.5 + 8 * ap.MAX_CHARGES)})
        self.assertEqual(self.harness("stock_ok", "post", request(self.fence, payload))[0], 0)

    def test_a_malformed_stock_request_is_refused(self):
        charge = {"item_code": "X-FREIGHT", "uom": "UNIT", "amount": "8"}
        without = {k: v for k, v in stock_payload().items() if k != "figures"}
        cases = [without, {**post_payload(), "figures": stock_payload()["figures"]}, stock_payload(figures=None, from_doc_type="PO"), stock_payload({"x": 1}),
                 stock_payload({"tax_code": "ZR"}), stock_payload({"currency": "usd"}), stock_payload({"rate": "0"}), stock_payload({"rate": "-1"}),
                 stock_payload({"inclusive": "false"}), stock_payload({"total": "0"}), stock_payload({"limit": "5.01"}), stock_payload({"tax_total": "-1"}),
                 stock_payload({"charges": [dict(charge, amount="-8")]}), stock_payload({"charges": [dict(charge, item_code=" ")]}),
                 stock_payload({"charges": [charge] * (ap.MAX_CHARGES + 1)}), stock_payload({"charges": [dict(charge, x=1)]})]
        for number, payload in enumerate(cases):
            with self.subTest(case=number):
                code, out = self.harness("stock_ok", "post", request(self.fence, payload))
                self.assertEqual((code, out["error"]), (1, "post_request_invalid"))
                self.assertFalse(self.claim().exists())

    def test_the_bridge_only_ever_opens_a_purchase_invoice(self):
        # It must never make or change an order, a receipt or a stock document, and never write SQL.
        source = "".join((BRIDGE.parent / name).read_text(encoding="utf-8") for name in (BRIDGE.name, "ac2_bridge_common.ps1"))
        self.assertEqual(set(re.findall(r"AutoCount\.[A-Za-z.]*Command\b", source)), {"AutoCount.Invoicing.Purchase.PurchaseInvoice.PurchaseInvoiceCommand"})
        self.assertEqual(set(re.findall(r'-CallName "([A-Za-z.]+)"', source)),
                         {"PurchaseInvoiceCommand." + name for name in ("Create", "AddNew", "Edit", "CancelDocument")}
                         | {"PurchaseInvoice." + name for name in ("SetHeader", "SetMarker", "PartialTransfer", "AddDetail", "SetCharge", "Save", "CancelDocument")})
        self.assertIsNone(re.search(r"\b(INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|MERGE\s+INTO|ExecuteNonQuery|SqlCommand)\b", source, re.I))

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
            ("no uom", lambda: self.harness("ok", "post", request(self.fence, post_payload(
                lines=[dict(post_payload()["lines"][0], uom=" ")]))), "post_request_invalid"),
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
        # CancelDocument(long docKey, string userID) and (string docNo, string userID) both
        # exist; only the docKey overload is called (the other throws in the fake).
        payload = {"book": "AED_TESTINGAPI", "doc_key": 900, "doc_no": "PI-EX900", "ref_no2": ap.marker_for("consign-ex000001")}
        code, out = self.harness("ok", "cancel", request(self.fence, payload))
        self.assertEqual((code, out), (0, {"ok": True, "route": "command"}))
        self.assertTrue(self.claim().exists())

    def test_cancel_refused_is_a_code(self):
        payload = {"book": "AED_TESTINGAPI", "doc_key": 900, "doc_no": "PI-EX900", "ref_no2": ap.marker_for("consign-ex000001")}
        code, out = self.harness("cancel_refused", "cancel", request(self.fence, payload))
        self.assertEqual((code, out["error"], out["exception_type"]), (1, "ac2_call_failed", "System.InvalidOperationException"))

    def test_cancel_by_document_route_checks_the_marker(self):
        # Edit(long docKey) is picked over Edit(string docNo); the marker is read from the master row.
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

    def build_stand_in(self, *, master: bool) -> Path:
        """Stand-in DLLs with AutoCount 2.2.29.41's type names and member
        signatures as the VM probe listed them (never real AutoCount)."""

        root = self.temp / ("ac-master" if master else "ac-no-master")
        root.mkdir()
        build = self.temp / "build.ps1"
        build.write_text(PROBE_BUILD, encoding="utf-8")
        args = [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(build), "-Root", str(root)]
        if master:
            args.append("-WithMaster")
        proc = subprocess.run(args, capture_output=True, timeout=180, check=False)
        self.assertEqual(proc.returncode, 0, proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace"))
        return root

    def test_probe_resolves_the_real_overloads_and_reports_them(self):
        code, out = self.direct("-Operation", "probe", "-AcRoot", str(self.build_stand_in(master=True)))
        self.assertEqual(code, 0, out)
        self.assertTrue(out["supported"], out)
        self.assertEqual(sorted(out["assembly_sha256"]), sorted(ap.BRIDGE_ASSEMBLIES))
        self.assertTrue(all(ap.SHA_RE.match(v) for v in out["assembly_sha256"].values()))
        self.assertEqual(out["shapes"], {"transfer": True, "save": True, "details": True, "master": True, "document_cancel": True,
                                         "create": True, "command_cancel": True, "edit": True})
        resolved = out["resolved"]
        self.assertEqual(resolved["transfer"], "PurchaseDocument.PartialTransfer(AutoCount.Invoicing.Purchase.TransferFrom transferFrom, "
                         "System.String transferFromDocNo, System.String itemCode, System.String uom, System.Decimal qty, System.Decimal focQty, "
                         "System.Int64 fromDocDtlKey)")
        self.assertEqual(resolved["transfer_from"], "PurchaseConsignment")
        self.assertEqual(resolved["command_cancel"], "InvoicingCommonCommand.CancelDocument(System.Int64 docKey, System.String userID)")
        self.assertEqual(resolved["edit"], "PurchaseInvoiceCommand.Edit(System.Int64 docKey)")
        self.assertEqual(resolved["document_cancel"], "InvoicingDocument.CancelDocument(System.String userID)")
        self.assertEqual(resolved["save"], "InvoicingDocument.Save()")
        self.assertEqual(resolved["master"], "InvoicingDocument.DataTableMaster : System.Data.DataTable")
        self.assertIsNone(resolved["refno2_property"])
        # what a stock bill needs on top; `supported` stays about consignment
        self.assertEqual(out["stock"], {"supported": True, "transfer_from": "GoodsReceiveNote", "header_missing": [], "charge_line_missing": []})

    def build_real_stand_in(self) -> Path:
        """A stand-in AutoCount folder for the bridge's REAL session path
        (login through the member adapter, pins, book check, post). Its
        Invoicing assembly was built against a strong-named dependency 1.0.0.0
        while the folder holds 2.0.0.0, as AutoCount's own binding redirects
        expect; and it references one assembly the folder does not have."""

        root, work = self.temp / "ac-real", self.temp / "ac-real-build"
        build = self.temp / "build_real.ps1"
        build.write_text(REAL_BUILD, encoding="utf-8")
        proc = subprocess.run([powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(build),
                               "-Root", str(root), "-Work", str(work)], capture_output=True, timeout=180, check=False)
        self.assertEqual(proc.returncode, 0, proc.stdout.decode("utf-8", "replace") + proc.stderr.decode("utf-8", "replace"))
        return root

    def real_env(self) -> dict:
        return {"XB_AC2_SERVER_NAME": "example-server", "XB_AC2_DATABASE_NAME": "AED_TESTINGAPI",
                "XB_AC2_USER_ID": "AUTOPOST", "XB_AC2_PASSWORD_ENV_VAR": "XB_AP_TEST_SECRET", "XB_AP_TEST_SECRET": "example-only"}

    def test_real_session_posts_through_redirects_and_a_missing_optional_assembly(self):
        # VM proof r4 stopped on a FileLoadException inside a call before Save: in
        # powershell.exe no binding redirect applies. VM proof r5 then died of a
        # stack overflow (0xC00000FD): after AutoCount's login set its own UI
        # culture, a load the folder cannot serve (CefSharp.Core.Runtime there,
        # XbApGone here) ran a PowerShell resolve handler, whose resource lookup
        # failed to bind and ran it again. This runs in a child process, so the
        # old bridge's crash fails the test instead of killing it.
        root = self.build_real_stand_in()
        pins = {name: ap.sha256_hex((root / name).read_bytes()) for name in ap.BRIDGE_ASSEMBLIES}
        stdin = dict(request(self.fence, post_payload()), assembly_pins=pins)
        code, out = self.direct("-Operation", "post", "-EnableProductionAdapter", "-TargetBook", "AED_TESTINGAPI", "-FenceId", self.fence,
                                "-ClaimDirectory", str(self.claims), "-WriteDeadlineUtc", self.deadline(), "-AcRoot", str(root),
                                stdin=json.dumps(stdin) + "\n", env=self.real_env())
        self.assertEqual((code, out), (0, {"ok": True, "doc_no": "PI-EX900", "doc_key": 900}))
        self.assertTrue(self.claim().exists())
        steps = [ln[7:] for ln in self.last_stderr.splitlines() if ln.startswith("XBSTEP ")]
        self.assertEqual(steps, ["Bridge.Pins", "Bridge.Resolver", "Bridge.Login", "Bridge.BookCheck", "Bridge.CommandType",
                                 "PurchaseInvoiceCommand.Create", "PurchaseInvoiceCommand.AddNew", "PurchaseInvoice.SetHeader",
                                 "Bridge.TransferShape", "PurchaseInvoice.PartialTransfer", "Bridge.TransferShape", "PurchaseInvoice.PartialTransfer",
                                 "Bridge.CheckTransfer", "PurchaseInvoice.Save"])
        self.assertNotIn("example-only", self.last_stderr)

    def test_a_refused_login_answers_the_login_failure_code_at_bridge_login_before_any_claim(self):
        # G0 plan 15 Dec (4.1): the poster treats exactly this answer as `ac2_login_refused` and tries the same
        # approval or undo again at night. The stand-in's UserSession.Login returns false for a wrong password,
        # as AutoCount does for a full licence, a wrong password or an inactive user; the member adapter turns
        # that into its one login-failure code.
        root = self.build_real_stand_in()
        pins = {name: ap.sha256_hex((root / name).read_bytes()) for name in ap.BRIDGE_ASSEMBLIES}
        env = dict(self.real_env(), XB_AP_TEST_SECRET="example-refused")
        cancel = {"book": "AED_TESTINGAPI", "doc_key": 900, "doc_no": "PI-EX900", "ref_no2": ap.marker_for("consign-ex000001")}
        for operation, body in (("post", post_payload()), ("cancel", cancel)):
            with self.subTest(operation=operation):
                stdin = dict(request(self.fence, body), assembly_pins=pins)
                code, out = self.direct("-Operation", operation, "-EnableProductionAdapter", "-TargetBook", "AED_TESTINGAPI", "-FenceId", self.fence,
                                        "-ClaimDirectory", str(self.claims), "-WriteDeadlineUtc", self.deadline(), "-AcRoot", str(root),
                                        stdin=json.dumps(stdin) + "\n", env=env)
                self.assertEqual((code, out), (1, {"error": "autocount_session_initialization_failed", "stage": "before_save", "step": "Bridge.Login"}))
                steps = [ln[7:] for ln in self.last_stderr.splitlines() if ln.startswith("XBSTEP ")]
                self.assertEqual(steps, ["Bridge.Pins", "Bridge.Resolver", "Bridge.Login"], "nothing after the login: no AddNew, no cancel")
                self.assertEqual(list(self.claims.iterdir()), [], "no claim file")
                self.assertNotIn("example-refused", self.last_stderr)
                self.assertTrue(ap.is_login_refusal(ap.error_answer(out, self.last_stderr.encode("utf-8"))))

    def test_session_smoke_reaches_create_and_finds_the_post_calls_without_writing(self):
        # The read-only check the VM can run without a write approval.
        root = self.build_real_stand_in()
        pins = {name: ap.sha256_hex((root / name).read_bytes()) for name in ap.BRIDGE_ASSEMBLIES}
        smoke = ("-Operation", "smoke", "-TargetBook", "AED_TESTINGAPI", "-AcRoot", str(root))
        code, out = self.direct(*smoke, stdin=json.dumps({"assembly_pins": pins}) + "\n", env=self.real_env())
        self.assertEqual((code, out), (0, {"ok": True, "command": True, "transfer": True, "save": True}))
        steps = [ln[7:] for ln in self.last_stderr.splitlines() if ln.startswith("XBSTEP ")]
        self.assertEqual(steps, ["Bridge.Pins", "Bridge.Resolver", "Bridge.Login", "Bridge.BookCheck", "Bridge.CommandType",
                                 "PurchaseInvoiceCommand.Create", "Bridge.SmokeShapes"])
        self.assertEqual(list(self.claims.iterdir()), [])
        self.assertNotIn("example-only", self.last_stderr)
        # a failing step is named
        bad = dict(pins, **{"AutoCount.dll": "0" * 64})
        code, out = self.direct(*smoke, stdin=json.dumps({"assembly_pins": bad}) + "\n", env=self.real_env())
        self.assertEqual((code, out), (1, {"error": "autocount_build_not_qualified", "stage": "before_save", "step": "Bridge.Pins"}))
        # gates: the test book (or the live book with -LiveOk) only, a real session only, exactly the pins key
        self.assertEqual(self.direct("-Operation", "smoke", "-AcRoot", str(root))[1]["error"], "autocount_real_bridge_disabled")
        self.assertEqual(self.direct("-Operation", "smoke", "-TargetBook", "AED_STAGINGAPI", "-AcRoot", str(root))[1]["error"], "target_book_not_allowed")
        self.assertEqual(self.direct(*smoke, stdin=json.dumps({"assembly_pins": pins, "x": 1}) + "\n")[1]["error"], "bridge_request_invalid")

    def test_real_transfer_preview_runs_a_posts_steps_up_to_the_check_and_never_saves(self):
        root = self.build_real_stand_in()
        pins = {name: ap.sha256_hex((root / name).read_bytes()) for name in ap.BRIDGE_ASSEMBLIES}
        stdin = json.dumps({"assembly_pins": pins, "payload": post_payload()}) + "\n"
        preview = ("-Operation", "preview", "-AcRoot", str(root))
        code, out = self.direct(*preview, "-TargetBook", "AED_TESTINGAPI", stdin=stdin, env=self.real_env())
        # VM proof r8's shape: the source key is empty before Save, and the preview is still ok
        self.assertEqual((code, out["ok"], out["rows_found"], [r["empty"] for r in out["rows"]]), (0, True, 2, [["FromDocDtlKey"], ["FromDocDtlKey"]]))
        steps = [ln[7:] for ln in self.last_stderr.splitlines() if ln.startswith("XBSTEP ")]
        self.assertEqual(steps, ["Bridge.Pins", "Bridge.Resolver", "Bridge.Login", "Bridge.BookCheck", "Bridge.CommandType",
                                 "PurchaseInvoiceCommand.Create", "PurchaseInvoiceCommand.AddNew", "PurchaseInvoice.SetHeader",
                                 "Bridge.TransferShape", "PurchaseInvoice.PartialTransfer", "Bridge.TransferShape", "PurchaseInvoice.PartialTransfer",
                                 "Bridge.CheckTransfer", "Bridge.PreviewDone"])
        self.assertNotIn("example-only", self.last_stderr)
        # the test book only: never the live book, never -LiveOk, never a payload for another book
        self.assertEqual(self.direct(*preview, stdin=stdin)[1]["error"], "autocount_real_bridge_disabled")
        self.assertEqual(self.direct(*preview, "-TargetBook", "AED_XBOUNDARIES", "-LiveOk", stdin=stdin)[1]["error"], "preview_test_book_only")
        self.assertEqual(self.direct(*preview, "-TargetBook", "AED_TESTINGAPI", "-LiveOk", stdin=stdin)[1]["error"], "preview_test_book_only")
        other = json.dumps({"assembly_pins": pins, "payload": post_payload(book="AED_STAGINGAPI")}) + "\n"
        self.assertEqual(self.direct(*preview, "-TargetBook", "AED_TESTINGAPI", stdin=other, env=self.real_env())[1]["error"], "target_book_not_allowed")

    def test_probe_reports_dependencies_that_will_not_load(self):
        code, out = self.direct("-Operation", "probe", "-AcRoot", str(self.build_real_stand_in()), )
        self.assertEqual(code, 0, out)
        deps = out["dependencies"]
        self.assertTrue(deps["complete"])
        # The 1.0.0.0 reference is served by the folder's 2.0.0.0 and the CefSharp one from x64\ or x86\;
        # only the absent assembly fails.
        # this stand-in has no currency, rate, tick or added line: consignment is supported, stock bills are not
        self.assertEqual((out["supported"], out["stock"]), (True, {"supported": False, "transfer_from": "GoodsReceiveNote",
                                                                   "header_missing": ["CurrencyCode", "CurrencyRate", "InclusiveTax"], "charge_line_missing": ["AddDetail"]}))
        self.assertEqual(deps["failed"], [{"load_exception_type": "System.IO.FileNotFoundException", "assembly": "XbApGone, Version=0.0.0.0",
                                           "hresult": "0x80070002", "requested": "XbApGone, Version=0.0.0.0"}])
        self.assertGreaterEqual(deps["checked"], 2)

    def test_probe_without_a_master_table_is_not_supported(self):
        code, out = self.direct("-Operation", "probe", "-AcRoot", str(self.build_stand_in(master=False)))
        self.assertEqual(code, 0, out)
        self.assertFalse(out["supported"])
        self.assertFalse(out["shapes"]["master"])
        self.assertIsNone(out["resolved"]["master"])


PROBE_BUILD = r"""
param([string]$Root, [switch]$WithMaster)
$ErrorActionPreference = "Stop"
$core = Join-Path $Root "AutoCount.dll"
Add-Type -OutputAssembly $core -TypeDefinition 'namespace AutoCount.Authentication { public class UserSession {} } namespace AutoCount.Data { public class DBSetting {} }'
$master = $(if ($WithMaster) { 'public DataTable DataTableMaster { get { return null; } }' } else { '' })
$invoicing = @'
using System;
using System.Data;
namespace AutoCount.Invoicing {
  public class InvoicingDocument {
    public string DocNo { get; set; }
    public long DocKey { get; set; }
    public DateTime DocDate { get; set; }
    public string Description { get; set; }
    public DataTable DataTableDetail { get { return null; } }
    MASTER
    public void CancelDocument(string userID) {}
    public void Edit() {}
    public void Save() {}
    public void Save(bool saveAsDraft) {}
  }
  public enum FullTransferOption { A, B }
  public class InvoicingCommonCommand {
    public void CancelDocument(long docKey, string userID) {}
    public void CancelDocument(string docNo, string userID) {}
  }
  public class PurchaseCommonCommand : InvoicingCommonCommand {}
  public class PurchaseWithStockCommonCommand : PurchaseCommonCommand {}
}
namespace AutoCount.Invoicing.Purchase {
  public enum TransferFrom { PurchaseRequest, RequestForQuotation, PurchaseOrder, PurchaseInvoice, GoodsReceiveNote, SalesOrder, PurchaseConsignment, PurchaseConsignmentReturn }
  public class PurchaseDocument : AutoCount.Invoicing.InvoicingDocument {
    public string CreditorCode { get; set; }
    public string SupplierInvoiceNo { get; set; }
    public string CurrencyCode { get; set; }
    public decimal CurrencyRate { get; set; }
    public bool InclusiveTax { get; set; }
    public void AddPartialTransferRow(DataRow newRow, DataRow fromRow) {}
    public void FullTransfer(string[] fromDocNos, TransferFrom transferFrom, AutoCount.Invoicing.FullTransferOption transferOption) {}
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string itemCode, string uom, decimal qty, decimal focQty) {}
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string itemCode, string uom, decimal qty, decimal focQty, long fromDocDtlKey) {}
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string packageCode, decimal qty) {}
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string packageCode, decimal qty, long fromDocDtlKey) {}
  }
  public class PurchaseWithStockDocument : PurchaseDocument {}
}
'@
Add-Type -OutputAssembly (Join-Path $Root "AutoCount.Invoicing.dll") -TypeDefinition $invoicing.Replace("MASTER", $master) -ReferencedAssemblies System.Data, System.Xml
$purchase = @'
namespace AutoCount.Invoicing.Purchase.PurchaseInvoice {
  public class PurchaseInvoiceDetail {
    public string ItemCode { get; set; }
    public string UOM { get; set; }
    public decimal Qty { get; set; }
    public decimal UnitPrice { get; set; }
    public string TaxCode { get; set; }
  }
  public class PurchaseInvoice : AutoCount.Invoicing.Purchase.PurchaseWithStockDocument {
    public PurchaseInvoiceDetail AddDetail() { return null; }
  }
  public class PurchaseInvoiceCommand : AutoCount.Invoicing.PurchaseWithStockCommonCommand {
    public static PurchaseInvoiceCommand Create(AutoCount.Authentication.UserSession userSession, AutoCount.Data.DBSetting dbSetting) { return null; }
    public PurchaseInvoice AddNew() { return null; }
    public PurchaseInvoice AddNew(bool suppressFormulaException) { return null; }
    public PurchaseInvoice Edit(long docKey) { return null; }
    public PurchaseInvoice Edit(string docNo) { return null; }
    public PurchaseInvoice View(long docKey) { return null; }
    public PurchaseInvoice View(string docNo) { return null; }
  }
}
'@
Add-Type -OutputAssembly (Join-Path $Root "AutoCount.Purchase.dll") -TypeDefinition $purchase -ReferencedAssemblies $core, (Join-Path $Root "AutoCount.Invoicing.dll"), System.Data, System.Xml
"""


REAL_BUILD = r"""
param([string]$Root, [string]$Work)
$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force $Root, $Work | Out-Null
$csp = [System.Security.Cryptography.CspParameters]::new()
$csp.KeyNumber = 2
$csp.Flags = [System.Security.Cryptography.CspProviderFlags]::CreateEphemeralKey
$snk = Join-Path $Work "key.snk"
[System.IO.File]::WriteAllBytes($snk, [System.Security.Cryptography.RSACryptoServiceProvider]::new(1024, $csp).ExportCspBlob($true))
function Build-XbApStandIn {
    # Compiled to disk only, never loaded here.
    param([string]$Out, [string]$Source, [string[]]$References = @(), [switch]$Signed)
    $cp = [System.CodeDom.Compiler.CompilerParameters]::new()
    $cp.OutputAssembly = $Out
    $cp.GenerateInMemory = $false
    foreach ($r in @("System.dll", "System.Data.dll", "System.Xml.dll") + $References) { [void]$cp.ReferencedAssemblies.Add($r) }
    if ($Signed) { $cp.CompilerOptions = '/keyfile:"' + $snk + '"' }
    $result = [Microsoft.CSharp.CSharpCodeProvider]::new().CompileAssemblyFromSource($cp, $Source)
    if ($result.Errors.HasErrors) { throw (($result.Errors | ForEach-Object { $_.ToString() }) -join "`n") }
}
$dep = '[assembly: System.Reflection.AssemblyVersion("VERSION")] namespace XbApDep { public static class Marker { public static string Tag() { return "dep"; } } }'
Build-XbApStandIn -Out (Join-Path $Work "XbApDep.dll") -Source $dep.Replace("VERSION", "1.0.0.0") -Signed
Build-XbApStandIn -Out (Join-Path $Root "XbApDep.dll") -Source $dep.Replace("VERSION", "2.0.0.0") -Signed
Build-XbApStandIn -Out (Join-Path $Work "XbApGone.dll") -Source 'namespace XbApGone { public static class Thing { public static string Name() { return "gone"; } } }'
Build-XbApStandIn -Out (Join-Path $Root "AutoCount.dll") -Source @'
namespace AutoCount.Data {
  public class DBSetting {
    public string Database;
    public static DBSetting CreateAutoCountDefaultDBSetting(string server, string database) { DBSetting s = new DBSetting(); s.Database = database; return s; }
    public object ExecuteScalar(string sql, object[] args) { return sql == "SELECT DB_NAME()" ? Database : null; }
  }
}
namespace AutoCount.Authentication {
  public class UserSession {
    public UserSession(AutoCount.Data.DBSetting dbSetting) {}
    public static void Authenticate(AutoCount.Data.DBSetting dbSetting, string userID, string password) {}
    // AutoCount sets its own UI culture at login (VM proof r5 crashed after it).
    public bool Login(string userID, string password) { System.Threading.Thread.CurrentThread.CurrentUICulture = new System.Globalization.CultureInfo("en-SG"); return userID == "AUTOPOST" && password == "example-only"; }
    public void SetAsCurrent() {}
  }
}
'@
foreach ($name in "Accounting", "ImportExport", "Tools") {
    Build-XbApStandIn -Out (Join-Path $Root "AutoCount.$name.dll") -Source "namespace AutoCount.$name { public class Placeholder {} }"
}
# A per-CPU assembly kept only in x64\ or x86\, as CefSharp.Core.Runtime is in AutoCount's folder.
$cpu = Join-Path $Root $(if ([Environment]::Is64BitProcess) { "x64" } else { "x86" })
New-Item -ItemType Directory -Force $cpu | Out-Null
Build-XbApStandIn -Out (Join-Path $cpu "CefSharp.XbApRuntime.dll") -Source 'namespace CefSharp.XbApRuntime { public static class Probe { public static string Name() { return "cpu"; } } }'
Build-XbApStandIn -Out (Join-Path $Root "AutoCount.Invoicing.dll") -References (Join-Path $Work "XbApDep.dll"), (Join-Path $Work "XbApGone.dll"), (Join-Path $cpu "CefSharp.XbApRuntime.dll") -Source @'
using System;
using System.Data;
namespace AutoCount.Invoicing {
  public class InvoicingDocument {
    public string DocNo { get; set; }
    public long DocKey { get; set; }
    public DateTime DocDate { get; set; }
    public string Description { get; set; }
    public DataTable DataTableMaster { get; private set; }
    public DataTable DataTableDetail { get; private set; }
    public InvoicingDocument() {
      DocNo = "<<New>>";
      DataTableMaster = new DataTable();
      DataTableMaster.Columns.Add("RefNo2", typeof(string));
      DataTableMaster.Rows.Add(DataTableMaster.NewRow());
      DataTableDetail = new DataTable();
      foreach (string c in new[] { "ItemCode", "UOM", "FromDocType", "FromDocNo" }) { DataTableDetail.Columns.Add(c, typeof(string)); }
      DataTableDetail.Columns.Add("Qty", typeof(decimal));
      DataTableDetail.Columns.Add("UnitPrice", typeof(decimal));
      DataTableDetail.Columns.Add("FromDocDtlKey", typeof(long));
    }
    public void CancelDocument(string userID) {}
    // As AutoCount 2.2 (VM proof r8): FromDocDtlKey stays empty until Save.
    protected System.Collections.Generic.List<long> links = new System.Collections.Generic.List<long>();
    public void Save() { for (int i = 0; i < links.Count; i++) { DataTableDetail.Rows[i]["FromDocDtlKey"] = links[i]; } DocNo = "PI-EX900"; DocKey = 900; }
    public void Save(bool saveAsDraft) { throw new InvalidOperationException(); }
    [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.NoInlining)]
    protected static string Optional() { return XbApGone.Thing.Name(); }
  }
  public class InvoicingCommonCommand {
    public void CancelDocument(long docKey, string userID) {}
    public void CancelDocument(string docNo, string userID) { throw new InvalidOperationException(); }
  }
  public class PurchaseWithStockCommonCommand : InvoicingCommonCommand {}
}
namespace AutoCount.Invoicing.Purchase {
  public enum TransferFrom { PurchaseRequest, RequestForQuotation, PurchaseOrder, PurchaseInvoice, GoodsReceiveNote, SalesOrder, PurchaseConsignment, PurchaseConsignmentReturn }
  public class PurchaseDocument : AutoCount.Invoicing.InvoicingDocument {
    public string CreditorCode { get; set; }
    public string SupplierInvoiceNo { get; set; }
    public void PartialTransfer(TransferFrom transferFrom, string transferFromDocNo, string itemCode, string uom, decimal qty, decimal focQty, long fromDocDtlKey) {
      // Needs XbApDep 1.0.0.0; the folder has 2.0.0.0 (a binding redirect in AutoCount's own app).
      if (XbApDep.Marker.Tag() != "dep" || CefSharp.XbApRuntime.Probe.Name() != "cpu" || transferFrom != TransferFrom.PurchaseConsignment) { throw new InvalidOperationException(); }
      // An optional component the folder does not hold (as CefSharp.Core.Runtime on the VM). With no PowerShell
      // handler left in the chain its load fails as FileNotFoundException, which vendor code would catch; a
      // scriptblock handler still registered (the member adapter's) turns it into a FileLoadException or a crash.
      try { Optional(); } catch (System.IO.FileNotFoundException) {}
      DataRow r = DataTableDetail.NewRow();
      r["ItemCode"] = itemCode; r["UOM"] = uom; r["Qty"] = qty; r["FromDocType"] = "PG"; r["FromDocNo"] = transferFromDocNo; links.Add(fromDocDtlKey);
      r["UnitPrice"] = fromDocDtlKey == 11 ? 10.00m : 4.50m;
      DataTableDetail.Rows.Add(r);
    }
  }
  public class PurchaseWithStockDocument : PurchaseDocument {}
}
'@
Build-XbApStandIn -Out (Join-Path $Root "AutoCount.Purchase.dll") -References (Join-Path $Root "AutoCount.dll"), (Join-Path $Root "AutoCount.Invoicing.dll") -Source @'
namespace AutoCount.Invoicing.Purchase.PurchaseInvoice {
  public class PurchaseInvoice : AutoCount.Invoicing.Purchase.PurchaseWithStockDocument {}
  public class PurchaseInvoiceCommand : AutoCount.Invoicing.PurchaseWithStockCommonCommand {
    public static PurchaseInvoiceCommand Create(AutoCount.Authentication.UserSession userSession, AutoCount.Data.DBSetting dbSetting) { return new PurchaseInvoiceCommand(); }
    public PurchaseInvoice AddNew() { return new PurchaseInvoice(); }
    public PurchaseInvoice Edit(long docKey) { return null; }
  }
}
'@
"""


if __name__ == "__main__":
    unittest.main()
