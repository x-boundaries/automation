"""Offline tests for the Hub's Buying views (dashboards/hub/hub_buying.js, #292 rows 85 and 87).

Node runs the real module over the made-up files of the buying tools tests; the stock state comes from the real writer.
The figures themselves are tested with buying_tools.js. Here: which days are counted, what the page says when the picked
dates start before the data, and that the tables show the tools' own totals. No network. A missing Node fails the tests.
"""

import html
import json
import re
import subprocess
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_sales_margin_desk_buying_tools as l3  # noqa: E402

DRIVER = r"""
const V = require(process.argv[1]), B = require(process.argv[2]), N = require(process.argv[1].replace('hub_buying', 'hub_notes'));
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const ui = { esc, cls: (v) => (v < 0 ? ' neg' : ''), pct: (v, n) => (v * 100).toFixed(n) + '%', tbar: (t, r) => '<h3>' + t + '</h3>' + r, segHtml: () => '<seg>', moreBtn: () => '', moreCls: () => '',
  allBtn: (id) => '<button data-showall="' + id + '">', howBox: (l) => N.box([].concat(l)), notesList: (l) => '<ul>' + (l || []).map((x) => '<li>' + esc(x) + '</li>').join('') + '</ul>',
  flagWords: (l) => l, head: (t, s) => '<h2>' + esc(t) + '</h2><p>' + esc(s) + '</p>', adjustText: () => '', rowName: (r) => r.key };
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), raw = job.raw, model = B.parseItemDays(raw.item_days);
  let state = B.parseStockState(raw.state); if (state.adjustFields) state = B.applyAdjustRule(state, model);
  const d = { btModel: model, btIndex: B.parseItemIndex(raw.index), stockState: state, purchasing: B.parsePurchasing(raw.purchasing), purchasingNote: '', ac1: B.parseAc1(raw.ac1) };
  const view = V.make(ui), base = { period: '', size: '', colour: '', hist: 'size', brand: '', gender: '', category: '', style: '', channels: null, channelLabel: 'All channels', level: 'style', sort: 'speed', showAll: {} };
  process.stdout.write(JSON.stringify(job.calls.map((c) => {
    try {
      const pick = Object.assign({}, base, c.s);
      if (c.fn === 'periods') return { sizes: V.sizePeriods(d), speed: V.speedPeriods(d), held: V.speedDays(d) };
      if (c.fn === 'dates') return V.speedDates(d, c.from, c.to);
      if (c.fn === 'speed') return view.speedHtml(d, pick);
      if (c.fn === 'result') return view.speedResult(d, pick);
      if (c.fn === 'tool') return B.salesClearSpeed(model, d.btIndex, state, d.purchasing, c.opts);
      if (c.fn === 'sizes') return view.sizesHtml(d, pick);
      if (c.fn === 'long') { const v = (r) => r.need, b = V.firstBars(c.rows, v, c.all); return { long: V.isLong(c.rows), shown: b.shown.map((r) => r.key), more: b.more, units: b.units, older: c.rows.filter((r, i) => V.rowCls(c.rows, i)).length }; }
      if (c.fn === 'mixed') return V.mixedNote(pick);
      if (c.fn === 'rows') return view.sizeRows(d, pick, c.by, {}, V.period(V.sizePeriods(d), pick.period));
      return { error: 'unknown call' };
    } catch (e) { return { error: e.code || String(e) }; }
  })));
});
"""


def words(h):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h))).strip()


class BuyingViews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = l3.load_fixture()
        cls.raw["state"] = l3.build_state(cls.raw["item_days"], cls.raw["stock_ledger"])
        cls.held = cls.run_(dict(fn="periods"))[0]["held"]

    @classmethod
    def run_(cls, *calls, raw=None):
        p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards" / "hub" / "hub_buying.js"), str(l3.MODULE)], input=json.dumps({"raw": raw or cls.raw, "calls": calls}),
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        if p.returncode:
            raise AssertionError("node failed: " + p.stderr[-2000:])
        return json.loads(p.stdout)

    def shift(self, iso, days):
        return (date.fromisoformat(iso) + timedelta(days)).isoformat()

    def test_clear_speed_offers_only_days_with_sales_and_stock(self):
        out = self.run_(dict(fn="periods"))[0]
        self.assertEqual((out["speed"][0]["value"], out["speed"][0]["a"], out["speed"][0]["b"]), ("all", self.held["from"], self.held["to"]))
        for p in out["speed"]:
            self.assertNotIn("season", p, "the old book has no stock history")
            self.assertTrue(self.held["from"] <= p["a"] <= p["b"] <= self.held["to"], p)
        self.assertEqual(len({(p["a"], p["b"]) for p in out["speed"]}), len(out["speed"]))
        self.assertTrue([p for p in out["sizes"] if "season" in p], "Sizes and colours still has the old seasons")

    def test_periods_stay_inside_the_data_and_count_their_days(self):
        # Sales from 10 Aug to 18 Nov; the stock file starts on 20 Aug.
        raw = json.loads(json.dumps(self.raw))
        d = raw["item_days"]
        at = {k: (date.fromisoformat(k) - date.fromisoformat(d["data_from"])).days for k in ("2026-08-10", "2026-11-18")}
        day = d["row_fields"].index("day")
        d["rows"] = [[v - at["2026-08-10"] if i == day else v for i, v in enumerate(r)] for r in d["rows"] if at["2026-08-10"] <= r[day] <= at["2026-11-18"]]
        d["data_from"], d["data_to"] = "2026-08-10", "2026-11-18"
        out = self.run_(dict(fn="periods"), raw=raw)[0]
        self.assertEqual(out["held"], {"from": "2026-08-10", "to": "2026-11-18"})
        for name in ("sizes", "speed"):
            got = {p["label"]: (p["a"], p["b"]) for p in out[name] if "season" not in p}
            self.assertEqual((got["Last 30 days"], got["Last 90 days"]), (("2026-10-20", "2026-11-18"), ("2026-08-21", "2026-11-18")), name)
            self.assertEqual((got["Aug 2026"], got["Nov 2026"], got["Oct 2026"]), (("2026-08-10", "2026-08-31"), ("2026-11-01", "2026-11-18"), ("2026-10-01", "2026-10-31")), name)
            self.assertTrue(all("2026-08-10" <= a <= b <= "2026-11-18" for a, b in got.values()), name)
        late = json.loads(json.dumps(raw))
        late["state"]["day0"] = "2026-08-20"
        held = self.run_(dict(fn="periods"), raw=late)[0]
        self.assertEqual(held["held"], {"from": "2026-08-20", "to": "2026-11-18"}, "the first day both files hold")
        self.assertEqual(min(p["a"] for p in held["speed"]), "2026-08-20")
        self.assertEqual(min(p["a"] for p in held["sizes"] if "a" in p), "2026-08-10", "Sizes and colours needs no stock")

    def test_wrong_dates_are_refused(self):
        bad = [("2026-10-31", "2026-10-01"), ("2026-02-31", ""), ("", "2026-13-01"), ("last week", ""), ("2026-10-1", "2026-10-31"), ("2026-10-01T00:00:00", "")]
        got = self.run_(*[dict(fn="dates", **{"from": a, "to": b}) for a, b in bad])
        self.assertEqual(got, [{"error": "period"}] + [{"error": "date"}] * 5)
        same = self.run_(dict(fn="dates", **{"from": self.held["to"], "to": self.held["to"]}))[0]
        self.assertEqual((same["from"], same["held"], same["note"]), (self.held["to"], True, ""))

    def test_names_from_autocount_stay_words(self):
        bad = '<img src=x onerror=1>"&'
        raw = json.loads(json.dumps(self.raw))
        f = {k: i for i, k in enumerate(raw["index"]["item_fields"])}
        for r in raw["index"]["items"]:
            for k in ("brand", "category", "size", "colour", "style_code", "style_name", "description"):
                if r[f[k]]:
                    r[f[k]] = bad + r[f[k]]
        picks = [{}, {"level": "item"}, {"level": "size"}, {"level": "colour"}, {"hist": "colour"}, {"channelLabel": bad}]
        calls = [dict(fn=fn, s=s) for fn in ("speed", "sizes") for s in picks]
        for call, h in zip(calls, self.run_(*calls, raw=raw)):
            self.assertIsInstance(h, str, "%s: %s" % (call, h))
            self.assertNotRegex(h, "(?i)<img", str(call))
            if call["s"].get("level") != "item":       # that level shows item codes only
                self.assertRegex(h, "(?i)&lt;img", str(call))

    def test_dates_that_start_before_the_data_say_so(self):
        early, late, both, inside, none = self.run_(
            dict(fn="dates", **{"from": self.shift(self.held["from"], -31), "to": self.held["to"]}),
            dict(fn="dates", **{"from": self.held["from"], "to": self.shift(self.held["to"], 3)}),
            dict(fn="dates", **{"from": self.shift(self.held["from"], -1), "to": self.shift(self.held["to"], 1)}),
            dict(fn="dates", **{"from": self.held["from"], "to": self.held["to"]}),
            dict(fn="dates", **{"from": "2024-01-01", "to": "2024-02-01"}))
        for r in (early, late, both):
            self.assertEqual((r["from"], r["to"], r["held"]), (self.held["from"], self.held["to"], True))
        self.assertRegex(early["note"], r"^You picked .+\. Sales and stock data start on 1 Aug 2026, so the figures are for 1 Aug 2026 to .+\.$")
        self.assertIn("Sales and stock data end on ", late["note"])
        self.assertIn("Sales and stock data run from ", both["note"])
        self.assertEqual(inside["note"], "")
        self.assertFalse(none["held"])
        self.assertIn("nothing to show for these dates", none["note"])

    def test_the_view_uses_the_picked_dates_and_the_tools_total(self):
        a, b = self.shift(self.held["from"], 5), self.shift(self.held["from"], 25)
        early = "d|%s|%s" % (self.shift(self.held["from"], -40), b)
        h, r, tool, before = self.run_(dict(fn="speed", s={"period": "d|%s|%s" % (a, b)}), dict(fn="result", s={"period": "d|%s|%s" % (a, b)}),
                                       dict(fn="tool", opts={"level": "style", "sort": "speed", "from": a, "to": b}), dict(fn="speed", s={"period": early}))
        self.assertEqual((r["period"]["from"], r["period"]["to"]), (a, b))
        self.assertEqual(r["totals"], tool["totals"])
        self.assertIn("Total (%d rows)" % len(tool["rows"]), words(h))
        self.assertIn(" %s " % format(tool["totals"]["units"], ","), words(h))
        self.assertNotIn("data-dates", h)
        self.assertIn("data-dates", before)
        self.assertIn("Sales and stock data start on 1 Aug 2026", words(before))

    def test_no_day_held_gives_a_plain_line_and_no_table(self):
        h = self.run_(dict(fn="speed", s={"period": "d|2024-01-01|2024-02-01"}))[0]
        self.assertNotIn("<table", h)
        self.assertIn("nothing to show for these dates", words(h))

    def test_own_dates_that_make_no_sense_fall_back_to_all_days(self):
        a, b, c = self.run_(dict(fn="speed", s={"period": "all"}), dict(fn="speed", s={"period": "d|2026-10-01|2026-09-01"}), dict(fn="speed", s={"period": "x"}))
        self.assertEqual(a, b)
        self.assertEqual(a, c)
        self.assertEqual(a, self.run_(dict(fn="speed", s={"period": "d|2026-02-31|2026-10-31"}))[0])

    def test_every_period_of_sizes_draws_and_its_grid_ties(self):
        periods = self.run_(dict(fn="periods"))[0]["sizes"]
        views = self.run_(*[dict(fn="sizes", s={"period": p["value"], "hist": hist}) for p in periods for hist in ("size", "colour")])
        totals = self.run_(*[dict(fn="rows", by="item", s={"period": p["value"]}) for p in periods for _ in (1, 2)])
        grids = 0
        for h, t in zip(views, totals):
            self.assertIsInstance(h, str, h)
            self.assertNotRegex(h, r"undefined|NaN|Infinity")
            self.assertIn("%s units sold" % format(round(t["total"]), ","), words(h))
            grid = re.search(r'<table id="szGrid".*?</table>', h, re.S)
            if grid:
                grids += 1
                self.assertEqual(re.findall(r'<strong>([\d,-]+)</strong>', grid.group(0))[-1], format(round(t["total"]), ","))

        self.assertGreater(grids, 2)

    def test_an_old_season_says_it_has_no_channel(self):
        old = [p for p in self.run_(dict(fn="periods"))[0]["sizes"] if "season" in p][0]
        h = words(self.run_(dict(fn="sizes", s={"period": old["value"], "channels": ["mg_pos"], "channelLabel": "MG store"}))[0])
        self.assertIn("all channels (the old AutoCount did not record the channel)", h)
        self.assertIn("MG store", h, "the new book's seasons still follow the channel")

    def test_a_long_list_of_sizes_starts_short_and_says_what_is_left_out(self):
        rows = [{"key": "S%02d" % i, "need": (i * 7) % 25} for i in range(25)]      # 0 to 24, each once
        cut, whole, few = self.run_(dict(fn="long", rows=rows), dict(fn="long", rows=rows, all=True), dict(fn="long", rows=rows[:20]))
        top = [r["key"] for r in rows if r["need"] >= 15]
        self.assertEqual(cut, {"long": True, "shown": top, "more": 15, "units": sum(range(15)), "older": 5}, "the ten largest, in size order")
        self.assertEqual((whole["shown"], whole["more"]), ([r["key"] for r in rows], 0))
        self.assertEqual((few["long"], len(few["shown"]), few["more"], few["older"]), (False, 20, 0, 0), "one brand's sizes show as before")
        flat = self.run_(dict(fn="long", rows=[dict(r, need=0) for r in rows]))[0]
        self.assertEqual((flat["shown"], flat["units"]), (["S%02d" % i for i in range(10)], 0))

    def test_an_order_for_all_brands_says_that_brands_are_added_together(self):
        both, brand, style = self.run_(dict(fn="mixed"), dict(fn="mixed", s={"brand": "ZZ"}), dict(fn="mixed", s={"style": "ZZ1"}))
        self.assertIn("Pick a brand", both)
        self.assertEqual((brand, style), ("", ""))


if __name__ == "__main__":
    unittest.main()
