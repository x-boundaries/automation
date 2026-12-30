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
 *     loose: [{ name, code (a key of LOOSE), words, id, changed }] } files in the upload folder that are on no row
 *   id, changed: which file in the upload folder it is: Google Drive's own id of it, and the time of its last change with seconds, as the
 *   server PC saw both. id is "" while the PC has none. A row has both keys when its file is in the upload folder, so always for "wrong_file".
 *   One id stands on the list once.
 *   The id is private: it stands in the list only, never on the page, in a message or in a test.
 *   months: from the first one to the running one without a gap, and none after it. The page names a finished month that is not there.
 *   file is the name of the file that is in, of the wrong one for "wrong_file", and "" where there is none. words are "In, checked" for
 *   "checked" and for nothing else; only a file that is in has words that start with "In,". why may be "", except for "wrong_file",
 *   where it starts with file, letter by letter: the page writes the name that Google Drive shows now in its place.
 *   choose and path may be "" where there is nothing to download. A key that is not named here is left alone. A status or a code that this
 *   page does not know is shown as not known, on its own line; the rest of the list stays.
 *
 * Which file is which: a reason of the list stands beside a file only when Google Drive has the same id for it and it has not changed since
 *   (the two times differ by less than SAME_MS; of a folder in it the PC sees another time, so there the id is enough). No name is compared for that: the server PC sees other names than Google Drive shows, and
 *   people use a name again. In all other cases the page says only what it knows itself (SAY), in the folder part and on the file's row:
 *   - the entry's file is gone: a line of its own says so. It stands for no other file;
 *   - the file has changed, or no entry has its id: "Arrived, being checked". One that nothing on the list can be and that was there well
 *     before the look (SETTLE_MS) is "Not on the list";
 *   - the entry has no id: "Cannot be told". So is every file without an entry that was there when the PC looked: it can be that one;
 *   - the file is not found, and the folder has more files than the page can see: "Cannot be told";
 *   - two files have one name and one time and not the same reason, so a person cannot tell them apart: "Cannot be told";
 *   - the folder was not read: "Cannot be told".
 *   Every file in the folder is shown, and every entry too, but for one that a file with "Cannot be told" stands for.
 *
 * model(list, { now, here, denied }) -> what the page shows. here: the files in the upload folder now, as Google Drive gives them (id, title,
 *   createdTime, modifiedTime, mimeType), or null while that is not known. A list older than STALE_MS, or a folder that the person cannot open, has nothing green.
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
  var SAME_MS = 2000, BACK_MS = 100;                // two readings of one time differ by less; a press comes this soon after the focus
  var FEW = 3, FULL = 100, FOLDER = "application/vnd.google-apps.folder", IN_CHECKED = "In, checked", NOT_KNOWN = "Not known, being looked into", IF_STAYS = "If this stays, tell the owner.";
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
  // What the page itself says of a file that has no reason of the list.
  var UNTOLD = "Cannot be told", SAY = {
    unread: "The upload folder has not been read yet, so keep this file.",
    unseen: "The folder holds more files than this page can see, and this one is not among them. Keep it if it is there.",
    unsure: "The list does not say for sure which file this is. Keep it until the server PC has looked again. " + IF_STAYS,
    gone: "This file is not in the folder any more. It leaves the list at the next look.",
    changed: "This file has changed since the server PC looked at it, so it is checked again. " + IF_STAYS
  };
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
    function moment(t, exact) { return /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?\+08:00$/.test(t) && (!exact || t.length === 25) && !isNaN(Date.parse(t)) && clock(t).slice(0, 10) === t.slice(0, 10); }
    // Which file in the upload folder a line is about. may: a line that need not have one.
    function fileOf(o, what, may) {
      if (may && !has(o, "id")) return { id: "", changed: NaN };
      var id = text(o, "id", what, true), changed = text(o, "changed", what, !id);
      if (id && !moment(changed, true)) throw bad(what + " changed");
      if (id && has(ids, id)) throw bad(what + " id is on the list twice");
      ids[id] = true;
      return { id: id, changed: Date.parse(changed) };
    }
    function known(table, code) { return has(table, code) ? code : "?"; }
    var ids = {}, form = String(thing(raw, "list").schema), v = form.indexOf(FORM) === 0 ? form.slice(FORM.length) : "";
    if (!/^\d+$/.test(v) || +v < VERSION) throw bad("schema");
    if (+v > VERSION) throw fail("files_newer", form);
    var at = text(raw, "looked_at", "list"), f = thing(raw.folder, "folder"), seen = {};
    if (!moment(at)) throw bad("looked_at");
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
            choose: text(x, "choose", what, !todo), address: text(x, "address", what, true), path: text(x, "path", what, !todo), waits: text(x, "waits", what), file: file, seen: fileOf(x, what, code !== "wrong_file") };
        }) };
      }),
      loose: list(raw, "loose", "list", true).map(function (x, i) {
        var what = "loose " + i, code = known(LOOSE, text(thing(x, what), "code", what));
        return { name: text(x, "name", what), code: code, words: text(x, "words", what, code === "arriving" || code === "?"), seen: fileOf(x, what) };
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
  // ---- The files in the upload folder now, against what the list says of them. The rule is at the top (which file is which).
  // -> { files: what stands in the folder part, rows: [{ file, words }], what a row says of its file in the upload folder }
  function folderView(list, here, now) {
    var at = Date.parse(list.lookedAt), arrived = isStale(list, now) ? "Arrived, not checked yet" : ARRIVED, shown = [], rest = [], rows = [];
    var files = (here || []).map(function (r) {
      var f = { id: r.id, name: String(r.title).normalize("NFC").replace(/\s+/g, " ").trim(), came: Date.parse(r.createdTime || r.modifiedTime || ""), changed: Date.parse(r.modifiedTime || ""), isFolder: r.mimeType === FOLDER, state: "", why: "" };
      f.time = isNaN(f.changed) ? "" : when(new Date(f.changed).toISOString(), now);
      return f;
    });
    function line(pill, name, words) { return { tone: pill[0], pill: pill[1], name: name, words: words }; }
    var entries = list.loose.map(function (x) { return { seen: x.seen, name: x.name, why: x.words, pill: LOOSE[x.code] }; });
    list.months.forEach(function (m) { m.files.forEach(function (f) { if (f.file && !STATUS[f.status].isIn) entries.push({ seen: f.seen, name: f.file, why: f.why, row: f }); }); });
    entries.forEach(function (e) {
      var f = e.file = files.filter(function (x) { return e.seen.id && x.id === e.seen.id; })[0];
      e.state = !here ? "unread" : f ? (f.isFolder || Math.abs(f.changed - e.seen.changed) < SAME_MS ? "sure" : "changed") : !e.seen.id ? "unsure" : here.length < FULL ? "gone" : "unseen";
      if (f) { f.state = e.state; f.why += JSON.stringify([e.row ? "row" : e.pill, e.why]); }
    });
    // For the reader: files that have one name are told apart by their time.
    files.forEach(function (f) {
      var alike = files.filter(function (x) { return x.name === f.name; }), same = alike.filter(function (x) { return x.time === f.time; });
      f.which = alike.length < 2 ? "" : "There are " + alike.length + " files with this name." + (same.length === alike.length ? "" : (same.length > 1 ? " This is about the " + same.length : " This is the one") + " last changed " + f.time + ".");
      f.twin = same.some(function (x) { return x.state !== f.state || x.why !== f.why; });
    });
    entries.forEach(function (e) { if (e.state === "sure" && e.file.twin) e.state = "unsure"; });
    // The entries without an id, and the files that they can be. With enough of them a line of the entry would name one of them twice.
    var open = entries.filter(function (e) { return e.state === "unsure" && !e.file; }), can = open.length ? files.filter(function (f) { return !f.state && !(f.came > at); }) : [];
    files.forEach(function (f) {
      if (f.state === "sure" && !f.twin) return;        // it stands with its reason
      var came = isNaN(f.came) ? "" : when(new Date(f.came).toISOString(), now, true);
      if (f.state === "changed") rest.push(line(["info", arrived], f.name, SAY.changed));
      else if (f.twin || can.indexOf(f) >= 0) rest.push(line(["info", UNTOLD], f.name, SAY.unsure));
      else if (f.came > at - SETTLE_MS) rest.push(line(["info", arrived], f.name, came));
      else rest.push(line(["warn", "Not on the list"], f.name, "The list of " + when(list.lookedAt, now, true) + " does not name this file. " + (isStale(list, now) ? "" : "One that you just moved here is checked within about 15 minutes. ") + IF_STAYS));
    });
    entries.forEach(function (e) {
      var sure = e.state === "sure";
      if (e.row) rows.push({ file: e.row, words: sure ? [e.file.name + (e.why.indexOf(e.name) ? ": " + e.why : e.why.slice(e.name.length)), e.file.which].filter(Boolean).join(" ") : SAY[e.state] });
      else if (sure) shown.push(line(e.pill, e.file.name, [e.why, e.file.which].filter(Boolean).join(" ")));
      else if (!e.file && !(e.state === "unsure" && can.length >= open.length)) shown.push(line(["idle", e.state === "gone" ? "Not found in the folder" : UNTOLD], e.name, SAY[e.state]));
    });
    return { files: shown.concat(rest), rows: rows };
  }
  function model(list, o) {
    var stale = isStale(list, o.now), calm = stale || !!o.denied, months = list.months.map(function (m) { return monthView(m, calm); });
    var busy = list.months.filter(function (m) { return todo(m).length; }).sort(oldest), n = busy.reduce(function (s, m) { return s + todo(m).length; }, 0);
    var open = months.filter(function (m) { return !m.done; }).sort(function (a, b) { return !b.todo - !a.todo ? !a.todo - !b.todo : oldest(a, b); });
    var lacks = absent(list, o.now), odd = [].concat.apply([], list.months.map(notKnown)).length, folder = folderView(list, o.here, o.now);
    return { stale: stale, denied: !!o.denied, here: !!o.here, full: !!o.here && o.here.length >= FULL, todo: n, open: open, absent: lacks, folder: folder.files, rows: folder.rows, link: opens(list.folder.link, "Drive"),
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
    // whole: the look that is running reads the list too. away: the person is in another window or tab. next: the look that is still owed.
    var FOLDER = 1, LIST = 2, whole = false, away = false, next = 0;
    // before: the folder as it was before the look. follows: the next look belongs to the last one, so it counts from the same folder.
    var before = null, follows = false;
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
    // The focus comes a millisecond before the press that brought the window back. So this drawing waits a moment, and then for that press.
    // The green of a list that got too old goes at once: only its colour, so nothing moves.
    function paintSoon() {
      root.querySelectorAll(".in-page .pill.ok").forEach(function (e) { e.classList.replace("ok", "idle"); });
      setTimeout(function () { whenFree(paint); }, BACK_MS);
    }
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
          var own = v.rows.filter(function (x) { return x.file === r.file; })[0];      // of a file in the upload folder the page says itself what counts
          return '<tr role="row" data-file="' + esc(r.file.kind) + '" data-status="' + r.file.status + '"' + (r.todo ? ' class="todo"' : "") + ">" + td("in-name", esc(r.file.name)) +
            td("in-status", pill(r.tone, r.file.words) + [r.file.status === "?" ? r.file.file : "", own ? own.words : r.file.why].filter(Boolean).map(function (t) { return '<span class="in-small">' + esc(t) + "</span>"; }).join("")) + td("in-do", todoCell(m, r, v)) + td("in-wait", '<span class="in-label">What waits for it: </span>' + esc(r.file.waits)) + "</tr>";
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
      if (old() && !drawnOld) paintSoon();
      if (was) return;
      whole = listToo; next = 0;
      if (!follows) before = seen.here;
      var s, line = lineNow(), limit = timeLimit();
      mark();
      try {
        if (listToo) { await readList(limit); said = lost ? "The list could not be read again just now, so this is still the one from before. Try again in a minute." : ""; }
        s = env.source();
        if (s.status === "ready") { await folder(s.list, limit); if (tell && !said && !seen.trouble && !seen.denied) said = "Looked again " + when(env.now(), env.now()) + (before && seen.here && seen.here.length > before.length ? ": a new file is in the folder." : "."); }
        else seen = {};
      } finally { busy = false; follows = !!next; if (!follows) tell = false; mark(); after(line); }
    }
    // The reader may be on another page by now: this page, or the one with a line from here, follows.
    function after(line) {
      var on = env.onScreen();
      if (on === "page") { whenFree(paint); due(); } else if (on === "line" && lineNow() !== line) whenFree(env.changed);
    }
    // Opened from the menu, or drawn with a list that came in another way: what was read long ago is read again, and what is owed is done.
    function due() {
      var s = env.source();
      if (s.status === "loading" || busy) return;
      if (next === LIST || age() > AGAIN_MS) look(true); else if (next || s.status === "ready" && seen.list !== s.list) look(false);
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
      busy = true; whole = false;        // it does not read the folder
      try { await readList(limit); } finally { busy = false; after(line); }
    }
    function mount(view) {
      root = view;
      watchPresses();
      root.addEventListener("click", function (e) {
        var b = e.target.closest && e.target.closest(".in-page [data-in]"), act = b && b.getAttribute("data-in"), m = b && b.getAttribute("data-inmonth");
        if (!b) return;
        // While it is looking already, the answer is told when it is there. A look at the folder only is followed by one at the list too.
        if (act === "look") { tell = true; if (busy && !whole) next = LIST; look(true); return; }
        if (act === "show") { shown[m] = !shown[m]; env.draw(); return; }
        all = true; m = root.querySelectorAll('.in-page [data-incard="finished"] [data-in="show"]').length; env.draw();
        b = root.querySelectorAll('.in-page [data-incard="finished"] [data-in="show"]')[m];    // the button is gone: on to the first month that it added
        if (b) b.focus();
      });
      /* Back from the upload in another window or tab: the folder is read again each time, also a moment after the last look, so a new file shows
       * by itself and a reason goes with the file it was for. The list can wait a minute. A look that is running when they come back can have seen
       * the folder as it was, so one more follows it; another page of the Hub leaves it for when this one opens. The browser can tell one return
       * twice, by the tab and by the window. */
      function back() {
        if (document.visibilityState !== "visible") { away = true; return; }
        if (!busy || away) next = Math.max(next, FOLDER);
        away = false;
        if (env.onScreen() === "page" && env.source().status !== "loading") look(age() > AGAIN_MS);
      }
      document.addEventListener("visibilitychange", back); window.addEventListener("focus", back);
      window.addEventListener("blur", function (e) { if (e.target === window) away = true; });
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
