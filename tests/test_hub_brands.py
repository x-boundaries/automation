"""Offline tests for the Hub's Items and brands view (dashboards/hub/hub_brands.js, #292 rows 85 and 86).

Node runs the real module over made-up data only: the hand-made fixture of test_hub_metrics (expected figures are hand
sums), and the real sales builder's files over fake sales lines, where the marketplace part (from the margin feed) is
checked against the per-item sales file, a second way to the same figure. No network. A missing Node fails the tests.
"""

import gzip
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
HUB = ROOT / "dashboards" / "hub"
DRIVER = r"""
const [,, ...m] = process.argv; const HM = require(process.argv[1]), B = require(process.argv[2]), N = require(process.argv[2].replace('hub_brands', 'hub_notes'));
const ui = { esc: (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])), tbar: (t, r) => '<h3>' + t + '</h3>' + r, moreBtn: (k) => '<button data-more="' + k + '">',
  moreCls: () => '', allBtn: () => '<button data-showall>', cls: (v) => (v < 0 ? ' neg' : ''), arrow: (c) => (c == null ? 'no %' : (c * 100).toFixed(1) + '%'), howBox: (l) => N.box([].concat(l)), seg: () => '<seg>' };
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), model = HM.parseItemDays(job.days), cat = {};
  job.days.items.forEach((r) => { cat[r[0].toUpperCase()] = { description: r[1], brand: r[3] }; });
  process.stdout.write(JSON.stringify(job.calls.map((c) => {
    try {
      if (c.fn === 'channels') return B.channels(model, job.feed.platforms);
      if (c.fn === 'tiles') return HM.homeTiles(model, HM.parseMarginFeed(job.feed), { month: c.month, channels: c.channels || [] }).tiles[0];
      const v = B.view({ model, catalogue: cat, raw: job.feed, month: c.month, channel: c.channel, compare: c.compare !== false });
      if (c.fn === 'html') return B.html(v, c.sel || {}, ui);
      if (c.fn === 'items') return B.itemRows(v, c.sel);
      if (c.fn === 'snapshot') return B.snapshot(v, B.itemRows(v, {}), c.cap || 50);
      return Object.assign({ notes: B.notes(v), names: B.brandNames(v) }, v);
    } catch (e) { return { error: e.code || String(e) }; }
  })));
});
"""


def run(days, feed, calls):
    p = subprocess.run(["node", "-e", DRIVER, str(HUB / "hub_metrics.js"), str(HUB / "hub_brands.js")], input=json.dumps({"days": days, "feed": feed, "calls": calls}),
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class HandSums(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = json.loads((ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture").read_text(encoding="utf-8"))["main"]

    def one(self, **c):
        out = run(self.fx["item_days"], self.fx["feed"], [dict({"fn": "view"}, **c)])[0]
        if isinstance(out, dict) and "error" in out:
            self.fail(out["error"])
        return out

    def test_every_channel_with_data_is_offered(self):
        self.assertEqual([c["label"] for c in self.one(fn="channels")],
                         ["All channels", "Shopee and Lazada", "Shopee", "Lazada", "Shopify", "MG store", "JBM store", "Wholesale", "Key account", "Other customers"])

    def test_october_all_channels(self):
        v = self.one(month="2026-10", channel="all")
        rows = {b["brand"]: b for b in v["together"]["brands"]}
        # ZZ Alpha: Shopee 600.00 + Lazada 410.00 + JBM store 120.00; fees are the marketplace's only.
        self.assertEqual((rows["ZZ ALPHA"]["units"], rows["ZZ ALPHA"]["net"], rows["ZZ ALPHA"]["fees"]), (9, 113000, -18000))
        self.assertEqual(rows["ZZ ALPHA"]["by"], {"Shopee": 60000, "Lazada": 41000, "jbm": 12000})
        self.assertEqual((rows["ZZ DELTA"]["net"], rows["ZZ DELTA"]["fees"], rows["ZZ DELTA"]["marginAfterFees"]), (20000, None, None))
        # 1,500.00 + 200.00 + 100.00 + 120.00 + 500.00 + 250.00, less the Lazada voucher and with 15.00 of vouchers on no item apart.
        self.assertEqual(v["together"]["total"]["net"], 268000)
        self.assertEqual(v["offItem"], -1500)
        self.assertEqual([b["net"] for b in v["together"]["brands"]], sorted((b["net"] for b in v["together"]["brands"]), reverse=True))
        self.assertIsNone(v["compare"], "September is before the file")

    def test_a_shop_has_no_fees_and_says_so(self):
        v = self.one(month="2026-10", channel="mg")
        self.assertEqual([(b["brand"], b["units"], b["net"], b["cost"], b["fees"]) for b in v["parts"][0]["brands"]], [("ZZ ECHO", 2, 10000, 5000, None)])
        self.assertEqual(v["parts"][0]["total"]["margin"], 0.5)
        self.assertIn("AutoCount has no fees for MG store, so there is no Margin after fees here.", v["notes"]["top"])
        h = self.one(fn="html", month="2026-10", channel="mg")
        self.assertNotIn("Margin after fees<", h)
        self.assertIn(">50.0%<", h)

    def test_a_running_month_is_set_against_the_same_days_and_says_so(self):
        v = self.one(month="2026-11", channel="shopify")
        self.assertEqual(v["compare"], {"label": "1 to 10 Oct 2026", "sameDays": True})
        self.assertIn("Nov 2026 runs to 10 Nov 2026, so Change compares it with the same days of the month before: 1 to 10 Oct 2026.", v["notes"]["top"])
        w = self.one(month="2026-11", channel="wholesale")["parts"][0]
        # 1-10 Oct: 500.00; 1-10 Nov: 200.00. The key account's 250.00 of 26 Oct is another channel.
        self.assertEqual((w["brands"][0]["prev"], w["brands"][0]["net"], w["brands"][0]["change"]), (50000, 20000, -0.6))
        j = self.one(month="2026-11", channel="jbm")["parts"][0]
        self.assertEqual((j["brands"], j["total"]["prev"]), ([], 0), "the JBM sale of 21 Oct is not in the same days")

    def test_missing_fees_are_never_read_as_nothing_charged(self):
        v = self.one(month="2026-10", channel="mg")
        echo = v["parts"][0]["brands"][0]
        self.assertEqual((echo["net"] - echo["cost"], echo["profitAfterFees"], echo["marginAfterFees"]), (5000, None, None))
        self.assertEqual((v["parts"][0]["total"]["profitAfterFees"], v["items"][0]["profitAfterFees"]), (None, None))
        sold = {b["brand"]: b for b in self.one(month="2026-10", channel="all")["together"]["brands"]}
        self.assertEqual((sold["ZZ ALPHA"]["profitAfterFees"], sold["ZZ DELTA"]["profitAfterFees"]), (113000 - 69200 - 18000, None))

    def test_all_channels_compare_with_every_channels_earlier_days(self):
        # 1 to 10 Oct, with ZZ Alpha sold in two channels: Shopify 30.00 and the MG store 70.00. The marketplace's earlier
        # days come from its orders, which this fixture has none of; the real builder's files below do.
        days = json.loads(json.dumps(self.fx["item_days"]))
        days["rows"][1:1] = [[1, 1, 0, 1, 3000, 0, 3000, 1000, 0, 0, 0, 0, None], [1, 2, 0, 1, 7000, 0, 7000, 4000, 0, 0, 0, 0, None]]
        t = run(days, self.fx["feed"], [{"fn": "view", "month": "2026-11", "channel": "all"}])[0]["together"]
        self.assertEqual({b["brand"]: b["prev"] for b in t["brands"]}, {"ZZ ALPHA": 10000, "ZZ BETA": None, "ZZ DELTA": 20000, "ZZ ECHO": 10000, "ZZ FOXTROT": 50000})
        self.assertEqual(t["total"]["prev"], 90000)

    def test_names_from_autocount_stay_words(self):
        bad = '<img src=x onerror=1>"&'
        days, feed = json.loads(json.dumps(self.fx["item_days"])), json.loads(json.dumps(self.fx["feed"]))
        for i, r in enumerate(days["items"]):
            r[0], r[1], r[3] = "%s%d" % (bad, i), bad, "%s%d" % (bad, i)
        for m in feed["months"]:
            for r in m["brands"] + m["items"]:
                for k in ("brand", "item", "code", "description"):
                    if isinstance(r.get(k), str):
                        r[k] = bad + r[k]
        calls = [{"fn": "html", "month": "2026-11", "channel": c, "sel": {"tab": tab}} for c in ("all", "marketplace", "Shopee", "shopify", "mg", "wholesale") for tab in ("brands", "items")]
        for call, h in zip(calls, run(days, feed, calls)):
            self.assertIsInstance(h, str, "%s: %s" % (call, h))
            self.assertNotRegex(h, "(?i)<img", str(call))
            self.assertRegex(h, "(?i)&lt;img src=x onerror=1&gt;", str(call))

    def test_the_items_list_says_nothing_of_change_and_two_tables_share_one_box(self):
        h = self.one(fn="html", month="2026-11", channel="all", sel={"tab": "items"})
        self.assertNotIn("Change", h, "the items list has no Change column")
        self.assertIn("Change compares", self.one(fn="html", month="2026-11", channel="all"))
        pair = self.one(fn="html", month="2026-10", channel="marketplace")
        self.assertEqual((pair.count("<table"), pair.count("<details")), (2, 1))

    def test_a_brand_that_sold_only_before_keeps_its_line(self):
        days = json.loads(json.dumps(self.fx["item_days"]))
        days["rows"] = [r for r in days["rows"] if r[0] != 32]      # no Shopify sale in November
        p = run(days, self.fx["feed"], [{"fn": "view", "month": "2026-11", "channel": "shopify"}])[0]["parts"][0]
        self.assertEqual([(b["brand"], b["net"], b["prev"], b["change"]) for b in p["brands"]], [("ZZ DELTA", 0, 20000, -1)])

    def test_search_brand_and_sort(self):
        got = self.one(fn="items", month="2026-10", channel="all", sel={"query": "test", "sort": "units", "dir": -1})
        self.assertEqual([i["code"] for i in got][:2], ["ZZF001", "ZZA001"])
        got = self.one(fn="items", month="2026-10", channel="all", sel={"brand": "ZZ BETA"})
        self.assertEqual([i["code"] for i in got], ["ZZB001"])
        for way in (1, -1):
            fees = [i["fees"] for i in self.one(fn="items", month="2026-10", channel="all", sel={"sort": "fees", "dir": way})]
            self.assertIsNone(fees[-1], "no fee figure goes last both ways")

    def test_an_unknown_channel_is_refused(self):
        self.assertEqual(run(self.fx["item_days"], self.fx["feed"], [{"fn": "view", "month": "2026-10", "channel": "zz"}])[0], {"error": "channel_unknown"})


class RealBuilder(unittest.TestCase):
    """The sales builder's own files over fake lines to 30 Nov 2026."""

    @classmethod
    def setUpClass(cls):
        from test_sales_margin_build import BuildRun
        cls.tmp = tempfile.mkdtemp(prefix="hub_brands_")
        b = BuildRun(cls.tmp)
        if b.proc.returncode:
            raise AssertionError(b.proc.stdout + b.proc.stderr)
        cls.feed = b.feed
        cls.days = json.loads(gzip.decompress((b.out / "finance" / "sales_item_days.json.gz").read_bytes()))
        cls.months = [m["month"] for m in cls.feed["months"]]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def lines(self, channel, first, last):
        """Net sale in cents by brand of the per-item sales file, between two days."""
        f, start, out = {k: i for i, k in enumerate(self.days["row_fields"])}, date.fromisoformat(self.days["data_from"]), defaultdict(int)
        for r in self.days["rows"]:
            if self.days["channels"][r[f["channel"]]]["name"] == channel and first <= start + timedelta(r[f["day"]]) <= last:
                out[self.days["items"][r[f["item"]]][3]] += r[f["net_sale"]]
        return dict(out)

    def test_every_channel_adds_up_to_the_hubs_net_sales(self):
        for ym in self.months:
            v, tile = run(self.days, self.feed, [{"fn": "view", "month": ym, "channel": "all"}, {"fn": "tiles", "month": ym}])
            self.assertEqual(v["together"]["total"]["net"] + v["offItem"], tile["cents"], ym)
            self.assertEqual(sum(i["net"] for i in v["items"]), v["together"]["total"]["net"], ym)
            self.assertEqual(sum(sum(b["by"].values()) for b in v["together"]["brands"]), v["together"]["total"]["net"], ym)

    def test_marketplace_same_days_from_the_orders_equal_the_sales_file(self):
        days = json.loads(json.dumps(self.days))
        checked = 0
        for to in ("2026-11-05", "2026-11-12", "2026-11-20"):
            cut = (date.fromisoformat(to) - date.fromisoformat(days["data_from"])).days
            part = dict(days, data_to=to, rows=[r for r in days["rows"] if r[0] <= cut])
            v = run(part, self.feed, [{"fn": "view", "month": "2026-11", "channel": "marketplace"}])[0]
            got = defaultdict(int)
            for p in v["parts"]:
                for b in p["brands"]:
                    got[b["brand"]] += b["prev"] or 0
            want = self.lines("marketplace", date(2026, 10, 1), date(2026, 10, int(to[-2:])))
            self.assertEqual({k: n for k, n in got.items() if n}, {k: n for k, n in want.items() if n}, to)
            checked += len(want)
        self.assertGreater(checked, 3)

    def test_all_channels_same_days_equal_the_sales_file(self):
        cut = (date(2026, 11, 20) - date.fromisoformat(self.days["data_from"])).days
        part = dict(self.days, data_to="2026-11-20", rows=[r for r in self.days["rows"] if r[0] <= cut])
        t = run(part, self.feed, [{"fn": "view", "month": "2026-11", "channel": "all"}])[0]["together"]
        want, sold = defaultdict(int), 0
        for c in self.days["channels"]:
            for b, n in self.lines(c["name"], date(2026, 10, 1), date(2026, 10, 20)).items():
                want[b] += n
                sold += 1
        self.assertGreater(sold, 1)
        self.assertEqual({b["brand"]: b["prev"] for b in t["brands"] if b["prev"]}, {b: n for b, n in want.items() if n})
        self.assertEqual(t["total"]["prev"], sum(want.values()))

    def test_a_whole_month_is_set_against_the_whole_month_before(self):
        days = dict(self.days, data_to="2026-11-30")
        v = run(days, self.feed, [{"fn": "view", "month": "2026-11", "channel": "Shopee"}])[0]
        self.assertEqual(v["compare"], {"label": "Oct 2026", "sameDays": False})
        old = {b["brand"]: round(b["net_sale"] * 100) for b in next(m for m in self.feed["months"] if m["month"] == "2026-10")["brands"] if b["platform"] == "Shopee"}
        self.assertEqual({b["brand"]: b["prev"] for b in v["parts"][0]["brands"] if b["prev"] is not None}, old)
        self.assertEqual(v["parts"][0]["total"]["prev"], sum(old.values()))

    def test_the_platform_tables_keep_every_live_figure(self):
        for ym in self.months:
            m = next(x for x in self.feed["months"] if x["month"] == ym)
            v = run(self.days, self.feed, [{"fn": "view", "month": ym, "channel": "marketplace"}])[0]
            for p in v["parts"]:
                want = {b["brand"]: (b["units"], round(b["net_sale"] * 100), round(b["cost"] * 100), round(b["fees"] * 100)) for b in m["brands"] if b["platform"] == p["key"]}
                got = {b["brand"]: (b["units"], b["net"], b["cost"], b["fees"]) for b in p["brands"] if b["units"] or b["net"]}
                self.assertEqual(got, want, ym)
                for b in m["brands"]:
                    if b["platform"] == p["key"] and b["margin_after_fees"] is not None:
                        self.assertAlmostEqual(next(x for x in p["brands"] if x["brand"] == b["brand"])["marginAfterFees"], b["margin_after_fees"], places=5)

    def test_every_view_draws_and_the_columns_line_up(self):
        channels = [c["value"] for c in run(self.days, self.feed, [{"fn": "channels"}])[0]]
        calls = [{"fn": "html", "month": ym, "channel": c, "compare": on, "sel": {"tab": tab}} for ym in self.months for c in channels for on in (True, False) for tab in ("brands", "items")]
        for call, h in zip(calls, run(self.days, self.feed, calls)):
            self.assertIsInstance(h, str, "%s: %s" % (call, h))
            self.assertNotRegex(h, r"undefined|NaN|>null<", str(call))
            for t in re.findall(r"<table.*?</table>", h, re.S):
                n = len(re.findall(r"<th[ >]", t))
                for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t.split("<tbody>")[1], re.S):
                    span = re.search(r'colspan="(\d+)"', row)
                    self.assertEqual(int(span.group(1)) if span else len(re.findall(r"<td", row)), n, str(call))

    def test_ask_claude_gets_the_rows_on_screen(self):
        out = run(self.days, self.feed, [{"fn": "snapshot", "month": "2026-11", "channel": "all"}, {"fn": "view", "month": "2026-11", "channel": "all"},
                                         {"fn": "snapshot", "month": "2026-11", "channel": "marketplace", "cap": 1}])
        self.assertEqual(out[0]["brands"][-1]["net_sale_sgd"], out[1]["together"]["total"]["net"] / 100)
        self.assertRegex(out[2]["items_listed"], r"^1 of \d+ shown")
        self.assertEqual([c["channel"] for c in out[2]["brands_by_channel"]], ["Shopee", "Lazada"])
        for word in ("doc_no", "order_id", "IV-", "FAKE-DEBTOR"):
            self.assertNotIn(word, json.dumps(out[0]))


if __name__ == "__main__":
    unittest.main()
