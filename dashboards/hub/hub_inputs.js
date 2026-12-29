/* XB Performance Hub: the menu entry "Inputs" (#292) and its page "Monthly files", the list of the files that people download from
 * Shopee and Lazada each month (#520). Its other page, Sales targets, is hub_targets.js.
 *
 * SUBS: the pages under Inputs, the first one opens. subOf(hash) -> which of them an address opens, or "" for another page of the Hub.
 *   The sales targets stood under Sales & margin until December 2026: their old address, #sales-targets, opens them where they are now.
 *
 * The server PC looks at the files and writes a list; this page shows it as a list to work through. The page checks no file itself
 * and has no list of kinds, dates or menu paths of its own: every one of them comes from the list, so they have one home.
 *
 * What the page says about a file follows from a list that still counts, and what it cannot match or does not know, it says.
 *
 * read(raw) takes the list, marketplace_files.json, or throws: code "files_newer" (a newer form) or "files_shape" (anything that is not
 * right or contradicts itself; nothing of such a list is shown). Its form, all texts, times in Singapore:
 *   { schema: "xb.marketplace_files.v1", looked_at: "2027-02-05T10:20:00+08:00",
 *     folder: { id, name, link },                                   the upload folder; name is its title on Google Drive
 *     months: [{ month: "2027-01", files: [{ kind, name, platform ("Shopee" or "Lazada"), status (a key of STATUS), words (the status
 *       in words), why, choose (the days), address, path (the menu path), waits (what waits for this file), file }] }],
 *     loose: [{ name, code (a key of LOOSE), words }] }              files in the upload folder that are on no row
 *   months: from the first one to the running one without a gap, and none after it. The page names a finished month that is not there.
 *   file is the name of the file that is in, of the wrong one for "wrong_file", and "" where there is none. words are "In, checked" for
 *   "checked" and for nothing else; only a file that is in has words that start with "In,". why may be "", except for "wrong_file".
 *   choose and path may be "" where there is nothing to download. A key that is not named here is left alone. A status or a code that this
 *   page does not know is shown as not known, on its own line; the rest of the list stays.
 *
 * Names of files: the server PC sees a file under another name than Google Drive shows. Two names are the same file when they are equal
 *   after this (alike, ownKind and first):
 *   1. as they are;  2. without regard to capitals, with "_" for each of \ / : * ? " < > |, without dots and spaces at the end, and with "..."
 *   for each run of 7 or more digits (the server PC shortens long numbers);  3. the same without .gsheet, .gdoc and so on at the end of the
 *   PC's name (Google changed the file into its own kind);  4. the same without " (1)" before the PC's ending (a second file of one name).
 *   A file that came after the list was written matches nothing. 4. counts only while two files have that name, or when another entry has
 *   the name without the number and the entry's own file is not there or in doubt: then one of the two may have been deleted.
 *   Entries and files that can be each other's belong together (groupsOf). A reason of the list stands beside a file only when it is sure to be
 *   that file's: one entry and one file, or entries that all say the same. Else, with a file for each entry, each reason stands with the names
 *   of all the files it can be; with fewer files than entries, no reason is shown and the file has "Cannot be told". The row of a wrong file
 *   says so too. Every entry of the list is shown or counted there, and every file in the folder is shown.
 *
 * model(list, { now, here, denied }) -> what the page shows. here: the files in the upload folder now ([{ title, createdTime }]), or null
 *   while that is not known. A list older than STALE_MS, or a folder that the person cannot open, has nothing green.
 * alert(list, now, read) -> the line on Home (an item for XBHubMetrics.homeAttention), or null when there is nothing to do.
 *   read: "now" (the list was read just now), "old" (some time ago) or "lost" (it could not be read again). Only "now" blames the server PC.
 * waitsHtml(list, month, esc, now) -> the line on a page with that month's figures: what waits for a file, with the way to this page.
 * targetHtml(tables) -> the same line for the sales targets, when a table of the Marketplace report has a target that nobody typed.
 * opens(address, place) -> the address when it is one that this page may open (HOSTS), else "".
 *
 * make(env) -> the page itself: { html(), mount(root) -> drawn(), the call after each drawing of this page, asked() -> what Ask Claude reads,
 *   or null, home() -> the line on Home or null, waits(month) -> the line on that month's report, visit() -> the call after each drawing of a
 *   page with such a line: it reads an old list again, whenFree(f) -> calls f once no button is pressed and the click of the last press has
 *   come }. env = { esc, now() (Singapore time), how(notes), draw() draws this page, changed() draws a page with a line from here,
 *   source() -> { status: "loading", "failed" (text, ref), "absent", "newer" or "ready" (list), at: when it was read, link: the upload folder's address },
 *   again(still) -> Promise, reads the list again; it fails only when nothing new is known and the source stays as it was. A look that got no
 *     answer within LOOK_MS is over: still() is false from then on, and what comes later must not touch the source,
 *   folders(name) and files(folderId) -> Promise of Google Drive records, cause(error) -> "access", "connector" or "other",
 *   onScreen() -> "page" (this page is open), "line" (a page with a line from here) or "" }.
 * Tests: tests/test_hub_files.py. */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubInputs = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var FORM = "xb.marketplace_files.v", VERSION = 1;
  var STALE_MS = 2 * 3600000;                       // the PC writes at least once an hour
  var AGAIN_MS = 60000, SURE_MS = 600000;           // read again when the page is opened; how long a reading still says what is true now
  var LOOK_MS = 60000, CLICK_MS = 500;              // a look without an answer ends; how long after a finger its click can still come
  var SETTLE_MS = 30 * 60000, TICK_MS = 60000;      // a file this long in the folder when the list was written should be on it
  var FEW = 3, FULL = 100, IN_CHECKED = "In, checked", NOT_KNOWN = "Not known, being looked into", IF_STAYS = "If this stays, tell the owner.";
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
    checked: { tone: "ok", isIn: true, say: "Nothing to do" },
    "?": { tone: "info", say: "Nothing to do for you. It is looked into" }          // a status that this page does not know
  };
  var ARRIVED = "Arrived, being checked";
  var LOOSE = { arriving: ["info", ARRIVED], have_it: ["idle", "You have this one"], less: ["warn", "Not used"], wrong_days: ["warn", "Not used"], changed: ["warn", "Not used"], other_shop: ["warn", "Not used"], unknown: ["warn", "Not used"], cannot_tell: ["info", "Not used, being looked into"], "?": ["info", NOT_KNOWN] };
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
    function known(table, code) { return has(table, code) ? code : "?"; }
    var form = String(thing(raw, "list").schema), v = form.indexOf(FORM) === 0 ? form.slice(FORM.length) : "";
    if (!/^\d+$/.test(v) || +v < VERSION) throw bad("schema");
    if (+v > VERSION) throw fail("files_newer", form);
    var at = text(raw, "looked_at", "list"), f = thing(raw.folder, "folder"), seen = {};
    if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?\+08:00$/.test(at) || isNaN(Date.parse(at)) || clock(at).slice(0, 10) !== at.slice(0, 10)) throw bad("looked_at");
    return {
      lookedAt: at,
      folder: { id: text(f, "id", "folder"), name: text(f, "name", "folder"), link: text(f, "link", "folder") },
      months: list(raw, "months", "list").map(function (m, i) {
        var ym = text(thing(m, "month " + i), "month", "month " + i), kinds = {};
        if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(ym) || seen[ym] || ym > at.slice(0, 7)) throw bad("month " + i);
        seen[ym] = true;
        return { month: ym, files: list(m, "files", ym).map(function (x, j) {
          var what = ym + " file " + j, kind = text(thing(x, what), "kind", what), code = known(STATUS, text(x, "status", what)), todo = !!STATUS[code].todo;
          if (kinds[kind]) throw bad(what + " kind");
          kinds[kind] = true;
          if (x.platform !== "Shopee" && x.platform !== "Lazada") throw bad(what + " platform");
          var none = code === "?", words = text(x, "words", what, none), file = text(x, "file", what, none || !STATUS[code].isIn && code !== "wrong_file");
          if (!none && ((code === "checked") !== (words === IN_CHECKED) || /^in,/i.test(words) && !STATUS[code].isIn || file && !STATUS[code].isIn && code !== "wrong_file")) throw bad(what + " contradicts itself");
          return { kind: kind, name: text(x, "name", what), platform: x.platform, status: code, words: none ? NOT_KNOWN : words, why: text(x, "why", what, code !== "wrong_file"),
            choose: text(x, "choose", what, !todo), address: text(x, "address", what, true), path: text(x, "path", what, !todo), waits: text(x, "waits", what), file: file };
        }) };
      }),
      loose: list(raw, "loose", "list", true).map(function (x, i) {
        var what = "loose " + i, code = known(LOOSE, text(thing(x, what), "code", what));
        return { name: text(x, "name", what), code: code, words: text(x, "words", what, code === "arriving" || code === "?") };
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
  function notKnown(m) { return m.files.filter(function (f) { return f.status === "?"; }); }
  function oddWords(n) { return n ? "The status of " + count(n, "file") + " is not known" : ""; }
  function todo(m) { return m.files.filter(function (f) { return STATUS[f.status].todo; }); }
  function isStale(list, now) { return Math.abs(Date.parse(now) - Date.parse(list.lookedAt)) > STALE_MS; }
  function monthAfter(ym) { var n = +ym.slice(0, 4) * 12 + +ym.slice(5, 7); return Math.floor(n / 12) + "-" + ("0" + (n % 12 + 1)).slice(-2); }
  // The finished months since the first one on the list that are not on it.
  function absent(list, now) {
    var have = list.months.map(function (m) { return m.month; }).sort(), out = [];
    for (var ym = have[0], end = clock(now).slice(0, 7); ym < end; ym = monthAfter(ym)) if (have.indexOf(ym) < 0) out.push(ym);
    return out;
  }
  // What an old list may say about itself: the server PC is called off only when the list was read just now (read, as in alert).
  function ageWords(list, now, read) {
    if (Date.parse(list.lookedAt) > Date.parse(now)) return ["The list has a time that is still to come: " + when(list.lookedAt, now).replace(/^on /, "") + ".", "The clock of the server PC or of this computer is wrong. Tell the owner."];
    if (read === "now") return ["The server PC last looked " + when(list.lookedAt, now) + ".", "New files wait until it is on again. " + IF_STAYS];
    return ["This list is from " + when(list.lookedAt, now).replace(/^on /, "") + ".", read === "lost" ? "It could not be read again just now, so there may be a newer one." : "The page is looking for a newer one."];
  }
  function oldest(a, b) { return a.month < b.month ? -1 : 1; }
  function perMonth(months) { return months.map(function (m) { return todo(m).length + " for " + monthName(m.month); }); }

  // ---- What the page shows
  function monthView(m, calm) {
    var files = m.files.filter(function (f) { return !STATUS[f.status].out; }), left = m.files.length - files.length;
    var isIn = files.filter(function (f) { return STATUS[f.status].isIn; }).length, open = todo(m).length, done = files.every(function (f) { return f.status === "checked"; }), later = !done && files.every(function (f) { return f.status === "not_yet"; });
    var place = function (f) { return STATUS[f.status].todo ? 0 : f.status === "?" ? 1 : STATUS[f.status].isIn ? 3 : 2; };
    return { month: m.month, name: monthName(m.month), todo: open, done: done, later: later, tone: done && !calm && files.length ? "ok" : open ? "warn" : "idle",
      words: (!files.length ? "No file is needed" : done ? (files.length === 1 ? "The file is in, checked" : "All " + files.length + " files in, checked") : later && files.every(function (f) { return f.words === files[0].words; }) ? files[0].words : isIn + " of " + count(files.length, "file") + " in") + (left ? ", " + left + " left out on purpose" : ""),
      rows: m.files.map(function (f, i) { return { f: f, i: i }; }).sort(function (a, b) { return place(a.f) - place(b.f) || a.i - b.i; }).map(function (x) {
        var s = STATUS[x.f.status];
        return { file: x.f, todo: s.todo || "", tone: s.tone === "ok" && calm ? "idle" : s.tone, say: s.say, then: s.then || "", address: s.todo ? opens(x.f.address, x.f.platform) : "" };
      }) };
  }
  // ---- The files in the upload folder now, against what the list says of them. The rule for the names is at the top.
  function alike(name) { return name.normalize("NFC").toLowerCase().replace(/[\\\/:*?"<>|]/g, "_").replace(/\d{7,}/g, "...").replace(/[. ]+$/, ""); }
  function ownKind(name) { return name.replace(/\.g(sheet|doc|slides|draw|form|map|site|table|script|jam|link|note)$/i, ""); }
  function first(name) { return name.replace(/ \(\d+\)(?=(\.[^.]*)?$)/, ""); }
  // The entries and the files that can be each other's, as groups { es, fs }. An entry that no file fits is a group without files.
  function groupsOf(entries, files) {
    var groups = [], more = true;
    entries.forEach(function (e) {
      var own = ownKind(e.name), base = alike(first(own));
      e.keys = [alike(e.name), alike(own)];
      e.fs = files.filter(function (f) { return e.keys.indexOf(alike(f.title)) >= 0; });
      e.own = e.fs.length > 0;
      e.second = base === e.keys[1] ? [] : files.filter(function (f) { return alike(f.title) === base; });
      e.twin = entries.some(function (o) { return o !== e && [alike(o.name), alike(ownKind(o.name))].indexOf(base) >= 0; });
    });
    // As a second file of one name an entry counts when its own file is in doubt, and that can put the next one in doubt.
    function doubted(e) { return !e.fs.length || e.fs.some(function (f) { return entries.some(function (o) { return o !== e && o.fs.indexOf(f) >= 0; }); }); }
    while (more) {
      more = false;
      entries.forEach(function (e) {
        if (!e.second.length || e.second.length < 2 && !(e.twin && doubted(e))) return;
        e.fs = e.fs.concat(e.second); e.second = []; more = true;
      });
    }
    entries.forEach(function (e) {
      var g = { es: [e], fs: e.fs };
      groups = groups.filter(function (o) {
        if (!o.fs.some(function (f) { return g.fs.indexOf(f) >= 0; })) return true;
        g = { es: o.es.concat(g.es), fs: o.fs.concat(g.fs.filter(function (f) { return o.fs.indexOf(f) < 0; })) };
        return false;
      });
      groups.push(g);
    });
    return groups;
  }
  // -> { files: what stands in the folder part, rows: [{ file, words }], the rows whose own file cannot be told }
  function folderView(list, here, now) {
    var at = Date.parse(list.lookedAt), shown = [], rest = [], rows = [], entries = list.loose.map(function (x, i) { return { name: x.name, x: x, i: i }; });
    list.months.forEach(function (m) { m.files.forEach(function (f) { if (f.file && !STATUS[f.status].isIn) entries.push({ name: f.file, x: null, row: f, i: entries.length }); }); });   // these stand on their row
    function say(e, name, more, pill) { if (e.x) shown.push({ i: e.i, name: name, tone: pill ? "idle" : LOOSE[e.x.code][0], pill: pill || LOOSE[e.x.code][1], words: [e.x.words, more].filter(Boolean).join(" ") }); }
    if (!here) { entries.forEach(function (e) { say(e, e.name); }); return { files: shown, rows: rows }; }
    var files = here.map(function (r) { return { title: String(r.title), time: Date.parse(r.createdTime || r.modifiedTime || "") }; });
    var known = files.filter(function (f) { return !(f.time > at); }), left = files.filter(function (f) { return f.time > at; });
    groupsOf(entries, known).forEach(function (g) {
      var es = g.es, fs = g.fs, same = es.every(function (e) { return e.x && es[0].x && e.x.code === es[0].x.code && e.x.words === es[0].x.words; });
      known = known.filter(function (f) { return fs.indexOf(f) < 0; });
      if (es.length === 1 && fs.length === 1 || same && es.length >= fs.length) {     // sure; which of them is gone is told by its name
        es.sort(function (a, b) { return b.own - a.own || a.i - b.i; }).forEach(function (e, i) {
          if (fs[i]) say(e, fs[i].title); else if (here.length >= FULL) say(e, e.name); else say(e, e.name, "If you deleted or moved this file, it leaves the list at the next look.", "Not found in the folder");
        });
        return;
      }
      if (!fs.length) return;       // a wrong file that is gone: its row says what to do
      var titles = fs.map(function (f) { return f.title; }), names = titles.filter(function (t, i) { return titles.indexOf(t) === i; });
      var named = names.map(function (t) { var n = titles.filter(function (x) { return x === t; }).length; return n > 1 && names.length > 1 ? t + " (" + n + " files)" : t; });
      if (fs.length < es.length) {
        fs.forEach(function (f) { shown.push({ i: es[0].i, name: f.title, tone: "info", pill: "Cannot be told", words: "The list has " + es.length + " files that this one can be, with different reasons. Keep it until the server PC has looked again." }); });
        es.forEach(function (e) { if (e.row) rows.push({ file: e.row, words: "It cannot be told whether this is " + names.join(" or ") + ", so delete nothing yet." }); });
        return;
      }
      var which = (names.length > 1 ? "This is one of: " + named.join(", ") + "." : "There are " + fs.length + " files with this name.") + " Which one it is cannot be told.";
      es.forEach(function (e) { say(e, names.length > 1 ? e.name : names[0], which); if (e.row) rows.push({ file: e.row, words: which }); });
      if (fs.length > es.length) rest.push({ name: named.join(", "), tone: "warn", pill: "Not on the list", words: "The list names only " + es.length + " of these " + fs.length + " files. " + IF_STAYS });
    });
    known.concat(left).forEach(function (f) {
      var t = isNaN(f.time) ? "" : when(new Date(f.time).toISOString(), now, true);
      if (f.time > at - SETTLE_MS) rest.push({ name: f.title, tone: "info", pill: isStale(list, now) ? "Arrived, not checked yet" : ARRIVED, words: t });
      else rest.push({ name: f.title, tone: "warn", pill: "Not on the list", words: "The list of " + when(list.lookedAt, now, true) + " does not name this file. " + (isStale(list, now) ? "" : "One that you just moved here is checked within about 15 minutes. ") + IF_STAYS });
    });
    return { files: shown.sort(function (a, b) { return a.i - b.i; }).concat(rest), rows: rows };
  }
  function model(list, o) {
    var stale = isStale(list, o.now), calm = stale || !!o.denied, months = list.months.map(function (m) { return monthView(m, calm); });
    var busy = list.months.filter(function (m) { return todo(m).length; }).sort(oldest), n = busy.reduce(function (s, m) { return s + todo(m).length; }, 0);
    var open = months.filter(function (m) { return !m.done; }).sort(function (a, b) { return !b.todo - !a.todo ? !a.todo - !b.todo : oldest(a, b); });
    var lacks = absent(list, o.now), odd = [].concat.apply([], list.months.map(notKnown)).length, folder = folderView(list, o.here, o.now);
    return { stale: stale, denied: !!o.denied, here: !!o.here, full: !!o.here && o.here.length >= FULL, todo: n, open: open, absent: lacks, folder: folder.files, unsure: folder.rows, link: opens(list.folder.link, "Drive"),
      finished: months.filter(function (m) { return m.done; }).sort(oldest).reverse(), looked: when(list.lookedAt, o.now),
      lead: (n ? (busy.length === 1 ? count(n, "file") + " to do for " + monthName(busy[0].month) : n + " files to do: " + listed(perMonth(busy))) + "." + (o.denied ? "" : " Download a file, then upload it. Upload opens our folder in Google Drive. Drag the file into it. Any file name is fine: the file is recognised, checked and named for you.")
        : stale ? "This list has nothing to download, but it is old." : open.length || calm || lacks.length ? "Nothing to download now." : "Every file on the list is in, checked.") +
        (lacks.length ? " The list does not have " + listed(lacks.map(monthName)) + "." : "") + (odd ? " " + oddWords(odd) + "." : "") };
  }
  function alert(list, now, read) {
    var busy = list.months.filter(function (m) { return todo(m).length; }).sort(oldest), files = [].concat.apply([], busy.map(todo)), n = files.length, lacks = absent(list, now), stale = isStale(list, now), old = stale ? ageWords(list, now, read) : [];
    var gap = [lacks.length ? "The list of monthly files does not have " + listed(lacks.map(monthName)) : "", oddWords([].concat.apply([], list.months.map(notKnown)).length)].filter(Boolean).join(". "), item = { kind: "month_files", level: "warn", page: "inputs",
      how: "The files that people download from Shopee and Lazada each month, from the list that the server PC writes. This line shows while a file is missing or has to be downloaded again, and when the list is old, does not have a finished month, or has a status that is not known." };
    function line(word, title, detail) { item.word = word; item.title = title; item.detail = detail.filter(Boolean).join(" "); return item; }
    if (!n && stale) return read === "now" || read === "lost" ? line("Old list", "The list of monthly files is old", old.concat(gap && gap + ".")) : null;     // else it is read again first
    if (!n) return gap ? line("Not known", gap, ["So this page cannot tell which files are missing.", IF_STAYS]) : null;
    var missing = files.filter(function (f) { return STATUS[f.status].todo === "missing"; }).length, one = n === 1;
    var state = missing === n ? (one ? "is missing" : "are missing") : missing ? "are missing or have to be downloaded again" : (one ? "has" : "have") + " to be downloaded again";
    return line("Missing", busy.length === 1 ? count(n, "file") + " for " + monthName(busy[0].month) + " " + state : n + " monthly files " + state + ": " + listed(perMonth(busy)),
      [files.map(function (f) { return f.name; }).filter(function (x, i, a) { return a.indexOf(x) === i; }).join("; ") + ".", gap && gap + "."].concat(old));
  }
  function waitsHtml(list, ym, esc, now) {
    var m = list.months.filter(function (x) { return x.month === ym; })[0], open = m ? todo(m) : [], old = isStale(list, now) ? " " + esc(ageWords(list, now, "old")[0]) : "";
    if (!m && absent(list, now).indexOf(ym) >= 0) return waiting("Not known which files are missing for " + monthName(ym) + ":", "the list of monthly files does not have this month." + old, 0);
    var odd = m ? notKnown(m).map(function (f) { return esc(f.waits) + " (" + esc(f.name) + ")"; }) : [], unknown = odd.length ? "The status is not known for " + odd.join("; ") + "." : "";
    if (!open.length) return unknown && waiting("Not known for " + monthName(ym) + ":", unknown + old, 0);
    return waiting("Waiting for " + (open.length === 1 ? "a file" : open.length + " files") + " for " + monthName(ym) + ":", open.map(function (f) { return esc(f.waits) + " (" + esc(f.name) + ")"; }).join("; ") + "." + (unknown && " " + unknown) + old, 0);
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
      server_pc_last_looked: when(list.lookedAt, now), list_is_too_old: isStale(list, now), finished_months_not_on_the_list: absent(list, now).map(monthName), months: list.months.map(function (m) {
        var v = monthView(m, false);
        return { month: v.name, files: v.words, to_do: v.todo, list: v.rows.map(function (r) { return { file: r.file.name, status: r.file.words, days_to_choose: r.file.choose || undefined, where_to_click: r.file.path || undefined, waits_for_it: r.file.waits }; }) };
      }) };
  }

  // ---- The page
  function make(env) {
    var esc = env.esc, seen = {}, shown = {}, all = false, said = "", drawnHtml = "", drawnOld = false;
    var busy = false, tell = false, tried = 0, lost = false;      // reading now; the person asked for it; when we last tried; it did not get through
    var pressed = "", up = false, owed = [], timer = 0;           // pressed: what is down, or waits for its click; up: the button or finger is up again

    // A page that is drawn again under a finger or a mouse button loses the click. So every drawing that no click asked for waits here.
    // With a mouse the click comes with the release; after a finger the browser sends it a moment later, to what stands there by then.
    function whenFree(f) { if (!pressed) f(); else if (owed.indexOf(f) < 0) owed.push(f); }
    function press(how) { clearTimeout(timer); pressed = how; up = false; }
    function release(how, wait) {
      if (!pressed || how && how !== pressed) return;
      clearTimeout(timer); up = true;
      timer = setTimeout(function () { var l = owed; pressed = ""; owed = []; l.forEach(function (f) { f(); }); }, wait || 0);     // after the click's own work
    }
    function watchPresses() {
      function on(names, f) { names.split(" ").forEach(function (n) { window.addEventListener(n, f, true); }); }
      on("pointerdown", function () { press("pointer"); }); on("keydown", function (e) { if (e.key === " " || e.key === "Enter") press("key"); });
      on("pointerup", function () { release("pointer", CLICK_MS); }); on("click", function () { if (up) release("pointer"); });     // not while the next finger is down
      on("pointercancel contextmenu", function () { release("pointer"); }); on("keyup", function () { release("key"); });           // no click comes after these
      on("pointermove", function (e) { if (!e.buttons && !up) release("pointer"); });      // let go outside the window
      on("blur", function (e) { if (e.target === window) release(); });                    // not the blur of the field that had the focus
    }
    function clockMs() { return Date.parse(env.now()); }
    function age() { return clockMs() - Math.max(tried, Date.parse(env.source().at) || 0); }
    function reading() { return lost ? "lost" : age() <= SURE_MS ? "now" : "old"; }
    function paint() { if (env.onScreen() === "page" && build() !== drawnHtml) env.draw(); }
    function pill(tone, words) { return '<span class="pill ' + tone + '">' + esc(words) + "</span>"; }
    function link(address, words, quiet, mark) { return address ? '<a class="in-btn' + (quiet ? " quiet" : "") + '" data-inlink="' + esc(mark) + '" href="' + esc(address) + '" target="_blank" rel="noopener noreferrer">' + esc(words) + "</a>" : ""; }
    function button(act, words, attrs, off) { return '<button type="button" data-in="' + act + '"' + (attrs || "") + (off ? ' aria-disabled="true"' : "") + ">" + esc(words) + "</button>"; }
    function card(inner, name) { return '<section class="panel"' + (name ? ' data-incard="' + name + '"' : "") + ">" + inner + "</section>"; }
    function banner(level, title, detail) { return '<div class="banner ' + level + '" role="' + (level === "crit" ? "alert" : "status") + '"><strong>' + esc(title) + "</strong>" + (detail ? " <span>" + esc(detail) + "</span>" : "") + "</div>"; }
    function head(lead, note, banners, canLook) {
      return card('<div class="in-head"><div><h2>Monthly files from Shopee and Lazada</h2>' + (lead ? '<p class="in-lead">' + esc(lead) + "</p>" : "") + (note ? '<p class="note">' + esc(note) + "</p>" : "") + "</div>" +
        (canLook ? button("look", canLook === "busy" ? "Looking\u2026" : "Look again", "", canLook === "busy") : "") + "</div>" + (banners || "") + '<p class="note in-said" role="status">' + esc(said) + "</p>", "head");
    }
    // Each link has a mark of its own (data-inlink): by it hub_place.js finds the one with the keyboard focus again after a drawing.
    function todoCell(m, r, v) {
      var f = r.file, mark = " " + m.month + " " + f.kind;
      if (!r.todo) return '<span class="muted">' + esc(r.say) + "</span>";
      return "<span>" + esc(r.say) + ' <b class="in-dates">' + esc(f.choose) + '</b></span><span class="in-small">' + esc(f.path) + "</span>" + (r.then ? '<span class="in-small">' + esc(r.then) + "</span>" : "") +
        (r.address ? "" : '<span class="in-small">Open ' + f.platform + "\u2019s seller page yourself: the list has no address that this page may open.</span>") +
        '<span class="in-acts">' + link(r.address, "Download from " + f.platform, false, "download" + mark) + (v.denied ? "" : link(v.link, "Upload the file", true, "upload" + mark)) + "</span>";
    }
    function table(m, v) {
      var th = function (t) { return '<th scope="col" role="columnheader" data-nosort>' + t + "</th>"; }, td = function (cls, inner) { return '<td role="cell" class="' + cls + '">' + inner + "</td>"; };
      return '<table class="in-list" role="table" data-dressed data-noexport data-tkey="files-' + m.month + '" aria-label="Files for ' + m.name + '"><thead role="rowgroup"><tr role="row">' + ["File", "Status", "What to do", "What waits for it"].map(th).join("") + '</tr></thead><tbody role="rowgroup">' +
        m.rows.map(function (r) {
          var unsure = v.unsure.filter(function (u) { return u.file === r.file; }).map(function (u) { return u.words; });
          return '<tr role="row" data-file="' + esc(r.file.kind) + '" data-status="' + r.file.status + '"' + (r.todo ? ' class="todo"' : "") + ">" + td("in-name", esc(r.file.name)) +
            td("in-status", pill(r.tone, r.file.words) + [r.file.status === "?" ? r.file.file : "", r.file.why].concat(unsure).filter(Boolean).map(function (t) { return '<span class="in-small">' + esc(t) + "</span>"; }).join("")) + td("in-do", todoCell(m, r, v)) + td("in-wait", '<span class="in-label">What waits for it: </span>' + esc(r.file.waits)) + "</tr>";
        }).join("") + "</tbody></table>";
    }
    function folderCard(v) {
      if (!v.folder.length) return "";
      return card("<h3>In the upload folder " + (v.here ? "now" : "when the server PC looked") + "</h3><ul class=\"in-files\">" + v.folder.map(function (x) { return "<li>" + pill(x.tone, x.pill) + "<span><b>" + esc(x.name) + "</b>" + (x.words ? '<span class="in-small">' + esc(x.words) + "</span>" : "") + "</span></li>"; }).join("") + "</ul>" +
        (v.full ? '<p class="note">The folder holds more files than fit here.</p>' : ""), "folder");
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
    function old() { var s = env.source(); return s.status === "ready" && isStale(s.list, env.now()); }
    function html() { drawnOld = old(); return drawnHtml = build(); }
    function build() {
      var s = env.source();
      return '<div class="in-page">' + (s.status === "ready" ? ready(s) : head("", "", s.status === "loading" ? '<p class="empty" role="status">The list of files: still loading from Google Drive.</p>'
        : s.status === "absent" ? banner("info", "This list is not switched on yet.", "Until it is, this page cannot tell which files are in.") + (opens(s.link, "Drive") ? "<div>" + link(s.link, "Open the folder", true, "folder") + "</div>" : "")
        : s.status === "newer" ? banner("crit", "This page is too old for the list. Load it again.", "Nothing of the list is shown until then.")
        : banner("crit", "The list of files could not be loaded.", s.text + " No file is shown as in or missing until it is. Reference: " + s.ref), s.status === "loading" ? "" : busy ? "busy" : "look")) + "</div>";
    }
    function ready(s) {
      var v = model(s.list, { now: env.now(), here: seen.list === s.list ? seen.here : null, denied: seen.denied });
      var old = v.stale ? ageWords(s.list, env.now(), reading()) : null;
      return head(v.lead, v.stale ? "" : "Checked by the server PC " + v.looked + ". A new file is checked within about 15 minutes.",
        (old ? banner("warn", old[0], old[1]) : "") +
        (v.denied ? banner("crit", "Your Google account cannot open the upload folder. Ask the owner.") : seen.trouble ? banner("warn", "The upload folder could not be read just now.", "A file that you just uploaded may not show here. Press Look again.") : ""), busy || seen.list !== s.list ? "busy" : "look") +
        folderCard(v) + v.open.map(function (m) { return card(m.later ? oneLine(m, v) : '<div class="in-line"><h3>' + m.name + "</h3>" + pill(m.tone, m.words) + "</div>" + table(m, v), m.month); }).join("") +
        v.absent.map(function (ym) { return card('<div class="in-line"><h3>' + monthName(ym) + "</h3>" + pill("warn", "Not on the list") + '</div><p class="note">The server PC\u2019s list does not have this month, so nothing is known about its files. ' + IF_STAYS + "</p>", ym); }).join("") + finishedCard(v) +
        env.how([{ label: "Files in", text: "A file counts as in once the server PC has recognised it, also while it still waits for another file. \"In, checked\" means that every check that uses the file agrees." },
          { label: "Old list", text: "The server PC writes this list at least once an hour. After two hours without it nothing here is shown in green." }]);
    }
    // Google Drive may never answer. of(p): the answer of p, or a failure when the time is over; still(): is it running?
    function timeLimit() {
      var over = false, gone = new Promise(function (ok, no) { setTimeout(function () { over = true; no({ code: "timeout" }); }, LOOK_MS); });
      gone.catch(function () { });
      return { of: function (p) { return Promise.race([p, gone]); }, still: function () { return !over; } };
    }
    // Is the folder there for this person, and what is in it now?
    async function folder(list, limit) {
      var here = null, denied = false, trouble = false;
      try {
        var found = await limit.of(env.folders(list.folder.name));
        if (!found.some(function (r) { return r.id === list.folder.id; })) denied = true; else here = await limit.of(env.files(list.folder.id));
      } catch (e) { if (env.cause(e) === "access") denied = true; else trouble = true; }
      seen = { list: list, here: here, denied: denied, trouble: trouble };
    }
    async function readList(limit) {
      try { await limit.of(env.again(limit.still)); lost = false; } catch (e) { lost = true; }
      tried = clockMs();
    }
    // Reads the list (unless it was read just now) and the folder. The page stays as it is until both are there, or the time is over: only the
    // button says "Looking". But a list that got too old loses its green first, also when a look is still running.
    async function look(listToo) {
      var was = busy;
      busy = true;
      if (old() && !drawnOld) whenFree(paint);
      if (was) return;
      var s, before = seen.here, line = lineNow(), limit = timeLimit();
      mark();
      try {
        if (listToo) { await readList(limit); said = lost ? "The list could not be read again just now, so this is still the one from before. Try again in a minute." : ""; }
        s = env.source();
        if (s.status === "ready") { await folder(s.list, limit); if (tell && !said && !seen.trouble && !seen.denied) said = "Looked again " + when(env.now(), env.now()) + (before && seen.here && seen.here.length > before.length ? ": a new file is in the folder." : "."); }
        else seen = {};
      } finally { busy = tell = false; mark(); after(line); }
    }
    // The reader may be on another page by now: this page, or the one with a line from here, follows.
    function after(line) {
      var on = env.onScreen();
      if (on === "page") { whenFree(paint); due(); } else if (on === "line" && lineNow() !== line) whenFree(env.changed);
    }
    // Opened from the menu, or drawn with a list that came in another way: what was read long ago is read again.
    function due() {
      var s = env.source();
      if (s.status === "loading" || busy) return;
      if (age() > AGAIN_MS) look(true); else if (s.status === "ready" && seen.list !== s.list) look(false);
    }
    function lineNow() { var s = env.source(); return JSON.stringify([s.status, s.list, home()]); }
    var root = null;
    function mark() {
      var b = root.querySelector('.in-page [data-in="look"]');
      if (!b) return;
      b.textContent = busy ? "Looking\u2026" : "Look again";
      if (busy) b.setAttribute("aria-disabled", "true"); else b.removeAttribute("aria-disabled");
    }
    // The line on Home, and the one on the report of a month.
    function home() {
      var s = env.source();
      if (s.status === "failed" || s.status === "newer") return { kind: "month_files", level: "idle", word: "Not loaded", name: "List of monthly files", title: "List of monthly files", detail: "" };
      return s.status === "ready" ? alert(s.list, env.now(), reading()) : null;
    }
    function waits(ym) {
      var s = env.source();
      if (s.status === "failed" || s.status === "newer") return waiting("Not known which files are missing for " + monthName(ym) + ":", "the list of monthly files could not be loaded.", 0);
      return s.status === "ready" ? waitsHtml(s.list, ym, esc, env.now()) : "";
    }
    // On Home and on a report: a list that was read long ago is read again, and the line follows when it says something else.
    async function visit() {
      if (busy || env.source().status === "loading" || age() <= SURE_MS) return;
      var line = lineNow(), limit = timeLimit();
      busy = true;
      try { await readList(limit); } finally { busy = false; after(line); }
    }
    function mount(view) {
      root = view;
      watchPresses();
      root.addEventListener("click", function (e) {
        var b = e.target.closest && e.target.closest(".in-page [data-in]"), act = b && b.getAttribute("data-in"), m = b && b.getAttribute("data-inmonth");
        if (!b) return;
        if (act === "look") { tell = true; look(true); return; }        // while it is looking already, the answer is told when it is there
        if (act === "show") { shown[m] = !shown[m]; env.draw(); return; }
        all = true; m = root.querySelectorAll('.in-page [data-incard="finished"] [data-in="show"]').length; env.draw();
        b = root.querySelectorAll('.in-page [data-incard="finished"] [data-in="show"]')[m];    // the button is gone: on to the first month that it added
        if (b) b.focus();
      });
      // Back from the upload in another window or tab: the new file shows by itself.
      function back() {
        if (document.visibilityState !== "visible" || env.onScreen() !== "page" || env.source().status === "loading") return;
        if (age() > AGAIN_MS) look(true); else whenFree(paint);
      }
      document.addEventListener("visibilitychange", back); window.addEventListener("focus", back);
      // The page stays open: its words follow the clock, and a list that got old is read again before anybody is blamed for it.
      setInterval(function () {
        var on = env.onScreen(), again = old() && age() > SURE_MS;
        if (!on || document.visibilityState !== "visible") return;
        if (on === "line") { if (again) visit(); } else if (again) look(true); else whenFree(paint);
      }, TICK_MS);
      return due;
    }
    return { html: html, mount: mount, home: home, waits: waits, visit: visit, whenFree: whenFree, asked: function () { var s = env.source(); return s.status === "ready" ? askView(s.list, env.now()) : null; } };
  }

  return { SUBS: SUBS, subOf: subOf, HOSTS: HOSTS, STATUS: STATUS, LOOSE: LOOSE, STALE_MS: STALE_MS, FULL: FULL, read: read, model: model, alert: alert, waitsHtml: waitsHtml, targetHtml: targetHtml, opens: opens, make: make };
});
