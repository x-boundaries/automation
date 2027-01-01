"""Shared stand-ins for the tests of the item probe and the item poster: a SQLite copy of the AutoCount tables they read,
and a compiled stand-in for the AutoCount folder their PowerShell bridges load.

Underscore-prefixed so unittest discovery never collects it. Fake data only. Table and column names are the
AutoCount 2.2.29 ones the read-only VM report of 22 Dec 2026 listed for the test book; the tools' own SQL
texts run against them unchanged.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in ("autocount-ap-poster", "autocount-item-probe"):
    sys.path.insert(0, str(ROOT / folder))

import xb_ap_poster as ap  # noqa: E402
import xb_item_probe as ip  # noqa: E402

ITEM_FILE = "AutoCount.Accounting.dll"  # the only stand-in file that holds the item types
PINS = {name: "a" * 64 for name in ip.ASSEMBLIES}
USER = "ITEMTEST"
MASTERS = {"ItemGroup": "GRP-EX", "ItemType": "TYPE-EX", "ItemBrand": "BRAND-EX", "ItemCategory": "CAT-EX", "ItemClass": "CLASS-EX"}
# The codes the probe sends first, and the other ones this book has of what AutoCount can fill in by itself.
FIRST = {**MASTERS, "UOM": "PAIR"}
OTHER = {"ItemGroup": "GRP-EX2", "ItemType": "TYPE-EX2", "UOM": "UNIT"}
RIGHTS = ("STK_ITEM_NEW", "STK_ITEM_EDIT")
TABLES = {
    "Item": ("ItemCode", "Description", "Desc2", "ItemGroup", "ItemType", "ItemBrand", "ItemCategory", "ItemClass", "LeadTime", "StockControl",
             "UDF_StockColour", "UDF_StockSize", "UDF_StockGender", "IsActive", "CostingMethod", "Discontinued", "BackOrderControl",
             "AutoUOMConversion", "IsCalcBonusPoint", "HasSerialNo", "HasBatchNo", "HasPromoter", "IsSalesItem", "IsPurchaseItem", "IsPOSItem",
             "IsRawMaterialItem", "IsFinishGoodsItem", "BaseUOM", "SalesUOM", "PurchaseUOM", "ReportUOM"),
    "ItemUOM": ("ItemCode", "UOM", "Rate", "Price", "Cost", "BarCode", "UDF_AutoSync"),
    **{table: (table,) for table in MASTERS},
    "UsersGroup": ("UserID", "UserGroupID"),
    "AccessRight": ("CmdID", "UserID"),
}
DEFAULTS = {"IsActive": "T", "StockControl": "T", "CostingMethod": 1, "Discontinued": "F", "BackOrderControl": "T", "HasSerialNo": "F", "HasBatchNo": "F",
            "HasPromoter": "F", "IsSalesItem": "T", "IsPurchaseItem": "T", "IsPOSItem": "T", "IsRawMaterialItem": "T", "IsFinishGoodsItem": "T",
            "BaseUOM": "UNIT", "SalesUOM": "UNIT", "PurchaseUOM": "UNIT", "ReportUOM": "UNIT"}


class Book:
    """The test book over SQLite, spoken to the way SqlReader speaks to pyodbc. With `store`, the items are
    read from the files the compiled stand-in SDK writes, before every query."""

    def __init__(self, *, login="EXAMPLE\\xb-task", database=ip.BOOK, sysadmin=0, rights=RIGHTS, admins=(), masters=MASTERS, others=OTHER, drop=(), store: Path | None = None):
        self.store = store
        self.units = [{"ItemCode": "ITEMU-" + unit, "UOM": unit} for unit in (FIRST["UOM"], others.get("UOM")) if unit]
        self.texts: list[str] = []
        conn = self.conn = sqlite3.connect(":memory:")
        conn.create_function("DB_NAME", 0, lambda: database)
        conn.create_function("SUSER_SNAME", 0, lambda: login)
        conn.create_function("IS_SRVROLEMEMBER", 1, lambda _role: sysadmin)
        conn.create_function("IS_MEMBER", 1, lambda _role: 0)
        conn.execute("ATTACH DATABASE ':memory:' AS INFORMATION_SCHEMA")
        conn.execute("CREATE TABLE INFORMATION_SCHEMA.COLUMNS (TABLE_NAME, COLUMN_NAME)")
        for table, columns in TABLES.items():
            conn.execute(f"CREATE TABLE {table} ({', '.join(columns)})")
            conn.executemany("INSERT INTO INFORMATION_SCHEMA.COLUMNS VALUES (?, ?)", [(table, c) for c in columns if f"{table}.{c}" not in drop])
        for table, code in masters.items():
            conn.executemany(f"INSERT INTO {table} VALUES (?)", [("",), (code,)] + ([(others[table],)] if table in others else []))
        self._put_units()
        conn.execute("INSERT INTO UsersGroup VALUES (?, 'ITEM-GROUP')", (USER,))
        conn.executemany("INSERT INTO UsersGroup VALUES (?, 'ADMINS')", [(a,) for a in admins])
        conn.executemany("INSERT INTO AccessRight VALUES (?, 'ITEM-GROUP')", [(r,) for r in rights])

    def put(self, item: dict, unit: dict | None) -> None:
        for table, row in (("Item", item), ("ItemUOM", unit)):
            if row is not None:
                self.conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))

    def _put_units(self) -> None:
        """Unit rows of the book's other items: which units it knows."""
        for unit in self.units:
            self.put(None, unit)

    def drop_item(self, code: str) -> None:
        for table in ("Item", "ItemUOM"):
            self.conn.execute(f"DELETE FROM {table} WHERE ItemCode = ?", (code,))

    def codes(self) -> list[str]:
        self._load()
        return [r[0] for r in self.conn.execute("SELECT ItemCode FROM Item ORDER BY ItemCode")]

    def _load(self) -> None:
        if self.store is None:
            return
        self.conn.execute("DELETE FROM Item")
        self.conn.execute("DELETE FROM ItemUOM")
        self._put_units()
        for path in sorted(self.store.glob("*.item")):
            rows: dict[str, dict] = {"Item": {}, "ItemUOM": {}}
            for line in path.read_text(encoding="utf-8").splitlines():
                table, column, value = line.split("\t")
                rows[table][column] = value
            self.put(rows["Item"], rows["ItemUOM"])

    def cursor(self):
        book = self

        class Cursor:
            description = None

            def execute(self, sql, *params):
                book.texts.append(sql)
                book._load()
                self._cur = book.conn.execute(sql, params)
                self.description = self._cur.description

            def fetchall(self):
                return self._cur.fetchall()

        return Cursor()

    def close(self):
        pass  # the test closes the connection; a run's reader only stops using it


def settings(tmp: Path, **over) -> dict:
    value = json.loads((ROOT / "autocount-item-probe" / "settings.example.json").read_text(encoding="utf-8"))
    value["state_root"] = str(tmp / "state")
    value["ac2"]["assembly_pins"] = dict(PINS)
    for block in ("ac2", "sql"):
        value[block].update(over.pop(block, {}))
    value.update(over)
    return value


# --------------------------------------------------------------------------
# The bridges under Windows PowerShell 5.1
# --------------------------------------------------------------------------


def powershell() -> str | None:
    found = shutil.which("powershell")
    # CI sets XB_ITEM_PROBE_TESTS_REQUIRED so a runner without Windows PowerShell fails instead of skipping.
    if not found and os.environ.get("XB_ITEM_PROBE_TESTS_REQUIRED") == "1":
        raise RuntimeError("Windows PowerShell 5.1 is required for the bridge tests")
    return found


class StandInCase(unittest.TestCase):
    script: Path  # the bridge under test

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

    def call_bridge(self, operation: str, payload: dict, *, switch=True, book=ip.BOOK, user=USER, database=ip.BOOK, pins=None, tamper=False,
               fence=None, minutes=5, env=None, root="full", more=()) -> tuple[int, dict]:
        canonical = ap.canonical_bytes(payload).decode("utf-8")
        request = {"fence_id": fence or self.fence, "payload_canonical": canonical, "digest_salt": "0" * 32, "assembly_pins": self.pins(root) if pins is None else pins,
                   "payload_digest": "sha256:" + ("f" * 64 if tamper else ap.sha256_hex(("0" * 32 + ":" + canonical).encode("utf-8")))}
        args = [powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.script), "-Operation", operation,
                "-FenceId", self.fence, "-ClaimDirectory", str(self.claims), "-AcRoot", str(self.root(root)),
                "-WriteDeadlineUtc", (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")]
        args += (["-EnableProductionAdapter"] if switch else []) + (["-TargetBook", book] if book else []) + list(more)
        full = self.env(XB_AC2_SERVER_NAME="example-server", XB_AC2_DATABASE_NAME=database, XB_AC2_USER_ID=user, XB_AC2_PASSWORD_ENV_VAR="XB_TEST_SECRET",
                        XB_TEST_SECRET="example-only", **(env or {}))
        proc = subprocess.run(args, input=(json.dumps(request) + "\n").encode("utf-8"), capture_output=True, timeout=120, check=False, env=full)
        lines = [ln for ln in proc.stdout.decode("utf-8", "replace").splitlines() if ln.startswith("{")]
        self.assertTrue(lines, (proc.stdout + proc.stderr).decode("utf-8", "replace"))
        return proc.returncode, json.loads(lines[-1])


# The stand-in AutoCount folders: "full" has every member the probe looks for, "bare" lacks the user fields and the
# barcode and has a read-only LeadTime, "no-delete" lacks Delete, "moved" has the item types in a file that the
# login loads and nobody hashes, "no-class" lacks the class that adds a style number, "class-moved" has it in that file without a hash, "nullable" has a yes or no that can be empty,
# "no-table" does not show the item's own table, and "pointed" is the same with a type forward to that file in AutoCount.Accounting.dll. As in the installed build (2.2.0.0), the item types are in
# AutoCount.Accounting.dll and in no other file of the first three. Member names follow AutoCount's Stock Item v2 page; the user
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
  public class ForeignKeyException : Exception { public ForeignKeyException(string message) : base(message) {} }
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
  public class AccessRightException : Exception { public AccessRightException(string message) : base(message) {} }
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
# The list of style numbers (AutoCount.StockMaint.dll). Its members are the ones the installed 2.2.0.0 file names; that a value is a
# plain object is so for its sister classes in AutoCount 1.8.
$class = @'
using System;
using System.IO;
namespace AutoCount.Stock.ItemClass {
  public class ItemClassEntity {
    private object code;
    public object ItemClass { get { return code; } set { code = Environment.GetEnvironmentVariable("XB_ITEM_FAKE_MODE") == "class_own_code" ? value + "-1" : value; } }
  }
  public class ItemClassCommand {
    private static string Mode { get { return Environment.GetEnvironmentVariable("XB_ITEM_FAKE_MODE"); } }
    public static ItemClassCommand Create(AutoCount.Authentication.UserSession userSession, AutoCount.Data.DBSetting dbSetting) { return new ItemClassCommand(); }
    public ItemClassEntity NewItemClass() {
      if (Mode == "class_no_right") { throw new AutoCount.Authentication.AccessRightException("vendor text: you may not."); }
      return Mode == "class_null" ? null : new ItemClassEntity();
    }
    public void SaveItemClass(ItemClassEntity entity) {
      if (Mode == "class_refused") { throw new AutoCount.AppException("vendor text: not this one."); }
      if (!(entity.ItemClass is string)) { throw new ArgumentException("vendor text: no text"); }
      string path = Path.Combine(Environment.GetEnvironmentVariable("XB_ITEM_FAKE_STORE"), entity.ItemClass + ".class");
      if (File.Exists(path)) { throw new AutoCount.AppException("vendor text: already exists."); }
      File.WriteAllText(path, "");
      if (Mode == "class_times_out") { throw new TimeoutException("vendor text: no answer in time."); }
      if (Mode == "stops_after_class") { System.Diagnostics.Process.GetCurrentProcess().Kill(); }
    }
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
    // As in AutoCount 1.8: an item made one by one starts with yes, and a plain yes or no cannot be empty. The item's own table can.
    private System.Data.DataTable table;
    public ItemEntity() {
      table = new System.Data.DataTable("Item");
      table.Columns.Add("IsCalcBonusPoint", typeof(string)); table.Columns.Add("AutoUOMConversion", typeof(string));
      table.Rows.Add("T", "T");
    }
    internal object Setting(string name) { return table.Rows[0][name] is DBNull ? null : table.Rows[0][name]; }
    public bool IsCalcBonusPoint { get { return (string)Setting("IsCalcBonusPoint") == "T"; } set { table.Rows[0]["IsCalcBonusPoint"] = value ? "T" : "F"; } }
#if NULLABLE
    public bool? AutoUOMConversion {
      get { return Setting("AutoUOMConversion") == null ? (bool?)null : (string)Setting("AutoUOMConversion") == "T"; }
      set { table.Rows[0]["AutoUOMConversion"] = value == null ? (object)DBNull.Value : value.Value ? "T" : "F"; }
    }
#else
    public bool AutoUOMConversion { get { return (string)Setting("AutoUOMConversion") == "T"; } set { table.Rows[0]["AutoUOMConversion"] = value ? "T" : "F"; } }
#if !NOTABLE
    public System.Data.DataTable ItemTable { get { return table; } }
#endif
#endif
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
    public ItemEntity NewItem() {
      ItemEntity item = new ItemEntity { IsNew = true, StockControl = true, IsActive = true };
      if (Mode == "reuses_last" || Mode == "ignores_sent") { FillLast(item); }
      return item;
    }
    // A book that fills in the group, type and unit of the item saved before.
    private static string LastPath { get { return Path.Combine(Environment.GetEnvironmentVariable("XB_ITEM_FAKE_STORE"), "last.txt"); } }
    private static void FillLast(ItemEntity item) {
      string[] last = File.Exists(LastPath) ? File.ReadAllLines(LastPath) : new[] { "GRP-EX", "TYPE-EX", "PAIR" };
      item.ItemGroup = last[0]; item.ItemType = last[1]; item.BaseUomRecord.Uom = last[2];
    }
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
      if (!string.IsNullOrEmpty(item.ItemClass) && item.ItemClass != "CLASS-EX" && !File.Exists(Path.Combine(Path.GetDirectoryName(path), item.ItemClass + ".class"))) {
        throw new ForeignKeyException("vendor text: the class is not in the list.");
      }
      if (Mode == "refused_after_class") { throw new AppException("vendor text: not this one."); }
      if (Mode == "ignores_sent") { FillLast(item); }
      if (Mode == "reuses_last") { File.WriteAllLines(LastPath, new[] { item.ItemGroup.ToString(), item.ItemType.ToString(), item.BaseUomRecord.Uom }); }
      List<string> lines = new List<string>();
      Action<string, string, object> put = (table, column, value) => {
        if (value != null && value.ToString() != null) { lines.Add(table + "\t" + column + "\t" + (value is bool ? ((bool)value ? "T" : "F") : Convert.ToString(value, CultureInfo.InvariantCulture))); }
      };
      put("Item", "ItemCode", item.ItemCode); put("Item", "Description", item.Description); put("Item", "Desc2", item.Desc2);
      put("Item", "ItemGroup", item.ItemGroup); put("Item", "ItemType", item.ItemType); put("Item", "ItemBrand", item.ItemBrand);
      put("Item", "ItemCategory", item.ItemCategory); put("Item", "ItemClass", item.ItemClass); put("Item", "LeadTime", item.LeadTime);
      put("Item", "StockControl", item.StockControl); put("Item", "IsActive", item.IsActive); put("Item", "CostingMethod", 1);
      put("Item", "BaseUOM", item.BaseUomRecord.Uom);
      put("Item", "IsCalcBonusPoint", item.Setting("IsCalcBonusPoint")); put("Item", "AutoUOMConversion", item.Setting("AutoUOMConversion"));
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
#if !NODELETE
    public void Delete(string itemCode) {
      if (Mode == "no_delete") { throw new AppException("vendor text: the item is used in a transaction."); }
      File.Delete(PathOf(itemCode));
    }
#endif
  }
}
'@
$full = Join-Path $Root "full"
New-Item -ItemType Directory -Force $full | Out-Null
$dll = Join-Path $full "AutoCount.dll"
Build-XbStandIn -Out $dll -Source $core
foreach ($part in "Invoicing", "ImportExport", "Tools", "Stock", "StockMaint", "Accounting") {
    Build-XbStandIn -Out (Join-Path $full "AutoCount.$part.dll") -Source "namespace AutoCount.$part { public class Placeholder {} }"
}
foreach ($name in "no-class", "class-moved") { Copy-Item -Recurse $full (Join-Path $Root $name) }
$file = Join-Path $Root "class-moved\AutoCount.Invoicing.dll"
Remove-Item $file
Build-XbStandIn -Out $file -References $dll -Source $class
$file = Join-Path $full "AutoCount.StockMaint.dll"
Remove-Item $file
Build-XbStandIn -Out $file -References $dll -Source $class
foreach ($name in "bare", "no-delete", "moved", "pointed", "nullable", "no-table") { Copy-Item -Recurse $full (Join-Path $Root $name) }
$builds = @{ "no-class" = "#define FULL`n"; "class-moved" = "#define FULL`n"; "nullable" = "#define FULL`n#define NULLABLE`n"; "no-table" = "#define FULL`n#define NOTABLE`n"; "full" = "#define FULL`n"; "bare" = ""; "no-delete" = "#define FULL`n#define NODELETE`n"; "moved" = "#define FULL`n"; "pointed" = "#define FULL`n" }
foreach ($name in $builds.Keys) {
    $file = Join-Path $Root $(if ($name -in "moved", "pointed") { "$name\AutoCount.Invoicing.dll" } else { "$name\AutoCount.Accounting.dll" })
    Remove-Item $file
    Build-XbStandIn -Out $file -References $dll -Source ($builds[$name] + $stock)
}
$file = Join-Path $Root "pointed\AutoCount.Accounting.dll"
Remove-Item $file
Build-XbStandIn -Out $file -References $dll, (Join-Path $Root "pointed\AutoCount.Invoicing.dll") `
    -Source "[assembly: System.Runtime.CompilerServices.TypeForwardedTo(typeof(AutoCount.Stock.Item.ItemDataAccess))]"
"""


if __name__ == "__main__":
    unittest.main()
