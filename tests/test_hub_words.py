"""Every column title of the Hub's own tables has its meaning in plain words (dashboards/hub/hub_words.js, #292 row 85).

The titles are read from the tables the real modules draw over made-up data, so a new column without words fails here.
No network. A missing Node fails the tests.
"""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_hub_brands as brands  # noqa: E402
import test_hub_buying as buying  # noqa: E402
from test_xb_dash_top import run_chrome  # noqa: E402

NODE = r"""
const W = require(process.argv[1]), C = require(process.argv[2]).make(W);
let s = ''; process.stdin.on('data', (c) => { s += c; }).on('end', () => process.stdout.write(JSON.stringify(JSON.parse(s).map(([k, l]) => C.meaning(k, l)))));
"""


def titles(h):
    """[(table key, column title)] of every table; columns named after a size or a colour are left out (data-nosort), and so
    is a table inside a row or the guide (data-dressed), which names its lines and not its columns."""
    out = []
    for t in re.findall(r"<table.*?</thead>", h, re.S):
        if "data-dressed" in t:
            continue
        key = (re.search(r'data-tkey="([^"]+)"', t) or re.search(r'id="([^"]+)"', t) or re.search(r'class="(top)"', t)).group(1)
        out += [(key, re.sub(r"<[^>]+>| [↑↓]$", "", x).strip()) for a, x in re.findall(r"<th([ >].*?)</th>".replace("([ >].*?)", r"((?: [^>]*)?)>(.*?)"), t, re.S) if "data-nosort" not in a]
    return out


class Words(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seen = set()
        fx = brands.HandSums
        fx.setUpClass()
        channels = [c["value"] for c in brands.run(fx.fx["item_days"], fx.fx["feed"], [{"fn": "channels"}])[0]]
        calls = [{"fn": "html", "month": ym, "channel": c, "sel": {"tab": t}} for ym in ("2026-10", "2026-11") for c in channels for t in ("brands", "items")]
        for h in brands.run(fx.fx["item_days"], fx.fx["feed"], calls):
            cls.seen.update(titles(h))
        month = {"fn": "topHtml", "from": "2026-10-01", "to": "2026-10-31"}
        for h in brands.MadeUp().run(month, dict(month, groupBy="brand"), *[{"fn": "html", "month": "2026-10", "channel": c, "sel": {"tab": t}} for c in ("all", "marketplace") for t in ("brands", "items")]):
            cls.seen.update(titles(h))
        buying.BuyingViews.setUpClass()
        for h in buying.BuyingViews.run_(dict(fn="speed"), dict(fn="sizes")):
            cls.seen.update(titles(h))

    def meanings(self, pairs):
        p = subprocess.run(["node", "-e", NODE, str(ROOT / "dashboards/hub/hub_words.js"), str(ROOT / "dashboards/shared/xb_columns.js")], input=json.dumps(pairs), capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        return json.loads(p.stdout)

    def test_every_drawn_column_has_words(self):
        pairs = sorted(self.seen)
        self.assertGreater(len(pairs), 40)
        self.assertTrue({"Last 6 months", "Margin before fees vs prev", "Category"} <= {t for k, t in pairs if k == "top"})
        # The row's own name needs no words: it says what it is.
        missing = [p for p, m in zip(pairs, self.meanings(pairs)) if not m and p[1] not in ("Style", "Size")]
        self.assertEqual(missing, [])

    def test_the_old_book_beside_the_two_stores_has_words(self):
        # The page draws this table itself (History), so its titles stand here: another title there or here leaves a column without words.
        got = self.meanings([["sideTable", t] for t in ("Old book: sales", "Old book: margin %", "MG and JBM stores now: net sales", "MG and JBM stores now: margin %")])
        for words, book in zip(got, ("old", "old", "new", "new")):
            self.assertIn("of the two stores in the %s AutoCount book" % book, words or "")
        self.assertFalse(self.meanings([["sideTable", "AC2 net sales (all channels)"]])[0])

    def test_the_order_columns_give_the_rule_the_page_follows(self):
        # The private page draws these two tables, so their titles are named here (PR 678 review, M1).
        size = ["Suggestion: split", "Base season, full", "Suggestion: target demand", "Stock now", "Open PO", "Suggestion: order"]
        style = ["Sold in base (actual)", "Base, full season", "Items", "In stock 1 to 30 days", "Suggestion: order"]
        got = dict(zip([("bForecast", c) for c in size] + [("bStyles", c) for c in style], self.meanings([["bForecast", c] for c in size] + [["bStyles", c] for c in style])))
        self.assertEqual([k for k, m in got.items() if not m], [])
        for c in ("Stock now", "Open PO"):
            self.assertIn("off the order of its own style, colour and size only", got["bForecast", c])
        self.assertIn("each colour of each style still needs after its own stock and open orders, added up", got["bForecast", "Suggestion: order"])
        self.assertIn("Every style is shared over its sizes by its own past sales", got["bForecast", "Suggestion: split"])
        self.assertIn("colours of this style still need", got["bStyles", "Suggestion: order"])
        for column in (("bForecast", "Base season, full"), ("bStyles", "Base, full season")):
            self.assertRegex(got[column], "days without stock.* still to come", column)
        self.assertIn("no day in stock on record is not counted here", got["bStyles", "In stock 1 to 30 days"])

    def test_the_compared_days_and_channels_get_their_own_words(self):
        got = self.meanings([["brandsAll", "1 to 10 Oct 2026"], ["brandsAll", "Oct 2026"], ["brandsByChannel", "MG store"], ["brandsAll", "ZZ unknown"]])
        self.assertTrue(got[0].startswith("Sales of the same days one month earlier."))
        self.assertTrue(got[1].startswith("Sales in Oct 2026."))
        self.assertTrue(got[2].startswith("Net sale in MG store."))
        self.assertEqual(got[3], "")

    def test_a_guide_has_five_steps_at_most_and_no_other_marks(self):
        out = subprocess.run(["node", "-e", "process.stdout.write(JSON.stringify(require(process.argv[1]).GUIDES))", str(ROOT / "dashboards/hub/hub_words.js")], capture_output=True, text=True, encoding="utf-8", timeout=60, check=True)
        guides = json.loads(out.stdout)
        self.assertIn("itemMargin", guides)
        for name, g in guides.items():
            self.assertTrue(1 <= len(g["steps"]) <= 5, name)
            self.assertEqual({len(r) for r in g["example"]["rows"]}, {len(g["example"]["cols"]) + 1}, name)
            self.assertTrue(set(g["example"]["key"]) <= {r[0] for r in g["example"]["rows"]}, name)
            self.assertTrue(json.dumps(g).isascii() and "!" not in json.dumps(g), name)


class PhoneSizes(unittest.TestCase):
    """What a finger presses is at least 44 px high on a phone (XB brand guide). Headless Chrome, the real style files."""

    PARTS = {"more": '<details class="more"><summary>Fee lines</summary></details>', "rows": '<details class="rows"><summary>Show the rows</summary></details>',
             "how": '<details class="how-t"><summary>How this is worked out</summary></details>', "vers": '<details class="vers"><summary>Earlier versions (2)</summary></details>',
             "ctl": '<label class="ctl">Growth<input type="number"></label>'}

    def test_closed_parts_and_boxes(self):
        css = "".join((ROOT / "dashboards" / p).read_text(encoding="utf-8") for p in ("shared/xb_look.css", "hub/hub_look.css"))
        html = ("<!doctype html><html><head><meta charset='utf-8'><style>details.more > summary, details.rows > summary { padding: 2px 0; }" + css + "</style></head><body>" + "".join(self.PARTS.values()) +
                "<script>window.__xbt_result = [].map.call(document.querySelectorAll('summary, input'), function (n) { return Math.round(n.getBoundingClientRect().height); }); window.__xbt_done = true;</script></body></html>")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            got = run_chrome(html, tmp, [("phone", 375, 700)], "sizes")[0]["result"]
        self.assertEqual({k: n for k, n in zip(self.PARTS, got) if n < 44}, {})
        self.assertEqual(len(got), len(self.PARTS))


if __name__ == "__main__":
    unittest.main()
