"""Offline tests for Summary, Before August 2026 (dashboards/hub/hub_old_sales.js, #292 row 265): the sales of the old AutoCount, with no shop
and no margin. Node runs the real modules over the made-up file of test_hub_ac1_money, made by the real builder; no network.
"""

import json
import re
import subprocess
import unittest

from tests.test_hub_ac1_money import MONTHS, ROOT, build_money, cents

DRIVER = r"""
const D = process.argv[1], HM = require(D + '/hub/hub_metrics.js'), XC = require(D + '/shared/xb_charts.js'), OS = require(D + '/hub/hub_old_sales.js');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), out = job.views.map((o) => OS.html(o.none ? null : HM.parseAc1Money(job.money), o, { HM, XC: Object.assign({}, XC, { view: () => o.view || 'chart', away: () => '', viewSwitch: () => '' }), esc: (t) => String(t).replace(/[&<>"]/g, (c) => '&#' + c.charCodeAt(0) + ';'),
    money: (c) => 'S$' + HM.formatCents(c), arrow: (c) => c.toFixed(4), how: (n) => '<how>' + n.join(' | ') + '</how>', allBtn: (id, n, what) => '<all>' + n + ' ' + what + '</all>', shortCls: () => ' rows-short' }));
  process.stdout.write(JSON.stringify(out));
});
"""


def draw(money, *views):
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps({"money": money, "views": views}), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2500:])
    return json.loads(p.stdout)


def table(html, key):
    body = re.search(r'<table data-tkey="%s".*?</table>' % key, html, re.S).group(0)
    return [[re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)] for row in re.findall(r"<tr.*?</tr>", body, re.S)]


def s(c):
    return format(c / 100, ",.2f")


class BeforeAugust(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.money = build_money()
        cls.all, cls.y25, cls.asTable, cls.none = draw(cls.money, {}, {"year": "2025"}, {"view": "table"}, {"none": True, "note": "Not loaded <yet>."})

    def test_it_has_the_name_and_the_line_the_owner_asked_for_and_no_shop_and_no_margin(self):
        for html in (self.all, self.y25, self.asTable):
            text = re.sub(r"<[^>]+>", " ", html)
            self.assertIn("<h2>Before August 2026</h2>", html)
            self.assertIn("Old AutoCount, all sales in the report, S$ without GST", text)
            self.assertIn('<p class="note" data-keep>Shops and channels cannot be told apart in these figures, so no margin is shown.</p>', html)
            left = html.replace("so no margin is shown", "")
            self.assertEqual(re.findall(r"(?i)\b(?:MG|JBM|cost|costs|profit|margin|categor\w+|AC1|AC2|old book|store|stores|shopify|shopee|lazada|wholesale)\b", re.sub(r'data-(?:tkey|sub)="[^"]*"', "", left)), [])

    def test_months_have_sales_and_units_and_a_gap_is_never_zero(self):
        got = table(self.all, "old-sales")
        self.assertEqual(got[0], ["Month", "Sales", "Units", "Same month a year before", "Change"])
        by = {r[0]: r[1:] for r in got[1:]}
        o25, o26 = cents(MONTHS["2025-10"], 2), cents(MONTHS["2026-10"], 2)
        self.assertEqual(by["Oct 2026"], [s(o26), "6", s(o25), "%.4f" % ((o26 - o25) / o25)])
        self.assertEqual(by["Dec 2025 Gap"], ["No figure", "n/a", "n/a", "n/a"])
        self.assertEqual(by["Jan 2026 Partial"], ["30.00", "1", "n/a", "n/a"])
        self.assertEqual(got[1][0], "Oct 2026", "the newest first")
        rows = [r for v in MONTHS.values() for r in v]
        self.assertEqual(by["All months"][:2], [s(cents(rows, 2)), str(sum(r[1] for r in rows))])

    def test_the_chart_holds_what_the_table_holds(self):
        tips = {k: re.findall(r"<(?:b|span)>(.*?)</(?:b|span)>", v) for k, v in re.findall(r'data-xbc-key="old-sales\|([\d-]+)".*?<span class="xbc-said" hidden>(.*?</(?:b|span)>)</span>', self.all, re.S)}
        by = {r[0].split(" Partial")[0].split(" Gap")[0]: r[1:] for r in table(self.all, "old-sales")[1:-1]}
        self.assertEqual(len(tips), len(by))
        self.assertEqual(tips["2026-10"], ["S$" + by["Oct 2026"][0], "Oct 2026", "6 units", "S$" + by["Oct 2026"][2] + " in the same month a year before"])
        self.assertEqual(tips["2026-01"], ["S$30.00", "Jan 2026, only partly in the old reports", "1 unit"])
        self.assertEqual(tips["2025-12"], ["No figure", "Dec 2025", "The old AutoCount has no report for this month.", "This is not zero."])
        self.assertNotIn("xbc-cols", self.asTable)
        self.assertEqual(table(self.asTable, "old-sales"), table(self.all, "old-sales"))

    def test_years_have_sales_and_units_and_brands_have_sales_only(self):
        years, brands = table(self.all, "old-years"), table(self.all, "old-brands")
        self.assertEqual(years[0], ["Year", "Sales", "Units"])
        self.assertEqual([r[0] for r in years[1:]], ["2026 (Jan-Oct) Partial", "2025 (Oct-Nov) Partial", "All months"])
        self.assertEqual(brands[0], ["Brand", "Sales", "Share"])
        for html, only in ((self.all, ""), (self.y25, "2025")):
            rows = [r for m, v in MONTHS.items() if m.startswith(only) for r in v]
            got = {r[0]: r[1] for r in table(html, "old-brands")[1:]}
            self.assertEqual(got, {"FAKE-BRAND-A": s(cents([r for r in rows if r[5] == "FAKE-BRAND-A"], 2)), "FAKE-BRAND-B": s(cents([r for r in rows if r[5] == "FAKE-BRAND-B"], 2)),
                                   "No brand in the old AutoCount": s(-2000), "All of 2025" if only else "All months": s(cents(rows, 2))})

    def test_a_year_picks_its_own_months_everywhere(self):
        self.assertEqual([r[0] for r in table(self.y25, "old-sales")[1:]], ["Dec 2025 Gap", "Nov 2025", "Oct 2025", "All of 2025"])
        self.assertEqual([r[0] for r in table(self.y25, "old-years")[1:]], ["2025 (Oct-Nov) Partial", "All of 2025"])
        self.assertIn('<option value="2025" selected>', self.y25)

    def test_every_file_says_what_the_figures_are(self):
        for key in ("old-sales", "old-years", "old-brands"):
            head = re.search(r'<table data-tkey="%s"([^>]*)>' % key, self.all).group(1)
            self.assertIn('data-xline="Old AutoCount, all sales in the report, S$ without GST.\nShops and channels cannot be told apart in these figures, so no margin is shown.', head)

    def test_a_long_list_of_brands_shows_ten_and_keeps_the_rest_a_press_away(self):
        money = json.loads(json.dumps(self.money))
        n = len(money["types"])
        money["types"] += ["Made-up %02d" % i for i in range(12)]
        extra = [len(money["items"]) + i for i in range(12)]
        money["items"] += ["MADEUP%02d" % i for i in range(12)]
        money["item_group"] += [None] * 12
        money["item_type"] += [n + i for i in range(12)]
        oct26 = money["months"].index("2026-10")
        for i in extra:
            for col, v in (("item", i), ("month", oct26), ("sold", 1), ("subtotal", 5), ("cost", 0)):
                money["columns"][col].append(v)
        money["month_subtotal"][oct26] += 60
        money["month_units"][oct26] += 12
        money["year_totals"][-1]["subtotal"] = round(money["year_totals"][-1]["subtotal"] + 60, 2)
        money["year_totals"][-1]["sold"] += 12
        html = draw(money, {})[0]
        self.assertEqual((html.count('class="older"'), len(table(html, "old-brands")) - 2), (5, 15))
        self.assertIn("<all>15 brands</all>", html)

    def test_units_are_written_as_on_every_page(self):
        money = build_money()
        at = money["months"].index("2026-10")
        first = next(i for i, m in enumerate(money["columns"]["month"]) if m == at)
        money["columns"]["sold"][first] += 12000
        money["month_units"][at] += 12000
        money["year_totals"][-1]["sold"] += 12000
        html = draw(money, {})[0]
        self.assertEqual(table(html, "old-sales")[1][2], "12,006")
        self.assertIn("<span>12,006 units</span>", html)

    def test_without_the_file_it_says_why_and_shows_no_figure(self):
        self.assertIn("Not loaded &#60;yet&#62;.", self.none)
        self.assertNotIn("<table", self.none)


class InNoOtherPlace(unittest.TestCase):
    """INT-AUT292-072: the figures from before August 2026 stand in their own view only, without a shop, a cost or a margin. A module that
    starts to read them turns this red, and so does a cost that comes back into what the Hub keeps of the file."""
    KNOWN = {"hub_metrics.js", "hub_old_sales.js", "hub_load.js", "hub_sources.js"}     # reads it, draws it, waits for it, says where it comes from

    def test_no_other_part_of_the_hub_knows_the_old_file(self):
        found = {f.name for d in ("hub", "shared", "sales_margin_desk") for f in (ROOT / "dashboards" / d).glob("*.js") if "ac1" in f.read_text(encoding="utf-8").lower()}
        self.assertEqual(found, self.KNOWN)

    def test_what_the_hub_keeps_of_the_file_has_no_cost_and_no_shop(self):
        got = subprocess.run(["node", "-e", "let s='';process.stdin.on('data',c=>{s+=c}).on('end',()=>{const H=require(process.argv[1]),b=H.parseAc1Money(JSON.parse(s));process.stdout.write(JSON.stringify([b,H.ac1History(b,'')]))})",
                              str(ROOT / "dashboards/hub/hub_metrics.js")], input=json.dumps(build_money()), capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(got.returncode, 0, got.stderr[-800:])

        def keys(x):
            return set().union(*map(keys, x.values()), x) if isinstance(x, dict) else set().union(*map(keys, x)) if isinstance(x, list) else set()
        for k in keys(json.loads(got.stdout)):
            self.assertNotRegex(k, "(?i)cost|profit|margin|channel|shop|store|location|categor")


if __name__ == "__main__":
    unittest.main()
