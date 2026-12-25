"""Offline tests for the Hub's order lookup over every month (dashboards/hub/hub_orders.js, #292 row 131). Made-up orders only."""

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRIVER = r"""
const O = require(process.argv[1]); let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const j = JSON.parse(s); process.stdout.write(JSON.stringify({ span: O.span(j.feed), hits: j.asks.map((a) => O.find(j.feed, a[0], a[1]).map((h) => [h.month, h.label, h.order.order_id])) }));
});
"""


def order(oid, mp, platform, *docs):
    return {"order_id": oid, "mp_order_id": mp, "platform": platform, "documents": [{"doc_no": d, "doc_type": "IV", "date": "2026-10-01", "products": [], "discounts": [], "fees": []} for d in docs]}


FEED = {"months": [
    {"month": "2026-10", "label": "Oct 2026", "orders": [order("5001", "FAKE-A1", "Shopee", "IV-2610-0001"), order("5002", "FAKE-B2", "Lazada", "IV-2610-0002")]},
    {"month": "2026-11", "label": "Nov 2026", "orders": [order("5001", "FAKE-A1", "Shopee", "CN-2611-0009"), order("6001", None, "Lazada", "IV-2611-0001"), order("7750020", "FAKE-C3", "Shopee", "IV-2611-0002")]},
    {"month": "2026-12", "label": "Dec 2026"},
]}


def ask(*asks):
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards" / "hub" / "hub_orders.js")], input=json.dumps({"feed": FEED, "asks": asks}), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class FindOrder(unittest.TestCase):
    def test_an_order_is_found_whatever_month_it_is_in(self):
        self.assertEqual(ask(["FAKE-B2", "all"])["hits"], [[["2026-10", "Oct 2026", "5002"]]])

    def test_an_order_with_documents_in_two_months_shows_both_newest_first(self):
        self.assertEqual(ask(["fake-a1", "all"])["hits"], [[["2026-11", "Nov 2026", "5001"], ["2026-10", "Oct 2026", "5001"]]])

    def test_a_document_number_finds_the_month_it_is_in(self):
        self.assertEqual(ask([" iv-2610-0001 ", "all"])["hits"], [[["2026-10", "Oct 2026", "5001"]]])

    def test_the_order_typed_in_full_comes_before_newer_ones_that_only_hold_its_number(self):
        self.assertEqual(ask(["5002", "all"])["hits"], [[["2026-10", "Oct 2026", "5002"], ["2026-11", "Nov 2026", "7750020"]]])

    def test_the_platform_still_narrows_the_search(self):
        self.assertEqual(ask(["00", "Lazada"], ["5001", "Lazada"])["hits"], [[["2026-11", "Nov 2026", "6001"], ["2026-10", "Oct 2026", "5002"]], []])

    def test_nothing_typed_and_nothing_found_show_no_order(self):
        self.assertEqual(ask(["  ", "all"], ["null", "all"], ["9999", "all"])["hits"], [[], [], []])

    def test_the_page_can_name_the_months_searched(self):
        self.assertEqual(ask()["span"], "Oct 2026 to Dec 2026")


if __name__ == "__main__":
    unittest.main()
