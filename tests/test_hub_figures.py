"""Offline tests for the one set of figures behind every money page of the Hub (dashboards/hub/hub_figures.js, #520 slice 3).

Node runs the real modules in the page's own order: the finished days are cut, the weekly file is read, and one call gives
the figures of Home, Trend, the Marketplace report, Ask Claude, Top sellers and Items and brands. Made-up files only; no
network. A missing Node fails the tests.
"""

import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from tests.test_hub_brands import FEES, MadeUp, ex_gst  # noqa: E402

RETURNS = "A Shopee or Lazada return is taken off on the day of its order, so more of them can still come, most of all for the newest month."
DRIVER = r"""
const D = process.argv[1], hub = (n) => require(D + '/hub/' + n + '.js'), TS = require(D + '/sales_margin_desk/top_sellers.js');
const HM = hub('hub_metrics'), FD = hub('hub_finished'), HN = hub('hub_marketplace'), HB = hub('hub_brands'), HF = hub('hub_figures'), RV = hub('hub_report_view');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), cut = FD.cut(job.feed, job.days), given = JSON.stringify(cut);
  const net = job.net, read = net === 'missing' ? { block: null, why: 'missing', detail: '' } : HN.items(net, HN.parse(net));
  const own = { model: HM.parseItemDays(cut.days), feed: job.real ? HM.parseMarginFeed(cut.feed) : null };
  const f = HF.of({ days: cut.days, raw: cut.feed, model: own.model, feed: own.feed, read, index: null }), day = HM.dayNum;
  const view = (month, channel) => HB.view({ model: f.model, rows: f.rows, shared: f.sg, catalogue: f.cat, raw: f.raw, month, channel, compare: true });
  const span = (ym) => { const p = HM.monthPeriod(f.model, ym); return { from: p.from, to: p.to }; };
  const out = job.calls.map((c) => {
    try {
      switch (c.fn) {
        case 'state': return { on: f.sg.on, why: f.sg.why, keep: f.keep, own: f.raw === cut.feed && f.model === own.model && f.feed === own.feed, untouched: JSON.stringify(cut) === given };
        case 'raw': return f.raw.months.find((m) => m.month === c.month) || null;
        case 'months': return f.raw.months.map((m) => m.month);
        case 'feed': return f.feed.months.find((m) => m.month === c.month);
        case 'view': return view(c.month, c.channel);
        case 'tiles': return HM.homeTiles(f.model, f.feed, c.sel);
        case 'summary': return HM.homeSummary(f.model, f.feed, c.sel);
        case 'table': return HM.channelGroupTable(f.model, c.month);
        case 'top': return TS.buildView(f.ts, null, { from: day(c.from), to: day(c.to), channels: ['marketplace'], groupBy: 'category', query: '' }).total;
        case 'trend': return TS.trendRows(f.raw, c.platform);
        case 'ask': return TS.feedTabSnapshot(f.raw, 'overview', { month: c.month, platform: c.platform || 'all' });
        case 'report': return HM.reportTables(HM.monthlyReport(f.feed, c.month, { model: f.model, basis: HF.basis(f, { spans: [span(c.month)], channels: ['esales'] }) }));
        case 'page': return RV.make({ esc: String, howBox: (h) => '<how>' + [].concat(h).join('|') + '</how>', dayOf: String, timeOf: String, refCode: String, split: require(D + '/shared/xb_charts.js').split }).html({ view: HM.reportTables(HM.monthlyReport(f.feed, c.month, { model: f.model, basis: HF.basis(f, { spans: [span(c.month)], channels: ['esales'] }) })), old: c.old || null, list: c.old ? [c.old] : [], asOf: 'NIGHT', readOn: f.sg.readOn, own: f.raw.months.find((m) => m.month === c.month).own_files, moved: {}, ready: true, canRead: true, trouble: '' }).join(' ');
        case 'late': return HM.homeAlerts({ feed: f.feed, month: c.month, marketplaceSold: true, targetPace: null, speed: null, stock: null, files: HF.weeklyFile(f), now: c.now }).find((a) => a.kind === 'files');
        case 'basis': return HF.basis(f, { spans: c.months.map(span), channels: c.channels || [] });
        case 'line': return HF.lineHtml(HF.basis(f, { spans: c.months.map(span), channels: c.channels || [] }), (t) => t.replace(/'/g, '&#39;'));
        case 'alerts': return HM.homeAlerts({ feed: f.feed, month: c.month, marketplaceSold: true, targetPace: null, speed: null, stock: null, files: null, now: '2026-11-11T03:00:00+08:00' });
        case 'attention': return HM.homeAttention(HM.homeAlerts({ feed: f.feed, month: c.month, marketplaceSold: true, targetPace: null, speed: null, stock: null, files: null, now: '2026-11-11T03:00:00+08:00' }));
      }
    } catch (e) { return { error: e.code || String(e), detail: String(e.stack) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""
SHOP, LAZ = "Shopee", "Lazada"
MONTHS = ("2026-08", "2026-09", "2026-10", "2026-11")
NEW_FEES = "Fees not split yet"
NAMES = {"commission": "Platform commission", "payment": "Payment processing", "programme": "Voucher and free shipping fees", "shipping": "Shipping we paid", "affiliate": "Affiliate commission", "other": "Corrections and small fees"}


def run(days, feed, net, *calls, real=False):
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps({"days": days, "feed": feed, "net": net, "calls": calls, "real": real}),
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2500:])
    out = json.loads(p.stdout)
    for call, got in zip(calls, out):
        if isinstance(got, dict) and "error" in got:
            raise AssertionError("%s: %s" % (call, got["detail"]))
    return out


def cents(v):
    return round(v * 100)


class Files(MadeUp):
    """The made-up files of test_hub_brands, with what the sales builder also writes about each month."""

    def __init__(self):
        super().__init__()
        self.feed.update({"schema": "xb.ac2.sales_margin_feed", "version": 1, "as_of_local": "2026-11-11T03:00:00", "built_at": "2026-11-11T03:05:00", "data_from": "2026-08-01", "data_to": "2026-11-10"})
        for m in self.feed["months"]:
            m.update({"label": "%s 2026" % {"08": "Aug", "09": "Sep", "10": "Oct", "11": "Nov"}[m["month"][5:]], "workbooks": {"margin": "A.xlsx", "expenses": "B.xlsx"}, "held_orders": {}, "issues": {"no_fee_orders": [{"platform": SHOP, "value": 1}], "unallocated": []}, "changed_since_final": None,
                      "status": {p: {"state": "final", "final_since": "2026-12-10", "reason": "", "restated": [{"detected_at": "2026-12-12"}]} for p in (SHOP, LAZ)}})

    def confirm(self, month, platform):
        """Every order of the month has its last word, as the weekly tool writes it."""
        m = next(m for m in self.net["months"] if (m["month"], m["platform"]) == (month, platform))
        m["figure"][1] = m["days"][0][2] = "Confirmed"
        m["open"] = 0
        for o in m["orders"]:
            o[3], o[5] = "Confirmed", ""

    def drop(self, month, platform):
        """A past month that is not in SiteGiant's part."""
        keep = lambda m: (m["month"], m["platform"]) != (month, platform)  # noqa: E731
        self.net["sitegiant"]["months"] = [m for m in self.net["sitegiant"]["months"] if keep(m)]

    OWN = {SHOP: "Shopee's income file", LAZ: "Lazada's income report"}

    def from_own_files(self):
        """August from the platforms' own files, as marketplace_own_files.py writes it, all of it Confirmed. OLD-AUGUST is in Shopee's file."""
        self.orders += [(SHOP, "OLD-AUGUST", "2026-08-20", [["CAP-ONE", 2, 1, 0, 6540, -654, -3270, 300, 100, 90, 0, 0, 0, 2000]]),
                        (LAZ, "OWN-LAZADA", "2026-08-21", [["SOCK-S", 1, 0, 0, 1090, 0, 0, 109, 0, 0, 0, 0, 0, 400], ["CAP-ONE", 1, 0, 0, 2180, 0, 0, 218, 0, 0, 0, 0, 0, 900]])]
        self.invoice(LAZ, "OWN-LAZADA", "IV-OWN", "2026-08-21", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, 0, -2.5, 0]])
        self.net = self.file(self.orders)
        for platform, source in self.OWN.items():
            self.confirm("2026-08", platform)
            next(m for m in self.net["months"] if (m["month"], m["platform"]) == ("2026-08", platform))["source"] = source
        return self

    def get(self, *calls, net=None):
        return run(self.days, self.feed, self.net if net is None else net, *calls)


class OneFigureOnEveryPage(unittest.TestCase):
    """Home, Trend, the Marketplace report and Ask Claude have the figures of Items and brands, to the cent."""

    @classmethod
    def setUpClass(cls):
        cls.fx = Files()

    def test_sale_cost_fees_and_margin_are_the_same_everywhere(self):
        calls = []
        for ym in MONTHS:
            calls += [{"fn": "view", "month": ym, "channel": p} for p in (SHOP, LAZ)]
            calls += [{"fn": "raw", "month": ym}, {"fn": "tiles", "sel": {"month": ym, "channels": ["esales"]}}, {"fn": "report", "month": ym}, {"fn": "ask", "month": ym}]
        got = iter(self.fx.get(*calls))
        for ym in MONTHS:
            whole = [0, 0, 0]
            shopee, lazada, raw, tiles, report, ask = (next(got) for _ in range(6))
            rows = {r["id"]: r["cells"] for r in next(t for t in report["tables"] if t["key"] == "summary")["rows"]}
            for i, (p, v) in enumerate(((SHOP, shopee), (LAZ, lazada))):
                t, off = v["parts"][0]["total"], v["facts"]["noItem"]
                want = [t["net"] + v["offItem"] + off["net"], t["cost"] or 0, (t["fees"] or 0) + off["fees"]]
                have = [cents(raw["platforms"][p][k]) for k in ("sales", "cost", "fees")]
                self.assertEqual(have, want, (ym, p))
                self.assertEqual(ask["month_summary"][i]["sales_sgd"], want[0] / 100)
                self.assertEqual([rows[k][i] for k in ("sales", "expenses", "profit_after_fees")], ["{:,.2f}".format(c / 100) for c in (want[0], want[2], want[0] - want[1] + want[2])], (ym, p))
                whole = [a + b for a, b in zip(whole, want)]
            tile = {t["key"]: t for t in tiles["tiles"]}
            self.assertEqual([tile["net_sales"]["cents"], tile["fees"]["cents"], tile["margin_after_fees"]["cents"]], [whole[0], whole[2], whole[0] - whole[1] + whole[2]], ym)
            self.assertEqual(cents(raw["whole"]["sales"]), whole[0])
            self.assertAlmostEqual(raw["whole"]["margin_after_fees"], (whole[0] - whole[1] + whole[2]) / whole[0], 5)
            self.assertEqual(next(r for r in ask["trend_by_month"] if r["month"] == raw["label"])["sales_sgd"], whole[0] / 100)

    def test_a_month_is_its_marketplace_net_sales_figure(self):
        for m, raw in zip(self.fx.net["months"], self.fx.get(*[{"fn": "raw", "month": m["month"]} for m in self.fx.net["months"]])):
            self.assertEqual(cents(raw["platforms"][m["platform"]]["sales"]), m["figure"][0], (m["month"], m["platform"]))

    def test_autocounts_own_marketplace_rows_are_gone_and_other_channels_are_untouched(self):
        t = self.fx.get({"fn": "table", "month": "2026-09"})[0]
        by = {r["key"]: r["totals"]["sales"] for r in t["rows"]}
        self.assertEqual(by["shopify"], 38000)
        self.assertEqual(by["esales"], sum(m["figure"][0] for m in self.fx.net["months"] if m["month"] == "2026-09"), "not the 9,999.99 of the nightly file")

    def test_orders_are_counted_on_the_day_they_were_placed(self):
        aug, sep, tiles = self.fx.get({"fn": "raw", "month": "2026-08"}, {"fn": "raw", "month": "2026-10"}, {"fn": "tiles", "sel": {"month": "2026-10", "channels": ["esales"]}})
        self.assertEqual(aug["platforms"][SHOP]["orders"], 1, "its credit note of September makes no second order")
        self.assertEqual((sep["platforms"][SHOP]["orders"], sep["platforms"][LAZ]["orders"]), (26, 27), "25 each and the one-offs; the cancelled order and the lost parcel sold nothing")
        self.assertEqual(next(t for t in tiles["tiles"] if t["key"] == "orders")["count"], 53)

    def test_the_running_month_compares_the_same_days_of_one_set_of_rows(self):
        tiles, table = self.fx.get({"fn": "tiles", "sel": {"month": "2026-11", "channels": ["esales"]}}, {"fn": "table", "month": "2026-11"})
        sales = tiles["tiles"][0]
        self.assertEqual(sales["prior"]["label"], "1 Oct 2026 to 10 Oct 2026")
        before = [o for o in self.fx.net["sitegiant"]["months"] if o["month"] == "2026-10"]
        near = sum(o[3] for m in before for o in m["orders"] if o[1] <= "2026-10-10") / 1.09
        self.assertLess(abs(sales["prior"]["thenCents"] - near), 60, "SiteGiant's orders of 1 to 10 October, without GST")
        self.assertEqual(next(r for r in table["rows"] if r["key"] == "esales")["then"], sales["prior"]["thenCents"])


class FeeLines(unittest.TestCase):
    def setUp(self):
        self.fx = Files()

    def lines(self, ym, key="fee_items", **kw):
        return {r["name"]: r["by_platform"] for r in self.fx.get({"fn": "raw", "month": ym}, **kw)[0][key]}

    def test_sitegiants_six_kinds_add_up_to_the_month(self):
        got, views = self.lines("2026-10"), self.fx.get(*[{"fn": "view", "month": "2026-10", "channel": p} for p in (SHOP, LAZ)])
        self.assertLessEqual(set(got), {NAMES[k] for k in FEES})
        for p, v in zip((SHOP, LAZ), views):
            block = next(m for m in self.fx.net["sitegiant"]["months"] if (m["month"], m["platform"]) == ("2026-10", p))
            for i, k in enumerate(FEES):
                self.assertLess(abs(cents(got.get(NAMES[k], {}).get(p, 0)) + sum(l[7 + i] for o in block["orders"] for l in o[7]) / 1.09), 60, (p, k))
            self.assertEqual(sum(cents(x.get(p, 0)) for x in got.values()), v["parts"][0]["total"]["fees"] + v["facts"]["noItem"]["fees"])

    def test_a_new_orders_fees_have_a_line_of_their_own(self):
        self.fx.invoice(SHOP, "LATE-ONE", "IV-LATE-ONE", "2026-10-20", [["CAP-ONE", "Made-up Cap", 1, 60.0, 20.0, -6.0, -9.0, 0]])
        self.assertEqual(self.lines("2026-10")[NEW_FEES], {SHOP: -9, LAZ: 0}, "AutoCount does not say which kind they are")
        self.assertEqual(self.lines("2026-10", "discount_items")["New orders"], {SHOP: -6, LAZ: 0})
        self.assertEqual(self.lines("2026-11"), {"Fee": {SHOP: -2.5, LAZ: 0}}, "a month with new orders only is AutoCount's, line for line")

    def test_a_month_without_sitegiant_keeps_autocounts_own_lines(self):
        self.assertEqual(self.lines("2026-08"), {"Fee": {SHOP: -4.5, LAZ: 0}}, "9.00 less the 4.50 given back")
        self.assertEqual(self.lines("2026-08", "discount_items"), {"Voucher": {SHOP: -3, LAZ: 0}})

    def test_vouchers_are_one_line_and_returns_are_not_among_them(self):
        got = self.lines("2026-10", "discount_items")
        self.assertEqual(list(got), ["Vouchers and discounts"])
        block = next(m for m in self.fx.net["sitegiant"]["months"] if (m["month"], m["platform"]) == ("2026-10", SHOP))
        self.assertLess(abs(cents(got["Vouchers and discounts"][SHOP]) - sum(l[5] for o in block["orders"] for l in o[7]) / 1.09), 60)


class MonthsWithoutSiteGiant(unittest.TestCase):
    def setUp(self):
        self.fx = Files()

    def test_one_line_says_whose_figures_a_month_has(self):
        def line(*months, channels=("esales",)):
            return self.fx.get({"fn": "basis", "months": months, "channels": list(channels)})[0]["line"]
        self.assertEqual(line("2026-10"), "Before ads, campaign packages and Lazada's programme fee.", "nothing to add for a month it holds")
        self.assertEqual(line("2026-08"), "Before ads, campaign packages and Lazada's programme fee. 1 order from before Sep 2026 uses AutoCount's vouchers and fees: SiteGiant's figures start there.")
        self.assertEqual(line("2026-11"), "Before ads, campaign packages and Lazada's programme fee. 1 new order still uses AutoCount's fees.")
        self.assertEqual(line("2026-11", "2026-08"), "Before ads, campaign packages and Lazada's programme fee. 1 new order still uses AutoCount's fees. 1 order from before Sep 2026 uses AutoCount's vouchers and fees: SiteGiant's figures start there.",
                         "a figure and the month it is compared with")
        self.assertEqual(line("2026-08", channels=("jbm", "mg")), "", "no Shopee, Lazada or Shopify in the figures, so nothing to say")
        self.assertEqual(line("2026-08", channels=("shopify", "mg")), "The nightly check against Shopify is not in the folder. Shopify uses AutoCount's sales until it is.", "test_hub_shopify.py has the other cases")

    def test_the_line_as_the_page_draws_it(self):
        shown, none = self.fx.get({"fn": "line", "months": ["2026-11"], "channels": ["esales"]}, {"fn": "line", "months": ["2026-11"], "channels": ["mg"]})
        self.assertEqual(shown, '<p class="facts" data-basis><strong>Before ads, campaign packages and Lazada&#39;s programme fee.</strong> 1 new order still uses AutoCount&#39;s fees.</p>')
        self.assertEqual(none, "")

    def test_a_past_month_missing_from_the_file_keeps_autocounts_figures(self):
        self.fx.drop("2026-10", LAZ)
        raw, basis = self.fx.get({"fn": "raw", "month": "2026-10"}, {"fn": "basis", "months": ["2026-10"]})
        orders = [o for o in self.fx.feed["months"][2]["orders"] if o["platform"] == LAZ]
        want = sum(p[3] + p[5] for o in orders for d in o["documents"] for p in d["products"])
        self.assertAlmostEqual(raw["platforms"][LAZ]["sales"], want, 2)
        self.assertIn("SiteGiant's figures do not have Lazada of Oct 2026.", basis["line"])
        self.assertEqual({r["name"] for r in raw["fee_items"] if r["by_platform"][LAZ]}, {"Fee"})
        self.assertEqual((raw["status"][LAZ]["final_since"], raw["status"][SHOP]["final_since"]), ("2026-12-10", ""), "each platform has the word of whoever gave its figures")

    def test_the_details_say_what_the_total_holds(self):
        more = " ".join(self.fx.get({"fn": "basis", "months": ["2026-10"]})[0]["more"])
        for part in ("SiteGiant's figures were read on 9 Nov 2026", "No cost in AutoCount for 1 item, S$10.00 of sales: WARMER.", "S$50.00 was sold without an item in AutoCount. It is in these figures, and in no row of Items and brands.",
                     "S$40.00 was paid for 1 order without goods, such as a lost parcel. It is not in these figures."):
            self.assertIn(part, more)
        self.assertNotIn("Not in the total", more)

    def test_the_details_say_that_more_returns_can_still_come(self):
        """#520 row 156: the newest month reads a little too well while its returns are still to come."""
        shown, against, before, other = (" ".join(b["more"]) for b in self.fx.get({"fn": "basis", "months": ["2026-10"]}, {"fn": "basis", "months": ["2026-08", "2026-10"]}, {"fn": "basis", "months": ["2026-08"]}, {"fn": "basis", "months": ["2026-10"], "channels": ["mg"]}))
        self.assertEqual(shown.count(RETURNS), 1)
        self.assertEqual(against.count(RETURNS), 1, "SiteGiant's month is only compared with")
        self.assertNotIn(RETURNS, before, "nothing of SiteGiant's in August")
        self.assertNotIn(RETURNS, other, "no Shopee or Lazada in the figures")
        old = {k: v for k, v in self.fx.net.items() if k != "sitegiant"}
        for net in (old, "missing"):
            self.assertNotIn(RETURNS, " ".join(self.fx.get({"fn": "basis", "months": ["2026-10"]}, net=net)[0]["more"]), "AutoCount's figures altogether")

    def test_a_month_only_sitegiant_has_is_there(self):
        """On the first days of a month the sales feed may not have the month yet."""
        self.fx.feed["months"] = self.fx.feed["months"][:3]
        net = self.fx.file(self.fx.orders + [(SHOP, "FIRST", "2026-11-02", [["SOCK-S", 1, 0, 0, 1090, 0, 0, 109, 0, 0, 0, 0, 0, 400]])])
        months, raw, tiles, ask = self.fx.get({"fn": "months"}, {"fn": "raw", "month": "2026-11"}, {"fn": "tiles", "sel": {"month": "2026-11", "channels": ["esales"]}}, {"fn": "ask", "month": "2026-11"}, net=net)
        self.assertEqual(months, list(MONTHS))
        self.assertEqual((raw["platforms"][SHOP]["sales"], raw["platforms"][LAZ]["sales"], raw["label"]), (10, 0, "Nov 2026"))
        self.assertEqual((raw["status"][SHOP]["state"], raw["status"][LAZ]["state"]), ("provisional", "provisional"))
        self.assertEqual(tiles["tiles"][0]["cents"], 1000)
        self.assertEqual(ask["month_summary"][1]["status_reasons"], ["no sales yet"])


class AMonthFromThePlatformsOwnFiles(unittest.TestCase):
    """#520 row 235: August 2026. The weekly file names the source of the month, and the pages only pass that name on."""
    NAMED = "Aug 2026 is from Shopee's income file and Lazada's income report, because SiteGiant does not have that month."

    @classmethod
    def setUpClass(cls):
        cls.before, cls.fx = Files(), Files().from_own_files()

    def test_the_figures_are_the_files_and_no_other_month_moves(self):
        raw, view = self.fx.get({"fn": "raw", "month": "2026-08"}, {"fn": "view", "month": "2026-08", "channel": "marketplace"})
        self.assertEqual({p: (cents(raw["platforms"][p]["sales"]), cents(raw["platforms"][p]["fees"]), cents(raw["platforms"][p]["cost"])) for p in (SHOP, LAZ)},
                         {SHOP: (2400, -450, 2000), LAZ: (3000, -300, 1300)})
        self.assertEqual({i["code"]: (i["net"], i["units"]) for i in view["items"]}, {"CAP-ONE": (4400, 2), "SOCK-S": (1000, 1)})
        self.assertEqual([raw["status"][p]["state"] for p in (SHOP, LAZ)], ["final", "final"])
        self.assertEqual({r["name"] for r in raw["fee_items"]}, {NAMES["commission"], NAMES["payment"], NAMES["programme"]}, "the platforms' own kinds, not AutoCount's one fee")
        for month in MONTHS[1:]:
            calls = [{"fn": "raw", "month": month}] + ([{"fn": "view", "month": month, "channel": "marketplace"}] if month > "2026-09" else [])   # September's view is compared with August
            self.assertEqual(self.fx.get(*calls), self.before.get(*calls), month)

    def test_the_month_is_named_after_its_files_and_not_after_autocount(self):
        alone, against, later = self.fx.get(*({"fn": "basis", "months": months, "channels": ["esales"]} for months in (["2026-08"], ["2026-10", "2026-08"], ["2026-10"])))
        self.assertEqual(alone["line"], "Before ads, campaign packages and Lazada's programme fee. " + self.NAMED)
        self.assertEqual(against["line"], alone["line"], "a month that is only compared with")
        self.assertNotIn("Aug 2026", later["line"] + " ".join(later["more"]))
        self.assertIn(RETURNS, " ".join(alone["more"]))
        self.assertIn("The list of goods received back was read on 9 Nov 2026.", alone["more"])
        self.assertNotIn("SiteGiant's figures were read", " ".join(alone["more"]))

    def test_the_report_is_headed_by_the_files(self):
        own, other = self.fx.get({"fn": "page", "month": "2026-08"}, {"fn": "page", "month": "2026-10"})
        self.assertIn("From Shopee's income file and Lazada's income report, AutoCount's figures of NIGHT", own)
        self.assertIn("SiteGiant's figures of 2026-11-09, AutoCount's of NIGHT", other)

    def test_an_order_that_the_file_lacks_is_no_new_order(self):
        fx = Files().from_own_files()
        fx.invoice(LAZ, "LACKED", "IV-LACKED", "2026-08-22", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, 0, -2.5, 0]])
        line = fx.get({"fn": "basis", "months": ["2026-08"], "channels": ["esales"]})[0]["line"]
        self.assertTrue(line.endswith(self.NAMED + " 1 order uses AutoCount's vouchers and fees: Lazada's income report does not have it."), line)

    def test_a_source_that_is_no_name_is_refused(self):
        for source in ("", "AutoCount", 5, None):
            net = json.loads(json.dumps(self.fx.net))
            net["months"][0]["source"] = source
            with self.assertRaises(AssertionError, msg=source):
                self.fx.get({"fn": "state"}, net=net)


class WhenTheWeeklyFileCannotBeUsed(unittest.TestCase):
    """Every page falls back to AutoCount's own figures together and says so in its one line."""

    @classmethod
    def setUpClass(cls):
        from tests.test_hub_finished import all_lines, built
        cls.feed, cls.days = built([r for r in all_lines() if r["doc_date"] <= "2026-10-12"], "2026-10-12T02:40:00")
        cls.net = MadeUp().net

    def test_the_files_as_read_are_used_and_the_page_says_why(self):
        absent, refused = copy.deepcopy(self.net), copy.deepcopy(self.net)
        absent.pop("sitegiant")
        refused["sitegiant"]["months"][0]["totals"]["payout"] += 1
        for net, why, words, keep in (("missing", "missing", "The weekly file with SiteGiant's figures was not found.", False), (absent, "absent", "SiteGiant's figures per item are not in the weekly file yet.", True),
                                      (refused, "refused", "SiteGiant's figures per item could not be used, because they do not add up.", False)):
            with self.subTest(why):
                state, basis = run(self.days, self.feed, net, {"fn": "state"}, {"fn": "basis", "months": ["2026-10"]}, real=True)
                self.assertEqual((state["on"], state["why"], state["own"], state["untouched"]), (False, why, True, True))
                self.assertIn(words, basis["line"])
                self.assertEqual(state["keep"], keep, "no version of the report is kept from figures that stand in for a week")

    def test_the_report_then_counts_returns_by_the_day_of_the_credit_note(self):
        """#520 row 157, the other case."""
        absent = {k: v for k, v in self.net.items() if k != "sitegiant"}
        for net in ("missing", absent):
            notes = " ".join(run(self.days, self.feed, net, {"fn": "report", "month": "2026-10"}, real=True)[0]["notes"])
            self.assertEqual((notes.count(RETURNS), notes.count("Figures include credit notes dated in the month")), (0, 1))

    def test_figures_that_would_not_agree_with_each_other_are_refused(self):
        fx = Files()
        fx.feed["platforms"] = [SHOP]
        for m in fx.feed["months"]:
            m["orders"] = [o for o in m["orders"] if o["platform"] == SHOP]
        state = fx.get({"fn": "state"})[0]
        self.assertEqual((state["on"], state["why"], state["keep"]), (False, "refused", False), "SiteGiant's Lazada orders have no place in this feed")


class FinishedDays(unittest.TestCase):
    """Whole and part days never mix (#292 row 128): SiteGiant's months and the running month end on one day."""

    @classmethod
    def setUpClass(cls):
        from tests.test_hub_finished import all_lines, built
        lines = all_lines()
        cls.night = built([r for r in lines if r["doc_date"] <= "2026-10-12"], "2026-10-12T02:40:00")
        cls.alone = built([r for r in lines if r["doc_date"] <= "2026-10-11"], "2026-10-12T00:05:00")
        code = cls.night[1]["items"][0][0]
        sale = lambda c: [[code, 1, 0, 0, c, 0, 0, c // 10, 0, 0, 0, 0, 0, c // 3]]  # noqa: E731
        cls.whole = [(SHOP, "S-%02d" % n, "2026-10-%02d" % n, sale(10000 + n)) for n in range(1, 12)] + [(LAZ, "L-OCT", "2026-10-05", sale(30000))]
        cls.part = [(SHOP, "S-12", "2026-10-12", sale(77700))]

    def figures(self, files, orders):
        ym = {"month": "2026-10"}
        return run(files[1], files[0], MadeUp().file(orders), {"fn": "state"}, dict(ym, fn="raw"), {"fn": "tiles", "sel": dict(ym, channels=[])}, {"fn": "tiles", "sel": dict(ym, channels=["esales"])},
                   {"fn": "summary", "sel": dict(ym, channels=[])}, dict(ym, fn="table"), dict(ym, fn="report"), {"fn": "trend", "platform": "all"}, real=True)

    def test_a_sitegiant_order_of_the_day_the_files_were_read_waits(self):
        cut, alone = self.figures(self.night, self.whole + self.part), self.figures(self.alone, self.whole + self.part)
        self.assertTrue(cut[0]["on"])
        self.assertEqual(cut[2]["period"]["to"], "2026-10-11")
        for i, (a, b) in enumerate(zip(cut[1:], alone[1:])):
            for x in (a, b):
                if isinstance(x, dict):
                    x.pop("issues", None)
                    x.pop("orders", None)       # the documents, which Order lookup shows as read
            self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True), i)

    def test_a_day_sitegiant_does_not_have_yet_comes_whole_from_autocount(self):
        """SiteGiant is read once a week, AutoCount every night: the days after its reading are not missing."""
        early = [o for o in self.whole if o[2] <= "2026-10-06"]
        raw = self.figures(self.night, early)[1]
        orders = [o for m in self.night[0]["months"] if m["month"] == "2026-10" for o in m["orders"] if o["platform"] == SHOP]
        first = {o["mp_order_id"] or o["order_id"]: min(d["date"] for d in o["documents"]) for o in orders}
        want = sum(1 for d in first.values() if d <= "2026-10-11") + sum(1 for o in early if o[0] == SHOP)
        self.assertEqual(raw["platforms"][SHOP]["orders"], want)


class TheWeeklyFileIsLate(unittest.TestCase):
    """#520 row 158: Home names an old weekly file with the nightly ones. It is read on Mondays.
    Row 170: late from the ninth day after that, the same day as the daily health check (more than eight whole days)."""

    def test_home_calls_it_late_from_the_day_the_health_check_does(self):
        fx = Files()
        at = lambda day: {"fn": "late", "month": "2026-10", "now": day + "+08:00"}  # noqa: E731
        monday, tuesday, late = fx.get(at("2026-11-16T09:00:00"), at("2026-11-17T23:59:00"), at("2026-11-18T00:01:00"))
        self.assertEqual((monday["level"], tuesday["level"], late["level"]), ("ok", "ok", "warn"))
        self.assertEqual((late["title"], late["detail"]), ("1 data file is late", "SiteGiant's weekly figures: read on 9 Nov 2026"))

    def test_a_file_that_is_not_there_is_not_on_schedule(self):
        """#292 row 133: Home said that every file was on schedule while the weekly one was missing."""
        ask = {"fn": "late", "month": "2026-10", "now": "2026-11-16T09:00:00+08:00"}
        got = Files().get(ask, net="missing")[0]
        self.assertEqual((got["level"], got["detail"]), ("warn", "SiteGiant's weekly figures: not loaded"))
        older = {k: v for k, v in Files().net.items() if k != "sitegiant"}
        self.assertEqual(Files().get(ask, net=older)[0]["level"], "ok", "the file is there, without this part: nothing is late")


class MonthStatus(unittest.TestCase):
    def setUp(self):
        self.fx = Files()

    def test_a_month_is_final_once_no_order_of_it_can_change(self):
        self.fx.confirm("2026-09", SHOP)
        raw, feed = self.fx.get({"fn": "raw", "month": "2026-09"}, {"fn": "feed", "month": "2026-09"})
        self.assertEqual({p: raw["status"][p]["state"] for p in (SHOP, LAZ)}, {SHOP: "final", LAZ: "provisional"}, "AutoCount calls both final")
        self.assertEqual(feed["status"][LAZ]["reasons"], ["25 of 25 orders can still change, cancelled ones included"])
        self.assertEqual(raw["status"][SHOP]["restated"], [], "AutoCount's own corrections are on Data issues")
        self.assertEqual(self.fx.get({"fn": "ask", "month": "2026-09"})[0]["month_summary"][0]["status_reasons"], ["no order of it can change any more"])

    def test_a_month_without_an_open_order_says_what_it_waits_for(self):
        """Without the key the month still runs: the weekly tool names a new export once the month is over."""
        self.fx.confirm("2026-09", SHOP)
        month = next(m for m in self.fx.net["months"] if (m["month"], m["platform"]) == ("2026-09", SHOP))
        month["figure"][1] = "Provisional"
        for waits, says in (("a new export of SiteGiant's payment report", "it waits for a new export of SiteGiant's payment report"), (None, "the month is not over yet")):
            with self.subTest(says):
                month.pop("waits_for", None)
                month.update({"waits_for": waits} if waits else {})
                got = self.fx.get({"fn": "feed", "month": "2026-09"})[0]["status"][SHOP]
                self.assertEqual((got["state"], got["reasons"]), ("provisional", [says]))

    def test_autocounts_held_orders_are_said_of_its_own_months_only(self):
        for m in self.fx.feed["months"]:
            m["held_orders"] = {LAZ: {"stored": False, "text": "Lazada is not matched yet", "orders": []}}
        got = [{c["card"]: c.get("held_orders_note") for c in a["month_summary"]}[LAZ] for a in self.fx.get({"fn": "ask", "month": "2026-08"}, {"fn": "ask", "month": "2026-09"})]
        self.assertEqual(got, ["Lazada is not matched yet", None])

    def test_a_new_order_keeps_a_month_open(self):
        self.fx.confirm("2026-10", SHOP)
        self.assertEqual(self.fx.get({"fn": "raw", "month": "2026-10"})[0]["status"][SHOP]["state"], "final")
        self.fx.invoice(SHOP, "LATE-ONE", "IV-LATE-ONE", "2026-10-20", [["CAP-ONE", "Made-up Cap", 1, 60.0, 20.0, -6.0, -9.0, 0]])
        self.assertEqual(self.fx.get({"fn": "feed", "month": "2026-10"})[0]["status"][SHOP], {"state": "provisional", "finalSince": "", "reasons": ["1 new order still uses AutoCount's fees"], "restated": 0})

    def test_the_report_says_final_in_words_that_fit_both_sources(self):
        for p in (SHOP, LAZ):
            self.fx.confirm("2026-09", p)
        page = self.fx.get({"fn": "page", "month": "2026-09"})[0]
        self.assertIn("Final means the month's figures are in. A later correction can still change them.", page)
        self.assertIn("SiteGiant's figures of 2026-11-09, AutoCount's of NIGHT", page)

    def test_home_explains_provisional_and_the_checks_with_the_right_rule(self):
        self.fx.feed["months"][2]["changed_since_final"] = {"cost": {"documents": 2, "then": 100, "now": 110, "change": 10}}
        alerts, seen = self.fx.get({"fn": "alerts", "month": "2026-10"}, {"fn": "attention", "month": "2026-10"})
        by, listed = {a["kind"]: a for a in alerts}, next(m["open"] for m in self.fx.net["months"] if (m["month"], m["platform"]) == ("2026-10", SHOP))
        self.assertIn("Shopee: Provisional: %d of %d orders can still change, cancelled ones included" % (listed, listed), by["provisional"]["detail"])
        self.assertIn("each one is paid out", by["provisional"]["how"])
        self.assertNotIn("10th of the next month", by["provisional"]["how"])
        checks = next(i for i in seen["items"] if i["kind"] == "data_checks")
        self.assertEqual(checks["detail"], "The margins here use SiteGiant's fees, except for new orders it does not have yet.")
        self.assertNotIn("Figures shown here stay", by["cost_moved"]["detail"])
        self.assertIn("Shopee and Lazada take the new cost with the next weekly file", by["cost_moved"]["detail"])


class TheReport(unittest.TestCase):
    def setUp(self):
        self.fx = Files()

    def table(self, r, key):
        return next(t for t in r["tables"] if t["key"] == key)

    def test_it_says_what_the_margin_leaves_out_beside_the_margin(self):
        """In the table's own note, so the email, the PDF, the Excel file and a kept version have it too."""
        r = self.fx.get({"fn": "report", "month": "2026-11"})[0]
        self.assertTrue(self.table(r, "summary")["note"].endswith("Before ads, campaign packages and Lazada's programme fee. 1 new order still uses AutoCount's fees."))
        self.assertIn("SiteGiant's figures were read on 9 Nov 2026", " ".join(r["notes"]))

    def test_its_notes_are_true_for_the_month(self):
        self.fx.feed["months"][2]["changed_since_final"] = {"cost": {"documents": 2, "then": 100, "now": 110, "change": 10}}
        aug, octo = (" ".join(r["notes"]) for r in self.fx.get({"fn": "report", "month": "2026-08"}, {"fn": "report", "month": "2026-10"}))
        self.assertIn("A Shopee or Lazada return is taken off on the day of its order", octo)
        self.assertNotIn("credit notes dated in the month", octo)
        self.assertNotIn("stay as they were read", octo)
        self.assertNotIn("SiteGiant's figures were read", aug, "nothing of SiteGiant's is in August")

    def test_how_returns_count_is_said_right_for_the_whole_page(self):
        """#520 row 157: once SiteGiant's figures are in, every month counts a return on the day of its order, AutoCount's months too."""
        for r in self.fx.get({"fn": "report", "month": "2026-08"}, {"fn": "report", "month": "2026-10"}):
            notes = " ".join(r["notes"])
            self.assertEqual((notes.count(RETURNS), notes.count("credit notes dated in the month")), (1, 0), r["month"])

    def test_its_brands_and_items_are_those_of_items_and_brands(self):
        r, shopee, lazada = self.fx.get({"fn": "report", "month": "2026-10"}, *[{"fn": "view", "month": "2026-10", "channel": p} for p in (SHOP, LAZ)])
        for key, of in (("items", lambda v: v["items"]), ("brands", lambda v: v["parts"][0]["brands"])):
            want = {}
            for v in (shopee, lazada):
                for x in of(v):
                    if x["profitAfterFees"] is not None:
                        name = x.get("code") or x["brand"]
                        want[name] = want.get(name, 0) + x["profitAfterFees"]
            top = sorted(want.items(), key=lambda x: -x[1])[:5]
            self.assertEqual([(row["id"], row["cells"][1]) for row in self.table(r, key)["rows"]], [(k, "{:,.2f}".format(c / 100)) for k, c in top])
        self.assertNotIn("Default Item", json.dumps(self.table(r, "items")))
        self.assertNotIn("WARMER", json.dumps(self.table(r, "items")), "without a cost there is no profit to rank by")


if __name__ == "__main__":
    unittest.main()
