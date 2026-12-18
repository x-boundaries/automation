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
        self.assertEqual(all_, {"restated": [], "heldOrders": 0, "noFee": 0, "unallocated": 1, "unconfirmed": [], "toCheck": 1})
        self.assertEqual(shopee["toCheck"], 0)
        self.assertEqual(lazada["toCheck"], 1)

    def test_held_orders_and_no_fee_invoices_each_count(self):
        # Nov: one invoice with no fees and one Lazada order held for reconciliation (an older feed: no stored flag).
        (nov,) = checks(feed(), ("2026-11", "all"))
        self.assertEqual(nov, {"restated": [], "heldOrders": 1, "noFee": 1, "unallocated": 0, "unconfirmed": [], "toCheck": 2})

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

    def test_a_month_not_in_the_feed_throws(self):
        (out,) = checks(feed(), ("2030-01", "all"))
        self.assertEqual(out, {"error": "feed_month"})


if __name__ == "__main__":
    unittest.main()
