/* XB Performance Hub: what we spend on Shopee and Lazada ads and campaigns, per month and channel (#292 row 218, INT-AUT292-055).
 *
 * SiteGiant and AutoCount do not have these costs. They come from the monthly marketplace cost file and are kept as rows in one private Google Sheet,
 * whose ID is in the page's private settings. No figure is in this file or anywhere on GitHub.
 *
 * read(rows) -> the book { "2026-09": { "Shopee": { "Shopee ads": { cents, final, completeTo, source, note } } } }. HEADER says what is
 *   in a row. One row that is not right refuses all of them, so half of a month never looks like the whole: throws { code:
 *   "marketing_rows", rows: [row numbers in the Sheet], message } or, for another first row, { code: "sheet_layout" }.
 * toSupplied(book) -> what the Marketplace report takes as supplied.marketing: { label, months: { ym: { channel: [part] } } }. A part:
 *   { id, name, says, cents (null: not in yet), final, completeTo, note }. This is the one place to change when the figures come
 *   from Shopee and Lazada themselves: another reader that gives the same answer, with its own label (the source, as in "from ...").
 * waiting(text) -> the same while the figures are not there: loading, or refused.
 * monthsHtml(supplied, months, month, esc) -> the months as bars, newest first, with what is not final and what is not in yet.
 * Pure: no network, no DOM, no clock. Pairs with hub_marketing.css. Tests: tests/test_hub_fees_marketing.py.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory(node ? require("./hub_fees.js") : root.XBHubFees);
  if (node) module.exports = api;
  else root.XBHubMarketing = api;
})(typeof self !== "undefined" ? self : this, function (FE) {
  "use strict";
  var TAB = "Marketing costs", HEADER = ["year", "month", "channel", "cost", "amount", "final", "complete_to", "source", "note"];
  var PARTS = {
    Shopee: [["Shopee ads", "What ads on Shopee cost us. Money topped up counts only once it is used."],
      ["Shopee campaign packages", "Fixed packages that we bought for Shopee's sale campaigns."]],
    Lazada: [["Lazada's programme fee", "What Lazada charges us for its seller programme, by the vouchers used, apart from the orders. Its voucher pays for our Lazada ads, so they are in here."]]
  };
  var SOURCES = { "cost file": FE.COST_FILE.name };
  var MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" "), FIRST_YEAR = 2026, LAST_YEAR = 2099, MAX = 10000000 * 100, NOTE = 200, SHOWN = 6;

  function has(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
  function text(v) { return String(v == null ? "" : v).trim(); }
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function lastDay(y, m) { return new Date(Date.UTC(y, m, 0)).getUTCDate(); }
  function fail(code, message, rows) { var e = new Error(message); e.code = code; e.rows = rows || []; return e; }
  function cents(t) { var c = /^(\d{1,3}(,\d{3})+|\d+)(\.\d{1,2})?$/.test(t) ? Math.round(parseFloat(t.replace(/,/g, "")) * 100) : NaN; return c <= MAX ? c : null; }

  // One row -> { ym, channel, name, value }, or what is wrong with it.
  function readRow(r) {
    var c = HEADER.map(function (_, i) { return text(r[i]); }), y = +c[0], m = +c[1], channel = c[2], name = c[3], amount = cents(c[4]), final = c[5] === "yes", day = c[6], note = c[8];
    if (!/^\d{4}$/.test(c[0]) || y < FIRST_YEAR || y > LAST_YEAR) return "the year is not one from " + FIRST_YEAR + " on";
    if (!/^\d{1,2}$/.test(c[1]) || m < 1 || m > 12) return "the month is not 1 to 12";
    if (!has(PARTS, channel)) return "the channel is not " + Object.keys(PARTS).join(" or ");
    if (!PARTS[channel].some(function (p) { return p[0] === name; })) return "the cost is not " + PARTS[channel].map(function (p) { return p[0]; }).join(" or ");
    if (amount === null) return "the amount is no figure of 0 or more, such as 1,250.50";
    if (!final && c[5] !== "no") return "final is not yes or no";
    var ym = y + "-" + two(m), end = ym + "-" + two(lastDay(y, m));
    if (day ? !/^\d{4}-\d\d-(0[1-9]|[12]\d|3[01])$/.test(day) || day.slice(0, 7) !== ym || day > end : final) return "complete_to is no day of the month, such as " + end;
    if (final && day !== end) return "a final figure is complete to the last day of the month, " + end;
    if (!has(SOURCES, c[7])) return "the source is not " + Object.keys(SOURCES).join(" or ");
    if (note.length > NOTE) return "the note is longer than " + NOTE + " characters";
    if (!final && !note) return "a figure that is not final needs its reason in the note";
    return { ym: ym, channel: channel, name: name, value: { cents: amount, final: final, completeTo: day, source: c[7], note: note } };
  }
  function read(rows) {
    if (!rows.length || HEADER.some(function (h, i) { return text(rows[0][i]) !== h; })) throw fail("sheet_layout", "Row 1 must hold these titles: " + HEADER.join(", ") + ".");
    var book = {}, bad = [], why = [];
    rows.forEach(function (r, i) {
      if (!i || !r.some(text)) return;
      var got = readRow(r), at = typeof got === "string" ? null : (book[got.ym] = book[got.ym] || {}), of = at && (at[got.channel] = at[got.channel] || {});
      if (of && has(of, got.name)) got = "this cost of the month is there twice";
      if (typeof got === "string") { bad.push(i + 1); why.push("Row " + (i + 1) + ": " + got + "."); return; }
      of[got.name] = got.value;
    });
    if (bad.length) throw fail("marketing_rows", why.join(" "), bad);
    return book;
  }

  function toSupplied(book) {
    var months = {}, sources = [];
    Object.keys(book).forEach(function (ym) {
      months[ym] = {};
      Object.keys(PARTS).forEach(function (channel) {
        months[ym][channel] = PARTS[channel].map(function (p) {
          var v = (book[ym][channel] || {})[p[0]];
          if (v && sources.indexOf(v.source) < 0) sources.push(v.source);
          return { id: p[0], name: p[0], says: p[1], cents: v ? v.cents : null, final: !!v && v.final, completeTo: v ? v.completeTo : "", note: v ? v.note : "" };
        });
      });
    });
    if (!sources.length) sources = Object.keys(SOURCES);     // a Sheet without rows: a month is missing from there
    return { label: sources.map(function (s) { return SOURCES[s]; }).join(" and "), months: months };
  }
  function waiting(words) { return { label: "", months: {}, waiting: words }; }

  function money(c) { return "S$" + (c / 100).toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function monthsHtml(supplied, months, month, esc) {
    var list = months.slice().sort().reverse(), shown = list.slice(0, SHOWN), most = 1;
    if (list.indexOf(month) >= SHOWN) shown.push(month);
    var drawn = shown.map(function (ym) {
      var m = supplied.months[ym], parts = m ? Object.keys(m).map(function (c) {
        var sum = m[c].some(function (p) { return p.cents === null; }) ? null : m[c].reduce(function (n, p) { return n + p.cents; }, 0);
        most = Math.max(most, sum || 0);
        return { channel: c, cents: sum };
      }) : [];
      return { ym: ym, parts: parts, final: !!m && Object.keys(m).every(function (c) { return m[c].every(function (p) { return p.final; }); }) };
    });
    return '<ul class="mk-months" aria-label="Marketing costs by month, S$ without GST">' + drawn.map(function (d) {
      return "<li" + (d.ym === month ? ' aria-current="true"' : "") + '><div class="mk-head"><strong>' + MONTHS[+d.ym.slice(5) - 1] + " " + d.ym.slice(0, 4) + "</strong>" +
        (d.parts.length ? '<span class="pill ' + (d.final ? "ok" : "warn") + '">' + (d.final ? "Final" : "Not final yet") + "</span>" : '<span class="muted">not in yet</span>') + "</div>" +
        d.parts.map(function (p) {
          return '<div class="mk-row"><span>' + esc(p.channel) + '</span><span class="mk-bar">' + (p.cents ? '<i style="width:' + (p.cents / most * 100).toFixed(1) + '%"></i>' : "") + '</span><span class="mk-n' + (p.cents === null ? " muted" : "") + '">' +
            (p.cents === null ? "not in yet" : money(p.cents)) + "</span></div>";
        }).join("") + "</li>";
    }).join("") + "</ul>";
  }
  return { TAB: TAB, HEADER: HEADER, PARTS: PARTS, read: read, toSupplied: toSupplied, waiting: waiting, monthsHtml: monthsHtml };
});
