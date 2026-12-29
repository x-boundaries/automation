"""Offline tests for the sales targets on the XB Performance Hub (dashboards/hub/hub_targets.js, #292 rows 183 and 184): the
rules of the rows and the steps of a save with Node, and typing and the chart (row 214) on the page with headless Chrome. Made-up figures and
people only; no network, no Google Sheet. A missing Node or Chrome fails the tests."""

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_xb_dash_top import run_chrome

ROOT = Path(__file__).resolve().parents[1]
HUB, SHARED = ROOT / "dashboards" / "hub", ROOT / "dashboards" / "shared"
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "sales_targets.fake.fixture").read_text(encoding="utf-8"))
HEADER = FIXTURE["rows"][0]

# A made-up Sheet. New rows land where Google documents it: right under the block that starts in A1, over whatever is there.
# Several desks (one a person) can use one Sheet; `meet` holds each save until both have checked.
WORLD = r"""
class Sheet {
  constructor(rows) { this.rows = JSON.parse(JSON.stringify(rows)); this.adds = 0; this.reads = 0; this.wrong = {}; }
  async read() { this.reads++; if (this.wrong.read && this.wrong.read(this.reads)) throw { code: "server_unavailable", svc: "Google Sheets" }; return JSON.parse(JSON.stringify(this.rows)); }
  async add(list) {
    this.adds++;
    const w = this.wrong;
    if (w.meet) await w.meet();
    if (w.refuse) throw { code: "tool_error", svc: "Google Sheets" };
    if (w.lost) throw { code: "server_unavailable", svc: "Google Sheets" };
    let at = 0;
    while (at < this.rows.length && this.rows[at].some((c) => c !== "")) at++;
    list.forEach((r, i) => { this.rows[at + i] = w.alter ? r.map(w.alter) : r.slice(); });
    if (w.noAnswer) throw { code: "server_unavailable", svc: "Google Sheets" };
  }
}
let serial = 0;
class Person {
  constructor(sheet, id, opts) {
    this.later = []; this.drawn = 0; this.saved = [];
    this.d = T.desk(Object.assign({ sheet, me: () => id, may: () => true, now: () => "2027-02-10T15:00:00+08:00", newId: () => "save-test" + (++serial), later: (f) => { this.later.push(f); }, changed: () => { this.drawn++; }, saved: (b) => { this.saved.push(b); } }, opts));
  }
  async open(sheet) { this.d.put(await sheet.read()); await this.d.edit(); return this; }
  type(cells) { Object.keys(cells).forEach((k) => this.d.type(k, cells[k])); return this; }
  async save(cells) { this.type(cells || {}); this.d.check(); if (this.d.state.mode === "check") await this.d.save(); return this.d.state; }
}
const HEAD = [T.HEADER.slice()], S = "2027-03|Shopee", L = "2027-03|Lazada";
const say = (d) => d.state.note && d.state.note.title;
"""
DRIVER = "const T = require(process.argv[1]), F = require('fs').readFileSync(0, 'utf8');\n" + WORLD + r"""
(async () => { const F_ = JSON.parse(F); const f = new Function("T", "Sheet", "Person", "HEAD", "S", "L", "say", "x", "H", "return (async () => {" + F_.code + "})();");
  process.stdout.write(JSON.stringify(await f(T, Sheet, Person, HEAD, S, L, say, F_.x, F_.hm && require(F_.hm)) ?? null)); })().catch((e) => { process.stderr.write(String(e.stack || JSON.stringify(e))); process.exit(1); });
"""


def js(code, x=None, hm=False):
    job = json.dumps({"code": code, "x": x, "hm": str(HUB / "hub_metrics.js") if hm else None})
    p = subprocess.run(["node", "-e", DRIVER, str(HUB / "hub_targets.js")], input=job, capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class Rows(unittest.TestCase):
    def test_the_made_up_sheet_is_read_the_same_way_as_the_emails_read_it(self):
        r = js("const b = T.read(x.rows), t = {}; for (let m = 1; m <= 12; m++) { const ym = T.ymOf(2027, m); t[ym] = T.monthTotal(b, ym); }"
               "return { now: Object.fromEntries(Object.keys(b.now).map((k) => [k, b.now[k].cents])), bad: b.bad, gap: b.gap, clash: b.clash, totals: t, history: b.history.length };", FIXTURE)
        self.assertEqual(r["now"], FIXTURE["targets_cents"])
        self.assertEqual(r["bad"], FIXTURE["bad_rows"])
        self.assertEqual(r["totals"], FIXTURE["month_totals_cents"])
        self.assertEqual((r["gap"], r["clash"], r["history"]), (0, {}, len(FIXTURE["rows"]) - 2))

    def test_what_is_a_figure(self):
        got = js("return x.map((t) => { const c = T.cents(t); return c === undefined ? 'refused' : c; });",
                 ["250,000.50", " 1,200.00 ", "0", "40000", "10000000", "none", "abc", "1.2.3", "-5", "10000001", "1,00", "S$5", "", "1.234", "5-"])
        self.assertEqual(got, [25000050, 120000, 0, 4000000, 1000000000, None] + ["refused"] * 9)

    def test_other_titles_are_refused_and_nothing_is_guessed(self):
        for rows in ([], [["year", "month"]], [["Year"] + HEADER[1:]], [HEADER[::-1]]):
            got = js("try { T.read(x); return 'read'; } catch (e) { return [e.code, e.message]; }", rows)
            self.assertEqual(got[0], "sheet_layout")
            self.assertIn("row 1", got[1])

    def test_a_spoiled_row_loses_only_itself_and_is_named(self):
        for spoiled in (["2027", "13", "Shopee", "5", "none"], ["27", "3", "Shopee", "5", "none"], ["2027", "3", "Shoppee", "5", "none"], ["2027", "3", "Shopee", "5k", "none"],
                        ["2027", "3", "Shopee", "5", ""], ["2027", "3", "Shopee"], ["", "", "", "", "", "someone"]):
            r = js("const b = T.read(x); return [b.bad, b.now[S].cents, b.gap];", [HEADER, ["2027", "3", "Shopee", "100.00", "none", "u", "", ""], spoiled])
            self.assertEqual(r, [[3], 10000, 0], spoiled)

    def test_the_total_needs_every_channel_and_the_together_figure_goes_first(self):
        r = js("""const b = (o) => ({ now: Object.fromEntries(Object.keys(o).map((k) => ["2027-01|" + k, { cents: o[k] }])) });
          const full = { "MG store": 1, Shopify: 2, "JBM store": 0, Shopee: 4, Lazada: 8, "Wholesale and other": 16 };
          return [T.monthTotal(b(full), "2027-01"), T.monthTotal(b(Object.assign({}, full, { "MG store + Shopify": 100 })), "2027-01"),
            T.monthTotal(b({ "MG store + Shopify": 100, "JBM store": 0, "Shopee + Lazada": 50 }), "2027-01"), T.monthTotal(b(Object.assign({}, full, { "JBM store": null })), "2027-01")];""")
        self.assertEqual(r, [31, 128, None, None])


class Pasting(unittest.TestCase):
    def test_a_year_from_excel_gives_96_right_figures(self):
        block = "".join("\t".join(" 1,2%02d.00 " % (m * 8 + c) if c % 2 else "%d" % (m * 1000 + c) for c in range(8)) + "\r\n" for m in range(12))
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); p.d.paste("2027-01|MG store", x); const n = p.d.changes().length; const st = await p.save();
          const b = T.read(s.rows); return { n, title: say(p.d), rows: s.rows.length, cents: [0,1,2,3,4,5,6,7,8,9,10,11].map((m) => T.COLUMNS.map((c) => b.now[T.ymOf(2027, m + 1) + "|" + c].cents)), adds: s.adds };""", block)
        self.assertEqual((r["n"], r["rows"], r["adds"], r["title"]), (96, 97, 1, "Saved."))
        self.assertEqual(r["cents"], [[(1200 + m * 8 + c) * 100 if c % 2 else (m * 1000 + c) * 100 for c in range(8)] for m in range(12)])

    def test_it_starts_at_the_box_and_an_empty_cell_leaves_its_box_alone(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); p.type({ "2027-11|Shopee": "5" });
          p.d.paste("2027-10|JBM store", "1\\t2\\n3\\t\\n"); return p.d.changes().map((c) => [c.key, c.now]);""")
        self.assertEqual(r, [["2027-10|JBM store", 100], ["2027-10|Shopee", 200], ["2027-11|JBM store", 300], ["2027-11|Shopee", 500]])

    def test_a_block_that_does_not_fit_or_holds_words_changes_nothing(self):
        for at, block, words in (("2027-11|MG store", "1\n2\n3", "3 rows"), ("2027-01|Wholesale and other", "1\t2", "2 columns"), ("2027-01|MG store", "Jan\t5", '"Jan"'), ("2027-01|MG store", "5\t-3", '"-3"')):
            r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); p.d.paste(x[0], x[1]); return [p.d.changes().length, say(p.d), p.d.state.note.detail];""", [at, block])
            self.assertEqual(r[:2], [0, "Nothing was pasted."])
            self.assertIn(words, r[2])

    def test_every_empty_month_fills_only_the_empty_ones(self):
        r = js("""const s = new Sheet(HEAD.concat([["2027", "3", "Shopee", "7.00", "none", "u", "", ""]])), p = await new Person(s, "A").open(s);
          p.type({ "2027-04|Shopee": "9" }); p.d.fill("Shopee", "5,000"); return p.d.changes().map((c) => [c.key.slice(5, 7), c.now]);""")
        self.assertEqual(r, [["%02d" % m, 900 if m == 4 else 500000] for m in range(1, 13) if m != 3])


class Saving(unittest.TestCase):
    def test_three_figures_are_three_rows_and_saved_is_said_only_after_reading_them_back(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "u-one").open(s); const before = s.reads;
          p.type({ [S]: "42,000", [L]: "20000.5", "2027-03|JBM store": "0" }); p.d.check(); const list = p.d.changes(), mode = p.d.state.mode; const wait = p.d.save(); const during = [p.d.state.mode, say(p.d)]; await wait;
          return { rows: s.rows.slice(1), list, mode, during, after: p.d.state.mode, title: say(p.d), reads: s.reads - before, told: p.saved.length, now: p.d.value(S), left: p.d.changes().length };""")
        self.assertEqual(r["rows"], [["2027", "3", c, t, "none", "u-one", "2027-02-10T15:00:00+08:00", r["rows"][0][7]] for c, t in (("JBM store", "0.00"), ("Shopee", "42000.00"), ("Lazada", "20000.50"))])
        self.assertEqual([(c["key"], c["was"], c["now"], c["over"]) for c in r["list"]], [("2027-03|JBM store", None, 0, False), ("2027-03|Shopee", None, 4200000, False), ("2027-03|Lazada", None, 2000050, False)])
        self.assertEqual((r["mode"], r["during"], r["after"], r["title"]), ("check", ["saving", None], "look", "Saved."))
        self.assertEqual((r["reads"], r["told"], r["now"], r["left"]), (2, 1, "42,000", 0), "once before the save, once after it")

    def test_nothing_is_written_when_somebody_changed_the_same_box(self):
        r = js("""const s = new Sheet(HEAD), a = await new Person(s, "u-one").open(s), b = await new Person(s, "u-two").open(s);
          await a.save({ [S]: "42000" }); await b.save({ [S]: "45000", [L]: "1" });
          const at = { mode: b.d.state.mode, clash: b.d.state.conflicts, rows: s.rows.length, typed: b.d.value(S) };
          b.d.pick(S, "mine"); const mid = b.d.state.mode; await b.d.save(); return { at, mid, rows: s.rows.slice(1).map((r) => r.slice(2, 6)), title: say(b.d) };""")
        self.assertEqual((r["at"]["mode"], r["at"]["rows"], r["at"]["typed"]), ("conflict", 2, "45000"))
        self.assertEqual(r["at"]["clash"], [{"key": "2027-03|Shopee", "was": None, "theirs": 4200000, "by": "u-one", "at": "2027-02-10T15:00:00+08:00", "mine": 4500000}])
        self.assertEqual(r["mid"], "check", "checked once more before it is saved")
        self.assertEqual(r["rows"], [["Shopee", "42000.00", "none", "u-one"], ["Shopee", "45000.00", "42000.00", "u-two"], ["Lazada", "1.00", "none", "u-two"]])
        self.assertEqual(r["title"], "Saved.")

    def test_keep_theirs_leaves_their_figure_and_saves_the_rest(self):
        r = js("""const s = new Sheet(HEAD), a = await new Person(s, "A").open(s), b = await new Person(s, "B").open(s);
          await a.save({ [S]: "42000" }); await b.save({ [S]: "45000", [L]: "1" }); b.d.pick(S, "theirs"); await b.d.save();
          const c = await new Person(s, "C").open(s); await a.d.edit(); await c.save({ [L]: "2" }); await a.save({ [L]: "3" }); a.d.pick(L, "theirs"); return { rows: s.rows.slice(1).map((r) => r.slice(2, 4)), mode: a.d.state.mode, title: say(a.d) };""")
        self.assertEqual(r["rows"], [["Shopee", "42000.00"], ["Lazada", "1.00"], ["Lazada", "2.00"]])
        self.assertEqual((r["mode"], r["title"]), ("edit", "Nothing is left to save."))

    def test_two_people_in_different_boxes_both_stay(self):
        r = js("""const s = new Sheet(HEAD), a = await new Person(s, "A").open(s), b = await new Person(s, "B").open(s);
          await a.save({ [S]: "1" }); await b.save({ [L]: "3" }); const n = T.read(s.rows).now; return [n[S].cents, n[L].cents, say(b.d)];""")
        self.assertEqual(r, [100, 300, "Saved."])

    def test_two_saves_in_the_same_moment_lose_nothing_and_both_are_told(self):
        # Both check before either adds its row. The first to finish reads the Sheet before the other's row is in, so it looks once more.
        r = js("""const out = [];
          for (const order of [["A", "B"], ["B", "A"]]) {
            const s = new Sheet(HEAD), p = { A: await new Person(s, "A").open(s), B: await new Person(s, "B").open(s) }, open = {}; let n = 0;
            const waits = {}; s.wrong.meet = () => new Promise((r) => { waits[n++ ? "B" : "A"] = r; });
            const a = p.A.save({ [S]: "100" }); while (n < 1) await new Promise(setImmediate); const b = p.B.save({ [S]: "200" }); while (n < 2) await new Promise(setImmediate);
            const run = { A: a, B: b }; waits[order[0]](); await run[order[0]]; const first = [say(p[order[0]].d), p[order[0]].d.clashes().length]; waits[order[1]](); await run[order[1]];
            s.wrong.meet = null; for (const f of p[order[0]].later) await f();
            const seen = order.map((w) => p[w].d.clashes().map((c) => [c.key, c.now, c.other, c.by, c.otherBy]));
            const last = p[order[0]]; last.d.settle(S, 10000); const mid = last.d.state.mode; await new Promise(setImmediate); while (last.d.state.mode === "opening") await new Promise(setImmediate); await last.d.save();
            out.push({ first, seen, rows: s.rows.length, settled: T.read(s.rows).clash, now: T.read(s.rows).now[S].cents, title: say(last.d) });
          } return out;""")
        for got, (first, second) in zip(r, ((("A", 10000), ("B", 20000)), (("B", 20000), ("A", 10000)))):
            self.assertEqual(got["first"], ["Saved.", 0], "the first one cannot know yet")
            want = [["2027-03|Shopee", second[1], first[1], second[0], first[0]]]
            self.assertEqual(got["seen"], [want, want], "both are told, with both figures")
            self.assertEqual((got["rows"], got["settled"], got["now"], got["title"]), (4, {}, 10000, "Saved."))

    def test_the_figure_that_counts_can_be_confirmed_too(self):
        r = js("""const s = new Sheet(HEAD.concat([["2027", "3", "Shopee", "100.00", "none", "A", "", "1"], ["2027", "3", "Shopee", "200.00", "none", "B", "", "2"]])), p = await new Person(s, "A").open(s);
          await p.d.settle(S, 20000); const n = p.d.changes().length; await p.d.save(); return [n, s.rows[3].slice(2, 5), p.d.clashes().length, say(p.d)];""")
        self.assertEqual(r, [1, ["Shopee", "200.00", "200.00"], 0, "Saved."])

    def test_a_refused_or_lost_save_is_never_called_saved_and_keeps_what_was_typed(self):
        for wrong, title in (("refuse", "Not saved."), ("lost", "The save may still arrive.")):
            r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); s.wrong[x] = true; await p.save({ [S]: "45000" });
              return { mode: p.d.state.mode, title: say(p.d), detail: p.d.state.note.detail, typed: p.d.value(S), adds: s.adds, told: p.saved.length, rows: s.rows.length };""", wrong)
            self.assertEqual((r["mode"], r["title"], r["typed"], r["adds"], r["told"], r["rows"]), ("edit", title, "45000", 1, 0, 1), wrong)
            self.assertIn("Google Sheets refused it" if wrong == "refuse" else "Google may still add it", r["detail"])

    def test_only_a_refusal_is_not_saved_and_an_unknown_end_says_so_after_drop_it_too(self):
        r = js("""const out = {};
          for (const code of ["tool_error", "needs_reauth", "approval_required", "server_unavailable", "upstream_error", "response_too_large", "something_new", null]) {
            const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); s.add = async () => { if (code) throw { code, svc: "Google Sheets" }; }; await p.save({ [S]: "45000" });
            const at = say(p.d); p.d.cancel(); p.d.drop(); out[code] = [at, say(p.d) || ""];
          } return out;""")
        for code, got in r.items():
            sure = code in ("tool_error", "needs_reauth", "approval_required")
            self.assertEqual(got, ["Not saved.", ""] if sure else ["The save may still arrive.", "The last save could not be checked."], code)

    def test_a_save_that_lands_after_the_page_looked_is_found_and_not_added_again(self):
        r = js("""const s = new Sheet(HEAD), add = s.add.bind(s), p = await new Person(s, "A").open(s); let land;
          s.add = async (l) => { land = () => add(l); throw { code: "server_unavailable", svc: "Google Sheets" }; };
          await p.save({ [S]: "45000" }); const at = [say(p.d), p.d.state.mode, p.d.value(S)]; await land(); p.d.check(); await p.d.save();
          return [at, say(p.d), p.d.value(S), s.rows.length];""")
        self.assertEqual(r, [["The save may still arrive.", "edit", "45000"], "These figures are in the Sheet already.", "45,000", 2])

    def test_when_the_answer_never_comes_the_sheet_decides(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); s.wrong.noAnswer = true; await p.save({ [S]: "45000" }); return [say(p.d), s.rows.length, s.adds];""")
        self.assertEqual(r, ["Saved.", 2, 1])

    def test_when_the_sheet_cannot_be_read_back_it_says_so_and_does_not_save_twice(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); const n = s.reads; s.wrong.read = (i) => i === n + 2; await p.save({ [S]: "45000" });
          const at = [say(p.d), p.d.state.mode, p.d.value(S), p.saved.length]; p.d.check(); await p.d.save(); const again = [say(p.d), p.d.state.mode, s.rows.length, s.adds];
          const t = new Sheet(HEAD), q = await new Person(t, "B").open(t), m = t.reads; t.wrong.read = (i) => i === m + 2; await q.save({ [S]: "45000" }); q.d.cancel(); q.d.drop(); return { at, again, dropped: say(q.d) };""")
        self.assertEqual(r["dropped"], "The last save could not be checked.", "the figures on screen may be the old ones")
        self.assertEqual(r["at"], ["The save was sent, but could not be checked.", "edit", "45000", 0])
        self.assertEqual(r["again"], ["These figures are in the Sheet already.", "look", 2, 1])

    def test_when_the_sheet_cannot_be_read_first_nothing_is_written(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); s.wrong.read = () => true; await p.save({ [S]: "45000" }); return [say(p.d), p.d.state.mode, p.d.value(S), s.adds];""")
        self.assertEqual(r, ["Nothing was saved.", "edit", "45000", 0])

    def test_a_sheet_that_changes_what_was_saved_is_not_called_saved(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); s.wrong.alter = (c) => (c === "45000.00" ? "45000" : c); await p.save({ [S]: "45000" }); return [say(p.d), p.d.state.note.detail, p.d.state.mode];""")
        self.assertEqual(r[0], "The Sheet changed what was saved.")
        self.assertIn("plain text", r[1])

    def test_rows_that_google_wrote_twice_are_saved_and_the_figure_is_right(self):
        r = js("""const s = new Sheet(HEAD), add = s.add.bind(s), p = await new Person(s, "A").open(s); s.add = async (l) => { await add(l); await add(l); };
          await p.save({ [S]: "45000", [L]: "1" }); return [say(p.d), p.d.value(S), p.d.clashes().length, s.rows.length];""")
        self.assertEqual(r, ["Saved.", "45,000", 0, 5])

    def test_an_empty_row_stops_saving_before_a_row_lands_on_another(self):
        r = js("""const rows = HEAD.concat([["2027", "3", "Lazada", "1.00", "none", "u", "", "1"], ["", ""], ["2027", "4", "Lazada", "2.00", "none", "u", "", "2"]]);
          const s = new Sheet(rows), p = await new Person(s, "A").open(s); const at = [p.d.state.mode, say(p.d), p.d.state.note.detail];
          const t = new Sheet(HEAD.concat([rows[1], rows[3]])), q = await new Person(t, "B").open(t); t.rows.splice(2, 0, ["", ""]); await q.save({ [S]: "5" });
          return { at, later: [q.d.state.mode, say(q.d), q.d.value(S)], adds: [s.adds, t.adds] };""")
        self.assertEqual(r["at"][:2], ["look", "Nothing can be saved now."])
        self.assertIn("Row 3", r["at"][2])
        self.assertEqual(r["later"], ["edit", "Nothing can be saved now.", "5"])
        self.assertEqual(r["adds"], [0, 0])

    def test_a_box_that_holds_no_figure_is_named_and_nothing_is_saved(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); await p.save({ [S]: "45k", [L]: "1", "2027-04|MG store": "-5" }); return [p.d.state.mode, say(p.d), p.d.state.note.list, s.adds];""")
        self.assertEqual(r, ["edit", "Nothing is saved: these boxes do not hold a figure.", ["Shopee, Mar 2027: 45k", "MG store, Apr 2027: -5"], 0])

    def test_a_month_that_is_over_is_marked_and_can_be_changed(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); p.type({ "2027-01|Shopee": "5", "2027-02|Shopee": "6" }); p.d.check(); const over = p.d.changes().map((c) => c.over); await p.d.save(); return [over, s.rows.length];""")
        self.assertEqual(r, [[True, False], 3])

    def test_take_away_and_put_back(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); await p.save({ [S]: "40000" }); await p.d.edit(); await p.save({ [S]: "" });
          const gone = [s.rows[2].slice(3, 5), p.d.value(S)], list = p.d.history(); await p.d.putBack(S, list[0].before); const mode = p.d.state.mode; await p.d.save();
          return { gone, list: list.map((h) => [h.cents, h.before, h.undo]), mode, row: s.rows[3].slice(3, 5), now: p.d.value(S), undo: p.d.history().map((h) => h.undo) };""")
        self.assertEqual(r["gone"], [["none", "40000.00"], ""])
        self.assertEqual(r["list"], [[None, 4000000, True], [4000000, None, False]], "newest first; what already holds has no button")
        self.assertEqual((r["mode"], r["row"], r["now"]), ("check", ["40000.00", "none"], "40,000"))
        self.assertEqual(r["undo"], [True, False, True])

    def test_only_who_may_edit_can_open_the_boxes(self):
        r = js("""const s = new Sheet(HEAD), p = new Person(s, "A", { may: () => false }); p.d.put(await s.read()); await p.d.edit(); await p.d.putBack(S, 1); await p.d.settle(S, 1); p.d.type(S, "5"); p.d.check(); await p.d.save();
          const q = new Person(s, "", {}); await q.open(s); return [p.d.state.mode, s.reads, s.adds, p.d.changes().length, q.d.state.mode, say(q.d)];""")
        self.assertEqual(r, ["look", 2, 0, 0, "look", "Nothing can be saved now."], "only the test's own two reads: Google Sheets is not even asked")

    def test_cancel_asks_before_it_drops_what_was_typed(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); p.d.cancel(); const none = p.d.state.mode; await p.d.edit(); p.type({ [S]: "5" }); p.d.cancel(); const ask = [p.d.state.mode, p.d.state.dropping, p.d.value(S)];
          p.d.stay(); const stay = p.d.state.dropping; p.d.cancel(); p.d.drop(); return { none, ask, stay, end: [p.d.state.mode, p.d.value(S)] };""")
        self.assertEqual(r, {"none": "look", "ask": ["edit", True, "5"], "stay": False, "end": ["look", ""]})

    def test_a_reload_does_not_touch_what_is_being_typed(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); p.type({ [S]: "5" }); s.rows.push(["2027", "3", "Shopee", "9.00", "none", "B", "", "1"]); p.d.put(await s.read());
          const at = [p.d.state.mode, p.d.value(S)]; await p.save(); return { at, then: p.d.state.mode };""")
        self.assertEqual(r, {"at": ["edit", "5"], "then": "conflict"})

    def test_a_figure_typed_or_pasted_as_it_was_never_goes_over_a_colleagues_new_one(self):
        """The list before the save does not name such a box, so nobody said yes to it."""
        for what, way in (("pasted", """p.d.paste(S, "42,500\\t33,333");"""), ("typed back", """p.d.type(S, "1"); p.d.type(S, "42500"); p.type({ [L]: "33333" });""")):
            with self.subTest(what):
                r = js("""const s = new Sheet(HEAD.concat([["2027", "3", "Shopee", "42500.00", "none", "B", "", "1"]])), p = await new Person(s, "A").open(s); """ + way + """ p.d.check(); const listed = p.d.changes().map((c) => c.key);
                  s.rows.push(["2027", "3", "Shopee", "55555.00", "42500.00", "B", "", "2"]); await p.d.save();
                  return { listed, end: [p.d.state.mode, say(p.d), p.d.state.note.detail], added: s.rows.slice(3).map((c) => c.slice(2, 5)), shopee: p.d.value(S) };""")
                self.assertEqual(r, {"listed": ["2027-03|Lazada"], "end": ["look", "Saved.", "1 change is in the Sheet."], "added": [["Lazada", "33333.00", "none"]], "shopee": "55,555"})

    def test_drop_it_shows_the_newest_rows_the_page_has_read(self):
        """#292 row 204: they came with a Reload while the boxes were open, or with the look before a save."""
        theirs = """s.rows.push(["2027", "3", "Shopee", "9.00", "none", "B", "", "1"]);"""
        ways = {"reload": theirs + ' p.d.put(await s.read()); p.type({ [L]: "5" });',
                "reload, nothing typed": theirs + " p.d.put(await s.read());",
                "look before a save": theirs + ' await p.save({ [S]: "5" }); const mode = p.d.state.mode; p.d.back(); if (mode !== "conflict") throw new Error(mode);',
                "reload after the look before a save": theirs + """ await p.save({ [S]: "5" }); s.rows.push(["2027", "3", "Shopee", "9.50", "9.00", "B", "", "2"], ["2027", "3", "Lazada", "7.00", "none", "B", "", "2"]);
                  p.d.put(await s.read()); p.d.pick(S, "theirs");""",
                "a save that was refused": theirs + ' s.wrong.refuse = true; await p.save({ [L]: "5" });'}
        for what, code in ways.items():
            r = js('const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); ' + code + " p.d.cancel(); if (p.d.state.dropping) p.d.drop(); return [p.d.state.mode, p.d.value(S), p.d.value(L), p.d.history().length, s.rows.length];")
            self.assertEqual(r, ["look", "9.50", "7", 3, 4] if what.startswith("reload after") else ["look", "9", "", 1, 2], what)

    def test_a_save_that_ends_after_the_hub_was_locked_shows_nothing(self):
        r = js("""const s = new Sheet(HEAD), p = await new Person(s, "A").open(s); p.type({ [S]: "5" }); p.d.check(); const w = p.d.save(); p.d.reset(); await w; return [p.d.state.mode, p.d.state.book, p.d.state.note, p.saved.length];""")
        self.assertEqual(r, ["look", None, None, 0])


class WhatTheHubCompares(unittest.TestCase):
    """The typed targets in the Hub's own pace figures (hub_metrics.js), on its made-up sales of January to 15 March 2027."""

    def pace(self, cells, picked=("esales",)):
        fx = json.loads((ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture").read_text(encoding="utf-8"))["pace"]
        return js("""const rows = HEAD.slice(); Object.keys(x.cells).forEach((c) => { for (let m = 1; m <= 12; m++) if (x.cells[c][m - 1] !== null) rows.push(["2027", String(m), c, x.cells[c][m - 1], "none", "u", "", ""]); });
          const model = H.parseItemDays(x.fx.item_days), feed = H.parseMarginFeed(x.fx.feed), rest = H.groupOptions(model).filter((k) => ["esales", "shopify", "mg", "jbm"].indexOf(k) < 0);
          const s = T.toSupplied(T.read(rows), 2027, rest); return { b: H.budgetPace(model, s, { asOfMonth: "2027-03", channels: x.picked }), t: H.targetPace(feed, s, { platform: "Shopee", asOfMonth: "2027-03" }), s,
            table: H.reportTables(H.monthlyReport(feed, "2027-03", { model, supplied: s })).tables.filter((t) => t.key === "pace")[0] };""", {"cells": cells, "fx": fx, "picked": list(picked)}, hm=True)

    def test_the_figure_for_both_goes_before_the_two_parts(self):
        self.assertEqual(self.pace({"Shopee": ["1000.00"] * 12, "Lazada": ["500.00"] * 12})["b"]["plan"], 12 * 150000)
        r = self.pace({"Shopee": ["1000.00"] * 12, "Lazada": ["500.00"] * 12, "Shopee + Lazada": ["1700.00"] * 12})
        self.assertEqual((r["b"]["plan"], r["t"]["plan"]), (12 * 170000, 1200000), "and Shopee keeps a target of its own beside it")
        self.assertEqual(r["b"]["label"], "Manual figure: Sales targets page")
        self.assertEqual([x["label"] for x in r["table"]["rows"]], ["Target (Shopee + Lazada)", "Target (Shopee)"])
        self.assertRegex(r["table"]["rows"][0]["cells"][0], r"^Actual to date .* expected to date: (ahead|behind) by ")
        self.assertEqual(r["table"]["title"], "3. Sales targets")

    def test_a_missing_month_is_named_and_nothing_is_compared(self):
        r = self.pace({"Shopee": ["1000.00"] * 12, "Lazada": ["500.00"] * 6 + [None] + ["500.00"] * 5})
        self.assertEqual((r["b"]["state"], r["b"]["text"]), ("none", "Not shown: no target typed for Shopee + Lazada in Jul 2027."))
        self.assertIn(r["t"]["state"], ("ahead", "behind"), "Shopee has every month")

    def test_mg_store_and_shopify_together_or_each_on_its_own(self):
        both, one = "MG store + Shopify", ["1.00"] * 12
        self.assertEqual(self.pace({both: ["3000.00"] * 12}, ("mg", "shopify"))["b"]["plan"], 3600000)
        self.assertEqual(self.pace({both: ["3000.00"] * 12}, ("mg",))["b"]["text"], "No target typed yet for MG store.")
        self.assertEqual(self.pace({both: ["3000.00"] * 12, "MG store": one, "Shopify": one}, ("mg", "shopify"))["b"]["plan"], 3600000)
        self.assertEqual(self.pace({both: ["3000.00"] * 6 + [None] * 6, "MG store": one, "Shopify": one}, ("mg",))["b"]["plan"], 1200)
        self.assertEqual(self.pace({both: ["3000.00"] * 6 + [None] * 6, "Shopify": one}, ("mg", "shopify"))["b"]["text"], "Not shown: no target typed for MG store + Shopify in Jul to Dec 2027.")

    def test_a_year_without_a_target_is_as_today(self):
        self.assertIsNone(js("return T.toSupplied(T.read(x), 2028, ['rest']);", FIXTURE["rows"]))
        gone = js("return T.toSupplied(T.read(HEAD.concat([['2027','1','Shopee','5.00','none','','',''],['2027','1','Shopee','none','5.00','','','']])), 2027, []);")
        self.assertIsNone(gone, "a target that was taken away is none")

    def test_what_ask_claude_reads(self):
        r = js("return T.askView(T.read(x), 2027, (ym) => (ym === '2027-01' ? { total: 4975000 } : null));", FIXTURE["rows"])
        self.assertEqual(r["months"][0], {"month": "2027-01", "targets": {"MG store + Shopify together": 30500, "JBM store": 1000, "Shopee": 40000, "Lazada": 20000, "Wholesale and other": 8000}, "total_target": 99500, "net_sales_so_far": 49750})
        self.assertEqual((r["months"][6]["total_target"], r["months"][6]["net_sales_so_far"]), (None, None))


class SalesOfAMonth(unittest.TestCase):
    """What stands beside a target, from the Hub's own figures: one place for the table, the chart and Ask Claude."""

    FX = json.loads((ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture").read_text(encoding="utf-8"))["pace"]
    CODE = """const model = H.parseItemDays(x.item_days), feed = x.feed && H.parseMarginFeed(x.feed), at = (ym) => { const m = T.monthSales(H, model, feed, ym); return m && Object.assign({}, m, { of: Object.fromEntries(T.COLUMNS.map((c) => [c, m.of(c)])) }); };
      return { months: ["2026-12", "2027-01", "2027-02", "2027-03", "2027-04"].map(at), all: ["2027-01", "2027-02", "2027-03"].filter((ym) => ym >= x.from).map((ym) => { const p = H.monthPeriod(model, ym); return H.totals(model, p.from, p.to, H.groupOptions(model)).sales; }) };"""

    def test_each_channel_and_the_total_as_the_hub_counts_them(self):
        r = js(self.CODE, dict(self.FX, **{"from": "2027-01"}), hm=True)
        self.assertEqual([m and m["total"] for m in r["months"]], [None] + r["all"] + [None])
        self.assertEqual([(m["day"], m["days"], m["part"]) for m in r["months"][1:4]], [(31, 31, False), (28, 28, False), (15, 31, True)])
        self.assertEqual(r["months"][2]["of"], {"MG store": 0, "Shopify": 29000, "MG store + Shopify": 29000, "JBM store": 0, "Shopee": 80000, "Lazada": 40000, "Shopee + Lazada": 120000, "Wholesale and other": 0})
        for m in r["months"][1:4]:
            self.assertEqual(sum(m["of"][c] for c in ("MG store + Shopify", "JBM store", "Shopee + Lazada", "Wholesale and other")), m["total"])

    def test_shopee_and_lazada_apart_only_when_the_feed_agrees_with_the_whole(self):
        off = json.loads(json.dumps(self.FX))
        off["feed"]["months"] = off["feed"]["months"][1:]
        more = json.loads(json.dumps(self.FX))
        more["item_days"]["rows"][0][4] = more["item_days"]["rows"][0][6] = 100100
        for what, fx, both in (("no such month in the feed", off, 100000), ("no feed", dict(self.FX, feed=None), 100000), ("S$1 apart", more, 100100)):
            jan = js(self.CODE, dict(fx, **{"from": "2027-01"}), hm=True)["months"][1]["of"]
            self.assertEqual((jan["Shopee"], jan["Lazada"], jan["Shopee + Lazada"]), (None, None, both), what)

    def test_a_month_that_the_hub_holds_only_from_its_middle_has_no_sales(self):
        late = json.loads(json.dumps(self.FX))
        late["item_days"]["data_from"] = "2027-01-05"
        late["item_days"]["rows"] = [[r[0] - 4] + r[1:] for r in late["item_days"]["rows"]]
        r = js(self.CODE, dict(late, **{"from": "2027-02"}), hm=True)
        self.assertEqual([m and m["total"] for m in r["months"]][:3], [None, None, r["all"][0]])


class TheChart(unittest.TestCase):
    """The words and the marks of the chart, for each kind of month (row 214). The names of the marks are what a screen reader says."""

    CODE = """const sold = (t, day, days, of) => ({ total: t, day, days, part: day < days, of: (c) => (of[c] !== undefined ? of[c] : c.split(" + ").reduce((a, p) => a + of[p], 0)) });
      const b = { "MG store": 1000, Shopify: 500, "JBM store": 100, Shopee: 400, Lazada: 200, "Wholesale and other": 300 };
      const tab = T.make(Object.assign({ me: () => "A", may: () => false, now: () => x.at || "2027-03-10T15:00:00+08:00", esc: String, timeOf: String, how: (n) => n.join(" "), phone: () => false, profiles: () => Promise.resolve({}), draw: () => {} },
        { sales: (ym) => (ym === "2027-03" ? x.now && sold(...x.now) : null) }));
      tab.desk.put(HEAD.concat(Object.entries(Object.assign({}, b, x.targets)).filter((e) => e[1] !== null).map(([c, v]) => ["2027", "3", c, v.toFixed(2), "none", "u", "", ""])));
      if (x.open) { const root = { ownerDocument: { defaultView: { addEventListener() {} } }, on: {}, addEventListener(t, f) { (this.on[t] = this.on[t] || []).push(f); }, contains: () => true, querySelectorAll: () => [] }, m = { tagName: "BUTTON", closest: (q) => (q === "[data-xbc-key]" ? m : q === "[data-xbc]" ? { getAttribute: () => "hub-targets" } : null), matches: () => false, getAttribute: () => "hub-targets|" + x.open };
        tab.mount(root); root.on.click.forEach((f) => f({ target: m })); }
      const html = tab.html(), said = {}; for (const m of html.matchAll(/data-xbc-key="hub-targets\\|([^"]*)" tabindex="-?\\d" aria-label="([^"]*)"/g)) said[m[1]] = m[2];
      const row = (k) => html.split('data-xbc-key="hub-targets|' + k + '"')[1].split('<span class="xbc-said')[0].replace(/<[^>]+>/g, " ").replace(/^[^>]*>/, "").replace(/\\s+/g, " ").trim();
      return { said, rows: Object.fromEntries(Object.keys(said).map((k) => [k, row(k)])), cap: (html.match(/xbc-cap keep"[^>]*>(.*?)</) || [])[1], sum: html.match(/<p class="tg-sum[^"]*">(.*?)<\\/p>/)[1], legend: (html.match(/xbc-legend">(.*?)<\\/div>/) || ["", ""])[1].replace(/<[^>]+>/g, "|").replace(/\\|+/g, "|"), striped: (html.match(/xbc-bar part/g) || []).length };"""

    def draw(self, now=None, at=None, open=None, **targets):
        return js(self.CODE, {"now": now, "at": at, "open": open, "targets": {k.replace("_and_", " + ").replace("_", " "): v for k, v in targets.items()}})

    SOLD = {"MG store": 40000, "Shopify": 10000, "JBM store": 0, "Shopee": 30000, "Lazada": 10000, "Wholesale and other": 30000}

    def test_a_month_that_still_runs_is_compared_with_its_even_pace(self):
        r = self.draw([120000, 9, 31, self.SOLD])
        self.assertEqual(list(r["said"]), ["MG store", "Shopify", "JBM store", "Shopee", "Lazada", "Wholesale and other", "all"])
        self.assertEqual(r["said"]["MG store"], "MG store. On pace. S$400. MG store, 1 to 9 Mar 2027, still running. 40.0% of the target S$1,000. S$600 to go")
        self.assertTrue(r["said"]["Shopify"].startswith("Shopify. Behind pace. S$100."))
        self.assertEqual(r["rows"]["MG store"], "MG store On pace 40.0% S$400 of S$1,000")
        self.assertEqual(r["rows"]["Shopify"], "Shopify Behind pace 20.0% S$100 of S$500")
        self.assertEqual(r["rows"]["JBM store"], "JBM store Behind pace 0.0% S$0 of S$100")
        self.assertEqual(r["rows"]["Wholesale and other"], "Wholesale and other On pace 100.0% S$300 of S$300")
        self.assertEqual(r["rows"]["all"], "All channels On pace 48.0% S$1,200 of S$2,500")
        self.assertEqual(r["sum"], "All channels: S$1,200 of S$2,500, 48.0% of target after 9 of 31 days (even pace 29.0%).")
        self.assertEqual(r["striped"], 6, "every bar; the zero has none")
        self.assertEqual(r["legend"], "|Target|Even pace to 9 Mar|Month still running|")

    def test_a_month_that_is_over_and_not_whole_in_the_files_does_not_run_any_more(self):
        r = self.draw([120000, 28, 31, self.SOLD], at="2027-04-02T09:00:00+08:00")
        self.assertIn("MG store, 1 to 28 Mar 2027, later days are not in yet.", r["said"]["MG store"])
        self.assertEqual(r["legend"], "|Target|Even pace to 28 Mar|Not every day is in yet|")
        self.assertIn("MG store, 1 Mar 2027, still running.", self.draw([120000, 1, 31, self.SOLD])["said"]["MG store"])

    def test_a_whole_month_met_its_target_or_was_short(self):
        r = self.draw([120000, 31, 31, self.SOLD])
        self.assertEqual((r["rows"]["MG store"], r["rows"]["Wholesale and other"]), ("MG store Short 40.0% S$400 of S$1,000", "Wholesale and other Target met 100.0% S$300 of S$300"))
        self.assertIn("MG store, Mar 2027. 40.0% of the target S$1,000. S$600 short", r["said"]["MG store"])
        self.assertTrue(r["said"]["MG store"].startswith("MG store. Short. ") and r["said"]["Wholesale and other"].startswith("Wholesale and other. Target met. "))
        self.assertIn("Exactly on target", r["said"]["Wholesale and other"])
        self.assertEqual((r["sum"], r["striped"]), ("All channels: S$1,200 of S$2,500, 48.0% of target. 1 of 6 met their target.", 0))

    def test_a_figure_for_two_channels_is_one_bar_with_both_in_it(self):
        r = self.draw([120000, 9, 31, self.SOLD], Shopee_and_Lazada=800)
        self.assertEqual(list(r["said"]), ["MG store", "Shopify", "JBM store", "Shopee + Lazada", "Wholesale and other", "all"])
        self.assertEqual(r["said"]["Shopee + Lazada"], "Shopee + Lazada. On pace. S$400. Shopee + Lazada, 1 to 9 Mar 2027, still running. 50.0% of the target S$800. S$400 to go. Shopee S$300, own target S$400. Lazada S$100, own target S$200")
        self.assertIn("|Shopee|Lazada|", r["legend"], "two colours in one bar are named")
        r = self.draw([120000, 9, 31, dict(self.SOLD, Shopee=None, Lazada=None, **{"Shopee + Lazada": 40000})], Shopee_and_Lazada=800)
        self.assertTrue(r["said"]["Shopee + Lazada"].endswith("S$400 to go"), "the parts are not known, the figure for both is")
        self.assertNotIn("|Shopee|", r["legend"])

    def test_no_target_no_sales_and_a_target_of_zero_are_said_and_never_look_like_zero(self):
        r = self.draw([120000, 9, 31, dict(self.SOLD, Shopee=None, Lazada=None)], Shopify=None, JBM_store=0)
        self.assertEqual(r["rows"]["Shopify"], "Shopify No target yet - S$100 sold")
        self.assertEqual(r["rows"]["JBM store"], "JBM store Target is 0 - S$0 of S$0")
        self.assertEqual([r["said"][c].count(w) for c, w in (("Shopify", "No target yet"), ("JBM store", "Target is 0"), ("Shopee", "No figure"))], [1, 1, 1], "said, and once")
        self.assertEqual(r["rows"]["Shopee"], "Shopee No figure - Target S$400")
        self.assertEqual(r["rows"]["all"], "All channels No target yet - S$1,200 sold")
        self.assertEqual(r["sum"], "All channels: S$1,200 after 9 of 31 days. There is no total target yet: not every channel has one.")
        self.assertIn("|No target or no figure|", r["legend"])

    def test_a_month_without_a_finished_day(self):
        r = self.draw(None)
        self.assertEqual(r["rows"]["MG store"], "MG store No finished day yet - Target S$1,000")
        self.assertEqual(r["said"]["MG store"], "MG store. No finished day yet. MG store, Mar 2027. The target is S$1,000")
        self.assertEqual(r["sum"], "Mar 2027 has no finished day yet.")

    def test_a_month_with_cents_reads_the_same_in_the_row_the_tip_and_over_its_column(self):
        for cents, said in ((71360, "S$714"), (-71360, "-S$714"), (-51, "-S$1"), (-50, "S$0"), (-40, "S$0")):
            r = self.draw([cents, 9, 31, {c: cents if c == "JBM store" else 0 for c in self.SOLD}], open="JBM store")
            self.assertEqual((r["rows"]["JBM store"].split("% ")[1], r["said"]["JBM store"].split(". ")[2], r["cap"]), (said + " of S$100", said, said))

    def test_more_given_back_than_sold(self):
        r = self.draw([-50000, 9, 31, dict(self.SOLD, **{"MG store": -20000})])
        self.assertEqual(r["rows"]["MG store"], "MG store Behind pace -20.0% -S$200 of S$1,000")
        self.assertIn("S$1,200 to go", r["said"]["MG store"])


class Words(unittest.TestCase):
    HTML = """const tab = T.make({ me: () => "A", may: () => false, now: () => "2027-03-10T15:00:00+08:00", esc: String, timeOf: String, how: () => "", phone: () => false, sales: () => null,
      profiles: () => Promise.resolve({}), draw: () => {} }), show = (rows) => { tab.desk.put(HEAD.concat(rows)); return tab.html().replace(/<[^>]+>/g, " ").replace(/\\s+/g, " "); };
      const row = (now, before, by, id) => ["2027", "3", "Shopee", now, before, by, "", id];"""

    def test_the_page_says_where_shopee_and_lazada_sales_come_from(self):
        page, ask = js(self.HTML + "return [show([]), T.askView(T.read(HEAD), 2027, () => null).sales_from];")
        self.assertNotIn("the same way", page)
        for said in (page, ask):
            self.assertIn("The Hub counts Shopee and Lazada from SiteGiant. Orders that SiteGiant's file does not have yet count from AutoCount. The sales emails count Shopee and Lazada from AutoCount for now", said)

    def test_the_emails_count_shopify_from_autocount(self):
        """Its own sentence: when the emails count Shopee and Lazada from SiteGiant, only the sentence on those two goes."""
        page, ask = js(self.HTML + "return [show([]), T.askView(T.read(HEAD), 2027, () => null).sales_from];")
        for said in (page, ask):
            self.assertIn(" The sales emails count Shopify as AutoCount has it, without the check against Shopify, so its share of a target can differ too.", said)

    def test_the_page_says_up_to_which_day_shopify_is_checked(self):
        said = "Shopify is checked against Shopify's own sales up to 9 Mar %d: 2 orders are put right here."
        page, ask, without = js("""const make = (more) => T.make(Object.assign({ me: () => "A", may: () => false, now: () => "2027-03-10T15:00:00+08:00", esc: (t) => String(t).replace(/&/g, "&amp;"), timeOf: String, how: () => "",
            phone: () => false, sales: () => null, profiles: () => Promise.resolve({}), draw: () => {} }, more)), line = (y) => x.replace("%d", y) + " & more";
          const tab = make({ checked: line }); tab.desk.put(HEAD);
          return [tab.html(), T.askView(T.read(HEAD), 2027, () => null, line), T.askView(T.read(HEAD), 2027, () => null)];""", said)
        self.assertIn('<p class="facts" data-basis>' + said % 2027 + " &amp; more</p>", page)
        self.assertEqual(ask["shopify_check"], said % 2027 + " & more")
        self.assertNotIn("shopify_check", without)

    def test_a_row_that_does_not_know_the_one_before_it_is_told_in_words_that_always_hold(self):
        cases = {"the same moment": """[row("100.00", "none", "A", "1"), row("300.00", "none", "B", "2")]""", "typed by hand": """[row("100.00", "none", "A", "1"), row("300.00", "none", "", "")]""",
                 "a spoiled row between": """[row("100.00", "none", "A", "1"), row("2oo", "100.00", "A", "2"), row("300.00", "200.00", "B", "3")]""", "no row before it": """[row("300.00", "100.00", "B", "3")]"""}
        for what, rows in cases.items():
            page = js(self.HTML + "return show(" + rows + ");")
            self.assertIn("Shopee, Mar 2027: the last figure did not take the one before it into account.", page, what)
            self.assertIn("Before: %s. Last: 300" % ("none" if what == "no row before it" else "100, saved by Someone"), page, what)
            self.assertIn("The last one counts for now", page, what)
            self.assertNotIn("two people saved", page.lower(), what)


class Years(unittest.TestCase):
    def test_newest_year_first_and_the_year_with_targets_opens(self):
        code = """const at = (now, rows) => { const p = new Person(new Sheet(HEAD), "A", { now: () => now }); p.d.put(HEAD.concat(rows)); return [p.d.years(), p.d.state.year]; };
          const row = (y) => [String(y), "3", "Shopee", "5.00", "none", "u", "", "1"];
          return [at("2026-12-27T10:00:00+08:00", []), at("2026-12-27T10:00:00+08:00", [row(2026)]), at("2027-02-01T10:00:00+08:00", [row(2026)]), at("2027-02-01T10:00:00+08:00", [row(2026), row(2027), row(2029)])];"""
        self.assertEqual(js(code), [[[2027, 2026], 2027], [[2027, 2026], 2026], [[2028, 2027, 2026], 2026], [[2029, 2028, 2027, 2026], 2027]])


# The page's own code on a made-up page, driven the way a person does: real events, and the view drawn again on every step.
PAGE = """<!doctype html><meta name="viewport" content="width=device-width"><style>:root { --surface: #fff; --bg: #eee; --sunk: #ddd; --ink: #000; --muted: #666; --line: #ccc; --line-strong: #888; --accent: #00f; --accent-soft: #eef;
  --warn: #850; --warn-soft: #fec; --crit: #b00; --crit-soft: #fdd; --action: #333; --on-action: #fff; --radius: 10px; --radius-control: 0; } * { box-sizing: border-box; } body { margin: 0; padding: 0 16px; font: 15px/1.55 Arial, sans-serif; } button { padding: 6px 12px; }
%(css)s</style><div style="height: 300px"></div><div id="view"></div><div style="height: 900px"></div><script>%(js)s</script><script>
const T = window.XBHubTargets;
// The sales that the page gives, as monthSales does. March still runs.
const ONE = ["MG store", "Shopify", "JBM store", "Shopee", "Lazada", "Wholesale and other"];
const SOLD = { "2027-01": [2000000, 1000000, 75000, 1200000, 300000, 400000], "2027-02": [0, 0, 0, 0, 0, 0], "2027-03": [900000, 200000, 20000, 1400000, 500000, -80000] };
const sales = (ym) => { const v = SOLD[ym], part = ym === "2027-03"; return v ? { total: v.reduce((a, b) => a + b, 0), day: part ? 9 : 28, days: part ? 31 : 28, part, of: (c) => c.split(" + ").reduce((a, n) => a + v[ONE.indexOf(n)], 0) } : null; };
""" + WORLD.replace("%", "%%") + r"""
(async () => {
  const out = window.__xbt_result = {}, view = document.getElementById("view"), tick = () => new Promise((r) => setTimeout(r, 5)), errors = [];
  // On a slow machine the frame can get its size late, and a frame without one is a phone's.
  while (innerWidth + "px" !== frameElement.style.width) await tick();
  const phone = innerWidth <= 640;
  addEventListener("error", (e) => errors.push(e.message)); addEventListener("unhandledrejection", (e) => errors.push(String(e.reason && e.reason.stack || JSON.stringify(e.reason))));
  const sheet = new Sheet(%(rows)s), waiting = []; let may = true, drawn = null, shown = [];
  // As the Hub's own keeper of the place (hub_place.js): what had the focus has it again, found by its data- attributes.
  const draw = () => { const q = [...document.activeElement.attributes].filter((a) => a.name.startsWith("data-")).map((a) => "[" + a.name + '="' + a.value + '"]').join(""); view.innerHTML = tab.html(); const n = q && view.querySelector(q); if (n) n.focus({ preventScroll: true }); drawn(); };
  const tab = T.make({ sheet, me: () => "u-one", may: () => may, now: () => "2027-03-10T15:00:00+08:00", newId: () => "save-page", later: () => {}, saved: () => {}, esc: (t) => String(t).replace(/[&<>"]/g, (c) => "&#" + c.charCodeAt(0) + ";"),
    timeOf: (t) => "at " + t.slice(0, 10), how: (n) => '<details class="how"><summary>How</summary>' + n.length + "</details>", phone: () => phone, sales,
    profiles: async (ids) => Object.fromEntries(ids.map((i) => [i, { name: { "u-one": "Ann <b>Example</b>", "u-two": "Ben Example" }[i] || "" }])), draw, after: (f) => { waiting.push(f); }, show: (e) => { shown.push(e.tagName); e.scrollIntoView({ block: "center" }); } });
  drawn = tab.mount(view);
  const $ = (q) => { const e = view.querySelector(q); if (!e) throw new Error("not there: " + q); return e; }, box = (k) => $('[data-tbox="' + k + '"]'), act = (a, i) => { const e = view.querySelectorAll('[data-tg="' + a + '"]')[i || 0]; if (!e) throw new Error("no button " + a); e.click(); };
  const type = (e, text) => { e.focus({ preventScroll: true }); e.value = text; e.setSelectionRange(text.length, text.length); e.dispatchEvent(new Event("input", { bubbles: true })); };
  const leave = (e) => { e.dispatchEvent(new Event("change", { bubbles: true })); while (waiting.length) waiting.shift()(); };
  const text = () => view.innerText.replace(/\s+/g, " "), wide = () => document.documentElement.scrollWidth - innerWidth;
  const high = (q) => Math.min(...[...view.querySelectorAll(q)].map((e) => e.getBoundingClientRect().height)), open = (m) => { const b = $('[data-tm="' + m + '"]'); if (b.getAttribute("aria-expanded") !== "true") b.click(); };
  try {
%(steps)s
  } catch (e) { out.error = String(e.stack || e); }
  out.errors = errors; window.__xbt_done = true;
})();
</script>"""


# From looking to a save that lands, with a colleague who saves in between.
TYPING = r"""    may = false; tab.desk.put(await sheet.read()); draw(); $('[data-xbc-view="hub-targets|table"]').click(); await tick();
    out.reader = { boxes: view.querySelectorAll("input").length, buttons: [...view.querySelectorAll("[data-tg]")].map((b) => b.getAttribute("data-tg")).filter((a) => a !== "open"), text: text(), line: view.querySelector("p.say").textContent, wide: wide(), markup: view.querySelectorAll("b b").length };
    if (phone) { open("2027-01"); out.reader.card = $(".tg-card.on").innerText.replace(/\s+/g, " "); open("2027-02"); }
    may = true; draw(); act("edit"); await tick();
    if (phone) open("2027-03");
    const S = "2027-03|Shopee", before = box(S).getBoundingClientRect().top, node = box(S);
    out.edit = { boxes: view.querySelectorAll("[data-tbox]").length, focus: document.activeElement.getAttribute("data-tbox"), high: high(".tg-box"), buttons: high(".tg-page button:not(.linkbtn)"), font: getComputedStyle(node).fontSize, wide: wide() };
    type(node, "45,00"); out.typing = { same: box(S) === node, moved: box(S).getBoundingClientRect().top - before, under: node.nextElementSibling.textContent, cell: node.closest("[data-tcell]").getAttribute("data-tst"), count: $("[data-tcount]").textContent, total: $('[data-ttotal="2027-03"]').textContent };
    type(node, "45,000"); out.typed = { cell: node.closest("[data-tcell]").getAttribute("data-tst"), under: node.nextElementSibling.textContent, count: $("[data-tcount]").textContent, total: $('[data-ttotal="2027-03"]').textContent };
    // A file comes in while the person is in the middle of a figure: the next key goes where the caret was.
    node.setSelectionRange(2, 2); node.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true })); draw();
    out.caret = [box(S) !== node, document.activeElement === box(S), box(S).selectionStart, box(S).value];
    const bar = $(".tg-save").getBoundingClientRect(); out.bar = { bottom: innerHeight - bar.bottom, right: innerWidth - Math.max(...[...view.querySelectorAll(".tg-save button")].map((b) => b.getBoundingClientRect().right)) };
    type(box(S), "45k"); leave(box(S)); out.bad = [box(S).getAttribute("aria-invalid"), box(S).nextElementSibling.textContent];
    if (phone) open("2027-04");
    act("check"); out.refused = { focus: document.activeElement.getAttribute("data-tbox"), shown: shown.pop(), text: text(), adds: sheet.adds };
    type(box(S), "45000"); leave(box(S));
    if (!phone) { const e = $('[data-tevery="Shopify"]'); type(e, "7"); leave(e); const p = new Event("paste", { bubbles: true, cancelable: true }); p.clipboardData = { getData: () => "1,000.00\t2\r\n3\t4\r\n" }; box("2027-11|Lazada").dispatchEvent(p); out.pasted = [p.defaultPrevented, box("2027-12|Shopee + Lazada").value, box("2027-01|Shopify").value]; const q = new Event("paste", { bubbles: true, cancelable: true }); q.clipboardData = { getData: () => "5\r\n" }; box(S).dispatchEvent(q); out.one = q.defaultPrevented; }
    act("cancel"); out.dropping = text(); act("stay");
    sheet.rows.push(["2027", "3", "Shopee", "41000.00", "42000.50", "u-two", "2027-03-10T14:00:00+08:00", "save-other"]);
    act("check"); out.check = { focus: document.activeElement.tagName, text: text(), wide: wide() }; act("save"); out.saving = [...view.querySelectorAll("[data-tg]")].map((b) => b.disabled); await tick(); await tick();
    out.conflict = { text: text(), wide: wide(), adds: sheet.adds }; act("mine"); act("save"); await tick(); await tick();
    out.saved = { text: text(), focus: document.activeElement.className, last: sheet.rows[sheet.rows.length - 1].slice(0, 6), n: sheet.rows.length, wide: wide() };
    const undo = $('[data-tg="undo"]'); out.undo = undo.textContent; undo.click(); await tick(); await tick(); out.back = text();"""

# What a reader does with the chart, and what the page's "Export to Excel" reads: only rows and titles that have a box.
CHART = r"""    may = false; tab.desk.put(await sheet.read()); draw(); await tick();
    const row = (k) => $('[data-xbc-key="hub-targets|' + k + '"]'), words = (e) => e.innerText.replace(/\s+/g, " ").trim(), at = () => document.activeElement.getAttribute("data-xbc-key"), cols = () => [...view.querySelectorAll('[data-xbc="hub-targets-months"] [data-xbc-key]')].map((e) => e.getAttribute("aria-label"));
    const file = () => { const t = view.querySelector("#targets"), shown = (e) => e.getClientRects().length > 0; if (!t) return null; const ths = [...t.tHead.rows[0].cells].filter(shown);
      const sheet = XBHubTables.sheet({ name: "Targets", title: t.getAttribute("data-ttitle"), sub: [], columns: ths.map((h) => ({ label: h.textContent, num: h.classList.contains("n") })), rows: [...t.tBodies[0].rows].filter(shown).map((r) => [...r.cells].map((c) => c.textContent.replace(/\s+/g, " ").trim())) });
      return [sheet.rows.length, sheet.columns.length, sheet.rows[0].map((c) => c && c.v), btoa(String.fromCharCode(...XBHubXlsx.build({ sheets: [sheet] })))]; };
    const pick = (q, v) => { const e = $(q); e.value = v; e.dispatchEvent(new Event("change", { bubbles: true })); };
    out.first = { chart: words($(".xbc-rows")), sum: words($(".tg-sum")), month: $("[data-tmonth]").value, months: [...$("[data-tmonth]").options].map((o) => o.textContent), cards: view.querySelectorAll(".tg-card").length, wide: wide(), text: text().includes("Net sales so far Of target") };
    out.file = [file()];
    row("MG store + Shopify").focus(); row("MG store + Shopify").click(); await tick();
    const seen = (e) => { const r = e.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight + 1; };
    out.open = { at: at(), expanded: row("MG store + Shopify").getAttribute("aria-expanded"), title: words($(".tg-detail h4")), cols: cols(), key: words($(".tg-detail .xbc-legend")), seen: seen($(".tg-detail")), wide: wide() };
    $('[data-tg="shut"]').focus(); document.activeElement.click(); await tick(); out.shut = [at(), view.querySelectorAll(".tg-detail").length];
    pick("[data-tmonth]", "2027-01"); out.jan = { all: words(row("all")), sum: words($(".tg-sum")), mg: words(row("MG store + Shopify")) };
    pick("[data-tmonth]", "2027-07"); out.jul = { all: words(row("all")), sum: words($(".tg-sum")), jbm: words(row("JBM store")), wide: wide() };
    pick("[data-tyear]", "2026"); out.old = { month: $("[data-tmonth]").value, sum: words($(".tg-sum")), mg: words(row("MG store")) }; row("MG store").click(); await tick(); out.old.detail = words($(".tg-detail")); pick("[data-tyear]", "2027"); out.back = $("[data-tmonth]").value;
    $('[data-xbc-view="hub-targets|table"]').focus(); document.activeElement.click(); await tick(); out.table = { at: document.activeElement.getAttribute("data-xbc-view"), marks: view.querySelectorAll("[data-xbc-key]").length, months: view.querySelectorAll("[data-tmonth]").length, text: text() }; out.file.push(file());
    if (phone) open("2027-01"); out.table.jan = text();
    $('[data-xbc-view="hub-targets|chart"]').click(); await tick();
    may = true; draw(); act("edit"); await tick(); out.edit = { boxes: view.querySelectorAll("[data-tbox], [data-tm]").length > 0, marks: view.querySelectorAll("[data-xbc-key], [data-xbc-view]").length, away: view.querySelectorAll(".xbc-away").length };
    act("cancel"); await tick(); out.again = view.querySelectorAll("[data-xbc-key]").length;
    // The heading that stays in view (hub_place.js), with a channel open that the Hub holds from February on. No frame clock in this Chrome: a timer.
    window.requestAnimationFrame = (f) => setTimeout(f, 5); delete SOLD["2027-01"]; row("MG store + Shopify").click();
    view.insertAdjacentHTML("beforebegin", '<div id="top"><div class="xbt-band"><nav class="xbt-tabs"><button class="xbt-tab">Page</button></nav></div></div><div id="tabs"></div><div id="ctrls"><div class="fb">Filters</div></div>');
    const id = (i) => document.getElementById(i), place = XBHubPlace.make({ view, band: id("top"), tabs: id("tabs"), bar: id("ctrls"), root: document.documentElement, pages: () => [], now: () => ({}), onPick: () => {} });
    place.hold(draw); scrollTo(0, scrollY + $(".xbc-rows").getBoundingClientRect().top + 60); dispatchEvent(new Event("scroll")); for (let i = 0; i < 6; i++) await tick();
    out.heading = { heads: [...document.querySelectorAll(".hub-head")].map(words).filter((t) => t.startsWith("Sales against target")), sum: words($(".tg-sum")), held: words($(".tg-detail p")) };"""


def on_the_page(steps):
    read = lambda *p: (ROOT / "dashboards").joinpath(*p).read_text(encoding="utf-8")
    page = PAGE % {"steps": steps, "rows": json.dumps(FIXTURE["rows"]), "css": "".join(read(*p) for p in (("shared", "xb_look.css"), ("shared", "xb_charts.css"), ("hub", "hub_look.css"), ("hub", "hub_place.css"), ("hub", "hub_targets.css"))),
                   "js": "\n".join(read(*p) for p in (("shared", "xb_sheet.js"), ("shared", "xb_charts.js"), ("hub", "hub_tables.js"), ("hub", "hub_xlsx.js"), ("hub", "hub_place.js"), ("hub", "hub_targets.js")))}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        # One at a time: two frames in one window take the focus from each other.
        r = {name: run_chrome(page, tmp, [(name, width, 700)], name)[0]["result"] for name, width in (("computer", 1280), ("phone", 375))}
    for where, got in r.items():
        if got.get("error") or got.get("errors"):
            raise AssertionError(where + ": " + str(got.get("error") or got["errors"]))
    return r


class ChartAndTable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = on_the_page(CHART)

    def test_the_chart_shows_first_for_the_month_that_runs(self):
        for where, r in self.r.items():
            f = r["first"]
            self.assertEqual((f["month"], f["wide"], f["cards"], f["text"]), ("2027-03", 0, 0, False), where)
            self.assertEqual(f["months"][:4] + f["months"][-1:], ["Jan", "Feb", "Mar, so far", "Apr, not started", "Dec, not started"], where)
            self.assertEqual(f["sum"], "All channels: S$29,400 of S$102,500.50, 28.7% of target after 9 of 31 days (even pace 29.0%).", where)
            self.assertIn("Wholesale and other Behind pace", f["chart"], where)

    def test_chart_and_table_have_the_same_figures(self):
        for where, r in self.r.items():
            self.assertEqual(r["jan"]["sum"], "All channels: S$49,750 of S$99,500, 50.0% of target. 0 of 5 met their target.", where)
            self.assertIn("S$49,750 of S$99,500", r["jan"]["all"], where)
        self.assertIn("99,500 49,750 50.0%", self.r["computer"]["table"]["jan"])
        self.assertIn("Net sales so far 49,750 Of target 50.0%", self.r["phone"]["table"]["jan"])

    def test_the_excel_file_is_the_same_in_both(self):
        chart, table = self.r["computer"]["file"]
        self.assertEqual(chart[:3], [12, 12, ["Jan 2027 over", "-", "-", 30500, 1000, 40000, 20000, "-", 8000, 99500, 49750, 0.5]])
        self.assertEqual(chart, table, "to the last byte")
        self.assertEqual(self.r["phone"]["file"], [None, None], "a phone has cards and no table, as before")

    def test_a_press_opens_the_channel_month_by_month_and_close_goes_back_to_it(self):
        for where, r in self.r.items():
            o = r["open"]
            self.assertEqual((o["at"], o["expanded"], o["title"], o["seen"], o["wide"]), ("hub-targets|MG store + Shopify", "true", "MG store + Shopify, month by month", True, 0), where)
            self.assertEqual(o["cols"], ["Jan. S$30,000. MG store + Shopify, Jan 2027. 98.4% of the target S$30,500. S$500 short. MG store S$20,000. Shopify S$10,000", "Feb. S$0. MG store + Shopify, Feb 2027. 0.0% of the target S$31,000. S$31,000 short. MG store S$0. Shopify S$0",
                                         "Mar. S$11,000. MG store + Shopify, 1 to 9 Mar 2027, still running. 34.9% of the target S$31,500. S$20,500 to go. MG store S$9,000. Shopify S$2,000"], where)
            self.assertEqual(o["key"], "MG store Shopify Month still running", where)
            self.assertEqual(r["shut"], ["hub-targets|MG store + Shopify", 0], where)

    def test_a_month_that_has_not_started_and_a_year_the_hub_does_not_hold(self):
        for where, r in self.r.items():
            self.assertEqual((r["jul"]["sum"], r["jul"]["wide"]), ("Jul 2027 has not started.", 0), where)
            self.assertRegex(r["jul"]["jbm"], r"^JBM store.*Not started.*Target S\$1,000$")
            self.assertNotIn("%", r["jul"]["all"])
            self.assertEqual((r["old"]["month"], r["old"]["sum"]), ("2026-01", "The Hub does not hold Jan 2026 from its first day, so there are no sales to compare."), where)
            self.assertIn("The Hub holds no sales of 2026.", r["old"]["detail"], where)
            self.assertEqual(r["back"], "2027-03", where)

    def test_the_heading_that_stays_in_view_has_the_charts_own_line(self):
        for where, r in self.r.items():
            h = r["heading"]
            self.assertEqual(h["held"], "The Hub holds sales from Feb 2027 on.", where)
            self.assertEqual(len(h["heads"]), 1, where)
            self.assertNotIn("The Hub holds", h["heads"][0], where)
        self.assertIn(self.r["computer"]["heading"]["sum"], self.r["computer"]["heading"]["heads"][0])

    def test_the_switch_and_the_boxes(self):
        for where, r in self.r.items():
            self.assertEqual((r["table"]["at"], r["table"]["marks"], r["table"]["months"]), ("hub-targets|table", 0, 0), where)
            self.assertEqual(r["edit"], {"boxes": True, "marks": 0, "away": 0}, where + ": who types has the boxes, whatever was picked")
            self.assertEqual(r["again"], 6, where)


class OnThePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = on_the_page(TYPING)

    def each(self):
        return self.r.items()

    def test_who_only_looks_sees_the_figures_and_no_way_to_change_them(self):
        for where, r in self.each():
            v = r["reader"]
            self.assertEqual(v["boxes"], 0)
            self.assertEqual([b for b in v["buttons"] if b != "all"], [])
            self.assertIn("without GST", v["text"])
            self.assertIn("without GST", v["line"], "the line that stays under the menu with the title (hub_place.js)")
            self.assertIn("Row %d of the Sheet cannot be read" % FIXTURE["bad_rows"][0], v["text"])
            self.assertIn("Ann <b>Example</b>", v["text"], "a name is text")
            self.assertEqual(v["markup"], 0)
        self.assertIn("Jan 2027 over - - 30,500 1,000 40,000 20,000 - 8,000 99,500 49,750 50.0%", self.r["computer"]["reader"]["text"])
        self.assertIn("Feb 2027 over - - 31,000 1,000 40,000 20,000 - 8,000 100,000 0 0.0%", self.r["computer"]["reader"]["text"])
        self.assertIn("Jul 2027 - - 33,500 1,000 40,000 20,000 - - - - -", self.r["computer"]["reader"]["text"], "one channel without a target: no Total")
        self.assertIn("Apr 2027 - - 32,000 1,000 40,000 20,000 - 8,000 101,000 - -", self.r["computer"]["reader"]["text"], "a target but no sales yet: no share, not 0.0%")
        self.assertIn("Wholesale and other 8,000 Net sales so far 49,750 Of target 50.0%", self.r["phone"]["reader"]["card"])

    def test_the_boxes_are_big_enough_and_the_page_does_not_slide_sideways(self):
        for where, r in self.each():
            self.assertEqual([r[k]["wide"] for k in ("reader", "edit", "check", "conflict", "saved")], [0] * 5)
            self.assertGreaterEqual(r["bar"]["right"], 72, "clear of the Ask Claude button")
            self.assertAlmostEqual(r["bar"]["bottom"], 0, delta=1, msg="the save button is on the screen")
        self.assertEqual((self.r["computer"]["edit"]["boxes"], self.r["computer"]["edit"]["focus"]), (96, "2027-01|MG store"))
        p = self.r["phone"]["edit"]
        self.assertEqual((p["boxes"], p["font"]), (8, "16px"))
        self.assertGreaterEqual(p["high"], 44)
        self.assertGreaterEqual(p["buttons"], 44)

    def test_typing_marks_the_box_and_moves_nothing(self):
        for where, r in self.each():
            t = r["typing"]
            self.assertEqual((t["same"], t["moved"], t["cell"], t["under"]), (True, 0, "", ""), "a figure that is half typed is not called wrong")
            self.assertTrue(t["total"].endswith("-"), "no Total from a box that holds no figure")
            self.assertEqual((r["typed"]["cell"], r["typed"]["under"], r["typed"]["count"]), ("ch", "was 42,000.50", "1 change not saved"))
            self.assertTrue(r["typed"]["total"].endswith("105,500"))
            self.assertEqual(r["caret"], [True, True, 2, "45,000"])
            self.assertEqual(r["bad"], ["true", "not a figure"])
            self.assertEqual((r["refused"]["focus"], r["refused"]["shown"], r["refused"]["adds"]), ("2027-03|Shopee", "INPUT", 0))
            self.assertIn("Shopee, Mar 2027: 45k", r["refused"]["text"])

    def test_a_block_and_the_first_row_fill_the_boxes(self):
        r = self.r["computer"]
        self.assertEqual(r["pasted"], [True, "4", "7"])
        self.assertFalse(r["one"], "one cell is an ordinary paste")

    def test_from_the_boxes_to_the_sheet(self):
        for where, r in self.each():
            self.assertIn("What you typed is not saved. Drop it?", r["dropping"])
            self.assertEqual(r["check"]["focus"], "H3")
            self.assertRegex(r["check"]["text"], r"Mar 2027 Shopee 42,000\.50 45,000")
            self.assertEqual(set(r["saving"]), {True}, "no second press")
            self.assertEqual(r["conflict"]["adds"], 0)
            self.assertIn("Shopee, Mar 2027 was changed by Ben Example, at 2027-03-10From 42,000.50 to 41,000. You typed 45,000.", r["conflict"]["text"])
            self.assertIn("Keep theirs: 41,000 Use mine: 45,000", r["conflict"]["text"])
            self.assertIn("Saved.", r["saved"]["text"])
            self.assertIn("banner", r["saved"]["focus"])
            self.assertIn("Save 1 change?", r["back"])
        self.assertEqual(self.r["phone"]["saved"]["last"], ["2027", "3", "Shopee", "45000.00", "41000.00", "u-one"])
        self.assertEqual(self.r["phone"]["undo"], "Put 41,000 back")
        self.assertIn("a month that is over", self.r["computer"]["check"]["text"])


class PrivateValues(unittest.TestCase):
    def test_no_sheet_no_person_and_no_colour_in_the_public_files(self):
        for f in (HUB / "hub_targets.js", HUB / "hub_targets.css", SHARED / "xb_sheet.js"):
            text = f.read_text(encoding="utf-8")
            self.assertEqual(re.findall(r"[A-Za-z0-9_-]{30,}", text), [], f.name)
            self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b(?! row)", re.sub(r"#292", "", text)), [], f.name)


if __name__ == "__main__":
    unittest.main()
