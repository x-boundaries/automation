/* XB Performance Hub: the menu entry "Inputs" (#292) and its page "Monthly files", the list of the files that people download from
 * Shopee and Lazada each month (#520). Its other page, Sales targets, is hub_targets.js.
 *
 * SUBS: the pages under Inputs, the first one opens. subOf(hash) -> which of them an address opens, or "" for another page of the Hub.
 *   The sales targets stood under Sales & margin until December 2026: their old address, #sales-targets, opens them where they are now.
 *
 * The server PC looks at the files and writes a list; this page shows it as a list to work through. The page checks no file itself
 * and has no list of kinds, dates or menu paths of its own: every one of them comes from the list, so they have one home.
 *
 * read(raw) takes the list, marketplace_files.json, or throws: code "files_newer" (a newer form, or a status that this page does not
 * know) or "files_shape" (anything else that is not right; nothing of such a list is shown). Its form, all texts, times in Singapore:
 *   { schema: "xb.marketplace_files.v1", looked_at: "2027-02-05T10:20:00+08:00",
 *     folder: { id, name, link },                                   the upload folder; name is its title on Google Drive
 *     months: [{ month: "2027-01", files: [{ kind, name, platform ("Shopee" or "Lazada"), status (a key of STATUS), words (the status
 *       in words), why, choose (the days), address, path (the menu path), waits (what waits for this file), file }] }],
 *     loose: [{ name, code (a key of LOOSE), words }] }              files in the upload folder that are on no row
 *   file is the name of the file that is in, of the wrong one for "wrong_file", else "". why may be "", except for "wrong_file".
 *   choose and path may be "" where there is nothing to download. A key that is not named here is left alone.
 *
 * model(list, { now, here, denied }) -> what the page shows. here: the files in the upload folder now ([{ title, createdTime }]), or null
 *   while that is not known. A list older than STALE_MS, or a folder that the person cannot open, has nothing green.
 * alert(list, now) -> the line on Home (an item for XBHubMetrics.homeAttention), or null while no file is missing.
 * waitsHtml(list, month, esc) -> the line on a page with that month's figures: what waits for a file, with the way to this page.
 * targetHtml(tables) -> the same line for the sales targets, when a table of the Marketplace report has a target that nobody typed.
 * opens(address, place) -> the address when it is one that this page may open (HOSTS), else "".
 *
 * make(env) -> { html(), mount(root) -> drawn(), asked() -> what Ask Claude reads, or null }, the page itself. env = { esc, now() (Singapore time), draw(), how(notes),
 *   source() -> { status: "loading", "failed" (text, ref), "absent", "newer" or "ready" (list), link: the upload folder's address },
 *   again() -> Promise, reads the list again, folders(name) and files(folderId) -> Promise of Google Drive records,
 *   cause(error) -> "access", "connector" or "other", onScreen() -> this page is open }.
 * Tests: tests/test_hub_files.py. */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubInputs = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var FORM = "xb.marketplace_files.v", VERSION = 1;
  var STALE_MS = 2 * 3600000, AGAIN_MS = 60000, FEW = 3, FULL = 100;   // the PC writes at least once an hour
  var HOSTS = { Shopee: "seller.shopee.sg", Lazada: "sellercenter.lazada.sg", Drive: "drive.google.com" };
  // tone: the colour of the status. todo: the person has something to do: the file is not there, or it has to be downloaded again.
  // isIn: counts as a file that is in. out: does not count at all. say: what stands under "What to do".
  var STATUS = {
    not_yet: { tone: "idle", say: "Nothing to do yet" },
    missing: { tone: "crit", todo: "missing", say: "Choose" },
    left_out: { tone: "idle", out: true, say: "Nothing to do" },
    wrong_file: { tone: "crit", todo: "missing", say: "Choose" },
    days_missing: { tone: "crit", todo: "again", isIn: true, say: "Download the whole month again. Choose" },
    waits: { tone: "info", isIn: true, say: "Nothing to do here" },
    new_line: { tone: "info", isIn: true, say: "Nothing to do for you. It is looked into" },
    cannot_read: { tone: "crit", todo: "again", isIn: true, say: "Download it again. Choose" },
    does_not_add_up: { tone: "crit", todo: "again", isIn: true, say: "Download it again. Choose", then: "Still the same after that? Tell the owner." },
    checked: { tone: "ok", isIn: true, say: "Nothing to do" }
  };
  var ARRIVED = "Arrived, being checked";
  var LOOSE = { arriving: ["info", ARRIVED], have_it: ["idle", "You have this one"], less: ["warn", "Not used"], wrong_days: ["warn", "Not used"], changed: ["warn", "Not used"], other_shop: ["warn", "Not used"], unknown: ["warn", "Not used"] };
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

  var SUBS = [["files", "Monthly files"], ["targets", "Sales targets"]];
  function subOf(hash) {
    var h = String(hash || "").replace(/^#/, ""), sub = SUBS.filter(function (s) { return h === "inputs-" + s[0]; })[0];
    return sub ? sub[0] : h === "sales-targets" ? "targets" : /^inputs(-|$)/.test(h) ? SUBS[0][0] : "";
  }

  function fail(code, detail) { var e = new Error(code + (detail ? ": " + detail : "")); e.code = code; return e; }
  function has(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }

  // ---- Reading the list
  function read(raw) {
    function bad(what) { return fail("files_shape", what); }
    function thing(o, what) { if (!o || typeof o !== "object" || Array.isArray(o)) throw bad(what); return o; }
    function text(o, k, what, empty) { if (typeof o[k] !== "string" || !empty && !o[k].trim()) throw bad(what + " " + k); return o[k].trim(); }
    function list(o, k, what, empty) { if (!Array.isArray(o[k]) || !empty && !o[k].length) throw bad(what + " " + k); return o[k]; }
    function known(table, code) { if (!has(table, code)) throw fail("files_newer", "status " + code); return code; }
    var form = String(thing(raw, "list").schema), v = form.indexOf(FORM) === 0 ? form.slice(FORM.length) : "";
    if (!/^\d+$/.test(v) || +v < VERSION) throw bad("schema");
    if (+v > VERSION) throw fail("files_newer", form);
    var at = text(raw, "looked_at", "list"), f = thing(raw.folder, "folder"), seen = {};
    if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?\+08:00$/.test(at) || isNaN(Date.parse(at))) throw bad("looked_at");
    return {
      lookedAt: at,
      folder: { id: text(f, "id", "folder"), name: text(f, "name", "folder"), link: text(f, "link", "folder") },
      months: list(raw, "months", "list").map(function (m, i) {
        var ym = text(thing(m, "month " + i), "month", "month " + i), kinds = {};
        if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(ym) || seen[ym]) throw bad("month " + i);
        seen[ym] = true;
        return { month: ym, files: list(m, "files", ym).map(function (x, j) {
          var what = ym + " file " + j, kind = text(thing(x, what), "kind", what), code = known(STATUS, text(x, "status", what)), todo = !!STATUS[code].todo;
          if (kinds[kind]) throw bad(what + " kind");
          kinds[kind] = true;
          if (x.platform !== "Shopee" && x.platform !== "Lazada") throw bad(what + " platform");
          return { kind: kind, name: text(x, "name", what), platform: x.platform, status: code, words: text(x, "words", what), why: text(x, "why", what, code !== "wrong_file"),
            choose: text(x, "choose", what, !todo), address: text(x, "address", what, true), path: text(x, "path", what, !todo), waits: text(x, "waits", what), file: text(x, "file", what, code !== "wrong_file") };
        }) };
      }),
      loose: list(raw, "loose", "list", true).map(function (x, i) {
        var what = "loose " + i, code = known(LOOSE, text(thing(x, what), "code", what));
        return { name: text(x, "name", what), code: code, words: text(x, "words", what, code === "arriving") };
      })
    };
  }

  // ---- Words
  function monthName(ym) { return MONTHS[+ym.slice(5, 7) - 1] + " " + ym.slice(0, 4); }
  function count(n, one, many) { return n + " " + (n === 1 ? one : many || one + "s"); }
  function listed(a) { return a.length < 2 ? a.join("") : a.slice(0, -1).join(", ") + " and " + a[a.length - 1]; }
  // Singapore's clock, whatever the clock of the computer says.
  function clock(t) { return new Date(Date.parse(t) + 8 * 3600000).toISOString(); }
  function when(t, now, short) {
    var s = clock(t), n = clock(now), h = +s.slice(11, 13), time = (h % 12 || 12) + ":" + s.slice(14, 16) + (h < 12 ? " am" : " pm");
    if (s.slice(0, 10) === n.slice(0, 10)) return short ? time : "today at " + time;
    return (short ? "" : "on ") + +s.slice(8, 10) + " " + MONTHS[+s.slice(5, 7) - 1].slice(0, 3) + " " + s.slice(0, 4) + (short ? ", " : " at ") + time;
  }
  function opens(address, place) {
    var m = /^https:\/\/([a-z.]+)(?:[\/?#][^\s"'<>\\`]*)?$/.exec(String(address || ""));
    return m && has(HOSTS, place) && m[1] === HOSTS[place] ? m[0] : "";
  }
  function todo(m) { return m.files.filter(function (f) { return STATUS[f.status].todo; }); }
  function isStale(list, now) { return Math.abs(Date.parse(now) - Date.parse(list.lookedAt)) > STALE_MS; }
  function oldest(a, b) { return a.month < b.month ? -1 : 1; }
  function perMonth(months) { return months.map(function (m) { return todo(m).length + " for " + monthName(m.month); }); }

  // ---- What the page shows
  function monthView(m, calm) {
    var files = m.files.filter(function (f) { return !STATUS[f.status].out; }), left = m.files.length - files.length;
    var isIn = files.filter(function (f) { return STATUS[f.status].isIn; }).length, open = todo(m).length, done = files.every(function (f) { return f.status === "checked"; }), later = !done && files.every(function (f) { return f.status === "not_yet"; });
    var place = function (f) { return STATUS[f.status].todo ? 0 : STATUS[f.status].isIn ? 2 : 1; };
    return { month: m.month, name: monthName(m.month), todo: open, done: done, later: later, tone: done && !calm && files.length ? "ok" : open ? "warn" : "idle",
      words: (!files.length ? "No file is needed" : done ? (files.length === 1 ? "The file is in, checked" : "All " + files.length + " files in, checked") : later && files.every(function (f) { return f.words === files[0].words; }) ? files[0].words : isIn + " of " + count(files.length, "file") + " in") + (left ? ", " + left + " left out on purpose" : ""),
      rows: m.files.map(function (f, i) { return { f: f, i: i }; }).sort(function (a, b) { return place(a.f) - place(b.f) || a.i - b.i; }).map(function (x) {
        var s = STATUS[x.f.status];
        return { file: x.f, todo: s.todo || "", tone: s.tone === "ok" && calm ? "idle" : s.tone, say: s.say, then: s.then || "", address: s.todo ? opens(x.f.address, x.f.platform) : "" };
      }) };
  }
  // The files in the upload folder now. One that the PC has not looked at yet (it is not on the list, or came after the list was written) is
  // on its way; one that is on the list and no longer in the folder is gone.
  function folderView(list, here, now) {
    if (!here) return [];
    var known = {}, out = [];
    list.months.forEach(function (m) { m.files.forEach(function (f) { if (f.status === "wrong_file") known[f.file] = null; }); });
    list.loose.forEach(function (x) { known[x.name] = x; });
    here.forEach(function (r) {
      var t = r.createdTime || r.modifiedTime || "", title = String(r.title), fresh = !has(known, title) || t && Date.parse(t) > Date.parse(list.lookedAt), x = fresh ? null : known[title];
      if (fresh) out.push({ name: title, tone: "info", pill: isStale(list, now) ? "Arrived, not checked yet" : ARRIVED, words: t && !isNaN(Date.parse(t)) ? when(t, now, true) : "" });
      else if (x) out.push({ name: title, tone: LOOSE[x.code][0], pill: LOOSE[x.code][1], words: x.words });
    });
    return out;
  }
  function model(list, o) {
    var stale = isStale(list, o.now), calm = stale || !!o.denied, months = list.months.map(function (m) { return monthView(m, calm); });
    var busy = list.months.filter(function (m) { return todo(m).length; }).sort(oldest), n = busy.reduce(function (s, m) { return s + todo(m).length; }, 0);
    var open = months.filter(function (m) { return !m.done; }).sort(function (a, b) { return !b.todo - !a.todo ? !a.todo - !b.todo : oldest(a, b); });
    return { stale: stale, denied: !!o.denied, todo: n, open: open, folder: folderView(list, o.here, o.now), link: opens(list.folder.link, "Drive"),
      finished: months.filter(function (m) { return m.done; }).sort(oldest).reverse(), looked: when(list.lookedAt, o.now),
      lead: n ? (busy.length === 1 ? count(n, "file") + " to do for " + monthName(busy[0].month) : n + " files to do: " + listed(perMonth(busy))) + "." + (o.denied ? "" : " Download a file, then upload it. Any file name is fine: the file is recognised, checked and named for you.")
        : open.length || calm ? "Nothing to download now." : "Every file on the list is in, checked." };
  }
  function alert(list, now) {
    var busy = list.months.filter(function (m) { return todo(m).length; }).sort(oldest), files = [].concat.apply([], busy.map(todo)), n = files.length;
    if (!n) return null;
    var missing = files.filter(function (f) { return STATUS[f.status].todo === "missing"; }).length, one = n === 1;
    var state = missing === n ? (one ? "is missing" : "are missing") : missing ? "are missing or have to be downloaded again" : (one ? "has" : "have") + " to be downloaded again";
    return { kind: "month_files", level: "warn", word: "Missing", page: "inputs",
      title: busy.length === 1 ? count(n, "file") + " for " + monthName(busy[0].month) + " " + state : n + " monthly files " + state + ": " + listed(perMonth(busy)),
      detail: files.map(function (f) { return f.name; }).filter(function (x, i, a) { return a.indexOf(x) === i; }).join("; ") + "." + (isStale(list, now) ? " The server PC last looked " + when(list.lookedAt, now) + "." : ""),
      how: "The files that people download from Shopee and Lazada each month, from the list that the server PC writes. This line shows while a file is missing or has to be downloaded again." };
  }
  function waitsHtml(list, ym, esc) {
    var m = list.months.filter(function (x) { return x.month === ym; })[0], open = m ? todo(m) : [];
    return !open.length ? "" : waiting("Waiting for " + (open.length === 1 ? "a file" : open.length + " files") + " for " + monthName(ym) + ":", open.map(function (f) { return esc(f.waits) + " (" + esc(f.name) + ")"; }).join("; ") + ".", 0);
  }
  function targetHtml(tables) {
    var none = tables.some(function (t) { return t.key === "pace" && t.rows.some(function (r) { return r.cells.some(function (c) { return /\bno target typed\b/i.test(c); }); }); });
    return none ? waiting("Waiting for a sales target:", "it is typed under Inputs.", 1) : "";
  }
  function waiting(what, words, sub) {
    return '<div class="in-waits" data-waits="' + SUBS[sub][0] + '"><span><b>' + what + "</b> " + words + '</span> <button type="button" data-go="inputs" data-go-sub="' + SUBS[sub][0] + '">Open ' + SUBS[sub][1] + "</button></div>";
  }

  // What Ask Claude reads: no name of a file somebody made, only the kinds of the list.
  function askView(list, now) {
    return { what_it_is: "The files that people download from Shopee and Lazada each month, as the server PC last saw them. A file that is in and not \"In, checked\" is not checked yet.",
      server_pc_last_looked: when(list.lookedAt, now), list_is_too_old: isStale(list, now), months: list.months.map(function (m) {
        var v = monthView(m, false);
        return { month: v.name, files: v.words, to_do: v.todo, list: v.rows.map(function (r) { return { file: r.file.name, status: r.file.words, days_to_choose: r.file.choose || undefined, where_to_click: r.file.path || undefined, waits_for_it: r.file.waits }; }) };
      }) };
  }

  // ---- The page
  function make(env) {
    var esc = env.esc, seen = { list: null, here: null, at: 0 }, shown = {}, all = false, busy = false, said = "";
    function forget() { seen = { list: null, here: null, denied: false, trouble: false, at: seen.at }; }
    function pill(tone, words) { return '<span class="pill ' + tone + '">' + esc(words) + "</span>"; }
    function link(address, words, quiet) { return address ? '<a class="in-btn' + (quiet ? " quiet" : "") + '" href="' + esc(address) + '" target="_blank" rel="noopener noreferrer">' + esc(words) + "</a>" : ""; }
    function button(act, words, attrs, off) { return '<button type="button" data-in="' + act + '"' + (attrs || "") + (off ? ' aria-disabled="true"' : "") + ">" + esc(words) + "</button>"; }
    function card(inner, name) { return '<section class="panel"' + (name ? ' data-incard="' + name + '"' : "") + ">" + inner + "</section>"; }
    function banner(level, title, detail) { return '<div class="banner ' + level + '" role="' + (level === "crit" ? "alert" : "status") + '"><strong>' + esc(title) + "</strong>" + (detail ? " <span>" + esc(detail) + "</span>" : "") + "</div>"; }
    function head(lead, note, banners, canLook) {
      return card('<div class="in-head"><div><h2>Monthly files from Shopee and Lazada</h2>' + (lead ? '<p class="in-lead">' + esc(lead) + "</p>" : "") + (note ? '<p class="note">' + esc(note) + "</p>" : "") + "</div>" +
        (canLook ? button("look", canLook === "busy" ? "Looking\u2026" : "Look again", "", canLook === "busy") : "") + "</div>" + (banners || "") + '<p class="note in-said" role="status">' + esc(said) + "</p>", "head");
    }
    function todoCell(r, v) {
      var f = r.file;
      if (!r.todo) return '<span class="muted">' + esc(r.say) + "</span>";
      return "<span>" + esc(r.say) + ' <b class="in-dates">' + esc(f.choose) + '</b></span><span class="in-small">' + esc(f.path) + "</span>" + (r.then ? '<span class="in-small">' + esc(r.then) + "</span>" : "") +
        (r.address ? "" : '<span class="in-small">Open ' + f.platform + "\u2019s seller page yourself: the list has no address that this page may open.</span>") +
        '<span class="in-acts">' + link(r.address, "Download from " + f.platform) + (v.denied ? "" : link(v.link, "Upload the file", true)) + "</span>";
    }
    function table(m, v) {
      var th = function (t) { return '<th scope="col" role="columnheader" data-nosort>' + t + "</th>"; }, td = function (cls, inner) { return '<td role="cell" class="' + cls + '">' + inner + "</td>"; };
      return '<table class="in-list" role="table" data-dressed data-noexport data-tkey="files-' + m.month + '" aria-label="Files for ' + m.name + '"><thead role="rowgroup"><tr role="row">' + ["File", "Status", "What to do", "Waits for it"].map(th).join("") + '</tr></thead><tbody role="rowgroup">' +
        m.rows.map(function (r) {
          return '<tr role="row" data-file="' + esc(r.file.kind) + '" data-status="' + r.file.status + '"' + (r.todo ? ' class="todo"' : "") + ">" + td("in-name", esc(r.file.name)) +
            td("in-status", pill(r.tone, r.file.words) + (r.file.why ? '<span class="in-small">' + esc(r.file.why) + "</span>" : "")) + td("in-do", todoCell(r, v)) + td("in-wait", '<span class="in-label">Waits for it: </span>' + esc(r.file.waits)) + "</tr>";
        }).join("") + "</tbody></table>";
    }
    function folderCard(v) {
      if (v.denied || !v.folder.length) return "";
      return card("<h3>In the upload folder now</h3><ul class=\"in-files\">" + v.folder.map(function (x) { return "<li>" + pill(x.tone, x.pill) + "<span><b>" + esc(x.name) + "</b>" + (x.words ? '<span class="in-small">' + esc(x.words) + "</span>" : "") + "</span></li>"; }).join("") + "</ul>" +
        (seen.here.length >= FULL ? '<p class="note">The folder holds more files than fit here.</p>' : ""), "folder");
    }
    // A month with nothing to do: one line, and its files on a press.
    function oneLine(m, v) {
      var on = !!shown[m.month];
      return '<div class="in-month"><div class="in-line"><b>' + m.name + "</b>" + pill(m.tone, m.words) + button("show", on ? "Hide" : "Show", ' data-inmonth="' + m.month + '" aria-expanded="' + on + '" aria-label="' + (on ? "Hide " : "Show ") + m.name + '"') + "</div>" + (on ? table(m, v) : "") + "</div>";
    }
    function finishedCard(v) {
      var few = all ? v.finished : v.finished.slice(0, FEW), more = v.finished.length - few.length;
      return !few.length ? "" : card("<h3>Finished months</h3>" + few.map(function (m) { return oneLine(m, v); }).join("") + (more ? "<div>" + button("all", "Show " + count(more, "older month")) + "</div>" : ""), "finished");
    }
    function html() {
      var s = env.source();
      return '<div class="in-page">' + (s.status === "ready" ? ready(s) : head("", "", s.status === "loading" ? '<p class="empty" role="status">The list of files: still loading from Google Drive.</p>'
        : s.status === "absent" ? banner("info", "This list is not switched on yet.", "Until it is, this page cannot tell which files are in.") + (opens(s.link, "Drive") ? "<div>" + link(s.link, "Open the folder", true) + "</div>" : "")
        : s.status === "newer" ? banner("crit", "This page is too old for the list. Load it again.", "Nothing of the list is shown until then.")
        : banner("crit", "The list of files could not be loaded.", s.text + " No file is shown as in or missing until it is. Reference: " + s.ref), s.status === "loading" ? "" : busy ? "busy" : "look")) + "</div>";
    }
    function ready(s) {
      var v = model(s.list, { now: env.now(), here: seen.list === s.list ? seen.here : null, denied: seen.denied });
      return head(v.lead, v.stale ? "" : "Checked by the server PC " + v.looked + ". A new file is checked within about 15 minutes.",
        (v.stale ? banner("warn", "The server PC last looked " + v.looked + ".", "New files wait until it is on again.") : "") +
        (v.denied ? banner("crit", "Your Google account cannot open the upload folder. Ask the owner.") : seen.trouble ? banner("warn", "The upload folder could not be read just now.", "A file that you just uploaded may not show here. Press Look again.") : ""), busy || seen.list !== s.list ? "busy" : "look") +
        folderCard(v) + v.open.map(function (m) { return card(m.later ? oneLine(m, v) : '<div class="in-line"><h3>' + m.name + "</h3>" + pill(m.tone, m.words) + "</div>" + table(m, v), m.month); }).join("") + finishedCard(v) +
        env.how([{ label: "Files in", text: "A file counts as in once the server PC has recognised it, also while it still waits for another file. \"In, checked\" means that every check that uses the file agrees." },
          { label: "Old list", text: "The server PC writes this list at least once an hour. After two hours without it nothing here is shown in green." }]);
    }
    // Is the folder there for this person, and what is in it now?
    async function folder(list) {
      var here = null, denied = false, trouble = false;
      try {
        var found = await env.folders(list.folder.name);
        if (!found.some(function (r) { return r.id === list.folder.id; })) denied = true; else here = await env.files(list.folder.id);
      } catch (e) { if (env.cause(e) === "access") denied = true; else trouble = true; }
      seen = { list: list, here: here, denied: denied, trouble: trouble, at: Date.parse(env.now()) };
    }
    async function look(quiet) {
      if (busy) return;
      var s, before = seen.here;
      busy = true; if (!quiet) said = ""; env.draw();
      try {
        try { await env.again(); s = env.source(); said = ""; }
        catch (e) { said = "Google Drive did not answer, so this is still the list from before. Try again in a minute."; s = env.source(); }
        if (s.status === "ready") { await folder(s.list); if (!quiet && !said && !seen.trouble && !seen.denied) said = "Looked again " + when(env.now(), env.now()) + (before && seen.here && seen.here.length > before.length ? ": a new file is in the folder." : "."); }
      } finally { busy = false; seen.at = Date.parse(env.now()); env.draw(); }
    }
    // A new list came in (the first one, or with the Hub's own Reload): the folder is read for it once.
    async function first(list) { busy = true; await folder(list); busy = false; env.draw(); }
    function mount(root) {
      root.addEventListener("click", function (e) {
        var b = e.target.closest && e.target.closest(".in-page [data-in]"), act = b && b.getAttribute("data-in"), m = b && b.getAttribute("data-inmonth");
        if (!b || b.getAttribute("aria-disabled") === "true") return;
        if (act === "look") look(); else { if (act === "all") all = true; else shown[m] = !shown[m]; env.draw(); }
      });
      // Back from the upload in another window or tab: the new file shows by itself.
      function back() { if (document.visibilityState === "visible" && env.onScreen() && env.source().status === "ready" && Date.parse(env.now()) - seen.at > AGAIN_MS) look(true); }
      document.addEventListener("visibilitychange", back); window.addEventListener("focus", back);
      return function drawn() { var s = env.source(); if (s.status !== "ready") { if (!busy) forget(); } else if (seen.list !== s.list && !busy) first(s.list); };
    }
    return { html: html, mount: mount, asked: function () { var s = env.source(); return s.status === "ready" ? askView(s.list, env.now()) : null; } };
  }

  return { SUBS: SUBS, subOf: subOf, HOSTS: HOSTS, STATUS: STATUS, LOOSE: LOOSE, STALE_MS: STALE_MS, FULL: FULL, read: read, model: model, alert: alert, waitsHtml: waitsHtml, targetHtml: targetHtml, opens: opens, make: make };
});
