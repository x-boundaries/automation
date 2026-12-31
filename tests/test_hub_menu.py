"""Offline tests for the Hub's menu (dashboards/hub/hub_menu.js, #292 row 134): the six tabs of Sales & margin, the views inside
Summary and Checks, every address the Hub had before, and when Consignment stands in the band. Node runs the real modules; no network.
"""

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT / "dashboards" / "hub"
DRIVER = r"""
const D = process.argv[1], M = require(D + '/hub_menu.js'), C = require(D + '/hub_consignment.js'), S = require(D + '/hub_sources.js'), out = {};
const esc = (t) => String(t).replace(/&/g, '&amp;').replace(/"/g, '&quot;');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s);
  out.tabs = M.TABS.map((t) => [t.id, t.label, t.views]);
  out.open = Object.fromEntries(job.words.map((w) => [w, [M.view(w), M.tab(M.view(w)).id]]));
  out.moved = Object.fromEntries(job.words.concat('net').map((w) => [w, M.moved(w)]));
  out.names = Object.fromEntries(job.views.map((v) => [v, [M.name(v), M.dated(v)]]));
  out.row = M.tabsHtml('orders', null, esc); out.rowIssues = M.tabsHtml('summary', { openOn: 'Lazada' }, esc); out.rowIn = M.tabsHtml('orders', { openOn: 'Lazada' }, esc);
  out.inner = M.viewsHtml('orders', { openOn: 'Lazada' }, esc); out.innerCalm = M.viewsHtml('orders', null, esc); out.none = M.viewsHtml('stores', null, esc);
  out.other = M.otherHtml('items', 'has <every> fee.', (t) => esc(t).replace(/</g, '&lt;'));
  const pages = (c) => M.pages(c).map((p) => p.id);
  out.band = pages(undefined);
  out.consign = job.manifests.map((m) => pages({ list: C.months(m) }).includes('consign'));
  process.stdout.write(JSON.stringify(out));
});
"""
# Every address of Sales & margin before this change, and the view it opens now.
BEFORE = {"summary": "summary", "trend": "summary", "top": "top", "items": "items", "orders": "orders", "stores": "stores", "issues": "issues", "history": "history"}
VIEWS = ["summary", "history", "top", "items", "stores", "compare", "issues", "orders", "books"]
MTD = {"files": [{"name": "consignment_mtd.json.gz"}], "consignment": {"status": "published", "month_to_date": "2026-11", "closed_months": []}}
MANIFESTS = [("a month in it", MTD, True), ("no consignment part at all", {"files": []}, False), ("read, and no month in it", {"files": [], "consignment": {"status": "published", "closed_months": []}}, False),
             ("last night's part failed", {"files": [], "consignment": {"status": "failed", "failure_class": "x", "closed_months": []}}, True),
             ("a final month without its file", {"files": [], "consignment": {"status": "published", "closed_months": ["2026-10"]}}, True),
             ("the record has to be restored", {"files": [], "consignment": {"status": "failed", "failure_class": "consignment_record_failed", "closed_months": []}}, True)]


class Menu(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        job = {"words": list(BEFORE) + ["checks", "compare", "books", "", "zzz", "constructor"], "views": VIEWS, "manifests": [m for _, m, _ in MANIFESTS]}
        p = subprocess.run(["node", "-e", DRIVER, str(HUB)], input=json.dumps(job), capture_output=True, text=True, encoding="utf-8", timeout=60)
        if p.returncode:
            raise AssertionError("node failed: " + p.stderr[-2000:])
        cls.got = json.loads(p.stdout)

    def test_sales_and_margin_has_five_tabs(self):
        self.assertEqual([t[1] for t in self.got["tabs"]], ["Summary", "Top sellers", "Items and brands", "Stores", "Checks"])
        self.assertEqual([v for t in self.got["tabs"] for v, _ in t[2]], VIEWS, "every view stands in one tab only")

    def test_every_address_from_before_opens_what_it_had(self):
        for word, view in BEFORE.items():
            self.assertEqual(self.got["open"][word][0], view, "#sales-" + word)
        self.assertEqual({w: self.got["open"][w][1] for w in ("orders", "issues", "history", "trend")}, {"orders": "checks", "issues": "checks", "history": "summary", "trend": "summary"})

    def test_the_view_that_is_gone_opens_the_marketplace_report(self):
        # #292 row 312: the page Marketplace net sales left the Hub.
        self.assertEqual({w: p for w, p in self.got["moved"].items() if p}, {"net": "report"})
        self.assertNotIn("net", self.got["row"].split('data-sub="'))

    def test_a_tab_opens_its_first_view_and_an_unknown_word_the_summary(self):
        self.assertEqual({w: self.got["open"][w][0] for w in ("checks", "compare", "books", "", "zzz", "constructor")},
                         {"checks": "compare", "compare": "compare", "books": "books", "": "summary", "zzz": "summary", "constructor": "summary"})

    def test_each_view_has_its_own_name_and_only_those_of_a_month_are_dated(self):
        self.assertEqual({v: n for v, (n, _) in self.got["names"].items()}, {"summary": "Summary", "history": "Before August 2026", "top": "Top sellers", "items": "Items and brands", "stores": "Stores",
                                                                            "compare": "Against AutoCount", "issues": "Data issues", "orders": "Order lookup", "books": "Monthly workbooks"})
        self.assertEqual([v for v, (_, d) in self.got["names"].items() if not d], ["history", "stores", "orders"])

    def test_the_tab_of_the_view_on_screen_is_the_current_one(self):
        self.assertEqual(self.got["row"].count("aria-current"), 1)
        self.assertIn('data-sub="checks" aria-current="page"', self.got["row"])
        self.assertIn('data-sub="orders" aria-pressed="true"', self.got["inner"])
        self.assertEqual(self.got["inner"].count('aria-pressed="true"'), 1)
        self.assertEqual(self.got["none"], "", "a tab with one view has no second row")

    def test_the_mark_for_open_checks_stands_on_the_tab_then_on_the_list(self):
        self.assertIn('data-sub="checks">Checks <span class="pill warn">To check</span>', self.got["rowIssues"])
        self.assertNotIn("To check", self.got["rowIn"], "not twice: inside Checks it stands on Data issues")
        self.assertIn('data-sub="issues" aria-pressed="false" data-plat="Lazada">Data issues <span class="pill warn">To check</span>', self.got["inner"])
        self.assertNotIn("To check", self.got["row"] + self.got["innerCalm"])

    def test_the_line_to_another_view_is_plain(self):
        """It only leads there, so it has neither the mark of a warning (data-keep) nor strong words."""
        self.assertEqual(self.got["other"], '<p class="note other"><button type="button" class="linkbtn" data-sub="items">Items and brands</button> has &lt;every> fee.</p>')

    def test_consignment_is_away_only_when_its_list_was_read_and_is_empty(self):
        self.assertIn("consign", self.got["band"], "while it loads, and when it failed")
        for (name, _, shown), got in zip(MANIFESTS, self.got["consign"]):
            self.assertIs(got, shown, name)


if __name__ == "__main__":
    unittest.main()
