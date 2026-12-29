"""Offline tests for how the Hub reads its files (dashboards/hub/hub_load.js, #292 rows 140 and 144, INT-AUT292-039).

Made-up folders and files; the clock is stepped by hand. No network.
"""

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRE = r"""
const L = require(process.argv[1]), tick = () => new Promise((r) => setImmediate(r));
const gate = () => { const g = {}; g.p = new Promise((a, b) => { g.ok = a; g.no = b; }); return g; };
const out = {}; (async () => {
"""


def node(body):
    p = subprocess.run(["node", "-e", PRE + body + "\nprocess.stdout.write(JSON.stringify(out)); })().catch((e) => { console.error(e); process.exit(1); });", str(ROOT / "dashboards" / "hub" / "hub_load.js")],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class OneListPerFolder(unittest.TestCase):
    BODY = r"""
    const asked = [], kids = { F1: ['a', 'b', 'c'], F2: ['a'] };
    const search = async (id, titles) => { asked.push([id, titles.join()]); return kids[id].filter((t) => titles.includes(t)).map((t) => ({ title: t, id: id + t })); };
    const l = L.folderLister({ search, folders: { fin: ['a', 'b', 'c'] }, full: FULL });
    out.got = (await Promise.all([l.files('fin', 'F1', ['a']), l.files('fin', 'F1', ['b', 'c']), l.files('fin', 'F2', ['a'])])).map((x) => x.map((f) => f.id));
    out.more = (await l.files('fin', 'F1', ['c'])).map((f) => f.id); out.other = (await l.files('fin', 'F1', ['zz'])).length; out.asked = asked;
    """

    def test_a_folder_is_listed_once_for_all_its_files(self):
        got = node(self.BODY.replace("FULL", "20"))
        self.assertEqual(got["got"], [["F1a"], ["F1b", "F1c"], ["F2a"]])
        self.assertEqual(got["more"], ["F1c"])
        self.assertEqual(got["asked"], [["F1", "a,b,c"], ["F2", "a,b,c"], ["F1", "zz"]], "one list a folder; only a title the folder's list does not know is asked for on its own")

    def test_a_list_that_may_be_cut_short_is_not_trusted(self):
        got = node(self.BODY.replace("FULL", "3"))
        self.assertEqual(got["got"], [["F1a"], ["F1b", "F1c"], ["F2a"]])
        self.assertIn(["F1", "b,c"], got["asked"])

    def test_a_search_that_fails_fails_every_file_of_the_folder(self):
        got = node(r"""
        const l = L.folderLister({ search: async () => { throw Object.assign(new Error('x'), { code: 'tool_error' }); }, folders: { fin: ['a', 'b'] }, full: 20 });
        out.r = (await Promise.allSettled([l.files('fin', 'F', ['a']), l.files('fin', 'F', ['b'])])).map((r) => r.reason && r.reason.code);""")
        self.assertEqual(got["r"], ["tool_error", "tool_error"])


class LaterFiles(unittest.TestCase):
    def test_they_start_at_once_and_each_is_ready_on_its_own(self):
        got = node(r"""
        const g = { a: gate(), b: gate(), c: gate() }, started = [], changed = [];
        const w = L.later(['a', 'b', 'c'].map((k) => ({ key: k, load: () => { started.push(k); return g[k].p; } })), { limit: 2, onChange: (k) => changed.push(k) });
        await tick(); out.first = started.slice(); out.miss = w.missing(['a', 'b']); out.state = w.state('a').status;
        g.b.ok({ figure: 5 }); await tick(); out.then = started.slice(); out.b = w.state('b'); out.missB = w.missing(['b']); out.missAB = w.missing(['a', 'b']);
        g.a.ok(0); g.c.ok(null); await w.done; out.changed = changed; out.all = w.missing(['a', 'b', 'c']); out.zero = w.state('a').value;""")
        self.assertEqual((got["first"], got["then"]), (["a", "b"], ["a", "b", "c"]))
        self.assertEqual((got["state"], got["miss"], got["missB"], got["missAB"]), ("loading", "a", None, "a"))
        self.assertEqual(got["b"], {"status": "ready", "value": {"figure": 5}, "error": None})
        self.assertEqual((got["changed"], got["all"], got["zero"]), (["b", "a", "c"], None, 0))

    def test_a_file_that_fails_is_failed_and_the_others_go_on(self):
        got = node(r"""
        const w = L.later([{ key: 'a', load: () => { throw Object.assign(new Error('x'), { code: 'mixed' }); } }, { key: 'b', load: async () => 1 }, { key: 'c', load: () => new Promise(() => {}) }], {});
        await tick(); await tick(); out.a = [w.state('a').status, w.state('a').error.code, w.state('a').value]; out.b = w.state('b').status; out.miss = w.missing(['c', 'b', 'a']);""")
        self.assertEqual(got["a"], ["failed", "mixed", None])
        self.assertEqual(got["b"], "ready")
        self.assertEqual(got["miss"], "a", "a failed file is named before one still loading")

    def test_a_file_that_never_answers_fails_in_the_end(self):
        got = node(r"""
        const timers = []; const w = L.later([{ key: 'a', load: () => new Promise(() => {}) }], { timeoutMs: 1000, setTimer: (f, ms) => { timers.push([f, ms]); return 0; }, clearTimer: () => {} });
        await tick(); out.ms = timers[0][1]; timers[0][0](); await w.done; out.a = [w.state('a').status, w.state('a').error.code];""")
        self.assertEqual((got["ms"], got["a"]), (1000, ["failed", "timeout"]))

    def test_after_stop_nothing_comes_back(self):
        got = node(r"""
        const g = gate(), changed = [], started = []; const w = L.later([{ key: 'a', load: () => g.p }, { key: 'b', load: async () => { started.push('b'); return 1; } }], { limit: 1, onChange: (k) => changed.push(k) });
        await tick(); w.stop(); g.ok('old'); await tick(); await tick(); out.a = w.state('a'); out.changed = changed; out.started = started;""")
        self.assertEqual(got, {"a": {"status": "loading", "value": None, "error": None}, "changed": [], "started": []})

    def test_a_key_the_page_does_not_know_is_a_mistake_and_throws(self):
        self.assertEqual(node("const w = L.later([], {}); try { w.state('zz'); } catch (e) { out.e = e.code; } try { w.missing(['zz']); } catch (e) { out.m = e.code; }"), {"e": "load_key", "m": "load_key"})


class SideFiles(unittest.TestCase):
    """The Hub opens without a side file; only a page that needs it says so (#292 row 140)."""

    BODY = r"""
    const err = (code) => Object.assign(new Error(code), { code });
    const locks = (e) => e.code === 'needs_reauth';
    const file = (load) => L.side(load, { locks, timeoutMs: 1000, setTimer: (f) => { out.timer = f; return 0; }, clearTimer: () => {} });
    """

    def test_a_side_file_that_is_there_is_handed_over(self):
        got = node(self.BODY + "out.r = await file(async () => ({ figure: 5 })); out.none = await file(async () => null);")
        self.assertEqual(got["r"], {"ok": True, "value": {"figure": 5}, "error": None})
        self.assertEqual(got["none"], {"ok": True, "value": None, "error": None})

    def test_a_missing_or_broken_side_file_does_not_hold_up_the_hub(self):
        got = node(self.BODY + r"""
        out.r = []; for (const code of ['file_missing', 'partial', 'mixed', 'budget', 'file_version', 'file_unreadable', 'tool_error', 'timeout']) { const r = await file(async () => { throw err(code); }); out.r.push([code, r.ok, r.value, r.error.code]); }
        const thrown = await file(() => { throw err('at once'); }); out.thrown = [thrown.ok, thrown.error.code]; const empty = await file(() => Promise.reject()); out.empty = [empty.ok, empty.error.code];""")
        self.assertEqual([r[1:] for r in got["r"]], [[False, None, r[0]] for r in got["r"]])
        self.assertEqual((got["thrown"], got["empty"]), ([False, "at once"], [False, "unknown"]))

    def test_a_side_file_that_never_answers_is_given_up(self):
        got = node(self.BODY + "const p = file(() => new Promise(() => {})); await tick(); out.timer(); const r = await p; out.r = [r.ok, r.error.code]; delete out.timer;")
        self.assertEqual(got["r"], [False, "timeout"])

    def test_no_access_to_google_drive_still_locks_the_hub(self):
        got = node(self.BODY + "try { await file(async () => { throw err('needs_reauth'); }); } catch (e) { out.e = e.code; }")
        self.assertEqual(got["e"], "needs_reauth")

    def test_a_reload_keeps_the_last_good_figures_when_the_fault_can_pass(self):
        """A Reload during a short fault emptied the Buying pages (#292 row 140, second review)."""
        got = node(r"""
        const err = (code) => Object.assign(new Error(code), { code });
        out.r = ['unknown', 'tool_error', 'timeout', 'partial', 'mixed', 'file_missing', 'file_unreadable', 'file_version', 'budget'].map((c) => [c, L.keepsLast(err(c), true), L.keepsLast(err(c), false)]);
        out.none = L.keepsLast(null, true);""")
        self.assertEqual([r[0] for r in got["r"] if r[1]], ["unknown", "tool_error", "timeout", "partial", "mixed"], "a file that is gone, damaged or too new does not come back by waiting")
        self.assertFalse(any(r[2] for r in got["r"]), "nothing to keep: the Hub opens without it")
        self.assertTrue(got["none"])

    def test_which_files_the_hub_opens_without(self):
        self.assertEqual(node("out.side = L.SIDE;")["side"], ["state", "purchasing", "netSales", "shopify"], "sales, sales by item and day, and the item list are behind every page")

    def test_only_the_views_that_need_a_file_wait_for_it(self):
        got = node(r"""
        const views = ['home', 'report', 'sales summary', 'sales trend', 'sales top', 'sales items', 'sales net', 'sales orders', 'sales stores', 'sales issues', 'sales history', 'buying speed', 'buying seasons', 'buying stock', 'buying forecast', 'consign', 'sales targets'];
        out.without = {}; ['state', 'purchasing', 'netSales', 'shopify', 'ac1', 'ac1Money', 'consignment', 'orderLines', 'targets'].forEach((k) => { out.without[k] = views.filter((v) => L.needs(v).indexOf(k) >= 0); });""")
        self.assertEqual(got["without"], {
            "state": ["buying speed", "buying seasons", "buying stock", "buying forecast"], "purchasing": [], "netSales": [], "shopify": [],
            "ac1": ["buying seasons", "buying forecast"], "ac1Money": ["sales history"], "consignment": ["consign"], "orderLines": [], "targets": ["sales targets"]},
            "purchase orders, marketplace net sales, the check against Shopify and the orders are named in a line of the pages that show them, and so are the targets on the Marketplace report")


if __name__ == "__main__":
    unittest.main()
