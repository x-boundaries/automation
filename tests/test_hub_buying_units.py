"""Offline tests for the units behind the Hub's Buying pages (#292 row 256, INT-AUT292-063).

Goods that came back do not count as sold: Buying reads the Hub's corrected units, free gifts and made-up items left out,
while the days in stock are still weighed against AutoCount's own units. Node runs the real modules in the page's order on
made-up files; the stock comes from the real writer. No network. A missing Node fails the tests.
"""

import copy
import html
import json
import re
import subprocess
import sys
import unittest
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import test_sales_margin_desk_buying_tools as l3  # noqa: E402
from test_hub_figures import Files  # noqa: E402

DRIVER = r"""
const D = process.argv[1], hub = (n) => require(D + '/hub/' + n + '.js'), BT = require(D + '/sales_margin_desk/buying_tools.js');
const HM = hub('hub_metrics'), HN = hub('hub_marketplace'), HF = hub('hub_figures'), BV = hub('hub_buying'), N = hub('hub_notes');
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const ui = { esc, cls: () => '', pct: (v, n) => (v * 100).toFixed(n) + '%', tbar: (t, r) => '<h3>' + t + '</h3>' + r, segHtml: () => '', moreBtn: () => '', moreCls: () => '', allBtn: (k, n, what) => '<button data-showall>Show all ' + n + ' ' + what + '</button>', howBox: (l) => N.box([].concat(l)),
  notesList: (l) => '<ul>' + l.map((x) => '<li>' + esc(x) + '</li>').join('') + '</ul>', flagWords: (l) => l, head: (t, s) => '<h2>' + esc(t) + '</h2><p>' + esc(s) + '</p>', adjustText: () => '', rowName: (r) => r.key };
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), given = JSON.stringify(job.days), read = typeof job.net === 'string' ? { block: null, why: job.net, detail: '' } : HN.items(job.net, HN.parse(job.net));
  const f = HF.of({ days: job.days, raw: job.feed, model: HM.parseItemDays(job.days), feed: null, read, index: null, shopify: job.shopify, docs: null });
  const m = BV.models(f, job.days), index = BT.parseItemIndex(job.index), state = BT.applyAdjustRule(BT.parseStockState(job.state), m.stock);
  const d = { btModel: m.demand, btIndex: index, stockState: state, purchasing: null, purchasingNote: 'No purchase orders.' };
  const pick = { period: '', size: '', colour: '', hist: 'size', brand: '', gender: '', category: '', style: '', channels: null, channelLabel: 'All channels', level: 'item', sort: 'units', showAll: {} };
  const per = (model) => { const t = {}; model.rows.forEach((r) => { const k = [HM.dayIso(r.day), r.channel, r.item].join('|'); t[k] = (t[k] || 0) + r.demand; }); return t; };
  process.stdout.write(JSON.stringify({ untouched: JSON.stringify(job.days) === given, demand: per(m.demand), stock: per(m.stock), hubUnits: f.ts.rows.reduce((n, r) => n + r.units, 0),
    whose: m.demand.whose, standIn: m.demand.standIn, speed: BT.salesClearSpeed(m.demand, index, state, null, { level: 'item' }), byItem: BT.salesByAttribute(m.demand, index, { by: 'item' }),
    shops: BT.salesByAttribute(m.demand, index, { by: 'item', channels: ['mg_pos', 'jbm_pos'] }), order: BT.orderSuggestion(m.demand, index, state, null, { target: '27FW' }), said: BV.orderWords(BT.orderSuggestion(m.demand, index, state, null, { target: '27FW' })),
    speedPage: BV.make(ui).speedHtml(d, pick), sizesPage: BV.make(ui).sizesHtml(d, pick) }));
});
"""
SHOP, LAZ, DAY = "Shopee", "Lazada", "2026-10-12"
MADE_UP, NO_CODE = "NOT IN AUTOCOUNT YET", "No code in Shopify"


def words(h):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h))).strip()


def line(code, units, back=0, price=2180, in_stock=None):
    """One item of an order in the weekly file: the pieces sold and given together, as SiteGiant has them."""
    return [code, units, back, back if in_stock is None else in_stock, price, 0, 0, 0, 0, 0, 0, 0, 0, 100]


class Buying(Files):
    """The files of test_hub_figures, and orders with free gifts, returns and made-up items. Each has its own item."""

    def __init__(self):
        super().__init__()
        self.shopify = {"raw": None, "why": "missing", "today": "2026-11-11"}
        self.at = lambda iso: (date.fromisoformat(iso) - date(2026, 8, 1)).days

    def order(self, number, lines, documents=None, platform=SHOP, day=DAY):
        """documents: [(kind, day, [(code, units, S$ price)])] in AutoCount, or None."""
        self.orders.append((platform, number, day, lines))
        self.books(number, documents or [], platform)
        self.net = self.file(self.orders)

    def books(self, number, documents, platform=SHOP):
        for n, (kind, day, products) in enumerate(documents):
            self.invoice(platform, number, "%s-%s-%d" % (kind, number, n), day, [[c, c, u, float(p), 1.0 * u, 0.0, 0.0, 0] for c, u, p in products], kind)

    def shop_list(self, *orders):
        """orders: (number, [(day, code, units, cents, cost)] that differ, [(day, code, units, cents)] that AutoCount has)."""
        rows, months = [], defaultdict(lambda: {"autocount": 0, "shopify": 0, "rounding_left": 0})
        for number, differ, had in orders:
            whole = [sum(x[i] for x in had) for i in (2, 3)]
            rows.append({"order": number, "document": "", "why": ["not_explained"], "to_put_right": True, "autocount": whole, "shopify": [whole[i] + sum(x[i + 2] for x in differ) for i in (0, 1)],
                         "autocount_documents": 1 if had else 0, "lines": [[self.at(x[0]), *x[1:]] for x in differ], "autocount_lines": [[self.at(x[0]), *x[1:]] for x in had]})
            for x in differ:
                months[x[0][:7]]["shopify"] += x[3]
        self.shopify = {"raw": {"schema": "xb.shopify_differences.v1", "made_at": "2026-11-11T05:45:00+08:00", "autocount_as_of": "2026-11-11T03:00:00", "data_from": "2026-08-01", "checked_to": "2026-11-10",
                                "line_fields": ["day", "item_code", "units", "net_sale", "cost"], "orders": rows, "months": months}, "why": "", "today": "2026-11-11"}

    def sold(self, channel, code, units, cents, gift=0, day=DAY):
        """A row of AutoCount's own item file."""
        codes = [r[0] for r in self.days["items"]]
        if code not in codes:
            self.days["items"].append([code, code, "CAPS", "ZZ BETA", "FAKE"])
            codes.append(code)
        self.days["rows"].append([self.at(day), self.CHANNELS.index(channel), codes.index(code), units, cents, 0, cents, 0, 0, gift, 0, 0, 0 if channel == "other" else None])

    def codes(self):
        return sorted(({r[0] for r in self.days["items"]} | {l[0] for o in self.orders for l in o[3]} | {p[0] for m in self.feed["months"] for o in m["orders"] for d in o["documents"] for p in d["products"]}) - {MADE_UP})

    def run(self, net=None, **more):
        base = l3.load_fixture()
        index = dict(base["index"])
        f = index["item_fields"]
        index["items"] = [[{"code": c, "brand": "ZZ BRAND", "category": "CAPS", "size": "M", "size_raw": "M", "size_order": 3, "colour": "RED", "style_code": "ST-" + c, "style_name": "Made-up " + c, "active": True, "excluded": False}.get(k, "") for k in f] for c in self.codes()]
        ledger = dict(base["stock_ledger"], close="2026-11-10", moves=[["2026-07-03", c, "ES1", 200, "OPEN"] for c in self.codes()])
        job = dict({"days": self.days, "feed": self.feed, "net": self.net if net is None else net, "shopify": self.shopify, "index": index, "state": l3.build_state(self.days, ledger)}, **more)
        p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps(job), capture_output=True, text=True, encoding="utf-8", timeout=120)
        if p.returncode:
            raise AssertionError("node failed: " + p.stderr[-2500:])
        got = json.loads(p.stdout)
        got["of"] = lambda code, which="demand": sum(v for k, v in got[which].items() if k.split("|")[2].upper() == code.upper())
        return got


class ReturnsAndGifts(unittest.TestCase):
    def test_goods_that_came_back_do_not_count_as_sold(self):
        fx = Buying()
        fx.sold("marketplace", "BACK-1", 3, 6000)        # AutoCount never had the return
        fx.order("CAME-BACK", [line("BACK-1", 3, back=2)], [("IV", DAY, [("BACK-1", 3, 60)])])
        got = fx.run()
        self.assertEqual(got["of"]("BACK-1"), 1)
        self.assertTrue(got["untouched"])

    def test_free_gifts_are_found_on_autocounts_documents(self):
        """The weekly file adds the free pieces of an item to the sold ones, so its price alone cannot say."""
        paid_and_free = lambda c: ("IV", DAY, [(c, 1, 20), (c, 1, 0)])  # noqa: E731
        cases = (  # item, the weekly file's line, AutoCount's documents, the units that count
            ("KEPT", line("KEPT", 2), [paid_and_free("KEPT")], 1),
            ("GIFT-BACK", line("GIFT-BACK", 2, back=1), [paid_and_free("GIFT-BACK"), ("CN", "2026-10-20", [("GIFT-BACK", -1, 0)])], 1),
            ("PAID-BACK", line("PAID-BACK", 2, back=1), [paid_and_free("PAID-BACK"), ("CN", "2026-10-20", [("PAID-BACK", -1, -20)])], 0),
            ("BACK-UNSEEN", line("BACK-UNSEEN", 2, back=1), [paid_and_free("BACK-UNSEEN")], 0),
            ("ALL-BACK", line("ALL-BACK", 2, back=2), [paid_and_free("ALL-BACK")], 0),
            ("ONLY-FREE", line("ONLY-FREE", 1, price=0), [("IV", DAY, [("ONLY-FREE", 1, 0)])], 0),
            ("FREE-BACK", line("FREE-BACK", 1, back=1, price=0), [("IV", DAY, [("FREE-BACK", 1, 0)])], 0),
            ("NO-INVOICE-FREE", line("NO-INVOICE-FREE", 1, price=0), None, 0),
            ("NO-INVOICE-PAID", line("NO-INVOICE-PAID", 1), None, 1))
        fx = Buying()
        for code, one, documents, _ in cases:
            fx.order("O-" + code, [one], documents)
        got = fx.run()
        self.assertEqual({c: got["of"](c) for c, *_ in cases}, {c: n for c, _, _, n in cases})

    def test_an_order_only_autocount_has_leaves_its_gifts_out_too(self):
        fx = Buying()
        fx.books("NEW-GIFT", [("IV", "2026-11-04", [("NEW-1", 2, 40), ("NEW-1", 1, 0), ("NEW-2", 1, 0)]), ("CN", "2026-11-06", [("NEW-2", -1, 0)])])
        got = fx.run()
        self.assertEqual((got["of"]("NEW-1"), got["of"]("NEW-2")), (2, 0), "a free gift that came back never makes minus one")

    def test_shopify_is_shopifys_own(self):
        fx = Buying()
        fx.sold("shopify", "SH-BACK", 1, 1000)           # refunded in Shopify, never credited in AutoCount
        fx.sold("shopify", "SH-LATE", 1, 1000)           # the same credit note, on another day
        fx.sold("shopify", "SH-PAID", 1, 1000)           # an invoice line at nothing beside its money
        fx.sold("shopify", "SH-GIFT", 1, 0, gift=1)      # a gift in AutoCount that Shopify never sent
        fx.shop_list(("#1", [("2026-10-14", "SH-BACK", -1, -1000, -400)], [(DAY, "SH-BACK", 1, 1000)]),
                     ("#2", [("2026-10-14", "SH-LATE", -1, -1000, -400), ("2026-10-15", "SH-LATE", 1, 1000, 400)], [(DAY, "SH-LATE", 1, 1000)]),
                     ("#3", [(DAY, "SH-PAID", 0, 500, 0)], [(DAY, "SH-PAID", 1, 0)]),
                     ("#4", [(DAY, "SH-GIFT", -1, 0, 0)], [(DAY, "SH-GIFT", 1, 0)]),
                     ("#5", [(DAY, "SH-FREE", 1, 0, None), (DAY, "SH-NEW", 1, 1000, None)], []))
        got = fx.run()
        self.assertEqual({c: got["of"](c) for c in ("SH-BACK", "SH-LATE", "SH-PAID", "SH-GIFT", "SH-FREE", "SH-NEW")}, {"SH-BACK": 0, "SH-LATE": 1, "SH-PAID": 1, "SH-GIFT": 0, "SH-FREE": 0, "SH-NEW": 1})
        gone = {r["key"]: r["sellThrough"]["notBack"] for r in got["speed"]["rows"]}
        self.assertEqual((gone["SH-BACK"], gone["SH-LATE"], gone["SH-PAID"]), (1, 0, 0), "a credit note on another day is in AutoCount's stock")

    def test_the_shops_wholesale_and_metro_keep_every_unit(self):
        fx = Buying()
        for channel in ("mg_pos", "jbm_pos", "other"):
            fx.sold(channel, "SHOP-1", 5, 5000, gift=2)
            fx.sold(channel, "SHOP-1", -1, -1000, day="2026-10-20")
        fx.order("CAME-BACK", [line("SHOP-1", 3, back=2)], [("IV", DAY, [("SHOP-1", 3, 60)])])
        fx.shop_list(("#1", [(DAY, "SHOP-1", 1, 1000, None)], []))
        got = fx.run()
        own = lambda which: {k: v for k, v in got[which].items() if k.split("|")[1] in ("mg_pos", "jbm_pos", "other")}  # noqa: E731
        self.assertGreater(len(own("demand")), 6)
        self.assertEqual(own("demand"), own("stock"))


class MadeUpItems(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fx = Buying()
        fx.order("NOT-YET-1", [line(MADE_UP, 1)])
        fx.order("NOT-YET-2", [line(MADE_UP, 1)], platform=LAZ)
        cls.without = fx.run()
        fx.shop_list(("#7", [(DAY, "", 1, 1500, None)], []))
        cls.got = fx.run()

    def test_they_are_in_no_row_and_no_total(self):
        for name in (MADE_UP, NO_CODE):
            self.assertNotIn(name.upper(), json.dumps([self.got["demand"], self.got["byItem"]["rows"], self.got["speed"]["rows"], self.got["order"]["styles"]]).upper())
        self.assertEqual(self.got["byItem"]["totals"]["units"], sum(self.got["demand"].values()))
        self.assertEqual(self.got["speed"]["totals"]["units"], self.without["speed"]["totals"]["units"], "a Shopify unit without a code changes no figure")

    def test_one_line_counts_them(self):
        want = "In no row and no total here, because nobody can tell which item it was: 2 Shopee and Lazada orders that are not in AutoCount yet, and 1 Shopify unit without an item code."
        for name in ("speed", "byItem", "order"):
            self.assertEqual([n for n in self.got[name]["notes"] if n.startswith("In no row")], [want], name)
        self.assertEqual(words(self.got["speedPage"]).count(want), 1)
        self.assertEqual(words(self.got["sizesPage"]).count("In no row and no total"), 2, "under the bars and under the seasons")
        self.assertEqual([n for n in self.got["shops"]["notes"] if n.startswith("In no row")], [], "none was sold in the shops")


class TwoModels(unittest.TestCase):
    def test_the_stock_rule_weighs_autocounts_own_units(self):
        fx = Buying()
        fx.sold("marketplace", "RULE-1", 3, 6000)
        fx.order("CAME-BACK", [line("RULE-1", 3, back=2)], [("IV", DAY, [("RULE-1", 3, 60)])])
        got = fx.run()
        self.assertEqual((got["of"]("RULE-1"), got["of"]("RULE-1", "stock")), (1, 3))
        want = defaultdict(int)
        for r in fx.days["rows"]:
            code = fx.days["items"][r[2]][0]
            if code.upper() != "DEFAULT ITEM":
                want["%s|%s" % (fx.CHANNELS[r[1]], code)] += r[3] - r[9]
        have = defaultdict(int)
        for k, v in got["stock"].items():
            have[k.split("|", 1)[1]] += v
        self.assertEqual(have, want, "AutoCount's own file to the unit")

    def test_speed_and_the_order_suggestion_have_the_same_units(self):
        fx = Buying()
        fx.order("CAME-BACK", [line("BOTH-1", 5, back=2)], [("IV", DAY, [("BOTH-1", 5, 60)])])
        got = fx.run()
        speed = {r["key"]: r["units"] for r in got["speed"]["rows"]}
        order = {r["label"]["style"]: r["sold"] for r in got["order"]["styles"]}
        self.assertEqual((speed["BOTH-1"], order["ST-BOTH-1"]), (3, 3))
        self.assertEqual({"ST-" + k: v for k, v in speed.items() if v}, {k: v for k, v in order.items() if v})


class SellThrough(unittest.TestCase):
    def test_goods_that_autocounts_stock_does_not_have_are_said_on_the_row(self):
        fx = Buying()
        fx.order("SEEN", [line("SEEN-1", 4, back=2)], [("IV", DAY, [("SEEN-1", 4, 60)])])
        fx.order("UNSEEN", [line("UNSEEN-1", 4, back=2, in_stock=0)], [("IV", DAY, [("UNSEEN-1", 4, 60)])])
        got = fx.run()
        rows = {r["key"]: r["sellThrough"] for r in got["speed"]["rows"]}
        self.assertEqual((rows["SEEN-1"]["sold"], rows["SEEN-1"]["notBack"]), (2, 0))
        self.assertEqual((rows["UNSEEN-1"]["sold"], rows["UNSEEN-1"]["notBack"]), (2, 2))
        whole = got["speed"]["totals"]["notBack"]
        self.assertEqual(whole, sum(r["notBack"] for r in rows.values()))
        cell = lambda key: words(next(r for r in re.findall(r"<tr>.*?</tr>", got["speedPage"], re.S) if key in r))  # noqa: E731
        self.assertIn("2 came back, not in AutoCount's stock", cell("UNSEEN-1"))
        self.assertNotIn("came back", cell(">SEEN-1"))
        self.assertIn("%d units came back and are not in AutoCount's stock." % whole, words(got["speedPage"]))


class WhoseUnits(unittest.TestCase):
    """The pages say whose units they use, and what stands in when a file is missing or too old."""

    def setUp(self):
        self.fx = Buying()

    def shows(self, got, want):
        """A stand-in is in plain sight, once, on each page."""
        for page in ("speedPage", "sizesPage"):
            self.assertEqual([words(x) for x in re.findall(r"<div data-standin>(.*?)</div>", got[page])], [want] if want else [], page)
            self.assertEqual(words(got[page]).count(want) if want else 0, 1 if want else 0, page)
        self.assertEqual(want in got["said"]["notes"], bool(want))

    def test_with_every_file(self):
        self.fx.shop_list()
        got = self.fx.run()
        self.assertEqual(got["whose"], "Shopee and Lazada units are SiteGiant's: what came back is taken off, on the day of the order. SiteGiant's figures were read on 9 Nov 2026, the list of goods received back on 9 Nov 2026. "
                         "1 new order still uses AutoCount's units. 1 order from before Sep 2026 uses AutoCount's units: SiteGiant's figures start there. "
                         "Shopify is checked against Shopify's own sales up to 10 Nov 2026: nothing to put right here. Units of the shops, wholesale and key accounts are AutoCount's.")
        self.assertEqual(got["standIn"], "")
        self.shows(got, "")
        for page in ("speedPage", "sizesPage"):
            self.assertIn(got["whose"], words(got[page]), page)
        self.assertIn(got["whose"], " ".join(got["order"]["assumptions"]))

    def test_without_the_weekly_file(self):
        back = " A return that was never booked in AutoCount still counts as sold there."
        self.fx.shop_list()
        broken = copy.deepcopy(self.fx.net)
        broken["sitegiant"]["months"][0]["totals"]["net_sale"] += 1
        old = {k: v for k, v in self.fx.net.items() if k != "sitegiant"}
        for net, want in (("missing", "The weekly file with SiteGiant's figures was not found. Shopee and Lazada use AutoCount's units until it is there."),
                          ("failed", "The weekly file with SiteGiant's figures could not be loaded. Shopee and Lazada use AutoCount's units until it is."),
                          (old, "Shopee and Lazada use AutoCount's units: SiteGiant's figures per item are not in the weekly file yet."),
                          (broken, "SiteGiant's figures per item could not be used, because they do not add up. Shopee and Lazada use AutoCount's units until that is fixed.")):
            got = self.fx.run(net=net)
            self.assertEqual(got["standIn"], want + back)
            self.assertTrue(got["whose"].endswith("Units of Shopee, Lazada, the shops, wholesale and key accounts are AutoCount's."), got["whose"])
            self.assertEqual(got["demand"], got["stock"])
            self.shows(got, want + back)

    def test_an_old_weekly_file_and_a_missing_month(self):
        self.fx.shop_list()
        self.fx.net["sitegiant"]["reports_read_on"] = "2026-11-02"
        self.assertEqual(self.fx.run()["standIn"], "", "nine days: the next one is due")
        self.fx.net["sitegiant"]["reports_read_on"] = "2026-11-01"
        late = self.fx.run()
        self.assertEqual(late["standIn"], "SiteGiant's figures are too old: they were last read on 1 Nov 2026. Newer Shopee and Lazada orders use AutoCount's units until the next weekly file.")
        self.shows(late, late["standIn"])
        self.fx.net["sitegiant"]["reports_read_on"] = "2026-11-09"
        self.fx.net["sitegiant"]["months"] = [m for m in self.fx.net["sitegiant"]["months"] if (m["month"], m["platform"]) != ("2026-10", LAZ)]
        self.assertRegex(self.fx.run()["standIn"], r"^\d+ orders use AutoCount's units: SiteGiant's figures do not have Lazada of Oct 2026\.$")

    def test_without_a_shopify_list_that_can_be_used(self):
        self.assertEqual(self.fx.run()["standIn"], "The nightly check against Shopify is not in the folder. Shopify uses AutoCount's sales until it is.")
        self.fx.shop_list()
        self.fx.shopify["today"] = "2026-11-15"
        got = self.fx.run()
        self.assertEqual(got["standIn"], "Shopify was last checked up to 10 Nov 2026, too long ago to use. Shopify uses AutoCount's sales until there is a new check.")
        self.assertIn("Units of Shopify, the shops, wholesale and key accounts are AutoCount's.", got["whose"])
        self.shows(got, got["standIn"])

    def test_units_and_units_without_free_gifts_are_two_names(self):
        self.fx.order("GIFT", [line("CAP-ONE", 3)], [("IV", DAY, [("CAP-ONE", 1, 20), ("CAP-ONE", 2, 0)])])
        got = self.fx.run()
        self.assertGreater(got["hubUnits"], sum(got["demand"].values()), "Top sellers counts the gifts")
        for page in ("speedPage", "sizesPage"):
            self.assertRegex(got[page], r"<th [^>]*>Units without free gifts</th>")
            self.assertNotRegex(got[page], r"<th [^>]*>(Units|Units sold)</th>")
            self.assertNotRegex(words(got[page]), r"AC2 sales lines|new AutoCount \(AC2\)")


if __name__ == "__main__":
    unittest.main()
