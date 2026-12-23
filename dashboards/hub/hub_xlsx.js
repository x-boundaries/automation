/* XB Performance Hub: an Excel workbook (.xlsx) from tables on screen (#292, "Export to Excel").
 *
 * Pure functions only: no DOM, no network, no clock, no module state, no outside library. The private Hub page
 * embeds this file unchanged and hands the bytes to the artifact's `downloads` capability, so the file is made in
 * the viewer's browser and nothing is uploaded. tests/test_hub_xlsx.py runs it with Node and reads the file back.
 *
 * The file is the smallest Office Open XML workbook Excel opens: content types, two relationship parts, the
 * workbook, one fixed style sheet and one worksheet per table, in a ZIP with stored (uncompressed) entries and a
 * fixed date, so the same tables always give the same bytes. Text is written as inline strings and no formula is
 * ever written, so a cell starting "=", "+", "-" or "@" stays text. The file holds no author, no time and nothing
 * about the viewer.
 *
 * Input: { sheets: [{ name, columns: [{ label }], rows: [[cell]], notes: [text] }] }, notes (optional) being lines
 * under the table after an empty row, a cell being null (empty), { t: "s", v: text },
 * { t: "n", v: number, fmt } or { t: "d", v: days since 1 Jan 1970, fmt } (XBHubTables.sheet makes these).
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubXlsx = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
  var NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
  var NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships";
  var CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.";
  var XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n';
  // The only number formats the Hub writes; style index = 2 + position (0 = plain, 1 = bold header).
  var FORMATS = ["#,##0", "#,##0.0", "#,##0.00", "0%", "0.0%", "0.00%", "d mmm yyyy", "mmm yyyy"];
  var EXCEL_EPOCH = 25569;            // Excel's day number for 1 Jan 1970 (1900 date system)
  var MAX_TEXT = 32767;               // Excel's longest cell text
  var DOS_DATE = ((2026 - 1980) << 9) | (1 << 5) | 1, DOS_TIME = 0;   // 1 Jan 2026 00:00, the same in every file

  function fail(code, msg) { var e = new Error(msg || code); e.code = code; return e; }
  // Text safe for XML 1.0: characters XML forbids are dropped (lone surrogates included), the rest escaped.
  function clean(s) {
    s = String(s);
    var out = "";
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      if (c >= 0xd800 && c <= 0xdbff) {
        var d = i + 1 < s.length ? s.charCodeAt(i + 1) : 0;
        if (d >= 0xdc00 && d <= 0xdfff) { out += s.charAt(i) + s.charAt(i + 1); i++; }
      } else if (c === 9 || c === 10 || c === 13 || (c >= 0x20 && c < 0xd800) || (c >= 0xe000 && c <= 0xfffd)) out += s.charAt(i);
    }
    return out;
  }
  function esc(s) {
    return clean(s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;" }[c]; });
  }
  function colName(i) { var s = ""; for (i += 1; i > 0; i = Math.floor((i - 1) / 26)) s = String.fromCharCode(65 + (i - 1) % 26) + s; return s; }

  /* sheetNames(names): Excel's rules for sheet names: at most 31 characters, none of []:*?/\, not starting or
   * ending with an apostrophe, not "History" (Excel keeps it), not empty, and unique ignoring case. */
  function sheetNames(names) {
    var used = {};
    return names.map(function (n) {
      // Spaces and apostrophes go from both ends before and after the cut to 31 characters (the cut can land on
      // one: G2 PR 533 L1); the empty and History rules come last, so no strip can undo them (G2 PR 533 r2 L4).
      var ends = /^[\s']+|[\s']+$/g;
      var base = String(n == null ? "" : n).replace(/[\[\]:*?\/\\\u0000-\u001f]/g, " ").replace(/\s+/g, " ").replace(ends, "").slice(0, 31).replace(ends, "");
      if (!base) base = "Sheet";
      if (base.toLowerCase() === "history") base = "History 1";
      var name = base, k = 2;
      while (used[name.toLowerCase()]) { var tail = " " + k++; name = base.slice(0, 31 - tail.length).trim() + tail; }
      used[name.toLowerCase()] = 1;
      return name;
    });
  }

  function cellXml(c, ref) {
    if (c === null || c === undefined) return "";
    if (c.t === "s") {
      var text = clean(c.v).slice(0, MAX_TEXT);
      return '<c r="' + ref + '" t="inlineStr"><is><t' + (/^\s|\s$/.test(text) ? ' xml:space="preserve"' : "") + ">" + esc(text) + "</t></is></c>";
    }
    if ((c.t === "n" || c.t === "d") && typeof c.v === "number" && isFinite(c.v)) {
      var f = FORMATS.indexOf(c.fmt);
      if (f < 0) throw fail("xlsx_format", "unknown number format " + c.fmt);
      return '<c r="' + ref + '" s="' + (2 + f) + '"><v>' + String(c.t === "d" ? c.v + EXCEL_EPOCH : c.v) + "</v></c>";
    }
    throw fail("xlsx_cell", "a cell is not text, a number or a date");
  }
  function cellLength(c) {
    if (!c) return 0;
    if (c.t === "s") return String(c.v).length;
    return c.t === "d" ? 11 : String(Math.round(Math.abs(c.v))).length + 5;
  }
  function sheetXml(s) {
    var cols = s.columns, rows = s.rows, width = cols.length, notes = s.notes || [];
    rows.forEach(function (r) { if (!Array.isArray(r) || r.length !== width) throw fail("xlsx_shape", "a row does not match the columns"); });
    var widths = cols.map(function (c, j) {
      var w = String(c.label).length + 2;
      rows.forEach(function (r) { w = Math.max(w, cellLength(r[j]) + 2); });
      return Math.min(Math.max(w, 8), 60);
    });
    var out = [XML, '<worksheet xmlns="' + NS_MAIN + '" xmlns:r="' + NS_REL + '">',
      '<dimension ref="A1:' + colName(Math.max(width, 1) - 1) + (rows.length + 1 + (notes.length ? notes.length + 1 : 0)) + '"/>',
      '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>',
      "<cols>" + widths.map(function (w, j) { return '<col min="' + (j + 1) + '" max="' + (j + 1) + '" width="' + w + '" customWidth="1"/>'; }).join("") + "</cols>",
      "<sheetData>",
      '<row r="1">' + cols.map(function (c, j) {
        return cellXml({ t: "s", v: c.label }, colName(j) + "1").replace('t="inlineStr"', 's="1" t="inlineStr"');
      }).join("") + "</row>"];
    rows.forEach(function (r, i) {
      out.push('<row r="' + (i + 2) + '">' + r.map(function (c, j) { return cellXml(c, colName(j) + (i + 2)); }).join("") + "</row>");
    });
    notes.forEach(function (n, i) {
      var at = rows.length + 3 + i;
      out.push('<row r="' + at + '">' + cellXml({ t: "s", v: n }, "A" + at) + "</row>");
    });
    out.push("</sheetData></worksheet>");
    return out.join("");
  }
  function stylesXml() {
    return XML + '<styleSheet xmlns="' + NS_MAIN + '">' +
      '<numFmts count="' + FORMATS.length + '">' + FORMATS.map(function (f, i) { return '<numFmt numFmtId="' + (164 + i) + '" formatCode="' + esc(f) + '"/>'; }).join("") + "</numFmts>" +
      '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>' +
      '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>' +
      '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>' +
      '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>' +
      '<cellXfs count="' + (2 + FORMATS.length) + '"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>' +
      '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>' +
      FORMATS.map(function (f, i) { return '<xf numFmtId="' + (164 + i) + '" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'; }).join("") + "</cellXfs>" +
      '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>';
  }

  // ---- ZIP (stored entries, CRC-32), enough for an .xlsx.
  var CRC = (function () {
    var t = [];
    for (var n = 0; n < 256; n++) { var c = n; for (var k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; }
    return t;
  })();
  function crc32(b) { var c = 0xffffffff; for (var i = 0; i < b.length; i++) c = CRC[(c ^ b[i]) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; }
  function utf8(s) {
    var out = [];
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      if (c >= 0xd800 && c < 0xdc00 && i + 1 < s.length) { c = 0x10000 + ((c - 0xd800) << 10) + (s.charCodeAt(++i) - 0xdc00); }
      if (c < 0x80) out.push(c);
      else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
      else if (c < 0x10000) out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
      else out.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    }
    return out;
  }
  function zip(files) {
    var body = [], central = [], offset = 0;
    var u16 = function (a, v) { a.push(v & 255, (v >>> 8) & 255); };
    var u32 = function (a, v) { a.push(v & 255, (v >>> 8) & 255, (v >>> 16) & 255, (v >>> 24) & 255); };
    files.forEach(function (f) {
      var name = utf8(f.name), data = utf8(f.text), crc = crc32(data), h = [];
      u32(h, 0x04034b50); u16(h, 20); u16(h, 0); u16(h, 0); u16(h, DOS_TIME); u16(h, DOS_DATE);
      u32(h, crc); u32(h, data.length); u32(h, data.length); u16(h, name.length); u16(h, 0);
      var c = [];
      u32(c, 0x02014b50); u16(c, 20); u16(c, 20); u16(c, 0); u16(c, 0); u16(c, DOS_TIME); u16(c, DOS_DATE);
      u32(c, crc); u32(c, data.length); u32(c, data.length); u16(c, name.length); u16(c, 0); u16(c, 0); u16(c, 0); u16(c, 0); u32(c, 0); u32(c, offset);
      body.push(h, name, data); central.push(c, name);
      offset += h.length + name.length + data.length;
    });
    var size = central.reduce(function (n, a) { return n + a.length; }, 0), end = [];
    u32(end, 0x06054b50); u16(end, 0); u16(end, 0); u16(end, files.length); u16(end, files.length); u32(end, size); u32(end, offset); u16(end, 0);
    var parts = body.concat(central, [end]), total = parts.reduce(function (n, a) { return n + a.length; }, 0), out = new Uint8Array(total), at = 0;
    parts.forEach(function (a) { out.set(a, at); at += a.length; });
    return out;
  }

  /* build(book): the .xlsx file as bytes. Throws xlsx_empty (no sheet), xlsx_shape (a row longer or shorter than
   * its columns), xlsx_cell (a cell that is not text, a finite number or a date) or xlsx_format (a number format
   * outside FORMATS). */
  function build(book) {
    var sheets = (book && book.sheets) || [];
    if (!sheets.length) throw fail("xlsx_empty", "no table to export");
    var names = sheetNames(sheets.map(function (s) { return s.name; }));
    var files = [
      { name: "[Content_Types].xml", text: XML + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' +
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>' +
        '<Override PartName="/xl/workbook.xml" ContentType="' + CT + 'sheet.main+xml"/>' +
        sheets.map(function (s, i) { return '<Override PartName="/xl/worksheets/sheet' + (i + 1) + '.xml" ContentType="' + CT + 'worksheet+xml"/>'; }).join("") +
        '<Override PartName="/xl/styles.xml" ContentType="' + CT + 'styles+xml"/></Types>' },
      { name: "_rels/.rels", text: XML + '<Relationships xmlns="' + NS_PKG + '"><Relationship Id="rId1" Type="' + NS_REL + '/officeDocument" Target="xl/workbook.xml"/></Relationships>' },
      { name: "xl/workbook.xml", text: XML + '<workbook xmlns="' + NS_MAIN + '" xmlns:r="' + NS_REL + '"><bookViews><workbookView/></bookViews><sheets>' +
        names.map(function (n, i) { return '<sheet name="' + esc(n) + '" sheetId="' + (i + 1) + '" r:id="rId' + (i + 1) + '"/>'; }).join("") + "</sheets></workbook>" },
      { name: "xl/_rels/workbook.xml.rels", text: XML + '<Relationships xmlns="' + NS_PKG + '">' +
        sheets.map(function (s, i) { return '<Relationship Id="rId' + (i + 1) + '" Type="' + NS_REL + '/worksheet" Target="worksheets/sheet' + (i + 1) + '.xml"/>'; }).join("") +
        '<Relationship Id="rId' + (sheets.length + 1) + '" Type="' + NS_REL + '/styles" Target="styles.xml"/></Relationships>' },
      { name: "xl/styles.xml", text: stylesXml() }
    ];
    sheets.forEach(function (s, i) { files.push({ name: "xl/worksheets/sheet" + (i + 1) + ".xml", text: sheetXml(s) }); });
    return zip(files);
  }

  return { build: build, sheetNames: sheetNames };
});
