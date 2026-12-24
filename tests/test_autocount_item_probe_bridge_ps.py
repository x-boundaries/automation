"""AutoCount item probe bridge (#546 A1) under Windows PowerShell 5.1.

The AutoCount folder is replaced by compiled stand-in DLLs, so the real bridge runs its real path: pins, login
through the member adapter, book check, reflection over the item types, the claim file and SaveData. The
stand-in keeps items as small files, which the SQLite book reads back through the probe's own SQL texts, so the
engine, the bridge and the read-back run together. Fake data only; no AutoCount, no server.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _item_probe_support as support  # noqa: E402
from _item_probe_support import ROOT, USER, Book, ap, ip  # noqa: E402

BRIDGE = ROOT / "autocount-item-probe" / "ac2_item_probe_bridge.ps1"
CODE = "XBPROBE-20270110100005"
REAL_CODE = "ITEMA01-EX"
ITEM_FILE = "AutoCount.Accounting.dll"  # the only stand-in file that holds the item types
FILES = ("AutoCount.dll", "AutoCount.Stock.dll", "AutoCount.StockMaint.dll", ITEM_FILE)


def powershell() -> str | None:
    found = shutil.which("powershell")
    # CI sets XB_ITEM_PROBE_TESTS_REQUIRED so a runner without Windows PowerShell fails instead of skipping.
    if not found and os.environ.get("XB_ITEM_PROBE_TESTS_REQUIRED") == "1":
        raise RuntimeError("Windows PowerShell 5.1 is required for the bridge tests")
    return found


@unittest.skipUnless(powershell(), "Windows PowerShell 5.1 is not installed")
class ItemBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = Path(tempfile.mkdtemp(prefix="xb-item-standin-"))
        cls.addClassCleanup(shutil.rmtree, cls.shared, True)
        script = cls.shared / "build.ps1"
        script.write_text(STAND_IN, encoding="utf-8")
        proc = subprocess.run([powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                               "-Root", str(cls.shared)], capture_output=True, timeout=180, check=False)
        if proc.returncode != 0:
            raise AssertionError((proc.stdout + proc.stderr).decode("utf-8", "replace"))

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xb-item-bridge-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.claims, self.store = self.tmp / "claims", self.tmp / "store"
        self.claims.mkdir()
        self.store.mkdir()
        self.fence = "fence-" + "a" * 32

    def root(self, name="full") -> Path:
        return self.shared / name

    def pins(self, name="full") -> dict:
        return {n: ap.sha256_hex((self.root(name) / n).read_bytes()) for n in ip.ASSEMBLIES}

    def env(self, mode="", **over) -> dict:
        # Without its module cache every Windows PowerShell start scans all installed modules again (12 s on a CI runner).
        cache = {n: os.environ[n] for n in ("LOCALAPPDATA", "ProgramFiles", "PSModuleAnalysisCachePath") if n in os.environ}
        return {**cache, "SystemRoot": "C:\\Windows", "PATH": "", "TEMP": str(self.tmp), "TMP": str(self.tmp), "XB_ITEM_FAKE_STORE": str(self.store),
                "XB_ITEM_FAKE_MODE": mode, **over}

    # the whole probe ------------------------------------------------------

    def probe(self, *args: str, mode="", root="full", password="example-only", pins=None) -> tuple[int, dict, Book]:
        book = Book(store=self.store)
        self.addCleanup(book.conn.close)
        raw = support.settings(self.tmp, ac2={"assembly_root": str(self.root(root)), "assembly_pins": pins or self.pins(root), "bridge_timeout_seconds": 120})
        path = self.tmp / "settings.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = ip.main([*args, "--settings", str(path)], cred_read=lambda _target: (USER, password),
                           reader_factory=lambda s: ip.ItemReader(s, connect=lambda _conn: book),
                           bridge_factory=lambda s, c: ip.ItemBridge(s, c, environ=self.env(mode)))
        self.assertNotIn("vendor text", out.getvalue())
        self.assertNotIn(password, out.getvalue())
        return code, json.loads(out.getvalue().strip().splitlines()[-1]), book

    def test_a_full_run_proves_every_field_through_the_real_bridge(self):
        code, out, book = self.probe("run", "--write")
        self.assertEqual((code, out["ok"], out["item_left"], book.codes()), (0, True, "none", []), out)
        facts = out["facts"]
        self.assertEqual({n: f["outcome"] for n, f in facts["fields"].items()}, {**{n: "proved" for n in ip.FIELDS}, "Rate": "default"})
        routes = {n: f["set"] for n, f in facts["fields"].items()}
        self.assertEqual({n: routes[n] for n in ("UDF_StockColour", "UDF_UOM_AutoSync", "UOM", "Price", "Cost", "BarCode")},
                         {"UDF_StockColour": "udf:StockColour", "UDF_UOM_AutoSync": "udf:AutoSync", "UOM": "property:Uom",
                          "Price": "property:StandardSellingPrice", "Cost": "property:StandardCost", "BarCode": "property:BarCode"})
        self.assertEqual(facts["duplicate"], {"outcome": "refused", "refusal": {"code": "ac2_refused_other", "exception_type": "AutoCount.AppException",
                                                                               "call": "ItemDataAccess.SaveData", "hints": "duplicate,item_code"}})
        required = facts["required_fields"]
        self.assertEqual((required["outcome"], required["accepted_with"]), ("accepted", ["ItemCode", "Description", "ItemGroup"]))
        self.assertEqual(required["tries"][0]["refusal"]["hints"], "required,item_group")

    def test_when_delete_is_refused_the_item_ends_inactive(self):
        code, out, book = self.probe("run", "--write", mode="no_delete")
        self.assertEqual((code, out["ok"], out["item_left"], len(book.codes())), (2, False, "inactive", 1), out)
        self.assertEqual(out["facts"]["cleanup"]["delete"]["refusal"], {"code": "ac2_refused_other", "exception_type": "AutoCount.AppException",
                                                                        "call": "ItemDataAccess.Delete", "hints": "in_use"})

    def test_a_build_without_the_members_says_so_field_by_field(self):
        code, out, book = self.probe("run", "--write", root="bare")
        self.assertEqual((code, out["ok"]), (2, False), out)
        fields = out["facts"]["fields"]
        self.assertEqual({n: fields[n] for n in ("BarCode", "UDF_StockColour", "UDF_UOM_AutoSync")},
                         {n: {"outcome": "not_set", "set": "no_member"} for n in ("BarCode", "UDF_StockColour", "UDF_UOM_AutoSync")})
        self.assertEqual(fields["LeadTime"], {"outcome": "not_set", "set": "read_only"})
        self.assertEqual(out["facts"]["duplicate"]["outcome"], "refused")
        # no Delete call in that build: made inactive instead
        self.assertEqual((out["facts"]["cleanup"]["delete"]["refusal"], out["item_left"]), ({"code": "sdk_no_delete_call"}, "inactive"))
        self.assertEqual(len(book.codes()), 1)

    def test_a_field_autocount_refuses_does_not_hide_the_others(self):
        code, out, _book = self.probe("run", "--write", mode="udf_refused")
        self.assertEqual((code, out["facts"]["not_proved"]), (2, ["UDF_StockSize"]), out)
        self.assertEqual(out["facts"]["fields"]["UDF_StockSize"], {"outcome": "not_set", "set": "refused", "refusal": {
            "code": "ac2_call_failed", "exception_type": "System.ArgumentException", "call": "Item.UDF_StockSize", "hints": "too_long"}})

    def test_a_book_that_guards_only_barcodes_is_not_called_refused(self):
        code, out, book = self.probe("run", "--write", mode="barcode_only")
        self.assertEqual((code, out["facts"]["duplicate"], book.codes()), (2, {"outcome": "saved_over_the_first"}, []), out)

    def test_a_missing_value_the_database_refuses_still_names_the_needed_fields(self):
        code, out, _book = self.probe("run", "--write", mode="null_refused")
        required = out["facts"]["required_fields"]
        self.assertEqual((code, required["outcome"], required["accepted_with"]), (0, "accepted", ["ItemCode", "Description", "ItemGroup"]), out)
        self.assertEqual(required["tries"][0]["refusal"], {"code": "ac2_call_failed", "exception_type": "System.Data.NoNullAllowedException",
                                                           "call": "ItemDataAccess.SaveData", "hints": "required,item_group"})

    def test_an_item_that_does_not_hold_the_fake_code_is_never_saved(self):
        code, out, _book = self.probe("run", "--write", mode="own_code")
        self.assertEqual((code, out["facts"]["create"]["error"], out["item_left"], list(self.store.iterdir())), (2, "item_not_ours", "none", []), out)
        code, out, _book = self.probe("run", "--write", mode="code_refused")
        self.assertEqual((code, out["facts"]["create"]["refusal"]["call"], list(self.store.iterdir())), (2, "Item.ItemCode", []), out)

    def test_a_refused_login_or_a_wrong_dll_writes_nothing(self):
        code, out, book = self.probe("run", "--write", password="example-wrong")
        self.assertEqual((code, out["facts"]["create"]["error"], out["item_left"], book.codes()), (2, "ac2_login_refused", "none", []))
        code, out, book = self.probe("run", "--write", pins={**self.pins(), ITEM_FILE: "0" * 64})
        self.assertEqual((code, out["facts"]["create"]["error"], out["facts"]["create"]["step"]), (2, "autocount_build_not_qualified", "Bridge.Pins"))
        self.assertEqual((book.codes(), list((self.tmp / "state" / "claims").iterdir())), ([], []))

    def test_members_lists_the_hashes_calls_and_field_members_without_a_login(self):
        code, out, _book = self.probe("members")
        self.assertEqual((code, out["supported"], out["assembly_sha256"]), (0, True, self.pins()), out)
        self.assertEqual(out["fields"]["UDF_UOM_AutoSync"], "udf:AutoSync")
        self.assertEqual(out["calls"]["Delete"], "ItemDataAccess.Delete(System.String itemCode)")
        self.assertIn("BarCode : System.String", out["members"][2]["properties"])
        _code, out, _book = self.probe("members", root="bare")
        self.assertEqual((out["fields"]["BarCode"], out["calls"]["Delete"]), ("no_member", None))

    def test_the_item_class_is_found_in_the_one_file_that_holds_it(self):
        holds = [p.name for p in sorted(self.root().glob("*.dll")) if b"ItemDataAccess" in p.read_bytes()]
        self.assertEqual(holds, [ITEM_FILE])
        code, out, _book = self.probe("members")
        self.assertEqual((code, out["supported"], sorted(out["assembly_sha256"])), (0, True, sorted(ip.ASSEMBLIES)), out)
        self.assertIn(ITEM_FILE, out["assembly_sha256"])

    def test_without_the_file_that_holds_the_item_class_nothing_runs(self):
        folder = self.tmp / "no-item-file"
        shutil.copytree(self.root(), folder)
        (folder / ITEM_FILE).unlink()
        code, out, _book = self.probe("members", root=folder, pins=self.pins())
        self.assertEqual((code, out["error"]), (2, "autocount_assembly_missing"), out)
        code, out, book = self.probe("run", "--write", root=folder, pins=self.pins())
        self.assertEqual((code, out["facts"]["create"]["error"], out["facts"]["create"]["step"]), (2, "autocount_build_not_qualified", "Bridge.Pins"), out)
        self.assertEqual((book.codes(), list((self.tmp / "state" / "claims").iterdir())), ([], []))

    # the bridge's own gates -----------------------------------------------

    def direct(self, operation: str, payload: dict | None = None, *, switch=True, book=ip.BOOK, user=USER, database=ip.BOOK, pins=None, tamper=False,
               fence=None, minutes=5, env=None) -> tuple[int, dict]:
        payload = payload if payload is not None else {"book": ip.BOOK, "item_code": CODE}
        canonical = ap.canonical_bytes(payload).decode("utf-8")
        request = {"fence_id": fence or self.fence, "payload_canonical": canonical, "digest_salt": "0" * 32, "assembly_pins": self.pins() if pins is None else pins,
                   "payload_digest": "sha256:" + ("f" * 64 if tamper else ap.sha256_hex(("0" * 32 + ":" + canonical).encode("utf-8")))}
        args = [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(BRIDGE), "-Operation", operation,
                "-FenceId", self.fence, "-ClaimDirectory", str(self.claims), "-AcRoot", str(self.root()),
                "-WriteDeadlineUtc", (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")]
        args += (["-EnableProductionAdapter"] if switch else []) + (["-TargetBook", book] if book else [])
        full = self.env(XB_AC2_SERVER_NAME="example-server", XB_AC2_DATABASE_NAME=database, XB_AC2_USER_ID=user, XB_AC2_PASSWORD_ENV_VAR="XB_TEST_SECRET",
                        XB_TEST_SECRET="example-only", **(env or {}))
        proc = subprocess.run(args, input=(json.dumps(request) + "\n").encode("utf-8"), capture_output=True, timeout=120, check=False, env=full)
        lines = [ln for ln in proc.stdout.decode("utf-8", "replace").splitlines() if ln.startswith("{")]
        self.assertTrue(lines, (proc.stdout + proc.stderr).decode("utf-8", "replace"))
        return proc.returncode, json.loads(lines[-1])

    def create_payload(self, **over) -> dict:
        return {"book": ip.BOOK, "item_code": CODE, "fields": ip.ItemProbe.fake_fields(CODE, support.MASTERS), **over}

    def test_every_gate_refuses_before_any_claim_or_item(self):
        self.keep(REAL_CODE)
        fields = ip.ItemProbe.fake_fields(CODE, support.MASTERS)
        cases = {
            "no switch": (("delete",), {"switch": False}, "autocount_adapter_disabled"),
            "no book": (("delete",), {"book": None}, "target_book_not_allowed"),
            "live book": (("create", self.create_payload()), {"book": "AED_XBOUNDARIES"}, "target_book_not_allowed"),
            "live book in the payload": (("create", self.create_payload(book="AED_XBOUNDARIES")), {}, "target_book_not_allowed"),
            "live book in the environment": (("delete",), {"database": "AED_XBOUNDARIES"}, "book_environment_mismatch"),
            "session lands in another book": (("delete",), {"env": {"XB_ITEM_FAKE_MODE": "other_book"}}, "book_identity_mismatch"),
            "sa": (("delete",), {"user": "sa"}, "ac2_user_refused"),
            "administrator": (("delete",), {"user": "ADMIN"}, "ac2_user_refused"),
            "no pins": (("delete",), {"pins": {}}, "autocount_build_not_qualified"),
            **{"no hash for " + n: (("delete",), {"pins": {k: v for k, v in self.pins().items() if k != n}}, "autocount_build_not_qualified") for n in FILES},
            **{"another hash for " + n: (("delete",), {"pins": {**self.pins(), n: "0" * 64}}, "autocount_build_not_qualified") for n in FILES},
            "digest": (("delete",), {"tamper": True}, "payload_digest_mismatch"),
            "fence": (("delete",), {"fence": "fence-" + "b" * 32}, "fence_binding_mismatch"),
            "deadline": (("delete",), {"minutes": -5}, "writer_deadline_expired"),
            "a real item code, delete": (("delete", {"book": ip.BOOK, "item_code": REAL_CODE}), {}, "item_code_not_ours"),
            "a real item code, inactivate": (("inactivate", {"book": ip.BOOK, "item_code": REAL_CODE}), {}, "item_code_not_ours"),
            "a code with a line break": (("delete", {"book": ip.BOOK, "item_code": CODE + "\n"}), {}, "item_code_not_ours"),
            "another code in the fields": (("create", self.create_payload(fields={**fields, "ItemCode": REAL_CODE})), {}, "item_request_invalid"),
            "not the fake name": (("create", self.create_payload(fields={**fields, "Description": "Example Jacket"})), {}, "item_request_invalid"),
            "a missing field": (("create", self.create_payload(fields={k: v for k, v in fields.items() if k != "BarCode"})), {}, "item_request_invalid"),
            "a try without the code": (("required", self.create_payload(tries=[["Description"]])), {}, "item_request_invalid"),
        }
        # Separate processes that must all leave the claims and the store untouched, so they can run side by side.
        with ThreadPoolExecutor(4) as pool:
            answers = {name: pool.submit(self.direct, *args, **kw) for name, (args, kw, _error) in cases.items()}
        for name, (_args, _kw, error) in cases.items():
            with self.subTest(name=name):
                code, out = answers[name].result()
                self.assertEqual((code, out.get("error")), (1, error))
        self.assertEqual((list(self.claims.iterdir()), [p.name for p in self.store.iterdir()]), ([], [REAL_CODE + ".item"]))

    def test_a_used_fence_never_writes_twice(self):
        (self.claims / (self.fence + ".claim")).write_text("", encoding="ascii")
        code, out = self.direct("create", self.create_payload())
        self.assertEqual((code, out["error"], list(self.store.iterdir())), (3, "fence_already_claimed", []))
        before = self.keep(CODE)
        for operation in ("delete", "inactivate"):
            with self.subTest(operation=operation):
                code, out = self.direct(operation)
                self.assertEqual((code, out["error"], self.kept(CODE)), (3, "fence_already_claimed", before))

    def test_another_item_that_autocount_loads_is_never_made_inactive(self):
        before = [self.keep(CODE), self.keep(REAL_CODE)]
        code, out = self.direct("inactivate", env={"XB_ITEM_FAKE_MODE": "loads_other"})
        self.assertEqual((code, out["error"], list(self.claims.iterdir())), (1, "item_not_ours", []))
        self.assertEqual([self.kept(CODE), self.kept(REAL_CODE)], before)

    def test_the_needed_fields_step_stops_at_the_first_save(self):
        code, out = self.direct("required", self.create_payload(tries=[list(t) for t in ip.REQUIRED_TRIES]))
        self.assertEqual((code, [t["saved"] for t in out["tries"]]), (0, [False, False, True]))

    def keep(self, code: str) -> str:
        (self.store / (code + ".item")).write_text(f"Item\tItemCode\t{code}\nItem\tIsActive\tT\nItemUOM\tItemCode\t{code}\n", encoding="utf-8")
        return self.kept(code)

    def kept(self, code: str) -> str:
        path = self.store / (code + ".item")
        return path.read_text(encoding="utf-8") if path.exists() else "gone"


# Two stand-in AutoCount folders: "full" has every member the probe looks for, "bare" lacks the user fields, the
# barcode and Delete and has a read-only LeadTime. As in the installed build (2.2.0.0), the item types are in
# AutoCount.Accounting.dll and in no other file. Member names follow AutoCount's Stock Item v2 page; the user
# fields, the barcode and the refusals are assumptions the test-book run is there to check.
STAND_IN = r"""
param([string]$Root)
$ErrorActionPreference = "Stop"
function Build-XbStandIn {
    param([string]$Out, [string]$Source, [string[]]$References = @())
    $cp = [System.CodeDom.Compiler.CompilerParameters]::new()
    $cp.OutputAssembly = $Out
    $cp.GenerateInMemory = $false
    foreach ($r in @("System.dll", "System.Core.dll", "System.Data.dll", "System.Xml.dll") + $References) { [void]$cp.ReferencedAssemblies.Add($r) }
    $result = [Microsoft.CSharp.CSharpCodeProvider]::new().CompileAssemblyFromSource($cp, $Source)
    if ($result.Errors.HasErrors) { throw (($result.Errors | ForEach-Object { $_.ToString() }) -join "`n") }
}
$core = @'
using System;
namespace AutoCount {
  public class AppException : Exception { public AppException(string message) : base(message) {} }
}
namespace AutoCount.Data {
  // AutoCount's own string type: plain text reaches it only through its implicit conversion.
  public struct DBString {
    private string text;
    public static implicit operator DBString(string value) { DBString s = new DBString(); s.text = value; return s; }
    public override string ToString() { return text; }
  }
  public class DBSetting {
    public string Database;
    public static DBSetting CreateAutoCountDefaultDBSetting(string server, string database) { DBSetting s = new DBSetting(); s.Database = database; return s; }
    public object ExecuteScalar(string sql, object[] args) {
      if (sql != "SELECT DB_NAME()") { return null; }
      return Environment.GetEnvironmentVariable("XB_ITEM_FAKE_MODE") == "other_book" ? "AED_XBOUNDARIES" : Database;
    }
  }
}
namespace AutoCount.Authentication {
  public class UserSession {
    public UserSession(AutoCount.Data.DBSetting dbSetting) {}
    public static void Authenticate(AutoCount.Data.DBSetting dbSetting, string userID, string password) {}
    public bool Login(string userID, string password) {
      System.Threading.Thread.CurrentThread.CurrentUICulture = new System.Globalization.CultureInfo("en-SG");
      return userID == "ITEMTEST" && password == "example-only";
    }
    public void SetAsCurrent() {}
  }
}
'@
$stock = @'
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using AutoCount.Data;
namespace AutoCount.Stock.Item {
  public enum ItemEntryAction { New, Edit, View }
#if FULL
  public class UDFRecord {
    internal Dictionary<string, object> Values = new Dictionary<string, object>();
    internal string[] Names;
    public object this[string name] {
      get { return Values[name]; }
      set {
        if (!Names.Contains(name)) { throw new ArgumentException("vendor text: no such column " + name); }
        if (name == "StockSize" && ItemDataAccess.Mode == "udf_refused") { throw new ArgumentException("vendor text: violates the MaxLength limit of this column."); }
        Values[name] = value;
      }
    }
  }
#endif
  public class ItemUomEntity {
    public string Uom { get; set; }
    public decimal Rate { get; set; }
    public decimal? StandardCost { get; set; }
    public decimal? StandardSellingPrice { get; set; }
#if FULL
    public string BarCode { get; set; }
    private UDFRecord udf = new UDFRecord { Names = new[] { "AutoSync" } };
    public UDFRecord UDF { get { return udf; } }
#endif
  }
  public class ItemEntity {
    internal bool IsNew;
    private string code;
    public string ItemCode {
      get { return code; }
      set {
        if (ItemDataAccess.Mode == "code_refused") { throw new AppException("vendor text: Item Code is not allowed."); }
        code = ItemDataAccess.Mode == "own_code" ? "AUTO-000001" : value;
      }
    }
    public string Description { get; set; }
    public string Desc2 { get; set; }
    public DBString ItemGroup { get; set; }
    public DBString ItemType { get; set; }
    public string ItemBrand { get; set; }
    public string ItemCategory { get; set; }
    public string ItemClass { get; set; }
    public bool StockControl { get; set; }
    public bool IsActive { get; set; }
    private ItemUomEntity unit = new ItemUomEntity { Uom = "UNIT", Rate = 1m };
    public ItemUomEntity BaseUomRecord { get { return unit; } }
#if FULL
    public string LeadTime { get; set; }
    private UDFRecord udf = new UDFRecord { Names = new[] { "StockColour", "StockSize", "StockGender" } };
    public UDFRecord UDF { get { return udf; } }
#else
    public string LeadTime { get { return null; } }
#endif
  }
  public class ItemDataAccess {
    internal static string Mode { get { return Environment.GetEnvironmentVariable("XB_ITEM_FAKE_MODE"); } }
    private static string PathOf(string code) { return Path.Combine(Environment.GetEnvironmentVariable("XB_ITEM_FAKE_STORE"), code + ".item"); }
    public static ItemDataAccess Create(AutoCount.Authentication.UserSession userSession, DBSetting dbSetting) { return new ItemDataAccess(); }
    public ItemEntity NewItem() { return new ItemEntity { IsNew = true, StockControl = true, IsActive = true }; }
    public ItemEntity LoadItem(string itemCode, ItemEntryAction action) {
      if (action != ItemEntryAction.Edit || !File.Exists(PathOf(itemCode))) { return null; }
      return new ItemEntity { ItemCode = Mode == "loads_other" ? "ITEMA01-EX" : itemCode, IsActive = true };
    }
    public void SaveData(ItemEntity item) {
      string path = PathOf(item.ItemCode);
      if (!item.IsNew) {
        File.WriteAllLines(path, File.ReadAllLines(path).Select(l => l.StartsWith("Item\tIsActive\t") ? "Item\tIsActive\t" + (item.IsActive ? "T" : "F") : l).ToArray());
        return;
      }
#if FULL
      if (Mode == "barcode_only") {
        if (Directory.GetFiles(Path.GetDirectoryName(path)).Any(f => File.ReadAllLines(f).Contains("ItemUOM\tBarCode\t" + item.BaseUomRecord.BarCode))) { throw new AppException("vendor text: Bar Code already exists."); }
        File.Delete(path);
      }
#endif
      if (File.Exists(path)) { throw new AppException("vendor text: Item Code " + item.ItemCode + " already exists."); }
      if (Mode == "null_refused" && string.IsNullOrEmpty(item.ItemGroup.ToString())) { throw new System.Data.NoNullAllowedException("vendor text: Column 'ItemGroup' does not allow nulls."); }
      if (string.IsNullOrEmpty(item.ItemGroup.ToString())) { throw new AppException("vendor text: Item Group cannot be empty."); }
      List<string> lines = new List<string>();
      Action<string, string, object> put = (table, column, value) => {
        if (value != null && value.ToString() != null) { lines.Add(table + "\t" + column + "\t" + (value is bool ? ((bool)value ? "T" : "F") : Convert.ToString(value, CultureInfo.InvariantCulture))); }
      };
      put("Item", "ItemCode", item.ItemCode); put("Item", "Description", item.Description); put("Item", "Desc2", item.Desc2);
      put("Item", "ItemGroup", item.ItemGroup); put("Item", "ItemType", item.ItemType); put("Item", "ItemBrand", item.ItemBrand);
      put("Item", "ItemCategory", item.ItemCategory); put("Item", "ItemClass", item.ItemClass); put("Item", "LeadTime", item.LeadTime);
      put("Item", "StockControl", item.StockControl); put("Item", "IsActive", item.IsActive); put("Item", "CostingMethod", 1);
      put("Item", "BaseUOM", item.BaseUomRecord.Uom);
      put("ItemUOM", "ItemCode", item.ItemCode); put("ItemUOM", "UOM", item.BaseUomRecord.Uom); put("ItemUOM", "Rate", item.BaseUomRecord.Rate);
      put("ItemUOM", "Price", item.BaseUomRecord.StandardSellingPrice); put("ItemUOM", "Cost", item.BaseUomRecord.StandardCost);
#if FULL
      put("ItemUOM", "BarCode", item.BaseUomRecord.BarCode);
      foreach (KeyValuePair<string, object> v in item.UDF.Values) { put("Item", "UDF_" + v.Key, v.Value); }
      foreach (KeyValuePair<string, object> v in item.BaseUomRecord.UDF.Values) { put("ItemUOM", "UDF_" + v.Key, v.Value); }
#endif
      File.WriteAllLines(path, lines.ToArray());
    }
    public void SaveData(ItemEntity item, ref bool recalculate) { throw new InvalidOperationException("vendor text: the wrong overload"); }
#if FULL
    public void Delete(string itemCode) {
      if (Mode == "no_delete") { throw new AppException("vendor text: the item is used in a transaction."); }
      File.Delete(PathOf(itemCode));
    }
#endif
  }
}
'@
foreach ($name in "full", "bare") {
    $folder = Join-Path $Root $name
    New-Item -ItemType Directory -Force $folder | Out-Null
    $dll = Join-Path $folder "AutoCount.dll"
    Build-XbStandIn -Out $dll -Source $core
    foreach ($part in "Invoicing", "ImportExport", "Tools", "Stock", "StockMaint") {
        Build-XbStandIn -Out (Join-Path $folder "AutoCount.$part.dll") -Source "namespace AutoCount.$part { public class Placeholder {} }"
    }
    Build-XbStandIn -Out (Join-Path $folder "AutoCount.Accounting.dll") -References $dll -Source $(if ($name -eq "full") { "#define FULL`n" + $stock } else { $stock })
}
"""


if __name__ == "__main__":
    unittest.main()
