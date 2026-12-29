/* Test stub for dashboards/ap_approvals/approval_page.html (tests/test_ap_approval_page.py). Fake data only.
 *
 * Loaded before the page inside each test iframe, after a line that sets window.__AP_SCENARIO. It stands in for
 * the claude.ai host: a fake window.claude.use("mcp") whose callTool answers Google Drive search_files and Google
 * Sheets get_values / update_values from the scenario below, on the Approvals, Suppliers and Lists tabs
 * (update_values really changes the fake Sheet, null cells are skipped as the real tool does, so the page's
 * read-back sees it), and an in-memory localStorage per frame. Then it drives the page (clicks, typing) and
 * leaves what it saw on every tab in window.__ap_result, with window.__ap_done = true.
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
  // Bills whose supplier is in the table by now, between the two syncs that open them (#197 row 152).
  function foundRows() {
    var at = " at 2026-12-24T10:00:00+08:00: check the codes. Approve works once the status is WAITING, at the next sync (within about 15 minutes).";
    var open_ = function (n, extra) {
      return bill("courier-fake00000000" + n, "Example Courier", "EC-00" + n, "21.80", "WAITING",
        Object.assign({ creditor_code: "400-E003", account_code: "6100-000", tax_code: "TX-9" }, extra));
    };
    return [HEAD.slice(),
      bill("courier-fake0000000011", "Example Courier", "EC-0011", "21.80", "NO_SUPPLIER", { note: "Supplier found (Example Courier)" + at }),
      bill("courier-fake0000000012", "Example Courier", "EC-0012", "21.80", "NO_SUPPLIER", { approve: true, note: "Supplier found (Example Courier)" + at }),
      bill("courier-fake0000000013", "Example Courier", "EC-0013", "21.80", "NO_SUPPLIER",
        { approve: true, note: "Supplier found (Example Courier), but a box is ticked: clear Approve and Undo. The row opens two syncs later, within about 30 minutes." }),
      bill("courier-fake0000000014", "Example Courier", "EC-0014", "21.80", "NO_SUPPLIER", { note: NO_MAPPING }),
      bill("town_council-fake00015", "Example Town Council", "TC-0015", "80.00", "NO_SUPPLIER", { note: NO_MAPPING }),
      // Open for Approve, while the supplier table has another code: as opened, corrected since, after a refused tick, and ticked.
      open_("21", { note: "Supplier found (Example Courier)" + at.replace("codes. ", "codes. The supplier table says account_code 6200-000 and tax_code TX 9. ") }),
      open_("22", { account_code: "6200-000", note: "Supplier found (Example Courier)" + at.replace("codes. ", "codes. The supplier table says account_code 6200-000. ") }),
      open_("23", { note: "Ready to approve again (last tick not sent: made-up reason): tick Approve once the cause is fixed. The supplier table says account_code 6200-000." }),
      open_("24", { approve: true, note: "Supplier found (Example Courier)" + at.replace("codes. ", "codes. The supplier table says account_code 6200-000. ") }),
      open_("25", { note: "Supplier found (Example Courier)" + at })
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
  // Four invoices ready to approve, two of them of one supplier, with one of that supplier between the others.
  function filterRows() {
    return [HEAD.slice(),
      row("consign-fake-201", "Example Gear Co", "EX-2001", "10.00", "WAITING"),
      row("consign-fake-202", "Sample Outdoor Pte Ltd", "SO-2002", "20.00", "WAITING"),
      row("consign-fake-203", "Example Gear Co", "EX-2003", "30.00", "WAITING"),
      row("consign-fake-204", "Test Trail Supplies", "TT-2004", "40.00", "WAITING")];
  }
  // An invoice number that AutoCount cannot hold, as Add Row marks it (#197 row 162).
  function longNumberRow() {
    return row("consign-fake-205", "Example Gear Co", "EX-2005-00000000000000000000000", "50.00", "WAITING",
      { check_flags: "number_too_long", note: "Do not approve: made-up reason." });
  }
  // For the filters, on 24 Dec 2026 just before midnight: every due band with its edges, two kinds of bill, one thing to
  // check of each sort, and rows of every other view. Approve all may take the first six.
  function mixRows() {
    var codes = { creditor_code: "400-E003", account_code: "6100-000", tax_code: "TX-9" };
    var with_ = function (extra) { return Object.assign({}, codes, extra); };
    return [HEAD.slice(),
      row("consign-fake-301", "Example Gear Co", "EX-3001", "10.00", "WAITING", { due_date: "2026-12-20" }),
      bill("courier-fake0000000302", "Example Courier", "EC-3002", "20.00", "WAITING", with_({ due_date: "2026-12-23", check_flags: "sums_off" })),
      row("consign-fake-303", "Example Gear Co", "EX-3003", "30.00", "WAITING", { due_date: "2026-12-24" }),
      bill("courier-fake0000000304", "Example Courier", "EC-3004", "40.00", "WAITING", with_({ due_date: "2026-12-31" })),
      row("consign-fake-305", "Test Trail Supplies", "TT-3005", "50.00", "WAITING", { due_date: "2027-01-01", check_result: "DIFF" }),
      row("consign-fake-306", "Test Trail Supplies", "TT-3006", "60.00", "WAITING", { due_date: "" }),
      bill("energygrid-fake00000307", "Example Power Pte Ltd", "EB-3007", "70.00", "NO_SUPPLIER", { due_date: "2026-12-22", note: NO_MAPPING }),
      bill("simba-fake000000000308", "Example Freight Pte Ltd", "SF-3008", "80.00", "NO_SUPPLIER", { due_date: "2026-12-28", note: NO_CREDITOR }),
      bill("courier-fake0000000309", "Example Courier", "EC-3009", "90.00", "POSTED", with_({ due_date: "2026-12-19", check_flags: "sums_off,gst_off,scanned,total_jump", ac2_doc_no: "PI-FAKE-0309" })),
      row("consign-fake-310", "Example Gear Co", "EX-3010", "11.00", "POSTED", { due_date: "2026-12-29", ac2_doc_no: "PI-FAKE-0310", undo: true, note: REFUSED }),
      row("consign-fake-311", "Example Gear Co", "EX-3011", "12.00", "POSTED", { due_date: "2026-12-29", ac2_doc_no: "PI-FAKE-0311", note: REFUSED }),
      bill("courier-fake0000000312", "Example Courier", "EC-3012", "13.00", "HELD", with_({ due_date: "2026-12-18", check_flags: "scanned", note: "Held: made-up reason." })),
      // Sent with codes that are not the row's: the tax code was put back since (#197 row 126). A code may hold a space (row 130).
      bill("courier-fake0000000313", "Example Courier", "EC-3013", "33.00", "POSTED", with_({ ac2_doc_no: "PI-FAKE-0313", note: "Posted into AutoCount. " + SENT })),
      bill("courier-fake0000000314", "Example Courier", "EC-3014", "34.00", "APPROVED", with_({ tax_code: "TX 9", note: "Approved: the poster picks it up on its next run. " + SENT_SPACES }))];
  }
  // As the sync writes it (n8n-workflows/ap_approvals_sync.workflow.json, Decide Changes).
  var REFUSED = "Undo refused (undo_fake_reason): the PI is still in AutoCount. Clear Undo, then tick it again to retry.";
  var SENT = "It was sent with account_code 6200-000 and tax_code TX-9, not with what this row shows now.";
  var SENT_SPACES = "It was sent with creditor_code 400 E and 9 and account_code 6200-000 and tax_code TX 9, not with what this row shows now.";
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
  // The supplier table has other codes than the open bills of this supplier (#197 row 149).
  function otherSupRows() {
    return supRows().map(function (r) { return r[2] === "Example Courier" ? r.slice(0, 5).concat(["6200-000", "TX 9"], r.slice(7)) : r; });
  }
  // That row was put right after the bills opened (#197 row 153). The other codes stand elsewhere: with another supplier of the
  // same kind, with this supplier for another kind of bill, and in another column of the row itself.
  function backSupRows(creditor) {
    return supRows().map(function (r) { return r[2] === "Example Courier" ? r.slice(0, 4).concat([creditor || r[4], r[5], r[6], "TX 9", r[8]]) : r; })
      .concat([["courier", "EX-REG-0009", "Example Parcel", "post", "400-E002", "6200-000", "TX 9", "", ""],
        ["town_council", "", "Example Courier", "post", "400-E003", "6200-000", "TX 9", "", ""]]);
  }
  // The same, and somebody typed the other account code into the creditor column of the row: only its name says whose row it is.
  function creditorSupRows() { return backSupRows("6200-000"); }
  // Two rows of one supplier. The one of these bills has the other codes and another name by now (review of row 153).
  function twinSupRows() {
    return [SUP_HEAD.slice(), ["courier", "EX-REG-0001", "Example Courier", "post", "400-E003", "6100-000", "TX-9", "", ""],
      ["courier", "EX-REG-0002", "Example Courier Two", "post", "400-E003", "6200-000", "TX 9", "", ""]];
  }
  // The supplier has another name and another creditor in the table by now, and still the other codes: no row is surely its own.
  function renamedSupRows() {
    return otherSupRows().map(function (r) { return r[2] === "Example Courier" ? r.slice(0, 2).concat(["Example Courier Two", r[3], "400-E001"], r.slice(5)) : r; });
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
    // #538 row 24: only rows of the same source, and never the edited row itself, count in the supplier check.
    crosssource: { drive: [[file(ONE, "AP approvals")]], sheets: {}, crossSup: true, steps: ["otherSource"] },
    crosssourcematch: { drive: [[file(ONE, "AP approvals")]], sheets: {}, crossSup: true, steps: ["otherSourceSameMatch"] },
    editself: { drive: [[file(ONE, "AP approvals")]], sheets: {}, crossSup: true, steps: ["editSelf"] },
    editsame: { drive: [[file(ONE, "AP approvals")]], sheets: {}, crossSup: true, steps: ["editSameMatch"] },
    // Approve all under a filter: the invoices it hides are never ticked.
    filterone: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["filterGear"] },
    longnumber: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: [] },
    filterlone: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["filterTrail"] },
    filterall: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["filterGear", "openAll", "confirm"] },
    approveall: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["openAll", "confirm"] },
    markedraced: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["openAll", "markNumber", "confirm"] },
    // #292 row 88, after the first review: the filters by date and kind, the page left open past midnight, bills
    // without one of the two tables, what the page checks again before it writes, and a double tap.
    mix: { mix: true, steps: ["everyFilter"] },
    midnight: { mix: true, steps: ["filterPastDue", "midnight", "openAll", "confirm"] },
    // The row due today is on screen under "Next 7 days", and past due by the time of the press.
    midnightweek: { mix: true, steps: ["filterNextDays", "midnight", "openAll", "confirm"] },
    // A row that is in the Sheet twice; an undo of an invoice that is no longer posted, or already asked; an undo without a table.
    doubled: { mix: true, steps: ["openAll", "doubleRow", "confirm"] },
    undoheld: { mix: true, steps: ["openUndo", "holdPosted", "confirm"] }, undotwice: { mix: true, steps: ["openUndo", "undoElsewhere", "confirm"] },
    undonosup: { mix: true, broken: "Suppliers", steps: ["openUndo", "confirm"] }, undolostlists: { mix: true, steps: ["openUndo", "loseLists", "confirm"] },
    nosup: { mix: true, broken: "Suppliers", steps: ["openAll", "confirm"] }, suphead: { mix: true, broken: "Suppliers header", steps: ["openAll", "confirm"] },
    nolists: { mix: true, broken: "Lists", steps: ["openAll", "confirm"] }, listhead: { mix: true, broken: "Lists header", steps: ["openAll", "confirm"] },
    lostsup: { mix: true, steps: ["openCourier", "loseSuppliers", "confirm"] }, lostlists: { mix: true, steps: ["openCourier", "loseLists", "confirm"] },
    lostcode: { mix: true, steps: ["codesOpen", "loseSuppliers", "pickAccount"] },
    lostall: { mix: true, steps: ["openAll", "loseSuppliers", "confirm"] },
    raceall: { mix: true, steps: ["openAll", "raceTotalAndTick", "confirm"] },
    moved: { mix: true, sortOnWrite: true, steps: ["openCourier", "confirm"] },
    nocode: { mix: true, steps: ["formWithoutCodes"] },
    doubletap: { mix: true, steps: ["doubleTap"] },
    found: { drive: [[file(ONE, "AP approvals")]], sheets: {}, sup: otherSupRows },
    foundback: { drive: [[file(ONE, "AP approvals")]], sheets: {}, sup: backSupRows },
    foundcreditor: { drive: [[file(ONE, "AP approvals")]], sheets: {}, sup: creditorSupRows },
    foundtwin: { drive: [[file(ONE, "AP approvals")]], sheets: {}, sup: twinSupRows },
    foundrenamed: { drive: [[file(ONE, "AP approvals")]], sheets: {}, sup: renamedSupRows },
    foundnosup: { drive: [[file(ONE, "AP approvals")]], sheets: {}, broken: "Suppliers" },
    foundbad: { drive: [[file(ONE, "AP approvals")]], sheets: {}, badSup: true },
    foundnolists: { drive: [[file(ONE, "AP approvals")]], sheets: {}, broken: "Lists" },
    usedtick: { drive: [[file(ONE, "AP approvals")]], sheets: {} },
    usedraced: { drive: [[file(ONE, "AP approvals")]], sheets: {}, steps: ["raceUsed"] }
  };
  ["bills", "supbad", "addsup", "addclash", "setcode", "raced", "supraced"].forEach(function (k) { S[k].sheets[ONE] = billRows(); });
  ["crosssame", "crossother", "crossyes", "crossraced", "crosssource", "crosssourcematch", "editself", "editsame"].forEach(function (k) { S[k].sheets[ONE] = billRows(); });
  S.longnumber.sheets[ONE] = [HEAD.slice(), longNumberRow()];
  ["filterone", "filterlone", "filterall", "approveall", "markedraced"].forEach(function (k) { S[k].sheets[ONE] = filterRows(); });
  S.approveall.sheets[ONE].push(longNumberRow());
  Object.keys(S).filter(function (k) { return S[k].mix; }).forEach(function (k) {
    S[k].drive = [[file(ONE, "AP approvals")]]; S[k].sheets = {}; S[k].sheets[ONE] = mixRows(); S[k].now = "2026-12-24T23:50:00+08:00";
  });
  ["found", "foundback", "foundcreditor", "foundtwin", "foundrenamed", "foundnosup", "foundbad", "foundnolists"].forEach(function (k) { S[k].sheets[ONE] = foundRows(); });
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
    if (!scn.noTabs) { tabs[id].Suppliers = scn.sup ? scn.sup() : scn.badSup ? badSupRows() : scn.crossSup ? crossSupRows() : supRows(); tabs[id].Lists = listRows(); }
  });
  function breakTab(what) {
    var t = what.split(" ")[0];
    if (what.indexOf("header") > 0) tabs[ONE][t][0][0] += "_renamed"; else delete tabs[ONE][t];
  }
  if (scn.broken) breakTab(scn.broken);
  // A scenario with a time runs on that clock; the step "midnight" moves it on by an hour.
  var Real = Date, off = scn.now ? Real.parse(scn.now) - Real.now() : 0;
  if (scn.now) {
    window.Date = function Fake() {
      var a = Array.prototype.slice.call(arguments);
      if (!(this instanceof Fake)) return new Real(Real.now() + off).toString();
      return a.length ? new (Function.prototype.bind.apply(Real, [null].concat(a)))() : new Real(Real.now() + off);
    };
    window.Date.prototype = Real.prototype; window.Date.now = function () { return Real.now() + off; };
    window.Date.parse = Real.parse; window.Date.UTC = Real.UTC;
  }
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
        // Someone sorts the Sheet at the moment of the write: the row under the ticked one takes its place.
        if (scn.sortOnWrite && m[1] === "Approvals") target.splice(r, 2, target[r + 1], target[r]);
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
  // OK opens half a second after the box does.
  async function okReady() { for (var i = 0; i < 100 && q("#dlgOk").disabled; i++) await sleep(20); }
  function q(sel) { var n = document.querySelector(sel); if (!n) throw new Error("missing " + sel); return n; }
  function typeInto(sel, text) { var n = q(sel); n.value = text; n.dispatchEvent(new Event("input", { bubbles: true })); }
  // One choice in a shared list (dashboards/shared/xb_filterbar.js), found by the start of its words.
  function choose(host, words) {
    q(host + " .fb-b").click();
    var hit = Array.prototype.filter.call(document.querySelectorAll(host + " .fb-opt"), function (o) { return o.textContent.trim().indexOf(words) === 0; })[0];
    if (!hit) throw new Error("no choice " + words + " in " + host);
    hit.click();
  }
  function choices(host) {
    q(host + " .fb-b").click();
    var list = Array.prototype.map.call(document.querySelectorAll(host + " .fb-opt"), function (o) { return o.textContent.trim(); });
    q(host + " .fb-b").click();
    return list;
  }
  function filter(id) { return "#bar [data-xbt-filter='" + id + "']"; }
  async function view(name) {
    Array.prototype.filter.call(document.querySelectorAll("#top button"), function (b) { return b.textContent.trim() === name; })[0].click(); await sleep(5);
  }
  // Someone else changes the Sheet after the page has read it.
  function poke(tab, rowNo, header, colName, value) { tabs[ONE][tab][rowNo - 1][header.indexOf(colName)] = value; }
  async function openCodes(id) { var b = q("[data-codes='" + id + "']"); if (b.getAttribute("aria-expanded") !== "true") { b.click(); await sleep(5); } }
  async function addCouncil(match) {
    await view("Supplier table"); q("#supAddBtn").click(); await sleep(20);
    choose("#supSourceBar", "Town Council"); typeInto("#supMatch", match); typeInto("#supLabel", "Example Power Council");
    choose("#supCreditorBar", "400-E001"); choose("#supAccountBar", "6100-000"); choose("#supTaxBar", "TX-9");
    q("#supSave").click(); await sleep(20); await settle();
  }
  async function addPower(creditor) {
    await view("Supplier table"); q("#supAddBtn").click(); await sleep(20);
    choose("#supSourceBar", "Electricity"); typeInto("#supMatch", "EX-REG-0001"); typeInto("#supLabel", "Example Power Two");
    choose("#supCreditorBar", creditor); choose("#supAccountBar", "6100-000"); choose("#supTaxBar", "TX-9");
    q("#supSave").click(); await sleep(20); await settle();
  }
  var STEPS = {
    // The one other-source row sends to the same creditor by sender: it is no reason to refuse or to ask.
    otherSource: async function () { await addCouncil("EX-REG-0009"); },
    // The same sender address on a row of another source is a different rule: nothing is taken yet.
    otherSourceSameMatch: async function () { await addCouncil("billing@example.com"); },
    // The sender row is changed to match by registration number: its own old self is not another row.
    editSelf: async function () {
      await view("Supplier table"); q("[data-editsup='5']").click(); await sleep(20);
      typeInto("#supMatch", "EX-REG-0001"); q("#supSave").click(); await sleep(20); await settle();
    },
    editSameMatch: async function () {
      await view("Supplier table"); q("[data-editsup='5']").click(); await sleep(20);
      typeInto("#supLabel", "Example Power Renamed"); q("#supSave").click(); await sleep(20); await settle();
    },
    filterGear: async function () { choose(filter("supplier"), "Example Gear Co"); await sleep(5); },
    filterTrail: async function () { choose(filter("supplier"), "Test Trail Supplies"); await sleep(5); },
    openAll: async function () { q("#approveAllBtn").click(); await sleep(20); window.__ap_all = text("#dlgBody"); },
    markNumber: async function () { poke("Approvals", 2, HEAD, "check_flags", "number_too_long"); },
    crossSame: async function () { await addPower("400-E001"); },
    crossOther: async function () { await addPower("400-E003"); },
    everyFilter: async function () {
      var out = window.__ap_mix = {};
      for (var f of [["due", "Past due"], ["due", "Next 7 days"], ["due", "Later"], ["due", "No due date"], ["source", "Consignment"], ["source", "Courier"],
        ["check", "Something to check"], ["check", "Nothing to check"], ["check", "Sums do not add up"], ["check", "Sales report check"]]) {
        choose(filter(f[0]), f[1]); await sleep(5);
        var all = document.querySelector("#approveAllBtn");
        out[f[1]] = { rows: each("#wait tr[data-row]", function (r) { return r.getAttribute("data-row").slice(-3); }).join(" "), all: all ? all.textContent : null };
        choose(filter(f[0]), { due: "Any date", source: "All kinds", check: "All invoices" }[f[0]]); await sleep(5);
      }
      out.late = each("#work td[data-l=Due] .under", function (n) { return n.closest("tr").getAttribute("data-row").slice(-3) + " " + n.textContent; });
    },
    filterPastDue: async function () { choose(filter("due"), "Past due"); await sleep(5); },
    filterNextDays: async function () { choose(filter("due"), "Next 7 days"); await sleep(5); },
    midnight: async function () { off += 3600000; },
    openCourier: async function () { q("[data-approve=courier-fake0000000304]").click(); await sleep(20); },
    doubleRow: async function () { tabs[ONE].Approvals.push(tabs[ONE].Approvals[1].slice()); },
    openUndo: async function () { await view("Posted"); q("[data-undo=courier-fake0000000309]").click(); await sleep(20); },
    holdPosted: async function () { poke("Approvals", 10, HEAD, "status", "HELD"); },
    undoElsewhere: async function () { poke("Approvals", 10, HEAD, "undo", true); },
    loseSuppliers: async function () { breakTab("Suppliers"); },
    loseLists: async function () { breakTab("Lists header"); },
    codesOpen: async function () { await openCodes("courier-fake0000000304"); },
    pickAccount: async function () { choose("[data-pick=account_code]", "6200-000"); await sleep(20); await settle(); },
    raceTotalAndTick: async function () { poke("Approvals", 2, HEAD, "total", "10.01"); poke("Approvals", 4, HEAD, "approve", true); poke("Approvals", 6, HEAD, "status", "HELD"); },
    // Each of the three codes left out in turn: nothing is saved and the form says which one is missing.
    formWithoutCodes: async function () {
      var picks = { "#supCreditorBar": "400-E001", "#supAccountBar": "6100-000", "#supTaxBar": "TX-9" };
      window.__ap_form = {}; await view("Supplier table");
      for (var left of Object.keys(picks)) {
        q("#supAddBtn").click(); await sleep(20);
        choose("#supSourceBar", "Electricity"); typeInto("#supMatch", "EX-REG-0001"); typeInto("#supLabel", "Example Power");
        Object.keys(picks).forEach(function (p) { if (p !== left) choose(p, picks[p]); });
        q("#supSave").click(); await sleep(20); window.__ap_form[left] = vis("#supErr") ? text("#supErr") : "saved"; q("#supCancel").click();
      }
    },
    // The second tap of a double tap lands on the confirmation that has just opened.
    doubleTap: async function () {
      q("[data-approve=courier-fake0000000304]").click(); await sleep(200); q("#dlgOk").click(); await sleep(20);
      window.__ap_form = { open: vis("#overlay"), calls: calls.filter(function (c) { return c.tool === "update_values"; }).length };
      await sleep(400); q("#dlgOk").click(); await sleep(20); await settle();
    },
    confirm: async function () { await okReady(); q("#dlgOk").click(); await sleep(20); await settle(); },
    raceCross: async function () { poke("Suppliers", 5, SUP_HEAD, "match_value", "accounts@example.com"); },
    raceUsed: async function () {
      // The page offers Approve on the good bill; the sync refuses a tick on it before the person confirms.
      q("[data-approve=courier-fake0000000008]").click(); await sleep(20);
      poke("Approvals", 5, HEAD, "note", USED);
      await okReady(); q("#dlgOk").click(); await sleep(20); await settle();
    },
    approveFirst: async function () { q("[data-approve]").click(); await sleep(20); await okReady(); q("#dlgOk").click(); await sleep(20); await settle(); },
    undoFirst: async function () { await view("Posted"); q("[data-undo]").click(); await sleep(20); await okReady(); q("#dlgOk").click(); await sleep(20); await settle(); },
    addSupFirst: async function () {
      q("[data-addsup]").click(); await sleep(20);
      window.__ap_form = { source: q("#supSource").value, match: q("#supMatch").value, label: q("#supLabel").value };
      choose("#supCreditorBar", "400-E001"); choose("#supAccountBar", "6100-000"); choose("#supTaxBar", "TX-9");
      q("#supSave").click(); await sleep(20); await settle();
    },
    addClash: async function () {
      await view("Supplier table"); q("#supAddBtn").click(); await sleep(20);
      choose("#supSourceBar", "Courier"); typeInto("#supLabel", "Second Courier");
      choose("#supCreditorBar", "400-E001"); choose("#supAccountBar", "6200-000"); choose("#supTaxBar", "TX-9");
      q("#supSave").click(); await sleep(20); await settle();
    },
    setAccount: async function () { await openCodes("courier-fake0000000003"); choose("[data-pick=account_code]", "6200-000"); await sleep(20); await settle(); },
    raceAccount: async function () { poke("Approvals", 4, HEAD, "account_code", "6200-000"); },
    approveCourier: async function () {
      q("[data-approve=courier-fake0000000003]").click(); await sleep(20); await okReady(); q("#dlgOk").click(); await sleep(20); await settle();
    },
    editSupRaced: async function () {
      await view("Supplier table"); q("[data-editsup='2']").click(); await sleep(20);
      poke("Suppliers", 2, SUP_HEAD, "supplier_label", "Changed By Someone");
      choose("#supAccountBar", "6200-000");
      q("#supSave").click(); await sleep(20); await settle();
    },
    pickGood: async function () {
      q("#pageMsg button.lnk").click(); await sleep(20);
      typeInto("#pickInput", "https://docs.google.com/spreadsheets/d/" + PICK + "/edit#gid=0");
      q("#pickForm button[type=submit]").click(); await sleep(20); await settle();
    },
    pickBad: async function () {
      q("#pickBtn").click(); await sleep(20);
      typeInto("#pickInput", "https://example.com/not-a-sheet");
      q("#pickForm button[type=submit]").click(); await sleep(50);
    },
    pickAuto: async function () {
      window.__ap_before = await snapshot();
      q("#pickBtn").click(); await sleep(20);
      q("#pickAuto").click(); await sleep(20); await settle();
    }
  };
  function text(sel) { var n = document.querySelector(sel); return n ? (n.innerText || n.textContent).replace(/\s+/g, " ").trim() : null; }
  function vis(sel) { var n = document.querySelector(sel); return !!n && !n.closest("[hidden]") && n.getClientRects().length > 0; }
  function each(sel, fn, root) { return Array.prototype.map.call((root || document).querySelectorAll(sel), fn); }
  // What one table row says, in the words of tests/fixtures/ap_approval_page_before.fake.fixture.
  function rowFacts(out, where, sel) {
    each(sel, function (r) {
      var b = r.querySelector("[data-approve],[data-undo],[data-addsup],[data-editsup]");
      var a = b && ["data-approve", "data-undo", "data-addsup", "data-editsup"].filter(function (x) { return b.hasAttribute(x); })[0];
      var word = function (s) { var n = r.querySelector(s); return n ? n.textContent.replace(/\s+/g, " ").trim() : ""; };
      out[where + " " + word(".nm-t") + " " + word(".who [data-raw]")] = {
        total: word("td.total"), act: a ? a + (b.disabled ? " off" : " on") + "=" + b.getAttribute(a) : "none",
        links: each("a", function (x) { return x.href; }, r).join(),
        flags: each("td[data-l='To check'] .pill.crit, td[data-l='Status'] .pill.crit", function (x) { return x.textContent; }, r)
          .filter(function (t) { return !/^(Held|Check:|No status)/.test(t); }).join()
      };
    });
  }
  function layout(band) {
    return {
      innerWidth: window.innerWidth, scrollWidth: document.documentElement.scrollWidth,
      bandBg: band ? getComputedStyle(band).backgroundColor : null, bandRadius: band ? getComputedStyle(band).borderTopLeftRadius : null,
      actionHeights: each("#work [data-approve], #work [data-addsup]", function (b) { return b.getBoundingClientRect().height; }),
      actionWidths: each("#work [data-approve]", function (b) { return Math.round(b.getBoundingClientRect().width); }),
      reloadRight: Math.round((document.querySelector("#bar [data-xbt-action=reload]") || document.body).getBoundingClientRect().right),
      shellRight: Math.round(q("#bar").getBoundingClientRect().right),
      firstSection: (document.querySelectorAll("#work section h2")[0] || { textContent: "" }).textContent
    };
  }
  async function snapshot() {
    var band = document.querySelector(".xbt-band"), ready = vis("#work"), rows = {}, seen = {}, offered = {};
    var dialog = vis("#overlay") ? text("#overlay") : null, msg = vis("#pageMsg") ? text("#pageMsg") : "";
    var out = {
      phase: phase(), msg: msg, msgKind: (document.querySelector("#pageMsg .notice") || { className: "" }).className, work: ready, dialog: dialog,
      allDialog: window.__ap_all || null, form: window.__ap_form || null,
      mix: window.__ap_mix || null, lists: vis("#listsAt") ? text("#listsAt") : null, tablesMsg: vis("#tablesMsg") ? text("#tablesMsg") : "",
      sheetLine: text("#sheetLine"), sheetLink: vis("#sheetLink") ? document.querySelector("#sheetLink").getAttribute("href") : null,
      pickOpen: vis("#pickOverlay"), pickErr: vis("#pickErr") ? text("#pickErr") : "",
      inputs: each("input:not([type=hidden])", function (n) { return n.id; }),
      tabs: JSON.parse(JSON.stringify(tabs[ONE] || {})), store: JSON.parse(JSON.stringify(store)), calls: calls.slice(),
      hrefs: [], imgs: 0, bolds: 0, scripts: 0, approveIds: [], addSupIds: [], editSupRows: [], codes: {}, flagChips: [], counts: [], dialogs: {}
    };
    var look = function () {
      out.hrefs = out.hrefs.concat(each("#app a[href]", function (a) { return a.getAttribute("href"); }));
      out.imgs += document.querySelectorAll("img").length; out.bolds += document.querySelectorAll("#app b").length; out.scripts += document.querySelectorAll("#app script").length;
      out.editSupRows = out.editSupRows.concat(each("[data-editsup]", function (b) { return b.getAttribute("data-editsup"); }));
    };
    if (dialog) q("#dlgCancel").click();
    if (vis("#supOverlay")) q("#supCancel").click();
    if (!ready) { look(); out.layout = layout(band); }
    if (ready) {
      await view("To approve"); look();
      out.counts = ["cWaiting", "cNoSup", "cTicked", "cPosted", "cAttention"].map(function (id) { return text("#" + id); });
      out.wait = text("#wait"); out.noSup = vis("#noSup") ? text("#noSup") : null;
      out.approveAll = vis("#approveAllBtn") ? text("#approveAllBtn") : null; out.hiddenNote = text("#hiddenNote");
      out.approveIds = each("[data-approve]", function (b) { return [b.getAttribute("data-approve"), b.disabled]; });
      out.waitButtons = document.querySelectorAll("#waitTable tbody button, #waitTable tbody [tabindex]").length;
      out.codesIds = each("[data-codes]", function (b) { return b.getAttribute("data-codes"); });
      out.addSupOff = each("[data-addsup], #noSup [data-editsup]", function (b) { return b.disabled; });
      out.addSupIds = each("[data-addsup]", function (b) { return b.getAttribute("data-addsup"); });
      out.noSupEdit = each("#noSup [data-editsup]", function (b) { return b.getAttribute("data-editsup"); });
      out.flagChips = each("#noSup td[data-l='To check'] .pill.crit, #wait td[data-l='To check'] .pill.crit", function (c) { return c.textContent; });
      out.shownRows = each("#wait tr[data-row]", function (r) { return r.getAttribute("data-row"); });
      rowFacts(rows, "nosup", "#noSupTable tbody tr[data-row]"); rowFacts(rows, "wait", "#waitTable tbody tr[data-row]");
      out.layout = layout(band);
      for (var id of each("[data-approve]:not([disabled])", function (b) { return b.getAttribute("data-approve"); })) {
        q("[data-approve='" + id + "']").click(); out.dialogs[id] = q("#dlgBody").textContent.replace(/\s+/g, " ").trim(); q("#dlgCancel").click();
      }
      for (var one of each("[data-codes]", function (b) { return b.getAttribute("data-codes"); })) {
        await openCodes(one); out.codes[one] = {};
        var host = q("[data-codes='" + one + "']").closest("tr").nextElementSibling;
        for (var n of ["creditor_code", "account_code", "tax_code"]) {
          host.querySelector("[data-pick=" + n + "] .fb-b").click();
          out.codes[one][n] = { value: host.querySelector("[data-pick=" + n + "] .fb-b").textContent, options: each("[data-pick=" + n + "] .fb-opt", function (o) { return o.textContent.trim(); }, host) };
          host.querySelector("[data-pick=" + n + "] .fb-b").click();
        }
        q("[data-codes='" + one + "']").click(); await sleep(5);
      }
      if (window.innerWidth > 640) ["due", "source", "supplier", "check"].forEach(function (f) { offered[f] = choices(filter(f)); });
      await view("Posted"); look(); out.posted = text("#posted"); rowFacts(rows, "posted", "#postedTable tbody tr[data-row]");
      out.undoHeights = each("[data-undo]", function (b) { return b.getBoundingClientRect().height; });
      seen.posted = document.documentElement.scrollWidth;
      await view("Held and other"); look(); out.other = text("#other"); rowFacts(rows, "other", "#otherTable tbody tr[data-row]");
      if (window.innerWidth > 640) offered.status = choices(filter("status"));
      seen.other = document.documentElement.scrollWidth;
      await view("Supplier table"); look(); out.sup = text("#sup"); rowFacts(rows, "sup", "#supTable tbody tr");
      out.editOff = each("#sup [data-editsup]", function (b) { return b.disabled; });
      seen.sup = document.documentElement.scrollWidth;
    }
    out.rows = rows; out.widths = seen; out.offered = offered; out.xss = window.__xss || null; out.callsAfter = calls.length;
    return out;
  }
  window.addEventListener("load", function () {
    (async function () {
      try {
        await settle();
        for (var i = 0; i < (scn.steps || []).length; i++) await STEPS[scn.steps[i]]();
        window.__ap_result = await snapshot();
        if (window.__ap_before) window.__ap_result.before = window.__ap_before;
      } catch (e) {
        window.__ap_result = { error: String(e && e.message || e) };
      }
      window.__ap_done = true;
    })();
  });
})();
