"""Offline tests for scripts/marketplace_order_sales.py: Shopee and Lazada sales per order for the sales emails (#292 row 197).

The made-up weekly file and sales feed are the Hub's own test data (tests/test_hub_figures.py). The figures are compared
with the Hub's code, run by Node, so an email and the Hub cannot show two figures for one month. A missing Node fails
the tests. Nothing here reads a real file or the network.
"""

import copy
import json
import subprocess
import sys
import unittest
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "scripts"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import marketplace_order_sales as mos  # noqa: E402
from tests.test_hub_figures import Files  # noqa: E402

DATA_FROM, LAST = date(2026, 8, 1), date(2026, 11, 10)

# The Hub's answer: whether it uses the file, the net of every order, day and item, and the word of each month.
HUB = r"""
const D = process.argv[1], HM = require(D + '/hub/hub_metrics.js'), M = require(D + '/hub/hub_marketplace.js'), F = require(D + '/hub/hub_figures.js'), FD = require(D + '/hub/hub_finished.js');
const jobs = JSON.parse(require('fs').readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(jobs.map((job) => {
  if (job.cut) Object.assign(job, FD.cut(job.feed, job.days));   // as the page does with the nightly files
  let read;
  try { read = M.items(job.net, M.parse(job.net)); } catch (e) { return { on: false }; }
  const sh = M.shared(job.days, job.feed, read);
  if (!sh.on) return { on: false };
  const nets = {}, add = (k, v) => { nets[k] = (nets[k] || 0) + v; };
  sh.orders.forEach((o) => o.lines.forEach((l) => add([o.platform, o.day, l.code.trim().toUpperCase()].join('|'), l.net)));
  const at = {}; sh.days.unallocated_fields.forEach((f, i) => { at[f] = i; });
  const loose = {};
  sh.days.unallocated.filter((u) => u[at.platform]).forEach((u) => { const k = u[at.platform] + '|' + u[at.month]; loose[k] = (loose[k] || 0) + u[at.discounts]; });
  let state = null;
  if (job.states) {
    const f = F.of({ days: job.days, raw: job.feed, model: HM.parseItemDays(job.days), feed: null, read, index: null });
    state = Object.fromEntries(f.raw.months.map((m) => [m.month, Object.fromEntries(Object.keys(m.status).map((p) => [p, m.status[p].state]))]));
  }
  return { on: true, nets, loose, state, sources: sh.orders.map((o) => [o.platform, o.number, o.source]) };
})));
"""


def hub(*jobs):
    done = subprocess.run(["node", "-e", HUB, str(ROOT / "dashboards")], input=json.dumps(jobs), capture_output=True,
                          text=True, encoding="utf-8", timeout=120)
    if done.returncode:
        raise AssertionError("node failed: " + done.stderr[-2500:])
    return json.loads(done.stdout)


def autocount(feed):
    """The feed's documents as the email job hands over its own sales lines: goods lines with their part of the
    vouchers, and what is on no item."""
    lines = []
    for month in feed["months"]:
        for o in month["orders"]:
            for d in o["documents"]:
                at = (o["platform"], o["mp_order_id"] or o["order_id"], date.fromisoformat(d["date"]))
                left = sum(round(x[1] * 100) for x in d["discounts"])
                for p in d["products"]:
                    share = round(p[5] * 100)
                    left -= share
                    lines.append(mos.AutoCountLine(*at, p[0], round(p[3] * 100) + share))
                if left:
                    lines.append(mos.AutoCountLine(*at, None, left))
    return lines


class Base(unittest.TestCase):
    def setUp(self):
        self.fx = Files()

    def sales(self, net=None, last=LAST, data_from=DATA_FROM):
        return mos.MarketSales(mos.read(net or self.fx.net), autocount(self.fx.feed), data_from, last)


class SameAsTheHub(Base):
    def test_every_day_month_and_item_is_the_hubs_figure_to_the_cent(self):
        self.fx.feed["months"][2]["orders"][0]["documents"][0]["discounts"] = [["Voucher", -99.0]]
        self.fx.invoice("Shopee", "LOOSE-VOUCHER", "IV-LOOSE", "2026-11-05", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, 0, -2.5, 0]])
        self.fx.feed["months"][3]["orders"][-1]["documents"][0]["discounts"] = [["Voucher", -3.0]]
        (theirs,), mine = hub({"days": self.fx.days, "feed": self.fx.feed, "net": self.fx.net}), self.sales()
        self.assertTrue(theirs["on"])
        self.assertEqual(theirs["loose"], {"Shopee|2026-11": -300})
        by_day = defaultdict(int)
        for key, cents in theirs["nets"].items():
            platform, day, _ = key.split("|")
            by_day[platform, day] += cents
        by_day["Shopee", "2026-11-05"] -= 300   # the Hub keeps it by month, the email on the day of its order
        checked = 0
        for platform in mos.PLATFORMS:
            for n in range((LAST - DATA_FROM).days + 1):
                day = DATA_FROM + timedelta(days=n)
                self.assertEqual(mine.net(platform, day, day), by_day[platform, day.isoformat()], (platform, day))
                checked += bool(by_day[platform, day.isoformat()])
        self.assertGreater(checked, 90)
        items = defaultdict(int)
        for key, cents in theirs["nets"].items():
            items[key.split("|")[2]] += cents
        items[None] = -300
        self.assertEqual(mine.by_item(DATA_FROM, LAST), dict(items))

    def test_a_month_of_the_file_is_its_net_sales_figure(self):
        mine = self.sales()
        for m in self.fx.net["months"]:
            first = date.fromisoformat(m["month"] + "-01")
            last = (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)
            self.assertEqual(mine.net(m["platform"], first, last), m["figure"][0], m["month"])

    def test_other_gst_rates_and_a_later_change_round_the_same_way(self):
        jobs, mine = [], []
        for gst in (9, 8, 7.5, 0):
            net = copy.deepcopy(self.fx.net)
            net["sitegiant"]["gst_percent"] = gst
            for m, b in zip(net["months"], net["sitegiant"]["months"]):
                whole = round(b["totals"]["net_sale"] * 100 / (100 + gst))
                m["figure"] = [whole - 7, "Confirmed", 5]    # two cents off: the cents are fitted to the month
                m["days"] = [[m["month"] + "-28", whole - 2, "Provisional", 0]]
            jobs.append({"days": self.fx.days, "feed": self.fx.feed, "net": net})
            mine.append(self.sales(net))
        for theirs, sales in zip(hub(*jobs), mine):
            items = defaultdict(int)
            for key, cents in theirs["nets"].items():
                items[key.split("|")[2]] += cents
            self.assertEqual(sales.by_item(DATA_FROM, LAST), dict(items))

    def test_which_months_can_still_change(self):
        for month, platform in (("2026-09", "Shopee"), ("2026-09", "Lazada"), ("2026-10", "Shopee")):
            self.fx.confirm(month, platform)
        self.fx.invoice("Lazada", "NOT-IN-FILE", "IV-NOT", "2026-09-20", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, 0, 0, 0]])
        (theirs,), mine = hub({"days": self.fx.days, "feed": self.fx.feed, "net": self.fx.net, "states": True}), self.sales()
        got = {m["month"]: mine.states(m["month"], {p: s["state"] for p, s in m["status"].items()}) for m in self.fx.feed["months"]}
        self.assertEqual(got, theirs["state"])
        self.assertEqual(got, {
            "2026-08": {"Shopee": "final", "Lazada": "final"},              # AutoCount's own word
            "2026-09": {"Shopee": "final", "Lazada": "provisional"},        # an order the file does not hold
            "2026-10": {"Shopee": "final", "Lazada": "provisional"},        # orders that can still change
            "2026-11": {"Shopee": "final", "Lazada": "final"}})

    def test_a_file_that_does_not_add_up_is_refused_by_both(self):
        def month(net):
            return net["months"][0]

        def block(net):
            return net["sitegiant"]

        def order(net):
            return net["sitegiant"]["months"][0]["orders"][0]
        breaks = {
            "another file": lambda n: n.update(schema="xb.other"),
            "a later version": lambda n: n.update(version=2),
            "no date": lambda n: n.update(autocount_read_on=None),
            "odd return date": lambda n: n.update(returns_to="soon"),
            "a month twice": lambda n: n["months"].append(copy.deepcopy(month(n))),
            "neither word": lambda n: month(n)["figure"].__setitem__(1, "Maybe"),
            "changed while provisional": lambda n: month(n)["figure"].__setitem__(2, 5),
            "half a cent": lambda n: month(n)["figure"].__setitem__(0, 1.5),
            "a day of another month": lambda n: month(n)["days"][0].__setitem__(0, "2026-01-01"),
            "days that do not add up": lambda n: month(n)["days"][0].__setitem__(1, month(n)["days"][0][1] + 2),
            "an order without a reason": lambda n: month(n)["orders"][0].__setitem__(5, ""),
            "a wrong count of orders": lambda n: month(n).update(orders_count=1),
            "a wrong count of open orders": lambda n: month(n).update(open=1),
            "no list of return days": lambda n: n.update(return_days="15"),
            "a later version of the part": lambda n: block(n).update(version=2),
            "no day of the reports": lambda n: block(n).update(reports_read_on=""),
            "no GST": lambda n: block(n).update(gst_percent=100),
            "a column gone": lambda n: block(n)["item_columns"].__setitem__(0, "sku"),
            "a month without a figure": lambda n: block(n)["months"][0].update(month="2026-07"),
            "an order twice": lambda n: block(n)["months"][0]["orders"].append(copy.deepcopy(order(n))),
            "an order of another month": lambda n: order(n).__setitem__(1, "2026-10-01"),
            "items that miss the order": lambda n: order(n)[7][0].__setitem__(4, order(n)[7][0][4] + 1),
            "items that miss the payout": lambda n: order(n)[7][0].__setitem__(7, order(n)[7][0][7] + 1),
            "an item without a code": lambda n: order(n)[7][0].__setitem__(0, " "),
            "more back than sold": lambda n: order(n)[7][0].__setitem__(2, 9),
            "a wrong total": lambda n: block(n)["months"][0]["totals"].update(payout=1),
            "orders that miss the month": lambda n: [month(n)["figure"].__setitem__(0, month(n)["figure"][0] + 9),
                                                     month(n)["days"][0].__setitem__(1, month(n)["figure"][0])],
            "an order before the sales start": lambda n: None,
            "no part of SiteGiant": lambda n: n.pop("sitegiant"),
        }
        jobs, mine = [], []
        for name, spoil in breaks.items():
            net, days, start = copy.deepcopy(self.fx.net), self.fx.days, DATA_FROM
            spoil(net)
            if name == "an order before the sales start":
                days, start = dict(days, data_from="2026-09-15"), date(2026, 9, 15)
            jobs.append({"days": days, "feed": self.fx.feed, "net": net})
            try:
                self.sales(net, data_from=start)
                mine.append(True)
            except mos.Unusable as problem:
                self.assertIn(problem.code, ("absent", "refused"))
                mine.append(False)
        self.assertEqual([h["on"] for h in hub(*jobs)], [False] * len(breaks))
        self.assertEqual(dict(zip(breaks, mine)), dict.fromkeys(breaks, False))


class OrdersOnlyAutoCountHas(Base):
    def test_an_order_in_both_counts_once_and_its_credit_note_with_it(self):
        before = self.sales().net("Shopee", DATA_FROM, LAST)
        self.fx.invoice("Shopee", "PART-RETURN", "CN-LATER", "2026-11-02", [["JACKET-M", "Made-up Jacket M", -1, -90.0, -30.0, 0, 0, 0]], "CN")
        self.assertEqual(self.sales().net("Shopee", DATA_FROM, LAST), before)

    def test_a_credit_note_counts_on_the_day_of_its_order(self):
        # AutoCount only: the August order's invoice (20 Aug) and its credit note (4 Sep).
        mine, aug, sep = self.sales(), date(2026, 8, 20), date(2026, 9, 4)
        self.assertEqual(mine.net("Shopee", aug, aug), 5400 - 2700)
        self.assertEqual(sum(o.day == sep and o.source == mos.AUTOCOUNT for o in mine.orders), 0)

    def test_what_the_file_does_not_hold_is_counted_by_month(self):
        mine = self.sales()
        self.assertEqual(mine.missing(date(2026, 8, 1), LAST), {("2026-08", "Shopee"): (1, False), ("2026-11", "Shopee"): (1, False)})
        self.fx.invoice("Shopee", "LATE-ONE", "IV-LATE", "2026-10-30", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, 0, 0, 0]])
        self.assertEqual(self.sales().missing(date(2026, 10, 1), LAST), {("2026-10", "Shopee"): (1, True), ("2026-11", "Shopee"): (1, False)})

    def test_days_after_the_last_finished_day_wait(self):
        early = date(2026, 10, 20)
        mine = self.sales(last=early)
        self.assertEqual(mine.net("Shopee", early + timedelta(days=1), LAST), 0)
        self.assertEqual(mine.net("Shopee", DATA_FROM, early), self.sales().net("Shopee", DATA_FROM, early))

    def test_the_day_sitegiant_was_read(self):
        self.assertEqual(self.sales().read_on, date(2026, 11, 9))


if __name__ == "__main__":
    unittest.main()
