/* XB Performance Hub: the sales targets, typed by a person and kept in one Google Sheet (#292 rows 183 and 184).
 *
 * A target is the net sales of one month and channel, in S$ without GST. Rows are only ever added, one for each saved figure:
 * HEADER says what is in it. The newest row of a month and channel counts; "none" takes a target away. "MG store + Shopify" and
 * "Shopee + Lazada" are one figure for two channels: it goes before the two of its own, which may stand beside it.
 *
 * Rows:   read(rows) -> the book: { now: { "2027-03|Shopee": { cents, by, at } }, history, bad: [row numbers in the Sheet that cannot be
 *         read], gap (XBSheet.gap), clash: { key: the last figure did not know the one before it } }.
 *         monthTotal(book, ym) -> cents, or null unless every channel has a figure or is part of a "together" figure.
 *         toSupplied(book, year, restKeys) -> what hub_metrics.js compares sales with, or null when the year has no target.
 *         block(text, at) -> the figures of a block copied in Excel. askView(...) -> what Ask Claude gets.
 * Sales:  monthSales(XBHubMetrics, model, feed, ym) -> what stands beside a target, or null when the files do not hold the month from its
 *         first day: { total (cents), day of days, part: the files do not hold all of its days, of(channel) -> cents, or null when not known }.
 * A save: desk(env) holds what is typed and takes it to the Sheet: read again, check, add the rows, read back. "Saved" is said only when
 *         the rows are there as sent. Whatever goes wrong, what was typed stays in the boxes and nothing is sent a second time by itself.
 * Screen: make(env) -> { desk, html(), mount(root) }. Everything a person typed is drawn as text, never as markup. Who looks has a chart of
 *         one month (../shared/xb_charts.js, row 214) and the table of the year behind the same switch; who types has the boxes.
 *
 * The page gives the Sheet, who the person is, who may edit (its own private settings), and checked(year): up to which day Shopify's
 * sales are checked (XBHubShopify.says). None of that is in this file.
 * Pairs with hub_targets.css. Tests: tests/test_hub_targets.py, tests/test_hub_fit.py.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = node ? factory(require("../shared/xb_sheet.js"), require("../shared/xb_charts.js")) : factory(root.XBSheet, root.XBCharts);
  if (node) module.exports = api;
  else root.XBHubTargets = api;
})(typeof self !== "undefined" ? self : this, function (XS, XC) {
  "use strict";
  var TAB = "Targets", HEADER = ["year", "month", "channel", "target", "before", "saved_by", "saved_at", "save_id"];
  var ONE = ["MG store", "Shopify", "JBM store", "Shopee", "Lazada", "Wholesale and other"];
  var MG = "MG store + Shopify", ES = "Shopee + Lazada", TWO = {};
  TWO[MG] = ["MG store", "Shopify"]; TWO[ES] = ["Shopee", "Lazada"];
  var COLUMNS = ["MG store", "Shopify", MG, "JBM store", "Shopee", "Lazada", ES, "Wholesale and other"];   // as on the screen
  // A channel's colour, by its name in xb_charts.css.
  var COLOUR = { "MG store": "mg", Shopify: "shopify", "JBM store": "jbm", Shopee: "shopee", Lazada: "lazada", "Wholesale and other": "other" };
  var MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
  var NONE = "none", MAX = 10000000 * 100, FIRST_YEAR = 2026, LAST_YEAR = 2099, AGAIN_MS = 8000, SHORT = 20;
  var LOOKS_FIRST = " What you typed is still here. Select Check and save again in a minute: the page then looks first whether it is in the Sheet.";

  // Where the sales beside a target come from. The emails' sentences stand only here: the page and Ask Claude both show them. One for
  // each source: when the emails read SiteGiant, EMAILS changes and EMAILS_SHOPIFY stays, until they also read the check against Shopify.
  var EMAILS = "The sales emails count Shopee and Lazada from AutoCount for now, so their share of a target can differ.";
  var EMAILS_SHOPIFY = "The sales emails count Shopify as AutoCount has it, without the check against Shopify, so its share of a target can differ too.";
  var SALES_FROM = "The Hub counts Shopee and Lazada from SiteGiant. Orders that SiteGiant's file does not have yet count from AutoCount. " + EMAILS + " " + EMAILS_SHOPIFY;

  function has(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }
  function ymOf(y, m) { return y + "-" + (m < 10 ? "0" : "") + m; }
  function monthsOf(y) { return MONTHS.map(function (_, i) { return ymOf(y, i + 1); }); }
  function monthName(ym) { return MONTHS[+ym.slice(5, 7) - 1] + " " + ym.slice(0, 4); }
  function nameOf(key) { var p = key.split("|"); return p[1] + ", " + monthName(p[0]); }
  function label(c) { return c + (TWO[c] ? " together" : ""); }
  function plural(n, one) { return n + " " + one + (n === 1 ? "" : "s"); }

  // "250,000.50" -> cents; "none" -> null; anything else that is no figure -> undefined.
  function cents(t) {
    t = String(t == null ? "" : t).trim();
    if (t === NONE) return null;
    if (!/^(\d{1,3}(,\d{3})+|\d+)(\.\d{1,2})?$/.test(t)) return undefined;
    var c = Math.round(parseFloat(t.replace(/,/g, "")) * 100);
    return c <= MAX ? c : undefined;
  }
  function inSheet(c) { return c === null ? NONE : (c / 100).toFixed(2); }
  function show(c) { return c === null ? "" : (c / 100).toLocaleString("en-SG", { minimumFractionDigits: c % 100 ? 2 : 0, maximumFractionDigits: 2 }); }
  function box(t) { return String(t).trim() ? cents(t) : null; }   // an empty box is no target

  // ---- The rows
  function read(rows) {
    if (!rows.length || HEADER.some(function (h, i) { return rows[0][i] !== h; })) {
      var e = new Error('In the tab "' + TAB + '", row 1 must hold these titles: ' + HEADER.join(", ") + ".");
      e.code = "sheet_layout";
      throw e;
    }
    var now = {}, history = [], bad = [], clash = {};
    rows.forEach(function (r, i) {
      if (!i || !r.some(function (c) { return String(c == null ? "" : c).trim(); })) return;
      var y = /^\d{4}$/.test(r[0]) ? +r[0] : 0, m = /^\d{1,2}$/.test(r[1]) ? +r[1] : 0, v = cents(r[3]), was = cents(r[4]);
      if (y < FIRST_YEAR || y > LAST_YEAR || m < 1 || m > 12 || COLUMNS.indexOf(r[2]) < 0 || v === undefined || was === undefined) { bad.push(i + 1); return; }
      var k = ymOf(y, m) + "|" + r[2], old = now[k] ? now[k].cents : null, by = String(r[5] || ""), at = String(r[6] || "");
      // This row did not know the one before it: two saves in the same moment, or a row typed by hand. One more save settles it.
      if (was !== old && v !== old) clash[k] = { key: k, now: v, other: old, by: by, otherBy: now[k] ? now[k].by : "" };
      else delete clash[k];
      now[k] = { cents: v, by: by, at: at };
      history.push({ key: k, cents: v, before: old, by: by, at: at });
    });
    return { now: now, history: history, bad: bad, gap: XS.gap(rows), clash: clash };
  }
  function val(book, k) { return book && has(book.now, k) ? book.now[k].cents : null; }
  // The channels that make up the Total. value(channel) -> cents, null, or undefined (a box that holds no figure).
  function counted(value) {
    var both = Object.keys(TWO).filter(function (j) { return value(j) !== null; });
    return COLUMNS.filter(function (c) { return TWO[c] ? both.indexOf(c) >= 0 : !both.some(function (j) { return TWO[j].indexOf(c) >= 0; }); });
  }
  function totalOf(value) {
    return counted(value).map(value).reduce(function (sum, v) { return sum === null || v === null || v === undefined ? null : sum + v; }, 0);
  }
  function monthTotal(book, ym) { return totalOf(function (c) { return val(book, ym + "|" + c); }); }

  function monthSales(HM, model, feed, ym) {
    if (model.months.indexOf(ym) < 0) return null;
    var p = HM.monthPeriod(model, ym), keys = HM.groupOptions(model), own = { "MG store": "mg", Shopify: "shopify", "JBM store": "jbm" };
    if (p.startsLate) return null;
    var sum = function (k) { return HM.totals(model, p.from, p.to, k).sales; };
    function of(c) {
      if (c === MG) return of(TWO[MG][0]) + of(TWO[MG][1]);
      if (c === ES) return sum(["esales"]);
      if (own[c]) return sum([own[c]]);
      if (TWO[ES].indexOf(c) < 0) return sum(keys.filter(function (k) { return k !== "esales" && k !== "mg" && k !== "shopify" && k !== "jbm"; }));
      // One platform: the margin feed has it, and counts only while its two add up to the figure for both.
      var m = feed ? feed.months.filter(function (x) { return x.month === ym; })[0] : null, two = m && TWO[ES].map(function (x) { return m.platforms[x] ? m.platforms[x].sales : NaN; });
      return two && two[0] + two[1] === of(ES) ? two[TWO[ES].indexOf(c)] : null;
    }
    return { total: sum(keys), day: +HM.dayIso(p.to).slice(8), days: new Date(Date.UTC(+ym.slice(0, 4), +ym.slice(5), 0)).getUTCDate(), part: p.partial, of: of };
  }

  /* For budgetPace and targetPace of hub_metrics.js. A channel group with a target in at least one month is given with the months
   * it has: hub_metrics.js names the months that are missing. restKeys: the Hub's channel groups that make up "Wholesale and other". */
  function toSupplied(book, year, restKeys) {
    var ms = monthsOf(year), groups = {}, platforms = {};
    function months(f) { var o = {}; ms.forEach(function (ym) { var v = f(ym); if (v !== null) o[ym] = v; }); return o; }
    function one(c) { return function (ym) { return val(book, ym + "|" + c); }; }
    function both(j) {
      return function (ym) {
        var v = val(book, ym + "|" + j), a = val(book, ym + "|" + TWO[j][0]), b = val(book, ym + "|" + TWO[j][1]);
        return v !== null ? v : a === null || b === null ? null : a + b;
      };
    }
    function put(o, k, m) { if (Object.keys(m).length) o[k] = { months: m }; }
    var whole = function (m) { return Object.keys(m).length === 12; };
    put(groups, "esales", months(both(ES)));
    // hub_metrics.js takes MG store and Shopify together or each on its own, never both.
    var pair = months(one(MG)), mg = months(one("MG store")), shop = months(one("Shopify"));
    if (whole(pair) || (Object.keys(pair).length && !(whole(mg) && whole(shop)))) put(groups, "shopify_mg", months(both(MG)));
    else { put(groups, "mg", mg); put(groups, "shopify", shop); }
    put(groups, "jbm", months(one("JBM store")));
    if (restKeys.length === 1) put(groups, restKeys[0], months(one("Wholesale and other")));
    TWO[ES].forEach(function (c) { put(platforms, c, months(one(c))); });
    if (!Object.keys(groups).length && !Object.keys(platforms).length) return null;
    var from = { source: "manual", note: "Sales targets page", year: year };
    return { budget: Object.assign({ groups: groups }, from), targets: Object.assign({ platforms: platforms }, from) };
  }

  /* A block copied in Excel, put down with its first cell at `at` ("2027-03|Shopee") -> { cells: { key: text } } or { why }. An empty cell
   * leaves its box as it is. Nothing is taken from a block with a word in it, or one that is too big: half a block is worse than none. */
  function block(text, at) {
    var p = at.split("|"), m = +p[0].slice(5), c = COLUMNS.indexOf(p[1]), rows = XS.cells(text, "\t"), out = {};
    var filled = function (r) { return r.reduce(function (n, x, i) { return x.trim() ? i + 1 : n; }, 0); };
    while (rows.length && !filled(rows[rows.length - 1])) rows.pop();
    var wide = Math.max.apply(null, rows.map(filled).concat(0));
    if (rows.length > 13 - m) return { why: "The block has " + plural(rows.length, "row") + ", and from " + monthName(p[0]) + " on there " + (m === 12 ? "is 1 month." : "are " + (13 - m) + " months.") };
    if (wide > COLUMNS.length - c) return { why: "The block has " + plural(wide, "column") + ", and from " + label(p[1]) + " on there " + (c === 7 ? "is 1." : "are " + (COLUMNS.length - c) + ".") + " Copy it without the Total." };
    for (var i = 0; i < rows.length; i++) {
      for (var j = 0; j < rows[i].length; j++) {
        var t = rows[i][j].trim();
        if (!t) continue;
        if (cents(t) === undefined || cents(t) === null) return { why: "Row " + (i + 1) + ", column " + (j + 1) + ' of the block is "' + t.slice(0, 30) + '", which is not a figure.' };
        out[ymOf(p[0].slice(0, 4), m + i) + "|" + COLUMNS[c + j]] = t;
      }
    }
    return { cells: out };
  }

  // The rows of one save in the Sheet, compared to the letter. The same row twice changes no figure.
  function landed(rows, sent) {
    var id = sent[0][HEADER.indexOf("save_id")], there = rows.filter(function (r) { return r[HEADER.indexOf("save_id")] === id; }).map(function (r) { return JSON.stringify(r); });
    if (!there.length) return "none";
    return sent.every(function (r) { return there.indexOf(JSON.stringify(r)) >= 0; }) ? "all" : "changed";
  }

  /* desk(env): env = { sheet: { read() -> promise of the rows, add(rows) -> promise }, me() the person's Claude ID, may() may they edit,
   *   now() "2027-02-10T15:00:00+08:00", newId(), later(f, ms), changed() draw again, saved(book) }
   * state.book: the newest rows read, also while the boxes are open. state.seen: the rows that the open boxes started from.
   * state.mode: look | opening | edit | check (the list before a save) | saving | conflict (somebody else changed a box). */
  function desk(env) {
    var s = {}, turn = 0;
    function reset() { turn++; Object.keys(s).forEach(function (k) { delete s[k]; }); Object.assign(s, { mode: "look", book: null, seen: null, year: null, edits: {}, every: {}, force: {}, marked: {}, conflicts: [], note: null, dropping: false, unsure: false, jump: "" }); }
    reset();
    var base = function () { return s.seen || s.book; };
    var over = function (ym) { return ym < env.now().slice(0, 7); };
    function note(level, title, detail, list) { s.note = { level: level, title: title, detail: detail || "", list: list || [] }; }
    function to(mode) { s.mode = mode; s.dropping = false; }
    function look(book) { s.book = book; s.seen = null; s.edits = {}; s.every = {}; s.force = {}; s.marked = {}; s.conflicts = []; s.unsure = false; to("look"); }
    function gapped(book) { note("crit", "Nothing can be saved now.", "Row " + book.gap + " of the Sheet is empty, with rows under it, so a new row could land on top of them. Ask the automation owner to delete the empty row, then try again."); }

    function put(rows) {
      s.book = read(rows);
      if (s.year === null) {
        var this_ = +env.now().slice(0, 4), typed = Object.keys(s.book.now).filter(function (k) { return s.book.now[k].cents !== null; }).map(function (k) { return +k.slice(0, 4); });
        s.year = typed.indexOf(this_) >= 0 ? this_ : typed.length ? Math.max.apply(null, typed) : this_ + (env.now().slice(5, 7) === "12" ? 1 : 0);
      }
    }
    function years() {
      var last = Math.max.apply(null, [+env.now().slice(0, 4) + 1].concat(Object.keys((base() || { now: {} }).now).map(function (k) { return +k.slice(0, 4); }))), out = [];
      for (var y = last; y >= FIRST_YEAR; y--) out.push(y);
      return out;
    }
    function value(k) { return has(s.edits, k) ? s.edits[k] : show(val(base(), k)); }
    function centsNow(k) { return has(s.edits, k) ? box(s.edits[k]) : val(base(), k); }
    // In the order of the screen: month by month, channel by channel.
    function sorted(keys) { return keys.sort(function (a, b) { a = a.split("|"); b = b.split("|"); return a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : COLUMNS.indexOf(a[1]) - COLUMNS.indexOf(b[1]); }); }
    function wrong() { return sorted(Object.keys(s.edits).filter(function (k) { return box(s.edits[k]) === undefined; })); }
    function changes() {
      return sorted(Object.keys(s.edits).filter(function (k) { var c = box(s.edits[k]); return c !== undefined && (c !== val(base(), k) || s.force[k]); }))
        .map(function (k) { return { key: k, was: val(base(), k), now: box(s.edits[k]), over: over(k.slice(0, 7)) }; });
    }

    async function edit() {
      if (s.mode !== "look" || !env.may()) return s.mode === "edit" || s.mode === "check";
      s.note = null;
      if (!env.me()) { note("crit", "Nothing can be saved now.", "Claude did not tell this page who you are, so it could not write down who made the change. Open the page again."); env.changed(); return false; }
      to("opening"); env.changed();
      var mine = ++turn, book;
      try { book = read(await env.sheet.read()); } catch (e) {
        if (mine !== turn) return false;
        var t = XS.trouble(e, "Edit");
        to("look"); note("crit", t.title, t.detail); env.changed();
        return false;
      }
      if (mine !== turn) return false;
      s.book = book; to("look");
      if (book.gap) gapped(book); else { s.seen = book; to("edit"); }
      env.changed();
      return s.mode === "edit";
    }
    var typing = function () { return s.mode === "edit"; };
    function type(k, text) { if (typing()) { s.edits[k] = text; delete s.marked[k]; delete s.force[k]; s.dropping = false; } }
    function leave(k) { if (typing() && has(s.edits, k) && box(s.edits[k]) === undefined) s.marked[k] = true; }
    function fill(channel, text) {
      if (!typing()) return;
      s.note = null; s.every[channel] = text;
      var c = box(text);
      if (c === undefined) note("crit", "Nothing was filled in.", '"' + String(text).trim().slice(0, 30) + '" is not a figure.');
      else if (c !== null) { monthsOf(s.year).forEach(function (ym) { var k = ym + "|" + channel; if (!value(k).trim()) type(k, String(text).trim()); }); delete s.every[channel]; }
      env.changed();
    }
    function paste(at, text) {
      if (!typing()) return;
      var b = block(text, at);
      s.note = null;
      if (b.why) note("crit", "Nothing was pasted.", b.why); else Object.keys(b.cells).forEach(function (k) { type(k, b.cells[k]); });
      env.changed();
    }
    function check() {
      if (!typing()) return;
      var bad = wrong();
      s.note = null; s.dropping = false;
      if (bad.length) { bad.forEach(function (k) { s.marked[k] = true; }); s.year = +bad[0].slice(0, 4); s.jump = bad[0]; note("crit", "Nothing is saved: these boxes do not hold a figure.", "Type a figure such as 40,000 or 40,000.50, at most 10 million, or leave the box empty.", bad.map(function (k) { return nameOf(k) + ": " + s.edits[k].trim(); })); }
      else if (!changes().length) note("", "Nothing has changed, so there is nothing to save.");
      else to("check");
      env.changed();
    }
    function back() { if (s.mode === "check" || s.mode === "conflict") { to("edit"); s.note = null; env.changed(); } }

    async function save() {
      if (s.mode !== "check" || !env.may()) return;
      var mine = ++turn, sent = [], failed = null, fresh, after, raw;
      var gone = function () { return mine !== turn; };
      to("saving"); s.note = null; env.changed();
      try { fresh = read(await env.sheet.read()); } catch (e) {
        if (gone()) return;
        var t = XS.trouble(e, "Check and save");
        to("edit"); note("crit", "Nothing was saved.", "The Sheet could not be read again. " + t.title + " " + t.detail); env.changed();
        return;
      }
      if (gone()) return;
      s.book = fresh;
      if (fresh.gap) { to("edit"); gapped(fresh); env.changed(); return; }
      // A box that holds the figure it started with is no change of this person: it never goes over somebody else's new figure.
      Object.keys(s.edits).forEach(function (k) { if (box(s.edits[k]) === val(s.seen, k) && !s.force[k]) delete s.edits[k]; });
      // Somebody else changed one of these boxes since they were opened: nothing is written until the person has chosen.
      s.conflicts = changes().filter(function (c) { return val(fresh, c.key) !== val(s.seen, c.key) && val(fresh, c.key) !== c.now; })
        .map(function (c) { var n = fresh.now[c.key]; return { key: c.key, was: c.was, theirs: n ? n.cents : null, by: n ? n.by : "", at: n ? n.at : "", mine: c.now }; });
      Object.keys(s.force).forEach(function (k) { if (!has(fresh.clash, k)) delete s.force[k]; });
      s.fresh = fresh;
      if (s.conflicts.length) { to("conflict"); env.changed(); return; }
      s.seen = fresh;
      var at = env.now(), id = env.newId();
      sent = changes().map(function (c) { var p = c.key.split("|"); return [p[0].slice(0, 4), String(+p[0].slice(5)), p[1], inSheet(c.now), inSheet(c.was), env.me(), at, id]; });
      if (!sent.length) { look(fresh); note("ok", "These figures are in the Sheet already."); env.saved(fresh); env.changed(); return; }
      try { await env.sheet.add(sent); } catch (e) { failed = e; }
      if (gone()) return;
      try { raw = await env.sheet.read(); after = read(raw); } catch (e) {
        if (gone()) return;
        to("edit"); s.unsure = true; note("crit", "The save was sent, but could not be checked.", XS.trouble(e, "Check and save").title + LOOKS_FIRST); env.changed();
        return;
      }
      if (gone()) return;
      var how = landed(raw, sent);
      if (how === "all") {
        look(after); note("ok", "Saved.", plural(sent.length, "change") + (sent.length === 1 ? " is" : " are") + " in the Sheet.");
        env.saved(after); env.changed();
        // Somebody who saved in the same moment may add a row right after this look.
        env.later(function () { return again(mine); }, AGAIN_MS);
        return;
      }
      s.seen = s.book = after; to("edit");
      if (how === "changed") note("crit", "The Sheet changed what was saved.", 'Tell the automation owner: every cell of the tab "' + TAB + '" must be plain text.');
      else if (XS.refused(failed)) note("crit", "Not saved.", (failed.code === "tool_error" ? "Google Sheets refused it. You may only be able to view the Sheet." : XS.trouble(failed, "Check and save").title) + " What you typed is still here.");
      else { s.unsure = true; note("crit", "The save may still arrive.", (failed ? XS.trouble(failed, "Check and save").title + " " : "") + "It is not in the Sheet yet, but Google may still add it." + LOOKS_FIRST); }
      env.changed();
    }
    async function again(mine) {
      if (mine !== turn || s.mode !== "look") return;
      try { var book = read(await env.sheet.read()); } catch (e) { return; }   // only a second look: the save itself was checked
      if (mine !== turn || s.mode !== "look") return;
      var known = Object.keys(s.book.clash).length;
      s.book = book;
      env.saved(book);
      if (Object.keys(book.clash).length > known) s.note = null;
      env.changed();
    }
    function pick(k, whose) {
      if (s.mode !== "conflict") return;
      if (whose === "theirs") delete s.edits[k];
      s.conflicts = s.conflicts.filter(function (c) { return c.key !== k; });
      if (!s.conflicts.length) {
        s.seen = s.fresh;
        if (changes().length) to("check"); else { to("edit"); note("", "Nothing is left to save."); }
      }
      env.changed();
    }
    // One figure from a list, up to the check before a save. force: also when it is the figure that counts now.
    async function want(k, c, force) {
      if (!(await edit())) return;
      to("edit"); s.edits[k] = show(c); s.year = +k.slice(0, 4);
      if (force) s.force[k] = true;
      check();
    }
    function drop() {
      if (!s.seen) return;
      var unsure = s.unsure;
      look(s.book); s.note = null;
      if (unsure) note("crit", "The last save could not be checked.", "The figures here may be the ones from before it. Press Reload to see what is in the Sheet.");
      env.changed();
    }
    return {
      state: s, put: put, reset: reset, years: years, value: value, cents: centsNow, changes: changes, over: over,
      was: function (k) { return val(base(), k); }, total: function (ym) { return totalOf(function (c) { return centsNow(ym + "|" + c); }); },
      setYear: function (y) { s.year = y; s.note = null; env.changed(); },
      clashes: function () { var b = base(); return b ? sorted(Object.keys(b.clash)).map(function (k) { return b.clash[k]; }) : []; },
      history: function () { var b = base(); return b ? b.history.map(function (h) { return Object.assign({ undo: h.before !== val(b, h.key) }, h); }).reverse() : []; },
      edit: edit, type: type, leave: leave, fill: fill, paste: paste, check: check, back: back, save: save, pick: pick,
      putBack: function (k, c) { return want(k, c); }, settle: function (k, c) { return want(k, c, true); },
      cancel: function () { if (!typing()) return; if (changes().length || wrong().length) { s.dropping = true; env.changed(); } else drop(); },
      stay: function () { s.dropping = false; env.changed(); }, drop: drop
    };
  }

  // What Ask Claude reads for the view: a year's targets in S$, and each month's sales where the page has them. checked(year), where
  // the page has it: the line on up to which day Shopify's sales are checked, or why they are AutoCount's.
  function askView(book, year, sales, checked) {
    return Object.assign(checked ? { shopify_check: checked(year) } : {}, { year: year, unit: "S$ net sales a month, without GST", sales_from: SALES_FROM, source: "typed by a person on the Sales targets page", months: monthsOf(year).map(function (ym) {
      var o = { month: ym, targets: {}, total_target: null, net_sales_so_far: null }, t = monthTotal(book, ym), n = sales(ym);
      COLUMNS.forEach(function (c) { var v = val(book, ym + "|" + c); if (v !== null) o.targets[label(c)] = v / 100; });
      if (t !== null) o.total_target = t / 100;
      if (n !== null) o.net_sales_so_far = n.total / 100;
      return o;
    }), rule: "A month without a target is not a target of 0. total_target is null unless every channel has a target." });
  }

  /* make(env): what desk(env) needs, and
   *   esc, timeOf(iso), how(notes) the box "How this is worked out"; phone() is the screen a phone's; sales(ym) -> monthSales(...);
   *   profiles(ids) -> promise of { id: { name } }; draw() draws the view again;
   *   after(draw) draws once the press that is under way has done its work; show(element) brings it on the screen. */
  function make(env) {
    var esc = env.esc, names = {}, asked = {}, open = "", all = false, late = false, d;
    var CHART = "hub-targets", picked = "", channel = "", opened = false, back = "";   // the month and the channel of the chart; what the next drawing shows
    d = desk(Object.assign({}, env, { changed: function () { if (late) env.after(env.draw); else env.draw(); } }));
    var s = d.state;
    function name(id) { return !id ? "somebody who typed it in the Sheet" : names[id] || "Someone"; }
    function who(id) { return id && id === env.me() ? "you" : name(id); }
    function learn() {
      var ids = {};
      d.history().slice(0, all ? undefined : SHORT).concat(d.clashes().map(function (c) { return { by: c.otherBy }; }), s.conflicts).forEach(function (h) { if (h.by && !asked[h.by]) ids[h.by] = asked[h.by] = true; });
      ids = Object.keys(ids);
      if (ids.length) env.profiles(ids).then(function (p) { ids.forEach(function (i) { names[i] = (p && p[i] && p[i].name) || ""; }); env.draw(); }, function () { /* the list says "Someone" */ });
    }
    function btn(act, text, attrs, cls) { return '<button type="button" data-tg="' + act + '"' + (attrs || "") + (cls ? ' class="' + cls + '"' : "") + ">" + esc(text) + "</button>"; }
    function at(k, c) { return ' data-tk="' + esc(k) + '"' + (c === undefined ? "" : ' data-tc="' + (c === null ? "" : c) + '"'); }
    function figure(c) { return c === null ? "none" : show(c); }
    function banner(n, extra) {
      return '<div class="banner' + (n.level ? " " + n.level : "") + '"' + (n === s.note ? ' data-tnote tabindex="-1"' : "") + ' role="' + (n.level === "crit" ? "alert" : "status") + '"><strong>' + esc(n.title) + "</strong>" + (n.detail ? "<span>" + esc(n.detail) + "</span>" : "") +
        (n.list && n.list.length ? "<ul>" + n.list.map(function (l) { return "<li>" + esc(l) + "</li>"; }).join("") + "</ul>" : "") + (extra || "") + "</div>";
    }

    // ---- One box: on the computer in the table, on a phone in the month's card
    function boxState(k) {
      var was = d.was(k), c = d.cents(k);
      if (s.marked[k]) return { cls: "bad", under: "not a figure" };
      return c !== was && c !== undefined ? { cls: "ch", under: was === null ? "was empty" : "was " + show(was) } : { cls: "", under: "" };
    }
    function input(k) {
      var st = boxState(k), id = "tg-" + k.replace(/[^A-Za-z0-9]+/g, "-");
      return '<input type="text" class="tg-box" data-tbox="' + esc(k) + '" inputmode="decimal" autocomplete="off" aria-label="' + esc(nameOf(k)) + '" aria-describedby="' + id + '"' + (st.cls === "bad" ? ' aria-invalid="true"' : "") +
        ' value="' + esc(d.value(k)) + '"><small id="' + id + '" class="tg-was">' + esc(st.under) + "</small>";
    }
    function every(c) { return '<input type="text" class="tg-box" data-tevery="' + esc(c) + '" inputmode="decimal" autocomplete="off" aria-label="' + esc(c) + ', every empty month" value="' + esc(s.every[c] || "") + '">'; }
    function whole(c) { return show(Math.round(c / 100) * 100); }
    function percent(v) { return (v * 100).toFixed(1) + "%"; }
    function month(ym) {
      var t = d.total(ym), n = env.sales(ym);
      return { total: t === null ? "-" : show(t), sales: n === null ? "-" : whole(n.total), of: n === null || !t ? "-" : percent(n.total / t) };
    }
    function table(editing) {
      var th = function (t, two) { return '<th class="n' + (two ? " two" : "") + '" data-nosort scope="col">' + esc(t) + "</th>"; };
      return '<div class="scroll' + (editing ? "" : XC.away(CHART)) + '"><table id="targets" class="tg' + (editing ? " edit" : "") + '" data-tkey="targets"' + (editing ? " data-noexport" : "") + ' data-ttitle="Sales targets ' + s.year + '"><thead><tr><th data-nosort scope="col">Month</th>' +
        COLUMNS.map(function (c) { return th(label(c), TWO[c]); }).join("") + th("Total") + (editing ? "" : th("Net sales so far") + th("Of target")) + "</tr></thead><tbody>" +
        (editing ? '<tr class="every"><td>Every empty month</td>' + COLUMNS.map(function (c) { return '<td class="n' + (TWO[c] ? " two" : "") + '">' + every(c) + "</td>"; }).join("") + "<td></td></tr>" : "") +
        monthsOf(s.year).map(function (ym) {
          var m = month(ym);
          return "<tr><td>" + monthName(ym) + (d.over(ym) ? ' <span class="muted">over</span>' : "") + "</td>" + COLUMNS.map(function (c) {
            var k = ym + "|" + c, two = TWO[c] ? " two" : "";
            return editing ? '<td class="n' + two + '" data-tcell="' + esc(k) + '" data-tst="' + boxState(k).cls + '">' + input(k) + "</td>" : '<td class="n' + two + '">' + (d.was(k) === null ? '<span class="muted">-</span>' : show(d.was(k))) + "</td>";
          }).join("") + '<td class="n t" data-ttotal="' + ym + '">' + m.total + "</td>" + (editing ? "" : '<td class="n">' + m.sales + '</td><td class="n">' + m.of + "</td>") + "</tr>";
        }).join("") + "</tbody></table></div>";
    }
    function card(id, title, right, body) {
      var on = open === id;
      return '<div class="tg-card' + (on ? " on" : "") + '">' + btn("open", "", ' data-tm="' + id + '" aria-expanded="' + on + '"', "tg-top").replace("></button>", "><b>" + esc(title) + "</b><span" + (id === "every" ? "" : ' data-ttotal="' + id + '"') + ">" + esc(right) + "</span></button>") + (on ? body() : "") + "</div>";
    }
    function cards(editing) {
      var row = function (c, cell, st) { return '<div class="tg-f' + (TWO[c] ? " two" : "") + '"' + (st || "") + "><span>" + esc(label(c)) + "</span><div>" + cell + "</div></div>"; };
      return '<div class="tg-cards">' + (editing ? card("every", "Every empty month", "Fill", function () { return COLUMNS.map(function (c) { return row(c, every(c)); }).join(""); }) : "") + monthsOf(s.year).map(function (ym) {
        var m = month(ym);
        return card(ym, monthName(ym) + (d.over(ym) ? ", over" : ""), "Total " + m.total, function () {
          return COLUMNS.map(function (c) { var k = ym + "|" + c; return editing ? row(c, input(k), ' data-tcell="' + esc(k) + '" data-tst="' + boxState(k).cls + '"') : row(c, d.was(k) === null ? "-" : show(d.was(k))); }).join("") +
            (editing ? "" : row("Net sales so far", m.sales) + row("Of target", m.of));
        });
      }).join("") + "</div>";
    }
    function unsaved() { var n = d.changes().length; return "<b>" + plural(n, "change") + "</b> not saved"; }
    function saveBar() {
      if (s.dropping) return '<div class="tg-save"><span role="alert">What you typed is not saved. Drop it?</span><div>' + btn("drop", "Drop it") + btn("stay", "Go on typing", "", "primary") + "</div></div>";
      return '<div class="tg-save"><span data-tcount role="status">' + unsaved() + "</span><div>" + btn("check", "Check and save", "", "primary") + btn("cancel", "Cancel") + "</div></div>";
    }

    // ---- The chart: each channel's sales against its own target in one month, and one channel month by month
    function dollars(c) { var r = Math.round(c / 100) * 100; return (r < 0 ? "-S$" : "S$") + show(Math.abs(r)); }
    function thisMonth() { return env.now().slice(0, 7); }
    // The month picked; else the newest one with sales, this month before a finished day in a year without any, or January.
    function chartMonth() {
      var ms = monthsOf(s.year);
      if (ms.indexOf(picked) >= 0) return picked;
      return ms.filter(function (ym) { return env.sales(ym) !== null; }).pop() || (ms.indexOf(thisMonth()) >= 0 ? thisMonth() : ms[0]);
    }
    // One channel in one month, or all of them (c is ""): its figures, and why there is no bar when there is none.
    function stand(c, ym) {
      var n = env.sales(ym), v = n ? (c ? n.of(c) : n.total) : null, t = c ? d.was(ym + "|" + c) : d.total(ym), name = c || "All channels", share = v !== null && t ? v / t : null;
      var none = v !== null ? "" : n || ym < thisMonth() ? "No figure" : ym > thisMonth() ? "Not started" : "No finished day yet";
      var parts = v !== null && TWO[c] && n.of(TWO[c][0]) !== null ? TWO[c] : [];
      var tip = [none || dollars(v), name + ", " + (n && n.part ? (n.day > 1 ? "1 to " : "") + n.day + " " + monthName(ym) + (ym < thisMonth() ? ", later days are not in yet" : ", still running") : monthName(ym))];
      if (none === "No figure") tip.push(n ? "The Hub has no figure for this channel alone. This is not zero." : "The Hub does not hold this month from its first day. This is not zero.");
      if (share === null) tip.push(t === null ? "No target yet" : "The target is S$" + show(t));
      else tip.push(percent(share) + " of the target S$" + show(t), v === t ? "Exactly on target" : v > t ? dollars(v - t) + " over target" : dollars(t - v) + (n.part ? " to go" : " short"));
      parts.forEach(function (p) { var own = d.was(ym + "|" + p); tip.push(p + " " + dollars(n.of(p)) + (own === null ? "" : ", own target S$" + show(own))); });
      return { name: name, sales: v, target: t, share: share, none: none, tip: tip, part: !!n && n.part, parts: parts, pace: n && n.part ? n.day / n.days : null,
        segs: v === null ? [] : parts.length ? parts.map(function (p) { return { v: n.of(p), c: COLOUR[p] }; }) : [{ v: v, c: COLOUR[c] || "rest" }] };
    }
    function chartRow(c, ym) {
      var x = stand(c, ym), none = x.none || (x.target === null ? "No target yet" : x.target ? "" : "Target is 0"), good = x.share !== null && x.share >= (x.pace === null ? 1 : x.pace);
      var row = { key: c || "all", name: x.name, tip: x.tip, none: none, part: x.part, value: x.share === null ? "-" : percent(x.share), stand: x,
        sub: x.sales === null ? (x.target === null ? "No target yet" : "Target S$" + show(x.target)) : x.target === null ? dollars(x.sales) + " sold" : dollars(x.sales) + " of S$" + show(x.target),
        segs: none ? [] : x.segs.map(function (g) { return { v: g.v / x.target, c: g.c }; }) };
      if (!none) {
        row.state = x.pace === null ? { level: good ? "ok" : "warn", text: good ? "Target met" : "Short" } : { level: good ? "ok" : "warn", text: good ? "On pace" : "Behind pace" };
        row.marks = [{ at: 1 }].concat(x.pace === null ? [] : { at: x.pace, look: "pace" });
      }
      if (c) row.open = channel === c; else row.total = true;
      return row;
    }
    function sumLine(ym, rows) {
      var n = env.sales(ym), all = stand("", ym), said = "All channels: " + (n ? dollars(n.total) : ""), after = n && n.part ? " after " + n.day + " of " + n.days + " days" : "", own = rows.filter(function (r) { return r.stand.share !== null; });
      if (!n) return ym > thisMonth() ? monthName(ym) + " has not started." : ym === thisMonth() ? monthName(ym) + " has no finished day yet." : "The Hub does not hold " + monthName(ym) + " from its first day, so there are no sales to compare.";
      if (all.target === null) return said + after + ". There is no total target yet: not every channel has one.";
      if (all.share === null) return said + " of S$0" + after + ".";
      return said + " of S$" + show(all.target) + ", " + percent(all.share) + " of target" + after + (after ? " (even pace " + percent(all.pace) + ")." : ". " + own.filter(function (r) { return r.stand.share >= 1; }).length + " of " + own.length + " met their target.");
    }
    // What the marks mean, for the legend.
    function partKeys(parts) { return parts.map(function (p) { return { c: COLOUR[p], text: p }; }); }
    function openKey(ym) { return { c: "rest", look: "part", text: ym < thisMonth() ? "Not every day is in yet" : "Month still running" }; }
    function detail(c) {
      var ms = monthsOf(s.year).filter(function (ym) { return ym <= thisMonth(); }), held = ms.map(function (ym) { return stand(c, ym); }), from = held.findIndex(function (x) { return x.sales !== null; });
      return '<div class="tg-detail"><div class="tg-bar"><h4>' + esc(c) + ", month by month</h4>" + btn("shut", "Close") + "</div>" + (from < 0 ? "<p>The Hub holds no sales of " + s.year + ".</p>"
        : (from ? '<p class="small muted">The Hub holds sales from ' + monthName(ms[from]) + " on.</p>" : "") + XC.columns({ id: CHART + "-months", label: c + ", net sales by month", axis: XC.money, items: held.slice(from).map(function (x, i) {
          return { key: ms[from + i], name: monthName(ms[from + i]).slice(0, 3), tip: x.tip, none: x.none, part: x.part, segs: x.segs, figure: x.none ? "" : XC.money(x.sales) };
        }) }) + XC.legend(partKeys((held.filter(function (x) { return x.parts.length; })[0] || { parts: [] }).parts).concat(
          held.reduce(function (keys, x, i) { return x.part ? [openKey(ms[i])] : keys; }, []), held.slice(from).some(function (x) { return x.none; }) ? { look: "none", text: "No figure" } : []))) + "</div>";
    }
    function chart(ym) {
      var list = counted(function (c) { return d.was(ym + "|" + c); });
      if (list.indexOf(channel) < 0) channel = "";
      var rows = list.map(function (c) { return chartRow(c, ym); }), all = rows.concat(chartRow("", ym)), n = env.sales(ym), some = function (f) { return all.some(f); }, part = !!n && n.part, keys = [];
      if (some(function (r) { return r.marks; })) keys.push({ look: "line", text: "Target" });
      if (keys.length && part) keys.push({ look: "pace", text: "Even pace to " + n.day + " " + monthName(ym).slice(0, 3) });
      rows.forEach(function (r) { if (!r.none) keys = keys.concat(partKeys(r.stand.parts)); });
      if (part) keys.push(openKey(ym));
      if (some(function (r) { return r.none; })) keys.push({ look: "none", text: "No target or no figure" });
      return '<p class="tg-sum say">' + esc(sumLine(ym, rows)) + "</p>" + XC.rows({ id: CHART, label: "Net sales against target by channel, " + monthName(ym), max: 1.2, items: all, axis: [{ at: 1, text: "Target" }, { at: 0, text: "0%" }, { at: 0.5, text: "50%" }] }) +
        XC.legend(keys) + (channel ? detail(channel) : "");
    }
    function monthPick(ym) {
      return '<label>Month <select data-tmonth>' + monthsOf(s.year).map(function (m) {
        return '<option value="' + m + '"' + (m === ym ? " selected" : "") + ">" + monthName(m).slice(0, 3) + (m === thisMonth() ? ", so far" : m > thisMonth() ? ", not started" : "") + "</option>";
      }).join("") + "</select></label>";
    }

    // ---- The list before a save, and the boxes somebody else changed
    function listed(head, rows) { return '<div class="scroll"><table class="tg-list" data-noexport><thead><tr>' + head.map(function (h, i) { return "<th" + (i > 1 && i < 4 ? ' class="n"' : "") + ' data-nosort scope="col">' + h + "</th>"; }).join("") + "</tr></thead><tbody>" + rows.join("") + "</tbody></table></div>"; }
    function checkHtml() {
      var list = d.changes(), over = list.filter(function (c) { return c.over; }).length, busy = s.mode === "saving", off = busy ? " disabled" : "";
      return '<h3 tabindex="-1" data-tfocus>' + (busy ? "Saving " : "Save ") + plural(list.length, "change") + (busy ? "" : "?") + "</h3>" +
        (over ? banner({ level: "", title: (over === 1 ? "One change is" : over + " changes are") + " for a month that is over.", detail: "Save " + (over === 1 ? "it" : "them") + " anyway? The list of changes will show it." }) : "") +
        '<div class="tg-save top"><span role="status">' + (busy ? "Looking at the Sheet, adding the rows and reading them back." : "") + "</span><div>" + btn("save", busy ? "Saving\u2026" : over ? "Save anyway" : "Save", off, "primary") + btn("back", "Back to the boxes", off) + "</div></div>" +
        listed(["Month", "Channel", "Before", "After"], list.map(function (c) { return "<tr><td>" + monthName(c.key) + (c.over ? ' <span class="muted">over</span>' : "") + "</td><td>" + esc(label(c.key.split("|")[1])) + '</td><td class="n">' + figure(c.was) + '</td><td class="n"><b>' + figure(c.now) + "</b></td></tr>"; }));
    }
    function conflictHtml() {
      return '<h3 tabindex="-1" data-tfocus>Somebody changed ' + (s.conflicts.length === 1 ? "a box" : s.conflicts.length + " boxes") + " while you were typing</h3><p>Nothing is saved yet. Choose for each one.</p>" + s.conflicts.map(function (c) {
        return '<div class="banner"><strong>' + esc(nameOf(c.key)) + " was changed by " + esc(who(c.by)) + (c.at ? ", " + esc(env.timeOf(c.at)) : "") + "</strong><span>From " + figure(c.was) + " to " + figure(c.theirs) + ". You typed " + figure(c.mine) + '.</span><div class="tg-acts">' +
          btn("theirs", "Keep theirs: " + figure(c.theirs), at(c.key)) + btn("mine", "Use mine: " + figure(c.mine), at(c.key)) + "</div></div>";
      }).join("") + "<div>" + btn("back", "Back to the boxes") + "</div>";
    }
    function clashHtml() {
      var by = function (id) { return id ? ", saved by " + name(id) : ""; };
      return d.clashes().map(function (c) {
        return banner({ level: "", title: nameOf(c.key) + ": the last figure did not take the one before it into account.", detail: "Before: " + figure(c.other) + by(c.otherBy) + ". Last: " + figure(c.now) + by(c.by) + ". The last one counts for now. This happens when two people save in the same moment, or when somebody types in the Sheet itself." },
          env.may() ? '<div class="tg-acts">' + btn("settle", "Keep " + figure(c.now), at(c.key, c.now)) + btn("settle", "Use " + figure(c.other), at(c.key, c.other)) + "</div>" : "");
      }).join("");
    }
    function changesHtml() {
      var list = d.history(), some = all ? list : list.slice(0, SHORT), may = env.may();
      if (!list.length) return "";
      var undo = function (h) { return may && h.undo ? btn("undo", h.before === null ? "Take away" : "Put " + show(h.before) + " back", at(h.key, h.before) + ' aria-label="' + esc((h.before === null ? "Take away" : "Put " + show(h.before) + " back") + ": " + nameOf(h.key)) + '"', "linkbtn") : ""; };
      var by = function (h) { return h.by ? '<span data-raw>' + esc(name(h.by)) + "</span>" : "Typed in the Sheet"; };
      return '<div class="tg-log"><h3>Changes</h3><p class="note">Newest first. Nothing is ever lost: a figure that is put back is one more change.</p>' + (env.phone()
        ? "<ul>" + some.map(function (h) { return "<li><b>" + esc(nameOf(h.key)) + "</b><span>" + figure(h.before) + " \u2192 " + figure(h.cents) + '</span><span class="muted">' + by(h) + (h.at ? ", " + esc(env.timeOf(h.at)) : "") + "</span>" + undo(h) + "</li>"; }).join("") + "</ul>"
        : listed(["Month", "Channel", "Before", "After", "Who", "When"].concat(may ? [""] : []), some.map(function (h) {
          return "<tr><td>" + monthName(h.key) + "</td><td>" + esc(label(h.key.split("|")[1])) + '</td><td class="n">' + figure(h.before) + '</td><td class="n">' + figure(h.cents) + "</td><td>" + by(h) + "</td><td>" + esc(h.at ? env.timeOf(h.at) : "") + "</td>" + (may ? "<td>" + undo(h) + "</td>" : "") + "</tr>";
        }))) + (list.length > SHORT ? btn("all", all ? "Show fewer" : "Show all " + list.length + " changes", ' aria-pressed="' + all + '"', "linkbtn") : "") + "</div>";
    }
    function html() {
      var b = s.seen || s.book, editing = s.mode === "edit", may = env.may(), listing = s.mode === "check" || s.mode === "saving" || s.mode === "conflict";
      var out = '<div class="tg-page"><div class="panel-head"><h2>Sales targets</h2></div><p class="say">Net sales per month in S$, <strong>without GST</strong>, after vouchers and returns.</p><p class="small muted">' + esc(SALES_FROM) + "</p>" + (env.checked ? '<p class="facts" data-basis>' + esc(env.checked(s.year)) + "</p>" : "");
      if (!b) return out + "</div>";
      learn();
      if (s.jump) open = s.jump.slice(0, 7);   // on a phone the box that was refused stands in its month's card
      out += (s.note ? banner(s.note) : "") + clashHtml();
      if (b.bad.length) out += banner({ level: "", title: (b.bad.length === 1 ? "Row " : "Rows ") + b.bad.join(", ") + " of the Sheet cannot be read, so " + (b.bad.length === 1 ? "it does" : "they do") + " not count.", detail: "Somebody typed in the Sheet itself. The figure before it counts. Type the right figure here, or ask the automation owner to mend the row." });
      if (listing) return out + (s.mode === "conflict" ? conflictHtml() : checkHtml()) + "</div>";
      var drawn = !editing && XC.view(CHART) === "chart", ym = drawn ? chartMonth() : "";
      out += '<div class="tg-bar"><label>Year <select data-tyear>' + d.years().map(function (y) { return "<option" + (y === s.year ? " selected" : "") + ">" + y + "</option>"; }).join("") + "</select></label>" + (drawn ? monthPick(ym) : "") +
        (may && !editing ? btn("edit", s.mode === "opening" ? "Opening\u2026" : "Edit", s.mode === "opening" ? " disabled" : "", "primary") + '<span class="small muted">The first time, Claude asks you to allow Google Sheets.</span>' : "") + "</div>" +
        (editing ? '<p class="small muted">' + (env.phone() ? "Tap a month to open its boxes." : "Paste a block from Excel into any box, or type one figure in the first row to fill every empty month.") + " An empty box means no target. Type 0 where a channel has none and the Total should still show. A target that includes GST: divide it by 1.09 first.</p>" : "") +
        (editing ? "" : '<div class="tbar"><h3>Sales against target</h3><div class="tbar-r">' + XC.viewSwitch(CHART) + "</div></div>") +
        (!env.phone() ? table(editing) : drawn ? "" : cards(editing)) + (drawn ? chart(ym) : "") + (editing ? saveBar() : "") +
        env.how(["Total: shown when every channel has a target or is part of a \u201ctogether\u201d target. The \u201ctogether\u201d target counts instead of the two of its own.",
          "Net sales so far: what the Hub holds for that month, every channel, on finished days, in whole dollars. \u201c-\u201d means that the Hub does not hold the month from its first day.",
          "Of target: net sales so far \u00f7 Total. It is not adjusted for a month that is still running.",
          "Chart: each channel's net sales so far \u00f7 its own target. Even pace: the days sold \u00f7 the days of the month. On pace: at or over it. A whole month met its target or was short."]) + changesHtml();
      return out + "</div>";
    }

    // ---- Typing: the box in use is never drawn again under the person's hands; only what stands around it changes.
    function around(root, k) {
      var cell = root.querySelector('[data-tcell="' + k + '"]'), st = boxState(k), ym = k.slice(0, 7), n = root.querySelector("[data-tcount]"), t = root.querySelector('[data-ttotal="' + ym + '"]');
      if (cell) {
        cell.setAttribute("data-tst", st.cls); cell.querySelector("small").textContent = st.under;
        if (st.cls === "bad") cell.querySelector("input").setAttribute("aria-invalid", "true"); else cell.querySelector("input").removeAttribute("aria-invalid");
      }
      if (t) t.textContent = (env.phone() ? "Total " : "") + month(ym).total;
      if (n) n.innerHTML = unsaved();
    }
    function mount(root) {
      var caret = null, mode = s.mode, acts = {
        edit: d.edit, check: d.check, back: d.back, save: d.save, cancel: d.cancel, drop: d.drop, stay: d.stay,
        mine: function (b) { d.pick(b.getAttribute("data-tk"), "mine"); }, theirs: function (b) { d.pick(b.getAttribute("data-tk"), "theirs"); },
        settle: function (b) { return d.settle(b.getAttribute("data-tk"), coin(b)); }, undo: function (b) { return d.putBack(b.getAttribute("data-tk"), coin(b)); },
        open: function (b) { var m = b.getAttribute("data-tm"); open = open === m ? "" : m; env.draw(); }, all: function () { all = !all; env.draw(); },
        shut: function () { back = channel; channel = ""; env.draw(); }
      };
      XC.listen(root, CHART, { pick: function (c) { opened = channel !== c; channel = opened ? c : ""; env.draw(); }, view: function () { env.draw(); } });
      function coin(b) { var c = b.getAttribute("data-tc"); return c === "" ? null : +c; }
      function on(type, f) { root.addEventListener(type, function (e) { if (e.target.closest && e.target.closest(".tg-page")) f(e); }); }
      function remember(e) { var k = e.target.getAttribute && e.target.getAttribute("data-tbox"); if (k) caret = { box: e.target, key: k, from: e.target.selectionStart, to: e.target.selectionEnd }; }
      on("click", function (e) { var b = e.target.closest("[data-tg]"); if (b && !b.disabled) acts[b.getAttribute("data-tg")](b); });
      on("input", function (e) { var k = e.target.getAttribute("data-tbox"); if (k) { d.type(k, e.target.value); around(root, k); remember(e); } });
      ["keyup", "pointerup"].forEach(function (t) { on(t, remember); });
      // The box was drawn again while it was in use (a file came in): the caret goes back to where it was.
      on("focusin", function (e) {
        var k = e.target.getAttribute("data-tbox");
        if (k && caret && caret.key === k && caret.box !== e.target && !caret.box.isConnected) e.target.setSelectionRange(caret.from, caret.to);
      });
      on("change", function (e) {
        var t = e.target, k = t.getAttribute("data-tbox"), c = t.getAttribute("data-tevery");
        if (t.hasAttribute("data-tyear")) { picked = ""; d.setYear(+t.value); return; }
        if (t.hasAttribute("data-tmonth")) { picked = t.value; env.draw(); return; }
        if (k) { d.leave(k); around(root, k); }
        if (c) { late = true; try { d.fill(c, t.value); } finally { late = false; } }
      });
      on("paste", function (e) {
        var k = e.target.getAttribute("data-tbox"), text = k && e.clipboardData ? e.clipboardData.getData("text/plain") : "";
        if (/\t|[\r\n]+\S/.test(text)) { e.preventDefault(); d.paste(k, text); }
      });
      // After a drawing: a box that was refused, the title of another step, or what a save came to gets the focus, on the screen.
      return function drawn() {
        var from = mode, find = function (q) { return root.querySelector(".tg-page " + q); }, row = back && find('[data-xbc-key="' + CHART + "|" + back + '"]'), months = opened && find(".tg-detail"), e = s.jump ? find('[data-tbox="' + s.jump + '"]') : null, away = !!e;
        mode = s.mode; s.jump = back = ""; opened = false;
        if (row) row.focus({ preventScroll: true });
        if (months) months.scrollIntoView({ block: "nearest" });
        if (!e && from !== mode) {
          e = find("[data-tfocus]") || (from === "look" ? null : find("[data-tnote]")); away = !!e;
          e = e || (mode === "edit" ? !env.phone() && find("[data-tbox]") : mode === "look" && find('[data-tg="edit"]'));
        }
        if (!e) return;
        if (away) env.show(e);
        e.focus({ preventScroll: true });
      };
    }
    return { desk: d, html: html, mount: mount };
  }

  return { TAB: TAB, HEADER: HEADER, COLUMNS: COLUMNS, ymOf: ymOf, cents: cents, show: show, read: read, monthTotal: monthTotal, monthSales: monthSales, toSupplied: toSupplied, block: block, askView: askView, desk: desk, make: make };
});
