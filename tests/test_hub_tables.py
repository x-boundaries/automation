"""Offline tests for the Hub's sortable tables and Export to Excel model (dashboards/hub/hub_tables.js, #292).

The private Hub page sorts every table by clicking its column title and exports what a table shows to a .xlsx
file. The page reads each cell's text; this module turns that text into a value (numbers as numbers, dates as
dates, blanks last), orders rows, and turns a table on screen into a sheet for dashboards/hub/hub_xlsx.js.

Node runs the real module; every value here is made up. A missing Node runtime fails the tests.
"""

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "dashboards" / "hub" / "hub_tables.js"

DRIVER = r"""
const T = require(process.argv[1]);
let buf = '';
process.stdin.on('data', (d) => { buf += d; });
process.stdin.on('end', () => {
  const out = JSON.parse(buf).map((c) => {
    try { return T[c.fn].apply(null, c.args); }
    catch (e) { return { error: e.code || String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""

def day(iso):
    """Days since 1 Jan 1970 for an ISO day, the number cellValue gives a date."""
    import datetime
    return (datetime.date.fromisoformat(iso) - datetime.date(1970, 1, 1)).days


def run(*calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE)], input=json.dumps([{"fn": f, "args": a} for f, a in calls]),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


def values(*texts):
    return run(*[("cellValue", [t]) for t in texts])


class CellValueTests(unittest.TestCase):
    def test_money_counts_and_signs(self):
        got = values("1,234.50", "-1,234.50", "S$1,234.50", "-S$1,234.50", "+S$123.00", "12", "2.3", "0", "+1.2 pts", "-0.5 pts")
        self.assertEqual([(g["kind"], g["sort"], g["value"], g["fmt"]) for g in got], [
            ("num", 1234.5, 1234.5, "#,##0.00"), ("num", -1234.5, -1234.5, "#,##0.00"), ("num", 1234.5, 1234.5, "#,##0.00"),
            ("num", -1234.5, -1234.5, "#,##0.00"), ("num", 123, 123, "#,##0.00"), ("num", 12, 12, "#,##0"), ("num", 2.3, 2.3, "#,##0.0"),
            ("num", 0, 0, "#,##0"), ("num", 1.2, 1.2, "#,##0.0"), ("num", -0.5, -0.5, "#,##0.0")])

    def test_percent_is_a_fraction_and_the_arrow_gives_the_sign(self):
        got = values("12.3%", "0.00%", "-5%", "▼ 12.30%", "▲ 3.0%", "+S$123.00 ▲ 12.0%")
        self.assertEqual([(g["kind"], g["fmt"]) for g in got], [("num", "0.0%"), ("num", "0.00%"), ("num", "0%"), ("num", "0.00%"), ("num", "0.0%"), ("num", "#,##0.00")])
        for g, want in zip(got, [0.123, 0, -0.05, -0.123, 0.03, 123]):
            self.assertAlmostEqual(g["sort"], want, places=12)
            self.assertAlmostEqual(g["value"], want, places=12)
        # The down arrow sorts below the up arrow, whatever the size (F2: the sign is only in the glyph).
        self.assertLess(got[3]["sort"], got[4]["sort"])

    def test_blank_words_sort_as_blank_and_keep_their_text(self):
        got = values("n/a", "no %", "(no %)", "none", "Gap", "", "   ", "no sales", "—", "-")
        self.assertEqual({g["kind"] for g in got}, {"blank"})
        self.assertEqual({g["sort"] for g in got}, {None})
        self.assertEqual([g["value"] for g in got], ["n/a", "no %", "(no %)", "none", "Gap", "", "", "no sales", "—", "-"])

    def test_capped_cover_sorts_as_its_floor_and_exports_as_text(self):
        (g,) = values("99+")
        self.assertEqual((g["kind"], g["sort"], g["value"], g["fmt"]), ("num", 100, "99+", None))

    def test_days_months_and_week_ranges(self):
        got = values("2026-11-02", "1 Oct 2026", "21 Nov 2026", "2026-11", "Nov 2026", "Sept 2025", "2026-11-02 to 2026-11-08")
        self.assertEqual([(g["kind"], g["sort"], g["fmt"]) for g in got], [
            ("date", day("2026-11-02"), "d mmm yyyy"), ("date", day("2026-10-01"), "d mmm yyyy"), ("date", day("2026-11-21"), "d mmm yyyy"),
            ("date", day("2026-11-01"), "mmm yyyy"), ("date", day("2026-11-01"), "mmm yyyy"), ("date", day("2025-09-01"), "mmm yyyy"),
            ("date", day("2026-11-02"), None)])
        self.assertEqual(got[-1]["value"], "2026-11-02 to 2026-11-08")   # a week range exports as its own words

    def test_text_and_impossible_dates_stay_text(self):
        got = values("ZP001", "Shopee", "2026-13-01", "31 Feb 2026", "12 apples", "S$", "1.2.3")
        self.assertEqual([g["kind"] for g in got], ["text"] * 7)
        self.assertEqual(got[0]["sort"], "ZP001")


class ColumnKindTests(unittest.TestCase):
    def test_kinds(self):
        dates = [{"kind": "date"}, {"kind": "blank"}, {"kind": "date"}]
        codes = [{"kind": "text"}, {"kind": "num"}]
        got = run(("columnKind", [True, codes]), ("columnKind", [False, dates]), ("columnKind", [False, codes]),
                  ("columnKind", [False, [{"kind": "blank"}]]), ("columnKind", [False, []]))
        self.assertEqual(got, ["num", "date", "text", "text", "text"])


class SortOrderTests(unittest.TestCase):
    def order(self, texts, kind, direction, pinned=None):
        cells = values(*texts)
        (got,) = run(("sortOrder", [cells, pinned or [False] * len(texts), direction, kind]))
        return got

    def test_numbers_sort_as_numbers_blanks_last_both_ways(self):
        texts = ["1,000.00", "n/a", "-5.00", "200.00", "no %", "▼ 1.0%"]
        self.assertEqual(self.order(texts, "num", 1), [2, 5, 3, 0, 1, 4])
        self.assertEqual(self.order(texts, "num", -1), [0, 3, 5, 2, 1, 4])

    def test_text_in_a_number_column_counts_as_blank(self):
        self.assertEqual(self.order(["5", "Total so far", "3"], "num", 1), [2, 0, 1])

    def test_dates_sort_by_day(self):
        texts = ["Nov 2026", "2026-10-15", "1 Oct 2026", "", "2026-11-02 to 2026-11-08"]
        self.assertEqual(self.order(texts, "date", 1), [2, 1, 0, 4, 3])
        self.assertEqual(self.order(texts, "date", -1), [4, 0, 1, 2, 3])

    def test_text_uses_natural_order_and_ties_keep_the_page_order(self):
        texts = ["A10", "a2", "B1", "A2", "", "a2"]
        self.assertEqual(self.order(texts, "text", 1), [1, 3, 5, 0, 2, 4])
        self.assertEqual(self.order(texts, "text", -1), [2, 0, 1, 3, 5, 4])

    def test_pinned_rows_stay_last_in_their_order(self):
        texts = ["3", "1", "9", "2"]
        self.assertEqual(self.order(texts, "num", 1, [False, True, False, False]), [3, 0, 2, 1])
        self.assertEqual(self.order(texts, "num", -1, [True, False, True, False]), [3, 1, 0, 2])

    def test_the_first_press_shows_the_biggest_figure_or_the_first_name(self):
        """#292 row 130: a press on Net sales asks which is the biggest; a press on Brand asks for A to Z."""
        self.assertEqual(run(("nextDir", [None, "Net sales", "num"]), ("nextDir", [None, "Brand", "text"]), ("nextDir", [None, "Month", "date"])), [-1, 1, 1])
        self.assertEqual(run(("nextDir", [{"col": "Month", "dir": 1}, "Net sales", "num"]), ("nextDir", [{"col": "Net sales", "dir": -1}, "Month", "date"])), [-1, 1],
                         "another title starts again")

    def test_each_further_press_turns_it_round(self):
        got = run(*[("nextDir", [{"col": "X", "dir": d}, "X", k]) for k in ("num", "text", "date") for d in (1, -1)])
        self.assertEqual(got, [-1, 1] * 3)


class PageSortValueTests(unittest.TestCase):
    """A cell whose words are not one number or date can carry the value it sorts by (the page's data-v).

    The Trend table "Sales and margin by month" labels the running month as a day range ("1 Dec 2026 to 18 Dec
    2026"); its row carries the month ("2026-12") so the Month column still sorts as dates (G2 PR 533 M1).
    """

    # The labels come from the real metrics module over its own fake fixture, then go through the same calls the
    # page's table kit makes on a click: cellValue(words, data-v) per row, columnKind, sortOrder.
    LABELS_DRIVER = r"""
const H = require(process.argv[1]), T = require(process.argv[2]), fs = require('fs');
const main = JSON.parse(fs.readFileSync(process.argv[3], 'utf8')).main;
const model = H.parseItemDays(main.item_days), feed = H.parseMarginFeed(main.feed);
const rows = model.months.map((ym) => ({ month: ym, label: H.homeTiles(model, feed, { month: ym }).label }));
const cells = rows.map((r) => T.cellValue(r.label, r.month));
const kind = T.columnKind(false, cells), pins = rows.map(() => false);
process.stdout.write(JSON.stringify({ rows: rows, kind: kind, asc: T.sortOrder(cells, pins, 1, kind), desc: T.sortOrder(cells, pins, -1, kind),
  sheet: T.sheet({ name: 'Trend', columns: [{ label: 'Month' }], rows: rows.map((r) => [{ text: r.label, v: r.month }]) }).rows }));
"""

    def test_a_running_month_from_the_metrics_module_sorts_as_a_date(self):
        proc = subprocess.run(["node", "-e", self.LABELS_DRIVER, str(ROOT / "dashboards" / "hub" / "hub_metrics.js"), str(MODULE),
                               str(ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture")],
                              capture_output=True, text=True, timeout=120, encoding="utf-8")
        if proc.returncode != 0:
            raise AssertionError("node failed: " + proc.stderr[-2000:])
        got = json.loads(proc.stdout)
        labels = [r["label"] for r in got["rows"]]
        self.assertEqual(labels, ["Oct 2026", "1 Nov 2026 to 10 Nov 2026"])   # Nov is the running month in the fixture
        self.assertEqual(got["kind"], "date")
        self.assertEqual([labels[i] for i in got["asc"]], ["Oct 2026", "1 Nov 2026 to 10 Nov 2026"])
        self.assertEqual([labels[i] for i in got["desc"]], ["1 Nov 2026 to 10 Nov 2026", "Oct 2026"])
        # Export: a whole month is an Excel date; the running month keeps its words.
        self.assertEqual(got["sheet"], [[{"t": "d", "v": day("2026-10-01"), "fmt": "mmm yyyy"}], [{"t": "s", "v": "1 Nov 2026 to 10 Nov 2026"}]])

    def test_six_months_with_the_latest_running_sort_by_month_both_ways(self):
        months = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
        labels = ["Jul 2026", "Aug 2026", "Sep 2026", "Oct 2026", "Nov 2026", "1 Dec 2026 to 18 Dec 2026"]
        newest = list(range(5, -1, -1))   # the page lists the newest month first
        cells = run(*[("cellValue", [labels[i], months[i]]) for i in newest])
        (kind,) = run(("columnKind", [False, cells]))
        self.assertEqual(kind, "date")
        self.assertEqual(cells[0]["sort"], day("2026-12-01"))
        asc, desc = run(("sortOrder", [cells, [False] * 6, 1, kind]), ("sortOrder", [cells, [False] * 6, -1, kind]))
        self.assertEqual([labels[newest[i]] for i in asc], labels)
        self.assertEqual([labels[newest[i]] for i in desc], labels[::-1])

    def test_the_sort_value_decides_the_kind_and_the_words_decide_the_export(self):
        got = run(("cellValue", ["1 Dec 2026 to 18 Dec 2026", "2026-12"]), ("cellValue", ["Nov 2026", "2026-11"]),
                  ("cellValue", ["S$1,234.50 (est.)", "1234.5"]), ("cellValue", ["Nov 2026", None]), ("cellValue", ["Nov 2026", ""]))
        self.assertEqual([(g["kind"], g["sort"], g["value"], g["fmt"], g["text"]) for g in got], [
            ("date", day("2026-12-01"), "1 Dec 2026 to 18 Dec 2026", None, "1 Dec 2026 to 18 Dec 2026"),
            ("date", day("2026-11-01"), day("2026-11-01"), "mmm yyyy", "Nov 2026"),
            ("num", 1234.5, "S$1,234.50 (est.)", None, "S$1,234.50 (est.)"),
            ("date", day("2026-11-01"), day("2026-11-01"), "mmm yyyy", "Nov 2026"),
            ("date", day("2026-11-01"), day("2026-11-01"), "mmm yyyy", "Nov 2026")])

    def test_words_and_sort_value_that_name_different_values_export_the_words(self):
        # G2 PR 533 r2 L5 (#292 row 13): words that read as one month or number while the sort value names another of
        # the same kind. The cell sorts by the sort value and exports its words as text, never the words' own value.
        got = run(("cellValue", ["Nov 2026", "2026-12"]), ("cellValue", ["S$10.00", "12"]))
        self.assertEqual([(g["kind"], g["sort"], g["value"], g["fmt"], g["text"]) for g in got], [
            ("date", day("2026-12-01"), "Nov 2026", None, "Nov 2026"),
            ("num", 12, "S$10.00", None, "S$10.00")])
        (sheet,) = run(("sheet", [{"name": "Mixed", "columns": [{"label": "Month"}, {"label": "Amount", "num": True}],
                                   "rows": [[{"text": "Nov 2026", "v": "2026-12"}, {"text": "S$10.00", "v": "12"}]]}]))
        self.assertEqual(sheet["rows"], [[{"t": "s", "v": "Nov 2026"}, {"t": "s", "v": "S$10.00"}]])

    def test_a_sort_value_that_is_not_a_number_or_date_is_refused(self):
        got = run(("cellValue", ["Dec 2026", "December-ish"]), ("cellValue", ["Dec 2026", "n/a"]))
        self.assertEqual(got, [{"error": "sort_value"}, {"error": "sort_value"}])


class SheetTests(unittest.TestCase):
    def test_a_table_on_screen_becomes_typed_cells(self):
        spec = {"name": "Trend", "columns": [{"label": "Month"}, {"label": "Net sales", "num": True}, {"label": "Code"}, {"label": "Change", "num": True}],
                "rows": [["Nov 2026", "S$1,234.50", "00123", "▼ 12.30%"], ["2026-10-01", "n/a", "ZP001", "99+"], ["", "-2.00", "", "Gap"]]}
        (got,) = run(("sheet", [spec]))
        self.assertEqual(got["name"], "Trend")
        self.assertEqual([c["label"] for c in got["columns"]], ["Month", "Net sales", "Code", "Change"])
        r0, r1, r2 = got["rows"]
        self.assertEqual(r0[0], {"t": "d", "v": day("2026-11-01"), "fmt": "mmm yyyy"})
        self.assertEqual(r0[1], {"t": "n", "v": 1234.5, "fmt": "#,##0.00"})
        self.assertEqual(r0[2], {"t": "s", "v": "00123"})                      # a code stays text: leading zeros survive
        self.assertEqual(r0[3]["t"], "n")
        self.assertAlmostEqual(r0[3]["v"], -0.123, places=12)
        self.assertEqual(r0[3]["fmt"], "0.00%")
        self.assertEqual(r1, [{"t": "d", "v": day("2026-10-01"), "fmt": "d mmm yyyy"}, {"t": "s", "v": "n/a"}, {"t": "s", "v": "ZP001"}, {"t": "s", "v": "99+"}])
        self.assertEqual(r2, [None, {"t": "n", "v": -2, "fmt": "#,##0.00"}, None, {"t": "s", "v": "Gap"}])

    def test_a_week_range_column_exports_as_text(self):
        (got,) = run(("sheet", [{"name": "Weeks", "columns": [{"label": "Week"}], "rows": [["2026-11-02 to 2026-11-08"], ["2026-11-09 to 2026-11-15"]]}]))
        self.assertEqual(got["rows"], [[{"t": "s", "v": "2026-11-02 to 2026-11-08"}], [{"t": "s", "v": "2026-11-09 to 2026-11-15"}]])

    def test_a_file_with_a_total_holds_the_rows_that_do_not_show(self):
        row, hidden, total = {"hidden": False, "total": False}, {"hidden": True, "total": False}, {"hidden": False, "total": True}
        self.assertEqual(run(("needsAll", [[row, hidden, total]]), ("needsAll", [[row, row, total]]), ("needsAll", [[row, hidden]]), ("needsAll", [[]])), [True, False, False, False])

    def test_a_table_can_say_something_over_its_rows(self):
        spec = {"name": "Order", "columns": [{"label": "Size"}], "rows": [["M"]]}
        plain, said = run(("sheet", [spec]), ("sheet", [dict(spec, title="All brands together: 24 units", sub=["Too low."])]))
        self.assertNotIn("title", plain)
        self.assertEqual((said["title"], said["sub"], said["rows"]), ("All brands together: 24 units", ["Too low."], plain["rows"]))

    def test_rows_must_match_the_columns(self):
        (got,) = run(("sheet", [{"name": "X", "columns": [{"label": "A"}], "rows": [["1", "2"]]}]))
        self.assertEqual(got, {"error": "sheet_shape"})


class FileNameTests(unittest.TestCase):
    def test_file_names(self):
        got = run(("fileName", [["XB Hub", "Trend and fees", "Sales and margin by month", "Nov 2026"]]),
                  ("fileName", [["XB Hub", "Data issues", 'Lazada: "held" <orders>/?*|\\', ""]]),
                  ("fileName", [["XB Hub", "x" * 300]]),
                  ("fileName", [["XB Hub", "History (AC1)", "History (AC1)", ""]]),
                  ("fileName", [["XB Hub", "Buying, Clear speed", "Clear speed", ""]]),
                  ("fileName", [["XB Hub", "Items and brands", "Brands, Nov 2026", "Nov 2026"]]))
        self.assertEqual(got[0], "XB Hub - Trend and fees - Sales and margin by month - Nov 2026.xlsx")
        self.assertEqual(got[1], "XB Hub - Data issues - Lazada held orders.xlsx")
        self.assertTrue(got[2].endswith(".xlsx") and len(got[2]) <= 150)
        # A part already said in an earlier one is left out (a table named like its view, a period in the title).
        self.assertEqual(got[3:], ["XB Hub - History (AC1).xlsx", "XB Hub - Buying, Clear speed.xlsx", "XB Hub - Items and brands - Brands, Nov 2026.xlsx"])


class MarginNoteTests(unittest.TestCase):
    """#520 row 43: every sheet that shows a margin carries the cost note, and no other sheet does."""

    def test_the_note_goes_with_a_margin_and_nowhere_else(self):
        note = "Made-up cost note."

        def sheet(columns, *rows, **more):
            return "sheet", [{"name": "T", "columns": [{"label": c} for c in columns], "rows": list(rows), **more}]

        got = run(sheet(["Month", "Margin before fees"], marginNote=note), sheet(["", "Shopee"], ["Sales", "1.00"], ["Profit after fees", "1.00"], marginNote=note),
                  sheet(["", "Shopee"], [{"text": "Margin after fees", "v": None}, "1.0%"], marginNote=note), sheet(["Item", "AC1 margin %"], marginNote=note), sheet(["Month", "After fees %"], marginNote=note),
                  sheet(["Item", "Units"], ["Marginal gloves", "2"], marginNote=note), sheet(["Item", "Margin %"], marginNote=""), sheet(["Item", "Margin %"]))
        self.assertEqual([g["notes"] for g in got], [[note]] * 5 + [[]] * 3)
        both, own = run(sheet(["Item", "Margin %"], notes=["Under the total."], marginNote=note), sheet(["Item", "Units"], notes=["Under the total."], marginNote=note))
        self.assertEqual((both["notes"], own["notes"]), (["Under the total.", note], ["Under the total."]), "a table's own lines go with it, margin or not (#520 row 130)")


if __name__ == "__main__":
    unittest.main()
