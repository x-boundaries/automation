"""Tests for scripts/order_paste_list.py (#546 row 11): a supplier's confirmed order, checked and ready to paste.

Everything is made up: suppliers, items, barcodes, prices. The item list and the price file are written to a temp folder
in the exporters' own layout. The files a run makes are read back as a person's Excel would get them. Nothing opens
AutoCount. The installer runs only with -DryRun.
"""

import contextlib
import copy
import gzip
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for folder in (SCRIPTS, ROOT / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import autocount_purchase_documents as documents  # noqa: E402  (the exporter's own file name and schema)
import autocount_stock_analysis as analysis  # noqa: E402
import autocount_stock_balance_hourly as hourly  # noqa: E402
import marketplace_statements as ms  # noqa: E402
import order_paste_list as opl  # noqa: E402
import sales_margin_xlsx as xlsx  # noqa: E402
from test_xb_pinned_clone_ps import strip_comments  # noqa: E402

EXAMPLE = ROOT / "config" / "order_paste_list.example.json"
INSTALLER = SCRIPTS / "install_order_paste_list_task.ps1"
RUNBOOK = ROOT / "docs" / "order_paste_list.md"
STAFF_GUIDE = ROOT / "docs" / "order_paste_list_staff_guide.md"

NOW = datetime(2026, 12, 28, 10, 5)
M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

# Made-up barcodes with a right check digit.
JACKET_S, JACKET_M, JACKET_L = "2000000000015", "2000000000022", "2000000000039"
ENDS_IN_ZERO = "2000000000060"
SOCKS, OLD_CAP, NEW_ONE = "012345678905", "2000000000046", "2000000000053"

COLUMNS = {"barcode": "ITEMCODE", "quantity": "Qty", "price": "Unit"}
OUTDOOR = {
    "folder": "Example Outdoor", "currency": "JPY", "overseas": True, "tax_code": "",
    "layouts": [{"name": "order sheet", "columns": {**COLUMNS, "description": "Name"},
                 "totals": {"units": {"label": "TOTAL", "column": "Qty"}, "amount": {"label": "FOB JPY", "column": "Qty"}},
                 "not_lines": ["FOB SGD"]}],
}
KNIVES = {
    "folder": "Example Tools", "currency": "USD", "overseas": True, "tax_code": "",
    "layouts": [{"name": "order form", "rows_without_quantity": "not_ordered",
                 "columns": {"barcode": "UPC", "item_code": "ITEM NO", "quantity": "XB", "price": "APAC PRICE"},
                 "totals": {"amount": {"label": "XB ORDER IN USD", "column": "TOTAL"}}}],
}
WOOL = {
    "folder": "Example Wool", "currency": "USD", "overseas": True, "tax_code": "",
    "layouts": [{"name": "spring", "columns": {"barcode": "GTIN", "quantity": "Actual Quantity", "price": "Unit price",
                                               "currency": "Currency", "order_no": "PO Number"}},
                {"name": "autumn", "columns": {"barcode": "GTIN", "quantity": "Open Quantity", "price": "Unit price (USD)",
                                               "order_no": "PO Number"}}],
}
LOCAL = {
    "folder": "Example Local", "currency": "SGD", "overseas": False, "tax_code": "TX-EXAMPLE",
    "layouts": [{"name": "list", "columns": {"item_code": "Code", "quantity": "Qty", "price": "Price"}}],
}
# AutoCount's own column names, plus one more of them with a fixed text.
PASTE = [{"heading": "ItemCode", "field": "item_code"}, {"heading": "Description", "field": "description"},
         {"heading": "Location", "text": "MAIN"}, {"heading": "UOM", "field": "unit"}, {"heading": "Qty", "field": "quantity"},
         {"heading": "UnitPrice", "field": "price"}, {"heading": "TaxCode", "field": "tax_code"}]
HEAD = ["ITEMCODE", "Name", "Qty", "Unit"]


def write_xlsx(path, sheets):
    """sheets: {name: [[cell, ...], ...]}; None leaves a cell out, (value, number format) gives it a format."""
    book = xlsx.Workbook()
    for name, rows in sheets.items():
        sheet = book.add_sheet(name)
        for r, row in enumerate(rows, 1):
            for c, value in enumerate(row, 1):
                value, look = value if isinstance(value, tuple) else (value, "General")
                if value is not None:
                    sheet.set(r, c, value, xlsx.Style(number_format=look))
    book.save(path)


def edit(path, part, *changes):
    """Change the text of one part inside a workbook, for what the small writer cannot make."""
    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    for old, new in changes:
        assert old.encode() in parts[part], old
        parts[part] = parts[part].replace(old.encode(), new.encode())
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)


def damage(path):
    """Spoil some bytes inside the first sheet; the zip file itself still opens."""
    with zipfile.ZipFile(path) as archive:
        sheet = archive.getinfo("xl/worksheets/sheet1.xml")
    data = bytearray(path.read_bytes())
    start = sheet.header_offset + 30 + len(sheet.filename) + 60
    for at in range(start, start + 40):
        data[at] ^= 0xFF
    path.write_bytes(bytes(data))


def cells(path):
    """{sheet: [[text or None, ...], ...]} of a result, through the repository's reader."""
    with zipfile.ZipFile(path) as archive:
        book = ms._Workbook(archive)
        return {name: [[row.get(c) for c in range(max(row, default=-1) + 1)] for row in book.rows(name)] for name in book.sheets}


def yellow_cells(path, sheet):
    """{row number: how many of its cells are yellow, how many are filled in} of one sheet of a result."""
    with zipfile.ZipFile(path) as archive:
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        yellow = {n for n, fill in enumerate(styles.find(M + "fills")) for c in fill.iter(M + "fgColor") if c.get("rgb", "").endswith("FFE699")}
        looks = {str(n) for n, look in enumerate(styles.find(M + "cellXfs")) if int(look.get("fillId") or 0) in yellow}
        return {row.get("r"): (sum(c.get("s") in looks for c in found), len(found))
                for row, cells_ in ms._Workbook(archive)._elements(sheet) for found in [[c for _, c in cells_]]}


class PasteFolder(unittest.TestCase):
    """A temp order folder beside an item list and a price file as the hourly exports leave them."""

    RUN_ID = "a" * 32

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.orders, self.stock, self.prices = (self.root / n for n in ("orders", "stock", "prices"))
        for folder in (self.orders, self.stock, self.prices):
            folder.mkdir()
        self.items = {}
        for code, name in ((JACKET_S, "Example Jacket S"), (JACKET_M, "Example Jacket M"), (JACKET_L, "Example Jacket L"),
                           (ENDS_IN_ZERO, "Example Vest"), (SOCKS, "Example Socks")):
            self.item(code, name)
        self.item(OLD_CAP, "Example Old Cap", active=False)
        self.documents = {"orders": [], "receipts": [], "invoices": []}
        self.as_of = self.prices_as_of = NOW.replace(minute=0)
        self.raw = {
            "schema": opl.SETTINGS_SCHEMA, "orders_folder": str(self.orders), "stock_folder": str(self.stock),
            "prices_folder": str(self.prices), "max_age_minutes": 180, "price_rise_percent": 5, "price_fall_percent": 50,
            "paste_tested_on": "2026-12-28", "paste_columns": copy.deepcopy(PASTE),
            "suppliers": copy.deepcopy([OUTDOOR, KNIVES, WOOL, LOCAL]),
        }

    # -- the made-up AutoCount ----------------------------------------------------------------------------
    def item(self, code, name="Example Thing", **over):
        fields = dict.fromkeys(["code", "description", "barcode", "group", "brand", "uom", "active", "reorder_level", "min_qty",
                                *analysis.ATTRIBUTE_FIELDS, "excluded"])
        fields.update(code=code, description=name, barcode="", group="XB", brand="Example Brand", uom="PCS", active=True,
                      excluded=False)
        fields.update(over)
        self.items[code] = fields

    def bought(self, code, price, day="2026-11-01", kind="receipts", currency="JPY", quantity="2", inclusive=True, **line):
        amount = str(Decimal(price) * Decimal(quantity))
        self.documents[kind].append({
            "key": "1", "number": "FAKE-1", "day": day, "supplier_code": "400-X001", "currency": currency,
            "tax_inclusive": inclusive,
            "lines": [{"item": code, "unit": "PCS", "quantity": quantity, "unit_price": price, "amount": amount,
                       "amount_before_tax": amount, **line}]})

    def write_autocount(self):
        fields = list(next(iter(self.items.values())))
        index = {"schema": hourly.ITEM_INDEX_SCHEMA, "schema_version": 1, "run_id": self.RUN_ID, "locations": ["LOC-MAIN"],
                 "item_fields": fields, "items": [[i[f] for f in fields] for i in self.items.values()],
                 "stock_fields": ["item", "location", "qty", "last_movement"], "stock": [],
                 "counts": {"items": len(self.items), "stock_keys": 0}}
        data = gzip.compress(json.dumps(index).encode())
        (self.stock / "stock_item_index.json.gz").write_bytes(data)
        (self.stock / "latest_manifest.json").write_text(json.dumps({
            "status": "success", "run_id": self.RUN_ID, "as_of_local": self.as_of.isoformat() + "+08:00",
            "item_index": {"status": "built", "sha256": hashlib.sha256(data).hexdigest()}}))
        (self.prices / documents.FILE_NAME).write_bytes(gzip.compress(json.dumps({
            "schema": documents.FILE_SCHEMA, "schema_version": documents.SCHEMA_VERSION,
            "as_at_local": self.prices_as_of.isoformat() + "+08:00", **self.documents}).encode()))

    # -- dropping a file and running ----------------------------------------------------------------------
    def drop(self, rows, name="FAKE-SC1.xlsx", supplier="Example Outdoor", sheets=None):
        folder = self.orders / supplier
        folder.mkdir(exist_ok=True)
        path = folder / name
        if name.endswith(".csv"):
            path.write_text("\n".join(",".join("" if c is None else str(c) for c in row) for row in rows), encoding="utf-8")
        else:
            write_xlsx(path, sheets or {"Sheet1": rows})
        return path

    def run_job(self, now=NOW):
        self.write_autocount()
        config = self.root / "settings.json"
        config.write_text(json.dumps(self.raw))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = opl.main(["run", "--config", str(config)], now=now)
        return code, json.loads(out.getvalue())

    def result_path(self, source):
        return source.parent / opl.RESULT_FOLDER / (source.name + opl.RESULT_ENDING)

    def result(self, source):
        return cells(self.result_path(source))

    def check(self, rows, exit_code=0, **where):
        """Drop, run, and give back (summary text, Check first rows as dicts, Ready to paste rows)."""
        source = self.drop(rows, **where)
        code, self.said = self.run_job()
        self.assertEqual(code, exit_code, self.said)
        return self.parts(source)

    def parts(self, source):
        book = self.result(source)
        summary = "\n".join(" | ".join(c or "" for c in row) for row in book[opl.SUMMARY])
        head, *rows = book.get(opl.CHECK_FIRST) or [[]]
        first = [dict(zip(head, row + [None] * (len(head) - len(row)))) for row in rows]
        ready = [row + [None] * (len(self.raw["paste_columns"]) - len(row)) for row in (book.get(opl.READY) or [None])[1:]]
        return summary, first, ready


class ReadyTests(PasteFolder):
    def test_a_good_order_is_all_in_the_paste_list_in_the_order_of_the_settings(self):
        summary, first, ready = self.check([HEAD, [JACKET_S, "x", 4, 11049], [JACKET_M, "x", 2, Decimal("10.5")],
                                            [None, "TOTAL", 6, None], [None, "FOB JPY", 44217, None]])
        self.assertEqual(ready, [[JACKET_S, "Example Jacket S", "MAIN", "PCS", "4", "11049", None],
                                 [JACKET_M, "Example Jacket M", "MAIN", "PCS", "2", "10.5", None]])
        self.assertEqual(first, [])
        self.assertIn("All 2 lines are in the paste list.", summary)
        self.assertIn("In the file | 2 | 6 | 44217", summary)
        self.assertIn("Ready to paste | 2 | 6 | 44217", summary)
        self.assertIn("Supplier's own total |  | 6 | 44217", summary)
        self.assertIn("Difference |  | 0 | 0", summary)
        self.assertNotIn("NOT COMPLETE", summary)
        book = self.result(self.orders / "Example Outdoor" / "FAKE-SC1.xlsx")
        self.assertEqual(list(book), [opl.SUMMARY, opl.CHECK_FIRST, opl.READY])
        self.assertEqual(book[opl.READY][0], [c["heading"] for c in PASTE])

    def test_the_columns_follow_the_settings(self):
        self.raw["paste_columns"] = [PASTE[0], PASTE[5], PASTE[4]]
        summary, _, ready = self.check([HEAD, [JACKET_S, "x", 4, 11049]], supplier="Example Outdoor")
        self.assertEqual(ready, [[JACKET_S, "11049", "4"]])
        self.assertIn("tax cells are empty", summary)

    def test_codes_keep_blanks_and_zeros_and_text_never_runs(self):
        for code in ("EX 12  B", "007", "=1+1", "+65", "-5 PACK", "@SUM"):
            self.item(code, "=HYPERLINK(\"x\")")
        rows = [["Code", "Qty", "Price"]] + [[c, 1, 5] for c in ("EX 12  B", "007", "=1+1", "+65", "-5 PACK", "@SUM")]
        _, _, ready = self.check(rows + [["=NEW()", 1, 5]], supplier="Example Local")
        self.assertEqual([r[0] for r in ready], ["EX 12  B", "007", "=1+1", "+65", "-5 PACK", "@SUM"])
        with zipfile.ZipFile(self.result_path(self.orders / "Example Local" / "FAKE-SC1.xlsx")) as archive:
            sheets = [ET.fromstring(archive.read(n)) for n in archive.namelist() if "/worksheets/" in n]
            styles = ET.fromstring(archive.read("xl/styles.xml"))
        formats = [xf.get("numFmtId") for xf in styles.find(M + "cellXfs")]
        dangerous = 0
        for sheet in sheets:
            self.assertEqual(list(sheet.iter(M + "f")), [])
            for cell in sheet.iter(M + "c"):
                text = "".join(t.text or "" for t in cell.iter(M + "t"))
                if text[:1] in tuple("=+-@"):
                    dangerous += 1
                    self.assertEqual((cell.get("t"), formats[int(cell.get("s"))]), ("inlineStr", "49"), text)  # 49: text
        self.assertGreater(dangerous, 8)

    def test_a_barcode_stored_as_a_number_is_read_whole(self):
        path = self.drop([HEAD, [111, "x", 1, 5], [222, "x", 1, 5], [333, "x", 1, 5]])
        # As Excel itself stores 13 digits; a zero at the end is left out.
        with zipfile.ZipFile(path) as archive:
            parts = {n: archive.read(n) for n in archive.namelist()}
        sheet = parts["xl/worksheets/sheet1.xml"]
        for short, stored in ((b"111", b"2.000000000015E12"), (b"222", b"2.00000000006E12"), (b"333", b"2000000000022.0")):
            sheet = sheet.replace(b"<v>" + short + b"</v>", b"<v>" + stored + b"</v>")
        parts["xl/worksheets/sheet1.xml"] = sheet
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in parts.items():
                archive.writestr(name, data)
        self.assertEqual(self.run_job()[0], 0)
        self.assertEqual([r[0] for r in self.parts(path)[2]], [JACKET_S, ENDS_IN_ZERO, JACKET_M])

    def test_the_barcode_field_of_autocount_finds_the_item_too(self):
        self.item("EX-900", "Example Mug", barcode="2000000000107")
        _, _, ready = self.check([HEAD, ["2000000000107", "x", 1, 5]])
        self.assertEqual(ready[0][0], "EX-900")

    def test_overseas_has_no_gst_code_and_a_local_order_has_its_own(self):
        summary, _, ready = self.check([HEAD, [JACKET_S, "x", 1, 5]])
        self.assertIsNone(ready[0][6])
        self.assertIn("the tax must be 0", summary)
        rows = [["Code", "Qty", "Price"], [JACKET_S, 1, 5]]
        summary, _, ready = self.check(rows, supplier="Example Local")
        self.assertEqual(ready[0][6], "TX-EXAMPLE")
        self.assertNotIn("the tax must be 0", summary)
        self.assertNotIn("tax cells", summary)

    def test_an_empty_tax_cell_is_called_the_default_and_never_no_tax(self):
        said = "AutoCount then fills in the supplier's default tax code, or its own: an empty cell does not mean \"no tax\"."
        self.assertIn(said, self.check([HEAD, [JACKET_S, "x", 1, 5]])[0])
        self.raw["paste_columns"] = PASTE[:-1]  # without a tax column AutoCount does the same, also for a local order
        rows = [["Code", "Qty", "Price"], [JACKET_S, 1, 5]]
        summary = self.check(rows, supplier="Example Local")[0]
        self.assertIn(said, summary)
        self.assertNotIn("the tax must be 0", summary)

    def test_a_csv_file(self):
        _, first, ready = self.check([HEAD, [SOCKS, "x", 3, '"1,250.50"'], ["2E+12", "x", 1, 5]], name="FAKE.csv")
        self.assertEqual([(r[0], r[5]) for r in ready], [(SOCKS, "1250.5")])
        self.assertIn("shortened", first[0]["Reason"])

    def test_an_untested_paste_order_is_said_on_every_result(self):
        rows = [HEAD, [JACKET_S, "x", 1, 5]]
        self.assertNotIn("not been tried in AutoCount", self.check(rows)[0])
        self.raw["paste_tested_on"] = None
        self.assertIn("The paste has not been tried in AutoCount", self.check(rows, name="B.xlsx")[0])

    def test_every_result_says_how_to_paste(self):
        summary = self.check([HEAD, [JACKET_S, "x", 1, 5]])[0]
        self.assertIn("with its heading row, and paste it once: a second paste adds the lines again", summary)


class CheckFirstTests(PasteFolder):
    def reasons(self, *rows, head=HEAD, **where):
        summary, first, ready = self.check([head, *rows], **where)
        return summary, [(r["Row in the file"], r["Reason"], r["In the paste list"]) for r in first], [r[0] for r in ready]

    def test_every_line_that_is_not_ready_says_why(self):
        self.item("EX-1", barcode="2000000000107")
        self.item("EX-2", barcode="2000000000107")
        self.item("PLACEHOLDER", excluded=True)
        cases = [
            ([NEW_ONE, "x", 1, 5], "New item: not in AutoCount"),
            (["PLACEHOLDER", "x", 1, 5], "New item: not in AutoCount"),
            (["2000000000107", "x", 1, 5], "Two items in AutoCount fit: EX-1, EX-2"),
            ([OLD_CAP, "x", 1, 5], "The item is switched off in AutoCount"),
            (["12345678905", "x", 1, 5], "Not the same as AutoCount's code " + SOCKS),
            (["2E+12", "x", 1, 5], "The barcode was shortened by Excel"),
            ([None, "x", 6, 5], "No barcode or item code"),
            ([JACKET_S, "x", 0, 5], "The quantity is not a whole number above zero: 0"),
            ([JACKET_S, "x", -2, 5], "The quantity is not a whole number above zero: -2"),
            ([JACKET_S, "x", 1.5, 5], "The quantity is not a whole number above zero: 1.5"),
            ([JACKET_S, "x", "6 pcs", 5], "The quantity is not a whole number above zero: 6 pcs"),
            ([JACKET_S, "x", None, 5], "The quantity is not a whole number above zero: empty"),
            ([JACKET_S, "x", 1, None], "The price is not a number above zero: empty"),
            ([JACKET_S, "x", 1, 0], "The price is not a number above zero: 0"),
            ([JACKET_S, "x", 1, "12,50"], "The price is not a number above zero: 12,50"),
        ]
        for n, (row, reason) in enumerate(cases):
            with self.subTest(reason=reason):
                summary, first, ready = self.reasons([JACKET_M, "x", 1, 5], row, name="F%d.xlsx" % n)
                self.assertEqual((len(first), first[0][0], first[0][2], ready), (1, "3", "No", [JACKET_M]))
                self.assertIn(reason, first[0][1])
                self.assertIn("THE PASTE LIST IS NOT COMPLETE: 1 of 2 lines is not in it", summary)

    def test_the_name_never_finds_an_item(self):
        _, first, ready = self.reasons([None, "Example Jacket S", 1, 5], [NEW_ONE, "Example Jacket S", 1, 5])
        self.assertEqual((len(first), ready), (2, []))

    def test_an_item_code_counts_only_when_there_is_no_barcode(self):
        self.item("833076", "Example Tool")
        head = ["XB", "ITEM NO", "UPC", "APAC PRICE", "TOTAL"]
        _, first, ready = self.reasons([1, "833076", NEW_ONE, 5, 5], [2, "833076", None, 5, 10], head=head, supplier="Example Tools")
        self.assertEqual((first[0][0], ready), ("2", ["833076"]))

    def test_a_line_twice_holds_both(self):
        _, first, ready = self.reasons([JACKET_S, "x", 1, 5], [JACKET_M, "x", 1, 5], [JACKET_S, "x", 2, 5])
        self.assertEqual(ready, [JACKET_M])
        self.assertEqual([f[0] for f in first], ["2", "4"])
        for f in first:
            self.assertIn("The same item is on rows 2, 4", f[1])

    def test_a_line_with_two_faults_names_both(self):
        _, first, _ = self.reasons([NEW_ONE, "x", 0, 5])
        self.assertIn("New item", first[0][1])
        self.assertIn("whole number", first[0][1])

    def test_a_wrong_or_missing_currency(self):
        head = ["GTIN", "Actual Quantity", "Unit price", "Currency", "PO Number"]
        _, first, ready = self.reasons([JACKET_S, 1, 5, "USD", "9001"], [JACKET_M, 1, 5, "EUR", "9001"], [JACKET_L, 1, 5, None, "9001"],
                                       head=head, supplier="Example Wool")
        self.assertEqual(ready, [JACKET_S])
        self.assertIn("The currency is EUR, not USD", first[0][1])
        self.assertIn("The currency is empty, not USD", first[1][1])

    def test_a_file_without_a_currency_column_says_which_one_is_taken(self):
        self.assertIn("The file does not name a currency: its prices are taken as JPY.", self.reasons([JACKET_S, "x", 1, 5])[0])

    def test_new_items_come_first_then_price_rises_then_the_rest(self):
        self.bought(JACKET_S, "100")
        summary, first, ready = self.reasons([OLD_CAP, "x", 1, 5], [JACKET_S, "x", 1, 110], [NEW_ONE, "What the file calls it", 7, 5])
        self.assertEqual([(f[0], f[2]) for f in first], [("4", "No"), ("3", "Yes"), ("2", "No")])
        self.assertEqual(ready, [JACKET_S])
        self.assertIn("New items | 1", summary)
        self.assertIn("Price rises above 5% | 1", summary)
        book = self.result(self.orders / "Example Outdoor" / "FAKE-SC1.xlsx")
        self.assertIn("What the file calls it", book[opl.CHECK_FIRST][1])


class PriceTests(PasteFolder):
    def rise(self, price, supplier="Example Outdoor", name="P.xlsx"):
        head = HEAD if supplier == "Example Outdoor" else ["Code", "x", "Qty", "Price"]
        summary, first, ready = self.check([head, [JACKET_S, "x", 1, Decimal(price)]], name=name, supplier=supplier)
        self.assertEqual(len(ready), 1)
        return summary, first[0]["Reason"] if first else None

    def test_above_the_level_only(self):
        self.bought(JACKET_S, "100")
        self.assertIsNone(self.rise("105", name="A.xlsx")[1])
        self.assertIsNone(self.rise("50", name="B.xlsx")[1])
        self.assertEqual(self.rise("105.1", name="C.xlsx")[1], "Price up 5.1%: 100 on 2026-11-01, now 105.1")
        self.raw["price_rise_percent"] = 10
        self.assertIsNone(self.rise("110", name="D.xlsx")[1])

    def test_the_latest_document_counts_whatever_its_kind(self):
        self.bought(JACKET_S, "100", day="2026-09-01")
        self.bought(JACKET_S, "200", day="2026-10-01", kind="orders")
        self.assertIsNone(self.rise("150", name="A.xlsx")[1])
        self.bought(JACKET_S, "120", day="2026-10-02", kind="invoices")
        self.assertIn("120 on 2026-10-02", self.rise("150", name="B.xlsx")[1])

    def test_the_price_after_discount_in_the_same_currency(self):
        self.bought(JACKET_S, "100", amount="160", amount_before_tax="146.79")  # 2 pieces at 20% off, 9% wrongly taken out
        self.bought(JACKET_S, "1", day="2026-12-01", currency="USD")
        self.assertIn("80 on 2026-11-01", self.rise("100")[1])

    def test_a_local_price_is_compared_without_gst(self):
        self.bought(JACKET_S, "109", currency="SGD", amount_before_tax="200")
        self.assertIn("100 on", self.rise("108", supplier="Example Local")[1])

    def test_no_earlier_price_is_counted_and_a_free_line_is_no_price(self):
        self.bought(JACKET_S, "0")
        summary, reason = self.rise("100")
        self.assertIsNone(reason)
        self.assertIn("No earlier price in JPY | 1", summary)

    def test_the_lowest_price_of_a_day_counts_and_a_line_below_zero_never(self):
        for price in ("200", "100", "150", "-5"):
            self.bought(JACKET_S, price)
        self.assertEqual(self.rise("120")[1], "Price up 20%: 100 on 2026-11-01, now 120")

    def test_a_price_far_below_the_last_one_is_shown_too(self):
        self.bought(JACKET_S, "11049")
        summary, reason = self.rise("110.49")
        self.assertEqual(reason, "Price down 99%: 11049 on 2026-11-01, now 110.49")
        self.assertIn("Price rises above 5% | 0", summary)
        self.assertIn("Price falls above 50% | 1", summary)

    def test_the_level_for_falls_counts_from_the_last_price_down(self):
        self.bought(JACKET_S, "100")
        self.raw["price_fall_percent"] = 20
        self.assertIsNone(self.rise("80", name="A.xlsx")[1])
        self.assertEqual(self.rise("79", name="B.xlsx")[1], "Price down 21%: 100 on 2026-11-01, now 79")
        self.raw["price_fall_percent"] = 80
        self.assertIsNone(self.rise("21", name="C.xlsx")[1])
        self.assertEqual(self.rise("19", name="D.xlsx")[1], "Price down 81%: 100 on 2026-11-01, now 19")

    def test_a_price_is_compared_within_the_same_unit_only(self):
        self.bought(JACKET_S, "1200", unit="BOX")
        summary, reason = self.rise("100", name="A.xlsx")
        self.assertIsNone(reason)
        self.assertIn("No earlier price in JPY | 1", summary)
        self.bought(JACKET_S, "50", day="2026-10-01", unit="pcs")
        self.assertIn("50 on 2026-10-01", self.rise("100", name="B.xlsx")[1])
        self.item(JACKET_S, uom="SET")
        self.assertIsNone(self.rise("100", name="C.xlsx")[1])

    def test_a_price_with_more_than_two_decimals_is_shown_and_stays_in_the_list(self):
        self.raw["prices_folder"] = None  # it does not depend on earlier prices
        rows = [HEAD, [JACKET_S, "x", 1, Decimal("101.125")], [JACKET_M, "x", 1, Decimal("101.12")], [SOCKS, "x", 1, "5.50"],
                [NEW_ONE, "x", 1, Decimal("0.001")]]
        summary, first, ready = self.check(rows)
        self.assertEqual([(f["Row in the file"], f["In the paste list"]) for f in first], [("5", "No"), ("2", "Yes")])
        self.assertEqual(first[1]["Reason"], "The price 101.125 has more than 2 decimals: AutoCount rounds it to 2")
        self.assertTrue(first[0]["Reason"].startswith("The price 0.001 has more than 2 decimals"), first[0])
        self.assertIn("New item", first[0]["Reason"])
        self.assertEqual([(r[0], r[5]) for r in ready], [(JACKET_S, "101.125"), (JACKET_M, "101.12"), (SOCKS, "5.5")])
        self.assertIn("Prices with more than 2 decimals | 2", summary)
        self.assertIn("so its total can differ from the one here", summary)

    def test_a_price_with_two_faults_names_both_and_whole_cents_say_nothing(self):
        self.bought(JACKET_S, "100")
        summary, reason = self.rise("120.005", name="A.xlsx")
        self.assertEqual(reason, "Price up 20%: 100 on 2026-11-01, now 120.005; "
                                 "The price 120.005 has more than 2 decimals: AutoCount rounds it to 2")
        summary, reason = self.rise("100.25", name="B.xlsx")
        self.assertIsNone(reason)
        self.assertIn("Prices with more than 2 decimals | 0", summary)
        self.assertNotIn("so its total can differ", summary)

    def test_a_line_with_a_price_to_look_at_is_yellow_on_both_sheets(self):
        self.bought(JACKET_S, "100")
        self.bought(JACKET_M, "100")
        self.bought(JACKET_L, "100")
        source = self.drop([HEAD, [JACKET_S, "x", 1, 120], [JACKET_M, "x", 1, 40], [JACKET_L, "x", 1, Decimal("101.125")],
                            [SOCKS, "x", 1, 5], [OLD_CAP, "x", 1, 5]])
        self.run_job()
        ready, first = (yellow_cells(self.result_path(source), sheet) for sheet in (opl.READY, opl.CHECK_FIRST))
        # A rise, a fall and a long price: the whole line, text and figures. The heading row and the other lines: nothing.
        self.assertEqual({row: marked for row, (marked, _) in ready.items()}, {"1": 0, "2": 6, "3": 6, "4": 6, "5": 0})
        self.assertEqual({row: marked == filled for row, (marked, filled) in first.items()},
                         {"1": False, "2": True, "3": True, "4": True, "5": False})
        self.assertEqual((first["1"][0], first["5"][0]), (0, 0))

    def test_the_unit_of_the_figures_is_said(self):
        self.assertIn("per unit of AutoCount (PCS)", self.rise("100")[0])

    def test_a_price_file_in_another_form_waits(self):
        for change in ({"schema": "xb.other"}, {"schema_version": 2}):
            with self.subTest(change=change):
                self.documents = {"orders": [], "receipts": [], "invoices": [], **change}
                self.assertIn("price file", self.check([HEAD, [JACKET_S, "x", 1, 5]], exit_code=1)[0])

    def test_without_the_price_file_the_summary_says_so(self):
        self.raw["prices_folder"] = None
        summary, reason = self.rise("100")
        self.assertIsNone(reason)
        self.assertIn("PRICES WERE NOT COMPARED", summary)
        self.assertNotIn("Price rises above", summary)


class TotalsTests(PasteFolder):
    def test_a_line_that_is_left_out_shows_in_the_figures(self):
        summary, _, _ = self.check([HEAD, [JACKET_S, "x", 4, 100], [None, "x", 6, 50], [None, "TOTAL", 10, None], [None, "FOB JPY", 700, None],
                                    [None, "FOB SGD @120", 5, None]])
        for line in ("In the file | 2 | 10 | 700", "Ready to paste | 1 | 4 | 400", "Not in the paste list | 1 | 6 | 300",
                     "Supplier's own total |  | 10 | 700", "Difference |  | 0 | 0"):
            self.assertIn(line, summary)

    def test_a_different_total_is_said_at_the_top(self):
        summary, _, _ = self.check([HEAD, [JACKET_S, "x", 4, 100], [None, "TOTAL", 5, None], [None, "FOB JPY", 500, None]])
        self.assertIn("THE TOTAL DIFFERS FROM THE SUPPLIER'S OWN", summary)
        self.assertIn("Difference |  | -1 | -100", summary)

    def test_the_total_may_stand_above_the_lines(self):
        rows = [["LIST"], [None, "XB ORDER IN USD", None, None, 25.5], [], ["XB", "ITEM NO", "UPC", "APAC PRICE", "TOTAL"],
                [2, "1", JACKET_S, 12.75, 25.5], [None, "2", JACKET_M, 9, 0]]
        summary, first, ready = self.check(rows, supplier="Example Tools")
        self.assertEqual((first, len(ready)), ([], 1))
        self.assertIn("Supplier's own total |  |  | 25.5", summary)
        self.assertIn("Rows without a quantity, taken as not ordered | 1", summary)

    def test_a_heading_with_the_same_word_as_the_label_is_not_the_total(self):
        self.raw["suppliers"][0]["layouts"][0]["totals"] = {"amount": {"label": "TOTAL", "column": "TOTAL"}}
        summary, _, _ = self.check([[*HEAD, "TOTAL"], [JACKET_S, "x", 4, 100, 400], [None, "TOTAL", None, None, 400]])
        self.assertIn("Supplier's own total |  |  | 400", summary)

    def test_no_total_or_two_is_unknown_not_zero(self):
        for n, extra in enumerate(([], [[None, "FOB JPY", 5, None], [None, "FOB JPY", 6, None]], [[None, "FOB JPY", "see mail", None]])):
            summary, _, _ = self.check([HEAD, [JACKET_S, "x", 1, 5], *extra], name="T%d.xlsx" % n)
            self.assertIn("no total of the supplier was found: compare the total yourself", summary)
            self.assertNotIn("DIFFERS", summary)

    def test_a_total_without_a_label_is_known_by_its_sum(self):
        rows = [HEAD, [JACKET_S, "x", 4, 100], [JACKET_M, "x", 2, 100]]
        summary, first, _ = self.check([*rows, [None, None, 6, None]])
        self.assertIn("All 2 lines are in the paste list.", summary)
        self.assertIn("Supplier's own total |  | 6", summary)
        self.assertIn("No total amount of the supplier was found: compare the amount yourself.", summary)
        self.assertEqual(first, [])
        for last in ([None, None, 5, None], [None, "a name", 6, None], [None, None, 6, 100]):
            with self.subTest(last=last):
                self.assertIn("NOT COMPLETE: 1 of 3 lines", self.check([*rows, last])[0])

    def test_below_a_single_line_the_same_quantity_is_a_line_and_not_the_sum(self):
        summary, first, _ = self.check([HEAD, [JACKET_S, "x", 4, 100], [None, None, 4, None]])
        self.assertIn("NOT COMPLETE: 1 of 2 lines", summary)
        self.assertEqual([(f["Row in the file"], f["Quantity"]) for f in first], [("3", "4")])
        self.assertNotIn("only the sum", summary)

    def test_a_line_whose_name_starts_like_a_known_row_is_still_a_line(self):
        summary, first, ready = self.check([HEAD, [JACKET_S, "FOB SGD bag", 4, 100], [NEW_ONE, "FOB SGD @120", 1, 100]])
        self.assertEqual(([r[0] for r in ready], [f["Row in the file"] for f in first]), ([JACKET_S], ["3"]))
        self.assertNotIn("name as no order line", summary)

    def test_a_line_below_the_total_still_counts(self):
        _, first, ready = self.check([HEAD, [JACKET_S, "x", 1, 5], [None, "TOTAL", 1, None], [JACKET_M, "x", 1, 5], [None, "late", 1, 5]])
        self.assertEqual(([r[0] for r in ready], [f["Row in the file"] for f in first]), ([JACKET_S, JACKET_M], ["5"]))

    def test_a_row_below_the_total_without_code_and_price_is_shown(self):
        summary, first, _ = self.check([HEAD, [JACKET_S, "x", 4, 100], [None, "TOTAL", 4, None], [None, "EXAMPLE TENT", 3, None]])
        self.assertIn("NOT COMPLETE: 1 of 2 lines", summary)
        self.assertEqual([(f["Row in the file"], f["Name in the file"]) for f in first], [("4", "EXAMPLE TENT")])

    def test_a_sum_without_a_label_never_replaces_the_labelled_total(self):
        lines = [HEAD, [JACKET_S, "x", 4, 100], [JACKET_M, "x", 2, 100], [None, None, 6, None]]
        summary, _, _ = self.check([*lines, [None, "TOTAL", 8, None]], name="A.xlsx")
        self.assertIn("THE TOTAL DIFFERS", summary)
        self.assertIn("Supplier's own total |  | 8", summary)
        summary, _, _ = self.check([*lines, [JACKET_L, "x", 1, 100], [None, "TOTAL", 7, None]], name="B.xlsx")
        self.assertNotIn("DIFFERS", summary)
        self.assertIn("Row that is only the sum of the lines above it | row 4", summary)
        # Without a labelled total, a sum with more lines below it is not the total either.
        summary, _, _ = self.check([*lines, [JACKET_L, "x", 1, 100]], name="C.xlsx")
        self.assertNotIn("DIFFERS", summary)
        self.assertIn("no total of the supplier was found", summary)

    def test_a_line_whose_name_is_the_label_is_still_a_line(self):
        _, _, ready = self.check([HEAD, [JACKET_S, "TOTAL", 4, 100], [JACKET_M, "x", 1, 100]])
        self.assertEqual(len(ready), 2)

    def test_the_total_label_may_stand_in_the_barcode_column(self):
        summary, first, _ = self.check([HEAD, [JACKET_S, "x", 4, 100], ["TOTAL", None, 4, None], ["FOB JPY", None, 400, None]])
        self.assertEqual(first, [])
        self.assertIn("All 1 lines are in the paste list.", summary)
        self.assertIn("Supplier's own total |  | 4 | 400", summary)

    def test_excel_noise_in_a_price_does_not_make_a_difference(self):
        summary, _, ready = self.check([HEAD, [JACKET_S, "x", 3, 10.900000000000001], [None, "TOTAL", 3, None], [None, "FOB JPY", 32.7, None]])
        self.assertEqual(ready[0][5], "10.9")
        self.assertIn("Difference |  | 0 | 0", summary)


class NothingLeftOutTests(PasteFolder):
    """Each sheet and row of the file is a line, a total, or named in the summary."""

    LINE = [JACKET_S, "x", 4, 100]

    def test_a_sheet_that_is_not_read_is_named(self):
        other = [["ITEMCODE", "Name", "Q'ty", "Unit"], [JACKET_M, "x", 99, 100]]
        summary, _, ready = self.check(None, sheets={"Men": [HEAD, self.LINE], "Women": other, "Empty": []})
        self.assertNotIn("All 1 lines", summary)
        self.assertIn("PARTS OF THE FILE WERE NOT READ", summary)
        self.assertIn("Sheet that was read | Men", summary)
        self.assertIn("SHEET NOT READ | Women | 2 rows", summary)
        self.assertNotIn("Empty", summary)
        self.assertEqual(len(ready), 1)

    def test_an_order_on_a_hidden_sheet_is_refused(self):
        source = self.drop(None, sheets={"v2": [["ITEMCODE", "Name", "Q'ty", "Unit"], [JACKET_S, "x", 99, 100]], "v1": [HEAD, self.LINE]})
        for state in ("hidden", "veryHidden"):
            self.drop(None, sheets={"v2": [["ITEMCODE", "Name", "Q'ty", "Unit"], [JACKET_S, "x", 99, 100]], "v1": [HEAD, self.LINE]})
            edit(source, "xl/workbook.xml", ('<sheet name="v1"', '<sheet state="%s" name="v1"' % state))
            self.assertEqual(self.run_job()[1]["refused"], 1)
            self.assertIn("hidden sheet v1", self.parts(source)[0])

    def test_a_row_with_a_number_that_fits_nowhere_is_named(self):
        summary, _, _ = self.check([[*HEAD, "More"], self.LINE, [None, None, None, None, JACKET_M], [None, None, None, None, JACKET_L]])
        self.assertNotIn("All 1 lines", summary)
        self.assertIn("PARTS OF THE FILE WERE NOT READ", summary)
        self.assertIn("ROWS NOT READ | rows 3 to 4", summary)
        self.assertIn("Columns that were not used | More", summary)

    def test_words_and_known_rows_are_named_and_do_no_harm(self):
        summary, _, _ = self.check([["Order 2026"], [], HEAD, self.LINE, [None, "Ship by sea"], [None, "FOB SGD @120", 3, None]])
        self.assertIn("All 1 lines are in the paste list.", summary)
        self.assertIn("Rows above the headings | row 1", summary)
        self.assertIn("Rows of words only | row 5", summary)
        self.assertIn("Rows that the settings name as no order line | row 6", summary)

    def test_a_second_table_on_the_same_sheet_is_refused(self):
        source = self.drop([HEAD, self.LINE, [None], ["ITEMCODE", "Name", "Unit", "Qty"], [JACKET_M, "x", 100, 3]])
        self.assertEqual(self.run_job()[1]["refused"], 1)
        self.assertIn("rows 1 and 4", self.parts(source)[0])

    def test_a_second_table_with_another_spelling_is_refused(self):
        other = ["ITEMCODE", "Name", "Q'ty", "Unit"]
        above = [other, [JACKET_M, "x", 9, 100], [JACKET_L, "x", 2, 100], [], HEAD, self.LINE]
        below = [HEAD, self.LINE, [], ["ITEMCODE", "Name", "Unit", "Q'ty"], [JACKET_M, "x", 100, 3]]
        for name, rows, row in (("A.xlsx", above, "Row 1 of sheet Sheet1"), ("B.xlsx", below, "Row 4 of sheet Sheet1")):
            source = self.drop(rows, name=name)
            self.assertEqual(self.run_job()[1]["refused"], 1, name)
            summary = self.parts(source)[0]
            self.assertIn(row + " looks like a second heading row", summary)
            source.unlink()

    def test_a_table_above_with_wholly_other_headings_is_named_at_the_top(self):
        summary, _, _ = self.check([["Barcode", "Article", "Pieces", "Cost"], [JACKET_M, "x", 9, 100], [None, "Rate", None, 120], HEAD, self.LINE])
        self.assertNotIn("All 1 lines", summary)
        self.assertIn("PARTS OF THE FILE WERE NOT READ", summary)
        self.assertIn("ROWS NOT READ | row 2", summary)
        self.assertIn("Rows above the headings | rows 1, 3", summary)

    def test_a_row_with_only_a_date_or_an_unsaved_formula_is_named(self):
        for n, cell in enumerate(((date(2026, 1, 2), "yyyy-mm-dd"), xlsx.Formula("A1"))):
            summary, _, _ = self.check([[*HEAD, "More"], self.LINE, [None, None, None, None, cell]], name="D%d.xlsx" % n)
            self.assertNotIn("All 1 lines", summary)
            self.assertIn("ROWS NOT READ | row 3", summary)

    def test_a_sheet_that_the_layout_names_as_never_the_order_raises_no_alarm(self):
        self.raw["suppliers"][0]["layouts"][0]["not_order_sheets"] = ["Read me"]
        notes = [["Order 2026", 5], ["More", 6]]
        summary, _, _ = self.check(None, sheets={"Men": [HEAD, self.LINE], "READ  ME": notes}, name="A.xlsx")
        self.assertIn("All 1 lines are in the paste list.", summary)
        self.assertIn("Sheet that the settings name as never the order | READ  ME | 2 rows", summary)
        self.assertNotIn("NOT READ", summary)
        # Any other sheet still does, also one whose name only begins like it.
        summary, _, _ = self.check(None, sheets={"Men": [HEAD, self.LINE], "Read me": notes, "Read me 2": notes}, name="B.xlsx")
        self.assertNotIn("All 1 lines", summary)
        self.assertIn("PARTS OF THE FILE WERE NOT READ", summary)
        self.assertIn("SHEET NOT READ | Read me 2 | 2 rows", summary)
        # And an order under that name is never passed over.
        source = self.drop(None, sheets={"Men": [HEAD, self.LINE], "Read me": [HEAD, [JACKET_M, "x", 1, 5]]}, name="C.xlsx")
        self.assertEqual(self.run_job()[1]["refused"], 1)
        self.assertIn("More than one table looks like the order", self.parts(source)[0])

    def test_hidden_rows_in_the_list_are_named(self):
        source = self.drop([HEAD, self.LINE, [JACKET_M, "x", 9, 100], [JACKET_L, "x", 1, 100]])
        self.run_job()
        self.assertNotIn("Hidden", self.parts(source)[0])
        edit(source, "xl/worksheets/sheet1.xml", ('<row r="3">', '<row r="3" hidden="1">'))
        self.run_job()
        self.assertIn("Hidden rows that are lines too | row 3", self.parts(source)[0])
        edit(source, "xl/worksheets/sheet1.xml", ('<row r="4">', '<row r="4" hidden="1">'))
        self.run_job()
        self.assertIn("Hidden rows that are lines too | rows 3 to 4", self.parts(source)[0])


class PlainNumberTests(PasteFolder):
    """A quantity or a price is used only when the cell says plainly that it is one."""

    def held(self, reason, rows, changes=(), **where):
        source = self.drop(rows, **where)
        if changes:
            edit(source, "xl/worksheets/sheet1.xml", *changes)
        self.assertEqual(self.run_job()[0], 0)
        summary, first, ready = self.parts(source)
        self.assertEqual((len(first), ready), (1, []), summary)
        self.assertIn(reason, first[0]["Reason"])

    def test_a_date_is_no_quantity_and_no_price(self):
        day = date(2026, 1, 2)
        for n, look in enumerate(("yyyy-mm-dd", "d/m", "[$-409]mmm\\-yy;@", "[h]:mm")):
            self.held("whole number above zero: a date", [HEAD, [JACKET_S, "x", (day, look), 100]], name="Q%d.xlsx" % n)
            self.held("number above zero: a date", [HEAD, [JACKET_S, "x", 4, (day, look)]], name="P%d.xlsx" % n)
        source = self.drop([HEAD, [JACKET_S, "x", (777, "0.00"), 100]], name="B.xlsx")
        edit(source, "xl/styles.xml", ('numFmtId="2"', 'numFmtId="14"'))  # Excel's own short date
        self.run_job()
        self.assertIn("a date", self.parts(source)[1][0]["Reason"])

    def test_a_money_format_is_a_number(self):
        for n, look in enumerate(('"USD" #,##0.00', "[Red]0.00", "[$JPY] #,##0", "0.00E+00", "\\d0")):
            self.assertEqual(len(self.check([HEAD, [JACKET_S, "x", 4, (100, look)]], name="M%d.xlsx" % n)[2]), 1, look)

    def test_true_is_no_number(self):
        self.held("whole number above zero: TRUE", [HEAD, [JACKET_S, "x", 777, 100]],
                  [('<c r="C2" s="0"><v>777</v>', '<c r="C2" s="0" t="b"><v>1</v>')])

    def test_a_formula_without_a_result_is_not_empty(self):
        head = ["XB", "ITEM NO", "UPC", "APAC PRICE", "TOTAL"]
        self.held("a formula without a result", [head, [xlsx.Formula("1+2"), "2", JACKET_M, 5, 15]], supplier="Example Tools")
        self.held("code is a formula without a result", [HEAD, [xlsx.Formula("A9"), "x", 1, 5]])

    def test_a_formula_saved_with_an_empty_result_is_held_and_not_taken_as_not_ordered(self):
        head = ["XB", "ITEM NO", "UPC", "APAC PRICE", "TOTAL"]
        rows = [head, [777, "2", JACKET_M, 5, 15]]
        for n, value in enumerate(("<v></v>", "<v/>")):  # as openpyxl and others write it
            self.held("a formula without a result", rows, [('<c r="A2" s="0"><v>777</v>', '<c r="A2" s="0"><f>1+2</f>%s' % value)],
                      supplier="Example Tools", name="E%d.xlsx" % n)
        # Excel's own way to save a formula whose result is an empty text: that cell is empty.
        source = self.drop([*rows, [1, "3", JACKET_S, 5, 5]], supplier="Example Tools", name="T.xlsx")
        edit(source, "xl/worksheets/sheet1.xml", ('<c r="A2" s="0"><v>777</v>', '<c r="A2" s="0" t="str"><f>""</f><v></v>'))
        self.run_job()
        summary, first, ready = self.parts(source)
        self.assertEqual((first, [r[0] for r in ready]), ([], [JACKET_S]))
        self.assertIn("Rows without a quantity, taken as not ordered | 1", summary)

    def test_a_code_or_order_number_that_became_a_date(self):
        day = (date(2026, 1, 2), "yyyy-mm-dd")
        self.held("code is a date", [HEAD, [day, "x", 1, 5]])
        self.held("The order number is a date", [SeveralOrdersTests.HEAD, [day, JACKET_S, 1, 5, "USD"]], supplier="Example Wool")

    def test_points_and_commas_that_can_mean_two_things(self):
        for n, (quantity, price) in enumerate((("1.000", "11"), ("1", "11.049"), ("1", "1,250"))):
            self.held("thousands or decimals?", [["ITEMCODE;Name;Qty;Unit"], ["%s;x;%s;%s" % (JACKET_S, quantity, price)]], name="S%d.csv" % n)
        self.held("thousands or decimals?", [HEAD, [JACKET_S, "x", 1, "11.049"]])  # typed as text in Excel
        for n, price in enumerate(("11.05", "11.0495")):
            _, _, ready = self.check([["ITEMCODE;Name;Qty;Unit"], ["%s;x;1;%s" % (JACKET_S, price)]], name="G%d.csv" % n)
            self.assertEqual(ready[0][5], price)
        self.assertEqual(self.check([HEAD, [JACKET_S, "x", 1, Decimal("11.049")]], name="N.xlsx")[2][0][5], "11.049")

    def test_a_csv_row_with_a_cell_too_many(self):
        self.held("more cells than the heading row", [HEAD, [JACKET_S, "x", "1,250", 11049]], name="A.csv")


class CommaInANumberTests(PasteFolder):
    """A CSV file whose last column is not used, and rows that leave it out: 1,250 without quotes then fits into the row."""

    HEAD = [*HEAD, "Remark"]
    REASON = "a comma inside a number may have moved the cells"

    def held_rows(self, *rows, name, head=None):
        _, first, ready = self.check([head or self.HEAD, *rows], name=name)
        for f in first:
            self.assertIn(self.REASON, f["Reason"])
        return [f["Row in the file"] for f in first], len(ready)

    def test_a_number_behind_the_used_columns_holds_the_line(self):
        moved = [JACKET_S, "x", "1,250", 11049]
        for n, others in enumerate(([], [[JACKET_M, "x", 2, 100]], [[JACKET_M, "x", 2, 100, None], [JACKET_L, "x", 2, 100, "by sea"]])):
            self.assertEqual(self.held_rows(moved, *others, name="A%d.csv" % n), (["2"], len(others)))
        self.assertEqual(self.held_rows(moved, [JACKET_M, "x", 2, 100], name="B.csv", head=[*HEAD, None]), (["2"], 1))  # no heading at all

    def test_prices_that_all_moved_the_same_way_are_held(self):
        self.assertEqual(self.held_rows([JACKET_S, "x", 4, "11,049"], [JACKET_M, "x", 2, "9,500"], name="A.csv"), (["2", "3"], 0))
        # A comma as the decimal mark, on every line and on the only line.
        self.assertEqual(self.held_rows([JACKET_S, "x", 4, "12,50"], [JACKET_M, "x", 2, "1200,95"], name="B.csv"), (["2", "3"], 0))
        self.assertEqual(self.held_rows([JACKET_S, "x", 4, "1200,5"], name="C.csv"), (["2"], 0))

    def test_a_column_that_plainly_holds_numbers_or_words_is_fine(self):
        for n, rows in enumerate((
                [[JACKET_S, "x", 4, 100, 400]],  # quantity x price
                [[JACKET_S, "x", 4, 100, 400], [JACKET_M, "x", 2, 100, None]],
                [[JACKET_S, "x", 4, 11049, 15900], [JACKET_M, "x", 2, 9500, 12900]],
                [[JACKET_S, "x", 4, "12.50", "39.90"], [JACKET_M, "x", 2, "9.95", "29.90"]],
                [[JACKET_S, "x", 4, 100, "by sea"], [JACKET_M, "x", 2, '"1,250"', None]])):
            self.assertEqual(self.held_rows(*rows, name="A%d.csv" % n), ([], len(rows)))
        # An unused number in front of the used columns, a file parted by semicolons, and an Excel file: nothing can have moved.
        self.assertEqual(self.held_rows([7, JACKET_S, "x", 4, 100], [None, JACKET_M, "x", 4, 100], name="B.csv", head=["No", *HEAD]), ([], 2))
        self.assertEqual(self.held_rows(["%s;x;1;250;11049" % JACKET_S], name="C.csv", head=[";".join(self.HEAD)]), ([], 1))
        self.assertEqual(self.held_rows([JACKET_S, "x", 1, 250, 11049], name="D.xlsx"), ([], 1))


class SeveralOrdersTests(PasteFolder):
    HEAD = ["PO Number", "GTIN", "Actual Quantity", "Unit price", "Currency"]

    def test_each_order_number_has_its_own_sheet(self):
        rows = [self.HEAD, ["9001", JACKET_S, 1, 5, "USD"], ["9002", JACKET_S, 2, 5, "USD"], ["9001", JACKET_M, 3, 5, "USD"],
                [None, JACKET_L, 1, 5, "USD"]]
        source = self.drop(rows, supplier="Example Wool")
        self.assertEqual(self.run_job()[0], 0)
        book = self.result(source)
        self.assertEqual([n for n in book if n.startswith(opl.READY)], ["Ready to paste 9001", "Ready to paste 9002"])
        self.assertEqual([[r[0], r[4]] for r in book["Ready to paste 9001"][1:]], [[JACKET_S, "1"], [JACKET_M, "3"]])
        self.assertEqual([[r[0], r[4]] for r in book["Ready to paste 9002"][1:]], [[JACKET_S, "2"]])
        summary, first, _ = self.parts(source)
        self.assertIn("9001 | 2 of 2 lines | 4 | 20 | Ready to paste 9001", summary)
        self.assertEqual([f["Reason"] for f in first], ["No order number"])

    def test_an_order_with_no_ready_line_is_named_too(self):
        source = self.drop([self.HEAD, ["9001", JACKET_S, 1, 5, "USD"], ["9002", NEW_ONE, 2, 5, "USD"]], supplier="Example Wool")
        self.run_job()
        self.assertIn("9002 | 0 of 1 lines", self.parts(source)[0])

    def test_order_numbers_that_no_sheet_name_can_hold(self):
        numbers = ["PO/1", "PO?1", "X" * 40, "X" * 41, "(6)", "(7)", "Y" * 40, '12" A']
        source = self.drop([self.HEAD, *[[n, JACKET_S, 1, 5, "USD"] for n in numbers]], supplier="Example Wool")
        self.assertEqual(self.run_job()[0], 0)
        self.assertEqual(len([n for n in self.result(source) if n.startswith(opl.READY)]), 8)


class RefusedTests(PasteFolder):
    def refused(self, source, *words):
        code, said = self.run_job()
        self.assertEqual((code, said["refused"]), (0, 1), said)
        book = self.result(source)
        self.assertEqual(list(book), [opl.SUMMARY])
        text = "\n".join(" ".join(c or "" for c in row) for row in book[opl.SUMMARY])
        for word in ("NOT CHECKED", *words):
            self.assertIn(word, text)

    def test_an_unknown_layout(self):
        self.refused(self.drop([["Barcode", "Name", "Qty", "Unit"], [JACKET_S, "x", 1, 5]]), "ITEMCODE", "Qty", "Unit")

    def test_a_heading_that_stands_twice(self):
        self.refused(self.drop([[*HEAD, "Qty"], [JACKET_S, "x", 1, 5, 2]]), "Qty")

    def test_two_sheets_that_both_look_like_the_order(self):
        rows = [HEAD, [JACKET_S, "x", 1, 5]]
        self.refused(self.drop(None, sheets={"v1": rows, "v2": rows}), "v1", "v2")

    def test_other_sheets_and_the_second_layout_of_a_supplier_are_fine(self):
        source = self.drop(None, supplier="Example Wool", sheets={
            "Pivot": [["PO Number", "Sum"], ["9001", 1]],
            "Lines": [["PO Number", "GTIN", "Open Quantity", "Unit price (USD)"], ["9001", JACKET_S, 1, 5]]})
        self.assertEqual(self.run_job()[0], 0)
        self.assertEqual(len(self.parts(source)[2]), 1)

    def test_no_lines_under_the_headings(self):
        self.refused(self.drop([HEAD]), "no lines")

    def test_a_folder_without_a_layout_and_no_folder_at_all(self):
        self.refused(self.drop([HEAD, [JACKET_S, "x", 1, 5]], supplier="Example Unknown"), "Example Unknown", "Example Outdoor")
        shutil.rmtree(self.orders / "Example Unknown")
        path = self.orders / "loose.xlsx"
        write_xlsx(path, {"Sheet1": [HEAD]})
        self.refused(path, "supplier's folder")

    def test_files_that_are_not_excel_or_csv(self):
        for name in ("order.pdf", "order.xls", "order.gsheet", "order"):
            path = self.orders / "Example Outdoor" / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"x")
            self.refused(path, "Excel")
            shutil.rmtree(path.parent)

    def test_a_damaged_or_locked_workbook(self):
        path = self.drop([HEAD])
        path.write_bytes(b"not a zip")
        self.refused(path, "cannot be opened")
        damage(self.drop([HEAD, *[[JACKET_S, "x%d" % n, n, 5] for n in range(1, 400)]]))
        self.refused(path, "cannot be opened")

    def test_a_file_that_is_too_large(self):
        path = self.drop([HEAD, [JACKET_S, "x", 1, 5]])
        with unittest.mock.patch.object(opl, "MAX_FILE_BYTES", path.stat().st_size - 1):
            self.refused(path, "over 32 MB")
        self.assertEqual(self.run_job()[1]["checked"], 1)

    def test_a_refused_file_is_checked_when_its_layout_is_added(self):
        source = self.drop([["EAN", "Pieces", "Cost"], [JACKET_S, 1, 5]])
        self.refused(source, "ITEMCODE")
        self.raw["suppliers"][0]["layouts"].append({"name": "new", "columns": {"barcode": "EAN", "quantity": "Pieces", "price": "Cost"}})
        self.assertEqual(self.run_job()[1]["checked"], 1)
        self.assertEqual(len(self.parts(source)[2]), 1)


class OldListTests(PasteFolder):
    ROWS = [HEAD, [JACKET_S, "x", 1, 5]]

    def test_up_to_three_hours_then_it_waits_and_catches_up_by_itself(self):
        self.as_of = self.prices_as_of = NOW - timedelta(minutes=180)
        self.assertIn("All 1 lines", self.check(self.ROWS)[0])
        self.as_of -= timedelta(minutes=1)
        summary, first, ready = self.check(self.ROWS, name="B.xlsx", exit_code=1)
        self.assertIn("NOT CHECKED YET", summary)
        self.assertIn("item list", summary)
        self.assertEqual((first, ready, self.said["waiting"]), ([], [], 1))
        path = self.result_path(self.orders / "Example Outdoor" / "B.xlsx")
        before = path.stat().st_mtime_ns
        self.run_job(NOW + timedelta(minutes=10))
        self.assertEqual(path.stat().st_mtime_ns, before)  # the same words are not written again
        self.as_of = self.prices_as_of = NOW
        self.assertEqual(self.run_job()[0], 0)
        self.assertEqual(len(self.parts(path.parent.parent / "B.xlsx")[2]), 1)

    def test_an_old_or_missing_price_file_waits_too(self):
        self.prices_as_of = NOW - timedelta(hours=4)
        self.assertIn("price file", self.check(self.ROWS, exit_code=1)[0])
        self.write_autocount()
        source = self.drop(self.ROWS, name="B.xlsx")
        with unittest.mock.patch.object(self, "write_autocount", lambda: (self.prices / documents.FILE_NAME).unlink(missing_ok=True)):
            self.assertEqual(self.run_job()[0], 1)
        self.assertIn("price file", self.parts(source)[0])

    def test_an_item_list_that_does_not_match_its_manifest_waits(self):
        source = self.drop(self.ROWS)
        self.write_autocount()
        (self.stock / "stock_item_index.json.gz").write_bytes(b"half")
        with unittest.mock.patch.object(self, "write_autocount"):
            code, said = self.run_job()
        self.assertEqual((code, said["waiting"]), (1, 1))
        self.assertIn("NOT CHECKED YET", self.parts(source)[0])


class RunTests(PasteFolder):
    ROWS = [HEAD, [JACKET_S, "x", 1, 5]]

    def test_a_checked_file_is_left_alone_until_it_changes_or_its_result_is_deleted(self):
        source = self.drop(self.ROWS)
        self.assertEqual(self.run_job()[1], {"ok": True, "files": 1, "checked": 1, "kept": 0, "refused": 0, "waiting": 0, "failed": 0})
        path = self.result_path(source)
        before = path.read_bytes()
        self.bought(JACKET_S, "1")  # the order itself, once it is in AutoCount, must not change its own check
        self.assertEqual(self.run_job(NOW + timedelta(minutes=30))[1]["kept"], 1)
        self.assertEqual(path.read_bytes(), before)
        self.drop([*self.ROWS, [NEW_ONE, "x", 1, 5]])
        self.assertEqual(self.run_job()[1]["checked"], 1)
        self.assertIn("NOT COMPLETE", self.parts(source)[0])
        self.item(NEW_ONE, "Made since")
        self.assertEqual(self.run_job()[1]["kept"], 1)
        path.unlink()
        self.assertEqual(self.run_job()[1]["checked"], 1)
        self.assertEqual(len(self.parts(source)[2]), 2)

    def test_a_result_that_a_person_changed_is_kept_until_the_order_changes(self):
        source = self.drop(self.ROWS)
        self.run_job()
        path = self.result_path(source)
        write_xlsx(path, {**cells(path), "Mine": [["my notes"]]})
        self.assertEqual(self.run_job()[1]["kept"], 1)
        self.assertIn("Mine", cells(path))
        self.drop([HEAD, [JACKET_S, "x", 9, 5]])
        self.assertEqual(self.run_job()[1]["checked"], 1)
        self.assertEqual(self.parts(source)[2][0][4], "9")

    def test_a_result_is_made_again_when_the_paste_columns_change(self):
        source = self.drop(self.ROWS)
        self.run_job()
        self.raw["price_rise_percent"] = 7  # another setting leaves the result alone
        self.assertEqual(self.run_job()[1]["kept"], 1)
        for columns in (PASTE[:-1], [PASTE[0], *PASTE[:0:-1]], [*PASTE[:2], {"heading": "Location", "text": "SHOP"}, *PASTE[3:]]):
            self.raw["paste_columns"] = columns
            self.assertEqual(self.run_job()[1]["checked"], 1, columns)
            self.assertEqual(self.result(source)[opl.READY][0], [c["heading"] for c in columns])
            self.assertEqual(self.run_job()[1]["kept"], 1)

    def test_a_result_without_its_summary_or_that_is_damaged_is_made_again(self):
        source = self.drop([HEAD, *[[JACKET_S, "x%d" % n, n, 5] for n in range(1, 300)]])
        good = self.drop(self.ROWS, name="Z.xlsx")
        self.run_job()
        path = self.result_path(source)
        for spoil in (lambda: write_xlsx(path, {opl.READY: [["ItemCode"], [JACKET_S]]}), lambda: path.write_bytes(path.read_bytes()[:50]),
                      lambda: damage(path)):
            spoil()
            code, said = self.run_job()
            self.assertEqual((code, said["checked"], said["kept"]), (0, 1, 1))
            self.assertIn("NOT COMPLETE", self.parts(source)[0])
        self.assertTrue(self.result_path(good).exists())

    def test_characters_that_a_workbook_cannot_hold(self):
        source = self.drop([["ITEMCODE,Name,Qty,Unit"], ["%s\x01,a\x0bb\x02,1,5" % JACKET_S]], name="A.csv")
        self.assertEqual(self.run_job()[0], 0)
        self.assertEqual(len(self.parts(source)[1]), 1)  # readable, and the odd code is not taken for the item

    def test_the_dropped_file_and_what_else_lies_there_are_never_touched(self):
        source = self.drop(self.ROWS)
        for name in ("~$FAKE-SC1.xlsx", "desktop.ini", ".hidden"):
            (source.parent / name).write_bytes(b"x")
        before = source.read_bytes()
        self.assertEqual(self.run_job()[1]["files"], 1)
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in source.parent.iterdir()),
                         sorted([opl.RESULT_FOLDER, source.name, "~$FAKE-SC1.xlsx", "desktop.ini", ".hidden"]))

    def test_one_file_that_fails_does_not_stop_the_others(self):
        self.drop(self.ROWS, name="A.xlsx")
        good = self.drop(self.ROWS, name="B.xlsx")
        real = Path.read_bytes
        with unittest.mock.patch.object(Path, "read_bytes", lambda p: (_ for _ in ()).throw(OSError()) if p.name == "A.xlsx" else real(p)):
            code, said = self.run_job()
        self.assertEqual((code, said["failed"], said["checked"]), (1, 1, 1))
        self.assertTrue(self.result_path(good).exists())
        self.assertIn("NOT CHECKED YET", self.parts(self.orders / "Example Outdoor" / "A.xlsx")[0])

    def test_a_result_stays_when_its_file_cannot_be_read_for_a_moment(self):
        source = self.drop(self.ROWS)
        self.run_job()
        real = Path.read_bytes
        with unittest.mock.patch.object(Path, "read_bytes", lambda p: (_ for _ in ()).throw(OSError()) if p == source else real(p)):
            self.assertEqual(self.run_job()[1]["failed"], 1)
        self.assertEqual(len(self.parts(source)[2]), 1)

    def test_a_fault_in_one_file_gets_its_own_result_and_the_next_file_is_checked(self):
        bad, good = self.drop(self.ROWS, name="A.xlsx"), self.drop(self.ROWS, name="B.xlsx")
        real = opl.read_order
        with unittest.mock.patch.object(opl, "read_order", lambda name, *a: 1 / 0 if name == "A.xlsx" else real(name, *a)):
            code, said = self.run_job()
        self.assertEqual((code, said["failed"], said["checked"]), (1, 1, 1))
        summary = self.parts(bad)[0]
        self.assertTrue(summary.startswith("NOT CHECKED\n"), summary)
        self.assertNotIn("division", summary)
        self.assertEqual(len(self.parts(good)[2]), 1)
        self.assertEqual(self.run_job()[1]["checked"], 1)  # tried again, and fine this time

    def test_numbers_beyond_all_reason_are_held(self):
        rows = [HEAD, [JACKET_S, "x", 4, "12345678901234567890123456"], [JACKET_M, "x", "1E+30", 5], [JACKET_L, "x", 1, 5]]
        _, first, ready = self.check(rows)
        self.assertEqual(([f["Row in the file"] for f in first], [r[0] for r in ready]), (["2", "3"], [JACKET_L]))

    def test_a_result_that_does_not_read_back_counts_as_failed(self):
        self.drop(self.ROWS)
        with unittest.mock.patch.object(Path, "write_bytes", lambda p, data: open(p, "wb").write(data[:-1])):
            code, said = self.run_job()
        self.assertEqual((code, said["failed"], said["checked"]), (1, 1, 0))

    def test_a_missing_order_folder_is_an_error(self):
        shutil.rmtree(self.orders)
        code, said = self.run_job()
        self.assertEqual((code, said["code"]), (1, "orders_folder_missing"))

    def test_a_crash_shows_no_detail(self):
        self.drop(self.ROWS)
        with unittest.mock.patch.object(opl, "PasteListRun", side_effect=RuntimeError("private")):
            self.assertEqual(self.run_job(), (3, {"ok": False, "code": "internal_error"}))


class SettingsTests(PasteFolder):
    def code_of(self, raw):
        try:
            opl.parse_settings(raw)
        except opl.sw.SettingsError as exc:
            return exc.code
        return None

    def test_every_wrong_value_has_its_code(self):
        self.assertIsNone(self.code_of(self.raw))
        layout = self.raw["suppliers"][0]["layouts"][0]
        cases = {
            "settings_keys": [dict(self.raw, extra=1), {k: v for k, v in self.raw.items() if k != "paste_tested_on"}],
            "settings_schema": [dict(self.raw, schema="x")],
            "settings_orders_folder_invalid": [dict(self.raw, orders_folder="relative")],
            "settings_prices_folder_invalid": [dict(self.raw, prices_folder="")],
            "settings_max_age_minutes_invalid": [dict(self.raw, max_age_minutes=v) for v in (0, 1441, "180", None)],
            "settings_price_rise_percent_invalid": [dict(self.raw, price_rise_percent=v) for v in (-1, 101, "5", True, None)],
            "settings_price_fall_percent_invalid": [dict(self.raw, price_fall_percent=v) for v in (-1, 101, None)],
            "settings_paste_tested_on_invalid": [dict(self.raw, paste_tested_on=v) for v in ("yes", "28/12/2026", 1)],
            "settings_paste_columns_invalid": [dict(self.raw, paste_columns=v) for v in (
                [], [{"heading": "x", "field": "colour"}], [PASTE[0], PASTE[0]], [PASTE[0], PASTE[4]], [{"heading": "x"}],
                [PASTE[0], PASTE[4], PASTE[5], {"heading": "x", "field": "unit", "text": "y"}])],
            "settings_suppliers_invalid": [dict(self.raw, suppliers=v) for v in (
                [], [OUTDOOR, OUTDOOR], [OUTDOOR, dict(OUTDOOR, folder="EXAMPLE outdoor")], [dict(OUTDOOR, folder="a/b")],
                [dict(OUTDOOR, folder="Checked")], [dict(OUTDOOR, currency="yen")], [dict(OUTDOOR, overseas="yes")],
                [dict(OUTDOOR, folder="REPLACE_ME")])],
            # An overseas order never carries a GST code; a local one always names its own.
            "settings_tax_code_invalid": [dict(self.raw, suppliers=[dict(OUTDOOR, tax_code="TX")]),
                                          dict(self.raw, suppliers=[dict(LOCAL, tax_code="")])],
            "settings_layouts_invalid": [dict(self.raw, suppliers=[dict(OUTDOOR, layouts=[v])]) for v in (
                {**layout, "columns": {"barcode": "A", "quantity": "B"}}, {**layout, "columns": {"quantity": "A", "price": "B"}},
                {**layout, "columns": {**COLUMNS, "size": "C"}}, {**layout, "columns": {**COLUMNS, "price": "qty"}},
                {**layout, "columns": {**COLUMNS, "price": ""}}, {**layout, "rows_without_quantity": "skip"},
                {**layout, "not_lines": "FOB SGD"}, {**layout, "not_lines": [""]},
                {**layout, "not_order_sheets": "Read me"}, {**layout, "not_order_sheets": [""]}, {**layout, "not_order_sheets": [1]},
                {**layout, "totals": {"weight": {"label": "A", "column": "Qty"}}}, {**layout, "totals": {"units": "TOTAL"}}, "x")],
        }
        for code, raws in cases.items():
            for raw in raws:
                with self.subTest(code=code, raw=raw):
                    self.assertEqual(self.code_of(raw), code)

    def refused_columns(self, columns):
        """(what check-settings prints, what a run prints) for these paste columns; both must end with exit code 2."""
        self.raw["paste_columns"] = columns
        config = self.root / "s.json"
        config.write_text(json.dumps(self.raw))
        said = []
        for command in ("check-settings", "run"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(opl.main([command, "--config", str(config)], now=NOW), 2, columns)
            said.append(json.loads(out.getvalue()))
        return said

    def test_only_the_own_column_names_of_autocount_are_taken(self):
        source = self.drop([HEAD, [JACKET_S, "x", 1, 5]])
        fields = [c for c in PASTE if "field" in c]
        right = {"item_code": "ItemCode", "description": "Description", "unit": "UOM", "quantity": "Qty", "price": "UnitPrice",
                 "tax_code": "TaxCode"}
        self.assertEqual({c["field"]: c["heading"] for c in fields}, right)
        spaced = {"item_code": "Item Code", "description": "Item Description", "unit": "Unit", "quantity": "Quantity",
                  "price": "Unit Price", "tax_code": "Tax Code"}
        for n, column in enumerate(fields):
            for wrong in (spaced[column["field"]], column["heading"].lower(), column["heading"].upper() + "S", "SubTotal",
                          column["heading"] + " ", " " + column["heading"]):
                with self.subTest(wrong=wrong):
                    columns = [*fields[:n], {**column, "heading": wrong}, *fields[n + 1:]]
                    for said in self.refused_columns(columns):
                        self.assertEqual(said, {
                            "ok": False, "code": "settings_paste_headings_invalid",
                            "why": "Paste column %d must have the heading %s, spelled exactly like that. With another one "
                                   "AutoCount refuses the paste, or ignores the column without a warning." % (n + 1, right[column["field"]])})
        self.assertFalse(self.result_path(source).exists())

    def test_the_item_code_must_be_the_first_column(self):
        for columns in ([PASTE[1], PASTE[0], *PASTE[2:]], [PASTE[2], PASTE[0], PASTE[4], PASTE[5]], [PASTE[4], PASTE[5], PASTE[0]]):
            for said in self.refused_columns(columns):
                self.assertEqual((said["code"], said["why"]), (
                    "settings_paste_headings_invalid", "The first paste column must be ItemCode. AutoCount refuses the paste otherwise."))

    def test_a_fixed_column_needs_another_column_name_of_autocount(self):
        own = {"ItemCode", "Description", "UOM", "Qty", "UnitPrice", "TaxCode"}
        self.assertEqual((len(opl.AUTOCOUNT_COLUMNS), own - set(opl.AUTOCOUNT_COLUMNS)), (29, set()))
        needed = [PASTE[0], PASTE[4], PASTE[5]]
        for name in opl.AUTOCOUNT_COLUMNS:
            self.raw["paste_columns"] = [*needed, {"heading": name, "text": "x"}]
            # A fixed tax code would give an overseas order a GST code, so the six filled columns take no fixed text.
            self.assertEqual(self.code_of(self.raw), "settings_paste_headings_invalid" if name in own else None, name)
        for name in ("Warehouse", "location", "Delivery Date", "Location "):
            said = self.refused_columns([*needed, {"heading": name, "text": "x"}])[0]
            self.assertEqual((said["code"], said["why"]), (
                "settings_paste_headings_invalid", "Paste column 4 has a fixed text: its heading must be another column name of "
                                                   "AutoCount, and stand once. The runbook lists them."))
        self.refused_columns([*needed, PASTE[2], PASTE[2]])

    def test_the_example_is_made_up_and_refused_until_filled_in(self):
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(self.code_of(raw), "settings_orders_folder_invalid")
        # Not tried in AutoCount yet, and no price file yet: both are said on every result.
        self.assertEqual((raw["paste_tested_on"], raw["prices_folder"]), (None, None))
        self.assertEqual((raw["max_age_minutes"], raw["price_rise_percent"], raw["price_fall_percent"]), (180, 5, 50))
        self.assertEqual([c["heading"] for c in raw["paste_columns"]], ["ItemCode", "Description", "UOM", "Qty", "UnitPrice", "TaxCode"])
        folder = json.dumps(str(self.root))[1:-1]
        self.assertIsNone(self.code_of(json.loads(re.sub(r"REPLACE_WITH_[A-Z_]+", lambda _: folder, json.dumps(raw)))))

    def test_check_settings(self):
        config = self.root / "s.json"
        for text, expected in ((json.dumps(self.raw), (0, '{"ok":true}')), ("{", (2, '{"code":"settings_unreadable","ok":false}'))):
            config.write_text(text)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = opl.main(["check-settings", "--config", str(config)])
            self.assertEqual((code, out.getvalue().strip()), expected)


class InstallerStaticTests(unittest.TestCase):
    def test_disabled_from_a_pinned_clone(self):
        INSTALLER.read_bytes().decode("ascii")
        code = strip_comments(INSTALLER.read_text(encoding="utf-8"))
        for part in ('[string]$TaskName = "XB-OrderPasteList"', '[string]$TaskPath = "\\XB\\"',
                     'Join-Path $RepoRoot "scripts\\order_paste_list.py"', "-RepetitionInterval (New-TimeSpan -Minutes 10)",
                     "-StartWhenAvailable", "-Disable", "Disable-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath",
                     "Assert-XbPinnedClone $pinProblem", "-MultipleInstances IgnoreNew", "-LogonType Interactive",
                     "-RunLevel Limited", "check-settings"):
            self.assertIn(part, code)
        for part in ("Enable-ScheduledTask", "Start-ScheduledTask", "-Force"):
            self.assertNotIn(part, code)
        dry = code.index("if ($DryRun)")
        for later in ("Register-ScheduledTask", "Assert-XbPinnedClone"):
            self.assertGreater(code.index(later), dry, later)


class InstallerPowerShell51Tests(PasteFolder):
    """The installer under Windows PowerShell 5.1 with -DryRun only: nothing is registered."""

    TASK_NAME = "XB order paste list installer test (never registered)"

    def setUp(self):
        if sys.platform != "win32":
            self.skipTest("Windows PowerShell 5.1 runs only on Windows")
        super().setUp()
        # A copy, so that the code folder is never a pinned clone, also when the tests run inside one.
        self.scripts = self.root / "code" / "scripts"
        shutil.copytree(SCRIPTS, self.scripts, ignore=shutil.ignore_patterns("__pycache__"))

    def run_installer(self, config):
        args = [shutil.which("powershell"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                str(self.scripts / INSTALLER.name),
                "-PythonExe", sys.executable, "-UserId", "EXAMPLE-PC\\example-user", "-TaskName", self.TASK_NAME,
                "-ConfigPath", str(config), "-DryRun"]
        done = subprocess.run(args, capture_output=True, text=True, timeout=180, cwd=str(self.root))
        return done.returncode, done.stdout + done.stderr

    def test_dry_run_and_the_example_settings_are_refused(self):
        config = self.root / "order_paste_list.local.json"
        config.write_text(json.dumps(self.raw))
        code, out = self.run_installer(config)
        self.assertEqual(code, 0, out)
        for line in ("Dry run: would register \\XB\\" + self.TASK_NAME + " (disabled)", "every 10 minutes",
                     'Settings check: {"ok":true}', "Pinned clone: NO", "Nothing was registered."):
            self.assertIn(line, out)
        code, out = self.run_installer(EXAMPLE)
        self.assertNotEqual(code, 0, out)
        self.assertIn("settings_orders_folder_invalid", out)
        self.assertNotIn("Dry run:", out)


class DocumentTests(unittest.TestCase):
    def test_the_pages_name_what_the_job_uses(self):
        for path, words in ((STAFF_GUIDE, (opl.SUMMARY, opl.CHECK_FIRST, opl.READY, opl.RESULT_FOLDER, "NOT COMPLETE", "NOT CHECKED YET")),
                            (RUNBOOK, ("XB-OrderPasteList", opl.SETTINGS_SCHEMA, "paste_tested_on", "price_rise_percent",
                                       "max_age_minutes", documents.FILE_NAME, "stock_item_index.json.gz", *opl.PASTE_FIELDS,
                                       *opl.AUTOCOUNT_COLUMNS))):
            text = path.read_text(encoding="utf-8")
            for word in words:
                self.assertIn(word, text, path.name)

    def test_the_guides_never_call_an_empty_tax_cell_no_tax(self):
        for path in (RUNBOOK, STAFF_GUIDE):
            text = path.read_text(encoding="utf-8")
            self.assertIn('does not mean "no tax"', text, path.name)
            self.assertNotIn("column order", text, path.name)  # AutoCount goes by the names

    def test_the_staff_guide_has_the_steps_of_the_paste_test(self):
        text = STAFF_GUIDE.read_text(encoding="utf-8")
        at = [text.index(words) for words in ("choose the supplier first", "with its heading row", "**Edit** tab",
                                              "Paste Item Detail Only", "Paste once", "number of lines and the total", "answer **No**")]
        self.assertEqual(at, sorted(at))
        self.assertIn("2 decimals", text)

    def test_the_staff_guide_says_what_to_compare_and_what_to_do_when_the_paste_is_refused(self):
        text = STAFF_GUIDE.read_text(encoding="utf-8")
        for words in ("**before tax**", "the row **Ready to paste**", "Not a valid Tab Delimited Text Format", "nothing was added",
                      "Google Drive", "Excel files are safer than CSV"):
            self.assertIn(words, text)
        self.assertNotIn("drive.google.com", text)

    def test_no_private_word_in_the_new_files(self):
        for path in (RUNBOOK, STAFF_GUIDE, EXAMPLE, INSTALLER, SCRIPTS / "order_paste_list.py"):
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.isascii(), path.name)
            self.assertIsNone(re.search(r"montbell|leatherman|icebreaker|kolon|\bVF\b|400-[A-Z]\d{3}|\bHQ\b", text, re.IGNORECASE), path.name)


if __name__ == "__main__":
    unittest.main()
