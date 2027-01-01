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
from datetime import date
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
        for platform, order in (("Shopee", "2608FAKE000009"), ("Lazada", "800000000009")):  # the return list reaches that day
            self.came_back(order, "SKU-Z", number="R9", platform=platform, day="2027-01-30")
        self.shopee_sold(self.CHANGED_ORDER, 10900)
        self.lazada_row(self.OPEN_ORDER, price=5450)
        self.payments["Lazada"][-1]["Sitegiant Order Status"] = "Shipped"
        self.invoice("Lazada", self.OPEN_ORDER, "IV-2", "2026-11-10", [("SKU-A", 1, 5450)])
        self.run_sales("one")
        self.came_back(self.CHANGED_ORDER, "SKU-A")
        self.run_sales("two", previous="one")
        self.raw = self.written()

    def written(self):
        return json.loads((self.out / "marketplace_net_sales.json").read_text(encoding="utf-8"))

    def month(self, platform):
        """The Hub's month from the file the tool just wrote, with its orders by number."""
        (data,) = run(("parse", self.written(), None))
        self.assertNotIn("error", data)
        month = next(m for m in data["months"] if (m["month"], m["platform"]) == ("2026-11", platform))
        return month, {o["number"]: o for o in month["orders"]}

    def test_an_order_that_only_autocount_has_is_read(self):
        """An invoice with its credit note, and an invoice that SiteGiant's report lacks (the run fails, the files are written)."""
        self.invoice("Shopee", "2611FAKE000008", "IV-8", "2026-11-12", [("SKU-A", 1, 5450)])
        self.invoice("Shopee", "2611FAKE000008", "CN-8", "2026-11-13", [("SKU-A", 1, 5450)], doc_type="CN")
        self.invoice("Lazada", "900000000009", "IV-9", "2026-11-12", [("SKU-A", 1, 5450)])
        self.run_sales("three", expect=1)
        for platform, number, status, why in (("Shopee", "2611FAKE000008", "Confirmed", ""), ("Lazada", "900000000009", "Provisional", "not in SiteGiant's report")):
            month, orders = self.month(platform)
            self.assertEqual((orders[number]["figure"], orders[number]["why"]), ({"cents": 0, "status": status, "changed": 0}, why))
            self.assertEqual((len(orders), month["open"]), (12, 0 if platform == "Shopee" else 2))

    def test_a_confirmed_order_that_is_gone_is_read_and_shows_the_change(self):
        for order in (self.CHANGED_ORDER, "FAKES1104"):
            self.payments["Shopee"] = [r for r in self.payments["Shopee"] if r["Shopee Order No"] != order]
            self.sales = [r for r in self.sales if r[4] != order]
        self.shopee_sold("2611FAKE000006", 1090, "2026-11-04")  # another order on that day
        self.run_sales("three", previous="two", fill=False)
        month, orders = self.month("Shopee")
        self.assertEqual(month["figure"], {"cents": 20000, "status": "Confirmed", "changed": -10000})
        self.assertEqual({n: orders[n]["figure"]["changed"] for n in (self.CHANGED_ORDER, "FAKES1104", "2611FAKE000006")},
                         {self.CHANGED_ORDER: -10000, "FAKES1104": -1000, "2611FAKE000006": 1000})

    def test_a_confirmed_order_that_is_open_again_is_counted(self):
        self.lazada_row("900000000003", price=5450)
        self.invoice("Lazada", "900000000003", "IV-3", "2026-11-10", [("SKU-A", 1, 5450)])
        self.run_sales("three")
        self.came_back("900000000003", "SKU-A", platform="Lazada", status="BUYER_RETURN_ITEM")
        self.run_sales("four", previous="three")
        month, _ = self.month("Lazada")
        reasons, snapshot = (run((fn, self.written(), {"month": "2026-11", "platform": "Lazada"}))[0] for fn in ("reasons", "snapshot"))
        self.assertEqual((month["figure"]["status"], month["open"], snapshot["months"][0]["orders_still_open"]), ("Provisional", 2, 2))
        self.assertEqual({r["why"]: r["orders"] for r in reasons}, {"not paid out yet": 1, "return not decided yet: still in net sales": 1})

    def test_a_month_that_only_waits_for_a_new_export_says_so(self):
        """Every order of Lazada is settled, one after the month could be Confirmed, and the run got the payment reports of an earlier one."""
        open_row = next(r for r in self.payments["Lazada"] if r["Lazada Order No"] == "#" + self.OPEN_ORDER)
        open_row["Sitegiant Order Status"] = "Completed"
        self.export_number += 1
        self.came_back(self.everyday_order("Lazada", date(2026, 11, 10)), "SKU-F", platform="Lazada", status="BUYER_RETURN_ITEM", day="2027-01-29")
        self.run_sales("three", previous="two")
        self.returns[-1]["Return Order Status"] = "REFUND_REJECT"
        self.extra = self.keep_payment_reports()
        self.run_sales("four", previous="three")
        month, _ = self.month("Lazada")
        self.assertEqual((month["figure"]["status"], month["open"]), ("Provisional", 0))
        rows, snapshot = (run((fn, self.written(), self.NOVEMBER))[0] for fn in ("monthRows", "snapshot"))
        self.assertEqual({r["platform"]: r["waitsFor"] for r in rows}, {"Shopee": "", "Lazada": "a new export of SiteGiant's payment report"})
        self.assertEqual([m.get("month_waits_for") for m in snapshot["months"]], [None, None, "a new export of SiteGiant's payment report"])

    def test_months_show_the_word_and_the_change_on_a_row_of_its_own(self):
        (rows,) = run(("monthRows", self.raw, self.NOVEMBER))
        self.assertEqual([(r["platform"], r["line"], r["cents"], r["status"], r["orders"], r["open"]) for r in rows], [
            ("Shopee", "Net sales", 20000, "Confirmed", 11, 0), ("Shopee", "Changed after Confirmed", -10000, "Confirmed", 11, 0),
            ("Lazada", "Net sales", 15000, "Provisional", 11, 1)])
        self.assertEqual(rows[0]["label"], "Nov 2026")
        self.assertEqual([r["changed"] for r in rows], [False, True, False])

    def test_the_rows_are_the_tools_own_tables(self):
        """The Hub and the finance files must never say two things."""
        (months,) = run(("monthRows", self.raw, {}))
        def shown(rows, *keys):
            return sorted((*(r[k] for k in keys), r["line"], f"{r['cents'] / 100:.2f}", r["status"]) for r in rows)
        def table(name, *keys):
            return sorted((*(r[k] for k in keys), r["Line"], r["Amount ex GST"], r["Status"]) for r in self.table(name, None))
        self.assertEqual(shown(months, "month", "platform"), table("net_sales.csv", "Month", "Channel"))

    def test_reasons_count_the_return_time_once_whatever_its_date(self):
        lazada = next(m for m in self.raw["months"] if m["platform"] == "Lazada")
        for order, why in zip(lazada["orders"], ("a return is still usual until 2027-01-02", "a return is still usual until 2027-01-05; not paid out yet")):
            order[3], order[5] = "Provisional", why
        lazada["open"] = sum(bool(o[5]) for o in lazada["orders"])
        (reasons,) = run(("reasons", self.raw, self.NOVEMBER))
        self.assertEqual({r["why"]: r["orders"] for r in reasons}, {"a return is still usual": 2, "not paid out yet": 2 if lazada["open"] == 3 else 1})

    def test_ask_claude_gets_no_order_number(self):
        (snapshot,) = run(("snapshot", self.raw, self.NOVEMBER))
        text = json.dumps(snapshot)
        for number in (self.CHANGED_ORDER, self.OPEN_ORDER, "FAKES11"):
            self.assertNotIn(number, text)
        self.assertEqual(snapshot["months"][1]["net_sales_sgd"], -100)
        self.assertIn("more than 35 days have passed", snapshot["rule"])
        self.assertIn("the report never got its amounts, AutoCount's net sale is used once the return time is over", snapshot["rule"])
        self.assertEqual(snapshot["waiting_for"], [{"why": "not paid out yet", "orders": 1}])

    def test_a_file_that_does_not_add_up_is_refused(self):
        def broken(change):
            raw = copy.deepcopy(self.raw)
            change(raw, next(m for m in raw["months"] if m["platform"] == "Shopee"))
            return "parse", raw, None

        def cents(_raw, m): m["days"][0][1] += 100
        def change_before(_raw, m): m["figure"] = [10000, "Provisional", 10000]
        def count(_raw, m): m["orders_count"] += 1
        def open_count(_raw, m): m["open"] += 1
        def no_reason_given(_raw, m): m["orders"][1][3] = "Provisional"
        def word(_raw, m): m["orders"][0][3] = "Final"
        def part_cent(_raw, m): m["orders"][0][2] = 1.5
        def twice(raw, m): raw["months"].append(m)
        def other_month(_raw, m): m["days"][0][0] = "2026-10-01"
        def another(raw, _m): raw["schema"] = "xb.other"
        def waits_and_confirmed(_raw, m): m["waits_for"] = "a new export"
        def waits_for_nothing(_raw, m): m.update(nothing_open, waits_for="")
        def waits_for_a_number(_raw, m): m.update(nothing_open, waits_for=1)
        def waits_with_an_open_order(raw, _m): raw["months"][-1]["waits_for"] = "a new export"
        november = next(m for m in self.raw["months"] if m["platform"] == "Shopee")
        self.assertEqual(november["open"], 0)
        nothing_open = {"figure": [november["figure"][0] + november["figure"][2], "Provisional", 0]}
        good = run(broken(lambda _raw, m: m.update(nothing_open, waits_for="a new export")))  # so only the empty text is wrong below
        self.assertNotIn("error", good[0])
        cases = (cents, change_before, count, open_count, no_reason_given, word, part_cent, twice, other_month, another,
                 waits_and_confirmed, waits_for_nothing, waits_for_a_number, waits_with_an_open_order)
        for case, got in zip(cases, run(*map(broken, cases))):
            self.assertEqual(got, {"error": "marketplace_unreadable"}, case.__name__)
        (newer,) = run(("parse", {**self.raw, "version": 2}, None))
        self.assertEqual(newer, {"error": "marketplace_version"})


if __name__ == "__main__":
    unittest.main()
