"""Shared stand-ins for the item poster's tests: a SQLite book (the item probe's, with the poster's extra columns),
a fake bridge and made-up sheet rows.

Underscore-prefixed so unittest discovery never collects it. Fake data only: no real item, price, cost or name.
"""

from __future__ import annotations

import io
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _item_probe_support as probe  # noqa: E402
from _item_probe_support import ROOT, ap, ip  # noqa: E402

sys.path.insert(0, str(ROOT / "autocount-item-poster"))

import xb_item_poster as poster  # noqa: E402
import xb_item_rows as rows  # noqa: E402

sqlite3.register_adapter(datetime, lambda at: at.isoformat(sep=" "))  # pyodbc sends a datetime as one

SGT = timezone(timedelta(hours=8))
NOW = datetime(2027, 1, 11, 10, 12, 0, tzinfo=SGT)
USER = "ITEMTEST"
OTHER_USER = "STAFF"
RIGHTS = ("STK_ITEM_NEW",)
LENGTHS = {"ItemCode": 30, "Description": 100, "Desc2": 100, "ItemGroup": 30, "ItemType": 30, "ItemBrand": 30, "ItemCategory": 30, "ItemClass": 20, "LeadTime": 40,
           "StockControl": 1, "UDF_StockColour": 50, "UDF_StockSize": 50, "UDF_StockGender": 50, "UOM": 8, "UDF_AutoSync": 1}
GOOD = {"Description": "EX_1234_Example Jacket_M_L_Blue", "Desc2": "Example Jacket", "ItemGroup": "GRP-EX", "ItemType": "TYPE-EX", "ItemBrand": "BRAND-EX",
        "ItemCategory": "CAT-EX", "ItemClass": "CLASS-EX", "LeadTime": "GRP-EX", "StockControl": "T", "UOM": "UNIT", "Rate": "1", "Price": "129.9", "Cost": "61.25",
        "UDF_StockColour": "Blue", "UDF_StockSize": "L", "UDF_StockGender": "M", "UDF_UOM_AutoSync": "T"}


def code(n: int) -> str:
    """A made-up 13-digit barcode with a right check digit."""
    digits = f"2000000{n:05d}"
    return digits + str(-sum(int(d) * (1 if i % 2 else 3) for i, d in enumerate(reversed(digits))) % 10)


def row(n: int, **over: str) -> dict[str, str]:
    """A finished line of the sheet. Another n is another code and another style name, so another item."""
    return {"ItemCode": code(n), **GOOD, "Desc2": f"Example Jacket {n}", **over}


def rows_file(items: list[dict[str, str]], read_at: datetime, scope: str = "new", known: Iterable[dict[str, str]] = (), **over) -> dict:
    """`items` stand in the sheet from row 100 on, `known` (lines whose code AutoCount has) from row 500 on."""
    payload = {"read_at": read_at.isoformat(timespec="seconds"), "scope": scope, "headings": list(rows.HEADINGS), "known_headings": list(rows.KNOWN_HEADINGS),
               "rows": [{"row": 100 + i, "kind": "new", "values": [item[h] for h in rows.HEADINGS]} for i, item in enumerate(items)],
               "known": [[500 + i, *(item[h] for h in rows.KNOWN_HEADINGS)] for i, item in enumerate(known)], **over}
    return {"schema": rows.ROWS_SCHEMA, "payload": payload, "payload_sha256": ap.sha256_hex(ap.canonical_bytes(payload))}


class Book(probe.Book):
    """The probe's SQLite book, plus who made an item and when, and the column lengths."""

    def __init__(self, *, rights=RIGHTS, database=ap.TEST_BOOK, **kw):
        super().__init__(rights=rights, database=database, others={"UOM": "UNIT"}, **kw)
        for column in ("CreatedUserID", "CreatedTimeStamp"):
            self.conn.execute(f"ALTER TABLE Item ADD COLUMN {column}")
            self.conn.execute("INSERT INTO INFORMATION_SCHEMA.COLUMNS VALUES ('Item', ?)", (column,))
        self.conn.execute("ALTER TABLE INFORMATION_SCHEMA.COLUMNS ADD COLUMN CHARACTER_MAXIMUM_LENGTH")
        for column, length in LENGTHS.items():
            self.conn.execute("UPDATE INFORMATION_SCHEMA.COLUMNS SET CHARACTER_MAXIMUM_LENGTH = ? WHERE COLUMN_NAME = ? AND TABLE_NAME IN ('Item', 'ItemUOM')",
                              (length, column))
        self.conn.execute("CREATE TABLE Styles (ItemClass TEXT COLLATE NOCASE)")  # as AutoCount's database compares
        self.conn.execute("INSERT INTO Styles SELECT ItemClass FROM ItemClass")
        self.conn.execute("DROP TABLE ItemClass")
        self.conn.execute("ALTER TABLE Styles RENAME TO ItemClass")
        self.conn.execute("CREATE TABLE ItemBatchBalQty (ItemCode TEXT COLLATE NOCASE, UOM, Location, BalQty)")
        self.conn.executemany("INSERT INTO INFORMATION_SCHEMA.COLUMNS (TABLE_NAME, COLUMN_NAME) VALUES ('ItemBatchBalQty', ?)", [("ItemCode",), ("UOM",), ("BalQty",)])

    def stock(self, item_code: str, *quantities: float, uom: str = "UNIT") -> None:
        """What each place holds of an item."""
        for place, quantity in enumerate(quantities):
            self.conn.execute("INSERT INTO ItemBatchBalQty VALUES (?, ?, ?, ?)", (item_code, uom, f"PLACE-{place}", quantity))

    def add(self, fields: dict[str, str], by: str = OTHER_USER, at: datetime = NOW, **over) -> None:
        """An item with these sheet fields, as AutoCount would hold it. `over` changes single columns."""
        item = {**probe.DEFAULTS, "CreatedUserID": by, "CreatedTimeStamp": at.replace(tzinfo=None).isoformat(sep=" ")}
        unit = {"ItemCode": fields["ItemCode"]}
        for name in rows.HEADINGS:
            spec = ip.FIELDS[name]
            value = fields[name] or None
            if name in ip.NUMBER_FIELDS and value is not None:
                value = f"{Decimal(value):.8f}"
            (item if spec.table == "Item" else unit)[spec.column] = value
        item["BaseUOM"] = unit["UOM"]
        for column, value in over.items():
            (unit if column in ("BarCode", "Price", "Cost", "UDF_AutoSync") else item)[column] = value
        self.put(item, unit)


# What AutoCount gives an item made one by one, when nobody sets it (trial of 1 January 2027).
ONE_BY_ONE = {"IsCalcBonusPoint": "T", "AutoUOMConversion": "T"}


class FakeBridge:
    """AutoCount behind the bridge, over the SQLite book. `on(fields)` may answer instead, or raise. `on_class(style)` is the same for
    a new style number. As in the test book, an item whose style number is not in AutoCount's list is refused."""

    def __init__(self, book: Book, on=None, user: str = USER, lose=()):
        self.book, self.on, self.user, self.lose, self.saved, self.deadlines = book, on, user, lose, [], []
        self.on_class, self.classes, self.payload = None, [], {}

    def create(self, fence, deadline, payload, claims):
        self.payload, fields = payload, payload["fields"]
        self.saved.append(fields["ItemCode"])
        self.deadlines.append(deadline)
        new = payload["new_class"]
        if new:
            self.classes.append(new)
            answer = self.on_class(new) if self.on_class else None
            if answer is not None:
                return answer
            self.add_class(new)
        answer = self.on(fields) if self.on else None
        return {"new_class": "saved" if new else "", **(answer if answer is not None else self.save(fields))}

    def add_class(self, style):
        assert not self.knows(style), "AutoCount refuses a style number that is there"
        self.book.conn.execute("INSERT INTO ItemClass VALUES (?)", (style,))

    def knows(self, style):
        return self.book.conn.execute("SELECT 1 FROM ItemClass WHERE LOWER(ItemClass) = LOWER(?)", (style,)).fetchone() is not None

    def save(self, fields):
        if fields["ItemClass"] and not self.knows(fields["ItemClass"]):
            return refusal(exception_type="AutoCount.Data.ForeignKeyException")
        settings = {**ONE_BY_ONE, **{name: value or None for name, value in self.payload["settings"].items()}}
        self.book.add(fields, by=self.user, **settings, **{name: "changed by AutoCount" for name in self.lose})
        return {"saved": True, "fields": {n: {"set": "property:" + n} for n in fields if fields[n]}, "refusal": None}


def refusal(code="ac2_refused_other", hints="none", **over) -> dict:
    return {"saved": False, "fields": {}, "refusal": {"code": code, "exception_type": "AutoCount.AppException", "call": "ItemDataAccess.SaveData", "hints": hints, **over}}


def fault(exception="System.Data.SqlClient.SqlException", **over) -> dict:
    """A save or a setter that failed with an exception that is not AutoCount's own."""
    return {**refusal("ac2_call_failed"), **over, "refusal": {"code": "ac2_call_failed", "exception_type": exception, "call": "ItemDataAccess.SaveData", "hints": "none"}}


def settings(tmp: Path, **over) -> dict:
    value = json.loads((ROOT / "autocount-item-poster" / "settings.example.json").read_text(encoding="utf-8"))
    value.update(queue_root=str(tmp / "queue"), state_root=str(tmp / "state"), dry_run=False, may_be_empty=[])
    value["ac2"]["assembly_pins"] = dict(probe.PINS)
    for block in ("ac2", "sql"):
        value[block].update(over.pop(block, {}))
    value.update(over)
    return value


class PosterCase(unittest.TestCase):
    """Runs the real command line over the fake book. `self.now` is the clock; `put` writes the sheet reader's file."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xb-item-poster-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for sub in ("rows", "results", "status"):
            (self.tmp / "queue" / sub).mkdir(parents=True)
        self.now = NOW
        self.book = self.new_book()
        self.bridge = FakeBridge(self.book)
        self.over: dict = {}
        self.known: tuple = ()  # the sheet's lines whose code AutoCount has
        self.sessions = 0
        self.user = USER

    def new_book(self, **kw) -> Book:
        book = Book(**kw)
        self.addCleanup(book.conn.close)
        return book

    def main(self, *args: str, **over) -> tuple[int, dict]:
        path = self.tmp / "settings.json"
        path.write_text(json.dumps(settings(self.tmp, **{**self.over, **over})), encoding="utf-8")

        def make_bridge(loaded, credential):
            self.sessions += 1
            self.assertEqual(credential.user_id, self.user)
            return self.make_bridge(loaded, credential)

        out = io.StringIO()
        with redirect_stdout(out):
            exit_code = poster.main([*args, "--settings", str(path)], clock=lambda: self.now, cred_read=lambda _target: (self.user, "example-only"),
                                    reader_factory=lambda s: poster.ItemReader(s, connect=lambda _conn: self.book), bridge_factory=make_bridge)
        self.text = out.getvalue()
        self.assertNotIn("example-only", self.text)
        return exit_code, json.loads(self.text.strip().splitlines()[-1])

    def make_bridge(self, _settings, _credential):
        return self.bridge

    def put(self, *items: dict[str, str], read_at: datetime | None = None, name: str = "item_rows.json", **over) -> None:
        text = json.dumps(rows_file(list(items), read_at or self.now - timedelta(minutes=2), **{"known": self.known, **over}))
        (self.tmp / "queue" / "rows" / name).write_text(text, encoding="utf-8")

    def later(self, minutes: float = 15) -> None:
        self.now += timedelta(minutes=minutes)

    def start(self, *older: dict[str, str]) -> None:
        """The list of rows from before the start, which a run that writes needs."""
        self.put(*older)
        exit_code, out = self.main("older-rows", "--write")
        self.assertEqual(exit_code, 0, out)
        self.later()

    def run_twice(self, *items: dict[str, str], **over) -> dict:
        """Two readings of the same rows with a run after each: what the second one says."""
        self.put(*items)
        self.main("run", **over)
        self.later()
        self.put(*items)
        self.exit, _out = self.main("run", **over)
        return self.result()

    def result(self) -> dict:
        return json.loads((self.tmp / "queue" / "results" / "item_results.json").read_text(encoding="utf-8"))

    def status(self, n: int) -> tuple[str, list[str]]:
        """(status, reasons) of made-up code n in the last results file."""
        found = [r for r in self.result()["rows"] if r["item_code"].strip() == code(n)]
        self.assertEqual(len(found), 1, self.result()["rows"])
        return found[0]["status"], found[0]["reasons"]

    def events(self, event: str | None = None) -> list[dict]:
        return [e for e in self.result()["events"] if event in (None, e["event"])]

    def line(self, n: int) -> dict:
        """The whole line of made-up code n in the last results file."""
        return next(r for r in self.result()["rows"] if r["item_code"].strip() == code(n))

    def audit(self) -> list[dict]:
        return [json.loads(line) for line in (self.tmp / "state" / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
