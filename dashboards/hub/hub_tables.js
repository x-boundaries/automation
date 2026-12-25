/* XB Performance Hub: sortable tables and the Export to Excel model (#292, owner 18 Dec 2026).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds this file
 * unchanged. The page reads each table cell's text as the screen shows it; this module says what value that text
 * holds, orders rows by it, and turns a table on screen into a sheet for XBHubXlsx.build (hub_xlsx.js).
 * tests/test_hub_tables.py runs it with Node.
 *
 * Values: numbers sort as numbers (S$, commas, +/-, the ▲/▼ glyph that carries the sign of a change, % as a
 * fraction, "pts"), dates as days (2026-11-02, 1 Oct 2026, a month as its first day: 2026-11, Nov 2026, a week
 * range by its first day), the rest as text in natural order (A2 before A10, case ignored). Blanks (n/a, no %,
 * none, Gap, empty) sort last both ways. Ties keep the page's own order, and pinned rows (totals) stay last.
 * A cell whose words are not one value (the running month "1 Dec 2026 to 18 Dec 2026") carries the value it
 * sorts by from the page (data-v, cellValue's sortAs) and exports as its words.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubTables = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var BLANK = { "": 1, "n/a": 1, "no %": 1, "(no %)": 1, "none": 1, "gap": 1, "no sales": 1, "no data": 1, "not in the data": 1, "-": 1, "\u2014": 1, "\u2013": 1 };
  var MONTHS = { jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6, jul: 7, aug: 8, sep: 9, sept: 9, oct: 10, nov: 11, dec: 12 };
  // One figure: optional sign or change arrow, optional S$, digits with commas, optional decimals, optional % or pts.
  var NUM = /^(\u25b2 ?|\u25bc ?)?([+-])?(S\$)?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(%| pts)?$/;

  function fail(code, msg) { var e = new Error(msg || code); e.code = code; return e; }
  var DAY_MS = 24 * 60 * 60 * 1000;
  function dayOf(y, m, d) {
    if (m < 1 || m > 12 || d < 1 || d > 31) return null;
    var t = Date.UTC(y, m - 1, d), back = new Date(t);
    return back.getUTCFullYear() === y && back.getUTCMonth() === m - 1 && back.getUTCDate() === d ? Math.round(t / DAY_MS) : null;
  }
  function num(tok) {
    var m = NUM.exec(tok);
    if (!m) return null;
    var dp = m[5] ? Math.min(m[5].length - 1, 2) : 0, v = parseFloat(m[4].replace(/,/g, "") + (m[5] || ""));
    if (m[2] === "-" || (m[1] && m[1].charAt(0) === "\u25bc")) v = -v;
    if (m[6] === "%") return { v: v / 100, fmt: "0" + (dp ? "." + new Array(dp + 1).join("0") : "") + "%" };
    return { v: v, fmt: "#,##0" + (dp ? "." + new Array(dp + 1).join("0") : "") };
  }
  function date(s) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s), d;
    if (m) return (d = dayOf(+m[1], +m[2], +m[3])) === null ? null : { v: d, fmt: "d mmm yyyy" };
    if ((m = /^(\d{1,2}) ([A-Za-z]{3,4}) (\d{4})$/.exec(s)) && MONTHS[m[2].toLowerCase()]) return (d = dayOf(+m[3], MONTHS[m[2].toLowerCase()], +m[1])) === null ? null : { v: d, fmt: "d mmm yyyy" };
    if ((m = /^(\d{4})-(\d{2})$/.exec(s))) return (d = dayOf(+m[1], +m[2], 1)) === null ? null : { v: d, fmt: "mmm yyyy" };
    if ((m = /^([A-Za-z]{3,4}) (\d{4})$/.exec(s)) && MONTHS[m[1].toLowerCase()]) return { v: dayOf(+m[2], MONTHS[m[1].toLowerCase()], 1), fmt: "mmm yyyy" };
    return null;
  }

  /* cellValue(text, sortAs): what one cell's text holds. Returns { kind: "num" | "date" | "text" | "blank", sort,
   * value, fmt, text }: sort is the key rows are ordered by (null for a blank), value what a sheet cell gets, fmt
   * its Excel number format (null: written as text). A change cell "+S$123.00 ▲ 12.0%" holds its first figure;
   * "99+" (weeks of cover capped) sorts as 100 and exports as its text; a week range sorts by its first day and
   * exports as its text.
   * sortAs (optional, the page's data-v) is the number or date a cell sorts by when its words are not one, such
   * as the running month "1 Dec 2026 to 18 Dec 2026" carrying "2026-12". The cell then takes its kind and sort
   * from sortAs, and exports typed only when its words read as the same value, else as its words. A sortAs that
   * is not a number or a date is refused (sort_value), so a page mistake fails loudly instead of sorting as text. */
  function cellValue(raw, sortAs) {
    if (sortAs != null && String(sortAs).trim() !== "") {
      var given = cellValue(sortAs), own = cellValue(raw);
      if (given.kind !== "num" && given.kind !== "date") throw fail("sort_value", "a cell's sort value is not a number or a date");
      var same = own.kind === given.kind && own.sort === given.sort && typeof own.value === "number";
      return { kind: given.kind, sort: given.sort, value: same ? own.value : own.text, fmt: same ? own.fmt : null, text: own.text };
    }
    var text = String(raw == null ? "" : raw).replace(/\s+/g, " ").trim();
    var out = function (kind, sort, value, fmt) { return { kind: kind, sort: sort, value: value, fmt: fmt, text: text }; };
    if (BLANK[text.toLowerCase()]) return out("blank", null, text, null);
    var n = num(text);
    if (n) return out("num", n.v, n.v, n.fmt);
    var pair = /^(\S+) (\u25b2|\u25bc) ?(\S+%)$/.exec(text);         // a money change with its arrow and %: the money first
    if (pair && (n = num(pair[1])) && num(pair[2] + " " + pair[3])) return out("num", n.v, n.v, n.fmt);
    if (text === "99+") return out("num", 100, text, null);
    var d = date(text);
    if (d) return out("date", d.v, d.v, d.fmt);
    var wk = /^(\d{4}-\d{2}-\d{2}) to (\d{4}-\d{2}-\d{2})$/.exec(text);
    if (wk && (d = date(wk[1])) && date(wk[2])) return out("date", d.v, text, null);
    return out("text", text, text, null);
  }

  /* columnKind(numHeader, cells): "num" when the column title is a number column (class n on the page), "date"
   * when every non-blank cell is a date, else "text" (so codes that look like numbers keep their leading zeros). */
  function columnKind(numHeader, cells) {
    if (numHeader) return "num";
    var seen = (cells || []).filter(function (c) { return c.kind !== "blank"; });
    return seen.length && seen.every(function (c) { return c.kind === "date"; }) ? "date" : "text";
  }

  // A cell's key in a column of this kind, or null when it sorts as a blank (text in a number column counts as one).
  function keyOf(c, kind) {
    if (!c || c.kind === "blank") return null;
    if (kind === "text") return c.text;
    return c.kind === kind ? c.sort : null;
  }
  function compareKeys(a, b, kind) {
    if (kind === "text") return a.localeCompare(b, "en-SG", { numeric: true, sensitivity: "base" });
    return a < b ? -1 : a > b ? 1 : 0;
  }

  /* sortOrder(cells, pinned, dir, kind): the new order of a table's rows as indexes. cells = cellValue() of each
   * row's cell in the sorted column; pinned[i] keeps row i at the bottom in its own order; dir 1 = ascending,
   * -1 = descending. Blanks go last both ways; equal keys keep the page's order. */
  function sortOrder(cells, pinned, dir, kind) {
    var rows = [], pins = [];
    cells.forEach(function (c, i) { (pinned && pinned[i] ? pins : rows).push({ i: i, k: keyOf(c, kind) }); });
    rows.sort(function (a, b) {
      if (a.k === null || b.k === null) return a.k === null && b.k === null ? a.i - b.i : a.k === null ? 1 : -1;
      return dir * compareKeys(a.k, b.k, kind) || a.i - b.i;
    });
    return rows.concat(pins).map(function (r) { return r.i; });
  }

  /* nextDir(current, col, kind): the first press on a figure column shows the biggest first, on a name or a date column
   * A or the earliest first (#292 row 130); each further press on the same title turns it round. */
  function nextDir(current, col, kind) { return current && current.col === col ? -current.dir : kind === "num" ? -1 : 1; }

  /* needsAll([{hidden, total}]): true when a table with a Total starts short. The Total covers the rows that do not
   * show too, so the file holds every row, whatever is showing; without a Total the file is what shows. */
  function needsAll(rows) {
    return rows.some(function (r) { return r.total; }) && rows.some(function (r) { return r.hidden; });
  }

  /* sheet({name, columns: [{label, num}], rows: [[text or {text, v}]]}): a table as it shows on screen, as typed
   * cells for XBHubXlsx.build. A cell is its words, or {text, v} when the page gives it a sort value (cellValue's
   * sortAs). A number column writes numbers with their format; a date column writes days; text stays text. A blank
   * keeps its words (n/a, Gap) as text; an empty cell is left empty.
   * marginNote (optional): what a reader of a margin must know. It goes under the table when the table shows a
   * margin or a profit (a column title or a row's first cell says so), and nowhere else. notes (optional): lines that always go under it.
   * title and sub (optional): a line and smaller lines over the table, for a figure that must not travel without them. */
  function showsMargin(cols, rows) {
    return cols.map(function (c) { return c.label; }).concat(rows.map(function (r) { return r[0] && typeof r[0] === "object" ? r[0].text : r[0]; }))
      .some(function (t) { return /\b(margins?|profits?|(before|after) fees)\b/i.test(String(t == null ? "" : t)); });
  }
  function sheet(spec) {
    var cols = spec.columns || [], rows = spec.rows || [];
    rows.forEach(function (r) { if (!Array.isArray(r) || r.length !== cols.length) throw fail("sheet_shape", "a row does not match the columns"); });
    var parsed = rows.map(function (r) {
      return r.map(function (c) { return c !== null && typeof c === "object" ? cellValue(c.text, c.v) : cellValue(c); });
    });
    var kinds = cols.map(function (c, j) { return columnKind(!!c.num, parsed.map(function (r) { return r[j]; })); });
    return Object.assign(spec.title ? { title: String(spec.title), sub: (spec.sub || []).map(String) } : {}, {
      name: String(spec.name || ""),
      notes: (spec.notes || []).map(String).concat(spec.marginNote && showsMargin(cols, rows) ? [String(spec.marginNote)] : []),
      columns: cols.map(function (c) { return { label: String(c.label == null ? "" : c.label) }; }),
      rows: parsed.map(function (r) {
        return r.map(function (c, j) {
          if (c.text === "") return null;
          if (c.kind === kinds[j] && c.fmt && typeof c.value === "number") return { t: c.kind === "date" ? "d" : "n", v: c.value, fmt: c.fmt };
          return { t: "s", v: c.text };
        });
      })
    });
  }

  /* fileName(parts): "XB Hub - <view> - <table> - <period>.xlsx" with the characters Windows refuses taken out; a
   * part already said in an earlier one (a table named like its view, a period in the table's title) is left out. */
  function fileName(parts) {
    var kept = [];
    (parts || []).forEach(function (p) {
      var s = String(p == null ? "" : p).replace(/[\\/:*?"<>|\u0000-\u001f]/g, " ").replace(/\s+/g, " ").trim();
      if (s && !kept.some(function (k) { return k.toLowerCase().indexOf(s.toLowerCase()) >= 0; })) kept.push(s);
    });
    var base = kept.join(" - ");
    return base.slice(0, 145).replace(/[ .]+$/, "") + ".xlsx";
  }

  return { cellValue: cellValue, columnKind: columnKind, sortOrder: sortOrder, nextDir: nextDir, needsAll: needsAll, sheet: sheet, fileName: fileName };
});
