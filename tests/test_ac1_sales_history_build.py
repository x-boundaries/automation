"""Offline tests for the one-off AC1 sales history build (#292).

Synthetic workbooks only, built in a temp folder with zipfile: every item code, description and
amount here is fake. No AutoCount, SQL Server, Drive or network access.
"""

import gzip
import hashlib
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import ac1_sales_history_build as b  # noqa: E402

SECRET_DESC = "FAKE-SECRET-DESCRIPTION"
SECRET_AMOUNT = "987654.321"
HEADER = list(b.EXPECTED_HEADER)


def _col(n):
    return b._col_letter(n)


def write_xlsx(path, rows, inline_codes=False):
    """rows: list of lists (row 1 = header). str -> shared string, int/float -> number, None -> empty."""
    sst, sst_ix = [], {}

    def s(text):
        if text not in sst_ix:
            sst_ix[text] = len(sst)
            sst.append(text)
        return sst_ix[text]

    xml_rows = []
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, val in enumerate(row, start=1):
            ref = "%s%d" % (_col(c), r)
            if val is None:
                continue
            if isinstance(val, str):
                if inline_codes and c == 1 and r > 1:
                    cells.append('<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (ref, escape(val)))
                else:
                    cells.append('<c r="%s" t="s"><v>%d</v></c>' % (ref, s(val)))
            else:
                cells.append('<c r="%s"><v>%s</v></c>' % (ref, val))
        xml_rows.append('<row r="%d">%s</row>' % (r, "".join(cells)))
    main = b.NS_MAIN
    sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="%s"><sheetData>%s</sheetData>'
             '</worksheet>' % (main, "".join(xml_rows)))
    shared = ('<?xml version="1.0" encoding="UTF-8"?><sst xmlns="%s" count="%d">%s</sst>' % (
        main, len(sst), "".join("<si><t>%s</t></si>" % escape(t) for t in sst)))
    workbook = ('<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="%s" xmlns:r="%s"><sheets>'
                '<sheet name="Sheet" sheetId="1" r:id="rId1"/></sheets></workbook>' % (main, b.NS_REL))
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="%s"><Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/></Relationships>' % b.NS_PKG_REL)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", rels)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
        z.writestr("xl/sharedStrings.xml", shared)


def item_row(code, qty, desc=SECRET_DESC):
    return [code, desc, desc, "FAKE-GRP", "FAKE-BRAND", "EACH", qty] + [SECRET_AMOUNT] * 7


def total_row(qty_total):
    return [None] * 6 + [qty_total, SECRET_AMOUNT, SECRET_AMOUNT, SECRET_AMOUNT,
                         "9.99%", "9.99%", "1.00", "1.00"]


def month_rows(*items):
    return [HEADER] + [item_row(c, q) for c, q in items] + [total_row(sum(q for _, q in items))]


def write_index(path, codes):
    doc = {"schema": "fake", "item_fields": ["code", "description"],
           "items": [[c, SECRET_DESC] for c in codes], "as_of_local": "2026-11-09T00:00:00+08:00"}
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump(doc, fh)


class Ac1HistoryBuildTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ac1 = self.root / "ac1"
        self.ac1.mkdir()
        self.index = self.root / "stock_item_index.json.gz"
        write_index(self.index, ["FAKE0001", "fake0002 ", "FAKE0003"])
        self.out = self.root / "out"

    def tearDown(self):
        self._tmp.cleanup()

    def standard_set(self):
        write_xlsx(self.ac1 / "2025-11.xlsx", month_rows(("FAKE0001", 5), ("FAKE0009", -1)))
        # 2025-12 missing -> gap
        write_xlsx(self.ac1 / "2026-01.xlsx", month_rows((" fake0002", 3), ("FAKE0001", 0)))
        write_xlsx(self.ac1 / "2026-02.xlsx", month_rows(("FAKE0003", 7)))
        write_xlsx(self.ac1 / "2026-03.xlsx", month_rows(("FAKE0003", 100)))  # after cut-over
        write_xlsx(self.ac1 / ".FAKE ITEM LIST.xlsx", [["Tick", "Item Code"], ["x", "FAKE0001"]])

    def run_build(self, **kw):
        kw.setdefault("last_month", "2026-02")
        kw.setdefault("partial_months", ("2026-01",))
        return b.build(self.ac1, self.index, built_at="2026-11-09T00:00:00+08:00", **kw)

    def test_happy_path_structure(self):
        self.standard_set()
        data, manifest = self.run_build()
        self.assertEqual(data["schema"], b.DATA_SCHEMA)
        self.assertEqual(data["months"], ["2025-11", "2026-01", "2026-02"])
        self.assertEqual(data["gaps"], ["2025-12"])
        self.assertEqual(data["partial_months"], ["2026-01"])
        self.assertEqual(data["ac2_from_month"], "2026-03")
        self.assertEqual(data["items"], ["FAKE0001", "FAKE0009", "FAKE0002", "FAKE0003"])
        self.assertEqual(data["item_mapped"], [True, False, True, True])
        self.assertEqual(data["columns"]["item"], [0, 1, 2, 0, 3])
        self.assertEqual(data["columns"]["month"], [0, 0, 1, 1, 2])
        self.assertEqual(data["columns"]["sold"], [5, -1, 3, 0, 7])
        self.assertEqual(data["month_units"], [4, 3, 7])
        self.assertEqual(data["month_items"], [2, 2, 1])
        c = data["counts"]
        self.assertEqual((c["units"], c["unmapped_items"], c["unmapped_units"]), (14, 1, -1))
        self.assertEqual((c["zero_rows"], c["negative_rows"]), (1, 1))
        self.assertEqual(manifest["files_after_last_month_excluded"], ["2026-03.xlsx"])
        self.assertEqual(manifest["files_ignored"], [".FAKE ITEM LIST.xlsx"])
        self.assertEqual([s["total_rows_skipped"] for s in manifest["source_files"]], [1, 1, 1])
        self.assertEqual(manifest["columns_read"], ["A Item Code", "G Sold Qty"])

    def test_outputs_are_units_only_and_deterministic(self):
        self.standard_set()
        data, manifest = self.run_build()
        out, final = b.write_outputs(self.out, self.ac1, data, manifest)
        payload = (out / b.DATA_NAME).read_bytes()
        text = gzip.decompress(payload).decode("ascii") + (out / b.MANIFEST_NAME).read_text("ascii")
        for secret in (SECRET_DESC, SECRET_AMOUNT, "FAKE-GRP", "FAKE-BRAND", "9.99%"):
            self.assertNotIn(secret, text)
        self.assertEqual(final["data_file"]["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(b.encode_data(data), payload)  # fixed gzip time, sorted keys
        self.assertEqual(sorted(p.name for p in out.iterdir()), sorted([b.DATA_NAME, b.MANIFEST_NAME]))

    def test_description_strings_are_never_resolved(self):
        write_xlsx(self.ac1 / "2026-01.xlsx", month_rows(("FAKE0001", 1)))
        seen = []
        real = b._shared_strings

        def spy(z, wanted):
            found = real(z, wanted)
            seen.extend(found.values())
            return found

        b._shared_strings = spy
        try:
            b.read_month_file(self.ac1 / "2026-01.xlsx")
        finally:
            b._shared_strings = real
        self.assertIn("FAKE0001", seen)
        self.assertNotIn(SECRET_DESC, seen)
        self.assertNotIn("FAKE-GRP", seen)

    def test_inline_string_codes(self):
        write_xlsx(self.ac1 / "2026-01.xlsx", month_rows(("FAKE0001", 2)), inline_codes=True)
        rows, info = b.read_month_file(self.ac1 / "2026-01.xlsx")
        self.assertEqual(rows, [("FAKE0001", 2)])

    def assert_fails(self, rows, fragment, name="2026-01.xlsx"):
        write_xlsx(self.ac1 / name, rows)
        with self.assertRaises(b.BuildError) as ctx:
            b.read_month_file(self.ac1 / name)
        msg = str(ctx.exception)
        self.assertIn(fragment, msg)
        for secret in ("FAKE0001", "FAKE0002", SECRET_DESC, SECRET_AMOUNT):
            self.assertNotIn(secret, msg)

    def test_header_mismatch_fails(self):
        bad = list(HEADER)
        bad[6] = "Qty"
        self.assert_fails([bad, item_row("FAKE0001", 1)], "header row")
        self.assert_fails([HEADER + ["Extra"], item_row("FAKE0001", 1)], "header row")

    def test_duplicate_code_fails(self):
        self.assert_fails(month_rows(("FAKE0001", 1), ("fake0001", 2)), "repeated")

    def test_fractional_qty_fails(self):
        self.assert_fails([HEADER, item_row("FAKE0001", 1.5)], "whole number")

    def test_text_qty_fails(self):
        self.assert_fails([HEADER, item_row("FAKE0001", "1")], "not a number")

    def test_numeric_code_fails(self):
        self.assert_fails([HEADER, item_row(1234567890123, 1)], "not text")

    def test_codeless_row_before_last_fails(self):
        rows = [HEADER, total_row(1), item_row("FAKE0001", 1)]
        self.assert_fails(rows, "before the last row")

    def test_not_a_zip_fails(self):
        (self.ac1 / "2026-01.xlsx").write_bytes(b"not a zip")
        with self.assertRaises(b.BuildError):
            b.read_month_file(self.ac1 / "2026-01.xlsx")

    def test_out_dir_guards(self):
        self.standard_set()
        data, manifest = self.run_build()
        with self.assertRaises(b.BuildError):
            b.write_outputs(self.ac1 / "sub", self.ac1, data, manifest)
        archive = self.root / "archive"
        archive.mkdir()
        (archive / "last_run_status.json").write_text("{}")
        with self.assertRaises(b.BuildError):
            b.write_outputs(archive, self.ac1, data, manifest)
        self.assertEqual(sorted(p.name for p in archive.iterdir()), ["last_run_status.json"])

    def test_no_month_files_or_bad_settings_fail(self):
        with self.assertRaises(b.BuildError):
            self.run_build()
        self.standard_set()
        with self.assertRaises(b.BuildError):
            self.run_build(last_month="2026-13")
        with self.assertRaises(b.BuildError):
            self.run_build(partial_months=("Jan-2026",))

    def test_bad_item_index_fails(self):
        self.standard_set()
        self.index.write_bytes(b"not gzip")
        with self.assertRaises(b.BuildError):
            self.run_build()

    def test_main_exit_codes(self):
        self.standard_set()
        args = ["--ac1-dir", str(self.ac1), "--item-index", str(self.index), "--out-dir",
                str(self.out), "--last-month", "2026-02", "--partial-months", ""]
        self.assertEqual(b.main(args), 0)
        manifest = json.loads((self.out / b.MANIFEST_NAME).read_text("ascii"))
        self.assertEqual(manifest["partial_months"], [])
        self.assertEqual(b.main(args[:-4] + ["--last-month", "bad"]), 2)

    # G2 #296 LATER L1-L4 -------------------------------------------------------------------

    def test_total_row_must_equal_the_item_rows(self):
        rows = [HEADER, item_row("FAKE0001", 2), item_row("FAKE0002", 3), total_row(6)]
        self.assert_fails(rows, "do not add up to the total row")
        write_xlsx(self.ac1 / "2026-01.xlsx", month_rows(("FAKE0001", 2), ("FAKE0002", -1)))
        rows, info = b.read_month_file(self.ac1 / "2026-01.xlsx")
        self.assertEqual((info["total_rows_skipped"], info["total_row_checked"]), (1, True))
        self.assert_fails([HEADER, item_row("FAKE0001", 2), total_row("x")], "total row")

    def test_labelled_total_row_is_not_an_item(self):
        rows = [HEADER, item_row("FAKE0001", 2), item_row("FAKE0002", 3), item_row("Grand Total", 5)]
        write_xlsx(self.ac1 / "2026-01.xlsx", rows)
        got, info = b.read_month_file(self.ac1 / "2026-01.xlsx")
        self.assertEqual(got, [("FAKE0001", 2), ("FAKE0002", 3)])
        self.assertEqual(info["total_rows_skipped"], 1)
        self.assert_fails([HEADER, item_row("FAKE0001", 2), item_row("TOTAL", 9)], "do not add up")

    def test_gaps_run_to_the_last_month_setting(self):
        write_xlsx(self.ac1 / "2026-01.xlsx", month_rows(("FAKE0001", 1)))
        write_xlsx(self.ac1 / "2026-02.xlsx", month_rows(("FAKE0001", 1)))
        data, manifest = self.run_build(last_month="2026-04")
        self.assertEqual(data["gaps"], ["2026-03", "2026-04"])
        self.assertEqual(manifest["gaps"], ["2026-03", "2026-04"])
        self.assertEqual(data["ac2_from_month"], "2026-05")

    def test_month_file_names_match_without_case_and_near_misses_fail(self):
        write_xlsx(self.ac1 / "2026-01.XLSX", month_rows(("FAKE0001", 1)))
        data, _manifest = self.run_build()
        self.assertEqual(data["months"], ["2026-01"])
        for bad in ("2026-02 (1).xlsx", "2026-02.xls", "2026-13.xlsx", "2026-2.xlsx"):
            write_xlsx(self.ac1 / bad, month_rows(("FAKE0001", 1)))
            with self.assertRaises(b.BuildError) as ctx:
                self.run_build()
            self.assertIn(bad, str(ctx.exception))
            (self.ac1 / bad).unlink()

    def _rewrite_sheet(self, name, old, new):
        path = self.ac1 / name
        with zipfile.ZipFile(path) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        parts["xl/worksheets/sheet1.xml"] = parts["xl/worksheets/sheet1.xml"].replace(old, new, 1)
        with zipfile.ZipFile(path, "w") as z:
            for n, data in parts.items():
                z.writestr(n, data)

    def test_type_and_overflow_errors_name_the_file_and_exit_2(self):
        write_xlsx(self.ac1 / "2026-01.xlsx", month_rows(("FAKE0001", 1)))
        self._rewrite_sheet("2026-01.xlsx", b'<row r="2">', b"<row>")
        with self.assertRaises(b.BuildError) as ctx:
            b.read_month_file(self.ac1 / "2026-01.xlsx")
        self.assertIn("2026-01.xlsx", str(ctx.exception))
        self.assert_fails([HEADER, item_row("FAKE0001", float("inf"))], "whole number")
        write_xlsx(self.ac1 / "2026-02.xlsx", month_rows(("FAKE0001", 1)))
        self._rewrite_sheet("2026-02.xlsx", b'r="G2"', b'r="2"')
        with self.assertRaises(b.BuildError) as ctx:
            b.read_month_file(self.ac1 / "2026-02.xlsx")
        self.assertIn("2026-02.xlsx", str(ctx.exception))
        args = ["--ac1-dir", str(self.ac1), "--item-index", str(self.index), "--out-dir", str(self.out),
                "--last-month", "2026-02"]
        self.assertEqual(b.main(args), 2)
        self.assertFalse(self.out.exists())


# Money build (#246) ----------------------------------------------------------------------------

RATIO = "8.88%"      # K, L: never read by either build
AVERAGE = "7777.77"  # M, N: never read by either build


def money_row(code, qty, sub, cost, group="FAKE-GRP", itype="FAKE-BRAND", profit=None):
    profit = round(sub - cost, 6) if profit is None else profit
    return [code, SECRET_DESC, SECRET_DESC, group, itype, "EACH", qty, sub, cost, profit,
            RATIO, RATIO, AVERAGE, AVERAGE]


def money_total(qty, sub, cost, profit=None):
    profit = round(sub - cost, 6) if profit is None else profit
    return [None] * 6 + [qty, sub, cost, profit, RATIO, RATIO, AVERAGE, AVERAGE]


def money_month(*items):
    """items: (code, qty, sub, cost[, group, type]). Appends a correct grand-total row."""
    rows = [money_row(*it) for it in items]
    return [HEADER] + rows + [money_total(sum(r[6] for r in rows), round(sum(r[7] for r in rows), 6),
                                          round(sum(r[8] for r in rows), 6))]


class Ac1MoneyBuildTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ac1 = self.root / "ac1"
        self.ac1.mkdir()
        self.index = self.root / "stock_item_index.json.gz"
        write_index(self.index, ["FAKE0001", "FAKE0002"])
        self.out = self.root / "money_out"

    def tearDown(self):
        self._tmp.cleanup()

    def standard_set(self):
        # Binary-float artefacts and a cost with fractions of a cent, as in the real exports.
        write_xlsx(self.ac1 / "2025-11.xlsx", money_month(
            ("FAKE0001", 2, 10.100000000000001, 4.12345, "FAKE-GRP", "FAKE-BRAND-A"),
            ("FAKE0009", -1, -5.0, -2.5, "FAKE-GRP-2", "")))
        # 2025-12 missing -> gap
        write_xlsx(self.ac1 / "2026-01.xlsx", money_month(
            ("FAKE0001", 1, 20.0, 8.0, "FAKE-GRP", "FAKE-BRAND-B"),
            ("FAKE0002", 3, 30.0, 12.0, "FAKE-GRP", "FAKE-BRAND-A")))
        write_xlsx(self.ac1 / "2026-02.xlsx", money_month(("FAKE0002", 0, 0.0, 0.0)))
        # After the cut-over: AC2 owns this month, so the AC1 file is excluded and listed.
        write_xlsx(self.ac1 / "2026-03.xlsx", money_month(("FAKE0002", 50, 999.0, 1.0)))

    def run_build(self, **kw):
        kw.setdefault("last_month", "2026-02")
        kw.setdefault("partial_months", ("2026-01",))
        return b.build_money(self.ac1, self.index, built_at="2026-12-08T00:00:00+08:00", **kw)

    def test_both_files_carry_the_one_agreed_name(self):
        """#292 row 290: a next build wrote "the shops only", which nobody can confirm (INT-AUT292-071)."""
        self.standard_set()
        agreed = "Old AutoCount, all sales in the report"
        self.assertIn('OLD_BOOK = "%s"' % agreed, (ROOT / "dashboards" / "hub" / "hub_metrics.js").read_text(encoding="utf-8"), "the Hub's own name for it")
        for data, manifest in (self.run_build(), b.build(self.ac1, self.index, last_month="2026-02", partial_months=("2026-01",))):
            self.assertEqual((data["label"], manifest["label"]), (agreed, agreed))
            for text in (json.dumps(data), json.dumps(manifest), b.__doc__):
                self.assertNotRegex(" ".join(text.split()), r"(?i)shops only|MG and JBM|AC1 history \(|size mix and seasonality")

    def test_happy_path_money_columns_and_totals(self):
        self.standard_set()
        data, manifest = self.run_build()
        self.assertEqual(data["schema"], b.MONEY_DATA_SCHEMA)
        self.assertEqual(data["label"], b.LABEL)
        self.assertIn("sales and units by month and brand, with no cost or margin to be given from it (INT-AUT292-072)", data["use"])
        self.assertEqual(data["fields"], ["item", "month", "sold", "subtotal", "cost"])
        self.assertEqual(data["items"], ["FAKE0001", "FAKE0009", "FAKE0002"])
        self.assertEqual(data["item_mapped"], [True, False, True])
        cols = data["columns"]
        self.assertEqual(cols["item"], [0, 1, 0, 2, 2])
        self.assertEqual(cols["month"], [0, 0, 1, 1, 2])
        self.assertEqual(cols["sold"], [2, -1, 1, 3, 0])
        self.assertEqual(cols["subtotal"], [10.1, -5.0, 20.0, 30.0, 0.0])
        self.assertEqual(cols["cost"], [4.1235, -2.5, 8.0, 12.0, 0.0])  # 4 decimals, half-up
        self.assertEqual(data["month_subtotal"], [5.1, 50.0, 0.0])
        self.assertEqual(data["month_cost"], [1.62, 20.0, 0.0])  # 1.6235 -> to the cent
        self.assertEqual(data["month_units"], [1, 4, 0])
        self.assertEqual(data["year_totals"], [
            {"year": "2025", "months": 1, "sold": 1, "subtotal": 5.1, "cost": 1.62},
            {"year": "2026", "months": 2, "sold": 4, "subtotal": 50.0, "cost": 20.0}])
        self.assertEqual(manifest["year_totals"], data["year_totals"])
        c = data["counts"]
        self.assertEqual((c["subtotal"], c["cost"], c["units"]), (55.1, 21.62, 5))
        self.assertEqual((c["unmapped_items"], c["unmapped_subtotal"]), (1, -5.0))
        for src in manifest["source_files"]:
            self.assertEqual(src["rounding_diff"], {"subtotal": 0.0, "cost": 0.0})
        self.assertEqual(manifest["source_files"][0]["total_row"],
                         {"sold": 1, "subtotal": 5.1, "cost": 1.62})

    def test_brand_and_category_dictionaries(self):
        self.standard_set()
        data, _manifest = self.run_build()
        self.assertEqual(data["groups"], ["FAKE-GRP", "FAKE-GRP-2"])
        # Only each item's latest value is kept: FAKE0001 A -> B, FAKE0002 A -> FAKE-BRAND, so
        # FAKE-BRAND-A is no item's latest type. FAKE0009's blank type is null, never guessed.
        self.assertEqual(data["types"], ["FAKE-BRAND", "FAKE-BRAND-B"])
        self.assertEqual(data["item_type"], [1, None, 0])
        self.assertEqual(data["item_group"], [0, 1, 0])
        c = data["counts"]
        self.assertEqual((c["items_without_type"], c["items_type_changed"]), (1, 2))
        self.assertEqual((c["items_without_group"], c["items_group_changed"]), (0, 0))

    def test_one_source_per_month(self):
        self.standard_set()
        data, manifest = self.run_build()
        self.assertEqual(data["months"], ["2025-11", "2026-01", "2026-02"])
        self.assertEqual(data["ac2_from_month"], "2026-03")
        self.assertTrue(all(m < data["ac2_from_month"] for m in data["months"]))
        self.assertEqual(manifest["files_after_last_month_excluded"], ["2026-03.xlsx"])
        self.assertNotIn(999.0, data["columns"]["subtotal"])
        # Moving the cut-over moves the month to AC1, never into both sources.
        data, manifest = self.run_build(last_month="2026-03")
        self.assertEqual(data["months"][-1], "2026-03")
        self.assertEqual(data["ac2_from_month"], "2026-04")
        self.assertEqual(manifest["files_after_last_month_excluded"], [])

    def test_gaps_and_partial_months_are_listed(self):
        self.standard_set()
        data, manifest = self.run_build(last_month="2026-04")
        self.assertEqual(data["gaps"], ["2025-12", "2026-04"])
        self.assertEqual(manifest["gaps"], ["2025-12", "2026-04"])
        self.assertEqual(data["partial_months"], ["2026-01"])
        self.assertEqual(manifest["partial_months"], ["2026-01"])
        self.assertEqual(data["counts"]["gap_months"], 2)
        self.assertNotIn("2025-12", data["months"])  # a gap is never a zero month

    def assert_fails(self, rows, fragment):
        write_xlsx(self.ac1 / "2026-01.xlsx", rows)
        with self.assertRaises(b.BuildError) as ctx:
            b.read_month_file(self.ac1 / "2026-01.xlsx", money=True)
        msg = str(ctx.exception)
        self.assertIn(fragment, msg)
        for secret in ("FAKE0001", SECRET_DESC, "FAKE-GRP", "12.34", "3.5"):
            self.assertNotIn(secret, msg)

    def test_total_row_mismatch_stops_the_build(self):
        items = [money_row("FAKE0001", 1, 12.34, 3.5)]
        self.assert_fails([HEADER] + items + [money_total(1, 12.36, 3.5)],
                          "do not add up to the total row (column H)")
        self.assert_fails([HEADER] + items + [money_total(1, 12.34, 3.52, profit=8.82)],
                          "do not add up to the total row (column I)")
        self.assert_fails([HEADER] + items + [money_total(2, 12.34, 3.5)],
                          "do not add up to the total row (column G)")
        # A float artefact inside the tolerance passes.
        write_xlsx(self.ac1 / "2026-01.xlsx",
                   [HEADER] + items + [money_total(1, 12.340000000001, 3.5)])
        rows, info = b.read_month_file(self.ac1 / "2026-01.xlsx", money=True)
        self.assertEqual(info["total_row"], {"sold": 1, "subtotal": 12.34, "cost": 3.5})
        # The whole build stops and main writes nothing.
        write_xlsx(self.ac1 / "2026-01.xlsx", [HEADER] + items + [money_total(1, 99.0, 3.5)])
        args = ["--money", "--ac1-dir", str(self.ac1), "--item-index", str(self.index),
                "--out-dir", str(self.out), "--last-month", "2026-01"]
        self.assertEqual(b.main(args), 2)
        self.assertFalse(self.out.exists())

    def test_money_needs_a_total_row(self):
        self.assert_fails([HEADER, money_row("FAKE0001", 1, 12.34, 3.5)], "no grand-total row")

    def test_profit_must_equal_subtotal_minus_cost(self):
        rows = [HEADER, money_row("FAKE0001", 1, 12.34, 3.5, profit=1.0), money_total(1, 12.34, 3.5)]
        self.assert_fails(rows, "Profit is not Subtotal minus Total Cost")

    def test_text_in_a_money_column_stops(self):
        bad = money_row("FAKE0001", 1, 12.34, 3.5)
        bad[7] = "12.34"  # written as a shared string
        self.assert_fails([HEADER, bad, money_total(1, 12.34, 3.5)], "column H is not a number")
        bad = money_row("FAKE0001", 1, 12.34, 3.5, itype=42)
        self.assert_fails([HEADER, bad, money_total(1, 12.34, 3.5)], "column E is not text")

    def test_never_resolves_descriptions(self):
        write_xlsx(self.ac1 / "2026-01.xlsx", money_month(("FAKE0001", 1, 12.34, 3.5)))
        seen = []
        real = b._shared_strings

        def spy(z, wanted):
            found = real(z, wanted)
            seen.extend(found.values())
            return found

        b._shared_strings = spy
        try:
            b.read_month_file(self.ac1 / "2026-01.xlsx", money=True)
        finally:
            b._shared_strings = real
        self.assertIn("FAKE-GRP", seen)
        self.assertNotIn(SECRET_DESC, seen)
        self.assertNotIn("EACH", seen)

    def test_outputs_finance_only_and_deterministic(self):
        self.standard_set()
        data, manifest = self.run_build()
        out, final = b.write_outputs(self.out, self.ac1, data, manifest, money=True)
        self.assertEqual(sorted(p.name for p in out.iterdir()),
                         sorted([b.MONEY_DATA_NAME, b.MONEY_MANIFEST_NAME]))
        payload = (out / b.MONEY_DATA_NAME).read_bytes()
        self.assertEqual(b.encode_data(data), payload)
        self.assertEqual(final["data_file"]["sha256"], hashlib.sha256(payload).hexdigest())
        text = gzip.decompress(payload).decode("ascii") + (out / b.MONEY_MANIFEST_NAME).read_text("ascii")
        for secret in (SECRET_DESC, "EACH", RATIO, AVERAGE):
            self.assertNotIn(secret, text)

    def test_money_never_lands_beside_stock_files(self):
        self.standard_set()
        data, manifest = self.run_build()
        stock_files = ("ac1_sales_monthly.json.gz", "stock_item_index.json.gz",
                       "stock_balance_latest.csv", "stock_dashboard_feed.json.gz",
                       "analysis_manifest.json")
        for marker in stock_files:
            folder = self.root / ("stock_" + marker.replace(".", "_"))
            folder.mkdir()
            (folder / marker).write_bytes(b"x")
            with self.assertRaises(b.BuildError) as ctx:
                b.write_outputs(folder, self.ac1, data, manifest, money=True)
            self.assertIn("stock files", str(ctx.exception))
            self.assertEqual([p.name for p in folder.iterdir()], [marker])
        archive = self.root / "archive"
        archive.mkdir()
        (archive / "last_run_status.json").write_text("{}")
        with self.assertRaises(b.BuildError):
            b.write_outputs(archive, self.ac1, data, manifest, money=True)

    def test_main_money_mode(self):
        self.standard_set()
        args = ["--money", "--ac1-dir", str(self.ac1), "--item-index", str(self.index),
                "--out-dir", str(self.out), "--last-month", "2026-02"]
        self.assertEqual(b.main(args), 0)
        manifest = json.loads((self.out / b.MONEY_MANIFEST_NAME).read_text("ascii"))
        self.assertEqual(manifest["schema"], b.MONEY_MANIFEST_SCHEMA)
        self.assertEqual(manifest["data_file"]["name"], b.MONEY_DATA_NAME)
        self.assertIn("H Subtotal", manifest["columns_read"])
        self.assertFalse((self.out / b.DATA_NAME).exists())

    def test_units_build_still_reads_only_code_and_qty(self):
        # A money workbook through the units build: same units, no money anywhere.
        self.standard_set()
        data, manifest = b.build(self.ac1, self.index, last_month="2026-02",
                                 built_at="2026-12-08T00:00:00+08:00")
        self.assertEqual(data["fields"], ["item", "month", "sold"])
        self.assertEqual(manifest["columns_read"], ["A Item Code", "G Sold Qty"])
        text = json.dumps([data, manifest])
        for secret in ("FAKE-GRP", "FAKE-BRAND", "10.1", "4.12"):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
