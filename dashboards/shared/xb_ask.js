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
  var TOOL_TEXT_MAX_BYTES = 1000;        // the 1 KB tool text limit: Claude refuses the whole question when a tool's description is longer
  var HISTORY_MAX_BYTES = 60 * 1024;     // earlier turns kept, oldest dropped first
  var PROMPT_MAX_BYTES = 240 * 1024;     // the whole call, unless the host's limit is lower
  var SNAPSHOT_MAX_BYTES = { tools: 40 * 1024, snapshot: 150 * 1024 };
  var SNAPSHOT_LEVELS = 4;               // view snapshot detail levels: 0 = full ... 3 = smallest

  // Which model answers (owner, 23 Dec 2026, INT-AUT292-013 and 014): always the newest Opus at High, found by the
  // page itself, and the page names the model that really answered. Claude has no "newest Opus" setting, so MODEL.id
  // is only the starting point: after the first answer of the day the page tries the next likely names (lookForNewer).
  // Moving MODEL.id up is optional; it saves a new browser its first question on an older Opus.
  var MODEL = { id: "claude-opus-5-6", tier: "complex", effort: "high" };
  var NEXT_MINORS = 4;                   // versions looked ahead, besides the next major one: names do get skipped
  var MODEL_KEY = "xb_ask_model";        // browser storage: { id: the newest Opus that answered here, day: the last day of tries }
  var TRY_PROMPT = "Reply with only: ok";
  var TIER_NAME = { quick: "Claude's quick model", "default": "Claude's everyday model", complex: "Claude's most capable model" };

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
  function version(id) {
    var m = /^claude-opus-(\d{1,2})(?:-(\d{1,2}))?$/.exec(str(id));
    return m ? { major: +m[1], minor: +(m[2] || 0) } : null;
  }
  function modelName(id) { var v = version(id); return "Opus " + v.major + (v.minor ? "." + v.minor : ""); }
  function isNewer(id, than) {
    var a = version(id), b = version(than);
    return !!a && (a.major > b.major || (a.major === b.major && a.minor > b.minor));
  }
  // The names an Opus after this one is likely to have, newest first.
  function nextModels(id) {
    var v = version(id), out = ["claude-opus-" + (v.major + 1)];
    for (var n = NEXT_MINORS; n > 0; n--) out.push("claude-opus-" + v.major + "-" + (v.minor + n));
    return out;
  }
  var HIGH = " \u00b7 " + MODEL.effort.charAt(0).toUpperCase() + MODEL.effort.slice(1);
  function statusLine(name, snapshotMode) {
    return name + ", uses your Claude usage" + (snapshotMode ? ", snapshot mode (tools not available here)" : "");
  }
  // Which model answered. Claude names it (modelApplied) only when it is the one asked for; otherwise its own
  // choice for the tier answered, and no name is given, so none is shown.
  function answeredBy(res, asked) {
    if (res && res.modelApplied === asked) return { name: modelName(asked) + HIGH, text: "Answered by " + modelName(asked) + HIGH + ".", warn: false };
    var tier = TIER_NAME[res && res.modelTierApplied] || "Another Claude model";
    return { name: tier + " (name not given)", warn: true,
      text: tier + " answered, and Claude did not say which one. " + modelName(asked) + " was not available (not on your plan, unavailable or busy)." };
  }

  // ---- Errors from the sample call -> what the viewer reads.
  // off: Ask Claude is turned off for this view (never ask again); keep: keep any partial answer;
  // noTools: the host refused the tools, so the same question goes once more in snapshot mode. invalid_request is
  // the code for a tool Claude cannot accept; it has other causes too, so an answer already on screen is kept.
  function describeError(e, makeRef) {
    var code = e && e.code;
    var asIs = function () { return "Claude could not answer just now. Reference: " + (makeRef ? makeRef(code || "ask") : str(code || "ask")); };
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
      case "invalid_request": return { keep: true, noTools: !e.text, text: asIs() };
      default: return { keep: true, text: asIs() };
    }
  }

  // ---- Tools
  // A tool may only read the page's data. Ruling (8 Dec 2026): Ask Claude drafts, but never sends anything,
  // so a tool whose name holds a word that sends, posts, saves or changes something (anywhere in the name:
  // gmail_send, draft_and_send) is refused when the page registers it. Nouns such as store, share and order
  // are read words here (store_sales, share_by_size, order_lines). A refused read tool is renamed, loudly.
  var WRITE_WORDS = ["send", "email", "mail", "post", "publish", "forward", "reply", "notify", "whatsapp", "sms", "telegram",
    "write", "save", "delete", "remove", "update", "create", "set", "put", "upload", "submit", "pay", "sync", "import",
    "push", "insert", "edit", "modify", "cancel", "approve", "transfer", "refund"];
  function writesSomething(name) {
    return str(name).toLowerCase().split("_").some(function (w) { return WRITE_WORDS.indexOf(w) >= 0; });
  }
  function checkToolDef(def) {
    if (!def || typeof def !== "object") throw fail("tool_def", "not an object");
    if (!/^[a-z][a-z0-9_]{0,63}$/.test(str(def.name))) throw fail("tool_def", "bad name " + str(def.name));
    if (writesSomething(def.name)) throw fail("tool_def", def.name + " looks like it sends or changes something; Ask Claude tools only read");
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
  // A label is a short name, then any notes after ": " or in brackets. The tool's own text is capped, so it holds
  // the short names, or none when even those do not fit; the form lists every key, and the first message (see
  // buildRules) says in full what each page holds.
  function viewText(views) {
    var head = "The figures one page or tab of this dashboard shows, for any of them, whatever is on screen. ";
    var tail = "VIEWS in the first message says what each holds. Filters you leave out use the page's current filters.";
    var text = head + "Views: " + views.map(function (v) { return v.key + " (" + v.label.split(/: | \(/)[0] + ")"; }).join("; ") + ". " + tail;
    return bytesLen(text) <= TOOL_TEXT_MAX_BYTES ? text : head + tail;
  }
  function viewToolDef(views, params) {
    var byKey = {};
    views.forEach(function (v) { byKey[v.key] = v; });
    return {
      name: "get_view",
      description: viewText(views),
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

  // ---- Snapshot mode: every view, at the most detail that fits. The same rule as tools mode: a view result
  // with no period or as-of time is not data (its figures may not have loaded), so it is sent as "not available".
  function snapshotAll(views, level) {
    var out = {};
    views.forEach(function (v) {
      var data, period = "";
      try {
        data = v.snapshot({}, level);
        if (!data || typeof data !== "object" || Array.isArray(data)) data = "not available: the view returned no data";
        else if (!(period = periodOf(data))) data = "not available: no period or as-of time (its figures may not have loaded)";
      } catch (e) { data = "not available: " + str(e && e.message); }
      out[v.key] = { label: v.label, source: { files: [].concat(v.source || []).map(str), period: period }, data: data };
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
  // o: { skeleton, page (the page's WHAT THE DATA IS block), pageName, today, toolsOn, toolNames, views }
  // Placeholders: {{page}}, {{today}}, {{mode}}. Any other {{...}} left over is an error (a typo would
  // otherwise reach Claude as literal text).
  function buildRules(o) {
    if (!str(o.skeleton).trim()) throw fail("rules", "no skeleton");
    if (!str(o.page).trim()) throw fail("rules", "no page data block");
    var mode = o.toolsOn
      ? "TOOLS: " + (o.toolNames || []).join(", ") + ". Use get_view for any page or tab and the other tools for anything a tab does not show. Fetch what the question needs; do not answer from VIEW NOW alone." +
        "\nVIEWS (get_view):\n" + (o.views || []).map(function (v) { return "- " + v.key + ": " + v.label; }).join("\n")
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
    { re: /exactly two lines|two-line refusal/i, why: "no scripted refusals; answer first (ruling 5)" },
    { re: /\b(from|in|on|to|into|of) the (hub |manual )?inputs? sheet\b|\bmanual tab\b/i, why: "there is no inputs sheet; a manual figure is used only when the viewer gives it (ruling 4)" }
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
  // A currency in front of a figure: S$, US$, HK$, A$, $, €, £, ¥ or a code (SGD 1200, RM50).
  var CURRENCY = "(?:[A-Z]{1,3}\\$|\\$|€|£|¥|(?:SGD|USD|MYR|RM|HKD|AUD|EUR|GBP|JPY|CNY)\\s?)";
  var MONEY_WORD = new RegExp("^[~≈]?[-−+]?" + CURRENCY + "\\d", "i");   // S$1,100.00, -S$10.00, ~HK$1,100, SGD1200
  // "-S$10.00" is minus ten only when the dash is attached: a dash after a digit or letter is a range or a
  // join ("S$100-S$200"), and a dash with a space after it is a separator ("Sales - S$500").
  var SIGNED_MONEY = new RegExp("(^|[^A-Za-z0-9_.])[-−](" + CURRENCY + ")(?=\\d)", "gi");
  function ledgerAdd(led, v) {
    if (typeof v === "number") { if (isFinite(v)) led.nums.push(v); return; }
    if (typeof v === "string") {
      if (!/\d/.test(v)) return;
      if (v.length <= 120) led.strs[v] = 1;
      // Dates and seasons inside a string are not figures ("2026-08-01 to 2026-12-07" must not add 1, 8 or 12).
      var t = stripDates(v), m;
      // "-S$10.00" is minus ten: move the sign past the currency so the number keeps it.
      t = t.replace(SIGNED_MONEY, "$1$2-");
      NUM_IN_TEXT.lastIndex = 0;
      while ((m = NUM_IN_TEXT.exec(t))) led.nums.push(parseFloat(m[0].replace(/,/g, "")));
      // Words that hold a digit (item codes, sizes, labels) are known strings too. Money is a figure, not a
      // word: "S$1,100.00" splits at its comma, and a known "S$1" would cut an answer's S$1,100.00 to "100.00".
      v.split(/[\s,;:()[\]{}"|]+/).forEach(function (w) {
        if (/\d/.test(w) && /[A-Za-z]/.test(w) && w.length <= 60 && !MONEY_WORD.test(w)) led.strs[w] = 1;
      });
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
    /\b(?:FY|Q|H|T|W)\d{1,4}\b/g                                                           // FY2026, Q1, H2, T1, week W49
  ];
  // A year on its own (2015-2035) is a date, unless it is money (S$2025) or a count (2030 pairs).
  var YEAR_RE = /(S\$|\$|SGD\s?|USD\s?|RM\s?)?\b20(?:1[5-9]|2\d|3[0-5])\b(?!\s*(?:%|units?|pcs|pieces|pairs?|items?|orders?|styles?|lines?|sets?|skus?|customers?|members?|dollars?|sgd))/gi;
  function stripDates(s) {
    DATE_RES.forEach(function (re) { s = s.replace(re, " "); });
    return s.replace(YEAR_RE, function (m, money) { return money ? m : " "; });
  }
  // A label word marks a worked-out figure (ruling 3 and 4). An actual word states a figure as a fact of the
  // past or present; a label never covers a figure an actual word applies to.
  var LABEL_RE = /\b(suggest(?:ion|ions|ed)?|forecast(?:s|ed)?|estimat(?:e|es|ed|ion)|projection|projected|assum(?:e|es|ed|ing|ption|ptions))\b/i;
  var ACTUAL_RE = /\b(sold|actuals?|actually|was|were|had|received|ordered|bought|went out|shipped|on hand|in stock|so far|to date|invoiced|booked|recorded)\b/i;
  var CUE_RE = new RegExp(LABEL_RE.source + "|" + ACTUAL_RE.source, "gi");
  function cueOf(text) { return ACTUAL_RE.test(text) ? "actual" : LABEL_RE.test(text) ? "label" : null; }
  var LIMITS_FIRST_RE = /^(?:[#>*_\s]*)(sorry|unfortunately|i (?:can'?t|cannot|am unable|'m unable|am not able)|limitations?\b|what i can'?t do|what i cannot do|before i (?:start|answer)|i don'?t have access)/i;
  var CANT_DO_RE = /^\s*(?:#{1,6}\s*|\*\*|__)?\s*(what i (?:can'?t|cannot|can not|am not able to) do|limitations|what (?:this|the) (?:page|dashboard|data) (?:can'?t|cannot) (?:do|answer))\b/im;
  var MISSING_RE = /not in the data/i;
  var HINT_RE = /\b(tab|page|file|folder|sheet|inputs?|ask|open|load|upload|export|add|type|enter|autocount|drive|finance lead|buying team|report|from)\b/i;
  var CODE_RE = /\b[A-Z]{1,6}[-/]?\d{3,}[A-Z0-9-]*\b/g;   // document, order or member number shapes

  function decimals(s) { var i = s.indexOf("."); return i < 0 ? 0 : s.length - i - 1; }
  var WORDCH = /[A-Za-z0-9]/;
  // Cut every whole-token occurrence of the known strings (each holds a letter and a digit: item codes,
  // seasons, labels). Never part of a longer token: "FK-1001" must not cut "FK-10012".
  function cutKnown(s, known) {
    known.forEach(function (k) {
      var i = s.indexOf(k);
      while (i >= 0) {
        if (!WORDCH.test(s.charAt(i - 1)) && !WORDCH.test(s.charAt(i + k.length))) s = s.slice(0, i) + " ".repeat(k.length) + s.slice(i + k.length);
        i = s.indexOf(k, i + 1);
      }
    });
    return s;
  }
  // Figures the page's rules state with their wording ("about 9 months ahead" gives "9 months"; a ratio such as
  // 3:2:1 as it stands). Only these count as given by the rules, never a bare number in the rules text.
  function rulesPhrases(text) {
    var out = [], seen = {}, m, re = /(^|[^A-Za-z0-9.,])((?:\d+:)+\d+|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(%?)(?:[ \t]+([A-Za-z]+))?/g;
    while ((m = re.exec(str(text)))) {
      var p = /:/.test(m[2]) ? m[2] : m[4] ? m[2] + m[3] + " " + m[4].toLowerCase() : "";
      if (p && !seen[p]) { seen[p] = 1; out.push({ phrase: p, figure: m[2] + m[3] }); }
    }
    return out;
  }
  function cutRules(s, phrases, found) {
    phrases.forEach(function (r) {
      var low = s.toLowerCase(), i = low.indexOf(r.phrase);
      while (i >= 0) {
        if (!/[A-Za-z0-9.,]/.test(s.charAt(i - 1)) && !WORDCH.test(s.charAt(i + r.phrase.length))) {
          s = s.slice(0, i) + " ".repeat(r.phrase.length) + s.slice(i + r.phrase.length);
          found.push(r.figure);
          low = s.toLowerCase();
        }
        i = low.indexOf(r.phrase, i + 1);
      }
    });
    return s;
  }
  // Pull the figures out of one line or cell, after known strings, dates, seasons and list numbers are taken
  // out (each replaced by spaces of the same length, so positions still match the words around a figure).
  // A sign counts only when it is attached to the figure ("-120.50", "+S$120.50"); "- 5" is a list dash.
  function figuresIn(line, knownStrs) {
    var s = cutKnown(" " + line + " ", knownStrs);
    s = stripDates(s);
    s = s.replace(/^\s*(?:[-*>]\s*)?\d+[.)]\s+/, function (x) { return " ".repeat(x.length); });   // "1. " list number
    s = s.replace(/\b(SGD|USD|MYR|RM)(?=\d)/g, "$1 ");             // "SGD1200" is money, not a code
    var codes = [], m;
    CODE_RE.lastIndex = 0;
    while ((m = CODE_RE.exec(s))) codes.push(m[0]);
    s = s.replace(CODE_RE, function (x) { return " ".repeat(x.length); });
    var out = [], re = /(^|[^A-Za-z0-9_.])([-−+])?(S\$|\$|SGD\s?|RM\s?)?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s?%|\s?[kKmM]\b|\s(?:thousand|million|mil)\b)?/g;
    while ((m = re.exec(s))) {
      var txt = m[4] + (m[5] || ""), v = parseFloat(txt.replace(/,/g, "")), d = decimals(txt), suf = str(m[6]).trim().toLowerCase();
      if (suf === "k" || suf === "thousand") { v *= 1000; d = Math.max(0, d - 3); }
      else if (suf === "million" || suf === "mil" || (suf === "m" && (m[3] || /\d\.\d/.test(txt)))) { v *= 1e6; d = Math.max(0, d - 6); }
      var sign = m[2] === "+" ? 1 : m[2] ? -1 : 0, at = m.index + m[1].length;
      out.push({ text: m[0].replace(/^[^-−+S$R\d]+/, "").trim(), value: sign < 0 ? -v : v, sign: sign, dec: d, pct: suf === "%", money: !!m[3],
        at: at, end: m.index + m[0].length });
    }
    return { figures: out, codes: codes, s: s };
  }
  function near(a, b, tol) { return Math.abs(a - b) <= tol; }
  // A figure read from the data: within half a unit of its last shown place. A figure with no sign may be the
  // size of a negative value (a fee of -120.50 stated as "fees of S$120.50"); a stated sign must match.
  function directMatch(f, sorted) {
    var tol = 0.5 * Math.pow(10, -f.dec) + 1e-9;
    var at = function (x, t) { return hasNear(sorted, x, t) || (!f.sign && hasNear(sorted, -x, t)); };
    if (at(f.value, tol)) return true;
    // 32.9% may be stored as the fraction 0.329: the same tolerance, in fraction terms.
    return f.pct && at(f.value / 100, tol / 100);
  }
  // Simple arithmetic on figures shown in the answer (and the column totals of its tables): sum,
  // difference, ratio (per day, per week), percentage share and percentage change. One unit of the last
  // shown place. No products: with many figures in an answer, products of pairs would excuse almost any number.
  // A percentage may be a share (a / b) or a change ((a - b) / b) of plain figures, or a difference of two
  // percentages (points). A plain figure may be a sum or difference of plain figures, or, when it shows
  // decimals, their ratio (units per day). Half a unit of the last shown place, as for figures read
  // straight from the data. pool: [{ value, pct }], traced figures only.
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
  // The nearest label or actual word before and after a figure, inside its clause (a clause ends at . ; ! ?).
  function cuesAround(s, f) {
    var start = 0, end = s.length, m, re = /[.;!?](?=\s|$)/g;
    while ((m = re.exec(s))) { if (m.index < f.at) start = m.index + 1; else if (m.index >= f.end - 1) { end = m.index; break; } }
    var before = null, after = null, clause = s.slice(start, end);
    CUE_RE.lastIndex = 0;
    while ((m = CUE_RE.exec(clause))) {
      var kind = LABEL_RE.test(m[0]) ? "label" : "actual";
      if (start + m.index + m[0].length <= f.at) before = kind;
      else if (start + m.index >= f.end && !after) after = kind;
    }
    return { before: before, after: after };
  }
  // A heading, a bold line or a line ending with ":" can caption the block that follows it.
  function isCaption(line) { return /^\s*#{1,6}\s/.test(line) || /^\s*(\*\*|__)[^*_]+(\*\*|__):?\s*$/.test(line) || /:\s*(\*\*|__)?\s*$/.test(line); }

  /* checkAnswer(text, ctx) -> { ok, figures: {verified, given, rules, derived, labelled, unverified}, codes, opensWithLimits,
   *   cantDoSection, missingNoHint, firstLine, words }
   * ctx: { ledger, questions: [the viewer's own messages], rules: the page's rules text (its figures count only
   *   with their wording), allowEstimates: true on pages where forecasts and estimates are allowed; false on the stock page }
   * Labels: a figure counts as worked out ("labelled": allowed only with allowEstimates) when it is not in the data,
   * not arithmetic on traced figures, and a label word (suggestion, forecast, estimate, assumption) covers it:
   *   - in prose, of the label and actual words (sold, was, were, received, on hand ...) in its clause, the
   *     nearest one before it is a label word and the nearest one after it is not an actual word; a caption
   *     (heading, bold line or "...:" line) with a label word counts as a label word at the start of every
   *     clause of the next block (up to a blank line), and of no block after that;
   *   - in a table, its column header, its row's first cell or its own cell has a label word and none of those
   *     has an actual word; a caption labels a table only when the table has one column of figures.
   * An actual a label does not cover must be in the data: "## Forecast" over "26FW sold 9,999" is flagged. */
  function checkAnswer(text, ctx) {
    ctx = ctx || {};
    var led = ctx.ledger || newLedger(), sorted = ledgerSorted(led);
    var known = Object.keys(led.strs).filter(function (k) { return k.length >= 2 && /[A-Za-z]/.test(k); }).sort(function (a, b) { return b.length - a.length; });
    var given = newLedger();
    (ctx.questions || []).forEach(function (q) { ledgerAdd(given, q); });
    var givenSorted = ledgerSorted(given), phrases = rulesPhrases(ctx.rules);
    var lines = str(text).replace(/\r/g, "").split("\n");
    var res = { verified: [], given: [], rules: [], derived: [], labelled: [], unverified: [] }, codes = [], all = [], pending = [];
    var table = null, tables = [], inCode = false, words = 0, cap = false, blockCap = false;
    lines.forEach(function (line) {
      if (/^\s*```/.test(line)) { inCode = !inCode; return; }
      var isRow = !inCode && /^\s*\|/.test(line);
      if (/^\s*\|?\s*:?-{2,}[-|:\s]*$/.test(line) && /\|/.test(line)) return;          // table separator
      if (!line.trim()) { table = null; blockCap = false; return; }
      if (!isRow) { words += line.split(/\s+/).filter(Boolean).length; if (table) { table = null; blockCap = false; } }
      if (isRow && !table) { table = { cols: {}, colCue: {}, figCols: {}, rows: 0, caption: cap || blockCap }; tables.push(table); cap = false; }
      var caption = !isRow && isCaption(line);
      if (!isRow && !caption && cap) { blockCap = true; cap = false; }
      var cells = isRow ? tableCells(line) : [line];
      var header = isRow && table.rows === 0, rowCue = isRow && !header ? cueOf(cells[0]) : null;
      var totalRow = isRow && !header && TOTAL_ROW_RE.test(cells[0]);
      cells.forEach(function (cell, ci) {
        if (header) table.colCue[ci] = cueOf(cell);
        var found = [], got = figuresIn(cutRules(cell, phrases, found), known);
        found.forEach(function (t) { res.rules.push(t); });
        got.codes.forEach(function (c) { if (!led.strs[c] && !given.strs[c]) codes.push(c); });
        got.figures.forEach(function (f) {
          if (isRow) {
            var srcs = [header ? null : table.colCue[ci], ci > 0 ? rowCue : null, cueOf(cell)];
            f.labelled = srcs.indexOf("label") >= 0 && srcs.indexOf("actual") < 0;
            f.actual = srcs.indexOf("actual") >= 0;
            if (!header) { f.table = table; table.figCols[ci] = 1; }
          } else {
            var cue = cuesAround(got.s, f);
            f.labelled = (cue.before === "label" || (!cue.before && blockCap)) && cue.after !== "actual";
          }
          f.total = totalRow;
          all.push(f);
          if (isRow && !header) (table.cols[ci] = table.cols[ci] || []).push(f);
          if (directMatch(f, sorted)) { f.kind = "verified"; return; }
          if (hasNear(givenSorted, f.value, 0.5 * Math.pow(10, -f.dec) + 1e-9)) { f.kind = "given"; return; }
          pending.push(f);
        });
      });
      if (isRow) table.rows++;
      if (caption) { cap = !!(LABEL_RE.test(line) && !ACTUAL_RE.test(line)); blockCap = false; }
    });
    // A caption labels a table only when the table has a single column of figures.
    all.forEach(function (f) { if (f.table && f.table.caption && !f.actual && Object.keys(f.table.figCols).length === 1) f.labelled = true; });
    var traced = function (f) { return !!f.kind; };
    for (var pass = 0; pass < 2; pass++) {
      // Column totals of each table whose figures are all traced (a Total row left out), as inputs for shares.
      var colSums = [];
      tables.forEach(function (t) { Object.keys(t.cols).forEach(function (k) {
        var c = t.cols[k].filter(function (f) { return !f.total; });
        if (c.length > 1 && c.every(traced)) colSums.push({ value: c.reduce(function (n, f) { return n + f.value; }, 0), pct: c.every(function (f) { return f.pct; }) });
      }); });
      var pool = all.filter(traced).concat(colSums).slice(0, 300);
      pending = pending.filter(function (f) {
        // A column total: the sum of the other figures in its column, when every one of them is traced.
        var inCol = tables.some(function (t) { return Object.keys(t.cols).some(function (k) {
          var c = t.cols[k];
          if (c.indexOf(f) < 0 || c.length < 2) return false;
          var others = c.filter(function (g) { return g !== f; });
          if (!others.every(traced)) return false;
          return near(Math.abs(f.value), Math.abs(others.reduce(function (n, g) { return n + g.value; }, 0)), Math.pow(10, -f.dec) * c.length + 1e-9);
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
  function listOf(xs, n) { return xs.slice(0, n).join(", ") + (xs.length > n ? " and " + (xs.length - n) + " more" : ""); }
  // The line under an answer when its check found something, with the figures by value. Empty when it passed
  // with nothing to point out.
  function checkMeta(c) {
    var parts = [];
    if (c.opensWithLimits) parts.push("The answer opens with what it cannot do instead of the answer.");
    if (c.cantDoSection) parts.push("The answer has a \"what I can't do\" section.");
    if (c.missingNoHint.length) parts.push("It says something is not in the data without saying how to get it.");
    if (c.figures.unverified.length) parts.push("Check these figures: " + listOf(c.figures.unverified, 8) + ". The page could not find them in the data Claude read for this chat.");
    if (c.codes.length) parts.push("Check these codes: " + listOf(c.codes, 5) + ". They are not in the data Claude read.");
    if (c.figures.labelled.length) parts.push("Worked out, not read from the data (marked as a suggestion, forecast or estimate): " + listOf(c.figures.labelled, 8) + ".");
    if (c.figures.given.length) parts.push("Taken from your message, not found in the data: " + listOf(c.figures.given, 8) + ".");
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
    var S = { history: [], questions: [], ledger: newLedger(), lim: null, limTried: false, noTools: false, gen: 0, lastName: "", model: {} };
    // ---- The newest Opus. Kept in the browser, so every page load starts from it; in this session only where storage is blocked.
    function storage() {
      if (cfg.storage !== undefined) return cfg.storage;
      try { return localStorage; } catch (e) { return null; }
    }
    function recall() {
      var m = null;
      try { m = JSON.parse(storage().getItem(MODEL_KEY)); } catch (e) { /* no storage, or not ours */ }
      m = m && typeof m === "object" ? m : S.model;
      // Never older than the page's own starting point, and never a name that is not an Opus.
      return { id: m.id === MODEL.id || isNewer(m.id, MODEL.id) ? m.id : "", day: str(m.day) };
    }
    function keep(id, day) {
      S.model = { id: id, day: day };
      try { storage().setItem(MODEL_KEY, JSON.stringify(S.model)); } catch (e) { /* this session only */ }
    }
    // After an answer: remember the model that gave it, or forget one that no longer answers.
    function learn(asked, answered) {
      var m = recall();
      if (!answered && m.id === asked) keep("", m.day);
      else if (answered && (!m.id || isNewer(asked, m.id))) keep(asked, m.day);
    }
    // At most once a day per browser, and only after a question was answered: ask the next likely names for one word,
    // one at a time. A name that does not exist is answered by the quick tier, so a miss is cheap. The first name that
    // answers is used from the next question on. A refusal ends the tries for the day (a name on hold only skips it).
    async function lookForNewer() {
      var m = recall();
      if (m.day === today()) return;
      keep(m.id, today());
      var names = nextModels(m.id || MODEL.id);
      for (var i = 0; i < names.length; i++) {
        try {
          var r = await cfg.sample(TRY_PROMPT, { model: names[i], modelTier: "quick", effort: "low", cache: false });
          if (r && r.modelApplied === names[i]) { learn(names[i], true); return; }
        } catch (e) {
          if (!e || e.code !== "sampling_disabled") return;
        }
      }
    }
    async function limits() {
      if (!S.limTried && typeof cfg.sample.limits === "function") {
        S.limTried = true;
        try { S.lim = await cfg.sample.limits(); } catch (e) { S.lim = null; }
      }
      return S.lim;
    }
    function today() { return cfg.today ? cfg.today() : new Date().toLocaleDateString("en-SG", { timeZone: "Asia/Singapore", day: "numeric", month: "short", year: "numeric" }); }
    function record(entry) { ledgerAdd(S.ledger, entry.result); }
    // Figures the page's own rules state with their wording (for example "about 9 months ahead") count as given.
    function checkCtx() { return { ledger: S.ledger, questions: S.questions, rules: str(cfg.rules.page), allowEstimates: !!cfg.allowEstimates }; }
    function clear() { S.gen++; S.history = []; S.questions = []; S.ledger = newLedger(); S.noTools = false; }
    function lead(useTools, toolNames, snapJson) {
      var rules = buildRules({ skeleton: cfg.rules.skeleton, page: cfg.rules.page, pageName: cfg.rules.pageName, today: today(), toolsOn: useTools, toolNames: toolNames, views: cfg.views });
      var now = cfg.viewNow ? cfg.viewNow() : {};
      var txt = rules + "\n\nVIEW NOW (the tab and filters on screen; \"this\" and \"here\" mean this):\n" + JSON.stringify(now);
      if (snapJson) txt += "\n\nDATA SNAPSHOT (snapshot mode: every view, rebuilt for this message; it replaces any earlier snapshot):\n" + snapJson;
      return txt;
    }
    // Tells whoever maintains the page why Claude refused a call: the host's own message, without the question.
    function logRefusal(e, q) {
      try { console.warn("Ask Claude: the call was refused (" + str(e.code) + "): " + str(e.message).split(q).join("[question]").slice(0, 300)); } catch (x) { /* console blocked */ }
    }
    /* send(question, { onText, signal }) -> { text, meta, warn, check, snapshotMode, blocked, off } */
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
      if (!retried) S.questions.push(q);
      var asked = recall().id || MODEL.id;
      try {
        var lim = await limits();
        var useTools = !!(lim && lim.tools) && !S.noTools;
        var maxCount = useTools && lim.tools.maxCount > 0 ? lim.tools.maxCount : 0;
        var tools = useTools ? buildTools(cfg.views, cfg.viewParams, cfg.tools, record, maxCount) : null;
        var snap = useTools ? null : fitSnapshot(cfg.views, SNAPSHOT_MAX_BYTES.snapshot);
        if (!useTools && !snap) throw fail("prompt_too_large");
        var built = buildTurns(lead(useTools, tools ? tools.map(function (t) { return t.name; }) : [], snap ? JSON.stringify(snap) : ""), S.history, q, lim && lim.maxPromptBytes);
        if (!built) throw fail("prompt_too_large");
        if (snap) ledgerAdd(S.ledger, snap.views);          // not detail_level: it is not a figure of the data
        if (cfg.viewNow) ledgerAdd(S.ledger, cfg.viewNow());
        var opts = Object.assign({ signal: o.signal, cache: false, onText: function (ev) { if (gen === S.gen && o.onText) o.onText(str(ev && ev.text)); } },
          { model: asked, modelTier: MODEL.tier, effort: MODEL.effort });
        if (tools) opts.tools = tools;
        var res = await cfg.sample(built.turns, opts);
        if (gen !== S.gen) return { text: "", meta: "", stale: true };
        var text = str(res && res.text);
        var check = checkAnswer(text, checkCtx());
        var who = answeredBy(res, asked), cm = checkMeta(check);
        S.lastName = who.name;
        learn(asked, !who.warn);
        lookForNewer();                                     // not awaited: the answer never waits for it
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
        if (e && (e.code === "invalid_request" || e.code === "tools_unavailable")) logRefusal(e, q);
        // Tools refused by the host: answer the same question once more, in snapshot mode.
        if (er.noTools && useTools) { S.noTools = true; return send(question, o, true); }
        // A newer Opus this viewer may not use any more: ask the page's own starting model, once.
        if (e && e.code === "sampling_disabled" && asked !== MODEL.id && !e.text) { learn(asked, false); return send(question, o, true); }
        var partial = er.keep && e && typeof e.text === "string" ? e.text : "";
        // An interrupted answer is checked too: its figures reach the viewer like a whole answer's.
        var pc = partial ? checkAnswer(partial, checkCtx()) : null;
        S.history.push({ role: "user", content: q }, { role: "assistant", content: partial ? partial + "\n[answer interrupted]" : "[no answer: " + er.text + "]" });
        return { text: partial, meta: [partial ? "Answer interrupted." : "", er.text, pc ? checkMeta(pc) : ""].filter(Boolean).join(" "), warn: true, off: !!er.off, error: str(e && e.code) || "error", check: pc };
      }
    }
    return {
      send: send, clear: clear, limits: limits,
      // The model that gave the last answer; before one, the last to answer in this browser. Never a name that has not answered.
      status: function () {
        var id = recall().id;
        return statusLine(S.lastName || (id ? modelName(id) : "Newest Opus") + HIGH, S.limTried && (!(S.lim && S.lim.tools) || S.noTools));
      },
      ledger: function () { return S.ledger; }
    };
  }

  return {
    RESULT_MAX_BYTES: RESULT_MAX_BYTES, HISTORY_MAX_BYTES: HISTORY_MAX_BYTES, PROMPT_MAX_BYTES: PROMPT_MAX_BYTES,
    MODEL: MODEL, modelName: modelName, nextModels: nextModels, answeredBy: answeredBy, describeError: describeError,
    checkToolDef: checkToolDef, wrapTool: wrapTool, viewToolDef: viewToolDef, buildTools: buildTools, fitResult: fitResult, periodOf: periodOf,
    snapshotAll: snapshotAll, fitSnapshot: fitSnapshot,
    parseRulesDoc: parseRulesDoc, buildRules: buildRules, lintRules: lintRules, buildTurns: buildTurns,
    newLedger: newLedger, ledgerAdd: ledgerAdd, checkAnswer: checkAnswer, checkMeta: checkMeta,
    esc: esc, mdHtml: mdHtml, mdPlain: mdPlain, copyPayload: copyPayload,
    createAsk: createAsk
  };
});
