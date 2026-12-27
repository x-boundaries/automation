"""Offline tests for small faults in the Hub's figures and labels (#292 row 143): chart labels, free gifts in pieces, orders
that only had a return, packaging words that are no sizes, and brands that the old AutoCount book spelt two ways.

Node runs the real modules over made-up files; no network. A missing Node fails the tests.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from tests.test_hub_figures import LAZ, SHOP, Files, run  # noqa: E402

DRIVER = r"""
const D = process.argv[1], H = require(D + '/hub/hub_metrics.js'), T = require(D + '/sales_margin_desk/top_sellers.js'), B = require(D + '/sales_margin_desk/buying_tools.js');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const j = JSON.parse(s);
  process.stdout.write(JSON.stringify({ dollars: () => j.cents.map(H.wholeDollars), gifts: () => H.giftPieces(j.month),
    sizes: () => { const a = T.parseStockIndex(j.index, null).byCode, b = B.parseItemIndex(j.index).byCode; return Object.keys(a).map((c) => [a[c].size, b[c].size]); },
    brands: () => H.ac1History(H.parseAc1Money(j.money), { view: 'brands', year: j.year }) }[j.fn]()));
});
"""


def node(fn, **job):
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps(dict(job, fn=fn)), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class ChartLabels(unittest.TestCase):
    def test_a_label_rounds_to_the_dollar_instead_of_cutting_the_cents(self):
        self.assertEqual(node("dollars", cents=[109999, 109949, 109950, 0, -150, -149, 123456789]), ["S$1,100", "S$1,099", "S$1,100", "S$0", "-S$2", "-S$1", "S$1,234,568"])


class FreeGifts(unittest.TestCase):
    def test_gifts_are_counted_in_pieces(self):
        def doc(no, *products):
            return {"doc_no": no, "products": [list(p) + [0, 0, 0] for p in products]}

        def gift(no, code):
            return {"platform": SHOP, "doc_no": no, "item_code": code, "description": "Made-up " + code, "cost": 1.0}

        month = {"orders": [{"documents": [doc("IV-1", ["PIN", "Pin", 40, 0, 20.0], ["CAP", "Cap", 1, 30.0, 9.0])]},
                            {"documents": [doc("IV-2", ["PIN", "Pin", 2, 0, 1.0], ["PIN", "Pin", 3, 0, 1.5], ["PIN", "Pin", 7, 50.0, 3.5], ["BAG", "Bag", 1, 0, 2.0])]}],
                 "issues": {"giveaways": [gift("IV-1", "PIN"), gift("IV-2", "PIN"), gift("IV-2", "PIN"), gift("IV-2", "BAG"), gift("IV-9", "PIN")]}}
        got = node("gifts", month=month)
        self.assertEqual([r["pieces"] for r in got["rows"]], [40, 2, 3, 1, None], "a line sold at a price is no gift, and a document that is not here has no count")
        self.assertEqual((got["pieces"], got["orders"], got["unknown"]), (46, 3, 1))
        self.assertEqual(got["rows"][0]["cost"], 1.0, "the row keeps what the feed says")


class OrdersThatOnlyHadAReturn(unittest.TestCase):
    """An order counts in the month its goods were sold; its credit note in a later month is no second order."""

    def orders(self, fx, month, net=None):
        got, tiles = fx.get({"fn": "raw", "month": month}, {"fn": "tiles", "sel": {"month": month, "channels": ["esales"]}}, net=net)
        self.assertEqual(next(t for t in tiles["tiles"] if t["key"] == "orders")["count"], got["whole"]["orders"])
        return [got["platforms"][p]["orders"] for p in (SHOP, LAZ)] + [got["whole"]["orders"]]

    def setUp(self):
        self.fx = Files()

    def test_with_sitegiants_figures(self):
        before = self.orders(self.fx, "2026-11")
        self.fx.invoice(LAZ, "SOLD-IN-OCTOBER", "CN-LATE", "2026-11-04", [["CAP-ONE", "Made-up Cap", -1, -30.0, -10.0, 3.0, 4.5, 0]], "CN")
        self.assertEqual(self.orders(self.fx, "2026-11"), before)
        self.fx.invoice(LAZ, "SOLD-AND-BACK", "IV-BOTH", "2026-11-04", [["CAP-ONE", "Made-up Cap", 2, 60.0, 20.0, -6.0, -9.0, 0]])
        self.fx.invoice(LAZ, "SOLD-AND-BACK", "CN-BOTH", "2026-11-05", [["CAP-ONE", "Made-up Cap", -2, -60.0, -20.0, 6.0, 9.0, 0]], "CN")
        self.assertEqual(self.orders(self.fx, "2026-11"), [before[0], before[1] + 1, before[2] + 1], "sold and given back in one month is an order")


    def test_without_sitegiants_figures(self):
        """The nightly job counts an order in every month that it has a document in."""
        from tests.test_hub_finished import all_lines, built
        feed, days = built([r for r in all_lines() if r["doc_date"] <= "2026-10-12"], "2026-10-12T02:40:00")
        cut = {"fn": "raw", "month": "2026-10"}, {"fn": "feed", "month": "2026-10"}, {"fn": "state"}
        plain = run(days, feed, "missing", *cut, real=True)
        month = next(m for m in feed["months"] if m["month"] == "2026-10")
        sold = next(i["item_code"] for i in month["items"] if i["platform"] == SHOP)
        back = {"channel": "marketplace", "order_id": "ZZ-LATE", "mp_order_id": "ZZ-LATE", "platform": SHOP, "documents": [
            {"doc_no": "CN-ZZ", "doc_type": "CN", "date": "2026-10-05", "products": [[sold, "Made-up", -1, 0, 0, 0, 0, 0]], "discounts": [], "fees": [], "note": None}]}
        month["orders"].append(back)
        month["platforms"][SHOP]["orders"] += 1
        month["whole"]["orders"] += 1
        raw, parsed, state = run(days, feed, "missing", *cut, real=True)
        orders = lambda m: [m["platforms"][p]["orders"] for p in (SHOP, LAZ)] + [m["whole"]["orders"]]  # noqa: E731
        self.assertEqual((orders(raw), parsed["whole"]["orders"]), (orders(plain[0]), plain[1]["whole"]["orders"]), "Home, Trend and the report count the same orders")
        self.assertTrue(state["untouched"], "Data issues and Order lookup keep the files as read")


class PackagingWords(unittest.TestCase):
    def test_a_packaging_word_is_no_size(self):
        fields = ["code", "description", "group", "brand", "category", "size", "size_raw", "colour", "style_code", "style_name"]
        words = [("", "PKG"), ("", " box "), ("", "Peg"), ("", "DEFAULT"), ("", "32B"), ("M", "m"), ("BOX", "BOX"), ("", "")]
        index = {"schema": "xb.ac2.stock_item_index", "schema_version": 1, "as_of_local": "2026-11-11T03:00:00", "item_fields": fields, "stock_fields": ["item", "location", "qty"], "locations": [], "stock": [],
                 "items": [["ZZ-%d" % i, "Made-up", "FAKE", "ZZ", "CAPS", size, raw, "", "", ""] for i, (size, raw) in enumerate(words)]}
        self.assertEqual(node("sizes", index=index), [["", ""], ["", ""], ["", ""], ["DEFAULT", "DEFAULT"], ["32B", "32B"], ["M", "M"], ["BOX", "BOX"], ["", ""]],
                         "a size that the item list did read stays, and so do its other words")


if __name__ == "__main__":
    unittest.main()
