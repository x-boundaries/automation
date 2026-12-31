/* XB Performance Hub: the Marketplace report on screen and its kept versions (#292 row 85).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js, hub_report_sum.js and
 * hub_report_out.js. Pairs with hub_report.css.
 * tests/test_hub_report.py runs it with Node on made-up data. No DOM, no network, no clock: the page passes in the
 * store's read and write and the time.
 *
 * The page always shows the latest figures. A version is kept by itself (owner, 24 Dec 2026, INT-AUT292-028): when the
 * Hub's owner opens the Hub and a month's figures differ from the newest kept version, toKeep() returns the copy to
 * store. Stored in the page's own database, one document a version:
 *   <YYYY-MM>                     saved by hand before 24 Dec 2026
 *   <YYYY-MM>_<YYYY-MM-DD-HHMM>   kept by itself; the time is the data's own as-of time, so the same data is kept once
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports;
  var api = node ? factory(require("./hub_metrics.js"), require("./hub_report_out.js"), require("./hub_report_sum.js")) : factory(root.XBHubMetrics, root.XBReportOut, root.XBReportSum);
  if (node) module.exports = api;
  else root.XBHubReportView = api;
})(typeof self !== "undefined" ? self : this, function (HM, RO, RS) {
  "use strict";
  var ID = /^\d{4}-\d\d(_\d{4}-\d\d-\d\d-\d{4})?$/, SHORT = 10, MONTHS = 6;    // versions listed before "Show all"; months drawn

  /* readVersions([{ id, data }]) -> { vers: { month: [{ id, byHand, view }] }, bad: { month: code } }. A stored version is
   * untrusted shared data: it is checked field by field (HM.parseSnapshot) and drawn as text only. */
  function readVersions(docs) {
    var vers = {}, bad = {};
    docs.forEach(function (d) {
      if (!ID.test(d.id)) return;
      var ym = d.id.slice(0, 7);
      try { (vers[ym] = vers[ym] || []).push({ id: d.id, byHand: d.id.length === 7, view: HM.parseSnapshot(d.data, ym) }); }
      catch (e) { bad[ym] = String((e && e.code) || "snapshot_shape"); }
    });
    return { vers: vers, bad: bad };
  }
  /* versions(list, now) -> newest first; after = what changed next, against the next newer version or the figures now. */
  function versions(list, now) {
    var out = (list || []).slice().sort(function (a, b) { return a.view.savedAt < b.view.savedAt ? 1 : a.view.savedAt > b.view.savedAt ? -1 : 0; });
    return out.map(function (v, i) { return Object.assign({ after: RO.changes(v.view, i ? out[i - 1].view : now) }, v); });
  }
  /* toKeep(list, now, { savedAt, dataAsOf, builtAt }) -> { id, doc } to store, or null when nothing needs keeping: the
   * figures are those of the newest version, or the data is not newer than what is kept (an old file never makes one). */
  function toKeep(list, now, meta) {
    var kept = versions(list, now), last = kept[0], t = /^(\d{4}-\d\d-\d\d)T(\d\d):(\d\d)/.exec(String(meta.dataAsOf || ""));
    if (!t || (last && (last.after.same || last.view.dataAsOf >= meta.dataAsOf))) return null;
    var id = now.month + "_" + t[1] + "-" + t[2] + t[3];
    return kept.some(function (v) { return v.id === id; }) ? null : { id: id, doc: HM.reportSnapshot(now, meta) };
  }

  /* keeper({ has(id) -> promise of true or false, put(id, doc) -> promise, changed() }): stores the versions toKeep() asks
   * for and remembers, for each month, a save that failed.
   *   run(job)     job = { months, live() still the data on screen, one(month) toKeep()'s answer, or undefined when the
   *                month's kept versions cannot be read }. One month's failure never stops the others.
   *   failed()     { month: code }. A month leaves it only when it is stored (or nothing needs storing any more) or on
   *                reset(); a run or a save of another month never clears it.
   *   reset()      at a load or Reload: every month may be tried again. A run on its way then says nothing more.
   * A version is tried once for each load, so a store that refuses is not asked again and again. */
  function keeper(store) {
    var bad = {}, tried = {}, turn = 0, busy = false, next = null;
    function set(ym, code) { if (bad[ym] === code) return; if (code) bad[ym] = code; else delete bad[ym]; store.changed(); }
    async function month(ym, job, mine) {
      try {
        var one = job.one(ym);
        if (one === undefined || (one && tried[one.id])) return;
        if (one) {
          tried[one.id] = true;
          var there = await store.has(one.id);
          if (mine !== turn || !job.live()) return;
          if (!there) await store.put(one.id, one.doc);
        }
        if (mine === turn) set(ym);
      } catch (e) { if (mine === turn) set(ym, String((e && e.code) || "unavailable")); }
    }
    async function run(job) {
      if (busy) { next = job; return; }
      busy = true;
      try {
        for (var mine = turn, i = 0; i < job.months.length && mine === turn && job.live(); i++) await month(job.months[i], job, mine);
      } finally { busy = false; }
      if (next) { var again = next; next = null; await run(again); }
    }
    return { run: run, failed: function () { return Object.assign({}, bad); }, reset: function () { turn++; bad = {}; tried = {}; } };
  }

  /* make(env): env = the page's own helpers { esc, howBox, dayOf(iso) "3 Dec 2026", timeOf(iso), refCode(code), split: the bar of xb_charts.js }. */
  function make(env) {
    var esc = env.esc;
    function key(c) { return '<i class="xbc-key" aria-hidden="true" style="--c:var(--xbc-' + c + ')"></i>'; }
    function shop(name) { return key(String(name).toLowerCase().replace(/[^a-z]/g, "")) + esc(name); }
    function size(row) { return Math.abs(RS.cents(row.cells[row.cells.length - 1]) || 0); }
    function told(t) { return t.rows.filter(function (row) { return row.says; }); }
    // The plain line of a cost under its name, and how large it is beside the largest one of the fees and the marketing costs.
    function saysHtml(t, row, most) {
      if (!row.says) return "";
      return '<span class="says" data-xskip>' + (row.back ? "Money back. " : "") + esc(row.says) + "</span>" +
        (most && size(row) ? '<span class="fee-bar' + (row.back ? " back" : t.key === "marketing" ? " spend" : "") + '" aria-hidden="true"><i style="width:' + (size(row) / most * 100).toFixed(1) + '%"></i></span>' : "");
    }
    // most: the largest cost of the report, for the bars of the lines behind the sum.
    function tableHtml(t, most) {
      var numeric = t.columns.map(function (c, j) { return j > 0 && t.rows.length > 0 && t.rows.every(function (row) { return HM.isFigure(row.cells[j - 1]); }); }), last = t.columns.length - 1;
      var out = '<div class="rtable" data-table="' + esc(t.key) + '"><h3' + (most !== undefined && !t.rows.length ? ' class="rs-band"' : "") + ">" + esc(t.title) + "</h3>";
      if (t.note) out += '<p class="note">' + esc(t.note) + "</p>";
      if (t.text) out += "<p>" + esc(t.text) + "</p>";
      if (t.rows.length) {
        out += '<div class="scroll"><table class="report" data-tkey="rpt-' + esc(t.key) + '"><thead><tr>' + t.columns.map(function (c, j) {
          return "<th" + (numeric[j] ? ' class="n"' : "") + (most !== undefined ? " data-nosort" : "") + ">" + (most !== undefined && j && j < last ? shop(c) : esc(c)) + "</th>";
        }).join("") + "</tr></thead><tbody>" + t.rows.map(function (row) {
          return "<tr" + (row.total ? ' class="total"' : "") + "><td data-raw>" + esc(row.label) + saysHtml(t, row, most) + "</td>" + row.cells.map(function (c, j) { return "<td" + (numeric[j + 1] ? ' class="n"' : "") + ">" + esc(c) + "</td>"; }).join("") + "</tr>";
        }).join("") + "</tbody></table></div>";
      }
      return out + env.howBox(t.how) + "</div>";
    }
    function pill(final, no) { return '<span class="pill ' + (final ? "ok" : "warn") + '">' + (final ? "Final" : no) + "</span> "; }

    // ---- The sum (hub_report_sum.js): the end figure, S$100 of sales, the four boxes, the lines behind them, then the months.
    function whole(cells) { return cells[cells.length - 1]; }
    function topHtml(r, v) {
      var o = v.sum, line = o.main.line, m = RS.state(o);
      return '<div class="rs-top"><div><h2>' + esc(v.title) + '</h2><p class="rs-big">' + esc(RS.money(whole(line.cells))) + " <span>" + esc(whole(line.pct) + " of S$" + whole(o.sales) + " sales") + '</span></p><div class="rs-state">' +
        "<p>" + pill(m.final, m.name) + "<span>" + esc(m.text) + "</span></p>" + statusHtml(r) + v.faults.map(function (t) { return '<p class="facts" data-keep>' + esc(t) + "</p>"; }).join("") +
        '<div class="rs-from"><span class="muted">' + esc(v.unit + ". " + heading(r)) + ".</span>" + versionsHtml(r) + "</div></div></div>" +
        '<div class="rs-each">' + o.names.slice(0, -1).map(function (n, i) { return "<div><span>" + esc(n) + "</span><b>" + esc(line.cells[i]) + "</b><span>" + esc(line.pct[i]) + "</span></div>"; }).join("") + "</div></div>";
    }
    function hundredHtml(o) {
      var parts = RS.hundred(o);
      if (parts.some(function (p) { return p.v === null; })) return "";
      return '<div class="rs-hundred" role="group" aria-label="Of every S$100 sold: ' + parts.map(function (p) { return p.name + " " + p.text; }).join(", ") + '"><h3>Where S$100 of sales goes</h3>' +
        env.split({ items: parts.map(function (p) { return { v: p.v, c: p.key, name: p.name, text: p.text, loss: p.v < 0 }; }) }) + "</div>";
    }
    function boxesHtml(o) {
      var each = function (l) { return o.names.slice(0, -1).map(function (n, i) { return '<div class="rs-of"><span>' + shop(n) + "</span><b>" + esc(l.cells[i]) + "</b><em>" + esc(l.pct[i] === RS.NOT_IN ? "" : l.pct[i]) + "</em></div>"; }).join(""); };
      var there = function (l) { return RS.cents(whole(l.cells)) !== null; }, some = function (l) { return l.cells.some(function (c) { return RS.cents(c) !== null; }); };
      var box = function (cls, name, l, open, more) {
        return '<div class="rs-box' + cls + '"><h3>' + esc(name) + '</h3><p class="t">' + (there(l) ? esc(whole(l.cells)) + " <span>" + esc(whole(l.pct)) + " of sales</span>" : open) + "</p>" + (some(l) ? each(l) : "") + (more || "") + "</div>";
      };
      var sign = function (s, word) { return '<div class="rs-sign"><span aria-hidden="true">' + s + '</span><span class="sr">' + word + "</span></div>"; };
      return '<div class="rs-sum">' + box("", "Profit before fees", o.before) + sign("\u2212", "less") + box("", "Platform fees", o.fees) + sign("\u2212", "less") +
        box("", "Marketing", o.spend, RS.NOT_IN, there(o.spend) ? "" : '<p class="say">No sum is shown until every cost of the month is in.</p>') + sign("=", "is") +
        box(o.done ? " end" : " open", RS.END, o.end, RS.NOT_IN, '<div class="rs-before"><p>' + esc(RS.AFTER) + ": <b>" + esc(whole(o.after.cells)) + "</b> (" + esc(whole(o.after.pct)) + ")</p>" + each(o.after) + "</div>") + "</div>";
    }
    function linesHtml(v) {
      var t = {}, most = 0, all = 0;
      v.tables.forEach(function (x) { t[x.key] = x; if (x.key === "expenses" || x.key === "marketing") told(x).forEach(function (row) { all++; most = Math.max(most, size(row)); }); });
      if (all < 2) most = 0;     // one cost alone has nothing to compare with
      return '<div class="rs-lines">' + tableHtml(bare(t.before), 0) + tableHtml(bare(t.expenses), most) + (t.marketing ? tableHtml(bare(t.marketing), most) : "") + "</div>";
    }
    function bare(t) { return Object.assign({}, t, { note: "", how: [] }); }
    // A cost under its platform's name does not say that name again: "Shopee ads" -> "ads", "Lazada's programme fee" -> "programme fee".
    function shortly(label, shop) { return [shop + "'s ", shop + " "].reduce(function (t, lead) { return t.indexOf(lead) === 0 ? t.slice(lead.length) : t; }, label); }
    /* The months, newest first, the picked one always among them: one table with its bar, and the three figures of the sum that the
     * month ends with. A figure that is not there says so. On a phone the figures stand under the bar with their names.
     * months: [{ month, view }], the views as the report takes them. */
    function monthsHtml(months, month) {
      var list = months.slice().sort(function (a, b) { return a.month < b.month ? 1 : -1; }).filter(function (m, i) { return i < MONTHS || m.month === month; }).map(function (m) { return { month: m.month, o: RS.of(m.view) }; }).filter(function (m) { return m.o; });
      var most = Math.max.apply(null, [1].concat(list.map(function (m) { return RS.cents(whole(m.o.after.cells)); })));
      var bar = function (cls, c, cents) { return cents > 0 ? '<i class="xbc-bar' + cls + '" style="width:' + (cents / most * 100).toFixed(1) + "%;--c:var(--xbc-" + c + ')"></i>' : ""; };
      var heads = [["Profit after fees", ""], ["Marketing", key("spend")], ["Left after marketing", key("left")]];
      var figure = function (i, l) { var c = RS.cents(whole(l.cells)); return '<td class="n' + (c === null ? " none" : c < 0 ? " neg" : "") + '" role="cell"><span class="rs-name" aria-hidden="true">' + heads[i][1] + heads[i][0] + "</span>" + esc(whole(l.cells)) + "</td>"; };
      return '<h3>Month by month</h3><div class="scroll"><table class="report rs-months" role="table" data-tkey="rpt-months"><thead role="rowgroup"><tr role="row"><th role="columnheader" data-nosort>Month</th><th role="columnheader" data-nosort><span class="sr">Marketing by platform</span></th>' +
        heads.map(function (h) { return '<th class="n" role="columnheader" data-nosort>' + h[1] + h[0] + "</th>"; }).join("") + '</tr></thead><tbody role="rowgroup">' + list.map(function (m) {
        var o = m.o, rows = o.marketing ? o.marketing.rows : [], after = RS.cents(whole(o.after.cells)), end = RS.cents(whole(o.end.cells)), state = RS.state(o);
        var says = o.done ? "" : (rows.length ? "Not all marketing costs of " + HM.monthLabel(m.month) + " are in yet." : "The marketing costs of " + HM.monthLabel(m.month) + " are not in yet.");
        var parts = !rows.length ? "" : o.names.slice(0, -1).map(function (n, i) {
          var own = rows.filter(function (x) { return x.says && RS.cents(x.cells[i]) !== null; });
          return "<span>" + esc(n) + " <b>" + esc(o.spend.cells[i]) + "</b>" + (own.length ? " (" + own.map(function (x) { return esc(shortly(x.label, n)) + (own.length > 1 ? " " + esc(RS.turn(x.cells[i])) : ""); }).join(", ") + ")" : "") + "</span>";
        }).join(" \u00b7 ");
        return '<tr role="row"' + (m.month === month ? ' class="sel" aria-current="true"' : "") + '><td class="rs-m" role="cell"><b>' + esc(HM.monthLabel(m.month)) + "</b>" + pill(state.final, state.name) + '</td><td class="rs-b" role="cell">' +
          '<div class="rs-bar" aria-hidden="true">' + (o.done ? bar("", "left", end) + bar("", "spend", RS.cents(whole(o.spend.cells))) : bar(" part", "left", after)) + "</div><p>" + [parts, says].filter(Boolean).join("</p><p>") + "</p></td>" + figure(0, o.after) + figure(1, o.spend) + figure(2, o.end) + "</tr>";
      }).join("") + "</tbody></table></div>" + '<p class="facts">S$ without GST, Shopee and Lazada together. A striped bar is the profit after fees of a month whose marketing costs are not all in yet.</p>';
    }
    function statusHtml(r) {
      var all = r.view.status.every(function (s) { return s.state === "final"; });
      return '<ul class="rstate">' + r.view.status.map(function (s) {
        var moved = !r.old && s.state === "final" ? (r.moved && r.moved[s.platform]) || [] : [];
        return '<li>' + pill(s.state === "final", "Provisional") + "<span>" + esc(RO.statusLine(s)) +
          (moved.length ? ", corrected on " + esc(moved.map(env.dayOf).join(" and ")) : "") + "</span></li>";
      }).join("") + "</ul>" + (all && !r.old ? '<p class="facts">Final means the month\'s figures are in. A later correction can still change them.</p>' : "");
    }
    // The day a version was kept, with the time where two were kept on one day.
    function nameOf(v, list) {
      var day = env.dayOf(v.view.savedAt);
      return list.filter(function (x) { return env.dayOf(x.view.savedAt) === day; }).length > 1 ? env.timeOf(v.view.savedAt) : day;
    }
    function lines(a) { return "<ul>" + a.map(function (l) { return "<li>" + esc(l) + "</li>"; }).join("") + "</ul>"; }
    function changesHtml(c, next) {
      if (c.same) return "<p>" + (next ? "The same as " + esc(next) : "Nothing has changed since") + ".</p>";
      return "<p>" + (next ? "What changed by " + esc(next) : "What has changed since") + ":</p>" + lines(c.main.length ? c.main : c.more) +
        (c.main.length && c.more.length ? "<details><summary>" + c.more.length + " smaller change" + (c.more.length === 1 ? "" : "s") + "</summary>" + lines(c.more) + "</details>" : "");
    }
    function versionsHtml(r) {
      if (r.trouble) return '<p class="facts">Earlier versions could not be read, so no new one is kept either. The figures below are not affected. Reference: ' + esc(env.refCode(r.trouble)) + ".</p>";
      if (r.canRead === false) return '<p class="facts">Earlier versions are kept for the Hub\'s owner only.</p>';
      if (!r.list.length) return r.ready ? '<p class="facts">No earlier version of ' + esc(HM.monthLabel(r.view.month)) + " is kept yet.</p>" : "";
      var shown = r.all ? r.list : r.list.slice(0, SHORT);
      return '<details class="vers"' + (r.open ? " open" : "") + "><summary>Earlier versions (" + r.list.length + ")</summary>" +
        '<p class="facts">A version is kept by itself when the Hub\'s owner opens the Hub and the figures have changed.</p><ol>' + shown.map(function (v, i) {
          var name = nameOf(v, r.list);
          return '<li><div class="vhead"><strong>' + esc(name) + '</strong><span class="muted">' + (v.byHand ? "saved by hand" : "kept by itself") + "</span>" +
            (r.old && r.old.id === v.id ? '<span class="pill">Shown below</span>' : '<button type="button" class="link" data-ver="' + esc(v.id) + '" aria-label="Open the version of ' + esc(name) + '">Open</button>') + "</div>" +
            changesHtml(v.after, i ? nameOf(r.list[i - 1], r.list) : "") + "</li>";
        }).join("") + "</ol>" + (shown.length < r.list.length ? '<button type="button" class="link" data-allvers>Show all ' + r.list.length + " versions</button>" : "") + "</details>";
    }
    /* What else the month's figures hold, for the reader who wants it: the orders and the vouchers and discounts of each platform. On screen and in a
     * table of its own only: the report's tables, its email, its files and its kept versions stay as they are.
     * m: the month of the figures on screen { platforms: { name: { orders } }, whole, discount_items: [{ name, by_platform }], held_orders, sitegiant }. */
    function moreHtml(m, label) {
      var ps = Object.keys(m.platforms), minus = function (c) { return c < 0 ? " neg" : ""; }, cents = function (v) { return Math.round((v || 0) * 100); };
      var table = function (key, title, first, rows) {
        return "<h3>" + esc(title) + '</h3><div class="scroll"><table data-tkey="' + key + '" data-ttitle="' + esc(title) + '"><thead><tr><th>' + first + "</th>" + ps.map(function (n) { return '<th class="n">' + esc(n) + "</th>"; }).join("") + '<th class="n">Total</th></tr></thead><tbody>' + rows + "</tbody></table></div>";
      };
      var money = function (name, vals, total) { return "<tr" + (total ? ' class="total"' : "") + "><td>" + esc(name) + "</td>" + vals.concat(vals.reduce(function (a, b) { return a + b; }, 0)).map(function (c) { return '<td class="n' + minus(c) + '">' + HM.formatCents(c) + "</td>"; }).join("") + "</tr>"; };
      var count = function (n) { return '<td class="n">' + (n === null || n === undefined ? "n/a" : n.toLocaleString("en-SG")) + "</td>"; }, list = m.discount_items || [];
      var held = ps.filter(function (n) { return (m.sitegiant || []).indexOf(n) < 0 && (m.held_orders || {})[n]; }).map(function (n) { return '<p class="note">' + esc(n + ": " + m.held_orders[n].text) + "</p>"; }).join("");
      return '<details class="more"><summary>Orders, vouchers and discounts, ' + esc(label) + '</summary><div class="more-body stack">' +
        table("rpt-orders", "Orders, " + label, "Shopee and Lazada", "<tr><td>Orders</td>" + ps.map(function (n) { return count(m.platforms[n].orders); }).join("") + count(m.whole && m.whole.orders) + "</tr>") + held +
        (list.length ? table("rpt-vouchers", "Vouchers and discounts, " + label, "Voucher or discount", list.map(function (d) { return money(d.name, ps.map(function (n) { return cents(d.by_platform[n]); })); }).join("") +
          money("Total", ps.map(function (n) { return list.reduce(function (a, d) { return a + cents(d.by_platform[n]); }, 0); }), true)) + '<p class="note">S$ without GST. These are inside sales already: sales are after vouchers and discounts.</p>'
          : "<h3>" + esc("Vouchers and discounts, " + label) + '</h3><p class="empty">None this month.</p>') + "</div></details>";
    }
    function heading(r) { return r.old ? "Version of " + nameOf(r.old, r.list) + ", not the latest" : r.own && r.own.length ? "From " + r.own.join(" and ") + ", AutoCount's figures of " + env.timeOf(r.asOf) : r.readOn ? "SiteGiant's figures of " + env.dayOf(r.readOn) + ", AutoCount's of " + env.timeOf(r.asOf) : "AutoCount sales as of " + env.timeOf(r.asOf); }
    // Months whose latest figures could not be stored, whatever month or version is on screen.
    function notKeptHtml(failed) {
      var ms = Object.keys(failed || {}).sort();
      if (!ms.length) return "";
      return '<div class="banner" role="status">The latest figures of ' + esc(ms.map(HM.monthLabel).join(" and ")) + " could not be kept as a version. The report itself is not affected. Press Reload to try again. Reference: " +
        esc(ms.map(function (m) { return env.refCode("keep_" + failed[m]); }).filter(function (c, i, a) { return a.indexOf(c) === i; }).join(", ")) + ".</div>";
    }
    /* html({ view, old (the version on screen, or null), list (versions()), days ("1 to 29 Dec" of a month that still runs), asOf, readOn (the day of SiteGiant's figures, or none), own (the platforms' own files that the month is from, or none), moved { platform: [ISO] }, ready, canRead,
     * trouble (code), open, all, notKept (keeper's failed()), months: [{ month, view }] or none, more: the month of the figures (moreHtml) or none, books: true with a button to its monthly workbooks }) -> the page's parts, one after the other: the sum, the months, the lists.
     * A kept version without the tables of the sum shows the tables it has. */
    function html(r) {
      var v = RO.layout(r.view, false, r.old ? "" : r.days), behind = ["before", "expenses", "marketing"];
      var said = (r.old ? '<div class="banner verbar" role="status"><span>You are reading the version of ' + esc(nameOf(r.old, r.list)) + ', not the latest figures.</span><button type="button" data-ver="">Back to the latest</button></div>' : "") + notKeptHtml(r.notKept);
      if (!v.sum) {
        v.tables[0].how = v.notes.concat(v.tables[0].how);   // one box, under the first table
        return ['<div class="panel-head"><div class="rhead"><h2>' + esc(v.title) + '</h2><span class="small muted">' + esc(v.unit + " \u00b7 " + heading(r)) + "</span></div></div>" +
          '<div class="report-state">' + statusHtml(r) + versionsHtml(r) + "</div>" + said + '<div class="report-body">' + v.tables.map(function (t) { return tableHtml(t); }).join("") + "</div>" + afterHtml(r)];
      }
      var lists = v.tables.filter(function (t) { return behind.indexOf(t.key) < 0; });
      return [said + topHtml(r, v) + hundredHtml(v.sum) + boxesHtml(v.sum) + linesHtml(v) + env.howBox(v.notes.concat(v.how))]
        .concat(r.months && !r.old ? [monthsHtml(r.months, r.view.month)] : [], ['<div class="report-body">' + lists.map(function (t) { return tableHtml(t); }).join("") + "</div>" + afterHtml(r)]);
    }
    function afterHtml(r) {
      var label = HM.monthLabel(r.view.month);
      return (r.more && !r.old ? moreHtml(r.more, label) : "") + (r.books ? '<p class="note"><button type="button" class="linkbtn" data-books="' + esc(r.view.month) + '">Monthly workbooks of ' + esc(label) + "</button></p>" : "");
    }
    function fileName(r, ext) { return ("Esales report " + HM.monthLabel(r.view.month) + (r.old ? " (version of " + nameOf(r.old, r.list) + ")" : "")).replace(/[:,]/g, "") + "." + ext; }
    return { html: html, heading: heading, fileName: fileName };
  }
  return { readVersions: readVersions, versions: versions, toKeep: toKeep, keeper: keeper, make: make };
});
