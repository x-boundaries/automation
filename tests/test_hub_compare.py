"""Offline tests for Checks, Against AutoCount (dashboards/hub/hub_compare.js, #292 row 134): the Hub's sales beside AutoCount's for one
month, on the made-up files of test_hub_figures. Node runs the real modules in the page's own order; no network.
"""

import json
import re
import subprocess
import unittest

from tests.test_hub_figures import LAZ, ROOT, SHOP, Files

DRIVER = r"""
const D = process.argv[1], hub = (n) => require(D + '/hub/' + n + '.js');
const HM = hub('hub_metrics'), FD = hub('hub_finished'), HN = hub('hub_marketplace'), HF = hub('hub_figures'), HC = hub('hub_compare');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), cut = FD.cut(job.feed, job.days), read = job.net ? HN.items(job.net, HN.parse(job.net)) : { block: null, why: 'missing', detail: '' };
  const books = HM.parseItemDays(cut.days), f = HF.of({ days: cut.days, raw: cut.feed, model: books, feed: null, read, index: null });
  const ui = { esc: (t) => String(t).replace(/&/g, '&amp;'), money: HM.formatCents, cls: (v) => v < 0 ? ' neg' : '', how: (l) => '<how>' + l.join(' | ') + '</how>', title: (t) => '<h3>' + t + '</h3>', more: ['Extra line.'] };
  const out = job.months.map((month) => { const v = HC.view({ month, market: f.raw, raw: cut.feed, model: f.model, books, shared: f.sg, rows: f.rows, checked: job.checked }); return Object.assign(v, { html: HC.html(v, ui) }); });
  const home = job.months.map((month) => { const p = HM.monthPeriod(f.model, month); return HM.totals(f.model, p.from, p.to, ['esales']).sales; });
  process.stdout.write(JSON.stringify({ out, home }));
});
"""


class AgainstAutoCount(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Files()
        for m in cls.fx.feed["months"]:      # AutoCount's own sales of each month, by the day of its documents
            m["platforms"] = {SHOP: {"sales": 1000.10}, LAZ: {"sales": 500.55}}
        cls.got = cls.run_page(cls.fx.net)

    @classmethod
    def run_page(cls, net, months=("2026-08", "2026-10", "2026-11"), checked=True):
        p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps({"days": cls.fx.days, "feed": cls.fx.feed, "net": net, "months": months, "checked": checked}),
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        if p.returncode:
            raise AssertionError("node failed: " + p.stderr[-2500:])
        got = json.loads(p.stdout)
        return dict(zip(months, got["out"])), dict(zip(months, got["home"]))

    def rows(self, month):
        return {r["key"]: r for r in self.got[0][month]["rows"]}

    def test_the_hub_side_is_the_figure_of_every_other_page(self):
        for month, v in self.got[0].items():
            by = self.rows(month)
            self.assertEqual(by[SHOP]["hub"] + by[LAZ]["hub"], self.got[1][month], month)
            self.assertEqual([by[SHOP]["books"], by[LAZ]["books"]], [100010, 50055], month)
            for r in v["rows"]:
                self.assertEqual(r["diff"], r["hub"] - r["books"])
            self.assertEqual(v["total"]["diff"], sum(r["diff"] for r in v["rows"]))

    def test_it_says_where_the_hubs_figure_comes_from(self):
        self.assertEqual([r["from"] for r in self.got[0]["2026-10"]["rows"]], ["SiteGiant", "SiteGiant", "Shopify's own orders"])
        self.assertEqual([r["from"] for r in self.got[0]["2026-08"]["rows"]][:2], ["AutoCount", "AutoCount"])
        self.assertEqual(self.run_page(self.fx.net, checked=False)[0]["2026-10"]["rows"][2]["from"], "AutoCount", "without the check it is AutoCount's")

    def test_the_part_that_autocount_fills_in_is_counted_and_named(self):
        """NEW-ORDER of October: SiteGiant does not have it yet, so the Hub shows AutoCount's 11.00 for it."""
        got = self.october([["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0]])
        shopee = next(r for r in got["rows"] if r["key"] == SHOP)
        self.assertEqual((shopee["orders"], shopee["cents"]), (1, 1100))
        self.assertEqual((got["total"]["orders"], got["total"]["cents"]), (1, 1100))
        self.assertIn("11.00<span class=\"under\" data-xsub=\"Orders\">1 order</span>", got["html"])

    def october(self, products, off_item=0):
        """October with one more order that only AutoCount has. off_item: a voucher of it that is on none of its items."""
        fx, cls = Files(), type(self)
        fx.invoice(SHOP, "LATE-ORDER", "IV-LATE", "2026-10-28", products)
        month = next(m for m in fx.feed["months"] if m["month"] == "2026-10")
        next(o for o in month["orders"] if o["mp_order_id"] == "LATE-ORDER")["documents"][0]["discounts"][0][1] += off_item
        cls.fx, before = fx, cls.fx
        try:
            return self.run_page(fx.net)[0]["2026-10"]
        finally:
            cls.fx = before

    def test_an_order_with_two_lines_counts_once(self):
        got = self.october([["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0], ["CAP-ONE", "Made-up Cap", 1, 30.0, 10.0, -3.0, -4.5, 0]])
        self.assertEqual([(r["orders"], r["cents"]) for r in got["rows"] if r["key"] == SHOP], [(1, 3800)])

    def test_a_voucher_on_no_item_is_in_the_part(self):
        got = self.october([["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0]], off_item=-2.0)
        self.assertEqual([(r["orders"], r["cents"]) for r in got["rows"] if r["key"] == SHOP], [(1, 900)])

    @staticmethod
    def last_column(page):
        """The last cell of every row, its words without the tags."""
        return [re.sub(r"(<[^>]+>)+", "|", row.split('<td class="n')[-1].split(">", 1)[1]).strip("|") for row in re.findall(r"<tr(?: class=\"total\")?><td>.*?</tr>", page)]

    def test_the_total_counts_the_rows_that_are_autocounts_as_a_whole(self):
        """August has only such rows for Shopee and Lazada: one order of Shopee, 54.00, and none of Lazada."""
        got = self.got[0]["2026-08"]
        self.assertEqual([(r["part"], r["orders"], r["cents"]) for r in got["rows"]], [("all", 1, got["rows"][0]["hub"]), ("all", 0, 0), ("none", 0, 0)])
        self.assertEqual((got["total"]["orders"], got["total"]["cents"]), (1, got["rows"][0]["hub"]))
        self.assertGreater(got["total"]["cents"], 0)
        self.assertEqual(self.last_column(got["html"]), ["All of it|1 order", "All of it|0 orders", "None", format(got["total"]["cents"] / 100, ",.2f") + "|1 order"])

    def test_a_total_that_cannot_be_counted_is_empty_and_says_why(self):
        """Without the check against Shopify its row is AutoCount's too, and the Hub does not have its number of orders."""
        for month, v in self.run_page(self.fx.net, checked=False)[0].items():
            self.assertEqual((v["rows"][2]["part"], v["rows"][2]["orders"]), ("all", None), month)
            self.assertEqual((v["total"]["orders"], v["total"]["cents"]), (None, None), month)
            self.assertEqual(self.last_column(v["html"])[-2:], ["All of it", "Not added up: the number of orders of Shopify is not known here"], month)

    def test_without_the_weekly_file_both_sides_are_autocounts(self):
        got = self.run_page(None)[0]["2026-10"]
        self.assertEqual([(r["from"], r["diff"]) for r in got["rows"]][:2], [("AutoCount", 0), ("AutoCount", 0)])

    def test_the_difference_stands_beside_the_hubs_figure(self):
        """On a phone the first two columns are in view."""
        page = self.got[0]["2026-10"]["html"]
        self.assertEqual(re.findall(r'<th class="n">([^<]+)', page), ["On the Hub", "Difference", "In AutoCount", "AutoCount's part of the Hub's figure"])
        r = self.rows("2026-10")[SHOP]
        cells = re.findall(r'<td class="n[^"]*">([^<]+)', page.split("<tr><td>" + SHOP)[1].split("</tr>")[0])
        self.assertEqual(cells[:3], [format(r[k] / 100, ",.2f") for k in ("hub", "diff", "books")])

    def test_the_table_has_a_row_for_each_platform_and_its_total(self):
        page = self.got[0]["2026-10"]["html"]
        self.assertEqual(re.findall(r"<tr[^>]*><td>([^<]+)", page), [SHOP, LAZ, "Shopify", "Total"])
        self.assertIn("Extra line.", page)
        self.assertNotIn("%", page, "a margin or a share has no place here")


if __name__ == "__main__":
    unittest.main()
