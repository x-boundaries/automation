/* XB Performance Hub: how the page "Monthly files" sends the files that a person picks into the upload folder on Google Drive (#520).
 * Pairs with hub_inputs.js, which has the button, the list and the folder.
 *
 * A call to Google Drive carries at most 1 MiB, so every file goes in parts of PART bytes, a small one as part 1 of 1. The name of a part
 * says all that the server PC must know, because it can read nothing else that this page could give Google Drive with a file:
 *   partName(name, sha256, saved, n, of) -> "<the first 40 letters of the name>.<sha256 of the whole file>.<when it was saved, as
 *     20270104-090000 in Singapore>.<n>-of-<of>.xbpart". saved: the file's own time in ms. part_name in scripts/marketplace_file_desk.py makes the
 *     same name, and a test holds the two together.
 *   partOf(title) -> { name, sha, saved, n, of }, or null when it is no such name. saved: as it stands in the name.
 *
 * make(env) -> the files of this visit, one line for each:
 *   { add(files) sends what was picked, again() sends once more what was not sent, html() -> the lines, said() -> the one line for all, sends() ->
 *     whether it is sending now, waits() -> whether a sent file has no answer of the server PC yet, shas() -> the files that have a line here }.
 *   env = { esc, now() (Singapore time), takes() -> { endings, most }, what the server PC takes, folder() -> Promise of { id, files }, the upload
 *     folder as it is now, or a failure; create(input) -> Promise of Google Drive's answer, told(sha, since) -> what the server PC says of a file
 *     that was sent at `since`: { isIn, tone, pill, words }, or null; changed() after every change here, done() after a press was worked off }.
 *   env.create must never try twice by itself: then a file could be there twice.
 *
 * What it says: a file is "Sent" once Google Drive has confirmed every part. That it is in, only the server PC can say (told).
 * What it never does: send a file that is in, or a part that is in the folder already; send again by itself after an answer that did not
 *   come (AMBIGUOUS): then it looks into the folder, and what is not there waits for the person. Google Drive said "too many" (rate_limited): nothing
 *   was sent, so the same part may go again after the wait.
 *   The same content saved at another time is another download, so it goes: the first one can have been refused for its time.
 * Every press asks Google Drive anew. Nothing of an earlier refusal is remembered.
 * No file name, id or amount is stored or logged. Tests: tests/test_hub_import.py. */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubImport = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var PART = 720 * 1024, KEEPS = 40, ENDING = ".xbpart";
  var ANSWER_MS = 120000, WAIT_MS = 15000, LONGEST_WAIT_MS = 60000, TRIES = 3;      // for one part
  var STILL_MS = 45 * 60000;                                                        // so long after sending it is worth asking for an answer
  var AMBIGUOUS = ["server_unavailable", "upstream_error", "response_too_large", "cancelled", "no_answer"];
  var RETURN = "Then press Try again.", FOLDER = "Use Open the folder instead, or tell the owner.";
  // Why a file was not sent. Each ends with what the person can do.
  var WORDS = {
    needs_reauth: "Your connection to Google Drive has ended. Connect it again in Claude: Settings, Connectors. " + RETURN,
    server_not_connected: "Google Drive is not connected for you. Connect it in Claude: Settings, Connectors. " + RETURN,
    server_not_found: "Google Drive is not connected for you. Connect it in Claude: Settings, Connectors. " + RETURN,
    selection_required: "You have more than one Google Drive connection. Press Try again and choose one when Claude asks.",
    not_in_manifest: "This page may not add files to Google Drive for you. Allow it in the page's permissions. " + RETURN,
    approval_required: "Claude needs your OK for it. Press Try again and choose Allow.",
    consent_required: "Claude needs your OK for it. Press Try again and choose Allow.",
    blocked_by_policy: "This page may not add files to Google Drive for you. " + FOLDER,
    tool_error: "Google Drive refused it. Your Google account may have no right to add files to this folder. Ask the owner.",
    no_folder: "Your Google account cannot open the upload folder. Ask the owner.",
    rate_limited: "Google Drive had too many requests. Wait a minute. " + RETURN,
    not_granted: "This view cannot send files. Open the page in a browser on claude.ai. " + RETURN,
    capability_disabled: "This view cannot send files. Open the page in a browser on claude.ai. " + RETURN,
    held_export: "This view cannot send files. Open the page in a browser on claude.ai. " + RETURN,
    unreadable: "This computer could not read the file. It was moved, changed or is open in another program. Pick it again.",
    look: "The upload folder could not be read, so nothing was sent. Wait a minute. " + RETURN,
    "?": "It could not be sent. Press Try again. When that does not help, use Open the folder."
  };
  var UNSURE = "Google Drive did not answer in time, so a part may be missing. Press Try again: only what is not there is sent.";
  function has(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }

  // ---- The name of a part
  function letters(name) { return Array.from(String(name).normalize("NFC")); }        // not half of a letter that is two for the browser
  function partName(name, sha, saved, n, of) {
    var at = new Date((Math.floor(saved / 1000) * 1000 || 0) + 8 * 3600000).toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
    return letters(name).slice(0, KEEPS).join("") + "." + sha + "." + at + "." + n + "-of-" + of + ENDING;
  }
  function partOf(title) {
    var m = /^([^]+)\.([0-9a-f]{64})\.(\d{8}-\d{6})\.(\d{1,2})-of-(\d{1,2})(?: \(\d+\))?\.xbpart$/.exec(String(title));
    return m && +m[4] >= 1 && +m[4] <= +m[5] ? { name: m[1], sha: m[2], saved: m[3], n: +m[4], of: +m[5] } : null;
  }
  // Two names with the same key are the same part, whatever the person called the file.
  function keyOf(title) { var p = partOf(title); return p && [p.sha, p.saved, p.of, p.n].join(); }

  // ---- The bytes
  async function shaOf(bytes) {
    return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }
  function base64(bytes) {
    var s = "";
    for (var i = 0; i < bytes.length; i += 32768) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 32768));
    return btoa(s);
  }
  function mega(n) { return Math.round(n / 1048576) + " MB"; }
  function count(n) { return n + (n === 1 ? " file" : " files"); }
  function pause(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  function make(env) {
    // saved: read once. A browser that does not know when a file was saved says the time of now, another one each time that it is asked.
    // state: "wait", "send", "sent" (every part is confirmed), "in" (it was in before), "not" (not sent, can go again), "unsure" (the same, but a part may be there), "no" (nothing to send again)
    var items = [], running = false;
    function set(x, state, words) { x.state = state; x.words = words || ""; env.changed(); }
    function ready(x) { return x.state === "wait"; }
    function rest(x) { return x.state === "not" || x.state === "unsure"; }

    // What needs no look into the file. The endings and the size are those of the server PC.
    function refused(file) {
      var takes = env.takes(), dot = file.name.lastIndexOf("."), ending = dot < 0 ? "" : file.name.slice(dot + 1).toLowerCase();
      if (/^(crdownload|part|partial|download|tmp)$/.test(ending)) return "The download was not finished. Download the file again.";
      if (takes.endings.indexOf(ending) < 0) return "Not a file from this list: those end in " + takes.endings.map(function (e) { return "." + e; }).join(", ").replace(/, ([^,]*)$/, " or $1") + ".";
      if (!file.size) return "The file is empty. Download it again.";
      return file.size > takes.most ? "It is too large for a file from this list: more than " + mega(takes.most) + "." : "";
    }
    function add(files) {
      items = items.filter(function (x) { return x.state !== "no" && x.state !== "in" && !answer(x); });      // what is settled makes room
      Array.from(files).forEach(function (file) {
        var why = refused(file);
        items.push({ file: file, name: file.name, saved: file.lastModified, state: why ? "no" : "wait", words: why, sha: "", n: 0, of: 0, at: "" });
      });
      return go();
    }
    function again() { items.filter(rest).forEach(function (x) { x.state = "wait"; x.words = ""; }); return go(); }

    // One file after the other. When Google Drive does not take one, the others would fare the same: they wait for the next press.
    async function go() {
      if (running) { env.changed(); return; }
      running = true;
      var x, look = { fresh: false };
      env.changed();
      try {
        while ((x = items.filter(ready)[0])) {
          try { await send(x, look); } catch (e) {
            var code = String(e && e.code || "?"), unsure = AMBIGUOUS.indexOf(code) >= 0;
            set(x, code === "unreadable" ? "no" : unsure ? "unsure" : "not", unsure ? UNSURE : has(WORDS, code) ? WORDS[code] : WORDS["?"]);
            if (code !== "unreadable") items.filter(ready).forEach(function (y) { y.state = "not"; y.words = "It was not its turn yet, because the file before it could not be sent."; });
          }
        }
      } finally { running = false; env.changed(); env.done(); }
    }
    async function send(x, look) {
      var bytes, told;
      set(x, "send");
      try { bytes = new Uint8Array(await x.file.arrayBuffer()); } catch (e) { throw { code: "unreadable" }; }
      x.sha = await shaOf(bytes); x.of = Math.ceil(bytes.length / PART);
      items = items.filter(function (y) { return y === x || y.sha !== x.sha; });       // the same file picked again: one line
      if ((told = env.told(x.sha, "")) && told.isIn) return set(x, "in");
      if (!look.fresh) await lookInto(look);
      for (x.n = 1; x.n <= x.of; x.n++) {
        if (isThere(look, x)) continue;
        env.changed();
        await put(x, bytes.subarray((x.n - 1) * PART, x.n * PART), look);
      }
      x.at = env.now(); x.file = null;
      set(x, "sent");
    }
    async function lookInto(look) {
      var now;
      try { now = await env.folder(); } catch (e) { throw { code: e && has(WORDS, e.code) && AMBIGUOUS.indexOf(e.code) < 0 ? e.code : "look" }; }
      look.fresh = true; look.id = now.id;
      look.parts = {};
      now.files.forEach(function (f) { var key = keyOf(f.title); if (key) look.parts[key] = true; });
    }
    function titleOf(x) { return partName(x.name, x.sha, x.saved, x.n, x.of); }
    function isThere(look, x) { return has(look.parts, keyOf(titleOf(x))); }
    async function put(x, bytes, look) {
      var input = { title: titleOf(x), parentId: look.id, contentMimeType: "application/octet-stream", disableConversionToGoogleType: true, base64Content: base64(bytes) };
      for (var turn = 1; ; turn++) {
        try {
          var r = await answered(env.create(input));
          if (!r || !r.id) throw { code: "no_answer" };       // whatever came is no confirmation
          look.parts[keyOf(input.title)] = true;
          return;
        } catch (e) {
          if (e && e.code === "rate_limited" && turn < TRIES) { await pause(Math.min(e.retryAfterMs || WAIT_MS, LONGEST_WAIT_MS)); continue; }
          if (!e || AMBIGUOUS.indexOf(e.code) < 0) throw e;
          // It can be there. Only the folder can tell, and when it cannot, the person is told that nobody knows.
          try { await lookInto(look); } catch (e2) { throw { code: "no_answer" }; }
          if (!isThere(look, x)) throw { code: "no_answer" };
          return;
        }
      }
    }
    function answered(p) {
      var timer, late = new Promise(function (ok, no) { timer = setTimeout(function () { no({ code: "no_answer" }); }, ANSWER_MS); });
      return Promise.race([p, late]).finally(function () { clearTimeout(timer); });
    }

    // ---- What it says
    function answer(x) { return x.state === "in" || x.state === "sent" ? env.told(x.sha, x.at) : null; }
    function line(x) {
      var told = answer(x);
      if (told) return x.state === "in" ? { tone: told.tone, pill: told.pill, words: "You have this one already, so it was not sent. " + told.words } : told;
      if (x.state === "wait") return { tone: "idle", pill: "Waits its turn", words: "" };
      if (x.state === "send") return { tone: "info", pill: "Sending", words: x.of > 1 && x.n ? "Part " + Math.min(x.n, x.of) + " of " + x.of : "" };
      if (x.state === "sent") return { tone: "info", pill: "Sent, being checked", words: "The server PC looks at it within about 15 minutes." };
      if (x.state === "in") return { tone: "idle", pill: "You have this one", words: "It was not sent again." };       // the list has changed since
      return { tone: x.state === "no" ? "warn" : "crit", pill: x.state === "unsure" ? "Not sure" : "Not sent", words: x.words };
    }
    function html() {
      if (!items.length) return "";
      return '<ul class="in-files">' + items.map(function (x) {
        var l = line(x);
        return '<li><span class="pill ' + l.tone + '">' + env.esc(l.pill) + "</span><span><b>" + env.esc(x.name) + "</b>" + (l.words ? '<span class="in-small">' + env.esc(l.words) + "</span>" : "") + "</span></li>";
      }).join("") + "</ul>" + (!running && items.some(rest) ? '<div><button type="button" data-in="again">Try again</button></div>' : "");
    }
    function said() {
      var n = function () { var states = Array.from(arguments); return items.filter(function (x) { return states.indexOf(x.state) >= 0; }).length; }, left = n("wait", "send");
      if (running && left) return "Sending: " + count(left) + " to go. Leave this page open until it is done.";
      return [[n("sent"), "sent"], [n("unsure"), "not sure"], [n("not", "no"), "not sent"]].filter(function (x) { return x[0]; }).map(function (x) { return count(x[0]) + " " + x[1] + "."; }).join(" ");
    }
    function waits() { return items.some(function (x) { return x.state === "sent" && Date.parse(env.now()) - Date.parse(x.at) < STILL_MS && !env.told(x.sha, x.at); }); }
    return { add: add, again: again, html: html, said: said, sends: function () { return running; }, waits: waits, shas: function () { return items.map(function (x) { return x.sha; }).filter(Boolean); } };
  }

  return { PART: PART, WORDS: WORDS, partName: partName, partOf: partOf, make: make };
});
