"""Offline tests for the XB Performance Hub monthly report (#246 lane H3, Report mode).

The logic lives in dashboards/hub: hub_metrics.js (report tables, the frozen copy of a version, the fee tile's cost
words), hub_report_out.js (one layout for screen, email, PDF and Excel; what changed in plain words),
hub_report_view.js (the report on screen, its kept versions) and hub_pdf.js (Download PDF). The private Hub page
embeds the files unchanged. Node runs the real modules here over the fake fixture
tests/fixtures/hub_metrics.fake.fixture (made-up brands and figures; no real data).

Owner rules these tests hold (8-9 Dec 2026): figures must be 100% correct, so the screen, the email copy, the
PDF, the Excel file and the kept copy all print the same strings from one reportTables() result. A new version is
kept by itself when the figures change (owner, 24 Dec 2026, INT-AUT292-028); a kept one is never written over.

No Google Drive, Claude, artifact storage or network access. A missing Node runtime fails the tests.
"""

import copy
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_hub_metrics import check_how, load_fixture  # noqa: E402 - the how-text checker and the fixture are shared
METRICS = ROOT / "dashboards" / "hub" / "hub_metrics.js"
PDF = ROOT / "dashboards" / "hub" / "hub_pdf.js"
OUT = ROOT / "dashboards" / "hub" / "hub_report_out.js"
VIEW = ROOT / "dashboards" / "hub" / "hub_report_view.js"

DRIVER = r"""
const H = require(process.argv[1]);
const P = require(process.argv[2]);
const O = require(process.argv[3]);
const V = require(process.argv[4]);
const day = (iso) => iso.slice(0, 10);
const screen = V.make({ esc: (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])),
  howBox: (l) => (l.length ? '<details class="how">' + l.length + '</details>' : ''), dayOf: day, timeOf: (iso) => iso.slice(0, 16).replace('T', ' '), refCode: (c) => 'REF-' + c, split: require(require('path').join(process.argv[3], '../../shared/xb_charts.js')).split });
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', () => {
  const job = JSON.parse(input);
  const out = job.calls.map((c) => {
    try {
      const view = () => {
        const model = H.parseItemDays(c.itemDays), feed = H.parseMarginFeed(c.feed);
        H.reconcile(model, feed);
        return H.reportTables(H.monthlyReport(feed, c.month, { model: model }));
      };
      switch (c.fn) {
        case 'view': return view();
        case 'snapshot': return H.reportSnapshot(c.view || view(), c.meta);
        case 'parse': return H.parseSnapshot(c.doc, c.month);
        case 'diff': return { diff: H.reportDiff(c.sent, c.now), said: O.changes(c.sent, c.now) };
        case 'layout': return O.layout(c.view, c.forFile);
        case 'email': return O.email(O.layout(c.view, true), c.opts);
        case 'book': return O.book(O.layout(c.view, true), c.opts);
        case 'read': return V.readVersions(c.docs);
        case 'versions': return V.versions(c.list, c.now);
        case 'keep': return V.toKeep(c.list, c.now, c.meta);
        case 'screen': return screen.html(c.r).join('\n');
        case 'file': return screen.fileName(c.r, c.ext);
        case 'workbooks': return H.financeWorkbooks(c.manifest, c.feed, c.feed ? H.parseMarginFeed(c.feed) : null, c.month);
        case 'delta': return { money: c.cents.map(H.moneyDeltaText), cost: c.cents.map(H.costDeltaText) };
        case 'tiles': {
          const model = H.parseItemDays(c.itemDays), feed = H.parseMarginFeed(c.feed);
          return H.homeTiles(model, feed, c.sel);
        }
        case 'pdf': {
          const r = P.reportPdf(c.view, c.opts);
          return { pdf: Buffer.from(r.bytes).toString('latin1'), pages: r.pages, replaced: r.replaced };
        }
        case 'widths': return c.items.map((i) => P.widthOf(i.text, i.bold, i.size));
        default: return { error: 'unknown call' };
      }
    } catch (e) { return { error: e.code || String(e.message) }; }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


# The Hub's own order of events: every store event reads the kept versions again and starts a run (report_page.js).
KEEPER = r"""
const H = require(process.argv[1]), V = require(process.argv[2]);
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', async () => {
  const job = JSON.parse(s), docs = {}, puts = [], log = [], fail = new Set(job.fail || []), wait = {};
  let vers = {}, data = 1; const drawn = [];
  const err = () => Object.assign(new Error('no room'), { code: 'quota_exceeded' });
  const keeper = V.keeper({ changed: () => { drawn.push(keeper.failed()); },
    has: async (id) => { if (fail.has('has ' + id.slice(0, 7))) throw err(); return id in docs; },
    put: async (id, doc) => { const ym = id.slice(0, 7); puts.push(ym);
      if (job.slow === ym && !wait.done) { wait.done = true; await new Promise((ok) => { wait.go = ok; }); throw err(); }
      if (fail.has(ym)) throw err();
      docs[id] = JSON.parse(JSON.stringify(doc)); event(); } });
  const load = () => { const mine = data; return { months: Object.keys(job.now), live: () => data === mine,
    one: (ym) => (job.unreadable === ym ? undefined : V.toKeep(vers[ym], job.now[ym], job.meta)) }; };
  function event() { vers = V.readVersions(Object.keys(docs).map((id) => ({ id, data: docs[id] }))).vers; keeper.run(load()); }
  const settle = () => new Promise((ok) => setTimeout(ok, 20));
  for (const step of job.steps) {
    if (step === 'load') event();
    if (step === 'event') event();
    if (step === 'mend') fail.clear();
    if (step === 'release') wait.go();
    if (step === 'elsewhere') { job.now && Object.keys(job.now).forEach((ym) => { const one = V.toKeep(vers[ym], job.now[ym], job.meta); if (one) docs[one.id] = one.doc; }); event(); }
    if (step === 'reload') { data++; keeper.reset(); keeper.run(load()); }
    await settle();
    log.push({ step, failed: keeper.failed(), kept: Object.keys(docs).map((k) => k.slice(0, 7)).sort(), puts: puts.length, drawn: drawn.slice() });
  }
  process.stdout.write(JSON.stringify(log));
});
"""


def run_keeper(**job):
    p = subprocess.run(["node", "-e", KEEPER, str(METRICS), str(VIEW)], input=json.dumps(job), capture_output=True, text=True, timeout=60, encoding="utf-8")
    if p.returncode != 0:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


def run_node(calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(METRICS), str(PDF), str(OUT), str(VIEW)], input=json.dumps({"calls": calls}),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


# The light colours of the XB brand guide (v2, section 6). Copy for email and the PDF may use only these.
BRAND_HEX = {"#f6f4ee", "#ffffff", "#f2f2f2", "#1c1d1d", "#343230", "#6b6661", "#e3dfd2", "#8c867d", "#0f1e3d",
             "#c9d2e3", "#393939", "#c0392b", "#ff6600", "#1f513f", "#e4efe9", "#8a5300", "#fbf0dc", "#b3261e", "#fbe4e2"}


def brand_rgb():
    """Each brand colour as PDF 0-1 RGB."""
    return [tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)) for h in BRAND_HEX]


SAVED = {"savedAt": "2026-12-11T10:15:00+08:00", "dataAsOf": "2026-12-11T02:40:00", "builtAt": "2026-12-11T02:52:00+08:00"}


def cells_of(view):
    """Every display string of every table, in reading order."""
    out = []
    for t in view["tables"]:
        out.append(t["title"])
        for r in t["rows"]:
            out.append(r["label"])
            out.extend(r["cells"])
    return out


# ---- A small reader for the PDF the module writes (plain PDF 1.4, uncompressed streams).
def pdf_unescape(s):
    out, i = [], 0
    while i < len(s):
        ch = s[i]
        if ch == "\\":
            nxt = s[i + 1]
            if nxt in "()\\":
                out.append(nxt)
                i += 2
                continue
            m = re.match(r"[0-7]{3}", s[i + 1:i + 4])
            out.append(bytes([int(m.group(0), 8)]).decode("cp1252"))
            i += 4
            continue
        out.append(ch)
        i += 1
    return "".join(out)


TEXT_OP = re.compile(r"BT [\d. ]+ rg /(F1|F2) ([\d.]+) Tf 1 0 0 1 ([\d.]+) ([\d.]+) Tm \(((?:\\.|[^\\)])*)\) Tj ET")


def pdf_texts(pdf):
    """[(page, font, size, x, y, text)] for every text drawn, page by page, in drawing order."""
    out = []
    for n, stream in enumerate(re.findall(r"stream\n(.*?)endstream", pdf, re.S)):
        for f, size, x, y, t in TEXT_OP.findall(stream):
            out.append((n, f, float(size), float(x), float(y), pdf_unescape(t)))
    return out


class ReportCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = load_fixture()
        cls.main = cls.fx["main"]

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

    def view(self, feed=None, month="2026-10"):
        return self.call(fn="view", itemDays=self.main["item_days"], feed=feed or self.main["feed"], month=month)


class FeeTileTests(ReportCase):
    """#451 review LATER 1: the fees tile showed "+S$80.00" beside "-47%"; it now says the cost change."""

    def test_cost_words(self):
        out = self.call(fn="delta", cents=[8000, -8000, 0, 123456])
        self.assertEqual(out["cost"], ["costs S$80.00 less", "costs S$80.00 more", "same cost", "costs S$1,234.56 less"])
        self.assertEqual(out["money"], ["+S$80.00", "-S$80.00", "S$0.00", "+S$1,234.56"])

    def test_fees_tile_reads_as_a_cost_change(self):
        out = self.call(fn="tiles", itemDays=self.main["item_days"], feed=self.main["feed"], sel={"month": "2026-11", "channels": ["esales"]})
        fees = [t for t in out["tiles"] if t["key"] == "fees"][0]
        # -90.00 now against -170.00 then: the figure rose by 80.00, so the cost fell by S$80.00 (and by 47.06%).
        self.assertEqual((fees["prior"]["deltaCents"], fees["prior"]["deltaText"]), (8000, "costs S$80.00 less"))
        self.assertLess(fees["change"], 0)


class ReportTablesTests(ReportCase):
    def test_october_in_the_email_order_with_its_figures(self):
        v = self.view()
        self.assertEqual((v["schema"], v["version"], v["month"], v["title"], v["unit"]), ("xb.hub.report_tables", 1, "2026-10", "Esales report: Oct 2026", "S$ ex-GST"))
        self.assertEqual([t["key"] for t in v["tables"]], ["expenses", "summary", "marketing", "pace", "brands", "items"])
        t = {x["key"]: x for x in v["tables"]}
        self.assertEqual(t["expenses"]["columns"], ["Fee line", "Shopee", "Lazada", "Total"])
        self.assertEqual([[r["label"]] + r["cells"] for r in t["expenses"]["rows"]], [
            ["Commission fee", "-80.00", "-50.00", "-130.00"],
            ["Transaction fee", "-40.00", "-25.00", "-65.00"],
            ["Shipping fee", "-35.00", "-20.00", "-55.00"],
            ["Shipping rebate", "5.00", "5.00", "10.00"],
            ["Total expenses (net)", "-150.00", "-90.00", "-240.00"]])
        self.assertEqual([r["total"] for r in t["expenses"]["rows"]], [False] * 4 + [True])
        self.assertEqual(t["summary"]["columns"], ["", "Shopee", "Lazada", "Whole month"])
        self.assertEqual([[r["label"]] + r["cells"] for r in t["summary"]["rows"]], [
            ["Sales", "1,000.00", "500.00", "1,500.00"],
            ["Profit before fees", "400.00", "180.00", "580.00"],
            ["Margin before fees", "40.00%", "36.00%", "38.67%"],
            ["Total expenses (net)", "-150.00", "-90.00", "-240.00"],
            ["Expenses as % of sales", "15.00%", "18.00%", "16.00%"],
            ["Profit after fees", "250.00", "90.00", "340.00"],
            ["Margin after fees", "25.00%", "18.00%", "22.67%"]])
        self.assertEqual(t["marketing"]["rows"], [])
        self.assertIn("Marketing spend outside AutoCount is not included.", t["marketing"]["text"])
        self.assertEqual([[r["label"]] + r["cells"] for r in t["pace"]["rows"]], [["Target (Shopee + Lazada)", "No target typed yet"], ["Target (Shopee)", "No target typed yet"]])
        self.assertEqual([[r["label"]] + r["cells"] for r in t["brands"]["rows"]], [
            ["ZZ Alpha", "1,010.00", "210.00", "20.79%"], ["ZZ Beta", "400.00", "100.00", "25.00%"], ["ZZ Gamma", "100.00", "40.00", "40.00%"]])
        self.assertEqual([[r["label"]] + r["cells"] for r in t["items"]["rows"]][0], ["ZZA001 ZZ Alpha Test Jacket", "8", "210.00", "20.79%"])
        self.assertEqual([s["text"] for s in v["status"]], ["Final since 10 Nov 2026", "Provisional: Final from 5 Dec 2026 (re-save window)"])
        self.assertFalse(v["allFinal"])

    def test_every_how_line_adds_up_and_names_its_row(self):
        v = self.view()
        n = 0
        for t in v["tables"]:
            for i, h in enumerate(t["how"]):
                check_how(self, h, "%s.how[%d]" % (t["key"], i))
                n += 1
        self.assertGreaterEqual(n, 13)
        exp = {x["key"]: x for x in v["tables"]}["expenses"]["how"][0]
        self.assertIn("Commission fee: total (-80.00) + (-50.00) = -130.00", exp)
        items = {x["key"]: x for x in v["tables"]}["items"]["how"][0]
        self.assertIn("ZZA001: net sales 600.00 + 410.00 = 1,010.00", items)

    def test_row_ids_are_unique_in_every_table(self):
        for t in self.view()["tables"]:
            ids = [r["id"] for r in t["rows"]]
            self.assertEqual(len(ids), len(set(ids)), t["key"])
            for r in t["rows"]:
                self.assertEqual(len(r["cells"]), len(t["columns"]) - 1, t["key"])


class UnmatchedItemTests(ReportCase):
    """#292: AutoCount's Default Item (sales of a product code AutoCount does not know) reads
    "Product not matched in AutoCount". It has no cost, so its margin looks better than it is; a table that lists it
    says so, on screen and in the email and PDF alike."""

    NOTE = " Product not matched in AutoCount = AutoCount's Default Item: the order's product code is not in AutoCount. Its cost is missing, so its margin reads too high."

    def notes(self, view):
        return {t["key"]: t.get("note", "") for t in view["tables"]}

    def test_only_a_table_that_lists_the_unmatched_item_carries_the_note(self):
        plain = self.notes(self.view())
        self.assertFalse([k for k, n in plain.items() if "Product not matched in AutoCount" in n])
        feed = copy.deepcopy(self.main["feed"])
        month = next(m for m in feed["months"] if m["month"] == "2026-10")
        best = max(month["items"], key=lambda i: i["profit_after_fees"])["brand"]
        for row in month["items"] + month["brands"]:
            row["brand"] = "Product not matched in AutoCount" if row["brand"] == best else row["brand"]
        view = self.view(feed=feed)
        notes = self.notes(view)
        self.assertEqual((notes["brands"], notes["items"]), (plain["brands"] + self.NOTE, plain["items"] + self.NOTE))
        self.assertFalse([k for k, n in notes.items() if "Product not matched in AutoCount" in n and k not in ("brands", "items")])
        self.assertIn(self.NOTE.strip(), self.call(fn="email", view=view, opts={})["plain"])


MARGIN_OCT = "Mkp Margin Oct 26 - with totals.xlsx"
EXPENSES_OCT = "Mkp Expenses Oct 26 - with platform.xlsx"


class FinanceWorkbooksTests(ReportCase):
    """#292 row 18 (owner, 22 Dec 2026, INT-AUT292-005): the Marketplace report offers the two monthly workbooks
    for the chosen month. The files are found only by the names the feed records and the paths and sha256 the finance
    folder's latest_manifest.json lists, never by a guessed name; a month without them gets a plain sentence, and the
    month says whether it is Final or Provisional."""

    def feed(self, workbooks=True):
        feed = copy.deepcopy(self.main["feed"])
        if workbooks:
            for m in feed["months"]:
                short = {"2026-10": "Oct 26", "2026-11": "Nov 26"}[m["month"]]
                m["workbooks"] = {"margin": "Mkp Margin %s - with totals.xlsx" % short, "expenses": "Mkp Expenses %s - with platform.xlsx" % short}
        return feed

    def manifest(self, **finance):
        base = {"sales_margin_feed.json": "a" * 64, "2026-10/" + MARGIN_OCT: "B" * 64, "2026-10/" + EXPENSES_OCT: "c" * 64}
        base.update(finance)
        return {"status": "success", "outputs": {"finance": {k: v for k, v in base.items() if v is not None}, "sales": {}}}

    def test_both_files_come_from_the_manifest_paths_with_their_sha256(self):
        out = self.call(fn="workbooks", manifest=self.manifest(), feed=self.feed(), month="2026-10")
        self.assertIsNone(out["missing"])
        self.assertEqual(out["note"], "")
        self.assertEqual(out["files"], [
            {"key": "margin", "title": "Mkp Margin", "name": MARGIN_OCT, "folder": "2026-10", "path": "2026-10/" + MARGIN_OCT, "sha256": "b" * 64},
            {"key": "expenses", "title": "Mkp Expenses", "name": EXPENSES_OCT, "folder": "2026-10", "path": "2026-10/" + EXPENSES_OCT, "sha256": "c" * 64}])
        self.assertEqual(out["label"], "Oct 2026")

    def test_a_provisional_month_says_so_with_each_platform_and_its_reason(self):
        out = self.call(fn="workbooks", manifest=self.manifest(), feed=self.feed(), month="2026-10")
        self.assertFalse(out["final"])
        self.assertEqual(out["statusText"], "Provisional: the figures can still change. Not final yet: Lazada (Final from 5 Dec 2026 (re-save window)).")

    def test_a_final_month_says_final(self):
        feed = self.feed()
        m = [x for x in feed["months"] if x["month"] == "2026-10"][0]
        m["status"]["Lazada"] = dict(m["status"]["Lazada"], state="final", final_since="2026-12-08", reason="Final", reasons=[])
        out = self.call(fn="workbooks", manifest=self.manifest(), feed=feed, month="2026-10")
        self.assertTrue(out["final"])
        self.assertEqual(out["statusText"], "Final: every platform has finished sending the month. A later correction can still change it.")
        self.assertEqual(len(out["files"]), 2)

    def test_a_month_the_manifest_does_not_list_is_not_offered(self):
        cases = {
            "no manifest": None,
            "margin not listed": self.manifest(**{"2026-10/" + MARGIN_OCT: None}),
            "expenses listed without a sha256": self.manifest(**{"2026-10/" + EXPENSES_OCT: "not-a-hash"}),
            "listed in another month's folder": self.manifest(**{"2026-10/" + MARGIN_OCT: None, "2026-11/" + MARGIN_OCT: "d" * 64}),
            "listed at the folder root": self.manifest(**{"2026-10/" + MARGIN_OCT: None, MARGIN_OCT: "d" * 64}),
        }
        for why, manifest in cases.items():
            out = self.call(fn="workbooks", manifest=manifest, feed=self.feed(), month="2026-10")
            self.assertEqual(out["missing"], "not_listed", why)
            self.assertEqual(out["files"], [], why)
            self.assertEqual(out["note"], "The monthly workbooks for Oct 2026 are not in last night's build list (latest_manifest.json), so they are not "
                                          "offered. Press Reload after the next nightly run; tell the owner if this stays.", why)
            self.assertFalse(out["final"], why)
            self.assertTrue(out["statusText"].startswith("Provisional: "), why)

    def test_names_come_only_from_the_feed_never_guessed(self):
        # A feed from before the workbooks field, or one naming something that is not a plain .xlsx file name, gets no
        # file even when the manifest lists the usual names.
        for why, workbooks in (("no field", None), ("a path, not a name", {"margin": "../" + MARGIN_OCT, "expenses": EXPENSES_OCT}),
                               ("not a workbook", {"margin": "sales_margin_feed.json", "expenses": EXPENSES_OCT}),
                               ("one name missing", {"margin": MARGIN_OCT})):
            feed = self.feed(workbooks=False)
            if workbooks is not None:
                [x for x in feed["months"] if x["month"] == "2026-10"][0]["workbooks"] = workbooks
            out = self.call(fn="workbooks", manifest=self.manifest(), feed=feed, month="2026-10")
            self.assertEqual(out["missing"], "not_built", why)
            self.assertEqual(out["files"], [], why)
            self.assertEqual(out["note"], "The sales feed names no monthly workbooks for Oct 2026, so none are offered. "
                                          "Tell the owner if this stays after the next nightly run.", why)

    def test_a_month_with_no_sales_has_no_workbooks(self):
        out = self.call(fn="workbooks", manifest=self.manifest(), feed=self.feed(), month="2026-09")
        self.assertEqual(out["missing"], "no_month")
        self.assertEqual(out["files"], [])
        self.assertEqual(out["note"], "There are no monthly workbooks for Sep 2026: the nightly job writes them only for months with sales in AutoCount.")

    def test_a_bad_month_is_refused(self):
        self.assertEqual(self.error(fn="workbooks", manifest=self.manifest(), feed=self.feed(), month="2026-13"), "month")


class FinanceWorkbooksRealExtractTests(unittest.TestCase):
    """End to end: the real nightly extract (fake source, the real builder as a child process) delivers the finance
    folder; financeWorkbooks over the delivered latest_manifest.json and feed points at files that are in that folder,
    at those paths, with those exact bytes."""

    @classmethod
    def setUpClass(cls):
        import test_autocount_sales_extract as X  # the extract's own fake source and settings
        cls.tmp = Path(tempfile.mkdtemp(prefix="hub_workbooks_"))
        (cls.tmp / "finance").mkdir()
        (cls.tmp / "sales").mkdir()
        settings = X.settings_for(cls.tmp, finance_delivery_root=str(cls.tmp / "finance"), sales_delivery_root=str(cls.tmp / "sales"))
        result = X.run(settings, X.FakeSource())
        assert result["status"] == "success", result
        cls.finance = X.tree(cls.tmp / "finance")
        cls.sha = {k: hashlib.sha256(v).hexdigest() for k, v in cls.finance.items()}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_every_month_points_at_the_delivered_files(self):
        manifest = json.loads(self.finance["latest_manifest.json"])
        feed = json.loads(self.finance["sales_margin_feed.json"])
        months = [m["month"] for m in feed["months"]]
        self.assertEqual(months, ["2026-10", "2026-11"])
        out = run_node([{"fn": "workbooks", "manifest": manifest, "feed": feed, "month": ym} for ym in months])
        for ym, o in zip(months, out):
            self.assertNotIn("error", o, ym)
            self.assertIsNone(o["missing"], ym)
            self.assertEqual([f["key"] for f in o["files"]], ["margin", "expenses"], ym)
            for f in o["files"]:
                self.assertIn(f["path"], self.finance, ym)
                self.assertEqual(f["sha256"], self.sha[f["path"]], ym)
                self.assertEqual(f["path"], f["folder"] + "/" + f["name"])
                self.assertTrue(f["name"].startswith(f["title"] + " "), f["name"])
        self.assertEqual(out[0]["files"][0]["name"], MARGIN_OCT)
        self.assertEqual(out[0]["files"][1]["name"], EXPENSES_OCT)


class SnapshotTests(ReportCase):
    def test_saved_copy_reads_back_the_same(self):
        v = self.view()
        snap = self.call(fn="snapshot", view=v, meta=SAVED)
        self.assertEqual((snap["schema"], snap["version"], snap["month"], snap["savedAt"]), ("xb.hub.sent_report", 1, "2026-10", SAVED["savedAt"]))
        self.assertEqual(cells_of(snap), cells_of(v))
        # Stored as JSON and read back: unchanged, and no difference from the figures it was made from.
        back = self.call(fn="parse", doc=json.loads(json.dumps(snap)), month="2026-10")
        self.assertEqual(back, snap)
        d = self.call(fn="diff", sent=back, now=v)
        self.assertTrue(d["diff"]["same"])
        self.assertEqual(d["said"], {"same": True, "namesOnly": False, "main": [], "more": []})

    def test_a_save_needs_a_time(self):
        v = self.view()
        self.assertEqual(self.error(fn="snapshot", view=v, meta={"savedAt": ""}), "snapshot_shape")
        self.assertEqual(self.error(fn="snapshot", view={"tables": []}, meta=SAVED), "snapshot_shape")

    def test_a_damaged_or_foreign_copy_is_refused(self):
        snap = self.call(fn="snapshot", view=self.view(), meta=SAVED)
        bad = []
        d = copy.deepcopy(snap); d["schema"] = "other"; bad.append(("snapshot_shape", d, "2026-10"))
        bad.append(("snapshot_shape", copy.deepcopy(snap), "2026-11"))  # stored under another month
        d = copy.deepcopy(snap); d["tables"][0]["rows"][0]["cells"].pop(); bad.append(("snapshot_shape", d, "2026-10"))
        d = copy.deepcopy(snap); d["tables"][0]["rows"][0]["cells"][0] = 12.5; bad.append(("snapshot_shape", d, "2026-10"))
        d = copy.deepcopy(snap); d["tables"][0]["rows"][1]["id"] = d["tables"][0]["rows"][0]["id"]; bad.append(("snapshot_shape", d, "2026-10"))
        d = copy.deepcopy(snap); d["tables"][1]["key"] = "expenses"; bad.append(("snapshot_shape", d, "2026-10"))
        d = copy.deepcopy(snap); d["title"] = "x" * 5000; bad.append(("snapshot_shape", d, "2026-10"))
        d = copy.deepcopy(snap); d["status"][0]["state"] = "maybe"; bad.append(("snapshot_shape", d, "2026-10"))
        d = copy.deepcopy(snap); d["version"] = 2; bad.append(("snapshot_version", d, "2026-10"))
        bad.append(("snapshot_shape", None, "2026-10"))
        for code, doc, month in bad:
            self.assertEqual(self.error(fn="parse", doc=doc, month=month), code)


class DiffTests(ReportCase):
    def restated_feed(self):
        """October with a late Lazada commission line: 1.00 more cost, as a re-saved settlement file would bring.
        Every total the feed checks is moved with it, so the feed still adds up."""
        f = copy.deepcopy(self.main["feed"])
        m = f["months"][0]
        line = [x for x in m["fee_items"] if x["name"] == "Commission fee"][0]
        line["by_platform"]["Lazada"] = round(line["by_platform"]["Lazada"] - 1.0, 2)
        line["total"] = round(line["total"] - 1.0, 2)
        lz = m["platforms"]["Lazada"]
        lz["fees"] = round(lz["fees"] - 1.0, 2)
        lz["profit_after_fees"] = round(lz["profit_after_fees"] - 1.0, 2)
        m["whole"]["fees"] = round(m["whole"]["fees"] - 1.0, 2)
        m["whole"]["profit_after_fees"] = round(m["whole"]["profit_after_fees"] - 1.0, 2)
        return f

    def test_a_restated_month_lists_every_changed_cell(self):
        sent = self.call(fn="snapshot", view=self.view(), meta=SAVED)
        now = self.call(fn="view", itemDays=self.restated_item_days(), feed=self.restated_feed(), month="2026-10")
        d = self.call(fn="diff", sent=sent, now=now)
        got = [(c["table"], c["id"], c["column"], c["sent"], c["now"]) for c in d["diff"]["cells"]]
        self.assertEqual(got, [
            ("expenses", "Commission fee", "Lazada", "-50.00", "-51.00"),
            ("expenses", "Commission fee", "Total", "-130.00", "-131.00"),
            ("expenses", "total", "Lazada", "-90.00", "-91.00"),
            ("expenses", "total", "Total", "-240.00", "-241.00"),
            ("summary", "expenses", "Lazada", "-90.00", "-91.00"),
            ("summary", "expenses", "Whole month", "-240.00", "-241.00"),
            ("summary", "expenses_pct", "Lazada", "18.00%", "18.20%"),
            ("summary", "expenses_pct", "Whole month", "16.00%", "16.07%"),
            ("summary", "profit_after_fees", "Lazada", "90.00", "89.00"),
            ("summary", "profit_after_fees", "Whole month", "340.00", "339.00"),
            ("summary", "margin_after_fees", "Lazada", "18.00%", "17.80%"),
            ("summary", "margin_after_fees", "Whole month", "22.67%", "22.60%"),
        ])
        self.assertFalse(d["diff"]["same"])
        # In plain words: the whole month first, the rest as smaller changes; every changed cell is said once.
        self.assertEqual(d["said"]["main"], ["Platform fees together changed from -240.00 to -241.00.", "Platform fees, % of sales changed from 16.00% to 16.07%.",
                                             "Profit after fees changed from 340.00 to 339.00.", "Margin after fees changed from 22.67% to 22.60%."])
        self.assertIn("Platform fees, Commission fee, Lazada changed from -50.00 to -51.00.", d["said"]["more"])
        self.assertEqual(len(d["said"]["main"]) + len(d["said"]["more"]), 12)

    def restated_item_days(self):
        # The per-item file carries the same extra cost on no item, so the two files still agree to the cent.
        d = copy.deepcopy(self.main["item_days"])
        rows = d["unallocated"]
        fields = d["unallocated_fields"]
        idx = {k: i for i, k in enumerate(fields)}
        names = [c if isinstance(c, str) else c.get("name") for c in d["channels"]]
        mk = names.index("marketplace")
        hit = [r for r in rows if r[idx["channel"]] == mk and r[idx["month"]] == "2026-10"]
        self.assertTrue(hit, "fixture has an October marketplace line on no item")
        hit[0][idx["fees"]] -= 100
        return d

    def test_rows_that_come_and_go_are_listed(self):
        sent = self.call(fn="snapshot", view=self.view(), meta=SAVED)
        now = copy.deepcopy(sent)
        brands = [t for t in now["tables"] if t["key"] == "brands"][0]
        brands["rows"][2] = {"id": "ZZ Delta", "label": "ZZ Delta", "cells": ["90.00", "45.00", "50.00%"], "total": False}
        now["tables"] = [t for t in now["tables"] if t["key"] != "pace"]
        d = self.call(fn="diff", sent=sent, now=now)
        self.assertEqual([(r["table"], r["label"]) for r in d["diff"]["addedRows"]], [("brands", "ZZ Delta")])
        self.assertEqual([(r["table"], r["label"]) for r in d["diff"]["removedRows"]], [("brands", "ZZ Gamma")])
        self.assertEqual([(t["table"], t["change"]) for t in d["diff"]["tables"]], [("pace", "only in the earlier version")])
        self.assertEqual(d["said"]["more"][:2], ["ZZ Delta came into the top brands.", "ZZ Gamma left the top brands."])

    def test_no_target_in_other_words_is_not_a_change(self):
        """#292 row 183: a month without a target must not be kept again just because the page says it in new words."""
        old = self.call(fn="snapshot", view=self.view(), meta=SAVED)
        pace = [t for t in old["tables"] if t["key"] == "pace"][0]
        pace["title"] = "3. Budget and target pace"
        for row, label, cell in zip(pace["rows"], ("Budget", "Target (Shopee)"), ("No budget loaded yet", "No target loaded yet")):
            row["label"], row["cells"] = label, [cell]
        d = self.call(fn="diff", sent=old, now=self.view())
        self.assertTrue(d["diff"]["same"], d)
        self.assertIsNone(self.call(fn="keep", list=[{"id": "2026-10_2026-11-01-0900", "byHand": False, "view": old}], now=self.view(), meta=dict(SAVED, dataAsOf="2026-12-31T19:00:00+08:00")))
        typed = self.view()
        [t for t in typed["tables"] if t["key"] == "pace"][0]["rows"][0]["cells"] = ["Not shown: no target typed for Shopee + Lazada in Dec 2026."]
        self.assertEqual([c["table"] for c in self.call(fn="diff", sent=old, now=typed)["diff"]["cells"]], ["pace"], "a target that is typed is a change")

    def test_a_name_written_another_way_is_not_a_changed_figure(self):
        sent = self.call(fn="snapshot", view=self.view(), meta=SAVED)
        now = copy.deepcopy(sent)
        row = [t for t in now["tables"] if t["key"] == "brands"][0]["rows"][2]
        row["id"] = row["label"] = "ZZ GAMMA"
        said = self.call(fn="diff", sent=sent, now=now)["said"]
        self.assertEqual((said["same"], said["namesOnly"], said["more"]), (False, True, []))
        self.assertEqual(said["main"], ["One name is written another way: ZZ Gamma is now ZZ GAMMA. No figure changed."])

    def test_another_item_with_the_same_figures_is_not_a_new_name(self):
        sent = self.call(fn="snapshot", view=self.view(), meta=SAVED)
        for key, name, label in (("items", "ZZH777", "ZZH777 ZZ Hotel Test Lamp"), ("brands", "ZZ Hotel", "ZZ Hotel")):
            now = copy.deepcopy(sent)
            row = [t for t in now["tables"] if t["key"] == key][0]["rows"][2]
            old, row["id"], row["label"] = row["label"], name, label
            said = self.call(fn="diff", sent=sent, now=now)["said"]
            self.assertEqual((said["same"], said["namesOnly"], said["main"]), (False, False, []), key)
            self.assertEqual(said["more"], ["%s came into the top %s." % (label, key), "%s left the top %s." % (old, key)])


class VersionTests(ReportCase):
    """Owner, 24 Dec 2026 (INT-AUT292-028): no "Save as sent"; the latest version keeps itself when anything changes."""

    NEW = {"savedAt": "2026-12-20T09:00:00+08:00", "dataAsOf": "2026-12-20T02:40:00", "builtAt": "2026-12-20T02:52:00+08:00"}

    def setUp(self):
        self.now = self.view()
        self.old = {"id": "2026-10", "byHand": True, "view": self.call(fn="snapshot", view=self.now, meta=SAVED)}
        self.changed = copy.deepcopy(self.now)
        [t for t in self.changed["tables"] if t["key"] == "summary"][0]["rows"][0]["cells"][2] = "1,501.00"

    def keep(self, lst, now, **meta):
        return run_node([{"fn": "keep", "list": lst, "now": now, "meta": dict(self.NEW, **meta)}])[0]

    def test_the_first_and_every_changed_version_is_kept_and_reads_back(self):
        for lst in ([], [self.old]):
            got = self.keep(lst, self.changed)
            self.assertEqual(got["id"], "2026-10_2026-12-20-0240")
            read = self.call(fn="read", docs=[{"id": got["id"], "data": got["doc"]}])
            self.assertEqual(read["bad"], {})
            self.assertEqual([(v["id"], v["byHand"], cells_of(v["view"])) for v in read["vers"]["2026-10"]], [(got["id"], False, cells_of(self.changed))])

    def test_nothing_is_kept_when_nothing_changed_or_the_data_is_not_newer(self):
        self.assertIsNone(self.keep([self.old], self.now))
        self.assertIsNone(self.keep([self.old], self.changed, dataAsOf=SAVED["dataAsOf"]), "the same data is kept once")
        self.assertIsNone(self.keep([self.old], self.changed, dataAsOf="2026-12-01T02:40:00"), "an older file never makes a version")
        self.assertIsNone(self.keep([], self.now, dataAsOf=""), "no as-of time, no version")
        first = self.keep([], self.now)
        self.assertIsNone(self.keep([{"id": first["id"], "byHand": False, "view": first["doc"]}], self.changed), "a kept version is never written over")

    def test_a_version_of_the_same_minute_is_not_stored_twice(self):
        first = self.keep([], self.now)
        kept = {"id": first["id"], "byHand": False, "view": first["doc"]}
        self.assertIsNone(self.keep([kept], self.changed, dataAsOf="2026-12-20T02:40:30"), "its id is taken: a kept version is never written over")
        self.assertEqual(self.keep([kept], self.changed, dataAsOf="2026-12-20T02:41:00")["id"], "2026-10_2026-12-20-0241")

    def keeper(self, *steps, **job):
        return run_keeper(now={"2026-10": self.now, "2026-11": self.view(month="2026-11")}, meta=self.NEW, steps=steps, **job)

    def test_a_failed_save_stays_named_until_that_month_is_stored(self):
        # November is refused; October's own save starts another run, which must not clear November's failure.
        a = self.keeper("load", "event", "event", fail=["2026-11"])
        self.assertEqual([(x["failed"], x["kept"]) for x in a], [({"2026-11": "quota_exceeded"}, ["2026-10"])] * 3)
        self.assertEqual(a[-1]["puts"], 2, "a store that refuses is asked once for each load")
        # October is refused: November is still stored, and its event does not clear October's failure.
        b = self.keeper("load", "event", fail=["2026-10"])
        self.assertEqual([(x["failed"], x["kept"]) for x in b], [({"2026-10": "quota_exceeded"}, ["2026-11"])] * 2)
        both = self.keeper("load", "event", fail=["2026-10", "has 2026-11"])[-1]
        self.assertEqual((both["failed"], both["kept"]), ({"2026-10": "quota_exceeded", "2026-11": "quota_exceeded"}, []))
        self.assertEqual(both["drawn"][-1], both["failed"], "the page is told")

    def test_reload_tries_again_and_a_month_stored_elsewhere_is_no_longer_named(self):
        r = self.keeper("load", "mend", "event", "reload", fail=["2026-10"])
        self.assertEqual([x["failed"] for x in r], [{"2026-10": "quota_exceeded"}] * 3 + [{}])
        self.assertEqual(r[-1]["kept"], ["2026-10", "2026-11"])
        again = self.keeper("load", "reload", fail=["2026-10"])
        self.assertEqual([x["failed"] for x in again], [{"2026-10": "quota_exceeded"}] * 2)
        other = self.keeper("load", "elsewhere", fail=["2026-10"])
        self.assertEqual([x["failed"] for x in other], [{"2026-10": "quota_exceeded"}, {}])

    def test_reload_during_a_save_starts_afresh(self):
        r = self.keeper("load", "reload", "release", slow="2026-10")
        self.assertEqual((r[-1]["failed"], r[-1]["kept"]), ({}, ["2026-10", "2026-11"]), "the old save's failure is not the new load's")
        self.assertEqual(r[-1]["drawn"], [], "and is never shown")

    def test_a_month_whose_versions_cannot_be_read_is_left_alone(self):
        r = self.keeper("load", unreadable="2026-10")[-1]
        self.assertEqual((r["failed"], r["kept"]), ({}, ["2026-11"]))

    def test_the_page_names_every_month_not_kept(self):
        h = self.screen(notKept={"2026-11": "quota_exceeded"})
        self.assertIn("The latest figures of Nov 2026 could not be kept as a version. The report itself is not affected. Press Reload to try again. Reference: REF-keep_quota_exceeded.", h)
        self.assertIn("The latest figures of Oct 2026 and Nov 2026 could not", self.screen(notKept={"2026-11": "a", "2026-10": "b"}))
        self.assertNotIn("could not be kept", self.screen(notKept={}))

    def test_names_and_words_from_the_data_stay_words(self):
        bad = '<img src=x onerror=1>"&'
        v = copy.deepcopy(self.now)
        for t in v["tables"]:
            t["note"] = t["title"] = bad
            t["columns"] = [bad] * len(t["columns"])
            for r in t["rows"]:
                r["label"], r["cells"] = bad, [bad] * len(r["cells"])
        v["status"][0]["text"], v["status"][0]["platform"], v["title"], v["unit"] = bad, bad, bad, bad
        after = {"same": False, "main": [bad], "more": [bad]}
        h = self.screen(view=v, list=[{"id": bad, "byHand": True, "view": dict(self.old["view"]), "after": after}], message=bad)
        self.assertNotIn("<img", h)
        self.assertGreater(h.count("&lt;img src=x onerror=1&gt;&quot;&amp;"), 40)

    def test_a_damaged_or_foreign_document_is_named_and_not_drawn(self):
        got = self.call(fn="read", docs=[{"id": "2026-10", "data": {"schema": "other"}}, {"id": "note", "data": {}}, {"id": "2026-11_2026-12-20", "data": {}}])
        self.assertEqual(got, {"vers": {"2026-10": []}, "bad": {"2026-10": "snapshot_shape"}})

    def screen(self, **r):
        base = {"view": self.now, "old": None, "list": [], "asOf": "2026-12-20T02:40:00", "moved": {}, "ready": True, "canRead": True, "trouble": "", "open": True, "all": False}
        return self.call(fn="screen", r=dict(base, **r))

    def many(self, n):
        lst = []
        for i in range(n):
            v = copy.deepcopy(self.old["view"])
            v["savedAt"] = "2026-12-%02dT10:15:00+08:00" % (i + 1)
            lst.append({"id": "2026-10_2026-12-%02d-1015" % (i + 1), "byHand": False, "view": v})
        return lst

    def test_the_screen_shows_the_latest_and_lists_the_versions_newest_first(self):
        lst = self.call(fn="versions", list=[self.old] + self.many(2), now=self.changed)
        self.assertEqual([v["id"] for v in lst], ["2026-10", "2026-10_2026-12-02-1015", "2026-10_2026-12-01-1015"])
        h = self.screen(view=self.changed, list=lst)
        self.assertIn("Earlier versions (3)", h)
        self.assertIn("<li>Sales changed from 1,500.00 to 1,501.00.</li>", h)
        self.assertIn("The same as 2026-12-02", h)
        self.assertIn("saved by hand", h)
        self.assertNotRegex(h, r"(?i)save as|as sent|undefined|NaN")
        old = self.screen(view=lst[0]["view"], old=lst[0], list=lst)
        self.assertIn("You are reading the version of 2026-12-11, not the latest figures.", old)
        self.assertIn("Shown below", old)

    def test_a_long_list_is_cut_and_a_day_with_two_versions_shows_the_time(self):
        lst = self.many(12)
        lst[0]["view"]["savedAt"] = "2026-12-12T08:00:00+08:00"
        got = self.call(fn="versions", list=lst, now=self.now)
        h = self.screen(list=got)
        self.assertEqual(h.count("data-ver="), 10)
        self.assertIn("Show all 12 versions", h)
        self.assertIn("2026-12-12 08:00", h)
        self.assertEqual(self.screen(list=got, all=True).count("data-ver="), 12)

    def test_trouble_and_viewers_get_a_plain_line(self):
        self.assertIn("Earlier versions could not be read, so no new one is kept either. The figures below are not affected. Reference: REF-db_late.", self.screen(trouble="db_late"))
        self.assertIn("kept for the Hub's owner only", self.screen(canRead=False))
        self.assertIn("No earlier version of Oct 2026 is kept yet.", self.screen())

    def test_file_names_say_which_version(self):
        self.assertEqual(self.call(fn="file", r={"view": self.now, "old": None, "list": []}, ext="pdf"), "Esales report Oct 2026.pdf")
        self.assertEqual(self.call(fn="file", r={"view": self.now, "old": self.old, "list": [self.old]}, ext="xlsx"), "Esales report Oct 2026 (version of 2026-12-11).xlsx")


class EmailTests(ReportCase):
    def test_copy_keeps_every_figure_in_tables_and_escapes_names(self):
        v = self.view()
        v["tables"][4]["rows"][0]["label"] = "<script>alert(1)</script> & Co"
        laid = self.call(fn="layout", view=v, forFile=True)
        e = self.call(fn="email", view=v, opts={"heading": "AutoCount sales as of 11 Dec 2026"})
        html, plain = e["html"], e["plain"]
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; Co", html)
        # Nothing was supplied for marketing or pace, so a file or an email leaves those two tables out and says why.
        self.assertEqual([t["key"] for t in laid["tables"]], ["summary", "hundred", "before", "expenses", "brands", "items"])
        self.assertIn("Marketing spend outside AutoCount is not included.", plain)
        self.assertEqual(html.count("<thead>"), 6)
        # Every figure, in order, in both the HTML and the plain copy.
        pos_h = pos_p = 0
        for s in cells_of(laid):
            at_h = html.find(s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"), pos_h)
            at_p = plain.find(s, pos_p)
            self.assertGreaterEqual(min(at_h, at_p), 0, "missing %r" % s)
            pos_h, pos_p = at_h, at_p
        self.assertIn("Commission fee\t80.00\t50.00\t130.00", plain)
        self.assertIn("AutoCount sales as of 11 Dec 2026", plain)
        self.assertNotRegex(html, r"<style|class=|<script|https?:", "mail apps drop these on paste")

    def test_each_platform_says_final_or_provisional_as_it_is(self):
        v = self.view()
        self.assertEqual([s["state"] for s in v["status"]], ["final", "provisional"])
        html = self.call(fn="email", view=v, opts={"heading": "x"})["html"]
        self.assertEqual(re.findall(r">(FINAL|PROVISIONAL|NOT IN YET)</span> (Shopee|Lazada|Marketing)", html), [("NOT IN YET", "Marketing"), ("FINAL", "Shopee"), ("PROVISIONAL", "Lazada")])
        sub = self.call(fn="book", view=v, opts={"heading": "x"})["sheets"][0]["sub"]
        self.assertEqual([tuple(re.split(r"[:,] ?", s)[:2]) for s in sub[1:4]], [("Not in yet", "Marketing"), ("Final", "Shopee"), ("Provisional", "Lazada")])

    def test_the_answer_comes_first_and_the_old_numbers_are_gone(self):
        laid = self.call(fn="layout", view=self.view(), forFile=False)
        self.assertEqual([t["title"] for t in laid["tables"]], ["Profit before fees", "Platform fees", "Marketing", "Top 3 brands by profit after fees",
                                                                    "Top 3 items by profit after fees", "Sales targets"], "the lines behind the boxes, then the lists")

    def test_copy_uses_brand_colours_only(self):
        html = self.call(fn="email", view=self.view(), opts={"heading": "x"})["html"]
        used = {h.lower() for h in re.findall(r"#[0-9a-fA-F]{6}(?![0-9a-fA-F])", html)}
        self.assertTrue(used, "no colours found")
        self.assertEqual(used - BRAND_HEX, set())
        self.assertNotRegex(html, r"#[0-9a-fA-F]{3}(?![0-9a-fA-F])|rgb\(")


class ExcelTests(ReportCase):
    def test_one_sheet_for_each_table_with_real_numbers_equal_to_the_report(self):
        v = self.view()
        book = self.call(fn="book", view=v, opts={"heading": "x"})
        self.assertEqual([s["name"] for s in book["sheets"]], ["Profit", "S$100 of sales", "Sales and cost", "Platform fees", "Top brands", "Top items", "How it is worked out"])
        laid = self.call(fn="layout", view=v, forFile=True)
        for t, s in zip([t for t in laid["tables"] if t["rows"]], book["sheets"]):
            for row, cells in zip(t["rows"], s["rows"]):
                self.assertEqual(len(cells), len(s["columns"]))
                for text, c in zip(row["cells"][::-1], cells[::-1]):
                    if text == "not in yet":
                        self.assertEqual((c["t"], c["v"]), ("s", text), "words stay words, never 0")
                        continue
                    self.assertEqual(c["t"], "n", text)
                    want = float(text.replace(",", "").rstrip("%")) / (100 if text.endswith("%") else 1)
                    self.assertAlmostEqual(c["v"], want, places=9)
            self.assertEqual(s["totals"], [r["total"] for r in t["rows"]], "a total row looks like one")
        self.assertEqual(book["sheets"][0]["totals"].count(True), 2)
        self.assertEqual(book["sheets"][3]["totals"], [False] * 4 + [True])
        self.assertEqual([c["v"] for c in book["sheets"][5]["rows"][0][:2]], ["ZZA001", "ZZ Alpha Test Jacket"], "code and name stand apart")
        self.assertEqual(len(book["sheets"][-1]["rows"]), sum(len(t["how"]) for t in laid["tables"]) + len(laid["notes"]))


class PdfTests(ReportCase):
    """The page hands the PDF the report as it is laid out for a file, never the raw one."""

    def pdf(self, view, **opts):
        return self.call(fn="pdf", view=view, opts=opts)

    def laid(self, change=lambda v: None):
        v = self.view()
        change(v)
        return self.call(fn="layout", view=v, forFile=True)

    def test_text_and_rules_use_brand_colours_only(self):
        pdf = self.pdf(self.laid(), heading="x")["pdf"]
        used = set(re.findall(r"(\d*\.?\d+) (\d*\.?\d+) (\d*\.?\d+) (?:rg|RG)(?![A-Za-z])", pdf))
        self.assertTrue(used, "no colours found")
        for c in used:
            rgb = tuple(float(x) for x in c)
            self.assertTrue(any(max(abs(a - b) for a, b in zip(rgb, br)) <= 0.006 for br in brand_rgb()),
                            "PDF colour %s is not a brand colour" % " ".join(c))

    def test_a_valid_file_with_every_figure_in_order(self):
        v = self.laid()
        out = self.pdf(v, heading="Current figures", made="Made 11 Dec 2026, 10:20 SGT from XB Performance Hub")
        pdf = out["pdf"]
        self.assertTrue(pdf.startswith("%PDF-1.4\n"))
        self.assertTrue(pdf.endswith("%%EOF\n"))
        self.assertTrue(all(ord(c) < 128 for c in pdf), "the file is plain ASCII")
        # Cross-reference table: every offset points at its object, and startxref at the table.
        start = int(re.search(r"startxref\n(\d+)\n", pdf).group(1))
        self.assertTrue(pdf[start:].startswith("xref\n"))
        offsets = re.findall(r"^(\d{10}) 00000 n $", pdf[start:], re.M)
        for n, off in enumerate(offsets, start=1):
            self.assertTrue(pdf[int(off):].startswith("%d 0 obj\n" % n), "object %d" % n)
        for m in re.finditer(r"<< /Length (\d+) >>\nstream\n", pdf):
            body = pdf[m.end():m.end() + int(m.group(1))]
            self.assertTrue(pdf[m.end() + int(m.group(1)):].startswith("endstream"))
            self.assertTrue(body.endswith("\n"))
        self.assertEqual(len(re.findall(r"/Type /Page ", pdf)), out["pages"])
        texts = [t[5] for t in pdf_texts(pdf)]
        pos = 0
        for s in [v["title"]] + cells_of(v):
            found = [i for i in range(pos, len(texts)) if texts[i] == s or (len(s) > 40 and texts[i] and s.startswith(texts[i]))]
            self.assertTrue(found, "PDF misses %r" % s)
            pos = found[0]
        self.assertIn("Page 1 of %d" % out["pages"], " ".join(texts))
        self.assertEqual(out["replaced"], 0)

    def test_numbers_line_up_on_the_right(self):
        v = self.laid()
        texts = pdf_texts(self.pdf(v)["pdf"])
        summary = v["tables"][0]
        self.assertEqual(summary["key"], "summary")
        figs = set(c for r in summary["rows"] for c in r["cells"] if c)
        names = [t[5] for t in texts]
        a, b = names.index(summary["title"]), names.index(v["tables"][1]["title"])
        drawn = [t for t in texts[a:b] if t[5] in figs]
        self.assertEqual(len(drawn), sum(bool(c) for r in summary["rows"] for c in r["cells"]))
        self.assertGreater(len(drawn), 20)
        widths = self.call(fn="widths", items=[{"text": t[5], "bold": t[1] == "F2", "size": t[2]} for t in drawn])
        rights = sorted(set(round(t[3] + w, 1) for t, w in zip(drawn, widths)))
        self.assertEqual(len(rights), 3, "three right edges: Shopee, Lazada, Total (%s)" % rights)

    def test_a_long_report_runs_onto_more_pages_with_the_header_again(self):
        items = lambda v: [t for t in v["tables"] if t["key"] == "items"][0]  # noqa: E731
        v = self.laid(lambda v: items(v).update(rows=[{"id": "ZZ%03d" % i, "label": "ZZ%03d Fake item %d" % (i, i), "cells": [str(i), "1.00", "1.00%"], "total": False} for i in range(120)]))
        out = self.pdf(v)
        self.assertGreaterEqual(out["pages"], 3)
        texts = pdf_texts(out["pdf"])
        heads = [t for t in texts if t[5] == "Profit after fees" and t[1] == "F2"]
        self.assertGreaterEqual(len(heads), 3, "the items header repeats on each new page")
        self.assertTrue(all(t[4] >= 52 for t in texts if not t[5].startswith("Page ")), "nothing drawn in the bottom margin")

    def test_characters_outside_the_pdf_fonts_print_as_a_question_mark_and_say_so(self):
        out = self.pdf(self.laid(lambda v: [t for t in v["tables"] if t["key"] == "brands"][0]["rows"][0].update(label="ZZ 山 Alpha (Café)")))
        texts = [t[5] for t in pdf_texts(out["pdf"])]
        self.assertEqual(out["replaced"], 1)
        self.assertIn("ZZ ? Alpha (Café)", texts)
        self.assertTrue(any("print as \"?\"" in t for t in texts))


if __name__ == "__main__":
    unittest.main()
