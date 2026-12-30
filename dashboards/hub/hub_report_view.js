/* XB Performance Hub: the Marketplace report on screen and its kept versions (#292 row 85).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js and hub_report_out.js.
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
  var api = node ? factory(require("./hub_metrics.js"), require("./hub_report_out.js"), require("./hub_marketing.js")) : factory(root.XBHubMetrics, root.XBReportOut, root.XBHubMarketing);
  if (node) module.exports = api;
  else root.XBHubReportView = api;
})(typeof self !== "undefined" ? self : this, function (HM, RO, MK) {
  "use strict";
  var ID = /^\d{4}-\d\d(_\d{4}-\d\d-\d\d-\d{4})?$/, SHORT = 10;    // versions listed before "Show all"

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

  /* make(env): env = the page's own helpers { esc, howBox, dayOf(iso) "3 Dec 2026", timeOf(iso), refCode(code) }. */
  function make(env) {
    var esc = env.esc;
    // The plain line of a cost under its name, and in the fees how large it is beside the largest one. A plus is money back.
    function saysHtml(t, row) {
      if (!row.says) return "";
      var size = function (r) { return parseFloat(r.cells[r.cells.length - 1].replace(/,/g, "")) || 0; }, own = size(row), told = t.rows.filter(function (r) { return r.says; }), most = Math.max.apply(null, told.map(function (r) { return Math.abs(size(r)); }));
      return '<span class="says" data-xskip><span>' + (own > 0 && t.key === "expenses" ? "Money back. " : "") + esc(row.says) + "</span></span>" +
        (t.key === "expenses" && own && told.length > 1 ? '<span class="fee-bar' + (own > 0 ? " back" : "") + '" aria-hidden="true"><i style="width:' + (Math.abs(own) / most * 100).toFixed(1) + '%"></i></span>' : "");
    }
    // above: what stands between the table's words and its figures. The marketing costs run down to a margin, so they are not sorted.
    function tableHtml(t, above) {
      var numeric = t.columns.map(function (c, j) { return j > 0 && t.rows.length > 0 && t.rows.every(function (row) { return HM.isFigure(row.cells[j - 1]); }); });
      var out = '<div class="rtable" data-table="' + esc(t.key) + '"><h3>' + esc(t.title) + "</h3>";
      if (t.note) out += '<p class="note">' + esc(t.note) + "</p>";
      if (t.text) out += "<p>" + esc(t.text) + "</p>";
      out += above || "";
      if (t.rows.length) {
        out += '<div class="scroll"><table class="report" data-tkey="rpt-' + esc(t.key) + '"><thead><tr>' + t.columns.map(function (c, j) {
          return "<th" + (numeric[j] ? ' class="n"' : "") + (t.key === "marketing" ? " data-nosort" : "") + ">" + esc(c) + "</th>";
        }).join("") + "</tr></thead><tbody>" + t.rows.map(function (row) {
          return "<tr" + (row.total ? ' class="total"' : "") + "><td data-raw>" + esc(row.label) + saysHtml(t, row) + "</td>" + row.cells.map(function (c, j) { return "<td" + (numeric[j + 1] ? ' class="n"' : "") + ">" + esc(c) + "</td>"; }).join("") + "</tr>";
        }).join("") + "</tbody></table></div>";
      }
      return out + env.howBox(t.how) + "</div>";
    }
    function statusHtml(r) {
      var all = r.view.status.every(function (s) { return s.state === "final"; });
      return '<ul class="rstate">' + r.view.status.map(function (s) {
        var moved = !r.old && s.state === "final" ? (r.moved && r.moved[s.platform]) || [] : [];
        return '<li><span class="pill ' + (s.state === "final" ? "ok" : "warn") + '">' + (s.state === "final" ? "Final" : "Provisional") + "</span> <span>" + esc(RO.statusLine(s)) +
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
    function heading(r) { return r.old ? "Version of " + nameOf(r.old, r.list) + ", not the latest" : r.own && r.own.length ? "From " + r.own.join(" and ") + ", AutoCount's figures of " + env.timeOf(r.asOf) : r.readOn ? "SiteGiant's figures of " + env.dayOf(r.readOn) + ", AutoCount's of " + env.timeOf(r.asOf) : "AutoCount sales as of " + env.timeOf(r.asOf); }
    // Months whose latest figures could not be stored, whatever month or version is on screen.
    function notKeptHtml(failed) {
      var ms = Object.keys(failed || {}).sort();
      if (!ms.length) return "";
      return '<div class="banner" role="status">The latest figures of ' + esc(ms.map(HM.monthLabel).join(" and ")) + " could not be kept as a version. The report itself is not affected. Press Reload to try again. Reference: " +
        esc(ms.map(function (m) { return env.refCode("keep_" + failed[m]); }).filter(function (c, i, a) { return a.indexOf(c) === i; }).join(", ")) + ".</div>";
    }
    /* html({ view, old (the version on screen, or null), list (versions()), asOf, readOn (the day of SiteGiant's figures, or none), own (the platforms' own files that the month is from, or none), moved { platform: [ISO] }, ready, canRead,
     * trouble (code), open, all, notKept (keeper's failed()), costs: { marketing: what the report took as supplied.marketing, months: [the
     * report's months] } or none }) */
    function html(r) {
      var v = RO.layout(r.view);
      v.tables[0].how = v.notes.concat(v.tables[0].how);   // one box, under the first table
      return '<div class="panel-head"><div class="rhead"><h2>' + esc(v.title) + '</h2><span class="small muted">' + esc(v.unit + " \u00b7 " + heading(r)) + "</span></div></div>" +
        '<div class="report-state">' + statusHtml(r) + versionsHtml(r) + "</div>" +
        (r.old ? '<div class="banner verbar" role="status"><span>You are reading the version of ' + esc(nameOf(r.old, r.list)) + ', not the latest figures.</span><button type="button" data-ver="">Back to the latest</button></div>' : "") +
        notKeptHtml(r.notKept) +
        '<div class="report-body">' + v.tables.map(function (t) { return tableHtml(t, t.key === "marketing" && r.costs && !r.old ? MK.monthsHtml(r.costs.marketing, r.costs.months, r.view.month, esc) : ""); }).join("") + "</div>";
    }
    function fileName(r, ext) { return ("Esales report " + HM.monthLabel(r.view.month) + (r.old ? " (version of " + nameOf(r.old, r.list) + ")" : "")).replace(/[:,]/g, "") + "." + ext; }
    return { html: html, heading: heading, fileName: fileName };
  }
  return { readVersions: readVersions, versions: versions, toKeep: toKeep, keeper: keeper, make: make };
});
