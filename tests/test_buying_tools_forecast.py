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
import re
import subprocess
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from scripts import autocount_stock_analysis as writer  # noqa: E402
import test_sales_margin_desk_buying_tools as l3  # noqa: E402

MODULE = l3.MODULE
# The old AutoCount holds the two shops together and nothing else, so an order that starts from it (27SS) is worked out for
# this pick only (#292 row 136). An order that starts from the new book (27FW) is worked out for every pick.
SHOPS = ["mg_pos", "jbm_pos"]
SHOP_POOLS = ["retail_network", "outlets"]
SHOPS_ONLY = "This is the shops' order only, from their sales in %s. The online shops sell from the same stock and open orders, so all channels together may need more."


NOT_PROVEN = "This figure is worked out in a new way that still has to be checked against the sales of later weeks. Do not order from it yet."


def few_days(items, units, of, season="26FW"):
    """The line under an order from the new book, when some of its items had few days in stock."""
    return NOT_PROVEN + (" %s here %s in stock for 1 to 30 days in %s. %s %s of the %s units this order starts from, and that part can still be too high. Check %s first, in Base by style." %
            (("1 item", "was", season, "It is", units, of, "it") if items == 1 else ("%d items" % items, "were", season, "They are", units, of, "them")))


def picked_shops(opts):
    """The opts of an order, with both shops picked when it starts from the old AutoCount and names no channels."""
    return dict({"channels": SHOPS} if opts.get("target") == "27SS" else {}, **opts)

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
        cls.shops = cls.in_the_shops(cls.raw)

    @staticmethod
    def in_the_shops(raw, more=()):
        """The same files with the stock of the online place at a shop, so an order for the shops has stock to take off."""
        raw = copy.deepcopy(raw)
        ledger = raw["stock_ledger"]
        ledger["moves"] = [[d, c, "RN1" if loc == "ES1" else loc, q, k] for d, c, loc, q, k in ledger["moves"] + list(more)]
        ledger["sale_locations"]["marketplace"] = "RN1"
        raw["state"] = l3.build_state(raw["item_days"], ledger)
        return raw

    def call(self, *calls, raw=None):
        out = run_node(raw or self.raw, list(calls))
        for c, o in zip(calls, out):
            if isinstance(o, dict) and "error" in o and not c.get("expectError"):
                self.fail("call %s failed: %s" % (c, o["error"]))
        return out

    def order(self, opts=None, raw=None, **kw):
        return self.call(dict({"fn": "order", "opts": picked_shops(dict({"filter": {"brand": "FAKEBRAND"}}, **(opts or {})))}, **kw), raw=raw or self.shops)[0]

    def sizes_now(self, pools=None, raw=None):
        """Stock now and open PO units by size, summed in Python from the fake files."""
        raw = raw or self.raw
        attrs = l3.index_attrs(raw)
        all_pools = [p["id"] for p in raw["state"]["pools"]]
        stock, po = {}, {}
        for code, rows in l3.state_rows(raw, pools or all_pools).items():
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
        # Colour by colour. Red FKA100 sold 30, shared over S and M as its style sold in its last three seasons with
        # sales (weights 3, 2, 1); green FKC300 sold 30, all L.
        split = {r["key"]: r["pct"] for r in self.call({"fn": "split", "opts": {"filter": {"brand": "FAKEBRAND", "style": "FKA100"}}})[0]["rows"]}
        demand = {"S": 30 * split["S"] / 100, "M": 30 * split["M"] / 100, "L": 30}
        rows = by_key(out["rows"])
        self.assertEqual(round(sum(r["pct"] for r in out["rows"]), 1), 100.0)
        self.assertEqual(out["totals"]["pct"], 100.0)
        stock, po = self.sizes_now(SHOP_POOLS, self.shops)
        self.assertGreater(sum(stock.values()), 0)
        for k, r in rows.items():
            self.assertAlmostEqual(r["demand"], demand.get(k, 0), places=9)
            self.assertAlmostEqual(r["pct"], demand.get(k, 0) / 60 * 100, delta=0.1)
            self.assertEqual((r["stock"], r["open"]), (stock.get(k, 0), po.get(k, 0)), k)
        self.assertEqual(out["totals"]["need"], sum(r["need"] for r in out["rows"]))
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
        out = self.order({"target": "27SS"}, raw=dict(self.shops, ac1=None))
        self.assertFalse(out["available"])
        self.assertIn("No base season with data for 27SS", out["reason"])
        self.assertEqual(out["rows"], [])

    def test_bad_target_or_growth_is_refused(self):
        out = self.call({"fn": "order", "opts": {"target": "26SS"}, "expectError": True},
                        {"fn": "order", "opts": {"target": "27XX"}, "expectError": True},
                        {"fn": "order", "opts": {"target": "27SS", "growthPct": "lots"}, "expectError": True},
                        {"fn": "order", "opts": {"target": "27SS", "growthPct": -101}, "expectError": True})
        self.assertEqual([o["error"] for o in out], ["target_past", "season", "growth", "growth"])

    # What each pick says when the season it would start from is held for the shops only.
    NO_CHANNEL = "No order figure for %s with this channel pick. It would start from the sales of 26SS (Feb to Jul 2026), and for those months we hold the shops only. " \
                 "Shopee, Lazada, Shopify and wholesale are held from August 2026. Pick Both stores to see what the shops need."
    ONE_SHOP = "No order figure for one shop. The sales of 26SS (Feb to Jul 2026) are held for the two shops together. Pick Both stores."
    # The page's seven channel picks, and two that only Ask Claude can make.
    PICKS = [(None, "channel"), (["marketplace"], "channel"), (["shopify"], "channel"), (SHOPS, None), (["mg_pos"], "shop"), (["jbm_pos"], "shop"), (["other"], "channel"),
             (["marketplace"] + SHOPS, "channel"), (SHOPS[::-1], None)]

    def test_an_order_from_the_old_book_is_for_both_stores_only(self):
        # #292 row 136: the old AutoCount holds the two shops together. Any other pick got the shops' figure as its own.
        for channels, why in self.PICKS:
            out = self.order({"target": "27SS", "channels": channels})
            self.assertEqual(out["available"], why is None, channels)
            if why:
                self.assertEqual(out["reason"], self.ONE_SHOP if why == "shop" else self.NO_CHANNEL % "27SS", channels)
                self.assertEqual((out["rows"], out["styles"], out["inputs"], out["notes"], "totals" in out, "demand" in out), ([], [], [], [], False, False), channels)
            else:
                self.assertEqual((out["base"]["season"], out["base"]["source"], out["baseNote"]), ("26SS", "AC1", SHOPS_ONLY % "26SS"), channels)
                self.assertEqual(out["notes"].count(SHOPS_ONLY % "26SS"), 1, channels)
                self.assertEqual({i["name"]: i["value"] for i in out["inputs"]}["Channels"], "both stores together (the old AutoCount holds the shops only)", channels)
        # A season of autumn runs over the new year; the current season is worked out the same way.
        now = self.order({"target": "26FW", "channels": None}, raw=self.whole_autumn())
        self.assertIn("It would start from the sales of 25FW (Aug 2025 to Jan 2026), and", now["reason"])

    def whole_autumn(self):
        """The old book without its gap in 25FW."""
        ac1 = copy.deepcopy(self.shops["ac1"])
        ac1["months"], ac1["gaps"] = ac1["months"] + ac1["gaps"], []
        return dict(self.shops, ac1=ac1)

    def held_to(self, close):
        """The files as they are on a later day: one item sold online every month, and the stock file up to that day."""
        months = ["2026-%02d-05" % m for m in (8, 9, 10, 11, 12)] + ["2027-%02d-05" % m for m in (1, 2, 3, 4, 5)]
        return l3.small_raw(self.raw, [(d, "FKA100-RED-S", 4) for d in months if d <= close], [["2026-07-03", "FKA100-RED-S", "ES1", 500, "OPEN"]], close)

    def test_the_new_book_takes_over_on_the_day_the_page_names(self):
        # 27SS has 181 days, so the new book holds half of them on 2 May 2027. Nothing has to be switched.
        ready = " From about 2 May 2027 this page gives 28SS for every channel by itself."
        today = self.order({"target": "28SS", "channels": None})
        self.assertEqual(today.get("reason"), self.NO_CHANNEL % "28SS" + ready)
        self.assertEqual(self.order({"target": "28SS", "channels": ["jbm_pos"]})["reason"], self.ONE_SHOP + ready)
        before, after = self.held_to("2027-05-01"), self.held_to("2027-05-02")
        for channels in (None, ["marketplace"]):
            self.assertEqual(self.order({"target": "28SS", "channels": channels}, raw=before)["reason"], self.NO_CHANNEL % "28SS" + ready, channels)
            out = self.order({"target": "28SS", "channels": channels}, raw=after)
            self.assertTrue(out["available"], out.get("reason"))
            self.assertEqual((out["base"]["season"], out["base"]["source"], out["base"]["running"], out["base"]["heldDays"]), ("27SS", "AC2", True, 91), channels)
        stores = [self.order({"target": "28SS", "channels": SHOPS}, raw=raw)["base"] for raw in (before, after)]
        self.assertEqual([(b["season"], b["source"]) for b in stores], [("26SS", "AC1"), ("27SS", "AC2")])
        # 29SS can start from 28SS or from 27SS. The page names the day of 27SS, which comes a year sooner.
        for raw in (None, before):
            for channels, why in ((None, self.NO_CHANNEL % "29SS"), (["marketplace"], self.NO_CHANNEL % "29SS"), (["jbm_pos"], self.ONE_SHOP)):
                self.assertEqual(self.order({"target": "29SS", "channels": channels}, raw=raw)["reason"], why + ready.replace("28SS", "29SS"), channels)
        base = self.order({"target": "29SS", "channels": None}, raw=after)["base"]
        self.assertEqual((base["season"], base["source"], base["heldDays"]), ("27SS", "AC2", 91))
        # The season that 27SS starts from is over, so it never gets a figure for every channel and no day is named.
        for raw in (None, self.held_to("2026-09-30")):
            self.assertNotIn("From about", self.order({"target": "27SS", "channels": None}, raw=raw)["reason"])

    def test_no_day_is_promised_to_wholesale_while_it_has_no_stock_place(self):
        # Without a stock place its order stays n/a, also when the new book holds enough. Row 138 of #292 links one.
        before, after = self.held_to("2027-05-01"), self.held_to("2027-05-02")
        for target in ("28SS", "29SS"):
            for raw in (None, before):
                self.assertEqual(self.order({"target": target, "channels": ["other"]}, raw=raw)["reason"], self.NO_CHANNEL % target, target)
            out = self.order({"target": target, "channels": ["other"]}, raw=after)
            self.assertEqual((out["available"], out["stockCounted"], out["totals"]["need"]), (True, False, None), target)
        # Picked with a channel that has a stock place, there will be an order, so the day is named.
        self.assertIn(" From about 2 May 2027 ", self.order({"target": "28SS", "channels": ["marketplace", "other"]}, raw=before)["reason"])

    def test_july_in_the_new_book_does_not_move_an_order_that_starts_from_the_old_one(self):
        # Both books hold July 2026. A season comes from one book, so those rows are never counted on top.
        raw = copy.deepcopy(self.shops)
        d = raw["item_days"]
        day = d["row_fields"].index("day")
        d["data_from"] = "2026-07-03"
        d["rows"] = [[v + 29 if i == day else v for i, v in enumerate(r)] for r in d["rows"]]
        plain = self.order({"target": "27SS"}, raw=raw)
        mg = [c["name"] for c in d["channels"]].index("mg_pos")
        d["rows"] = [[10, mg] + r[2:] for r in d["rows"][:5]] + d["rows"]
        out = self.order({"target": "27SS"}, raw=raw)
        self.assertEqual((out["base"], out["totals"], out["rows"]), (plain["base"], plain["totals"], plain["rows"]))
        self.assertEqual(out["base"]["source"], "AC1")

    def test_nothing_says_that_the_old_book_is_not_understood(self):
        # It is proven now, so the words claim it: no "looks like", no "unknown", no "cannot be split by channel".
        said = json.dumps([self.order({"target": "27SS"})] + self.call({"fn": "split"}, {"fn": "draft", "opts": {"target": "27SS", "channels": SHOPS}, "title": "x"}, raw=self.shops))
        self.assertNotRegex(said, "(?i)looks? like|channel mix|cannot be split")
        self.assertIn("no stock data before go-live; the shops only", said)

    def test_the_shops_only_line_names_the_season_the_order_starts_from(self):
        ac1 = json.loads(json.dumps(self.shops["ac1"]))
        ac1["months"] = ["%d%s" % (int(m[:4]) - 1, m[4:]) for m in ac1["months"]]
        for k in ("gaps", "partial_months"):
            ac1[k] = ["%d%s" % (int(m[:4]) - 1, m[4:]) for m in ac1.get(k, [])]
        out = self.order({"target": "27SS"}, raw=dict(self.shops, ac1=ac1))
        self.assertEqual((out["base"]["season"], out["base"]["source"]), ("25SS", "AC1"))
        self.assertEqual(out["baseNote"], SHOPS_ONLY % "25SS")

    def test_the_copied_draft_says_shops_only_too(self):
        text = self.call({"fn": "draft", "opts": {"target": "27SS", "channels": SHOPS, "filter": {"brand": "FAKEBRAND"}}, "title": "x"}, raw=self.shops)[0]["text"]
        self.assertEqual((text.split("\n")[1], text.count(SHOPS_ONLY % "26SS")), (SHOPS_ONLY % "26SS", 1), "before its first figure, once")
        self.assertIn("- Channels: both stores together (the old AutoCount holds the shops only)", text.split("\n"))
        self.assertNotIn("- Channels: all channels", text)
        self.assertEqual(self.call({"fn": "draft", "opts": {"target": "27SS"}, "title": "x"})[0]["text"], "", "no figure, so no draft")

    def test_a_channel_pick_says_that_open_orders_are_for_the_whole_company(self):
        # G2 r1 L3: company-wide open POs against one channel's demand may read low; said so.
        self.assertIn("Open PO units are company-wide (a PO has no channel), so with marketplace picked they may cover other channels too and the need may read low.",
                      self.order({"target": "27FW", "channels": ["marketplace"]})["notes"])
        self.assertTrue(any("may cover other channels" in n for n in self.order({"target": "27SS"})["notes"]))
        self.assertFalse(any("may cover other channels" in n for n in self.order({"target": "27FW"})["notes"]))

    def test_a_channel_with_no_stock_pool_shows_stock_and_need_as_n_a(self):
        # G2 r1 M1: "other" (wholesale and the rest) sells from no pool. Stock now must not read 0 by omission
        # and the suggestion must not ignore the units on hand: both are n/a, with the reason.
        # The old book holds no sales of such a channel, so this is an order that starts from the new one, where it sold 8 of an item.
        raw = copy.deepcopy(self.raw)
        d = raw["item_days"]
        codes, f = [r[d["item_fields"].index("code")] for r in d["items"]], d["row_fields"]
        sale = dict({k: 0 for k in f}, day=40, channel=[c["name"] for c in d["channels"]].index("other"), item=codes.index("FKA100-RED-S"), units=8)
        d["rows"].append([sale[k] for k in f])
        everything = self.order({"target": "27FW"}, raw=raw)
        self.assertGreater(everything["totals"]["stock"], 0)
        st = self.call({"fn": "stock", "opts": {"filter": {"brand": "FAKEBRAND"}, "channels": ["other"]}})[0]
        self.assertEqual((st["stockCounted"], st["pools"], st["noPoolChannels"]), (False, [], ["other"]))
        self.assertIsNone(st["totals"]["stock"])
        self.assertTrue(st["rows"] and all(r["stock"] is None for r in st["rows"]))
        self.assertEqual(st["totals"]["open"], everything["totals"]["open"])     # open POs stay company-wide
        self.assertTrue(st["notes"][0].startswith("Stock now is not counted (n/a): other sells from no stock pool"))
        out = self.order({"target": "27FW", "channels": ["other"]}, raw=raw)
        self.assertTrue(out["available"])
        self.assertGreater(round(out["demand"]), 0)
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
        text = self.call({"fn": "draft", "opts": {"target": "27FW", "filter": {"brand": "FAKEBRAND"}, "channels": ["other"]}, "title": "x"}, raw=raw)[0]["text"]
        self.assertTrue(any(line.startswith("Total\t100.0\t%d\tn/a\t" % round(out["demand"])) and line.endswith("\tn/a") for line in text.split("\n")), text)

    def test_one_size_items_get_one_row_with_the_whole_demand(self):
        # G2 r1 M2: no size anywhere, so no size split. The whole target demand is one "(no size)" row at
        # 100%, against all the stock and open PO units; never a 0 order with a 0.0% split.
        raw = copy.deepcopy(self.shops)
        f = raw["index"]["item_fields"]
        for it in raw["index"]["items"]:
            if it[f.index("brand")] == "FAKEBRAND":
                it[f.index("size")] = it[f.index("size_raw")] = ""
        everything = self.order({"target": "27SS"})
        out = self.order({"target": "27SS"}, raw=raw)
        self.assertEqual(out["split"]["from"], {"seasons": 0, "base": 0, "none": 2}, "red FKA100 and green FKC300")
        self.assertEqual(len(out["rows"]), 1)
        r = out["rows"][0]
        self.assertEqual((r["key"], r["pct"], r["base"]), ("(no size)", 100, 60))
        self.assertAlmostEqual(r["demand"], 60, places=9)
        self.assertEqual((r["stock"], r["open"]), (everything["totals"]["stock"], everything["totals"]["open"]))
        self.assertEqual(r["need"], 0, "each colour holds more than the 30 it sold")
        self.assertEqual((out["totals"]["pct"], out["totals"]["need"]), (100, r["need"]))
        self.assertTrue(any("sold without a size are one (no size) row" in n for n in out["notes"]))
        self.assertFalse(any("spread by the split" in n for n in out["notes"]))
        # With growth the one row carries the whole demand too.
        grown = self.order({"target": "27SS", "growthPct": 50}, raw=raw)
        self.assertAlmostEqual(grown["rows"][0]["demand"], 90, places=9)

    def why_zero(self, out):
        return [n for n in out["notes"] if n.startswith("Stock now (")]

    def test_a_zero_order_says_why_and_the_growth_that_makes_an_order(self):
        # Owner UAT 11 Dec 2026 (#246): growth 10 left the order at 0 with no reason given.
        stock, po = self.sizes_now(SHOP_POOLS, self.shops)
        totals = {}
        for growth in (0, 10):
            out = self.order({"target": "27SS", "growthPct": growth})
            self.assertEqual(out["totals"]["need"], 0)
            why = self.why_zero(out)
            self.assertEqual(len(why), 1)
            m = re.fullmatch(r"Stock now \((\d+) units\) and open PO units \((\d+)\) already cover the target demand \((\d+) units\) in every size of every style and colour, so the suggestion is 0\. "
                             r"Growth raises the target demand; an order first appears at a growth of (\d+)% or more\.", why[0])
            self.assertTrue(m, why[0])
            self.assertEqual((int(m[1]), int(m[2]), int(m[3])), (sum(stock.values()), sum(po.values()), round(60 * (1 + growth / 100))))
            totals[growth] = int(m[4])
        x = totals[0]
        self.assertEqual(totals[10], x, "the same growth whatever is typed now")
        # The threshold is exact: there something is ordered, one % lower nothing is.
        self.assertEqual(self.order({"target": "27SS", "growthPct": x - 1})["totals"]["need"], 0)
        at = self.order({"target": "27SS", "growthPct": x})
        self.assertGreater(at["totals"]["need"], 0)
        self.assertEqual(self.why_zero(at), [])
        # One channel: the same note with that channel's stock. Only the new book holds the sales of one channel.
        online = l3.small_raw(self.raw, [("2026-08-05", "FKA100-RED-S", 4)], [["2026-07-03", "FKA100-RED-S", "ES1", 500, "OPEN"]])
        es = self.order({"target": "27FW", "channels": ["marketplace"]}, raw=online)
        self.assertEqual(es["totals"]["need"], 0)
        self.assertTrue(self.why_zero(es)[0].startswith("Stock now (%d units) and open PO units (%d)" % (sum(self.sizes_now(["esales"], online)[0].values()), sum(po.values()))))

    def test_a_zero_order_omits_the_growth_when_no_typed_growth_reaches_one(self):
        # Every size holds far more than 11 x its demand (the most growth the page takes is +1000%).
        f = self.raw["index"]["item_fields"]
        codes = [it[f.index("code")] for it in self.raw["index"]["items"] if it[f.index("brand")] == "FAKEBRAND"]
        raw = self.in_the_shops(self.raw, [["2026-11-01", c, "ES1", 100000, "GR"] for c in codes])
        out = self.order({"target": "27SS"}, raw=raw)
        self.assertEqual(out["totals"]["need"], 0)
        why = self.why_zero(out)
        self.assertEqual(len(why), 1)
        self.assertTrue(why[0].endswith("in every size of every style and colour, so the suggestion is 0."), why[0])

    def test_no_why_zero_note_without_demand_or_without_a_worked_out_need(self):
        self.assertEqual(self.why_zero(self.order({"target": "27SS", "growthPct": -100})), [])   # demand 0
        self.assertEqual(self.why_zero(self.order({"target": "27SS"}, noPo=True)), [])           # need n/a
        self.assertEqual(self.why_zero(self.order({"target": "27FW", "channels": ["other"]})), [])  # stock n/a
        grown = self.order({"target": "27SS", "growthPct": 200})
        self.assertGreater(grown["totals"]["need"], 0)
        self.assertEqual(self.why_zero(grown), [])

    def test_order_draft_text_carries_the_label_table_and_inputs(self):
        text = self.call({"fn": "draft", "opts": {"target": "27SS", "channels": SHOPS, "filter": {"brand": "FAKEBRAND"}}, "title": "FAKEBRAND"}, raw=self.shops)[0]["text"]
        lines = text.split("\n")
        self.assertEqual(lines[0], "SUGGESTION (not an order): FAKEBRAND, target 27SS")
        self.assertIn("Size\tSplit %\tTarget demand\tStock now\tOpen PO\tSuggested units", lines)
        self.assertTrue(any(l.startswith("Total\t100.0\t60\t") for l in lines))
        self.assertIn("Inputs:", lines)
        self.assertIn("Assumptions:", lines)
        self.assertEqual(lines[-1], "The decision stays with the buyer.")


def made_up(items):
    """The fake files with only these items. items: {code: dict(brand, category, gender, style, colour, size, sold (in 26SS), sold_fw (in 26FW), stock, open)}.
    The stock is in a shop. Target 27SS then starts from 26SS, sold in one month of the old AutoCount book; 27FW from 26FW, still running in the new book."""
    base = l3.load_fixture()
    raw = l3.small_raw(base, [("2026-10-01", c, x["sold_fw"]) for c, x in items.items() if x.get("sold_fw")], [["2026-07-03", c, "RN1", x["stock"], "OPEN"] for c, x in items.items() if x.get("stock", 0) > 0] +
                       [m for c, x in items.items() if x.get("stock", 0) < 0 for m in (["2026-07-03", c, "RN1", 1, "OPEN"], ["2026-08-01", c, "RN1", x["stock"] - 1, "TR"])])
    f, blank = raw["index"]["item_fields"], dict(zip(raw["index"]["item_fields"], raw["index"]["items"][-1]))
    raw["index"]["items"] = [[dict(blank, code=c, description=c, brand=x.get("brand", ""), category=x.get("category", ""), gender=x.get("gender", ""), style_code=x.get("style", ""), style_name=x.get("style", ""),
                                   colour=x.get("colour", ""), size=x.get("size", ""), size_raw=x.get("size", ""), size_order=x.get("order"))[k] for k in f] for c, x in items.items() if not x.get("unlisted")]
    sold = [(i, x["sold"]) for i, x in enumerate(items.values()) if x.get("sold")]
    raw["ac1"].update(items=list(items), item_mapped=[True] * len(items), columns={"item": [i for i, _n in sold], "month": [raw["ac1"]["months"].index("2026-03")] * len(sold), "sold": [n for _i, n in sold]})
    raw["purchasing"].update(items=list(items), po_rows=[[i, 0, "2026-10-01", x["open"], 0, x["open"], 1, 1, 0, 60, False, 0] for i, x in enumerate(items.values()) if x.get("open")])
    return raw


class NewBookBaseTests(unittest.TestCase):
    """#292 row 175: an item that was in stock for a few days no longer counts as if it sold at that speed all season.
    What it sold stays as sold. The days of the season without stock are added at its own speed, mixed with 60 days at the
    usual speed of its brand and category. Target 27FW, so the base is 26FW: 1 Aug to 30 Nov held, 122 of 184 days."""

    TEE = dict(brand="A", category="TEES", colour="RED", size="M")
    ITEMS = {
        "NEW": dict(TEE, style="NEW", stock=[("2026-08-01", 12)], sales=[("2026-08-05", 8), ("2026-08-10", 4)]),           # 12 in 10 days, then out
        "LONG": dict(TEE, style="LONG", stock=[("2026-08-01", 500)], sales=[("2026-08-05", 30), ("2026-11-20", 31)]),       # 61 in all 122 days
        "QUIET": dict(TEE, style="QUIET", stock=[("2026-08-01", 5)]),                                                       # nothing in 122 days
        "HAT": dict(TEE, style="HAT", category="HATS", stock=[("2026-08-01", 900)], sales=[("2026-08-05", 610)]),           # another category
        "OTHER": dict(TEE, style="OTHER", brand="B", stock=[("2026-08-01", 900)], sales=[("2026-08-05", 488)]),             # another brand
    }
    USUAL = (12 + 61 + 0) / (10 + 122 + 122)     # units per day in stock of brand A, TEES

    @staticmethod
    def new_book(items, close="2026-11-30"):
        """The fake files with only these items, their stock and marketplace sales in the online place. shop_sales: sold at the MG till;
        shop_stock: stock at a shop."""
        raw = made_up({c: {k: v for k, v in x.items() if k not in ("stock", "sales", "shop_sales", "shop_stock")} for c, x in items.items()})
        book = l3.small_raw(raw, [(day, c, n) for c, x in items.items() for day, n in x.get("sales", ())],
                            [[day, c, place, n, "GR"] for c, x in items.items() for key, place in (("stock", "ES1"), ("shop_stock", "OU1")) for day, n in x.get(key, ())], close)
        days = book["item_days"]
        till, codes = [c["name"] for c in days["channels"]].index("mg_pos"), [i[0] for i in days["items"]]
        days["rows"] += [[(date.fromisoformat(day) - date.fromisoformat(days["data_from"])).days, till, codes.index(c), n] + [0] * 8 for c, x in items.items() for day, n in x.get("shop_sales", ())]
        return dict(raw, item_days=days, state=book["state"])

    def order(self, items=None, close="2026-11-30", fn="order", **opts):
        out = run_node(self.new_book(items or self.ITEMS, close), [{"fn": fn, "opts": dict({"target": "27FW"}, **opts), "title": "x"}])[0]
        self.assertNotIn("error", out, out)
        return out

    def styles(self, out):
        return {s["label"]["style"] if "style" in s["label"] else s["key"].split(" | ")[-1]: s for s in out["styles"]}

    def season(self, sold, days, usual, span=184):
        return sold + (span - days) * (sold + 60 * usual) / (days + 60)

    def test_a_few_days_in_stock_do_not_count_for_a_whole_season(self):
        got = self.styles(self.order())
        # 12 in 10 days was 12 / 10 x 184 = 220.8. Now 12, plus 174 days at (12 + 60 x 0.287) / 70 a day: 84.7.
        self.assertAlmostEqual(got["NEW"]["base"], self.season(12, 10, self.USUAL), places=6)
        self.assertAlmostEqual(got["NEW"]["base"], 84.69, places=2)
        self.assertAlmostEqual(got["LONG"]["base"], self.season(61, 122, self.USUAL), places=6)
        self.assertNotIn("QUIET", got, "an item that did not sell is no base, but its days count for the usual speed")

    def test_an_item_alone_in_its_brand_and_category_keeps_its_own_speed(self):
        got = self.styles(self.order())
        self.assertAlmostEqual(got["HAT"]["base"], 610 / 122 * 184, places=6)
        self.assertAlmostEqual(got["OTHER"]["base"], 488 / 122 * 184, places=6)

    def test_every_pick_starts_from_the_same_base(self):
        # The usual speed is that of the whole brand and category, also when one style or size of it is picked.
        every = self.styles(self.order())
        for pick in ({"brand": "A"}, {"brand": "A", "category": "TEES"}, {"style": "NEW"}, {"size": "M"}, {"colour": "RED"}):
            out = self.order(filter=pick)
            for style, s in self.styles(out).items():
                self.assertAlmostEqual(s["base"], every[style]["base"], places=9, msg=(pick, style))
        self.assertAlmostEqual(sum(self.order(filter={"brand": b})["base"]["units"] for b in "AB"), self.order()["base"]["units"], places=6)

    def test_an_item_in_stock_all_season_counts_as_it_sold(self):
        got = self.styles(self.order(close="2027-01-31"))
        self.assertAlmostEqual(got["LONG"]["base"], 61, places=9)
        self.assertGreater(got["NEW"]["base"], 12, "never less than it sold")

    def test_an_item_with_no_day_in_stock_is_scaled_by_the_days_held(self):
        # A sale with no stock on record says nothing of a speed per day in stock, and does not move the usual speed.
        # Its stock came and went in July, before the season.
        out = self.order(items=dict(self.ITEMS, GHOST=dict(self.TEE, style="GHOST", stock=[("2026-07-05", 3), ("2026-07-10", -3)], sales=[("2026-09-01", 6)])))
        got = self.styles(out)
        self.assertAlmostEqual(got["GHOST"]["base"], 6 / 122 * 184, places=6)
        self.assertAlmostEqual(got["NEW"]["base"], self.season(12, 10, self.USUAL), places=6)
        self.assertEqual((out["base"]["corrected"], out["base"]["scaled"]), (4, 1))
        # It is not an item with 1 to 30 days in stock: a few days did not stretch it. NEW is the only one.
        self.assertEqual((got["GHOST"]["fewDays"], got["NEW"]["fewDays"]), (0, 1))
        self.assertIn(" 1 item here was in stock for 1 to 30 days in 26FW. It is %d of the " % round(got["NEW"]["base"]), out["baseNote"])

    def test_the_usual_speed_is_that_of_the_picked_channels(self):
        items = dict(self.ITEMS, LONG=dict(self.ITEMS["LONG"], shop_sales=[("2026-08-06", 200)]))
        online, every = (self.styles(self.order(items=items, channels=c)) for c in (["marketplace"], None))
        self.assertAlmostEqual(online["NEW"]["base"], self.season(12, 10, self.USUAL), places=6)
        self.assertAlmostEqual(every["NEW"]["base"], self.season(12, 10, (12 + 261) / 254), places=6)

    def test_days_in_stock_are_those_at_the_places_the_picked_channels_sell_from(self):
        # NEW is at a shop all season and online for 10 days. For Esales it had 10 days in stock, whatever the shop holds.
        items = dict(self.ITEMS, NEW=dict(self.ITEMS["NEW"], shop_stock=[("2026-08-01", 50)]))
        online = self.styles(self.order(items=items, channels=["marketplace"]))["NEW"]
        self.assertAlmostEqual(online["base"], self.season(12, 10, self.USUAL), places=6)
        self.assertEqual(online["fewDays"], 1)
        every = self.styles(self.order(items=items))["NEW"]
        self.assertAlmostEqual(every["base"], self.season(12, 122, 73 / (3 * 122)), places=6)
        self.assertEqual(every["fewDays"], 0, "with every channel picked, the days at the shop count")

    def test_the_usual_speed_is_that_of_the_season_only(self):
        # The season is over: February is not in it.
        items = dict(self.ITEMS, LONG=dict(self.ITEMS["LONG"], sales=self.ITEMS["LONG"]["sales"] + [("2027-02-10", 90)]))
        got = self.styles(self.order(items=items, close="2027-02-20"))
        self.assertAlmostEqual(got["NEW"]["base"], self.season(12, 10, 73 / (10 + 184 + 184)), places=6)
        self.assertAlmostEqual(got["LONG"]["base"], 61, places=9)

    def test_returns_above_the_sales_do_not_lower_the_usual_speed(self):
        items = dict(self.ITEMS, QUIET=dict(self.ITEMS["QUIET"], sales=[("2026-08-05", -3)]))
        self.assertAlmostEqual(self.styles(self.order(items=items))["NEW"]["base"], self.season(12, 10, self.USUAL), places=6)

    def test_the_line_counts_the_items_with_few_days_in_stock(self):
        out, draft = (self.order(fn=fn, filter={"brand": "A"}) for fn in ("order", "draft"))
        line = few_days(1, 85, format(round(out["base"]["units"]), ","))
        self.assertEqual((out["baseNote"], out["notes"].count(line)), (line, 1))
        self.assertEqual((draft["text"].split("\n")[1], draft["text"].count(line)), (line, 1), "the copied draft says it before its first figure, once")
        self.assertEqual({k: s["fewDays"] for k, s in self.styles(out).items()}, {"NEW": 1, "LONG": 0, "HAT": 0})
        self.assertNotIn("all season", json.dumps(out), "the reason it gave before is gone: a few days no longer count as a season")
        two = dict(self.ITEMS, NEWER=dict(self.ITEMS["NEW"], size="L", style="NEW"))
        out = self.order(items=two)
        self.assertEqual(out["baseNote"], few_days(2, round(self.styles(out)["NEW"]["base"]), format(round(out["base"]["units"]), ",")))
        self.assertEqual(self.styles(out)["NEW"]["fewDays"], 2)
        size = self.order(items=two, filter={"size": "L"})
        units = round(self.season(12, 10, (12 + 12 + 61) / (10 + 10 + 122 + 122)))     # 90
        self.assertEqual(size["baseNote"], few_days(1, units, units), "only the size that is picked")

    def test_without_such_items_the_line_still_says_not_to_order_from_it_yet(self):
        # The check on weeks that played no part in the choice did not prove the rule (#292 row 175).
        for channels in (None, ["marketplace"]):
            out, draft = (self.order(fn=fn, channels=channels, filter={"style": "LONG"}) for fn in ("order", "draft"))
            self.assertEqual((out["baseNote"], out["notes"].count(NOT_PROVEN)), (NOT_PROVEN, 1), channels)
            self.assertEqual((draft["text"].split("\n")[1], draft["text"].count(NOT_PROVEN)), (NOT_PROVEN, 1), channels)
            self.assertNotIn("too high", json.dumps(out) + draft["text"], channels)

    def test_thirty_days_is_few_and_thirty_one_is_not(self):
        # Sold out on its 30th and on its 31st day in stock: the day it sells out is a day in stock.
        for last, few in (("2026-08-30", 1), ("2026-08-31", 0)):
            out = self.order(items={"ONE": dict(self.TEE, style="ONE", stock=[("2026-08-01", 5)], sales=[(last, 5)])})
            self.assertEqual(self.styles(out)["ONE"]["fewDays"], few, last)
            self.assertEqual("in stock for 1 to 30 days" in out["baseNote"], bool(few), last)

    def test_the_input_line_says_how_the_base_is_made(self):
        said = {i["name"]: i["value"] for i in self.order()["inputs"]}["Base for a full season"]
        self.assertIn("units as sold; for the days of the season without stock or still to come, sales are added at the item's own speed, mixed with 60 days at the usual speed of its brand and category", said)
        self.assertIn("(4 items; 0 with no day in stock on record are scaled by the days held only)", said)

    def test_a_season_still_running_says_that_its_days_to_come_are_added(self):
        # LONG was in stock on every day so far: all that is added to its 61 is for the days still to come.
        running, over = (self.order(filter={"style": "LONG"}, close=close) for close in ("2026-11-30", "2027-01-31"))
        self.assertAlmostEqual(self.styles(running)["LONG"]["base"], self.season(61, 122, self.USUAL), places=6)
        self.assertIn("26FW is still running: sales are added for its days still to come.", running["notes"])
        self.assertFalse([n for n in over["notes"] if "still running" in n])
        self.assertNotIn("scaled up to the whole season", json.dumps(running))


class OrderAddsUpTests(unittest.TestCase):
    """#292 rows 116, 119, 120 and 121: the need is worked out for each colour of each style, size by size, and any pick
    is the sum of what is in it. Every expected figure is a hand sum over the made-up items below."""

    SIZES = {"S": 1, "M": 2, "L": 1}     # every style sells its sizes 1 : 2 : 1, so each share is exact

    @classmethod
    def setUpClass(cls):
        cls.items = {}
        for b in range(3):
            for c in range(3):
                for st in range(3):
                    for col, colour in enumerate(("RED", "BLUE")):
                        n = b * 27 + c * 9 + st * 3 + col
                        for i, (size, part) in enumerate(cls.SIZES.items()):
                            sold = part * (1 + n % 5) * 3
                            # A third holds far too much, a third nothing, a third a little; some of it still on order.
                            cls.items["B%dC%dS%d-%s-%s" % (b, c, st, colour, size)] = dict(
                                brand="TEST BRAND %d" % b, category="TEST CATEGORY %d" % c, gender=("MEN", "WOMEN")[st % 2], style="S%d%d%d" % (b, c, st), colour=colour, size=size, order=i,
                                sold=sold, stock=(500, 0, 2)[n % 3], open=(0, 0, 1)[(n + i) % 3])
        cls.raw = made_up(cls.items)

    def order(self, raw=None, **opts):
        out = run_node(raw or self.raw, [{"fn": "order", "opts": picked_shops(dict({"target": "27SS"}, **opts))}])[0]
        self.assertNotIn("error", out, out)
        return out

    def by_hand(self, growth=0, **pick):
        """Units per size: what each colour and size sold, times the growth, less its own stock and open PO units."""
        need = {}
        for x in self.items.values():
            if all(x[k] == v for k, v in pick.items()):
                need[x["size"]] = need.get(x["size"], 0) + max(0, x["sold"] * (100 + growth) // 100 - x["stock"] - x["open"])
        return need

    def picks(self):
        values = {k: sorted({x[k] for x in self.items.values()}) for k in ("brand", "category", "gender", "style")}
        return [{}] + [{k: v} for k in values for v in values[k]] + [{"brand": b, "category": c} for b in values["brand"] for c in values["category"]] + \
            [{"brand": values["brand"][0], "category": values["category"][1], "gender": "MEN"}]

    def test_every_pick_is_the_sum_of_what_each_colour_and_size_needs(self):
        picks, growths = self.picks(), (0, 100)
        outs = iter(run_node(self.raw, [{"fn": "order", "opts": {"target": "27SS", "channels": SHOPS, "filter": p, "growthPct": g}} for p in picks for g in growths]))
        got = {}
        for p in picks:
            for g in growths:
                out, want = next(outs), self.by_hand(g, **p)
                self.assertEqual({r["key"]: r["need"] for r in out["rows"]}, want, (p, g))
                self.assertEqual(out["totals"]["need"], sum(want.values()), (p, g))
                self.assertEqual(sum(s["need"] for s in out["styles"]), sum(want.values()), "the styles add up to it too")
                got[json.dumps(p, sort_keys=True), g] = out["totals"]["need"]
        one = lambda g, **p: got[json.dumps(p, sort_keys=True), g]
        for g in growths:
            for k in ("brand", "category", "gender", "style"):
                self.assertEqual(sum(one(g, **{k: v}) for v in {x[k] for x in self.items.values()}), one(g), k)
            for b in {x["brand"] for x in self.items.values()}:
                self.assertEqual(sum(one(g, brand=b, category=c) for c in {x["category"] for x in self.items.values()}), one(g, brand=b))
        self.assertGreater(one(0), 0)

    def test_extra_stock_never_covers_another_brand_category_style_colour_or_size(self):
        need = dict(brand="A", category="TEES", gender="MEN", style="S1", colour="RED", size="M", sold=20)
        for other in ({"brand": "B"}, {"category": "HATS"}, {"gender": "WOMEN"}, {"style": "S2"}, {"colour": "BLUE"}, {"size": "L"}):
            full = dict(need, stock=300, open=200, **other)
            full["sold"] = 0 if "size" in other else 4
            out = self.order(raw=made_up({"ONE": need, "TWO": full}))
            self.assertEqual((out["totals"]["need"], out["totals"]["stock"], out["totals"]["open"]), (20, 300, 200), other)
            self.assertIn("%d units in stock or on open POs are more than their own style, colour and size is expected to sell, so they are taken off nothing else." % (500 - full["sold"]), out["notes"])

    def test_the_copied_draft_carries_the_same_figures(self):
        pick = {"brand": "TEST BRAND 1"}
        out, text = run_node(self.raw, [{"fn": f, "opts": {"target": "27SS", "channels": SHOPS, "filter": pick}, "title": "TEST BRAND 1"} for f in ("order", "draft")])
        lines = text["text"].split("\n")
        total = [l for l in lines if l.startswith("Total\t")][0]
        self.assertEqual(int(total.split("\t")[-1]), sum(self.by_hand(**pick).values()))
        self.assertEqual({l.split("\t")[0]: int(l.split("\t")[-1]) for l in lines if l.split("\t")[0] in self.SIZES}, self.by_hand(**pick))
        self.assertTrue([l for l in lines if l.startswith("- Suggested order: %d units = for each colour of each style" % out["totals"]["need"])])

    def test_a_picked_size_or_colour_is_its_part_of_the_same_order(self):
        for pick in ({"size": "M"}, {"size": "m", "style": "S101"}, {"colour": "RED"}, {"colour": "BLUE", "size": "L", "brand": "TEST BRAND 2"}):
            out = self.order(filter=pick)
            want = self.by_hand(**dict(pick, **({"size": pick["size"].upper()} if "size" in pick else {})))
            self.assertEqual({r["key"]: r["need"] for r in out["rows"]}, want, pick)
            self.assertEqual(sum(s["need"] for s in out["styles"]), sum(want.values()), pick)
            self.assertAlmostEqual(out["base"]["units"], out["demand"], places=6)

    def test_a_zero_order_of_one_size_gives_the_growth_for_that_size(self):
        # S needs an order now; M holds 14 for the 10 it sells, so M first orders at +45% (14.5 rounds to 15).
        a = dict(brand="A", category="TEES", style="S1")
        raw = made_up({"RED-S": dict(a, colour="RED", size="S", sold=10), "BLUE-M": dict(a, colour="BLUE", size="M", sold=10, stock=14)})
        out = self.order(raw=raw, filter={"size": "M"})
        self.assertEqual(out["totals"]["need"], 0)
        self.assertIn("an order first appears at a growth of 45% or more.", " ".join(out["notes"]))
        self.assertEqual([self.order(raw=raw, growthPct=g, filter={"size": "M"})["totals"]["need"] for g in (44, 45)], [0, 1])

    def test_part_units_round_once_for_each_colour(self):
        # Ten colours sold 2 each of a style that sells five sizes evenly: 0.4 of each size. Rounding size by size
        # would order 0 for all of them; each colour needs its 2.
        items = {"C%d-%d" % (c, z): dict(brand="A", category="TEES", style="S1", colour="COLOUR %d" % c, size="Z%d" % z, order=z, sold=2 if c % 5 == z else 0) for c in range(10) for z in range(5)}
        out = self.order(raw=made_up(items))
        self.assertAlmostEqual(out["demand"], 20, places=6)
        self.assertEqual(out["totals"]["need"], 20)
        self.assertTrue(all(isinstance(r["need"], int) for r in out["rows"]))

    def test_an_exact_half_unit_rounds_up_however_its_parts_are_stored(self):
        # The style sells M 50%, L 33.3%, S 16.7%. Red sold 1 and holds M, so it needs 0.333 + 0.167: a half, so 1 unit.
        a = dict(brand="A", category="TEES", style="S1")
        items = {c + z: dict(a, colour=c, size=z, order=i, sold=n, stock=9 if c == "BLUE" or z == "M" else 0) for c, sold in (("RED", (0, 1, 0)), ("BLUE", (1, 2, 2))) for i, (z, n) in enumerate(zip("SML", sold))}
        self.assertEqual({r["key"]: r["need"] for r in self.order(raw=made_up(items))["rows"]}, {"S": 0, "M": 0, "L": 1})

    def test_a_balance_below_zero_never_adds_to_an_order(self):
        # Never sold: nothing to order. Sold 10 with 5 below zero and 8 on order: 3 of those 8 are free, so 7 to order.
        a = dict(brand="A", category="TEES", style="S1", colour="RED", size="M")
        out = self.order(raw=made_up({"NEVER": dict(a, style="S9", stock=-6), "SOLD": dict(a, stock=-5, open=8, sold=10)}))
        self.assertEqual((out["totals"]["need"], out["totals"]["stock"]), (7, -11), "the stock column shows the balance as it stands")
        self.assertIn("Stock now includes negative balances (-11 units). They never add to the order: check stock before ordering.", out["notes"])
        self.assertEqual(self.order(raw=made_up({"SOLD": dict(a, stock=-5, sold=10)}))["totals"]["need"], 10)

    def test_a_colour_is_only_ordered_in_the_sizes_it_is_made_in(self):
        a = dict(brand="A", category="TEES", style="S1")
        raw = made_up({"RED-S": dict(a, colour="RED", size="S", sold=10), "RED-M": dict(a, colour="RED", size="M", sold=10), "BLUE-M": dict(a, colour="BLUE", size="M", sold=20)})
        self.assertEqual({r["key"]: r["need"] for r in self.order(raw=raw)["rows"]}, {"S": 5, "M": 35}, "red 20 over S 10 and M 30, so 5 and 15; blue has no S")
        self.assertEqual({r["key"]: r["need"] for r in self.order(raw=raw, filter={"colour": "RED"})["rows"]}, {"S": 5, "M": 15}, "red by itself is shared the same way")

    def test_items_without_a_size_keep_their_own_row(self):
        # A one-size bag and an item that is not in the item list: their demand is never spread over the sizes of a tee.
        raw = made_up({"TEE": dict(brand="A", category="TEES", style="S1", colour="RED", size="M", sold=10), "BAG": dict(brand="A", category="BAGS", sold=7, stock=2), "GONE": dict(unlisted=True, sold=4)})
        out = self.order(raw=raw)
        self.assertEqual({r["key"]: r["need"] for r in out["rows"]}, {"M": 10, "(no size)": 9})
        self.assertEqual(out["mix"]["note"], "This is the order of every brand added up. Pick a brand to see its own order. 4 units are for items with no brand in the item list, so no brand shows them.")
        self.assertEqual(self.order(raw=raw, filter={"brand": "A"})["totals"]["need"], 15)

    def test_a_colour_with_and_without_sizes_is_two_orders(self):
        # The items with no size keep their own row (row 124): their stock covers only them, and their sales are not shared over sizes.
        a = dict(brand="A", category="TEES", style="S1", colour="RED", sold=10)
        for stock_m, stock_none, want in ((0, 100, {"M": 10, "(no size)": 0}), (100, 0, {"M": 0, "(no size)": 10})):
            out = self.order(raw=made_up({"RED-M": dict(a, size="M", stock=stock_m), "RED": dict(a, stock=stock_none)}))
            self.assertEqual({r["key"]: r["need"] for r in out["rows"]}, want)
            self.assertEqual([round(r["demand"]) for r in out["rows"]], [10, 10])

    def test_items_with_no_style_code_never_share_stock(self):
        a = dict(brand="A", category="TEES", colour="RED", size="M")
        self.assertEqual(self.order(raw=made_up({"ONE": dict(a, sold=10), "TWO": dict(a, stock=50)}))["totals"]["need"], 10)

    def test_upper_and_lower_case_are_the_same_style_and_colour(self):
        a = dict(brand="A", category="TEES", gender="MEN", style="S1a", colour="RED", size="M")
        for k in ("brand", "category", "gender", "style", "colour"):
            out = self.order(raw=made_up({"ONE": dict(a, sold=10), "TWO": dict(a, stock=4, **{k: a[k].swapcase()})}))
            self.assertEqual(out["totals"]["need"], 6, k)

    def test_a_style_with_no_past_season_uses_the_sizes_it_sold_in_the_base_season(self):
        a = dict(brand="A", category="TEES", style="NEW", colour="RED")
        out = self.order(raw=made_up({"NEW-S": dict(a, size="S", sold_fw=10), "NEW-M": dict(a, size="M", sold_fw=30)}), target="27FW")
        self.assertEqual((out["base"]["season"], out["base"]["running"], out["split"]["from"]), ("26FW", True, {"seasons": 0, "base": 1, "none": 0}))
        self.assertEqual({r["key"]: r["pct"] for r in out["rows"]}, {"S": 25, "M": 75})
        self.assertEqual(out["totals"]["need"], round(out["demand"]))

    def test_each_brand_category_and_gender_of_a_style_has_its_own_size_split(self):
        a = dict(brand="A", category="TEES", gender="MEN", style="S1", colour="RED")
        for other in ({"brand": "B"}, {"category": "HATS"}, {"gender": "WOMEN"}):
            b = dict(a, **other)
            raw = made_up({"1S": dict(a, size="S", sold=30), "1M": dict(a, size="M", sold=10), "2S": dict(b, size="S", sold=10), "2M": dict(b, size="M", sold=30)})
            k = next(iter(other))
            self.assertEqual([{r["key"]: r["need"] for r in self.order(raw=raw, filter={k: x[k]})["rows"]} for x in (a, b)], [{"S": 30, "M": 10}, {"S": 10, "M": 30}], other)

    def test_returns_above_the_sales_of_an_item_count_as_nothing_sold(self):
        a = dict(brand="A", category="TEES", style="S1", colour="RED")
        for sold, target in (("sold", "27SS"), ("sold_fw", "27FW")):
            back, one, two = [self.order(raw=made_up(x), target=target) for x in (
                {"RED-S": dict(a, size="S", **{sold: -5}), "RED-M": dict(a, size="M", **{sold: 10})}, {"RED-M": dict(a, size="M", **{sold: 10})}, {"RED-M": dict(a, size="M", **{sold: 5})})]
            self.assertEqual(back["totals"]["need"], one["totals"]["need"], target)
            self.assertGreater(back["totals"]["need"], two["totals"]["need"], "5 returned S never come off the 10 sold M")

    def test_the_units_that_cover_nothing_else_follow_the_growth_and_reach_the_page(self):
        raw = made_up({"RED-M": dict(brand="A", category="TEES", style="S1", colour="RED", size="M", sold=10, stock=45, open=5)})
        for growth, spare in ((0, 40), (100, 30), (400, 0)):
            out = self.order(raw=raw, growthPct=growth)
            self.assertEqual(out["spare"], spare, "the page's answer card reads this field")
            self.assertEqual([n.split(" ")[0] for n in out["notes"] if "are taken off nothing else" in n], [str(spare)] if spare else [])

    def test_the_page_says_that_colours_no_longer_made_are_still_counted(self):
        # Red sold 30 and is gone; blue replaces it, 36 on order. The order is still 30 red, so the reader is told why.
        a = dict(brand="A", category="TEES", style="S1", size="M")
        raw, says = made_up({"RED": dict(a, colour="RED", sold=30), "BLUE": dict(a, colour="BLUE", open=36)}), "A colour that sold in the base season is counted as needed again, even if it is no longer made."
        out, draft = run_node(raw, [{"fn": f, "opts": {"target": "27SS", "channels": SHOPS}, "title": "A"} for f in ("order", "draft")])
        self.assertEqual(out["totals"]["need"], 30)
        self.assertIn(says, out["assumptions"])
        self.assertIn("- " + says, draft["text"].split("\n"))

    def test_a_zero_order_that_only_rounds_to_0_does_not_say_that_stock_covers_it(self):
        a = dict(brand="A", category="TEES", style="S1", colour="RED", size="M")
        small, held = dict(a, sold=1), dict(a, style="S2", sold=10, stock=50)
        part = "only part of a unit in each style and colour, which rounds to 0, so the suggestion is 0. Growth raises the target demand; an order first appears at a growth of -50% or more."
        for items, why in (({"ONE": small}, "The target demand is " + part),
                           ({"ONE": small, "TWO": held}, "Stock now (50 units) and open PO units (0) cover part of the target demand (4 units). The rest is " + part)):
            out = self.order(raw=made_up(items), growthPct=-60)
            self.assertEqual((out["totals"]["need"], [n for n in out["notes"] if "suggestion is 0" in n]), (0, [why]))
        self.assertIn("already cover the target demand (4 units) in every size", " ".join(self.order(raw=made_up({"TWO": held}), growthPct=-60)["notes"]))

    def test_no_sale_in_the_shops_is_no_figure_and_not_0(self):
        # Row 136: an order of 0 reads as "enough", and here it only means that the shops never sold these items.
        a = dict(category="TEES", style="S1", colour="RED", size="M")
        raw = made_up({"SHOP": dict(a, brand="A", sold=10), "ONLINE": dict(a, brand="B", sold_fw=40, stock=3), "BACK": dict(a, brand="C", sold=-2)})
        for brand in ("B", "C"):
            out, draft = run_node(raw, [{"fn": f, "opts": {"target": "27SS", "channels": SHOPS, "filter": {"brand": brand}}, "title": brand} for f in ("order", "draft")])
            self.assertEqual((out["available"], out.get("reason")), (False, "No order figure: none of these items sold in the shops in 26SS, so there is nothing to start from."), brand)
            self.assertEqual((out["rows"], "totals" in out, draft["text"]), ([], False, ""), brand)
        self.assertEqual([self.order(raw=raw, **k)["totals"]["need"] for k in ({"filter": {"brand": "A"}}, {})], [10, 10], "all brands is still the brands added up")
        # The new book holds every channel, so there a 0 is a 0.
        none = self.order(raw=raw, target="27FW", filter={"brand": "A"})
        self.assertEqual((none["totals"]["need"], none["baseNote"]), (0, None))
        self.assertIn("Nothing sold in the base season for these items, so the suggestion is 0.", none["notes"])

    # Row 146: four breaks that the review of PR 678 found no test for.
    def zero_reason(self, **k):
        out = self.order(**k)
        self.assertEqual(out["totals"]["need"], 0)
        return [n for n in out["notes"] if "suggestion is 0" in n][0]

    def test_the_reason_for_a_0_order_follows_the_growth_typed(self):
        # Sold 1, 1 in stock. At 40% growth 1.4 is needed: the 0.4 that is left rounds to 0, and stock does not cover it.
        raw = made_up({"ONE": dict(brand="A", category="TEES", style="S1", colour="RED", size="M", sold=1, stock=1)})
        self.assertIn("already cover the target demand (1 units)", self.zero_reason(raw=raw))
        self.assertIn("cover part of the target demand (1 units). The rest is only part of a unit", self.zero_reason(raw=raw, growthPct=40))

    def test_the_reason_for_a_0_order_follows_a_picked_size(self):
        # At -60% M needs 4 and holds 20. S needs 0.4 and holds none. Only Ask Claude can pick a size.
        a = dict(brand="A", category="TEES", style="S1")
        raw = made_up({"RED-M": dict(a, colour="RED", size="M", sold=10, stock=20), "BLUE-S": dict(a, colour="BLUE", size="S", sold=1)})
        self.assertIn("already cover the target demand (4 units)", self.zero_reason(raw=raw, growthPct=-60, filter={"size": "M"}))
        self.assertIn("The target demand is only part of a unit", self.zero_reason(raw=raw, growthPct=-60, filter={"size": "S"}))
        self.assertIn("cover part of the target demand (4 units)", self.zero_reason(raw=raw, growthPct=-60))

    def test_the_units_that_cover_nothing_else_follow_a_picked_size(self):
        a = dict(brand="A", category="TEES", style="S1")
        raw = made_up({"RED-M": dict(a, colour="RED", size="M", sold=10, stock=45), "BLUE-S": dict(a, colour="BLUE", size="S", sold=10, stock=17)})
        for size, spare in (("M", 35), ("S", 7), ("", 42)):
            out = self.order(raw=raw, filter={"size": size})
            self.assertEqual((out["spare"], [n.split(" ")[0] for n in out["notes"] if "are taken off nothing else" in n]), (spare, [str(spare)]), size)

    def test_the_size_split_line_counts_the_colours_of_each_way(self):
        # Two colours sold in a complete season, one is new, and three bags have no size.
        a = dict(brand="A", category="TEES", size="M", sold_fw=10)
        items = {"OLD-%d" % i: dict(a, style="OLD", colour="COLOUR %d" % i, sold=5) for i in range(2)}
        items.update({"NEW": dict(a, style="NEW", colour="RED")}, **{"BAG-%d" % i: dict(a, style="BAG", colour="COLOUR %d" % i, size="") for i in range(3)})
        out = self.order(raw=made_up(items), target="27FW")
        self.assertEqual(out["split"]["from"], {"seasons": 2, "base": 1, "none": 3})
        said = {x["name"]: x["value"] for x in out["inputs"]}["Size split"]
        self.assertTrue(said.endswith("2 colours of a style that way; 1 by the sizes sold in 26FW AC2; 3 with items that have no size."), said)

    def test_several_brands_are_named_as_a_sum_and_nothing_says_too_low(self):
        everything = self.order()
        self.assertEqual(everything["mix"], {"of": "brands", "lead": "All brands together: %s units" % format(everything["totals"]["need"], ","),
                                             "note": "This is the order of every brand added up. Pick a brand to see its own order."})
        text = run_node(self.raw, [{"fn": "draft", "opts": {"target": "27SS", "channels": SHOPS}, "title": "All brands"}])[0]["text"].split("\n")
        self.assertEqual(text[1], everything["mix"]["lead"] + ". " + everything["mix"]["note"], "the copied draft says it before its first figure")
        for pick in ({"brand": "TEST BRAND 0"}, {"style": "S000"}, {"brand": "TEST BRAND 0", "category": "TEST CATEGORY 0"}):
            self.assertIsNone(self.order(filter=pick)["mix"], "one brand is one order, whatever its categories")
        self.assertNotIn("too low to order", json.dumps(everything) + "\n".join(text))
        self.assertIsNone(run_node(self.raw, [{"fn": "order", "noPo": True, "opts": {"target": "27SS", "channels": SHOPS}}])[0]["mix"], "no order worked out, so there is no sum to name")

    def test_a_brand_that_only_sold_or_is_only_held_or_only_on_order_counts_as_another_brand(self):
        a = dict(brand="A", category="TEES", style="S1", colour="RED", size="M", sold=10, stock=1, open=1)
        for only in ({"sold": 3}, {"stock": 3}, {"open": 3}):
            out = self.order(raw=made_up({"ONE": a, "TWO": dict(brand="B", category="TEES", style="S2", colour="RED", size="M", **only)}))
            self.assertEqual((out["mix"] or {}).get("of"), "brands", only)
        self.assertIsNone(self.order(raw=made_up({"ONE": a, "TWO": dict(brand="B", category="TEES", style="S2", colour="RED", size="M")}))["mix"], "an item never sold, held or ordered")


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
                self.assertEqual(r["sellThrough"], {"sold": sold[k], "notBack": 0, "base": base[k], "pct": sold[k] / base[k]}, (channels, k))

    def test_the_suggested_order_takes_off_each_place_once(self):
        for channels, places in (self.PICKS[0], self.PICKS[4]):   # picks that sold in the base season
            stock = self.one("stock", channels)
            out = self.one("order", channels, target="27FW", growthPct=900)
            self.assertTrue(out["available"])
            self.assertEqual(out["totals"]["stock"], sum(self.at(places).values()))
            self.assertEqual({r["key"]: r["stock"] for r in out["rows"] if r["stock"]}, {r["key"]: r["stock"] for r in stock["rows"] if r["stock"]})
            self.assertGreater(out["totals"]["need"], 0)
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
