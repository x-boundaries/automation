"""Offline tests for what the Hub's filters open on (dashboards/hub/hub_picks.js, #292 row 115).

Owner, 24 Dec 2026: every filter that has an "All" choice opens on All, the Buying page's brand included, but for the
channel of Items and brands, which opens on Shopee and Lazada (INT-AUT520-030). Node runs the
real modules over made-up items; no network. A missing Node fails the tests.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT / "dashboards" / "hub"
sys.path.insert(0, str(ROOT / "tests"))
import test_sales_margin_desk_buying_tools as l3  # noqa: E402

DRIVER = r"""
const P = require(process.argv[1] + '/hub_picks.js'), HB = require(process.argv[1] + '/hub_brands.js'), BV = require(process.argv[1] + '/hub_buying.js');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), out = { ids: P.IDS, start: { state: P.start('state'), top: P.start('top') }, filters: {} };
  P.IDS.forEach((id) => { out.filters[id] = { where: P.where(id), all: P.all(id), option: P.option(id) }; });
  const code = (f) => { try { return f(); } catch (e) { return { error: e.code || String(e) }; } };
  out.opens = P.IDS.map((id) => { const w = P.where(id); return [id, code(() => P.start(w.in, { [w.key]: 'ZZ' }))]; });
  out.rest = P.start('state', { page: 'home', bGrowth: 0 });
  out.lists = P.IDS.filter((id) => !Array.isArray(P.all(id))).map((id) => { const o = P.option(id); return [id, P.options(id, [{ value: 'x', label: 'X' }])[0], P.options(id, [{ value: o.value, label: 'Montbell first', a: 1 }, { value: 'x', label: 'X' }])]; });
  out.brand = Object.assign(P.start('state'), { itemTab: 'brands', itemQuery: 'strap', itemOpen: 'P|OLD', itemSides: { brands: { line: 'A' } }, iChan: 'mg', month: '2026-10' }); P.brandItems(out.brand, 'A');
  out.cleared = P.clear({ bBrand: 'A', bSize: 'M', bGrowth: 5 }, ['bBrand', 'bSize']);
  const a = P.start('state'); a.channels.push('mg'); out.fresh = P.start('state').channels;
  out.settled = job.picks.map((p) => P.settleBuying(Object.assign(P.start('state'), p), job.items, job.channels));
  out.itemChannels = HB.channels({ groups: [{ key: 'mg', label: 'MG store' }] }, ['Shopee', 'Lazada'])[0];
  const day = (d) => Math.round(Date.parse(d) / 864e5);
  out.speed = BV.speedPeriods({ btModel: { dataFrom: day('2026-08-01'), dataTo: day('2026-11-30'), channels: [], rows: [], leaveOut: [], leftOut: [] }, btIndex: { byCode: {} }, ac1: null, stockState: { day0: day('2026-08-01'), closeDay: day('2026-11-30') } })[0];
  process.stdout.write(JSON.stringify(out));
});
"""


def item(brand, gender, category, style):
    return {"brand": brand, "gender": gender, "category": category, "styleCode": style}


ITEMS = [item("TESTBRAND A", "MEN", "JACKETS", "TA1"), item("MONTBELL", "MEN", "JACKETS", "MB1"), item("MONTBELL", "WOMEN", "SOCKS", "MB2"), item("", "", "", "")]
BUYING = {"bBrand": "", "bGender": "", "bCategory": "", "bStyle": "", "bSize": "", "bColour": "", "bChan": "all", "bDates": "all", "bShow": "all"}
# Every filter of the Hub that has an All choice, where its pick is kept, and that choice. A new filter goes here too.
EXPECTED = {
    "channels": ("state", "channels", [], "All channels"), "platform": ("state", "platform", "all", "Shopee and Lazada"),
    "iChan": ("state", "iChan", "all", "All channels"), "iBrand": ("state", "itemBrand", "", "All brands"),
    "tChans": ("top", "chans", [], "All channels"), "hYear": ("state", "hYear", "", "All years"),
    "bChan": ("state", "bChan", "all", "All channels"), "bBrand": ("state", "bBrand", "", "All brands"),
    "bGender": ("state", "bGender", "", "All"), "bCategory": ("state", "bCategory", "", "All"),
    "bStyle": ("state", "bStyle", "", "All styles"), "bSize": ("state", "bSize", "", "All sizes"),
    "bColour": ("state", "bColour", "", "All colours"), "bDates": ("state", "bDates", "all", "All days"),
    "bShow": ("state", "bShow", "all", "All products"),
}

OPENS_ON = {"iChan": "marketplace"}


class HubPicks(unittest.TestCase):
    def run_(self, *picks, items=ITEMS, channels=("all", "mg")):
        p = subprocess.run(["node", "-e", DRIVER, HUB.as_posix()], input=json.dumps({"picks": picks, "items": items, "channels": channels}),
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        return json.loads(p.stdout)

    def buying(self, got):
        return {k: got[k] for k in BUYING}

    def test_every_filter_with_an_all_choice_opens_on_it(self):
        out = self.run_()
        self.assertEqual(sorted(out["ids"]), sorted(EXPECTED))
        for fid, (where, key, all_, label) in EXPECTED.items():
            self.assertEqual(out["filters"][fid]["where"], {"in": where, "key": key}, fid)
            self.assertEqual(out["filters"][fid]["option"], {"value": all_, "label": label}, fid)
            self.assertEqual(out["start"][where][key], OPENS_ON.get(fid, all_), "%s opens on something else" % fid)
        self.assertEqual(sum(len(v) for v in out["start"].values()), len(EXPECTED))
        self.assertEqual(out["fresh"], [], "one page's pick must not change what the next start gives")

    def test_the_page_cannot_open_a_filter_on_something_else(self):
        out = self.run_()
        self.assertEqual(out["opens"], [[fid, {"error": "pick_owned"}] for fid in out["ids"]], "a start the page writes for a listed filter is refused")
        self.assertEqual((out["rest"]["page"], out["rest"]["bGrowth"], out["rest"]["bBrand"]), ("home", 0, ""))
        self.assertEqual(out["cleared"], {"bBrand": "", "bSize": "", "bGrowth": 5})

    def test_the_first_choice_of_every_filter_comes_from_the_list(self):
        lists = self.run_()["lists"]
        self.assertEqual(len(lists), len(EXPECTED) - 2, "the two filters that take several picks show the list's words as allLabel")
        for fid, first, twice in lists:
            option = {"value": EXPECTED[fid][2], "label": EXPECTED[fid][3]}
            self.assertEqual(first, option, fid)
            self.assertEqual(twice, [dict(option, a=1), {"value": "x", "label": "X"}], "%s: one All, in the list's words" % fid)

    def test_all_is_the_first_choice_the_other_modules_offer(self):
        out = self.run_()
        self.assertEqual(out["itemChannels"], out["filters"]["iChan"]["option"])
        self.assertEqual({k: out["speed"][k] for k in ("value", "label")}, out["filters"]["bDates"]["option"])

    def test_the_buying_page_opens_on_all_brands_when_montbell_is_in_the_list(self):
        self.assertEqual(self.buying(self.run_({})["settled"][0]), BUYING)
        self.assertEqual(self.buying(self.run_({}, items=ITEMS[1:3])["settled"][0]), BUYING, "also when it is the only brand")

    def test_a_pick_that_is_gone_after_a_reload_goes_back_to_all(self):
        gone, gender, category, style, channel = self.run_(
            {"bBrand": "OLD BRAND", "bGender": "MEN", "bCategory": "JACKETS", "bStyle": "TA1", "bSize": "M", "bColour": "RED"},
            {"bBrand": "TESTBRAND A", "bGender": "WOMEN"}, {"bGender": "WOMEN", "bCategory": "JACKETS"}, {"bBrand": "MONTBELL", "bStyle": "TA1"}, {"bChan": "jbm"})["settled"]
        self.assertEqual(self.buying(gone), BUYING, "never another brand, and nothing left of the old one")
        self.assertEqual(self.buying(gender), dict(BUYING, bBrand="TESTBRAND A"))
        self.assertEqual(self.buying(category), dict(BUYING, bGender="WOMEN"))
        self.assertEqual(self.buying(style), dict(BUYING, bBrand="MONTBELL"))
        self.assertEqual(self.buying(channel), BUYING)

    def test_all_products_of_a_brand_are_shown_whatever_was_searched_for(self):
        got = self.run_()["brand"]
        self.assertEqual({k: got[k] for k in ("itemTab", "itemBrand", "itemQuery", "itemOpen")}, {"itemTab": "products", "itemBrand": "A", "itemQuery": "", "itemOpen": ""})
        self.assertEqual((got["iChan"], got["month"], got["itemSides"]), ("mg", "2026-10", {"brands": {"line": "A"}}), "the channel and month of the chart stay")

    def test_a_viewers_own_pick_is_kept(self):
        for own in ({"bBrand": "MONTBELL", "bGender": "WOMEN", "bCategory": "SOCKS", "bStyle": "MB2", "bSize": "M", "bColour": "RED", "bChan": "mg", "bDates": "d|2026-10-01|2026-10-31"},
                    {"bBrand": "montbell"}, {"bStyle": "TA1"}):
            self.assertEqual(self.buying(self.run_(own)["settled"][0]), dict(BUYING, **own))


# Home's list and what each button opens, with the page's own modules over the made-up files of the buying tools. Before each press
# every filter stands on something else, as a reader may have left it.
HOME = r"""
const [,, root, tools] = process.argv.map((a) => a.replace(/\\/g, '/'));
const hub = root + '/dashboards/hub/', P = require(hub + 'hub_picks.js'), H = require(hub + 'hub_metrics.js'), BV = require(hub + 'hub_buying.js'), T = require(root + '/dashboards/sales_margin_desk/top_sellers.js'), B = require(tools), HH = require(hub + 'hub_home.js');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), raw = job.raw, model = H.parseItemDays(raw.item_days), bt = B.parseItemDays(raw.item_days), feed = H.parseMarginFeed(job.feed);
  let stock = B.parseStockState(raw.state); if (stock.adjustFields) stock = B.applyAdjustRule(stock, bt);
  const d = { btModel: bt, btIndex: B.parseItemIndex(raw.index), stockState: stock, purchasing: B.parsePurchasing(raw.purchasing), purchasingNote: '', ac1: null };
  const ts = T.parseItemDays(raw.item_days), index = T.parseStockIndex(raw.index, null), iso = H.dayIso, p = H.monthPeriod(model, job.month), last = T.presets(ts).last_month;
  const view = BV.make({ esc: String, head: () => '', adjustText: () => '' });
  const alerts = H.homeAlerts({ feed, month: job.month, marketplaceSold: true, targetPace: null, speed: B.salesClearSpeed(bt, d.btIndex, stock, d.purchasing, { channels: null, level: 'style' }),
    stock: H.topSellerStock(model, index, { from: iso(p.from), to: iso(p.to), channels: [] }), files: [{ name: 'Item list', asOf: '2026-01-01T00:00:00+08:00', staleAfterMinutes: 1 }], now: '2026-11-30T19:30:00+08:00' });
  const picked = () => ({ state: Object.assign(P.start('state'), { month: '2026-08', channels: ['mg'], platform: 'Lazada', iChan: 'mg', itemBrand: 'A', itemQuery: 'zz', bChan: 'mg', bBrand: 'OTHERBRAND', bGender: 'MEN', bCategory: 'NONE', bStyle: 'X1', bSize: 'M', bColour: 'RED', bDates: 'd|2026-11-29|2026-11-30', bShow: 'all', bLevel: 'item', bSort: 'missed', bCol: 'qtyNow', bDir: 1, hYear: '2020' }),
    top: Object.assign(P.start('top'), { chans: ['mg_pos'], query: 'nothing like this', groupBy: 'brand', from: last.from, to: last.to }) });
  const rows = (st) => view.speedResult(d, { period: st.bDates, brand: st.bBrand, gender: st.bGender, category: st.bCategory, style: st.bStyle, channels: st.bChan === 'all' ? null : ['mg_pos'], level: st.bLevel, sort: st.bSort, col: st.bCol, dir: st.bDir, show: st.bShow }), speed = (st) => rows(st).rows.length;
  const list = (t) => HH.topSellers(T.buildView(ts, index, { from: t.from, to: t.to, channels: t.chans, groupBy: t.groupBy, query: t.query }), index, d.purchasing);
  const top = (t) => { const v = T.buildView(ts, index, { from: t.from, to: t.to, channels: t.chans, groupBy: 'category', query: t.query }); return { from: v.fromIso, to: v.toIso, units: v.total.units }; };
  const issues = (st) => { const m = feed.months.find((x) => x.month === st.month); return m && st.platform === 'all' ? { noFee: m.issues.noFee.length, unallocated: m.issues.unallocated.length, held: m.held.reduce((n, h) => n + h.orders, 0) } : null; };
  const units = model.rows.reduce((n, r) => n + (r.day >= p.from && r.day <= p.to ? r.units : 0), 0);
  const press = (to) => { const k = picked(); P.fromHome(k.state, k.top, Object.assign({ month: job.month }, to)); return k; };
  const home = H.topSellerStock(model, index, { from: iso(p.from), to: iso(p.to), channels: [] }, { onOrder: d.purchasing.openByItem });
  const out = { buttons: {}, before: { speed: speed(picked().state), top: top(picked().top) }, units, days: [iso(p.from), iso(p.to)], picked: picked(), pages: {} };
  H.homeAttention(alerts).items.forEach((a) => {
    const to = P.OPENS[a.page], k = press(Object.assign({}, to, a.month ? { month: a.month } : {}, a.from ? { from: T.dayNum(a.from), to: T.dayNum(a.to) } : {}, a.only ? { only: a.only } : {}));
    out.buttons[a.kind] = { open: a.open, title: a.title, costMoved: feed.months.some((x) => x.month === k.state.month && !!x.costMoved), to, count: a.count, counts: a.counts, state: k.state, speed: speed(k.state), named: rows(k.state).rows.map(H.rowName), detail: a.detail, list: k.top.groupBy === 'top20' ? list(k.top) : null, home, top: top(k.top), issues: issues(k.state) };
  });
  [['buying', 'seasons'], ['sales', 'items'], ['sales', 'top'], ['sales', 'stores']].forEach(([page, sub]) => { out.pages[sub] = press({ page, sub }); });
  process.stdout.write(JSON.stringify(out));
});
"""


class HomeButtons(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = l3.load_fixture()
        # Two best sellers in the month: one to buy, and one whose stock count is below zero.
        rows = raw["item_days"]["rows"]
        rows.append([95 if f == "day" else v for f, v in zip(raw["item_days"]["row_fields"], rows[-2])])
        raw["state"] = l3.build_state(raw["item_days"], raw["stock_ledger"])
        feed = json.loads((ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture").read_text(encoding="utf-8"))["main"]["feed"]
        feed["months"][0]["changed_since_final"] = {"checked": True, "documents": 0, "cost": {"documents": 3, "then": 100.10, "now": 98.05, "change": -2.05}}
        ix = raw["index"]
        code = [r[ix["item_fields"].index("code")] for r in ix["items"]].index("FKA100-RED-M")
        ix["locations"], ix["stock"] = ["ZZ-SHOP"], [[{"item": code, "location": 0, "qty": -2}[f] for f in ix["stock_fields"]]]
        p = subprocess.run(["node", "-e", HOME, "-", str(ROOT), str(l3.MODULE)], input=json.dumps({"raw": raw, "feed": feed, "month": "2026-11"}),
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        if p.returncode:
            raise AssertionError("node failed: " + p.stderr[-2000:])
        cls.got = json.loads(p.stdout)
        cls.buttons = cls.got["buttons"]

    def test_every_button_is_here(self):
        self.assertEqual({k: (b["open"], b["to"]) for k, b in self.buttons.items() if "to" in b}, {
            "lost_demand": ("Open Buying", {"page": "buying", "sub": "speed"}), "stock": ("Open Top sellers", {"page": "sales", "sub": "top"}), "stock_count": ("Open Top sellers", {"page": "sales", "sub": "top"}),
            "cost_moved": ("Open Data issues", {"page": "sales", "sub": "issues"}),
            "data_checks": ("Open Data issues", {"page": "sales", "sub": "issues"})})
        self.assertEqual([k for k, b in self.buttons.items() if "to" not in b], ["files"], "a late file is named on Home and has no page of its own")

    def test_open_buying_shows_the_count_that_home_names(self):
        b = self.buttons["lost_demand"]
        self.assertGreater(b["count"], 0)
        self.assertNotEqual(self.got["before"]["speed"], b["count"], "the picks before the press hide it")
        self.assertEqual(b["speed"], b["count"])
        self.assertEqual(b["state"]["bShow"], "soldOut")
        for name in b["named"]:
            self.assertIn(name + ": sold ", b["detail"], "exactly the products that Home names")

    def test_open_top_sellers_shows_the_top_20_with_the_low_ones_marked(self):
        """#292 row 177: the button opened categories, where the 20 could not be seen."""
        for kind, states in (("stock", ("low", "zero")), ("stock_count", ("below_zero", "not_in_item_list"))):
            b = self.buttons[kind]
            self.assertEqual(b["top"], {"from": self.got["days"][0], "to": self.got["days"][1], "units": self.got["units"]})
            self.assertEqual(b["list"]["rows"], b["home"]["rows"], "the same products, sales, stock and orders as Home counted")
            marked = [r["name"] for r in b["list"]["rows"] if r["state"] in states]
            self.assertEqual(len(marked), b["count"])
            for name in marked[:3]:
                self.assertIn(name + ": ", b["detail"])

    def test_open_top_sellers_shows_the_days_channels_and_brands_that_home_counted(self):
        self.assertNotEqual(self.got["before"]["top"]["from"], self.got["days"][0])
        self.assertGreater(self.got["units"], 0)
        self.assertEqual(self.buttons["stock"]["top"], {"from": self.got["days"][0], "to": self.got["days"][1], "units": self.got["units"]})

    def test_open_data_issues_shows_the_count_that_home_names(self):
        self.assertEqual(self.buttons["data_checks"]["issues"], self.buttons["data_checks"]["counts"])

    def test_open_data_issues_of_a_moved_cost_opens_the_month_that_home_names(self):
        b = self.buttons["cost_moved"]
        self.assertIn("Oct 2026", b["title"])
        self.assertEqual((b["state"]["month"], b["state"]["platform"], b["costMoved"]), ("2026-10", "all", True))
        self.assertEqual(self.buttons["data_checks"]["state"]["month"], "2026-11", "the other lines are of the running month")

    def test_only_the_page_that_opens_starts_again(self):
        was = self.got["picked"]
        sales = {"channels": [], "platform": "all", "month": "2026-11"}
        buying = {"bBrand": "", "bGender": "", "bCategory": "", "bStyle": "", "bSize": "", "bColour": "", "bChan": "all", "bDates": "all", "bShow": "all", "bLevel": "style", "bSort": "speed", "bCol": ""}
        pages = self.got["pages"]
        self.assertEqual(pages["seasons"], {"state": dict(was["state"], **sales, **buying), "top": was["top"]})
        self.assertEqual(pages["items"], {"state": dict(was["state"], **sales, itemBrand="", itemQuery="", iChan="marketplace"), "top": was["top"]}, "on Shopee and Lazada, as this page opens")
        self.assertEqual(pages["top"], {"state": dict(was["state"], **sales), "top": dict(was["top"], chans=[], query="")}, "a button without days of its own keeps the period")
        self.assertEqual(pages["stores"], {"state": dict(was["state"], **sales), "top": was["top"]})


if __name__ == "__main__":
    unittest.main()
