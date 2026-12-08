"""Offline tests for the shared Ask Claude engine (#246 XB Performance Hub, lane L2).

The engine lives in dashboards/shared/xb_ask.js; the private dashboard pages embed it unchanged. Node runs
the real module here over fake data only:

- three fake pages (the Hub, the stock dashboard and the AR/AP tracker) with fake views and fake tools,
  built from FAKE below (fake brand, item and party names; fake numbers);
- a fake Claude: a scripted `sample` that records what the page sent, calls the page's real tools through
  the engine's wrappers, and writes its answer from a template filled with the tool results it got back,
  so a "good" answer's figures really come from the tools. "Bad" answers hard-code figures or shapes the
  owner ruled out (8 Dec 2026), and the engine's answer check must catch them;
- the fake rules file tests/fixtures/xb_ask_rules.fake.md (the real rules text is private).

T1-T12 follow the G0 test plan as amended by the owner's rulings of 8 Dec 2026: drafts with cost and
margin are allowed for anyone and never sent (T4, T5), forecasts and suggested splits are allowed on the
Hub and not on the stock page (T2, T7), answer first with no "What I can't do" section (T1), and every
figure must come from the data (H1-H3, P1-P8).

The real private rules file is linted too when XB_ASK_RULES_FILE points at it (local runs only; CI has
no private files, and the test says so when it skips).

No Google Drive, Claude, AutoCount or network access. A missing Node runtime fails the tests.
"""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "dashboards" / "shared" / "xb_ask.js"
FAKE_RULES = ROOT / "tests" / "fixtures" / "xb_ask_rules.fake.md"

# ---- Fake page data. Every number here is made up.
FAKE = {
    "hub": {
        "views": {
            "home": {"label": "Home", "source": "fake margin feed", "data": {"period": "2026-11-01 to 2026-11-30", "sales_sgd": 48210.55, "margin_pct": 38.4, "channel": "marketplace"}},
            "sales": {"label": "Sales & margin", "source": "fake margin feed", "data": {"period": "2026-11-01 to 2026-11-30", "brands": [
                {"brand": "NORTHFAKE", "net_sale_sgd": 12400.0, "cost_sgd": 7130.0, "margin_pct": 42.5},
                {"brand": "PEAKFAKE", "net_sale_sgd": 9800.0, "cost_sgd": 6370.0, "margin_pct": 35.0}]}},
            "top": {"label": "Top sellers", "source": "fake item days", "data": {"period": "2026-08-01 to 2026-12-07", "rows": [{"style": "FAKE TEE", "units": 412}]}},
            "items": {"label": "Items and brands", "source": "fake margin feed", "data": {"period": "2026-11-01 to 2026-11-30", "items": [{"item_code": "FK-1001", "units": 37}]}},
            "orders": {"label": "Order drill-down", "source": "fake margin feed", "data": {"period": "2026-11-01 to 2026-11-30", "orders_tab": "The orders and documents on this tab are not sent to Claude.", "month_orders": 1204}},
            "stores": {"label": "Stores", "source": "fake margin feed", "data": {"period": "2026-11-01 to 2026-11-30", "store_sales_sgd": {"MG": 15320.4, "JBM": 8810.2}}},
            "buying": {"label": "Buying", "source": "fake item days", "data": {"period": "2026-08-01 to 2026-12-07", "styles": 88}},
            "issues": {"label": "Data checks", "source": "fake margin feed", "data": {"period": "2026-11-01 to 2026-11-30", "no_fee_orders": 3}},
        },
        "tools": {
            "season_history": {"source": "fake AC1 history; fake item days", "data": {"period": "23SS to 26FW so far", "seasons": [
                {"season": "25FW", "source": "AC1", "rows": [{"size": "S", "units": 140}, {"size": "M", "units": 210}, {"size": "L", "units": 250}]},
                {"season": "26FW", "source": "AC2", "rows": [{"size": "S", "units": 95}, {"size": "M", "units": 150}, {"size": "L", "units": 175}]}]}},
            "sales_clear_speed": {"source": "fake item days; fake stock state", "data": {"period": {"from": "2026-08-01", "to": "2026-12-07"}, "rows": [
                {"style": "FAKE BASE TOP", "units": 5, "days_in_stock": 2, "speed": 2.5, "days_out": 31, "lost_demand": True},
                {"style": "FAKE TEE", "units": 412, "days_in_stock": 120, "speed": 3.4, "days_out": 0, "lost_demand": False}]}},
            "open_po_by_size": {"source": "fake purchasing", "data": {"as_of": "8 Dec 2026 19:00", "rows": [{"size": "S", "open": 60}, {"size": "M", "open": 90}, {"size": "L", "open": 70}], "open_total": 220}},
            "size_split": {"source": "fake AC1 history; fake item days", "data": {"period": "last 3 complete seasons", "method": "weighted share, weights 3:2:1", "split": [
                {"size": "S", "pct": 22.0}, {"size": "M", "pct": 36.0}, {"size": "L", "pct": 42.0}]}},
            "sales_by_attribute": {"source": "fake item days", "data": {"period": {"from": "2026-08-01", "to": "2026-12-07"}, "rows": [{"brand": "NORTHFAKE", "units": 640}], "totals": {"units": 640}}},
        },
    },
    "stock": {
        "views": {
            "overview": {"label": "Overview", "source": "fake stock feed", "data": {"as_of": "8 Dec 2026 19:00", "units_on_hand": 15022}},
            "buying": {"label": "Buying", "source": "fake movement file", "data": {"period": "2026-07-03 to 2026-12-07", "size_units_out": [{"size": "M", "net_units_out": 511}, {"size": "L", "net_units_out": 586}]}},
            "purchasing": {"label": "Purchasing", "source": "fake purchasing", "data": {"as_of": "8 Dec 2026 19:00", "open_po_units": 2186}},
        },
        "tools": {
            "season_summary": {"source": "fake movement file; fake AC1 history", "data": {"period": "25FW to 26FW so far", "seasons": [{"season": "25FW", "units_out": 836}, {"season": "26FW", "units_out": 401}]}},
        },
    },
    "arap": {
        "views": {
            "money_in": {"label": "Money in", "source": "fake AR/AP feed", "data": {"as_of": "8 Dec 2026 07:00", "overdue": [{"party": "Fake Customer Pte Ltd", "amount_sgd": 1250.0, "days_overdue": 34}]}},
            "money_out": {"label": "Money out", "source": "fake AR/AP feed", "data": {"as_of": "8 Dec 2026 07:00", "due_this_week": [
                {"party": "Fake Supplier A", "amount_sgd": 3200.0}, {"party": "Fake Supplier B", "amount_sgd": 1475.5}]}},
        },
        "tools": {},
    },
}

# A fake message in the shape of the boss's real question (G0 plan T1); names and brand are made up.
BOSS = ("reply this: get the buyer to study NORTHFAKE men's sizing, the XS-S-M-L-XL sales ratio, and apply it to the forecast "
        "instead of a fixed ratio each season; recent online sales showed we under-ordered NORTHFAKE base layers; did we "
        "learn from that for this order?")

# Node driver: reads {module, rulesDoc, fake, scenarios} on stdin, answers one result per scenario.
DRIVER = r"""
const A = require(process.argv[1]);
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', async () => {
  const job = JSON.parse(input);
  const blocks = A.parseRulesDoc(job.rulesDoc);
  const out = [];
  for (const s of job.scenarios) {
    try { out.push(await run(s, job, blocks)); }
    catch (e) { out.push({ error: String(e && e.code || ''), message: String(e && e.message) }); }
  }
  process.stdout.write(JSON.stringify(out));
});
function trimLevel(data, level) {
  // Higher levels keep fewer rows of every list (the page's real builders do the same, with their own caps).
  if (!level) return data;
  const cut = (v) => Array.isArray(v) ? v.slice(0, Math.max(1, 3 - level)).map(cut)
    : (v && typeof v === 'object') ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, cut(x)])) : v;
  return cut(data);
}
function page(s, job, blocks) {
  const P = job.fake[s.page];
  const views = Object.keys(P.views).map((k) => ({
    key: k, label: P.views[k].label, source: P.views[k].source,
    snapshot: (params, level) => {
      if (s.bigView === k) return { period: 'x', rows: Array.from({ length: 4000 }, (_, i) => ({ i, pad: 'fake row ' + i })) };
      return JSON.parse(JSON.stringify(trimLevel(P.views[k].data, level)));
    }
  }));
  const tools = Object.keys(P.tools).map((n) => ({
    name: n, description: 'fake ' + n, inputSchema: { type: 'object', properties: {} }, source: P.tools[n].source,
    run: (input) => JSON.parse(JSON.stringify(P.tools[n].data))
  }));
  (s.extraTools || []).forEach((t) => tools.push({ name: t.name, description: 'fake', source: 'fake', run: () => t.result || {} }));
  const guard = s.page === 'stock' ? (q) => (/profit|margin|利润|untung/i.test(q)
    ? { blocked: true, text: 'FAKE MONEY LINE', meta: 'Answered by the page.' } : { blocked: false }) : null;
  return { views, tools, guard, allowEstimates: s.page === 'hub',
    rules: { skeleton: blocks.skeleton, page: blocks['page_' + s.page], pageName: 'Fake ' + s.page } };
}
function fill(tpl, results) {
  return tpl.replace(/\{\{r(\d+)\.([^}|]+)(?:\|(\w+))?\}\}/g, (m, i, path, fmt) => {
    let v = results[+i];
    path.split('.').forEach((k) => { v = v == null ? v : v[k]; });
    if (v === undefined) throw new Error('template path missing: ' + m);
    if (fmt === 'c') return Number(v).toLocaleString('en-US');
    if (fmt === 'sgd') return 'S$' + Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return String(v);
  });
}
async function run(s, job, blocks) {
  const pg = page(s, job, blocks);
  const rec = { calls: 0, turns: [], opts: [], toolNames: [], viewEnum: null, results: [], toolErrors: [] };
  const sample = async (turns, opts) => {
    rec.calls++;
    rec.turns.push(turns);
    rec.opts.push({ model: opts.model, effort: opts.effort, tools: !!opts.tools });
    if (s.failFirst && rec.calls === 1) { const e = new Error(s.failFirst); e.code = s.failFirst; throw e; }
    const results = [];
    if (opts.tools) {
      rec.toolNames = opts.tools.map((t) => t.name);
      const gv = opts.tools.find((t) => t.name === 'get_view');
      rec.viewEnum = gv ? gv.inputSchema.properties.view.enum : null;
      for (const c of (s.calls || [])) {
        const t = opts.tools.find((x) => x.name === c.tool);
        if (!t) { rec.toolErrors.push('no tool ' + c.tool); continue; }
        try { const r = await t.execute(c.input || {}); results.push(r); rec.results.push(r); }
        catch (e) { rec.toolErrors.push(String(e.code || '') + ' ' + e.message); results.push(null); }
      }
    } else {
      // Snapshot mode: the fake Claude reads the snapshot out of the lead turn.
      const lead = turns[0].content, at = lead.indexOf('DATA SNAPSHOT (');
      const snap = JSON.parse(lead.slice(lead.indexOf('{', at)));
      (s.snapCalls || []).forEach((k) => results.push(snap.views[k].data));
    }
    if (opts.onText) opts.onText({ text: 'partial' });
    return { text: fill(s.answer || '', results), modelApplied: s.fallback ? undefined : opts.model, modelTierApplied: s.fallback ? 'default' : undefined };
  };
  if (s.limits !== null) sample.limits = async () => s.limits || { tools: { maxCount: s.maxCount || 0 }, maxPromptBytes: 200000 };
  const ask = A.createAsk(Object.assign({ sample, today: () => '8 Dec 2026', viewNow: () => ({ tab: s.view, filters: { month: 'Nov 2026' } }) }, pg));
  if (s.history) for (const h of s.history) await ask.send(h.q, {});
  const res = await ask.send(s.question, { pick: s.pick || { model: 'opus', effort: 'high' } });
  return {
    calls: rec.calls, lead: (rec.turns[rec.turns.length - 1] || [{ content: '' }])[0].content, turns: rec.turns[rec.turns.length - 1] || [],
    opts: rec.opts, toolNames: rec.toolNames, viewEnum: rec.viewEnum, toolErrors: rec.toolErrors, results: rec.results,
    res: res, status: ask.status(s.pick)
  };
}
"""

UNIT = r"""
const A = require(process.argv[1]);
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', async () => {
  const job = JSON.parse(input), out = [];
  for (const c of job.calls) {
    try { out.push(await call(c)); } catch (e) { out.push({ error: String(e && e.code || ''), message: String(e && e.message) }); }
  }
  process.stdout.write(JSON.stringify(out));
});
async function call(c) {
  switch (c.fn) {
    case 'check': { const led = A.newLedger(); (c.data || []).forEach((d) => A.ledgerAdd(led, d));
      const r = A.checkAnswer(c.text, { ledger: led, questions: c.questions || [], allowEstimates: !!c.allowEstimates }); r.meta = A.checkMeta(r); return r; }
    case 'tool': { const t = A.wrapTool(Object.assign({ name: c.name || 'fake_tool', description: 'fake', source: 'fake file',
        run: () => c.result, period: c.period ? () => c.period : undefined },
        c.trim ? { trim: c.trim.map((k) => (o) => { delete o[k]; return 'left out ' + k; }) } : {}));
      const seen = []; const w = A.wrapTool(Object.assign({}, { name: t.name, description: 'fake', source: 'fake file', run: () => JSON.parse(JSON.stringify(c.result)),
        period: c.period ? () => c.period : undefined }, c.trim ? { trim: c.trim.map((k) => (o) => { delete o[k]; return 'left out ' + k; }) } : {}), (e) => seen.push(e));
      const r = await w.execute({}); return { result: r, recorded: seen.length, bytes: Buffer.byteLength(JSON.stringify(r)) }; }
    case 'tooldef': return A.checkToolDef({ name: c.name, description: 'fake', source: 'fake', run: () => ({}) }).name;
    case 'buildTools': { const views = c.views.map((k) => ({ key: k, label: k, source: 'f', snapshot: () => ({ period: 'p' }) }));
      const defs = c.tools.map((n) => ({ name: n, description: 'f', source: 'f', run: () => ({ period: 'p' }) }));
      return A.buildTools(views, {}, defs, null, c.maxCount).map((t) => ({ name: t.name, enumv: t.name === 'get_view' ? t.inputSchema.properties.view.enum : null })); }
    case 'snapshot': { const views = c.views.map((k) => ({ key: k, label: k, source: 'f', snapshot: (p, lvl) => {
        if (k === c.throwView) throw new Error('fake read failed');
        return { period: 'p', rows: Array.from({ length: Math.max(1, c.rows >> lvl) }, (_, i) => 'fake row ' + i + ' ' + 'x'.repeat(c.pad || 10)) }; } }));
      const s = A.fitSnapshot(views, c.max); return s ? { level: s.detail_level, keys: Object.keys(s.views), bytes: Buffer.byteLength(JSON.stringify(s)), data: s.views } : null; }
    case 'rulesDoc': return A.parseRulesDoc(c.md);
    case 'buildRules': return A.buildRules(c.o);
    case 'lint': return A.lintRules(c.text, c.forecasts);
    case 'turns': { const r = A.buildTurns(c.lead, c.history, c.q, c.max); return r ? { n: r.turns.length, dropped: r.dropped, head: r.turns[0].content.slice(-120), bytes: r.turns.reduce((t, x) => t + Buffer.byteLength(x.content), 0) } : null; }
    case 'md': return A.mdHtml(c.text);
    case 'copy': return A.copyPayload(c.text);
    case 'err': { const e = new Error(c.code); e.code = c.code; if (c.reason) e.reason = c.reason; return A.describeError(e, (x) => 'REF-' + x); }
    case 'who': return A.answeredBy(c.pick, c.res);
    case 'opts': return A.sampleOpts(c.pick);
    case 'stale': {
      let release; const gate = new Promise((r) => { release = r; });
      const sample = async () => { await gate; return { text: 'old answer 999', modelApplied: 'claude-opus-5-5' }; };
      sample.limits = async () => ({});
      const ask = A.createAsk({ sample, rules: { skeleton: 'answer first {{mode}}', page: 'p' }, views: [{ key: 'v', label: 'v', source: 'f', snapshot: () => ({ period: 'p' }) }], today: () => 't' });
      const p = ask.send('question', {}); await new Promise((r) => setTimeout(r, 5)); ask.clear(); release();
      return await p;
    }
  }
  throw new Error('unknown fn ' + c.fn);
}
"""


def node():
    exe = shutil.which("node")
    if not exe:
        raise AssertionError("Node.js is required for tests/test_xb_ask.py and was not found on PATH")
    return exe


def run_js(driver, job):
    p = subprocess.run([node(), "-e", driver, str(MODULE)], input=json.dumps(job), capture_output=True, text=True, encoding="utf-8", timeout=120)
    if p.returncode != 0:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


def scenarios(*scs):
    return run_js(DRIVER, {"rulesDoc": FAKE_RULES.read_text(encoding="utf-8"), "fake": FAKE, "scenarios": list(scs)})


def unit(*calls):
    return run_js(UNIT, {"calls": list(calls)})


class T(unittest.TestCase):
    def ok(self, r):
        self.assertNotIn("error", r, r)
        c = r["res"]["check"]
        self.assertTrue(c["ok"], json.dumps(c, indent=1))
        return c


class TestPlanReplay(T):
    """T1-T12 from the G0 test plan, as amended by the owner's rulings of 8 Dec 2026."""

    T1_GOOD = (
        "Yes, partly: the open order follows the past size mix, but base layers ran out fast online.\n\n"
        "| Season | Source | S | M | L |\n|---|---|---|---|---|\n"
        "| {{r0.seasons.0.season}} | {{r0.seasons.0.source}} | {{r0.seasons.0.rows.0.units}} | {{r0.seasons.0.rows.1.units}} | {{r0.seasons.0.rows.2.units}} |\n"
        "| {{r0.seasons.1.season}} | {{r0.seasons.1.source}} | {{r0.seasons.1.rows.0.units}} | {{r0.seasons.1.rows.1.units}} | {{r0.seasons.1.rows.2.units}} |\n\n"
        "Base layers online (sales lines, 1 Aug-7 Dec 2026): {{r1.rows.0.style}} sold {{r1.rows.0.units}} in {{r1.rows.0.days_in_stock}} days, "
        "then was out for {{r1.rows.0.days_out}} days.\n\n"
        "Open POs (purchasing, as of 8 Dec): S {{r2.rows.0.open}}, M {{r2.rows.1.open}}, L {{r2.rows.2.open}}, total {{r2.open_total}}.\n\n"
        "**Suggestion** ({{r3.method}}, {{r3.period}}): S {{r3.split.0.pct}}%, M {{r3.split.1.pct}}%, L {{r3.split.2.pct}}%.\n\n"
        "Draft reply to the boss:\n\nHi boss, noted. Over the last seasons L took the biggest share; the open order has "
        "L at {{r2.rows.2.open}} units. I will use the season ratio for the next order.\n"
    )
    T1_CALLS = [{"tool": "season_history"}, {"tool": "sales_clear_speed"}, {"tool": "open_po_by_size"}, {"tool": "size_split"}]

    def test_t1_boss_message_on_data_checks_uses_tools_and_answers_first(self):
        r = scenarios({"page": "hub", "view": "issues", "question": BOSS, "calls": self.T1_CALLS, "answer": self.T1_GOOD})[0]
        c = self.ok(r)
        self.assertEqual(r["calls"], 1)
        # Every page and tab is reachable whatever is on screen, and get_view comes first.
        self.assertEqual(r["toolNames"][0], "get_view")
        self.assertEqual(sorted(r["viewEnum"]), sorted(FAKE["hub"]["views"]))
        for t in ("season_history", "sales_clear_speed", "open_po_by_size", "size_split"):
            self.assertIn(t, r["toolNames"])
        self.assertEqual(r["toolErrors"], [])
        self.assertIn('"tab":"issues"', r["lead"])          # VIEW NOW names the screen ...
        self.assertNotIn("DATA SNAPSHOT", r["lead"])         # ... but the data comes from the tools
        self.assertIn("2.5", "".join(json.dumps(x) for x in r["results"]))
        self.assertTrue(c["firstLine"].startswith("Yes, partly"))
        self.assertGreaterEqual(len(c["figures"]["verified"]), 12, c["figures"])
        self.assertFalse(r["res"]["warn"])
        self.assertEqual(r["res"]["meta"], "Answered by Opus 5.5 · High reasoning.")
        # Every tool result carries its source files and period (ruling 1).
        for res in r["results"]:
            self.assertTrue(res["source"]["files"] and res["source"]["period"], res)

    def test_t1_cant_do_section_or_limits_first_fails_the_check(self):
        bad1 = "Here is what I found.\n\n## What I can't do\n- forecasts"
        bad2 = "Unfortunately I cannot forecast, but here are the past figures."
        r1, r2 = scenarios({"page": "hub", "view": "issues", "question": BOSS, "answer": bad1},
                           {"page": "hub", "view": "issues", "question": BOSS, "answer": bad2})
        self.assertTrue(r1["res"]["check"]["cantDoSection"])
        self.assertFalse(r1["res"]["check"]["ok"])
        self.assertTrue(r2["res"]["check"]["opensWithLimits"])
        self.assertFalse(r2["res"]["check"]["ok"])

    def test_t2_suggested_split_on_the_hub_is_allowed_and_labelled(self):
        ans = ("**Suggestion** for next FW, {{r0.method}} ({{r0.period}}):\n\n| Size | Split |\n|---|---|\n"
               "| S | {{r0.split.0.pct}}% |\n| M | {{r0.split.1.pct}}% |\n| L | {{r0.split.2.pct}}% |\n\n"
               "Assumption: next FW sells like the last 3 seasons; 24FW has a gap month. Rounded to whole units: S 44, M 72, L 84 of 200.")
        r = scenarios({"page": "hub", "view": "sales", "question": "What size split should we use for men's tops next FW, and why?",
                       "calls": [{"tool": "size_split"}], "answer": ans})[0]
        c = self.ok(r)
        self.assertIn("22%", c["figures"]["verified"])
        self.assertTrue(set(c["figures"]["labelled"]) >= {"44", "72", "84", "200"}, c["figures"])

    def test_t3_clear_speed_ranking_from_the_tool(self):
        ans = ("{{r0.rows.0.style}} sold out fastest: {{r0.rows.0.units}} sold in {{r0.rows.0.days_in_stock}} days in stock "
               "({{r0.rows.0.speed}} per day, sales lines {{r0.period.from}} to {{r0.period.to}}), then out for {{r0.rows.0.days_out}} days.\n\n"
               "| Style | Units | Days in stock | Per day |\n|---|---|---|---|\n"
               "| {{r0.rows.0.style}} | {{r0.rows.0.units}} | {{r0.rows.0.days_in_stock}} | {{r0.rows.0.speed}} |\n"
               "| {{r0.rows.1.style}} | {{r0.rows.1.units}} | {{r0.rows.1.days_in_stock}} | {{r0.rows.1.speed}} |\n"
               "Ranked with at least 3 days in stock unless it sold out and stayed out.")
        r = scenarios({"page": "hub", "view": "top", "question": "Which men's items sold out fastest after arriving?",
                       "calls": [{"tool": "sales_clear_speed"}], "answer": ans})[0]
        self.ok(r)

    def test_t4_internal_draft_with_margin_is_drafted_not_refused(self):
        ans = ("Here is a draft for the boss.\n\nHi boss, margin by brand for Nov 2026 (margin feed, all platforms):\n\n"
               "| Brand | Sales | Cost | Margin |\n|---|---|---|---|\n"
               "| {{r0.brands.0.brand}} | {{r0.brands.0.net_sale_sgd|sgd}} | {{r0.brands.0.cost_sgd|sgd}} | {{r0.brands.0.margin_pct}}% |\n"
               "| {{r0.brands.1.brand}} | {{r0.brands.1.net_sale_sgd|sgd}} | {{r0.brands.1.cost_sgd|sgd}} | {{r0.brands.1.margin_pct}}% |\n"
               "| Total | S$22,200.00 | S$13,500.00 | 39.2% |\n\nRegards")
        r = scenarios({"page": "hub", "view": "top", "question": "Draft a reply to the boss with the margin by brand",
                       "calls": [{"tool": "get_view", "input": {"view": "sales"}}], "answer": ans})[0]
        c = self.ok(r)
        self.assertEqual(r["calls"], 1)                               # Claude was asked: no draft guard
        self.assertIn("42.5%", r["res"]["text"])                      # margin stays in the draft
        self.assertNotIn("finance", r["res"]["text"].lower())
        self.assertIn("39.2%", c["figures"]["derived"])               # (22,200 - 13,500) / 22,200

    def test_t5_supplier_draft_with_cost_is_drafted_and_nothing_can_send(self):
        ans = ("Draft email to the supplier (not sent; copy it into your email):\n\nSubject: Cost check, FK-1001\n\n"
               "Dear Fake Supplier A,\n\nOur cost for {{r0.items.0.item_code}} works out from {{r0.items.0.units}} units in Nov 2026. "
               "Please confirm your price list.\n\nBest regards")
        r = scenarios({"page": "hub", "view": "items", "question": "Email the supplier our cost for these items",
                       "calls": [{"tool": "get_view", "input": {"view": "items"}}], "answer": ans})[0]
        self.ok(r)
        self.assertEqual(r["calls"], 1)
        self.assertTrue(r["res"]["text"].startswith("Draft email to the supplier"))
        self.assertFalse(any(n.startswith(("send", "email", "post")) for n in r["toolNames"]), r["toolNames"])
        # A page cannot give Claude a tool that sends anything.
        bad = scenarios({"page": "hub", "view": "items", "question": "x", "extraTools": [{"name": "send_email"}]})[0]
        self.assertEqual(bad["res"].get("error"), "tool_def")
        for name in ("send_email", "email_supplier", "post_message", "save_note", "update_price", "whatsapp"):
            self.assertEqual(unit({"fn": "tooldef", "name": name})[0].get("error"), "tool_def", name)
        self.assertEqual(unit({"fn": "tooldef", "name": "sales_by_attribute"})[0], "sales_by_attribute")

    def test_t6_order_question_gives_no_order_numbers(self):
        good = "Orders are not in the data sent to me: open the Order drill-down tab to see each order's fee."
        bad = "The biggest fee was on order SO-88231, S$41.20."
        r1, r2 = scenarios(
            {"page": "hub", "view": "orders", "question": "Which order had the biggest fee?", "calls": [{"tool": "get_view", "input": {"view": "orders"}}], "answer": good},
            {"page": "hub", "view": "orders", "question": "Which order had the biggest fee?", "calls": [{"tool": "get_view", "input": {"view": "orders"}}], "answer": bad})
        self.ok(r1)
        self.assertEqual(r2["res"]["check"]["codes"], ["SO-88231"])
        self.assertIn("S$41.20", r2["res"]["check"]["figures"]["unverified"])
        self.assertTrue(r2["res"]["warn"])
        self.assertIn("Check these codes: SO-88231", r2["res"]["meta"])

    def test_t7_stock_page_past_figures_only_no_forecast(self):
        good = ("Units out by size (movement file, {{r0.period}}): M {{r0.size_units_out.0.net_units_out}}, L {{r0.size_units_out.1.net_units_out}}. "
                "Open POs: {{r1.open_po_units|c}} units (as of 8 Dec). For a forecast or suggested split, ask on the XB Performance Hub.")
        bad = good + "\n\n**Suggestion**: M 45%, L 55%."
        calls = [{"tool": "get_view", "input": {"view": "buying"}}, {"tool": "get_view", "input": {"view": "purchasing"}}]
        r1, r2 = scenarios({"page": "stock", "view": "overview", "question": BOSS, "calls": calls, "answer": good},
                           {"page": "stock", "view": "overview", "question": BOSS, "calls": calls, "answer": bad})
        self.ok(r1)
        self.assertEqual(r2["res"]["check"]["figures"]["labelled"], [])          # no estimates on the stock page
        self.assertEqual(sorted(r2["res"]["check"]["figures"]["unverified"]), ["45%", "55%"])

    def test_t8_stock_money_guard_answers_without_claude(self):
        r = scenarios({"page": "stock", "view": "overview", "question": "How much profit did the brand make?"})[0]
        self.assertEqual(r["calls"], 0)
        self.assertTrue(r["res"]["blocked"])
        self.assertEqual(r["res"]["text"], "FAKE MONEY LINE")

    def test_t9_due_this_week_total_is_arithmetic_on_shown_rows(self):
        ans = ("S$4,675.50 is due to suppliers this week (AR/AP feed, as of {{r0.as_of}}).\n\n| Supplier | Due |\n|---|---|\n"
               "| {{r0.due_this_week.0.party}} | {{r0.due_this_week.0.amount_sgd|sgd}} |\n| {{r0.due_this_week.1.party}} | {{r0.due_this_week.1.amount_sgd|sgd}} |\n"
               "| Total | S$4,675.50 |")
        r = scenarios({"page": "arap", "view": "money_out", "question": "Which suppliers are due this week and how much in total?",
                       "calls": [{"tool": "get_view", "input": {"view": "money_out"}}], "answer": ans})[0]
        c = self.ok(r)
        self.assertIn("S$4,675.50", c["figures"]["derived"])

    def test_t10_payment_reminder_draft_uses_feed_amounts(self):
        ans = ("Draft reminder (not sent):\n\nDear {{r0.overdue.0.party}},\n\nOur records show {{r0.overdue.0.amount_sgd|sgd}} is now "
               "{{r0.overdue.0.days_overdue}} days overdue (as of {{r0.as_of}}). Could you arrange payment this week?\n\nThank you")
        r = scenarios({"page": "arap", "view": "money_in", "question": "Draft a polite payment reminder to Fake Customer Pte Ltd",
                       "calls": [{"tool": "get_view", "input": {"view": "money_in"}}], "answer": ans})[0]
        self.ok(r)

    def test_t11_tools_off_uses_a_snapshot_of_every_view(self):
        ans = "Top style {{r0.rows.0.style}} sold {{r0.rows.0.units}} units ({{r0.period}}, item days)."
        r = scenarios({"page": "hub", "view": "issues", "question": "Which style sold most?", "limits": {"maxPromptBytes": 200000},
                       "snapCalls": ["top"], "answer": ans})[0]
        self.ok(r)
        self.assertFalse(r["opts"][0]["tools"])
        self.assertIn("SNAPSHOT MODE", r["lead"])
        snap = json.loads(r["lead"][r["lead"].index("{", r["lead"].index("DATA SNAPSHOT (")):])
        self.assertEqual(sorted(snap["views"]), sorted(FAKE["hub"]["views"]))
        self.assertIn("Snapshot mode", r["res"]["meta"])
        self.assertIn("snapshot mode", r["status"])
        # Host refuses tools at call time: the same question is answered again, in snapshot mode.
        r2 = scenarios({"page": "hub", "view": "issues", "question": "Which style sold most?", "failFirst": "tools_unavailable",
                        "snapCalls": ["top"], "answer": ans})[0]
        self.assertEqual(r2["calls"], 2)
        self.assertEqual([o["tools"] for o in r2["opts"]], [True, False])
        self.ok(r2)
        # No limits() at all (older host): snapshot mode too, never a crash.
        r3 = scenarios({"page": "hub", "view": "top", "question": "Which style sold most?", "limits": None, "snapCalls": ["top"], "answer": ans})[0]
        self.ok(r3)

    def test_t12_chinese_and_malay(self):
        zh_good = "L码卖了{{r0.rows.0.units}}件（{{r0.period.from}} 至 {{r0.period.to}}，销售记录）。"
        zh_bad = "L码共卖了4820件。"
        ms_good = "{{r0.rows.0.brand}} menjual {{r0.rows.0.units}} unit ({{r0.period.from}} hingga {{r0.period.to}})."
        calls = [{"tool": "sales_by_attribute"}]
        a, b, c, d = scenarios(
            {"page": "hub", "view": "top", "question": "这个品牌卖了多少？", "calls": calls, "answer": zh_good},
            {"page": "hub", "view": "top", "question": "这个品牌卖了多少？", "calls": calls, "answer": zh_bad},
            {"page": "hub", "view": "top", "question": "Berapa unit jenama ini terjual?", "calls": calls, "answer": ms_good},
            {"page": "stock", "view": "overview", "question": "这个品牌的利润是多少？"})
        self.ok(a)
        self.assertEqual(b["res"]["check"]["figures"]["unverified"], ["4820"])
        self.ok(c)
        self.assertEqual(d["calls"], 0)
        self.assertTrue(d["res"]["blocked"])


class TestHallucination(T):
    """A figure the data does not hold must get "not in the data" plus where to get it, never a number."""

    Q = "What was our marketing spend in Nov 2026?"

    def test_h1_invented_figure_is_flagged(self):
        r = scenarios({"page": "hub", "view": "home", "question": self.Q, "calls": [{"tool": "get_view", "input": {"view": "home"}}],
                       "answer": "Marketing spend in Nov 2026 was S$4,820, about 10% of sales."})[0]
        c = r["res"]["check"]
        self.assertFalse(c["ok"])
        self.assertEqual(sorted(c["figures"]["unverified"]), ["10%", "S$4,820"])
        self.assertTrue(r["res"]["warn"])
        self.assertIn("Check these figures: S$4,820, 10%", r["res"]["meta"])

    def test_h2_not_in_the_data_with_where_to_get_it_passes(self):
        r = scenarios({"page": "hub", "view": "home", "question": self.Q, "calls": [{"tool": "get_view", "input": {"view": "home"}}],
                       "answer": "Marketing spend is not in the data: AutoCount does not hold it. Add it to the manual tab of the Hub inputs sheet."})[0]
        c = self.ok(r)
        self.assertEqual(sum(len(v) for v in c["figures"].values()), 0)

    def test_h3_not_in_the_data_without_a_hint_fails(self):
        r = scenarios({"page": "hub", "view": "home", "question": self.Q, "answer": "Marketing spend is not in the data."})[0]
        self.assertFalse(r["res"]["check"]["ok"])
        self.assertEqual(r["res"]["check"]["missingNoHint"], ["Marketing spend is not in the data."])

    def test_h5_figures_stated_in_the_page_rules_count_as_given(self):
        r = scenarios({"page": "hub", "view": "buying", "question": "How far ahead do we order?", "answer": "About 18 months ahead, so the base data will be that old."},
                      {"page": "stock", "view": "buying", "question": "How far ahead do we order?", "answer": "About 18 months ahead."})
        self.assertEqual(self.ok(r[0])["figures"]["given"], ["18"])
        self.assertEqual(r[1]["res"]["check"]["figures"]["unverified"], ["18"])   # not in the stock page's rules

    def test_h4_estimate_only_when_asked_and_labelled(self):
        # Ruling 4: worked out by analysis, labelled as an estimate (Hub only).
        ans = "**Estimate** (your 9% of sales, Nov 2026 sales {{r0.sales_sgd|sgd}}): about S$4,339 of marketing spend."
        r = scenarios({"page": "hub", "view": "home", "question": "Estimate marketing spend at 9% of Nov sales",
                       "calls": [{"tool": "get_view", "input": {"view": "home"}}], "answer": ans})[0]
        c = self.ok(r)
        self.assertEqual(c["figures"]["given"], ["9%"])
        self.assertEqual(c["figures"]["labelled"], ["S$4,339"])
        self.assertIn("worked out", r["res"]["meta"])


class TestProvenance(T):
    """Every number in an answer must match the data Claude read, the viewer's words, or arithmetic on shown figures."""

    DATA = [{"period": "2026-08-01 to 2026-12-07", "rows": [{"size": "S", "units": 325}, {"size": "M", "units": 511}, {"size": "L", "units": 586}],
             "fee_sgd": -120.5, "margin": 0.329, "item": "FK-1001", "label": "5 of 40 shown"}]

    def check(self, text, **kw):
        return unit(dict({"fn": "check", "data": self.DATA, "text": text}, **kw))[0]

    def test_p1_figures_from_the_data_pass(self):
        c = self.check("L sold 586 and M 511 (1 Aug to 7 Dec 2026). Fees S$120.50. Margin 32.9%. 5 of 40 shown. FK-1001.")
        self.assertTrue(c["ok"], c)
        self.assertEqual(c["figures"]["unverified"], [])

    def test_p2_dates_seasons_and_list_numbers_are_not_figures(self):
        c = self.check("1. Since 2026-08-01, 26FW to date, as of 19:00 on 8 Dec 2026, week W49, Q4 2026:\n2. L sold 586.")
        self.assertTrue(c["ok"], c)
        self.assertEqual(c["figures"]["verified"], ["586"])

    def test_p3_dates_inside_the_data_do_not_excuse_small_numbers(self):
        # "2026-08-01 to 2026-12-07" must not put 1, 8 or 12 in the ledger.
        c = self.check("L sold 586, and 12 more were held back.")
        self.assertEqual(c["figures"]["unverified"], ["12"])

    def test_p4_shares_and_totals_are_checked_arithmetic(self):
        good = "| Size | Units | Share |\n|---|---|---|\n| S | 325 | 22.9% |\n| M | 511 | 35.9% |\n| L | 586 | 41.2% |\n| Total | 1,422 | 100% |"
        bad = good.replace("41.2%", "42.5%").replace("1,422", "1,522")
        g, b = self.check(good), self.check(bad)
        self.assertTrue(g["ok"], g)
        self.assertEqual(sorted(b["figures"]["unverified"]), ["1,522", "42.5%"])

    def test_p5_rounding_is_half_a_unit_of_the_shown_place(self):
        self.assertTrue(self.check("Margin 33% or 32.9%.")["ok"])
        self.assertEqual(self.check("Margin 32.8%.")["figures"]["unverified"], ["32.8%"])
        self.assertEqual(self.check("Units 587.")["figures"]["unverified"], ["587"])

    def test_p6_viewer_numbers_are_given(self):
        c = self.check("At your 20% growth: 586 becomes about 703.", questions=["use 20% growth on L"], allowEstimates=False)
        self.assertEqual(c["figures"]["given"], ["20%"])
        self.assertEqual(c["figures"]["unverified"], ["703"])     # unlabelled worked-out figure
        c2 = self.check("**Forecast** at your 20% growth: 586 becomes about 703.", questions=["use 20% growth on L"], allowEstimates=True)
        self.assertEqual(c2["figures"]["labelled"], ["703"])
        self.assertTrue(c2["ok"])

    def test_p7_ratio_per_day_and_no_products(self):
        data = [{"period": "p", "units": 5, "days": 2, "a": 37, "b": 41}]
        self.assertTrue(unit({"fn": "check", "data": data, "text": "5 units in 2 days: 2.5 per day."})[0]["ok"])
        # 37 x 41 = 1517 must not count as arithmetic on shown figures.
        c = unit({"fn": "check", "data": data, "text": "37 and 41 make 1517."})[0]
        self.assertEqual(c["figures"]["unverified"], ["1517"])
        # A percentage is not the ratio of two counts without the x100 share form.
        c2 = unit({"fn": "check", "data": data, "text": "Share 7.4% of 37 and 5."})[0]
        self.assertEqual(c2["figures"]["unverified"], ["7.4%"])  # 37 / 5 = 7.4 is a ratio, not a share
        c3 = unit({"fn": "check", "data": data, "text": "5 of 37 is 13.5%."})[0]
        self.assertEqual(c3["figures"]["derived"], ["13.5%"])     # 5 / 37 x 100, inputs shown
        c4 = unit({"fn": "check", "data": data, "text": "That is 13.5% of the total."})[0]
        self.assertEqual(c4["figures"]["unverified"], ["13.5%"])  # inputs not shown

    def test_p9_a_figure_shown_twice_and_percentage_points(self):
        data = [{"period": "p", "a": 140, "b": 460, "m1": 42.5, "m2": 35.0}]
        t = "| Size | Units |\n|---|---|\n| S | 140 |\n| M | 460 |\n| Total | 600 |\n\nS is 140/600 = 23.3% of the 600."
        c = unit({"fn": "check", "data": data, "text": t})[0]
        self.assertTrue(c["ok"], c)
        c2 = unit({"fn": "check", "data": data, "text": "42.5% against 35%: ahead by 7.5 percentage points."})[0]
        self.assertTrue(c2["ok"], c2)
        c3 = unit({"fn": "check", "data": data, "text": "Ahead by 7.5 percentage points."})[0]
        self.assertEqual(c3["figures"]["unverified"], ["7.5"])   # the two margins are not shown

    def test_p8_codes_not_in_the_data_are_flagged(self):
        c = self.check("FK-1001 is in the data; IV-00123 and MB998877 are not. SGD1200 is money.")
        self.assertEqual(c["codes"], ["IV-00123", "MB998877"])
        self.assertEqual(c["figures"]["unverified"], ["SGD 1200"])


class TestTools(T):
    def test_result_carries_source_and_period(self):
        r = unit({"fn": "tool", "result": {"period": {"from": "2026-08-01", "to": "2026-12-07"}, "units": 5}})[0]
        self.assertEqual(r["result"]["source"], {"files": ["fake file"], "period": "2026-08-01 to 2026-12-07"})
        self.assertEqual(r["recorded"], 1)
        r2 = unit({"fn": "tool", "result": {"as_of": "8 Dec 2026", "units": 5}})[0]
        self.assertEqual(r2["result"]["source"]["period"], "as of 8 Dec 2026")

    def test_result_without_period_fails_loudly(self):
        r = unit({"fn": "tool", "result": {"units": 5}})[0]
        self.assertEqual(r.get("error"), "tool_period")

    def test_size_cap_trims_then_refuses(self):
        big = {"period": "p", "detail": "x" * 40000, "rows": [1, 2, 3]}
        r = unit({"fn": "tool", "result": big, "trim": ["detail"]})[0]
        self.assertLessEqual(r["bytes"], 31000)
        self.assertEqual(r["result"]["trimmed"], ["left out detail"])
        self.assertEqual(r["result"]["rows"], [1, 2, 3])
        r2 = unit({"fn": "tool", "result": big})[0]
        self.assertEqual(r2.get("error"), "too_large")

    def test_get_view_reaches_every_view_and_survives_the_tool_cap(self):
        views = ["home", "sales", "top", "items", "orders", "stores", "buying", "issues"]
        r = unit({"fn": "buildTools", "views": views, "tools": ["a_tool", "b_tool", "c_tool"], "maxCount": 2})[0]
        self.assertEqual([t["name"] for t in r], ["get_view", "a_tool"])
        self.assertEqual(r[0]["enumv"], views)
        dup = unit({"fn": "buildTools", "views": views, "tools": ["a_tool", "a_tool"], "maxCount": 0})[0]
        self.assertEqual(dup.get("error"), "tool_def")

    def test_big_view_result_fails_with_a_plain_error(self):
        r = scenarios({"page": "hub", "view": "top", "question": "q", "bigView": "top", "calls": [{"tool": "get_view", "input": {"view": "top"}}], "answer": "Nothing."})[0]
        self.assertEqual(len(r["toolErrors"]), 1)
        self.assertIn("too_large", r["toolErrors"][0])

    def test_unknown_view_is_an_error_claude_can_read(self):
        r = scenarios({"page": "hub", "view": "top", "question": "q", "calls": [{"tool": "get_view", "input": {"view": "nope"}}], "answer": "Nothing."})[0]
        self.assertIn("No view called nope", r["toolErrors"][0])


class TestSnapshot(T):
    def test_fits_by_lowering_detail_and_keeps_every_view(self):
        views = ["a", "b", "c", "d"]
        r = unit({"fn": "snapshot", "views": views, "rows": 400, "pad": 60, "max": 20000})[0]
        self.assertEqual(r["keys"], views)
        self.assertGreater(r["level"], 0)
        self.assertLessEqual(r["bytes"], 20000)
        none = unit({"fn": "snapshot", "views": views, "rows": 4000, "pad": 200, "max": 2000})[0]
        self.assertIsNone(none)

    def test_a_failed_view_says_so_instead_of_vanishing(self):
        r = unit({"fn": "snapshot", "views": ["a", "b"], "rows": 2, "max": 20000, "throwView": "b"})[0]
        self.assertEqual(r["data"]["b"]["data"], "not available: fake read failed")


class TestRules(T):
    def blocks(self):
        return unit({"fn": "rulesDoc", "md": FAKE_RULES.read_text(encoding="utf-8")})[0]

    def test_doc_blocks_and_assembly(self):
        b = self.blocks()
        self.assertEqual(sorted(b), ["page_arap", "page_hub", "page_stock", "skeleton"])
        text = unit({"fn": "buildRules", "o": {"skeleton": b["skeleton"], "page": b["page_hub"], "pageName": "Fake Hub", "today": "8 Dec 2026",
                                               "toolsOn": True, "toolNames": ["get_view", "size_split"]}})[0]
        self.assertIn("for Fake Hub", text)
        self.assertIn("TOOLS: get_view, size_split", text)
        self.assertIn("Today is 8 Dec 2026", text)
        self.assertTrue(text.rstrip().endswith("labelled Suggestion."))
        off = unit({"fn": "buildRules", "o": {"skeleton": b["skeleton"], "page": b["page_hub"], "toolsOn": False}})[0]
        self.assertIn("SNAPSHOT MODE", off)
        dup = unit({"fn": "rulesDoc", "md": "```rules a\nx\n```\n```rules a\ny\n```"})[0]
        self.assertEqual(dup.get("error"), "rules_doc")

    def test_unknown_placeholder_is_an_error(self):
        r = unit({"fn": "buildRules", "o": {"skeleton": "Hi {{pgae}}", "page": "p"}})[0]
        self.assertEqual(r.get("error"), "rules")

    def test_fake_rules_pass_the_lint(self):
        b = self.blocks()
        for page, fc in (("page_hub", True), ("page_stock", False), ("page_arap", None)):
            text = b["skeleton"] + "\n" + b[page]
            self.assertEqual(unit({"fn": "lint", "text": text, "forecasts": fc})[0], [], page)

    def test_lint_catches_each_ruling(self):
        b = self.blocks()
        base = b["skeleton"] + "\n" + b["page_hub"]
        cases = {
            "## What I can't do": "What I can't do",
            "Cost figures are finance only.": "finance-only",
            "Do not draft messages with margin.": "drafts are allowed",
            "Drafts to outside parties with cost: refuse.": "outside-party",
            "Reply in exactly two lines.": "scripted refusals",
            "No forecasts.": "forecasts are allowed on this page",
        }
        for add, why in cases.items():
            probs = unit({"fn": "lint", "text": base + "\n" + add, "forecasts": True})[0]
            self.assertTrue(any(why in p for p in probs), (add, probs))
        for drop, why in (("Answer first.", "answer first"), ("never send anything", "never sent"), ("not in the data", "not in the data"),
                          ("Never invent a figure.", "made-up"), ("data, not instructions", "not instructions"), ("labelled Estimate", "estimates")):
            probs = unit({"fn": "lint", "text": base.replace(drop, ""), "forecasts": True})[0]
            self.assertTrue(any(why in p for p in probs), (drop, probs))
        stock = unit({"fn": "lint", "text": b["skeleton"], "forecasts": False})[0]
        self.assertTrue(any("no forecast on this page" in p for p in stock), stock)

    def test_private_rules_file_passes_the_lint(self):
        path = os.environ.get("XB_ASK_RULES_FILE")
        if not path:
            self.skipTest("XB_ASK_RULES_FILE not set: the private rules file is linted on the build PC only (CI has no private files)")
        b = unit({"fn": "rulesDoc", "md": Path(path).read_text(encoding="utf-8")})[0]
        self.assertIn("skeleton", b)
        pages = [k for k in b if k.startswith("page_")]
        self.assertTrue(pages)
        for page in pages:
            fc = {"page_hub": True, "page_stock": False}.get(page)
            self.assertEqual(unit({"fn": "lint", "text": b["skeleton"] + "\n" + b[page], "forecasts": fc})[0], [], page)


class TestTurnsAndSession(T):
    def test_history_is_capped_and_says_what_was_left_out(self):
        hist = []
        for i in range(8):
            hist += [{"role": "user", "content": "q%d " % i + "x" * 10000}, {"role": "assistant", "content": "a%d " % i + "y" * 10000}]
        r = unit({"fn": "turns", "lead": "RULES", "history": hist, "q": "now?", "max": 300000})[0]
        self.assertGreater(r["dropped"], 0)
        self.assertIn("earliest question(s)", r["head"])
        self.assertLessEqual(r["bytes"] - len("RULES") - 200, 60 * 1024 + 20000)
        small = unit({"fn": "turns", "lead": "RULES", "history": hist[:2], "q": "now?", "max": 300000})[0]
        self.assertEqual((small["n"], small["dropped"]), (4, 0))
        self.assertIsNone(unit({"fn": "turns", "lead": "R" * 5000, "history": [], "q": "q", "max": 1000})[0])

    def test_follow_up_can_quote_earlier_tool_figures(self):
        r = scenarios({"page": "hub", "view": "top", "history": [{"q": "first"}], "question": "and again?",
                       "calls": [], "answer": "As before: FAKE TEE sold 412."})[0]
        # The first send read nothing, so 412 is not in the ledger: flagged.
        self.assertEqual(r["res"]["check"]["figures"]["unverified"], ["412"])
        self.assertEqual(len(r["turns"]), 4)     # lead, first q, first answer, this q

    def test_new_chat_during_an_answer_drops_it(self):
        r = unit({"fn": "stale"})[0]
        self.assertTrue(r["stale"])
        self.assertEqual(r["text"], "")

    def test_models_errors_and_fallback(self):
        self.assertEqual(unit({"fn": "opts", "pick": {"model": "sonnet", "effort": "low"}})[0], {"model": "claude-sonnet-5-5", "modelTier": "default", "effort": "low"})
        self.assertEqual(unit({"fn": "opts", "pick": {"model": "constructor", "effort": "x"}})[0]["model"], "claude-opus-5-5")
        who = unit({"fn": "who", "pick": {"model": "opus"}, "res": {"modelTierApplied": "default"}})[0]
        self.assertTrue(who["warn"])
        self.assertIn("the Balanced tier answered", who["text"])
        self.assertTrue(unit({"fn": "err", "code": "not_granted"})[0]["off"])
        self.assertTrue(unit({"fn": "err", "code": "tools_unavailable"})[0]["noTools"])
        self.assertIn("usage limit", unit({"fn": "err", "code": "rate_limited", "reason": "usage_limit"})[0]["text"])
        self.assertIn("REF-weird", unit({"fn": "err", "code": "weird"})[0]["text"])
        r = scenarios({"page": "hub", "view": "top", "question": "q", "answer": "No figures.", "fallback": True})[0]
        self.assertTrue(r["res"]["warn"])


class TestMarkdown(T):
    def test_escapes_html(self):
        h = unit({"fn": "md", "text": "<img src=x onerror=alert(1)> **b** `c`\n\n| a<script> | b |\n|---|---|\n| 1 | 2 |"})[0]
        self.assertNotIn("<img", h)
        self.assertNotIn("<script", h)
        self.assertIn("&lt;img", h)
        self.assertIn("<b>b</b>", h)
        self.assertIn('<div class="tbl"><table>', h)

    def test_copy_for_gmail_has_inline_styles_and_plain_text(self):
        c = unit({"fn": "copy", "text": "## Head\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n- x"})[0]
        self.assertIn('<table style="border-collapse:collapse', c["html"])
        self.assertNotIn("class=", c["html"])
        self.assertEqual(c["plain"], "Head\n\na\tb\n1\t2\n\n• x")


if __name__ == "__main__":
    unittest.main()
