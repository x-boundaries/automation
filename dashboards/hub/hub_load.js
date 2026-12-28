/* XB Performance Hub: reading the files fast without ever showing half of them (#292 rows 140 and 144, INT-AUT292-039).
 *
 * folderLister({ search, folders, full }): each Google Drive folder is listed once per opening, not once per file.
 *   folders = { folder name: [every title the page reads there] }; search(folderId, titles) -> Promise of file records;
 *   full = the most records one search returns. files(folder, folderId, titles) -> Promise of the folder's records with
 *   those titles. A list that comes back full may be cut short, so then, and for a title not in `folders`, the titles are
 *   asked for on their own.
 *
 * later(files, opts): the files Home does not use. They start straight away, at most opts.limit at a time, while Home is
 *   already on screen. files = [{ key, load }], load() -> Promise. Each file is "loading", "ready" or "failed" on its own:
 *   a view asks state(key) and shows a file's figures only when that file is ready, so nothing is ever worked out from
 *   half the files. opts: { limit, timeoutMs, onChange(key), setTimer, clearTimer }.
 *   -> { state(key) -> { status, value, error }, missing(keys) -> the first of them not ready or null, stop(), done }.
 *   stop() ends it: what still comes back is dropped, and onChange is not called again.
 *
 * SIDE: the files read before Home shows that it can also do without. side(load, opts) reads one of them and never holds up
 *   the Hub: -> { ok, value, error }. Only an error for which opts.locks(error) is true (no access to Google Drive at all)
 *   is still thrown. opts: { locks, timeoutMs, setTimer, clearTimer }.
 * keepsLast(error, had) -> on a Reload: keep the figures that are on screen, all of them, when a side file they were made with
 *   (had) fails for a reason that can pass, such as a dropped connection or a file still syncing. A file that is gone, damaged or
 *   too new does not come back by waiting, so the Hub then opens without it. One that is gone or changed while the night's list still
 *   names it counts as still syncing: the last figures stay and the red line names the file.
 * needs(view) -> the files a view cannot be drawn without. It says so in its place until they are in; the other views stay.
 * No DOM, no network of its own. Tests: tests/test_hub_load.py.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubLoad = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  function fail(code, detail) { var e = new Error(code + (detail ? ": " + detail : "")); e.code = code; return e; }

  function folderLister(cfg) {
    var lists = {};
    return {
      files: async function (folder, id, titles) {
        var known = cfg.folders[folder] || [], asked = titles.every(function (t) { return known.indexOf(t) >= 0; });
        if (asked) {
          var all = await (lists[id] = lists[id] || cfg.search(id, known));
          if (all.length < cfg.full) return all.filter(function (f) { return titles.indexOf(f.title) >= 0; });
        }
        return cfg.search(id, titles);
      }
    };
  }

  function later(files, opts) {
    opts = opts || {};
    var states = {}, next = 0, stopped = false, limit = opts.limit || 3, finish;
    var setTimer = opts.setTimer || function (f, ms) { return setTimeout(f, ms); }, clearTimer = opts.clearTimer || function (t) { clearTimeout(t); };
    var done = new Promise(function (r) { finish = r; }), left = files.length;
    files.forEach(function (f) { if (states[f.key]) throw fail("load_key", f.key); states[f.key] = { status: "loading", value: null, error: null }; });
    function start(f) {
      var over = false, timer = null;
      function end(status, value, error) {
        if (over) return;
        over = true;
        if (timer !== null) clearTimer(timer);
        left--;
        if (!stopped) {
          states[f.key] = { status: status, value: value, error: error };
          run();
          if (opts.onChange) opts.onChange(f.key);
        }
        if (!left) finish();
      }
      if (opts.timeoutMs) timer = setTimer(function () { end("failed", null, fail("timeout")); }, opts.timeoutMs);
      Promise.resolve().then(f.load).then(function (v) { end("ready", v, null); }, function (e) { end("failed", null, e || fail("unknown")); });
    }
    var active = function () { return next - (files.length - left); };
    function run() { while (!stopped && next < files.length && active() < limit) start(files[next++]); }
    run();
    if (!files.length) finish();
    return {
      done: done,
      state: function (key) { if (!states[key]) throw fail("load_key", key); return states[key]; },
      missing: function (keys) { return keys.filter(function (k) { if (!states[k]) throw fail("load_key", k); return states[k].status !== "ready"; }).sort(function (a, b) { return (states[b].status === "failed") - (states[a].status === "failed"); })[0] || null; },
      stop: function () { stopped = true; }
    };
  }

  var SIDE = ["state", "purchasing", "netSales", "shopify"];
  function side(load, opts) {
    var setTimer = opts.setTimer || function (f, ms) { return setTimeout(f, ms); }, clearTimer = opts.clearTimer || function (t) { clearTimeout(t); };
    return new Promise(function (ok, no) {
      var timer = opts.timeoutMs ? setTimer(function () { bad(fail("timeout")); }, opts.timeoutMs) : null;
      function bad(e) {
        if (timer !== null) clearTimer(timer);
        e = e || fail("unknown");
        if (opts.locks(e)) no(e); else ok({ ok: false, value: null, error: e });
      }
      Promise.resolve().then(load).then(function (v) { if (timer !== null) clearTimer(timer); ok({ ok: true, value: v, error: null }); }, bad);
    });
  }
  var LASTING = ["file_missing", "file_unreadable", "file_version", "budget"];
  function keepsLast(error, had) { return !!had && LASTING.indexOf((error && error.code) || "unknown") < 0; }
  // Purchase orders, marketplace net sales and the orders behind the items are not here: the views that show them carry on
  // without them and say so in a line. Nor are the sales targets on the Marketplace report.
  var NEEDS = { "sales history": ["ac1Money"], "buying speed": ["state"], "buying seasons": ["state", "ac1"], "buying stock": ["state"], "buying forecast": ["state", "ac1"], consign: ["consignment"], "sales targets": ["targets"] };
  function needs(view) { return NEEDS[view] || []; }
  return { folderLister: folderLister, later: later, SIDE: SIDE, side: side, keepsLast: keepsLast, needs: needs };
});
