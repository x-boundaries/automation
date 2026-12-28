"""Offline tests for the Hub's AC1 money history and its feed choice (#246 Hub H5).

The logic lives in dashboards/hub/hub_metrics.js; the private Hub page embeds that file unchanged. Node runs the
real module here. The AC1 money file is the real one-off builder's output (scripts/ac1_sales_history_build.py
--money) over fake workbooks written in a temp folder, so the parser is proven against what the writer really
produces: a gap month, a partial month, an item with no brand or category, a negative row and costs with
fractions of a cent. The AC2 side is the Hub fixture's fake item days file (Oct-Nov 2026).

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
from test_hub_metrics import check_how, fc, fp, load_fixture  # noqa: E402
from scripts import ac1_sales_history_build as builder  # noqa: E402

MODULE = ROOT / "dashboards" / "hub" / "hub_metrics.js"
WORDS = ROOT / "dashboards" / "hub" / "hub_words.js"
OLD_BOOK = "The old book: the shops only"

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
        case 'history': return H.ac1History(H.parseAc1Money(c.money), c.opts);
        case 'side': return H.ac1BesideAc2(H.parseAc1Money(c.money), H.parseItemDays(c.itemDays));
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


def cost_cents(rows):
    """Costs are kept to 4 decimals; a figure is their exact sum rounded half-up to the cent once."""
    t = sum(round(r[3] * 10000) for r in rows)
    return (1 if t >= 0 else -1) * ((abs(t) + 50) // 100)


class Ac1MoneyCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.money = build_money()
        cls.item_days = load_fixture()["main"]["item_days"]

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
        self.assertEqual(p["monthCost"][oct25], cost_cents(MONTHS["2025-10"]))
        years = {y["year"]: y for y in p["years"]}
        self.assertEqual(sorted(years), ["2025", "2026"])
        rows26 = [r for m, rs in MONTHS.items() if m.startswith("2026") for r in rs]
        self.assertEqual(years["2026"]["sales"], cents(rows26, 2))
        self.assertEqual(years["2026"]["cost"], cost_cents(rows26))
        self.assertEqual(years["2026"]["months"], 10)

    def test_a_newer_major_version_or_another_schema_is_refused(self):
        self.assertEqual(self.error(fn="parse", money=self.mutated(lambda m: m.update(schema_version=2))), "ac1_money_version")
        self.assertEqual(self.error(fn="parse", money=self.mutated(lambda m: m.update(schema="xb.ac1.sales_monthly"))), "ac1_money_schema")

    def test_fields_are_read_by_name(self):
        def swap(m):
            m["fields"] = ["cost", "subtotal", "sold", "month", "item"]
        self.assertEqual(self.call(fn="parse", money=self.mutated(swap))["monthSales"], self.call(fn="parse", money=self.money)["monthSales"])

        def drop(m):
            m["fields"] = ["item", "month", "sold", "subtotal"]
        self.assertEqual(self.error(fn="parse", money=self.mutated(drop)), "shape")


class TieTests(Ac1MoneyCase):
    """Rows tie to each month's totals, months to each year's: one cent off anywhere throws."""

    def test_one_cent_more_on_a_row_throws(self):
        def bump(m):
            m["columns"]["subtotal"][0] = round(m["columns"]["subtotal"][0] + 0.01, 2)
        self.assertEqual(self.error(fn="parse", money=self.mutated(bump)), "ac1_money_inconsistent")

    def test_one_cent_off_a_month_total_throws(self):
        for key in ("month_subtotal", "month_cost"):
            def bump(m, key=key):
                m[key][1] = round(m[key][1] + 0.01, 2)
            self.assertEqual(self.error(fn="parse", money=self.mutated(bump)), "ac1_money_inconsistent", key)

    def test_one_cent_off_a_year_total_throws(self):
        for key in ("subtotal", "cost"):
            def bump(m, key=key):
                m["year_totals"][0][key] = round(m["year_totals"][0][key] + 0.01, 2)
            self.assertEqual(self.error(fn="parse", money=self.mutated(bump)), "ac1_money_inconsistent", key)

    def test_a_ten_thousandth_of_cost_that_moves_the_rounded_month_throws(self):
        # Jan 2026's one row costs 12.0050, which the builder rounds half-up to a month cost of 12.01. At 12.0049
        # the month would be 12.00: the file's 12.01 no longer ties.
        def bump(m):
            i = m["columns"]["month"].index(m["months"].index("2026-01"))
            m["columns"]["cost"][i] = round(m["columns"]["cost"][i] - 0.0001, 4)
        self.assertEqual(self.error(fn="parse", money=self.mutated(bump)), "ac1_money_inconsistent")

    def test_a_cost_that_is_a_half_cent_rounds_half_up_as_the_builder_does(self):
        p = self.call(fn="parse", money=self.money)
        self.assertEqual(p["monthCost"][p["months"].index("2026-01")], 1201)
        self.assertEqual(p["monthCost"][p["months"].index("2026-10")], 12050)

    def test_a_missing_or_extra_year_throws(self):
        self.assertEqual(self.error(fn="parse", money=self.mutated(lambda m: m["year_totals"].pop())), "ac1_money_inconsistent")

    def test_more_than_four_decimals_of_cost_or_two_of_sales_throws(self):
        def cost5(m):
            m["columns"]["cost"][0] = 40.12341
        def sub3(m):
            m["columns"]["subtotal"][0] = 100.001
        self.assertEqual(self.error(fn="parse", money=self.mutated(cost5)), "money")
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
    def test_years_show_the_files_own_year_totals_with_their_how(self):
        h = self.call(fn="history", money=self.money, opts={"view": "years"})
        self.assertEqual(h["label"], OLD_BOOK)
        years = {r["key"]: r for r in h["rows"]}
        rows25 = MONTHS["2025-10"] + MONTHS["2025-11"]
        self.assertEqual(years["2025"]["sales"], cents(rows25, 2))
        self.assertEqual(years["2025"]["cost"], cost_cents(rows25))
        self.assertEqual(years["2025"]["gaps"], ["2025-12"])
        self.assertEqual(years["2026"]["partial"], ["2026-01"])
        for r in h["rows"] + [h["total"]]:
            check_how(self, r["how"], r["key"])
            self.assertIn(fc(r["sales"] - r["cost"]), r["how"])
            self.assertIn(fp(r["margin"]), r["how"])
        self.assertIn(" + ".join(fc(r["sales"]) for r in h["rows"]) + " = " + fc(h["total"]["sales"]), h["total"]["how"])

    def test_every_view_says_the_shops_only_and_without_gst(self):
        """#292 row 135: the page's own words, whatever name the file on Drive still carries."""
        old = self.mutated(lambda m: m.update(label="AC1 history (channel mix unconfirmed)"))
        for view in ("years", "months", "brands", "categories"):
            h = self.call(fn="history", money=old, opts={"view": view})
            said = " ".join([h["label"], *h["notes"]])
            self.assertEqual(h["label"], OLD_BOOK, view)
            self.assertIn("The MG and JBM stores together, up to Oct 2026. Sales without GST.", said, view)
            self.assertNotIn("channel mix", json.dumps(h), view)

    def test_months_show_a_gap_as_a_gap_never_zero(self):
        h = self.call(fn="history", money=self.money, opts={"view": "months", "year": "2025"})
        self.assertEqual([r["key"] for r in h["rows"]], ["2025-10", "2025-11", "2025-12"])
        gap = h["rows"][2]
        self.assertTrue(gap["gap"])
        for k in ("sales", "cost", "margin", "units"):
            self.assertIsNone(gap[k], k)
        self.assertNotIn("how", gap)
        self.assertIn("gap", h["notes"][0].lower())

    def test_the_partial_month_is_marked_and_not_compared(self):
        h = self.call(fn="history", money=self.money, opts={"view": "months", "year": "2026"})
        jan = [r for r in h["rows"] if r["key"] == "2026-01"][0]
        self.assertTrue(jan["partial"])
        self.assertEqual(jan["sales"], 3000)
        self.assertIsNone(jan["change"])
        oct26 = [r for r in h["rows"] if r["key"] == "2026-10"][0]
        self.assertEqual(oct26["yearBefore"], cents(MONTHS["2025-10"], 2))
        self.assertAlmostEqual(oct26["change"], (oct26["sales"] - oct26["yearBefore"]) / oct26["yearBefore"])
        check_how(self, oct26["how"], "2026-10")
        nov25 = [r for r in self.call(fn="history", money=self.money, opts={"view": "months", "year": "2025"})["rows"] if r["key"] == "2025-11"][0]
        self.assertIsNone(nov25["yearBefore"])   # no AC1 month a year before: no change, never against 0

    def test_a_brand_spelt_two_ways_is_one_row(self):
        """#292 row 143: in other capitals, or cut after 8 characters by the old book."""
        types = self.money["types"]
        def history(*names):  # noqa: E306
            spelt = dict(zip(("FAKE-BRAND-A", "FAKE-BRAND-B"), names))
            money = self.mutated(lambda m: m.update(types=[spelt.get(t, t) for t in types]))
            return {r["label"]: r for r in self.call(fn="history", money=money, opts={"view": "brands"})["rows"]}
        plain, both = history("Alpha", "Beta"), [r for rows in MONTHS.values() for r in rows if r[5]]
        for names, label in ((("ALPINEWO", "ALPINEWOOL"), "ALPINEWOOL"), (("Alpine W", "Alpine Wool"), "Alpine Wool"), (("Alpine Wool", "ALPINE W"), "Alpine Wool"), (("ALPINE", "Alpine"), "ALPINE")):
            with self.subTest(names):
                rows = history(*names)
                self.assertEqual(set(rows), {label, "No brand in AC1"}, "the whole name, else the spelling that sold most")
                one, other = rows[label], names[1] if label == names[0] else names[0]
                self.assertEqual((one["sales"], one["cost"], one["units"]), (cents(both, 2), cost_cents(both), sum(r[1] for r in both)))
                self.assertAlmostEqual(one["share"], plain["Alpha"]["share"] + plain["Beta"]["share"])
                self.assertIn("Also spelt %s in AC1." % other, one["how"])
        for names in (("ALPINE", "ALPINEWOOL"), ("ALPINE-W", "ALPINEWOOL"), ("Alpine", "Alpina")):
            with self.subTest(names):
                self.assertEqual(set(history(*names)), {*names, "No brand in AC1"}, "a shorter name is another brand, unless it was cut")

    def test_a_cut_name_that_fits_two_brands_stays_by_itself(self):
        money = self.mutated(lambda m: None)
        extra = ["ALPINEWO", "ALPINEWOOL", "ALPINEWORKS"]
        kept = [t for t in money["types"]]
        money["types"] = kept + extra
        for item, name in enumerate(extra):
            money["item_type"][item] = len(kept) + item
        rows = self.call(fn="history", money=money, opts={"view": "brands"})["rows"]
        self.assertTrue(set(extra) <= {r["label"] for r in rows})

    def test_brands_and_categories_add_up_to_the_period_and_name_blanks(self):
        for view, blank in (("brands", "No brand in AC1"), ("categories", "No category in AC1")):
            h = self.call(fn="history", money=self.money, opts={"view": view, "year": "2025"})
            self.assertEqual(sum(r["sales"] for r in h["rows"]), h["total"]["sales"], view)
            self.assertEqual(h["total"]["sales"], cents(MONTHS["2025-10"] + MONTHS["2025-11"], 2))
            self.assertIn(blank, [r["label"] for r in h["rows"]], view)
            sales = [r["sales"] for r in h["rows"]]
            self.assertEqual(sales, sorted(sales, reverse=True))
            for r in h["rows"] + [h["total"]]:
                check_how(self, r["how"], view + " " + r["key"])
        brands = {r["label"]: r for r in self.call(fn="history", money=self.money, opts={"view": "brands", "year": "2025"})["rows"]}
        a = [r for r in MONTHS["2025-10"] + MONTHS["2025-11"] if r[5] == "FAKE-BRAND-A"]
        self.assertEqual(brands["FAKE-BRAND-A"]["sales"], cents(a, 2))
        self.assertEqual(brands["FAKE-BRAND-A"]["cost"], cost_cents(a))
        self.assertEqual(brands["FAKE-BRAND-A"]["units"], sum(r[1] for r in a))

    def test_an_unknown_view_or_year_throws(self):
        self.assertEqual(self.error(fn="history", money=self.money, opts={"view": "days"}), "selection_unknown")
        self.assertEqual(self.error(fn="history", money=self.money, opts={"view": "months", "year": "2019"}), "selection_unknown")


class BesideAc2Tests(Ac1MoneyCase):
    def test_ac1_and_ac2_are_side_by_side_and_never_added(self):
        s = self.call(fn="side", money=self.money, itemDays=self.item_days)
        months = {r["month"]: r for r in s["months"]}
        # Oct 2026: AC1's last month. The AC2 file has Oct sales too, but the month comes from AC1 only.
        self.assertEqual(months["2026-10"]["ac1"]["sales"], cents(MONTHS["2026-10"], 2))
        self.assertIsNone(months["2026-10"]["ac2"])
        self.assertIsNone(months["2026-11"]["ac1"])
        self.assertIsNotNone(months["2026-11"]["ac2"])
        self.assertTrue(months["2025-12"]["ac1Gap"])
        self.assertIsNone(months["2025-12"]["ac1"])
        years = {y["year"]: y for y in s["years"]}
        self.assertEqual(years["2026"]["ac1"]["sales"], sum(months[m]["ac1"]["sales"] for m in months if m.startswith("2026") and months[m]["ac1"]))
        self.assertEqual(years["2026"]["ac2"]["sales"], months["2026-11"]["ac2"]["sales"])
        flat = json.dumps(s)
        for word in ('"total"', '"combined"', '"both"'):
            self.assertNotIn(word, flat)
        self.assertIn("never added", s["note"])

    def with_jbm_from(self, *days):
        """The made-up day file, where the JBM till has a receipt on each of these days of the file and no other."""
        d = copy.deepcopy(self.item_days)
        jbm = [c["name"] for c in d["channels"]].index("jbm_pos")
        like = [r for r in d["rows"] if r[1] == jbm][0]
        d["rows"] = sorted([r for r in d["rows"] if r[1] != jbm] + [[day] + like[1:] for day in days], key=lambda r: r[0])
        return d

    def test_the_old_book_stands_beside_the_two_stores_only(self):
        """#292 row 135: it holds the shops only, so beside all channels it looked as if sales had jumped."""
        days = self.with_jbm_from(37)
        names, start = [c["name"] for c in days["channels"]], 31   # 1 Nov 2026, the new book's first month here
        nov = {n: [r for r in days["rows"] if r[0] >= start and names[r[1]] == n] for n in names}
        self.assertTrue(all(nov[n] for n in names), "every channel sells in the month, so a wrong pick shows")
        stores = nov["mg_pos"] + nov["jbm_pos"]
        s = self.call(fn="side", money=self.money, itemDays=days)
        got = {r["month"]: r for r in s["months"]}["2026-11"]["ac2"]
        self.assertEqual((got["sales"], got["cost"], got["units"]), tuple(sum(r[days["row_fields"].index(k)] for r in stores) for k in ("net_sale", "cost", "units")))
        self.assertEqual({y["year"]: y for y in s["years"]}["2026"]["ac2"]["sales"], got["sales"])
        self.assertIn("never beside all channels", s["note"])

    def test_it_says_from_which_day_jbm_has_receipts(self):
        for days, said in (((37, 39), "JBM store has receipts in the new book since 7 Nov 2026."), ((), "JBM store has no receipts in the new book yet."), ((31,), None), ((20, 39), None)):
            note = self.call(fn="side", money=self.money, itemDays=self.with_jbm_from(*days))["note"]
            if said:
                self.assertIn(said, note)
            else:
                self.assertNotIn("receipts", note, "it had receipts from the first day compared")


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
    """What the Hub's Ask rules must say about AC1 money history (PR 493 G2 L1 and L2). Each check names the
    wrong answer it prevents: AC2-only sourcing hides AC1 figures' source, a year-on-year answer over part years
    compares unlike periods, and an AC1 margin read as after fees is set against the wrong AC2 margin. The shops beside
    all channels read as growth (#292 row 135), and a till day read as the counter's day finds empty days (row 137)."""
    skeleton, hub = blocks.get("skeleton", ""), blocks.get("page_hub", "")
    out = []
    if not re.search(r"\bAC1\b", skeleton):
        out.append("skeleton: name AC1 history as a source as well as AC2")
    if not re.search(r"AC1 years[^\n]*month for month", hub) or not re.search(r"month counts", hub):
        out.append("page_hub: compare AC1 years month for month, or name each year's month counts")
    if not re.search(r"AC1 margin[^\n.]*before any fees", hub):
        out.append("page_hub: AC1 margin is before any fees")
    if not re.search(r"AC1[^\n]*shops only", hub) or not re.search(r"AC1[^\n]*never with all channels", hub):
        out.append("page_hub: AC1 holds the shops only: compare it with the two stores, never with all channels")
    if not re.search(r"AC1[^\n]*without GST", hub) or "does not say whether" in hub or "channel mix" in hub:
        out.append("page_hub: AC1 sales are without GST")
    if not re.search(r"till sale counts on the day it was rung up[^\n]*months follow AutoCount", hub):
        out.append("page_hub: a till sale counts on the day it was rung up, months follow AutoCount")
    return out


class AskRulesTests(unittest.TestCase):
    """The AC1 lines the Hub's Ask rules must carry. CI checks the fake fixture (same block format); the
    private rules file is checked too when XB_ASK_RULES_FILE points at it (local runs only)."""

    def test_the_fake_rules_carry_the_ac1_lines(self):
        self.assertEqual(ac1_rules_problems(rules_blocks(FAKE_RULES.read_text(encoding="utf-8"))), [])

    def test_rules_without_the_ac1_lines_are_caught(self):
        # The v7 shape: AC2-only skeleton, part-year AC1 years not flagged, no fee basis for AC1 margin.
        old = {"skeleton": "The figures come from AutoCount (AC2) export files.",
               "page_hub": "AC1 history has sales, cost and margin. Jan 2025 is partial: never compare it with another month."}
        self.assertEqual(len(ac1_rules_problems(old)), 6)
        fixed = {"skeleton": "AC2 and AC1 history exports.",
                 "page_hub": "AC1 holds the shops only: compare it with the two stores, never with all channels. AC1 sales are without GST. AC1 margin is Subtotal minus Total Cost, before any fees. "
                             "Compare AC1 years month for month, or name each year's month counts.\nA till sale counts on the day it was rung up; months follow AutoCount."}
        self.assertEqual(ac1_rules_problems(fixed), [])
        for wrong in ("The export does not say whether Subtotal includes GST.", 'Label "AC1 history (channel mix unconfirmed)".'):
            self.assertEqual(len(ac1_rules_problems(dict(fixed, page_hub=fixed["page_hub"] + "\n" + wrong))), 1, wrong)

    def test_the_private_rules_carry_the_ac1_lines(self):
        path = os.environ.get("XB_ASK_RULES_FILE")
        if not path:
            self.skipTest("XB_ASK_RULES_FILE not set: the private rules file is checked on the build PC only (CI has no private files)")
        self.assertEqual(ac1_rules_problems(rules_blocks(Path(path).read_text(encoding="utf-8"))), [])


if __name__ == "__main__":
    unittest.main()
