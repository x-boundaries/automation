"""Offline tests for the Hub's "How this is worked out" box (dashboards/hub/hub_notes.js, #292).

The private Hub page prints one box per table or section. The module lays the notes of a table out: each figure's
name in bold, its formula beside it and the worked sums as a list. It must lose no word and no figure of a note,
whatever the text is, because the same notes go to the PDF, the workbook and Ask Claude as they are.

Node runs the real module; every value here is made up. A missing Node runtime fails the tests.
"""

import html
import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "dashboards" / "hub" / "hub_notes.js"
CSS = ROOT / "dashboards" / "hub" / "hub_notes.css"

DRIVER = r"""
const N = require(process.argv[1]);
let buf = '';
process.stdin.on('data', (d) => { buf += d; });
process.stdin.on('end', () => {
  process.stdout.write(JSON.stringify(JSON.parse(buf).map((c) => N[c.fn].apply(null, c.args))));
});
"""

MARGIN = ("Margin before fees = profit before fees / sales. Here: Shopee 74.50 / 150.00 = 49.67%; "
          "Lazada 0.00 / 0.00 = n/a (no sales); whole month 74.50 / 150.00 = 49.67%.")
EXPENSES = ("Total expenses = the fee lines in the expense table; costs are minus, rebates plus. "
            "Here: whole month (-20.01) + (-20.30) = -40.31.")
BRANDS = ("Each brand's platforms added together; margin = profit after fees / sales. Here: "
          "DR. FAKE: net sales 60.00 + 60.00 = 120.00; DR. FAKE: margin 60.00 / 120.00 = 50.00%; "
          "YY (made up): net sales 12.00 = 12.00; YY (made up): margin n/a (no sales).")
CHANNELS = ("Share = this group's net sales / all channels' net sales. Margin before fees = (net sales - cost) / net sales. "
            "Here: Esales (Shopee + Lazada): share 329.50 / 479.50 = 68.72%; no change shown (nothing to compare with); "
            "JBM store: share 0.00 / 479.50 = 0.00%. All channels = the sum of the rows above. Here: net sales 329.50 + 150.00 = 479.50.")
TREND = ("net sales = item lines after vouchers (returns as minus) + vouchers on no item; after fees % = margin after fees / net sales. "
         "Here: Oct 2026: net sales 365.00 + 0.00 = 365.00; margin 5.00 | 1 Nov 2026 to 21 Nov 2026: net sales 479.50 = 479.50.")
PROSE = "No budget figure has been supplied, so nothing is compared."
SPEED = ("Speed = units sold 2026-10-01 to 2026-11-20 (51 days, All channels) / days in stock in the same days. "
         "4 of 4 rows ranked, 0 with lost demand. Totals: 0 units, stock now 22, on order 12.")
FEED = "from the sales feed: sales = net sale ex-GST after vouchers; margin before fees = (sales - cost) / sales."
ALL = (MARGIN, EXPENSES, BRANDS, CHANNELS, TREND, PROSE, SPEED, FEED)


def run(*calls):
    proc = subprocess.run(["node", "-e", DRIVER, str(MODULE)], input=json.dumps([{"fn": f, "args": a} for f, a in calls]),
                          capture_output=True, text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


def words(text):
    """The words and figures of a text or of a box, in order; the separators between list items are layout."""
    text = html.unescape(re.sub(r"<[^>]*>", "", text))
    return re.sub(r"[;|\s]+", " ", text).replace(" :", ":").replace(" .", ".").strip()


def tight(text):
    # "ROW: sum; ROW: sum" is one group in the box: the row's name once, above its sums.
    text = re.sub(r"(?<=; )(DR\. FAKE|YY \(made up\)): (?=margin)", "", text)
    return words(text).replace(" ", "")


def bold(box):
    return [html.unescape(b) for b in re.findall(r"<b[^>]*>([^<]*)</b>", box)]


class BoxTests(unittest.TestCase):
    def test_a_table_with_seven_notes_gets_one_box(self):
        box, = run(("box", [[MARGIN, EXPENSES, BRANDS, CHANNELS, TREND, PROSE, SPEED]]))
        self.assertEqual((box.count("<details"), box.count("</details>"), box.count("How this is worked out")), (1, 1, 1))
        self.assertIn("<details class=\"how-t how-box\"><summary>How this is worked out</summary>", box)
        self.assertNotIn(" open", box.split(">")[0])
        self.assertEqual(box.count('<li class="note-row'), 7)

    def test_no_word_or_figure_of_a_note_is_lost(self):
        for note, box in zip(ALL, run(*[("box", [[n]]) for n in ALL])):
            with self.subTest(note=note[:40]):
                self.assertEqual(tight(box), tight("How this is worked out " + note))
                # The box's own text keeps two sums apart: "269.50% of net sales" is not a figure.
                self.assertEqual(set(re.findall(r"[\d.,]*\d%?", words(box))), set(re.findall(r"[\d.,]*\d%?", words(note))))
        together, = run(("box", [list(ALL)]))
        self.assertEqual(tight(together), tight("How this is worked out " + " ".join(ALL)))

    def test_each_figure_has_its_name_in_bold_beside_its_formula(self):
        margin, expenses, channels, trend, prose, speed, feed = run(
            *[("box", [[n]]) for n in (MARGIN, EXPENSES, CHANNELS, TREND, PROSE, SPEED, FEED)])
        self.assertEqual(bold(margin)[0], "Margin before fees")
        self.assertIn("= profit before fees / sales.", words(margin))
        # A clause with no "=" of its own stays with the figure before it.
        self.assertRegex(expenses, r"<b>Total expenses</b> = the fee lines in the expense table; costs are minus, rebates plus\.")
        self.assertEqual([b for b in bold(channels) if b in ("Share", "Margin before fees", "All channels")],
                         ["Share", "Margin before fees", "All channels"])
        self.assertEqual(bold(trend)[:2], ["net sales", "after fees %"])
        self.assertEqual(bold(prose), [])
        self.assertEqual(bold(speed), ["Speed"])
        # An opening "from ...:" is not part of the figure's name.
        self.assertEqual(bold(feed), ["sales", "margin before fees"])

    def test_the_worked_sums_are_a_list_grouped_by_their_row(self):
        margin, brands, trend = run(*[("parse", [n]) for n in (MARGIN, BRANDS, TREND)])
        self.assertEqual([b["type"] for b in margin], ["def", "work"])
        self.assertEqual(margin[1]["groups"], [{"label": "", "sums": [
            {"name": "Shopee", "sum": "74.50 / 150.00 = 49.67%"}, {"name": "Lazada", "sum": "0.00 / 0.00 = n/a (no sales)"},
            {"name": "whole month", "sum": "74.50 / 150.00 = 49.67%."}]}])
        # The two lines of one brand come together under its name, also a name with a full stop in it.
        self.assertEqual([(g["label"], len(g["sums"])) for g in brands[-1]["groups"]],
                         [("DR. FAKE", 2), ("YY (made up)", 2)])
        self.assertEqual([g["label"] for g in trend[-1]["groups"]], ["Oct 2026", "1 Nov 2026 to 21 Nov 2026"])
        self.assertEqual([b["type"] for b in run(("parse", [CHANNELS]))[0]], ["def", "def", "work", "def", "work"])

    def test_a_labelled_note_and_the_extra_lines_are_in_the_same_box(self):
        box, = run(("box", [[{"label": "Net sales (ex-GST)", "text": "Net sales = a + b. Here: 1.00 + 2.00 = 3.00."},
                             {"label": "Where sales came from", "text": "Share = this / all."}, "", None],
                            {"extras": ["Workbooks for Nov 2026: FAKE.xlsx"]}]))
        self.assertEqual(box.count("<details"), 1)
        self.assertIn("Where sales came from", words(box))
        # A label that starts with the figure's own name takes its place: the name is not printed twice.
        self.assertEqual((len(re.findall("Net sales", box)), bold(box)[0]), (1, "Net sales (ex-GST)"))
        self.assertTrue(words(box).endswith("Workbooks for Nov 2026: FAKE.xlsx"))
        self.assertEqual(box.count('<li class="note-row'), 2)

    def test_nothing_to_say_prints_no_box(self):
        self.assertEqual(run(("box", [[]]), ("box", [["", None, "  "]]), ("box", [None])), ["", "", ""])
        self.assertIn("only this", run(("box", [[], {"extras": ["only this"]}]))[0])

    def test_text_from_a_file_never_becomes_markup(self):
        bad = "<img src=x onerror=alert(1)> = <b>1</b> & 2. Here: <i>: net 1 = \"2\"; </details><script>x</script> 3 = 3."
        box, = run(("box", [[{"label": "<u>l</u>", "text": bad}], {"extras": ["<s>e</s>"]}]))
        for tag in ("<img", "<script", "<i>", "<u>", "<s>"):
            self.assertNotIn(tag, box)
        self.assertEqual(box.count("</details>"), 1)

    def test_a_guide_is_one_closed_box_and_its_words_stay_words(self):
        bad = '<img src=x onerror=1>"&'
        entry = {"answers": bad, "steps": [[bad, bad]], "example": {"title": bad, "cols": [bad], "key": [bad], "rows": [[bad, "1.00"]], "note": bad}, "missing": bad}
        g = run(("guide", [entry, "g1"]))[0]
        self.assertTrue(g.startswith('<details class="how-t how-box guide" id="g1"><summary>How this is worked out</summary>'))
        self.assertNotIn("<img", g)
        self.assertEqual(g.count(html.escape(bad)), 8)
        self.assertIn('<dl class="colmeans"></dl>', g)

    def test_a_sentence_keeps_its_own_semicolons(self):
        # Only a break between two figures' names or two sums may take a ";" away: nowhere else is it layout.
        sentence = "It compares sales with 1 Oct 2026; within 1% either way it says level; no more. The next one."
        plain, mixed = run(("parse", [sentence]), ("parse", ["Added together; each month apart; margin = a / b; rounded. Then this; and that."]))
        self.assertEqual(plain, [{"type": "text", "text": sentence}])
        self.assertEqual(mixed, [{"type": "text", "text": "Added together; each month apart"}, {"type": "def", "name": "margin", "text": "= a / b; rounded."},
                                 {"type": "text", "text": "Then this; and that."}])

    def test_a_sum_that_opens_with_brackets_keeps_its_name(self):
        (work,) = run(("parse", ["Here: change ((-10.00) - (-31.01)) / (-31.01) = -67.75%; cost now - cost then 10.00 - 31.01 = -21.01."]))[0]
        self.assertEqual([s["name"] for s in work["groups"][0]["sums"]], ["change", "cost now - cost then"])

    def test_odd_texts_are_kept_whole(self):
        odd = ["Here: ", "= 5", "a = b", "x. Here: ", "No sums here: see above.", "A (b = c; d) e.", "Here: a; b; c.", ";;", "1.5 = 1.5"]
        for note, box in zip(odd, run(*[("box", [[n]]) for n in odd])):
            with self.subTest(note=note):
                self.assertEqual(tight(box), tight("How this is worked out " + note))

    def test_the_style_uses_the_pages_own_colours(self):
        css = CSS.read_text(encoding="utf-8")
        self.assertNotRegex(css, r"#[0-9a-fA-F]{3,8}\b|rgb\(")
        self.assertIn(".how-notes", css)


if __name__ == "__main__":
    unittest.main()
