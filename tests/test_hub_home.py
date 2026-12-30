"""Offline tests for what the Hub's Home names and opens (dashboards/hub/hub_home.js, #292 rows 133 and 177).

The alerts and their limits are tested in test_hub_metrics.py, and what each button opens in test_hub_picks.py. Made-up data
only; no network. A missing Node fails the tests.
"""

import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRIVER = r"""
const H = require(process.argv[1]), ui = { esc: (t) => String(t).replace(/</g, '&lt;'), arrow: (c) => (c > 0 ? 'up ' : 'down ') + Math.abs(c * 100).toFixed(1), parts: (key, cents) => [{ v: cents, c: 'other' }], charts: require(require('path').join(process.argv[1], '../../shared/xb_charts.js')), how: (t) => '<how>' + t + '</how>' };
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => { const j = JSON.parse(s);
  if (j.at && j.off) j.off.forEach((k) => { j.at[k] = undefined; });
  process.stdout.write(JSON.stringify({ files: () => H.files(j.at), rows: () => H.channelRows(j.table, (k) => 'Name of ' + k, ui), list: () => H.topSellersHtml(j.list, { period: 'PERIOD', channels: 'All <channels', seg: '<seg>' }, ui), fees: () => H.FEES, consign: () => j.cases.map((c) => { const r = H.consignmentAt(c); return r === undefined ? 'not waited for' : r; }) }[j.fn]())); });
"""


def node(fn, **job):
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards" / "hub" / "hub_home.js")], input=json.dumps(dict(job, fn=fn)), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class Files(unittest.TestCase):
    NIGHT = {k: "2026-11-11T02:40:00" for k in ("feed", "itemDays", "orders", "shopify", "index", "state", "purchasing", "consignment")}

    def test_every_nightly_file_is_looked_at_with_its_own_limit(self):
        got = node("files", at=dict(self.NIGHT, state="2026-11-11T00:00:01+08:00", weekly=[{"name": "Weekly"}]))
        self.assertEqual([(f["name"], f["staleAfterMinutes"]) for f in got[:-1]], [
            ("Sales and margin figures", 1590), ("Sales by item and day", 1590), ("Orders of Shopify, stores and wholesale", 1590), ("Check against Shopify", 1590), ("Item list and stock now", 180),
            ("Stock history", 1590), ("Purchase orders", 1590), ("Consignment month", 1590)])
        self.assertEqual((got[0]["asOf"], got[5]["asOf"], got[-1]), ("2026-11-11T02:40:00+08:00", "2026-11-11T00:00:01+08:00", {"name": "Weekly"}), "a time without an offset is Singapore's")

    def test_a_file_that_could_not_be_read_is_named_and_one_nobody_waits_for_is_not(self):
        got = node("files", at=dict(self.NIGHT, state=None, index="", shopify=None), off=["purchasing", "consignment"])
        self.assertEqual([f["name"] for f in got if f["asOf"] is None], ["Check against Shopify", "Item list and stock now", "Stock history"])
        self.assertEqual(len(got), 6)


class ConsignmentFile(unittest.TestCase):
    """Home said that every file was on schedule while last night's consignment files could not be made (#292 row 133)."""

    MONTHS = 'require("./dashboards/hub/hub_consignment.js").months'

    def lists(self, *manifests):
        """The month lists as the page has them: the real reader over made-up nights."""
        p = subprocess.run(["node", "-e", "process.stdout.write(JSON.stringify(JSON.parse(process.argv[1]).map(%s)))" % self.MONTHS, json.dumps(manifests)], capture_output=True, text=True, encoding="utf-8", timeout=60, cwd=ROOT)
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        return json.loads(p.stdout)

    def test_a_failed_or_unreadable_file_is_not_on_schedule(self):
        night, dec = "2026-12-27T00:00:01+08:00", {"name": "consignment_2026-12.json.gz"}
        off, waiting, failed_first, failed_later, record, no_file, good = self.lists(
            {}, {"consignment": {"status": "published", "closed_months": [], "month_to_date": None}},
            {"consignment": {"status": "failed", "failure_class": "source_failed", "closed_months": [], "month_to_date": None}},
            {"files": [dec], "consignment": {"status": "failed", "closed_months": ["2026-12"], "month_to_date": None}},
            {"consignment": {"status": "failed", "failure_class": "consignment_record_failed", "closed_months": [], "month_to_date": None}},
            {"files": [dec], "consignment": {"status": "published", "closed_months": ["2026-11", "2026-12"], "month_to_date": None}},
            {"files": [dec], "consignment": {"status": "published", "closed_months": ["2026-12"], "month_to_date": None}})
        file = lambda list_, read=None: {"list": list_, "read": read or {}, "asOf": night}  # noqa: E731
        cases = {"still loading": (None, "not waited for"), "not switched on": (file(off), "not waited for"), "no month to show yet": (file(waiting), "not waited for"),
                 "failed, no final month yet": (file(failed_first), None), "failed, a final month is there": (file(failed_later, {"2026-12": {"model": {}}}), None),
                 "private record lost": (file(record), None), "a final month without a file": (file(no_file), None),
                 "month read": (file(good, {"2026-12": {"model": {}}}), night), "another month could not be read": (file(good, {"2026-12": {"model": {}}, "mtd": {"code": "partial"}}), None)}
        for code in ("partial", "mixed", "file_unreadable", "tool_error"):
            cases["month file " + code] = (file(good, {"2026-12": {"code": code, "ref": "HUB-X"}}), None)
        got = node("consign", cases=[c[0] for c in cases.values()])
        self.assertEqual(dict(zip(cases, got)), {k: v[1] for k, v in cases.items()})


class ChannelRows(unittest.TestCase):
    def test_one_short_row_for_each_channel_that_sold(self):
        row = lambda key, sales, share, change: {"key": key, "now": None, "totals": {"sales": sales}, "share": share, "change": change}  # noqa: E731
        got = node("rows", table={"rows": [row("other", -5000, -.003, -.5), row("mg", 400000, .245, None), row("jbm", 0, 0, -1), row("esales", 1234550, .755, .101)], "total": row("all", 1629550, 1, .05)})
        cells = [re.sub(r"<[^>]+>", "|", r).strip("|") for r in re.findall(r"<tr[^>]*>(.*?)</tr>", got.split("<tbody>")[1])]
        self.assertEqual([re.sub(r"\|+", "|", c) for c in cells], ["Name of esales|S$12,346|75.5%|up 10.1", "Name of mg|S$4,000|24.5%", "Name of other|-S$50|-0.3%|down 50.0", "All channels|S$16,296|100.0%|up 5.0"])
        self.assertNotIn("calm-mix-bar", got)
        self.assertEqual(re.findall(r"width:([\d.]+)%", got), ["100.00", "32.40"], "a bar for each amount over zero, against the largest")
        self.assertEqual(node("rows", table={"rows": []}), "")

    def test_margin_after_fees_says_which_fees_are_in_it(self):
        self.assertEqual(node("fees"), {"card": "after Shopee and Lazada fees", "how": "The fees in it are Shopee's and Lazada's only. Card fees, rent, staff and ads are not taken off."})


class TopList(unittest.TestCase):
    def test_all_are_there_and_those_that_need_a_look_come_first(self):
        def row(name, units, stock, cover, state, order=0):
            return {"item": "ZZ-" + name[-1], "name": name, "brand": "ZZ <b", "units": units, "stockNow": stock, "coverWeeks": cover, "state": state, "onOrder": order}
        rows = [row("Item A", 40, 90, 9.6, "ok"), row("Item B", 30, 4, .57, "low", 24), row("Item C", 20, -3, 0, "below_zero"), row("Item D", 9, None, None, "not_in_item_list"), row("Item E", 8, 0, 0, "zero"), row("Item F", 7, 70, 40, "ok", None)]
        got = node("list", list={"rows": rows, "lowCoverWeeks": 2})
        cells = [[re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td[^>]*>(.*?)</td>", r)] for r in re.findall(r"<tr>(<td.*?)</tr>", got)]
        self.assertEqual([c[0] for c in cells], ["2", "3", "4", "5", "1", "6"], "the place by units sold stays")
        self.assertEqual([c[2:] for c in cells], [["30", "4", "24", "0.6"], ["20", "-3", "0", "0.0"], ["9", "n/a", "0", "n/a"], ["8", "0", "0", "0.0"], ["40", "90", "0", "9.6"], ["7", "70", "n/a", "40.0"]])
        marks = [re.findall(r'data-xsub="Look at">([^<]+)<', r) for r in re.findall(r"<tr>(<td.*?)</tr>", got)]
        self.assertEqual(marks, [["Low"], ["Below zero in AutoCount"], ["Not in the item list"], ["Out of stock"], [], []], "the mark stands under the name")
        self.assertIn("4 of them need a look and are listed first.", got)
        self.assertIn("Top 6 sellers", got)
        self.assertNotIn("<channels", got)
        self.assertNotIn("<b ", got)

    def test_no_sales_is_said(self):
        self.assertIn("No sales in this period", node("list", list={"rows": [], "lowCoverWeeks": 2}))


if __name__ == "__main__":
    unittest.main()
