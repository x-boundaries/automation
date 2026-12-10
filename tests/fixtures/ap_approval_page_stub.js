/* Test stub for dashboards/ap_approvals/approval_page.html (tests/test_ap_approval_page.py). Fake data only.
 *
 * Loaded before the page inside each test iframe, after a line that sets window.__AP_SCENARIO. It stands in for
 * the claude.ai host: a fake window.claude.use("mcp") whose callTool answers Google Drive search_files and Google
 * Sheets get_values / update_values from the scenario below (update_values really changes the fake Sheet, so the
 * page's read-back sees it), and an in-memory localStorage per frame. Then it drives the page (clicks, typing) and
 * leaves what it saw in window.__ap_result, with window.__ap_done = true.
 */
(function () {
  "use strict";
  var SCN = window.__AP_SCENARIO;
  var MIME = "application/vnd.google-apps.spreadsheet";
  var HEAD = ["row_id", "supplier", "invoice_no", "invoice_date", "due_date", "total", "check_result", "pdf_link",
    "check_note_link", "approve", "undo", "status", "status_at", "ac2_doc_no", "note"];
  var ONE = "FAKEsheetONE0000000000000000000000000001";
  var TWO = "FAKEsheetTWO0000000000000000000000000002";
  var PICK = "FAKEsheetPICK000000000000000000000000003";

  function row(id, supplier, inv, total, status, extra) {
    var r = {
      row_id: id, supplier: supplier, invoice_no: inv, invoice_date: "2026-12-01", due_date: "2026-12-31", total: total,
      check_result: "MATCH", pdf_link: "https://drive.example.com/file/" + id, check_note_link: "https://drive.example.com/note/" + id,
      approve: false, undo: false, status: status, status_at: "2026-12-09T10:15:00+08:00", ac2_doc_no: "", note: ""
    };
    Object.keys(extra || {}).forEach(function (k) { r[k] = extra[k]; });
    return HEAD.map(function (h) { return r[h]; });
  }
  function demoRows() {
    return [HEAD.slice(),
      row("consign-fake-001", "Example Gear Co", "EX-1001", "1,234.50", "WAITING"),
      row("consign-fake-002", "Sample Outdoor Pte Ltd", "SO-2207", "86.00", "WAITING"),
      row("consign-fake-003", "Test Trail Supplies", "TT-0042", "412.30", "WAITING"),
      row("consign-fake-004", "Example Gear Co", "EX-1000", "250.00", "WAITING", { approve: true }),
      row("consign-fake-005", "Sample Outdoor Pte Ltd", "SO-2150", "640.00", "POSTED", { ac2_doc_no: "PI-FAKE-0101" }),
      row("consign-fake-006", "Test Trail Supplies", "TT-0039", "98.90", "POSTED", { ac2_doc_no: "PI-FAKE-0102", undo: true }),
      row("consign-fake-007", "Example Gear Co", "EX-0998", "77.00", "HELD", { note: "The poster held this: the supplier code is not in AutoCount. Add it, then clear and tick Approve again." }),
      row("consign-fake-008", "Sample Outdoor Pte Ltd", "SO-2101", "15.00", "DRY_RUN", { note: "Dry run only: nothing was posted." })
    ];
  }
  function file(id, title, mime) { return { id: id, title: title, mimeType: mime || MIME, modifiedTime: "2026-12-09T08:47:00.000Z" }; }

  // Each scenario: drive = list of search pages; sheets = {id: values}; steps = what the test does after load.
  var S = {
    one: { drive: [[file(ONE, "AP approvals"), file("FAKEsheetTEST000000000000000000000000009", "AP approvals TEST (fake rows)"),
      file("FAKEfolder00000000000000000000000000000", "AP approvals", "application/vnd.google-apps.folder")]], sheets: {} },
    zero: { drive: [[]], sheets: {} },
    several: { drive: [[file(ONE, "AP approvals"), file(TWO, "AP approvals")]], sheets: {} },
    paged: { drive: [[file(ONE, "AP approvals")], [file(TWO, "AP approvals")]], sheets: {} },
    escape: { drive: [[file(ONE, "AP approvals")]], sheets: {} },
    approve: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["approveFirst"] },
    undo: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["undoFirst"] },
    layout: { drive: [[file(ONE, "AP approvals")]], sheets: {} },
    pick: { drive: [[]], sheets: {}, steps: ["pickGood"] },
    pickbad: { drive: [[]], sheets: {}, steps: ["pickBad"] },
    pickstored: { drive: [[file(ONE, "AP approvals")]], sheets: {}, store: PICK, steps: ["pickAuto"] },
    driveerr: { drive: "needs_reauth", sheets: {} },
    nomcp: { nomcp: true },
    demo: { drive: [[file(ONE, "AP approvals")]], sheets: {} },
    empty: { drive: [[file(ONE, "AP approvals")]], sheets: {} }
  };
  S.one.sheets[ONE] = demoRows();
  S.demo.sheets[ONE] = demoRows();
  S.approve.sheets[ONE] = demoRows();
  S.undo.sheets[ONE] = demoRows();
  S.empty.sheets[ONE] = [HEAD.slice(), ["", "", "", "", "", "", "", "", "", false, false, "", "", "", ""]];
  S.layout.sheets[ONE] = [HEAD.slice(0, 14)];
  S.pick.sheets[PICK] = demoRows();
  S.pickstored.sheets[PICK] = demoRows();
  S.pickstored.sheets[ONE] = demoRows();
  S.escape.sheets[ONE] = [HEAD.slice(),
    row("consign-fake-101", "<img src=x onerror=\"window.__xss=1\">", "<b>EX-1</b>", "10.00", "WAITING",
      { pdf_link: "javascript:window.__xss=2", check_note_link: "https://drive.example.com/note/\"><script>window.__xss=3<\/script>" }),
    row("consign-fake-102", "Example Gear Co", "EX-2", "20.00", "HELD", { note: "<script>window.__xss=4<\/script>Held" })
  ];

  var scn = S[SCN] || {};
  var calls = [];
  var store = {};
  if (scn.store) store["xb-ap-approvals-pick"] = JSON.stringify({ sheetId: scn.store });
  store["xb-ap-approvals-sheet"] = JSON.stringify({ sheetId: "FAKEoldPastedLink000000000000000000000000", tab: "Old" });
  var fakeStorage = {
    getItem: function (k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem: function (k, v) { store[k] = String(v); },
    removeItem: function (k) { delete store[k]; }
  };
  Object.defineProperty(window, "localStorage", { value: fakeStorage, configurable: true });

  function colIndex(letters) { var n = 0; for (var i = 0; i < letters.length; i++) n = n * 26 + (letters.charCodeAt(i) - 64); return n - 1; }
  function later(v) { return new Promise(function (r) { setTimeout(function () { r(v); }, 5); }); }
  var fake = {
    callTool: function (server, tool, input) {
      calls.push({ server: server, tool: tool, input: JSON.parse(JSON.stringify(input)) });
      if (server === "Google Drive" && tool === "search_files") {
        if (typeof scn.drive === "string") return Promise.reject({ code: scn.drive });
        var page = input.pageToken ? Number(input.pageToken.replace("page-", "")) : 0;
        var files = scn.drive[page] || [];
        var out = { files: files };
        if (page + 1 < scn.drive.length) out.nextPageToken = "page-" + (page + 1);
        return later({ payload: out });
      }
      if (server === "Google Sheets" && tool === "get_values") {
        var vals = scn.sheets[input.spreadsheetId];
        if (!vals || input.range !== "'Approvals'") return Promise.reject({ code: "tool_error" });
        return later({ payload: { values: JSON.parse(JSON.stringify(vals)) } });
      }
      if (server === "Google Sheets" && tool === "update_values") {
        var m = /^'Approvals'!([A-Z]+)(\d+)$/.exec(input.range);
        var target = scn.sheets[input.spreadsheetId];
        if (!m || !target) return Promise.reject({ code: "tool_error" });
        target[Number(m[2]) - 1][colIndex(m[1])] = input.values[0][0];
        return later({ payload: { updatedCells: 1 } });
      }
      return Promise.reject({ code: "not_in_manifest" });
    }
  };
  if (!scn.nomcp) window.claude = { use: function (name) { return name === "mcp" ? Promise.resolve(fake) : Promise.reject(new Error("no")); } };

  // ---- driving the page
  function phase() { return document.documentElement.getAttribute("data-ap-state"); }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  async function settle() {
    for (var i = 0; i < 400; i++) {
      var p = phase();
      if (p === "ready" || p === "stopped") { await sleep(30); if (phase() === p) return p; }
      await sleep(10);
    }
    throw new Error("page never settled (phase " + phase() + ")");
  }
  function q(sel) { var n = document.querySelector(sel); if (!n) throw new Error("missing " + sel); return n; }
  function typeInto(sel, text) { var n = q(sel); n.value = text; n.dispatchEvent(new Event("input", { bubbles: true })); }
  var STEPS = {
    approveFirst: async function () { q("[data-approve]").click(); await sleep(20); q("#dlgOk").click(); await sleep(20); await settle(); },
    undoFirst: async function () { q("[data-undo]").click(); await sleep(20); q("#dlgOk").click(); await sleep(20); await settle(); },
    pickGood: async function () {
      q("#pageMsg button.link").click(); await sleep(20);
      typeInto("#pickInput", "https://docs.google.com/spreadsheets/d/" + PICK + "/edit#gid=0");
      q("#pickForm button[type=submit]").click(); await sleep(20); await settle();
    },
    pickBad: async function () {
      q("#pickBtn").click(); await sleep(20);
      typeInto("#pickInput", "https://example.com/not-a-sheet");
      q("#pickForm button[type=submit]").click(); await sleep(50);
    },
    pickAuto: async function () {
      window.__ap_before = snapshot();
      q("#pickBtn").click(); await sleep(20);
      q("#pickAuto").click(); await sleep(20); await settle();
    }
  };
  function text(sel) { var n = document.querySelector(sel); return n ? (n.innerText || n.textContent).replace(/\s+/g, " ").trim() : null; }
  function vis(sel) { var n = document.querySelector(sel); return !!n && !n.closest("[hidden]") && n.getClientRects().length > 0; }
  function snapshot() {
    var band = document.querySelector(".band");
    return {
      phase: phase(),
      msg: vis("#pageMsg") ? text("#pageMsg") : "",
      msgKind: (document.querySelector("#pageMsg .msg") || { className: "" }).className,
      work: vis("#work"),
      wait: text("#waitBody"), posted: text("#postedBody"), other: text("#otherBody"),
      counts: ["cWaiting", "cTicked", "cPosted", "cAttention"].map(function (id) { return text("#" + id); }),
      approveAll: vis("#approveAllBtn") ? text("#approveAllBtn") : null,
      sheetLine: text("#sheetLine"),
      sheetLink: vis("#sheetLink") ? document.querySelector("#sheetLink").getAttribute("href") : null,
      pickOpen: vis("#pickOverlay"),
      pickErr: vis("#pickErr") ? text("#pickErr") : "",
      inputs: Array.prototype.map.call(document.querySelectorAll("input"), function (n) { return n.id; }),
      imgs: document.querySelectorAll("img").length,
      bolds: document.querySelectorAll(".shell b").length,
      scripts: document.querySelectorAll(".shell script").length,
      hrefs: Array.prototype.map.call(document.querySelectorAll(".shell a[href]"), function (a) { return a.getAttribute("href"); }),
      xss: window.__xss || null,
      store: JSON.parse(JSON.stringify(store)),
      calls: calls.slice(),
      layout: {
        innerWidth: window.innerWidth,
        scrollWidth: document.documentElement.scrollWidth,
        bandBg: band ? getComputedStyle(band).backgroundColor : null,
        bandRadius: band ? getComputedStyle(band).borderTopLeftRadius : null,
        actionHeights: Array.prototype.map.call(document.querySelectorAll("[data-approve],[data-undo]"), function (b) { return b.getBoundingClientRect().height; }),
        actionWidths: Array.prototype.map.call(document.querySelectorAll("[data-approve]"), function (b) { return Math.round(b.getBoundingClientRect().width); }),
        reloadRight: Math.round(q("#refreshBtn").getBoundingClientRect().right),
        shellRight: Math.round(q(".controls").getBoundingClientRect().right),
        firstSection: (document.querySelector("#work section h2") || { textContent: "" }).textContent
      }
    };
  }
  window.addEventListener("load", function () {
    (async function () {
      try {
        await settle();
        for (var i = 0; i < (scn.steps || []).length; i++) await STEPS[scn.steps[i]]();
        window.__ap_result = snapshot();
        if (window.__ap_before) window.__ap_result.before = window.__ap_before;
      } catch (e) {
        window.__ap_result = { error: String(e && e.message || e) };
      }
      window.__ap_done = true;
    })();
  });
})();
