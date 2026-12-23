"""Offline tests for the Hub's marketplace net sales with Provisional or Confirmed (dashboards/hub/hub_marketplace.js,
#520 row 41).

The file is written by the real command (scripts/marketplace_match.py --month) over the made-up orders of
test_marketplace_sales.py, so a change to the file shows here. Node runs the real module the private page embeds.
Every order number and amount is made up. A missing Node runtime fails the tests.
"""

import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import test_marketplace_sales as made_up  # noqa: E402

MODULE = ROOT / "dashboards" / "hub" / "hub_marketplace.js"
DRIVER = r"""
const M = require(process.argv[1]);
let buf = '';
process.stdin.on('data', (d) => { buf += d; });
process.stdin.on('end', () => {
  const out = JSON.parse(buf).map(([fn, raw, sel]) => {
    try { const data = M.parse(raw); return fn === 'parse' ? data : M[fn](data, sel); }
    catch (e) { return { error: e.code || String(e.stack) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def run(*calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE)], input=json.dumps(calls), capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


class HubMarketplaceTest(made_up.SalesCase):
    CHANGED_ORDER, OPEN_ORDER = "2611FAKE000001", "900000000001"
    NOVEMBER = {"month": "2026-11", "platform": "all"}

    def setUp(self):
        """Shopee is Confirmed and one of its orders came back since; one Lazada order is not paid out."""
        super().setUp()
        self.read_on, self.month_end = "2027-01-31", "30"
        self.invoice("Shopee", "2701FAKENEWEST", "IV-J", "2027-01-05", [("SKU-Z", 1, 1090)])
        self.came_back("2608FAKE000009", "SKU-Z", number="R9", day="2027-01-30")
        self.shopee_sold(self.CHANGED_ORDER, 10900)
        self.lazada_row(self.OPEN_ORDER, price=5450)
        self.payments["Lazada"][-1]["Sitegiant Order Status"] = "Shipped"
        self.invoice("Lazada", self.OPEN_ORDER, "IV-2", "2026-11-10", [("SKU-A", 1, 5450)])
        self.run_sales("one")
        self.came_back(self.CHANGED_ORDER, "SKU-A")
        self.run_sales("two", previous="one")
        self.raw = json.loads((self.out / "marketplace_net_sales.json").read_text(encoding="utf-8"))

    def test_months_show_the_word_and_the_change_on_a_row_of_its_own(self):
        (rows,) = run(("monthRows", self.raw, self.NOVEMBER))
        self.assertEqual([(r["platform"], r["line"], r["cents"], r["status"], r["orders"], r["provisional"]) for r in rows], [
            ("Shopee", "Net sales", 20000, "Confirmed", 11, 0), ("Shopee", "Changed after Confirmed", -10000, "Confirmed", 11, 0),
            ("Lazada", "Net sales", 15000, "Provisional", 11, 1)])
        self.assertEqual(rows[0]["label"], "Nov 2026")
        self.assertEqual([r["changed"] for r in rows], [False, True, False])

    def test_the_rows_are_the_tools_own_tables(self):
        """The Hub and the finance files must never say two things."""
        months, days, orders = run(("monthRows", self.raw, {}), ("dayRows", self.raw, self.NOVEMBER), ("orderRows", self.raw, self.NOVEMBER))
        def shown(rows, *keys):
            return sorted((*(r[k] for k in keys), r["line"], f"{r['cents'] / 100:.2f}", r["status"]) for r in rows)
        def table(name, *keys):
            return sorted((*(r[k] for k in keys), r["Line"], r["Amount ex GST"], r["Status"]) for r in self.table(name, None))
        self.assertEqual(shown(months, "month", "platform"), table("net_sales.csv", "Month", "Channel"))
        self.assertEqual(shown(days, "day", "platform"), table("net_sales_by_day.csv", "Day", "Channel"))
        self.assertEqual({r["number"] for r in orders}, set(self.table("sitegiant_orders.csv")))

    def test_orders_that_need_a_look_come_first_with_the_reason(self):
        orders, found, one_day = run(("orderRows", self.raw, self.NOVEMBER), ("orderRows", self.raw, {**self.NOVEMBER, "query": " 2611fake "}),
                                     ("dayRows", self.raw, {"month": "2026-11", "platform": "Lazada"}))
        self.assertEqual([(r["number"], r["line"], r["status"], r["why"]) for r in orders[:3]], [
            (self.CHANGED_ORDER, "Net sales", "Confirmed", ""), (self.CHANGED_ORDER, "Changed after Confirmed", "Confirmed", ""),
            (self.OPEN_ORDER, "Net sales", "Provisional", "not paid out yet")])
        self.assertEqual({r["number"] for r in found}, {self.CHANGED_ORDER})
        self.assertEqual([r["day"] for r in one_day if r["status"] == "Provisional"], ["2026-11-10"])

    def test_reasons_count_the_return_time_once_whatever_its_date(self):
        lazada = next(m for m in self.raw["months"] if m["platform"] == "Lazada")
        for order, why in zip(lazada["orders"], ("a return is still usual until 2027-01-02", "a return is still usual until 2027-01-05; not paid out yet")):
            order[3], order[5] = "Provisional", why
        lazada["provisional"] = sum(o[3] == "Provisional" for o in lazada["orders"])
        (reasons,) = run(("reasons", self.raw, self.NOVEMBER))
        self.assertEqual({r["why"]: r["orders"] for r in reasons}, {"a return is still usual": 2, "not paid out yet": 2 if lazada["provisional"] == 3 else 1})

    def test_ask_claude_gets_no_order_number(self):
        (snapshot,) = run(("snapshot", self.raw, self.NOVEMBER))
        text = json.dumps(snapshot)
        for number in (self.CHANGED_ORDER, self.OPEN_ORDER, "FAKES11"):
            self.assertNotIn(number, text)
        self.assertEqual(snapshot["months"][1]["net_sales_sgd"], -100)
        self.assertIn("more than 35 days have passed", snapshot["rule"])
        self.assertEqual(snapshot["waiting_for"], [{"why": "not paid out yet", "orders": 1}])

    def test_a_file_that_does_not_add_up_is_refused(self):
        def broken(change):
            raw = copy.deepcopy(self.raw)
            change(raw, next(m for m in raw["months"] if m["platform"] == "Shopee"))
            return "parse", raw, None

        def cents(_raw, m): m["days"][0][1] += 100
        def change_before(_raw, m): m["figure"] = [10000, "Provisional", 10000]
        def count(_raw, m): m["orders_count"] += 1
        def open_count(_raw, m): m["provisional"] += 1
        def word(_raw, m): m["orders"][0][3] = "Final"
        def part_cent(_raw, m): m["orders"][0][2] = 1.5
        def twice(raw, m): raw["months"].append(m)
        def other_month(_raw, m): m["days"][0][0] = "2026-10-01"
        def another(raw, _m): raw["schema"] = "xb.other"
        cases = (cents, change_before, count, open_count, word, part_cent, twice, other_month, another)
        for case, got in zip(cases, run(*map(broken, cases))):
            self.assertEqual(got, {"error": "marketplace_unreadable"}, case.__name__)
        (newer,) = run(("parse", {**self.raw, "version": 2}, None))
        self.assertEqual(newer, {"error": "marketplace_version"})


if __name__ == "__main__":
    unittest.main()
