"""Offline tests for SiteGiant's payment reports on the Hub: from the payout to the margin (dashboards/hub/hub_payments.js, #520 row 96).

Two sources, both made up. The real monthly tool writes the first files (the orders of test_marketplace_sales.py), so a change to
the key `payment_reports` shows here. The other files are those of test_hub_figures.py with the payment reports of the same
orders beside them, worked out here a second way, so the page's margin can be held against Home's. Node runs the real modules.
No network. A missing Node fails the tests.
"""

import copy
import html
import json
import re
import subprocess
import sys
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_marketplace_sales as made_up  # noqa: E402
from tests.test_hub_figures import LAZ, SHOP, Files, cents  # noqa: E402

DRIVER = r"""
const D = process.argv[1], hub = (n) => require(D + '/hub/' + n + '.js');
const HM = hub('hub_metrics'), FD = hub('hub_finished'), HN = hub('hub_marketplace'), HF = hub('hub_figures'), HT = hub('hub_tables'), HX = hub('hub_xlsx'), N = hub('hub_notes'), W = hub('hub_words'), C = require(D + '/shared/xb_columns.js').make(W), HP = hub('hub_payments');
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), net = HN.parse(job.net), read = HP.read(job.net, net);
  let f = null;
  if (job.days) {
    const cut = FD.cut(job.feed, job.days);
    f = HF.of({ days: cut.days, raw: cut.feed, model: HM.parseItemDays(cut.days), feed: null, read: HN.items(job.net, net), index: null });
    if (job.other) f.raw.months.forEach((m) => { m.platforms.Shopee.cost += job.other; });
  }
  const all = new Set(job.all || []);
  const ui = { esc, isAll: (k) => all.has(k) || all.has('*'), allBtn: (k, n, what) => '<button data-showall="' + esc(k) + '">Show all ' + n + ' ' + what + '</button>', tbar: (t, r) => '<div class="tbar"><h3>' + esc(t) + '</h3>' + (r || '') + '</div>',
    guide: () => N.guide(W.GUIDES.payments, 'payGuide'), search: (q) => '<input id="netQ" value="' + esc(q) + '">' };
  const view = (c) => HP.view(read.data, { month: c.month, platform: c.platform || 'all', sg: f && f.sg, market: f && f.raw });
  const out = job.calls.map((c) => {
    if (c.fn === 'read') return read;
    if (c.fn === 'market') return f.raw.months.find((m) => m.month === c.month).platforms;
    if (c.fn === 'line') return HP.line(read, 'HUB-TEST');
    if (c.fn === 'view') return view(c);
    if (c.fn === 'html') return HP.html(view(c), Object.assign({ tab: 'way', open: {}, query: '' }, c.sel), ui);
    if (c.fn === 'snapshot') return HP.snapshot(view(c));
    if (c.fn === 'file') return HP.file(view(c)).map((x) => HT.sheet(x));
    if (c.fn === 'xlsx') return HX.build({ sheets: HP.file(view(c)).map((x) => HT.sheet(x)) }).length;
    if (c.fn === 'means') return c.pairs.map((x) => C.meaning(x[0], x[1]));
    if (c.fn === 'press') return c.keys.reduce((o, k) => HP.press(o, k), {});
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def run(net, *calls, fx=None, all_=(), other=0):
    job = {"net": net, "calls": calls, "all": list(all_), "other": other}
    if fx:
        job.update(days=fx.days, feed=fx.feed)
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps(job), capture_output=True, text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2500:])
    return json.loads(p.stdout)


def number(text):
    return round(float(text.replace(",", "")) * 100)


def plain(h):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", h))).strip()


# ---- The payment reports of the made-up files, worked out here from the same orders.
SHOPEE_COLUMNS = [["Shopee Shipping Charge (SGD)", "shipping", 1], ["Service Fee (SGD)", "fees", -1], ["Transaction Fee (SGD)", "fees", -1], ["Commission Fee (SGD)", "fees", -1], ["Shopee Voucher (SGD)", "information", 0],
                  ["AMS Commission Fee (SGD)", "affiliate", -1], ["Order Adjustment Amount (SGD)", "other", 1], ["Shopee Payout Amount (SGD)", "payout", 0]]
LAZADA_COLUMNS = [["Item Price Credit", "sale", 1], ["Commission", "fees", 1], ["Payment Fee", "fees", 1], ["Promotional Charges Vouchers", "sale", 1], ["SPA program Fee", "fees", 1], ["Shipping Fee Paid by Seller", "shipping", 1],
                  ["Reversal Item Price", "refund", 1], ["Sponsored Affiliates", "affiliate", 1], ["Lost Claim", "other", 1]]
LATER, WHOLE = "refund only on the return list", "the order came back whole, and Lazada's report still holds a part of it"
STEPS = ("payout", "fees", "affiliate", "shipping", "other", "unpaid_shipping", "sale", "difference", "net_sale")
CHARGES = ("fees", "affiliate", "shipping", "other", "unpaid_shipping")


class Reports(Files):
    """September and October on both platforms. By hand: a refund that is only on the return list, an order that came back whole, a
    lost parcel, a cancelled order that only the payment report has, with shipping of the buyer, and an order that is there twice."""
    # number: (sale, fee) more in SiteGiant's report than we count, and why
    MORE = {"SHOPEE-2026-10-03": (5450, 545, LATER), "SHOPEE-2026-10-07": (1090, 109, LATER), "LAZADA-2026-10-05": (545, 0, WHOLE)}
    ONLY_REPORT, TWICE = "ONLY-REPORT", "LAZADA-2026-09-02"

    def __init__(self):
        super().__init__()
        self.net["payment_reports"] = self.reports()

    def amounts(self, platform, line_sums, more):
        price, off, back, commission, payment, programme, shipping, other, affiliate = line_sums
        commission += more[1]
        if platform == SHOP:
            sale = price + off + back + more[0]
            return [-shipping, programme, payment, commission, 50, affiliate, -other, sale - commission - payment - programme - shipping - other - affiliate]
        return [price + more[0], -commission, -payment, off, -programme, -shipping, back, -affiliate, -other]

    def order(self, platform, number, day, status, amounts, sale_less=0, why="", unpaid=0):
        columns = SHOPEE_COLUMNS if platform == SHOP else LAZADA_COLUMNS
        step = {k: -sum(a * sign for a, (_, kind, sign) in zip(amounts, columns) if kind == k) for k in ("fees", "affiliate", "shipping", "other")}
        payout = amounts[-1] if platform == SHOP else sum(amounts)
        sale = payout + sum(step.values()) + unpaid
        return [number, day, status, payout, step["fees"], step["affiliate"], step["shipping"], step["other"], unpaid, sale, -sale_less, sale - sale_less, why, why and why + " -1.00", amounts]

    def reports(self):
        months = []
        for m in self.net["months"]:
            ym, platform, columns = m["month"], m["platform"], SHOPEE_COLUMNS if m["platform"] == SHOP else LAZADA_COLUMNS
            orders, twice = [], []
            for p, number_, day, lines in self.orders:
                if (p, day[:7]) == (platform, ym):
                    more = self.MORE.get(number_, (0, 0, ""))
                    orders.append(self.order(p, number_, day, "Completed" if lines else "Cancelled", self.amounts(p, [sum(line[i] for line in lines) for i in range(4, 13)], more), more[0], more[2]))
                    if number_ == self.TWICE:
                        twice.append(copy.deepcopy(orders[-1]))
            if (platform, ym) == (self.lost[0], self.lost[2][:7]):
                orders.append(self.order(platform, self.lost[1], self.lost[2], "Lost", [0] * 8 + [self.lost[3]]))
            if (platform, ym) == (SHOP, "2026-10"):
                orders.append(self.order(platform, self.ONLY_REPORT, "2026-10-20", "Cancelled", [199] + [0] * 7, unpaid=199))
            months.append(self.block(ym, platform, columns, orders, twice, m["figure"][0] + m["figure"][2]))
        return {"version": 1, "gst_percent": 9, "not_included": ["Shopee and Lazada ads", "campaign and marketing packages", "Lazada's programme fee", "vouchers that are repaid to the platform"], "months_missing": [],
                "order_columns": ["number", "day", "status", *STEPS, "why", "note", "amounts"], "months": months}

    @staticmethod
    def block(ym, platform, columns, orders, twice, figure):
        at = {k: i + 3 for i, k in enumerate(STEPS)}
        total = lambda k, rows: sum(r[at[k]] for r in rows)  # noqa: E731
        behind = lambda k, rows: sum(1 for r in rows if r[at[k]])  # noqa: E731
        step = lambda name, says, amount, n, whole=False: {"step": name, "says": says, "cents": amount, "orders": n, "total": whole}  # noqa: E731
        steps = [step("payout", "Payout in SiteGiant's payment report", total("payout", orders + twice), behind("payout", orders + twice))]
        steps += [step(k, k, total(k, orders), behind(k, orders)) for k in CHARGES if k != "unpaid_shipping" or total(k, orders)]
        if twice:
            steps.append(step("twice", "Orders that the report has twice", -total("payout", twice), len(twice)))
        steps.append(step("sale", "Sale in SiteGiant's payment report, after the refunds it shows", total("sale", orders), behind("sale", orders), True))
        reasons = defaultdict(list)
        for r in orders:
            if r[at["difference"]]:
                reasons[r[at["net_sale"] + 1]].append(r)
        steps += [step("difference", why, total("difference", rows), len(rows)) for why, rows in reasons.items()]
        net = total("net_sale", orders)
        steps += [step("net_sale", "Our net sales with GST", net, behind("net_sale", orders), True), step("gst", "GST", figure - net, None), step("net_sales", "Net sales, as the month has them now", figure, None, True)]
        # A column without an amount is only named.
        sums = [sum(r[-1][i] for r in orders + twice) for i in range(len(columns))]
        used = [i for i in range(len(columns)) if any(r[-1][i] for r in orders + twice)]
        for r in orders + twice:
            r[-1] = [r[-1][i] for i in used]
        return {"month": ym, "platform": platform, "read_on": "2026-11-09", "columns": [columns[i] for i in used], "without_amounts": [c[0] for i, c in enumerate(columns) if i not in used] + ["Import Duty (SGD)"],
                "totals": [sums[i] for i in used], "steps": steps, "orders": orders, "twice": twice}

    def month(self, ym, platform, net=None):
        return next(m for m in (net or self.net)["payment_reports"]["months"] if (m["month"], m["platform"]) == (ym, platform))

    def ask(self, *calls, net=None, all_=(), other=0):
        return run(self.net if net is None else net, *calls, fx=self, all_=all_, other=other)


OCT = {"month": "2026-10"}


def lines_of(v):
    return {line["key"]: line for line in v["lines"]}


def closed(h):
    """The page without what stands in its opened rows, tables inside them included."""
    out, depth, at = "", 0, 0
    for m in re.finditer(r'<tr class="opened"|<tr\b|</tr>', h):
        if not depth and m.group(0) == '<tr class="opened"':
            out, depth = out + h[at:m.start()], 1
        elif depth:
            depth += -1 if m.group(0) == "</tr>" else 1
            at = m.end()
    return out + h[at:]


def rows_of(h, table="netWay"):
    """[(label, [figure, ...])] of the lines of a table on screen, without what stands in an opened row."""
    body = re.search(r'<table[^>]*id="%s".*?<tbody>(.*?)</tbody></table>' % table, closed(h), re.S).group(1)
    rows = [r for r in re.findall(r"<tr.*?</tr>", body, re.S) if 'class="book"' not in r]
    return [(plain(re.sub(r'<span class="under">.*?</span>', "", re.search(r"<td.*?</td>", r, re.S).group(0))), [plain(c) for c in re.findall(r'<td class="n[^"]*">(.*?)</td>', r, re.S)]) for r in rows]


class TheToolsOwnFile(made_up.SalesCase):
    """The key as scripts/marketplace_match.py writes it."""

    LAZADA = "900000000001"

    def orders(self):
        self.shopee_sold("2611FAKE000001", 10900, commission=981, service=327, transaction=218, ams=218, charge=-429, paid_shipping=199, reverse=299, adjustment=-447)
        self.shopee_sold("2611FAKE000002", 5450, refund=-2725, items=[("SKU-A", 2, 5450)])
        self.shopee_sold("2611FAKE000003", 10900, commission=981)
        self.came_back("2611FAKE000003", "SKU-A")
        self.lazada_row(self.LAZADA, status="Returned", price=10900, back=-10900, cofund=545, commission=-981, commission_back=981, shipping=-327)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 11445)])
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")

    def test_every_column_and_every_step_reach_the_page(self):
        self.orders()
        self.run_sales()
        net = self.net_sales_file()
        read, v, *pages = run(net, {"fn": "read"}, {"fn": "view", "month": "2026-11"}, *[{"fn": "html", "month": "2026-11", "sel": {"tab": t}} for t in ("way", "columns")])
        self.assertEqual((read["why"], read["detail"]), ("", ""))
        lines = {k: x["cells"] for k, x in lines_of(v).items()}
        for i, platform in enumerate(("Shopee", "Lazada")):
            report, steps = self.report(platform), {s["step"]: s["cents"] for s in self.report(platform)["steps"]}
            self.assertEqual([lines[k][i] for k in ("payout", "sale", "net_sale", "gst", "net_sales")], [steps[k] for k in ("payout", "sale", "net_sale", "gst", "net_sales")])
            shown = plain(pages[1])
            for column in report["totals"]:
                self.assertIn(html.unescape(column), shown, "every column of the report is on the page")
            part = next(p for p in v["parts"] if p["platform"] == platform)
            self.assertEqual({c["name"]: c["total"] for c in part["columns"]}, {c: n for c, n in report["totals"].items() if c not in report["without_amounts"]})
        self.assertIn("Refunds after the payout", plain(run(net, {"fn": "html", "month": "2026-11", "sel": {"open": {"counted": True}}})[0]))


class FromPayoutToMargin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Reports()

    def test_each_total_is_where_the_lines_before_it_lead(self):
        for ym in ("2026-09", "2026-10"):
            for i in (0, 1):
                v = self.fx.ask({"fn": "view", "month": ym})[0]
                at, seen = 0, []
                for line in v["lines"]:
                    if line["unit"] == "pct":
                        continue
                    if line["total"]:
                        self.assertEqual(at, line["cells"][i], (ym, i, line["key"]))
                        seen.append(line["key"])
                    at = line["cells"][i] if line["total"] else at + (line["cells"][i] or 0)
                    if line["lines"]:
                        self.assertEqual(sum(s["cells"][i] or 0 for s in line["lines"]), line["cells"][i] or 0, (ym, i, line["key"]))
                self.assertEqual(seen, ["sale", "net_sale", "net_sales", "profit"])

    def test_the_steps_are_the_files_own(self):
        v = self.fx.ask(dict(OCT, fn="view"))[0]
        lines = lines_of(v)
        for i, platform in enumerate((SHOP, LAZ)):
            steps = defaultdict(int)
            for s in self.fx.month("2026-10", platform)["steps"]:
                steps[s["step"]] += s["cents"]
            self.assertEqual([lines[k]["cells"][i] for k in ("payout", "charges", "sale", "counted", "net_sale", "gst", "net_sales")],
                             [steps["payout"], sum(steps[k] for k in CHARGES), steps["sale"], steps["difference"], steps["net_sale"], steps["gst"], steps["net_sales"]], platform)
        self.assertEqual([s["cells"] for s in lines["counted"]["lines"]], [[-6540, None], [None, -545]])
        self.assertEqual([s["title"] for s in lines["counted"]["lines"]], ["Refunds after the payout", "Orders that came back whole"])
        self.assertEqual([s["orders"] for s in lines["counted"]["lines"]], [[2, 0], [0, 1]])

    def test_the_margin_is_homes_to_the_cent(self):
        self.fx = Reports()
        self.fx.invoice(SHOP, "NEW-IN-OCTOBER", "IV-NEWOCT", "2026-10-25", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0]])
        for ym in ("2026-09", "2026-10"):
            v, market = self.fx.ask({"fn": "view", "month": ym}, {"fn": "market", "month": ym})
            lines = lines_of(v)
            for i, p in enumerate((SHOP, LAZ)):
                home = market[p]
                new = (lines["new"]["cells"][i] or 0) if "new" in lines else 0
                self.assertEqual([lines["net_sales"]["cells"][i] + new, lines["hub_fees"]["cells"][i], lines["cost"]["cells"][i], lines["profit"]["cells"][i]],
                                 [cents(home["sales"]), cents(home["fees"]), -cents(home["cost"]), cents(home["profit_after_fees"])], (ym, p))
                self.assertAlmostEqual(lines["margin"]["cells"][i], home["margin_after_fees"], 9)
            self.assertEqual("new" in lines, ym == "2026-10")
        self.assertEqual((lines["new"]["cells"], lines["new"]["orders"]), ([1100, None], [1, 0]))
        page = self.fx.ask(dict(OCT, fn="html", sel={"open": {"new": True}}))[0]
        self.assertIn("NEW-IN-OCTOBER", page)

    def test_the_fees_of_the_report_lead_to_the_fees_in_the_margin(self):
        lines = {s["key"]: s for s in lines_of(self.fx.ask(dict(OCT, fn="view"))[0])["hub_fees"]["lines"]}
        by = {s["title"]: s for s in lines.values()}
        charges = lines_of(self.fx.ask(dict(OCT, fn="view"))[0])["charges"]["cells"]
        self.assertEqual(by["Fees and shipping in SiteGiant's report"]["cells"], [-n for n in charges])
        self.assertEqual((by["Refunds after the payout"]["cells"], by["Refunds after the payout"]["orders"]), ([654, None], [2, 0]))
        self.assertEqual((by["Paid for orders without goods"]["cells"], by["Paid for orders without goods"]["orders"]), ([None, -4360], [0, 1]))
        self.assertNotIn("No reason found", by)

    def test_the_first_look_is_short_and_says_what_is_not_in_it(self):
        page = self.fx.ask(dict(OCT, fn="html"))[0]
        self.assertEqual([r[0].lstrip("▸ ") for r in rows_of(page)], ["Payout in SiteGiant's report", "Fees and shipping, taken off before the payout", "Sale in SiteGiant's report", "What we count in another way", "Net sales with GST",
                                                                      "GST", "Net sales", "Fees and shipping, without GST", "Cost of the goods", "Profit after fees", "Margin after fees"])
        words = plain(page)
        self.assertIn("The margin is before ads. SiteGiant does not have these costs, so they are in no line here: Shopee and Lazada ads, campaign and marketing packages, Lazada's programme fee, vouchers that are repaid to the platform.", words)
        self.assertNotIn("Service Fee (SGD)", words)
        self.assertNotRegex(page, "undefined|NaN|>null<")

    def test_a_press_opens_the_steps_then_the_orders(self):
        order = "SHOPEE-2026-10-03"
        page, deep, card = self.fx.ask(*[dict(OCT, fn="html", sel={"open": dict.fromkeys(keys, True)}) for keys in (["counted"], ["counted", "counted|" + LATER], ["counted", "counted|" + LATER, "o|counted|%s|Shopee|%s" % (LATER, order)])])
        self.assertIn("The refund came after the payout. SiteGiant's report still has the whole sale.", plain(page))
        self.assertNotIn(order, page)
        self.assertIn(order, deep)
        self.assertIn("SHOPEE-2026-10-07", deep)
        self.assertNotIn("LAZADA-2026-10-05", deep)
        self.assertNotIn("Service Fee (SGD)", deep)
        self.assertIn("Service Fee (SGD)", card)
        self.assertEqual(len(re.findall(r'aria-expanded="true"', card)), 3)
        self.assertEqual(self.fx.ask({"fn": "press", "keys": ["a", "b", "a"]})[0], {"b": True})

    def test_the_orders_behind_a_line_add_up_to_it(self):
        v = self.fx.ask(dict(OCT, fn="view"))[0]
        checked = 0
        for line in [x for top in v["lines"] for x in [top] + (top["lines"] or [])]:
            for i, behind in enumerate(line["behind"] or []):
                self.assertEqual(sum(b["cents"] for b in behind), line["cells"][i] or 0, line["key"])
                self.assertEqual(len(behind), line["orders"][i], line["key"])
                checked += len(behind)
        self.assertGreater(checked, 200)

    def test_an_order_that_is_there_twice_counts_once(self):
        v, page = self.fx.ask({"fn": "view", "month": "2026-09"}, {"fn": "html", "month": "2026-09", "sel": {"open": {"twice": True}}})
        line = lines_of(v)["twice"]
        payout = self.fx.month("2026-09", LAZ)["twice"][0][3]
        self.assertEqual((line["cells"], line["orders"]), ([None, -payout], [0, 1]))
        self.assertIn(self.fx.TWICE, page)

    def test_one_platform_when_one_is_picked(self):
        page = self.fx.ask(dict(OCT, fn="html", platform=LAZ))[0]
        self.assertEqual({len(r[1]) for r in rows_of(page)}, {1})
        self.assertNotIn("<th class=\"n\" data-nosort>Shopee", page)

    def test_without_the_figures_per_item_there_is_no_margin_and_one_line(self):
        net = copy.deepcopy(self.fx.net)
        del net["sitegiant"]
        v, page = self.fx.ask(dict(OCT, fn="view"), dict(OCT, fn="html"), net=net)
        self.assertEqual(v["lines"][-1]["key"], "net_sales")
        self.assertIn("The margin is not here: SiteGiant's figures per item are not in use.", plain(page))

    def test_a_margin_that_is_not_homes_is_not_shown(self):
        v, page = self.fx.ask(dict(OCT, fn="view"), dict(OCT, fn="html"), other=0.01)
        self.assertEqual(v["lines"][-1]["key"], "net_sales")
        self.assertIn("The margin is not here: it does not agree with Home to the cent.", plain(page))

    def test_orders_of_a_day_the_sales_files_do_not_have_yet(self):
        """The Hub's other pages end on the last finished day; SiteGiant's month can be ahead of it."""
        fx = Reports()
        day = fx.days["as_of_local"][:10]
        fx.orders.append((SHOP, "TODAY", day, [["SOCK-S", 1, 0, 0, 2180, 0, 0, 218, 0, 0, 0, 0, 0, 400]]))
        fx.orders.append((SHOP, "BEFORE", "2026-11-05", [["SOCK-S", 1, 0, 0, 1090, 0, 0, 109, 0, 0, 0, 0, 0, 400]]))
        fx.net = fx.file(fx.orders)
        fx.net["payment_reports"] = fx.reports()
        v, market = fx.ask({"fn": "view", "month": "2026-11", "platform": SHOP}, {"fn": "market", "month": "2026-11"})
        lines = lines_of(v)
        self.assertEqual((lines["net_sales"]["cells"], lines["later"]["cells"]), ([3000], [-2000]))
        self.assertEqual((lines["profit"]["cells"][0], v["margin"]["on"]), (cents(market[SHOP]["profit_after_fees"]), True))
        self.assertEqual(sum(s["cells"][0] or 0 for s in lines["hub_fees"]["lines"]), lines["hub_fees"]["cells"][0])


class SiteGiantsColumns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Reports()

    def test_every_column_with_the_reports_own_name_and_total(self):
        page = self.fx.ask(dict(OCT, fn="html", sel={"tab": "columns"}))[0]
        for platform, table in ((SHOP, "payShopee"), (LAZ, "payLazada")):
            m = self.fx.month("2026-10", platform)
            want = [(name, total) for (name, _, _), total in zip(m["columns"], m["totals"])]
            if platform == LAZ:
                want = sorted(want) + [("Payout, all lines together", sum(m["totals"]))]
            self.assertEqual([(r[0].lstrip("▸ "), number(r[1][0])) for r in rows_of(page, table)], want)
            for name in m["without_amounts"]:
                self.assertIn(name, plain(page))
        self.assertIn("No amount this month:", plain(page))
        self.assertIn("Shopee shows its fees without a minus.", plain(page))

    def test_a_column_opens_its_orders_and_an_order_all_its_columns(self):
        key = "column|Shopee|Service Fee (SGD)"
        v, page = self.fx.ask(dict(OCT, fn="view"), dict(OCT, fn="html", sel={"tab": "columns", "open": {key: True}}), all_=["*"])
        m = self.fx.month("2026-10", SHOP)
        at = [c[0] for c in m["columns"]].index("Service Fee (SGD)")
        box = page[page.index('class="opened'):page.index("</tbody>")]
        shown = [number(x) for x in re.findall(r'<td class="n[^"]*">([^<]+)</td></tr>', box)]
        self.assertEqual(sorted(shown), sorted(o[-1][at] for o in m["orders"] if o[-1][at]))
        self.assertEqual(sum(shown), m["totals"][at])

    def test_a_long_list_starts_short(self):
        page = self.fx.ask(dict(OCT, fn="html", sel={"tab": "columns", "open": {"column|Shopee|Commission Fee (SGD)": True}}))[0]
        self.assertEqual(len(re.findall(r'data-pay="o\|', page)), 10)
        self.assertRegex(page, r"Show all \d\d orders")

    def test_any_order_of_the_month_is_found_also_a_cancelled_one(self):
        found, none = self.fx.ask(dict(OCT, fn="html", sel={"tab": "columns", "query": "only-rep", "open": {"o|find|Shopee|ONLY-REPORT": True}}), dict(OCT, fn="html", sel={"tab": "columns", "query": "zzz"}))
        words = plain(found)
        self.assertIn("ONLY-REPORT", words)
        self.assertIn("Cancelled", words)
        self.assertIn("Shopee Shipping Charge (SGD) 1.99", words)
        self.assertIn("No order of Oct 2026 matches.", plain(none))

    def test_an_order_shows_its_way_to_our_net_sale(self):
        words = plain(self.fx.ask(dict(OCT, fn="html", sel={"tab": "columns", "query": "SHOPEE-2026-10-03", "open": {"o|find|Shopee|SHOPEE-2026-10-03": True}}))[0])
        row = next(o for o in self.fx.month("2026-10", SHOP)["orders"] if o[0] == "SHOPEE-2026-10-03")
        money = lambda c: "{:,.2f}".format(c / 100)  # noqa: E731
        for name, cents_ in (("Sale in SiteGiant's report", row[9]), ("Net sale with GST", row[11])):
            self.assertIn("%s %s" % (name, money(cents_)), words)
        self.assertIn("Refunds after the payout -54.50", words)


class MissingOldAndDamaged(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Reports()

    def without(self, *which):
        net = copy.deepcopy(self.fx.net)
        key = net["payment_reports"]
        key["months"] = [m for m in key["months"] if (m["month"], m["platform"]) not in which]
        key["months_missing"] = [{"month": ym, "platform": p} for ym, p in which]
        return net

    def test_a_month_without_lines_is_named_and_never_a_zero(self):
        both, one = self.without(("2026-09", SHOP), ("2026-09", LAZ)), self.without(("2026-09", SHOP))
        for tab in ("way", "columns"):
            page = self.fx.ask({"fn": "html", "month": "2026-09", "sel": {"tab": tab}}, net=both)[0]
            self.assertIn("SiteGiant's lines of Sep 2026 are not here yet, for Shopee and Lazada.", plain(page))
            self.assertNotIn("0.00", page)
            self.assertNotIn("<table", page)
            page = self.fx.ask({"fn": "html", "month": "2026-09", "sel": {"tab": tab}}, net=one)[0]
            self.assertIn("SiteGiant's lines of Sep 2026 are not here yet, for Shopee.", plain(page))
            self.assertIn("<table", page)
        self.assertEqual({len(r[1]) for r in rows_of(self.fx.ask({"fn": "html", "month": "2026-09"}, net=one)[0])}, {1})
        snap = self.fx.ask({"fn": "snapshot", "month": "2026-09"}, net=both)[0]
        self.assertEqual((snap["months_missing"], snap["platforms"]), (["Sep 2026 Shopee", "Sep 2026 Lazada"], []))

    def test_the_other_months_name_it_too(self):
        both, one = self.without(("2026-09", SHOP), ("2026-09", LAZ)), self.without(("2026-09", SHOP))
        says = "Months without these lines yet: Sep 2026 (Shopee and Lazada)."
        for tab in ("way", "columns"):
            self.assertIn(says, plain(self.fx.ask(dict(OCT, fn="html", sel={"tab": tab}), net=both)[0]))
        files, snap = self.fx.ask(dict(OCT, fn="file"), dict(OCT, fn="snapshot"), net=both)
        self.assertIn(says, json.dumps(files[0]))
        self.assertEqual(snap["months_missing"], ["Sep 2026 Shopee", "Sep 2026 Lazada"])
        page, lazada = self.fx.ask(dict(OCT, fn="html"), dict(OCT, fn="html", platform=LAZ), net=one)
        self.assertIn("Months without these lines yet: Sep 2026 (Shopee).", plain(page))
        self.assertNotIn("Months without", lazada)
        self.assertNotIn("Months without", self.fx.ask(dict(OCT, fn="html"))[0])

    def test_a_month_that_is_not_in_the_file_at_all(self):
        self.assertIn("No marketplace net sales for Aug 2026 in this file. Pick another month.", plain(self.fx.ask({"fn": "html", "month": "2026-08"})[0]))

    def test_an_old_file_says_so_in_one_line(self):
        net = copy.deepcopy(self.fx.net)
        del net["payment_reports"]
        read, line = self.fx.ask({"fn": "read"}, {"fn": "line"}, net=net)
        self.assertEqual((read["data"], read["why"]), (None, "absent"))
        self.assertEqual(line, "SiteGiant's fee lines are not in the weekly file yet.")
        self.assertEqual(self.fx.ask({"fn": "line"})[0], "")

    def test_a_damaged_key_is_refused_as_a_whole(self):
        def month(net):
            return self.fx.month("2026-10", SHOP, net)
        damages = {
            "version": lambda n: n["payment_reports"].update(version=2), "not a list": lambda n: n["payment_reports"].update(months={}), "nothing named": lambda n: n["payment_reports"].update(not_included=[]),
            "not an object": lambda n: n.update(payment_reports=[]), "gst": lambda n: n["payment_reports"].update(gst_percent="9"), "a column's total": lambda n: month(n)["totals"].__setitem__(1, month(n)["totals"][1] + 1),
            "a step": lambda n: month(n)["steps"][0].update(cents=1), "a step's orders": lambda n: month(n)["steps"][1].update(orders=1), "a total step": lambda n: month(n)["steps"][-1].update(cents=5),
            "the month's figure": lambda n: (month(n)["steps"][-1].update(cents=month(n)["steps"][-1]["cents"] + 1), month(n)["steps"][-2].update(cents=month(n)["steps"][-2]["cents"] + 1)),
            "an order": lambda n: month(n)["orders"][0].__setitem__(3, 7), "an amount": lambda n: month(n)["orders"][0][-1].__setitem__(1, 7), "half a cent": lambda n: month(n)["orders"][0].__setitem__(4, .5),
            "an order twice": lambda n: month(n)["orders"].append(month(n)["orders"][0]), "another month": lambda n: month(n)["orders"][0].__setitem__(1, "2026-09-01"), "a reason": lambda n: month(n)["orders"][3].__setitem__(12, ""),
            "a month nobody names": lambda n: n["payment_reports"]["months"].pop(), "a month twice": lambda n: n["payment_reports"]["months"].append(month(n)),
            "a strange month": lambda n: n["payment_reports"]["months_missing"].append({"month": "2026-01", "platform": SHOP}), "an unknown step": lambda n: month(n)["columns"][1].__setitem__(1, "gifts")}
        for name, damage in damages.items():
            with self.subTest(name):
                net = copy.deepcopy(self.fx.net)
                damage(net)
                self.assertNotEqual(net, self.fx.net)
                read, line = run(net, {"fn": "read"}, {"fn": "line"})
                self.assertEqual((read["data"], read["why"]), (None, "refused"))
                self.assertEqual(line, "SiteGiant's fee lines could not be used, because they do not add up. The figures here are not affected. Reference: HUB-TEST.")
                self.assertNotRegex(read["detail"], "SHOPEE-|LAZADA-|ONLY-", "no order number in the browser's log")


class SalesWithoutACost(unittest.TestCase):
    def test_the_page_the_file_and_the_chat_say_that_the_margin_reads_too_high(self):
        fx = Reports()
        fx.orders, fx.lost = [(SHOP, "EXAMPLE1", "2026-10-05", [["CAP-ONE", 1, 0, 0, 10900, 0, 0, 700, 300, 199, 0, 0, 0, 5000], ["WARMER", 1, 0, 0, 1090, 0, 0, 0, 0, 0, 0, 0, 0, None]])], ("Lazada", "", "2026-01-01", 0)
        for m in fx.feed["months"]:
            m["orders"] = []
        fx.net = fx.file(fx.orders)
        fx.net["payment_reports"] = fx.reports()
        says = "No cost in AutoCount for S$10.00 of these sales, so the margin reads too high."
        page, files, chat = fx.ask(*[dict(OCT, fn=f, platform=SHOP) for f in ("html", "file", "snapshot")])
        self.assertIn(says, plain(page))
        self.assertIn(says, json.dumps(files[0]))
        self.assertIn(says, chat["margin_note"])


class Words(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Reports()

    def test_every_column_title_has_its_words_in_the_one_box(self):
        pages = self.fx.ask(*[dict(OCT, fn="html", sel={"tab": t}) for t in ("way", "columns")])
        pairs = []
        for page in pages:
            self.assertEqual(page.count('id="payGuide"'), 1)
            for t in re.findall(r"<table[^>]*data-box=.*?</thead>", page, re.S):
                self.assertIn('data-box="payGuide"', t)
                key = (re.search(r'data-tkey="([^"]+)"', t) or re.search(r'id="([^"]+)"', t)).group(1)
                pairs += [[key, plain(x)] for x in re.findall(r"<th[ >].*?</th>", t)]
        self.assertEqual(len(pairs), 7)
        self.assertNotIn("", self.fx.ask({"fn": "means", "pairs": pairs})[0])

    def test_the_example_of_the_guide_adds_up_as_the_page_does(self):
        fx = Reports()
        row = ["CAP-ONE", 1, 0, 0, 10900, 0, 0, 700, 300, 199, 0, 0, 0, 5000]
        fx.orders, fx.lost = [(SHOP, "EXAMPLE1", "2026-10-05", [row])], ("Lazada", "", "2026-01-01", 0)
        for m in fx.feed["months"]:
            m["orders"] = []
        fx.net = fx.file(fx.orders)
        fx.net["payment_reports"] = fx.reports()
        v, page = fx.ask(dict(OCT, fn="view", platform=SHOP), dict(OCT, fn="html", platform=SHOP))
        guide = page[page.index('id="payGuide"'):]
        self.assertNotIn("No cost in AutoCount", page)
        shown = {plain(n): plain(x) for n, x in re.findall(r'<th scope="row">(.*?)</th><td class="n">(.*?)</td>', guide)}
        lines = lines_of(v)
        want = {k: lines[k]["cells"][0] for k in ("payout", "charges", "sale", "gst", "net_sales", "hub_fees", "cost", "profit")}
        self.assertEqual([number(shown[n].lstrip("+")) for n in ("Payout in SiteGiant's report", "Fees and shipping", "Sale in SiteGiant's report", "GST", "Net sales", "Fees and shipping, without GST", "Cost of the goods", "Profit after fees")], list(want.values()))
        self.assertEqual(shown["Margin after fees"], "%.1f%%" % (lines["margin"]["cells"][0] * 100))


class ExcelAndAskClaude(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Reports()

    def test_the_file_has_every_figure_of_the_screen(self):
        v, sheets, size = self.fx.ask(dict(OCT, fn="view"), dict(OCT, fn="file"), dict(OCT, fn="xlsx"))
        by = {s["name"]: s for s in sheets}
        self.assertEqual(list(by), ["Payout to margin", "Shopee columns", "Lazada columns", "Shopee orders", "Lazada orders"])
        self.assertGreater(size, 10000)
        value = lambda c: None if c is None else c["v"]  # noqa: E731
        rows = [[value(c) for c in r] for r in by["Payout to margin"]["rows"]]
        want = []
        for line in v["lines"]:
            for x in [line] + (line["lines"] or []):
                want.append([None if c is None else c if x["unit"] == "pct" else c / 100 for c in x["cells"]])
        self.assertEqual([[None if c is None else round(c, 3) for c in r[1:3]] for r in rows], [[None if c is None else round(c, 3) for c in r] for r in want])
        self.assertTrue(any("The margin is before ads." in n for n in by["Payout to margin"]["notes"]))
        for platform in (SHOP, LAZ):
            m = self.fx.month("2026-10", platform)
            shown = {value(r[0]): value(r[1]) for r in by[platform + " columns"]["rows"]}
            for (name, _, _), total in zip(m["columns"], m["totals"]):
                self.assertEqual(shown[name], total / 100, name)
            for name in m["without_amounts"]:
                self.assertEqual(shown[name], 0, name)
            sheet = by[platform + " orders"]
            labels = [c["label"] for c in sheet["columns"]]
            self.assertEqual(len(sheet["rows"]), len(m["orders"]) + len(m["twice"]))
            for i, (name, _, _) in enumerate(m["columns"]):
                self.assertEqual([round(value(r[labels.index(name)]) * 100) for r in sheet["rows"]], [o[-1][i] for o in m["orders"] + m["twice"]], name)
            self.assertEqual(sheet["rows"][0][labels.index("Order")]["t"], "s")
            self.assertTrue(value(sheet["rows"][0][labels.index("Day")]))

    def test_ask_claude_gets_the_figures_and_no_order(self):
        v, snap = self.fx.ask(dict(OCT, fn="view"), dict(OCT, fn="snapshot"))
        text = json.dumps(snap)
        for m in self.fx.net["payment_reports"]["months"]:
            for o in m["orders"]:
                self.assertNotIn(o[0], text)
        self.assertEqual([p["platform"] for p in snap["platforms"]], [SHOP, LAZ])
        self.assertEqual([x["sgd"] for x in snap["platforms"][0]["lines"] if x["line"] == "Payout in SiteGiant's report"], [lines_of(v)["payout"]["cells"][0] / 100])
        self.assertIn({"column": "Service Fee (SGD)", "total_sgd": next(c["total"] for c in v["parts"][0]["columns"] if c["name"] == "Service Fee (SGD)") / 100, "counts_as": "Fees"}, snap["platforms"][0]["columns"])
        self.assertIn("Lazada's programme fee", snap["not_in_it"])

    def test_words_from_a_file_stay_words(self):
        bad = '<img src=x onerror=1>"&'
        net = copy.deepcopy(self.fx.net)
        for m in net["payment_reports"]["months"]:
            m["columns"] = [[bad + c[0], *c[1:]] for c in m["columns"]]
            m["without_amounts"] = [bad + c for c in m["without_amounts"]]
            for o in m["orders"] + m["twice"]:
                o[0], o[2] = bad + o[0], bad + o[2]
            for s in m["steps"]:
                if s["step"] == "difference":
                    s["says"] = bad + s["says"]
            for o in m["orders"]:
                o[12] = o[12] and bad + o[12]
                o[13] = o[13] and bad + o[13]
        net["payment_reports"]["not_included"].append(bad)
        opened = {"payout": True, "counted": True, "counted|" + bad + LATER: True, "o|find|Shopee|" + bad + "SHOPEE-2026-10-03": True, "column|Shopee|" + bad + "Service Fee (SGD)": True}
        for tab in ("way", "columns"):
            page = self.fx.ask(dict(OCT, fn="html", sel={"tab": tab, "open": opened, "query": "2026-10-03"}), net=net, all_=["*"])[0]
            self.assertNotRegex(page, "(?i)<img")
            self.assertIn("&lt;img", page)


if __name__ == "__main__":
    unittest.main()
