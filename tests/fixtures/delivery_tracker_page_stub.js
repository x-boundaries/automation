/* Test stub for dashboards/delivery_tracker/delivery_tracker.html (tests/test_delivery_tracker_page.py). Fake data only.
 *
 * Loaded before the page inside each test iframe, after a line that sets window.__XD (the scenario, made by the Python
 * test: the order files, the Sheet's first rows and the steps to play). It stands in for claude.ai: connectors
 * (Google Drive search_files and download_file_content, Google Sheets get_values and append_values), user and
 * downloads. Frames with the same `group` share one Sheet through the parent window, so two real copies of the page
 * can save at the same moment. What the page showed is left in window.__xd_result, with window.__xd_done = true.
 */
(function () {
  "use strict";
  var S = window.__XD, NOW = Date.parse(S.now);
  Date.now = function () { return NOW; };
  var FOLDER = "FAKEfolder00000000000000000000001", FILE = "FAKEorders00000000000000000000001";
  var shared = { tabs: JSON.parse(JSON.stringify(S.tabs || {})), marks: {} };
  if (S.group) {
    var pool = window.parent.__xd_groups = window.parent.__xd_groups || {};
    shared = pool[S.group] = pool[S.group] || shared;
  }
  var worlds = [], tabs = shared.tabs, calls = [], saved = null, steps = {}, shots = {}, store = {}, file = S.files[0], held = !!S.meet;
  if (S.store) store["xb-deliveries-pick"] = S.store;
  Object.defineProperty(window, "localStorage", { configurable: true, value: {
    getItem: function (k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem: function (k, v) { store[k] = String(v); }, removeItem: function (k) { delete store[k]; } } });

  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function answer(v) { return sleep(3).then(function () { return { payload: JSON.parse(JSON.stringify(v)) }; }); }
  // Waits until two pages of the group are at the same point.
  async function meet(name) {
    shared.marks[name] = (shared.marks[name] || 0) + 1;
    for (var i = 0; i < 2000 && shared.marks[name] < 2; i++) await sleep(10);
    if (shared.marks[name] < 2) throw new Error("the other page never came to " + name);
  }
  var mcp = { callTool: async function (server, tool, input) {
    calls.push({ server: server, tool: tool, input: JSON.parse(JSON.stringify(input)) });
    if (server === "Google Drive" && tool === "search_files") {
      if (S.driveError) throw { code: S.driveError };
      if (/mimeType = 'application\/vnd\.google-apps\.folder'/.test(input.query)) return answer({ files: S.noFolder ? [] : [{ id: FOLDER, title: "AC2 Stock Balance (daily)" }] });
      if (input.query.indexOf("parentId = '" + FOLDER + "'") === 0) return answer({ files: [{ id: FILE, title: "purchase_orders_open.json.gz" }] });
      return answer({ files: (S.sheets || []).map(function (id) { return { id: id, title: "Expected deliveries", modifiedTime: "2026-12-20T03:00:00Z" }; }) });
    }
    if (server === "Google Drive" && tool === "download_file_content" && input.fileId === FILE) return answer({ content: file, mimeType: "application/gzip" });
    var m = /^'(Deliveries|Delivery items)'(!A1)?$/.exec(input.range || "");
    if (server !== "Google Sheets" || !m) throw { code: "not_in_manifest" };
    if (tool === "get_values" && !m[2]) {
      var got = JSON.parse(JSON.stringify(tabs[m[1]]));
      // between: a colleague's whole save lands after this page read its first tab.
      if (S.between) { Object.keys(S.between).forEach(function (t) { S.between[t].forEach(function (r) { tabs[t].push(r); }); }); S.between = null; }
      return answer({ range: input.range, values: got });
    }
    if (tool === "append_values" && m[2]) {
      if (S.refuse) throw { code: "tool_error" };
      if (S.loseFirst) { S.loseFirst = false; file = S.files[1]; throw { code: "server_unavailable" }; }   // never lands, and goods arrive meanwhile
      if (held) { held = false; await meet("append"); }
      // Where Google documents an append to a range like Tab!A1: right after the table that holds A1, over whatever is
      // there (https://developers.google.com/workspace/sheets/api/guides/values, "Append values").
      var tab = tabs[m[1]], at = 0;
      while (at < tab.length && tab[at].some(function (c) { return c !== "" && c !== null; })) at++;
      input.values.forEach(function (r, i) { tab[at + i] = r.slice(); });
      if (S.dropAnswer && m[1] === "Deliveries") throw { code: "server_unavailable", retryable: true };
      return answer({ updates: { updatedRows: input.values.length } });
    }
    throw { code: "not_in_manifest" };
  } };
  // fault: {from, what}: from the nth read on, the page's own rules or drawing fail, as a programming fault would. order:
  // the count of order 101 only; all: every count; draw: the view cannot be drawn; rows: a save's rows cannot be made.
  if (S.fault) {
    var api, reads = 0;
    Object.defineProperty(window, "XBDeliveries", { configurable: true, get: function () { return api; }, set: function (real) {
      var on = function (what) { return S.fault.what === what && reads >= S.fault.from; };
      api = Object.assign({}, real, {
        readOrderFile: function (payload) { reads++; var book = real.readOrderFile(payload); if (on("order")) book.orders.get("101").lines = null; if (on("all")) book.orders = null; return book; },
        draftRows: function (view, draft, meta) { if (on("rows")) throw new TypeError("fake fault"); return real.draftRows(view, draft, meta); },
        position: function (book, sheet, day) { var view = real.position(book, sheet, day); if (on("draw")) view.totals = null; return view; }
      });
    } });
  }
  var broken = [];
  window.addEventListener("error", function (e) { broken.push(String(e.message)); });
  window.addEventListener("unhandledrejection", function (e) { broken.push(String(e.reason && e.reason.message || JSON.stringify(e.reason))); });
  var names = { "u-ann": "Ann Example", "u-ben": "Ben Example" };
  var user = { id: async function () { return S.me || "u-ann"; }, profiles: async function (ids) {
    return Object.fromEntries(ids.map(function (i) { return [i, { name: names[i] || "" }]; })); } };
  var downloads = { save: async function (r) { saved = { filename: r.filename, data: btoa(String.fromCharCode.apply(null, r.data)) }; return { status: "saved" }; } };
  window.claude = { use: async function (name) {
    return name === "mcp" ? (S.noMcp ? null : mcp) : name === "user" ? (S.noUser ? null : user) : name === "downloads" ? (S.noDownloads ? null : downloads) : null; } };

  // ---- driving the page
  function phase() { return document.documentElement.getAttribute("data-xd-state"); }
  async function settle() {
    for (var i = 0; i < 3000; i++) {
      if (phase() === "ready" || phase() === "stopped") { await sleep(40); if (phase() === "ready" || phase() === "stopped") return; }
      await sleep(10);
    }
    throw new Error("page never settled (" + phase() + ")");
  }
  function q(sel) { var n = document.querySelector(sel); if (!n) throw new Error("missing " + sel); return n; }
  function set(sel, value, type) { var n = q(sel); n.value = value; n.dispatchEvent(new Event(type || "input", { bubbles: true })); }
  steps = {
    click: async function (sel) { var n = q(sel); if (n.disabled || n.hidden) throw new Error("cannot click " + sel); n.click(); await sleep(20); await settle(); },
    set: async function (sel, value) { set(sel, value); await sleep(5); },
    choose: async function (sel, value) { set(sel, value, "change"); await sleep(5); },
    open: async function () { document.querySelectorAll("details").forEach(function (d) { d.open = true; }); await sleep(30); },
    file: async function (n) { file = S.files[n]; },
    // Someone edits the Sheet by hand: takes `cut` rows out at a row number and puts empty rows in.
    byhand: async function (tab, row, cut, put) { tabs[tab].splice.apply(tabs[tab], [row - 1, cut].concat(Array.from({ length: put || 0 }, function () { return []; }))); },
    // A colleague's save lands: {tab: its rows}.
    colleague: async function (rows) { Object.keys(rows).forEach(function (t) { tabs[t] = tabs[t].concat(rows[t]); }); },
    // Opens made-up Sheets and order files one after the other, looks at each view and opens every form.
    worlds: async function (list) {
      for (var i = 0; i < list.length; i++) {
        file = list[i].file;
        Object.keys(list[i].tabs).forEach(function (t) { tabs[t] = list[i].tabs[t]; });
        q("#reloadBtn").click();
        await settle();
        var world = { phase: phase(), msg: seen("#pageMsg"), notices: seen("#notices"), forms: 0, views: [] };
        for (var t of ["vendor", "order", "history"]) {
          if (world.phase !== "ready") break;
          q("[data-tab=" + t + "]").click();
          world.views.push(text(q("#view")).length);
          if (t !== "order") continue;
          for (var n of Array.prototype.slice.call(document.querySelectorAll("[data-change], [data-add], [data-drop], [data-remove], [data-check]"))) {
            if (n.hidden || n.disabled) continue;
            n.click();
            q(n.hasAttribute("data-remove") || n.hasAttribute("data-check") ? "#askCancel" : "#formCancel").click();
            world.forms++;
          }
        }
        worlds.push(world);
      }
    },
    meet: meet,
    shot: async function (name) { shots[name] = snapshot(); }
  };
  function text(n) { return (n.innerText || "").replace(/\s+/g, " ").trim(); }
  function seen(sel) { var n = document.querySelector(sel); return n && n.getClientRects().length ? text(n) : ""; }
  function all(sel, of) { return Array.prototype.filter.call(document.querySelectorAll(sel), function (n) { return n.getClientRects().length; }).map(of || text); }
  function snapshot() {
    return {
      phase: phase(), msg: seen("#pageMsg"), notices: seen("#notices"), dataAt: seen("#dataAt"), work: !!seen("#work"),
      tiles: ["tOpen", "tDated", "tUndated", "tLate", "tNot"].map(function (id) { return seen("#" + id); }),
      view: seen("#view"), heads: all("#view h2"), rows: all("#view tbody tr"), deliveries: all(".delivery .when"), clash: all(".delivery .msg"),
      writes: all("[data-write]").length, exportShown: !!seen("#exportBtn"), pager: seen(".pager"),
      ask: seen("#askOverlay"), form: seen("#formOverlay") ? { title: seen("#formTitle"), err: seen("#formErr"), count: seen("#pickCount"), date: q("#fDate").value,
        picks: all("[data-pick]", function (n) { return [n.getAttribute("data-pick"), n.checked]; }) } : null,
      hrefs: all("a[href]", function (a) { return a.getAttribute("href"); }), xss: window.__xss || null,
      markup: document.querySelectorAll(".shell img, .shell b, .shell script").length,
      bandless: Array.from(document.querySelectorAll('#view .card > *:has(h2)')).filter((e) => e.nextElementSibling && e.nextElementSibling.querySelector('table') && e.nextElementSibling.tagName !== 'DETAILS' && getComputedStyle(e, '::before').borderLeftWidth !== '4px').map((e) => e.textContent),
      bands: document.querySelectorAll('#view .tbar + .scroll > table').length,
      innerWidth: window.innerWidth, scrollWidth: document.documentElement.scrollWidth,
      small: all("button:not(.link), select, input:not([type=checkbox]), summary", function (n) { return n.getBoundingClientRect().height < 43.5 ? (n.id || n.textContent) : null; }).filter(Boolean)
    };
  }
  window.addEventListener("load", async function () {
    try {
      await settle();
      for (var i = 0; i < (S.steps || []).length; i++) {
        try { await steps[S.steps[i][0]].apply(null, S.steps[i].slice(1)); } catch (e) { throw new Error(JSON.stringify(S.steps[i]) + ": " + (e && e.message || JSON.stringify(e))); }
      }
      window.__xd_result = Object.assign(snapshot(), { shots: shots, worlds: worlds, broken: broken, calls: calls, saved: saved, tabs: JSON.parse(JSON.stringify(tabs)), store: store });
    } catch (e) { window.__xd_result = { error: String(e && e.message || e) }; }
    window.__xd_done = true;
  });
})();
