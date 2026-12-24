"""Offline tests for the hourly purchase order file (scripts/autocount_purchase_orders.py, #292 row 20).

The three SELECTs run on an in-memory SQLite database built from fake PO, PODTL, GR, GRDTL, PI, PIDTL and
DocTransfer tables, then the real builder runs on what they return. No SQL Server, AutoCount or Drive is touched;
every order number, vendor and item is made up.
"""

import json
import re
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import autocount_purchase_orders as orders  # noqa: E402

TODAY = date(2026, 12, 22)

# DocKey, DocNo, DocDate, CreditorCode, CreditorName, Cancelled. Every fake creditor code sorts above every fake
# name, so a code that reached a label would show.
FAKE_PO = [
    (101, "PO-FAKE-01", "2026-08-05", "ZZ-CR-A", "Vendor A", "F"),        # open
    (102, "PO-FAKE-\n02", "2026-09-10", "ZZ-CR-A", "Vendor A", "F"),      # a line break inside its number; open
    (103, "PO-FAKE-03", "2026-11-13", "ZZ-CR-B", "Vendor B", "F"),        # received in full, recently
    (104, "PO-FAKE-04", "2026-12-01", "ZZ-CR-B", "Vendor B", "T"),        # cancelled
    (105, "PO-FAKE-05", "2026-07-01", "ZZ-CR-A", "Vendor A", "F"),        # received in full, long ago
    (106, "po_fake 06", "2026-12-02", "ZZ-CR-B", "Vendor B", None),       # no lines; Cancelled is NULL
    # Renumbered after its receipt: the receipt line still holds the old number (with the line break).
    (107, "PO-FAKE-07", "2026-10-01", "ZZ-CR-A", "Vendor A", "F"),
    (108, "PO-FAKE-08", "2026-10-20", "ZZ-CR-A", "Vendor A", "F"),        # a later open order of the same item
]
# DocKey, DtlKey, ItemCode, Qty, TransferedQty
FAKE_PODTL = [
    (101, 1, "FAKE-A", 24, 0), (101, 2, "FAKE-B", 5, 2), (101, 3, None, 0, 0), (101, 4, "FAKE-FEE", 1, 0),
    (102, 5, "FAKE-A", 6, 0), (102, 6, "FAKE-A", 4, 0),                   # the same item on two lines
    (103, 7, "FAKE-C", 12, 12), (104, 8, "FAKE-C", 9, 0), (105, 9, "FAKE-B", 3, 3),
    (107, 10, "FAKE-R", 143, 143), (108, 11, "FAKE-R", 200, 0), (103, 12, "FAKE-D", 1, 1),
]
FAKE_GR = [
    (201, "GR-FAKE-01", "2026-09-20", "ZZ-CR-A", "Vendor A", "F"),
    (202, "GR-FAKE-02", "2026-12-10", "ZZ-CR-B", "Vendor B", "F"),
    (203, "GR-FAKE-03", "2026-07-20", "ZZ-CR-A", "Vendor A", "F"),
    (204, "GR-FAKE-04", "2026-11-19", "ZZ-CR-A", "Vendor A", "F"),
    (205, "GR-FAKE-05", "2026-12-15", "ZZ-CR-A", "Vendor A", "T"),        # cancelled receipt
]
# DocKey, DtlKey, ItemCode, Qty, FromDocType, FromDocNo
FAKE_GRDTL = [
    (201, 21, "FAKE-B", 2, "PO", "PO-FAKE-01"), (201, 22, "FAKE-A", 24, None, None),
    (202, 23, "FAKE-C", 12, "PO", "PO-FAKE-03"), (203, 24, "FAKE-B", 3, "PO", "PO-FAKE-05"),
    (204, 25, "FAKE-R", 143, "PO", "PO-FAKE-\n07"), (205, 26, "FAKE-A", 50, None, None),
    (203, 27, "FAKE-A", 7, None, None),                                   # unlinked, before the oldest open order
]
FAKE_PI = [(301, "PI-FAKE-01", "2026-12-12", "ZZ-CR-B", "Vendor B", "F")]
FAKE_PIDTL = [(301, 31, "FAKE-D", 1)]
# FromDocType, FromDocKey, FromDocDtlKey, ToDocType, ToDocKey, ToDocDtlKey, Qty
FAKE_DOCTRANSFER = [
    ("PO", 101, 2, "GR", 201, 21, 2), ("PO", 103, 7, "GR", 202, 23, 12), ("PO", 105, 9, "GR", 203, 24, 3),
    ("PO", 107, 10, "GR", 204, 25, 143), ("PO", 103, 12, "PI", 301, 31, 1),
    ("PG", 101, 1, "PI", 301, 31, 1),                                     # a link from another document type
]
MASTER = {
    code: {"ItemCode": code, "ItemDescription": "Fake " + code, "ItemBrand": "FAKE-BRD", "StockControl": stock,
           "StockSize": "M", "StockColour": "NAVY"}
    for code, stock in (("FAKE-A", "T"), ("FAKE-B", "T"), ("FAKE-C", "T"), ("FAKE-D", "T"), ("FAKE-R", "T"),
                        ("FAKE-FEE", "F"))
}
HEADER = {"job": "fake", "run_id": "0" * 32, "as_of_local": "2026-12-22T15:00:06+08:00", "timezone": "Asia/Singapore"}


def sqlite_text(sql):
    """T-SQL to SQLite for these reads only. Fails when an expression it does not know is left."""
    s = sql.replace("COUNT_BIG(*)", "COUNT(*)").replace("N'", "'")
    s = re.sub(r"CAST\((\w+)\.DocDate AS date\)", r"date(\1.DocDate)", s)
    for left in ("COUNT_BIG", "AS date)", "ISNULL", "DATEDIFF"):
        if left in s:
            raise AssertionError("untranslated T-SQL: " + left)
    return s


def read_rows(**tables):
    import sqlite3
    data = {
        "PO (DocKey, DocNo, DocDate, CreditorCode, CreditorName, Cancelled)": tables.get("po", FAKE_PO),
        "PODTL (DocKey, DtlKey, ItemCode, Qty, TransferedQty)": tables.get("podtl", FAKE_PODTL),
        "GR (DocKey, DocNo, DocDate, CreditorCode, CreditorName, Cancelled)": FAKE_GR,
        "GRDTL (DocKey, DtlKey, ItemCode, Qty, FromDocType, FromDocNo)": FAKE_GRDTL,
        "PI (DocKey, DocNo, DocDate, CreditorCode, CreditorName, Cancelled)": FAKE_PI,
        "PIDTL (DocKey, DtlKey, ItemCode, Qty)": FAKE_PIDTL,
        "DocTransfer (FromDocType, FromDocKey, FromDocDtlKey, ToDocType, ToDocKey, ToDocDtlKey, Qty)":
            tables.get("transfer", FAKE_DOCTRANSFER),
    }
    con = sqlite3.connect(":memory:")
    try:
        con.execute("ATTACH ':memory:' AS dbo")
        for table, rows in data.items():
            con.execute("CREATE TABLE dbo." + table)
            if rows:
                con.executemany("INSERT INTO dbo.%s VALUES (%s)" % (table.split(" ")[0], ", ".join("?" * len(rows[0]))),
                                rows)
        out = {}
        for name, sql in orders.queries().items():
            cur = con.execute(sqlite_text(sql))
            cols = [c[0] for c in cur.description]
            out[name] = [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        con.close()
    for rows in out.values():  # the types the SQL Server driver gives the exporter
        for r in rows:
            for k in ("PoDay", "DocDay", "GrDay"):
                if k in r:
                    r[k] = date.fromisoformat(r[k])
            for k in ("Ordered", "Received", "Units"):
                if k in r:
                    r[k] = Decimal(str(r[k]))
    return out


def build(rows=None, recent_days=40, exclude=(), stale=70):
    return orders.build(rows or read_rows(), MASTER, lambda code: MASTER.get(code, {}).get("StockControl") == "F",
                        {c.upper() for c in exclude}, lambda item: orders.analysis.item_attributes(
                            item, orders.analysis.DEFAULT_ANALYSIS["attributes"]),
                        TODAY, recent_days, stale, HEADER)


def table(payload, name):
    fields = payload[name + "_fields"]
    return [dict(zip(fields, r)) for r in payload[name]]


class QueryTextTests(unittest.TestCase):
    def test_reads_are_fixed_read_only_selects_without_parameters(self):
        self.assertEqual(list(orders.queries()), ["order_items", "receipts", "unlinked"])
        forbidden = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|ALTER|CREATE|DROP|EXEC|EXECUTE|TRUNCATE|GRANT|INTO)\b", re.I)
        for name, sql in orders.queries().items():
            with self.subTest(name):
                self.assertIsNone(forbidden.search(sql))
                self.assertTrue(sql.startswith("SELECT"))
                for word in ("NOLOCK", "SNAPSHOT", "CHANGELOG", ";", "?", "*,"):
                    self.assertNotIn(word, sql.upper())

    def test_only_the_order_key_and_number_leave_sql_server(self):
        for name, columns in (
            ("order_items", ["PoKey", "PoNo", "PoDay", "VendorName", "Cancelled", "ItemCode", "Ordered", "Received", "PoLines"]),
            ("receipts", ["PoKey", "ItemCode", "DocKind", "DocDay", "Units"]),
            ("unlinked", ["ItemCode", "VendorName", "GrDay", "Units", "GrLines"]),
        ):
            with self.subTest(name):
                sql = orders.queries()[name]
                select = sql.split("FROM (", 1)[0]
                self.assertEqual(re.findall(r"(?:s\.|AS )(\w+)(?=,|\s*$)", select.replace("\n", " ").strip()), columns)
                self.assertEqual(sql.count("DocNo"), 1 if name == "order_items" else 0)
                for word in ("Price", "Amount", "SubTotal", "Tax", "Discount", "Cost", "UDF_", "DeliveryDate"):
                    self.assertNotIn(word.lower(), sql.lower())
                self.assertNotIn("CreditorCode", select)

    def test_receipts_are_linked_by_key_never_by_document_number(self):
        for sql in orders.queries().values():
            self.assertNotIn("FromDocNo", sql)
        self.assertIn("t.ToDocDtlKey = g.DtlKey", orders.queries()["unlinked"])
        self.assertIn("l.DtlKey = t.FromDocDtlKey", orders.queries()["receipts"])


class BuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = build()

    def line(self, key, item, payload=None):
        found = [r for r in table(payload or self.payload, "lines") if (r["order"], r["item"]) == (key, item)]
        return found[0] if found else None

    def test_header(self):
        p = self.payload
        self.assertEqual((p["schema"], p["schema_version"], p["stale_after_minutes"]), ("xb.ac2.purchase_orders_open", 1, 70))
        self.assertEqual((p["as_of_local"], p["run_id"]), (HEADER["as_of_local"], HEADER["run_id"]))

    def test_renumbered_order_receipt_is_linked_once_and_never_unlinked(self):
        # The receipt's FromDocNo holds the old number. Linked by number it would look unlinked, and its 143 units
        # would come off PO-FAKE-08 as well.
        self.assertEqual((self.line("107", "FAKE-R")["ordered"], self.line("107", "FAKE-R")["received"]), (143, 143))
        self.assertEqual(self.line("108", "FAKE-R")["received"], 0)
        self.assertEqual([r for r in table(self.payload, "unlinked") if r["item"] == "FAKE-R"], [])
        self.assertEqual([(r["order"], r["kind"], r["day"], r["units"]) for r in table(self.payload, "receipts")
                          if r["item"] == "FAKE-R"], [("107", "GR", "2026-11-19", 143)])

    def test_every_order_is_listed_by_key_with_a_clean_number_and_its_state(self):
        rows = {r["key"]: r for r in table(self.payload, "orders")}
        self.assertEqual(sorted(rows), ["101", "102", "103", "104", "105", "106", "107", "108"])
        self.assertEqual((rows["102"]["no"], rows["106"]["no"]), ("PO-FAKE-02", "po_fake 06"))
        self.assertEqual({k: r["state"] for k, r in rows.items()}, {
            "101": "open", "102": "open", "103": "received", "104": "cancelled", "105": "closed", "106": "closed",
            "107": "received", "108": "open"})
        self.assertEqual([self.payload["vendors"][rows[k]["vendor"]] for k in ("101", "103")], ["Vendor A", "Vendor B"])

    def test_units_are_summed_per_order_and_item(self):
        self.assertEqual(self.line("102", "FAKE-A"), {"order": "102", "item": "FAKE-A", "ordered": 10, "received": 0, "lines": 2})
        self.assertEqual((self.line("101", "FAKE-B")["ordered"], self.line("101", "FAKE-B")["received"]), (5, 2))

    def test_recent_window_keeps_a_newly_received_order_and_drops_an_old_one(self):
        self.assertEqual(self.line("103", "FAKE-C")["received"], 12)
        self.assertIsNone(self.line("105", "FAKE-B"))
        self.assertIsNone(self.line("104", "FAKE-C"), "a cancelled order keeps its row in orders only")
        self.assertIsNone(self.line("103", "FAKE-C", build(recent_days=5)))
        self.assertIsNotNone(self.line("103", "FAKE-C", build(recent_days=10)))

    def test_a_purchase_invoice_made_from_an_order_counts_with_its_own_date_and_kind(self):
        self.assertEqual(self.line("103", "FAKE-D")["received"], 1)
        self.assertEqual([(r["kind"], r["day"], r["units"]) for r in table(self.payload, "receipts") if r["item"] == "FAKE-D"],
                         [("PI", "2026-12-12", 1)])

    def test_unlinked_receipts_start_at_the_oldest_open_order(self):
        # 20 Jul is before the oldest open order (5 Aug); the cancelled receipt of 50 never counts.
        got = [(r["item"], self.payload["vendors"][r["vendor"]], r["day"], r["units"]) for r in table(self.payload, "unlinked")]
        self.assertEqual(got, [("FAKE-A", "Vendor A", "2026-09-20", 24)])
        self.assertEqual((self.payload["counts"]["unlinked_lines"], self.payload["counts"]["unlinked_units"]), (1, 24))

    def test_items_not_in_stock_and_excluded_codes_are_left_out_and_counted(self):
        self.assertIsNone(self.line("101", "FAKE-FEE"))
        self.assertEqual(self.payload["counts"]["left_out_rows"], 1)
        self.assertIsNone(self.line("101", "FAKE-A", build(exclude=["fake-a"])))

    def test_items_carry_name_brand_size_and_colour(self):
        rows = {r["item"]: r for r in table(self.payload, "items")}
        self.assertEqual((rows["FAKE-A"]["description"], rows["FAKE-A"]["brand"], rows["FAKE-A"]["size"], rows["FAKE-A"]["colour"]),
                         ("Fake FAKE-A", "FAKE-BRD", "M", "NAVY"))
        self.assertEqual(sorted(rows), sorted({r["item"] for r in table(self.payload, "lines")}
                                              | {r["item"] for r in table(self.payload, "unlinked")}))

    def test_an_item_missing_from_the_master_is_kept(self):
        payload = build(read_rows(podtl=[(101, 1, "FAKE-NEW", 3, 0)], transfer=[]))
        self.assertEqual(self.line("101", "FAKE-NEW", payload)["ordered"], 3)
        self.assertEqual([r for r in table(payload, "items") if r["item"] == "FAKE-NEW"][0]["description"], "")

    def test_counts_add_up_and_receipts_that_differ_from_autocount_are_counted(self):
        c = self.payload["counts"]
        lines = table(self.payload, "lines")
        self.assertEqual((c["orders"], c["open_orders"]), (8, 3))
        self.assertEqual(c["open_units"], sum(max(r["ordered"] - r["received"], 0) for r in lines))
        self.assertEqual(c["receipt_gaps"], 0)
        broken = build(read_rows(transfer=[t for t in FAKE_DOCTRANSFER if t[0:3] != ("PO", 101, 2)]))
        self.assertEqual(broken["counts"]["receipt_gaps"], 1)

    def test_no_creditor_code_receipt_number_or_money_in_the_file(self):
        flat = json.dumps(self.payload)
        for secret in ("ZZ-CR-", "GR-FAKE", "PI-FAKE", "\\n"):
            self.assertNotIn(secret, flat)
        for word in ("price", "cost", "amount", "tax", "discount"):
            self.assertNotIn(word, flat.lower())

    def test_an_empty_book_builds_an_empty_file(self):
        payload = build({"order_items": [], "receipts": [], "unlinked": []})
        self.assertEqual((payload["orders"], payload["lines"], payload["unlinked"], payload["counts"]["open_units"]), ([], [], [], 0))


class SettingsTests(unittest.TestCase):
    def test_enabled_is_off_by_default(self):
        self.assertEqual(orders.DEFAULT_PURCHASE_ORDERS, {"enabled": False, "recent_days": 30})


if __name__ == "__main__":
    unittest.main()
