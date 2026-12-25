"""Offline tests for the Hub's finished-days rule (dashboards/hub/hub_finished.js, #292 row 128).

Node runs the real modules over made-up data only. The sales files are read at 02:40, so the day they are read holds a
few hours of sales. The proof is a second way to the same figures: the real sales builder builds one set of files at
02:40 with that night's sales in it, and one from the finished days alone. Cut by the rule, the first must equal the
second, figure for figure. No network. A missing Node fails the tests.
"""

import csv
import gzip
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
HUB = ROOT / "dashboards" / "hub"
DRIVER = r"""
const HM = require(process.argv[1] + '/hub_metrics.js'), F = require(process.argv[1] + '/hub_finished.js');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const out = JSON.parse(s).map((j) => {
    try {
      const before = JSON.stringify([j.feed, j.days]), c = F.cut(j.feed, j.days);
      const model = HM.parseItemDays(c.days), feed = HM.parseMarginFeed(c.feed);
      const r = { cut: c, untouched: before === JSON.stringify([j.feed, j.days]), reconciled: HM.reconcile(model, feed) };
      const ym = model.months[model.months.length - 1], sel = { month: ym, channels: ['All'] };
      r.tiles = HM.homeTiles(model, feed, sel); r.summary = HM.homeSummary(model, feed, sel); r.table = HM.channelGroupTable(model, ym);
      if (j.compare) { const m0 = HM.parseItemDays(j.days), f0 = HM.parseMarginFeed(j.feed); r.uncut = HM.homeTiles(m0, f0, sel); }
      return r;
    } catch (e) { return { error: e.code || String(e), detail: String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def run(jobs):
    p = subprocess.run(["node", "-e", DRIVER, str(HUB).replace("\\", "/")], input=json.dumps(jobs), capture_output=True, text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


def built(lines, as_of):
    """The real builder's two files over made-up sales lines."""
    from test_sales_margin_build import BuildRun
    tmp = tempfile.mkdtemp(prefix="hub_finished_")
    try:
        path = Path(tmp) / "lines.csv"
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=lines[0].keys())
            w.writeheader()
            w.writerows(lines)
        b = BuildRun(tmp, lines=(path,), as_of=as_of)
        if b.proc.returncode:
            raise AssertionError(b.proc.stdout + b.proc.stderr)
        return b.feed, json.loads(gzip.decompress((b.out / "finance" / "sales_item_days.json.gz").read_bytes()))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def all_lines():
    from test_sales_margin_build import LINES
    with open(LINES, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def month_lines(month):
    """Fee and voucher lines as {name: {platform: amount}}."""
    return {k: {r["name"]: r["by_platform"] for r in month[k]} for k in ("fee_items", "discount_items")}


def unlike(a, b, at=""):
    """Where two JSON values differ, so a failure names the figure."""
    if isinstance(a, dict) and isinstance(b, dict):
        return [x for k in sorted(set(a) | set(b)) for x in unlike(a.get(k, "none"), b.get(k, "none"), at + "/" + str(k))]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [x for i, (p, q) in enumerate(zip(a, b)) for x in unlike(p, q, "%s/%d" % (at, i))]
    if ("margin" in at or "pct" in at) and isinstance(a, (int, float)) and isinstance(b, (int, float)) and abs(a - b) < 2e-6:
        return []       # a ratio is written to six places; the last one may round the other way
    return [] if a == b else ["%s: %s, not %s" % (at, a, b)]


class SameAsTheFinishedDaysAlone(unittest.TestCase):
    """Read at 02:40 and cut, the files give what a build of the finished days alone gives."""

    # Days with marketplace, Shopify, till and customer sales on the morning the files are read.
    MORNINGS = ("2026-10-03", "2026-10-06", "2026-10-12", "2026-10-25", "2026-10-28", "2026-11-20", "2026-11-23", "2026-11-26", "2026-11-29")

    @classmethod
    def setUpClass(cls):
        lines, cls.pairs, jobs = all_lines(), [], []
        for day in cls.MORNINGS:
            eve = (date.fromisoformat(day) - timedelta(1)).isoformat()
            night = built([r for r in lines if r["doc_date"] <= day], day + "T02:40:00")
            alone = built([r for r in lines if r["doc_date"] <= eve], eve + "T23:59:00")
            cls.pairs.append((day, eve, night, alone))
            jobs.append({"feed": night[0], "days": night[1], "compare": True})
        cls.got = run(jobs)

    def each(self):
        for got in self.got:
            self.assertNotIn("error", got, got)
        return [pair + (got,) for pair, got in zip(self.pairs, self.got)]

    def test_the_two_files_still_agree_and_the_files_read_are_not_changed(self):
        for _, eve, _, _, got in self.each():
            self.assertTrue(got["reconciled"])
            self.assertTrue(got["untouched"])
            self.assertEqual(got["cut"]["days"]["data_to"], eve)
            self.assertEqual(got["tiles"]["period"]["to"], eve)

    def test_the_marketplace_month_equals_the_month_built_without_that_night(self):
        for _, eve, _, (feed, _), got in self.each():
            want, have = feed["months"][-1], got["cut"]["feed"]["months"][-1]
            self.assertEqual(have["month"], want["month"])
            self.assertEqual(unlike(have["platforms"], want["platforms"]), [], eve)
            self.assertEqual(unlike(have["whole"], want["whole"]), [], eve)
            self.assertEqual(unlike(have["items"], want["items"]), [], eve)
            self.assertEqual(unlike(have["brands"], want["brands"]), [], eve)
            self.assertEqual(month_lines(have), month_lines(want), eve)
            self.assertEqual(unlike(have["unallocated"], want["unallocated"]), [], eve)

    def test_every_channel_equals_the_file_built_without_that_night(self):
        for _, eve, _, (_, days), got in self.each():
            f = {k: i for i, k in enumerate(days["row_fields"])}

            def sums(d):
                out = {}
                for r in d["rows"]:
                    k = (r[f["day"]], d["channels"][r[f["channel"]]]["name"], d["items"][r[f["item"]]][0], r[f["customer_group"]])
                    out[k] = [a + b for a, b in zip(out.get(k, [0] * 5), (r[f["units"]], r[f["gross"]], r[f["net_sale"]], r[f["cost"]], r[f["fees"]]))]
                return out
            self.assertEqual(sums(got["cut"]["days"]), sums(days), eve)
            self.assertEqual(got["cut"]["days"]["unallocated"], days["unallocated"], eve)

    def test_the_store_months_equal_too(self):
        for _, eve, _, (feed, _), got in self.each():
            want, have = feed["stores"]["months"][-1], got["cut"]["feed"]["stores"]["months"][-1]
            self.assertEqual({v: (f["sales"], f["units"]) for v, f in have["views"].items()}, {v: (want["views"][v]["sales"], want["views"][v]["units"]) for v in have["views"]}, eve)
            self.assertGreaterEqual(len(have["views"]), 3)

    def test_that_night_is_what_changes_the_figure(self):
        # The proof is worth something only when the night left out holds sales.
        moved = [day for day, _, _, _, got in self.each() if got["uncut"]["totals"]["sales"] != got["tiles"]["totals"]["sales"]]
        self.assertGreaterEqual(len(moved), 7)

    def test_last_nights_orders_can_still_be_looked_up(self):
        for _, _, (feed, _), _, got in self.each():
            self.assertEqual(got["cut"]["feed"]["months"][-1]["orders"] if feed["months"][-1]["month"] == got["cut"]["feed"]["months"][-1]["month"] else None, feed["months"][-1]["orders"])

    def test_the_page_can_say_which_day_is_left_out_and_why(self):
        got = self.got[self.MORNINGS.index("2026-11-20")]["cut"]["left"]
        self.assertEqual((got["to"], got["from"], got["until"], got["readAt"]), ("2026-11-19", "2026-11-20", "2026-11-20", "02:40"))
        self.assertEqual(got["text"], "Sales count finished days only, to 19 Nov 2026. 20 Nov 2026 is left out, because AutoCount was read at 02:40 on 20 Nov 2026, before the day was over.")

    def test_order_lookup_can_say_it_also_holds_the_unfinished_day_and_up_to_when(self):
        got = self.got[self.MORNINGS.index("2026-11-20")]["cut"]["left"]
        self.assertEqual(got.get("lookup"), "Order lookup also holds 20 Nov 2026, up to 02:40, when AutoCount was read. That day was not over, so an order of that day may not be complete.")


class FirstOfTheMonth(unittest.TestCase):
    """Read on the 1st, the new month has no finished day: the Hub still shows the month that just ended, whole."""

    @classmethod
    def setUpClass(cls):
        lines = all_lines()
        market = next(r for r in lines if r["doc_no"] == "IV-2611-0001")
        extra = [dict(r, doc_no="IV-2612-0001", order_id="7101", mp_order_id="FAKE-7101", doc_date="2026-12-01") for r in lines if r["doc_no"] == market["doc_no"]]
        cls.feed, cls.days = built(lines + extra, "2026-12-01T02:40:00")
        cls.got = run([{"feed": cls.feed, "days": cls.days}])[0]

    def test_the_month_without_a_finished_day_is_not_shown(self):
        self.assertEqual(self.feed["months"][-1]["month"], "2026-12")
        self.assertEqual([m["month"] for m in self.got["cut"]["feed"]["months"]], ["2026-10", "2026-11"])
        self.assertEqual((self.got["tiles"]["label"], self.got["tiles"]["compare"]["label"]), ("Nov 2026", "Oct 2026"))
        self.assertNotIn("so far", self.got["summary"]["headline"])

    def test_the_month_that_ended_keeps_every_figure(self):
        for k in ("months",):
            self.assertEqual(self.got["cut"]["feed"][k][-1], self.feed[k][-2])
        self.assertEqual(self.got["cut"]["feed"]["stores"]["months"], [m for m in self.feed["stores"]["months"] if m["month"] < "2026-12"])


class Edges(unittest.TestCase):
    def setUp(self):
        self.fx = json.loads((ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture").read_text(encoding="utf-8"))["main"]

    def test_a_file_read_after_its_last_day_is_left_as_it_is(self):
        days = dict(self.fx["item_days"], as_of_local="2026-11-11T02:40:00")
        got = run([{"feed": self.fx["feed"], "days": days}])[0]
        self.assertIsNone(got["cut"]["left"])
        self.assertEqual((got["cut"]["feed"], got["cut"]["days"]), (self.fx["feed"], days))

    def test_the_files_first_day_is_shown_rather_than_nothing(self):
        days = json.loads(json.dumps(self.fx["item_days"]))
        days.update(as_of_local="2026-10-01T09:00:00", data_to="2026-10-01", rows=[r for r in days["rows"] if r[0] == 0], unallocated=[])
        feed = dict(self.fx["feed"], months=[])
        days["rows"] = [r for r in days["rows"] if days["channels"][r[1]]["name"] != "marketplace"]
        self.assertIsNone(run([{"feed": feed, "days": days}])[0]["cut"]["left"])

    def test_a_feed_that_cannot_be_cut_shows_no_figure(self):
        # The fixture's feed lists no order documents, so the marketplace sales of the last day cannot be told apart.
        days = json.loads(json.dumps(self.fx["item_days"]))
        last = (date.fromisoformat(days["data_to"]) - date.fromisoformat(days["data_from"])).days
        market = next(r for r in days["rows"] if days["channels"][r[1]]["name"] == "marketplace" and r[0] > 31)
        market[0] = last
        self.assertEqual(run([{"feed": self.fx["feed"], "days": days}])[0]["error"], "feed_mismatch")


if __name__ == "__main__":
    unittest.main()
