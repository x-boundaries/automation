/* X-Boundaries staff pages: rows that a page adds to a Google Sheet, with the viewer's own Google connections.
 *
 * Used by the sales targets on the XB Performance Hub (dashboards/hub/hub_targets.js) and by the delivery tracker. A row is
 * only ever added: nothing here changes or deletes one. Which Sheet, which tab and what a row means is the page's own.
 *
 * link(mcp, { sleep }) -> the connections:
 *   call(server, tool, input)   one connector call -> its answer. A read that failed for a passing reason is tried once more; adding
 *                               rows never is: the page reads the Sheet again to see whether they are there.
 *                               Throws { code, message, svc, result }.
 *   rows(sheet, tab)            every row of a tab, through Google Sheets
 *   look(sheet)                 every row of the FIRST tab, through Google Drive: for people who only look, so that they are
 *                               not asked for a Google Sheets connection
 *   add(sheet, tab, rows)       adds them under the last row, ADD_ROWS at a time
 * gap(rows) -> the first empty row that has rows under it, as the Sheet counts it, or 0. Google puts a new row at the end of the
 *   block that starts in A1, so with an empty row in between it would land on top of a row that is there: a page then saves nothing.
 * cells(text, mark) -> the rows of a CSV file, or of cells copied in Excel (mark = a tab).
 * trouble(error, then) -> { title, detail } in plain words. then: what to press afterwards, such as "Reload".
 * No DOM. Tests: tests/test_xb_sheet.py.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBSheet = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var DRIVE = "Google Drive", SHEETS = "Google Sheets", ADD = "append_values", ADD_ROWS = 500, WAIT_MS = 1500;

  function blank(row) { return !row.some(function (c) { return String(c == null ? "" : c).trim(); }); }
  function gap(rows) {
    for (var i = 0, empty = 0; i < rows.length; i++) {
      if (blank(rows[i])) empty = empty || i + 1;
      else if (empty) return empty;
    }
    return 0;
  }

  function cells(text, mark) {
    var rows = [], row = [], cell = "", quoted = false, t = String(text).replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");
    mark = mark || ",";
    function end() { row.push(cell); cell = ""; }
    for (var i = 0; i < t.length; i++) {
      var c = t[i];
      if (quoted) { if (c !== '"') cell += c; else if (t[i + 1] === '"') { cell += c; i++; } else quoted = false; }
      else if (c === '"' && !cell) quoted = true;
      else if (c === mark) end();
      else if (c === "\n") { end(); rows.push(row); row = []; }
      else cell += c;
    }
    if (cell || row.length) { end(); rows.push(row); }
    return rows;
  }

  function trouble(error, then) {
    var code = (error && error.code) || "upstream_error", svc = (error && error.svc) || "The connection";
    var map = {
      needs_reauth: [svc + " needs to be reconnected.", "Reconnect " + svc + " in claude.ai Settings > Connectors, then select " + then + "."],
      server_not_connected: [svc + " is not connected for you.", "Add " + svc + " in claude.ai Settings > Connectors, then select " + then + "."],
      selection_required: ["Choose which " + svc + " connection to use.", "claude.ai asks which one; then select " + then + "."],
      not_in_manifest: ["This page is not allowed to use " + svc + " for you.", "Allow " + svc + " in this page's Permissions menu, then select " + then + "."],
      blocked_by_policy: [svc + " is not available to this page for you.", "Ask the automation owner."],
      approval_required: ["This needs your approval.", "Select " + then + " and allow " + svc + " when claude.ai asks."],
      tool_error: [svc + " refused the request.", "Check that the Sheet is shared with you, then select " + then + "."],
      server_unavailable: [svc + " did not answer in time.", "Select " + then + " in a minute."],
      response_too_large: ["The Sheet is too large to read here.", "Tell the automation owner."],
      sheet_layout: ["The Sheet does not have the expected layout.", (error && error.message) || ""]
    };
    var words = map[code] || [svc + " could not be reached.", "Select " + then + ". If it keeps failing, tell the automation owner."];
    return { title: words[0], detail: words[1] };
  }

  // Was a call certainly refused? Any other error (no answer in time, an answer that is too large) leaves open whether it was done.
  var REFUSED = ["tool_error", "needs_reauth", "server_not_connected", "selection_required", "server_not_found", "not_in_manifest", "blocked_by_policy", "approval_required", "consent_required", "bad_request",
    "rate_limited", "not_granted", "capability_disabled", "capability_removed", "transform_error", "held_export"];
  function refused(error) { return !!error && REFUSED.indexOf(error.code) >= 0; }

  function link(mcp, opts) {
    var sleep = (opts && opts.sleep) || function (ms) { return new Promise(function (r) { setTimeout(r, ms); }); };
    async function call(server, tool, input, again) {
      try {
        var r = await mcp.callTool(server, tool, input, { cache: false }), p = r && r.payload !== undefined ? r.payload : r;
        if (p && typeof p.content === "object" && p.content && !Array.isArray(p.content)) p = p.content;
        if (typeof p === "string") { try { p = JSON.parse(p); } catch (e) { /* not JSON: the caller refuses it */ } }
        return p;
      } catch (e) {
        if (!again && e && e.retryable && tool !== ADD) { await sleep(Math.max(e.retryAfterMs || 0, WAIT_MS)); return call(server, tool, input, true); }
        throw { code: e && e.code, message: e && e.message, result: e && e.result, svc: server };
      }
    }
    async function rows(sheet, tab) {
      var p = await call(SHEETS, "get_values", { spreadsheetId: sheet, range: "'" + tab + "'" });
      if (!p || typeof p !== "object" || (p.values !== undefined && !Array.isArray(p.values))) throw { code: "tool_error", svc: SHEETS };
      return p.values || [];
    }
    async function look(sheet) {
      var p = await call(DRIVE, "download_file_content", { fileId: sheet, exportMimeType: "text/csv" });
      if (!p || typeof p.content !== "string") throw { code: "tool_error", svc: DRIVE };
      return cells(new TextDecoder().decode(Uint8Array.from(atob(p.content), function (c) { return c.charCodeAt(0); })));
    }
    async function add(sheet, tab, list) {
      for (var i = 0; i < list.length; i += ADD_ROWS) await call(SHEETS, ADD, { spreadsheetId: sheet, range: "'" + tab + "'!A1", values: list.slice(i, i + ADD_ROWS) });
    }
    return { call: function (server, tool, input) { return call(server, tool, input); }, rows: rows, look: look, add: add };
  }
  return { DRIVE: DRIVE, SHEETS: SHEETS, link: link, gap: gap, cells: cells, trouble: trouble, refused: refused };
});
