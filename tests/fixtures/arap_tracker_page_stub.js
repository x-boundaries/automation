/* Test stub for dashboards/arap_tracker/arap_tracker.html (tests/test_arap_tracker_page.py). Made-up data only.
 *
 * It fixes the clock to the made-up file's day (17 Nov 2026), gives each frame an in-memory localStorage, and stands in
 * for window.claude: Google Drive (the made-up file as gzip in window.__ARAP_FEED), the page's own database (start dates
 * and notes, kept here so a save is seen by the page) and a Claude that records everything it is given and runs every
 * tool the page offers. Then it drives the page and leaves what it saw in window.__ap_result, with window.__ap_done = true.
 * window.__AP_SCENARIO names what to do: the keys of S below. */
(function () {
  "use strict";
  var MARKER = "NOTE-MARKER-7Q9";
  var S = {
    in: { side: "ar" }, out: { side: "ap" },
    instart: { side: "ar", dates: { ar_start_date: "2026-08-15", ap_start_date: null } },
    outstart: { side: "ap", dates: { ar_start_date: null, ap_start_date: "2026-05-01" } },
    inhide: { side: "ar", hide: true },
    savedates: { steps: "savedates" }, cleardates: { dates: { ar_start_date: "2026-08-15", ap_start_date: "2026-05-01" }, steps: "cleardates" },
    savenotes: { steps: "savenotes" }, savefails: { saveError: true, steps: "savenotes" },
    notes: { steps: "notes" }, filters: { steps: "filters" }, layout: { steps: "layout" },
    nodb: { noDb: true, steps: "nodb" },
    ask: { steps: "ask" }, norules: { steps: "norules" },
    gate: { drive: "gate", locked: true }, nofolder: { drive: "nofolder", locked: true }, nomcp: { noMcp: true, locked: true }, testfeed: { drive: "testfeed", locked: true }
  };
  var scn = S[window.__AP_SCENARIO];

  var Real = Date, off = Real.parse("2026-11-17T14:45:00+08:00") - Real.now();
  function Fake() {
    var a = Array.prototype.slice.call(arguments);
    if (!(this instanceof Fake)) return new Real(Real.now() + off).toString();
    return a.length ? new (Function.prototype.bind.apply(Real, [null].concat(a)))() : new Real(Real.now() + off);
  }
  Fake.prototype = Real.prototype; Fake.now = function () { return Real.now() + off; }; Fake.parse = Real.parse; Fake.UTC = Real.UTC;
  window.Date = Fake;
  var store = scn.hide ? { "xb-arap-tracker-hide-shop-v1": "1" } : {};
  Object.defineProperty(window, "localStorage", { configurable: true, value: {
    getItem: function (k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem: function (k, v) { store[k] = String(v); }, removeItem: function (k) { delete store[k]; } } });

  var errs = [], drive = [], used = [], writes = [], asked = [], tools = [];
  window.addEventListener("error", function (e) { errs.push(String(e.message)); });
  window.addEventListener("unhandledrejection", function (e) { errs.push(String(e.reason && (e.reason.code || e.reason.message) || e.reason)); });
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function fail(code) { var e = new Error(code); e.code = code; return e; }
  var mcp = { callTool: async function (server, tool, input) {
    drive.push(server + ":" + tool); await sleep(5);
    if (scn.drive === "gate") throw fail("server_not_connected");
    if (server === "Google Drive" && tool === "search_files") {
      if (/google-apps\.folder/.test(String(input.query || "")) && input.query.indexOf("title = 'AC2 ARAP Aging (latest)' and ") !== 0) throw new Error("another folder search: " + input.query);
      if (/google-apps\.folder/.test(String(input.query || ""))) return { payload: { files: scn.drive === "nofolder" ? [] : [{ id: "fold-1", title: "AC2 ARAP Aging (latest)", modifiedTime: "2026-11-17T06:30:00Z" }] } };
      return { payload: { files: [{ id: "feed-1", title: "arap_dashboard_feed.json.gz", modifiedTime: "2026-11-17T06:30:06Z" }] } };
    }
    if (server === "Google Drive" && tool === "download_file_content") return { payload: { content: window.__ARAP_FEED[scn.drive === "testfeed" ? "test" : "live"] } };
    throw new Error("the page called " + server + " " + tool);
  } };

  // The database: one start-dates document and the notes. The same shapes as the live page's.
  function entry(text, date, day) { return { text: text, date: date, saved_at: day + "T02:00:00Z" }; }
  var docs = { "settings/start_dates": scn.dates ? Object.assign({ history: [Object.assign({ saved_at: "2026-11-10T02:00:00Z" }, scn.dates)] }, scn.dates) : null,
    "notes/n+ar+DEBT-A01": { side: "ar", code: "DEBT-A01", doc_no: null, entries: [entry(MARKER + " promised to pay Friday", "2026-11-20", "2026-11-16")] } };
  if (scn.steps === "notes") {
    docs["notes/n+ar+DEBT-A04+IV-0104"] = { side: "ar", code: "DEBT-A04", doc_no: "IV-0104", entries: [entry("called, will pay", "2026-11-10", "2026-11-01")] };
    docs["notes/n+ar+DEBT-A02"] = { side: "ar", code: "DEBT-A02", doc_no: null, entries: [entry("promised", "2026-11-05", "2026-11-01"), entry("chased, no date", null, "2026-11-02")] };
    docs["notes/n+ap+CRED-B01+PI-0501"] = { side: "ap", code: "CRED-B01", doc_no: "PI-0501", entries: [entry("pay today", "2026-11-17", "2026-11-03")] };
    docs["notes/n+ar+DEBT-A01+IV-0999"] = { side: "ar", code: "DEBT-A01", doc_no: "IV-0999", entries: [entry("settled doc", "2026-11-01", "2026-11-04")] };
    docs["notes/n+ap+CRED-B03+PI-0503"] = { side: "ap", code: "CRED-B03", doc_no: "PI-0503", entries: [entry("first", "2026-11-03", "2026-11-05"), entry("moved later", "2026-11-25", "2026-11-06")] };
  }
  var watch = [];
  function tell() { watch.forEach(function (w) { w(); }); }
  var db = {
    doc: function (p) { return {
      onSnapshot: function (fn) { var send = function () { var d = docs[p]; fn({ exists: !!d, data: function () { return d; }, metadata: { fromCache: false } }); }; watch.push(send); setTimeout(send, 5); return function () {}; },
      set: async function (d) { if (scn.saveError) throw fail("unavailable"); writes.push({ path: p, data: JSON.parse(JSON.stringify(d)) }); docs[p] = d; setTimeout(tell, 5); } }; },
    collection: function (c) { return {
      onSnapshot: function (fn) {
        var send = function () { fn({ docs: Object.keys(docs).filter(function (k) { return k.indexOf(c + "/") === 0; }).map(function (k) { return { id: k.slice(c.length + 1), data: function () { return docs[k]; } }; }), metadata: { fromCache: false } }); };
        watch.push(send); setTimeout(send, 5); return function () {}; } }; }
  };
  var LIMITS = { tools: { maxCount: 16 }, maxPromptBytes: 200000 };
  async function sample(turns, opts) {
    FakeSampleLimits.request(turns, opts, LIMITS);   // refuses what the real Claude refuses
    asked.push(JSON.stringify(turns));
    for (var t of opts.tools || []) {
      var inputs = t.name === "party_detail" ? [{ party: "DEBT-A01", side: "money_in" }] : t.name === "due_bands" ? [{ side: "money_in", band: "overdue" }, { side: "money_out", band: "this_week" }]
        : t.name === "get_view" ? [{ view: "money_in" }, { view: "money_out" }] : [];
      for (var i of inputs) tools.push({ name: t.name, input: i, result: await t.execute(i) });
    }
    if (opts.onText) opts.onText({ text: "Made-up answer." });
    return { text: "Made-up answer." };
  }
  sample.limits = async function () { return LIMITS; };
  var caps = { mcp: scn.noMcp ? null : mcp, db: scn.noDb ? null : db, sample: sample, permissions: { manage: async function () {} } };
  window.claude = { use: async function (n) { used.push(n); await sleep(2); return caps[n] || null; } };

  // ---- driving and reading
  function q(sel, root) { var n = (root || document).querySelector(sel); if (!n) throw new Error("missing " + sel); return n; }
  function all(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function text(n) { return n ? n.textContent.replace(/\s+/g, " ").trim() : null; }
  function num(n) { return n ? text(n).replace(/S\$/g, "").trim() : null; }
  async function press(sel) { (typeof sel === "string" ? q(sel) : sel).click(); await sleep(0); }
  async function view(name) { await press(all("#top button").filter(function (b) { return text(b) === name; })[0]); await sleep(5); }
  function type(sel, value) { var n = q(sel); n.value = value; n.dispatchEvent(new Event("input", { bubbles: true })); }
  function choices(id) {
    q('[data-xbt-filter="' + id + '"] .fb-b').click(); var out = all('[data-xbt-filter="' + id + '"] .fb-opt').map(text); q('[data-xbt-filter="' + id + '"] .fb-b').click(); return out;
  }
  async function pick(id, words) {
    q('[data-xbt-filter="' + id + '"] .fb-b').click();
    await press(all('[data-xbt-filter="' + id + '"] .fb-opt').filter(function (o) { return text(o).indexOf(words) >= 0; })[0]);
  }

  // Every figure of one side in one age view, in the words of tests/fixtures/arap_tracker_page_before.fake.fixture.
  async function facts(side, basis) {
    var f = function (id) { return document.querySelector("#" + side + id); }, out = { rows: {}, parties: {} };
    await press('[data-basis="' + basis + '"]'); await press('[data-zero="1"]');
    var more = document.querySelector('[data-act="list-all"]'); if (more) await press(more);
    out.totals = [num(f("Outstanding")), num(f("Overdue")), num(f("Unapplied")), num(f("Docs")) + " / " + num(f("Parties"))];
    out.bars = all("#" + side + (basis === "month" ? "MonthBars" : "AgeBars") + " .val").map(num);
    out.months = f("MonthCur") ? all("tbody tr", f("MonthCur")).map(function (r) { return all("td", r).slice(1).map(num).join("|"); }) : null;
    await press('[data-due="week"]');
    out.due = ["overdue", "due_today", "this_week", "next_week", "later"].map(function (b) { return num(q("#sched-" + side + "-" + b)); });
    await press('[data-due="day"]');
    out.days = all("#" + side + "Days [data-dayval]").map(function (e) { return e.getAttribute("data-dayval") + "=" + num(e); });
    all("#" + side + "List tbody tr").forEach(function (r) {
      var v = all("td", r).slice(1).map(num);
      out.rows[r.getAttribute("data-code") || r.getAttribute("data-party")] = [v[0], v[1], v[3], v[2], v[4]].join("|");
    });
    for (var code of Object.keys(out.rows)) {
      await press("#" + side + 'List [data-party="' + code + '"]');
      var d = q("#detailPanel"), list = {};
      all("#detailDocs tbody tr[data-doc]", d).forEach(function (r) {
        var v = all("td", r), own = v.length === 8 ? 1 : 0, late = num(v[3]); if (!/^[1-9]/.test(late)) late = "-";
        list[text(q("[data-raw]", r.cells[0]))] = [num(v[1]), num(v[2]), late, num(v[4]).replace(/^Credit, |^Credit$/, ""), own ? num(v[5]).replace("\u2014", "") : "", num(v[5 + own])].join("|");
      });
      out.parties[code] = { totals: all(".figs .v", d).map(num), docs: list, months: document.querySelector("#detailMonths") ? all("#detailMonths tbody tr", d).map(function (r) { return all("td", r).slice(1).map(num).join("|"); }) : null };
      await press('[data-act="close-detail"]');
    }
    return out;
  }
  function noteTables() { var out = {}; ["followTable", "allNotes"].forEach(function (id) { out[id] = all("#" + id + " tbody tr").map(text); }); return out; }
  var SIDE = { ar: "Money in", ap: "Money out" };
  var STEPS = {
    savedates: async function () {
      await press('[data-xbt-action="dates"]'); q("#startAr").value = "2026-08-15"; await press('[data-act="dates-save"]'); await sleep(30);
      q("#startAp").value = "2026-05-01"; await press('[data-act="dates-save"]'); await sleep(30);
      return { panel: text(q("#datesPanel")) };
    },
    cleardates: async function () { await press('[data-xbt-action="dates"]'); await press('[data-act="dates-clear"]'); await sleep(30); return { panel: text(q("#datesPanel")) }; },
    savenotes: async function () {
      await view("Money in"); await press('#arList [data-party="DEBT-A01"]');
      type('[data-note-text="n+ar+DEBT-A01"]', "Second made-up note"); type('[data-note-date="n+ar+DEBT-A01"]', "2026-11-30");
      await press('[data-addnote="n+ar+DEBT-A01"]'); await sleep(30);
      var doc = q("[data-docnote]").getAttribute("data-docnote"); await press('[data-docnote="' + doc + '"]');
      type('[data-note-text$="' + doc + '"]', "Note on one document"); await press('[data-addnote$="' + doc + '"]'); await sleep(30);
      return { doc: doc, detail: text(q("#detailPanel")) };
    },
    notes: async function () {
      await view("Notes"); var out = { page: text(q("#main")), offered: { party: choices("nparty"), side: choices("nside"), state: choices("nstate") } };
      out.tables = noteTables();
      await pick("nstate", "Settled in AutoCount"); out.settled = noteTables();
      return out;
    },
    filters: async function () {
      var out = {};
      for (var s of ["ar", "ap"]) { await view(SIDE[s]); out[s] = choices("party"); }
      await view("Money in"); out.shop = choices("shop"); await pick("party", "DEBT-A02"); await sleep(5); out.opened = text(q("#detailPanel")); out.kept = JSON.parse(JSON.stringify(store));
      return out;
    },
    layout: async function () {
      var out = {}, wide = function () { return document.documentElement.scrollWidth; };
      for (var v of ["Money in", "Money out", "Notes"]) { await view(v); out[v] = wide(); }
      await view("Money in"); await press('#arList [data-party="DEBT-A01"]'); out.detail = wide(); await press('[data-act="close-detail"]');
      out.width = window.innerWidth; out.heights = all("#main .cards button").map(function (b) { return Math.round(b.getBoundingClientRect().height); });
      return out;
    },
    nodb: async function () {
      var out = { notices: text(q("#notices")) }; await press('[data-xbt-action="dates"]'); out.panel = text(q("#datesPanel")); out.save = q('[data-act="dates-save"]').disabled;
      await press('#arList [data-party="DEBT-A01"]'); out.addnote = all("[data-addnote]").length; return out;
    },
    ask: async function () {
      await press('[data-xbt="fab"]'); await sleep(300); type('[data-xbt="input"]', "How much is owed to us?"); await press('[data-xbt="send"]'); await sleep(500);
      return { asked: asked, tools: tools, off: q('[data-xbt="send"]').disabled };
    },
    norules: async function () { await press('[data-xbt="fab"]'); await sleep(300); type('[data-xbt="input"]', "How much is owed to us?"); return { off: q('[data-xbt="send"]').disabled, page: text(document.body).indexOf("Ask Claude is not available in this view.") >= 0 }; }
  };
  window.addEventListener("load", async function () {
    try {
      for (var i = 0; i < 400 && q("#app").hidden && !(scn.locked && i > 60); i++) await sleep(25);
      await sleep(40);
      var out = { appHidden: q("#app").hidden };
      if (scn.side) { await view(SIDE[scn.side]); out.facts = {}; for (var b of ["month", "due", "doc"]) out.facts[b] = await facts(scn.side, b); }
      if (scn.steps) out.did = await STEPS[scn.steps]();
      if (scn.locked) out.splash = q("#splash").innerText;
      out.errors = errs; out.drive = drive; out.used = used; out.writes = writes; out.asked = asked.length; out.tools = tools.length;
      window.__ap_result = out;
    } catch (e) { window.__ap_result = { error: String(e && e.stack || e), errors: errs }; }
    window.__ap_done = true;
  });
})();
