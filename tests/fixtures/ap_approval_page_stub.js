/* Test stub for dashboards/ap_approvals/approval_page.html (tests/test_ap_approval_page.py). Fake data only.
 *
 * Loaded before the page inside each test iframe, after a line that sets window.__AP_SCENARIO. It stands in for
 * the claude.ai host: a fake window.claude.use("mcp") whose callTool answers Google Drive search_files and Google
 * Sheets get_values / update_values from the scenario below, on the Approvals, Suppliers and Lists tabs
 * (update_values really changes the fake Sheet, null cells are skipped as the real tool does, so the page's
 * read-back sees it), and an in-memory localStorage per frame. Then it drives the page (clicks, typing) and
 * leaves what it saw in window.__ap_result, with window.__ap_done = true.
 */
(function () {
  "use strict";
  var SCN = window.__AP_SCENARIO;
  var MIME = "application/vnd.google-apps.spreadsheet";
  var HEAD = ["row_id", "supplier", "invoice_no", "invoice_date", "due_date", "total", "check_result", "pdf_link",
    "check_note_link", "approve", "undo", "status", "status_at", "ac2_doc_no", "note",
    "creditor_code", "account_code", "tax_code", "check_flags"];
  var SUP_HEAD = ["source", "match_value", "supplier_label", "handling", "creditor_code", "account_code", "tax_code",
    "nontax_code", "note"];
  var LIST_HEAD = ["creditor_code", "creditor_name", "creditor_active", "account_code", "account_name", "account_type",
    "account_active", "tax_code", "tax_rate", "tax_description", "as_at"];
  var ONE = "FAKEsheetONE0000000000000000000000000001";
  var TWO = "FAKEsheetTWO0000000000000000000000000002";
  var PICK = "FAKEsheetPICK000000000000000000000000003";

  function row(id, supplier, inv, total, status, extra) {
    var r = {
      row_id: id, supplier: supplier, invoice_no: inv, invoice_date: "2026-12-01", due_date: "2026-12-31", total: total,
      check_result: "MATCH", pdf_link: "https://drive.example.com/file/" + id, check_note_link: "https://drive.example.com/note/" + id,
      approve: false, undo: false, status: status, status_at: "2026-12-09T10:15:00+08:00", ac2_doc_no: "", note: "",
      creditor_code: "", account_code: "", tax_code: "", check_flags: ""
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
  // v2 (#197): bills of known payables, the supplier table and the AutoCount lists. Fake codes only.
  function bill(id, supplier, inv, total, status, extra) {
    var e = { check_result: "READ", check_note_link: "" };
    Object.keys(extra || {}).forEach(function (k) { e[k] = extra[k]; });
    return row(id, supplier, inv, total, status, e);
  }
  var NO_MAPPING = "No matching supplier (no_mapping): no supplier-table row for source energygrid (registration number on the"
    + " bill EX-REG-0001, sent by billing@example.com). Add one on the approval page (Add to supplier table) or in the Suppliers tab.";
  var NO_CREDITOR = "No matching supplier (creditor_missing): the supplier table sends this bill to creditor 400-E002, which is"
    + " not an active AutoCount creditor. Ask accounts to create it in AutoCount; it appears in the list within about an hour.";
  function billRows() {
    return [HEAD.slice(),
      bill("energygrid-fake00000001", "Example Power Pte Ltd", "EB-0001", "109.00", "NO_SUPPLIER", { note: NO_MAPPING, check_flags: "scanned" }),
      bill("simba-fake000000000002", "Example Freight Pte Ltd", "SF-0002", "54.50", "NO_SUPPLIER", { note: NO_CREDITOR }),
      bill("courier-fake0000000003", "Example Courier", "EC-0003", "21.80", "WAITING",
        { creditor_code: "400-E003", account_code: "6100-000", tax_code: "TX-9", check_flags: "sums_off,gst_off" }),
      row("consign-fake-004", "Example Gear Co", "EX-1004", "250.00", "WAITING"),
      bill("town_council-fake00005", "Example Town Council", "TC-0005", "80.00", "WAITING",
        { creditor_code: "400-E002", account_code: "6100-000", tax_code: "TX-9" })
    ];
  }
  // A bill whose last tick the sync refused, still ticked and with its tick just cleared in the Sheet (#197 row 9), and
  // one whose stored file could not be read once (its tick stands).
  var USED = "Not sent for posting: tax_code ZZ is not an AutoCount purchase tax code. This tick is not used again: clear"
    + " Approve in the Sheet and wait for this note to change (within about 15 minutes). Then approve again.";
  var FILE_ONCE = "Not sent for posting: the stored invoice data is missing or damaged. The automation owner was alerted.";
  function usedRows() {
    var codes = { creditor_code: "400-E003", account_code: "6100-000", tax_code: "TX-9" };
    var with_ = function (extra) { return Object.assign({}, codes, extra); };
    return [HEAD.slice(),
      bill("courier-fake0000000003", "Example Courier", "EC-0003", "21.80", "WAITING", with_({ note: USED })),
      bill("courier-fake0000000006", "Example Courier", "EC-0006", "32.70", "WAITING", with_({ note: USED, approve: true })),
      bill("courier-fake0000000007", "Example Courier", "EC-0007", "43.60", "WAITING", with_({ note: FILE_ONCE })),
      bill("courier-fake0000000008", "Example Courier", "EC-0008", "54.50", "WAITING", with_({}))];
  }
  // One Example Power row that matches by sender (#197 row 7).
  function crossSupRows() {
    return supRows().concat([["energygrid", "billing@example.com", "Example Power", "post", "400-E001", "6100-000", "TX-9", "", ""]]);
  }
  function supRows() {
    return [SUP_HEAD.slice(),
      ["courier", "", "Example Courier", "post", "400-E003", "6100-000", "TX-9", "NR-0", ""],
      ["simba", "", "Example Freight", "post", "400-E002", "6100-000", "TX-9", "", "kept by accounts"],
      ["consignment", "", "Example Consignor", "consignment", "400-C001", "", "", "", ""]];
  }
  // Rows damaged by hand in the Sheet that Add Row and Sync refuse (apReadSuppliers): the page must flag them too.
  function badSupRows() {
    return supRows().concat([
      ["town_council", "", "Bad No GST Code", "post", "400-E001", "6100-000", "TX-9", "NR-0-MUCH-TOO-LONG-FOR-AUTOCOUNT", ""],
      ["ap_inbox", "EX-REG-\u00e90001", "Bad Match Value", "post", "400-E001", "6100-000", "TX-9", "", ""],
      ["consignment", "", "Bad Consignor Account", "consignment", "400-C002", "6100-000-MUCH-TOO-LONG-FOR-AUTOCOUNT", "", "", ""]]);
  }
  function listRows() {
    return [LIST_HEAD.slice(),
      ["400-C001", "Example Consignor", "TRUE", "6100-000", "Utilities", "EX", "TRUE", "NR-0", "0", "No GST", "2026-12-09T09:45:00+08:00"],
      ["400-E001", "Example Power Pte Ltd", "TRUE", "6200-000", "Freight", "EX", "TRUE", "TX-9", "9", "Purchases with GST", ""],
      ["400-E002", "Example Freight Pte Ltd", "FALSE", "6300-000", "Old account", "EX", "FALSE", "", "", "", ""],
      ["400-E003", "Example Courier", "TRUE", "", "", "", "", "", "", "", ""]];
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
    empty: { drive: [[file(ONE, "AP approvals")]], sheets: {} },
    bills: { drive: [[file(ONE, "AP approvals")]], sheets: {} },
    addsup: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["addSupFirst"] },
    addclash: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["addClash"] },
    setcode: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["setAccount", "approveCourier"] },
    raced: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["raceAccount", "approveCourier"] },
    supraced: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["editSupRaced"] },
    notabs: { drive: [[file(ONE, "AP approvals")]], sheets: {}, noTabs: true, steps: ["approveFirst"] },
    supbad: { drive: [[file(ONE, "AP approvals")]], sheets: {}, badSup: true },
    crosssame: { drive: [[file(ONE, "AP approvals")]], sheets: {}, crossSup: true, steps: ["crossSame"] },
    crossother: { drive: [[file(ONE, "AP approvals")]], sheets: {}, crossSup: true, steps: ["crossOther"] },
    crossyes: { drive: [[file(ONE, "AP approvals")]], sheets: {}, crossSup: true, steps: ["crossOther", "confirm"] },
    crossraced: { drive: [[file(ONE, "AP approvals")]], sheets: {}, crossSup: true, steps: ["crossOther", "raceCross", "confirm"] },
    usedtick: { drive: [[file(ONE, "AP approvals")]], sheets: {} },
    usedraced: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["raceUsed"] }
  };
  ["bills", "supbad", "addsup", "addclash", "setcode", "raced", "supraced"].forEach(function (k) { S[k].sheets[ONE] = billRows(); });
  ["crosssame", "crossother", "crossyes", "crossraced"].forEach(function (k) { S[k].sheets[ONE] = billRows(); });
  S.usedtick.sheets[ONE] = usedRows();
  S.usedraced.sheets[ONE] = usedRows();
  S.notabs.sheets[ONE] = demoRows();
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
  // Every Sheet gets a Suppliers and a Lists tab unless the scenario says they are missing.
  var tabs = {};
  Object.keys(scn.sheets || {}).forEach(function (id) {
    tabs[id] = { Approvals: scn.sheets[id] };
    if (!scn.noTabs) { tabs[id].Suppliers = scn.badSup ? badSupRows() : scn.crossSup ? crossSupRows() : supRows(); tabs[id].Lists = listRows(); }
  });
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
        var t = /^'(Approvals|Suppliers|Lists)'$/.exec(input.range);
        var vals = t && tabs[input.spreadsheetId] && tabs[input.spreadsheetId][t[1]];
        if (!vals) return Promise.reject({ code: "tool_error" });
        return later({ payload: { values: JSON.parse(JSON.stringify(vals)) } });
      }
      if (server === "Google Sheets" && tool === "update_values") {
        // One row: 'Tab'!J2 or 'Tab'!A5:H5. Null cells are skipped, as the real tool does.
        var m = /^'(Approvals|Suppliers)'!([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?$/.exec(input.range);
        var target = m && tabs[input.spreadsheetId] && tabs[input.spreadsheetId][m[1]];
        if (!target || (m[5] && m[5] !== m[3]) || input.values.length !== 1) return Promise.reject({ code: "tool_error" });
        var r = Number(m[3]) - 1, c0 = colIndex(m[2]), c1 = m[4] ? colIndex(m[4]) : c0;
        if (input.values[0].length !== c1 - c0 + 1) return Promise.reject({ code: "tool_error" });
        while (target.length <= r) target.push([]);
        input.values[0].forEach(function (v, i) { if (v !== null) target[r][c0 + i] = v; });
        return later({ payload: { updatedCells: input.values[0].filter(function (v) { return v !== null; }).length } });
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
  function choose(sel, value) { var n = q(sel); n.value = value; n.dispatchEvent(new Event("change", { bubbles: true })); }
  // Someone else changes the Sheet after the page has read it.
  function poke(tab, rowNo, header, colName, value) { tabs[ONE][tab][rowNo - 1][header.indexOf(colName)] = value; }
  async function addPower(creditor) {
    q("#supAddBtn").click(); await sleep(20);
    choose("#supSource", "energygrid"); typeInto("#supMatch", "EX-REG-0001"); typeInto("#supLabel", "Example Power Two");
    choose("#supCreditor", creditor); choose("#supAccount", "6100-000"); choose("#supTax", "TX-9");
    q("#supSave").click(); await sleep(20); await settle();
  }
  var STEPS = {
    crossSame: async function () { await addPower("400-E001"); },
    crossOther: async function () { await addPower("400-E003"); },
    confirm: async function () { q("#dlgOk").click(); await sleep(20); await settle(); },
    raceCross: async function () { poke("Suppliers", 5, SUP_HEAD, "match_value", "accounts@example.com"); },
    raceUsed: async function () {
      // The page offers Approve on the good bill; the sync refuses a tick on it before the person confirms.
      q("[data-approve=courier-fake0000000008]").click(); await sleep(20);
      poke("Approvals", 5, HEAD, "note", USED);
      q("#dlgOk").click(); await sleep(20); await settle();
    },
    approveFirst: async function () { q("[data-approve]").click(); await sleep(20); q("#dlgOk").click(); await sleep(20); await settle(); },
    undoFirst: async function () { q("[data-undo]").click(); await sleep(20); q("#dlgOk").click(); await sleep(20); await settle(); },
    addSupFirst: async function () {
      q("[data-addsup]").click(); await sleep(20);
      window.__ap_form = { source: q("#supSource").value, match: q("#supMatch").value, label: q("#supLabel").value };
      choose("#supCreditor", "400-E001"); choose("#supAccount", "6100-000"); choose("#supTax", "TX-9");
      q("#supSave").click(); await sleep(20); await settle();
    },
    addClash: async function () {
      q("#supAddBtn").click(); await sleep(20);
      choose("#supSource", "courier"); typeInto("#supLabel", "Second Courier");
      choose("#supCreditor", "400-E001"); choose("#supAccount", "6200-000"); choose("#supTax", "TX-9");
      q("#supSave").click(); await sleep(20); await settle();
    },
    setAccount: async function () { choose("[data-code=account_code][data-row=courier-fake0000000003]", "6200-000"); await sleep(20); await settle(); },
    raceAccount: async function () { poke("Approvals", 4, HEAD, "account_code", "6200-000"); },
    approveCourier: async function () {
      q("[data-approve=courier-fake0000000003]").click(); await sleep(20); q("#dlgOk").click(); await sleep(20); await settle();
    },
    editSupRaced: async function () {
      q("[data-editsup='2']").click(); await sleep(20);
      poke("Suppliers", 2, SUP_HEAD, "supplier_label", "Changed By Someone");
      choose("#supAccount", "6200-000");
      q("#supSave").click(); await sleep(20); await settle();
    },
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
      noSup: vis("#noSupSection") ? text("#noSupBody") : null, sup: text("#supBody"),
      dialog: vis("#overlay") ? text("#overlay") : null,
      tablesMsg: vis("#tablesMsg") ? text("#tablesMsg") : "",
      counts: ["cWaiting", "cNoSup", "cTicked", "cPosted", "cAttention"].map(function (id) { return text("#" + id); }),
      approveIds: Array.prototype.map.call(document.querySelectorAll("[data-approve]"), function (b) {
        return [b.getAttribute("data-approve"), b.disabled]; }),
      addSupIds: Array.prototype.map.call(document.querySelectorAll("[data-addsup]"), function (b) { return b.getAttribute("data-addsup"); }),
      editSupRows: Array.prototype.map.call(document.querySelectorAll("[data-editsup]"), function (b) { return b.getAttribute("data-editsup"); }),
      selects: Array.prototype.map.call(document.querySelectorAll("[data-code]"), function (s) {
        return { row: s.getAttribute("data-row"), code: s.getAttribute("data-code"), value: s.value,
          options: Array.prototype.map.call(s.options, function (o) { return o.value; }) }; }),
      flagChips: Array.prototype.map.call(document.querySelectorAll(".flags .chip.crit"), function (c) { return c.textContent; }),
      form: window.__ap_form || null,
      tabs: JSON.parse(JSON.stringify(tabs[ONE] || {})),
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
        firstSection: (Array.prototype.find.call(document.querySelectorAll("#work section"), function (n) { return !n.hidden; })
          || { querySelector: function () { return { textContent: "" }; } }).querySelector("h2").textContent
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
