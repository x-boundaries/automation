"""Offline tests for the shared dashboard top section (dashboards/shared/xb_dash_top.js and .css).

Two real paths, fake data only:

- Node runs the module's pure parts (HTML builders, the Ask state table, the preload runner with
  hand-driven loads and a fake clock).
- Headless Chrome loads tests/fixtures/xb_dash_top_harness.html after scripts/dashboard_embed.py has
  inlined the real CSS and JS into it (the same way the private pages are built), inside iframes of
  exactly 1400px to 360px, and measures the layout: controls on the right with the main action
  last, text on the left, stacking and 44px targets at phone width, no sideways scroll, focus order
  equal to visual order, every waiting state of the chat, the multi-select filter, and the splash's
  success, slow-load and failure behaviour. A second run walks the calmer page shell (#246): the slim
  band with its page tabs, no controls row on Home, the phone chip and its sheet, the footer line's
  Reload, focus order and the phone's first screen. A third run walks the chat (#292 row 39): one bubble
  on every page, one wide window over the dimmed page, and one conversation.

No Google Drive, Claude or network access. A missing Node or Chrome fails the tests (set XB_CHROME
to the browser path if it is not in a standard place).
"""

import html as htmllib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "dashboards" / "shared" / "xb_dash_top.js"
CSS = ROOT / "dashboards" / "shared" / "xb_dash_top.css"
HARNESS = ROOT / "tests" / "fixtures" / "xb_dash_top_harness.html"
EMBED = ROOT / "scripts" / "dashboard_embed.py"
TOL = 1.5  # px

# ------------------------------------------------------------------ Node: pure parts

NODE_DRIVER = r"""
const T = require(process.argv[1]);
function deferred() { let res, rej; const p = new Promise((a, b) => { res = a; rej = b; }); return { p, res, rej }; }
const flush = () => new Promise((r) => setImmediate(r));

async function preloadCase(name) {
  // Hand-driven loads and a fake clock: nothing depends on real time.
  const timers = []; let clock = 0;
  const opts = {
    setTimer: (fn, ms) => { timers.push({ fn, at: clock + ms, live: true }); return timers.length - 1; },
    clearTimer: (i) => { timers[i].live = false; },
    now: () => clock,
    onUpdate: (s) => updates.push(s),
  };
  const advance = (ms) => { clock += ms; timers.forEach((t) => { if (t.live && t.at <= clock) { t.live = false; t.fn(); } }); };
  const updates = [];
  const labels = ['Sales and margin figures', 'Sales by item and day', 'Item list', 'Stock history', 'Purchase orders', 'Sales before go-live', 'AR and AP', 'Budget and targets'];
  const d = labels.map(() => deferred());
  const started = [];
  let active = 0, maxActive = 0;
  const files = labels.map((label, i) => ({ key: 'f' + i, label, load: () => {
    started.push(i); active++; maxActive = Math.max(maxActive, active);
    return d[i].p.finally(() => { active--; });
  } }));
  if (name === 'sync-throw') files[2].load = () => { throw Object.assign(new Error('boom'), { code: 'sync' }); };
  if (name === 'unused') files[5].notUsed = (v) => (v && v.refused ? 'Not used: see History' : '');
  let result = null;
  const run = T.runPreload(files, opts).then((r) => { result = r; });
  await flush();
  const out = { startedFirst: started.slice() };
  if (name === 'ok') {
    for (let i = 0; i < 8; i++) { advance(100); d[i].res({ n: i }); await flush(); }
    await run;
    out.ok = result.ok; out.keys = Object.keys(result.results); out.timings = result.timings; out.maxActive = maxActive;
    out.lastUpdate = updates[updates.length - 1];
    out.doneSeries = updates.map((u) => u.done);
  } else if (name === 'slow') {
    d[0].res(1); await flush(); advance(14999); await flush();
    out.beforeSlow = updates[updates.length - 1].slow;
    advance(1); await flush();
    out.atSlow = updates[updates.length - 1].slow;
    d[1].res(1); await flush();
    out.afterFirstSlowDone = updates[updates.length - 1].slow;
    for (let i = 2; i < 8; i++) { d[i].res(1); await flush(); }
    await run;
    out.ok = result.ok; out.finalSlow = updates[updates.length - 1].slow;
    out.liveTimers = timers.filter((t) => t.live).length;
  } else if (name === 'fail') {
    d[1].res(1); await flush();
    d[3].rej(Object.assign(new Error('nope'), { code: 'not_found' })); await flush();
    out.startedAtFail = started.slice();
    d[0].res(1); d[2].res(1); d[4].res(1); await flush(); await flush();
    await run;
    out.ok = result.ok; out.failed = { key: result.failed.key, label: result.failed.label, code: result.failed.error.code };
    out.hasResults = 'results' in result;
    out.startedAfter = started.slice();
    out.lastUpdate = updates[updates.length - 1];
    out.liveTimers = timers.filter((t) => t.live).length;
  } else if (name === 'unused') {
    for (let i = 0; i < 8; i++) { d[i].res(i === 5 ? { refused: true } : { n: i }); await flush(); }
    await run;
    out.ok = result.ok; out.keys = Object.keys(result.results).sort(); out.f5 = result.results.f5;
    out.lastUpdate = updates[updates.length - 1];
  } else if (name === 'sync-throw') {
    d[0].res(1); d[1].res(1); await flush(); await run;
    out.ok = result.ok; out.failed = result.failed.key; out.code = result.failed.error.code;
  } else if (name === 'timeout') {
    // f0 never answers; the others do. At 2 minutes f0 fails with code "timeout".
    for (let i = 1; i < 4; i++) d[i].res(1);
    await flush();
    advance(119999); await flush();
    out.beforeLimit = result === null;
    advance(1); await flush(); await run;
    out.ok = result.ok; out.failed = result.failed.key; out.code = result.failed.error.code;
  } else if (name === 'drained') {
    // f3 fails while f0-f2 still run: the run settles at once, but drained waits for f0-f2.
    let drained = false;
    d[3].rej(Object.assign(new Error('nope'), { code: 'x' })); await flush(); await run;
    result.drained.then(() => { drained = true; });
    await flush();
    out.ok = result.ok; out.drainedAtFailure = drained; out.activeAtFailure = active;
    d[0].res(1); d[1].rej(new Error('late')); await flush();
    out.drainedAfterTwo = drained;
    d[2].res(1); await flush(); await flush();
    out.drainedAfterAll = drained; out.startedTotal = started.length;
  }
  return out;
}

function tryCall(fn) { try { return { value: fn() }; } catch (e) { return { error: e.code || String(e.message) }; } }

(async () => {
  const job = JSON.parse(require('fs').readFileSync(0, 'utf8'));
  const out = [];
  for (const c of job) {
    if (c.fn === 'preload') out.push(await preloadCase(c.name));
    else if (c.fn === 'band') out.push(tryCall(() => T.bandHtml(c.cfg)));
    else if (c.fn === 'controls') out.push(tryCall(() => T.controlsHtml(c.cfg, 'p')));
    else if (c.fn === 'ask') out.push(tryCall(() => T.askHtml(c.cfg, 'p')));
    else if (c.fn === 'state') out.push(T.askControlState(c.s));
    else if (c.fn === 'preloadConfig') out.push(await tryCall(() => T.runPreload(c.files === 'dup'
        ? [{ key: 'a', label: 'A', load: () => 1 }, { key: 'a', label: 'B', load: () => 1 }]
        : c.files === 'empty' ? [] : c.files === 'badNotUsed' ? [{ key: 'a', label: 'A', load: () => 1, notUsed: 'text' }]
        : [{ key: 'a', label: '', load: () => 1 }])));
    else if (c.fn === 'consts') out.push({ q: T.Q_MAX, starters: T.MAX_STARTERS, slow: T.SLOW_AFTER_MS, conc: T.CONCURRENCY, timeout: T.FILE_TIMEOUT_MS,
                                          slowAnswer: T.SLOW_ANSWER_MS, find: T.MULTI_FIND_AT });
    else if (c.fn === 'multiSummary') out.push(T.multiSummary(c.f, c.values));
    else if (c.fn === 'multiNext') out.push(T.multiNext(c.options, c.values, c.value, c.checked));
    else if (c.fn === 'chip') out.push(tryCall(() => T.chipText(c.filters, c.values)));
  }
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { process.stderr.write(String(e.stack || e)); process.exit(1); });
"""


def run_node(job):
    if not shutil.which("node"):
        raise AssertionError("Node is required for these tests and was not found on PATH")
    proc = subprocess.run(["node", "-e", NODE_DRIVER, str(MODULE)], input=json.dumps(job), capture_output=True,
                          text=True, timeout=120, encoding="utf-8")
    if proc.returncode != 0:
        raise AssertionError("node failed: " + proc.stderr[-2000:])
    return json.loads(proc.stdout)


class PureParts(unittest.TestCase):
    def test_constants_match_the_plan(self):
        (c,) = run_node([{"fn": "consts"}])
        self.assertEqual(c, {"q": 8000, "starters": 3, "slow": 15000, "conc": 4, "timeout": 120000,
                             "slowAnswer": 10000, "find": 11})

    def test_the_old_chat_placements_are_gone(self):
        # #292 row 39: the column, the phone bar and the side panel left with their code, not switched off.
        for text, where in ((MODULE.read_text(encoding="utf-8"), "js"), (CSS.read_text(encoding="utf-8"), "css")):
            for old in ("askbar", "ask-inline", "xbt-dock", "DOCK_LAYOUT", "setPlacement", "setBarText", "radius-bubble"):
                self.assertNotIn(old, text, f"{old} in the {where}")

    def test_multi_select_rules(self):
        brands = [{"value": "b1", "label": "Brand one"}, {"value": "b2", "label": "Brand two"}, {"value": "b3", "label": "Brand three"}]
        f = {"plural": "brands", "options": brands}
        out = run_node([
            {"fn": "multiSummary", "f": f, "values": []},
            {"fn": "multiSummary", "f": f, "values": ["b2"]},
            {"fn": "multiSummary", "f": f, "values": ["b1", "b2", "b3"]},
            {"fn": "multiSummary", "f": dict(f, allLabel="Every brand"), "values": []},
            # Picking an item from All, picking a second (kept in option order), clearing back to All.
            {"fn": "multiNext", "options": brands, "values": [], "value": "b2", "checked": True},
            {"fn": "multiNext", "options": brands, "values": ["b2"], "value": "b1", "checked": True},
            {"fn": "multiNext", "options": brands, "values": ["b2"], "value": "b2", "checked": False},
            # The All box: ticking it clears the items; unticking it alone leaves All.
            {"fn": "multiNext", "options": brands, "values": ["b1", "b3"], "value": None, "checked": True},
            {"fn": "multiNext", "options": brands, "values": [], "value": None, "checked": False},
        ])
        self.assertEqual(out[:4], ["All brands", "Brand two", "3 brands", "Every brand"])
        self.assertEqual(out[4:], [["b2"], ["b1", "b2"], [], [], []])

    def test_multi_select_html_puts_all_first_and_ticked(self):
        brands = [{"value": "b1", "label": "Brand <one>"}, {"value": "b2", "label": "Brand two"}]
        many = [{"value": "c%d" % i, "label": "Cat %d" % i} for i in range(11)]
        ok, picked, find, noplural, notarray, unknown, dup = run_node([{"fn": "controls", "cfg": {"filters": [f]}} for f in (
            {"id": "brand", "label": "Brand", "kind": "multi", "plural": "brands", "options": brands},
            {"id": "brand", "label": "Brand", "kind": "multi", "plural": "brands", "options": brands, "value": ["b2"]},
            {"id": "cat", "label": "Category", "kind": "multi", "plural": "categories", "options": many},
            {"id": "brand", "label": "Brand", "kind": "multi", "options": brands},
            {"id": "brand", "label": "Brand", "kind": "multi", "plural": "brands", "options": brands, "value": "b1"},
            {"id": "brand", "label": "Brand", "kind": "multi", "plural": "brands", "options": brands, "value": ["zz"]},
            {"id": "brand", "label": "Brand", "kind": "multi", "plural": "brands", "options": brands + brands[:1]},
        )])
        html = ok["value"]
        self.assertLess(html.index("data-all"), html.index('value="b1"'), "All is the first tick box")
        self.assertIn('<input type="checkbox" data-all checked><span>All brands</span>', html)
        self.assertIn('<input type="checkbox" value="b1"><span>Brand &lt;one&gt;</span>', html)
        self.assertIn('<span class="xbt-multi-val" id="p-f-brand-v">All brands</span>', html)
        self.assertIn('aria-expanded="false" aria-controls="p-f-brand-pop" aria-labelledby="p-f-brand-l p-f-brand-v"', html)
        self.assertNotIn("xbt-multi-find", html, "no Find box for a short list")
        self.assertIn('<input type="checkbox" data-all><span>', picked["value"])
        self.assertIn('value="b2" checked', picked["value"])
        self.assertIn('id="p-f-brand-v">Brand two</span>', picked["value"])
        self.assertIn('class="xbt-multi-find"', find["value"], "a Find box from 11 options")
        for r in (noplural, notarray, unknown, dup):
            self.assertEqual(r.get("error"), "XBT_CONFIG")

    def test_band_escapes_and_hides_an_empty_meta(self):
        a, b, c = run_node([
            {"fn": "band", "cfg": {"eyebrow": "X-Boundaries · <Area>", "title": "Hub & <b>co</b>", "meta": "Data as of 1 Jan 2030"}},
            {"fn": "band", "cfg": {"title": "No meta"}},
            {"fn": "band", "cfg": {}},
        ])
        self.assertIn("Hub &amp; &lt;b&gt;co&lt;/b&gt;", a["value"])
        self.assertIn("X-Boundaries · &lt;Area&gt;", a["value"])
        self.assertNotIn("<b>", a["value"])
        self.assertIn('data-xbt="meta">Data as of 1 Jan 2030<', a["value"])
        self.assertIn('data-xbt="meta" hidden>', b["value"])
        self.assertEqual(c["error"], "XBT_CONFIG")

    # ---- the calmer page shell (#246, owner 12 Dec 2026)
    PAGES = [{"id": "home", "label": "Home"}, {"id": "report", "label": "Marketplace report", "short": "Market"},
             {"id": "sales", "label": "Sales & margin", "short": "Sales"}, {"id": "buying", "label": "Buying"}]

    def test_slim_band_holds_the_tabs_and_marks_the_current_page(self):
        slim, first, eyebrow, unknown, dup, empty = run_node([
            {"fn": "band", "cfg": {"title": "Example Co · Hub", "meta": "Figures to 1 Jan", "tabs": self.PAGES, "current": "sales"}},
            {"fn": "band", "cfg": {"title": "Example Co · Hub", "tabs": self.PAGES}},
            {"fn": "band", "cfg": {"eyebrow": "Example", "title": "Example Co · Hub", "tabs": self.PAGES}},
            {"fn": "band", "cfg": {"title": "T", "tabs": self.PAGES, "current": "nope"}},
            {"fn": "band", "cfg": {"title": "T", "tabs": [{"id": "a", "label": "A"}, {"id": "a", "label": "B"}]}},
            {"fn": "band", "cfg": {"title": "T", "tabs": []}},
        ])
        html = slim["value"]
        self.assertIn('class="xbt-band xbt-band-slim"', html)
        self.assertIn('<p class="xbt-wordmark">Example Co · Hub</p>', html, "the title is the wordmark line")
        self.assertNotIn("<h1", html, "the page's own heading is in its main part, not the band")
        # The tabs sit inside the band, in page order, Marketplace report a tab like the others.
        self.assertLess(html.index('<nav class="xbt-tabs" aria-label="Pages">'), html.index("</header>"))
        order = [html.index('data-xbt-tab="' + p["id"] + '"') for p in self.PAGES]
        self.assertEqual(order, sorted(order))
        self.assertEqual(html.count('aria-current="page"'), 1)
        self.assertIn('data-xbt-tab="sales" aria-current="page" aria-label="Sales &amp; margin">', html)
        self.assertIn('<span class="xbt-tab-short" aria-hidden="true">Market</span>', html)
        self.assertIn('class="xbt-tab" data-xbt-tab="buying">', html, "a tab without a short label has no extra name")
        self.assertIn('data-xbt-tab="home" aria-current="page"', first["value"], "the first tab is current by default")
        for r in (eyebrow, unknown, dup, empty):
            self.assertEqual(r.get("error"), "XBT_CONFIG")

    def test_chip_text_reads_every_filter_value_in_row_order(self):
        filters = [
            {"id": "channel", "label": "Channel", "kind": "multi", "plural": "channels", "allLabel": "All channels",
             "options": [{"value": "c1", "label": "Channel one"}, {"value": "c2", "label": "Channel two"}, {"value": "c3", "label": "Channel three"}]},
            {"id": "month", "label": "Month", "options": [{"value": 1, "label": "Jan 2030"}, {"value": 2, "label": "Feb 2030"}]},
            {"id": "cmp", "label": "Compare", "kind": "segment", "options": [{"value": "d", "label": "Same days"}, {"value": "f", "label": "Full month"}]},
        ]
        a, b, c = run_node([
            {"fn": "chip", "filters": filters, "values": {"channel": [], "month": "2", "cmp": "d"}},
            {"fn": "chip", "filters": filters, "values": {"channel": ["c3", "c1"], "month": 1, "cmp": "f"}},
            {"fn": "chip", "filters": filters, "values": {"channel": ["c2"], "month": "9", "cmp": "f"}},
        ])
        self.assertEqual(a.get("value"), "All channels · Feb 2030 · Same days")
        self.assertEqual(b.get("value"), "2 channels · Jan 2030 · Full month")
        self.assertEqual(c.get("value"), "Channel two · Full month", "a value with no option is left out, never shown as blank")

    def test_controls_put_the_primary_action_last_and_allow_only_one(self):
        ok, two, dup, noopt = run_node([
            {"fn": "controls", "cfg": {"filters": [{"id": "month", "label": "Month", "value": "b",
                                                     "options": [{"value": "a", "label": "Jan"}, {"value": "b", "label": "Feb"}]}],
                                       "actions": [{"id": "reload", "label": "Reload", "primary": True}, {"id": "export", "label": "Export"}]}},
            {"fn": "controls", "cfg": {"actions": [{"id": "a", "label": "A", "primary": True}, {"id": "b", "label": "B", "primary": True}]}},
            {"fn": "controls", "cfg": {"actions": [{"id": "a", "label": "A"}, {"id": "a", "label": "B"}]}},
            {"fn": "controls", "cfg": {"filters": [{"id": "m", "label": "M", "options": []}]}},
        ])
        html = ok["value"]
        self.assertLess(html.index('data-xbt-filter="month"'), html.index('data-xbt-action="export"'))
        self.assertLess(html.index('data-xbt-action="export"'), html.index('data-xbt-action="reload"'))
        self.assertTrue(html.rstrip().endswith("Reload</button></div>"))
        self.assertIn('<option value="b" selected>Feb</option>', html)
        self.assertIn('<label class="xbt-field" for="p-f-month"><span class="xbt-label">Month</span><select', html)
        for r in (two, dup, noopt):
            self.assertEqual(r.get("error"), "XBT_CONFIG")

    def test_ask_shell_order_limits_and_caps_starters(self):
        (r,) = run_node([{"fn": "ask", "cfg": {"starters": ["one", "two <x>", "three", "four"], "placeholder": "e.g. <q>"}}])
        html = r["value"]
        self.assertEqual(html.count('class="xbt-btn xbt-starter"'), 3)
        self.assertNotIn("four", html)
        self.assertIn('data-starter="two &lt;x&gt;"', html)
        self.assertIn('maxlength="8000"', html)
        self.assertIn('role="log" aria-live="polite"', html)
        order = [html.index(s) for s in ('data-xbt="new"', 'data-xbt="close"', 'data-xbt="log"', 'data-xbt="starters"', 'data-xbt="input"',
                                          'data-xbt="send"', 'data-xbt="stop"', 'data-xbt="status"')]
        self.assertEqual(order, sorted(order), "heading row, conversation, the typing row with Send, then the status line")
        self.assertNotIn("<select", html, "no Model or Reasoning choice (owner, 23 Dec 2026)")
        self.assertIn('aria-label="Close Ask Claude"', html, "the X has a name")
        self.assertIn('data-xbt="wait" role="status" hidden', html, "the Loading data line is there, hidden until needed")

    def test_ask_state_table(self):
        states = run_node([{"fn": "state", "s": s} for s in (
            {"available": False, "ready": True},
            {"available": True, "ready": False},
            {"available": True, "ready": True},
            {"available": True, "ready": True, "busy": True},
            {"available": True, "ready": True, "stale": True},
            {"available": True, "ready": True, "error": {"text": "Too long.", "ref": "XB-1"}},
            {"available": True, "ready": True, "stale": True, "busy": True},
        )])
        off, waiting, ready, busy, stale, err, stale_busy = states
        self.assertTrue(off["hidden"])
        self.assertTrue(waiting["sendDisabled"])
        self.assertTrue(waiting["loading"], "not ready yet: the Loading data line shows")
        self.assertEqual([x["loading"] for x in states], [False, True, False, False, False, False, False])
        self.assertEqual(waiting["reason"], "Send is off until this page's figures have loaded.")
        self.assertFalse(ready["sendDisabled"])
        self.assertEqual(ready["reason"], "")
        self.assertTrue(busy["sendHidden"] and not busy["stopHidden"] and busy["newDisabled"])
        self.assertTrue(stale["sendDisabled"])
        self.assertEqual(stale["reason"], "The last read failed, so the chat is off until Reload reads it again.")
        self.assertEqual(err["reason"], "Too long. Reference: XB-1")
        self.assertTrue(err["reasonIsError"])
        self.assertFalse(err["sendDisabled"])
        self.assertFalse(stale_busy["stopHidden"], "Stop stays reachable while an answer streams")


class PreloadRunner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ok, cls.slow, cls.fail, cls.sync, cls.timeout, cls.drained, cls.unused = run_node(
            [{"fn": "preload", "name": n} for n in ("ok", "slow", "fail", "sync-throw", "timeout", "drained", "unused")])

    def test_success_loads_every_file_four_at_a_time(self):
        self.assertEqual(self.ok["startedFirst"], [0, 1, 2, 3])
        self.assertEqual(self.ok["maxActive"], 4)
        self.assertTrue(self.ok["ok"])
        self.assertEqual(sorted(self.ok["keys"]), ["f%d" % i for i in range(8)])
        self.assertEqual(self.ok["timings"]["f0"], 100)
        self.assertEqual(self.ok["lastUpdate"]["done"], 8)
        self.assertEqual(self.ok["doneSeries"], sorted(self.ok["doneSeries"]))

    def test_slow_line_after_15_seconds_names_the_file_still_loading(self):
        self.assertIsNone(self.slow["beforeSlow"])
        self.assertEqual(self.slow["atSlow"], "Sales by item and day")
        self.assertEqual(self.slow["afterFirstSlowDone"], "Item list")
        self.assertTrue(self.slow["ok"])
        self.assertIsNone(self.slow["finalSlow"])
        self.assertEqual(self.slow["liveTimers"], 0)

    def test_failure_names_the_file_and_never_hands_over_a_partial_set(self):
        self.assertFalse(self.fail["ok"])
        self.assertEqual(self.fail["failed"], {"key": "f3", "label": "Stock history", "code": "not_found"})
        self.assertFalse(self.fail["hasResults"])
        # f1 finished first, so f4 had started; nothing new starts after the failure.
        self.assertEqual(self.fail["startedAtFail"], [0, 1, 2, 3, 4])
        self.assertEqual(self.fail["startedAfter"], [0, 1, 2, 3, 4])
        self.assertEqual(self.fail["lastUpdate"]["failed"], {"key": "f3", "label": "Stock history"})
        self.assertIsNone(self.fail["lastUpdate"]["slow"])
        self.assertEqual(self.fail["liveTimers"], 0)

    def test_a_load_that_throws_at_once_counts_as_a_failed_file(self):
        self.assertFalse(self.sync["ok"])
        self.assertEqual((self.sync["failed"], self.sync["code"]), ("f2", "sync"))

    def test_a_file_that_never_answers_fails_after_two_minutes(self):
        self.assertTrue(self.timeout["beforeLimit"], "nothing settles before the limit")
        self.assertFalse(self.timeout["ok"])
        self.assertEqual((self.timeout["failed"], self.timeout["code"]), ("f0", "timeout"))

    def test_drained_waits_for_loads_still_running_after_a_failure(self):
        d = self.drained
        self.assertFalse(d["ok"])
        self.assertEqual(d["activeAtFailure"], 3)
        self.assertFalse(d["drainedAtFailure"])
        self.assertFalse(d["drainedAfterTwo"])
        self.assertTrue(d["drainedAfterAll"])
        self.assertEqual(d["startedTotal"], 4, "nothing new starts after the failure")

    def test_a_file_loaded_but_not_used_finishes_without_being_counted_as_loaded(self):
        # PR 493 G2 L3: a refused optional file showed "Loaded" with a tick.
        u = self.unused
        self.assertTrue(u["ok"], "the page still unlocks")
        self.assertEqual(u["keys"], ["f%d" % i for i in range(8)])
        self.assertEqual(u["f5"], {"refused": True}, "the page still gets the loader's answer (its note)")
        self.assertEqual(u["lastUpdate"]["done"], 8)
        states = {r["key"]: (r["status"], r.get("note", "")) for r in u["lastUpdate"]["rows"]}
        self.assertEqual(states["f5"], ("unused", "Not used: see History"))
        self.assertEqual(states["f0"], ("done", ""))

    def test_bad_file_lists_are_refused(self):
        dup, empty, nolabel, bad = run_node([{"fn": "preloadConfig", "files": f} for f in ("dup", "empty", "nolabel", "badNotUsed")])
        for r in (dup, empty, nolabel, bad):
            self.assertEqual(r.get("error"), "XBT_CONFIG")


# ------------------------------------------------------------------ Chrome: layout and DOM behaviour

FRAMES = [
    ("top", 1400), ("top", 375), ("top-dark", 1400), ("ask-states", 1400),
    ("splash-ok", 1400), ("splash-slow", 1400), ("splash-unused", 1400), ("splash-fail", 1400), ("splash-fail", 375), ("splash-reload", 1400),
    ("top", 680), ("splash-lock", 1400), ("splash-retry-now", 1400),
    ("top", 360), ("multi", 1400), ("multi", 375), ("chat-lock", 1400), ("chat-press", 1400), ("ask-waits", 1400), ("ask-waits", 375),
]
RUNNER = """<!doctype html><meta charset="utf-8"><body style="margin:0"><pre id="out">pending</pre><script>
var PAGE = %s, FRAMES = %s, frames = [];
FRAMES.forEach(function (f) {
  var el = document.createElement("iframe");
  el.name = f[0];
  el.style.cssText = "display:block;border:0;width:" + f[1] + "px;height:" + (f[2] || 2400) + "px";
  el.srcdoc = PAGE;
  document.body.appendChild(el);
  frames.push(el);
});
var started = Date.now();
(function poll() {
  var all = frames.every(function (el) { try { return el.contentWindow.__xbt_done; } catch (e) { return false; } });
  if (!all && Date.now() - started < 60000) return setTimeout(poll, 50);
  document.getElementById("out").textContent = JSON.stringify(frames.map(function (el, i) {
    var r = null; try { r = el.contentWindow.__xbt_result || null; } catch (e) { r = { error: String(e) }; }
    return { scenario: FRAMES[i][0], width: FRAMES[i][1], result: r };
  }));
})();
</script>"""


def find_chrome():
    env = os.environ.get("XB_CHROME")
    if env and Path(env).is_file():
        return env
    for name in ("chrome", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if Path(p).is_file():
            return p
    raise AssertionError("Google Chrome or Chromium is required for the layout tests; set XB_CHROME to its path")


def build_harness(tmp):
    page = Path(tmp) / "harness.html"
    proc = subprocess.run([sys.executable, str(EMBED), str(HARNESS), "--out", str(page)], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise AssertionError("dashboard_embed failed: " + proc.stderr)
    return page.read_text(encoding="utf-8")


def run_chrome(page_html, tmp, frames=FRAMES, name="runner", flags=(), bars=False):
    runner = Path(tmp) / (name + ".html")
    runner.write_text(RUNNER % (json.dumps(page_html).replace("</", "<\\/"), json.dumps(frames)), encoding="utf-8")
    cmd = [find_chrome(), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", *([] if bars else ["--hide-scrollbars"]), "--user-data-dir=" + str(Path(tmp) / ("profile-" + name)),
           "--window-size=1500,1200", "--virtual-time-budget=30000", "--dump-dom", runner.as_uri()]
    cmd[1:1] = flags
    if sys.platform.startswith("linux"):
        cmd.insert(1, "--no-sandbox")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
    start = proc.stdout.find('<pre id="out">')
    end = proc.stdout.find("</pre>", start)
    if start < 0 or end < 0:
        raise AssertionError("Chrome returned no result; stderr: " + proc.stderr[-2000:])
    text = htmllib.unescape(proc.stdout[start + len('<pre id="out">'):end])
    if text == "pending":
        raise AssertionError("the harness did not finish inside Chrome's time budget")
    return json.loads(text)


class LayoutAsserts:
    # Where the bubble and the window belong (#292 row 50, owner 23 Dec 2026). page: the page's own column.
    def assert_bubble_place(self, b, v, where, page=1200):
        w = v["clientWidth"]
        beside = (w - page) / 2 - 12 - 56            # 12px outside the column's right edge, and 56px wide
        self.near(w - b["right"], max(16, beside), f"{where}: beside the page's column, or 16px from the screen's edge")
        self.near(v["innerHeight"] - b["bottom"], 16, f"{where}: at the bottom")
        self.near(b["width"], 56, f"{where}: 56px wide")
        self.near(b["height"], 56, f"{where}: and round")

    def assert_window_place(self, win, b, v, where, page=1200):
        w = v["clientWidth"]
        self.near(b["top"] - win["bottom"], 12, f"{where}: the window ends right above the bubble")
        self.assertGreaterEqual(win["top"], -0.01, f"{where}: on the screen")
        if w <= 640:
            self.near(win["left"], 0, f"{where}: the full width on a phone")
            self.near(win["right"], w, f"{where}: the full width on a phone")
            self.near(win["top"], 0, f"{where}: from the top of a phone")
        else:
            self.near(win["width"], 0.88 * min(page, w - 32), f"{where}: 88% of the page's column")
            self.near(win["right"], b["right"], f"{where}: lined up with the bubble's right edge")
            self.assertGreaterEqual(win["left"], 16, f"{where}: clear of the left edge")
            self.assertLessEqual(win["top"], 0.06 * v["innerHeight"] + TOL, f"{where}: from near the top")

    def near(self, a, b, msg):
        self.assertLessEqual(abs(a - b), TOL, f"{msg}: {a} vs {b}")

    def assert_focus_follows_screen(self, tabbables, where):
        self.assertGreater(len(tabbables), 5)
        for a, b in zip(tabbables, tabbables[1:]):
            ra, rb = a["rect"], b["rect"]
            below = rb["top"] >= ra["bottom"] - TOL
            same_row_right = rb["top"] < ra["bottom"] and ra["top"] < rb["bottom"] and rb["left"] >= ra["right"] - TOL
            self.assertTrue(below or same_row_right,
                            f"{where}: focus goes from {a['name']!r} to {b['name']!r}, which is not next on screen ({ra} -> {rb})")
        for t in tabbables:
            self.assertLessEqual(t["tabIndex"], 0, f"{where}: positive tabindex on {t['name']}")


class BrowserLayout(LayoutAsserts, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            frames = run_chrome(build_harness(tmp), tmp)
        cls.r = {}
        for f in frames:
            res = f["result"]
            if res is None:
                raise AssertionError(f"{f['scenario']} @ {f['width']}px did not finish")
            if res.get("error"):
                raise AssertionError(f"{f['scenario']} @ {f['width']}px failed in the page: {res['error']}")
            cls.r[(f["scenario"], f["width"])] = res

    # ---- band
    def test_band_is_navy_with_the_title_and_date_line(self):
        for w in (1400, 375):
            band = self.r[("top", w)]["top"]["band"]
            self.assertEqual(band["bg"], "rgb(15, 30, 61)", f"band background at {w}px")
            self.assertEqual(band["titleText"], "Example Performance Hub")
            self.assertLessEqual(band["eyebrow"]["bottom"], band["title"]["top"] + TOL)
        wide = self.r[("top", 1400)]["top"]["band"]
        self.near(wide["meta"]["right"], wide["box"]["right"], "date line sits at the band's right edge at 1400px")
        self.assertLess(wide["meta"]["top"], wide["title"]["bottom"], "date line shares the title row at 1400px")
        self.near(wide["title"]["left"], wide["box"]["left"], "title is left-aligned")
        narrow = self.r[("top", 375)]["top"]["band"]
        self.assertGreaterEqual(narrow["meta"]["top"], narrow["title"]["bottom"] - TOL, "date line stacks under the title at 375px")
        self.near(narrow["meta"]["left"], narrow["box"]["left"], "date line is left-aligned when stacked")

    def test_band_stays_navy_in_dark_mode(self):
        dark = self.r[("top-dark", 1400)]
        self.assertEqual(dark["top"]["band"]["bg"], "rgb(15, 30, 61)")
        self.assertNotEqual(dark["chat"]["open"]["ask"]["bg"], self.r[("top", 1400)]["chat"]["open"]["ask"]["bg"],
                            "the Ask panel follows the dark tokens")

    # ---- 1400px: controls right, text left
    def test_desktop_controls_are_right_aligned_with_the_main_action_last(self):
        t = self.r[("top", 1400)]["top"]
        o = self.r[("top", 1400)]["chat"]["open"]
        rows = {
            "page filters": (t["controls"]["box"], t["controls"]["kids"], 200),
            "starter questions": (o["starters"]["box"], o["starters"]["kids"], 100),
        }
        for label, (box, kids, gap) in rows.items():
            self.assertTrue(kids, label)
            self.near(kids[-1]["rect"]["right"], box["right"], f"{label}: last control ends at the row's right edge")
            self.assertGreater(kids[0]["rect"]["left"], box["left"] + gap, f"{label}: controls are not on the left")
        # Controls of different heights share one row, aligned on their bottom edge.
        bottoms = {round(k["rect"]["bottom"]) for k in rows["page filters"][1]}
        self.assertEqual(len(bottoms), 1, "page filters: one row at 1400px")
        self.assertEqual(t["controls"]["kids"][-1]["name"], "Reload")
        self.assertTrue(t["controls"]["kids"][-1]["primary"])
        self.assertEqual(len(o["starters"]["kids"]), 3, "at most 3 starter questions")

    def test_desktop_text_stays_left(self):
        o = self.r[("top", 1400)]["chat"]["open"]
        # The content keeps to one column: the window, less its 1px line and 24px at each side.
        head, inbox = o["ask"]["head"], o["ask"]["inBox"]
        self.near(head["left"], o["rect"]["left"] + 25, "the heading row's content starts at the column's left edge")
        self.near(head["right"], o["rect"]["right"] - 25, "and ends at its right edge")
        self.near(inbox["left"], head["left"], "the question box keeps to the same column")
        self.near(inbox["right"], head["right"], "the question box keeps to the same column")
        for key in ("h2", "subline"):
            self.near(o["ask"][key]["left"], head["left"], f"{key} starts at the column's left edge")
        for key in ("inputLabel", "textarea"):
            self.near(o["ask"][key]["left"], inbox["left"], f"{key} starts at the column's left edge")
        self.near(o["ask"]["close"]["right"], head["right"], "Close sits at the column's right edge")
        self.assertLess(o["ask"]["close"]["top"], o["ask"]["h2"]["bottom"], "Close shares the heading's row")
        self.assertTrue(o["ask"]["newInHead"], "New chat is in the heading row")
        self.near(o["ask"]["newChat"]["top"], o["ask"]["close"]["top"], "New chat sits beside Close")
        self.assertLess(o["ask"]["newChat"]["right"], o["ask"]["close"]["left"], "New chat comes before Close")
        self.near(o["status"]["box"]["left"], inbox["left"], "the status line starts at the column's left edge")
        self.assertGreaterEqual(o["status"]["box"]["top"], o["ask"]["textarea"]["bottom"], "and sits under the typing box")
        self.assertEqual(o["status"]["text"], "Uses your Claude usage", "what it says until the page names the model")

    # ---- 375px and 360px: stacked, full width, 44px, no sideways scroll
    def test_phone_stacks_controls_full_width_with_44px_targets(self):
        for w in (375, 360):
            t = self.r[("top", w)]["top"]
            o = self.r[("top", w)]["chat"]["open"]
            for v in (t["viewport"], o["viewport"]):
                self.assertLessEqual(v["scrollWidth"], v["clientWidth"], f"no horizontal scroll at {w}px")
                self.assertEqual(v["clientWidth"], w)
            for label, part in (("page filters", t["controls"]), ("starter questions", o["starters"])):
                box = part["box"]
                for k in part["kids"]:
                    self.near(k["rect"]["left"], box["left"], f"{label}: {k['name']} starts at the left edge at {w}px")
                    self.near(k["rect"]["right"], box["right"], f"{label}: {k['name']} reaches the right edge at {w}px")
                tops = [k["rect"]["top"] for k in part["kids"]]
                self.assertEqual(tops, sorted(tops), f"{label}: stacked top to bottom in DOM order")
            self.assertEqual(t["controls"]["kids"][-1]["name"], "Reload", "Reload is at the bottom")
            for k in o["starters"]["kids"]:
                self.assertIn(k["align"], ("left", "start"), "starter text stays left inside the full-width button")
            inbox = o["ask"]["inBox"]
            self.near(o["send"]["right"], inbox["right"], "Send ends the typing row")
            self.assertLess(o["send"]["top"], o["ask"]["textarea"]["bottom"], "Send sits beside the typing box")
            self.near(o["status"]["box"]["left"], inbox["left"], f"the status line stays left at {w}px")
            for target in t["targets"] + o["targets"]:
                self.assertGreaterEqual(target["height"], 44 - 0.01, f"touch target {target['name']!r} at {w}px")
            self.assertGreaterEqual(t["bubble"]["rect"]["height"], 44, "the bubble is a 44px target")
            self.assertGreaterEqual(t["band"]["meta"]["top"], t["band"]["title"]["bottom"] - TOL)

    # ---- focus order
    def test_focus_order_equals_visual_order(self):
        for w in (1400, 375, 360):
            t = self.r[("top", w)]["top"]
            o = self.r[("top", w)]["chat"]["open"]
            self.assertEqual(t["breakers"], [], f"no reversed flex, CSS order or positive tabindex at {w}px")
            self.assertEqual(o["breakers"], [], f"the Ask panel at {w}px")
            self.assert_focus_follows_screen(t["tabbables"], f"page at {w}px")
            self.assertEqual(t["tabbables"][-1]["name"], "Ask Claude", "the bubble is last, like its place on screen")
            self.assert_focus_follows_screen(o["tabbables"], f"Ask panel at {w}px")
            names = [x["name"] for x in o["tabbables"]]
            self.assertEqual(names[:2], ["New chat", "Close Ask Claude"])
            self.assertEqual([x["tag"] for x in o["tabbables"]][-2:], ["TEXTAREA", "BUTTON"])
            self.assertEqual(names[-1], "Send", "Send comes right after the typing box, and is the last control")

    def test_bubble_sits_at_the_bottom_right_and_the_chat_is_not_under_the_controls(self):
        for w in (1400, 680, 375, 360):
            t = self.r[("top", w)]["top"]
            b, v = t["bubble"], t["viewport"]
            self.assertFalse(t["askInTop"], f"no chat under the controls at {w}px")
            self.assertFalse(t["chatShown"], "the panel starts closed")
            self.assertTrue(b["shown"])
            self.assertEqual((b["tag"], b["type"], b["name"]), ("BUTTON", "button", "Ask Claude"), "a real button with a label")
            self.assertEqual((b["expanded"], b["controls"]), ("false", "h-chat"))
            self.assert_bubble_place(b["rect"], v, f"{w}px")
            self.assertTrue(b["lastInBody"], "the bubble and window are added at the end of the page")
        t = self.r[("top", 1400)]["top"]
        self.near(t["bubble"]["rect"]["left"] - t["wrap"]["right"], 12, "with room beside the page, just outside its column")

    def test_the_open_window_is_a_modal_dialog(self):
        for w in (1400, 680, 375, 360):
            d = self.r[("top", w)]["chat"]
            o, v = d["open"], d["open"]["viewport"]
            self.assertTrue(o["shown"])
            # One modal dialog, and the bubble is inside it: a screen reader leaves out all that is outside a modal
            # dialog, and the bubble must stay reachable. Closed, nothing says dialog.
            self.assertEqual(o["dialog"], {"count": 1, "role": "dialog", "modal": "true", "name": "Ask Claude",
                                           "window": True, "bubble": True, "page": False})
            for step in d["steps"]:
                if step["label"] != "reopened":
                    self.assertIsNone(step["dialog"], f"{step['label']} at {w}px")
            self.assertEqual(o["bodyOverflow"], "hidden", "the page behind does not scroll")
            self.assertLessEqual(v["scrollWidth"], v["clientWidth"], "no horizontal scroll with the window open")
            self.near(o["wrap"]["right"], d["steps"][0]["wrap"]["right"], "the page behind keeps its width")
            self.assertTrue(o["bubbleShown"], "the bubble stays while the window is open")
            self.assertEqual(o["bubbleExpanded"], "true", "and says that it is open")
            self.assert_bubble_place(o["bubble"], v, f"open at {w}px")
            self.assert_window_place(o["rect"], o["bubble"], v, f"{w}px")
            self.assertTrue(o["focusInChat"] and o["focusTag"] == "TEXTAREA", "focus moves to the typing box")
            self.assertEqual(d["tabs"], {"last": "Send", "held": False, "next": "Ask Claude", "fromBubble": "New chat",
                                         "back": "Ask Claude", "backHeld": False}, "Tab goes round the window and the bubble, never to the page")
        for key in (("top", 1400), ("top-dark", 1400)):
            ask = self.r[key]["chat"]["open"]["ask"]
            self.assertEqual((ask["headBg"], ask["headColor"]), ("rgb(15, 30, 61)", "rgb(255, 255, 255)"), "a navy heading row in light and dark")

    def test_esc_and_close_return_focus_and_keep_the_conversation(self):
        for w in (1400, 375):
            d = self.r[("top", w)]["chat"]
            esc, reopened, closed, api_closed, esc_outside = d["steps"]
            for snap in (esc, closed, esc_outside):
                self.assertFalse(snap["chatShown"], f"{snap['label']} closes the panel at {w}px")
                self.assertTrue(snap["bubbleShown"])
                self.assertEqual(snap["bubbleExpanded"], "false")
                self.assertEqual(snap["focused"], "Ask Claude", "focus goes back to the bubble")
                self.assertEqual(snap["htmlClass"], "")
            # Closed, the page changed tab, reopened: the same conversation and the unsent draft are there.
            self.assertEqual(reopened["messages"], 2)
            self.assertEqual(reopened["input"], "draft kept")
            self.assertEqual(reopened["meta"], "Answered by Example model", "the Answered by line is kept")
            self.assertEqual(reopened["copy"], "Copy", "Copy is kept")
            # A page control that opened the panel gets the focus back.
            self.assertTrue(d["apiOpen"]["isOpen"])
            self.assertEqual(api_closed["focused"], "Ask about this table")
            self.assertEqual(d["secondMount"], "XBT_CONFIG", "a second Ask panel on the same page is refused")
            self.assertEqual(d["secondMountOtherPrefix"], "XBT_CONFIG", "also with another idPrefix")
            self.assertEqual(d["bubbles"], 1, "one bubble on the page")

    def test_the_chat_is_never_blank_while_waiting(self):
        thinking = "◌Thinking…"
        slow_hint = "Still waiting for Claude. If a permission prompt is showing, answer it to go on, or press Stop."
        denied = "Ask Claude is turned off for this page. You can allow it in the artifact's Permissions menu, then reload the page."
        for w in (1400, 375):
            r = self.r[("ask-waits", w)]
            s = {x["label"]: x for x in r["steps"]}
            # Opened before the page's figures (or its Ask engine) are ready.
            early = s["opened before ready"]
            self.assertEqual(early["wait"], "◌Loading data…")
            # The mark turns, unless the viewer asks for reduced motion (some CI runners do): then it stands still.
            self.assertEqual(early["waitAnimated"], not early["reduceMotion"], "the Loading data mark follows the motion setting")
            self.assertEqual(early["waitRole"], "status")
            self.assertTrue(early["sendDisabled"])
            self.assertEqual(early["reason"], "Send is off until this page's figures have loaded.", "Send is off with its reason")
            self.assertEqual(s["ready"]["wait"], "", "the Loading data line goes once the page is ready")
            # Sent, no text yet: the reproduced blank answer box now says Thinking, with a turning mark.
            (m,) = s["sent, no text yet"]["messages"]
            self.assertEqual(m["body"], thinking)
            self.assertTrue(m["waiting"])
            self.assertEqual(m["spinAnimated"], not s["sent, no text yet"]["reduceMotion"], "the mark follows the motion setting")
            self.assertGreater(m["height"], 50, "the answer box is not an empty strip")
            self.assertTrue(s["sent, no text yet"]["stopShown"] and not s["sent, no text yet"]["sendShown"])
            self.assertEqual(s["sent, no text yet"]["status"], "Thinking…")
            # Slow first answer (a first-use permission prompt or a slow start): it says what may hold it.
            self.assertEqual(s["slow first answer"]["messages"][0]["body"], thinking + slow_hint)
            first = s["first text"]["messages"][0]
            self.assertEqual((first["body"], first["waiting"]), ("Partial example answer", False), "streamed text replaces the line")
            self.assertEqual(s["answered"]["messages"][0]["meta"], "Answered by Example model")
            # Ended with no text and no message from the page.
            none = s["ended with no text"]["messages"][1]
            self.assertEqual((none["body"], none["meta"], none["warn"]), ("", "No answer came back. Try again.", True))
            # A denied permission or an error from the page is shown as that plain message.
            no = s["permission denied"]["messages"][2]
            self.assertEqual((no["body"], no["meta"], no["warn"]), ("", denied, True))
            # The next question: only the new answer waits; the ended ones keep their message.
            nxt = s["next question while earlier ones ended"]["messages"]
            self.assertEqual([x["body"] for x in nxt], ["Partial example answer", "", "", thinking])
            self.assertEqual(nxt[1]["meta"], "No answer came back. Try again.")
            self.assertEqual(s["stopped before any text"]["messages"][3]["meta"], "Stopped.")
            for st in r["steps"]:
                if st["off"]:
                    continue  # Ask Claude off: the conversation is hidden and the off line is the message
                for i, x in enumerate(st["messages"]):
                    self.assertTrue(x["body"] or x["meta"], f"{st['label']}: answer {i + 1} is blank at {w}px")
            self.assertEqual(s["stale"]["wait"], "", "a failed read is a plain message, not a loading line")
            self.assertEqual(s["stale"]["reason"], "The last read failed, so the chat is off until Reload reads it again.")
            self.assertEqual(s["not available"]["off"], "Ask Claude is not available in this view.")
            self.assertEqual(r["afterClear"]["messages"], 0, "New chat clears a waiting answer and its timer")

    def test_splash_hides_the_bubble_until_every_file_has_loaded(self):
        locked, unlocked, relocked = self.r[("chat-lock", 1400)]["steps"]
        self.assertFalse(locked["bubbleShown"])
        self.assertIn("xbt-locked", locked["htmlClass"])
        self.assertTrue(unlocked["bubbleShown"])
        self.assertNotIn("xbt-locked", unlocked["htmlClass"])
        self.assertFalse(relocked["bubbleShown"] or relocked["chatShown"], "a locked page shows no chat")
        self.assertEqual(relocked["bodyMargin"], "0px", "and keeps no room for a hidden panel")

    def test_a_locked_page_keeps_its_keys_when_the_chat_was_open(self):
        keys = self.r[("chat-lock", 1400)]["lockedKeys"]
        self.assertTrue(keys["retryShown"], "the card offers Try again")
        self.assertEqual(keys["errors"], [])
        self.assertEqual((keys["tab"], keys["shiftTab"], keys["esc"]), (False, False, False), "left to the browser, so Tab reaches Try again")
        self.assertTrue(keys["stillOpen"], "Esc does nothing to a window nobody can see")

    def test_one_press_never_reaches_the_control_that_takes_its_place(self):
        r = self.r[("chat-press", 1400)]["press"]
        self.assertTrue(r["bubbleTwice"]["open"], "a double click on the bubble opens the window and does not close it")
        self.assertEqual((r["downTwice"], r["bubbleTwice"]["focusOnInput"]), (False, True), "and leaves the typing box ready")
        self.assertFalse(r["bubbleTwiceOpen"]["open"], "a double click on it while open closes the window, once")
        self.assertTrue(r["bubbleThenPage"]["open"], "nor does one that ends on the dimmed page")
        self.assertEqual((r["sendTwice"]["sent"], r["sendTwice"]["stops"]), (1, 0), "a double click on Send does not stop it")
        self.assertEqual(r["stopOwnPress"]["stops"], 1, "a press of its own stops")
        self.assertEqual((r["stopTwice"]["sent"], r["stopTwice"]["input"]), (1, "a draft"), "a double click on Stop does not send the draft")
        self.assertEqual((r["sendHeld"]["sent"], r["sendHeld"]["stops"]), (2, 2), "Enter held on Send")
        self.assertEqual((r["retryHeld"]["sent"], r["retryHeld"]["stops"]), (3, 2), "Enter held on Try again")
        self.assertEqual((r["boxHeld"]["sent"], r["boxHeld"]["stops"]), (4, 2), "Enter held in the box sends once")
        self.assertFalse(r["closeHeld"]["open"], "Enter held on the X does not open it again")
        self.assertEqual((r["whyHeld"]["open"], r["whyHeld"]["sent"], r["whyHeld"]["input"]), (True, 4, WHY_Q), "Enter held on Ask Claude why never sends")
        self.assertEqual((r["bubbleHeld"]["open"], r["bubbleHeld"]["sent"], r["bubbleHeld"]["input"]), (True, 4, "a draft"), "nor on the bubble")
        self.assertFalse(r["bubbleHeldOpen"]["open"], "Enter held on the bubble of an open window closes it once")
        self.assertEqual((r["closeTwice"]["open"], r["under"]), (False, 0), "a double click on the X presses nothing under it")
        self.assertEqual((r["downOnStop"], r["downUnder"]), (False, False), "nor may it take focus or open a list as the mouse goes down")
        self.assertEqual(r["selects"], [True, True, True], "a double click still selects a word in a question, an answer and the box")
        self.assertEqual(r["pageOwn"], 1, "the page's own double clicks are left alone")

    # ---- multi-select filter
    def test_multi_select_all_first_then_items_then_back_to_all(self):
        for w in (1400, 375):
            r = self.r[("multi", w)]
            s = {x["label"]: x for x in r["steps"]}
            ticked = lambda snap: [b[0] for b in snap["boxes"] if b[2]]
            self.assertEqual(s["start"]["summary"], "All brands")
            self.assertEqual(ticked(s["start"]), ["ALL"], "All is ticked by default")
            self.assertEqual(s["start"]["boxes"][0][:2], ["ALL", "All brands"], "All is first")
            self.assertEqual((s["start"]["expanded"], s["start"]["popShown"]), ("false", False))
            self.assertEqual((s["open"]["expanded"], s["open"]["popShown"]), ("true", True))
            self.assertEqual(s["open"]["focused"], "ALL", "focus moves into the list")
            self.assertEqual((s["one"]["summary"], ticked(s["one"])), ("Example brand two", ["b2"]), "picking an item unticks All")
            self.assertEqual((s["two"]["summary"], ticked(s["two"])), ("2 brands", ["b2", "b3"]))
            self.assertEqual((s["three"]["summary"], ticked(s["three"])), ("3 brands", ["b1", "b2", "b3"]))
            self.assertEqual((s["cleared"]["summary"], ticked(s["cleared"])), ("All brands", ["ALL"]), "clearing goes back to All")
            self.assertEqual(ticked(s["all ticked"]), ["ALL"], "ticking All clears the items")
            self.assertEqual(ticked(s["all unticked alone"]), ["ALL"], "All cannot be unticked on its own")
            self.assertEqual(r["calls"], [["b2"], ["b2", "b3"], ["b1", "b2", "b3"], ["b1", "b3"], ["b1"], [], ["b4"], [], []])
            self.assertEqual(r["arrow"], "b3", "arrow keys move through the list")
            self.assertEqual((s["esc"]["popShown"], s["esc"]["focused"], s["esc"]["expanded"]), (False, "All brands▾", "false"),
                             "Esc closes the list and puts focus back on its button")
            self.assertEqual(r["value"], [])
            self.assertEqual((s["set by page"]["summary"], r["valueAfterSet"]), ("2 brands", ["b1", "b4"]),
                             "setValue keeps option order and does not call onChange")
            self.assertEqual(r["badSet"], "XBT_CONFIG")
            self.assertTrue(s["reopened"]["popShown"])
            self.assertFalse(s["focus left"]["popShown"], "focus leaving the field closes the list")
            self.assertTrue(s["disabled"]["btnDisabled"] and not s["disabled"]["popShown"])
            self.assertTrue(r["find"]["shown"] and r["find"]["focused"], "a long list opens on its Find box")
            shown = [b[0] for b in s["find"]["boxes"] if b[3]]
            self.assertEqual(shown, ["ALL", "c1", "c10", "c11", "c12"], "Find keeps All and the matching rows")
            self.assertEqual(s["find"]["summary"], "Example category 3", "a preset value shows on the button")
            self.assertEqual(r["period"], "m", "period controls stay single-choice")
            self.assertLessEqual(r["viewport"]["scrollWidth"], r["viewport"]["clientWidth"])
            pop = s["open"]["pop"]
            self.assertGreaterEqual(pop["left"], 0)
            self.assertLessEqual(pop["right"], r["viewport"]["clientWidth"])
        wide = {x["label"]: x for x in self.r[("multi", 1400)]["steps"]}["open"]
        self.near(wide["pop"]["right"], wide["btn"]["right"], "the list opens under the button's right edge")
        narrow = {x["label"]: x for x in self.r[("multi", 375)]["steps"]}["open"]
        self.near(narrow["btn"]["left"], 16, "full-width button at 375px")
        self.near(narrow["btn"]["right"], 359, "full-width button at 375px")
        self.near(narrow["pop"]["left"], narrow["btn"]["left"], "the list is full width under its button")
        self.near(narrow["pop"]["right"], narrow["btn"]["right"], "the list is full width under its button")
        for h in narrow["rowHeights"] + [narrow["btn"]["height"]]:
            self.assertGreaterEqual(h, 44 - 0.01, "44px rows at 375px")

    # ---- Ask shell behaviour
    def test_ask_shell_states_and_keys(self):
        r = self.r[("ask-states", 1400)]
        s = {x["label"]: x for x in r["steps"]}
        self.assertTrue(s["waiting"]["sendDisabled"])
        self.assertEqual(s["waiting"]["reason"], "Send is off until this page's figures have loaded.")
        self.assertEqual(s["send while waiting"]["input"], "early question", "nothing is sent while waiting")
        self.assertFalse(s["ready"]["sendDisabled"])
        self.assertEqual(r["starter"]["value"], "Compare <brand> by size")
        self.assertEqual((r["starter"]["selStart"], r["starter"]["selEnd"]), (8, 15), "the <...> part is selected")
        self.assertTrue(r["starter"]["focused"])
        self.assertEqual(s["shift enter"]["input"], "line one", "Shift+Enter does not send")
        self.assertEqual(s["enter sent"]["input"], "")
        self.assertEqual(r["sent"], ["first question", "please keep this", "next question"])
        self.assertEqual(s["error kept until the next question"]["reason"],
                         "The question was too long for the model. Reference: XB-ABC12-3D4")
        self.assertEqual(s["sent after error"]["reason"], "", "a new question clears the old error line")
        self.assertFalse(s["sent after error"]["reasonError"])
        self.assertEqual(s["send returned false"]["input"], "please keep this", "onSend returning false keeps the text")
        self.assertTrue(s["ready"]["startersShown"])
        self.assertFalse(s["busy"]["startersShown"], "starters only while the chat is empty")
        self.assertTrue(s["busy"]["stopShown"] and not s["busy"]["sendShown"])
        self.assertTrue(s["busy"]["newDisabled"])
        self.assertEqual((s["ready"]["status"], s["status set by the page"]["status"], s["answered"]["status"]),
                         ("Uses your Claude usage", "Example model, uses your Claude usage", "Example model, uses your Claude usage"))
        self.assertEqual(s["busy"]["status"], "Thinking…")
        self.assertEqual(r["calls"]["stop"], 1)
        self.assertEqual(r["userHtml"], "first question &lt;b&gt;not bold&lt;/b&gt;", "user text is never HTML")
        self.assertTrue(s["answered"]["sendShown"] and not s["answered"]["stopShown"])
        self.assertEqual(s["answered"]["messages"], 2)
        self.assertEqual(s["error"]["reason"], "The question was too long for the model. Reference: XB-ABC12-3D4")
        self.assertTrue(s["error"]["reasonError"])
        self.assertTrue(s["stale"]["sendDisabled"])
        self.assertEqual(s["stale"]["reason"], "The last read failed, so the chat is off until Reload reads it again.")
        self.assertEqual(s["new chat"]["messages"], 0)
        self.assertTrue(s["new chat"]["startersShown"])
        self.assertEqual(r["calls"]["newChat"], 1)
        self.assertTrue(s["not available"]["offShown"] and not s["not available"]["bodyShown"])

    # ---- splash
    def test_splash_success_unlocks_only_after_every_file(self):
        r = self.r[("splash-ok", 1400)]
        mounted, mounted_wait, loading, done = r["steps"]
        for m in (mounted, mounted_wait):
            self.assertTrue(m["appHidden"] and m["appInert"], "page hidden and inert from mount, before start()")
            self.assertTrue(m["splashShown"])
            self.assertEqual(m["count"], "0 of 8 loaded")
            self.assertEqual({state for _, state in m["rows"]}, {"Waiting"})
        self.assertTrue(loading["splashShown"])
        self.assertTrue(loading["appHidden"] and loading["appInert"], "page hidden and inert while loading")
        self.assertEqual(loading["figures"], "")
        self.assertRegex(loading["count"], r"^[0-7] of 8 loaded$")
        self.assertEqual(loading["heading"], "Loading figures from Google Drive…")
        self.assertEqual(len(loading["rows"]), 8)
        self.assertTrue(r["ok"])
        self.assertLessEqual(r["maxActive"], 4)
        self.assertEqual(r["started"], 8)
        self.assertFalse(done["splashShown"])
        self.assertFalse(done["appHidden"] or done["appInert"])
        self.assertEqual(done["figures"], "figures for 8 files")
        self.assertEqual(len(r["ready"]), 1)
        self.assertEqual(r["ready"][0]["keys"], sorted(["feed", "days", "items", "hist", "po", "old", "arap", "budget"]))
        self.assertEqual(r["ready"][0]["timed"], 8)

    def test_splash_slow_load_names_the_file(self):
        r = self.r[("splash-slow", 1400)]
        before, slow, done = r["steps"]
        self.assertEqual(before["slow"], "")
        self.assertEqual(slow["slow"], "Still loading: Sales by item and day. Large files can take up to a minute.")
        self.assertEqual(slow["count"], "7 of 8 loaded")
        self.assertIn(["days", "Loading"], slow["rows"])
        self.assertIn(["feed", "Loaded"], slow["rows"])
        self.assertTrue(slow["appHidden"] and slow["appInert"])
        self.assertFalse(done["splashShown"] or done["appHidden"])
        self.assertEqual(len(r["ready"]), 1)

    def test_splash_failure_names_the_file_offers_retry_and_shows_no_figures(self):
        for w in (1400, 375):
            r = self.r[("splash-fail", w)]
            failed, retrying, after = r["steps"]
            self.assertEqual(r["failedKey"], "hist")
            self.assertTrue(failed["failed"])
            self.assertEqual(failed["heading"], "Could not load Stock history")
            self.assertEqual(failed["cause"], "The file Stock history is missing from the Drive folder.")
            self.assertEqual(failed["ref"], "Reference: " + r["ref"])
            self.assertRegex(failed["ref"], r"^Reference: XB-TEST-\d+$")
            self.assertTrue(failed["retryShown"])
            self.assertIn(["hist", "Failed"], failed["rows"])
            self.assertTrue(failed["appHidden"] and failed["appInert"], "no page and no figures after a failure")
            self.assertEqual(failed["figures"], "")
            self.assertEqual(r["readyAfterFail"], 0)
            self.assertEqual(r["startedAfterWait"], r["startedAtFailure"], "no new file starts after a failure")
            self.assertEqual(r["focusedAtFailure"], "Could not load Stock history", "focus moves to the failure heading")
            self.assertLessEqual(failed["viewport"]["scrollWidth"], failed["viewport"]["clientWidth"])
            # Try again restarts the whole load, then unlocks.
            self.assertFalse(retrying["failed"])
            self.assertEqual(retrying["heading"], "Loading figures from Google Drive…")
            self.assertTrue(retrying["appHidden"])
            self.assertFalse(after["splashShown"] or after["appHidden"] or after["appInert"])
            self.assertEqual(after["figures"], "figures for 8 files")
            self.assertEqual(len(r["ready"]), 1)
        wide = self.r[("splash-fail", 1400)]["steps"][0]
        self.near(wide["retry"]["right"], wide["cardBox"]["right"], "Try again sits on the right at 1400px")
        narrow = self.r[("splash-fail", 375)]["steps"][0]
        self.near(narrow["retry"]["left"], narrow["cardBox"]["left"], "Try again is full width at 375px")
        self.near(narrow["retry"]["right"], narrow["cardBox"]["right"], "Try again is full width at 375px")
        self.assertGreaterEqual(narrow["retryHeight"], 44 - 0.01)

    def test_reload_keeps_figures_and_swaps_them_at_once(self):
        r = self.r[("splash-reload", 1400)]
        s = {x["label"]: x for x in r["steps"]}
        self.assertFalse(s["unlocked"]["appHidden"])
        self.assertTrue(s["reloading"]["reloadBar"], "a thin Reloading bar over the current figures")
        self.assertFalse(s["reloading"]["appHidden"])
        self.assertFalse(s["reloading"]["splashShown"])
        self.assertFalse(s["reloaded"]["reloadBar"])
        self.assertEqual([x["reload"] for x in r["ready"]], [False, True])
        self.assertEqual(r["reloadFails"], ["po"])
        self.assertFalse(s["reload failed"]["appHidden"], "a failed reload keeps the last figures")
        self.assertEqual(s["reload failed"]["figures"], "figures for 8 files")
        self.assertFalse(s["reload failed"]["reloadBar"])
        self.assertTrue(s["locked"]["appHidden"] and s["locked"]["appInert"])
        self.assertEqual(s["locked"]["heading"], "Could not load Purchase orders")
        self.assert_card_agrees(s["locked"], "po")

    def assert_card_agrees(self, snap, failed_key):
        # The failure card's list and count must agree with its heading (G2 round 1, F1).
        rows = dict(snap["rows"])
        self.assertEqual(rows[failed_key], "Failed")
        loaded = sum(1 for v in rows.values() if v == "Loaded")
        self.assertLess(loaded, 8)
        self.assertEqual(snap["count"], f"{loaded} of 8 loaded")
        self.assertEqual(snap["progress"], [loaded, 8])

    def test_lock_after_a_good_load_marks_the_file_failed(self):
        unlocked, locked = self.r[("splash-lock", 1400)]["steps"]
        self.assertEqual(unlocked["count"], "8 of 8 loaded")
        self.assertEqual(locked["heading"], "Could not load Item list")
        self.assertTrue(locked["appHidden"] and locked["appInert"])
        self.assert_card_agrees(locked, "items")
        self.assertEqual(locked["count"], "7 of 8 loaded")

    def test_try_again_waits_for_the_failed_run_and_stays_within_four_calls(self):
        r = self.r[("splash-retry-now", 1400)]
        waiting, after = r["steps"]
        self.assertEqual(r["activeAtFailure"], 3, "three loads of the failed run were still running")
        self.assertEqual(waiting["heading"], "Loading figures from Google Drive…")
        self.assertEqual(waiting["count"], "0 of 8 loaded")
        self.assertTrue(waiting["appHidden"])
        self.assertLessEqual(r["maxActive"], 4, "never more than 4 Drive calls at once, retries included")
        self.assertFalse(after["splashShown"] or after["appHidden"])
        self.assertEqual(len(r["ready"]), 1)

    def test_splash_marks_a_file_not_used_instead_of_loaded(self):
        # PR 493 G2 L3: the row names what happened, and the count leaves it out of "loaded".
        r = self.r[("splash-unused", 1400)]
        waiting, done = r["steps"]
        self.assertIn(["old", "Not used: see History"], waiting["rows"])
        self.assertIn(["days", "Loading"], waiting["rows"])
        self.assertEqual(waiting["count"], "6 of 8 loaded · 1 not used")
        self.assertTrue(r["ok"])
        self.assertFalse(done["splashShown"] or done["appHidden"], "the page unlocks")
        self.assertEqual(len(r["ready"]), 1)

    def test_splash_has_one_live_region_the_count(self):
        for key in (("splash-ok", 1400), ("splash-fail", 1400)):
            for snap in self.r[key]["steps"]:
                if snap["splashShown"]:
                    self.assertEqual(snap["liveRegions"], ["status//xbt-muted xbt-count"], f"{key} {snap['label']}")

    def test_controls_at_mid_width(self):
        t = self.r[("top", 680)]["top"]
        self.near(t["controls"]["kids"][-1]["rect"]["right"], t["controls"]["box"]["right"], "Reload at the right at 680px")
        self.assertLessEqual(t["viewport"]["scrollWidth"], t["viewport"]["clientWidth"])
        self.assert_focus_follows_screen(t["tabbables"], "top at 680px")


# ------------------------------------------------------------------ Chrome: the calmer page shell (#246)

# The harness's "shell" scenario mounts the slim band with the four page tabs, the controls row per page
# (hidden on Home, the phone chip elsewhere), the footer line and the bubble, around a stand-in main part,
# then walks Home, Sales & margin (changing filters, opening the sheet), Marketplace report and Buying.
SHELL_FRAMES = [("shell", 1280), ("shell", 680), ("shell", 375), ("shell", 360),
                ("shell-dark", 1280), ("shell-dark", 375), ("remount", 1280)]
PHONES = [("shell", 375), ("shell", 360), ("shell-dark", 375)]
WIDE = [("shell", 1280), ("shell", 680), ("shell-dark", 1280)]
SHELLS = PHONES + WIDE
SNAPS = ("home", "sales", "changed", "setByPage", "afterRowReload", "report", "buying", "backHome")
NAVY, WHITE, ON_NAVY_MUTED = "rgb(15, 30, 61)", "rgb(255, 255, 255)", "rgb(201, 210, 227)"
SALES_START = ["All channels", "Jan 2030 (to 21 Jan)", "Same days in Dec"]


class ShellLayout(LayoutAsserts, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            got = run_chrome(build_harness(tmp), tmp, SHELL_FRAMES, "shell")
        cls.r = {(f["scenario"], f["width"]): f["result"] for f in got}

    def s(self, key):
        # A frame that broke in the page fails each test that reads it, with the page's own error.
        res = self.r.get(key)
        if res is None:
            self.fail(f"{key[0]} @ {key[1]}px did not finish")
        if res.get("error"):
            self.fail(f"{key[0]} @ {key[1]}px failed in the page: {res['error'][:400]}")
        return res

    def test_tabs_render_in_the_band_with_aria_current(self):
        for key in SHELLS:
            r = self.s(key)
            home = r["home"]
            self.assertTrue(home["band"]["slim"], f"{key}: the slim band")
            self.assertEqual(home["band"]["wordmark"], "Example Co · Performance Hub")
            self.assertFalse(home["band"]["h1InBand"], "the page's heading is in its main part")
            self.assertEqual([t["id"] for t in home["tabs"]], ["home", "report", "sales", "buying"],
                             "Home, Marketplace report, Sales & margin and Buying, the report a tab like the others")
            for t in home["tabs"]:
                self.assertTrue(t["inBand"] and t["tag"] == "BUTTON", f"{key}: tab {t['id']} is a button inside the band")
                self.assertGreaterEqual(t["rect"]["height"], 44 - 0.01, f"{key}: tab {t['id']} is a 44px target")
                self.assertLessEqual(t["rect"]["bottom"], home["band"]["rect"]["bottom"] + TOL)
            self.assertEqual(len({round(t["rect"]["top"]) for t in home["tabs"]}), 1, f"{key}: the tabs share one row")
            for snap, want in (("home", "home"), ("sales", "sales"), ("report", "report"), ("buying", "buying"), ("backHome", "home")):
                cur = [t["id"] for t in r[snap]["tabs"] if t["current"] == "page"]
                self.assertEqual(cur, [want], f"{key} {snap}: exactly one tab carries aria-current=page")
            colours = {t["id"]: t["color"] for t in home["tabs"]}
            self.assertEqual(colours["home"], WHITE, "the current tab is white on navy")
            self.assertEqual({colours[i] for i in ("sales", "buying", "report")}, {ON_NAVY_MUTED})
            self.assertEqual(r["log"]["tabs"], ["sales", "report", "buying"], "a pressed tab reaches the page's onTab")
            self.assertEqual(r["current"], "home")
            self.assertEqual(r["badCurrent"], "XBT_CONFIG", "an unknown tab is refused")
            self.assertEqual(r["hidden"], ["home", "report", "sales"], f"{key}: a page can take a tab away, never the one that is open")
            self.assertEqual(r["shown"], ["home", "report", "sales", "buying"], f"{key}: and bring it back")

    def test_tabs_show_short_labels_at_phone_width(self):
        for key in SHELLS:
            home = self.s(key)["home"]
            shown = [t["shown"] for t in home["tabs"]]
            if key in PHONES:
                self.assertEqual(shown, ["Home", "Market", "Sales", "Buying"], f"{key}: short labels")
            else:
                self.assertEqual(shown, ["Home", "Marketplace report", "Sales & margin", "Buying"], f"{key}: full labels")
            self.assertEqual([t["name"] for t in home["tabs"]], ["Home", "Marketplace report", "Sales & margin", "Buying"],
                             f"{key}: every tab keeps its full name for screen readers")
            for t in home["tabs"]:
                self.assertLessEqual(t["rect"]["right"], home["viewport"]["clientWidth"] + TOL, f"{key}: {t['id']} fits the screen")

    def test_home_has_no_controls_row(self):
        for key in SHELLS:
            r = self.s(key)
            for snap in ("home", "backHome"):
                h = r[snap]
                self.assertFalse(h["ctlShown"] or h["rowShown"] or h["chipShown"], f"{key} {snap}: no controls row and no chip")
                self.assertNotIn("controls", [t["region"] for t in h["tabbables"]], f"{key} {snap}: nothing to tab to in it")
            self.assertTrue(r["sales"]["ctlShown"], f"{key}: Sales & margin keeps its controls")

    def test_phone_chip_lists_the_same_values_as_the_controls(self):
        for key in PHONES:
            r = self.s(key)
            self.assertEqual(r["sales"]["rowValues"], SALES_START)
            for snap in ("sales", "changed", "setByPage", "report", "buying"):
                v = r[snap]
                self.assertTrue(v["chipShown"] and not v["rowShown"], f"{key} {snap}: one chip in place of the row")
                self.assertEqual(v["chipName"], "Filters: " + " · ".join(v["rowValues"]), f"{key} {snap}: the chip reads the row's values")
                self.near(v["chipRect"]["left"], 16, "the chip spans the page column")
                self.near(v["chipRect"]["right"], key[1] - 16, "the chip spans the page column")
                self.assertGreaterEqual(v["chipRect"]["height"], 44 - 0.01)
            self.assertEqual(r["changed"]["rowValues"], ["Example channel two", "Dec 2029", "All of Dec"], "a change in the row")
            self.assertEqual(r["setByPage"]["rowValues"], ["Example channel two", "Jan 2030 (to 21 Jan)", "All of Dec"], "a value set by the page")
            opened, esc, done = r["sheetOpen"], r["sheetEsc"], r["sheetDone"]
            self.assertTrue(opened["sheetShown"] and opened["rowShown"], f"{key}: the chip opens the same controls in a sheet")
            self.assertEqual(opened["chipExpanded"], "true")
            self.assertTrue(opened["focusInSheet"], "focus moves into the sheet")
            self.near(opened["sheetRect"]["bottom"], opened["viewport"]["innerHeight"], "the sheet sits at the bottom of the screen")
            self.near(opened["sheetRect"]["left"], 0, "full width")
            self.near(opened["sheetRect"]["right"], key[1], "full width")
            for t in r["sheetTargets"]:
                self.assertGreaterEqual(t["height"], 44 - 0.01, f"{key}: sheet target {t['name']!r}")
            for closed, how in ((esc, "Esc"), (done, "Done")):
                self.assertFalse(closed["sheetShown"], f"{key}: {how} closes the sheet")
                self.assertEqual(closed["chipExpanded"], "false")
                self.assertTrue(closed["focused"].startswith("Filters: "), f"{key}: {how} puts focus back on the chip")
        for key in WIDE:
            r = self.s(key)
            for snap in ("sales", "changed"):
                self.assertTrue(r[snap]["rowShown"] and not r[snap]["chipShown"], f"{key} {snap}: the row as usual over 640px")
            self.assertEqual(r["sales"]["rowValues"], SALES_START)
            self.assertNotIn("sheetOpen", r)
            kids = r["sales"]["rowKids"]
            self.assertEqual(kids[-1]["name"], "Reload")
            self.assertTrue(kids[-1]["primary"], "Reload stays last in the row on detail pages")

    def test_reload_reaches_the_same_handler(self):
        for key in SHELLS:
            r = self.s(key)
            self.assertEqual(r["home"]["foot"]["text"], "Read from your Google Drive on 21 Jan, 03:00. Reload")
            # Footer Reload on Home, then Reload in the row (in the open sheet on a phone): one handler, twice.
            self.assertEqual(r["log"]["reloads"], [0, 0], f"{key}: both Reloads reach the page's one handler")
            self.assertFalse(r["afterRowReload"]["sheetShown"], f"{key}: Reload in the sheet closes it, so the reload shows")
            if key in PHONES:
                self.assertGreaterEqual(r["home"]["foot"]["reload"]["height"], 44 - 0.01, "the footer Reload is a 44px target")

    def test_focus_order_is_band_then_main_then_ask(self):
        rank = {"band": 0, "controls": 1, "main": 2, "ask": 3}
        for key in SHELLS:
            r = self.s(key)
            for snap in ("home", "sales", "report"):
                tabs = r[snap]["tabbables"]
                regions = [t["region"] for t in tabs]
                self.assertNotIn("other", regions, f"{key} {snap}")
                order = [rank[x] for x in regions]
                self.assertEqual(order, sorted(order), f"{key} {snap}: band, then controls, then main, then Ask ({regions})")
                self.assertEqual(regions[0], "band")
                self.assertIn("main", regions)
                self.assertEqual((regions[-1], tabs[-1]["name"]), ("ask", "Ask Claude"), f"{key} {snap}: the bubble is last")
                self.assert_focus_follows_screen(tabs, f"{key} {snap}")
                self.assertEqual(r[snap]["breakers"], [], f"{key} {snap}: no reversed flex, CSS order or positive tabindex")

    def test_phone_first_screen_leaves_room_for_the_headline_and_two_numbers(self):
        # On a 375 x 667 phone the band, tabs and footer must leave the Home headline and at least two
        # numbers on the first screen. The main part is a stand-in sized like the Option A mock-up.
        for key in PHONES:
            home = self.s(key)["home"]
            self.assertLessEqual(home["band"]["rect"]["height"], 110, f"{key}: the slim band with its tabs stays short")
            self.assertLessEqual(home["main"]["h1"]["bottom"], 667, f"{key}: the headline is on the first screen")
            self.assertLessEqual(home["main"]["kpis"][1]["bottom"], 667, f"{key}: two numbers are on the first screen")
            self.assertGreater(home["foot"]["rect"]["top"], home["main"]["kpis"][-1]["bottom"], "the footer line comes after the figures")

    def test_slim_band_stays_navy_in_dark_mode(self):
        for key in SHELLS:
            home = self.s(key)["home"]
            self.assertEqual(home["band"]["bg"], NAVY, f"{key}: the band is navy in light and dark")
            self.assertEqual([t["color"] for t in home["tabs"] if t["current"]], [WHITE])

    def test_no_sideways_scroll_and_44px_targets_at_phone_width(self):
        for key in PHONES:
            r = self.s(key)
            for snap in SNAPS + ("sheetOpen",):
                v = r[snap]
                self.assertLessEqual(v["viewport"]["scrollWidth"], v["viewport"]["clientWidth"], f"{key} {snap}: no sideways scroll")
                self.assertEqual(v["overflow"], [], f"{key} {snap}: nothing past the right edge")
                for t in v["targets"]:
                    self.assertGreaterEqual(t["height"], 44 - 0.01, f"{key} {snap}: touch target {t['name']!r}")

    def test_remounting_controls_sends_each_change_once(self):
        # Pages redraw their controls row on each page change; a change must reach only the newest mount.
        r = self.s(("remount", 1280))
        self.assertEqual(r["calls"], [["third", "month", "b"], ["third", "brand", ["b2"]], ["third", "period", "q"]])
        self.assertEqual((r["brand"], r["summary"]), (["b2"], "Example brand two"))
        for key in SHELLS:
            self.assertEqual(self.s(key)["log"]["changes"], [["month", "2029-12"], ["cmp", "full"], ["channel", ["c2"]]], f"{key}")


# The chat (#292 rows 39 and 50, owner 23 Dec 2026): one floating bubble on every page, just beside the page's column,
# opens and closes one window right above it (88% of the page's width; the full width on a phone), with one
# conversation throughout. Frames are real screen sizes.
CHAT_WIDE = [("chat", 1280), ("chat", 1920), ("chat", 768), ("chat-dark", 1280)]
CHAT_PHONES = [("chat", 375), ("chat", 360), ("chat-dark", 375)]
CHATS = CHAT_WIDE + CHAT_PHONES
CHAT_HEIGHTS = {1280: 720, 1920: 1080, 768: 1024, 375: 667, 360: 640}
SHEET_PHONES = [("chat-sheet", 375), ("chat-sheet", 360)]
CLEARS = [("chat-clear", 1280), ("chat-clear", 375)]
# Very short screens (row 40): phones on their side, and laptops at 200% zoom.
SHORTS = {844: 390, 667: 375, 568: 320, 683: 300, 640: 280}
WHY_Q = "Why is example item one low on stock, and what is on order?"


class ChatWindow(LayoutAsserts, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            page = build_harness(tmp)

            def frames(keys):
                return [(n, w, CHAT_HEIGHTS[w]) for n, w in keys]
            # Separate Chromes, side by side: the frame that changes its width needs one of its own (headless
            # Chrome sends a frame only its first width change, and other frames would take the page's focus).
            runs = [("chat", frames(CHATS), ()), ("clear", frames(CLEARS + SHEET_PHONES) + [("chat-page-width", 1280, 720), ("chat-wide-table", 1280, 720), ("chat-wide-table", 375, 667)] + [("chat-short", w, h) for w, h in SHORTS.items()], ()),
                    ("widen", frames([("chat-sheet-widen", 375)]), ()),
                    ("still", frames([("chat", 1280)]), ("--force-prefers-reduced-motion",)),
                    ("moving", frames([("chat", 1280), ("chat", 768)]), ("--force-prefers-no-reduced-motion",))]
            with ThreadPoolExecutor(len(runs)) as pool:
                got = list(pool.map(lambda r: run_chrome(page, tmp, r[1], r[0], r[2], bars=r[0] == "moving"), runs))
        cls.r = {(f["scenario"], f["width"]): f["result"] for run in got[:3] for f in run}
        cls.motion = {"still": got[3][0]["result"], "moving": got[4][0]["result"]}
        cls.bars = [f["result"] for f in got[4]]

    def s(self, key):
        res = self.r.get(key)
        if res is None:
            self.fail(f"{key[0]} @ {key[1]}px did not finish")
        if res.get("error"):
            self.fail(f"{key[0]} @ {key[1]}px failed in the page: {res['error'][:400]}")
        self.assertEqual(res["pageErrors"], [], f"{key}: no errors in the page's event handlers")
        return res

    def test_every_page_has_one_floating_bubble_and_nothing_else(self):
        for key in CHATS:
            pages = self.s(key)["pages"]
            self.assertEqual([p["label"] for p in pages], ["home", "report", "sales", "buying"])
            for p in pages:
                (b,) = p["bubbles"]
                v = p["viewport"]
                self.assertEqual(b["name"], "Ask Claude")
                self.assert_bubble_place(b["rect"], v, f"{key} {p['label']}")
                self.assertFalse(p["open"], "the window starts closed")
                self.assertEqual(p["asks"], 1, f"{key} {p['label']}: one chat on the page")
                self.assertEqual(p["overflow"], [], f"{key} {p['label']}: nothing past the right edge")

    def test_the_window_is_88_percent_of_the_page_above_its_bubble_and_dims_the_rest(self):
        for key in CHATS:
            r = self.s(key)
            o, v = r["opened"], r["opened"]["viewport"]
            self.assertTrue(o["open"], key)
            (b,) = o["bubbles"]
            self.assert_bubble_place(b["rect"], v, f"{key}, open")
            self.assertEqual(o["overBubble"], "bubble", f"{key}: nothing is drawn over it")
            self.assert_window_place(o["rect"], b["rect"], v, f"{key}")
            self.near(o["back"]["width"], v["clientWidth"], f"{key}: the whole page is dimmed")
            self.near(o["back"]["height"], v["innerHeight"], f"{key}: the whole page is dimmed")
            self.assertTrue(0.4 <= float(o["backOpacity"]) < 1, "dimmed, not hidden")
            self.assertEqual(o["overflow"], [], key)
            self.near(o["wrap"]["left"], r["closed"]["wrap"]["left"], f"{key}: the page behind does not jump")
            if key in CHAT_PHONES:
                self.assertEqual(r["points"], {"corner": "chat window", "edge": "dimmed page", "middle": "chat window"})
                for t in o["targets"]:
                    self.assertGreaterEqual(t["height"], 44 - 0.01, f"{key}: touch target {t['name']!r}")
            else:
                self.assertEqual(r["points"], {"corner": "dimmed page", "edge": "dimmed page", "middle": "chat window"})
        self.assertNotEqual(self.s(("chat", 1280))["opened"]["bg"], self.s(("chat-dark", 1280))["opened"]["bg"], "dark follows the page")

    def test_the_bubble_opens_and_closes_the_window_from_one_place(self):
        for key in CHATS:
            r = self.s(key)
            shut, again = r["toggledShut"], r["toggledOpen"]
            self.assertEqual((r["opened"]["expanded"], shut["open"], shut["expanded"]), ("true", False, "false"), key)
            self.assertEqual(shut["focused"], "Ask Claude", f"{key}: focus stays on the bubble")
            self.assertEqual((again["open"], again["expanded"], again["focusOnInput"]), (True, "true", True), key)
            self.assertEqual(shut["bubbles"], again["bubbles"], f"{key}: the bubble never moves")
        for key in CLEARS:
            r = self.s(key)
            self.assertEqual(r["raised"], {"gap": 12, "bottom": 16}, f"{key}: also when it had moved up to keep clear of the page")

    def test_a_page_with_its_own_width_moves_both(self):
        r = self.s(("chat-page-width", 1280))
        (b,) = r["opened"]["bubbles"]
        self.assertEqual(r["closed"]["bubbles"], [b])
        self.assert_bubble_place(b["rect"], r["opened"]["viewport"], "a 900px page", page=900)
        self.assert_window_place(r["opened"]["rect"], b["rect"], r["opened"]["viewport"], "a 900px page", page=900)
        self.near(b["rect"]["left"] - r["opened"]["wrap"]["right"], 12, "just outside its column")

    def test_a_very_short_screen_keeps_the_status_line_the_typing_box_and_send(self):
        for w, h in SHORTS.items():
            for x in self.s(("chat-short", w))["short"]:
                where = f"{w}x{h}, {x['label']}"
                self.assertEqual(x["viewport"]["innerHeight"], h)
                self.assert_window_place(x["window"], x["bubble"], x["viewport"], where)
                floor = x["window"]["bottom"] + 0.5
                for part in ("new", "close", "input", "send", "statusText", *(["reason"] if x["reason"] else [])):
                    self.assertIsNotNone(x[part], f"{where}: {part} is shown")
                    self.assertGreaterEqual(x[part]["top"], x["window"]["top"] - 0.5, f"{where}: {part}")
                    self.assertLessEqual(x[part]["bottom"], floor, f"{where}: {part} is on the screen")
                self.assertGreaterEqual(x["input"]["height"], 44 - 0.01, where)
                self.assertGreaterEqual(x["send"]["height"], 44 - 0.01, where)
                over = x["starters"]["rect"] if x["starters"] else x["log"]
                self.assertLessEqual(over["bottom"], x["input"]["top"] + 0.5, f"{where}: nothing over the typing box")
                self.assertGreaterEqual(over["top"], x["close"]["bottom"] - 0.5, f"{where}: nor over the heading row")
                if x["starters"]:
                    self.assertLessEqual(x["starters"]["sideways"], 0, f"{where}: they scroll down, never sideways")
                    self.assertTrue(not x["starters"]["scrolls"] or x["starters"]["can"] == "auto", f"{where}: cut starter questions scroll")
            first, _, answer = self.s(("chat-short", w))["short"]
            self.assertGreaterEqual(first["starters"]["rect"]["height"], 40, f"{w}x{h}: a starter question can be read")
            self.assertGreaterEqual(answer["log"]["bottom"] - answer["log"]["top"], 40, f"{w}x{h}: and so can an answer")

    def test_a_question_and_its_answer_in_turn_with_a_clear_working_state(self):
        for key in CHATS:
            r = self.s(key)
            w = r["working"]
            self.assertEqual(w["messages"], [["you", WHY_Q], ["claude", "◌Thinking…"]], key)
            self.assertTrue(w["stopShown"] and not w["sendShown"], f"{key}: Stop in place of Send")
            self.assertEqual((w["status"], w["logBusy"], w["input"]), ("Thinking…", "true", ""), key)
            self.assertEqual(w["focused"], "Stop", f"{key}: focus stays on the button's place, never lost to the page")
            you, claude = w["msgRects"]
            self.assertGreater(you["left"], claude["left"], f"{key}: the viewer's messages on the right")
            self.assertLessEqual(you["bottom"], claude["top"], key)
            self.assertEqual(r["elsewhere"]["logBusy"], "false", f"{key}: a finished answer is read out once")
            self.assertEqual(r["stops"], 1, f"{key}: Stop reaches the page")

    def test_the_conversation_and_draft_stay_across_closing_and_pages(self):
        for key in CHATS:
            r = self.s(key)
            closed, again = r["backClosed"], r["elsewhere"]
            self.assertFalse(closed["open"], f"{key}: a click on the dimmed page closes it")
            self.assertEqual(closed["focused"], "Ask Claude why", f"{key}: focus goes back to what opened it")
            self.assertEqual(again["messages"], [["you", WHY_Q], ["claude", "Example answer 1"]], f"{key}: answered while closed")
            self.assertEqual(again["input"], "next draft", key)
            self.assertTrue(r["stillOpen"], f"{key}: clicks inside and drags out of it never close it")
            self.assertEqual((r["closed"]["open"], r["closed"]["focused"]), (False, "Ask Claude"), f"{key}: the X closes it, back to the bubble")

    def test_ask_why_opens_the_same_window_unsent_and_keeps_a_draft(self):
        for key in CHATS:
            r = self.s(key)
            why = r["why"]
            self.assertTrue(why["open"] and why["focusOnInput"], key)
            self.assertEqual((why["input"], why["sent"], why["messages"]), (WHY_Q, 0, []), f"{key}: filled in, not sent")
            self.assertFalse(r["whyClosed"]["open"], f"{key}: Esc closes it")
            self.assertEqual(r["whyClosed"]["focused"], "Ask Claude why", f"{key}: focus goes back to what opened it")
            self.assertEqual(r["why3"], "My own draft\nThird example question", f"{key}: a typed draft stays")
            self.assertEqual(r["why4"], "My own draft\nFourth example question", f"{key}: only the question is swapped")
            self.assertEqual(r["whyFull"], {"kept": True, "reason": "There is no room for that question. Send or shorten what you typed, then try again."})
            self.assertEqual(r["starter"], {"input": "My own draft\nCompare <brand> by size", "picked": "<brand>"}, f"{key}: starters keep it too")
            self.assertEqual(r["sent"][0], WHY_Q, f"{key}: Send is the one way it leaves")

    def test_the_typing_box_stays_put_and_new_text_comes_into_view(self):
        for key in CHATS:
            r = self.s(key)
            long = r["long"]
            before, after = long["box"]
            self.near(before["top"], after["top"], f"{key}: the typing box does not move")
            self.assertGreaterEqual(after["top"], long["log"]["bottom"] - TOL, f"{key}: under the conversation, never over it")
            self.assertGreater(after["bottom"], r["opened"]["rect"]["bottom"] - 190, f"{key}: at the bottom of the window")
            self.assertGreater(long["log"]["bottom"] - long["log"]["top"], 0.4 * r["opened"]["rect"]["height"], f"{key}: the conversation gets the room")
            self.assertTrue(long["atEnd"], f"{key}: streamed text is scrolled into view")
            self.assertEqual(long["readingUp"], 0, f"{key}: a viewer reading further up is not pulled down")
            self.assertTrue(long["afterSend"], f"{key}: a new question is")
            self.assertTrue(long["afterReopen"], f"{key}: text that came while it was closed is in view")

    def test_new_chat_empties_the_conversation_and_keeps_the_draft(self):
        for key in CHATS:
            r = self.s(key)
            self.assertEqual((r["fresh"]["messages"], r["fresh"]["input"], r["newChats"]), ([], "kept draft", 1), key)

    def test_try_again_after_an_error(self):
        q1 = "a question that fails"
        for key in CHATS:
            r = self.s(key)
            self.assertEqual(r["failed"]["retries"], ["on"], f"{key}: an answer that failed offers Try again")
            self.assertEqual(r["failed"]["messages"][0], ["you", q1])
            refused = r["retryRefused"]
            self.assertEqual((len(refused["messages"]), refused["retries"]), (2, ["on"]), f"{key}: a page that refuses loses nothing")
            again = r["retrying"]
            self.assertEqual(again["messages"], [["you", q1], ["claude", "◌Thinking…"]], f"{key}: asked again in place, not twice")
            self.assertEqual(again["input"], "half typed", f"{key}: what was being typed stays")
            self.assertEqual(again["focused"], "Stop", f"{key}: focus is not lost with the button")
            self.assertEqual((r["partial"]["messages"][1], r["partial"]["retries"]), (["claude", "Partial example"], ["on"]), key)
            self.assertEqual((r["retried"]["messages"], r["retried"]["retries"]), ([["you", q1], ["claude", "Example answer 2"]], []), key)
            self.assertEqual(r["noRetry"]["retries"], [], f"{key}: none where the page says it cannot help")
            self.assertEqual(r["movedOn"]["retries"], [], f"{key}: none on an earlier failure")
            self.assertEqual(r["sent"].count(q1), 3, f"{key}: once typed, twice retried")

    def test_keyboard_focus_stays_inside_the_window(self):
        for key in CHATS:
            r = self.s(key)
            self.assertEqual((r["tabFromWindow"], r["shiftTabFromPage"]), ("New chat", "Ask Claude"), f"{key}: round the window and its bubble")

    def test_tab_goes_on_past_a_table_wider_than_the_window(self):
        # #292, review of 23 Dec 2026: Tab went from such a table back to New chat, never to the typing box.
        browser = {"on": True, "taken": False, "focused": "same"}
        for w in (1280, 375):
            r = self.s(("chat-wide-table", w))
            self.assertTrue(r["wide"]["scrolls"], w)
            self.assertEqual((r["wide"]["tab"], r["wide"]["shiftTab"]), (browser, browser), f"{w}: the browser's own Tab goes on from the table")
            self.assertEqual((r["wide"]["last"], r["wide"]["first"]), ({"on": True, "taken": True, "focused": "New chat"}, {"on": True, "taken": True, "focused": "Ask Claude"}), f"{w}: still round at both ends")
            self.assertEqual(r["off"], {"disabled": True, "on": True, "taken": True, "focused": "Ask Claude"},
                             f"{w}: Shift+Tab from a first control that just went off stays in the window")

    def test_the_bubble_never_covers_a_last_row_or_an_export_button(self):
        for key in CLEARS:
            r = self.s(key)
            tried = {x["el"] for x in r["clear"] if x["centred"]}
            self.assertEqual(tried, {"last row", "export"}, f"{key}: both were really brought to the bubble's place")
            for x in r["clear"]:
                self.assertFalse(x["hit"], f"{key}: {x['el']} at {x['offset']}px is under the bubble")
                self.assertTrue(x["onScreen"], f"{key}: the bubble stays on screen")
            end = r["endOfPage"]
            self.assertTrue(end["scrolled"])
            self.assertFalse(end["hit"] or end["hitFoot"], f"{key}: the end of the page is clear")
            self.assertEqual((end["home"], r["rest"]), (16, 16), f"{key}: it goes back to its own place")
            self.assertFalse(r["redraw"], f"{key}: also when the page redraws under it")

    def test_motion_follows_the_viewers_setting(self):
        for name, moves in (("still", False), ("moving", True)):
            r = self.motion[name]
            self.assertFalse(r.get("error"), r.get("error"))
            self.assertEqual(r["opened"]["animation"] != "none", moves, name)
            self.assertEqual(any(float(t.strip().rstrip("s")) for t in r["closed"]["fabMoves"].split(",")), moves, name)
            self.assertEqual(r["opened"]["fabMoves"], "0s", f"{name}: under the open window the bubble is in its place at once")

    def test_no_chat_text_is_kept_in_the_browser(self):
        for key in CHATS:
            kept = self.s(key)["kept"]
            self.assertEqual((kept["local"], kept["session"], kept["cookies"], kept["state"], kept["databases"]), ({}, {}, [], None, []), key)

    def test_the_chat_does_not_print(self):
        for key in CHATS:
            for name in ("printed", "printedClosed"):
                got = self.s(key)[name]
                self.assertGreater(got.pop("rules"), 0, "the print rules were found")
                self.assertEqual(got, {"page": True, "bubble": False, "chat": False, "back": False}, f"{key}: {name}")

    def test_the_page_behind_does_not_move_when_its_scroll_bar_goes(self):
        # On a page wider than its column and on one narrower, where the bar takes room from the page itself.
        for r in self.bars:
            self.assertFalse(r.get("error"), r.get("error"))
            opened, closed, shut = r["opened"], r["closed"], r["toggledShut"]
            self.assertGreater(closed["scrollBar"], 0, "this run shows scroll bars")
            self.assertEqual(opened["scrollBar"], 0, "open, the page behind has none")
            self.assertEqual(opened["pageRight"], closed["pageRight"])
            self.assertEqual(opened["back"]["right"], opened["viewport"]["innerWidth"], "the dimming covers the bar's room")
            self.assertGreater(shut["scrollBar"], 0)
            self.assertEqual(opened["bubbles"], shut["bubbles"], "nor does the bubble")
            # The window is measured on the page's own room, without the bar's.
            room = dict(opened["viewport"], clientWidth=shut["viewport"]["clientWidth"])
            self.assert_window_place(opened["rect"], opened["bubbles"][0]["rect"], room, "with a scroll bar")

    def test_splash_hides_the_bubble_until_every_file_has_loaded(self):
        for key in CHATS:
            r = self.s(key)
            self.assertEqual((r["locked"], r["unlocked"]), (0, 1), key)

    # ---- The phone filter sheet (#246 slice 1), with the #467 review's LATER items L1 and L2.
    def test_open_sheet_is_a_modal_dialog_for_screen_readers(self):
        for key in SHEET_PHONES:
            r = self.s(key)
            opened, closed = r["sheet"]["state"], r["sheetClosed"]
            self.assertEqual((opened["role"], opened["modal"]), ("dialog", "true"), f"{key}: open, it is a modal dialog")
            self.assertEqual(opened["labelledBy"], "i-sheetHead", "named by its Filters heading")
            self.assertEqual((closed["role"], closed["modal"]), ("group", None), f"{key}: closed, a plain group again")
            self.assertTrue(closed["focusOnChip"])

    def test_tab_and_shift_tab_wrap_inside_the_open_sheet(self):
        for key in SHEET_PHONES:
            sh = self.s(key)["sheet"]
            self.assertTrue(sh["tabFromLast"]["isFirst"], f"{key}: Tab on the last control goes to the first ({sh['tabFromLast']})")
            self.assertTrue(sh["shiftTabFromFirst"]["isLast"], f"{key}: Shift+Tab on the first goes to the last ({sh['shiftTabFromFirst']})")

    def test_sheet_covers_the_bubble_and_the_chat_window_covers_the_sheet(self):
        for key in SHEET_PHONES:
            sh = self.s(key)["sheet"]
            self.assertIn(sh["overBubble"], ("sheet", "sheet backdrop"), f"{key}: the open sheet is above the bubble")
            self.assertEqual(sh["overPage"], "sheet backdrop", f"{key}: the backdrop covers the page")
            self.assertEqual(sh["askOverSheet"], "chat window", f"{key}: the chat opened over the sheet is on top")
            self.assertTrue(sh["afterAskClose"]["open"], f"{key}: closing the chat leaves the sheet open")

    def test_widening_past_640px_closes_the_sheet_without_holding_esc(self):
        r = self.s(("chat-sheet-widen", 375))
        self.assertTrue(r["before"]["open"] and r["before"]["focused"] == "Done", r["before"])
        w = r["widened"]
        self.assertIsNotNone(w, "the frame's width change reached the page")
        self.assertEqual(w["width"], 1280, "the frame widened")
        self.assertFalse(w["open"], "the sheet closed")
        self.assertEqual((w["role"], w["modal"], w["chipExpanded"]), ("group", None, "false"))
        self.assertFalse(w["focusOnChip"], "focus does not go to the chip, which is not shown over 640px")
        self.assertTrue(w["focusVisible"] and w["focusInRow"], f"focus is on a control in the row: {w['focused']!r}")
        self.assertFalse(w["escHeld"], "Esc is no longer taken by a closed sheet")


class CssFallbacks(unittest.TestCase):
    def test_hidden_row_rule_does_not_depend_on_has(self):
        # A browser without :has() drops a whole selector list it cannot read (#467 review L4), so
        # .xbt-ctl[hidden] must stand in a rule of its own, and every :has() rule must hold one selector.
        css = re.sub(r"/\*.*?\*/", "", CSS.read_text(encoding="utf-8"), flags=re.S)
        rules = [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]
        alone = [b for sel, b in rules if sel == ".xbt-ctl[hidden]"]
        self.assertEqual(len(alone), 1, "one rule with only .xbt-ctl[hidden]")
        self.assertIn("display: none", alone[0])
        for sel, _ in rules:
            if ":has(" in sel:
                # Only commas outside brackets split a selector list (":has(p, table)" is one selector).
                depth, top_level = 0, 0
                for ch in sel:
                    depth += {"(": 1, ")": -1}.get(ch, 0)
                    top_level += ch == "," and depth == 0
                self.assertEqual(top_level, 0, f"a :has() rule shares its selector list: {sel}")


if __name__ == "__main__":
    unittest.main()
