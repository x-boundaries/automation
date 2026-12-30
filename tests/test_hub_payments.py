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
    const cut = job.uncut ? { days: job.days, feed: job.feed } : FD.cut(job.feed, job.days);
    f = HF.of({ days: cut.days, raw: cut.feed, model: HM.parseItemDays(cut.days), feed: null, read: HN.items(job.net, net), index: null });
    if (job.other) f.raw.months.forEach((m) => { m.platforms.Shopee[job.off || 'cost'] += job.other; });
    if (job.short) f.sg.orders.filter((o) => o.source === 'SiteGiant' && o.platform === 'Shopee' && o.day.slice(0, 7) === '2026-10' && o.lines.length)[0].lines[0].net -= job.short;
    if (job.short) f.raw.months.forEach((m) => { if (m.month === '2026-10') ['sales', 'profit_after_fees'].forEach((k) => { m.platforms.Shopee[k] -= job.short / 100; }); });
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
    if (c.fn === 'orders') return HN.orderRows(net, { month: c.month, platform: c.platform || 'all', query: c.query });
    if (c.fn === 'file') return HP.file(view(c)).map((x) => HT.sheet(x));
    if (c.fn === 'xlsx') return HX.build({ sheets: HP.file(view(c)).map((x) => HT.sheet(x)) }).length;
    if (c.fn === 'means') return c.pairs.map((x) => C.meaning(x[0], x[1]));
    if (c.fn === 'press') return c.keys.reduce((o, k) => HP.press(o, k), {});
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def run(net, *calls, fx=None, all_=(), other=0, off="", short=0, cut=True):
    job = {"net": net, "calls": calls, "all": list(all_), "other": other, "off": off, "short": short, "uncut": not cut}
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
    lost parcel, a cancelled order that only the payment report has, with shipping of the buyer, an order that came back before its payout,
    and an order that is there twice."""
    # number: (sale, fee) more in SiteGiant's report than we count, and why
    MORE = {"SHOPEE-2026-10-03": (5450, 545, LATER), "SHOPEE-2026-10-07": (1090, 109, LATER), "LAZADA-2026-10-05": (545, 0, WHOLE)}
    ONLY_REPORT, TWICE, ALL_BACK = "ONLY-REPORT", "LAZADA-2026-09-02", "ALL-BACK"

    def __init__(self):
        self.only_net = []  # (number, day, net sale): Shopee orders without amounts, for which AutoCount's net sale is used
        self.waiting = []  # (number, day, status, the buyer's shipping): Shopee orders that the report has without a payout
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
            if (platform, ym) == (LAZ, "2026-10"):
                orders.append(self.order(platform, self.ALL_BACK, "2026-10-21", "Returned", [1090, 0, 0, 0, 0, 0, -1090, 0, 0]))
            if platform == SHOP:
                orders += [self.order(SHOP, *w[:3], [w[3], 0, 0, 0, 1308, 0, 0, 0], unpaid=w[3]) for w in self.waiting if w[1][:7] == ym]
                orders += [self.order(SHOP, *n[:2], "Completed", [0] * 8, -n[2], "no amounts in SiteGiant's report after the return time") for n in self.only_net if n[1][:7] == ym]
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

    def wait(self, number, day, status="Shipped", shipping=0, invoiced=None):
        """An order in SiteGiant's report without a payout. AutoCount has its invoice: 11.00 net, 2.50 fees, cost 4.00."""
        self.waiting.append((number, day, status, shipping))
        self.invoice(SHOP, number, "IV-" + number, invoiced or day, [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0]])
        self.net["payment_reports"] = self.reports()

    def month(self, ym, platform, net=None):
        return next(m for m in (net or self.net)["payment_reports"]["months"] if (m["month"], m["platform"]) == (ym, platform))

    @staticmethod
    def shipping_back(m):
        """3.00 for the way back on the first order with a sale: a charge of shipping that Shopee shows without a minus."""
        m["columns"].append(["Reverse Shipping Fee (SGD)", "shipping", -1])
        m["totals"].append(300)
        for i, o in enumerate(m["orders"] + m["twice"]):
            o[-1].append(300 if o[0] == "SHOPEE-2026-10-03" else 0)
        order = next(o for o in m["orders"] if o[0] == "SHOPEE-2026-10-03")
        pay = [c[1] for c in m["columns"]].index("payout")
        had = order[6]
        order[3], order[6], order[-1][pay], m["totals"][pay] = order[3] - 300, had + 300, order[-1][pay] - 300, m["totals"][pay] - 300
        for s in m["steps"]:
            s["cents"] += {"payout": -300, "shipping": 300}.get(s["step"], 0)
            if s["step"] == "shipping" and not had:
                s["orders"] += 1

    def ask(self, *calls, net=None, **how):
        return run(self.net if net is None else net, *calls, fx=self, **how)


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


def opened(page, key):
    """The words of what stands under a pressed line or order."""
    at = page.index('data-pay="%s"' % html.escape(key))
    return plain(page[page.index('<tr class="opened"', at):].split('<tr class="ord', 2)[0])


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

    def test_a_fee_that_is_lower_says_why_the_fee_is_lower(self):
        """Under the fees a reason is about the fees. What happened to the sale is told above."""
        fx = Reports()
        fx.MORE = dict(fx.MORE, **{"SHOPEE-2026-10-09": (2180, 218, "refund that SiteGiant has as an adjustment: made up"), "SHOPEE-2026-10-11": (3270, 327, "no amounts in SiteGiant's report after the return time: made up"),
                                   "SHOPEE-2026-10-13": (3270, 327, "taken back by Shopee, not shown in SiteGiant")})
        fx.net["payment_reports"] = fx.reports()
        lines = lines_of(fx.ask(dict(OCT, fn="view"))[0])
        fees, sale = ({s["title"]: s["means"] for s in lines[k]["lines"]} for k in ("hub_fees", "counted"))
        part = "The percentage fees on the refunded part come off too."
        self.assertEqual({k: fees[k] for k in fees if k in sale}, {"Refunds after the payout": part, "Taken back by Shopee only": part, "Refunds booked as an adjustment": "The refund is not a fee, so its adjustment comes out here. " + part,
                                                                  "Orders without amounts in SiteGiant": "SiteGiant never got their fees, so AutoCount's are used."})
        self.assertIn(part, plain(fx.ask(dict(OCT, fn="html", sel={"open": {"hub_fees": True}}))[0]))

    def test_every_tab_says_whether_the_month_can_still_change(self):
        fx = Reports()
        fx.confirm("2026-10", LAZ)
        n = next(m for m in fx.net["months"] if (m["month"], m["platform"]) == ("2026-10", SHOP))["open"]
        self.assertGreater(n, 1)
        says = "Shopee is Provisional: %d orders can still change. Lazada is Confirmed." % n
        way, columns, one, files, snap = fx.ask(dict(OCT, fn="html"), dict(OCT, fn="html", sel={"tab": "columns"}), dict(OCT, fn="html", platform=LAZ), dict(OCT, fn="file"), dict(OCT, fn="snapshot"))
        for page in (way, columns):
            self.assertIn(says, plain(page))
        self.assertIn("Lazada is Confirmed.", plain(one))
        self.assertNotIn("Provisional", plain(one[:one.index('id="payGuide"')]))
        self.assertIn(says, files[0]["notes"])
        self.assertEqual([(p["status"], p["orders_still_open"]) for p in snap["platforms"]], [("Provisional", n), ("Confirmed", 0)])

    def test_a_month_that_changed_after_it_was_confirmed(self):
        """Its net sales are the figure as it was Confirmed and the change together, as on Home."""
        fx = Reports()
        fx.confirm("2026-10", LAZ)
        m = next(m for m in fx.net["months"] if (m["month"], m["platform"]) == ("2026-10", LAZ))
        whole = m["figure"][0]
        m["figure"] = [whole + 1234, "Confirmed", -1234]
        m["days"][0][1:] = [m["days"][0][1] + 1234, "Confirmed", -1234]
        read, v, page = fx.ask({"fn": "read"}, dict(OCT, fn="view"), dict(OCT, fn="html"))
        self.assertEqual((read["why"], read["detail"]), ("", ""))
        self.assertEqual((lines_of(v)["net_sales"]["cells"][1], v["margin"]["on"]), (whole, True))
        self.assertIn("Lazada is Confirmed, and S$-12.34 of net sales changed after that. It is in these figures.", plain(page))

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

    def test_the_second_row_of_an_order_is_there_and_not_counted(self):
        key = "o|find|Lazada|%s|2" % self.fx.TWICE
        v, page, files = self.fx.ask({"fn": "view", "month": "2026-09"}, {"fn": "html", "month": "2026-09", "sel": {"tab": "columns", "query": self.fx.TWICE, "open": {key: True}}}, {"fn": "file", "month": "2026-09"})
        m = self.fx.month("2026-09", LAZ)
        self.assertEqual((lines_of(v)["payout"]["orders"][1], sum(b["cents"] for b in lines_of(v)["payout"]["behind"][1])), (len(m["orders"]) + 1, sum(m["totals"])), "SiteGiant's payout has both rows")
        self.assertIn("Lazada: 2 orders", plain(page))
        self.assertIn("The report has this order twice. This second row is not counted again.", opened(page, key))
        sheet = next(f for f in files if f["name"] == "Lazada orders")
        labels, rows = [c["label"] for c in sheet["columns"]], [r for r in sheet["rows"] if r[0]["v"] == self.fx.TWICE]
        self.assertEqual([bool(r[labels.index("Step: Net sale with GST")] and r[labels.index("Step: Net sale with GST")]["v"]) for r in rows], [True, False])

    def test_the_day_is_the_oldest_export_and_the_file_has_each(self):
        net = copy.deepcopy(self.fx.net)
        self.fx.month("2026-10", LAZ, net)["read_on"] = "2026-11-02"
        v, files = self.fx.ask(dict(OCT, fn="view"), dict(OCT, fn="file"), net=net)
        self.assertEqual(v["readOn"], "2 Nov 2026")
        for says in ("Shopee: SiteGiant's report as read on 9 Nov 2026.", "Lazada: SiteGiant's report as read on 2 Nov 2026."):
            self.assertIn(says, files[0]["notes"])

    def test_one_platform_when_one_is_picked(self):
        page = self.fx.ask(dict(OCT, fn="html", platform=LAZ))[0]
        self.assertEqual({len(r[1]) for r in rows_of(page)}, {1})
        self.assertNotIn("<th class=\"n\" data-nosort>Shopee", page)

    def test_without_the_figures_per_item_there_is_no_margin_and_one_line(self):
        net = copy.deepcopy(self.fx.net)
        del net["sitegiant"]
        v, page, snap = self.fx.ask(dict(OCT, fn="view"), dict(OCT, fn="html"), dict(OCT, fn="snapshot"), net=net)
        self.assertEqual(v["lines"][-1]["key"], "net_sales")
        self.assertEqual(snap["margin_note"], "The margin is not here: SiteGiant's figures per item are not in use.")
        self.assertIn("The margin is not here: SiteGiant's figures per item are not in use.", plain(page))

    def test_a_margin_that_is_not_homes_is_not_shown(self):
        v, page = self.fx.ask(dict(OCT, fn="view"), dict(OCT, fn="html"), other=0.01)
        self.assertEqual(v["lines"][-1]["key"], "net_sales")
        self.assertIn("The margin is not here: it does not agree with Home to the cent.", plain(page))

    def test_sales_fees_and_profit_are_held_against_home_too(self):
        on = self.fx.ask(dict(OCT, fn="view"))[0]
        self.assertTrue(on["margin"]["on"])
        for figure in ("sales", "fees", "cost", "profit_after_fees"):
            v = self.fx.ask(dict(OCT, fn="view"), other=.01, off=figure)[0]
            self.assertEqual((v["margin"]["on"], v["margin"]["why"], v["lines"][-1]["key"]), (False, "differs", "net_sales"), figure)

    def test_the_gst_on_the_fees_is_really_the_gst(self):
        """It is what is left over, so a fee that is wrong in both files would hide in it."""
        net = copy.deepcopy(self.fx.net)
        net["payment_reports"]["gst_percent"] = 7
        v = self.fx.ask(dict(OCT, fn="view"), net=net)[0]
        self.assertEqual((v["margin"]["on"], v["margin"]["why"]), (False, "differs"))

    def test_a_difference_without_an_order_of_an_unfinished_day_is_no_day_that_is_not_over(self):
        v = self.fx.ask(dict(OCT, fn="view"), short=3)[0]
        self.assertEqual((v["margin"]["on"], v["margin"]["why"]), (False, "differs"))

    def test_autocounts_orders_count_up_to_the_last_finished_day_and_name_a_missing_cost(self):
        fx = Reports()
        fx.invoice(SHOP, "NEW-ONE", "IV-A", "2026-10-25", [["SOCK-S", "Made-up Socks", 1, 12.0, 0, -1.0, -2.5, 0]])
        fx.invoice(SHOP, "NEW-ONE", "IV-B", "2026-11-10", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0]])
        before = fx.ask(dict(OCT, fn="view"))[0]
        self.assertEqual((lines_of(before)["new"]["cells"], before["margin"]["on"]), ([2200, None], True))
        nothing = self.fx.ask(dict(OCT, fn="view"))[0]["noCost"]
        self.assertEqual(before["noCost"] - nothing, 1100)
        fx.feed["months"][-1]["orders"][-1]["documents"][0]["date"] = "2026-11-12"
        after = fx.ask(dict(OCT, fn="view"), cut=False)[0]
        self.assertEqual((lines_of(after)["new"]["cells"], after["margin"]["on"]), ([1100, None], True))

    def test_red_is_for_a_loss_a_plus_for_what_is_added_and_the_largest_order_is_first(self):
        fx = Reports()
        page = fx.ask(dict(OCT, fn="html", sel={"open": {"charges": True}}), all_=["*"])[0]
        self.assertNotRegex(page, r'class="n neg"')
        shown = {k.lstrip("▸▾ "): c for k, c in rows_of(page)}
        self.assertTrue(all(c.startswith("+") for c in shown["Fees and shipping, taken off before the payout"]))
        self.assertTrue(all(c.startswith("-") for c in shown["Cost of the goods"]))
        for total in ("Payout in SiteGiant's report", "Sale in SiteGiant's report", "Net sales"):
            self.assertTrue(all(c[0].isdigit() for c in shown[total]), total)
        page = fx.ask(dict(OCT, fn="html", sel={"open": {"payout": True}}), all_=["*"])[0]
        box = page[page.index('<tr class="opened"'):page.index('id="payGuide"')]
        for part in re.split(r"<h4>", box)[1:]:
            money_ = [abs(number(x)) for x in re.findall(r'<td class="n">(-?[\d,]+\.\d\d)</td></tr>', part.split("</tbody>")[0])]
            self.assertGreater(len(money_), 20)
            self.assertEqual(money_, sorted(money_, reverse=True))
        for o in fx.orders:
            for line in o[3]:
                line[-1] = line[-1] and line[-1] * 9
        fx.net = fx.file(fx.orders)
        fx.net["payment_reports"] = fx.reports()
        self.assertEqual(len(re.findall(r'class="n neg"', fx.ask(dict(OCT, fn="html"))[0])), 4, "profit and margin of both platforms, nothing else")

    def test_a_month_that_the_figures_per_item_do_not_have(self):
        fx = Reports()
        fx.drop("2026-10", LAZ)
        v, page = fx.ask(dict(OCT, fn="view"), dict(OCT, fn="html"))
        self.assertEqual(v["margin"], {"on": False, "why": "month"})
        self.assertIn("The margin is not here: SiteGiant's figures per item do not have this month.", plain(page))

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


class OrdersWithoutAPayout(unittest.TestCase):
    """SiteGiant's report has an order before its payout. That is not the same as an order that only AutoCount has."""
    SAYS = "SiteGiant has the order, but not its payout and fees. Until then AutoCount's sale and fees count."

    def setUp(self):
        self.fx = Reports()

    def test_an_order_in_the_report_is_not_called_only_in_autocount(self):
        self.fx.wait("WAITS-ONE", "2026-10-25", shipping=199)
        self.fx.invoice(SHOP, "NOT-IN-REPORT", "IV-NOT", "2026-10-26", [["SOCK-S", "Made-up Socks", 1, 24.0, 8.0, -2.0, -5.0, 0]])
        v, page, card, files = self.fx.ask(dict(OCT, fn="view"), dict(OCT, fn="html", sel={"open": {"wait": True, "new": True}}), dict(OCT, fn="html", sel={"open": {"wait": True, "o|wait|Shopee|WAITS-ONE": True}}), dict(OCT, fn="file"))
        lines = lines_of(v)
        self.assertEqual([(lines[k]["title"], lines[k]["cells"], lines[k]["orders"]) for k in ("wait", "new")],
                         [("Orders that SiteGiant has no payout for yet", [1100, None], [1, 0]), ("New orders that only AutoCount has yet", [2200, None], [1, 0])])
        self.assertTrue(v["margin"]["on"])
        words = plain(page)
        self.assertIn(self.SAYS, words)
        self.assertRegex(words, r"WAITS-ONE 25 Oct 2026 · Shipped · no payout yet 11\.00")
        self.assertRegex(words, r"NOT-IN-REPORT 26 Oct 2026 · Only in AutoCount 22\.00")
        self.assertIn(self.SAYS, opened(card, "o|wait|Shopee|WAITS-ONE"))
        self.assertNotIn("Net sale with GST", opened(card, "o|wait|Shopee|WAITS-ONE"))
        way = json.dumps(files[0])
        self.assertIn("Orders that SiteGiant has no payout for yet", way)
        self.assertIn(self.SAYS, way)

    def test_their_fees_are_one_line_that_is_true_for_both(self):
        self.fx.wait("WAITS-ONE", "2026-10-25")
        self.fx.invoice(SHOP, "NOT-IN-REPORT", "IV-NOT", "2026-10-26", [["SOCK-S", "Made-up Socks", 1, 24.0, 8.0, -2.0, -5.0, 0]])
        fees = {s["key"]: s for s in lines_of(self.fx.ask(dict(OCT, fn="view"))[0])["hub_fees"]["lines"]}["hub_fees|new"]
        self.assertEqual((fees["title"], fees["means"], fees["cells"], fees["orders"]), ("Fees not split yet", "Of orders without a payout. From AutoCount, until SiteGiant has them.", [-750, None], [2, 0]))

    def test_the_other_tab_says_why_there_is_no_amount(self):
        self.fx.wait("WAITS-ONE", "2026-10-25", "Completed")
        waits, cancelled, files = self.fx.ask(dict(OCT, fn="html", sel={"tab": "columns", "query": "WAITS", "open": {"o|find|Shopee|WAITS-ONE": True}}),
                                              dict(OCT, fn="html", sel={"tab": "columns", "query": "ONLY-REPORT", "open": {"o|find|Shopee|ONLY-REPORT": True}}), dict(OCT, fn="file"))
        self.assertIn("Completed · no payout yet", plain(waits))
        words = opened(waits, "o|find|Shopee|WAITS-ONE")
        self.assertIn("Shopee Voucher (SGD) 13.08 For information, in no sum", words)
        self.assertIn(self.SAYS, words)
        self.assertNotIn("Net sale with GST", words)
        self.assertNotIn("no payout yet", plain(cancelled))
        self.assertNotIn(self.SAYS, plain(cancelled))
        back = plain(self.fx.ask(dict(OCT, fn="html", sel={"tab": "columns", "query": self.fx.ALL_BACK, "open": {"o|find|Lazada|" + self.fx.ALL_BACK: True}}))[0])
        self.assertIn("Reversal Item Price -10.90 Refund, part of the sale", back)
        self.assertNotIn("no payout yet", back, "it came back, so it does not wait for one")
        sheet = next(f for f in files if f["name"] == "Shopee orders")
        why = [c["label"] for c in sheet["columns"]].index("Why")
        self.assertEqual({r[0]["v"]: r[why] and r[why]["v"] for r in sheet["rows"]}["WAITS-ONE"], "SiteGiant has no payout for it yet")

    def test_an_order_that_autocounts_net_sale_is_used_for_does_not_wait_for_a_payout(self):
        """It has no amounts either, but its net sale is settled."""
        self.fx.wait("WAITS-ONE", "2026-10-25")
        self.fx.only_net.append(("ONLY-NET", "2026-10-26", 5450))
        self.fx.net["payment_reports"] = self.fx.reports()
        key = "o|find|Shopee|ONLY-NET"
        page, waits, files = self.fx.ask(dict(OCT, fn="html", sel={"tab": "columns", "query": "ONLY-NET", "open": {key: True}}), dict(OCT, fn="html", sel={"tab": "columns", "query": "WAITS"}), dict(OCT, fn="file"))
        self.assertIn("no payout yet", plain(waits))
        self.assertNotIn("no payout yet", plain(page))
        self.assertIn("Net sale with GST 54.50", opened(page, key))
        sheet = next(f for f in files if f["name"] == "Shopee orders")
        why = [c["label"] for c in sheet["columns"]].index("Why")
        self.assertIn("no amounts in SiteGiant's report", {r[0]["v"]: r[why] and r[why]["v"] for r in sheet["rows"]}["ONLY-NET"])

    def test_an_order_of_last_month_with_an_invoice_of_this_one_is_in_the_report_too(self):
        self.fx.wait("OVER-THE-MONTH", "2026-09-30", invoiced="2026-10-01")
        v, page = self.fx.ask(dict(OCT, fn="view"), dict(OCT, fn="html", sel={"open": {"wait": True}}))
        self.assertNotIn("new", lines_of(v))
        self.assertIn("OVER-THE-MONTH 1 Oct 2026 · Shipped, in SiteGiant's report of Sep 2026 11.00", plain(page))

    def test_a_shopee_month_that_only_waits_has_no_payout_of_its_vouchers(self):
        self.fx.orders = [o for o in self.fx.orders if (o[0], o[2][:7]) != (SHOP, "2026-10")] + [(SHOP, "GONE", "2026-10-02", [])]
        self.fx.net = self.fx.file(self.fx.orders)
        self.fx.wait("WAITS-ONE", "2026-10-25")
        for o in self.fx.month("2026-10", SHOP)["orders"]:
            self.assertEqual(o[3], 0)
        read, page = self.fx.ask({"fn": "read"}, dict(OCT, fn="html", platform=SHOP, sel={"tab": "columns"}))
        self.assertEqual((read["why"], read["detail"]), ("", ""))
        self.assertNotIn("Payout, all lines together", plain(page))

    def test_the_guide_does_not_say_that_only_autocount_has_them(self):
        guide = self.fx.ask(dict(OCT, fn="html"))[0]
        guide = plain(guide[guide.index('id="payGuide"'):])
        self.assertNotIn("only AutoCount has", guide)
        self.assertIn("orders that SiteGiant has no payout for yet", guide)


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

    def test_a_column_that_comes_off_says_so(self):
        """Shopee shows what it charges as a plus, also the shipping of a return. Whoever adds the columns up needs to know."""
        net = copy.deepcopy(self.fx.net)
        m = self.fx.month("2026-10", SHOP, net)
        self.fx.shipping_back(m)
        page, files, snap = self.fx.ask(dict(OCT, fn="html", sel={"tab": "columns", "query": "SHOPEE-2026-10-03", "open": {"o|find|Shopee|SHOPEE-2026-10-03": True}}), dict(OCT, fn="file"), dict(OCT, fn="snapshot"), net=net)
        told = {plain(n): plain(k) for n, k in re.findall(r"</span> ([^<]+)<span class=\"under\">(.*?)</span>", page[page.index('id="payShopee"'):page.index('id="payLazada"')])}
        shown = {c["column"]: c["counts_as"] for c in snap["platforms"][0]["columns"]}
        sheet = next(f for f in files if f["name"] == "Shopee columns")
        saved = {r[0]["v"]: r[2]["v"] for r in sheet["rows"]}
        steps = defaultdict(int)
        for (name, step, sign), total in zip(m["columns"], m["totals"]):
            self.assertEqual(told[name].endswith(", shown as a plus, comes off"), sign < 0, name)
            self.assertEqual((shown[name], saved[name]), (told[name], told[name]))
            steps[step] -= -total if told[name].endswith(", shown as a plus, comes off") else total
        for step in ("fees", "affiliate", "shipping", "other"):
            self.assertEqual(steps[step], next(s["cents"] for s in m["steps"] if s["step"] == step), step)
        self.assertEqual(told["Reverse Shipping Fee (SGD)"], "Shipping we paid, shown as a plus, comes off")
        self.assertIn("Reverse Shipping Fee (SGD) 3.00 Shipping we paid, shown as a plus, comes off", opened(page, "o|find|Shopee|SHOPEE-2026-10-03"))
        says = "Columns marked \"shown as a plus, comes off\" have no minus in Shopee's report. All others have their own sign."
        self.assertIn(says, plain(page))
        self.assertIn(says, json.dumps(sheet, ensure_ascii=False).replace('\\"', '"'))
        self.assertNotIn("comes off\"", json.dumps(next(f for f in files if f["name"] == "Lazada columns")).replace('\\"', '"'))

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

    def test_a_number_copied_from_the_report_is_found(self):
        """SiteGiant writes a # before Lazada's order numbers."""
        for typed in ("#LAZADA-2026-10-05", "  #lazada-2026-10-05 ", " LAZADA-2026-10-05\t", "# LAZADA-2026-10-05"):
            page, old = self.fx.ask(dict(OCT, fn="html", sel={"tab": "columns", "query": typed}), dict(OCT, fn="orders", query=typed))
            self.assertIn("Lazada: 1 order", plain(page), typed)
            self.assertEqual({o["number"] for o in old}, {"LAZADA-2026-10-05"}, typed)
        for typed in ("#", " ", " # "):
            page, old = self.fx.ask(dict(OCT, fn="html", sel={"tab": "columns", "query": typed}), dict(OCT, fn="orders", query=typed))
            self.assertNotIn("No order of", plain(page))
            self.assertGreater(len(old), 40)

    def test_a_note_says_that_its_amounts_are_without_gst(self):
        """The lines above it are with GST, so the same refund has two amounts there."""
        net = copy.deepcopy(self.fx.net)
        self.fx.month("2026-10", SHOP, net)["orders"][0][13] = "nothing to pay here"
        sel = lambda n: {"tab": "columns", "query": n, "open": {"o|find|Shopee|" + n: True}}  # noqa: E731
        page, bare, files = self.fx.ask(dict(OCT, fn="html", sel=sel("SHOPEE-2026-10-03")), dict(OCT, fn="html", sel=sel("SHOPEE-2026-10-00")), dict(OCT, fn="file"), net=net)
        self.assertIn("Refund only on the return list -1.00 (amounts without GST, unless it says so)", plain(page))
        self.assertIn("Nothing to pay here", plain(bare))
        self.assertNotIn("without GST, unless", plain(bare))
        self.assertIn("Note (amounts without GST, unless it says so)", [c["label"] for c in next(f for f in files if f["name"] == "Shopee orders")["columns"]])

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
        self.assertIn("SiteGiant's lines of Sep 2026 are not here yet, for Shopee.", self.fx.ask({"fn": "file", "month": "2026-09"}, net=one)[0][0]["notes"])

    def test_a_month_from_the_platforms_own_files_says_so_and_is_not_waited_for(self):
        """#520 row 235: SiteGiant will never have these lines, so the page does not say "not yet"."""
        net, why = self.without(("2026-09", SHOP), ("2026-09", LAZ)), "SiteGiant does not have this month: its figures come from %s"
        files = {SHOP: "Shopee's income file", LAZ: "Lazada's income report"}
        net["payment_reports"]["months_missing"] = [{"month": "2026-09", "platform": p, "source": files[p], "why": why % files[p]} for p in files]
        page, other, snap, book = self.fx.ask({"fn": "html", "month": "2026-09"}, dict(OCT, fn="html"), dict(OCT, fn="snapshot"), {"fn": "read"}, net=net)
        self.assertIn(" ".join("%s: %s." % (p, why % files[p]) for p in files), plain(page))
        self.assertNotIn("not here yet", page)
        self.assertNotIn("Months without", other)
        self.assertEqual(snap["months_missing"], ["Sep 2026 %s: %s" % (p, why % files[p]) for p in files])
        self.assertEqual(book["why"], "")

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
        self.assertEqual(self.fx.ask({"fn": "read"}, net=dict(net, payment_reports=None))[0]["why"], "absent")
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


    def test_each_rule_refuses_what_no_other_rule_sees(self):
        """Money moved between two orders or two steps, so that every total stays right. The answer names the rule."""
        def move(net, **by):
            at = {"payout": 3, "fees": 4, "shipping": 6, "sale": 9, "net_sale": 11}
            a, b = [o for o in self.fx.month("2026-10", SHOP, net)["orders"] if o[2] == "Completed" and not o[12] and all(o[at[k]] > 100 for k in by)][:2]
            for k, n in by.items():
                a[at[k]], b[at[k]] = a[at[k]] + n, b[at[k]] - n

        def again(net):
            m = self.fx.month("2026-10", SHOP, net)
            order = next(o for o in m["orders"] if o[0] == "CANCELLED")
            m["orders"].append(copy.deepcopy(order))
            m["totals"] = [t + n for t, n in zip(m["totals"], order[-1])]

        def payout_step(net):
            m = self.fx.month("2026-10", SHOP, net)
            order = next(o for o in m["orders"] if o[2] == "Completed" and not o[12])
            for i in (3, 9, 11):
                order[i] += 100
            for s in m["steps"]:
                s["cents"] += {"payout": 100, "sale": 100, "net_sale": 100, "gst": -100}.get(s["step"], 0)

        def lazada(net):
            m = self.fx.month("2026-10", LAZ, net)
            a, b = [o for o in m["orders"] if o[2] == "Completed" and not o[12]][:2]
            for i in (3, 9, 11):
                a[i], b[i] = a[i] + 100, b[i] - 100

        steps = lambda n: self.fx.month("2026-10", SHOP, n)["steps"]  # noqa: E731
        damages = {
            "steps of an order do not add up": lambda n: move(n, sale=1, net_sale=1), "columns do not add up to an order's fees": lambda n: move(n, fees=1, shipping=-1), "2026-10 Shopee steps do not add up": lambda n: steps(n).pop(next(i for i, s in enumerate(steps(n)) if s["step"] == "difference")),
            "2026-10 Shopee order twice": again, "second row without its first": lambda n: self.fx.month("2026-09", LAZ, n)["twice"][0].__setitem__(0, "ANOTHER"), "difference without its reason": lambda n: self.fx.month("2026-10", SHOP, n)["orders"][0].__setitem__(12, "made up"),
            "2026-10 Shopee payout is not the one in the columns": lambda n: move(n, payout=100, sale=100, net_sale=100), "2026-10 Shopee payout is not the one in the columns ": payout_step, "2026-10 Lazada payout is not the one in the columns": lazada,
            "2026-10 Shopee without sale": lambda n: steps(n).pop(next(i for i, s in enumerate(steps(n)) if s["step"] == "sale")), "2026-10 Shopee unknown step": lambda n: steps(n).insert(1, dict(steps(n)[0], step="gifts", cents=0)),
            "order columns": lambda n: n["payment_reports"]["order_columns"].reverse(), "2026-10 Shopee read on": lambda n: self.fx.month("2026-10", SHOP, n).update(read_on="soon")}
        for says, damage in damages.items():
            with self.subTest(says):
                net = copy.deepcopy(self.fx.net)
                damage(net)
                read = run(net, {"fn": "read"})[0]
                self.assertEqual((read["data"], read["why"]), (None, "refused"))
                self.assertIn(says.strip(), read["detail"])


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
        self.assertIn({"column": "Service Fee (SGD)", "total_sgd": next(c["total"] for c in v["parts"][0]["columns"] if c["name"] == "Service Fee (SGD)") / 100, "counts_as": "Fees, shown as a plus, comes off"}, snap["platforms"][0]["columns"])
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
