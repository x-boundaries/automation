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
  // Colours from the private XB brand guide (Drive) as PDF RGB (0-1). Change them there first.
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
  var NUMERIC = /^(-?[\d,]+(\.\d+)?%?|n\/a|-|not in yet)$/;     // as XBHubMetrics.isFigure

  /* reportPdf(view, opts) -> { bytes: Uint8Array, pages, replaced }.
   * opts: { heading: "AutoCount sales as of ...", made: footer text }. Page 1 opens with the navy band; a later page
   * has a one-line header. A table stays on one page when it fits; a longer one repeats its column titles. How each
   * figure is worked out comes last, so the tables are read first. */
  var NAVY = "0.059 0.118 0.239", WHITE = "1 1 1", ONNAVY = "0.788 0.824 0.890", DIM = "0.949 0.949 0.949", SAND = "0.965 0.957 0.933", SOFTLINE = "0.890 0.875 0.824";
  var GOOD = "0.122 0.318 0.247", GOODSOFT = "0.894 0.937 0.914", WARN = "0.541 0.325 0", WARNSOFT = "0.984 0.941 0.863";
  function reportPdf(view, opts) {
    opts = opts || {};
    if (!view || !Array.isArray(view.tables)) throw new Error("report_missing");
    var seen = { replaced: 0 }, pages = [], ops = null, y = 0;
    var cw = PAGE.w - PAGE.left - PAGE.right, ROW = 15, SIZE = 9, SAYS = 7.5;
    function text(x, yy, s, bold, size, grey) { ink(x, yy, s, bold, size, grey ? GREY : INK); }
    function ink(x, yy, s, bold, size, colour) {
      ops.push("BT " + colour + " rg /" + (bold ? "F2" : "F1") + " " + size + " Tf 1 0 0 1 " + n2(x) + " " + n2(yy) + " Tm " + pdfString(s, seen) + " Tj ET");
    }
    function fill(x, yy, w, h, colour) { ops.push(colour + " rg " + n2(x) + " " + n2(yy) + " " + n2(w) + " " + n2(h) + " re f"); }
    function rule(yy, wgt, colour) { ops.push(wgt + " w " + colour + " RG " + n2(PAGE.left) + " " + n2(yy) + " m " + n2(PAGE.left + cw) + " " + n2(yy) + " l S"); }
    function newPage() {
      ops = []; pages.push(ops); y = PAGE.h - PAGE.top;
      if (pages.length === 1) return;
      text(PAGE.left, y + 8, view.title, true, 8, true);
      var w = widthOf("X-BOUNDARIES", false, 8);
      text(PAGE.left + cw - w, y + 8, "X-BOUNDARIES", false, 8, true);
      rule(y + 2, 0.6, LINE); y -= 6;
    }
    function room(h) { if (y - h < PAGE.bottom) newPage(); }
    function para(s, bold, size, grey, gap) {
      wrap(s, bold, size, cw).forEach(function (ln) { room(size + 3.5); y -= size + 3.5; text(PAGE.left, y, ln, bold, size, grey); });
      y -= gap || 0;
    }
    newPage();
    var subs = wrap([view.unit].concat(opts.heading ? [opts.heading] : []).join(" · "), false, 9, cw - 32), top = view.answer ? 20 : 0, band = 52 + top + subs.length * 13;
    fill(PAGE.left, y - band, cw, band, NAVY);
    ink(PAGE.left + 16, y - 20, "X-BOUNDARIES · MARKETPLACES", false, 8, ONNAVY);
    ink(PAGE.left + 16, y - 41, view.title, true, 18, WHITE);
    if (top) ink(PAGE.left + 16, y - 60, view.answer, true, 13, WHITE);
    subs.forEach(function (ln, i) { ink(PAGE.left + 16, y - 57 - top - i * 13, ln, false, 9, ONNAVY); });
    y -= band + 8;
    var badge = Math.max.apply(null, view.status.map(function (s) { return widthOf(s.state === "final" ? "FINAL" : "PROVISIONAL", true, 7.5); }).concat([0])) + 18;
    view.status.forEach(function (s) {
      var final = s.state === "final", word = final ? "FINAL" : "PROVISIONAL", w = widthOf(word, true, 7.5) + 10;
      var lines = wrap(s.platform + (final ? ", " : ": ") + str(s.text).replace(/^(Final|Provisional):?\s*/, ""), false, 9, cw - badge);
      y -= 14;
      fill(PAGE.left, y - 3.5, w, 13, final ? GOODSOFT : WARNSOFT);
      ink(PAGE.left + 5, y, word, true, 7.5, final ? GOOD : WARN);
      lines.forEach(function (ln, i) { if (i) y -= 12; text(PAGE.left + badge, y, ln, false, 9, false); });
      y -= 3;
    });
    view.tables.forEach(function (t) {
      var T = t.rows.length ? measure(t) : null, head = 32 + (t.note ? wrap(t.note, false, 8.5, cw).length * 12 : 0) + (t.text ? wrap(t.text, false, 9, cw).length * 12.5 : 0);
      var all = head + (T ? T.head + T.heights.reduce(function (n, v) { return n + v; }, 0) : 0), page = PAGE.h - PAGE.top - PAGE.bottom - 10;
      room(all <= page ? all : head + (T ? T.head + ROW * 3 : 0));
      y -= 10;
      para(t.title, true, 12, false, 3);
      if (t.note) para(t.note, false, 8.5, true, 3);
      if (T) y -= 3;
      if (t.text) para(t.text, false, 9, false, 2);
      if (T) drawTable(t, T);
    });
    var hows = view.tables.filter(function (t) { return (t.how || []).length; });
    if (hows.length || (view.notes || []).length) {
      room(80); y -= 12;
      para("How the figures are worked out", true, 12, false, 4);
      (view.notes || []).forEach(function (n) { para(n, false, 8, false, 1); });
      hows.forEach(function (t) {
        room(30); y -= 4;
        para(t.title, true, 8.5, false, 0);
        t.how.forEach(function (h) { para(str(h).split(" Here: ")[0], false, 8, true, 1.5); });
      });
    }
    if (hows.length) { y -= 4; para("The sums behind each figure are in the Hub and in its Excel file.", false, 8, true, 0); }
    if (seen.replaced) { y -= 4; para("Some characters (for example Chinese) cannot be shown in this PDF and print as \"?\". The Hub page shows them in full.", false, 7.5, true, 0); }

    // Number columns share one width, so a table reads as a grid; the first column takes the rest.
    function measure(t) {
      var numeric = t.columns.map(function (c, j) { return j > 0 && t.rows.every(function (r) { return NUMERIC.test(str(r.cells[j - 1])); }); });
      var need = 64;
      t.columns.forEach(function (c, j) { if (numeric[j]) need = Math.max(need, widthOf(c, true, 8) + 12, Math.max.apply(null, t.rows.map(function (r) { return widthOf(r.cells[j - 1], true, SIZE) + 14; }))); });
      var count = numeric.filter(Boolean).length, free = t.columns.length - count, num = Math.min(need, (cw - 120 * free) / Math.max(count, 1));
      var widths = numeric.map(function (n) { return n ? num : (cw - num * count) / free; }), xs = [];
      widths.reduce(function (x, v, j) { xs[j] = x; return x + v; }, PAGE.left);
      var titles = t.columns.map(function (c, j) { return wrap(c, true, 8, widths[j] - 10); });
      var lines = t.rows.map(function (r) { return [r.label].concat(r.cells).map(function (c, j) { return numeric[j] ? [str(c)] : wrap(c, r.total, SIZE, widths[j] - 10); }); });
      var says = t.rows.map(function (r) { return r.says ? wrap(r.says, false, SAYS, widths[0] - 10) : []; });
      var most = function (ls) { return Math.max.apply(null, ls.map(function (l) { return l.length; })); };
      return { numeric: numeric, widths: widths, xs: xs, titles: titles, head: most(titles) * 10 + 8, lines: lines, says: says, heights: lines.map(function (l, i) { return ROW + Math.max((most(l) - 1) * 12, (l[0].length - 1) * 12 + says[i].length * 9.5); }) };
    }
    function drawTable(t, T) {
      function put(ls, j, top, step, bold, size) {
        ls.forEach(function (ln, k) {
          var x = T.numeric[j] ? T.xs[j] + T.widths[j] - 5 - widthOf(ln, bold, size) : T.xs[j] + 5;
          text(x, top - step * k, ln, bold, size, false);
        });
      }
      function head() {
        fill(PAGE.left, y - T.head, cw, T.head, DIM);
        T.titles.forEach(function (ls, j) { put(ls, j, y - T.head + 5 + (ls.length - 1) * 10, 10, true, 8); });
        y -= T.head; rule(y, 0.8, LINE);
      }
      head();
      t.rows.forEach(function (r, i) {
        var h = T.heights[i];
        if (y - h < PAGE.bottom) { newPage(); head(); }
        if (r.total) { fill(PAGE.left, y - h, cw, h, SAND); rule(y, 0.8, LINE); }
        T.lines[i].forEach(function (ls, j) { put(ls, j, y - 10.5, 12, r.total, SIZE); });
        T.says[i].forEach(function (ln, k) { text(PAGE.left + 5, y - 10.5 - (T.lines[i][0].length - 1) * 12 - (k + 1) * 9.5, ln, false, SAYS, true); });     // what the cost is, under its name
        y -= h; rule(y, 0.4, SOFTLINE);
      });
      y -= 6;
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
