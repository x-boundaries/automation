/* XB Performance Hub: the Marketplace report on screen and its kept versions (#292 row 85).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js and hub_report_out.js.
 * tests/test_hub_report.py runs it with Node on made-up data. Pure: no DOM, no network, no clock; the page reads and
 * writes the stored versions and passes the time in.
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
  var api = factory(node ? require("./hub_metrics.js") : root.XBHubMetrics, node ? require("./hub_report_out.js") : root.XBReportOut);
  if (node) module.exports = api;
  else root.XBHubReportView = api;
})(typeof self !== "undefined" ? self : this, function (HM, RO) {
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

  /* make(env): env = the page's own helpers { esc, howBox, dayOf(iso) "3 Dec 2026", timeOf(iso), refCode(code) }. */
  function make(env) {
    var esc = env.esc, NUM = /^(-?[\d,]+(\.\d+)?%?|n\/a)$/;
    function tableHtml(t) {
      var numeric = t.columns.map(function (c, j) { return j > 0 && t.rows.length > 0 && t.rows.every(function (row) { return NUM.test(row.cells[j - 1]); }); });
      var out = '<div class="rtable" data-table="' + esc(t.key) + '"><h3>' + esc(t.title) + "</h3>";
      if (t.note) out += '<p class="note">' + esc(t.note) + "</p>";
      if (t.text) out += "<p>" + esc(t.text) + "</p>";
      if (t.rows.length) {
        out += '<div class="scroll"><table class="report" data-tkey="rpt-' + esc(t.key) + '"><thead><tr>' + t.columns.map(function (c, j) {
          return "<th" + (numeric[j] ? ' class="n"' : "") + ">" + esc(c) + "</th>";
        }).join("") + "</tr></thead><tbody>" + t.rows.map(function (row) {
          return "<tr" + (row.total ? ' class="total"' : "") + "><td data-raw>" + esc(row.label) + "</td>" + row.cells.map(function (c, j) { return "<td" + (numeric[j + 1] ? ' class="n"' : "") + ">" + esc(c) + "</td>"; }).join("") + "</tr>";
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
      }).join("") + "</ul>" + (all && !r.old ? '<p class="facts">Final means the platforms have finished sending the month. A later correction in AutoCount can still change it.</p>' : "");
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
      if (r.trouble) return '<p class="facts">Earlier versions could not be read. The figures below are not affected. Reference: ' + esc(env.refCode(r.trouble)) + ".</p>";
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
    function heading(r) { return r.old ? "Version of " + nameOf(r.old, r.list) + ", not the latest" : "AutoCount sales as of " + env.timeOf(r.asOf); }
    /* html({ view, old (the version on screen, or null), list (versions()), asOf, moved { platform: [ISO] }, ready, canRead,
     * trouble (code), open, all, message, messageLevel }) */
    function html(r) {
      var v = RO.layout(r.view);
      v.tables[0].how = v.notes.concat(v.tables[0].how);   // one box, under the first table
      return '<div class="panel-head"><div class="rhead"><h2>' + esc(v.title) + '</h2><span class="small muted">' + esc(v.unit + " \u00b7 " + heading(r)) + "</span></div></div>" +
        '<div class="report-state">' + statusHtml(r) + versionsHtml(r) + "</div>" +
        (r.old ? '<div class="banner verbar" role="status"><span>You are reading the version of ' + esc(nameOf(r.old, r.list)) + ', not the latest figures.</span><button type="button" data-ver="">Back to the latest</button></div>' : "") +
        (r.message ? '<div class="banner' + (r.messageLevel === "crit" ? " crit" : r.messageLevel === "ok" ? " ok" : "") + '" role="status">' + esc(r.message) + "</div>" : '<div role="status" class="sr"></div>') +
        '<div class="report-body">' + v.tables.map(tableHtml).join("") + "</div>";
    }
    function fileName(r, ext) { return ("Esales report " + HM.monthLabel(r.view.month) + (r.old ? " (version of " + nameOf(r.old, r.list) + ")" : "")).replace(/[:,]/g, "") + "." + ext; }
    return { html: html, heading: heading, fileName: fileName };
  }
  return { readVersions: readVersions, versions: versions, toKeep: toKeep, make: make };
});
