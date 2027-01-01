"""Where the Hub's figures come from, and how they are checked (dashboards/hub/hub_sources.js, #292 row 217).

Every figure a page shows must have its row there, and what a row says about its check comes from the files that were read, never
from a typed-in claim. Node runs the real modules on made-up files; headless Chrome looks at the drawn page. No network.
"""

import copy
import json
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import tests.test_hub_figures as figures  # noqa: E402
from tests.test_hub_agree import Block, Reports  # noqa: E402
from tests.test_xb_dash_top import run_chrome  # noqa: E402

SHOP, LAZ, SHOPS = "Shopee", "Lazada", "Stores, wholesale and Metro"
COSTS = json.loads((ROOT / "tests/fixtures/marketing_costs.fake.fixture").read_text(encoding="utf-8"))
NOW = "2026-11-11T09:00:00+08:00"
# Titles in the Hub's tables that are no figure: what a row is, or how it is marked.
NO_FIGURE = {"Brand", "Category", "Item", "Platform", "#", "Step", "Why", "In AutoCount", "Look at", "Checks", "Best size", "Best colour", "Order"}
# The figures whose titles stand in the private page itself, not in the shared word list: Order lookup and Stores.
PAGE_ONLY = {"Gross sale", "Voucher share", "Fee share", "Late fee share", "Net margin", "Number of sales", "Average basket"}
VIEWS = ["home", "report", "sales summary", "sales compare", "sales books", "sales top", "sales items", "sales orders", "sales stores", "sales issues", "sales history", "sales targets",
         "buying speed", "buying seasons", "buying stock", "buying forecast", "consign"]
NODE = r"""
const D = process.argv[1], hub = (n) => require(D + '/hub/' + n + '.js');
const HM = hub('hub_metrics'), FD = hub('hub_finished'), HN = hub('hub_marketplace'), HF = hub('hub_figures'), HH = hub('hub_home'), HA = hub('hub_agree'), MK = hub('hub_marketing'), SR = hub('hub_sources');
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => process.stdout.write(JSON.stringify(JSON.parse(s).map((j) => {
  try {
    if (j.fn === 'static') return { figures: SR.FIGURES, lanes: SR.LANES, views: SR.VIEWS, behind: SR.BEHIND };
    if (j.fn === 'links') return SR.linksHtml(j.view);
    const cut = FD.cut(j.feed, j.days), net = j.net ? HN.parse(j.net) : null, model = HM.parseItemDays(cut.days);
    const f = HF.of({ days: cut.days, raw: cut.feed, model, feed: HM.parseMarginFeed(cut.feed), read: j.net ? HN.items(j.net, net) : { block: null, why: 'missing', detail: '' }, index: null, shopify: Object.assign({ raw: null, why: 'missing', today: j.now.slice(0, 10) }, j.shopify), docs: j.docs ? { on: true, orders: j.docs.map((o) => ({ part: 'shopify', number: o.number, docs: o.days.map((d) => ({ day: HM.dayNum(d) })) })), lines: [] } : null });
    if (j.other) f.raw.months.forEach((m) => { m.platforms.Shopee.cost += j.other; });
    if (j.ahead) f.raw.months = f.raw.months.filter((m) => m.month !== j.ahead);      // the weekly file is ahead of the sales files
    if (j.fn === 'names') {
      const rep = HM.reportTables(HM.monthlyReport(f.feed, '2026-10', { model: f.model, supplied: { marketing: MK.toSupplied(MK.read(j.costs)) } }));
      const W = hub('hub_words'), by = (k) => rep.tables.filter((t) => t.key === k)[0], out = { columns: Object.keys(W.common), report: [], tiles: HM.homeTiles(f.model, f.feed, { month: '2026-10', channels: [] }).tiles.map((t) => t.label) };
      Object.keys(W.tables).forEach((k) => { out.columns = out.columns.concat(Object.keys(W.tables[k].cols || {})); });
      ['summary', 'expenses', 'marketing'].forEach((k) => by(k).rows.forEach((r) => out.report.push(r.label)));
      ['brands', 'items'].forEach((k) => { out.report = out.report.concat(by(k).columns.slice(1)); });
      return out;
    }
    const part = (H) => { const got = H.read(j.net, net); return { data: got.data, line: H.line(got, 'HUB-MADE-UP') }; };
    const costs = j.costs ? MK.toSupplied(MK.read(j.costs)) : j.costsWait ? MK.waiting(j.costsWait) : null;
    const p = { now: j.now, sg: f.sg, shopify: f.shopify, feed: f.feed, market: f.raw, shopeeTo: net ? net.shopeeTo : null, costs, files: HH.files(Object.assign({ weekly: HF.weeklyFile(f), shopify: f.shopify.madeAt || null }, j.at)),
      payments: j.steps ? part(HA.payments) : j.payments || null, exports: j.steps ? part(HA.exports) : j.exports || null, loads: Object.assign({ ac1Money: 'in', targets: 'in', netSales: 'in', state: 'in', purchasing: 'in', consignment: 'in', orderLines: 'in' }, j.loads) };
    return { states: SR.states(p), months: SR.months(p), html: j.html ? SR.html(p, j) : '' };
  } catch (e) { return { error: String(e.stack) }; }
}))));
"""


def node(*calls):
    p = subprocess.run(["node", "-e", NODE, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps(calls), capture_output=True, text=True, encoding="utf-8", timeout=90)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2500:])
    out = json.loads(p.stdout)
    for got in out:
        if isinstance(got, dict) and "error" in got:
            raise AssertionError(got["error"])
    return out


def plain(h):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)).replace("&#39;", "'").strip()


def nightly(fx):
    """The nightly file of these made-up files with every figure in it. August and September are final: kept as they were last read,
    and nothing changed in AutoCount since."""
    months = fx.get(*[{"fn": "raw", "month": m} for m in figures.MONTHS])
    for m in months[:2]:
        m["changed_since_final"] = since()
    return dict(fx.feed, months=months)


def checked(fx, to="2026-10-31"):
    """Shopee's own files are in the weekly file up to this day."""
    fx.net["shopee_checked_from"], fx.net["shopee_checked_to"] = "2026-09-01", to
    return fx


def since(documents=0, cost=0):
    """What the nightly job says of a final month: the documents changed since it was last read, and those with another cost now."""
    return {"checked": documents is not None, "documents": documents, "cost": None if cost is None else {"documents": cost, "then": 100.0, "now": 100.0 + cost, "change": float(cost)}}


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = figures.Files()
        cls.feed = nightly(cls.files)
        cls.static = node({"fn": "static"})[0]
        cls.rows = {f["id"]: f for f in cls.static["figures"]}
        night = "2026-11-11T03:00:00"
        cls.at = {"feed": night, "itemDays": night, "orders": night, "index": "2026-11-11T08:00:00", "state": night, "purchasing": night, "consignment": night}

    def job(self, **more):
        fx = more.pop("files", self.files)
        return dict({"fn": "page", "days": fx.days, "feed": self.feed, "net": fx.net, "now": NOW, "at": self.at, "costs": COSTS}, **more)

    def page(self, **more):
        return node(self.job(**more))[0]

    def final(self, **months):
        """The nightly file with other words on its final months: final(Sep=since(4)); None for a month that is still read every night."""
        feed = copy.deepcopy(self.feed)
        for m in feed["months"]:
            if m["label"][:3] in months:
                m["changed_since_final"] = months[m["label"][:3]]
        return feed

    def all_confirmed(self, fx=None):
        """Every order of Shopee and Lazada has its last word, and no month has sales there that only AutoCount knows."""
        fx, feed = checked(fx or figures.Files()), self.final()
        for ym in ("2026-09", "2026-10"):
            for p in (SHOP, LAZ):
                fx.confirm(ym, p)
        old = {o["mp_order_id"] for o in feed["months"][0]["orders"]}
        feed["months"][1]["orders"] = [o for o in feed["months"][1]["orders"] if o["mp_order_id"] not in old]       # its credit note
        for m in (feed["months"][0], feed["months"][3]):        # nothing sold on Shopee and Lazada
            for f in (*m["platforms"].values(), m["whole"]):
                f.update({k: 0 for k in f if not k.startswith("margin")})
            m.update(orders=[], items=[], brands=[], fee_items=[], discount_items=[])
        return {"files": fx, "feed": feed}

    def good(self, change=lambda net: None, **more):
        """Every file on time, every order confirmed, every step explained: each figure that can be green is green."""
        fx = Reports()
        TheStateFollowsTheFiles.explained(fx.net)
        change(fx.net)
        job = dict(self.all_confirmed(fx), steps=True, shopify=self.shopify_list())
        if more.get("shopee") is not None:
            fx.net["shopee_checked_to"] = more.pop("shopee")
        return self.job(**{**job, **more})

    def ten_days_on(self):
        """Every nightly and hourly file is of this morning. Only SiteGiant's weekly file is old: read on 9 Nov."""
        return {"now": "2026-11-19T09:00:00+08:00", "at": {k: "2026-11-19T0%d:00:00" % (8 if k == "index" else 3) for k in self.at}}

    def sales_late(self, *keys):
        """The nightly sales are three days late, and the other files are on time."""
        return dict(self.at, **{k: "2026-11-08T03:00:00" for k in keys or ("feed", "itemDays")})

    def shopify_list(self, to="2026-11-10", night="2026-11-11T03:00:00", made="2026-11-11T05:45:00+08:00", first="2026-08-01", orders=()):
        """The morning's list when everything agrees with Shopify. orders: (number, day, code) of one unit for S$10.00 that is
        in Shopify and not in AutoCount; with code None AutoCount has S$10.00 on no item that Shopify does not have."""
        rows, months = [], {}
        for number, day, code in orders:
            at = (date.fromisoformat(day) - date.fromisoformat(first)).days
            rows.append({"order": number, "document": "", "why": ["not_explained"], "to_put_right": True, "autocount": [0, 0], "shopify": [0, 0] if code is None else [1, 1000], "autocount_documents": 0,
                         "lines": [[at, None, 0, -1000, None] if code is None else [at, code, 1, 1000, None]], "autocount_lines": []})
            m = months.setdefault(day[:7], {"autocount": 0, "shopify": 0, "rounding_left": 0})
            m["autocount" if code is None else "shopify"] += 1000
        return {"raw": {"schema": "xb.shopify_differences.v1", "made_at": made, "autocount_as_of": night, "data_from": first, "checked_to": to, "line_fields": ["day", "item_code", "units", "net_sale", "cost"], "orders": rows, "months": months}}

    def cells(self, got, column):
        """{ month: (level, word) } of one column of "Compared so far"."""
        i = [c["name"] for c in got["months"]["columns"]].index(column)
        return {m["label"][:3]: (m["cells"][i]["level"], m["cells"][i]["word"]) for m in got["months"]["rows"]}

    def state(self, got, row):
        return got["states"][row]["level"], got["states"][row]["word"]


class EveryFigureHasItsRow(Case):
    def test_each_title_and_line_of_the_pages_is_named_in_a_row(self):
        named = {n for f in self.static["figures"] for n in f["names"]}
        got = node(dict(self.job(), fn="names"))[0]
        self.assertGreater(len(got["columns"]), 60)
        shown = [n for n in sorted(PAGE_ONLY) + got["columns"] + got["report"] + [re.sub(r" \(ex-GST\)$", "", t) for t in got["tiles"]] if n not in NO_FIGURE]
        self.assertEqual(sorted({n for n in shown if n not in named}), [], "a figure on a page has no row on the sources page")
        self.assertEqual(sorted(named & NO_FIGURE), [])

    def test_no_row_names_a_figure_that_no_page_has(self):
        got = node(dict(self.job(), fn="names"))[0]
        shown = PAGE_ONLY | set(got["columns"] + got["report"] + [re.sub(r" \(ex-GST\)$", "", t) for t in got["tiles"]])
        self.assertEqual(sorted({n for f in self.static["figures"] for n in f["names"]} - shown), [])

    def test_each_row_answers_every_question(self):
        self.assertEqual(len(self.rows), len(self.static["figures"]), "no id twice")
        for f in self.static["figures"]:
            for k in ("name", "what", "from", "gst", "age", "against", "open", "fails"):
                self.assertTrue(f[k].strip(), (f["id"], k))
                self.assertTrue(f[k].isascii() and not re.search(r"(?i)finance|\bfeed\b|sha256|json", f[k]), (f["id"], k, f[k]))

    def test_each_page_leads_to_rows_that_are_there(self):
        self.assertEqual(sorted(self.static["views"]), sorted(VIEWS))
        for view, ids in self.static["views"].items():
            self.assertTrue(ids and set(ids) <= set(self.rows), view)
            links = node({"fn": "links", "view": view})[0]
            self.assertEqual(re.findall(r'href="#how-([a-z]+)"', links), ids, view)
            self.assertEqual(re.findall(r'data-how="([a-z]+)"', links), ids, view)
        self.assertEqual({i for ids in self.static["views"].values() for i in ids}, set(self.rows), "a row no page leads to")
        self.assertEqual(node({"fn": "links", "view": "how"})[0], "", "the page itself has no link to itself")

    def test_the_picture_holds_every_row_once(self):
        held = [i for lane in self.static["lanes"] for i in lane["rows"]]
        self.assertEqual(sorted(held), sorted(self.rows))

    def test_the_words_give_the_limits_the_code_uses(self):
        """An age or a tolerance is not typed a second time: another limit in the code shows here."""
        text = json.dumps(self.static["figures"])
        for limit in ("26.5 hours", "3 hours", "9 days"):
            self.assertIn("Late after " + limit, text)
        self.assertIn("more than 3 days old", self.rows["shopify"]["fails"])


class TheStateFollowsTheFiles(Case):
    def test_shopee_and_lazada_by_month(self):
        fx = checked(figures.Files())
        fx.confirm("2026-09", SHOP)
        got = self.page(files=fx)
        self.assertEqual([c["name"] for c in got["months"]["columns"]], ["Stores, wholesale and Metro", SHOP, LAZ, "Shopify"])
        by = {m["label"]: dict(zip([c["name"] for c in got["months"]["columns"]], m["cells"])) for m in got["months"]["rows"]}
        self.assertEqual(list(by), ["Nov 2026", "Oct 2026", "Sep 2026", "Aug 2026"], "newest first")
        self.assertEqual((by["Sep 2026"][SHOP]["level"], by["Sep 2026"][SHOP]["word"]), ("ok", "Confirmed"))
        self.assertEqual((by["Sep 2026"][LAZ]["level"], by["Sep 2026"][LAZ]["word"]), ("info", "25 of 25 orders open"))
        self.assertEqual((by["Aug 2026"][SHOP]["level"], by["Aug 2026"][SHOP]["word"]), ("idle", "Not compared"))
        s = got["states"]["market"]
        self.assertEqual((s["level"], s["word"]), ("info", "Partly confirmed"))
        self.assertIn("80 of 105 orders are still open.", s["now"])
        self.assertIn("Read on 9 Nov 2026.", s["now"])
        for ym in ("2026-09", "2026-10"):
            for p in (SHOP, LAZ):
                fx.confirm(ym, p)
        s = self.page(files=fx)["states"]["market"]
        self.assertEqual((s["level"], s["word"]), ("info", "Partly confirmed"), "August and November are on the pages too")
        self.assertIn("AutoCount's figures, compared with nothing: Aug 2026 and Nov 2026.", s["now"])
        s = self.page(**self.all_confirmed())["states"]["market"]
        self.assertEqual((s["level"], s["word"]), ("ok", "Confirmed"))

    def test_a_month_from_the_platforms_own_files_is_named_and_not_waited_for(self):
        """Shopee's own files are checked from September on, and SiteGiant's payment reports will never have August."""
        fx = checked(figures.Files().from_own_files())
        steps = {"data": {"months": [{"month": m, "platform": p} for m in ("2026-09", "2026-10") for p in (SHOP, LAZ)],
                          "missing": [{"month": "2026-08", "platform": p, "source": source, "why": "made up"} for p, source in fx.OWN.items()]}, "line": ""}
        got = self.page(files=fx)
        august = next(m for m in got["months"]["rows"] if m["label"] == "Aug 2026")["cells"]
        self.assertEqual([(c["level"], c["word"]) for c in august[1:3]], [("ok", "Confirmed")] * 2)
        self.assertIn("Aug 2026 is from Shopee's income file and Lazada's income report.", got["states"]["market"]["now"])
        self.assertIn("AutoCount's figures, compared with nothing: Nov 2026.", got["states"]["market"]["now"])
        exports = {"data": {**steps["data"], "months": [{**m, "steps": [], "list": {}, "why": ""} for m in steps["data"]["months"]]}, "line": ""}
        self.assertNotIn("Months missing", str(self.page(files=fx, exports=exports)["states"]["export"]))

    def test_without_the_weekly_file_nothing_is_called_compared(self):
        got = self.page(net=None)
        for i in ("market", "fees"):
            self.assertEqual((got["states"][i]["level"], got["states"][i]["word"]), ("warn", "Not compared"), i)
        self.assertIn("SiteGiant's weekly file is not there, so these are AutoCount's figures.", got["states"]["market"]["now"])
        self.assertEqual({c["word"] for m in got["months"]["rows"] for c in m["cells"][1:3]}, {"Not compared"})

    def test_a_weekly_file_that_is_too_old_says_late(self):
        s = self.page(now="2026-11-19T09:00:00+08:00")["states"]["market"]
        self.assertEqual((s["level"], s["word"]), ("warn", "Late"))

    def test_shopees_own_files_are_named_with_their_day_only_when_they_were_read(self):
        self.assertIn("Shopee is not checked against its own files yet.", self.page()["states"]["market"]["now"])
        fx = figures.Files()
        fx.net["shopee_checked_from"], fx.net["shopee_checked_to"] = "2026-09-01", "2026-10-31"
        self.assertIn("Shopee is checked against its own files up to 31 Oct 2026.", self.page(files=fx)["states"]["market"]["now"])

    def test_shopify_is_checked_only_with_a_list_that_can_be_used(self):
        on = self.page(shopify=self.shopify_list())
        self.assertEqual((on["states"]["shopify"]["level"], on["states"]["shopify"]["word"]), ("ok", "Checked"))
        self.assertIn("up to 10 Nov 2026", on["states"]["shopify"]["now"])
        cells = {m["label"]: m["cells"][3] for m in on["months"]["rows"]}
        self.assertEqual((cells["Oct 2026"]["word"], cells["Nov 2026"]["word"]), ("Checked", "Checked to 10 Nov"))
        for why in ({"why": "missing"}, {"why": "failed"}, self.shopify_list(to="2026-11-01", night="2026-11-02T03:00:00"), {"raw": {"schema": "another"}}):
            off = self.page(shopify=why)
            self.assertEqual((off["states"]["shopify"]["level"], off["states"]["shopify"]["word"]), ("warn", "Not compared"), why)
            self.assertIn("AutoCount's sales", off["states"]["shopify"]["now"])
            self.assertEqual({m["cells"][3]["word"] for m in off["months"]["rows"]}, {"Not compared"})

    def test_a_night_that_did_not_come_is_late_and_not_adds_up(self):
        old = dict(self.at, feed="2026-11-09T03:00:00", itemDays="2026-11-09T03:00:00")
        got = self.page(at=old)["states"]
        self.assertEqual((got["shops"]["level"], got["shops"]["word"]), ("warn", "Late"))
        self.assertIn("9 Nov 2026", got["shops"]["now"])
        self.assertEqual(self.page()["states"]["shops"]["word"], "Adds up")
        for key, row in (("index", "stock"), ("state", "days"), ("purchasing", "po"), ("consignment", "consign"), ("orders", "orders")):
            s = self.page(at=dict(self.at, **{key: None}))["states"][row]
            self.assertEqual((s["level"], s["word"]), ("warn", "Not in"), row)

    def test_what_is_made_of_others_is_as_good_as_the_weakest(self):
        got = self.page(net=None)["states"]
        self.assertEqual(got["margin"]["level"], "warn")
        self.assertIn("Sales on Shopee and Lazada", got["margin"]["now"])

    def test_a_cost_that_moved_names_its_month(self):
        got = self.page(files=checked(figures.Files()))
        self.assertEqual(self.state(got, "cost"), ("ok", "Unchanged"))
        self.assertNotIn("Cost", got["states"]["margin"]["now"])
        got = self.page(feed=self.final(Sep=since(cost=1)))
        self.assertEqual(self.state(got, "cost"), ("warn", "Moved"))
        self.assertIn("Sep 2026", got["states"]["cost"]["now"])

    def test_a_cost_that_nobody_compared_is_not_unchanged(self):
        got = self.page(feed=self.final(Aug=None, Sep=None))
        self.assertEqual(self.state(got, "cost"), ("idle", "Not compared"))
        self.assertIn("No month is final yet", got["states"]["cost"]["now"])
        got = self.page(feed=self.final(Sep=since(cost=None)))
        self.assertEqual(self.state(got, "cost"), ("idle", "Not compared"))
        self.assertIn("Sep 2026", got["states"]["cost"]["now"])
        self.assertNotIn("Aug 2026", got["states"]["cost"]["now"])
        self.assertIn("Cost", got["states"]["margin"]["now"])

    def test_a_final_month_says_how_many_documents_changed_since(self):
        """It is not read again, so it is compared with AutoCount as it was."""
        got = self.page(feed=self.final(Sep=since(4)))
        self.assertEqual(self.cells(got, SHOPS), {"Nov": ("ok", "Adds up"), "Oct": ("ok", "Adds up"), "Sep": ("info", "4 changed since final"), "Aug": ("ok", "Adds up")})
        for row in ("shops", "orders"):
            self.assertEqual(self.state(got, row), ("info", "4 changed since final"), row)
            self.assertIn("4 invoices and credit notes of Sep 2026 changed", got["states"][row]["now"])
        for row in ("units", "margin"):
            self.assertIn("Sales in the stores, wholesale and Metro", got["states"][row]["now"], row)
        got = self.page(feed=self.final(Aug=since(1), Sep=since(4)))
        self.assertEqual(self.state(got, "shops"), ("info", "5 changed since final"))
        self.assertIn("1 invoice or credit note of Aug 2026 and 4 invoices and credit notes of Sep 2026 changed", got["states"]["shops"]["now"])
        self.assertIn("Final months: Aug 2026 and Sep 2026, with no invoice or credit note changed since.", self.page()["states"]["shops"]["now"])

    def test_the_count_of_changes_never_says_more_than_it_sees(self):
        """It has invoices and credit notes. A changed till receipt and a deleted document are in no count, and the stores sell by till receipt."""
        self.assertIn("a changed till receipt or a deleted document is not in the count", self.rows["shops"]["open"])
        text = plain(self.page(html=True)["html"])
        self.assertNotIn("nothing changed", text)
        self.assertNotIn("how many documents changed", text)
        self.assertIn("A changed till receipt or a deleted document is not counted.", text)

    def test_a_final_month_whose_changes_were_not_counted_is_not_green(self):
        got = self.page(feed=self.final(Aug=since(4), Sep=since(None)))
        self.assertEqual(self.cells(got, SHOPS)["Sep"], ("idle", "Changes not counted"))
        for row in ("shops", "orders"):
            self.assertEqual(self.state(got, row), ("idle", "Changes not counted"))
            self.assertIn("Sep 2026", got["states"][row]["now"])

    def test_the_words_say_that_a_final_month_is_compared_as_it_was_last_read(self):
        self.assertIn("A final month is compared with AutoCount as it was when it was last read", self.rows["shops"]["against"])
        self.assertIn("a final month as it was last read", self.static["lanes"][0]["check"])
        self.assertIn("final", self.rows["shops"]["open"])

    def test_no_month_is_green_when_its_file_is_late_or_not_in(self):
        for night, word in (("2026-11-08T03:00:00", "Late"), (None, "Not in")):
            got = self.page(at=dict(self.at, feed=night, itemDays=night))
            self.assertEqual(set(self.cells(got, SHOPS).values()), {("warn", word)})
        fx = checked(figures.Files())
        fx.confirm("2026-09", SHOP)
        cells = self.cells(self.page(files=fx, now="2026-11-19T09:00:00+08:00"), SHOP)
        self.assertEqual(cells["Sep"], ("warn", "Late"))
        self.assertEqual(cells["Oct"], ("info", "27 of 27 orders open"), "what is not green says what it is")

    def test_a_file_behind_home_is_loading_in_or_missing(self):
        for loads, word in (("in", "Adds up"), ("loading", "Loading"), ("failed", "Not in")):
            self.assertEqual(self.page(loads={"ac1Money": loads})["states"]["old"]["word"], word)
        self.assertEqual(self.state(self.page(loads={"targets": "loading"}), "targets"), ("idle", "Loading"))
        self.assertEqual(self.state(self.page(loads={"targets": "failed"}), "targets"), ("warn", "Not in"))

    def test_a_file_that_has_not_come_yet_is_loading_or_not_there_yet(self):
        at = {k: v for k, v in self.at.items() if k != "state"}
        self.assertEqual(self.state(self.page(at=at, loads={"state": "loading"}), "days"), ("idle", "Loading"))
        self.assertEqual(self.state(self.page(at=at), "days"), ("idle", "Not there yet"))

    def test_what_nobody_compares_never_looks_checked(self):
        for i in ("targets", "marketing", "suggest", "po"):
            s = self.page()["states"][i]
            self.assertEqual(s["level"], "idle", i)
            self.assertIn(s["word"], ("Not compared", "A suggestion"), i)

    def test_marketing_costs_name_their_months_and_sources(self):
        rows = copy.deepcopy(COSTS)
        for r in rows[1:]:
            if r[3] == "Lazada's programme fee":
                r[7] = "monthly file"
        now = self.page(costs=rows)["states"]["marketing"]["now"]
        self.assertIn("From the monthly marketplace cost file and Lazada's own monthly file.", now)
        self.assertIn("Final: Sep 2026.", now)
        self.assertIn("Not final yet: Oct 2026 and Nov 2026.", now)
        self.assertNotIn("own monthly file", self.page()["states"]["marketing"]["now"])
        self.assertEqual(self.page(costs=None)["states"]["marketing"]["word"], "Not set up")
        s = self.page(costs=None, costsWait="The marketing costs could not be used, so none is shown.")["states"]["marketing"]
        self.assertEqual((s["level"], s["word"], s["now"]), ("warn", "Not in", "The marketing costs could not be used, so none is shown."))

    def test_a_confirmed_month_with_an_open_order_is_open_as_in_the_report(self):
        fx = checked(figures.Files())
        for ym in ("2026-09", "2026-10"):
            for p in (SHOP, LAZ):
                fx.confirm(ym, p)
        month = next(m for m in fx.net["months"] if (m["month"], m["platform"]) == ("2026-09", SHOP))
        month["orders"][0][5], month["open"] = "a return is open", 1
        got = self.page(files=fx)
        self.assertEqual(self.cells(got, SHOP)["Sep"], ("info", "1 of 25 orders open"))
        self.assertEqual(self.cells(got, SHOP)["Oct"], ("ok", "Confirmed"))
        self.assertEqual(self.state(got, "market"), ("info", "Partly confirmed"))

    def test_a_month_that_only_waits_for_a_new_export_says_so(self):
        fx = checked(figures.Files())
        fx.confirm("2026-09", SHOP)
        month = next(m for m in fx.net["months"] if (m["month"], m["platform"]) == ("2026-09", SHOP))
        month["figure"][1], month["waits_for"] = "Provisional", "a new export of SiteGiant's payment report"
        self.assertEqual(self.cells(self.page(files=fx), SHOP)["Sep"], ("info", "Waits for a new export"))

    def test_a_month_with_orders_that_only_autocount_has_is_not_confirmed(self):
        fx = figures.Files()
        fx.confirm("2026-10", SHOP)
        fx.invoice(SHOP, "LATE-ONE", "IV-LATE-ONE", "2026-10-20", [["CAP-ONE", "Made-up Cap", 1, 60.0, 20.0, -6.0, -9.0, 0]])
        self.assertEqual(self.cells(self.page(files=fx, feed=nightly(fx)), SHOP)["Oct"], ("info", "Not confirmed yet"))

    def test_a_month_without_shopees_own_files_is_not_green(self):
        """They alone show what Shopee took back after the payout, and the row says that they are compared."""
        for to, cells in (("2026-09-30", {"Sep": ("ok", "Confirmed"), "Oct": ("info", "Shopee's files missing")}), ("2026-09-20", {"Sep": ("info", "Shopee's files missing"), "Oct": ("info", "Shopee's files missing")})):
            got = node(self.good(shopee=to))[0]
            self.assertEqual({k: v for k, v in self.cells(got, SHOP).items() if k in cells}, cells)
            self.assertEqual(self.cells(got, LAZ)["Oct"], ("ok", "Confirmed"), "Lazada has none")
            self.assertEqual(self.state(got, "market"), ("info", "Partly confirmed"))
            for row in ("payout", "export"):
                self.assertEqual(self.state(got, row), ("info", "Shopee's files missing"), row)
                self.assertIn("Shopee's own files do not reach the end of " + ("Oct 2026." if to == "2026-09-30" else "Sep 2026 and Oct 2026."), got["states"][row]["now"])

    def test_cost_and_stock_wait_for_shopees_own_files_while_the_weekly_file_is_in_use(self):
        """A refund that only they show brings the goods back into stock and takes their cost out."""
        got = node(self.good(shopee="2026-09-30"))[0]
        for row in ("cost", "stock"):
            self.assertEqual(self.state(got, row), ("info", "Shopee's files missing"), row)
            self.assertIn("Shopee's own files do not reach the end of Oct 2026.", got["states"][row]["now"])
        got = node(self.good(net=None, steps=False))[0]
        self.assertEqual([self.state(got, row) for row in ("cost", "stock")], [("ok", "Unchanged"), ("ok", "Adds up")], "both are AutoCount's own then")

    def test_autocounts_own_figures_are_as_weak_as_the_nightly_sales(self):
        """Nothing of SiteGiant or Shopify is in use, so only the nightly files are behind the cost and the stock."""
        got = node(self.good(net=None, steps=False, shopify={"why": "missing"}, at=self.sales_late("itemDays")))[0]
        for row in ("cost", "stock"):
            self.assertEqual(self.state(got, row), ("warn", "Late"), row)
            self.assertIn("Sales by item and day", got["states"][row]["now"])
        self.assertIn("Sales on Shopee and Lazada", got["states"]["units"]["now"], "each part is named, not only the orders")

    def test_the_running_month_needs_no_files_of_shopee_yet(self):
        def in_october(net):
            net["sitegiant"]["reports_read_on"] = "2026-10-31"
        got = node(self.good(in_october, shopee="2026-09-30", now="2026-11-01T09:00:00+08:00"))[0]
        self.assertEqual(self.state(got, "export"), ("ok", "Adds up"))

    def test_the_goods_received_back_stand_beside_the_cost_that_waits_for_them(self):
        """Until a returned item is on that list, its cost still counts. The sales do not wait for it."""
        def warned(net):
            net["sitegiant"]["stock_receives_warning"] = "The list of goods received back is 12 days old."
        def gone(net):
            net["sitegiant"]["stock_receives_read_on"] = None
        got = node(self.good(lambda net: net["sitegiant"].pop("stock_receives_read_on")))[0]
        for row in ("cost", "payout", "margin"):
            self.assertEqual(self.state(got, row), ("idle", "Not known"), row + ": a file from before the tool said so")
        self.assertIn("does not say how new the list of goods received back is", got["states"]["cost"]["now"])
        for change, word, says in ((warned, "Late", "The list of goods received back is 12 days old."), (gone, "Not in", "There is no list of goods received back, so returned goods keep their cost until AutoCount has a credit note.")):
            got = node(self.good(change))[0]
            for row in ("cost", "payout"):
                self.assertEqual(self.state(got, row), ("warn", word), row)
                self.assertIn(says, got["states"][row]["now"])
            self.assertEqual(self.state(got, "margin"), ("warn", word))
            self.assertIn("Cost", got["states"]["margin"]["now"])
            for row in ("market", "fees", "export", "orders", "units"):
                self.assertEqual(got["states"][row]["level"], "ok", row)
                self.assertNotIn("goods received back", got["states"][row]["now"])

    def test_cost_and_stock_are_as_weak_as_the_shopify_check_that_is_in_them(self):
        """Its list adds units and their cost to the sales by item."""
        got = node(self.good(shopify=self.shopify_list(made="2026-11-09T05:45:00+08:00")))[0]
        for row in ("cost", "stock"):
            self.assertEqual(self.state(got, row), ("warn", "Late"), row)
            self.assertIn("The weakest part of it: Sales on Shopify.", got["states"][row]["now"])

    def test_fees_that_do_not_lead_to_the_payout_are_named(self):
        """A refund after the payout: the sale less the fees is S$50.00 away from the payout, and the order says why."""
        fx = figures.Files()
        self.assertNotIn("payout", self.page(files=fx)["states"]["fees"]["now"])
        month = fx.net["sitegiant"]["months"][0]
        order = next(o for o in month["orders"] if o[7])
        for o in (order[2:5], ):
            order[2], order[4], order[5] = o[0] - 5000, o[2] + 5000, "refunded after the payout"
        month["totals"]["payout"] -= 5000
        month["totals"]["not_in_payout"] += 5000
        self.assertIn("On 1 order the sale less the fees is not the payout. The order says why.", self.page(files=fx)["states"]["fees"]["now"])
        order[5] = ""
        got = self.page(files=fx)["states"]["fees"]["now"]
        self.assertNotIn("The order says why", got)
        self.assertIn("On 1 order the sale less the fees is not the payout, and no reason is given.", got)
        def silent(net):
            month = net["sitegiant"]["months"][0]
            order = next(o for o in month["orders"] if o[7] and not o[4])
            order[2], order[4], order[5] = order[2] - 5000, order[4] + 5000, ""
            month["totals"]["payout"] -= 5000
            month["totals"]["not_in_payout"] += 5000
        self.assertEqual(self.state(node(self.good(silent))[0], "fees"), ("info", "Not all explained"), "also when every order is confirmed")
        row = self.rows["fees"]
        self.assertNotIn("to the cent", row["against"])
        self.assertIn("Where the two differ, the order says why", row["against"])
        self.assertIn("refund after the payout", row["open"])
        self.assertNotIn("The order's total is not", row["open"])

    def test_shopify_with_orders_left_out_is_not_checked(self):
        """AutoCount changed one since the check, the other has money on no item: both keep AutoCount's figures."""
        lst = self.shopify_list(to="2026-11-09", night="2026-11-10T03:00:00", orders=[("#1001", "2026-10-05", "CAP-ONE"), ("#1002", "2026-10-06", None)])
        got = self.page(shopify=lst, docs=[{"number": "#1001", "days": ["2026-11-09"]}])
        self.assertEqual(self.state(got, "shopify"), ("info", "2 orders not compared"))
        self.assertEqual(self.cells(got, "Shopify")["Oct"], ("info", "2 orders not compared"))
        for row in ("units", "margin"):
            self.assertIn("Sales on Shopify", got["states"][row]["now"])

    def test_a_shopify_check_that_does_not_reach_every_day_says_how_far(self):
        got = self.page(shopify=self.shopify_list(to="2026-10-31"))
        self.assertEqual(self.state(got, "shopify"), ("info", "Checked to 31 Oct"))
        self.assertEqual(self.cells(got, "Shopify"), {"Nov": ("idle", "Not compared"), "Oct": ("ok", "Checked"), "Sep": ("ok", "Checked"), "Aug": ("ok", "Checked")})
        got = self.page(shopify=self.shopify_list(first="2026-09-01"))
        self.assertEqual(self.state(got, "shopify"), ("info", "Checked from 1 Sep"))
        self.assertEqual(self.cells(got, "Shopify")["Aug"], ("idle", "Not compared"))
        got = self.page(shopify=self.shopify_list(to="2026-11-09", night="2026-11-10T03:00:00"), docs=[])
        self.assertEqual(self.state(got, "shopify"), ("info", "Checked to 9 Nov"))
        self.assertEqual(self.cells(got, "Shopify")["Oct"], ("info", "Checked an earlier night"), "AutoCount can have changed since")

    def test_a_shopify_check_that_is_late(self):
        got = self.page(shopify=self.shopify_list(made="2026-11-09T05:45:00+08:00"))
        self.assertEqual(self.state(got, "shopify"), ("warn", "Late"))
        self.assertEqual(self.cells(got, "Shopify")["Oct"], ("warn", "Late"))

    def test_the_margin_is_as_weak_as_its_fees_and_its_cost(self):
        got = self.page(shopify=self.shopify_list(), feed=self.final(Sep=since(cost=1)))
        self.assertEqual(self.state(got, "margin"), ("warn", "Moved"))
        self.assertEqual(got["states"]["margin"]["now"], "Because of: Sales on Shopee and Lazada, Shopee and Lazada fees and Cost.")

    def test_orders_are_as_weak_as_shopee_and_lazada(self):
        """Those orders are SiteGiant's, and no nightly check has them."""
        for more, want in (({"net": None}, ("warn", "Not compared")), (self.ten_days_on(), ("warn", "Late")), ({}, ("info", "Still open"))):
            got = self.page(**more)
            self.assertEqual(self.state(got, "orders"), want)
            self.assertIn("The weakest part of it: Sales on Shopee and Lazada.", got["states"]["orders"]["now"])
            self.assertIn("As of 1", got["states"]["orders"]["now"], "its own file is named too")
        self.assertEqual(self.state(self.page(**self.all_confirmed()), "orders"), ("ok", "Adds up"))

    def test_orders_are_as_weak_as_the_check_against_shopify_that_is_in_them(self):
        got = self.page(shopify=self.shopify_list(made="2026-11-09T05:45:00+08:00"), **self.all_confirmed())
        self.assertEqual(self.state(got, "orders"), ("warn", "Late"))
        self.assertIn("The weakest part of it: Sales on Shopify.", got["states"]["orders"]["now"])
        self.assertEqual(self.state(self.page(shopify=self.shopify_list(), **self.all_confirmed()), "orders"), ("ok", "Adds up"))

    def test_the_speed_is_as_weak_as_the_sales_in_it(self):
        """Since the Buying pages count the Hub's corrected units (INT-AUT292-063), SiteGiant's and Shopify's files are in them."""
        self.assertEqual(self.state(node(self.good())[0], "days"), ("ok", "Adds up"))
        for at, name in ((self.sales_late("feed", "itemDays"), "Sales and margin figures"), (self.sales_late("itemDays"), "Sales by item and day")):
            got = self.page(at=at)
            self.assertEqual(self.state(got, "days"), ("warn", "Late"), name)
            self.assertIn(name, got["states"]["days"]["now"])
        got = self.page(**self.ten_days_on())
        self.assertEqual(self.state(got, "days"), ("warn", "Late"))
        self.assertIn("SiteGiant's weekly figures", got["states"]["days"]["now"])
        self.assertEqual(self.state(self.page(net=None), "days"), ("ok", "Adds up"), "all units are AutoCount's then")

    def test_no_figure_with_autocounts_sales_in_it_is_green_while_those_are_late(self):
        """New orders, the cost and the days to check against Shopify come from the nightly files."""
        good = dict(self.all_confirmed(), shopify=self.shopify_list())
        got, bad = self.page(**good), self.page(at=self.sales_late(), **good)
        for row, word in (("market", "Confirmed"), ("fees", "Confirmed"), ("shopify", "Checked"), ("cost", "Unchanged"), ("margin", "Adds up"), ("units", "Adds up")):
            self.assertEqual(self.state(got, row), ("ok", word), row)
            self.assertEqual(self.state(bad, row), ("warn", "Late"), row)
        self.assertIn('The newest figures in the file "Sales and margin figures" are of 8 Nov 2026', bad["states"]["shopify"]["now"])
        for column in (SHOPS, SHOP, LAZ, "Shopify"):
            self.assertEqual(self.cells(bad, column)["Oct"], ("warn", "Late"), column)
        self.assertEqual(self.state(self.steps(self.explained, at=self.sales_late()), "payout"), ("warn", "Late"))
        self.assertEqual(self.state(self.steps(self.explained, at=self.sales_late()), "export"), ("ok", "Adds up"), "nothing of AutoCount's is in those steps")

    def test_the_cost_of_shopee_and_lazada_is_as_old_as_the_weekly_file(self):
        got = self.page(**self.ten_days_on())
        self.assertEqual(self.state(got, "cost"), ("warn", "Late"))
        self.assertIn("SiteGiant's weekly figures", got["states"]["cost"]["now"])
        for column in (SHOP, LAZ):
            cells = self.cells(node(self.good(shopify={"why": "missing"}, **self.ten_days_on()))[0], column)
            self.assertEqual((cells["Sep"], cells["Oct"]), (("warn", "Late"),) * 2, column)
        self.assertEqual(self.state(self.page(feed=self.final(Sep=since(cost=1)), **self.ten_days_on()), "cost"), ("warn", "Moved"), "what is known to be wrong comes first")
        self.assertEqual(self.state(self.page(net=None), "cost"), ("ok", "Unchanged"), "all of it is AutoCount's then")

    def test_stock_is_as_weak_as_what_its_weeks_and_its_buying_page_are_made_of(self):
        for at, name in ((self.sales_late("itemDays"), "Sales by item and day"), (self.sales_late("state"), "Stock history")):
            got = self.page(at=at)
            self.assertEqual(self.state(got, "stock"), ("warn", "Late"), name)
            self.assertIn(name, got["states"]["stock"]["now"])
            self.assertIn("As of 11 Nov 2026, 8:00 am.", got["states"]["stock"]["now"])
        got = self.page(**self.ten_days_on())
        self.assertEqual(self.state(got, "stock"), ("warn", "Late"))
        self.assertIn("SiteGiant's weekly figures", got["states"]["stock"]["now"])
        self.assertEqual(self.state(self.page(files=checked(figures.Files()), at=dict(self.at, state=None)), "stock"), ("ok", "Adds up"), "without the stock history no page shows a stock from it")

    def test_a_suggestion_is_as_weak_as_its_own_files_only(self):
        for key, name in (("state", "Stock history"), ("purchasing", "Purchase orders"), ("itemDays", "Sales by item and day")):
            for at, word in ((self.sales_late(key), "Late"), (dict(self.at, **{key: None}), "Not in")):
                got = self.page(at=at)
                self.assertEqual(self.state(got, "suggest"), ("warn", word), key)
                self.assertIn(name, got["states"]["suggest"]["now"])
        late = self.ten_days_on()
        self.assertEqual(self.state(self.page(**late), "suggest"), ("warn", "Late"), "its past sales are SiteGiant's too")
        self.assertEqual(self.state(self.page(net=None), "suggest"), ("idle", "A suggestion"), "all units are AutoCount's then")
        self.assertEqual(self.state(self.page(at=self.sales_late("index")), "suggest"), ("idle", "A suggestion"), "the stock in it is the stock history's")

    def test_the_profit_after_marketing_is_as_weak_as_the_fees_and_the_cost(self):
        self.assertEqual(self.state(node(self.good(net=None, steps=False))[0], "marketing"), ("warn", "Not compared"), "only the fees are AutoCount's")
        moved = self.good()
        moved["feed"]["months"][1]["changed_since_final"] = since(cost=1)
        self.assertEqual(self.state(node(moved)[0], "marketing"), ("warn", "Moved"), "only the cost")
        got = self.page(**self.ten_days_on())
        self.assertEqual(self.state(got, "marketing"), ("warn", "Late"))
        self.assertIn("Not final yet: Oct 2026", got["states"]["marketing"]["now"])
        self.assertEqual(self.state(self.page(costs=None, **self.ten_days_on()), "marketing"), ("idle", "Not set up"), "no figure of it is shown")

    def test_the_profit_after_marketing_does_not_wait_for_the_check_against_shopify(self):
        """It is of Shopee and Lazada only. The cost of all channels does wait for it."""
        for list_ in (self.shopify_list(made="2026-11-09T05:45:00+08:00"), self.shopify_list(to="2026-11-08")):
            good, got = node(self.good(), self.good(shopify=list_))
            self.assertNotEqual(got["states"]["cost"]["level"], "ok")
            self.assertEqual(got["states"]["marketing"], good["states"]["marketing"])
            self.assertEqual(self.state(got, "marketing"), ("idle", "Not compared"))
        moved = self.good(shopify=self.shopify_list(made="2026-11-09T05:45:00+08:00"))
        moved["feed"]["months"][1]["changed_since_final"] = since(cost=1)
        got = node(moved)[0]
        self.assertEqual(self.state(got, "marketing"), ("warn", "Moved"))
        self.assertIn("The cost of Sep 2026 changed after the month was final.", got["states"]["marketing"]["now"])

    def test_units_are_as_good_as_the_orders_they_are_compared_with(self):
        got = self.page(at=dict(self.at, orders=None))["states"]["units"]
        self.assertIn("Orders", got["now"])
        self.assertEqual(got["level"], "warn")

    def test_steps_that_were_refused_say_so(self):
        got = self.page(files=checked(Reports()), steps=True, exports=None)["states"]
        self.assertEqual((got["payout"]["word"], got["export"]["word"]), ("Adds up", "Not there yet"))
        got = self.page(payments=None, exports={"data": None, "line": "They do not add up. Reference: HUB-MADE-UP."})["states"]
        self.assertEqual((got["payout"]["word"], got["export"]["word"]), ("Not in", "Not in"))
        self.assertIn("HUB-MADE-UP", got["export"]["now"])
        for net in ({}, {"net": None}):     # with the file in, and before it is
            got = self.page(loads={"netSales": "loading"}, **net)
            for row in ("payout", "export"):
                self.assertEqual(self.state(got, row), ("idle", "Loading"))

    def steps(self, change=lambda net: None, **more):
        """Both pages of steps, as SiteGiant's weekly file has them."""
        fx = checked(Reports())
        fx.net["finance_exports"] = Block().net["finance_exports"]
        change(fx.net)
        return self.page(files=fx, steps=True, **more)

    def test_steps_that_lead_to_other_figures_than_the_pages_show_do_not_add_up(self):
        got = self.steps(lambda net: net.pop("sitegiant"))
        for row in ("payout", "export"):
            self.assertEqual(self.state(got, row), ("warn", "Not compared"), row)
            self.assertIn("AutoCount's figures", got["states"][row]["now"])

    def test_a_margin_that_the_tab_holds_back_is_no_margin_that_adds_up(self):
        got = self.steps(other=.01)
        self.assertEqual(self.state(got, "payout"), ("warn", "Does not agree"))
        self.assertIn("Sep 2026 and Oct 2026", got["states"]["payout"]["now"])
        self.assertIn("it does not agree with Home to the cent", got["states"]["payout"]["now"])
        def lost(net):
            net["sitegiant"]["months"] = [m for m in net["sitegiant"]["months"] if (m["month"], m["platform"]) != ("2026-10", LAZ)]
        got = self.steps(lost)["states"]["payout"]
        self.assertEqual((got["level"], got["word"]), ("info", "Not all compared"), "what was not compared did not disagree")
        self.assertIn("The payout of Oct 2026 is not compared with the other pages: SiteGiant's figures per item do not have this month.", got["now"])
        self.assertNotIn("does not lead", got["now"])
        self.assertNotIn("Sep 2026", got["now"])
        got = self.steps(lost, other=.01)["states"]["payout"]
        self.assertEqual((got["level"], got["word"]), ("warn", "Does not agree"), "Shopee of the same month does not agree, and that comes first")
        self.assertIn("does not lead to the margin of Sep 2026 and Oct 2026", got["now"])
        self.assertIn("The payout of Oct 2026 is not compared", got["now"])

    def test_a_month_that_the_sales_files_do_not_have_is_not_compared(self):
        got = self.steps(ahead="2026-10")["states"]["payout"]
        self.assertEqual((got["level"], got["word"]), ("info", "Not all compared"))
        self.assertIn("The payout of Oct 2026 is not compared with the other pages: the sales files do not have this month.", got["now"])

    @staticmethod
    def explained(net, known=True, exported=True):
        """Every step has its reason. known: Lazada's cancelled orders of September too. exported: September has its order export."""
        block = Block()
        for ym in ("2026-09", "2026-10"):
            block.replace(SHOP, [o for o in Block.ORDERS[SHOP] if "not_explained" not in o[5]], ym)
        if known:
            block.replace(LAZ, Block.ORDERS[LAZ], "2026-09", never="x")
        for p in (SHOP, LAZ) if exported else ():
            block.of(p, "2026-09")["order_export"].update(read=True, why="")
        net["finance_exports"] = block.net["finance_exports"]

    def test_export_steps_with_something_unexplained_say_so(self):
        got = self.steps()
        self.assertEqual(self.state(got, "export"), ("info", "Not all explained"))
        self.assertIn("Oct 2026", got["states"]["export"]["now"])
        self.assertEqual(self.state(self.steps(self.explained), "export"), ("ok", "Adds up"))
        now = self.steps(lambda net: self.explained(net, known=False))["states"]["export"]["now"]
        self.assertIn("A part of Sep 2026 is not known or has no reason yet: Checks, Data issues, names it.", now, "a step of an export that is used")
        now = self.steps(lambda net: self.explained(net, known=False, exported=False))["states"]["export"]["now"]
        self.assertNotIn("names it", now, "without the export Data issues says that it is not used, and names no part of it")
        self.assertIn("The order export of Sep 2026 is not in the reports", now)

    def test_a_total_that_is_not_the_order_exports_is_not_green(self):
        """Without the export the way starts from the payment report, and says so."""
        got = self.steps(lambda net: self.explained(net, exported=False))
        self.assertEqual(self.state(got, "export"), ("info", "Months missing"))
        self.assertIn("The order export of Sep 2026 is not in the reports: the steps start from the payment report.", got["states"]["export"]["now"])

    def odd_fee(self, net):
        """Our fee of one order of October is S$3.00 more than the report's, and no reason in the report says why."""
        self.explained(net)
        block = net["sitegiant"]
        month = next(m for m in block["months"] if (m["month"], m["platform"]) == ("2026-10", SHOP))
        order = next(o for o in month["orders"] if o[7] and not o[4])
        order[7][0][block["item_columns"].index("commission")] += 300
        order[4], order[5] = -300, "made-up note"
        month["totals"]["not_in_payout"] -= 300

    def test_a_fee_without_a_reason_is_never_green(self):
        got = self.steps(self.odd_fee)
        self.assertEqual(self.state(got, "payout"), ("info", "Not all explained"))
        self.assertIn("A fee of Oct 2026 differs without a reason: Checks, Data issues, names it.", got["states"]["payout"]["now"])
        self.assertNotIn("Sep 2026", got["states"]["payout"]["now"])
        self.assertEqual(self.state(got, "export"), ("ok", "Adds up"), "the fees are not in those steps")
        self.assertIn("A fee of Oct 2026 differs", got["states"]["fees"]["now"])
        self.assertEqual(self.state(node(self.good(self.odd_fee))[0], "fees"), ("info", "Not all explained"), "also when every order is confirmed")

    def lost(self, key, *platforms, listed=True):
        """October of these platforms is not in the reports. listed: the file names it as missing."""
        def change(net):
            self.explained(net)
            net[key]["months"] = [m for m in net[key]["months"] if m["month"] != "2026-10" or m["platform"] not in platforms]
            net[key]["months_missing"] = [{"month": "2026-10", "platform": p, "why": "no file was given"} for p in platforms]
        return change

    def test_a_month_of_one_platform_that_the_reports_do_not_have_is_named(self):
        for key, row in (("payment_reports", "payout"), ("finance_exports", "export")):
            got = self.steps(self.lost(key, LAZ))
            self.assertEqual(self.state(got, row), ("info", "Months missing"), row)
            self.assertIn("Lazada of Oct 2026 is not in the reports.", got["states"][row]["now"])
            got = self.steps(self.lost(key, SHOP, LAZ))
            self.assertEqual(self.state(got, row), ("info", "Months missing"), row)
            self.assertIn(" Oct 2026 is not in the reports.", got["states"][row]["now"])
            self.assertNotIn("Lazada", got["states"][row]["now"])

    def test_a_month_that_only_the_weekly_file_knows_is_named_when_it_is_missing(self):
        """July is before AutoCount's first day here, so nothing but the file itself says that it is missing."""
        def change(net):
            self.explained(net)
            net["months"].append(dict(copy.deepcopy(net["months"][0]), month="2026-07", platform=LAZ, figure=[0, "Provisional", 0], days=[], orders=[], orders_count=0, open=0, no_reason=0))
            for key in ("payment_reports", "finance_exports"):
                net[key]["months_missing"] = [{"month": "2026-07", "platform": LAZ, "why": "an older tool read it"}]
        got = self.steps(change)
        for row in ("payout", "export"):
            self.assertEqual(self.state(got, row), ("info", "Months missing"), row)
            self.assertIn("Lazada of Jul 2026 and Shopee of Aug 2026 are not in the reports.", got["states"][row]["now"], "AutoCount has sales on Shopee in August, between two months of the file")

    def test_reports_without_any_month_lead_to_nothing(self):
        def none(key):
            def change(net):
                self.explained(net)
                net[key]["months_missing"] = [{"month": m["month"], "platform": m["platform"], "why": "no file was given"} for m in net[key]["months"]]
                net[key]["months"] = []
            return change
        for key, row in (("payment_reports", "payout"), ("finance_exports", "export")):
            got = self.steps(none(key))
            self.assertEqual(self.state(got, row), ("warn", "Not in"), row)
            self.assertNotIn("lead to our net sales", got["states"][row]["now"])

    def test_a_month_that_the_weekly_file_does_not_even_name_is_named(self):
        """Lazada sold in October, and no part of the weekly file has it."""
        def change(net):
            self.explained(net)
            for months in (net, net["sitegiant"], net["payment_reports"], net["finance_exports"]):
                months["months"] = [m for m in months["months"] if (m["month"], m["platform"]) != ("2026-10", LAZ)]
        got = self.steps(change)
        for row in ("payout", "export"):
            self.assertNotEqual(got["states"][row]["level"], "ok", row)
            self.assertIn("Lazada of Oct 2026 is not in the reports.", got["states"][row]["now"], row)

    def test_the_last_month_missing_for_both_platforms_is_named(self):
        """The weekly file was read on 9 Nov and ends with September. November is still running, so it is no gap."""
        def change(net):
            self.explained(net)
            for months in (net, net["sitegiant"], net["payment_reports"], net["finance_exports"]):
                months["months"] = [m for m in months["months"] if m["month"] != "2026-10"]
        got = self.steps(change)
        for row in ("payout", "export"):
            self.assertEqual(self.state(got, row), ("info", "Months missing"), row)
            self.assertIn(" Oct 2026 is not in the reports.", got["states"][row]["now"])
            self.assertNotIn("Nov 2026", got["states"][row]["now"])

    def test_the_margin_of_the_steps_is_not_green_with_a_cost_that_moved(self):
        for cost, want in ((1, ("warn", "Moved")), (None, ("idle", "Not compared"))):
            got = self.steps(self.explained, feed=self.final(Sep=since(cost=cost)))
            self.assertEqual(self.state(got, "payout"), want)
            self.assertIn("The cost of Sep 2026 ", got["states"]["payout"]["now"])
            self.assertEqual(self.state(got, "export"), ("ok", "Adds up"), "no cost is in those steps")
        self.assertEqual(self.state(self.steps(self.explained, feed=self.final(Aug=since(cost=1))), "payout"), ("ok", "Adds up"), "the reports have no August")
        self.assertLessEqual({"payout", "export", "cost"}, set(self.static["views"]["sales issues"]), "the page that names the trouble leads to them")

    def test_a_refund_that_cannot_be_read_is_not_green(self):
        def change(net, kind):
            self.explained(net)
            month = next(m for m in net["finance_exports"]["months"] if (m["month"], m["platform"]) == ("2026-10", LAZ))
            month["return_list"][kind].update(each_once=None, column=None)
        for kind in ("in_part", "not_given_back"):
            got = self.steps(lambda net: change(net, kind))  # noqa: B023
            self.assertEqual(self.state(got, "export"), ("info", "Not all explained"), kind)
            self.assertIn("A refund of Oct 2026 on the return list cannot be read", got["states"]["export"]["now"])

    def test_all_that_is_wrong_with_the_steps_is_said_together(self):
        def change(net):
            self.lost("payment_reports", LAZ)(net)
            month = next(m for m in net["sitegiant"]["months"] if (m["month"], m["platform"]) == ("2026-10", SHOP))
            order, cols = next(o for o in month["orders"] if o[7] and not o[4]), net["sitegiant"]["item_columns"]
            order[7][0][cols.index("commission")] += 300
            order[4], order[5] = -300, "made-up note"
            month["totals"]["not_in_payout"] -= 300
        now = self.steps(change)["states"]["payout"]["now"]
        self.assertIn("A fee of Oct 2026 differs", now)
        self.assertIn("Lazada of Oct 2026 is not in the reports.", now)

    def test_steps_of_a_weekly_file_that_is_too_old_are_late(self):
        got = self.steps(now="2026-11-19T09:00:00+08:00")
        for row in ("payout", "export"):
            self.assertEqual(self.state(got, row), ("warn", "Late"), row)

    def test_the_way_from_the_payout_says_which_orders_are_in_it(self):
        row = self.rows["payout"]
        self.assertNotIn("Only orders", row["open"])
        self.assertIn("without a payout", row["from"])
        self.assertIn("AutoCount", row["from"])

    def test_to_the_cent_stands_only_where_nothing_else_is_let_through(self):
        """Another row that wants to say so needs its own look at the code first."""
        self.assertEqual({f["id"] for f in self.static["figures"] if "to the cent" in f["against"]}, {"shops", "payout", "export", "orders", "cost", "old"})
        self.assertIn("a cent for each such line, two at least", self.rows["cost"]["against"])
        self.assertIn("what is left", self.rows["payout"]["against"])
        self.assertIn("what is left", self.rows["export"]["against"])
        self.assertEqual([l["check"] for l in self.static["lanes"] if "to the cent" in l["check"]], [self.static["lanes"][0]["check"]])


class EveryFileOfEveryFigure(Case):
    """BEHIND is the one list of the files behind each figure. Each file of it is made late, missing and damaged here.
    TRACE is the same list with the files of the figures inside, followed by hand from where the Hub makes each figure back to its files."""
    NIGHT, WEEK = {"feed", "itemDays"}, {"weekly", "shopeeFiles"}
    TRACE = {"shops": NIGHT, "market": NIGHT | WEEK, "fees": NIGHT | WEEK, "payout": NIGHT | WEEK | {"received"}, "export": WEEK, "shopify": NIGHT | {"shopify"},
             "units": NIGHT | WEEK | {"shopify", "orders"}, "orders": NIGHT | WEEK | {"shopify", "orders"}, "cost": NIGHT | WEEK | {"received", "shopify"}, "margin": NIGHT | WEEK | {"received", "shopify"},
             "stock": NIGHT | WEEK | {"index", "shopify", "state"}, "days": NIGHT | WEEK | {"received", "shopify", "state"}, "po": {"purchasing"}, "suggest": NIGHT | WEEK | {"shopify", "state", "purchasing"}, "consign": {"consignment"}, "old": {"ac1Money"},
             "marketing": NIGHT | WEEK | {"costs", "received"}, "targets": {"targets"}}
    GREEN = {"shops", "market", "fees", "payout", "export", "shopify", "units", "orders", "cost", "margin", "stock", "days", "consign", "old"}
    # Without these files the page shows other figures, or none: AutoCount's own ones, which the nightly check has, or no Buying page.
    STAYS = {("weekly", "missing"): {"cost", "stock", "days"}, ("weekly", "damaged"): {"cost", "stock", "days"}, ("received", "damaged"): {"cost", "stock", "days"},
             ("shopify", "missing"): {"cost", "stock", "days", "orders"}, ("shopify", "damaged"): {"cost", "stock", "days", "orders"}, ("state", "missing"): {"stock"}}

    def behind(self, row):
        """Every file of a figure in BEHIND, with those of the figures in it."""
        b = self.static["behind"][row]
        rows = [x for x in b.get("made", []) + b.get("inUse", []) if x in self.rows]
        own = [b["main"]] if "main" in b else []
        return set(own + b.get("files", []) + [x for x in b.get("inUse", []) if x not in self.rows]).union(*(self.behind(x) for x in rows))

    def faults(self):
        """{file: {fault: job}}. A file that is read once cannot be late."""
        def part(**fields):
            return lambda net: net["sitegiant"].update(fields)
        out = {k: {"late": self.good(at=self.sales_late(k)), "missing": self.good(at=dict(self.at, **{k: None})), "damaged": self.good(at=dict(self.at, **{k: "no date"}))} for k in self.at}
        out["weekly"] = {"late": self.good(part(reports_read_on="2026-10-31")), "missing": self.good(net=None, steps=False), "damaged": self.good(part(version=9))}
        out["received"] = {"late": self.good(part(stock_receives_warning="The list of goods received back is too old.")), "missing": self.good(part(stock_receives_read_on=None)), "damaged": self.good(part(stock_receives_read_on="last week"))}
        out["shopeeFiles"] = {"late": self.good(shopee="2026-09-20"), "missing": self.good(shopee=""), "damaged": self.good(shopee="no day")}
        out["shopify"] = {"late": self.good(shopify=self.shopify_list(made="2026-11-09T05:45:00+08:00")), "missing": self.good(shopify={"why": "missing"}), "damaged": self.good(shopify={"raw": {"schema": "another"}})}
        for k in ("ac1Money", "targets"):
            out[k] = {"missing": self.good(loads={k: "failed"}), "damaged": self.good(loads={k: "failed"})}
        out["costs"] = {k: self.good(costs=None, costsWait="The marketing costs could not be used.") for k in ("missing", "damaged")}
        return out

    def test_with_every_file_on_time_all_that_can_be_green_is_green(self):
        got = node(self.good())[0]["states"]
        self.assertEqual({k: v["word"] for k, v in got.items() if k in self.GREEN and v["level"] != "ok"}, {})
        self.assertEqual({k for k, v in got.items() if v["level"] == "ok"}, self.GREEN)
        self.assertEqual({k for k, v in got.items() if v["level"] == "warn"}, set(), "no warning without a reason")

    def test_the_table_has_every_figure_and_every_file_of_it_is_tried(self):
        self.assertEqual({row: self.behind(row) for row in self.static["behind"]}, self.TRACE)
        self.assertEqual(set(self.TRACE), set(self.rows))
        self.assertEqual(set().union(*self.TRACE.values()), set(self.faults()))

    def test_no_figure_is_green_with_a_file_late_missing_or_damaged(self):
        """And no figure is weaker for a file that is not in it."""
        cases = [(name, fault, job) for name, by in self.faults().items() for fault, job in by.items()]
        good, *all_got = node(self.good(), *(job for _, _, job in cases))
        for (name, fault, _), got in zip(cases, all_got):
            refused = "weekly" if (name, fault) == ("received", "damaged") else name       # the weekly file is refused with it
            hit = {row for row in self.rows if refused in self.TRACE[row]}
            level = {row: got["states"][row]["level"] for row in self.rows}
            with self.subTest(file=name, fault=fault):
                self.assertEqual({row for row in hit if level[row] == "ok"}, self.STAYS.get((name, fault), set()))
                self.assertEqual([row for row in self.rows if got["states"][row]["word"] == "Not there yet"], [], "the fault is the one meant")
                if name in self.NIGHT:
                    self.assertEqual({c["level"] for r in got["months"]["rows"] for c in r["cells"]} - {"warn", "idle", "info"}, set(), "nor a month")
                self.assertEqual({row for row in self.rows if row not in hit and level[row] != good["states"][row]["level"]}, set())


class ThePage(Case):
    def test_every_figure_of_the_picture_has_its_own_state_beside_it(self):
        got = self.page(html=True, files=checked(figures.Files()), at=dict(self.at, state=None))
        lanes = re.findall(r'<li class="sr-lane">.*?</li>', got["html"], re.S)
        self.assertEqual(len(lanes), len(self.static["lanes"]))
        for lane, h in zip(self.static["lanes"], lanes):
            self.assertEqual(re.findall(r'data-how="([a-z]+)">[^<]*</a><span class="pill ([a-z]+)">([^<]*)</span>', h), [(i, *self.state(got, i)) for i in lane["rows"]])
            worst = max((self.state(got, i)[0] for i in lane["rows"]), key=("ok", "info", "idle", "warn").index)
            self.assertIn('class="sr-check %s"' % worst, h, "the check has the colour of its weakest figure")
        self.assertEqual([self.state(got, i)[1] for i in ("stock", "days")], ["Adds up", "Not in"])

    def test_the_picture_comes_first_then_the_months_then_the_rows(self):
        h = self.page(html=True)["html"]
        self.assertLess(h.index('class="sr-map"'), h.index('class="sr-months'))
        self.assertLess(h.index('class="sr-months'), h.index('id="how-shops"'))
        for f in self.static["figures"]:
            self.assertEqual(h.count('id="how-%s"' % f["id"]), 1, f["id"])
        text = plain(h)
        for word in ("Comes from", "Checked against", "Shown on", "Marketplace report", "Consignment", "Not proven yet", "If the check fails", "Now"):
            self.assertIn(word, text)

    def test_the_row_a_reader_came_for_is_marked(self):
        h = self.page(html=True, pick="cost")["html"]
        self.assertEqual(re.findall(r'<article[^>]*aria-current="true"[^>]*>', h), re.findall(r'<article[^>]*id="how-cost"[^>]*>', h))

    def test_the_way_back_names_the_page_the_reader_came_from(self):
        self.assertIn("data-how-back>Back to Buying, Stock and POs</button>", self.page(html=True, back="Buying, Stock and POs")["html"])
        self.assertNotIn("data-how-back", self.page(html=True)["html"])

    def test_on_a_phone_a_row_opens_at_a_press_and_the_picked_one_is_open(self):
        folded = r"<details><summary>"
        self.assertNotRegex(self.page(html=True)["html"], folded)
        h = self.page(html=True, phone=True, pick="cost")["html"]
        self.assertEqual(len(re.findall(folded, h)), len(self.rows) - 1)
        self.assertIn("<details open>", h[h.index('id="how-cost"'):h.index('id="how-margin"')])

    def test_text_from_a_file_is_text_only(self):
        h = self.page(html=True, exports={"data": None, "line": "<img src=x onerror=alert(1)>"})["html"]
        self.assertNotIn("<img", h)
        self.assertIn("&lt;img", h)

    def test_only_the_pages_own_colours(self):
        css = (ROOT / "dashboards/hub/hub_sources.css").read_text(encoding="utf-8")
        self.assertNotRegex(re.sub(r"/\*.*?\*/", "", css, flags=re.S), r"#[0-9a-fA-F]{3,8}\b|rgb|hsl")
        used = lambda *files: {v for f in files for v in re.findall(r"var\((--[a-z-]+)\)", (ROOT / "dashboards" / f).read_text(encoding="utf-8"))}  # noqa: E731
        self.assertEqual(used("hub/hub_sources.css") - used("shared/xb_look.css", "hub/hub_look.css", "hub/hub_targets.css", "hub/hub_place.css", "shared/xb_dash_top.css"), set())

    def test_it_fits_a_computer_and_a_phone(self):
        css = "".join((ROOT / "dashboards" / p).read_text(encoding="utf-8") for p in ("shared/xb_look.css", "hub/hub_look.css", "hub/hub_sources.css"))
        wide, phone = (self.fit(css, phone, name, *size) for phone, name, *size in ((False, "wide", 1280, 900), (True, "phone", 375, 700)))
        self.assertEqual((wide["wide"], wide["cut"], wide["across"]), (0, 0, True), wide)
        self.assertEqual((phone["wide"], phone["cut"], phone["down"], phone["small"]), (0, 0, True, 0), phone)

    def fit(self, css, phone, name, *size):
        body = self.page(html=True, phone=phone)["html"] + node({"fn": "links", "view": "home"})[0]
        page = ("<!doctype html><html><head><meta charset='utf-8'><style>* { box-sizing: border-box; } body { margin: 0; padding: 12px; font-family: Arial; } .scroll { overflow-x: auto; }" + css + "</style></head><body><main id='view'>" + body +
                "</main><script>const box = (n) => n.getBoundingClientRect(), all = (q) => [].slice.call(document.querySelectorAll(q)), lane = all('.sr-lane')[1], parts = [].slice.call(lane.querySelectorAll('.sr-from, .sr-check, .sr-to')).map(box);"
                "window.__xbt_result = { wide: document.documentElement.scrollWidth - innerWidth, cut: all('.sr-months .scroll, .sr-map *').filter((n) => n.scrollWidth > n.clientWidth + 1 && getComputedStyle(n).display !== 'inline').length,"
                " across: parts[0].right <= parts[1].left && parts[1].right <= parts[2].left, down: parts[0].bottom <= parts[1].top && parts[1].bottom <= parts[2].top, small: all('a, summary').filter((n) => box(n).height < 44).length }; window.__xbt_done = true;</script></body></html>")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            return run_chrome(page, tmp, [(name, *size)], "sources")[0]["result"]


if __name__ == "__main__":
    unittest.main()
