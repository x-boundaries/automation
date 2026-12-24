"""Offline tests for the Hub Buying page's data logic (#246 lane H4): the L8 adjustment rule, stock by
size and the order suggestion in dashboards/sales_margin_desk/buying_tools.js.

Node runs the real module over fake data only (tests/fixtures/buying_tools.fake.fixture plus small fake
ledgers). As in the L3 tests, the stock state is never hand-written: the real writer
(scripts/autocount_stock_analysis.py) builds it, including the L8 fields (zero_intervals_ex_adjust,
adjust_days, adjust_units) from fake adjustment rows through build_adjustments, so the rule is tested on
what the writer really produces. Expected figures are hand sums or summed independently in Python.

No Google Drive, Claude, AutoCount or network access. A missing Node runtime fails the tests.
"""

import copy
import json
import math
import subprocess
import sys
import unittest
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from scripts import autocount_stock_analysis as writer  # noqa: E402
import test_sales_margin_desk_buying_tools as l3  # noqa: E402

MODULE = l3.MODULE
AC1_MAY_READ_LOW = "AC1 may not cover every channel or location, so an AC1 base may read low: compare it with the AC2 seasons on Sizes and colours."

# Node driver: {raw, calls}; each call parses the files, applies the L8 rule unless told not to, and runs one tool.
DRIVER = r"""
const B = require(process.argv[1]);
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', () => {
  const job = JSON.parse(input);
  const out = job.calls.map((c) => {
    try {
      const raw = Object.assign({}, job.raw, c.raw || {});
      const model = raw.item_days ? B.parseItemDays(raw.item_days) : null;
      const index = raw.index ? B.parseItemIndex(raw.index) : null;
      let state = raw.state ? B.parseStockState(raw.state) : null;
      if (state && !c.noRule) state = B.applyAdjustRule(state, model, c.rule || {});
      const po = raw.purchasing && !c.noPo ? B.parsePurchasing(raw.purchasing) : null;
      const ac1 = raw.ac1 ? B.parseAc1(raw.ac1) : null;
      const o = c.opts || {};
      if (c.fn === 'state') return { trusted: state.trusted, heavy: state.heavyRows, applied: state.adjustRuleApplied,
        rows: Object.keys(state.byItem).map((k) => state.byItem[k].map((r) => ({ item: k, pool: r.pool, heavy: r.adjustHeavy, intervals: r.intervals.map((iv) => iv.map(B.dayIso)) }))).flat() };
      if (c.fn === 'speed') return B.salesClearSpeed(model, index, state, po, o);
      if (c.fn === 'split') return B.sizeSplit(model, ac1, index, state, o);
      if (c.fn === 'stock') return B.stockBySize(model, index, state, po, o);
      if (c.fn === 'order') return B.orderSuggestion(model, ac1, index, state, po, o);
      if (c.fn === 'draft') { const r = B.orderSuggestion(model, ac1, index, state, po, o); return { text: B.orderDraftText(r, c.title) }; }
      if (c.fn === 'targets') return B.targetSeasons(model, o);
      return { error: 'unknown call' };
    } catch (e) { return { error: e.code || String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def run_node(raw, calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE)], input=json.dumps({"raw": raw, "calls": calls}),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


def build_state_adj(item_days, ledger, remove_kinds=("stock_take", "correction")):
    """The stock state the real writer makes with analysis.adjustments on (out_only). Ledger moves whose
    kind starts with "ADJ:" are adjustments of that kind (ADJ:correction, ADJ:stock_take): they stay in
    the ledger (real closes) and go to build_adjustments as the adjustment read's rows."""
    moves, received, adj_rows = {}, {}, []

    def add(day, code, loc, qty):
        key = (code, "PCS", loc)
        moves.setdefault(day, {})[key] = moves.setdefault(day, {}).get(key, Decimal(0)) + Decimal(qty)

    for iso, code, loc, qty, kind in ledger["moves"]:
        add(date.fromisoformat(iso), code, loc, qty)
        if kind == "GR":
            key = (code, loc, iso[:7])
            received[key] = received.get(key, Decimal(0)) + Decimal(qty)
        if kind.startswith("ADJ:"):
            adj_rows.append({"AdjustKind": kind[4:], "LedgerRows": 1, "ItemCode": code, "Location": loc, "DocDay": date.fromisoformat(iso),
                             "Qty": qty, "QtyIn": max(qty, 0), "QtyOut": max(-qty, 0)})
    f = {k: i for i, k in enumerate(item_days["row_fields"])}
    names = [c["name"] for c in item_days["channels"]]
    codes = [r[item_days["item_fields"].index("code")] for r in item_days["items"]]
    for r in item_days["rows"]:
        loc = ledger["sale_locations"].get(names[r[f["channel"]]])
        if loc:
            add(l3.iso_day(item_days["data_from"], r[f["day"]]), codes[r[f["item"]]], loc, -r[f["units"]])
    day0, close, golive = (date.fromisoformat(ledger[k]) for k in ("day0", "close", "golive"))
    pools = ledger["pools"]
    state = writer.walk_groups(moves, close, pools, snapshot_day=golive)
    cfg = {"golive_day": ledger["golive"], "adjustments": {"remove_kinds": list(remove_kinds), "remove_direction": "out_only"}}
    removed, moved, counts = writer.build_adjustments(adj_rows, cfg, lambda c: False, lambda c: False, close)
    first_days = {key: st["first_stock_day"] for key, st in state.items()}
    ex_state = writer.walk_groups(writer.merged_moves(moves, removed), close, pools, first_days=first_days)
    ex = {"state": ex_state, "adjust": writer.adjust_by_pool(moved, pools), "remove_kinds": counts["remove_kinds"],
          "remove_direction": counts["remove_direction"]}
    header = {"job": "fake", "run_id": "fake", "as_of_local": ledger["close"] + "T23:59:00+08:00",
              "timezone": "Asia/Singapore", "built_from_close_day": close.isoformat()}
    payload = writer.stock_state_payload(state, writer.received_by_pool(received, pools), pools, header, day0, close, ex=ex)
    return json.loads(json.dumps(payload))


def adj_raw(base, sales, ledger_moves, close="2026-11-30"):
    """small_raw with the L8 fields: [(iso day, item, units)] marketplace sales and a fake ledger."""
    raw = l3.small_raw(base, sales, [m for m in ledger_moves if not m[4].startswith("ADJ:")], close)
    ledger = dict(raw["stock_ledger"], moves=ledger_moves, close=close)
    raw["state"] = build_state_adj(raw["item_days"], ledger)
    return raw


def by_key(rows):
    return {r["key"]: r for r in rows}


class AdjustRuleTests(unittest.TestCase):
    """#441 G2 LATER 1: the Hub reader must not use the closes without adjustments for every row."""

    @classmethod
    def setUpClass(cls):
        cls.base = l3.load_fixture()
        # WRITE-OFF: 30 in, 5 sold in Aug, a 20-unit write-off on 13 Oct (5 left), the last 5 sold by
        # 20 Oct. Real closes: out from 20 Oct. Without the write-off the close stays at 20: never out.
        # 20 >= 10% of (10 sold + 20 received): the real closes are used.
        # BLIP: 300 in, 280 sold in Aug, a stock take takes 20 out on 1 Sep and puts it back on 3 Sep.
        # 20 < 10% of (280 + 300): the closes without the stock take are used (no zero days).
        cls.raw = adj_raw(cls.base, [
            ("2026-08-05", "FKA100-RED-S", 5), ("2026-10-15", "FKA100-RED-S", 3), ("2026-10-20", "FKA100-RED-S", 2),
            ("2026-08-10", "FKC300-GRN-L", 280), ("2026-09-20", "FKC300-GRN-L", 5),
        ], [
            ("2026-08-01", "FKA100-RED-S", "ES1", 10, "GR"), ("2026-08-02", "FKA100-RED-S", "ES1", 20, "GR"),
            ("2026-10-13", "FKA100-RED-S", "ES1", -20, "ADJ:correction"),
            ("2026-08-01", "FKC300-GRN-L", "ES1", 300, "GR"),
            ("2026-09-01", "FKC300-GRN-L", "ES1", -20, "ADJ:stock_take"), ("2026-09-03", "FKC300-GRN-L", "ES1", 20, "ADJ:stock_take"),
        ])

    def speed(self, raw=None, **call):
        out = run_node(raw or self.raw, [dict({"fn": "speed", "opts": {"level": "item", "channels": ["marketplace"]}}, **call)])[0]
        self.assertNotIn("error", out, out)
        return out

    def test_the_writer_wrote_the_l8_fields(self):
        st = self.raw["state"]
        self.assertEqual(st["fields"][-3:], ["zero_intervals_ex_adjust", "adjust_days", "adjust_units"])
        f = {k: i for i, k in enumerate(st["fields"])}
        units = {st["items"][r[f["item"]]]: r[f["adjust_units"]] for r in st["rows"]}
        self.assertEqual(units["FKA100-RED-S"], 20)
        self.assertEqual(units["FKC300-GRN-L"], 20)   # out_only: the units out of the stock take

    def test_a_big_write_off_uses_the_real_closes_and_is_flagged(self):
        out = self.speed()
        r = by_key(out["rows"])["FKA100-RED-S"]
        self.assertEqual(r["soldOutOn"], "2026-10-20")
        self.assertIn("check_adjustments", r["flags"])
        self.assertEqual(r["outDays"], 41)   # 21 Oct - 30 Nov
        self.assertIn("1 stock row: manual adjustments moved 10% or more of the units sold plus received, so its days in stock use the real closes (adjustments included), flagged check adjustments.", out["notes"])
        # The old reader (ex closes for every row) hid this sell-out: a share no row reaches shows it.
        old = by_key(self.speed(rule={"adjustShare": 1000})["rows"])["FKA100-RED-S"]
        self.assertIsNone(old["soldOutOn"])
        self.assertEqual(old["outDays"], 0)
        self.assertNotIn("check_adjustments", old["flags"])

    def test_a_small_stock_take_blip_uses_the_closes_without_adjustments(self):
        r = by_key(self.speed()["rows"])["FKC300-GRN-L"]
        self.assertEqual(r["outDays"], 0)
        self.assertNotIn("check_adjustments", r["flags"])
        # The real closes have the blip: 1 Sep sold out, 2 Sep out.
        raw = by_key(self.speed(rule={"adjustShare": 0})["rows"])["FKC300-GRN-L"]
        self.assertEqual(raw["outDays"], 1)
        self.assertIn("check_adjustments", raw["flags"])

    def test_the_rule_rolls_up_to_the_style(self):
        out = self.speed(opts={"level": "style", "channels": ["marketplace"]})
        self.assertIn("check_adjustments", by_key(out["rows"])["FAKEBRAND | FKA100"]["flags"])
        self.assertNotIn("check_adjustments", by_key(out["rows"])["FAKEBRAND | FKC300"]["flags"])

    def test_ten_percent_is_the_boundary(self):
        # 100 received, 80 sold: 18 moved is exactly 10% of 180 (heavy); 17 is under.
        for moved, heavy in ((18, True), (17, False)):
            raw = adj_raw(self.base, [("2026-08-10", "FKA100-RED-S", 80)], [
                ("2026-08-01", "FKA100-RED-S", "ES1", 100, "GR"),
                ("2026-09-01", "FKA100-RED-S", "ES1", -moved, "ADJ:correction")])
            st = run_node(raw, [{"fn": "state"}])[0]
            rows = [r for r in st["rows"] if r["item"] == "FKA100-RED-S"]
            self.assertEqual([r["heavy"] for r in rows], [heavy], moved)

    def test_a_pool_no_channel_sells_from_counts_received_only(self):
        # Wholesale pool: nothing sells from it (channel "other" has no pool); 10 moved of 100 received.
        raw = adj_raw(self.base, [], [("2026-08-01", "FKB200-BLK-M", "WH1", 100, "GR"),
                                      ("2026-09-01", "FKB200-BLK-M", "WH1", -10, "ADJ:correction")])
        st = run_node(raw, [{"fn": "state"}])[0]
        self.assertEqual([(r["pool"], r["heavy"]) for r in st["rows"]], [("wholesale", True)])

    def test_no_tool_runs_before_the_rule_is_applied(self):
        calls = [{"fn": f, "noRule": True, "opts": {}} for f in ("speed", "split", "stock", "order")]
        self.assertEqual([o.get("error") for o in run_node(self.raw, calls)], ["adjust_rule_not_applied"] * 4)
        # The rule needs the sales lines.
        out = run_node(dict(self.raw, item_days=None), [{"fn": "state"}])[0]
        self.assertEqual(out.get("error"), "item_days_missing")

    def test_ex_intervals_without_adjust_units_are_refused(self):
        # G2 r1 L1: the 10% rule cannot check such a file, so it fails closed (never the ex intervals for all rows).
        raw = copy.deepcopy(self.raw)
        st = raw["state"]
        drop = [st["fields"].index(k) for k in ("adjust_units", "adjust_days")]
        st["fields"] = [k for i, k in enumerate(st["fields"]) if i not in drop]
        st["rows"] = [[v for i, v in enumerate(r) if i not in drop] for r in st["rows"]]
        out = run_node(raw, [{"fn": "state"}, {"fn": "state", "noRule": True}])
        self.assertEqual([o.get("error") for o in out], ["shape", "shape"])

    def test_a_file_without_the_l8_fields_is_read_as_before(self):
        raw = copy.deepcopy(self.base)
        raw["state"] = l3.build_state(raw["item_days"], raw["stock_ledger"])
        st = run_node(raw, [{"fn": "state"}, {"fn": "state", "noRule": True}])
        self.assertEqual(st[0], st[1])
        self.assertEqual((st[0]["trusted"], st[0]["heavy"], st[0]["applied"]), (False, 0, True))
        out = run_node(raw, [{"fn": "speed", "opts": {"channels": ["marketplace"]}, "noRule": True}])[0]
        self.assertIn("Days in stock come from stock balances, which include manual adjustments and stock takes.", out["notes"])


class StockAndOrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = l3.load_fixture()
        cls.raw["state"] = l3.build_state(cls.raw["item_days"], cls.raw["stock_ledger"])

    def call(self, *calls, raw=None):
        out = run_node(raw or self.raw, list(calls))
        for c, o in zip(calls, out):
            if isinstance(o, dict) and "error" in o and not c.get("expectError"):
                self.fail("call %s failed: %s" % (c, o["error"]))
        return out

    def order(self, opts=None, raw=None, **kw):
        return self.call(dict({"fn": "order", "opts": dict({"filter": {"brand": "FAKEBRAND"}}, **(opts or {}))}, **kw), raw=raw)[0]

    def sizes_now(self, pools=None):
        """Stock now and open PO units by size, summed in Python from the fake files."""
        attrs = l3.index_attrs(self.raw)
        all_pools = [p["id"] for p in self.raw["state"]["pools"]]
        stock, po = {}, {}
        for code, rows in l3.state_rows(self.raw, pools or all_pools).items():
            a = attrs.get(code)
            if not a or a["brand"] != "FAKEBRAND":
                continue
            stock[a["size"]] = stock.get(a["size"], 0) + sum(r["qty"] for r in rows)
        for code, units in l3.open_po(self.raw).items():
            a = attrs.get(code)
            if a and a["brand"] == "FAKEBRAND":
                po[a["size"]] = po.get(a["size"], 0) + units
        return stock, po

    def test_target_seasons_run_from_the_current_one(self):
        t = self.call({"fn": "targets"})[0]
        self.assertEqual(t, {"current": "26FW", "list": ["26FW", "27SS", "27FW", "28SS", "28FW"], "defaultTarget": "27SS"})

    def test_stock_by_size_totals_the_stock_file_and_the_open_pos(self):
        out = self.call({"fn": "stock", "opts": {"filter": {"brand": "FAKEBRAND"}}})[0]
        stock, po = self.sizes_now()
        self.assertEqual({r["key"]: r["stock"] for r in out["rows"] if r["stock"]}, {k: v for k, v in stock.items() if v})
        self.assertEqual({r["key"]: r["open"] for r in out["rows"] if r["open"]}, {k: v for k, v in po.items() if v})
        self.assertEqual(out["totals"]["stock"], sum(stock.values()))
        self.assertTrue(out["allPools"])
        # Picking a channel narrows stock to its pools; open POs stay company-wide.
        es = self.call({"fn": "stock", "opts": {"filter": {"brand": "FAKEBRAND"}, "channels": ["marketplace"]}})[0]
        self.assertEqual(es["pools"], ["esales"])
        self.assertEqual(es["totals"]["stock"], sum(self.sizes_now(["esales"])[0].values()))
        self.assertEqual(es["totals"]["open"], out["totals"]["open"])

    def test_ac1_base_size_split_sums_to_100_and_need_per_size(self):
        # Target 27SS: base 26SS, held by AC1 only (AC2 starts in August 2026). FAKEBRAND sold in AC1
        # Feb-Jul 2026: S 15 (RED-S), M 15 (RED-M), L 30 + 0 (GRN-L) = 60.
        out = self.order({"target": "27SS"})
        self.assertTrue(out["available"])
        self.assertEqual(out["label"], "Suggestion")
        self.assertEqual((out["base"]["season"], out["base"]["source"], out["base"]["soldUnits"], out["base"]["units"]), ("26SS", "AC1", 60, 60))
        split = {r["key"]: r["pct"] for r in self.call({"fn": "split", "opts": {"filter": {"brand": "FAKEBRAND"}}})[0]["rows"]}
        rows = by_key(out["rows"])
        self.assertEqual({k: r["pct"] for k, r in rows.items() if r["pct"]}, split)
        self.assertEqual(round(sum(r["pct"] for r in out["rows"]), 1), 100.0)
        self.assertEqual(out["totals"]["pct"], 100.0)
        stock, po = self.sizes_now()
        need_total = 0
        for k, r in rows.items():
            demand = 60 * split.get(k, 0) / 100
            self.assertAlmostEqual(r["demand"], demand, places=9)
            self.assertEqual((r["stock"], r["open"]), (stock.get(k, 0), po.get(k, 0)), k)
            self.assertEqual(r["need"], max(0, round(demand - stock.get(k, 0) - po.get(k, 0))), k)
            need_total += r["need"]
        self.assertEqual(out["totals"]["need"], need_total)
        self.assertEqual(out["ageMonths"], 6)    # end of Jul 2026 to the start of Feb 2027
        self.assertTrue(any("no stock-out correction is possible" in n for n in out["notes"]))

    def test_the_suggestion_lists_its_inputs_and_assumptions(self):
        out = self.order({"target": "27SS", "growthPct": 10})
        names = [x["name"] for x in out["inputs"]]
        self.assertEqual(names, ["Target season", "Items", "Channels", "Base season", "Sold in the base season (actual)", "Base for a full season",
                                 "Growth", "Target demand", "Size split", "Stock now", "Open PO units", "Suggested order", "Base data age", "Data as of"])
        self.assertAlmostEqual(out["demand"], 66.0, places=9)
        vals = {x["name"]: x["value"] for x in out["inputs"]}
        self.assertEqual(vals["Target demand"], "66 units = base x 1.10")
        self.assertTrue(vals["Growth"].startswith("+10%"))
        self.assertTrue(vals["Size split"].startswith("Suggestion."))
        self.assertTrue(any("18 months" in a for a in out["assumptions"]))

    def test_ac2_base_is_corrected_for_days_out_of_stock(self):
        # Target 27FW: base 26FW, running (1 Aug - 30 Nov = 122 of 184 days). RED-S: in stock 1-10 Aug,
        # sold 20 then out: 20 / 10 days x 184. RED-M has no stock history: 6 / 122 days held x 184.
        raw = l3.small_raw(self.raw, [("2026-08-01", "FKA100-RED-S", 10), ("2026-08-10", "FKA100-RED-S", 10), ("2026-09-01", "FKA100-RED-M", 6)],
                           [("2026-08-01", "FKA100-RED-S", "ES1", 20, "GR")])
        raw["index"] = self.raw["index"]
        out = self.order({"target": "27FW", "channels": ["marketplace"]}, raw=raw)
        b = out["base"]
        self.assertEqual((b["season"], b["source"], b["running"], b["heldDays"], b["seasonDays"]), ("26FW", "AC2", True, 122, 184))
        self.assertEqual((b["corrected"], b["scaled"], b["soldUnits"]), (1, 1, 26))
        self.assertAlmostEqual(b["units"], 20 / 10 * 184 + 6 / 122 * 184, places=6)
        self.assertTrue(any("still running" in n for n in out["notes"]))
        self.assertTrue(any("inside the usual 18-month" in n for n in out["notes"]))

    def test_no_purchasing_file_means_no_need_is_worked_out(self):
        out = self.order({"target": "27SS"}, noPo=True)
        self.assertTrue(out["available"])
        self.assertTrue(all(r["need"] is None and r["open"] is None for r in out["rows"]))
        self.assertIsNone(out["totals"]["need"])
        self.assertIn("Open PO units are not available, so the need per size is not worked out.", out["notes"])

    def test_no_base_season_says_so(self):
        out = self.order({"target": "27SS"}, raw=dict(self.raw, ac1=None))
        self.assertFalse(out["available"])
        self.assertIn("No base season with data for 27SS", out["reason"])
        self.assertEqual(out["rows"], [])

    def test_bad_target_or_growth_is_refused(self):
        out = self.call({"fn": "order", "opts": {"target": "26SS"}, "expectError": True},
                        {"fn": "order", "opts": {"target": "27XX"}, "expectError": True},
                        {"fn": "order", "opts": {"target": "27SS", "growthPct": "lots"}, "expectError": True},
                        {"fn": "order", "opts": {"target": "27SS", "growthPct": -101}, "expectError": True})
        self.assertEqual([o["error"] for o in out], ["target_past", "season", "growth", "growth"])

    def test_ac1_base_says_it_may_read_low_at_every_channel_pick(self):
        # Owner UAT 11 Dec 2026 (#246): AC1 may not cover every channel or location, so an AC1 base may read
        # low. The note shows at every channel pick; the old "the need may read high" claim is gone.
        for channels in (None, ["marketplace"], ["mg_pos", "jbm_pos"], ["other"]):
            out = self.order({"target": "27SS", "channels": channels})
            self.assertEqual(out["base"]["source"], "AC1", channels)
            self.assertIn(AC1_MAY_READ_LOW, out["notes"], channels)
            self.assertFalse(any("may read high" in n for n in out["notes"]), channels)
        # An AC2 base carries no AC1 note.
        ac2 = self.order({"target": "27FW"})
        self.assertEqual(ac2["base"]["source"], "AC2")
        self.assertNotIn(AC1_MAY_READ_LOW, ac2["notes"])

    def test_ac1_base_with_one_channel_says_it_cannot_be_split(self):
        out = self.order({"target": "27SS", "channels": ["marketplace"]})
        self.assertIn("AC1 cannot be split by channel, so the base is AC1's whole total although marketplace is picked.", out["notes"])
        self.assertFalse(any("AC1 cannot be split by channel" in n for n in self.order({"target": "27SS"})["notes"]))
        # G2 r1 L3: company-wide open POs against one channel's demand may read low; said so.
        self.assertIn("Open PO units are company-wide (a PO has no channel), so with marketplace picked they may cover other channels too and the need may read low.", out["notes"])
        self.assertFalse(any("may cover other channels" in n for n in self.order({"target": "27SS"})["notes"]))

    def test_a_channel_with_no_stock_pool_shows_stock_and_need_as_n_a(self):
        # G2 r1 M1: "other" (wholesale and the rest) sells from no pool. Stock now must not read 0 by omission
        # and the suggestion must not ignore the units on hand: both are n/a, with the reason.
        everything = self.order({"target": "27SS"})
        self.assertGreater(everything["totals"]["stock"], 0)
        st = self.call({"fn": "stock", "opts": {"filter": {"brand": "FAKEBRAND"}, "channels": ["other"]}})[0]
        self.assertEqual((st["stockCounted"], st["pools"], st["noPoolChannels"]), (False, [], ["other"]))
        self.assertIsNone(st["totals"]["stock"])
        self.assertTrue(st["rows"] and all(r["stock"] is None for r in st["rows"]))
        self.assertEqual(st["totals"]["open"], everything["totals"]["open"])     # open POs stay company-wide
        self.assertTrue(st["notes"][0].startswith("Stock now is not counted (n/a): other sells from no stock pool"))
        out = self.order({"target": "27SS", "channels": ["other"]})
        self.assertTrue(out["available"])
        self.assertFalse(out["stockCounted"])
        self.assertIsNone(out["totals"]["stock"])
        self.assertIsNone(out["totals"]["need"])
        self.assertTrue(all(r["need"] is None and r["stock"] is None for r in out["rows"]))
        vals = {x["name"]: x["value"] for x in out["inputs"]}
        self.assertTrue(vals["Stock now"].startswith("not counted (n/a): other sells from no stock pool"))
        self.assertTrue(vals["Suggested order"].startswith("not worked out: Stock now is not counted"))
        self.assertEqual(out["totals"]["pct"], 100.0)
        # A pool-less channel picked with others: stock counts the others' pools and says so.
        mix = self.call({"fn": "stock", "opts": {"filter": {"brand": "FAKEBRAND"}, "channels": ["marketplace", "other"]}})[0]
        self.assertEqual((mix["stockCounted"], mix["pools"]), (True, ["esales"]))
        self.assertEqual(mix["totals"]["stock"], sum(self.sizes_now(["esales"])[0].values()))
        self.assertIn("other sells from no stock pool in the stock file, so stock now counts only the pools of the other picked channels.", mix["notes"])
        # The draft text carries n/a, never a blank or 0.
        text = self.call({"fn": "draft", "opts": {"target": "27SS", "filter": {"brand": "FAKEBRAND"}, "channels": ["other"]}, "title": "x"})[0]["text"]
        self.assertTrue(any(line.startswith("Total\t100.0\t60\tn/a\t") and line.endswith("\tn/a") for line in text.split("\n")), text)

    def test_one_size_items_get_one_row_with_the_whole_demand(self):
        # G2 r1 M2: no size anywhere, so no size split. The whole target demand is one "(no size)" row at
        # 100%, against all the stock and open PO units; never a 0 order with a 0.0% split.
        raw = copy.deepcopy(self.raw)
        f = raw["index"]["item_fields"]
        for it in raw["index"]["items"]:
            if it[f.index("brand")] == "FAKEBRAND":
                it[f.index("size")] = it[f.index("size_raw")] = ""
        everything = self.order({"target": "27SS"})
        out = self.order({"target": "27SS"}, raw=raw)
        self.assertEqual(out["split"]["from"], "none")
        self.assertEqual(len(out["rows"]), 1)
        r = out["rows"][0]
        self.assertEqual((r["key"], r["pct"], r["base"]), ("(no size)", 100, 60))
        self.assertAlmostEqual(r["demand"], 60, places=9)
        self.assertEqual((r["stock"], r["open"]), (everything["totals"]["stock"], everything["totals"]["open"]))
        self.assertEqual(r["need"], max(0, round(60 - r["stock"] - r["open"])))
        self.assertEqual((out["totals"]["pct"], out["totals"]["need"]), (100, r["need"]))
        self.assertTrue(any("one (no size) row for all of them" in n for n in out["notes"]))
        self.assertFalse(any("spread by the split" in n for n in out["notes"]))
        # With growth the one row carries the whole demand too.
        grown = self.order({"target": "27SS", "growthPct": 50}, raw=raw)
        self.assertAlmostEqual(grown["rows"][0]["demand"], 90, places=9)

    def why_zero(self, out):
        return [n for n in out["notes"] if n.startswith("Stock now (")]

    def first_growth(self, out):
        """The smallest whole growth % at which a size orders, summed independently: a size orders once
        base x (1 + g) x split - stock - open PO >= 0.5 (it then rounds to at least 1 unit)."""
        best = None
        for r in out["rows"]:
            if r["pct"] <= 0:
                continue
            g = ((r["stock"] + r["open"] + Fraction(1, 2)) / (Fraction(str(out["base"]["units"])) * Fraction(str(r["pct"])) / 100) - 1) * 100
            best = g if best is None else min(best, g)
        return None if best is None else math.ceil(best)

    def test_a_zero_order_says_why_and_the_growth_that_makes_an_order(self):
        # Owner UAT 11 Dec 2026 (#246): growth 10 left the order at 0 with no reason given. FAKEBRAND 27SS:
        # target demand 60 (66 at +10%) against stock 136 and open PO 40; every size is covered.
        stock, po = self.sizes_now()
        # One category, as the reason speaks for one kind of item: every fake item is a tee here.
        one = copy.deepcopy(self.raw)
        f = one["index"]["item_fields"].index("category")
        for it in one["index"]["items"]:
            it[f] = "FAKE TEES"
        for growth in (0, 10):
            out = self.order({"target": "27SS", "growthPct": growth}, raw=one)
            self.assertEqual((out["totals"]["need"], out["mix"]), (0, None))
            x = self.first_growth(out)
            self.assertEqual(x, 30)     # size S: (19 + 0 + 0.5) / (60 x 25%) - 1 = 30%
            self.assertEqual(self.why_zero(out), [
                "Stock now (%d units) and open PO units (%d) already cover the target demand (%d units) in every size, so the suggestion is 0. "
                "Growth raises the target demand; an order first appears at a growth of %d%% or more." % (sum(stock.values()), sum(po.values()), round(60 * (1 + growth / 100)), x)])
        # The threshold is exact: at 30% a size orders, at 29% none does.
        self.assertEqual(self.order({"target": "27SS", "growthPct": 29})["totals"]["need"], 0)
        at = self.order({"target": "27SS", "growthPct": 30})
        self.assertGreater(at["totals"]["need"], 0)
        self.assertEqual(self.why_zero(at), [])
        # One channel: the same note with that channel's stock.
        es = self.order({"target": "27SS", "channels": ["marketplace"]})
        self.assertEqual(es["totals"]["need"], 0)
        self.assertTrue(self.why_zero(es)[0].startswith("Stock now (%d units) and open PO units (%d)" % (sum(self.sizes_now(["esales"])[0].values()), sum(po.values()))))

    def test_a_zero_order_omits_the_growth_when_no_typed_growth_reaches_one(self):
        # Every size holds far more than 11 x its demand (the most growth the page takes is +1000%).
        raw = copy.deepcopy(self.raw)
        f = raw["index"]["item_fields"]
        codes = [it[f.index("code")] for it in raw["index"]["items"] if it[f.index("brand")] == "FAKEBRAND"]
        raw["stock_ledger"] = dict(raw["stock_ledger"], moves=raw["stock_ledger"]["moves"] + [["2026-11-01", c, "ES1", 100000, "GR"] for c in codes])
        raw["state"] = l3.build_state(raw["item_days"], raw["stock_ledger"])
        out = self.order({"target": "27SS"}, raw=raw)
        self.assertEqual(out["totals"]["need"], 0)
        self.assertGreater(self.first_growth(out), 1000)
        why = self.why_zero(out)
        self.assertEqual(len(why), 1)
        self.assertTrue(why[0].endswith("so the suggestion is 0. One category by itself can still need an order."), why[0])

    def test_no_why_zero_note_without_demand_or_without_a_worked_out_need(self):
        self.assertEqual(self.why_zero(self.order({"target": "27SS", "growthPct": -100})), [])   # demand 0
        self.assertEqual(self.why_zero(self.order({"target": "27SS"}, noPo=True)), [])           # need n/a
        self.assertEqual(self.why_zero(self.order({"target": "27SS", "channels": ["other"]})), [])  # stock n/a
        grown = self.order({"target": "27SS", "growthPct": 200})
        self.assertGreater(grown["totals"]["need"], 0)
        self.assertEqual(self.why_zero(grown), [])

    def two_brands(self):
        """Brand A sold 100 M and holds none; brand B sold 10 M and holds 500: together 0, A by itself 100."""
        raw = copy.deepcopy(self.raw)
        f = raw["index"]["item_fields"]
        for it in raw["index"]["items"]:
            if it[f.index("code")] == "FKB200-BLK-M":
                it[f.index("brand")] = "OTHERBRAND"
        raw["stock_ledger"] = dict(raw["stock_ledger"], moves=raw["stock_ledger"]["moves"] + [["2026-11-01", "FKB200-BLK-M", "ES1", 500, "GR"]])
        raw["state"] = l3.build_state(raw["item_days"], raw["stock_ledger"])
        return raw

    def test_brands_added_together_say_the_order_is_too_low(self):
        note = ("This is too low to order from: the stock and open POs of one brand are taken off the demand of another in the same size. "
                "Pick a brand, then a category or a style.")
        for opts in ({"filter": {}}, {"filter": {"gender": "MEN"}}, {"filter": {}, "growthPct": 300}):
            out = self.order(dict(opts, target="27SS"), raw=self.two_brands())
            self.assertEqual(out["mix"], {"of": "brands", "lead": "All brands together: %s units" % format(out["totals"]["need"], ","), "note": note}, opts)
            text = self.call({"fn": "draft", "opts": dict(opts, target="27SS"), "title": "All brands"}, raw=self.two_brands())[0]["text"].split("\n")
            self.assertEqual(text[1], out["mix"]["lead"] + ". " + note, "the copied draft says it before its first figure")
            self.assertFalse([n for n in out["notes"] if "in every size" in n], opts)
        zero = self.why_zero(self.order({"target": "27SS", "filter": {}}, raw=self.two_brands()))
        self.assertEqual(len(zero), 1)
        self.assertIn("all brands added together, leave nothing to order", zero[0])
        self.assertIn("so the suggestion is 0. One brand by itself can still need an order.", zero[0])
        self.assertRegex(zero[0], r"for all brands together an order first appears at a growth of \d+% or more\.$")

    def test_categories_of_one_brand_added_together_say_so_in_their_own_words(self):
        out = self.order({"target": "27SS"})
        self.assertEqual(out["mix"], {"of": "categories", "lead": "All categories together: 0 units", "note": "This can be too low to order from: the stock and open POs of one category are taken off "
                                      "the demand of another in the same size. Pick a category or a style."})
        self.assertIn("One category by itself can still need an order.", self.why_zero(out)[0])
        for picked in ({"brand": "FAKEBRAND", "category": "FAKE TEES"}, {"brand": "FAKEBRAND", "style": "FKA100"}, {"style": "FKA100"}):
            self.assertIsNone(self.order({"target": "27SS", "filter": picked})["mix"], picked)

    def test_only_what_sold_or_is_held_or_ordered_counts_as_mixed(self):
        # The jackets never sold, are not in stock and not on order: the tees stand alone.
        raw = copy.deepcopy(self.raw)
        raw["purchasing"]["po_rows"] = []
        for key, keep in (("rows", lambda r: raw["item_days"]["items"][r[2]][0] != "FKB200-BLK-M"),):
            raw["item_days"][key] = [r for r in raw["item_days"][key] if keep(r)]
        raw["stock_ledger"] = dict(raw["stock_ledger"], moves=[m for m in raw["stock_ledger"]["moves"] if m[1] != "FKB200-BLK-M"])
        raw["state"] = l3.build_state(raw["item_days"], raw["stock_ledger"])
        code = raw["ac1"]["items"].index("FKB200-BLK-M") if "FKB200-BLK-M" in raw["ac1"]["items"] else -1
        self.assertFalse([1 for i in raw["ac1"]["columns"]["item"] if i == code])
        self.assertIsNone(self.order({"target": "27SS"}, raw=raw)["mix"])
        self.assertIsNone(self.order({"target": "27SS"}, noPo=True)["mix"], "no order worked out, so nothing to warn about")

    def test_order_draft_text_carries_the_label_table_and_inputs(self):
        text = self.call({"fn": "draft", "opts": {"target": "27SS", "filter": {"brand": "FAKEBRAND"}}, "title": "FAKEBRAND"})[0]["text"]
        lines = text.split("\n")
        self.assertEqual(lines[0], "SUGGESTION (not an order): FAKEBRAND, target 27SS")
        self.assertIn("Size\tSplit %\tTarget demand\tStock now\tOpen PO\tSuggested units", lines)
        self.assertTrue(any(l.startswith("Total\t100.0\t60\t") for l in lines))
        self.assertIn("Inputs:", lines)
        self.assertIn("Assumptions:", lines)
        self.assertEqual(lines[-1], "The decision stays with the buyer.")


class PlacesCountedOnceTests(unittest.TestCase):
    """#292 row 84: the stock file's pools overlap (a shop is in its own pool, in the retail network and in the
    online pool), so adding pools up counted a place two or three times. The state here comes from the real
    writer over overlapping pools, and every expected figure is summed per place in Python."""

    POOLS = {"esales": ["ES1"], "outlets": ["OU1"], "retail_network": ["HQ1", "OU1", "ES1"], "shopify": ["OU1", "HQ1"], "wholesale": ["WH1"]}
    MOVES = [["2026-07-03", "FKA100-RED-S", "HQ1", 40, "OPEN"], ["2026-07-03", "FKA100-RED-S", "OU1", 7, "OPEN"],
             ["2026-08-03", "FKA100-RED-S", "HQ1", 20, "GR"], ["2026-08-05", "FKA100-RED-S", "HQ1", -25, "TR"],
             ["2026-08-05", "FKA100-RED-S", "ES1", 25, "TR"],
             ["2026-07-03", "FKA100-RED-M", "HQ1", 9, "OPEN"], ["2026-07-03", "FKA100-RED-M", "WH1", 6, "OPEN"],
             # Never stocked at ES1, yet sold there: the file has no esales row for it, only its share of the network.
             ["2026-07-03", "FKC300-GRN-L", "OU1", 12, "OPEN"]]
    SALES = [("2026-08-10", "FKA100-RED-S", 11), ("2026-08-12", "FKC300-GRN-L", 2), ("2026-09-01", "FKA100-RED-M", 1)]
    SHOPS = ["mg_pos", "jbm_pos"]
    # Picked channels -> the places they sell from. No channel sells from WH1.
    PICKS = [(None, "HQ1 OU1 ES1 WH1"), (SHOPS, "HQ1 OU1 ES1"), (["marketplace"], "ES1"), (["shopify"], "HQ1 OU1"),
             (["marketplace", "shopify"], "HQ1 OU1 ES1"), (["shopify"] + SHOPS, "HQ1 OU1 ES1")]

    @classmethod
    def setUpClass(cls):
        cls.raw = cls.overlapping(cls.POOLS)

    @classmethod
    def overlapping(cls, pools):
        base = l3.load_fixture()
        base["stock_ledger"]["pools"] = pools
        return l3.small_raw(base, cls.SALES, cls.MOVES)

    def one(self, fn, channels=None, raw=None, **opts):
        opts = dict(opts, **({"channels": channels} if channels else {}))
        return run_node(raw or self.raw, [{"fn": fn, "opts": opts}])[0]

    def at(self, places, kinds=None):
        """Units per item at the places: every move less the marketplace sales (at ES1), or only some move kinds."""
        out = {}
        for _day, code, place, qty, kind in self.MOVES:
            if place in places.split() and (kinds is None or kind in kinds):
                out[code] = out.get(code, 0) + qty
        for _day, code, units in self.SALES:
            if kinds is None and "ES1" in places.split():
                out[code] = out.get(code, 0) - units
        return out

    def test_stock_now_counts_each_place_once_for_every_pick_of_channels(self):
        for channels, places in self.PICKS:
            want = self.at(places)
            stock = self.one("stock", channels, by="item")
            self.assertEqual({r["key"]: r["stock"] for r in stock["rows"] if r["stock"]}, {k: v for k, v in want.items() if v and self.has_row(k, places)}, channels)
            self.assertEqual(stock["totals"]["stock"], sum(v for k, v in want.items() if self.has_row(k, places)), channels)
            self.assertEqual(stock["places"], sorted(places.split()), channels)
            # Clear speed: the same, but with all channels it leaves out WH1, which no channel sells from.
            shown = places.replace(" WH1", "")
            speed = self.one("speed", channels, level="item")
            want = {k: v for k, v in self.at(shown).items() if self.has_row(k, shown)}
            self.assertEqual({r["key"]: r["qtyNow"] for r in speed["rows"] if r["qtyNow"]}, {k: v for k, v in want.items() if v}, channels)
            self.assertEqual(speed["totals"]["qtyNow"], sum(want.values()), channels)
            self.assertEqual(speed["places"], sorted(shown.split()), channels)

    def has_row(self, code, places):
        """The writer leaves out an item that never held stock or received any in a group."""
        return any(m[1] == code and m[2] in places.split() and m[3] > 0 for m in self.MOVES)

    def test_sell_through_is_all_sales_over_each_place_once_whatever_is_picked(self):
        base = self.at("HQ1 OU1 ES1 WH1", ("OPEN", "GR"))
        sold = {code: units for _day, code, units in self.SALES}
        self.assertEqual(base, {"FKA100-RED-S": 67, "FKA100-RED-M": 15, "FKC300-GRN-L": 12})
        for channels, _places in self.PICKS:
            out = self.one("speed", channels, level="item")
            for r in out["rows"]:
                k = r["key"]
                self.assertEqual(r["sellThrough"], {"sold": sold[k], "base": base[k], "pct": sold[k] / base[k]}, (channels, k))

    def test_the_suggested_order_takes_off_each_place_once(self):
        for channels, places in (self.PICKS[0], self.PICKS[4]):   # picks that sold in the base season
            stock = self.one("stock", channels)
            out = self.one("order", channels, target="27FW", growthPct=900)
            self.assertTrue(out["available"])
            self.assertEqual(out["totals"]["stock"], sum(self.at(places).values()))
            self.assertEqual({r["key"]: r["stock"] for r in out["rows"]}, dict({r["key"]: 0 for r in out["rows"]}, **{r["key"]: r["stock"] for r in stock["rows"]}))
            self.assertGreater(out["totals"]["need"], 0)
            for r in out["rows"]:
                self.assertEqual(r["need"], max(0, round(r["demand"] - r["stock"] - r["open"])), r["key"])
            value = {x["name"]: x["value"] for x in out["inputs"]}["Stock now"]
            self.assertIn("(" + ", ".join(sorted(places.split())) + ", each counted once)", value)

    def test_groups_that_cannot_cover_each_place_once_stop_the_figure(self):
        # HQ1 is in every group that is not wholesale, and no group holds just OU1: any sum counts HQ1 twice.
        raw = self.overlapping({"esales": ["ES1", "HQ1"], "shopify": ["HQ1", "OU1"], "outlets": ["HQ1", "OU1"], "retail_network": ["OU1", "HQ1"], "wholesale": ["WH1"]})
        for fn in ("speed", "stock", "order"):
            self.assertEqual(self.one(fn, raw=raw), {"error": "places_overlap"}, fn)
        # One group alone needs no adding up, so its own stock still shows.
        self.assertEqual(self.one("stock", ["shopify"], raw=raw)["totals"]["stock"], sum(self.at("HQ1 OU1").values()))
        # A group that does not say its places cannot be checked, so the file is refused.
        bad = json.loads(json.dumps(self.raw))
        del bad["state"]["pools"][0]["locations"]
        self.assertEqual(self.one("stock", raw=bad), {"error": "shape"})

    def test_the_notes_name_the_places_and_what_sell_through_counts(self):
        out = self.one("speed", self.SHOPS)
        notes = " ".join(out["notes"])
        self.assertNotIn("cancel out", notes)
        self.assertIn("Stock now = the close on 2026-11-30 at ES1, HQ1, OU1, each place counted once. Not in it, because no picked channel sells from there: WH1.", out["notes"])
        self.assertIn("Sell-through counts all channels and every place for the items listed; the channel you pick only decides which items are listed. It is units sold from 2026-08-01 to 2026-11-30 / (stock at go-live + goods received), each place counted once (ES1, HQ1, OU1, WH1).", out["notes"])
        self.assertTrue(self.one("stock")["notes"][0].startswith("Stock now = the close on 2026-11-30 at every place in the stock file (ES1, HQ1, OU1, WH1), each counted once;"))
        self.assertTrue(self.one("stock", ["shopify"])["notes"][0].startswith("Stock now = the close on 2026-11-30 at the places shopify sells from (HQ1, OU1), each counted once;"))


if __name__ == "__main__":
    unittest.main()
