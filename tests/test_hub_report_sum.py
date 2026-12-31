"""The Marketplace report as one sum (#292 row 254, INT-AUT292-066 to 068): profit before fees, less platform fees, less marketing, is
the profit after fees and marketing. The owner's rule: no figure of the page before it is lost, and none stands behind a press.

What the page showed before is the report's own tables (XBHubMetrics.reportTables(), every cell of every row) and the marketing costs of
each month and platform. For every made-up month, with all, some and no marketing costs, each of these figures must stand on the new page
beside the name it belongs to, and in the email, the PDF and the Excel file. Made-up figures only; Node runs the real modules, and one test
opens the report in headless Chrome.
"""

import html as html_lib
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from tests import test_hub_fees_marketing as fees, test_hub_figures as figures  # noqa: E402
from tests.test_xb_dash_top import run_chrome  # noqa: E402

ROWS, SHOP, LAZ = fees.ROWS, fees.SHOP, fees.LAZ
MONTHS = ["2026-08"] + list(figures.MONTHS)
HM_LABEL = {"2026-08": "Aug 2026", "2026-09": "Sep 2026", "2026-10": "Oct 2026", "2026-11": "Nov 2026"}
END, AFTER = "Profit after fees and marketing", "Profit after fees, before marketing"


def words(s):
    return re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def turned(cell):
    """A cost that the tables hold as a minus, as the sum takes it off."""
    if not re.fullmatch(r"-?[\d,]+\.\d\d", cell):
        return cell
    return cell[1:] if cell.startswith("-") else cell if cell == "0.00" else "-" + cell


def table_rows(page, key):
    """{name: [cells]} of one table of the page; the name is the row's own, without its plain line."""
    body = page.split('data-tkey="rpt-%s"' % key)[1].split("</table>")[0]
    out = {}
    for row in re.findall(r"<tr[^>]*>(<td.*?)</tr>", body, re.S):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        out[words(tds[0].split('<span class="says"')[0])] = [words(re.sub(r'<span class="rs-name".*?</span>', "", x)) for x in tds[1:]]      # a phone's name of the figure is the column's own
    return out


def boxes(page):
    """{title: {"whole": (figure, share), "each": [(platform, figure, share)]}} of the four boxes, and what the last one says before marketing."""
    out = {}
    for b in page.split('<div class="rs-box')[1:]:
        own, _, before = b.split('<div class="rs-sign"')[0].partition('<div class="rs-before">')
        lines = lambda s: [tuple(words(x) for x in m) for m in re.findall(r'<div class="rs-of"><span>(.*?)</span><b>(.*?)</b><em>(.*?)</em>', s, re.S)]  # noqa: E731
        t = re.search(r'<p class="t">(.*?)</p>', own, re.S).group(1)
        whole = tuple(words(x).replace(" of sales", "") for x in t.split("<span>")) if "<span>" in t else (words(t), "")
        out[words(re.search(r"<h3>(.*?)</h3>", own).group(1))] = {"whole": whole, "each": lines(own)}
        if before:
            m = re.search(r"<b>(.*?)</b> \((.*?)\)", before)
            out[AFTER] = {"whole": m.groups(), "each": lines(before.split("rs-lines")[0])[:2]}
    return out


class Case(fees.Case):
    def page(self, month, rows=ROWS, **more):
        return fees.one(fn="screen", feed=self.feed, month=month, rows=rows, months=MONTHS, **more)

    def all_views(self):
        """Every made-up month with every kind of marketing: all of it in, some of it, none yet, still loading, and no source at all."""
        for month in MONTHS:
            for name, more in (("in", {"rows": ROWS}), ("no rows yet", {"rows": ROWS[:1]}), ("loading", {"rows": None, "waiting": "The marketing costs are still loading."}), ("no source", {"rows": None})):
                yield month, name, more, fees.one(fn="view", feed=self.feed, month=month, **more)


class NoFigureIsLost(Case):
    def test_every_figure_of_the_page_before_stands_beside_its_name(self):
        seen = 0
        for month, name, more, v in self.all_views():
            at = (month, name)
            page = self.page(month, **more)
            box, old = boxes(page), {t["key"]: fees.cells(t) for t in v["tables"]}
            s, e = old["summary"], old["expenses"]
            before, lines = table_rows(page, "before"), table_rows(page, "expenses")
            each = lambda figs, shares: [(SHOP, figs[0], shares[0]), (LAZ, figs[1], shares[1])]  # noqa: E731
            # Sales, profit and margin: seven rows of three figures.
            self.assertEqual(before["Sales"], s["Sales"], at)
            self.assertEqual(before["Profit before fees"], s["Profit before fees"], at)
            fee_sum = [turned(c) for c in s["Total expenses (net)"]]
            for title, figs, shares in (("Profit before fees", s["Profit before fees"], s["Margin before fees"]), ("Platform fees", fee_sum, s["Expenses as % of sales"]), (AFTER, s["Profit after fees"], s["Margin after fees"])):
                self.assertEqual(box[title]["whole"], (figs[2], shares[2]), at + (title,))
                self.assertEqual(box[title]["each"], each(figs, shares), at + (title,))
            # Every fee line and their sum.
            self.assertEqual(lines, {("Platform fees together" if k == "Total expenses (net)" else k): [turned(c) for c in row] for k, row in e.items()}, at)
            # The marketing costs, their sum, and what is left.
            m = old["marketing"]
            if m:
                self.assertEqual(table_rows(page, "marketing"), {("Marketing together" if k == "Marketing costs together" else k): [turned(c) for c in row] for k, row in m.items() if "after fees" not in k}, at)
                spent, end = [turned(c) for c in m["Marketing costs together"]], (m[END], m["Margin after fees and marketing"])
                self.assertEqual([(p, f) for p, f, _ in box["Marketing"]["each"]], list(zip((SHOP, LAZ), spent)), at)
                self.assertEqual(box["Marketing"]["whole"][0], spent[2], at)
                self.assertEqual([x[:2] for x in box[END]["each"]], list(zip((SHOP, LAZ), end[0])), at)
                self.assertEqual([x[2] for x in box[END]["each"]], [c if c != "not in yet" else "" for c in end[1][:2]], at)
                self.assertEqual(box[END]["whole"], (end[0][2], end[1][2]) if end[0][2] != "not in yet" else ("not in yet", ""), at)
            else:
                self.assertIn(html_lib.escape(next(t for t in v["tables"] if t["key"] == "marketing")["text"], quote=False), page.replace("&#39;", "'").replace("&quot;", '"'), at)
            # Top brands, top items and the targets are as they were.
            for key in ("brands", "items", "pace"):
                self.assertEqual(table_rows(page, key), {k: row for k, row in old[key].items()}, at + (key,))
            for st in v["status"]:
                self.assertIn(re.sub(r"^(Final|Provisional):? ", "", st["text"]), words(page), at)
            for t in v["tables"]:
                for r in t["rows"]:
                    self.assertIn(r.get("says", ""), words(page), at + (r["label"],))
                    seen += len(r["cells"])
        self.assertGreater(seen, 900, "the months are not empty")

    def test_nothing_stands_behind_a_press_but_the_words_and_the_versions(self):
        page = self.page("2026-10")
        for box in re.findall(r"<details\b.*?</summary>", page, re.S):
            self.assertRegex(words(box), r"^(How this is worked out|Earlier versions)")

    def test_the_months_show_what_is_left_and_each_cost_by_its_name(self):
        page = self.page("2026-10")
        rows = table_rows(page, "months")
        self.assertEqual(rows["Oct 2026 Not final yet"], ["Shopee 1,290.00 (ads 90.00, campaign packages 1,200.00) \u00b7 Lazada 45.00 (programme fee)", "3,838.50", "1,335.00", "2,503.50"])
        self.assertEqual(rows["Sep 2026 Final"], ["Shopee 120.50 (ads 120.50, campaign packages 0.00) \u00b7 Lazada 80.00 (programme fee)", "4,335.58", "200.50", "4,135.08"])
        self.assertEqual(rows["Nov 2026 Not final yet"], ["Shopee 10.00 (ads 10.00, campaign packages 0.00) \u00b7 Lazada not in yet Not all marketing costs of Nov 2026 are in yet.", "4.50", "not in yet", "not in yet"])
        self.assertRegex(page, r"Lazada <b>not in yet</b></span></p><p>Not all marketing costs of Nov 2026", "each on a line of its own")
        self.assertEqual(rows["Aug 2026 Not in yet"], ["The marketing costs of Aug 2026 are not in yet.", "12.50", "not in yet", "not in yet"], "a month without any cost says so, and is not 0")
        self.assertEqual(list(rows)[:2], ["Nov 2026 Not final yet", "Oct 2026 Not final yet"], "the newest first")
        self.assertEqual(page.count('aria-current="true"'), 1)
        self.assertNotRegex(words(page), r"\bopen\b(?! until)", "no figure is called open")

    def test_the_months_are_one_table_with_three_named_figures(self):
        head = re.findall(r"<th[^>]*>(.*?)</th>", self.page("2026-10").split('data-tkey="rpt-months"')[1].split("</thead>")[0], re.S)
        self.assertEqual([words(h) for h in head], ["Month", "Marketing by platform", "Profit after fees", "Marketing", "Left after marketing"])

    def test_the_three_figures_of_a_month_are_the_ones_of_its_own_report(self):
        for month in MONTHS:
            row = next(v for k, v in table_rows(self.page(month), "months").items() if k.startswith(HM_LABEL[month]))
            box = boxes(self.page(month))
            self.assertEqual(row[1:], [box[AFTER]["whole"][0], box["Marketing"]["whole"][0], box[END]["whole"][0]], month)
            if row[3] != "not in yet":
                after, spent, left = (round(float(x.replace(",", "")) * 100) for x in row[1:])
                self.assertEqual(after - spent, left, month)

    def test_a_month_picked_far_back_is_drawn_too(self):
        months = [{"month": "20%02d-%02d" % (25 + i // 12, i % 12 + 1), "view": dict(self.view("2026-09"), month="20%02d-%02d" % (25 + i // 12, i % 12 + 1))} for i in range(9)]
        js_page = fees.one(fn="screen", view=dict(self.view("2026-09"), month="2025-01"), months_as_given=months)
        self.assertEqual(js_page.count('<div class="rs-bar"'), 7, "the six newest and the picked one")
        self.assertIn("Jan 2025", js_page.split("Month by month")[1])


class TheDetails(Case):
    """What stood on Trend and fees only (#292 row 134): the orders and the vouchers of each platform, in one fold after the report."""

    def fold(self, **more):
        page = self.page("2026-10", more=True, **more)
        m = re.search(r'<details class="more">.*?</details>', page, re.S)
        return page, m.group(0) if m else ""

    def test_orders_and_every_voucher_line_stand_there_with_their_totals(self):
        m = next(x for x in self.feed["months"] if x["month"] == "2026-10")
        m["discount_items"] = [{"id": "a", "name": "Shop voucher", "by_platform": {SHOP: -120.5, LAZ: -30}, "total": -150.5}, {"id": "b", "name": "Bundle deal", "by_platform": {SHOP: -1000.25}, "total": -1000.25}]
        m["platforms"][SHOP]["discounts"], m["platforms"][LAZ]["discounts"], m["whole"]["discounts"] = -1120.75, -30, -1150.75
        m["platforms"][SHOP]["orders"], m["platforms"][LAZ]["orders"], m["whole"]["orders"] = 1812, 9, 1821
        _, fold = self.fold()
        self.assertEqual(table_rows(fold, "orders"), {"Orders": ["1,812", "9", "1,821"]})
        self.assertEqual(table_rows(fold, "vouchers"), {"Shop voucher": ["-120.50", "-30.00", "-150.50"], "Bundle deal": ["-1,000.25", "0.00", "-1,000.25"], "Total": ["-1,120.75", "-30.00", "-1,150.75"]})
        self.assertNotIn('class="report"', fold, "each table has its own Excel button, as every table that is not the report's")

    def test_a_platform_whose_orders_wait_says_so_unless_its_figures_are_sitegiants(self):
        m = next(x for x in self.feed["months"] if x["month"] == "2026-10")
        m["held_orders"] = {SHOP: {"text": "3 orders wait for their fees."}, LAZ: {"text": "1 order waits for its fees."}}
        m["sitegiant"] = [LAZ]
        fold = words(self.fold()[1])
        self.assertIn("Shopee: 3 orders wait for their fees.", fold)
        self.assertNotIn("1 order waits", fold)

    def test_it_is_no_part_of_an_earlier_version_and_no_table_of_the_report(self):
        now = self.view("2026-10")
        old = {"id": "2026-10_2026-12-01-0300", "byHand": False, "view": dict(now, savedAt="2026-12-01T03:00:00.000Z"), "after": {"same": True, "main": [], "more": []}}
        page, fold = self.fold(old=old, view=old["view"])
        self.assertEqual(fold, "")
        self.assertIn("You are reading the version of", page)
        self.assertNotIn("rpt-vouchers", json.dumps(now))

    def test_one_button_leads_to_the_monthly_workbooks_of_the_month(self):
        self.assertEqual(re.findall(r'data-books="([^"]*)">([^<]*)<', self.page("2026-10", books=True)), [("2026-10", "Monthly workbooks of Oct 2026")])
        self.assertNotIn("data-books", self.page("2026-10"))


class TheSum(Case):
    def test_it_adds_up_to_the_cent_for_each_platform_and_both(self):
        for month in MONTHS:
            o = fees.one(fn="sum", view=self.view(month))["sum"]
            for i in range(3):
                before, fee, after = (fees.cents(o[k]["cells"][i]) for k in ("before", "fees", "after"))
                self.assertEqual(before - fee, after, (month, i))
                self.assertEqual(fees.cents(o["sales"][i]) + fees.cents(o["cost"][i]), before, (month, i))
                if o["spend"]["cells"][i] != "not in yet":
                    self.assertEqual(after - fees.cents(o["spend"]["cells"][i]), fees.cents(o["end"]["cells"][i]), (month, i))
            for k in ("before", "fees", "after"):
                self.assertEqual(sum(fees.cents(c) for c in o[k]["cells"][:2]), fees.cents(o[k]["cells"][2]), (month, k))

    def test_a_month_whose_costs_are_not_in_stays_open_and_is_never_0(self):
        for rows, month in ((ROWS, "2026-11"), (ROWS, "2026-08"), (ROWS[:1], "2026-10")):
            got = fees.one(fn="sum", view=self.view(month, rows=rows))
            o, page = got["sum"], self.page(month, rows=rows)
            self.assertEqual((o["done"], o["end"]["cells"][2], o["spend"]["cells"][2], o["main"]["name"]), (False, "not in yet", "not in yet", AFTER))
            self.assertIn("profit after fees, before marketing</h2>", page)
            self.assertEqual((boxes(page)[END]["whole"][0], boxes(page)["Marketing"]["whole"][0]), ("not in yet", "not in yet"))
            self.assertEqual([p["name"] for p in got["hundred"]], ["Cost of the goods", "Platform fees", "Left before marketing"])
            self.assertIn("profit after fees, before marketing", got["line"])
            self.assertIn("The marketing costs are not in yet.", got["line"])

    def test_while_the_costs_load_or_when_they_are_refused_the_line_says_that(self):
        for text, said in (("The marketing costs are still loading from Google Drive.",) * 2, ("The marketing costs could not be loaded. Press Reload. Reference: MADE-UP.", "The marketing costs could not be loaded.")):
            v = fees.one(fn="view", feed=self.feed, month="2026-10", waiting=text)
            self.assertTrue(fees.one(fn="sum", view=v)["line"].endswith("of sales. " + said), text)

    def test_of_a_hundred_dollars_every_part_is_named_and_they_add_up(self):
        for month in MONTHS:
            parts = fees.one(fn="sum", view=self.view(month))["hundred"]
            self.assertAlmostEqual(sum(p["v"] for p in parts), 100, places=6)
        page = self.page("2026-09")
        label = re.search(r'aria-label="(Of every S\$100 sold: [^"]+)"', page).group(1)
        shown = words(page.split("Where S$100 of sales goes")[1].split("rs-sum")[0])
        for name, figure in re.findall(r"([A-Z][a-z ]+) (-?[\d.]+)", label.split(": ", 1)[1]):
            self.assertIn("%s %s" % (name, figure), shown)

    def test_the_parts_of_100_are_the_figures_of_the_boxes_and_add_up_on_the_page_and_in_the_files(self):
        """Rounded one by one, a month's four parts gave 100.1; rounded to a tenth, the bar said 29.9 above a box that said 29.97%."""
        lose = [[c if c != "1,200.00" else "9,200.00" for c in r] for r in ROWS]
        alone, months = 0, [(m, ROWS) for m in MONTHS] + [("2026-10", ROWS[:1]), ("2026-10", lose)]
        for n in range(1, 13):                     # the same month with other marketing costs, so that the cents fall differently
            months.append(("2026-09", [[c if c != "120.50" else "%d.%02d" % (101 + 97 * n, 7 * n) for c in r] for r in ROWS]))
        for month, rows in months:
            v = self.view(month, rows=rows)
            got, page, laid = fees.one(fn="sum", view=v), self.page(month, rows=rows), fees.one(fn="layout", view=v, file=True)
            label = re.search(r'aria-label="Of every S\$100 sold: ([^"]+)"', page).group(1)
            shown, filed = [re.search(r"-?[\d.]+$", p).group() for p in label.split(", ")], fees.table(laid, "hundred")["rows"][0]["cells"]
            exact, box = [p["v"] for p in got["hundred"]], boxes(page)
            self.assertEqual(shown, filed, month)
            self.assertEqual([x + "%" for x in shown[1:]], [box[name]["whole"][1] for name in (["Platform fees", "Marketing", END] if len(shown) == 4 else ["Platform fees", AFTER])], month)
            summary = {r["cells"][0] if "label" not in r else r["label"]: r["cells"] for r in fees.table(laid, "summary")["rows"]}
            self.assertEqual([x + "%" for x in shown[1:]], [summary[name + ", % of sales"][-1] for name in (["less platform fees", "less marketing", END] if len(shown) == 4 else ["less platform fees", AFTER])], month)
            self.assertEqual(sum(round(float(x) * 100) for x in shown), 10000, (month, shown))
            self.assertLess(abs(float(shown[0]) - exact[0]), .02, "the cost takes no more than the rounding of the others")
            alone += sum(round(x * 100) for x in exact) != 10000
        self.assertGreater(alone, 0, "at least one of these months does not add up when each part is rounded alone")

    def test_a_loss_reads_as_a_loss(self):
        rows = [[c if c != "1,200.00" else "9,200.00" for c in r] for r in ROWS]
        page, got = self.page("2026-10", rows=rows), fees.one(fn="sum", view=self.view(rows=rows))
        self.assertIn('<p class="rs-big">-S$5,496.50 ', page)
        self.assertRegex(page, r'<td class="n neg" role="cell">(?:<span class="rs-name".*?</span>)?-5,496\.50</td>')
        self.assertNotIn("S$-", words(page))
        self.assertEqual(got["line"], "Oct 2026, Shopee and Lazada: -S$5,496.50 profit after fees and marketing, -51.70% of sales.")

    def test_the_order_is_the_answer_then_the_sum_then_its_lines_then_the_months(self):
        page = self.page("2026-10", days="1 to 9 Oct")
        at = [page.index(x) for x in ("Oct 2026 (1 to 9 Oct): profit after fees and marketing", '<p class="rs-big">', "Where S$100 of sales goes", '<div class="rs-sum">', 'rpt-before"', 'rpt-expenses"', "Month by month", 'rpt-brands"', 'rpt-items"', 'rpt-pace"')]
        self.assertEqual(at, sorted(at))

    def test_a_kept_version_without_the_tables_of_the_sum_shows_what_it_has(self):
        v = self.view()
        v["tables"] = [t for t in v["tables"] if t["key"] != "summary"]
        self.assertIsNone(fees.one(fn="sum", view=v))
        page = fees.one(fn="screen", view=v)
        self.assertEqual(table_rows(page, "expenses")["Total expenses (net)"], fees.cells(fees.table(v, "expenses"))["Total expenses (net)"])
        self.assertNotIn("rs-box", page)

    def test_versions_kept_before_open_as_the_sum(self):
        for name, doc in fees.KEPT.items():
            opened = fees.one(fn="kept", doc=doc)
            page = fees.one(fn="screen", view=opened, old={"id": doc["month"], "byHand": True, "view": opened, "after": {"same": True}})
            s = fees.cells(fees.table(opened, "summary"))
            self.assertEqual(boxes(page)[AFTER]["whole"], (s["Profit after fees"][2], s["Margin after fees"][2]), name)
            self.assertIn("You are reading the version of", page)


class TheFiles(Case):
    def test_email_pdf_and_excel_start_with_the_end_figure_and_hold_every_figure(self):
        for month in MONTHS:
            v = self.view(month)
            o = fees.one(fn="sum", view=v)["sum"]
            laid, mail, book, pdf = fees.node(*[{"fn": f, "view": v, "file": True} for f in ("layout", "email", "book", "pdf")])
            title = laid["title"]
            self.assertEqual(title, "%s: %s" % ({"08": "Aug", "09": "Sep", "10": "Oct", "11": "Nov"}[month[5:]] + " 2026", (END if o["done"] else AFTER).replace("P", "p", 1)))
            texts = [re.sub(r"\\([()\\])", r"\1", t) for t in re.findall(r"\(((?:\\.|[^\\)])*)\) Tj", pdf)]
            self.assertEqual(texts[1:3], [title, laid["answer"]], month)
            self.assertEqual(mail["plain"].split("\n")[:2], [title, laid["answer"]])
            self.assertLess(mail["html"].index(laid["answer"]), mail["html"].index("Where S$100"))
            self.assertEqual(book["sheets"][0]["rows"][0][0]["v"], END if o["done"] else AFTER)
            self.assertEqual([t["key"] for t in laid["tables"]][:4], ["summary", "hundred", "before", "expenses"])
            for t in laid["tables"]:
                for r in t["rows"]:
                    self.assertIn("\t".join([r["label"]] + r["cells"]), mail["plain"], month)
                    for c in r["cells"]:
                        self.assertTrue(c in texts or t["key"] == "pace", (month, c))
            for k in ("before", "fees", "spend", "after", "end"):
                for cells in (o[k]["cells"], o[k]["pct"]):
                    self.assertIn(cells, [r["cells"] for r in laid["tables"][0]["rows"]], (month, k))

    def test_the_files_say_under_the_end_figure_how_far_the_marketing_costs_are(self):
        """The end figure of a month whose costs are not final can still change: the reader of a file sees it without the page."""
        for month, rows, name in (("2026-09", ROWS, "Final"), ("2026-10", ROWS, "Not final yet"), ("2026-11", ROWS, "Not final yet"), ("2026-10", ROWS[:1], "Not in yet"), ("2026-08", ROWS, "Not in yet")):
            v = self.view(month, rows=rows)
            laid, mail, book, pdf = fees.node(*[{"fn": f, "view": v, "file": True} for f in ("layout", "email", "book", "pdf")])
            texts = [re.sub(r"\\([()\\])", r"\1", t) for t in re.findall(r"\(((?:\\.|[^\\)])*)\) Tj", pdf)]
            self.assertEqual((laid["states"][0]["name"], laid["states"][0]["text"][:11]), (name, "Marketing: "), month)
            self.assertIn("%s. Marketing: " % name, mail["plain"].split("Where S$100")[0].split(END if laid["sum"]["done"] else AFTER)[0], month)
            top = words(mail["html"].split(laid["answer"])[1].split("Where S$100")[0])
            self.assertIn(name.upper() + " Marketing: ", top, month)
            self.assertTrue(book["sheets"][0]["sub"][1].startswith(name + ": Marketing: "), month)
            self.assertLess(texts.index(laid["answer"]), texts.index(name.upper()))
            self.assertLess(texts.index(name.upper()), texts.index("Where S$100 of sales goes"))
            self.assertIn("Marketing: ", " ".join(texts[texts.index(laid["answer"]):texts.index("Where S$100 of sales goes")]))

    def test_the_words_and_the_sums_of_a_file_fit_the_tables_it_shows(self):
        """A file shows the fees as plain figures under "Platform fees" and a column "Total": its How sheet says the same, and each sum is true as it is written."""
        A, checked, back = r"-?[\d,]+\.\d\d", 0, 0
        for feed, month in [(self.feed, m) for m in MONTHS] + [(self.autocount, "2026-10")]:
            v = fees.one(fn="view", feed=feed, month=month, rows=ROWS)
            laid, book, mail = fees.node(*[{"fn": f, "view": v, "file": True} for f in ("layout", "book", "email")])
            how = [h for t in laid["tables"] for h in t["how"]] + laid["how"]
            shown = " ".join(how + laid["notes"] + [t.get("note") or "" for t in laid["tables"]])
            for text in (shown, words(mail["html"]), mail["plain"], json.dumps(book["sheets"])):
                self.assertNotRegex(text, r"(?i)whole month|total expenses|expense table|a cost is a minus", month)
            names = {r["label"] for t in laid["tables"] for r in t["rows"]}
            self.assertIn("Platform fees together", names)
            figures_shown = {c for t in laid["tables"] for r in t["rows"] for c in r["cells"]}
            for h in how:
                rule, _, sums = h.partition(" Here: ")
                if not re.match(r"(Platform fees together|Each fee line's Total|Profit after fees) = ", rule):
                    continue
                for left, end in re.findall(r"((?:\(?%s\)?(?: [+-] )?)+) = (%s)" % (A, A), sums):
                    self.assertAlmostEqual(eval(left.replace(",", "")), float(end.replace(",", "")), places=2, msg=(month, left, end))   # our own made-up figures
                    self.assertIn(end, figures_shown, (month, h))
                    checked += 1
                    back += "(-" in left
        self.assertGreater(checked, 40)
        self.assertGreater(back, 0, "money back is in one of them")

    def test_a_file_says_which_minus_is_money_back(self):
        v = self.view("2026-09")
        fees.table(v, "expenses")["rows"][0]["cells"] = ["5.00", "0.00", "5.00"]
        laid = fees.one(fn="layout", view=v, file=True)
        t = fees.table(laid, "expenses")
        self.assertEqual((t["rows"][0]["cells"], t["note"]), (["-5.00", "0.00", "-5.00"], "A minus is money back."))


class OnScreen(Case):
    def test_at_both_widths_nothing_is_cut_and_the_boxes_stand_as_drawn(self):
        read = lambda *names: "".join((ROOT / "dashboards" / n).read_text(encoding="utf-8") for n in names)  # noqa: E731
        css = read("shared/xb_look.css", "shared/xb_headings.css", "shared/xb_charts.css", "hub/hub_look.css", "hub/hub_report.css")
        tokens = "--bg:#f6f4ee;--surface:#fff;--sunk:#f2f2f2;--ink:#1c1d1d;--muted:#6b6661;--line:#e3dfd2;--line-strong:#8c867d;--accent:#0f1e3d;--accent-soft:#eef1f7;--warn:#8a5300;--warn-soft:#fbf0dc;--ok:#1f513f;--navy:#0f1e3d;--on-navy:#fff;--on-navy-muted:#c9d2e3;--font-body:Arial"
        page = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>:root{%s}*{box-sizing:border-box}body{margin:0;padding:12px;font-family:Arial}h2,h3{margin:0}.scroll{overflow-x:auto}%s</style></head><body><main id="view">%s</main>
        <script>(async () => { while (!frameElement.style.width) await new Promise((r) => setTimeout(r, 20));
        const d = document, box = (n) => n.getBoundingClientRect(), all = (s) => [].slice.call(d.querySelectorAll(s));
        window.__xbt_result = { wide: d.documentElement.scrollWidth, tables: all('.scroll').map((n) => n.scrollWidth - n.clientWidth), tops: all('.rs-box').map((n) => Math.round(box(n).top)), cut: all('.rs-of > *, .rs-n b').filter((n) => n.scrollWidth > n.clientWidth + 1).length,
          months: all('.rs-months tbody tr').map((r) => { const b = box(r.querySelector('.rs-bar')); return { bar: [b.left, b.right, b.bottom], says: box(r.querySelector('.rs-b p')).top, status: box(r.querySelector('.rs-m')).left, figures: [].map.call(r.querySelectorAll('td.n'), (c) => ({ left: box(c).left, right: box(c).right, top: box(c).top, text: c.innerText.replace(/\\s+/g, ' ').trim() })) }; }), names: all('.rs-months thead th.n').map((n) => [box(n).left, box(n).right]), band: getComputedStyle(all('.rs-months thead th.n')[0]).backgroundColor, soft: getComputedStyle(d.querySelector('.rs-lines thead th')).backgroundColor,
          full: all('.rs-lines .scroll, .rs-lines table').map((n) => Math.round(box(n).width)), room: Math.round(box(d.querySelector('.rs-lines')).width),
          lines: all('.rs-lines table').map((n) => Math.round(box(n).left)), down: all('.rs-lines table').map((n) => [n.dataset.tkey, Math.round(box(n).top)]), bars: all('.rs-bar i').map((n) => Math.round(box(n).width)), big: parseFloat(getComputedStyle(d.querySelector('.rs-big')).fontSize) };
        window.__xbt_done = true; })();</script></body></html>""" % (tokens, css, self.page("2026-09"))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            wide, phone = (r["result"] for r in run_chrome(page, tmp, [("wide", 1280, 900), ("phone", 375, 800)], "report"))
        self.assertEqual(len(set(wide["tops"])), 1, "the four boxes stand in one line")
        self.assertEqual(phone["tops"], sorted(set(phone["tops"])), "and under each other on a phone")
        for got in (wide, phone):                 # table below table, each as wide as the card (#292 rows 297 and 298)
            self.assertEqual(len(set(got["lines"])), 1)
            self.assertEqual([k for k, _ in sorted(got["down"], key=lambda x: x[1])], ["rpt-before", "rpt-expenses", "rpt-marketing"], "in the order of the sum")
            self.assertEqual(set(got["full"]), {got["room"]})
            self.assertTrue(all(m["says"] >= m["bar"][2] for m in got["months"]), "the marketing by platform stands under the bar")
        self.assertEqual(wide["band"], wide["soft"], "the months have the band of every other table")
        for m in wide["months"]:                  # on a computer beside the bar, each under its own name
            self.assertTrue(all(f["left"] >= m["bar"][1] for f in m["figures"]), m)
            self.assertTrue(all(abs(f["right"] - n[1]) < 1 for f, n in zip(m["figures"], wide["names"])), (m, wide["names"]))
        for m in phone["months"]:                 # on a phone under it, each with its own name
            self.assertTrue(all(f["top"] >= m["says"] for f in m["figures"]), m)
            self.assertEqual(len({round(f["top"]) for f in m["figures"]}), 1, "in one line")
            for f, name in zip(m["figures"], ("Profit after fees ", "Marketing ", "Left after marketing ")):
                self.assertTrue(f["text"].startswith(name), f)
                self.assertLessEqual(f["right"], 375)
        for got, width in ((wide, 1280), (phone, 375)):
            self.assertLessEqual(got["wide"], width)
            self.assertTrue(all(x <= 0 for x in got["tables"]), got["tables"])
            self.assertEqual(got["cut"], 0)
            self.assertGreater(got["big"], 32)
            self.assertGreaterEqual(min(got["bars"]), 2)


if __name__ == "__main__":
    unittest.main()
