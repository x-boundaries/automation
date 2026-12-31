"""Offline tests for the XB Performance Hub buying tools (#246 lane L3).

The logic lives in dashboards/sales_margin_desk/buying_tools.js; the private Hub page embeds that file
unchanged. Node runs the real module here over fake data only (tests/fixtures/buying_tools.fake.fixture:
fake item codes, fake brands, fake figures). Expected figures are either hand sums written as literals
(the owner's "5 sold in 2 days, then out" example) or summed independently in Python from the same
fake rows.

The stock state is never hand-written: build_state() runs the real writer
(scripts/autocount_stock_analysis.py walk_groups and stock_state_payload) over the fixture's fake
non-sale stock moves plus sale moves taken from the fake sales lines, so the module is always tested on
what the writer really produces (G2 #434 finding 1: a hand-shaped interval hid a sell-out-day bug).

No Google Drive, Claude, AutoCount or network access. A missing Node runtime fails the tests.
"""

import copy
import json
import re
import subprocess
import sys
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts import autocount_stock_analysis as writer  # noqa: E402

MODULE = ROOT / "dashboards" / "sales_margin_desk" / "buying_tools.js"
TABLES = ROOT / "dashboards" / "hub" / "hub_tables.js"   # the Hub table kit, for the season sort (#292 row 11)
FIXTURE = ROOT / "tests" / "fixtures" / "buying_tools.fake.fixture"

# Node driver: reads {raw: {...}, calls: [...]} on stdin and answers one result per call.
DRIVER = r"""
const B = require(process.argv[1]);
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', () => {
  const job = JSON.parse(input);
  const out = job.calls.map((c) => {
    if (c.fn === 'kept') {   // clear speed asked for again and again over one load, then over the next one
      const load = (raw) => { const m = B.parseItemDays(raw.item_days); let s = B.parseStockState(raw.state); if (s.adjustFields) s = B.applyAdjustRule(s, m); return [m, B.parseItemIndex(raw.index), s, B.parsePurchasing(raw.purchasing)]; };
      const ask = (l, o) => B.salesClearSpeed(l[0], l[1], l[2], l[3], o), a = load(job.raw), b = load(c.raw), one = ask(a, { level: 'item' }), n = one.rows.length;
      const again = ask(a, { level: 'item' }), same = again.rows === one.rows;
      again.rows = [];           // a caller that shortens its own list
      return { same: same, untouched: ask(a, { level: 'item' }).rows.length === n, otherAsk: ask(a, { level: 'size' }).rows !== one.rows, picked: [2, 1].map((most) => ask(a, { level: 'item', keep: (r) => r.units > 0 && r.units <= most }).rows.length), noPo: B.salesClearSpeed(a[0], a[1], a[2], null, { level: 'item' }).totals.onOrder,
        next: ask(b, { level: 'item' }).totals.units, newModel: B.salesClearSpeed(b[0], a[1], a[2], a[3], { level: 'item' }).totals.units, first: one.totals.units };
    }
    try {
      const raw = Object.assign({}, job.raw, c.raw || {});
      const model = raw.item_days ? B.parseItemDays(raw.item_days) : null;
      const index = raw.index ? B.parseItemIndex(raw.index) : null;
      let state = raw.state ? B.parseStockState(raw.state) : null;
      if (state && state.adjustFields) state = B.applyAdjustRule(state, model);   // L8 files (#246 H4)
      const po = raw.purchasing ? B.parsePurchasing(raw.purchasing) : null;
      if (c.fn === 'speed') return B.salesClearSpeed(model, index, state, c.noPo ? null : po, c.opts || {});
      if (c.fn === 'byAttr') return B.salesByAttribute(model, index, c.opts || {});
      if (c.fn === 'seasons') return B.seasonHistory(model, index, c.opts || {});
      if (c.fn === 'po') return B.openPoBySize(po, index, c.opts || {});
      if (c.fn === 'stock') return B.stockBySize(model, index, state, po, c.opts || {});
      if (c.fn === 'split') return B.sizeSplit(model, index, c.noState ? null : state, c.opts || {});
      if (c.fn === 'season') return c.months.map(B.seasonOf);
      if (c.fn === 'seasonSort') {
        // The Buying page's "Units sold by season and size" Season column: sort value the
        // season's first month (data-v), sorted by the Hub table kit (#292 row 11). Rows go in newest first.
        const T = require(process.argv[2]);
        const rows = B.seasonHistory(model, index, c.opts || {}).seasons.slice().reverse();
        const cells = rows.map((x) => T.cellValue(x.season, x.firstMonth));
        const kind = T.columnKind(false, cells), pins = rows.map(() => false), word = (i) => rows[i].season;
        return { kind: kind, firstMonths: rows.map((x) => x.firstMonth), asc: T.sortOrder(cells, pins, 1, kind).map(word), desc: T.sortOrder(cells, pins, -1, kind).map(word) };
      }
      return { error: 'unknown call' };
    } catch (e) { return { error: e.code || String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""

MARKET = {"channels": ["marketplace"]}


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def run_node(raw, calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE), str(TABLES)], input=json.dumps({"raw": raw, "calls": calls}),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


def by_key(rows):
    return {r["key"]: r for r in rows}


# ---- Independent Python sums over the same fake rows ----------------------------------------------


def iso_day(start, offset):
    return date.fromisoformat(start) + timedelta(days=offset)


def demand_rows(raw, channels):
    """[(day, item, demand, returned, giveaway)] from the fake item days file, read by field name."""
    d = raw["item_days"]
    f = {k: i for i, k in enumerate(d["row_fields"])}
    names = [c["name"] for c in d["channels"]]
    codes = [r[d["item_fields"].index("code")] for r in d["items"]]
    out = []
    for r in d["rows"]:
        if names[r[f["channel"]]] not in channels:
            continue
        out.append((iso_day(d["data_from"], r[f["day"]]), codes[r[f["item"]]],
                    r[f["units"]] - r[f["giveaway_units"]], r[f["returned_units"]], r[f["giveaway_units"]]))
    return out


def build_state(item_days, ledger):
    """The stock state payload the real writer makes from a fake ledger: the ledger's non-sale moves
    (OPEN, GR, TR, ADJ) plus a sale move per sales row on a channel with a stock location. `units`
    leaves stock as the sales file counts it (net of returns, giveaways included)."""
    moves, received = {}, {}

    def add(day, code, loc, qty):
        key = (code, "PCS", loc)
        moves.setdefault(day, {})[key] = moves.setdefault(day, {}).get(key, Decimal(0)) + Decimal(qty)

    for iso, code, loc, qty, kind in ledger["moves"]:
        add(date.fromisoformat(iso), code, loc, qty)
        if kind == "GR":
            key = (code, loc, iso[:7])
            received[key] = received.get(key, Decimal(0)) + Decimal(qty)
    f = {k: i for i, k in enumerate(item_days["row_fields"])}
    names = [c["name"] for c in item_days["channels"]]
    codes = [r[item_days["item_fields"].index("code")] for r in item_days["items"]]
    for r in item_days["rows"]:
        loc = ledger["sale_locations"].get(names[r[f["channel"]]])
        if loc:
            add(iso_day(item_days["data_from"], r[f["day"]]), codes[r[f["item"]]], loc, -r[f["units"]])
    day0, close = date.fromisoformat(ledger["day0"]), date.fromisoformat(ledger["close"])
    pools = ledger["pools"]
    state = writer.walk_groups(moves, close, pools, snapshot_day=date.fromisoformat(ledger["golive"]))
    header = {"job": "fake", "run_id": "fake", "as_of_local": ledger["close"] + "T23:59:00+08:00",
              "timezone": "Asia/Singapore", "built_from_close_day": close.isoformat()}
    payload = writer.stock_state_payload(state, writer.received_by_pool(received, pools), pools, header, day0, close)
    return json.loads(json.dumps(payload))


def small_raw(base, sales, ledger_moves, close="2026-11-30"):
    """A copy of the fixture with only the given sales rows [(iso day, item, units)] on the marketplace
    and a stock state built by the writer from ledger_moves."""
    raw = copy.deepcopy(base)
    d = raw["item_days"]
    d["data_to"] = close
    codes = sorted({s[1] for s in sales} | {m[1] for m in ledger_moves})
    d["items"] = [[c, "", "", "", ""] for c in codes]
    start = date.fromisoformat(d["data_from"])
    d["rows"] = [[(date.fromisoformat(day) - start).days, 0, codes.index(code), u, 0, 0, 0, 0, 0, 0, 0, 0]
                 for day, code, u in sales]
    ledger = dict(raw["stock_ledger"], moves=ledger_moves, close=close)
    raw["state"], raw["stock_ledger"] = build_state(d, ledger), ledger
    return raw


def longer(raw, sales=None, since="2025-02-01"):
    """The same files as they would be if the Hub held sales from `since` on: the extra sales [(item, iso day, units)], the fixture's
    own when none are given, are at the MG till, and what was in stock at the start was there already."""
    raw = copy.deepcopy(raw)
    d, ledger = raw["item_days"], raw["stock_ledger"]
    start, codes = date.fromisoformat(since), [r[0] for r in d["items"]]
    more = [x for x in (raw["earlier_sales"] if sales is None else sales) if x[1] >= since]
    for code in [x[0] for x in more]:
        if code not in codes:
            codes.append(code)
            d["items"].append([code, "", "", "", ""])
    moved, till = (date.fromisoformat(d["data_from"]) - start).days, [c["name"] for c in d["channels"]].index("mg_pos")
    d["rows"] = [[(date.fromisoformat(day) - start).days, till, codes.index(code), n] + [0] * 8 for code, day, n in more] + [[r[0] + moved] + r[1:] for r in d["rows"]]
    d["data_from"] = since
    ledger.update(moves=[[since if kind == "OPEN" else day, code, loc, n, kind] for day, code, loc, n, kind in ledger["moves"]], day0=since, golive=since)
    raw["state"] = build_state(d, ledger)
    return raw


def index_attrs(raw):
    ix = raw["index"]
    f = {k: i for i, k in enumerate(ix["item_fields"])}
    return {r[f["code"]].upper(): {k: r[f[k]] for k in f} for r in ix["items"]}


def state_rows(raw, pools):
    st = raw["state"]
    f = {k: i for i, k in enumerate(st["fields"])}
    pool_ids = [p["id"] for p in st["pools"]]
    out = {}
    for r in st["rows"]:
        if pool_ids[r[f["pool"]]] in pools:
            out.setdefault(st["items"][r[f["item"]]].upper(), []).append(
                {"opening": r[f["opening_at_golive"]], "received": sum(r[f["received"]].values()), "qty": r[f["qty_now"]]})
    return out


def open_po(raw):
    p = raw["purchasing"]
    f = {k: i for i, k in enumerate(p["po_fields"])}
    out = {}
    for r in p["po_rows"]:
        code = p["items"][r[f["item"]]].upper()
        out[code] = out.get(code, 0) + r[f["open"]]
    return out


def style_of(code, attrs):
    a = attrs.get(code.upper())
    return (a["brand"] or "Brand missing in AutoCount") + " | " + a["style_code"] if a and a["style_code"] else "item " + code


class BuyingToolsTests(unittest.TestCase):
    def test_an_item_without_a_brand_says_so_in_the_hubs_words(self):
        """#292 row 59: the Hub says "Brand missing in AutoCount" on every page."""
        raw = json.loads(json.dumps(self.raw))
        at = raw["index"]["item_fields"].index("brand")
        for r in raw["index"]["items"]:
            r[at] = ""
        rows = run_node(raw, [{"fn": "byAttr", "opts": {"by": "brand"}}])[0]["rows"]
        self.assertIn("Brand missing in AutoCount", [r["key"] for r in rows])
        self.assertNotIn("(No brand)", json.dumps(rows))

    def test_clear_speed_is_worked_out_once_a_load(self):
        """#292 row 144: Home and Clear speed ask for the same answer at every draw. A new load never meets an old one."""
        raw = json.loads(json.dumps(self.raw))
        f = {k: i for i, k in enumerate(raw["item_days"]["row_fields"])}
        raw["item_days"]["rows"] = [r for r in raw["item_days"]["rows"] if r[f["units"]] < 3]
        got = run_node(self.raw, [{"fn": "kept", "raw": raw}])[0]
        self.assertEqual((got["same"], got["untouched"], got["otherAsk"], got["noPo"]), (True, True, True, None), got)
        self.assertEqual(len(set(got["picked"])), 2, "a page's own pick of the rows is worked out for that pick, never taken from another: %s" % got)
        self.assertNotEqual(got["next"], got["first"])
        self.assertEqual(got["newModel"], got["next"])

    @classmethod
    def setUpClass(cls):
        cls.raw = load_fixture()
        cls.raw["state"] = build_state(cls.raw["item_days"], cls.raw["stock_ledger"])

    def call(self, *calls, raw=None):
        out = run_node(raw or self.raw, list(calls))
        for c, o in zip(calls, out):
            if isinstance(o, dict) and "error" in o and not c.get("expectError"):
                self.fail("call %s failed: %s" % (c, o["error"]))
        return out

    def speed(self, opts=None, **kw):
        return self.call(dict({"fn": "speed", "opts": dict(MARKET, **(opts or {}))}, **kw))[0]

    # ---- Done-when: the owner's example ---------------------------------------------------------

    def test_five_sold_in_two_days_then_out_is_speed_2_5_with_lost_demand(self):
        out = self.speed({"level": "item"})
        r = by_key(out["rows"])["FKB200-BLK-M"]
        self.assertEqual(r["units"], 5)
        self.assertEqual(r["inStockDays"], 2)
        self.assertEqual(r["speed"], 2.5)
        self.assertEqual(r["outDays"], 120)
        self.assertTrue(r["lostDemand"])
        self.assertEqual(r["signal"], "sold 5 in 2 days, out for 120 days")
        # The writer's zero interval starts on 2 Aug, the day the close reached 0: that day sold 2 units.
        self.assertEqual((r["sellOutDays"], r["soldOutOn"]), (2, "2026-08-02"))
        # An open PO does not cancel the flag; its units are shown beside it.
        self.assertEqual(r["onOrder"], 30)
        self.assertEqual(out["period"], {"from": "2026-08-01", "to": "2026-11-30", "days": 122})

    def test_fast_seller_ranks_above_the_slow_200_piece_item_and_units_sort_flips_it(self):
        out = self.speed({"level": "item"})
        rows = by_key(out["rows"])
        fast, slow = rows["FKB200-BLK-M"], rows["FKC300-GRN-L"]
        self.assertEqual(slow["units"], 200)
        self.assertAlmostEqual(slow["speed"], 200 / 122)
        self.assertFalse(slow["lostDemand"])
        self.assertLess(fast["rank"], slow["rank"])
        self.assertEqual(out["rows"][0]["key"], "FKB200-BLK-M")
        by_units = by_key(self.speed({"level": "item", "sort": "units"})["rows"])
        self.assertLess(by_units["FKC300-GRN-L"]["rank"], by_units["FKB200-BLK-M"]["rank"])

    def test_slowest_first_starts_with_what_is_in_stock_and_ends_with_what_is_gone(self):
        fast, slow = self.speed({"level": "item"}), self.speed({"level": "item", "sort": "slowest"})
        ranked = [r for r in slow["rows"] if r["ranked"]]
        here, gone = [r for r in ranked if r["qtyNow"] > 0], [r for r in ranked if r["qtyNow"] <= 0]
        self.assertTrue(here and gone)
        self.assertEqual(ranked, here + gone)
        self.assertEqual([r["speed"] for r in here], sorted(r["speed"] for r in here))
        self.assertEqual([r["rank"] for r in ranked], list(range(1, len(ranked) + 1)))
        self.assertEqual((slow["totals"], sorted(by_key(slow["rows"]))), (fast["totals"], sorted(by_key(fast["rows"]))), "the same rows in another order")

    def test_of_two_that_sell_as_slowly_the_one_with_more_stock_comes_first(self):
        raw = small_raw(self.raw, [("2026-08-05", c, 1) for c in ("ZZ-1", "ZZ-2", "ZZ-3")], [["2026-07-31", c, "ES1", n, "GR"] for c, n in (("ZZ-1", 5), ("ZZ-2", 90), ("ZZ-3", 40))])
        rows = self.speed({"level": "item", "sort": "slowest"}, raw=raw)["rows"]
        self.assertEqual(len({r["speed"] for r in rows}), 1)
        self.assertEqual([(r["key"], r["qtyNow"]) for r in rows], [("ZZ-2", 89), ("ZZ-3", 39), ("ZZ-1", 4)])

    def test_missed_sales_only_has_every_row_with_lost_demand_and_no_other(self):
        rows, missed = self.speed({"level": "item"})["rows"], self.speed({"level": "item", "sort": "missed"})
        self.assertEqual(sorted(by_key(missed["rows"])), sorted(r["key"] for r in rows if r["lostDemand"]))
        self.assertTrue(0 < len(missed["rows"]) < len(rows))
        self.assertEqual([r["lostUnits"] for r in missed["rows"]], sorted((r["lostUnits"] for r in missed["rows"]), reverse=True))
        self.assertEqual(missed["totals"]["units"], sum(r["units"] for r in missed["rows"]))
        # 9 in three days, 7 and 5 in one: neither the order by speed nor its reverse.
        sold = [("2026-08-0%d" % d, "ZZ-9", 3) for d in (1, 2, 3)] + [("2026-08-01", "ZZ-7", 7), ("2026-08-01", "ZZ-5", 5)]
        raw = small_raw(self.raw, sold, [["2026-07-31", "ZZ-%d" % n, "ES1", n, "GR"] for n in (5, 7, 9)])
        self.assertEqual([[r["key"] for r in self.speed({"level": "item", "sort": x}, raw=raw)["rows"]] for x in ("speed", "missed")], [["ZZ-7", "ZZ-5", "ZZ-9"], ["ZZ-9", "ZZ-7", "ZZ-5"]])
        bad = self.call({"fn": "speed", "opts": dict(MARKET, sort="constructor"), "expectError": True})[0]
        self.assertEqual(bad["error"], "sort")

    def test_a_whole_product_is_every_style_number_of_one_name_and_adds_up_to_its_items(self):
        raw = copy.deepcopy(self.raw)
        f = {k: i for i, k in enumerate(raw["index"]["item_fields"])}
        rows = {r[f["code"]]: r for r in raw["index"]["items"]}
        a, b = rows["FKB200-BLK-M"], rows["FKC300-GRN-L"]
        a[f["style_name"]], b[f["style_name"]], b[f["brand"]] = "MENS MADE-UP TEE", "WOMENS MADE-UP TEE", a[f["brand"]]
        self.assertNotEqual(a[f["style_code"]], b[f["style_code"]])
        items, products, styles = (self.speed({"level": x}, raw=raw) for x in ("item", "product", "style"))
        of, both = by_key(items["rows"]), next(r for r in products["rows"] if "MADEUPTEE" in r["key"])
        codes = [c for c, r in rows.items() if r[f["brand"]] == a[f["brand"]] and r[f["style_code"]] in (a[f["style_code"]], b[f["style_code"]]) and c in of]
        self.assertEqual((both["units"], both["qtyNow"]), (sum(of[c]["units"] for c in codes), sum(of[c]["qtyNow"] for c in codes)))
        self.assertGreater(both["units"], 200)
        self.assertLess(len(products["rows"]), len(styles["rows"]))
        self.assertEqual([products["totals"][k] for k in ("units", "qtyNow", "onOrder")], [items["totals"][k] for k in ("units", "qtyNow", "onOrder")])

    # ---- Done-when: sell-through ---------------------------------------------------------------

    def test_sell_through_is_units_sold_over_opening_plus_received(self):
        rows = by_key(self.speed({"level": "item"})["rows"])
        self.assertEqual(rows["FKC300-GRN-L"]["sellThrough"], {"sold": 200, "notBack": 0, "base": 300, "pct": 200 / 300})
        # Received into wholesale, sold from e-sales after a transfer: the base is the whole company's.
        self.assertEqual(rows["FKB200-BLK-M"]["sellThrough"], {"sold": 5, "notBack": 0, "base": 5, "pct": 1})
        # 12 marketplace + 3 Shopify sold, over 10 + 20 (e-sales) + 4 (Shopify) held or received.
        self.assertEqual(rows["FKA100-RED-S"]["sellThrough"], {"sold": 15, "notBack": 0, "base": 34, "pct": 15 / 34})
        # Nothing at go-live and nothing received: no percentage, never a division by zero.
        self.assertIsNone(rows["FKD400-ADJ-S"]["sellThrough"]["pct"])

    def test_sell_through_is_all_channels_over_all_pools_whatever_the_channel_filter(self):
        all_ch = [c["name"] for c in self.raw["item_days"]["channels"]]
        all_pools = [p["id"] for p in self.raw["state"]["pools"]]
        sold, base = {}, {}
        for _day, item, dem, _ret, _gv in demand_rows(self.raw, all_ch):
            sold[item.upper()] = sold.get(item.upper(), 0) + dem
        for item, rows in state_rows(self.raw, all_pools).items():
            base[item] = sum(r["opening"] + r["received"] for r in rows)
        for channels, pool_list in ((["marketplace"], ["esales"]), (["marketplace", "shopify"], ["esales", "shopify"])):
            out = self.speed({"level": "item", "channels": channels})
            self.assertEqual(out["pools"], pool_list)
            for r in out["rows"]:
                st = r["sellThrough"]
                self.assertEqual(st["sold"], sold.get(r["key"], 0), r["key"])
                self.assertEqual(st["base"], base.get(r["key"], 0), r["key"])
                self.assertEqual(st["pct"], st["sold"] / st["base"] if st["base"] > 0 else None, r["key"])
            # Stock now follows the selected pools only.
            qty = {k: sum(x["qty"] for x in v) for k, v in state_rows(self.raw, pool_list).items()}
            for r in out["rows"]:
                self.assertEqual(r["qtyNow"], qty.get(r["key"], 0), r["key"])

    # ---- Done-when: style roll-up ----------------------------------------------------------------

    def test_style_colour_and_size_rollups_total_the_item_rows(self):
        attrs = index_attrs(self.raw)
        outs = {lv: self.speed({"level": lv}) for lv in ("item", "size", "colour", "style")}
        keys = ("items", "units", "returned", "giveaway", "sold", "base", "qtyNow", "onOrder")
        for lv, out in outs.items():
            self.assertEqual({k: out["totals"][k] for k in keys}, {k: outs["item"]["totals"][k] for k in keys}, lv)
            summed = {k: 0 for k in keys}
            for r in out["rows"]:
                for k in ("items", "units", "returned", "giveaway", "qtyNow", "onOrder"):
                    summed[k] += r[k]
                summed["sold"] += r["sellThrough"]["sold"]
                summed["base"] += r["sellThrough"]["base"]
            self.assertEqual(summed, {k: out["totals"][k] for k in keys}, lv)
        # Each style row equals the sum of its own item rows.
        items = outs["item"]["rows"]
        for s in outs["style"]["rows"]:
            mine = [r for r in items if style_of(r["key"], attrs) == s["key"]]
            self.assertTrue(mine, s["key"])
            for k in ("units", "returned", "giveaway", "qtyNow", "onOrder", "items"):
                self.assertEqual(s[k], sum(r[k] for r in mine) if k != "items" else len(mine), (s["key"], k))
        # Independent units total: every marketplace demand row is in exactly one row.
        self.assertEqual(outs["style"]["totals"]["units"], sum(r[2] for r in demand_rows(self.raw, ["marketplace"])))
        self.assertEqual(outs["style"]["totals"]["onOrder"],
                         sum(v for k, v in open_po(self.raw).items() if k in {r["key"] for r in items}))

    def test_a_style_is_in_stock_while_any_of_its_items_is(self):
        styles = by_key(self.speed({"level": "style"})["rows"])
        a = styles["FAKEBRAND | FKA100"]
        self.assertEqual((a["items"], a["units"], a["inStockDays"], a["outDays"]), (3, 38, 122, 0))
        self.assertFalse(a["lostDemand"])
        sizes = by_key(self.speed({"level": "size"})["rows"])
        m = sizes["FAKEBRAND | FKA100 | M"]
        # RED-M is out 15 Aug - 10 Sep, BLU-M is in stock 10-29 Aug: the size is out 30 Aug - 10 Sep only.
        self.assertEqual((m["items"], m["units"], m["inStockDays"], m["outDays"]), (2, 26, 110, 12))
        red_m = by_key(self.speed({"level": "item"})["rows"])["FKA100-RED-M"]
        self.assertEqual((red_m["inStockDays"], red_m["outDays"]), (95, 27))
        self.assertEqual(m["label"]["size"], "M")
        colours = by_key(self.speed({"level": "colour"})["rows"])
        self.assertEqual(colours["FAKEBRAND | FKA100 | BLUE"]["units"], 8)
        self.assertEqual(colours["FAKEBRAND | FKA100 | RED"]["units"], 30)

    # ---- Lost demand rules ------------------------------------------------------------------------

    def test_lost_demand_needs_a_fast_sell_out_and_still_out(self):
        rows = by_key(self.speed({"level": "item"})["rows"])
        self.assertFalse(rows["FKA100-BLU-M"]["lostDemand"])   # 20 days to sell out
        self.assertEqual(rows["FKA100-BLU-M"]["sellOutDays"], 20)
        self.assertFalse(rows["FKA100-RED-M"]["lostDemand"])   # out, then restocked
        self.assertEqual(rows["FKA100-RED-M"]["outDays"], 27)
        self.assertFalse(rows["FKG700-NEG-S"]["lostDemand"])   # long spell before going out
        wider = by_key(self.speed({"level": "item", "lostWithinDays": 20})["rows"])
        self.assertTrue(wider["FKA100-BLU-M"]["lostDemand"])
        self.assertEqual(wider["FKA100-BLU-M"]["signal"], "sold 8 in 20 days, out for 93 days")
        self.assertEqual(self.speed({"level": "item"})["counts"]["lostDemand"], 1)

    def test_a_stock_out_with_no_sales_in_the_spell_is_not_lost_demand(self):
        # 5 in on 1 Aug, all moved out by transfer on 2 Aug, nothing sold: a stock-out, but no demand.
        raw = small_raw(self.raw, [], [["2026-08-01", "FKB200-BLK-M", "ES1", 5, "GR"],
                                       ["2026-08-02", "FKB200-BLK-M", "ES1", -5, "TR"]])
        r = by_key(self.call({"fn": "speed", "opts": dict(MARKET, level="item")}, raw=raw)[0]["rows"])["FKB200-BLK-M"]
        self.assertEqual((r["units"], r["inStockDays"], r["speed"], r["sellOutDays"]), (0, 2, 0, 2))
        self.assertEqual((r["lostDemand"], r["signal"]), (False, ""))

    def test_sell_outs_built_by_the_real_writer(self):
        """G2 #434 finding 1: the writer starts a zero interval on the day the close reaches 0. That day
        opened with stock and holds the last sales, so it counts as a day in stock."""
        ledger = [["2026-08-01", "FKA-A", "ES1", 5, "GR"], ["2026-08-01", "FKA-B", "ES1", 5, "GR"],
                  ["2026-08-01", "FKA-C", "ES1", 5, "GR"], ["2026-08-01", "FKA-D", "ES1", 5, "GR"]]
        sales = [("2026-08-01", "FKA-A", 3), ("2026-08-02", "FKA-A", 2),   # A: 3 then 2, then out
                 ("2026-08-02", "FKA-B", 5),                               # B: all 5 on day 2, then out
                 ("2026-08-01", "FKA-C", 5),                               # C: in and out on the same day
                 ("2026-08-01", "FKA-D", 2), ("2026-11-30", "FKA-D", 3)]   # D: sold out on the close day
        raw = small_raw(self.raw, sales, ledger)
        st = raw["state"]
        day0 = date.fromisoformat(st["day0"])
        iv = {st["items"][r[0]]: r[3] for r in st["rows"]}
        first = {st["items"][r[0]]: r[2] for r in st["rows"]}
        self.assertEqual(iv["FKA-A"], [[(date(2026, 8, 2) - day0).days, (date(2026, 11, 30) - day0).days]])
        self.assertIsNone(first["FKA-C"])   # the writer only starts stock on a positive close (L8 later)
        out = self.call({"fn": "speed", "opts": dict(MARKET, level="item")}, raw=raw)[0]
        rows = by_key(out["rows"])
        a, b, c, d = rows["FKA-A"], rows["FKA-B"], rows["FKA-C"], rows["FKA-D"]
        self.assertEqual((a["inStockDays"], a["speed"], a["sellOutDays"], a["soldOutOn"]), (2, 2.5, 2, "2026-08-02"))
        self.assertEqual((a["lostDemand"], a["signal"], a["outDays"]), (True, "sold 5 in 2 days, out for 120 days", 120))
        self.assertEqual((b["inStockDays"], b["speed"], b["lostDemand"], b["ranked"]), (2, 2.5, True, True))
        self.assertEqual(b["signal"], "sold 5 in 2 days, out for 120 days")
        self.assertNotIn("few_days", b["flags"])
        self.assertEqual((c["inStockDays"], c["ranked"]), (None, False))
        self.assertIn("no_stock_history", c["flags"])
        self.assertEqual((d["inStockDays"], d["outDays"], d["sellOutDays"], d["soldOutOn"]), (122, 0, 122, "2026-11-30"))
        self.assertFalse(d["lostDemand"])   # 122 days is not a fast sell-out
        fast = by_key(self.call({"fn": "speed", "opts": dict(MARKET, level="item", lostWithinDays=200)}, raw=raw)[0]["rows"])
        self.assertEqual(fast["FKA-D"]["signal"], "sold 5 in 122 days, sold out on the close day")
        # A and B (5 sold in 2 days) rank first, above every slower item.
        self.assertEqual([r["key"] for r in out["rows"][:2]], ["FKA-A", "FKA-B"])
        self.assertTrue(any("include the day it sold out" in n for n in out["notes"]))

    # ---- Edge cases ---------------------------------------------------------------------------------

    def test_no_stock_history_is_shown_unranked_and_still_counted(self):
        out = self.speed({"level": "item"})
        rows = by_key(out["rows"])
        for code, units in (("FKE500-NOS-M", 6), ("FK-UNKNOWN-9", 1)):
            r = rows[code]
            self.assertEqual((r["units"], r["inStockDays"], r["speed"], r["ranked"], r["rank"]), (units, None, None, False, None))
            self.assertIn("no_stock_history", r["flags"])
        self.assertIn("not_in_index", rows["FK-UNKNOWN-9"]["flags"])
        self.assertEqual(out["counts"]["noStockHistory"], 2)
        # Unranked rows come after every ranked row.
        ranked_flags = [r["ranked"] for r in out["rows"]]
        self.assertEqual(ranked_flags, sorted(ranked_flags, reverse=True))

    def test_stock_from_a_manual_adjustment_only_is_flagged_not_hidden(self):
        out = self.speed({"level": "item"})
        r = by_key(out["rows"])["FKD400-ADJ-S"]
        self.assertEqual((r["units"], r["inStockDays"], r["outDays"], r["speed"]), (0, 77, 0, 0))
        self.assertIn("stock_source_unclear", r["flags"])
        self.assertIn("few_sales", r["flags"])
        self.assertTrue(r["ranked"])
        # Go-live stock or a goods receipt explains the stock: not flagged.
        for code in ("FKC300-GRN-L", "FKF600-RET-L", "FKB200-BLK-M"):
            self.assertNotIn("stock_source_unclear", by_key(out["rows"])[code]["flags"], code)
        self.assertTrue(any("manual adjustments" in n for n in out["notes"]))
        # The flag rolls up to the style.
        self.assertIn("stock_source_unclear", by_key(self.speed({"level": "style"})["rows"])["FAKEBRAND | FKD400"]["flags"])

    def test_trusted_intervals_are_used_when_the_file_has_them(self):
        raw = copy.deepcopy(self.raw)
        st = raw["state"]
        # The L8 writer appends three fields together (no adjustment units here: the 10% rule keeps every ex row).
        st["fields"] = st["fields"] + ["zero_intervals_ex_adjust", "adjust_days", "adjust_units"]
        day0 = date.fromisoformat(st["day0"])
        for r in st["rows"]:
            r.extend([r[st["fields"].index("zero_intervals")], 0, 0])
            if st["items"][r[0]] == "FKD400-ADJ-S":
                r[-3] = [[(date(2026, 10, 1) - day0).days, (date(2026, 11, 30) - day0).days]]   # zero_intervals_ex_adjust
        out = self.call({"fn": "speed", "opts": dict(MARKET, level="item")}, raw=raw)[0]
        r = by_key(out["rows"])["FKD400-ADJ-S"]
        self.assertEqual((r["inStockDays"], r["outDays"]), (17, 60))   # 15 Sep - 1 Oct in, 2 Oct - 30 Nov out
        self.assertTrue(any("leave out manual adjustments" in n for n in out["notes"]))
        self.assertFalse(any("had no adjusted intervals" in n for n in out["notes"]))
        self.assertEqual(by_key(out["rows"])["FKB200-BLK-M"]["speed"], 2.5)

    def test_a_row_without_trusted_intervals_falls_back_to_its_raw_intervals(self):
        raw = copy.deepcopy(self.raw)
        st = raw["state"]
        # The L8 writer appends three fields together (no adjustment units here: the 10% rule keeps every ex row).
        st["fields"] = st["fields"] + ["zero_intervals_ex_adjust", "adjust_days", "adjust_units"]
        for r in st["rows"]:
            r.extend([None if st["items"][r[0]] == "FKB200-BLK-M" else r[st["fields"].index("zero_intervals")], 0, 0])
        out = self.call({"fn": "speed", "opts": dict(MARKET, level="item")}, raw=raw)[0]
        r = by_key(out["rows"])["FKB200-BLK-M"]
        self.assertEqual((r["inStockDays"], r["outDays"], r["lostDemand"]), (2, 120, True))   # not "always in stock"
        self.assertIn("2 stock rows had no adjusted intervals, so their raw intervals were used.", out["notes"])

    def test_returns_and_giveaways(self):
        out = self.speed({"level": "item"})
        rows = by_key(out["rows"])
        f = rows["FKF600-RET-L"]
        self.assertEqual((f["units"], f["returned"], f["giveaway"]), (3, 1, 1))
        self.assertEqual(f["speed"], 3 / 122)
        h = rows["FKH800-RTN-XL"]
        self.assertEqual((h["units"], h["returned"], h["speed"]), (-2, 2, 0))
        self.assertIn("returns_exceed_sales", h["flags"])
        self.assertNotIn("returns_exceed_sales", f["flags"])

    def test_negative_stock_now_is_flagged_check_stock(self):
        rows = by_key(self.speed({"level": "item"})["rows"])
        self.assertIn("check_stock", rows["FKG700-NEG-S"]["flags"])
        self.assertEqual(rows["FKG700-NEG-S"]["qtyNow"], -4)

    def test_units_sold_on_a_day_out_all_day_are_flagged(self):
        rows = by_key(self.speed({"level": "item"})["rows"])
        g = rows["FKG700-NEG-S"]   # sold out on 15 Aug (6 sold that day, in stock); 1 more on 1 Sep while out
        self.assertEqual((g["units"], g["soldWhileOut"], g["sellOutDays"], g["soldOutOn"]), (7, 1, 44, "2026-08-15"))
        self.assertIn("sold_while_out", g["flags"])
        b = rows["FKB200-BLK-M"]   # its last 2 units sold on the sell-out day itself: not "while out"
        self.assertEqual(b["soldWhileOut"], 0)
        self.assertNotIn("sold_while_out", b["flags"])
        self.assertIsNone(rows["FKE500-NOS-M"]["soldWhileOut"])
        self.assertNotIn("check_stock", rows["FKC300-GRN-L"]["flags"])

    def test_too_few_days_in_stock_is_shown_but_not_ranked_unless_it_sold_out(self):
        window = {"level": "item", "from": "2026-08-28", "to": "2026-09-05"}
        out = self.speed(window)
        r = by_key(out["rows"])["FKA100-BLU-M"]   # in stock 28-29 Aug, then out (not lost demand)
        self.assertEqual((r["inStockDays"], r["units"], r["ranked"], r["rank"]), (2, 2, False, None))
        self.assertIn("few_days", r["flags"])
        self.assertGreaterEqual(out["counts"]["fewDays"], 1)
        self.assertTrue(by_key(self.speed(dict(window, minDays=2))["rows"])["FKA100-BLU-M"]["ranked"])
        # The owner's example has 2 days in stock too, but a sell-out is a demand signal: it ranks.
        b = by_key(self.speed({"level": "item"})["rows"])["FKB200-BLK-M"]
        self.assertEqual((b["inStockDays"], b["ranked"]), (2, True))
        self.assertNotIn("few_days", b["flags"])
        # Out for the whole period: no days in stock, so no speed and no rank, even with lost demand.
        late = by_key(self.speed({"level": "item", "from": "2026-09-01"})["rows"])["FKB200-BLK-M"]
        self.assertEqual((late["inStockDays"], late["speed"], late["ranked"], late["lostDemand"]), (0, None, False, True))

    def test_period_is_clipped_to_days_both_files_hold(self):
        out = self.speed({"level": "item", "from": "2026-01-01", "to": "2027-06-30"})
        self.assertEqual(out["period"], {"from": "2026-08-01", "to": "2026-11-30", "days": 122})
        bad = self.call({"fn": "speed", "opts": dict(MARKET, **{"from": "2027-01-01"}), "expectError": True})[0]
        self.assertEqual(bad["error"], "period")

    def test_channel_and_attribute_filters(self):
        out = self.speed({"level": "item", "channels": ["shopify"]})
        rows = by_key(out["rows"])
        self.assertEqual(out["pools"], ["shopify"])
        self.assertEqual((rows["FKA100-RED-S"]["units"], rows["FKA100-RED-S"]["inStockDays"]), (3, 122))
        self.assertEqual(set(rows), {"FKA100-RED-S"})
        stores = self.speed({"level": "item", "channels": ["mg_pos"]})
        self.assertEqual(stores["pools"], ["retail_network", "outlets"])
        self.assertTrue(any("both store pools" in n for n in stores["notes"]))
        t = self.speed({"level": "style", "filter": {"brand": "testco"}})
        self.assertEqual([r["key"] for r in t["rows"]], ["item FK-NOSTYLE-1"])
        bad = self.call({"fn": "speed", "opts": {"channels": ["fax"]}, "expectError": True},
                        {"fn": "speed", "opts": {"pools": ["nowhere"]}, "expectError": True},
                        {"fn": "speed", "opts": {"level": "planet"}, "expectError": True},
                        {"fn": "speed", "opts": {"filter": {"price": 1}}, "expectError": True})
        self.assertEqual([b["error"] for b in bad], ["channel", "pool", "level", "filter"])

    # ---- Other buying tools -------------------------------------------------------------------------

    def test_sales_by_size_totals_equal_sales_by_item(self):
        by_size, by_item = self.call({"fn": "byAttr", "opts": {"by": "size"}}, {"fn": "byAttr", "opts": {"by": "item"}})
        all_ch = [c["name"] for c in self.raw["item_days"]["channels"]]
        rows = demand_rows(self.raw, all_ch)
        self.assertEqual(by_size["totals"], by_item["totals"])
        self.assertEqual(by_size["totals"]["units"], sum(r[2] for r in rows))
        self.assertEqual(sum(r["units"] for r in by_size["rows"]), by_size["totals"]["units"])
        self.assertEqual([r["key"] for r in by_size["rows"]], ["S", "M", "L", "XL", "(blank)", "(not in item list)"])
        attrs = index_attrs(self.raw)
        for r in by_size["rows"]:
            expect = sum(x[2] for x in rows if (attrs[x[1].upper()]["size"] or "(blank)" if x[1].upper() in attrs
                                                 else "(not in item list)") == r["key"])
            self.assertEqual(r["units"], expect, r["key"])

    def test_season_history_flags_complete_seasons(self):
        out = self.call({"fn": "seasons", "opts": MARKET})[0]
        self.assertEqual([(s["season"], s["complete"]) for s in out["seasons"]], [("26FW", False)], "the file starts on the first day of a season that still runs")
        self.assertEqual(out["seasons"][0]["total"], sum(r[2] for r in demand_rows(self.raw, ["marketplace"])))
        self.assertIn("The Hub's sales by size start on 1 August 2026.", out["notes"][0])
        s = {x["season"]: x for x in self.call({"fn": "seasons", "opts": {}}, raw=longer(self.raw, since="2025-03-10"))[0]["seasons"]}
        self.assertEqual([(k, x["complete"], len(x["months"])) for k, x in s.items()], [("25SS", False, 5), ("25FW", True, 6), ("26SS", True, 6), ("26FW", False, 4)])
        self.assertTrue(s["25SS"]["months"][0]["partial"], "March 2025 starts late")
        self.assertEqual({m["month"]: m["units"] for m in s["26SS"]["months"]}["2026-05"], 0)
        self.assertEqual({r["key"]: r["units"] for r in s["26SS"]["rows"]}, {"S": 15, "M": 15, "L": 30})
        self.assertEqual(self.call({"fn": "season", "months": ["2026-01", "2026-02", "2026-07", "2026-08", "2027-01"]})[0],
                         ["25FW", "26SS", "26SS", "26FW", "26FW"])

    def test_season_codes_sort_by_season_order_on_the_page(self):
        # G2 PR 533 L2 (#292 row 11): 25SS (Feb-Jul 2025) comes before 25FW (Aug 2025-Jan 2026); as text 25FW sorted first.
        out = self.call({"fn": "seasonSort", "opts": {}}, raw=longer(self.raw))[0]
        self.assertEqual(out["firstMonths"], ["2026-08", "2026-02", "2025-08", "2025-02"])
        self.assertEqual(out["kind"], "date")
        self.assertEqual(out["asc"], ["25SS", "25FW", "26SS", "26FW"])
        self.assertEqual(out["desc"], ["26FW", "26SS", "25FW", "25SS"])

    def test_the_old_autocount_is_in_no_tool(self):
        """#292 row 265: its sales have no shop and no channel, so no season, no size split and no order starts from them."""
        self.assertNotRegex(MODULE.read_text(encoding="utf-8"), r"(?i)ac1|old book|go-live; the shops")

    def test_open_po_by_size(self):
        out = self.call({"fn": "po", "opts": {}})[0]
        rows = by_key(out["rows"])
        self.assertEqual({k: (r["ordered"], r["received"], r["open"]) for k, r in rows.items()},
                         {"M": (62, 22, 40), "L": (50, 50, 0), "(blank)": (4, 0, 4), "(not in item list)": (9, 0, 9)})
        self.assertEqual(out["totals"]["open"], sum(open_po(self.raw).values()))
        self.assertEqual([r["key"] for r in out["rows"]], ["M", "L", "(blank)", "(not in item list)"])
        brand = self.call({"fn": "po", "opts": {"filter": {"brand": "FAKEBRAND"}}})[0]
        self.assertEqual(brand["totals"], {"ordered": 112, "received": 72, "open": 40})

    def test_size_split_sums_to_100_with_its_method_and_inputs(self):
        out = self.call({"fn": "split", "opts": {}}, raw=longer(self.raw))[0]
        pct = {r["key"]: r["pct"] for r in out["rows"]}
        # Hand sums: 26SS (x3) S15 M15 L30; 25FW (x2) S3 M5 L2; 25SS (x1) S10 M20 L10. The 4 units not in today's item
        # list are not a size: left out of the share and named in a note.
        shares = {k: (3 * a / 60 + 2 * b / 10 + c / 40) / 6 for k, a, b, c in (("S", 15, 3, 10), ("M", 15, 5, 20), ("L", 30, 2, 10))}
        self.assertEqual(pct, {"S": 26.7, "M": 37.5, "L": 35.8})
        for k, v in shares.items():
            self.assertAlmostEqual(pct[k], v * 100, delta=0.051)
        self.assertIn("25SS: 4 units not in today's item list left out of the split.", out["notes"])
        self.assertEqual(out["inputs"][2]["units"]["(not in item list)"], 4)
        self.assertEqual(round(sum(pct.values()) * 10), 1000)
        self.assertEqual((out["label"], out["reason"]), ("Suggestion", None))
        self.assertIn("26SS x3, 25FW x2, 25SS x1", out["method"])
        self.assertEqual([(i["season"], i["weight"], i["corrected"]) for i in out["inputs"]], [("26SS", 3, False), ("25FW", 2, False), ("25SS", 1, False)])
        fewer = self.call({"fn": "split", "opts": {}}, raw=longer(self.raw, since="2025-08-01"))[0]
        self.assertIn("Only 2 complete seasons with sales; 3 were asked for.", fewer["notes"])

    def test_no_whole_season_says_when_the_first_one_ends(self):
        """#292 row 265: without the old AutoCount there is no whole season yet, and the page says so."""
        out = self.call({"fn": "split", "opts": {}})[0]
        self.assertEqual((out["rows"], out["inputs"]), ([], []))
        self.assertEqual(out["reason"], "No size split yet: it needs a whole season of sales. The Hub's sales by size start on 1 August 2026. The first whole season is 26FW, which ends on 31 January 2027.")
        late = self.call({"fn": "split", "opts": {}}, raw=longer(self.raw, since="2026-07-20"))[0]["reason"]
        self.assertTrue(late.endswith("start on 20 July 2026. The first whole season is 26FW, which ends on 31 January 2027."), late)
        none = self.call({"fn": "split", "opts": {"filter": {"brand": "NO SUCH BRAND"}}}, raw=longer(self.raw))[0]
        self.assertEqual(none["reason"], "No size split: none of these items sold in a whole season the Hub holds.")

    def test_size_split_rounding_always_sums_to_exactly_100(self):
        # Three equal sizes: 33.3 + 33.3 + 33.3 would be 99.9.
        raw = longer(self.raw, [(c, "2026-03-15", 7) for c in ("FKA100-RED-S", "FKA100-RED-M", "FKC300-GRN-L")], since="2026-02-01")
        out = self.call({"fn": "split", "opts": {}, "noState": True}, raw=raw)[0]
        self.assertEqual(sorted(r["pct"] for r in out["rows"]), [33.3, 33.3, 33.4])

    def test_size_split_corrects_seasons_for_stock_outs(self):
        # A complete season (26FW, 184 days): size S in stock all season sold 184; size M in stock
        # 46 days sold 46. Raw split 80/20; per day in stock both sell 1 a day, so 50/50.
        # The stock state comes from the real writer: M's close reaches 0 on its 46th day (15 Sep), which
        # still counts as a day in stock.
        start = date(2026, 8, 1)
        sales = [((start + timedelta(days=k)).isoformat(), "FKA100-RED-S", 1) for k in range(184)] + \
                [((start + timedelta(days=k)).isoformat(), "FKA100-RED-M", 1) for k in range(46)]
        raw = small_raw(self.raw, sales, [["2026-08-01", "FKA100-RED-S", "ES1", 184, "GR"],
                                          ["2026-08-01", "FKA100-RED-M", "ES1", 46, "GR"]], close="2027-01-31")
        out = self.call({"fn": "split", "opts": MARKET}, raw=raw)[0]
        self.assertEqual({r["key"]: r["pct"] for r in out["rows"]}, {"S": 50.0, "M": 50.0})
        self.assertEqual(out["inputs"][0]["season"], "26FW")
        self.assertTrue(out["inputs"][0]["corrected"])
        self.assertEqual(out["inputs"][0]["units"], {"S": 184, "M": 46})
        raw_split = self.call({"fn": "split", "opts": MARKET, "noState": True}, raw=raw)[0]
        self.assertEqual({r["key"]: r["pct"] for r in raw_split["rows"]}, {"S": 80.0, "M": 20.0})

    def test_the_notes_on_open_units_name_the_goods_that_arrived_without_an_order_link(self):
        """Those units are out of `open` already, so ordered less received is not it. A file from before has no such field."""
        rule, more = "ordered - received on each PO line, never below 0", ", less units that arrived without an order link. They come off the oldest open order of the same item and vendor"
        calls = [{"fn": "po", "opts": {}}, {"fn": "stock", "opts": {}}]
        raw = copy.deepcopy(self.raw)
        p = raw["purchasing"]
        for i, name in reversed(list(enumerate(p["po_fields"]))):
            if name == "arrived_unlinked":
                p["po_fields"].pop(i)
                p["po_rows"] = [r[:i] + r[i + 1:] for r in p["po_rows"]]
        before = [json.dumps(x["notes"]) for x in self.call(*calls, raw=raw)]
        p["po_fields"].append("arrived_unlinked")
        p["po_rows"] = [[*r, 0] for r in p["po_rows"]]
        for old, new in zip(before, [json.dumps(x["notes"]) for x in self.call(*calls, raw=raw)], strict=True):
            self.assertIn(rule + ".", old)
            self.assertIn(rule + more + ".", new)

    # ---- Contracts ------------------------------------------------------------------------------------

    def test_fields_are_read_by_name(self):
        raw = copy.deepcopy(self.raw)
        st = raw["state"]
        order = list(reversed(st["fields"]))
        st["rows"] = [[r[st["fields"].index(k)] for k in order] for r in st["rows"]]
        st["fields"] = order
        d = raw["item_days"]
        rorder = list(reversed(d["row_fields"]))
        d["rows"] = [[r[d["row_fields"].index(k)] for k in rorder] for r in d["rows"]]
        d["row_fields"] = rorder
        p = raw["purchasing"]
        porder = list(reversed(p["po_fields"]))
        p["po_rows"] = [[r[p["po_fields"].index(k)] for k in porder] for r in p["po_rows"]]
        p["po_fields"] = porder
        ix = raw["index"]
        iorder = list(reversed(ix["item_fields"]))
        ix["items"] = [[r[ix["item_fields"].index(k)] for k in iorder] for r in ix["items"]]
        ix["item_fields"] = iorder
        calls = [{"fn": "speed", "opts": dict(MARKET, level="size")}, {"fn": "po", "opts": {}}]
        self.assertEqual(self.call(*calls, raw=raw), self.call(*calls))

    def test_wrong_schema_version_or_missing_field_is_refused(self):
        cases = []
        for name, key, err in (("item_days", "schema", "item_days_schema"), ("item_days", "version", "item_days_version"),
                               ("index", "schema", "index_schema"), ("state", "schema_version", "stock_state_version"),
                               ("purchasing", "schema", "purchasing_schema")):
            part = copy.deepcopy(self.raw[name])
            part[key] = 2 if "version" in key else "xb.other"
            cases.append(({name: part}, err))
        st = copy.deepcopy(self.raw["state"])
        st["fields"] = [f for f in st["fields"] if f != "zero_intervals"]
        cases.append(({"state": st}, "shape"))
        calls = [{"fn": "speed", "opts": {}, "raw": c, "expectError": True} for c, _ in cases]
        self.assertEqual([o.get("error") for o in self.call(*calls)], [e for _, e in cases])

    def test_module_has_no_page_network_storage_or_clock_access(self):
        # The one thing it takes from elsewhere is the size rule of the other item-list reader (#292 row 143).
        src = MODULE.read_text(encoding="utf-8").replace('require("./top_sellers.js")', "", 1)
        for word in ("fetch(", "XMLHttpRequest", "document.", "window.", "localStorage", "sessionStorage",
                     "Date.now", "new Date()", "require(", "import "):
            self.assertNotIn(word, src, word)
        self.assertIsNone(re.search(r"\bconsole\.", src))


if __name__ == "__main__":
    unittest.main()
