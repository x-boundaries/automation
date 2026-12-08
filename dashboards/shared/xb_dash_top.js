/* XB dashboards: the shared top section, the Ask Claude panel shell and the full-preload splash.
 *
 * One source for every XB dashboard page (XB Performance Hub, the stock dashboard, the AR/AP
 * tracker). The private page sources embed this file unchanged between BEGIN/END markers with
 * scripts/dashboard_embed.py, which also embeds dashboards/shared/xb_dash_top.css.
 * tests/test_xb_dash_top.py runs it under Node (logic) and headless Chrome (layout) on fake data.
 *
 * What it draws (classes start with "xbt-"; colours, fonts and radii come only from the page's
 * CSS variables, so each page keeps its own tokens):
 *   1. mountBand      the navy band: eyebrow line and page title on the left, an optional
 *                     "Data as of ..." line on the right.
 *   2. mountControls  the page's filters (dropdowns or segmented buttons) and its actions, all
 *                     right-aligned, with the primary action (Reload) last.
 *   3. mountAsk       the Ask Claude panel shell: heading and one muted line on the left; the
 *                     conversation log; up to 3 starter questions; the question box; the chat bar
 *                     (Model, Reasoning, New chat, Send or Stop) on the right with a status line on
 *                     the left. It sends nothing itself: the page's Ask engine gets onSend, onStop,
 *                     onNewChat and onPick callbacks and writes the answers back with addMessage.
 *   4. mountSplash    the full-page Google Drive splash: loads every listed file (at most 4 at a
 *                     time), ticks each one off, says which file is still loading after 15
 *                     seconds, and unlocks the page only when every file has loaded. A failed file
 *                     turns the card red, names the file and its cause, gives a reference code and
 *                     a Try again button, and the page (with every figure) stays hidden.
 *
 * Layout rules (owner, 8 Dec 2026): clickable controls sit on the right of their row with the main
 * action last; headings, labels, help text and figures stay on the left; at phone width (640px and
 * under) controls stack full width and every target is at least 44px tall. The DOM order equals the
 * visual order (no row-reverse, no CSS order, no positive tabindex), so keyboard focus follows the
 * screen.
 *
 * Privacy: the conversation lives in the page's memory only. The Model and Reasoning choice is kept
 * in localStorage (wrapped, so a blocked store changes nothing). No business data or rules text
 * lives here; per-page wording, files and rules stay in the private page source.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBDashTop = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var Q_MAX = 8000;
  var MAX_STARTERS = 3;
  var SLOW_AFTER_MS = 15000;
  var CONCURRENCY = 4;
  var FILE_TIMEOUT_MS = 120000;
  var STORAGE_KEY = "xb.dash.ask.pick";

  var DEFAULT_MODELS = [
    { key: "opus", label: "Opus 5.5" },
    { key: "sonnet", label: "Sonnet 5.5" },
    { key: "haiku", label: "Haiku 5.5", note: "Haiku may ignore the reasoning level." }
  ];
  var DEFAULT_EFFORTS = [
    { key: "low", label: "Low" },
    { key: "medium", label: "Medium" },
    { key: "high", label: "High" }
  ];

  var TEXT = {
    askHeading: "Ask Claude",
    askSubline: "Runs only when you press Send, and uses your Claude usage.",
    inputLabel: "Your question (Enter sends, Shift+Enter for a new line)",
    off: "Ask Claude is not available in this view.",
    waiting: "Send is off until this page's figures have loaded.",
    stale: "The last read failed, so the chat is off until Reload reads it again.",
    thinking: "Thinking…",
    usage: "uses your Claude usage",
    you: "You",
    claude: "Claude",
    splashEyebrow: "X-Boundaries",
    splashHeading: "Loading figures from Google Drive…",
    splashIntro: "This page reads its figures from the company Google Drive using your own Google Drive connection.",
    failCause: "Google Drive did not return this file. Check your connection, then try again.",
    tryAgain: "Try again",
    reloading: "Reloading…"
  };

  // ---------------------------------------------------------------- small helpers (pure)

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function fail(msg) {
    var e = new Error("xb_dash_top: " + msg);
    e.code = "XBT_CONFIG";
    throw e;
  }

  function idOk(id) {
    return typeof id === "string" && /^[A-Za-z][A-Za-z0-9_-]*$/.test(id);
  }

  // ---------------------------------------------------------------- 1. band

  function bandHtml(cfg) {
    cfg = cfg || {};
    if (!cfg.title) fail("band needs a title");
    return '<header class="xbt-band">' +
      '<div class="xbt-band-text">' +
      (cfg.eyebrow ? '<div class="xbt-eyebrow">' + esc(cfg.eyebrow) + "</div>" : "") +
      '<h1 class="xbt-title">' + esc(cfg.title) + "</h1></div>" +
      '<div class="xbt-band-meta" data-xbt="meta"' + (cfg.meta ? "" : " hidden") + ">" + esc(cfg.meta || "") + "</div>" +
      "</header>";
  }

  // ---------------------------------------------------------------- 2. controls row

  // Filters: [{id, label, kind: "select" (default) | "segment", options: [{value, label}], value}]
  // Actions: [{id, label, primary, title}]; the primary action (at most one) is always last.
  function orderedActions(actions) {
    var list = (actions || []).slice();
    var primaries = list.filter(function (a) { return a.primary; });
    if (primaries.length > 1) fail("a controls row takes at most one primary action");
    return list.filter(function (a) { return !a.primary; }).concat(primaries);
  }

  function controlsHtml(cfg, idp) {
    cfg = cfg || {};
    idp = idp || "xbt";
    var seen = {};
    var parts = (cfg.filters || []).map(function (f) {
      if (!idOk(f.id) || seen[f.id]) fail("filter ids must be unique plain names");
      seen[f.id] = true;
      var opts = f.options || [];
      if (!opts.length) fail("filter " + f.id + " has no options");
      if (f.kind === "segment") {
        return '<div class="xbt-field xbt-seg-field"><span class="xbt-label" id="' + idp + "-f-" + f.id + '-l">' + esc(f.label) + "</span>" +
          '<div class="xbt-seg" role="group" aria-labelledby="' + idp + "-f-" + f.id + '-l" data-xbt-filter="' + f.id + '">' +
          opts.map(function (o) {
            return '<button type="button" class="xbt-btn" data-value="' + esc(o.value) + '" aria-pressed="' +
              (String(o.value) === String(f.value) ? "true" : "false") + '">' + esc(o.label) + "</button>";
          }).join("") + "</div></div>";
      }
      return '<label class="xbt-field" for="' + idp + "-f-" + f.id + '"><span class="xbt-label">' + esc(f.label) + "</span>" +
        '<select id="' + idp + "-f-" + f.id + '" data-xbt-filter="' + f.id + '">' +
        opts.map(function (o) {
          return '<option value="' + esc(o.value) + '"' + (String(o.value) === String(f.value) ? " selected" : "") + ">" + esc(o.label) + "</option>";
        }).join("") + "</select></label>";
    });
    orderedActions(cfg.actions).forEach(function (a) {
      if (!idOk(a.id) || seen[a.id]) fail("action ids must be unique plain names");
      seen[a.id] = true;
      parts.push('<button type="button" class="xbt-btn' + (a.primary ? " xbt-primary" : "") + '" data-xbt-action="' + a.id + '"' +
        (a.title ? ' title="' + esc(a.title) + '"' : "") + ">" + esc(a.label) + "</button>");
    });
    return '<div class="xbt-controls" role="group" aria-label="' + esc(cfg.label || "Page filters") + '">' + parts.join("") + "</div>";
  }

  // ---------------------------------------------------------------- 3. Ask Claude shell

  function limitStarters(list) {
    list = (list || []).filter(function (s) { return typeof s === "string" && s.trim(); });
    if (list.length > MAX_STARTERS && typeof console !== "undefined") {
      console.warn("xb_dash_top: only the first " + MAX_STARTERS + " starter questions are shown");
    }
    return list.slice(0, MAX_STARTERS);
  }

  function startersHtml(list) {
    return limitStarters(list).map(function (s) {
      return '<button type="button" class="xbt-btn xbt-starter" data-starter="' + esc(s) + '">' + esc(s) + "</button>";
    }).join("");
  }

  function pickOptions(list, current) {
    return list.map(function (m) {
      return '<option value="' + esc(m.key) + '"' + (m.key === current ? " selected" : "") + ">" + esc(m.label) + "</option>";
    }).join("");
  }

  function askHtml(cfg, idp) {
    cfg = cfg || {};
    idp = idp || "xbt";
    var models = cfg.models || DEFAULT_MODELS;
    var efforts = cfg.efforts || DEFAULT_EFFORTS;
    return '<section class="xbt-ask" aria-labelledby="' + idp + '-askHead">' +
      '<div class="xbt-ask-head"><h2 id="' + idp + '-askHead">' + esc(cfg.heading || TEXT.askHeading) + "</h2>" +
      '<p class="xbt-muted">' + esc(cfg.subline || TEXT.askSubline) + "</p></div>" +
      '<p class="xbt-off xbt-muted" data-xbt="off" hidden>' + esc(cfg.offText || TEXT.off) + "</p>" +
      '<div class="xbt-ask-body" data-xbt="body">' +
      '<div class="xbt-log" role="log" aria-live="polite" aria-label="Conversation" data-xbt="log" hidden></div>' +
      '<div class="xbt-starters" role="group" aria-label="Starter questions" data-xbt="starters">' + startersHtml(cfg.starters) + "</div>" +
      '<div class="xbt-in"><label class="xbt-label" for="' + idp + '-askIn">' + esc(TEXT.inputLabel) + "</label>" +
      '<textarea id="' + idp + '-askIn" data-xbt="input" maxlength="' + Q_MAX + '"' +
      (cfg.placeholder ? ' placeholder="' + esc(cfg.placeholder) + '"' : "") + "></textarea></div>" +
      '<p class="xbt-reason" data-xbt="reason" role="status" hidden></p>' +
      '<div class="xbt-bar">' +
      '<p class="xbt-status xbt-muted" data-xbt="status"></p>' +
      '<div class="xbt-bar-controls">' +
      '<label class="xbt-field xbt-pick" for="' + idp + '-askModel"><span class="xbt-label">Model</span>' +
      '<select id="' + idp + '-askModel" data-xbt="model">' + pickOptions(models, models[0].key) + "</select></label>" +
      '<label class="xbt-field xbt-pick" for="' + idp + '-askEffort"><span class="xbt-label">Reasoning</span>' +
      '<select id="' + idp + '-askEffort" data-xbt="effort" title="How much the model thinks before it answers">' +
      pickOptions(efforts, efforts[efforts.length - 1].key) + "</select></label>" +
      '<button type="button" class="xbt-btn" data-xbt="new">New chat</button>' +
      '<button type="button" class="xbt-btn xbt-primary" data-xbt="send">Send</button>' +
      '<button type="button" class="xbt-btn xbt-primary" data-xbt="stop" hidden>Stop</button>' +
      "</div></div></div></section>";
  }

  // What the shell shows for a given state. s: {available, ready, stale, busy, error: {text, ref}}.
  function askControlState(s) {
    s = s || {};
    var out = {
      hidden: !s.available, sendDisabled: false, sendHidden: false, stopHidden: true,
      pickersDisabled: false, newDisabled: false, reason: "", reasonIsError: false
    };
    if (out.hidden) return out;
    if (s.busy) {
      out.sendHidden = true; out.stopHidden = false; out.pickersDisabled = true; out.newDisabled = true;
      return out;
    }
    if (s.stale) { out.sendDisabled = true; out.reason = TEXT.stale; return out; }
    if (!s.ready) { out.sendDisabled = true; out.reason = s.waitingText || TEXT.waiting; return out; }
    if (s.error && s.error.text) {
      out.reason = s.error.text + (s.error.ref ? " Reference: " + s.error.ref : "");
      out.reasonIsError = true;
    }
    return out;
  }

  function statusLine(models, efforts, pick) {
    var m = findKey(models, pick.model) || models[0];
    var e = findKey(efforts, pick.effort) || efforts[efforts.length - 1];
    return m.label + " · " + e.label + " reasoning · " + TEXT.usage + (m.note ? " · " + m.note : "");
  }

  function findKey(list, key) {
    for (var i = 0; i < list.length; i++) if (list[i].key === key) return list[i];
    return null;
  }

  function readPick(key) {
    try {
      var raw = typeof localStorage !== "undefined" ? localStorage.getItem(key) : null;
      var v = raw ? JSON.parse(raw) : null;
      return v && typeof v === "object" ? v : null;
    } catch (e) { return null; }
  }

  function writePick(key, pick) {
    try { if (typeof localStorage !== "undefined") localStorage.setItem(key, JSON.stringify(pick)); } catch (e) { /* blocked store: keep the choice in memory only */ }
  }

  // ---------------------------------------------------------------- 4. preload (pure core)

  // files: [{key, label, load: () => Promise}]. Never rejects: resolves
  //   {ok: true, results: {key: value}, timings: {key: ms}, drained} or
  //   {ok: false, failed: {key, label, error}, timings, drained}.
  // Unlock rule: ok only when every file has loaded. After the first failure no new load starts and
  // later answers are ignored, so a caller can never see a partial set. A file that has not answered
  // after timeoutMs (default 2 minutes) fails with error code "timeout". `drained` resolves once no
  // load of this run is still running, so a retry can wait for it and stay within the 4-call limit.
  function runPreload(files, opts) {
    opts = opts || {};
    if (!Array.isArray(files) || !files.length) fail("preload needs at least one file");
    var keys = {};
    files.forEach(function (f) {
      if (!f || !idOk(f.key) || keys[f.key]) fail("preload file keys must be unique plain names");
      if (!f.label || typeof f.load !== "function") fail("preload file " + f.key + " needs a label and a load function");
      keys[f.key] = true;
    });
    var limit = Math.max(1, Math.min(opts.concurrency || CONCURRENCY, CONCURRENCY));
    var slowAfter = opts.slowAfterMs == null ? SLOW_AFTER_MS : opts.slowAfterMs;
    var setTimer = opts.setTimer || function (fn, ms) { return setTimeout(fn, ms); };
    var clearTimer = opts.clearTimer || function (t) { clearTimeout(t); };
    var now = opts.now || function () {
      return typeof performance !== "undefined" && performance.now ? performance.now() : Date.now();
    };
    var onUpdate = opts.onUpdate || function () {};
    var timeoutMs = opts.timeoutMs == null ? FILE_TIMEOUT_MS : opts.timeoutMs;

    var rows = files.map(function (f) { return { key: f.key, label: f.label, status: "waiting" }; });
    var results = {}, timings = {}, started = {};
    var next = 0, done = 0, active = 0, slow = false, settled = false, failed = null;
    var drainedResolve;
    var drained = new Promise(function (r) { drainedResolve = r; });
    function checkDrained() { if (settled && active === 0) drainedResolve(); }

    function snapshot() {
      var loading = rows.filter(function (r) { return r.status === "loading"; });
      return {
        total: rows.length, done: done, active: active,
        rows: rows.map(function (r) { return { key: r.key, label: r.label, status: r.status }; }),
        slow: slow && !failed && loading.length ? loading[0].label : null,
        failed: failed ? { key: failed.key, label: failed.label } : null
      };
    }

    return new Promise(function (resolve) {
      var timer = slowAfter > 0 ? setTimer(function () {
        if (settled) return;
        slow = true;
        onUpdate(snapshot());
      }, slowAfter) : null;

      function settle(value) {
        if (settled) return;
        settled = true;
        if (timer != null) clearTimer(timer);
        onUpdate(snapshot());
        value.drained = drained;
        resolve(value);
        checkDrained();
      }

      function launch() {
        while (!settled && active < limit && next < files.length) start(next++);
      }

      function start(i) {
        var f = files[i], row = rows[i];
        var finished = false;
        row.status = "loading";
        active++;
        started[f.key] = now();
        var limitTimer = timeoutMs > 0 ? setTimer(function () {
          var e = new Error("no answer in time");
          e.code = "timeout";
          onError(e);
        }, timeoutMs) : null;
        // A load counts as running until it answers or times out, even after the run has settled.
        function finish() {
          if (finished) return false;
          finished = true;
          if (limitTimer != null) clearTimer(limitTimer);
          active--;
          return true;
        }
        function onError(err) {
          if (!finish()) return;
          if (settled) return checkDrained();
          row.status = "failed";
          timings[f.key] = Math.round(now() - started[f.key]);
          failed = { key: f.key, label: f.label, error: err };
          settle({ ok: false, failed: failed, timings: timings });
        }
        var p;
        try { p = Promise.resolve(f.load()); } catch (e) { p = Promise.reject(e); }
        p.then(function (value) {
          if (!finish()) return;
          if (settled) return checkDrained();
          row.status = "done";
          results[f.key] = value;
          timings[f.key] = Math.round(now() - started[f.key]);
          done++;
          if (done === files.length) return settle({ ok: true, results: results, timings: timings });
          onUpdate(snapshot());
          launch();
        }, onError);
      }

      launch();
      if (!settled) onUpdate(snapshot());
    });
  }

  function makeRef() {
    var t = Date.now().toString(36).toUpperCase().slice(-5);
    var r = Math.floor(Math.random() * 46656).toString(36).toUpperCase();
    return "XB-" + t + "-" + ("000" + r).slice(-3);
  }

  // ---------------------------------------------------------------- DOM mounting

  function q(root, name) { return root.querySelector('[data-xbt="' + name + '"]'); }

  function setInert(el, on) {
    if (!el) return;
    el.hidden = !!on;
    if (on) { el.setAttribute("inert", ""); el.inert = true; } else { el.removeAttribute("inert"); el.inert = false; }
  }

  function mountBand(root, cfg) {
    root.innerHTML = bandHtml(cfg);
    var meta = q(root, "meta"), title = root.querySelector(".xbt-title");
    return {
      setMeta: function (text) { meta.textContent = text || ""; meta.hidden = !text; },
      setTitle: function (text) { title.textContent = text; }
    };
  }

  function mountControls(root, cfg) {
    cfg = cfg || {};
    var idp = cfg.idPrefix || "xbt";
    root.innerHTML = controlsHtml(cfg, idp);
    var byId = {};
    (cfg.filters || []).forEach(function (f) { byId[f.id] = f; });
    var acts = {};
    (cfg.actions || []).forEach(function (a) { acts[a.id] = a; });
    function filterEl(id) { return root.querySelector('[data-xbt-filter="' + id + '"]'); }
    root.addEventListener("change", function (ev) {
      var id = ev.target.getAttribute && ev.target.getAttribute("data-xbt-filter");
      if (id && byId[id] && byId[id].onChange) byId[id].onChange(ev.target.value);
    });
    root.addEventListener("click", function (ev) {
      var btn = ev.target.closest ? ev.target.closest("button") : null;
      if (!btn || !root.contains(btn) || btn.disabled) return;
      var aid = btn.getAttribute("data-xbt-action");
      if (aid && acts[aid] && acts[aid].onClick) { acts[aid].onClick(); return; }
      var seg = btn.parentNode && btn.parentNode.getAttribute("data-xbt-filter");
      if (seg && byId[seg]) {
        api.setValue(seg, btn.getAttribute("data-value"));
        if (byId[seg].onChange) byId[seg].onChange(btn.getAttribute("data-value"));
      }
    });
    var api = {
      value: function (id) {
        var el = filterEl(id);
        if (!el) return null;
        if (el.tagName === "SELECT") return el.value;
        var on = el.querySelector('[aria-pressed="true"]');
        return on ? on.getAttribute("data-value") : null;
      },
      setValue: function (id, v) {
        var el = filterEl(id);
        if (!el) return;
        if (el.tagName === "SELECT") { el.value = v; return; }
        Array.prototype.forEach.call(el.querySelectorAll("button"), function (b) {
          b.setAttribute("aria-pressed", b.getAttribute("data-value") === String(v) ? "true" : "false");
        });
      },
      setDisabled: function (id, on) {
        var el = root.querySelector('[data-xbt-action="' + id + '"]') || filterEl(id);
        if (!el) return;
        if (el.tagName === "DIV") Array.prototype.forEach.call(el.querySelectorAll("button"), function (b) { b.disabled = !!on; });
        else el.disabled = !!on;
      }
    };
    return api;
  }

  // cfg: {heading, subline, offText, placeholder, starters, models, efforts, storageKey, idPrefix,
  //       renderAnswer(text) -> sanitised HTML string, onSend(text) -> false to keep the text,
  //       onStop(), onNewChat(), onPick({model, effort})}
  function mountAsk(root, cfg) {
    cfg = cfg || {};
    var idp = cfg.idPrefix || "xbt";
    var models = cfg.models || DEFAULT_MODELS;
    var efforts = cfg.efforts || DEFAULT_EFFORTS;
    var storageKey = cfg.storageKey || STORAGE_KEY;
    root.innerHTML = askHtml(cfg, idp);
    var el = {
      off: q(root, "off"), body: q(root, "body"), log: q(root, "log"), starters: q(root, "starters"),
      input: q(root, "input"), reason: q(root, "reason"), status: q(root, "status"),
      model: q(root, "model"), effort: q(root, "effort"), send: q(root, "send"), stop: q(root, "stop"), nw: q(root, "new")
    };
    var state = { available: true, ready: false, stale: false, busy: false, error: null };
    var statusOverride = null;
    var count = 0;

    var saved = readPick(storageKey) || {};
    var pick = {
      model: findKey(models, saved.model) ? saved.model : models[0].key,
      effort: findKey(efforts, saved.effort) ? saved.effort : efforts[efforts.length - 1].key
    };
    el.model.value = pick.model;
    el.effort.value = pick.effort;

    function paint() {
      var v = askControlState(state);
      el.off.hidden = !v.hidden;
      el.body.hidden = v.hidden;
      if (v.hidden) return;
      el.send.hidden = v.sendHidden;
      el.send.disabled = v.sendDisabled;
      el.stop.hidden = v.stopHidden;
      el.model.disabled = v.pickersDisabled;
      el.effort.disabled = v.pickersDisabled;
      el.nw.disabled = v.newDisabled;
      el.reason.textContent = v.reason;
      el.reason.hidden = !v.reason;
      el.reason.classList.toggle("xbt-error", v.reasonIsError);
      el.status.textContent = state.busy ? TEXT.thinking : (statusOverride || statusLine(models, efforts, pick));
      el.starters.hidden = count > 0 || !el.starters.children.length;
      el.log.hidden = count === 0;
    }

    function send() {
      var v = askControlState(state);
      if (v.hidden || v.sendHidden || v.sendDisabled) return;
      var text = el.input.value.trim();
      if (!text) { el.input.focus(); return; }
      el.input.value = "";
      // A new question clears the last error line, so it never sits under the next good answer.
      if (state.error) { state.error = null; paint(); }
      var keep = cfg.onSend ? cfg.onSend(text) : true;
      if (keep === false) el.input.value = text;
    }

    el.input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); send(); }
    });
    el.send.addEventListener("click", send);
    el.stop.addEventListener("click", function () { if (cfg.onStop) cfg.onStop(); });
    el.nw.addEventListener("click", function () {
      if (el.nw.disabled) return;
      api.clear();
      if (cfg.onNewChat) cfg.onNewChat();
      el.input.focus();
    });
    function onPick() {
      pick = { model: el.model.value, effort: el.effort.value };
      writePick(storageKey, pick);
      paint();
      if (cfg.onPick) cfg.onPick({ model: pick.model, effort: pick.effort });
    }
    el.model.addEventListener("change", onPick);
    el.effort.addEventListener("change", onPick);
    el.starters.addEventListener("click", function (ev) {
      var b = ev.target.closest ? ev.target.closest("[data-starter]") : null;
      if (!b) return;
      el.input.value = b.getAttribute("data-starter");
      el.input.focus();
      // A starter like "Compare <brand> by size" selects the first <...> so the viewer types over it.
      var lt = el.input.value.indexOf("<"), gt = el.input.value.indexOf(">", lt);
      if (lt >= 0 && gt > lt) el.input.setSelectionRange(lt, gt + 1);
    });

    function msgActions(box, actions) {
      var who = box.querySelector(".xbt-who-actions");
      who.innerHTML = "";
      (actions || []).forEach(function (a) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "xbt-btn xbt-link";
        b.textContent = a.label;
        b.addEventListener("click", function () { if (a.onClick) a.onClick(); });
        who.appendChild(b);
      });
    }

    var api = {
      // role: "user" | "assistant". Assistant text goes through cfg.renderAnswer (which must return
      // sanitised HTML); without it, and for user text, the text is shown as plain text.
      addMessage: function (m) {
        m = m || {};
        var box = document.createElement("div");
        box.className = "xbt-msg " + (m.role === "user" ? "xbt-user" : "xbt-assistant");
        box.innerHTML = '<div class="xbt-who"><span>' + esc(m.role === "user" ? TEXT.you : TEXT.claude) + "</span>" +
          '<span class="xbt-who-actions"></span></div><div class="xbt-body"></div><div class="xbt-meta" hidden></div>';
        var body = box.querySelector(".xbt-body"), meta = box.querySelector(".xbt-meta");
        function setText(t) {
          if (m.role !== "user" && cfg.renderAnswer) body.innerHTML = cfg.renderAnswer(String(t == null ? "" : t));
          else body.textContent = String(t == null ? "" : t);
          el.log.scrollTop = el.log.scrollHeight;
        }
        var h = {
          el: box,
          setText: setText,
          setMeta: function (t, warn) { meta.textContent = t || ""; meta.hidden = !t; meta.classList.toggle("xbt-warn", !!warn); },
          setActions: function (a) { msgActions(box, a); }
        };
        setText(m.text);
        if (m.meta) h.setMeta(m.meta, m.metaWarn);
        if (m.actions) h.setActions(m.actions);
        el.log.appendChild(box);
        count++;
        paint();
        el.log.scrollTop = el.log.scrollHeight;
        return h;
      },
      clear: function () { el.log.innerHTML = ""; count = 0; state.error = null; paint(); },
      count: function () { return count; },
      setState: function (patch) {
        Object.keys(patch || {}).forEach(function (k) { state[k] = patch[k]; });
        paint();
      },
      showError: function (text, ref) { state.error = text ? { text: text, ref: ref || "" } : null; paint(); },
      setStarters: function (list) { el.starters.innerHTML = startersHtml(list); paint(); },
      setStatus: function (text) { statusOverride = text || null; paint(); },
      getPick: function () { return { model: pick.model, effort: pick.effort }; },
      focusInput: function () { el.input.focus(); }
    };
    paint();
    return api;
  }

  function mountTop(root, cfg) {
    cfg = cfg || {};
    root.innerHTML = '<div class="xbt-top"><div data-xbt-slot="band"></div>' +
      (cfg.controls ? '<div data-xbt-slot="controls"></div>' : "") +
      (cfg.ask ? '<div data-xbt-slot="ask"></div>' : "") + "</div>";
    function slot(n) { return root.querySelector('[data-xbt-slot="' + n + '"]'); }
    return {
      band: mountBand(slot("band"), cfg.band),
      controls: cfg.controls ? mountControls(slot("controls"), Object.assign({ idPrefix: cfg.idPrefix }, cfg.controls)) : null,
      ask: cfg.ask ? mountAsk(slot("ask"), Object.assign({ idPrefix: cfg.idPrefix }, cfg.ask)) : null
    };
  }

  // cfg: {eyebrow, heading, intro, files, app (element kept hidden and inert from mount until every
  //       file has loaded), concurrency, slowAfterMs, timeoutMs, describeError(err, file) -> {text},
  //       makeRef(), onReady(results, timings, {reload}), onReloadFail(fail)}
  function mountSplash(root, cfg) {
    cfg = cfg || {};
    var refFn = cfg.makeRef || makeRef;
    var inFlight = null;
    var unlocked = false;
    // The loads of the last run that may still be running (after a failure); the next run waits.
    var drain = Promise.resolve();
    var lastSnap = null;
    // One polite live region, the count; the failure heading takes focus, so it is read out too.
    root.innerHTML = '<section class="xbt-splash"><div class="xbt-splash-card">' +
      '<div class="xbt-eyebrow">' + esc(cfg.eyebrow || TEXT.splashEyebrow) + "</div>" +
      '<h1 class="xbt-splash-head" tabindex="-1"></h1>' +
      '<p class="xbt-splash-intro">' + esc(cfg.intro || TEXT.splashIntro) + "</p>" +
      '<div class="xbt-progress"><progress max="1" value="0" aria-hidden="true"></progress>' +
      '<span class="xbt-muted xbt-count" role="status"></span></div>' +
      '<ul class="xbt-files"></ul>' +
      '<p class="xbt-slow" hidden></p>' +
      '<div class="xbt-fail" hidden><p class="xbt-cause"></p><p class="xbt-ref"></p>' +
      '<div class="xbt-actions"><button type="button" class="xbt-btn xbt-primary" data-xbt="retry">' + esc(TEXT.tryAgain) + "</button></div></div>" +
      "</div></section>";
    var card = root.querySelector(".xbt-splash-card"), head = root.querySelector(".xbt-splash-head");
    var bar = root.querySelector("progress"), countEl = root.querySelector(".xbt-count");
    var list = root.querySelector(".xbt-files"), slowEl = root.querySelector(".xbt-slow");
    var failEl = root.querySelector(".xbt-fail"), causeEl = root.querySelector(".xbt-cause"), refEl = root.querySelector(".xbt-ref");
    var heading = cfg.heading || TEXT.splashHeading;

    function waitingSnap() {
      var rows = (cfg.files || []).map(function (f) { return { key: f.key, label: f.label, status: "waiting" }; });
      return { total: rows.length, done: 0, rows: rows, slow: null, failed: null };
    }

    function paint(s) {
      lastSnap = s;
      bar.max = s.total || 1;
      bar.value = s.done;
      countEl.textContent = s.done + " of " + s.total + " loaded";
      list.innerHTML = s.rows.map(function (r) {
        var word = { waiting: "Waiting", loading: "Loading", done: "Loaded", failed: "Failed" }[r.status];
        var mark = { waiting: "·", loading: "◌", done: "✓", failed: "✕" }[r.status];
        return '<li class="xbt-file xbt-' + r.status + '" data-key="' + esc(r.key) + '"><span class="xbt-mark' +
          (r.status === "loading" ? " xbt-spin" : "") + '" aria-hidden="true">' + mark + "</span>" +
          '<span class="xbt-file-name">' + esc(r.label) + '</span><span class="xbt-file-state">' + word + "</span></li>";
      }).join("");
      slowEl.hidden = !s.slow;
      slowEl.textContent = s.slow ? "Still loading: " + s.slow + ". Large files can take up to a minute." : "";
    }

    function showLoading() {
      root.hidden = false;
      card.classList.remove("xbt-failed");
      head.textContent = heading;
      failEl.hidden = true;
      paint(waitingSnap());
    }

    function showFailure(f) {
      var file = null;
      (cfg.files || []).forEach(function (x) { if (x.key === f.key) file = x; });
      var why = (cfg.describeError && cfg.describeError(f.error, file)) || {};
      var ref = refFn();
      if (typeof console !== "undefined") {
        console.warn("xb_dash_top: preload failed", ref, f.key, f.error && (f.error.code || f.error.name) || "error");
      }
      // The list and count must agree with the heading, also when the failure came from a reload or
      // from lock(): the named file shows Failed and is not counted as loaded.
      var s = lastSnap || waitingSnap();
      var rows = s.rows.map(function (r) {
        return { key: r.key, label: r.label, status: r.key === f.key ? "failed" : r.status };
      });
      paint({ total: s.total, rows: rows, slow: null, failed: { key: f.key, label: f.label },
              done: rows.filter(function (r) { return r.status === "done"; }).length });
      root.hidden = false;
      card.classList.add("xbt-failed");
      head.textContent = "Could not load " + f.label;
      causeEl.textContent = why.text || TEXT.failCause;
      refEl.textContent = "Reference: " + ref;
      failEl.hidden = false;
      head.focus();
      return ref;
    }

    function lockApp() { setInert(cfg.app, true); }

    function run(isReload) {
      if (inFlight) return inFlight;
      var barEl = null;
      if (isReload) {
        barEl = document.createElement("div");
        barEl.className = "xbt-reloading";
        barEl.setAttribute("role", "status");
        barEl.textContent = TEXT.reloading;
        if (cfg.app) cfg.app.insertBefore(barEl, cfg.app.firstChild);
      } else {
        lockApp();
        showLoading();
      }
      inFlight = drain.then(function () {
        // A reload paints the hidden card too, so a later failure card shows the real file states.
        return runPreload(cfg.files, {
          concurrency: cfg.concurrency, slowAfterMs: cfg.slowAfterMs, timeoutMs: cfg.timeoutMs, onUpdate: paint
        });
      }).then(function (res) {
        inFlight = null;
        drain = res.drained;
        if (barEl && barEl.parentNode) barEl.parentNode.removeChild(barEl);
        if (res.ok) {
          root.hidden = true;
          setInert(cfg.app, false);
          unlocked = true;
          if (cfg.onReady) cfg.onReady(res.results, res.timings, { reload: !!isReload });
        } else if (isReload && cfg.onReloadFail) {
          cfg.onReloadFail(res.failed);
        } else {
          res.ref = showFailure(res.failed);
          unlocked = false;
          lockApp();
        }
        return res;
      });
      return inFlight;
    }

    root.querySelector('[data-xbt="retry"]').addEventListener("click", function () { run(false); });

    // Locked from mount, so the page is never usable before the first full load.
    lockApp();
    showLoading();

    return {
      start: function () { return run(false); },
      // After unlock: a thin "Reloading…" bar over the current figures; every file is read again and
      // onReady swaps them all at once. A failed reload keeps the figures and calls onReloadFail.
      reload: function () { return run(unlocked); },
      // Hide the page and show the failure card (for a failed reload the page judges fatal).
      lock: function (f) { lockApp(); unlocked = false; return showFailure(f); },
      isUnlocked: function () { return unlocked; }
    };
  }

  return {
    Q_MAX: Q_MAX, MAX_STARTERS: MAX_STARTERS, SLOW_AFTER_MS: SLOW_AFTER_MS, CONCURRENCY: CONCURRENCY, FILE_TIMEOUT_MS: FILE_TIMEOUT_MS,
    TEXT: TEXT, DEFAULT_MODELS: DEFAULT_MODELS, DEFAULT_EFFORTS: DEFAULT_EFFORTS,
    esc: esc, bandHtml: bandHtml, controlsHtml: controlsHtml, orderedActions: orderedActions,
    askHtml: askHtml, askControlState: askControlState, statusLine: statusLine, limitStarters: limitStarters,
    runPreload: runPreload, makeRef: makeRef,
    mountBand: mountBand, mountControls: mountControls, mountAsk: mountAsk, mountTop: mountTop, mountSplash: mountSplash
  };
});
