"""Offline contract of the shared email renderer n8n-workflows/shared/xb_email_render.js.

The source file is loaded with the local Node runtime and called with fake data only (example.com
addresses, made-up customers and amounts). No n8n instance, Gmail account or network is used.

Covers: HTML escaping of every caller string (no element or attribute can come from input), the tier 1
line shapes, the closed `report` check, the MIME message (always a text/plain part), and that every
Code node copy matches the source (the generator's drift check).
"""

import base64
import copy
import email
import email.policy
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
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
            self.assertEqual(page.tags, base_page.tags)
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

    def test_no_element_or_attribute_comes_from_lines(self):
        lines = ["Headline " + HOSTILE[0], "", "CUSTOMERS (AR): " + HOSTILE[1], "- " + HOSTILE[2], "  - " + HOSTILE[3],
                 "Hour: " + HOSTILE[4], "FAIL " + HOSTILE[5], "Next: " + HOSTILE[6], "Plain " + HOSTILE[7],
                 "Ends with a colon " + HOSTILE[8] + ":", "", "--", "Footer " + HOSTILE[0]]
        benign = ["Headline x", "", "CUSTOMERS (AR): x", "- x", "  - x", "Hour: x", "FAIL x", "Next: x", "Plain x",
                  "Ends with a colon x:", "", "--", "Footer x"]
        opts = {"title": "t", "badge": "TEST", "tone": "test", "meta": "META", "banner": ""}
        base, hostile = self.call(("xbRenderLines", {**opts, "lines": benign}),
                                  ("xbRenderLines", {**opts, "lines": lines, "title": HOSTILE[8],
                                                     "meta": HOSTILE[1], "badge": HOSTILE[2]}))
        self.assertEqual(parse(hostile["html"]).tags, parse(base["html"]).tags)
        self.assertEqual(parse(hostile["html"]).comments, [])
        seen = "".join(parse(hostile["html"]).text)
        for text in HOSTILE:
            self.assertIn(text, seen)

    def test_escape_covers_the_five_characters(self):
        (out,) = self.call(("xbEsc", "<a href=\"x\" title='y'>&</a>"))
        self.assertEqual(out, "&lt;a href=&quot;x&quot; title=&#39;y&#39;&gt;&amp;&lt;/a&gt;")

    # ---- tier 1 line shapes ---- #
    def test_line_shapes(self):
        table = [
            ("", {"shape": "blank"}),
            ("   ", {"shape": "blank"}),
            ("--", {"shape": "footer"}),
            ("-- not a footer", {"shape": "para", "text": "-- not a footer"}),
            ("a -- b", {"shape": "para", "text": "a -- b"}),
            ("-", {"shape": "para", "text": "-"}),
            ("- Dashboard feed not published", {"shape": "item", "text": "Dashboard feed not published"}),
            ("  - 400-F03 Fake Gear: SGD 1.00", {"shape": "sub_item", "text": "400-F03 Fake Gear: SGD 1.00"}),
            ("Next: forward this email to Claude.", {"shape": "next", "text": "forward this email to Claude."}),
            ("Retry later. Next: tell Claude.", {"shape": "para", "text": "Retry later. Next: tell Claude."}),
            ("FAIL  Member sync: late", {"shape": "status", "word": "FAIL", "text": "Member sync: late"}),
            ("OK: all good", {"shape": "status", "word": "OK", "text": "all good"}),
            ("OKAY then", {"shape": "para", "text": "OKAY then"}),
            ("CUSTOMERS (AR): SGD 1.00 overdue.", {"shape": "heading", "text": "CUSTOMERS (AR)", "rest": "SGD 1.00 overdue."}),
            ("WHAT HAPPENED:", {"shape": "heading", "text": "WHAT HAPPENED", "rest": ""}),
            ("Overdue SGD 500.00 or more (1), largest first:",
             {"shape": "heading", "text": "Overdue SGD 500.00 or more (1), largest first", "rest": ""}),
            ("Hour: 2026-12-02 14:00 (UTC+08:00)", {"shape": "label", "label": "Hour", "text": "2026-12-02 14:00 (UTC+08:00)"}),
            ("AB: two capitals is a label", {"shape": "label", "label": "AB", "text": "two capitals is a label"}),
            ("lower: not a label", {"shape": "para", "text": "lower: not a label"}),
            ("Due this week (2026-12-07 to 2026-12-13): SGD 1.00",
             {"shape": "para", "text": "Due this week (2026-12-07 to 2026-12-13): SGD 1.00"}),
        ]
        outs = self.call(*[("xbLineShape", line) for line, _ in table])
        for (line, expected), out in zip(table, outs):
            self.assertEqual(out, expected, line)

    def test_lines_render_headline_footer_and_blocks(self):
        lines = ["Weekly AR/AP summary, week of 2026-11-30.", "", "CUSTOMERS (AR): SGD 1.00 overdue.",
                 "- 300-T001 Example Customer: SGD 1.00", "Note: not checked.", "Next: forward this email to Claude.",
                 "", "--", "Kind: AR_OVERDUE_WEEKLY | Ref: week:2026-11-30", "Replies go to the accounts inbox."]
        (out,) = self.call(("xbRenderLines", {"title": "Subject", "badge": "NOTICE", "tone": "info",
                                              "meta": "X-BOUNDARIES - ACCOUNTS", "banner": "TEST: would go to DIRECTOR",
                                              "lines": lines}))
        html = out["html"]
        self.assertIn('padding-top:10px">Weekly AR/AP summary, week of 2026-11-30.</div>', html)
        self.assertIn("<li style=\"padding-bottom:3px\">300-T001 Example Customer: SGD 1.00</li>", html)
        self.assertIn("<strong>Next:</strong> forward this email to Claude.</div>", html)
        self.assertIn("Kind: AR_OVERDUE_WEEKLY | Ref: week:2026-11-30<br>Replies go to the accounts inbox.</div>", html)
        self.assertIn(">TEST: would go to DIRECTOR</td>", html)
        self.assertEqual(html.count("Weekly AR/AP summary"), 1, "the headline is not repeated in the body")

    def tokens(self):
        done = subprocess.run([shutil.which("node"), "-e",
                               "process.stdout.write(JSON.stringify(require(process.argv[1]).XB_TOKENS))", str(SOURCE)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_severity_tones_next_box_and_head_split(self):
        tokens = self.tokens()
        colour = tokens["colour"]
        # Ops alert severity -> tone -> colours: ERROR red, WARN amber, INFO green.
        self.assertEqual(tokens["severity"], {"ERROR": "error", "WARN": "warn", "INFO": "ok"})
        self.assertEqual({s: tokens["tone"][t][0] for s, t in tokens["severity"].items()},
                         {"ERROR": "red", "WARN": "amber", "INFO": "green"})
        lines = ["XB daily health check, Thu 19 Nov 2026 07:30 SGT: 3 of 10 watched jobs need a look.", "",
                 "FAIL  AC2 stock export: late", "", "--", "System: HEALTH | Daily health check"]
        base = {"title": "s", "badge": "ERROR", "meta": "HEALTH", "banner": "", "lines": lines}
        nxt = "forward this email to Claude."
        box = "<strong>Next:</strong> forward this email to Claude.</div>"
        error, warn, info, split, given, bad_split = self.call(
            ("xbRenderLines", {**base, "tone": "error", "next": nxt}),
            ("xbRenderLines", {**base, "tone": "warn", "next": nxt}),
            ("xbRenderLines", {**base, "tone": "ok", "next": ""}),
            ("xbRenderLines", {**base, "tone": "error", "headSplit": True}),
            ("xbRenderLines", {**base, "tone": "error", "next": nxt, "lines": ["Head", "Next: call the shop.", "--", "f"]}),
            ("xbRenderLines", {**base, "tone": "error", "headSplit": True, "lines": ["No colon here", "--", "f"]}),
        )
        for out, name in ((error, "red"), (warn, "amber"), (info, "green")):
            self.assertIn('<td style="background:' + colour[name] + ';height:' + tokens["size"]["toneBar"] + ';', out["html"])
        self.assertEqual(error["html"].count(box), 1)
        self.assertEqual(warn["html"].count(box), 1)
        self.assertNotIn("<strong>Next:</strong>", info["html"])
        # The fixed box closes the body: after the last body line, before the footer.
        html = error["html"]
        self.assertLess(html.index("AC2 stock export: late"), html.index(box))
        self.assertLess(html.index(box), html.index("System: HEALTH | Daily health check"))
        # A body that already has its own "Next:" line keeps that one only.
        self.assertEqual(given["html"].count("<strong>Next:</strong>"), 1)
        self.assertIn("<strong>Next:</strong> call the shop.</div>", given["html"])
        # headSplit: "A: B" shows B as the headline and A under it; off by default; no colon, no split.
        self.assertIn('">3 of 10 watched jobs need a look.</div><div style="font-size:13px;color:' + colour["grey"]
                      + ';padding-top:2px">XB daily health check, Thu 19 Nov 2026 07:30 SGT</div>', split["html"])
        self.assertIn('">XB daily health check, Thu 19 Nov 2026 07:30 SGT: 3 of 10 watched jobs need a look.</div>',
                      error["html"])
        self.assertIn('">No colon here</div>', bad_split["html"])
        self.assertNotIn("padding-top:2px", bad_split["html"])

    def test_status_rows_head_split_and_body_dashes_stay_text(self):
        # G2 S1 Lows 2 and 3: the health sub-line and status-row text are escaped like every other line, and a
        # body line that is exactly "--" (only the last "--" starts the footer) shows as "--", never "undefined".
        benign = ["Check x: 3 jobs", "", "FAIL x", "WARN: x", "--", "after", "", "--", "Footer"]
        hostile = ["Check " + HOSTILE[0] + ": 3 jobs", "", "FAIL " + HOSTILE[1], "WARN: " + HOSTILE[6], "--", "after",
                   "", "--", "Footer"]
        opts = {"title": "t", "badge": "ERROR", "tone": "error", "meta": "M", "banner": "", "headSplit": True}
        base, bad = self.call(("xbRenderLines", {**opts, "lines": benign}), ("xbRenderLines", {**opts, "lines": hostile}))
        self.assertEqual(parse(bad["html"]).tags, parse(base["html"]).tags)
        seen = "".join(parse(bad["html"]).text)
        for text in ("Check " + HOSTILE[0], HOSTILE[1], HOSTILE[6]):
            self.assertIn(text, seen)
        self.assertNotIn("undefined", base["html"])
        self.assertIn('">--</div>', base["html"])
        self.assertLess(base["html"].index('">--</div>'), base["html"].index(">after</div>"))
        self.assertIn(">Footer</div>", base["html"])
        self.assertNotIn(">Footer</div>", base["html"].split("border-top")[0])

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
        html = out["html"]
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
                       "columns": [{"label": "c" * 60, "align": "right"}] * 4,
                       "rows": [{"cells": ["x" * 20] * 4, "bar": b % 101, "tag": "t" * 40, "sub": "u" * 40,
                                 "style": "none", "tones": ["muted"] * 4} for b in range(25)]}] * 2,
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
            ("NOTICE_REPORT_LIMIT", change(lambda r: r["sections"][0]["columns"].extend([{"label": "x", "align": "left"}] * 2))),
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
            self.assertEqual(page.tags, parse(with_heading["html"]).tags)
            self.assertEqual(page.comments, [])
            seen = "".join(page.text)
            for text in {s for s in _strings(r) if s in {h[:60] for h in HOSTILE}} | {HOSTILE[1], HOSTILE[2]}:
                self.assertIn(text, seen)
            for bad in ("<script", "<img", "<a ", "<style", "<!--"):
                self.assertNotIn(bad, out["html"].lower())
            # The text part carries the same strings as plain text.
            for text in (r["title"].upper(), r["headline"], r["next"], r["notes"][0]):
                self.assertIn(text, out["text"])
        self.assertEqual(len(parse(with_heading["html"]).tags) - len(base_page.tags), 1, "a blank heading adds nothing")

    def test_table_first_html_layout(self):
        (out,) = self.call(("xbRenderReport", brief_report(), BRIEF_CTX))
        html = out["html"]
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
        self.assertIn(">1. Customers overdue SGD 2,000 or more</div>", plain["html"])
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
        start = text.index("const XB_TOKENS = {")
        end = text.index("\n};\n", start)
        outside = text[:start] + text[end:]
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", outside), [])
        self.assertEqual(re.findall(r"\b[0-9]+(?:\.[0-9]+)?px\b", outside), [])
        self.assertEqual(re.findall(r"Arial|Helvetica|sans-serif|serif'", outside), [])
        style_number = r"(?<![\w-])(?:font-size|line-height|letter-spacing|padding(?:-[a-z]+)?|margin(?:-[a-z]+)?|" \
                       r"border(?:-[a-z]+)*|width|height|max-width):[1-9][0-9.]*(?![0-9.%])"
        self.assertEqual(re.findall(style_number, outside), [])
        self.assertIn("const XB_FONT = 'font-family:' + XB_F.family + ';';", outside)
        tokens = self.tokens()
        self.assertEqual(set(tokens), {"colour", "font", "size", "space", "tone", "severity", "status"})
        for name, value in tokens["colour"].items():
            self.assertRegex(value, r"^#[0-9a-f]{6}$", name)
        for names in tokens["tone"].values():
            for name in names:
                self.assertIn(name, tokens["colour"])
        for word, tone in tokens["status"].items():
            self.assertIn(tone, tokens["tone"], word)

    def test_every_code_node_copy_matches_the_source(self):
        done = subprocess.run([sys.executable, str(GENERATOR), "--check"], capture_output=True, text=True, timeout=60,
                              cwd=ROOT)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        generator = load_generator()
        blocks = generator.source_blocks()
        self.assertEqual(set(blocks), {"report-check", "render", "brief", "subject"})
        used = {name for nodes in generator.TARGETS.values() for names in nodes.values() for name in names}
        # "brief" (xbBrief) is the caller helper: the generator copies it into each caller listed in TARGETS
        # (the daily health check, email tables E2, and the three AC2 alerts, E3a). The senders use the others;
        # no block is shipped unused.
        self.assertEqual(used, set(blocks), "every block is used by some Code node")
        self.assertEqual(used, {"report-check", "render", "brief", "subject"}, "every block is used by some workflow")
        self.assertEqual(generator.TARGETS["xb_daily_health.workflow.json"], {"Judge And Build Email": ["brief"]})
        for name in ("ac2_stock_alert.workflow.json", "ac2_arap_alert.workflow.json", "ac2_sales_alert.workflow.json"):
            self.assertEqual(generator.TARGETS[name], {"Validate Alert Event": ["brief"]}, name)
        self.assertEqual(generator.TARGETS["ops_alert_email.workflow.json"],
                         {"Validate Alert Request": ["report-check"], "Decide Fold Or Send": ["subject"],
                          "Render Email": ["render"]})
        self.assertEqual(generator.TARGETS["accounts_notice_email.workflow.json"],
                         {"Validate Notice Request": ["report-check", "subject"], "Render Email": ["render"]})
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
