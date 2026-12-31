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
        self.fx = Files()
        self.fx.invoice(SHOP, "LATE-ORDER", "IV-LATE", "2026-10-28", [["SOCK-S", "Made-up Socks", 1, 12.0, 4.0, -1.0, -2.5, 0]])
        type(self).fx, before = self.fx, type(self).fx
        try:
            got = self.run_page(self.fx.net)[0]["2026-10"]
        finally:
            type(self).fx = before
        shopee = next(r for r in got["rows"] if r["key"] == SHOP)
        self.assertEqual((shopee["orders"], shopee["cents"]), (1, 1100))
        self.assertEqual((got["total"]["orders"], got["total"]["cents"]), (1, 1100))
        self.assertIn("11.00<span class=\"under\" data-xsub=\"Orders\">1 order</span>", got["html"])
        self.assertEqual([(r["orders"], r["cents"]) for r in self.got[0]["2026-08"]["rows"]][:2], [(None, None)] * 2, "a month that is AutoCount's as a whole has no part of it")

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
