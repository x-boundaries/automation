"""Offline tests for the shared Ask Claude engine (#246 XB Performance Hub, lane L2).

The engine lives in dashboards/shared/xb_ask.js; the private dashboard pages embed it unchanged. Node runs
the real module here over fake data only:

- three fake pages (the Hub, the stock dashboard and the AR/AP tracker) with fake views and fake tools,
  built from FAKE below (fake brand, item and party names; fake numbers);
- a fake Claude: a scripted `sample` that records what the page sent, calls the page's real tools through
  the engine's wrappers, and writes its answer from a template filled with the tool results it got back,
  so a "good" answer's figures really come from the tools. "Bad" answers hard-code figures or shapes the
  owner ruled out (8 Dec 2026), and the engine's answer check must catch them. It refuses what the real one
  refuses (tests/fixtures/fake_sample_limits.js: a tool text over 1 KB, a tool form over 4 KB and so on);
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
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "dashboards" / "shared" / "xb_ask.js"
FAKE_RULES = ROOT / "tests" / "fixtures" / "xb_ask_rules.fake.md"
LIMITS = ROOT / "tests" / "fixtures" / "fake_sample_limits.js"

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
                {"season": "26FW", "source": "AC2", "rows": [{"size": "S", "units": 81}, {"size": "M", "units": 132}, {"size": "L", "units": 158}]}]}},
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
            "overview": {"label": "Overview", "source": "fake stock feed", "data": {"as_of": "8 Dec 2026 19:00", "units_on_hand": 4410}},
            "buying": {"label": "Buying", "source": "fake movement file", "data": {"period": "2026-08-10 to 2026-12-07", "size_units_out": [{"size": "M", "net_units_out": 47}, {"size": "L", "net_units_out": 63}]}},
            "purchasing": {"label": "Purchasing", "source": "fake purchasing", "data": {"as_of": "8 Dec 2026 19:00", "open_po_units": 913}},
        },
        "tools": {
            "season_summary": {"source": "fake movement file; fake AC1 history", "data": {"period": "25FW to 26FW so far", "seasons": [{"season": "25FW", "units_out": 77}, {"season": "26FW", "units_out": 58}]}},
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

# An invented buying question of the kind the G0 plan's T1 replays (brand and wording made up).
BOSS = ("Please draft my answer to the director: compare the S/M/L sales mix for NORTHFAKE fleece tops with the open "
        "order, and say whether the online sell-outs changed the next order.")

# Node driver: reads {module, rulesDoc, fake, scenarios} on stdin, answers one result per scenario.
DRIVER = r"""
const A = require(process.argv[1]), Limits = require(process.argv[2]);
let warned = [];
console.warn = (...a) => { warned.push(a.map(String).join(' ')); };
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
    key: k, label: P.views[k].label + (s.labelNote || ''), source: P.views[k].source,
    snapshot: (params, level) => {
      if (s.bigView === k) return { period: 'x', rows: Array.from({ length: 4000 }, (_, i) => ({ i, pad: 'fake row ' + i })) };
      return JSON.parse(JSON.stringify(trimLevel(P.views[k].data, level)));
    }
  }));
  const tools = Object.keys(P.tools).map((n) => ({
    name: n, description: 'fake ' + n, inputSchema: { type: 'object', properties: {} }, source: P.tools[n].source,
    run: (input) => JSON.parse(JSON.stringify(P.tools[n].data))
  }));
  (s.extraTools || []).forEach((t) => tools.push({ name: t.name, description: t.description || 'fake', inputSchema: t.inputSchema, source: 'fake', run: () => t.result || {} }));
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
  const rec = { calls: 0, turns: [], opts: [], toolNames: [], viewEnum: null, viewText: '', results: [], toolErrors: [] };
  const limits = s.limits !== undefined ? s.limits : { tools: { maxCount: s.maxCount || 0 }, maxPromptBytes: 200000 };
  warned = [];
  const sample = async (turns, opts) => {
    if (typeof turns === 'string') return { text: 'ok' };      // a try for a newer model: NEWEST below covers those
    rec.calls++;
    rec.turns.push(turns);
    rec.opts.push({ model: opts.model, modelTier: opts.modelTier, effort: opts.effort, tools: !!opts.tools });
    if (s.fails && s.fails[rec.calls - 1]) throw s.fails[rec.calls - 1];
    Limits.request(turns, opts, limits);
    const results = [];
    if (opts.tools) {
      rec.toolNames = opts.tools.map((t) => t.name);
      const gv = opts.tools.find((t) => t.name === 'get_view');
      rec.viewEnum = gv ? gv.inputSchema.properties.view.enum : null;
      rec.viewText = gv ? gv.description : '';
      for (const c of (s.calls || [])) {
        const t = opts.tools.find((x) => x.name === c.tool);
        if (!t) { rec.toolErrors.push('no tool ' + c.tool); continue; }
        try { const r = Limits.result(await t.execute(c.input || {})); results.push(r); rec.results.push(r); }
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
  if (limits) sample.limits = async () => limits;
  const ask = A.createAsk(Object.assign({ sample, today: () => '8 Dec 2026', viewNow: () => ({ tab: s.view, filters: { month: 'Nov 2026' } }) }, pg));
  if (s.history) for (const h of s.history) await ask.send(h.q, {});
  const res = await ask.send(s.question, {});
  return {
    calls: rec.calls, lead: (rec.turns[rec.turns.length - 1] || [{ content: '' }])[0].content, turns: rec.turns[rec.turns.length - 1] || [],
    opts: rec.opts, toolNames: rec.toolNames, viewEnum: rec.viewEnum, viewText: rec.viewText, warned: warned, toolErrors: rec.toolErrors, results: rec.results,
    res: res, status: ask.status()
  };
}
"""

UNIT = r"""
const A = require(process.argv[1]), Limits = require(process.argv[2]);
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
      const r = A.checkAnswer(c.text, { ledger: led, questions: c.questions || [], rules: c.rules || '', allowEstimates: !!c.allowEstimates }); r.meta = A.checkMeta(r); return r; }
    case 'tool': { const t = A.wrapTool(Object.assign({ name: c.name || 'fake_tool', description: 'fake', source: 'fake file',
        run: () => c.result, period: c.period ? () => c.period : undefined },
        c.trim ? { trim: c.trim.map((k) => (o) => { delete o[k]; return 'left out ' + k; }) } : {}));
      const seen = []; const w = A.wrapTool(Object.assign({}, { name: t.name, description: 'fake', source: 'fake file', run: () => JSON.parse(JSON.stringify(c.result)),
        period: c.period ? () => c.period : undefined }, c.trim ? { trim: c.trim.map((k) => (o) => { delete o[k]; return 'left out ' + k; }) } : {}), (e) => seen.push(e));
      const r = await w.execute({}); return { result: r, recorded: seen.length, bytes: Buffer.byteLength(JSON.stringify(r)) }; }
    case 'tooldef': return A.checkToolDef({ name: c.name, description: 'fake', source: 'fake', run: () => ({}) }).name;
    case 'buildTools': { const views = c.views.map((k) => ({ key: k, label: k + (c.labelNote || ''), source: 'f', snapshot: () => ({ period: 'p' }) }));
      const defs = c.tools.map((n) => ({ name: n, description: 'f', source: 'f', run: () => ({ period: 'p' }) }));
      return A.buildTools(views, {}, defs, null, c.maxCount).map((t) => ({ name: t.name, text: t.description, textBytes: Buffer.byteLength(t.description), enumv: t.name === 'get_view' ? t.inputSchema.properties.view.enum : null })); }
    case 'snapshot': { const views = c.views.map((k) => ({ key: k, label: k, source: 'f', snapshot: (p, lvl) => {
        if (k === c.throwView) throw new Error('fake read failed');
        if (k === c.emptyView) return { units: 0, rows: [] };
        return { period: 'p', rows: Array.from({ length: Math.max(1, c.rows >> lvl) }, (_, i) => 'fake row ' + i + ' ' + 'x'.repeat(c.pad || 10)) }; } }));
      const s = A.fitSnapshot(views, c.max); return s ? { level: s.detail_level, keys: Object.keys(s.views), bytes: Buffer.byteLength(JSON.stringify(s)), data: s.views } : null; }
    case 'session': {
      let sent = '';
      const toolErr = [];
      const views = c.views.map((v) => ({ key: v.key, label: v.key, source: 'fake file', snapshot: () => JSON.parse(JSON.stringify(v.data)) }));
      const sample = async (turns, opts) => {
        if (typeof turns === 'string') return { text: 'ok' };
        sent = turns[0].content;
        Limits.request(turns, opts, c.limits);
        if (opts.tools) for (const k of (c.read || [])) { try { await opts.tools[0].execute({ view: k }); } catch (e) { toolErr.push(String(e.code)); } }
        if (c.cut) { const e = new Error('cancelled'); e.code = 'cancelled'; e.text = c.cut; throw e; }
        return { text: c.answer, modelApplied: opts.model };
      };
      sample.limits = async () => c.limits;
      const ask = A.createAsk({ sample, views, allowEstimates: !!c.allowEstimates, today: () => '8 Dec 2026',
        viewNow: c.viewNow ? () => c.viewNow : undefined,
        rules: { skeleton: 'Answer first. {{mode}}', page: c.rulesPage || 'Fake page block.', pageName: 'Fake' } });
      const res = await ask.send(c.question || 'q', {});
      const at = sent.indexOf('DATA SNAPSHOT (');
      return { res, toolErr, snap: at >= 0 ? JSON.parse(sent.slice(sent.indexOf('{', at))) : null };
    }
    case 'rulesDoc': return A.parseRulesDoc(c.md);
    case 'buildRules': return A.buildRules(c.o);
    case 'lint': return A.lintRules(c.text, c.forecasts);
    case 'turns': { const r = A.buildTurns(c.lead, c.history, c.q, c.max); return r ? { n: r.turns.length, dropped: r.dropped, head: r.turns[0].content.slice(-120), bytes: r.turns.reduce((t, x) => t + Buffer.byteLength(x.content), 0) } : null; }
    case 'md': return A.mdHtml(c.text);
    case 'copy': return A.copyPayload(c.text);
    case 'err': { const e = new Error(c.code); e.code = c.code; if (c.reason) e.reason = c.reason; return A.describeError(e, (x) => 'REF-' + x); }
    case 'who': return A.answeredBy(c.res, A.MODEL.id);
    case 'model': return Object.assign({ label: A.modelName(A.MODEL.id) }, A.MODEL);
    case 'next': return c.ids.map((id) => ({ name: A.modelName(id), next: A.nextModels(id) }));
    case 'stale': {
      let release; const gate = new Promise((r) => { release = r; });
      const sample = async () => { await gate; return { text: 'old answer 999', modelApplied: A.MODEL.id }; };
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
    p = subprocess.run([node(), "-e", driver, str(MODULE), str(LIMITS)], input=json.dumps(job), capture_output=True, text=True, encoding="utf-8", timeout=120)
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
        self.assertRegex(r["res"]["meta"], r"^Answered by Opus [\d.]+ \u00b7 High\.$")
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
               "Assumption: next FW sells like the last 3 seasons; 24FW has a gap month. Suggested units, rounded: S 44, M 72, L 84 of 200.")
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
        c = self.ok(r)
        self.assertEqual(r["toolErrors"], [])
        self.assertTrue({"5", "2", "2.5", "31", "412", "120", "3.4"} <= set(c["figures"]["verified"]), c["figures"])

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
        # G2 round 1 L7: the verb counts anywhere in the name; store, share and order are read words.
        for name in ("send_email", "email_supplier", "post_message", "save_note", "update_price", "whatsapp", "gmail_send", "draft_and_send", "set_sizes", "sync_orders"):
            self.assertEqual(unit({"fn": "tooldef", "name": name})[0].get("error"), "tool_def", name)
        for name in ("sales_by_attribute", "store_sales", "share_by_size", "order_lines"):
            self.assertEqual(unit({"fn": "tooldef", "name": name})[0], name)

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
        c = self.ok(r)
        self.assertEqual(c["figures"]["verified"], ["S$1,250.00", "34"])
        self.assertTrue(r["res"]["text"].startswith("Draft reminder (not sent)"))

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
        r2 = scenarios({"page": "hub", "view": "issues", "question": "Which style sold most?", "fails": [{"code": "tools_unavailable", "message": "fake: no tools here"}],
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
                       "answer": "Marketing spend is not in the data: AutoCount does not hold it. Tell me the figure and I will use it, labelled."})[0]
        c = self.ok(r)
        self.assertEqual(sum(len(v) for v in c["figures"].values()), 0)
        self.assertEqual(c["firstLine"], "Marketing spend is not in the data: AutoCount does not hold it. Tell me the figure and I will use it, labelled.")
        self.assertRegex(r["res"]["meta"], r"^Answered by Opus [\d.]+ \u00b7 High\.$")

    def test_h3_not_in_the_data_without_a_hint_fails(self):
        r = scenarios({"page": "hub", "view": "home", "question": self.Q, "answer": "Marketing spend is not in the data."})[0]
        self.assertFalse(r["res"]["check"]["ok"])
        self.assertEqual(r["res"]["check"]["missingNoHint"], ["Marketing spend is not in the data."])

    def test_h5_figures_stated_in_the_page_rules_count_with_their_wording(self):
        r = scenarios({"page": "hub", "view": "buying", "question": "How far ahead do we order?", "answer": "About 9 months ahead, so the base data will be that old."},
                      {"page": "stock", "view": "buying", "question": "How far ahead do we order?", "answer": "About 9 months ahead."},
                      {"page": "hub", "view": "buying", "question": "How far ahead do we order?", "answer": "About 9 weeks ahead."})
        self.assertEqual(self.ok(r[0])["figures"]["rules"], ["9"])
        self.assertEqual(r[1]["res"]["check"]["figures"]["unverified"], ["9"])   # not in the stock page's rules
        self.assertEqual(r[2]["res"]["check"]["figures"]["unverified"], ["9"])   # the rules say 9 months, not 9 weeks (L2)

    def test_h4_estimate_only_when_asked_and_labelled(self):
        # Ruling 4: worked out by analysis, labelled as an estimate (Hub only).
        ans = "**Estimate** (your 6% of sales, Nov 2026 sales {{r0.sales_sgd|sgd}}): about S$2,893 of marketing spend."
        r = scenarios({"page": "hub", "view": "home", "question": "Estimate marketing spend at 6% of Nov sales",
                       "calls": [{"tool": "get_view", "input": {"view": "home"}}], "answer": ans})[0]
        c = self.ok(r)
        self.assertEqual(c["figures"]["given"], ["6%"])
        self.assertEqual(c["figures"]["labelled"], ["S$2,893"])
        self.assertIn("Worked out, not read from the data (marked as a suggestion, forecast or estimate): S$2,893.", r["res"]["meta"])
        self.assertIn("Taken from your message, not found in the data: 6%.", r["res"]["meta"])


HUB_METRICS = ROOT / "dashboards" / "hub" / "hub_metrics.js"
HUB_FIXTURE = ROOT / "tests" / "fixtures" / "hub_metrics.fake.fixture"

# The Hub's Home view as the private page builds it (#246 slice 3): the figures plus `summary`, the
# headline and line Home shows, from hub_metrics.homeSummary on the same month and channels. Runs the
# real summary on the fake fixture and the real engine, in tools mode and in snapshot mode.
NEWEST_DRIVER = r"""
const A = require(process.argv[1]), Limits = require(process.argv[2]);
console.warn = () => {};
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', async () => {
  const out = [];
  for (const s of JSON.parse(input).scenarios) out.push(await run(s));
  process.stdout.write(JSON.stringify(out));
});
const idle = () => new Promise((r) => setTimeout(r, 15));
// The real rule for a named model: modelApplied is that name when it answered; any other name runs on the tier, with no error.
async function run(s) {
  const kept = Object.assign({}, s.kept), log = [];
  const storage = s.storage === 'none' ? null : s.storage === 'blocked'
    ? { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); } }
    : { getItem: (k) => (k in kept ? kept[k] : null), setItem: (k, v) => { kept[k] = String(v); } };
  let step = {}, inFlight = 0, most = 0, release = null;
  const sample = async (turns, opts) => {
    const isTry = typeof turns === 'string';
    log.push(Object.assign({ isTry }, isTry ? { text: turns, opts } : { model: opts.model, modelTier: opts.modelTier, effort: opts.effort }));
    if (isTry) { inFlight++; most = Math.max(most, inFlight); }
    try {
      Limits.request(turns, opts, limits);
      await null;
      if (isTry && step.hang) await new Promise((r) => { release = r; });
      const code = (step.fails || {})[opts.model] || (isTry && step.tryFails);
      if (code) { const e = { code, message: 'fake refusal' }; throw e; }
      if (!isTry && step.releaseDuring) { release(); await idle(); }      // the waiting try ends while this answer is being written
      const ok = (step.works || []).indexOf(opts.model) >= 0;
      return ok ? { text: 'ok', truncated: false, modelTierApplied: 'complex', modelApplied: opts.model }
        : { text: 'ok', truncated: false, modelTierApplied: step.tier || opts.modelTier };
    } finally { if (isTry) inFlight--; }
  };
  const limits = { tools: { maxCount: 0 }, maxPromptBytes: 200000 };
  sample.limits = async () => limits;
  const make = () => A.createAsk({ sample, storage, today: () => step.day, views: [{ key: 'v', label: 'v', source: 'f', snapshot: () => ({ period: 'p' }) }],
    guard: s.guard ? () => ({ blocked: true, text: 'no' }) : null, rules: { skeleton: 'Answer first. {{mode}}', page: 'p' } });
  step = s.steps[0];
  let ask = make();
  const out = { atOpen: ask.status(), steps: [] };
  await idle();
  out.callsAtOpen = log.length;
  for (step of s.steps) {
    if (step.reload) { ask = make(); out.reopened = ask.status(); }
    const from = log.length;
    const res = await ask.send('a private question', {});
    const status = ask.status();
    await idle();
    if (step.release && release) { release(); await idle(); }
    const mine = log.slice(from);
    out.steps.push({ meta: res.meta, warn: res.warn, error: res.error || '', off: !!res.off, status,
      asked: mine.filter((x) => !x.isTry).map((x) => x.model), sent: mine.filter((x) => !x.isTry), tries: mine.filter((x) => x.isTry).map((x) => x.opts.model),
      tryCalls: mine.filter((x) => x.isTry), first: mine.length ? mine[0].isTry : null });
  }
  out.most = most; out.kept = kept;
  return out;
}
"""


class TestNewestOpus(T):
    """The chat follows the newest Opus by itself and names the model that really answered (INT-AUT292-014)."""

    @classmethod
    def setUpClass(cls):
        cls.known = unit({"fn": "model"})[0]
        major, minor = (cls.known["label"].split(" ")[1].split(".") + ["0"])[:2]
        cls.major, cls.minor = int(major), int(minor)

    def opus(self, step):
        """The id and name of the Opus that is `step` minor versions after the known one."""
        return f"claude-opus-{self.major}-{self.minor + step}", f"Opus {self.major}.{self.minor + step}"

    def run_steps(self, *steps, **kw):
        steps = [dict({"day": "23 Dec 2026", "works": [self.known["id"]]}, **x) for x in steps]
        return run_js(NEWEST_DRIVER, {"scenarios": [dict({"steps": steps}, **kw)]})[0]

    def test_the_names_tried_are_few_and_newest_first(self):
        five, next_major, long = unit({"fn": "next", "ids": ["claude-opus-7-2", "claude-opus-8", "claude-opus-7-9"]})[0]
        self.assertEqual(five, {"name": "Opus 7.2", "next": ["claude-opus-8", "claude-opus-7-6", "claude-opus-7-5", "claude-opus-7-4", "claude-opus-7-3"]})
        self.assertEqual((next_major["name"], next_major["next"][0], next_major["next"][-1]), ("Opus 8", "claude-opus-9", "claude-opus-8-1"))
        self.assertEqual(long["next"][-1], "claude-opus-7-10")

    def test_a_newer_opus_is_picked_up_and_shown(self):
        new, name = self.opus(1)
        works = [self.known["id"], new]
        r = self.run_steps({"works": works}, {"works": works}, {"works": works, "reload": True, "day": "24 Dec 2026"})
        a, b, c = r["steps"]
        self.assertEqual(a["asked"], [self.known["id"]])
        self.assertFalse(a["first"], "the person's question goes first; the tries follow its answer")
        self.assertEqual(a["tries"][-1], new)
        self.assertEqual((b["asked"], b["tries"]), ([new], []))
        self.assertIn(f"Answered by {name} \u00b7 High.", b["meta"])
        self.assertEqual(b["status"], f"{name} \u00b7 High, uses your Claude usage")
        self.assertEqual({k: b["sent"][0][k] for k in ("modelTier", "effort")}, {"modelTier": "complex", "effort": "high"})
        self.assertEqual(r["reopened"], b["status"], "remembered in this browser")
        self.assertEqual(c["asked"], [new])
        self.assertNotIn(new, c["tries"], "the next day looks past the one in use")
        self.assertIn(self.opus(2)[0], c["tries"])

    def test_the_tries_are_small_cheap_and_one_at_a_time(self):
        r = self.run_steps({})
        tries = r["steps"][0]["tryCalls"]
        self.assertEqual(len(tries), 5)
        self.assertEqual(r["most"], 1)
        for t in tries:
            self.assertEqual({k: v for k, v in t["opts"].items() if k != "model"}, {"modelTier": "quick", "effort": "low", "cache": False})
            self.assertLess(len(t["text"]), 40)
            self.assertNotIn("private", t["text"])

    def test_no_newer_opus_keeps_the_known_one(self):
        r = self.run_steps({}, {}, {"reload": True})
        self.assertEqual([s["asked"] for s in r["steps"]], [[self.known["id"]]] * 3)
        for s in r["steps"]:
            self.assertIn(f"Answered by {self.known['label']} \u00b7 High.", s["meta"])
            self.assertFalse(s["warn"])

    def test_the_tries_run_at_most_once_a_day_and_never_on_opening(self):
        r = self.run_steps({}, {}, {"reload": True}, {"day": "24 Dec 2026"}, {"day": "24 Dec 2026", "reload": True})
        self.assertEqual(r["callsAtOpen"], 0)
        self.assertEqual([len(s["tries"]) for s in r["steps"]], [5, 0, 0, 5, 0])
        blocked = self.run_steps({}, guard=True)
        self.assertEqual((blocked["steps"][0]["asked"], blocked["steps"][0]["tries"]), ([], []), "a question the page answers itself asks Claude nothing")

    def test_without_browser_storage_it_still_works(self):
        new, name = self.opus(2)
        works = [self.known["id"], new]
        for storage in ("none", "blocked"):
            r = self.run_steps({"works": works}, {"works": works}, storage=storage)
            self.assertEqual([s["asked"] for s in r["steps"]], [[self.known["id"]], [new]], storage)
            self.assertEqual(r["steps"][1]["tries"], [], storage)
            self.assertIn(name, r["steps"][1]["status"])

    def test_a_remembered_opus_that_stops_working_falls_back(self):
        new, name = self.opus(1)
        works = [self.known["id"], new]
        r = self.run_steps({"works": works}, {"works": works}, {}, {})
        lost, after = r["steps"][2:]
        self.assertEqual(lost["asked"], [new], "Claude's own fallback answers this one, so it is not asked twice")
        self.assertTrue(lost["meta"].startswith("Claude's most capable model answered, and Claude did not say which one. " + name + " was not available"), lost["meta"])
        self.assertTrue(lost["warn"])
        self.assertEqual(lost["status"], "Claude's most capable model (name not given), uses your Claude usage")
        self.assertEqual(after["asked"], [self.known["id"]])
        self.assertIn(f"Answered by {self.known['label']} \u00b7 High.", after["meta"])

    def test_a_remembered_opus_on_hold_asks_the_known_one_instead(self):
        # Claude refuses a model the viewer's access is held for; the chat must not switch itself off for that.
        new, _ = self.opus(1)
        works = [self.known["id"], new]
        r = self.run_steps({"works": works}, {"works": works, "fails": {new: "sampling_disabled"}})
        self.assertEqual(r["steps"][1]["asked"], [new, self.known["id"]])
        self.assertEqual((r["steps"][1]["error"], r["steps"][1]["off"]), ("", False))
        off = self.run_steps({"fails": {self.known["id"]: "sampling_disabled"}})["steps"][0]
        self.assertEqual((off["asked"], off["off"], off["tries"]), ([self.known["id"]], True, []))

    def test_a_refused_or_slow_try_never_touches_the_answer(self):
        r = self.run_steps({"tryFails": "rate_limited"}, {})
        self.assertEqual([(len(s["tries"]), s["error"]) for s in r["steps"]], [(1, ""), (0, "")], "a refusal ends the tries for the day")
        r = self.run_steps({"hang": True}, {"release": True})
        self.assertEqual([s["asked"] for s in r["steps"]], [[self.known["id"]]] * 2, "answers come back while a try is still waiting")
        # One name on hold says nothing about the others.
        new, _ = self.opus(1)
        works = [self.known["id"], new]
        r = self.run_steps({"works": works, "fails": {f"claude-opus-{self.major + 1}": "sampling_disabled"}}, {"works": works})
        self.assertEqual(r["steps"][1]["asked"], [new])

    def test_a_late_answer_from_the_old_opus_does_not_undo_the_find(self):
        new, _ = self.opus(1)
        works = [self.known["id"], new]
        r = self.run_steps({"works": works, "hang": True}, {"works": works, "releaseDuring": True}, {"works": works})
        self.assertEqual(r["steps"][1]["asked"], [self.known["id"]])
        self.assertEqual(r["steps"][2]["asked"], [new])

    def test_a_name_shows_only_once_it_has_answered(self):
        r = self.run_steps({"works": []}, {"works": [], "tier": "default"})
        self.assertEqual(r["atOpen"], "Newest Opus \u00b7 High, uses your Claude usage")
        self.assertEqual([s["status"].split(",")[0] for s in r["steps"]],
                         ["Claude's most capable model (name not given)", "Claude's everyday model (name not given)"])
        for s in r["steps"]:
            self.assertNotIn("Answered by Opus", s["meta"])

    def test_what_the_browser_keeps_is_checked_before_use(self):
        r = self.run_steps({})
        key = list(r["kept"])[0]
        self.assertEqual(json.loads(r["kept"][key]), {"id": self.known["id"], "day": "23 Dec 2026"}, "a model name and a day, nothing else")
        for kept in ("not json", "null", '{"id": 7}', '{"id": "claude-haiku-9-9"}', '{"id": "claude-opus-1-0"}', '{"id": "<b>claude-opus-9</b>"}'):
            r = self.run_steps({}, kept={key: kept})
            self.assertEqual((r["atOpen"].split(" \u00b7")[0], r["steps"][0]["asked"]), ("Newest Opus", [self.known["id"]]), kept)


HOME_DRIVER = r"""
const A = require(process.argv[1]);
const H = require(process.argv[2]), Limits = require(process.argv[3]);
let input = '';
process.stdin.on('data', (c) => { input += c; });
process.stdin.on('end', async () => {
  const job = JSON.parse(input);
  const model = H.parseItemDays(job.itemDays), feed = H.parseMarginFeed(job.feed);
  const blocks = A.parseRulesDoc(job.rulesDoc);
  const sel = { month: '2026-11', channels: ['esales'] };
  const s = H.homeSummary(model, feed, sel);
  const shown = s.headline + ' ' + s.line;          // what Home shows above its numbers
  const t = H.homeTiles(model, feed, sel);
  const home = { key: 'home', label: 'Home', source: 'fake item days; fake margin feed', snapshot: (p, level) => {
    const out = { period: t.period.from + ' to ' + t.period.to, summary: shown };
    if (level <= 1) out.tiles = t.tiles.map((x) => ({ figure: x.label, sgd: x.cents == null ? null : x.cents / 100 }));
    return out;
  } };
  const views = [home];
  const out = { shown, levels: [] };
  for (let lvl = 0; lvl < 4; lvl++) out.levels.push(A.snapshotAll(views, lvl).views.home.data.summary);
  for (const mode of ['tools', 'snapshot']) {
    out[mode] = [];
    for (const answer of job.answers) {
      let got = null;
      const sample = async (turns, opts) => {
        if (typeof turns === 'string') return { text: 'ok' };
        Limits.request(turns, opts, mode === 'tools' ? { tools: { maxCount: 0 } } : null);
        if (opts.tools) got = await opts.tools.find((x) => x.name === 'get_view').execute({ view: 'home' });
        else { const lead = turns[0].content, at = lead.indexOf('DATA SNAPSHOT ('); got = JSON.parse(lead.slice(lead.indexOf('{', at))).views.home.data; }
        return { text: answer.split('{{shown}}').join(shown), modelApplied: opts.model };
      };
      sample.limits = async () => (mode === 'tools' ? { tools: { maxCount: 0 }, maxPromptBytes: 200000 } : null);
      if (mode === 'snapshot') sample.limits = async () => { const e = new Error('no tools'); e.code = 'tools_unavailable'; throw e; };
      const ask = A.createAsk({ sample, views, today: () => '10 Nov 2026', allowEstimates: true,
        rules: { skeleton: blocks.skeleton, page: blocks.page_hub, pageName: 'Fake hub' } });
      const res = await ask.send('How is November going?', {});
      out[mode].push({ summary: got && got.summary, ok: res.check.ok, unverified: res.check.figures.unverified, snapshotMode: res.snapshotMode });
    }
  }
  process.stdout.write(JSON.stringify(out));
});
"""


class TestHomeSummaryInTheView(T):
    """Home's get_view result carries the page's own headline and line, so Claude and the page say the same thing."""

    @classmethod
    def setUpClass(cls):
        fx = json.loads(HUB_FIXTURE.read_text(encoding="utf-8"))["main"]
        job = {"itemDays": fx["item_days"], "feed": fx["feed"], "rulesDoc": FAKE_RULES.read_text(encoding="utf-8"),
               "answers": ["{{shown}}", "November is 45.6% behind October so far."]}
        p = subprocess.run([node(), "-e", HOME_DRIVER, str(MODULE), str(HUB_METRICS), str(LIMITS)], input=json.dumps(job),
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        if p.returncode != 0:
            raise AssertionError("node failed: " + p.stderr[-2000:])
        cls.r = json.loads(p.stdout)

    def test_the_view_carries_the_sentence_home_shows(self):
        shown = self.r["shown"]
        self.assertTrue(shown.startswith("November is 45.5% behind October so far. S$600.00 net sales"), shown)
        for mode in ("tools", "snapshot"):
            self.assertEqual(self.r[mode][0]["summary"], shown, f"{mode}: Claude reads the same sentence")
        self.assertTrue(self.r["snapshot"][0]["snapshotMode"])
        self.assertEqual(self.r["levels"], [shown] * 4, "kept at every snapshot detail level")

    def test_repeating_the_page_sentence_passes_the_figure_check(self):
        for mode in ("tools", "snapshot"):
            self.assertEqual((self.r[mode][0]["ok"], self.r[mode][0]["unverified"]), (True, []), f"{mode}: every figure in it is read")

    def test_a_changed_figure_is_still_flagged(self):
        for mode in ("tools", "snapshot"):
            self.assertEqual((self.r[mode][1]["ok"], self.r[mode][1]["unverified"]), (False, ["45.6%"]), mode)


class TestProvenance(T):
    """Every number in an answer must match the data Claude read, the viewer's words, or arithmetic on shown figures."""

    DATA = [{"period": "2026-08-01 to 2026-12-07", "rows": [{"size": "S", "units": 37}, {"size": "M", "units": 52}, {"size": "L", "units": 71}],
             "fee_sgd": -120.5, "margin": 0.329, "item": "FK-1001", "label": "5 of 40 shown"}]

    def check(self, text, **kw):
        return unit(dict({"fn": "check", "data": self.DATA, "text": text}, **kw))[0]

    def test_p15_money_inside_a_data_sentence_is_a_figure_not_a_word(self):
        # A sentence in the data (Home's summary line) holds money with a thousands comma. Its pieces must
        # not become known words: a known "S$1" cut the answer's S$1,100.00 down to an unverified "100.00".
        data = [{"period": "2026-11-01 to 2026-11-10", "summary": "S$600.00 net sales, against S$1,100.00 and -S$10.00 in fees."}]
        ok = unit({"fn": "check", "data": data, "text": "Net sales were S$600.00, against S$1,100.00; fees were -S$10.00."})[0]
        self.assertEqual((ok["ok"], ok["figures"]["unverified"]), (True, []), json.dumps(ok["figures"]))
        bad = unit({"fn": "check", "data": data, "text": "Net sales were S$1,200.00."})[0]
        self.assertEqual(bad["figures"]["unverified"], ["S$1,200.00"])

    def money_check(self, summary, text):
        data = [{"period": "2026-11-01 to 2026-11-10", "summary": summary}]
        return unit({"fn": "check", "data": data, "text": text})[0]["figures"]

    def test_p16_a_range_dash_between_two_amounts_is_not_a_minus(self):
        # "S$100-S$200" is a range: S$200 stays positive, so a signed "-S$200" in the answer is not in the data.
        f = self.money_check("Range S$100-S$200 a pair.", "Pairs sell for S$100 to S$200.")
        self.assertEqual(f["unverified"], [], json.dumps(f))
        self.assertEqual(self.money_check("Range S$100-S$200 a pair.", "The change was -S$200.")["unverified"], ["-S$200"])

    def test_p17_a_spaced_dash_before_an_amount_is_a_separator(self):
        # "Sales - S$500" is a label and an amount, not minus 500.
        self.assertEqual(self.money_check("Sales - S$500 net.", "Sales were S$500.")["unverified"], [])
        self.assertEqual(self.money_check("Sales - S$500 net.", "Sales fell by -S$500.")["unverified"], ["-S$500"])
        # An attached dash after a space or at the start is still a minus.
        self.assertEqual(self.money_check("Fees -S$10.00 and refunds:-S$4.00.", "Fees -S$10.00, refunds -S$4.00.")["unverified"], [])

    def test_p18_other_currency_prefixes_are_figures_not_words(self):
        # A known word "HK$1" (or "A$2", "~S$3") would cut the answer's HK$1,100.00 down to an unverified "100.00".
        summary = "HK$1,100.00 in Hong Kong, A$2,200.00 in Australia, ~S$3,300.00 at home, €4,400.00 and £5,500.00 abroad."
        f = self.money_check(summary, "HK$1,100.00, A$2,200.00, ~S$3,300.00, €4,400.00 and £5,500.00.")
        self.assertEqual(f["unverified"], [], json.dumps(f))

    def test_p1_figures_from_the_data_pass(self):
        c = self.check("L sold 71 and M 52 (1 Aug to 7 Dec 2026). Fees S$120.50. Margin 32.9%. 5 of 40 shown. FK-1001.")
        self.assertTrue(c["ok"], c)
        self.assertEqual(c["figures"]["unverified"], [])
        self.assertEqual(c["figures"]["verified"], ["71", "52", "S$120.50", "32.9%"])   # "5 of 40 shown" is a data string, cut whole

    def test_p2_dates_seasons_and_list_numbers_are_not_figures(self):
        c = self.check("1. Since 2026-08-01, 26FW to date, as of 19:00 on 8 Dec 2026, week W49, Q4 2026:\n2. L sold 71.")
        self.assertTrue(c["ok"], c)
        self.assertEqual(c["figures"]["verified"], ["71"])

    def test_p3_dates_inside_the_data_do_not_excuse_small_numbers(self):
        # "2026-08-01 to 2026-12-07" must not put 1, 8 or 12 in the ledger.
        c = self.check("L sold 71, and 12 more were held back.")
        self.assertEqual(c["figures"]["unverified"], ["12"])

    def test_p4_shares_and_totals_are_checked_arithmetic(self):
        good = "| Size | Units | Share |\n|---|---|---|\n| S | 37 | 23.1% |\n| M | 52 | 32.5% |\n| L | 71 | 44.4% |\n| Total | 160 | 100% |"
        bad = good.replace("44.4%", "46.0%").replace("| 160 |", "| 170 |")
        g, b = self.check(good), self.check(bad)
        self.assertTrue(g["ok"], g)
        # The total of a column that holds an untraced figure is not traced either (it was excused before).
        self.assertEqual(sorted(b["figures"]["unverified"]), ["100%", "170", "46.0%"])
        # A total row with any name is the sum of the traced figures above it.
        self.assertTrue(self.check("| Size | Units |\n|---|---|\n| S | 37 |\n| M | 52 |\n| L | 71 |\n| Men's tops | 160 |")["ok"])

    def test_p5_rounding_is_half_a_unit_of_the_shown_place(self):
        self.assertTrue(self.check("Margin 33% or 32.9%.")["ok"])
        self.assertEqual(self.check("Margin 32.8%.")["figures"]["unverified"], ["32.8%"])
        self.assertEqual(self.check("Units 72.")["figures"]["unverified"], ["72"])

    def test_p6_viewer_numbers_are_given(self):
        c = self.check("At your 20% growth: 71 becomes about 85.", questions=["use 20% growth on L"], allowEstimates=False)
        self.assertEqual(c["figures"]["given"], ["20%"])
        self.assertEqual(c["figures"]["unverified"], ["85"])      # unlabelled worked-out figure
        c2 = self.check("**Forecast** at your 20% growth: 71 becomes about 85.", questions=["use 20% growth on L"], allowEstimates=True)
        self.assertEqual(c2["figures"]["labelled"], ["85"])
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


    def test_p10_digit_only_strings_in_the_data_are_not_cut_out_of_answer_figures(self):
        # G2 round 1 F3: waist and kids sizes ("30", "32", "110") cut "S$4,308" down to "S$4" and "8", and "1106" to "6".
        data = [{"period": "2026-08-01 to 2026-12-07", "rows": [{"size": "30", "units": 4}, {"size": "32", "units": 8}, {"size": "110", "units": 6}]}]
        for text, bad in (("Marketing spend was S$4,308 in Nov.", "S$4,308"),
                          ("Shopee sales were S$30 thousand and margin 32%.", "S$30 thousand"),
                          ("We sold 1106 units of kids tops.", "1106")):
            c = unit({"fn": "check", "data": data, "text": text})[0]
            self.assertIn(bad, c["figures"]["unverified"], (text, c["figures"]))
            self.assertFalse(c["ok"], text)
        # Known strings with a letter are still cut, as whole tokens only.
        c = unit({"fn": "check", "data": [{"period": "p", "item": "FK-1001"}], "text": "FK-1001 is in; FK-10012 is not."})[0]
        self.assertEqual(c["codes"], ["FK-10012"])

    def test_p11_a_stated_sign_must_match_the_data(self):
        # G2 round 1 L1: a fee of -120.50 stated as a rebate of +S$120.50 passed.
        self.assertEqual(self.check("Fees gave us a rebate of +S$120.50.")["figures"]["unverified"], ["+S$120.50"])
        self.assertTrue(self.check("Fees were -S$120.50.")["ok"])
        self.assertTrue(self.check("- 71 units of L")["ok"])          # a list dash is not a sign

    def test_p12_page_rules_figures_count_only_with_their_wording(self):
        # G2 round 1 L2: every number in the page rules (0, 1, 2, 3 ...) used to count as given.
        rules = "Margin n/a when Sales is 0 or less. Weights 3:2:1. Orders go out about 9 months ahead."
        data = [{"period": "p", "units": 37}]
        c = unit({"fn": "check", "data": data, "text": "Stock now: 0 units of FAKE TOP.", "rules": rules})[0]
        self.assertEqual(c["figures"]["unverified"], ["0"])
        c2 = unit({"fn": "check", "data": data, "text": "Weighted 3:2:1, and we order about 9 months ahead.", "rules": rules})[0]
        self.assertTrue(c2["ok"], c2)
        self.assertEqual(c2["figures"]["rules"], ["3:2:1", "9"])

    def test_p13_years_are_dates_but_money_and_counts_are_figures(self):
        # G2 round 1 L3: "S$2025" and "2030 pairs" were taken as years and never checked.
        c = self.check("Fees were S$2025 last month and 2030 pairs went out in 2026.")
        self.assertEqual(sorted(c["figures"]["unverified"]), ["2030", "S$2025"])

    def test_p14_a_viewers_figure_is_checked_against_the_data_and_named(self):
        # G2 round 1 L4: "Did we sell 500?" then "Yes, we sold 500" passed silently.
        c = self.check("Yes, we sold 500 units of L in 26FW.", questions=["Did we sell 500 units of L in 26FW?"])
        self.assertEqual(c["figures"]["given"], ["500"])
        self.assertIn("Taken from your message, not found in the data: 500.", c["meta"])
        c2 = self.check("Yes, L sold 71.", questions=["Did L sell 71?"])
        self.assertEqual((c2["figures"]["verified"], c2["figures"]["given"], c2["meta"]), (["71"], [], ""))


class TestLabels(T):
    """G2 round 1 F2: a suggestion, forecast, estimate or assumption label covers only worked-out figures. An actual the
    data does not hold is flagged whatever label sits near it (Hub, allowEstimates on)."""

    DATA = [{"period": "2026-08-01 to 2026-12-07", "rows": [{"size": "S", "units": 37}, {"size": "M", "units": 52}, {"size": "L", "units": 71}]}]

    def check(self, text, **kw):
        return unit(dict({"fn": "check", "data": self.DATA, "text": text, "allowEstimates": True}, **kw))[0]

    def test_a_heading_does_not_cover_an_actual_below_it(self):
        for text, bad in (("## Forecast for 27SS\n\n26FW sold 9,999 units online (sales lines), so we expect growth.", "9,999"),
                          ("Answer first: L leads.\n\n### Assumptions\n\nShopee net sales in Nov were S$123,456.78.", "S$123,456.78")):
            c = self.check(text)
            self.assertFalse(c["ok"], text)
            self.assertEqual((c["figures"]["labelled"], c["figures"]["unverified"]), ([], [bad]), text)

    def test_a_label_word_covers_only_figures_after_it_in_its_clause_with_no_actual_word(self):
        for text, bad in (("Assuming nothing changes, 26FW sold 9,999 units online.", "9,999"),
                          ("Nov sales were S$9,999 (estimated from the feed).", "S$9,999"),
                          ("We sold 9,999 units; I suggest keeping L at 40%.", "9,999"),
                          ("Last season sold 9,999 units, so the projection is flat.", "9,999"),
                          ("Forecast 27SS: 9,999 units sold online in 26FW.", "9,999")):
            c = self.check(text)
            self.assertIn(bad, c["figures"]["unverified"], text)
        self.assertEqual(self.check("We sold 9,999 units; I suggest keeping L at 40%.")["figures"]["labelled"], ["40%"])
        c = self.check("L sold 71 last season, so the forecast for 27SS is 85.")
        self.assertTrue(c["ok"], c)
        self.assertEqual((c["figures"]["verified"], c["figures"]["labelled"]), (["71"], ["85"]))

    def test_a_table_label_covers_its_own_column_only(self):
        t = "| Size | Actual 26FW | Forecast 27SS |\n|---|---|---|\n| S | 1,111 | 120 |\n| M | 2,222 | 180 |\n| L | 3,333 | 200 |"
        c = self.check(t)
        # 3,333 is not excused as the "sum" of two invented cells of its column.
        self.assertEqual(sorted(c["figures"]["unverified"]), ["1,111", "2,222", "3,333"])
        self.assertEqual(sorted(c["figures"]["labelled"]), ["120", "180", "200"])
        good = t.replace("1,111", "37").replace("2,222", "52").replace("3,333", "71")
        self.assertTrue(self.check(good)["ok"])
        self.assertEqual(len(self.check(t, allowEstimates=False)["figures"]["unverified"]), 6)
        rows = "| Season | S | M |\n|---|---|---|\n| 26FW actual | 9,999 | 52 |\n| 27SS forecast | 40 | 60 |"
        c2 = self.check(rows)
        self.assertEqual((c2["figures"]["unverified"], sorted(c2["figures"]["labelled"])), (["9,999"], ["40", "60"]))
        # An actual row inside a forecast column is not covered by the column's label.
        c3 = self.check("| Size | Forecast 27SS |\n|---|---|\n| L | 85 |\n| L, last season actual | 9,999 |")
        self.assertEqual((c3["figures"]["labelled"], c3["figures"]["unverified"]), (["85"], ["9,999"]))

    def test_a_caption_labels_only_the_next_block_and_a_one_column_table(self):
        one = "**Suggested split** (fake method):\n\n| Size | Split |\n|---|---|\n| S | 25% |\n| M | 35% |\n| L | 40% |"
        self.assertEqual(sorted(self.check(one)["figures"]["labelled"]), ["25%", "35%", "40%"])
        two = "**Suggested split** (fake method):\n\n| Size | Units | Split |\n|---|---|---|\n| S | 9,999 | 25% |"
        self.assertEqual(sorted(self.check(two)["figures"]["unverified"]), ["25%", "9,999"])
        c = self.check("### Suggestion\n- S 25%\n- M 35%\n\nShopee sold 9,999 units in Nov.")
        self.assertEqual(sorted(c["figures"]["labelled"]), ["25%", "35%"])
        self.assertEqual(c["figures"]["unverified"], ["9,999"])      # the next paragraph is not covered
        c2 = self.check("### Suggestion\n- S 25%\n\nShopee net sales in Nov: S$9,999.")
        self.assertEqual((c2["figures"]["labelled"], c2["figures"]["unverified"]), (["25%"], ["S$9,999"]))

    def test_the_meta_line_names_each_worked_out_figure(self):
        c = self.check("L sold 71, so the forecast for 27SS is 85.")
        self.assertIn("Worked out, not read from the data (marked as a suggestion, forecast or estimate): 85.", c["meta"])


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

    # #292 row 42: Claude refuses the whole question when one tool's text passes 1 KB or its form 4 KB.
    LONG = ": a made-up note on what this page shows, by month, by brand and by channel, with the period before beside it and more"

    def test_long_page_names_never_break_a_question(self):
        r = scenarios({"page": "hub", "view": "top", "question": "Which style sold most?", "labelNote": self.LONG,
                       "calls": [{"tool": "get_view", "input": {"view": "top"}}],
                       "answer": "Top style {{r0.rows.0.style}} sold {{r0.rows.0.units}} units ({{r0.period}}, item days)."})[0]
        self.ok(r)
        self.assertEqual([o["tools"] for o in r["opts"]], [True], "answered from the tools, at the first call")
        self.assertIn("sales (Sales & margin); ", r["viewText"], "the tool names each page")
        for key, view in FAKE["hub"]["views"].items():
            self.assertIn(f"{key}: {view['label']}{self.LONG}", r["lead"], "the first message says in full what each page holds")

    def test_the_view_list_fits_at_any_length(self):
        for n in (1, 13, 40, 120):
            views = [f"fake_view_{i}" for i in range(n)]
            t = unit({"fn": "buildTools", "views": views, "labelNote": " \u00b7 " + self.LONG[2:], "tools": [], "maxCount": 0})[0][0]
            self.assertLessEqual(t["textBytes"], 1000, f"{n} views, counted in bytes")
            self.assertEqual(t["enumv"], views, "the form still names every view")
        # Bytes, not letters: 13 Chinese page names are short in letters and over the limit in bytes.
        t = unit({"fn": "buildTools", "views": [f"v{i}" for i in range(13)], "labelNote": "\u9500" * 25, "tools": [], "maxCount": 0})[0][0]
        self.assertLessEqual(t["textBytes"], 1000)

    def test_a_tool_over_a_limit_is_refused_by_the_fake_claude(self):
        big = {"type": "object", "properties": {f"p{i}": {"type": "string", "description": "x" * 100} for i in range(40)}}
        long_text, long_form = scenarios(
            {"page": "hub", "view": "top", "question": "q", "extraTools": [{"name": "fake_long", "description": "x" * 1001}], "answer": "No figures."},
            {"page": "hub", "view": "top", "question": "q", "extraTools": [{"name": "fake_form", "inputSchema": big}], "answer": "No figures."})
        self.assertIn("(fake_long).description is 1001 bytes; at most 1000", long_text["warned"][0])
        self.assertIn("(fake_form).inputSchema is", long_form["warned"][0])

    def test_refused_tools_fall_back_once_to_a_snapshot(self):
        refused = {"code": "invalid_request", "message": "fake: tools[0].description is too long"}
        base = {"page": "hub", "view": "issues", "question": "Which fake style sold most?", "snapCalls": ["top"],
                "answer": "Top style {{r0.rows.0.style}} sold {{r0.rows.0.units}} units ({{r0.period}}, item days)."}
        once, twice, late, plain = scenarios(
            dict(base, fails=[refused]), dict(base, fails=[refused, refused]),
            dict(base, fails=[dict(refused, text="Half an answer")]),
            dict(base, fails=[refused], limits={"maxPromptBytes": 200000}))
        self.ok(once)
        self.assertEqual([o["tools"] for o in once["opts"]], [True, False])
        self.assertIn("Snapshot mode", once["res"]["meta"])
        self.assertEqual(len(once["warned"]), 1)
        self.assertIn("invalid_request", once["warned"][0])
        self.assertIn(refused["message"], once["warned"][0], "the console says why")
        self.assertNotIn(base["question"], once["warned"][0])
        # Never a loop, and the viewer still gets a reference when the snapshot is refused too.
        self.assertEqual((twice["calls"], twice["res"]["error"]), (2, "invalid_request"))
        self.assertIn("Reference: invalid_request", twice["res"]["meta"])
        self.assertEqual(len(twice["warned"]), 2)
        # Text already on screen is kept, not asked for again; and with no tools sent there is nothing to fall back from.
        self.assertEqual((late["calls"], late["res"]["text"]), (1, "Half an answer"))
        self.assertEqual(plain["calls"], 1)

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


    def test_a_view_with_no_period_is_not_available_and_each_view_names_source_and_period(self):
        # G2 round 1 F4: snapshot mode sent a not-yet-loaded view's zeros as data with no period.
        r = unit({"fn": "snapshot", "views": ["a", "b"], "rows": 2, "max": 20000, "emptyView": "b"})[0]
        self.assertTrue(r["data"]["b"]["data"].startswith("not available: no period or as-of time"), r["data"]["b"])
        self.assertEqual(r["data"]["a"]["source"], {"files": ["f"], "period": "p"})

    def test_an_unloaded_view_fails_in_snapshot_mode_as_in_tools_mode(self):
        base = {"fn": "session", "views": [{"key": "top", "data": {"units": 0, "rows": []}}], "answer": "Top sellers sold 0 units this month."}
        snap, tools = unit(dict(base, limits={"maxPromptBytes": 200000}),
                           dict(base, limits={"tools": {"maxCount": 0}, "maxPromptBytes": 200000}, read=["top"]))
        self.assertTrue(snap["snap"]["views"]["top"]["data"].startswith("not available"))
        self.assertEqual(tools["toolErr"], ["tool_period"])
        for r in (snap, tools):
            self.assertEqual(r["res"]["check"]["figures"]["unverified"], ["0"])
            self.assertTrue(r["res"]["warn"])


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
            # G2 round 1 F5: v1 sent viewers to an inputs sheet the owner had ruled out.
            "Budget comes from the Hub inputs sheet when finance has filled it.": "no inputs sheet",
            "Add it to the manual tab of the inputs sheet.": "no inputs sheet",
        }
        self.assertEqual(unit({"fn": "lint", "text": base + "\nBudget is not in AC2, and there is no inputs sheet.", "forecasts": True})[0], [])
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
        who = unit({"fn": "who", "res": {"modelTierApplied": "default"}})[0]
        self.assertTrue(who["warn"])
        self.assertIn("Claude's everyday model answered", who["text"])
        self.assertTrue(unit({"fn": "err", "code": "not_granted"})[0]["off"])
        self.assertTrue(unit({"fn": "err", "code": "tools_unavailable"})[0]["noTools"])
        self.assertIn("usage limit", unit({"fn": "err", "code": "rate_limited", "reason": "usage_limit"})[0]["text"])
        self.assertIn("REF-weird", unit({"fn": "err", "code": "weird"})[0]["text"])
        r = scenarios({"page": "hub", "view": "top", "question": "q", "answer": "No figures.", "fallback": True})[0]
        self.assertTrue(r["res"]["warn"])
        self.assertRegex(r["res"]["meta"], r"^Claude's everyday model answered, and Claude did not say which one\. Opus [\d.]+ was not available")

    def test_every_question_asks_opus_at_high(self):
        # Owner, 23 Dec 2026 (INT-AUT292-013 and 014): no Model or Reasoning choice, the newest Opus, always High.
        # The one version in the code is the newest known when it was written; the page finds newer ones (TestNewestOpus).
        model = unit({"fn": "model"})[0]
        label = model["label"]
        self.assertRegex(label, r"^Opus \d+(\.\d+)?$")
        self.assertEqual((model["id"], model["tier"], model["effort"]), ("claude-" + re.sub(r"[ .]", "-", label.lower()), "complex", "high"))
        r = scenarios({"page": "hub", "view": "top", "question": "q", "answer": "No figures."})[0]
        self.assertEqual(r["opts"], [{"model": model["id"], "modelTier": "complex", "effort": "high", "tools": True}])
        self.assertEqual(r["status"], label + " \u00b7 High, uses your Claude usage")
        self.assertIn(f"Answered by {label} \u00b7 High.", r["res"]["meta"])
        self.assertFalse(r["res"]["warn"])
        for f in (ROOT / "dashboards" / "shared").glob("*.js"):
            names = re.findall(r"claude-(?:opus|sonnet|haiku|fable)-[\d-]+|(?:Opus|Sonnet|Haiku|Fable) \d[\d.]*", f.read_text(encoding="utf-8"))
            self.assertEqual(names, [model["id"]] if f == MODULE else [], f"{f.name}: one version, named once, in MODEL")

    def test_an_interrupted_answer_is_checked_too(self):
        # G2 round 1 L5: the partial text came back with check: null.
        r = unit({"fn": "session", "views": [{"key": "v", "data": {"period": "p", "units": 95}}], "limits": {"tools": {"maxCount": 0}},
                  "cut": "Shopee sold 9,999 units in Nov and"})[0]["res"]
        self.assertEqual(r["check"]["figures"]["unverified"], ["9,999"])
        self.assertTrue(r["meta"].startswith("Answer interrupted."), r["meta"])
        self.assertIn("Check these figures: 9,999.", r["meta"])

    def test_the_meta_line_gives_the_reason_a_check_failed(self):
        # G2 round 1 L6: a limits-first, can't-do or no-hint answer was warned with no reason.
        views = [{"key": "v", "data": {"period": "p"}}]
        a, b, c = unit(*({"fn": "session", "views": views, "limits": {"tools": {"maxCount": 0}}, "answer": t} for t in (
            "Unfortunately I cannot forecast sizes from this page.", "Here it is.\n\n## What I can't do\n- forecasts", "Budget is not in the data.")))
        self.assertIn("opens with what it cannot do", a["res"]["meta"])
        self.assertIn("what I can't do", b["res"]["meta"])
        self.assertIn("not in the data without saying how to get it", c["res"]["meta"])

    def test_figures_on_screen_count_as_read(self):
        # G2 round 1 L8: the screen's own filters (VIEW NOW) are data Claude was given.
        r = unit({"fn": "session", "views": [{"key": "top", "data": {"period": "p", "rows": []}}], "limits": {"tools": {"maxCount": 0}},
                  "viewNow": {"tab": "top", "filters": {"limit": 25}}, "answer": "The tab shows the top 25 styles."})[0]["res"]
        self.assertTrue(r["check"]["ok"], r["check"])
        self.assertEqual(r["check"]["figures"]["verified"], ["25"])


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
