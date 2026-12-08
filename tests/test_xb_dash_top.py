"""Offline tests for the shared dashboard top section (dashboards/shared/xb_dash_top.js and .css).

Two real paths, fake data only:

- Node runs the module's pure parts (HTML builders, the Ask state table, the preload runner with
  hand-driven loads and a fake clock).
- Headless Chrome loads tests/fixtures/xb_dash_top_harness.html after scripts/dashboard_embed.py has
  inlined the real CSS and JS into it (the same way the private pages are built), inside iframes of
  exactly 1400px and 375px, and measures the layout: controls on the right with the main action
  last, text on the left, stacking and 44px targets at phone width, no sideways scroll, focus order
  equal to visual order, and the splash's success, slow-load and failure behaviour.

No Google Drive, Claude or network access. A missing Node or Chrome fails the tests (set XB_CHROME
to the browser path if it is not in a standard place).
"""

import html as htmllib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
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
    else if (c.fn === 'status') out.push(T.statusLine(T.DEFAULT_MODELS, T.DEFAULT_EFFORTS, c.pick));
    else if (c.fn === 'preloadConfig') out.push(await tryCall(() => T.runPreload(c.files === 'dup'
        ? [{ key: 'a', label: 'A', load: () => 1 }, { key: 'a', label: 'B', load: () => 1 }]
        : c.files === 'empty' ? [] : [{ key: 'a', label: '', load: () => 1 }])));
    else if (c.fn === 'consts') out.push({ q: T.Q_MAX, starters: T.MAX_STARTERS, slow: T.SLOW_AFTER_MS, conc: T.CONCURRENCY, timeout: T.FILE_TIMEOUT_MS });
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
        self.assertEqual(c, {"q": 8000, "starters": 3, "slow": 15000, "conc": 4, "timeout": 120000})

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
        order = [html.index(s) for s in ('data-xbt="status"', 'data-xbt="model"', 'data-xbt="effort"', 'data-xbt="new"',
                                          'data-xbt="send"', 'data-xbt="stop"')]
        self.assertEqual(order, sorted(order), "chat bar DOM order must be status, Model, Reasoning, New chat, Send, Stop")
        self.assertIn('<option value="high" selected>High</option>', html)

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
        self.assertEqual(waiting["reason"], "Send is off until this page's figures have loaded.")
        self.assertFalse(ready["sendDisabled"])
        self.assertEqual(ready["reason"], "")
        self.assertTrue(busy["sendHidden"] and not busy["stopHidden"] and busy["pickersDisabled"] and busy["newDisabled"])
        self.assertTrue(stale["sendDisabled"])
        self.assertEqual(stale["reason"], "The last read failed, so the chat is off until Reload reads it again.")
        self.assertEqual(err["reason"], "Too long. Reference: XB-1")
        self.assertTrue(err["reasonIsError"])
        self.assertFalse(err["sendDisabled"])
        self.assertFalse(stale_busy["stopHidden"], "Stop stays reachable while an answer streams")

    def test_status_line(self):
        a, b = run_node([{"fn": "status", "pick": {"model": "opus", "effort": "high"}},
                         {"fn": "status", "pick": {"model": "haiku", "effort": "low"}}])
        self.assertEqual(a, "Opus 5.5 · High reasoning · uses your Claude usage")
        self.assertEqual(b, "Haiku 5.5 · Low reasoning · uses your Claude usage · Haiku may ignore the reasoning level.")


class PreloadRunner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ok, cls.slow, cls.fail, cls.sync, cls.timeout, cls.drained = run_node(
            [{"fn": "preload", "name": n} for n in ("ok", "slow", "fail", "sync-throw", "timeout", "drained")])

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

    def test_bad_file_lists_are_refused(self):
        dup, empty, nolabel = run_node([{"fn": "preloadConfig", "files": f} for f in ("dup", "empty", "nolabel")])
        for r in (dup, empty, nolabel):
            self.assertEqual(r.get("error"), "XBT_CONFIG")


# ------------------------------------------------------------------ Chrome: layout and DOM behaviour

FRAMES = [
    ("top", 1400), ("top", 375), ("top-dark", 1400), ("ask-states", 1400),
    ("splash-ok", 1400), ("splash-slow", 1400), ("splash-fail", 1400), ("splash-fail", 375), ("splash-reload", 1400),
    ("top", 680), ("splash-lock", 1400), ("splash-retry-now", 1400),
]

RUNNER = """<!doctype html><meta charset="utf-8"><body style="margin:0"><pre id="out">pending</pre><script>
var PAGE = %s, FRAMES = %s, frames = [];
FRAMES.forEach(function (f) {
  var el = document.createElement("iframe");
  el.name = f[0];
  el.style.cssText = "display:block;border:0;width:" + f[1] + "px;height:2400px";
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


def run_chrome(page_html, tmp):
    runner = Path(tmp) / "runner.html"
    runner.write_text(RUNNER % (json.dumps(page_html).replace("</", "<\\/"), json.dumps(FRAMES)), encoding="utf-8")
    cmd = [find_chrome(), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", "--hide-scrollbars", "--user-data-dir=" + str(Path(tmp) / "profile"),
           "--window-size=1500,1200", "--virtual-time-budget=30000", "--dump-dom", runner.as_uri()]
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


class BrowserLayout(unittest.TestCase):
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

    # ---- helpers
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
        dark = self.r[("top-dark", 1400)]["top"]
        self.assertEqual(dark["band"]["bg"], "rgb(15, 30, 61)")
        self.assertNotEqual(dark["ask"]["bg"], self.r[("top", 1400)]["top"]["ask"]["bg"], "the panel follows the dark tokens")

    # ---- 1400px: controls right, text left
    def test_desktop_controls_are_right_aligned_with_the_main_action_last(self):
        t = self.r[("top", 1400)]["top"]
        rows = {
            "page filters": (t["controls"]["box"], t["controls"]["kids"]),
            "starter questions": (t["starters"]["box"], t["starters"]["kids"]),
            "chat bar": (t["bar"]["box"], t["bar"]["kids"]),
        }
        for label, (box, kids) in rows.items():
            self.assertTrue(kids, label)
            self.near(kids[-1]["rect"]["right"], box["right"], f"{label}: last control ends at the row's right edge")
            self.assertGreater(kids[0]["rect"]["left"], box["left"] + 200, f"{label}: controls are not on the left")
            # Controls of different heights share one row, aligned on their bottom edge.
            bottoms = {round(k["rect"]["bottom"]) for k in kids}
            self.assertEqual(len(bottoms), 1, f"{label}: one row at 1400px")
        self.assertEqual(t["controls"]["kids"][-1]["name"], "Reload")
        self.assertTrue(t["controls"]["kids"][-1]["primary"])
        self.assertEqual([k["name"] for k in t["bar"]["kids"]][-2:], ["New chat", "Send"])
        self.assertEqual(len(t["starters"]["kids"]), 3, "at most 3 starter questions")

    def test_desktop_text_stays_left(self):
        t = self.r[("top", 1400)]["top"]
        left = t["ask"]["box"]["left"]
        for key in ("h2", "subline", "inputLabel", "textarea"):
            self.near(t["ask"][key]["left"], left, f"{key} starts at the panel's left edge")
        self.near(t["bar"]["status"]["left"], t["bar"]["box"]["left"], "status line starts at the left")
        self.assertIn("Opus 5.5 · High reasoning · uses your Claude usage", t["bar"]["statusText"])
        for f in t["bar"]["fieldLabels"]:
            self.near(f["label"]["left"], f["select"]["left"], "dropdown label sits directly above its dropdown")
            self.assertLessEqual(f["label"]["bottom"], f["select"]["top"] + TOL)

    # ---- 375px: stacked, full width, 44px, no sideways scroll
    def test_phone_stacks_controls_full_width_with_44px_targets(self):
        t = self.r[("top", 375)]["top"]
        self.assertLessEqual(t["viewport"]["scrollWidth"], t["viewport"]["clientWidth"], "no horizontal scroll at 375px")
        self.assertEqual(t["viewport"]["clientWidth"], 375)
        for label, part in (("page filters", t["controls"]), ("starter questions", t["starters"])):
            box = part["box"]
            for k in part["kids"]:
                self.near(k["rect"]["left"], box["left"], f"{label}: {k['name']} starts at the left edge")
                self.near(k["rect"]["right"], box["right"], f"{label}: {k['name']} reaches the right edge")
            tops = [k["rect"]["top"] for k in part["kids"]]
            self.assertEqual(tops, sorted(tops), f"{label}: stacked top to bottom in DOM order")
        self.assertEqual(t["controls"]["kids"][-1]["name"], "Reload", "Reload is at the bottom")
        for k in t["starters"]["kids"]:
            self.assertIn(k["align"], ("left", "start"), "starter text stays left inside the full-width button")
        kids = {k["name"]: k["rect"] for k in t["bar"]["kids"]}
        bar = t["bar"]["box"]
        for f in t["bar"]["fieldLabels"]:
            self.near(f["select"]["left"], bar["left"], "dropdown is full width")
            self.near(f["select"]["right"], bar["right"], "dropdown is full width")
        self.near(kids["New chat"]["top"], kids["Send"]["top"], "New chat and Send share a row")
        self.near(kids["New chat"]["left"], bar["left"], "New chat on the left of the pair")
        self.near(kids["Send"]["right"], bar["right"], "Send last, on the right")
        for target in t["targets"]:
            self.assertGreaterEqual(target["height"], 44 - 0.01, f"touch target {target['name']!r} at 375px")
        self.assertGreaterEqual(t["band"]["meta"]["top"], t["band"]["title"]["bottom"] - TOL)

    # ---- focus order
    def test_focus_order_equals_visual_order(self):
        for w in (1400, 375):
            t = self.r[("top", w)]["top"]
            self.assertEqual(t["breakers"], [], f"no reversed flex, CSS order or positive tabindex at {w}px")
            self.assert_focus_follows_screen(t["tabbables"], f"top at {w}px")
            names = [x["name"] for x in t["tabbables"]]
            self.assertLess(names.index("Reload"), names.index("Model"))
            self.assertLess(names.index("New chat"), names.index("Send"))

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
        self.assertTrue(s["busy"]["modelDisabled"] and s["busy"]["newDisabled"])
        self.assertEqual(s["busy"]["status"], "Thinking…")
        self.assertEqual(r["calls"]["stop"], 1)
        self.assertEqual(r["userHtml"], "first question &lt;b&gt;not bold&lt;/b&gt;", "user text is never HTML")
        self.assertTrue(s["answered"]["sendShown"] and not s["answered"]["stopShown"])
        self.assertEqual(s["answered"]["messages"], 2)
        self.assertEqual(s["error"]["reason"], "The question was too long for the model. Reference: XB-ABC12-3D4")
        self.assertTrue(s["error"]["reasonError"])
        self.assertTrue(s["stale"]["sendDisabled"])
        self.assertEqual(s["stale"]["reason"], "The last read failed, so the chat is off until Reload reads it again.")
        self.assertIn("Haiku 5.5 · High reasoning", s["haiku picked"]["status"])
        self.assertEqual(json.loads(r["stored"]), {"model": "haiku", "effort": "high"})
        self.assertEqual(r["calls"]["picks"], [{"model": "haiku", "effort": "high"}])
        self.assertEqual(r["reloadedPick"], {"model": "haiku", "effort": "high"}, "the choice is read back on the next mount")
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

    def test_splash_has_one_live_region_the_count(self):
        for key in (("splash-ok", 1400), ("splash-fail", 1400)):
            for snap in self.r[key]["steps"]:
                if snap["splashShown"]:
                    self.assertEqual(snap["liveRegions"], ["status//xbt-muted xbt-count"], f"{key} {snap['label']}")

    def test_mid_width_chat_bar_keeps_controls_right(self):
        # About 680px wide the bar wraps; the controls must still sit at the right, Send last.
        t = self.r[("top", 680)]["top"]
        bar = t["bar"]
        self.assertGreaterEqual(bar["kids"][0]["rect"]["top"], bar["status"]["bottom"] - TOL, "the bar wraps at 680px")
        self.near(bar["kids"][-1]["rect"]["right"], bar["box"]["right"], "Send ends at the bar's right edge")
        self.assertGreater(bar["kids"][0]["rect"]["left"], bar["box"]["left"] + 50, "controls are not on the left")
        self.assertEqual(bar["kids"][-1]["name"], "Send")
        self.near(t["controls"]["kids"][-1]["rect"]["right"], t["controls"]["box"]["right"], "Reload at the right")
        self.assertLessEqual(t["viewport"]["scrollWidth"], t["viewport"]["clientWidth"])
        self.assert_focus_follows_screen(t["tabbables"], "top at 680px")


if __name__ == "__main__":
    unittest.main()
