"""Offline tests for the Hub's AC1 money history and its feed choice (#246 Hub H5).

The logic lives in dashboards/hub/hub_metrics.js; the private Hub page embeds that file unchanged. Node runs the
real module here. The AC1 money file is the real one-off builder's output (scripts/ac1_sales_history_build.py
--money) over fake workbooks written in a temp folder, so the parser is proven against what the writer really
produces: a gap month, a partial month, an item with no brand and a negative row.

No Google Drive, Claude, AutoCount or network access. A missing Node runtime fails the tests.
"""

import copy
import gzip
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))

import test_ac1_sales_history_build as ac1t  # noqa: E402
from scripts import ac1_sales_history_build as builder  # noqa: E402

MODULE = ROOT / "dashboards" / "hub" / "hub_metrics.js"
WORDS = ROOT / "dashboards" / "hub" / "hub_words.js"
OLD_BOOK = "Old AutoCount, all sales in the report"

DRIVER = r"""
const H = require(process.argv[1]);
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', () => {
  const job = JSON.parse(input);
  const out = job.calls.map((c) => {
    try {
      switch (c.fn) {
        case 'parse': return H.parseAc1Money(c.money);
        case 'history': return H.ac1History(H.parseAc1Money(c.money), c.year);
        case 'feed': return H.feedSource(c.manifest);
        default: return { error: 'unknown call' };
      }
    } catch (e) { return { error: e.code || String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def run_node(calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE)], input=json.dumps({"calls": calls}),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


# Fake AC1 months: Oct 2025 to Oct 2026, Dec 2025 missing (a gap), Jan 2026 partial. Fake codes and amounts only.
# (code, sold, subtotal, cost, group = category, type = brand)
MONTHS = {
    "2025-10": [("FAKE0001", 2, 100.00, 40.1234, "FAKE-CAT-A", "FAKE-BRAND-A"),
                ("FAKE0002", 1, 50.50, 20.0051, "FAKE-CAT-B", "FAKE-BRAND-B")],
    "2025-11": [("FAKE0001", 3, 150.00, 60.0049, "FAKE-CAT-A", "FAKE-BRAND-A"),
                ("FAKE0003", -1, -20.00, -8.0000, "", "")],
    "2026-01": [("FAKE0002", 1, 30.00, 12.0050, "FAKE-CAT-B", "FAKE-BRAND-B")],
    "2026-10": [("FAKE0001", 4, 200.00, 80.4999, "FAKE-CAT-A", "FAKE-BRAND-A"),
                ("FAKE0002", 2, 101.00, 40.0001, "FAKE-CAT-B", "FAKE-BRAND-B")],
}
for _m in ["2026-%02d" % n for n in range(2, 10)]:
    MONTHS[_m] = [("FAKE0001", 1, 10.00 + int(_m[5:]), 4.0025, "FAKE-CAT-A", "FAKE-BRAND-A")]
MONTHS["2025-10"].append(("FAKE0004", 1, 9.99, 3.3333, "FAKE-CAT-B", "FAKE-BRAND-A"))


def build_money():
    """The real builder's data document over the fake workbooks (AC1 to Oct 2026, AC2 from Nov 2026)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ac1 = root / "ac1"
        ac1.mkdir()
        index = root / "stock_item_index.json.gz"
        ac1t.write_index(index, ["FAKE0001", "FAKE0002", "FAKE0003"])
        for month, rows in MONTHS.items():
            ac1t.write_xlsx(ac1 / (month + ".xlsx"), ac1t.money_month(*rows))
        data, _manifest = builder.build_money(ac1, index, last_month="2026-10", partial_months=("2026-01",),
                                              built_at="2026-12-15T00:00:00+08:00")
    # The page reads the gzip bytes the builder writes: decode them the same way.
    return json.loads(gzip.decompress(builder.encode_data(data)).decode("ascii"))


def cents(rows, k):
    return round(sum(r[k] for r in rows) * 100)


class Ac1MoneyCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.money = build_money()

    def call(self, **c):
        out = run_node([c])[0]
        if isinstance(out, dict) and "error" in out:
            self.fail("call %s failed: %s" % (c["fn"], out["error"]))
        return out

    def error(self, **c):
        out = run_node([c])[0]
        self.assertIsInstance(out, dict)
        self.assertIn("error", out, "expected the call to throw")
        return out["error"]

    def mutated(self, fn):
        m = copy.deepcopy(self.money)
        fn(m)
        return m


class ParseTests(Ac1MoneyCase):
    def test_the_builders_file_parses_with_its_gap_and_partial_month(self):
        p = self.call(fn="parse", money=self.money)
        self.assertEqual(p["gaps"], ["2025-12"])
        self.assertEqual(p["partial"], ["2026-01"])
        self.assertEqual(p["firstMonth"], "2025-10")
        self.assertEqual(p["lastMonth"], "2026-10")
        self.assertEqual(p["ac2FromMonth"], "2026-11")
        self.assertNotIn("2025-12", p["months"])
        oct25 = p["months"].index("2025-10")
        self.assertEqual(p["monthSales"][oct25], cents(MONTHS["2025-10"], 2))
        years = {y["year"]: y for y in p["years"]}
        self.assertEqual(sorted(years), ["2025", "2026"])
        rows26 = [r for m, rs in MONTHS.items() if m.startswith("2026") for r in rs]
        self.assertEqual(years["2026"]["sales"], cents(rows26, 2))
        self.assertEqual(years["2026"]["months"], 10)

    def test_the_cost_in_the_file_is_not_read(self):
        """#292 row 265: no cost, profit or margin of the old AutoCount reaches a page, a file or Ask Claude."""
        def other(m):
            m["columns"]["cost"] = [None] * len(m["columns"]["cost"])
            m["month_cost"] = []
            m["fields"] = [f for f in m["fields"] if f != "cost"]
        plain = self.call(fn="parse", money=self.money)
        self.assertEqual(self.call(fn="parse", money=self.mutated(other)), plain)
        for got in (plain, self.call(fn="history", money=self.money)):
            self.assertEqual(re.findall(r'"\w*(?:cost|profit|group|categor)\w*":', json.dumps(got), re.I), [])

    def test_a_newer_major_version_or_another_schema_is_refused(self):
        self.assertEqual(self.error(fn="parse", money=self.mutated(lambda m: m.update(schema_version=2))), "ac1_money_version")
        self.assertEqual(self.error(fn="parse", money=self.mutated(lambda m: m.update(schema="xb.ac1.sales_monthly"))), "ac1_money_schema")

    def test_fields_are_read_by_name(self):
        def swap(m):
            m["fields"] = ["cost", "subtotal", "sold", "month", "item"]
        self.assertEqual(self.call(fn="parse", money=self.mutated(swap))["monthSales"], self.call(fn="parse", money=self.money)["monthSales"])

        def drop(m):
            m["fields"] = ["item", "month", "sold", "cost"]
        self.assertEqual(self.error(fn="parse", money=self.mutated(drop)), "shape")


class TieTests(Ac1MoneyCase):
    """Rows tie to each month's totals, months to each year's: one cent off anywhere throws."""

    def test_one_cent_more_on_a_row_throws(self):
        def bump(m):
            m["columns"]["subtotal"][0] = round(m["columns"]["subtotal"][0] + 0.01, 2)
        self.assertEqual(self.error(fn="parse", money=self.mutated(bump)), "ac1_money_inconsistent")

    def test_one_cent_off_a_month_total_throws(self):
        def bump(m):
            m["month_subtotal"][1] = round(m["month_subtotal"][1] + 0.01, 2)
        self.assertEqual(self.error(fn="parse", money=self.mutated(bump)), "ac1_money_inconsistent")

    def test_one_unit_off_a_month_total_throws(self):
        def bump(m):
            m["month_units"][1] += 1
        self.assertEqual(self.error(fn="parse", money=self.mutated(bump)), "ac1_money_inconsistent")

    def test_one_cent_off_a_year_total_throws(self):
        def bump(m):
            m["year_totals"][0]["subtotal"] = round(m["year_totals"][0]["subtotal"] + 0.01, 2)
        self.assertEqual(self.error(fn="parse", money=self.mutated(bump)), "ac1_money_inconsistent")

    def test_a_missing_or_extra_year_throws(self):
        self.assertEqual(self.error(fn="parse", money=self.mutated(lambda m: m["year_totals"].pop())), "ac1_money_inconsistent")

    def test_more_than_two_decimals_of_sales_throws(self):
        def sub3(m):
            m["columns"]["subtotal"][0] = 100.001
        self.assertEqual(self.error(fn="parse", money=self.mutated(sub3)), "money")

    def test_a_gap_month_that_also_has_figures_throws(self):
        def overlap(m):
            m["gaps"] = ["2025-12", "2026-02"]
        self.assertEqual(self.error(fn="parse", money=self.mutated(overlap)), "ac1_money_inconsistent")

    def test_a_row_pointing_outside_items_throws(self):
        def outside(m):
            m["columns"]["item"][0] = 99
        self.assertEqual(self.error(fn="parse", money=self.mutated(outside)), "shape")


class HistoryTests(Ac1MoneyCase):
    def history(self, year=""):
        return self.call(fn="history", money=self.money, year=year)

    def test_years_show_the_files_own_year_totals(self):
        h = self.history()
        self.assertEqual(h["label"], OLD_BOOK)
        years = {r["key"]: r for r in h["years"]}
        rows25 = MONTHS["2025-10"] + MONTHS["2025-11"]
        self.assertEqual((years["2025"]["sales"], years["2025"]["units"]), (cents(rows25, 2), sum(r[1] for r in rows25)))
        self.assertEqual((years["2025"]["gaps"], years["2026"]["partial"]), (["2025-12"], ["2026-01"]))
        self.assertEqual((h["total"]["sales"], h["total"]["units"]), tuple(sum(y[k] for y in h["years"]) for k in ("sales", "units")))

    def test_it_says_what_it_is_whatever_name_the_file_still_carries(self):
        """#292 rows 135 and 265: all sales, with no shop named and the reason why there is no margin."""
        old = self.mutated(lambda m: m.update(label="AC1 history (channel mix unconfirmed)"))
        for year in ("", "2026"):
            h = self.call(fn="history", money=old, year=year)
            self.assertEqual(h["why"], "Shops and channels cannot be told apart in these figures, so no margin is shown.")
            self.assertIn("Sales without GST, up to Oct 2026. They are never added to the later months, nor compared with them.", h["notes"])
            self.assertEqual(re.findall(r"channel mix|\bMG\b|\bJBM\b|old book|AC1|AC2", json.dumps(h)), [])

    def test_months_show_a_gap_as_a_gap_never_zero(self):
        h = self.history("2025")
        self.assertEqual([r["key"] for r in h["months"]], ["2025-10", "2025-11", "2025-12"])
        gap = h["months"][2]
        self.assertTrue(gap["gap"])
        self.assertEqual((gap["sales"], gap["units"]), (None, None))
        self.assertIn("gap", h["notes"][0].lower())

    def test_the_partial_month_is_marked_and_not_compared(self):
        months = {r["key"]: r for r in self.history()["months"]}
        jan, oct26 = months["2026-01"], months["2026-10"]
        self.assertEqual((jan["partial"], jan["sales"], jan["change"]), (True, 3000, None))
        self.assertEqual(oct26["yearBefore"], cents(MONTHS["2025-10"], 2))
        self.assertAlmostEqual(oct26["change"], (oct26["sales"] - oct26["yearBefore"]) / oct26["yearBefore"])
        self.assertIsNone(months["2025-11"]["yearBefore"])   # no month a year before: no change, never against 0

    def test_a_brand_spelt_two_ways_is_one_row(self):
        """#292 row 143: in other capitals, or cut after 8 characters by the old book."""
        types = self.money["types"]
        def history(*names):  # noqa: E306
            spelt = dict(zip(("FAKE-BRAND-A", "FAKE-BRAND-B"), names))
            money = self.mutated(lambda m: m.update(types=[spelt.get(t, t) for t in types]))
            return {r["label"]: r for r in self.call(fn="history", money=money)["brands"]}
        plain, both = history("Alpha", "Beta"), [r for rows in MONTHS.values() for r in rows if r[5]]
        for names, label in ((("ALPINEWO", "ALPINEWOOL"), "ALPINEWOOL"), (("Alpine W", "Alpine Wool"), "Alpine Wool"), (("Alpine Wool", "ALPINE W"), "Alpine Wool"), (("ALPINE", "Alpine"), "ALPINE")):
            with self.subTest(names):
                rows = history(*names)
                self.assertEqual(set(rows), {label, "No brand in the old AutoCount"}, "the whole name, else the spelling that sold most")
                one, other = rows[label], names[1] if label == names[0] else names[0]
                self.assertEqual(one["sales"], cents(both, 2))
                self.assertAlmostEqual(one["share"], plain["Alpha"]["share"] + plain["Beta"]["share"])
                self.assertEqual(one["also"], [other])
        for names in (("ALPINE", "ALPINEWOOL"), ("ALPINE-W", "ALPINEWOOL"), ("Alpine", "Alpina")):
            with self.subTest(names):
                self.assertEqual(set(history(*names)), {*names, "No brand in the old AutoCount"}, "a shorter name is another brand, unless it was cut")

    def test_a_cut_name_that_fits_two_brands_stays_by_itself(self):
        money = self.mutated(lambda m: None)
        extra = ["ALPINEWO", "ALPINEWOOL", "ALPINEWORKS"]
        kept = [t for t in money["types"]]
        money["types"] = kept + extra
        for item, name in enumerate(extra):
            money["item_type"][item] = len(kept) + item
        rows = self.call(fn="history", money=money)["brands"]
        self.assertTrue(set(extra) <= {r["label"] for r in rows})

    def test_brands_add_up_to_the_years_picked_and_name_blanks(self):
        for year in ("", "2025"):
            h, rows = self.history(year), [r for m, v in MONTHS.items() if m.startswith(year) for r in v]
            sales = [b["sales"] for b in h["brands"]]
            self.assertEqual((sum(sales), sales), (h["total"]["sales"], sorted(sales, reverse=True)))
            self.assertEqual({b["label"]: b["sales"] for b in h["brands"]}["FAKE-BRAND-A"], cents([r for r in rows if r[5] == "FAKE-BRAND-A"], 2))
            self.assertIn("No brand in the old AutoCount", [b["label"] for b in h["brands"]])
            self.assertAlmostEqual(sum(b["share"] for b in h["brands"]), 1)

    def test_an_unknown_year_throws(self):
        self.assertEqual(self.error(fn="history", money=self.money, year="2019"), "selection_unknown")


class TillDayTests(unittest.TestCase):
    """#292 row 137: the pages that count by day or week say which day a till sale counts on."""

    def test_the_day_and_week_views_say_it_and_no_other(self):
        views = ["home", "sales stores", "sales top", "buying speed", "buying seasons", "sales history", "sales targets", "buying stock", "report", "consign"]
        p = subprocess.run(["node", "-e", "const W = require(process.argv[1]); process.stdout.write(JSON.stringify(JSON.parse(process.argv[2]).map((v) => W.byDay(v))));", str(WORDS), json.dumps(views)],
                           capture_output=True, text=True, timeout=60, encoding="utf-8")
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        said = dict(zip(views, json.loads(p.stdout)))
        for v in views[:5]:
            self.assertRegex(said[v], r"till sale counts on the day it was rung up\. Months follow AutoCount", v)
        self.assertEqual([said[v] for v in views[5:]], [""] * 5)


class FeedSourceTests(unittest.TestCase):
    SHA = "ab" * 32

    def test_the_gz_is_read_first_when_the_manifest_lists_it(self):
        out = run_node([{"fn": "feed", "manifest": {"outputs": {"finance": {"sales_margin_feed.json.gz": self.SHA, "sales_margin_feed.json": "cd" * 32}}}}])[0]
        self.assertEqual(out, {"name": "sales_margin_feed.json.gz", "gz": True, "sha256": self.SHA})

    def test_the_plain_json_is_used_when_the_gz_is_not_listed_or_there_is_no_manifest(self):
        for manifest in ({"outputs": {"finance": {"sales_margin_feed.json": "cd" * 32}}}, {"outputs": {}}, None):
            out = run_node([{"fn": "feed", "manifest": manifest}])[0]
            self.assertEqual(out, {"name": "sales_margin_feed.json", "gz": False, "sha256": None}, manifest)

    def test_a_listed_gz_without_a_proper_hash_throws(self):
        out = run_node([{"fn": "feed", "manifest": {"outputs": {"finance": {"sales_margin_feed.json.gz": "not-a-hash"}}}}])[0]
        self.assertEqual(out, {"error": "feed_manifest"})


FAKE_RULES = ROOT / "tests" / "fixtures" / "xb_ask_rules.fake.md"


def rules_blocks(md):
    """The fenced `rules <name>` blocks of a rules document, as XBAsk.parseRulesDoc reads them."""
    return {m.group(1): m.group(2) for m in re.finditer(r"```rules (\w+)\n(.*?)\n```", md, re.S)}


def ac1_rules_problems(blocks):
    """What the Hub's Ask rules must say about the old AutoCount (AC1). Each check names the wrong answer it prevents: AC2-only
    sourcing hides where these figures come from, a year-on-year answer over part years compares unlike periods, and the rest of
    the old book (a shop, a channel, a cost or a margin of it) is shown nowhere (#292 row 265). A till day read as the counter's
    day finds empty days (row 137)."""
    skeleton, hub = blocks.get("skeleton", ""), blocks.get("page_hub", "")
    out = []
    if not re.search(r"\bAC1\b", skeleton):
        out.append("skeleton: name AC1 history as a source as well as AC2")
    if not re.search(r"AC1 years[^\n]*month for month", hub) or not re.search(r"month counts", hub):
        out.append("page_hub: compare AC1 years month for month, or name each year's month counts")
    if not re.search(r"AC1 has no cost, no profit and no margin", hub):
        out.append("page_hub: AC1 has no cost, no profit and no margin here")
    if "Old AutoCount, all sales in the report" not in hub or not re.search(r"[Nn]ever set AC1 beside a shop or a channel", hub):
        out.append("page_hub: name AC1 as all sales in the report, never beside a shop or a channel")
    if not re.search(r"AC1[^\n]*without GST", hub):
        out.append("page_hub: AC1 sales are without GST")
    if re.search(r"(?i)shops only|MG and JBM stores together|two stores in AC2|AC1 margin|channel mix|History \(AC1\)", hub):
        out.append("page_hub: words of the time when AC1 had shops and margins")
    if not re.search(r"till sale counts on the day it was rung up[^\n]*months follow AutoCount", hub):
        out.append("page_hub: a till sale counts on the day it was rung up, months follow AutoCount")
    return out


class AskRulesTests(unittest.TestCase):
    """The AC1 lines the Hub's Ask rules must carry. CI checks the fake fixture (same block format); the
    private rules file is checked too when XB_ASK_RULES_FILE points at it (local runs only)."""

    def test_the_fake_rules_carry_the_ac1_lines(self):
        self.assertEqual(ac1_rules_problems(rules_blocks(FAKE_RULES.read_text(encoding="utf-8"))), [])

    def test_rules_without_the_ac1_lines_are_caught(self):
        old = {"skeleton": "The figures come from AutoCount (AC2) export files.",
               "page_hub": "AC1 holds the shops only: compare it with the two stores. AC1 margin is Subtotal minus Total Cost, before any fees."}
        self.assertEqual(len(ac1_rules_problems(old)), 7)
        fixed = {"skeleton": "AC2 and AC1 history exports.",
                 "page_hub": "AC1 is \"Old AutoCount, all sales in the report\", without GST. Never set AC1 beside a shop or a channel. AC1 has no cost, no profit and no margin here. "
                             "Compare AC1 years month for month, or name each year's month counts.\nA till sale counts on the day it was rung up; months follow AutoCount."}
        self.assertEqual(ac1_rules_problems(fixed), [])
        for wrong in ("AC1 holds the shops only.", "AC1 margin is before any fees."):
            self.assertEqual(len(ac1_rules_problems(dict(fixed, page_hub=fixed["page_hub"] + "\n" + wrong))), 1, wrong)

    def test_the_private_rules_carry_the_ac1_lines(self):
        path = os.environ.get("XB_ASK_RULES_FILE")
        if not path:
            self.skipTest("XB_ASK_RULES_FILE not set: the private rules file is checked on the build PC only (CI has no private files)")
        self.assertEqual(ac1_rules_problems(rules_blocks(Path(path).read_text(encoding="utf-8"))), [])


if __name__ == "__main__":
    unittest.main()
