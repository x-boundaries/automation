"""Offline tests for the XB Performance Hub metrics module (#246 lane H1).

The logic lives in dashboards/hub/hub_metrics.js; the private Hub page embeds that file unchanged. Node runs
the real module here over fake data only:

- tests/fixtures/hub_metrics.fake.fixture: a hand-made Oct-Nov 2026 item days file and margin feed that tie
  to the cent (Oct laid out like the monthly Esales email), a Jan-Mar 2027 set for pace maths, fake
  supplied budget / target / marketing figures, and a fake stock item index. Expected figures are hand
  sums written as literals.
- the real sales builder's output over tests/fixtures/sales_margin_lines.fake.fixture, so the module's
  checks are proven against what the writer really produces;
- the real L3 buying tools over their own fake fixture, for the lost-demand alert.

No Google Drive, Claude, AutoCount or network access. A missing Node runtime fails the tests.
"""

import copy
import gzip
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The real builder run (test_sales_margin_build.BuildRun) and the L3 fixture helpers live beside this file.
sys.path.insert(0, str(ROOT / "tests"))
MODULE = ROOT / "dashboards" / "hub" / "hub_metrics.js"
TOP_SELLERS = ROOT / "dashboards" / "sales_margin_desk" / "top_sellers.js"
FIXTURE = ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture"
ARAP = ROOT / "tests" / "fixtures" / "arap_dashboard_feed.fake.fixture"

# Node driver: reads {calls: [...]} on stdin and answers one result per call ({error: code} on a throw).
DRIVER = r"""
const H = require(process.argv[1]);
const T = require(process.argv[2]);
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', () => {
  const job = JSON.parse(input);
  const out = job.calls.map((c) => {
    try {
      const model = c.itemDays ? H.parseItemDays(c.itemDays) : null;
      const feed = c.feed ? H.parseMarginFeed(c.feed) : null;
      switch (c.fn) {
        case 'parse': return { groups: model ? model.groups : null, months: model ? model.months : null, feedMonths: feed ? feed.months.map((m) => m.month) : null };
        case 'reconcile': return H.reconcile(model, feed);
        case 'tiles': return H.homeTiles(model, feed, c.sel);
        case 'groups': return H.channelGroupTable(model, c.month);
        case 'budget': return H.budgetPace(model, c.supplied, c.sel);
        case 'target': return H.targetPace(feed, c.supplied, c.sel);
        case 'report': return H.monthlyReport(feed, c.month, Object.assign({}, c.opts || {}, { model: model }));
        case 'arap': return H.arapFacts(c.arap, c.opts);
        case 'stock': return H.topSellerStock(model, T.parseStockIndex(c.index, null), c.sel, c.opts);
        case 'alerts': {
          const input = { feed: feed, month: c.month, targetPace: c.targetPace, speed: c.speed, files: c.files, now: c.now };
          if (c.arap) input.arap = H.arapFacts(c.arap);
          if (c.index) input.stock = H.topSellerStock(model, T.parseStockIndex(c.index, null), c.stockSel);
          return H.homeAlerts(input);
        }
        case 'selection': return H.selection(c.picked, c.options);
        case 'options': return H.filterOptions(c.values);
        case 'format': return { money: c.cents.map(H.formatCents), pct: c.ratios.map((r) => H.formatPct(r)) };
        default: return { error: 'unknown call' };
      }
    } catch (e) { return { error: e.code || String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def run_node(calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE), str(TOP_SELLERS)], input=json.dumps({"calls": calls}),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


class HubCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = load_fixture()
        cls.main = cls.fx["main"]
        cls.pace = cls.fx["pace"]

    def call(self, **c):
        out = run_node([c])[0]
        if isinstance(out, dict) and "error" in out:
            self.fail("call %s failed: %s" % (c["fn"], out["error"]))
        return out

    def error(self, **c):
        out = run_node([c])[0]
        self.assertIsInstance(out, dict)
        self.assertIn("error", out, "expected the call to throw")
        return out["error"]

    def main_call(self, fn, **kw):
        return self.call(fn=fn, itemDays=self.main["item_days"], feed=self.main["feed"], **kw)

    def pace_call(self, fn, **kw):
        return self.call(fn=fn, itemDays=self.pace["item_days"], feed=self.pace["feed"], **kw)


class FilterTests(HubCase):
    def test_all_is_first_and_no_filter(self):
        self.assertEqual(self.call(fn="options", values=["esales", "jbm", "esales", "All", ""]), ["All", "esales", "jbm"])
        opts = ["esales", "shopify_mg", "jbm"]
        self.assertEqual(self.call(fn="selection", picked=["All"], options=opts), {"all": True, "values": opts})
        self.assertEqual(self.call(fn="selection", picked=[], options=opts), {"all": True, "values": opts})
        # "All" ticked with others is still no filter.
        self.assertEqual(self.call(fn="selection", picked=["jbm", "All"], options=opts)["all"], True)

    def test_picks_come_back_in_option_order_and_unknown_throws(self):
        opts = ["esales", "shopify_mg", "jbm"]
        self.assertEqual(self.call(fn="selection", picked=["jbm", "esales"], options=opts), {"all": False, "values": ["esales", "jbm"]})
        self.assertEqual(self.error(fn="selection", picked=["metro"], options=opts), "selection_unknown")
        self.assertEqual(self.error(fn="selection", picked="esales", options=opts), "selection")


class ChannelGroupTests(HubCase):
    def test_groups_follow_the_files_customer_groups(self):
        out = self.main_call("parse")
        self.assertEqual([g["key"] for g in out["groups"]], ["esales", "shopify_mg", "jbm", "wholesale", "key_account", "other"])
        self.assertEqual(out["months"], ["2026-10", "2026-11"])
        # Without customer groups the rest channel is one row, never silently dropped.
        out = self.call(fn="parse", itemDays=self.pace["item_days"])
        self.assertEqual([g["key"] for g in out["groups"]], ["esales", "shopify_mg", "jbm", "rest"])

    def test_october_rows_add_up_to_the_all_channels_row(self):
        t = self.main_call("groups", month="2026-10")
        sales = {r["key"]: r["totals"]["sales"] for r in t["rows"]}
        # Hand sums (cents): marketplace 60000+50000+41000-1000 voucher on no item; Shopify 20000 + MG 10000;
        # JBM 12000; wholesale 50000-500 trade discount on no item; key account 25000.
        self.assertEqual(sales, {"esales": 150000, "shopify_mg": 30000, "jbm": 12000, "wholesale": 49500, "key_account": 25000, "other": 0})
        self.assertEqual(t["total"]["totals"]["sales"], 266500)
        self.assertEqual(t["total"]["totals"]["sales"], sum(sales.values()))
        self.assertEqual(t["total"]["totals"]["cost"], sum(r["totals"]["cost"] for r in t["rows"]))
        self.assertEqual(t["total"]["totals"]["fees"], -24000)
        self.assertAlmostEqual(sum(r["share"] for r in t["rows"]), 1.0)
        self.assertIsNone(t["compare"])  # September is before the file starts

    def test_november_to_date_compares_with_the_same_days_on_item_lines(self):
        t = self.main_call("groups", month="2026-11")
        rows = {r["key"]: r for r in t["rows"]}
        self.assertEqual(t["compare"], {"from": "2026-10-01", "to": "2026-10-10", "basis": "item_lines"})
        self.assertAlmostEqual(rows["esales"]["change"], (60000 - 110000) / 110000)
        self.assertAlmostEqual(rows["shopify_mg"]["change"], (25000 - 30000) / 30000)
        self.assertAlmostEqual(rows["wholesale"]["change"], (20000 - 50000) / 50000)
        self.assertIsNone(rows["jbm"]["change"])  # nothing to compare with: not a 0% or -100%
        self.assertAlmostEqual(t["total"]["change"], (105000 - 190000) / 190000)


class HomeTileTests(HubCase):
    def test_esales_november_to_date(self):
        out = self.main_call("tiles", sel={"month": "2026-11", "channels": ["esales"]})
        tiles = {t["key"]: t for t in out["tiles"]}
        self.assertEqual(out["label"], "1 Nov 2026 to 10 Nov 2026")
        self.assertEqual(out["compare"], {"label": "1 Oct 2026 to 10 Oct 2026", "from": "2026-10-01", "to": "2026-10-10", "basis": "item_lines"})
        self.assertEqual(tiles["net_sales"]["cents"], 60000)
        self.assertAlmostEqual(tiles["net_sales"]["change"], -50000 / 110000)
        self.assertEqual(tiles["margin_before_fees"]["cents"], 23000)
        self.assertAlmostEqual(tiles["margin_before_fees"]["change"], (23000 - 44000) / 44000)
        self.assertEqual(tiles["fees"]["cents"], -9000)
        self.assertAlmostEqual(tiles["fees"]["pctOfSales"], 0.15)
        self.assertEqual(tiles["margin_after_fees"]["cents"], 14000)
        self.assertAlmostEqual(tiles["margin_after_fees"]["pointsChange"], (14000 / 60000 - 27000 / 110000) * 100)
        self.assertEqual((tiles["orders"]["count"], tiles["orders"]["units"], tiles["orders"]["averageCents"]), (7, 4, 8571))
        self.assertEqual([s["state"] for s in out["status"]], ["provisional", "provisional"])

    def test_all_channels_october_shows_no_orders_instead_of_zero(self):
        out = self.main_call("tiles", sel={"month": "2026-10", "channels": ["All"]})
        tiles = {t["key"]: t for t in out["tiles"]}
        self.assertEqual(out["channels"]["label"], "All channels")
        self.assertEqual(tiles["net_sales"]["cents"], 266500)
        self.assertEqual(tiles["margin_before_fees"]["cents"], 266500 - 176200)
        self.assertIsNone(tiles["orders"]["count"])
        self.assertIn("Esales only", tiles["orders"]["note"])
        self.assertIsNone(out["compare"])
        self.assertIn("No earlier period in the file to compare with.", out["notes"])

    def test_tiles_need_the_feed_when_esales_is_picked(self):
        jbm = self.call(fn="tiles", itemDays=self.main["item_days"], sel={"month": "2026-11", "channels": ["jbm"]})
        self.assertEqual(jbm["tiles"][0]["cents"], 0)  # JBM sold nothing 1-10 Nov: a real zero from rows
        self.assertEqual(self.error(fn="tiles", itemDays=self.main["item_days"], sel={"month": "2026-11", "channels": ["esales"]}), "feed_missing")
        self.assertEqual(self.error(fn="tiles", itemDays=self.main["item_days"], feed=self.main["feed"], sel={"month": "2026-12", "channels": ["All"]}), "month_not_in_data")


class ReportTests(HubCase):
    """Draft UAT: Oct-style report totals reproduce the email layout on fake numbers."""

    def test_october_expense_table_by_fee_line(self):
        r = self.main_call("report", month="2026-10")
        self.assertEqual(r["title"], "Esales report: Oct 2026")
        self.assertEqual(r["expenses"]["columns"], ["Shopee", "Lazada", "Total"])
        rows = [(x["name"], x["values"], x["total"]) for x in r["expenses"]["rows"]]
        self.assertEqual(rows, [
            ("Commission fee", [-8000, -5000], -13000),
            ("Transaction fee", [-4000, -2500], -6500),
            ("Shipping fee", [-3500, -2000], -5500),
            ("Shipping rebate", [500, 500], 1000),
        ])
        self.assertEqual(r["expenses"]["total"], {"name": "Total expenses (net)", "values": [-15000, -9000], "total": -24000})
        for i in range(2):
            self.assertEqual(sum(x["values"][i] for x in r["expenses"]["rows"]), r["expenses"]["total"]["values"][i])

    def test_october_sales_profit_and_margin_rows(self):
        r = self.main_call("report", month="2026-10")
        rows = {x["key"]: x for x in r["summary"]["rows"]}
        self.assertEqual([x["label"] for x in r["summary"]["rows"]], [
            "Sales", "Profit before fees", "Margin before fees", "Total expenses (net)", "Expenses as % of sales",
            "Profit after fees", "Margin after fees"])
        self.assertEqual(r["summary"]["columns"], ["Shopee", "Lazada", "Whole month"])
        self.assertEqual(rows["sales"]["cents"], [100000, 50000, 150000])
        self.assertEqual(rows["profit_before_fees"]["cents"], [40000, 18000, 58000])
        self.assertEqual(rows["expenses"]["cents"], [-15000, -9000, -24000])
        self.assertEqual(rows["profit_after_fees"]["cents"], [25000, 9000, 34000])
        self.assertEqual(r["summary"]["check"], [0, 0, 0])
        fmt = self.call(fn="format", cents=rows["sales"]["cents"], ratios=rows["margin_before_fees"]["ratio"] + rows["expenses_pct"]["ratio"] + rows["margin_after_fees"]["ratio"])
        self.assertEqual(fmt["money"], ["1,000.00", "500.00", "1,500.00"])
        self.assertEqual(fmt["pct"], ["40.00%", "36.00%", "38.67%", "15.00%", "18.00%", "16.00%", "25.00%", "18.00%", "22.67%"])

    def test_status_brands_items_and_the_marketing_note(self):
        r = self.main_call("report", month="2026-10")
        self.assertEqual([(s["platform"], s["text"]) for s in r["status"]],
                         [("Shopee", "Final since 10 Nov 2026"), ("Lazada", "Provisional: Final from 5 Dec 2026 (re-save window)")])
        self.assertFalse(r["allFinal"])
        self.assertEqual([(b["key"], b["netSale"], b["profitAfterFees"], b["units"]) for b in r["topBrands"]],
                         [("ZZ Alpha", 101000, 21000, 8), ("ZZ Beta", 40000, 10000, 3), ("ZZ Gamma", 10000, 4000, 1)])
        self.assertEqual([i["key"] for i in r["topItems"]], ["ZZA001", "ZZB001", "ZZG001"])
        self.assertEqual(r["marketing"], {"state": "none", "text": "Marketing spend outside AutoCount is not included."})

    def test_missing_budget_shows_no_budget_loaded_yet(self):
        """Draft UAT: a missing budget gives "No budget loaded yet"; never a made-up figure."""
        r = self.main_call("report", month="2026-10")
        self.assertEqual(r["pace"]["budget"], {"state": "none", "text": "No budget loaded yet"})
        self.assertEqual(r["pace"]["target"], {"state": "none", "platform": "Shopee", "text": "No target loaded yet"})
        b = self.main_call("budget", supplied=None, sel={"asOfMonth": "2026-11", "channels": ["All"]})
        self.assertEqual(b, {"state": "none", "text": "No budget loaded yet"})

    def test_supplied_marketing_is_labelled_and_adds_up(self):
        r = self.main_call("report", month="2026-10", opts={"supplied": self.fx["supplied_2026"]})
        mk = r["marketing"]
        self.assertEqual(mk["label"], "Manual figure: fake ads spend")
        self.assertEqual(mk["spend"], [9000, 4500, 13500])
        self.assertEqual(mk["profitAfterMarketing"], [16000, 4500, 20500])
        # 2026 budget: Jan-Sep 2026 are before the file, so no pace figure is shown.
        b = r["pace"]["budget"]
        self.assertEqual(b["state"], "missing_actuals")
        self.assertEqual(b["missingMonths"], ["2026-%02d" % m for m in range(1, 10)])
        self.assertNotIn("actualToDate", b)

    def test_report_for_a_month_not_in_the_feed_throws(self):
        self.assertEqual(self.error(fn="report", feed=self.main["feed"], month="2026-09"), "month_not_in_feed")


class PaceTests(HubCase):
    """Draft UAT: fixture pace maths (2027 fake budget and target, as of 15 Mar 2027)."""

    def test_budget_pace_esales(self):
        b = self.pace_call("budget", supplied=self.fx["supplied_2027"], sel={"asOfMonth": "2027-03", "channels": ["esales"]})
        self.assertEqual(b["label"], "Manual figure: fake budget typed for the test")
        self.assertEqual(b["asOf"], "2027-03-15")
        self.assertEqual(b["plan"], 1424000)
        # Jan 1,100.00 + Feb 1,100.00 + Mar 1,240.00 x 15/31 = 600.00
        self.assertEqual(b["expectedToDate"], 280000)
        self.assertEqual(b["actualToDate"], 270000)
        self.assertEqual((b["gap"], b["state"]), (-10000, "behind"))
        self.assertEqual(b["remaining"], 1154000)
        self.assertEqual(b["monthsLeft"], 9.57)  # 291 days left of 365, x 12
        self.assertEqual(b["neededPerMonth"], 120621)

    def test_budget_pace_two_groups_and_all_without_every_group(self):
        b = self.pace_call("budget", supplied=self.fx["supplied_2027"], sel={"asOfMonth": "2027-03", "channels": ["esales", "shopify_mg"]})
        self.assertEqual((b["plan"], b["expectedToDate"], b["actualToDate"], b["gap"]), (1785000, 355000, 340000, -15000))
        self.assertEqual(b["neededPerMonth"], 151038)
        b = self.pace_call("budget", supplied=self.fx["supplied_2027"], sel={"asOfMonth": "2027-03", "channels": ["All"]})
        self.assertEqual(b["state"], "none")
        self.assertEqual(b["text"], "No budget loaded yet for JBM store, Wholesale and other (not split by customer yet).")
        self.assertNotIn("plan", b)

    def test_target_pace_shopee(self):
        t = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-03"})
        self.assertEqual(t["label"], "AI analysis: fake target for the test")
        # S$10,950.00 a year spread by day: 74 of 365 days = S$2,220.00 expected; actual 700 + 800 + 300.
        self.assertEqual((t["expectedToDate"], t["actualToDate"], t["gap"]), (222000, 180000, -42000))
        self.assertEqual(t["text"], "Shopee behind target pace by S$420.00.")
        self.assertEqual(t["neededPerMonth"], 95640)
        feb = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-02"})
        self.assertEqual((feb["asOf"], feb["expectedToDate"], feb["actualToDate"]), ("2027-02-28", 177000, 150000))
        none = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Lazada", "asOfMonth": "2027-03"})
        self.assertEqual(none, {"state": "none", "platform": "Lazada", "text": "No target loaded yet for Lazada."})

    def test_budget_year_not_started(self):
        b = self.main_call("budget", supplied=self.fx["supplied_2027"], sel={"asOfMonth": "2026-11", "channels": ["esales"]})
        self.assertEqual(b["state"], "not_started")
        self.assertNotIn("expectedToDate", b)

    def test_supplied_figures_need_a_source_label(self):
        bad = copy.deepcopy(self.fx["supplied_2027"])
        del bad["budget"]["source"]
        self.assertEqual(self.error(fn="budget", itemDays=self.pace["item_days"], supplied=bad, sel={"asOfMonth": "2027-03", "channels": ["esales"]}), "supplied_source")
        bad = copy.deepcopy(self.fx["supplied_2027"])
        bad["budget"]["groups"]["metro"] = {"annual_cents": 100}
        self.assertEqual(self.error(fn="budget", itemDays=self.pace["item_days"], supplied=bad, sel={"asOfMonth": "2027-03", "channels": ["esales"]}), "supplied_shape")
        bad = copy.deepcopy(self.fx["supplied_2027"])
        bad["budget"]["groups"]["esales"]["months"]["2027-01"] = 1100.5
        self.assertEqual(self.error(fn="budget", itemDays=self.pace["item_days"], supplied=bad, sel={"asOfMonth": "2027-03", "channels": ["esales"]}), "money")


class FailLoudlyTests(HubCase):
    """Missing or inconsistent input throws; nothing becomes a silent zero."""

    def test_the_fixture_reconciles(self):
        self.assertTrue(self.main_call("reconcile"))
        self.assertTrue(self.pace_call("reconcile"))

    def test_item_days_one_cent_off_the_feed(self):
        d = copy.deepcopy(self.main["item_days"])
        d["rows"][0][6] += 1
        self.assertEqual(self.error(fn="reconcile", itemDays=d, feed=self.main["feed"]), "feed_mismatch")

    def test_feed_month_missing_or_extra(self):
        f = copy.deepcopy(self.main["feed"])
        f["months"] = f["months"][:1]
        self.assertEqual(self.error(fn="reconcile", itemDays=self.main["item_days"], feed=f), "feed_mismatch")

    def test_feed_does_not_add_up(self):
        cases = []
        f = copy.deepcopy(self.main["feed"]); f["months"][0]["fee_items"][0]["by_platform"]["Shopee"] = -80.01
        f["months"][0]["fee_items"][0]["total"] = -130.01; cases.append(f)
        f = copy.deepcopy(self.main["feed"]); f["months"][0]["fee_items"][0]["total"] = -131.0; cases.append(f)
        f = copy.deepcopy(self.main["feed"]); f["months"][0]["whole"]["sales"] = 1500.01; cases.append(f)
        f = copy.deepcopy(self.main["feed"]); f["months"][0]["platforms"]["Lazada"]["profit_after_fees"] = 90.01; cases.append(f)
        f = copy.deepcopy(self.main["feed"]); f["months"][0]["whole"]["orders"] = 15; cases.append(f)
        for f in cases:
            self.assertEqual(self.error(fn="parse", feed=f), "feed_inconsistent")

    def test_missing_fields_and_bad_money(self):
        f = copy.deepcopy(self.main["feed"]); del f["months"][0]["platforms"]["Shopee"]["fees"]
        self.assertEqual(self.error(fn="parse", feed=f), "money")
        f = copy.deepcopy(self.main["feed"]); del f["months"][0]["platforms"]["Lazada"]
        self.assertEqual(self.error(fn="parse", feed=f), "shape")
        d = copy.deepcopy(self.main["item_days"]); d["rows"][0][6] = 600.5
        self.assertEqual(self.error(fn="parse", itemDays=d), "money")
        d = copy.deepcopy(self.main["item_days"]); d["row_fields"][6] = "net"
        self.assertEqual(self.error(fn="parse", itemDays=d), "shape")
        self.assertEqual(self.error(fn="parse", itemDays={"schema": "xb.other"}), "item_days_schema")

    def test_unknown_channel_and_missing_customer_group(self):
        d = copy.deepcopy(self.main["item_days"]); d["channels"].append({"name": "metro", "label": "Metro"})
        d["rows"].append([1, 5, 0, 1, 100, 0, 100, 50, 0, 0, 0, 0, None])
        self.assertEqual(self.error(fn="parse", itemDays=d), "channel_unmapped")
        d = copy.deepcopy(self.main["item_days"]); d["rows"][3][12] = None
        self.assertEqual(self.error(fn="parse", itemDays=d), "customer_group_missing")
        d = copy.deepcopy(self.main["item_days"]); d["customer_group_channels"] = ["other", "shopify"]
        self.assertEqual(self.error(fn="parse", itemDays=d), "split_channel_unsupported")


class AlertTests(HubCase):
    def speed_result(self):
        import test_sales_margin_desk_buying_tools as l3
        raw = l3.load_fixture()
        raw["state"] = l3.build_state(raw["item_days"], raw["stock_ledger"])
        out = l3.run_node(raw, [{"fn": "speed", "opts": {"channels": ["marketplace"], "level": "item"}}])[0]
        self.assertNotIn("error", out)
        return out

    def test_arap_facts_add_up(self):
        a = self.call(fn="arap", arap=json.loads(ARAP.read_text(encoding="utf-8")))
        # Fake feed: by_bucket_due 800 / 1295.50 / 0 / 0 / 250 / 300; over 90 days = 250 + 300.
        self.assertEqual((a["arOverdueOver"], a["arOverdue"], a["apThisWeek"], a["apThisWeekParties"]), (55000, 184550, 56000, 1))
        bad = json.loads(ARAP.read_text(encoding="utf-8")); bad["ar"]["totals"]["by_bucket_due"][0] = 801.0
        self.assertEqual(self.error(fn="arap", arap=bad), "arap_inconsistent")

    def test_top_seller_stock(self):
        s = self.call(fn="stock", itemDays=self.main["item_days"], index=self.fx["index"], sel={"from": "2026-10-01", "to": "2026-10-31", "channels": ["All"]})
        self.assertEqual([(r["item"], r["units"], r["stockNow"], r["state"]) for r in s["rows"]], [
            ("ZZF001", 15, 1, "low"), ("ZZA001", 6, -2, "below_zero"), ("ZZG001", 4, None, "not_in_item_list"),
            ("ZZB001", 3, 0, "zero"), ("ZZE001", 2, 40, "ok"), ("ZZD001", 1, 3, "ok")])
        self.assertEqual(s["counts"], {"belowZero": 1, "zero": 1, "low": 1, "notInItemList": 1})

    def test_needs_attention_list_in_plan_order(self):
        target = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-03"})
        out = self.main_call("alerts", month="2026-11", targetPace=target, speed=self.speed_result(),
                             index=self.fx["index"], stockSel={"from": "2026-10-01", "to": "2026-10-31", "channels": ["All"]},
                             arap=json.loads(ARAP.read_text(encoding="utf-8")), now="2026-11-10T19:30:00+08:00",
                             files=[{"name": "Sales and margin figures", "asOf": "2026-11-10T19:00:00+08:00", "staleAfterMinutes": 90},
                                    {"name": "AR and AP", "asOf": "2026-11-10T07:00:00+08:00", "staleAfterMinutes": 70}])
        self.assertEqual([(a["kind"], a["level"]) for a in out], [
            ("target", "warn"), ("provisional", "warn"), ("data_checks", "warn"), ("lost_demand", "crit"),
            ("stock", "crit"), ("ar", "crit"), ("ap", "info"), ("files", "warn")])
        by = {a["kind"]: a for a in out}
        self.assertEqual(by["target"]["title"], "Shopee behind target pace by S$420.00.")
        self.assertEqual(by["data_checks"]["counts"], {"noFee": 1, "unallocated": 0, "held": 1})
        self.assertIn("sold 5 in 2 days", by["lost_demand"]["detail"])
        self.assertEqual(by["ar"]["title"], "AR overdue over 90 days: S$550.00")
        self.assertEqual(by["files"]["detail"], "AR and AP")

    def test_sources_not_loaded_are_listed_not_dropped(self):
        out = self.main_call("alerts", month="2026-11")
        self.assertEqual([(a["kind"], a["word"]) for a in out], [
            ("target", "Not loaded"), ("provisional", "Provisional"), ("data_checks", "Data"), ("lost_demand", "Not loaded"),
            ("stock", "Not loaded"), ("ar", "Not loaded"), ("ap", "Not loaded"), ("files", "Not loaded")])


class RealBuilderTests(unittest.TestCase):
    """The module's checks hold on what the real sales builder writes (fake lines, fake settings)."""

    @classmethod
    def setUpClass(cls):
        from test_sales_margin_build import BuildRun
        cls._tmp = tempfile.mkdtemp(prefix="hub_metrics_")
        cls.run_ = BuildRun(cls._tmp)
        if cls.run_.proc.returncode != 0:
            raise AssertionError(cls.run_.proc.stdout + cls.run_.proc.stderr)
        cls.item_days = json.loads(gzip.decompress((cls.run_.out / "finance" / "sales_item_days.json.gz").read_bytes()))
        cls.feed = cls.run_.feed

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_real_files_parse_and_reconcile(self):
        out = run_node([{"fn": "reconcile", "itemDays": self.item_days, "feed": self.feed}])[0]
        self.assertIs(out, True, out)

    def test_every_month_report_and_group_table_add_up(self):
        months = [m["month"] for m in self.feed["months"]]
        calls = []
        for ym in months:
            calls.append({"fn": "report", "feed": self.feed, "itemDays": self.item_days, "month": ym})
            calls.append({"fn": "groups", "itemDays": self.item_days, "month": ym})
            calls.append({"fn": "tiles", "itemDays": self.item_days, "feed": self.feed, "sel": {"month": ym, "channels": ["esales"]}})
        out = run_node(calls)
        for i, ym in enumerate(months):
            report, groups, tiles = out[3 * i: 3 * i + 3]
            for o in (report, groups, tiles):
                self.assertNotIn("error", o, ym)
            whole = next(m for m in self.feed["months"] if m["month"] == ym)["whole"]
            rows = {r["key"]: r for r in report["summary"]["rows"]}
            self.assertEqual(rows["sales"]["cents"][-1], round(whole["sales"] * 100), ym)
            self.assertEqual(rows["expenses"]["cents"][-1], round(whole["fees"] * 100), ym)
            self.assertEqual(report["expenses"]["total"]["total"], sum(r["total"] for r in report["expenses"]["rows"]), ym)
            self.assertEqual(report["summary"]["check"], [0] * len(report["summary"]["check"]), ym)
            self.assertEqual(groups["total"]["totals"]["sales"], sum(r["totals"]["sales"] for r in groups["rows"]), ym)
            esales = next(r for r in groups["rows"] if r["key"] == "esales")
            self.assertEqual(esales["totals"]["sales"], round(whole["sales"] * 100), ym)
            self.assertEqual(tiles["tiles"][0]["cents"], round(whole["sales"] * 100), ym)
            self.assertEqual(tiles["tiles"][4]["count"], whole["orders"], ym)


if __name__ == "__main__":
    unittest.main()
