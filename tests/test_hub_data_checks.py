"""Offline tests for the Hub's marketplace data checks rule (dataChecks in dashboards/hub/hub_metrics.js, #292).

One rule says what "to check" means, so the Sales & margin summary and the Data issues view always agree: a
platform month restated after it was final, held orders, invoices with products but no fees, and vouchers or
fees on no item. A held-orders check whose status the feed could not store (no pending-orders file) is never
clear: it comes back as unconfirmed with the feed's own text and is not counted as to check.

Node runs the real module over tests/fixtures/hub_metrics.fake.fixture (fake data only), with small edits per case.
"""

import copy
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "dashboards" / "hub" / "hub_metrics.js"
FIXTURE = ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture"

DRIVER = r"""
const H = require(process.argv[1]);
let buf = '';
process.stdin.on('data', (d) => { buf += d; });
process.stdin.on('end', () => {
  const input = JSON.parse(buf);
  const feed = H.parseMarginFeed(input.feed);
  const out = input.calls.map((c) => {
    try { return H.dataChecks(feed.months.filter((m) => m.month === c.month)[0], c.platform); }
    catch (e) { return { error: e.code || String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""

NOT_STORED = "Lazada reconciliation status not available; month final by re-save window (5 Jan)"


def feed():
    return copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8"))["main"]["feed"])


def month(f, ym):
    return [m for m in f["months"] if m["month"] == ym][0]


def checks(f, *calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE)], input=json.dumps({"feed": f, "calls": [{"month": m, "platform": p} for m, p in calls]}),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


class DataChecksTests(unittest.TestCase):
    def test_unallocated_only_month_needs_a_check(self):
        # Oct: one Lazada voucher-and-fee line on no item, nothing else. Home counts it, so the Hub does too.
        all_, shopee, lazada = checks(feed(), ("2026-10", "all"), ("2026-10", "Shopee"), ("2026-10", "Lazada"))
        self.assertEqual(all_, {"restated": [], "heldOrders": 0, "noFee": 0, "unallocated": 1, "unconfirmed": [], "costMoved": None, "toCheck": 1, "openOn": "Lazada"})
        self.assertEqual(shopee["toCheck"], 0)
        self.assertEqual(lazada["toCheck"], 1)

    def test_held_orders_and_no_fee_invoices_each_count(self):
        # Nov: one invoice with no fees and one Lazada order held for reconciliation (an older feed: no stored flag).
        (nov,) = checks(feed(), ("2026-11", "all"))
        self.assertEqual(nov, {"restated": [], "heldOrders": 1, "noFee": 1, "unallocated": 0, "unconfirmed": [], "costMoved": None, "toCheck": 2, "openOn": "all"})

    def test_a_cost_that_moved_after_final_is_one_check_on_any_platform(self):
        # #520 row 43: the whole month's cost, every channel, so the platform picked does not hide it.
        f = feed()
        entry = {"checked": True, "documents": 0, "cost": {"documents": 3, "then": 100.10, "now": 98.05, "change": -2.05}}
        month(f, "2026-10")["changed_since_final"] = entry
        for got in checks(f, ("2026-10", "all"), ("2026-10", "Lazada")):
            self.assertEqual((got["costMoved"], got["toCheck"]), ({"documents": 3, "then": 10010, "now": 9805, "change": -205}, 2))
        entry["cost"]["documents"] = 0  # a night when nothing differs
        self.assertIsNone(checks(f, ("2026-10", "all"))[0]["costMoved"])

    def test_a_held_check_with_no_stored_status_is_unconfirmed_not_clear(self):
        f = feed()
        month(f, "2026-10")["held_orders"] = {"Lazada": {"stored": False, "count": None, "orders": [], "text": NOT_STORED}}
        all_, lazada, shopee = checks(f, ("2026-10", "all"), ("2026-10", "Lazada"), ("2026-10", "Shopee"))
        self.assertEqual(all_["unconfirmed"], [{"platform": "Lazada", "text": NOT_STORED}])
        self.assertEqual(all_["heldOrders"], 0)
        self.assertEqual(all_["toCheck"], 1)            # the unallocated line only: an unread status is noted, not counted
        self.assertEqual(lazada["unconfirmed"], [{"platform": "Lazada", "text": NOT_STORED}])
        self.assertEqual(shopee["unconfirmed"], [])

    def test_a_stored_held_check_with_no_orders_is_clear(self):
        f = feed()
        month(f, "2026-10")["held_orders"] = {"Lazada": {"stored": True, "count": 0, "orders": [], "text": "No Lazada orders awaiting reconciliation"}}
        (oct_,) = checks(f, ("2026-10", "Lazada"))
        self.assertEqual((oct_["unconfirmed"], oct_["heldOrders"], oct_["toCheck"]), ([], 0, 1))

    def test_a_restated_month_needs_a_check_on_its_platform_only(self):
        f = feed()
        nov = month(f, "2026-11")
        nov["status"]["Shopee"]["restated"] = [{"detected_at": "2026-11-20T10:00:00+08:00"}]
        nov["issues"]["no_fee_orders"] = []
        nov["held_orders"] = {}
        all_, shopee, lazada = checks(f, ("2026-11", "all"), ("2026-11", "Shopee"), ("2026-11", "Lazada"))
        self.assertEqual((all_["restated"], all_["toCheck"]), (["Shopee"], 1))
        self.assertEqual((shopee["restated"], shopee["toCheck"]), (["Shopee"], 1))
        self.assertEqual((lazada["restated"], lazada["toCheck"]), ([], 0))

    # G2 PR 527 r3 L1: each kind of check counts once, however many rows it has, and only on its own platform.
    def test_held_orders_count_one_check_per_platform_and_every_order(self):
        f = feed()
        nov = month(f, "2026-11")
        nov["issues"]["no_fee_orders"] = []
        nov["held_orders"]["Lazada"]["orders"].append({"mp_order_id": "FAKE-ORDER-0002", "amount": 5.0})
        all_, lazada = checks(f, ("2026-11", "all"), ("2026-11", "Lazada"))
        self.assertEqual((all_["heldOrders"], all_["toCheck"]), (2, 1))
        self.assertEqual((lazada["heldOrders"], lazada["toCheck"]), (2, 1))

    def test_many_invoices_without_fees_are_one_check(self):
        f = feed()
        nov = month(f, "2026-11")
        nov["held_orders"] = {}
        row = nov["issues"]["no_fee_orders"][0]
        nov["issues"]["no_fee_orders"] = [dict(row, doc_no="FAKE-IV-000%d" % i) for i in (1, 2, 3)]
        (all_,) = checks(f, ("2026-11", "all"))
        self.assertEqual((all_["noFee"], all_["toCheck"]), (3, 1))

    def test_many_unallocated_lines_are_one_check(self):
        f = feed()
        oct_ = month(f, "2026-10")
        line = oct_["issues"]["unallocated"][0]
        oct_["issues"]["unallocated"] = [line, dict(line, doc_no="FAKE-CN-0002")]
        (all_,) = checks(f, ("2026-10", "all"))
        self.assertEqual((all_["unallocated"], all_["toCheck"]), (2, 1))

    def test_invoices_without_fees_count_only_on_their_platform(self):
        f = feed()
        nov = month(f, "2026-11")
        nov["held_orders"] = {}                       # Nov now has one Shopee invoice without fees and nothing else
        shopee, lazada = checks(f, ("2026-11", "Shopee"), ("2026-11", "Lazada"))
        self.assertEqual((shopee["noFee"], shopee["toCheck"]), (1, 1))
        self.assertEqual((lazada["noFee"], lazada["toCheck"]), (0, 0))

    def test_every_kind_together_counts_one_per_kind_and_platform(self):
        f = feed()
        nov = month(f, "2026-11")
        row = nov["issues"]["no_fee_orders"][0]
        nov["issues"]["no_fee_orders"] = [dict(row, doc_no="FAKE-IV-0001"), dict(row, doc_no="FAKE-IV-0002"), dict(row, doc_no="FAKE-IV-0003", platform="Lazada")]
        nov["issues"]["unallocated"] = [{"platform": "Lazada", "doc_no": "FAKE-CN-000%d" % i, "discounts": -1.0, "fees": -1.0} for i in (1, 2)]
        nov["held_orders"] = {"Lazada": {"stored": True, "text": "2 orders waiting", "orders": [{"mp_order_id": "FAKE-ORDER-000%d" % i, "amount": 1.0} for i in (1, 2)]}}
        all_, shopee, lazada = checks(f, ("2026-11", "all"), ("2026-11", "Shopee"), ("2026-11", "Lazada"))
        self.assertEqual(all_, {"restated": [], "heldOrders": 2, "noFee": 3, "unallocated": 2, "unconfirmed": [], "costMoved": None, "toCheck": 3, "openOn": "all"})
        self.assertEqual(shopee, {"restated": [], "heldOrders": 0, "noFee": 2, "unallocated": 0, "unconfirmed": [], "costMoved": None, "toCheck": 1, "openOn": "Shopee"})
        self.assertEqual(lazada, {"restated": [], "heldOrders": 2, "noFee": 1, "unallocated": 2, "unconfirmed": [], "costMoved": None, "toCheck": 3, "openOn": "Lazada"})

    # G2 PR 527 r2 L2: the summary's "To check" link opens Data issues on the platform that has the open check.
    def test_open_on_names_the_one_platform_with_an_open_check(self):
        f = feed()
        oct_ = month(f, "2026-10")
        none = copy.deepcopy(f)
        month(none, "2026-10")["issues"]["unallocated"] = []
        unread = copy.deepcopy(none)
        month(unread, "2026-10")["held_orders"] = {"Lazada": {"stored": False, "count": None, "orders": [], "text": NOT_STORED}}
        restated = copy.deepcopy(none)
        month(restated, "2026-10")["status"]["Shopee"]["restated"] = [{"detected_at": "2026-11-20T10:00:00+08:00"}]
        (lazada_only,), (both,), (nothing,), (not_read,), (shopee_restated,) = (
            checks(f, ("2026-10", "all")), checks(f, ("2026-11", "all")), checks(none, ("2026-10", "all")),
            checks(unread, ("2026-10", "all")), checks(restated, ("2026-10", "all")))
        self.assertEqual(oct_["issues"]["unallocated"][0]["platform"], "Lazada")
        self.assertEqual(lazada_only["openOn"], "Lazada")
        self.assertEqual(both["openOn"], "all")               # Shopee invoice without fees + Lazada held orders
        self.assertEqual(nothing["openOn"], "all")
        self.assertEqual(not_read["openOn"], "all")           # an unread status is noted, not a check to open
        self.assertEqual(shopee_restated["openOn"], "Shopee")

    def test_a_month_not_in_the_feed_throws(self):
        (out,) = checks(feed(), ("2030-01", "all"))
        self.assertEqual(out, {"error": "feed_month"})


if __name__ == "__main__":
    unittest.main()
