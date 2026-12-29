"""The Hub's fee lines explain themselves, the marketing costs stand beside the fees, and every source is named by its file (#292 rows
218 and 220, INT-AUT292-055 and 056).

hub_fees.js holds the one name and the one plain line of every fee. hub_marketing.js reads the rows of the marketing costs and
draws them by month. hub_metrics.js puts both into the Marketplace report, which the screen, the email copy, the PDF, the Excel
file and the kept versions all print. Node runs the real modules on made-up figures; one test opens the page in headless Chrome.

tests/fixtures/hub_reports_kept_before_new_names.fake.fixture holds versions as the code before this change kept them. They prove
that no figure moved by a cent and that an old version still opens and compares.
"""

import copy
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from tests import test_hub_figures as figures, test_hub_report as report  # noqa: E402
from tests.test_ap_approval_page import chrome_cmd  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
KEPT = json.loads((FIX / "hub_reports_kept_before_new_names.fake.fixture").read_text(encoding="utf-8"))
ROWS = json.loads((FIX / "marketing_costs.fake.fixture").read_text(encoding="utf-8"))
SHOP, LAZ = "Shopee", "Lazada"
NAMES = {"Commission": "Platform commission", "Payment": "Payment processing", "Programme": "Voucher and free shipping fees", "Shipping": "Shipping we paid",
         "Affiliate": "Affiliate commission", "Other": "Corrections and small fees", "New orders, fees not split yet": "Fees not split yet"}
META = {"savedAt": "2026-12-29T03:00:00.000Z", "dataAsOf": "2026-12-29T02:40:00", "builtAt": "2026-12-29T02:41:00"}
NODE = r"""
const D = process.argv[1], hub = (n) => require(D + '/hub/' + n + '.js'), HM = hub('hub_metrics'), MK = hub('hub_marketing'), FE = hub('hub_fees'), RO = hub('hub_report_out'), RV = hub('hub_report_view'), P = hub('hub_pdf'), HW = hub('hub_words');
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const screen = RV.make({ esc, howBox: (l) => '<details class="how"><summary>How this is worked out</summary>' + l.map(esc).join('<br>') + '</details>', dayOf: (i) => i.slice(0, 10), timeOf: (i) => i, refCode: (c) => 'REF-' + c });
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => process.stdout.write(JSON.stringify(JSON.parse(s).map((c) => {
  try {
    const supplied = () => c.rows ? { marketing: MK.toSupplied(MK.read(c.rows)) } : c.waiting ? { marketing: MK.waiting(c.waiting) } : null;
    const view = () => HM.reportTables(HM.monthlyReport(HM.parseMarginFeed(c.feed), c.month, { supplied: supplied() }));
    switch (c.fn) {
      case 'fees': return FE.KINDS;
      case 'line': return FE.line(c.id);
      case 'read': return MK.read(c.rows);
      case 'report': return HM.monthlyReport(HM.parseMarginFeed(c.feed), c.month, { supplied: supplied() });
      case 'view': return view();
      case 'keep': return RV.toKeep(c.list.map((x) => ({ id: x.id, byHand: false, view: HM.parseSnapshot(x.doc, x.doc.month) })), c.now, c.meta);
      case 'words': return [HW.common, HW.tables, HW.GUIDES];
      case 'kept': return HM.parseSnapshot(c.doc, c.doc.month);
      case 'changes': return RO.changes(HM.parseSnapshot(c.old, c.old.month), c.now);
      case 'layout': return RO.layout(c.view, c.file);
      case 'email': return RO.email(RO.layout(c.view, true), { heading: 'x' });
      case 'book': return RO.book(RO.layout(c.view, true), { heading: 'x' });
      case 'pdf': return Buffer.from(P.reportPdf(RO.layout(c.view, true), { heading: 'x' }).bytes).toString('latin1');
      case 'months': return MK.monthsHtml(supplied().marketing, c.months, c.month, esc);
      case 'screen': return screen.html({ view: c.view || view(), old: c.old || null, list: c.old ? [c.old] : [], asOf: '2026-12-29', ready: true, canRead: true, trouble: '', costs: c.rows ? { marketing: supplied().marketing, months: c.months } : null });
    }
  } catch (e) { return { error: e.code || String(e.stack), message: String(e.message), rows: e.rows }; }
}))));
"""


def node(*calls):
    p = subprocess.run(["node", "-e", NODE, str(ROOT / "dashboards").replace("\\", "/")], input=json.dumps(calls), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


def one(**call):
    got = node(call)[0]
    if isinstance(got, dict) and "error" in got:
        raise AssertionError(got)
    return got


def table(view, key):
    return next(t for t in view["tables"] if t["key"] == key)


def cells(t):
    return {r["label"]: r["cells"] for r in t["rows"]}


def cents(text):
    return round(float(text.replace(",", "")) * 100)


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = figures.Files()
        raw = cls.files.get(*[{"fn": "raw", "month": m} for m in figures.MONTHS])
        cls.feed = dict(cls.files.feed, months=raw)
        cls.old = figures.Files().get(*[{"fn": "report", "month": m} for m in figures.MONTHS])
        fx = report.load_fixture()["main"]
        cls.autocount = fx["feed"]

    def view(self, month="2026-10", rows=ROWS, **more):
        return one(fn="view", feed=self.feed, month=month, rows=rows, **more)


class FeeLines(Case):
    def test_every_line_has_a_name_and_one_plain_line(self):
        kinds = one(fn="fees")
        self.assertEqual({k["id"]: k["name"] for k in kinds.values()}, NAMES)
        self.assertEqual(len({k["name"] for k in kinds.values()}), len(kinds), "no two fees share a name")
        for k in kinds.values():
            self.assertTrue(20 < len(k["says"]) <= 110 and k["says"].endswith("."), k)
            self.assertNotRegex(k["name"] + k["says"], r"(?i)programme|SPA|AMS", "the word is Lazada's marketing fee alone")

    def test_the_report_shows_the_new_names_and_what_they_are(self):
        t = table(self.view("2026-09"), "expenses")
        self.assertEqual({r["id"]: r["label"] for r in t["rows"] if not r["total"]}, {k: v for k, v in NAMES.items() if k in ("Commission", "Payment", "Programme", "Shipping", "Affiliate")})
        self.assertTrue(all(r["says"] for r in t["rows"] if not r["total"]))
        self.assertIn("A plus is money back", t["note"])

    def test_orders_without_a_payout_report_are_one_named_line(self):
        fx = figures.Files()
        fx.invoice(SHOP, "LATE-ONE", "IV-LATE-ONE", "2026-10-20", [["CAP-ONE", "Made-up Cap", 1, 60.0, 20.0, -6.0, -9.0, 0]])
        t = table(fx.get({"fn": "report", "month": "2026-10"})[0], "expenses")
        row = next(r for r in t["rows"] if r["id"] == "New orders, fees not split yet")
        self.assertEqual((row["label"], row["cells"]), ("Fees not split yet", ["-9.00", "0.00", "-9.00"]))
        self.assertIn("payout report", row["says"])

    def test_autocounts_own_names_say_whose_they_are(self):
        t = table(one(fn="view", feed=self.autocount, month="2026-10"), "expenses")
        self.assertEqual([r["label"] for r in t["rows"]], ["Commission fee", "Transaction fee", "Shipping fee", "Shipping rebate", "Total expenses (net)"])
        for r in t["rows"][:-1]:
            self.assertIn("AutoCount's own name", r["says"])
        self.assertIn("cut of each sale", t["rows"][0]["says"])
        self.assertEqual(t["rows"][3]["says"], "The platform gave this back to us. AutoCount's own name.")
        page = one(fn="screen", feed=self.autocount, month="2026-10")
        self.assertIn("<span>Money back. The platform gave this back", page)
        self.assertEqual((page.count('class="fee-bar"'), page.count('class="fee-bar back"')), (3, 1))
        self.assertNotIn("fee-bar", one(fn="screen", feed=self.feed, month="2026-11"), "one fee alone has nothing to compare with")
        self.assertEqual(one(fn="line", id="ZZ odd fee"), {"name": "ZZ odd fee", "says": "AutoCount's own name. Nobody has explained this fee yet: ask the Hub's owner."})
        self.assertEqual(one(fn="line", id="Affiliate Commission Fee")["says"], "For people who brought us the buyer through their own link. AutoCount's own name.", "it is no platform commission")

    def test_the_same_names_in_the_email_the_pdf_and_the_excel_file(self):
        v = self.view("2026-09")
        mail, book, pdf = one(fn="email", view=v), one(fn="book", view=v), one(fn="pdf", view=v)
        sheet = next(s for s in book["sheets"] if s["name"] == "Expenses")
        self.assertEqual([c["label"] for c in sheet["columns"]][:2], ["Fee line", "What it is"])
        text = " ".join(re.findall(r"\((.*?)\) Tj", pdf))
        for r in table(v, "expenses")["rows"][:-1]:
            self.assertIn([{"t": "s", "v": r["label"]}, {"t": "s", "v": r["says"]}], [x[:2] for x in sheet["rows"]])
            for out in (mail["html"].replace("&#39;", "'"), mail["plain"]):
                self.assertIn(r["label"], out)
                self.assertIn(r["says"], out)
            self.assertIn("(%s) Tj" % r["label"], pdf)
            self.assertIn(r["says"][:30], text)

    def test_every_page_uses_the_same_names(self):
        ask = self.files.get({"fn": "ask", "month": "2026-09"})[0]["marketplace_fees"]
        self.assertLessEqual({r["name"] for r in ask} - {"Total"}, set(NAMES.values()))
        for f in ("hub_brands.js", "hub_words.js", "hub_figures.js", "hub_payments.js"):
            src = (ROOT / "dashboards" / "hub" / f).read_text(encoding="utf-8")
            self.assertNotRegex(src, r'"(Programme|Payment|Commission|Affiliate)"', f)
            self.assertNotRegex(src, r"[Pp]rogramme (fees|here)|service and programme", f)


    def test_the_fees_of_the_payout_steps_name_lazadas_small_fees_too(self):
        """Lazada's campaign, coin and co-funded fees are in this one line (marketplace_sitegiant.py), and in the report under small fees."""
        self.assertIn("and Lazada's small fees", (ROOT / "dashboards/hub/hub_payments.js").read_text(encoding="utf-8"))

    def test_fees_not_split_yet_promises_nothing_for_months_without_a_payout_report(self):
        self.assertEqual(one(fn="fees")["fresh"]["says"], "All fees of orders without the platform's payout report. When one comes in, they move into the other lines.")


class NamedByTheirFile(Case):
    """There is no finance team: the words people read name the file or the accountant (owner, INT-AUT292-056). Names of folders and
    data keys stay, and so do comments, which nobody reads on the Hub."""
    WORD = re.compile(r"financ", re.I)
    NAMES = re.compile(r"^finance_exports$|AC2 Sales Margin - finance \(cost\)|Automation Source Data > Finance")
    TOKENS = re.compile(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""", re.S)

    def texts(self, source):
        return [t[1:-1] for t in self.TOKENS.findall(source) if t[0] in "\"'"]

    def test_no_text_in_the_code_says_finance(self):
        self.assertEqual(self.texts("a = \"it's Finance\"; // 'finance'\n/* \"finance\" */ b = 'x';"), ["it's Finance", "x"])
        files = sorted((ROOT / "dashboards" / "hub").glob("*.js"))
        seen = {f.name: self.texts(f.read_text(encoding="utf-8")) for f in files}
        self.assertGreater(sum(map(len, seen.values())), 3000)
        self.assertTrue(any("Nobody has explained this fee yet" in t for t in seen["hub_fees.js"]), "the search sees whole sentences")
        self.assertEqual([(f, t) for f, ts in seen.items() for t in ts if self.WORD.search(self.NAMES.sub("", t))], [])

    def test_nothing_that_comes_out_says_finance(self):
        views = [self.view(m) for m in figures.MONTHS] + [self.view("2026-08"), one(fn="view", feed=self.autocount, month="2026-10")]
        for v in views:
            out = node(*[{"fn": f, "view": v} for f in ("layout", "email", "book", "pdf")])
            self.assertNotRegex(json.dumps([v, out]), self.WORD)
        self.assertNotRegex(one(fn="screen", feed=self.feed, month="2026-10", rows=ROWS, months=["2026-10"]), self.WORD)
        self.assertNotRegex(json.dumps(one(fn="words")), self.WORD)

    def test_a_margin_beside_ours_is_the_cost_files(self):
        for f in ("hub_brands.js", "hub_words.js"):
            self.assertIn("COST_FILE.margin", (ROOT / "dashboards" / "hub" / f).read_text(encoding="utf-8"), f)
        self.assertIn("so the marketplace cost file's net margin is lower", json.dumps(one(fn="words")))


class NothingMoved(Case):
    """Versions kept by the code before this change, against the figures of the same made-up files now."""

    def now(self, name):
        kind, month = name.split()
        return self.old[figures.MONTHS.index(month)] if kind == "sitegiant" else one(fn="view", feed=self.autocount, month=month)

    def test_no_figure_changed_by_a_cent(self):
        for name, doc in KEPT.items():
            now = self.now(name)
            for t in doc["tables"]:
                if t["key"] != "pace":
                    self.assertEqual([[r["id"], r["cells"]] for r in t["rows"]], [[r["id"], r["cells"]] for r in table(now, t["key"])["rows"]], (name, t["key"]))

    def test_an_old_version_opens_with_its_own_words_and_has_no_change(self):
        for name, doc in KEPT.items():
            opened = one(fn="kept", doc=doc)
            self.assertEqual([[r["label"] for r in t["rows"]] for t in opened["tables"]], [[r["label"] for r in t["rows"]] for t in doc["tables"]], name)
            if name.startswith("sitegiant"):
                self.assertTrue(one(fn="changes", old=doc, now=self.now(name))["same"], name)
                self.assertIsNone(one(fn="keep", list=[{"id": "x", "doc": doc}], now=self.now(name), meta=META), "new names alone keep no new version")
        page = one(fn="screen", view=one(fn="kept", doc=KEPT["sitegiant 2026-09"]), old={"id": "2026-09", "byHand": True, "view": KEPT["sitegiant 2026-09"], "after": {"same": True}})
        self.assertIn("Programme", page)

    def test_a_changed_figure_is_told_with_the_new_name(self):
        doc = copy.deepcopy(KEPT["sitegiant 2026-09"])
        next(r for r in table(doc, "expenses")["rows"] if r["id"] == "Programme")["cells"][0] = "-311.00"
        said = one(fn="changes", old=doc, now=self.now("sitegiant 2026-09"))
        self.assertEqual(said["more"], ["Expenses by fee line, Voucher and free shipping fees, Shopee changed from -311.00 to -311.07."])

    def test_marketing_changes_no_other_table(self):
        for month in figures.MONTHS:
            for t in self.old[figures.MONTHS.index(month)]["tables"]:
                if t["key"] in ("expenses", "summary", "brands", "items"):
                    self.assertEqual([r["cells"] for r in t["rows"]], [r["cells"] for r in table(self.view(month), t["key"])["rows"]], (month, t["key"]))

    def test_a_new_version_is_kept_once_when_marketing_comes_in(self):
        doc, month = KEPT["sitegiant 2026-10"], "2026-10"
        missing, full = self.view(month, rows=ROWS[:4]), self.view(month)
        self.assertTrue(one(fn="changes", old=doc, now=missing)["same"], "not in yet is no change of a figure")
        self.assertEqual(one(fn="changes", old=doc, now=full), {"same": False, "namesOnly": False, "main": ["The marketing costs are in the report now."], "more": []})
        kept = one(fn="keep", list=[{"id": "x", "doc": doc}], now=full, meta=META)
        self.assertIsNone(one(fn="keep", list=[{"id": kept["id"], "doc": kept["doc"]}], now=full, meta=dict(META, dataAsOf="2026-12-30T02:40:00")))
        self.assertTrue(all(r["says"] for r in table(one(fn="kept", doc=kept["doc"]), "expenses")["rows"][:-1]), "a kept version keeps the plain lines too")
        self.assertEqual(one(fn="changes", old=kept["doc"], now=missing)["main"], ["The marketing costs are no longer in the report."])


    def test_a_version_kept_with_other_words_has_no_change(self):
        """Titles, notes and plain lines may be worded anew: only names by id and figures are compared."""
        now = self.view()
        doc = one(fn="keep", list=[], now=now, meta=META)["doc"]
        for t in doc["tables"]:
            t["title"], t["note"] = t["title"] + ", finance's figures", "Other words."
            for r in t["rows"]:
                if r.get("says"):
                    r["says"] = "Another line."
        self.assertEqual(one(fn="kept", doc=doc)["tables"][0]["note"], "Other words.")
        self.assertTrue(one(fn="changes", old=doc, now=now)["same"])
        self.assertIsNone(one(fn="keep", list=[{"id": "x", "doc": doc}], now=now, meta=dict(META, dataAsOf="2026-12-30T02:40:00")))

    def test_todays_bars_stay_off_an_older_version(self):
        months, old = ["2026-09", "2026-10"], {"id": "2026-10", "byHand": True, "view": KEPT["sitegiant 2026-10"], "after": {"same": True}}
        self.assertIn("mk-months", one(fn="screen", feed=self.feed, month="2026-10", rows=ROWS, months=months))
        self.assertNotIn("mk-months", one(fn="screen", view=self.view(), old=old, rows=ROWS, months=months))


class Marketing(Case):
    def test_the_parts_the_total_and_the_margin_after_them(self):
        v = self.view()
        t, s, e = table(v, "marketing"), cells(table(v, "summary")), table(v, "expenses")
        self.assertEqual(t["title"], "Marketing costs, from the monthly marketplace cost file")
        self.assertIn("come from the monthly marketplace cost file", t["how"][0])
        got = cells(t)
        self.assertEqual(got["Shopee ads"], ["-90.00", "-", "-90.00"])
        self.assertEqual(got["Shopee campaign packages"], ["-1,200.00", "-", "-1,200.00"])
        self.assertEqual(got["Lazada's programme fee"], ["-", "-45.00", "-45.00"])
        self.assertEqual(got["Marketing costs together"], ["-1,290.00", "-45.00", "-1,335.00"])
        self.assertEqual((got["Profit after fees"], got["Margin after fees"]), (s["Profit after fees"], s["Margin after fees"]), "beside them, and the same")
        for i in range(3):
            after = cents(s["Profit after fees"][i]) + cents(got["Marketing costs together"][i])
            self.assertEqual(cents(got["Profit after fees and marketing"][i]), after)
            self.assertEqual(got["Margin after fees and marketing"][i], "%.2f%%" % (after / cents(s["Sales"][i]) * 100))
        self.assertFalse({r["label"] for r in e["rows"]} & set(got), "a marketing cost and a fee never share a name")
        self.assertIn("vouchers that we repay", " ".join(v["notes"]))

    def test_it_says_what_is_not_final_and_up_to_which_day(self):
        self.assertIn("Final, complete up to 30 Sep 2026.", table(self.view("2026-09"), "marketing")["note"])
        note = table(self.view(), "marketing")["note"]
        self.assertIn("Not final yet. Shopee ads: complete up to 25 Oct 2026. Made-up reason: one top-up is not matched yet.", note)
        self.assertNotIn("Final,", note)

    def test_a_zero_is_shown_and_a_missing_channel_is_not_a_zero(self):
        self.assertEqual(cells(table(self.view("2026-09"), "marketing"))["Shopee campaign packages"], ["0.00", "-", "0.00"])
        t = table(self.view("2026-11"), "marketing")
        got = cells(t)
        self.assertEqual(got["Lazada's programme fee"], ["-", "not in yet", "not in yet"])
        self.assertEqual(got["Marketing costs together"], ["-10.00", "not in yet", "not in yet"])
        self.assertEqual(got["Profit after fees and marketing"][1:], ["not in yet"] * 2)
        self.assertEqual(got["Margin after fees and marketing"][1:], ["not in yet"] * 2)
        self.assertRegex(got["Profit after fees and marketing"][0], r"^-?[\d,.]+$")
        self.assertIn("Lazada's programme fee is not in yet: it has no row in the Marketing costs Sheet.", t["note"])
        raw = one(fn="report", feed=self.feed, month="2026-11", rows=ROWS)["marketing"]
        self.assertEqual((raw["spend"][1:], raw["profitAfterMarketing"][1:], raw["marginAfterMarketing"][1:]), ([None] * 2,) * 3, "no sum takes a missing cost for 0")

    def test_a_month_without_figures_says_so_everywhere(self):
        v = self.view("2026-08")
        t = table(v, "marketing")
        self.assertEqual((t["rows"], t["text"]), ([], "The marketing costs of Aug 2026 are not in yet: the month has no row in the Marketing costs Sheet. Every margin in this report is before them."))
        self.assertIn(t["text"], one(fn="email", view=v)["plain"])
        self.assertNotIn("0.00", t["text"])
        self.assertIn("no row in the Marketing costs Sheet", table(self.view("2026-08", rows=ROWS[:1]), "marketing")["text"], "a Sheet without rows says it too")
        wait = one(fn="view", feed=self.feed, month="2026-10", waiting="The marketing costs could not be loaded.")
        self.assertEqual(table(wait, "marketing")["text"], "The marketing costs could not be loaded. Every margin in this report is before them.")

    def test_without_the_source_the_page_says_what_it_said(self):
        self.assertEqual(table(self.view(rows=None), "marketing")["text"], table(KEPT["sitegiant 2026-10"], "marketing")["text"])

    def test_marketing_stands_right_after_the_fees(self):
        self.assertEqual([t["key"] for t in one(fn="layout", view=self.view(), file=True)["tables"]][:3], ["summary", "expenses", "marketing"])

    def test_a_row_that_is_not_right_refuses_all_of_it_and_is_named(self):
        def bad(col, value, row=2):
            rows = copy.deepcopy(ROWS)
            rows[row - 1][col] = value
            return node({"fn": "read", "rows": rows})[0]
        for col, value in ((0, "26"), (1, "13"), (2, "Shoppee"), (3, "Lazada's programme fee"), (3, "Ads"), (4, ""), (4, "-5.00"), (4, "1.234"), (4, "12,00"), (4, "n/a"), (4, "99999999999"), (5, "maybe"), (5, ""),
                           (6, "2026-10-01"), (6, "30 Sep"), (6, "2026-09-29"), (6, ""), (7, "me"), (7, "")):
            got = bad(col, value)
            self.assertEqual((got.get("error"), got.get("rows")), ("marketing_rows", [2]), (col, value))
            self.assertIn("Row 2", got["message"])
        self.assertEqual(bad(8, "", row=6)["rows"], [6], "not final needs its reason")
        self.assertEqual(bad(8, "x" * 201, row=6)["rows"], [6])
        self.assertEqual(node({"fn": "read", "rows": ROWS + [ROWS[1]]})[0]["rows"], [11], "the same cost twice")
        self.assertEqual(node({"fn": "read", "rows": [ROWS[0][::-1]] + ROWS[1:]})[0]["error"], "sheet_layout")
        self.assertEqual(node({"fn": "read", "rows": []})[0]["error"], "sheet_layout")

    def test_figures_that_are_no_whole_cents_or_below_zero_are_refused_by_the_report_too(self):
        good = {"months": {"2026-10": {SHOP: [{"id": "a", "name": "A", "says": "", "from": "a made-up source", "cents": 5, "final": True, "completeTo": "2026-10-31", "note": ""}], LAZ: []}}}
        for cents_ in (-5, 1.5, "5"):
            x = copy.deepcopy(good)
            x["months"]["2026-10"][SHOP][0]["cents"] = cents_
            js = "const H=require(process.argv[1]);let s='';process.stdin.on('data',c=>{s+=c}).on('end',()=>{const j=JSON.parse(s);try{H.monthlyReport(H.parseMarginFeed(j.feed),'2026-10',{supplied:{marketing:j.x}});process.stdout.write('ok')}catch(e){process.stdout.write(String(e.code))}})"
            p = subprocess.run(["node", "-e", js, str(ROOT / "dashboards/hub/hub_metrics.js")], input=json.dumps({"feed": self.feed, "x": x}), capture_output=True, text=True, timeout=30, check=True)
            self.assertIn(p.stdout, ("money", "supplied_shape"), cents_)

    def test_the_months_side_by_side(self):
        h = one(fn="months", rows=ROWS, months=["2026-08", "2026-09", "2026-10", "2026-11"], month="2026-10")
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h))
        for part in ("Oct 2026 Not final yet Shopee S$1,290.00 Lazada S$45.00", "Sep 2026 Final Shopee S$120.50 Lazada S$80.00", "Nov 2026 Not final yet Shopee S$10.00 Lazada not in yet", "Aug 2026 not in yet"):
            self.assertIn(part, text)
        self.assertLess(h.index("Nov 2026"), h.index("Oct 2026"), "the newest first")
        self.assertEqual(h.count('aria-current="true"'), 1)

    def test_no_title_takes_the_meaning_of_another_table(self):
        words = subprocess.run(["node", "-e", "process.stdout.write(JSON.stringify(Object.keys(require(process.argv[1]).common)))", str(ROOT / "dashboards/hub/hub_words.js")], capture_output=True, text=True, timeout=30, check=True)
        self.assertNotIn(table(self.view(), "marketing")["columns"][0], json.loads(words.stdout), "\"Cost\" alone is AutoCount's stock cost")

    def test_the_colours_are_ones_the_page_has(self):
        used = lambda *files: {v for f in files for v in re.findall(r"var\((--[a-z-]+)\)", (ROOT / "dashboards" / f).read_text(encoding="utf-8"))}  # noqa: E731
        self.assertEqual(used("hub/hub_marketing.css") - used("shared/xb_look.css", "hub/hub_look.css", "hub/hub_targets.css", "hub/hub_place.css", "shared/xb_dash_top.css"), set())

    def test_a_name_from_the_rows_is_text_only(self):
        rows = copy.deepcopy(ROWS)
        rows[5][8] = "<img src=x onerror=alert(1)>"
        page = one(fn="screen", feed=self.feed, month="2026-10", rows=rows, months=["2026-10"])
        self.assertNotIn("<img", page)
        v = self.view()
        table(v, "expenses")["rows"][0]["says"] = "<img src=x>"
        self.assertIn("&lt;img src=x&gt;", one(fn="screen", view=v))

    def test_lazadas_programme_fee_says_what_it_is(self):
        says = next(r["says"] for r in table(self.view(), "marketing")["rows"] if r["id"] == "Lazada's programme fee")
        self.assertIn("What Lazada charged us that month for its seller programme.", says)
        self.assertIn("Its voucher pays for our Lazada ads, so nothing is counted twice, also when some of it is not used yet.", says)
        self.assertNotIn("by the vouchers used", says)

    def test_each_cost_names_its_own_source_and_a_month_may_mix_them(self):
        """Lazada's fee from Lazada's own monthly file, Shopee's costs from the cost file (row 229)."""
        rows = copy.deepcopy(ROWS)
        for r in rows[1:]:
            if r[3] == "Lazada's programme fee" and r[1] == "10":
                r[7] = "monthly file"
        v = self.view(rows=rows)
        t = table(v, "marketing")
        said = {r["label"]: r["says"] for r in t["rows"] if not r["total"] and r.get("says")}
        self.assertEqual({k: x.rsplit(" From ", 1)[1] for k, x in said.items()}, {"Shopee ads": "the monthly marketplace cost file.", "Shopee campaign packages": "the monthly marketplace cost file.", "Lazada's programme fee": "Lazada's own monthly file."})
        self.assertEqual(t["title"], "Marketing costs, from the monthly marketplace cost file and Lazada's own monthly file")
        self.assertIn("The costs come from the monthly marketplace cost file and Lazada's own monthly file: SiteGiant and AutoCount do not have them.", t["how"][0])
        self.assertEqual(cells(t), cells(table(self.view(), "marketing")), "the source moves no figure")
        self.assertTrue(one(fn="changes", old=dict(self.view(), schema=KEPT["sitegiant 2026-10"]["schema"], **META), now=v)["same"], "and keeps no new version")
        self.assertEqual(table(self.view("2026-09", rows=rows), "marketing")["title"], "Marketing costs, from the monthly marketplace cost file", "a month names its own sources only")
        pdf = " ".join(re.findall(r"\((.*?)\) Tj", one(fn="pdf", view=v)))
        for out in (one(fn="email", view=v)["plain"], json.dumps(one(fn="book", view=v)), one(fn="screen", view=v).replace("&#39;", "'"), pdf):
            self.assertIn("From Lazada's own monthly file.", out)

    def test_the_monthly_file_is_the_platforms_own_and_any_other_source_is_refused(self):
        rows = copy.deepcopy(ROWS)
        rows[1][7] = "monthly file"
        self.assertTrue(table(self.view("2026-09", rows=rows), "marketing")["rows"][0]["says"].endswith("From Shopee's own monthly file."))
        for source in ("Monthly file", "Lazada", "own file", "toString"):
            rows[1][7] = source
            got = node({"fn": "read", "rows": rows})[0]
            self.assertEqual((got["error"], got["rows"]), ("marketing_rows", [2]), source)
            self.assertIn("the source is not cost file or monthly file", got["message"])

    def test_the_table_reads_from_top_to_bottom_so_it_has_no_sorting(self):
        page = one(fn="screen", feed=self.feed, month="2026-10", rows=ROWS, months=["2026-10"])
        heads = {k: re.findall(r"<th\b[^>]*>", page.split('data-tkey="rpt-%s"' % k)[1].split("</thead>")[0]) for k in ("marketing", "expenses")}
        self.assertTrue(all("data-nosort" in h for h in heads["marketing"]), heads)
        self.assertFalse(any("data-nosort" in h for h in heads["expenses"]), "fees may be sorted")

    def test_a_column_with_a_missing_figure_stays_on_the_right(self):
        """2026-11: Lazada has "not in yet" and "-", between figures."""
        page = one(fn="screen", feed=self.feed, month="2026-11", rows=ROWS, months=["2026-11"]).split('data-tkey="rpt-marketing"')[1].split("</table>")[0]
        self.assertEqual(re.findall(r"<td([^>]*)>(?:not in yet|-)</td>", page), [' class="n"'] * page.count(">not in yet<") + [' class="n"'] * page.count(">-<"))
        self.assertEqual(page.count('class="n"'), 3 + 3 * page.count("<tr") - 3, "every title and cell but the first")
        pdf = one(fn="pdf", view=self.view("2026-11"))
        at = {}
        for size, x, text in re.findall(r"/F\d ([\d.]+) Tf 1 0 0 1 ([\d.]+) [\d.]+ Tm \((.*?)\) Tj", pdf):
            at.setdefault(text, set()).add(float(x))
        self.assertGreater(min(at["not in yet"]), max(at["Lazada's programme fee"]) + 100)
        self.assertEqual(len(at["not in yet"]), 4, "two columns, each bold and plain: they differ in width, so they start apart and end together on the right")


class OnScreen(Case):
    WIDTHS = (1280, 375)

    def test_names_and_lines_show_and_nothing_is_cut_off(self):
        css = "".join((ROOT / "dashboards" / p).read_text(encoding="utf-8") for p in ("shared/xb_look.css", "hub/hub_look.css", "hub/hub_marketing.css"))
        body = one(fn="screen", feed=self.feed, month="2026-10", rows=ROWS, months=["2026-09", "2026-10", "2026-11"])
        page = "<!doctype html><html><head><meta charset='utf-8'><style>* { box-sizing: border-box; } body { margin: 0; padding: 12px; font-family: Arial; } .scroll { overflow-x: auto; }" + css + "</style></head><body><main id='view'>" + body + "</main></body></html>"
        look = """(w) => { const f = document.createElement('iframe'); f.style.cssText = 'border:0;height:3000px;width:' + w + 'px'; document.body.appendChild(f); f.contentDocument.write(PAGE); f.contentDocument.close();
          const d = f.contentDocument, box = (n) => n.getBoundingClientRect(); return { wide: d.documentElement.scrollWidth, tables: [].map.call(d.querySelectorAll('.scroll'), (n) => n.scrollWidth - n.clientWidth),
          says: [].map.call(d.querySelectorAll('.says'), (n) => Math.round(box(n).height)), bars: [].map.call(d.querySelectorAll('.mk-bar i'), (n) => Math.round(box(n).width)) }; }"""
        html = "<!doctype html><meta charset='utf-8'><body><pre id='out'>pending</pre><script>const PAGE = " + json.dumps(page).replace("</", "<\\/") + ";const look = " + look + ";document.getElementById('out').textContent = JSON.stringify(" + json.dumps(self.WIDTHS) + ".map(look));</script></body>"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            f = Path(tmp) / "p.html"
            f.write_text(html, encoding="utf-8")
            p = subprocess.run(chrome_cmd(tmp, "fees", "--window-size=1400,900", "--dump-dom", f.as_uri()), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        got = json.loads(re.search(r"<pre id=.out.>(.*?)</pre>", p.stdout, re.S).group(1).replace("&quot;", '"'))
        for w, g in zip(self.WIDTHS, got):
            self.assertLessEqual(g["wide"], w, w)
            self.assertTrue(all(x <= 0 for x in g["tables"]), (w, g["tables"]))
            self.assertGreater(len(g["says"]), 7)
            self.assertTrue(all(12 <= h <= 76 for h in g["says"]), "each plain line is in sight, not in a hint, and not squeezed into the first column: %s" % g["says"])
            self.assertGreater(max(g["bars"]), 60)
            self.assertGreaterEqual(min(g["bars"]), 2, "a small cost still shows")


if __name__ == "__main__":
    unittest.main()
