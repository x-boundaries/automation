"""Shared stand-ins for the item probe's tests: a SQLite copy of the AutoCount tables it reads.

Underscore-prefixed so unittest discovery never collects it. Fake data only. Table and column names are the
AutoCount 2.2.29 ones the read-only VM report of 22 Dec 2026 listed for the test book; the probe's own SQL
texts run against them unchanged.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in ("autocount-ap-poster", "autocount-item-probe"):
    sys.path.insert(0, str(ROOT / folder))

import xb_ap_poster as ap  # noqa: E402
import xb_item_probe as ip  # noqa: E402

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
