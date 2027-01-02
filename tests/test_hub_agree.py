"""Offline tests: do SiteGiant's payout, its order export and our net sales agree (dashboards/hub/hub_agree.js, #520 row 96, #292 row 312)?

Two sources, both made up. The real monthly tool writes the first files (test_marketplace_sales.py, test_marketplace_finance_exports.py),
so a change to the keys `payment_reports` and `finance_exports` shows here. The other files are those of test_hub_figures.py with the
payment reports of the same orders beside them, worked out here a second way, so the page's check can be held against Home's figures.
Node runs the real modules. No network. A missing Node fails the tests.
"""

import copy
import json
import subprocess
import sys
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_marketplace_finance_exports as finance_made_up  # noqa: E402
import test_marketplace_sales as made_up  # noqa: E402
from tests.test_hub_figures import LAZ, SHOP, Files  # noqa: E402

DRIVER = r"""
const D = process.argv[1], hub = (n) => require(D + '/hub/' + n + '.js');
const HM = hub('hub_metrics'), FD = hub('hub_finished'), HN = hub('hub_marketplace'), HF = hub('hub_figures'), HA = hub('hub_agree');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), net = HN.parse(job.net), pay = HA.payments.read(job.net, net), ex = HA.exports.read(job.net, net);
  let f = null;
  if (job.days) {
    const cut = job.uncut ? { days: job.days, feed: job.feed } : FD.cut(job.feed, job.days);
    f = HF.of({ days: cut.days, raw: cut.feed, model: HM.parseItemDays(cut.days), feed: null, read: HN.items(job.net, net), index: null });
    if (job.other) f.raw.months.forEach((m) => { m.platforms.Shopee[job.off || 'cost'] += job.other; });
    if (job.short) f.sg.orders.filter((o) => o.source === 'SiteGiant' && o.platform === 'Shopee' && o.day.slice(0, 7) === '2026-10' && o.lines.length)[0].lines[0].net -= job.short;
    if (job.short) f.raw.months.forEach((m) => { if (m.month === '2026-10') ['sales', 'profit_after_fees'].forEach((k) => { m.platforms.Shopee[k] -= job.short / 100; }); });
  }
  const sel = (c) => ({ month: c.month, platform: c.platform || 'all', sg: f && f.sg, market: f && f.raw }), part = (p, read) => ({ data: read.data, line: p.line(read, 'HUB-TEST') });
  process.stdout.write(JSON.stringify(job.calls.map((c) => {
    if (c.fn === 'payments') return pay;
    if (c.fn === 'exports') return ex;
    if (c.fn === 'lines') return [HA.payments.line(pay, 'HUB-TEST'), HA.exports.line(ex, 'HUB-TEST')];
    if (c.fn === 'margin') return HA.margin(pay.data, sel(c));
    const list = () => HA.checks(c.nothing ? {} : { payments: part(HA.payments, pay), exports: part(HA.exports, ex), sg: f && f.sg, market: f && f.raw, net: net }, sel(c));
    return c.fn === 'mark' ? HA.mark(c.check, list()) : c.fn === 'told' ? HA.told(list()) : list();
  })));
});
"""


def run(net, *calls, fx=None, other=0, off="", short=0, cut=True):
    job = {"net": net, "calls": calls, "other": other, "off": off, "short": short, "uncut": not cut}
    if fx:
        job.update(days=fx.days, feed=fx.feed)
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps(job), capture_output=True, text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2500:])
    return json.loads(p.stdout)


def troubles(checks):
    """{key: rows} of the kinds of trouble that a month has."""
    return {c["key"]: c["rows"] for c in checks if c["rows"]}


def clear(checks):
    """The kinds that the page calls "All clear": compared, and nothing found."""
    return [c["key"] for c in checks if not c["rows"] and not c.get("says")]


def not_yet(checks):
    """The calm line that says what was not compared, "" without one."""
    return "".join(c.get("says", "") for c in checks)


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


OCT, SEP = {"month": "2026-10"}, {"month": "2026-09"}
EXPORT, REPORT = "Total of SiteGiant's order export", "Total of the orders in SiteGiant's payment report"
ONLY_EXPORT = "Lazada's payment report leaves cancelled orders out; only the order export has them"
EXPORT_STEPS = ("returns", "only_on_list", "cancelled", "lost", "shipping", "cancelled_items", "platform_voucher", "rebate", "co_fund", "more_taken", "less_taken", "in_part", "report_refund", "shopee_took", "never_loaded", "no_amounts",
         "not_in_report", "not_in_export", "not_explained")


class Block:
    """The key for the four months of test_hub_figures.py's file. October has an order export, September does not."""

    ORDERS = {
        SHOP: [["261002FAKE0001", "2026-10-02", "Completed", 20000, 20000, {}], ["261003FAKE0002", "2026-10-03", "Cancelled", 6000, 0, {"cancelled": -6000}], ["261004FAKE0003", "2026-10-04", "Returned", 10900, 0, {"returns": -10000, "more_taken": -900}],
               ["261005FAKE0004", "2026-10-05", "Completed", 5450, 5650, {"platform_voucher": 300, "shipping": -100}], ["261006FAKE0005", "2026-10-06", "Completed", 1000, 990, {"not_explained": -10}]],
        LAZ: [["900000000000001", "2026-10-02", "Completed", 9900, 10400, {"co_fund": 500}], ["900000000000002", "2026-10-09", "Returned", 4360, 4360, {"returns": -4360, "less_taken": 4360}]],
    }

    def __init__(self):
        self.net = Files().net
        self.net["finance_exports"] = {"version": 1, "gst_percent": 9, "months_missing": [], "order_columns": ["number", "day", "status", "total", "net_sale", "parts"],
                                       "months": [self.month(m, p, copy.deepcopy(self.ORDERS[p])) for m in ("2026-09", "2026-10") for p in (SHOP, LAZ)]}

    def month(self, ym, platform, orders, unknown=None):
        export = ym == "2026-10"
        for o in orders:
            o[1] = ym + o[1][7:]
        unknown = unknown or ({} if export or platform == SHOP else {"cancelled": ONLY_EXPORT})
        figure = next(m["figure"][0] + m["figure"][2] for m in self.net["months"] if (m["month"], m["platform"]) == (ym, platform))
        total, net = sum(o[3] for o in orders), sum(o[4] for o in orders)
        steps = [self.step("orders", EXPORT if export else REPORT, total, len(orders), True)]
        for name in EXPORT_STEPS:
            cents = [o[5][name] for o in orders if name in o[5]]
            if cents or name in unknown:
                steps.append(self.step(name, "What the file says of " + name, sum(cents) if cents else None, len(cents) or None, unknown=unknown.get(name, "")))
        steps += [self.step("net_sale", "Our net sales with GST", net, sum(1 for o in orders if o[4]), True), self.step("gst", "GST", figure - net, None), self.step("net_sales", "Net sales, as the month has them now", figure, None, True)]
        back = -sum(o[5].get("returns", 0) for o in orders)
        return {"month": ym, "platform": platform, "starts_from": "order export" if export else "payment report",
                "order_export": {"read": True, "why": "", "cents": total, "orders": len(orders), "first_day": ym + "-01", "last_day": ym + "-30"} if export else {"read": False, "why": "no order export was given", "cents": None, "orders": None, "first_day": None, "last_day": None},
                "return_list": {"given_back": self.kind(1, 2, back, back * 2), "in_part": self.kind(1, 2, 700, 1400), "not_given_back": self.kind(2, 3, 1500, 2100)}, "steps": steps, "orders": orders}

    @staticmethod
    def step(name, says, cents, orders, total=False, unknown=""):
        return {"step": name, "says": says, "cents": cents, "orders": orders, "total": total, "unknown": unknown}

    @staticmethod
    def kind(returns, rows, once, column):
        return {"returns": returns, "rows": rows, "each_once": once, "column": column}

    def of(self, platform, month="2026-10"):
        return next(m for m in self.net["finance_exports"]["months"] if (m["month"], m["platform"]) == (month, platform))

    def replace(self, platform, orders, month="2026-10", **unknown):
        months = self.net["finance_exports"]["months"]
        months[months.index(self.of(platform, month))] = self.month(month, platform, copy.deepcopy(orders), unknown)

    def ask(self, *calls, **options):
        return run(self.net, *calls, **options)


class TheToolsPaymentReports(made_up.SalesCase):
    """The key `payment_reports` as scripts/marketplace_match.py writes it."""

    LAZADA = "900000000001"

    def orders(self):
        self.shopee_sold("2611FAKE000001", 10900, commission=981, service=327, transaction=218, ams=218, charge=-429, paid_shipping=199, reverse=299, adjustment=-447)
        self.shopee_sold("2611FAKE000002", 5450, refund=-2725, items=[("SKU-A", 2, 5450)])
        self.shopee_sold("2611FAKE000003", 10900, commission=981)
        self.came_back("2611FAKE000003", "SKU-A")
        self.lazada_row(self.LAZADA, status="Returned", price=10900, back=-10900, cofund=545, commission=-981, commission_back=981, shipping=-327)
        self.invoice("Lazada", self.LAZADA, "IV-1", "2026-11-10", [("SKU-A", 1, 11445)])
        self.came_back(self.LAZADA, "SKU-A", platform="Lazada")

    def test_the_file_of_the_tool_is_read(self):
        self.orders()
        self.run_sales()
        read = run(self.net_sales_file(), {"fn": "payments"})[0]
        self.assertEqual((read["why"], read["detail"]), ("", ""))
        for month in read["data"]["months"]:
            self.assertEqual([s["cents"] for s in month["steps"]], [s["cents"] for s in self.report(month["platform"])["steps"]])
            self.assertEqual(len(month["orders"]), len(self.report(month["platform"])["orders"]))


class TheToolsOrderExports(finance_made_up.FinanceCase):
    """The key `finance_exports` as scripts/marketplace_match.py writes it."""

    def test_the_file_of_the_tool_is_read(self):
        self.bought(self.ORDER, 10900, paid_shipping=199, rebate=300)
        self.bought(finance_made_up.SECOND, 0, total=5649, invoice=False, status="Cancelled")
        self.bought(finance_made_up.THIRD, 10900)
        self.came_back(finance_made_up.THIRD, "SKU-A")["Total Refund Amount"] = "SGD 100.00"
        self.fillers(["Shopee"])
        self.exported(self.ORDER, 11099, "Shopee")
        self.exported(finance_made_up.SECOND, 5649, "Shopee", status="Cancelled")
        self.exported(finance_made_up.THIRD, 10900, "Shopee", items=((None, ""), (0, "")))
        self.run_with_orders()
        read = run(self.net_sales_file(), {"fn": "exports"})[0]
        self.assertEqual((read["why"], read["detail"]), ("", ""))
        for month in read["data"]["months"]:
            self.assertEqual([(s["step"], s["unknown"]) for s in month["steps"]], [(s["step"], s["unknown"]) for s in self.finance(month["platform"])["steps"]])


class AgainstHome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Reports()

    def why(self, fx=None, month="2026-10", platform=SHOP, **how):
        return (fx or self.fx).ask({"fn": "margin", "month": month, "platform": platform}, **how)[0][0]["why"]

    def test_the_payout_leads_to_homes_margin_to_the_cent(self):
        fx = Reports()
        fx.invoice(SHOP, "NEW-IN-OCTOBER", "IV-NEWOCT", "2026-10-25", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0]])
        fx.wait("WAITS-ONE", "2026-10-26", shipping=199)
        for month in ("2026-09", "2026-10"):
            self.assertEqual(fx.ask({"fn": "margin", "month": month})[0], [{"platform": p, "why": "", "odd": []} for p in (LAZ, SHOP)])

    def test_sales_fees_cost_and_profit_are_each_held_against_home(self):
        for figure in ("sales", "fees", "cost", "profit_after_fees"):
            self.assertEqual(self.why(other=.01, off=figure), "differs", figure)
            self.assertEqual(self.why(platform=LAZ, other=.01, off=figure), "", "the other platform still agrees")

    def test_the_gst_on_the_fees_is_really_the_gst(self):
        """It is what is left over, so a fee that is wrong in both files would hide in it."""
        net = copy.deepcopy(self.fx.net)
        net["payment_reports"]["gst_percent"] = 7
        self.assertEqual(self.why(net=net), "differs")

    def test_a_difference_without_an_order_of_an_unfinished_day_is_no_day_that_is_not_over(self):
        self.assertEqual(self.why(short=3), "differs")

    def test_autocounts_orders_count_up_to_the_last_finished_day(self):
        fx = Reports()
        fx.invoice(SHOP, "NEW-ONE", "IV-A", "2026-10-25", [["SOCK-S", "Made-up Socks", 1, 12.0, 0, -1.0, -2.5, 0]])
        fx.invoice(SHOP, "NEW-ONE", "IV-B", "2026-11-10", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0]])
        self.assertEqual(self.why(fx), "")
        fx.feed["months"][-1]["orders"][-1]["documents"][0]["date"] = "2026-11-12"
        self.assertEqual(self.why(fx, cut=False), "")

    def test_a_month_that_the_figures_per_item_do_not_have(self):
        fx = Reports()
        fx.drop("2026-10", LAZ)
        self.assertEqual((self.why(fx, platform=LAZ), self.why(fx)), ("month", ""))
        self.assertEqual(run(self.fx.net, {"fn": "margin", "month": "2026-10", "platform": SHOP})[0][0]["why"], "off")

    def test_orders_of_a_day_the_sales_files_do_not_have_yet(self):
        """The Hub's other pages end on the last finished day; SiteGiant's month can be ahead of it."""
        fx = Reports()
        day = fx.days["as_of_local"][:10]
        fx.orders.append((SHOP, "TODAY", day, [["SOCK-S", 1, 0, 0, 2180, 0, 0, 218, 0, 0, 0, 0, 0, 400]]))
        fx.orders.append((SHOP, "BEFORE", "2026-11-05", [["SOCK-S", 1, 0, 0, 1090, 0, 0, 109, 0, 0, 0, 0, 0, 400]]))
        fx.net = fx.file(fx.orders)
        fx.net["payment_reports"] = fx.reports()
        self.assertEqual(fx.ask({"fn": "margin", "month": "2026-11", "platform": SHOP})[0], [{"platform": SHOP, "why": "", "odd": []}])

    def test_a_fee_that_is_not_ours_and_has_no_reason_names_its_order(self):
        fx = Reports()
        fx.shipping_back(fx.month("2026-10", SHOP))
        order = next(o for o in fx.month("2026-10", SHOP)["orders"] if o[0] == "SHOPEE-2026-10-03")
        said = fx.ask({"fn": "margin", **OCT})[0]
        self.assertEqual([w["odd"] for w in said], [[], []], "this order has a reason: a refund that only the return list has")
        self.assertTrue(order[12])
        rows = [o for o in fx.month("2026-10", SHOP)["orders"] if o[2] == "Completed" and not o[12]]
        self.odd(fx, rows[0])
        said = fx.ask({"fn": "margin", **OCT})[0]
        self.assertEqual([w["odd"] for w in said], [[], [{"number": rows[0][0], "day": rows[0][1], "cents": 100}]])

    @staticmethod
    def odd(fx, order):
        """1.00 more fees in the report than the Hub has, taken off the payout."""
        m = fx.month("2026-10", SHOP)
        kinds = [c[1] for c in m["columns"]]
        fee, pay = kinds.index("fees"), kinds.index("payout")
        order[3], order[4] = order[3] - 100, order[4] + 100
        order[-1][fee], order[-1][pay] = order[-1][fee] + 100 * -m["columns"][fee][2], order[-1][pay] - 100
        m["totals"][fee], m["totals"][pay] = m["totals"][fee] + 100 * -m["columns"][fee][2], m["totals"][pay] - 100
        for s in m["steps"]:
            s["cents"] += {"payout": -100, "fees": 100}.get(s["step"], 0)


class OnTheChecksPage(unittest.TestCase):
    """What the page Marketplace net sales warned about stands on Checks, Data issues (#292 row 312)."""

    @classmethod
    def setUpClass(cls):
        cls.fx = Reports()
        cls.fx.net["finance_exports"] = Block().net["finance_exports"]
        for m in cls.fx.net["finance_exports"]["months"]:
            cls.match(cls.fx.net, m)

    @staticmethod
    def match(net, m):
        """The steps of the export end on the net sales of this file."""
        figure = next(x["figure"][0] + x["figure"][2] for x in net["months"] if (x["month"], x["platform"]) == (m["month"], m["platform"]))
        by = {s["step"]: s for s in m["steps"]}
        by["net_sales"]["cents"], by["gst"]["cents"] = figure, figure - by["net_sale"]["cents"]

    def checks(self, month="2026-10", platform="all", net=None, **how):
        return self.fx.ask({"fn": "checks", "month": month, "platform": platform}, net=net, **how)[0]

    def agreed(self):
        """Every step has its reason, and one order of each month is Confirmed."""
        net = copy.deepcopy(self.fx.net)
        for m in net["months"]:
            m["orders"][0][3], m["orders"][0][5], m["open"] = "Confirmed", "", m["open"] - 1
        for m in net["finance_exports"]["months"]:
            for o in m["orders"]:
                if o[5].pop("not_explained", None):
                    o[5]["shipping"] = o[4] - o[3]
            steps = m["steps"]
            lost = [s for s in steps if s["step"] == "not_explained"]
            for s in lost:
                steps.remove(s)
                shipping = next(x for x in steps if x["step"] == "shipping")
                shipping.update(cents=shipping["cents"] + s["cents"], orders=shipping["orders"] + s["orders"])
        return net

    def test_a_month_that_agrees_has_no_trouble_and_names_each_check(self):
        checks = self.checks(net=self.agreed())
        self.assertEqual(troubles(checks), {})
        self.assertEqual(clear(checks), ["payout", "oddFees", "export", "moved"])
        for c in checks:
            self.assertTrue(all(c[k] for k in ("title", "help", "level", "noun", "cols")), c["key"])

    def test_every_amount_has_its_words(self):
        code = "const W = require(process.argv[1] + '/hub/hub_words.js'), C = require(process.argv[1] + '/shared/xb_columns.js').make(W); process.stdout.write(JSON.stringify(JSON.parse(process.argv[2]).map((x) => C.meaning(x[0], x[1]))))"
        pairs = [["iss-" + c["key"], col[1]] for c in self.checks(net=self.agreed()) for col in c["cols"] if len(col) > 2]
        out = subprocess.run(["node", "-e", code, str(ROOT / "dashboards").replace("\\", "/"), json.dumps(pairs)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual([p for p, words in zip(pairs, json.loads(out.stdout)) if not words], [])
        self.assertEqual(len(pairs), 4)

    def test_a_payout_that_does_not_lead_to_home_names_the_platform_and_the_month(self):
        checks = self.checks(net=self.agreed(), other=.01)
        self.assertEqual(troubles(checks), {"payout": [{"platform": SHOP, "what": "The payout, less fees and cost, does not lead to the margin of Oct 2026 on Home."}]})
        self.assertEqual(next(c for c in checks if c["key"] == "payout")["level"], "warn")
        self.assertEqual(troubles(self.checks(net=self.agreed(), platform=LAZ, other=.01)), {}, "only of the platform that is picked")

    def test_an_order_of_the_export_without_a_reason_is_named(self):
        self.assertEqual(troubles(self.checks()), {"export": [{"platform": SHOP, "order_id": "261006FAKE0005", "date": "2026-10-06", "amount": -.1, "what": "No reason found"}]})

    def test_fees_without_a_reason_are_named_with_their_order(self):
        fx = copy.deepcopy(self.fx)
        fx.net = self.agreed()
        order = [o for o in fx.month("2026-10", SHOP)["orders"] if o[2] == "Completed" and not o[12]][0]
        AgainstHome.odd(fx, order)
        rows = troubles(fx.ask({"fn": "checks", **OCT})[0])
        self.assertEqual(rows, {"oddFees": [{"platform": SHOP, "order_id": order[0], "date": order[1], "amount": 1}]})

    def test_net_sales_that_changed_after_they_were_confirmed(self):
        net = self.agreed()
        m = next(x for x in net["months"] if (x["month"], x["platform"]) == ("2026-09", LAZ))
        m["figure"] = [m["figure"][0] - 250, "Confirmed", m["figure"][2] + 250]
        for o in m["orders"]:
            o[3], o[5] = "Confirmed", ""
        m["open"] = 0
        got = troubles(self.checks("2026-09", net=net))
        self.assertEqual(got["moved"], [{"platform": LAZ, "what": "Month", "order_id": "", "date": "", "was": m["figure"][0] / 100, "change": m["figure"][2] / 100}])

    def still_open(self, change):
        """October on Shopee, Provisional as one order is open. change(orders, days): what moved after it was Confirmed."""
        net = self.agreed()
        m = next(x for x in net["months"] if (x["month"], x["platform"]) == ("2026-10", SHOP))
        for o in m["orders"]:
            o[3], o[4], o[5] = "Confirmed", 0, ""
        m["orders"][-1][3], m["orders"][-1][5] = "Provisional", "no payout yet"
        m["days"] = [[day, sum(o[2] for o in m["orders"] if o[1] == day), "Confirmed", 0] for day in sorted({o[1] for o in m["orders"]})]
        m["days"][-1][1] += m["figure"][0] - sum(d[1] for d in m["days"])
        m["figure"], m["open"] = [m["figure"][0] + m["figure"][2], "Provisional", 0], 1
        change(m["orders"], m["days"])
        return net, m

    @staticmethod
    def moved(figure, cents):
        """figure: [.., cents, status, changed]. Today's amount stays, so every total still adds up."""
        at = -3 if isinstance(figure[-1], int) else -4
        figure[at], figure[at + 2] = figure[at] - cents, cents

    def test_an_order_that_changed_after_it_was_confirmed_is_named_in_a_month_that_is_still_open(self):
        def change(orders, days):
            self.moved(orders[0], -250)
            self.moved(next(d for d in days if d[0] == orders[0][1]), -250)
        net, m = self.still_open(change)
        checks, o = self.checks(net=net), m["orders"][0]
        self.assertEqual(troubles(checks), {"moved": [{"platform": SHOP, "what": "Order", "order_id": o[0], "date": o[1], "was": o[2] / 100, "change": -2.5}]}, "its day changed with it and is not said again")
        self.assertEqual(next(c for c in checks if c["key"] == "moved")["level"], "crit")
        self.assertEqual(troubles(self.checks(net=net, platform=LAZ)), {}, "only of the platform that is picked")
        one = {"toCheck": 0, "openOn": "all", "noFee": 0}
        self.assertEqual(self.fx.ask({"fn": "mark", "check": one, **OCT}, net=net)[0], dict(one, toCheck=1, openOn=SHOP))
        told = next(c for c in self.fx.ask({"fn": "told", **OCT}, net=net)[0] if c["check"].startswith("Net sales that changed"))
        self.assertEqual((told["state"], told["lines"], told["orders"]), ("to check", [], [{"platform": SHOP, "orders": 1}]))

    def test_a_day_that_changed_without_such_an_order_is_named(self):
        net, m = self.still_open(lambda orders, days: self.moved(days[1], 700))
        day = m["days"][1]
        self.assertEqual(troubles(self.checks(net=net)), {"moved": [{"platform": SHOP, "what": "Day", "order_id": "", "date": day[0], "was": day[1] / 100, "change": 7}]})

    def test_a_day_that_changed_by_more_than_its_order_is_named_too(self):
        """Another order of that day went back to the amount that it was Confirmed at, so it has no change left and its day has."""
        def change(orders, days):
            self.moved(orders[0], -250)
            self.moved(next(d for d in days if d[0] == orders[0][1]), 5000)
        net, m = self.still_open(change)
        self.assertEqual([(r["what"], r["change"]) for r in troubles(self.checks(net=net))["moved"]], [("Order", -2.5), ("Day", 50)])

    def confirmed_month(self, cents, *parts):
        """The month is Confirmed too and changed by `cents`. parts: ("order" or "day", which one, cents)."""
        def change(orders, days):
            for what, n, c in parts:
                self.moved({"order": orders, "day": days}[what][n], c)
        net, m = self.still_open(change)
        m["orders"][-1][3], m["orders"][-1][5], m["open"] = "Confirmed", "", 0
        m["figure"] = [m["figure"][0] - cents, "Confirmed", cents]
        return [(r["what"], r["order_id"] or r["date"], r["change"]) for r in troubles(self.checks(net=net)).get("moved", [])], m

    def test_a_confirmed_month_that_changed_by_one_order_is_one_change(self):
        rows, m = self.confirmed_month(-250, ("order", 0, -250), ("day", 0, -250))
        self.assertEqual(m["orders"][0][1], m["days"][0][0], "the order is one of that day")
        self.assertEqual(rows, [("Order", m["orders"][0][0], -2.5)], "not the month, the day and the order")
        rows, m = self.confirmed_month(700, ("day", 1, 700))
        self.assertEqual(rows, [("Day", m["days"][1][0], 7)], "nor the month and the day")

    def test_an_order_that_turned_up_late_is_named_itself(self):
        net, m = self.still_open(lambda orders, days: None)
        late, day = m["orders"][0], m["days"][0]
        for figure, cents in ((late, late[2]), (day, late[2])):
            self.moved(figure, cents)
        self.assertEqual(troubles(self.checks(net=net))["moved"], [{"platform": SHOP, "what": "Order", "order_id": late[0], "date": late[1], "was": 0, "change": late[4] / 100}])

    def test_a_month_with_more_than_its_orders_and_days_explain_is_named_beside_them(self):
        rows, m = self.confirmed_month(450, ("order", 0, -250), ("day", 0, -250))
        self.assertEqual(rows, [("Month", "", 4.5), ("Order", m["orders"][0][0], -2.5)])
        rows, m = self.confirmed_month(5000, ("order", 0, -250), ("day", 0, 5000))
        self.assertEqual(rows, [("Order", m["orders"][0][0], -2.5), ("Day", m["days"][0][0], 50)], "the change of the order is in that of its day")
        rows, m = self.confirmed_month(0, ("order", 0, -250), ("day", 0, -250))
        self.assertEqual([r[0] for r in rows], ["Order"], "a month that was Confirmed after the change has none")

    def test_each_is_rounded_by_itself_so_a_cent_or_two_over_many_orders_is_no_change(self):
        rows, _ = self.confirmed_month(-752, *((what, n, -250) for n in (0, 1, 2) for what in ("order", "day")))
        self.assertEqual([r[0] for r in rows], ["Order"] * 3)

    def test_one_cent_is_rounding_and_no_change(self):
        def change(orders, days):
            self.moved(orders[0], 1)
            self.moved(days[1], -1)
        checks = self.checks(net=self.still_open(change)[0])
        self.assertEqual(troubles(checks), {})
        self.assertIn("moved", clear(checks))
        checks = self.checks(net=self.still_open(lambda orders, days: self.moved(days[1], 2))[0])
        self.assertEqual([r["change"] for r in troubles(checks)["moved"]], [.02])

    def without(self, ym, *platforms, key=None):
        """The weekly file does not have this month of these platforms, in any of its lists: so it is at the start of a month."""
        net = self.agreed()
        blocks = [net, net["payment_reports"], net["finance_exports"], net["sitegiant"]]
        for b in blocks:
            for k in ("months", "months_missing"):
                if k in b:
                    b[k] = [m for m in b[k] if m["month"] != ym or m["platform"] not in platforms]
        return net

    def test_a_month_that_the_weekly_file_does_not_have_yet_is_neither_clear_nor_trouble(self):
        checks = self.checks("2026-10", net=self.without("2026-10", SHOP, LAZ))
        self.assertEqual((clear(checks), troubles(checks)), ([], {}))
        self.assertEqual(not_yet(checks), "Not compared yet: SiteGiant's weekly file does not have this month.")
        self.assertEqual([(c["level"], c["word"]) for c in checks], [("idle", "Not compared")])
        one = {"toCheck": 0, "openOn": "all", "noFee": 0}
        net = self.without("2026-10", SHOP, LAZ)
        self.assertEqual(self.fx.ask({"fn": "mark", "check": one, **OCT}, net=net)[0], one, "a new month sets no mark")
        self.assertEqual([(c["state"], c["lines"]) for c in self.fx.ask({"fn": "told", **OCT}, net=net)[0]], [("noted", [{"what": not_yet(checks)}])])

    def test_the_sales_files_start_before_the_weekly_file(self):
        checks = self.checks("2026-08")
        self.assertEqual((clear(checks), troubles(checks)), ([], {}))
        self.assertEqual(not_yet(checks), "Not compared: SiteGiant's weekly file starts with Sep 2026.")

    def test_one_platform_without_the_month_is_named_and_nothing_is_clear_for_both(self):
        net = self.without("2026-10", LAZ)
        checks = self.checks(net=net)
        self.assertEqual((clear(checks), troubles(checks)), ([], {}))
        self.assertEqual(not_yet(checks), "Not compared yet: SiteGiant's weekly file does not have Lazada for this month.")
        self.assertEqual(not_yet(self.checks(net=net, platform=LAZ)), not_yet(checks))
        shopee = self.checks(net=net, platform=SHOP)
        self.assertEqual((clear(shopee), not_yet(shopee)), (["payout", "oddFees", "export", "moved"], ""), "Shopee alone was compared")
        net = self.agreed()
        next(m for m in net["finance_exports"]["months"] if (m["month"], m["platform"]) == ("2026-10", LAZ))["order_export"].update(read=False, why="no order export was given")
        checks = self.checks(net=net)
        self.assertEqual(clear(checks), ["payout", "oddFees", "moved"], "Lazada's export was not compared, so the export is not clear for both")
        self.assertEqual([r["platform"] for r in troubles(checks)["notCompared"]], [LAZ])

    def test_changes_after_confirmed_are_clear_only_when_something_is_confirmed(self):
        def none(orders, days):
            for o in orders:
                o[3], o[5] = "Provisional", "no payout yet"
            for d in days:
                d[2] = "Provisional"
        net, m = self.still_open(none)
        m["open"] = len(m["orders"])
        self.assertNotIn("moved", clear(self.checks(net=net, platform=SHOP)))
        self.assertIn("payout", clear(self.checks(net=net, platform=SHOP)))
        m["orders"][0][3], m["orders"][0][5], m["open"] = "Confirmed", "", m["open"] - 1
        self.assertIn("moved", clear(self.checks(net=net, platform=SHOP)), "one Confirmed order is something that could change")

    def test_a_file_without_the_order_export_says_so(self):
        net = self.agreed()
        del net["finance_exports"]
        checks = self.checks(net=net)
        self.assertEqual((clear(checks), troubles(checks)), (["payout", "oddFees", "moved"], {}))
        self.assertEqual(not_yet(checks), "The order export is not compared yet: SiteGiant's weekly file does not have it.")

    def test_a_month_that_is_not_compared_says_why_and_is_no_fault(self):
        net = self.agreed()
        pay, ex = net["payment_reports"], net["finance_exports"]
        pay["months"] = [m for m in pay["months"] if m["month"] != "2026-09"]
        pay["months_missing"] = [{"month": "2026-09", "platform": SHOP}, {"month": "2026-09", "platform": LAZ, "source": "Lazada's income report", "why": "SiteGiant does not have this month"}]
        ex["months"] = [m for m in ex["months"] if (m["month"], m["platform"]) != ("2026-09", SHOP)]
        ex["months_missing"] = [{"month": "2026-09", "platform": SHOP, "why": "the export stops at 28 Sep"}]
        checks = self.checks("2026-09", net=net)
        got = [(r["platform"], r["what"]) for r in troubles(checks)["notCompared"]]
        self.assertEqual(got[:3], [(SHOP, "SiteGiant's payment report of Sep 2026 is not here yet."), (LAZ, "SiteGiant does not have this month."), (SHOP, "The order export is not compared: the export stops at 28 Sep.")])
        self.assertFalse([w for _, w in got if "not fully known" in w], "the export that is not there is the one reason, said once")
        self.assertIn((LAZ, "The order export is not used: no order export was given. The steps start from the payment report."), got)
        self.assertEqual(list(troubles(checks)), ["notCompared"])
        self.assertEqual(checks[-1]["level"], "idle")

    def test_a_step_of_the_export_that_is_not_known_is_said(self):
        net = self.agreed()
        next(s for m in net["finance_exports"]["months"] if (m["month"], m["platform"]) == ("2026-10", SHOP) for s in m["steps"] if s["step"] == "shipping").update(says="Shipping that the buyer paid", unknown="the report stops at 28 Oct")
        self.assertEqual(troubles(self.checks(net=net)), {"notCompared": [{"platform": SHOP, "what": "Shipping that the buyer paid: not fully known. The report stops at 28 Oct."}]})
        self.assertEqual(clear(self.checks(net=net)), ["payout", "oddFees", "moved"])

    def test_the_mark_on_the_tab_counts_what_is_to_check_and_opens_on_its_platform(self):
        one, all_ = {"toCheck": 0, "openOn": "all", "noFee": 0}, {"toCheck": 2, "openOn": LAZ, "noFee": 3}
        ask = lambda net, check, **how: self.fx.ask({"fn": "mark", "check": check, **OCT}, net=net, **how)[0]  # noqa: E731
        self.assertEqual(ask(self.agreed(), all_), all_, "a month that agrees changes nothing")
        self.assertIsNone(ask(None, None))
        self.assertEqual(ask(None, one), dict(one, toCheck=1, openOn=SHOP))
        self.assertEqual(ask(None, all_), dict(all_, toCheck=3, openOn="all"))
        net = self.agreed()
        net["payment_reports"]["version"] = 2
        self.assertEqual(ask(net, one), dict(one, toCheck=1, openOn="all"), "a part that is refused is of both platforms")

    def test_ask_claude_gets_the_checks_and_no_order(self):
        told = self.fx.ask({"fn": "told", **OCT})[0]
        self.assertNotIn("FAKE", json.dumps(told))
        self.assertEqual([(c["state"], c["orders"]) for c in told if c["check"].startswith("Order export")], [("to check", [{"platform": SHOP, "orders": 1}])])
        self.assertEqual({c["state"] for c in told if not c["check"].startswith("Order export")}, {"nothing found"})

    def test_a_refund_that_cannot_be_read_is_said(self):
        net = self.agreed()
        m = next(x for x in net["finance_exports"]["months"] if (x["month"], x["platform"]) == ("2026-10", SHOP))
        m["return_list"]["in_part"].update(each_once=None, column=None)
        self.assertEqual(troubles(self.checks(net=net)), {"notCompared": [{"platform": SHOP, "what": "A refund or a day on SiteGiant's return list cannot be read."}]})

    def test_a_refused_part_is_trouble_with_its_reference_and_an_old_file_is_not(self):
        for key, where in (("payment_reports", "payout"), ("finance_exports", "export")):
            net = self.agreed()
            net[key]["version"] = 2
            rows = troubles(self.checks(net=net))
            self.assertEqual(list(rows), [where])
            self.assertIn("Reference: HUB-TEST.", rows[where][0]["what"])
            del net[key]
            rows = troubles(self.checks(net=net))
            self.assertEqual(rows, {})
            what = {"payment_reports": "The payout is not compared yet: SiteGiant's weekly file does not have the fee lines.", "finance_exports": "The order export is not compared yet: SiteGiant's weekly file does not have it."}[key]
            self.assertEqual(not_yet(self.checks(net=net)), what)

    def test_without_the_weekly_file_it_says_that_nothing_is_compared(self):
        checks = self.fx.ask({"fn": "checks", "nothing": True, **OCT})[0]
        self.assertEqual((clear(checks), troubles(checks)), ([], {}))
        self.assertEqual(not_yet(checks), "Not compared: SiteGiant's weekly file could not be loaded.")

    def test_what_was_not_compared_is_never_clear(self):
        self.assertEqual(clear(self.checks("2026-09", net=self.agreed())), ["payout", "oddFees", "moved"], "September has no order export")
        net = self.agreed()
        del net["payment_reports"]
        self.assertEqual(clear(self.checks("2026-10", net=net)), ["export", "moved"])

    def test_a_month_before_these_files_has_no_trouble_of_a_refused_part(self):
        net = self.agreed()
        net["payment_reports"]["version"] = 2
        checks = self.checks("2026-07", net=net)
        self.assertEqual((clear(checks), troubles(checks)), ([], {}))
        self.assertIn("starts with Sep 2026", not_yet(checks))


class DamagedPaymentReports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Reports()

    def test_a_file_without_the_key_is_an_old_one(self):
        net = {k: v for k, v in self.fx.net.items() if k != "payment_reports"}
        self.assertEqual(run(net, {"fn": "payments"})[0]["why"], "absent")
        self.assertEqual(run(dict(net, payment_reports=None), {"fn": "payments"})[0]["why"], "absent")
        self.assertEqual(run(self.fx.net, {"fn": "lines"}), [["", ""]])

    def test_a_damaged_key_is_refused_as_a_whole(self):
        def month(net):
            return self.fx.month("2026-10", SHOP, net)
        damages = {
            "version": lambda n: n["payment_reports"].update(version=2), "not a list": lambda n: n["payment_reports"].update(months={}),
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
                read, line = run(net, {"fn": "payments"}, {"fn": "lines"})
                self.assertEqual((read["data"], read["why"]), (None, "refused"))
                self.assertEqual(line[0], "SiteGiant's fee lines could not be used, because they do not add up. The figures of the Hub are not affected. Reference: HUB-TEST.")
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
            "order columns": lambda n: n["payment_reports"]["order_columns"].reverse()}
        for says, damage in damages.items():
            with self.subTest(says):
                net = copy.deepcopy(self.fx.net)
                damage(net)
                read = run(net, {"fn": "payments"})[0]
                self.assertEqual((read["data"], read["why"]), (None, "refused"))
                self.assertIn(says.strip(), read["detail"])


class DamagedOrderExports(unittest.TestCase):
    def test_each_rule_refuses_what_no_other_rule_sees(self):
        def more(d):
            d(LAZ)["orders"][0][3] += 1

        def swap(d):
            """The parts of two steps change places, so every order still adds up."""
            for o in d(SHOP)["orders"]:
                if "returns" in o[5]:
                    o[5]["returns"], o[5]["more_taken"] = o[5]["more_taken"], o[5]["returns"]

        def step(name, platform=SHOP):
            return lambda d: next(s for s in d(platform)["steps"] if s["step"] == name)

        def off(name, field, value, platform=SHOP):
            return lambda d: step(name, platform)(d).update({field: value})

        def moved(d):
            """One cent from GST to an amount without orders: only the way to the total shows it."""
            step("net_sale")(d)["cents"] += 1
            step("gst")(d)["cents"] -= 1

        def twice(d):
            steps = d(SHOP)["steps"]
            steps.insert(-1, dict(steps[-2], cents=0))

        def unexplained_part(d):
            d(SHOP)["orders"][0][5].update(new=100, other=-100)
        for what, change, says in (
                ("an order", more, "steps of an order"), ("two steps", swap, "orders do not add up to a step"), ("a number of orders", off("returns", "orders", 2), "orders do not add up to a step"),
                ("no reason", off("cancelled", "cents", None), "without its amount or a reason"), ("a total", moved, "steps do not add up"),
                ("the month's figure", lambda d: (step("gst")(d).update(cents=step("gst")(d)["cents"] + 1), step("net_sales")(d).update(cents=step("net_sales")(d)["cents"] + 1)), "is not the month's net sales"),
                ("a step twice", twice, "step twice"), ("half a return list", lambda d: d(SHOP)["return_list"]["in_part"].update(column=None), "return list"),
                ("a part of no step", unexplained_part, "order with an unknown step"), ("the return list", lambda d: d(SHOP)["return_list"]["given_back"].update(each_once=9999), "is not the return list"),
                ("an order twice", lambda d: d(SHOP)["orders"].append(["261002FAKE0001", "2026-10-02", "", 0, 0, {}]), "order twice"), ("another month", lambda d: d(SHOP)["orders"][0].__setitem__(1, "2026-11-02"), "order of another month"),
                ("a half cent", lambda d: d(SHOP)["orders"][0].__setitem__(3, 20000.5), "is not whole"), ("a word for a sum", off("returns", "says", None), "is not text"), ("a missing export without a reason", lambda d: d(LAZ)["order_export"].update(read=False, why=""), "without a reason")):
            with self.subTest(what):
                fx = Block()
                change(fx.of)
                read, line = fx.ask({"fn": "exports"}, {"fn": "lines"})
                self.assertEqual((read["data"], read["why"]), (None, "refused"))
                self.assertIn(says, read["detail"])
                self.assertNotIn("FAKE", read["detail"])
                self.assertIn("HUB-TEST", line[1])

    def test_a_key_that_is_not_whole_is_refused(self):
        for what, change in (
                ("version", lambda k: k.update(version=2)), ("columns", lambda k: k["order_columns"].reverse()), ("a month nobody names", lambda k: k["months"].pop()), ("a month twice", lambda k: k["months"].append(k["months"][0])),
                ("a missing month without its reason", lambda k: k["months_missing"].append(dict(month=k["months"][-1]["month"], platform=k["months"].pop()["platform"], why=""))), ("no months", lambda k: k.pop("months"))):
            with self.subTest(what):
                fx = Block()
                change(fx.net["finance_exports"])
                self.assertEqual(fx.ask({"fn": "exports"})[0]["why"], "refused")


if __name__ == "__main__":
    unittest.main()
