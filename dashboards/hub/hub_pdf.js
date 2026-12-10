/* XB Performance Hub: the monthly report as a PDF file (#246 lane H3, "Download PDF").
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds this file
 * unchanged and hands the bytes to the artifact's `downloads` capability; tests/test_hub_report.py runs it with
 * Node over fake data.
 *
 * Input: a report view from XBHubMetrics.reportTables() or a frozen copy from XBHubMetrics.parseSnapshot()
 * (both have the same shape: title, unit, status, tables, notes). Every figure is already a display string,
 * so the PDF prints exactly the strings the screen and the email copy show; it formats nothing itself.
 *
 * The file is a plain PDF 1.4 with the two built-in fonts Helvetica and Helvetica-Bold (no font is embedded,
 * no outside library is loaded) and uncompressed page streams, so a test can read every string back.
 * Text uses WinAnsi encoding: a character outside it (for example Chinese) prints as "?", and the file says
 * so in its notes. Widths come from the fonts' standard metrics, so numbers line up on the right.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubPdf = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // Standard Adobe font metrics (1/1000 em) for the printable ASCII characters 32-126.
  var W_REG = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556,
    278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722,
    667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556,
    333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584];
  var W_BOLD = [278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556,
    333, 333, 584, 584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778, 667, 778, 722, 667, 611, 722,
    667, 944, 667, 667, 611, 333, 278, 333, 584, 556, 333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611, 611, 611,
    389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584];
  // WinAnsi bytes 128-159 for the Unicode characters that have one.
  var WIN = { 0x20ac: 0x80, 0x201a: 0x82, 0x0192: 0x83, 0x201e: 0x84, 0x2026: 0x85, 0x2020: 0x86, 0x2021: 0x87, 0x02c6: 0x88, 0x2030: 0x89,
    0x0160: 0x8a, 0x2039: 0x8b, 0x0152: 0x8c, 0x017d: 0x8e, 0x2018: 0x91, 0x2019: 0x92, 0x201c: 0x93, 0x201d: 0x94, 0x2022: 0x95, 0x2013: 0x96,
    0x2014: 0x97, 0x02dc: 0x98, 0x2122: 0x99, 0x0161: 0x9a, 0x203a: 0x9b, 0x0153: 0x9c, 0x017e: 0x9e, 0x0178: 0x9f };
  var WIN_W = { 0x80: 556, 0x82: 222, 0x84: 333, 0x85: 1000, 0x91: 222, 0x92: 222, 0x93: 333, 0x94: 333, 0x95: 350, 0x96: 556, 0x97: 1000, 0xb7: 278, 0xa0: 278 };

  var PAGE = { w: 595.28, h: 841.89, left: 42, right: 42, top: 48, bottom: 52 };
  // Brand guide colours as PDF RGB (0-1): ink #1c1d1d, muted #6b6661, line-strong #8c867d (rules that must be seen).
  var INK = "0.11 0.11 0.11", GREY = "0.42 0.40 0.38", LINE = "0.55 0.53 0.49";

  function str(v) { return v === null || v === undefined ? "" : String(v); }

  // Text -> WinAnsi byte codes; characters outside it become "?" and are counted.
  function encode(text, seen) {
    var out = [], s = str(text);
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      if (c >= 0xd800 && c <= 0xdbff && i + 1 < s.length) { i++; c = 0x10000; }
      if (c === 9 || c === 10 || c === 13) c = 32;
      var b = c >= 32 && c <= 126 ? c : c >= 0xa0 && c <= 0xff ? c : WIN[c];
      if (b === undefined) { b = 63; if (seen) seen.replaced++; }
      out.push(b);
    }
    return out;
  }
  function widthOf(text, bold, size) {
    var t = bold ? W_BOLD : W_REG;
    return encode(text, null).reduce(function (n, b) { return n + (b >= 32 && b <= 126 ? t[b - 32] : WIN_W[b] || 556); }, 0) * size / 1000;
  }
  // A PDF literal string: ( ) and \ escaped, bytes over 126 as octal, so the file stays plain ASCII.
  function pdfString(text, seen) {
    return "(" + encode(text, seen).map(function (b) {
      if (b === 40 || b === 41 || b === 92) return "\\" + String.fromCharCode(b);
      if (b > 126) return "\\" + ("00" + b.toString(8)).slice(-3);
      return String.fromCharCode(b);
    }).join("") + ")";
  }
  function n2(v) { return (Math.round(v * 100) / 100).toString(); }
  // Words wrapped to a width; a word wider than the line is cut.
  function wrap(text, bold, size, maxW) {
    var words = str(text).split(/\s+/).filter(Boolean), lines = [], cur = "";
    words.forEach(function (w) {
      while (widthOf(w, bold, size) > maxW && w.length > 1) {
        var k = w.length;
        while (k > 1 && widthOf(w.slice(0, k), bold, size) > maxW) k--;
        if (cur) { lines.push(cur); cur = ""; }
        lines.push(w.slice(0, k));
        w = w.slice(k);
      }
      var next = cur ? cur + " " + w : w;
      if (cur && widthOf(next, bold, size) > maxW) { lines.push(cur); cur = w; } else cur = next;
    });
    if (cur) lines.push(cur);
    return lines.length ? lines : [""];
  }
  var NUMERIC = /^(-?[\d,]+(\.\d+)?%?|n\/a)$/;

  /* reportPdf(view, opts) -> { bytes: Uint8Array, pages, replaced }.
   * opts: { heading: "As sent 11 Dec 2026, 10:15" or "Current figures ...", changes: [lines], made: footer text }. */
  function reportPdf(view, opts) {
    opts = opts || {};
    if (!view || !Array.isArray(view.tables)) throw new Error("report_missing");
    var seen = { replaced: 0 }, pages = [], ops = null, y = 0;
    var cw = PAGE.w - PAGE.left - PAGE.right;
    function newPage() { ops = []; pages.push(ops); y = PAGE.h - PAGE.top; }
    function text(x, yy, s, bold, size, grey) {
      ops.push("BT " + (grey ? GREY : INK) + " rg /" + (bold ? "F2" : "F1") + " " + size + " Tf 1 0 0 1 " + n2(x) + " " + n2(yy) + " Tm " + pdfString(s, seen) + " Tj ET");
    }
    function rule(x1, x2, yy, wgt) { ops.push((wgt || 0.5) + " w " + LINE + " RG " + n2(x1) + " " + n2(yy) + " m " + n2(x2) + " " + n2(yy) + " l S"); }
    function room(h) { if (y - h < PAGE.bottom) newPage(); }
    function para(s, bold, size, grey, gap) {
      wrap(s, bold, size, cw).forEach(function (ln) { room(size + 3); y -= size + 3; text(PAGE.left, y, ln, bold, size, grey); });
      y -= gap || 0;
    }
    newPage();
    y -= 4;
    text(PAGE.left, y - 12, view.title, true, 17, false);
    y -= 22;
    para([view.unit].concat(opts.heading ? [opts.heading] : []).join(" · "), false, 9, true, 0);
    para(view.status.map(function (s) { return s.platform + ": " + s.text; }).join("   |   "), false, 9, true, 8);
    if (opts.changes && opts.changes.length) {
      para("Changed since the report was saved:", true, 9.5, false, 0);
      opts.changes.forEach(function (c) { para("- " + c, false, 9, false, 0); });
      y -= 6;
    }
    view.tables.forEach(function (t) {
      room(48);
      y -= 10;
      para(t.title, true, 11.5, false, 2);
      if (t.note) para(t.note, false, 8.5, true, 2);
      if (t.text) para(t.text, false, 9, false, 2);
      if (t.rows.length) drawTable(t);
      (t.how || []).forEach(function (h) { para("How this is worked out: " + h, true, 7, false, 1); });
    });
    if (view.notes && view.notes.length) { y -= 8; view.notes.forEach(function (n) { para(n, false, 7.5, true, 0); }); }
    if (seen.replaced) { y -= 4; para("Some characters (for example Chinese) cannot be shown in this PDF and print as \"?\". The Hub page shows them in full.", false, 7.5, true, 0); }

    function drawTable(t) {
      var ncol = t.columns.length, size = 9, rowH = 14;
      var numeric = t.columns.map(function (c, j) { return j > 0 && t.rows.every(function (r) { return NUMERIC.test(str(r.cells[j - 1])); }); });
      var widths = t.columns.map(function (c, j) {
        if (!j || !numeric[j]) return 0;
        return Math.max(56, widthOf(c, true, 8) + 10, Math.max.apply(null, t.rows.map(function (r) { return widthOf(r.cells[j - 1], true, size) + 12; })));
      });
      var fixed = widths.reduce(function (n, v) { return n + v; }, 0), free = t.columns.filter(function (c, j) { return !j || !numeric[j]; }).length;
      var share = Math.max(80, (cw - fixed) / free);
      widths = widths.map(function (v, j) { return !j || !numeric[j] ? share : v; });
      var xs = [];
      widths.reduce(function (x, v, j) { xs[j] = x; return x + v; }, PAGE.left);
      function head() {
        room(rowH + 4);
        y -= rowH;
        t.columns.forEach(function (c, j) {
          var w = widthOf(c, true, 8);
          text(numeric[j] ? xs[j] + widths[j] - 4 - w : xs[j] + (j ? 4 : 0), y + 4, c, true, 8, true);
        });
        rule(PAGE.left, PAGE.left + cw, y, 0.8);
      }
      head();
      t.rows.forEach(function (r) {
        var cells = [r.label].concat(r.cells), lines = cells.map(function (c, j) { return numeric[j] ? [str(c)] : wrap(c, r.total, size, widths[j] - (j ? 8 : 4)); });
        var h = Math.max.apply(null, lines.map(function (l) { return l.length; })) * (size + 3) + 5;
        if (y - h < PAGE.bottom) { newPage(); head(); }
        if (r.total) rule(PAGE.left, PAGE.left + cw, y, 0.9);
        lines.forEach(function (ls, j) {
          ls.forEach(function (ln, k) {
            var yy = y - (k + 1) * (size + 3) + 1;
            if (numeric[j]) text(xs[j] + widths[j] - 4 - widthOf(ln, r.total, size), yy, ln, r.total, size, false);
            else text(xs[j] + (j ? 4 : 0), yy, ln, r.total, size, false);
          });
        });
        y -= h;
        rule(PAGE.left, PAGE.left + cw, y, 0.3);
      });
      y -= 4;
    }

    // Footer on every page, then the file: catalog, pages, two fonts, then a page and its stream per page.
    var made = str(opts.made);
    pages.forEach(function (p, i) {
      ops = p;
      var f = (made ? made + "   ·   " : "") + "Page " + (i + 1) + " of " + pages.length;
      text(PAGE.left, 28, f, false, 7, true);
    });
    var objs = [], kids = [], first = 5;
    pages.forEach(function (p, i) { kids.push((first + i * 2) + " 0 R"); });
    objs[1] = "<< /Type /Catalog /Pages 2 0 R >>";
    objs[2] = "<< /Type /Pages /Kids [" + kids.join(" ") + "] /Count " + pages.length + " >>";
    objs[3] = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>";
    objs[4] = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>";
    pages.forEach(function (p, i) {
      var stream = p.join("\n") + "\n", pn = first + i * 2;
      objs[pn] = "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 " + PAGE.w + " " + PAGE.h + "] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents " + (pn + 1) + " 0 R >>";
      objs[pn + 1] = "<< /Length " + stream.length + " >>\nstream\n" + stream + "endstream";
    });
    var info = objs.length;
    objs[info] = "<< /Title " + pdfString(view.title, null) + " /Producer (XB Performance Hub) >>";
    var out = "%PDF-1.4\n", offsets = [];
    for (var k = 1; k < objs.length; k++) { offsets[k] = out.length; out += k + " 0 obj\n" + objs[k] + "\nendobj\n"; }
    var xref = out.length;
    out += "xref\n0 " + objs.length + "\n0000000000 65535 f \n";
    for (var m = 1; m < objs.length; m++) out += ("0000000000" + offsets[m]).slice(-10) + " 00000 n \n";
    out += "trailer\n<< /Size " + objs.length + " /Root 1 0 R /Info " + info + " 0 R >>\nstartxref\n" + xref + "\n%%EOF\n";
    var bytes = new Uint8Array(out.length);
    for (var q = 0; q < out.length; q++) bytes[q] = out.charCodeAt(q);
    return { bytes: bytes, pages: pages.length, replaced: seen.replaced };
  }

  return { reportPdf: reportPdf, widthOf: widthOf, wrap: wrap, encode: encode };
});
