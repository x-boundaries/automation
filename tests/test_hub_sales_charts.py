"""Offline tests for past sales as charts on the XB Performance Hub (dashboards/hub/hub_sales_charts.js, #292 rows 231 and 214): the period
with Node, and the charts, their tables and their buttons on a page with headless Chrome. The figures go through the real hub_metrics.js.
Made-up figures only; no network. A missing Node or Chrome fails the tests."""

import json
import re
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

from tests.test_xb_dash_top import run_chrome

ROOT = Path(__file__).resolve().parents[1]
HUB, SHARED = ROOT / "dashboards" / "hub", ROOT / "dashboards" / "shared"
MODULE = HUB / "hub_sales_charts.js"
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture").read_text(encoding="utf-8"))
MAIN = FIXTURE["main"]                                    # every channel, 1 Oct to 10 Nov 2026
STORES = {"views": [{"name": "mg_pos", "label": "MG store (till)"}, {"name": "shopify", "label": "Shopify"}, {"name": "marketplace", "label": "Marketplace"}],
          "months": [{"month": m, "views": {n: {"sales": v, "units": 1} for n, v in row.items()}} for m, row in (("2026-10", {"mg_pos": 10.5, "shopify": 200, "marketplace": 30}), ("2026-11", {"mg_pos": 1, "shopify": 2, "marketplace": 3}))]}
STORES["months"][0]["views"]["marketplace"]["own"] = "1 of 9 orders from AutoCount"


def period(code):
    p = subprocess.run(["node", "-e", "const S = require(process.argv[1]); const store = (v) => { const m = { v }; return { getItem: () => m.v, setItem: (k, x) => { m.v = x; }, m }; }; process.stdout.write(JSON.stringify((() => {" + code + "})()));", str(MODULE)],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


SPAN = "const span = (first, last) => () => ({ first, last }); const at = (p) => { const g = p.get(); return [g.from, g.to, g.last]; };"


class Period(unittest.TestCase):
    def test_the_last_months_end_with_the_newest_and_never_begin_before_the_first(self):
        got = period(SPAN + "const p = S.period(span('2026-08', '2027-02'), () => store(null)), out = [at(p)]; ['3', '6', '12', 'all'].forEach((k) => { p.last(k); out.push(at(p)); }); return [S.LAST].concat(out);")
        self.assertEqual(got, ["6", ["2026-09", "2027-02", "6"], ["2026-12", "2027-02", "3"], ["2026-09", "2027-02", "6"], ["2026-08", "2027-02", "12"], ["2026-08", "2027-02", "all"]])

    def test_it_is_kept_on_the_device_and_moves_on_with_the_months(self):
        got = period(SPAN + "const s = store(null), a = S.period(span('2026-08', '2027-02'), () => s); a.last('3'); const b = S.period(span('2026-08', '2027-03'), () => s); const one = at(b); b.own('2026-10', '2026-12'); return [one, at(S.period(span('2026-08', '2027-03'), () => s))];")
        self.assertEqual(got, [["2027-01", "2027-03", "3"], ["2026-10", "2026-12", ""]])

    def test_a_kept_period_that_no_longer_fits_gives_the_usual_one_without_an_error(self):
        for kept in ('{"from":"2026-01","to":"2026-10"}', '{"from":"2026-10","to":"2027-09"}', '{"from":"2026-12","to":"2026-10"}', '{"from":"2026-13","to":"2027-01"}', '{"last":"7"}', '{"from":5}', "[]", "null", "not json", '"x"'):
            got = period(SPAN + "return at(S.period(span('2026-08', '2027-02'), () => store(" + json.dumps(kept) + ")));")
            self.assertEqual(got, ["2026-09", "2027-02", "6"], kept)

    def test_a_device_that_keeps_nothing_keeps_it_for_the_visit(self):
        self.assertEqual(period(SPAN + "const p = S.period(span('2026-08', '2027-02'), () => { throw new Error('blocked'); }); p.last('3'); return at(p);"), ["2026-12", "2027-02", "3"])


PAGE = """<!doctype html><meta name="viewport" content="width=device-width"><style>:root { --surface: #fff; --sunk: #eee; --ink: #111; --muted: #555; --line: #ddd; --line-strong: #888; --accent: #00f; --accent-soft: #eef; --navy: #003; --on-navy: #fff; --on-navy-muted: #ccd;
  --action: #333; --on-action: #fff; --ok: #060; --ok-soft: #dfd; --warn: #850; --warn-soft: #fec; --crit: #b00; --crit-soft: #fdd; --font-body: Arial, sans-serif; --radius: 10px; } * { box-sizing: border-box; } body { margin: 0; padding: 0 16px; font: 15px/1.55 Arial, sans-serif; } button { font: inherit; } .scroll { overflow-x: auto; } td { white-space: nowrap; }
/* The tiles as the page has them. */
.calm-kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 160px), 1fr)); gap: 10px; } .calm-kpi { border: 1px solid var(--line); padding: 10px 12px; display: grid; gap: 2px; align-content: start; min-width: 0; } .calm-kpi .v { font-size: 1.45rem; font-weight: 600; line-height: 1.2; white-space: nowrap; }
@media (max-width: 640px) { .calm-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } } @media (max-width: 380px) { .calm-kpi .v { font-size: 1.25rem; } }
__CSS__</style><div id="view"></div><script>__JS__</script><script>
(async () => {
  const HM = window.XBHubMetrics, out = window.__xbt_result = {}, view = document.getElementById("view"), tick = () => new Promise((r) => setTimeout(r, 20)), errors = [], F = __DATA__;
  addEventListener("error", (e) => errors.push(e.message));
  while (innerWidth + "px" !== frameElement.style.width) await tick();
  try {
    localStorage.clear();
    const model = HM.parseItemDays(F.days), feed = HM.parseMarginFeed(F.feed), s = { channels: [], compare: true, held: 0 };
    const esc = (t) => String(t).replace(/[&<>"]/g, (c) => "&#" + c.charCodeAt(0) + ";"), money = (c) => (c < 0 ? "-" : "") + "S$" + HM.formatCents(Math.abs(c));
    const S = window.XBHubSalesCharts.make({ HM, XC: window.XBCharts, esc, money, how: (n) => '<details><summary>How</summary>' + n.map((t) => '<p class="note">' + esc(t) + "</p>").join("") + "</details>", arrow: (c) => c === null ? "no %" : (c > 0 ? "up " : "down ") + HM.formatPct(Math.abs(c)),
      dates: window.XBColumns.dates, hold: (draw) => { s.held++; draw(); }, storage: () => localStorage, data: () => ({ model, feed, stores: F.stores }), channels: () => s.channels,
      month: () => "2026-11", compare: () => s.compare, notes: () => ["A note of the page."], more: () => ({ button: '<button type="button">More columns</button>', cls: " more-on" }) });
    const show = (...ids) => { view.innerHTML = ids.map((id) => '<section>' + S.html(id) + "</section>").join(""); }, box = (e) => { const r = e.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height }; };
    const $ = (q) => { const e = view.querySelector(q); if (!e) throw new Error("not there: " + q); return e; }, all = (q) => [...view.querySelectorAll(q)], text = (e) => e.innerText.replace(/\\s+/g, " ").trim(), press = async (q) => { $(q).click(); await tick(); };
    // The table as the Excel button reads it: only cells that have a box.
    const table = (id) => all('[data-tkey="sales-' + id + '"] tr').map((r) => [...r.cells].filter((c) => c.getClientRects().length).map((c) => c.textContent.replace(/\\s+/g, " ").trim()));
    const tiles = () => Object.fromEntries(all("[data-sc-tile]").map((t) => [t.getAttribute("data-sc-tile"), [...t.children].map((c) => c.textContent.replace(/\\s+/g, " ").trim())])), tips = (id) => Object.fromEntries(all('[data-xbc="' + id + '"] [data-xbc-key]').map((m) => [m.getAttribute("data-xbc-key").split("|")[1], [...m.querySelectorAll(".xbc-said > *")].map((e) => e.textContent)]));
    const bars = (id) => Object.fromEntries(all('[data-xbc="' + id + '"] [data-xbc-key]').map((m) => [m.getAttribute("data-xbc-key").split("|")[1], [...m.querySelectorAll(".xbc-bar")].map((b) => [b.style.getPropertyValue("--c").trim(), b.className.includes("part"), Math.round(box(b).height * 10) / 10])]));
    const pick = async (end, ym) => { const l = $('[data-sc-list="' + end + '"]'); l.value = ym; if (l.value !== ym) throw new Error("the list of the " + end + " month does not offer " + ym); l.dispatchEvent(new Event("change", { bubbles: true })); await tick(); };
    const lines = () => all(".sc-said").map(text), say = () => text($("[data-sc-words]")) + ", " + text($("[data-sc-count]")), notes = () => all("details .note").map((e) => e.textContent);
    S.mount(view);
    const truth = (ym, keys) => { const p = HM.monthPeriod(model, ym); return HM.totals(model, p.from, p.to, keys || HM.groupOptions(model)).sales; };
    out.truth = Object.fromEntries(model.months.map((ym) => [ym, { all: money(truth(ym)), groups: Object.fromEntries(HM.groupOptions(model).map((g) => [g, money(truth(ym, [g]))])), feed: Object.fromEntries(["Shopee", "Lazada"].map((p) => [p, money((feed.months.find((m) => m.month === ym) || { platforms: { [p]: { sales: 0 } } }).platforms[p].sales)])),
      tiles: Object.fromEntries(HM.homeTiles(model, feed, { month: ym, channels: [] }).tiles.map((t) => [t.key, t.cents])), after: HM.formatPct(HM.homeTiles(model, feed, { month: ym, channels: [] }).tiles[3].pctOfSales) }]));

__STEPS__
  } catch (e) { out.error = String(e.stack || e); }
  out.errors = errors; window.__xbt_done = true;
})();
</script>"""


STEPS = r"""    show("trend"); out.first = { lines: lines(), under: all(".sc-said").map((e) => text(e.previousElementSibling)), say: say(), table: table("trend"), tiles: tiles(), tips: tips("sales-trend"), bars: bars("sales-trend"), margin: { tips: tips("sales-margin"), bars: bars("sales-margin") }, axes: all(".xbc-grid").map((g) => [...g.children].map(text)), notes: notes(), how: $("details").textContent, own: $("table").hasAttribute("data-own-period"), wide: document.documentElement.scrollWidth - innerWidth,
      caption: $("table").getAttribute("data-ttitle"), file: $("table").getAttribute("data-xline").split("\n"), pressed: all("[data-sc-last]").map((b) => b.getAttribute("aria-pressed")), status: all('[data-tkey="sales-trend"] .pill').map((e) => e.textContent), scroll: $('[data-tkey="sales-trend"]').parentElement.className, keys: all(".xbc-legend span").map(text) };
    out.sizes = { handles: all("[data-sc-end]").map((h) => box(h).height), buttons: all(".sc-chip, [data-sc-last], [data-xbc-view]").map((b) => box(b).height) };
    // The table and the chart hold the same, and both follow a channel that is pressed.
    out.more = [all(".tbar button").map(text)]; await press('[data-xbc-view="sales-trend|table"]'); out.more.push(all(".tbar button").map(text)); out.asTable = { table: table("trend"), charts: all(".sc-charts").length, seen: getComputedStyle($(".scroll td")).visibility }; await press('[data-xbc-view="sales-trend|chart"]');
    for (const c of ["mg", "esales"]) { await press('[data-sc-only="trend|' + c + '"]'); out["only " + c] = { table: table("trend"), tiles: tiles(), bars: bars("sales-trend"), pressed: all("[data-sc-only]").filter((b) => b.getAttribute("aria-pressed") === "true").map(text) }; }
    await press('[data-sc-only="trend|esales"]'); out.back = { table: table("trend"), held: s.held };
    // A month opens with its channels; the same press closes it.
    await press('[data-xbc-key="sales-trend|2026-10"]'); out.month = [text($("[data-sc-month] h4")), all("[data-sc-month] .xbc-val").map(text), $('[data-xbc-key="sales-trend|2026-10"]').getAttribute("aria-expanded")];
    await press('[data-xbc-key="sales-trend|2026-10"]'); out.closed = all("[data-sc-month]").length;
    // One period for every chart, and the channel filter of the page.
    await pick("from", "2026-11"); out.one = { lines: lines(), say: say(), bars: bars("sales-trend"), kept: JSON.parse(localStorage.getItem("xb-hub-sales-period-v1")) }; show("stores"); out.other = say(); await press('[data-sc-last="6"]');
    s.compare = false; out.alone = ["trend", "stores"].map((id) => { show(id); return tiles().month.length; }); show("trend"); out.noCompare = table("trend")[0]; s.compare = true;
    s.channels = ["mg", "jbm"]; show("trend"); out.shops = { name: text($(".sc-head span")), table: table("trend"), chips: all(".sc-chip").map(text) }; s.channels = ["shopify"]; show("trend"); out.shopify = all(".sc-chip").length;
    // Home: the same chart, with the channels in its table.
    s.channels = ["mg"]; show("home"); out.home = { table: table("home"), controls: all(".sc-period, .sc-chip, [data-sc-tile]").length, last: all("[data-sc-last]").map(text), title: text($("h2")), now: text($(".sc-now")), says: all("p.note").filter((e) => !e.closest("details")).map(text), lines: lines(), tips: tips("sales-home"), bars: bars("sales-home") };
    await press('[data-xbc-key="sales-home|2026-10"]'); out.home.month = all("[data-sc-month] .xbc-val").map(text); await press('[data-xbc-key="sales-home|2026-10"]'); s.channels = [];
    show("stores"); out.stores = { table: table("stores"), tiles: tiles(), pressed: all('.sc-chip[aria-pressed="true"]').map(text) }; await press('[data-sc-only="stores|shopify"]'); out.storesTwo = table("stores"); await press('[data-sc-only="stores|marketplace"]'); out.storesOwn = { table: table("stores"), tips: tips("sales-stores"), sub: all('[data-tkey="sales-stores"] [data-xsub="Whose figure"]').map((e) => e.textContent) }; await press('[data-sc-only="stores|mg_pos"]');
    F.stores.months.shift(); S.refresh(); out.noStore = { table: table("stores"), tips: tips("sales-stores")["2026-10"], bars: bars("sales-stores")["2026-10"], keys: all(".xbc-legend span").map(text), tiles: tiles() }; await press('[data-xbc-key="sales-stores|2026-10"]'); out.noMonth = text($("[data-sc-month]")); await pick("to", "2026-10"); out.nothing = lines(); await press('[data-sc-last="6"]');
    feed.months[0].platforms.Shopee.sales += 1; show("home"); out.apart = table("home")[0];"""
# The second book: four years, a first month that starts late, large amounts, a loss and a month that runs.
SECOND = r"""    const tight = () => all(".calm-kpi .v, .xbc-val, .xbc-cap").filter((e) => e.getClientRects().length).map((e) => { const q = document.createRange(); q.selectNodeContents(e); const t = q.getBoundingClientRect(), k = e.closest(".calm-kpi"), o = k ? box(k) : { left: 0, right: innerWidth }; return [e.textContent, Math.round(t.left - o.left), Math.round(o.right - t.right)]; });
    show("trend"); out.usual = { say: say(), pressed: all("[data-sc-last]").map((b) => b.getAttribute("aria-pressed")) };
    // Every month there is.
    await press('[data-sc-last="all"]'); out.all = { say: say(), tiles: tiles(), tight: tight(), wide: document.documentElement.scrollWidth - innerWidth, rows: table("trend").length,
      years: all(".xbc-under").filter((e) => e.textContent && getComputedStyle(e).visibility === "visible").map((e) => [e.closest("[data-xbc-key]").getAttribute("data-xbc-key").split("|")[1], e.textContent]), names: all(".xbc-short").filter((e) => getComputedStyle(e).visibility === "visible").map((e) => e.closest("[data-xbc-key]").getAttribute("data-xbc-key").split("|")[1]) };
    // The period: buttons, lists and handles are one thing, and it stays.
    await pick("to", "2026-04"); await pick("from", "2026-02"); out.lists = { lines: lines(), say: say(), tiles: tiles(), values: all("[data-sc-end]").map((h) => +h.value), kept: JSON.parse(localStorage.getItem("xb-hub-sales-period-v1")), pressed: all('[data-sc-last][aria-pressed="true"]').length, from: [...$('[data-sc-list="from"]').options].map((o) => o.value) };
    const slide = async (end, v, done) => { const h = $('[data-sc-end="' + end + '"]'); h.value = v; h.dispatchEvent(new Event("input", { bubbles: true })); const now = [say(), +h.value, h.getAttribute("aria-valuetext"), table("trend").length]; if (done) { h.dispatchEvent(new Event("change", { bubbles: true })); await tick(); } return now; };
    out.slide = [await slide("to", 46), await slide("from", 99, true), say(), table("trend").length]; const grab = () => { const l = box($(".sc-line")); return all("[data-sc-end]").map((e, i) => { const x = document.elementFromPoint(l.left + 22 + (l.width - 44) * e.value / e.max + (i ? 4 : -4), l.top + 22); return x && x.getAttribute("data-sc-end"); }); }; $(".sc-line").scrollIntoView({ block: "center" });
    out.grab = [grab()]; await pick("from", "2026-11"); $(".sc-line").scrollIntoView({ block: "center" }); out.grab.push(grab());
    // The handles in the middle of the line: one is pushed over the other and stops there; the line between them moves with it.
    await pick("from", "2024-01"); await pick("to", "2025-01"); const move = (end, v) => { const h = $('[data-sc-end="' + end + '"]'); h.value = v; h.dispatchEvent(new Event("input", { bubbles: true })); const l = $(".sc-line").style, on = box($(".sc-ticks .on")), all_ = box($(".sc-ticks")); return [+h.value, say(), Math.round((on.left - all_.left) / all_.width * 46), Math.round((on.right - all_.left) / all_.width * 46)]; };
    out.push = [move("to", 30), move("from", 40), move("from", 5), move("to", 2)]; S.refresh();
    // What a month is compared with.
    const month = (id) => view.querySelector('[data-sales="' + id + '"] [data-sc-tile="month"]').lastElementChild.textContent.replace(/\s+/g, " ").trim();
    show("stores"); await pick("from", "2023-02"); await pick("to", "2023-02"); out.against = [month("stores")]; await pick("to", "2023-03"); await pick("from", "2023-03"); out.against.push(month("stores"));
    show("trend"); await pick("to", "2026-11"); await pick("from", "2026-11"); await press('[data-sc-only="trend|jbm"]'); out.noSales = { table: table("trend"), tips: tips("sales-margin")["2026-11"], bars: bars("sales-margin")["2026-11"], keys: all(".xbc-legend span").map(text) };"""
HUGE = 1667189611                                         # cents: S$16,671,896.11


def second_book():
    first = date(2023, 2, 12)
    days = dict(MAIN["item_days"], data_from=str(first), data_to="2026-12-10", as_of_local="2026-12-10T19:00:00", unallocated=[])
    sale = lambda day, channel, cents: [(day - first).days, channel, 0, 1, cents, 0, cents, 100, 0, 0, 0, 0, 0 if channel == 4 else None]  # noqa: E731
    months = [date(y, m, 15) for y in range(2023, 2027) for m in range(1, 13) if date(y, m, 15) > first and (y, m) != (2026, 12)]
    days["rows"] = [sale(d, 2, HUGE if d == date(2025, 6, 15) else 100000 + 100 * i) for i, d in enumerate(months)] + [sale(date(2026, 12, 3), 2, 435), sale(date(2026, 12, 3), 4, -HUGE)]
    feed = {"schema": "xb.ac2.sales_margin_feed", "version": 1, "as_of_local": "x", "data_from": str(first), "platforms": ["Shopee", "Lazada"], "months": []}
    stores = {"views": STORES["views"], "months": [{"month": str(d)[:7], "views": {n: {"sales": 10 + i, "units": 1} for n in ("mg_pos", "shopify", "marketplace")}} for i, d in enumerate(months + [date(2026, 12, 3)])]}
    return {"days": days, "feed": feed, "stores": stores}


def pages(steps, data, sizes):
    read = lambda *p: "\n".join(x.read_text(encoding="utf-8") for x in p)  # noqa: E731
    page = PAGE.replace("__CSS__", read(SHARED / "xb_look.css", SHARED / "xb_charts.css", HUB / "hub_sales_charts.css")).replace("__JS__", read(HUB / "hub_metrics.js", SHARED / "xb_columns.js", SHARED / "xb_charts.js", MODULE)).replace("__STEPS__", steps).replace("__DATA__", json.dumps(data).replace("</", "<\\/"))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        got = {name: run_chrome(page, tmp, [(name, width, 800)], name)[0]["result"] for name, width in sizes}
    for where, r in got.items():
        if r.get("error") or r.get("errors"):
            raise AssertionError(where + ": " + str(r.get("error") or r["errors"]))
    return got


class OnAPage(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.r = pages(STEPS, {"days": MAIN["item_days"], "feed": MAIN["feed"], "stores": STORES}, (("computer", 1280), ("phone", 375)))
        cls.c = cls.r["computer"]

    @staticmethod
    def cents(text):
        return round(float(re.sub(r"[S$,]", "", text)) * 100)

    def test_the_period_never_begins_before_the_first_month_of_the_hub(self):
        for r in self.r.values():
            self.assertEqual((r["first"]["say"], r["first"]["pressed"]), ("Oct 26 - Nov 26, 2 months", ["false", "true", "false", "false"]))
            self.assertEqual([x[0] for x in r["first"]["table"]], ["Month", "1 to 10 Nov 2026", "Oct 2026", "All channels, 2 of 2 months"])
            self.assertEqual([x[0] for x in r["home"]["table"]], ["Month", "1 to 10 Nov 2026", "Oct 2026", "All channels, 2 of 2 months"])

    def test_no_word_of_the_old_book_is_left(self):
        """#292 row 265: its figures have no shop and no margin, so they are in no chart that has them."""
        self.assertEqual(re.findall(r"(?i)old book|AC1|old\b|before Oct", json.dumps(self.r)), [])

    def test_every_figure_is_the_one_of_the_pages_own_tables_and_the_parts_add_up(self):
        t = self.c["home"]["table"]
        self.assertEqual(t[0], ["Month", "MG store", "JBM store", "Shopify", "Shopee", "Lazada", "Wholesale and other", "Net sales"])
        for row, ym in ((t[1], "2026-11"), (t[2], "2026-10")):
            truth = self.c["truth"][ym]
            self.assertEqual(row[1:6], [truth["groups"]["mg"], truth["groups"]["jbm"], truth["groups"]["shopify"], truth["feed"]["Shopee"], truth["feed"]["Lazada"]], ym)
            self.assertEqual(row[7], truth["all"], ym)
            self.assertEqual(sum(self.cents(x) for x in row[1:7]), self.cents(row[7]), ym)
        for j in range(1, 8):
            self.assertEqual(self.cents(t[3][j]), self.cents(t[1][j]) + self.cents(t[2][j]))

    def test_a_missing_month_says_no_figure_and_never_zero(self):
        got = self.c["noStore"]
        self.assertEqual((got["table"][2], got["bars"]), (["Oct 2026", "No figure"], []))
        self.assertEqual(got["tips"], ["No figure", "MG store (till), Oct 2026", "The store table does not have this month.", "This is not zero."])
        self.assertEqual(self.c["noMonth"], "Oct 2026 No figure. The store table does not have this month. This is not zero.")
        self.assertEqual((got["tiles"]["period"][2], got["keys"][-1]), ("1 of 2 months have a figure", "No figure"))
        self.assertEqual(self.c["nothing"], ["No month of this period has a figure."])

    def test_a_running_month_is_striped_and_says_its_last_day(self):
        f = self.c["first"]
        self.assertTrue(f["bars"]["2026-11"] and all(p for _, p, _ in f["bars"]["2026-11"]))
        self.assertFalse(any(p for _, p, _ in f["bars"]["2026-10"]))
        self.assertEqual(f["tips"]["2026-11"][1], "All channels, 1 to 10 Nov 2026, still running")
        self.assertIn("Nov 2026 still runs: it counts 1 to 10 Nov 2026.", f["notes"])
        self.assertEqual(f["keys"], ["1 to 10 Nov 2026, still running"])
        self.assertIn("against", f["tiles"]["month"][2])
        self.assertIn("1 to 10 Oct 2026", f["tiles"]["month"][2], "against the same days, as on Home")

    def test_chart_table_and_file_hold_the_same(self):
        for where, r in self.r.items():
            self.assertEqual(r["asTable"], {"table": r["first"]["table"], "charts": 0, "seen": "visible"}, where)
        f, h = self.c["first"], self.c["home"]
        for ym, row in (("2026-11", h["table"][1]), ("2026-10", h["table"][2])):
            self.assertEqual(h["tips"][ym][0], row[7])
            self.assertEqual(h["tips"][ym][2:], [n + " " + v for n, v in zip(h["table"][0][1:7], row[1:7])])
        self.assertEqual(f["caption"], "Net sales and margin by month, Oct 26 - Nov 26")
        self.assertEqual(f["file"][0], "All channels, S$ without GST.")
        self.assertEqual(f["file"][1:], f["notes"][:len(f["file"]) - 1], "what the file says stands first under How")
        self.assertGreater(len(f["file"]), 2)

    def test_a_line_under_each_heading_says_what_the_chart_shows(self):
        oct_, nov = (self.c["truth"][m] for m in ("2026-10", "2026-11"))
        self.assertEqual(self.c["first"]["under"], ["Net sales", "Margin after fees, % of net sales"])
        self.assertEqual(self.c["first"]["lines"], ["Oct 2026, the only whole month, has " + oct_[k] + ". 1 to 10 Nov 2026, still running, has " + nov[k] + "." for k in ("all", "after")])
        self.assertEqual(self.c["one"]["lines"], ["1 to 10 Nov 2026, still running, has " + nov[k] + "." for k in ("all", "after")])

    def test_the_heights_of_the_bars_are_the_figures(self):
        b = {m: sum(h for _, _, h in v) for m, v in self.c["home"]["bars"].items()}
        self.assertAlmostEqual(b["2026-11"] / b["2026-10"], self.cents(self.c["truth"]["2026-11"]["all"]) / self.cents(self.c["truth"]["2026-10"]["all"]), delta=0.02)

    def test_one_channel_alone_in_the_chart_the_table_and_the_tiles(self):
        for part, name in (("mg", "MG store"), ("esales", "Shopee + Lazada")):
            o = self.c["only " + part]
            self.assertEqual(o["pressed"], [name])
            self.assertEqual([o["table"][1][1], o["table"][2][1]], [self.c["truth"][m]["groups"][part] for m in ("2026-11", "2026-10")])
            self.assertEqual(o["tiles"]["period"][0], "Oct 26 - Nov 26, " + name)
        self.assertEqual([c for c, _, _ in self.c["only esales"]["bars"]["2026-10"]], ["var(--xbc-shopee)", "var(--xbc-lazada)"])
        self.assertEqual(self.c["back"]["table"], self.c["first"]["table"])

    def test_a_pressed_month_shows_its_channels(self):
        title, values, state = self.c["month"]
        self.assertEqual((title, state), ("Oct 2026", "true"))
        self.assertEqual(values, self.c["home"]["table"][2][1:7])
        self.assertEqual(self.c["closed"], 0)

    def test_one_period_for_every_chart(self):
        for r in self.r.values():
            self.assertEqual((r["one"]["say"], r["other"], r["one"]["kept"]), ("Nov 26, 1 month", "Nov 26, 1 month", {"from": "2026-11", "to": "2026-11"}))
        self.assertGreater(sum(h for _, _, h in self.c["one"]["bars"]["2026-11"]), 60, "one month alone still has its bar")

    def test_net_sales_and_margin_have_a_scale_each_and_the_figures_of_the_home_tiles(self):
        t = self.c["first"]
        self.assertEqual(t["table"][0], ["Month", "Net sales", "Month before", "Change", "Margin before fees", "Platform fees", "Margin after fees", "After fees %", "Status"])
        for row, ym in ((t["table"][1], "2026-11"), (t["table"][2], "2026-10")):
            truth = self.c["truth"][ym]
            self.assertEqual([self.cents(row[i]) for i in (1, 4, 5, 6)], [truth["tiles"][k] for k in ("net_sales", "margin_before_fees", "fees", "margin_after_fees")])
            self.assertEqual((row[7], t["margin"]["tips"][ym][0]), (truth["after"], truth["after"]))
        self.assertEqual(len(t["axes"]), 2)
        self.assertTrue(all(x.endswith("%") for x in t["axes"][1]) and all("S$" in x for x in t["axes"][0]))
        self.assertEqual(self.cents(t["table"][3][1]), self.cents(t["table"][1][1]) + self.cents(t["table"][2][1]))
        self.assertTrue(t["status"] and all("provisional" in x for x in t["status"]))
        self.assertEqual(t["scroll"], "scroll cx more-on xbc-away")
        self.assertEqual(self.c["more"], [["Chart", "Table"], ["More columns", "Chart", "Table"]], "the button for more columns stands only over the table")

    def test_the_channel_filter_of_the_page_counts(self):
        self.assertEqual((self.c["shops"]["name"], self.c["shops"]["chips"]), ("MG store, JBM store \u00b7 S$ without GST", ["All together", "MG store", "JBM store"]))
        self.assertNotIn("Status", self.c["shops"]["table"][0], "a status is of Shopee and Lazada only")
        self.assertEqual(self.c["shopify"], 0)

    def test_no_comparison_on_the_pages_with_that_filter(self):
        self.assertEqual(self.c["alone"], [2, 2])
        self.assertEqual(self.c["noCompare"], [h for h in self.c["first"]["table"][0] if h not in ("Month before", "Change")])

    def test_one_store_at_a_time_without_a_new_total(self):
        self.assertEqual(self.c["stores"]["pressed"], ["MG store (till)"])
        self.assertEqual([r[:2] for r in self.c["stores"]["table"][:3]], [["Month", "Sales"], ["1 to 10 Nov 2026", "S$1.00"], ["Oct 2026", "S$10.50"]])
        self.assertEqual([r[1] for r in self.c["storesTwo"][1:3]], ["S$2.00", "S$200.00"])
        self.assertEqual(self.c["stores"]["tiles"]["month"][2].split(" against ")[1], "S$100.00, 1 to 10 Oct 2026")

    def test_a_store_figure_that_is_autocounts_says_so_in_the_chart_and_in_the_table(self):
        got, said = self.c["storesOwn"], "1 of 9 orders from AutoCount"
        self.assertEqual([r[1] for r in got["table"][1:3]], ["S$3.00", "S$30.00" + said])
        self.assertEqual(got["sub"], [said], "a column of its own in the Excel file")
        self.assertIn(said, got["tips"]["2026-10"])
        self.assertNotIn(said, got["tips"]["2026-11"])

    def test_shopee_and_lazada_are_one_part_when_their_two_do_not_add_up(self):
        self.assertEqual(self.c["apart"], ["Month", "MG store", "JBM store", "Shopify", "Shopee + Lazada", "Wholesale and other", "Net sales"])

    def test_it_fits_a_phone_and_a_finger(self):
        for where, r in self.r.items():
            self.assertEqual((r["first"]["wide"], r["sizes"]["handles"]), (0, [44, 44]), where)
        self.assertGreaterEqual(min(self.r["phone"]["sizes"]["buttons"]), 44)

    def test_what_the_page_says_reaches_the_note_and_the_file(self):
        self.assertIn("A note of the page.", self.c["first"]["how"], "the page's own notes stand under How")
        self.assertTrue(self.c["first"]["own"], "the Excel file is named after the chart's period, not after the page's month")

    def test_home_has_the_chart_the_last_months_and_one_line_and_leaves_the_rest_to_sales(self):
        h = self.c["home"]
        self.assertEqual((h["title"], h["now"], h["last"], h["controls"]), ("Net sales by month", "Oct 26 - Nov 26", ["3M", "6M", "12M", "All"], 0))
        self.assertEqual((h["tips"], h["lines"], h["month"]), (self.c["first"]["tips"], self.c["first"]["lines"][:1], self.c["month"][1]), "the same chart as on Sales & margin, for all channels when another page has one picked")
        self.assertEqual(len(h["says"]), 1)
        self.assertRegex(h["says"][0], r"^Oct 26 - Nov 26, All channels: S\$[\d,.]+\. 2 of 2 months have a figure\.$")


class AnotherBook(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.r = pages(SECOND, second_book(), (("computer", 1280), ("laptop", 1024), ("tablet", 768), ("phone", 375), ("small phone", 320)))
        cls.c = cls.r["computer"]

    def test_the_usual_period_is_the_last_six_months(self):
        self.assertEqual(self.c["usual"], {"say": "Jul 26 - Dec 26, 6 months", "pressed": ["false", "true", "false", "false"]})
        self.assertEqual((self.c["all"]["say"], self.c["all"]["rows"]), ("Feb 23 - Dec 26, 47 months", 49))

    def test_a_tile_holds_an_amount_of_any_length(self):
        for where, r in self.r.items():
            self.assertEqual(r["all"]["wide"], 0, where)
            self.assertEqual(r["all"]["tiles"]["month"][1], "-S$16,671,891.76", where)
            for text, left, right in r["all"]["tight"]:
                self.assertTrue(left >= 8 and right >= 8 if "." in text else right >= 0, where + ": " + text + " has " + str((left, right)) + " px beside it")

    def test_every_year_stands_under_a_month_of_that_year(self):
        for where, r in self.r.items():
            self.assertEqual({y for _, y in r["all"]["years"]}, {"2023", "2024", "2025", "2026"}, where)
            for month, year in r["all"]["years"]:
                self.assertEqual(month[:4], year, where)
                self.assertIn(month, r["all"]["names"], where)

    def test_an_own_period(self):
        own = self.c["lists"]
        self.assertEqual((own["say"], own["values"], own["kept"], own["pressed"]), ("Feb 26 - Apr 26, 3 months", [36, 38], {"from": "2026-02", "to": "2026-04"}, 0))
        self.assertEqual(own["lines"][0], "The highest whole month is Apr 2026 with S$1,038.00, the lowest Feb 2026 with S$1,036.00.")
        self.assertEqual(own["tiles"]["period"], ["Feb 26 - Apr 26, All channels", "S$3,111.00", "3 of 3 months have a figure"])
        self.assertEqual((own["from"][0], own["from"][-1]), ("2026-04", "2023-02"), "the first month is never after the last")

    def test_the_handles_say_the_month_while_they_move_and_never_pass_each_other(self):
        moving, last, say, rows = self.c["slide"]
        self.assertEqual(moving, ["Feb 26 - Dec 26, 11 months", 46, "Dec 2026", 5], "the charts wait until it is let go")
        self.assertEqual(last[:3], ["Dec 26, 1 month", 46, "Dec 2026"])
        self.assertEqual((say, rows), ("Dec 26, 1 month", 3))

    def test_handles_close_together_each_take_their_own_press(self):
        for where, r in self.r.items():
            self.assertEqual(r["grab"], [["from", "to"]] * 2, where + ": both on one month, and one month apart")

    def test_a_handle_stops_at_the_other_one_and_the_line_between_them_moves(self):
        for where, r in self.r.items():
            self.assertEqual(r["push"], [[30, "Jan 24 - Aug 25, 20 months", 11, 30], [30, "Aug 25, 1 month", 30, 30], [5, "Jul 23 - Aug 25, 26 months", 5, 30], [5, "Jul 23, 1 month", 5, 5]], where)

    def test_a_whole_month_is_not_compared_with_one_that_starts_late(self):
        self.assertEqual(self.c["against"], ["No month before it to compare with", "The month before starts late, so not compared"])

    def test_a_month_without_net_sales_has_no_margin(self):
        n = self.c["noSales"]
        self.assertEqual((n["table"][1][1], n["table"][1][7]), ("S$0.00", "n/a"))
        self.assertEqual((n["tips"], n["bars"]), (["No figure", "JBM store, Nov 2026", "There are no net sales to measure it by.", "This is not zero."], []))
        self.assertEqual(n["keys"], ["No figure"], "the dashed box of the margin is in the legend, though the month has its net sales")


class File(unittest.TestCase):
    def test_no_colours_of_its_own_and_nothing_from_outside(self):
        css = re.sub(r"/\*.*?\*/", "", (HUB / "hub_sales_charts.css").read_text(encoding="utf-8"), flags=re.S)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|oklch)\(", css), [])
        self.assertEqual(re.findall(r"https?:|fetch\(|XMLHttpRequest|@import|url\(", css + MODULE.read_text(encoding="utf-8")), [])


if __name__ == "__main__":
    unittest.main()
