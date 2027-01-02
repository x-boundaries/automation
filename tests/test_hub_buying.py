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
  const d = { btModel: model, btIndex: B.parseItemIndex(raw.index), stockState: state, purchasing: B.parsePurchasing(raw.purchasing), purchasingNote: '' };
  const view = V.make(ui), base = { period: '', size: '', colour: '', hist: 'size', brand: '', gender: '', category: '', style: '', channels: null, channelLabel: 'All channels', level: 'style', sort: 'speed', showAll: {} };
  Promise.all(job.calls.map((c) => {
    try {
      const pick = Object.assign({}, base, c.s);
      if (c.fn === 'periods') return { sizes: V.sizePeriods(d), speed: V.speedPeriods(d), held: V.speedDays(d) };
      if (c.fn === 'dates') return V.speedDates(d, c.from, c.to);
      if (c.fn === 'speed') return view.speedHtml(d, pick);
      if (c.fn === 'result') return view.speedResult(d, pick);
      if (c.fn === 'tool') return B.salesClearSpeed(model, d.btIndex, state, d.purchasing, c.opts);
      if (c.fn === 'sizes') return view.sizesHtml(d, pick);
      if (c.fn === 'long') { const v = (r) => r.need, b = V.firstBars(c.rows, v, c.all); return { long: V.isLong(c.rows), shown: b.shown.map((r) => r.key), more: b.more, units: b.units, older: c.rows.filter((r, i) => V.rowCls(c.rows, i)).length }; }
      if (c.fn === 'ask') {        // through the real Ask Claude tool, with the words the page adds around it
        const A = require(process.argv[1].replace('hub/hub_buying', 'shared/xb_ask').replace('hub\\hub_buying', 'shared\\xb_ask'));
        const views = ['seasons', 'speed', 'stock', 'forecast'].map((k) => ({ key: k, label: 'Buying > ' + k, source: ['a file'], snapshot: (p, level) => Object.assign({ items: 'All brands', as_of: 'sales to 2026-11-30' }, view.askView(d, pick, k, c.order || {}, c.level || level)) }));
        const tool = A.buildTools(views, {}, [], null)[0];
        return tool.execute({ view: c.view }).then((r) => ({ bytes: new TextEncoder().encode(JSON.stringify(r)).length, max: A.RESULT_MAX_BYTES, r }), (e) => ({ error: e.code || String(e) }));
      }
      if (c.fn === 'order_list') { const r = V.askOrder(c.r, c.level); return { r, bytes: new TextEncoder().encode(JSON.stringify(r)).length }; }
      if (c.fn === 'order_words') return V.orderWords(B.orderSuggestion(model, d.btIndex, state, c.noPo ? null : d.purchasing, c.opts));
      if (c.fn === 'order') return B.orderSuggestion(model, d.btIndex, state, d.purchasing, c.opts);
      if (c.fn === 'order_styles') return V.orderStyles(c.styles);
      if (c.fn === 'rows') return view.sizeRows(d, pick, c.by, {}, V.period(V.sizePeriods(d), pick.period));
      return { error: 'unknown call' };
    } catch (e) { return { error: e.code || String(e) }; }
  })).then((out) => process.stdout.write(JSON.stringify(out)));
});
"""


def words(h):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h))).strip()


NOT_PROVEN = "This figure is worked out in a new way that still has to be checked against the sales of later weeks. Do not order from it yet."
FEW_DAYS = r"^This figure is worked out in a new way that still has to be checked against the sales of later weeks\. Do not order from it yet\. \d+ items? here (was|were) in stock for 1 to 30 days in 26FW\. (It is|They are) [\d,]+ of the [\d,]+ units this order starts from, and that part can still be too high\. Check (it|them) first, in Base by style\.$"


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
            self.assertTrue(self.held["from"] <= p["a"] <= p["b"] <= self.held["to"], p)
        self.assertEqual(len({(p["a"], p["b"]) for p in out["speed"]}), len(out["speed"]))
        for name in ("sizes", "speed"):     # #292 row 265: no season of the old AutoCount, also not from a kept pick
            self.assertFalse([p for p in out[name] if "season" in p or p["value"].startswith("s|")], name)
        kept, first = self.run_(dict(fn="sizes", s={"period": "s|25FW"}), dict(fn="sizes", s={"period": out["sizes"][0]["value"]}))
        self.assertEqual(kept, first, "a link to an old season opens the first period")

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
            got = {p["label"]: (p["a"], p["b"]) for p in out[name]}
            self.assertEqual((got["Last 30 days"], got["Last 90 days"]), (("2026-10-20", "2026-11-18"), ("2026-08-21", "2026-11-18")), name)
            self.assertEqual((got["Aug 2026"], got["Nov 2026"], got["Oct 2026"]), (("2026-08-10", "2026-08-31"), ("2026-11-01", "2026-11-18"), ("2026-10-01", "2026-10-31")), name)
            self.assertTrue(all("2026-08-10" <= a <= b <= "2026-11-18" for a, b in got.values()), name)
        late = json.loads(json.dumps(raw))
        late["state"]["day0"] = "2026-08-20"
        held = self.run_(dict(fn="periods"), raw=late)[0]
        self.assertEqual(held["held"], {"from": "2026-08-20", "to": "2026-11-18"}, "the first day both files hold")
        self.assertEqual(min(p["a"] for p in held["speed"]), "2026-08-20")
        self.assertEqual(min(p["a"] for p in held["sizes"]), "2026-08-10", "Sizes and colours needs no stock")

    def test_a_size_bar_is_as_tall_as_its_share_of_the_biggest(self):
        """#292 row 130: a bar carries its share, not a height in pixels, so the shorter chart on a phone cannot cut it."""
        h = self.run_(dict(fn="sizes", s={}))[0]
        bars = re.findall(r'<em>([-\d,]+)</em><i style="([^"]*)">', h)
        self.assertGreater(len(bars), 1)
        units = [max(0, int(u.replace(",", ""))) for u, _ in bars]
        self.assertGreater(len(set(units)), 1)
        self.assertEqual([s for _, s in bars], ["--h:%.4f" % (u / max(units)) for u in units])
        css = (ROOT / "dashboards" / "hub" / "hub_look.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.sz-c \.plot i \{[^}]*flex: none; height: calc\(\(100% - [\d.]+rem\) \* var\(--h\)\)")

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

    def many(self, n=120):
        """Made-up items in stock from the first day, each with other sales: more rows than the list shows."""
        codes = ["ZZ-%03d" % k for k in range(n)]
        return l3.small_raw(self.raw, [("2026-08-05", c, n + 1) for n, c in enumerate(codes)], [("2026-07-03", c, "ES1", 1000 - 3 * n, "OPEN") for n, c in enumerate(codes)])

    def listed(self, h):
        return [words(r) for r in re.findall(r"<tr>(.*?)</tr>", h.split("<tbody>")[1])], [int(x) for x in re.findall(r"ZZ-(\d+)", h.split("<tbody>")[1])]

    def test_every_order_of_clear_speed_is_of_all_rows_and_not_of_the_hundred_on_screen(self):
        s = {"level": "item"}
        fast, slow, stock, back, name = self.run_(*(dict(fn="speed", s=dict(s, **x)) for x in ({}, {"sort": "slowest"}, {"col": "qtyNow", "dir": -1}, {"col": "qtyNow", "dir": 1}, {"col": "name", "dir": 1})), raw=self.many())
        for h in (fast, slow, stock, back, name):
            self.assertEqual(len(self.listed(h)[1]), 100)
            self.assertIn("The first 100 of 120 rows are listed. The order and the totals cover all of them.", words(h))
        self.assertEqual(self.listed(fast)[1][:3], [119, 118, 117])
        for h in (slow, stock, name):
            self.assertEqual(self.listed(h)[1][:3], [0, 1, 2], "rows that the fastest hundred do not have")
        self.assertEqual(self.listed(back)[1][:2], [119, 118])
        self.assertIn("Slowest first: what is in stock now, then what is gone.", slow)
        self.assertRegex(stock, r'data-key="qtyNow"[^>]*aria-sort="descending"')
        self.assertNotIn("Fastest first.", stock, "a pressed column is the order")

    def test_styles_that_sold_can_show_every_style(self):
        """#292 row 314: it stopped at 100 styles and did not say so."""
        raw = self.many()
        f = raw["index"]["item_fields"]
        raw["index"]["items"] = [[{"code": "ZZ-%03d" % k, "brand": "FAKEBRAND", "style_code": "ZZS%03d" % k, "style_name": "Fake Style %03d" % k, "size": "M", "excluded": False}.get(x, "") for x in f] for k in range(120)]
        few, every = self.run_(*(dict(fn="sizes", s=s) for s in ({}, {"showAll": {"szStyles": True}})), raw=raw)
        listed = [re.findall(r'data-pickstyle="ZZS(\d+)"', h) for h in (few, every)]
        self.assertEqual([len(x) for x in listed], [10, 120])
        self.assertEqual(listed[1][:3], ["119", "118", "117"])
        self.assertEqual([h.count('data-showall="szStyles"') for h in (few, every)], [1, 2], "over the list, and under it when it is long")
        self.assertIn("All 120 styles are listed.", words(every))
        self.assertNotIn("styles are listed", words(few))

    def test_clear_speed_can_show_every_row_and_go_back(self):
        s = {"level": "item"}
        few, every = self.run_(*(dict(fn="speed", s=dict(s, **x)) for x in ({}, {"showAll": {"bSpeed": True}})), raw=self.many())
        short, = self.run_(dict(fn="speed", s=s))
        self.assertEqual([len(self.listed(h)[1]) for h in (few, every)], [100, 120])
        for h in (few, every):
            self.assertEqual(h.count('data-showall="bSpeed"'), 2, "over the list and under it")
        self.assertIn("All 120 rows are listed.", words(every))
        self.assertNotIn("data-showall", short, "a short list has none")

    def test_what_has_no_figure_stays_last_in_both_directions(self):
        raw = self.many()
        raw["item_days"]["items"].append(["NO-STOCK-1", "", "", "", ""])
        raw["item_days"]["rows"].append([4, 0, 120, 7, 0, 0, 0, 0, 0, 0, 0, 0])
        for d in (1, -1):
            r = self.run_(dict(fn="result", s={"level": "item", "col": "speed", "dir": d}), raw=raw)[0]["rows"]
            self.assertEqual((r[-1]["key"], r[-1]["speed"]), ("NO-STOCK-1", None))
            self.assertEqual([x["speed"] for x in r[:-1]], sorted((x["speed"] for x in r[:-1]), reverse=d < 0))

    def test_what_missed_no_sales_has_no_figure_there_and_stays_last(self):
        for d in (1, -1):
            rows = self.run_(dict(fn="result", s={"level": "item", "col": "lostUnits", "dir": d}))[0]["rows"]
            missed = [r["lostUnits"] for r in rows if r["lostDemand"]]
            self.assertTrue(0 < len(missed) < len(rows))
            self.assertEqual([r["lostDemand"] for r in rows], [True] * len(missed) + [False] * (len(rows) - len(missed)))
            self.assertEqual(missed, sorted(missed, reverse=d < 0))

    def test_missed_sales_only_and_nothing_missed_say_so(self):
        some, none = self.run_(dict(fn="speed", s={"level": "item", "sort": "missed"}))[0], self.run_(dict(fn="speed", s={"level": "item", "sort": "missed"}), raw=self.many())[0]
        rows = self.listed(some)[0]
        self.assertTrue(rows and all("Missed sales" in r for r in rows))
        self.assertIn("Nothing sold out fast and is still out.", words(none))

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
            self.assertIn("%s units without free gifts" % format(round(t["total"]), ","), words(h))
            grid = re.search(r'<table id="szGrid".*?</table>', h, re.S)
            if grid:
                grids += 1
                self.assertEqual(re.findall(r'<strong>([\d,-]+)</strong>', grid.group(0))[-1], format(round(t["total"]), ","))

        self.assertGreater(grids, 2)

    def test_seasons_and_the_size_split_start_with_the_hub(self):
        """#292 row 265: the seasons follow the picked channel, and a size split without a whole season says why, open on the page."""
        h = self.run_(dict(fn="sizes", s={"channels": ["mg_pos"], "channelLabel": "MG store"}))[0]
        table = re.search(r'<table id="szSeasons".*?</table>', h, re.S).group(0)
        self.assertEqual(len(re.findall("<tr>", table.split("<tbody>")[1])), 1)
        self.assertRegex(words(table), r"26FW so far, to 30 Nov 2026 ")
        self.assertIn("The Hub's sales by size start on 1 August 2026.", words(h))
        self.assertRegex(h, r'<p class="note" data-keep>No size split yet: it needs a whole season of sales\.')
        self.assertNotRegex(words(h), "(?i)old autocount|AC1|AC2|the shops only")
        whole = self.run_(dict(fn="sizes", s={}), raw=l3.longer(self.raw))[0]
        self.assertIn('<table id="bSplit">', whole)
        self.assertNotIn("No size split", whole)
        self.assertEqual(len(re.findall("<tr>", re.search(r'<table id="szSeasons".*?</table>', whole, re.S).group(0).split("<tbody>")[1])), 4)

    def test_a_long_list_of_sizes_starts_short_and_says_what_is_left_out(self):
        rows = [{"key": "S%02d" % i, "need": (i * 7) % 25} for i in range(25)]      # 0 to 24, each once
        cut, whole, few = self.run_(dict(fn="long", rows=rows), dict(fn="long", rows=rows, all=True), dict(fn="long", rows=rows[:20]))
        top = [r["key"] for r in rows if r["need"] >= 15]
        self.assertEqual(cut, {"long": True, "shown": top, "more": 15, "units": sum(range(15)), "older": 5}, "the ten largest, in size order")
        self.assertEqual((whole["shown"], whole["more"]), ([r["key"] for r in rows], 0))
        self.assertEqual((few["long"], len(few["shown"]), few["more"], few["older"]), (False, 20, 0, 0), "one brand's sizes show as before")
        flat = self.run_(dict(fn="long", rows=[dict(r, need=0) for r in rows]))[0]
        self.assertEqual((flat["shown"], flat["units"]), (["S%02d" % i for i in range(10)], 0))

    def full_size(self):
        """All brands as they are on the real page: 130 sizes, 1,560 styles of 12 brands with long names, sold in every season."""
        raw = json.loads(json.dumps(self.raw))
        f, days, earlier, ledger = raw["index"]["item_fields"], raw["item_days"], raw["earlier_sales"], raw["stock_ledger"]
        col = {k: days["row_fields"].index(k) for k in ("day", "channel", "item", "units")}
        for n in range(1560):
            code, size = "BIG%04d-COL-%03d" % (n, n % 130), "%dCM" % (30 + n % 130)
            it = dict(zip(f, raw["index"]["items"][0]), code=code, description="Made-up item \u2013 " + code, brand="MADE-UP BRAND %02d" % (n % 12), size=size, size_raw=size, size_order=None,
                      category="FAKE CATEGORY %d" % (n % 7), style_code="BIG%04d" % n, style_name="Made-up \u201cstyle\u201d with a rather long name %04d" % n)
            raw["index"]["items"].append([it[k] for k in f])
            days["items"].append([code, it["description"]] + [""] * (len(days["item_fields"]) - 2))
            row = [0] * len(days["row_fields"])
            row[col["day"]], row[col["channel"]], row[col["item"]], row[col["units"]] = n % 100, 0, len(days["items"]) - 1, 1 + n % 9
            days["rows"].append(row)
            earlier += [[code, month + "-15", 3 + n % 11] for month in ("2025-04", "2025-09", "2026-03")]
            ledger["moves"].append(["2026-08-10", code, "ES1", 5 + n % 13, "GR"])
        raw["state"] = l3.build_state(days, ledger)
        return raw

    def whole_seasons(self):
        """The same, with three whole seasons before the running one: an order for 27SS starts from 26SS."""
        return l3.longer(self.full_size())

    def test_ask_claude_can_read_all_four_views_as_they_open(self):
        raw, order = self.whole_seasons(), {"target": "27SS", "growthPct": 0}
        views = ("seasons", "speed", "stock", "forecast")
        got = dict(zip(views, self.run_(*[dict(fn="ask", view=v, order=order, s={}) for v in views], raw=raw)))
        for v, g in got.items():
            self.assertNotIn("error", g, v)
            self.assertLessEqual(g["bytes"], g["max"], v)
        cuts = [(got["stock"]["r"]["stock_and_pos"], "stock", "totals"), (got["forecast"]["r"]["order_suggestion"], "demand", "totals"), (got["forecast"]["r"]["order_suggestion"], "need", "totals")]
        for r, field, totals in cuts:
            left = r["sizes_left_out"]
            self.assertGreaterEqual(left["of"], 130)
            self.assertEqual(len(r["rows"]) + left["rows"], left["of"])
            self.assertGreaterEqual(len(r["rows"]), 8)
            self.assertAlmostEqual(sum(x[field] for x in r["rows"]) + left[field], r[totals][field], delta=0.02, msg="listed and left out add up to the total: " + field)
            self.assertRegex(left["note"], r"^The \d+ largest sizes are listed; the totals cover all \d+\.$")
        styles = got["forecast"]["r"]["order_suggestion"]
        self.assertEqual(len(styles["styles"]) + styles["styles_left_out"]["rows"], styles["styles_left_out"]["of"])
        self.assertAlmostEqual(sum(x["need"] for x in styles["styles"]) + styles["styles_left_out"]["need"], styles["totals"]["need"], delta=0.02, msg="the styles add up to the order")
        self.assertEqual(styles["mix"]["of"], "brands", "Claude reads that the figure is every brand added up")
        self.assertNotIn("too low to order", json.dumps(styles))
        self.assertEqual((styles["base"]["season"], styles["baseNote"]), ("26SS", NOT_PROVEN), "Claude reads the card's words")
        seasons = got["seasons"]["r"]
        for s in seasons["season_history"]["seasons"]:
            self.assertAlmostEqual(sum(x["units"] for x in s["rows"]) + (s["sizes_left_out"] or {"units": 0})["units"], s["total"], delta=0.02)
        self.assertTrue(any(s["sizes_left_out"] for s in seasons["season_history"]["seasons"]))
        self.assertTrue(seasons["size_split"]["sizes_left_out"])

    def test_ask_claude_reads_why_there_is_no_order_figure(self):
        # 27SS picked, all channels. The reading then holds the reason and no number of units to order.
        got = self.run_(dict(fn="ask", view="forecast", order={"target": "27SS", "growthPct": 0}), raw=self.full_size())[0]
        o = got["r"]["order_suggestion"]
        self.assertFalse(o["available"])
        self.assertTrue(o["reason"].startswith("No order figure for 27SS. It would start from the sales of 26SS"), o["reason"])
        self.assertEqual((o["rows"], o["styles"], o["sizes_left_out"], o["styles_left_out"]), ([], [], None, None))
        for k in ("totals", "demand", "mix", "spare", "base"):
            self.assertNotIn(k, o)
        # The page switches Copy as order draft off then, and it looks off.
        css = (ROOT / "dashboards" / "hub" / "hub_look.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\[data-bcopy\]:disabled \{ opacity: \.55; cursor: not-allowed; \}")

    def test_ask_claude_reads_how_much_of_an_order_comes_from_items_with_few_days_in_stock(self):
        o = self.run_(dict(fn="ask", view="forecast", order={"target": "27FW", "growthPct": 0}), raw=self.full_size())[0]["r"]["order_suggestion"]
        self.assertRegex(o["baseNote"], FEW_DAYS)
        self.assertIn(o["baseNote"], o["notes"])
        self.assertTrue(all("fewDays" in s for s in o["styles"]), "so Claude can name the styles")

    def test_notes_excel_files_and_ask_claude_open_on_the_season_with_a_figure(self):
        # #292 row 291: 27SS never gets a base, 27FW starts from 26FW. Without a named season all of them take 27FW.
        words, read = self.run_(dict(fn="order_words", opts={"filter": {"brand": "MADE-UP BRAND 01"}}), dict(fn="ask", view="forecast", order={"growthPct": 0}), raw=self.full_size())
        self.assertRegex(words["lead"], r"^Order [\d,]+ units for 27FW$")
        self.assertRegex(words["notes"][0], FEW_DAYS)
        self.assertEqual((words["sizesFile"]["title"], words["stylesFile"]["title"]), (words["lead"], "Order for 27FW, by style"))
        o = read["r"]["order_suggestion"]
        self.assertEqual((o["target"], o["available"], o["base"]["season"]), ("27FW", True, "26FW"))

    def test_the_excel_files_of_an_order_say_what_the_card_says(self):
        # The page puts these words on the card, and over the rows of its two Excel files (by size, by style).
        one, old = {"brand": "FAKEBRAND"}, {"target": "27SS"}
        every, brand, no_po, newer = self.run_(dict(fn="order_words", opts=old), dict(fn="order_words", opts=dict(old, filter=one)),
                                               dict(fn="order_words", noPo=True, opts=dict(old, filter=one)), dict(fn="order_words", opts={"target": "27FW", "filter": {"brand": "MADE-UP BRAND 01"}}), raw=self.whole_seasons())
        for got in (every, brand, no_po, newer):
            self.assertNotIn("error", got)
        self.assertTrue(every["lead"].startswith("All brands together: "), every)
        self.assertEqual((len(every["notes"]), every["notes"][0]), (2, NOT_PROVEN), "the sum of the brands is still explained, after it")
        self.assertRegex(brand["lead"], r"^Order [\d,]+ units for 27SS$")
        self.assertRegex(no_po["lead"], r"^Target demand [\d,]+ units for 27SS$")
        for got, target, line in ((every, "27SS", NOT_PROVEN), (brand, "27SS", NOT_PROVEN), (no_po, "27SS", NOT_PROVEN), (newer, "27FW", newer["notes"][0])):
            self.assertEqual(got["notes"][0], line)
            self.assertEqual(got["sizesFile"], {"title": got["lead"], "lines": got["notes"]}, "the file by size says what the card says")
            self.assertEqual((got["stylesFile"]["title"], got["stylesFile"]["lines"][0]), ("Order for %s, by style" % target, line))
        self.assertRegex(newer["notes"][0], FEW_DAYS)
        self.assertEqual([len(got["stylesFile"]["lines"]) for got in (every, brand, no_po, newer)], [2, 1, 1, 2], "a few styles are all in the file")

    def test_the_excel_file_by_style_says_what_is_not_in_it(self):
        # Row 145: it holds the 30 styles on the screen, so its order column does not add up to the order by itself.
        opts = {"target": "27SS"}
        said, r, no_po = self.run_(dict(fn="order_words", opts=opts), dict(fn="order", opts=opts), dict(fn="order_words", noPo=True, opts=opts), raw=self.whole_seasons())
        line = said["stylesFile"]["lines"][1]
        m = re.fullmatch(r"This file holds the 30 styles with the most to order\. The other ([\d,]+) styles come to ([\d,]+) units to order\.", line)
        self.assertTrue(m, line)
        more, units = (int(x.replace(",", "")) for x in m.groups())
        listed = self.run_(dict(fn="order_styles", styles=r["styles"]))[0]["shown"]
        self.assertEqual((len(listed), len(listed) + more, sum(x["need"] for x in listed) + units), (30, len(r["styles"]), r["totals"]["need"]))
        self.assertGreater(units, 0)
        self.assertEqual(no_po["stylesFile"]["lines"][1], "This file holds the 30 largest of %s styles." % format(len(r["styles"]), ","), "no order worked out, so no units to name")

    def test_a_long_order_for_ask_claude_lists_what_to_order_first_and_shrinks_until_it_fits(self):
        # 100 sizes and 100 styles: the ones to order are those that sell least, so only the order can bring them first.
        def order(name):
            return {"rows": [{"key": "Z%02d" % i, "label": {"size": "Z%02d" % i}, "pct": 1, "base": i, "demand": i, "stock": 0, "open": 0, "need": 5 if i < 12 else 0} for i in range(100)],
                    "styles": [{"key": "S%02d" % i, "label": {"styleName": name}, "sold": i, "base": i, "items": 1, "fewDays": 0, "need": 6 if i < 10 else 0} for i in range(100)]}
        got = self.run_(*[dict(fn="order_list", r=order("short"), level=n) for n in range(4)], dict(fn="order_list", r=order("a long name " * 60), level=0))
        self.assertEqual([(len(g["r"]["rows"]), len(g["r"]["styles"])) for g in got[:4]], [(60, 60), (60, 30), (40, 15), (15, 5)], "a lower level of detail lists fewer rows")
        fat = got[4]
        self.assertLess(len(fat["r"]["styles"]), 60, "too long at first, so fewer rows")
        self.assertLessEqual(fat["bytes"], 28000)
        for g in got:
            r = g["r"]
            first = {"Z%02d" % i for i in range(12)}
            self.assertTrue(first <= {x["key"] for x in r["rows"]}, "every size to order is listed")
            self.assertEqual(sum(x["need"] for x in r["styles"]), 6 * min(10, len(r["styles"])), "the styles to order come first")
            for part, left, total in (("rows", "sizes_left_out", 60), ("styles", "styles_left_out", 60)):
                self.assertEqual(sum(x["need"] for x in r[part]) + r[left]["need"], total, part)

    def test_the_styles_to_order_come_first_and_the_rest_are_counted(self):
        # Row 126: 50 styles; the ones that sold least need an order. The order is n/a without the purchasing file.
        styles = [{"key": "S%02d" % i, "base": 100 - i, "need": i if i >= 15 else 0} for i in range(50)]
        got, short, na = self.run_(dict(fn="order_styles", styles=styles), dict(fn="order_styles", styles=styles[:20]), dict(fn="order_styles", styles=[dict(s, need=None) for s in styles]))
        self.assertEqual([s["key"] for s in got["shown"]], ["S%02d" % i for i in range(49, 19, -1)], "the most to order first")
        self.assertEqual(sum(s["need"] for s in got["shown"]) + got["units"], sum(s["need"] for s in styles), "listed and not listed add up to the order")
        self.assertEqual((got["more"], got["units"]), (20, 15 + 16 + 17 + 18 + 19))
        self.assertEqual(([s["key"] for s in short["shown"]][:6], short["more"], short["units"]), (["S19", "S18", "S17", "S16", "S15", "S00"], 0, 0), "nothing to order: what sold most")
        self.assertEqual(([s["key"] for s in na["shown"]], na["more"], na["units"]), (["S%02d" % i for i in range(30)], 20, None))

    def test_ask_claude_reads_a_short_list_whole(self):
        order = {"target": "27SS", "growthPct": 0}
        stock, forecast, seasons, low = self.run_(*[dict(fn="ask", view=v, order=order, s={"brand": "FAKEBRAND"}, **k) for v, k in (("stock", {}), ("forecast", {}), ("seasons", {}), ("forecast", {"level": 3}))], raw=l3.longer(self.raw))
        self.assertIsNone(stock["r"]["stock_and_pos"]["sizes_left_out"])
        o = forecast["r"]["order_suggestion"]
        self.assertEqual((o["sizes_left_out"], o["styles_left_out"]), (None, None))
        self.assertEqual([s["sizes_left_out"] for s in seasons["r"]["season_history"]["seasons"]], [None] * len(seasons["r"]["season_history"]["seasons"]))
        self.assertLessEqual(len(low["r"]["order_suggestion"]["styles"]), 5, "a lower level of detail lists fewer styles")

    def test_ask_claude_reads_clear_speed_for_the_picked_dates(self):
        a, b = self.shift(self.held["from"], 5), self.shift(self.held["from"], 25)
        got, want = self.run_(dict(fn="ask", view="speed", s={"period": "d|%s|%s" % (a, b)}), dict(fn="result", s={"period": "d|%s|%s" % (a, b)}))
        self.assertEqual((got["r"]["clear_speed"]["period"], got["r"]["clear_speed"]["totals"]), (want["period"], want["totals"]))


if __name__ == "__main__":
    unittest.main()
