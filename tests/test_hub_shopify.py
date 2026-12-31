"""Offline tests for Shopify's sales as Shopify has them in the Hub (dashboards/hub/hub_shopify.js, #520 row 203).

The real nightly builder makes AutoCount's files from made-up sales lines, the real check against Shopify makes the list from a
made-up shop, and the Hub's own modules run in the page's order. What the shop sold is the second way to every figure.
No network. A missing Node fails the tests.
"""

import copy
import gzip
import json
import subprocess
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_sales_checks_daily as nightly  # noqa: E402
from test_hub_brands import MadeUp  # noqa: E402

DRIVER = r"""
const D = process.argv[1], hub = (n) => require(D + '/hub/' + n + '.js'), TS = require(D + '/sales_margin_desk/top_sellers.js');
const HM = hub('hub_metrics'), FD = hub('hub_finished'), HN = hub('hub_marketplace'), HB = hub('hub_brands'), HF = hub('hub_figures'), OS = hub('hub_orders'), HS = hub('hub_shopify');
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])), day = HM.dayNum;
const ui = { esc, charts: require(process.argv[1] + '/shared/xb_charts.js'), styles: () => [], grids: () => '', words: { whole: '', alone: () => '' }, tbar: (t, r) => '<h3>' + t + '</h3>' + (r || ''), moreBtn: () => '', moreCls: () => '', shortCls: () => '', allBtn: () => '', isAll: () => true, cls: (v) => (v < 0 ? ' neg' : ''), arrow: String, seg: () => '', guide: () => '' };
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => {
  const job = JSON.parse(s), full = HM.parseItemDays(job.days), cut = FD.cut(job.feed, job.days), given = JSON.stringify(cut);
  const read = job.net ? HN.items(job.net, HN.parse(job.net)) : { block: null, why: 'missing', detail: '' }, docs = job.docs ? OS.read(job.docs, job.days, full) : null;
  const own = { model: HM.parseItemDays(cut.days), feed: HM.parseMarginFeed(cut.feed) };
  const f = HF.of({ days: cut.days, raw: cut.feed, model: own.model, feed: own.feed, read, index: job.index || null, shopify: job.shopify, docs: job.early ? docs : null });
  HB.join(f.rows, docs || { on: false, why: 'loading' });
  const span = (c) => ({ from: day(c.from), to: day(c.to) }), month = (ym) => { const p = HM.monthPeriod(f.model, ym); return { from: p.from, to: p.to }; };
  const view = (c) => HB.view({ model: f.model, rows: f.rows, shared: f.sg, catalogue: f.cat, raw: f.raw, month: c.month, channel: c.channel || 'shopify', compare: true });
  const find = (q) => HB.findOrders(f.rows, f.sg, OS.find(job.feed, q), q);
  const out = job.calls.map((c) => {
    try {
      switch (c.fn) {
        case 'state': return { on: f.shopify.on, why: f.shopify.why, detail: f.shopify.detail, madeAt: f.shopify.madeAt, orders: f.shopify.orders.length, left: f.shopify.left.map((o) => o.number || o.document), site: f.sg.on, last: cut.days.data_to,
          own: f.sg.on || f.model === own.model, untouched: JSON.stringify(cut) === given };
        case 'days': { const t = {}; for (let n = f.model.dataFrom; n <= f.model.dataTo; n++) { const x = HM.totals(f.model, n, n, c.channels || ['shopify'], { itemLinesOnly: true }); if (x.sales) t[HM.dayIso(n)] = x.sales; } return t; }
        case 'span': { const p = span(c); return HM.totals(f.model, p.from, p.to, c.channels || ['shopify'], {}); }
        case 'tile': return HM.homeTiles(f.model, f.feed, { month: c.month, channels: c.channels || ['shopify'] }).tiles;
        case 'summary': return HM.homeSummary(f.model, f.feed, { month: c.month, channels: c.channels || ['shopify'] });
        case 'table': return HM.channelGroupTable(f.model, c.month).rows;
        case 'top': { const p = c.from ? span(c) : month(c.month); return TS.buildView(f.ts, null, Object.assign(p, { channels: c.channels || ['shopify'], groupBy: 'category', query: '' })); }
        case 'view': return view(c);
        case 'html': return HB.html(view(c), { tab: c.tab || 'items', open: c.open }, Object.assign({}, ui, { charts: Object.assign({}, ui.charts, { view: () => 'table', away: () => '' }) }));
        case 'file': { const v = view(c); return v.file('items', {}); }
        case 'snapshot': { const v = view(c); return HB.snapshot(v, HB.itemRows(v, {}), 50); }
        case 'find': return find(c.query).map((x) => x.at === undefined ? 'feed' : [f.rows.docs.orders[+String(x.at).slice(1)].number, x.month]);
        case 'order': { const x = find(c.query)[0], p = c.from ? span(c) : null; return { figures: HB.order(f.rows, f.sg, x.at, p), card: HB.orderCard(f.rows, f.sg, x.at, ui, p) }; }
        case 'stores': return { stores: f.stores, compare: HF.storeCompare(f, c.month), note: HS.storesNote(f.shopify) };
        case 'was': return { stores: cut.feed.stores, compare: HM.storeCompare(own.model, cut.feed.stores.views, c.month) };
        case 'basis': return HF.basis(f, { spans: [c.month ? month(c.month) : span(c)], channels: c.channels || ['shopify'] });
        case 'line': return HF.lineHtml(HF.basis(f, { spans: [month(c.month)], channels: c.channels || ['shopify'] }), esc);
        case 'issue': { const p = month(c.month); return HS.month(f.shopify, c.month, HM.totals(f.model, p.from, p.to, ['shopify'], {}).sales, f.model.dataTo); }
        case 'issueHtml': { const p = month(c.month); return HS.issue(f.shopify, c.month, HM.totals(f.model, p.from, p.to, ['shopify'], {}).sales, f.model.dataTo, ui); }
        case 'words': { const C = require(D + '/shared/xb_columns.js').make(hub('hub_words')); return c.columns.map(([k, l]) => C.meaning(k, l)); }
        case 'market': return [f.raw, f.feed];
      }
    } catch (e) { return { error: String(e.stack) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""
MONTHS = ("2026-10", "2026-11")
ITEM, OTHER = "ZP001", "ZP002"
OUR = ("mg", "jbm", "wholesale", "key_account", "esales")


def product(code, units, net, **more):
    return nightly.product(code, units, net, **more)


class Nights(nightly.WholeWay):
    """November 2026 in the shop and in AutoCount. By hand in it, each with GST-free amounts:

    #1001 a refund of 50.00 that AutoCount took off twice; #1002 an exchange for an item AutoCount never sold; #1003 a refund on a
    credit note without an item; #1004 agrees; #1005 never reached AutoCount; #1006 of October, its refund taken off twice too."""

    def setUp(self):
        super().setUp()
        self.shop.orders.clear()
        self.booked = []
        jacket, socks = (ITEM, 1, 10000), (OTHER, 1, 5000)
        self.sell("#1006", "2026-10-20", jacket, socks)
        self.back("#1006", "2026-11-02", OTHER, 5000, twice="2026-10-20")
        self.sell("#1004", "2026-11-05", jacket)
        self.sell("#1001", "2026-11-10", jacket, socks)
        self.back("#1001", "2026-11-14", OTHER, 5000, twice="2026-11-10")
        self.sell("#1003", "2026-11-12", jacket, socks)
        self.shop.event("#1003", "2026-11-18", product(OTHER, -1, -5000, action="RETURN"))
        self.booked.append(self.row("CN", "CN-1003", "2026-11-18", "#1003", item_code="NO-ITEM-CODE", item_description="Refund", item_group="", qty="0", cost="0", subtotal="-50.00"))
        self.sell("#1002", "2026-11-17", jacket)
        self.shop.find("#1002")["edited"] = True
        self.shop.event("#1002", "2026-11-20", product(ITEM, -1, -10000, action="RETURN"), product("ZZ-NEW", 1, 12000))
        self.booked.append(self.row("CN", "CN-1002", "2026-11-20", "#1002", subtotal="-100.00", cost="-40.00", qty="-1"))
        self.shop.order("#1005", "2026-11-23", product(OTHER, 1, 4000))

    # --- the shop and AutoCount
    def row(self, kind, number, day, order, **more):
        return {**self.jacket, "doc_type": kind, "doc_no": number, "doc_date": day, "mp_order_id": order, "order_id": "7" + order[1:], **more}

    def item(self, code, units, cents):
        return {"item_code": code, "item_description": {ITEM: "Test Jacket", OTHER: "Test Socks"}[code], "qty": str(units), "subtotal": f"{cents / 100:.2f}", "cost": f"{units * {ITEM: 40, OTHER: 20}[code]:.2f}"}

    def sell(self, order, day, *lines):
        self.shop.order(order, day, *(product(*line) for line in lines))
        self.booked += [self.row("IV", "IV-" + order[1:], day, order, **self.item(*line)) for line in lines]

    def back(self, order, day, code, cents, twice=None):
        self.shop.event(order, day, product(code, -1, -cents, action="RETURN"))
        self.booked.append(self.row("CN", "CN-" + order[1:], day, order, **self.item(code, -1, -cents)))
        if twice:
            self.booked.append(self.row("IV", "IV-" + order[1:], twice, order, **self.ADJUSTMENT, subtotal=f"-{cents / 100:.2f}"))

    # --- one night
    def night(self, day="2026-12-01", check=True):
        """Build the files of that morning and, with check, make the list from them."""
        folder = self.build(*self.booked, as_of=f"{day}T02:40:11")
        read = lambda name: json.loads(gzip.decompress((folder / name).read_bytes()))  # noqa: E731
        self.files = {"days": read("sales_item_days.json.gz"), "docs": read("sales_order_lines.json.gz"), "feed": json.loads((folder / "sales_margin_feed.json").read_text(encoding="utf-8"))}
        if check:
            self.job(expect="done", day=day, write=False)
            self.made = self.list()
        return self

    def hub(self, *calls, listed="made", today="2026-12-01", **more):
        shopify = {"raw": self.made if listed == "made" else listed, "why": "", "today": today} if listed not in ("missing", "failed", None) else {"raw": None, "why": listed, "today": today}
        p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps({**self.files, "shopify": shopify, "calls": calls, **more}), capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr[-2500:])
        out = json.loads(p.stdout)
        for call, got in zip(calls, out):
            if isinstance(got, dict) and "error" in got:
                self.fail("%s: %s" % (call, got["error"]))
        return out

    def only_a_quiet_order(self):
        """An empty shop but for one order that agrees, for a test that brings its own."""
        self.shop.orders.clear()
        self.booked = []
        self.sell("#4000", "2026-11-05", (ITEM, 1, 10000))

    def list_of_a_later_night(self, files, made):
        """The files of one night beside the list of the next, as when Google Drive still gives the older files."""
        self.night(made)
        self.booked = [row for row in self.booked if row["doc_date"] <= files]
        return self.night(files, check=False)

    def shop_sold(self, last="2026-11-30"):
        """What the shop sold per day, in cents."""
        return {str(day): cents for day, cents in self.shop.per_day(date.fromisoformat(last)).items() if cents}

    def in_month(self, ym, last="2026-11-30"):
        return sum(cents for day, cents in self.shop_sold(last).items() if day[:7] == ym)

    def site(self):
        """SiteGiant's part, for a night on which Shopee and Lazada come from it."""
        price = lambda c: [[ITEM, 1, 0, 0, c, 0, 0, c // 10, 0, 0, 0, 0, 0, c // 3]]  # noqa: E731
        return MadeUp().file([("Shopee", "S-%s-%02d" % (ym, n), "%s-%02d" % (ym, n), price(10000 + n)) for ym in MONTHS for n in range(1, 25)] + [("Lazada", "L-" + ym, ym + "-05", price(30000)) for ym in MONTHS])


class ShopifysOwnFigure(Nights):
    def test_every_page_has_what_the_shop_sold(self):
        """Home, the channel table, Top sellers, Items and brands and Stores: one figure to the cent, whoever gives Shopee and Lazada."""
        self.night()
        self.assertEqual((self.in_month("2026-10"), self.in_month("2026-11")), (15000, 41000), "by hand")
        for net in (None, self.site()):
            for ym in MONTHS:
                want, ask = self.in_month(ym), {"month": ym}
                state, tiles, table, top, view, stores, days = self.hub({"fn": "state"}, {"fn": "tile", **ask}, {"fn": "table", **ask}, {"fn": "top", **ask}, {"fn": "view", **ask}, {"fn": "stores", **ask}, {"fn": "days"}, net=net)
                self.assertEqual((state["on"], state["orders"], state["left"], state["site"], state["untouched"]), (True, 5, [], bool(net), True))
                self.assertEqual(tiles[0]["cents"], want)
                self.assertEqual(next(r for r in table if r["key"] == "shopify")["totals"]["sales"], want)
                self.assertEqual(top["total"]["sales"], want)
                self.assertEqual((view["parts"][0]["total"]["net"], sum(i["net"] for i in view["items"]), view["offItem"]), (want, want, 0), "nothing left on no item")
                self.assertEqual(round(next(m for m in stores["stores"]["months"] if m["month"] == ym)["views"]["shopify"]["sales"] * 100), want)
                self.assertEqual({k: v for k, v in days.items()}, self.shop_sold(), "and every single day")

    def test_without_the_list_home_shows_autocounts(self):
        """The fault this fixes: refunds taken off twice, an exchange and an order AutoCount never got."""
        tile = self.night().hub({"fn": "tile", "month": "2026-11"}, listed="missing")[0][0]
        self.assertEqual(tile["cents"], self.in_month("2026-11") - 5000 - 12000 - 4000)

    def test_a_part_of_a_month_counts_a_refund_on_no_item_on_its_day(self):
        """Row 214: AutoCount has the money by month only, so the days of a From and To date left it out."""
        self.night()
        with_list, without = (self.hub({"fn": "span", "from": "2026-11-12", "to": "2026-11-19"}, listed=x)[0] for x in ("made", "missing"))
        self.assertEqual((with_list["sales"], without["sales"]), (15000 - 5000 + 10000 - 5000, 20000))
        self.assertIsNone(with_list["leftOut"], "nothing is left on no item, so nothing is left out")

    def test_no_other_channel_changes_by_a_cent(self):
        self.night()
        for net in (None, self.site()):
            calls = [{"fn": "market"}, *({"fn": "table", "month": ym} for ym in MONTHS), *({"fn": "tile", "month": ym, "channels": [c]} for ym in MONTHS for c in OUR if c != "jbm"), *({"fn": "days", "channels": [c]} for c in OUR),
                     *({"fn": "view", "month": ym, "channel": c} for ym in MONTHS for c in ("marketplace", "mg", "jbm", "wholesale"))]
            a, b = self.hub(*calls, net=net), self.hub(*calls, net=net, listed="missing")
            for call, x, y in zip(calls, a, b):
                if call["fn"] == "table":
                    for rows in (x, y):
                        rows[:] = [{k: v for k, v in r.items() if k not in ("share", "how")} for r in rows if r["key"] != "shopify"]
                self.assertEqual(json.dumps(x), json.dumps(y), call)

    def test_top_sellers_has_the_same_items(self):
        self.night()
        top, view = self.hub({"fn": "top", "month": "2026-11"}, {"fn": "view", "month": "2026-11"})
        mine = {s["code"]: (s["units"], s["sales"], s["cost"], s["noCost"]) for g in top["groups"] for p in g["products"] for s in p["skus"]}
        self.assertEqual(mine, {i["code"]: (i["units"], i["net"], i["cost"] or 0, i["noCost"]) for i in view["items"]})
        self.assertEqual(mine, {ITEM: (3, 30000, 12000, 0), OTHER: (0, -1000, -2000 + 250, 0), "ZZ-NEW": (1, 12000, 0, 12000)}, "by hand; #1005 has the newest cost of the socks, 2.50 at a till")

    def test_an_item_autocount_never_sold_shows_without_a_cost(self):
        index = {"byCode": {"ZZ-NEW": {"description": "Made-up new coat", "brand": "ZZ Alpha", "category": "JACKETS"}}}
        self.night()
        view, page, basis = self.hub({"fn": "view", "month": "2026-11"}, {"fn": "html", "month": "2026-11"}, {"fn": "basis", "month": "2026-11"}, index=index)
        new = next(i for i in view["items"] if i["code"] == "ZZ-NEW")
        self.assertEqual((new["description"], new["brand"], new["net"], new["cost"], new["margin"], new["without"]), ("Made-up new coat", "ZZ ALPHA", 12000, 0, None, True), "no cost is known, so no margin")
        self.assertIn("No cost", page)
        unknown = next(i for i in self.hub({"fn": "view", "month": "2026-11"}, index={"byCode": {}})[0]["items"] if i["code"] == "ZZ-NEW")
        self.assertEqual(unknown["description"], "Not in the item list")
        for said in (page, " ".join(basis["more"])):
            self.assertIn("No cost in AutoCount for 1 item, S$120.00 of sales: ZZ-NEW.", said)


class TheDifferenceHasItsOwnPlace(Nights):
    def test_autocounts_price_and_returns_stay_and_lead_to_the_net_sale(self):
        self.night()
        view, was = self.hub({"fn": "view", "month": "2026-11"})[0], self.hub({"fn": "view", "month": "2026-11"}, listed="missing")[0]
        t, before = view["parts"][0]["total"], was["parts"][0]["total"]
        for i in view["items"]:
            self.assertEqual((i["price"] or 0) + (i["discounts"] or 0) + (i["returns"] or 0) + (i["shopify_difference"] or 0), i["net"], i["code"])
        old = {i["code"]: i for i in was["items"]}
        self.assertEqual([[i[k] for k in ("price", "discounts", "returns")] for i in view["items"] if i["code"] in old], [[old[i["code"]][k] for k in ("price", "discounts", "returns")] for i in view["items"] if i["code"] in old])
        self.assertEqual(t["net"] - before["net"], sum(i["shopify_difference"] or 0 for i in view["items"]))

    def test_the_column_is_there_only_with_a_difference(self):
        self.night()
        calls = ({"fn": "html", "month": "2026-11", "open": ITEM}, {"fn": "file", "month": "2026-11"}, {"fn": "html", "month": "2026-11", "channel": "mg"})
        (page, file, mg), (page0, file0, _) = self.hub(*calls), self.hub(*calls, listed="missing")
        names = lambda f: [c["label"] for c in f["orders"]["columns"]]  # noqa: E731
        self.assertIn(">Shopify difference<", page)
        self.assertEqual([c for c in names(file) if c not in names(file0)], ["Shopify difference"])
        for h in (mg, page0):
            self.assertNotIn("Shopify difference", h)
        self.assertTrue(all(self.hub({"fn": "words", "columns": [["items", "Shopify difference"], *(["iss-shopify", c] for c in ("Step", "Amount")), *(["iss-shopify-orders", c] for c in ("Order", "Why", "To add", "In AutoCount"))]})[0]), "every title has its words")

    def test_the_excel_sheet_of_orders_adds_up_to_the_table(self):
        self.night()
        file, view = self.hub({"fn": "file", "month": "2026-11"}, {"fn": "view", "month": "2026-11"})
        at = [c["label"] for c in file["orders"]["columns"]]
        rows, total = file["orders"]["rows"][:-1], file["orders"]["rows"][-1]
        cents = lambda r: round(float(r[at.index("Net sale")].replace(",", "").replace("(", "-").replace(")", "")) * 100)  # noqa: E731
        self.assertEqual((sum(map(cents, rows)), cents(total)), (view["parts"][0]["total"]["net"],) * 2)
        mine = [r for r in rows if r[at.index("Figures from")] == "Shopify"]
        self.assertEqual({r[at.index("Order")] for r in mine}, {"#1001", "#1002", "#1003", "#1005"})
        self.assertIn("Shopify difference: Refund taken off twice. To put right in AutoCount.", [r[at.index("Note")] for r in mine])

    def test_ask_claude_gets_it_by_name(self):
        snap = self.night().hub({"fn": "snapshot", "month": "2026-11"})[0]
        self.assertEqual({i["item_code"]: i.get("shopify_difference_sgd") for i in snap["items"]}["ZZ-NEW"], 120)
        self.assertTrue(any(n.startswith("Shopify is checked against Shopify's own sales up to 30 Nov 2026") for n in snap["notes"]))


class OrderLookup(Nights):
    def test_the_difference_stands_with_its_order(self):
        self.night()
        got, span = self.hub({"fn": "order", "query": "#1001"}, {"fn": "order", "query": "1001", "from": "2026-11-13", "to": "2026-11-30"})
        self.assertEqual(got["figures"]["total"]["net"], 10000)
        self.assertEqual(got["figures"]["total"]["shopify_difference"], 5000)
        for part in ("AutoCount: IV-1001, 10 Nov 2026; CN-1001 (credit note), 14 Nov 2026.", "Shopify difference: Refund taken off twice. To put right in AutoCount.", ">Shopify difference<", "The check against Shopify"):
            self.assertIn(part, got["card"])
        self.assertEqual(span["figures"]["total"]["net"], -5000, "only what those days have")
        self.assertNotIn("Shopify difference", span["card"])

    def test_every_order_is_what_the_shop_sold(self):
        self.night()
        for order in self.shop.orders:
            want = sum(round((float(x["totalAmount"]["shopMoney"]["amount"]) - float(x["totalTaxAmount"]["shopMoney"]["amount"])) * 100) for e in order["events"] for x in e["lines"])
            self.assertEqual(self.hub({"fn": "order", "query": order["name"]})[0]["figures"]["total"]["net"], want, order["name"])

    def test_an_order_that_never_reached_autocount_is_found(self):
        found, got, none = self.night().hub({"fn": "find", "query": "1005"}, {"fn": "order", "query": "1005"}, {"fn": "find", "query": "shopify"})
        self.assertEqual((found, none), ([["#1005", "2026-11"]], []))
        self.assertIn("Order #1005", got["card"])
        self.assertIn("23 Nov 2026", got["card"])
        self.assertIn("Never reached AutoCount", got["card"])
        self.assertNotIn("AutoCount: ", got["card"], "it has no document to name")

    AFTER = "The check against Shopify goes up to 30 Nov 2026, and AutoCount has a newer document of this order. So this card has AutoCount's figures only."

    def late_invoice(self):
        self.shop.order("#4001", "2026-11-30", product(ITEM, 1, 10000), at="15:50:00")
        self.booked.append(self.row("IV", "IV-4001", "2026-12-01", "#4001", **self.item(ITEM, 1, 10000)))

    def late_credit(self):
        self.sell("#4001", "2026-11-20", (ITEM, 1, 10000))
        self.shop.event("#4001", "2026-11-30", product(ITEM, -1, -10000, action="RETURN"), at="15:50:00")
        self.booked.append(self.row("CN", "CN-4001", "2026-12-01", "#4001", **self.item(ITEM, -1, -10000)))

    def late_correction(self):
        self.sell("#4001", "2026-11-10", (ITEM, 1, 10000), (OTHER, 1, 5000))
        self.back("#4001", "2026-11-14", OTHER, 5000, twice="2026-11-10")
        self.booked.append(self.row("IV", "DN-4001", "2026-12-01", "#4001", **self.item(ITEM, 0, 5000)))

    def test_a_document_after_the_last_day_checked_never_counts_beside_the_difference(self):
        """The card shows AutoCount's documents of the morning of the files too, and the list ends the day before."""
        for make, net, units in ((self.late_invoice, 10000, 1), (self.late_credit, 0, 0), (self.late_correction, 10000, 1)):
            with self.subTest(make.__name__):
                self.only_a_quiet_order()
                make()
                self.night()
                got, was, november, tile = self.hub({"fn": "order", "query": "4001"}, {"fn": "find", "query": "4001"}, {"fn": "order", "query": "4001", "from": "2026-11-01", "to": "2026-11-30"}, {"fn": "tile", "month": "2026-11"})
                total = got["figures"]["total"]
                self.assertEqual((total["net"], total["units"], total["shopify_difference"]), (net, units, None))
                self.assertIn(self.AFTER, got["card"])
                self.assertNotIn("Shopify difference", got["card"])
                self.assertEqual([x[0] for x in was], ["#4001"])
                self.assertEqual(november["figures"]["total"]["net"], self.in_month("2026-11") - 10000, "on the days that were checked the difference counts")
                self.assertIn("Shopify difference", november["card"])
                self.assertNotIn(self.AFTER, november["card"])
                self.assertEqual(tile[0]["cents"], self.in_month("2026-11"))

    def test_the_same_with_the_list_of_a_later_night(self):
        """Then the list knows the document, but its line for that day is past the end of the per-item file."""
        self.only_a_quiet_order()
        self.late_invoice()
        self.shop.order("#4002", "2026-12-01", product(ITEM, 1, 10000))
        self.list_of_a_later_night("2026-12-01", "2026-12-02")
        got, state, found = self.hub({"fn": "order", "query": "4001"}, {"fn": "state"}, {"fn": "find", "query": "4002"}, today="2026-12-02", early=True)
        self.assertEqual((state["on"], state["left"], state["last"]), (True, [], "2026-11-30"))
        self.assertEqual((got["figures"]["total"]["net"], got["figures"]["total"]["units"]), (10000, 1))
        self.assertIn(self.AFTER, got["card"])
        self.assertEqual(found, [], "an order of a day that no page has yet has no card to show")

    def test_a_card_with_autocounts_figures_only_says_why(self):
        self.night()
        only = " So this card has AutoCount's figures only."
        off, mg = self.hub({"fn": "order", "query": "1004"}, {"fn": "order", "query": "POS-0001"}, listed="missing")
        self.assertIn("The nightly check against Shopify is not in the folder. Shopify uses AutoCount's sales until it is.", off["card"])
        self.assertNotIn("check against Shopify", mg["card"], "a till's sale has nothing to do with it")
        self.assertNotIn("check against Shopify", self.hub({"fn": "order", "query": "1004"})[0]["card"], "an order that agrees needs no words")
        next(row for row in self.booked if row["doc_no"] == "IV-1001")["subtotal"] = "120.00"
        self.night("2026-12-02", check=False)
        changed, waits, same = self.hub({"fn": "order", "query": "1001"}, {"fn": "order", "query": "1003"}, {"fn": "order", "query": "1002"}, today="2026-12-02", early=True)
        self.assertIn("AutoCount changed this order since the check against Shopify." + only, changed["card"])
        self.assertIn("This order has money on no item, so it waits for a new check against Shopify." + only, waits["card"])
        self.assertNotIn(only, same["card"])

    def test_a_sale_without_a_cost_has_no_margin_on_its_card(self):
        card = self.night().hub({"fn": "order", "query": "1002"})[0]["card"]
        self.assertIn("No cost", card)
        self.assertIn("AutoCount has no cost for one or more of these items", card)


class StoresPage(Nights):
    OWN = {"own": "AutoCount's figure"}          # no weekly file here, so the Marketplace column says whose it is

    def test_weeks_months_and_the_comparison_follow_and_the_shops_stay(self):
        self.night()
        got, was = self.hub({"fn": "stores", "month": "2026-11"}, {"fn": "was", "month": "2026-11"})
        sold, checked = self.shop_sold(), 0
        for new, old in zip(got["stores"]["weeks"], was["stores"]["weeks"]):
            first, last = new["week_start"], new["week_end"]
            self.assertEqual(round(new["views"]["shopify"]["sales"] * 100), sum(c for d, c in sold.items() if first <= d <= last), first)
            checked += new["views"]["shopify"]["sales"] != old["views"]["shopify"]["sales"]
            for name in new["views"]:
                if name != "shopify":
                    self.assertEqual(new["views"][name], dict(old["views"][name], **self.OWN if name == "marketplace" else {}), (first, name))
            self.assertEqual([new["views"]["shopify"][k] for k in ("documents", "average_basket")], [old["views"]["shopify"][k] for k in ("documents", "average_basket")])
        self.assertGreater(checked, 1, "some weeks must differ, or this proves nothing")
        for new, old in zip(got["stores"]["months"], was["stores"]["months"]):
            self.assertEqual({k: v for k, v in new["views"].items() if k != "shopify"}, {k: dict(v, **self.OWN if k == "marketplace" else {}) for k, v in old["views"].items() if k != "shopify"})
        for new, old in zip(got["compare"]["rows"], was["compare"]["rows"]):
            if new["name"] == "shopify":
                self.assertEqual((new["sales"], new["then"]), (self.in_month("2026-11"), self.in_month("2026-10")))
            else:
                self.assertEqual(new, dict(old, thenOwn=self.OWN["own"], **self.OWN) if new["name"] == "marketplace" else old)
        self.assertEqual(got["note"], "Shopify here is put right as on Home, up to 30 Nov 2026. Its number of sales and average basket count AutoCount's invoices.")

    def test_the_top_items_of_a_week_are_its_items(self):
        """The builder's own top list, on a week the check leaves alone, equals the one made here for the others."""
        self.night()
        got, was, view = self.hub({"fn": "stores", "month": "2026-11"}, {"fn": "was", "month": "2026-11"}, {"fn": "top", "from": "2026-11-16", "to": "2026-11-22"})
        week = next(w for w in got["stores"]["weeks"] if w["week_start"] == "2026-11-16")["views"]["shopify"]["top_items"]
        want = {s["code"]: (s["units"], s["sales"]) for g in view["groups"] for p in g["products"] for s in p["skus"]}
        self.assertEqual({i["item_code"]: (i["units"], round(i["sales"] * 100)) for i in week}, want)
        quiet = next(i for i, w in enumerate(got["stores"]["weeks"]) if w["week_start"] == "2026-11-02")
        self.assertEqual(got["stores"]["weeks"][quiet]["views"]["shopify"], was["stores"]["weeks"][quiet]["views"]["shopify"])


class WhenTheListCannotBeUsed(Nights):
    CALLS = ({"fn": "state"}, {"fn": "tile", "month": "2026-11"}, {"fn": "tile", "month": "2026-11", "channels": []}, {"fn": "table", "month": "2026-11"}, {"fn": "top", "month": "2026-11"}, {"fn": "view", "month": "2026-11", "channel": "all"}, {"fn": "stores", "month": "2026-11"}, {"fn": "basis", "month": "2026-11"}, {"fn": "days"})

    def figures(self, out):
        """Every figure, without the words."""
        view = {k: v for k, v in out[5].items() if k != "facts"}
        return json.dumps([out[1], out[2], out[3], out[4], view, out[6]["stores"], out[6]["compare"], out[8]])

    def test_exactly_autocounts_figures_and_one_line(self):
        self.night()
        today = self.figures(self.hub(*self.CALLS, listed="missing"))

        def broken(change):
            raw = copy.deepcopy(self.made)
            change(raw)
            return raw
        first = lambda raw: raw["orders"][0]  # noqa: E731
        cases = {
            "missing": ("missing", {}, "The nightly check against Shopify is not in the folder. Shopify uses AutoCount's sales until it is."),
            "failed": ("failed", {}, "The nightly check against Shopify could not be loaded. Shopify uses AutoCount's sales until it is."),
            "old": ("made", {"today": "2026-12-05"}, "Shopify was last checked up to 30 Nov 2026, too long ago to use. Shopify uses AutoCount's sales until there is a new check."),
        }

        def two_orders(raw):
            """A cent more on one order and a cent less on another: the month still adds up."""
            line = {o["order"]: o["lines"][-1] for o in raw["orders"]}
            line["#1001"][3] += 1
            line["#1005"][3] -= 1
        faults = {"a cent in the wrong order": two_orders, "another schema": lambda r: r.update(schema="xb.shopify_differences.v9"), "a cent more": lambda r: first(r)["lines"][0].__setitem__(3, first(r)["lines"][0][3] + 1), "a line lost": lambda r: first(r)["lines"].pop(),
                  "an order lost": lambda r: r["orders"].pop(), "an order twice": lambda r: r["orders"].append(copy.deepcopy(first(r))), "half a cent": lambda r: first(r)["lines"][0].__setitem__(3, .5), "a unit more": lambda r: first(r)["lines"][0].__setitem__(2, first(r)["lines"][0][2] + 1), "a day after the last": lambda r: first(r)["lines"][0].__setitem__(0, 9999),
                  "another sale in AutoCount than its lines": lambda r: first(r)["autocount_lines"][0].__setitem__(3, 1), "no AutoCount lines": lambda r: first(r).pop("autocount_lines"), "no months": lambda r: r.pop("months"), "a month that does not add up": lambda r: r["months"]["2026-11"].update(shopify=1), "no fields": lambda r: r.pop("line_fields"), "no orders": lambda r: r.pop("orders"), "a cost in words": lambda r: first(r)["lines"][0].__setitem__(4, "x"),
                  "no day of the files": lambda r: r.pop("autocount_as_of"), "a list": lambda r: r.clear()}
        for name, change in faults.items():
            cases[name] = (broken(change), {}, "The nightly check against Shopify could not be used, because it does not add up. Shopify uses AutoCount's sales until that is fixed.")
        for name, (listed, more, line) in cases.items():
            with self.subTest(name):
                got = self.hub(*self.CALLS, listed=listed, **more)
                self.assertEqual((got[0]["on"], got[0]["own"], got[0]["untouched"]), (False, True, True))
                self.assertEqual(self.figures(got), today)
                self.assertEqual((got[7]["line"], got[7]["lead"]), (line, ""))
                self.assertNotIn("#1", got[0]["detail"] + got[7]["line"], "no order number in a message")

    def test_three_days_old_still_counts(self):
        state = self.night().hub({"fn": "state"}, today="2026-12-04")[0]
        self.assertTrue(state["on"])

    def test_the_line_on_the_page(self):
        self.night()
        shop, every, shops = self.hub({"fn": "line", "month": "2026-11"}, {"fn": "line", "month": "2026-11", "channels": []}, {"fn": "line", "month": "2026-11", "channels": ["mg"]})
        said = "Shopify is checked against Shopify's own sales up to 30 Nov 2026: 4 orders are put right here."
        self.assertEqual(shop, '<p class="facts" data-basis>' + said + "</p>")
        fault, rest = every.split('<p class="facts" data-basis>')
        self.assertRegex(fault, '^<p class="facts" data-keep>The weekly file .* was not found[^<]*</p>$')
        self.assertTrue(rest.startswith('<strong>Before ads') and rest.endswith(said + "</p>"), every)
        self.assertEqual(shops, "")

    def test_the_reasons_are_under_how_this_is_worked_out(self):
        more = " ".join(self.night().hub({"fn": "basis", "month": "2026-11"})[0]["more"])
        self.assertIn("Refund taken off twice, 1 order, S$50.00", more)
        self.assertIn("Exchanged item never invoiced, 1 order, S$120.00", more)
        self.assertIn("Never reached AutoCount, 1 order, S$40.00", more)
        self.assertIn("AutoCount itself is not changed", more)


class NothingTwice(Nights):
    """The list of last night over tonight's files, and tonight's list after AutoCount was put right."""

    def corrected(self, day="2026-11-10"):
        """Finance takes the second refund off the invoice of #1001, or with another day gives it back on a new document."""
        if day == "2026-11-10":
            self.booked = [x for x in self.booked if not (x["mp_order_id"] == "#1001" and x["item_code"] == self.ADJUSTMENT["item_code"])]
        else:
            self.booked.append(self.row("IV", "DN-1001", day, "#1001", **{**self.item(ITEM, 0, 5000)}))

    def test_a_new_list_gives_the_same_figure(self):
        before = self.night().hub({"fn": "tile", "month": "2026-11"})[0][0]["cents"]
        self.corrected()
        state, tile = self.night().hub({"fn": "state"}, {"fn": "tile", "month": "2026-11"})
        self.assertEqual((tile[0]["cents"], state["orders"]), (before, 4))

    def test_last_nights_list_leaves_out_an_order_that_autocount_corrected_since(self):
        want = self.in_month("2026-11")
        for day in ("2026-11-10", "2026-11-28", "2026-12-01"):
            with self.subTest(day):
                Nights.setUp(self)
                self.night()
                self.corrected(day)
                self.night("2026-12-02", check=False)
                state, days, basis = self.hub({"fn": "state"}, {"fn": "days"}, {"fn": "basis", "month": "2026-11"}, today="2026-12-02", early=True)
                self.assertEqual((state["on"], state["orders"], state["left"]), (True, 3, ["#1001", "#1003"]))
                whole = sum(days.values()) - 5000   # the refund of #1003 is on no item, so AutoCount has it on no day
                self.assertEqual(whole, want + self.in_month("2026-10"), "the fifty of #1001 is there once")
                self.assertIn("1 more order keeps AutoCount's figures, because AutoCount changed since that check.", basis["line"])
                self.assertIn("up to 30 Nov 2026", basis["line"], "not the day AutoCount's file ends")

    def test_last_nights_list_still_counts_when_nothing_changed(self):
        self.night()
        self.shop.order("#1010", "2026-12-01", product(ITEM, 1, 10000))
        self.booked.append(self.row("IV", "IV-1010", "2026-12-01", "#1010", **self.item(ITEM, 1, 10000)))
        self.night("2026-12-02", check=False)
        state, days, tile = self.hub({"fn": "state"}, {"fn": "days"}, {"fn": "tile", "month": "2026-11"}, today="2026-12-02", early=True)
        self.assertEqual((state["orders"], state["left"], state["last"]), (4, ["#1003"], "2026-12-01"))
        self.assertEqual({k: v for k, v in days.items() if k != "2026-11-18"}, {k: v for k, v in self.shop_sold("2026-12-01").items() if k != "2026-11-18"})
        self.assertEqual(tile[0]["cents"], self.in_month("2026-11"), "the refund on no item is in the month")

    def test_last_nights_list_leaves_out_an_order_with_money_on_no_item(self):
        """The order lines do not have that money, so nobody can see here whether it has changed."""
        self.night()
        next(row for row in self.booked if row["doc_no"] == "CN-1003")["subtotal"] = "-10.00"
        self.night("2026-12-02", check=False)
        state, basis, issue, mg = self.hub({"fn": "state"}, {"fn": "basis", "month": "2026-11"}, {"fn": "issueHtml", "month": "2026-11"}, {"fn": "basis", "month": "2026-10"}, today="2026-12-02", early=True)
        self.assertEqual(state["left"], ["#1003"])
        self.assertTrue(basis["line"].endswith(" 1 order with money on no item keeps AutoCount's figures until there is a new check."), basis["line"])
        self.assertNotIn("changed since", basis["line"], "nobody knows that it has")
        self.assertIn(">Waits for a new check<", issue["rows"])
        self.assertNotIn("money on no item", mg["line"], "October has none")

    def test_last_nights_list_sees_a_change_of_units_alone(self):
        self.night()
        next(row for row in self.booked if row["doc_no"] == "IV-1001" and row["item_code"] == ITEM)["qty"] = "2"
        self.night("2026-12-02", check=False)
        self.assertIn("#1001", self.hub({"fn": "state"}, today="2026-12-02", early=True)[0]["left"])

    def test_last_nights_list_sees_a_wrong_item_put_right_at_the_same_price(self):
        """Units and money stay the same; only the two new documents tell. Else the item would be put right twice."""
        self.only_a_quiet_order()
        self.shop.order("#1020", "2026-11-10", product(OTHER, 1, 5000), edited=True)
        self.booked.append(self.row("IV", "IV-1020", "2026-11-10", "#1020", **self.item(ITEM, 1, 5000)))
        self.night()
        self.booked += [self.row("CN", "CN-1020", "2026-11-28", "#1020", **self.item(ITEM, -1, -5000)), self.row("IV", "DN-1020", "2026-11-28", "#1020", **self.item(OTHER, 1, 5000))]
        self.night("2026-12-02", check=False)
        state, view = self.hub({"fn": "state"}, {"fn": "view", "month": "2026-11"}, today="2026-12-02", early=True)
        self.assertEqual(state["left"], ["#1020"])
        self.assertEqual({i["code"]: (i["units"], i["net"]) for i in view["items"]}, {ITEM: (1, 10000), OTHER: (1, 5000)})

    def test_last_nights_list_sees_an_invoice_put_right_in_place(self):
        """Another item or another day on the same document: units, money and the number of documents all stay the same."""
        for change in ({"item_code": OTHER, "item_description": "Test Socks"}, {"doc_date": "2026-10-31"}):
            with self.subTest(sorted(change)):
                self.only_a_quiet_order()
                self.shop.order("#1020", "2026-10-31", product(OTHER, 1, 5000), edited=True)
                self.booked.append(self.row("IV", "IV-1020", "2026-10-31" if "item_code" in change else "2026-11-01", "#1020", **self.item(ITEM if "item_code" in change else OTHER, 1, 5000)))
                self.night()
                self.assertEqual([o["order"] for o in self.made["orders"]], ["#1020"])
                self.booked[-1].update(change)
                self.night("2026-12-02", check=False)
                state, october, november = self.hub({"fn": "state"}, {"fn": "view", "month": "2026-10"}, {"fn": "tile", "month": "2026-11"}, today="2026-12-02", early=True)
                self.assertEqual({i["code"]: (i["units"], i["net"]) for i in october["items"]}, {OTHER: (1, 5000)})
                self.assertEqual((november[0]["cents"], state["left"]), (10000, ["#1020"]))

    def test_last_nights_list_sees_a_correction_without_an_item(self):
        """Its money is not in the orders file, but the document is. Without this the fifty of #1001 would count twice."""
        self.night()
        self.booked.append(self.row("IV", "DN-1001", "2026-11-28", "#1001", item_code="NO-ITEM-CODE", item_description="Correction", item_group="", qty="0", cost="0", subtotal="50.00"))
        self.night("2026-12-02", check=False)
        state, tile = self.hub({"fn": "state"}, {"fn": "tile", "month": "2026-11"}, today="2026-12-02", early=True)
        self.assertEqual(state["left"], ["#1001", "#1003"])
        self.assertEqual(tile[0]["cents"], self.in_month("2026-11"), "the fifty is there once")

    def cancels_out(self):
        """#1030 has a refund taken off twice in October, and in November fifty on no item that comes and goes on one day."""
        self.only_a_quiet_order()
        self.sell("#1030", "2026-10-10", (ITEM, 1, 10000), (OTHER, 1, 5000))
        self.back("#1030", "2026-10-14", OTHER, 5000, twice="2026-10-10")
        for kind, number, amount in (("CN", "CN-1030B", "-50.00"), ("IV", "DN-1030", "50.00")):
            self.booked.append(self.row(kind, number, "2026-11-20", "#1030", item_code="NO-ITEM-CODE", item_description="Correction", item_group="", qty="0", cost="0", subtotal=amount))
        return self.night()

    def test_last_nights_list_waits_when_money_that_cancelled_out_has_changed(self):
        """Row 216: one of the two amounts is changed. The orders file does not have them, so the order waits for a new check."""
        self.cancels_out()
        next(row for row in self.booked if row["doc_no"] == "CN-1030B")["subtotal"] = "-100.00"
        self.night("2026-12-02", check=False)
        state, issue = self.hub({"fn": "state"}, {"fn": "issueHtml", "month": "2026-10"}, today="2026-12-02", early=True)
        self.assertEqual(state["left"], ["#1030"])
        self.assertIn(">Waits for a new check<", issue["rows"])

    def test_money_that_cancelled_out_puts_nothing_right_in_its_month(self):
        """The order is to be corrected in October. November has nothing to add, so it does not name the order."""
        self.cancels_out()
        state, basis, issue, tile, october = self.hub({"fn": "state"}, {"fn": "basis", "month": "2026-11"}, {"fn": "issue", "month": "2026-11"}, {"fn": "tile", "month": "2026-11"}, {"fn": "issue", "month": "2026-10"})
        self.assertEqual((state["orders"], state["left"], tile[0]["cents"]), (1, [], self.in_month("2026-11")))
        self.assertTrue(basis["line"].endswith("nothing to put right here."), basis["line"])
        self.assertEqual((issue["orders"], issue["reasons"]), ([], []))
        self.assertEqual([order["number"] for order in october["orders"]], ["#1030"])

    def test_a_list_of_a_later_night_adds_no_day_that_the_files_do_not_have(self):
        self.only_a_quiet_order()
        self.shop.order("#1021", "2026-11-19", product(ITEM, 1, 7000))
        self.shop.order("#1022", "2026-11-21", product(ITEM, 1, 9000))
        self.list_of_a_later_night("2026-11-21", "2026-11-22")
        state, days, stores, issue, basis = self.hub({"fn": "state"}, {"fn": "days"}, {"fn": "stores", "month": "2026-11"}, {"fn": "issueHtml", "month": "2026-11"}, {"fn": "basis", "month": "2026-11"}, today="2026-11-22", early=True)
        self.assertEqual((state["on"], state["left"], state["last"]), (True, [], "2026-11-20"))
        self.assertEqual(days, self.shop_sold("2026-11-20"))
        month = next(m for m in stores["stores"]["months"] if m["month"] == "2026-11")["views"]["shopify"]
        self.assertEqual((month["sales"], month["units"]), (170, 2), "not the 90.00 of the day after")
        for said in (basis["line"], issue["help"], stores["note"]):
            self.assertIn("up to 20 Nov 2026", said, "the last day that the page has")

    def test_last_nights_list_waits_for_the_orders(self):
        self.night().night("2026-12-02", check=False)
        state, basis = self.hub({"fn": "state"}, {"fn": "basis", "month": "2026-11"}, today="2026-12-02")
        self.assertEqual((state["on"], state["why"], state["own"]), (False, "unchecked", True))
        self.assertIn("Shopify uses AutoCount's sales until there is a new check.", basis["line"])


class DataIssues(Nights):
    def test_the_way_from_autocount_to_shopify(self):
        got = self.night().hub({"fn": "issue", "month": "2026-11"})[0]
        self.assertEqual((got["autocount"], got["hub"], got["rounding"], got["shopify"]), (self.in_month("2026-11") - 21000, self.in_month("2026-11"), 0, self.in_month("2026-11")))
        self.assertEqual(got["autocount"] + sum(r["net"] for r in got["reasons"]), got["hub"])
        self.assertEqual({o["number"]: o["net"] for o in got["orders"]}, {"#1001": 5000, "#1002": 12000, "#1003": 0, "#1005": 4000})

    def test_what_the_page_draws(self):
        self.night()
        got = self.hub({"fn": "issueHtml", "month": "2026-11"})[0]
        self.assertEqual((got["n"], got["word"], got["level"]), (4, "4 to correct", "warn"))
        for part in ("Shopify in the Hub</td><td class=\"n\"><strong>410.00</strong>", "Shopify's own net sales", "Exchanged item never invoiced, 1 order", ">#1005<", ">Correct it<"):
            self.assertIn(part, got["rows"])
        off = self.hub({"fn": "issueHtml", "month": "2026-11"}, listed="missing")[0]
        self.assertEqual((off["word"], off["rows"], off["help"]), ("Not available", "", "The nightly check against Shopify is not in the folder. Shopify uses AutoCount's sales until it is."))

    def test_without_a_list_there_is_only_autocount(self):
        got = self.night().hub({"fn": "issue", "month": "2026-11"}, listed="missing")[0]
        self.assertEqual((got["autocount"], got["hub"], got["reasons"], got["orders"], got["shopify"]), (self.in_month("2026-11") - 21000, self.in_month("2026-11") - 21000, [], [], None))


if __name__ == "__main__":
    unittest.main()
