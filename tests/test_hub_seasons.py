"""Offline tests for the season choices of the XB Performance Hub's Sales & margin date range (#292).

The logic lives in dashboards/hub/hub_metrics.js (seasonOf, seasonList); the private Hub page embeds that file
unchanged. Season rule (owner, 18 Dec 2026, INT-AUT292-002): FW = Aug to Jan, SS = Feb to Jul, each named by
the year it starts (26FW = Aug 2026 to Jan 2027). The list comes from the item days file the page has read, so a
season appears once its first sales arrive, and a season still running is "to date".

Node runs the real module over small hand-made item days files (fake codes and figures only). No Google Drive,
Claude, AutoCount or network access. A missing Node runtime fails the tests.
"""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "dashboards" / "hub" / "hub_metrics.js"

DRIVER = r"""
const H = require(process.argv[1]);
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', () => {
  const job = JSON.parse(input);
  const out = job.calls.map((c) => {
    try {
      if (c.fn === 'of') return H.seasonOf(c.month);
      if (c.fn === 'list') return H.seasonList(H.parseItemDays(c.itemDays));
      return { error: 'unknown call' };
    } catch (e) { return { error: e.code || String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def node_calls(calls):
    node = shutil.which("node")
    if not node:
        raise AssertionError("Node is needed to run dashboards/hub/hub_metrics.js")
    p = subprocess.run([node, "-e", DRIVER, str(MODULE)], input=json.dumps({"calls": calls}), capture_output=True,
                       text=True, encoding="utf-8", timeout=60)
    if p.returncode != 0:
        raise AssertionError(p.stderr[-800:])
    return json.loads(p.stdout)


def day_index(data_from, iso):
    from datetime import date
    return (date.fromisoformat(iso) - date.fromisoformat(data_from)).days


def item_days(data_from, data_to, sale_days, unallocated_months=()):
    """A minimal xb.ac2.sales_item_days v1 file: one fake item, one sale of S$10.00 on each day in sale_days."""
    return {
        "schema": "xb.ac2.sales_item_days", "version": 1, "data_from": data_from, "data_to": data_to,
        "as_of_local": data_to + "T03:00:00",
        "row_fields": ["day", "channel", "item", "units", "net_sale", "cost", "fees"],
        "item_fields": ["code"], "unallocated_fields": ["month", "channel", "discounts", "fees"],
        "channels": [{"name": "marketplace"}, {"name": "shopify"}, {"name": "mg_pos"}, {"name": "jbm_pos"}, {"name": "other"}],
        "items": [["ZZ-FAKE-1"]],
        "rows": [[day_index(data_from, d), 1, 0, 1, 1000, 400, 0] for d in sale_days],
        "unallocated": [[m, 0, -100, 0] for m in unallocated_months],
    }


class SeasonOfTests(unittest.TestCase):
    """The season rule by month: the boundaries the owner named."""

    def test_months_map_to_their_season(self):
        months = ["2026-01", "2026-02", "2026-07", "2026-08", "2026-12", "2027-01", "2027-02"]
        got = node_calls([{"fn": "of", "month": m} for m in months])
        self.assertEqual([g["key"] for g in got], ["25FW", "26SS", "26SS", "26FW", "26FW", "26FW", "27SS"])
        # Jan stays in the FW that started the August before; Feb starts SS.
        self.assertEqual(got[0], {"key": "25FW", "half": "FW", "startYear": 2025, "firstMonth": "2025-08", "lastMonth": "2026-01"})
        self.assertEqual(got[1], {"key": "26SS", "half": "SS", "startYear": 2026, "firstMonth": "2026-02", "lastMonth": "2026-07"})
        self.assertEqual(got[5]["firstMonth"], "2026-08")
        self.assertEqual(got[5]["lastMonth"], "2027-01")

    def test_a_bad_month_is_refused(self):
        got = node_calls([{"fn": "of", "month": m} for m in ["2026-13", "2026-1", "", None]])
        self.assertEqual([g.get("error") for g in got], ["month"] * 4)


class SeasonListTests(unittest.TestCase):
    """The list of seasons the page offers, from the item days file it has read."""

    def list_for(self, *args, **kw):
        return node_calls([{"fn": "list", "itemDays": item_days(*args, **kw)}])[0]

    def test_seasons_come_from_the_data_newest_first(self):
        # AC2 from 1 Aug 2026, read on 18 Dec 2026: only 26FW, still running.
        got = self.list_for("2026-08-01", "2026-12-18", ["2026-08-03", "2026-09-09", "2026-10-10", "2026-11-11", "2026-12-18"])
        self.assertEqual([s["key"] for s in got], ["26FW"])
        s = got[0]
        self.assertEqual((s["from"], s["to"]), ("2026-08-01", "2026-12-18"))
        self.assertTrue(s["toDate"])
        self.assertFalse(s["startsLate"])
        self.assertEqual(s["short"], "26FW to date")
        self.assertEqual(s["label"], "26FW to date (Aug 2026 to 18 Dec 2026)")
        self.assertEqual(s["emptyMonths"], [])

    def test_jan_stays_in_fw_and_feb_starts_ss(self):
        # Data to 31 Jan 2027: 26FW is whole, no 27SS yet.
        got = self.list_for("2026-08-01", "2027-01-31", ["2026-08-03", "2027-01-31"])
        self.assertEqual([s["key"] for s in got], ["26FW"])
        self.assertFalse(got[0]["toDate"])
        self.assertEqual(got[0]["short"], "26FW")
        self.assertEqual(got[0]["label"], "26FW (Aug 2026 to Jan 2027)")
        self.assertEqual((got[0]["from"], got[0]["to"]), ("2026-08-01", "2027-01-31"))
        # The first sale on 1 Feb 2027 adds 27SS by itself, to date.
        got = self.list_for("2026-08-01", "2027-02-01", ["2026-08-03", "2027-01-31", "2027-02-01"])
        self.assertEqual([s["key"] for s in got], ["27SS", "26FW"])
        self.assertEqual((got[0]["from"], got[0]["to"], got[0]["toDate"]), ("2027-02-01", "2027-02-01", True))
        self.assertEqual(got[0]["label"], "27SS to date (Feb 2027 to 1 Feb 2027)")
        self.assertFalse(got[1]["toDate"])

    def test_a_season_with_no_sales_yet_is_not_listed(self):
        # The file reaches 1 Feb 2027 but nothing has sold in February yet: no 27SS button.
        got = self.list_for("2026-08-01", "2027-02-01", ["2026-08-03", "2027-01-31"])
        self.assertEqual([s["key"] for s in got], ["26FW"])

    def test_a_partial_season_at_the_start_of_the_data(self):
        # Data from 1 Oct 2026: 26FW starts late and says so; it is still running on 20 Nov.
        got = self.list_for("2026-10-01", "2026-11-20", ["2026-10-01", "2026-11-20"])
        s = got[0]
        self.assertEqual((s["key"], s["from"], s["to"]), ("26FW", "2026-10-01", "2026-11-20"))
        self.assertTrue(s["startsLate"])
        self.assertTrue(s["toDate"])
        self.assertEqual(s["label"], "26FW to date (1 Oct 2026 to 20 Nov 2026)")
        # A whole earlier season that starts late: 26SS from 1 Jun 2026.
        got = self.list_for("2026-06-01", "2026-08-02", ["2026-06-02", "2026-08-01"])
        self.assertEqual([s["key"] for s in got], ["26FW", "26SS"])
        ss = got[1]
        self.assertEqual((ss["from"], ss["to"], ss["toDate"], ss["startsLate"]), ("2026-06-01", "2026-07-31", False, True))
        self.assertEqual(ss["label"], "26SS (1 Jun 2026 to Jul 2026)")

    def test_an_empty_month_keeps_the_season_whole_and_is_named(self):
        # Nothing sold in September or November: 26FW still covers Aug to Jan, and names the empty months.
        got = self.list_for("2026-08-01", "2027-01-31", ["2026-08-03", "2026-10-05", "2026-12-24", "2027-01-02"])
        self.assertEqual(len(got), 1)
        s = got[0]
        self.assertEqual((s["from"], s["to"]), ("2026-08-01", "2027-01-31"))
        self.assertEqual(s["emptyMonths"], ["2026-09", "2026-11"])

    def test_vouchers_on_no_item_count_as_data_for_their_month(self):
        # Only a voucher on no item in February: the month holds data, so 27SS is listed.
        got = self.list_for("2026-08-01", "2027-02-10", ["2026-08-03"], unallocated_months=["2027-02"])
        self.assertEqual([s["key"] for s in got], ["27SS", "26FW"])
        self.assertEqual(got[1]["emptyMonths"], ["2026-09", "2026-10", "2026-11", "2026-12", "2027-01"])

    def test_several_years_in_order(self):
        got = self.list_for("2025-03-01", "2026-09-30", ["2025-03-01", "2025-09-01", "2026-03-01", "2026-09-30"])
        self.assertEqual([s["key"] for s in got], ["26FW", "26SS", "25FW", "25SS"])
        self.assertEqual([s["toDate"] for s in got], [True, False, False, False])


if __name__ == "__main__":
    unittest.main()
