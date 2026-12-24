"""Offline tests for the Hub's Export to Excel file (dashboards/hub/hub_xlsx.js, #292).

The private Hub page builds a .xlsx in the browser from the rows and columns a table shows and hands the bytes
to the artifact's downloads capability; nothing is uploaded and no outside library is loaded. Node runs the
real module here over made-up rows; Python's own zipfile and ElementTree read the file back, the way Excel
reads its parts. A missing Node runtime fails the tests.
"""

import base64
import io
import json
import re
import subprocess
import unittest
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "dashboards" / "hub" / "hub_xlsx.js"
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
      "ct": "http://schemas.openxmlformats.org/package/2006/content-types"}

DRIVER = r"""
const X = require(process.argv[1]);
let buf = '';
process.stdin.on('data', (d) => { buf += d; });
process.stdin.on('end', () => {
  const out = JSON.parse(buf).map((c) => {
    try {
      if (c.fn === 'build') return { b64: Buffer.from(X.build(c.args[0])).toString('base64') };
      return X[c.fn].apply(null, c.args);
    } catch (e) { return { error: e.code || String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def run(*calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE)], input=json.dumps([{"fn": f, "args": a} for f, a in calls]),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


def build(book):
    (out,) = run(("build", [book]))
    if "error" in out:
        return out
    return base64.b64decode(out["b64"])


def day(iso):
    import datetime
    return (datetime.date.fromisoformat(iso) - datetime.date(1970, 1, 1)).days


BOOK = {"sheets": [
    {"name": "Sales and margin by month", "columns": [{"label": "Month"}, {"label": "Net sales"}, {"label": "After fees %"}, {"label": "Units"}, {"label": "Code"}],
     "rows": [[{"t": "d", "v": day("2026-11-01"), "fmt": "mmm yyyy"}, {"t": "n", "v": 1234.5, "fmt": "#,##0.00"}, {"t": "n", "v": 0.123, "fmt": "0.0%"},
               {"t": "n", "v": 12, "fmt": "#,##0"}, {"t": "s", "v": "00123"}],
              [{"t": "d", "v": day("2026-10-01"), "fmt": "d mmm yyyy"}, {"t": "s", "v": "n/a"}, None, {"t": "n", "v": -3, "fmt": "#,##0"}, {"t": "s", "v": "ZP001"}]]},
    {"name": "Brands", "columns": [{"label": "Brand"}, {"label": "Net sale"}],
     "rows": [[{"t": "s", "v": "ZZ"}, {"t": "n", "v": 99.9, "fmt": "#,##0.00"}]]}]}


class WorkbookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = build(BOOK)
        cls.zip = zipfile.ZipFile(io.BytesIO(cls.data))

    def xml(self, name):
        return ET.fromstring(self.zip.read(name))

    def test_the_file_is_a_valid_zip_with_exactly_the_parts_excel_needs(self):
        self.assertIsNone(self.zip.testzip())                       # every CRC-32 checks out
        self.assertEqual(self.zip.namelist(), ["[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels",
                                               "xl/styles.xml", "xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"])
        ct = self.xml("[Content_Types].xml")
        over = {o.get("PartName"): o.get("ContentType") for o in ct.findall("ct:Override", NS)}
        self.assertEqual(over["/xl/workbook.xml"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml")
        self.assertEqual(over["/xl/worksheets/sheet2.xml"], "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml")
        self.assertEqual(over["/xl/styles.xml"], "application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml")
        rels = {r.get("Id"): r.get("Target") for r in self.xml("xl/_rels/workbook.xml.rels").findall("pr:Relationship", NS)}
        sheets = [(s.get("name"), rels[s.get("{%s}id" % NS["r"])]) for s in self.xml("xl/workbook.xml").findall("m:sheets/m:sheet", NS)]
        self.assertEqual(sheets, [("Sales and margin by month", "worksheets/sheet1.xml"), ("Brands", "worksheets/sheet2.xml")])
        self.assertEqual(self.xml("_rels/.rels").find("pr:Relationship", NS).get("Target"), "xl/workbook.xml")

    def cells(self, n):
        out = {}
        for c in self.xml("xl/worksheets/sheet%d.xml" % n).iter("{%s}c" % NS["m"]):
            t = c.get("t")
            text = "".join(c.find("m:is", NS).itertext()) if t == "inlineStr" else (c.findtext("m:v", None, NS))
            out[c.get("r")] = (t, text, c.get("s"))
        return out

    def fmt_of(self, s):
        styles = self.xml("xl/styles.xml")
        xf = styles.findall("m:cellXfs/m:xf", NS)[int(s)]
        fmts = {f.get("numFmtId"): f.get("formatCode") for f in styles.findall("m:numFmts/m:numFmt", NS)}
        return fmts.get(xf.get("numFmtId")), xf.get("applyNumberFormat"), styles.findall("m:fonts/m:font", NS)[int(xf.get("fontId"))].find("m:b", NS) is not None

    def test_header_numbers_dates_and_text(self):
        c = self.cells(1)
        self.assertEqual([c[k][1] for k in ("A1", "B1", "C1", "D1", "E1")], ["Month", "Net sales", "After fees %", "Units", "Code"])
        self.assertTrue(self.fmt_of(c["A1"][2])[2])                 # the header row is bold
        self.assertEqual(c["B2"][:2], (None, "1234.5"))
        self.assertEqual(self.fmt_of(c["B2"][2])[:2], ("#,##0.00", "1"))
        self.assertEqual(c["C2"][:2], (None, "0.123"))
        self.assertEqual(self.fmt_of(c["C2"][2])[0], "0.0%")
        self.assertEqual(self.fmt_of(c["D2"][2])[0], "#,##0")
        self.assertEqual(c["A2"][:2], (None, str(day("2026-11-01") + 25569)))   # an Excel day number (1900 system)
        self.assertEqual(self.fmt_of(c["A2"][2])[0], "mmm yyyy")
        self.assertEqual(self.fmt_of(c["A3"][2])[0], "d mmm yyyy")
        self.assertEqual(c["E2"][:2], ("inlineStr", "00123"))
        self.assertEqual(c["B3"][:2], ("inlineStr", "n/a"))
        self.assertEqual(c["C3"][:2], (None, None))                  # an empty cell has a look and no value
        self.assertEqual(c["D3"][1], "-3")
        sheet = self.xml("xl/worksheets/sheet1.xml")
        pane = sheet.find("m:sheetViews/m:sheetView/m:pane", NS)
        self.assertEqual((pane.get("ySplit"), pane.get("state"), pane.get("topLeftCell")), ("1", "frozen", "A2"))
        self.assertEqual(sheet.find("m:dimension", NS).get("ref"), "A1:E3")
        self.assertEqual(len(sheet.findall("m:cols/m:col", NS)), 5)

    def test_no_formula_is_ever_written_and_the_bytes_repeat(self):
        for name in self.zip.namelist():
            self.assertNotIn(b"<f>", self.zip.read(name))
            self.assertNotIn(b"<f ", self.zip.read(name))
        self.assertEqual(build(BOOK), self.data)                    # no clock, no randomness: same input, same bytes
        for info in self.zip.infolist():
            self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
            self.assertEqual(info.date_time, (2026, 1, 1, 0, 0, 0))


class EscapingTests(unittest.TestCase):
    def test_text_is_escaped_bad_characters_dropped_and_formulas_stay_text(self):
        book = {"sheets": [{"name": "Data issues", "columns": [{"label": "Why <&>"}], "rows": [
            [{"t": "s", "v": "A & B <c> \"d\" 'e'"}], [{"t": "s", "v": "bell\u0007 tab\there"}], [{"t": "s", "v": "=SUM(A1)"}],
            [{"t": "s", "v": "+1-2"}], [{"t": "s", "v": "@cmd"}], [{"t": "s", "v": "  spaced  "}], [{"t": "s", "v": "中文"}]]}]}
        z = zipfile.ZipFile(io.BytesIO(build(book)))
        raw = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
        sheet = ET.fromstring(raw)
        texts = ["".join(c.find("m:is", NS).itertext()) for c in sheet.iter("{%s}c" % NS["m"])]
        self.assertEqual(texts, ["Why <&>", "A & B <c> \"d\" 'e'", "bell tab\there", "=SUM(A1)", "+1-2", "@cmd", "  spaced  ", "中文"])
        self.assertNotIn("\u0007", raw)
        self.assertEqual({c.get("t") for c in sheet.iter("{%s}c" % NS["m"])}, {"inlineStr"})
        self.assertIn('<t xml:space="preserve">  spaced  </t>', raw)

    def test_sheet_names_are_cut_cleaned_and_unique(self):
        (got,) = run(("sheetNames", [["Fees: [Shopee]/Lazada*?", "x" * 40, "x" * 40, "History", "", "'quoted'", "brands", "Brands"]]))
        self.assertEqual(got, ["Fees Shopee Lazada", "x" * 31, "x" * 29 + " 2", "History 1", "Sheet", "quoted", "brands", "Brands 2"])
        for n in got:
            self.assertLessEqual(len(n), 31)
            self.assertFalse(re.search(r"[\[\]:*?/\\]", n))

    def test_a_name_cut_to_31_characters_never_ends_with_an_apostrophe(self):
        # Excel refuses a sheet name that ends with an apostrophe; the cut to 31 characters can land on one.
        (got,) = run(("sheetNames", [["Marketplace fees for the selle's shop", "x" * 29 + " ' tail", "y" * 30 + "'s"]]))
        self.assertEqual(got, ["Marketplace fees for the selle", "x" * 29, "y" * 30])
        for n in got:
            self.assertLessEqual(len(n), 31)
            self.assertFalse(n.endswith("'") or n.endswith(" "), n)

    def test_odd_titles_still_follow_every_sheet_name_rule(self):
        # G2 PR 533 r2 L4 (#292 row 12): the empty, History and apostrophe rules hold after every strip and cut.
        odd = ["History ' '", "' ' '", "' 'abc", "'' ' x", " ' ", "History", "'History'"]
        (got,) = run(("sheetNames", [odd]))
        self.assertEqual(got, ["History 1", "Sheet", "abc", "x", "Sheet 2", "History 1 2", "History 1 3"])
        for n in got:
            self.assertTrue(n, got)
            self.assertLessEqual(len(n), 31)
            self.assertNotEqual(n.lower(), "history", got)
            self.assertFalse(n[0] in "' " or n[-1] in "' ", n)

    def test_long_title_is_stripped_before_the_cut(self):
        # G2 PR 551 L3 (#292 row 19): quotes and spaces at the start go before the 31-character cut, so a long
        # title keeps 31 characters of words, not fewer.
        words = "Top sellers by brand for October 2026 and November"
        (got,) = run(("sheetNames", [["'' " + words, " ' " + words]]))
        self.assertEqual(got, [words[:31], words[:29] + " 2"])
        self.assertEqual(len(got[0]), 31)

    def test_notes_stand_under_the_table_after_an_empty_row(self):
        table = {"name": "A", "columns": [{"label": "x"}, {"label": "y"}], "rows": [[{"t": "s", "v": "1"}, None], [{"t": "s", "v": "2"}, None]]}
        plain, noted = (zipfile.ZipFile(io.BytesIO(build({"sheets": [t]}))).read("xl/worksheets/sheet1.xml").decode("utf-8")
                        for t in (table, {**table, "notes": ["=a <made-up> note", "another"]}))
        sheet = ET.fromstring(noted)
        cells = {c.get("r"): "".join(c.find("m:is", NS).itertext()) for c in sheet.iter("{%s}c" % NS["m"]) if c.find("m:is", NS) is not None}
        self.assertEqual({k: v for k, v in cells.items() if int(k[1:]) > 3}, {"A5": "=a <made-up> note", "A6": "another"})
        self.assertEqual(sheet.find("m:dimension", NS).get("ref"), "A1:B6")
        self.assertEqual(sheet.find("m:cols", NS)[0].get("width"), ET.fromstring(plain).find("m:cols", NS)[0].get("width"))

    def test_a_title_stands_over_the_table_and_the_column_titles_repeat_in_print(self):
        table = {"name": "Top brands", "title": "Esales report: Oct 2026", "sub": ["S$ ex-GST", "Final: Shopee"], "columns": [{"label": "Brand"}, {"label": "Sales"}],
                 "rows": [[{"t": "s", "v": "ZZ"}, {"t": "n", "v": 1234567.5, "fmt": "#,##0.00"}], [{"t": "s", "v": "Total"}, {"t": "n", "v": 1234567.5, "fmt": "#,##0.00"}]], "totals": [False, True]}
        z = zipfile.ZipFile(io.BytesIO(build({"sheets": [table]})))
        sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        first = {r.get("r"): "".join(r.find("m:c", NS).itertext()) for r in sheet.iter("{%s}row" % NS["m"])}
        self.assertEqual(first, {"1": "Esales report: Oct 2026", "2": "S$ ex-GST", "3": "Final: Shopee", "5": "Brand", "6": "ZZ", "7": "Total"})
        self.assertEqual(sheet.find("m:sheetViews/m:sheetView/m:pane", NS).get("topLeftCell"), "A6")
        self.assertEqual(ET.fromstring(z.read("xl/workbook.xml")).findtext("m:definedNames/m:definedName", None, NS), "'Top brands'!$5:$5")
        self.assertGreaterEqual(float(sheet.findall("m:cols/m:col", NS)[1].get("width")), len("1,234,567.50"))
        bold = ET.fromstring(z.read("xl/styles.xml"))
        def is_bold(ref):
            c = next(c for c in sheet.iter("{%s}c" % NS["m"]) if c.get("r") == ref)
            font = bold.findall("m:cellXfs/m:xf", NS)[int(c.get("s"))].get("fontId")
            return bold.findall("m:fonts/m:font", NS)[int(font)].find("m:b", NS) is not None
        self.assertEqual([is_bold(r) for r in ("A5", "B6", "B7")], [True, False, True])

    def test_bad_input_is_refused(self):
        self.assertEqual(build({"sheets": []}), {"error": "xlsx_empty"})
        self.assertEqual(build({"sheets": [{"name": "A", "columns": [{"label": "x"}], "rows": [[{"t": "n", "v": 1, "fmt": "0.000"}]]}]}), {"error": "xlsx_format"})
        self.assertEqual(build({"sheets": [{"name": "A", "columns": [{"label": "x"}], "rows": [[{"t": "n", "v": None}]]}]}), {"error": "xlsx_cell"})
        self.assertEqual(build({"sheets": [{"name": "A", "columns": [{"label": "x"}], "rows": [[None, None]]}]}), {"error": "xlsx_shape"})


if __name__ == "__main__":
    unittest.main()
