"""Offline tests for past sales as charts on the XB Performance Hub (dashboards/hub/hub_sales_charts.js, #292 rows 231 and 214): the period
with Node, and the charts, their tables and their buttons on a page with headless Chrome. The figures go through the real hub_metrics.js.
Made-up figures only; no network. A missing Node or Chrome fails the tests."""

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_xb_dash_top import run_chrome

ROOT = Path(__file__).resolve().parents[1]
HUB, SHARED = ROOT / "dashboards" / "hub", ROOT / "dashboards" / "shared"
MODULE = HUB / "hub_sales_charts.js"
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture").read_text(encoding="utf-8"))
MAIN = FIXTURE["main"]                                    # every channel, 1 Oct to 10 Nov 2026
OLD_SALES = {"2025-12": 700, "2026-01": 100, "2026-02": 200, "2026-04": 400.5, "2026-05": 500, "2026-06": 600, "2026-07": 300}   # no March; the first and the last month only in part


def old_book():
    months = sorted(OLD_SALES)
    sales = [OLD_SALES[m] for m in months]
    years = [{"year": y, "months": sum(m[:4] == y for m in months), "sold": sum(m[:4] == y for m in months), "subtotal": sum(OLD_SALES[m] for m in months if m[:4] == y), "cost": sum(OLD_SALES[m] for m in months if m[:4] == y) / 2} for y in ("2025", "2026")]
    return {"schema": "xb.ac1.sales_monthly_money", "schema_version": 1, "label": "made-up", "fields": ["item", "month", "sold", "subtotal", "cost"], "months": months, "gaps": ["2026-03"], "partial_months": ["2025-12", "2026-07"],
            "first_month": months[0], "last_month": months[-1], "ac2_from_month": "2026-08", "items": ["ZZ1"], "groups": ["TEES"], "types": ["ZZ"], "item_group": [0], "item_type": [0],
            "columns": {"item": [0] * len(months), "month": list(range(len(months))), "sold": [1] * len(months), "subtotal": sales, "cost": [s / 2 for s in sales]},
            "month_subtotal": sales, "month_cost": [s / 2 for s in sales], "month_units": [1] * len(months), "year_totals": years}


STORES = {"views": [{"name": "mg_pos", "label": "MG store (till)"}, {"name": "shopify", "label": "Shopify"}, {"name": "marketplace", "label": "Marketplace"}],
          "months": [{"month": m, "views": {n: {"sales": v, "units": 1} for n, v in row.items()}} for m, row in (("2026-10", {"mg_pos": 10.5, "shopify": 200, "marketplace": 30}), ("2026-11", {"mg_pos": 1, "shopify": 2, "marketplace": 3}))]}
STORES["months"][0]["views"]["marketplace"]["own"] = "1 of 9 orders from AutoCount"


def period(code):
    p = subprocess.run(["node", "-e", "const S = require(process.argv[1]); const store = (v) => { const m = { v }; return { getItem: () => m.v, setItem: (k, x) => { m.v = x; }, m }; }; process.stdout.write(JSON.stringify((() => {" + code + "})()));", str(MODULE)],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


SPAN = "const span = (first, last, sure) => () => ({ first, last, sure: sure !== false }); const at = (p) => { const g = p.get(); return [g.from, g.to, g.last]; };"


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

    def test_while_the_old_book_is_on_its_way_a_period_that_reaches_into_it_is_not_given_up(self):
        got = period(SPAN + "let sure = false; const s = store('{\"from\":\"2025-01\",\"to\":\"2026-10\"}'), p = S.period(() => ({ first: sure ? '2023-02' : '2026-08', last: '2027-02', sure }), () => s); const a = at(p); sure = true; return [a, at(p)];")
        self.assertEqual(got, [["2025-01", "2026-10", ""]] * 2)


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
    const model = HM.parseItemDays(F.days), feed = HM.parseMarginFeed(F.feed), old = HM.parseAc1Money(F.old), s = { channels: [], platform: "all", compare: true, old, oldState: "in", held: 0 };
    const esc = (t) => String(t).replace(/[&<>"]/g, (c) => "&#" + c.charCodeAt(0) + ";"), money = (c) => (c < 0 ? "-" : "") + "S$" + HM.formatCents(Math.abs(c));
    const S = window.XBHubSalesCharts.make({ HM, XC: window.XBCharts, esc, money, how: (n) => '<details><summary>How</summary>' + n.map((t) => '<p class="note">' + esc(t) + "</p>").join("") + "</details>", arrow: (c) => c === null ? "no %" : (c > 0 ? "up " : "down ") + HM.formatPct(Math.abs(c)),
      dates: window.XBColumns.dates, hold: (draw) => { s.held++; draw(); }, storage: () => localStorage, data: () => ({ model, feed, market: F.feed, stores: F.stores, old: s.old, oldState: s.oldState, oldNote: "Reference: MADE-UP." }), channels: () => s.channels, platform: () => s.platform,
      month: () => "2026-11", compare: () => s.compare, notes: () => ["A note of the page."], more: () => ({ button: '<button type="button">More columns</button>', cls: " more-on" }) });
    const show = (...ids) => { view.innerHTML = ids.map((id) => '<section>' + S.html(id) + "</section>").join(""); }, box = (e) => { const r = e.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height }; };
    const $ = (q) => { const e = view.querySelector(q); if (!e) throw new Error("not there: " + q); return e; }, all = (q) => [...view.querySelectorAll(q)], text = (e) => e.innerText.replace(/\\s+/g, " ").trim(), press = async (q) => { $(q).click(); await tick(); };
    // The table as the Excel button reads it: only cells that have a box.
    const table = (id) => all('[data-tkey="sales-' + id + '"] tr').map((r) => [...r.cells].filter((c) => c.getClientRects().length).map((c) => c.textContent.replace(/\\s+/g, " ").trim()));
    const tiles = () => Object.fromEntries(all("[data-sc-tile]").map((t) => [t.getAttribute("data-sc-tile"), [...t.children].map((c) => c.textContent.replace(/\\s+/g, " ").trim())])), tips = (id) => Object.fromEntries(all('[data-xbc="' + id + '"] [data-xbc-key]').map((m) => [m.getAttribute("data-xbc-key").split("|")[1], [...m.querySelectorAll(".xbc-said > *")].map((e) => e.textContent)]));
    const bars = (id) => Object.fromEntries(all('[data-xbc="' + id + '"] [data-xbc-key]').map((m) => [m.getAttribute("data-xbc-key").split("|")[1], [...m.querySelectorAll(".xbc-bar")].map((b) => [b.style.getPropertyValue("--c").trim(), b.className.includes("part"), Math.round(box(b).height * 10) / 10])]));
    const pick = async (end, ym) => { const l = $('[data-sc-list="' + end + '"]'); l.value = ym; if (l.value !== ym) throw new Error("the list of the " + end + " month does not offer " + ym); l.dispatchEvent(new Event("change", { bubbles: true })); await tick(); };
    const lines = () => all(".sc-said").map(text), say = () => text($("[data-sc-words]")) + ", " + text($("[data-sc-count]")), notes = () => all("details .note").map((e) => e.textContent), kept = () => all("p[data-keep]").filter((e) => !e.closest("details")).map((e) => e.textContent);
    S.mount(view);
    const truth = (ym, keys) => { const p = HM.monthPeriod(model, ym); return HM.totals(model, p.from, p.to, keys || HM.groupOptions(model)).sales; };
    out.truth = Object.fromEntries(model.months.map((ym) => [ym, { all: money(truth(ym)), groups: Object.fromEntries(HM.groupOptions(model).map((g) => [g, money(truth(ym, [g]))])), feed: Object.fromEntries(["Shopee", "Lazada"].map((p) => [p, money((feed.months.find((m) => m.month === ym) || { platforms: { [p]: { sales: 0 } } }).platforms[p].sales)])),
      tiles: Object.fromEntries(HM.homeTiles(model, feed, { month: ym, channels: [] }).tiles.map((t) => [t.key, t.cents])), after: HM.formatPct(HM.homeTiles(model, feed, { month: ym, channels: [] }).tiles[3].pctOfSales) }]));

__STEPS__
  } catch (e) { out.error = String(e.stack || e); }
  out.errors = errors; window.__xbt_done = true;
})();
</script>"""


STEPS = r"""    show("summary"); out.first = { lines: lines(), say: say(), table: table("summary"), tiles: tiles(), tips: tips("sales-summary"), bars: bars("sales-summary"), notes: notes(), kept: kept(), how: text($("details")) + " " + $("details").textContent, own: $("table").hasAttribute("data-own-period"), wide: document.documentElement.scrollWidth - innerWidth, cut: all(".xbc-cut").length,
      line: view.querySelector('[data-xbc-key="sales-summary|2026-08"]').querySelectorAll(".xbc-cut").length, caption: $("table").getAttribute("data-ttitle"), file: $("table").getAttribute("data-xline").split("\n"), pressed: all("[data-sc-last]").map((b) => b.getAttribute("aria-pressed")) };
    out.sizes = { handles: all("[data-sc-end]").map((h) => box(h).height), buttons: all(".sc-chip, [data-sc-last], [data-xbc-view]").map((b) => box(b).height), thumbs: (() => { const l = box($(".sc-line")), h = all("[data-sc-end]"); return h.map((e) => { const x = document.elementFromPoint(l.left + 22 + (l.width - 44) * e.value / e.max, l.top + 22); return x && x.getAttribute("data-sc-end"); }); })() };
    // The table and the chart hold the same, and both follow a channel that is pressed.
    await press('[data-xbc-view="sales-summary|table"]'); out.asTable = { table: table("summary"), charts: all(".sc-charts").length, seen: getComputedStyle($(".scroll td")).visibility }; await press('[data-xbc-view="sales-summary|chart"]');
    for (const c of ["shopee", "mg", "other"]) { await press('[data-sc-only="summary|' + c + '"]'); out["only " + c] = { table: table("summary"), tiles: tiles(), tips: tips("sales-summary"), bars: bars("sales-summary"), pressed: all("[data-sc-only]").filter((b) => b.getAttribute("aria-pressed") === "true").map(text), notes: notes(), kept: kept() }; }
    await press('[data-sc-only="summary|other"]'); out.back = { table: table("summary"), held: s.held };
    // A month opens with its channels; the same press closes it.
    await press('[data-xbc-key="sales-summary|2026-10"]'); out.month = [text($("[data-sc-month] h4")), all("[data-sc-month] .xbc-val").map(text), $('[data-xbc-key="sales-summary|2026-10"]').getAttribute("aria-expanded")];
    await press('[data-xbc-key="sales-summary|2026-07"]'); out.oldMonth = text($("[data-sc-month]")); await press('[data-xbc-key="sales-summary|2026-09"]'); out.noMonth = text($("[data-sc-month]")); await press('[data-xbc-key="sales-summary|2026-09"]'); out.closed = all("[data-sc-month]").length;
    // The period: buttons, lists and handles are one thing, on every chart, and it stays.
    await press('[data-sc-last="all"]'); out.all = { say: say(), table: table("summary"), wide: document.documentElement.scrollWidth - innerWidth, tiles: tiles(), notes: notes(), kept: kept() };
    await pick("to", "2026-04"); await pick("from", "2026-02"); out.gap = tips("sales-summary")["2026-03"]; out.lists = { lines: lines(), say: say(), tiles: tiles(), table: table("summary"), values: all("[data-sc-end]").map((h) => +h.value), kept: JSON.parse(localStorage.getItem("xb-hub-sales-period-v1")), pressed: all('[data-sc-last][aria-pressed="true"]').length, from: [...$('[data-sc-list="from"]').options].map((o) => o.value) };
    const slide = async (end, v, done) => { const h = $('[data-sc-end="' + end + '"]'); h.value = v; h.dispatchEvent(new Event("input", { bubbles: true })); const now = [say(), +h.value, h.getAttribute("aria-valuetext"), table("summary").length]; if (done) { h.dispatchEvent(new Event("change", { bubbles: true })); await tick(); } return now; };
    out.slide = [await slide("to", 11), await slide("from", 99, true), say(), table("summary").length]; const grab = () => { const l = box($(".sc-line")); return all("[data-sc-end]").map((e, i) => { const x = document.elementFromPoint(l.left + 22 + (l.width - 44) * e.value / e.max + (i ? 4 : -4), l.top + 22); return x && x.getAttribute("data-sc-end"); }); }; $(".sc-line").scrollIntoView({ block: "center" });
    out.grab = [grab()]; await pick("from", "2026-10"); $(".sc-line").scrollIntoView({ block: "center" }); out.grab.push(grab()); await pick("from", "2026-11");
    show("trend", "market"); out.other = { say: say(), same: text($(".sc-same")), controls: all(".sc-period").length };
    await press('[data-sc-last="6"]'); out.trend = { lines: [...view.querySelectorAll('[data-sales="trend"] .sc-said')].map(text), under: [...view.querySelectorAll('[data-sales="trend"] .sc-said')].map((e) => text(e.previousElementSibling)), table: table("trend"), tips: tips("sales-margin"), bars: bars("sales-margin"), sales: bars("sales-trend"), axes: all('[data-sales="trend"] .xbc-grid').map((g) => [...g.children].map(text)), status: all('[data-tkey="sales-trend"] .pill').map((e) => e.textContent), scroll: $('[data-tkey="sales-trend"]').parentElement.className };
    out.more = [all('[data-sales="trend"] .tbar button').map(text)]; await press('[data-xbc-view="sales-trend|table"]'); out.more.push(all('[data-sales="trend"] .tbar button').map(text)); await press('[data-xbc-view="sales-trend|chart"]');
    out.market = { table: table("market"), tiles: [...view.querySelectorAll('[data-sales="market"] [data-sc-tile]')].map(text), tips: tips("sales-market") };
    await press('[data-sc-only="trend|esales"]'); out.trendOne = { table: table("trend"), bars: bars("sales-trend"), other: table("market").length }; await press('[data-sc-only="trend|esales"]');
    s.platform = "Lazada"; show("market"); out.lazada = { table: table("market"), chips: all(".sc-chip").length }; s.platform = "all";
    s.compare = false; out.alone = ["summary", "trend", "market", "stores", "history"].map((id) => { show(id); return tiles().month.length; }); s.compare = true;
    s.channels = ["mg", "jbm"]; show("summary"); out.shops = { name: text($(".sc-head span")), table: table("summary"), tips: tips("sales-summary") }; s.channels = ["shopify"]; show("summary"); out.shopify = { table: table("summary"), tips: tips("sales-summary"), chips: all(".sc-chip").length }; s.channels = [];
    s.compare = false; show("trend"); out.noCompare = table("trend")[0]; s.compare = true; s.channels = ["mg"]; show("home"); out.home = { table: table("home"), controls: all(".sc-period, .sc-chip, [data-sc-tile]").length, last: all("[data-sc-last]").map(text), title: text($("h2")), now: text($(".sc-now")), says: all("p.note").filter((e) => !e.closest("details")).map(text), lines: lines(), tips: tips("sales-home") }; await press('[data-sc-last="3"]'); out.home.three = text($(".sc-now")); await press('[data-sc-last="6"]'); await press('[data-xbc-key="sales-home|2026-10"]'); out.home.month = all("[data-sc-month] .xbc-val").map(text); await press('[data-xbc-key="sales-home|2026-10"]'); s.channels = [];
    show("stores"); out.stores = { table: table("stores"), tiles: tiles(), pressed: all('.sc-chip[aria-pressed="true"]').map(text) }; await press('[data-sc-only="stores|shopify"]'); out.storesTwo = table("stores"); await press('[data-sc-only="stores|marketplace"]'); out.storesOwn = { table: table("stores"), tips: tips("sales-stores"), sub: all('[data-tkey="sales-stores"] [data-xsub="Whose figure"]').map((e) => e.textContent) }; await press('[data-sc-only="stores|shopify"]');
    show("history"); out.history = { table: table("history"), tips: tips("sales-history") };
    // The old book is still on its way, then failed, then in.
    s.old = null; s.oldState = "loading"; show("summary"); out.loading = { tips: tips("sales-summary"), notes: notes(), kept: kept(), tiles: tiles() }; s.oldState = "failed"; S.refresh(); out.failed = { tips: tips("sales-summary"), notes: notes(), kept: kept() }; s.old = old; s.oldState = "in"; S.refresh(); out.in = table("summary");
    // Only one month: its bar still stands.
    await pick("from", "2026-11"); out.one = { lines: lines(), say: say(), bars: bars("sales-summary"), tiles: tiles() };
    await pick("from", "2026-07"); await pick("to", "2026-07"); out.part = lines(); out.partKeys = all(".xbc-legend span").map(text); await pick("to", "2026-08"); out.endOfBook = [all(".xbc-legend span").map(text), all(".xbc-cut").length]; await pick("to", "2026-09"); await pick("from", "2026-08"); out.nothing = lines(); await pick("from", "2025-12"); await pick("to", "2026-01"); out.afterPart = tiles().month;
    feed.months[0].platforms.Shopee.sales += 1; await press('[data-sc-last="6"]'); out.apart = { head: table("summary")[0], chips: all(".sc-chip").map(text) };"""

# The second book: it starts late, in a month the old book has too, has a month whole and one that runs, large amounts and a loss.
SECOND = r"""    const keys = () => all(".xbc-legend span").map(text), cuts = () => all(".xbc-cut").map((e) => e.closest("[data-xbc-key]").getAttribute("data-xbc-key").split("|")[1]);
    const tight = () => all(".calm-kpi .v, .xbc-val, .xbc-cap").filter((e) => e.getClientRects().length).map((e) => { const q = document.createRange(); q.selectNodeContents(e); const t = q.getBoundingClientRect(), k = e.closest(".calm-kpi"), o = k ? box(k) : { left: 0, right: innerWidth }; return [e.textContent, Math.round(t.left - o.left), Math.round(o.right - t.right)]; });
    // Every month there is, with large amounts and a loss.
    show("summary"); await press('[data-sc-last="all"]'); out.all = { say: say(), tiles: tiles(), tight: tight(), wide: document.documentElement.scrollWidth - innerWidth, cuts: cuts(), keys: keys(), row: table("summary").find((r) => r[0].includes("Oct 2026")),
      years: all(".xbc-under").filter((e) => e.textContent && getComputedStyle(e).visibility === "visible").map((e) => [e.closest("[data-xbc-key]").getAttribute("data-xbc-key").split("|")[1], e.textContent]), names: all(".xbc-short").filter((e) => getComputedStyle(e).visibility === "visible").map((e) => e.closest("[data-xbc-key]").getAttribute("data-xbc-key").split("|")[1]) };
    // A reason is the one of the channel that stands alone, whatever has become of the old book.
    out.why = {}; await pick("from", "2024-02");
    for (const state of ["in", "loading", "failed"]) {
      s.old = state === "in" ? old : null; s.oldState = state;
      for (const c of ["", "mg", "shopify", "shopee", "other"]) { S.refresh(); if (c) await press('[data-sc-only="summary|' + c + '"]'); const t = tips("sales-summary"); out.why[state + " " + c] = { gap: t["2025-03"], held: t["2025-04"], notes: notes(), kept: kept() }; if (c) await press('[data-sc-only="summary|' + c + '"]'); }
      s.channels = ["mg", "shopify"]; show("summary"); out.why[state + " mg+shopify"] = { gap: tips("sales-summary")["2025-03"], held: tips("sales-summary")["2025-04"], notes: notes(), kept: kept() };
      s.channels = ["mg", "jbm"]; show("summary"); out.why[state + " mg+jbm"] = { gap: tips("sales-summary")["2025-03"], held: tips("sales-summary")["2025-04"], notes: notes(), kept: kept() }; s.channels = []; show("summary");
    }
    s.old = old; s.oldState = "in"; show("history"); out.history = { row: table("history").find((r) => r[0].includes("Oct 2026")), cuts: cuts() };
    out.both = {}; for (const shop of ["mg", "jbm"]) { show("history"); await press('[data-sc-only="history|' + shop + '"]'); out.both[shop] = tips("sales-history")["2026-10"]; await press('[data-sc-only="history|' + shop + '"]'); }
    // The handles in the middle of the line: one is pushed over the other and stops there; the line between them moves with it.
    show("summary"); await pick("from", "2024-01"); await pick("to", "2025-01"); const move = (end, v) => { const h = $('[data-sc-end="' + end + '"]'); h.value = v; h.dispatchEvent(new Event("input", { bubbles: true })); const l = $(".sc-line").style, on = box($(".sc-ticks .on")), all_ = box($(".sc-ticks")); return [+h.value, say(), Math.round((on.left - all_.left) / all_.width * 46), Math.round((on.right - all_.left) / all_.width * 46)]; };
    out.push = [move("to", 30), move("from", 40), move("from", 5), move("to", 2)];
    S.refresh(); await pick("to", "2025-03"); await pick("from", "2025-02"); out.inside = { cuts: cuts(), keys: keys() };
    // What a month is compared with.
    show("trend", "market", "stores"); await pick("to", "2026-11"); await pick("from", "2026-11"); const month = (id) => view.querySelector('[data-sales="' + id + '"] [data-sc-tile="month"]').lastElementChild.textContent.replace(/\s+/g, " ").trim();
    out.against = { market: month("market"), stores: month("stores") }; await press('[data-sc-only="trend|jbm"]'); out.noSales = { table: table("trend"), tips: tips("sales-margin")["2026-11"], bars: bars("sales-margin")["2026-11"], keys: [...view.querySelectorAll('[data-sales="trend"] .xbc-legend span')].map(text) }; await press('[data-sc-only="trend|jbm"]');
    show("summary"); await pick("from", "2026-10"); await pick("to", "2026-10"); out.against.first = month("summary"); await pick("to", "2026-12"); show("market"); out.market = [tips("sales-market")["2026-12"], month("market")]; s.platform = "Lazada"; show("market"); out.market.push(tips("sales-market")["2026-12"][2]); s.platform = "all";"""
HUGE = 1667189611                                         # cents: S$16,671,896.11


def second_book():
    days = dict(MAIN["item_days"], data_from="2026-10-12", data_to="2026-12-10", as_of_local="2026-12-10T19:00:00", unallocated=[])
    sale = lambda day, channel, cents: [day, channel, 0, 1, cents, 0, cents, 100, 0, 0, 0, 0, 0 if channel == 4 else None]  # noqa: E731
    days["rows"] = [sale(1, 0, 3000), sale(1, 1, 5000), sale(1, 2, 700), sale(1, 3, 900), sale(1, 4, 400), sale(25, 0, 6000), sale(25, 1, 8000), sale(25, 2, 1000), sale(25, 4, 500), sale(52, 2, 435), sale(52, 4, -HUGE)]
    figure = lambda dollars: {"orders": 1, "sales": dollars, "discounts": 0, "cost": 0.5, "profit_before_fees": dollars - 0.5, "fees": 0, "profit_after_fees": dollars - 0.5}  # noqa: E731
    wait = {p: {"state": "provisional", "reason": "x", "reasons": ["x"]} for p in ("Shopee", "Lazada")}
    feed = {"schema": "xb.ac2.sales_margin_feed", "version": 1, "as_of_local": "x", "data_from": "2026-10-12", "platforms": ["Shopee", "Lazada"], "months": [
        {"month": m, "label": m, "status": wait, "platforms": {p: figure(v) for p, v in two.items()}, "whole": dict(figure(sum(two.values())), cost=0.5 * len(two), profit_before_fees=sum(two.values()) - 0.5 * len(two), profit_after_fees=sum(two.values()) - 0.5 * len(two), orders=len(two)),
         "fee_items": [], "discount_items": [], "held_orders": {}, "unallocated": {}, "brands": [], "items": []} for m, two in (("2026-10", {"Shopee": 20, "Lazada": 10}), ("2026-11", {"Shopee": 40, "Lazada": 20}))]}
    months = [m for m in ("%d-%02d" % (y, k) for y in range(2023, 2027) for k in range(1, 13)) if "2023-02" <= m <= "2026-10" and m != "2025-03"]
    ones, sales = [1] * len(months), [HUGE / 100] * len(months)
    years = [{"year": y, "months": n, "sold": n, "subtotal": round(n * HUGE) / 100, "cost": 0} for y, n in ((y, sum(m[:4] == y for m in months)) for y in ("2023", "2024", "2025", "2026"))]
    old = dict(old_book(), months=months, gaps=["2025-03"], partial_months=[], first_month=months[0], last_month=months[-1], ac2_from_month="2026-11", columns={"item": [0] * len(months), "month": list(range(len(months))), "sold": ones, "subtotal": sales, "cost": [0] * len(months)}, month_subtotal=sales, month_cost=[0] * len(months), month_units=ones, year_totals=years)
    stores = {"views": STORES["views"], "months": [{"month": m, "views": {n: {"sales": v, "units": 1} for n, v in row.items()}} for m, row in (("2026-10", {"mg_pos": 7, "shopify": 50, "marketplace": 30}), ("2026-11", {"mg_pos": 10, "shopify": 80, "marketplace": 60}), ("2026-12", {"mg_pos": 4.35, "shopify": 0, "marketplace": 0}))]}
    return {"days": days, "feed": feed, "old": old, "stores": stores}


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
        cls.r = pages(STEPS, {"days": MAIN["item_days"], "feed": MAIN["feed"], "old": old_book(), "stores": STORES}, (("computer", 1280), ("phone", 375)))
        cls.c = cls.r["computer"]

    @staticmethod
    def cents(text):
        return round(float(re.sub(r"[S$,]", "", text)) * 100)

    def test_the_usual_period_is_the_last_six_months(self):
        for r in self.r.values():
            self.assertEqual(r["first"]["say"], "Jun 26 - Nov 26, 6 months")
            self.assertEqual(r["first"]["pressed"], ["false", "true", "false", "false"])
            self.assertEqual([x[0] for x in r["first"]["table"]], ["Month", "1 to 10 Nov 2026", "Oct 2026", "Sep 2026", "Aug 2026", "Jul 2026 (partly)", "Jun 2026", "All channels, 2 of 6 months", "Shops only, old book, 2 of 6 months"])

    def test_every_figure_is_the_one_of_the_pages_own_tables_and_the_parts_add_up(self):
        t = self.c["first"]["table"]
        self.assertEqual(t[0], ["Month", "MG store", "JBM store", "Shopify", "Shopee", "Lazada", "Wholesale and other", "Net sales", "Shops only, old book"])
        for row, ym in ((t[1], "2026-11"), (t[2], "2026-10")):
            truth = self.c["truth"][ym]
            self.assertEqual(row[1:6], [truth["groups"]["mg"], truth["groups"]["jbm"], truth["groups"]["shopify"], truth["feed"]["Shopee"], truth["feed"]["Lazada"]], ym)
            self.assertEqual(row[7], truth["all"], ym)
            self.assertEqual(sum(self.cents(x) for x in row[1:7]), self.cents(row[7]), ym)
        for j in range(1, 8):
            self.assertEqual(self.cents(t[7][j]), self.cents(t[1][j]) + self.cents(t[2][j]))

    def test_a_missing_month_says_no_figure_and_never_zero(self):
        t = self.c["first"]["table"]
        self.assertEqual(t[3], ["Sep 2026"] + ["-"] * 6 + ["No figure", "-"])
        self.assertEqual(self.c["first"]["bars"]["2026-09"], [])
        self.assertEqual(self.c["first"]["tips"]["2026-09"], ["No figure", "All channels, Sep 2026", "The Hub does not have this month.", "This is not zero."])
        self.assertEqual(self.c["gap"], ["No figure", "All channels, Mar 2026", "The old book has no report for this month.", "This is not zero."])
        self.assertEqual(self.c["noMonth"], "Sep 2026 No figure. The Hub does not have this month. This is not zero.")

    def test_the_old_book_has_its_own_colour_column_and_total_and_is_in_no_total_of_all_channels(self):
        f = self.c["first"]
        self.assertEqual(f["table"][5], ["Jul 2026 (partly)"] + ["-"] * 7 + ["S$300.00"])
        self.assertEqual(f["table"][8], ["Shops only, old book, 2 of 6 months"] + [""] * 7 + ["S$900.00"])
        self.assertEqual([[c for c, _, _ in f["bars"][m]] for m in ("2026-06", "2026-07")], [["var(--xbc-old)"]] * 2)
        self.assertEqual([p for _, p, _ in f["bars"]["2026-07"]], [True], "a month only partly in the old book is striped")
        self.assertEqual(f["tiles"]["old"], ["Jun 26 - Nov 26, shops only, old book", "S$900.00", "2 of 6 months. Never added to the others."])
        self.assertEqual(f["tiles"]["period"], ["Jun 26 - Nov 26, All channels", f["table"][7][7], "2 of 6 months have a figure", "Counts 1 to 10 Nov 2026"])
        self.assertTrue(any("the MG and JBM shops only, without GST" in n for n in f["notes"]))
        self.assertIn("Online and wholesale sales before Oct 2026 are not in the Hub.", f["notes"])
        self.assertEqual(self.c["only other"]["tips"]["2026-06"][2], "Wholesale sales before Oct 2026 are not in the Hub.")
        self.assertEqual(self.c["oldMonth"], "Jul 2026, shops only, old book S$300.00 in the MG and JBM shops together. The old book does not have them apart.")

    def test_a_running_month_is_striped_and_says_its_last_day(self):
        f = self.c["first"]
        self.assertTrue(f["bars"]["2026-11"] and all(p for _, p, _ in f["bars"]["2026-11"]))
        self.assertFalse(any(p for _, p, _ in f["bars"]["2026-10"]))
        self.assertEqual(f["tips"]["2026-11"][1], "All channels, 1 to 10 Nov 2026, still running")
        self.assertIn("Nov 2026 still runs: it counts 1 to 10 Nov 2026.", f["notes"])
        self.assertIn("against", f["tiles"]["month"][2])
        self.assertIn("1 to 10 Oct 2026", f["tiles"]["month"][2], "against the same days, as on Home")

    def test_chart_table_and_file_hold_the_same(self):
        for where, r in self.r.items():
            self.assertEqual(r["asTable"], {"table": r["first"]["table"], "charts": 0, "seen": "visible"}, where)
        f = self.c["first"]
        for ym, row in (("2026-11", f["table"][1]), ("2026-10", f["table"][2])):
            self.assertEqual(f["tips"][ym][0], row[7])
            self.assertEqual(f["tips"][ym][2:], [n + " " + v for n, v in zip(f["table"][0][1:7], row[1:7])])
        self.assertEqual(f["caption"], "Net sales by month, Jun 26 - Nov 26")
        self.assertEqual(f["file"][0], "All channels, S$ without GST.")
        self.assertEqual(f["file"][1:], f["notes"][:len(f["file"]) - 1], "what the file says stands first under How")
        self.assertGreater(len(f["file"]), 3)

    def test_a_line_under_each_heading_says_what_the_chart_shows(self):
        oct_, nov = (self.c["truth"][m] for m in ("2026-10", "2026-11"))
        self.assertEqual(self.c["first"]["lines"], ["After the old book: Oct 2026, the only whole month, has " + oct_["all"] + ". 1 to 10 Nov 2026, still running, has " + nov["all"] + "."])
        self.assertEqual(self.c["lists"]["lines"], ["Shops only, old book: the highest whole month is Apr 2026 with S$400.50, the lowest Feb 2026 with S$200.00."])
        self.assertEqual(self.c["one"]["lines"], ["1 to 10 Nov 2026, still running, has " + nov["all"] + "."])
        self.assertEqual(self.c["part"], ["Shops only, old book: Jul 2026, only partly in the old book, has S$300.00."])
        self.assertEqual(self.c["nothing"], ["No month of this period has a figure."])
        self.assertEqual(self.c["trend"]["under"], ["Net sales", "Margin after fees, % of net sales"])
        self.assertEqual(self.c["trend"]["lines"], [self.c["first"]["lines"][0], "Oct 2026, the only whole month, has " + oct_["after"] + ". 1 to 10 Nov 2026, still running, has " + nov["after"] + "."])

    def test_the_heights_of_the_bars_are_the_figures(self):
        b = {m: sum(h for _, _, h in v) for m, v in self.c["first"]["bars"].items()}
        t = {"2026-10": self.cents(self.c["truth"]["2026-10"]["all"]), "2026-06": 60000, "2026-07": 30000}
        for m in ("2026-06", "2026-07"):
            self.assertAlmostEqual(b[m] / b["2026-10"], t[m] / t["2026-10"], delta=0.02)

    def test_one_channel_alone_in_the_chart_the_table_and_the_tiles(self):
        for part, name, get in (("shopee", "Shopee", lambda t: t["feed"]["Shopee"]), ("mg", "MG store", lambda t: t["groups"]["mg"])):
            o = self.c["only " + part]
            self.assertEqual(o["pressed"], [name])
            self.assertEqual(o["table"][0], ["Month", "Net sales"], "no column of the old book: it has no single channel")
            self.assertEqual([o["table"][1][1], o["table"][2][1]], [get(self.c["truth"][m]) for m in ("2026-11", "2026-10")])
            self.assertEqual([r[1] for r in o["table"][3:7]], ["No figure"] * 4)
            self.assertNotIn("old", o["tiles"])
            self.assertEqual(o["tiles"]["period"][0], "Jun 26 - Nov 26, " + name)
        self.assertEqual(self.c["only mg"]["tips"]["2026-06"][2], "The old book has the MG and JBM shops together only.")
        self.assertEqual(self.c["only mg"]["tips"]["2026-09"][2], "The Hub does not have this month.", "neither book has it")
        self.assertEqual(self.c["only shopee"]["tips"]["2026-06"][2], "Online sales before Oct 2026 are not in the Hub.")
        self.assertEqual(self.c["only shopee"]["tiles"]["month"][2], "Still running, so not compared with a whole month")
        self.assertEqual({c for v in self.c["only shopee"]["bars"].values() for c, _, _ in v}, {"var(--xbc-shopee)"})
        self.assertEqual(self.c["back"]["table"], self.c["first"]["table"])

    def test_a_pressed_month_shows_its_channels(self):
        title, values, state = self.c["month"]
        self.assertEqual((title, state), ("Oct 2026", "true"))
        self.assertEqual(values, self.c["first"]["table"][2][1:7])
        self.assertEqual(self.c["closed"], 0)

    def test_all_months_and_an_own_period(self):
        a = self.c["all"]
        self.assertEqual((a["say"], len(a["table"])), ("Dec 25 - Nov 26, 12 months", 15))
        self.assertEqual(a["tiles"]["old"][1:], ["S$2,800.50", "7 of 12 months. Never added to the others."])
        self.assertEqual(a["tiles"]["period"][1], self.c["first"]["tiles"]["period"][1], "more months of the old book change nothing in the total of all channels")
        own = self.c["lists"]
        self.assertEqual((own["say"], own["values"], own["kept"], own["pressed"]), ("Feb 26 - Apr 26, 3 months", [2, 4], {"from": "2026-02", "to": "2026-04"}, 0))
        self.assertEqual(own["tiles"], {"month": ["Apr 2026, shops only, old book", "S$400.50", "No month before it to compare with"], "period": ["Feb 26 - Apr 26, All channels", "No figure", "0 of 3 months have a figure"], "old": ["Feb 26 - Apr 26, shops only, old book", "S$600.50", "2 of 3 months. Never added to the others."]})
        self.assertEqual(own["from"], ["2026-04", "2026-03", "2026-02", "2026-01", "2025-12"], "the first month is never after the last")

    def test_the_handles_say_the_month_while_they_move_and_never_pass_each_other(self):
        moving, last, say, rows = self.c["slide"]
        self.assertEqual(moving, ["Feb 26 - Nov 26, 10 months", 11, "Nov 2026", 6], "the charts wait until it is let go")
        self.assertEqual(last[:3], ["Nov 26, 1 month", 11, "Nov 2026"])
        self.assertEqual((say, rows), ("Nov 26, 1 month", 3))

    def test_handles_close_together_each_take_their_own_press(self):
        for where, r in self.r.items():
            self.assertEqual(r["grab"], [["from", "to"]] * 2, where + ": both on one month, and one month apart")

    def test_one_period_for_every_chart(self):
        for r in self.r.values():
            self.assertEqual(r["other"], {"say": "Nov 26, 1 month", "same": "Nov 26, the period picked above.", "controls": 1})

    def test_trend_has_two_charts_with_a_scale_each_and_the_figures_of_the_home_tiles(self):
        t = self.c["trend"]
        self.assertEqual(t["table"][0], ["Month", "Net sales", "Month before", "Change", "Margin before fees", "Platform fees", "Margin after fees", "After fees %", "Shops only, old book", "Status"])
        for row, ym in ((t["table"][1], "2026-11"), (t["table"][2], "2026-10")):
            truth = self.c["truth"][ym]
            self.assertEqual([self.cents(row[i]) for i in (1, 4, 5, 6)], [truth["tiles"][k] for k in ("net_sales", "margin_before_fees", "fees", "margin_after_fees")])
            self.assertEqual((row[7], t["tips"][ym][0]), (truth["after"], truth["after"]))
        self.assertEqual(len(t["axes"]), 2)
        self.assertTrue(all(x.endswith("%") for x in t["axes"][1]) and all("S$" in x for x in t["axes"][0]))
        self.assertEqual(t["tips"]["2026-06"][2], "The margin of the old book is on the History page.")
        self.assertEqual(self.cents(t["table"][7][1]), self.cents(t["table"][1][1]) + self.cents(t["table"][2][1]))
        self.assertTrue(t["status"] and all("provisional" in x for x in t["status"]))
        self.assertEqual(t["scroll"], "scroll cx more-on xbc-away")
        self.assertEqual(self.c["more"], [["Chart", "Table"], ["More columns", "Chart", "Table"]], "the button for more columns stands only over the table")
        one = self.c["trendOne"]
        self.assertEqual([c for c, _, _ in one["bars"]["2026-10"]], ["var(--xbc-shopee)", "var(--xbc-lazada)"])
        self.assertEqual([one["table"][1][1], one["table"][2][1]], [self.c["truth"][m]["groups"]["esales"] for m in ("2026-11", "2026-10")])

    def test_shopee_and_lazada_as_on_their_cards(self):
        m = self.c["market"]["table"]
        self.assertEqual(m[0], ["Month", "Shopee", "Lazada", "Sales"])
        for row, ym in ((m[1], "2026-11"), (m[2], "2026-10")):
            f = next(x for x in MAIN["feed"]["months"] if x["month"] == ym)
            self.assertEqual([self.cents(x) for x in row[1:]], [round(f["platforms"]["Shopee"]["sales"] * 100), round(f["platforms"]["Lazada"]["sales"] * 100), round(f["whole"]["sales"] * 100)])
        self.assertEqual(self.c["market"]["tips"]["2026-06"][2], "Online sales before Oct 2026 are not in the Hub.")
        self.assertEqual(self.c["lazada"]["table"][0], ["Month", "Sales"])
        self.assertEqual((self.c["lazada"]["table"][2][1], self.c["lazada"]["chips"]), (m[2][2], 0))

    def test_the_channel_filter_of_the_page_counts_and_two_shops_may_stand_beside_the_old_book(self):
        s = self.c["shops"]
        self.assertEqual(s["name"], "MG store, JBM store \u00b7 S$ without GST")
        self.assertEqual(s["table"][0], ["Month", "MG store", "JBM store", "Net sales", "Shops only, old book"])
        self.assertEqual(self.c["shopify"]["table"][0], ["Month", "Net sales"])
        self.assertEqual(self.c["shopify"]["chips"], 0)
        self.assertEqual(self.c["shopify"]["tips"]["2026-06"][2], "Online sales before Oct 2026 are not in the Hub.")
        h = self.c["history"]["table"]
        self.assertEqual(h[0], s["table"][0])
        self.assertEqual([r[1:] for r in h[1:]], [r[1:] for r in s["table"][1:]])

    def test_no_comparison_on_the_pages_with_that_filter(self):
        self.assertEqual(self.c["alone"], [2, 2, 2, 2, 3], "History has no such filter")

    def test_one_store_at_a_time_without_a_new_total(self):
        self.assertEqual(self.c["stores"]["pressed"], ["MG store (till)"])
        self.assertEqual([r[:2] for r in self.c["stores"]["table"][:3]], [["Month", "Sales"], ["1 to 10 Nov 2026", "S$1.00"], ["Oct 2026", "S$10.50"]])
        self.assertEqual([r[1] for r in self.c["storesTwo"][1:3]], ["S$2.00", "S$200.00"])

    def test_a_store_figure_that_is_autocounts_says_so_in_the_chart_and_in_the_table(self):
        got, said = self.c["storesOwn"], "1 of 9 orders from AutoCount"
        self.assertEqual([r[1] for r in got["table"][1:3]], ["S$3.00", "S$30.00" + said])
        self.assertEqual(got["sub"], [said], "a column of its own in the Excel file")
        self.assertIn(said, got["tips"]["2026-10"])
        self.assertNotIn(said, got["tips"]["2026-11"])

    def test_until_the_old_book_is_in_its_months_say_so(self):
        self.assertEqual(self.c["loading"]["tips"]["2026-06"][2], "The old book is still loading.")
        self.assertEqual(self.c["loading"]["kept"], ["The old book is still loading: its months show by themselves when it is in."], "in plain sight, not behind a press")
        self.assertNotIn("old", self.c["loading"]["tiles"])
        self.assertEqual(self.c["failed"]["tips"]["2026-06"][2], "The old book could not be loaded.")
        self.assertEqual(self.c["failed"]["kept"], ["The old book could not be loaded. Reference: MADE-UP."], "in plain sight, not behind a press")
        self.assertEqual(self.c["first"]["kept"], [], "nothing is said when all is in")
        self.assertEqual(self.c["in"], self.c["first"]["table"])

    def test_one_month_alone_still_has_its_bar(self):
        self.assertEqual((self.c["one"]["say"], list(self.c["one"]["bars"])), ("Nov 26, 1 month", ["2026-11"]))
        self.assertGreater(sum(h for _, _, h in self.c["one"]["bars"]["2026-11"]), 60)

    def test_shopee_and_lazada_are_one_part_when_their_two_do_not_add_up(self):
        self.assertEqual(self.c["apart"]["head"], ["Month", "MG store", "JBM store", "Shopify", "Shopee + Lazada", "Wholesale and other", "Net sales", "Shops only, old book"])

    def test_it_fits_a_phone_and_a_finger(self):
        for where, r in self.r.items():
            self.assertEqual((r["first"]["wide"], r["all"]["wide"]), (0, 0), where)
            self.assertEqual(r["sizes"]["handles"], [44, 44], where)
            self.assertEqual(r["sizes"]["thumbs"], ["from", "to"], where + ": each handle takes its own press")
        self.assertGreaterEqual(min(self.r["phone"]["sizes"]["buttons"]), 44)
        self.assertEqual((self.c["first"]["cut"], self.c["first"]["line"]), (1, 1), "one line, right after the last month of the old book")

    def test_what_the_page_says_reaches_the_note_the_file_and_the_store(self):
        f = self.c["first"]
        self.assertIn("Jul 2026 is only partly in the old book.", f["notes"])
        self.assertIn("A note of the page.", f["how"], "the page's own notes stand under How")
        self.assertTrue(f["own"], "the Excel file is named after the chart's period, not after the page's month")
        self.assertEqual(self.c["stores"]["tiles"]["month"][2].split(" against ")[1], "S$100.00, 1 to 10 Oct 2026")

    def test_home_stays_on_all_channels_when_another_page_has_one_picked(self):
        self.assertEqual(self.c["home"]["table"], self.c["in"])

    def test_home_has_the_chart_the_last_months_and_one_line_and_leaves_the_rest_to_sales(self):
        h = self.c["home"]
        self.assertEqual((h["title"], h["now"], h["three"], h["last"], h["controls"]), ("Net sales by month", "Jun 26 - Nov 26", "Sep 26 - Nov 26", ["3M", "6M", "12M", "All"], 0))
        self.assertEqual((h["tips"], h["lines"], h["month"]), (self.c["first"]["tips"], self.c["first"]["lines"], self.c["month"][1]), "the same chart as on Sales & margin")
        self.assertEqual(len(h["says"]), 1)
        self.assertRegex(h["says"][0], r"^Jun 26 - Nov 26, All channels: S\$[\d,.]+\. 2 of 6 months have a figure\. Shops only, old book: S\$[\d,.]+\. 2 of 6 months, never added to the others\.$")

    def test_no_comparison_takes_the_month_before_out_of_the_table_of_trend(self):
        self.assertEqual(self.c["noCompare"], [h for h in self.c["trend"]["table"][0] if h not in ("Month before", "Change")])

    def test_the_line_after_the_old_book_is_named_when_it_is_drawn(self):
        self.assertEqual(self.c["endOfBook"], [["Shops only, old book", "The old book ends here", "Only partly in the old book", "No figure"], 1])
        self.assertEqual(self.c["partKeys"], ["Shops only, old book", "Only partly in the old book"], "the period ends with the old book, so no line is drawn")

    def test_a_whole_month_is_not_compared_with_one_that_is_only_partly_in_the_old_book(self):
        self.assertEqual(self.c["afterPart"], ["Jan 2026, shops only, old book", "S$100.00", "The month before is only partly in the old book, so not compared"])


class AnotherBook(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.r = pages(SECOND, second_book(), (("computer", 1280), ("laptop", 1024), ("tablet", 768), ("phone", 375), ("small phone", 320)))
        cls.c = cls.r["computer"]

    def test_a_tile_holds_an_amount_of_any_length(self):
        for where, r in self.r.items():
            self.assertEqual(r["all"]["wide"], 0, where)
            self.assertEqual([r["all"]["tiles"][k][1] for k in ("month", "period", "old")], ["-S$16,671,891.76", "-S$16,671,636.76", "S$716,891,532.73"], where)
            for text, left, right in r["all"]["tight"]:
                self.assertTrue(left >= 8 and right >= 8 if "." in text else right >= 0, where + ": " + text + " has " + str((left, right)) + " px beside it")

    def test_every_year_stands_under_a_month_of_that_year(self):
        for where, r in self.r.items():
            self.assertEqual([y for _, y in r["all"]["years"]], ["2023", "2024", "2025", "2026"], where)
            for month, year in r["all"]["years"]:
                self.assertEqual(month[:4], year, where)
                self.assertIn(month, r["all"]["names"], where)

    def test_a_reason_is_the_one_of_the_channel_it_stands_at(self):
        w = self.c["why"]
        together, online, wholesale = "The old book has the MG and JBM shops together only.", "Online sales before Oct 2026 are not in the Hub.", "Wholesale sales before Oct 2026 are not in the Hub."
        gap, states = "The old book has no report for this month.", {"loading": "The old book is still loading.", "failed": "The old book could not be loaded."}
        for state in ("in", "loading", "failed"):
            for channel, why in (("shopify", online), ("shopee", online), ("other", wholesale)):
                got = w[state + " " + channel]
                self.assertEqual((got["gap"][2], got["held"][2]), (why, why), state + ", " + channel)
            for channel in ("mg", "mg+shopify"):
                got = w[state + " " + channel]
                self.assertEqual((got["gap"][2], got["held"][2]), (gap if state == "in" else together, together), state + ", " + channel)
            for channel in ("mg", "shopify", "shopee", "other", "mg+shopify"):
                self.assertFalse(any("old book" in n for n in w[state + " " + channel]["notes"] + w[state + " " + channel]["kept"]), state + ", " + channel + ": no note on a book it is never in")
            for channel in ("", "mg+jbm"):
                got = w[state + " " + channel]
                self.assertEqual(got["gap"][2], gap if state == "in" else states[state], state + ", " + channel)
                self.assertTrue(any("old book" in n for n in got["notes" if state == "in" else "kept"]), state + ", " + channel)

    def test_the_line_between_the_books_stands_where_the_old_book_ends(self):
        self.assertEqual((self.c["all"]["cuts"], "The old book ends here" in self.c["all"]["keys"]), (["2026-10"], True))
        self.assertEqual(self.c["inside"], {"cuts": [], "keys": ["Shops only, old book", "No figure"]}, "a gap in the old book is not its end")

    def test_a_month_in_both_books_is_the_old_books_on_history_only(self):
        self.assertEqual(self.c["history"], {"row": ["Oct 2026", "-", "-", "-", "S$16,671,896.11"], "cuts": ["2026-11"]})
        self.assertEqual((self.c["all"]["row"][0], self.c["all"]["row"][-2:]), ("12 to 31 Oct 2026", ["S$100.00", "-"]))

    def test_one_shop_alone_in_a_month_of_both_books_says_that_the_old_book_has_them_together(self):
        self.assertEqual({shop: tip[2] for shop, tip in self.c["both"].items()}, dict.fromkeys(("mg", "jbm"), "The old book has the MG and JBM shops together only."))

    def test_a_handle_stops_at_the_other_one_and_the_line_between_them_moves(self):
        for where, r in self.r.items():
            self.assertEqual(r["push"], [[30, "Jan 24 - Aug 25, 20 months", 11, 30], [30, "Aug 25, 1 month", 30, 30], [5, "Jul 23 - Aug 25, 26 months", 5, 30], [5, "Jul 23, 1 month", 5, 5]], where)

    def test_a_whole_month_is_not_compared_with_one_that_starts_late_or_is_in_the_old_book(self):
        self.assertEqual(self.c["against"]["market"], "The month before starts late, so not compared")
        self.assertEqual(self.c["against"]["first"], "The month before is in the old book, so not compared")

    def test_a_month_without_net_sales_has_no_margin(self):
        n = self.c["noSales"]
        self.assertEqual((n["table"][1][1], n["table"][1][7]), ("S$0.00", "n/a"))
        self.assertEqual((n["tips"], n["bars"]), (["No figure", "JBM store, Nov 2026", "There are no net sales to measure it by.", "This is not zero."], []))
        self.assertEqual(n["keys"], ["No figure"], "the dashed box of the margin is in the legend, though the month has its net sales")

    def test_a_month_without_marketplace_sales_names_the_ones_that_are_shown(self):
        both, tile, alone = self.c["market"]
        self.assertEqual((both[2], tile), ("There are no Shopee or Lazada sales in this month yet.",) * 2)
        self.assertEqual(alone, "There are no Lazada sales in this month yet.")


class File(unittest.TestCase):
    def test_no_colours_of_its_own_and_nothing_from_outside(self):
        css = re.sub(r"/\*.*?\*/", "", (HUB / "hub_sales_charts.css").read_text(encoding="utf-8"), flags=re.S)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|oklch)\(", css), [])
        self.assertEqual(re.findall(r"https?:|fetch\(|XMLHttpRequest|@import|url\(", css + MODULE.read_text(encoding="utf-8")), [])


if __name__ == "__main__":
    unittest.main()
