"""Offline tests for the purchase documents file of the bill check (#197 row 24, slice purchase-lines).

The SELECT texts run for real, unchanged, against an in-memory SQLite database that holds made-up tables under the
same names. SQL Server's GETDATE() is a stand-in here, and dates are day numbers, so GETDATE() - n works in both.
No SQL Server, AutoCount or Drive is touched. Every document, supplier, item and amount here is invented.
"""

import contextlib
import gzip
import io
import json
import sqlite3
import threading
import time
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from tests import test_autocount_arap_aging as base

arap = base.arap
docs = arap.purchase_documents

STATUS_KEYS = ("purchase_documents_status", "purchase_documents_problem", "purchase_documents_counts")
TODAY = base.SQL_NOW.date()
DECIMALS = ("CurrencyRate", "Qty", "UnitPrice", "DiscountAmt", "SubTotal", "SubTotalExTax", "Tax", "TransferedQty", "Units",
            "FOCQty", "FOCTransferedQty", "FreeUnits")

HEADER = ("DocKey", "DocNo", "DocDate", "CreditorCode", "CurrencyCode", "CurrencyRate", "InclusiveTax", "Ref",
          "Cancelled")
LINE = ("DocKey", "DtlKey", "ItemCode", "UOM", "Qty", "UnitPrice", "DiscountAmt", "SubTotal", "SubTotalExTax",
        "TaxCode", "Tax", "FOCQty")
TABLES = {
    "PO": (*HEADER, "Description"),
    "PODTL": (*LINE, "TransferedQty", "FOCTransferedQty"),
    "GR": (*HEADER, "SupplierDONo"),
    "GRDTL": LINE,
    "PI": (*HEADER, "SupplierDONo", "SupplierInvoiceNo"),
    "PIDTL": LINE,
    "DocTransfer": ("FromDocType", "FromDocKey", "FromDocDtlKey", "ToDocType", "ToDocKey", "ToDocDtlKey", "Qty", "FOCQty"),
    "PR": HEADER,
}


def header(key, number, days_ago=30, **fields):
    row = {"DocKey": key, "DocNo": number, "DocDate": TODAY - timedelta(days=days_ago), "CreditorCode": "400-E001",
           "CurrencyCode": "USD", "CurrencyRate": "1.350000000000", "InclusiveTax": "T", "Ref": None, "Cancelled": "F"}
    return dict(row, **fields)


def line(doc, key, item, qty, price="10.00000000", **fields):
    amount = str((Decimal(qty) * Decimal(price)).quantize(Decimal("0.01")))
    row = {"DocKey": doc, "DtlKey": key, "ItemCode": item, "UOM": "PCS", "Qty": qty, "UnitPrice": price,
           "DiscountAmt": "0.00", "SubTotal": amount, "SubTotalExTax": amount, "TaxCode": None, "Tax": "0.00", "FOCQty": "0.00000000"}
    return dict(row, **fields)


def link(source, target, qty, free="0.00000000"):
    """((kind, document key, line key), (kind, document key, line key), units, free units)"""
    return dict(zip(TABLES["DocTransfer"], (*source, *target, qty, free)))


def example():
    """Two orders, two receipts and two bills.

    Bill 31 covers receipt 21 (goods of BOTH orders) and part of receipt 22. Bill 32 takes the rest of receipt 22.
    Receipt line 223 (free goods) has no order and no bill.
    """
    return {
        "PO": [header(11, "PO-FAKE-1", 60, Description="Made from the invoice", Ref="SO 1"),
               header(12, "PO-FAKE-2", 55, Description="PURCHASE ORDER")],
        "PODTL": [line(11, 111, "ITEM-A", "10", TransferedQty="10"), line(11, 112, "ITEM-B", "5", TransferedQty="4"),
                  line(12, 121, "ITEM-A", "6", "11.50000000", TransferedQty="6")],
        "GR": [header(21, "GR-FAKE-1", 40, SupplierDONo="DO 1"), header(22, "GR-FAKE-2", 35, SupplierDONo=None)],
        "GRDTL": [line(21, 211, "ITEM-A", "10"), line(21, 212, "ITEM-A", "2", "11.50000000"),
                  line(22, 221, "ITEM-B", "4"), line(22, 222, "ITEM-A", "4", "11.50000000"),
                  line(22, 223, "ITEM-FREE", "1", "0.00000000")],
        "PI": [header(31, "PI-FAKE-1", 20, SupplierInvoiceNo="INV 1", SupplierDONo="DO 1", Ref="note"),
               header(32, "PI-FAKE-2", 10, SupplierInvoiceNo="INV 2", SupplierDONo=None)],
        "PIDTL": [line(31, 311, "ITEM-A", "10", DiscountAmt="5.50", SubTotal="94.50", SubTotalExTax="86.70",
                       TaxCode="TX-9", Tax="7.80"),
                  line(31, 312, "ITEM-A", "2", "11.50000000"), line(31, 313, "ITEM-B", "3"),
                  line(32, 321, "ITEM-B", "1"), line(32, 322, "ITEM-A", "4", "11.50000000")],
        "DocTransfer": [
            link(("PO", 11, 111), ("GR", 21, 211), "10"), link(("PO", 12, 121), ("GR", 21, 212), "2"),
            link(("PO", 11, 112), ("GR", 22, 221), "4"), link(("PO", 12, 121), ("GR", 22, 222), "4"),
            link(("GR", 21, 211), ("PI", 31, 311), "10"), link(("GR", 21, 212), ("PI", 31, 312), "2"),
            link(("GR", 22, 221), ("PI", 31, 313), "3"), link(("GR", 22, 221), ("PI", 32, 321), "1"),
            link(("GR", 22, 222), ("PI", 32, 322), "4"),
        ],
        "PR": [],
    }


BOOKS = []


def day_number(value):
    return value.toordinal()


def book(data=None, without=()):
    """The made-up AutoCount tables, under the schema name dbo, so the real SELECT texts run unchanged."""
    db = sqlite3.connect(":memory:", check_same_thread=False)  # the export reads on a thread of its own
    BOOKS.append(db)
    db.create_function("GETDATE", 0, lambda: day_number(TODAY) + 0.6)
    db.execute("ATTACH ':memory:' AS dbo")
    for table, columns in TABLES.items():
        if table in without:
            continue
        db.execute("CREATE TABLE dbo.%s (%s)" % (table, ", ".join(columns)))
        for row in (data or example())[table]:
            cells = [day_number(row[c]) if isinstance(row.get(c), date) else row.get(c) for c in columns]
            db.execute("INSERT INTO dbo.%s VALUES (%s)" % (table, ", ".join("?" * len(columns))), cells)
    return db


def driver_row(row):
    """The types the SQL Server driver gives: decimal and datetime."""
    for name in DECIMALS:
        if isinstance(row.get(name), str):
            row[name] = Decimal(row[name])
    if isinstance(row.get("DocDate"), int):
        row["DocDate"] = datetime.combine(date.fromordinal(row["DocDate"]), datetime.min.time())
    return row


class DocumentsSession(base.FakeSession):
    """The documents' own connection: the committed SELECT texts, run on the made-up tables."""

    def __init__(self, *books, change=None, **kwargs):
        super().__init__([{}], **kwargs)
        self.books = books or (book(),)
        self.change = change
        self.reads = []

    def read_rows(self, key):
        if self.lock_timeout:
            raise arap.SourceLockTimeout("lock")
        turn = self.reads.count(key)
        self.reads.append(key)
        try:
            cursor = self.books[min(turn, len(self.books) - 1)].execute(docs.QUERIES[key])
        except sqlite3.OperationalError as exc:
            raise arap.SourceReadError("SQL read failed") from exc  # as SqlServerSession does
        names = [c[0] for c in cursor.description]
        rows = [driver_row(dict(zip(names, row))) for row in cursor.fetchall()]
        return self.change(key, rows) if self.change else rows


class DocumentsTestCase(base.TempDirTestCase):
    def tearDown(self):
        while BOOKS:
            BOOKS.pop().close()

    def on(self, **overrides):
        return self.settings(delivery=True, purchase_documents={"enabled": True}, **overrides)

    def run_documents(self, *sessions, settings=None, data=None, **kwargs):
        """One whole export run: the AR/AP connection first, then the documents' own connection(s)."""
        data = data if data is not None else base.fixture_data()
        source = base.FakeSource(sessions=[base.FakeSession([data]), *(sessions or [DocumentsSession()])])
        return self.run_export(settings=settings or self.on(), source=source, **kwargs)

    def published(self, root="drive"):
        return json.loads(gzip.decompress((self.tmp / root / docs.FILE_NAME).read_bytes()))

    def documents_of(self, data):
        result = self.run_documents(DocumentsSession(book(data)))
        self.assertEqual([result[k] for k in STATUS_KEYS[:2]], ["updated", None])
        return self.published()

    def saved_status(self):
        return json.loads((self.tmp / "drive" / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"))

    def assert_arap_set_published(self, result):
        self.assertEqual((result["status"], result["delivery_status"]), ("success", "handed_to_drive_sync_folder"))
        for root in ("archive", "drive"):
            manifest = json.loads((self.tmp / root / arap.LATEST_MANIFEST_NAME).read_text(encoding="utf-8"))
            self.assertEqual(manifest["run_id"], result["run_id"])
            for name, entry in manifest["files"].items():
                self.assertEqual(arap.stock.file_sha256(self.tmp / root / name), entry["sha256"], name)
        self.assertEqual(self.saved_status()["run_id"], result["run_id"])
        self.assertFalse((self.tmp / "archive" / arap.LOCK_NAME).exists(), "the lock is released")


def by_number(payload, kind):
    return {doc["number"]: doc for doc in payload[kind]}


def lines_of(payload, kind, number):
    return {row["key"]: row for row in by_number(payload, kind)[number]["lines"]}


class ContentTests(DocumentsTestCase):
    def test_the_file_holds_orders_receipts_and_invoices_line_by_line(self):
        result = self.run_documents()
        self.assert_arap_set_published(result)
        self.assertEqual([result[k] for k in STATUS_KEYS], ["updated", None, {
            "orders": 2, "order_lines": 3, "receipts": 2, "receipt_lines": 5, "invoices": 2, "invoice_lines": 5,
            "links_without_document": 0}])
        payload = self.published()
        self.assertEqual((payload["schema"], payload["schema_version"]), ("xb.ac2.purchase_documents", 1))
        self.assertEqual(payload["as_at_local"], result["as_at_local"])
        self.assertEqual(payload["from_day"], (TODAY - timedelta(days=400)).isoformat())
        self.assertEqual(payload["counts"], result["purchase_documents_counts"])
        self.assertEqual((self.tmp / "archive" / docs.FILE_NAME).read_bytes(),
                         (self.tmp / "drive" / docs.FILE_NAME).read_bytes())

        order = by_number(payload, "orders")["PO-FAKE-1"]
        self.assertEqual({k: v for k, v in order.items() if k != "lines"}, {
            "key": "11", "number": "PO-FAKE-1", "day": (TODAY - timedelta(days=60)).isoformat(),
            "supplier_code": "400-E001", "currency": "USD", "rate": "1.35", "tax_inclusive": True,
            "supplier_reference": "", "reference": "SO 1", "description": "Made from the invoice"})
        self.assertEqual([(r["item"], r["quantity"], r["received"]) for r in order["lines"]],
                         [("ITEM-A", "10", "10"), ("ITEM-B", "5", "4")])

        receipt = by_number(payload, "receipts")["GR-FAKE-1"]
        self.assertEqual((receipt["supplier_reference"], receipt["reference"]), ("DO 1", ""))
        self.assertNotIn("description", receipt)

        invoice = by_number(payload, "invoices")["PI-FAKE-1"]
        self.assertEqual((invoice["supplier_reference"], invoice["supplier_delivery"], invoice["reference"]),
                         ("INV 1", "DO 1", "note"))
        self.assertEqual(invoice["lines"][0], {
            "key": "311", "item": "ITEM-A", "quantity": "10", "free_quantity": "0", "unit": "PCS", "unit_price": "10", "discount": "5.5",
            "amount": "94.5", "amount_before_tax": "86.7", "tax_code": "TX-9", "tax_amount": "7.8",
            "sources": [{"kind": "GR", "key": "21", "line": "211", "quantity": "10", "free_quantity": "0"}]})

    def test_one_bill_over_several_orders_and_part_of_a_receipt_links_line_by_line(self):
        payload = self.documents_of(example())
        receipts = {doc["key"]: doc for doc in payload["receipts"]}

        def receipt_numbers(number):
            return sorted((receipts[s["key"]]["number"], s["line"], s["quantity"])
                          for row in by_number(payload, "invoices")[number]["lines"] for s in row["sources"])

        self.assertEqual(receipt_numbers("PI-FAKE-1"),
                         [("GR-FAKE-1", "211", "10"), ("GR-FAKE-1", "212", "2"), ("GR-FAKE-2", "221", "3")])
        self.assertEqual(receipt_numbers("PI-FAKE-2"), [("GR-FAKE-2", "221", "1"), ("GR-FAKE-2", "222", "4")])
        # One receipt with goods of both orders, and the units billed so far on each receipt line.
        first, second = lines_of(payload, "receipts", "GR-FAKE-1"), lines_of(payload, "receipts", "GR-FAKE-2")
        self.assertEqual([(s["kind"], s["key"]) for r in first.values() for s in r["sources"]], [("PO", "11"), ("PO", "12")])
        self.assertEqual({k: r["billed"] for k, r in {**first, **second}.items()},
                         {"211": "10", "212": "2", "221": "4", "222": "4", "223": "0"})
        self.assertEqual(second["223"]["sources"], [])

    def test_a_line_made_from_two_receipt_lines_names_both(self):
        data = example()
        data["PIDTL"] = [r for r in data["PIDTL"] if r["DtlKey"] != 312]
        data["PIDTL"][0].update(Qty="12")
        data["DocTransfer"][5] = link(("GR", 21, 212), ("PI", 31, 311), "2")
        row = lines_of(self.documents_of(data), "invoices", "PI-FAKE-1")["311"]
        self.assertEqual([(s["line"], s["quantity"]) for s in row["sources"]], [("211", "10"), ("212", "2")])

    def test_the_same_key_in_two_kinds_of_document_is_never_mixed_up(self):
        data = example()
        for table in ("PO", "PODTL", "GR", "GRDTL"):  # order 11 becomes 21, the key of a receipt
            for row in data[table]:
                row["DocKey"] = {11: 21}.get(row["DocKey"], row["DocKey"])
        for row in data["PODTL"]:
            row["DtlKey"] = {111: 211}.get(row["DtlKey"], row["DtlKey"])
        data["DocTransfer"][0] = link(("PO", 21, 211), ("GR", 21, 211), "10")
        data["DocTransfer"][2] = link(("PO", 21, 112), ("GR", 22, 221), "4")
        data["PIDTL"].append(line(32, 323, "ITEM-A", "1"))  # straight from the order line that shares its key
        data["DocTransfer"].append(link(("PO", 21, 211), ("PI", 32, 323), "1"))
        payload = self.documents_of(data)
        self.assertEqual(lines_of(payload, "receipts", "GR-FAKE-1")["211"]["sources"],
                         [{"kind": "PO", "key": "21", "line": "211", "quantity": "10", "free_quantity": "0"}])
        self.assertEqual(lines_of(payload, "receipts", "GR-FAKE-1")["211"]["billed"], "10")

    def test_free_units_stand_beside_the_paid_ones_on_lines_and_links(self):
        """AutoCount keeps free units apart from Qty: 12 for the price of 10 is Qty 10 and FOCQty 2."""
        data = example()
        data["PODTL"][1].update(FOCQty="3", FOCTransferedQty="2")
        data["GRDTL"][2].update(FOCQty="2")
        data["DocTransfer"][2] = link(("PO", 11, 112), ("GR", 22, 221), "4", "2")
        data["PIDTL"][2].update(FOCQty="1.50000000")
        data["DocTransfer"][6] = link(("GR", 22, 221), ("PI", 31, 313), "3", "1.50000000")
        data["DocTransfer"][7] = link(("GR", 22, 221), ("PI", 32, 321), "1", "0.50000000")
        payload = self.documents_of(data)
        order, receipt = lines_of(payload, "orders", "PO-FAKE-1")["112"], lines_of(payload, "receipts", "GR-FAKE-2")["221"]
        bill = lines_of(payload, "invoices", "PI-FAKE-1")["313"]
        self.assertEqual([order[k] for k in ("quantity", "free_quantity", "received", "received_free")], ["5", "3", "4", "2"])
        self.assertEqual([receipt[k] for k in ("quantity", "free_quantity", "billed", "billed_free")], ["4", "2", "4", "2"])
        self.assertEqual([(s["quantity"], s["free_quantity"]) for s in receipt["sources"]], [("4", "2")])
        self.assertEqual((bill["quantity"], bill["free_quantity"]), ("3", "1.5"))
        self.assertEqual([(s["quantity"], s["free_quantity"]) for s in bill["sources"]], [("3", "1.5")])
        # The next receipt line has none, and says 0.
        other = lines_of(payload, "receipts", "GR-FAKE-2")["222"]
        self.assertEqual((other["free_quantity"], other["billed_free"]), ("0", "0"))

    def test_free_units_nobody_filled_in_are_unknown_not_zero(self):
        data = example()
        data["GRDTL"][2].update(FOCQty=None)
        data["DocTransfer"][6] = link(("GR", 22, 221), ("PI", 31, 313), "3", None)
        data["DocTransfer"][7] = link(("GR", 22, 221), ("PI", 32, 321), "1", "1")
        payload = self.documents_of(data)
        receipt = lines_of(payload, "receipts", "GR-FAKE-2")["221"]
        self.assertEqual([receipt[k] for k in ("free_quantity", "billed", "billed_free")], ["", "4", ""])
        self.assertEqual(lines_of(payload, "invoices", "PI-FAKE-1")["313"]["sources"][0]["free_quantity"], "")

    def test_an_old_order_that_a_new_bill_was_made_from_comes_along(self):
        data = example()
        data["PO"].append(header(13, "PO-FAKE-OLD", 500))
        data["PODTL"].append(line(13, 131, "ITEM-C", "1", TransferedQty="1"))
        data["PIDTL"].append(line(32, 323, "ITEM-C", "1"))
        data["DocTransfer"].append(link(("PO", 13, 131), ("PI", 32, 323), "1"))
        payload = self.documents_of(data)
        self.assertIn("PO-FAKE-OLD", by_number(payload, "orders"))
        self.assertEqual(payload["counts"]["links_without_document"], 0)

    def test_a_return_that_is_cancelled_or_too_old_to_matter_changes_nothing(self):
        data = example()
        data["PR"] = [header(41, "PR-FAKE-1", Cancelled="T"), header(42, "PR-FAKE-2", 401)]
        data["DocTransfer"] += [link(("GR", 22, 221), ("PR", 41, 411), "1"),  # AutoCount keeps the links of a cancelled document
                                link(("GR", 99, 991), ("PR", 42, 421), "1"), link(("GR", 99, 991), ("GT", 51, 511), "1")]
        self.assertEqual(self.documents_of(data), self.documents_of(example()))

    def test_an_invoice_made_straight_from_an_order_names_the_order(self):
        data = example()
        data["PIDTL"].append(line(32, 323, "ITEM-B", "1"))
        data["DocTransfer"].append(link(("PO", 11, 112), ("PI", 32, 323), "1"))
        row = lines_of(self.documents_of(data), "invoices", "PI-FAKE-2")["323"]
        self.assertEqual(row["sources"], [{"kind": "PO", "key": "11", "line": "112", "quantity": "1", "free_quantity": "0"}])

    def test_cancelled_documents_and_their_links_are_left_out(self):
        data = example()
        data["PI"][1]["Cancelled"] = "T"
        data["PO"].append(header(13, "PO-FAKE-3", Cancelled="T"))
        payload = self.documents_of(data)
        self.assertEqual(list(by_number(payload, "invoices")), ["PI-FAKE-1"])
        self.assertEqual(sorted(by_number(payload, "orders")), ["PO-FAKE-1", "PO-FAKE-2"])
        # AutoCount keeps the link rows of a cancelled bill. Its units are free to bill again.
        billed = {k: r["billed"] for k, r in lines_of(payload, "receipts", "GR-FAKE-2").items()}
        self.assertEqual(billed, {"221": "3", "222": "0", "223": "0"})

    def test_a_link_row_of_a_deleted_line_does_not_count_as_billed(self):
        data = example()
        data["PIDTL"] = [r for r in data["PIDTL"] if r["DtlKey"] != 313]
        payload = self.documents_of(data)
        self.assertEqual(lines_of(payload, "receipts", "GR-FAKE-2")["221"]["billed"], "1")

    def test_older_documents_come_along_only_when_a_recent_one_is_made_from_them(self):
        data = example()
        for row in (*data["PO"], *data["GR"]):
            row["DocDate"] = TODAY - timedelta(days=500)
        data["PI"][0]["DocDate"] = TODAY - timedelta(days=450)  # an old bill that took part of receipt 22
        data["PO"].append(header(13, "PO-FAKE-OLD", 401))
        data["PO"].append(header(14, "PO-FAKE-EDGE", 400))
        payload = self.documents_of(data)
        self.assertEqual(list(by_number(payload, "invoices")), ["PI-FAKE-2"])
        self.assertEqual(list(by_number(payload, "receipts")), ["GR-FAKE-2"])
        self.assertEqual(sorted(by_number(payload, "orders")), ["PO-FAKE-1", "PO-FAKE-2", "PO-FAKE-EDGE"])
        # The units the old bill took are still counted, so they do not look unbilled.
        self.assertEqual(lines_of(payload, "receipts", "GR-FAKE-2")["221"]["billed"], "4")

    def test_a_link_to_a_document_that_is_not_there_is_kept_and_counted(self):
        data = example()
        data["GR"][0]["Cancelled"] = "T"
        payload = self.documents_of(data)
        self.assertEqual(payload["counts"]["links_without_document"], 2)
        self.assertEqual(lines_of(payload, "invoices", "PI-FAKE-1")["311"]["sources"][0]["key"], "21")

    def test_amounts_are_plain_text_and_an_unknown_value_is_empty(self):
        data = example()
        data["PIDTL"][1].update(Qty="1000.00000000", UnitPrice="0.12345678", SubTotal="-0.00", Tax=None, ItemCode=None)
        data["PO"][1].update(Description=None, CurrencyRate="150.000000000000")
        data["PO"][0].update(DocNo=" PO-FAKE-1\r\n")
        payload = self.documents_of(data)
        row = lines_of(payload, "invoices", "PI-FAKE-1")["312"]
        self.assertEqual([row[k] for k in ("quantity", "unit_price", "amount", "tax_amount", "item")],
                         ["1000", "0.12345678", "0", "", ""])
        self.assertEqual(by_number(payload, "orders")["PO-FAKE-2"]["rate"], "150")
        self.assertEqual(by_number(payload, "orders")["PO-FAKE-2"]["description"], "")
        self.assertIn("PO-FAKE-1", by_number(payload, "orders"))

    def test_the_queries_only_read_and_never_ask_for_names_or_contacts(self):
        for text in docs.QUERIES.values():
            arap.assert_read_only(text)
            for word in ("CreditorName", "Address", "Phone", "Attention", "Note", "UserID", "Debtor", "*"):
                self.assertNotIn(word, text)
        self.assertLessEqual(set(docs.QUERIES), set(arap.all_query_texts()))
        self.assertFalse(set(docs.QUERIES) & (set(arap.BUSINESS_QUERY_KEYS) | set(arap.ap_lists.QUERIES)))

    def test_the_real_database_session_sends_every_read(self):
        sent = []

        class Connection:
            def cursor(self):
                class Cursor:
                    description = [("DocKey",)]

                    def execute(self, sql):
                        sent.append(sql)

                    def fetchall(self):
                        return [(1,)]

                return Cursor()

        session = arap.SqlServerSession(Connection(), self.on(), RuntimeError)
        self.assertEqual([session.read_rows(key) for key in docs.QUERIES], [[{"DocKey": 1}]] * 8)
        self.assertEqual(sent[2:], list(docs.QUERIES.values()))


class SeparationTests(DocumentsTestCase):
    """The file is an extra. Whatever happens to it, the AR/AP set, emails, status and exit code are as without it."""

    def assert_kept(self, status, problem, *sessions, settings=None):
        self.run_documents()
        before = {r: (self.tmp / r / docs.FILE_NAME).read_bytes() for r in ("archive", "drive")}
        result = self.run_documents(*sessions, settings=settings)
        self.assert_arap_set_published(result)
        self.assertEqual([result[k] for k in STATUS_KEYS], [status, problem, None])
        self.assertEqual({r: (self.tmp / r / docs.FILE_NAME).read_bytes() for r in ("archive", "drive")}, before)
        self.assertEqual([self.saved_status()[k] for k in ("status", *STATUS_KEYS)], ["success", status, problem, None])
        return result

    def test_a_missing_table_or_column_keeps_the_last_file(self):
        for table in TABLES:
            with self.subTest(table):
                self.assert_kept("read_failed", None, DocumentsSession(book(without=(table,))))
        for table, column in (("PO", "Description"), ("GRDTL", "Tax"), ("PI", "SupplierInvoiceNo"), ("PIDTL", "FOCQty")):
            with self.subTest(table=table, column=column):
                db = book()
                db.execute("ALTER TABLE dbo.%s DROP COLUMN %s" % (table, column))
                self.assert_kept("read_failed", None, DocumentsSession(db))

    def test_empty_data_keeps_the_last_file_and_says_so(self):
        for tables in (("PO", "PODTL"), ("GRDTL",), ("PIDTL",), tuple(TABLES)):
            with self.subTest(tables):
                self.assert_kept("not_usable", "empty", DocumentsSession(book(dict(example(), **{t: [] for t in tables}))))

    def test_odd_data_keeps_the_last_file_and_names_the_reason(self):
        def changed(query, **fields):
            return lambda key, rows: [dict(r, **fields) for r in rows] if key == query else rows

        def doubled(query):
            return lambda key, rows: rows + rows[:1] if key == query else rows

        cases = {
            "a number that is not one": ("odd_value", changed("purchase_invoice_lines", UnitPrice="ten")),
            "a number that is not finite": ("odd_value", changed("purchase_order_lines", Qty=Decimal("NaN"))),
            "no date": ("odd_value", changed("purchase_receipts", DocDate=None)),
            "no number": ("odd_value", changed("purchase_invoices", DocNo="  ")),
            "an unknown tax mark": ("odd_value", changed("purchase_invoices", InclusiveTax="Y")),
            "a link without units": ("odd_value", changed("purchase_links", Units=None)),
            "a document twice": ("repeated_key", doubled("purchase_receipts")),
            "a line twice": ("repeated_key", doubled("purchase_receipt_lines")),
            "a line of no document": ("line_without_document", changed("purchase_order_lines", DocKey=999)),
        }
        for label, (problem, change) in cases.items():
            with self.subTest(label):
                self.assert_kept("not_usable", problem, DocumentsSession(change=change))

    def test_goods_sent_back_to_a_supplier_keep_the_last_file(self):
        """The file cannot show a return, and its receipt would look as if the goods were still here."""
        def returned(kind, source, *returns):
            data = example()
            data["PR"] = list(returns)
            data["DocTransfer"] += [link(source, (kind, 41, 411), "1")] if source else []
            return data

        cases = {
            "a purchase return of its own": returned(None, None, header(41, "PR-FAKE-1")),
            "an older one of goods in the file": returned("PR", ("PI", 31, 311), header(41, "PR-FAKE-1", 500)),
            "a goods return of a receipt": returned("GT", ("GR", 21, 211)),
            "another document made from a bill": returned("XX", ("PI", 31, 311)),
        }
        for label, data in cases.items():
            with self.subTest(label):
                self.assert_kept("not_usable", "goods_returned", DocumentsSession(book(data)))

    def test_the_lock_is_held_while_the_documents_are_read(self):
        lock, held = self.tmp / "archive" / arap.LOCK_NAME, []
        self.run_documents(DocumentsSession(change=lambda key, rows: held.append(lock.exists()) or rows))
        self.assertTrue(held and all(held))

    def test_documents_that_change_while_they_are_read_are_read_again_then_given_up(self):
        def moved():
            data = example()
            data["PIDTL"][0]["UnitPrice"] = "12.00000000"
            return DocumentsSession(book(), book(data))

        self.assertEqual(self.run_documents(moved(), DocumentsSession())["purchase_documents_status"], "updated")
        self.assert_kept("read_failed", None, moved(), moved())

    def test_a_lock_or_a_lost_connection_keeps_the_last_file(self):
        locked = [DocumentsSession(lock_timeout=True) for _ in range(2)]
        self.assert_kept("read_failed", None, *locked)
        self.assertTrue(all(session.closed for session in locked))

        class NoServer(base.FakeSource):
            def open_session(self):
                if self.opened:
                    raise arap.SourceReadError("Example secret detail")
                return super().open_session()

        result = self.run_export(settings=self.on(), source=NoServer(base.fixture_data()))
        self.assert_arap_set_published(result)
        self.assertEqual(result["purchase_documents_status"], "read_failed")
        self.assertNotIn("secret", json.dumps({k: v for k, v in result.items() if not k.startswith("_")}))

    def test_a_server_that_does_not_answer_is_left_after_the_time_limit(self):
        """The read hangs for good. The run still ends, with its AR/AP files, status and lock as always."""
        answer, seen = threading.Event(), {}
        self.addCleanup(answer.set)
        drive = self.tmp / "drive"

        class Hangs(DocumentsSession):
            def read_rows(session, key):  # noqa: N805
                # What a reader of the folder finds while this step still waits.
                seen["status"] = self.saved_status()
                seen["files"] = [name for name in arap.PUBLISHED_FILES if (drive / name).exists()]
                if not session.reads:
                    answer.wait(8)  # far past the limit below, and short enough to fail quickly without one
                return super().read_rows(key)

        hung = Hangs()
        with mock.patch.object(docs, "TIME_LIMIT_SECONDS", 0.3):
            began = time.monotonic()
            result = self.run_documents(hung)
            took = time.monotonic() - began
        self.assertLess(took, 6)
        self.assert_arap_set_published(result)
        self.assertEqual([result[k] for k in STATUS_KEYS], ["timed_out", None, None])
        self.assertEqual(seen["files"], list(arap.PUBLISHED_FILES))
        self.assertEqual((seen["status"]["status"], seen["status"]["run_id"]), ("success", result["run_id"]))
        self.assertEqual(seen["status"]["purchase_documents_status"], "running")
        # An answer that comes too late is not used: no more reads, and no file.
        answer.set()
        for worker in [t for t in threading.enumerate() if t.name == docs.THREAD_NAME]:
            self.assertTrue(worker.daemon, "a read that hangs must not keep the program open")
            worker.join(10)
        self.assertTrue(hung.closed)
        self.assertEqual(len(hung.reads), 1)
        self.assertFalse((drive / docs.FILE_NAME).exists())

    def test_a_connection_that_does_not_open_is_left_after_the_time_limit(self):
        release = threading.Event()
        self.addCleanup(release.set)

        class NeverOpens(base.FakeSource):
            def open_session(self):
                if self.opened:
                    release.wait(8)
                    raise arap.SourceReadError("too late")
                return super().open_session()

        with mock.patch.object(docs, "TIME_LIMIT_SECONDS", 0.3):
            result = self.run_export(settings=self.on(), source=NeverOpens(base.fixture_data()))
        self.assert_arap_set_published(result)
        self.assertEqual(result["purchase_documents_status"], "timed_out")

    def test_the_time_limit_leaves_room_before_the_next_run_and_the_task_limit(self):
        self.assertLessEqual(docs.TIME_LIMIT_SECONDS, 120)
        self.assertGreater(docs.TIME_LIMIT_SECONDS, arap.ap_lists.MAX_QUERY_SECONDS)

    def test_the_reads_use_their_own_short_limits(self):
        settings = self.on(read={"query_timeout_seconds": 600, "lock_timeout_ms": 60000})
        opened = []

        class Server(base.FakeSource):
            def __init__(self, given):
                super().__init__(sessions=[base.FakeSession([base.fixture_data()]) if given is settings
                                           else DocumentsSession()])
                self.given = given

            def open_session(self):
                opened.append((self.given["read"]["query_timeout_seconds"], self.given["read"]["lock_timeout_ms"]))
                return super().open_session()

        with mock.patch.object(arap, "SqlServerSource", Server):
            result = arap.run_once(settings, environ=base.ENV, clock=lambda: base.FIXED_NOW)
        self.assertEqual((result["status"], result["purchase_documents_status"]), ("success", "updated"))
        self.assertEqual(opened, [(600, 60000), (15, 5000)])

    def test_the_identity_is_checked_on_this_connection_too(self):
        wrong = {"login": "sa", "user": "dbo", "database": base.FAKE_DB, "is_sysadmin": 1, "is_db_owner": 1}
        session = DocumentsSession(identity=wrong)
        self.assert_kept("read_failed", None, session)
        self.assertEqual(session.reads, [], "nothing is read before the identity check")

    def test_an_unexpected_error_is_contained(self):
        for error in (ValueError("bug"), MemoryError(), SystemExit(1)):
            with self.subTest(type(error).__name__), mock.patch.object(docs, "build", side_effect=error):
                result = self.run_documents()
                self.assert_arap_set_published(result)
                self.assertEqual(result["purchase_documents_status"], "error")

    def test_a_failed_write_and_a_failed_drive_copy_have_their_own_status(self):
        real = arap.stock.copy_bytes_exclusive
        for folder, status in (("archive", "write_failed"), ("drive", "delivery_failed")):
            def refuse(path, data, folder=folder):
                if Path(path).parent.name == folder and docs.FILE_NAME in Path(path).name:
                    raise OSError("disk full")
                real(path, data)

            with self.subTest(folder), mock.patch.object(arap.stock, "copy_bytes_exclusive", refuse):
                result = self.run_documents()
                self.assert_arap_set_published(result)
                self.assertEqual(result["purchase_documents_status"], status)
                self.assertFalse((self.tmp / "drive" / docs.FILE_NAME).exists())

    def test_the_documents_come_after_every_email_and_the_lists(self):
        order = []

        def seen(name, real):
            def call(*args, **kwargs):
                order.append(name)
                return real(*args, **kwargs)
            return call

        exporter = docs.PurchaseDocumentsExport
        with mock.patch.object(arap.tracking.ApDueReminder, "run", seen("reminder", arap.tracking.ApDueReminder.run)), \
                mock.patch.object(arap, "send_run_alert", seen("alert", arap.send_run_alert)), \
                mock.patch.object(arap.ap_lists.ApListsExport, "run", seen("lists", arap.ap_lists.ApListsExport.run)), \
                mock.patch.object(exporter, "run", seen("documents", exporter.run)):
            self.run_documents()
        self.assertEqual(order, ["reminder", "alert", "lists", "documents"])

    def test_the_arap_files_and_status_are_the_same_with_and_without_this_step(self):
        def outcome(settings, *sessions):
            with mock.patch.object(arap.uuid, "uuid4", return_value=mock.Mock(hex="a" * 32)), \
                    mock.patch.object(arap, "settings_sha256", return_value="same"):
                result = self.run_export(settings=settings, source=base.FakeSource(
                    sessions=[base.FakeSession([base.fixture_data()]), *sessions]))
            files = {name: (self.tmp / "drive" / name).read_bytes() for name in arap.PUBLISHED_FILES}
            return files, {k: v for k, v in result.items() if k not in STATUS_KEYS}

        without = outcome(self.settings(delivery=True))
        self.assertEqual(outcome(self.on(), DocumentsSession()), without)
        self.assertEqual(outcome(self.on(), DocumentsSession(book(without=("PO",)))), without)

    def test_a_failed_arap_run_still_updates_the_documents(self):
        bad = base.fixture_data()
        bad["ar_invoice"][0]["Outstanding"] = Decimal("1.00")
        result = self.run_documents(data=bad)
        self.assertEqual((result["failure_class"], result["purchase_documents_status"]), ("outstanding_mismatch", "updated"))
        self.assertFalse((self.tmp / "drive" / arap.AP_PARTIES_NAME).exists())
        self.assertEqual(len(self.published()["invoices"]), 2)

    def test_a_run_that_does_not_hold_the_lock_leaves_the_file_alone(self):
        archive = self.tmp / "archive"
        archive.mkdir(parents=True)
        (archive / arap.LOCK_NAME).write_text(json.dumps(
            {"run_id": "f" * 32, "pid": 4242, "started_at": base.FIXED_NOW.isoformat()}), encoding="utf-8")
        source = base.FakeSource(sessions=[])
        result = self.run_export(settings=self.on(), source=source)
        self.assertEqual((result["failure_class"], result["purchase_documents_status"]),
                         ("already_running", "skipped_locked"))
        self.assertEqual(source.opened, 0)


class SettingsTests(DocumentsTestCase):
    def test_off_by_default_and_then_nothing_is_read_or_written(self):
        source = base.FakeSource(base.fixture_data())
        writes = []
        real = arap.stock.publish_verified

        def seen(path, data, tag):
            writes.append(Path(path).name)
            return real(path, data, tag)

        with mock.patch.object(arap.stock, "publish_verified", seen):
            result = self.run_export(settings=self.settings(delivery=True), source=source)
        self.assertEqual([result[k] for k in STATUS_KEYS], ["disabled", None, None])
        self.assertEqual(source.opened, 1)
        self.assertEqual(writes.count(arap.LAST_RUN_STATUS_NAME), 2, "one status per folder, as before this step")
        for root in ("archive", "drive"):
            self.assertFalse((self.tmp / root / docs.FILE_NAME).exists())

    def test_the_example_settings_keep_it_off(self):
        example_file = base.ROOT / "config" / "autocount_arap_aging.example.json"
        self.assertEqual(json.loads(example_file.read_text(encoding="utf-8"))["purchase_documents"], {"enabled": False})

    def test_the_setting_is_closed(self):
        for bad in ({"enabled": "yes"}, {"enabled": 1}, {"enabled": True, "folder": "x"}, True):
            with self.subTest(bad=bad), self.assertRaises(arap.ConfigError):
                self.settings(purchase_documents=bad)

    def test_the_settings_check_shows_the_switch_and_bad_settings_skip_the_documents(self):
        raw = {"source": {"server": base.FAKE_SERVER, "expected_database": base.FAKE_DB},
               "output": {"archive_root": str(self.tmp / "archive")}, "purchase_documents": {"enabled": True}}
        config = self.tmp / "settings.json"
        config.write_text(json.dumps(raw), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(arap.main(["--config", str(config), "--dry-run-config"]), arap.EXIT_OK)
        self.assertIs(json.loads(out.getvalue())["purchase_documents_enabled"], True)
        config.write_text(json.dumps(dict(raw, purchase_documents={"enabled": "yes"})), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(arap.main(["--config", str(config)], clock=lambda: base.FIXED_NOW), arap.EXIT_FAILED)
        saved = json.loads((self.tmp / "archive" / arap.LAST_RUN_STATUS_NAME).read_text(encoding="utf-8"))
        self.assertEqual([saved[k] for k in STATUS_KEYS], ["skipped_config_invalid", None, None])

    def test_a_failure_here_does_not_change_the_exit_code(self):
        raw = {"source": {"server": base.FAKE_SERVER, "expected_database": base.FAKE_DB},
               "output": {"archive_root": str(self.tmp / "archive")}, "purchase_documents": {"enabled": True}}
        config = self.tmp / "settings.json"
        config.write_text(json.dumps(raw), encoding="utf-8")
        source = base.FakeSource(sessions=[base.FakeSession([base.fixture_data()]), DocumentsSession(book(without=("GR",)))])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = arap.main(["--config", str(config)], source=source, environ=base.ENV, clock=lambda: base.FIXED_NOW)
        self.assertEqual((code, json.loads(out.getvalue())["purchase_documents_status"]), (arap.EXIT_OK, "read_failed"))

    def test_status_and_console_carry_no_document_supplier_or_amount(self):
        result = self.run_documents()
        text = json.dumps({k: v for k, v in result.items() if not k.startswith("_")})
        for value in ("FAKE-1", "400-E001", "ITEM-A", "INV 1", "94.5"):
            self.assertNotIn(value, text)


if __name__ == "__main__":
    unittest.main()
