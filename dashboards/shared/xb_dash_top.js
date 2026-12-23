/* XB dashboards: the shared top section, the Ask Claude chat window and the full-preload splash.
 *
 * One source for every XB dashboard page (XB Performance Hub, the stock dashboard, the AR/AP
 * tracker). The private page sources embed this file unchanged between BEGIN/END markers with
 * scripts/dashboard_embed.py, which also embeds dashboards/shared/xb_dash_top.css.
 * tests/test_xb_dash_top.py runs it under Node (logic) and headless Chrome (layout) on fake data.
 *
 * What it draws (classes start with "xbt-"; colours, fonts and radii come only from the page's
 * CSS variables, so each page keeps its own tokens):
 *   1. mountBand      the navy band: eyebrow line and page title on the left, an optional
 *                     "Data as of ..." line on the right. With `tabs` it is the slim band (#246,
 *                     owner 12 Dec 2026): the title as a small wordmark line with the date line on
 *                     its right, then the page tabs inside the band (the current one marked
 *                     aria-current="page"); at phone width each tab shows its short label.
 *   2. mountControls  the page's filters and its actions, all right-aligned, with the primary action
 *                     (Reload) last. A filter is a dropdown, segmented buttons (single choice, for
 *                     periods) or a multi-select ("All" first and ticked by default; the button
 *                     reads "All brands", one item's name, or "3 brands"). `hidden: true` draws no
 *                     row on that page (Home). `chip: true`: at phone width the row folds into one
 *                     chip that reads every filter's value and opens the same controls in a sheet.
 *      mountFoot      the footer line: "Read from your Google Drive on <time>." and Reload.
 *   3. mountAskChat   Ask Claude (#292 row 39, owner 23 Dec 2026): one floating bubble at the bottom right of
 *                     every page. It opens one chat window over the dimmed page: 88% of its width and
 *                     height, the whole screen at 640px and under. A navy heading row with New chat and
 *                     the X, the conversation, up to 3 starter questions while it is empty, then the
 *                     typing row (Send, or Stop while Claude works) and the model line (status, Model,
 *                     Reasoning) fixed at the bottom. The X, Esc and a click on the dimmed page close it,
 *                     and focus goes back to what opened it. It is mounted once at the end of the page and
 *                     never redrawn, so the conversation and the typed text stay across the page's own
 *                     page and tab changes and after closing. mountTop uses it.
 *                     It sends nothing itself: the page's Ask engine gets onSend, onStop, onNewChat and
 *                     onPick callbacks and writes the answers back with addMessage. While it waits, it
 *                     always says so: an empty answer shows an animated "Thinking…" line (and after 10
 *                     seconds says a permission prompt may be waiting), an answer that never came says so
 *                     and offers Try again, and before the page is ready an animated "Loading data…" line
 *                     shows with Send off and its reason.
 *                     open({question}) puts a question in the box and never sends it: the viewer presses
 *                     Send, so no question reaches Claude without that press.
 *                     The bubble keeps clear of the page: it takes its own room at the page's end, and
 *                     moves up while a control or a table's last row is under it.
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
 * Privacy: the conversation lives in the page's memory only, so a browser reload empties it: answers hold
 * business figures, which are never written to the browser's storage, and the figures behind them are read
 * again on a reload, so an old answer could no longer be checked against them. The Model and Reasoning
 * choice is kept in localStorage (wrapped, so a blocked store changes nothing). No business data or rules
 * text lives here; per-page wording, files and rules stay in the private page source.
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
  // Phone width, the same 640px as the CSS: the filter chip and sheet.
  var PHONE_QUERY = "(max-width: 640px)";
  var SLOW_ANSWER_MS = 10000;                 // an answer with no text yet after this long says what may be holding it
  var MULTI_FIND_AT = 11;                     // a multi-select with this many options or more gets a Find box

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
    slowAnswer: "Still waiting for Claude. If a permission prompt is showing, answer it to go on, or press Stop.",
    noAnswer: "No answer came back. Try again.",
    noRoom: "There is no room for that question. Send or shorten what you typed, then try again.",
    loading: "Loading data…",
    usage: "uses your Claude usage",
    you: "You",
    claude: "Claude",
    splashEyebrow: "X-Boundaries",
    splashHeading: "Loading figures from Google Drive…",
    splashIntro: "This page reads its figures from the company Google Drive using your own Google Drive connection.",
    failCause: "Google Drive did not return this file. Check your connection, then try again.",
    tryAgain: "Try again",
    reloading: "Reloading…",
    closeLabel: "Close Ask Claude",
    pages: "Pages",
    filters: "Filters",
    done: "Done",
    readFrom: "Read from your Google Drive on",
    reload: "Reload",
    reloadTitle: "Read every file again from Google Drive"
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

  // tabs: [{id, label, short}]; short is the label at phone width (default: the label). The tab whose
  // id is `current` (default: the first) carries aria-current="page". A tab with a short label keeps
  // its full label as its accessible name.
  function tabsHtml(tabs, current) {
    if (!Array.isArray(tabs) || !tabs.length) fail("tabs need at least one page");
    var seen = {};
    tabs.forEach(function (t) {
      if (!t || !idOk(t.id) || seen[t.id] || !t.label) fail("tab ids must be unique plain names, each with a label");
      seen[t.id] = true;
    });
    if (current == null) current = tabs[0].id;
    if (!seen[current]) fail("the current tab must be one of the tabs");
    return '<nav class="xbt-tabs" aria-label="' + esc(TEXT.pages) + '">' + tabs.map(function (t) {
      var short = t.short && t.short !== t.label ? t.short : "";
      return '<button type="button" class="xbt-tab' + (short ? " xbt-has-short" : "") + '" data-xbt-tab="' + t.id + '"' +
        (t.id === current ? ' aria-current="page"' : "") + (short ? ' aria-label="' + esc(t.label) + '"' : "") + ">" +
        '<span class="xbt-tab-long">' + esc(t.label) + "</span>" +
        (short ? '<span class="xbt-tab-short" aria-hidden="true">' + esc(short) + "</span>" : "") + "</button>";
    }).join("") + "</nav>";
  }

  function bandHtml(cfg) {
    cfg = cfg || {};
    if (!cfg.title) fail("band needs a title");
    if (cfg.tabs) {
      // The slim band: the page's own heading is in its main part, so the title is a wordmark line.
      if (cfg.eyebrow) fail("a band with tabs shows its title as the wordmark line; leave eyebrow out");
      return '<header class="xbt-band xbt-band-slim"><div class="xbt-band-row">' +
        '<p class="xbt-wordmark">' + esc(cfg.title) + "</p>" +
        '<div class="xbt-band-meta" data-xbt="meta"' + (cfg.meta ? "" : " hidden") + ">" + esc(cfg.meta || "") + "</div>" +
        "</div>" + tabsHtml(cfg.tabs, cfg.current) + "</header>";
    }
    return '<header class="xbt-band">' +
      '<div class="xbt-band-text">' +
      (cfg.eyebrow ? '<div class="xbt-eyebrow">' + esc(cfg.eyebrow) + "</div>" : "") +
      '<h1 class="xbt-title">' + esc(cfg.title) + "</h1></div>" +
      '<div class="xbt-band-meta" data-xbt="meta"' + (cfg.meta ? "" : " hidden") + ">" + esc(cfg.meta || "") + "</div>" +
      "</header>";
  }

  // ---------------------------------------------------------------- 2. controls row

  // Filters: [{id, label, kind: "select" (default) | "segment" | "multi", options: [{value, label}], value}]
  //   "segment" and "select" take one value (use them for periods). "multi" takes an array of values,
  //   where [] means All, plus `plural` (required, e.g. "brands") and optional `allLabel` ("All brands").
  //   Every value the controls hand back (value(), onChange) is a string, also for numeric options:
  //   a multi-select gives ["3", "7"], not [3, 7].
  // Actions: [{id, label, primary, title}]; the primary action (at most one) is always last.

  // ---- multi-select rules (pure). values: the picked option values in option order; [] = All.

  // The button text: "All brands" when nothing is picked, the item's own name for one, "3 brands" for more.
  function multiSummary(f, values) {
    values = values || [];
    if (!values.length) return f.allLabel || "All " + f.plural;
    if (values.length === 1) {
      var hit = (f.options || []).filter(function (o) { return String(o.value) === String(values[0]); })[0];
      return hit ? hit.label : String(values[0]);
    }
    return values.length + " " + f.plural;
  }

  // The values after one box changes. value null is the All box: ticking it clears every item, and
  // unticking it while it is the only tick changes nothing (All stays ticked). Ticking an item unticks
  // All; unticking the last item goes back to All.
  function multiNext(options, values, value, checked) {
    if (value === null || value === undefined) return [];
    var want = {};
    (values || []).forEach(function (v) { want[String(v)] = true; });
    if (checked) want[String(value)] = true; else delete want[String(value)];
    return multiOrder(options, Object.keys(want));
  }

  // The given values as strings, in option order, without repeats or unknown values.
  function multiOrder(options, values) {
    var want = {};
    (values || []).forEach(function (v) { want[String(v)] = true; });
    return (options || []).map(function (o) { return String(o.value); }).filter(function (v) { return want[v]; });
  }

  function multiCheck(f) {
    if (!f.plural) fail("multi-select filter " + f.id + " needs a plural, e.g. \"brands\"");
    var vals = {};
    f.options.forEach(function (o) {
      if (vals[String(o.value)]) fail("multi-select filter " + f.id + " has a repeated option value");
      vals[String(o.value)] = true;
    });
    if (f.value != null && !Array.isArray(f.value)) fail("multi-select filter " + f.id + " takes an array value ([] = All)");
    (f.value || []).forEach(function (v) { if (!vals[String(v)]) fail("multi-select filter " + f.id + " value is not one of its options"); });
    return multiOrder(f.options, f.value);
  }

  function multiHtml(f, idp) {
    var values = multiCheck(f);
    var picked = {};
    values.forEach(function (v) { picked[v] = true; });
    var base = idp + "-f-" + f.id;
    var find = f.options.length >= MULTI_FIND_AT
      ? '<input type="search" class="xbt-multi-find" data-xbt="find" aria-label="Find in ' + esc(f.label) + '" placeholder="Find">' : "";
    return '<div class="xbt-field xbt-multi" data-xbt-filter="' + f.id + '" data-kind="multi">' +
      '<span class="xbt-label" id="' + base + '-l">' + esc(f.label) + "</span>" +
      '<button type="button" class="xbt-multi-btn" id="' + base + '" aria-expanded="false" aria-controls="' + base + '-pop"' +
      ' aria-labelledby="' + base + "-l " + base + '-v"><span class="xbt-multi-val" id="' + base + '-v">' +
      esc(multiSummary(f, values)) + '</span><span class="xbt-caret" aria-hidden="true">▾</span></button>' +
      '<div class="xbt-multi-pop" id="' + base + '-pop" role="group" aria-labelledby="' + base + '-l" tabindex="-1" hidden>' + find +
      '<label class="xbt-check xbt-check-all"><input type="checkbox" data-all' + (values.length ? "" : " checked") + ">" +
      "<span>" + esc(f.allLabel || "All " + f.plural) + "</span></label>" +
      f.options.map(function (o) {
        return '<label class="xbt-check"><input type="checkbox" value="' + esc(o.value) + '"' + (picked[String(o.value)] ? " checked" : "") +
          "><span>" + esc(o.label) + "</span></label>";
      }).join("") + "</div></div>";
  }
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
      if (f.kind === "multi") return multiHtml(f, idp);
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

  // What one filter shows for a value: the picked option's label (a multi-select: its button text).
  function filterSummary(f, value) {
    if (f.kind === "multi") return multiSummary(f, multiOrder(f.options, value));
    var hit = (f.options || []).filter(function (o) { return String(o.value) === String(value); })[0];
    return hit ? hit.label : "";
  }

  // The phone chip's text: every filter's value in row order, joined with " · ". values: {id: value}.
  function chipText(filters, values) {
    return (filters || []).map(function (f) { return filterSummary(f, values[f.id]); })
      .filter(function (s) { return s; }).join(" · ");
  }

  // The row on a page (cfg.hidden: no row; cfg.chip: the phone chip and sheet around the same row).
  function controlsBlockHtml(cfg, idp) {
    var row = controlsHtml(cfg, idp);
    var chip = !!cfg.chip && (cfg.filters || []).length > 0;
    var vals = {};
    (cfg.filters || []).forEach(function (f) { vals[f.id] = f.value; });
    if (!chip) return '<div class="xbt-ctl" data-xbt="ctl"' + (cfg.hidden ? " hidden" : "") + ">" + row + "</div>";
    var title = TEXT.filters;
    return '<div class="xbt-ctl xbt-ctl-chip" data-xbt="ctl"' + (cfg.hidden ? " hidden" : "") + ">" +
      '<button type="button" class="xbt-chip" data-xbt="chip" aria-expanded="false" aria-controls="' + idp + '-sheet">' +
      '<span class="xbt-vh">' + esc(title) + ": </span>" +
      '<span class="xbt-chip-val" data-xbt="chipval">' + esc(chipText(cfg.filters, vals)) + "</span>" +
      '<span class="xbt-caret" aria-hidden="true">▾</span></button>' +
      '<div class="xbt-sheet-back" data-xbt="back" hidden></div>' +
      '<div class="xbt-sheet" id="' + idp + '-sheet" data-xbt="sheet" role="group" aria-labelledby="' + idp + '-sheetHead">' +
      '<div class="xbt-sheet-head"><h2 class="xbt-sheet-title" id="' + idp + '-sheetHead">' + esc(title) + "</h2>" +
      '<button type="button" class="xbt-btn" data-xbt="done">' + esc(TEXT.done) + "</button></div>" +
      row + "</div></div>";
  }

  // ---------------------------------------------------------------- 3. Ask Claude: what the window holds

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

  // The turning mark the splash also uses; it stands still when the viewer asks for reduced motion.
  function spinHtml() { return '<span class="xbt-mark xbt-spin" aria-hidden="true">◌</span>'; }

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
      '<div class="xbt-ask-headrow"><div class="xbt-ask-head"><h2 id="' + idp + '-askHead">' + esc(cfg.heading || TEXT.askHeading) + "</h2>" +
      '<p class="xbt-muted">' + esc(cfg.subline || TEXT.askSubline) + "</p></div>" +
      '<div class="xbt-head-acts"><button type="button" class="xbt-btn" data-xbt="new">New chat</button>' +
      '<button type="button" class="xbt-btn xbt-chat-close" data-xbt="close" aria-label="' + esc(TEXT.closeLabel) + '">' +
      '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" focusable="false">' +
      '<path d="M5 5l14 14M19 5L5 19" fill="none" stroke="currentColor" stroke-width="2"/></svg></button></div></div>' +
      '<p class="xbt-off" data-xbt="off" hidden>' + esc(cfg.offText || TEXT.off) + "</p>" +
      '<div class="xbt-ask-body" data-xbt="body">' +
      '<div class="xbt-log" role="log" aria-live="polite" aria-label="Conversation" data-xbt="log" hidden></div>' +
      // Shown until the page says it is ready, so an early open never looks empty.
      '<p class="xbt-wait" data-xbt="wait" role="status" hidden>' + spinHtml() + "<span>" + esc(TEXT.loading) + "</span></p>" +
      '<div class="xbt-starters" role="group" aria-label="Starter questions" data-xbt="starters">' + startersHtml(cfg.starters) + "</div>" +
      '<div class="xbt-in"><label class="xbt-label" for="' + idp + '-askIn">' + esc(TEXT.inputLabel) + "</label>" +
      '<div class="xbt-in-row"><textarea id="' + idp + '-askIn" data-xbt="input" rows="1" maxlength="' + Q_MAX + '"' +
      (cfg.placeholder ? ' placeholder="' + esc(cfg.placeholder) + '"' : "") + "></textarea>" +
      '<button type="button" class="xbt-btn xbt-primary" data-xbt="send">Send</button>' +
      '<button type="button" class="xbt-btn xbt-primary" data-xbt="stop" hidden>Stop</button></div></div>' +
      '<p class="xbt-reason" data-xbt="reason" role="status" hidden></p>' +
      '<div class="xbt-bar">' +
      '<p class="xbt-status xbt-muted" data-xbt="status"></p>' +
      '<div class="xbt-bar-controls">' +
      '<label class="xbt-field xbt-pick" for="' + idp + '-askModel"><span class="xbt-label">Model</span>' +
      '<select id="' + idp + '-askModel" data-xbt="model">' + pickOptions(models, models[0].key) + "</select></label>" +
      '<label class="xbt-field xbt-pick" for="' + idp + '-askEffort"><span class="xbt-label">Reasoning</span>' +
      '<select id="' + idp + '-askEffort" data-xbt="effort" title="How much the model thinks before it answers">' +
      pickOptions(efforts, efforts[efforts.length - 1].key) + "</select></label>" +
      "</div></div></div></section>";
  }

  // What the shell shows for a given state. s: {available, ready, stale, busy, error: {text, ref}}.
  // loading: the animated "Loading data…" line shows (the page has not said it is ready).
  function askControlState(s) {
    s = s || {};
    var out = {
      hidden: !s.available, sendDisabled: false, sendHidden: false, stopHidden: true,
      pickersDisabled: false, newDisabled: false, reason: "", reasonIsError: false, loading: false
    };
    if (out.hidden) return out;
    if (s.busy) {
      out.sendHidden = true; out.stopHidden = false; out.pickersDisabled = true; out.newDisabled = true;
      return out;
    }
    if (s.stale) { out.sendDisabled = true; out.reason = TEXT.stale; return out; }
    // Not ready yet: Send is off with its reason, and the animated "Loading data…" line shows.
    if (!s.ready) { out.sendDisabled = true; out.loading = true; out.reason = s.waitingText || TEXT.waiting; return out; }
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

  // files: [{key, label, load: () => Promise, notUsed?: (value) => text}]. A file whose notUsed returns
  // text loaded but is not used (an optional file the page refused or could not find): it still counts
  // as finished, so the page unlocks, and its row shows that text instead of "Loaded". Never rejects: resolves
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
      if (f.notUsed != null && typeof f.notUsed !== "function") fail("preload file " + f.key + ": notUsed must be a function");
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
        rows: rows.map(function (r) { return { key: r.key, label: r.label, status: r.status, note: r.note || "" }; }),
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
          var note = f.notUsed ? String(f.notUsed(value) || "") : "";
          row.status = note ? "unused" : "done";
          row.note = note;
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

  // While the splash holds the page, the Ask Claude bubble and window (which sit outside the page
  // element) are hidden too, through this class on <html>.
  function setLocked(on) {
    if (typeof document !== "undefined") document.documentElement.classList.toggle("xbt-locked", !!on);
  }

  // A part mounted again on the same element replaces the earlier mount: the earlier mount's listeners
  // on that element are removed. Pages redraw their controls row on every page change; without this,
  // each redraw added another listener, so one change reached every earlier copy (an onChange per copy,
  // each painting its own old values).
  function freshListeners(root, key) {
    var prop = "__xbt_" + key;
    if (root[prop]) root[prop].abort();
    var ac = new AbortController();
    root[prop] = ac;
    return { signal: ac.signal };
  }

  // cfg: every bandHtml setting, plus onTab(id) when a tab is pressed (the band marks it current first).
  function mountBand(root, cfg) {
    cfg = cfg || {};
    var lsn = freshListeners(root, "band");
    root.innerHTML = bandHtml(cfg);
    var meta = q(root, "meta"), title = root.querySelector(".xbt-title, .xbt-wordmark");
    function tabEls() { return Array.prototype.slice.call(root.querySelectorAll("[data-xbt-tab]")); }
    function setCurrent(id) {
      var els = tabEls();
      if (!els.some(function (b) { return b.getAttribute("data-xbt-tab") === id; })) fail("no tab " + id);
      els.forEach(function (b) {
        if (b.getAttribute("data-xbt-tab") === id) b.setAttribute("aria-current", "page");
        else b.removeAttribute("aria-current");
      });
    }
    root.addEventListener("click", function (ev) {
      var b = ev.target.closest ? ev.target.closest("[data-xbt-tab]") : null;
      if (!b || !root.contains(b)) return;
      var id = b.getAttribute("data-xbt-tab");
      setCurrent(id);
      if (cfg.onTab) cfg.onTab(id);
    }, lsn);
    return {
      setMeta: function (text) { meta.textContent = text || ""; meta.hidden = !text; },
      setTitle: function (text) { title.textContent = text; },
      setCurrent: setCurrent,
      current: function () {
        var on = root.querySelector('[data-xbt-tab][aria-current="page"]');
        return on ? on.getAttribute("data-xbt-tab") : null;
      }
    };
  }

  // cfg: {readAt (text, e.g. "21 Nov, 03:00"), onReload()}. The page's one Reload handler: the
  // footer's Reload calls the same function the page gives its controls row.
  function mountFoot(root, cfg) {
    cfg = cfg || {};
    if (typeof cfg.onReload !== "function") fail("the footer needs an onReload handler");
    root.innerHTML = '<p class="xbt-foot"><span data-xbt="read"></span> ' +
      '<button type="button" class="xbt-btn xbt-link" data-xbt="reload" title="' + esc(TEXT.reloadTitle) + '">' + esc(TEXT.reload) + "</button></p>";
    var read = q(root, "read"), btn = q(root, "reload");
    function setReadAt(text) {
      read.textContent = text ? TEXT.readFrom + " " + text + "." : "";
      read.hidden = !text;
    }
    btn.addEventListener("click", function () { cfg.onReload(); });
    setReadAt(cfg.readAt);
    return { setReadAt: setReadAt };
  }

  function mountControls(root, cfg) {
    cfg = cfg || {};
    var idp = cfg.idPrefix || "xbt";
    var lsn = freshListeners(root, "controls");
    root.innerHTML = controlsBlockHtml(cfg, idp);
    var byId = {};
    (cfg.filters || []).forEach(function (f) { byId[f.id] = f; });
    var acts = {};
    (cfg.actions || []).forEach(function (a) { acts[a.id] = a; });
    function filterEl(id) { return root.querySelector('[data-xbt-filter="' + id + '"]'); }

    // ---- multi-select state and behaviour
    var multi = {};
    (cfg.filters || []).forEach(function (f) { if (f.kind === "multi") multi[f.id] = multiOrder(f.options, f.value); });
    function multiField(node) {
      var el = node && node.closest ? node.closest('[data-kind="multi"]') : null;
      return el && root.contains(el) ? el : null;
    }
    function paintMulti(id) {
      var el = filterEl(id), vals = multi[id], on = {};
      vals.forEach(function (v) { on[v] = true; });
      Array.prototype.forEach.call(el.querySelectorAll('input[type="checkbox"]'), function (box) {
        box.checked = box.hasAttribute("data-all") ? !vals.length : !!on[box.value];
      });
      el.querySelector(".xbt-multi-val").textContent = multiSummary(byId[id], vals);
    }
    function multiBoxes(el) {
      return Array.prototype.filter.call(el.querySelectorAll(".xbt-multi-pop input"), function (x) {
        return x.getClientRects().length > 0;
      });
    }
    function openMulti(el, on, focusButton) {
      var pop = el.querySelector(".xbt-multi-pop"), btn = el.querySelector(".xbt-multi-btn");
      if (on && btn.disabled) return;
      pop.hidden = !on;
      btn.setAttribute("aria-expanded", on ? "true" : "false");
      if (on) { var first = multiBoxes(el)[0]; if (first) first.focus(); }
      else if (focusButton) btn.focus();
    }
    root.addEventListener("keydown", function (ev) {
      var el = multiField(ev.target);
      if (!el || el.querySelector(".xbt-multi-pop").hidden) return;
      if (ev.key === "Escape") {
        // Handled here, so an Esc that closes the list does not also close anything around it.
        ev.preventDefault(); ev.stopPropagation();
        openMulti(el, false, true);
      } else if ((ev.key === "ArrowDown" || ev.key === "ArrowUp") && ev.target.tagName === "INPUT") {
        var boxes = multiBoxes(el), i = boxes.indexOf(ev.target);
        if (i < 0) return;
        ev.preventDefault();
        var j = Math.max(0, Math.min(boxes.length - 1, i + (ev.key === "ArrowDown" ? 1 : -1)));
        boxes[j].focus();
      }
    }, lsn);
    // Focus leaving the field (Tab away, a click elsewhere) closes the list.
    root.addEventListener("focusout", function (ev) {
      var el = multiField(ev.target);
      if (!el || el.querySelector(".xbt-multi-pop").hidden) return;
      if (!ev.relatedTarget || !el.contains(ev.relatedTarget)) openMulti(el, false, false);
    }, lsn);
    root.addEventListener("input", function (ev) {
      if (!ev.target.matches || !ev.target.matches(".xbt-multi-find")) return;
      var needle = ev.target.value.trim().toLowerCase();
      Array.prototype.forEach.call(multiField(ev.target).querySelectorAll(".xbt-check:not(.xbt-check-all)"), function (row) {
        row.hidden = !!needle && row.textContent.toLowerCase().indexOf(needle) < 0;
      });
    }, lsn);

    root.addEventListener("change", function (ev) {
      var mf = multiField(ev.target);
      if (mf) {
        if (ev.target.type !== "checkbox") return;
        var mid = mf.getAttribute("data-xbt-filter");
        multi[mid] = multiNext(byId[mid].options, multi[mid], ev.target.hasAttribute("data-all") ? null : ev.target.value, ev.target.checked);
        paintMulti(mid);
        paintChip();
        if (byId[mid].onChange) byId[mid].onChange(multi[mid].slice());
        return;
      }
      var id = ev.target.getAttribute && ev.target.getAttribute("data-xbt-filter");
      if (id && byId[id]) paintChip();
      if (id && byId[id] && byId[id].onChange) byId[id].onChange(ev.target.value);
    }, lsn);

    // ---- the phone chip and its sheet (cfg.chip): the sheet holds the same row, so the chip, the
    // sheet and a wide screen always show one set of controls and one set of values.
    var chipBtn = q(root, "chip"), chipVal = q(root, "chipval"), sheet = q(root, "sheet"), back = q(root, "back");
    var ctlEl = q(root, "ctl");
    var sheetOpen = false;
    function values() {
      var v = {};
      (cfg.filters || []).forEach(function (f) { v[f.id] = api.value(f.id); });
      return v;
    }
    function paintChip() { if (chipVal) chipVal.textContent = chipText(cfg.filters, values()); }
    // widened: the screen grew past phone width while the sheet was open. The row is then drawn in
    // place again, so focus stays where it is (the chip is not shown over 640px).
    function openSheet(on, widened) {
      if (!chipBtn || on === sheetOpen) return;
      sheetOpen = on;
      ctlEl.classList.toggle("xbt-open", on);
      back.hidden = !on;
      chipBtn.setAttribute("aria-expanded", on ? "true" : "false");
      // While open, the sheet is a modal dialog for screen readers, so the page behind it is not read;
      // closed (and over 640px, where it is the row itself) it is a plain group.
      sheet.setAttribute("role", on ? "dialog" : "group");
      if (on) sheet.setAttribute("aria-modal", "true"); else sheet.removeAttribute("aria-modal");
      if (on) { var first = focusables(sheet)[0]; if (first) first.focus(); }
      else if (!widened) chipBtn.focus();
      else {
        // Focus was on Done, which is not shown with the row in place (the browser may already have
        // dropped it to the page): the row's first control takes it, as focus was in the open sheet.
        var ae = document.activeElement;
        if (!ae || ae === document.body || (sheet.contains(ae) && !ae.getClientRects().length)) {
          var firstShown = focusables(sheet)[0];
          if (firstShown) firstShown.focus();
        }
      }
    }
    if (chipBtn) {
      chipBtn.addEventListener("click", function () { openSheet(!sheetOpen); });
      q(root, "done").addEventListener("click", function () { openSheet(false); });
      back.addEventListener("click", function () { openSheet(false); });
      // The screen widened past phone width (a turned tablet, a wider window): the sheet closes, so it
      // never holds Esc and Tab for a row that is now drawn in place.
      var phoneMq = typeof window !== "undefined" && window.matchMedia ? window.matchMedia(PHONE_QUERY) : null;
      if (phoneMq && phoneMq.addEventListener) {
        phoneMq.addEventListener("change", function () { if (!phoneMq.matches && sheetOpen) openSheet(false, true); }, lsn);
      }
      root.addEventListener("keydown", function (ev) {
        if (!sheetOpen) return;
        if (ev.key === "Escape" && !ev.defaultPrevented && !ev.isComposing) { ev.preventDefault(); openSheet(false); return; }
        // While open (phone width, where the chip shows) the sheet keeps Tab inside it, like the
        // Ask Claude window.
        if (ev.key !== "Tab" || !chipBtn.getClientRects().length) return;
        var list = focusables(sheet);
        if (!list.length) return;
        var first = list[0], last = list[list.length - 1];
        if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
        else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
      }, lsn);
    }

    root.addEventListener("click", function (ev) {
      var btn = ev.target.closest ? ev.target.closest("button") : null;
      if (!btn || !root.contains(btn) || btn.disabled) return;
      if (btn.classList.contains("xbt-multi-btn")) {
        var mf = multiField(btn);
        openMulti(mf, mf.querySelector(".xbt-multi-pop").hidden, true);
        return;
      }
      var aid = btn.getAttribute("data-xbt-action");
      // An action pressed in the open sheet (Reload) closes it first, so its result is in view.
      if (aid && acts[aid] && acts[aid].onClick) { openSheet(false); acts[aid].onClick(); return; }
      var seg = btn.parentNode && btn.parentNode.getAttribute("data-xbt-filter");
      if (seg && byId[seg]) {
        api.setValue(seg, btn.getAttribute("data-value"));
        if (byId[seg].onChange) byId[seg].onChange(btn.getAttribute("data-value"));
      }
    }, lsn);
    var api = {
      // A multi-select returns an array of the picked values ([] = All); the others return one value.
      value: function (id) {
        var el = filterEl(id);
        if (!el) return null;
        if (multi[id]) return multi[id].slice();
        if (el.tagName === "SELECT") return el.value;
        var on = el.querySelector('[aria-pressed="true"]');
        return on ? on.getAttribute("data-value") : null;
      },
      setValue: function (id, v) {
        var el = filterEl(id);
        if (!el) return;
        if (multi[id]) {
          multiCheck({ id: id, plural: byId[id].plural, options: byId[id].options, value: v });
          multi[id] = multiOrder(byId[id].options, v);
          paintMulti(id);
        } else if (el.tagName === "SELECT") el.value = v;
        else {
          Array.prototype.forEach.call(el.querySelectorAll("button"), function (b) {
            b.setAttribute("aria-pressed", b.getAttribute("data-value") === String(v) ? "true" : "false");
          });
        }
        paintChip();
      },
      setDisabled: function (id, on) {
        var el = root.querySelector('[data-xbt-action="' + id + '"]') || filterEl(id);
        if (!el) return;
        if (multi[id]) {
          if (on) openMulti(el, false, false);
          el.querySelector(".xbt-multi-btn").disabled = !!on;
        } else if (el.tagName === "DIV") Array.prototype.forEach.call(el.querySelectorAll("button"), function (b) { b.disabled = !!on; });
        else el.disabled = !!on;
      }
    };
    return api;
  }

  // cfg: {heading, subline, offText, placeholder, starters, models, efforts, storageKey, idPrefix,
  //       renderAnswer(text) -> sanitised HTML string, onSend(text) -> false to keep the text,
  //       onStop(), onNewChat(), onPick({model, effort}),
  //       slowAnswerMs (default 10000: when an empty answer starts saying what may be holding it)}
  // An assistant message added with no text is an answer still on its way: it shows an animated
  // "Thinking…" line until its first text arrives. When the page then sets busy back to false with
  // the answer still empty, it shows its meta line (the page's error), or "No answer came back", and
  // offers Try again (see setRetry).
  function mountAsk(root, cfg) {
    cfg = cfg || {};
    var idp = cfg.idPrefix || "xbt";
    var models = cfg.models || DEFAULT_MODELS;
    var efforts = cfg.efforts || DEFAULT_EFFORTS;
    var storageKey = cfg.storageKey || STORAGE_KEY;
    var slowAnswerMs = cfg.slowAnswerMs == null ? SLOW_ANSWER_MS : cfg.slowAnswerMs;
    root.innerHTML = askHtml(cfg, idp);
    var el = {
      off: q(root, "off"), body: q(root, "body"), log: q(root, "log"), wait: q(root, "wait"), starters: q(root, "starters"),
      input: q(root, "input"), reason: q(root, "reason"), status: q(root, "status"),
      model: q(root, "model"), effort: q(root, "effort"), send: q(root, "send"), stop: q(root, "stop"), nw: q(root, "new")
    };
    var state = { available: true, ready: false, stale: false, busy: false, error: null };
    var statusOverride = null;
    var count = 0;
    var pending = [];     // answers added with no text that have not settled yet
    var wasBusy = false;
    var asked = null;     // the last question shown: {text, box}
    var retry = null;     // the answer that offers Try again, at most one: {asked, box, row}
    var following = true; // the end of the conversation is in view, so new text scrolls into view

    var saved = readPick(storageKey) || {};
    var pick = {
      model: findKey(models, saved.model) ? saved.model : models[0].key,
      effort: findKey(efforts, saved.effort) ? saved.effort : efforts[efforts.length - 1].key
    };
    el.model.value = pick.model;
    el.effort.value = pick.effort;

    function paint() {
      var v = askControlState(state);
      // The page's question ended (busy went back to false): an answer still empty now says why.
      if (wasBusy && !state.busy) pending.slice().forEach(function (p) { p.settle(); });
      wasBusy = !!state.busy;
      el.off.hidden = !v.hidden;
      el.body.hidden = v.hidden;
      if (v.hidden) return;
      el.wait.hidden = !v.loading;
      // Send and Stop swap places: focus on the one that goes moves to the one that comes.
      var hadFocus = document.activeElement === el.send || document.activeElement === el.stop;
      el.send.hidden = v.sendHidden;
      el.send.disabled = v.sendDisabled;
      el.stop.hidden = v.stopHidden;
      if (hadFocus) (v.sendHidden ? el.stop : el.send.disabled ? el.input : el.send).focus();
      if (retry) retry.row.querySelector("button").disabled = v.sendHidden || v.sendDisabled;
      // While text streams in, a screen reader waits; the finished answer is read out once.
      el.log.setAttribute("aria-busy", state.busy ? "true" : "false");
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

    // Scrolls the newest text into view, unless the viewer has scrolled up to read something earlier.
    function toEnd() { if (following) el.log.scrollTop = el.log.scrollHeight; }
    el.log.addEventListener("scroll", function () {
      if (el.log.clientHeight) following = el.log.scrollHeight - el.log.scrollTop - el.log.clientHeight < 48;
    });
    // The room for the conversation changed (the window opened, the typing box grew, the screen turned).
    new ResizeObserver(toEnd).observe(el.log);

    function canSend() { var v = askControlState(state); return !(v.hidden || v.sendHidden || v.sendDisabled); }
    // Hands one question to the page. False: the page kept it back, and nothing was sent.
    function submit(text) {
      // A new question clears the last error line, so it never sits under the next good answer.
      if (state.error) { state.error = null; paint(); }
      return (cfg.onSend ? cfg.onSend(text) : true) !== false;
    }
    function send() {
      if (!canSend()) return;
      var text = el.input.value.trim();
      if (!text) { el.input.focus(); return; }
      el.input.value = "";
      if (!submit(text)) el.input.value = text;
    }
    function dropRetry() { if (retry) { retry.row.remove(); retry = null; } }
    // Asks the failed question once more: the new question and answer take the failed pair's place. What
    // the viewer is typing is left alone.
    function askAgain() {
      if (!retry || !canSend()) return;
      var old = retry;
      if (!submit(old.asked.text)) return;
      [old.asked.box, old.box].forEach(function (b) { if (b.isConnected) { b.remove(); count--; } });
      dropRetry();
      paint();
      (el.stop.hidden ? el.input : el.stop).focus();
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
      api.prefill(b.getAttribute("data-starter"));
      el.input.focus();
      // A starter like "Compare <brand> by size" selects its first <...> so the viewer types over it.
      var lt = el.input.value.indexOf("<", el.input.value.lastIndexOf(b.getAttribute("data-starter"))), gt = el.input.value.indexOf(">", lt);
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

    // prefill keeps what the viewer typed: lastFill is the box as prefill left it, keptDraft the viewer's own text.
    var lastFill = "", keptDraft = "";
    var api = {
      // role: "user" | "assistant". Assistant text goes through cfg.renderAnswer (which must return
      // sanitised HTML); without it, and for user text, the text is shown as plain text.
      addMessage: function (m) {
        m = m || {};
        var isUser = m.role === "user";
        var box = document.createElement("div");
        box.className = "xbt-msg " + (isUser ? "xbt-user" : "xbt-assistant");
        box.innerHTML = '<div class="xbt-who"><span>' + esc(isUser ? TEXT.you : TEXT.claude) + "</span>" +
          '<span class="xbt-who-actions"></span></div><div class="xbt-body"></div><div class="xbt-meta" hidden></div>';
        var body = box.querySelector(".xbt-body"), meta = box.querySelector(".xbt-meta");
        // An answer with no text yet: "waiting" (animated line, then the slow hint) until text
        // arrives or the page's question ends; "settled" once it ended with no text.
        var p = { phase: "", timer: null, settle: function () { if (p.phase === "waiting") show("settled"); } };
        var question = isUser ? null : asked, mayRetry = true;
        dropRetry();
        function offerRetry(on) {
          if (retry && retry.box === box) dropRetry();
          // Only the newest answer, and only while its question is still there to ask again.
          if (!on || !question || box.nextElementSibling || retry) return;
          var row = document.createElement("div");
          row.className = "xbt-retry";
          row.innerHTML = '<button type="button" class="xbt-btn" data-xbt="retry">' + esc(TEXT.tryAgain) + "</button>";
          row.firstChild.addEventListener("click", askAgain);
          row.firstChild.disabled = !canSend();
          box.appendChild(row);
          retry = { asked: question, box: box, row: row };
        }
        var pageMeta = { text: "", warn: false };
        function paintMeta() {
          var t = pageMeta.text || (p.phase === "settled" ? TEXT.noAnswer : "");
          meta.textContent = t;
          meta.hidden = !t;
          meta.classList.toggle("xbt-warn", pageMeta.text ? pageMeta.warn : !!t);
        }
        function show(phase, slow) {
          if (p.timer) { clearTimeout(p.timer); p.timer = null; }
          p.phase = phase;
          var i = pending.indexOf(p);
          if (phase === "waiting" && i < 0) pending.push(p);
          if (phase !== "waiting" && i >= 0) pending.splice(i, 1);
          box.classList.toggle("xbt-waiting", phase === "waiting");
          box.classList.toggle("xbt-noanswer", phase === "settled");
          body.hidden = phase === "settled";
          if (phase === "waiting") {
            body.innerHTML = '<div class="xbt-pending">' + spinHtml() + "<span>" + esc(TEXT.thinking) + "</span>" +
              (slow ? '<span class="xbt-pending-slow">' + esc(TEXT.slowAnswer) + "</span>" : "") + "</div>";
            if (!slow && slowAnswerMs > 0) p.timer = setTimeout(function () { if (p.phase === "waiting") show("waiting", true); }, slowAnswerMs);
          }
          if (phase === "settled") offerRetry(mayRetry);
          paintMeta();
        }
        function setText(t) {
          var s = String(t == null ? "" : t);
          if (!isUser && !s) {
            // Still no text: keep (or start) the waiting line; a settled answer stays settled.
            if (p.phase !== "waiting" && p.phase !== "settled") show("waiting");
          } else {
            if (p.phase) show("");
            if (!isUser && cfg.renderAnswer) body.innerHTML = cfg.renderAnswer(s);
            else body.textContent = s;
          }
          toEnd();
        }
        var h = {
          el: box,
          setText: setText,
          setMeta: function (t, warn) { pageMeta = { text: t || "", warn: !!warn }; paintMeta(); toEnd(); },
          setActions: function (a) { msgActions(box, a); toEnd(); },
          // Try again shows by itself under an answer that ended with no text. A page says setRetry(true)
          // for an answer that was cut short, and setRetry(false) where asking again cannot help.
          setRetry: function (on) { mayRetry = !!on; offerRetry(mayRetry); toEnd(); }
        };
        if (isUser) asked = { text: String(m.text == null ? "" : m.text), box: box };
        setText(m.text);
        if (m.meta) h.setMeta(m.meta, m.metaWarn);
        if (m.actions) h.setActions(m.actions);
        el.log.appendChild(box);
        count++;
        paint();
        following = true;
        toEnd();
        return h;
      },
      clear: function () {
        pending.slice().forEach(function (p) { if (p.timer) clearTimeout(p.timer); p.phase = ""; });
        pending = []; asked = retry = null; following = true;
        el.log.innerHTML = ""; count = 0; state.error = null; paint();
      },
      count: function () { return count; },
      setState: function (patch) {
        Object.keys(patch || {}).forEach(function (k) { state[k] = patch[k]; });
        paint();
      },
      showError: function (text, ref) { state.error = text ? { text: text, ref: ref || "" } : null; paint(); },
      setStarters: function (list) { el.starters.innerHTML = startersHtml(list); paint(); },
      setStatus: function (text) { statusOverride = text || null; paint(); },
      getPick: function () { return { model: pick.model, effort: pick.effort }; },
      focusInput: function () { el.input.focus(); },
      // For the window as it opens: text that came while it was closed is in view at once.
      showLatest: toEnd,
      // Puts a question in the box, with the cursor at its end. A draft the viewer typed stays, with the
      // question on the line after it; a later prefill swaps only the question it put there. It never
      // sends: onSend runs only when the viewer presses Send or Enter.
      prefill: function (text) {
        var q = String(text == null ? "" : text).slice(0, Q_MAX);
        if (el.input.value !== lastFill) keptDraft = el.input.value.replace(/\s+$/, "");
        // No room for both: what the viewer typed stays whole, and the window says why the question is not there.
        if (keptDraft && keptDraft.length + 1 + q.length > Q_MAX) { api.showError(TEXT.noRoom); return; }
        el.input.value = keptDraft ? keptDraft + "\n" + q : q;
        if (state.error && state.error.text === TEXT.noRoom) api.showError(null);
        lastFill = el.input.value;
        var end = el.input.value.length;
        el.input.setSelectionRange(end, end);
      }
    };
    paint();
    return api;
  }

  function fabHtml(cfg, idp) {
    var label = esc(cfg.heading || TEXT.askHeading);
    return '<button type="button" class="xbt-fab" data-xbt="fab" aria-label="' + label + '" title="' + label +
      '" aria-haspopup="dialog" aria-expanded="false" aria-controls="' + idp + '-chat">' +
      '<svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true" focusable="false">' +
      '<path d="M4 4.5h16v11.5H10l-5 4v-4H4z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg></button>';
  }

  function focusables(el) {
    return Array.prototype.filter.call(el.querySelectorAll("a[href], button, select, textarea, input"), function (x) {
      return !x.disabled && x.tabIndex >= 0 && x.getClientRects().length > 0;
    });
  }

  // Keeps the bubble off what a viewer must read or press: while a control or a table's last row is under its
  // own place, it moves up to the first clear spot. If the lower half of the screen has none (a column of
  // buttons, say), it stays where it is, and scrolling moves the page from under it.
  // Returns the function that looks again; it runs by itself on a scroll, a resize and a redraw of the page.
  function keepBubbleClear(fab) {
    var GAP = 8, queued = false;
    function mustShow(el) {
      if (el.closest(".xbt-chat-root")) return null;
      var hit = el.closest("button, a[href], input, select, textarea, summary");
      if (hit) return hit;
      var row = el.closest("tr"), table = row && row.closest("table");
      return table && table.rows[table.rows.length - 1] === row ? row : null;
    }
    // The top edge of the highest such thing under a bubble whose top is at `top`, or null.
    function blockedAt(top, left, size) {
      var found = null;
      // 5 by 5 points, 16px apart: closer than a table row or a button is tall.
      for (var i = 0; i < 25; i++) {
        var x = left + (i % 5) * (size - 1) / 4, y = top + Math.floor(i / 5) * (size - 1) / 4;
        document.elementsFromPoint(x, y).forEach(function (el) {
          var hit = mustShow(el), t = hit ? hit.getBoundingClientRect().top : null;
          if (t !== null && (found === null || t < found)) found = t;
        });
      }
      return found;
    }
    function look() {
      queued = false;
      var home = fab.offsetTop, size = fab.offsetHeight, top = home, at;
      if (!size) return;                                   // hidden: the window is open, or the splash is up
      while ((at = blockedAt(top - GAP / 2, fab.offsetLeft - GAP / 2, size + GAP)) !== null) {
        top = Math.min(top - 1, at - GAP - size);
        if (top < window.innerHeight / 2 - size) { top = home; break; }
      }
      fab.style.transform = top === home ? "" : "translateY(" + (top - home) + "px)";
    }
    function soon() { if (!queued) { queued = true; requestAnimationFrame(look); } }
    window.addEventListener("scroll", soon, { capture: true, passive: true });
    window.addEventListener("resize", soon);
    new MutationObserver(soon).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden", "open"] });
    return soon;
  }

  // One press belongs to the control it started on. Some presses here put another control in that place, or move
  // focus: Stop comes where Send was, the window opens over the bubble, Ask Claude why moves to the filled box.
  // The second press of a double click, or the repeats of a held Enter, then do nothing, so they never stop the
  // question, close the window or send what nobody sent. The page's own double clicks and held keys are left
  // alone: it acts only when the control pressed first, or the one that came, is in `root`.
  function onePress(root) {
    var clicked = null, held = null;
    function control(t) { return (t.closest && t.closest("button, a[href], input, select, textarea, .xbt-chat-back")) || t; }
    function stray(first, ev) {
      var now = control(ev.target);
      if (!first || first.el === now || !(first.ours || root.contains(now))) return;
      ev.preventDefault();
      ev.stopImmediatePropagation();
    }
    function start(ev) { var el = control(ev.target); return { el: el, ours: root.contains(el) }; }
    // detail counts the clicks of a double click: 1, then 2. A press from the keyboard counts 0.
    function onMouse(ev) { if (ev.detail < 2) clicked = start(ev); else stray(clicked, ev); }
    document.addEventListener("mousedown", onMouse, true);
    document.addEventListener("click", onMouse, true);
    document.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter") return;
      if (ev.repeat) stray(held, ev); else held = start(ev);
    }, true);
  }

  // Ask Claude's bubble and chat window (#292 row 39, owner 23 Dec 2026).
  // host: where they are added, at the end, so they come last in the focus order (default document.body).
  //   Both use position: fixed, so no ancestor of host may set transform, filter or contain.
  // cfg: every mountAsk setting, plus onOpen() and onClose().
  // Returns the mountAsk controller plus open({question}), close(), toggle(), isOpen(), panel and bubble.
  // open({question}) fills the question box and never sends (see mountAsk prefill).
  // Mount it once per page: the conversation lives in this window, which page and tab changes never
  // redraw. A second mount on the same page is refused, whatever its idPrefix.
  function mountAskChat(host, cfg) {
    cfg = cfg || {};
    var idp = cfg.idPrefix || "xbt";
    if (!idOk(idp)) fail("idPrefix must be a plain name");
    var docEl = document.documentElement;
    if (docEl.hasAttribute("data-xbt-ask")) fail("Ask Claude is already on this page; mount it once");
    var wrap = document.createElement("div");
    wrap.className = "xbt-chat-root";
    wrap.innerHTML = fabHtml(cfg, idp) + '<div class="xbt-chat-back" data-xbt="chatback" hidden></div>' +
      '<div class="xbt-chat" id="' + idp + '-chat" role="dialog" aria-modal="true" aria-labelledby="' + idp + '-askHead" tabindex="-1" hidden></div>';
    var fab = q(wrap, "fab"), back = q(wrap, "chatback"), panel = wrap.querySelector(".xbt-chat");
    var ask = mountAsk(panel, Object.assign({}, cfg, { idPrefix: idp }));
    var closeBtn = q(panel, "close"), input = q(panel, "input");
    var open = false, returnTo = null;
    docEl.setAttribute("data-xbt-ask", idp);
    (host || document.body).appendChild(wrap);
    var lookAgain = keepBubbleClear(fab);
    onePress(wrap);

    function show(on) {
      open = on;
      // The page behind stops scrolling, and its scroll bar goes: the page keeps that room, so nothing jumps.
      if (on) docEl.style.setProperty("--xbt-bar-w", window.innerWidth - docEl.clientWidth + "px");
      else docEl.style.removeProperty("--xbt-bar-w");
      docEl.classList.toggle("xbt-chat-open", on);
      panel.hidden = back.hidden = !on;
      // Hidden while the window is open, the bubble keeps aria-expanded="false" (a hidden control announces nothing).
      fab.hidden = on;
      document[on ? "addEventListener" : "removeEventListener"]("keydown", onKey);
    }
    function focusIn() { (input.getClientRects().length ? input : closeBtn).focus(); }
    // opts: {question}: the question goes into the box, unsent (an "Ask Claude why" button). Anything
    // else opens the window as it is.
    function doOpen(opts) {
      if (opts && typeof opts.question === "string") ask.prefill(opts.question);
      if (!open) {
        var active = document.activeElement;
        returnTo = active && active !== document.body && active !== fab ? active : null;
        show(true);
        ask.showLatest();
        if (cfg.onOpen) cfg.onOpen();
      }
      focusIn();
    }
    function doClose() {
      if (!open) return;
      show(false);
      // Focus goes back to what opened the window: a page control that called open(), or the bubble.
      var to = returnTo;
      returnTo = null;
      (to && to.isConnected && !to.disabled && to.getClientRects().length ? to : fab).focus();
      lookAgain();
      if (cfg.onClose) cfg.onClose();
    }
    // While open: Esc closes it, and Tab stays inside, wherever focus is (a click on the window's own
    // background leaves focus on the window, not on a control). When the page locks itself, the window is
    // hidden though still open: then every key belongs to the page, whose card offers Try again.
    function onKey(ev) {
      if (ev.defaultPrevented || ev.isComposing || !panel.getClientRects().length) return;
      if (ev.key === "Escape") { ev.preventDefault(); doClose(); return; }
      if (ev.key !== "Tab") return;
      var list = focusables(panel), at = list.indexOf(document.activeElement);
      if (at < 0 || at === (ev.shiftKey ? 0 : list.length - 1)) {
        ev.preventDefault();
        list[ev.shiftKey ? list.length - 1 : 0].focus();
      }
    }

    fab.addEventListener("click", function () { doOpen(); });
    closeBtn.addEventListener("click", doClose);
    // Only a click that starts and ends on the dimmed page: a text selection dragged out of the window is not one.
    back.addEventListener("click", doClose);

    return Object.assign({}, ask, {
      open: doOpen,
      close: doClose,
      toggle: function () { if (open) doClose(); else doOpen(); },
      isOpen: function () { return open; },
      panel: panel,
      bubble: fab
    });
  }

  // cfg: {band, controls, ask, idPrefix}. The band and controls go into root; Ask Claude's bubble and window
  // (mountAskChat) are added at the end of cfg.ask.host (default document.body).
  // Focus order: the band's tabs, the controls, then the page's main part, then the bubble last.
  function mountTop(root, cfg) {
    cfg = cfg || {};
    root.innerHTML = '<div class="xbt-top"><div data-xbt-slot="band"></div>' +
      (cfg.controls ? '<div data-xbt-slot="controls"></div>' : "") + "</div>";
    function slot(n) { return root.querySelector('[data-xbt-slot="' + n + '"]'); }
    return {
      band: mountBand(slot("band"), cfg.band),
      controls: cfg.controls ? mountControls(slot("controls"), Object.assign({ idPrefix: cfg.idPrefix }, cfg.controls)) : null,
      ask: cfg.ask ? mountAskChat(cfg.ask.host, Object.assign({ idPrefix: cfg.idPrefix }, cfg.ask)) : null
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
      // The count names only the files really loaded; a file loaded but not used is counted apart.
      var loaded = s.rows.filter(function (r) { return r.status === "done"; }).length;
      var unused = s.rows.filter(function (r) { return r.status === "unused"; }).length;
      countEl.textContent = loaded + " of " + s.total + " loaded" + (unused ? " · " + unused + " not used" : "");
      list.innerHTML = s.rows.map(function (r) {
        var word = r.status === "unused" ? r.note : { waiting: "Waiting", loading: "Loading", done: "Loaded", failed: "Failed" }[r.status];
        var mark = { waiting: "·", loading: "◌", done: "✓", unused: "–", failed: "✕" }[r.status];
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
        return { key: r.key, label: r.label, status: r.key === f.key ? "failed" : r.status, note: r.note || "" };
      });
      paint({ total: s.total, rows: rows, slow: null, failed: { key: f.key, label: f.label },
              done: rows.filter(function (r) { return r.status === "done" || r.status === "unused"; }).length });
      root.hidden = false;
      card.classList.add("xbt-failed");
      head.textContent = "Could not load " + f.label;
      causeEl.textContent = why.text || TEXT.failCause;
      refEl.textContent = "Reference: " + ref;
      failEl.hidden = false;
      head.focus();
      return ref;
    }

    function lockApp() { setInert(cfg.app, true); setLocked(true); }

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
          setLocked(false);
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
    PHONE_QUERY: PHONE_QUERY, SLOW_ANSWER_MS: SLOW_ANSWER_MS, MULTI_FIND_AT: MULTI_FIND_AT,
    TEXT: TEXT, DEFAULT_MODELS: DEFAULT_MODELS, DEFAULT_EFFORTS: DEFAULT_EFFORTS,
    esc: esc, bandHtml: bandHtml, controlsHtml: controlsHtml, orderedActions: orderedActions,
    multiSummary: multiSummary, multiNext: multiNext, chipText: chipText,
    askHtml: askHtml, askControlState: askControlState, statusLine: statusLine, limitStarters: limitStarters,
    runPreload: runPreload, makeRef: makeRef,
    mountBand: mountBand, mountControls: mountControls, mountFoot: mountFoot, mountAskChat: mountAskChat,
    mountTop: mountTop, mountSplash: mountSplash
  };
});
