"""Offline tests for the Marketplace line of the Stores page (#292 row 255): Shopee and Lazada after returns, by the day of the order.

Node runs the Hub's own modules on made-up files. The store tables that come in hold amounts that nothing else has, so a figure that
still is AutoCount's shows at once. No network. A missing Node fails the tests.
"""

import copy
import json
import subprocess
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from tests.test_hub_figures import LAZ, MONTHS, SHOP, Files, cents  # noqa: E402

DRIVER = r"""
const D = process.argv[1], hub = (n) => require(D + '/hub/' + n + '.js'), TS = require(D + '/sales_margin_desk/top_sellers.js');
const HM = hub('hub_metrics'), FD = hub('hub_finished'), HN = hub('hub_marketplace'), HF = hub('hub_figures');
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), cut = FD.cut(job.feed, job.days), given = JSON.stringify(cut);
  const read = job.net === null ? { block: null, why: 'missing', detail: '' } : HN.items(job.net, HN.parse(job.net));
  const f = HF.of({ days: cut.days, raw: cut.feed, model: HM.parseItemDays(cut.days), feed: null, read, index: null });
  const tile = (ym) => HM.homeTiles(f.model, f.feed, { month: ym, channels: ['esales'] }).tiles;
  process.stdout.write(JSON.stringify({
    on: f.sg.on, why: f.sg.why, untouched: JSON.stringify(cut) === given, stores: f.stores, was: cut.feed.stores, words: HF.storesWords(f),
    home: f.sg.on ? Object.fromEntries(f.model.months.map((ym) => [ym, tile(ym).find((t) => t.key === 'net_sales').cents])) : null,
    raw: Object.fromEntries(f.raw.months.map((m) => [m.month, m.whole ? { sales: m.whole.sales, orders: m.whole.orders } : null])),
    table: Object.fromEntries(f.model.months.map((ym) => [ym, HM.channelGroupTable(f.model, ym).rows.find((r) => r.key === 'esales').totals])),
    compare: Object.fromEntries(f.model.months.map((ym) => [ym, HF.storeCompare(f, ym)])),
    ask: TS.feedTabSnapshot(Object.assign({}, cut.feed, { stores: f.stores }), 'stores', { month: '2026-10', platform: 'all' }),
    marks: ["", "AutoCount's <figure>"].map((own) => HF.ownHtml({ own }, 'Marketplace', esc)) }));
});
"""
VIEWS = ("mg_pos", "jbm_pos", "shopify", "marketplace")
AUTOCOUNT = 888888.88          # in no other made-up file


def view(name, more):
    return dict({"sales": AUTOCOUNT if name == "marketplace" else 100.5, "units": 4242 if name == "marketplace" else 3}, **more)


class Books(Files):
    """The made-up files with the store tables of the nightly job: whole weeks from Monday to Sunday, the newest first."""

    def __init__(self):
        super().__init__()
        for m in self.feed["months"]:
            for p in (SHOP, LAZ):
                m["platforms"][p] = {"orders": 1, "sales": 0, "cost": 0, "fees": 0, "discounts": 0}
        full = lambda n: view(n, {"documents": 7, "returns_documents": 1, "average_basket": 33.33, "top_items": [{"item_code": "OLD", "description": "Old", "units": 1, "sales": 1}] * 5, "top_brands": []})  # noqa: E731
        monday = [date(2026, 8, 3) + timedelta(7 * n) for n in range(14)]
        self.feed["stores"] = {"views": [{"name": n, "label": n.upper()} for n in VIEWS], "weekly_file": "store_sales_week_ending_2026-11-08.xlsx",
                               "weeks": [{"week_start": d.isoformat(), "week_end": (d + timedelta(6)).isoformat(), "views": {n: full(n) for n in VIEWS}} for d in reversed(monday)],
                               "months": [{"month": ym, "views": {n: full(n) for n in VIEWS}} for ym in MONTHS]}

    def out(self, net="own"):
        p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps({"days": self.days, "feed": self.feed, "net": self.net if net == "own" else net}),
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        if p.returncode:
            raise AssertionError("node failed: " + p.stderr[-2500:])
        return json.loads(p.stdout)

    def sell(self, platform, number, day, lines):
        """One more order in SiteGiant's part. lines as in MadeUp.orders."""
        self.orders.append((platform, number, day, lines))
        self.net = self.file(self.orders)


def month(got, ym, name="marketplace", which="stores"):
    return next(m for m in got[which]["months"] if m["month"] == ym)["views"][name]


def week(got, monday, name="marketplace", which="stores"):
    return next(w for w in got[which]["weeks"] if w["week_start"] == monday)["views"][name]


# 109.00 with GST is 100.00 without it.
def line(units=1, back=0, price=10900, returns=0):
    return ["JACKET-M", units, back, back, price, 0, returns, 0, 0, 0, 0, 0, 0, 1000]


class TheMarketplaceLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Books()
        cls.got = cls.fx.out()

    def test_each_month_is_the_one_on_home_and_in_the_report_to_the_cent(self):
        for ym in MONTHS:
            v = month(self.got, ym)
            self.assertEqual(cents(v["sales"]), self.got["home"][ym], ym)
            self.assertEqual(v["sales"], self.got["raw"][ym]["sales"], ym)
            self.assertEqual(v["units"], self.got["table"][ym]["units"], ym)
        self.assertGreater(len({month(self.got, ym)["sales"] for ym in MONTHS}), 3, "each month has a figure of its own")

    def test_weeks_months_and_orders_all_follow_the_same_orders(self):
        for ym in ("2026-08", "2026-09", "2026-10"):
            v = month(self.got, ym)
            self.assertEqual(v["documents"], self.got["raw"][ym]["orders"], ym)
            self.assertEqual(v["average_basket"], round(cents(v["sales"]) / v["documents"]) / 100, ym)
        # 3 August to 8 November is every day with a sale.
        weeks = [w["views"]["marketplace"] for w in self.got["stores"]["weeks"]]
        self.assertEqual(sum(cents(w["sales"]) for w in weeks), sum(self.got["home"].values()))
        self.assertEqual(sum(w["documents"] for w in weeks), sum(m["orders"] for m in self.got["raw"].values()))

    def test_the_top_items_of_a_week_are_those_of_its_orders(self):
        top = week(self.got, "2026-11-02")["top_items"]
        self.assertEqual([(i["item_code"], i["units"], i["sales"]) for i in top], [("SOCK-S", 1, 11)])
        many = [[i["sales"] for i in w["views"]["marketplace"]["top_items"]] for w in self.got["stores"]["weeks"]]
        self.assertGreater(max(len(set(x)) for x in many), 2)
        self.assertEqual(many, [sorted(x, reverse=True) for x in many], "the highest sales first")

    def test_the_other_stores_and_the_files_stay_as_they_are(self):
        self.assertTrue(self.got["untouched"])
        for kind in ("weeks", "months"):
            for new, old in zip(self.got["stores"][kind], self.got["was"][kind]):
                self.assertEqual({k: v for k, v in new["views"].items() if k != "marketplace"}, {k: v for k, v in old["views"].items() if k != "marketplace"})
        self.assertNotIn(str(AUTOCOUNT), json.dumps(self.got["stores"]))

    def test_month_against_month_before_is_homes_too(self):
        for ym in ("2026-09", "2026-10"):
            r = next(r for r in self.got["compare"][ym]["rows"] if r["name"] == "marketplace")
            before = MONTHS[MONTHS.index(ym) - 1]
            self.assertEqual((r["sales"], r["then"]), (self.got["home"][ym], self.got["home"][before]))
        now = self.got["compare"]["2026-11"]
        r = next(r for r in now["rows"] if r["name"] == "marketplace")
        self.assertTrue(now["sameDays"])
        self.assertEqual(r["sales"], 1100)
        self.assertEqual(r["then"], sum(self.placed(d) for d in range(1, 11)), "the same ten days of October, by the day of the order")

    def placed(self, day):
        """What the lines of one day of October add up to in the shared rows, by a way of its own: SiteGiant's orders, without GST."""
        got = 0
        for m in self.fx.net["sitegiant"]["months"]:
            for o in m["orders"]:
                if o[1] == "2026-10-%02d" % day:
                    got += self.net_of[o[0]]
        return got

    @property
    def net_of(self):
        if not hasattr(type(self), "_net"):
            js = "const HN=require(process.argv[1]+'/hub/hub_marketplace.js');let s='';process.stdin.on('data',c=>s+=c).on('end',()=>{const n=JSON.parse(s);console.log(JSON.stringify(Object.fromEntries(HN.items(n,HN.parse(n)).block.orders.map(o=>[o.number,o.lines.reduce((t,l)=>t+l.net,0)]))))})"
            type(self)._net = json.loads(subprocess.run(["node", "-e", js, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps(self.fx.net), capture_output=True, text=True, encoding="utf-8", timeout=60, check=True).stdout)
        return type(self)._net


class RealNightlyFiles(unittest.TestCase):
    """The store tables as the nightly job writes them, read on 12 October and cut to 11 October."""

    def test_the_running_month_has_sales_and_units_only_and_ends_on_the_last_finished_day(self):
        from tests.test_hub_finished import all_lines, built
        fx = Books()
        fx.feed, fx.days = built([r for r in all_lines() if r["doc_date"] <= "2026-10-12"], "2026-10-12T02:40:00")[:2]
        fx.net = fx.file([(SHOP, "S-%d" % n, "2026-10-%02d" % n, [line(price=price)]) for n, price in ((3, 10900), (11, 21800), (12, 32700))])
        got = fx.out()
        self.assertTrue(got["on"], got["why"])
        for ym, cents_ in got["home"].items():
            self.assertEqual(cents(month(got, ym)["sales"]), cents_, ym)
        now = month(got, "2026-10")
        self.assertEqual(sorted(now), ["own", "sales", "units"], "no number of sales in a month that still runs, as for every store")
        self.assertRegex(now["own"], r"^\d+ of \d+ orders from AutoCount$")


class Returns(unittest.TestCase):
    def test_a_return_that_autocount_never_booked_comes_off(self):
        fx = Books()
        base = fx.out()
        fx.invoice(SHOP, "NEVER-BOOKED", "IV-NB", "2026-10-13", [["JACKET-M", "Made-up Jacket M", 2, 200.0, 20.0, 0, 0, 0]])
        fx.sell(SHOP, "NEVER-BOOKED", "2026-10-13", [line(units=2, back=1, price=21800, returns=-10900)])
        got = fx.out()
        for now, was in ((month(got, "2026-10"), month(base, "2026-10")), (week(got, "2026-10-12"), week(base, "2026-10-12"))):
            self.assertEqual((cents(now["sales"]) - cents(was["sales"]), now["units"] - was["units"], now["documents"] - was["documents"]), (10000, 1, 1))
        self.assertEqual(cents(month(got, "2026-10")["sales"]), got["home"]["2026-10"])

    def test_one_booked_as_an_expense_line_comes_off_once(self):
        """Somebody put the refund on a line without an item. SiteGiant has the return, so AutoCount's line changes nothing here."""
        fx = Books()
        fx.invoice(SHOP, "AS-EXPENSE", "IV-EX", "2026-10-13", [["JACKET-M", "Made-up Jacket M", 1, 100.0, 10.0, 0, 0, 0]])
        fx.sell(SHOP, "AS-EXPENSE", "2026-10-13", [line(back=1, returns=-10900)])
        without = fx.out()
        fx.invoice(SHOP, "AS-EXPENSE", "CN-EX", "2026-11-04", [], "CN")
        order = next(o for m in fx.feed["months"] if m["month"] == "2026-11" for o in m["orders"] if o["mp_order_id"] == "AS-EXPENSE")
        order["documents"][0]["fees"] = [["Refund", -100.0]]
        got = fx.out()
        self.assertEqual(got["stores"], without["stores"])
        self.assertEqual(cents(month(got, "2026-10")["sales"]), got["home"]["2026-10"])

    def test_an_order_that_came_back_whole_still_counts_as_a_sale_as_on_home(self):
        fx = Books()
        was = week(fx.out(), "2026-10-26")
        fx.sell(SHOP, "ALL-BACK", "2026-10-28", [line(back=1, returns=-10900)])
        now = week(fx.out(), "2026-10-26")
        self.assertEqual((now["sales"], now["units"], now["documents"]), (was["sales"], was["units"], was["documents"] + 1))


class TheTurnOfAMonthAndAWeek(unittest.TestCase):
    def test_an_order_counts_on_its_own_day_and_not_on_that_of_its_invoice(self):
        fx = Books()
        base = fx.out()
        fx.invoice(LAZ, "TURN", "IV-TURN", "2026-10-05", [["JACKET-M", "Made-up Jacket M", 1, 100.0, 10.0, 0, 0, 0]])
        fx.sell(LAZ, "TURN", "2026-09-30", [line()])                          # a Wednesday; its invoice is of the next week and month
        fx.sell(LAZ, "SUNDAY", "2026-10-04", [line()])
        got = fx.out()
        more = lambda read, *at: cents(read(got, *at)["sales"]) - cents(read(base, *at)["sales"])  # noqa: E731
        self.assertEqual([more(month, "2026-09"), more(month, "2026-10")], [10000, 10000])
        self.assertEqual([more(week, "2026-09-28"), more(week, "2026-10-05")], [20000, 0], "both are of the week of 28 September, which holds two months")

    def test_a_credit_note_of_the_next_month_stays_with_its_order(self):
        got = Books().out()          # OLD-AUGUST: sold 20 August, credit note 4 September; only AutoCount has it
        self.assertEqual(month(got, "2026-08")["sales"], 27.0)
        self.assertEqual(cents(month(got, "2026-08")["sales"]), got["home"]["2026-08"])
        self.assertEqual(week(got, "2026-08-17")["sales"], 27.0)


class OnlyAReturn(unittest.TestCase):
    def test_a_credit_note_of_a_sale_before_the_files_is_money_back_and_no_sale(self):
        fx = Books()
        base = fx.out()
        fx.invoice(SHOP, "FROM-JULY", "CN-JULY", "2026-08-12", [["CAP-ONE", "Made-up Cap", -1, -10.0, -4.0, 0, 0, 0]], "CN")
        got = fx.out()
        now, was = week(got, "2026-08-10"), week(base, "2026-08-10")
        self.assertEqual((now["sales"], now["units"], now["documents"], now["average_basket"], now["own"]), (-10, -1, 0, None, "AutoCount's figure"))
        self.assertEqual((was["sales"], was["documents"]), (0, 0))
        aug = month(got, "2026-08")
        self.assertEqual((aug["sales"], aug["documents"], aug["average_basket"]), (17, 1, 17))
        self.assertEqual((cents(aug["sales"]), aug["documents"]), (got["home"]["2026-08"], got["raw"]["2026-08"]["orders"]))


class VouchersOnNoItem(unittest.TestCase):
    def test_those_of_an_order_only_autocount_has_come_off_its_week_and_its_month(self):
        fx = Books()
        base = fx.out()
        fx.invoice(SHOP, "LOOSE", "IV-LOOSE", "2026-10-29", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, 0, 0, 0]])
        fx.feed["months"][2]["orders"][-1]["documents"][0]["discounts"] = [["Voucher", -3.0]]
        got = fx.out()
        for read, at in ((month, "2026-10"), (week, "2026-10-26")):
            self.assertEqual(cents(read(got, at)["sales"]) - cents(read(base, at)["sales"]), 900, at)
        self.assertEqual(cents(month(got, "2026-10")["sales"]), got["home"]["2026-10"])


class WhoseFigureItIs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Books()
        cls.got = cls.fx.out()

    def test_a_week_and_a_month_before_sitegiants_first_day_say_so(self):
        self.assertEqual(week(self.got, "2026-08-17")["own"], "AutoCount's figure")
        self.assertEqual(month(self.got, "2026-08")["own"], "AutoCount's figure")
        self.assertEqual((week(self.got, "2026-09-07")["own"], month(self.got, "2026-10")["own"]), ("", ""))

    def test_new_orders_that_only_autocount_has_are_counted_beside_the_figure(self):
        self.assertEqual(month(self.got, "2026-11")["own"], "AutoCount's figure", "all of it is one new order")
        fx = Books()
        fx.invoice(SHOP, "LATE", "IV-LATE", "2026-10-29", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, 0, 0, 0]])
        got = fx.out()
        n = month(got, "2026-10")["documents"]
        self.assertEqual(month(got, "2026-10")["own"], "1 of %d orders from AutoCount" % n)
        self.assertEqual(cents(month(got, "2026-10")["sales"]), got["home"]["2026-10"])

    def test_the_comparison_says_it_for_each_of_its_two_months(self):
        rows = {ym: next(r for r in self.got["compare"][ym]["rows"] if r["name"] == "marketplace") for ym in ("2026-09", "2026-10", "2026-11")}
        self.assertEqual([(r["own"], r["thenOwn"]) for r in rows.values()], [("", "AutoCount's figure"), ("", ""), ("AutoCount's figure", "")])
        self.assertEqual({r.get("own", "") for ym in rows for r in self.got["compare"][ym]["rows"] if r["name"] != "marketplace"}, {""})

    def test_refused_or_missing_the_line_stays_autocounts_and_says_so_beside_every_figure(self):
        broken = copy.deepcopy(self.fx.net)
        broken["sitegiant"]["months"][0]["totals"]["net_sale"] += 1
        for net, why, said in ((broken, "refused", "could not be used, because they do not add up"), (None, "missing", "was not found")):
            got = self.fx.out(net)
            self.assertEqual((got["on"], got["why"]), (False, why))
            for kind in ("weeks", "months"):
                for new, old in zip(got["stores"][kind], got["was"][kind]):
                    self.assertEqual(new["views"], dict(old["views"], marketplace=dict(old["views"]["marketplace"], own="AutoCount's figure")))
            r = next(r for r in got["compare"]["2026-10"]["rows"] if r["name"] == "marketplace")
            self.assertEqual((r["own"], r["thenOwn"]), ("AutoCount's figure",) * 2)
            self.assertIn(said, got["words"]["note"])
            self.assertIn("a return that was never booked there is still in it", got["words"]["note"])

    def test_the_words_say_what_the_line_counts(self):
        w = self.got["words"]
        self.assertIn("Marketplace is Shopee and Lazada after returns, by the day of the order, the same as on Home.", w["note"])
        self.assertIn("its number of sales counts orders", w["note"].lower())
        self.assertNotIn("differs from Home", w["note"])
        self.assertIn("for Marketplace it counts the orders with goods sold, and the average basket is after returns", w["how"])
        self.assertIn("a return that was never booked there is still in", w["workbook"], "the weekly workbook is made from AutoCount")
        self.assertNotIn("for Marketplace it counts", self.fx.out(None)["words"]["how"])

    def test_the_mark_is_in_the_cell_and_a_column_of_its_own_in_excel(self):
        self.assertEqual(self.got["marks"], ["", '<div class="small muted"><span data-xsub="Marketplace, whose figure">AutoCount\'s &lt;figure&gt;</span></div>'])

    def test_ask_claude_gets_the_same_figures_and_marks(self):
        rows = {m["month"]: m["by_store"]["MARKETPLACE"] for m in self.got["ask"]["store_months"]}
        self.assertEqual({ym: r["sales_sgd"] for ym, r in rows.items()}, {ym: c / 100 for ym, c in self.got["home"].items()})
        self.assertEqual(rows["2026-08"]["whose_figure"], "AutoCount's figure")
        self.assertNotIn("whose_figure", rows["2026-10"])
        aug = next(w for w in self.got["ask"]["store_weeks"] if w["week"].startswith("2026-08-17"))
        self.assertEqual(aug["by_store"]["MARKETPLACE"]["whose_figure"], "AutoCount's figure")


if __name__ == "__main__":
    unittest.main()
