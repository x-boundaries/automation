/* XB Performance Hub: the Marketplace report's one layout for screen, email, PDF and Excel, and what changed between
 * two versions in plain words (#292 row 85).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_brands.js and hub_report_sum.js. tests/test_hub_report.py runs it
 * with Node on made-up data. Pure: no DOM, no network, no clock. Every figure comes in as a display string from
 * XBHubMetrics.reportTables() and hub_report_sum.js; nothing here works one out, so all four outputs show the same strings.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = node ? factory(require("./hub_metrics.js"), require("./hub_report_sum.js"), require("./hub_brands.js")) : factory(root.XBHubMetrics, root.XBReportSum, root.XBHubBrands);
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBReportOut = api;
})(typeof self !== "undefined" ? self : this, function (HM, RS, HB) {
  "use strict";
  // Colours and fonts from the private XB brand guide (Drive). Change them there first.
  var C = { ink: "#1c1d1d", muted: "#6b6661", dim: "#f2f2f2", sand: "#f6f4ee", line: "#e3dfd2", strong: "#8c867d", navy: "#0f1e3d", onNavy: "#ffffff", onNavyMuted: "#c9d2e3",
    good: "#1f513f", goodSoft: "#e4efe9", warn: "#8a5300", warnSoft: "#fbf0dc" };
  var ORDER = ["summary", "expenses", "marketing", "brands", "items", "pace"];
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function titleOf(t) {
    if (t.key === "brands" || t.key === "items") return "Top " + t.rows.length + " " + t.key + " by profit after fees";
    return t.title.replace(/^\d+\. /, "");
  }
  // Nothing was supplied to show: the page keeps its line, a file or an email leaves the table out. Of marketing its line then goes to the notes.
  function idle(t) {
    if (t.key === "marketing") return !t.rows.length;
    return t.key === "pace" && t.rows.every(function (r) { return r.cells.every(function (c) { return HM.noTarget(c); }); });
  }
  /* layout(view, forFile): the report in reading order, the answer first: sum (hub_report_sum.js) and the tables of the lines behind it,
   * where a cost is a plain figure and money back a minus. forFile: the sum as tables too, for the outputs that draw no boxes.
   * days: "1 to 29 Dec" of a month that still runs, for the title.
   * faults: the sentences of the report's own note on what is missing in its figures, a kept version's as well as today's: they come out of
   * the notes, to stand at the top (on the screen under the state, in a file under its first title).
   * states: how far the marketing costs and each platform are, for the top: [{ final, name, text }].
   * A kept version without the tables of the sum keeps the tables it has. */
  function layout(view, forFile, days) {
    var sum = RS.of(view), laid = plain(sum ? Object.assign({}, view, { tables: view.tables.map(function (t) { return t.key === "expenses" || t.key === "marketing" ? lines(t) : t; }) }) : view, forFile);
    laid.states = (sum ? [RS.state(sum)] : []).concat(view.status.map(function (s) { return { final: s.state === "final", name: s.state === "final" ? "Final" : "Provisional", text: statusLine(s), platform: s.platform }; }));
    laid.faults = [];
    if (!sum) return laid;
    var all = sum.names, cols = function (first) { return [first].concat(all.slice(0, -1), ["Total"]); }, row = function (id, label, cells, total) { return { id: id, label: label, cells: cells, total: !!total }; };
    var basis = String(rowTable(view, "summary").note || "");
    laid.faults = HB.faultsIn(basis);
    laid.faults.forEach(function (t) { basis = basis.replace(t, function () { return ""; }).replace(/  +/g, " ").trim(); });
    basis = basis.replace(/^S\$ ex-GST\. Margins and expenses are % of sales\. ?/, "").replace(/^Before ads/, RS.AFTER.split(",")[0] + ", as in the top lists, is before ads");
    var before = { key: "before", title: "Profit before fees", columns: cols("Figure"), how: [], rows: [row("sales", "Sales", sum.sales), row("cost", "Cost of the goods", sum.cost), row("total", "Profit before fees", sum.before.cells, true)] };
    var tables = laid.tables.filter(function (t) { return t.key !== "summary"; });
    if (forFile) {
      var two = function (id, label, l, total) { return [row(id, label, l.cells, total), row(id + "_pct", label + ", % of sales", l.pct, total)]; }, end = two("end", RS.END, sum.end, sum.done), after = two("after", RS.AFTER, sum.after, !sum.done);
      var rest = two("before", "Profit before fees", sum.before).concat(two("fees", "less platform fees", sum.fees), two("spend", "less marketing", sum.spend));
      var parts = RS.hundred(sum);
      tables.unshift({ key: "summary", title: sum.main.name, note: ["S$ without GST."].concat(laid.faults).join(" "), columns: cols("Figure"), rows: sum.done ? end.concat(rest, after) : after.concat(rest, end), how: rowTable(view, "summary").how.map(worded) });
      if (parts.every(function (p) { return p.v !== null; })) tables.splice(1, 0, { key: "hundred", title: "Where S$100 of sales goes", columns: [""].concat(parts.map(function (p) { return p.name; })), rows: [row("hundred", "Of S$100", parts.map(function (p) { return p.text; }))], how: [] });
    }
    tables.splice(tables.findIndex(function (t) { return t.key === "expenses"; }), 0, before);
    return Object.assign({}, laid, { sum: sum, how: [].concat.apply([], ["summary", "expenses", "marketing"].map(function (k) { return ((rowTable(view, k) || {}).how || []).map(worded); })), title: HM.monthLabel(view.month) + (days ? " (" + days + ")" : "") + ": " + low(sum.main.name), answer: RS.money(last(sum.main.line.cells)) + ", " + last(sum.main.line.pct) + " of S$" + last(sum.sales) + " sales",
      unit: "S$ without GST", tables: tables, notes: laid.notes.map(wordedNote).concat(basis ? [basis] : []) });
  }
  /* worded(how): how a figure of the sum is worked out, in the words and signs of the tables here: the report's own words name a table of expenses
   * where a cost is a minus. Only the words and the signs of the fees change, no figure. */
  function worded(how) {
    var at = how.indexOf(" Here: "), rule = at < 0 ? how : how.slice(0, at), sums = at < 0 ? "" : how.slice(at), A = "[\\d,]+\\.\\d\\d";
    // A sum writes a figure below nothing as (-4.50), its result as -4.50.
    var turned = function (n, inSum) { return n === "0.00" ? n : n.charAt(0) === "-" ? n.slice(1) : inSum ? "(-" + n + ")" : "-" + n; };
    if (/^(Total expenses|Each fee line's Total) = /.test(rule)) {
      sums = sums.replace(new RegExp("(= )?(?:\\((-" + A + ")\\)|(-?" + A + "))", "g"), function (all, is, less, n) { return (is || "") + turned(less || n, !is); });
    }
    if (/^Profit after fees = /.test(rule)) sums = sums.replace(new RegExp(" \\+ (?:\\((-" + A + ")\\)|(" + A + "))", "g"), function (all, less, n) { return " - " + turned(less || n, true); });
    return rule.replace("Total expenses = the fee lines above added together", "Platform fees together = the lines of the table added together").replace("Total expenses = the fee lines in the expense table; a cost is a minus, money back is a plus", "Platform fees together = the lines of the table Platform fees; a cost is a plain figure, money back is a minus")
      .replace("Expenses as % of sales = total expenses (as a positive cost) / sales", "Platform fees, % of sales = platform fees together / sales").replace("Profit after fees = profit before fees + total expenses", "Profit after fees = profit before fees - platform fees together")
      .replace("Whole month = ", "Total = ") + sums.replace(/([:;] )whole month /g, "$1total ").replace(/([:;] )(Whole month|whole month)( margin)? /g, "$1total$3 ");
  }
  function wordedNote(n) { return n.replace("so reversed fees on returns appear as positive amounts", "so fees that came back with a return are a minus here"); }
  function low(s) { return s.charAt(0).toLowerCase() + s.slice(1); }
  function last(a) { return a[a.length - 1]; }
  function rowTable(view, key) { return view.tables.filter(function (t) { return t.key === key; })[0]; }
  // The lines of the fees and of the marketing costs, as they are taken off. What follows from them stands in the sum.
  function lines(t) {
    if (!t.rows.length) return Object.assign({}, t, { title: "Marketing" });
    var fees = t.key === "expenses", total = fees ? "total" : "spend", rows = t.rows.filter(function (r) { return !/^(profit|margin)_after_/.test(r.id); });
    return Object.assign({}, t, { how: t.how.map(worded), title: fees ? "Platform fees" : "Marketing", columns: [t.columns[0]].concat(t.columns.slice(1, -1), ["Total"]),
      note: ((fees ? "" : t.note.replace(" A minus is a cost.", "")) + (rows.some(function (r) { return r.says && r.cells.some(function (c) { return RS.cents(c) > 0; }); }) ? " A minus is money back." : "")).trim(),
      rows: rows.map(function (r) { return Object.assign({}, r, { cells: r.cells.map(RS.turn), total: r.id === total }, r.id === total ? { label: (fees ? "Platform fees" : "Marketing") + " together" } : { back: RS.cents(last(r.cells)) > 0 }); }) });
  }
  function plain(view, forFile) {
    var known = view.tables.filter(function (t) { return ORDER.indexOf(t.key) >= 0; }).sort(function (a, b) { return ORDER.indexOf(a.key) - ORDER.indexOf(b.key); });
    var rest = view.tables.filter(function (t) { return ORDER.indexOf(t.key) < 0; }), notes = view.notes.slice();
    var tables = known.concat(rest).filter(function (t) { return !forFile || !idle(t); }).map(function (t) {
      var o = Object.assign({}, t, { title: titleOf(t) });
      if (t.key === "brands" || t.key === "items") o.note = String(t.note || "").replace(/^.*?highest profit after fees\.\s*/, "");
      if (t.key === "summary") o.columns = ["Figure"].concat(t.columns.slice(1));
      return o;
    });
    if (forFile) known.forEach(function (t) { if (t.key === "marketing" && idle(t)) notes.push(t.text); });
    return Object.assign({}, view, { tables: tables, notes: notes });
  }
  // What two lines are called on the page now.
  var NOW = { "Total expenses (net)": "Platform fees together", "Expenses as % of sales": "Platform fees, % of sales" };
  function rowsOf(view, key) { var t = view.tables.filter(function (x) { return x.key === key; })[0]; return t ? t.rows : []; }
  // The same code or name written another way: only capitals, spaces and signs differ.
  function sameName(a, b) { var plain = function (s) { return s.toLowerCase().replace(/[^\p{L}\p{N}]/gu, ""); }; return plain(a) !== "" && plain(a) === plain(b); }
  /* changes(old, now) -> { same, namesOnly, main: [lines], more: [lines] }. A row that left and one that came with
   * the very same figures and the same letters in its code or name is one row written another way. With other letters it
   * is another item or brand, also when the figures happen to be equal. */
  function changes(old, now) {
    var d = HM.reportDiff(old, now), main = [], more = [], names = [], gone = d.removedRows.slice(), came = [];
    d.addedRows.forEach(function (a) {
      var cells = JSON.stringify(rowsOf(now, a.table).filter(function (r) { return r.id === a.id; })[0].cells);
      var k = gone.findIndex(function (g) { return g.table === a.table && sameName(g.id, a.id) && JSON.stringify(rowsOf(old, g.table).filter(function (r) { return r.id === g.id; })[0].cells) === cells; });
      if (k < 0) { came.push(a); return; }
      names.push(gone[k].label + " is now " + a.label); gone.splice(k, 1);
    });
    var last = {};
    rowsOf(now, "summary").forEach(function (r) { last[r.id] = d.cells.some(function (c) { return c.table === "summary" && c.id === r.id && c.column === "Whole month"; }); });
    d.cells.forEach(function (c) {
      var said = " changed from " + (c.sent || "blank") + " to " + (c.now || "blank") + ".";
      var name = NOW[c.label] || c.label;
      if (c.table !== "summary") more.push((c.table === "expenses" ? "Platform fees" : titleOf({ key: "", title: c.title, rows: [] })) + ", " + name + ", " + (c.column === "Whole month" ? "Total" : c.column) + said);
      else if (c.column === "Whole month") main.push(name + said);
      else (last[c.id] ? more : main).push(name + ", " + c.column + "," + said);
    });
    function list(x) { return x === "items" ? "the top items" : x === "brands" ? "the top brands" : "the list"; }
    came.forEach(function (r) { more.push(r.label + " came into " + list(r.table) + "."); });
    gone.forEach(function (r) { more.push(r.label + " left " + list(r.table) + "."); });
    d.tables.forEach(function (t) {
      if (t.change === "came in" || t.change === "went out") main.push(t.change === "came in" ? "The marketing costs are in the report now." : "The marketing costs are no longer in the report.");
      else more.push(t.title.replace(/^\d+\. /, "") + " changed.");
    });
    var figures = main.length + more.length > 0;
    if (names.length) main.push((names.length === 1 ? "One name is written another way: " : names.length + " names are written another way: ") + names.join(", ") + "." + (figures ? "" : " No figure changed."));
    return { same: !figures && !names.length, namesOnly: !figures && names.length > 0, main: main, more: more };
  }

  // ---- Email: Arial, inline styles and table cells only, because Gmail drops anything else on paste.
  var F = "font-family:Arial,Helvetica,sans-serif;";
  function badge(final, name) {
    return '<span style="' + F + "font-size:11px;font-weight:bold;color:" + (final ? C.good : C.warn) + ";background-color:" + (final ? C.goodSoft : C.warnSoft) + ';padding:2px 6px;">' + esc(name.toUpperCase()) + "</span>";
  }
  function plainStatus(text) { return String(text).replace(/^(Final|Provisional):?\s*/, ""); }
  // "Shopee, since 10 Dec 2026" when final, "Lazada: <why not yet>" when not.
  function statusLine(s) { var rest = plainStatus(s.text); return s.platform + (rest ? (s.state === "final" ? ", " : ": ") + rest : ""); }
  function numeric(t) { return t.columns.map(function (c, j) { return j > 0 && t.rows.length > 0 && t.rows.every(function (r) { return HM.isFigure(r.cells[j - 1]); }); }); }
  /* email(view, { heading }): view from layout(view, true) -> { html, plain }. */
  function email(view, opts) {
    var h = [], p = [], T = '<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="border-collapse:collapse;width:100%;">';
    h.push('<div style="' + F + "max-width:640px;font-size:13px;line-height:1.45;color:" + C.ink + ';">' + T + '<tr><td bgcolor="' + C.navy + '" style="background-color:' + C.navy + ';padding:14px 16px;">' +
      '<div style="' + F + "font-size:11px;letter-spacing:1px;color:" + C.onNavyMuted + ';">X-BOUNDARIES &middot; MARKETPLACES</div>' +
      '<div style="' + F + "font-size:20px;line-height:1.3;font-weight:bold;color:" + C.onNavy + ';">' + esc(view.title) + "</div>" + (view.answer ? '<div style="' + F + "font-size:20px;line-height:1.4;font-weight:bold;color:" + C.onNavy + ';">' + esc(view.answer) + "</div>" : "") +
      '<div style="' + F + "font-size:12px;color:" + C.onNavyMuted + ';">' + esc([view.unit, opts.heading].filter(Boolean).join(" \u00b7 ")) + "</div></td></tr></table>");
    p.push(view.title); if (view.answer) p.push(view.answer);
    p.push([view.unit, opts.heading].filter(Boolean).join(" \u00b7 "));
    h.push('<div style="padding:10px 0 2px;">' + view.states.map(function (s) { return '<div style="' + F + 'font-size:12px;margin:0 0 4px;">' + badge(s.final, s.name) + " " + esc(s.text) + "</div>"; }).join("") + "</div>");
    view.states.forEach(function (s) { p.push(s.name + ". " + s.text); });
    p.push("");
    view.tables.forEach(function (t) {
      var n = numeric(t);
      h.push('<div style="' + F + 'font-size:15px;font-weight:bold;margin:14px 0 4px;">' + esc(t.title) + "</div>"); p.push(t.title);
      if (t.note) { h.push('<div style="' + F + "font-size:12px;color:" + C.muted + ';margin:0 0 4px;">' + esc(t.note) + "</div>"); p.push(t.note); }
      if (t.text) { h.push('<div style="' + F + '">' + esc(t.text) + "</div>"); p.push(t.text); }
      if (t.rows.length) {
        h.push('<table cellpadding="0" cellspacing="0" border="0" width="100%" style="border-collapse:collapse;width:100%;"><thead><tr>' + t.columns.map(function (c, j) {
          return '<th align="' + (n[j] ? "right" : "left") + '" valign="bottom" bgcolor="' + C.dim + '" style="' + F + "font-size:12px;font-weight:bold;color:" + C.ink + ";background-color:" + C.dim + ";border-bottom:1px solid " + C.strong + ";padding:6px 6px;text-align:" + (n[j] ? "right" : "left") + ';">' + esc(c) + "</th>";
        }).join("") + "</tr></thead><tbody>" + t.rows.map(function (r) {
          return "<tr>" + [r.label].concat(r.cells).map(function (c, j) {
            return '<td align="' + (n[j] ? "right" : "left") + '" valign="top"' + (r.total ? ' bgcolor="' + C.sand + '"' : "") + ' style="' + F + "font-size:13px;color:" + C.ink + ";padding:6px 6px;border-bottom:1px solid " + C.line + ";text-align:" + (n[j] ? "right;white-space:nowrap" : "left") +
              (r.total ? ";font-weight:bold;background-color:" + C.sand + ";border-top:1px solid " + C.strong : "") + ';">' + esc(c) + (r.says && j === 0 ? '<div style="' + F + "font-size:11px;line-height:1.35;color:" + C.muted + ';">' + esc(r.says) + "</div>" : "") + "</td>";
          }).join("") + "</tr>";
        }).join("") + "</tbody></table>");
        p.push(t.columns.join("\t")); t.rows.forEach(function (r) { p.push([r.label].concat(r.cells).join("\t")); });
        t.rows.forEach(function (r) { if (r.says) p.push(r.label + ": " + r.says); });
      }
      p.push("");
    });
    var small = view.notes.concat(["How each figure is worked out: XB Performance Hub, Marketplace report."]);
    h.push('<div style="' + F + "font-size:11px;line-height:1.5;color:" + C.muted + ';margin:14px 0 0;">' + esc(small.join(" ")) + "</div></div>");
    p.push(small.join(" "));
    return { html: h.join(""), plain: p.join("\n") + "\n" };
  }

  // ---- Excel: one sheet for each table, real numbers, and a last sheet with the notes.
  function cell(text) {
    if (text === "") return null;
    if (!/^-?[\d,]+(\.\d+)?%?$/.test(text)) return { t: "s", v: text };
    var pct = /%$/.test(text), raw = text.replace(/[,%]/g, ""), dec = (raw.split(".")[1] || "").length;
    return pct ? { t: "n", v: +(+raw / 100).toFixed(dec + 2), fmt: ["0%", "0.0%", "0.00%"][Math.min(dec, 2)] } : { t: "n", v: +raw, fmt: ["#,##0", "#,##0.0", "#,##0.00"][Math.min(dec, 2)] };
  }
  var SHEET = { summary: "Profit", hundred: "S$100 of sales", before: "Sales and cost", expenses: "Platform fees", brands: "Top brands", items: "Top items", marketing: "Marketing", pace: "Sales targets" };
  /* book(view, { heading }): view from layout(view, true) -> what the workbook writer takes. */
  function book(view, opts) {
    var sub = [[view.unit, opts.heading].filter(Boolean).join(" \u00b7 ")].concat(view.states.map(function (s) { return s.name + ": " + s.text; }));
    var sheets = view.tables.filter(function (t) { return t.rows.length; }).map(function (t) {
      var split = t.key === "items";     // the label is "<code> <name>": two columns in a sheet, so a code can be looked up
      var says = t.rows.some(function (r) { return r.says; });     // what a cost is, beside its name
      return { name: SHEET[t.key] || t.title, title: view.title + " \u00b7 " + t.title, sub: sub.concat(t.note ? [t.note] : []),
        columns: (split ? ["Item code", "Item"].concat(t.columns.slice(1)) : says ? [t.columns[0], "What it is"].concat(t.columns.slice(1)) : t.columns).map(function (c) { return { label: c }; }),
        rows: t.rows.map(function (r) { return (split ? [{ t: "s", v: r.id }, r.label === r.id ? null : { t: "s", v: r.label.slice(r.id.length + 1) }] : [{ t: "s", v: r.label }].concat(says ? [r.says ? { t: "s", v: r.says } : null] : [])).concat(r.cells.map(cell)); }),
        totals: t.rows.map(function (r) { return r.total; }) };
    });
    var how = [];
    view.tables.forEach(function (t) { (t.how || []).forEach(function (x) { how.push([{ t: "s", v: t.title }, { t: "s", v: x }]); }); });
    view.notes.forEach(function (x) { how.push([{ t: "s", v: "Note" }, { t: "s", v: x }]); });
    sheets.push({ name: "How it is worked out", title: view.title + " \u00b7 How it is worked out", sub: [], columns: [{ label: "Table" }, { label: "How" }], rows: how, wide: 110 });
    return { sheets: sheets };
  }
  return { layout: layout, changes: changes, email: email, book: book, statusLine: statusLine };
});
