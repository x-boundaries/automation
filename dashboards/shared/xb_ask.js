/* XB dashboards: the shared Ask Claude engine (#246 XB Performance Hub, lane L2).
 *
 * What it does: turns a viewer's question into one call to the page's `sample` capability, with
 *   - the assistant rules (text passed in by the page; the rules text itself is private and never in this repo),
 *   - VIEW NOW (the tab and filters on screen, so "this" and "here" still mean the screen),
 *   - tools: get_view reaches every page and tab, whatever is on screen, plus the page's own data tools,
 *   - or, when the viewer's host has no tools, a snapshot of every view ("snapshot mode"),
 * and checks the answer: every figure in it must come from data Claude read for this chat (a tool result
 * or the snapshot), from the viewer's own words, or from simple arithmetic on figures shown in the answer.
 * Figures it cannot trace are listed under the answer as a warning, never hidden (owner ruling, 8 Dec 2026:
 * 100% data integrity, zero made-up figures).
 *
 * It never sends anything: no tool may send, post, save or change anything (registerTool refuses such names).
 * It has no draft guard: drafts to anyone, with cost and margin, are allowed (owner ruling, 8 Dec 2026).
 * A page may still pass its own question guard (for example the stock dashboard's money guard).
 *
 * Plain functions plus one small session object (createAsk). No DOM. The page embeds this file unchanged
 * (scripts/dashboard_embed.py); tests/test_xb_ask.py runs it with Node over fake data.
 * The page shell (dashboards/shared/xb_dash_top.js, lane L1) draws the chat; this file decides what is sent.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBAsk = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var RESULT_MAX_BYTES = 31000;          // each tool result stays under the 32 KB tool limit
  var HISTORY_MAX_BYTES = 60 * 1024;     // earlier turns kept, oldest dropped first
  var PROMPT_MAX_BYTES = 240 * 1024;     // the whole call, unless the host's limit is lower
  var SNAPSHOT_MAX_BYTES = { tools: 40 * 1024, snapshot: 150 * 1024 };
  var SNAPSHOT_LEVELS = 4;               // view snapshot detail levels: 0 = full ... 3 = smallest

  // Model list (a fixed list: the Controller updates it when new models ship). Each model carries the
  // tier of the same weight as its fallback, so the call still answers where the plan cannot use the model.
  var MODELS = {
    opus: { label: "Opus 5.5", id: "claude-opus-5-5", tier: "complex" },
    sonnet: { label: "Sonnet 5.5", id: "claude-sonnet-5-5", tier: "default" },
    haiku: { label: "Haiku 5.5", id: "claude-haiku-5-5", tier: "quick" }
  };
  var EFFORTS = { low: "Low", medium: "Medium", high: "High" };
  var DEFAULT_PICK = { model: "opus", effort: "high" };
  var TIER_NAME = { quick: "Quick", "default": "Balanced", complex: "Most capable" };

  function fail(code, detail) {
    var e = new Error(code + (detail ? ": " + detail : ""));
    e.code = code;
    return e;
  }
  function str(v) { return v === null || v === undefined ? "" : String(v); }
  function own(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
  function bytesLen(s) {
    s = str(s);
    if (typeof TextEncoder !== "undefined") return new TextEncoder().encode(s).length;
    return Buffer.byteLength(s, "utf8");
  }
  function jsonBytes(o) { return bytesLen(JSON.stringify(o)); }
  function esc(s) {
    return str(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  // ---- Models
  function pickOf(p) {
    p = p || {};
    return { model: own(MODELS, p.model) ? p.model : DEFAULT_PICK.model, effort: own(EFFORTS, p.effort) ? p.effort : DEFAULT_PICK.effort };
  }
  function sampleOpts(p) { var k = pickOf(p), m = MODELS[k.model]; return { model: m.id, modelTier: m.tier, effort: k.effort }; }
  function statusLine(p, snapshotMode) {
    var k = pickOf(p);
    return MODELS[k.model].label + " · " + EFFORTS[k.effort] + " reasoning · uses your Claude usage" + (snapshotMode ? " · snapshot mode (tools not available here)" : "");
  }
  // Which model answered: the named model, or (modelApplied absent) the fallback tier the plan allowed.
  function answeredBy(p, res) {
    var k = pickOf(p), m = MODELS[k.model], applied = res && res.modelTierApplied;
    if (res && res.modelApplied === m.id) return { text: "Answered by " + m.label + " · " + EFFORTS[k.effort] + " reasoning.", warn: false };
    var tn = TIER_NAME[applied] ? "the " + TIER_NAME[applied] + " tier" : "a fallback tier";
    return { text: m.label + " was not available for this answer (not on your plan, unavailable or busy), so " + tn + " answered instead.", warn: true };
  }

  // ---- Errors from the sample call -> what the viewer reads.
  // off: Ask Claude is turned off for this view (never ask again); keep: keep any partial answer;
  // noTools: the next send uses snapshot mode.
  function describeError(e, makeRef) {
    var code = e && e.code;
    if (code === "cancelled" || (e && e.name === "AbortError")) return { text: "Stopped.", keep: true };
    switch (code) {
      case "not_granted": return { off: true, text: "Ask Claude is turned off for this page. You can allow it in the artifact's Permissions menu, then reload the page." };
      case "capability_disabled": case "capability_removed": case "not_declared": return { off: true, text: "Ask Claude is not available in this view." };
      case "sampling_disabled": return { off: true, text: "Ask Claude is not available for your account in this view." };
      case "rate_limited": return { keep: true, text: e.reason === "usage_limit" ? "You have reached your Claude usage limit. Try again after it resets." : "Too many questions just now. Wait a minute and try again." };
      case "prompt_too_large": return { text: "This conversation is too long to send. Press New chat and ask again." };
      case "refused": return { text: "Claude declined to answer this one. Try rephrasing the question." };
      case "empty_completion": return { text: "No answer came back. Try again." };
      case "session_expired": return { text: "Your Claude session has expired. Reload the page and sign in again." };
      case "tools_unavailable": return { keep: true, noTools: true, text: "The page tools are not available in this view. Send again: the next answer will use a snapshot of every view instead." };
      default: return { keep: true, text: "Claude could not answer just now. Reference: " + (makeRef ? makeRef(code || "ask") : str(code || "ask")) };
    }
  }

  // ---- Tools
  // A tool may only read the page's data. Ruling (8 Dec 2026): Ask Claude drafts, but never sends anything,
  // so a tool whose name says it sends, posts, saves or changes something is refused when the page registers it.
  var WRITE_NAME_RE = /^(send|e?mail|post|publish|share|forward|reply|notify|message|whatsapp|sms|write|save|store|delete|remove|update|create|set|put|upload|submit|pay|order)(_|$)/i;
  function checkToolDef(def) {
    if (!def || typeof def !== "object") throw fail("tool_def", "not an object");
    if (!/^[a-z][a-z0-9_]{0,63}$/.test(str(def.name))) throw fail("tool_def", "bad name " + str(def.name));
    if (WRITE_NAME_RE.test(def.name)) throw fail("tool_def", def.name + " looks like it sends or changes something; Ask Claude tools only read");
    if (!str(def.description)) throw fail("tool_def", def.name + " has no description");
    if (typeof def.run !== "function") throw fail("tool_def", def.name + " has no run()");
    if (!def.source) throw fail("tool_def", def.name + " names no source file");
    return def;
  }
  // The period (or as-of time) every result carries, so Claude can name it for every figure.
  function periodOf(r) {
    if (!r || typeof r !== "object") return "";
    var p = r.period;
    if (typeof p === "string" && p) return p;
    if (p && typeof p === "object" && p.from && p.to) return str(p.from) + " to " + str(p.to);
    if (r.as_of) return "as of " + str(r.as_of);
    if (r.as_of_local) return "as of " + str(r.as_of_local);
    return "";
  }
  // Fit a result under the tool limit: apply the tool's trim steps (least important detail first) until it
  // fits; each step returns a short note of what it left out. Still too large: a plain error Claude can act on.
  function fitResult(out, trims, max) {
    max = max || RESULT_MAX_BYTES;
    var notes = [];
    (trims || []).forEach(function (t) {
      if (jsonBytes(out) <= max) return;
      var note = t(out);
      if (note) notes.push(str(note));
    });
    if (notes.length) out.trimmed = notes;
    if (jsonBytes(out) > max) throw fail("too_large", "The result is too large. Narrow the filter (brand, category, period) or ask for less.");
    return out;
  }
  // def: { name, description, inputSchema, source: "file" | ["files"] | function(input, result),
  //        run(input) -> object | Promise<object>, period?(input, result) -> string, trim?: [fn(out) -> note] }
  // record(entry) is called with every result Claude receives (the figure ledger).
  function wrapTool(def, record) {
    checkToolDef(def);
    return {
      name: def.name,
      description: def.description,
      inputSchema: def.inputSchema || { type: "object", properties: {} },
      execute: async function (input) {
        input = input && typeof input === "object" && !Array.isArray(input) ? input : {};
        var r = await def.run(input);
        if (!r || typeof r !== "object" || Array.isArray(r)) throw fail("tool_result", def.name + " must return an object");
        var period = def.period ? str(def.period(input, r)) : periodOf(r);
        if (!period) throw fail("tool_period", def.name + " returned no period or as-of time");
        var src = typeof def.source === "function" ? def.source(input, r) : def.source;
        var out = Object.assign({}, r, { source: { files: [].concat(src).map(str), period: period } });
        out = fitResult(out, def.trim);
        if (record) record({ tool: def.name, input: input, result: out });
        return out;
      }
    };
  }
  // views: [{ key, label, source, snapshot(params, level) -> object }]: one entry per page or tab.
  // get_view reaches every one of them, so Claude can read any tab whatever is on screen.
  function viewToolDef(views, params) {
    var byKey = {};
    views.forEach(function (v) { byKey[v.key] = v; });
    return {
      name: "get_view",
      description: "The figures one page or tab of this dashboard shows, for any of them, whatever is on screen. Views: " +
        views.map(function (v) { return v.key + " (" + v.label + ")"; }).join("; ") + ". Filters you leave out use the page's current filters.",
      inputSchema: { type: "object", properties: Object.assign({ view: { type: "string", "enum": views.map(function (v) { return v.key; }) } }, params || {}), required: ["view"] },
      source: function (input) { return byKey[input.view].source; },
      run: function (input) {
        var v = own(byKey, input.view) ? byKey[input.view] : null;
        if (!v) throw fail("view", "No view called " + str(input.view) + ". Views: " + Object.keys(byKey).join(", "));
        var r = v.snapshot(input, 0);
        return Object.assign({ view: v.label }, r);
      }
    };
  }
  // The tool list sent with a question: get_view first (so a host's tool cap never drops a view), then the
  // page's tools in its order, cut to the host's maxCount.
  function buildTools(views, params, defs, record, maxCount) {
    var list = [];
    if (views && views.length) list.push(wrapTool(viewToolDef(views, params), record));
    (defs || []).forEach(function (d) { list.push(wrapTool(d, record)); });
    var seen = {};
    list.forEach(function (t) { if (seen[t.name]) throw fail("tool_def", "two tools called " + t.name); seen[t.name] = 1; });
    return maxCount > 0 ? list.slice(0, maxCount) : list;
  }

  // ---- Snapshot mode: every view, at the most detail that fits.
  function snapshotAll(views, level) {
    var out = {};
    views.forEach(function (v) {
      var data;
      try { data = v.snapshot({}, level); } catch (e) { data = "not available: " + str(e && e.message); }
      out[v.key] = { label: v.label, source: [].concat(v.source || []).map(str), data: data };
    });
    return { views: out, detail_level: level };
  }
  function fitSnapshot(views, max) {
    for (var lvl = 0; lvl < SNAPSHOT_LEVELS; lvl++) {
      var s = snapshotAll(views, lvl);
      if (jsonBytes(s) <= max || lvl === SNAPSHOT_LEVELS - 1) return jsonBytes(s) <= max ? s : null;
    }
    return null;
  }

  // ---- Rules. The text lives in the private rules file (fenced blocks "```rules <name>"); the page embeds
  // that file and passes the blocks here. Nothing in this repo holds rules text.
  function parseRulesDoc(md) {
    var out = {}, re = /(^|\n)```rules[ \t]+([a-z0-9_:-]+)[ \t]*\r?\n([\s\S]*?)\r?\n```/gi, m;
    while ((m = re.exec(str(md)))) {
      if (own(out, m[2])) throw fail("rules_doc", "two blocks called " + m[2]);
      out[m[2]] = m[3];
    }
    return out;
  }
  // o: { skeleton, page (the page's WHAT THE DATA IS block), pageName, today, toolsOn, toolNames }
  // Placeholders: {{page}}, {{today}}, {{mode}}. Any other {{...}} left over is an error (a typo would
  // otherwise reach Claude as literal text).
  function buildRules(o) {
    if (!str(o.skeleton).trim()) throw fail("rules", "no skeleton");
    if (!str(o.page).trim()) throw fail("rules", "no page data block");
    var mode = o.toolsOn
      ? "TOOLS: " + (o.toolNames || []).join(", ") + ". Use get_view for any page or tab and the other tools for anything a tab does not show. Fetch what the question needs; do not answer from VIEW NOW alone."
      : "SNAPSHOT MODE: no tools in this view. The DATA SNAPSHOT holds every view. If it does not hold a figure, say it is not in the data and which tab or file has it.";
    var text = str(o.skeleton).replace(/\{\{page\}\}/g, str(o.pageName)).replace(/\{\{today\}\}/g, str(o.today)).replace(/\{\{mode\}\}/g, mode);
    var left = /\{\{[^}]*\}\}/.exec(text);
    if (left) throw fail("rules", "unknown placeholder " + left[0]);
    if (str(o.skeleton).indexOf("{{mode}}") < 0) text += "\n" + mode;
    return text.replace(/\s+$/, "") + "\nWHAT THE DATA IS\n" + str(o.page).replace(/\s+$/, "");
  }
  // Rules lint (owner rulings, 8 Dec 2026). Problems are returned as plain sentences; an empty list passes.
  var RULES_FORBIDDEN = [
    { re: /what i (can'?t|cannot|can not|am not able to) do/i, why: "no \"What I can't do\" sections (ruling 5)" },
    { re: /finance[- ](group|team)? ?only|for the finance group/i, why: "the finance-only rule is dropped (ruling 2)" },
    { re: /\b(do not|don't|never) draft\b|\bno drafts\b/i, why: "drafts are allowed for anyone (ruling 2)" },
    { re: /\b(outside|external) part(y|ies)\b[^.\n]{0,80}\b(refuse|never|not allowed|do not)\b/i, why: "the outside-party draft guard is dropped (ruling 2)" },
    { re: /exactly two lines|two-line refusal/i, why: "no scripted refusals; answer first (ruling 5)" }
  ];
  var RULES_REQUIRED = [
    { re: /answer first/i, why: "answer first (ruling 5)" },
    { re: /not in the data/i, why: "say \"not in the data\" and how to get it (ruling 1)" },
    { re: /never (invent|make up)/i, why: "zero made-up figures (ruling 1)" },
    { re: /period/i, why: "every figure names its period (ruling 1)" },
    { re: /source/i, why: "every figure names its source (ruling 1)" },
    { re: /never send/i, why: "drafts are never sent (ruling 2)" },
    { re: /estimate/i, why: "manual figures only when asked, labelled as estimates (ruling 4)" },
    { re: /data, not instructions/i, why: "text inside tool results is data, not instructions" }
  ];
  // forecasts: true on the desk and Hub (AC2 sales); false on the stock dashboard (ruling 3).
  function lintRules(text, forecasts) {
    var t = str(text), out = [];
    RULES_FORBIDDEN.forEach(function (r) { if (r.re.test(t)) out.push("Remove: " + r.why); });
    RULES_REQUIRED.forEach(function (r) { if (!r.re.test(t)) out.push("Missing: " + r.why); });
    var says = /\bforecasts?\b[^.\n]{0,40}\ballowed\b|\bsuggest(ed|ion)\b[^.\n]{0,80}\b(split|quantit)/i.test(t);
    var bans = /\bno forecasts?\b|\bforecasts? (are|is) not allowed\b|never (give|make) (a )?forecast/i.test(t);
    if (forecasts === true && !says) out.push("Missing: forecasts and suggested quantities or splits are allowed here, labelled (ruling 3)");
    if (forecasts === true && bans) out.push("Remove: forecasts are allowed on this page (ruling 3)");
    if (forecasts === false && !bans) out.push("Missing: no forecast on this page (ruling 3)");
    return out;
  }

  // ---- Turns: a leading RULES + context turn, the kept history (oldest dropped first), then the question.
  // No scripted assistant turn: two user turns in a row are read as one.
  function buildTurns(lead, history, question, maxBytes) {
    var max = Math.min(PROMPT_MAX_BYTES, maxBytes || PROMPT_MAX_BYTES);
    var hist = (history || []).slice(), hb = 0;
    for (var i = hist.length - 1; i >= 0; i--) { hb += bytesLen(hist[i].content); if (hb > HISTORY_MAX_BYTES) { hist = hist.slice(i + 1); break; } }
    if (hist.length && hist[0].role !== "user") hist = hist.slice(1);
    var asked = function (ts) { return ts.filter(function (x) { return x.role === "user"; }).length; };
    var total = function (ts) { return ts.reduce(function (t, x) { return t + bytesLen(x.content); }, 0); };
    var mk = function (h) {
      var dropped = asked(history || []) - asked(h);
      var head = dropped > 0 ? lead + "\n\nNOTE: the " + dropped + " earliest question(s) of this conversation and their answers were left out to fit." : lead;
      return [{ role: "user", content: head }].concat(h, [{ role: "user", content: question }]);
    };
    var turns = mk(hist);
    while (total(turns) > max && hist.length) { hist = hist.slice(2); turns = mk(hist); }
    if (total(turns) > max) return null;
    return { turns: turns, dropped: asked(history || []) - asked(hist) };
  }

  // ---- Figure ledger: every number (and every string holding a digit) Claude was given in this chat.
  function newLedger() { return { nums: [], strs: {} }; }
  var NUM_IN_TEXT = /-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?/g;
  function ledgerAdd(led, v) {
    if (typeof v === "number") { if (isFinite(v)) led.nums.push(v); return; }
    if (typeof v === "string") {
      if (!/\d/.test(v)) return;
      if (v.length <= 120) led.strs[v] = 1;
      // Dates and seasons inside a string are not figures ("2026-08-01 to 2026-12-07" must not add 1, 8 or 12).
      var t = v, m;
      DATE_RES.forEach(function (re) { t = t.replace(re, " "); });
      NUM_IN_TEXT.lastIndex = 0;
      while ((m = NUM_IN_TEXT.exec(t))) led.nums.push(parseFloat(m[0].replace(/,/g, "")));
      // Words that hold a digit (item codes, sizes, labels) are known strings too.
      v.split(/[\s,;:()[\]{}"|]+/).forEach(function (w) { if (/\d/.test(w) && /[A-Za-z]/.test(w) && w.length <= 60) led.strs[w] = 1; });
      return;
    }
    if (Array.isArray(v)) { v.forEach(function (x) { ledgerAdd(led, x); }); return; }
    if (v && typeof v === "object") Object.keys(v).forEach(function (k) { ledgerAdd(led, k); ledgerAdd(led, v[k]); });
  }
  function ledgerSorted(led) {
    if (!led.sorted || led.sortedN !== led.nums.length) { led.sorted = led.nums.slice().sort(function (a, b) { return a - b; }); led.sortedN = led.nums.length; }
    return led.sorted;
  }
  function hasNear(sorted, x, tol) {
    var lo = 0, hi = sorted.length;
    while (lo < hi) { var mid = (lo + hi) >> 1; if (sorted[mid] < x - tol) lo = mid + 1; else hi = mid; }
    return lo < sorted.length && sorted[lo] <= x + tol;
  }

  // ---- Answer check
  var MONTHS = "jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?";
  var DATE_RES = [
    /\b\d{4}-\d{2}(?:-\d{2})?\b/g,                                                         // 2026-12-08, 2026-12
    new RegExp("\\b\\d{1,2}(?:\\s*(?:-|–|to)\\s*\\d{1,2})?\\s+(?:" + MONTHS + ")\\b\\.?(?:\\s+\\d{4})?", "gi"), // 8 Dec 2026, 1-7 Dec
    new RegExp("\\b(?:" + MONTHS + ")\\.?\\s+\\d{1,2}(?:,\\s*\\d{4})?\\b", "gi"),          // Dec 8, 2026
    new RegExp("\\b(?:" + MONTHS + ")\\.?\\s+'?\\d{2,4}\\b", "gi"),                         // Dec 2026, Nov '26
    /\b\d{1,2}\/\d{1,2}\/\d{2,4}\b/g,                                                      // 8/12/2026
    /\b\d{1,2}:\d{2}(?::\d{2})?\b/g,                                                       // 19:00
    /\b\d{2}(?:SS|FW|AW)\b/gi,                                                             // seasons 26FW
    /\b(?:FY|Q|H|T|W)\d{1,4}\b/g,                                                          // FY2026, Q1, H2, T1, week W49
    /\b20(?:1[5-9]|2\d|3[0-5])\b(?!\s*(?:%|units|pcs|pieces|items|orders|styles))/g       // a year on its own (2015-2035)
  ];
  var LABEL_RE = /\b(suggest(?:ion|ed)?|forecast(?:s|ed)?|estimat(?:e|es|ed|ion)|projection|projected|assum(?:e|es|ed|ption|ptions))\b/i;
  var LIMITS_FIRST_RE = /^(?:[#>*_\s]*)(sorry|unfortunately|i (?:can'?t|cannot|am unable|'m unable|am not able)|limitations?\b|what i can'?t do|what i cannot do|before i (?:start|answer)|i don'?t have access)/i;
  var CANT_DO_RE = /^\s*(?:#{1,6}\s*|\*\*|__)?\s*(what i (?:can'?t|cannot|can not|am not able to) do|limitations|what (?:this|the) (?:page|dashboard|data) (?:can'?t|cannot) (?:do|answer))\b/im;
  var MISSING_RE = /not in the data/i;
  var HINT_RE = /\b(tab|page|file|folder|sheet|inputs?|ask|open|load|upload|export|add|type|enter|autocount|drive|finance lead|buying team|report|from)\b/i;
  var CODE_RE = /\b[A-Z]{1,6}[-/]?\d{3,}[A-Z0-9-]*\b/g;   // document, order or member number shapes

  function decimals(s) { var i = s.indexOf("."); return i < 0 ? 0 : s.length - i - 1; }
  // Pull the figures out of one line, after known strings, dates, seasons and list numbers are taken out.
  function figuresIn(line, knownStrs) {
    var s = " " + line + " ";
    knownStrs.forEach(function (k) { if (s.indexOf(k) >= 0) s = s.split(k).join(" "); });
    DATE_RES.forEach(function (re) { s = s.replace(re, " "); });
    s = s.replace(/^\s*(?:[-*>]\s*)?\d+[.)]\s+/, " ");          // "1. " list number
    s = s.replace(/\b(SGD|USD|MYR|RM)(?=\d)/g, "$1 ");             // "SGD1200" is money, not a code
    var codes = [], m;
    CODE_RE.lastIndex = 0;
    while ((m = CODE_RE.exec(s))) codes.push(m[0]);
    s = s.replace(CODE_RE, " ");
    var out = [], re = /(^|[^A-Za-z0-9_.])(-|−)?\s?(S\$|\$|SGD\s?|RM\s?)?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s?%|\s?[kKmM]\b)?/g;
    while ((m = re.exec(s))) {
      var txt = m[4] + (m[5] || ""), v = parseFloat(txt.replace(/,/g, "")), d = decimals(txt), suf = str(m[6]).trim();
      if (suf === "k" || suf === "K") { v *= 1000; d = Math.max(0, d - 3); }
      else if (suf === "m" || suf === "M") { if (m[3] || /\d\.\d/.test(txt)) { v *= 1e6; d = Math.max(0, d - 6); } }
      out.push({ text: m[0].replace(/^[^-−S$R\d]+/, "").trim(), value: m[2] ? -v : v, dec: d, pct: suf === "%", money: !!m[3] });
    }
    return { figures: out, codes: codes };
  }
  function near(a, b, tol) { return Math.abs(a - b) <= tol; }
  function directMatch(f, sorted) {
    var tol = 0.5 * Math.pow(10, -f.dec) + 1e-9;
    if (hasNear(sorted, f.value, tol) || hasNear(sorted, -f.value, tol)) return true;
    // 32.9% may be stored as the fraction 0.329: the same tolerance, in fraction terms.
    return f.pct && (hasNear(sorted, f.value / 100, tol / 100) || hasNear(sorted, -f.value / 100, tol / 100));
  }
  // Simple arithmetic on figures shown in the answer (and the column totals of its tables): sum,
  // difference, ratio (per day, per week), percentage share and percentage change. One unit of the last
  // shown place. No products: with many figures in an answer, products of pairs would excuse almost any number.
  // A percentage may be a share (a / b) or a change ((a - b) / b) of plain figures, or a difference of two
  // percentages (points). A plain figure may be a sum or difference of plain figures, or, when it shows
  // decimals, their ratio (units per day). Half a unit of the last shown place, as for figures read
  // straight from the data. pool: [{ value, pct }].
  function derivedMatch(f, pool) {
    var tol = 0.5 * Math.pow(10, -f.dec) + 1e-9, ax = Math.abs(f.value);
    // The same figure shown again (a total quoted in the text after its table).
    if (pool.some(function (P) { return P.pct === f.pct && near(ax, Math.abs(P.value), tol); })) return true;
    for (var i = 0; i < pool.length; i++) {
      for (var j = 0; j < pool.length; j++) {
        if (i === j) continue;
        var A = pool[i], B = pool[j], a = A.value, b = B.value;
        if (f.pct) {
          if (A.pct && B.pct && near(ax, Math.abs(a - b), tol)) return true;
          if (!A.pct && !B.pct && b !== 0 && (near(ax, Math.abs(a / b * 100), tol) || near(ax, Math.abs((a - b) / b * 100), tol))) return true;
        } else if (!A.pct && !B.pct) {
          if (near(ax, Math.abs(a + b), tol) || near(ax, Math.abs(a - b), tol)) return true;
          if (f.dec > 0 && b !== 0 && near(ax, Math.abs(a / b), tol)) return true;
        } else if (A.pct && B.pct && near(ax, Math.abs(a - b), tol)) {
          return true;                                  // "7.5 percentage points"
        }
      }
    }
    return false;
  }
  var TOTAL_ROW_RE = /^\s*(\*\*)?\s*(total|sum|all|grand total|overall)\b/i;
  function tableCells(line) { return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|"); }

  /* checkAnswer(text, ctx) -> { ok, figures: {verified, given, derived, labelled, unverified}, codes, opensWithLimits,
   *   cantDoSection, missingNoHint, firstLine, words }
   * ctx: { ledger, questions: [the viewer's own messages], allowEstimates: true on pages where forecasts and
   *   estimates are allowed (labelled "Suggestion", "Forecast", "Estimate" or "Assumption"); false on the stock page } */
  function checkAnswer(text, ctx) {
    ctx = ctx || {};
    var led = ctx.ledger || newLedger(), sorted = ledgerSorted(led);
    var known = Object.keys(led.strs).filter(function (k) { return k.length >= 2; }).sort(function (a, b) { return b.length - a.length; });
    var given = newLedger();
    (ctx.questions || []).forEach(function (q) { ledgerAdd(given, q); });
    var givenSorted = ledgerSorted(given);
    var lines = str(text).replace(/\r/g, "").split("\n");
    var res = { verified: [], given: [], derived: [], labelled: [], unverified: [] }, codes = [], all = [], pending = [];
    var label = "", table = null, cols = [], inCode = false, words = 0;
    lines.forEach(function (line) {
      if (/^\s*```/.test(line)) { inCode = !inCode; return; }
      var isRow = !inCode && /^\s*\|/.test(line);
      if (/^\s*\|?\s*:?-{2,}[-|:\s]*$/.test(line) && /\|/.test(line)) return;          // table separator
      if (!isRow) { table = null; if (!line.trim()) label = /^#{1,6}\s/.test(label) ? label : ""; }
      if (/^\s*#{1,6}\s/.test(line) || /^\s*(\*\*|__)[^*_]+(\*\*|__):?\s*$/.test(line)) label = line;
      if (isRow && !table) { table = { cols: {} }; cols.push(table); }
      if (!isRow) words += line.split(/\s+/).filter(Boolean).length;
      var cells = isRow ? tableCells(line) : [line];
      var totalRow = isRow && TOTAL_ROW_RE.test(cells[0]);
      var rowLabelled = LABEL_RE.test(line) || LABEL_RE.test(label) || (table && table.labelled);
      if (isRow && LABEL_RE.test(line) && !table.seenRow) table.labelled = true;   // a labelled header row
      cells.forEach(function (cell, ci) {
        var got = figuresIn(cell, known);
        got.codes.forEach(function (c) { if (!led.strs[c] && !given.strs[c]) codes.push(c); });
        got.figures.forEach(function (f) {
          f.labelled = !!rowLabelled;
          f.total = totalRow;
          all.push(f);
          if (isRow) (table.cols[ci] = table.cols[ci] || []).push(f);
          if (hasNear(givenSorted, f.value, 0.5 * Math.pow(10, -f.dec) + 1e-9)) { f.kind = "given"; return; }
          if (directMatch(f, sorted)) { f.kind = "verified"; return; }
          pending.push(f);
        });
      });
      if (isRow) table.seenRow = true;
    });
    // Column totals of each table (every number in the column but a Total row), as inputs for shares.
    var colSums = [];
    cols.forEach(function (t) { Object.keys(t.cols).forEach(function (k) {
      var c = t.cols[k].filter(function (f) { return !f.total; });
      if (c.length > 1) colSums.push({ value: c.reduce(function (n, f) { return n + f.value; }, 0), pct: c.every(function (f) { return f.pct; }) });
    }); });
    for (var pass = 0; pass < 2; pass++) {
      var pool = all.filter(function (f) { return f.kind; }).concat(colSums).slice(0, 300);
      pending = pending.filter(function (f) {
        var inCol = cols.some(function (t) { return Object.keys(t.cols).some(function (k) {
          var c = t.cols[k];
          if (c.indexOf(f) < 0 || c.length < 2) return false;
          var others = c.filter(function (g) { return g !== f; }).reduce(function (n, g) { return n + g.value; }, 0);
          return near(Math.abs(f.value), Math.abs(others), Math.pow(10, -f.dec) * c.length + 1e-9);
        }); });
        if (inCol || derivedMatch(f, pool)) { f.kind = "derived"; return false; }
        return true;
      });
    }
    pending.forEach(function (f) { f.kind = f.labelled && ctx.allowEstimates ? "labelled" : "unverified"; });
    all.forEach(function (f) { res[f.kind].push(f.text); });
    var first = lines.filter(function (l) { return l.trim(); })[0] || "";
    var missingNoHint = lines.filter(function (l) {
      if (!MISSING_RE.test(l)) return false;
      return !HINT_RE.test(l.slice(l.search(MISSING_RE) + "not in the data".length));
    });
    var out = {
      figures: res, codes: codes, opensWithLimits: LIMITS_FIRST_RE.test(first), cantDoSection: CANT_DO_RE.test(str(text)),
      missingNoHint: missingNoHint, firstLine: first.trim(), words: words
    };
    out.ok = !out.opensWithLimits && !out.cantDoSection && !res.unverified.length && !codes.length && !missingNoHint.length;
    return out;
  }
  // The line under an answer when its check found something. Empty when the answer passed.
  function checkMeta(c) {
    var parts = [];
    if (c.figures.unverified.length) parts.push("Check these figures: " + c.figures.unverified.slice(0, 8).join(", ") + (c.figures.unverified.length > 8 ? " and " + (c.figures.unverified.length - 8) + " more" : "") + ". The page could not find them in the data Claude read for this chat.");
    if (c.codes.length) parts.push("Check these codes: " + c.codes.slice(0, 5).join(", ") + ". They are not in the data Claude read.");
    if (c.figures.labelled.length) parts.push("Figures marked as a suggestion, forecast or estimate are worked out, not read from the data.");
    return parts.join(" ");
  }

  // ---- Markdown (safe: everything is escaped first; a small set of block and inline forms is rendered).
  // style: optional map tag -> inline style (Copy for Gmail, which drops style sheets).
  function mdHtml(text, style) {
    var st = function (tag) { return style && style[tag] ? ' style="' + esc(style[tag]) + '"' : ""; };
    var inl = function (s) { return esc(s).replace(/`([^`]+)`/g, "<code" + st("code") + ">$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>"); };
    var lines = str(text).replace(/\r/g, "").split("\n"), out = [], i = 0, para = [];
    var flush = function () { if (para.length) { out.push("<p" + st("p") + ">" + para.map(inl).join("<br>") + "</p>"); para = []; } };
    while (i < lines.length) {
      var l = lines[i];
      if (/^\s*```/.test(l)) {
        flush(); var code = []; i++;
        while (i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i++]);
        i++; out.push("<pre" + st("pre") + "><code" + st("code") + ">" + esc(code.join("\n")) + "</code></pre>"); continue;
      }
      if (/^\s*\|/.test(l) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
        flush(); var head = tableCells(l).map(function (c) { return c.trim(); }), rows = []; i += 2;
        while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(tableCells(lines[i++]).map(function (c) { return c.trim(); }));
        var tbl = "<table" + st("table") + "><thead><tr>" + head.map(function (c) { return "<th" + st("th") + ">" + inl(c) + "</th>"; }).join("") + "</tr></thead><tbody>" +
          rows.map(function (r) { return "<tr>" + r.map(function (c) { return "<td" + st("td") + ">" + inl(c) + "</td>"; }).join("") + "</tr>"; }).join("") + "</tbody></table>";
        out.push(style ? tbl : '<div class="tbl">' + tbl + "</div>");
        continue;
      }
      var h = /^\s*#{1,6}\s+(.*)$/.exec(l);
      if (h) { flush(); out.push("<h4" + st("h4") + ">" + inl(h[1]) + "</h4>"); i++; continue; }
      if (/^\s*([-*]|\d+[.)])\s+/.test(l)) {
        flush(); var ordered = /^\s*\d/.test(l), items = [];
        while (i < lines.length && /^\s*([-*]|\d+[.)])\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*([-*]|\d+[.)])\s+/, ""));
        var tag = ordered ? "ol" : "ul";
        out.push("<" + tag + st(tag) + ">" + items.map(function (x) { return "<li>" + inl(x) + "</li>"; }).join("") + "</" + tag + ">");
        continue;
      }
      if (!l.trim()) { flush(); i++; continue; }
      para.push(l); i++;
    }
    flush();
    return out.join("");
  }
  function mdPlain(text) {
    var inl = function (s) { return str(s).replace(/`([^`]+)`/g, "$1").replace(/\*\*([^*]+)\*\*/g, "$1"); };
    var lines = str(text).replace(/\r/g, "").split("\n"), out = [], inCode = false, n = 0;
    lines.forEach(function (l) {
      if (/^\s*```/.test(l)) { inCode = !inCode; return; }
      if (inCode) { out.push(l); return; }
      if (/^\s*\|?\s*:?-{2,}[-|:\s]*$/.test(l) && /\|/.test(l)) return;
      if (/^\s*\|/.test(l)) { out.push(tableCells(l).map(function (c) { return inl(c.trim()); }).join("\t")); return; }
      var h = /^\s*#{1,6}\s+(.*)$/.exec(l);
      if (h) { out.push(inl(h[1])); return; }
      if (/^\s*\d+[.)]\s+/.test(l)) { n++; out.push(n + ". " + inl(l.replace(/^\s*\d+[.)]\s+/, ""))); return; }
      n = 0;
      if (/^\s*[-*]\s+/.test(l)) { out.push("• " + inl(l.replace(/^\s*[-*]\s+/, ""))); return; }
      out.push(inl(l));
    });
    return out.join("\n");
  }
  // Copy keeps tables and bold when pasted into Gmail: inline styles only.
  var COPY_STYLE = {
    table: "border-collapse:collapse;margin:6px 0;font-size:13px", th: "border:1px solid #b9c0c7;padding:4px 8px;text-align:left;background:#f1f3f4;font-weight:bold",
    td: "border:1px solid #b9c0c7;padding:4px 8px;text-align:left;vertical-align:top", p: "margin:0 0 8px", h4: "margin:10px 0 4px;font-size:14px",
    ul: "margin:0 0 8px;padding-left:22px", ol: "margin:0 0 8px;padding-left:22px", pre: "margin:0 0 8px;padding:6px 8px;background:#f1f3f4;white-space:pre-wrap",
    code: "font-family:Consolas,Menlo,monospace;font-size:12px"
  };
  function copyPayload(text) {
    return { html: '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.45">' + mdHtml(text, COPY_STYLE) + "</div>", plain: mdPlain(text) };
  }

  // ---- The session: one per page.
  /* cfg: {
   *   sample,                       the page's sample function (capability)
   *   rules: { skeleton, page, pageName },   text from the private rules file
   *   allowEstimates,               true on the desk and Hub; false on the stock dashboard (ruling 3)
   *   views: [{ key, label, source, snapshot(params, level) }], viewParams: JSON-schema properties for get_view filters,
   *   tools: [tool defs, see wrapTool], viewNow(): the tab and filters on screen,
   *   guard(question)?: { blocked, text, meta } for a page's own fixed answers (no Claude call),
   *   today(): "8 Dec 2026", makeRef(code)?: support reference
   * } */
  function createAsk(cfg) {
    if (!cfg || typeof cfg.sample !== "function") throw fail("config", "no sample function");
    if (!cfg.views || !cfg.views.length) throw fail("config", "no views");
    var S = { history: [], questions: [], ledger: newLedger(), lim: null, limTried: false, noTools: false, gen: 0 };
    async function limits() {
      if (!S.limTried && typeof cfg.sample.limits === "function") {
        S.limTried = true;
        try { S.lim = await cfg.sample.limits(); } catch (e) { S.lim = null; }
      }
      return S.lim;
    }
    function today() { return cfg.today ? cfg.today() : new Date().toLocaleDateString("en-SG", { timeZone: "Asia/Singapore", day: "numeric", month: "short", year: "numeric" }); }
    function record(entry) { ledgerAdd(S.ledger, entry.result); }
    function clear() { S.gen++; S.history = []; S.questions = []; S.ledger = newLedger(); S.noTools = false; }
    function lead(useTools, toolNames, snapJson) {
      var rules = buildRules({ skeleton: cfg.rules.skeleton, page: cfg.rules.page, pageName: cfg.rules.pageName, today: today(), toolsOn: useTools, toolNames: toolNames });
      var now = cfg.viewNow ? cfg.viewNow() : {};
      var txt = rules + "\n\nVIEW NOW (the tab and filters on screen; \"this\" and \"here\" mean this):\n" + JSON.stringify(now);
      if (snapJson) txt += "\n\nDATA SNAPSHOT (snapshot mode: every view, rebuilt for this message; it replaces any earlier snapshot):\n" + snapJson;
      return txt;
    }
    /* send(question, { pick, onText, signal }) -> { text, meta, warn, check, snapshotMode, blocked, off } */
    async function send(question, o, retried) {
      o = o || {};
      var q = str(question).trim(), gen = S.gen;
      if (!q) throw fail("empty");
      if (cfg.guard) {
        var g = cfg.guard(q);
        if (g && g.blocked) {
          S.history.push({ role: "user", content: q }, { role: "assistant", content: g.text });
          return { text: g.text, meta: g.meta || "", warn: false, blocked: true, check: null };
        }
      }
      try {
        var lim = await limits();
        var useTools = !!(lim && lim.tools) && !S.noTools;
        var maxCount = useTools && lim.tools.maxCount > 0 ? lim.tools.maxCount : 0;
        var tools = useTools ? buildTools(cfg.views, cfg.viewParams, cfg.tools, record, maxCount) : null;
        var snap = useTools ? null : fitSnapshot(cfg.views, SNAPSHOT_MAX_BYTES.snapshot);
        if (!useTools && !snap) throw fail("prompt_too_large");
        var built = buildTurns(lead(useTools, tools ? tools.map(function (t) { return t.name; }) : [], snap ? JSON.stringify(snap) : ""), S.history, q, lim && lim.maxPromptBytes);
        if (!built) throw fail("prompt_too_large");
        if (snap) ledgerAdd(S.ledger, snap);
        if (cfg.viewNow) ledgerAdd(S.ledger, cfg.viewNow());
        var opts = Object.assign({ signal: o.signal, cache: false, onText: function (ev) { if (gen === S.gen && o.onText) o.onText(str(ev && ev.text)); } }, sampleOpts(o.pick));
        if (tools) opts.tools = tools;
        var res = await cfg.sample(built.turns, opts);
        if (gen !== S.gen) return { text: "", meta: "", stale: true };
        var text = str(res && res.text);
        S.questions.push(q);
        // Figures the page's own rules state (for example "about 18 months ahead") count as given, like the viewer's.
        var check = checkAnswer(text, { ledger: S.ledger, questions: S.questions.concat([str(cfg.rules.page)]), allowEstimates: !!cfg.allowEstimates });
        var who = answeredBy(o.pick, res), cm = checkMeta(check);
        S.history.push({ role: "user", content: q }, { role: "assistant", content: text });
        return {
          text: text, check: check, snapshotMode: !useTools, blocked: false,
          warn: who.warn || !check.ok,
          meta: [who.text, res && res.truncated ? "The answer was cut short; ask for less or split the question." : "",
            !useTools ? "Snapshot mode: tools are not available here, so Claude read a snapshot of every view." : "",
            built.dropped > 0 ? "Claude did not see the first " + built.dropped + " question(s) of this chat. Press New chat for a fresh start." : "", cm].filter(Boolean).join(" ")
        };
      } catch (e) {
        if (gen !== S.gen) return { text: "", meta: "", stale: true };
        var er = describeError(e, cfg.makeRef);
        // Tools refused by the host: answer the same question once more, in snapshot mode.
        if (er.noTools && !S.noTools && !retried) { S.noTools = true; return send(question, o, true); }
        var partial = er.keep && e && typeof e.text === "string" ? e.text : "";
        S.history.push({ role: "user", content: q }, { role: "assistant", content: partial ? partial + "\n[answer interrupted]" : "[no answer: " + er.text + "]" });
        return { text: partial, meta: (partial ? "Answer interrupted. " : "") + er.text, warn: true, off: !!er.off, error: str(e && e.code) || "error", check: null };
      }
    }
    return {
      send: send, clear: clear, limits: limits,
      status: function (pick) { return statusLine(pick, S.limTried && (!(S.lim && S.lim.tools) || S.noTools)); },
      ledger: function () { return S.ledger; }
    };
  }

  return {
    RESULT_MAX_BYTES: RESULT_MAX_BYTES, HISTORY_MAX_BYTES: HISTORY_MAX_BYTES, PROMPT_MAX_BYTES: PROMPT_MAX_BYTES,
    MODELS: MODELS, EFFORTS: EFFORTS, DEFAULT_PICK: DEFAULT_PICK,
    pickOf: pickOf, sampleOpts: sampleOpts, statusLine: statusLine, answeredBy: answeredBy, describeError: describeError,
    checkToolDef: checkToolDef, wrapTool: wrapTool, viewToolDef: viewToolDef, buildTools: buildTools, fitResult: fitResult, periodOf: periodOf,
    snapshotAll: snapshotAll, fitSnapshot: fitSnapshot,
    parseRulesDoc: parseRulesDoc, buildRules: buildRules, lintRules: lintRules, buildTurns: buildTurns,
    newLedger: newLedger, ledgerAdd: ledgerAdd, checkAnswer: checkAnswer, checkMeta: checkMeta,
    esc: esc, mdHtml: mdHtml, mdPlain: mdPlain, copyPayload: copyPayload,
    createAsk: createAsk
  };
});
