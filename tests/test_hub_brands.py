"""Offline tests for the Hub's Items and brands view (dashboards/hub/hub_brands.js, #292 rows 85 and 86).

Node runs the real module over made-up data only: the hand-made fixture of test_hub_metrics (expected figures are hand
sums), and the real sales builder's files over fake sales lines, where the marketplace part (from the margin feed) is
checked against the per-item sales file, a second way to the same figure. No network. A missing Node fails the tests.
"""

import gzip
import html
import json
import random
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
const [,, ...m] = process.argv; const HM = require(process.argv[1]), B = require(process.argv[2]), at = (n) => require(process.argv[2].replace('hub_brands', n)), N = at('hub_notes'), M = at('hub_marketplace'), W = at('hub_words'), TS = at('../sales_margin_desk/top_sellers');
// The list of items as its table, where a row opens; the brands and Top sellers as their chart until a row is open. chart: true asks for the chart.
const asTable = (c, sel) => !c.chart && (c.fn === 'topHtml' ? !!Object.keys(sel.openP || {}).length || !!Object.keys(sel.open || {}).length : sel.tab !== 'brands'), show = (ui, table) => !table ? ui : Object.assign({}, ui, { charts: Object.assign({}, ui.charts, { view: (id) => id === 'itemSteps' ? ui.charts.view(id) : 'table', away: (id) => id === 'itemSteps' ? ui.charts.away(id) : '' }) });
const ui = { charts: at('../shared/xb_charts'), styles: TS.styles, grids: TS.grids, words: TS.WORDS, esc: (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])), tbar: (t, r) => '<h3>' + t + '</h3>' + r, moreBtn: (k) => '<button data-more="' + k + '"></button>',
  moreCls: () => '', shortCls: () => '', isAll: () => false, guide: () => N.guide(W.GUIDES.itemMargin, 'itemGuide'), allBtn: () => '<button data-showall>', cls: (v) => (v < 0 ? ' neg' : ''), arrow: (c) => (c == null ? 'no %' : (c * 100).toFixed(1) + '%'), seg: () => '<seg>' };
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  // No SiteGiant figures here: the views as they are with a weekly file from before that key.
  const job = JSON.parse(s), model = HM.parseItemDays(job.days), rows = B.rows(job.days, model), shared = M.shared(job.days, job.feed, { block: null, why: 'absent', detail: '' }), cat = {};
  job.days.items.forEach((r) => { cat[r[0].toUpperCase()] = { description: r[1], brand: r[3] }; });
  process.stdout.write(JSON.stringify(job.calls.map((c) => {
    try {
      if (c.fn === 'channels') return B.channels(model, job.feed.platforms);
      if (c.fn === 'tiles') return HM.homeTiles(model, HM.parseMarginFeed(job.feed), { month: c.month, channels: c.channels || [] }).tiles[0];
      const v = B.view({ model, rows, shared, catalogue: cat, raw: job.feed, month: c.month, channel: c.channel, compare: c.compare !== false });
      if (c.fn === 'html') return B.html(v, c.sel || {}, show(ui, asTable(c, c.sel || {})));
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
        self.assertIn("AutoCount has no fees for MG store, so there is no Margin after fees here.", v["notes"])
        h = self.one(fn="html", month="2026-10", channel="mg").split("<details")[0]      # above the guide
        self.assertNotIn("Margin after fees<", h)
        self.assertIn(">50.0%<", h)

    def test_a_running_month_is_set_against_the_same_days_and_says_so(self):
        v = self.one(month="2026-11", channel="shopify")
        self.assertEqual(v["compare"], {"label": "1 to 10 Oct 2026", "sameDays": True})
        self.assertIn("Nov 2026 runs to 10 Nov 2026, so Change compares it with the same days of the month before: 1 to 10 Oct 2026.", v["notes"])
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
        self.assertIn("Change compares", self.one(fn="html", month="2026-11", channel="all", sel={"tab": "brands"}))
        pair = self.one(fn="html", month="2026-10", channel="marketplace", sel={"tab": "brands"})
        self.assertEqual((pair.count("<table id="), pair.count('data-box="itemGuide"'), pair.count('<details class="how-t')), (2, 2, 1))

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
            for t in re.findall(r"<table id=.*?</table>", h, re.S):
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


# ---- SiteGiant's figures per order and item (#520 rows 1 and 96): one set of rows behind every view.
ITEM_DRIVER = r"""
const D = process.argv[1], HM = require(D + '/hub/hub_metrics.js'), HB = require(D + '/hub/hub_brands.js'), M = require(D + '/hub/hub_marketplace.js'), OS = require(D + '/hub/hub_orders.js'), N = require(D + '/hub/hub_notes.js'), W = require(D + '/hub/hub_words.js'), TS = require(D + '/sales_margin_desk/top_sellers.js'), XC = require(D + '/shared/xb_charts.js');
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
// The list of items as its table, where a row opens; the brands and Top sellers as their chart until a row is open. chart: true asks for the chart.
const asTable = (c, sel) => !c.chart && (c.fn === 'topHtml' ? !!Object.keys(sel.openP || {}).length || !!Object.keys(sel.open || {}).length : sel.tab !== 'brands'), show = (ui, table) => !table ? ui : Object.assign({}, ui, { charts: Object.assign({}, ui.charts, { view: (id) => id === 'itemSteps' ? ui.charts.view(id) : 'table', away: (id) => id === 'itemSteps' ? ui.charts.away(id) : '' }) });
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), before = JSON.stringify(job.days);
  const read = job.net === 'missing' || job.net === 'failed' ? { block: null, why: job.net } : job.net ? M.items(job.net, M.parse(job.net)) : { block: null, why: '' }, sh = M.shared(job.days, job.feed, read);
  const model = HM.parseItemDays(sh.days), ts = TS.parseItemDays(sh.days), rows = HB.rows(sh.days, model), ix = job.index ? TS.parseStockIndex(job.index, null) : null, cat = HB.catalogue(ts.items, ix, TS.products(ix)), day = TS.dayNum, open = new Set(job.all || []);
  // The nightly file of the other channels' orders comes in after the page has opened. full = the item file before the unfinished day was cut off.
  const full = job.full || job.days;
  if (job.docs) HB.join(rows, job.docs.why ? job.docs : OS.read(job.docs, full, HM.parseItemDays(full)));
  const ui = { esc, charts: XC, styles: TS.styles, grids: TS.grids, words: TS.WORDS, tbar: (t, r) => '<div class="tbar">' + (t ? '<h3>' + t + '</h3>' : '') + (r || '') + '</div>', moreBtn: (k) => '<button data-more="' + k + '"></button>', moreCls: () => '', shortCls: () => ' rows-short', allBtn: (k, n) => '<button data-showall="' + k + '">Show all ' + n + '</button>', isAll: (k) => open.has(k),
    cls: (v) => (v < 0 ? ' neg' : ''), arrow: (c) => (c == null ? 'no %' : (c * 100).toFixed(1) + '%'), seg: () => '<seg>', guide: () => N.guide(W.GUIDES.itemMargin, 'itemGuide'), time: (t) => t };
  const top = (c) => TS.buildView(ts, ix, { from: day(c.from), to: day(c.to), channels: c.channels || [], groupBy: c.groupBy || 'category', query: c.query || '' });
  const inTop = (v) => ({ from: v.from, to: v.to, picked: !!v.query, keep: (r) => v.channels.indexOf(r.channel) >= 0 });
  const out = job.calls.map((c) => {
    if (c.fn === 'state') return { why: sh.why, on: sh.on, orders: sh.orders.length, same: sh.days === job.days, untouched: JSON.stringify(job.days) === before };
    if (c.fn === 'rows') return rows.list;
    if (c.fn === 'orders') return sh.orders.map((o, i) => Object.assign({ i }, o, { feed: null, figures: HB.order(rows, sh, i) }));
    if (c.fn === 'others') return rows.docs.orders.map((o, i) => Object.assign({ id: 'd' + i }, o, { figures: HB.order(rows, sh, 'd' + i, c.from ? { from: day(c.from), to: day(c.to) } : null) }));
    if (c.fn === 'other') return HB.orderCard(rows, sh, 'd' + rows.docs.orders.findIndex((o) => o.number === c.number), ui);
    if (c.fn === 'card') return HB.orderCard(rows, sh, sh.orders.findIndex((o) => o.number === c.number), ui);
    if (c.fn === 'find') return HB.findOrders(rows, sh, OS.find(job.feed, c.query), c.query).map((x) => x.at === undefined ? ['AutoCount', x.order.mp_order_id, x.month] : typeof x.at === 'string' ? ['Other', rows.docs.orders[+x.at.slice(1)].number, x.month] : ['SiteGiant', sh.orders[x.at].number, x.month]);
    if (c.fn === 'top') return top(c);
    if (c.fn === 'topSnap') return TS.chatSnapshot(top(c), ts, {});
    if (c.fn === 'topHtml') { const v = top(c), of = show(ui, asTable(c, c.sel || {})); return TS.html(v, Object.assign({ groupBy: 'category', sort: 'units', dir: -1, open: {}, openP: {}, channels: 'All' }, c.sel), Object.assign({}, of, { under: () => HB.under(HB.facts(rows, sh, inTop(v)), ui), panel: (p) => HB.panel(rows, sh, Object.assign(inTop(v), { codes: p.skus.map((x) => x.code), id: 'top|' + p.key, order: c.order, channels: HB.channels(model, job.feed.platforms) }), ui) })); }
    if (c.fn === 'topFile') { const v = top(c); return HB.fileParts(rows, sh, Object.assign(inTop(v), { codes: v.groups.flatMap((g) => g.products.flatMap((p) => p.skus.map((x) => x.code))) })); }
    if (c.fn === 'guide') return N.guide(W.GUIDES.itemMargin, 'itemGuide');
    const v = HB.view({ model, rows, shared: sh, catalogue: cat, raw: job.feed, month: c.month, channel: c.channel, compare: true });
    if (c.fn === 'html') return HB.html(v, c.sel || {}, show(ui, asTable(c, c.sel || {})));
    if (c.fn === 'products') return HB.productRows(v, c.sel || {});
    if (c.fn === 'productSnap') return HB.snapshot(v, HB.productRows(v, {}), 60);
    if (c.fn === 'file') return v.file(c.table, c.sel || {});
    if (c.fn === 'snapshot') return HB.snapshot(v, HB.itemRows(v, {}).flatMap((r) => Array(c.times || 1).fill(r)), 60);
    return v;
  });
  process.stdout.write(JSON.stringify(out));
});
"""
FEES = ("commission", "payment", "programme", "shipping", "other", "affiliate")
FEE_NAMES = ["Platform commission", "Payment processing", "Voucher and free shipping fees", "Shipping we paid", "Affiliate commission", "Corrections and small fees"]
STEPS = ("units", "net", "cost", "fees")


def item_run(days, feed, net, calls, all_=(), docs=None, full=None, index=None):
    p = subprocess.run(["node", "-e", ITEM_DRIVER, str(ROOT / "dashboards")], input=json.dumps({"days": days, "feed": feed, "net": net, "calls": calls, "all": list(all_), "docs": docs, "full": full, "index": index}),
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2500:])
    return json.loads(p.stdout)


def ex_gst(cents):
    """Without 9% GST, half a cent up, as the monthly tool writes it."""
    return (abs(cents) * 200 + 109) // 218 * (1 if cents >= 0 else -1)


class MadeUp:
    """Made-up files of August to 10 November 2026 with every channel. SiteGiant's part has September and October on both platforms.

    By hand in it: a part return whose goods were not all seen back, a missing cost, the placeholder item, a cancelled order
    without money, a paid order without goods, an August order with its credit note in September, and an order of 3 November
    that SiteGiant does not have yet. The others are drawn with a fixed seed, so rounding has something to do."""
    ITEMS = [["JACKET-M", "Made-up Jacket M", "JACKETS", "ZZ ALPHA", "FAKE"], ["JACKET-L", "Made-up Jacket L", "JACKETS", "ZZ ALPHA", "FAKE"], ["CAP-ONE", "Made-up Cap", "CAPS", "ZZ BETA", "FAKE"],
             ["SOCK-S", "Made-up Socks", "SOCKS", "ZZ BETA", "FAKE"], ["Default Item", "Default Item", "", "", ""], ["WARMER", "Made-up Warmer", "CAPS", "ZZ GAMMA", "FAKE"]]
    CHANNELS = ("marketplace", "shopify", "mg_pos", "jbm_pos", "other")

    def __init__(self):
        rnd = random.Random(520)
        self.orders = []          # (platform, number, day, lines) with GST; a line as the file's item columns
        for month in ("2026-09", "2026-10"):
            for platform in ("Shopee", "Lazada"):
                for n in range(25):
                    lines = []
                    for code in rnd.sample(["JACKET-M", "JACKET-L", "CAP-ONE", "SOCK-S"], rnd.choice((1, 1, 2, 3))):
                        price = rnd.randrange(900, 30000)
                        off = -rnd.randrange(0, price // 4)
                        fees = [int((price + off) * r) for r in (.1132, .0327, .05)] + [rnd.randrange(0, 200), 0, rnd.choice((0, 0, int((price + off) * .05)))]
                        lines.append([code, 1, 0, 0, price, off, 0, *fees, price // 3])
                    self.orders.append((platform, "%s-%s-%02d" % (platform.upper(), month, n), "%s-%02d" % (month, 1 + n), lines))
        self.orders += [
            ("Shopee", "PART-RETURN", "2026-10-08", [["JACKET-M", 3, 2, 1, 30000, -3000, -18000, 1000, 300, 450, 230, 0, 0, 11000]]),
            ("Lazada", "NO-COST", "2026-10-09", [["WARMER", 1, 0, 0, 1090, 0, 0, 100, 0, 0, 0, 0, 0, None]]),
            ("Lazada", "NO-ITEM", "2026-10-09", [["Default Item", 2, 0, 0, 5450, 0, 0, 500, 100, 0, 0, 0, 0, None]]),
            ("Shopee", "CANCELLED", "2026-10-10", [])]
        self.lost = ("Lazada", "LOST-PARCEL", "2026-10-11", 4360)
        start = date(2026, 8, 1)
        at = lambda d: (date.fromisoformat(d) - start).days  # noqa: E731
        # Other channels, as the nightly file has them; the marketplace rows hold AutoCount's own figures, which must go.
        rows = [[at("2026-09-02"), 1, 0, 2, 40000, -2000, 38000, 12000, 0, 0, 0, 0, None], [at("2026-10-03"), 1, 2, 1, 5000, 0, 5000, 1500, 0, 0, 0, 0, None],
                [at("2026-10-04"), 2, 1, 1, 20000, 0, 20000, 7000, 0, 0, 0, 0, None], [at("2026-10-05"), 3, 3, 2, 3000, 0, 3000, 900, 0, 0, 1, 1500, None],
                [at("2026-10-06"), 4, 0, 5, 60000, 0, 60000, 30000, 0, 0, 0, 0, 0], [at("2026-11-07"), 4, 2, 5, 9000, 0, 9000, 4500, 0, 0, 0, 0, 1],
                [at("2026-09-09"), 0, 0, 77, 999999, 0, 999999, 1, -1, 0, 0, 0, None], [at("2026-10-09"), 0, 4, 77, 999999, 0, 999999, 1, -1, 0, 0, 0, None]]
        self.days = {"schema": "xb.ac2.sales_item_days", "version": 1, "as_of_local": "2026-11-11T03:00:00", "data_from": "2026-08-01", "data_to": "2026-11-10",
                     "channels": [{"name": c, "label": c} for c in self.CHANNELS], "customer_groups": [{"name": "wholesale", "label": "Wholesale"}, {"name": "key_account", "label": "Key account"}],
                     "customer_group_channels": ["other"], "item_fields": ["code", "description", "category", "brand", "group"], "items": json.loads(json.dumps(self.ITEMS)),
                     "row_fields": ["day", "channel", "item", "units", "gross", "discount", "net_sale", "cost", "fees", "giveaway_units", "returned_units", "returned_sales", "customer_group"], "rows": rows,
                     "unallocated_fields": ["month", "channel", "discounts", "fees", "customer_group", "other_charges"], "unallocated": [["2026-10", 0, -7700, -8800, None, 0], ["2026-10", 1, -500, 0, None, 900]]}
        months = {ym: {"month": ym, "platforms": {"Shopee": {"sales": 0}, "Lazada": {"sales": 0}}, "items": [], "brands": [], "orders": []} for ym in ("2026-08", "2026-09", "2026-10", "2026-11")}
        self.feed = {"platforms": ["Shopee", "Lazada"], "months": list(months.values())}
        for platform, number, day, lines in self.orders:
            if lines:
                self.invoice(platform, number, "IV-" + number, day, [[l[0], l[0], l[1], 555.0, 111.0, -55.0, -44.0, 0] for l in lines])
        self.invoice("Shopee", "OLD-AUGUST", "IV-OLD", "2026-08-20", [["CAP-ONE", "Made-up Cap", 2, 60.0, 20.0, -6.0, -9.0, 0]])
        self.invoice("Shopee", "OLD-AUGUST", "CN-OLD", "2026-09-04", [["CAP-ONE", "Made-up Cap", -1, -30.0, -10.0, 3.0, 4.5, 0]], "CN")
        self.new = dict(platform="Shopee", number="NEW-ORDER", doc="IV-NEW", day="2026-11-03", products=[["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0]])
        self.invoice(**self.new)
        self.net = self.file(self.orders)

    def invoice(self, platform, number, doc, day, products, kind="IV"):
        month = next(m for m in self.feed["months"] if m["month"] == day[:7])
        order = next((o for o in month["orders"] if o["mp_order_id"] == number), None)
        if not order:
            order = {"channel": "marketplace", "order_id": "5" + str(len(month["orders"])), "mp_order_id": number, "platform": platform, "documents": []}
            month["orders"].append(order)
        order["documents"].append({"doc_no": doc, "doc_type": kind, "date": day, "products": products, "discounts": [["Voucher", sum(p[5] for p in products)]], "fees": [["Fee", sum(p[6] for p in products)]], "note": None})

    @staticmethod
    def sums(line):
        net, fees = sum(line[4:7]), sum(line[7:13])
        return net, fees

    def file(self, orders):
        """marketplace_net_sales.json, version 1 with the key of SiteGiant's items beside it."""
        v1, block = [], []
        for ym, platform in sorted({(o[2][:7], o[0]) for o in orders}):
            mine = [o for o in orders if o[2][:7] == ym and o[0] == platform]
            listed, whole = [], 0
            for _, number, day, lines in mine:
                net, fees = sum(self.sums(l)[0] for l in lines), sum(self.sums(l)[1] for l in lines)
                whole += net
                listed.append([number, day, net - fees, net, 0, "", "one" if len(lines) == 1 else "exact" if lines else "", lines])
            money = {"payout": sum(o[2] for o in listed), "net_sale": whole, "not_in_payout": 0, "no_goods": 0}
            if (platform, ym) == (self.lost[0], self.lost[2][:7]):
                listed.append([self.lost[1], self.lost[2], self.lost[3], 0, 0, "Paid for a lost parcel", "", []])
                money["payout"] += self.lost[3]
                money["no_goods"] += self.lost[3]
            block.append({"month": ym, "platform": platform, "totals": money, "orders": listed})
            v1.append({"month": ym, "platform": platform, "figure": [ex_gst(whole), "Provisional", 0], "no_reason": 0, "orders_count": len(listed), "open": len(listed),
                       "days": [[ym + "-28", ex_gst(whole), "Provisional", 0]], "orders": [[o[0], o[1], ex_gst(o[3]), "Provisional", 0, "not paid out yet"] for o in listed]})
        return {"schema": "xb.marketplace.net_sales", "version": 1, "autocount_read_on": "2026-11-10", "returns_to": "2026-11-10", "return_days": 15, "months": v1,
                "sitegiant": {"version": 1, "reports_read_on": "2026-11-09", "cost_read_on": "2026-11-09", "stock_receives_read_on": "2026-11-09", "stock_receives_warning": "", "gst_percent": 9,
                              "order_columns": ["number", "day", "payout", "net_sale", "not_in_payout", "note", "split", "items"],
                              "item_columns": ["code", "units", "back", "back_in_stock", "price", "discounts", "returns", *FEES, "cost"], "months": block}}

    def run(self, *calls, net=None, all_=()):
        return item_run(self.days, self.feed, self.net if net is None else net, list(calls), all_)


PARTS = {"marketplace": ("Shopee", "Lazada"), "shopify": ("shopify",), "mg_pos": ("mg",), "jbm_pos": ("jbm",), "other": ("wholesale", "key_account")}
SPAN = {"2026-08": "2026-08-31", "2026-09": "2026-09-30", "2026-10": "2026-10-31", "2026-11": "2026-11-10"}


class OneFigure(unittest.TestCase):
    """The same item, period and channel gives the same figure in Top sellers, in Items and brands and in the order cards."""

    @classmethod
    def setUpClass(cls):
        cls.fx = MadeUp()

    def test_every_item_channel_and_month_agrees_to_the_cent(self):
        calls, keys = [{"fn": "orders"}], []
        for ym, last in SPAN.items():
            for ch in MadeUp.CHANNELS + ("all",):
                keys.append((ym, ch))
                calls.append({"fn": "top", "from": ym + "-01", "to": last, "channels": [] if ch == "all" else [ch]})
                calls += [{"fn": "view", "month": ym, "channel": p} for p in (("all",) if ch == "all" else PARTS[ch] + (("marketplace",) if ch == "marketplace" else ()))]
        orders, *got = self.fx.run(*calls)
        cards, checked = defaultdict(lambda: [0] * 4), 0
        for o in orders:
            for line in o["figures"]["lines"]:
                for i, k in enumerate(STEPS):
                    cards[o["day"][:7], o["platform"], line["code"]][i] += line[k] or 0
        at = 0
        for ym, ch in keys:
            top, at = got[at], at + 1
            views = got[at:at + (1 if ch == "all" else len(PARTS[ch]) + (ch == "marketplace"))]
            at += len(views)
            skus = {s["code"]: (s["units"], s["sales"], s["cost"], s["fees"], s["marginPct"], s["marginAfterFeesPct"]) for g in top["groups"] for p in g["products"] for s in p["skus"]}
            whole = views[-1:] if ch in ("all", "marketplace") else views
            items = {}
            for v in whole:
                for i in v["items"]:
                    new = (i["units"], i["net"], i["cost"] or 0, i["fees"] or 0, i["margin"], i["marginAfterFees"])
                    self.assertNotIn(i["code"], items)
                    items[i["code"]] = new
            self.assertEqual({k: v for k, v in items.items() if any(v[:4])}, {k: v for k, v in skus.items() if any(v[:4])}, (ym, ch))
            checked += len(items)
            total = [sum(v[i] for v in items.values()) for i in range(4)]
            self.assertEqual([top["total"][k] for k in ("units", "sales", "cost", "fees")], total, (ym, ch))
            self.assertEqual([sum(sum(b[k] or 0 for b in p["brands"]) for v in whole for p in v["parts"]) for k in STEPS], total, "brands, %s %s" % (ym, ch))
            if ch == "marketplace":
                for v in views[:2]:
                    for i in v["items"]:
                        self.assertEqual([i[k] or 0 for k in STEPS], cards[ym, v["channel"], i["code"]], (ym, v["channel"], i["code"]))
        self.assertGreater(checked, 25)

    def test_the_month_without_gst_is_the_marketplace_net_sales_figure(self):
        views = self.fx.run(*[{"fn": "view", "month": m["month"], "channel": m["platform"]} for m in self.fx.net["months"]])
        for m, b, v in zip(self.fx.net["months"], self.fx.net["sitegiant"]["months"], views):
            what = (m["month"], m["platform"])
            self.assertEqual(sum(i["net"] for i in v["items"]) + v["facts"]["noItem"]["net"], m["figure"][0], what)
            fees = sum(sum(l[7:13]) for o in b["orders"] for l in o[7])
            self.assertEqual(-sum(i["fees"] for i in v["items"]) - v["facts"]["noItem"]["fees"], ex_gst(fees), what)
            self.assertEqual(v["parts"][0]["offItem"], 0, "AutoCount's vouchers on no item are not beside SiteGiant's")

    def test_no_amount_is_more_than_two_cents_from_its_own_division(self):
        given = {o[0]: o[7] for m in self.fx.net["sitegiant"]["months"] for o in m["orders"]}
        names = ("price", "discounts", "returns") + FEES
        for o in self.fx.run({"fn": "orders"})[0]:
            for line, raw in zip(o["figures"]["lines"], given.get(o["number"], [])):
                for k, v in zip(names, raw[4:13]):
                    now = -line[k] if k in FEES else line[k]
                    self.assertLessEqual(abs(now - v / 1.09), 2.5, (o["number"], k))
                    self.assertEqual(now == 0, v == 0 or abs(v) < 1, (o["number"], k))
                self.assertEqual(line["price"] + line["discounts"] + line["returns"], line["net"], o["number"])
                self.assertEqual(sum(line[k] for k in FEES), line["fees"], o["number"])
                self.assertEqual(line["profitAfterFees"], None if line["without"] else line["net"] - line["cost"] + line["fees"], o["number"])

    def test_a_new_order_counts_once_before_and_after_sitegiant_has_it(self):
        self.fx.run({"fn": "state"})
        call = {"fn": "view", "month": "2026-11", "channel": "Shopee"}
        before = self.fx.run(call)[0]
        self.assertEqual([(i["code"], i["units"], i["net"], i["cost"], i["fees"], i["fresh"]) for i in before["items"]], [("SOCK-S", 1, 1100, 400, -250, -250)])
        self.assertEqual(before["facts"]["newOrders"], 1)
        self.assertEqual({k: before["items"][0][k] for k in FEES}, dict.fromkeys(FEES), "AutoCount has one fee figure: the kinds are not known, which is not 0")
        page = self.fx.run({"fn": "html", "month": "2026-11", "channel": "Shopee", "sel": {"tab": "items"}})[0]
        self.assertNotIn(">Commission<", page, "a kind of fee that nothing here has gets no column")
        self.assertIn(">Fees not split yet<", page)
        later = self.fx.file(self.fx.orders + [("Shopee", "NEW-ORDER", "2026-11-03", [["SOCK-S", 1, 0, 0, 1308, -109, 0, 109, 0, 109, 0, 0, 0, 400]])])
        after = self.fx.run(call, net=later)[0]
        self.assertEqual([(i["code"], i["units"], i["net"], i["cost"], i["fees"], i["fresh"]) for i in after["items"]], [("SOCK-S", 1, 1100, 400, -200, None)])
        self.assertEqual(after["facts"]["newOrders"], 0)

    def test_an_order_after_the_sales_files_last_day_waits_for_that_file(self):
        later = self.fx.file(self.fx.orders + [("Shopee", "TODAY", "2026-11-11", [["SOCK-S", 1, 0, 0, 1090, 0, 0, 109, 0, 0, 0, 0, 0, 400]])])
        v, state = self.fx.run({"fn": "view", "month": "2026-11", "channel": "Shopee"}, {"fn": "state"}, net=later)
        self.assertEqual((state["why"], v["items"][0]["net"]), ("", 1100))

    def test_a_credit_note_after_the_sales_files_last_day_waits_for_that_file(self):
        """The page leaves out the unfinished day of the nightly read, so a document of that day counts nowhere yet."""
        before = self.fx.run({"fn": "view", "month": "2026-08", "channel": "Shopee"})[0]["items"]
        self.fx.invoice("Shopee", "OLD-AUGUST", "CN-LATE", "2026-11-11", [["CAP-ONE", "Made-up Cap", -1, -30.0, -10.0, 3.0, 4.5, 0]], kind="CN")
        self.assertEqual(self.fx.run({"fn": "view", "month": "2026-08", "channel": "Shopee"})[0]["items"], before)

    def test_an_august_credit_note_stays_in_august(self):
        aug, sep = self.fx.run({"fn": "view", "month": "2026-08", "channel": "Shopee"}, {"fn": "orders"})
        self.assertEqual([(i["code"], i["units"], i["net"], i["cost"], i["fees"]) for i in aug["items"]], [("CAP-ONE", 1, 2700, 1000, -450)])
        self.assertEqual((aug["facts"]["oldOrders"], aug["facts"]["newOrders"]), (1, 0))
        self.assertEqual([o["day"] for o in sep if o["number"] == "OLD-AUGUST"], ["2026-08-20"])

    def test_a_part_return_keeps_the_cost_of_goods_not_seen_back(self):
        o = next(o for o in self.fx.run({"fn": "orders"})[0] if o["number"] == "PART-RETURN")
        line = o["figures"]["lines"][0]
        self.assertEqual((line["units"], line["back"], line["notBack"], line["cost"]), (1, 2, 1, 11000))
        card, items = self.fx.run({"fn": "card", "number": "PART-RETURN"}, {"fn": "html", "month": "2026-10", "channel": "Shopee", "sel": {"tab": "items"}})
        for h in (card, items):
            self.assertIn("2 returned, 1 not seen back in stock", h)


class ExcelFile(unittest.TestCase):
    """#520 row 130: an Excel file of Top sellers or of Items and brands stands on its own."""

    @classmethod
    def setUpClass(cls):
        cls.fx = MadeUp()

    def cells(self, orders, *names):
        at = [next(i for i, c in enumerate(orders["columns"]) if c["label"] == n) for n in names]
        return [[r[i] for i in at] for r in orders["rows"]]

    def test_the_lines_under_the_total_go_with_the_table(self):
        for call, page in (({"fn": "file", "month": "2026-10", "channel": "marketplace", "table": "items"}, {"fn": "html", "month": "2026-10", "channel": "marketplace", "sel": {"tab": "items"}}),
                           ({"fn": "file", "month": "2026-10", "channel": "all", "table": "brandsAll"}, {"fn": "html", "month": "2026-10", "channel": "all", "sel": {"tab": "brands"}}),
                           ({"fn": "topFile", "from": "2026-10-01", "to": "2026-10-31"}, {"fn": "topHtml", "from": "2026-10-01", "to": "2026-10-31"})):
            got, h = self.fx.run(call, page)
            plain = lambda t: html.unescape(re.sub(r"<[^>]*>", "", t))  # noqa: E731
            under = [plain(p) for p in re.findall(r"<p>(.*?)</p>", h.split('<div class="under-total">')[1].split("</div>")[0])]
            faults = [plain(p) for p in re.findall(r'<p class="facts" data-keep>(.*?)</p>', h.split('<div class="under-total">')[0].rsplit("</table>", 1)[1])]
            self.assertTrue(faults and under, call["fn"])
            self.assertEqual(sorted(" ".join(got["notes"]).split()), sorted(" ".join(faults + under).split()), call["fn"] + ": the file has every word of the page")
            for t in faults:
                self.assertTrue(any(n.startswith(t) for n in got["notes"]), t)
            self.assertTrue(any("SiteGiant's figures were read on 9 Nov 2026" in n for n in got["notes"]))

    def test_the_orders_behind_the_items_add_up_to_the_total(self):
        got, v = self.fx.run({"fn": "file", "month": "2026-10", "channel": "marketplace", "table": "items"}, {"fn": "view", "month": "2026-10", "channel": "marketplace"})
        o = got["orders"]
        self.assertEqual(o["name"], "Orders")
        self.assertEqual([c["label"] for c in o["columns"]], ["Day", "Order", "Channel", "Item", "Description", "Units", "Price", "Discounts", "Returns", "Net sale", *FEE_NAMES, "All fees", "Cost", "Profit", "Margin after fees", "Figures from", "AutoCount document", "Note"])
        want = [sum(p["total"][k] or 0 for p in v["parts"]) for k in ("net", "fees", "cost")]
        rows = self.cells(o, "Net sale", "All fees", "Cost")
        money = lambda s: 0 if s in ("No cost", "-") else round(float(s.replace(",", "")) * 100)  # noqa: E731
        self.assertEqual([sum(money(r[i]) for r in rows[:-1]) for i in range(3)], want)
        self.assertEqual([money(c) for c in rows[-1]], want, "the last row is the total")
        self.assertEqual(o["rows"][-1][0], "Total")
        self.assertIn(["PART-RETURN", "2 returned, 1 not seen back in stock"], self.cells(o, "Order", "Note"))
        self.assertIn(["WARMER", "No cost"], [r[:2] for r in self.cells(o, "Item", "Cost")])
        days = [r[0] for r in self.cells(o, "Day")][:-1]
        self.assertEqual((days[0][-8:], len(o["rows"]) > 50), ("Oct 2026", True))

    def test_only_the_orders_of_what_the_table_shows(self):
        one, shopee, nov = self.fx.run({"fn": "file", "month": "2026-10", "channel": "marketplace", "table": "items", "sel": {"query": "cap-one"}}, {"fn": "file", "month": "2026-10", "channel": "marketplace", "table": "brands-shopee"},
                                       {"fn": "file", "month": "2026-11", "channel": "Shopee", "table": "items"})
        self.assertEqual({r[0] for r in self.cells(one["orders"], "Item")[:-1]}, {"CAP-ONE"})
        self.assertEqual({r[0] for r in self.cells(shopee["orders"], "Channel")[:-1]}, {"Shopee"})
        self.assertEqual(self.cells(nov["orders"], "Order", "Figures from", "All fees", "Platform commission", "Fees not split yet")[0], ["NEW-ORDER", "AutoCount", "-2.50", "-", "-2.50"])

    def test_where_there_are_no_orders_there_is_no_sheet(self):
        every, mg, absent = self.fx.run({"fn": "file", "month": "2026-10", "channel": "all", "table": "items"}, {"fn": "file", "month": "2026-10", "channel": "mg", "table": "items"}, {"fn": "state"})
        self.assertEqual(every["orders"]["notes"], ["Shopify, store and wholesale orders are still loading."])
        self.assertIsNone(mg["orders"])
        net = dict(self.fx.net)
        net.pop("sitegiant")
        got = self.fx.run({"fn": "file", "month": "2026-10", "channel": "marketplace", "table": "items"}, net=net)[0]
        self.assertIsNone(got["orders"])
        self.assertIn("SiteGiant's figures per item are not in the weekly file yet.", " ".join(got["notes"]))


class SharedRowsRefused(unittest.TestCase):
    """SiteGiant's part is refused as a whole, and only that part."""

    def setUp(self):
        self.fx = MadeUp()

    def broken(self, change):
        net = json.loads(json.dumps(self.fx.net))
        change(net["sitegiant"])
        calls = ({"fn": "state"}, {"fn": "view", "month": "2026-10", "channel": "mg"}, {"fn": "top", "from": "2026-10-01", "to": "2026-10-31", "channels": ["shopify", "other"]})
        return self.fx.run(*calls, net=net)

    def test_each_way_it_can_be_wrong(self):
        def item(b, col, by):
            b["months"][0]["orders"][0][7][0][col] += by
        ways = {
            "a price that does not give the net sale": lambda b: item(b, 4, 1), "a fee that does not give the payout": lambda b: item(b, 7, 1), "an order's payout": lambda b: b["months"][0]["orders"][0].__setitem__(2, 1),
            "a month's total": lambda b: b["months"][1]["totals"].__setitem__("net_sale", 1), "part of a cent": lambda b: item(b, 4, .5), "an order twice": lambda b: b["months"][0]["orders"].append(b["months"][0]["orders"][0]),
            "another version": lambda b: b.__setitem__("version", 2), "a column gone": lambda b: b["item_columns"].__setitem__(0, "sku"), "no months": lambda b: b.pop("months"), "an order of another month": lambda b: b["months"][0]["orders"][0].__setitem__(1, "2026-10-01"),
            "more back than sold": lambda b: item(b, 2, 5), "GST missing": lambda b: b.pop("gst_percent"), "a month twice": lambda b: b["months"].append(b["months"][0]), "lost goods not counted": lambda b: [m["totals"].__setitem__("no_goods", 0) for m in b["months"]],
        }
        self.assertEqual(self.fx.run({"fn": "state"})[0]["why"], "")
        for what, change in ways.items():
            with self.subTest(what):
                state, mg, top = self.broken(change)
                self.assertEqual((state["why"], state["on"], state["same"]), ("refused", False, True))
                self.assertEqual([i["net"] for i in mg["items"]], [20000])
                self.assertEqual(top["total"]["sales"], 65000)

    def test_money_without_goods_is_in_the_payout_and_no_goods_makes_up_the_rest(self):
        month = next(m for m in self.fx.net["sitegiant"]["months"] if (m["platform"], m["month"]) == ("Lazada", "2026-10"))
        items = sum(self.fx.sums(line)[0] - self.fx.sums(line)[1] for o in month["orders"] for line in o[7])
        self.assertEqual((month["totals"]["no_goods"], items + month["totals"]["no_goods"]), (4360, month["totals"]["payout"]))
        self.assertEqual(self.fx.run({"fn": "state"})[0]["why"], "")
        i = self.fx.net["sitegiant"]["months"].index(month)
        for what, name, by in (("a payout without the lost parcel", "payout", -4360), ("no goods one cent off", "no_goods", 1)):
            with self.subTest(what):
                state = self.broken(lambda b: b["months"][i]["totals"].__setitem__(name, month["totals"][name] + by))[0]
                self.assertEqual((state["why"], state["on"]), ("refused", False))

    def test_only_an_order_that_is_not_listed_is_counted_from_the_sales_feed(self):
        calls = [{"fn": "top", "from": "2026-10-01", "to": "2026-10-31", "channels": ["marketplace"]}, {"fn": "view", "month": "2026-10", "channel": "Shopee"},
                 {"fn": "html", "month": "2026-10", "channel": "Shopee", "sel": {"tab": "items"}}, {"fn": "orders"}]
        before = self.fx.run(*calls)
        sold = [["CAP-ONE", "Made-up Cap", 2, 60.0, 20.0, -6.0, -9.0, 0]]
        self.fx.invoice("Shopee", "CANCELLED", "IV-CANCELLED", "2026-10-10", sold)
        listed = self.fx.run(*calls)
        self.assertEqual(listed[0]["total"], before[0]["total"], "AutoCount's invoice of a cancelled order is not a sale")
        self.assertEqual([(i["code"], i["units"], i["net"], i["fees"]) for i in listed[1]["items"]], [(i["code"], i["units"], i["net"], i["fees"]) for i in before[1]["items"]])
        self.assertEqual(listed[2], before[2], "and the page stays quiet about it")
        self.assertEqual([o["number"] for o in listed[3]].count("CANCELLED"), 1)
        self.fx.invoice("Shopee", "NOT-LISTED", "IV-NOT-LISTED", "2026-10-10", sold)
        more = self.fx.run(*calls)
        self.assertEqual((more[0]["total"]["units"] - before[0]["total"]["units"], more[0]["total"]["sales"] - before[0]["total"]["sales"]), (2, 5400), "60.00 less its voucher of 6.00")

    def test_a_month_that_is_not_the_version_1_figure(self):
        for by, why in ((5, ""), (6, "refused")):
            net = json.loads(json.dumps(self.fx.net))
            net["months"][0]["figure"][0] += by
            net["months"][0]["days"][0][1] += by
            state, v = self.fx.run({"fn": "state"}, {"fn": "view", "month": "2026-09", "channel": net["months"][0]["platform"]}, net=net)
            self.assertEqual(state["why"], why)
            if not why:
                self.assertEqual(sum(i["net"] for i in v["items"]), net["months"][0]["figure"][0], "the page's cents follow the weekly file's figure of the month")

    def test_without_the_key_the_sales_file_is_used_as_it_is(self):
        net = dict(self.fx.net)
        net.pop("sitegiant")
        self.assertEqual(self.fx.run({"fn": "state"}, net=net)[0], {"why": "absent", "on": False, "orders": 0, "same": True, "untouched": True})
        for channel in ("marketplace", "Shopee", "all"):
            page = self.fx.run({"fn": "html", "month": "2026-10", "channel": channel, "sel": {"tab": "items"}}, net=net)[0]
            self.assertIn("SiteGiant's figures per item are not in the weekly file yet.", page, channel + ": the page says whose fees it shows")
        self.assertTrue(self.fx.run({"fn": "state"})[0]["untouched"], "Home, Trend and Buying read the nightly file, which must not change under them")


class WhatTheToolWrites(unittest.TestCase):
    """Cases of the weekly file that its shape does not spell out, as the tool behind it writes them (#520 rows 1 and 96)."""

    OCT = {"month": "2026-10", "channel": "marketplace"}
    TOP = {"fn": "top", "from": "2026-10-01", "to": "2026-10-31", "channels": ["marketplace"]}

    def setUp(self):
        self.fx = MadeUp()

    def views(self, *more):
        """The two views and what is under their totals, of the fixture as it is now."""
        self.fx.net = self.fx.file(self.fx.orders)
        return self.fx.run(dict(self.OCT, fn="view"), self.TOP, dict(self.OCT, fn="html", sel={"tab": "items"}), dict(self.TOP, fn="topHtml", sel={}), {"fn": "state"}, *more)

    def test_an_order_that_waits_for_its_amounts_uses_autocounts_and_says_so(self):
        before = self.views()
        self.fx.invoice("Shopee", "WAITS", "IV-WAITS", "2026-10-12", [["CAP-ONE", "Made-up Cap", 1, 60.0, 0, -6.0, -9.0, 0]])
        after = self.views({"fn": "card", "number": "WAITS"})
        self.assertEqual((after[1]["total"]["units"] - before[1]["total"]["units"], after[1]["total"]["sales"] - before[1]["total"]["sales"]), (1, 5400))
        for page in after[2:4]:
            self.assertIn("1 new order still uses AutoCount's fees.", page)
        self.assertIn("SiteGiant has no amounts for this order yet, so the vouchers and fees are AutoCount's.", after[5])
        self.assertIn("No cost", after[5], "0 in AutoCount is a cost that is not known, not a free item")

    def test_a_cancelled_order_has_no_items_no_split_and_no_note(self):
        listed = [o for m in self.fx.net["sitegiant"]["months"] for o in m["orders"] if o[0] == "CANCELLED"]
        self.assertEqual(listed, [["CANCELLED", "2026-10-10", 0, 0, 0, "", "", []]])
        self.assertEqual(self.views()[4]["why"], "")

    def test_a_sale_without_an_invoice_yet_is_no_item_of_its_own(self):
        before = self.views()
        self.fx.orders.append(("Shopee", "NO-INVOICE", "2026-10-13", [["NOT IN AUTOCOUNT YET", 1, 0, 0, 10900, 0, 0, 1090, 0, 0, 0, 0, 0, None]]))
        items, top, page, top_page, state, card, claude = self.views({"fn": "card", "number": "NO-INVOICE"}, dict(self.OCT, fn="snapshot"))
        self.assertEqual(state["why"], "")
        self.assertEqual([i["code"] for i in items["items"]], [i["code"] for i in before[0]["items"]])
        self.assertEqual(top["total"], before[1]["total"], "both views leave it out, so they still agree")
        for h in (page, top_page):
            self.assertNotIn("NOT IN AUTOCOUNT YET", h)
            self.assertIn("Not in the total: S$150.00 sold without an item in AutoCount and S$40.00 paid for 1 order without goods", h, "50.00 on the placeholder item and 100.00 without an invoice")
        self.assertIn("NOT IN AUTOCOUNT YET", card)
        self.assertIn("No cost", card)
        self.assertNotIn("NOT IN AUTOCOUNT YET", json.dumps(claude["items"]))

    def test_no_list_of_goods_received_back_is_fine(self):
        self.views()
        self.fx.net["sitegiant"]["stock_receives_read_on"] = None
        self.assertEqual(self.fx.run({"fn": "state"}), [{"why": "", "on": True, "orders": self.fx.run({"fn": "state"})[0]["orders"], "same": False, "untouched": True}])

    def test_a_discount_can_be_a_small_plus(self):
        """A platform's rebate is part of the net sale but not of AutoCount's price."""
        self.fx.orders.append(("Lazada", "REBATE", "2026-10-14", [["ONLY-REBATE", 1, 0, 0, 10728, 172, 0, 1090, 0, 0, 0, 0, 0, 3000]]))
        items, top, _, _, state, card = self.views({"fn": "card", "number": "REBATE"})
        self.assertEqual(state["why"], "")
        got = next(i for i in items["items"] if i["code"] == "ONLY-REBATE")
        self.assertEqual((got["price"], got["discounts"], got["net"], got["cost"]), (9842, 158, 10000, 3000))
        self.assertEqual(round(got["margin"], 4), .7)
        self.assertEqual(next(k["sales"] for g in top["groups"] for p in g["products"] for k in p["skus"] if k["code"] == "ONLY-REBATE"), 10000)
        self.assertRegex(card, r"Bundles and vouchers</th><td[^>]*>1\.72</td>")


class WhatThePageSays(unittest.TestCase):
    """What is left out, what is an estimate, how old the figures are, and what is only partly known."""

    OCT, SEP = {"month": "2026-10", "channel": "marketplace"}, {"month": "2026-09", "channel": "marketplace"}
    AGE = "SiteGiant's figures were read on 9 Nov 2026"

    def setUp(self):
        self.fx = MadeUp()

    def both(self, ym="2026-10", channel="marketplace", net=None):
        """Items and brands, Top sellers and the notes of the two Ask Claude answers, for one month."""
        view, top = {"month": ym, "channel": channel}, {"from": ym + "-01", "to": SPAN[ym], "channels": [] if channel == "all" else ["marketplace"]}
        items, sellers, claude = self.fx.run(dict(view, fn="html", sel={"tab": "items"}), dict(top, fn="topHtml", sel={}), dict(view, fn="snapshot"), net=net)
        return items, sellers, " ".join(claude["notes"])

    def key(self, **change):
        net = json.loads(json.dumps(self.fx.net))
        for k, v in change.items():
            if v == "gone":
                net["sitegiant"].pop(k)
            else:
                net["sitegiant"][k] = v
        return net

    def test_lazadas_programme_fee_is_named_as_left_out(self):
        for said in self.both() + (self.fx.run({"fn": "guide"})[0].replace("&#39;", "'"),):
            self.assertRegex(said, r"[Aa]ds, campaign packages and Lazada's programme fee")
            self.assertIn("so it is not in the voucher and free shipping fees", said)
        items = self.both(channel="Shopee")[0]
        self.assertIn("<strong>Before ads and campaign packages.</strong> Those come off too in the marketplace cost file's net margin, so it is lower.", items, "Lazada is not in this view")

    def test_the_guide_says_what_is_exact_and_what_is_an_estimate(self):
        guide = self.fx.run({"fn": "guide"})[0]
        exact, estimate = re.search(r"Exact or estimate:</b>(.*?)Estimates:(.*?)</li>", guide, re.S).groups()
        for word in ("one item", "platform commission", "payment processing", "voucher and free shipping fees"):
            self.assertIn(word, exact)
        for word in ("affiliate", "corrections and small fees", "shipping", "our split"):
            self.assertIn(word, estimate)
        self.assertLessEqual(guide.count("<li>"), 5)

    def test_every_estimate_on_the_card_says_our_split(self):
        two = lambda n: [["JACKET-M", 1, 0, 0, 10900, -1000, 0, 900, 200, 300, 115, 200, 500, 6000], ["CAP-ONE", 1, 0, 0, 5450, -500, 0, 450, 100, 150, 115, 100, 250, 1500]]  # noqa: E731
        self.fx.orders += [("Shopee", "SPLIT-" + k, "2026-10-15", two(k)) for k in ("KNOWN", "OPEN", "UNKNOWN")]
        net = self.fx.file(self.fx.orders)
        for m in net["sitegiant"]["months"]:
            for o in m["orders"]:
                o[6] = {"SPLIT-OPEN": "open", "SPLIT-UNKNOWN": "item unknown"}.get(o[0], o[6])
        self.fx.invoice("Shopee", "TWO-NEW", "IV-TWO", "2026-10-16", [["CAP-ONE", "Made-up Cap", 1, 60.0, 20.0, -6.0, -9.0, 0], ["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0]])
        cards = self.fx.run(*[{"fn": "card", "number": n} for n in ("SPLIT-KNOWN", "SPLIT-OPEN", "SPLIT-UNKNOWN", "TWO-NEW", "PART-RETURN")], net=net)
        known, opened, unknown, new, one = [{k: how for k, how in re.findall(r'<th scope="row">([^<]*[^< ]) ?(?:<span.*?</span></span>)?</th>.*?<td class="how">([^<]*)</td>', c)} for c in cards]
        ours = lambda how: {k for k, v in how.items() if "our split" in v}  # noqa: E731
        phone = [{k.strip() for k, more in re.findall(r'<th scope="row">([^<]+)(.*?)</th>', c) if '<span class="phone">' in more and "(our split)" in more} for c in cards]
        self.assertEqual(phone, [ours(how) for how in (known, opened, unknown, new, one)], "the How column starts off a phone's screen, so the name says it too")
        self.assertEqual(ours(known), set(FEE_NAMES[3:]))
        for how in (opened, unknown):
            self.assertEqual(ours(how), {"Bundles and vouchers", *FEE_NAMES})
        self.assertEqual(ours(new), {"Fees"}, "AutoCount has one fee figure for the order")
        self.assertEqual(ours(one), set(), "one item: nothing is split")

    def test_the_day_of_the_figures_is_under_the_total(self):
        for said in self.both() + self.both(channel="all"):
            self.assertEqual(said.count(self.AGE + ", the list of goods received back on 9 Nov 2026."), 1)
        old = self.key(reports_read_on="2026-10-20", stock_receives_read_on="gone")
        for said in self.both(net=old):
            self.assertEqual(said.count("SiteGiant's figures were read on 20 Oct 2026."), 1)
            self.assertNotIn("goods received back", said, "a file without that day says nothing about it")
        mg = self.both(channel="mg")
        for said in self.both(ym="2026-08") + (mg[0], mg[2]):
            self.assertNotIn("were read on", said, "nothing here comes from SiteGiant")

    def test_the_list_of_goods_received_back_in_its_four_cases(self):
        """The weekly tool decides when the list is too old. The page shows its sentence and has no rule of its own."""
        day, none, tool = ", the list of goods received back on 1 Nov 2026.", "There is no list of goods received back, so returned goods count as lost until AutoCount has their credit note.", \
            "The list of goods received back is of 2026-11-01, more than 7 days before AutoCount's files. 2 returned pieces came back after that day, so their cost still counts. Read a new one from AutoCount"
        cases = {"a list with a warning": ({"stock_receives_read_on": "2026-11-01", "stock_receives_warning": tool}, (1, 1, 0)), "a list without": ({"stock_receives_read_on": "2026-11-01", "stock_receives_warning": ""}, (1, 0, 0)),
                 "no list": ({"stock_receives_read_on": None, "stock_receives_warning": ""}, (0, 0, 1)), "a file from before these fields": ({"stock_receives_read_on": "gone", "stock_receives_warning": "gone"}, (0, 0, 0)),
                 "a very old list the tool says nothing about": ({"stock_receives_read_on": "2026-11-01", "stock_receives_warning": "", "reports_read_on": "2026-12-31"}, (1, 0, 0))}
        for what, (fields, times) in cases.items():
            with self.subTest(what):
                for said in self.both(net=self.key(**fields)):
                    self.assertEqual((said.count(day), said.count(tool + "."), said.count(none)), times)
                    self.assertNotIn("days older", said)
                    self.assertEqual("goods received back" in said, any(times))
        self.assertNotIn(tool, self.both(ym="2026-08", net=self.key(**cases["a list with a warning"][0]))[0], "nothing here comes from SiteGiant")
        page, _, claude = self.both(net=self.key(stock_receives_warning="Older than <b>7</b> days."))
        self.assertIn('<p class="facts" data-keep>Older than &lt;b&gt;7&lt;/b&gt; days.</p>', page, "text on a line of its own, in plain sight, with one full stop")
        self.assertIn("Older than <b>7</b> days.", claude)
        for bad in ({"stock_receives_read_on": "last week"}, {"stock_receives_warning": 7}):
            self.assertEqual(self.fx.run({"fn": "state"}, net=self.key(**bad))[0]["why"], "refused", bad)

    def test_the_marketplace_total_ends_on_sitegiants(self):
        """What is in no row, added to the total on screen, gives the month above and the money SiteGiant paid."""
        whole = sum(m["figure"][0] for m in self.fx.net["months"] if m["month"] == "2026-10")
        view, page, top = self.fx.run(dict(self.OCT, fn="view"), dict(self.OCT, fn="html", sel={"tab": "items"}), {"fn": "topHtml", "from": "2026-10-01", "to": "2026-10-31", "channels": ["marketplace"], "sel": {}})
        paid = sum(o[2] - o[4] for m in self.fx.net["sitegiant"]["months"] if m["month"] == "2026-10" for o in m["orders"])
        cost = sum(i["cost"] or 0 for i in view["items"])
        said = [re.search(r"With them, SiteGiant's total is S\$([\d,.]+) net sale and S\$([\d,.]+) profit\. The money paid without goods counts in the profit only\.", h).groups() for h in (page, top)]
        self.assertEqual(said[0], said[1])
        net, profit = [round(float(x.replace(",", "")) * 100) for x in said[0]]
        self.assertEqual(net, whole)
        self.assertLessEqual(abs(profit - (paid / 1.09 - cost)), 3)
        self.fx.invoice("Shopee", "WAITS", "IV-WAITS", "2026-10-12", [["CAP-ONE", "Made-up Cap", 1, 60.0, 20.0, -6.0, -9.0, 0]])
        self.assertIn("With them, the total is S$", self.both()[0], "with an order that only AutoCount has it is not SiteGiant's")
        for said in self.both(channel="all"):
            self.assertNotIn("With them", said, "the total on screen has the other channels too")
            self.assertIn("Sold without an item in AutoCount: S$50.00.", said)
            self.assertIn("S$40.00 was paid for 1 order without goods", said)
        for said in self.both(ym="2026-09"):
            self.assertNotIn("Not in the total", said, "nothing is left out")

    def test_with_a_brand_or_a_search_no_line_ends_on_the_months_total(self):
        """The total on screen is then of the items picked alone."""
        month = {"from": "2026-10-01", "to": "2026-10-31", "channels": ["marketplace"]}
        picks = [dict(self.OCT, fn="html", sel=dict(sel, tab="items")) for sel in ({"brand": "ZZ BETA"}, {"query": "jacket"})] + [dict(month, fn="topHtml", query="jacket")]
        for said in self.fx.run(*picks):
            self.assertNotRegex(said, "With th(em|at), |Not in the total: ")
            self.assertIn("Sold without an item in AutoCount: S$50.00. It is in no row and not in the total.", said)
            self.assertIn("S$40.00 was paid for 1 order without goods, such as a lost parcel. It is not in the total.", said)
        for said in self.fx.run(dict(self.OCT, fn="html", sel={"tab": "brands", "brand": "ZZ BETA", "query": "jacket"}), dict(self.OCT, fn="html", sel={"tab": "items", "query": " "}), dict(month, fn="topHtml", query=" ")):
            self.assertIn("With them, SiteGiant's total is", said, "all brands, or an empty search: all of the month is in the total")

    def test_an_item_with_a_cost_on_only_some_sales_is_marked_on_its_row(self):
        self.fx.orders += [("Shopee", "HALF", "2026-10-15", [["CAP-ONE", 1, 0, 0, 1090, 0, 0, 100, 0, 0, 0, 0, 0, None], ["JACKET-M", 1, 0, 0, 10900, 0, 0, 100, 0, 0, 0, 0, 0, 4000]])]
        net, mark = self.fx.file(self.fx.orders), "no cost for S$10.00 of its sales, so its margin reads too high"
        items, top, card, claude, seller = self.fx.run(dict(self.OCT, fn="html", sel={"tab": "items"}), {"fn": "topHtml", "from": "2026-10-01", "to": "2026-10-31", "channels": ["marketplace"], "sel": {"open": {"g|CAPS": True}, "openP": {"g|CAPS|I|CAP-ONE": True}}},
                                                       {"fn": "card", "number": "HALF"}, dict(self.OCT, fn="snapshot"), {"fn": "topSnap", "from": "2026-10-01", "to": "2026-10-31", "channels": ["marketplace"]}, net=net)
        rows = re.findall(r'<tr class="item[^"]*" data-openi="([^"]+)".*?</tr>', items, re.S)
        marked = [c for c in rows if mark in re.search(r'data-openi="%s".*?</tr>' % re.escape(c), items, re.S).group(0)]
        self.assertEqual(marked, ["CAP-ONE"], "WARMER has no cost at all, so no margin")
        self.assertEqual([(kind, "WARMER" in t) for kind, t in re.findall(r'<tr class="(prod|sku)"(.*?)</tr>', top, re.S) if mark in t], [("prod", False), ("sku", False)], "the product and its size")
        self.assertIn("AutoCount has no cost for one or more of these items, so the order's margin reads too high.", card)
        self.assertEqual([i.get("sales_without_cost_sgd") for i in claude["items"] if i["item_code"] in ("CAP-ONE", "WARMER", "JACKET-M")].count(10), 1)
        self.assertIn('"sales_without_cost_sgd": 10', json.dumps(seller))

    def test_a_past_month_missing_from_the_file_is_not_called_new(self):
        net = self.key()
        net["sitegiant"]["months"] = [m for m in net["sitegiant"]["months"] if (m["platform"], m["month"]) != ("Lazada", "2026-10")]
        for said in self.both(net=net):
            self.assertNotIn("new order", said)
            self.assertRegex(said, r"2\d orders use AutoCount's vouchers and fees: SiteGiant's figures do not have Lazada of Oct 2026\.")
        self.assertIn("SiteGiant's figures do not have Lazada of Oct 2026, so the vouchers and fees are AutoCount's.", self.fx.run({"fn": "card", "number": "NO-COST"}, net=net)[0])
        self.assertIn("1 new order still uses AutoCount's fees.", self.both(ym="2026-11")[0])

    def test_a_weekly_file_that_is_not_there_says_so(self):
        items, _, claude = self.both(net="missing")
        for said in (items, claude):
            self.assertIn("The weekly file with SiteGiant's figures was not found. Shopee and Lazada use AutoCount's vouchers and fees until it is there.", said)
            self.assertNotIn("not in the weekly file yet", said)
        for said in self.both(net="failed")[::2]:
            self.assertIn("The weekly file with SiteGiant's figures could not be loaded. Shopee and Lazada use AutoCount's vouchers and fees until it is.", said)
        self.assertIn("Lazada bills that fee apart from its orders. All of these come off in the marketplace cost file's", items, "there is no such figure without SiteGiant's")

    def test_gst_comes_from_the_file(self):
        net = self.key(gst_percent=8)
        for m in net["months"]:
            month = next(b for b in net["sitegiant"]["months"] if (b["month"], b["platform"]) == (m["month"], m["platform"]))
            m["figure"][0] = round(month["totals"]["net_sale"] / 1.08)
            m["days"][0][1] = m["figure"][0]
        state, card, page = self.fx.run({"fn": "state"}, {"fn": "card", "number": "PART-RETURN"}, dict(self.OCT, fn="html", sel={"tab": "items"}), net=net)
        self.assertEqual(state["why"], "")
        self.assertIn("Divided by 1.08", card)
        self.assertIn("S$40.37 paid for 1 order without goods", page)

    def test_the_card_names_its_items(self):
        card = self.fx.run({"fn": "card", "number": "PART-RETURN"})[0]
        head = re.search(r"<thead>.*?</thead>", card, re.S).group(0)
        self.assertIn("JACKET-M", head)
        self.assertIn('<span class="name">Made-up Jacket M</span>', head)
        self.assertIn('<div class="phone"><p class="small muted" data-raw>JACKET-M: Made-up Jacket M</p></div>', card, "a phone has no room for names over narrow columns")


class ItemMarginPages(unittest.TestCase):
    """What the two views, the panel and the order card show."""
    OCT = {"from": "2026-10-01", "to": "2026-10-31"}
    ADS = "<strong>Before ads, campaign packages and Lazada's programme fee.</strong> Lazada bills that fee apart from its orders, so it is not in the voucher and free shipping fees. All of these come off in the marketplace cost file's net margin, so it is lower."
    ALL_COLUMNS = ["Item", "Units", "Price", "Returns", "Discounts", "Net sale", "Cost", "Margin before fees", *FEE_NAMES, "All fees", "Profit", "Margin after fees"]

    @classmethod
    def setUpClass(cls):
        cls.fx = MadeUp()

    def test_the_line_on_ads_and_the_guide_stand_once_in_both_views(self):
        calls = [dict(self.OCT, fn="topHtml", channels=c) for c in ([], ["marketplace"], ["mg_pos"])] + [{"fn": "html", "month": "2026-10", "channel": c, "sel": {"tab": t}} for t in ("items", "brands") for c in ("all", "marketplace", "mg")]
        for call, h in zip(calls, self.fx.run(*calls)):
            market = call.get("channel", call.get("channels")) not in ("mg", ["mg_pos"])
            self.assertEqual(h.count(self.ADS), int(market), call)
            self.assertEqual("Shopify's payment fees are not in it either." in h, call.get("channel") == "all" or call.get("channels") == [], call)
            self.assertEqual((h.count("How this is worked out"), h.count("<details class=\"how-t")), (1, 1), call)
            for t in re.findall(r"<table[^>]*>", h):
                self.assertTrue('data-box="itemGuide"' in t or "data-dressed" in t, t)

    def test_no_column_says_just_margin(self):
        calls = [dict(self.OCT, fn="topHtml", channels=c) for c in ([], ["marketplace"], ["mg_pos"])] + [{"fn": "html", "month": "2026-10", "channel": c, "sel": {"tab": t}} for t in ("items", "brands") for c in ("all", "marketplace", "mg")]
        for call, h in zip(calls, self.fx.run(*calls)):
            heads = [re.sub(r"<[^>]+>| [↑↓](?=<)", "", x) for x in re.findall(r"<th[ >].*?</th>", h)]
            self.assertTrue(any("argin before fees" in x for x in heads), call)
            self.assertEqual([x for x in heads if "argin" in x and "before fees" not in x and "after fees" not in x], [], call)

    def test_items_have_one_row_and_every_step_in_finances_order(self):
        both, one = self.fx.run(*[{"fn": "html", "month": "2026-10", "channel": c, "sel": {"tab": "items"}} for c in ("marketplace", "mg")])
        def heads(h, every=True):
            t = re.search(r'<table id="items".*?</thead>', h).group(0)
            return [re.sub(r"<[^>]+>| [↑↓](?=<)", "", x) for x in re.findall(r"<th[ >].*?</th>", t) if every or " px" not in x]
        self.assertEqual(heads(both), self.ALL_COLUMNS)
        self.assertEqual(heads(one), [c for c in self.ALL_COLUMNS[:8] if c not in ("Discounts",)] + ["Profit"], "a till has no discount lines and no fees")
        rows = re.findall(r'<tr class="item[^>]*>.*?</tr>', both)
        self.assertEqual(len(rows), 5)
        self.assertIn('data-xsub="Brand"', rows[0])
        for row in rows + re.findall(r'<tr class="total">.*?</tr>', both):
            self.assertEqual(len(re.findall(r"<td", row)), len(self.ALL_COLUMNS))
        self.assertEqual(heads(both, every=False), ["Item", "Units", "Net sale", "Profit", "Margin after fees"])

    def test_the_total_is_the_sum_of_the_rows_on_screen(self):
        num = lambda s: round(float(s.replace(",", "")) * 100)  # noqa: E731
        for sel in ({"tab": "items"}, {"tab": "items", "query": "jacket"}, {"tab": "items", "brand": "ZZ BETA"}):
            h = self.fx.run({"fn": "html", "month": "2026-10", "channel": "all", "sel": sel})[0]
            cells = [[re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td.*?</td>", r)] for r in re.findall(r'<tr class="(?:item|total)[^>]*>.*?</tr>', h)]
            net = self.ALL_COLUMNS.index("Net sale")
            self.assertEqual(sum(num(r[net]) for r in cells[:-1]), num(cells[-1][net]), sel)

    def test_goods_only_brought_back_have_no_price_and_no_discount(self):
        fx = MadeUp()
        fx.days["rows"].append([(date(2026, 11, 5) - date(2026, 8, 1)).days, 1, 2, -1, -5000, 500, -4500, -1500, 0, 0, 1, 4500, None])
        cap = fx.run({"fn": "view", "month": "2026-11", "channel": "shopify"})[0]["items"][0]
        self.assertEqual((cap["units"], cap["price"], cap["discounts"], cap["returns"], cap["net"]), (-1, 0, 0, -4500, -4500))

    def test_what_claude_reads_stays_within_one_answer(self):
        """A month holds hundreds of items with a dozen figures each; an answer over 31,000 bytes is refused whole."""
        few, many = self.fx.run({"fn": "snapshot", "month": "2026-10", "channel": "all"}, {"fn": "snapshot", "month": "2026-10", "channel": "all", "times": 100})
        self.assertEqual(few["items_listed"], "5 of 5 shown (5 items for this month and channel)")
        self.assertLess(len(json.dumps(many)), 30000)
        self.assertGreater(len(many["items"]), 20)
        self.assertEqual(many["items_listed"], "%d of 500 shown (5 items for this month and channel)" % len(many["items"]))

    def test_no_cost_is_no_margin_and_not_zero(self):
        h, top, snap = self.fx.run({"fn": "html", "month": "2026-10", "channel": "Lazada", "sel": {"tab": "items", "query": "warmer"}},
                                   dict(self.OCT, fn="topHtml", channels=["marketplace"], sel={"open": {"g|CAPS": True}}), {"fn": "snapshot", "month": "2026-10", "channel": "Lazada"})
        row = re.search(r'<tr class="item[^>]*>.*?</tr>', h).group(0)
        self.assertEqual(row.count("No cost"), 4, "cost, both margins and the profit")
        self.assertNotIn("%", re.sub(r"<[^>]+>", "", row))
        product = next(r for r in re.findall(r'<tr class="prod[^>]*>.*?</tr>', top) if "Warmer" in r)
        self.assertEqual(product.count("No cost"), 2)
        for x in (h, top):
            self.assertIn("No cost in AutoCount for 1 item, S$10.00 of sales: WARMER.", x)
        warmer = next(i for i in snap["items"] if i["item_code"] == "WARMER")
        self.assertEqual((warmer["cost_sgd"], warmer["margin_before_fees_pct"], warmer["margin_after_fees_pct"]), ("no cost in AutoCount",) * 3)

    def test_what_is_not_in_the_rows_is_said_once_under_them(self):
        calls = [dict(self.OCT, fn="topHtml"), {"fn": "html", "month": "2026-10", "channel": "all", "sel": {"tab": "items"}}, {"fn": "html", "month": "2026-10", "channel": "mg", "sel": {"tab": "items"}},
                 {"fn": "html", "month": "2026-11", "channel": "Shopee", "sel": {"tab": "items"}}, {"fn": "html", "month": "2026-08", "channel": "Shopee", "sel": {"tab": "items"}}]
        top, items, mg, nov, aug = self.fx.run(*calls)
        for h in (top, items):
            self.assertEqual(h.count("Sold without an item in AutoCount: S$50.00. It is in no row and not in the total."), 1)
            self.assertEqual(h.count("S$40.00 was paid for 1 order without goods, such as a lost parcel. It is not in the total."), 1)
            self.assertNotIn(">Default Item", h)
        self.assertNotIn("without an item", mg)
        self.assertIn("1 new order still uses AutoCount's fees.", nov)
        self.assertIn("1 order from before Sep 2026 uses AutoCount's vouchers and fees: SiteGiant's figures start there.", aug)

    def test_a_channel_without_fees_shows_a_dash(self):
        h = self.fx.run({"fn": "html", "month": "2026-10", "channel": "all", "sel": {"tab": "items", "open": "JACKET-L"}})[0]
        steps = re.search(r'<table[^>]*data-tkey="itemSteps".*?</table>', h).group(0)
        self.assertEqual(re.findall(r"<th(?: [^>]*)?>(.*?)</th>", steps.split("</thead>")[0]), ["", "Shopee", "Lazada", "MG store", "Total"], "a channel without a sale is left out")
        for name in ("Discounts", "Platform commission", "All fees"):
            cells = [re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td.*?</td>", re.search(r"<tr[^>]*><th[^>]*>%s</th>.*?</tr>" % name, steps).group(0))]
            self.assertEqual(cells[2], "-", name)
            self.assertNotEqual(cells[0], "-", name)

    def test_the_panel_is_the_same_in_both_views(self):
        a, b = self.fx.run({"fn": "html", "month": "2026-10", "channel": "marketplace", "sel": {"tab": "items", "open": "CAP-ONE"}},
                           dict(self.OCT, fn="topHtml", channels=["marketplace"], sel={"open": {"g|CAPS": True}, "openP": {"g|CAPS|I|CAP-ONE": True}}))
        for key in ("itemSteps", "itemOrders"):
            got = [re.search(r'<table[^>]*data-tkey="%s".*?</table>' % key, h) for h in (a, b)]
            self.assertTrue(all(got), key)
            self.assertEqual(got[0].group(0), got[1].group(0))
        self.assertEqual(len(re.findall(r'<tr class="ord"', a)), 10, "the latest ten first")
        order = b.index('class="prod"'), b.index('class="sku"'), b.index("itemSteps"), b.index("itemOrders")
        self.assertEqual(list(order), sorted(order), "its sizes, its steps, its orders")

    def test_the_panel_opens_an_order_card(self):
        orders = self.fx.run({"fn": "orders"})[0]
        pick = next(o for o in orders if o["day"][:7] == "2026-10" and len(o["lines"]) > 1)
        h = self.fx.run({"fn": "html", "month": "2026-10", "channel": "marketplace", "sel": {"tab": "items", "open": pick["lines"][0]["code"], "order": pick["i"]}}, all_=["ord|" + pick["lines"][0]["code"]])[0]
        self.assertEqual(h.count('data-tkey="orderCard"'), 1)
        self.assertIn(pick["number"], h)

    def test_the_card_of_an_order_from_the_platforms_own_file_names_that_file(self):
        """#520 row 235: such an order has every line of SiteGiant's, and the name of its file in place of SiteGiant's."""
        fx = MadeUp()
        fx.orders.append(("Shopee", "OLD-AUGUST", "2026-08-20", [["CAP-ONE", 2, 1, 0, 6540, -654, -3270, 300, 100, 90, 0, 0, 0, 2000]]))
        fx.net = fx.file(fx.orders)
        next(m for m in fx.net["months"] if m["month"] == "2026-08")["source"] = "Shopee's income file"
        orders, card, other = fx.run({"fn": "orders"}, {"fn": "card", "number": "OLD-AUGUST"}, {"fn": "card", "number": "PART-RETURN"})
        self.assertEqual([o["source"] for o in orders if o["number"] == "OLD-AUGUST"], ["Shopee's income file"])
        for part in ("With GST, as Shopee&#39;s income file shows it", "Payout in Shopee&#39;s income file"):
            self.assertIn(part, card.replace("'", "&#39;"))
        self.assertNotIn("SiteGiant", card)
        self.assertIn("With GST, as SiteGiant shows it", other)

    def came_back(self, *orders, payout=0):
        """August from Lazada's own file, with `orders` that came back whole and that AutoCount never had: (number, units, cents with GST)."""
        fx = MadeUp()
        fx.orders.append(("Lazada", "OWN-SOLD", "2026-08-20", [["CAP-ONE", 1, 0, 0, 3270, 0, 0, 150, 50, 45, 0, 0, 0, 1000]]))
        fx.net = fx.file(fx.orders)
        next(m for m in fx.net["months"] if (m["month"], m["platform"]) == ("2026-08", "Lazada"))["source"] = "Lazada's income report"
        month = next(m for m in fx.net["sitegiant"]["months"] if (m["month"], m["platform"]) == ("2026-08", "Lazada"))
        for i, (number, *_) in enumerate(orders):
            paid = 0 if i else payout
            month["orders"].append([number, "2026-08-21", paid, 0, 0, "AutoCount never had this order", "", []])
            month["totals"]["payout"] += paid
            month["totals"]["no_goods"] += paid
        month["without_item"] = [list(o) for o in orders]
        return fx

    def test_orders_that_came_back_whole_without_an_item_are_told_with_their_amount(self):
        """#520 row 235: the platform's file has their units and returns, and no row can show them."""
        fx = self.came_back(("OWN-BACK-1", 3, 10900), ("OWN-BACK-2", 1, 5450), payout=-1635)
        page, picked, card, plain = fx.run({"fn": "html", "month": "2026-08", "channel": "Lazada", "sel": {"tab": "items"}},
                                          {"fn": "html", "month": "2026-08", "channel": "Lazada", "sel": {"tab": "items", "query": "cap"}},
                                          {"fn": "card", "number": "OWN-BACK-1"}, {"fn": "card", "number": "OWN-BACK-2"})
        said = "2 orders came back whole and AutoCount never had them: 4 units, S$150.00 sold and the same returned. No item has them, so the units and returns in the rows are without them."
        for h in (page, picked):
            self.assertEqual(h.count(said), 1)
            self.assertNotIn("such as a lost parcel", h)
        self.assertIn('<p class="facts" data-keep>Not in the total: S$15.00 charged for 1 order that came back whole.</p>', page)
        self.assertIn("<p>With that, the total is S$30.00 net sale and S$2.75 profit. What orders that came back whole were charged counts in the profit only.</p>", page)
        self.assertIn("S$15.00 was charged for 1 order that came back whole. It is not in the total.", picked)
        self.assertIn("Sold and came back whole: 3 units, S$109.00 with GST, and the same went back. Lazada charged S$16.35 with GST for it.", card)
        self.assertIn("Sold and came back whole: 1 unit, S$54.50 with GST, and the same went back.", plain)
        for h in (card, plain):
            self.assertIn("AutoCount never had this order", h)
            self.assertNotIn("Cancelled", h)
            self.assertNotIn("without goods", h)

    def test_units_that_the_platform_does_not_say_are_left_out_and_never_nothing(self):
        fx = self.came_back(("OWN-BACK-1", None, 10900), ("OWN-BACK-2", 1, 5450))
        page, card = fx.run({"fn": "html", "month": "2026-08", "channel": "Lazada", "sel": {"tab": "items"}}, {"fn": "card", "number": "OWN-BACK-1"})
        self.assertIn("2 orders came back whole and AutoCount never had them: S$150.00 sold and the same returned.", page)
        self.assertIn("Sold and came back whole: S$109.00 with GST", card)

    def test_an_order_that_was_paid_for_did_not_come_back(self):
        fx = self.came_back(("OWN-BACK-1", 1, 5450), payout=4000)
        self.assertIn("could not be used, because they do not add up", fx.run({"fn": "html", "month": "2026-10", "channel": "Lazada", "sel": {"tab": "items"}})[0])

    def test_such_an_order_must_be_in_the_month_and_have_no_items(self):
        for wrong in (["NOT-THERE", 1, 100], ["OWN-SOLD", 1, 100], ["OWN-BACK-1", 0, 100], ["OWN-BACK-1", 1, 0], ["OWN-BACK-1", 1, 100.5]):
            with self.subTest(wrong):
                fx = self.came_back(("OWN-BACK-1", 1, 5450))
                next(m for m in fx.net["sitegiant"]["months"] if m.get("without_item"))["without_item"] = [wrong]
                self.assertIn("SiteGiant's figures per item could not be used, because they do not add up.", fx.run({"fn": "html", "month": "2026-10", "channel": "Lazada", "sel": {"tab": "items"}})[0].replace("&#39;", "'"))

    def test_the_order_card_adds_up_and_says_how(self):
        orders = self.fx.run({"fn": "orders"})[0]
        pick = next(o for o in orders if o["source"] == "SiteGiant" and len(o["lines"]) == 3 and o["figures"]["total"]["affiliate"])
        h, one, cancelled, lost, new = self.fx.run(*[{"fn": "card", "number": n} for n in (pick["number"], "PART-RETURN", "CANCELLED", "LOST-PARCEL", "NEW-ORDER")])
        rows = {re.sub(r"<span.*|<[^>]+>", "", n).strip(): [re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td.*?</td>", cells)] for n, cells in re.findall(r"<tr[^>]*>(<th scope.*?</th>)(.*?)</tr>", h)}
        num = lambda s: round(float(s.replace(",", "")) * 100)  # noqa: E731
        for name in ("Price", "Net sale", "Payout", "Net sale without GST", "Fees without GST", "Cost", "Profit"):
            self.assertEqual(sum(num(c) for c in rows[name][:3]), num(rows[name][3]), name)
        self.assertEqual(num(rows["Payout"][3]), pick["payout"])
        self.assertEqual(num(rows["Net sale"][3]) - num(rows["Payout"][3]), -sum(num(rows[n][3]) for n in FEE_NAMES if n in rows))
        self.assertEqual((rows["Shipping we paid"][4], rows["Affiliate commission"][4], rows["Platform commission"][4]), ("Per piece, our split", "By net sale, our split", "By net sale"))
        self.assertNotIn("our split", one)
        self.assertIn("Cancelled, without money.", cancelled)
        self.assertIn("Paid for a lost parcel", lost)
        self.assertIn("S$43.60", lost)
        self.assertIn("SiteGiant has no amounts for this order yet, so the vouchers and fees are AutoCount's.", new)

    def test_an_order_is_found_in_every_month_by_its_number_or_document(self):
        """Order lookup (#292 row 131): an order SiteGiant's figures cover shows its card once, any other AutoCount's documents."""
        def found(query):
            return self.fx.run({"fn": "find", "query": query})[0]
        card = [["SiteGiant", "PART-RETURN", "2026-10"]]
        self.assertEqual(found("part-ret"), card)
        self.assertEqual(found("iv-part"), card)
        self.assertEqual(found("cancelled"), [["SiteGiant", "CANCELLED", "2026-10"]], "AutoCount never had it")
        self.assertEqual(found(" "), [])
        self.assertEqual({x[0] for x in found("OLD-AUGUST")}, {"AutoCount"})
        self.assertEqual(found("cn-old")[0][:2], ["AutoCount", "OLD-AUGUST"])
        own = next(o["order_id"] for m in self.fx.feed["months"] for o in m["orders"] if o["mp_order_id"] == "PART-RETURN")
        self.assertIn(card[0], found(own), "AutoCount's own order ID finds the card too")
        got = found("a")
        self.assertGreater(len(got), 5)
        self.assertEqual([x[2] for x in got], sorted([x[2] for x in got], reverse=True), "newest month first")

    def test_the_number_typed_in_full_comes_first(self):
        self.fx.invoice("Shopee", "OLD-AUGUST-2", "IV-LONGER", "2026-11-12", [["CAP-ONE", "Made-up Cap", 1, 60.0, 20.0, -6.0, -9.0, 0]])
        got = self.fx.run({"fn": "find", "query": "old-august"})[0]
        self.assertEqual((got[0][1], got[-1][1]), ("OLD-AUGUST", "OLD-AUGUST-2"), "older, but typed in full")

    def test_ask_claude_gets_the_steps_and_never_an_order_number(self):
        items, top = self.fx.run({"fn": "snapshot", "month": "2026-10", "channel": "all"}, dict(self.OCT, fn="topSnap"))
        jacket = next(i for i in items["items"] if i["item_code"] == "JACKET-M")
        self.assertLess(jacket["platform_commission_sgd"], 0)
        self.assertEqual(set(jacket["net_sale_by_channel_sgd"]), {"Shopee", "Lazada", "Wholesale"})
        self.assertIn("Before ads, campaign packages and Lazada's programme fee.", " ".join(items["notes"]))
        text = json.dumps([items, top])
        for o in self.fx.orders:
            self.assertNotIn(o[1], text)
        for word in ("IV-", "CN-", "NEW-ORDER", "LOST-PARCEL", "OLD-AUGUST"):
            self.assertNotIn(word, text)

    def test_names_and_numbers_from_the_files_stay_words(self):
        bad = '<img src=x onerror=1>"&'
        fx = MadeUp()
        for i, r in enumerate(fx.days["items"]):
            fx.days["items"][i] = [r[0], bad, bad + r[2], bad + r[3], r[4]]
        o = fx.net["sitegiant"]["months"][0]["orders"][0]
        o[0], o[5], code = bad, bad, o[7][0][0]
        calls = [{"fn": "card", "number": bad}, {"fn": "html", "month": "2026-09", "channel": "marketplace", "sel": {"tab": "items", "open": code}},
                 {"fn": "topHtml", "from": "2026-09-01", "to": "2026-09-30", "sel": {"open": {"g|" + bad + "JACKETS": True}, "openP": {"g|" + bad + "JACKETS|I|JACKET-M": True}}}]
        for call, h in zip(calls, fx.run(*calls, all_=["ord|" + code])):
            self.assertNotIn("<img", h, call)
            self.assertIn("&lt;img src=x onerror=1&gt;", h, call)

    def test_every_table_lines_up(self):
        calls = [{"fn": "html", "month": ym, "channel": c, "sel": {"tab": t, "open": "CAP-ONE"}} for ym in SPAN for c in ("all", "marketplace", "Shopee", "shopify", "jbm", "wholesale") for t in ("items", "brands")]
        calls += [dict(self.OCT, fn="topHtml", channels=c, sel={"open": {"g|CAPS": True}, "openP": {"g|CAPS|I|CAP-ONE": True}}) for c in ([], ["marketplace"], ["shopify"])]
        for call, h in zip(calls, self.fx.run(*calls)):
            self.assertNotRegex(h, r"undefined|NaN|>null<|\[object", str(call))
            tables, inner = [], re.compile(r"<table(?:(?!<table).)*?</table>", re.S)
            while inner.search(h):       # a table inside a row is counted on its own
                tables += inner.findall(h)
                h = inner.sub("", h)
            self.assertTrue(tables, call)
            for t in tables:
                n = len(re.findall(r"<th[ >]", t.split("</thead>")[0]))
                for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t.split("<tbody>")[1], re.S):
                    wide = sum(int(x) for x in re.findall(r'colspan="(\d+)"', row))
                    self.assertEqual(len(re.findall(r"<t[dh][ >]", row)) - len(re.findall(r"colspan", row)) + wide, n, "%s %s" % (call, row[:200]))


class AllOrders(MadeUp):
    """The same made-up files with every channel's orders: the per-item rows are the sums of these documents, as the job writes them.

    By hand in it: a Shopify order with a credit note of the same day that gives its discount back, and one of the next month;
    one item on two receipts of a day; an exchange on one receipt; two customer groups; a credit without goods."""
    #       day, channel, type, number, Shopify order, customer group, lines [item, units, gross, discount, cost]
    DOCS = [("2026-10-12", 1, "IV", "IV-2610-0901", "#90001", None, [(2, 2, 10000, -1000, 3000), (0, 1, 30000, -3000, 9000)]),
            ("2026-10-12", 1, "CN", "CN-2610-0902", "#90001", None, [(2, -1, -5000, 500, -1500)]),
            ("2026-11-04", 1, "CN", "CN-2611-0903", "#90001", None, [(0, -1, -30000, 3000, -9000)]),
            ("2026-10-13", 1, "IV", "IV-2610-0904", "", None, [(2, 1, 5000, 0, 1500)]),
            ("2026-10-13", 2, "POS", "ZZ01-000011", "", None, [(2, 1, 5000, 0, 1501), (3, 2, 3000, 0, 900)]),
            ("2026-10-13", 2, "POS", "ZZ01-000012", "", None, [(2, 1, 4500, -500, 1500)]),
            ("2026-10-14", 3, "POS", "ZZ02-000021", "", None, [(3, -1, -1500, 0, -450), (2, 1, 5000, 0, 1500)]),
            ("2026-10-15", 4, "IV", "IV-2610-0905", "", 0, [(0, 5, 60000, 0, 30000)]),
            ("2026-10-15", 4, "IV", "IV-2610-0906", "", 1, [(0, 2, 24000, 0, 12000)]),
            ("2026-10-16", 1, "CN", "CN-2610-0907", "", None, []),
            ("2026-11-09", 2, "POS", "ZZ01-000099", "", None, [(2, 1, 5000, 0, 1500)])]

    def __init__(self):
        super().__init__()
        self.days["rows"] = [r for r in self.days["rows"] if r[1] == 0]
        self.documents(self.DOCS)
        self.full = None

    def documents(self, docs):
        """The nightly file of these documents, and their sums in the per-item file."""
        start, cells = date.fromisoformat(self.days["data_from"]), {}
        file = {k: self.days[k] for k in ("as_of_local", "data_from", "data_to", "channels")}
        file.update(schema="xb.ac2.sales_order_lines", version=1, items=[i[0] for i in self.ITEMS], document_fields=["day", "channel", "doc_type", "doc_no", "shopify_order", "customer_group", "lines"],
                    line_fields=["item", "units", "gross", "discount", "net_sale", "cost"], documents=[])
        for iso, channel, kind, number, shop, group, lines in docs:
            day = (date.fromisoformat(iso) - start).days
            file["documents"].append([day, channel, kind, number, shop, group, [[i, u, g, d, g + d, c] for i, u, g, d, c in lines]])
            for i, u, g, d, c in lines:
                t = cells.setdefault((day, channel, i, group), [0] * 7)
                for n, v in enumerate((u, g, d, g + d, c, -u if u < 0 else 0, -(g + d) if u < 0 else 0)):
                    t[n] += v
        self.docs = file
        self.days["rows"] += [[day, channel, i, *t[:5], 0, 0, *t[5:], group] for (day, channel, i, group), t in cells.items()]

    def run(self, *calls, net=None, all_=(), docs=True):
        return item_run(self.days, self.feed, self.net if net is None else net, list(calls), all_, self.docs if docs is True else docs, self.full)


OTHERS = {"shopify": "Shopify", "mg": "MG store", "jbm": "JBM store", "wholesale": "Wholesale", "key_account": "Key account"}
LOADING, MISSING, FAILED = {"on": False, "why": "loading"}, {"on": False, "why": "missing"}, {"on": False, "why": "failed", "ref": "HUB-TEST-1"}


def words(h):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h))).strip()


class OrdersOfEveryChannel(unittest.TestCase):
    """#520 slice 2: the orders of Shopify, the stores, wholesale and Metro behind an item, and in Order lookup."""
    MONTHS = {"2026-10": "2026-10-31", "2026-11": "2026-11-10"}
    FIGURES = ("units", "price", "discounts", "returns", "net", "cost", "profitAfterFees")

    @classmethod
    def setUpClass(cls):
        cls.fx = AllOrders()

    def panel(self, h, key="itemOrders"):
        return re.search(r'<table[^>]*data-tkey="%s".*?</table>' % key, h, re.S)

    def test_the_orders_behind_an_item_are_its_figures_to_the_cent(self):
        checked = 0
        for ym, last in self.MONTHS.items():
            orders, whole, *views = self.fx.run({"fn": "others", "from": ym + "-01", "to": last}, {"fn": "view", "month": ym, "channel": "all"}, *[{"fn": "view", "month": ym, "channel": p} for p in OTHERS])
            for part, v in zip(OTHERS, views):
                want = {i["code"]: [i[k] or 0 for k in self.FIGURES] for i in v["items"]}
                got = {}
                for o in orders:
                    if o["part"] == part:
                        for line in o["figures"]["lines"]:
                            t = got.setdefault(line["code"], [0] * len(self.FIGURES))
                            got[line["code"]] = [a + (line[k] or 0) for a, k in zip(t, self.FIGURES)]
                self.assertEqual(got, want, (ym, part))
                for i in whole["items"]:
                    if part in i["by"]:
                        self.assertEqual([i["by"][part][k] or 0 for k in self.FIGURES], want[i["code"]], (ym, part, i["code"]))
                checked += len(want)
        self.assertGreater(checked, 9)

    def together(self, v):
        """Price and discounts as one figure, wherever a view has them."""
        if isinstance(v, dict) and "price" in v and "discounts" in v:
            v["price"], v["discounts"] = None, (v["price"] or 0) + (v["discounts"] or 0)
        for x in v.values() if isinstance(v, dict) else v if isinstance(v, list) else ():
            self.together(x)

    def test_the_file_changes_no_figure_but_a_returns_own_discount(self):
        """The item file cannot tell a discount given back from one given; the documents can. Everything else stays to the cent."""
        for ym in self.MONTHS:
            for channel in ("all", "shopify", "mg", "jbm", "wholesale"):
                call = {"fn": "view", "month": ym, "channel": channel}
                before, after = self.fx.run(call, docs=None)[0], self.fx.run(call)[0]
                if ym == "2026-10" and channel in ("all", "shopify"):
                    b, a = (next(i for i in v["items"] if i["code"] == "CAP-ONE") for v in (before, after))
                    self.assertEqual((a["price"] - b["price"], a["discounts"] - b["discounts"]), (500, -500))
                for v in (before, after):
                    self.together(v)
                self.assertEqual(before, after, (ym, channel))

    def test_the_panel_lists_every_channels_orders_the_latest_first(self):
        a, b = self.fx.run({"fn": "html", "month": "2026-10", "channel": "all", "sel": {"tab": "items", "open": "CAP-ONE"}},
                           {"fn": "topHtml", "from": "2026-10-01", "to": "2026-10-31", "sel": {"open": {"g|CAPS": True}, "openP": {"g|CAPS|I|CAP-ONE": True}}}, all_=["ord|CAP-ONE", "ord|top|I|CAP-ONE"])
        self.assertEqual(self.panel(a).group(0), self.panel(b).group(0), "the same in both views")
        rows = [words(r) for r in re.findall(r'<tr class="ord".*?</tr>', self.panel(a).group(0))]
        self.assertIn("<h4>Orders</h4>", a)
        for said in ("#90001 Shopify", "ZZ01-000011 MG store", "ZZ01-000012 MG store", "ZZ02-000021 JBM store", "SHOPEE-2026-10"):
            self.assertEqual(len([r for r in rows if said in r]) >= 1, True, said)
        self.assertRegex(next(r for r in rows if "#90001" in r), r"^12 Oct 2026 .*1 returned 1 45\.00 30\.00 66\.7%$")
        days = [int(r.split()[0]) for r in rows]
        self.assertEqual(days, sorted(days, reverse=True))

    def test_a_shop_alone_calls_its_margin_as_the_table_does(self):
        h = self.fx.run({"fn": "html", "month": "2026-10", "channel": "mg", "sel": {"tab": "items", "open": "CAP-ONE"}})[0]
        self.assertEqual([words(x) for x in re.findall(r"<th[ >].*?</th>", self.panel(h).group(0))], ["Day", "Order", "Units", "Net sale", "Profit", "Margin before fees"])

    def test_an_order_opens_with_what_the_days_on_screen_hold_of_it(self):
        """The credit note of November is in November's figures, so October's card leaves it out and says so."""
        orders = self.fx.run({"fn": "others"})[0]
        at = next(o["id"] for o in orders if o["number"] == "#90001")
        oct_, nov, whole = self.fx.run({"fn": "html", "month": "2026-10", "channel": "shopify", "sel": {"tab": "items", "open": "JACKET-M", "order": at}}, {"fn": "html", "month": "2026-11", "channel": "shopify", "sel": {"tab": "items", "open": "JACKET-M", "order": at}},
                                       {"fn": "other", "number": "#90001"})
        card = lambda h: {re.sub(r"<[^>]+>", "", n): [words(c) for c in re.findall(r"<td.*?</td>", cells)] for n, cells in re.findall(r"<tr[^>]*>(<th scope.*?</th>)(.*?)</tr>", self.panel(h, "orderCard").group(0))}  # noqa: E731
        self.assertEqual(card(oct_)["Net sale"][:3], ["45.00", "270.00", "315.00"])
        self.assertIn("Not in the days on screen: CN-2611-0903 (credit note), 4 Nov 2026.", words(oct_))
        self.assertEqual(card(nov)["Net sale"][:1], ["-270.00"])
        self.assertIn("Not in the days on screen: IV-2610-0901, 12 Oct 2026; CN-2610-0902 (credit note), 12 Oct 2026.", words(nov))
        full = card(whole)
        self.assertEqual({k: v[:3] for k, v in full.items()}, {"Price": ["100.00", "300.00", "400.00"], "Discounts": ["-10.00", "-30.00", "-40.00"], "Returns": ["-45.00", "-270.00", "-315.00"], "Net sale": ["45.00", "0.00", "45.00"],
                                                               "Cost": ["-15.00", "0.00", "-15.00"], "Profit": ["30.00", "0.00", "30.00"], "Margin before fees": ["66.7%", "n/a", "66.7%"]})
        self.assertIn("Order #90001 Shopify", words(whole))
        self.assertIn("AutoCount: IV-2610-0901, 12 Oct 2026; CN-2610-0902 (credit note), 12 Oct 2026; CN-2611-0903 (credit note), 4 Nov 2026.", words(whole))
        self.assertNotIn("Not in the days", whole)

    def test_a_receipt_and_an_invoice_are_called_what_they_are(self):
        till, metro, empty = self.fx.run(*[{"fn": "other", "number": n} for n in ("ZZ02-000021", "IV-2610-0906", "CN-2610-0907")])
        self.assertIn("Receipt ZZ02-000021 JBM store \u00b7 14 Oct 2026", words(till))
        self.assertIn("Invoice IV-2610-0906 Key account", words(metro))
        self.assertIn("Credit note CN-2610-0907 Shopify", words(empty))
        self.assertIn("No item on it, for example a credit of a discount only.", words(empty))
        self.assertNotIn("Discounts", till, "a till has no discount lines")
        for h in (till, metro, empty):
            self.assertNotIn("AutoCount: ", h, "its number is in the title already")

    def test_order_lookup_finds_every_channel(self):
        def found(q):
            return self.fx.run({"fn": "find", "query": q})[0]
        shop = [["Other", "#90001", "2026-10"]]
        for q in ("#90001", "90001", " 9000", "iv-2610-0901", "CN-2611-0903"):
            self.assertEqual(found(q), shop, q)
        self.assertEqual(found("zz01-00001"), [["Other", "ZZ01-000011", "2026-10"], ["Other", "ZZ01-000012", "2026-10"]])
        self.assertEqual(found("IV-2610-0906"), [["Other", "IV-2610-0906", "2026-10"]])
        self.assertEqual(found("part-ret"), [["SiteGiant", "PART-RETURN", "2026-10"]])
        self.assertEqual({x[0] for x in found("old-august")}, {"AutoCount"})
        self.assertEqual({x[0] for x in found("iv-")}, {"Other", "SiteGiant", "AutoCount"})

    def test_the_whole_number_comes_before_a_longer_one(self):
        fx = AllOrders()
        fx.days["rows"] = [r for r in fx.days["rows"] if r[1] == 0]
        fx.documents(fx.DOCS + [("2026-11-09", 1, "IV", "IV-2611-0999", "#900011", None, [(2, 1, 100, 0, 50)])])
        self.assertEqual([x[1] for x in fx.run({"fn": "find", "query": "90001"})[0]], ["#90001", "#900011"])

    def test_a_number_that_only_autocount_uses_inside_does_not_come_first(self):
        """#520 row 169: AutoCount's own order ID can be a Shopify order's number. Here a newer and a same-month marketplace order have it."""
        fx = AllOrders()
        for m in fx.feed["months"]:
            for o in m["orders"]:
                if o["mp_order_id"] in ("NEW-ORDER", "PART-RETURN"):
                    o["order_id"] = "90001"
        plain, sign = fx.run({"fn": "find", "query": "90001"}, {"fn": "find", "query": "#90001"})
        self.assertEqual(plain[0], ["Other", "#90001", "2026-10"])
        self.assertEqual(plain[1:], [["AutoCount", "NEW-ORDER", "2026-11"], ["SiteGiant", "PART-RETURN", "2026-10"]], "still found, after it")
        self.assertEqual(sign, [["Other", "#90001", "2026-10"]])

    def test_the_id_on_an_order_card_brings_that_order_among_the_cards(self):
        """#520 row 172: the card of an order that only AutoCount has is headed with AutoCount's own ID, and the page shows 20 cards."""
        fx = AllOrders()
        next(o for m in fx.feed["months"] for o in m["orders"] if o["mp_order_id"] == "OLD-AUGUST")["order_id"] = "90001"
        longer = ["261190001%02d" % i for i in range(25)]
        for i, number in enumerate(longer):
            fx.invoice("Lazada", number, "IV-LONG-%02d" % i, "2026-11-12", [["CAP-ONE", "Made-up Cap", 1, 60.0, 20.0, -6.0, -9.0, 0]])
        got = [x[1] for x in fx.run({"fn": "find", "query": "90001"})[0]]
        self.assertEqual(got[:2], ["#90001", "OLD-AUGUST"], "after the order whose own number it is, before the longer numbers")
        self.assertEqual(sorted(got[2:]), longer)

    def test_without_the_file_the_page_is_as_before_and_says_so_in_one_line(self):
        calls = [{"fn": "html", "month": "2026-10", "channel": c, "sel": {"tab": "items", "open": "CAP-ONE"}} for c in ("all", "shopify")] + [{"fn": "topHtml", "from": "2026-10-01", "to": "2026-10-31", "sel": {"open": {"g|CAPS": True}, "openP": {"g|CAPS|I|CAP-ONE": True}}}]
        plain = self.fx.run(*calls, docs=None)
        for docs, line in ((LOADING, "Shopify, store and wholesale orders are still loading."), (MISSING, "Shopify, store and wholesale orders are not here yet: their nightly file is not in the folder."),
                           (FAILED, "Shopify, store and wholesale orders could not be read. No sales figure is affected. Press Reload; if this stays, tell the owner: HUB-TEST-1.")):
            for call, was, h in zip(calls, plain, self.fx.run(*calls, docs=docs)):
                self.assertEqual(words(h).count(line), 1, call)
                self.assertEqual(h.replace(html.escape(line, quote=False), "").replace(html.escape(line), ""), was.replace("Shopify, store and wholesale orders are still loading.", ""), call)
        shopee, none = self.fx.run({"fn": "html", "month": "2026-10", "channel": "marketplace", "sel": {"tab": "items", "open": "CAP-ONE"}}, {"fn": "html", "month": "2026-10", "channel": "Lazada", "sel": {"tab": "items", "open": "WARMER"}}, docs=MISSING)
        for h in (shopee, none):
            self.assertNotIn("Shopify, store", h, "only where such an order is missing")

    def test_without_sitegiant_the_other_channels_orders_still_show(self):
        fx = AllOrders()
        next(r for r in fx.days["rows"] if r[:3] == [69, 0, 4])[2] = 2      # Shopee sold the cap too
        net = {k: v for k, v in fx.net.items() if k != "sitegiant"}
        h, mg = fx.run({"fn": "html", "month": "2026-10", "channel": "all", "sel": {"tab": "items", "open": "CAP-ONE"}}, {"fn": "html", "month": "2026-10", "channel": "mg", "sel": {"tab": "items", "open": "CAP-ONE"}}, net=net)
        self.assertIn("ZZ01-000011", h)
        self.assertIn("Shopee and Lazada orders are in Order lookup only.", h)
        self.assertNotIn("Order lookup only", mg)

    def test_an_order_of_the_unfinished_day_is_in_order_lookup_only(self):
        fx = AllOrders()
        fx.days.update(data_to="2026-11-11")
        fx.days["rows"] = [r for r in fx.days["rows"] if r[1] == 0]
        fx.documents(fx.DOCS + [("2026-11-11", 2, "POS", "ZZ01-000200", "", None, [(2, 3, 15000, 0, 4500)])])
        fx.full = json.loads(json.dumps(fx.days))
        last = (date(2026, 11, 11) - date(2026, 8, 1)).days
        fx.days.update(data_to="2026-11-10", rows=[r for r in fx.days["rows"] if r[0] < last])
        got, h, file = fx.run({"fn": "find", "query": "zz01-000200"}, {"fn": "html", "month": "2026-11", "channel": "mg", "sel": {"tab": "items", "open": "CAP-ONE"}}, {"fn": "file", "month": "2026-11", "channel": "mg", "table": "items"})
        self.assertEqual(got, [["Other", "ZZ01-000200", "2026-11"]])
        self.assertNotIn("ZZ01-000200", h)
        self.assertNotIn("ZZ01-000200", json.dumps(file))
        self.assertIn("ZZ01-000099", h)

    def test_the_excel_file_has_every_order_and_the_same_total(self):
        money = lambda s: 0 if s in ("No cost", "-") else round(float(s.replace(",", "")) * 100)  # noqa: E731
        for channel in ("all", "shopify", "mg", "wholesale"):
            f, v = self.fx.run({"fn": "file", "month": "2026-10", "channel": channel, "table": "items"}, {"fn": "view", "month": "2026-10", "channel": channel})
            o = f["orders"]
            at = {c["label"]: i for i, c in enumerate(o["columns"])}
            for name, key in (("Price", "price"), ("Discounts", "discounts"), ("Returns", "returns"), ("Net sale", "net"), ("Cost", "cost"), ("Profit", "profitAfterFees")):
                want = sum(i[key] or 0 for i in v["items"])
                if (name, channel) == ("Profit", "all"):
                    want = sum(i["net"] - (i["cost"] or 0) + (i["fees"] or 0) for i in v["items"])
                self.assertEqual(money(o["rows"][-1][at[name]]), want, (channel, name))
                self.assertEqual(sum(money(r[at[name]]) for r in o["rows"][:-1] if name != "Profit" or r[at[name]] != "No cost"), want if (name, channel) != ("Profit", "all") else sum(i["profitAfterFees"] or 0 for i in v["items"]), (channel, name))
            self.assertEqual(o["notes"], [])
        rows = [[r[at_] for at_ in (0, 1, 2, 3)] + r[-3:] for r in self.fx.run({"fn": "file", "month": "2026-10", "channel": "shopify", "table": "items"})[0]["orders"]["rows"]]
        self.assertIn(["12 Oct 2026", "#90001", "Shopify", "CAP-ONE", "AutoCount", "IV-2610-0901", ""], rows)
        self.assertIn(["12 Oct 2026", "#90001", "Shopify", "CAP-ONE", "AutoCount", "CN-2610-0902", "1 returned"], rows)
        missing = self.fx.run({"fn": "file", "month": "2026-10", "channel": "all", "table": "items"}, docs=MISSING)[0]["orders"]
        self.assertEqual(missing["notes"], ["Shopify, store and wholesale orders are not here yet: their nightly file is not in the folder."])

    def test_ask_claude_never_gets_an_order_number(self):
        text = json.dumps(self.fx.run({"fn": "snapshot", "month": "2026-10", "channel": "all"}, {"fn": "snapshot", "month": "2026-10", "channel": "shopify"}, {"fn": "topSnap", "from": "2026-10-01", "to": "2026-10-31"}))
        for d in self.fx.DOCS:
            self.assertNotIn(d[3], text)
        for word in ("90001", "IV-", "CN-", "ZZ0"):
            self.assertNotIn(word, text)

    def test_what_the_file_says_stays_words(self):
        bad = '<img src=x onerror=1>"&'
        fx = AllOrders()
        fx.docs["documents"][4][3] = bad
        fx.days["customer_groups"][1]["label"] = bad
        calls = [{"fn": "other", "number": bad}, {"fn": "html", "month": "2026-10", "channel": "all", "sel": {"tab": "items", "open": "SOCK-S"}}, {"fn": "other", "number": "IV-2610-0906"}]
        for call, h in zip(calls, fx.run(*calls, all_=["ord|SOCK-S"])):
            self.assertNotIn("<img", h, call)
            self.assertIn("&lt;img src=x onerror=1&gt;", h, call)

    def test_every_table_lines_up(self):
        orders = self.fx.run({"fn": "others"})[0]
        calls = [{"fn": "other", "number": o["number"]} for o in orders] + [{"fn": "html", "month": ym, "channel": c, "sel": {"tab": "items", "open": "CAP-ONE"}} for ym in self.MONTHS for c in ("all", *OTHERS)]
        for call, h in zip(calls, self.fx.run(*calls)):
            self.assertNotRegex(h, r"undefined|NaN|>null<|\[object", str(call))
            for t in re.findall(r'<table class="in.*?</table>', h, re.S):
                n = len(re.findall(r"<th[ >]", t.split("</thead>")[0]))
                for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t.split("<tbody>")[1], re.S):
                    wide = sum(int(x) for x in re.findall(r'colspan="(\d+)"', row))
                    self.assertEqual(len(re.findall(r"<t[dh][ >]", row)) - len(re.findall(r"colspan", row)) + wide, n, "%s %s" % (call, row[:200]))


class Guide(unittest.TestCase):
    """The words' example is worked out by the same rule as the page."""

    def test_the_example_is_what_the_rule_gives(self):
        fx = MadeUp()
        rows = [["JACKET-M", 1, 0, 0, 21800, -6104, 0, 2224, 514, 855, 115, 0, 872, 6000], ["CAP-ONE", 1, 0, 0, 5450, -1526, 0, 556, 128, 214, 115, 0, 218, 1500]]
        net = fx.file([("Shopee", "EXAMPLE1", "2026-10-05", rows)])
        # The very order of the agreement between the page and the tool that writes the file (#520 plan, section 10).
        self.assertEqual(net["sitegiant"]["months"], [{"month": "2026-10", "platform": "Shopee", "totals": {"payout": 13809, "net_sale": 19620, "not_in_payout": 0, "no_goods": 0},
                                                       "orders": [["EXAMPLE1", "2026-10-05", 13809, 19620, 0, "", "exact", rows]]}])
        orders, guide = fx.run({"fn": "orders"}, {"fn": "guide"}, net=net)
        o = next(o for o in orders if o["number"] == "EXAMPLE1")
        cols = o["figures"]["lines"] + [o["figures"]["total"]]
        gst = [l["gst"] for l in o["lines"]] + [{k: sum(l["gst"][k] for l in o["lines"]) for k in o["lines"][0]["gst"]}]
        both = lambda *names: [sum(g[n] for n in names) for g in gst]  # noqa: E731
        want = {"Price": both("price"), "Bundle 10%, then voucher": both("discounts"), "Net sale": both("price", "discounts", "returns"),
                **{name: [-x for x in both(k)] for name, k in zip(FEE_NAMES, ("commission", "payment", "programme", "shipping", "affiliate"))},
                "Payout from SiteGiant": [a - b for a, b in zip(both("price", "discounts", "returns"), both(*FEES))], "Without GST": [c["net"] + c["fees"] for c in cols], "Cost": [-c["cost"] for c in cols], "Profit": [c["profitAfterFees"] for c in cols]}
        shown = {re.sub(r"<[^>]+>", "", n): [re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td.*?</td>", r)] for n, r in re.findall(r"<tr[^>]*>(<th scope.*?</th>)(.*?)</tr>", guide)}
        for name, cents in want.items():
            self.assertEqual([round(float(x.replace(",", "")) * 100) for x in shown.pop(name)], cents, name)
        (name, margins), = shown.items()
        self.assertEqual((name, margins), ("Margin after fees", ["%.1f%%" % (c["marginAfterFees"] * 100) for c in cols]))
        self.assertIn("144.00, 36.00 and 180.00", guide)
        self.assertEqual([c["net"] for c in cols], [14400, 3600, 18000])


if __name__ == "__main__":
    unittest.main()
