"""Offline tests for the XB Performance Hub metrics module (#246 lane H1).

The logic lives in dashboards/hub/hub_metrics.js; the private Hub page embeds that file unchanged. Node runs
the real module here over fake data only:

- tests/fixtures/hub_metrics.fake.fixture: a hand-made Oct-Nov 2026 item days file and margin feed that tie
  to the cent (Oct laid out like the monthly Esales email), a Jan-Mar 2027 set for pace maths, fake
  supplied budget / target / marketing figures, and a fake stock item index. Expected figures are hand
  sums written as literals.
- the real sales builder's output over tests/fixtures/sales_margin_lines.fake.fixture, so the module's
  checks are proven against what the writer really produces;
- the real L3 buying tools over their own fake fixture, for the lost-demand alert.

Every metric carries a "How this is worked out" text (owner, 9 Dec 2026). HowTextTests evaluates every
worked sum in every text the module returns and checks it against the figure it explains.

No Google Drive, Claude, AutoCount or network access. A missing Node runtime fails the tests.
"""

import copy
import gzip
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The real builder run (test_sales_margin_build.BuildRun) and the L3 fixture helpers live beside this file.
sys.path.insert(0, str(ROOT / "tests"))
MODULE = ROOT / "dashboards" / "hub" / "hub_metrics.js"
TOP_SELLERS = ROOT / "dashboards" / "sales_margin_desk" / "top_sellers.js"
FIXTURE = ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture"

# Node driver: reads {calls: [...]} on stdin and answers one result per call ({error: code} on a throw).
DRIVER = r"""
const H = require(process.argv[1]);
const T = require(process.argv[2]);
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', () => {
  const job = JSON.parse(input);
  const out = job.calls.map((c) => {
    try {
      const model = c.itemDays ? H.parseItemDays(c.itemDays) : null;
      const feed = c.feed ? H.parseMarginFeed(c.feed) : null;
      switch (c.fn) {
        case 'parse': return { groups: model ? model.groups : null, months: model ? model.months : null, feedMonths: feed ? feed.months.map((m) => m.month) : null };
        case 'reconcile': return H.reconcile(model, feed);
        case 'tiles': return H.homeTiles(model, feed, c.sel);
        case 'groups': return H.channelGroupTable(model, c.month);
        case 'stores': return H.storeCompare(model, c.views, c.month);
        case 'budget': return H.budgetPace(model, c.supplied, c.sel);
        case 'target': return H.targetPace(feed, c.supplied, c.sel);
        case 'report': return H.monthlyReport(feed, c.month, Object.assign({}, c.opts || {}, { model: model }));
        case 'stock': return H.topSellerStock(model, T.parseStockIndex(c.index, null), c.sel, c.opts);
        case 'plan': return H.orderPlan(c.rows);
        case 'alerts': {
          const input = { feed: feed, month: c.month, marketplaceSold: c.marketplaceSold, targetPace: c.targetPace, speed: c.speed, files: c.files, now: c.now };
          if (c.index) input.stock = H.topSellerStock(model, T.parseStockIndex(c.index, null), c.stockSel);
          if (c.stock) input.stock = c.stock;
          if (c.settled) { const m = feed.months.find((x) => x.month === c.month); feed.platforms.forEach((p) => { m.status[p].state = 'final'; }); m.issues.noFee = []; m.issues.unallocated = []; m.held = []; }
          return H.homeAlerts(input);
        }
        case 'summary': return { summary: H.homeSummary(model, feed, c.sel, c.opts), tiles: H.homeTiles(model, feed, c.sel) };
        case 'attention': return H.homeAttention(c.alerts);
        case 'names': return c.rows.map(H.rowName);
        case 'limits': return H.DEFAULTS;
        case 'selection': return H.selection(c.picked, c.options);
        case 'options': return H.filterOptions(c.values);
        case 'format': return { money: c.cents.map(H.formatCents), pct: c.ratios.map((r) => H.formatPct(r)) };
        default: return { error: 'unknown call' };
      }
    } catch (e) { return { error: e.code || String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def run_node(calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE), str(TOP_SELLERS)], input=json.dumps({"calls": calls}),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


# ---- "How this is worked out" texts: "<rule> Here: <words> <sum> = <result>; ...".
RESULT = re.compile(r"^(-?[\d,]+(?:\.\d+)?)(%| points| weeks)?")
EXPR_OK = re.compile(r"^[\d.\s+\-*/()]+$")


def how_parts(text):
    """[(words, expression, result text, unit)] for every worked sum in a how text."""
    if " Here: " not in text:
        return []
    out = []
    for seg in text.split(" Here: ", 1)[1].rstrip(".").split("; "):
        if " = " not in seg:
            continue
        left, right = seg.rsplit(" = ", 1)
        # The sum is the tail of the text made only of figures and + - x / ( ): a label before it may hold digits
        # of its own (an item code such as "ZZA001: net sales 600.00 + 410.00").
        m = re.search(r"(?:^|\s)([\d(][\d.,\s+\-*/()x%]*)$", left)
        words, expr = left[:m.start(1)].strip(), m.group(1)
        r = RESULT.match(right)
        out.append((words, expr, r.group(1), (r.group(2) or "").strip()))
    return out


def evaluate(expr):
    clean = expr.replace(",", "").replace(" x ", " * ").replace("%", "")
    if not EXPR_OK.match(clean):
        raise AssertionError("not a plain sum: " + expr)
    return eval(clean, {"__builtins__": {}})  # noqa: S307 - digits and + - * / ( ) only, checked above


def check_how(case, text, where):
    """Every worked sum in the text evaluates to the result it states."""
    case.assertTrue(text and text.strip(), "empty how text at " + where)
    for words, expr, result, unit in how_parts(text):
        value = evaluate(expr)
        stated = float(result.replace(",", ""))
        if unit == "%":
            value *= 100
        # Rounded parts (2-place percentages, cents of a pro rata figure) may move the last place.
        tol = 0.011 if ("/" in expr or "%" in expr or " x " in expr) else 0.0051
        case.assertLessEqual(abs(value - stated), tol, "%s: %s %s = %s%s (evaluates to %s)" % (where, words, expr, result, unit, value))


def results(text):
    return [r + (("" if u in ("", "weeks", "points") else u)) for _, _, r, u in how_parts(text)]


def final_results(text):
    """The value each worked sum ends on: its stated result, or the figure after ", so 0" / ", rounded N"."""
    out = []
    if " Here: " not in text:
        return out
    for seg in text.split(" Here: ", 1)[1].rstrip(".").split("; "):
        if " = " not in seg:
            continue
        right = seg.rsplit(" = ", 1)[1]
        m = RESULT.match(right)
        value = m.group(1) + ("%" if m.group(2) == "%" else "")
        if ", so 0" in right:
            value = "0"
        rounded = re.search(r", rounded (-?[\d,]+)", right)
        if rounded:
            value = rounded.group(1)
        out.append(value)
    return out


# Python twins of the module's formatters, so the figures are formatted without the module under test.
def fc(c):
    a = abs(round(c))
    return ("-" if c < 0 and a else "") + "{:,}.{:02d}".format(a // 100, a % 100)


def fp(r):
    return "%.2f%%" % (r * 100)


def fu(n):
    return str(int(n)) if float(n).is_integer() else "%.2f" % n


TILE_KEYS = ("net_sales", "margin_before_fees", "fees", "margin_after_fees")


def figures_of(o, path):
    """The figures a metric shows, formatted, in the order its how text works them out. None = checked elsewhere."""
    if "kind" in o:  # alerts: only the target alert has sums, and it is the target pace's own text (AlertTests)
        return None if o["kind"] == "target" else []
    if o.get("state") in ("none", "not_started", "missing_actuals"):
        return []
    if "expectedToDate" in o:
        return [fc(o["expectedToDate"]), fc(o["actualToDate"]), fc(o["gap"])] + ([fc(o["neededPerMonth"])] if o["neededPerMonth"] is not None else [])
    if "leftAtStart" in o:
        return [fu(o["leftAtStart"]), fu(o["order"])] if "key" in o else [fu(o["order"])]
    if "coverWeeks" in o:
        return ["%.2f" % o["coverWeeks"]] if o["stockNow"] is not None and o["stockNow"] > 0 else []
    if "netSale" in o:
        return [fc(o["netSale"]), fc(o["profitAfterFees"])] + ([fp(o["marginAfterFees"])] if o["marginAfterFees"] is not None else [])
    if "spend" in o:
        return [fc(c) for c in o["profitAfterMarketing"]] + [fp(r) for r in o["marginAfterMarketing"] if r is not None]
    if "values" in o:
        return ([fc(v) for v in o["values"]] if o["name"] == "Total expenses (net)" else []) + [fc(o["total"])]
    if "share" in o:
        change = [fp(o["change"])] if o["change"] is not None else []
        if o["key"] == "all":
            return [fc(o["totals"]["sales"])] + change
        return ([fp(o["share"])] if o["share"] is not None else []) + change
    if "ratio" in o:
        return [fp(r) for r in o["ratio"] if r is not None]
    if isinstance(o.get("cents"), list):
        return [fc(o["cents"][-1])] if o["key"] in ("sales", "expenses") else [fc(c) for c in o["cents"]]
    if o.get("key") == "orders":
        return [fc(o["averageCents"])] if o["count"] is not None and o["averageCents"] is not None else []
    if o.get("key") in TILE_KEYS:
        out = [fc(o["cents"])]
        if o.get("pctOfSales") is not None:
            out.append(fp(o["pctOfSales"]))
        if o.get("prior") is not None:
            # Fees are costs: the text works out the change in the size of the cost (#451 review LATER 1).
            out.append(fc(-o["prior"]["deltaCents"] if o["key"] == "fees" else o["prior"]["deltaCents"]))
        if o.get("change") is not None:
            out.append(fp(o["change"]))
        if o.get("pointsChange") is not None:
            out.append("%.2f" % o["pointsChange"])
        return out
    raise AssertionError("no figure map for the how text at " + path)


def how_objects(obj, path="$"):
    if isinstance(obj, dict):
        if "how" in obj:
            yield path, obj
        for k, v in obj.items():
            if k != "how":
                yield from how_objects(v, path + "." + k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from how_objects(v, "%s[%d]" % (path, i))


def check_ties(case, out, where):
    """Every how text's sums evaluate, and the values they end on are the metric's own figures."""
    n = 0
    for path, o in how_objects(out, where):
        check_how(case, o["how"], path)
        want = figures_of(o, path)
        if want is not None:
            case.assertEqual(final_results(o["how"]), want, path + ": " + o["how"])
            n += len(want)
    return n


def money_text(cents):
    """Money as the Home summary writes it: "S$1,234.56", "-S$10.00"."""
    return ("-" if cents < 0 else "") + "S$" + fc(abs(cents))


def pct1(r):
    """A ratio as the Home summary writes it: one decimal, "45.5%"."""
    return "%.1f%%" % (r * 100)


SUMMARY_FIGURE = re.compile(r"-?S\$[\d,]+\.\d{2}|\d+\.\d%")


def summary_figures(summary):
    return SUMMARY_FIGURE.findall(summary["headline"] + " " + summary["line"])


def check_summary_ties(case, summary, view, target=None, where=""):
    """Every figure the Home headline and line quote is one of the tiles' own figures (or the target pace gap),
    and the headline's % is the net sales tile's change. Returns the number of figures checked."""
    tiles = {t["key"]: t for t in view["tiles"]}
    ns, mb = tiles["net_sales"], tiles["margin_before_fees"]
    allowed = {money_text(ns["cents"])}
    if ns["prior"] is not None:
        allowed |= {money_text(ns["prior"]["nowCents"]), money_text(ns["prior"]["thenCents"])}
    if ns["change"] is not None:
        allowed.add(pct1(abs(ns["change"])))
    if mb["pctOfSales"] is not None:
        allowed.add(pct1(mb["pctOfSales"]))
    if target and target.get("state") in ("ahead", "behind"):
        allowed.add(money_text(abs(target["gap"])))
    found = summary_figures(summary)
    for f in found:
        case.assertIn(f, allowed, "%s: %r is not a tile figure (%s)" % (where, f, summary))
    if summary["tone"] in ("ahead", "behind"):
        case.assertIn(" " + pct1(abs(ns["change"])) + " ", summary["headline"], where)
        case.assertEqual(summary["tone"], "ahead" if ns["change"] > 0 else "behind", where)
    if summary["tone"] in ("ahead", "behind", "level"):
        case.assertTrue(summary["line"].startswith(money_text(ns["prior"]["nowCents"]) + " net sales "), where)
        case.assertIn("against " + money_text(ns["prior"]["thenCents"]) + " ", summary["line"], where)
    if summary["tone"] == "level":
        case.assertLessEqual(abs(ns["change"]), 0.01, where)
    return len(found)


class HubCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = load_fixture()
        cls.main = cls.fx["main"]
        cls.pace = cls.fx["pace"]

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

    def main_call(self, fn, **kw):
        return self.call(fn=fn, itemDays=self.main["item_days"], feed=self.main["feed"], **kw)

    def pace_call(self, fn, **kw):
        return self.call(fn=fn, itemDays=self.pace["item_days"], feed=self.pace["feed"], **kw)

    def speed_result(self, level="style"):
        """The buying tool's own rows, never a hand-made shape. Home ranks styles, so that is the default."""
        import test_sales_margin_desk_buying_tools as l3
        raw = l3.load_fixture()
        raw["state"] = l3.build_state(raw["item_days"], raw["stock_ledger"])
        out = l3.run_node(raw, [{"fn": "speed", "opts": {"channels": ["marketplace"], "level": level}}])[0]
        self.assertNotIn("error", out)
        return out


PLAN_ROWS = [
    {"key": "S", "forecast": 20, "stockNow": 3, "openPoBeforeSeason": 12, "salesBeforeSeason": 10},
    {"key": "M", "forecast": 30.4, "stockNow": 10, "openPoBeforeSeason": 0, "salesBeforeSeason": 4},
    {"key": "L", "forecast": 10, "stockNow": 2, "openPoBeforeSeason": 0, "salesBeforeSeason": 9},
    {"key": "XL", "forecast": 5, "stockNow": 20, "openPoBeforeSeason": 5, "salesBeforeSeason": 10},
]


class FilterTests(HubCase):
    def test_all_is_first_and_no_filter(self):
        self.assertEqual(self.call(fn="options", values=["esales", "jbm", "esales", "All", ""]), ["All", "esales", "jbm"])
        opts = ["esales", "shopify", "mg", "jbm"]
        self.assertEqual(self.call(fn="selection", picked=["All"], options=opts), {"all": True, "values": opts})
        self.assertEqual(self.call(fn="selection", picked=[], options=opts), {"all": True, "values": opts})
        # "All" ticked with others is still no filter.
        self.assertEqual(self.call(fn="selection", picked=["jbm", "All"], options=opts)["all"], True)

    def test_picks_come_back_in_option_order_and_unknown_throws(self):
        opts = ["esales", "shopify", "mg", "jbm"]
        self.assertEqual(self.call(fn="selection", picked=["jbm", "esales"], options=opts), {"all": False, "values": ["esales", "jbm"]})
        self.assertEqual(self.error(fn="selection", picked=["zz_unknown"], options=opts), "selection_unknown")
        self.assertEqual(self.error(fn="selection", picked="esales", options=opts), "selection")


class ChannelGroupTests(HubCase):
    def test_groups_follow_the_files_customer_groups(self):
        out = self.main_call("parse")
        self.assertEqual([g["key"] for g in out["groups"]], ["esales", "shopify", "mg", "jbm", "wholesale", "key_account", "other"])
        self.assertEqual(out["months"], ["2026-10", "2026-11"])
        # Without customer groups the rest channel is one row, never silently dropped.
        out = self.call(fn="parse", itemDays=self.pace["item_days"])
        self.assertEqual([g["key"] for g in out["groups"]], ["esales", "shopify", "mg", "jbm", "rest"])

    def test_october_rows_add_up_to_the_all_channels_row(self):
        t = self.main_call("groups", month="2026-10")
        sales = {r["key"]: r["totals"]["sales"] for r in t["rows"]}
        # Hand sums (cents): marketplace 60000+50000+41000-1000 voucher on no item; Shopify 20000 + MG 10000;
        # JBM 12000; wholesale 50000-500 trade discount on no item; key account 25000.
        self.assertEqual(sales, {"esales": 150000, "shopify": 20000, "mg": 10000, "jbm": 12000, "wholesale": 49500, "key_account": 25000, "other": 0})
        self.assertEqual(t["total"]["totals"]["sales"], 266500)
        self.assertEqual(t["total"]["totals"]["sales"], sum(sales.values()))
        self.assertEqual(t["total"]["totals"]["cost"], sum(r["totals"]["cost"] for r in t["rows"]))
        self.assertEqual(t["total"]["totals"]["fees"], -24000)
        self.assertAlmostEqual(sum(r["share"] for r in t["rows"]), 1.0)
        self.assertIsNone(t["compare"])  # September is before the file starts
        self.assertEqual(t["total"]["how"], "All channels = the sum of the rows above. Here: net sales 1,500.00 + 200.00 + 100.00 + 120.00 + 495.00 + 250.00 + 0.00 = 2,665.00.")

    def test_november_to_date_compares_with_the_same_days_on_item_lines(self):
        t = self.main_call("groups", month="2026-11")
        rows = {r["key"]: r for r in t["rows"]}
        self.assertEqual(t["compare"], {"from": "2026-10-01", "to": "2026-10-10", "basis": "item_lines"})
        self.assertAlmostEqual(rows["esales"]["change"], (60000 - 110000) / 110000)
        # Shopify and the MG store are channels of their own (#292 row 86); together 250.00 against 300.00.
        self.assertEqual((rows["shopify"]["now"] + rows["mg"]["now"], rows["shopify"]["then"] + rows["mg"]["then"]), (25000, 30000))
        self.assertEqual((rows["shopify"]["then"], rows["mg"]["then"]), (20000, 10000))
        self.assertAlmostEqual(rows["wholesale"]["change"], (20000 - 50000) / 50000)
        self.assertIsNone(rows["jbm"]["change"])  # nothing to compare with: not a 0% or -100%
        # The figures include the Nov wholesale voucher on no item (-3.00); the change uses item lines on both
        # sides (like for like), so the all-channels change is 1,050.00 against 1,900.00, not 1,047.00.
        self.assertEqual(rows["wholesale"]["totals"]["sales"], 19700)
        self.assertEqual(t["total"]["totals"]["sales"], 104700)
        self.assertAlmostEqual(t["total"]["change"], (105000 - 190000) / 190000)
        self.assertIn("change (600.00 - 1,100.00) / 1,100.00 = -45.45%", rows["esales"]["how"])
        self.assertIn("no change shown (nothing to compare with)", rows["jbm"]["how"])


class HomeTileTests(HubCase):
    def test_esales_november_to_date(self):
        out = self.main_call("tiles", sel={"month": "2026-11", "channels": ["esales"]})
        tiles = {t["key"]: t for t in out["tiles"]}
        self.assertEqual(out["label"], "1 Nov 2026 to 10 Nov 2026")
        self.assertEqual(out["compare"], {"label": "1 Oct 2026 to 10 Oct 2026", "from": "2026-10-01", "to": "2026-10-10", "basis": "item_lines"})
        self.assertEqual(tiles["net_sales"]["cents"], 60000)
        self.assertAlmostEqual(tiles["net_sales"]["change"], -50000 / 110000)
        self.assertEqual(tiles["margin_before_fees"]["cents"], 23000)
        self.assertAlmostEqual(tiles["margin_before_fees"]["change"], (23000 - 44000) / 44000)
        self.assertEqual(tiles["fees"]["cents"], -9000)
        self.assertAlmostEqual(tiles["fees"]["pctOfSales"], 0.15)
        self.assertEqual(tiles["margin_after_fees"]["cents"], 14000)
        self.assertAlmostEqual(tiles["margin_after_fees"]["pointsChange"], (14000 / 60000 - 27000 / 110000) * 100)
        self.assertEqual((tiles["orders"]["count"], tiles["orders"]["units"], tiles["orders"]["averageCents"]), (7, 4, 8571))
        self.assertEqual([s["state"] for s in out["status"]], ["provisional", "provisional"])

    def test_tile_how_texts_state_the_tiles_figures(self):
        out = self.main_call("tiles", sel={"month": "2026-11", "channels": ["esales"]})
        tiles = {t["key"]: t for t in out["tiles"]}
        self.assertEqual(tiles["net_sales"]["how"],
                         "Net sales = the item lines' sales ex-GST after vouchers and discounts (returns count as minus), plus vouchers on no item."
                         " The change compares with 1 Oct 2026 to 10 Oct 2026, on item lines only (vouchers and fees on no item are dated by month, not by day)."
                         " Here: net sales 600.00 + 0.00 = 600.00; difference 600.00 - 1,100.00 = -500.00; change (600.00 - 1,100.00) / 1,100.00 = -45.45%.")
        self.assertEqual(results(tiles["margin_before_fees"]["how"]), ["230.00", "38.33%", "-210.00", "-47.73%"])
        # Fees: the cost now - the cost then, so the cost change and the % change read the same way.
        self.assertEqual(results(tiles["fees"]["how"]), ["-90.00", "15.00%", "-80.00", "-47.06%"])
        self.assertIn("cost now - cost then 90.00 - 170.00 = -80.00", tiles["fees"]["how"])
        self.assertEqual(results(tiles["margin_after_fees"]["how"]), ["140.00", "23.33%", "-130.00", "-48.15%", "-1.21"])
        self.assertEqual(results(tiles["orders"]["how"]), ["85.71"])
        for t in out["tiles"]:
            check_how(self, t["how"], t["key"])

    def test_every_tile_shows_the_prior_figure_and_the_difference(self):
        """H1 G2 tile LATER: each tile carries the compared figure, the S$ difference and the % change."""
        out = self.main_call("tiles", sel={"month": "2026-11", "channels": ["esales"]})
        tiles = {t["key"]: t for t in out["tiles"]}
        want = {"net_sales": (110000, 60000), "margin_before_fees": (44000, 23000), "fees": (-17000, -9000), "margin_after_fees": (27000, 14000)}
        for key, (then, now) in want.items():
            p = tiles[key]["prior"]
            self.assertEqual((p["label"], p["thenCents"], p["nowCents"], p["deltaCents"]), ("1 Oct 2026 to 10 Oct 2026", then, now, now - then), key)
        # Fees are costs: 90.00 against 170.00 is a 47.06% smaller cost, not a rise.
        self.assertAlmostEqual(tiles["fees"]["change"], (-9000 + 17000) / -17000)
        # #451 review LATER 1: the tile says the cost change in words, never the raw "+S$80.00" beside "-47%".
        self.assertEqual([tiles[k]["prior"]["deltaText"] for k in TILE_KEYS],
                         ["-S$500.00", "-S$210.00", "costs S$80.00 less", "-S$130.00"])
        self.assertAlmostEqual(tiles["margin_after_fees"]["change"], (14000 - 27000) / 27000)
        # Orders: per whole month in the feed, so no count for the same days; units from the item days.
        self.assertEqual(tiles["orders"]["prior"]["count"], None)
        self.assertEqual(tiles["orders"]["prior"]["units"], 8)
        self.assertIn("no count for the same days", tiles["orders"]["prior"]["countNote"])
        # All channels on item lines: the compared "now" (1,050.00) is item lines only, so it may differ from the
        # tile (1,047.00, with the voucher on no item); the difference and the % both use 1,050.00.
        alls = {t["key"]: t for t in self.main_call("tiles", sel={"month": "2026-11", "channels": ["All"]})["tiles"]}
        self.assertEqual((alls["net_sales"]["cents"], alls["net_sales"]["prior"]["nowCents"], alls["net_sales"]["prior"]["deltaCents"]), (104700, 105000, -85000))
        self.assertIn("Esales only", alls["orders"]["prior"]["countNote"])
        # No earlier period: no prior anywhere, not a zero.
        octo = self.main_call("tiles", sel={"month": "2026-10", "channels": ["esales"]})
        self.assertTrue(all(t["prior"] is None for t in octo["tiles"]))

    def test_a_month_the_feed_has_not_written_yet(self):
        """The sales file runs into a new month before the marketplace sells in it: Home shows that month with 0 orders
        and says why. A feed month missing while the item days hold marketplace lines still throws."""
        d = copy.deepcopy(self.main["item_days"])
        d["data_to"] = "2026-12-02"  # no Dec rows: nothing sold yet
        out = self.call(fn="tiles", itemDays=d, feed=self.main["feed"], sel={"month": "2026-12", "channels": ["esales"]})
        tiles = {t["key"]: t for t in out["tiles"]}
        self.assertEqual((tiles["net_sales"]["cents"], tiles["orders"]["count"], tiles["orders"]["averageCents"], out["status"]), (0, 0, None, []))
        self.assertIn("No XB05 Marketplace sales in Dec 2026 yet", " ".join(out["notes"]))
        self.assertEqual(self.call(fn="reconcile", itemDays=d, feed=self.main["feed"]), True)
        f = copy.deepcopy(self.main["feed"])
        f["months"] = f["months"][:1]
        self.assertEqual(self.error(fn="tiles", itemDays=self.main["item_days"], feed=f, sel={"month": "2026-11", "channels": ["esales"]}), "month_not_in_feed")

    def test_a_whole_month_compare_carries_the_order_count(self):
        d = copy.deepcopy(self.main["item_days"])
        d["data_to"] = "2026-11-30"
        out = self.call(fn="tiles", itemDays=d, feed=self.main["feed"], sel={"month": "2026-11", "channels": ["esales"]})
        orders = out["tiles"][4]
        self.assertEqual((orders["prior"]["label"], orders["prior"]["count"], orders["prior"]["countNote"]), ("Oct 2026", 14, ""))

    def test_all_channels_october_shows_no_orders_instead_of_zero(self):
        out = self.main_call("tiles", sel={"month": "2026-10", "channels": ["All"]})
        tiles = {t["key"]: t for t in out["tiles"]}
        self.assertEqual(out["channels"]["label"], "All channels")
        self.assertEqual(tiles["net_sales"]["cents"], 266500)
        # Item lines 2,680.00 plus vouchers on no item -10.00 (marketplace) and -5.00 (wholesale).
        self.assertIn("net sales 2,680.00 + (-15.00) = 2,665.00", tiles["net_sales"]["how"])
        self.assertEqual(tiles["margin_before_fees"]["cents"], 266500 - 176200)
        self.assertIsNone(tiles["orders"]["count"])
        self.assertIn("Esales only", tiles["orders"]["how"])
        self.assertIsNone(out["compare"])
        self.assertIn("No earlier period in the file to compare with.", out["notes"])

    def test_esales_october_average_order_includes_vouchers_on_no_item(self):
        out = self.main_call("tiles", sel={"month": "2026-10", "channels": ["esales"]})
        orders = out["tiles"][4]
        # Net sales 1,510.00 on item lines - 10.00 voucher on no item = 1,500.00 over 14 orders.
        self.assertEqual((orders["count"], orders["averageCents"]), (14, 10714))
        self.assertIn("average order 1,500.00 / 14 = 107.14", orders["how"])

    def test_a_file_starting_mid_month_starts_that_month_there(self):
        d = copy.deepcopy(self.main["item_days"])
        d["data_from"] = "2026-09-25"
        for r in d["rows"]:
            r[0] += 6  # the same calendar days, counted from the earlier start
        out = self.call(fn="tiles", itemDays=d, sel={"month": "2026-09", "channels": ["jbm"]})
        self.assertEqual(out["period"]["from"], "2026-09-25")
        self.assertIn("The file starts on 25 Sep 2026, so Sep 2026 starts there.", out["notes"])

    def test_tiles_need_the_feed_when_esales_is_picked(self):
        jbm = self.call(fn="tiles", itemDays=self.main["item_days"], sel={"month": "2026-11", "channels": ["jbm"]})
        self.assertEqual(jbm["tiles"][0]["cents"], 0)  # JBM sold nothing 1-10 Nov: a real zero from rows
        self.assertEqual(self.error(fn="tiles", itemDays=self.main["item_days"], sel={"month": "2026-11", "channels": ["esales"]}), "feed_missing")
        self.assertEqual(self.error(fn="tiles", itemDays=self.main["item_days"], feed=self.main["feed"], sel={"month": "2026-12", "channels": ["All"]}), "month_not_in_data")


class ReportTests(HubCase):
    """Draft UAT: Oct-style report totals reproduce the email layout on fake numbers."""

    def test_october_expense_table_by_fee_line(self):
        r = self.main_call("report", month="2026-10")
        self.assertEqual(r["title"], "Esales report: Oct 2026")
        self.assertEqual(r["expenses"]["columns"], ["Shopee", "Lazada", "Total"])
        rows = [(x["name"], x["values"], x["total"]) for x in r["expenses"]["rows"]]
        self.assertEqual(rows, [
            ("Commission fee", [-8000, -5000], -13000),
            ("Transaction fee", [-4000, -2500], -6500),
            ("Shipping fee", [-3500, -2000], -5500),
            ("Shipping rebate", [500, 500], 1000),
        ])
        total = r["expenses"]["total"]
        self.assertEqual((total["name"], total["values"], total["total"]), ("Total expenses (net)", [-15000, -9000], -24000))
        for i in range(2):
            self.assertEqual(sum(x["values"][i] for x in r["expenses"]["rows"]), total["values"][i])
        self.assertEqual(results(total["how"]), ["-150.00", "-90.00", "-240.00"])
        self.assertIn("Shopee (-80.00) + (-40.00) + (-35.00) + 5.00 = -150.00", total["how"])

    def test_october_sales_profit_and_margin_rows(self):
        r = self.main_call("report", month="2026-10")
        rows = {x["key"]: x for x in r["summary"]["rows"]}
        self.assertEqual([x["label"] for x in r["summary"]["rows"]], [
            "Sales", "Profit before fees", "Margin before fees", "Total expenses (net)", "Expenses as % of sales",
            "Profit after fees", "Margin after fees"])
        self.assertEqual(r["summary"]["columns"], ["Shopee", "Lazada", "Whole month"])
        self.assertEqual(rows["sales"]["cents"], [100000, 50000, 150000])
        self.assertEqual(rows["profit_before_fees"]["cents"], [40000, 18000, 58000])
        self.assertEqual(rows["expenses"]["cents"], [-15000, -9000, -24000])
        self.assertEqual(rows["profit_after_fees"]["cents"], [25000, 9000, 34000])
        self.assertEqual(r["summary"]["check"], [0, 0, 0])
        fmt = self.call(fn="format", cents=rows["sales"]["cents"], ratios=rows["margin_before_fees"]["ratio"] + rows["expenses_pct"]["ratio"] + rows["margin_after_fees"]["ratio"])
        self.assertEqual(fmt["money"], ["1,000.00", "500.00", "1,500.00"])
        self.assertEqual(fmt["pct"], ["40.00%", "36.00%", "38.67%", "15.00%", "18.00%", "16.00%", "25.00%", "18.00%", "22.67%"])
        # Each row's text states the same figures the row shows.
        self.assertEqual(results(rows["profit_before_fees"]["how"]), ["400.00", "180.00", "580.00"])
        self.assertEqual(results(rows["margin_before_fees"]["how"]), fmt["pct"][0:3])
        self.assertEqual(results(rows["expenses_pct"]["how"]), fmt["pct"][3:6])
        self.assertEqual(results(rows["margin_after_fees"]["how"]), fmt["pct"][6:9])
        self.assertEqual(rows["margin_after_fees"]["how"],
                         "Margin after fees = profit after fees / sales. Here: Shopee 250.00 / 1,000.00 = 25.00%; Lazada 90.00 / 500.00 = 18.00%;"
                         " whole month 340.00 / 1,500.00 = 22.67%.")

    def test_status_reasons_written_by_the_builder_are_not_doubled(self):
        # The real sales builder writes each provisional reason as "Provisional: <reason>" (seen in the H2 harness).
        f = copy.deepcopy(self.main["feed"])
        st = f["months"][0]["status"]["Lazada"]
        st["reason"] = "Provisional: Final from 5 Dec 2026 (re-save window)"
        st["reasons"] = ["Provisional: Final from 5 Dec 2026 (re-save window)", "Provisional: 1 Lazada orders have no fees yet"]
        r = self.call(fn="report", itemDays=self.main["item_days"], feed=f, month="2026-10")
        self.assertEqual([(s["platform"], s["text"]) for s in r["status"]],
                         [("Shopee", "Final since 10 Nov 2026"),
                          ("Lazada", "Provisional: Final from 5 Dec 2026 (re-save window); 1 Lazada orders have no fees yet")])

    def test_status_brands_items_and_the_marketing_note(self):
        r = self.main_call("report", month="2026-10")
        self.assertEqual([(s["platform"], s["text"]) for s in r["status"]],
                         [("Shopee", "Final since 10 Nov 2026"), ("Lazada", "Provisional: Final from 5 Dec 2026 (re-save window)")])
        self.assertFalse(r["allFinal"])
        self.assertEqual([(b["key"], b["netSale"], b["profitAfterFees"], b["units"]) for b in r["topBrands"]],
                         [("ZZ Alpha", 101000, 21000, 8), ("ZZ Beta", 40000, 10000, 3), ("ZZ Gamma", 10000, 4000, 1)])
        self.assertEqual(r["topBrands"][0]["how"], "Each platform's figures added together; margin = profit after fees / net sales."
                         " Here: net sales 600.00 + 410.00 = 1,010.00; profit after fees 150.00 + 60.00 = 210.00; margin 210.00 / 1,010.00 = 20.79%.")
        self.assertEqual([i["key"] for i in r["topItems"]], ["ZZA001", "ZZB001", "ZZG001"])
        self.assertEqual(r["marketing"]["state"], "none")
        self.assertEqual(r["marketing"]["text"], "Marketing spend outside AutoCount is not included.")

    def moved(self, change=-2.05, **entry):
        """The fixture's feed with a cost note, and a Final month (Oct) whose cost has moved in AutoCount since."""
        f = copy.deepcopy(self.main["feed"])
        f["cost_note"] = "Made-up cost note."
        f["months"][0]["changed_since_final"] = {"checked": True, "documents": 0,
                                                 "cost": {"documents": 3, "then": 100.10, "now": round(100.10 + change, 2), "change": change, **entry}}
        return f

    def test_the_report_carries_the_cost_note_and_a_moved_cost(self):
        # #520 row 43. The screen, the email copy, the PDF and the kept versions all print these notes.
        before = self.main_call("report", month="2026-10")["notes"]
        said = "AutoCount now has another cost for 3 documents of Oct 2026: S$2.05 less in all, every channel together. Figures shown here stay as they were read."
        self.assertEqual(self.call(fn="report", itemDays=self.main["item_days"], feed=self.moved(), month="2026-10")["notes"], before + ["Made-up cost note.", said])
        level = self.call(fn="report", itemDays=self.main["item_days"], feed=self.moved(change=0), month="2026-10")["notes"][-1]
        self.assertIn(": the same in all", level)  # two documents that cancel out still moved
        self.assertEqual(self.call(fn="report", itemDays=self.main["item_days"], feed=self.moved(), month="2026-11")["notes"][3:], ["Made-up cost note."])

    def test_a_moved_cost_that_does_not_add_up_is_refused(self):
        self.assertEqual(self.error(fn="report", itemDays=self.main["item_days"], feed=self.moved(change=1.0, now=100.10), month="2026-10"), "feed_inconsistent")
        note = {**self.main["feed"], "cost_note": 5}
        self.assertEqual(self.error(fn="report", itemDays=self.main["item_days"], feed=note, month="2026-10"), "shape")

    def test_home_names_a_final_month_whose_cost_moved_whatever_month_is_open(self):
        alerts = self.call(fn="alerts", itemDays=self.main["item_days"], feed=self.moved(), month="2026-11")
        (item,) = [a for a in self.call(fn="attention", alerts=alerts)["items"] if a["kind"] == "cost_moved"]
        self.assertEqual((item["title"], item["open"], item["page"], item["month"]),
                         ("The cost of Oct 2026 changed in AutoCount after the month was final", "Open Data issues", "checks", "2026-10"))
        self.assertIn("S$2.05 less", item["detail"])
        self.assertNotIn("cost_moved", {a["kind"] for a in self.main_call("alerts", month="2026-11")})

    def test_without_a_target_the_report_says_that_none_is_typed(self):
        """Never a made-up figure."""
        r = self.main_call("report", month="2026-10")
        self.assertEqual((r["pace"]["budget"]["state"], r["pace"]["budget"]["text"]), ("none", "No target typed yet"))
        self.assertEqual((r["pace"]["target"]["state"], r["pace"]["target"]["text"]), ("none", "No target typed yet"))
        for pace in r["pace"].values():
            self.assertFalse({"plan", "expectedToDate", "actualToDate", "gap"} & set(pace))
        b = self.main_call("budget", supplied=None, sel={"asOfMonth": "2026-11", "channels": ["All"]})
        self.assertEqual(b["text"], "No target typed yet")
        self.assertNotIn("plan", b)

    def test_supplied_marketing_is_labelled_and_adds_up(self):
        r = self.main_call("report", month="2026-10", opts={"supplied": self.fx["supplied_2026"]})
        mk = r["marketing"]
        self.assertEqual(mk["from"], "made-up figures")
        self.assertEqual(mk["spend"], [9000, 4500, 13500])
        self.assertEqual(mk["profitAfterMarketing"], [16000, 4500, 20500])
        self.assertEqual(results(mk["how"])[:3], ["160.00", "45.00", "205.00"])
        # 2026 budget: Jan-Sep 2026 are before the file, so no pace figure is shown.
        b = r["pace"]["budget"]
        self.assertEqual(b["state"], "missing_actuals")
        self.assertEqual(b["missingMonths"], ["2026-%02d" % m for m in range(1, 10)])
        self.assertNotIn("actualToDate", b)
        bad = copy.deepcopy(self.fx["supplied_2026"]); bad["marketing"]["months"]["2026-10"]["Shopee"][0]["cents"] = -9000
        self.assertEqual(self.error(fn="report", feed=self.main["feed"], month="2026-10", opts={"supplied": bad}), "supplied_shape")
        unnamed = copy.deepcopy(self.fx["supplied_2026"]); unnamed["marketing"]["months"]["2026-10"]["Shopee"][0]["from"] = ""
        self.assertEqual(self.error(fn="report", feed=self.main["feed"], month="2026-10", opts={"supplied": unnamed}), "supplied_source")

    def test_marketing_only_needs_no_model(self):
        """H1 G2 L3: marketing figures alone need no item days model; only a budget does."""
        mk = {"marketing": copy.deepcopy(self.fx["supplied_2026"]["marketing"])}
        r = self.call(fn="report", feed=self.main["feed"], month="2026-10", opts={"supplied": mk})
        self.assertEqual(r["marketing"]["state"], "supplied")
        self.assertEqual(r["pace"]["budget"]["text"], "No target typed yet")

    def test_a_supplied_budget_without_the_model_throws(self):
        """G2 F4: never "No target typed yet" when a budget was supplied; the report needs the model for it."""
        self.assertEqual(self.error(fn="report", feed=self.main["feed"], month="2026-10", opts={"supplied": self.fx["supplied_2026"]}), "model_missing")
        # No target and no model: the plain "none" line is still right.
        r = self.call(fn="report", feed=self.main["feed"], month="2026-10")
        self.assertEqual(r["pace"]["budget"]["text"], "No target typed yet")

    def test_top_rows_rank_by_profit_after_fees(self):
        f = copy.deepcopy(self.main["feed"])
        f["months"][0]["brands"][2]["profit_after_fees"] = -100.0  # ZZ Alpha's Lazada sales made a loss
        r = self.call(fn="report", feed=f, month="2026-10")
        # By net sales Alpha (600.00 + 410.00 = 1,010.00) leads; by profit after fees Beta (100.00) beats
        # Alpha (150.00 + (-100.00) = 50.00).
        self.assertEqual([(b["key"], b["netSale"], b["profitAfterFees"]) for b in r["topBrands"]],
                         [("ZZ Beta", 40000, 10000), ("ZZ Alpha", 101000, 5000), ("ZZ Gamma", 10000, 4000)])

    def test_report_for_a_month_not_in_the_feed_throws(self):
        self.assertEqual(self.error(fn="report", feed=self.main["feed"], month="2026-09"), "month_not_in_feed")


class PaceTests(HubCase):
    """Draft UAT: fixture pace maths (2027 fake budget and target, as of 15 Mar 2027)."""

    def test_budget_pace_esales(self):
        b = self.pace_call("budget", supplied=self.fx["supplied_2027"], sel={"asOfMonth": "2027-03", "channels": ["esales"]})
        self.assertEqual(b["label"], "Manual figure: fake budget typed for the test")
        self.assertEqual(b["asOf"], "2027-03-15")
        self.assertEqual(b["plan"], 1424000)
        # Jan 1,100.00 + Feb 1,100.00 + Mar 1,240.00 x 15/31 = 600.00
        self.assertEqual(b["expectedToDate"], 280000)
        self.assertEqual(b["actualToDate"], 270000)
        self.assertEqual((b["gap"], b["state"]), (-10000, "behind"))
        self.assertEqual(b["remaining"], 1154000)
        self.assertEqual(b["monthsLeft"], 9.57)  # 291 days left of 365, x 12
        self.assertEqual(b["neededPerMonth"], 120621)
        self.assertIn("Here: expected to date 1,100.00 + 1,100.00 + 1,240.00 x 15 / 31 = 2,800.00; actual to date 1,000.00 + 1,200.00 + 500.00 = 2,700.00;"
                      " gap 2,700.00 - 2,800.00 = -100.00; needed per month (14,240.00 - 2,700.00) / (291 / 365 x 12) = 1,206.21.", b["how"])
        self.assertIn("The target is a Manual figure: fake budget typed for the test.", b["how"])

    def test_budget_pace_two_groups_and_all_without_every_group(self):
        b = self.pace_call("budget", supplied=self.fx["supplied_2027"], sel={"asOfMonth": "2027-03", "channels": ["esales", "shopify", "mg"]})
        # Actual: item lines 3,400.00 plus the Feb Shopify voucher on no item -10.00 (whole months count it).
        self.assertEqual((b["plan"], b["expectedToDate"], b["actualToDate"], b["gap"]), (1785000, 355000, 339000, -16000))
        self.assertEqual(b["neededPerMonth"], 151143)  # (17,850.00 - 3,390.00) / (291 / 365 x 12)
        self.assertEqual(results(b["how"]), ["3,550.00", "3,390.00", "-160.00", "1,511.43"])
        b = self.pace_call("budget", supplied=self.fx["supplied_2027"], sel={"asOfMonth": "2027-03", "channels": ["All"]})
        self.assertEqual(b["state"], "none")
        self.assertEqual(b["text"], "No target typed yet for JBM store, Wholesale and other (not split by customer yet).")
        self.assertNotIn("plan", b)

    def test_the_joint_shopify_and_mg_budget_needs_both(self):
        call = dict(fn="budget", itemDays=self.pace["item_days"], feed=self.pace["feed"], sel={"asOfMonth": "2027-03", "channels": ["shopify"]})
        b = self.call(supplied=self.fx["supplied_2027"], **call)
        self.assertEqual((b["state"], b["text"]), ("none", "No target typed yet for Shopify."))
        twice = json.loads(json.dumps(self.fx["supplied_2027"]))
        twice["budget"]["groups"]["shopify"] = twice["budget"]["groups"]["shopify_mg"]
        self.assertEqual(self.error(supplied=twice, **call), "supplied_shape")

    def test_target_pace_shopee(self):
        t = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-03"})
        self.assertEqual(t["label"], "AI analysis: fake target for the test")
        # S$10,950.00 a year spread by day: 74 of 365 days = S$2,220.00 expected; actual 700 + 800 + 300.
        self.assertEqual((t["expectedToDate"], t["actualToDate"], t["gap"]), (222000, 180000, -42000))
        self.assertEqual(t["text"], "Shopee behind target pace by S$420.00.")
        self.assertEqual(t["neededPerMonth"], 95640)
        self.assertEqual(results(t["how"]), ["2,220.00", "1,800.00", "-420.00", "956.40"])
        self.assertIn("expected to date 10,950.00 x 74 / 365 = 2,220.00", t["how"])
        # The day of the nightly read is not a sales day (#292 row 128): the pace stops at the last finished day.
        cut = dict(self.pace["feed"], data_to="2027-03-14")
        on = lambda f: self.call(fn="target", itemDays=self.pace["item_days"], feed=f, supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-03"})["expectedToDate"]  # noqa: E731
        self.assertEqual(on(dict(cut, as_of_local="2027-03-15T02:40:00+08:00")), on(dict(cut, as_of_local="2027-03-14T23:59:00+08:00")))
        self.assertLess(on(dict(cut, data_to="2027-03-13")), on(cut))
        feb = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-02"})
        self.assertEqual((feb["asOf"], feb["expectedToDate"], feb["actualToDate"]), ("2027-02-28", 177000, 150000))
        none = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Lazada", "asOfMonth": "2027-03"})
        self.assertEqual((none["state"], none["text"]), ("none", "No target typed yet for Lazada."))

    def test_a_monthly_figure_with_a_missing_month_throws(self):
        """G2 F1: a month left out is never counted as 0: the pace is not shown, and the missing months are named (#292 row 183)."""
        def without(months, group="esales"):
            fx = copy.deepcopy(self.fx["supplied_2027"])
            for m in months:
                del fx["budget"]["groups"][group]["months"]["2027-%02d" % m]
            return self.pace_call("budget", supplied=fx, sel={"asOfMonth": "2027-03", "channels": ["esales"]})
        for months, words in (([12], "Dec 2027"), ([1], "Jan 2027"), ([3, 7, 8, 9], "Mar 2027, Jul to Sep 2027"), (range(3, 13), "Mar to Dec 2027")):
            b = without(months)
            self.assertEqual((b["state"], b["text"]), ("none", "Not shown: no target typed for Shopee + Lazada in " + words + "."))
            self.assertEqual(b["missingTargets"], ["2027-%02d" % m for m in months])
            self.assertNotIn("plan", b)
            self.assertIn("0", b["how"])
        bad = copy.deepcopy(self.fx["supplied_2027"])
        bad["targets"]["platforms"]["Shopee"] = {"months": {"2027-01": 70000}}
        t = self.pace_call("target", supplied=bad, sel={"platform": "Shopee", "asOfMonth": "2027-03"})
        self.assertEqual((t["state"], t["text"]), ("none", "Not shown: no target typed for Shopee in Feb to Dec 2027."))
        bad = copy.deepcopy(self.fx["supplied_2027"])
        bad["budget"]["groups"]["esales"] = {}
        self.assertEqual(self.error(fn="budget", itemDays=self.pace["item_days"], supplied=bad, sel={"asOfMonth": "2027-03", "channels": ["esales"]}), "supplied_shape")
        bad = copy.deepcopy(self.fx["supplied_2027"])
        bad["budget"]["groups"]["esales"]["months"]["2026-12"] = 5000  # H1 G2 L2: a month from another year
        self.assertEqual(self.error(fn="budget", itemDays=self.pace["item_days"], supplied=bad, sel={"asOfMonth": "2027-03", "channels": ["esales"]}), "supplied_shape")
        # An explicit 0 is a real figure and stays allowed.
        ok = copy.deepcopy(self.fx["supplied_2027"])
        ok["budget"]["groups"]["esales"]["months"]["2027-12"] = 0
        b = self.pace_call("budget", supplied=ok, sel={"asOfMonth": "2027-03", "channels": ["esales"]})
        self.assertEqual(b["plan"], 1424000 - 120000)

    def test_target_pace_needs_the_feed_months_in_order(self):
        f = copy.deepcopy(self.pace["feed"])
        f["months"].reverse()
        self.assertEqual(self.error(fn="target", feed=f, supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-03"}), "feed_inconsistent")
        f = copy.deepcopy(self.pace["feed"])
        f["months"].insert(1, copy.deepcopy(f["months"][0]))  # H1 G2 L4: a repeated month
        self.assertEqual(self.error(fn="parse", feed=f), "feed_inconsistent")

    def test_budget_year_not_started(self):
        b = self.main_call("budget", supplied=self.fx["supplied_2027"], sel={"asOfMonth": "2026-11", "channels": ["esales"]})
        self.assertEqual(b["state"], "not_started")
        self.assertNotIn("expectedToDate", b)

    def test_supplied_figures_need_a_source_label(self):
        bad = copy.deepcopy(self.fx["supplied_2027"])
        del bad["budget"]["source"]
        self.assertEqual(self.error(fn="budget", itemDays=self.pace["item_days"], supplied=bad, sel={"asOfMonth": "2027-03", "channels": ["esales"]}), "supplied_source")
        bad = copy.deepcopy(self.fx["supplied_2027"])
        bad["budget"]["groups"]["zz_unknown"] = {"annual_cents": 100}
        self.assertEqual(self.error(fn="budget", itemDays=self.pace["item_days"], supplied=bad, sel={"asOfMonth": "2027-03", "channels": ["esales"]}), "supplied_shape")
        bad = copy.deepcopy(self.fx["supplied_2027"])
        bad["budget"]["groups"]["esales"]["months"]["2027-01"] = 1100.5
        self.assertEqual(self.error(fn="budget", itemDays=self.pace["item_days"], supplied=bad, sel={"asOfMonth": "2027-03", "channels": ["esales"]}), "money")


class OrderPlanTests(HubCase):
    """Owner rule (9 Dec): left at season start = stock + open POs before the season - sales before the season
    (not below 0); order = season forecast - left at season start."""

    def test_rows_and_total(self):
        p = self.call(fn="plan", rows=PLAN_ROWS)
        self.assertEqual([(r["key"], r["leftAtStart"], r["order"]) for r in p["rows"]], [("S", 5, 15), ("M", 6, 24), ("L", 0, 10), ("XL", 15, 0)])
        self.assertEqual((p["total"]["leftAtStart"], p["total"]["order"], p["label"]), (26, 49, "Suggestion"))
        hows = {r["key"]: r["how"].split(" Here: ")[1] for r in p["rows"]}
        self.assertEqual(hows, {
            "S": "left 3 + 12 - 10 = 5; order 20 - 5 = 15.",
            "M": "left 10 + 0 - 4 = 6; order 30.40 - 6 = 24.40, rounded 24.",
            "L": "left 2 + 0 - 9 = -7, so 0; order 10 - 0 = 10.",
            "XL": "left 20 + 5 - 10 = 15; order 5 - 15 = -10, so 0.",
        })
        self.assertEqual(p["total"]["how"], "Total order = the rows above added together. Here: total order 15 + 24 + 10 + 0 = 49.")
        for r in p["rows"] + [p["total"]]:
            check_how(self, r["how"], "plan")

    def test_part_units_round_to_the_nearest_unit(self):
        p = self.call(fn="plan", rows=[{"key": "XS", "forecast": 7.6, "stockNow": 0, "openPoBeforeSeason": 0, "salesBeforeSeason": 0}])
        self.assertEqual(p["rows"][0]["order"], 8)
        self.assertTrue(p["rows"][0]["how"].endswith("order 7.60 - 0 = 7.60, rounded 8."))

    def test_bad_rows_throw(self):
        self.assertEqual(self.error(fn="plan", rows=[]), "plan_rows")
        self.assertEqual(self.error(fn="plan", rows=[dict(PLAN_ROWS[0], forecast=-1)]), "plan_rows")
        row = dict(PLAN_ROWS[0]); del row["stockNow"]
        self.assertEqual(self.error(fn="plan", rows=[row]), "shape")


class HowTextTests(HubCase):
    """Every metric has a how text, and every worked sum in it evaluates to the figure it states."""

    def test_every_how_text_adds_up(self):
        target = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-03"})
        outs = {
            "tiles_nov": self.main_call("tiles", sel={"month": "2026-11", "channels": ["esales"]}),
            "tiles_oct_all": self.main_call("tiles", sel={"month": "2026-10", "channels": ["All"]}),
            "groups_oct": self.main_call("groups", month="2026-10"),
            "groups_nov": self.main_call("groups", month="2026-11"),
            "report_oct": self.main_call("report", month="2026-10", opts={"supplied": self.fx["supplied_2026"]}),
            "report_nov": self.main_call("report", month="2026-11"),
            "budget": self.pace_call("budget", supplied=self.fx["supplied_2027"], sel={"asOfMonth": "2027-03", "channels": ["esales", "shopify", "mg"]}),
            "target": target,
            "stock": self.call(fn="stock", itemDays=self.main["item_days"], index=self.fx["index"], sel={"from": "2026-10-01", "to": "2026-10-31", "channels": ["All"]}),
            "plan": self.call(fn="plan", rows=PLAN_ROWS),
            "alerts": self.main_call("alerts", month="2026-11", targetPace=target, speed=self.speed_result(), index=self.fx["index"],
                                     stockSel={"from": "2026-10-01", "to": "2026-10-31", "channels": ["All"]}, now="2026-11-10T19:30:00+08:00", files=[]),
        }
        tied = sum(check_ties(self, out, name) for name, out in outs.items())
        self.assertGreater(tied, 60)

    def test_a_text_that_disagrees_with_its_figure_is_caught(self):
        # The G2 mutant M48 shape: the share text works from item-line sales while the row shows the share
        # of all sales. Each sum adds up on its own, so only the tie to the figure catches it.
        row = {"key": "esales", "share": 150000 / 266500, "change": None, "totals": {"sales": 150000},
               "how": "Share = this group's net sales / all channels' net sales. Here: share 1,510.00 / 2,665.00 = 56.66%."}
        check_how(self, row["how"], "probe")
        with self.assertRaises(AssertionError):
            check_ties(self, row, "probe")
        plan = {"key": "L", "leftAtStart": 0, "order": 10, "how": "Rule. Here: left 2 + 0 - 9 = -7, so 0; order 10 - 0 = 10."}
        self.assertEqual(check_ties(self, plan, "probe"), 2)
        plan["order"] = 9
        with self.assertRaises(AssertionError):
            check_ties(self, plan, "probe")

    def test_every_metric_carries_a_how(self):
        r = self.main_call("report", month="2026-10")
        for row in r["summary"]["rows"] + r["expenses"]["rows"] + [r["expenses"]["total"]] + r["topBrands"] + r["topItems"]:
            self.assertTrue(row.get("how"), row.get("key") or row.get("name"))
        for pace in r["pace"].values():
            self.assertTrue(pace.get("how"))
        t = self.main_call("tiles", sel={"month": "2026-10", "channels": ["All"]})
        self.assertTrue(all(x.get("how") for x in t["tiles"]))
        g = self.main_call("groups", month="2026-10")
        self.assertTrue(all(x.get("how") for x in g["rows"] + [g["total"]]))
        a = self.main_call("alerts", month="2026-11")
        self.assertTrue(all(x.get("how") for x in a))

    def test_a_text_that_disagrees_with_its_sum_is_caught(self):
        with self.assertRaises(AssertionError):
            check_how(self, "Rule. Here: margin 600.00 - 370.00 = 231.00.", "probe")
        with self.assertRaises(AssertionError):
            check_how(self, "Rule. Here: share 150.00 / 600.00 = 26.00%.", "probe")


class FailLoudlyTests(HubCase):
    """Missing or inconsistent input throws; nothing becomes a silent zero."""

    def test_the_fixture_reconciles(self):
        self.assertTrue(self.main_call("reconcile"))
        self.assertTrue(self.pace_call("reconcile"))

    def test_item_days_one_cent_off_the_feed(self):
        d = copy.deepcopy(self.main["item_days"])
        d["rows"][0][6] += 1
        self.assertEqual(self.error(fn="reconcile", itemDays=d, feed=self.main["feed"]), "feed_mismatch")

    def test_item_days_cost_one_cent_off_the_feed(self):
        """G2 F3 (M15): the cost tie is checked, not only sales and fees."""
        d = copy.deepcopy(self.main["item_days"])
        d["rows"][0][7] += 1  # marketplace row cost
        self.assertEqual(self.error(fn="reconcile", itemDays=d, feed=self.main["feed"]), "feed_mismatch")

    def test_feed_profit_before_fees_that_is_not_sales_minus_cost(self):
        """G2 F3 (M42): profit before and after fees both moved 0.01, so only the sales - cost rule trips."""
        f = copy.deepcopy(self.main["feed"])
        p = f["months"][0]["platforms"]["Lazada"]
        p["profit_before_fees"] = 180.01
        p["profit_after_fees"] = 90.01
        self.assertEqual(self.error(fn="parse", feed=f), "feed_inconsistent")

    def test_feed_month_without_brands_or_items_throws(self):
        """H1 G2 L5: a missing list is a broken file, never an empty Top table."""
        for key in ("brands", "items"):
            f = copy.deepcopy(self.main["feed"])
            del f["months"][0][key]
            self.assertEqual(self.error(fn="parse", feed=f), "shape", key)
        f = copy.deepcopy(self.main["feed"])
        f["months"][0]["brands"] = []  # an empty list is a real empty month
        self.assertEqual(self.call(fn="parse", feed=f)["feedMonths"], ["2026-10", "2026-11"])

    def test_item_days_without_rows_throws(self):
        for key in ("channels", "items", "rows", "unallocated"):
            d = copy.deepcopy(self.main["item_days"])
            del d[key]
            self.assertEqual(self.error(fn="parse", itemDays=d), "shape", key)

    def test_feed_month_missing_or_extra(self):
        f = copy.deepcopy(self.main["feed"])
        f["months"] = f["months"][:1]
        self.assertEqual(self.error(fn="reconcile", itemDays=self.main["item_days"], feed=f), "feed_mismatch")

    def test_feed_does_not_add_up(self):
        cases = []
        f = copy.deepcopy(self.main["feed"]); f["months"][0]["fee_items"][0]["by_platform"]["Shopee"] = -80.01
        f["months"][0]["fee_items"][0]["total"] = -130.01; cases.append(f)
        f = copy.deepcopy(self.main["feed"]); f["months"][0]["fee_items"][0]["total"] = -131.0; cases.append(f)
        f = copy.deepcopy(self.main["feed"]); f["months"][0]["whole"]["sales"] = 1500.01; cases.append(f)
        f = copy.deepcopy(self.main["feed"]); f["months"][0]["platforms"]["Lazada"]["profit_after_fees"] = 90.01; cases.append(f)
        f = copy.deepcopy(self.main["feed"]); f["months"][0]["whole"]["orders"] = 15; cases.append(f)
        for f in cases:
            self.assertEqual(self.error(fn="parse", feed=f), "feed_inconsistent")

    def test_missing_fields_and_bad_money(self):
        f = copy.deepcopy(self.main["feed"]); del f["months"][0]["platforms"]["Shopee"]["fees"]
        self.assertEqual(self.error(fn="parse", feed=f), "money")
        f = copy.deepcopy(self.main["feed"]); del f["months"][0]["platforms"]["Lazada"]
        self.assertEqual(self.error(fn="parse", feed=f), "shape")
        d = copy.deepcopy(self.main["item_days"]); d["rows"][0][6] = 600.5
        self.assertEqual(self.error(fn="parse", itemDays=d), "money")
        d = copy.deepcopy(self.main["item_days"]); d["row_fields"][6] = "net"
        self.assertEqual(self.error(fn="parse", itemDays=d), "shape")
        self.assertEqual(self.error(fn="parse", itemDays={"schema": "xb.other"}), "item_days_schema")

    def test_unknown_channel_and_missing_customer_group(self):
        d = copy.deepcopy(self.main["item_days"]); d["channels"].append({"name": "zz_unknown", "label": "ZZ unknown"})
        d["rows"].append([1, 5, 0, 1, 100, 0, 100, 50, 0, 0, 0, 0, None])
        self.assertEqual(self.error(fn="parse", itemDays=d), "channel_unmapped")
        d = copy.deepcopy(self.main["item_days"]); d["rows"][3][12] = None
        self.assertEqual(self.error(fn="parse", itemDays=d), "customer_group_missing")
        d = copy.deepcopy(self.main["item_days"]); d["customer_group_channels"] = ["other", "shopify"]
        self.assertEqual(self.error(fn="parse", itemDays=d), "split_channel_unsupported")


class AlertTests(HubCase):
    def test_top_seller_stock(self):
        s = self.call(fn="stock", itemDays=self.main["item_days"], index=self.fx["index"], sel={"from": "2026-10-01", "to": "2026-10-31", "channels": ["All"]})
        self.assertEqual([(r["item"], r["units"], r["stockNow"], r["state"]) for r in s["rows"]], [
            ("ZZF001", 15, 1, "low"), ("ZZA001", 6, -2, "below_zero"), ("ZZG001", 4, None, "not_in_item_list"),
            ("ZZB001", 3, 0, "zero"), ("ZZE001", 2, 40, "ok"), ("ZZD001", 1, 3, "ok")])
        self.assertEqual(s["counts"], {"belowZero": 1, "zero": 1, "low": 1, "notInItemList": 1})
        self.assertIn("cover 1 / (15 / (31 / 7)) = 0.30 weeks", s["rows"][0]["how"])

    def test_needs_attention_list_in_plan_order_without_ar_ap(self):
        target = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-03"})
        out = self.main_call("alerts", month="2026-11", targetPace=target, speed=self.speed_result(),
                             index=self.fx["index"], stockSel={"from": "2026-10-01", "to": "2026-10-31", "channels": ["All"]},
                             now="2026-11-10T19:30:00+08:00",
                             files=[{"name": "Sales and margin figures", "asOf": "2026-11-10T19:00:00+08:00", "staleAfterMinutes": 90},
                                    {"name": "Item list", "asOf": "2026-11-10T07:00:00+08:00", "staleAfterMinutes": 70}])
        self.assertEqual([(a["kind"], a["level"]) for a in out], [
            ("target", "warn"), ("provisional", "warn"), ("data_checks", "warn"), ("lost_demand", "crit"),
            ("stock_count", "warn"), ("stock", "warn"), ("files", "warn")])
        by = {a["kind"]: a for a in out}
        self.assertEqual(by["target"]["title"], "Shopee behind target pace by S$420.00.")
        self.assertEqual(by["target"]["how"], target["how"])
        self.assertEqual(by["data_checks"]["counts"], {"noFee": 1, "unallocated": 0, "held": 1})
        self.assertEqual(by["lost_demand"]["detail"], "FAKEBRAND FKB200 Fake Shell: sold 5 in 2 days, out for 120 days (30 on order)")
        self.assertTrue(by["lost_demand"]["how"].startswith("Lost demand = sold out within 14 days of stocking"))
        self.assertIn("Named here: those that sold 5 or more before they ran out, with a sound stock record.", by["lost_demand"]["how"])
        self.assertEqual((by["files"]["title"], by["files"]["detail"], by["files"]["page"]), ("1 data file is late", "Item list: last written 10 Nov 2026, 07:00", ""))
        self.assertIn("Looked at: Sales and margin figures, Item list.", by["files"]["how"])
        # Every state that needs a look is named: 1 low and 1 at zero are to buy, 1 below zero and 1 not in the item list to check.
        self.assertEqual((by["stock"]["title"], by["stock"]["count"]), ("2 of the top 6 sellers are low on stock", 2))
        self.assertEqual(by["stock"]["detail"], "ZZ Foxtrot Test Bottle: sold 15, 1 left\nZZ Beta Test Tee: sold 3, 0 left")
        self.assertEqual((by["stock_count"]["title"], by["stock_count"]["count"]), ("2 of the top 6 sellers need a stock check", 2))
        self.assertEqual(by["stock_count"]["detail"], "ZZ Alpha Test Jacket: -2 in AutoCount\nZZG001: not in the item list")

    def test_a_file_that_is_not_there_is_not_on_schedule(self):
        files = [{"name": "Stock history", "asOf": None, "staleAfterMinutes": 60}, {"name": "Item list", "asOf": "2026-11-10T19:00:00+08:00", "staleAfterMinutes": 70}]
        got = next(a for a in self.main_call("alerts", month="2026-11", now="2026-11-10T19:30:00+08:00", files=files) if a["kind"] == "files")
        self.assertEqual((got["level"], got["title"], got["detail"]), ("warn", "1 data file is late", "Stock history: not loaded"))

    def test_the_sold_out_alert_needs_enough_sales_and_a_sound_stock_record(self):
        """#292 row 133: the alert named products that had sold 1 or 2 pieces."""
        def alert(**change):
            speed = self.speed_result()
            row = next(r for r in speed["rows"] if r["lostDemand"])
            row.update(change)
            return next(a for a in self.main_call("alerts", month="2026-11", speed=speed) if a["kind"] == "lost_demand")
        self.assertEqual((alert()["title"], alert()["count"], alert(lostUnits=9)["count"]), ("1 product sold out fast and is still out", 1, 1))
        for change in ({"lostUnits": 4}, {"flags": ["check_stock"]}, {"flags": ["sold_while_out"]}, {"flags": ["check_adjustments"]}, {"flags": ["stock_source_unclear"]}):
            with self.subTest(change):
                got = alert(**change)
                # It did sell out fast, so "no product did" would not be true: the sentence names what the rule leaves out.
                self.assertEqual((got["level"], got["title"], got["count"]), ("ok", "No product sold out fast and stayed out, apart from 1 that sold fewer than 5 or has a stock count in doubt; 2 products have no stock history, so nobody can tell", 0))
                self.assertIn("1 more sold fewer, or their stock count is in doubt", got["how"])
        self.assertEqual(alert(flags=["few_sales"])["count"], 1, "a mark on another figure is none on the stock")

    def test_no_all_clear_says_more_than_its_rule_checked(self):
        """#292 row 133, second review: Home denied sold-out products that the rule had not looked for."""
        speed = self.speed_result()
        for r in speed["rows"]:
            r.update(lostDemand=False, flags=[])
        def alerts(**kw):  # noqa: E306
            return {a["kind"]: a for a in self.main_call("alerts", month="2026-11", settled=True, now="2026-11-10T19:30:00+08:00", **kw)}
        files = [{"name": n, "asOf": "2026-11-10T19:00:00+08:00", "staleAfterMinutes": 70} for n in ("Item list", "Stock history")]
        stock = {"from": "2026-11-01", "to": "2026-11-10", "lowCoverWeeks": 2, "counts": {}, "rows": [{"name": "A", "state": "ok"}, {"name": "B", "state": "ok"}, {"name": "C", "state": "ok"}]}
        got = alerts(speed=speed, stock=stock, files=files)
        self.assertEqual({k: (a["level"], a["title"]) for k, a in got.items() if k != "target"}, {
            "provisional": ("ok", "Shopee and Lazada figures for Nov 2026 are final"),
            "data_checks": ("ok", "Nov 2026 has no marketplace order without fees, no voucher or fee that is not shared to an item, and no held order"),
            "lost_demand": ("ok", "No product sold out fast and stayed out"),
            "stock": ("ok", "The top 3 sellers all have stock for 2 weeks or more"),
            "files": ("ok", "The 2 data files checked are on schedule")})
        self.assertIn("Item list, Stock history", got["files"]["how"], "the files it speaks of are listed")
        # A product without a stock record cannot be judged: the working-out counts it.
        self.assertNotIn("no stock history", got["lost_demand"]["how"])
        speed["rows"][0]["flags"] = ["no_stock_history"]
        got = alerts(speed=speed)["lost_demand"]
        self.assertIn("no stock history", got["how"])
        # #292 row 193: the sentence itself says it too, since that is what Home and Ask Claude read out.
        self.assertEqual((got["level"], got["title"]), ("ok", "No product sold out fast and stayed out; 1 product has no stock history, so nobody can tell"))
        speed["rows"][1].update(flags=["no_stock_history"])
        speed["rows"][2].update(lostDemand=True, lostUnits=2, flags=[])
        self.assertEqual(alerts(speed=speed)["lost_demand"]["title"], "No product sold out fast and stayed out, apart from 1 that sold fewer than 5 or has a stock count in doubt; 2 products have no stock history, so nobody can tell")
        one = alerts(files=files[:1], stock=dict(stock, rows=stock["rows"][:1]))
        self.assertEqual((one["files"]["title"], one["stock"]["title"]), ("The 1 data file checked is on schedule", "The top seller has stock for 2 weeks or more"))

    def test_the_other_top_sellers_are_counted_and_none_is_no_all_clear(self):
        def stock(*states):
            rows = [{"name": "P%d" % i, "state": s, "stockNow": -1 if s == "below_zero" else 90, "units": 3, "onOrder": 0} for i, s in enumerate(states)]
            return {a["kind"]: a for a in self.main_call("alerts", month="2026-11", stock={"from": "2026-11-01", "to": "2026-11-10", "lowCoverWeeks": 2, "counts": {}, "rows": rows})}
        self.assertEqual(stock("below_zero", "ok", "ok")["stock"]["title"], "The other 2 of the top 3 sellers have stock for 2 weeks or more")
        self.assertEqual(stock("below_zero", "ok")["stock"]["title"], "The other 1 of the top 2 sellers has stock for 2 weeks or more")
        self.assertNotIn("stock", stock("below_zero", "below_zero"), "every one needs a stock check: none is left to call good")
        none = stock()["stock"]
        self.assertEqual((none["level"], none["title"]), ("idle", "No top sellers yet to check the stock of"))

    def test_a_long_list_names_the_first_ones_and_says_how_many_more(self):
        speed = self.speed_result()
        for n, r in enumerate(speed["rows"][1:6]):
            r.update(lostDemand=True, lostUnits=20 + n, flags=[], signal="sold %d in 4 days, out for 3 days" % (20 + n), onOrder=0)
        got = next(a for a in self.main_call("alerts", month="2026-11", speed=speed) if a["kind"] == "lost_demand")
        lines = got["detail"].split("\n")
        self.assertEqual((got["count"], len(lines), lines[-1]), (6, 4, "And 3 more."))
        self.assertEqual([int(x.split("sold ")[1].split()[0]) for x in lines[:3]], [24, 23, 22], "those that sold most first")

    def test_the_limits_are_in_one_place(self):
        got = self.call(fn="limits")
        self.assertEqual({k: got[k] for k in ("topSellers", "lowCoverWeeks", "soldOutMin", "named", "late")},
                         {"topSellers": 20, "lowCoverWeeks": 2, "soldOutMin": 5, "named": 3, "late": {"nightly": 1590, "hourly": 180, "weekly": 12960}})

    def test_a_placeholder_is_no_top_seller_and_an_order_is_shown_when_known(self):
        days = copy.deepcopy(self.main["item_days"])
        code = next(i for i, x in enumerate(days["items"]) if x[0] == "ZZG001")
        days["items"][code][0] = "Default Item"
        sel = {"from": "2026-10-01", "to": "2026-10-31", "channels": ["All"]}
        got = self.call(fn="stock", itemDays=days, index=self.fx["index"], sel=sel, opts={"onOrder": {"ZZF001": 24}})["rows"]
        self.assertEqual([(r["item"], r["onOrder"]) for r in got][:3], [("ZZF001", 24), ("ZZA001", 0), ("ZZB001", 0)])
        self.assertIsNone(self.call(fn="stock", itemDays=days, index=self.fx["index"], sel=sel)["rows"][0]["onOrder"], "not known is not 0")

    def test_lost_demand_names_each_item_on_its_own_line(self):
        # Seen live on 23 Dec 2026: "[object Object]: sold 16 in 2 days". A row's label is a set of parts, not text.
        speed = self.speed_result()
        for r in speed["rows"][1:3]:
            r.update(lostDemand=True, lostUnits=6, flags=[], signal="sold 6 in 1 day, out for 3 days", onOrder=0)
        lost = [a for a in self.main_call("alerts", month="2026-11", speed=speed) if a["kind"] == "lost_demand"][0]
        lines = lost["detail"].split("\n")
        self.assertEqual(len(lines), 3)
        self.assertIn("FAKEBRAND FKB200 Fake Shell: sold 5 in 2 days, out for 120 days (30 on order)", lines)
        for line in lines:
            self.assertRegex(line, r"^FAKEBRAND FK\w+ Fake [\w ]+: sold \d+ in \d+ days?, out for \d+ days")

    def test_a_row_is_named_by_what_the_buying_tool_ranked(self):
        want = {"style": "FAKEBRAND FKB200 Fake Shell", "colour": "FAKEBRAND FKB200 Fake Shell \u00b7 BLACK",
                "size": "FAKEBRAND FKB200 Fake Shell \u00b7 M", "item": "FKB200-BLK-M \u00b7 FAKEBRAND FKB200 Fake Shell \u00b7 BLACK \u00b7 M"}
        for level, name in want.items():
            rows = self.speed_result(level)["rows"]
            names = self.call(fn="names", rows=rows)
            self.assertEqual(names[0], name, level)
            self.assertEqual(len(set(names)), len(names), f"{level}: no two rows share a name")
            # An item with no style code is named by its item code, or nobody could tell which item it is.
            self.assertEqual([n.split(" \u00b7 ")[:2] for r, n in zip(rows, names) if not r["label"]["style"]],
                             [["FK-NOSTYLE-1", "TESTCO"], ["FK-UNKNOWN-9", "(not in item list)"]], level)
        self.assertEqual(self.error(fn="names", rows=[{"key": "k", "label": "plain text"}]), "row_label")

    def test_a_month_with_no_marketplace_sale_yet(self):
        """The page passes marketplaceSold: false when the item days hold no marketplace line in the month: the
        month status and data checks then say so. Without it, a month missing from the feed still throws."""
        out = self.main_call("alerts", month="2026-12", marketplaceSold=False)
        by = {a["kind"]: a for a in out}
        self.assertEqual((by["provisional"]["word"], by["provisional"]["title"]), ("No sales yet", "No XB05 Marketplace sales in Dec 2026 yet"))
        self.assertEqual(by["data_checks"]["counts"], {"noFee": 0, "unallocated": 0, "held": 0})
        self.assertEqual(self.error(fn="alerts", itemDays=self.main["item_days"], feed=self.main["feed"], month="2026-12"), "month_not_in_feed")

    def test_sources_not_loaded_are_listed_not_dropped(self):
        out = self.main_call("alerts", month="2026-11")
        self.assertEqual([(a["kind"], a["word"]) for a in out], [
            ("target", "Not loaded"), ("provisional", "Provisional"), ("data_checks", "Data"), ("lost_demand", "Not loaded"),
            ("stock", "Not loaded"), ("files", "Not loaded")])


def days_with(item_days, rows=(), **fields):
    """A copy of an item days file with extra rows ([day, channel, item, units, net_sale, cost]) and fields."""
    d = copy.deepcopy(item_days)
    d.update(fields)
    for day, ch, item, units, sale, cost in rows:
        d["rows"].append([day, ch, item, units, sale, 0, sale, cost, 0, 0, 0, 0, None])
    return d


class HomeSummaryTests(HubCase):
    """Calm Home (#246): the headline and the line under it are fixed templates over the tiles' own figures."""

    # Fixture channels: 1 Shopify, 2 MG store, 3 JBM store. Day 0 = 1 Oct 2026, day 31 = 1 Nov 2026.
    SHOPIFY, JBM = 1, 3

    def summary(self, item_days, sel, feed=None, opts=None, ties=True):
        out = self.call(fn="summary", itemDays=item_days, feed=feed, sel=sel, opts=opts)
        if ties:
            check_summary_ties(self, out["summary"], out["tiles"], (opts or {}).get("targetPace"), json.dumps(sel))
        return out["summary"]

    def test_running_month_behind(self):
        s = self.summary(self.main["item_days"], {"month": "2026-11", "channels": ["esales"]}, self.main["feed"])
        self.assertEqual(s, {
            "headline": "November is 45.5% behind October so far.",
            "line": "S$600.00 net sales from 1 Nov 2026 to 10 Nov 2026, against S$1,100.00 from 1 Oct 2026 to 10 Oct 2026."
                    " Margin before fees is 38.3% of net sales.",
            "tone": "behind"})

    def test_running_month_ahead(self):
        # Shopify + MG store: 1-10 Oct 300.00; 1-10 Nov 250.00 + 100.00 more = 350.00, 16.7% ahead.
        d = days_with(self.main["item_days"], [(36, self.SHOPIFY, 3, 1, 10000, 6000)])
        s = self.summary(d, {"month": "2026-11", "channels": ["shopify", "mg"]})
        self.assertEqual(s["headline"], "November is 16.7% ahead of October so far.")
        self.assertEqual(s["tone"], "ahead")
        self.assertTrue(s["line"].startswith("S$350.00 net sales from 1 Nov 2026 to 10 Nov 2026, against S$300.00 from 1 Oct 2026 to 10 Oct 2026."))

    def test_level_within_one_percent(self):
        cases = [(4800, "level", "November is level with October so far."),          # 298.00 against 300.00: -0.67%
                 (4700, "level", "November is level with October so far."),          # exactly -1.0%: still level
                 (4690, "behind", "November is 1.0% behind October so far."),        # -1.03%: rounds to 1.0%, but behind
                 (5300, "level", "November is level with October so far.")]          # +1.0%
        for extra, tone, headline in cases:
            d = days_with(self.main["item_days"], [(36, self.SHOPIFY, 3, 1, extra, 0)])
            s = self.summary(d, {"month": "2026-11", "channels": ["shopify", "mg"]})
            self.assertEqual((s["tone"], s["headline"]), (tone, headline), extra)

    def test_finished_month_compares_with_the_whole_month_before(self):
        d = days_with(self.main["item_days"], data_to="2026-11-30")
        s = self.summary(d, {"month": "2026-11", "channels": ["esales"]}, self.main["feed"])
        # Esales Nov 250.00 + 350.00 = 600.00; Oct 1,510.00 on item lines - 10.00 voucher on no item = 1,500.00.
        self.assertEqual(s, {
            "headline": "November was 60.0% behind October.",
            "line": "S$600.00 net sales in Nov 2026, against S$1,500.00 in Oct 2026. Margin before fees is 38.3% of net sales.",
            "tone": "behind"})

    def test_all_channels_running_month_says_what_the_comparison_leaves_out(self):
        s = self.summary(self.main["item_days"], {"month": "2026-11", "channels": ["All"]}, self.main["feed"])
        # Like for like on item lines: 1,050.00 against 1,900.00; the tile's 1,047.00 has the -3.00 wholesale voucher.
        self.assertEqual(s["headline"], "November is 44.7% behind October so far.")
        self.assertEqual(s["line"], "S$1,050.00 net sales from 1 Nov 2026 to 10 Nov 2026, against S$1,900.00 from 1 Oct 2026 to 10 Oct 2026."
                                    " Both leave out vouchers not tied to an item; with them, net sales are S$1,047.00."
                                    " Margin before fees is 35.5% of net sales.")

    def test_stores_compare_the_same_days_as_every_other_page(self):
        """#292 row 128: ten days of November against ten days of October, never against the whole of October."""
        views = [{"name": "mg_pos", "label": "MG store (till)"}, {"name": "shopify", "label": "Shopify"}, {"name": "marketplace", "label": "Marketplace"}, {"name": "not_a_channel", "label": "Else"}]
        d = self.main["item_days"]
        got = self.call(fn="stores", itemDays=d, views=views, month="2026-11")
        self.assertEqual((got["label"], got["before"], got["sameDays"]), ("1 Nov 2026 to 10 Nov 2026", "1 Oct 2026 to 10 Oct 2026", True))
        names = [c["name"] for c in d["channels"]]
        for r in got["rows"][:3]:
            ch = names.index(r["name"])
            days = lambda a, b, at: sum(x[at] for x in d["rows"] if x[1] == ch and a <= x[0] <= b)  # noqa: B023, E731
            self.assertEqual((r["sales"], r["then"], r["units"], r["thenUnits"]), (days(31, 40, 6), days(0, 9, 6), days(31, 40, 3), days(0, 9, 3)), r["name"])
        self.assertEqual([got["rows"][3][k] for k in ("sales", "then", "change", "units", "thenUnits")], [None] * 5)
        table = {r["key"]: r for r in self.call(fn="groups", itemDays=d, month="2026-11")["rows"]}
        self.assertEqual([(r["sales"], r["then"], r["change"]) for r in got["rows"][:3]], [(table[k]["now"], table[k]["then"], table[k]["change"]) for k in ("mg", "shopify", "esales")])
        self.assertIsNone(self.call(fn="stores", itemDays=d, views=views, month="2026-10"))
        whole = self.call(fn="stores", itemDays=days_with(d, data_to="2026-11-30"), views=views, month="2026-11")
        self.assertEqual((whole["label"], whole["before"], whole["sameDays"]), ("Nov 2026", "Oct 2026", False))

    NAMES = {"esales": "Esales", "shopify": "Shopify", "mg": "MG store", "jbm": "JBM store"}

    def test_home_names_the_channel_that_rose_most_and_the_one_that_fell_most(self):
        """#292 row 129. Esales 600.00 against 1,100.00: down 500.00. JBM store 90.00 against nothing: up 90.00, with
        Shopify and the MG store together up 30.00."""
        d = days_with(self.main["item_days"], [(36, self.JBM, 0, 1, 9000, 3000), (36, self.SHOPIFY, 3, 1, 8000, 100)])
        s = self.summary(d, {"month": "2026-11", "channels": ["All"]}, self.main["feed"], {"names": self.NAMES}, ties=False)
        self.assertRegex(s["headline"], r"^November is \d+\.\d% behind October so far: JBM store rose most and Esales fell most\.$")
        self.assertTrue(s["line"].endswith(" JBM store is up S$90.00, Esales down S$500.00."), s["line"])

    def test_home_says_when_no_channel_rose_or_fell(self):
        s = self.summary(self.main["item_days"], {"month": "2026-11", "channels": ["All"]}, self.main["feed"], {"names": self.NAMES}, ties=False)
        self.assertEqual(s["headline"], "November is 44.7% behind October so far: Esales fell most and no channel rose.")
        self.assertTrue(s["line"].endswith(" Esales is down S$500.00."), s["line"])
        # Only October 1 to 10 is emptied, so every channel with sales in November rose.
        d = copy.deepcopy(self.main["item_days"])
        d["rows"] = [r for r in d["rows"] if r[0] > 9] + [[2, self.SHOPIFY, 0, 1, 1000, 0, 1000, 500, 0, 0, 0, 0, None]]
        s = self.summary(d, {"month": "2026-11", "channels": ["All"]}, self.main["feed"], {"names": self.NAMES}, ties=False)
        self.assertTrue(s["headline"].endswith(" ahead of October so far: Esales rose most and no channel fell."), s["headline"])

    def test_a_picked_channel_or_a_first_month_names_no_channel(self):
        for sel in ({"month": "2026-11", "channels": ["esales"]}, {"month": "2026-10", "channels": ["All"]}):
            with_names = self.summary(self.main["item_days"], sel, self.main["feed"], {"names": self.NAMES})
            self.assertEqual(with_names, self.summary(self.main["item_days"], sel, self.main["feed"]))

    def test_no_earlier_period_to_compare_with(self):
        s = self.summary(self.main["item_days"], {"month": "2026-10", "channels": ["All"]}, self.main["feed"])
        self.assertEqual(s, {"headline": "October 2026: S$2,665.00 net sales.",
                             "line": "No earlier period in the data to compare with. Margin before fees is 33.9% of net sales.",
                             "tone": "none"})

    def test_nothing_sold_in_the_compared_days(self):
        # JBM store sold nothing 1-10 Oct; 50.00 on 6 Nov. A change from zero is not a %: say there is nothing to compare.
        d = days_with(self.main["item_days"], [(36, self.JBM, 0, 1, 5000, 3000)])
        s = self.summary(d, {"month": "2026-11", "channels": ["jbm"]})
        self.assertEqual(s, {"headline": "November so far: S$50.00 net sales.",
                             "line": "Nothing to compare with: net sales were S$0.00 from 1 Oct 2026 to 10 Oct 2026. Margin before fees is 40.0% of net sales.",
                             "tone": "none"})
        # A return on 5 Oct makes those days negative: minus money reads "-S$10.00".
        d = days_with(d, [(4, self.JBM, 0, -1, -1000, -600)])
        s = self.summary(d, {"month": "2026-11", "channels": ["jbm"]})
        self.assertIn("net sales were -S$10.00 from 1 Oct 2026 to 10 Oct 2026.", s["line"])

    def test_no_sales_yet(self):
        s = self.summary(self.main["item_days"], {"month": "2026-11", "channels": ["jbm"]})
        self.assertEqual(s, {"headline": "No sales in November 2026 yet.", "line": "Figures to 10 Nov 2026.", "tone": "no_sales"})
        d = days_with(self.main["item_days"], data_to="2026-11-30")
        s = self.summary(d, {"month": "2026-11", "channels": ["key_account"]})
        self.assertEqual(s, {"headline": "No sales in November 2026.", "line": "Figures to 30 Nov 2026.", "tone": "no_sales"})

    def test_months_in_different_years_carry_the_year(self):
        # The same rows a year-end later: December 2026 and January 2027.
        d = days_with(self.main["item_days"], data_from="2026-12-01", data_to="2027-01-10")
        d["unallocated"] = [[{"2026-10": "2026-12", "2026-11": "2027-01"}[u[0]]] + u[1:] for u in d["unallocated"]]
        s = self.summary(d, {"month": "2027-01", "channels": ["shopify", "mg"]})
        self.assertEqual(s["headline"], "January 2027 is 16.7% behind December 2026 so far.")

    def test_target_pace_behind_ahead_and_none(self):
        sel = {"month": "2027-03", "channels": ["esales"]}
        target = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-03"})
        s = self.summary(self.pace["item_days"], sel, self.pace["feed"], {"targetPace": target})
        self.assertTrue(s["line"].endswith(" Shopee is S$420.00 behind its target pace so far this year."), s["line"])
        ahead = copy.deepcopy(self.fx["supplied_2027"])
        ahead["targets"]["platforms"]["Shopee"]["annual_cents"] = 365000  # 74 of 365 days = 740.00 expected; actual 1,800.00
        target = self.pace_call("target", supplied=ahead, sel={"platform": "Shopee", "asOfMonth": "2027-03"})
        s = self.summary(self.pace["item_days"], sel, self.pace["feed"], {"targetPace": target})
        self.assertTrue(s["line"].endswith(" Shopee is S$1,060.00 ahead of its target pace so far this year."), s["line"])
        target = self.pace_call("target", supplied=None, sel={"platform": "Shopee", "asOfMonth": "2027-03"})
        s = self.summary(self.pace["item_days"], sel, self.pace["feed"], {"targetPace": target})
        self.assertNotIn("target", s["line"])

    def test_every_fixture_month_and_channel_ties_to_the_tiles(self):
        groups = self.main_call("parse")["groups"]
        n = 0
        for month in ("2026-10", "2026-11"):
            for channels in [["All"]] + [[g["key"]] for g in groups] + [["esales", "jbm"], ["shopify", "wholesale"]]:
                out = self.main_call("summary", sel={"month": month, "channels": channels})
                n += check_summary_ties(self, out["summary"], out["tiles"], where=month + " " + ",".join(channels))
                for text in (out["summary"]["headline"], out["summary"]["line"]):
                    self.assertNotRegex(text, r"XB05|item_lines|n/a|undefined|null|NaN")
        self.assertGreater(n, 30)

    def test_a_summary_figure_that_is_not_a_tile_figure_is_caught(self):
        out = self.main_call("summary", sel={"month": "2026-11", "channels": ["esales"]})
        bad = dict(out["summary"], headline="November is 45.4% behind October so far.")
        with self.assertRaises(AssertionError):
            check_summary_ties(self, bad, out["tiles"])
        bad = dict(out["summary"], line=out["summary"]["line"].replace("S$1,100.00", "S$1,000.00"))
        with self.assertRaises(AssertionError):
            check_summary_ties(self, bad, out["tiles"])


class HomeAttentionTests(HubCase):
    """Calm Home (#246): only warn and crit alerts are listed; good news, idle lines and the provisional note fold
    into one quiet line. Wording changes only: no check is added or dropped."""

    def full_alerts(self, files=None):
        target = self.pace_call("target", supplied=self.fx["supplied_2027"], sel={"platform": "Shopee", "asOfMonth": "2027-03"})
        return self.main_call("alerts", month="2026-11", targetPace=target, speed=self.speed_result(),
                              index=self.fx["index"], stockSel={"from": "2026-10-01", "to": "2026-10-31", "channels": ["All"]},
                              now="2026-11-10T19:30:00+08:00",
                              files=files if files is not None else [
                                  {"name": "Sales and margin figures", "asOf": "2026-11-10T19:00:00+08:00", "staleAfterMinutes": 90},
                                  {"name": "Item list", "asOf": "2026-11-10T07:00:00+08:00", "staleAfterMinutes": 70}])

    def test_warn_and_crit_are_listed_crit_first_with_open_and_ask(self):
        alerts = self.full_alerts()
        out = self.call(fn="attention", alerts=alerts)
        self.assertEqual([(a["kind"], a["level"]) for a in out["items"]], [
            ("lost_demand", "crit"), ("target", "warn"), ("data_checks", "warn"), ("stock_count", "warn"), ("stock", "warn"), ("files", "warn")])
        self.assertEqual([a["open"] for a in out["items"]],
                         ["Open Buying", "Open Sales & margin", "Open Data issues", "Open Top sellers", "Open Top sellers", ""], "a late file is named here and has no page of its own")
        for a in out["items"]:
            self.assertTrue(a["ask"].endswith("?") and a["how"], a["kind"])
        by = {a["kind"]: a for a in out["items"]}
        # Wording only: the data checks say only what they found, in plain words; the counts are unchanged.
        self.assertEqual(by["data_checks"]["title"], "1 marketplace order has no fees yet, 1 order is held until its payment is matched")
        self.assertEqual(by["data_checks"]["detail"], "Margin after fees reads high until those fees arrive.")
        self.assertEqual(by["data_checks"]["counts"], {"noFee": 1, "unallocated": 0, "held": 1})
        src = {a["kind"]: a for a in alerts}
        for k in ("target", "lost_demand", "stock", "files"):
            self.assertEqual((by[k]["title"], by[k]["detail"], by[k]["how"]), (src[k]["title"], src[k]["detail"], src[k]["how"]), k)
        # Still provisional is a note, not an alarm: it is in the quiet line with the platforms' own reasons.
        self.assertNotIn("provisional", by)
        self.assertEqual(out["quiet"], "Nov 2026 figures are still provisional. Shopee: Final from 10 Dec 2026. Lazada: Final from 5 Jan 2027 (re-save window).")

    def test_good_news_and_not_loaded_fold_into_the_quiet_line(self):
        out = self.call(fn="attention", alerts=self.full_alerts(files=[
            {"name": "Item list", "asOf": "2026-11-10T19:00:00+08:00", "staleAfterMinutes": 70}]))
        self.assertNotIn("files", [a["kind"] for a in out["items"]])
        self.assertTrue(out["quiet"].startswith("The 1 data file checked is on schedule. Nov 2026 figures are still provisional."), out["quiet"])
        out = self.call(fn="attention", alerts=self.main_call("alerts", month="2026-11"))
        self.assertEqual([a["kind"] for a in out["items"]], ["data_checks"])
        # A source the page has not loaded is named, never dropped.
        self.assertTrue(out["quiet"].endswith("Not loaded on this page: target pace, lost demand, top seller stock, data file times."), out["quiet"])

    def test_a_month_with_no_marketplace_sale_yet_is_one_quiet_sentence(self):
        out = self.call(fn="attention", alerts=self.main_call("alerts", month="2026-12", marketplaceSold=False))
        self.assertEqual((out["items"], out["quiet"]), ([], "No marketplace sales this month yet, so there is no month status or data check."
                                                            " Not loaded on this page: target pace, lost demand, top seller stock, data file times."))

    def test_nothing_to_look_at_is_only_said_of_what_was_checked(self):
        ok = {"kind": "stock", "level": "ok", "word": "Stock", "title": "Fine", "detail": "", "page": "stock", "how": "Rule of stock"}
        out = self.call(fn="attention", alerts=[ok])
        self.assertEqual((out["clear"], out["unchecked"]), ("The checks below found nothing that needs a look.", False))
        gone = self.call(fn="attention", alerts=[ok] + [a for a in self.main_call("alerts", month="2026-11") if a["kind"] == "lost_demand"])
        self.assertEqual((gone["items"], gone["unchecked"]), ([], True))
        self.assertEqual(gone["clear"], "Nothing that needs a look was found, but not everything could be checked. See below.")
        self.assertIn("Not loaded on this page: lost demand.", gone["quiet"])

    def test_the_rule_behind_every_sentence_is_in_the_working_out(self):
        """The limits of an all-clear were in its data and never on the page."""
        alerts = self.full_alerts(files=[{"name": "Item list", "asOf": "2026-11-10T19:00:00+08:00", "staleAfterMinutes": 70}])
        how = self.call(fn="attention", alerts=alerts)["how"]
        self.assertEqual(sorted(h["text"] for h in how), sorted(a["how"] for a in alerts))
        self.assertEqual([h["label"] for h in how][-2:], ["Nov 2026 figures are still provisional", "The 1 data file checked is on schedule"], "what needs a look comes first")
        self.assertEqual(self.call(fn="attention", alerts=[a for a in self.main_call("alerts", month="2026-11") if a["word"] == "Not loaded"])["how"], [])

    def test_every_alert_lands_in_the_list_or_the_quiet_line(self):
        alerts = [
            {"kind": "target", "level": "ok", "word": "On pace", "title": "Shopee on or ahead of target pace by S$10.00.", "detail": "", "page": "sales", "how": "x"},
            {"kind": "provisional", "level": "ok", "word": "Final", "title": "Shopee and Lazada figures for Oct 2026 are final", "detail": "", "page": "report", "how": "x"},
            {"kind": "data_checks", "level": "warn", "word": "Data", "title": "t", "detail": "d", "page": "checks", "counts": {"noFee": 0, "unallocated": 2, "held": 0}, "how": "x"},
            {"kind": "lost_demand", "level": "ok", "word": "Lost demand", "title": "Nothing sold out fast and stayed out", "detail": "", "page": "buying", "count": 0, "how": "x"},
            {"kind": "stock", "level": "ok", "word": "Stock", "title": "Top sellers all have 2 weeks of cover or more", "detail": "", "page": "stock", "how": "x"},
            {"kind": "files", "level": "ok", "word": "On time", "title": "All data files are on schedule", "detail": "", "page": "checks", "how": "x"},
        ]
        out = self.call(fn="attention", alerts=alerts)
        self.assertEqual([(a["title"], a["detail"]) for a in out["items"]], [("2 vouchers or fees are not shared to any item", "")])
        self.assertEqual(out["quiet"], "Shopee on or ahead of target pace by S$10.00. Shopee and Lazada figures for Oct 2026 are final."
                                       " Nothing sold out fast and stayed out. Top sellers all have 2 weeks of cover or more. All data files are on schedule.")
        for text in [out["quiet"]] + [a["title"] + " " + a["detail"] for a in out["items"]]:
            self.assertNotRegex(text, r"XB05|unallocated|undefined|null")
        # The real builder's reasons name their platform: no "Shopee: Shopee ..."; a platform with no reason still shows.
        prov = {"kind": "provisional", "level": "warn", "word": "Provisional", "title": "Nov 2026 figures are still provisional", "detail": "",
                "page": "report", "how": "x", "notFinal": [{"platform": "Shopee", "reasons": ["Shopee final from 10 Dec", "1 Shopee documents changed in the last 3 days"]},
                                                           {"platform": "Lazada", "reasons": [""]}]}
        self.assertEqual(self.call(fn="attention", alerts=[prov])["quiet"],
                         "Nov 2026 figures are still provisional. Shopee final from 10 Dec; 1 Shopee documents changed in the last 3 days. Lazada is not final yet.")
        # Every page an item can point to is named as its tab reads.
        opened = self.call(fn="attention", alerts=[dict(prov, kind="files", level="crit", page=p) for p in ("sales", "report", "checks", "buying", "stock")])
        self.assertEqual([a["open"] for a in opened["items"]],
                         ["Open Sales & margin", "Open Marketplace report", "Open Data issues", "Open Buying", "Open Top sellers"])
        self.assertEqual(self.error(fn="attention", alerts=[dict(alerts[0], level="loud")]), "alerts")
        self.assertEqual(self.error(fn="attention", alerts=None), "alerts")


class RealBuilderTests(unittest.TestCase):
    """The module's checks hold on what the real sales builder writes (fake lines, fake settings)."""

    @classmethod
    def setUpClass(cls):
        from test_sales_margin_build import BuildRun
        cls._tmp = tempfile.mkdtemp(prefix="hub_metrics_")
        cls.run_ = BuildRun(cls._tmp)
        if cls.run_.proc.returncode != 0:
            raise AssertionError(cls.run_.proc.stdout + cls.run_.proc.stderr)
        cls.item_days = json.loads(gzip.decompress((cls.run_.out / "finance" / "sales_item_days.json.gz").read_bytes()))
        cls.feed = cls.run_.feed

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_real_files_parse_and_reconcile(self):
        out = run_node([{"fn": "reconcile", "itemDays": self.item_days, "feed": self.feed}])[0]
        self.assertIs(out, True, out)

    def test_every_month_report_and_group_table_add_up(self):
        months = [m["month"] for m in self.feed["months"]]
        calls = []
        for ym in months:
            calls.append({"fn": "report", "feed": self.feed, "itemDays": self.item_days, "month": ym})
            calls.append({"fn": "groups", "itemDays": self.item_days, "month": ym})
            calls.append({"fn": "tiles", "itemDays": self.item_days, "feed": self.feed, "sel": {"month": ym, "channels": ["esales"]}})
        out = run_node(calls)
        for i, ym in enumerate(months):
            report, groups, tiles = out[3 * i: 3 * i + 3]
            for o in (report, groups, tiles):
                self.assertNotIn("error", o, ym)
                check_ties(self, o, ym)
            whole = next(m for m in self.feed["months"] if m["month"] == ym)["whole"]
            rows = {r["key"]: r for r in report["summary"]["rows"]}
            self.assertEqual(rows["sales"]["cents"][-1], round(whole["sales"] * 100), ym)
            self.assertEqual(rows["expenses"]["cents"][-1], round(whole["fees"] * 100), ym)
            self.assertEqual(report["expenses"]["total"]["total"], sum(r["total"] for r in report["expenses"]["rows"]), ym)
            self.assertEqual(report["summary"]["check"], [0] * len(report["summary"]["check"]), ym)
            self.assertEqual(groups["total"]["totals"]["sales"], sum(r["totals"]["sales"] for r in groups["rows"]), ym)
            esales = next(r for r in groups["rows"] if r["key"] == "esales")
            self.assertEqual(esales["totals"]["sales"], round(whole["sales"] * 100), ym)
            self.assertEqual(tiles["tiles"][0]["cents"], round(whole["sales"] * 100), ym)
            self.assertEqual(tiles["tiles"][4]["count"], whole["orders"], ym)

    def test_home_summary_ties_to_the_tiles_on_real_files(self):
        """Calm Home (#246): on what the real builder writes, every figure in the headline and line is a tile figure."""
        months = [m["month"] for m in self.feed["months"]]
        groups = run_node([{"fn": "parse", "itemDays": self.item_days}])[0]["groups"]
        sels = [{"month": ym, "channels": ch} for ym in months for ch in [["All"]] + [[g["key"]] for g in groups]]
        out = run_node([{"fn": "summary", "itemDays": self.item_days, "feed": self.feed, "sel": s} for s in sels])
        tones = set()
        for s, o in zip(sels, out):
            self.assertNotIn("error", o, s)
            check_summary_ties(self, o["summary"], o["tiles"], where=json.dumps(s))
            tones.add(o["summary"]["tone"])
        self.assertTrue(tones & {"ahead", "behind", "level"}, tones)



class OtherChargesRealBuilderTests(unittest.TestCase):
    """#520 S3b (Q1): a Shopify shipping line is other charges in the item days file, so Home's margin after fees
    for a group with Shopify no longer rises by it (real builder, fake lines plus one fake shipping line)."""

    @classmethod
    def setUpClass(cls):
        import csv
        from test_sales_margin_build import LINES, BuildRun
        cls._tmp = tempfile.mkdtemp(prefix="hub_metrics_other_")
        with open(LINES, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            header, rows = reader.fieldnames, list(reader)
        shopify = next(r for r in rows if r["doc_no"] == "IV-2611-0301")
        rows.append(dict(shopify, item_code="ZF004", item_description="Shipping", item_group="FAKE-FEE-GROUP",
                         qty="1", subtotal="9.17", cost="0", item_category="", item_brand=""))
        path = Path(cls._tmp) / "lines.csv"
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=header)
            writer.writeheader()
            writer.writerows(rows)
        cls.run_ = BuildRun(cls._tmp, lines=(path,))
        cls.base = BuildRun(Path(cls._tmp) / "base")
        for run in (cls.run_, cls.base):
            if run.proc.returncode != 0:
                raise AssertionError(run.proc.stdout + run.proc.stderr)
        read = lambda run: json.loads(gzip.decompress((run.out / "finance" / "sales_item_days.json.gz").read_bytes()))  # noqa: E731
        cls.item_days, cls.base_days = read(cls.run_), read(cls.base)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_t9_shopify_group_has_no_fees_and_both_margins_agree(self):
        new, old = run_node([{"fn": "groups", "itemDays": self.item_days, "month": "2026-11"},
                             {"fn": "groups", "itemDays": self.base_days, "month": "2026-11"}])
        rows = {r["key"]: r["totals"] for r in new["rows"]}
        before = {r["key"]: r["totals"] for r in old["rows"]}
        shop = rows["shopify"]
        self.assertEqual(shop["fees"], 0)
        self.assertEqual(shop["marginAfterFees"], shop["marginBeforeFees"])
        self.assertEqual((shop["sales"], shop["cost"]), (before["shopify"]["sales"], before["shopify"]["cost"]),
                         "shipping is not a sale")
        self.assertEqual(rows["esales"], before["esales"], "marketplace figures do not move")
        self.assertEqual(new["total"]["totals"]["fees"], old["total"]["totals"]["fees"])

    def test_t9_files_still_reconcile_with_the_feed(self):
        out = run_node([{"fn": "reconcile", "itemDays": self.item_days, "feed": self.run_.feed}])[0]
        self.assertIs(out, True, out)


if __name__ == "__main__":
    unittest.main()
