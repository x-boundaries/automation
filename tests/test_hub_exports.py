"""Offline tests for finance's two SiteGiant exports on the Hub: from the order export to our net sales (dashboards/hub/hub_exports.js,
#520 row 96).

Two sources, both made up. The real monthly tool writes the first files (test_marketplace_finance_exports.py), so a change to the
key `finance_exports` shows here. The other blocks are written here by hand, so what the page has to show is known without the tool.
Node runs the real modules. No network. A missing Node fails the tests.
"""

import copy
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_marketplace_finance_exports as made_up  # noqa: E402
from tests.test_hub_figures import LAZ, SHOP, Files  # noqa: E402
from tests.test_hub_payments import number, plain  # noqa: E402

DRIVER = r"""
const D = process.argv[1], hub = (n) => require(D + '/hub/' + n + '.js');
const HN = hub('hub_marketplace'), HT = hub('hub_tables'), HX = hub('hub_xlsx'), N = hub('hub_notes'), W = hub('hub_words'), C = require(D + '/shared/xb_columns.js').make(W), HP = hub('hub_payments'), HE = hub('hub_exports');
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), net = HN.parse(job.net), read = HE.read(job.net, net), all = new Set(job.all || []);
  const ui = { esc, isAll: (k) => all.has(k) || all.has('*'), allBtn: (k, n, what) => '<button data-showall="' + esc(k) + '">Show all ' + n + ' ' + what + '</button>', tbar: (t) => '<div class="tbar"><h3>' + esc(t) + '</h3></div>',
    guide: () => N.guide(W.GUIDES.exports, 'exportGuide'), search: (q) => '<input id="netQ" value="' + esc(q) + '">' };
  const view = (c) => HE.view(read.data, { month: c.month, platform: c.platform || 'all' });
  process.stdout.write(JSON.stringify(job.calls.map((c) => {
    if (c.fn === 'read') return read;
    if (c.fn === 'line') return HE.line(read, 'HUB-TEST');
    if (c.fn === 'view') return view(c);
    if (c.fn === 'html') return HE.html(view(c), Object.assign({ open: {}, query: '' }, c.sel), ui);
    if (c.fn === 'snapshot') return HE.snapshot(view(c));
    if (c.fn === 'file') return HE.file(view(c)).map((x) => HT.sheet(x));
    if (c.fn === 'xlsx') return HX.build({ sheets: HE.file(view(c)).map((x) => HT.sheet(x)) }).length;
    if (c.fn === 'means') return c.pairs.map((x) => C.meaning(x[0], x[1]));
    if (c.fn === 'tabs') { const t = HE.tabs(c.pay ? HP.TABS : null, c.own); return [t.map((x) => x[0]), HE.tabOf(t, c.picked)]; }
    if (c.fn === 'guide') return W.GUIDES.exports;
  })));
});
"""
OCT, SEP = {"month": "2026-10"}, {"month": "2026-09"}
EXPORT, REPORT = "Total of SiteGiant's order export", "Total of the orders in SiteGiant's payment report"
ONLY_EXPORT = "Lazada's payment report leaves cancelled orders out; only the order export has them"
STEPS = ("returns", "only_on_list", "cancelled", "lost", "shipping", "cancelled_items", "platform_voucher", "rebate", "co_fund", "more_taken", "less_taken", "in_part", "report_refund", "shopee_took", "never_loaded", "no_amounts",
         "not_in_report", "not_in_export", "not_explained")


def run(net, *calls, all_=()):
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps({"net": net, "calls": calls, "all": list(all_)}), capture_output=True, text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2500:])
    return json.loads(p.stdout)


def rows_of(page, table="netExport"):
    """{title of a line: its cells}. A line's own small print is not in its title."""
    start = page.index('id="' + table + '"')
    part = page[start:page.index("</table></div>", start)] if table != "netExport" else page[start:page.index("counts once.", start)]
    out = {}
    for tr in re.findall(r"<tr[^>]*>(?:(?!<tr).)*?</tr>", part, re.S):
        cells = re.findall(r"<td[^>]*>.*?</td>", tr, re.S)
        if len(cells) > 1:
            out[re.sub("^[^\\w]+", "", plain(cells[0].split('<span class="under')[0]))] = [plain(c) for c in cells[1:]]
    return out


def opened(*keys):
    return {"open": dict.fromkeys(keys, True)}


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
        for name in STEPS:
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


class TheToolsOwnFile(made_up.FinanceCase):
    """The key as scripts/marketplace_match.py writes it."""

    def test_every_step_reaches_the_page_as_the_file_has_it(self):
        self.bought(self.ORDER, 10900, paid_shipping=199, rebate=300)
        self.bought(made_up.SECOND, 0, total=5649, invoice=False, status="Cancelled")
        self.bought(made_up.THIRD, 10900)
        self.came_back(made_up.THIRD, "SKU-A")["Total Refund Amount"] = "SGD 100.00"
        self.fillers(["Shopee"])
        self.exported(self.ORDER, 11099, "Shopee")
        self.exported(made_up.SECOND, 5649, "Shopee", status="Cancelled")
        self.exported(made_up.THIRD, 10900, "Shopee", items=((None, ""), (0, "")))
        self.run_with_orders()
        at = {"month": "2026-11"}
        read, page = run(self.net_sales_file(), {"fn": "read"}, dict(at, fn="html", sel=opened("x|group|returns", "x|group|discounts", "x|group|cancelled")))
        self.assertEqual((read["why"], read["detail"]), ("", ""))
        rows, here = rows_of(page), {c: {s["step"]: s for s in self.finance(c)["steps"]} for c in ("Shopee", "Lazada")}
        for title, step in (("Total of the orders", "orders"), ("Given back on the return list", "returns"), ("Taken back beyond the return list", "more_taken"), ("Cancelled orders", "cancelled"), ("Shipping that the buyer paid", "shipping"),
                            ("Rebates", "rebate"), ("Net sales with GST", "net_sale"), ("GST", "gst"), ("Net sales", "net_sales")):
            for i, channel in enumerate(("Shopee", "Lazada")):
                s = here[channel].get(step)
                self.assertEqual(rows[title][i], "-" if s is None else "not known" if s["cents"] is None else rows[title][i], (title, channel))
                if s and s["cents"] is not None:
                    self.assertEqual(number(rows[title][i].lstrip("+")), s["cents"], (title, channel))
        self.assertIn(here["Lazada"]["cancelled"]["unknown"], plain(page))
        self.assertIn(here["Shopee"]["more_taken"]["says"], plain(page))
        self.assertEqual(number(rows_of(page, "netReturns")["Given back, each return once"][0]), 10000)


class FromTheExportToNetSales(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Block()

    def test_the_first_look_is_short_and_leads_to_the_months_net_sales(self):
        page, v = self.fx.ask(dict(OCT, fn="html"), dict(OCT, fn="view"))
        rows = rows_of(page)
        self.assertEqual(list(rows), ["Total of the orders", "Returns", "Cancelled orders", "Shipping that the buyer paid", "Discounts that the platforms pay us", "No reason found", "Net sales with GST", "GST", "Net sales"])
        self.assertEqual((rows["Total of the orders"], rows["Returns"], rows["Cancelled orders"], rows["Discounts that the platforms pay us"]), (["433.50", "142.60"], ["-109.00", "0.00"], ["-60.00", "-"], ["+3.00", "+5.00"]))
        for i, p in enumerate((SHOP, LAZ)):
            cells = [0 if c[i] == "-" else number(c[i].lstrip("+")) for c in rows.values()]
            self.assertEqual(sum(cells[:-3]), cells[-3], "the lines lead to net sales with GST")
            self.assertEqual(cells[-3] + cells[-2], cells[-1])
            figure = next(m["figure"] for m in self.fx.net["months"] if (m["month"], m["platform"]) == ("2026-10", p))
            self.assertEqual(cells[-1], figure[0] + figure[2])
        self.assertEqual([p["platform"] for p in v["parts"]], [SHOP, LAZ])

    def test_a_press_opens_the_steps_with_the_files_own_words_then_the_orders_then_the_order(self):
        shut, steps, orders, one = self.fx.ask(*[dict(OCT, fn="html", sel=opened(*k)) for k in ([], ["x|group|returns"], ["x|group|returns", "x|returns"], ["x|group|returns", "x|returns", "o|x|returns|Shopee|261004FAKE0003"])])
        self.assertNotIn("What the file says of", shut)
        self.assertEqual({k: rows_of(steps)[k] for k in ("Given back on the return list", "Taken back beyond the return list", "Not taken back from us yet")},
                         {"Given back on the return list": ["-100.00", "-43.60"], "Taken back beyond the return list": ["-9.00", "-"], "Not taken back from us yet": ["-", "+43.60"]})
        self.assertIn("What the file says of more_taken.", plain(steps))
        self.assertNotIn("261004FAKE0003", steps)
        self.assertIn("Shopee: 1 order", plain(orders))
        self.assertIn("261004FAKE0003 4 Oct 2026", plain(orders))
        self.assertIn("Order total 109.00 Given back on the return list -100.00 Taken back beyond the return list -9.00 Net sale with GST 0.00", plain(one))

    def test_the_list_of_the_total_has_the_orders_that_the_total_has(self):
        """An order of 0.00 is in the export. One that only the return list has is not."""
        fx = Block()
        fx.replace(SHOP, Block.ORDERS[SHOP] + [["261007FAKE0006", "2026-10-07", "Completed", 0, 0, {}], ["261008FAKE0007", "2026-10-08", "", 0, 0, {"returns": -900, "only_on_list": 900}]])
        page = fx.ask(dict(OCT, fn="html", platform=SHOP, sel=opened("x|orders")))[0]
        self.assertIn("261007FAKE0006", page)
        self.assertNotIn("261008FAKE0007", page)

    def test_words_that_differ_say_which_platform_they_are_of(self):
        fx = Block()
        next(s for s in fx.of(LAZ)["steps"] if s["step"] == "returns")["says"] = "Another sentence"
        self.assertIn("Shopee: What the file says of returns. Lazada: Another sentence.", plain(fx.ask(dict(OCT, fn="html", sel=opened("x|group|returns")))[0]))

    def test_what_both_platforms_say_stands_once(self):
        fx = Block()
        for p, more in ((SHOP, ". For 1 order it is S$1.50. More to come"), (LAZ, "")):
            next(s for s in fx.of(p)["steps"] if s["step"] == "returns")["says"] = "Given back. Each once" + more
        page = plain(fx.ask(dict(OCT, fn="html", sel=opened("x|group|returns")))[0])
        self.assertIn("Given back. Each once. Shopee: For 1 order it is S$1.50. More to come.", page)
        self.assertEqual(page.count("Given back. Each once"), 1)
        self.assertIn("Shopee: What the file says of more_taken.", page, "only one platform has this step")

    def test_a_group_with_one_step_is_that_step(self):
        page = self.fx.ask(dict(OCT, fn="html", sel=opened("x|cancelled", "o|x|cancelled|Shopee|261003FAKE0002")))[0]
        self.assertIn("What the file says of cancelled.", plain(page))
        self.assertIn("Order total 60.00 Cancelled orders -60.00 Net sale with GST 0.00", plain(page))

    def test_an_amount_without_a_reason_is_a_line_of_its_own_with_its_order(self):
        page = self.fx.ask(dict(OCT, fn="html", sel=opened("x|not_explained")))[0]
        self.assertEqual(rows_of(page)["No reason found"], ["-0.10", "-"])
        self.assertIn("261006FAKE0005", page)

    def test_a_step_that_this_page_does_not_know_yet_keeps_the_files_words(self):
        fx = Block()
        for o in fx.of(SHOP)["orders"]:
            if "cancelled" in o[5]:
                o[5]["new_step"] = o[5].pop("cancelled")
        next(s for s in fx.of(SHOP)["steps"] if s["step"] == "cancelled")["step"] = "new_step"
        read, page = fx.ask({"fn": "read"}, dict(OCT, fn="html"))
        self.assertEqual(read["detail"], "")
        self.assertEqual(rows_of(page)["What the file says of cancelled"], ["-60.00", "-"])

    def test_the_example_is_there_before_the_table_and_adds_up(self):
        text = plain(self.fx.ask(dict(OCT, fn="html"))[0])
        self.assertLess(text.index("made-up numbers"), text.index("Total of the orders"))
        orders, cancelled, back, paid, net = [number(x) for x in re.findall(r"S\$(\d+\.\d\d)", text[text.index("made-up numbers"):text.index("Total of the orders")])]
        self.assertEqual(orders - cancelled - back + paid, net)

    def test_why_adding_up_a_column_of_the_exports_gives_more(self):
        page = self.fx.ask(dict(OCT, fn="html"))[0]
        self.assertIn("SiteGiant repeats the order total on every item row, so adding up that column gives more.", plain(page))
        rows = rows_of(page, "netReturns")
        self.assertEqual(rows, {"Refund column, added up": ["235.00", "122.20"], "The same return on several rows": ["-113.00", "-56.60"], "Returns not given back": ["-15.00", "-15.00"], "Returns given back in part": ["-7.00", "-7.00"],
                                "Given back, each return once": ["100.00", "43.60"]})
        for i in (0, 1):
            cells = [number(c[i]) for c in rows.values()]
            self.assertEqual(sum(cells[:-1]), cells[-1])

    def test_a_kind_of_return_that_nobody_has_is_left_out(self):
        fx = Block()
        for p in (SHOP, LAZ):
            fx.of(p)["return_list"]["in_part"] = Block.kind(0, 0, 0, 0)
        self.assertNotIn("Returns given back in part", rows_of(fx.ask(dict(OCT, fn="html"))[0], "netReturns"))

    def test_any_order_of_the_month_is_found_also_a_cancelled_one(self):
        found, none = self.fx.ask(*[dict(OCT, fn="html", sel={"query": q}) for q in (" #261003fake", "NOTHING")])
        self.assertIn("261003FAKE0002", found)
        self.assertNotIn("261004FAKE0003", found)
        self.assertIn("No order of Oct 2026 matches.", plain(none))

    def test_a_long_list_starts_short(self):
        fx = Block()
        fx.replace(LAZ, [["9%014d" % i, "2026-10-02", "Completed", 1000 + i, 1000 + i, {}] for i in range(12)])
        page = fx.ask(dict(OCT, fn="html", sel=opened("x|orders")))[0]
        self.assertEqual(len(re.findall(r'data-pay="o\|x\|orders\|Lazada', page)), 10)
        self.assertIn("Show all 12 orders", page)

    def test_one_platform_when_one_is_picked(self):
        page = self.fx.ask(dict(OCT, fn="html", platform=LAZ))[0]
        self.assertEqual({len(x) for x in rows_of(page).values()}, {1})
        self.assertNotIn("FAKE0001", page)

    def test_the_month_says_whether_it_can_still_change(self):
        self.assertIn("Shopee is ", plain(self.fx.ask(dict(OCT, fn="html"))[0]))


class WhatIsNotKnown(unittest.TestCase):
    def test_a_step_that_the_files_do_not_have_is_not_known_with_its_reason_and_never_zero(self):
        page = Block().ask(dict(SEP, fn="html"))[0]
        self.assertEqual(rows_of(page)["Cancelled orders"], ["-60.00", "not known"])
        self.assertIn("Lazada is not known: " + ONLY_EXPORT + ".", plain(page), "without a press")
        self.assertIn("Shopee and Lazada: the total is from SiteGiant's payment report, because no order export was given.", plain(page))

    def test_shopee_can_have_it_too(self):
        fx, why = Block(), "The order export has no cancelled order of this channel"
        fx.replace(SHOP, [o for o in Block.ORDERS[SHOP] if "cancelled" not in o[5]], cancelled=why)
        fx.replace(LAZ, Block.ORDERS[LAZ], cancelled=why)
        page = fx.ask(dict(OCT, fn="html"))[0]
        self.assertEqual(rows_of(page)["Cancelled orders"], ["not known", "not known"])
        self.assertIn("Shopee is not known: " + why + ". Lazada is not known: " + why + ".", plain(page))

    def test_an_amount_that_can_still_grow_shows_with_its_reason(self):
        fx = Block()
        fx.replace(LAZ, [["900000000000001", "2026-10-02", "Completed", 9900, 9400, {"in_part": -500}]], in_part="Of 1 order nobody knows it yet")
        page = fx.ask(dict(OCT, fn="html", platform=LAZ))[0]
        self.assertEqual(rows_of(page)["Returns given back in part"], ["-5.00"])
        self.assertIn("Can be more: Of 1 order nobody knows it yet.", plain(page))

    def test_a_reason_inside_a_group_shows_when_the_group_is_shut(self):
        fx = Block()
        fx.replace(LAZ, Block.ORDERS[LAZ], in_part="Of 1 order nobody knows it yet")
        shut, open_ = fx.ask(dict(OCT, fn="html"), dict(OCT, fn="html", sel=opened("x|group|returns")))
        self.assertIn("Lazada can be more: Of 1 order nobody knows it yet.", plain(shut))
        self.assertEqual(plain(open_).count("Of 1 order nobody knows it yet."), 1)
        self.assertEqual(rows_of(open_)["Returns given back in part"], ["-", "not known"])

    def test_a_group_of_which_nothing_is_known(self):
        fx = Block()
        fx.replace(LAZ, [["900000000000001", "2026-10-02", "Completed", 9900, 9900, {}]], cancelled="No export", cancelled_items="No export")
        self.assertEqual(rows_of(fx.ask(dict(OCT, fn="html"))[0])["Cancelled or lost"], ["-60.00", "not known"])

    def test_a_return_list_that_cannot_be_read(self):
        fx = Block()
        fx.of(SHOP)["return_list"]["not_given_back"] = Block.kind(1, 1, None, None)
        page = fx.ask(dict(OCT, fn="html"))[0]
        rows = rows_of(page, "netReturns")
        self.assertEqual([rows[k][0] for k in rows], ["not known", "not known", "not known", "-7.00", "100.00"])
        self.assertIn("Not known: a refund or a day on the list cannot be read.", plain(page))

    def test_a_month_without_steps_is_named_with_its_reason(self):
        fx, why = Block(), "an older version of the tool read this month last"
        key = fx.net["finance_exports"]
        key["months"] = [m for m in key["months"] if (m["month"], m["platform"]) != ("2026-09", LAZ)]
        key["months_missing"] = [{"month": "2026-09", "platform": LAZ, "why": why}]
        sep, laz, oct_ = fx.ask(dict(SEP, fn="html"), dict(SEP, fn="html", platform=LAZ), dict(OCT, fn="html"))
        self.assertIn(why, json.dumps(fx.ask(dict(SEP, fn="file"))[0][0]["notes"]))
        for page in (sep, laz):
            self.assertIn("The steps of Sep 2026 are not here for Lazada: " + why + ".", plain(page))
        self.assertNotIn("<table", laz)
        self.assertEqual(rows_of(sep)["Total of the orders"], ["433.50"])
        self.assertIn("Not here yet: Sep 2026 Lazada. Reason: " + why + ".", plain(oct_))

        key["months_missing"][0]["source"] = "Lazada's income report"      # a month that SiteGiant will never have is not waited for
        sep, oct_ = fx.ask(dict(SEP, fn="html"), dict(OCT, fn="html"))
        self.assertIn("The steps of Sep 2026 are not here for Lazada: " + why + ".", plain(sep))
        self.assertNotIn("Not here yet", oct_)

    def test_a_month_that_is_not_in_the_file_at_all(self):
        self.assertEqual(plain(Block().ask({"fn": "html", "month": "2025-01"})[0]), "No marketplace net sales for Jan 2025 in this file. Pick another month.")


class OldAndDamaged(unittest.TestCase):
    def test_a_file_without_this_part_looks_as_before(self):
        fx = Block()
        del fx.net["finance_exports"]
        read, line, as_before, picked = fx.ask({"fn": "read"}, {"fn": "line"}, {"fn": "tabs", "pay": True, "own": False, "picked": "exports"}, {"fn": "tabs", "pay": True, "own": False, "picked": "columns"})
        self.assertEqual((read["why"], line), ("absent", ""))
        self.assertEqual(as_before, [["way", "columns", "sales"], "way"])
        self.assertEqual(picked[1], "columns")

    def test_the_tabs_with_it(self):
        both, alone, none = Block().ask({"fn": "tabs", "pay": True, "own": True, "picked": "way"}, {"fn": "tabs", "pay": False, "own": True, "picked": "way"}, {"fn": "tabs", "pay": False, "own": False, "picked": "way"})
        self.assertEqual(both, [["way", "exports", "columns", "sales"], "way"], "it opens on what it opened on before")
        self.assertEqual(alone, [["exports", "sales"], "exports"])
        self.assertEqual(none, [[], "sales"])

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
                read, line = fx.ask({"fn": "read"}, {"fn": "line"})
                self.assertEqual((read["data"], read["why"]), (None, "refused"))
                self.assertIn(says, read["detail"])
                self.assertNotIn("FAKE", read["detail"])
                self.assertIn("HUB-TEST", line)

    def test_a_key_that_is_not_whole_is_refused(self):
        for what, change in (
                ("version", lambda k: k.update(version=2)), ("columns", lambda k: k["order_columns"].reverse()), ("a month nobody names", lambda k: k["months"].pop()), ("a month twice", lambda k: k["months"].append(k["months"][0])),
                ("a missing month without its reason", lambda k: k["months_missing"].append(dict(month=k["months"][-1]["month"], platform=k["months"].pop()["platform"], why=""))), ("no months", lambda k: k.pop("months"))):
            with self.subTest(what):
                fx = Block()
                change(fx.net["finance_exports"])
                self.assertEqual(fx.ask({"fn": "read"})[0]["why"], "refused")


class Words(unittest.TestCase):
    def test_every_column_title_has_its_words_in_the_one_box(self):
        fx = Block()
        page = fx.ask(dict(OCT, fn="html"))[0]
        self.assertEqual(page.count('id="exportGuide"'), 1)
        pairs = [[re.search(r'id="([^"]+)"', t).group(1), plain(x)] for t in re.findall(r'<table[^>]*data-box="exportGuide".*?</thead>', page, re.S) for x in re.findall(r"<th[ >].*?</th>", t)]
        self.assertEqual(len(pairs), 6)
        self.assertNotIn("", fx.ask({"fn": "means", "pairs": pairs})[0])

    def test_the_example_of_the_guide_adds_up_as_the_page_does(self):
        """The four orders of the example through the page's own rules."""
        fx, g = Block(), Block().ask({"fn": "guide"})[0]
        shown = {r[0]: r[1:] for r in g["example"]["rows"]}
        fx.replace(LAZ, [["900000000000001", "2026-10-01", "Completed", 10000, 10500, {"co_fund": 500}], ["900000000000002", "2026-10-02", "Completed", 9640, 9640, {}], ["900000000000003", "2026-10-03", "Cancelled", 6000, 0, {"cancelled": -6000}],
                         ["900000000000004", "2026-10-04", "Returned", 4360, 0, {"returns": -4360}]])
        rows = rows_of(fx.ask(dict(OCT, fn="html", platform=LAZ))[0])
        for title in ("Total of the orders", "Cancelled orders", "Given back on the return list", "Lazada's part of a discount", "Net sales with GST"):
            self.assertEqual(shown[title][1], rows[title][0], title)
        net = number(shown["Net sales with GST"][1])
        self.assertEqual((number(shown["Net sales"][1]), number(shown["GST"][1])), (round(net / 1.09), round(net / 1.09) - net))
        self.assertEqual((shown["Total of the orders"][0], shown["Given back on the return list"][0]), ("343.60", "-87.20"), "the returned order of 43.60 is there twice")


class ExcelAndAskClaude(unittest.TestCase):
    def test_the_file_has_every_figure_of_the_screen(self):
        fx = Block()
        files, size, page = fx.ask(dict(SEP, fn="file"), dict(SEP, fn="xlsx"), dict(SEP, fn="html", sel=opened("x|group|returns", "x|group|discounts")))
        self.assertGreater(size, 1000)
        text = json.dumps(files)
        for table, sheet in (("netExport", files[0]), ("netReturns", files[1])):
            there = {r[0]["v"].replace("of which: ", ""): [None if c is None else c["v"] for c in r[1:3]] for r in sheet["rows"]}
            on_screen = {k: [None if c == "-" else c if c == "not known" else number(c.lstrip("+")) / 100 for c in cells] for k, cells in rows_of(page, table).items()}
            self.assertEqual({k: v for k, v in there.items() if k in on_screen}, on_screen)
        self.assertIn(ONLY_EXPORT, text)
        self.assertIn("261003FAKE0002", text)
        self.assertEqual([f["name"] for f in files], ["Export to net sales", "Return list", "Shopee export orders", "Lazada export orders"])

    def test_ask_claude_gets_the_figures_the_reasons_and_no_order(self):
        chat = Block().ask(dict(SEP, fn="snapshot"))[0]
        shop, laz = chat["platforms"]
        lines = {x["line"]: x for x in laz["lines"]}
        self.assertEqual((lines["Cancelled orders"]["sgd"], ONLY_EXPORT in lines["Cancelled orders"]["reason"]), (None, True))
        self.assertEqual({x["line"]: x.get("sgd") for x in shop["lines"]}["Total of the orders"], 433.5)
        self.assertEqual([x["line"] for x in next(x for x in shop["lines"] if x["line"] == "Returns")["of_which"]], ["Given back on the return list", "Taken back beyond the return list"])
        self.assertEqual(laz["order_export"], "not used: no order export was given")
        self.assertNotRegex(json.dumps(chat), r"FAKE|9000000")

    def test_words_from_a_file_stay_words(self):
        fx, bad = Block(), '<img src=x onerror="x">'
        for s in fx.of(SHOP)["steps"]:
            s["says"] = bad
        fx.of(SHOP)["orders"][0][0] = fx.of(SHOP)["orders"][0][2] = bad
        self.assertNotIn("<img", fx.ask(dict(OCT, fn="html", sel=opened("x|orders", "x|group|returns", "x|group|discounts", "x|cancelled", "o|x|orders|Shopee|" + bad)))[0])


if __name__ == "__main__":
    unittest.main()
