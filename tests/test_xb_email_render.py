"""Offline contract of the shared email renderer n8n-workflows/shared/xb_email_render.js.

The source file is loaded with the local Node runtime and called with fake data only (example.com
addresses, made-up customers and amounts). No n8n instance, Gmail account or network is used.

Covers: HTML escaping of every caller string (no element or attribute can come from input), the table-first
design of an alert without a report, the width at computer and phone size of one real report of every alert and
notice (in headless Chrome; tests/fixtures/email_reports.fake.fixture), the closed
`report` check, the MIME message (always a text/plain part), and that every
Code node copy matches the source (the generator's drift check).
"""

import base64
import contextlib
import copy
import email
import email.policy
import html as html_lib
import importlib.util
import io
import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from email_alert_samples import SAMPLES, joined  # noqa: E402
import email_subjects as want  # noqa: E402
import test_ap_approval_page as chrome  # noqa: E402
import test_xb_email_subjects as senders  # noqa: E402

SOURCE = ROOT / "n8n-workflows" / "shared" / "xb_email_render.js"
GENERATOR = ROOT / "n8n-workflows" / "scripts" / "generate_email_render.py"

HARNESS = r"""
const fs = require('fs');
const [sourcePath, casesPath] = process.argv.slice(2);
const R = require(sourcePath);
const cases = JSON.parse(fs.readFileSync(casesPath, 'utf8'));
process.stdout.write(JSON.stringify(cases.map((c) => {
  try {
    return { ok: true, out: R[c.fn](...c.args) };
  } catch (error) {
    return { ok: false, error: String(error.message) };
  }
})));
"""

# Printable ASCII strings that would change the page if they were not escaped.
HOSTILE = [
    "<script>alert(1)</script>",
    '"><img src=x onerror=alert(1)>',
    "' onmouseover='alert(1)",
    "&amp; &lt;b&gt; &#60;",
    "javascript:alert(1)",
    "{{ $json.secret }} ${process.env.X}",
    '</td></tr></table><a href="https://evil.example.com">click</a>',
    "<!-- note --><style>*{display:none}</style>",
    "<![CDATA[x]]> </title><title>x",
]


def load_generator():
    spec = importlib.util.spec_from_file_location("generate_email_render", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def report(**overrides):
    value = {
        "title": "Weekly AR/AP summary",
        "period": "Week of Mon 30 Nov 2026",
        "headline": "Customers owe SGD 48,250.00 overdue, SGD 3,120.00 less than last week.",
        "kpis": [
            {"label": "Customers overdue", "value": "SGD 48,250", "delta": "-3,120 vs last week", "tone": "pos"},
            {"label": "Customers with overdue", "value": "14", "tone": "none", "note": "6 owe SGD 2,000 or more"},
            {"label": "Suppliers overdue", "value": "SGD 2,150", "tone": "neg", "note": "2 suppliers"},
            {"label": "Due this week", "value": "SGD 12,400", "tone": "none"},
        ],
        "sections": [
            {"heading": "Customers overdue SGD 2,000 or more", "intro": "Largest first.", "kind": "table",
             "columns": [{"label": "Customer", "align": "left"}, {"label": "Overdue (SGD)", "align": "right"},
                         {"label": "Change", "align": "right"}],
             "rows": [
                 {"cells": ["Example Outdoor Club", "15,020.00", "-1,500.00"], "tag": "300-E01",
                  "sub": "Oldest 94 days", "bar": 31, "tones": ["none", "none", "pos"]},
                 {"cells": ["Sample Adventure School", "8,640.00", "+2,400.00"], "tag": "300-S07", "bar": 18,
                  "tones": ["none", "none", "neg"]},
                 {"cells": ["8 more customers under SGD 2,000", "8,940.00", "-3,520.00"], "style": "muted"},
                 {"cells": ["All customers overdue (14)", "48,250.00", "-3,120.00"], "style": "total"},
             ]},
            {"heading": "Suppliers to pay, by invoice due date", "kind": "table",
             "columns": [{"label": "Supplier", "align": "left"}, {"label": "Amount (SGD)", "align": "right"}],
             "rows": [
                 {"cells": ["Overdue, 2 suppliers", "2,150.00"], "style": "band_red"},
                 {"cells": ["Fake Gear Distributors", "1,400.00"], "tag": "400-F03", "style": "item"},
                 {"cells": ["Due this week", "12,400.00"], "style": "band_amber"},
                 {"cells": ["Due next week", "8,960.00"], "style": "band_navy"},
             ]},
            {"heading": "What to do", "kind": "bullets", "columns": [],
             "rows": [{"cells": ["Chase the two oldest customers."], "sub": "Both are over 60 days."}]},
        ],
        "notes": ["These figures are not yet checked against the AutoCount aging menus."],
    }
    value.update(overrides)
    return value


def brief_report(**overrides):
    """A table-first report (#117 email tables E1): status, Next, a badge column, a warn tone, a blank heading."""
    value = {
        "title": "Stock export: Drive copy not updated",
        "status": "FAIL",
        "period": "Fri 11 Dec 2026, 14:02 SGT",
        "headline": "The 14:00 stock run finished, but 2 steps failed. Drive still shows the 13:00 stock.",
        "kpis": [],
        "sections": [
            {"heading": "", "kind": "table",
             "columns": [{"label": "What", "align": "left"}, {"label": "Status", "align": "left", "badge": True},
                         {"label": "Count", "align": "right"}, {"label": "Action", "align": "left"}],
             "rows": [
                 {"cells": ["Drive delivery", "FAIL", "-", "Forward to Claude"]},
                 {"cells": ["Daily close file", "FAIL", "-", "None: the next run retries"]},
                 {"cells": ["Large balances", "WARN", "3 rows", "Check the items in AutoCount"],
                  "tones": ["none", "none", "warn", "none"], "sub": "Above the fake threshold", "tag": "AC2"},
             ]},
            {"heading": "Still fine", "intro": "Nothing to do.", "kind": "bullets", "columns": [],
             "rows": [{"cells": ["The hourly export itself ran."]}]},
        ],
        "next": "Forward this email to Claude.",
        "notes": ["AC2-STOCK | run 3f9a2c1b | runbook: stock_balance_hourly_runbook.md"],
    }
    value.update(overrides)
    return value


BRIEF_CTX = {"brand": "X-BOUNDARIES - OPS ALERT", "banner": "",
             "footer": ["AC2-STOCK | ERROR | daily_close_failed | XB automation: repeats within 60 minutes are folded"]}


CTX = {"brand": "X-BOUNDARIES - ACCOUNTS", "banner": "",
       "footer": ["Automatic notice from XB automation. Kind: AR_OVERDUE_WEEKLY | Ref: week:2026-11-30",
                  "Replies go to the accounts inbox."]}


def map_strings(value, fn, path=()):
    """Copy of `value` with every string replaced by fn(path, string)."""
    if isinstance(value, dict):
        return {k: map_strings(v, fn, path + (k,)) for k, v in value.items()}
    if isinstance(value, list):
        return [map_strings(v, fn, path + (i,)) for i, v in enumerate(value)]
    if isinstance(value, str):
        return fn(path, value)
    return value


# Fields that pick a colour or layout (enums) keep their value; every other string becomes hostile.
ENUM_KEYS = {"tone", "align", "kind", "style"}


def hostile_report(n):
    def swap(path, text):
        if path[-1] in ENUM_KEYS or (len(path) >= 2 and path[-2] == "tones"):
            return text
        return HOSTILE[(n + len(path) + len(text)) % len(HOSTILE)][:60]
    return map_strings(report(), swap)


class Page(HTMLParser):
    """Start tags with their attributes, comments, and the text a reader sees."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.comments, self.text = [], [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, tuple(attrs)))

    def handle_startendtag(self, tag, attrs):
        self.tags.append((tag, tuple(attrs)))

    def handle_comment(self, data):
        self.comments.append(data)

    def unknown_decl(self, data):
        self.comments.append(data)

    def handle_data(self, data):
        self.text.append(data)


def parse(html):
    page = Page()
    page.feed(html)
    page.close()
    return page


# The two fixed spans the renderer itself puts around a figure or a long word.
KEEP_SPANS = [("span", (("style", "white-space:nowrap"),)),
              ("span", (("style", "overflow-wrap:anywhere;word-break:break-word"),))]


# How closely a table is set follows the length of its text too: cell sides, text size, and what stays on one line.
CLOSER = [(re.compile(old), new) for old, new in (
    (r"\bpadding:(8px|6px) [24]px;", r"padding:\1 8px;"), (r"overflow-wrap:anywhere;word-break:break-word", "overflow-wrap:normal;word-break:normal"),
    (r"(?<=word-break:normal;)font-size:1[123]px", "font-size:13px"),
    (r"(?<=padding:6px 8px;)font-size:1[12]px", "font-size:12px"), (r"white-space:nowrap", ""), (r";+", ";"), (r";$", ""))]


def layout(page):
    """The start tags of a page without the spans around figures and long words, and with every table set at the
    loosest step: both follow the text."""
    def loosest(attrs):
        out = []
        for name, value in attrs:
            for old, new in CLOSER if name == "style" else ():
                value = old.sub(new, value)
            out.append((name, value))
        return tuple(out)
    return [(tag, loosest(attrs)) for tag, attrs in page.tags if (tag, attrs) not in KEEP_SPANS]


def decode_raw(raw):
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=email.policy.default)


@unittest.skipUnless(shutil.which("node"), "a Node runtime is required to load the shared renderer")
class EmailRenderTests(unittest.TestCase):
    def call(self, *cases, expect_ok=True):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            cases_path = Path(tmp) / "cases.json"
            cases_path.write_text(json.dumps([{"fn": fn, "args": list(args)} for fn, *args in cases]), encoding="utf-8")
            done = subprocess.run([shutil.which("node"), str(harness), str(SOURCE), str(cases_path)],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        results = json.loads(done.stdout)
        if expect_ok:
            for result in results:
                self.assertTrue(result["ok"], result)
            return [result["out"] for result in results]
        return results

    # ---- escaping ---- #
    def test_no_element_or_attribute_comes_from_a_report(self):
        (base,) = self.call(("xbRenderReport", report(), CTX))
        base_page = parse(base["html"])
        hostile = [hostile_report(n) for n in range(3)]
        hostile_ctx = {"brand": HOSTILE[2], "banner": "", "footer": [HOSTILE[1], HOSTILE[3]]}
        outs = self.call(*[("xbRenderReport", r, hostile_ctx) for r in hostile])
        allowed_tags = {"html", "head", "meta", "title", "body", "table", "tr", "td", "div", "span", "strong", "br",
                        "ul", "li"}
        for r, out in zip(hostile, outs):
            page = parse(out["html"])
            # The same elements and attributes as the benign report, in the same order: nothing came from input.
            self.assertEqual(layout(page), layout(base_page))
            self.assertEqual({tag for tag, _ in page.tags} - allowed_tags, set())
            self.assertEqual(page.comments, [])
            # Every hostile string reads back as plain text (KPI labels are shown in capitals).
            seen = "".join(page.text)
            shown = {h[:60] for h in HOSTILE}
            for text in {s for s in _strings(r) if s in shown} | {HOSTILE[1], HOSTILE[2], HOSTILE[3]}:
                self.assertTrue(text in seen or text.upper() in seen, text)
            self.assertNotIn("<script", out["html"].lower())
            self.assertNotIn("<img", out["html"].lower())
            self.assertNotIn("<a ", out["html"].lower())

    def test_banner_adds_one_fixed_row_and_no_input_markup(self):
        plain, with_banner = self.call(("xbRenderReport", report(), CTX),
                                       ("xbRenderReport", report(), {**CTX, "banner": HOSTILE[1]}))
        self.assertEqual(len(parse(with_banner["html"]).tags) - len(parse(plain["html"]).tags), 2)  # one tr, one td
        self.assertIn("&quot;&gt;&lt;img src=x onerror=alert(1)&gt;", with_banner["html"])

    def test_escape_covers_the_five_characters(self):
        (out,) = self.call(("xbEsc", "<a href=\"x\" title='y'>&</a>"))
        self.assertEqual(out, "&lt;a href=&quot;x&quot; title=&#39;y&#39;&gt;&amp;&lt;/a&gt;")

    def tokens(self):
        done = subprocess.run([shutil.which("node"), "-e",
                               "process.stdout.write(JSON.stringify(require(process.argv[1]).XB_TOKENS))", str(SOURCE)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    # ---- an alert without a report, in the table-first design (#325 row 28) ---- #
    def alert(self, lines, **opts):
        value = {"subject": "[ SIMBA Bills ] A Bill Needs a Check", "status": "WARN", "period": "23 Dec 2026 08:01 SGT",
                 "brand": "X-BOUNDARIES - OPS ALERT", "banner": "", "system": "SIMBA-INV", "next": "", "lines": lines,
                 "footer": ["SIMBA-INV | WARN | key | rule"]}
        value.update(opts)
        return ("xbRenderAlert", value)

    def test_an_alert_shows_the_navy_band_badge_table_next_box_and_small_print(self):
        (out,) = self.call(self.alert(SAMPLES["simba_review"]["request"]["lines"], next="Forward this email to Claude."))
        html = joined(out["html"])
        colour = self.tokens()["colour"]
        order = [html.index("background:" + colour["navy"] + ";padding:"), html.index(">X-BOUNDARIES - OPS ALERT</div>"),
                 html.index(">SIMBA Bills: A Bill Needs a Check</div>"), html.index(">WARN</span>"),
                 html.index("23 Dec 2026 08:01 SGT"), html.index("<strong>A SIMBA bill needs a person to check it.</strong>"),
                 html.index(">What</td>"), html.index(">Detail</td>"), html.index(">Reason</td>"), html.index(">Invoice</td>"),
                 html.index(">Drive</td>"), html.index(">Gmail</td>"),
                 html.index("<strong>Next:</strong> Forward this email to Claude.</div>"),
                 html.index("Codes: PDF_INVOICE_NUMBER_MISMATCH, SENDER_NOT_VERIFIED"),
                 html.index("<br>SIMBA-INV | WARN | key | rule</div>")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(html.count("A SIMBA bill needs a person"), 1, "the top line is not repeated in the table")

    def test_codes_leave_the_text_for_the_small_print_and_the_reader_gets_words(self):
        (out, prefixed) = self.call(
            self.alert(["Two problems.", "Reason: NO_PDF_LINK, SENDER_NOT_VERIFIED",
                        "AP_ROW_ID_INVALID (rows ending a1b): a row_id cell was changed by hand.",
                        "The row was not added (AP_ROW_MISSING).", "Sync STOP: uncertain_writes",
                        "Code: run_failed:step_failed | Part: shop | Run: 01234567",
                        "More: docs/ap_approvals.md, When it stops.", "Execution: 20481"]),
            self.alert(["Head.", "SB_ROWS_MOVED: rows were sorted."]))
        body, small = out["html"].split("border-top:", 1)
        for words in ("No PDF link, sender not verified", "AP row ID invalid (rows ending a1b)",
                      "A row ID cell was changed by hand.", "The row was not added (AP row missing).", "Uncertain writes"):
            self.assertIn(words, body)
        self.assertNotRegex("".join(parse(body).text), r"[A-Za-z]_[A-Za-z]")
        for code in ("NO_PDF_LINK", "SENDER_NOT_VERIFIED", "AP_ROW_ID_INVALID", "AP_ROW_MISSING", "uncertain_writes",
                     "Code: run_failed:step_failed | Part: shop | Run: 01234567",
                     "Runbook: docs/ap_approvals.md, When it stops", "Execution: 20481"):
            self.assertIn(code, small)
            self.assertNotIn(code, body)
        self.assertIn(">Rows moved</td>", prefixed["html"], "a prefix nobody knows is not shown")

    def test_only_codes_are_put_into_words(self):
        # File names, links, labels, bill and invoice numbers and dates must stay exactly as they were sent.
        kept = ["INV_2026_0123", "daily_summary_2026-12-23.json", "docs/ap_approvals.md", "Waiting_For_Folder",
                "https://drive.google.com/file/d/1FAKE_fake_FAKE/view", "S1234567890", "INV-2026-0123", "MATCH"]
        (out,) = self.call(self.alert(["Head.", *["See " + text + " first." for text in kept]]))
        seen = "".join(parse(out["html"]).text)
        for text in kept:
            self.assertIn("See " + text + " first.", seen)
        self.assertNotIn("Codes:", seen)

    def test_the_small_rules_for_plain_lines(self):
        def rows(*lines, **opts):
            (out,) = self.call(self.alert(["Head.", *lines], **opts))
            page = joined(out["html"])
            return page, re.findall(r'<tr valign="top"[^>]*><td[^>]*>(.*?)</td><td[^>]*>(.*?)</td></tr>', page)
        page, seen = rows("Look at some_code=3 and set MY_PROPERTY here.", keep=["MY_PROPERTY"])
        self.assertEqual(seen, [("Details", "Look at some code=3 and set MY_PROPERTY here.")])
        self.assertNotIn("Codes:", page, "a value and a word to type exactly are no codes")
        self.assertIn(";width:74%\">Detail</td>", page)
        for name in ("n8n stopped", "icebreaker sent a bill"):
            self.assertEqual(rows(name + ".")[1], [("Details", name + ".")], "a name keeps its small first letter")
        self.assertEqual(rows("A short line", "  and its rest.")[1], [("Details", "A short line and its rest.")])
        self.assertEqual(rows("One.", "", "Two.")[1], [("Details", "One."), ("Details", "Two.")])
        page, seen = rows("One.", headline="Given.")
        self.assertIn("<strong>Given.</strong>", page)
        self.assertEqual(seen, [("Details", "Head.<br>One.")])
        codes = ["CODE_" + letter * 2 for letter in "ABCDEFGHIJ"]
        self.assertIn("Codes: " + ", ".join(codes[:8]) + " and 2 more in the plain text of this email", rows("Reason: " + ", ".join(codes))[0])

    def test_the_first_column_wraps_even_when_it_is_a_number_column(self):
        value = brief_report(sections=[{"heading": "", "kind": "table", "columns": [{"label": "No", "align": "right"}, {"label": "Two", "align": "right"}],
                                        "rows": [{"cells": ["first cell text", "second cell text"]}]}])
        (out,) = self.call(("xbRenderReport", value, BRIEF_CTX))
        first, second = (re.search(r'<td align="right" style="([^"]*)">' + text, out["html"]).group(1) for text in ("first", "second"))
        self.assertNotIn("nowrap", first)
        self.assertIn("white-space:nowrap", second)

    def test_wrapped_lines_join_and_problem_lines_keep_their_help(self):
        def table(name):
            (out,) = self.call(self.alert(SAMPLES[name]["request"]["lines"]))
            rows = re.findall(r"<tr valign=[^>]*>((?:(?!</tr>).)*)</tr>", out["html"])
            return ["".join(parse(re.sub(r"<br>", "\n", cell)).text) for row in rows
                    for cell in re.findall(r"<td[^>]*>(.*?)</td>", row)]
        self.assertEqual(table("town_council"), [
            "Details", "It stopped before it handled any email. Nothing was filed or changed.",
            "What to do", "Open the failed execution in n8n (failed runs are kept) and fix the cause. If it was started by "
                          "new emails, run each one again as described in docs/town_council_notice_intake.md (Recovery)."])
        self.assertEqual(table("ap_approvals"), [
            "AP result file invalid (rows ending a1b, c2d)",
            "A result file from the AutoCount poster could not be used, so nothing was copied.\n"
            "Do nothing at first: after a passing Google error the next run (15 minutes) reads it again.\n"
            "If the alert comes back, check the poster on the AutoCount server.",
            "AP supplier ambiguous (rows ending e3f)",
            "Two supplier-table rows match one bill; change or delete one of them in the Suppliers tab.",
            "Details", "Only approved files are ever posted."])
        self.assertEqual(table("consign_notice")[:8], ["Supplier", "Example Brand", "Sales month", "Nov 2026",
                                                       "Invoice number", "INV-2026-0123", "Invoice date", "5 Dec 2026"])
        self.assertIn("One item has another quantity on the invoice.\nThe invoice total is not the report total.",
                      table("consign_notice"))

    def test_a_folder_path_to_copy_ends_where_it_ends(self):
        # The folder alert of the two intakes: the next line ran on behind the path, as if it were part of the folder name.
        def rows(*lines):
            (out,) = self.call(self.alert(["Head.", *lines]))
            return re.findall(r'<tr valign="top"[^>]*><td[^>]*>(.*?)</td><td[^>]*>(.*?)</td></tr>', joined(out["html"]))
        todo = "What to do: make every folder of this path that is not there yet, inside the parent folder, with exactly these names: "
        after = "Bill month 2027-01. Gmail message ...a1b, labelled Waiting for folder, left in the inbox."
        for path in ("2027/Example Unit", "Bills/2027", "2027"):
            with self.subTest(path=path):
                self.assertEqual(rows(todo + path, after), [("What to do", todo[len("What to do: m"):].join(["M", path])), ("Details", after)])
        # A sentence a caller wrapped still goes on, also when the next line starts with a name and a number came before.
        first, rest = "The check stopped at 08:01: 3 of the bills could not be read by the", "Example Brand reader. Nothing was filed."
        self.assertEqual(rows(first, rest), [("Details", first + " " + rest)])
        long = "What to do: open the failed execution in n8n, fix the cause and then run it again from"
        self.assertEqual(rows(long, "Intake Settings."), [("What to do", "O" + long[len("What to do: o"):] + " Intake Settings.")])

    def test_the_callers_own_next_step_wins_over_the_fixed_one(self):
        fixed = "Forward this email to Claude."
        for lines in (["Head.", "Next: call the shop."], ["Head.", "Next step: call the shop."],
                      ["Head.", "The sync stopped. Next: call the shop."]):
            (out,) = self.call(self.alert(lines, next=fixed))
            self.assertEqual(out["html"].count("<strong>Next:</strong>"), 1)
            self.assertIn("<strong>Next:</strong> Call the shop.</div>", out["html"])
        (none,) = self.call(self.alert(["Head."]))
        self.assertNotIn("<strong>Next:</strong>", none["html"])

    def test_no_element_or_attribute_comes_from_alert_lines(self):
        shape = ["Head %s", "", "WHY %s:", "- %s", "  - %s", "Hour: %s", "AP_ROW_MISSING: %s", "Next: %s", "Plain %s", "Code: %s"]
        base, *outs = self.call(self.alert([line.replace("%s", "x") for line in shape]),
                                *[self.alert([line.replace("%s", bad) for line in shape], subject=bad, brand=bad, footer=[bad], system=bad)
                                  for bad in HOSTILE])
        allowed = {"html", "head", "meta", "title", "body", "table", "tr", "td", "div", "span", "strong", "br"}
        self.assertEqual({tag for tag, _ in parse(base["html"]).tags} - allowed, set())
        for bad, out in zip(HOSTILE, outs):
            page = parse(out["html"])
            self.assertEqual({tag for tag, _ in page.tags} - allowed, set(), bad)
            self.assertEqual({name for _, attrs in page.tags for name, _ in attrs},
                             {name for _, attrs in parse(base["html"]).tags for name, _ in attrs}, bad)
            self.assertEqual(page.comments, [])
            self.assertIn("Head " + bad, "".join(page.text))

    def test_odd_input_still_gives_an_email(self):
        for lines in (["Only one line."], ["", "", "Late first line."], [""], ["--", "--"], ["x" * 300], ["a:"], ["- "], [": "]):
            (out,) = self.call(self.alert(lines))
            self.assertTrue(out["html"].startswith("<!doctype html>"), lines)
            self.assertNotIn("undefined", out["html"])

    def test_sgt_stamp(self):
        outs = self.call(("xbSgtStamp", 1796541000000), ("xbSgtStamp", 1798761599000))
        self.assertEqual(outs, ["6 Dec 2026 15:10 SGT", "1 Jan 2027 07:59 SGT"])
        (bad,) = self.call(("xbSgtStamp", None), expect_ok=False)
        self.assertEqual(bad, {"ok": False, "error": "bad time"})

    # ---- tier 2 report ---- #
    def test_report_renders_html_and_its_text_part(self):
        (out,) = self.call(("xbRenderReport", report(), {**CTX, "banner": "TEST: would go to DIRECTOR, cc ACCOUNTS_LEAD"}))
        text = out["text"].split("\n")
        self.assertEqual(text[:6], ["TEST: would go to DIRECTOR, cc ACCOUNTS_LEAD", "", "WEEKLY AR/AP SUMMARY",
                                    "Week of Mon 30 Nov 2026", "",
                                    "Customers owe SGD 48,250.00 overdue, SGD 3,120.00 less than last week."])
        for line in ("  Customers overdue .......... SGD 48,250 (-3,120 vs last week)",
                     "1. CUSTOMERS OVERDUE SGD 2,000 OR MORE",
                     "- Example Outdoor Club [300-E01]: Overdue (SGD) 15,020.00, Change -1,500.00",
                     "    Oldest 94 days",
                     "  All customers overdue (14): Overdue (SGD) 48,250.00, Change -3,120.00",
                     "Overdue, 2 suppliers: Amount (SGD) 2,150.00",
                     "  - Fake Gear Distributors [400-F03]: Amount (SGD) 1,400.00",
                     "3. WHAT TO DO", "- Chase the two oldest customers.", "Notes",
                     "- These figures are not yet checked against the AutoCount aging menus."):
            self.assertIn(line, text)
        self.assertEqual(text[-3:], ["--"] + CTX["footer"])
        html = joined(out["html"])
        for fragment in ("Weekly AR/AP summary</div>", ">1. Customers overdue SGD 2,000 or more</div>",
                         "width:31%", ">CUSTOMERS OVERDUE</div>", "-3,120 vs last week</span>", "&bull; These figures"):
            self.assertIn(fragment, html)
        self.assertLess(len(html), 80000)

    def test_bar_width_comes_only_from_a_checked_integer(self):
        bad = report()
        bad["sections"][0]["rows"][0]["bar"] = "31%;background:url(x)"
        bad["sections"][0]["rows"][1]["bar"] = 250
        (out,) = self.call(("xbRenderReport", bad, CTX))
        self.assertNotIn("url(", out["html"])
        self.assertNotIn("width:250%", out["html"])
        self.assertNotIn("width:31%", out["html"])

    def test_unknown_enum_values_fall_back_to_the_plain_style(self):
        bad = report()
        bad["kpis"][0]["tone"] = "red;font-size:99px"
        # A tile without a delta colours its value by tone: the fallback must hold there too.
        bad["kpis"].append({"label": "No delta", "value": "1", "tone": "blue;font-size:98px"})
        bad["sections"][0]["rows"][0]["style"] = "x\" onclick=\"y"
        bad["sections"][0]["rows"][0]["tones"] = ["</td>", "none", "none"]
        bad["sections"][0]["columns"][1]["align"] = "right\" onclick=\"y"
        (out,) = self.call(("xbRenderReport", bad, CTX))
        for leak in ("font-size:99px", "font-size:98px", "onclick", "</td>\"", "red;", "blue;"):
            self.assertNotIn(leak, out["html"])
        self.assertIn(">1</div>", out["html"], "the no-delta tile still renders")

    # ---- closed report check ---- #
    def test_a_full_report_and_each_inclusive_limit_pass(self):
        at_limit = report(
            title="t" * 200, headline="h" * 200, period="",
            kpis=[{"label": "l" * 60, "value": "v" * 60, "tone": "neg", "delta": "+" + "d" * 39, "note": "n" * 120}] * 4,
            notes=["n" * 200] * 4,
            sections=[{"heading": "s" * 120, "intro": "i" * 200, "kind": "table",
                       "columns": [{"label": "c" * 60, "align": "right"}] * 6,
                       "rows": [{"cells": ["x" * 20] * 6, "bar": b % 101, "tag": "t" * 40, "sub": "u" * 40,
                                 "style": "none", "tones": ["muted"] * 6} for b in range(25)]}] * 2,
        )
        bullets = report(sections=[{"heading": "h", "kind": "bullets", "columns": [], "rows": [{"cells": ["one"]}]}],
                         kpis=[], notes=[])
        outs = self.call(("xbReportProblem", report()), ("xbReportProblem", at_limit), ("xbReportProblem", bullets),
                         ("xbReportProblem", report(sections=[report()["sections"][0]] * 6)))
        self.assertEqual(outs, ["", "", "", ""])

    def test_each_broken_rule_gives_its_fixed_code(self):
        def change(fn):
            value = copy.deepcopy(report())
            fn(value)
            return value

        def row(**extra):
            return change(lambda r: r["sections"][0]["rows"][0].update(extra))

        cases = [
            ("NOTICE_REPORT_TYPE", None), ("NOTICE_REPORT_TYPE", []), ("NOTICE_REPORT_TYPE", "a report"),
            ("NOTICE_REPORT_TYPE", 7),
            ("NOTICE_REPORT_KEYS", change(lambda r: r.pop("notes"))),
            ("NOTICE_REPORT_KEYS", report(html="<b>x</b>")),
            ("NOTICE_REPORT_KEYS", report(__proto__={"polluted": True})),
            ("NOTICE_REPORT_KEYS", report(to="someone@example.com")),
            ("NOTICE_REPORT_KEYS", change(lambda r: r["kpis"][0].update(colour="#ff0000"))),
            ("NOTICE_REPORT_KEYS", change(lambda r: r["kpis"][0].pop("tone"))),
            ("NOTICE_REPORT_KEYS", change(lambda r: r["sections"][0].update(style="x"))),
            ("NOTICE_REPORT_KEYS", change(lambda r: r["sections"][0].pop("columns"))),
            ("NOTICE_REPORT_KEYS", change(lambda r: r["sections"][0]["columns"][0].update(width="90%"))),
            ("NOTICE_REPORT_KEYS", row(href="https://example.com")),
            ("NOTICE_REPORT_KEYS", change(lambda r: r["sections"][0]["rows"][0].pop("cells"))),
            ("NOTICE_REPORT_TYPE", report(title=5)), ("NOTICE_REPORT_TYPE", report(kpis={})),
            ("NOTICE_REPORT_TYPE", report(notes=[1])), ("NOTICE_REPORT_TYPE", report(sections=["x"])),
            ("NOTICE_REPORT_TYPE", row(cells=["a", 1, "b"])), ("NOTICE_REPORT_TYPE", row(bar="31")),
            ("NOTICE_REPORT_TYPE", row(bar=True)), ("NOTICE_REPORT_TYPE", row(tones="none")),
            ("NOTICE_REPORT_TYPE", row(sub=3)), ("NOTICE_REPORT_TYPE", change(lambda r: r["kpis"][0].update(value=48250))),
            ("NOTICE_REPORT_TEXT", report(title="")), ("NOTICE_REPORT_TEXT", report(title="   ")),
            ("NOTICE_REPORT_TEXT", report(title="t" * 201)), ("NOTICE_REPORT_TEXT", report(headline="café")),
            ("NOTICE_REPORT_TEXT", report(period="line\nbreak")), ("NOTICE_REPORT_TEXT", report(notes=["tab\there"])),
            ("NOTICE_REPORT_TEXT", row(cells=["x" * 121, "1", "2"])), ("NOTICE_REPORT_TEXT", row(cells=[" ", "1", "2"])),
            ("NOTICE_REPORT_TEXT", row(tag="t" * 41)), ("NOTICE_REPORT_TEXT", row(sub="")),
            ("NOTICE_REPORT_TEXT", change(lambda r: r["kpis"][0].update(label="l" * 61))),
            ("NOTICE_REPORT_TEXT", change(lambda r: r["sections"][0].update(heading=""))),
            ("NOTICE_REPORT_TEXT", change(lambda r: r["sections"][0]["columns"][0].update(label=""))),
            ("NOTICE_REPORT_LIMIT", report(kpis=report()["kpis"] + [report()["kpis"][0]])),
            ("NOTICE_REPORT_LIMIT", report(sections=[])),
            ("NOTICE_REPORT_LIMIT", report(sections=[report()["sections"][0]] * 7)),
            ("NOTICE_REPORT_LIMIT", report(notes=["n"] * 5)),
            ("NOTICE_REPORT_LIMIT", change(lambda r: r["sections"][0]["rows"].extend([{"cells": ["a", "b", "c"]}] * 22))),
            ("NOTICE_REPORT_LIMIT", change(lambda r: r["sections"][1].update(rows=[]))),
            ("NOTICE_REPORT_LIMIT", change(lambda r: r["sections"][0]["columns"].extend([{"label": "x", "align": "left"}] * 4))),
            ("NOTICE_REPORT_LIMIT", report(sections=[{"heading": "h", "kind": "table",
                                                      "columns": [{"label": "c", "align": "left"}] * 4,
                                                      "rows": [{"cells": ["x" * 120] * 4}] * 25}] * 6)),
            ("NOTICE_REPORT_VALUE", change(lambda r: r["kpis"][0].update(tone="good"))),
            ("NOTICE_REPORT_VALUE", change(lambda r: r["kpis"][0].update(delta="3,120 less"))),
            ("NOTICE_REPORT_VALUE", change(lambda r: r["sections"][0].update(kind="chart"))),
            ("NOTICE_REPORT_VALUE", change(lambda r: r["sections"][0]["columns"][0].update(align="center"))),
            ("NOTICE_REPORT_VALUE", row(style="bold")), ("NOTICE_REPORT_VALUE", row(bar=101)),
            ("NOTICE_REPORT_VALUE", row(bar=-1)), ("NOTICE_REPORT_VALUE", row(bar=31.5)),
            ("NOTICE_REPORT_VALUE", row(cells=["only one"])), ("NOTICE_REPORT_VALUE", row(tones=["none"])),
            ("NOTICE_REPORT_VALUE", row(tones=["none", "none", "red"])),
            ("NOTICE_REPORT_VALUE", report(sections=[{"heading": "h", "kind": "table", "columns": [],
                                                      "rows": [{"cells": []}]}])),
            ("NOTICE_REPORT_VALUE", report(sections=[{"heading": "h", "kind": "bullets",
                                                      "columns": [{"label": "c", "align": "left"}],
                                                      "rows": [{"cells": ["a"]}]}])),
            ("NOTICE_REPORT_VALUE", report(sections=[{"heading": "h", "kind": "bullets", "columns": [],
                                                      "rows": [{"cells": ["a"], "bar": 5}]}])),
        ]
        outs = self.call(*[("xbReportProblem", value) for _, value in cases])
        for (expected, value), out in zip(cases, outs):
            self.assertEqual(out, expected, json.dumps(value)[:160])

    # ---- table-first shape (#117 email tables E1) ---- #
    def test_table_first_fields_are_valid_and_older_reports_stay_valid(self):
        at_limit = brief_report(next="n" * 200, notes=["n" * 200] * 2,
                                sections=[{"heading": "", "kind": "table",
                                           "columns": [{"label": "c", "align": "left", "badge": True},
                                                       {"label": "d", "align": "left", "badge": False}],
                                           "rows": [{"cells": [w, "x"]} for w in ("FAIL", "WARN", "OK", "TO DO", "INFO",
                                                                                   "CHECK", "WAITING")]
                                           + [{"cells": ["OK", ""], "tones": ["warn", "warn"]}]}])
        statuses = [brief_report(status=s) for s in ("FAIL", "WARN", "OK", "TO DO", "INFO")]
        no_next = {k: v for k, v in brief_report().items() if k != "next"}
        old_with_next = report(next="Chase the two oldest customers.")
        outs = self.call(*[("xbReportProblem", r) for r in [brief_report(), at_limit, no_next, old_with_next, report()]
                           + statuses])
        self.assertEqual(outs, [""] * (5 + len(statuses)))

    def test_each_broken_table_first_rule_gives_its_fixed_code(self):
        def badge_cell(word):
            value = brief_report()
            value["sections"][0]["rows"][0]["cells"][1] = word
            return value

        def column(**extra):
            value = brief_report()
            value["sections"][0]["columns"][1].update(extra)
            return value

        cases = [
            ("NOTICE_REPORT_TYPE", brief_report(status=1)), ("NOTICE_REPORT_TYPE", brief_report(status=None)),
            ("NOTICE_REPORT_TYPE", brief_report(next=["x"])), ("NOTICE_REPORT_TYPE", column(badge="yes")),
            ("NOTICE_REPORT_TYPE", column(badge=1)),
            ("NOTICE_REPORT_VALUE", brief_report(status="DONE")), ("NOTICE_REPORT_VALUE", brief_report(status="fail")),
            ("NOTICE_REPORT_VALUE", brief_report(status="CHECK")), ("NOTICE_REPORT_VALUE", brief_report(status="TODO")),
            ("NOTICE_REPORT_VALUE", badge_cell("SHIPPED")), ("NOTICE_REPORT_VALUE", badge_cell("fail")),
            ("NOTICE_REPORT_VALUE", badge_cell(HOSTILE[0][:60])), ("NOTICE_REPORT_VALUE", badge_cell("FAIL ")),
            ("NOTICE_REPORT_VALUE", change_rows(brief_report(), 0, tones=["none", "none", "amber", "none"])),
            ("NOTICE_REPORT_TEXT", brief_report(next="")), ("NOTICE_REPORT_TEXT", brief_report(next="   ")),
            ("NOTICE_REPORT_TEXT", brief_report(next="n" * 201)), ("NOTICE_REPORT_TEXT", brief_report(next="café")),
            ("NOTICE_REPORT_TEXT", brief_report(next="line\nbreak")),
            # Only the table-first shape may leave a heading blank, and it keeps at most two notes (small print).
            ("NOTICE_REPORT_TEXT", report(sections=[dict(report()["sections"][0], heading="")])),
            ("NOTICE_REPORT_LIMIT", brief_report(notes=["one", "two", "three"])),
            ("NOTICE_REPORT_KEYS", column(width="90%")), ("NOTICE_REPORT_KEYS", brief_report(colour="#ff0000")),
            ("NOTICE_REPORT_KEYS", {k: v for k, v in brief_report().items() if k != "headline"}),
        ]
        outs = self.call(*[("xbReportProblem", value) for _, value in cases])
        for (expected, value), out in zip(cases, outs):
            self.assertEqual(out, expected, json.dumps(value)[:200])
        # An older report keeps its own limit of four notes.
        (four,) = self.call(("xbReportProblem", report(notes=["n"] * 4)))
        self.assertEqual(four, "")

    def test_no_element_or_attribute_comes_from_a_table_first_report(self):
        (base,) = self.call(("xbRenderReport", brief_report(), BRIEF_CTX))
        base_page = parse(base["html"])

        def hostile(n):
            def swap(path, text):
                # Enums and the closed status and badge words keep their value; every other string becomes hostile.
                if path[-1] in ENUM_KEYS | {"status"} or (len(path) >= 2 and path[-2] == "tones"):
                    return text
                if len(path) >= 2 and path[-2] == "cells" and path[-1] == 1 and path[1] == 0:
                    return text
                return HOSTILE[(n + len(path) + len(text)) % len(HOSTILE)][:60]
            value = map_strings(brief_report(), swap)
            value["sections"][0]["heading"] = HOSTILE[n]  # a non-blank heading adds one fixed div
            return value

        reports = [hostile(n) for n in range(3)]
        (with_heading,) = self.call(("xbRenderReport", dict(brief_report(), sections=[
            dict(brief_report()["sections"][0], heading="Problems"), brief_report()["sections"][1]]), BRIEF_CTX))
        ctx = {"brand": HOSTILE[2], "banner": "", "footer": [HOSTILE[1]]}
        outs = self.call(*[("xbRenderReport", r, ctx) for r in reports])
        for r, out in zip(reports, outs):
            page = parse(out["html"])
            self.assertEqual(layout(page), layout(parse(with_heading["html"])))
            self.assertEqual(page.comments, [])
            seen = "".join(page.text)
            for text in {s for s in _strings(r) if s in {h[:60] for h in HOSTILE}} | {HOSTILE[1], HOSTILE[2]}:
                self.assertIn(text, seen)
            for bad in ("<script", "<img", "<a ", "<style", "<!--"):
                self.assertNotIn(bad, out["html"].lower())
            # The text part carries the same strings as plain text.
            for text in (r["title"].upper(), r["headline"], r["next"], r["notes"][0]):
                self.assertIn(text, out["text"])
        self.assertEqual(len(layout(parse(with_heading["html"]))) - len(layout(base_page)), 1, "a blank heading adds nothing")

    def test_table_first_html_layout(self):
        (out,) = self.call(("xbRenderReport", brief_report(), BRIEF_CTX))
        html = joined(out["html"])
        tokens = self.tokens()
        colour = tokens["colour"]
        # Navy band: wordmark line, title, a square status badge and the period.
        band = html.index("background:" + colour["navy"] + ";padding:")
        badge = ('<span style="display:inline-block;background:' + colour["redBg"] + ";color:" + colour["red"]
                 + ";font-size:11px;font-weight:bold;letter-spacing:0.5px;padding:2px 6px;border:1px solid "
                 + colour["red"] + '">FAIL</span>')
        order = [band, html.index(">X-BOUNDARIES - OPS ALERT</div>"), html.index(">Stock export: Drive copy not updated</div>"),
                 html.index(badge), html.index(">Fri 11 Dec 2026, 14:02 SGT</span>"),
                 html.index("<strong>The 14:00 stock run finished"), html.index(">What</td>"),
                 html.index(">Still fine</div>"), html.index("<strong>Next:</strong> Forward this email to Claude.</div>"),
                 html.index(">AC2-STOCK | run 3f9a2c1b | runbook: stock_balance_hourly_runbook.md<br>AC2-STOCK | ERROR")]
        self.assertEqual(order, sorted(order))
        # Row status cells are square badges from the closed words; WARN is amber.
        self.assertEqual(html.count(badge), 3, "header plus two FAIL rows")
        self.assertIn('border:1px solid ' + colour["amber"] + '">WARN</span>', html)
        # Plain headings (no numbers), no Notes box (notes are small print), no rounded corners anywhere.
        self.assertNotIn(">1. ", html)
        self.assertNotIn(">Notes</strong>", html)
        self.assertNotIn("border-radius", html)
        self.assertIn("color:" + colour["amber"] + ';">3 rows</td>', html, "cell tone warn is amber")
        self.assertLess(len(html), 80000)

    def test_text_columns_wrap_and_numbers_and_badges_stay_on_one_line(self):
        # G0 section 2 item 5: every non-first cell was white-space:nowrap, so a text column ran off a phone screen.
        (brief, old) = self.call(("xbRenderReport", brief_report(), BRIEF_CTX), ("xbRenderReport", report(), CTX))

        def cells(html, text):
            return [m.group(1) for m in re.finditer(r'<td(?: align="right")? style="([^"]*)">' + re.escape(text), html)]

        for style in cells(brief["html"], "Forward to Claude") + cells(brief["html"], "Action<") \
                + cells(brief["html"], "Drive delivery"):
            self.assertNotIn("white-space:nowrap", style)
        for style in cells(brief["html"], "3 rows") + cells(brief["html"], "Count<") + cells(brief["html"], "Status<") \
                + cells(brief["html"], "<span"):
            self.assertIn("white-space:nowrap", style)
        self.assertTrue(cells(brief["html"], "<span"))
        # An older report: its right-aligned figures stay on one line, its text stays wrapping.
        for style in cells(old["html"], "15,020.00") + cells(old["html"], "-1,500.00"):
            self.assertIn("white-space:nowrap", style)
        for style in cells(old["html"], "Example Outdoor Club"):
            self.assertNotIn("white-space:nowrap", style)

    def test_dates_amounts_and_invoice_numbers_never_break_over_two_lines(self):
        figures = ["Fri 11 Dec 2026", "11 Dec 2026", "2026-12-11", "Nov 2026", "14:02 SGT", "S$ 1,234.50",
                   "SGD 48,250.00", "-S$1,000.06", "INV-2026-0123", "300-T001", "PI-26/0123"]
        value = brief_report(headline="Pay SGD 48,250.00 by 11 Dec 2026.", next="Pay INV-2026-0123.")
        value["sections"][0]["rows"] = [{"cells": ["Bill " + f + " is late", "FAIL", "-", "See " + f + "."]} for f in figures]
        (out,) = self.call(("xbRenderReport", value, BRIEF_CTX))
        keep = '<span style="white-space:nowrap">%s</span>'
        for f in figures:
            self.assertIn("Bill " + keep % f + " is late", out["html"])
            self.assertIn("See " + keep % f + ".", out["html"])
        self.assertIn("Pay " + keep % "SGD 48,250.00" + " by " + keep % "11 Dec 2026" + ".", out["html"])
        self.assertIn("Pay " + keep % "INV-2026-0123" + ".", out["html"])
        # The small print and its ref stay one plain string: the inbox check reads the last line.
        self.assertIn(BRIEF_CTX["footer"][0] + "</div>", out["html"])

    def test_a_table_is_set_closer_only_as_far_as_a_phone_needs(self):
        def table(*cells, right=()):
            value = brief_report()
            value["sections"] = [{"heading": "", "kind": "table", "rows": [{"cells": list(cells)}], "columns": [
                {"label": "Col", "align": "right" if i in right else "left"} for i in range(len(cells))]}]
            return value
        code, reply = "sign_up_without_member", "c-00000000000000000001"
        roomy, codes, close, small, never = (out["html"] for out in self.call(*(("xbRenderReport", v, BRIEF_CTX) for v in (
            table("Export", code), table(code, reply, code, "11 Dec 2026"), table("Shopee, 11 Dec 2026", *["S$1,234.56"] * 2, right=(1, 2)),
            table("Nov 2026, Lazada", *["S$10,000.00"] * 3, right=(1, 2, 3)), table(*["S$1,000,000,000.00"] * 4, right=(1, 2, 3))))))
        split = '<span style="overflow-wrap:anywhere;word-break:break-word">%s</span>'
        # A code of 22 characters stays whole where there is room and may break where there is none. A date never does.
        self.assertIn(">" + code + "</td>", roomy)
        for word in (code, reply):
            self.assertIn(split % word, codes)
        self.assertIn('<span style="white-space:nowrap">11 Dec 2026</span>', codes)
        self.assertNotIn("padding:8px 4px", roomy)
        self.assertNotIn("padding:8px 4px", close)
        self.assertIn("padding:8px 4px", small)
        self.assertIn('<span style="white-space:nowrap">S$10,000.00</span>', small)
        # The indent of an item row counts: the same words fit without it.
        flat = table("M" * 14, "1" * 11, right=(1,))
        flat, item = (out["html"] for out in self.call(("xbRenderReport", flat, BRIEF_CTX),
                                                       ("xbRenderReport", change_rows(flat, 0, style="item"), BRIEF_CTX)))
        self.assertIn("padding:8px 8px", flat)
        self.assertIn("padding:6px 4px;border", item)
        # Amounts that no phone has room for: they break before the email gets wider than the screen.
        self.assertIn("S$1,000,000,000.00", joined(never))

    def test_a_report_over_the_size_limit_is_drawn_again_without_the_marks_around_figures(self):
        # The restock email at its limits, with sizes that look like bill numbers: 80,000 characters is the cap.
        size = "28/30 0 of 3; 30/30 1 of 4; 30/32 2 of 5; " * 5
        table = lambda heading, numbers, rows: {"heading": heading, "kind": "table", "intro": "i" * 200, "columns": [
            {"label": label, "align": "right" if i else "left"} for i, label in enumerate(["Item", "Stock", "Level", "More"][:numbers + 1])],
            "rows": [{"cells": ["Example Trek Pants Regular, Dark Navy"] + ["12,345,678"] * numbers, "tag": "New", "sub": size[:200]}] * rows}
        value = brief_report(sections=[table("Order, nothing on order yet", 2, 20), table("Order, already on order", 3, 20),
                                       table("Move stock", 3, 20), table("By place", 3, 7)])
        one, big, after = self.call(("xbReportProblem", value), ("xbRenderReport", value, BRIEF_CTX), ("xbRenderReport", brief_report(), BRIEF_CTX))
        self.assertIn(one["out"] if isinstance(one, dict) else one, ("", None))
        self.assertLessEqual(len(big["html"]), 80000)
        self.assertEqual(big["html"].count("Example Trek Pants Regular, Dark Navy"), 67)
        self.assertNotIn('<span style="white-space:nowrap">28/30</span>', big["html"])
        self.assertIn(size[:200], big["text"])
        # The next report has its marks again.
        self.assertIn('<span style="white-space:nowrap">', after["html"])

    def test_table_first_text_part_comes_from_the_same_model(self):
        (out,) = self.call(("xbRenderReport", brief_report(), BRIEF_CTX),)
        self.assertEqual(out["text"].split("\n"), [
            "STOCK EXPORT: DRIVE COPY NOT UPDATED",
            "FAIL | Fri 11 Dec 2026, 14:02 SGT",
            "",
            "The 14:00 stock run finished, but 2 steps failed. Drive still shows the 13:00 stock.",
            "",
            "What | Status | Count | Action",
            "- Drive delivery | FAIL | - | Forward to Claude",
            "- Daily close file | FAIL | - | None: the next run retries",
            "- Large balances [AC2] | WARN | 3 rows | Check the items in AutoCount",
            "    Above the fake threshold",
            "",
            "STILL FINE",
            "Nothing to do.",
            "- The hourly export itself ran.",
            "",
            "Next: Forward this email to Claude.",
            "",
            "--",
            "AC2-STOCK | run 3f9a2c1b | runbook: stock_balance_hourly_runbook.md",
            BRIEF_CTX["footer"][0],
        ])
        # The banner, figures and an empty period follow the same model; the same call through xbReportText agrees.
        kpis = [{"label": "Net sales", "value": "SGD 12,341", "delta": "+8.1%", "tone": "pos"}]
        (banner, direct) = self.call(
            ("xbRenderReport", brief_report(period="", kpis=kpis, status="INFO"), {**BRIEF_CTX, "banner": "TEST: x"}),
            ("xbReportText", brief_report(), BRIEF_CTX))
        self.assertEqual(banner["text"].split("\n")[:8], ["TEST: x", "", "STOCK EXPORT: DRIVE COPY NOT UPDATED", "INFO",
                                                          "", brief_report()["headline"], "", "  Net sales: SGD 12,341 (+8.1%)"])
        self.assertEqual(direct, out["text"])

    def test_a_report_without_status_keeps_its_layout(self):
        # Unchanged callers (the weekly AR/AP summary, the weekly sales reports) keep numbered sections, the Notes box
        # and their text part; `next` alone adds the Next box and line.
        plain, with_next = self.call(("xbRenderReport", report(), CTX),
                                     ("xbRenderReport", report(next="Chase the two oldest customers."), CTX))
        self.assertIn(">1. Customers overdue SGD 2,000 or more</div>", joined(plain["html"]))
        self.assertIn(">Notes</strong>", plain["html"])
        self.assertNotIn("<strong>Next:</strong>", plain["html"])
        self.assertNotIn("Next:", plain["text"])
        self.assertIn("<strong>Next:</strong> Chase the two oldest customers.</div>", with_next["html"])
        self.assertEqual(with_next["text"].split("\n")[-6:-2], ["", "Next: Chase the two oldest customers.", "", "--"])
        self.assertEqual(with_next["text"].replace("\n\nNext: Chase the two oldest customers.", ""), plain["text"])

    def test_brief_helper_builds_a_valid_report(self):
        opts = {"title": "Stock export: Drive copy not updated", "status": "FAIL", "when": "Fri 11 Dec 2026, 14:02 SGT",
                "topline": "2 steps failed.", "next": "Forward this email to Claude.", "small": "AC2-STOCK | run 3f9a2c1b",
                "rows": [{"what": "Drive delivery", "status": "FAIL", "action": "Forward to Claude"},
                         {"what": "Large balances", "status": "WARN", "count": 3, "action": "Check AutoCount"},
                         {"what": "Daily close file", "status": "", "count": ""}]}
        built, bare, health = self.call(
            ("xbBrief", opts),
            ("xbBrief", {k: v for k, v in opts.items() if k not in ("when", "next", "small")}),
            ("xbBrief", {**opts, "columns": ["Job", "Status", "Since", "What is wrong"], "heading": "Jobs",
                         "small": ["Paused: none.", "HEALTH | record health_2026-12-11.json"], "next": ""}))
        self.assertEqual(built, {
            "title": opts["title"], "status": "FAIL", "period": opts["when"], "headline": "2 steps failed.", "kpis": [],
            "sections": [{"heading": "", "kind": "table",
                          "columns": [{"label": "What", "align": "left"}, {"label": "Status", "align": "left", "badge": True},
                                      {"label": "Count", "align": "right"}, {"label": "Action", "align": "left"}],
                          "rows": [{"cells": ["Drive delivery", "FAIL", "-", "Forward to Claude"]},
                                   {"cells": ["Large balances", "WARN", "3", "Check AutoCount"]},
                                   {"cells": ["Daily close file", "", "-", ""]}]}],
            "notes": ["AC2-STOCK | run 3f9a2c1b"], "next": "Forward this email to Claude."})
        self.assertEqual((bare["period"], bare["notes"]), ("", []))
        self.assertNotIn("next", bare)
        self.assertEqual([c["label"] for c in health["sections"][0]["columns"]], ["Job", "Status", "Since", "What is wrong"])
        self.assertEqual((health["sections"][0]["heading"], health["notes"]),
                         ("Jobs", ["Paused: none.", "HEALTH | record health_2026-12-11.json"]))
        self.assertNotIn("next", health)
        self.assertEqual(self.call(*[("xbReportProblem", r) for r in (built, bare, health)]), ["", "", ""])
        # A bad value from a caller is not fixed up here: the sender's check refuses it.
        (bad,) = self.call(("xbBrief", {**opts, "rows": [{"what": "x", "status": "SHIPPED"}]}))
        (code,) = self.call(("xbReportProblem", bad))
        self.assertEqual(code, "NOTICE_REPORT_VALUE")

    # ---- MIME ---- #
    def mime(self, **overrides):
        value = {"to": "director@example.com", "cc": "accounts-lead@example.com", "replyTo": "accounts@example.com",
                 "subject": "[ Accounts ] Overdue Customers, Week of 7 Dec 2026", "date": "Mon, 07 Dec 2026 01:30:00 +0000",
                 "text": "Line one\n\n- 300-T001 Example Customer: SGD 12,345.67\n" + "x" * 300,
                 "html": "<!doctype html><html><body><p>Hi</p></body></html>"}
        value.update(overrides)
        return value

    def test_mime_has_text_then_html_and_fixed_headers(self):
        (raw,) = self.call(("xbBuildMime", self.mime()))
        self.assertRegex(raw, r"^[A-Za-z0-9_-]+$")
        msg = decode_raw(raw)
        self.assertEqual(msg.get_content_type(), "multipart/alternative")
        self.assertEqual((msg["To"], msg["Cc"], msg["Reply-To"]),
                         ("director@example.com", "accounts-lead@example.com", "accounts@example.com"))
        self.assertEqual(msg["Subject"], "[ Accounts ] Overdue Customers, Week of 7 Dec 2026")
        self.assertEqual(msg["Date"].datetime.isoformat(), "2026-12-07T01:30:00+00:00")
        self.assertIsNone(msg["Bcc"])
        parts = list(msg.iter_parts())
        self.assertEqual([p.get_content_type() for p in parts], ["text/plain", "text/html"])
        self.assertEqual([p.get_content_charset() for p in parts], ["utf-8", "utf-8"])
        self.assertEqual(parts[0].get_content().replace("\r\n", "\n"), self.mime()["text"])
        self.assertEqual(parts[1].get_content().replace("\r\n", "\n"), self.mime()["html"])
        body = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("ascii")
        self.assertTrue(all(len(line) <= 998 for line in body.split("\r\n")))
        self.assertNotIn("\n", body.replace("\r\n", ""))

    def test_mime_without_html_is_text_only_and_empty_cc_is_left_out(self):
        (raw,) = self.call(("xbBuildMime", self.mime(html="", cc="")))
        msg = decode_raw(raw)
        self.assertEqual(msg.get_content_type(), "text/plain")
        self.assertFalse(msg.is_multipart())
        self.assertIsNone(msg["Cc"])
        self.assertEqual(msg.get_content().replace("\r\n", "\n"), self.mime()["text"])

    def test_mime_refuses_header_injection_and_encodes_unicode(self):
        results = self.call(("xbBuildMime", self.mime(subject="ok\r\nBcc: spy@example.com")),
                            ("xbBuildMime", self.mime(to="a@example.com\nBcc: spy@example.com")),
                            ("xbBuildMime", self.mime(replyTo="ré@example.com")),
                            ("xbBuildMime", self.mime(cc="a@example.com, b@example.com")),
                            ("xbBuildMime", self.mime(subject="Café report \U0001F600")), expect_ok=False)
        self.assertEqual([r["ok"] for r in results], [False, False, False, True, True])
        msg = decode_raw(results[4]["out"])
        self.assertEqual(msg["Subject"], "Café report \U0001F600")
        self.assertEqual(decode_raw(results[3]["out"])["Cc"], "a@example.com, b@example.com")
        # The non-ASCII subject goes out as one RFC 2047 encoded word, never as raw UTF-8 (G2 S1 Low 3).
        head = base64.urlsafe_b64decode(results[4]["out"] + "=" * (-len(results[4]["out"]) % 4)).split(b"\r\n\r\n")[0]
        encoded = "=?UTF-8?B?" + base64.b64encode("Café report \U0001F600".encode("utf-8")).decode() + "?="
        self.assertIn(b"\r\nSubject: " + encoded.encode() + b"\r\n", head)
        self.assertTrue(head.isascii())
        # A space inside an address is refused (only ", " between addresses is allowed).
        (spaced,) = self.call(("xbBuildMime", self.mime(to="a b@example.com")), expect_ok=False)
        self.assertEqual(spaced, {"ok": False, "error": "bad address To"})

    def test_raw_uses_the_base64url_alphabet_only(self):
        # The message itself is ASCII (its parts are base64), so "+" and "/" in standard base64 come only from a
        # ">" or "?" at every third byte: three of each in a row in the subject make sure both appear.
        (raw,) = self.call(("xbBuildMime", self.mime(subject="Check ???>>> now")))
        self.assertRegex(raw, r"^[A-Za-z0-9_-]+$")
        standard = base64.b64encode(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))).decode()
        self.assertIn("+", standard)
        self.assertIn("/", standard)
        self.assertEqual(standard.rstrip("=").replace("+", "-").replace("/", "_"), raw)

    def test_utf8_and_base64_match_python(self):
        samples = ["", "a", "ab", "abc", "Café", "€ 12", "\U0001F600 grin", "x" * 1000, "\ud800 lone"]
        outs = self.call(*[("xbUtf8", s) for s in samples], *[("xbBase64", list(range(n))) for n in range(5)])
        for s, out in zip(samples, outs):
            self.assertEqual(bytes(out), s.encode("utf-8", errors="replace").replace(b"?", "�".encode()), s)
        for n, out in enumerate(outs[len(samples):]):
            self.assertEqual(out, base64.b64encode(bytes(range(n))).decode())

    def test_mail_date_is_rfc_5322_utc(self):
        (out,) = self.call(("xbMailDate", 1796607000000))
        self.assertEqual(out, "Mon, 07 Dec 2026 01:30:00 +0000")

    # ---- one source, generated copies ---- #
    def test_every_colour_font_and_size_lives_in_the_token_block(self):
        # One place for the brand guide to change: the builders hold no colour, font or size of their own.
        text = SOURCE.read_text(encoding="utf-8")
        outside = text
        for table in ("XB_TOKENS", "XB_BOARD_TOKENS"):  # the scoreboard adds its own, beside the shared one
            start = outside.index("const %s = {" % table)
            outside = outside[:start] + outside[outside.index("\n};\n", start):]
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", outside), [])
        self.assertEqual(re.findall(r"\b[0-9]+(?:\.[0-9]+)?px\b", outside), [])
        self.assertEqual(re.findall(r"Arial|Helvetica|sans-serif|serif'", outside), [])
        style_number = r"(?<![\w-])(?:font-size|line-height|letter-spacing|padding(?:-[a-z]+)?|margin(?:-[a-z]+)?|" \
                       r"border(?:-[a-z]+)*|width|height|max-width):[1-9][0-9.]*(?![0-9.%])"
        self.assertEqual(re.findall(style_number, outside), [])
        self.assertIn("const XB_FONT = 'font-family:' + XB_F.family + ';';", outside)
        tokens = self.tokens()
        self.assertEqual(set(tokens), {"colour", "font", "size", "space", "fit", "tone", "severity", "status"})
        for name, value in tokens["colour"].items():
            self.assertRegex(value, r"^#[0-9a-f]{6}$", name)
        for names in tokens["tone"].values():
            for name in names:
                self.assertIn(name, tokens["colour"])
        for word, tone in tokens["status"].items():
            self.assertIn(tone, tokens["tone"], word)

    def test_the_generator_says_when_energygrids_own_copy_is_behind(self):
        # EnergyGrid's copy ships in its own pull request. On 27 Dec 2026 nobody was told, and other pull requests went red.
        command = "python tests/test_energygrid_owner_email_workflow.py --write-design"
        generator = load_generator()
        blocks, render = generator.source_blocks(), generator.render_workflow
        file_name, nodes = generator.ENERGYGRID
        # Right after EnergyGrid took the shared code over, whatever its copy holds today.
        up_to_date = render(ROOT / "n8n-workflows" / file_name, nodes, blocks)[1]

        def rendered(path, targets, given):
            current, generated = render(path, targets, given)
            return (up_to_date if path.name == file_name else current), generated

        for changed, told in (("design", True), ("render", True), ("subject", False), (None, False)):
            with self.subTest(changed=changed):
                source = {name: text.replace("\n", "\n// changed\n", 1) if name == changed else text for name, text in blocks.items()}
                said = io.StringIO()
                with mock.patch.multiple(generator, source_blocks=lambda: source, render_workflow=rendered), contextlib.redirect_stdout(said):
                    self.assertEqual(generator.main(["generate", "--check"]), 1 if changed else 0)
                self.assertEqual(command in said.getvalue(), told, said.getvalue())

    def test_every_code_node_copy_matches_the_source(self):
        done = subprocess.run([sys.executable, str(GENERATOR), "--check"], capture_output=True, text=True, timeout=60,
                              cwd=ROOT)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        generator = load_generator()
        blocks = generator.source_blocks()
        self.assertEqual(set(blocks), {"report-check", "board-check", "design", "render", "board", "brief", "subject"})
        used = {name for nodes in generator.TARGETS.values() for names in nodes.values() for name in names}
        # "brief" (xbBrief) is the caller helper: the generator copies it into each caller listed in TARGETS
        # (the daily health check, email tables E2, and the three AC2 alerts, E3a). The senders use the others;
        # no block is shipped unused.
        self.assertEqual(used, set(blocks), "every block is used by some Code node")
        self.assertEqual(generator.SCRIPT_TARGETS, {"apps-script/xb_heartbeat_watch/Code.js": ["design"]})
        self.assertEqual(generator.TARGETS["xb_daily_health.workflow.json"], {"Judge And Build Email": ["brief"]})
        for name in ("ac2_stock_alert.workflow.json", "ac2_arap_alert.workflow.json", "ac2_sales_alert.workflow.json"):
            self.assertEqual(generator.TARGETS[name], {"Validate Alert Event": ["brief"]}, name)
        self.assertEqual(generator.TARGETS["ops_alert_email.workflow.json"],
                         {"Validate Alert Request": ["report-check"], "Decide Fold Or Send": ["subject"],
                          "Render Email": ["design", "render"]})
        self.assertEqual(generator.TARGETS["accounts_notice_email.workflow.json"],
                         {"Validate Notice Request": ["report-check", "board-check", "subject"],
                          "Render Email": ["design", "render", "board"]})
        # Only the way of the two All channels sales emails knows the scoreboard; every other sender stays as it is.
        self.assertEqual({name for name, nodes in generator.TARGETS.items() if "board" in " ".join(sum(nodes.values(), []))},
                         {"accounts_notice_email.workflow.json", "sales_weekly_send.workflow.json"})
        # "brief" (xbBrief) is the caller helper (#117 email tables E3b): only alert callers carry it, never a
        # sender, and every node that carries it calls it.
        for file_name, nodes in generator.TARGETS.items():
            workflow = json.loads((ROOT / "n8n-workflows" / file_name).read_text(encoding="utf-8"))
            for node_name, names in nodes.items():
                if "brief" not in names:
                    continue
                with self.subTest(workflow=file_name, node=node_name):
                    self.assertEqual(names, ["brief"])
                    node = next(n for n in workflow["nodes"] if n["name"] == node_name)
                    code = node["parameters"]["jsCode"]
                    self.assertGreater(code.count("xbBrief("), 1, "the node copies xbBrief and calls it")
        for block in blocks.values():
            self.assertTrue(block.isascii())
            self.assertNotIn("module.exports", block)
            self.assertNotIn("require(", block)

    def test_the_drift_check_catches_an_edited_copy(self):
        generator = load_generator()
        blocks = generator.source_blocks()
        edited = blocks["render"].replace("XB_MAX_HTML = 80000", "XB_MAX_HTML = 90000")
        self.assertNotEqual(generator.apply_blocks("a\n" + edited + "\nb", ["render"], blocks), "a\n" + edited + "\nb")
        self.assertEqual(generator.apply_blocks("a\n" + edited + "\nb", ["render"], blocks), "a\n" + blocks["render"] + "\nb")
        with self.assertRaises(ValueError):
            generator.apply_blocks("no markers here", ["render"], blocks)


PHONES = (360, 375, 412)
COMPUTER = 1280
LAYOUT = r"""<!doctype html><meta charset="utf-8"><body><pre id="out">pending</pre><script>
const cases = %s;
const run = async () => {
  const out = [];
  for (const c of cases) {
    const frame = document.createElement('iframe');
    frame.style.cssText = 'border:0;height:1200px;width:' + c.width + 'px';
    const ready = new Promise((resolve) => { frame.onload = resolve; });
    frame.srcdoc = c.html;
    document.body.appendChild(frame);
    await ready;
    const doc = frame.contentDocument;
    const lines = (node) => new Set([...node.getClientRects()].map((r) => Math.round(r.top))).size;
    // Every figure of the page, found again in the finished text, whatever markup it has.
    const broken = [];
    const cut = [];
    const figure = new RegExp(c.figure, 'g');
    // The text of one line of the source: pieces next to each other in the same cell, up to a <br>.
    let pieces = [];
    const check = () => {
      const text = pieces.map((node) => node.data).join('');
      const at = (index) => {
        for (const node of pieces) {
          if (index <= node.data.length) return [node, index];
          index -= node.data.length;
        }
      };
      for (const m of text.matchAll(figure)) {
        const range = doc.createRange();
        range.setStart(...at(m.index));
        range.setEnd(...at(m.index + m[0].length));
        if (lines(range) > 1) broken.push(m[0]);
      }
      // A word cut in the middle: short enough for every step of the table rules, so it never has to be.
      for (const node of pieces) {
        for (const m of node.data.matchAll(/(?<!\S)[A-Za-z]{2,8}(?=[.,:;]?(?:\s|$))/g)) {
          const range = doc.createRange();
          range.setStart(node, m.index);
          range.setEnd(node, m.index + m[0].length);
          if (lines(range) > 1) cut.push(m[0]);
        }
      }
      pieces = [];
    };
    const block = (node) => node.parentElement.closest('td,div,li');
    const walk = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    for (let node = walk.nextNode(); node; node = walk.nextNode()) {
      if (node.nodeName === 'BR' || (node.nodeType === 3 && pieces.length && block(node) !== block(pieces[0]))) check();
      if (node.nodeType === 3) pieces.push(node);
    }
    check();
    out.push({ name: c.name, width: c.width, scroll: doc.documentElement.scrollWidth,
      card: Math.round(doc.querySelector('table').getBoundingClientRect().width), broken, cut });
    frame.remove();
  }
  document.getElementById('out').textContent = JSON.stringify(out);
};
run().catch((error) => { document.getElementById('out').textContent = JSON.stringify({ error: String(error) }); });
</script></body>"""
FIGURE = (r"-?(?:SGD |S\$ ?)[\d,]+(?:\.\d+)?|(?:\b[A-Z][a-z]{2} )?\b\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b(?: \d{4})?|"
          r"\b\d{4}-\d\d-\d\d\b(?!\.json)|\bINV-[\d-]+\d")


# One real report of every alert title, notice and daily health result, as its own workflow or script built it from the
# made-up data of its tests: {system or notice kind: {title: report}}.
REPORTS = json.loads((ROOT / "tests" / "fixtures" / "email_reports.fake.fixture").read_text(encoding="utf-8"))
# The notice kinds that send a report. These others only send lines.
LINES_ONLY = {"INTAKE_TRIAL", "CONSIGN_MATCH", "CONSIGN_REVIEW"}
# The sender builds the report of these two again from their facts, so the test does too.
FROM_FACTS = {"AP_APPROVE", "AP_POSTED"}
NOTICE_SHORT = {kind: short for kind, short, _ in want.NOTICES if kind not in LINES_ONLY | FROM_FACTS}
# The workflows that build a report themselves, and the alert systems they send it for (none: a notice).
REPORT_BUILDERS = {
    "ac2_arap_alert": ["AC2-ARAP"], "ac2_sales_alert": ["AC2-SALES"], "ac2_stock_alert": ["AC2-STOCK"],
    "courier_statement_alert": ["COURIER"], "energygrid_local_failure_monitor": ["ENERGYGRID"],
    "marketplace_net_sales_alert": ["NET-SALES"], "member_pos_exceptions_alert": ["MEMBER-POS"],
    "member_sync_error_alert": ["MEMBER-SYNC"], "xb_daily_health": ["HEALTH"], "item_results_mail": [], "xb_kit_retagger": ["KIT-RETAG"],
    "xb_website_checks_orders_checkouts": ["WEBSITE"], "xb_website_checks_product_prices": ["WEBSITE"], "xb_website_checks_same_day": ["WEBSITE"],
    "xb_website_checks_site_up": ["WEBSITE"],
    "xt_till_status_alert": ["XT-TILL"], "xt_trip_discount_codes": ["XT-CODES"]}
REPORT_SYSTEMS = {system for systems in REPORT_BUILDERS.values() for system in systems}


def worst_tables():
    """Tables at the edge of the report check, in shapes no email has yet: whatever a report holds, it must fit a phone."""
    words = ["sign_up_without_member", "c-00000000000000000001", "W" * 120, "S$1,000,000.00", "11 Dec 2026", "INV-2026-0123",
             "daily_summary_2026-12-23.json", "Example Outdoor Club Pte Ltd", "*" * 20, "-S$10,000.00", "MMMMMMMMMMMM", "12,345,678"]
    rnd = random.Random(325)
    out = {}
    for number in range(40):
        count = rnd.choice((2, 3, 4, 5, 6))
        kinds = ["left"] + [rnd.choice(("left", "right", "badge")) for _ in range(count - 1)]
        if kinds.count("badge") > 1:
            kinds = ["right" if kind == "badge" else kind for kind in kinds]
        rows = [{"cells": ["FAIL" if kind == "badge" else rnd.choice(words) for kind in kinds], "tag": rnd.choice(words)[:40],
                 "sub": rnd.choice(words) + " and " + rnd.choice(words)[:60], "style": rnd.choice(("none", "item", "total", "band_red"))}
                for _ in range(3)]
        columns = [{"label": rnd.choice(("Confirmed", "Case and code", "W" * 20, "S$")), "align": "right" if kind == "right" else "left",
                    **({"badge": True} if kind == "badge" else {})} for kind in kinds]
        out["%02d" % number] = brief_report(sections=[{"heading": "", "kind": "table", "columns": columns, "rows": rows}])
    return out


def wide_tables():
    """Tables a real report can have on the smallest phone: every figure stays whole and no ordinary word is cut."""
    def table(columns, rows):
        return brief_report(sections=[{"heading": "", "kind": "table", "rows": [{"cells": cells} for cells in rows],
                                       "columns": [{"label": label, "align": align} for label, align in columns]}])
    figures = [("Channel", "left"), ("Confirmed", "right"), ("Now", "right"), ("Change", "right")]
    return {
        # A month of S$100,000 or more in every column of "Confirmed figure changed" (#325 row 35).
        "three amounts over S$100,000": table(figures, [["Lazada Nov 2026", "S$187,654.80", "S$987,654.80", "-S$800,000.00"],
                                                        ["Shopee Nov 2026", "S$987,654.80", "S$987,654.80", "S$0.00"]]),
        # By channel of the monthly sales email with its targets (#292 row 213), a month of S$900,000 or more.
        "six columns of the sales emails": table(
            [("Channel", "left"), ("Sep", "right"), ("Month target", "right"), ("Of target", "right"), ("Aug", "right"), ("Change", "right")],
            [["Other / wholesale", "987,654", "900,000", "109.7%", "887,654", "+11.3%"], ["MG POS + Shopify", "0", "-", "-", "8", "-100%"]]),
        # Ordinary words beside a long text: the table keeps them whole although the email around it may break anywhere.
        "short words beside a long text": table([("Step", "left"), ("Result", "left"), ("Where", "left"), ("What to do", "left")], [
            ["AutoCount export", "Stopped", "Server PC", "Open the export task on the server PC and read its last log, then start it again by hand."],
            ["Google Drive copy", "Skipped", "Folder", "Nothing: the copy is made again by the next run of the export, one hour later."]]),
        # A number cell with spaces is one line, so all of it counts for the width.
        "number cells with spaces": table([("Item", "left"), ("Stock", "right"), ("On order", "right")], [
            ["Example Trek Pants", "12 of 1,234 pcs at 3 places", "40 of 1,200 pcs by 7 Jan"],
            ["Sample Shell Jacket", "3 of 120 pcs at 2 places", "none"]]),
    }


def html_of(raw):
    return next(p for p in decode_raw(raw).iter_parts() if p.get_content_type() == "text/html").get_content()


def health_report():
    """The daily health email's own table (Job, Status, Since, What is wrong), with made-up jobs."""
    return brief_report(title="Daily health: 2 of 24 jobs need a look", status="FAIL", headline="2 of 24 jobs need a look.",
                        notes=["Paused: none."], sections=[{"heading": "", "kind": "table", "columns": [
                            {"label": "Job", "align": "left"}, {"label": "Status", "align": "left", "badge": True},
                            {"label": "Since", "align": "right"}, {"label": "What is wrong", "align": "left"}], "rows": [
                            {"cells": ["AC2 hourly stock export", "FAIL", "22 Dec", "No new run for 8 h (last run 22 Dec 2026, 23:00)"]},
                            {"cells": ["Member discount check", "WARN", "23 Dec", "The till sync is late, invoice INV-2026-0123 waits"]}]}])


BAR_CELL = re.compile(r'<td width="([^"]*)" height="[0-9]+" bgcolor="(#[0-9a-f]{6})"')


def bars(html):
    """[[(width, colour)]] of every row that holds bar cells only, in the order of the page."""
    rows = []
    for part in html.split("<tr>")[1:]:
        cells = [BAR_CELL.match(cell) for cell in part.split("</tr>")[0].split("</td>")[:-1]]
        if cells and all(cells):
            rows.append([cell.groups() for cell in cells])
    return rows


class ScoreboardTests(unittest.TestCase):
    """The drawing of the weekly and monthly All channels sales emails (#292 rows 214 to 216)."""

    CTX = {"brand": "X-BOUNDARIES - SALES", "banner": "", "footer": ["small print"]}
    call = EmailRenderTests.call
    TRACK, LINE, MG = "#e9e5da", "#1c1d1d", "#2c5aa0"

    def draw(self, *boards, **ctx):
        reports = [{**next(iter(REPORTS["SALES_WEEKLY_ALL"].values())), "board": board} for board in boards]
        self.assertEqual(self.call(*[("xbNoticeReportProblem", r) for r in reports]), [""] * len(reports))
        return self.call(*[("xbRenderBoard", r, {**self.CTX, **ctx}) for r in reports])

    @staticmethod
    def board(rows=None, charts=None, **over):
        row = {"name": "MG POS", "amount": "S$50", "change": "+1.0%", "parts": [{"colour": "mg", "value": 50}],
               "target": {"amount": "S$100", "share": "50.0%"}}
        rows = [{**row, **r} for r in rows or [{}]]
        for r in rows:
            if "missing" in r:
                del r["target"]
        return {"name": "Week to 3 Jan", "total": {"amount": "S$50", "change": "-", "against": "last week"}, "notes": ["Before GST."],
                "charts": charts or [{"kind": "targets", "heading": "Channels against target", "rows": rows}], **over}

    def gauge(self, share, **row):
        (out,) = self.draw(self.board([{"target": {"amount": "S$100", "share": share}, **row}]))
        (cells,) = bars(out["html"])
        return cells, out["html"]

    def test_a_bar_is_as_long_as_its_share_of_the_target(self):
        # From zero to 120 percent, with the line at 100: 100/120 of the row is 83.33%.
        track, line, mg = self.TRACK, ("3", self.LINE), self.MG
        for share, cells in {
                "0.0%": [("83.33%", track), line, ("16.67%", track)],
                "50.0%": [("41.67%", mg), ("41.67%", track), line, ("16.67%", track)],
                "100.0%": [("83.33%", mg), line, ("16.67%", track)],
                "108.0%": [("83.33%", mg), line, ("6.67%", mg), ("10.00%", track)],
                "120.0%": [("83.33%", mg), line, ("16.67%", mg)],
                "250.0%": [("83.33%", mg), line, ("16.67%", mg)],
                ">999%": [("83.33%", mg), line, ("16.67%", mg)],
                "-60.0%": [("83.33%", track), line, ("16.67%", track)],
                "<-999%": [("83.33%", track), line, ("16.67%", track)]}.items():
            with self.subTest(share=share):
                self.assertEqual(self.gauge(share)[0], cells)

    def test_the_word_beside_the_bar_goes_by_the_share(self):
        for share, word in (("100.0%", "On target"), (">999%", "On target"), ("99.9%", "Close"), ("90.0%", "Close"), ("89.9%", "Behind"),
                            ("0.0%", "Behind"), ("-60.0%", "Behind")):
            with self.subTest(share=share):
                html = self.gauge(share)[1]
                self.assertEqual([w for w in ("On target", "Close", "Behind") if ">%s</span>" % w in html], [word])
                # Below zero a percent says nothing: more came back than was sold.
                self.assertEqual((share.replace(">", "&gt;") in html, "net returns" in html), (share[0] != "-", share[0] == "-"))

    def test_a_channel_without_a_target_has_words_and_no_bar(self):
        (out,) = self.draw(self.board([{"missing": "No target for Jan 2027"}]))
        self.assertEqual(bars(out["html"]), [])
        self.assertIn(">No target for Jan 2027</div>", joined(out["html"]))
        for word in ("On target", "Close", "Behind", "0.0%", self.TRACK):
            self.assertNotIn(word, out["html"])

    def test_two_channels_with_one_target_share_one_bar(self):
        parts = [{"colour": "shopee", "value": 60}, {"colour": "lazada", "value": 40}]
        self.assertEqual(self.gauge("120.0%", parts=parts)[0],
                         [("60.00%", "#d9661f"), ("23.33%", "#94479b"), ("3", self.LINE), ("16.67%", "#94479b")])
        # One of the two with returns only: the other one is the whole bar.
        parts[1]["value"] = -5
        for order in (parts, parts[::-1]):
            self.assertEqual(self.gauge("60.0%", parts=order)[0][0], ("50.00%", "#d9661f"))

    def test_the_total_on_the_navy_band(self):
        total = {"amount": "S$94", "change": "-6.2%", "against": "last week"}
        with_target, without, off = self.draw(self.board(total={**total, "target": {"amount": "S$100", "share": "94.0%"}}),
                                              self.board(total={**total, "missing": "No target typed for Jan 2027"}), self.board(total=total))
        band = joined(with_target["html"]).split("Channels against target")[0]
        for part in (">S$94</div>", "&#9660; -6.2%", "</strong> on last week", "Close: ", "94.0% of target", ">S$100</td>"):
            self.assertIn(part, band)
        self.assertEqual([len(bars(o["html"].split("Channels against target")[0])) for o in (with_target, without, off)], [1, 0, 0])
        self.assertIn("No target typed for Jan 2027", joined(without["html"]))
        self.assertNotIn("target", off["html"].split("Channels against target")[0])

    def test_shares_stand_beside_every_name_and_in_the_bar_when_there_is_room(self):
        def slices(*shares):
            colours = ("mg", "jbm", "shopify")
            return self.board(charts=[{"kind": "split", "heading": "x", "rows": [
                {"name": "C%d" % n, "colour": c, "value": v, **({"share": s} if s else {})} for n, (c, (v, s)) in enumerate(zip(colours, shares))]}])
        (out, bare) = self.draw(slices((850, "85%"), (100, "10%"), (50, "5%")), slices((85, None), (10, None), (0, None)))
        self.assertEqual(re.findall(r"</span> (C[0-9]) <strong>([0-9]+%)</strong>", out["html"]), [("C0", "85%"), ("C1", "10%"), ("C2", "5%")])
        self.assertEqual(re.findall(r">([0-9]+%)</td>", out["html"]), ["85%"])
        self.assertNotRegex(bare["html"], r">[0-9]+%<")
        self.assertEqual([w for w, _ in bars(out["html"])[0]], ["85.00%", "2", "10.00%", "2", "5.00%"])
        self.assertEqual([w for w, _ in bars(bare["html"])[0]], ["89.47%", "2", "10.53%"])

    def test_columns_and_lying_bars_start_at_zero(self):
        key = [{"name": "Stores", "colour": "mg"}, {"name": "Online", "colour": "shopify"}]
        columns = {"kind": "columns", "heading": "x", "key": key, "rows": [
            {"name": "27 Dec", "figure": "2k", "parts": [1000, 1000]}, {"name": "3 Jan", "figure": "0", "parts": [0, -5]}]}
        rows = [{"name": n, "figure": "f", "value": v, "colour": "all"} for n, v in (("a", 1000), ("b", 250), ("c", 1), ("d", 0), ("e", -9))]
        out, none = self.draw(self.board(charts=[columns, {"kind": "bars", "heading": "y", "rows": rows}]),
                              self.board(charts=[{**columns, "rows": columns["rows"][1:]}, {"kind": "bars", "heading": "y", "rows": rows[3:]}]))
        self.assertEqual(re.findall(r'<td width="100.00%" height="([0-9]+)" bgcolor="(#[0-9a-f]{6})"', out["html"])[:3],
                         [("65", "#0a8f7f"), ("1", "#ffffff"), ("65", self.MG)])   # the first name of the key stands at the bottom
        self.assertRegex(re.sub(r"<[^>]*>", "", out["html"]), r"From the bottom up: &#9632; Stores\s+&#9632; Online")
        self.assertEqual([row[0] for row in bars(out["html"]) if row[0][0] != "100.00%" or len(row) == 1][-4:],
                         [("25.00%", self.MG), ("1.00%", self.MG), ("100.00%", self.TRACK), ("100.00%", self.TRACK)][-4:])
        self.assertNotIn("NaN", none["html"] + out["html"])

    def test_the_text_part_keeps_every_table_and_names_the_link(self):
        page = "https://claude.ai/example/fake-page"
        for report in (r for kind in ("SALES_WEEKLY_ALL", "SALES_MONTHLY_ALL") for r in REPORTS[kind].values()):
            with self.subTest(title=report["title"]):
                plain = {k: v for k, v in report.items() if k != "board"}
                linked = {**report, "board": {**report["board"], "link": page}}
                bare = {**report, "board": {k: v for k, v in report["board"].items() if k != "link"}}
                old, new, without = self.call(("xbRenderReport", plain, self.CTX), ("xbRenderBoard", linked, self.CTX), ("xbRenderBoard", bare, self.CTX))
                self.assertEqual(new["text"].count("\nSee the details in the Hub: %s\n" % page), 1)
                self.assertEqual(new["text"].replace("See the details in the Hub: %s\n" % page, ""), old["text"])
                self.assertEqual(without["text"], old["text"])
                self.assertEqual(re.findall(r'<a href="([^"]*)"', new["html"]), [page])
                self.assertNotIn("<a ", without["html"])
                self.assertLess(len(new["html"]), 40000)
                for word in ("<img", "<script", "url(", "@import", "<svg", "finance"):
                    self.assertNotIn(word, new["html"].lower())

    def test_what_can_change_a_reading_is_drawn(self):
        row = {"name": "Shopee", "amount": "S$5", "change": "-", "parts": [{"colour": "shopee", "value": 5}], "missing": "No target", "tag": "not final"}
        bar = {"name": "Lazada", "figure": "S$4", "value": 4, "colour": "lazada", "tag": "can change"}
        board = self.board(notes=["Before GST.", "Last week's figure was revised.", "The targets could not be read."], link="https://claude.ai/example/fake-page",
                           charts=[{"kind": "targets", "heading": "x", "rows": [row]}, {"kind": "bars", "heading": "y", "rows": [bar]}])
        live, test = (parse(out["html"]) for out in (*self.draw(board), *self.draw(board, banner="TEST: would go to DIRECTOR")))
        seen = " ".join("".join(live.text).split())
        for tagged in ("Shopee not final", "Lazada can change"):
            self.assertIn(tagged, seen)
        places = [seen.index(text) for text in ("Last week's figure was revised.", "The targets could not be read.", "See the details in the Hub", "Before GST.")]
        self.assertEqual(places, sorted(places))   # the facts above the button, the basis in the small print
        self.assertNotIn("TEST:", seen)
        shown = " ".join("".join(test.text).split())
        self.assertLess(shown.index("TEST: would go to DIRECTOR"), shown.index("X-BOUNDARIES - SALES"))

    def test_no_element_or_attribute_comes_from_a_board(self):
        def filled(text):
            row = {"name": text, "amount": text, "change": text, "parts": [{"colour": "mg", "value": 5}], "tag": text}
            bar = {"name": text, "figure": text, "value": 5, "colour": "mg", "change": text, "tag": text}
            return self.board(name=text, notes=[text, text], total={"amount": text, "change": text, "against": text, "missing": text}, charts=[
                {"kind": "targets", "heading": text, "rows": [{**row, "missing": text}, {**row, "target": {"amount": text, "share": "95.0%"}}]},
                {"kind": "split", "heading": text, "rows": [{"name": text, "colour": "mg", "value": 5, "share": text}]},
                {"kind": "columns", "heading": text, "key": [{"name": text, "colour": "mg"}], "rows": [{"name": text, "figure": text, "parts": [5]}]},
                {"kind": "bars", "heading": text, "rows": [bar]}])
        hostile = [h[:60] for h in HOSTILE]
        base, *outs = self.draw(*[filled(text) for text in ["plain words"] + hostile])
        base_tags = {tag for tag, _ in parse(base["html"]).tags}
        for text, out in zip(hostile, outs):
            with self.subTest(text=text):
                page = parse(out["html"])
                self.assertEqual({tag for tag, _ in page.tags} - base_tags, set())
                self.assertEqual(page.comments, [])
                self.assertIn(text.split(" ")[0], "".join(page.text))
                self.assertNotIn("<script", out["html"].lower())


class EmailWidthTests(unittest.TestCase):
    """#325 rows 24 and 28: every kind of email in a real browser, at computer and phone width."""

    @classmethod
    def setUpClass(cls):
        alert = {"fn": "ops", "request": {"system": "HEALTH", "severity": "ERROR", "key": "daily_health",
                                          "short": "FAIL 2 jobs 2026-12-23", "lines": ["x"], "report": health_report()}}
        big = report(kpis=[{"label": "Net sales before returns", "value": "SGD 1,234,567.89", "tone": "pos",
                            "delta": "+8.1% vs last week", "note": "Shopify, before fees"}] * 4)
        weekly = senders.notice("AR_OVERDUE_WEEKLY", "2026-12-21", live=False)
        weekly["request"]["report"] = big
        cases = {**SAMPLES, "daily_health": alert, "weekly_report": weekly}
        for system, reports in REPORTS.items():
            for title, value in reports.items():
                if system in NOTICE_SHORT:
                    case = {"fn": "accounts", "settings": {**senders.SETTINGS, "test_mode": False, "live_kinds": system},
                            "request": {"kind": system, "ref": "test:1", "short": NOTICE_SHORT[system], "lines": ["One line."],
                                        "report": value}}
                else:
                    severity = {"FAIL": "ERROR", "OK": "INFO"}.get(value.get("status"), "WARN")
                    status = value.get("status", "WARN")
                    severity = {"FAIL": "ERROR", "OK": "INFO", "INFO": "INFO"}.get(status, "WARN")
                    health = system == "HEALTH"
                    case = {"fn": "ops", "request": {
                        "system": system, "severity": severity, "key": "daily_health" if health else "sample",
                        "short": status + " 2 jobs 2026-12-23" if health else "sample", "lines": ["x"], "report": value}}
                cases[system + ": " + title] = case
        for kind in FROM_FACTS:
            for short in (short for known, short, _ in want.NOTICES if known == kind):
                case = senders.notice(kind, short, live=True)
                for entry in case["facts"]["entries"]:
                    entry.update(supplier="Example Outdoor Equipment Trading")
                cases[kind + ": " + short] = case
        # The small print holds the key, one word of up to 120 characters.
        cases["long key"] = {"fn": "ops", "request": {"system": "AC2-STOCK", "severity": "WARN", "key": "k" * 120, "short": "sample", "lines": ["x"]}}
        for name, value in worst_tables().items():
            cases["worst " + name] = {**weekly, "request": {**weekly["request"], "report": value}}
        for name, value in wide_tables().items():
            cases["wide " + name] = {**weekly, "request": {**weekly["request"], "report": value}}
        outs = senders.run(list(cases.values()))
        cls.pages = {}
        for name, out in zip(cases, outs):
            if not out["ok"] or "raw" not in out["out"]:
                raise AssertionError(name + ": " + json.dumps(out)[:400])
            if out["out"].get("render_code"):
                raise AssertionError(name + ": sent without its tables")
            cls.pages[name] = html_of(out["out"]["raw"])
        frames = [{"name": n, "width": w, "html": h, "figure": FIGURE} for n, h in cls.pages.items() for w in (*PHONES, COMPUTER)]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            page = Path(tmp) / "layout.html"
            page.write_text(LAYOUT % json.dumps(frames).replace("</", "<\\/"), encoding="utf-8")
            done = subprocess.run(chrome.chrome_cmd(tmp, "layout", "--window-size=1500,1300", "--virtual-time-budget=60000",
                                                    "--dump-dom", page.as_uri()),
                                  capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
        text = re.search(r'<pre id="out">(.*?)</pre>', done.stdout, re.DOTALL)
        cls.seen = json.loads(html_lib.unescape(text.group(1))) if text and text.group(1) != "pending" else done.stderr[-2000:]

    def test_one_real_report_of_every_alert_and_notice_is_in_this_test(self):
        # A new alert title, notice kind or place that builds a table must get a real report here (made-up data), so
        # its email is opened at phone size as well. None may be missing, and none may be left from an older one.
        help_text = "add or remove a real report in tests/fixtures/email_reports.fake.fixture"
        titles = {(system, title) for system, known in want.ALERT_TITLES.items() for title in known}
        notices = set(NOTICE_SHORT)
        have = {(system, title) for system, reports in REPORTS.items() for title in reports}
        self.assertEqual({pair for pair in have if pair[0] in want.ALERT_TITLES}, titles, help_text)
        self.assertEqual({system for system, _ in have} - set(want.ALERT_TITLES), notices | {"HEALTH"}, help_text)
        (names,) = senders.run([{"fn": "names"}])
        self.assertEqual(notices | LINES_ONLY | FROM_FACTS, set(names["out"]["kinds"]),
                         "a new notice kind: put it in email_subjects.NOTICES with a real report, or in LINES_ONLY")
        self.assertEqual(set(want.ALERT_TITLES) | {"HEALTH"}, REPORT_SYSTEMS)
        # Every Code node that builds a report, by the word only a report builder uses.
        builders = set()
        for path in (ROOT / "n8n-workflows").glob("*.workflow.json"):
            for node in json.loads(path.read_text(encoding="utf-8"))["nodes"]:
                code = re.sub(r"// ==== BEGIN .*?// ==== END [^\n]*", "", node["parameters"].get("jsCode", ""), flags=re.DOTALL)
                if re.search(r"\bxb(?:Brief|CheckEmail)\(|kind: ?'table'", code):
                    builders.add(path.name[:-len(".workflow.json")])
        self.assertEqual(builders, set(REPORT_BUILDERS), "a workflow that builds a report is new or gone: " + help_text)
        self.assertEqual({s for systems in REPORT_BUILDERS.values() for s in systems}, REPORT_SYSTEMS)

    def test_every_email_is_about_960_wide_on_a_computer_and_fills_a_phone_without_side_scrolling(self):
        self.assertEqual(len(self.seen), len(self.pages) * 4, self.seen)
        for got in self.seen:
            with self.subTest(email=got["name"], width=got["width"]):
                self.assertLessEqual(got["scroll"], got["width"])
                # 8px of page on each side of the card.
                self.assertEqual(got["card"], 960 if got["width"] == COMPUTER else got["width"] - 16)

    def test_no_date_amount_or_invoice_number_breaks_over_two_lines(self):
        # In a made-up worst table a figure may break, when no phone has room for it.
        self.assertEqual({(g["name"], g["width"]): g["broken"] for g in self.seen
                          if g["broken"] and not g["name"].startswith("worst ")}, {})

    def test_no_ordinary_word_of_a_table_is_cut_in_the_middle(self):
        self.assertEqual({(g["name"], g["width"]): g["cut"] for g in self.seen
                          if g["cut"] and not g["name"].startswith("worst ")}, {})

    def test_every_alert_without_a_report_has_the_daily_health_design(self):
        for name in SAMPLES:
            with self.subTest(email=name):
                html = self.pages[name]
                for part in ("background:#0f1e3d;padding:16px 20px 14px 20px", ">X-BOUNDARIES ", "border:1px solid", ">What</td>"):
                    self.assertIn(part, html)
                self.assertNotIn("height:6px", html, "the colour bar of the older look is gone")
                self.assertEqual(html.count("<strong>Next:</strong>"), 0 if name in ("heartbeat", "trial_copy") else 1)


def change_rows(value, index, **extra):
    value = copy.deepcopy(value)
    value["sections"][0]["rows"][index].update(extra)
    return value


def _strings(value):
    out = []
    map_strings(value, lambda path, text: out.append(text) or text)
    return out


if __name__ == "__main__":
    unittest.main()
